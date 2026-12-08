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

/// <summary>異常卡內容（人話、步驟）。文字與設計稿 ⑤ 手冊一致；改這裡 = 改操作員看到的話。</summary>
public static class Issues
{
    private static IssueStep S(string t, string a = "", string l = "") => new(t, a, l);
    private const string Diag = "diag";

    // ── 生產 ───────────────────────────────────────────────
    /// <summary>主機 / 程式離線。diag = 三項自動檢查結果（null = 檢查中）；步驟依離線種類不同。</summary>
    public static Issue P01(string node, string label, string addr, bool isGrab, Controllers.OfflineDiagnosis? diag = null)
    {
        var restartLabel = isGrab ? "重新啟動取像服務" : "重新啟動檢測服務";
        var degrade = isGrab ? S("等不及修好 → 改用一台 Grab 繼續生產（降級，看可行性）", $"degrade:grab:{node}", "降級運轉")
                             : S("等不及修好 → 改由另一台 Spark 計算（降級，看可行性）", $"degrade:spark:{node}", "降級運轉");
        var steps = diag?.Kind switch
        {
            Controllers.OfflineKind.HostDown => new List<IssueStep>
            {
                S("看這台主機的電源燈；沒亮 → 開機"),
                S("看控制網路線兩端的燈號 → 重插或換線；主機當機就長按電源重開"),
                degrade,
            },
            Controllers.OfflineKind.HostHung => new List<IssueStep>
            {
                S("主機網路有通但系統沒反應：等 1 分鐘"),
                S("仍不行 → 重新開機這台（系統狀態），系統狀態也不行就按主機電源", "nav:settings", "開系統狀態"),
                degrade,
            },
            Controllers.OfflineKind.ServiceDown => new List<IssueStep>
            {
                S("主機和網路都正常，是程式停了；系統會自動重啟，等 30 秒"),
                S($"30 秒沒恢復 → {restartLabel}", $"restart:{node}", restartLabel),
                S("一天停兩次以上 → 收診斷包交給工程師", Diag, "收診斷包"),
                degrade,
            },
            _ => new List<IssueStep>
            {
                S("系統正在自動檢查原因（主機 ping / 節點代理 / 程式），幾秒後這裡會更新"),
                S("到系統狀態看這台是否綠燈", "nav:settings", "開系統狀態"),
                degrade,
            },
        };
        return new Issue
        {
            Key = $"P01:{node}", Code = "P01", Owner = IssueOwner.Operator, Node = node,
            Title = $"{label} 離線",
            What = diag is null ? $"{label}（{addr}）連續 2 次心跳沒回應。正在自動檢查原因…"
                                : $"{label}（{addr}）：{diag.Summary}。" + diag.Kind switch
                                  {
                                      Controllers.OfflineKind.HostDown => "判斷：主機關機或網路線斷。",
                                      Controllers.OfflineKind.HostHung => "判斷：主機卡住（網路通、系統沒反應）。",
                                      Controllers.OfflineKind.ServiceDown => "判斷：主機與網路正常，程式停了。",
                                      _ => "判斷不出來（可能剛恢復或網路抖動）。",
                                  },
            Impact = "上位機問「就緒」會回未就緒（附原因），不會送新片；正在跑的片它負責的台結果會標「待確認」或取不到。",
            Steps = steps,
        };
    }

    public static Issue P02(string reason, string detail, bool busy = false, string grabNode = "") => new()
    {
        Key = "P02", Code = "P02", Owner = IssueOwner.Operator, Node = grabNode,
        Title = busy ? "相機被其他程式佔用" : "相機開不起來",
        What = string.IsNullOrEmpty(detail) ? reason : $"{reason}（{detail}）",
        Impact = "這片不取像，已回報上位機失敗原因。",
        Steps = busy ? new()
        {
            S("關掉正在用相機的程式：一鍵取像、pylon Viewer、eBUS Player 或調機網頁工具"),
            S("關掉後等 5 秒，請上位機重新送這片（或按主控台 LOAD_RECIPE）"),
            S("找不到是哪個程式 → 重新開機該台 Grab 主機，或收診斷包叫工程師", Diag, "收診斷包"),
        } : new()
        {
            S("到裝機設定 ① 按「掃描相機」，看少了哪幾台", "nav:setup", "開裝機設定"),
            S("少的那幾台：查相機電源燈、網路線兩端燈號，換線或換 port"),
            S("都正常仍開不起來 → 收診斷包叫工程師", Diag, "收診斷包"),
        },
    };

    public static Issue P03(int cam, string err) => new()
    {
        Key = $"P03:{cam}", Code = "P03", Owner = IssueOwner.Operator,
        Title = $"CCD{cam:00} 取像中斷線",
        What = string.IsNullOrEmpty(err) ? $"CCD{cam:00} 在取像途中停止送圖。" : $"CCD{cam:00} 在取像途中停止送圖：{err}",
        Impact = "其他相機照常；這片 CCD 結果不完整，已回報上位機「待確認」。",
        Steps = new()
        {
            S("查這台相機的電源與網路線（線鬆最常見）"),
            S("下一片開始前系統會重新預熱；若仍斷 → 到裝機設定掃描確認它還在", "nav:setup", "開裝機設定"),
            S("反覆斷線 → 收診斷包叫工程師", Diag, "收診斷包"),
        },
    };

    public static Issue P04(int cam, string what, int times) => new()
    {
        Key = $"P04:{cam}", Code = "P04", Owner = IssueOwner.Operator,
        Title = $"CCD{cam:00} 對位找不到 Mark",
        What = what,
        Impact = $"CCD{cam:00} 用「沒平移」的位置照常檢測，可能多檢或漏檢；這片已回報上位機「待確認」。" +
                 (times > 1 ? $"（已連續 {times} 片）" : ""),
        Steps = new()
        {
            S("偶爾一片：多半是玻璃放偏或 Mark 附近有髒污 → 請機台重新定位或清潔後重跑這片"),
            S("每片都失敗：Mark 不好認 → 到自動調整重新選這台的 Mark", "nav:autotune", "開自動調整"),
            S("很多台同時失敗 → 先確認配方是否正確，收診斷包叫工程師", Diag, "收診斷包"),
        },
    };

    public static Issue P05(int cam, string what) => new()
    {
        Key = $"P05:{cam}", Code = "P05", Owner = IssueOwner.Auto,
        Title = $"CCD{cam:00} 這片有缺張",
        What = what,
        Impact = "缺的那段影像沒有檢測；這片已回報上位機「待確認」。下一片正常就自動解除。",
        Steps = new()
        {
            S("偶爾一次不用處理"),
            S("每片都缺同一台 → 查這台相機的網路線與交換機 port"),
            S("很多台一起缺 → Grab 到 Spark 的連線有問題，收診斷包叫工程師", Diag, "收診斷包"),
        },
    };

    /// <summary>P12 結果檔讀不到（2026-12-08 盤點 F1）：IP 讀不到 &lt;夾&gt;_ResultInfo.json（斷電寫一半 / 硬碟壞 / 還沒寫完）
    /// 回 defect_count = -1。原本 Control 當 0 缺陷 → 假 PASS；現在這台列待確認。</summary>
    public static Issue P12(int cam, int frames) => new()
    {
        Key = $"P12:{cam}", Code = "P12", Owner = IssueOwner.Engineer,
        Title = $"CCD{cam:00} 結果檔讀不到",
        What = $"CCD{cam:00} 這片有 {frames} 張的結果檔（ResultInfo.json）在 Spark 上讀不到或內容損毀——" +
               "可能是寫檔途中斷電、硬碟有問題，或結果還沒寫完上位機就來取。",
        Impact = "這台的缺陷數不可信，已回報上位機「待確認」（不會當成 0 缺陷 PASS）。下一片正常就自動解除。",
        Steps = new()
        {
            S("偶爾一次：請上位機重送這片或人工判定"),
            S("每片都發生 → 查這台 Spark 的硬碟（使用率、SMART）與 IP 服務 log", "nav:settings", "開系統狀態"),
            S("收診斷包叫工程師", Diag, "收診斷包"),
        },
    };

    public static Issue P06(string cams, int frames) => new()
    {
        Key = "P06", Code = "P06", Owner = IssueOwner.Operator,
        Title = $"缺陷爆量：{cams}",
        What = $"{cams} 這片有 {frames} 張缺陷數達上限（10000）——多半不是真的缺陷，而是影像或參數不對。",
        Impact = "這片已判 NG 回報上位機（不會當成 PASS）。",
        Steps = new()
        {
            S("剛換型號 → 到自動調整重新調參", "nav:autotune", "開自動調整"),
            S("沒換型號 → 查這台鏡頭髒污、光源是否有亮 / 閃爍、玻璃是否放好"),
            S("連續多片都爆量 → 收診斷包叫工程師", Diag, "收診斷包"),
        },
    };

    /// <summary>P11 候選異常多（只提醒，不影響結果）：過濾前候選數 ≥ 配方 CandWarnCount（預設 10000），但過濾後不多 →
    /// 上位機照常收到原結果；提醒人員看趨勢（多半是 Pitch / 對位 / 光源 / 鏡頭）。</summary>
    public static Issue P11(string cams, long maxCand, int threshold) => new()
    {
        Key = "P11", Code = "P11", Owner = IssueOwner.Operator,
        Title = $"候選點異常多（提醒）：{cams}",
        What = $"{cams} 這片在過濾前的候選點最多 {maxCand} 顆（提醒門檻 {threshold}，配方 CandWarnCount），過濾後缺陷不多。",
        Impact = "只是提醒：這片結果照常回報上位機，沒有改判。小雜訊本來就該濾掉，但數量多到這樣通常代表影像條件變了。",
        Steps = new()
        {
            S("剛換型號 → 確認 Pitch 與對位（自動調整重新調參）", "nav:autotune", "開自動調整"),
            S("沒換型號 → 查這台鏡頭髒污、光源亮度 / 閃爍、玻璃放置"),
            S("連續多片都出現 → 收診斷包叫工程師", Diag, "收診斷包"),
        },
    };

    public static Issue P07(string recipe, string err) => new()
    {
        Key = "P07", Code = "P07", Owner = IssueOwner.Engineer,
        Title = $"配方 {recipe} 被拒載",
        What = err,
        Impact = "Spark 保留上一個配方，這片不跑；已回報上位機。",
        Steps = new()
        {
            S("確認上位機要的型號 / 配方名稱正確"),
            S("剛做完自動調整 → 到自動調整重新「套用」一次", "nav:autotune", "開自動調整"),
            S("仍被拒 → 收診斷包叫工程師（訊息已記錄）", Diag, "收診斷包"),
        },
    };

    public static Issue P08(string err) => new()
    {
        Key = "P08", Code = "P08", Owner = IssueOwner.Engineer,
        Title = "取不到檢測結果",
        What = err,
        Impact = "這片沒有結果，已回報上位機「結果取得失敗」（不會當成 0 缺陷）。",
        Steps = new()
        {
            S("看 Spark 是否斷線（主控台上方燈號 / 系統狀態）", "nav:settings", "開系統狀態"),
            S("Spark 恢復後請上位機重送這片，或人工判定"),
            S("收診斷包叫工程師", Diag, "收診斷包"),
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
            S("照原因處理：「未連線」→ 系統狀態看那台；「診斷模式中」→ 系統狀態按「結束並回生產」", "nav:settings", "開系統狀態"),
            S("排除後上位機下次詢問就會變成就緒，不用重開 Control"),
        },
    };

    public static Issue P10(string node) => new()
    {
        Key = $"P10:{node}", Code = "P10", Owner = IssueOwner.Auto,
        Title = $"{node} 重新啟動過",
        What = $"{node} 的檢測程式重新啟動（當機自動重啟或被重啟），重啟後回到預設配方。",
        Impact = "Control 已自動重送目前配方；重啟當下正在跑的片可能沒有結果。",
        Steps = new()
        {
            S("不用處理；一天重啟多次 → 收診斷包叫工程師", Diag, "收診斷包"),
        },
    };

    // ── 換型號（自動調整）───────────────────────────────────
    public static Issue T08(string node) => new()
    {
        Key = $"T08:{node}", Code = "T08", Owner = IssueOwner.Auto,
        Title = $"自動調整：{node} 中途斷線",
        What = $"{node} 連續查詢沒有回應，它負責的台這輪標「沒結果」，本輪已結束。",
        Impact = "其他 Spark 的結果照常可用。",
        Steps = new()
        {
            S("到系統狀態看這台 Spark 是否恢復", "nav:settings", "開系統狀態"),
            S("恢復後到自動調整按「重調未完成的台」", "nav:autotune", "開自動調整"),
        },
    };

    // ── 設定檔（2026-12-08 盤點 F5）──────────────────────────────
    /// <summary>C01：appsettings.json 損毀。failed = 連備份都不能用（以預設設定啟動，所有位址未設定 → 不能生產）。</summary>
    public static Issue C01(string why, bool failed) => new()
    {
        Key = "C01", Code = "C01", Owner = IssueOwner.Engineer,
        Title = failed ? "設定檔損毀，無法還原" : "設定檔損毀，已用備份還原",
        What = why,
        Impact = failed ? "Control 用預設設定啟動，連不到任何主機 → 不能生產。"
                        : "已自動改用上一份好的設定（appsettings.json.bak），可以照常生產；損毀的檔案留成 .corrupt-時間 供查。",
        Steps = failed
            ? new() { S("從備份或其他上位機複製一份 appsettings.json 回程式資料夾，重開 Control"), S("收診斷包叫工程師", Diag, "收診斷包") }
            : new() { S("確認系統狀態各主機連線正常", "nav:settings", "開系統狀態"), S("近期改過的設定可能要重設一次；常發生 → 查這台電腦的硬碟 / 斷電紀錄") },
    };

    // ── 系統（小助手健康監看，2026-12-06）──────────────────────
    public static Issue S01(string why) => new()
    {
        Key = "S01", Code = "S01", Owner = IssueOwner.Operator,
        Title = "小助手不能用",
        What = why,
        Impact = "不影響生產。問答暫停；網路健檢、幫我修、自我測試照常可用。",
        Steps = new()
        {
            S("先跑網路健檢，看是不是網路問題", "nav:netcheck", "網路健檢"),
            S("到系統狀態看兩台 Spark 是否綠燈", "nav:settings", "開系統狀態"),
            S("仍不行 → 收診斷包交給工程師", Diag, "收診斷包"),
        },
    };

    public static Issue S02(string why) => new()
    {
        Key = "S02", Code = "S02", Owner = IssueOwner.Engineer,
        Title = "小助手知識庫版本不對",
        What = why,
        Impact = "不影響生產。小助手的回答可能是舊資料。",
        Steps = new() { S("請工程師更新 Spark 上的知識庫") },
    };

    public static Issue S03(double ageH, double maxH) => new()
    {
        Key = "S03", Code = "S03", Owner = IssueOwner.Engineer,
        Title = "小助手知識庫備份太舊",
        What = $"最新備份是 {ageH:0} 小時前（上限 {maxH:0} 小時）。",
        Impact = "不影響生產。Spark 壞掉時知識庫可能救不回來。",
        Steps = new() { S("請工程師檢查知識庫自動備份") },
    };
}
