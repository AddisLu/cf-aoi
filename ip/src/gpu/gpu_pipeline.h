#ifndef CFAOI_GPU_PIPELINE_H
#define CFAOI_GPU_PIPELINE_H

/**
 * ============================================================================
 * GpuPipeline — 遷移自 Reference/gpu_algo/src/batch_detector.cpp
 * ============================================================================
 *
 * 變更：移除 FileReceiver / SocketReceiver / Rivermax 依賴，改為純函式入口。
 * 保留：GPUMemoryManager 記憶體管理、8-Way kernel、CCL、BlobStats、AI filter
 *       等全部 GPU 邏輯（一字不改 kernel）。
 *
 * 對外只暴露一個函式：
 *   DetectionResult process_frame(const uint8_t* img, int w, int h,
 *                                 const ZoneConfig& cfg)
 *
 * 記憶體策略：建構時偵測 cudaDeviceProp.integrated
 *   - integrated（ARM GB10）→ zero-copy mapped
 *   - discrete  （x86 RTX）  → cudaMalloc + async
 * ============================================================================
 */

#include <cstdint>
#include <string>
#include <vector>

#include "cuda_kernels.h"            // ✅ 直接複製來的（DefectInfo / KernelParams）
#include "config/zone_config_adapter.h"

// 對外結果結構（取代 batch_detector 內的 DetectionResult）
struct DetectionResult {
    std::string panel_id;
    int num_defects = 0;
    int num_bright  = 0;
    int num_dark    = 0;
    bool pass = true;                 // num_defects == 0
    double process_time_ms = 0.0;     // GPU event 計時
    int image_width = 0;
    int image_height = 0;
    std::vector<DefectInfo> defects;
    // 2026-12-06：GPU 收的是「原始 blob」（不再預濾大小），上限 MAX_RAW_BLOBS，與最終缺陷上限 10000 分開。
    int  raw_blob_count = 0;          // GPU 實際找到的原始 blob 數（可能 > 下載的筆數）
    long long raw_pixels = 0;         // 下載到的原始 blob 像素總數（爆量判斷：占 zone 面積比例）
    bool raw_truncated = false;       // 原始 blob 超過 MAX_RAW_BLOBS（被截斷 → 一定判爆量）
};

// 前置宣告（PIMPL，避免在 header 洩漏 CUDA / cublas 型別）
class GpuPipelineImpl;

class GpuPipeline {
public:
    // ai_model_dir：Tensor Core 分類器模型目錄；找不到則停用 AI 過濾。
    explicit GpuPipeline(const std::string& ai_model_dir = "models/gpu_model");
    ~GpuPipeline();

    GpuPipeline(const GpuPipeline&) = delete;
    GpuPipeline& operator=(const GpuPipeline&) = delete;

    // 核心：處理一張已在 CPU 記憶體的 8-bit grayscale 影像。
    // img 指向 w*h bytes（row-major, Mono8）。
    DetectionResult process_frame(const uint8_t* img, int w, int h,
                                  const ZoneConfig& cfg);

    // 只跑偵測（含前處理/多尺度），回傳每像素結果 mask（0 / 128 暗 / 255 亮），不做 GPU CCL / blob 統計。
    // 用途：兩段式第二段（候選小拼圖投票）——GPU blob 統計有 MAX_DEFECTS / MAX_UNIQUE_LABELS 上限，
    // 超過時丟哪些取決於執行緒競爭（非決定性）；改由呼叫端在 CPU 做連通與過濾。回傳 GPU 時間（ms）。
    double detect_mask(const uint8_t* img, int w, int h, const ZoneConfig& cfg,
                       std::vector<uint8_t>& mask);

    // 同 detect_mask，但在 GPU 上先壓縮（sparse_select.cu）：只回傳非零像素的線性索引（遞增）與值（128 / 255）。
    // 非零像素 > max_px → 改回整張 mask（dense=true、mask 有值、idx/val 為空），呼叫端走整張 CCL。回傳 GPU 時間（ms）。
    // 計時（CFAOI_PROF=1 時才填，含同步）：最近一次 detect_* 的 上傳 / 偵測 / 壓縮回傳 ms
    // 暫存區：配好 w×h 並回傳 host 端的上傳暫存區（zero-copy mapped / pinned）。呼叫端直接寫入後，
    // 以同一指標呼叫 detect_* 即可省掉一次整張 memcpy。下一次任何 detect/process_frame 都會覆寫它。
    uint8_t* stage_input(int w, int h);
    // 預先配到最大尺寸（含稀疏回傳緩衝）→ 避免處理中途因 zone 變大重配（首張尖峰）
    void reserve(int w, int h);

    struct Timing { double upload = 0, detect = 0, select = 0; };
    Timing last_timing() const;

    double detect_sparse(const uint8_t* img, int w, int h, const ZoneConfig& cfg, size_t max_px,
                         std::vector<int>& idx, std::vector<uint8_t>& val,
                         std::vector<uint8_t>& mask, bool& dense);

    // AI 分類過濾的執行期開關。模型仍會載入（保留架構），但 active=false 時
    // pipeline 不做推論、不過濾，缺陷一律輸出待人工複核。預設停用（訓練資料不足）。
    void set_ai_active(bool active);

    bool ai_enabled() const;   // 有效狀態 = 模型已載入 && active
    bool ai_model_loaded() const;
    bool is_zero_copy() const;

private:
    GpuPipelineImpl* impl_;
};

#endif // CFAOI_GPU_PIPELINE_H
