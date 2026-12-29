using System.Collections.Generic;
using System.Linq;

namespace CfAoiControl.Models;

// ============================================================================
// 對齊 appsettings.json（control/CLAUDE.md §7）。透過 Microsoft.Extensions.Configuration 綁定。
// 不變式：appsettings.json 無 hardcode 位址。
// ============================================================================

public sealed class NodeConfig
{
    public string Host { get; set; } = "127.0.0.1";
    public int Port { get; set; }
    public string Mode { get; set; } = "";
}

public sealed class UpstreamServerConfig
{
    // ⚠️ 已知限制（docs/code_review_20260802.md K16）：預設值 8000 與「上位機固定 8787」的不變式不符——
    // appsettings.json 現有明確設 8787 故無感，但缺檔/缺此節點的新部署會靜默聽在 8000。
    public int ListenPort { get; set; } = 8000;
    public bool Optional { get; set; } = true;
}

// Grab 取像設定（appsettings.json "Grab" 區；缺省 = 預設值，向下相容）
public sealed class GrabConfig
{
    // 每片每台張數（CF_GRAB_START → Grab GRAB_START params.frames_per_panel）。
    // 0 = 連續取像（legacy）；生產應設 N = ⌈(前緣裕度+玻璃長+尾緣裕度)/每張行程⌉（觸發設計 plan）。
    public int FramesPerPanel { get; set; } = 0;

    // 略過的 CCD 編號（= camId；相機 / 光源異常時由人員或自動調參判定 BYPASS 後設定）。
    // 2026-12-04 Addis 決定：略過的 CCD「不檢並回報上位」→ LOAD_RECIPE 帶 bypass_cams 給 IP（照收不檢），
    // CF_GET_RESULT 第 3 參數回報未檢清單（例 "CCD05,CCD12"）。空 = 全部照常檢測。
    public List<int> BypassCcds { get; set; } = new();

    // 兩台 Control 各操作一組（2026-12-29）："" = 上下都用、"up" = 只用上 Grab・ip、"down" = 只用下 Grab・ip。
    // 沒用到的那組完全不連線（Grab 8100 / ip 8200 一次只接一個 Control），由另一台 Control 操作。
    public string Side { get; set; } = "";
    // 只用一組時，屬於另一組的相機（這台 Control 沒檢 → CF_GET_RESULT 未檢清單要列）。不混進 BypassCcds：切回「上下都用」時原本的選擇還在。
    public List<int> OtherCcds { get; set; } = new();
    /// <summary>這台 Control 不檢的相機 = 停用 ∪ 另一組的。</summary>
    [System.Text.Json.Serialization.JsonIgnore]
    public IEnumerable<int> NotMine => Side.Length > 0 ? BypassCcds.Concat(OtherCcds).Distinct() : BypassCcds;
}

// 節點代理（商業化階段 2；tools/node_agent/cfaoi_agent.py，port 8300）：Control 遠端查狀態/重啟/看 log/
// 收診斷包/重開機。每台 Linux 節點一筆；下方陣列加入時再加兩筆即可。
public sealed class AgentConfig
{
    public string Name { get; set; } = "";       // 顯示名稱（例 Grab、Spark）
    public string Role { get; set; } = "";       // grab | ip（決定可用的按鈕）
    public string Host { get; set; } = "127.0.0.1";
    public int Port { get; set; } = 8300;
    public string Label { get; set; } = "";      // 機台狀況燈列顯示名稱（空 = Name；例 Name=Grab、Label=DownGrab）
    // 開 Control 自動把這台的主程式帶起來（2026-12-09 Addis：開 Control 就要自動連好，不要全部紅燈再一台台去開）
    public bool AutoStart { get; set; } = true;
    public string MainUnit { get; set; } = "";   // 主程式服務名（空 = grab：cfaoi-grab；ip：cfaoi-ip-production）；spark-03 現場用 cfaoi-ip-manual
}

/// <summary>機台健康總覽（頂端燈列 + 機台狀況頁；HealthService，2026-12-08）。</summary>
public sealed class HealthConfig
{
    public bool Enabled { get; set; } = true;
    public int PollSeconds { get; set; } = 15;
    /// <summary>負責經 console 讀交換機的代理（Agents 的 Name；該台代理要設 SWITCH_CONSOLE）。空 / 找不到 = 不顯示交換機燈。</summary>
    public string SwitchAgent { get; set; } = "UpGrab";
    public string SwitchLabel { get; set; } = "交換機";
    public double SwitchStaleWarnSeconds { get; set; } = 180;
    public double SwitchStaleBadSeconds { get; set; } = 600;
    public double ControlDiskWarnPct { get; set; } = 85;
    public double ControlDiskBadPct { get; set; } = 95;
    /// <summary>覆寫代理端分級門檻（鍵同 cfaoi_health.DEFAULTS，例 cpu_temp_warn、gpu_temp_crit、disk_warn）。</summary>
    public Dictionary<string, double> Thresholds { get; set; } = new();
}

public sealed class PathsConfig
{
    public string RecipeDir { get; set; } = "~/cf-aoi/recipes";
    public string OutputDir { get; set; } = "~/cf-aoi/output";
    public string ImageDir { get; set; } = "~/cf-aoi/test_images";
    // 「從 IP 載入」遠端檔案瀏覽器的起始目錄（IP 機磁碟路徑；空=從 IP 工作目錄 "." 開始，可在對話框輸入導航）
    public string RemoteImageDir { get; set; } = "";
}

public sealed class SystemConfigModel
{
    public UpstreamServerConfig UpstreamServer { get; set; } = new();
    public Dictionary<string, NodeConfig> Nodes { get; set; } = new();
    public string ActiveIpNode { get; set; } = "IpOffline";
    // 配方可編輯的 IP/CCD 清單（單一入口的 IP 選擇器來源）。
    // ⚠️ 預設留空：.NET config 綁定對 List<T> 是「附加」非「取代」，這裡若預填 "IP0"，
    // appsettings 的 RecipeIps 會疊上去 → 重複（IP0,IP0）。空清單時 RecipeStore fallback 成 ["IP0"]。
    // 多台 IP 機（預留 GPU 給外圍 AI 區運算）→ appsettings RecipeIps 加 "IP1","IP2"… 即可擴充。
    public List<string> RecipeIps { get; set; } = new();
    public PathsConfig Paths { get; set; } = new();
    public ShareSettingModel ShareSetting { get; set; } = new();   // 全域系統旗標（appsettings.json）
    public GrabConfig Grab { get; set; } = new();                  // 取像設定（frames_per_panel 等）
    // ⚠️ 同 RecipeIps：List 綁定是「附加」→ 不可預填預設值
    public List<AgentConfig> Agents { get; set; } = new();          // 節點代理（系統狀態頁）
    public HealthConfig Health { get; set; } = new();               // 機台健康總覽（頂端燈列）
    public AutotuneConfig Autotune { get; set; } = new();           // 自動調整頁（AutotuneModels.cs）
    public Services.AssistantConfig Assistant { get; set; } = new();  // 維運小助手（端點順序、知識庫版本、備份上限、停用）

    // 額外的 IP 節點（Nodes 的鍵名）：55 台 CCD 平分到兩台 Spark（27/28，2026-12-04）時列第二台。
    // CF_LOAD_RECIPE 同時送 ActiveIp + 這些；CF_GET_RESULT 合併各台結果夾；CF_READY 要全部連上。
    // ⚠️ List 綁定是「附加」→ 不預填。空 = 只有 ActiveIp（行為同舊版）。
    public List<string> ExtraIpNodes { get; set; } = new();

    // 額外的 Grab 節點（Nodes 的鍵名，例 "GrabB" = 下排 Grab，2026-12-05）。主 Grab 固定是 Nodes["GrabA"]。
    // CF_LOAD_RECIPE / GRAB_START / STOP 同時送全部 Grab；CF_READY 要全部連上。⚠️ List 綁定是「附加」→ 不預填。
    public List<string> ExtraGrabNodes { get; set; } = new();

    public NodeConfig? ActiveIp =>
        Nodes.TryGetValue(ActiveIpNode, out var n) ? n : null;
}
