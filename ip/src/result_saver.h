#ifndef CFAOI_RESULT_SAVER_H
#define CFAOI_RESULT_SAVER_H

/**
 * ============================================================================
 * ResultSaver — 輸出檢測結果（JSON + legacy XML 雙寫）
 * ============================================================================
 *
 * 每張影像（可能含多個 ROI/zone）輸出：
 *   <out>/<yyyyMMdd>/<panelId>_<recipeName>/         ← 日期夾 / 一塊 panel 一夾
 *      Defect_<IpName>_Slice<ff>_Roi<rr>_Run<nn>_X<xxxx>_Y<yyyyyy>_Dr<reason>.png   缺陷小圖（全域座標）
 *      <panelId>_<recipeName>_ResultInfo.json        新版 JSON（欄位沿用 legacy 名稱）
 *      <panelId>_<recipeName>_ResultInfo.xml         legacy JudgeResult schema（上位機鏈相容）
 *      <panelId>_<recipeName>_result.png             overlay（亮缺陷紅框、暗缺陷藍框；PNG 低壓縮）
 *
 * 缺陷座標在 ZoneResult 內為 ROI-local（GC_X/GC_Y）；
 * GlobalPosX/Y = ROI offset + local，patch/overlay 用全域座標。
 * ============================================================================
 */

#include <cstdint>
#include <memory>
#include <string>
#include <vector>

#include "gpu/gpu_pipeline.h"            // DetectionResult
#include "config/zone_config_adapter.h"  // ZoneConfig
#include "edge_check.h"                  // EdgeCheckResult（玻璃前緣/尾緣健檢）

class AsyncImageWriter;   // async_image_writer.h

// 單一 zone 的檢測結果（缺陷座標為 ROI-local）。
struct ZoneResult {
    int zone_index = 0;
    int roi_offset_x = 0;   // ROI 原點（全幅時為 0）
    int roi_offset_y = 0;
    ZoneConfig zone;        // 該 zone 的參數（供 death-margin 計算/log 用）
    DetectionResult result; // result.defects 座標相對於該 ROI 子影像
    int pad_l = 0, pad_r = 0, pad_t = 0, pad_b = 0;   // 補邊（edge_fill）：該邊有補 = 1（死區只剩 guard）
    int pad_guard = 0;
};

// 一張影像（panel）的完整檢測結果（聚合所有 zone）。
// 收圖遺失記錄（CRC/magic/尺寸驗證失敗的幀會被丟棄，不得拿壞資料去判缺陷）。
// ⚠️ 丟棄本身是對的，但「丟了」必須讓下游知道：線掃一片面板切成多張 slice，
//    少一張 = 那一段根本沒檢查過。若不標記，上位機會拿到一個看似正常的 PASS（靜默漏檢）。
struct FrameLossInfo {
    int  lost_frames = 0;              // 本片累計遺失幀數
    std::vector<int> lost_slices;      // 遺失的 sliceIndex（header 可讀時才知道）
    bool unattributed = false;         // 有遺失但無法歸屬到 slice（header 也壞）→ 保守視為本片不完整
    bool incomplete() const { return lost_frames > 0; }
};

// 連續爆點停算（rdma-process）：同一台本片連續 N 張缺陷數 ≥ 門檻 → 本片剩餘幀不送 GPU 檢測。
// skipped=false → JSON 不輸出、行為與舊版完全相同。
// ⚠️ 停算幀未檢測、沒有真實缺陷數 → DefectCnt 寫**爆點門檻值**（≥0，上位機看到一定判 NG），
//    pass=false，JSON 另加 flood_skip 標明「未檢測、以門檻值代表」。**不可**寫 0：
//    上位機（CF_GET_RESULT）只看 DefectCnt，寫 0 會被當成乾淨 PASS = 靜默漏檢。
//    （初版寫 -1，2026-10-05 依 Addis 決定改門檻值：缺陷數欄位一律 ≥0。）
struct FloodSkipInfo {
    bool skipped     = false;
    int  threshold   = 0;   // 爆點門檻：單張缺陷數 ≥ 此值算一次爆點
    int  consecutive = 0;   // 觸發停算時已連續爆點的張數
};

struct InspectionResult {
    std::string panel_id;
    std::string recipe_name = "DEFAULT";
    int image_width = 0;
    int image_height = 0;
    int frame_height = 0;   // 單一 CCD frame 高度（多 frame 拼接時用於 Slice 計算；0 → 用 image_height）
    bool ai_used = false;   // 本次是否實際做 AI 分類（停用時缺陷標待人工複核）
    double opt_res_x = 0.0;  // 機器光學解析度（μm/pixel）；0.0 = 未設定，GlobalPos_um 輸出 0.0
    double opt_res_y = 0.0;
    int ccd_index = 0;        // CCD 位置索引（預留多 CCD 拼接，值固定 0）
    double total_time_ms = 0.0;
    std::vector<ZoneResult> zones;
    std::vector<IoiRect> ioi_list;   // #23 興趣區（DetectIoiList）；存圖時裁切+寫 IoiInfoList
    EdgeCheckResult edge;            // 玻璃前緣/尾緣健檢（checked=false → JSON 不輸出）
    double edge_drift_warn_pct = 0.2;  // transport_ok 判定閾值（來自 EdgeCheckConfig，進 JSON 供 Control 判讀）
    FrameLossInfo frame_loss;        // 收圖遺失（lost_frames==0 → JSON 不輸出，舊收端無感知）
    FloodSkipInfo flood_skip;        // 連續爆點停算（skipped=false → JSON 不輸出）
    long pre_filter_total = 0;       // 各 zone GPU 候選數加總（Blob / Rule 過濾前）；只供觀測提醒，不影響判定

    int total_defects() const {
        int n = 0;
        for (const auto& z : zones) n += z.result.num_defects;
        return n;
    }
    // 寫進 ResultInfo 的 DefectCnt：停算幀 = 爆點門檻值（未檢測，代表值），其餘 = 實際缺陷數
    int reported_defect_cnt() const { return flood_skip.skipped ? flood_skip.threshold : total_defects(); }
    bool pass() const { return !flood_skip.skipped && total_defects() == 0; }
};

// 存圖選項（調參階段可關圖/限張數加速；overlay 用 PNG、patch 多緒平行寫）。
struct SaveOptions {
    bool save_patches  = true;   // false → 只存 ResultInfo，不存任何缺陷小圖
    bool save_overlay  = true;   // false → 不存 overlay 全圖
    // 生產（inline）必開：overlay 是 8160×5000×3ch PNG，實測 **406–410ms/幀**，
    // 是 GPU 檢測(7.3ms)的 56 倍；37 台 @12kHz 需 88.8 幀/s，逐幀存 overlay 只能到 2.4 幀/s。
    // 0 缺陷的 overlay 只是原圖加空白疊圖、無資訊量（要原圖請用 SaveSourceImage）。
    // true → 僅當該影像有缺陷時才寫 overlay。調參路徑（offline-file/offline-tcp）維持 false。
    bool overlay_on_defect_only = false;
    int  max_patches   = -1;     // >=0 → 只存前 N 張缺陷小圖；對應 recipe_saving.max_save_defect_count
    int  threads       = 0;      // 缺陷小圖平行寫入緒數；0 → 自動（hardware_concurrency）
    int  save_width    = 100;    // 缺陷小圖寬（px）；對應 recipe_saving.save_defect_width
    int  save_height   = 100;    // 缺陷小圖高（px）；對應 recipe_saving.save_defect_height
    // rdma-process 背景存圖（AsyncImageWriter）：非空 → 缺陷小圖 / IOI 圖改排入背景寫（同 PNG 參數、
    // 檔案內容相同、寫檔順序不保證）；ResultInfo json/xml 仍同步寫。nullptr = 原同步路徑（offline 調參）。
    AsyncImageWriter* async = nullptr;
    // async 時：img 所在的幀 buffer（adopt_frame 取得）→ IOI 直接用 ROI view 零拷貝；空 → IOI 先 clone。
    std::shared_ptr<std::vector<uint8_t>> frame_keep;
};

namespace ResultSaver {

// overlay 一個框（全域座標，已夾在影像內）。亮缺陷紅框、暗缺陷藍框。
struct OverlayBox { int x0, y0, x1, y1; bool bright; };

// 從檢測結果取出 overlay 框（只複製座標，10000 顆也只有 ~200KB）。
std::vector<OverlayBox> overlay_boxes(const InspectionResult& r, int w, int h);

// 畫框 + 寫 PNG（低壓縮）。gray 為 w*h Mono8。同步路徑與背景 OverlayWriter 共用。
// 8192×5000 在 Spark GB10 實測 ~1.05s/張（瓶頸是 PNG 壓縮，不是記憶體搬移）。
bool write_overlay(const uint8_t* gray, int w, int h,
                   const std::vector<OverlayBox>& boxes, const std::string& path);

// overlay 檔的完整路徑：<panel_dir>/<panelId>_<recipe>_result.png（panel_dir 由 save() 的 out_panel_dir 取得）
std::string overlay_file(const std::string& panel_dir, const InspectionResult& r);

// 寫出 <out>/<yyyyMMdd>/<panelId>_<recipeName>/ 下的 ResultInfo(json/xml) + Defect 小圖 + overlay。
// img 為原始 grayscale 全影像 (w*h, Mono8)；ip_name 進缺陷檔名。回傳寫出的缺陷小圖數量。
// out_panel_dir 回傳實際輸出的 panel 資料夾（供 log / 測試），可為 nullptr。
int save(const InspectionResult& result,
         const uint8_t* img, int w, int h,
         const std::string& out_dir,
         const std::string& ip_name,
         const SaveOptions& opt = {},
         std::string* out_panel_dir = nullptr);

// 新版 JSON 字串（欄位沿用 legacy 名稱）。供 GET_STATUS / 回報給 Control 用。
std::string to_json(const InspectionResult& result);

}  // namespace ResultSaver

#endif // CFAOI_RESULT_SAVER_H
