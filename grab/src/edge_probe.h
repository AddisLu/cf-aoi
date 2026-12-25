#pragma once
// edge_probe.h — 觸發調機：每台相機「GRAB_START 之後第幾行看到玻璃前緣」（2026-12-25）
//
// 用途：Control「觸發調機」頁。GRAB_START 帶 edge_probe=N（張）時，frame_cb 對每台前 N 張算列平均亮度，
// 找第一個亮度躍變 = 玻璃前緣。不存圖、不經 ip；沒帶 edge_probe = 完全不算（生產零成本）。
// 找邊方法與 ip/src/edge_check.cpp 相同（平滑 → 帶間隔差分 → 中值跨越定位），但把各張的剖面接起來找，
// 所以前緣剛好落在兩張交界也找得到，也不限第一張。
// 執行緒：reset() 在取像 thread 啟動前呼叫；on_frame() 各相機 thread 併發、只寫自己那格；to_json() 任何 thread。
// 不碰 state_mtx（frame_cb 不可取 state_mtx，見 main.cpp panel_hash 註解）。

#include <nlohmann/json.hpp>

#include <algorithm>
#include <cmath>
#include <cstdint>
#include <memory>
#include <mutex>
#include <string>
#include <vector>

class EdgeProbe {
public:
    static constexpr int kGap = 8, kColStep = 8, kHalfSmooth = 2;
    static constexpr int kMaxSlices = 30;
    static constexpr int kStripRows = 125;      // 亮度帶一格 = 125 行（約 1 mm）
    static constexpr int kDefaultContrast = 20;

    // slices<=0 → 關閉。cams = (cam_id, ccd_id)
    void reset(int slices, int min_contrast, int64_t start_ms,
               const std::vector<std::pair<uint16_t, std::string>>& cams) {
        std::lock_guard<std::mutex> lk(m_);
        slices_ = std::max(0, std::min(slices, kMaxSlices));
        contrast_ = min_contrast > 0 ? min_contrast : kDefaultContrast;
        start_ms_ = start_ms;
        slots_.clear();
        by_id_.clear();
        if (slices_ == 0) return;
        for (auto& c : cams) {
            auto s = std::make_unique<Slot>();
            s->cam_id = c.first; s->ccd_id = c.second;
            if (c.first >= by_id_.size()) by_id_.resize((size_t)c.first + 1, nullptr);
            by_id_[c.first] = s.get();
            slots_.push_back(std::move(s));
        }
    }

    // frame_cb 用：這張要不要算（slices_ / by_id_ 在取像期間唯讀）
    bool wants(uint16_t cam, uint32_t slice) const {
        return (int)slice < slices_ && cam < by_id_.size() && by_id_[cam];
    }

    void on_frame(uint16_t cam, const uint8_t* img, uint32_t w, uint32_t h) {
        if (cam >= by_id_.size() || !by_id_[cam] || !img || !w || !h) return;
        std::vector<float> rows(h);
        const uint32_t n = (w + kColStep - 1) / kColStep;
        for (uint32_t y = 0; y < h; ++y) {
            const uint8_t* r = img + (size_t)y * w;
            uint32_t sum = 0;
            for (uint32_t x = 0; x < w; x += kColStep) sum += r[x];
            rows[y] = (float)sum / (float)n;
        }
        Slot& s = *by_id_[cam];
        std::lock_guard<std::mutex> lk(s.m);
        const int from = std::max(0, (int)s.prof.size() - 4 * (kGap + kHalfSmooth));   // 接上一張尾端：交界也找得到
        s.prof.insert(s.prof.end(), rows.begin(), rows.end());
        ++s.frames;
        if (s.edge < 0) s.edge = find_first(s.prof, from, contrast_);
    }

    nlohmann::json to_json() {
        std::lock_guard<std::mutex> lk(m_);
        nlohmann::json cams = nlohmann::json::array();
        for (auto& p : slots_) {
            Slot& s = *p;
            std::lock_guard<std::mutex> sl(s.m);
            nlohmann::json strip = nlohmann::json::array();
            const int n = (int)s.prof.size();
            for (int a = 0; a < n; a += kStripRows) strip.push_back((int)std::lround(mean(s.prof, a, std::min(n, a + kStripRows))));
            // 前緣前後各 1 mm 內的亮度（離邊 kGap 行以上，避開過渡帶）
            const double before = s.edge < 0 ? mean(s.prof, 0, n) : mean(s.prof, s.edge - kStripRows, s.edge - kGap);
            const double after  = s.edge < 0 ? before             : mean(s.prof, s.edge + kGap, s.edge + kStripRows);
            cams.push_back({{"cam_id", s.cam_id}, {"ccd_id", s.ccd_id}, {"frames", s.frames}, {"rows", n},
                            {"edge_line", s.edge}, {"before", std::round(before * 10) / 10},
                            {"after", std::round(after * 10) / 10}, {"strip", strip}});
        }
        return {{"slices", slices_}, {"start_ms", start_ms_}, {"min_contrast", contrast_},
                {"strip_rows", kStripRows}, {"cams", cams}};
    }

    // 從 from 行起找第一個前緣；找不到 -1（單元測試直接呼叫）
    static int find_first(const std::vector<float>& p, int from, int contrast) {
        const int n = (int)p.size();
        auto sm = [&](int i) {
            const int a = std::max(0, i - kHalfSmooth), b = std::min(n - 1, i + kHalfSmooth);
            float s = 0;
            for (int j = a; j <= b; ++j) s += p[j];
            return s / (float)(b - a + 1);
        };
        for (int i = std::max(from, kGap); i < n - kGap; ++i) {
            if (std::fabs(sm(i + kGap) - sm(i - kGap)) < (float)contrast) continue;
            const int win = 2 * kGap + 2 * kHalfSmooth + 1;
            const int a = std::max(0, i - win), b = std::min(n - 1, i + win);
            const float lo = sm(a), hi = sm(b), mid = 0.5f * (lo + hi);
            for (int j = a; j <= b; ++j)
                if (hi > lo ? sm(j) >= mid : sm(j) <= mid) return j;
            return i;
        }
        return -1;
    }

private:
    struct Slot {
        std::mutex m;
        uint16_t cam_id = 0;
        std::string ccd_id;
        int frames = 0, edge = -1;
        std::vector<float> prof;
    };
    static double mean(const std::vector<float>& p, int a, int b) {
        a = std::max(0, a); b = std::min((int)p.size(), b);
        if (b <= a) return 0;
        double s = 0;
        for (int i = a; i < b; ++i) s += p[i];
        return s / (b - a);
    }
    std::mutex m_;
    int slices_ = 0, contrast_ = kDefaultContrast;
    int64_t start_ms_ = 0;
    std::vector<std::unique_ptr<Slot>> slots_;
    std::vector<Slot*> by_id_;
};
