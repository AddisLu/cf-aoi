// ═══ 📖 手冊對照（docs/html/cf-aoi-training.html，開啟後 ⌘K 搜章節）═══
// [手冊 ch4] 對位動畫（CHECK→SET、全幅跳過、F1 bug 重演）＋對位流程 R4-F5
// [手冊 p4] run_align 導師卡（失敗不回位移=誠實失敗）
// ═══════════════════════════════════════════════════════════════
#include "align_engine.h"

#include <cmath>
#include <cstdio>
#include <stdexcept>
#include <string>
#include <vector>

#include <opencv2/imgproc.hpp>

namespace {

// 繞中心旋轉 golden template angle 度（正 = 逆時針）
cv::Mat rotate_template(const cv::Mat& tmpl, double angle_deg) {
    if (std::abs(angle_deg) < 1e-6) return tmpl;
    cv::Point2f center(tmpl.cols * 0.5f, tmpl.rows * 0.5f);
    cv::Mat M = cv::getRotationMatrix2D(center, angle_deg, 1.0);
    cv::Mat rotated;
    // 補角用 BORDER_REPLICATE（2026-12-04）：舊版 BORDER_CONSTANT(0) 在亮背景 golden 旋轉後
    // 產生四個黑角，黑角主導 NCC → 真的轉 0.5° 時常選回 0°（mark_pick 實測）。
    cv::warpAffine(tmpl, rotated, M, tmpl.size(),
                   cv::INTER_LINEAR, cv::BORDER_REPLICATE);
    return rotated;
}

// 舊做法：X、Y 各自 3 點拋物線（2D 擬合退化時的 fallback）。
void subpixel_1d(const cv::Mat& r, int bc, int br, double& sub_c, double& sub_r) {
    sub_c = static_cast<double>(bc);
    sub_r = static_cast<double>(br);
    if (bc > 0 && bc < r.cols - 1) {
        float fm1 = r.at<float>(br, bc - 1);
        float f0  = r.at<float>(br, bc);
        float fp1 = r.at<float>(br, bc + 1);
        float denom = fm1 - 2.0f * f0 + fp1;
        if (std::abs(denom) > 1e-9f)
            sub_c = bc - 0.5f * (fp1 - fm1) / denom;
    }
    if (br > 0 && br < r.rows - 1) {
        float fm1 = r.at<float>(br - 1, bc);
        float f0  = r.at<float>(br,     bc);
        float fp1 = r.at<float>(br + 1, bc);
        float denom = fm1 - 2.0f * f0 + fp1;
        if (std::abs(denom) > 1e-9f)
            sub_r = br - 0.5f * (fp1 - fm1) / denom;
    }
}

// 3×3 鄰域 2D 二次曲面最小平方擬合（2026-12-04）：
//   f(x,y) = a + b·x + c·y + d·x² + e·xy + g·y²，x,y ∈ {-1,0,1}（閉式解，免解線性方程）
//   峰值 = ∇f = 0 → [2d e; e 2g]·[x;y] = −[b;c]。
// 斜向脊狀峰（三角形 Mark）時 X/Y 各自 1D 拋物線會差到 ~0.6px；含 e·xy 交叉項才吃得到斜向。
// 退化（非極大：2d≥0 或 det≤0）、峰在邊界、或偏移 >1px → 退回 1D 做法。
void subpixel_2d(const cv::Mat& r, int bc, int br, double& sub_c, double& sub_r) {
    if (bc <= 0 || br <= 0 || bc >= r.cols - 1 || br >= r.rows - 1) {
        subpixel_1d(r, bc, br, sub_c, sub_r);
        return;
    }
    double v[3][3];
    for (int j = -1; j <= 1; ++j)
        for (int i = -1; i <= 1; ++i)
            v[j + 1][i + 1] = r.at<float>(br + j, bc + i);
    double S = 0, Sx = 0, Sy = 0, Sxx = 0, Syy = 0, Sxy = 0;
    for (int j = -1; j <= 1; ++j)
        for (int i = -1; i <= 1; ++i) {
            const double f = v[j + 1][i + 1];
            S += f; Sx += i * f; Sy += j * f;
            Sxx += i * i * f; Syy += j * j * f; Sxy += i * j * f;
        }
    const double b = Sx / 6.0, c = Sy / 6.0, e = Sxy / 4.0;
    const double d = Sxx / 2.0 - S / 3.0, g = Syy / 2.0 - S / 3.0;
    const double A = 2.0 * d, C = 2.0 * g;
    const double det = A * C - e * e;
    if (!(A < 0.0 && det > 1e-12)) {
        subpixel_1d(r, bc, br, sub_c, sub_r);
        return;
    }
    const double ox = (-b * C + c * e) / det;
    const double oy = (-c * A + b * e) / det;
    if (std::abs(ox) > 1.0 || std::abs(oy) > 1.0) {
        subpixel_1d(r, bc, br, sub_c, sub_r);
        return;
    }
    sub_c = bc + ox;
    sub_r = br + oy;
}

}  // namespace

// 回傳的 ShiftX/Y 語意（接線時最容易搞錯的一點）：
//   = 「golden Mark 在 search_roi 中的中心」−「search_roi 的幾何中心」（單位 px，含 sub-pixel）。
//   即：Control 端必須把 search_roi 裁在「Mark 應該出現的位置」為中心，回傳值才是純偏移量。
//   下游 SET_ALIGN 以 round(shift) 套成 aligned_* = roi_* + shift（apply_align_shift）。
// 失敗策略（釘點 3）：score < threshold → ok=false + error_msg，**不回任何位移值**——
//   寧可讓上位機收到 ERR 自行決策（停線/放行/重試），也不回 (0,0) 假裝已對位（會變靜默錯位檢測）。
AlignResult run_align(const cv::Mat& search_roi, const AlignRoiConfig& cfg) {
    AlignResult res;

    // 基本驗證
    if (cfg.golden.empty()) {
        res.error_msg = "align_failed: golden not loaded";
        return res;
    }
    if (search_roi.empty() || search_roi.type() != CV_8UC1) {
        res.error_msg = "align_failed: invalid search_roi (must be 8-bit gray)";
        return res;
    }
    if (cfg.golden.cols > search_roi.cols || cfg.golden.rows > search_roi.rows) {
        char buf[128];
        std::snprintf(buf, sizeof(buf),
                      "align_failed: golden(%dx%d) larger than search_roi(%dx%d)",
                      cfg.golden.cols, cfg.golden.rows,
                      search_roi.cols, search_roi.rows);
        res.error_msg = buf;
        return res;
    }

    // 多角度搜尋：從 -range 到 +range，step 度；每個角度記 (score, 次像素位置)，最後再挑。
    float  range = cfg.angle_range_deg;
    float  step  = cfg.angle_step_deg > 0 ? cfg.angle_step_deg : 0.5f;
    int    n_ang = static_cast<int>(std::round(2.0f * range / step)) + 1;

    // 單一角度匹配：回傳最佳分數，並以 3×3 2D 擬合（退化退回 X/Y 拋物線）給次像素左上角位置
    auto match_at = [&](double angle, double& col, double& row) -> double {
        cv::Mat rotated_golden = rotate_template(cfg.golden, angle);
        cv::Mat result;   // 尺寸 = (roi - golden + 1)
        cv::matchTemplate(search_roi, rotated_golden, result, cv::TM_CCOEFF_NORMED);
        double min_val, max_val;
        cv::Point min_loc, max_loc;
        cv::minMaxLoc(result, &min_val, &max_val, &min_loc, &max_loc);
        subpixel_2d(result, max_loc.x, max_loc.y, col, row);
        return max_val;
    };

    std::vector<double> angs(n_ang), scores(n_ang), cols(n_ang), rows(n_ang);
    int bi = 0, i0 = -1;
    for (int ai = 0; ai < n_ang; ++ai) {
        angs[ai]   = -range + ai * step;
        scores[ai] = match_at(angs[ai], cols[ai], rows[ai]);
        if (scores[ai] > scores[bi]) bi = ai;
        if (std::abs(angs[ai]) < 1e-6) i0 = ai;
    }

    // 角度遲滯（2026-12-04）：旋轉樣板須比 0° 高出 angle_hysteresis 才採用。
    // 理由：補角改 REPLICATE 後，±step 樣板（插值略糊、長邊微斜）會與「純半像素平移」的 0° 競爭
    // 而誤選（模擬：純平移分數差 ≤0.0087、真轉 0.5° 分數差 ≥0.0148），選錯角會帶 ~0.43px 偏差。
    if (i0 >= 0 && bi != i0 && scores[bi] - scores[i0] < cfg.angle_hysteresis) bi = i0;

    double best_score = scores[bi];
    double best_angle = angs[bi];
    double best_col   = cols[bi];
    double best_row   = rows[bi];

    // 細角度：最佳角與左右相鄰角的分數做拋物線內插；有效（凹、|偏移|∈[0.35,1] step）時
    // 以內插角**重算**一次匹配，shift/score/angle 都用重算結果；否則保留格點結果。
    // 理由（模擬）：真角在兩格點之間時重算較準（+0.25° 案 偏移 0.54 step，0.264→0.066px）。
    // 下限 0.35 step：真角**在格點上**時，半像素平移造成的分數曲線不對稱會給出 0.14–0.28 step 的假偏移
    // （spark-03 align_verify Stage1B −1° 案被推到 −1.14° = 0.27 step）→ 小偏移一律不採用。
    // 不用「重算分數 ≥ 格點分數 − ε」：內插角樣板插值略糊，格點案重算分數反而較高（+0.0007），分不開。
    if (bi > 0 && bi < n_ang - 1) {
        const double fm = scores[bi - 1], f0 = scores[bi], fp = scores[bi + 1];
        const double d  = fm - 2.0 * f0 + fp;
        if (d < -1e-12) {
            const double o = 0.5 * (fm - fp) / d;   // 單位 = step
            if (std::abs(o) >= 0.35 && std::abs(o) <= 1.0) {
                const double fine = angs[bi] + o * step;
                double c2 = 0.0, r2 = 0.0;
                best_score = match_at(fine, c2, r2);
                best_angle = fine;
                best_col   = c2;
                best_row   = r2;
            }
        }
    }

    res.score     = best_score;
    res.angle_deg = best_angle;

    if (best_score < cfg.score_threshold) {
        char buf[128];
        std::snprintf(buf, sizeof(buf),
                      "align_failed: score=%.3f < threshold=%.3f",
                      best_score, static_cast<double>(cfg.score_threshold));
        res.error_msg = buf;
        return res;
    }

    // match 中心（相對 search_roi 左上角）：
    //   matchTemplate 結果的 (col, row) 是 rotated_golden 左上角位置
    //   → 加上 golden 半尺寸得到 golden 中心在 search_roi 中的座標
    double match_cx = best_col + cfg.golden.cols * 0.5;
    double match_cy = best_row + cfg.golden.rows * 0.5;

    // ShiftX/Y = 找到的 Mark 中心 - 搜尋 ROI 中心
    // （等效 legacy：tmpMarkCx - childSizeX/2）
    res.shift_x = match_cx - search_roi.cols * 0.5;
    res.shift_y = match_cy - search_roi.rows * 0.5;
    res.ok      = true;

    return res;
}
