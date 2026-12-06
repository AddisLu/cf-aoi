// ═══ 📖 手冊對照（docs/html/cf-aoi-training.html，開啟後 ⌘K 搜章節）═══
// [手冊 r1] R1.4 GPU 管線八步流程圖＋逐站計時動畫（mode0 加總=黃金數字 7.4ms）
// [手冊 ch3] GPU 工廠比喻 / 決定性兩根柱子（CCL 收斂＋canonical 排序）
// [手冊 p4] GpuPipelineImpl::run 導師卡（gpu_ms 含 H2D；換尺寸=全套重配）
// ═══════════════════════════════════════════════════════════════
/**
 * ============================================================================
 * gpu_pipeline.cpp
 * 遷移自 Reference/gpu_algo/src/batch_detector.cpp
 *   - GPUMemoryManager（記憶體管理 / zero-copy 偵測）
 *   - BatchDefectDetector::processImage（8-Way → CCL → Blob → AI）
 * 變更：移除 FileReceiver/SocketReceiver/Rivermax，改純函式入口 process_frame。
 * 保留：所有 GPU 計算邏輯不變（kernel 一字不改）。
 * ============================================================================
 */

#include "gpu_pipeline.h"

#include <algorithm>
#include <cmath>
#include <chrono>
#include <cstdlib>
#include <cstring>
#include <iostream>
#include <vector>

#include <cuda_runtime.h>

#include "cuda_kernels.h"               // ✅ 直接複製來的，不改
#include "sparse_select.h"              // 🆕 兩段式第一段 GPU 壓縮回傳
#include "ai/tensor_core_classifier.h"  // ✅ 直接複製來的，不改

namespace {
constexpr int MAX_DEFECTS = 10000;  // = MAX_DEFECTS_PER_IMAGE
constexpr int MAX_RAW_BLOBS = 131072; // 2026-12-06：GPU 原始 blob 上限（雜湊表 2^18 的一半）；最終缺陷上限仍是 MAX_DEFECTS（不變式 6）
}

// ============================================================================
// GPUMemoryManager — 自 batch_detector.cpp 完整搬過來（input 改吃 raw 指標）
// ============================================================================
class GPUMemoryManager {
private:
    uint8_t* d_input = nullptr;
    uint8_t* d_binary = nullptr;
    int* d_labels = nullptr;
    DefectInfo* d_defects = nullptr;
    int* d_defect_count = nullptr;
    DefectInfo* d_filtered_defects = nullptr;
    int* d_filtered_count = nullptr;
    int* d_hist = nullptr;              // SUB 前處理 Ip_Remap：256-bin 直方圖（取 min/max）
    int* h_hist = nullptr;             // 對應 host 端（pinned）

    uint8_t* h_pinned = nullptr;        // discrete: pinned staging
    uint8_t* h_mapped_input = nullptr;  // integrated: zero-copy host
    uint8_t* d_mapped_input = nullptr;

    bool is_integrated_gpu = false;
    bool use_zero_copy = false;

    size_t width = 0, height = 0, total_pixels = 0;
    size_t capacity = 0;          // 已配置的像素容量（≥ total_pixels）
    int max_defects_stored = 0;
    bool allocated = false;

    void detectIntegratedGPU() {
        int device;
        cudaGetDevice(&device);
        cudaDeviceProp prop;
        cudaGetDeviceProperties(&prop, device);
        is_integrated_gpu = (prop.integrated != 0);
        use_zero_copy = is_integrated_gpu && (prop.canMapHostMemory != 0);
        if (use_zero_copy) {
            cudaSetDeviceFlags(cudaDeviceMapHost);
        }
    }

public:
    GPUMemoryManager() { detectIntegratedGPU(); }
    ~GPUMemoryManager() { deallocate(); }

    bool isZeroCopy() const { return use_zero_copy; }

    // 尺寸相同 → 完全重用（跨 frame 持久 buffer，這是穩態下的常態路徑）。
    // ⚠️ 已知限制（docs/code_review_20260802.md I9）：尺寸一變就整套 free+malloc（含較貴的
    //    cudaMallocHost）→ 混解析度相機或多 zone 不同裁切尺寸時會**每幀/每 zone** 重配，吞吐掉且易碎片化。
    // ⚠️ 已知限制（同上 I4）：d_input 重配後位址常被回收重用，而 cuda_kernels.cu 的 texture 快取
    //    只以「指標是否相同」判斷是否重建 → 可能沿用舊 width/height/pitch 的 texture object
    //    （幾何錯位/越界讀，且錯得一致 → verify 兩跑比對抓不到）。修法：快取鍵納入尺寸，或此處釋放時銷毀 texture。
    void allocate(int w, int h, int max_defects) {
        if (allocated && width == (size_t)w && height == (size_t)h) return;
        // I9 修正（2026-10-06）：容量夠就重用（只改 width/height），不夠才整套重配。
        // 兩段式（整張 ↔ 候選小拼圖）、多 zone 不同裁切尺寸都會頻繁換尺寸；舊版每換一次就 free+malloc（含 pinned）。
        // buffer 是線性（pitch = width），容量 ≥ w×h 即可直接用；換尺寸時清 d_binary（kernel 不寫死區像素，
        // 舊影像殘留的 1 會變成新影像死區裡的假缺陷）。
        if (allocated && (size_t)w * h <= capacity && max_defects <= max_defects_stored) {
            width = w;
            height = h;
            total_pixels = (size_t)w * h;
            // 只用到前 w×h（索引 y*w+x）→ 只清這段；超出的部分本次用不到（下次用到前同樣會先清）
            CUDA_CHECK(cudaMemset(d_binary, 0, total_pixels * sizeof(uint8_t)));
            return;
        }
        if (allocated) deallocate();

        width = w;
        height = h;
        total_pixels = (size_t)w * h;
        capacity = total_pixels;
        max_defects_stored = max_defects;

        if (use_zero_copy) {
            CUDA_CHECK(cudaMalloc(&d_input, total_pixels * sizeof(uint8_t)));
            CUDA_CHECK(cudaHostAlloc(&h_mapped_input, total_pixels * sizeof(uint8_t),
                                     cudaHostAllocMapped));
            CUDA_CHECK(cudaHostGetDevicePointer(&d_mapped_input, h_mapped_input, 0));
        } else {
            CUDA_CHECK(cudaMalloc(&d_input, total_pixels * sizeof(uint8_t)));
            CUDA_CHECK(cudaMallocHost(&h_pinned, total_pixels * sizeof(uint8_t)));
        }

        CUDA_CHECK(cudaMalloc(&d_binary, total_pixels * sizeof(uint8_t)));
        CUDA_CHECK(cudaMalloc(&d_labels, total_pixels * sizeof(int)));
        CUDA_CHECK(cudaMalloc(&d_defects, (size_t)std::max(max_defects, MAX_RAW_BLOBS) * sizeof(DefectInfo)));
        CUDA_CHECK(cudaMalloc(&d_defect_count, sizeof(int)));
        CUDA_CHECK(cudaMalloc(&d_filtered_defects, max_defects * sizeof(DefectInfo)));
        CUDA_CHECK(cudaMalloc(&d_filtered_count, sizeof(int)));
        CUDA_CHECK(cudaMalloc(&d_hist, 256 * sizeof(int)));
        CUDA_CHECK(cudaMallocHost(&h_hist, 256 * sizeof(int)));

        CUDA_CHECK(cudaMemset(d_binary, 0, total_pixels * sizeof(uint8_t)));
        CUDA_CHECK(cudaMemset(d_defect_count, 0, sizeof(int)));
        CUDA_CHECK(cudaMemset(d_filtered_count, 0, sizeof(int)));

        initPersistentBuffers(total_pixels);
        allocated = true;
    }

    void deallocate() {
        if (!allocated) return;
        if (use_zero_copy) {
            if (h_mapped_input) cudaFreeHost(h_mapped_input);
            if (d_input) cudaFree(d_input);
            h_mapped_input = nullptr;
            d_mapped_input = nullptr;
            d_input = nullptr;
        } else {
            if (d_input) cudaFree(d_input);
            if (h_pinned) cudaFreeHost(h_pinned);
            d_input = nullptr;
            h_pinned = nullptr;
        }
        if (d_binary) cudaFree(d_binary);
        if (d_labels) cudaFree(d_labels);
        if (d_defects) cudaFree(d_defects);
        if (d_defect_count) cudaFree(d_defect_count);
        if (d_filtered_defects) cudaFree(d_filtered_defects);
        if (d_filtered_count) cudaFree(d_filtered_count);
        if (d_hist) cudaFree(d_hist);
        if (h_hist) cudaFreeHost(h_hist);
        d_hist = nullptr;
        h_hist = nullptr;
        freePersistentBuffers();
        d_binary = nullptr;
        d_labels = nullptr;
        d_defects = nullptr;
        d_defect_count = nullptr;
        d_filtered_defects = nullptr;
        d_filtered_count = nullptr;
        allocated = false;
    }

    // 自 cv::Mat 版本改寫：直接吃 host raw 指標（w*h bytes, Mono8）。
    // 先 memcpy 進 pinned / mapped staging 取得穩定的 async 傳輸，
    // 再搬到 d_input（kernel cache-friendly access）。
    // 呼叫端已直接寫進暫存區（hostStage）→ 省掉一次整張 memcpy
    uint8_t* hostStage() { return use_zero_copy ? h_mapped_input : h_pinned; }
    void uploadImage(const uint8_t* host_data, cudaStream_t stream = 0) {
        if (use_zero_copy) {
            if (host_data != h_mapped_input) std::memcpy(h_mapped_input, host_data, total_pixels);
            CUDA_CHECK(cudaMemcpyAsync(d_input, d_mapped_input, total_pixels,
                                       cudaMemcpyDeviceToDevice, stream));
        } else {
            if (host_data != h_pinned) std::memcpy(h_pinned, host_data, total_pixels);
            CUDA_CHECK(cudaMemcpyAsync(d_input, h_pinned, total_pixels,
                                       cudaMemcpyHostToDevice, stream));
        }
    }

    int downloadFilteredDefects(std::vector<DefectInfo>& defects) {
        int n;
        CUDA_CHECK(cudaMemcpy(&n, d_filtered_count, sizeof(int), cudaMemcpyDeviceToHost));
        n = std::min(n, max_defects_stored);
        defects.resize(n);
        if (n > 0)
            CUDA_CHECK(cudaMemcpy(defects.data(), d_filtered_defects,
                                  n * sizeof(DefectInfo), cudaMemcpyDeviceToHost));
        return n;
    }

    int downloadDefects(std::vector<DefectInfo>& defects, int max_defects, int* true_count = nullptr) {
        int n;
        CUDA_CHECK(cudaMemcpy(&n, d_defect_count, sizeof(int), cudaMemcpyDeviceToHost));
        if (true_count) *true_count = n;
        n = std::min(n, max_defects);
        defects.resize(n);
        if (n > 0)
            CUDA_CHECK(cudaMemcpy(defects.data(), d_defects,
                                  n * sizeof(DefectInfo), cudaMemcpyDeviceToHost));
        return n;
    }

    uint8_t* getInputPtr() { return d_input; }
    uint8_t* getBinaryPtr() { return d_binary; }
    int* getHistDevice() { return d_hist; }
    int* getHistHost() { return h_hist; }
    int* getLabelsPtr() { return d_labels; }
    DefectInfo* getDefectsPtr() { return d_defects; }
    int* getDefectCountPtr() { return d_defect_count; }
    DefectInfo* getFilteredDefectsPtr() { return d_filtered_defects; }
    int* getFilteredCountPtr() { return d_filtered_count; }
};

// ============================================================================
// RowStat 稀疏候選 → 連通元件（主機端，決定性）。候選 = 像素索引（y×w + x），最高位元 = 亮。
// 8 連通、亮暗各自連通（同 GPU CCL：只併同類型）；label = 元件內最小像素索引（同 GPU CCL 的 root 慣例）。
// 輸出依 label 排序。正常每張幾十到幾百個候選像素；上限 2^20 個。
// ============================================================================
static void rowstat_build_blobs(std::vector<unsigned int>& cands, const uint8_t* img, int w, int h,
                                std::vector<DefectInfo>& out)
{
    out.clear();
    const size_t n = cands.size();
    if (n == 0) return;
    (void)h;
    std::sort(cands.begin(), cands.end(), [](unsigned int a, unsigned int b) { return (a & 0x7FFFFFFFu) < (b & 0x7FFFFFFFu); });
    std::vector<int> parent(n);
    for (size_t i = 0; i < n; ++i) parent[i] = (int)i;
    auto find = [&parent](int a) { while (parent[a] != a) { parent[a] = parent[parent[a]]; a = parent[a]; } return a; };
    auto lookup = [&cands, n](unsigned int pix) -> int {            // 二分找像素索引；沒有 → −1
        size_t lo = 0, hi = n;
        while (lo < hi) { const size_t mid = (lo + hi) / 2; if ((cands[mid] & 0x7FFFFFFFu) < pix) lo = mid + 1; else hi = mid; }
        return (lo < n && (cands[lo] & 0x7FFFFFFFu) == pix) ? (int)lo : -1;
    };
    for (size_t i = 0; i < n; ++i) {
        const unsigned int pix = cands[i] & 0x7FFFFFFFu, pol = cands[i] & 0x80000000u;
        const int x = (int)(pix % (unsigned int)w), y = (int)(pix / (unsigned int)w);
        const int nx[4] = {x - 1, x - 1, x, x + 1}, ny[4] = {y, y - 1, y - 1, y - 1};   // 已排序 → 只需看前面的鄰點
        for (int k = 0; k < 4; ++k) {
            if (nx[k] < 0 || nx[k] >= w || ny[k] < 0) continue;
            const int j = lookup((unsigned int)ny[k] * (unsigned int)w + (unsigned int)nx[k]);
            if (j < 0 || (cands[j] & 0x80000000u) != pol) continue;
            const int ri = find((int)i), rj = find(j);
            if (ri != rj) { if (ri < rj) parent[rj] = ri; else parent[ri] = rj; }       // 根 = 最小索引
        }
    }
    struct Acc { long long sx = 0, sy = 0, sb = 0; int cnt = 0, x0 = 1 << 30, x1 = -1, y0 = 1 << 30, y1 = -1; };
    std::vector<Acc> acc(n);
    for (size_t i = 0; i < n; ++i) {
        const int r = find((int)i);
        const unsigned int pix = cands[i] & 0x7FFFFFFFu;
        const int x = (int)(pix % (unsigned int)w), y = (int)(pix / (unsigned int)w);
        Acc& a = acc[r];
        a.sx += x; a.sy += y; a.sb += img[pix]; a.cnt++;
        a.x0 = std::min(a.x0, x); a.x1 = std::max(a.x1, x); a.y0 = std::min(a.y0, y); a.y1 = std::max(a.y1, y);
    }
    for (size_t i = 0; i < n; ++i) {                                 // i 遞增 = label 遞增
        if (parent[i] != (int)i) continue;
        const Acc& a = acc[i];
        DefectInfo d{};
        d.label = (int)(cands[i] & 0x7FFFFFFFu);
        d.size = a.cnt;
        d.center_x = (float)((double)a.sx / a.cnt);
        d.center_y = (float)((double)a.sy / a.cnt);
        d.avg_brightness = (float)((double)a.sb / a.cnt);
        d.min_x = a.x0; d.max_x = a.x1; d.min_y = a.y0; d.max_y = a.y1;
        d.is_bright = (cands[i] & 0x80000000u) ? 1 : 0;
        out.push_back(d);
    }
}

// ============================================================================
// GpuPipelineImpl — 自 BatchDefectDetector 改寫（移除 batch/CSV/檔案外殼）
// ============================================================================
class GpuPipelineImpl {
public:
    GPUMemoryManager gpu_mem;
    cudaStream_t stream = 0;
    cudaStream_t ai_stream = 0;
    TensorCoreClassifier* ai_classifier = nullptr;
    bool ai_on = false;        // 模型是否載入成功
    bool ai_active = false;    // 執行期開關（預設停用：訓練資料不足，暫不推論）
    cudaEvent_t ev_start = nullptr, ev_stop = nullptr;
    MultiScaleBuffers ms_{};   // 多尺度 resize-redetect（大顆 Defect 漏檢補強）緩衝
    // 稀疏回傳（detect_sparse）緩衝：依最大像素數懶配置
    int* d_sp_idx = nullptr; uint8_t* d_sp_val = nullptr; int* d_sp_num = nullptr;
    void* d_sp_temp = nullptr; size_t sp_cap = 0, sp_temp_bytes = 0;
    GpuPipeline::Timing tm{};
    const bool prof = std::getenv("CFAOI_PROF") != nullptr;
    void reserve_sparse(size_t n) {
        if (n <= sp_cap) return;
        if (d_sp_idx) cudaFree(d_sp_idx);
        if (d_sp_val) cudaFree(d_sp_val);
        if (d_sp_temp) cudaFree(d_sp_temp);
        CUDA_CHECK(cudaMalloc(&d_sp_idx, n * sizeof(int)));
        CUDA_CHECK(cudaMalloc(&d_sp_val, n));
        sp_temp_bytes = sparse_select_temp_bytes((int)n);
        CUDA_CHECK(cudaMalloc(&d_sp_temp, sp_temp_bytes));
        if (!d_sp_num) CUDA_CHECK(cudaMalloc(&d_sp_num, sizeof(int)));
        sp_cap = n;
    }
    struct SparseReq { size_t max_px; std::vector<int>* idx; std::vector<uint8_t>* val; bool* dense; };

    explicit GpuPipelineImpl(const std::string& ai_model_dir) {
        CUDA_CHECK(cudaStreamCreate(&stream));
        CUDA_CHECK(cudaStreamCreate(&ai_stream));
        CUDA_CHECK(cudaEventCreate(&ev_start));
        CUDA_CHECK(cudaEventCreate(&ev_stop));

        ai_classifier = new TensorCoreClassifier(MAX_DEFECTS);
        if (ai_classifier->initializeFromSklearn(ai_model_dir)) {
            ai_on = true;
            ai_classifier->setStream(ai_stream);
            std::cout << "[AI] Tensor Core classifier 已載入: " << ai_model_dir << "\n";
        } else {
            std::cout << "[AI] 模型未找到 (" << ai_model_dir << ")，AI 過濾已停用\n";
            delete ai_classifier;
            ai_classifier = nullptr;
        }
    }

    ~GpuPipelineImpl() {
        if (ev_stop) cudaEventDestroy(ev_stop);
        if (ev_start) cudaEventDestroy(ev_start);
        if (stream) cudaStreamDestroy(stream);
        if (ai_stream) cudaStreamDestroy(ai_stream);
        if (ai_classifier) delete ai_classifier;
        freeMultiScaleBuffers(ms_);
        if (d_sp_idx) cudaFree(d_sp_idx);
        if (d_sp_val) cudaFree(d_sp_val);
        if (d_sp_num) cudaFree(d_sp_num);
        if (d_sp_temp) cudaFree(d_sp_temp);
    }

    // mask_out != nullptr：只跑到偵測（含前處理/多尺度）為止，把 d_binary（0 / 128 暗 / 255 亮）下載回來，
    // 不做 GPU CCL / blob 統計（兩段式第二段改在 CPU 做連通，見 main.cpp cascade_vote_ok）。
    DetectionResult run(const uint8_t* img, int w, int h, const ZoneConfig& cfg,
                        std::vector<uint8_t>* mask_out = nullptr, const SparseReq* sp = nullptr) {
        DetectionResult result;
        result.image_width = w;
        result.image_height = h;
        result.panel_id = cfg.panel_id;

        // Step 1: 配置記憶體（同尺寸則重用）
        gpu_mem.allocate(w, h, MAX_DEFECTS);

        CUDA_CHECK(cudaEventRecord(ev_start, stream));

        // Step 2: 上傳影像
        auto _t0 = std::chrono::steady_clock::now();
        gpu_mem.uploadImage(img, stream);
        if (prof) { CUDA_CHECK(cudaStreamSynchronize(stream)); tm.upload = std::chrono::duration<double, std::milli>(std::chrono::steady_clock::now() - _t0).count(); }
        auto _t1 = std::chrono::steady_clock::now();

        // Step 2.5: Lens Shading Correction（可選，預設關閉以保 bit-exact）
        dim3 blockDim(cfg.block_dim_x, cfg.block_dim_y);
        if (cfg.col_flat == 1)   // 逐欄平場校正（線掃暗角），在 LSC / Remap / 平滑之前
            launchColumnFlatField(gpu_mem.getInputPtr(), w, h, std::max(64, 4 * cfg.pitch_x), stream, cfg.col_flat_target);
        if (cfg.enable_lsc) {
            LensShadingParams lsc;
            lsc.center_x = w / 2.0f;
            lsc.center_y = h / 2.0f;
            lsc.k1 = cfg.lsc_k1;
            lsc.k2 = cfg.lsc_k2;
            lsc.k3 = cfg.lsc_k3;
            lsc.max_gain = cfg.lsc_max_gain;
            launchLensShadingCorrection(gpu_mem.getInputPtr(), w, h, lsc, blockDim, stream);
        }

        // Step 3: 8-Way 比對參數
        KernelParams params;
        params.width = w;
        params.height = h;
        params.pitch_x = cfg.pitch_x;
        params.pitch_y = cfg.pitch_y;
        params.search_range_x = cfg.search_range_x;
        params.search_range_y = cfg.search_range_y;
        params.BTH = cfg.BTH;
        params.DTH = cfg.DTH;
        params.pitch_times   = cfg.pitch_times;
        params.choose_amount = cfg.choose_amount;
        params.dark_eps      = cfg.mean_low_threshold;
        params.edge_mode     = cfg.edge_mode;

        // [手冊 ch3] 三演算法白話對照表＋沙盒（親手拉爆 pitch）；[手冊 ch4] 守門怎麼選到這裡
        // Step 4: 偵測 —— DIV(比例單次) / SUB(灰階差投票,legacy) / DIV-voting(融合:比值逐路投票)
        if (cfg.algo_mode == 3) {
            // 同列順序統計 RowStat（2026-12-06）：只做 3×3 二項式平滑（≥2 px 缺陷的匹配濾波、壓 1×1 雜訊），不需平場 / Remap
            params.rs_smooth = cfg.smooth_times2 > 0 ? 1 : 0;   // 平滑在 RowStat 內做（16-bit 二項式，不改原圖）
            params.rs_k = cfg.rowstat_k;
            params.rs_floor = cfg.rowstat_floor;
            params.rs_sigma_k = cfg.rowstat_sigma_k;
            params.rs_veto = cfg.rowstat_veto;
            params.rs_cc_a = cfg.colcal_a; params.rs_cc_b = cfg.colcal_b; params.rs_cc_w = cfg.colcal_w;
            params.rs_edge = cfg.rowstat_edge ? (cfg.rs_sides & 3) : 0;   // bit0 = 左、bit1 = 右
            if (cfg.pitch_table_n > 0) {
                params.rs_ptab = cfg.pitch_table; params.rs_ptab_n = cfg.pitch_table_n; params.rs_ptab_w = cfg.pitch_table_w;
            }
            params.rs_x0 = cfg.origin_x;
            params.rs_act_x0 = cfg.act_x0; params.rs_act_x1 = cfg.act_x1;
            // 稀疏模式（預設）：候選像素直接下載、主機做連通 → 免整張 CCL / blob 統計（spark-02 nsys：佔 GPU 時間一半以上）。
            // 需要整張 binary 的情況走原路：mask_out（兩段式）、AI、形狀特徵（BlobElongation / FeretElong）、CFAOI_RS_DENSE=1（比對用）。
            static const bool rs_dense_env = std::getenv("CFAOI_RS_DENSE") != nullptr;
            const bool rs_sparse = !mask_out && !(ai_on && ai_active && ai_classifier) && !rs_dense_env &&
                                   !(cfg.blob_elongation > 0.0f || cfg.blob_feret_elong > 0.0f);
            if (rs_sparse) {
                std::vector<unsigned int> cands;
                int total = 0;
                launchRowStatKernel(gpu_mem.getInputPtr(), gpu_mem.getBinaryPtr(), params, stream, nullptr, nullptr, &cands, &total);
                CUDA_CHECK(cudaEventRecord(ev_stop, stream));
                CUDA_CHECK(cudaStreamSynchronize(stream));
                float rs_ms = 0;
                CUDA_CHECK(cudaEventElapsedTime(&rs_ms, ev_start, ev_stop));
                result.process_time_ms = (double)rs_ms;
                result.raw_truncated = total > (int)cands.size();      // 候選超過上限 → 一定判爆量
                // 候選像素 > 面積的 0.5%（爆量等級；非圖樣區 / 週期錯）：不必把幾十萬點都做連通（spark-02：8922 顆那張 CPU 花 16 ms），
                // 只取索引最小的 20 萬個候選建 blob、標記爆量 → 仍判 NG，時間有上限。
                // （上限 20 萬：spark-02 發現上限太低時，中等量的張稀疏 / 整張兩條路徑清單不同——都判爆量但容易誤會。）
                if (cands.size() > 200000) {
                    std::sort(cands.begin(), cands.end(), [](unsigned int a, unsigned int b) { return (a & 0x7FFFFFFFu) < (b & 0x7FFFFFFFu); });
                    cands.resize(200000);
                    result.raw_truncated = true;
                }
                rowstat_build_blobs(cands, img, w, h, result.defects);
                result.num_defects = (int)result.defects.size();
                result.raw_blob_count = result.num_defects;
                for (const auto& d : result.defects) {
                    result.raw_pixels += d.size;
                    if (d.is_bright) result.num_bright++; else result.num_dark++;
                }
                result.pass = (result.num_defects == 0);
                return result;                                          // rowstat_build_blobs 已依 label 排序（canonical）
            }
            launchRowStatKernel(gpu_mem.getInputPtr(), gpu_mem.getBinaryPtr(), params, stream);
        } else if (cfg.algo_mode == 1 || cfg.algo_mode == 2) {
            // 前處理（legacy 偵測前順序：Ip_Remap → 3×3 高斯平滑×SmoothTimes2；d_binary 暫作平滑 scratch）
            // ★ remap 只用於 SUB(mode1)：它減 min 會破壞 DIV 比值 center/neighbor 的照度不變性，
            //   故 DIV-voting(mode2) 不做 remap（比值本身抵消照度）；兩者皆做高斯平滑降噪。
            if (cfg.preproc_remap && cfg.algo_mode == 1) {
                launchRemapFitSrc(gpu_mem.getInputPtr(), w, h,
                                  gpu_mem.getHistDevice(), gpu_mem.getHistHost(), stream);
            }
            if (cfg.smooth_times2 > 0) {
                launchSmooth3x3(gpu_mem.getInputPtr(), gpu_mem.getBinaryPtr(), w, h,
                                cfg.smooth_times2, blockDim, stream);
                CUDA_CHECK(cudaMemsetAsync(gpu_mem.getBinaryPtr(), 0, (size_t)w * h, stream));
            }
            if (cfg.algo_mode == 1)
                launchSubVotingKernel(gpu_mem.getInputPtr(), gpu_mem.getBinaryPtr(), params,
                                      blockDim, stream);
            else
                launchDivVotingKernel(gpu_mem.getInputPtr(), gpu_mem.getBinaryPtr(), params,
                                      blockDim, stream);
        } else {
            launchFast8WayKernel(gpu_mem.getInputPtr(), gpu_mem.getBinaryPtr(), params,
                                 blockDim, stream, cfg.fast_search_range);
        }

        // Step 4.5: 多尺度 resize-redetect（大顆 Defect 漏檢補強）——
        //   大於 pitch reach(~pitch×pitch_times) 的缺陷,全解析度下 8 鄰皆落在缺陷內→無局部對比→漏檢;
        //   downsample 2×/4× 後縮回 pitch 範圍 → 同 kernel 同參數偵測 → upscale OR-merge 進 d_binary。
        //   ★ 重用既有 Demo 多尺度 downsample/upscale kernel(先前未接線),此處接入偵測主路(投票模式 1/2)。
        // 僅 mode2(融合)啟用多尺度：legacy SUB(mode1) 維持忠實基準(無多尺度)，新 DIV-voting 才補大顆 Defect。
        if (cfg.enable_multiscale >= 1 && cfg.algo_mode == 2) {
            if (!ms_.allocated || ms_.width_2x != w / 2 || ms_.height_2x != h / 2) {
                freeMultiScaleBuffers(ms_);
                allocateMultiScaleBuffers(ms_, w, h);
            }
            auto detect_scale = [&](const uint8_t* src, uint8_t* bin, int sw, int sh) {
                KernelParams ps = params; ps.width = sw; ps.height = sh;
                launchDivVotingKernel(src, bin, ps, blockDim, stream);
            };
            launchDownsample2x(gpu_mem.getInputPtr(), ms_.d_image_2x, w, h, ms_.width_2x, ms_.height_2x, stream);
            detect_scale(ms_.d_image_2x, ms_.d_binary_2x, ms_.width_2x, ms_.height_2x);
            launchUpscaleBinaryMask2x(ms_.d_binary_2x, gpu_mem.getBinaryPtr(),
                                      ms_.width_2x, ms_.height_2x, w, h, stream);
            if (cfg.enable_multiscale >= 2) {
                launchDownsample4x(gpu_mem.getInputPtr(), ms_.d_image_4x, w, h, ms_.width_4x, ms_.height_4x, stream);
                detect_scale(ms_.d_image_4x, ms_.d_binary_4x, ms_.width_4x, ms_.height_4x);
                launchUpscaleBinaryMask4x(ms_.d_binary_4x, gpu_mem.getBinaryPtr(),
                                          ms_.width_4x, ms_.height_4x, w, h, stream);
            }
        }

        if (prof) { CUDA_CHECK(cudaStreamSynchronize(stream)); tm.detect = std::chrono::duration<double, std::milli>(std::chrono::steady_clock::now() - _t1).count(); }
        auto _t2 = std::chrono::steady_clock::now();
        if (mask_out && sp) {                          // GPU 壓縮：只下載非零像素（索引遞增）
            const size_t n = (size_t)w * h;
            reserve_sparse(n);
            if (false) {
                if (d_sp_idx) cudaFree(d_sp_idx);
                if (d_sp_val) cudaFree(d_sp_val);
                if (d_sp_temp) cudaFree(d_sp_temp);
                CUDA_CHECK(cudaMalloc(&d_sp_idx, n * sizeof(int)));
                CUDA_CHECK(cudaMalloc(&d_sp_val, n));
                sp_temp_bytes = sparse_select_temp_bytes((int)n);
                CUDA_CHECK(cudaMalloc(&d_sp_temp, sp_temp_bytes));
                if (!d_sp_num) CUDA_CHECK(cudaMalloc(&d_sp_num, sizeof(int)));
                sp_cap = n;
            }
            CUDA_CHECK(sparse_select(gpu_mem.getBinaryPtr(), (int)n, d_sp_idx, d_sp_val, d_sp_num,
                                     d_sp_temp, sp_temp_bytes, stream));
            int cnt = 0;
            CUDA_CHECK(cudaMemcpyAsync(&cnt, d_sp_num, sizeof(int), cudaMemcpyDeviceToHost, stream));
            CUDA_CHECK(cudaStreamSynchronize(stream));
            if ((size_t)cnt <= sp->max_px) {
                sp->idx->resize(cnt); sp->val->resize(cnt);
                if (cnt > 0) {
                    CUDA_CHECK(cudaMemcpyAsync(sp->idx->data(), d_sp_idx, (size_t)cnt * sizeof(int), cudaMemcpyDeviceToHost, stream));
                    CUDA_CHECK(cudaMemcpyAsync(sp->val->data(), d_sp_val, (size_t)cnt, cudaMemcpyDeviceToHost, stream));
                }
                *sp->dense = false;
                mask_out->clear();
            } else {                                   // 爆量 → 整張 mask（呼叫端走整張 CCL）
                sp->idx->clear(); sp->val->clear();
                *sp->dense = true;
                mask_out->resize(n);
                CUDA_CHECK(cudaMemcpyAsync(mask_out->data(), gpu_mem.getBinaryPtr(), n, cudaMemcpyDeviceToHost, stream));
            }
            CUDA_CHECK(cudaEventRecord(ev_stop, stream));
            CUDA_CHECK(cudaStreamSynchronize(stream));
            if (prof) tm.select = std::chrono::duration<double, std::milli>(std::chrono::steady_clock::now() - _t2).count();
            float mask_ms = 0;
            CUDA_CHECK(cudaEventElapsedTime(&mask_ms, ev_start, ev_stop));
            result.process_time_ms = (double)mask_ms;
            return result;
        }

        if (mask_out) {
            mask_out->resize((size_t)w * h);
            CUDA_CHECK(cudaMemcpyAsync(mask_out->data(), gpu_mem.getBinaryPtr(), (size_t)w * h,
                                       cudaMemcpyDeviceToHost, stream));
            CUDA_CHECK(cudaEventRecord(ev_stop, stream));
            CUDA_CHECK(cudaStreamSynchronize(stream));
            float mask_ms = 0;
            CUDA_CHECK(cudaEventElapsedTime(&mask_ms, ev_start, ev_stop));
            result.process_time_ms = (double)mask_ms;
            return result;
        }

        // Step 5: CCL
        launchFastCCLKernel(gpu_mem.getBinaryPtr(), gpu_mem.getLabelsPtr(),
                           w, h, blockDim, stream);

        // Step 6: Blob analysis
        // 2026-12-06（舊版對照 B18 / B83，修 code_review I3）：GPU 端不再做任何大小 / 長寬比過濾
        //   （原本寫死 size 1–300、長寬比 > 8 丟 → 大缺陷、刮傷在配方規則前就沒了）；全部交給 CPU apply_blob 依配方做。
        //   配方設了 BlobElongation / BlobFeretElong 才另算形狀特徵（Feret 8 角度 + 周長，約 0.3 ms 級，量測見 commit）。
        CUDA_CHECK(cudaMemsetAsync(gpu_mem.getDefectCountPtr(), 0, sizeof(int), stream));
        const bool shape = cfg.blob_elongation > 0.0f || cfg.blob_feret_elong > 0.0f;
        // n 像素的 blob：伸長比（周長反推）≤ (2n+1)²/n ≈ 4n+4（斜線最差）、Feret 伸長比 ≤ √2·n+1
        // → 面積 ≤ 下列值的 blob 不可能超過門檻、不會被排除，不用算形狀（雜訊 1–2 px 全部略過）
        int shape_min = shape ? 1 << 30 : 0;
        if (cfg.blob_elongation > 0.0f)  shape_min = std::min(shape_min, (int)std::floor((cfg.blob_elongation - 4.0f) / 4.0f));
        if (cfg.blob_feret_elong > 0.0f) shape_min = std::min(shape_min, (int)std::floor((cfg.blob_feret_elong - 1.0f) / 1.415f));
        if (shape_min < 0) shape_min = 0;
        launchFastBlobAnalysis(gpu_mem.getInputPtr(), gpu_mem.getBinaryPtr(),
                              gpu_mem.getLabelsPtr(), gpu_mem.getDefectsPtr(),
                              gpu_mem.getDefectCountPtr(), w, h, MAX_RAW_BLOBS, stream, shape, shape_min);

        CUDA_CHECK(cudaEventRecord(ev_stop, stream));
        CUDA_CHECK(cudaStreamSynchronize(stream));

        // Step 7: AI 過濾（可選；ai_active=false 時跳過，缺陷全數輸出待人工複核）
        if (ai_on && ai_active && ai_classifier) {
            {   // AI 分類器緩衝只有 MAX_DEFECTS 筆 → 原始 blob 多於此先夾住（AI 預設停用）
                int n = 0;
                CUDA_CHECK(cudaMemcpy(&n, gpu_mem.getDefectCountPtr(), sizeof(int), cudaMemcpyDeviceToHost));
                if (n > MAX_DEFECTS) { n = MAX_DEFECTS; CUDA_CHECK(cudaMemcpy(gpu_mem.getDefectCountPtr(), &n, sizeof(int), cudaMemcpyHostToDevice)); }
            }
            ai_classifier->classifyAndFilterGPU(
                gpu_mem.getInputPtr(), gpu_mem.getDefectsPtr(),
                gpu_mem.getDefectCountPtr(), gpu_mem.getFilteredDefectsPtr(),
                gpu_mem.getFilteredCountPtr(), MAX_DEFECTS, w, h, ai_stream);
            CUDA_CHECK(cudaStreamSynchronize(ai_stream));
            result.num_defects = gpu_mem.downloadFilteredDefects(result.defects);
        } else {
            int true_n = 0;
            result.num_defects = gpu_mem.downloadDefects(result.defects, MAX_RAW_BLOBS, &true_n);
            result.raw_blob_count = true_n;
            result.raw_truncated = true_n > MAX_RAW_BLOBS;
        }
        for (const auto& d : result.defects) result.raw_pixels += d.size;
        if (result.raw_blob_count == 0) result.raw_blob_count = result.num_defects;

        float gpu_ms = 0;
        CUDA_CHECK(cudaEventElapsedTime(&gpu_ms, ev_start, ev_stop));
        result.process_time_ms = (double)gpu_ms;

        // Blob analysis 用 atomicAdd append 缺陷，陣列順序隨 thread-race 而異（集合相同、
        // 順序不定）。以 canonical key 排序使輸出 bit-exact 可重現：CCL 收斂後每個連通元件的
        // root `label`（最小像素索引）唯一，作為主鍵即為全序；座標為次鍵以防萬一。
        std::sort(result.defects.begin(), result.defects.end(),
                  [](const DefectInfo& a, const DefectInfo& b) {
                      if (a.label != b.label) return a.label < b.label;
                      if (a.center_y != b.center_y) return a.center_y < b.center_y;
                      if (a.center_x != b.center_x) return a.center_x < b.center_x;
                      return a.size < b.size;
                  });

        for (const auto& d : result.defects) {
            if (d.is_bright) result.num_bright++;
            else result.num_dark++;
        }
        result.pass = (result.num_defects == 0);
        return result;
    }
};

// ============================================================================
// GpuPipeline — public facade
// ============================================================================
GpuPipeline::GpuPipeline(const std::string& ai_model_dir)
    : impl_(new GpuPipelineImpl(ai_model_dir)) {}

GpuPipeline::~GpuPipeline() { delete impl_; }

DetectionResult GpuPipeline::process_frame(const uint8_t* img, int w, int h,
                                           const ZoneConfig& cfg) {
    return impl_->run(img, w, h, cfg);
}

double GpuPipeline::detect_mask(const uint8_t* img, int w, int h, const ZoneConfig& cfg,
                                std::vector<uint8_t>& mask) {
    return impl_->run(img, w, h, cfg, &mask).process_time_ms;
}

GpuPipeline::Timing GpuPipeline::last_timing() const { return impl_->tm; }

uint8_t* GpuPipeline::stage_input(int w, int h) {
    impl_->gpu_mem.allocate(w, h, MAX_DEFECTS);
    return impl_->gpu_mem.hostStage();
}

void GpuPipeline::reserve(int w, int h) {
    impl_->gpu_mem.allocate(w, h, MAX_DEFECTS);          // 一次配到最大尺寸 → 之後較小的 zone 不再重配
    impl_->reserve_sparse((size_t)w * h);
    rowStatReserveHint(w, h);
}

double GpuPipeline::detect_sparse(const uint8_t* img, int w, int h, const ZoneConfig& cfg, size_t max_px,
                                  std::vector<int>& idx, std::vector<uint8_t>& val,
                                  std::vector<uint8_t>& mask, bool& dense) {
    const GpuPipelineImpl::SparseReq req{max_px, &idx, &val, &dense};
    return impl_->run(img, w, h, cfg, &mask, &req).process_time_ms;
}

void GpuPipeline::set_ai_active(bool active) { impl_->ai_active = active; }
bool GpuPipeline::ai_enabled() const { return impl_->ai_on && impl_->ai_active; }
bool GpuPipeline::ai_model_loaded() const { return impl_->ai_on; }
bool GpuPipeline::is_zero_copy() const { return impl_->gpu_mem.isZeroCopy(); }
