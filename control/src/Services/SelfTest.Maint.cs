using System;
using System.Collections.Concurrent;
using System.Collections.Generic;
using System.IO;
using System.Linq;
using System.Security.Cryptography;
using System.Text;
using System.Text.Json.Nodes;
using System.Threading;
using System.Threading.Tasks;
using CfAoiControl.Models;
using CfAoiControl.ViewModels;

namespace CfAoiControl.Services;

public static partial class SelfTest
{
    // ── 備份還原 → 軟體更新（--selftest maint；2026-12-09）────────────────────────────────────
    // 兩台假節點代理（127.0.0.1 隨機埠）：SparkA（ip）、UpGrab（grab），模擬 MAINT 各種回應與失敗；
    // 驅動 BackupRestoreViewModel 的「上傳並編譯 → 換版（確認）→ 失敗自動換回」，驗順序、確認、退版、逾時不卡死、狀態文字。
    // 不連任何真機台。
    private sealed class FakeMaintNode
    {
        public string Name = "";
        public volatile string Busy = "";
        public volatile string Switch = "ok";          // ok / fail（代理自己換回）/ err / hang / drop / agent（代理也有新版）
        public volatile string Build = "built";        // built / failed / idle（代理重啟過）
        public volatile bool BackupFails;
        public volatile bool AgentDown;                // STATUS / 其他命令都不回（代理重啟後沒回來）
        public volatile bool Switched;
        public volatile bool DieOnSelfRestart;         // self_restart 之後代理就不回來了
        public int HangMs = 4000;
        public int StatusCalls;
    }

    private static async Task<int> MaintTest()
    {
        int fail = 0;
        void Check(bool ok, string what) { Console.WriteLine($"  {(ok ? "PASS" : "FAIL")} {what}"); if (!ok) fail++; }

        const string NEW = "bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb";
        var backupBytes = Encoding.UTF8.GetBytes("fake-backup-tgz-content");
        var backupSha = Convert.ToHexString(SHA256.HashData(backupBytes)).ToLowerInvariant();
        var calls = new List<string>();                                  // "SparkA:update_switch:{...}"
        var callLock = new object();
        var nodes = new Dictionary<string, FakeMaintNode>
        {
            ["SparkA"] = new() { Name = "SparkA" }, ["UpGrab"] = new() { Name = "UpGrab" },
        };
        var listeners = new List<System.Net.Sockets.TcpListener>();
        var ports = new Dictionary<string, int>();
        foreach (var (name, fn) in nodes)
        {
            var (l, port) = FakeAgent((cmd, p) =>
            {
                var act = (string?)p["action"] ?? "";
                lock (callLock) calls.Add($"{name}:{(cmd == "MAINT" ? act : cmd)}:{p.ToJsonString()}");
                if (fn.AgentDown) return null;
                if (cmd == "STATUS") { Interlocked.Increment(ref fn.StatusCalls); return AgentOk(new JsonObject { ["hostname"] = name }); }
                if (cmd != "MAINT") return AgentErr("不支援");
                switch (act)
                {
                    case "info": return AgentOk(new JsonObject { ["host"] = name, ["busy"] = fn.Busy, ["release"] = "V.Agent.test" });
                    case "backup":
                        if (fn.BackupFails) return AgentErr("磁碟空間不夠");
                        return AgentOk(new JsonObject
                        {
                            ["id"] = $"{name}_20261209_120000", ["size"] = backupBytes.Length, ["sha256"] = backupSha,
                            ["manifest"] = new JsonObject { ["host"] = name, ["deployed"] = new JsonObject() },
                        });
                    case "fetch":
                        var off = (int?)p["offset"] ?? 0;
                        var chunk = backupBytes.Skip(off).Take(8).ToArray();      // 小分段：驗分段續傳
                        return AgentOk(new JsonObject
                        {
                            ["offset"] = off, ["size"] = backupBytes.Length, ["eof"] = off + chunk.Length >= backupBytes.Length,
                            ["base64"] = Convert.ToBase64String(chunk),
                        });
                    case "delete_out": return AgentOk(new JsonObject { ["deleted"] = true });
                    case "put_begin": return AgentOk(new JsonObject { ["upload_id"] = "u1" });
                    case "put_chunk": return AgentOk(new JsonObject { ["got"] = 1 });
                    case "put_end": return AgentOk(new JsonObject { ["upload_id"] = "u1" });
                    case "update_stage":
                        return AgentOk(new JsonObject { ["new"] = NEW, ["head"] = new string('a', 40), ["forward"] = true, ["same"] = false, ["log"] = "bbbbbbb 修正" });
                    case "update_build": return AgentOk(new JsonObject { ["state"] = "building", ["sha"] = NEW });
                    case "update_status":
                        return AgentOk(new JsonObject { ["state"] = fn.Build, ["sha"] = fn.Build == "idle" ? "" : NEW, ["log"] = "12:00:00 ✓ 編譯", ["error"] = fn.Build == "failed" ? "cfaoi_ip.cpp:12 error" : "" });
                    case "update_switch":
                        if ((string?)p["sha"] != NEW) return AgentErr("sha 不對");
                        switch (fn.Switch)
                        {
                            case "err": return AgentErr("機台跑貨中，先不動：grab 狀態 GRABBING（跑貨中）");
                            case "fail":
                                return AgentOk(new JsonObject { ["ok"] = false, ["auto_rolled_back"] = true, ["log"] = new JsonArray("✗ 新版 cfaoi-grab 起不來 → 代理自動換回舊版") });
                            case "hang": fn.Switched = true; Thread.Sleep(fn.HangMs); return AgentOk(new JsonObject { ["ok"] = true });
                            case "drop": fn.Switched = true; return null;
                        }
                        fn.Switched = true;
                        return AgentOk(new JsonObject { ["ok"] = true, ["log"] = new JsonArray("✓ 換上 cfaoi_x"), ["agent_changed"] = fn.Switch == "agent" });
                    case "update_rollback":
                        if (p["sha"] is not null && !fn.Switched)
                            return AgentOk(new JsonObject { ["ok"] = true, ["nothing"] = true, ["log"] = new JsonArray("這台沒有要換回的") });
                        fn.Switched = false;
                        return AgentOk(new JsonObject { ["ok"] = true, ["log"] = new JsonArray("✓ 換回 cfaoi_x（.prev）") });
                    case "self_restart": if (fn.DieOnSelfRestart) fn.AgentDown = true; return AgentOk(new JsonObject { ["in_s"] = 1.5 });
                    case "restore_apply":
                        return AgentOk(new JsonObject
                        {
                            ["ok"] = false, ["pre_restore"] = $"{name}_pre", ["restarted"] = new JsonArray(),
                            ["log"] = new JsonArray("✓ /home/x/ip/config/a.ini", $"✗ 重啟後沒起來：cfaoi-ip-production（還原前的狀態在 {name}_pre）"),
                        });
                }
                return AgentErr("未知動作 " + act);
            });
            listeners.Add(l); ports[name] = port;
        }

        var tmp = Path.Combine(Path.GetTempPath(), "cfaoi_maint_selftest_" + Environment.ProcessId);
        if (Directory.Exists(tmp)) Directory.Delete(tmp, true);
        Directory.CreateDirectory(tmp);
        var bundle = Path.Combine(tmp, "cf-aoi.bundle");
        File.WriteAllBytes(bundle, Encoding.UTF8.GetBytes("fake git bundle"));

        var svc = AppServices.DesignTime();
        svc.Config.Agents.Clear();
        svc.Config.Agents.Add(new AgentConfig { Name = "UpGrab", Label = "上 Grab", Role = "grab", Host = "127.0.0.1", Port = ports["UpGrab"] });
        svc.Config.Agents.Add(new AgentConfig { Name = "SparkA", Label = "上排 IP", Role = "ip", Host = "127.0.0.1", Port = ports["SparkA"] });
        var vm = new BackupRestoreViewModel(svc) { BackupFolder = Path.Combine(tmp, "backups"), BundlePath = bundle };
        vm.T.Settle = TimeSpan.Zero; vm.T.Poll = TimeSpan.FromMilliseconds(20); vm.T.BuildDeadline = TimeSpan.FromSeconds(5);
        vm.T.Switch = TimeSpan.FromSeconds(1.5); vm.T.Rollback = TimeSpan.FromSeconds(3); vm.T.Reconnect = TimeSpan.FromSeconds(1);
        vm.T.AgentBack = TimeSpan.FromSeconds(1.5); vm.T.AgentRestartDelay = TimeSpan.Zero;
        var reconnect = new ConcurrentDictionary<string, bool> { ["SparkA"] = true, ["UpGrab"] = true };
        vm.WaitReconnectOverride = (a, _) => Task.FromResult(reconnect[a.Name]);
        MaintNode N(string n) => vm.Nodes.First(x => x.Config.Name == n);

        List<string> Acts(string? node = null)
        {
            lock (callLock) return calls.Select(c => c.Split(':', 3)).Where(c => node is null || c[0] == node)
                                        .Select(c => node is null ? $"{c[0]}:{c[1]}" : c[1]).ToList();
        }
        void Reset(string sw = "ok", string grabSw = "ok")
        {
            lock (callLock) calls.Clear();
            foreach (var f in nodes.Values) { f.Busy = ""; f.Switched = false; f.BackupFails = false; f.AgentDown = false; f.Build = "built"; }
            nodes["SparkA"].Switch = sw; nodes["UpGrab"].Switch = grabSw;
            reconnect["SparkA"] = reconnect["UpGrab"] = true;
            foreach (var n in vm.Nodes) { n.Selected = true; n.StagedSha = NEW; n.UpdateState = ""; }
        }
        async Task<(bool Done, TimeSpan Took)> RunSwitch(int limitMs = 20000)
        {
            var t0 = DateTime.Now;
            vm.SwitchUpdateCommand.Execute(null);
            if (!vm.AwaitingConfirm) return (false, TimeSpan.Zero);
            var task = vm.ConfirmCommand.ExecuteAsync(null);
            var done = await Task.WhenAny(task, Task.Delay(limitMs)) == task;
            return (done && !vm.IsBusy, DateTime.Now - t0);
        }
        bool Before(string a, string b) { var l = Acts(); int i = l.IndexOf(a), j = l.IndexOf(b); return i >= 0 && j >= 0 && i < j; }
        int Count(string what) => Acts().Count(a => a == what);

        try
        {
            Console.WriteLine("maint：上傳並編譯");
            Reset(); foreach (var n in vm.Nodes) n.StagedSha = "";
            await vm.PrepareUpdateCommand.ExecuteAsync(null);
            Check(N("SparkA").StagedSha == NEW && N("UpGrab").StagedSha == NEW, "兩台都編譯好 → StagedSha = 新版");
            Check(Before("SparkA:put_begin", "SparkA:update_stage") && Before("SparkA:update_stage", "SparkA:update_build")
                  && Acts("SparkA").Contains("update_status"), "上傳 → stage → build → 輪詢 status");
            Check(N("SparkA").UpdateState.Contains("編譯完成") && vm.Status.Contains("完成") && !vm.IsBusy, $"狀態文字：{N("SparkA").UpdateState} / {vm.Status}");

            Reset(); nodes["SparkA"].Build = "idle";
            var prep = vm.PrepareUpdateCommand.ExecuteAsync(null);
            var prepDone = await Task.WhenAny(prep, Task.Delay(10000)) == prep;
            Check(prepDone && !vm.IsBusy, "代理重啟過（status = idle）→ 不會無限輪詢、頁面不卡忙碌中");
            Check(N("SparkA").StagedSha == "" && N("SparkA").UpdateState == "失敗" && N("UpGrab").StagedSha == NEW,
                  $"那台標失敗、不能換版；另一台照常（{N("SparkA").UpdateState}）");
            Check(vm.Status.Contains("沒有編譯好"), $"整體狀態說明有幾台沒編好：{vm.Status}");

            Reset(); nodes["UpGrab"].Build = "failed";
            await vm.PrepareUpdateCommand.ExecuteAsync(null);
            Check(N("UpGrab").StagedSha == "" && vm.LogText.Contains("cfaoi_ip.cpp:12 error"), "編譯失敗 → 錯誤訊息進紀錄、不能換版");

            Console.WriteLine("maint：換版要先確認");
            Reset();
            vm.SwitchUpdateCommand.Execute(null);
            Check(vm.AwaitingConfirm && vm.ConfirmText.Contains("上排 IP → 上 Grab") && Count("SparkA:update_switch") == 0,
                  $"按換版 → 先顯示確認（順序 ip → Grab），還沒送任何換版命令：{vm.ConfirmText}");
            vm.CancelConfirmCommand.Execute(null);
            Check(!vm.AwaitingConfirm && Acts().Count == 0 && vm.Status == "已取消", "取消 → 什麼都沒送");

            Console.WriteLine("maint：正常換版");
            Reset();
            var (ok, took) = await RunSwitch();
            Check(ok, "流程結束、不忙碌");
            Check(Before("UpGrab:info", "SparkA:backup") && Before("SparkA:backup", "SparkA:update_switch")
                  && Before("UpGrab:backup", "SparkA:update_switch"), "先全部確認閒置、全部備份，才開始換");
            Check(Before("SparkA:update_switch", "UpGrab:update_switch"), "先 ip 後 Grab");
            Check(Acts().Where(a => a.EndsWith(":update_switch")).Count() == 2 && Count("SparkA:update_rollback") == 0, "各換一次、沒有退版");
            string swParams; lock (callLock) swParams = calls.First(c => c.StartsWith("SparkA:update_switch:"));
            Check(swParams.Contains(NEW), "update_switch 帶 sha（代理比對是不是同一版）");
            Check(Directory.GetFiles(vm.BackupFolder, "*.tgz", SearchOption.AllDirectories).Length == 2
                  && Directory.GetFiles(vm.BackupFolder, "*.part", SearchOption.AllDirectories).Length == 0, "換版前備份抓回兩份、沒有 .part");
            Check(N("SparkA").StagedSha == "" && N("UpGrab").UpdateState == "✓ 已換新版" && vm.Status.Contains("換版 完成"), $"狀態：{N("UpGrab").UpdateState} / {vm.Status}");
            vm.SwitchUpdateCommand.Execute(null);
            Check(!vm.AwaitingConfirm && vm.Status.Contains("沒有編譯好的新版"), "換完再按一次換版 → 不會重送（StagedSha 已清）");

            Console.WriteLine("maint：ip 成功、Grab 新版起不來（代理自己換回）→ ip 也換回");
            Reset(grabSw: "fail");
            (ok, _) = await RunSwitch();
            Check(ok, "流程結束");
            Check(Before("UpGrab:update_switch", "SparkA:update_rollback") && Count("SparkA:update_rollback") == 1 && !nodes["SparkA"].Switched,
                  "Grab 失敗後 ip 也換回（不留 ip 新、Grab 舊）");
            string rbParams; lock (callLock) rbParams = calls.First(c => c.StartsWith("SparkA:update_rollback:"));
            Check(rbParams.Contains(NEW) && rbParams.Contains("force_idle"), "自動退版帶 sha（只退這一版）");
            Check(vm.Status.Contains("上 Grab 換版失敗") && vm.Status.Contains("上排 IP 也換回舊版"), $"狀態文字：{vm.Status}");
            Check(N("UpGrab").UpdateState.Contains("已換回") && N("SparkA").UpdateState.Contains("已換回"), $"{N("UpGrab").UpdateState} / {N("SparkA").UpdateState}");

            Console.WriteLine("maint：Grab 換版命令逾時（代理卡住）→ 不卡死、全部換回");
            Reset(grabSw: "hang");
            (ok, took) = await RunSwitch();
            Check(ok && took < TimeSpan.FromSeconds(15), $"逾時後流程結束（{took.TotalSeconds:0.0}s）");
            Check(Count("UpGrab:update_rollback") >= 1 && Count("SparkA:update_rollback") == 1, "逾時 → Grab 與 ip 都送換回（以前逾時直接丟例外、不換回）");
            Check(vm.Status.Contains("逾時"), $"狀態寫出逾時：{vm.Status}");

            Console.WriteLine("maint：Grab 換版中代理斷線");
            Reset(grabSw: "drop");
            (ok, _) = await RunSwitch();
            Check(ok && Count("UpGrab:update_rollback") == 1 && Count("SparkA:update_rollback") == 1 && !nodes["UpGrab"].Switched,
                  "斷線 → 兩台都換回");

            Console.WriteLine("maint：Grab 回 ERR（例如跑貨中）");
            Reset(grabSw: "err");
            (ok, _) = await RunSwitch();
            Check(ok && Count("SparkA:update_rollback") == 1 && vm.Status.Contains("跑貨中"), $"ERR → ip 換回、原因寫出來：{vm.Status}");

            Console.WriteLine("maint：第一台（ip）換完 Control 連不回");
            Reset(); reconnect["SparkA"] = false;
            (ok, _) = await RunSwitch();
            Check(ok && Count("SparkA:update_rollback") == 1 && Count("UpGrab:update_switch") == 0, "ip 換回、Grab 不換");
            Check(vm.Status.Contains("沒連回") && vm.Status.Contains("上 Grab 沒換"), $"狀態：{vm.Status}");

            Console.WriteLine("maint：換版前備份失敗 / 跑貨中 → 一台都不換");
            Reset(); nodes["UpGrab"].BackupFails = true;
            (ok, _) = await RunSwitch();
            Check(ok && Acts().All(a => !a.EndsWith(":update_switch")) && vm.Status.Contains("一台都沒換"), $"Grab 備份失敗 → ip 也不換：{vm.Status}");
            Reset(); nodes["UpGrab"].Busy = "grab 狀態 GRABBING（跑貨中）";
            (ok, _) = await RunSwitch();
            Check(ok && Acts().All(a => !a.EndsWith(":backup") && !a.EndsWith(":update_switch")) && vm.Status.Contains("跑貨中"), "跑貨中 → 不備份、不換");

            Console.WriteLine("maint：代理也有新版 → 重啟代理；代理沒回來 → 換回");
            Reset(sw: "agent");
            (ok, _) = await RunSwitch();
            Check(ok && Before("SparkA:update_switch", "SparkA:self_restart") && Before("SparkA:self_restart", "SparkA:STATUS")
                  && Before("SparkA:STATUS", "UpGrab:update_switch"), "self_restart → 等代理回來（STATUS）→ 才換 Grab");
            Reset(sw: "agent"); nodes["SparkA"].DieOnSelfRestart = true;
            (ok, took) = await RunSwitch();
            nodes["SparkA"].DieOnSelfRestart = false;
            Check(ok && took < TimeSpan.FromSeconds(15) && Count("SparkA:update_rollback") >= 1 && Count("UpGrab:update_switch") == 0,
                  $"代理沒回來 → 試著換回、不換 Grab、不卡死（{took.TotalSeconds:0.0}s；{vm.Status}；{string.Join(",", Acts())}）");
            Check(vm.LogText.Contains("換回舊版失敗") && vm.Status.Contains("代理換新版後沒回來"), "換回也連不上 → 紀錄寫「請到現場」");

            Console.WriteLine("maint：連按兩次");
            Reset(grabSw: "hang"); nodes["UpGrab"].HangMs = 800;
            vm.T.Switch = TimeSpan.FromSeconds(3);
            vm.SwitchUpdateCommand.Execute(null);
            var first = vm.ConfirmCommand.ExecuteAsync(null);
            while (!vm.IsBusy && !first.IsCompleted) await Task.Delay(5);
            vm.SwitchUpdateCommand.Execute(null);
            Check(!vm.AwaitingConfirm && vm.Status.Contains("還在進行中"), $"進行中再按換版 → 不出確認、提示進行中：{vm.Status}");
            vm.RollbackUpdateCommand.Execute(null);
            Check(!vm.AwaitingConfirm, "進行中按換回 → 也不出確認");
            await first;
            Check(Count("SparkA:update_switch") == 1 && Count("UpGrab:update_switch") == 1 && vm.Status.Contains("換版 完成"), "只換一次");
            nodes["UpGrab"].HangMs = 4000; vm.T.Switch = TimeSpan.FromSeconds(1.5);

            Console.WriteLine("maint：手動換回上一版");
            Reset(); nodes["SparkA"].Switched = nodes["UpGrab"].Switched = true; nodes["SparkA"].AgentDown = true;
            vm.RollbackUpdateCommand.Execute(null);
            Check(vm.AwaitingConfirm, "要先確認");
            var rb = vm.ConfirmCommand.ExecuteAsync(null);
            Check(await Task.WhenAny(rb, Task.Delay(15000)) == rb, "不卡死");
            string grabRb; lock (callLock) grabRb = calls.FirstOrDefault(c => c.StartsWith("UpGrab:update_rollback:")) ?? "";
            Check(grabRb != "" && !grabRb.Contains("sha") && !nodes["UpGrab"].Switched, "第一台連不上也繼續換第二台；手動換回不帶 sha（受跑貨中限制）");
            Check(vm.Status.Contains("1 台沒有換回成功"), $"狀態：{vm.Status}");

            Console.WriteLine("maint：還原後服務沒起來 → 不顯示成功");
            Reset();
            var restoreUid = typeof(BackupRestoreViewModel).GetField("_restoreUid", System.Reflection.BindingFlags.NonPublic | System.Reflection.BindingFlags.Instance)!;
            var restoreNode = typeof(BackupRestoreViewModel).GetField("_restoreUidNode", System.Reflection.BindingFlags.NonPublic | System.Reflection.BindingFlags.Instance)!;
            restoreUid.SetValue(vm, "u1"); restoreNode.SetValue(vm, N("SparkA"));
            vm.RestoreRows.Add(RestoreRow.From(new JsonObject { ["path"] = "/home/x/ip/config/a.ini", ["state"] = "diff" }));
            vm.RestoreRows.Add(RestoreRow.From(new JsonObject { ["path"] = "/etc/systemd/system/cfaoi-ip.service", ["state"] = "backup_only" }));
            Check(!vm.RestoreRows[1].Selected && !vm.RestoreRows[1].Selectable && vm.RestoreRows[1].StateText.Contains("只備份"), "只備份的 /etc 檔不預選、不能勾");
            vm.ApplyRestoreCommand.Execute(null);
            Check(vm.AwaitingConfirm && Acts().Count == 0, "還原要先確認");
            await vm.ConfirmCommand.ExecuteAsync(null);
            string ra; lock (callLock) ra = calls.FirstOrDefault(c => c.StartsWith("SparkA:restore_apply:")) ?? "";
            Check(ra.Contains("a.ini") && !ra.Contains("cfaoi-ip.service"), "只送勾選的檔");
            Check(vm.Status.Contains("沒有正常起來") && vm.Status.Contains("SparkA_pre"), $"狀態：{vm.Status}");
        }
        finally
        {
            foreach (var l in listeners) l.Stop();
            try { Directory.Delete(tmp, true); } catch { }
        }
        Console.WriteLine(fail == 0 ? "maint：全部通過" : $"maint：{fail} 項失敗");
        return fail == 0 ? 0 : 1;
    }
}
