using System;
using System.Collections.Generic;
using System.Linq;

namespace CfAoiControl.Services;

// ============================================================================
// 異常中心（2026-12-05，設計稿 Claude Design「CF-AOI 操作流程與異常排除」）。
// 每個異常 = 同樣四段：發生什麼（人話）→ 這片會怎樣 → 你要做的 1-2-3（可帶按鈕）→ 還是不行（收診斷包）。
// 代碼：S 裝機 / T 換型號（自動調整）/ P 生產；與設計稿 ⑤ 異常代碼手冊同一套。
// 執行緒安全：任何執行緒都可 Raise/Resolve（上位機 TCP 執行緒、輪詢 timer…），UI 收 Changed 事件後自行 marshal。
// ============================================================================

public enum IssueOwner { Auto, Operator, Engineer }

/// <summary>處理步驟；Action 非空 = 這一步有按鈕（MainWindowViewModel.RunIssueAction 處理）。</summary>
public sealed record IssueStep(string Text, string Action = "", string ActionLabel = "");

public sealed class Issue
{
    public string Key { get; init; } = "";        // 去重鍵（例 "P04:12"）；同 Key 再發生 → 次數 +1、內容更新
    public string Code { get; init; } = "";       // P04
    public string Title { get; set; } = "";       // CCD12 對位找不到 Mark
    public string What { get; set; } = "";        // 發生什麼
    public string Impact { get; set; } = "";      // 這片會怎樣
    public List<IssueStep> Steps { get; set; } = new();
    public IssueOwner Owner { get; init; } = IssueOwner.Operator;
    public DateTime FirstAt { get; set; } = DateTime.Now;
    public DateTime LastAt { get; set; } = DateTime.Now;
    public int Count { get; set; } = 1;
    public DateTime? ResolvedAt { get; set; }
    public string ResolvedBy { get; set; } = "";   // "auto" / "operator"
    public string Node { get; init; } = "";        // 相關節點（P01/P02/P10：降級動作要知道是哪台）
    /// <summary>即時紀錄（時間 + 事件），異常卡下方顯示；最多 30 筆。</summary>
    public List<string> Timeline { get; } = new();
}

public sealed class IssueService
{
    private readonly object _lock = new();
    private readonly List<Issue> _active = new();
    private readonly List<Issue> _history = new();    // 已處理（最多 300 筆；系統設定可查）
    private readonly LogService? _log;
    public event Action? Changed;

    public IssueService(LogService? log = null) { _log = log; }

    public IReadOnlyList<Issue> Active { get { lock (_lock) return _active.ToList(); } }
    public IReadOnlyList<Issue> History { get { lock (_lock) return _history.ToList(); } }
    public bool Has(string key) { lock (_lock) return _active.Any(i => i.Key == key); }

    /// <summary>發生（或再次發生）。回傳是否為新異常。</summary>
    /// <summary>更新內容（例：自動診斷結果）但不算再發生一次。</summary>
    public void Update(Issue i) => Raise(i, countAsNew: false);

    public bool Raise(Issue i, bool countAsNew = true)
    {
        bool isNew;
        int count;
        lock (_lock)
        {
            var cur = _active.FirstOrDefault(x => x.Key == i.Key);
            isNew = cur is null;
            if (cur is null) { _active.Insert(0, i); count = i.Count; }
            else
            {
                cur.Title = i.Title; cur.What = i.What; cur.Impact = i.Impact; cur.Steps = i.Steps;
                cur.LastAt = DateTime.Now;
                if (countAsNew) cur.Count++;
                foreach (var t in i.Timeline) cur.Timeline.Add(t);
                while (cur.Timeline.Count > 30) cur.Timeline.RemoveAt(0);
                count = cur.Count;
            }
        }
        // 落地（鎖外做 I/O）：Update 也走這裡 → action 分 raise / update
        Persist(countAsNew ? "raise" : "update", i.Key, i.Code, i.Title, i.What, count: count, isNew: isNew);
        if (isNew) _log?.Warn($"[異常 {i.Code}] {i.Title}：{i.What}");
        Changed?.Invoke();
        return isNew;
    }

    /// <summary>在某張卡的即時紀錄加一行（卡不存在就略過）。</summary>
    public void Note(string key, string text)
    {
        bool hit;
        string code = "", title = "", what = "";
        lock (_lock)
        {
            var cur = _active.FirstOrDefault(x => x.Key == key);
            hit = cur is not null;
            if (cur is not null)
            {
                cur.Timeline.Add($"{DateTime.Now:HH:mm:ss.f}  {text}");
                while (cur.Timeline.Count > 30) cur.Timeline.RemoveAt(0);
                code = cur.Code; title = cur.Title; what = cur.What;
            }
        }
        if (hit) { Persist("note", key, code, title, what, note: text); Changed?.Invoke(); }
    }

    public void Resolve(string key, string by = "auto")
    {
        bool hit;
        string code = "", title = "", what = "";
        int count = 0;
        lock (_lock)
        {
            var cur = _active.FirstOrDefault(x => x.Key == key);
            hit = cur is not null;
            if (cur is not null)
            {
                _active.Remove(cur);
                cur.ResolvedAt = DateTime.Now; cur.ResolvedBy = by;
                _history.Insert(0, cur);
                if (_history.Count > 300) _history.RemoveAt(_history.Count - 1);
                code = cur.Code; title = cur.Title; what = cur.What; count = cur.Count;
            }
        }
        if (hit)
        {
            Persist("resolve", key, code, title, what, count: count, resolvedBy: by);
            _log?.Info($"[異常] {key} 已{(by == "auto" ? "自動解除" : "由人員關閉")}");
            Changed?.Invoke();
        }
    }

    // ── 落地（問題清單 C1，2026-12-05）：<程式目錄>/logs/issues_<yyyyMMdd>.jsonl，每個動作一行 JSON ──
    // 欄位：time（yyyy-MM-dd HH:mm:ss.fff）、action（raise / update / note / resolve）、key、code、title、what；
    //       raise/update/resolve 另有 count；raise 有 is_new；note 有 note（加的那行）；resolve 有 resolved_by（auto / operator）。
    // 中文不轉 \uXXXX（人直接看得懂）。寫失敗由 LogFiles 吞掉，不影響異常中心。
    private static readonly System.Text.Json.JsonSerializerOptions JsonOpts = new()
    {
        Encoder = System.Text.Encodings.Web.JavaScriptEncoder.UnsafeRelaxedJsonEscaping,
    };

    private static void Persist(string action, string key, string code, string title, string what,
                                int? count = null, bool? isNew = null, string? note = null, string? resolvedBy = null)
    {
        try
        {
            var now = DateTime.Now;
            var o = new System.Text.Json.Nodes.JsonObject
            {
                ["time"] = LogFiles.Stamp(now), ["action"] = action,
                ["key"] = key, ["code"] = code, ["title"] = title, ["what"] = what,
            };
            if (count is not null)      o["count"] = count.Value;
            if (isNew is not null)      o["is_new"] = isNew.Value;
            if (note is not null)       o["note"] = note;
            if (resolvedBy is not null) o["resolved_by"] = resolvedBy;
            LogFiles.Append(LogFiles.IssuesPrefix, now, o.ToJsonString(JsonOpts));
        }
        catch { /* 落地失敗不可影響異常中心 */ }
    }

    /// <summary>某前綴的全部解除（例 "P01:" 連線恢復）。</summary>
    public void ResolvePrefix(string prefix, string by = "auto")
    {
        List<string> keys;
        lock (_lock) keys = _active.Where(x => x.Key.StartsWith(prefix, StringComparison.Ordinal)).Select(x => x.Key).ToList();
        foreach (var k in keys) Resolve(k, by);
    }
}

/// <summary>異常卡內容（人話、步驟）。改這裡 = 改操作員看到的話。
/// 2026-12-09 精簡（Addis：字太多）：每段一句；「你要做的」最多 2 步、每步一句；
/// 「收診斷包」改成每張卡固定的「還是不行」按鈕（IssueItem.DiagStep），不再佔步驟。工程細節進 log。</summary>
public static class Issues
{
    private static IssueStep S(string t, string a = "", string l = "") => new(t, a, l);
    private const string Diag = "diag";

    // ── 生產 ───────────────────────────────────────────────
    /// <summary>主機 / 程式離線。diag = 三項自動檢查結果（null = 檢查中）；步驟依離線種類不同。</summary>
    public static Issue P01(string node, string label, string addr, bool isGrab, Controllers.OfflineDiagnosis? diag = null)
    {
        var restartLabel = isGrab ? "重啟取像" : "重啟檢測";
        var degrade = isGrab ? S("等不及修好 → 先改用一台 Grab 生產", $"degrade:grab:{node}", "降級運轉")
                             : S("等不及修好 → 先改由另一台 ip 計算", $"degrade:spark:{node}", "降級運轉");
        var first = diag?.Kind switch
        {
            Controllers.OfflineKind.HostDown => S("看電源燈和網路線燈號，沒亮就開機或重插線"),
            Controllers.OfflineKind.HostHung => S("等 1 分鐘；還不行就重新開機這台", "nav:settings", "開系統狀態"),
            Controllers.OfflineKind.ServiceDown => S("系統會自動重啟；30 秒沒好就按右邊", $"restart:{node}", restartLabel),
            _ => S("系統正在檢查原因，幾秒後更新"),
        };
        return new Issue
        {
            Key = $"P01:{node}", Code = "P01", Owner = IssueOwner.Operator, Node = node,
            Title = $"{label} 離線",
            What = diag is null ? $"{label} 沒有回應，正在檢查原因…"
                                : $"{label}：{diag.Summary}。" + diag.Kind switch
                                  {
                                      Controllers.OfflineKind.HostDown => "判斷：關機或網路線斷。",
                                      Controllers.OfflineKind.HostHung => "判斷：主機卡住。",
                                      Controllers.OfflineKind.ServiceDown => "判斷：程式停了。",
                                      _ => "判斷不出來（可能剛恢復）。",
                                  },
            Impact = "上位機不會送新片；這台負責的結果標「待確認」。",
            Steps = new() { first, degrade },
        };
    }

    public static Issue P02(string reason, string detail, bool busy = false, string grabNode = "") => new()
    {
        Key = "P02", Code = "P02", Owner = IssueOwner.Operator, Node = grabNode,
        Title = busy ? "相機被其他程式佔用" : "相機開不起來",
        What = string.IsNullOrEmpty(detail) ? reason : $"{reason}（{detail}）",
        Impact = "這片不取像，已回報上位機。",
        Steps = busy ? new()
        {
            S("關掉一鍵取像、pylon Viewer、eBUS 等用相機的程式"),
            S("等 5 秒，請上位機重送這片"),
        } : new()
        {
            S("按「掃描相機」看少了哪台", "nav:setup", "開裝機設定"),
            S("少的那台：查相機電源燈和網路線"),
        },
    };

    public static Issue P03(int cam, string err) => new()
    {
        Key = $"P03:{cam}", Code = "P03", Owner = IssueOwner.Operator,
        Title = $"CCD{cam:00} 取像中斷線",
        What = string.IsNullOrEmpty(err) ? $"CCD{cam:00} 取像途中停止送圖。" : $"CCD{cam:00} 取像途中停止送圖：{err}",
        Impact = "其他相機照常；這片已回報「待確認」。",
        Steps = new()
        {
            S("查這台相機的電源和網路線（最常是線鬆）"),
            S("反覆斷線 → 掃描確認相機還在", "nav:setup", "開裝機設定"),
        },
    };

    public static Issue P04(int cam, string what, int times) => new()
    {
        Key = $"P04:{cam}", Code = "P04", Owner = IssueOwner.Operator,
        Title = $"CCD{cam:00} 對位找不到 Mark",
        What = what,
        Impact = "照常檢測，可能多檢或漏檢；已回報「待確認」。" + (times > 1 ? $"（已連續 {times} 片）" : ""),
        Steps = new()
        {
            S("偶爾一片：重新定位或清潔玻璃後重跑"),
            S("每片都失敗 → 到自動調整重選 Mark", "nav:autotune", "開自動調整"),
        },
    };

    public static Issue P05(int cam, string what) => new()
    {
        Key = $"P05:{cam}", Code = "P05", Owner = IssueOwner.Auto,
        Title = $"CCD{cam:00} 這片有缺張",
        What = what,
        Impact = "缺的那段沒檢，已回報「待確認」；下一片正常就自動解除。",
        Steps = new()
        {
            S("偶爾一次不用處理"),
            S("每片都缺同一台 → 查它的網路線和交換機孔"),
        },
    };

    /// <summary>P12 結果檔讀不到（2026-12-08 盤點 F1）：IP 讀不到 &lt;夾&gt;_ResultInfo.json（斷電寫一半 / 硬碟壞 / 還沒寫完）
    /// 回 defect_count = -1。原本 Control 當 0 缺陷 → 假 PASS；現在這台列待確認。</summary>
    public static Issue P12(int cam, int frames) => new()
    {
        Key = $"P12:{cam}", Code = "P12", Owner = IssueOwner.Engineer,
        Title = $"CCD{cam:00} 結果檔讀不到",
        What = $"CCD{cam:00} 這片有 {frames} 張結果檔讀不到或損毀。",
        Impact = "已回報「待確認」，不會當成 PASS；下一片正常就自動解除。",
        Steps = new()
        {
            S("偶爾一次：請上位機重送或人工判定"),
            S("每片都發生 → 看這台 ip 的硬碟", "nav:settings", "開系統狀態"),
        },
    };

    public static Issue P06(string cams, int frames) => new()
    {
        Key = "P06", Code = "P06", Owner = IssueOwner.Operator,
        Title = $"缺陷爆量：{cams}",
        What = $"{cams} 這片有 {frames} 張缺陷數爆量，多半是影像或參數不對。",
        Impact = "這片已判 NG 回報上位機。",
        Steps = new()
        {
            S("剛換型號 → 重新自動調整", "nav:autotune", "開自動調整"),
            S("沒換型號 → 查鏡頭髒污、光源、玻璃放置"),
        },
    };

    /// <summary>P11 候選異常多（只提醒，不影響結果）：過濾前候選數 ≥ 配方 CandWarnCount（預設 10000），但過濾後不多 →
    /// 上位機照常收到原結果；提醒人員看趨勢（多半是 Pitch / 對位 / 光源 / 鏡頭）。</summary>
    public static Issue P11(string cams, long maxCand, int threshold) => new()
    {
        Key = "P11", Code = "P11", Owner = IssueOwner.Operator,
        Title = $"候選點異常多（提醒）：{cams}",
        What = $"{cams} 這片過濾前候選點最多 {maxCand} 顆（提醒門檻 {threshold}）。",
        Impact = "只是提醒：結果照常回報，沒有改判。",
        Steps = new()
        {
            S("剛換型號 → 重新自動調整", "nav:autotune", "開自動調整"),
            S("沒換型號 → 查鏡頭髒污、光源、玻璃放置"),
        },
    };

    public static Issue P07(string recipe, string err) => new()
    {
        Key = "P07", Code = "P07", Owner = IssueOwner.Engineer,
        Title = $"配方 {recipe} 被拒載",
        What = err,
        Impact = "ip 保留上一個配方，這片不跑。",
        Steps = new()
        {
            S("確認上位機要的型號正確"),
            S("剛做完自動調整 → 再「套用」一次", "nav:autotune", "開自動調整"),
        },
    };

    public static Issue P08(string err) => new()
    {
        Key = "P08", Code = "P08", Owner = IssueOwner.Engineer,
        Title = "取不到檢測結果",
        What = err,
        Impact = "這片沒結果，已回報上位機（不會當成 PASS）。",
        Steps = new()
        {
            S("看 ip 是否斷線", "nav:settings", "開系統狀態"),
            S("ip 恢復後請上位機重送或人工判定"),
        },
    };

    public static Issue P09(string reason) => new()
    {
        Key = "P09", Code = "P09", Owner = IssueOwner.Operator,
        Title = "上位機問「就緒」：未就緒",
        What = reason,
        Impact = "上位機不會送料，直到原因排除。",
        Steps = new()
        {
            S("照原因到系統狀態處理", "nav:settings", "開系統狀態"),
            S("排除後自動變就緒，不用重開 Control"),
        },
    };

    public static Issue P10(string node) => new()
    {
        Key = $"P10:{node}", Code = "P10", Owner = IssueOwner.Auto,
        Title = $"{node} 重新啟動過",
        What = $"{node} 的檢測程式重新啟動過。",
        Impact = "已自動重送配方；當下那片可能沒結果。",
        Steps = new() { S("不用處理；一天多次才需收診斷包") },
    };

    // ── 換型號（自動調整）───────────────────────────────────
    public static Issue T08(string node) => new()
    {
        Key = $"T08:{node}", Code = "T08", Owner = IssueOwner.Auto,
        Title = $"自動調整：{node} 中途斷線",
        What = $"{node} 沒回應，它負責的台這輪沒結果。",
        Impact = "其他 ip 的結果照常可用。",
        Steps = new()
        {
            S("看這台 ip 是否恢復", "nav:settings", "開系統狀態"),
            S("恢復後按「重調未完成的台」", "nav:autotune", "開自動調整"),
        },
    };

    // ── 設定檔（2026-12-08 盤點 F5）──────────────────────────────
    /// <summary>C01：appsettings.json 損毀。failed = 連備份都不能用（以預設設定啟動，所有位址未設定 → 不能生產）。
    /// 已用備份時：損毀檔留成 .corrupt-時間 供查。</summary>
    public static Issue C01(string why, bool failed) => new()
    {
        Key = "C01", Code = "C01", Owner = IssueOwner.Engineer,
        Title = failed ? "設定檔損毀，無法還原" : "設定檔損毀，已用備份還原",
        What = why,
        Impact = failed ? "連不到任何主機，不能生產。" : "已自動改用備份設定，可以照常生產。",
        Steps = failed
            ? new() { S("到系統設定 → 備份還原，還原 Control 設定", "nav:settings", "開系統設定"), S("重開 Control") }
            : new() { S("確認各主機都綠燈", "nav:settings", "開系統狀態"), S("近期改過的設定可能要重設") },
    };

    // ── 系統（小助手健康監看，2026-12-06）──────────────────────
    public static Issue S01(string why) => new()
    {
        Key = "S01", Code = "S01", Owner = IssueOwner.Operator,
        Title = "小助手不能用",
        What = why,
        Impact = "不影響生產；只有問答暫停。",
        Steps = new()
        {
            S("先跑網路健檢", "nav:netcheck", "網路健檢"),
            S("看兩台 ip 是否綠燈", "nav:settings", "開系統狀態"),
        },
    };

    public static Issue S02(string why) => new()
    {
        Key = "S02", Code = "S02", Owner = IssueOwner.Engineer,
        Title = "小助手知識庫版本不對",
        What = why,
        Impact = "不影響生產；回答可能是舊資料。",
        Steps = new() { S("請工程師更新 ip 上的知識庫") },
    };

    public static Issue S03(double ageH, double maxH) => new()
    {
        Key = "S03", Code = "S03", Owner = IssueOwner.Engineer,
        Title = "小助手知識庫備份太舊",
        What = $"最新備份是 {ageH:0} 小時前（上限 {maxH:0} 小時）。",
        Impact = "不影響生產；ip 壞掉時知識庫可能救不回來。",
        Steps = new() { S("請工程師檢查知識庫自動備份") },
    };
}