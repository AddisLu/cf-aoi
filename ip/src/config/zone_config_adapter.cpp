// ═══ 📖 手冊對照（docs/html/cf-aoi-training.html，開啟後 ⌘K 搜章節）═══
// [手冊 ch4] 守門判定動畫（SUB/融合/stale DIV/拒載 四情境走一遍）＋配方章全文
// [手冊 p2] recipe_load 破案卡（被拒收=系統仍用上一份配方）
// [手冊 p4] from_recipe_xml_content 導師卡（⚠ 別再相信 AlgorithmCompare 字串）
// [手冊 p7] 模擬器案件三：域錯配假 PASS 的完整劇本
// ═══════════════════════════════════════════════════════════════
#include "zone_config_adapter.h"
#include "config_parser.h"   // ✅ 從 gpu_algo 直接複製來的 INI 解析器

#include <algorithm>
#include <cctype>
#include <fstream>
#include <iostream>
#include <sstream>
#include <string>

// 舊版對照 B14（2026-12-06）：ChooseAmount 語意對齊舊版 CUDA_Kernel.cu:2761-2764。
//   ≤0（舊版預設 -1）→ 全部路都要超標（= 8 × PitchTime）；大於總路數 → 夾到總路數。
//   原本 <1 改成 1 = 任一路超標就算（最鬆，語意相反 → 大量誤判）；> 總路數則永遠不觸發（一顆都抓不到）。
static int legacy_choose_amount(int choose, int pitch_times)
{
    const int total = 8 * (pitch_times < 1 ? 1 : pitch_times);
    return (choose <= 0 || choose > total) ? total : choose;
}

namespace {

// 從 XML 片段取出 <Tag>value</Tag> 內容（第一個出現）。RecipeInfo.xml 的
// DetectRoi 欄位皆為單純標量元素，故用字串搜尋即可，不引入 XML 函式庫。
bool extract_tag(const std::string& xml, const std::string& tag, std::string& out) {
    const std::string open = "<" + tag + ">";
    const std::string close = "</" + tag + ">";
    size_t s = xml.find(open);
    if (s == std::string::npos) return false;
    s += open.size();
    size_t e = xml.find(close, s);
    if (e == std::string::npos) return false;
    out = xml.substr(s, e - s);
    size_t a = out.find_first_not_of(" \t\r\n");
    size_t b = out.find_last_not_of(" \t\r\n");
    if (a == std::string::npos) { out.clear(); return true; }
    out = out.substr(a, b - a + 1);
    return true;
}

bool tag_int(const std::string& xml, const std::string& tag, int& v) {
    std::string s;
    if (!extract_tag(xml, tag, s) || s.empty()) return false;
    try { v = std::stoi(s); return true; } catch (...) { return false; }
}

bool tag_double_as_float(const std::string& xml, const std::string& tag, float& v) {
    std::string s;
    if (!extract_tag(xml, tag, s) || s.empty()) return false;
    try { v = (float)std::stod(s); return true; } catch (...) { return false; }
}

int clampi(int v, int lo, int hi) { return std::max(lo, std::min(hi, v)); }

// 守門訊息用：浮點以最短可讀形式輸出（-16、0.6、1.4，不是 std::to_string 的 0.600000）。
std::string fmtf(float v) { std::ostringstream o; o << v; return o.str(); }

}  // namespace

namespace ZoneConfigAdapter {

ZoneConfig from_ini(const std::string& path) {
    ConfigParser::Config c = ConfigParser::loadConfig(path);

    ZoneConfig z;
    z.width  = c.width;
    z.height = c.height;
    z.pitch_x = c.pitch_x;
    z.pitch_y = c.pitch_y;
    z.search_range_x = c.search_range_x;
    z.search_range_y = c.search_range_y;
    z.fast_search_range = c.fast_search_range;
    z.enable_multiscale = c.enable_multiscale;
    z.edge_fill = c.edge_fill;
    z.edge_fill_guard = c.edge_fill_guard;
    z.BTH = c.BTH;
    z.DTH = c.DTH;
    z.enable_lsc = c.enable_lsc;
    z.lsc_k1 = c.lsc_k1;
    z.lsc_k2 = c.lsc_k2;
    z.lsc_k3 = c.lsc_k3;
    z.lsc_max_gain = c.lsc_max_gain;
    z.lsc_auto_calibrate = c.lsc_auto_calibrate;
    z.block_dim_x = 16;  // GPU 內部固定，不帶入 INI 的 32×32
    z.block_dim_y = 16;
    // ROI 全部 -1 → 全幅
    return z;
}

OpticalParams load_optical_params(const std::string& ini_path) {
    ConfigParser::Config c = ConfigParser::loadConfig(ini_path);
    OpticalParams p;
    p.opt_res_x = c.opt_res_x;   // 已在 config_parser.h 解析時夾為 >0 或 0.0
    p.opt_res_y = c.opt_res_y;
    p.ccd_index = c.ccd_index;
    return p;
}

std::vector<ZoneConfig> from_recipe_xml(const std::string& xml_path,
                                        const ZoneConfig& defaults) {
    std::ifstream f(xml_path);
    if (!f.is_open())
        throw RecipeError("無法開啟 RecipeInfo.xml: " + xml_path);

    std::stringstream ss;
    ss << f.rdbuf();
    return from_recipe_xml_content(ss.str(), defaults);
}

std::vector<ZoneConfig> from_recipe_xml_content(const std::string& xml,
                                                const ZoneConfig& defaults) {
    std::string recipe_name = defaults.recipe_name;
    { std::string n; if (extract_tag(xml, "RecipeName", n) && !n.empty()) recipe_name = n; }

    // 逐個 <DetectRoi> ... </DetectRoi> 區塊解析（DetectRoiList 內可有多個）。
    std::vector<ZoneConfig> zones;
    const std::string open = "<DetectRoi>";
    const std::string close = "</DetectRoi>";
    size_t pos = 0;
    int idx = 0;
    while (true) {
        size_t s = xml.find(open, pos);
        if (s == std::string::npos) break;
        size_t e = xml.find(close, s);
        if (e == std::string::npos) break;
        const std::string blk = xml.substr(s + open.size(), e - (s + open.size()));
        pos = e + close.size();

        // ★ 演算法域判定 —— 權威欄位是 M_AlgorithmWayCompare（含 _Sub/_Div），
        //   不是 stale 的 <AlgorithmCompare>（legacy CamProc.cs:501-543 即以 enum 為準覆蓋字串）。
        //   舊版只比 <AlgorithmCompare>="DIV" 會被掛 DIV 字串、實為 SUB 的 recipe 騙過 → 靜默假 PASS。
        std::string awc;  bool has_awc = extract_tag(blk, "M_AlgorithmWayCompare", awc);
        std::string cmp;  bool has_cmp = extract_tag(blk, "AlgorithmCompare", cmp);
        auto contains_ci = [](const std::string& h, const char* needle) {
            std::string a = h, b = needle;
            for (auto& c : a) c = (char)std::tolower((unsigned char)c);
            for (auto& c : b) c = (char)std::tolower((unsigned char)c);
            return a.find(b) != std::string::npos;
        };
        // 同列順序統計（2026-12-06）：名稱須含 "rowstat"（注意 legacy 的 Arrow 含 "row"，所以不能只比 "row"）
        bool is_row = has_awc && contains_ci(awc, "rowstat");
        bool is_sub = !is_row && has_awc && contains_ci(awc, "sub");
        // 融合 DIV-voting：M_AlgorithmWayCompare 含 'div' 且帶投票結構標記(star/way)，如 Awc_8_Way_Star_Div。
        bool is_fused = !is_row && has_awc && contains_ci(awc, "div") &&
                        (contains_ci(awc, "star") || contains_ci(awc, "way"));
        bool is_div = !is_row && !is_fused && ((has_awc && contains_ci(awc, "div")) || (cmp == "DIV"));

        ZoneConfig z = defaults;
        z.recipe_name = recipe_name;
        z.zone_index = idx;

        // 閾值（兩域同欄位、語意不同）
        tag_double_as_float(blk, "BrightThreshold", z.BTH);
        tag_double_as_float(blk, "DarkThreshold",   z.DTH);

        // 幾何
        tag_int(blk, "PitchX", z.pitch_x);
        tag_int(blk, "PitchY", z.pitch_y);
        tag_int(blk, "SearchX", z.search_range_x);
        tag_int(blk, "SearchY", z.search_range_y);
        z.fast_search_range = clampi(z.search_range_y, 0, 2);  // DIV gpu 局部搜尋是垂直向

        // Blob 過濾參數（Step E；所有模式適用，缺省 0=關）
        tag_int(blk, "BlobMinSize", z.blob_min_size);
        tag_int(blk, "BlobMaxSize", z.blob_max_size);
        tag_int(blk, "BlobAllMergeDistance", z.blob_merge_distance);
        if (z.blob_min_size < 0) z.blob_min_size = 0;
        if (z.blob_max_size < 0) z.blob_max_size = 0;
        if (z.blob_merge_distance < 0) z.blob_merge_distance = 0;
        tag_int(blk, "EdgeMode", z.edge_mode);
        tag_int(blk, "ColFlat", z.col_flat);
        tag_int(blk, "ColFlatTarget", z.col_flat_target);
        if (z.col_flat_target < 0 || z.col_flat_target > 255) z.col_flat_target = 0;
        if (z.col_flat != 1) z.col_flat = 0;
        if (z.edge_mode != 1 && z.edge_mode != 2) z.edge_mode = 0;
        tag_int(blk, "BlobBrightMergeDistance", z.blob_bright_merge_distance);
        tag_int(blk, "BlobDarkMergeDistance",   z.blob_dark_merge_distance);
        tag_double_as_float(blk, "BlobElongation", z.blob_elongation);
        tag_double_as_float(blk, "BlobFeretElong", z.blob_feret_elong);
        if (z.blob_bright_merge_distance < 0) z.blob_bright_merge_distance = 0;
        if (z.blob_dark_merge_distance   < 0) z.blob_dark_merge_distance   = 0;
        if (!(z.blob_elongation  > 0.0f)) z.blob_elongation  = 0.0f;   // 負數 / NaN → 關
        if (!(z.blob_feret_elong > 0.0f)) z.blob_feret_elong = 0.0f;

        // 融合(mode2)多尺度 + LSC 鏡頭暗角校正（Control UI 可設,從 DetectRoi 讀;缺省沿用 ini/base）
        tag_int(blk, "EnableMultiscale", z.enable_multiscale);
        { std::string le; if (extract_tag(blk, "LscEnable", le)) z.enable_lsc = contains_ci(le, "true"); }
        tag_double_as_float(blk, "LscK1", z.lsc_k1);
        tag_double_as_float(blk, "LscK2", z.lsc_k2);
        tag_double_as_float(blk, "LscK3", z.lsc_k3);
        tag_double_as_float(blk, "LscMaxGain", z.lsc_max_gain);

        if (is_row) {
            // 同列順序統計：BTH / DTH 是相對對比（0 < 值 < 1）。值域錯配（SUB 灰階差、DIV 比值 > 1）一律拒載。
            z.algo_mode = 3;
            {   // 週期表
                std::string pt;
                z.pitch_table_n = 0;
                if (extract_tag(blk, "PitchTableX", pt)) {
                    std::stringstream ss(pt); std::string tok;
                    while (z.pitch_table_n < 64 && std::getline(ss, tok, ',')) {
                        try { const float v = std::stof(tok); if (v > 2.0f && v < 1000.0f) z.pitch_table[z.pitch_table_n++] = v; else { z.pitch_table_n = 0; break; } }
                        catch (...) { z.pitch_table_n = 0; break; }
                    }
                }
                tag_int(blk, "PitchTableW", z.pitch_table_w);
                if (z.pitch_table_n < 1 || z.pitch_table_w < 16) { z.pitch_table_n = 0; z.pitch_table_w = 0; }
            }
            tag_double_as_float(blk, "RowStatK", z.rowstat_k);
            tag_int(blk, "RowStatFloor", z.rowstat_floor);
            tag_int(blk, "RowStatEdge", z.rowstat_edge);
            tag_double_as_float(blk, "RowStatSigmaK", z.rowstat_sigma_k);
            tag_int(blk, "RowStatPhaseVeto", z.rowstat_veto);
            if (z.rowstat_veto < 0 || z.rowstat_veto > 10) z.rowstat_veto = 3;
            if (!(z.rowstat_sigma_k >= 0.0f && z.rowstat_sigma_k <= 64.0f)) z.rowstat_sigma_k = 0.0f;
            z.rowstat_edge = z.rowstat_edge ? 1 : 0;
            tag_int(blk, "SmoothTimes2", z.smooth_times2);
            if (z.smooth_times2 < 0) z.smooth_times2 = 0;
            if (!(z.rowstat_k >= 0.0f && z.rowstat_k <= 64.0f)) z.rowstat_k = 2.0f;
            if (z.rowstat_floor < 0 || z.rowstat_floor > 255) z.rowstat_floor = 3;
            if (!(z.BTH > 0.0f && z.BTH < 1.0f && z.DTH > 0.0f && z.DTH < 1.0f))
                throw RecipeError(
                    "[Recipe] 拒絕載入 DetectRoi[" + std::to_string(idx) + "]：RowStat（M_AlgorithmWayCompare=\"" +
                    awc + "\"）門檻值域錯配：BrightThreshold=" + fmtf(z.BTH) + "、DarkThreshold=" + fmtf(z.DTH) +
                    "；RowStat 預期兩者都是相對對比 0 < 值 < 1（如 0.10 / 0.10）。");
        } else if (is_sub) {
            // SUB（灰階差 8-Way-Star 投票）：BTH/DTH 為灰階差(+17/-16)，配 PitchTime/ChooseAmount。
            z.algo_mode = 1;
            tag_int(blk, "PitchTime",    z.pitch_times);
            tag_int(blk, "ChooseAmount", z.choose_amount);
            if (z.pitch_times   < 1) z.pitch_times   = 1;
            z.choose_amount = legacy_choose_amount(z.choose_amount, z.pitch_times);
            // 守門（A4 / I-a，2026-12-05：舊版只印 WARN 照樣載入 → 改拒載）：SUB 灰階差域必須 DTH<0<BTH。
            // DTH≥0 多半是 DIV 比值（0.6/1.4）掛到 SUB 標籤 → 暗缺陷全漏 = 靜默假 PASS。寫成 !(…) 讓 NaN 也被拒。
            if (!(z.DTH < 0.0f && z.BTH > 0.0f))
                throw RecipeError(
                    "[Recipe] 拒絕載入 DetectRoi[" + std::to_string(idx) + "]：SUB（M_AlgorithmWayCompare=\"" +
                    awc + "\"）門檻值域錯配：BrightThreshold=" + fmtf(z.BTH) + "、DarkThreshold=" + fmtf(z.DTH) +
                    "；SUB 灰階差域預期 DarkThreshold < 0 < BrightThreshold（如 -16 / +17）。"
                    "若這是 DIV 比值（如 0.6 / 1.4），請把 M_AlgorithmWayCompare 改成 Div 類或 Awc_None + AlgorithmCompare=DIV。");
            // 前處理（legacy 偵測前順序：Ip_Remap → 5×5×SmoothTimes → 3×3×SmoothTimes2）
            std::string preproc;
            if (extract_tag(blk, "M_ImagePreproc", preproc) && contains_ci(preproc, "remap"))
                z.preproc_remap = true;
            tag_int(blk, "SmoothTimes",  z.smooth_times);
            tag_int(blk, "SmoothTimes2", z.smooth_times2);
            if (z.smooth_times  < 0) z.smooth_times  = 0;
            if (z.smooth_times2 < 0) z.smooth_times2 = 0;
        } else if (is_fused) {
            // 融合 DIV-voting：BTH/DTH 為比值域(如 1.40/0.60)，配 PitchTime/ChooseAmount/MeanLowThreshold(暗區棄權)。
            z.algo_mode = 2;
            tag_int(blk, "PitchTime",    z.pitch_times);
            tag_int(blk, "ChooseAmount", z.choose_amount);
            tag_int(blk, "MeanLowThreshold", z.mean_low_threshold);
            if (z.pitch_times   < 1) z.pitch_times   = 1;
            z.choose_amount = legacy_choose_amount(z.choose_amount, z.pitch_times);
            std::string preproc;
            if (extract_tag(blk, "M_ImagePreproc", preproc) && contains_ci(preproc, "remap"))
                z.preproc_remap = true;
            tag_int(blk, "SmoothTimes2", z.smooth_times2);
            if (z.smooth_times2 < 0) z.smooth_times2 = 0;
            // 守門（A4 / I-a，2026-12-05：舊版只印 WARN 照樣載入 → 改拒載）：融合比值域必須 BTH>1>DTH>0。
            // 常見錯配：SUB 灰階差（-16/+17）掛 *_Div → DTH<0 永不觸發暗缺陷 = 靜默假 PASS。!(…) 讓 NaN 也被拒。
            if (!(z.BTH > 1.0f && z.DTH < 1.0f && z.DTH > 0.0f))
                throw RecipeError(
                    "[Recipe] 拒絕載入 DetectRoi[" + std::to_string(idx) + "]：DIV-voting 融合（M_AlgorithmWayCompare=\"" +
                    awc + "\"）門檻值域錯配：BrightThreshold=" + fmtf(z.BTH) + "、DarkThreshold=" + fmtf(z.DTH) +
                    "；比值域預期 BrightThreshold > 1 > DarkThreshold > 0（如 1.4 / 0.6）。"
                    "若這是 SUB 灰階差（如 +17 / -16），請把 M_AlgorithmWayCompare 改成含 'Sub'。");
        } else if (is_div) {
            // DIV（比例式）：BTH/DTH 為比例。防呆：DTH<0 是 SUB 域值誤標 DIV（舊靜默假 PASS 漏洞）。
            z.algo_mode = 0;
            if (z.DTH < 0.0f)
                throw RecipeError(
                    "[Recipe] 拒絕載入 DetectRoi[" + std::to_string(idx) + "]：標示 DIV 但 "
                    "DarkThreshold=" + fmtf(z.DTH) + " <0 = SUB 灰階差域值（DIV 預期 DarkThreshold > 0）。"
                    "若實為 SUB，請設 <M_AlgorithmWayCompare> 含 'Sub'；若真 DIV，DarkThreshold 應為比例(>0)。");
        } else {
            throw RecipeError(
                "[Recipe] 拒絕載入 DetectRoi[" + std::to_string(idx) + "]：無法判定演算法域。\n"
                "  • M_AlgorithmWayCompare = " + (has_awc ? ("\"" + awc + "\"") : "(缺)") + "\n"
                "  • AlgorithmCompare = " + (has_cmp ? ("\"" + cmp + "\"") : "(缺)") + "\n"
                "  • 本系統接受：M_AlgorithmWayCompare 含 'Sub'(SUB 投票) 或 'Div'/AlgorithmCompare=\"DIV\"(DIV 比例)。");
        }

        // ROI 範圍（StartX/StartY/EndX/EndY；-1 = 全幅）
        tag_int(blk, "StartX", z.roi_start_x);
        tag_int(blk, "StartY", z.roi_start_y);
        tag_int(blk, "EndX",   z.roi_end_x);
        tag_int(blk, "EndY",   z.roi_end_y);

        const char* mode_str = z.algo_mode == 3 ? " RowStat" : z.algo_mode == 1 ? " SUB" : (z.algo_mode == 2 ? " DIV-voting" : " DIV");
        std::cout << "[ZoneConfig] zone " << idx << mode_str
                  << ": BTH=" << z.BTH << " DTH=" << z.DTH
                  << " pitch=(" << z.pitch_x << "," << z.pitch_y << ")"
                  << " search=(" << z.search_range_x << "," << z.search_range_y << ")";
        if (z.algo_mode == 1)
            std::cout << " pitch_times=" << z.pitch_times << " choose=" << z.choose_amount
                      << " remap=" << (z.preproc_remap ? 1 : 0)
                      << " smooth(5x5/3x3)=" << z.smooth_times << "/" << z.smooth_times2;
        else if (z.algo_mode == 2)
            std::cout << " pitch_times=" << z.pitch_times << " choose=" << z.choose_amount
                      << " dark_eps=" << z.mean_low_threshold
                      << " remap=" << (z.preproc_remap ? 1 : 0) << " smooth3x3=" << z.smooth_times2;
        else
            std::cout << " fast_search=" << z.fast_search_range;
        std::cout << " roi=(" << z.roi_start_x << "," << z.roi_start_y << ")-("
                  << z.roi_end_x << "," << z.roi_end_y << ")\n";

        zones.push_back(z);
        ++idx;
    }

    if (zones.empty())
        throw RecipeError("RecipeInfo.xml 內找不到任何 <DetectRoi>");

    return zones;
}

// #23 從 recipe 檔讀內容後解析興趣區（offline-file 用；檔不存在/空則回空，不丟例外）。
std::vector<IoiRect> parse_ioi_list_from_file(const std::string& xml_path) {
    std::ifstream f(xml_path);
    if (!f.is_open()) return {};
    std::stringstream ss; ss << f.rdbuf();
    return parse_ioi_list(ss.str());
}

// #23 解析 <DetectIoiList> 內每個 <DetectIoi>（StartX/StartY/EndX/EndY）。無則回空（向下相容）。
std::vector<IoiRect> parse_ioi_list(const std::string& xml) {
    std::vector<IoiRect> out;
    const std::string open = "<DetectIoi>", close = "</DetectIoi>";
    size_t pos = 0;
    while (true) {
        size_t s = xml.find(open, pos);
        if (s == std::string::npos) break;
        size_t e = xml.find(close, s);
        if (e == std::string::npos) break;
        const std::string blk = xml.substr(s + open.size(), e - (s + open.size()));
        pos = e + close.size();
        IoiRect r;
        tag_int(blk, "StartX", r.start_x);
        tag_int(blk, "StartY", r.start_y);
        tag_int(blk, "EndX",   r.end_x);
        tag_int(blk, "EndY",   r.end_y);
        out.push_back(r);
    }
    return out;
}

}  // namespace ZoneConfigAdapter
