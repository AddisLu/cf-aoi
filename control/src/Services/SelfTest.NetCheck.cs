using System;
using System.Collections.Concurrent;
using System.Collections.Generic;
using System.Linq;
using System.Net;
using System.Net.Sockets;
using System.Text;
using System.Text.Json.Nodes;
using System.Threading.Tasks;
using CfAoiControl.Controllers;

namespace CfAoiControl.Services;

public static partial class SelfTest
{
    /// <summary>
    /// 假節點代理（短連線，一行 JSON）。handle 回 null = 連上後不回就關線（模擬代理因 ALLOW 拒絕本機）。
    /// 全部只聽 127.0.0.1；健檢裡的 192.168.x 位址只是「名字」，由 NetCheckEnv.Agent 換成這裡的埠，不會真的連出去。
    /// </summary>
    internal static (TcpListener L, int Port) FakeAgent(Func<string, JsonNode, JsonObject?> handle, ConcurrentQueue<string>? calls = null, string tag = "")
    {
        var l = new TcpListener(IPAddress.Loopback, 0);
        l.Start();
        _ = Task.Run(async () =>
        {
            while (true)
            {
                TcpClient cli;
                try { cli = await l.AcceptTcpClientAsync(); } catch { return; }
                _ = Task.Run(async () =>
                {
                    using var c = cli;
                    try
                    {
                        using var ns = c.GetStream();
                        var rd = new System.IO.StreamReader(ns, Encoding.UTF8);
                        while (await rd.ReadLineAsync() is { } line && line.Length > 0)
                        {
                            var req = JsonNode.Parse(line)!;
                            var cmd = (string?)req["cmd"] ?? "";
                            var prm = req["params"] ?? new JsonObject();
                            calls?.Enqueue($"{tag}:{cmd}:{prm.ToJsonString()}");
                            var resp = handle(cmd, prm);
                            if (resp is null) { c.Client.LingerState = new LingerOption(true, 0); return; }
                            resp["seq"] = (int?)req["seq"] ?? 0;
                            await ns.WriteAsync(Encoding.UTF8.GetBytes(resp.ToJsonString() + "\n"));
                        }
                    }
                    catch { /* 對方先斷 */ }
                });
            }
        });
        return (l, ((IPEndPoint)l.LocalEndpoint).Port);
    }

    internal static JsonObject AgentOk(JsonNode? data = null) => new() { ["status"] = "OK", ["data"] = data ?? new JsonObject() };
    internal static JsonObject AgentErr(string e) => new() { ["status"] = "ERR", ["error"] = e };
    internal static JsonNode J(string q) => JsonNode.Parse(q.Replace('\'', '"'))!;

    /// <summary>plantctl cameras[] 一筆（單引號 JSON，給 J()）。</summary>
    internal static string Cam(string ccd, string expPort, string actPort, bool ok, string zoneExp, string zoneActual = "",
                               bool moved = false, string note = "", string actualSwitch = "SW1", string fixA = "") =>
        $"{{'ccd':'{ccd}','switch':'SW1','expected_port':'{expPort}','actual_port':'{actPort}','ok':{(ok ? "true" : "false")}," +
        $"'zone_expected':'{zoneExp}','zone_actual':'{(zoneActual != "" ? zoneActual : ok ? zoneExp : "")}','moved':{(moved ? "true" : "false")}," +
        $"'note':'{note}','actual_switch':'{actualSwitch}','fix_a':'{fixA}'}}";

    /// <summary>plantctl switch_zones[]：5945 三區（左 WGE1/0/1-24、中 HGE1/0/25-32 100G、右 WGE1/0/33-56 相機）。
    /// 自測預設左邊 = 備用（測「插錯區」）；實際 plant.json 2026-12-08 起左邊也是相機（leftUse: "camera"）。</summary>
    internal static string ZonesJson(string left = "", string mid = "", string right = "", string leftUse = "spare")
    {
        static string Z(string id, string label, string shortName, string use, string pfx, int a, int b, string cams) =>
            $"{{'switch':'SW1','id':'{id}','label':'{label}','short':'{shortName}','use':'{use}','ports':[" +
            string.Join(",", Enumerable.Range(a, b - a + 1).Select(i => $"'{pfx}1/0/{i}'")) + $"],'cameras_present':[{cams}]}}";
        return "'switch_zones':[" + Z("left", "左邊小孔", "左邊", leftUse, "WGE", 1, 24, left) + "," +
               Z("mid", "中間大孔", "中間", "uplink100g", "HGE", 25, 32, mid) + "," +
               Z("right", "右邊小孔", "右邊", "camera", "WGE", 33, 56, right) + "]";
    }

    // ── 網路健檢（--selftest netcheck；不需任何節點，全部假網卡 / 假 ping / 假代理）──────────────
    private static async Task<int> NetCheckTest()
    {
        int fail = 0;
        void Check(bool ok, string what) { Console.WriteLine($"  {(ok ? "PASS" : "FAIL")} {what}"); if (!ok) fail++; }

        // 四台：上下 Grab（控制網）、上下 Spark（RDMA，經 Grab 轉送）
        var targets = new List<NetTarget>
        {
            new("GrabA", "上 Grab", "grab", "192.168.10.21", 8100, "up", "UpGrab", "192.168.10.21", 8300),
            new("GrabB", "下 Grab", "grab", "192.168.10.22", 8100, "down", "DownGrab", "192.168.10.22", 8300),
            new("IpSpark", "上 Spark", "ip", "192.168.3.1", 8200, "up", "SparkA", "192.168.3.1", 8300),
            new("IpSpark2", "下 Spark", "ip", "192.168.17.1", 8200, "down", "SparkB", "192.168.17.1", 8300),
        };
        var goodNics = new List<LocalNic> { new("乙太網路", true, new[] { "192.168.10.1/24" }), new("乙太網路 2", true, new[] { "169.254.33.4/16" }) };

        // 假代理：每台一個 handler，可依測試改內容
        string grabUpNetinfo = "{'interfaces':[{'name':'enp3s0','ipv4':['192.168.10.21/24'],'mtu':1500},{'name':'enp1s0f0np0','ipv4':['192.168.3.2/24'],'mtu':9000},{'name':'enp1s0f1np1','ipv4':['192.168.5.200/24','169.254.0.200/16'],'mtu':9000}]}";
        string grabDownNetinfo = "{'interfaces':[{'name':'enp3s0','ipv4':['192.168.10.22/24'],'mtu':1500},{'name':'enp1s0f0np0','ipv4':['192.168.17.2/24'],'mtu':9000},{'name':'enp1s0f1np1','ipv4':['192.168.4.200/24','169.254.0.200/16'],'mtu':9000}]}";
        string sparkUpNetinfo = "{'interfaces':[{'name':'enP2p1s0f0np0','ipv4':['192.168.3.1/24'],'mtu':9000},{'name':'enp1s0f1np1','ipv4':['192.168.177.12/24'],'mtu':9000}]}";
        string sparkDownNetinfo = "{'interfaces':[{'name':'enP2p1s0f0np0','ipv4':['192.168.17.1/24'],'mtu':9000}]}";
        var netinfo = new ConcurrentDictionary<string, string>
        {
            ["UpGrab"] = grabUpNetinfo, ["DownGrab"] = grabDownNetinfo, ["SparkA"] = sparkUpNetinfo, ["SparkB"] = sparkDownNetinfo,
        };
        var closeOn = new ConcurrentDictionary<string, bool>();
        string? plantJson = null;
        var calls = new ConcurrentQueue<string>();
        var listeners = new List<TcpListener>();
        var agentPorts = new Dictionary<string, int>();
        foreach (var name in new[] { "UpGrab", "DownGrab", "SparkA", "SparkB" })
        {
            var n = name;
            var (l, port) = FakeAgent((cmd, p) =>
            {
                if (closeOn.TryGetValue(n, out var c) && c) return null;
                return cmd switch
                {
                    "STATUS" => AgentOk(J("{'hostname':'h'}")),
                    "NETINFO" => AgentOk(J(netinfo[n])),
                    "ROUTES" => AgentOk(J("{'map':{'default':'192.168.3.1:18515','dests':{'192.168.17.1:18515':[38,39]}},'grab_uses_file':true}")),
                    "CAMNET" => AgentOk(J("{'devices':[{'ccd':'CCD01','reachable':true},{'ccd':'CCD02','reachable':true}]}")),
                    "PLANT" when plantJson is not null => AgentOk(J(plantJson)),
                    _ => AgentOk(),
                };
            }, calls, n);
            listeners.Add(l); agentPorts[n] = port;
        }
        var hostToAgent = targets.ToDictionary(t => t.AgentHost, t => t.Agent);

        // 環境：ping / 埠結果可依測試改
        var pingOk = new ConcurrentDictionary<string, bool>();
        var portRes = new ConcurrentDictionary<string, PortResult>();
        IReadOnlyList<LocalNic> nics = goodNics;
        bool listening = true, inProd = false;
        var env = new NetCheckEnv
        {
            Nics = () => nics,
            Ping = h => Task.FromResult((pingOk.TryGetValue(h, out var o) ? o : true, 0.4)),
            Probe = (h, p) => Task.FromResult(portRes.TryGetValue($"{h}:{p}", out var r) ? r : PortResult.Open),
            IsListening = _ => listening,
            Agent = (h, p) => new AgentClient("127.0.0.1", agentPorts[hostToAgent[h]]),
            InProduction = () => inProd,
        };
        var svc = new NetCheckService(env);
        void Reset() { nics = goodNics; listening = true; inProd = false; pingOk.Clear(); portRes.Clear(); closeOn.Clear();
                       netinfo["UpGrab"] = grabUpNetinfo; netinfo["DownGrab"] = grabDownNetinfo; netinfo["SparkA"] = sparkUpNetinfo; netinfo["SparkB"] = sparkDownNetinfo; }
        NetCheckItem? Item(NetCheckReport r, string key) => r.Items.FirstOrDefault(i => i.Key == key);

        Console.WriteLine("netcheck：全部正常");
        var rep = await svc.RunAsync(targets);
        Check(rep.Verdict == "網路正常" && !rep.HasError, $"結論「{rep.Verdict}」（err {rep.Count(NetState.Err)}、warn {rep.Count(NetState.Warn)}）");
        Check(rep.Items.Any(i => i.Layer == 6 && i.Key == "rdma:IpSpark2" && i.State == NetState.Ok && i.Actual.Contains("192.168.17.1")), "下 Spark RDMA 17.x 認得");
        Check(Item(rep, "camnic:GrabA")?.State == NetState.Ok && Item(rep, "camnic:GrabA")!.Fix.Contains("169.254.0.200"), "相機網卡 169.254.0.200 = 正常的第二位址");
        Check(rep.Items.Any(i => i.Key == "apipa" && i.State == NetState.Ok), "Control 其他網卡 169.254 → 不影響（ok）");
        Check(rep.TargetStates.Values.All(s => s == NetState.Ok) && rep.ControlState == NetState.Ok && rep.SwitchState == NetState.Ok, "拓樸全綠");
        Check(new[] { 1, 2, 3, 4, 5, 6 }.All(l => rep.Items.Any(i => i.Layer == l)), "6 層都有項目");

        Console.WriteLine("netcheck：Control 拿到 169.254（第 1 層壞 → 3/4/6 skip）");
        Reset();
        nics = new List<LocalNic> { new("乙太網路", true, new[] { "169.254.12.7/16" }) };
        int callsBefore = calls.Count;
        rep = await svc.RunAsync(targets);
        var p = rep.Primary;
        Check(p?.Layer == 1 && p.Actual == "169.254.12.7" && p.Expected == "192.168.10.1" && p.Fix.Contains("169.254"), $"主因 = 本機網卡（{p?.Actual} → {p?.Expected}）");
        Check(rep.Verdict == "Control 電腦網路沒設好", $"結論「{rep.Verdict}」");
        Check(p?.Action is { IsGuide: true } && p.Action.Steps.Any(s => s.Contains("192.168.10.1")), "幫我修 = 教學步驟（Control 自己的位址不經代理改）");
        Check(rep.Items.Where(i => i.Layer is 3 or 4 or 6).All(i => i.State == NetState.Skip), "第 3/4/6 層全部 skip");
        Check(rep.Items.Where(i => i.Layer == 2).All(i => i.State == NetState.Ok) && Item(rep, "listen")?.State == NetState.Ok, "設定檔、8787 照樣檢查（本機項目）");
        Check(calls.Count == callsBefore, "沒有連任何代理");
        Check(rep.ControlState == NetState.Err && rep.SwitchState == NetState.Skip && rep.TargetStates.Values.All(s => s == NetState.Skip), "拓樸：Control 紅、其他灰");

        Console.WriteLine("netcheck：沒接線 / 不在控制網");
        nics = new List<LocalNic> { new("乙太網路", false, Array.Empty<string>()) };
        rep = await svc.RunAsync(targets);
        Check(rep.Primary?.Cause.Contains("網路線") == true, $"沒有連線 → 網路線（{rep.Verdict}）");
        nics = new List<LocalNic> { new("乙太網路", true, new[] { "10.0.0.5/24" }) };
        rep = await svc.RunAsync(targets);
        Check(rep.Primary?.Layer == 1 && rep.Primary.Actual == "10.0.0.5", "不在控制網 → 第 1 層錯");
        nics = new List<LocalNic> { new("乙太網路", true, new[] { "192.168.10.50/24" }) };
        rep = await svc.RunAsync(targets);
        Check(Item(rep, "nic")?.State == NetState.Warn && Item(rep, "ping:GrabA")?.State == NetState.Ok, "控制網但不是 .1 → warn、照樣往下測");

        Console.WriteLine("netcheck：上 Grab ping 不通 → 它的埠 skip、上 Spark（經它轉送）skip");
        Reset();
        pingOk["192.168.10.21"] = false;
        portRes["192.168.10.21:8300"] = PortResult.Timeout;
        rep = await svc.RunAsync(targets);
        Check(Item(rep, "ping:GrabA")?.State == NetState.Err && rep.Verdict.Contains("上 Grab"), $"結論「{rep.Verdict}」");
        Check(rep.Items.Where(i => i.Target == "GrabA" && i.Layer >= 4).All(i => i.State == NetState.Skip), "上 Grab 第 4/6 層 skip");
        Check(rep.Items.Where(i => i.Target == "IpSpark" && i.Layer >= 3).All(i => i.State == NetState.Skip && i.Fix.Contains("轉送")), "上 Spark 全部 skip（經上 Grab 轉送）");
        Check(Item(rep, "ping:GrabB")?.State == NetState.Ok && Item(rep, "ping:IpSpark2")?.State == NetState.Ok, "下排照常");

        Console.WriteLine("netcheck：擋 ICMP 但埠通 → 視為正常");
        Reset();
        pingOk["192.168.10.22"] = false;
        rep = await svc.RunAsync(targets);
        Check(Item(rep, "ping:GrabB")?.State == NetState.Ok && Item(rep, "ping:GrabB")!.Actual.Contains("埠通"), "ping 不通、8300 通 → ok");

        Console.WriteLine("netcheck：Spark 不通、Grab 通 → 轉送 / 回程路由");
        Reset();
        pingOk["192.168.17.1"] = false;
        portRes["192.168.17.1:8300"] = PortResult.Timeout;
        rep = await svc.RunAsync(targets);
        Check(rep.Verdict.Contains("下 Spark") && rep.Verdict.Contains("回程路由"), $"結論「{rep.Verdict}」");

        Console.WriteLine("netcheck：全部不通 → 控制網交換機 / Control 網路線 / 網卡");
        Reset();
        foreach (var t in targets) { pingOk[t.Host] = false; portRes[$"{t.AgentHost}:8300"] = PortResult.Timeout; }
        rep = await svc.RunAsync(targets);
        Check(rep.Verdict.Contains("控制網交換機") && rep.Verdict.Contains("網路線") && rep.SwitchState == NetState.Err, $"結論「{rep.Verdict}」");

        Console.WriteLine("netcheck：refused 與逾時分開判讀");
        Reset();
        portRes["192.168.3.1:8200"] = PortResult.Refused;
        portRes["192.168.10.22:8100"] = PortResult.Timeout;
        rep = await svc.RunAsync(targets);
        var refused = Item(rep, "port:IpSpark:8200");
        var timeout = Item(rep, "port:GrabB:8100");
        Check(refused?.State == NetState.Err && refused.Fix.Contains("沒在跑") && refused.Action?.Kind == "restart"
              && (string?)refused.Action.Params?["unit"] == "cfaoi-ip-production", $"refused → 程式沒在跑、幫我修 = 重啟（{refused?.Fix}）");
        Check(timeout?.State == NetState.Err && timeout.Fix.Contains("防火牆") && timeout.Action?.IsGuide == true, $"逾時 → 防火牆或卡住（{timeout?.Fix}）");
        Check(rep.Verdict.Contains("上 Spark") || rep.Verdict.Contains("下 Grab"), $"結論「{rep.Verdict}」");

        Console.WriteLine("netcheck：代理埠被拒 → 第 6 層 skip");
        Reset();
        portRes["192.168.10.22:8300"] = PortResult.Refused;
        rep = await svc.RunAsync(targets);
        Check(Item(rep, "port:GrabB:8300")?.Fix.Contains("節點代理") == true && rep.Items.Where(i => i.Target == "GrabB" && i.Layer == 6).All(i => i.State == NetState.Skip),
              "代理沒在跑 → 經代理檢查 skip");

        Console.WriteLine("netcheck：代理直接斷線 → 可能 ALLOW 沒放行本機");
        Reset();
        closeOn["SparkB"] = true;
        rep = await svc.RunAsync(targets);
        var allow = Item(rep, "allow:IpSpark2");
        Check(allow?.State == NetState.Err && allow.Fix.Contains("ALLOW") && rep.Verdict.Contains("ALLOW"), $"判讀：{allow?.Fix}（結論「{rep.Verdict}」）");

        Console.WriteLine("netcheck：MTU / RDMA 舊位址 → 可自動修（NETSET 試套用）");
        Reset();
        netinfo["DownGrab"] = grabDownNetinfo.Replace("'192.168.17.2/24'],'mtu':9000", "'192.168.6.2/24'],'mtu':1500");
        rep = await svc.RunAsync(targets);
        var rd = Item(rep, "rdma:GrabB");
        Check(rd?.State == NetState.Err && rd.Expected == "192.168.17.2/24" && rd.Action?.Kind == "netset"
              && rd.Action.Params?["ipv4"]?.AsArray().Select(x => (string?)x).Contains("192.168.17.2/24") == true, $"6.x → 17.x（{rd?.Actual} → {rd?.Expected}）");
        var mtu = Item(rep, "mtu:GrabB");
        Check(mtu?.State == NetState.Err && (int?)mtu.Action?.Params?["mtu"] == 9000 && mtu.Action!.Agent == "DownGrab", $"MTU 1500 → 9000（{mtu?.Actual}）");
        netinfo["DownGrab"] = grabDownNetinfo.Replace(",'169.254.0.200/16'", "");
        rep = await svc.RunAsync(targets);
        Check(Item(rep, "camnic:GrabB")?.State == NetState.Warn, "相機網卡少了 169.254.0.200 → warn");

        Console.WriteLine("netcheck：生產中 → 不掃相機；8787 沒在聽");
        Reset();
        inProd = true; listening = false;
        int before = calls.Count(c => c.Contains(":CAMNET:"));
        rep = await svc.RunAsync(targets);
        Check(Item(rep, "camnet:GrabA")?.State == NetState.Skip && calls.Count(c => c.Contains(":CAMNET:")) == before, "生產中略過 CAMNET");
        Check(Item(rep, "listen")?.State == NetState.Err && rep.Verdict.Contains("上位機"), $"8787 沒在聽（{rep.Verdict}）");

        Console.WriteLine("netcheck：接線（④，經 Grab 代理 PLANT）");
        Reset();
        rep = await svc.RunAsync(targets);
        Check(Item(rep, "wiring")?.State == NetState.Skip && rep.Wiring is null && rep.Verdict == "網路正常", "沒有接線資料 → skip，不影響結論");
        plantJson = "{'rc':1,'result':{'ok':false,'summary':'2 處接線不一致','can_auto_fix':true," +
            "'links':[{'grab':'UpGrab','grab_label':'上 Grab','expected_peer':'spark-02','expected_label':'上 Spark','actual_peer':'spark-03','actual_label':'下 Spark','ok':false}," +
            "{'grab':'DownGrab','grab_label':'下 Grab','expected_peer':'spark-03','expected_label':'下 Spark','actual_peer':'spark-02','actual_label':'上 Spark','ok':false}],'cameras':[],'changes':[]}}";
        rep = await svc.RunAsync(targets);
        var wi = Item(rep, "wiring");
        Check(wi?.State == NetState.Err && rep.Wiring?.Swapped == true && rep.Verdict.Contains("100G 線對調") && wi.Action?.Kind == "wiring",
              $"100G 對調 → {rep.Verdict}（{wi?.Actual}）");
        // 相機以區為準（Addis 12-06：5945 右邊整排「1G 隨便插」）：同區換孔 = 綠、別區 = 紅、別台交換機 = 紅
        plantJson = "{'rc':0,'result':{'ok':true,'links':[],'cameras':[" +
            Cam("CCD05", "WGE1/0/35", "WGE1/0/50", true, "右邊小孔", moved: true, note: "CCD05 在右邊換了孔") + "," +
            Cam("CCD38", "", "WGE1/0/40", true, "右邊小孔") + "]," + ZonesJson(right: "'CCD05','CCD38'") + ",'changes':[]}}";
        rep = await svc.RunAsync(targets);
        Check(Item(rep, "wiring")?.State == NetState.Ok && Item(rep, "wiring")!.Actual.Contains("CCD05 在右邊換了孔") && rep.Verdict == "網路正常"
              && rep.Wiring is { HasMismatch: false } && rep.Wiring.MovedCameras.Single().Ccd == "CCD05",
              $"同區換孔（右邊 /35 → /50）→ 綠、不算錯（{Item(rep, "wiring")?.Actual}）");
        plantJson = "{'rc':1,'result':{'ok':false,'links':[],'cameras':[" +
            Cam("CCD12", "", "WGE1/0/5", false, "右邊小孔", zoneActual: "左邊小孔", fixA: "改插右邊小孔任一空孔") + "]," +
            ZonesJson(left: "'CCD12'") + ",'changes':[]}}";
        rep = await svc.RunAsync(targets);
        Check(Item(rep, "wiring")?.State == NetState.Err && rep.Verdict.Contains("CCD12 插在左邊小孔 → 改插右邊小孔任一空孔")
              && rep.Wiring!.Zones.Count == 3 && !rep.Verdict.Contains("應在"), $"插到別區（左邊小孔）→ 紅：{rep.Verdict}");
        plantJson = "{'rc':1,'result':{'ok':false,'links':[],'cameras':[" +
            Cam("CCD12", "", "WGE1/0/40", false, "右邊小孔", zoneActual: "右邊小孔", actualSwitch: "SW2") + "]," + ZonesJson() + ",'changes':[]}}";
        rep = await svc.RunAsync(targets);
        Check(Item(rep, "wiring")?.State == NetState.Err && rep.Verdict.Contains("CCD12 插在另一台交換機 SW2（右邊小孔） → 改插 SW1 右邊小孔任一空孔"),
              $"插到另一台交換機（同名區也算錯）→ 紅：{rep.Verdict}");
        plantJson = "{'rc':0,'result':{'ok':true,'links':[],'cameras':[],'changes':[{'ccd':'CCD07','kind':'serial_changed','old_serial':'A1','new_serial':'B2'}]}}";
        rep = await svc.RunAsync(targets);
        Check(Item(rep, "wiring")?.State == NetState.Warn && Item(rep, "wiring")!.Actual.Contains("CCD07 序號變了"), "序號改變 → 新硬體（warn）");
        plantJson = null;

        Console.WriteLine("netcheck：設定檔");
        Reset();
        var bad = targets.Select(t => t.Key == "IpSpark2" ? t with { Host = "192.168.6.1" } : t).ToList();
        rep = await svc.RunAsync(bad);
        Check(Item(rep, "cfg:IpSpark2")?.State == NetState.Err && rep.Items.Where(i => i.Target == "IpSpark2" && i.Layer >= 3).All(i => i.State == NetState.Skip),
              "設定檔 6.x → 錯，這台後面 skip");
        rep = await svc.RunAsync(new List<NetTarget>());
        Check(rep.Primary?.Key == "cfg", "沒有節點 → 設定檔錯");

        Console.WriteLine("netcheck：網段用途（裝機設定 ⓪ 共用）");
        Check(ViewModels.HostNicItem.Purpose(new() { "192.168.177.12/24" }) == "ip ↔ ip", "192.168.177.x = ip ↔ ip（舊版比對不到）");
        Check(ViewModels.HostNicItem.Purpose(new() { "192.168.178.13/24" }) == "ip ↔ ip", "192.168.178.x = ip ↔ ip");
        Check(ViewModels.HostNicItem.Purpose(new() { "192.168.17.2/24" }).StartsWith("RDMA"), "192.168.17.x = RDMA");
        Check(ViewModels.HostNicItem.Purpose(new() { "192.168.6.2/24" }).Contains("舊"), "192.168.6.x = RDMA 舊位址");
        Check(ViewModels.HostNicItem.Purpose(new() { "192.168.5.200/24", "169.254.0.200/16" }) == "相機（上排）", "相機網卡（5.200 + 169.254）= 相機");
        Check(ViewModels.HostNicItem.Purpose(new() { "169.254.9.9/16" }).Contains("169.254"), "只有 169.254 = 沒設 IP");

        Console.WriteLine("netcheck：NETSET 試套用規則（Control 自己連線用的網卡）");
        Check(NetSetPolicy.Decide(false, true) == (false, ""), "不是 Control 的網卡 → 照常，不帶 allow");
        Check(NetSetPolicy.Decide(true, false) == (true, ""), "Control 的網卡、只改 MTU → 帶 allow_control_iface");
        Check(NetSetPolicy.Decide(true, true).BlockHint.Contains("一定被還原"), "Control 的網卡、改位址 → 擋下（必定被還原）");
        fail += await HostsNetEditPolicyTest();
        fail += await WiringVmTest();

        foreach (var l in listeners) l.Stop();
        Console.WriteLine(fail == 0 ? "✓ netcheck 全部通過" : $"✗ netcheck {fail} 項失敗");
        return fail == 0 ? 0 : 1;
    }

    /// <summary>④ 接線檢查畫面：埠格子、自動設定好（先確認、生產中先問）、教我改回（插完重查）、設定新相機、停用時不套用。</summary>
    private static async Task<int> WiringVmTest()
    {
        int fail = 0;
        void Check(bool ok, string what) { Console.WriteLine($"  {(ok ? "PASS" : "FAIL")} {what}"); if (!ok) fail++; }
        Console.WriteLine("netcheck：④ 接線檢查畫面");
        var calls = new ConcurrentQueue<string>();
        var fixedUp = false;
        // CCD12 插到左邊小孔（錯區）、CCD05 在右邊換了孔（不算錯）、CCD38 在右邊（對）；沒給 teach_steps → Control 依區產生
        var bad = "{'rc':1,'result':{'ok':false,'can_auto_fix':true,'links':[],'cameras':[" +
                  Cam("CCD12", "", "WGE1/0/2", false, "右邊小孔", zoneActual: "左邊小孔", fixA: "改插右邊小孔任一空孔") + "," +
                  Cam("CCD05", "WGE1/0/35", "WGE1/0/50", true, "右邊小孔", moved: true, note: "CCD05 在右邊換了孔") + "," +
                  Cam("CCD38", "", "WGE1/0/40", true, "右邊小孔") + "]," +
                  ZonesJson(left: "'CCD12'", right: "'CCD05','CCD38'") + ",'changes':[{'ccd':'CCD07','kind':'serial_changed'}]}}";
        var good = "{'rc':0,'result':{'ok':true,'links':[],'cameras':[],'changes':[]}}";
        var applyResp = "{'rc':1,'result':{'ok':false,'rolled_back':true,'message':'交換機沒回應'}}";
        var (l, port) = FakeAgent((cmd, p) => cmd != "PLANT" ? AgentOk()
            : (string?)p["action"] == "apply" ? AgentOk(J(applyResp))
            : AgentOk(J(fixedUp ? good : bad)), calls, "UpGrab");
        try
        {
            var svc = AppServices.DesignTime();
            var env = new NetCheckEnv { Agent = (_, _) => new AgentClient("127.0.0.1", port) };
            var vm = new ViewModels.AssistantViewModel(svc, new AssistantService(svc, (_, _) => new AgentClient("127.0.0.1", port)), env);
            var w = WiringReport.Parse(J(bad))!;
            w.AgentHost = "192.168.10.21"; w.AgentPort = 8300;
            vm.ShowWiring(w);
            var zl = vm.WiringZoneLeft; var zm = vm.WiringZoneMid; var zr = vm.WiringZoneRight;
            Check(vm.WiringHasZones && zl?.Zone.Id == "left" && zm?.Zone.Id == "mid" && zr?.Zone.Id == "right" && vm.WiringZoneSwitch == "SW1",
                  "② 交換機分三區：左 / 中 / 右（照埠號排）");
            Check(zl!.HasBad && zl.Slots.Count == 24 && zl.Slots.Single(s => s.Role == "bad") is { Port: "WGE1/0/2", Ccd: "CCD12" } && !zm!.HasBad && zm.IsNarrow,
                  "錯的那台以紅點標在它現在的區（左邊小孔 WGE1/0/2），左區紅框");
            Check(zr!.IsCamera && !zr.HasBad && zr.Header.Contains("相機哪個都可以")
                  && zr.Slots.Where(s => s.Role == "cam").Select(s => s.Port).OrderBy(p => p).SequenceEqual(new[] { "WGE1/0/40", "WGE1/0/50" })
                  && zr.Slots.Count(s => s.Role == "free") == 22, "右邊小孔綠框：有相機的孔淡綠、空孔虛框");
            Check(vm.WiringBadRows.Single() == new ViewModels.WiringBadRow("CCD12", "CCD12 插在左邊小孔", "改插右邊小孔任一空孔")
                  && vm.WiringCamTitle == "相機插到錯的區" && vm.WiringHasChange && vm.WiringChangeText.Contains("CCD07"),
                  "CCD12 插在左邊小孔 → 改插右邊小孔任一空孔；新硬體列 CCD07");
            Check(vm.WiringMoved.SequenceEqual(new[] { "CCD05 在右邊換了孔 → 已自動更新（不用處理）" }) && vm.Wiring!.BadCameras.Count() == 1,
                  "同區換孔 → 綠色一行「CCD05 在右邊換了孔 → 已自動更新（不用處理）」，不算錯");
            Check(!vm.WiringBadRows.Any(r => r.Wrong.Contains("應在") || r.Fix.Contains("應在") || r.Wrong.Contains("WGE")),
                  "沒有「在 41 → 應在 35」那種逐孔對比");
            vm.AutoFixWiringCommand.Execute(null);
            Check(vm.WiringAwaitingConfirm && !calls.Any(c => c.Contains("\"apply\"")), "自動設定好 → 先確認，還沒送");
            svc.LastGrabStartAt = DateTime.Now;
            vm.CancelWiringCommand.Execute(null);
            vm.AutoFixWiringCommand.Execute(null);
            Check(!vm.WiringAwaitingConfirm && vm.WiringMessage.Contains("生產中") && !calls.Any(c => c.Contains("\"apply\"")),
                  "生產中：擋住自動設定、不送 apply（與設定頁一致，12-06 審查）");
            svc.LastGrabStartAt = DateTime.MinValue;
            vm.AutoFixWiringCommand.Execute(null);                 // 停線時開確認框
            svc.LastGrabStartAt = DateTime.Now;                    // 確認框開著期間開始生產
            await vm.ConfirmWiringCommand.ExecuteAsync(null);
            Check(!calls.Any(c => c.Contains("\"apply\"")) && vm.WiringMessage.Contains("生產中"),
                  "確認框開著期間開始生產 → 按確認也不送 apply（覆核 A：送出當下再判斷）");
            svc.LastGrabStartAt = DateTime.MinValue;
            vm.AutoFixWiringCommand.Execute(null);
            await vm.ConfirmWiringCommand.ExecuteAsync(null);
            var ap = calls.FirstOrDefault(c => c.Contains("\"apply\"")) ?? "";
            Check(ap.Contains("\"confirm\":true") && ap.Contains("\"fix\":\"wiring\""), "確認後才送 apply（confirm=true、fix=wiring）");
            Check(vm.WiringMessage.Contains("已自動復原") && calls.Last().Contains("check_wiring"), $"失敗 → 已自動復原、自動重查（{vm.WiringMessage}）");
            applyResp = "{'rc':0,'result':{'ok':true,'verify':{'ok':true,'note':'已取一張影像確認'}}}";
            vm.SetupNewCameraCommand.Execute(null);
            await vm.ConfirmWiringCommand.ExecuteAsync(null);
            Check(calls.Any(c => c.Contains("\"new_camera\"") && c.Contains("CCD07") && c.Contains("\"confirm\":true")) && vm.WiringMessage.Contains("已取一張影像確認"),
                  $"設定新相機 → apply new_camera CCD07、完成後取像確認（{vm.WiringMessage}）");
            vm.StartTeachCommand.Execute(null);
            Check(vm.Teaching && vm.TeachFrom == "左邊小孔" && vm.TeachTo == "右邊小孔" && vm.TeachIsLast
                  && vm.TeachStepText == "把 CCD12 的線從左邊小孔拔下，插到右邊小孔任一空孔", $"教我改回（以區為準）：{vm.TeachStepText}");
            fixedUp = true;
            int n = calls.Count(c => c.Contains("check_wiring"));
            await vm.TeachDoneCommand.ExecuteAsync(null);
            Check(!vm.Teaching && calls.Count(c => c.Contains("check_wiring")) == n + 1 && !vm.WiringMismatch && vm.WiringMessage == "接線都對了", "插完自動重查 → 接線都對了");
            vm.ShowWiring(w);
            vm.Service.SetDisabled(true);
            int a0 = calls.Count(c => c.Contains("\"apply\""));
            vm.AutoFixWiringCommand.Execute(null);
            Check(!vm.WiringAwaitingConfirm && calls.Count(c => c.Contains("\"apply\"")) == a0, "停用中不套用");
            Check(WiringReport.Parse(J("{'rc':0,'result':{}}")) is null && WiringReport.Parse(null) is null, "沒資料 → null");

            // 插到另一台交換機：同名區也算錯；三區畫宣告那台（SW1），SW1 上沒有紅點，文字講 SW2
            var other = WiringReport.Parse(J("{'rc':1,'result':{'ok':false,'links':[],'cameras':[" +
                Cam("CCD12", "", "WGE1/0/40", false, "右邊小孔", zoneActual: "右邊小孔", actualSwitch: "SW2") + "]," + ZonesJson() + ",'changes':[]}}"))!;
            vm.ShowWiring(other);
            Check(vm.WiringBadRows.Single() == new ViewModels.WiringBadRow("CCD12", "CCD12 插在另一台交換機 SW2（右邊小孔）", "改插 SW1 右邊小孔任一空孔")
                  && vm.WiringZoneSwitch == "SW1" && vm.WiringZones.All(z => !z.HasBad),
                  $"插到另一台交換機 → {vm.WiringBadRows.FirstOrDefault()?.Wrong} → {vm.WiringBadRows.FirstOrDefault()?.Fix}");
            Check(other.Steps.Single().Text == "把 CCD12 的線從另一台交換機 SW2（右邊小孔）拔下，插到 SW1 右邊小孔任一空孔",
                  $"另一台交換機的教學：{other.Steps.Single().Text}");

            // 只有同區換孔：接線都對了（綠），第 ② 塊只列綠色一行
            var movedOnly = WiringReport.Parse(J("{'rc':0,'result':{'ok':true,'links':[],'cameras':[" +
                Cam("CCD05", "WGE1/0/35", "WGE1/0/50", true, "右邊小孔", moved: true, note: "CCD05 在右邊換了孔") + "]," +
                ZonesJson(right: "'CCD05'") + ",'changes':[]}}"))!;
            vm.ShowWiring(movedOnly);
            Check(!vm.WiringMismatch && !vm.WiringHasCams && vm.WiringHasMoved && vm.WiringCamTitle.Contains("不用處理") && movedOnly.Steps.Count == 0,
                  "只有同區換孔 → 接線都對了、沒有教學步驟、綠色一行");

            // 舊 plantctl（沒有分區欄位）→ 不畫三區，仍可讀
            var old = WiringReport.Parse(J("{'rc':1,'result':{'ok':false,'links':[],'cameras':[{'ccd':'CCD12','switch':'SW1','expected_port':'35','actual_port':'41','ok':false}],'changes':[]}}"))!;
            vm.ShowWiring(old);
            Check(!vm.WiringHasZones && vm.WiringBadRows.Single().Wrong == "CCD12 插在 41" && old.Steps.Single().FromPort == "41",
                  "舊 plantctl 沒有 switch_zones → 不畫三區、文字照舊可讀");
        }
        finally { l.Stop(); }
        return fail;
    }

    /// <summary>裝機設定 ⓪「設定網口」：Control 的網卡改位址 → 不送 apply；只改 MTU → 帶 allow_control_iface。</summary>
    private static async Task<int> HostsNetEditPolicyTest()
    {
        int fail = 0;
        void Check(bool ok, string what) { Console.WriteLine($"  {(ok ? "PASS" : "FAIL")} {what}"); if (!ok) fail++; }
        var calls = new ConcurrentQueue<string>();
        var (l, port) = FakeAgent((cmd, p) =>
        {
            if (cmd != "NETSET") return AgentOk();
            bool allowFlag = (bool?)p["allow_control_iface"] == true;
            if ((bool?)p["apply"] == true) return AgentOk(J("{'token':'t1','rollback_in_s':120}"));
            return AgentOk(new JsonObject
            {
                ["ok"] = allowFlag, ["would_cut_control"] = true,
                ["problems"] = allowFlag ? new JsonArray() : new JsonArray("Control 就是經 enp3s0 連到這台"), ["warnings"] = new JsonArray(),
            });
        }, calls, "UpGrab");
        var tmp = System.IO.Path.Combine(System.IO.Path.GetTempPath(), "cfaoi_netedit_" + Guid.NewGuid().ToString("N")[..8]);
        System.IO.Directory.CreateDirectory(tmp);
        try
        {
            var svc = AppServices.DesignTime();
            svc.Config.Agents.Clear();
            var vm = new ViewModels.SetupViewModel(svc, Array.Empty<(string, AgentClient)>(), System.IO.Path.Combine(tmp, "setup.json"))
            { ConfigBasePath = tmp, AgentOverride = _ => new AgentClient("127.0.0.1", port) };
            var card = new ViewModels.HostCardItem(vm, "上排 Grab", "UpGrab", "GrabA", Avalonia.Media.Brushes.Blue);
            var nic = new ViewModels.HostNicItem(card, (JsonObject)J("{'name':'enp3s0','ipv4':['192.168.10.21/24'],'mtu':1500,'operstate':'up'}"));
            vm.BeginNetEdit(nic);
            vm.NetEditIp = "192.168.10.31/24";
            await vm.ValidateNetEditCommand.ExecuteAsync(null);
            Check(!vm.NetEditCanApply && vm.NetEditCheck.Contains("一定被還原") && vm.NetEditCheck.Contains("1. "), $"改位址 → 擋下 + 教學步驟（{vm.NetEditCheck.Split('\n')[0]}）");
            await vm.ApplyNetEditCommand.ExecuteAsync(null);
            Check(!calls.Any(c => c.Contains("\"apply\":true")), "沒有送出試套用");
            vm.BeginNetEdit(nic);
            vm.NetEditIp = "192.168.10.21/24"; vm.NetEditMtu = "9000";
            await vm.ValidateNetEditCommand.ExecuteAsync(null);
            Check(vm.NetEditCanApply, $"只改 MTU → 可以套用（{vm.NetEditCheck.Split('\n')[0]}）");
            await vm.ApplyNetEditCommand.ExecuteAsync(null);
            Check(calls.Any(c => c.Contains("\"apply\":true") && c.Contains("\"allow_control_iface\":true")) && vm.NetEditPending, "試套用帶 allow_control_iface");
        }
        finally { l.Stop(); try { System.IO.Directory.Delete(tmp, true); } catch { } }
        return fail;
    }
}
