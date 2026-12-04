#include "async_image_writer.h"

#include <chrono>
#include <cstdio>
#include <sys/resource.h>
#include <sys/syscall.h>
#include <unistd.h>

#include <opencv2/imgcodecs.hpp>

#include "diag/flight_recorder.h"

AsyncImageWriter::AsyncImageWriter(unsigned threads, size_t max_bytes, bool drop_when_full, ReturnBuf ret)
    : max_bytes_(max_bytes > 0 ? max_bytes : 1), drop_(drop_when_full), ret_(std::move(ret)) {
    if (threads == 0) threads = 1;
    for (unsigned i = 0; i < threads; ++i) pool_.emplace_back(&AsyncImageWriter::worker, this);
}

AsyncImageWriter::~AsyncImageWriter() { stop(); }

// 持 mtx_ 呼叫。滿了：drop 模式回 false；否則等到有空位。
// 只在「還有排隊/寫入中的工作」時才等（busy_>0）——沒有工作在跑就不會有人釋放，
// 此時直接超額放行，避免呼叫端自己持有的幀 buffer 把自己卡死。
bool AsyncImageWriter::reserve_locked(std::unique_lock<std::mutex>& lk, size_t bytes, const char* what) {
    if (bytes_ + bytes > max_bytes_ && busy_ > 0) {
        if (drop_ || stopping_) { ++st_.dropped; return false; }
        const auto t0 = std::chrono::steady_clock::now();
        cv_room_.wait(lk, [&] { return stopping_ || busy_ == 0 || bytes_ + bytes <= max_bytes_; });
        const double ms = std::chrono::duration<double, std::milli>(std::chrono::steady_clock::now() - t0).count();
        ++st_.waits;
        st_.wait_ms += ms;
        if (ms > st_.wait_max_ms) st_.wait_max_ms = ms;
        if (ms > 1000.0) {
            const std::string msg = std::string("背景存圖佇列滿，主迴圈等待 ") + std::to_string((int)ms) +
                                    " ms（" + what + "；持有 " + std::to_string(bytes_ >> 20) + " MB / 上限 " +
                                    std::to_string(max_bytes_ >> 20) + " MB）";
            lk.unlock();
            fprintf(stderr, "[save-writer] ⚠ %s\n", msg.c_str());
            FR_RECORD_INCIDENT("save_backpressure", msg);
            lk.lock();
        }
    }
    bytes_ += bytes;
    const double mb = (double)bytes_ / (1 << 20);
    if (mb > st_.peak_mb) st_.peak_mb = mb;
    return true;
}

void AsyncImageWriter::release(size_t bytes) {
    {
        std::lock_guard<std::mutex> lk(mtx_);
        bytes_ -= bytes;
    }
    cv_room_.notify_all();
}

std::shared_ptr<std::vector<uint8_t>> AsyncImageWriter::adopt_frame(std::vector<uint8_t>& buf) {
    const size_t n = buf.capacity();
    {
        std::unique_lock<std::mutex> lk(mtx_);
        if (!reserve_locked(lk, n, "IOI 幀")) return nullptr;
        ++st_.frames;
    }
    auto* owned = new std::vector<uint8_t>(std::move(buf));
    buf = {};
    // 最後一個持有者放手 → 釋放額度、buffer 交還池子（任何緒都可能執行，不得持 mtx_）
    return std::shared_ptr<std::vector<uint8_t>>(owned, [this, n](std::vector<uint8_t>* p) {
        if (ret_) ret_(std::move(*p));
        delete p;
        release(n);
    });
}

bool AsyncImageWriter::submit(std::string path, cv::Mat img, std::vector<int> params,
                              std::shared_ptr<std::vector<uint8_t>> keep) {
    const size_t own = keep ? 0 : img.total() * img.elemSize();
    {
        std::unique_lock<std::mutex> lk(mtx_);
        if (!reserve_locked(lk, own, "缺陷小圖")) {
            lk.unlock();
            fprintf(stderr, "[save-writer] ⚠ 佇列滿 → 略過 %s\n", path.c_str());
            FR_RECORD_INCIDENT("save_drop", "背景存圖佇列滿 → 略過 " + path);
            return false;
        }
        ++busy_;
        if (busy_ > st_.peak) st_.peak = busy_;
        ++st_.submitted;
        q_.push_back(Job{std::move(path), std::move(img), std::move(params), std::move(keep), own});
    }
    cv_.notify_one();
    return true;
}

void AsyncImageWriter::worker() {
    setpriority(PRIO_PROCESS, (id_t)syscall(SYS_gettid), 10);   // 同 OverlayWriter：讓檢測/收包先跑
    for (;;) {
        Job job;
        {
            std::unique_lock<std::mutex> lk(mtx_);
            cv_.wait(lk, [&] { return stopping_ || !q_.empty(); });
            if (q_.empty()) return;   // stopping 且已清空
            job = std::move(q_.front());
            q_.pop_front();
        }
        const auto t0 = std::chrono::steady_clock::now();
        bool ok = false;
        try { ok = cv::imwrite(job.path, job.img, job.params); } catch (const cv::Exception&) { ok = false; }
        const double ms = std::chrono::duration<double, std::milli>(std::chrono::steady_clock::now() - t0).count();
        if (!ok) fprintf(stderr, "[save-writer] ⚠ 寫檔失敗：%s\n", job.path.c_str());
        const size_t own = job.own_bytes;
        job = Job{};   // 在鎖外放掉 img / keep（keep 可能是最後持有者 → deleter 會取 mtx_）
        {
            std::lock_guard<std::mutex> lk(mtx_);
            --busy_;
            bytes_ -= own;
            if (ok) ++st_.written; else ++st_.failed;
            sum_ms_ += ms;
            if (ms > st_.max_ms) st_.max_ms = ms;
        }
        cv_room_.notify_all();
    }
}

void AsyncImageWriter::flush() {
    std::unique_lock<std::mutex> lk(mtx_);
    cv_room_.wait(lk, [&] { return busy_ == 0; });
}

void AsyncImageWriter::stop() {
    {
        std::lock_guard<std::mutex> lk(mtx_);
        if (stopping_ && pool_.empty()) return;
        stopping_ = true;
    }
    cv_.notify_all();
    cv_room_.notify_all();
    for (auto& t : pool_) if (t.joinable()) t.join();
    pool_.clear();
}

AsyncImageWriter::Stats AsyncImageWriter::stats() const {
    std::lock_guard<std::mutex> lk(mtx_);
    Stats s = st_;
    s.queued = busy_;
    s.bytes_mb = (double)bytes_ / (1 << 20);
    const uint64_t n = st_.written + st_.failed;
    s.avg_ms = n ? sum_ms_ / (double)n : 0.0;
    return s;
}
