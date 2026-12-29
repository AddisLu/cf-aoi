using System;
using System.Collections.Generic;
using System.Linq;
using System.Text.Json.Nodes;
using System.Threading;
using System.Threading.Tasks;
using CfAoiControl.Services;

namespace CfAoiControl.Controllers;

/// <summary>一台相機這片的結果為何不可信。</summary>
public sealed record UnreliableCam(int Cam, string Code, string What);

/// <summary>
/// 每片結果可信度檢查（CF_GET_RESULT 時；2026-12-05）。結果不可信的台 → 併入 CF_GET_RESULT 第 3 參數（未檢清單）回報上位機
/// （＝「待確認」，不可當乾淨 PASS），並開異常卡：
///   IP GET_STATUS panel_report：received &lt; total_slice（缺張）、lost_frames &gt; 0（收圖遺失）→ P05；
///     received &lt; Grab.FramesPerPanel（幀標頭總張數寫錯時的交叉比對）→ P05
///   IP GET_STATUS cam_align：該台這片對位失敗，或有對位設定但 Mark 那張沒到 → P04
///   Grab CHECK_HEALTH data.panel_report：faulted（取像中斷線）→ P03；sent &lt; 每片張數、拼接作廢 → P05
/// 欄位不存在（舊版 IP / Grab）→ 該項略過（不誤判），只記一次 log。
/// IP 可能還在處理最後幾張（掃描完約 0.3 s 才出完）：缺張時最多等 waitMs，張數不再增加才判。
/// 逾時（A9/A10）：IP GET_STATUS / Grab CHECK_HEALTH 各帶 5 s 逾時（IP 逾時 → 丟例外 → CF_GET_RESULT 回 ERR；Grab 逾時只記錄）；
/// CF_GRAB_START 後超過 timeout_ms（沒給 40 s）Grab 還沒 done → <see cref="WatchPanel"/> 開 P05 卡，沒收完的台列待確認。
/// </summary>
public static class PanelHealth
{
    /// <summary>上次 EvaluateAsync 看到的「過濾前候選數」每台最大值（P11 只提醒用；不影響 Bad）。</summary>
    public static Dictionary<int, long> LastCandMax { get; private set; } = new();

    public static async Task<(List<UnreliableCam> Bad, HashSet<int> Checked)> EvaluateAsync(AppServices svc, int waitMs = 3000)
    {
        var candMax = new Dictionary<int, long>();
        LastCandMax = candMax;
        var res = new Dictionary<int, UnreliableCam>();
        var seen = new HashSet<int>();
        var bypass = svc.Config.Grab.NotMine.ToHashSet();
        void Add(int cam, string code, string what)
        {
            if (bypass.Contains(cam)) return;
            // 同一台多個原因：斷線 > 缺張 > 對位（先記嚴重的）
            if (res.TryGetValue(cam, out var cur) && Rank(cur.Code) >= Rank(code)) return;
            res[cam] = new UnreliableCam(cam, code, what);
        }

        // ── IP（每台 Spark）──────────────────────────────
        // 這一片的 panel hash（與 Grab / CF_GET_RESULT 取結果夾同算法）。panel_report 每台保留「最後一片」的紀錄：
        // 這片沒送圖的台，留的是上一片的數字 → 不可當這片的資料（2026-12-08 實驗室：上一片 15/31 被算到這片；
        // 反過來上一片若 31/31，這片 0 張的台會被當完整 = 假 PASS）。沒有 panel 欄位（舊版 IP）→ 照舊當這片。
        uint? curHash = svc.LastLoad is { } ll0
            ? IpClient.PanelHash(string.IsNullOrEmpty(ll0.PanelId) ? ll0.Recipe : ll0.PanelId) : null;
        bool ThisPanel(JsonNode? v) => curHash is null || (long?)v?["panel"] is not long p || (uint)p == curHash.Value;
        int expected = svc.FramesThisPanel;   // 0 = 連續模式（legacy）→ 不比
        bool warnedOver = false;
        var deadline = DateTime.UtcNow.AddMilliseconds(waitMs);
        foreach (var (name, ip) in svc.Connection.AllIps())
        {
            JsonNode? data = null;
            int lastSum = -1;
            while (true)
            {
                // 帶逾時（A10）：IP 卡住 → 丟 CommandTimeoutException →（照現行規則）CF_GET_RESULT 回 ERR
                try { data = (await ip.GetStatusAsync(IpStatusTimeout))?["data"]; }
                // 查不到 = 不知道這台 Spark 負責的相機有沒有缺張 → 不能略過（略過 = 全部當可信 = 假 PASS）
                catch (Exception ex) { throw new InvalidOperationException($"{name} 狀態查詢失敗：{ex.Message}", ex); }
                var pr = data?["panel_report"] as JsonObject;
                if (pr is null) break;
                int sum = pr.Where(kv => ThisPanel(kv.Value)).Sum(kv => (int?)kv.Value?["received"] ?? 0);
                bool short_ = pr.Any(kv => ThisPanel(kv.Value) &&
                    ((int?)kv.Value?["received"] ?? 0) < Math.Max((int?)kv.Value?["total_slice"] ?? 0, expected));
                if (!short_ || DateTime.UtcNow > deadline || sum == lastSum) break;   // 張數不再增加 = 不會再來了
                lastSum = sum;
                await Task.Delay(400);
            }
            if (data is null) continue;
            // 每片結果檢查時的 IP 狀態快照落地（cand_max / started_at / panel_report）→ 每日摘要校準 P11 門檻、算 IP 重啟
            try
            {
                var snap = new System.Text.Json.Nodes.JsonObject
                {
                    ["time"] = Services.LogFiles.Stamp(DateTime.Now), ["node"] = name,
                    ["panel_id"] = svc.LastLoad?.PanelId ?? "", ["data"] = data.DeepClone(),
                };
                Services.LogFiles.Append(Services.LogFiles.IpStatusPrefix, DateTime.Now, snap.ToJsonString());
            }
            catch { /* 落地失敗不影響結果判斷 */ }
            var rep = data["panel_report"] as JsonObject;
            if (rep is not null)
                foreach (var (k, v) in rep)
                {
                    if (!int.TryParse(k, out var cam) || v is null) continue;
                    if (!ThisPanel(v)) continue;     // 上一片留下的紀錄：這片沒收到這台的圖（不算 seen → 下方「應出現卻沒出現」把關）
                    seen.Add(cam);
                    int total = (int?)v["total_slice"] ?? 0, got = (int?)v["received"] ?? 0, lost = (int?)v["lost_frames"] ?? 0;
                    if ((long?)v["cand_max"] is long cm && cm > 0) candMax[cam] = Math.Max(cm, candMax.GetValueOrDefault(cam));
                    if (total > 1 && got < total)
                        Add(cam, "P05", $"CCD{cam:00} 這片只收到 {got} / {total} 張（{name}）。");
                    // 張數交叉比對（2026-12-08）：幀標頭的總張數由送端寫，寫錯時（實驗室 R3a：標頭寫 15、實際該 31）
                    // IP 自己會判完整。拿 Control 設定的每片張數（＝CF_GRAB_START 傳給 Grab 的 frames_per_panel）再比一次；
                    // 收到的比設定少 → 待確認。收到的比設定多只記 log（設定可能沒跟著換片型改），不判不可信。
                    else if (expected > 0 && got < expected)
                        Add(cam, "P05", $"CCD{cam:00} 這片只收到 {got} 張，設定每片 {expected} 張" +
                                        (total != expected ? $"（幀標頭寫 {total} 張，和設定不符）" : "") + $"（{name}）。");
                    else if (expected > 0 && total > expected && !warnedOver)
                    {
                        warnedOver = true;
                        svc.Log.Warn($"結果檢查：CCD{cam:00} 幀標頭每片 {total} 張，多於設定 Grab.FramesPerPanel={expected}——請確認設定是否跟著片型更新");
                    }
                    else if (lost > 0)
                        Add(cam, "P05", $"CCD{cam:00} 這片傳輸中遺失 {lost} 張（{name}）。");
                }
            if (data["cam_align"] is JsonObject ca)
                foreach (var (k, v) in ca)
                {
                    if (!int.TryParse(k, out var cam) || v is null) continue;
                    bool attempted = (bool?)v["attempted"] ?? false, ok = (bool?)v["ok"] ?? false;
                    var curPanel = (long?)rep?[k]?["panel"];
                    bool samePanel = curHash is not null && (long?)v["panel"] is long ap
                        ? (uint)ap == curHash.Value                                 // 有這片的 hash → 直接比
                        : curPanel is null || (long?)v["panel"] == curPanel;        // 沒有（未載配方）→ 舊規則
                    if (attempted && !ok && samePanel)
                    {
                        double score = (double?)v["score"] ?? 0;
                        var err = (string?)v["error"] ?? "";
                        Add(cam, "P04", err.Contains("outside", StringComparison.OrdinalIgnoreCase) || err.Contains("超出")
                            ? $"CCD{cam:00} 的 Mark 搜尋範圍超出影像（玻璃可能放偏太多）。"
                            : $"CCD{cam:00} 找 Mark 的相似度 {score:0.00}（要 0.60 以上才算找到）。可能是玻璃放偏或 Mark 附近有髒污。");
                    }
                    else if (!samePanel || !attempted)
                        Add(cam, "P04", $"CCD{cam:00} 這片沒有做對位（Mark 所在的那張沒有收到）。");
                }
        }

        // ── Grab（每台；上下排）──────────────────────────
        foreach (var (gname, grab) in svc.Connection.AllGrabs())
        {
            try
            {
                // 帶逾時（A10）：Grab 卡住只記錄（下方 catch），仍以 Spark 收圖數判斷
                var g = (await grab.CheckHealthAsync(GrabHealthTimeout))?["data"];
                if (g?["panel_report"] is not JsonObject gp) continue;
                int fpp = (int?)gp["frames_per_panel"] ?? 0;
                // A9 整片節拍逾時：GRAB_START 後超過上位機給的 timeout_ms（沒給 40 s）Grab 還沒 done → 沒收完的台列待確認
                bool overdue = GrabOverdue(out var waited) && (bool?)gp["done"] != true;
                foreach (var c in gp["cams"] as JsonArray ?? new JsonArray())
                {
                    if (c is null) continue;
                    int cam = (int?)c["cam_id"] ?? -1;
                    if (cam < 0) continue;
                    seen.Add(cam);
                    if ((bool?)c["faulted"] == true)
                        Add(cam, "P03", (string?)c["error"] ?? "");
                    else if (((int?)c["send_failed"] ?? 0) > 0)
                        Add(cam, "P05", $"CCD{cam:00} 有 {(int?)c["send_failed"]} 張沒送到 ip（Grab → ip 傳送失敗）。");
                    else if (((int?)c["stitch_dropped"] ?? 0) > 0)
                        Add(cam, "P05", $"CCD{cam:00} 取像時有 {(int?)c["stitch_dropped"]} 張拼接作廢（網路掉封包），後面的影像位置可能錯開。");
                    else if (fpp > 0 && ((int?)c["sent"] ?? fpp) < fpp && (bool?)gp["done"] == true)
                        Add(cam, "P05", $"CCD{cam:00} 這片只送出 {(int?)c["sent"]} / {fpp} 張。");
                    else if (overdue && fpp > 0 && ((int?)c["sent"] ?? 0) < fpp)
                        Add(cam, "P05", OverdueText(cam, (int?)c["sent"] ?? 0, fpp, waited));
                }
            }
            // Grab 查不到時仍有 IP 端每台收圖數把關（缺張照判），加上下面「應出現卻沒出現」的檢查 → 只記錄不中止
            catch (Exception ex) { svc.Log.Warn($"結果檢查：{gname} 狀態查詢失敗（{ex.Message}），改以 ip 收圖數判斷"); }
        }

        // 應該出現卻完全沒出現在任何報告裡的相機（整台零張、Grab 還沒 done 時原本會漏掉）→ 待確認
        foreach (var cam in svc.GrabCams.Values.SelectMany(c => c).Distinct())
            if (!seen.Contains(cam))
                Add(cam, "P05", $"CCD{cam:00} 這片沒有任何收圖 / 送圖紀錄。");

        return (res.Values.OrderBy(u => u.Cam).ToList(), seen);
    }

    // ── 逾時（A9 / A10，2026-12-05）────────────────────────
    /// <summary>結果檢查時 IP GET_STATUS 的逾時。</summary>
    public static TimeSpan IpStatusTimeout { get; set; } = TimeSpan.FromSeconds(5);
    /// <summary>結果檢查 / 節拍逾時檢查時 Grab CHECK_HEALTH 的逾時。</summary>
    public static TimeSpan GrabHealthTimeout { get; set; } = TimeSpan.FromSeconds(5);
    /// <summary>上位機沒給 timeout_ms 時的整片節拍上限。</summary>
    public const int DefaultPanelTimeoutMs = 40000;

    private static readonly object _watchLock = new();
    private static long _watchGen;
    private static System.Diagnostics.Stopwatch? _grabStartedAt;   // 最近一次 CF_GRAB_START 成功
    private static int _panelTimeoutMs = DefaultPanelTimeoutMs;
    /// <summary>目前這片的節拍上限（ms；最近一次 CF_GRAB_START 的 timeout_ms，沒給 = 40000）。</summary>
    public static int PanelTimeoutMs { get { lock (_watchLock) return _panelTimeoutMs; } }

    /// <summary>最近一次 CF_GRAB_START 已超過整片節拍上限（waited = 已經過多久）。沒有取像過 → false。</summary>
    public static bool GrabOverdue(out TimeSpan waited)
    {
        lock (_watchLock)
        {
            waited = _grabStartedAt?.Elapsed ?? TimeSpan.Zero;
            return _grabStartedAt is not null && waited.TotalMilliseconds > _panelTimeoutMs;
        }
    }

    private static string OverdueText(int cam, int sent, int fpp, TimeSpan waited) =>
        $"CCD{cam:00} 取像逾時：CF_GRAB_START 後 {waited.TotalSeconds:0} 秒（上限 {_panelTimeoutMs / 1000.0:0.#} 秒）Grab 還沒收完這片，只送出 {sent} / {fpp} 張。";

    /// <summary>
    /// CF_GRAB_START 成功後呼叫（A9）：timeoutMs（上位機 timeout_ms；≤0 → 40 s）到時，任一 Grab 的 panel_report 還沒 done
    /// → 沒收完的台開 P05 卡（說明寫「取像逾時」），之後 CF_GET_RESULT 由 <see cref="EvaluateAsync"/> 列為待確認。
    /// 下一次 CF_GRAB_START 會取代上一個監看。連續模式（每片張數 0）永遠不會 done → 不監看。
    /// 回傳監看 Task（selftest 可 await；生產不等）。
    /// </summary>
    public static Task WatchPanel(AppServices svc, int timeoutMs)
    {
        if (timeoutMs <= 0) timeoutMs = DefaultPanelTimeoutMs;
        long gen;
        lock (_watchLock)
        {
            gen = ++_watchGen;
            _grabStartedAt = System.Diagnostics.Stopwatch.StartNew();
            _panelTimeoutMs = timeoutMs;
        }
        if (svc.FramesThisPanel <= 0) return Task.CompletedTask;
        return Task.Run(async () =>
        {
            await Task.Delay(timeoutMs);
            if (Interlocked.Read(ref _watchGen) != gen) return;          // 已經開始下一片
            foreach (var (gname, grab) in svc.Connection.AllGrabs())
            {
                if (svc.IdleGrabs.ContainsKey(gname)) continue;              // 相機全部停用：報告是以前那片的
                try
                {
                    var gp = (await grab.CheckHealthAsync(GrabHealthTimeout))?["data"]?["panel_report"] as JsonObject;
                    if (gp is null || (bool?)gp["done"] == true) continue;
                    if (Interlocked.Read(ref _watchGen) != gen) return;
                    int fpp = (int?)gp["frames_per_panel"] ?? svc.FramesThisPanel;
                    GrabOverdue(out var waited);
                    var late = new List<int>();
                    var reported = new HashSet<int>();
                    foreach (var c in gp["cams"] as JsonArray ?? new JsonArray())
                    {
                        int cam = (int?)c?["cam_id"] ?? -1;
                        if (cam < 0) continue;
                        reported.Add(cam);
                        int sent = (int?)c!["sent"] ?? 0;
                        if (fpp > 0 && sent >= fpp) continue;
                        late.Add(cam);
                        svc.Issues.Raise(Issues.P05(cam, OverdueText(cam, sent, fpp, waited)));
                    }
                    // Grab 報告裡完全沒出現、但裝機設定綁在這台 Grab 的相機（一張都沒有）
                    if (svc.GrabCams.TryGetValue(gname, out var mine))
                        foreach (var cam in mine.Where(c => !reported.Contains(c) && !svc.Config.Grab.NotMine.Contains(c)))
                        {
                            late.Add(cam);
                            svc.Issues.Raise(Issues.P05(cam, OverdueText(cam, 0, fpp, waited)));
                        }
                    var label = UpstreamWiring.GrabLabel(svc, gname);
                    if (late.Count == 0)
                        // 每台都說送滿了但 done 沒變 true（不該發生）→ 沒有單台可指，開 P08 說明
                        svc.Issues.Raise(Issues.P08($"{label} 取像逾時：CF_GRAB_START 後 {waited.TotalSeconds:0} 秒這片還沒結束（panel_report.done=false）。"));
                    svc.Log.Warn($"整片節拍逾時：{label} CF_GRAB_START 後 {waited.TotalSeconds:0} 秒還沒收完這片" +
                                 (late.Count > 0 ? $"（{string.Join("、", late.Select(c => $"CCD{c:00}"))}）" : "") + "，CF_GET_RESULT 會列為待確認");
                }
                // 查不到 Grab：只記錄（Spark 端收圖數在 CF_GET_RESULT 時仍會把關）
                catch (Exception ex) { svc.Log.Warn($"整片節拍逾時檢查：{gname} 狀態查詢失敗（{ex.Message}）"); }
            }
        });
    }

    private static int Rank(string code) => code switch { "P03" => 3, "P05" => 2, "P04" => 1, _ => 0 };

    /// <summary>依檢查結果開 / 更新 / 解除異常卡（同一台恢復正常 → 該台的 P03/P04/P05 自動解除）。</summary>
    public static void Report(IssueService issues, IReadOnlyList<UnreliableCam> bad, IEnumerable<int> checkedCams,
                              Dictionary<int, int> alignStreak)
    {
        var badSet = bad.Select(b => b.Cam).ToHashSet();
        foreach (var b in bad)
        {
            switch (b.Code)
            {
                case "P04":
                    alignStreak[b.Cam] = alignStreak.TryGetValue(b.Cam, out var n) ? n + 1 : 1;
                    issues.Raise(Issues.P04(b.Cam, b.What, alignStreak[b.Cam]));
                    break;
                case "P03": issues.Raise(Issues.P03(b.Cam, b.What)); break;
                default: issues.Raise(Issues.P05(b.Cam, b.What)); break;
            }
        }
        foreach (var cam in checkedCams.Where(c => !badSet.Contains(c)))
        {
            alignStreak.Remove(cam);
            issues.Resolve($"P04:{cam}"); issues.Resolve($"P05:{cam}"); issues.Resolve($"P03:{cam}");
        }
    }
}
