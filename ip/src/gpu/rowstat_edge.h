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

// 取含有「高於高門檻」的片段中最長的一段（a、z）；另外回傳所有強片段的最小起點 lo_all 與最大終點 hi_all。沒有 → false
// runs 會留著全部（低門檻）的片段，strong[i] 標記哪幾段是強片段（給呼叫端併入緊鄰的中等片段用）。
// 晶片邊外可能有好幾層（TGT_PS：暗帶、細紋帶、亮線、dummy 欄）：層與層之間各有一段高 E、層內是均勻的低 E，
// 所以轉換區要取「最外那段強片段 … 最內那段強片段」，不能只取最長的一段。
inline bool longest_strong(const std::vector<double>& e, double thr_lo, double thr_hi, int gap, int& a, int& z,
                           std::vector<char>& hi, std::vector<std::pair<int, int>>& runs, int& lo_all, int& hi_all,
                           std::vector<char>* strong_out = nullptr)
{
    lo_all = 1 << 30; hi_all = -1;
    hi.resize(e.size());
    for (size_t i = 0; i < e.size(); ++i) hi[i] = e[i] > thr_lo;
    runs_of(hi, gap, runs);
    int best = -1;
    if (strong_out) strong_out->assign(runs.size(), 0);
    for (size_t ri = 0; ri < runs.size(); ++ri) {
        const auto& r = runs[ri];
        bool strong = false;
        for (int i = r.first; i <= r.second; ++i) if (e[i] > thr_hi) { strong = true; break; }
        if (!strong) continue;
        if (strong_out) (*strong_out)[ri] = 1;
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
    std::vector<char> hib, strong;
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
        if (!longest_strong(Eo, thr_lo, thr_hi, pn / 2, ao, zo, hib, runs, lo_o, ho)) continue;
        if (!longest_strong(Ei, thr_lo, thr_hi, pn / 2, ai, zi, hib, runs, li, hi_i, &strong)) continue;   // runs / strong 留的是 Ein 的
        if (zi - ai + 1 < 0.9 * pn || zo - ao + 1 < 0.9 * pn) continue;
        // 緊鄰內側（2 個週期內）還有「中等」的 Ein 片段（最大值達高門檻的一半、至少半個週期長）→ 也併進轉換區
        // （TGT_PS IP08：圖樣和暗區之間有一條點狀帶，圖樣 | 點狀帶 的邊界比 點狀帶 | 暗區 弱）。只併最近的一段，不連鎖。
        {
            int bi = -1;
            for (size_t ri = 0; ri < runs.size(); ++ri) {
                if (strong[ri]) continue;
                const auto& r = runs[ri];
                if (r.second - r.first + 1 < pn / 2) continue;
                double mx = 0.0;
                for (int i = r.first; i <= r.second; ++i) mx = std::max(mx, Ei[i]);
                if (!(mx > 0.5 * thr_hi)) continue;
                if (left) {
                    if (r.first > hi_i && r.first - hi_i <= 2 * pn && (bi < 0 || r.first < runs[bi].first)) bi = (int)ri;
                } else {
                    if (r.second < li && li - r.second <= 2 * pn && (bi < 0 || r.second > runs[bi].second)) bi = (int)ri;
                }
            }
            if (bi >= 0) { if (left) hi_i = runs[bi].second; else li = runs[bi].first; }
        }
        // 左邊（圖樣在右）：外緣 = Eout 強片段的最小起點、內緣 = Ein 片段的最大終點；右邊相反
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
    for (int b = 0; b < nb; ++b)                     // 看圖樣那一側的邊界（左邊 = t1、右邊 = t0）
        if (ok[b] && std::fabs((left ? r1[b] : r0[b]) - (left ? s1[b] : s0[b])) <= tol) ++close;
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

// ───────────────────────── 晶片邊轉換區：每欄自己的上下重複距離 ─────────────────────────
// 晶片邊的每一層（暗帶、細紋帶、亮線、dummy 欄、點狀帶…）沿掃描方向都有自己的重複距離（實測 TGT_PS：暗帶 7.0、細紋帶 9.0、
// dummy 欄 18.25 px；均勻的層任何距離都可以）；用各自的距離比，上下的差都只有亮度的 1.3–2.0%（和正常圖樣一樣）。
// → 轉換區的每一欄自己找「上下最像」的距離，和同欄上下 1、2、3 個距離比（先依次像素追蹤的蛇行軌跡拉直）。
constexpr int TRK_ROWS = 32;          // 蛇行軌跡：每 32 列對位一次
constexpr int TRK_HALF = 6;           // 對位搜尋 ±6 px
constexpr int VLAG_MIN_Q8 = 6 * 256, VLAG_MAX_Q8 = 26 * 256, VLAG_STEP_Q8 = 128;   // 上下重複距離 6–26 px、步距 0.5
constexpr int VLAG_N = (VLAG_MAX_Q8 - VLAG_MIN_Q8) / VLAG_STEP_Q8 + 1;             // 41 個候選
constexpr int V_ROWSTEP = 8;          // 找距離時每 8 列取 1 列
constexpr int V_CHUNKS = 16;          // 取樣列分 16 組，各組平均後取中位數（缺陷只佔少數幾組）
constexpr int V_KD_Q4 = 48;           // 上下比的下限 = max(固定下限, 3 × 該欄的上下差)
constexpr int V_MAXD_PCT = 6;         // 最佳距離的上下差仍超過亮度的 6% → 這一欄沒有可比的參考，不檢
constexpr int V_MAXW_P = 16;          // 轉換區最多處理 16 個週期寬

inline double lin_at(const double* P, int n, double t)
{
    if (t < 0.0) t = 0.0;
    if (t > n - 1.0) t = n - 1.0;
    int i = (int)std::floor(t);
    if (i > n - 2) i = n - 2;
    const double a = t - i;
    return P[i] * (1.0 - a) + P[i + 1] * a;
}

// 對位視窗要比欄帶 [xa, xb] 左右各多 m 欄（m 視粗軌跡的最大位移而定）。ec_q8：粗軌跡（每列 Q8）。
inline int track_margin(const std::vector<int>& ec_q8, int height)
{
    const int ng = (height + TRK_ROWS - 1) / TRK_ROWS;
    const int eref = ec_q8[height / 2];
    double mx = 0.0;
    for (int g = 0; g < ng; ++g) {
        const double cs = (ec_q8[std::min(height - 1, g * TRK_ROWS + TRK_ROWS / 2)] - eref) / 256.0;
        mx = std::max(mx, std::fabs(cs));
    }
    return TRK_HALF + 2 + (int)std::ceil(mx);
}

// 蛇行軌跡的次像素追蹤：prof = 每 32 列一組的橫向輪廓（ng × ncp；欄 ca … ca + ncp − 1 的「該組各列總和」），
// 和參考輪廓（位移最接近中位數的那一組）在粗軌跡 ±6 px 內對位（SAD 最小、拋物線內插）。輸出每列 Q8；回傳 e_ref（Q8）。
// 原本的軌跡是每 64 列一個整數邊界再平滑，蛇行快的地方（一張的頭尾）會差 0.5–1 px，在陡的直邊上直接變成灰階差。
inline int fine_track(const int* prof, int ng, int ncp, int ca, int xa, int xb, int height,
                      const std::vector<int>& ec_q8, std::vector<int>& eq_q8)
{
    const int eref = ec_q8[height / 2];
    std::vector<double> cs(ng), fine(ng), fm(ng);
    std::vector<double> P((size_t)ng * ncp);
    for (int g = 0; g < ng; ++g) {
        const int rows = std::min(height, (g + 1) * TRK_ROWS) - g * TRK_ROWS;
        for (int c = 0; c < ncp; ++c) P[(size_t)g * ncp + c] = prof[(size_t)g * ncp + c] / (double)rows;
        cs[g] = (ec_q8[std::min(height - 1, g * TRK_ROWS + TRK_ROWS / 2)] - eref) / 256.0;
    }
    const double med = median_of(cs);
    int gref = 0; double best = 1e300;
    for (int g = 0; g < ng; ++g) if (std::fabs(cs[g] - med) < best) { best = std::fabs(cs[g] - med); gref = g; }
    const int nc = xb - xa + 1;
    std::vector<double> R(nc);
    for (int i = 0; i < nc; ++i) R[i] = lin_at(&P[(size_t)gref * ncp], ncp, (double)(xa + i - ca) + cs[gref]);
    double sad[2 * TRK_HALF + 1];
    for (int g = 0; g < ng; ++g) {
        const double* Pg = &P[(size_t)g * ncp];
        for (int d = -TRK_HALF; d <= TRK_HALF; ++d) {
            double acc = 0.0;
            for (int i = 0; i < nc; ++i) acc += std::fabs(lin_at(Pg, ncp, (double)(xa + i - ca) + cs[g] + d) - R[i]);
            sad[d + TRK_HALF] = acc;
        }
        int j = 0;
        for (int q = 1; q <= 2 * TRK_HALF; ++q) if (sad[q] < sad[j]) j = q;
        double off = 0.0;
        if (j > 0 && j < 2 * TRK_HALF) {
            const double den = sad[j - 1] - 2 * sad[j] + sad[j + 1];
            if (den > 1e-9) off = std::min(0.5, std::max(-0.5, 0.5 * (sad[j - 1] - sad[j + 1]) / den));
        }
        fine[g] = cs[g] + (j - TRK_HALF) + off;
    }
    for (int g = 0; g < ng; ++g) {                       // 3 點中位數去掉偶發的錯位（兩端取 2 點平均）
        const int g0 = std::max(0, g - 1), g1 = std::min(ng - 1, g + 1);
        if (g1 - g0 == 2) {
            const double a = fine[g0], b = fine[g], c = fine[g1];
            fm[g] = std::max(std::min(a, b), std::min(std::max(a, b), c));
        } else {
            double lo = fine[g0], hi = fine[g0];
            for (int k = g0; k <= g1; ++k) { lo = std::min(lo, fine[k]); hi = std::max(hi, fine[k]); }
            fm[g] = 0.5 * (lo + hi);
        }
    }
    eq_q8.resize(height);
    for (int y = 0; y < height; ++y) {
        const double t = ((double)y - 0.5 * TRK_ROWS) / (double)TRK_ROWS;
        int g0 = (int)std::floor(t);
        double f = t - g0;
        if (g0 < 0) { g0 = 0; f = 0.0; }
        if (g0 >= ng - 1) { g0 = ng - 1; f = 0.0; }
        const int g1 = std::min(ng - 1, g0 + 1);
        eq_q8[y] = eref + (int)std::floor((fm[g0] * (1.0 - f) + fm[g1] * f) * 256.0 + 0.5);
    }
    return eref;
}

// 每欄選上下重複距離。cm：VLAG_N × nc × V_CHUNKS（各組的平均 |f(y) − f(y + L)|，灰階 ×4096）；lvsum：nc × V_CHUNKS（各組亮度總和）。
// 輸出每欄的距離（Q8；0 = 不檢）與該欄的上下差 d（灰階 ×4096）。差不多的裡面取最大的距離（大缺陷才不會自己跟自己比）。
inline void select_lags(const int* cm, const int* lvsum, int nc, int nr, std::vector<int>& lag_q8, std::vector<int>& dcol)
{
    lag_q8.assign(nc, 0); dcol.assign(nc, 0);
    std::vector<long long> D(VLAG_N);
    int v[V_CHUNKS];
    for (int c = 0; c < nc; ++c) {
        long long dmin = -1;
        for (int l = 0; l < VLAG_N; ++l) {
            const int* q = cm + ((size_t)l * nc + c) * V_CHUNKS;
            for (int k = 0; k < V_CHUNKS; ++k) v[k] = q[k];
            std::sort(v, v + V_CHUNKS);
            D[l] = ((long long)v[V_CHUNKS / 2 - 1] + v[V_CHUNKS / 2]) / 2;
            if (dmin < 0 || D[l] < dmin) dmin = D[l];
        }
        int lb = 0;
        for (int l = VLAG_N - 1; l >= 0; --l) if (D[l] * 100 <= dmin * 115) { lb = l; break; }
        long long ls = 0;
        for (int k = 0; k < V_CHUNKS; ++k) ls += lvsum[(size_t)c * V_CHUNKS + k];
        const long long lvl = ls / nr + 8 * 4096;
        dcol[c] = (int)D[lb];
        if (D[lb] * 100 <= (long long)V_MAXD_PCT * lvl) lag_q8[c] = VLAG_MIN_Q8 + lb * VLAG_STEP_Q8;
    }
}

}  // namespace rs_edge
