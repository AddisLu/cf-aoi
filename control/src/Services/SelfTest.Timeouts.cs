using System;
using System.Collections.Concurrent;
using System.Collections.Generic;
using System.Diagnostics;
using System.Linq;
using System.Text.Json.Nodes;
using System.Threading;
using System.Threading.Tasks;
using CfAoiControl.Controllers;
using CfAoiControl.Models;

namespace CfAoiControl.Services;

public static partial class SelfTest
{
    // W4 逾時（2026-12-05；問題清單 A9 / A10、K2）：假 TCP 節點連上後不回 / 很慢才回，驗證
    //   ① 每個命令的預設逾時值、② 真的會逾時且時間在預期內（±1 s，實測抓更緊的 ±0.5 s）、訊息「<節點> <命令> 逾時 N 秒」、
    //   ③ 逾時後連線關掉、鎖釋放、可重連且不會讀到晚到的舊回應、④ 心跳在命令卡住時判失敗（K2）、
    //   ⑤ CF_GET_RESULT 遇到 IP 卡住 15–20 s 內回 ERR（A10）、⑥ 整片節拍逾時開卡並列待確認（A9）。
    // 大部分逾時縮短來測（同一套程式路徑）；LIST_DEFECT_FOLDERS 15 s、GET_STATUS 5 s、CHECK_HEALTH 5 s 用真值。總時間 < 60 s。
    private static async Task<int> TimeoutsTest()
    {
        int fail = 0;
        void Check(bool ok, string what) { Console.WriteLine($"  {(ok ? "PASS" : "FAIL")} {what}"); if (!ok) fail++; }
        var total = Stopwatch.StartNew();
        var listeners = new List<System.Net.Sockets.TcpListener>();

        // 假節點：plan(cmd) → (延遲 ms，-1 = 永遠不回；回應)。每條連線依序處理（同真 IP / Grab 的單執行緒 8100/8200）。
        int FakeNode(Func<string, (int Delay, JsonObject? Resp)> plan)
        {
            var l = new System.Net.Sockets.TcpListener(System.Net.IPAddress.Loopback, 0);
            l.Start();
            listeners.Add(l);
            _ = Task.Run(async () =>
            {
                while (true)
                {
                    System.Net.Sockets.TcpClient cli;
                    try { cli = await l.AcceptTcpClientAsync(); } catch { return; }
                    _ = Task.Run(async () =>
                    {
                        using var c = cli;
                        using var ns = c.GetStream();
                        var rd = new System.IO.StreamReader(ns, System.Text.Encoding.UTF8);
                        try
                        {
                            while (await rd.ReadLineAsync() is { } line)
                            {
                                JsonNode? req;
                                try { req = JsonNode.Parse(line); } catch { continue; }   // 送圖的 binary payload
                                var cmd = (string?)req?["cmd"] ?? "";
                                var (d, resp) = plan(cmd);
                                if (d < 0) continue;                                    // 卡住：收了不回
                                if (d > 0) await Task.Delay(d);
                                resp ??= new JsonObject { ["status"] = "OK" };
                                resp["seq"] = (int?)req?["seq"] ?? 0;
                                resp["echo"] = cmd;
                                await ns.WriteAsync(System.Text.Encoding.UTF8.GetBytes(resp.ToJsonString() + "\n"));
                            }
                        }
                        catch { }
                    });
                }
            });
            return ((System.Net.IPEndPoint)l.LocalEndpoint).Port;
        }

        async Task<(Exception? Ex, double Sec, JsonNode? Resp)> Timed(Func<Task<JsonNode?>> f)
        {
            var sw = Stopwatch.StartNew();
            try { var r = await f(); return (null, sw.Elapsed.TotalSeconds, r); }
            catch (Exception ex) { return (ex, sw.Elapsed.TotalSeconds, null); }
        }
        static string S(double v) => v.ToString("0.00");

        // ── ① 預設逾時值 ────────────────────────────────────────
        Console.WriteLine("timeouts：各命令預設逾時");
        {
            var g = new GrabClient().Timeouts; var i = new IpClient().Timeouts;
            double G(string c) => g.For(c).TotalSeconds; double I(string c) => i.For(c).TotalSeconds;
            Check(G("CHECK_HEALTH") == 5 && I("CHECK_HEALTH") == 5, "心跳 CHECK_HEALTH 5 s（IP / Grab）");
            Check(G("GRAB_ARM") == 60 && G("GRAB_START") == 60 && G("GRAB_STOP") == 40,
                  $"Grab GRAB_ARM 60 s / GRAB_START 60 s / GRAB_STOP 40 s（{G("GRAB_ARM")}/{G("GRAB_START")}/{G("GRAB_STOP")}）");
            Check(G("LOAD_RECIPE") == 15 && G("SET_CAM_PARAMS") == 15 && G("LIST_CAMERAS") == 30 && G("TUNE_MEAN") == 30,
                  "Grab LOAD_RECIPE 15 s、一般 15 s、LIST_CAMERAS / TUNE_MEAN 30 s");
            Check(I("LOAD_RECIPE") == 60 && I("SEND_IMAGE_FOR_REVIEW") == 60 && I("LIST_DEFECT_FOLDERS") == 15 && I("GET_STATUS") == 15,
                  "IP LOAD_RECIPE 60 s、送圖 60 s、LIST_DEFECT_FOLDERS / GET_STATUS 15 s");
            var cm = new ConnectionManager();
            Check(cm.BusyLimit(TimeSpan.FromSeconds(60)) == TimeSpan.FromSeconds(65) && cm.BusyLimit(Timeout.InfiniteTimeSpan) == TimeSpan.FromSeconds(30),
                  "心跳判命令卡住的上限 = 命令逾時 + 5 s（無上限的命令 30 s）");
        }

        // ── ② 各命令真的會逾時（對端收了不回）：並行跑，縮短 1/10（CHECK_HEALTH 用真值 5 s）─────
        Console.WriteLine("timeouts：各命令真的會逾時（假節點收了不回）");
        int silentPort = FakeNode(_ => (-1, null));
        var cases = new List<(string Node, string Cmd, double Expect, Func<GrabClient?, IpClient?, Task<JsonNode?>> Call, bool Grab)>
        {
            ("GrabT", "CHECK_HEALTH", 5,   (g, _) => g!.CheckHealthAsync(), true),
            ("GrabT", "LOAD_RECIPE",  1.5, (g, _) => g!.LoadRecipeAsync("R", "P"), true),
            ("GrabT", "GRAB_ARM",     6,   (g, _) => g!.GrabArmAsync(new[] { 3 }, 0), true),
            ("GrabT", "GRAB_START",   6,   (g, _) => g!.GrabStartAsync(40000, 6), true),
            ("GrabT", "GRAB_STOP",    4,   (g, _) => g!.GrabStopAsync(), true),
            ("GrabT", "LIST_CAMERAS", 3,   async (g, _) => { await g!.ListCamerasAsync(); return null; }, true),
            ("IpT",   "CHECK_HEALTH", 5,   (_, i) => i!.CheckHealthAsync(), false),
            ("IpT",   "LOAD_RECIPE",  6,   (_, i) => i!.LoadRecipeAsync("R", "P", "<x/>"), false),
            ("IpT",   "GET_STATUS",   1.5, (_, i) => i!.GetStatusAsync(), false),
            ("IpT",   "SEND_IMAGE_FOR_REVIEW", 6, (_, i) => i!.SendImageForReviewAsync("P", 1, 4, 4, 0, new byte[16]), false),
        };
        var runs = cases.Select(async c =>
        {
            GrabClient? g = null; IpClient? ip = null;
            if (c.Grab) { g = new GrabClient { Node = c.Node }; await g.ConnectAsync("127.0.0.1", silentPort); if (c.Cmd != "CHECK_HEALTH") g.Timeouts.Set(c.Cmd, TimeSpan.FromSeconds(c.Expect)); }
            else { ip = new IpClient { Node = c.Node }; await ip.ConnectAsync("127.0.0.1", silentPort); if (c.Cmd != "CHECK_HEALTH") ip.Timeouts.Set(c.Cmd, TimeSpan.FromSeconds(c.Expect)); }
            var r = await Timed(() => c.Call(g, ip));
            bool closed = c.Grab ? !g!.IsConnected && !g.IsBusy : !ip!.IsConnected && !ip.IsBusy;
            g?.Dispose(); ip?.Dispose();
            return (c, r, closed);
        }).ToList();
        foreach (var (c, r, closed) in await Task.WhenAll(runs))
        {
            var want = $"{c.Node} {c.Cmd} 逾時 {c.Expect:0.##} 秒";
            Check(r.Ex is CommandTimeoutException && r.Ex.Message == want && Math.Abs(r.Sec - c.Expect) <= 0.5 && closed,
                  $"{c.Node} {c.Cmd}：{S(r.Sec)} s（預期 {c.Expect} s），「{r.Ex?.Message}」，逾時後連線已關、鎖已放");
        }

        // ── ③ 逾時後恢復：很慢才回 / 等鎖也算逾時 / ct 覆寫 ─────────────────
        Console.WriteLine("timeouts：逾時後連線可恢復");
        int slowMs = 1500; var stuck = new ConcurrentDictionary<string, bool>();
        int flexPort = FakeNode(cmd => stuck.ContainsKey(cmd) ? (-1, null)
                                     : cmd == "GET_STATUS" ? (slowMs, new JsonObject { ["status"] = "OK", ["data"] = new JsonObject() })
                                     : (0, null));
        {
            var ip = new IpClient { Node = "IpR" };
            ip.Timeouts.Set("GET_STATUS", TimeSpan.FromSeconds(1));
            await ip.ConnectAsync("127.0.0.1", flexPort);
            var r1 = await Timed(() => ip.GetStatusAsync());
            Check(r1.Ex is CommandTimeoutException && Math.Abs(r1.Sec - 1) <= 0.5 && !ip.IsConnected,
                  $"對端 1.5 s 才回、逾時 1 s → {S(r1.Sec)} s 丟逾時並關連線（{r1.Ex?.Message}）");
            await ip.ConnectAsync("127.0.0.1", flexPort);
            await Task.Delay(700);                                   // 舊連線上晚到的 GET_STATUS 回應已送出
            var r2 = await Timed(() => ip.CheckHealthAsync());
            Check(r2.Ex is null && (string?)r2.Resp?["echo"] == "CHECK_HEALTH" && (string?)r2.Resp?["status"] == "OK",
                  "重連後 CHECK_HEALTH 拿到自己的回應（不會讀到晚到的 GET_STATUS）");
            slowMs = 300;
            var r3 = await Timed(() => ip.GetStatusAsync());
            Check(r3.Ex is null && (string?)r3.Resp?["echo"] == "GET_STATUS", $"對端恢復正常（0.3 s 回）→ GET_STATUS 正常（{S(r3.Sec)} s）");

            // 等鎖也算在逾時內：前一個命令卡住時，後面排隊的命令照自己的逾時丟例外（不會無限等）
            stuck["LOAD_RECIPE"] = true;
            ip.Timeouts.Set("LOAD_RECIPE", TimeSpan.FromSeconds(2)).Set("LIST_DIR", TimeSpan.FromSeconds(0.8));
            var a = Timed(() => ip.LoadRecipeAsync("R", "P", "<x/>"));
            await Task.Delay(100);
            Check(ip.IsBusy && ip.BusyCommand == "LOAD_RECIPE", "卡住的命令佔著連線（IsBusy / BusyCommand）");
            var b = await Timed(() => ip.ListDirAsync("/"));
            var ra = await a;
            Check(b.Ex is CommandTimeoutException && b.Ex.Message.StartsWith("IpR LIST_DIR 逾時 0.8 秒") && b.Ex.Message.Contains("LOAD_RECIPE")
                  && Math.Abs(b.Sec - 0.8) <= 0.5, $"排隊的 LIST_DIR 0.8 s 逾時（{S(b.Sec)} s，「{b.Ex?.Message}」）");
            Check(ra.Ex is CommandTimeoutException && Math.Abs(ra.Sec - 2) <= 0.5 && !ip.IsBusy,
                  $"卡住的 LOAD_RECIPE 2 s 逾時（{S(ra.Sec)} s）→ 鎖已釋放");
            stuck.Clear();
            await ip.ConnectAsync("127.0.0.1", flexPort);
            var r4 = await Timed(() => ip.LoadRecipeAsync("R", "P", "<x/>"));
            Check(r4.Ex is null && (string?)r4.Resp?["status"] == "OK", "重連後 LOAD_RECIPE 正常");

            // 呼叫端 ct 比預設短 → 以 ct 為準（OperationCanceled）並關連線；單次指定 timeout 覆寫預設
            stuck["SORT_DEFECTS"] = true;
            using (var cts = new CancellationTokenSource(TimeSpan.FromSeconds(0.5)))
            {
                var r5 = await Timed(() => ip.SortDefectsAsync("", "x", false, Array.Empty<string>(), cts.Token));
                Check(r5.Ex is OperationCanceledException && r5.Sec < 1.0 && !ip.IsConnected && !ip.IsBusy,
                      $"ct 0.5 s 覆寫預設 60 s → {S(r5.Sec)} s 取消，連線關、鎖放");
            }
            await ip.ConnectAsync("127.0.0.1", flexPort);
            var r6 = await Timed(() => ip.SendCommandAsync("SORT_DEFECTS", null, timeout: TimeSpan.FromSeconds(0.7)));
            Check(r6.Ex is CommandTimeoutException && r6.Ex.Message == "IpR SORT_DEFECTS 逾時 0.7 秒" && Math.Abs(r6.Sec - 0.7) <= 0.5,
                  $"單次指定 timeout 0.7 s → {S(r6.Sec)} s");
            stuck.Clear();
            ip.Dispose();
        }

        // ── ④ K2：心跳在命令卡住時判失敗 ───────────────────────
        Console.WriteLine("timeouts：心跳在命令卡住時判失敗（K2）");
        {
            var hbStuck = new ConcurrentDictionary<string, bool>();
            int hbPort = FakeNode(cmd => hbStuck.ContainsKey(cmd) ? (-1, null) : cmd == "SLOW_OK" ? (1200, null) : (0, null));
            var svc = AppServices.Build();
            svc.Config.ActiveIpNode = "IpSpark";
            svc.Config.Nodes["IpSpark"] = new NodeConfig { Host = "127.0.0.1", Port = hbPort };
            svc.Config.Nodes["GrabA"] = new NodeConfig { Host = "127.0.0.1", Port = hbPort };
            svc.Config.ExtraIpNodes.Clear(); svc.Config.ExtraGrabNodes.Clear();
            var events = new ConcurrentQueue<(string Node, bool Up, double At)>();
            var missed = new ConcurrentQueue<(string Node, int N)>();
            var clock = Stopwatch.StartNew();
            svc.Connection.LinkChanged += (n, up) => events.Enqueue((n, up, clock.Elapsed.TotalSeconds));
            svc.Connection.HeartbeatMissed += (n, k) => missed.Enqueue((n, k));
            // 心跳 400 ms 逾時、每 150 ms 一次、連續 2 次；命令卡住判定：逾時 + 0.3 s，無上限的 1 s
            svc.Connection.ConfigureForTest(TimeSpan.FromMilliseconds(400), TimeSpan.FromMilliseconds(400), 2, 150,
                                            busyGrace: TimeSpan.FromSeconds(0.3), busyCap: TimeSpan.FromSeconds(1));
            svc.Connection.Start(svc.Config);
            for (int k = 0; k < 40 && !svc.Connection.IsIpConnected; k++) await Task.Delay(50);
            Check(svc.Connection.IsIpConnected && svc.Connection.Ip.Node == "IpSpark", "心跳連上，節點名 = IpSpark");

            // 合法的長命令（1.2 s，逾時 3 s → 上限 3.3 s）：燈不翻
            var allUp = true;
            var slow = svc.Connection.Ip.SendCommandAsync("SLOW_OK", null, timeout: TimeSpan.FromSeconds(3));
            while (!slow.IsCompleted) { allUp &= svc.Connection.IsIpConnected; await Task.Delay(30); }
            Check(allUp && (await slow)?["status"]?.ToString() == "OK" && missed.IsEmpty, "命令進行中但沒超過上限（1.2 s < 3.3 s）→ 燈一直綠、不算失敗");

            // 卡住且呼叫端指定無上限（命令自己永遠不會逾時）→ 佔用 > 1 s 起心跳算失敗，連續 2 次 → 斷線、卡住的命令被放掉
            hbStuck["LOAD_RECIPE"] = true;
            var t0 = clock.Elapsed.TotalSeconds;
            var wedged = Timed(() => svc.Connection.Ip.SendCommandAsync("LOAD_RECIPE", null, timeout: Timeout.InfiniteTimeSpan));
            var wr = await Task.WhenAny(wedged, Task.Delay(5000)) == wedged ? await wedged : (new Exception("5 s 內沒放掉"), 5.0, null);
            var down = events.FirstOrDefault(e => e.Node == "IpSpark" && !e.Up && e.At > t0);
            Check(down.Node == "IpSpark" && down.At - t0 is > 1.0 and < 2.5,
                  $"命令卡住 → 心跳判失敗、連續 2 次判斷線（{S(down.At - t0)} s 後紅燈；上限 1 s）");
            Check(missed.Any(m => m.Node == "IpSpark" && m.N == 1), "第 1 次只記一次「沒回應」（HeartbeatMissed），未達門檻不翻燈");
            Check(wr.Ex is not null && wr.Ex is not CommandTimeoutException && wr.Sec < 2.5,
                  $"斷線關掉 socket → 卡住的命令 {S(wr.Sec)} s 丟例外放掉命令鎖（{wr.Ex?.GetType().Name}）");
            hbStuck.Clear();
            for (int k = 0; k < 40 && !svc.Connection.IsIpConnected; k++) await Task.Delay(50);
            Check(svc.Connection.IsIpConnected && events.Any(e => e.Node == "IpSpark" && e.Up && e.At > down.At),
                  "對端恢復 → 心跳自動重連、綠燈");

            // 命令自己逾時（1 s）→ 關連線 → 心跳下一回合重連
            hbStuck["GRAB_ARM"] = true;
            svc.Connection.Grab.Timeouts.Set("GRAB_ARM", TimeSpan.FromSeconds(1));
            var ga = await Timed(() => svc.Connection.Grab.GrabArmAsync());
            Check(ga.Ex?.Message == "GrabA GRAB_ARM 逾時 1 秒" && Math.Abs(ga.Sec - 1) <= 0.5, $"GrabA GRAB_ARM 逾時（{ga.Ex?.Message}）");
            hbStuck.Clear();
            for (int k = 0; k < 40 && !(svc.Connection.Grab.IsConnected && svc.Connection.IsGrabConnected); k++) await Task.Delay(50);
            Check(svc.Connection.Grab.IsConnected && svc.Connection.IsGrabConnected, "逾時關掉的 Grab 連線由心跳重連");
            svc.Connection.Dispose();
        }

        // ── ⑤ A10：CF_GET_RESULT 遇到 IP 卡住 ─────────────────────
        Console.WriteLine("timeouts：CF_GET_RESULT 遇到 IP 卡住回 ERR（A10，真逾時值）");
        var tmp = System.IO.Path.Combine(System.IO.Path.GetTempPath(), "cfaoi_to_" + Guid.NewGuid().ToString("N")[..8]);
        System.IO.Directory.CreateDirectory(tmp);
        var ipStuck = new ConcurrentDictionary<string, bool>();
        JsonObject Folders() => new JsonObject { ["status"] = "OK", ["panel_filtered"] = true, ["panel_known"] = true,
            ["folders"] = new JsonArray(new JsonObject { ["folder_name"] = "CCD01_000001_DEFAULT", ["defect_count"] = 0 }) };
        int ipPort = FakeNode(cmd => ipStuck.ContainsKey(cmd) ? (-1, null) : cmd switch
        {
            "LIST_DEFECT_FOLDERS" => (0, Folders()),
            "GET_STATUS" => (0, new JsonObject { ["status"] = "OK", ["data"] = new JsonObject { ["recipe_loaded"] = true } }),
            _ => (0, null),
        });
        var grabDone = false; var grabStuck = false;
        int grabPort = FakeNode(cmd => cmd == "CHECK_HEALTH" && grabStuck ? (-1, null) : cmd switch
        {
            "CHECK_HEALTH" => (0, new JsonObject
            {
                ["status"] = "OK",
                ["data"] = new JsonObject
                {
                    ["panel_report"] = new JsonObject
                    {
                        ["panel_id"] = "P1", ["frames_per_panel"] = 6, ["done"] = grabDone,
                        ["cams"] = new JsonArray(
                            new JsonObject { ["cam_id"] = 1, ["sent"] = 6, ["faulted"] = false },
                            new JsonObject { ["cam_id"] = 2, ["sent"] = grabDone ? 6 : 3, ["faulted"] = false }),
                    },
                },
            }),
            _ => (0, null),
        });
        AppServices NewSvc()
        {
            var s = AppServices.Build();
            s.Config.Paths.RecipeDir = System.IO.Path.Combine(tmp, "recipes");
            s.Config.Grab.BypassCcds = new List<int>();
            s.Config.Grab.FramesPerPanel = 6;
            s.GrabCams.Clear();
            s.LastLoad = ("DEFAULT", "P1");
            return s;
        }
        {
            var svc = NewSvc();
            await svc.Connection.Ip.ConnectAsync("127.0.0.1", ipPort);
            svc.Connection.Ip.Node = "IpSpark";
            var up = new UpstreamServer(0);
            UpstreamWiring.Bind(up, svc);

            ipStuck["LIST_DEFECT_FOLDERS"] = true;
            var sw = Stopwatch.StartNew();
            var r = await up.OnGetResult!();
            var sec = sw.Elapsed.TotalSeconds;
            Check(!r.Ok && sec is >= 14.5 and <= 20 && r.Error.Contains("IpSpark LIST_DEFECT_FOLDERS 逾時 15 秒") && svc.Issues.Has("P08"),
                  $"IP 結果夾查詢卡住 → {S(sec)} s 回 ERR（「{r.Error}」）+ P08");
            ipStuck.Clear();

            await svc.Connection.Ip.ConnectAsync("127.0.0.1", ipPort);
            ipStuck["GET_STATUS"] = true;
            sw.Restart();
            r = await up.OnGetResult!();
            sec = sw.Elapsed.TotalSeconds;
            Check(!r.Ok && sec is >= 4.5 and <= 7 && r.Error.Contains("IpSpark GET_STATUS 逾時 5 秒"),
                  $"IP GET_STATUS 卡住（結果檢查）→ {S(sec)} s 回 ERR（「{r.Error}」）");
            ipStuck.Clear();

            // Grab CHECK_HEALTH 卡住 → 只記錄，結果照回（Spark 收圖數把關）
            await svc.Connection.Ip.ConnectAsync("127.0.0.1", ipPort);
            await svc.Connection.Grab.ConnectAsync("127.0.0.1", grabPort);
            svc.Connection.Grab.Node = "GrabA";
            var warns = new ConcurrentQueue<string>();
            svc.Log.Logged += e => { if (e.Message.Contains("逾時")) warns.Enqueue(e.Message); };
            grabStuck = true; grabDone = true;
            var oldTo = PanelHealth.GrabHealthTimeout;
            PanelHealth.GrabHealthTimeout = TimeSpan.FromSeconds(1);
            sw.Restart();
            r = await up.OnGetResult!();
            sec = sw.Elapsed.TotalSeconds;
            PanelHealth.GrabHealthTimeout = oldTo;
            Check(r.Ok && sec < 3 && warns.Any(w => w.Contains("GrabA CHECK_HEALTH 逾時 1 秒")),
                  $"Grab CHECK_HEALTH 卡住 → 只記錄、結果照回 OK（{S(sec)} s；{warns.FirstOrDefault()}）");
            grabStuck = false;
        }

        // ── ⑥ A9：整片節拍逾時 ──────────────────────────────
        Console.WriteLine("timeouts：整片節拍逾時（A9）");
        {
            var svc = NewSvc();
            await svc.Connection.Ip.ConnectAsync("127.0.0.1", ipPort);
            await svc.Connection.Grab.ConnectAsync("127.0.0.1", grabPort);
            svc.GrabCams["GrabA"] = new[] { 1, 2, 7 };
            var up = new UpstreamServer(0);
            UpstreamWiring.Bind(up, svc);
            grabDone = false;

            Check(await up.OnGrabStart!("") && PanelHealth.PanelTimeoutMs == 40000, "上位機沒給 timeout_ms → 節拍上限 40 s");
            Check(await up.OnGrabStart!("1000") && PanelHealth.PanelTimeoutMs == 1000, "上位機給 timeout_ms=1000 → 上限 1 s");
            var r0 = await up.OnGetResult!();
            Check(r0.Ok && !r0.NotInspected.Contains("CCD02") && !svc.Issues.Has("P05:2"), $"還沒超時 → CCD02（3 / 6 張）不提早判（{r0.NotInspected}）");
            await Task.Delay(1600);
            var card = svc.Issues.Active.FirstOrDefault(i => i.Key == "P05:2");
            Check(card is not null && card.What.Contains("取像逾時") && card.What.Contains("3 / 6"),
                  $"超過 1 s Grab 還沒 done → CCD02 開 P05 卡（{card?.What}）");
            Check(svc.Issues.Has("P05:7") && !svc.Issues.Has("P05:1"), "Grab 報告沒出現的 CCD07 也開卡；送滿的 CCD01 不開");
            var r1 = await up.OnGetResult!();
            Check(r1.Ok && r1.NotInspected == "CCD02,CCD07", $"之後 CF_GET_RESULT：沒完成的台列待確認（第 3 參數 {r1.NotInspected}）");

            svc.GrabCams["GrabA"] = new[] { 1, 2 };
            grabDone = true;
            Check(await up.OnGrabStart!("500"), "下一片 GRAB_START");
            await Task.Delay(900);
            var r2 = await up.OnGetResult!();
            Check(r2.Ok && r2.NotInspected == "" && !svc.Issues.Has("P05:2"), $"這片準時 done → 不列待確認、P05 自動解除（{r2.NotInspected}）");
        }

        foreach (var l in listeners) try { l.Stop(); } catch { }
        try { System.IO.Directory.Delete(tmp, true); } catch { }
        Console.WriteLine($"  總時間 {total.Elapsed.TotalSeconds:0.0} s");
        Check(total.Elapsed.TotalSeconds < 60, "測試總時間 < 60 s");
        Console.WriteLine(fail == 0 ? "✓ timeouts 全部通過" : $"✗ timeouts {fail} 項失敗");
        return fail == 0 ? 0 : 1;
    }
}
