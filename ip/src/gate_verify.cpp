/**
 * gate_verify.cpp — 三域守門（algo-domain-gate，ip/CLAUDE.md 不變式 9）回歸測試
 *
 * 純 CPU：不需 GPU / CUDA / OpenCV，只連結 config/zone_config_adapter.cpp。
 * 驗證 from_recipe_xml(_content) 的守門判定：
 *   - 合法 DIV(mode0) / SUB(mode1) / DIV-voting 融合(mode2) 配方都能載入，algo_mode 與閾值正確
 *   - mode0 標 DIV 但 DarkThreshold<0 → 拒載
 *   - mode2 比值域錯（需 BTH>1>DTH>0）→ 拒載
 *   - mode1 SUB DarkThreshold≥0（需 DTH<0<BTH）→ 拒載
 *   - 判不出演算法域 → 拒載
 *   - 「掛 DIV 字串、實為 SUB 值」→ 拒載（舊守門被騙過的靜默假 PASS 案）
 *   - 自動調參產出格式（Awc_None + AlgorithmCompare=DIV，tools/autotune/recipe_writer.py）→ 可載入
 *   - 拒載訊息寫明 zone 編號、實際值與預期範圍
 *
 * 編譯（CMake）：cmake --build <build> --target gate_verify
 * 編譯（免 CMake / 免 CUDA，任一台有 g++ 即可）：
 *   g++ -std=c++17 -O2 -Iip/src -Iip/src/config \
 *       ip/src/gate_verify.cpp ip/src/config/zone_config_adapter.cpp -o gate_verify
 * 執行：
 *   ./gate_verify                         # 內建案例
 *   ./gate_verify recipes/DEFAULT/IP0/RecipeInfo.xml [更多 RecipeInfo.xml ...]
 *                                         # 另外逐一確認既有配方檔「仍可載入」（新守門不誤拒合法配方）
 * 結束碼：全部 PASS = 0，任一 FAIL = 1。
 */

#include <algorithm>
#include <cstdio>
#include <iostream>
#include <sstream>
#include <string>
#include <utility>
#include <vector>

#include "config/zone_config_adapter.h"

// ── 測試框架 ─────────────────────────────────────────────────────────────────

static int g_pass = 0, g_fail = 0;

static void check(const std::string& name, bool cond, const std::string& detail) {
    (cond ? g_pass : g_fail)++;
    printf("[%s] %s\n  %s\n", cond ? "PASS" : "FAIL", name.c_str(), detail.c_str());
}

// from_recipe_xml_content 每個 zone 會印一行 [ZoneConfig] 到 stdout；測試時靜音，保持輸出只剩 PASS/FAIL。
struct MuteCout {
    std::ostringstream sink;
    std::streambuf* old;
    MuteCout() : old(std::cout.rdbuf(sink.rdbuf())) {}
    ~MuteCout() { std::cout.rdbuf(old); }
};

struct LoadOutcome {
    bool ok = false;
    std::vector<ZoneConfig> zones;
    std::string err;     // RecipeError 訊息
    bool other_exc = false;
};

static LoadOutcome load_xml(const std::string& xml) {
    LoadOutcome o;
    MuteCout mute;
    try {
        o.zones = ZoneConfigAdapter::from_recipe_xml_content(xml);
        o.ok = true;
    } catch (const RecipeError& e) {
        o.err = e.what();
    } catch (const std::exception& e) {
        o.err = e.what();
        o.other_exc = true;
    }
    return o;
}

static LoadOutcome load_file(const std::string& path) {
    LoadOutcome o;
    MuteCout mute;
    try {
        o.zones = ZoneConfigAdapter::from_recipe_xml(path);
        o.ok = true;
    } catch (const RecipeError& e) {
        o.err = e.what();
    } catch (const std::exception& e) {
        o.err = e.what();
        o.other_exc = true;
    }
    return o;
}

static bool has(const std::string& s, const std::string& needle) {
    return s.find(needle) != std::string::npos;
}

// 截前 n bytes 但不切斷 UTF-8 多位元組字元（訊息含中文）。
static std::string utf8_head(const std::string& s, size_t n) {
    if (s.size() <= n) return s;
    while (n > 0 && (static_cast<unsigned char>(s[n]) & 0xC0) == 0x80) --n;
    return s.substr(0, n) + "…";
}

static std::string fmt(float v) { std::ostringstream o; o << v; return o.str(); }

// ── 配方產生器 ───────────────────────────────────────────────────────────────

struct Roi {
    std::string awc;        // 空字串 = 不寫 <M_AlgorithmWayCompare>
    std::string cmp;        // 空字串 = 不寫 <AlgorithmCompare>
    std::string dark;
    std::string bright;
    int pitch_x = 26, pitch_y = 19;
    std::string extra;      // 其他欄位（PitchTime/ChooseAmount/BlobMinSize…）

    Roi(std::string a, std::string c, std::string d, std::string b,
        int px = 26, int py = 19, std::string ex = "")
        : awc(std::move(a)), cmp(std::move(c)), dark(std::move(d)), bright(std::move(b)),
          pitch_x(px), pitch_y(py), extra(std::move(ex)) {}
};

static std::string roi_xml(const Roi& r) {
    std::string s = "    <DetectRoi>\n"
                    "      <StartX>-1</StartX><StartY>-1</StartY><EndX>-1</EndX><EndY>-1</EndY>\n"
                    "      <DarkThreshold>" + r.dark + "</DarkThreshold>\n"
                    "      <BrightThreshold>" + r.bright + "</BrightThreshold>\n"
                    "      <AlgorithmWay>8-Way-Star</AlgorithmWay>\n";
    if (!r.cmp.empty()) s += "      <AlgorithmCompare>" + r.cmp + "</AlgorithmCompare>\n";
    if (!r.awc.empty()) s += "      <M_AlgorithmWayCompare>" + r.awc + "</M_AlgorithmWayCompare>\n";
    s += "      <PitchX>" + std::to_string(r.pitch_x) + "</PitchX><PitchY>" + std::to_string(r.pitch_y) + "</PitchY>\n"
         "      <SearchX>1</SearchX><SearchY>1</SearchY>\n" + r.extra +
         "    </DetectRoi>\n";
    return s;
}

static std::string recipe(const std::vector<Roi>& rois, const std::string& name = "GATE") {
    std::string s = "<?xml version=\"1.0\" encoding=\"utf-8\"?>\n<Recipe>\n"
                    "  <RecipeName>" + name + "</RecipeName>\n"
                    "  <M_AlignRoi><AlignEnable>false</AlignEnable></M_AlignRoi>\n"
                    "  <DetectRoiList>\n";
    for (const auto& r : rois) s += roi_xml(r);
    s += "  </DetectRoiList>\n  <DetectIoiList />\n</Recipe>\n";
    return s;
}

// tools/autotune/recipe_writer.py::detect_roi 的實際輸出格式（逐欄照抄；METHODS 三種）。
static std::string autotune_roi(const std::string& preproc, int smooth2, const std::string& dark,
                                const std::string& bright, const std::string& compare,
                                const std::string& awc, int pitch_time, int choose, int multiscale,
                                int x0, int x1) {
    return "    <DetectRoi>\n"
           "      <StartX>" + std::to_string(x0) + "</StartX>\n"
           "      <StartY>100</StartY>\n"
           "      <EndX>" + std::to_string(x1) + "</EndX>\n"
           "      <EndY>4900</EndY>\n"
           "      <M_ImagePreproc>" + preproc + "</M_ImagePreproc>\n"
           "      <SmoothTimes>0</SmoothTimes>\n"
           "      <SmoothTimes2>" + std::to_string(smooth2) + "</SmoothTimes2>\n"
           "      <DarkThreshold>" + dark + "</DarkThreshold>\n"
           "      <BrightThreshold>" + bright + "</BrightThreshold>\n"
           "      <SobelDetectEnable>false</SobelDetectEnable>\n"
           "      <SobelSmoothTimes>1</SobelSmoothTimes>\n"
           "      <SobelSmoothTimes2>0</SobelSmoothTimes2>\n"
           "      <SobelDarkThreshold>-20</SobelDarkThreshold>\n"
           "      <SobelBrightThreshold>20</SobelBrightThreshold>\n"
           "      <AlgorithmWay>8-Way-Star</AlgorithmWay>\n"
           "      <AlgorithmCompare>" + compare + "</AlgorithmCompare>\n"
           "      <M_AlgorithmWayCompare>" + awc + "</M_AlgorithmWayCompare>\n"
           "      <Adjustment />\n"
           "      <PitchTime>" + std::to_string(pitch_time) + "</PitchTime>\n"
           "      <ChooseAmount>" + std::to_string(choose) + "</ChooseAmount>\n"
           "      <EnableMultiscale>" + std::to_string(multiscale) + "</EnableMultiscale>\n"
           "      <PitchX>26</PitchX>\n"
           "      <PitchY>18</PitchY>\n"
           "      <SearchX>1</SearchX>\n"
           "      <SearchY>1</SearchY>\n"
           "      <EdgePassRatio>0.5</EdgePassRatio>\n"
           "      <EdgePassThreshold>32</EdgePassThreshold>\n"
           "      <BlobMaxSize>0</BlobMaxSize>\n"
           "      <BlobMinSize>0</BlobMinSize>\n"
           "      <BlobElongation>100</BlobElongation>\n"
           "      <BlobFeretElong>100</BlobFeretElong>\n"
           "      <BlobDarkMergeDistance>0</BlobDarkMergeDistance>\n"
           "      <BlobBrightMergeDistance>0</BlobBrightMergeDistance>\n"
           "      <BlobAllMergeDistance>0</BlobAllMergeDistance>\n"
           "    </DetectRoi>\n";
}

static std::string autotune_recipe(const std::string& rois) {
    return "<?xml version=\"1.0\" encoding=\"utf-8\"?>\n<Recipe>\n"
           "  <M_AlignRoi>\n    <AlignEnable>false</AlignEnable>\n    <AlignResultSave>true</AlignResultSave>\n"
           "    <PatternPath />\n    <ReferX>-1</ReferX>\n    <ReferY>-1</ReferY>\n"
           "    <SearchWidth>1000</SearchWidth>\n    <SearchHeight>1000</SearchHeight>\n  </M_AlignRoi>\n"
           "  <DetectRoiList>\n" + rois + "  </DetectRoiList>\n"
           "  <DetectIoiList>\n    <DetectIoi>\n      <StartX>0</StartX>\n      <StartY>0</StartY>\n"
           "      <EndX>100</EndX>\n      <EndY>100</EndY>\n    </DetectIoi>\n  </DetectIoiList>\n</Recipe>\n";
}

// ── 斷言輔助 ─────────────────────────────────────────────────────────────────

static void expect_load(const std::string& name, const std::string& xml, int want_mode,
                        float want_bth, float want_dth) {
    LoadOutcome o = load_xml(xml);
    bool ok = o.ok && o.zones.size() == 1 && o.zones[0].algo_mode == want_mode &&
              o.zones[0].BTH == want_bth && o.zones[0].DTH == want_dth;
    std::string d = o.ok ? ("載入 " + std::to_string(o.zones.size()) + " zone，algo_mode=" +
                            std::to_string(o.zones.empty() ? -1 : o.zones[0].algo_mode) +
                            (o.zones.empty() ? "" : " BTH=" + fmt(o.zones[0].BTH) + " DTH=" + fmt(o.zones[0].DTH)) +
                            "（預期 mode " + std::to_string(want_mode) + " BTH=" + fmt(want_bth) +
                            " DTH=" + fmt(want_dth) + "）")
                         : ("被拒：" + o.err);
    check(name, ok, d);
}

// 預期拒載：必須是 RecipeError，且訊息含所有 must_have 片段（zone 編號、實際值、預期範圍）。
static void expect_reject(const std::string& name, const std::string& xml,
                          const std::vector<std::string>& must_have) {
    LoadOutcome o = load_xml(xml);
    bool ok = !o.ok && !o.other_exc;
    std::string missing;
    for (const auto& m : must_have)
        if (!has(o.err, m)) { ok = false; missing += " [" + m + "]"; }
    std::string d;
    if (o.ok) d = "✗ 竟然載入成功（algo_mode=" + std::to_string(o.zones.empty() ? -1 : o.zones[0].algo_mode) +
                  "）= 靜默假 PASS 漏洞";
    else if (o.other_exc) d = "✗ 丟的不是 RecipeError：" + o.err;
    else if (!missing.empty()) d = "✗ 拒載但訊息缺少:" + missing + "\n  訊息：" + o.err;
    else d = "拒載 ✓  " + utf8_head(o.err, 220);
    check(name, ok, d);
}

// ── 測試案例 ─────────────────────────────────────────────────────────────────

static void run_legal_cases() {
    printf("\n── 合法配方：三域都能載入 ──\n");
    // mode0 DIV：無 awc + AlgorithmCompare=DIV
    expect_load("合法 DIV（AlgorithmCompare=DIV、無 awc）→ mode0",
                recipe({{"", "DIV", "0.6", "1.4"}}), 0, 1.4f, 0.6f);
    // mode0 DIV：awc 含 div 但無投票標記
    expect_load("合法 DIV（M_AlgorithmWayCompare=Awc_Div）→ mode0",
                recipe({{"Awc_Div", "", "0.55", "1.55"}}), 0, 1.55f, 0.55f);
    // mode1 SUB
    expect_load("合法 SUB（Awc_8_Way_Star_Sub，-16/+17）→ mode1",
                recipe({{"Awc_8_Way_Star_Sub", "SUB", "-16", "17",
                         26, 19, "<PitchTime>2</PitchTime><ChooseAmount>13</ChooseAmount>\n"}}), 1, 17.0f, -16.0f);
    expect_load("合法 SUB（legacy Awc_4_Way_Arrow_Sub，-8/+9）→ mode1",
                recipe({{"Awc_4_Way_Arrow_Sub", "", "-8", "9"}}), 1, 9.0f, -8.0f);
    // mode2 融合
    expect_load("合法融合（Awc_8_Way_Star_Div，0.6/1.4）→ mode2",
                recipe({{"Awc_8_Way_Star_Div", "DIV", "0.6", "1.4",
                         26, 19, "<PitchTime>2</PitchTime><ChooseAmount>13</ChooseAmount>\n"}}), 2, 1.4f, 0.6f);
    expect_load("合法融合（legacy Awc_2_Way_UD_Div，0.7/1.3）→ mode2",
                recipe({{"Awc_2_Way_UD_Div", "", "0.7", "1.3"}}), 2, 1.3f, 0.7f);
    // 調參極端值：run_glass 單邊掃描用 {dark 0.01, bright 9.0}（仍在 BTH>1>DTH>0 內）
    expect_load("融合邊緣合法值（DTH=0.01、BTH=9）→ mode2",
                recipe({{"Awc_8_Way_Star_Div", "DIV", "0.01", "9.0"}}), 2, 9.0f, 0.01f);

    // 多 zone 三域混用
    {
        LoadOutcome o = load_xml(recipe({{"", "DIV", "0.6", "1.4"},
                                         {"Awc_8_Way_Star_Sub", "", "-16", "17"},
                                         {"Awc_8_Way_Star_Div", "", "0.6", "1.4"}}));
        bool ok = o.ok && o.zones.size() == 3 && o.zones[0].algo_mode == 0 &&
                  o.zones[1].algo_mode == 1 && o.zones[2].algo_mode == 2;
        check("多 zone 三域混用（DIV / SUB / 融合）全部載入", ok,
              o.ok ? ("zones=" + std::to_string(o.zones.size()) + " modes=" +
                      (o.zones.size() == 3 ? std::to_string(o.zones[0].algo_mode) + "/" +
                       std::to_string(o.zones[1].algo_mode) + "/" + std::to_string(o.zones[2].algo_mode) : "?"))
                   : ("被拒：" + o.err));
    }
}

static void run_autotune_cases() {
    printf("\n── 自動調參產出格式（tools/autotune/recipe_writer.py METHODS）──\n");
    // 'div'：Awc_None + AlgorithmCompare=DIV（自動調參預設，也是 recipes/DEFAULT 的格式）
    {
        std::string xml = autotune_recipe(
            autotune_roi("Ip_None", 0, "0.642", "1.43", "DIV", "Awc_None", 3, -1, 0, 100, 2000) +
            autotune_roi("Ip_None", 0, "0.61", "1.47", "DIV", "Awc_None", 3, -1, 0, 2100, 4000));
        LoadOutcome o = load_xml(xml);
        bool ok = o.ok && o.zones.size() == 2 && o.zones[0].algo_mode == 0 && o.zones[1].algo_mode == 0 &&
                  o.zones[0].DTH == 0.642f && o.zones[1].BTH == 1.47f;
        check("自動調參 div（Awc_None + AlgorithmCompare=DIV，2 晶片）→ 載入 mode0", ok,
              o.ok ? ("zones=" + std::to_string(o.zones.size()) + " mode=" +
                      std::to_string(o.zones.empty() ? -1 : o.zones[0].algo_mode))
                   : ("被拒：" + o.err));
    }
    // run_glass 單邊掃描的極端門檻（mode0：暗掃 bright=9.0、亮掃 dark=0.01）
    {
        std::string xml = autotune_recipe(
            autotune_roi("Ip_None", 0, "0.01", "1.2", "DIV", "Awc_None", 3, -1, 0, 100, 2000) +
            autotune_roi("Ip_None", 0, "0.4", "9.0", "DIV", "Awc_None", 3, -1, 0, 2100, 4000));
        LoadOutcome o = load_xml(xml);
        check("自動調參 div 掃描極端門檻（0.01 / 9.0）→ 載入", o.ok && o.zones.size() == 2,
              o.ok ? "zones=2" : ("被拒：" + o.err));
    }
    // 'sub'：T550 生產參數（Awc_8_Way_Star_Sub、AlgorithmCompare=SUB、Ip_Remap）
    {
        std::string xml = autotune_recipe(
            autotune_roi("Ip_Remap", 1, "-16.1", "17.3", "SUB", "Awc_8_Way_Star_Sub", 2, 13, 0, 100, 2000));
        LoadOutcome o = load_xml(xml);
        bool ok = o.ok && o.zones.size() == 1 && o.zones[0].algo_mode == 1 && o.zones[0].preproc_remap &&
                  o.zones[0].pitch_times == 2 && o.zones[0].choose_amount == 13;
        check("自動調參 sub（Awc_8_Way_Star_Sub + Ip_Remap）→ 載入 mode1", ok,
              o.ok ? ("mode=" + std::to_string(o.zones[0].algo_mode)) : ("被拒：" + o.err));
    }
    // 'divvote'：Awc_8_Way_Star_Div + AlgorithmCompare=DIV + EnableMultiscale=1
    {
        std::string xml = autotune_recipe(
            autotune_roi("Ip_None", 0, "0.6", "1.4", "DIV", "Awc_8_Way_Star_Div", 2, 13, 1, 100, 2000));
        LoadOutcome o = load_xml(xml);
        bool ok = o.ok && o.zones.size() == 1 && o.zones[0].algo_mode == 2 && o.zones[0].enable_multiscale == 1;
        check("自動調參 divvote（Awc_8_Way_Star_Div + EnableMultiscale=1）→ 載入 mode2", ok,
              o.ok ? ("mode=" + std::to_string(o.zones[0].algo_mode)) : ("被拒：" + o.err));
    }
}

// 舊版對照 B14（2026-12-06）：ChooseAmount ≤0 = 全部路（8×PitchTime）、> 總路數夾到總路數（舊版 CUDA_Kernel.cu:2761-2764）
static void run_choose_amount_cases() {
    printf("\n── ChooseAmount 語意對齊舊版 ──\n");
    struct C { const char* awc; const char* dark; const char* bright; int pt; int choose; int want; };
    const C cs[] = {
        {"Awc_8_Way_Star_Sub", "-16", "17",  2,  -1, 16},   // 舊版預設 -1 → 全部 16 路（原本變 1 = 任一路，最鬆）
        {"Awc_8_Way_Star_Sub", "-16", "17",  3,   0, 24},
        {"Awc_8_Way_Star_Sub", "-16", "17",  2,  99, 16},   // 超過總路數 → 夾到 16（原本永遠不觸發）
        {"Awc_8_Way_Star_Sub", "-16", "17",  2,  13, 13},   // 自動調參 / T550 生產值不變
        {"Awc_8_Way_Star_Div", "0.6", "1.4", 2,  -1, 16},
        {"Awc_8_Way_Star_Div", "0.6", "1.4", 1,   9,  8},
        {"Awc_8_Way_Star_Div", "0.6", "1.4", 2,  13, 13},
    };
    for (const auto& c : cs) {
        std::string extra = "<PitchTime>" + std::to_string(c.pt) + "</PitchTime><ChooseAmount>" +
                            std::to_string(c.choose) + "</ChooseAmount>\n";
        LoadOutcome o = load_xml(recipe({{c.awc, "", c.dark, c.bright, 26, 19, extra}}));
        bool ok = o.ok && o.zones.size() == 1 && o.zones[0].choose_amount == c.want;
        std::string name = std::string(c.awc) + " PitchTime=" + std::to_string(c.pt) + " ChooseAmount=" +
                           std::to_string(c.choose) + " → " + std::to_string(c.want);
        check(name, ok, o.ok ? ("choose_amount=" + std::to_string(o.zones.empty() ? -999 : o.zones[0].choose_amount))
                             : ("被拒：" + o.err));
    }
}

// 2026-12-06 舊版對照 B20–B22：Blob 7 欄全讀入（沒寫 = 0 = 關）
static void run_blob_field_cases() {
    printf("\n── Blob 欄位讀入 ──\n");
    std::string extra = "<BlobMinSize>80</BlobMinSize><BlobMaxSize>100000</BlobMaxSize><BlobElongation>100</BlobElongation>"
                        "<BlobFeretElong>50.5</BlobFeretElong><BlobDarkMergeDistance>3</BlobDarkMergeDistance>"
                        "<BlobBrightMergeDistance>4</BlobBrightMergeDistance><BlobAllMergeDistance>1.9</BlobAllMergeDistance>\n";
    LoadOutcome o = load_xml(recipe({{"", "DIV", "0.6", "1.4", 26, 19, extra}}));
    bool ok = o.ok && o.zones.size() == 1;
    if (ok) {
        const auto& z = o.zones[0];
        ok = z.blob_min_size == 80 && z.blob_max_size == 100000 && z.blob_elongation == 100.0f &&
             z.blob_feret_elong == 50.5f && z.blob_dark_merge_distance == 3 && z.blob_bright_merge_distance == 4 &&
             z.blob_merge_distance == 1;   // 1.9 → 1（舊版 double 轉 int 截斷）
    }
    check("Blob 7 欄全讀入（AllMerge 1.9 截成 1，同舊版）", ok, o.ok ? "" : ("被拒：" + o.err));
    LoadOutcome o2 = load_xml(recipe({{"", "DIV", "0.6", "1.4"}}));
    bool off = o2.ok && o2.zones.size() == 1 && o2.zones[0].blob_elongation == 0.0f && o2.zones[0].blob_feret_elong == 0.0f &&
               o2.zones[0].blob_bright_merge_distance == 0 && o2.zones[0].blob_dark_merge_distance == 0;
    check("沒寫 Blob 欄位 → 全關（不算形狀，速度不變）", off, "");
    LoadOutcome o3 = load_xml(recipe({{"Awc_8_Way_Star_Div", "DIV", "0.6", "1.4", 26, 19, "<EdgeMode>1</EdgeMode>\n"}}));
    LoadOutcome o4 = load_xml(recipe({{"Awc_8_Way_Star_Div", "DIV", "0.6", "1.4", 26, 19, "<EdgeMode>7</EdgeMode>\n"}}));
    check("EdgeMode 1 讀入、非 0/1 → 0、沒寫 → 0", o3.ok && o3.zones[0].edge_mode == 1 && o4.ok && o4.zones[0].edge_mode == 0 &&
          o2.zones[0].edge_mode == 0, "");
}

// 2026-12-06 同列順序統計 RowStat（algo_mode 3）：名稱含 "RowStat"；BTH / DTH 是相對對比 0–1
static void run_rowstat_cases() {
    printf("\n── RowStat 域 ──\n");
    LoadOutcome o = load_xml(recipe({{"Awc_RowStat", "", "0.10", "0.12", 26, 18, "<RowStatK>2.5</RowStatK><RowStatFloor>4</RowStatFloor><SmoothTimes2>1</SmoothTimes2>\n"}}));
    bool ok = o.ok && o.zones.size() == 1 && o.zones[0].algo_mode == 3 && o.zones[0].DTH == 0.10f && o.zones[0].BTH == 0.12f &&
              o.zones[0].rowstat_k == 2.5f && o.zones[0].rowstat_floor == 4 && o.zones[0].smooth_times2 == 1;
    check("RowStat（Awc_RowStat，0.10 / 0.12）→ mode3、K / Floor / 平滑讀入", ok, o.ok ? "" : ("被拒：" + o.err));
    LoadOutcome d = load_xml(recipe({{"Awc_RowStat", "", "0.10", "0.10"}}));
    check("RowStat 沒寫 K / Floor → 預設 2 / 3", d.ok && d.zones[0].rowstat_k == 2.0f && d.zones[0].rowstat_floor == 3, "");
    check("RowStat 沒寫 RowStatEdge → 預設 1（動態 ROI）", d.ok && d.zones[0].rowstat_edge == 1, "");
    check("RowStat 沒寫 RowStatSigmaK → 預設 0（只用固定下限）", d.ok && d.zones[0].rowstat_sigma_k == 0.0f, "");
    check("RowStat 沒寫 RowStatPhaseVeto → 預設 3", d.ok && d.zones[0].rowstat_veto == 3, "");
    LoadOutcome pv = load_xml(recipe({{"Awc_RowStat", "", "0.10", "0.10", 26, 18, "<RowStatPhaseVeto>0</RowStatPhaseVeto>\n"}}));
    check("RowStatPhaseVeto 0 → 關閉", pv.ok && pv.zones[0].rowstat_veto == 0, pv.ok ? "" : ("被拒：" + pv.err));
    LoadOutcome sk = load_xml(recipe({{"Awc_RowStat", "", "0.10", "0.10", 26, 18, "<RowStatSigmaK>5</RowStatSigmaK><RowStatFloor>3</RowStatFloor>\n"}}));
    check("RowStatSigmaK 5 / Floor 3 讀入", sk.ok && sk.zones[0].rowstat_sigma_k == 5.0f && sk.zones[0].rowstat_floor == 3, sk.ok ? "" : ("被拒：" + sk.err));
    LoadOutcome e0 = load_xml(recipe({{"Awc_RowStat", "", "0.10", "0.10", 26, 18, "<RowStatEdge>0</RowStatEdge>\n"}}));
    check("RowStatEdge 0 → 關閉動態 ROI", e0.ok && e0.zones[0].rowstat_edge == 0, e0.ok ? "" : ("被拒：" + e0.err));
    expect_reject("RowStat 掛 SUB 灰階差（-16 / +17）→ 拒載", recipe({{"Awc_RowStat", "", "-16", "17"}}), {"DetectRoi[0]", "RowStat"});
    expect_reject("RowStat 掛 DIV 比值（0.6 / 1.4）→ 拒載", recipe({{"Awc_RowStat", "", "0.6", "1.4"}}), {"DetectRoi[0]", "RowStat"});
    expect_reject("RowStat 門檻 0 → 拒載", recipe({{"Awc_RowStat", "", "0", "0.1"}}), {"DetectRoi[0]", "RowStat"});
    LoadOutcome pt = load_xml(recipe({{"Awc_RowStat", "", "0.10", "0.10", 26, 18, "<PitchTableX>25.75,25.72,25.64</PitchTableX><PitchTableW>8160</PitchTableW>\n"}}));
    check("RowStat 週期表讀入（3 節點、寬 8160）", pt.ok && pt.zones[0].pitch_table_n == 3 && pt.zones[0].pitch_table_w == 8160 &&
          pt.zones[0].pitch_table[0] == 25.75f && pt.zones[0].pitch_table[2] == 25.64f, "");
    LoadOutcome pb = load_xml(recipe({{"Awc_RowStat", "", "0.10", "0.10", 26, 18, "<PitchTableX>25.75,abc</PitchTableX><PitchTableW>8160</PitchTableW>\n"}}));
    check("RowStat 週期表格式錯 → 不用表（退回每張校準）", pb.ok && pb.zones[0].pitch_table_n == 0, "");
    LoadOutcome a4 = load_xml(recipe({{"Awc_4_Way_Arrow_Sub", "", "-8", "9"}}));
    check("legacy Awc_4_Way_Arrow_Sub（含 \"row\" 字樣）仍是 SUB mode1、不被當成 RowStat", a4.ok && a4.zones[0].algo_mode == 1, "");
}

static void run_reject_cases() {
    printf("\n── mode0 DIV：DarkThreshold<0 拒載 ──\n");
    expect_reject("mode0 DIV DTH=-0.1 → 拒載",
                  recipe({{"", "DIV", "-0.1", "1.4"}}), {"DetectRoi[0]", "-0.1", "DIV"});

    printf("\n── mode2 融合：比值域錯（需 BTH>1>DTH>0）拒載 ──\n");
    expect_reject("mode2 BTH=0.9（≤1）→ 拒載",
                  recipe({{"Awc_8_Way_Star_Div", "DIV", "0.6", "0.9"}}),
                  {"DetectRoi[0]", "BrightThreshold=0.9", "DarkThreshold=0.6", "BrightThreshold > 1 > DarkThreshold > 0"});
    expect_reject("mode2 BTH=1（邊界，非 >1）→ 拒載",
                  recipe({{"Awc_8_Way_Star_Div", "DIV", "0.6", "1"}}),
                  {"DetectRoi[0]", "BrightThreshold=1", "BrightThreshold > 1 > DarkThreshold > 0"});
    expect_reject("mode2 DTH=1.2（≥1）→ 拒載",
                  recipe({{"Awc_8_Way_Star_Div", "DIV", "1.2", "1.4"}}),
                  {"DetectRoi[0]", "DarkThreshold=1.2", "BrightThreshold > 1 > DarkThreshold > 0"});
    expect_reject("mode2 DTH=0（邊界，非 >0）→ 拒載",
                  recipe({{"Awc_8_Way_Star_Div", "DIV", "0", "1.4"}}),
                  {"DetectRoi[0]", "DarkThreshold=0", "BrightThreshold > 1 > DarkThreshold > 0"});
    expect_reject("mode2 DTH=nan → 拒載（NaN 不可溜過）",
                  recipe({{"Awc_8_Way_Star_Div", "DIV", "nan", "1.4"}}),
                  {"DetectRoi[0]", "BrightThreshold > 1 > DarkThreshold > 0"});
    expect_reject("mode2 legacy Awc_2_Way_RL_Div 掛 SUB 值（-16/+17）→ 拒載",
                  recipe({{"Awc_2_Way_RL_Div", "", "-16", "17"}}),
                  {"DetectRoi[0]", "Awc_2_Way_RL_Div", "DarkThreshold=-16", "BrightThreshold=17"});

    printf("\n── mode1 SUB：需 DTH<0<BTH，DTH≥0 拒載 ──\n");
    expect_reject("SUB DTH=0.6 / BTH=1.4（DIV 比值掛 SUB 標籤）→ 拒載",
                  recipe({{"Awc_8_Way_Star_Sub", "SUB", "0.6", "1.4"}}),
                  {"DetectRoi[0]", "DarkThreshold=0.6", "BrightThreshold=1.4", "DarkThreshold < 0 < BrightThreshold"});
    expect_reject("SUB DTH=0（邊界，非 <0）→ 拒載",
                  recipe({{"Awc_8_Way_Star_Sub", "SUB", "0", "17"}}),
                  {"DetectRoi[0]", "DarkThreshold=0", "DarkThreshold < 0 < BrightThreshold"});
    expect_reject("SUB BTH=-5（≤0）→ 拒載",
                  recipe({{"Awc_8_Way_Star_Sub", "SUB", "-16", "-5"}}),
                  {"DetectRoi[0]", "BrightThreshold=-5", "DarkThreshold < 0 < BrightThreshold"});

    printf("\n── 判不出演算法域 → 拒載 ──\n");
    expect_reject("awc=Awc_None、AlgorithmCompare 缺 → 拒載",
                  recipe({{"Awc_None", "", "0.6", "1.4"}}), {"DetectRoi[0]", "無法判定演算法域", "Awc_None"});
    expect_reject("awc 缺、AlgorithmCompare 缺 → 拒載",
                  recipe({{"", "", "0.6", "1.4"}}), {"DetectRoi[0]", "無法判定演算法域", "(缺)"});
    expect_reject("awc 缺、AlgorithmCompare=SUB（字串不可單獨判 SUB）→ 拒載",
                  recipe({{"", "SUB", "-16", "17"}}), {"DetectRoi[0]", "無法判定演算法域"});

    printf("\n── 「掛 DIV 字串、實為 SUB 值」→ 拒載（舊守門被騙的靜默假 PASS）──\n");
    expect_reject("AlgorithmCompare=DIV、無 awc、SUB 值（-16/+17）→ 拒載",
                  recipe({{"", "DIV", "-16", "17"}}), {"DetectRoi[0]", "DarkThreshold=-16", "DIV"});
    expect_reject("AlgorithmCompare=DIV + Awc_None、SUB 值（-16/+17）→ 拒載",
                  recipe({{"Awc_None", "DIV", "-16", "17"}}), {"DetectRoi[0]", "DarkThreshold=-16"});
    expect_reject("AlgorithmCompare=DIV + Awc_8_Way_Star_Div（融合）、SUB 值 → 拒載",
                  recipe({{"Awc_8_Way_Star_Div", "DIV", "-16", "17"}}),
                  {"DetectRoi[0]", "DarkThreshold=-16", "BrightThreshold=17"});

    printf("\n── 多 zone：一個壞就整份拒載，訊息指出是哪個 zone ──\n");
    expect_reject("zone0 合法 DIV、zone1 SUB DTH≥0 → 整份拒載且指名 DetectRoi[1]",
                  recipe({{"", "DIV", "0.6", "1.4"}, {"Awc_8_Way_Star_Sub", "", "0.6", "1.4"}}),
                  {"DetectRoi[1]", "DarkThreshold=0.6"});
    expect_reject("zone0、zone1 合法、zone2 融合錯配 → 整份拒載且指名 DetectRoi[2]",
                  recipe({{"", "DIV", "0.6", "1.4"}, {"Awc_8_Way_Star_Sub", "", "-16", "17"},
                          {"Awc_8_Way_Star_Div", "", "0.6", "0.95"}}),
                  {"DetectRoi[2]", "BrightThreshold=0.95"});

    printf("\n── 結構錯 ──\n");
    expect_reject("沒有任何 <DetectRoi> → 拒載",
                  "<Recipe><DetectRoiList></DetectRoiList></Recipe>", {"DetectRoi"});
}

static void run_file_cases(int argc, char** argv) {
    if (argc <= 1) return;
    printf("\n── 既有配方檔（命令列給的路徑，必須全部可載入）──\n");
    for (int i = 1; i < argc; ++i) {
        LoadOutcome o = load_file(argv[i]);
        std::string modes;
        for (const auto& z : o.zones) modes += (modes.empty() ? "" : ",") + std::to_string(z.algo_mode);
        check(std::string("既有配方可載入：") + argv[i], o.ok,
              o.ok ? ("zones=" + std::to_string(o.zones.size()) + " algo_mode=[" + modes + "]")
                   : ("被拒：" + o.err));
    }
}

int main(int argc, char** argv) {
    printf("=== gate_verify：三域守門回歸（不變式 9）===\n");
    run_legal_cases();
    run_autotune_cases();
    run_choose_amount_cases();
    run_blob_field_cases();
    run_rowstat_cases();
    run_reject_cases();
    run_file_cases(argc, argv);

    printf("\n==================================================\n");
    printf("結果: PASS %d / FAIL %d (共 %d) — %s\n", g_pass, g_fail, g_pass + g_fail,
           g_fail == 0 ? "ALL PASS" : "HAS FAIL");
    return g_fail > 0 ? 1 : 0;
}
