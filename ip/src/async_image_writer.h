#ifndef CFAOI_ASYNC_IMAGE_WRITER_H
#define CFAOI_ASYNC_IMAGE_WRITER_H

/**
 * ============================================================================
 * AsyncImageWriter — 缺陷小圖 / IOI 興趣區圖背景寫檔（rdma-process 生產路徑）
 * ============================================================================
 *
 * 問題（2026-12-04 spark-03 CFAOI_PROF 實測，22 台 × 31 張 compute 配方）：
 *   主迴圈每張 avg 68 ms，其中 process_image 7.8 ms、ResultSaver::save 60.4 ms，
 *   save 裡 60.1 ms 是同步寫 IOI PNG（一張 IOI 常是 2766×5000 以上，PNG L1 ~100 ms/張，max 341 ms）。
 *
 * 作法（比照 OverlayWriter）：
 *   - 主迴圈只交出 (檔名, cv::Mat)：缺陷小圖本來就 clone（100×100，很小）；
 *     IOI 用 adopt_frame() 把整塊 payload move 進來（**零拷貝**），IOI 只是指向它的 ROI view，
 *     該幀所有工作寫完 → buffer 交還 FrameQueue 池（同 overlay）。
 *   - N 條 nice 10 背景緒寫檔；PNG 參數與同步路徑相同 → 檔案內容逐 byte 相同（寫檔順序不保證）。
 *   - **有上限**：持有位元組（幀 buffer + 小圖）超過 max_bytes 時：
 *       預設等待（主迴圈阻塞到有空位，不丟檔；等待次數 / 累計 / 最大 ms 進統計，單次 > 1 s 記 incident）
 *       drop_when_full=true → 不等、該檔略過（記 dropped + incident save_drop）。
 * ============================================================================
 */

#include <atomic>
#include <condition_variable>
#include <cstdint>
#include <deque>
#include <functional>
#include <memory>
#include <mutex>
#include <string>
#include <thread>
#include <vector>

#include <opencv2/core.hpp>

class AsyncImageWriter {
public:
    using ReturnBuf = std::function<void(std::vector<uint8_t>&&)>;

    struct Stats {
        uint64_t submitted = 0;     // 交給背景的檔數
        uint64_t written   = 0;     // 寫成功
        uint64_t failed    = 0;     // imwrite 失敗
        uint64_t dropped   = 0;     // 滿了略過（drop_when_full）
        uint64_t frames    = 0;     // adopt 的幀數（IOI 零拷貝）
        uint64_t waits     = 0;     // 滿了等待的次數（預設模式）
        double   wait_ms   = 0.0;   // 累計等待
        double   wait_max_ms = 0.0;
        unsigned queued    = 0;     // 目前排隊 + 寫入中的檔數
        unsigned peak      = 0;     // 檔數峰值
        double   bytes_mb  = 0.0;   // 目前持有
        double   peak_mb   = 0.0;   // 持有峰值
        double   avg_ms    = 0.0;   // 每檔寫入平均
        double   max_ms    = 0.0;
    };

    AsyncImageWriter(unsigned threads, size_t max_bytes, bool drop_when_full, ReturnBuf ret);
    ~AsyncImageWriter();

    // 整塊幀 buffer 交給 writer（move，呼叫端 buf 變空）；回傳的 keep 存活期間 buffer 有效，
    // 最後一個持有者（keep 本身或背景工作）放手時交還池子。滿了：等待（或 drop 模式回 nullptr，buf 不動）。
    std::shared_ptr<std::vector<uint8_t>> adopt_frame(std::vector<uint8_t>& buf);

    // 排入一個寫檔：img 若是 keep 所指 buffer 的 view，傳 keep 讓 buffer 活到寫完（不另計位元組）；
    // keep 為空 → img 視為自有（呼叫端已 clone），計入位元組。回 false = drop 模式滿了、已略過。
    bool submit(std::string path, cv::Mat img, std::vector<int> params,
                std::shared_ptr<std::vector<uint8_t>> keep = nullptr);

    // 等全部寫完（不停止）。
    void flush();
    // 寫完排隊中的再結束（冪等）。
    void stop();

    Stats stats() const;
    bool drop_when_full() const { return drop_; }

private:
    struct Job {
        std::string path;
        cv::Mat img;
        std::vector<int> params;
        std::shared_ptr<std::vector<uint8_t>> keep;
        size_t own_bytes = 0;
    };
    void worker();
    bool reserve_locked(std::unique_lock<std::mutex>& lk, size_t bytes, const char* what);
    void release(size_t bytes);

    const size_t max_bytes_;
    const bool drop_;
    ReturnBuf ret_;
    mutable std::mutex mtx_;
    std::condition_variable cv_;       // 工作進來
    std::condition_variable cv_room_;  // 有空位 / 全部寫完
    std::deque<Job> q_;
    bool stopping_ = false;
    unsigned busy_ = 0;                // 排隊 + 寫入中
    size_t bytes_ = 0;
    Stats st_;
    double sum_ms_ = 0.0;
    std::vector<std::thread> pool_;
};

#endif // CFAOI_ASYNC_IMAGE_WRITER_H
