using System;
using System.Collections.Generic;
using System.Linq;
using System.Threading.Tasks;
using CfAoiControl.Models;

namespace CfAoiControl.Services;

public static partial class SelfTest
{
    // ── 「檢查整台機台」差異卡（MachineDiff，2026-12-08）──────────────────────────
    // 用法：--selftest machinediff（不需任何節點；全部假資料）
    private static Task<int> MachineDiffTest()
    {
        int fail = 0;
        void Check(bool ok, string what, object? detail = null)
        { Console.WriteLine($"  {(ok ? "✓" : "✗ FAIL")} {what}{(ok || detail is null ? "" : "  — " + detail)}"); if (!ok) fail++; }

        var lay = CameraLayoutModel.Load("__none__.json").Cams;
        MachineSetupModel NewModel()
        {
            var m = new MachineSetupModel();
            m.Grabs.Add(new GrabHost { Agent = "UpGrab", Row = "up", Node = "GrabA" });
            m.Grabs.Add(new GrabHost { Agent = "DownGrab", Row = "down", Node = "GrabB" });
            m.EnsureSlots();
            return m;
        }
        SeenCamera Cam(int n, string? name = null, string? ip = null, string grab = "UpGrab", string mac = "")
        {
            name ??= CameraLayoutModel.NameFor(n, lay);
            var (cam, kind) = CameraLayoutModel.Resolve(name, lay);
            return new SeenCamera(mac.Length > 0 ? mac : $"00:30:53:00:00:{n:x2}", ip ?? (n <= 37 ? $"192.168.5.{n}" : $"192.168.4.{n}"),
                                  name, cam, kind, n <= 37 ? "basler" : "iport", grab, Model: "raL8192", Serial: $"2556{n:0000}");
        }
        List<DiffCard> Run(MachineSetupModel m, IEnumerable<SeenCamera> cams, Dictionary<string, bool>? up = null,
                           Dictionary<string, IReadOnlyCollection<CamMapEntry>>? maps = null)
            => MachineDiff.Compare(new DiffInput { Model = m, Cameras = cams.ToList(), GrabUp = up ?? new(), CamMaps = maps ?? new(), Layout = lay });

        // 名字規則
        Check(CameraLayoutModel.NameFor(20, lay) == "M4_6" && CameraLayoutModel.NameFor(40, lay) == "CCD40", "寫入名字：Camera 20 → M4_6、Camera 40 → CCD40");
        Check(CameraLayoutModel.Resolve("m4_6", lay) == (20, "module") && CameraLayoutModel.Resolve("CCD07", lay) == (7, "ccd")
              && CameraLayoutModel.Resolve("raL8192-8gm", lay) == (0, "factory"), "名字換算：M4_6 / CCD07 / 出廠名");

        // 全對 → 沒有卡
        var mOk = NewModel();
        var all = Enumerable.Range(1, 55).Select(n => Cam(n, grab: n <= 37 ? "UpGrab" : "DownGrab")).ToList();
        foreach (var c in all) { var s = mOk.Slot(c.Cam)!; s.Mac = c.Mac; s.UserId = c.UserId; }
        var cards = Run(mOk, all);
        Check(cards.Count == 0, "55 台都對 → 沒有要處理的事", string.Join(" | ", cards.Select(c => c.Title)));

        // 新相機（出廠名）→ 問位置
        cards = Run(mOk, all.Append(new SeenCamera("00:30:53:aa:bb:cc", "192.168.30.9", "", 0, "factory", "basler", "UpGrab", Model: "raL8192", Serial: "25569999")));
        var nc = cards.FirstOrDefault(c => c.Kind == "NewCamera");
        Check(nc is { Fix: DiffFix.Ask, Button: "點它裝在哪", Mac: "00:30:53:aa:bb:cc" }, "出廠名新相機 → 「點它裝在哪」", nc);

        // IP 不對 → 自動修，帶目標 IP 與原名
        var wrongIp = all.Select(c => c.Cam == 20 ? c with { Ip = "192.168.5.120" } : c).ToList();
        var ipc = Run(mOk, wrongIp).FirstOrDefault(c => c.Kind == "CamIp");
        Check(ipc is { Fix: DiffFix.Auto, Camera: 20, TargetIp: "192.168.5.20", TargetName: "M4_6" }, "IP 不對 → 自動修好（.5.20、名字 M4_6 不變）", ipc);

        // 換過相機（同名新相機）→ 自動更新紀錄
        var swapped = all.Select(c => c.Cam == 21 ? c with { Mac = "00:30:53:99:99:99" } : c).ToList();
        Check(Run(mOk, swapped).Any(c => c.Kind == "Rebind" && c.Camera == 21 && c.Fix == DiffFix.Auto), "同位置換了相機 → 自動更新綁定");

        // cam_map：M 名稱沒對照 → 補；CCDnn 名字不需要對照；MAC 條目對錯 → 補
        var maps = new Dictionary<string, IReadOnlyCollection<CamMapEntry>>
        {
            ["UpGrab"] = all.Where(c => c.Cam <= 37 && c.Cam != 22).Select(c => new CamMapEntry("", c.UserId, c.Cam, $"CCD{c.Cam:00}")).ToList(),
            ["DownGrab"] = new List<CamMapEntry> { new("00:30:53:00:00:28", "", 41, "CCD41") },   // Camera 40 的 MAC 被對到 41
        };
        cards = Run(mOk, all, maps: maps);
        Check(cards.Any(c => c.Kind == "CamMap" && c.Camera == 22 && c.TargetName == "M4_4"), "M4_4 不在 UpGrab 對照 → 自動補", string.Join(" | ", cards.Select(c => c.Title)));
        Check(cards.Any(c => c.Kind == "CamMap" && c.Camera == 40), "CCD40 的 MAC 條目對到 41 → 指出來");
        Check(cards.Count(c => c.Kind == "CamMap") == 2, "其他 CCDnn 名字不需要對照（只有 2 張）", cards.Count(c => c.Kind == "CamMap"));
        var merged = MachineDiff.WithEntry(maps["UpGrab"], all[21], 22);
        Check(merged.Count == 37 && merged.Count(e => e.CamId == 22 && e.UserId == "M4_4" && e.Mac == "") == 1, "補對照：M 名稱用 user_id 條目、cam_id 不重複");
        var merged2 = MachineDiff.WithEntry(maps["DownGrab"], all[39], 40);
        Check(merged2.Count == 1 && merged2[0] is { CamId: 40, UserId: "", Mac: "00:30:53:00:00:28" }, "補對照：CCDnn 相機用 MAC 條目、舊的錯條目換掉", string.Join(",", merged2));
        var json = Controllers.GrabClient.CamMapJson(merged.Take(1).Concat(merged2)).ToJsonString();
        Check(!json.Contains("\"mac\":\"\"") && json.Contains("\"user_id\":\"M1_6\"") && json.Contains("\"mac\":\"00:30:53:00:00:28\""), "送給 Grab 的條目 mac / user_id 二選一", json);

        // 撞名、接錯排
        var clash = all.Append(Cam(5, mac: "00:30:53:77:77:77", ip: "192.168.5.105")).ToList();
        Check(Run(mOk, clash).Any(c => c.Kind == "NameClash" && c.Camera == 5 && c.Fix == DiffFix.Guide), "兩台都叫 M1_2 → 教我處理（不自動）");
        var wrongRow = all.Select(c => c.Cam == 10 ? c with { Grab = "DownGrab" } : c).ToList();
        cards = Run(mOk, wrongRow);
        Check(cards.Any(c => c.Kind == "WrongRow" && c.Camera == 10) && !cards.Any(c => c.Kind == "CamIp" && c.Camera == 10), "上排相機被下Grab 看到 → 教我接（不先改 IP）");

        // 沒看到：少量逐台、大量合併；Grab 沒回應時那排不算缺
        cards = Run(mOk, all.Where(c => c.Cam != 3 && c.Cam != 50));
        Check(cards.Count(c => c.Kind == "CamMissing") == 2 && cards.Any(c => c.Title.Contains("M1_4")), "少 2 台 → 2 張卡（寫 M 名稱）", string.Join(" | ", cards.Select(c => c.Title)));
        cards = Run(NewModel(), Array.Empty<SeenCamera>());
        Check(cards.Count == 1 && cards[0].Kind == "CamMissing" && cards[0].Marks.Length == 55, "新機台一台都沒接 → 合併成 1 張", cards.Count);
        cards = Run(mOk, all.Where(c => c.Cam <= 37), up: new() { ["DownGrab"] = false });
        Check(cards.Count == 1 && cards[0] is { Kind: "GrabDown", Grab: "DownGrab" } && cards[0].Marks.Contains("host:DownGrab"),
              "下Grab 沒回應 → 只出 1 張（不再列 18 台沒看到）", string.Join(" | ", cards.Select(c => c.Title)));

        // 排序：主機 → 新相機 → 自動修 → 沒看到
        cards = Run(mOk, wrongIp.Where(c => c.Cam != 3).Append(new SeenCamera("aa", "1.1.1.1", "", 0, "factory", "", "UpGrab")),
                    up: new() { ["DownGrab"] = false });
        Check(cards.Select(c => c.Kind).SequenceEqual(new[] { "GrabDown", "NewCamera", "CamIp", "CamMissing" }), "卡片順序：主機 → 新相機 → 自動修 → 沒看到",
              string.Join(",", cards.Select(c => c.Kind)));

        // 綁定條目：舊檔沒記名字 → MAC；M 名稱 → user_id
        var slot = new CameraSlot { Camera = 20, Mac = "00:30:53:00:00:14" };
        Check(slot.MapEntry is { Mac: "00:30:53:00:00:14", UserId: "" }, "槽位白名單：沒記名字 → MAC 條目");
        slot.UserId = "M4_6";
        Check(slot.MapEntry is { Mac: "", UserId: "M4_6", CamId: 20 }, "槽位白名單：M4_6 → 名稱條目");
        var rt = MachineSetupModel.FromJson(new MachineSetupModel { Cameras = { slot } }.ToJson());
        Check(rt.Slot(20)?.UserId == "M4_6", "machine_setup.json 存讀相機名字");

        Console.WriteLine(fail == 0 ? "✓ 檢查整台機台：差異卡" : $"✗ 檢查整台機台：{fail} 項失敗");
        return Task.FromResult(fail == 0 ? 0 : 1);
    }
}
