#ifndef CFAOI_ZONE_CONFIG_ADAPTER_H
#define CFAOI_ZONE_CONFIG_ADAPTER_H

/**
 * ============================================================================
 * ZoneConfig — 演算法參數橋接層
 * ============================================================================
 *
 * 兩種來源 → GPU pipeline 直接吃的參數：
 *   1. default_zone.ini（gpu_algo INI）→ from_ini()  → 單一全幅 zone
 *   2. legacy RecipeInfo.xml 的 Recipe/DetectRoiList → from_recipe_xml() → 多 zone
 *
 * legacy DetectRoi → ZoneConfig 對應（已逐檔驗證原始碼）：
 *   BrightThreshold → BTH        DarkThreshold → DTH      （同名欄位，**依演算法域解讀**，見下）
 *   PitchX → pitch_x             PitchY → pitch_y
 *   SearchX → search_range_x     SearchY → search_range_y
 *   fast_search_range = clamp(SearchY, 0, 2)               （mode0 DIV kernel 實吃的垂直局部搜尋）
 *   PitchTime → pitch_times      ChooseAmount → choose_amount   （SUB/DIV-voting 投票路數與門檻）
 *   MeanLowThreshold → mean_low_threshold                  （DIV-voting 暗區棄權 dark_eps）
 *   M_ImagePreproc → preproc_remap   SmoothTimes2 → smooth_times2   （SUB/融合前處理）
 *   Blob{Min,Max}Size/BlobAllMergeDistance → blob_*        （Step E CPU 後處理，所有模式）
 *   StartX/StartY/EndX/EndY → ROI 範圍（-1 = 全幅）
 *
 * ★ 三域守門（2026-06-23 SUB 管線移植後；**取代舊「只接受 DIV」的敘述**，詳見 ip/CLAUDE.md §5）：
 *    權威欄位是 <M_AlgorithmWayCompare>（legacy enum），**不是** stale 的 <AlgorithmCompare> 字串——
 *    舊守門只比字串，曾被「掛 DIV 字串、實為 SUB」的 recipe 騙過 → 靜默假 PASS（血淚教訓，勿回退）。
 *      含 Sub                    → algo_mode=1 SUB（BTH/DTH = 灰階差，如 +17/−16）
 *      含 Div + 投票標記(star/way) → algo_mode=2 DIV-voting 融合（BTH/DTH = 比值域 BTH>1>DTH>0）
 *      含 Div / AlgorithmCompare="DIV" → algo_mode=0 DIV（比例式；DarkThreshold<0 = 域值誤標 → 拒載）
 *      皆判不出                   → 拋 RecipeError 拒載（不靜默預設）
 *    BTH/DTH **不做任何跨域近似轉換**（SUB 灰階差轉比例需依賴背景灰階，無固定公式）。
 *    ⚠️ 已知限制（docs/code_review_20260802.md I5）：legacy enum 值全為 Awc_*_Way_*_Div（皆含 "Way"）
 *       → 任何帶 awc 的 legacy DIV recipe 都路由到 mode2，純 mode0 幾乎不可達；語意待裁示。
 *
 * ZoneConfig 是純 CPU 結構（不依賴 CUDA），由 GpuPipeline 映射成 KernelParams。
 * ============================================================================
 */

#include <string>
#include <vector>
#include <stdexcept>
#include <cmath>

struct ZoneConfig {
    // === 影像 ===
    int width  = 8192;
    int height = 5000;

    // === ROI 範圍（-1 = 全幅；來自 legacy StartX/StartY/EndX/EndY）===
    int zone_index = 0;
    int roi_start_x = -1;
    int roi_start_y = -1;
    int roi_end_x   = -1;
    int roi_end_y   = -1;

    // === Pattern ===
    int pitch_x = 26;
    int pitch_y = 19;
    int search_range_x = 3;
    int search_range_y = 3;
    int fast_search_range = 1;   // 0=none, 1=±1px, 2=±2px
    int enable_multiscale = 1;   // 0=off, 1=2x, 2=2x+4x
    // 補邊（2026-10-05）：kernel 跳過距邊 2×pitch+search 的像素（死區）。1 = 送 GPU 前在 zone 四周補一圈
    // 「往內平移 3 pitch 複製的 pattern」（平移 2 pitch 會讓左 2 鄰居落回中心自己），死區落在補的那圈，
    // 原本的邊緣改為單邊比對；補邊區的缺陷丟掉、座標扣回。kernel 本體不動。
    int edge_fill = 0;
    // 2026-12-06 舊版邊界比對（B70）：1 = 投票模式（SUB / 融合）在 kernel 內用舊版 9 區塊規則比到 zone 邊；
    //   DIV（mode0）則四邊都補邊（含影像內部的晶片邊）。0 = 原行為（只補碰到影像邊的邊）。配方 <EdgeMode>，CLI --edge-mode 可覆寫。
    int edge_mode = 0;
    int edge_fill_guard = 2;     // 補過的邊最外 N 列/欄不報（實測 T550 換張處前 1–2 列相位跳動）
    // 偵測參數跟著配方（LOAD_RECIPE detect / cam_detect，2026-12-04）：detect_set = true 時本 zone 的
    // edge_fill / edge_fill_guard / cascade_* 優先於 CLI 全域（--edge-fill / --cascade-* / --edge-fill-guard）。
    // 自動調參的門檻是在「兩段式 + 補邊」下調的，線上 IP 沒帶同樣參數 → 每台約 5.8 萬顆爆量（實機重播實測）。
    bool  detect_set     = false;
    float cascade_bright = 0.0f; // 第一段亮粗篩門檻（0 = 關）
    float cascade_dark   = 0.0f; // 第一段暗粗篩門檻（0 = 關）

    // === 演算法模式 ===
    // 0 = DIV（比例式 center/mean₈ vs BTH/DTH，gpu_algo kernel）
    // 3 = RowStat（同列順序統計，2026-12-06；BTH/DTH 為相對對比 0–1）
    // 1 = SUB（灰階差 8-Way-Star 投票，legacy 移植；BTH/DTH 為灰階差，配 pitch_times/choose_amount）
    // 2 = DIV-voting（融合：DIV 比值逐路 + legacy 投票 + 暗區棄權；BTH/DTH 為比值域）
    int algo_mode = 0;
    int mean_low_threshold = 40;  // ← MeanLowThreshold：DIV-voting 暗區棄權門檻(dark_eps)
    int pitch_times   = 1;       // ← legacy PitchTime（SUB：每方向 pitch 倍數；DIV 忽略）
    int choose_amount = 1;       // ← legacy ChooseAmount（SUB：≥幾路超標才算缺陷；DIV 忽略）

    // === SUB 前處理（legacy 偵測前；DIV 忽略）===
    bool preproc_remap = false;  // ← M_ImagePreproc==Ip_Remap：MimRemap(M_FIT_SRC_DATA) 對比拉伸
    int  smooth_times  = 0;      // ← SmoothTimes（5×5 高斯次數；目前僅支援 3×3，5×5 待補）
    int  smooth_times2 = 0;      // ← SmoothTimes2（3×3 高斯 Gau3x3_8 次數）

    // === Blob 過濾（Step E：偵測後 CPU 後處理；0 = 關，向下相容）===
    int  blob_min_size      = 0; // ← BlobMinSize：連通元件 size < 此值 → 丟（壓 size 1-2 雜訊 FP 主力）
    int  blob_max_size      = 0; // ← BlobMaxSize：size > 此值 → 丟（0 = 不限）
    int  blob_merge_distance = 0;// ← BlobAllMergeDistance：亮暗一起合併（舊版 PointMergeAll；中心距² < 距離²，0 = 關）
    // 2026-12-06 舊版對照 B20–B22（舊版 CoreProcessor.cpp 順序：形狀排除 → 亮合併 → 暗合併 → 全部合併 → 大小過濾）
    int   blob_bright_merge_distance = 0; // ← BlobBrightMergeDistance：亮缺陷之間合併（PointMergeBright；0 = 關）
    int   blob_dark_merge_distance   = 0; // ← BlobDarkMergeDistance：暗缺陷之間合併（PointMergeDark；0 = 關）
    float blob_elongation  = 0.0f;  // ← BlobElongation：長 / 寬（由面積與周長推算）> 此值 → 排除（0 = 關，不算形狀）
    float blob_feret_elong = 0.0f;  // ← BlobFeretElong：8 角度最大 / 最小 Feret 寬 > 此值 → 排除（0 = 關）

    // === Threshold ===
    // DIV 域：BTH=BrightThreshold(比例,如1.2)、DTH=DarkThreshold(比例,如0.7)
    // SUB 域：BTH=BrightThreshold(灰階差,如+17)、DTH=DarkThreshold(灰階差,如-16)
    float BTH = 1.20f;           // ← BrightThreshold
    float DTH = 0.70f;           // ← DarkThreshold

    // === Lens Shading Correction ===
    bool  enable_lsc = false;
    float lsc_k1 = 0.15f;
    float lsc_k2 = 0.05f;
    float lsc_k3 = 0.00f;
    float lsc_max_gain = 1.5f;
    // 2026-12-06 逐欄平場校正（線掃相機暗角只沿 X：實測 TGT_G IP03 兩端只剩中間 32%）：1 = 偵測前把每欄亮度拉平。
    //   配方 <ColFlat>1</ColFlat>，CLI --col-flat 可覆寫。舊版沒有（舊版只有 Remap 整體拉伸）。
    // 2026-12-06 同列順序統計（algo_mode 3，M_AlgorithmWayCompare 含 "RowStat"）：
    //   每像素比同列 ±1/±2/±3 個小數週期（GPU 每張自動校準）的 6 點；BTH / DTH = 亮 / 暗的相對對比門檻（0–1，例 0.10）。
    float rowstat_k = 2.0f;      // ← RowStatK：灰階差須 ≥ K ×（鄰點離散度 + 1）
    int   rowstat_floor = 3;     // ← RowStatFloor：灰階差下限（灰階）
    // ← RowStatEdge：1（預設）= 動態 ROI：每張找實際的晶片圖樣邊，圖樣 / dummy 欄 / 空白分區比對（gpu/rowstat_edge.h）；
    //   0 = 一律左右對稱、不找邊（比對用）。
    int   rowstat_edge = 1;
    // ← RowStatSigmaK：> 0 → 灰階差下限 = max(RowStatFloor, K × 每 64×64 區塊量到的雜訊 σ)（暗區 / 非圖樣區自動提高門檻，
    //   RowStatFloor 就能設低）；0（預設）= 只用固定下限。建議搭配：BTH / DTH 0.10、RowStatFloor 3、RowStatSigmaK 5。
    //   統一參數（三個型號實測）：BTH / DTH 0.10、RowStatFloor 3、RowStatSigmaK 5、RowStatK 2 → 這幾個就是預設值。
    float rowstat_sigma_k = 5.0f;
    // ← RowStatPhaseVeto：1（預設）= 取樣相位否決（非整數週期下，剛好對齊像素格的尖銳小亮點不當缺陷）；0 = 關（比對用）。
    //   值 = 第 4–8 格的左右成對平均（5 組）中，有幾組和中心接近（差不到一半）就否決；預設 1、範圍 0–5。
    int   rowstat_veto = 1;
    // 執行期（main.cpp 填，--col-cal / --col-cal-dir）：這台相機的逐欄校正表（整張影像寬；nullptr = 不校正）
    const float* colcal_a = nullptr; const float* colcal_b = nullptr; int colcal_w = 0;
    int   rs_sides = 3;          // 執行期（main.cpp 填）：哪幾側要找晶片邊，bit0 = 左、bit1 = 右；外面被另一個 zone 蓋住（配方分段）的那側不找
    // 週期表（tools/eval/pitch_table.py 跑一片量出來）：<PitchTableX> 逗號分隔的各節點週期（px），節點均勻分布在
    // <PitchTableW>（整張影像寬）上。有表 → 不做每張校準、也不需要人設 PitchX。最多 64 個節點。
    float pitch_table[64] = {0};
    int   pitch_table_n = 0;
    int   pitch_table_w = 0;
    int   origin_x = 0;          // 執行期：這張 zone 子圖第 0 欄在整張影像的 X（main.cpp 填）
    int   act_x0 = -1, act_x1 = -1;  // 執行期：子圖裡真正要輸出的欄範圍（RowStat 左右外擴取樣用；−1 = 整張子圖）
    int col_flat = 0;
    // 平場目標亮度：0 = 拉平後保留這張影像自己的平均（原行為）；> 0 = 每欄都拉到這個固定亮度（例 128）
    //   → 換線 / 換型號後整體變亮變暗，進到 SUB 的亮度都一樣，SUB 灰階差門檻等於「相對差」，同 DIV 不受亮度影響。配方 <ColFlatTarget>。
    int col_flat_target = 0;
    bool  lsc_auto_calibrate = false;

    // === GPU（內部固定）===
    int block_dim_x = 16;
    int block_dim_y = 16;

    // === Metadata ===
    std::string recipe_name = "DEFAULT";
    std::string panel_id;

    // === 對位套回欄位（-1 = 尚未對位，eff_* 自動 fallback 到 roi_*）===
    // SET_ALIGN 命令套回後填入；LOAD_RECIPE 時重設為 -1。
    int aligned_start_x = -1;
    int aligned_start_y = -1;
    int aligned_end_x   = -1;
    int aligned_end_y   = -1;

    // 偵測路徑統一使用 eff_*（對位前後均正確）
    int eff_start_x() const { return aligned_start_x >= 0 ? aligned_start_x : roi_start_x; }
    int eff_start_y() const { return aligned_start_y >= 0 ? aligned_start_y : roi_start_y; }
    int eff_end_x()   const { return aligned_end_x   >= 0 ? aligned_end_x   : roi_end_x;   }
    int eff_end_y()   const { return aligned_end_y   >= 0 ? aligned_end_y   : roi_end_y;   }

    // ROI 是否為全幅（任一邊界 < 0 視為全幅）。使用 eff_* 考慮對位後結果。
    bool is_full_frame() const {
        return eff_start_x() < 0 || eff_start_y() < 0 || eff_end_x() < 0 || eff_end_y() < 0;
    }
};

// SET_ALIGN：把 ShiftX/Y 套回所有 DetectRoi 的 aligned_* 欄位（偵測走 eff_*）。
// F1：全幅 zone（roi_*=-1）必須跳過——否則 -1+shift≥0 會讓 is_full_frame() 翻 false、
//     zone_rect 由全幅塌成 ~1px。保留 -1 sentinel 才能維持「全幅」語意。
// main.cpp 的 SET_ALIGN handler 與 align_verify 共用此函式（單一真相、可單元測）。
inline void apply_align_shift(std::vector<ZoneConfig>& zones, double shift_x, double shift_y) {
    const int sx = (int)std::round(shift_x);
    const int sy = (int)std::round(shift_y);
    for (auto& z : zones) {
        if (z.is_full_frame()) continue;          // 全幅不套位移（保留 -1）
        z.aligned_start_x = z.roi_start_x + sx;
        z.aligned_start_y = z.roi_start_y + sy;
        z.aligned_end_x   = z.roi_end_x   + sx;
        z.aligned_end_y   = z.roi_end_y   + sy;
    }
}

// 機器層光學參數（不隨 recipe 換，不塞進 ZoneConfig）。
struct OpticalParams {
    double opt_res_x = 0.0;   // μm/pixel；0.0 = 未設定，GlobalPos_um 輸出 0.0
    double opt_res_y = 0.0;
    int ccd_index = 0;         // CCD 位置索引；預留多 CCD 拼接，值固定 0
};

// #23 興趣區（Interest ROI）：legacy DetectIoiList 的矩形（像素座標，與偵測無關，僅供存圖/監看）。
struct IoiRect {
    int start_x = -1, start_y = -1, end_x = -1, end_y = -1;
};

// from_recipe_xml 無法判定演算法域、域值錯配（DIV 但 DTH<0）、或解析失敗（無 DetectRoi）時丟出此例外。
// 呼叫端一律「拒載 + 報錯 + 記 recipe_load incident」，**不得靜默套用預設值繼續跑**（假 PASS 教訓）。
class RecipeError : public std::runtime_error {
public:
    explicit RecipeError(const std::string& msg) : std::runtime_error(msg) {}
};

namespace ZoneConfigAdapter {

// 讀取 default_zone.ini，回傳單一全幅 zone（找不到檔案則用內建預設並印警告）。
ZoneConfig from_ini(const std::string& path);

// 從 INI 讀取機器層光學參數（不依賴 ZoneConfig；缺 section / 垃圾值 → 0.0，不 crash）。
OpticalParams load_optical_params(const std::string& ini_path);

// 解析 legacy RecipeInfo.xml（序列化的 Recipe），回傳 DetectRoiList 每個 DetectRoi 一個 ZoneConfig。
// defaults 提供 recipe 未涵蓋之欄位（multiscale/LSC/block_dim 等），通常傳入 from_ini 的結果。
// ⚠️ 任一 zone **判不出演算法域**（M_AlgorithmWayCompare 不含 Sub/Div 且無 AlgorithmCompare="DIV"）
//    或域值錯配 → 丟 RecipeError 拒載（三域守門，見檔頭與 ip/CLAUDE.md 不變式 9）：
//    mode0 DIV 須 DarkThreshold>0；mode1 SUB 須 DTH<0<BTH；mode2 融合須 BTH>1>DTH>0（2026-12-05 起 mode1/2 也拒載）。
//    「非 DIV 一律拒絕」是**舊行為**，SUB/DIV-voting 現為合法域，勿依此舊假設寫程式。
std::vector<ZoneConfig> from_recipe_xml(const std::string& xml_path,
                                        const ZoneConfig& defaults = ZoneConfig{});

// 同上，但直接吃 XML 內容字串（跨機器：Control 經 TCP 送配方內容，IP 端不需共用檔案系統）。
// #23 解析 <DetectIoiList> 內的 <DetectIoi> 矩形（StartX/StartY/EndX/EndY）。無則回空。
std::vector<IoiRect> parse_ioi_list(const std::string& xml_content);
std::vector<IoiRect> parse_ioi_list_from_file(const std::string& xml_path);

std::vector<ZoneConfig> from_recipe_xml_content(const std::string& xml,
                                                const ZoneConfig& defaults = ZoneConfig{});

}  // namespace ZoneConfigAdapter

#endif // CFAOI_ZONE_CONFIG_ADAPTER_H
