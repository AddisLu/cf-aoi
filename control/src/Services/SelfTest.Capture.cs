using System;
using System.Collections.Concurrent;
using System.IO;
using System.Linq;
using System.Net.Sockets;
using System.Text.Json.Nodes;
using System.Threading.Tasks;
using CfAoiControl.Controllers;
using CfAoiControl.Models;
using CfAoiControl.ViewModels;

namespace CfAoiControl.Services;

public static partial class SelfTest
{
    // ── 裝機設定「取像與看圖」（2026-12-29）──────────────────────────────────────
    //   假的兩台 Grab / 兩台 ip / 兩個 ip 代理，走一次「套用」：停止 → 存設定 → 解除唯讀 → LOAD_RECIPE → 預熱。
    //   用法：--selftest capture（只聽 127.0.0.1，不連機台）
    private static async Task<int> CaptureTest()
    {
        int fail = 0;
        void Check(bool ok, string what, string more = "") { Console.WriteLine($"  {(ok ? "✓" : "✗ FAIL")} {what}{(ok ? "" : "　" + more)}"); if (!ok) fail++; }

        var calls = new ConcurrentQueue<string>();
        var idleDown = false; var idleUp = false; var stopFails = false; var locked = true; var freeTb = 2.28; var oldIp = false;
        JsonObject? Grab(string tag, string cmd, JsonNode p)
        {
            if (cmd == "GRAB_STOP" && stopFails && tag == "down") return AgentErr("stuck");
            if (cmd is "GRAB_ARM" or "GRAB_START" && (tag == "down" ? idleDown : idleUp))
            {
                var e = AgentErr("停用 10 台後要求台數為 0，拒絕 ARM（至少要留一台）（已停用 cam_id [29]）");
                e["detail"] = new JsonObject { ["kind"] = "cam_count", ["requested"] = 0, ["available"] = 0 };
                return e;
            }
            return AgentOk(new JsonObject { ["cams"] = tag == "down" ? 8 : 21 });
        }
        JsonObject? Ip(string cmd, JsonNode p)
        {
            var r = AgentOk();
            if (cmd == "CHECK_HEALTH" && !oldIp) r["source_save"] = new JsonObject { ["on"] = true, ["passes"] = 3, ["limit"] = 3, ["stopped"] = "limit" };
            return r;
        }
        JsonObject? Agent(int[] ccds, string cmd, JsonNode p)
        {
            if (cmd != "IMAGES") return AgentErr("不支援的命令");
            if ((string?)p["action"] == "unlock") locked = false;
            return AgentOk(new JsonObject
            {
                ["total"] = 4.03e12, ["free"] = freeTb * 1e12, ["writable"] = !locked,
                ["last_ccds"] = new JsonArray(ccds.Select(c => (JsonNode)c).ToArray()),
            });
        }
        var gUp = FakeAgent((c, p) => Grab("up", c, p), calls, "gUp"); var gDn = FakeAgent((c, p) => Grab("down", c, p), calls, "gDn");
        var iUp = FakeAgent(Ip, calls, "iUp"); var iDn = FakeAgent(Ip, calls, "iDn");
        var upCcd = Enumerable.Range(1, 18).Concat(new[] { 26, 27, 28 }).ToArray(); var dnCcd = new[] { 19, 29, 30, 31, 34, 35, 36, 37 };
        var aUp = FakeAgent((c, p) => Agent(upCcd, c, p), calls, "aUp"); var aDn = FakeAgent((c, p) => Agent(dnCcd, c, p), calls, "aDn");

        var dir = Path.Combine(Path.GetTempPath(), "cfaoi_capture_test_" + Environment.ProcessId);
        Directory.CreateDirectory(dir);
        File.WriteAllText(Path.Combine(dir, "appsettings.json"), "{ \"ActiveIpNode\": \"IpSpark\", \"Grab\": { \"FramesPerPanel\": 0 } }");
        var svc = AppServices.Build();
        svc.Config.ActiveIpNode = "IpOffline"; svc.Config.ExtraIpNodes = new() { "IpSpark2" }; svc.Config.ExtraGrabNodes = new() { "GrabB" };
        svc.Config.Agents = new()
        {
            new() { Name = "UpGrab", Role = "grab", Host = "127.0.0.1", Port = 1 }, new() { Name = "DownGrab", Role = "grab", Host = "127.0.0.1", Port = 1 },
            new() { Name = "spark-02", Role = "ip", Host = "127.0.0.1", Port = aUp.Port }, new() { Name = "spark-03", Role = "ip", Host = "127.0.0.1", Port = aDn.Port },
        };
        var bypass = Enumerable.Range(20, 6).Concat(new[] { 32, 33 }).Concat(Enumerable.Range(38, 18)).ToList();
        svc.Config.Grab.BypassCcds = bypass.ToList(); svc.Config.Grab.FramesPerPanel = 58;
        svc.Config.ShareSetting = new ShareSettingModel();
        var con = svc.Connection;
        await con.Ip.ConnectAsync("127.0.0.1", iUp.Port); await con.Grab.ConnectAsync("127.0.0.1", gUp.Port);
        var xi = new ConnectionManager.IpNodeLink { Name = "IpSpark2" }; await xi.Client.ConnectAsync("127.0.0.1", iDn.Port); con.ExtraIps.Add(xi);
        var xg = new ConnectionManager.GrabNodeLink { Name = "GrabB" }; await xg.Client.ConnectAsync("127.0.0.1", gDn.Port); con.ExtraGrabs.Add(xg);

        var model = MachineSetupModel.Default(svc.Config);
        var vm = new SetupCaptureViewModel(svc, model) { ConfigBasePath = dir };
        CapCam Cam(int c) => vm.Modules.SelectMany(m => m.Cams).First(x => x.Cam == c);
        int On() => vm.Modules.SelectMany(m => m.Cams).Count(c => c.On);
        string[] Take() { var a = calls.ToArray(); calls.Clear(); return a; }

        Check(On() == 29 && !Cam(20).On && Cam(1).On && !vm.Dirty, "開頁帶出目前的停用清單（看 29 支）", $"{On()} dirty={vm.Dirty}");
        await vm.RefreshStatusAsync();
        Check(vm.HostOf(19) == 1 && vm.HostOf(26) == 0 && vm.HostOf(30) == 1 && vm.HostOf(20) == 0 && vm.HostOf(40) == 1, "相機走哪一組 Grab・ip：以實際存到的圖為準（C1 在下）");
        Check(Math.Abs(vm.Ips[0].PassGb - 49.9) < 0.1 && Math.Abs(vm.Ips[1].PassGb - 19.0) < 0.1 && vm.Ips[0].PassesLeft == 33, "一趟容量 49.9 / 19.0 GB、上 ip 還能存 33 趟", $"{vm.Ips[0].PassGb:0.0}/{vm.Ips[1].PassGb:0.0}/{vm.Ips[0].PassesLeft}");
        Take();

        // 正常套用
        vm.SaveOn = true; vm.SavePasses = 3;
        Check(vm.Dirty, "改了還沒套用 → 有提示");
        await vm.ApplyAsync(false);
        var got = Take().Where(c => !c.Contains("CHECK_HEALTH") && !c.Contains("\"space\"")).ToArray();
        var order = got.Select(c => c.Split(':')[0] + ":" + c.Split(':')[1]).ToArray();
        int First(string s) => Array.IndexOf(order, s); int Last(string s) => Array.LastIndexOf(order, s);
        Check(vm.ApplyOk && !vm.Dirty, "套用成功", vm.ApplyText);
        Check(First("gUp:GRAB_STOP") >= 0 && First("gDn:GRAB_STOP") >= 0 && Math.Max(First("gUp:GRAB_STOP"), First("gDn:GRAB_STOP")) < First("aUp:IMAGES")
              && Last("aDn:IMAGES") < Math.Min(First("iUp:LOAD_RECIPE"), First("iDn:LOAD_RECIPE"))
              && Math.Max(First("iUp:LOAD_RECIPE"), First("iDn:LOAD_RECIPE")) < Math.Min(First("gUp:GRAB_ARM"), First("gDn:GRAB_ARM")),
              "順序：停止 → 解除唯讀 → 配方 → 預熱", string.Join(" ", order));
        var load = JsonNode.Parse(got.First(c => c.StartsWith("iUp:LOAD_RECIPE")).Split(':', 3)[2])!;
        var token = (string?)load["share_flags"]?["save_source_token"];
        Check((bool?)load["share_flags"]?["save_source_image"] == true && (int?)load["share_flags"]?["save_source_passes"] == 3 && token?.Length > 10, "ip 收到：存圖、3 趟、計數代號", load["share_flags"]?.ToJsonString() ?? "");
        var arm = JsonNode.Parse(got.First(c => c.StartsWith("gUp:GRAB_ARM")).Split(':', 3)[2])!;
        Check((arm["disabled"] as JsonArray)?.Count == bypass.Count && (load["bypass_cams"] as JsonArray)?.Count == bypass.Count, "停用清單同時送 Grab 和 ip");
        var re = ConfigLoader.Load(dir);
        Check(re.Grab.FramesPerPanel == 58 && re.Grab.BypassCcds.Count == bypass.Count && re.ShareSetting is { SaveSourceImage: true, SaveSourcePasses: 3 } && re.ActiveIpNode == "IpSpark", "設定存檔，重開還在，其他設定沒動");
        Check(vm.Ips[0].StateText.Contains("存滿 3 趟"), "顯示 ip 已自動停", vm.Ips[0].StateText);

        // 上位正在取像 → 先問
        svc.LastGrabStartAt = DateTime.Now;
        await vm.ApplyAsync(false);
        Check(vm.AskStop && Take().All(c => !c.Contains("GRAB_STOP")), "上位取像中 → 先問，不直接打斷");
        await vm.ApplyAsync(true);
        Check(vm.ApplyOk && !vm.AskStop && svc.Config.ShareSetting.SaveSourceToken != token, "按「停止並套用」→ 完成、重新計數", vm.ApplyText);
        svc.LastGrabStartAt = DateTime.MinValue;

        // 只看上排一組 → 下 Grab 全部停用，不算失敗
        vm.PickCommand.Execute("none"); vm.ToggleModuleCommand.Execute(vm.Modules[0]);
        Check(On() == 6 && vm.Ips[1].PassGb == 0 && Math.Abs(vm.Ips[0].PassGb - 14.25) < 0.1, "只看 M1 六支：一趟 14.3 GB", $"{On()} {vm.Ips[0].PassGb}");
        idleDown = true;
        await vm.ApplyAsync(false);
        Check(vm.ApplyOk && svc.IdleGrabs.ContainsKey("GrabB") && vm.ApplyText.Contains("不取像"), "下 Grab 沒有要看的相機 → 不取像、不算失敗", vm.ApplyText);
        var fp = new TcpListener(System.Net.IPAddress.Loopback, 0); fp.Start(); int port = ((System.Net.IPEndPoint)fp.LocalEndpoint).Port; fp.Stop();
        using (var up = new UpstreamServer(port))
        {
            UpstreamWiring.Bind(up, svc);
            Check(await up.OnGrabStart!("40000"), "上位 CF_GRAB_START → 仍回成功（只有上 Grab 取像）", up.LastError);
            idleUp = true;
            Check(!await up.OnGrabStart!("40000"), "兩台都沒有相機 → 回失敗（不假成功）");
            idleUp = false;
        }
        idleUp = true; await vm.ApplyAsync(true);
        Check(vm.ApplyBad, "兩台都沒有相機 → 套用失敗", vm.ApplyText);
        idleUp = idleDown = false; svc.LastGrabStartAt = DateTime.MinValue;

        // 擋下來的情況
        vm.PickCommand.Execute("none"); Take(); await vm.ApplyAsync(false);
        Check(vm.ApplyBad && Take().Length == 0, "一支都沒選 → 擋下、不送命令", vm.ApplyText);
        vm.PickCommand.Execute("up"); freeTb = 0.62; await vm.ApplyAsync(false);
        Check(vm.ApplyBad && vm.ApplyText.Contains("硬碟不夠") && Take().All(c => !c.Contains("GRAB_STOP")), "硬碟不夠一趟 → 擋下", vm.ApplyText);
        freeTb = 2.28; stopFails = true; await vm.ApplyAsync(false);
        Check(vm.ApplyBad && Take().All(c => !c.Contains("LOAD_RECIPE")), "Grab 停不下來 → 不往下做", vm.ApplyText);
        stopFails = false; oldIp = true; await vm.RefreshStatusAsync();
        Check(vm.Ips[0].Warn && vm.Ips[0].StateText.Contains("舊版 ip"), "舊版 ip → 提醒不會自動停", vm.Ips[0].StateText);

        // 兩台 ip 的趟次合併
        JsonNode P(double t, int files) => new JsonObject { ["id"] = $"C0C67783-{(long)(t * 1e9)}", ["time"] = $"t{t}", ["total"] = 58, ["files"] = files, ["expected"] = 58, ["ccds"] = new JsonArray(1) };
        var mg = SetupCaptureViewModel.Merge(new[] { (0, P(1000, 58)), (1, P(1001, 58)), (0, P(1053.5, 50)), (1, P(1054, 58)), (0, P(1107, 58)) });
        Check(mg.Count == 3 && mg[0].Ids.Count == 1 && mg[1].Ids.Count == 2 && mg[1].Text.Contains("缺 8 張") && mg[2].Text.Contains("完整"), "兩台 ip 同一趟合在一起，新的在前", string.Join(" / ", mg.Select(m => m.Text)));

        // 兩個人各開一台 Control：只用下組 → 上組完全不碰（2026-12-29）
        oldIp = false; freeTb = 2.28; svc.LastGrabStartAt = DateTime.MinValue;
        svc.Config.Grab.BypassCcds = bypass.ToList();
        vm = new SetupCaptureViewModel(svc, model) { ConfigBasePath = dir };
        await vm.RefreshStatusAsync();
        vm.PickCommand.Execute("up");
        Check(On() == 21 && !Cam(20).On && !Cam(32).On, "只看上 → 還沒裝的 M4 不會跟著打開", $"{On()}");
        vm.PickCommand.Execute("down");
        Check(On() == 8 && Cam(19).On && !Cam(38).On, "再按只看下 → 8 支，M7 不會打開", $"{On()}");
        vm = new SetupCaptureViewModel(svc, model) { ConfigBasePath = dir };
        await vm.RefreshStatusAsync();
        vm.SetSideCommand.Execute("down"); await vm.RefreshAsync(); Take();
        Check(con.AllGrabs().Single().Name == "GrabB" && con.AllIps().Single().Name == "IpSpark2", "只用下組 → 只剩下 Grab・下 ip");
        Check(!Cam(1).Mine && Cam(19).Mine && vm.CamText.StartsWith("看 8 支") && vm.Ips[0].StateText.Contains("另一台"), "上組相機變灰、只算下組", vm.CamText + " / " + vm.Ips[0].StateText);
        vm.SaveOn = true; await vm.ApplyAsync(false);
        got = Take();
        Check(vm.ApplyOk && got.Any(c => c.StartsWith("gDn:GRAB_ARM")) && got.Any(c => c.StartsWith("iDn:LOAD_RECIPE")), "套用下組成功", vm.ApplyText);
        Check(!got.Any(c => c.StartsWith("gUp:") || c.StartsWith("iUp:") || c.StartsWith("aUp:IMAGES") && c.Contains("unlock")), "上 Grab・上 ip 一個命令都沒收到", string.Join(" ", got.Where(c => c.Contains("Up:"))));
        var sd = ConfigLoader.Load(dir);
        Check(sd.Grab.Side == "down" && sd.Grab.BypassCcds.Count == bypass.Count && sd.Grab.OtherCcds.Contains(1) && !sd.Grab.OtherCcds.Contains(19) && sd.Grab.NotMine.Contains(1), "重開還是只用下組；原本的停用清單沒被改掉", $"{sd.Grab.Side} {sd.Grab.BypassCcds.Count}");
        Check(con.Maintenance.ContainsKey("GrabA") && con.Maintenance.ContainsKey(svc.Config.ActiveIpNode) && !con.Maintenance.ContainsKey("GrabB"), "上組連線放開、不重連");
        fp = new TcpListener(System.Net.IPAddress.Loopback, 0); fp.Start(); port = ((System.Net.IPEndPoint)fp.LocalEndpoint).Port; fp.Stop();
        using (var up = new UpstreamServer(port))
        {
            UpstreamWiring.Bind(up, svc);
            Check(await up.OnGrabStart!("40000") && !Take().Any(c => c.StartsWith("gUp:")), "上位觸發這台 → 只有下 Grab 取像");
            var res = await up.OnGetResult!();
            Check(res.ToString()!.Contains("CCD01"), "上組相機回報為未檢（不假裝檢過）", res.ToString()!);
        }
        // 停用中的 M6_5 / M6_6 沒存過圖，仍要算下組（不然用下 Grab 的人選不到）；連代理都問不到也要對
        Check(Cam(32).Mine && Cam(33).Mine && !Cam(20).Mine && Cam(40).Mine, "M6_5／M6_6 沒存過圖 → 仍歸下組，M4 歸上組");
        var stale = new MachineSetupModel(); stale.Sparks.Add(new SparkUnit { Id = "Spark", Node = "IpSpark", Agent = "Spark" }); stale.Grabs.Add(new GrabHost { Agent = "Grab", Row = "up", Node = "GrabA" }); stale.EnsureSlots();
        var v2 = new SetupCaptureViewModel(svc, stale) { ConfigBasePath = dir };
        Check(v2.Ips.Count == 2 && v2.Ips.All(i => i.Agent is not null) && v2.HostOf(19) == 1 && v2.HostOf(31) == 1 && v2.HostOf(28) == 0, "舊裝機檔只有一台 → 仍有上下兩台 ip，相機分組正確", $"{v2.Ips.Count}");
        // 引導：一次只亮一步，沒套用成功不能跳到看圖
        vm.Guide = true;
        Check(vm.G1 && !vm.G2 && !vm.G3 && !vm.G4 && !vm.G5 && vm.GuideCanNext && !vm.GuideCanBack, "引導打開 → 只亮 Step 1");
        vm.GuideNextCommand.Execute(null); vm.GuideNextCommand.Execute(null);
        vm.PickCommand.Execute("none"); vm.GuideNextCommand.Execute(null);
        Check(vm.G3 && !vm.GuideCanNext && vm.GuideNeed.Contains("一支"), "沒選相機 → 停在 Step 3，說明原因", vm.GuideNeed);
        vm.PickCommand.Execute("all"); vm.GuideNextCommand.Execute(null);
        Check(vm.G4 && !vm.GuideCanNext, "Step 4 還沒套用 → 不能下一步");
        await vm.ApplyAsync(true);
        Check(vm.GuideCanNext, "套用成功 → 可以下一步", vm.ApplyText);
        vm.GuideNextCommand.Execute(null); Check(vm.G5 && !vm.G4, "Step 5 只亮看圖區");
        vm.GuideNextCommand.Execute(null); Check(!vm.Guide && vm.G1 && vm.G3 && vm.G5, "完成 → 恢復原本畫面");
        // 真的連線：另一組連上的要斷開，切回來要能重連
        using (var cm = new ConnectionManager())
        {
            NodeConfig N(int p) => new() { Host = "127.0.0.1", Port = p };
            var g1 = FakeAgent((c, p) => Grab("up", c, p), calls, "x"); var g2 = FakeAgent((c, p) => Grab("down", c, p), calls, "x");
            var i1 = FakeAgent(Ip, calls, "x"); var i2 = FakeAgent(Ip, calls, "x");
            var cf = new SystemConfigModel { ActiveIpNode = "I1", ExtraIpNodes = new() { "I2" }, ExtraGrabNodes = new() { "GrabB" },
                Nodes = new() { ["I1"] = N(i1.Port), ["I2"] = N(i2.Port), ["GrabA"] = N(g1.Port), ["GrabB"] = N(g2.Port) } };
            cf.Grab.Side = "up";
            cm.ConfigureForTest(TimeSpan.FromSeconds(1), TimeSpan.FromSeconds(1), 2, 50);
            cm.Start(cf);
            async Task<bool> Wait(Func<bool> f) { for (int i = 0; i < 60 && !f(); i++) await Task.Delay(50); return f(); }
            Check(await Wait(() => cm.IsNodeConnected("GrabA") && cm.IsNodeConnected("I1")) && !cm.ExtraGrabs[0].Client.IsConnected && !cm.ExtraIps[0].Client.IsConnected && cm.AllIpsConnected, "啟動時只用上組 → 下組從頭到尾沒連");
            cf.Grab.Side = "down"; cm.ApplySide(cf);
            Check(await Wait(() => cm.ShownGrab && cm.ShownIp && !cm.Grab.IsConnected && !cm.Ip.IsConnected), "改用下組 → 上組斷開、下組連上、燈號看下組");
            cf.Grab.Side = ""; cm.ApplySide(cf);
            Check(await Wait(() => cm.IsNodeConnected("GrabA") && cm.IsNodeConnected("GrabB") && cm.IsNodeConnected("I1") && cm.IsNodeConnected("I2")), "切回上下都用 → 四台都連上");
            foreach (var l in new[] { g1.L, g2.L, i1.L, i2.L }) l.Stop();
        }

        foreach (var l in new[] { gUp.L, gDn.L, iUp.L, iDn.L, aUp.L, aDn.L }) l.Stop();
        try { Directory.Delete(dir, true); } catch { }
        Console.WriteLine(fail == 0 ? "✓ 取像與看圖：全數通過" : $"✗ 取像與看圖：{fail} 項失敗");
        return fail == 0 ? 0 : 1;
    }
}
