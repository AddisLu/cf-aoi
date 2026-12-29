#ifndef CFAOI_SOURCE_SAVE_GUARD_H
#define CFAOI_SOURCE_SAVE_GUARD_H

/**
 * SourceSaveGuard — 存原圖的自動停止（2026-12-29）
 *
 * 2026-12-28 FAB 實況：上位輪詢、玻璃來回走，約 53.5 秒一趟；29 台一趟 68.9 GB，37 台 87.9 GB。
 * 存圖忘了關 → 約半小時塞滿 Spark，而自動清理不刪當天的檔。當天是手動把資料夾設唯讀才停下來。
 *
 * 規則（以「趟」為單位決定，不會只存半趟）：
 *   ① 存滿 max_passes 趟就停（0 = 不限）；② 存完這一趟會讓剩餘空間低於 min_free 就不開始存；
 *   ③ 存到一半真的低於 min_free → 立刻停（別的程式也在用硬碟時）。
 * 一趟 = 一次 GRAB_START。**不能用 panelId 分**：它只在 LOAD_RECIPE 時換，來回掃的每一趟都一樣 →
 * 看 sliceIndex：同一支相機的張數變小 = 新的一趟（與 tools/node_agent/cfaoi_images.py 相同）。
 * token 換了才重新計數：上位每片重送 LOAD_RECIPE 時不會一直歸零。
 */
#include <sys/statvfs.h>

#include <cstdint>
#include <map>
#include <mutex>
#include <string>

struct SourceSaveStatus { bool on = false; int passes = 0; int limit = 0; std::string stopped; };

class SourceSaveGuard {
public:
    static constexpr double kMinFreePct = 15.0;   // 與自動清理的水位 85% 相同

    explicit SourceSaveGuard(std::string dir) : dir_(std::move(dir)) {}
    virtual ~SourceSaveGuard() = default;

    /// 這一張要不要存。每張都要問（未開存圖也要），才分得出趟次。
    bool allow(bool on, const std::string& token, int max_passes,
               uint32_t panel, uint32_t cam, uint32_t slice, uint32_t total, uint64_t bytes) {
        std::lock_guard<std::mutex> lk(mtx_);
        if (!on) { st_ = {}; token_.clear(); saving_ = started_ = false; last_.clear(); pass_bytes_ = prev_bytes_ = 0; return false; }
        if (!st_.on || token != token_) {
            st_ = {}; st_.on = true; token_ = token;
            saving_ = started_ = false; last_.clear(); pass_bytes_ = prev_bytes_ = 0;
        }
        st_.limit = max_passes;
        const auto it = last_.find(cam);
        const bool fresh = !started_ || panel != panel_ ||
                           (it != last_.end() && (slice < it->second || total == 1));
        uint64_t total_b = 0, avail_b = 0;
        const bool known = disk(total_b, avail_b);
        const uint64_t floor_b = (uint64_t)(total_b * (kMinFreePct / 100.0));
        if (fresh) {
            if (saving_) prev_bytes_ = pass_bytes_;
            started_ = true; panel_ = panel; last_.clear(); pass_bytes_ = 0;
            saving_ = false;
            if (st_.stopped.empty()) {
                if (max_passes > 0 && st_.passes >= max_passes) st_.stopped = "limit";
                else if (known && avail_b < floor_b + prev_bytes_ + bytes) st_.stopped = "disk";
                else { saving_ = true; ++st_.passes; }
            }
        }
        last_[cam] = slice;
        if (saving_ && known && avail_b < floor_b + bytes) { saving_ = false; st_.stopped = "disk"; }
        if (saving_) pass_bytes_ += bytes;
        return saving_;
    }

    SourceSaveStatus status() const { std::lock_guard<std::mutex> lk(mtx_); return st_; }

protected:
    /// 讀不到（資料夾不存在）→ false：不擋存圖，寫檔失敗另有訊息。
    virtual bool disk(uint64_t& total, uint64_t& avail) const {
        struct statvfs v{};
        if (statvfs(dir_.c_str(), &v) != 0) return false;
        total = (uint64_t)v.f_blocks * v.f_frsize; avail = (uint64_t)v.f_bavail * v.f_frsize;
        return true;
    }

private:
    std::string dir_, token_;
    mutable std::mutex mtx_;
    SourceSaveStatus st_;
    bool started_ = false, saving_ = false;
    uint32_t panel_ = 0;
    std::map<uint32_t, uint32_t> last_;
    uint64_t pass_bytes_ = 0, prev_bytes_ = 0;
};

#endif // CFAOI_SOURCE_SAVE_GUARD_H
