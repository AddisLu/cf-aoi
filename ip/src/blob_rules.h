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
 * 效能：合併用格子分區（格寬 = 距離）只比相鄰格，O(n) 級；原本 O(n²) 在 1 萬顆時要秒級（code_review I18）。
 * 全部參數 0 → 原樣返回（不改結果、不破 bit-exact 不變式 #10）。
 */

#include <algorithm>
#include <cmath>
#include <cstdint>
#include <unordered_map>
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

// 舊版 DefectMerge::Merge。items 依嚴重度排好；removed[i] = 已被吸收 / 已當種子（舊版 Filter != NoFilter）。
// 新的合併缺陷附加在 items 尾端（removed = false），不參與本輪。
inline void legacy_merge(std::vector<DefectInfo>& items, std::vector<uint8_t>& removed,
                         int md, int merge_type) {
    const int n = (int)items.size();
    if (md <= 0 || n < 2) return;
    const long long md2 = (long long)md * md;
    auto gx = [](const DefectInfo& d) { return (long long)(int)d.center_x; };   // 舊版 GC 存 int（截斷）
    auto gy = [](const DefectInfo& d) { return (long long)(int)d.center_y; };

    // 格子分區：格寬 = md → 距離 < md 的一定在相鄰 3×3 格
    auto cell = [md](long long v) { return v >= 0 ? v / md : -((-v + md - 1) / md); };
    auto key = [](long long cx, long long cy) { return (cx << 32) ^ (cy & 0xffffffffLL); };
    std::unordered_map<long long, std::vector<int>> grid;
    grid.reserve((size_t)n * 2);
    for (int i = 0; i < n; ++i)
        if (!removed[i]) grid[key(cell(gx(items[i])), cell(gy(items[i])))].push_back(i);

    std::vector<int> hit;
    std::vector<DefectInfo> out;
    for (int i = 0; i < n - 1; ++i) {
        if (removed[i]) continue;
        const DefectInfo& s = items[i];
        const long long sx = gx(s), sy = gy(s), cx = cell(sx), cy = cell(sy);
        hit.clear();
        for (long long dy = -1; dy <= 1; ++dy)
            for (long long dx = -1; dx <= 1; ++dx) {
                auto it = grid.find(key(cx + dx, cy + dy));
                if (it == grid.end()) continue;
                for (int j : it->second) {
                    if (j <= i || removed[j]) continue;
                    const long long ddx = sx - gx(items[j]), ddy = sy - gy(items[j]);
                    if (ddx * ddx + ddy * ddy < md2) hit.push_back(j);
                }
            }
        if (hit.empty()) continue;
        std::sort(hit.begin(), hit.end());   // 依舊版順序（j 由小到大）累加 → 浮點結果決定性

        double w = s.size, wx = (double)gx(s) * s.size, wy = (double)gy(s) * s.size;
        double gl = (double)s.avg_brightness * s.size;
        DefectInfo m = s;
        removed[i] = 1;
        for (int j : hit) {
            const DefectInfo& d = items[j];
            removed[j] = 1;
            w  += d.size;
            wx += (double)gx(d) * d.size;
            wy += (double)gy(d) * d.size;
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
