using System;
using System.Collections.Generic;
using System.Linq;
using System.Text.Json.Nodes;
using System.Threading.Tasks;
using CfAoiControl.Services;

namespace CfAoiControl.Controllers;

/// <summary>一台相機這片的結果為何不可信。</summary>
public sealed record UnreliableCam(int Cam, string Code, string What);

/// <summary>
/// 每片結果可信度檢查（CF_GET_RESULT 時；2026-12-05）。結果不可信的台 → 併入 CF_GET_RESULT 第 3 參數（未檢清單）回報上位機
/// （＝「待確認」，不可當乾淨 PASS），並開異常卡：
///   IP GET_STATUS panel_report：received &lt; total_slice（缺張）、lost_frames &gt; 0（收圖遺失）→ P05
///   IP GET_STATUS cam_align：該台這片對位失敗，或有對位設定但 Mark 那張沒到 → P04
///   Grab CHECK_HEALTH data.panel_report：faulted（取像中斷線）→ P03；sent &lt; 每片張數、拼接作廢 → P05
/// 欄位不存在（舊版 IP / Grab）→ 該項略過（不誤判），只記一次 log。
/// IP 可能還在處理最後幾張（掃描完約 0.3 s 才出完）：缺張時最多等 waitMs，張數不再增加才判。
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
        var bypass = svc.Config.Grab.BypassCcds.ToHashSet();
        void Add(int cam, string code, string what)
        {
            if (bypass.Contains(cam)) return;
            // 同一台多個原因：斷線 > 缺張 > 對位（先記嚴重的）
            if (res.TryGetValue(cam, out var cur) && Rank(cur.Code) >= Rank(code)) return;
            res[cam] = new UnreliableCam(cam, code, what);
        }

        // ── IP（每台 Spark）──────────────────────────────
        var deadline = DateTime.UtcNow.AddMilliseconds(waitMs);
        foreach (var (name, ip) in svc.Connection.AllIps())
        {
            JsonNode? data = null;
            int lastSum = -1;
            while (true)
            {
                try { data = (await ip.GetStatusAsync())?["data"]; }
                // 查不到 = 不知道這台 Spark 負責的相機有沒有缺張 → 不能略過（略過 = 全部當可信 = 假 PASS）
                catch (Exception ex) { throw new InvalidOperationException($"{name} 狀態查詢失敗：{ex.Message}", ex); }
                var pr = data?["panel_report"] as JsonObject;
                if (pr is null) break;
                int sum = pr.Sum(kv => (int?)kv.Value?["received"] ?? 0);
                bool short_ = pr.Any(kv => ((int?)kv.Value?["received"] ?? 0) < ((int?)kv.Value?["total_slice"] ?? 0));
                if (!short_ || DateTime.UtcNow > deadline || sum == lastSum) break;   // 張數不再增加 = 不會再來了
                lastSum = sum;
                await Task.Delay(400);
            }
            if (data is null) continue;
            var rep = data["panel_report"] as JsonObject;
            if (rep is not null)
                foreach (var (k, v) in rep)
                {
                    if (!int.TryParse(k, out var cam) || v is null) continue;
                    seen.Add(cam);
                    int total = (int?)v["total_slice"] ?? 0, got = (int?)v["received"] ?? 0, lost = (int?)v["lost_frames"] ?? 0;
                    if ((long?)v["cand_max"] is long cm && cm > 0) candMax[cam] = Math.Max(cm, candMax.GetValueOrDefault(cam));
                    if (total > 1 && got < total)
                        Add(cam, "P05", $"CCD{cam:00} 這片只收到 {got} / {total} 張（{name}）。");
                    else if (lost > 0)
                        Add(cam, "P05", $"CCD{cam:00} 這片傳輸中遺失 {lost} 張（{name}）。");
                }
            if (data["cam_align"] is JsonObject ca)
                foreach (var (k, v) in ca)
                {
                    if (!int.TryParse(k, out var cam) || v is null) continue;
                    bool attempted = (bool?)v["attempted"] ?? false, ok = (bool?)v["ok"] ?? false;
                    var curPanel = (long?)rep?[k]?["panel"];
                    bool samePanel = curPanel is null || (long?)v["panel"] == curPanel;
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
                var g = (await grab.CheckHealthAsync())?["data"];
                if (g?["panel_report"] is not JsonObject gp) continue;
                int fpp = (int?)gp["frames_per_panel"] ?? 0;
                foreach (var c in gp["cams"] as JsonArray ?? new JsonArray())
                {
                    if (c is null) continue;
                    int cam = (int?)c["cam_id"] ?? -1;
                    if (cam < 0) continue;
                    seen.Add(cam);
                    if ((bool?)c["faulted"] == true)
                        Add(cam, "P03", (string?)c["error"] ?? "");
                    else if (((int?)c["send_failed"] ?? 0) > 0)
                        Add(cam, "P05", $"CCD{cam:00} 有 {(int?)c["send_failed"]} 張沒送到 Spark（Grab → Spark 傳送失敗）。");
                    else if (((int?)c["stitch_dropped"] ?? 0) > 0)
                        Add(cam, "P05", $"CCD{cam:00} 取像時有 {(int?)c["stitch_dropped"]} 張拼接作廢（網路掉封包），後面的影像位置可能錯開。");
                    else if (fpp > 0 && ((int?)c["sent"] ?? fpp) < fpp && (bool?)gp["done"] == true)
                        Add(cam, "P05", $"CCD{cam:00} 這片只送出 {(int?)c["sent"]} / {fpp} 張。");
                }
            }
            // Grab 查不到時仍有 IP 端每台收圖數把關（缺張照判），加上下面「應出現卻沒出現」的檢查 → 只記錄不中止
            catch (Exception ex) { svc.Log.Warn($"結果檢查：{gname} 狀態查詢失敗（{ex.Message}），改以 Spark 收圖數判斷"); }
        }

        // 應該出現卻完全沒出現在任何報告裡的相機（整台零張、Grab 還沒 done 時原本會漏掉）→ 待確認
        foreach (var cam in svc.GrabCams.Values.SelectMany(c => c).Distinct())
            if (!seen.Contains(cam))
                Add(cam, "P05", $"CCD{cam:00} 這片沒有任何收圖 / 送圖紀錄。");

        return (res.Values.OrderBy(u => u.Cam).ToList(), seen);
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
