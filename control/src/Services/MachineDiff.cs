using System;
using System.Collections.Generic;
using System.Linq;
using CfAoiControl.Models;

namespace CfAoiControl.Services;

// ============================================================================
// 「檢查整台機台」（裝機設定首頁，2026-12-08）：應該的樣子 vs 現在的樣子 → 一張張「要處理的事」卡片。
//   應該的樣子 = machine_setup.json（Camera n 綁哪台）+ camera_layout.json（M4_6 = Camera 20）+ IP 規則
//   現在的樣子 = 每台 Grab 代理 CAMNET 掃到的相機、每台 Grab 的 cam_map、哪台 Grab 有回應、接線檢查的問題
// 每張卡只有一個主按鈕：
//   Auto  「自動修好」  改 IP、補 Grab 對照、更新綁定（不用問人）
//   Ask   「點它裝在哪」 出廠名的新相機 → 人在 3D / 正視圖點位置 → 一次寫好名字 + IP + 對照
//   Guide 「教我接」    要動手（插錯區、線鬆、主機沒開）→ 3D 標出該看哪裡，接好再檢查
// 純函式：不連線、不改檔（selftest machinediff 直接餵資料）。執行修法在 SetupViewModel。
// ============================================================================

public enum DiffFix { Auto, Ask, Guide }

/// <summary>一張「要處理的事」。Highlight = 3D 要標的物件 id（cam:20、host:UpGrab、zone:SW1:right、nic:UpGrab:enp3s0）。</summary>
public sealed record DiffCard(string Kind, string Title, string Detail, DiffFix Fix,
                              int Camera = 0, string Mac = "", string Grab = "",
                              string TargetName = "", string TargetIp = "", string[]? Highlight = null)
{
    public string Button => Fix switch { DiffFix.Auto => "自動修好", DiffFix.Ask => "點它裝在哪", _ => "教我接" };
    public string[] Marks => Highlight ?? Array.Empty<string>();
    /// <summary>排序與顏色：0 先處理（主機沒回應、接線）→ 1 新相機 / 撞名 → 2 可自動修 → 3 沒看到。</summary>
    public int Rank => Kind switch
    {
        "GrabDown" or "Wiring" => 0,
        "NewCamera" or "NameClash" or "WrongRow" => 1,
        "CamMissing" => 3,
        _ => 2,
    };
}

/// <summary>掃到的一台相機（由 CAMNET discover 的 devices 轉來；與 SetupDevice 同欄位，但不帶 UI 狀態）。</summary>
public sealed record SeenCamera(string Mac, string Ip, string UserId, int Cam, string NameKind, string Kind,
                                string Grab, bool Reachable = true, bool? Busy = null, string Model = "", string Serial = "");

/// <summary>接線檢查（PLANT check_wiring）整理出的一個問題。Auto = plantctl 有修法；否則人要動手。</summary>
public sealed record WiringIssue(string Text, bool Auto, string[] Highlight);

public sealed class DiffInput
{
    public required MachineSetupModel Model { get; init; }
    public IReadOnlyList<SeenCamera> Cameras { get; init; } = Array.Empty<SeenCamera>();
    /// <summary>Grab 代理名 → 有沒有回應（掃描成功）。沒列 = 視為有回應。</summary>
    public IReadOnlyDictionary<string, bool> GrabUp { get; init; } = new Dictionary<string, bool>();
    /// <summary>Grab 代理名 → 目前 cam_map（LIST_CAMERAS 推回或讀檔）；沒列 = 不知道（不出「補對照」卡）。</summary>
    public IReadOnlyDictionary<string, IReadOnlyCollection<CamMapEntry>> CamMaps { get; init; } = new Dictionary<string, IReadOnlyCollection<CamMapEntry>>();
    public IReadOnlyList<WiringIssue> Wiring { get; init; } = Array.Empty<WiringIssue>();
    public List<CameraLayoutEntry>? Layout { get; init; }   // null = 程式內建對照表
    /// <summary>代理名 → 現場顯示名（appsettings Agents[].Label，例 UpGrab → 上Grab）；沒列 = 用代理名。</summary>
    public IReadOnlyDictionary<string, string> Labels { get; init; } = new Dictionary<string, string>();
}

public static class MachineDiff
{
    /// <summary>沒看到的相機超過這個數 → 合併成一張卡（新機台 55 台都還沒接時不要洗版）。</summary>
    public const int MissingGroupAt = 6;

    public static List<DiffCard> Compare(DiffInput inp)
    {
        var m = inp.Model;
        var cards = new List<DiffCard>();
        string Name(int cam) => CameraLayoutModel.NameFor(cam, inp.Layout);
        string Who(SeenCamera c) => $"{c.Model} {c.Serial}".Trim();
        string RowText(string? row) => row == "down" ? "下排" : "上排";
        string L(string? agent) => agent is { Length: > 0 } && inp.Labels.TryGetValue(agent, out var l) && l.Length > 0 ? l : agent ?? "";
        string? RowOfGrab(string g) => m.Grabs.FirstOrDefault(x => x.Agent == g)?.Row;
        bool Up(string g) => !inp.GrabUp.TryGetValue(g, out var u) || u;

        // ── 主機沒回應：它那排的相機都看不到，先處理這個 ──
        foreach (var g in m.Grabs.Where(g => !Up(g.Agent)))
            cards.Add(new DiffCard("GrabDown", $"{L(g.Agent)} 沒有回應",
                $"{RowText(g.Row)}的相機都看不到。看 {L(g.Agent)} 主機電源燈；KVM 切到它的畫面看是否開機；網路線（控制網）有沒有插好。接好後按「檢查整台機台」。",
                DiffFix.Guide, Grab: g.Agent, Highlight: new[] { "host:" + g.Agent }));

        // ── 接線檢查 ──
        foreach (var w in inp.Wiring)
            cards.Add(new DiffCard("Wiring", w.Auto ? "網路設定不對" : "網路線接錯", w.Text,
                w.Auto ? DiffFix.Auto : DiffFix.Guide, Highlight: w.Highlight));

        // ── 相機 ──
        var byCam = inp.Cameras.Where(c => c.Cam >= 1 && c.Cam <= m.Total).GroupBy(c => c.Cam).ToDictionary(g => g.Key, g => g.ToList());
        foreach (var c in inp.Cameras.Where(c => c.Cam == 0 || c.Cam > m.Total))
        {
            var name = string.IsNullOrWhiteSpace(c.UserId) ? "沒有名字" : $"名字「{c.UserId}」";
            cards.Add(new DiffCard("NewCamera", "有一台新相機，裝在哪個位置？",
                $"{Who(c)}（{name}）接在 {L(c.Grab)}。在左邊的圖點它裝的位置，系統會自動寫好名字、IP 和對照。",
                DiffFix.Ask, Mac: c.Mac, Grab: c.Grab, Highlight: new[] { "host:" + c.Grab }));
        }
        foreach (var (cam, list) in byCam.Where(kv => kv.Value.Count > 1))
            cards.Add(new DiffCard("NameClash", $"兩台相機都說自己是 Camera {cam}（{Name(cam)}）",
                string.Join("、", list.Select(c => $"{Who(c)}（{c.Ip}，在 {L(c.Grab)}）")) +
                $"。拔掉不是裝在這個位置的那台，按「檢查整台機台」；它再接回去時會當新相機問你位置。",
                DiffFix.Guide, Camera: cam, Highlight: new[] { $"cam:{cam}" }));

        foreach (var (cam, list) in byCam.Where(kv => kv.Value.Count == 1))
        {
            var c = list[0];
            var name = Name(cam);
            var want = m.RuleIp(cam);
            var row = m.IsUpper(cam) ? "up" : "down";
            var gRow = RowOfGrab(c.Grab);
            if (gRow is not null && gRow != row && !m.Grabs.Any(g => g.Row == row && g.Agent != c.Grab && !Up(g.Agent)))
            {
                // 上排相機接到下排的網路（或反過來）：取像會被另一台 Grab 開走 → 要動手換孔
                cards.Add(new DiffCard("WrongRow", $"Camera {cam}（{name}）接到{RowText(gRow)}的網路",
                    $"它是{RowText(row)}的相機，卻是 {L(c.Grab)} 看到。把這台相機的網路線改插到{RowText(row)}那一區的孔，再按「檢查整台機台」。",
                    DiffFix.Guide, Camera: cam, Mac: c.Mac, Grab: c.Grab, Highlight: new[] { $"cam:{cam}", "host:" + c.Grab }));
                continue;
            }
            if (c.Ip != want)
                cards.Add(new DiffCard("CamIp", $"Camera {cam}（{name}）的 IP 不對",
                    $"現在 {c.Ip}，應該是 {want}。" + (c.Busy == true ? $"會先暫停 {L(c.Grab)} 的取像，改好自動恢復。" : "按一下自動改好（斷電後也保留）。"),
                    DiffFix.Auto, Camera: cam, Mac: c.Mac, Grab: c.Grab, TargetName: c.UserId, TargetIp: want,
                    Highlight: new[] { $"cam:{cam}" }));
            var slot = m.Slot(cam);
            if (slot is not null && slot.Mac != c.Mac)
                cards.Add(new DiffCard("Rebind", $"Camera {cam}（{name}）換過相機",
                    $"現在是 {Who(c)}（{c.Mac}）" + (slot.Bound ? $"，原本記錄的是 {slot.Model} {slot.Serial}" : "") + "。按一下更新紀錄。",
                    DiffFix.Auto, Camera: cam, Mac: c.Mac, Grab: c.Grab, Highlight: new[] { $"cam:{cam}" }));
            if (inp.CamMaps.TryGetValue(c.Grab, out var map) && !Mapped(map, c, cam))
                cards.Add(new DiffCard("CamMap", $"{L(c.Grab)} 還不認得 Camera {cam}（{name}）",
                    $"相機名字「{c.UserId}」在 {L(c.Grab)} 的對照表裡沒有（或對到別的位置），取像時會被拒開。按一下補上對照。",
                    DiffFix.Auto, Camera: cam, Mac: c.Mac, Grab: c.Grab, TargetName: c.UserId, Highlight: new[] { $"cam:{cam}", "host:" + c.Grab }));
        }

        // ── 該有卻沒看到（它那排的 Grab 有回應才算；主機沒回應已經有一張卡）──
        var missing = new List<int>();
        for (int n = 1; n <= m.Total; n++)
        {
            if (byCam.ContainsKey(n)) continue;
            var row = m.IsUpper(n) ? "up" : "down";
            var grabs = m.Grabs.Where(g => g.Row == row).ToList();
            if (grabs.Count > 0 && grabs.All(g => !Up(g.Agent))) continue;
            missing.Add(n);
        }
        const string howTo = "看相機背面電源燈；網路線兩端（相機、交換機）的燈；燈不亮就重插或換一條線、換一個孔。";
        if (missing.Count > MissingGroupAt)
            cards.Add(new DiffCard("CamMissing", $"還有 {missing.Count} 台相機沒看到",
                $"Camera {SetupPlanner.Ranges(missing)}。新機台還沒接完是正常的；接好後按「檢查整台機台」。{howTo}",
                DiffFix.Guide, Highlight: missing.Select(n => $"cam:{n}").ToArray()));
        else
            foreach (var n in missing)
                cards.Add(new DiffCard("CamMissing", $"Camera {n}（{Name(n)}）沒看到", howTo,
                    DiffFix.Guide, Camera: n, Highlight: new[] { $"cam:{n}" }));

        return cards.OrderBy(c => c.Rank).ThenBy(c => c.Camera).ToList();
    }

    /// <summary>Grab 會不會把這台當成 Camera cam（與 grab CamManager::resolve 同順序：CCDnn 名字 → 名稱對照 → MAC）。</summary>
    public static bool Mapped(IReadOnlyCollection<CamMapEntry> map, SeenCamera c, int cam)
    {
        var byMac = map.FirstOrDefault(e => e.Mac.Length > 0 && NormMac(e.Mac) == NormMac(c.Mac));
        if (c.NameKind == "ccd") return byMac is null || byMac.CamId == cam;
        var byName = map.FirstOrDefault(e => e.UserId.Length > 0 && string.Equals(e.UserId, c.UserId, StringComparison.OrdinalIgnoreCase));
        return (byName ?? byMac)?.CamId == cam;
    }

    /// <summary>補上一台後送給 Grab 的完整 cam_map：同 cam_id / 同 MAC / 同名字的舊條目換掉。CCDnn 名字的相機用 MAC 條目（Grab 不收 CCDnn 的名稱對照）。</summary>
    public static List<CamMapEntry> WithEntry(IEnumerable<CamMapEntry> map, SeenCamera c, int cam)
    {
        var e = c.NameKind == "module" ? new CamMapEntry("", c.UserId, cam, $"CCD{cam:00}") : new CamMapEntry(c.Mac, "", cam, $"CCD{cam:00}");
        var list = map.Where(x => x.CamId != cam
                                  && !(x.Mac.Length > 0 && NormMac(x.Mac) == NormMac(c.Mac))
                                  && !(x.UserId.Length > 0 && string.Equals(x.UserId, c.UserId, StringComparison.OrdinalIgnoreCase)))
                      .ToList();
        list.Add(e);
        return list.OrderBy(x => x.CamId).ToList();
    }

    public static string NormMac(string m) => new string((m ?? "").ToLowerInvariant().Where(Uri.IsHexDigit).ToArray());
}
