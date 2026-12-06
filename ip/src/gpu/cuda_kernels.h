#ifndef CUDA_KERNELS_H
#define CUDA_KERNELS_H

#include <cuda_runtime.h>
#include <cstdint>
#include <vector>

#include "defect_info.h"   // struct DefectInfo（抽成 CUDA-free header，位元不變；供 CPU 後處理/單元測試重用）

// Structure for kernel parameters
struct KernelParams {
    int width;
    int height;
    int pitch_x;
    int pitch_y;
    int search_range_x;
    int search_range_y;
    float BTH;
    float DTH;
    // SUB(灰階差投票)模式用：DIV 模式忽略。BTH/DTH 在 SUB 模式為灰階差(如 +17/-16)、DIV 為比例(如 1.2/0.7)。
    int pitch_times = 1;     // legacy PitchTimes：每方向比較幾個 pitch 倍數（8 方向 × pitch_times = 投票路數）
    int choose_amount = 1;   // legacy ChooseAmount：≥幾路超 ThB/ThD 才判缺陷
    // 融合 DIV-voting(algo_mode=2)用：BTH/DTH 為比值域(如 1.40/0.60)。
    int dark_eps = 0;        // 暗區棄權門檻(=MeanLowThreshold)：鄰點 < dark_eps 該路不投票(杜絕暗邊界比值爆衝→邊緣 FP)。0=不棄權。
    // 2026-12-06 舊版邊界比對（舊版對照 B70）：1 = 投票 kernel 在 zone 邊緣一個 pitch 跨距內改用舊版 9 區塊規則
    // （越界的方向改成反方向加倍距離 / 斜向去掉越界分量），邊緣像素照樣 8×PitchTime 路投票，不再有死區。0 = 原行為。
    int edge_mode = 0;       // 2 = 只用 zone 內方向、ChooseAmount 依有效路數等比例（角落退回 1）
    // RowStat（algo_mode 3）：BTH / DTH = 亮 / 暗相對對比門檻（0–1）
    float rs_k = 2.0f;       // 灰階差 ≥ K ×（鄰點離散度 + 1）
    int   rs_floor = 3;      // 灰階差下限
    int   rs_smooth = 1;     // 1 = 偵測前 3×3 二項式平滑（16-bit，不量化）
    // 週期表（跑一片量出來、存在配方 PitchTableX）：n 個節點均勻分布在整張影像寬 rs_ptab_w 上；有表就不做每張校準。
    const float* rs_ptab = nullptr; int rs_ptab_n = 0; int rs_ptab_w = 0;
    int   rs_x0 = 0;         // 這張 zone 子圖第 0 欄在整張影像的 X（查週期表用）
    // 子圖左右各多帶一段影像給鄰點取樣用；只有 [rs_act_x0, rs_act_x1) 這段欄會輸出缺陷（−1 = 整張子圖）。
    int   rs_act_x0 = -1, rs_act_x1 = -1;
    // 動態 ROI（rowstat_edge.h）：1 = 每張找實際的晶片圖樣邊（面板歪斜 / 蛇行讓固定 ROI 對不準），分 圖樣 / dummy 欄 / 空白 三區各自比；
    //   dummy 欄改和同欄上下 1–3 個 Y 週期比。0 = 一律左右對稱（不找邊）。配方 <RowStatEdge>。
    //   位元遮罩：bit0 = 找左側、bit1 = 找右側（main.cpp：外面被另一個 zone 蓋住的那側 = 配方分段，不用找）。
    int   rs_edge = 3;
    // 雜訊自適應下限：> 0 → 下限 = max(rs_floor, rs_sigma_k × 每 64×64 區塊量到的雜訊 σ)；0 = 只用固定下限。配方 <RowStatSigmaK>。
    float rs_sigma_k = 0.0f;
    // 取樣相位否決（預設開）：候選像素另外和「取樣相位相同」的左右鄰點（k × 週期最接近整數）比，差不到一半就不報。配方 <RowStatPhaseVeto>。
    //   值 = 第 4–8 格的左右成對平均（5 組）中，有幾組和中心接近就否決（預設 1；0 = 關）。
    int   rs_veto = 1;
    // 逐欄固定圖樣校正表（感測器每欄的偏移 a 與增益 b，跑一片量一次）：整張影像寬 rs_cc_w 個；v' = (v − a[x]) / b[x]。nullptr = 不校正。
    const float* rs_cc_a = nullptr; const float* rs_cc_b = nullptr; int rs_cc_w = 0;
};

// CUDA error checking macro
#define CUDA_CHECK(call) \
    do { \
        cudaError_t err = call; \
        if (err != cudaSuccess) { \
            fprintf(stderr, "CUDA error at %s:%d: %s\n", __FILE__, __LINE__, \
                    cudaGetErrorString(err)); \
            exit(EXIT_FAILURE); \
        } \
    } while(0)

#ifdef __cplusplus
extern "C" {
#endif

// ============================================================================
// Ultra-Fast Kernels (<5ms total on GB10, <12ms on RTX 2080)
// ============================================================================

// Fast 8-way comparison with optional lightweight local search
// search_range: 0=no search, 1=±1 pixel, 2=±2 pixels (for camera skew tolerance)
void launchFast8WayKernel(
    const uint8_t* d_input,
    uint8_t* d_binary,
    const KernelParams& params,
    dim3 blockDim,
    cudaStream_t stream = 0,
    int search_range = 1  // Default ±1 pixel search for skew tolerance
);

// SUB(灰階差)8-Way-Star 投票 kernel — 忠實移植 legacy Algo_8WAY_STAR_SUB_8bits。
// 每像素 16 路(8方向×pitch_times)逐路灰階差，每路 3×3 SAD 局部最佳匹配；
// ≥choose_amount 路 diff>=BTH→亮(255)、<=DTH→暗(128)。輸出與 DIV kernel 同(下游相容)。
// 2026-12-06 同列順序統計（RowStat）：每張先在 GPU 校準各欄帶的小數週期，再單趟偵測 → d_binary（0 / 128 暗 / 255 亮）。
// 回傳校準到的週期範圍（min / max，px）供 log；pitch_min / pitch_max 可為 nullptr。
// cands_out != nullptr → 稀疏模式：不寫 d_binary，候選像素（索引 = y×width + x，最高位元 = 亮）直接下載到 cands_out，
// cand_total = GPU 找到的候選總數（> cands_out->size() 表示超過上限被截斷）。之後由主機做連通（免整張 CCL / blob 統計）。
// RowStat 暫存區容量下限（整張影像的尺寸）。只記尺寸，第一次跑 RowStat 時才配；zone 尺寸變大不再重配。
void rowStatReserveHint(int w, int h);
void launchRowStatKernel(const uint8_t* d_input, uint8_t* d_binary, const KernelParams& params,
                         cudaStream_t stream = 0, float* pitch_min = nullptr, float* pitch_max = nullptr,
                         std::vector<unsigned int>* cands_out = nullptr, int* cand_total = nullptr);

void launchSubVotingKernel(
    const uint8_t* d_input,
    uint8_t* d_binary,
    const KernelParams& params,
    dim3 blockDim,
    cudaStream_t stream = 0
);

// SUB 前處理（legacy 偵測前）：Ip_Remap(M_FIT_SRC_DATA 對比拉伸) + 高斯 3×3 平滑。
// d_hist(device int[256]) / h_hist(host int[256]) 供 remap 取 min/max；d_scratch 供平滑 ping-pong。
// 2026-12-06 逐欄平場校正（線掃暗角）：每欄平均以 window 平滑掉圖樣後，增益 = 全欄平均 / 該欄平滑值，乘回影像。整數累加 → 決定性。
void launchColumnFlatField(uint8_t* d_img, int width, int height, int window, cudaStream_t stream, int target = 0);

void launchRemapFitSrc(uint8_t* d_img, int width, int height, int* d_hist, int* h_hist,
                       cudaStream_t stream = 0);
void launchSmooth3x3(uint8_t* d_img, uint8_t* d_scratch, int width, int height,
                     int times, dim3 blockDim, cudaStream_t stream = 0);

// 融合 DIV-voting kernel — DIV 比值(照度不變) × legacy 逐路投票(robustness) × 暗區棄權(邊緣 FP 改善)。
// BTH/DTH 為比值域；輸出 255/128/0 與 DIV/SUB 同(下游相容)。新增 kernel，不改既有 DIV/SUB/AI。
void launchDivVotingKernel(
    const uint8_t* d_input,
    uint8_t* d_binary,
    const KernelParams& params,
    dim3 blockDim,
    cudaStream_t stream = 0
);

// Fast CCL kernel
void launchFastCCLKernel(
    const uint8_t* d_binary,
    int* d_labels,
    int width,
    int height,
    dim3 blockDim,
    cudaStream_t stream = 0
);

// Fast blob analysis
void launchFastBlobAnalysis(
    const uint8_t* d_input,
    const uint8_t* d_binary,
    const int* d_labels,
    DefectInfo* d_defects,
    int* d_defect_count,
    int width,
    int height,
    int max_defects,
    cudaStream_t stream = 0,
    bool shape_features = false,  // 2026-12-06：算 Feret / 周長（配方 BlobElongation / BlobFeretElong 有設才開）
    int  shape_min_size = 0       // 只對面積 > 此值的 blob 算形狀（n 像素的伸長比最多 n → 不可能超過門檻的不用算）
);

// ============================================================================
// Multi-Scale Detection (for large defects > 2 pitch)
// ============================================================================

// Downsample image by 2x using area averaging
void launchDownsample2x(
    const uint8_t* d_input,
    uint8_t* d_output,
    int src_width, int src_height,
    int dst_width, int dst_height,
    cudaStream_t stream = 0
);

// Downsample image by 4x using area averaging
void launchDownsample4x(
    const uint8_t* d_input,
    uint8_t* d_output,
    int src_width, int src_height,
    int dst_width, int dst_height,
    cudaStream_t stream = 0
);

// Upscale binary mask by 2x and merge into full-res binary (OR operation)
void launchUpscaleBinaryMask2x(
    const uint8_t* d_small_binary,
    uint8_t* d_full_binary,
    int small_width, int small_height,
    int full_width, int full_height,
    cudaStream_t stream = 0
);

// Upscale binary mask by 4x and merge into full-res binary (OR operation)
void launchUpscaleBinaryMask4x(
    const uint8_t* d_small_binary,
    uint8_t* d_full_binary,
    int small_width, int small_height,
    int full_width, int full_height,
    cudaStream_t stream = 0
);

// ============================================================================
// Lens Shading Correction (LSC) - Corrects radial vignetting
// ============================================================================

// LSC parameters for polynomial gain model: gain(r) = 1 + k1*r² + k2*r⁴ + k3*r⁶
struct LensShadingParams {
    float center_x;     // Optical center X (typically width/2)
    float center_y;     // Optical center Y (typically height/2)
    float k1;           // Quadratic coefficient (primary vignette term)
    float k2;           // Quartic coefficient (secondary correction)
    float k3;           // Sextic coefficient (fine-tuning)
    float max_gain;     // Maximum gain clamp (prevent over-correction, typically 1.5-2.0)
    
    // Default constructor with typical values for LCD inspection lens
    LensShadingParams() : center_x(0), center_y(0), k1(0.15f), k2(0.05f), k3(0.0f), max_gain(1.5f) {}
};

// Apply lens shading correction to image (in-place modification)
// Estimated time: ~0.3-0.5ms for 8192x5000 image on RTX 2080 SUPER
void launchLensShadingCorrection(
    uint8_t* d_image,           // Device image buffer (modified in-place)
    int width, int height,
    const LensShadingParams& params,
    dim3 blockDim,
    cudaStream_t stream = 0
);

// Auto-calibrate LSC parameters from image (samples corners vs center)
// Call once during setup or when camera/lens changes
void calibrateLensShadingFromImage(
    const uint8_t* d_image,
    int width, int height,
    LensShadingParams& params,
    cudaStream_t stream = 0
);

// Multi-scale detection helper struct
struct MultiScaleBuffers {
    uint8_t* d_image_2x;     // 1/2 resolution image
    uint8_t* d_image_4x;     // 1/4 resolution image
    uint8_t* d_binary_2x;    // 1/2 resolution binary
    uint8_t* d_binary_4x;    // 1/4 resolution binary
    int width_2x, height_2x;
    int width_4x, height_4x;
    bool allocated;
};

// Allocate/Free multi-scale buffers
void allocateMultiScaleBuffers(MultiScaleBuffers& buffers, int full_width, int full_height);
void freeMultiScaleBuffers(MultiScaleBuffers& buffers);

// Initialize/Free persistent buffers
void initPersistentBuffers(size_t total_pixels);
void freePersistentBuffers();

#ifdef __cplusplus
}
#endif

#endif // CUDA_KERNELS_H
