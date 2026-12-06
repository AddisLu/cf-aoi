#ifndef CFAOI_BLOB_RULES_H
#define CFAOI_BLOB_RULES_H

/**
 * blob_rules — Step E Blob 形狀排除 / 合併 / 大小過濾（CPU 後處理，決定性，CUDA-free、OpenCV-free）
 *
 * 2026-12-06 依舊版重寫（舊版對照 B18–B23；docs/review/legacy_parity_2026-12-06/B_演算法與配方.md）。
 * 舊版 CudaCore/CoreProcessor.cpp:340-620 + DefectMerge.cpp 的順序與規則：
 *   ① 形狀排除（每顆原始 blob）：Feret 伸長比 > BlobFeretElong、伸長比 > BlobElongation → 排除
 *   ② 亮缺陷之間合併（BlobBrightMergeDistance > 0）→ PointMergeBright
 *   ③ 暗缺陷之間合併（BlobDarkMergeDistance > 0）  → PointMergeDark
 *   ④ 亮暗一起合併（BlobAllMergeDistance > 0）     → PointMergeAll
 *   ⑤ 大小過濾（合併**之後**）：Size > BlobMaxSize 或 < BlobMinSize → 丟
 * 合併（DefectMerge::Merge）：依嚴重度由大到小排序，每顆當種子、只吸收「排在它後面、還沒被吸收」且中心距² < 距離²
 * 的缺陷（**不連鎖**：距離用種子自己的原始中心）；有吸收到才產生一顆新的合併缺陷，原始的移除。
 * 距離參數是整數（舊版 double 轉 int 截斷）；中心距用整數中心（舊版 GC_X 存成 int）。
 *
 * 和舊版刻意不同（寫明）：
 *   - BlobMaxSize = 0 → 不限（舊版 0 會把所有缺陷濾掉；自動調整產出的配方都寫 0）。
 *   - 嚴重度與合併中心的權重：舊版 = Size × CV_Mean（比較圖平均值），新版 DIV / 投票 kernel 不輸出比較值 → 用 Size
 *     （= 合併後真正的面積重心）；同分依 label、中心排序（舊版 ArrayList.Sort 不穩定，同分順序本來就不定）。
 *   - 伸長比：舊版是 MIL M_ELONGATION / M_FERET_ELONGATION；新版用 GPU 算的 4 鄰周長（L+B = P/2、L·B = A 反推長寬）
 *     與 8 角度 Feret 寬度近似（1 像素寬的直線兩者都 = 長度，與 MIL 一致；斜線 / 不規則形狀數值會有小差）。
 *     沒算形狀的 blob（feret_max == 0，例：兩段式 CPU 連通路徑）不做形狀排除。
 *   - 新版的爆量保護不變：GPU 觸頂 / 第一段爆量的 zone 不進這裡（main.cpp），維持判 NG。
 * 效能：先丟「小於 MinSize 且合併距離內沒有鄰居」的點（結果不變）；合併用排序後的格子索引（格寬 = 距離）只比相鄰格。
 *       原本 O(n²) 在 1 萬顆時要秒級（code_review I18）；第一版 unordered_map 在 spark-03 每張多 15 ms。
 * 全部參數 0 → 原樣返回（不改結果、不破 bit-exact 不變式 #10）。
 */

#include <algorithm>
#include <cmath>
#include <cstdint>
#include <vector>

#include "gpu/defect_info.h"

namespace defect_rules {

struct BlobParams {
    int   min_size = 0;          // BlobMinSize（0 = 不限）
    int   max_size = 0;          // BlobMaxSize（0 = 不限；舊版 0 = 全濾，刻意不同）
    int   all_merge = 0;         // BlobAllMergeDistance
    int   bright_merge = 0;      // BlobBrightMergeDistance
    int   dark_merge = 0;        // BlobDarkMergeDistance
    float elongation = 0.0f;     // BlobElongation（0 = 關）
    float feret_elong = 0.0f;    // BlobFeretElong（0 = 關）
    bool  no_prefilter = false;  // 只給 blob_verify 比對「有 / 無預篩結果相同」用
    bool any() const {
        return min_size > 0 || max_size > 0 || all_merge > 0 || bright_merge > 0 || dark_merge > 0 ||
               elongation > 0.0f || feret_elong > 0.0f;
    }
};

// 由 ZoneConfig（或任何有同名欄位的型別）取參數
template <class Z>
inline BlobParams blob_params_of(const Z& z) {
    BlobParams p;
    p.min_size = z.blob_min_size;
    p.max_size = z.blob_max_size;
    p.all_merge = z.blob_merge_distance;
    p.bright_merge = z.blob_bright_merge_distance;
    p.dark_merge = z.blob_dark_merge_distance;
    p.elongation = z.blob_elongation;
    p.feret_elong = z.blob_feret_elong;
    return p;
}

// 伸長比（MIL M_ELONGATION = 長 / 寬）：以矩形近似由面積 A 與周長 P 反推 L+B = P/2、L·B = A。
// 1×n 直線：P = 2n+2 → L = n、B = 1 → n；正方形 → 1。沒算周長 → 0。
inline double blob_elongation_of(const DefectInfo& d) {
    if (d.perimeter <= 0 || d.size <= 0) return 0.0;
    const double hp = 0.5 * d.perimeter, a = d.size;
    double disc = hp * hp - 4.0 * a;
    if (disc < 0.0) disc = 0.0;
    const double s = std::sqrt(disc);
    const double L = 0.5 * (hp + s), B = 0.5 * (hp - s);
    return B > 0.0 ? L / B : 1.0e9;
}

// Feret 伸長比（MIL M_FERET_ELONGATION = 最大 / 最小 Feret 寬）。沒算 → 0。
inline double blob_feret_elong_of(const DefectInfo& d) {
    if (!(d.feret_max > 0.0f) || !(d.feret_min > 0.0f)) return 0.0;
    return (double)d.feret_max / (double)d.feret_min;
}

namespace detail {

// 嚴重度由大到小；同分依 label → 中心（決定性）
inline bool severity_before(const DefectInfo& a, const DefectInfo& b) {
    if (a.size != b.size) return a.size > b.size;
    if (a.label != b.label) return a.label < b.label;
    if (a.center_y != b.center_y) return a.center_y < b.center_y;
    return a.center_x < b.center_x;
}

// 格子索引：元素依 (cellY, cellX, 原序號) 排序成一個陣列，再用平面開放定址雜湊表記每格的起點與個數
// → 查一格 O(1)，不配置 per-cell 容器（ARM 上 unordered_map<vector> 很慢：第一版在 spark-03 每張多 15 ms）。
struct CellIndex {
    struct E { long long cy, cx; int i; };
    struct Slot { long long cy, cx; int start, count; };
    std::vector<E> e;
    std::vector<Slot> tab;
    size_t mask = 0;
    static long long cell_of(long long v, long long m) { return v >= 0 ? v / m : -((-v + m - 1) / m); }
    static size_t hash(long long cy, long long cx) {
        unsigned long long h = (unsigned long long)cy * 0x9E3779B97F4A7C15ULL ^ ((unsigned long long)cx + 0x632BE59BD9B4E019ULL) * 0xC2B2AE3D27D4EB4FULL;
        return (size_t)(h ^ (h >> 29));
    }
    template <class GX, class GY, class Alive>
    void build(int n, long long m, GX gx, GY gy, Alive alive) {
        e.clear();
        e.reserve(n);
        for (int i = 0; i < n; ++i)
            if (alive(i)) e.push_back({cell_of(gy(i), m), cell_of(gx(i), m), i});
        std::sort(e.begin(), e.end(), [](const E& a, const E& b) {
            if (a.cy != b.cy) return a.cy < b.cy;
            if (a.cx != b.cx) return a.cx < b.cx;
            return a.i < b.i;
        });
        size_t cap = 16;
        while (cap < e.size() * 2 + 2) cap <<= 1;
        mask = cap - 1;
        tab.assign(cap, Slot{0, 0, -1, 0});
        for (size_t k = 0; k < e.size();) {
            size_t k2 = k;
            while (k2 < e.size() && e[k2].cy == e[k].cy && e[k2].cx == e[k].cx) ++k2;
            size_t h = hash(e[k].cy, e[k].cx) & mask;
            while (tab[h].start >= 0) h = (h + 1) & mask;
            tab[h] = Slot{e[k].cy, e[k].cx, (int)k, (int)(k2 - k)};
            k = k2;
        }
    }
    // 對 (cy, cx) 格內每個元素（依原序號由小到大）呼叫 f(i)
    template <class F>
    void for_cell(long long cy, long long cx, F f) const {
        size_t h = hash(cy, cx) & mask;
        while (tab[h].start >= 0) {
            if (tab[h].cy == cy && tab[h].cx == cx) {
                for (int k = tab[h].start, end = tab[h].start + tab[h].count; k < end; ++k) f(e[k].i);
                return;
            }
            h = (h + 1) & mask;
        }
    }
};

inline long long gx_of(const DefectInfo& d) { return (long long)(int)d.center_x; }   // 舊版 GC 存 int（截斷）
inline long long gy_of(const DefectInfo& d) { return (long long)(int)d.center_y; }

// 舊版 DefectMerge::Merge。items 依嚴重度排好；removed[i] = 已被吸收 / 已當種子（舊版 Filter != NoFilter）。
// 新的合併缺陷附加在 items 尾端（removed = false），不參與本輪。
inline void legacy_merge(std::vector<DefectInfo>& items, std::vector<uint8_t>& removed,
                         int md, int merge_type) {
    const int n = (int)items.size();
    if (md <= 0 || n < 2) return;
    const long long md2 = (long long)md * md;
    CellIndex idx;
    idx.build(n, md, [&](int i) { return gx_of(items[i]); }, [&](int i) { return gy_of(items[i]); },
              [&](int i) { return !removed[i]; });

    std::vector<int> hit;
    std::vector<DefectInfo> out;
    for (int i = 0; i < n - 1; ++i) {
        if (removed[i]) continue;
        const DefectInfo& s = items[i];
        const long long sx = gx_of(s), sy = gy_of(s);
        const long long cx = CellIndex::cell_of(sx, md), cy = CellIndex::cell_of(sy, md);
        hit.clear();
        for (long long dy = -1; dy <= 1; ++dy)
            for (long long dx = -1; dx <= 1; ++dx)
                idx.for_cell(cy + dy, cx + dx, [&](int j) {
                    if (j <= i || removed[j]) return;
                    const long long ddx = sx - gx_of(items[j]), ddy = sy - gy_of(items[j]);
                    if (ddx * ddx + ddy * ddy < md2) hit.push_back(j);
                });
        if (hit.empty()) continue;
        std::sort(hit.begin(), hit.end());   // 依舊版順序（j 由小到大）累加 → 浮點結果決定性

        double w = s.size, wx = (double)sx * s.size, wy = (double)sy * s.size;
        double gl = (double)s.avg_brightness * s.size;
        DefectInfo m = s;
        removed[i] = 1;
        for (int j : hit) {
            const DefectInfo& d = items[j];
            removed[j] = 1;
            w  += d.size;
            wx += (double)gx_of(d) * d.size;
            wy += (double)gy_of(d) * d.size;
            gl += (double)d.avg_brightness * d.size;
            m.size += d.size;
            m.min_x = std::min(m.min_x, d.min_x); m.max_x = std::max(m.max_x, d.max_x);
            m.min_y = std::min(m.min_y, d.min_y); m.max_y = std::max(m.max_y, d.max_y);
        }
        // 舊版 Convert.ToInt32(Math.Round(...))：銀行家捨入（預設捨入模式 nearbyint = 四捨六入五成雙）
        m.center_x = (float)std::nearbyint(wx / w);
        m.center_y = (float)std::nearbyint(wy / w);
        m.avg_brightness = (float)(gl / m.size);
        m.merge_type = merge_type;
        m.feret_max = 0.0f; m.feret_min = 0.0f; m.perimeter = 0;
        if (merge_type == 1) m.is_bright = 1;
        else if (merge_type == 2) m.is_bright = 0;   // 全部合併沿用種子的亮 / 暗（計數用）
        out.push_back(m);
    }
    for (auto& m : out) { items.push_back(m); removed.push_back(0); }
}

// 預篩（結果完全不變的加速）：size < MinSize、而且在「最大合併距離」內沒有任何其他缺陷的點，
// 不會當種子吸收別人、也不會被吸收（距離條件不成立）→ 最後一定被大小過濾丟掉 → 先丟。
// 實測：GPU 不再預濾後一張常有數千顆 1–2 px 雜訊，原本全部進合併（spark-03 每張多 15 ms）。
inline void drop_isolated_small(std::vector<DefectInfo>& v, int min_size, int md_max) {
    if (min_size <= 0 || v.empty()) return;
    if (md_max <= 0) {   // 不合併 → 小的直接丟
        v.erase(std::remove_if(v.begin(), v.end(), [&](const DefectInfo& d) { return d.size < min_size; }), v.end());
        return;
    }
    const int n = (int)v.size();
    if (md_max == 1) {
        // 距離 1（舊版預設）：中心距² < 1 ⇔ 整數中心完全相同 → 排序後看前後是否同鍵即可
        std::vector<std::pair<long long, int>> k(n);
        for (int i = 0; i < n; ++i) k[i] = {(gy_of(v[i]) << 32) ^ (gx_of(v[i]) & 0xffffffffLL), i};
        std::sort(k.begin(), k.end());
        std::vector<uint8_t> keep(n, 1);
        for (int t = 0; t < n; ++t) {
            const int i = k[t].second;
            if (v[i].size >= min_size) continue;
            const bool dup = (t > 0 && k[t - 1].first == k[t].first) || (t + 1 < n && k[t + 1].first == k[t].first);
            if (!dup) keep[i] = 0;
        }
        std::vector<DefectInfo> out;
        out.reserve(n);
        for (int i = 0; i < n; ++i) if (keep[i]) out.push_back(v[i]);
        v = std::move(out);
        return;
    }
    const long long md2 = (long long)md_max * md_max;
    CellIndex idx;
    idx.build(n, md_max, [&](int i) { return gx_of(v[i]); }, [&](int i) { return gy_of(v[i]); }, [](int) { return true; });
    std::vector<uint8_t> keep(n, 1);
    for (int i = 0; i < n; ++i) {
        if (v[i].size >= min_size) continue;
        const long long sx = gx_of(v[i]), sy = gy_of(v[i]);
        const long long cx = CellIndex::cell_of(sx, md_max), cy = CellIndex::cell_of(sy, md_max);
        bool near = false;
        for (long long dy = -1; dy <= 1 && !near; ++dy)
            for (long long dx = -1; dx <= 1 && !near; ++dx)
                idx.for_cell(cy + dy, cx + dx, [&](int j) {
                    if (near || j == i) return;
                    const long long ddx = sx - gx_of(v[j]), ddy = sy - gy_of(v[j]);
                    if (ddx * ddx + ddy * ddy < md2) near = true;
                });
        if (!near) keep[i] = 0;
    }
    std::vector<DefectInfo> out;
    out.reserve(n);
    for (int i = 0; i < n; ++i) if (keep[i]) out.push_back(v[i]);
    v = std::move(out);
}

inline void sort_alive(std::vector<DefectInfo>& items, std::vector<uint8_t>& removed) {
    std::vector<DefectInfo> alive;
    alive.reserve(items.size());
    for (size_t i = 0; i < items.size(); ++i) if (!removed[i]) alive.push_back(items[i]);
    std::sort(alive.begin(), alive.end(), severity_before);
    items = std::move(alive);
    removed.assign(items.size(), 0);
}

}  // namespace detail

// 就地處理 defects（缺陷 center 為 ROI-local；輸入已 canonical 排序）。輸出依 canonical key（label → 中心 → size）排序。
inline void apply_blob(std::vector<DefectInfo>& defects, const BlobParams& p) {
    if (!p.any() || defects.empty()) return;

    // ① 形狀排除（舊版 MblobSelect M_EXCLUDE M_GREATER，在合併前對每顆原始 blob）
    std::vector<DefectInfo> bright, dark;
    bright.reserve(defects.size()); dark.reserve(defects.size());
    for (const auto& d : defects) {
        if (p.feret_elong > 0.0f) { double e = blob_feret_elong_of(d); if (e > 0.0 && e > p.feret_elong) continue; }
        if (p.elongation  > 0.0f) { double e = blob_elongation_of(d);  if (e > 0.0 && e > p.elongation)  continue; }
        (d.is_bright ? bright : dark).push_back(d);
    }

    // 預篩孤立小點（結果不變）。半徑要涵蓋「先亮 / 暗合併、再全部合併」：合併後的中心在種子 md_b / md_d 內
    // （加權平均落在成員範圍內，再加四捨五入 1 px），全部合併再比 md_all → 半徑 = md_all + max(md_b, md_d) + 1。
    // 全部合併跨類型 → 亮暗一起找鄰居。
    if (p.min_size > 0 && !p.no_prefilter) {
        const int md_bd = std::max(p.bright_merge, p.dark_merge);
        if (p.all_merge > 0) {
            const int r = std::max(md_bd, p.all_merge + (md_bd > 0 ? md_bd + 1 : 0));
            std::vector<DefectInfo> both = bright;
            both.insert(both.end(), dark.begin(), dark.end());
            detail::drop_isolated_small(both, p.min_size, r);
            bright.clear(); dark.clear();
            for (auto& d : both) (d.is_bright ? bright : dark).push_back(d);
        } else {
            detail::drop_isolated_small(bright, p.min_size, p.bright_merge);
            detail::drop_isolated_small(dark, p.min_size, p.dark_merge);
        }
    }

    // ② 亮合併、③ 暗合併
    std::vector<uint8_t> rb(bright.size(), 0), rd(dark.size(), 0);
    if (p.bright_merge > 0) {
        std::sort(bright.begin(), bright.end(), detail::severity_before);
        detail::legacy_merge(bright, rb, p.bright_merge, 1);
    }
    if (p.dark_merge > 0) {
        std::sort(dark.begin(), dark.end(), detail::severity_before);
        detail::legacy_merge(dark, rd, p.dark_merge, 2);
    }

    // ④ 全部合併（亮暗一起，依嚴重度重排）
    std::vector<DefectInfo> all;
    std::vector<uint8_t> ra;
    all.reserve(bright.size() + dark.size());
    for (size_t i = 0; i < bright.size(); ++i) { all.push_back(bright[i]); ra.push_back(rb[i]); }
    for (size_t i = 0; i < dark.size(); ++i)   { all.push_back(dark[i]);   ra.push_back(rd[i]); }
    detail::sort_alive(all, ra);
    if (p.all_merge > 0) detail::legacy_merge(all, ra, p.all_merge, 3);

    // ⑤ 大小過濾（合併之後）
    std::vector<DefectInfo> kept;
    kept.reserve(all.size());
    for (size_t i = 0; i < all.size(); ++i) {
        if (ra[i]) continue;
        const DefectInfo& d = all[i];
        if (p.max_size > 0 && d.size > p.max_size) continue;
        if (p.min_size > 0 && d.size < p.min_size) continue;
        kept.push_back(d);
    }
    std::sort(kept.begin(), kept.end(), [](const DefectInfo& a, const DefectInfo& b) {
        if (a.label != b.label) return a.label < b.label;
        if (a.center_y != b.center_y) return a.center_y < b.center_y;
        if (a.center_x != b.center_x) return a.center_x < b.center_x;
        return a.size < b.size;
    });
    defects = std::move(kept);
}

}  // namespace defect_rules

#endif  // CFAOI_BLOB_RULES_H
