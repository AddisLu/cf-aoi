using System.Text.Json.Nodes;

namespace CfAoiControl.Models;

/// <summary>
/// 對齊 legacy ClibCf/ShareSetting.cs（全域系統旗標）。新架構存於 appsettings.json 的 "ShareSetting" 區塊
/// （取代 legacy 的網路 ShareSetting.xml，跨平台一致）。屬性名 = appsettings 鍵（供 ConfigLoader.Bind）。
///
/// 新架構處置（見 docs 規格）：
///   可編輯：SaveSourceImage、DebugAlgorithm（全域預設，Step1 當次可覆寫）、AiRootPath。
///   停用（UI 上 disabled+tooltip）：TuningRecipe、SaveFullImage、BypassAlignment（MIL/對位/多-frame 舊概念）。
/// 本批不自動推給 IP。
/// </summary>
public sealed class ShareSettingModel
{
    // ---- 可編輯 ----
    public bool SaveSourceImage { get; set; } = false;   // 存原圖（Step4 capture / online 存原始 frame）
    /// <summary>存幾趟就自動停（一趟 = 一次 CF_GRAB_START；來回掃約 54 秒一趟）。0 = 不限，但硬碟剩 15% 一定停（由 IP 執行）。</summary>
    public int SaveSourcePasses { get; set; } = 3;
    /// <summary>每按一次「套用」換一個 → IP 重新計數；上位每片重送 LOAD_RECIPE 時不變，才不會一直歸零。</summary>
    public string SaveSourceToken { get; set; } = "";
    public void NewSaveToken() => SaveSourceToken = System.DateTime.Now.ToString("yyyyMMddHHmmssfff");
    public bool DebugAlgorithm { get; set; } = false;    // 算法除錯：全域「預設存全部缺陷小圖」，Step1 當次可覆寫
    public string AiRootPath { get; set; } = "";         // AI/配方根目錄；留空＝用 Paths.RecipeDir（非 legacy 的 O:\Recipe）

    // ---- 目前停用（保留欄位，UI 上灰掉）----
    public bool TuningRecipe { get; set; } = false;      // 空跑不檢測（新流程未啟用）
    public bool SaveFullImage { get; set; } = false;     // 存合圖（多-frame/MIL，未啟用）
    public bool BypassAlignment { get; set; } = false;   // 略過對位（新版無 MIL 對位）

    // LOAD_RECIPE 的 share_flags（IP control_server 解析 tuning_recipe / save_source_image）。
    // 2026-12-04 前沒有任何呼叫端帶這個欄位（code_review C2）→ 「存原圖」勾了 IP 也收不到。
    public JsonObject BuildShareFlagsJson() => new()
    {
        ["tuning_recipe"] = TuningRecipe,
        ["save_source_image"] = SaveSourceImage,
        ["save_source_passes"] = SaveSourcePasses,
        ["save_source_token"] = SaveSourceToken,
    };
}
