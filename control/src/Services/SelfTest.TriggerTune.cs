using System;
using System.Collections.Generic;
using System.Linq;
using System.Net;
using System.Net.Sockets;
using System.Text;
using System.Text.Json.Nodes;
using System.Threading.Tasks;
using CfAoiControl.Controllers;

namespace CfAoiControl.Services;

/// <summary>觸發調機（Edge → 延遲）與 RDMA 自動重連（2026-12-25）。假 Grab / 假 ip，不連機台。</summary>
public static partial class SelfTest
{
    private static async Task<int> TriggerTuneTest()
    {
        bool all = true;
        void Check(string name, bool ok, string d = "") { all &= ok; Console.WriteLine($"  {name}: {(ok ? "PASS" : "FAIL")} {d}"); }

        // ── 延遲計算 ──
        EdgeRun Run(params int[] edges) => new(DateTime.Now, 5, 5000, 12000,
            edges.Select((e, i) => new EdgeCam("Grab", i, $"CCD{i + 1:00}", 25000, e, 25, 130, Array.Empty<int>())).ToList());
        TriggerTune.Advice A(double delay, params EdgeRun[] r) => TriggerTune.Analyze(r, delay, 96);
        Check("前緣在第 1 張中間 → 不用調", A(300, Run(2400, 2500, 2600)).Level == "ok");
        var a = A(300, Run(7400, 7500, 7600));                    // 晚 5000 行 = 416.7 ms
        Check("前緣在第 2 張 → 延遲加 417 ms", a.Level == "warn" && a.NewDelayMs == 717, a.Headline);
        a = A(300, Run(300, 100, 200));                           // 早 2300 行 = 191.7 ms
        Check("前緣太靠近開頭 → 延遲減 192 ms", a.NewDelayMs == 108, a.Headline);
        a = A(0, Run(100, 100, 100));
        Check("延遲 0 仍太晚 → Sensor 移 19 mm", a.Level == "bad" && a.NewDelayMs is null && a.Headline.Contains("19 mm"), a.Headline);
        Check("各台差超過一張 → 說明延遲救不了", A(0, Run(0, 2400, 4800)) is { Level: "bad", NewDelayMs: null });
        Check("一半以上沒找到 → 不給數字", A(0, Run(-1, -1, 2500)) is { Level: "bad", NewDelayMs: null });
        Check("一台抓錯 → 不影響結果", A(300, Run(2500, 2500, 2510, 2490, 20000)) is { Level: "ok" } o && o.Detail.Contains("1 台和其他台差太多"));
        Check("還沒收完 → 不採用", TriggerTune.Parse("Grab", JsonNode.Parse("{\"slices\":5,\"done\":false,\"cams\":[]}")) is null);

        // ── 假 Grab / 假 ip ──
        var got = new System.Collections.Concurrent.ConcurrentQueue<JsonNode>();
        bool armOk = false;
        (TcpListener L, int Port) Serve(Func<JsonNode, string> reply)
        {
            var l = new TcpListener(IPAddress.Loopback, 0); l.Start();
            _ = Task.Run(async () =>
            {
                using var c = await l.AcceptTcpClientAsync(); using var ns = c.GetStream();
                var rd = new System.IO.StreamReader(ns, Encoding.UTF8);
                while (await rd.ReadLineAsync() is { Length: > 0 } line)
                {
                    var q = JsonNode.Parse(line)!;
                    await ns.WriteAsync(Encoding.UTF8.GetBytes($"{{\"seq\":{(int?)q["seq"] ?? 0},{reply(q)}}}\n"));
                }
            });
            return (l, ((IPEndPoint)l.LocalEndpoint).Port);
        }
        var ip = Serve(_ => "\"status\":\"OK\"");
        var gr = Serve(q =>
        {
            got.Enqueue(q);
            return (string?)q["cmd"] == "GRAB_ARM" && !armOk
                ? "\"status\":\"ERR\",\"error\":\"RDMA\",\"detail\":{\"kind\":\"rdma\",\"dest\":\"x\"}" : "\"status\":\"OK\"";
        });
        var svc = AppServices.Build();
        await svc.Connection.Ip.ConnectAsync("127.0.0.1", ip.Port);
        await svc.Connection.Grab.ConnectAsync("127.0.0.1", gr.Port);
        svc.Connection.IsIpConnected = true;   // 平常由心跳設定
        var (gname, grab) = svc.Connection.AllGrabs().First();
        int Arms() => got.Count(q => (string?)q["cmd"] == "GRAB_ARM");
        JsonNode H(string s) => JsonNode.Parse(s)!;

        var mon = new ProductionMonitor(svc);
        await mon.RelinkAsync(gname, grab, H("{\"armed\":true,\"running\":0}"));
        await mon.RelinkAsync(gname, grab, H("{\"armed\":false,\"running\":0}"));
        await mon.RelinkAsync(gname, grab, H("{\"armed\":true,\"running\":0,\"rdma_ok\":true}"));
        Check("舊版 Grab / 沒預熱 / 連線正常 → 不動作", Arms() == 0 && svc.GrabLinkDown.IsEmpty);
        await mon.RelinkAsync(gname, grab, H("{\"armed\":true,\"running\":3,\"rdma_ok\":false}"));
        Check("取像中 → 不動作", Arms() == 0);
        await mon.RelinkAsync(gname, grab, H("{\"armed\":true,\"running\":0,\"rdma_ok\":false}"));
        Check("斷線、連不上 → 送過 GRAB_ARM，標示未就緒", Arms() == 1 && !svc.GrabLinkDown.IsEmpty);
        armOk = true;
        await mon.RelinkAsync(gname, grab, H("{\"armed\":true,\"running\":0,\"rdma_ok\":false}"));
        Check("ip 回來 → 重連成功，清除標示", Arms() == 2 && svc.GrabLinkDown.IsEmpty);

        // ── 上位機指令：調機模式 ──
        svc.Config.Grab.FramesPerPanel = 27;
        var fp = new TcpListener(IPAddress.Loopback, 0); fp.Start(); int up = ((IPEndPoint)fp.LocalEndpoint).Port; fp.Stop();
        var server = new UpstreamServer(up);
        UpstreamWiring.Bind(server, svc); server.Start();
        using var cli = new TcpClient();
        for (int i = 0; i < 20 && !cli.Connected; i++) try { await cli.ConnectAsync("127.0.0.1", up); } catch { await Task.Delay(50); }
        var us = cli.GetStream();
        var ur = new System.IO.StreamReader(us, Encoding.UTF8);
        var uw = new System.IO.StreamWriter(us, new UTF8Encoding(false)) { AutoFlush = true, NewLine = "\r\n" };
        async Task<string> Cmd(string l) { await uw.WriteLineAsync(l); return await ur.ReadLineAsync() ?? ""; }
        JsonNode? Last() => got.Last(q => (string?)q["cmd"] == "GRAB_START")["params"];
        svc.TuneFrames = 5;
        await Cmd("CF_GRAB_START|1000");
        Check("調機模式 → 每台 5 張、帶 edge_probe", (int?)Last()?["frames_per_panel"] == 5 && (int?)Last()?["edge_probe"] == 5);
        var res = await Cmd("CF_GET_RESULT");
        Check("調機模式 → GET_RESULT 不回 PASS", res.Contains("ERR") && !res.Contains("OK|"), res);
        svc.TuneFrames = 0;
        await Cmd("CF_GRAB_START|1000");
        Check("關閉調機 → 恢復設定的張數、不帶 edge_probe", (int?)Last()?["frames_per_panel"] == 27 && Last()?["edge_probe"] is null);

        server.Dispose(); svc.Connection.Ip.Disconnect(); svc.Connection.Grab.Disconnect(); ip.L.Stop(); gr.L.Stop();
        Console.WriteLine(all ? "✓ 觸發調機 / 自動重連" : "✗ 不符");
        return all ? 0 : 1;
    }
}
