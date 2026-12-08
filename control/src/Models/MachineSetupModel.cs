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
    public string Agent { get; set; } = "";       // 這台的節點代理名（appsettings Agents；離線診斷 / 重啟 / 降級用）
    // 降級「改由一台 Spark 算」：另一台 Grab 送進來要用的第二個接收埠（一個 RDMA 接收端只能接一台 Grab）
    public string AltRdmaDest { get; set; } = ""; // "192.168.3.1:18516"；空 = 這台不能當備援
    public string AltUnit { get; set; } = "";     // 第二個接收服務（例 cfaoi-ip-production-b）；空 = 不用另起
    public string DegradeKey => "spark:" + Node;  // 降級頁「檢查：這台離線時」按鈕參數
}

/// <summary>Grab 主機（節點代理名 = appsettings Agents 的 Name）與它負責的排。</summary>
public sealed class GrabHost
{
    public string Agent { get; set; } = "";       // "UpGrab"
    public string Row { get; set; } = "up";       // up | down
    public string Node { get; set; } = "";        // appsettings Nodes 鍵（GrabA / GrabB）= Control 連 8100 用
    // 降級「改用一台 Grab」：在這台主機上另開、接替另一排的取像程式（另一個 8100 埠 = Nodes 鍵）
    public string AltNode { get; set; } = "";     // 例 GrabB_alt（192.168.10.21:8101）；空 = 這台不能接替
    public string AltUnit { get; set; } = "";     // 例 cfaoi-grab-alt（--camera ebus --ctrl-port 8101）
}

/// <summary>Grab cam_map 的一筆：Mac 與 UserId 擇一（另一個空字串）。</summary>
public sealed record CamMapEntry(string Mac, string UserId, int CamId, string CcdId);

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
    public string UserId { get; set; } = "";      // 相機裡寫的名字（M4_6 或 CCDnn；空 = 舊檔沒記，視同 CCDnn）

    public string CcdName => $"CCD{Camera:00}";
    /// <summary>新裝 / 換相機時寫進相機的名字：上排 M 名稱（M4_6）、下排 CCDnn（2026-12-08 定案）。</summary>
    public string WriteName => CameraLayoutModel.NameFor(Camera);
    /// <summary>送給 Grab 的白名單條目：名字是 M 名稱 → 名稱對照（user_id）；否則 MAC 綁定。
    /// Grab 規定一筆只能 mac / user_id 二選一，同一個 cam_id 只能出現一次。</summary>
    public CamMapEntry MapEntry => CameraLayoutModel.Resolve(UserId).Kind == "module"
        ? new CamMapEntry("", UserId, Camera, CcdName)
        : new CamMapEntry(Mac, "", Camera, CcdName);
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

    /// <summary>節點名 → 人話標籤（GrabA → 上排 Grab；IpSpark → 上排 IP（spark-01））、節點名 → 代理名。</summary>
    /// agentLabels：代理名 → 現場顯示名（appsettings Agents[].Label，例 Spark → 下ip）。有值就優先用，
    /// 不再依 Sparks 清單順序猜上下排（2026-12-08：下ip 的 P10 卡被標成「上排 IP（Spark）」）。
    public void FillNodeMaps(IDictionary<string, string> labels, IDictionary<string, string> agents,
                             IDictionary<string, int[]>? grabCams = null,
                             IReadOnlyDictionary<string, string>? agentLabels = null)
    {
        string? Site(string agent) =>
            agentLabels is not null && agent.Length > 0 && agentLabels.TryGetValue(agent, out var l) && l.Length > 0 ? l : null;
        if (grabCams is not null)
            foreach (var g in Grabs.Where(g => g.Node.Length > 0))
                grabCams[g.Node] = Cameras.Where(c => c.Bound && c.Camera <= Total &&
                                                      (c.Grab == g.Agent || (c.Grab.Length == 0 && (IsUpper(c.Camera) ? "up" : "down") == g.Row)))
                                          .Select(c => c.Camera).ToArray();
        foreach (var g in Grabs.Where(g => g.Node.Length > 0))
        {
            labels[g.Node] = Site(g.Agent) ?? (g.Row == "down" ? "下排 Grab" : "上排 Grab");
            if (g.Agent.Length > 0) agents[g.Node] = g.Agent;
        }
        for (int i = 0; i < Sparks.Count; i++)
        {
            var sp = Sparks[i];
            if (sp.Node.Length == 0) continue;
            labels[sp.Node] = Site(sp.Agent) ?? $"{(i == 0 ? "上排" : i == 1 ? "下排" : $"第 {i + 1} 台")} IP（{sp.Id}）";
            if (sp.Agent.Length > 0) agents[sp.Node] = sp.Agent;
        }
    }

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
        var grabNodes = new List<string> { "GrabA" };
        grabNodes.AddRange(cfg.ExtraGrabNodes);
        for (int g = 0; g < grabs.Count; g++)
            m.Grabs.Add(new GrabHost { Agent = grabs[g].Name, Row = g == 0 ? "up" : "down", Node = g < grabNodes.Count ? grabNodes[g] : "" });
        var ipAgents = cfg.Agents.Where(a => a.Role == "ip").ToList();
        for (int k = 0; k < m.Sparks.Count && k < ipAgents.Count; k++) m.Sparks[k].Agent = ipAgents[k].Name;
        // 有代理名（例 spark-02 / spark-03）就用它當顯示名，畫面與異常卡才對得上實機；
        // 全部都有、且彼此不重複才換（否則保留流水號，避免兩台同名）
        var names = m.Sparks.Select(x => x.Agent).ToList();
        if (names.All(n => !string.IsNullOrWhiteSpace(n)) && names.Distinct().Count() == names.Count)
            foreach (var sp in m.Sparks) sp.Id = sp.Agent;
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
            // 壞檔 → 用 .bak 並還原（AtomicFile，盤點 F2/F5）
            if (Services.AtomicFile.ExistsOrBackup(path))
            {
                var o = Services.AtomicFile.ReadWithFallback(path, ParseObj).Value;
                var m = FromJson(o);
                m.EnsureSlots();
                return m;
            }
        }
        catch { /* 正式檔與備份都壞 → 預設（UI 會顯示「未設定」，人員重做一次即可；壞檔仍在磁碟） */ }
        return Default(cfg);
    }

    private static JsonObject ParseObj(byte[] b)
        => JsonNode.Parse(System.Text.Encoding.UTF8.GetString(b).TrimStart('﻿')) as JsonObject
           ?? throw new InvalidDataException("最外層不是 JSON 物件");

    public void Save(string? path = null)
    {
        path ??= DefaultPath();
        using var ms = new MemoryStream();
        using (var w = new Utf8JsonWriter(ms, new JsonWriterOptions { Indented = true })) ToJson().WriteTo(w);
        // tmp → 落盤 → rename；舊的好檔留 .bak（原本先 Copy .bak 再直接覆寫正式檔，寫一半斷電 = 壞檔）
        Services.AtomicFile.WriteAllBytes(path, ms.ToArray(), b => { try { ParseObj(b); return true; } catch { return false; } });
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
            ["grabs"] = new JsonArray(Grabs.Select(g => (JsonNode)new JsonObject
                { ["agent"] = g.Agent, ["row"] = g.Row, ["node"] = g.Node, ["alt_node"] = g.AltNode, ["alt_unit"] = g.AltUnit }).ToArray()),
            ["sparks"] = new JsonArray(Sparks.Select(s => (JsonNode)new JsonObject
                { ["id"] = s.Id, ["node"] = s.Node, ["rdma_dest"] = s.RdmaDest, ["agent"] = s.Agent,
                  ["alt_rdma_dest"] = s.AltRdmaDest, ["alt_unit"] = s.AltUnit }).ToArray()),
            ["cameras"] = new JsonArray(Cameras.Where(c => c.Camera <= Total).Select(c => (JsonNode)new JsonObject
            {
                ["camera"] = c.Camera, ["mac"] = c.Mac, ["serial"] = c.Serial, ["model"] = c.Model, ["ip"] = c.Ip,
                ["grab"] = c.Grab, ["spark"] = c.Spark, ["ms_per_frame"] = c.MsPerFrame, ["user_id"] = c.UserId,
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
            m.Grabs.Add(new GrabHost { Agent = S(g["agent"]), Row = S(g["row"]) is "down" ? "down" : "up",
                                       Node = S(g["node"]), AltNode = S(g["alt_node"]), AltUnit = S(g["alt_unit"]) });
        foreach (var s in (o["sparks"] as JsonArray ?? new JsonArray()).OfType<JsonObject>())
            m.Sparks.Add(new SparkUnit { Id = S(s["id"]), Node = S(s["node"]), RdmaDest = S(s["rdma_dest"]), Agent = S(s["agent"]),
                                         AltRdmaDest = S(s["alt_rdma_dest"]), AltUnit = S(s["alt_unit"]) });
        foreach (var c in (o["cameras"] as JsonArray ?? new JsonArray()).OfType<JsonObject>())
        {
            int n = I(c["camera"], 0);
            if (n <= 0 || m.Cameras.Any(x => x.Camera == n)) continue;
            m.Cameras.Add(new CameraSlot
            {
                Camera = n, Mac = S(c["mac"]).ToLowerInvariant(), Serial = S(c["serial"]), Model = S(c["model"]),
                Ip = S(c["ip"]), Grab = S(c["grab"]), Spark = S(c["spark"]), MsPerFrame = D(c["ms_per_frame"], 0),
                UserId = S(c["user_id"]),
            });
        }
        return m;
    }
}
