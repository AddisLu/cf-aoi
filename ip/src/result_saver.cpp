#include "result_saver.h"
#include "async_image_writer.h"

#include <atomic>
#include <chrono>
#include <cstdio>
#include <cstdlib>
#include <iomanip>
#include <ctime>
#include <filesystem>
#include <fstream>
#include <iostream>
#include <sstream>
#include <thread>
#include <vector>

#include <opencv2/opencv.hpp>
#include <nlohmann/json.hpp>

namespace fs = std::filesystem;
using json = nlohmann::json;

namespace {

// gpu DefectInfo（ROI-local）→ legacy DefectInfo 欄位集。
// 全域座標 = ROI offset + local。GPU 無的欄位（CV_*/Sigma）填 0/-1，Filter 固定 NoFilter。
struct LegacyDefect {
    int RunIndex = 0;
    int GlobalPosX = 0, GlobalPosY = 0;
    double GlobalPosX_um = 0.0, GlobalPosY_um = 0.0;  // μm（0.0 = opt_res 未設定）
    int CcdIndex = 0;                                   // 預留多 CCD，值固定 0
    int Size = 0, Width = 0, Height = 0;
    std::string Type;     // PointBright / PointDark
    std::string Filter = "NoFilter";
    int X_Min = 0, X_Max = 0, Y_Min = 0, Y_Max = 0;
    int GC_X = 0, GC_Y = 0;        // ROI-local 重心
    float CV_Sigma = 0, CV_Mean = 0; int CV_Min = 0, CV_Max = 0;
    float GL_Sigma = 0, GL_Mean = 0; int GL_Min = 0, GL_Max = 0;
    int AiIndex = -1; std::string AiType; float AiScore = -1;
    std::string RuleType;
    float MeanValue = -1;
    std::string DetectReason;
    std::string ImagePath;
};

LegacyDefect to_legacy(const DefectInfo& d, int off_x, int off_y, int run_index,
                       bool ai_used = false,
                       double opt_res_x = 0.0, double opt_res_y = 0.0,
                       int ccd_index = 0) {
    LegacyDefect L;
    L.RunIndex = run_index;
    // AI 停用時缺陷一律標待人工複核（保留架構，資料足夠後重啟 AI 才會有 AiOK/SizeNG 等）。
    L.AiType = ai_used ? "NoSet" : "待人工複核";
    L.GC_X = (int)d.center_x;
    L.GC_Y = (int)d.center_y;
    L.GlobalPosX = off_x + (int)d.center_x;
    L.GlobalPosY = off_y + (int)d.center_y;
    L.GlobalPosX_um = (opt_res_x > 0.0) ? L.GlobalPosX * opt_res_x : 0.0;
    L.GlobalPosY_um = (opt_res_y > 0.0) ? L.GlobalPosY * opt_res_y : 0.0;
    L.CcdIndex = ccd_index;
    L.Size = d.size;
    L.Width  = d.max_x - d.min_x + 1;
    L.Height = d.max_y - d.min_y + 1;
    L.X_Min = off_x + d.min_x; L.X_Max = off_x + d.max_x;
    L.Y_Min = off_y + d.min_y; L.Y_Max = off_y + d.max_y;
    // 合併後的型別名同舊版（DefectMerge：PointMergeBright / PointMergeDark / PointMergeAll）
    L.Type = d.merge_type == 1 ? "PointMergeBright" : d.merge_type == 2 ? "PointMergeDark"
           : d.merge_type == 3 ? "PointMergeAll"    : (d.is_bright ? "PointBright" : "PointDark");
    L.DetectReason = d.is_bright ? "Bright" : "Dark";  // gpu_algo 比例式 → 亮/暗點
    L.GL_Mean = d.avg_brightness;
    return L;
}

// 一塊 panel 的資料夾名 = legacy "{panelId}_{recipeName}"（recipe 空則只用 panelId）。
std::string panel_folder_name(const InspectionResult& r) {
    if (r.recipe_name.empty()) return r.panel_id;
    return r.panel_id + "_" + r.recipe_name;
}

// 缺陷檔名的 IpName 段：取 panel 名第一個 '_' 前的 token（與資料夾一致，例 IP02_Origin000001 → IP02）；
// panel 名無 '_' 則用整個 panel 名；panel 名為空才退回 --ip-name 預設值。
std::string ip_tag_from_panel(const std::string& panel_id, const std::string& fallback) {
    if (panel_id.empty()) return fallback;
    auto i = panel_id.find('_');
    return i == std::string::npos ? panel_id : panel_id.substr(0, i);
}

// 今日 yyyyMMdd（本地時間，對齊 legacy DateTime.Now.ToString("yyyyMMdd")）。
std::string today_yyyymmdd() {
    std::time_t t = std::time(nullptr);
    std::tm tm {};
    ::localtime_r(&t, &tm);
    char buf[16];
    std::strftime(buf, sizeof(buf), "%Y%m%d", &tm);
    return buf;
}

// legacy 缺陷檔名：Defect_{Ip}_Slice{ff}_Roi{rr}_Run{nn}_X{xxxx}_Y{yyyyyy}_Dr{reason}.png
std::string defect_filename(const std::string& ip_name, int slice, int roi, int run,
                            int gx, int gy, const std::string& reason) {
    char buf[256];
    std::snprintf(buf, sizeof(buf),
                  "Defect_%s_Slice%02d_Roi%02d_Run%02d_X%04d_Y%06d_Dr%s.png",
                  ip_name.c_str(), slice, roi, run, gx, gy, reason.c_str());
    return buf;
}

void xml_escape(std::ostream& os, const std::string& s) {
    for (char c : s) {
        switch (c) {
            case '&': os << "&amp;"; break;
            case '<': os << "&lt;"; break;
            case '>': os << "&gt;"; break;
            case '"': os << "&quot;"; break;
            default: os << c;
        }
    }
}

void write_defect_xml(std::ostream& os, const LegacyDefect& d) {
    os << "        <DefectInfo>\n";
    os << "          <RunIndex>" << d.RunIndex << "</RunIndex>\n";
    os << "          <GlobalPosX>" << d.GlobalPosX << "</GlobalPosX>\n";
    os << "          <GlobalPosY>" << d.GlobalPosY << "</GlobalPosY>\n";
    { char xb[32], yb[32];
      std::snprintf(xb, sizeof(xb), "%.3f", d.GlobalPosX_um);
      std::snprintf(yb, sizeof(yb), "%.3f", d.GlobalPosY_um);
      os << "          <GlobalPosX_um>" << xb << "</GlobalPosX_um>\n";
      os << "          <GlobalPosY_um>" << yb << "</GlobalPosY_um>\n"; }
    os << "          <CcdIndex>" << d.CcdIndex << "</CcdIndex>\n";
    os << "          <Size>" << d.Size << "</Size>\n";
    os << "          <Width>" << d.Width << "</Width>\n";
    os << "          <Height>" << d.Height << "</Height>\n";
    os << "          <Type>"; xml_escape(os, d.Type); os << "</Type>\n";
    os << "          <Filter>"; xml_escape(os, d.Filter); os << "</Filter>\n";
    os << "          <Y_Min>" << d.Y_Min << "</Y_Min>\n";
    os << "          <Y_Max>" << d.Y_Max << "</Y_Max>\n";
    os << "          <X_Min>" << d.X_Min << "</X_Min>\n";
    os << "          <X_Max>" << d.X_Max << "</X_Max>\n";
    os << "          <GC_Y>" << d.GC_Y << "</GC_Y>\n";
    os << "          <GC_X>" << d.GC_X << "</GC_X>\n";
    os << "          <CV_Sigma>" << d.CV_Sigma << "</CV_Sigma>\n";
    os << "          <CV_Mean>" << d.CV_Mean << "</CV_Mean>\n";
    os << "          <CV_Min>" << d.CV_Min << "</CV_Min>\n";
    os << "          <CV_Max>" << d.CV_Max << "</CV_Max>\n";
    os << "          <GL_Sigma>" << d.GL_Sigma << "</GL_Sigma>\n";
    os << "          <GL_Mean>" << d.GL_Mean << "</GL_Mean>\n";
    os << "          <GL_Min>" << d.GL_Min << "</GL_Min>\n";
    os << "          <GL_Max>" << d.GL_Max << "</GL_Max>\n";
    os << "          <AiIndex>" << d.AiIndex << "</AiIndex>\n";
    os << "          <AiType>"; xml_escape(os, d.AiType); os << "</AiType>\n";
    os << "          <AiScore>" << d.AiScore << "</AiScore>\n";
    os << "          <RuleType>"; xml_escape(os, d.RuleType); os << "</RuleType>\n";
    os << "          <MeanValue>" << d.MeanValue << "</MeanValue>\n";
    os << "          <DetectReason>"; xml_escape(os, d.DetectReason); os << "</DetectReason>\n";
    os << "          <ImagePath>"; xml_escape(os, d.ImagePath); os << "</ImagePath>\n";
    os << "        </DefectInfo>\n";
}

json defect_to_json(const LegacyDefect& d) {
    return json{
        {"RunIndex", d.RunIndex},
        {"GlobalPosX", d.GlobalPosX}, {"GlobalPosY", d.GlobalPosY},
        {"GlobalPosX_um", d.GlobalPosX_um}, {"GlobalPosY_um", d.GlobalPosY_um},
        {"CcdIndex", d.CcdIndex},
        {"Size", d.Size}, {"Width", d.Width}, {"Height", d.Height},
        {"Type", d.Type}, {"Filter", d.Filter},
        {"X_Min", d.X_Min}, {"X_Max", d.X_Max}, {"Y_Min", d.Y_Min}, {"Y_Max", d.Y_Max},
        {"GC_X", d.GC_X}, {"GC_Y", d.GC_Y},
        {"CV_Sigma", d.CV_Sigma}, {"CV_Mean", d.CV_Mean}, {"CV_Min", d.CV_Min}, {"CV_Max", d.CV_Max},
        {"GL_Sigma", d.GL_Sigma}, {"GL_Mean", d.GL_Mean}, {"GL_Min", d.GL_Min}, {"GL_Max", d.GL_Max},
        {"AiIndex", d.AiIndex}, {"AiType", d.AiType}, {"AiScore", d.AiScore},
        {"RuleType", d.RuleType}, {"MeanValue", d.MeanValue},
        {"DetectReason", d.DetectReason}, {"ImagePath", d.ImagePath},
    };
}

}  // namespace

namespace ResultSaver {

std::string to_json(const InspectionResult& r) {
    json j;
    j["panel_id"]     = r.panel_id;
    j["recipe_name"]  = r.recipe_name;
    j["DefectCnt"]    = r.reported_defect_cnt();
    j["AiOkCnt"]      = 0;
    j["RuleOkCnt"]    = 0;
    j["pass"]         = r.pass();
    j["total_time_ms"]= r.total_time_ms;
    j["image_width"]  = r.image_width;
    j["image_height"] = r.image_height;

    json roi_list = json::array();
    for (const auto& z : r.zones) {
        json defs = json::array();
        int ri = 0;
        for (const auto& d : z.result.defects)
            defs.push_back(defect_to_json(to_legacy(d, z.roi_offset_x, z.roi_offset_y, ri++, r.ai_used,
                                                    r.opt_res_x, r.opt_res_y, r.ccd_index)));
        roi_list.push_back({
            {"RoiIndex", z.zone_index},
            {"roi_offset_x", z.roi_offset_x},
            {"roi_offset_y", z.roi_offset_y},
            {"num_defects", z.result.num_defects},
            {"process_time_ms", z.result.process_time_ms},
            {"DefectInfoList", defs},
        });
    }
    j["RoiInfoList"] = roi_list;

    // #23 興趣區（DetectIoiList）：矩形 + 中心全域座標
    json ioi_list = json::array();
    for (size_t i = 0; i < r.ioi_list.size(); ++i) {
        const auto& io = r.ioi_list[i];
        ioi_list.push_back({
            {"IoiIndex", (int)i},
            {"StartX", io.start_x}, {"StartY", io.start_y},
            {"EndX", io.end_x}, {"EndY", io.end_y},
            {"GlobalPosX", (io.start_x + io.end_x) / 2},
            {"GlobalPosY", (io.start_y + io.end_y) / 2},
        });
    }
    j["IoiInfoList"] = ioi_list;

    // 玻璃前緣/尾緣健檢（docs plan「37 CCD 觸發設計」）。停用時整個欄位省略 → 舊收端無感知。
    // XML（legacy JudgeResult）刻意不加：保 CF_GET_RESULT 上位機鏈相容，警告走 JSON/status。
    if (r.edge.checked) {
        j["edge_check"] = {
            {"leading_found",  r.edge.leading_found},
            {"leading_line",   r.edge.leading_line},
            {"leading_in_range", r.edge.leading_in_range},
            {"align_ok",       r.edge.align_ok()},
            {"tail_found",     r.edge.tail_found},
            {"tail_line",      r.edge.tail_line},
            {"transport_ok",   r.edge.transport_ok(r.edge_drift_warn_pct)},
            {"measured_lines", r.edge.measured_lines},
            {"expected_lines", r.edge.expected_lines},
            {"drift_pct",      r.edge.drift_pct},
        };
    }

    // 收圖遺失（CRC/magic/尺寸驗證失敗被丟棄的幀）。無遺失時整個欄位省略 → 舊收端無感知。
    // XML（legacy JudgeResult）同樣刻意不加：保 CF_GET_RESULT 上位機鏈相容。
    // ⚠️ DefectCnt==0 但 panel_incomplete==true 時，**不可**當成乾淨的 PASS ——
    //    有一段影像根本沒進檢測，缺陷數為 0 只代表「檢查過的部分沒缺陷」。
    if (r.frame_loss.incomplete()) {
        j["frame_loss"] = {
            {"panel_incomplete", true},
            {"lost_frames",      r.frame_loss.lost_frames},
            {"lost_slices",      r.frame_loss.lost_slices},
            {"unattributed",     r.frame_loss.unattributed},
        };
    }
    // 連續爆點停算：本幀未送 GPU 檢測（DefectCnt=爆點門檻值為代表值、pass=false），只在停算時出現。
    if (r.flood_skip.skipped) {
        j["flood_skip"] = {
            {"skipped",     true},
            {"note",        "未檢測：同一台本片連續爆點停算，DefectCnt 為爆點門檻代表值"},
            {"threshold",   r.flood_skip.threshold},
            {"consecutive", r.flood_skip.consecutive},
        };
    }
    return j.dump(2);
}

std::vector<OverlayBox> overlay_boxes(const InspectionResult& r, int w, int h) {
    std::vector<OverlayBox> boxes;
    boxes.reserve((size_t)r.total_defects());
    for (const auto& z : r.zones) {
        for (const auto& d : z.result.defects) {
            boxes.push_back({std::max(0, z.roi_offset_x + d.min_x - 2),
                             std::max(0, z.roi_offset_y + d.min_y - 2),
                             std::min(w - 1, z.roi_offset_x + d.max_x + 2),
                             std::min(h - 1, z.roi_offset_y + d.max_y + 2),
                             d.is_bright != 0});
        }
    }
    return boxes;
}

bool write_overlay(const uint8_t* gray, int w, int h,
                   const std::vector<OverlayBox>& boxes, const std::string& path) {
    const cv::Mat src(h, w, CV_8UC1, const_cast<uint8_t*>(gray));
    cv::Mat overlay;
    cv::cvtColor(src, overlay, cv::COLOR_GRAY2BGR);
    for (const auto& b : boxes) {
        const cv::Scalar color = b.bright ? cv::Scalar(0, 0, 255) : cv::Scalar(255, 0, 0);
        cv::rectangle(overlay, cv::Point(b.x0, b.y0), cv::Point(b.x1, b.y1), color, 2);
    }
    return cv::imwrite(path, overlay, {cv::IMWRITE_PNG_COMPRESSION, 1});
}

std::string overlay_file(const std::string& panel_dir, const InspectionResult& r) {
    return panel_dir + "/" + panel_folder_name(r) + "_result.png";
}

int save(const InspectionResult& r,
         const uint8_t* img, int w, int h,
         const std::string& out_dir,
         const std::string& ip_name,
         const SaveOptions& opt,
         std::string* out_panel_dir) {
    const int save_width  = opt.save_width;
    const int save_height = opt.save_height;
    static const bool sv_prof = std::getenv("CFAOI_PROF") != nullptr;   // 分段計時（[SAVEPROF]）
    const auto sv0 = std::chrono::steady_clock::now();
    auto sv_ms = [&](std::chrono::steady_clock::time_point t) {
        return std::chrono::duration<double, std::milli>(std::chrono::steady_clock::now() - t).count(); };
    double sv_dir = 0, sv_clean = 0, sv_dm = 0, sv_json = 0, sv_xml = 0, sv_ioi = 0, sv_log = 0;
    auto svt = std::chrono::steady_clock::now();
    // ---- 資料夾結構：<out>/<yyyyMMdd>/<panelId>_<recipeName>/（對齊 legacy）----
    const std::string date = today_yyyymmdd();
    const std::string basename = panel_folder_name(r);   // ResultInfo 檔名前綴 = panel 夾名
    const std::string panel_dir = out_dir + "/" + date + "/" + basename;
    fs::create_directories(panel_dir);
    if (out_panel_dir) *out_panel_dir = panel_dir;
    const std::string& dst = panel_dir;   // 缺陷圖 / ResultInfo 都落在 panel 夾
    if (sv_prof) { sv_dir = sv_ms(svt); svt = std::chrono::steady_clock::now(); }

    // ---- 清舊檔（無條件）：每次 save = 一次新偵測，本層舊 Defect_*/舊 .bmp 一律先清掉 ----
    // 否則跨次 Test 換 IpName(IP01→IP02)/換參數 → 不同檔名堆疊，DefectSort 會數到 N 倍（曾見 1122=561×2）。
    // 只清本層 Defect_* 與 .bmp；不動 TrueDefect/Particle 子夾與 classification.json（人工分類需保留）。
    int cleaned = 0;
    {
        std::error_code ec;
        for (const auto& e : fs::directory_iterator(dst, ec)) {
            if (ec) break;
            if (!e.is_regular_file()) continue;
            std::string fn = e.path().filename().string();
            bool is_patch = fn.rfind("Defect", 0) == 0;
            bool is_old_bmp = fn.size() > 4 && fn.substr(fn.size() - 4) == ".bmp";
            if (is_patch || is_old_bmp) {
                std::error_code rec;
                if (fs::remove(e.path(), rec)) ++cleaned;
            }
        }
    }

    if (sv_prof) { sv_clean = sv_ms(svt); svt = std::chrono::steady_clock::now(); }
    // ---- 0. 多 ROI 邊界死區可見化 ----
    // gpu_algo 8-Way kernel 會跳過距 ROI 邊緣 margin 內的像素（cuda_kernels.cu:135-145）：
    //   margin_x = pitch_x*2 + fast_search_range, margin_y = pitch_y*2 + fast_search_range
    // 這些邊界像素「未被檢測」。逐 ROI 印出有效檢測區與死區寬度，讓使用者知道未檢測範圍。
    for (const auto& z : r.zones) {
        const int roiW = z.result.image_width;
        const int roiH = z.result.image_height;
        const int mx = z.zone.pitch_x * 2 + z.zone.fast_search_range;
        const int my = z.zone.pitch_y * 2 + z.zone.fast_search_range;
        // 補邊（edge_fill）補過的邊沒有死區
        const int g = z.pad_guard;
        const int ml = z.pad_l ? g : mx, mr = z.pad_r ? g : mx, mt = z.pad_t ? g : my, mb = z.pad_b ? g : my;
        const int ox = z.roi_offset_x, oy = z.roi_offset_y;
        if (roiW <= ml + mr || roiH <= mt + mb) {
            std::cout << "[DeathMargin] zone " << z.zone_index << " ⚠ ROI " << roiW << "x" << roiH
                      << " 小於死區 (" << ml + mr << "," << mt + mb << ") → 整個 ROI 幾乎/完全未檢測！\n";
        } else {
            std::cout << "[DeathMargin] zone " << z.zone_index
                      << " ROI=(" << ox << "," << oy << ")+" << roiW << "x" << roiH
                      << " death_margin=(l:" << ml << ", r:" << mr << ", t:" << mt << ", b:" << mb << ")"
                      << " → 有效檢測區(global)=[" << (ox + ml) << "," << (oy + mt) << "]..["
                      << (ox + roiW - mr) << "," << (oy + roiH - mb) << "]\n";
        }
    }

    if (sv_prof) { sv_dm = sv_ms(svt); svt = std::chrono::steady_clock::now(); }
    // ---- 1. 新版 JSON（legacy 欄位名）----
    {
        std::ofstream f(dst + "/" + basename + "_ResultInfo.json");
        f << to_json(r);
    }

    if (sv_prof) { sv_json = sv_ms(svt); svt = std::chrono::steady_clock::now(); }
    // ---- 2. legacy JudgeResult XML ----
    {
        std::ofstream os(dst + "/" + basename + "_ResultInfo.xml");
        os << "<?xml version=\"1.0\" encoding=\"utf-8\"?>\n";
        os << "<JudgeResult>\n";
        os << "  <DefectCnt>" << r.reported_defect_cnt() << "</DefectCnt>\n";
        os << "  <AiOkCnt>0</AiOkCnt>\n";
        os << "  <RuleOkCnt>0</RuleOkCnt>\n";
        os << "  <SaveDefectWidth>" << save_width << "</SaveDefectWidth>\n";
        os << "  <SaveDefectHeight>" << save_height << "</SaveDefectHeight>\n";
        os << "  <RoiInfoList>\n";
        for (const auto& z : r.zones) {
            os << "    <RoiInfo>\n";
            os << "      <RoiIndex>" << z.zone_index << "</RoiIndex>\n";
            os << "      <DefectInfoList>\n";
            int ri = 0;
            for (const auto& d : z.result.defects)
                write_defect_xml(os, to_legacy(d, z.roi_offset_x, z.roi_offset_y, ri++, r.ai_used,
                                               r.opt_res_x, r.opt_res_y, r.ccd_index));
            os << "      </DefectInfoList>\n";
            os << "    </RoiInfo>\n";
        }
        os << "  </RoiInfoList>\n";
        // #23 興趣區（DetectIoiList）：每個矩形 + 中心全域座標（無缺陷子清單）
        if (r.ioi_list.empty()) {
            os << "  <IoiInfoList />\n";
        } else {
            os << "  <IoiInfoList>\n";
            for (size_t i = 0; i < r.ioi_list.size(); ++i) {
                const auto& io = r.ioi_list[i];
                os << "    <IoiInfo>\n";
                os << "      <IoiIndex>" << i << "</IoiIndex>\n";
                os << "      <StartX>" << io.start_x << "</StartX><StartY>" << io.start_y << "</StartY>\n";
                os << "      <EndX>" << io.end_x << "</EndX><EndY>" << io.end_y << "</EndY>\n";
                os << "      <GlobalPosX>" << (io.start_x + io.end_x) / 2 << "</GlobalPosX>"
                   << "<GlobalPosY>" << (io.start_y + io.end_y) / 2 << "</GlobalPosY>\n";
                os << "      <DefectInfoList />\n";
                os << "    </IoiInfo>\n";
            }
            os << "  </IoiInfoList>\n";
        }
        os << "</JudgeResult>\n";
    }

    if (sv_prof) { sv_xml = sv_ms(svt); svt = std::chrono::steady_clock::now(); }
    // ---- 3. 缺陷小圖（legacy Defect_ 命名）+ 4. overlay ----
    // 效能：crop（單緒、快）→ 平行寫檔（imwrite 是瓶頸，對不同檔案 thread-safe）。
    //       overlay 改 PNG（BMP 全圖未壓縮 ~163MB 寫太慢）；調參階段可關圖/限張數。
    using clk = std::chrono::steady_clock;
    auto ms = [](clk::time_point a, clk::time_point b) {
        return std::chrono::duration<double, std::milli>(b - a).count();
    };
    cv::Mat gray(h, w, CV_8UC1, const_cast<uint8_t*>(img));
    const std::string ip_tag = ip_tag_from_panel(r.panel_id, ip_name);  // 檔名 IpName 段，與資料夾一致
    // Slice = GlobalPosY / frame 高
    // ⚠️ 已知限制（docs/code_review_20260802.md I15）：`InspectionResult::frame_height` **全 repo 無人賦值**
    //    → 恆走 fallback `h`（= 本張影像高）→ 檔名 `Slice{ff}` 恆為 00、無資訊量（DefectSort 解析得到 0）。
    //    正解：rdma-process 由 hdr.sliceIndex 帶入、stitch 模式由單 slice 高帶入。
    const int frame_h = r.frame_height > 0 ? r.frame_height : h;
    const int half_w = save_width  / 2;
    const int half_h = save_height / 2;
    const std::vector<int> png_fast = {cv::IMWRITE_PNG_COMPRESSION, 1};  // 低壓縮 = 快

    // -- crop 階段：產生 (檔名, patch) 清單（受 save_patches / max_patches 限制）--
    auto t_crop0 = clk::now();
    std::vector<std::pair<std::string, cv::Mat>> tasks;
    int total_defects = 0;
    if (opt.save_patches) {
        for (const auto& z : r.zones) {
            int run = 0;
            for (const auto& d : z.result.defects) {
                ++total_defects;
                if (opt.max_patches >= 0 && (int)tasks.size() >= opt.max_patches) { ++run; continue; }
                int cx = z.roi_offset_x + (int)d.center_x;
                int cy = z.roi_offset_y + (int)d.center_y;
                int slice = frame_h > 0 ? cy / frame_h : 0;
                int x1 = std::max(0, cx - half_w), y1 = std::max(0, cy - half_h);
                int x2 = std::min(w, cx + half_w),  y2 = std::min(h, cy + half_h);
                ++run;
                if (x2 <= x1 || y2 <= y1) continue;
                cv::Mat patch = gray(cv::Rect(x1, y1, x2 - x1, y2 - y1)).clone();
                if (patch.cols < save_width || patch.rows < save_height) {
                    cv::Mat padded = cv::Mat::zeros(save_height, save_width, patch.type());
                    int ox = (save_width  - patch.cols) / 2;
                    int oy = (save_height - patch.rows) / 2;
                    patch.copyTo(padded(cv::Rect(ox, oy, patch.cols, patch.rows)));
                    patch = padded;
                }
                std::string reason = d.is_bright ? "Bright" : "Dark";
                tasks.emplace_back(dst + "/" + defect_filename(ip_tag, slice, z.zone_index,
                                                               run - 1, cx, cy, reason),
                                   std::move(patch));
            }
        }
    } else {
        total_defects = r.total_defects();
    }
    double crop_ms = ms(t_crop0, clk::now());

    // -- 平行寫缺陷小圖 --
    auto t_patch0 = clk::now();
    std::atomic<int> saved{0};
    if (!tasks.empty() && opt.async) {
        // 背景寫：主迴圈只交出（小圖已 clone）；saved = 已排入數
        for (auto& t : tasks)
            if (opt.async->submit(std::move(t.first), std::move(t.second), png_fast)) ++saved;
    } else if (!tasks.empty()) {
        unsigned nthreads = opt.threads > 0 ? (unsigned)opt.threads
                                            : std::max(1u, std::thread::hardware_concurrency());
        nthreads = std::min<unsigned>(nthreads, (unsigned)tasks.size());
        std::atomic<size_t> next{0};
        auto worker = [&]() {
            size_t i;
            while ((i = next.fetch_add(1)) < tasks.size()) {
                if (cv::imwrite(tasks[i].first, tasks[i].second, png_fast)) ++saved;
            }
        };
        std::vector<std::thread> pool;
        for (unsigned t = 0; t < nthreads; ++t) pool.emplace_back(worker);
        for (auto& th : pool) th.join();
    }
    double patch_ms = ms(t_patch0, clk::now());

    // -- overlay（PNG，低壓縮）--
    // 生產路徑用 overlay_on_defect_only 跳過 0 缺陷的幀：8160×5000×3ch PNG 實測 406–410ms/幀，
    // 是 GPU 檢測(7.3ms)的 56 倍，逐幀存只能到 2.4 幀/s（37 台 @12kHz 需 88.8 幀/s）。
    auto t_ov0 = clk::now();
    const bool skip_overlay_no_defect = opt.overlay_on_defect_only && r.total_defects() == 0;
    if (opt.save_overlay && !skip_overlay_no_defect)
        write_overlay(img, w, h, overlay_boxes(r, w, h), dst + "/" + basename + "_result.png");
    double ov_ms = ms(t_ov0, clk::now());

    // -- #23 興趣區（IOI）裁切存圖（與缺陷無關；固定存這些監看區，對齊 legacy DetectIoiList）--
    svt = std::chrono::steady_clock::now();
    int ioi_saved = 0;
    if (opt.save_patches && !r.ioi_list.empty()) {
        for (size_t i = 0; i < r.ioi_list.size(); ++i) {
            const auto& io = r.ioi_list[i];
            int x1 = std::max(0, std::min(io.start_x, io.end_x));
            int y1 = std::max(0, std::min(io.start_y, io.end_y));
            int x2 = std::min(w, std::max(io.start_x, io.end_x));
            int y2 = std::min(h, std::max(io.start_y, io.end_y));
            if (x2 <= x1 || y2 <= y1) continue;
            const cv::Rect rc(x1, y1, x2 - x1, y2 - y1);
            std::string fn = dst + "/Ioi_" + ip_tag + "_" + (i < 10 ? "0" : "") + std::to_string(i)
                           + "_X" + std::to_string(x1) + "_Y" + std::to_string(y1) + ".png";
            if (opt.async) {
                // 有 frame_keep → ROI view 零拷貝（buffer 活到寫完）；沒有 → clone
                cv::Mat region = opt.frame_keep ? gray(rc) : gray(rc).clone();
                if (opt.async->submit(std::move(fn), region, png_fast, opt.frame_keep)) ++ioi_saved;
            } else {
                cv::Mat region = gray(rc).clone();
                if (cv::imwrite(fn, region, png_fast)) ++ioi_saved;
            }
        }
        if (ioi_saved > 0) std::cout << "[IOI] " << (opt.async ? "排入背景存興趣區圖 " : "存興趣區圖 ")
                                     << ioi_saved << " 張\n";
    }

    if (sv_prof) { sv_ioi = sv_ms(svt); svt = std::chrono::steady_clock::now(); }
    double gpu_ms = 0.0;
    for (const auto& z : r.zones) gpu_ms += z.result.process_time_ms;

    // 診斷：DetectionResult 缺陷數 / JSON DefectInfo 筆數 / 寫出 patch 數 應一致（單次乾淨偵測）。
    // patches 為「擬寫」數（受 max_patches 限制）；無限制時 = saved = total_defects。
    std::cout << "[Diag] zones=" << r.zones.size() << " 各zone缺陷=[";
    for (size_t i = 0; i < r.zones.size(); ++i)
        std::cout << (i ? "," : "") << r.zones[i].result.num_defects;
    std::cout << "] 總缺陷(DetectionResult)=" << total_defects
              << " = JSON_DefectInfo筆數 = 寫出patch " << saved.load()
              << "（清掉舊檔 " << cleaned << "）\n";

    const char* ai_note = r.ai_used ? "" : "(待人工複核)";
    std::cout << "[ResultSaver] " << basename << ": " << total_defects << " 缺陷" << ai_note
              << " (" << r.zones.size() << " zones), 存 " << saved.load() << "/" << tasks.size()
              << " 缺陷圖 → " << dst << "\n";
    std::cout << "[T.T] GPU運算 " << (long)gpu_ms << "ms | crop " << (long)crop_ms
              << "ms | patch存圖 " << (long)patch_ms << "ms (" << saved.load() << " 張) | overlay存圖 "
              << (long)ov_ms << "ms"
              << (opt.save_patches ? "" : " [跳過 patch]")
              << (opt.save_overlay ? "" : " [跳過 overlay]")
              << (skip_overlay_no_defect ? " [跳過 overlay：0 缺陷]" : "")
              << (opt.max_patches >= 0 ? (" [限 " + std::to_string(opt.max_patches) + " 張]") : "")
              << "\n";
    if (sv_prof) {
        sv_log = sv_ms(svt);
        std::printf("[SAVEPROF] %s total=%.2f dir=%.2f clean=%.2f dm=%.2f json=%.2f xml=%.2f crop=%.2f patch=%.2f(%d) ovl=%.2f ioi=%.2f(%d) log=%.2f\n",
                    basename.c_str(), sv_ms(sv0), sv_dir, sv_clean, sv_dm, sv_json, sv_xml, crop_ms, patch_ms,
                    (int)tasks.size(), ov_ms, sv_ioi, ioi_saved, sv_log);
        std::fflush(stdout);
    }
    return saved.load();
}

}  // namespace ResultSaver
