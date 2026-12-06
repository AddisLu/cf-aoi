// ============================================================================
// rowstat_edge.h — RowStat 動態 ROI：每張、每 64 列一段，找出實際的晶片圖樣邊（2026-12-06）
//
// 為什麼：L8A 實測面板是歪的（TGT_G IP01 晶片左邊 18 張漂 95 px）、單張內還有 ~15 px 蛇行，
//   固定配方 ROI 對不準；晶片邊的結構是「空白 → 一欄形狀不同的 dummy 像素 → 正常圖樣」，
//   dummy 欄水平方向沒有同類鄰點。舊做法（kernel 逐像素猜是不是邊、改單側取樣）在亮度漸變處猜錯 → 整條誤報。
// 做法：GPU 先算每段每欄的「週期中斷量」
//     Ein(x)  = 同列 |f(x) − f(x 往內一個週期)|、Eout(x) = 同列 |f(x) − f(x 往外一個週期)|（8 列一組取平均、再取 8 組的中位數）
//   轉換區 [t0, t1]（外 → 內；含 dummy 欄）：Ein 高的範圍 = [t0 往外一個週期, t1]、Eout 高的範圍 = [t0, t1 往內一個週期]
//   → 內緣 t1 = Ein 高區的內端、外緣 t0 = Eout 高區的外端。
//   判定是真的邊：中斷幅度 ≥ 亮度的 12%（縱向暗帶 / 亮帶只有幾 %）、兩個方向的高區都至少約一個週期長、
//   一半以上的段找得到、各段位置連續（只隨蛇行慢慢移）。配方分段（外面仍是同一片圖樣）不會被當成邊。
// 這個檔不依賴 CUDA / OpenCV（DownGrab 可用 g++ 單獨測；對應的 Python 原型：tools/eval/edge_dyn_proto.py）。
// ============================================================================
#pragma once
#include <algorithm>
#include <cmath>
#include <utility>
#include <vector>

namespace rs_edge {

constexpr int BAND = 64;      // 每段列數（kernel 用 y >> 6）
constexpr int SUB = 8;        // 每段再分成 8 列一組
constexpr int GUARD = 2;      // 轉換區兩側各多留 2 欄不當鄰點
constexpr int OUT_MARGIN = 89;   // 往 zone 邊界外找的範圍（px）
constexpr int IN_PITCHES = 14;   // 往 zone 邊界內找的範圍（週期數；TGT_PS 的晶片邊轉換區 200 px 以上，原本 6 個週期找不到）

// 中位數（偶數個取中間兩個的平均）。會改動 v 的順序（nth_element，O(n)）。
inline double median_inplace(std::vector<double>& v)
{
    const size_t n = v.size();
    if (n == 0) return 0.0;
    std::nth_element(v.begin(), v.begin() + n / 2, v.end());
    const double hi = v[n / 2];
    if (n % 2) return hi;
    return 0.5 * (*std::max_element(v.begin(), v.begin() + n / 2) + hi);
}
inline double median_of(std::vector<double> v) { return median_inplace(v); }

// 搜尋視窗 [x0, x1)（子圖座標）。bx = zone 邊界（左：act_x0、右：act_x1）；pn = 週期取整 + 1。回傳 false = 視窗太小。
inline bool window(int width, int bx, int pn, bool left, int& x0, int& x1)
{
    if (left) { x0 = std::max(2 + pn, bx - OUT_MARGIN + pn); x1 = std::min(width - 3 - pn, bx + IN_PITCHES * pn); }
    else      { x0 = std::max(2 + pn, bx - IN_PITCHES * pn); x1 = std::min(width - 3 - pn, bx + OUT_MARGIN - pn); }
    return x1 - x0 >= 2 * pn;
}

// 高於低門檻的連續片段（間隔 ≤ gap 的合併）
inline void runs_of(const std::vector<char>& hi, int gap, std::vector<std::pair<int, int>>& out)
{
    out.clear();
    const int n = (int)hi.size();
    int i = 0;
    while (i < n) {
        if (!hi[i]) { ++i; continue; }
        int j = i;
        while (j + 1 < n) {
            bool any = false;
            for (int k = j + 1; k <= j + gap && k < n; ++k) if (hi[k]) { any = true; break; }
            if (!any) break;
            ++j;
        }
        while (!hi[j]) --j;
        out.emplace_back(i, j);
        i = j + 1;
    }
}

// 取含有「高於高門檻」的片段中最長的一段（a、z）；另外回傳所有強片段的最外端 lo_all 與最內 / 最遠端 hi_all。沒有 → false
// 晶片邊外可能有好幾層（TGT_PS：暗帶、細紋帶、亮線、dummy 欄）：層與層之間各有一段高 E、層內是均勻的低 E，
// 所以轉換區要取「最外那段強片段 … 最內那段強片段」，不能只取最長的一段。
inline bool longest_strong(const std::vector<double>& e, double thr_lo, double thr_hi, int gap, int& a, int& z,
                           std::vector<char>& hi, std::vector<std::pair<int, int>>& runs, int& lo_all, int& hi_all)
{
    lo_all = 1 << 30; hi_all = -1;
    hi.resize(e.size());
    for (size_t i = 0; i < e.size(); ++i) hi[i] = e[i] > thr_lo;
    runs_of(hi, gap, runs);
    int best = -1;
    for (const auto& r : runs) {
        bool strong = false;
        for (int i = r.first; i <= r.second; ++i) if (e[i] > thr_hi) { strong = true; break; }
        if (!strong) continue;
        lo_all = std::min(lo_all, r.first); hi_all = std::max(hi_all, r.second);
        if (r.second - r.first > best) { best = r.second - r.first; a = r.first; z = r.second; }
    }
    return best >= 0;
}

// ein / eout / cm：nb × nx（灰階 ×4096；cm = 該段欄平均亮度）。x0 = 視窗第 0 欄（子圖座標）。left = 圖樣在右邊。
// 回傳 true = 這一側是真的晶片邊；t0 / t1（每段一個，子圖座標）= 轉換區（dummy 欄）的範圍。
inline bool find_side(const int* ein, const int* eout, const int* cm, int nb, int nx, int x0, int pn, bool left,
                      std::vector<int>& t0, std::vector<int>& t1)
{
    t0.assign(nb, -1); t1.assign(nb, -1);
    if (nb <= 0 || nx <= 0) return false;
    std::vector<double> r0(nb, -1.0), r1(nb, -1.0);
    std::vector<char> ok(nb, 0);
    std::vector<double> Ei(nx), Eo(nx), mn(nx), lv(nx);
    std::vector<char> hib;
    std::vector<std::pair<int, int>> runs;
    int found = 0;
    for (int b = 0; b < nb; ++b) {
        const int* pi = ein + (size_t)b * nx; const int* po = eout + (size_t)b * nx; const int* pc = cm + (size_t)b * nx;
        // 快速略過（結果不變）：高門檻至少是 1.5 灰階（base + 1.5、base ≥ 0）→ 兩個方向只要有一個整段都沒超過 1.5 灰階，
        // 就不可能有邊（配方分段的邊界幾乎都走這條，不用算中位數）。
        int mxi = 0, mxo = 0;
        for (int i = 0; i < nx; ++i) { mxi = std::max(mxi, pi[i]); mxo = std::max(mxo, po[i]); }
        if (mxi <= 6144 || mxo <= 6144) continue;                    // 1.5 × 4096
        for (int i = 0; i < nx; ++i) {
            Ei[i] = pi[i] / 4096.0; Eo[i] = po[i] / 4096.0;
            mn[i] = std::min(Ei[i], Eo[i]); lv[i] = pc[i] / 4096.0;
        }
        const double base = median_inplace(mn);
        const double lvl = median_inplace(lv);
        const double thr_hi = std::max(std::max(4.0 * base, base + 1.5), 0.12 * (lvl + 8.0));
        const double thr_lo = std::max(2.0 * base, base + 0.5);
        int ai, zi, ao, zo, li, hi_i, lo_o, ho;
        if (!longest_strong(Ei, thr_lo, thr_hi, pn / 2, ai, zi, hib, runs, li, hi_i)) continue;
        if (!longest_strong(Eo, thr_lo, thr_hi, pn / 2, ao, zo, hib, runs, lo_o, ho)) continue;
        if (zi - ai + 1 < 0.9 * pn || zo - ao + 1 < 0.9 * pn) continue;
        // 左邊（圖樣在右）：外緣 = Eout 強片段的最小起點、內緣 = Ein 強片段的最大終點；右邊相反
        int a = left ? lo_o + x0 : li + x0;
        int z = left ? hi_i + x0 : ho + x0;
        if (a > z) a = z = (a + z) / 2;
        r0[b] = a; r1[b] = z; ok[b] = 1; ++found;
    }
    if (found < 0.5 * nb) return false;
    // 5 段中位數（蛇行是慢變化）；沒找到的段用鄰近的補，鄰近都沒有 → 全部的中位數
    std::vector<double> all0, all1;
    for (int b = 0; b < nb; ++b) if (ok[b]) { all0.push_back(r0[b]); all1.push_back(r1[b]); }
    const double g0 = median_of(all0), g1 = median_of(all1);
    std::vector<double> s0(nb), s1(nb);
    for (int b = 0; b < nb; ++b) {
        std::vector<double> w0, w1;
        for (int k = std::max(0, b - 2); k < std::min(nb, b + 3); ++k) if (ok[k]) { w0.push_back(r0[k]); w1.push_back(r1[k]); }
        s0[b] = w0.empty() ? g0 : median_of(w0);
        s1[b] = w1.empty() ? g1 : median_of(w1);
    }
    // 連續性：真的邊各段與 5 段中位數的差很小；跳來跳去 = 不是邊
    int close = 0;
    const double tol = std::max(4, pn / 2);          // 容許半個週期（低門檻延伸的端點會差幾 px；亂跳的假邊差 50 px 以上）
    for (int b = 0; b < nb; ++b) if (ok[b] && std::fabs(r1[b] - s1[b]) <= tol) ++close;
    if (close < 0.8 * found) return false;
    for (int b = 0; b < nb; ++b) { t0[b] = (int)std::nearbyint(s0[b]); t1[b] = (int)std::nearbyint(s1[b]); }
    return true;
}

// 蛇行軌跡（每列一個，Q8 定點）：各段內緣 t1 做 5 段移動平均，再在段中心之間線性內插（兩端持平）。
// dummy 區上下比較時用它把蛇行拉直（鄰點的欄位置 = x + e(y') − e(y)）。
inline void trajectory_q8(const std::vector<int>& t1, int height, std::vector<int>& erow_q8)
{
    const int nb = (int)t1.size();
    erow_q8.assign(height, 0);
    if (nb == 0) return;
    std::vector<double> sm(nb);
    for (int b = 0; b < nb; ++b) {
        double s = 0.0;
        for (int k = b - 2; k <= b + 2; ++k) s += t1[std::min(nb - 1, std::max(0, k))];
        sm[b] = s / 5.0;
    }
    for (int y = 0; y < height; ++y) {
        const double t = ((double)y - 0.5 * BAND) / (double)BAND;
        int b0 = (int)std::floor(t);
        double f = t - b0;
        if (b0 < 0) { b0 = 0; f = 0.0; }
        if (b0 >= nb - 1) { b0 = nb - 1; f = 0.0; }
        const int b1 = std::min(nb - 1, b0 + 1);
        erow_q8[y] = (int)std::lround((sm[b0] * (1.0 - f) + sm[b1] * f) * 256.0);
    }
}

}  // namespace rs_edge
