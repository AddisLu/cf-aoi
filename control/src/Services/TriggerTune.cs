using System;
using System.Collections.Generic;
using System.Linq;
using System.Text.Json.Nodes;

namespace CfAoiControl.Services;

/// <summary>一台相機在一次觸發的 Edge（行號從觸發後第一行起算；-1 = 沒找到）。</summary>
public sealed record EdgeCam(string Node, int CamId, string Label, int Rows, int EdgeLine, double Before, double After, int[] Strip);

/// <summary>一次觸發（所有 Grab 合起來）。</summary>
public sealed record EdgeRun(DateTime At, int Slices, int FrameLines, double LineRate, IReadOnlyList<EdgeCam> Cams);

/// <summary>
/// 觸發調機計算（純邏輯）：Edge 要落在第 1 張中間。用「時間」算延遲（行號 ÷ 行頻），所以和產線速度無關；速度只用來換算顯示的 mm。
/// </summary>
public static class TriggerTune
{
    public const int EdgeMargin = 250;         // 離第 1 張頭尾至少 250 行（約 2 mm）才算穩
    public const int OutlierLines = 2500;      // 和中位數差超過半張 → 可能抓錯，不拿來算

    public sealed record Advice(string Level, string Headline, string Detail, double? NewDelayMs);

    public static double Ms(double lines, double rate) => lines / (rate > 0 ? rate : 12000) * 1000;

    /// <summary>和其他台差太多的（可能抓到玻璃裡的圖案，不是 Edge）。</summary>
    public static HashSet<EdgeCam> Outliers(EdgeRun r)
    {
        var f = r.Cams.Where(c => c.EdgeLine >= 0).OrderBy(c => c.EdgeLine).ToList();
        if (f.Count < 3) return new();
        double med = f[f.Count / 2].EdgeLine;
        return f.Where(c => Math.Abs(c.EdgeLine - med) > OutlierLines).ToHashSet();
    }

    public static (int Min, int Max)? Range(EdgeRun r)
    {
        var bad = Outliers(r);
        var f = r.Cams.Where(c => c.EdgeLine >= 0 && !bad.Contains(c)).Select(c => c.EdgeLine).ToList();
        return f.Count == 0 ? null : (f.Min(), f.Max());
    }

    public static Advice Analyze(IReadOnlyList<EdgeRun> runs, double currentDelayMs, double speedMmS)
    {
        if (runs.Count == 0) return new("info", "等待觸發", "請上位機照常觸發，建議跑 5 片。", null);
        var last = runs[^1];
        double rate = last.LineRate, frame = last.FrameLines;
        int total = last.Cams.Count, found = last.Cams.Count(c => c.EdgeLine >= 0);
        if (total == 0) return new("bad", "沒有收到任何相機的資料", "請確認 Grab 已預熱、相機有出圖。", null);
        if (found * 2 < total)
            return new("bad", $"{total} 台裡只有 {found} 台找到 Edge，算不出延遲",
                "看下面的亮度帶：整條都是玻璃 = 觸發太晚，減少延遲或把 Sensor 往進片方向移；整條都還沒進片 = 觸發太早，增加延遲或把張數加大再量。", null);

        var rs = runs.Select(Range).Where(x => x is not null).Select(x => x!.Value).ToList();
        double mid = rs.Average(x => (x.Min + x.Max) / 2.0);
        double jitter = rs.Max(x => (x.Min + x.Max) / 2.0) - rs.Min(x => (x.Min + x.Max) / 2.0);
        int min = rs.Min(x => x.Min), max = rs.Max(x => x.Max);
        var warn = new List<string>();
        if (found < total) warn.Add($"{total - found} 台沒找到 Edge");
        int odd = Outliers(last).Count;
        if (odd > 0) warn.Add($"{odd} 台和其他台差太多，沒算進去，請看亮度帶");
        if (runs.Count < 5) warn.Add($"目前 {runs.Count} 片，建議跑滿 5 片");
        string tail = (runs.Count > 1 ? $"片與片之間變動 {Ms(jitter, rate):0} ms。" : "") + (warn.Count > 0 ? "注意：" + string.Join("；", warn) + "。" : "");
        string range = $"最早 {Ms(min, rate):0} ms、最晚 {Ms(max, rate):0} ms（第 1 張是 0–{Ms(frame, rate):0} ms）。";

        if (max - min > frame - 2 * EdgeMargin)
            return new("bad", "各台差距超過一張，單靠延遲無法讓全部都落在第 1 張",
                range + $"差距 {Ms(max - min, rate) * speedMmS / 1000:0.#} mm。請檢查相機安裝位置、玻璃歪斜或觸發穩定度。" + tail, null);

        double nd = Math.Round(currentDelayMs + Ms(mid - frame / 2, rate));
        if (min >= EdgeMargin && max <= frame - EdgeMargin)
            return new("ok", "位置正常，不用調整", range + (Math.Abs(nd - currentDelayMs) >= 10 && nd >= 0 ? $"想放到正中間可設 {nd:0} ms。" : "") + tail, nd >= 0 ? nd : null);
        if (nd < 0)
            return new("bad", $"觸發太晚，Sensor 要往進片方向移約 {-nd * speedMmS / 1000:0} mm",
                range + "延遲設 0 還是太晚，加延遲救不了。" + tail, null);
        return new("warn", $"上位機延遲改成 {nd:0} ms", range + $"目前延遲 {currentDelayMs:0} ms。" + tail, nd);
    }

    /// <summary>Grab GET_EDGE 的 data → 相機清單；沒開量測 / 還沒收完 → null。</summary>
    public static (long StartMs, EdgeRun Run)? Parse(string node, JsonNode? d)
    {
        if (d is null || ((int?)d["slices"] ?? 0) <= 0 || (bool?)d["done"] != true) return null;
        var cams = (d["cams"] as JsonArray ?? new()).OfType<JsonObject>().Select(c =>
        {
            int id = (int?)c["cam_id"] ?? 0;
            var ccd = (string?)c["ccd_id"] ?? "";
            return new EdgeCam(node, id, ccd.Length > 0 ? ccd : $"cam{id}", (int?)c["rows"] ?? 0, (int?)c["edge_line"] ?? -1,
                (double?)c["before"] ?? 0, (double?)c["after"] ?? 0,
                (c["strip"] as JsonArray ?? new()).Select(v => (int?)v ?? 0).ToArray());
        }).ToList();
        long t = (long?)d["start_ms"] ?? 0;
        double rate = (double?)d["line_rate"] ?? 0;
        return (t, new EdgeRun(DateTimeOffset.FromUnixTimeMilliseconds(t).LocalDateTime, (int?)d["slices"] ?? 0,
            (int?)d["frame_lines"] ?? 5000, rate > 0 ? rate : 12000, cams));
    }
}
