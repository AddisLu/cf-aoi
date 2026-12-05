using System;
using System.Collections.Generic;
using System.Linq;
using System.Text.Json.Nodes;
using CfAoiControl.Models;

namespace CfAoiControl.Services;

/// <summary>每台 Spark 的預估負載（裝機設定 ② 運算分配）。</summary>
public sealed record SparkLoad(
    string Id, int Cams, double BatchMs, double PeriodMs, double Load, double LagS,
    double BandwidthGbps, int FramesPerPanel, double PanelS, double TaktS, int SlowCams)
{
    public double LoadPct => Load * 100;
    /// <summary>ok（&lt;85%）/ warn（85–100%）/ over（&gt;100%：掃描結束後還要追）。</summary>
    public string Level => Load > 1.0 ? "over" : Load >= 0.85 ? "warn" : "ok";
}

/// <summary>
/// 裝機設定的純邏輯（無 UI、無網路；selftest setup 直接測）：
///   負載估算、快速分配（上下排 / 平分 / 依負載平衡）、每台 Grab 的送圖路由（rdma_dest_map JSON）、ExtraIpNodes。
///
/// 負載模型（2026-12-04 實測 + 8 µm 模擬；docs 第二大腦「實機與重播驗證紀錄」§8–9）：
///   平台 102 mm/s、每張 40 mm → 每 0.392 s 每台相機到一張；一台 Spark 的 IP 主迴圈序列處理
///   → 每批處理 = Σ(該 Spark 每台相機的每張 ms)；負載 = 每批 / 週期。
///   負載 ≤ 100%：掃描結束後約一批的時間出資料；&gt; 100%：每批落後 (每批−週期)，累積到最後一張。
///   Mark 對位在背景執行緒（--align-threads 3），不計入主迴圈。
/// </summary>
public static class SetupPlanner
{
    public const double SlowMs = 13.0;     // 每張 > 13 ms 標「較慢相機」（14 ms = 28 台平均上限）

    public static double MsOf(MachineSetupModel m, CameraSlot c) => c.MsPerFrame > 0 ? c.MsPerFrame : m.DefaultMsPerFrame;

    public static IEnumerable<CameraSlot> Active(MachineSetupModel m) => m.Cameras.Where(c => c.Camera >= 1 && c.Camera <= m.Total);

    public static List<SparkLoad> Estimate(MachineSetupModel m)
    {
        var mp = m.Machine;
        double periodMs = mp.FramePeriodS * 1000;
        int fpp = mp.FramesPerPanel;
        var list = new List<SparkLoad>();
        foreach (var s in m.Sparks)
        {
            var cams = Active(m).Where(c => c.Spark == s.Id).ToList();
            double batch = cams.Sum(c => MsOf(m, c));
            double load = periodMs > 0 ? batch / periodMs : 0;
            double lagMs = cams.Count == 0 ? 0 : batch + Math.Max(0, (fpp - 1) * (batch - periodMs));
            double gbps = periodMs > 0 ? cams.Count * mp.FrameMB * 8 / 1000.0 / (periodMs / 1000.0) : 0;
            list.Add(new SparkLoad(s.Id, cams.Count, batch, periodMs, load, lagMs / 1000.0, gbps,
                                   cams.Count * fpp, mp.ScanS + lagMs / 1000.0, mp.TaktS,
                                   cams.Count(c => MsOf(m, c) > SlowMs)));
        }
        return list;
    }

    // ── 快速分配 ───────────────────────────────────────────────────────────
    /// <summary>上排 → 第一台 Spark、下排 → 第二台（只有一台時全給它）。</summary>
    public static void AssignByRow(MachineSetupModel m)
    {
        if (m.Sparks.Count == 0) return;
        var a = m.Sparks[0].Id;
        var b = m.Sparks[Math.Min(1, m.Sparks.Count - 1)].Id;
        foreach (var c in Active(m)) c.Spark = m.IsUpper(c.Camera) ? a : b;
    }

    /// <summary>依編號平分：55 台 → 前 27 / 後 28（N 台 Spark 一般化：每台 ⌊總數/N⌋，餘數給後面的）。</summary>
    public static void AssignHalf(MachineSetupModel m)
    {
        int k = m.Sparks.Count;
        if (k == 0) return;
        int total = m.Total;
        foreach (var c in Active(m))
        {
            // 第 i 台 Spark 負責 (bounds[i], bounds[i+1]]；bounds 由前往後 floor → 餘數落在後段
            int idx = 0;
            for (int i = 1; i < k; i++)
                if (c.Camera > total * i / k) idx = i;
            c.Spark = m.Sparks[idx].Id;
        }
    }

    /// <summary>依負載平衡：慢的相機先排，每次給目前最輕的 Spark（LPT）。同負載時保持原分配（少搬動）。</summary>
    public static void AssignBalanced(MachineSetupModel m)
    {
        if (m.Sparks.Count == 0) return;
        var sum = m.Sparks.ToDictionary(s => s.Id, _ => 0.0);
        foreach (var c in Active(m).OrderByDescending(c => MsOf(m, c)).ThenBy(c => c.Camera))
        {
            double min = sum.Values.Min();
            var pick = sum.ContainsKey(c.Spark) && sum[c.Spark] - min < 1e-9
                ? c.Spark
                : sum.First(kv => kv.Value - min < 1e-9).Key;
            c.Spark = pick;
            sum[pick] += MsOf(m, c);
        }
        // LPT 之後再局部改善：最重 ↔ 最輕之間「搬一台」或「互換一台」，只要能降低兩者較大值就做
        // （LPT 對大量同值項目 + 少數慢相機會差一點：實例 333/323 → 平分反而 331）
        for (int iter = 0; iter < 200; iter++)
        {
            var load = m.Sparks.ToDictionary(s => s.Id, s => Active(m).Where(c => c.Spark == s.Id).Sum(c => MsOf(m, c)));
            var hi = load.OrderByDescending(kv => kv.Value).First().Key;
            var lo = load.OrderBy(kv => kv.Value).First().Key;
            double diff = load[hi] - load[lo];
            if (diff < 1e-6) break;
            var hs = Active(m).Where(c => c.Spark == hi).ToList();
            var ls = Active(m).Where(c => c.Spark == lo).ToList();
            double best = 0; CameraSlot? mv = null, sw = null;
            foreach (var a in hs)
            {
                double d = MsOf(m, a);                                 // 搬 a：新差 = |diff − 2d|
                double gain = diff - Math.Abs(diff - 2 * d);
                if (gain > best + 1e-6) { best = gain; mv = a; sw = null; }
                foreach (var b in ls)
                {
                    double x = MsOf(m, a) - MsOf(m, b);                // 互換：新差 = |diff − 2x|
                    if (x <= 0) continue;
                    gain = diff - Math.Abs(diff - 2 * x);
                    if (gain > best + 1e-6) { best = gain; mv = a; sw = b; }
                }
            }
            if (mv is null) break;
            mv.Spark = lo;
            if (sw is not null) sw.Spark = hi;
        }
    }

    /// <summary>Camera 切到下一台 Spark（格子點一下）。</summary>
    public static void Cycle(MachineSetupModel m, int cam)
    {
        var c = m.Slot(cam);
        if (c is null || m.Sparks.Count == 0) return;
        int i = m.Sparks.FindIndex(s => s.Id == c.Spark);
        c.Spark = m.Sparks[(i + 1) % m.Sparks.Count].Id;
    }

    // ── 套用 ───────────────────────────────────────────────────────────────
    /// <summary>這台相機的圖由哪台 Grab 送：掃描時看到它的 Grab；沒綁定 → 依排（上排 → row=up 的 Grab）。</summary>
    public static string GrabOf(MachineSetupModel m, CameraSlot c)
    {
        if (!string.IsNullOrEmpty(c.Grab)) return c.Grab;
        var row = m.IsUpper(c.Camera) ? "up" : "down";
        return m.Grabs.FirstOrDefault(g => g.Row == row)?.Agent ?? m.Grabs.FirstOrDefault()?.Agent ?? "";
    }

    /// <summary>套用前檢查：回錯誤清單（空 = 可套用）。</summary>
    public static List<string> Validate(MachineSetupModel m)
    {
        var err = new List<string>();
        if (m.Sparks.Count == 0) err.Add("沒有任何運算單元（Spark）");
        foreach (var s in m.Sparks)
            if (!DestOk(s.RdmaDest)) err.Add($"{s.Id} 的送圖位址「{s.RdmaDest}」應為 IP:PORT");
        var ids = m.Sparks.Select(s => s.Id).ToHashSet();
        var noSpark = Active(m).Where(c => !ids.Contains(c.Spark)).Select(c => c.Camera).ToList();
        if (noSpark.Count > 0) err.Add($"Camera {Ranges(noSpark)} 尚未指定運算單元");
        var noGrab = Active(m).Where(c => string.IsNullOrEmpty(GrabOf(m, c))).Select(c => c.Camera).ToList();
        if (noGrab.Count > 0) err.Add($"Camera {Ranges(noGrab)} 不知道接在哪台 Grab（先做 ① 掃描綁定）");
        return err;
    }

    /// <summary>每台 Grab 的 rdma_dest_map（格式見 grab/src/rdma_dest_map.h；只列該 Grab 的相機）。</summary>
    public static Dictionary<string, JsonObject> BuildRoutes(MachineSetupModel m)
    {
        var res = new Dictionary<string, JsonObject>();
        var dest = m.Sparks.ToDictionary(s => s.Id, s => s.RdmaDest);
        foreach (var grp in Active(m).Where(c => dest.ContainsKey(c.Spark)).GroupBy(c => GrabOf(m, c)))
        {
            if (string.IsNullOrEmpty(grp.Key)) continue;
            var dests = new JsonObject();
            foreach (var byDest in grp.GroupBy(c => dest[c.Spark]).OrderBy(g => g.Key))
                dests[byDest.Key] = new JsonArray(byDest.OrderBy(c => c.Camera).Select(c => (JsonNode)c.Camera).ToArray());
            res[grp.Key] = new JsonObject
            {
                ["_comment"] = $"Control 裝機設定 ② 產生（{DateTime.Now:yyyy-MM-dd HH:mm}）；cam_id = Camera 編號",
                ["dests"] = dests,
            };
        }
        return res;
    }

    /// <summary>有分到相機、且不是 ActiveIpNode 的 Spark 節點 → appsettings ExtraIpNodes（CF_LOAD_RECIPE 全送、GET_RESULT 合併）。</summary>
    public static List<string> ExtraIpNodes(MachineSetupModel m, string activeIpNode)
    {
        var used = Active(m).Select(c => c.Spark).ToHashSet();
        return m.Sparks.Where(s => used.Contains(s.Id) && !string.IsNullOrEmpty(s.Node) && s.Node != activeIpNode)
                       .Select(s => s.Node).Distinct().ToList();
    }

    public static bool DestOk(string s)
    {
        int i = s.LastIndexOf(':');
        return i > 0 && int.TryParse(s[(i + 1)..], out var p) && p is >= 1 and <= 65535 && s[(i + 1)..].All(char.IsDigit);
    }

    /// <summary>[1,2,3,5,7,8] → "1–3, 5, 7–8"。</summary>
    public static string Ranges(IEnumerable<int> xs)
    {
        var a = xs.Distinct().OrderBy(x => x).ToList();
        var parts = new List<string>();
        for (int i = 0; i < a.Count;)
        {
            int j = i;
            while (j + 1 < a.Count && a[j + 1] == a[j] + 1) j++;
            parts.Add(j == i ? $"{a[i]}" : $"{a[i]}–{a[j]}");
            i = j + 1;
        }
        return string.Join(", ", parts);
    }
}
