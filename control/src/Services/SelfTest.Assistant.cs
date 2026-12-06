using System;
using System.Collections.Concurrent;
using System.Collections.Generic;
using System.Linq;
using System.Net;
using System.Net.Sockets;
using System.Text.Json.Nodes;
using System.Threading.Tasks;
using CfAoiControl.Controllers;

namespace CfAoiControl.Services;

public static partial class SelfTest
{
    // ── 維運小助手（--selftest assistant；假 Spark 代理模擬斷線，不需任何節點）─────────────────
    private static async Task<int> AssistantTest()
    {
        int fail = 0;
        void Check(bool ok, string what) { Console.WriteLine($"  {(ok ? "PASS" : "FAIL")} {what}"); if (!ok) fail++; }

        var calls = new ConcurrentQueue<string>();
        // 每台 Spark 代理的行為（測試中改）
        var model = new ConcurrentDictionary<string, string> { ["SparkA"] = "idle", ["SparkB"] = "ready" };
        var since = new ConcurrentDictionary<string, string>();
        var ocrOk = new ConcurrentDictionary<string, bool> { ["SparkA"] = true, ["SparkB"] = true };
        var kb = new ConcurrentDictionary<string, JsonObject>();
        var chatAnswer = "Control 網卡沒設好 → 按幫我修";
        var netsetCut = false;
        var listeners = new List<TcpListener>();
        var ports = new Dictionary<string, int>();
        foreach (var name in new[] { "SparkA", "SparkB" })
        {
            var n = name;
            var (l, port) = FakeAgent((cmd, p) =>
            {
                var act = (string?)p["action"] ?? "";
                switch (cmd)
                {
                    case "STATUS":
                        var loop = new JsonObject
                        {
                            ["enabled"] = true, ["service"] = model[n] == "idle" ? "inactive" : "active",
                            ["model"] = new JsonObject { ["status"] = model[n], ["since"] = since.TryGetValue(n, out var s) ? s : null },
                            ["active"] = model[n] is "starting" or "ready",
                        };
                        if (kb.TryGetValue(n, out var k)) loop["kb"] = k.DeepClone();
                        return AgentOk(new JsonObject
                        {
                            ["hostname"] = n, ["loop"] = loop,
                            ["services"] = new JsonArray(new JsonObject { ["unit"] = "cfaoi-ip-production", ["active"] = "inactive" }),
                        });
                    case "LOOP" when act == "chat":
                        return AgentOk(new JsonObject { ["answer"] = $"{n}：{chatAnswer}", ["sources"] = new JsonArray("network_kb.md"), ["elapsed_s"] = 1.2 });
                    case "LOOP" when act == "ocr":
                        return ocrOk[n] ? AgentOk(new JsonObject { ["text"] = "169.254.12.7 連線逾時" })
                                        : AgentErr("這台沒有安裝 tesseract（或缺 chi_tra 語言包），無法辨識圖片 → 請打字描述");
                    case "LOOP":
                        return AgentOk(new JsonObject { ["active"] = act == "start" });
                    case "NETSET":
                        if ((string?)p["action"] is "confirm" or "rollback") return AgentOk(new JsonObject { ["ok"] = true });
                        bool allow = (bool?)p["allow_control_iface"] == true;
                        if ((bool?)p["apply"] == true) return AgentOk(J("{'token':'tok-1','rollback_in_s':120}"));
                        return AgentOk(new JsonObject { ["ok"] = !netsetCut || allow, ["would_cut_control"] = netsetCut, ["problems"] = new JsonArray(), ["warnings"] = new JsonArray() });
                    default:
                        return AgentOk();
                }
            }, calls, n);
            listeners.Add(l); ports[n] = port;
        }
        var dead = new TcpListener(IPAddress.Loopback, 0); dead.Start();
        int deadPort = ((IPEndPoint)dead.LocalEndpoint).Port; dead.Stop();
        var down = new ConcurrentDictionary<int, bool>();
        AgentClient Factory(string h, int p) => new("127.0.0.1", down.ContainsKey(p) ? deadPort : p);

        var svc = AppServices.DesignTime();
        svc.Config.Agents.Clear();
        svc.Config.Agents.Add(new Models.AgentConfig { Name = "SparkA", Role = "ip", Host = "127.0.0.1", Port = ports["SparkA"] });
        svc.Config.Agents.Add(new Models.AgentConfig { Name = "SparkB", Role = "ip", Host = "127.0.0.1", Port = ports["SparkB"] });
        svc.Config.Agents.Add(new Models.AgentConfig { Name = "UpGrab", Role = "grab", Host = "127.0.0.1", Port = ports["SparkA"] });
        svc.NodeAgents["IpSpark"] = "SparkA"; svc.NodeLabels["IpSpark"] = "上排 IP（spark-02）";
        svc.NodeAgents["IpSpark2"] = "SparkB"; svc.NodeLabels["IpSpark2"] = "下排 IP（spark-03）";
        var asst = new AssistantService(svc, Factory);
        void Down(string n, bool d) { if (d) down[ports[n]] = true; else down.TryRemove(ports[n], out _); }
        var msgs = AssistantService.BuildMessages("健檢：正常", Array.Empty<(string, string)>(), "下排不能跑");

        Console.WriteLine("assistant：多位址（先 spark-03 再 spark-02）");
        Check(string.Join(",", asst.Endpoints().Select(e => e.Name)) == "SparkB,SparkA", $"順序 {string.Join(",", asst.Endpoints().Select(e => e.Name))}");
        var ans = await asst.AskAsync(msgs);
        Check(ans.Endpoint == "SparkB" && ans.Answer.StartsWith("SparkB") && ans.Sources.SequenceEqual(new[] { "network_kb.md" }), $"兩台都在 → spark-03 回答（{ans.Answer}）");
        var chatCall = calls.LastOrDefault(c => c.Contains("\"chat\"")) ?? "";
        var chatP = JsonNode.Parse(chatCall[(chatCall.IndexOf(":LOOP:") + 6)..]);
        Check((bool?)chatP?["knowledge"] == true && (string?)chatP?["messages"]?[0]?["role"] == "system"
              && ((string?)chatP?["messages"]?[0]?["content"] ?? "").Contains("健檢：正常"), "送 messages（system 帶上下文）＋ knowledge");
        Down("SparkB", true);
        ans = await asst.AskAsync(msgs);
        Check(ans.Endpoint == "SparkA" && asst.ActiveEndpoint?.Name == "SparkA", "spark-03 斷線 → 自動換 spark-02");
        Down("SparkA", true);
        bool unavailable = false;
        try { await asst.AskAsync(msgs); } catch (AssistantUnavailableException) { unavailable = true; }
        Check(unavailable && !asst.ChatAvailable && asst.LastError.Contains("SparkB") && asst.LastError.Contains("SparkA"), $"兩台都斷 → 問答停用（{asst.LastError}）");
        svc.Config.Assistant.Endpoints.Add("SparkA");
        Check(asst.Endpoints().Select(e => e.Name).SequenceEqual(new[] { "SparkA" }), "appsettings Assistant.Endpoints 可指定");
        svc.Config.Assistant.Endpoints.Clear();

        Console.WriteLine("assistant：兩台都斷 → 健檢 / 規則幫我修 / 自我測試照常");
        var envBad = new NetCheckEnv
        {
            Nics = () => new List<LocalNic> { new("乙太網路", true, new[] { "169.254.12.7/16" }) },
            Ping = _ => Task.FromResult((false, 0.0)), Probe = (_, _) => Task.FromResult(PortResult.Timeout),
            IsListening = _ => true, Agent = Factory,
        };
        var oneTarget = new List<NetTarget> { new("GrabB", "下 Grab", "grab", "192.168.10.22", 8100, "down", "UpGrab", "127.0.0.1", ports["SparkA"]) };
        var vm = new ViewModels.AssistantViewModel(svc, asst, envBad) { TargetsOverride = () => oneTarget, RetestDelay = TimeSpan.Zero };
        var png = new byte[] { 0x89, 0x50, 0x4E, 0x47, 0x0D, 0x0A, 0x1A, 0x0A, 0, 0, 0, 0 };
        vm.Attach(png);
        vm.Input = "下排不能跑";
        await vm.SendCommand.ExecuteAsync(null);
        var card = vm.Messages.FirstOrDefault(m => m.IsCard);
        Check(vm.Messages.Any(m => m.IsNote && m.Text == "無法辨識圖片，請打字描述"), "截圖辨識失敗 → 提示「無法辨識圖片，請打字描述」，不中斷");
        Check(vm.Messages.Any(m => m.IsChips && m.Chips.Contains("✓ 網路健檢") && m.Chips.Contains("✓ 讀 log")), "自動跑唯讀工具（✓ chip）");
        Check(card is not null && card.Title == "Control 電腦網路沒設好" && card.Wrong == "169.254.12.7" && card.Right == "192.168.10.1" && card.HasFix,
              $"結論卡：{card?.Title}（{card?.Wrong} → {card?.Right}）");
        Check(vm.State == LaunchState.Unreachable && vm.Messages.Any(m => m.IsNote && m.Text.Contains("問答暫停")), "問答停用、說明是規則判讀（狀態 C）");
        vm.FixCardCommand.Execute(card);
        Check(card!.HasSteps && card.Steps.Contains("192.168.10.1") && !vm.AwaitingConfirm, "幫我修（教學步驟）照常可用");
        var st = await asst.QuickSelfTestAsync();
        Check(st.Any(i => i.Name.StartsWith("SparkA") && !i.Ok), "自我測試照常（列出連不上的代理）");
        Down("SparkA", false); Down("SparkB", false);

        Console.WriteLine("assistant：截圖辨識");
        ocrOk["SparkB"] = false;
        var (text, _) = await asst.OcrAsync(png);
        Check(text == "169.254.12.7 連線逾時", "spark-03 沒裝 tesseract → spark-02 辨識");
        ocrOk["SparkA"] = false;
        var (t2, err2) = await asst.OcrAsync(png);
        Check(t2 is null && err2.Contains("tesseract"), "兩台都不能辨識 → 回錯誤、不丟例外");
        ocrOk["SparkA"] = ocrOk["SparkB"] = true;

        Console.WriteLine("assistant：開啟狀態 A–D");
        var info = await asst.ProbeAsync();
        Check(info.LoopNode == "SparkB" && AssistantService.ComputeState(info, false, false) == LaunchState.Ready, "就緒");
        Check(AssistantService.ComputeState(info, true, false) == LaunchState.Ready, "生產中但模型已開 → 照樣可問");
        model["SparkB"] = "idle";
        info = await asst.ProbeAsync();
        Check(AssistantService.ComputeState(info, true, false) == LaunchState.Production, "A 生產中：只能跑健檢");
        Check(AssistantService.ComputeState(info, false, false) == LaunchState.Off, "停線、沒開 → 可開");
        bool blocked = false;
        svc.LastGrabStartAt = DateTime.Now;
        try { await asst.StartModelAsync(info); } catch (InvalidOperationException) { blocked = true; }
        Check(blocked && !calls.Any(c => c.Contains("\"start\"")), "生產中不能開模型");
        svc.LastGrabStartAt = DateTime.MinValue;
        model["SparkB"] = "starting"; since["SparkB"] = DateTimeOffset.Now.AddSeconds(-150).ToString("o");
        info = await asst.ProbeAsync();
        var (prog, remain) = AssistantService.StartProgress(info, DateTimeOffset.Now);
        Check(AssistantService.ComputeState(info, false, false) == LaunchState.Starting && prog is > 0.4 and < 0.6 && remain == "約 3 分鐘", $"B 啟動中 {prog:P0}、{remain}（27B 單台約 5 分鐘）");
        var (_, longer) = AssistantService.StartProgress(info, DateTimeOffset.Now.AddSeconds(400));
        Check(longer.Contains("比平常久"), $"超過預估 → 比平常久（第一次載入）：{longer}");
        Down("SparkA", true); Down("SparkB", true);
        info = await asst.ProbeAsync();
        Check(AssistantService.ComputeState(info, false, false) == LaunchState.Unreachable, "C 連不到");
        Check(AssistantService.ComputeState(info, false, true) == LaunchState.Solved, "D 解決了");

        Console.WriteLine("assistant：健康監看（每分鐘）");
        svc.DiagMode.Set(true, "test");
        await asst.TickHealthAsync();
        Check(svc.Issues.Has("S01"), "診斷模式中兩台都斷 → S01 異常卡");
        Down("SparkA", false); Down("SparkB", false);
        model["SparkB"] = "ready";
        kb["SparkB"] = new JsonObject { ["configured"] = true, ["version"] = null, ["backup_at"] = DateTimeOffset.Now.AddHours(-100).ToUnixTimeSeconds() };
        await asst.TickHealthAsync();
        Check(!svc.Issues.Has("S01"), "恢復 → S01 自動關");
        Check(svc.Issues.Has("S02") && svc.Issues.Active.First(i => i.Key == "S02").What.Contains("讀不到"), "知識庫版本讀不到 → S02");
        Check(svc.Issues.Has("S03"), "備份 100 小時前 → S03");
        kb["SparkB"] = new JsonObject { ["configured"] = true, ["version"] = "kb-1", ["backup_at"] = DateTimeOffset.Now.AddHours(-1).ToUnixTimeSeconds() };
        svc.Config.Assistant.ExpectedKbVersion = "kb-2";
        await asst.TickHealthAsync();
        Check(svc.Issues.Active.FirstOrDefault(i => i.Key == "S02")?.What.Contains("kb-2") == true && !svc.Issues.Has("S03"), "版本不對 → S02；備份新鮮 → S03 關");
        svc.Config.Assistant.ExpectedKbVersion = "kb-1";
        await asst.TickHealthAsync();
        Check(!svc.Issues.Has("S02"), "版本對 → S02 關");
        svc.DiagMode.Set(false, "");
        model["SparkB"] = "idle";
        Down("SparkA", true); Down("SparkB", true);
        await asst.TickHealthAsync();
        Check(!svc.Issues.Has("S01"), "生產模式（模型沒開）連不上不算異常");
        Down("SparkA", false); Down("SparkB", false);

        Console.WriteLine("assistant：幫我修（FixAction、試套用、保留）");
        var fix = new FixAction("netset", "下 Grab enp1s0f0np0 MTU 改回 9000", "SparkA", "127.0.0.1", ports["SparkA"],
                                new JsonObject { ["iface"] = "enp1s0f0np0", ["mtu"] = 9000 }, new[] { "步驟" });
        // 生產中（60 秒內有取像）：幫我修一律擋，不送任何命令（與設定頁一致，12-06 審查）
        int nAll = calls.Count;
        svc.LastGrabStartAt = DateTime.Now;
        var frProd = await asst.ExecuteFixAsync(fix);
        var frProd2 = await asst.ExecuteFixAsync(new FixAction("restart", "重啟", "SparkA", "127.0.0.1", ports["SparkA"], new JsonObject { ["unit"] = "cfaoi-ip-production" }, Array.Empty<string>()));
        svc.LastGrabStartAt = DateTime.MinValue;
        Check(!frProd.Ok && !frProd2.Ok && frProd.Message.Contains("生產中") && calls.Count == nAll, "生產中：幫我修（改網路、重啟服務）都擋下、不送命令");
        int n0 = calls.Count(c => c.Contains(":NETSET:"));
        var fr = await asst.ExecuteFixAsync(fix);
        var ns = calls.Where(c => c.Contains(":NETSET:")).Skip(n0).ToList();
        if (!fr.Ok || ns.Count != 2) Console.WriteLine($"    fr={fr} ns={string.Join(" | ", ns)}");
        Check(fr.Ok && fr.Token == "tok-1" && fr.RollbackS == 120 && ns.Count == 2 && ns[0].Contains("\"apply\":false") && ns[1].Contains("\"rollback_s\":120"),
              "先檢查、再試套用（120 秒沒保留自動還原）");
        await asst.KeepAsync(fix, fr.Token, true);
        Check(calls.Last().Contains("\"confirm\"") && calls.Last().Contains("tok-1"), "按保留 → confirm");
        netsetCut = true;
        fr = await asst.ExecuteFixAsync(fix with { Params = new JsonObject { ["iface"] = "enp3s0", ["ipv4"] = new JsonArray("192.168.10.31/24") } });
        Check(!fr.Ok && fr.Message.Contains("一定被還原") && !calls.Last().Contains("\"apply\":true"), "Control 連線的網卡改位址 → 不試套用、給教學");
        fr = await asst.ExecuteFixAsync(fix);
        Check(fr.Ok && calls.Any(c => c.Contains("\"apply\":true") && c.Contains("\"allow_control_iface\":true")), "Control 連線的網卡只改 MTU → 帶 allow_control_iface");
        netsetCut = false;
        fr = await asst.ExecuteFixAsync(new FixAction("restart", "重啟", "SparkA", "127.0.0.1", ports["SparkA"], new JsonObject { ["unit"] = "cfaoi-ip-production" }, Array.Empty<string>()));
        Check(fr.Ok && calls.Last().Contains(":SERVICE:") && calls.Last().Contains("restart"), "重啟服務");

        Console.WriteLine("assistant：大模型回答只顯示、不執行");
        chatAnswer = "請執行 sudo nmcli con modify enp3s0 ipv4.method auto";
        model["SparkB"] = "ready";
        var envOk = new NetCheckEnv
        {
            Nics = () => new List<LocalNic> { new("乙太網路", true, new[] { "192.168.10.1/24" }) },
            Ping = _ => Task.FromResult((true, 0.3)), Probe = (_, _) => Task.FromResult(PortResult.Open), IsListening = _ => true, Agent = Factory,
        };
        var vm2 = new ViewModels.AssistantViewModel(svc, asst, envOk) { TargetsOverride = () => new List<NetTarget>(), RetestDelay = TimeSpan.Zero };
        int netsetBefore = calls.Count(c => c.Contains(":NETSET:") || c.Contains(":SERVICE:"));
        vm2.Input = "Control 網卡怎麼修";
        await vm2.SendCommand.ExecuteAsync(null);
        var answer = vm2.Messages.LastOrDefault(m => m.IsAnswer);
        Check(answer is not null && answer.Text.Contains("nmcli") && answer.Sources == "依據：network_kb.md", "回答 + 依據檔名");
        Check(vm2.PendingFix is null && !vm2.AwaitingConfirm && calls.Count(c => c.Contains(":NETSET:") || c.Contains(":SERVICE:")) == netsetBefore
              && !vm2.Messages.Any(m => m.IsCard && m.HasFix), "回答裡的指令不會變成「幫我修」、沒有送出任何修改");

        Console.WriteLine("assistant：幫我修一律先確認 → 修完重測全綠 → 問題解決了");
        var mtu = 1500;
        var gl = FakeAgent((cmd, p) => cmd switch
        {
            "STATUS" => AgentOk(J("{'hostname':'DownGrab'}")),
            "NETINFO" => AgentOk(J($"{{'interfaces':[{{'name':'enp1s0f0np0','ipv4':['192.168.17.2/24'],'mtu':{mtu}}},{{'name':'enp1s0f1np1','ipv4':['192.168.4.200/24','169.254.0.200/16'],'mtu':9000}}]}}")),
            "ROUTES" => AgentOk(J("{'map':{'default':'192.168.17.1:18515'},'grab_uses_file':true}")),
            "CAMNET" => AgentOk(J("{'devices':[]}")),
            "NETSET" when (bool?)p["apply"] == true => SetMtu(),
            "NETSET" => AgentOk(J("{'ok':true,'would_cut_control':false}")),
            _ => AgentOk(),
        }, calls, "DownGrab");
        JsonObject SetMtu() { mtu = 9000; return AgentOk(J("{'token':'tok-2','rollback_in_s':120}")); }
        listeners.Add(gl.L);
        var envGrab = new NetCheckEnv
        {
            Nics = () => new List<LocalNic> { new("乙太網路", true, new[] { "192.168.10.1/24" }) },
            Ping = _ => Task.FromResult((true, 0.3)), Probe = (_, _) => Task.FromResult(PortResult.Open), IsListening = _ => true,
            Agent = (_, _) => new AgentClient("127.0.0.1", gl.Port),
        };
        var vm3 = new ViewModels.AssistantViewModel(svc, asst, envGrab)
        {
            TargetsOverride = () => new List<NetTarget> { new("GrabB", "下 Grab", "grab", "192.168.10.22", 8100, "down", "DownGrab", "127.0.0.1", gl.Port) },
            RetestDelay = TimeSpan.Zero,
        };
        var rep = await vm3.RunNetCheckAsync();
        var c3 = ViewModels.AssistantViewModel.CardFrom(rep.Primary, rep);
        Check(c3.Fix?.Kind == "netset" && c3.FixHint.Contains("2 分鐘"), $"結論卡 MTU → 幫我修 = 試套用（{c3.Title}）");
        int before3 = calls.Count(c => c.StartsWith("DownGrab:NETSET:"));
        vm3.FixCardCommand.Execute(c3);
        Check(vm3.AwaitingConfirm && calls.Count(c => c.StartsWith("DownGrab:NETSET:")) == before3, "按幫我修 → 先問確認，還沒動");
        await vm3.ConfirmFixCommand.ExecuteAsync(null);
        Check(vm3.KeepVisible && vm3.KeepSecondsLeft > 100, "試套用後顯示「保留」倒數");
        Check(vm3.State == LaunchState.Solved && vm3.Messages.Any(m => m.IsNote && m.Text.StartsWith("問題解決了")), "自動重測全綠 → 問題解決了（D）");
        await vm3.KeepCommand.ExecuteAsync(null);
        Check(calls.Last().Contains("tok-2") && calls.Last().Contains("confirm") && !vm3.KeepVisible, "按保留 → confirm");

        Console.WriteLine("assistant：一鍵停用");
        var tok = asst.AutoToken;
        vm3.ToggleDisabledCommand.Execute(null);
        Check(asst.Disabled && tok.IsCancellationRequested, "停用 → 正在跑的自動操作立刻取消");
        bool refused = false;
        try { await asst.AskAsync(msgs); } catch (AssistantUnavailableException) { refused = true; }
        int c0 = calls.Count;
        var fr2 = await asst.ExecuteFixAsync(fix);
        Check(refused && !fr2.Ok && calls.Count == c0, "停用中：問答、幫我修都不執行");
        Check(await asst.TickHealthAsync() is null && calls.Count == c0, "停用中：健康監看不跑");
        vm3.Input = "還有問題嗎";
        await vm3.SendCommand.ExecuteAsync(null);
        Check(calls.Count == c0 && vm3.Messages.Last().Text.Contains("已停用"), "停用中：送出問題不自動跑工具");
        vm3.ToggleDisabledCommand.Execute(null);
        Check(!asst.Disabled && !asst.AutoToken.IsCancellationRequested, "恢復啟用");

        Console.WriteLine("assistant：問答上下文與長度上限");
        var hist = Enumerable.Range(0, 30).Select(i => (i % 2 == 0 ? "user" : "assistant", new string('字', 9000))).ToList();
        var m2 = AssistantService.BuildMessages(new string('x', 20000), hist, "問");
        Check(m2.Count == 20 && m2.All(m => m.Content.Length <= 8000) && m2[0].Role == "system" && m2[^1] == ("user", "問"), $"最多 20 則、每則 ≤ 8000 字（{m2.Count} 則）");
        var issueList = new List<Issue> { Issues.S01("測試") };
        var logs = new List<LogEntry> { new(DateTime.Now, LogLevel.Error, "GrabB 心跳逾時"), new(DateTime.Now, LogLevel.Info, "一般訊息") };
        var ctx = AssistantService.BuildContext(rep, issueList, logs, "截圖文字 169.254");
        Check(ctx.Contains("網路健檢") && ctx.Contains("S01") && ctx.Contains("GrabB 心跳逾時") && !ctx.Contains("一般訊息") && ctx.Contains("截圖文字"),
              "上下文：健檢結果、異常卡、log 摘要（只警告 / 錯誤）、截圖文字");

        foreach (var l in listeners) l.Stop();
        Console.WriteLine(fail == 0 ? "✓ assistant 全部通過" : $"✗ assistant {fail} 項失敗");
        return fail == 0 ? 0 : 1;
    }
}
