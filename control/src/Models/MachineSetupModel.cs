using System;
using System.Collections.Generic;
using System.IO;
using System.Linq;
using System.Text.Json;
using System.Text.Json.Nodes;

namespace CfAoiControl.Models;

// ============================================================================
// 裝機設定（2026-12-05，設計稿 Claude Design「CF-AOI 裝機三步驟」）：
//   ① 相機 IP 與綁定：Camera 1–55 ↔ 實體相機（MAC/序號），名稱 CCDnn + persistent IP（由 Grab 主機的節點代理 CAMNET 設）
//   ② 運算分配：每台相機由哪台 DGX Spark 計算 → 產生每台 Grab 的送圖路由（--rdma-dest-map）+ Control ExtraIpNodes
//   ③ 自動調整參數（既有 AutotuneView）
// 存檔：<程式目錄>/config/machine_setup.json（本機檔，不版控；缺檔 = 依機台預設 L8B 上 37 / 下 18、兩台 Spark）。
// 讀寫一律 JsonNode + Utf8JsonWriter（不走反射序列化：見 ConfigLoader.WriteRoot 註解）。
// ============================================================================

/// <summary>機台參數（負載估算依據）。L8B：102 mm/s、8 µm/px、每張 5000 列、玻璃 2500 mm、節拍 30 s。</summary>
public sealed class MachineParams
{
    public double SpeedMmS { get; set; } = 102;
    public double UmPerPx { get; set; } = 8;
    public int RowsPerFrame { get; set; } = 5000;
    public int WidthPx { get; set; } = 8192;
    public double GlassLengthMm { get; set; } = 2500;
    public double TaktS { get; set; } = 30;

    public double FrameMm => RowsPerFrame * UmPerPx / 1000.0;                       // 40 mm
    public double FramePeriodS => SpeedMmS > 0 ? FrameMm / SpeedMmS : 0;              // 0.392 s
    public int FramesPerPanel => FrameMm > 0 ? (int)Math.Ceiling(GlassLengthMm / FrameMm - 1e-9) : 0;   // 63
    public double ScanS => FramesPerPanel * FramePeriodS;                              // 24.7 s
    public double FrameMB => (double)WidthPx * RowsPerFrame / 1e6;                     // 8-bit 單通道
}

/// <summary>運算單元（DGX Spark）。Node = appsettings Nodes 鍵（Control 連 IP 8200 用）；RdmaDest = Grab 送圖目的地。</summary>
public sealed class SparkUnit
{
    public string Id { get; set; } = "";          // "spark-02"
    public string Node { get; set; } = "";        // "IpSpark2"
    public string RdmaDest { get; set; } = "";    // "192.168.177.12:18515"
}

/// <summary>Grab 主機（節點代理名 = appsettings Agents 的 Name）與它負責的排。</summary>
public sealed class GrabHost
{
    public string Agent { get; set; } = "";       // "UpGrab"
    public string Row { get; set; } = "up";       // up | down
}

/// <summary>一個相機槽（Camera n）。Mac 空 = 尚未綁定。</summary>
public sealed class CameraSlot
{
    public int Camera { get; set; }               // 1..55（= CCDnn = Grab cam_id）
    public string Mac { get; set; } = "";
    public string Serial { get; set; } = "";
    public string Model { get; set; } = "";
    public string Ip { get; set; } = "";
    public string Grab { get; set; } = "";        // 掃描時在哪台 Grab 的代理看到（送圖路由寫到這台）
    public string Spark { get; set; } = "";       // SparkUnit.Id
    public double MsPerFrame { get; set; }        // 每張處理 ms（自動調整實測）；0 = 用 DefaultMsPerFrame

    public string CcdName => $"CCD{Camera:00}";
    public bool Bound => !string.IsNullOrEmpty(Mac);
}

public sealed class MachineSetupModel
{
    public MachineParams Machine { get; set; } = new();
    public int UpperCount { get; set; } = 37;      // 上排 raL8192（192.168.5.nn）
    public int LowerCount { get; set; } = 18;      // 下排 L803K 經 iPORT（192.168.4.nn）
    public double DefaultMsPerFrame { get; set; } = 11.6;   // 8 µm 模擬中位估計（2026-12-04）
    public double AlignMsPerCam { get; set; } = 55;         // 每台 Mark 對位（背景執行緒，不佔主迴圈）
    public List<GrabHost> Grabs { get; set; } = new();
    public List<SparkUnit> Sparks { get; set; } = new();
    public List<CameraSlot> Cameras { get; set; } = new();
    public string RoutesAppliedAt { get; set; } = "";       // ② 最後一次套用時間（空 = 尚未套用）

    public int Total => UpperCount + LowerCount;
    public bool IsUpper(int cam) => cam >= 1 && cam <= UpperCount;
    public CameraSlot? Slot(int cam) => Cameras.FirstOrDefault(c => c.Camera == cam);

    /// <summary>IP 規則（與 tools/cam_align/provision.py default_ip 一致）：上排 192.168.5.nn、下排 192.168.4.nn。</summary>
    public string RuleIp(int cam) => IsUpper(cam) ? $"192.168.5.{cam}" : $"192.168.4.{cam}";

    /// <summary>補齊 Camera 1..Total 槽位（多的不刪：降台數時保留綁定紀錄，但不顯示）。</summary>
    public void EnsureSlots()
    {
        for (int n = 1; n <= Total; n++)
            if (Slot(n) is null) Cameras.Add(new CameraSlot { Camera = n });
        Cameras.Sort((a, b) => a.Camera.CompareTo(b.Camera));
    }

    /// <summary>機台預設：L8B 上 37 / 下 18；Spark 依 appsettings 的 ActiveIpNode + ExtraIpNodes；Grab 依 Agents(role=grab)。</summary>
    public static MachineSetupModel Default(SystemConfigModel cfg)
    {
        var m = new MachineSetupModel();
        var nodes = new List<string>();
        if (!string.IsNullOrEmpty(cfg.ActiveIpNode)) nodes.Add(cfg.ActiveIpNode);
        nodes.AddRange(cfg.ExtraIpNodes.Where(n => !nodes.Contains(n)));
        int i = 0;
        foreach (var n in nodes)
        {
            var host = cfg.Nodes.TryGetValue(n, out var nc) ? nc.Host : "";
            m.Sparks.Add(new SparkUnit { Id = $"spark-{++i:00}", Node = n, RdmaDest = string.IsNullOrEmpty(host) ? "" : $"{host}:18515" });
        }
        var grabs = cfg.Agents.Where(a => a.Role == "grab").ToList();
        for (int g = 0; g < grabs.Count; g++)
            m.Grabs.Add(new GrabHost { Agent = grabs[g].Name, Row = g == 0 ? "up" : "down" });
        m.EnsureSlots();
        return m;
    }

    // ── 檔案 ───────────────────────────────────────────────────────────────
    public static string DefaultPath(string? basePath = null)
        => Path.Combine(basePath ?? AppContext.BaseDirectory, "config", "machine_setup.json");

    public static MachineSetupModel Load(SystemConfigModel cfg, string? path = null)
    {
        path ??= DefaultPath();
        try
        {
            if (File.Exists(path) && JsonNode.Parse(File.ReadAllText(path)) is JsonObject o)
            {
                var m = FromJson(o);
                m.EnsureSlots();
                return m;
            }
        }
        catch { /* 壞檔 → 預設（UI 會顯示「未設定」，人員重做一次即可；舊檔仍在磁碟） */ }
        return Default(cfg);
    }

    public void Save(string? path = null)
    {
        path ??= DefaultPath();
        Directory.CreateDirectory(Path.GetDirectoryName(path)!);
        if (File.Exists(path)) File.Copy(path, path + ".bak", true);
        using var ms = new MemoryStream();
        using (var w = new Utf8JsonWriter(ms, new JsonWriterOptions { Indented = true })) ToJson().WriteTo(w);
        File.WriteAllBytes(path, ms.ToArray());
    }

    public JsonObject ToJson()
    {
        var mp = Machine;
        return new JsonObject
        {
            ["_comment"] = "CF-AOI 裝機設定（Control 裝機設定頁產生；Camera n = CCDnn = Grab cam_id）",
            ["machine"] = new JsonObject
            {
                ["speed_mm_s"] = mp.SpeedMmS, ["um_per_px"] = mp.UmPerPx, ["rows_per_frame"] = mp.RowsPerFrame,
                ["width_px"] = mp.WidthPx, ["glass_length_mm"] = mp.GlassLengthMm, ["takt_s"] = mp.TaktS,
            },
            ["upper_count"] = UpperCount, ["lower_count"] = LowerCount,
            ["default_ms_per_frame"] = DefaultMsPerFrame, ["align_ms_per_cam"] = AlignMsPerCam,
            ["routes_applied_at"] = RoutesAppliedAt,
            ["grabs"] = new JsonArray(Grabs.Select(g => (JsonNode)new JsonObject { ["agent"] = g.Agent, ["row"] = g.Row }).ToArray()),
            ["sparks"] = new JsonArray(Sparks.Select(s => (JsonNode)new JsonObject
                { ["id"] = s.Id, ["node"] = s.Node, ["rdma_dest"] = s.RdmaDest }).ToArray()),
            ["cameras"] = new JsonArray(Cameras.Where(c => c.Camera <= Total).Select(c => (JsonNode)new JsonObject
            {
                ["camera"] = c.Camera, ["mac"] = c.Mac, ["serial"] = c.Serial, ["model"] = c.Model, ["ip"] = c.Ip,
                ["grab"] = c.Grab, ["spark"] = c.Spark, ["ms_per_frame"] = c.MsPerFrame,
            }).ToArray()),
        };
    }

    public static MachineSetupModel FromJson(JsonObject o)
    {
        static double D(JsonNode? n, double d) { try { return n is null ? d : n.GetValue<double>(); } catch { return d; } }
        static int I(JsonNode? n, int d) { try { return n is null ? d : n.GetValue<int>(); } catch { return (int)D(n, d); } }
        static string S(JsonNode? n) { try { return n?.GetValue<string>() ?? ""; } catch { return ""; } }
        var m = new MachineSetupModel();
        if (o["machine"] is JsonObject mp)
        {
            m.Machine.SpeedMmS = D(mp["speed_mm_s"], m.Machine.SpeedMmS);
            m.Machine.UmPerPx = D(mp["um_per_px"], m.Machine.UmPerPx);
            m.Machine.RowsPerFrame = I(mp["rows_per_frame"], m.Machine.RowsPerFrame);
            m.Machine.WidthPx = I(mp["width_px"], m.Machine.WidthPx);
            m.Machine.GlassLengthMm = D(mp["glass_length_mm"], m.Machine.GlassLengthMm);
            m.Machine.TaktS = D(mp["takt_s"], m.Machine.TaktS);
        }
        m.UpperCount = I(o["upper_count"], m.UpperCount);
        m.LowerCount = I(o["lower_count"], m.LowerCount);
        m.DefaultMsPerFrame = D(o["default_ms_per_frame"], m.DefaultMsPerFrame);
        m.AlignMsPerCam = D(o["align_ms_per_cam"], m.AlignMsPerCam);
        m.RoutesAppliedAt = S(o["routes_applied_at"]);
        foreach (var g in (o["grabs"] as JsonArray ?? new JsonArray()).OfType<JsonObject>())
            m.Grabs.Add(new GrabHost { Agent = S(g["agent"]), Row = S(g["row"]) is "down" ? "down" : "up" });
        foreach (var s in (o["sparks"] as JsonArray ?? new JsonArray()).OfType<JsonObject>())
            m.Sparks.Add(new SparkUnit { Id = S(s["id"]), Node = S(s["node"]), RdmaDest = S(s["rdma_dest"]) });
        foreach (var c in (o["cameras"] as JsonArray ?? new JsonArray()).OfType<JsonObject>())
        {
            int n = I(c["camera"], 0);
            if (n <= 0 || m.Cameras.Any(x => x.Camera == n)) continue;
            m.Cameras.Add(new CameraSlot
            {
                Camera = n, Mac = S(c["mac"]).ToLowerInvariant(), Serial = S(c["serial"]), Model = S(c["model"]),
                Ip = S(c["ip"]), Grab = S(c["grab"]), Spark = S(c["spark"]), MsPerFrame = D(c["ms_per_frame"], 0),
            });
        }
        return m;
    }
}
