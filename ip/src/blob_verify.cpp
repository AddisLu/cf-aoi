// blob_verify — Step E Blob 規則回歸（純 CPU，不需 CUDA / OpenCV；2026-12-06 舊版對照 B18–B23）
//   g++ -std=c++17 -O2 -Iip/src ip/src/blob_verify.cpp -o /tmp/blob_verify && /tmp/blob_verify
// 全 PASS 結束碼 0，任一 FAIL 為 1。
#include <chrono>
#include <cstdio>
#include <random>
#include <string>
#include <vector>

#include "blob_rules.h"

using defect_rules::BlobParams;

static int g_pass = 0, g_fail = 0;
static void check(const std::string& name, bool ok, const std::string& detail = "") {
    std::printf("[%s] %s%s%s\n", ok ? "PASS" : "FAIL", name.c_str(), detail.empty() ? "" : "  — ", detail.c_str());
    (ok ? g_pass : g_fail)++;
}

static int g_label = 0;
static DefectInfo blob(float cx, float cy, int size, bool bright, int w = 0, int h = 0) {
    DefectInfo d{};
    d.label = ++g_label * 100;
    d.center_x = cx; d.center_y = cy; d.size = size; d.is_bright = bright ? 1 : 0;
    d.avg_brightness = bright ? 200.0f : 30.0f;
    if (w <= 0) w = 1;
    if (h <= 0) h = 1;
    d.min_x = (int)cx - w / 2; d.max_x = d.min_x + w - 1;
    d.min_y = (int)cy - h / 2; d.max_y = d.min_y + h - 1;
    return d;
}

int main() {
    std::printf("=== blob_verify：Blob 形狀排除 / 合併 / 大小過濾（舊版順序）===\n");

    {   // 全 0 → 原樣
        std::vector<DefectInfo> v = {blob(10, 10, 3, true), blob(12, 10, 2, true)};
        auto before = v;
        defect_rules::apply_blob(v, BlobParams{});
        check("參數全 0 → 原樣（不改結果）", v.size() == 2 && v[0].label == before[0].label && v[1].label == before[1].label);
    }
    {   // 大缺陷不再被丟（GPU 300 px 上限已拿掉；MaxSize 0 = 不限）
        std::vector<DefectInfo> v = {blob(500, 500, 5000, false, 80, 80)};
        BlobParams p; p.min_size = 80;
        defect_rules::apply_blob(v, p);
        check("面積 5000 的大缺陷、MaxSize 0 → 保留", v.size() == 1 && v[0].size == 5000);
        v = {blob(500, 500, 5000, false, 80, 80)};
        p.max_size = 100000;
        defect_rules::apply_blob(v, p);
        check("面積 5000、MaxSize 100000（舊版預設）→ 保留", v.size() == 1);
        v = {blob(500, 500, 5000, false, 80, 80)};
        p.max_size = 4000;
        defect_rules::apply_blob(v, p);
        check("面積 5000、MaxSize 4000 → 丟", v.empty());
    }
    {   // 先合併、再濾大小：碎裂型缺陷
        std::vector<DefectInfo> v = {blob(100, 100, 50, false), blob(103, 100, 50, false)};
        BlobParams p; p.min_size = 80; p.all_merge = 5;
        defect_rules::apply_blob(v, p);
        check("兩塊 50 px 碎片相距 3、合併距離 5、MinSize 80 → 合成 100 保留（原本先濾大小會兩塊都丟）",
              v.size() == 1 && v[0].size == 100 && v[0].merge_type == 3,
              "n=" + std::to_string(v.size()) + (v.empty() ? "" : " size=" + std::to_string(v[0].size)));
    }
    {   // 不連鎖：種子只吸收離自己原始中心 < 距離的
        std::vector<DefectInfo> v = {blob(0, 0, 30, true), blob(4, 0, 20, true), blob(8, 0, 10, true)};
        BlobParams p; p.bright_merge = 5;
        defect_rules::apply_blob(v, p);
        bool ok = v.size() == 2;
        int merged = -1, single = -1;
        for (size_t i = 0; i < v.size(); ++i) (v[i].merge_type == 1 ? merged : single) = (int)i;
        ok = ok && merged >= 0 && single >= 0 && v[merged].size == 50 && v[single].size == 10;
        check("不連鎖合併：A–B 距 4 合併、C 距 A 8 不併（原本 union-find 會三顆連成一顆）", ok,
              "n=" + std::to_string(v.size()));
    }
    {   // 距離是嚴格小於
        std::vector<DefectInfo> v = {blob(0, 0, 10, true), blob(5, 0, 10, true)};
        BlobParams p; p.all_merge = 5;
        defect_rules::apply_blob(v, p);
        check("中心距 = 距離（5 vs 5）→ 不合併（舊版 <，原本 ≤）", v.size() == 2);
        v = {blob(0, 0, 10, true), blob(1, 0, 10, true)};
        p.all_merge = 1;
        defect_rules::apply_blob(v, p);
        check("舊版預設距離 1：相鄰 1 px → 不合併（只有同中心才併）", v.size() == 2);
    }
    {   // 亮 / 暗分開合併，全部合併才跨類型
        std::vector<DefectInfo> v = {blob(0, 0, 10, true), blob(2, 0, 10, false)};
        BlobParams p; p.bright_merge = 5; p.dark_merge = 5;
        defect_rules::apply_blob(v, p);
        check("亮暗各自合併距離 5：亮暗不互併", v.size() == 2);
        v = {blob(0, 0, 10, true), blob(2, 0, 8, false)};
        p.all_merge = 5;
        defect_rules::apply_blob(v, p);
        check("全部合併距離 5：亮暗合成一顆 PointMergeAll（原本只合同類型）",
              v.size() == 1 && v[0].merge_type == 3 && v[0].size == 18 && v[0].is_bright == 1);
        v = {blob(0, 0, 10, true), blob(3, 0, 10, true), blob(1, 0, 4, false)};
        p = BlobParams{}; p.bright_merge = 5;
        defect_rules::apply_blob(v, p);
        int nb = 0, nd = 0;
        for (auto& d : v) (d.merge_type == 1 ? nb : nd)++;
        check("亮合併距離 5：兩亮併成 PointMergeBright、暗的不動", v.size() == 2 && nb == 1 && nd == 1);
    }
    {   // 合併中心 = 面積加權、舊版捨入（銀行家）；外框聯集
        std::vector<DefectInfo> v = {blob(10, 0, 30, true, 3, 3), blob(14, 0, 10, true, 3, 3)};
        BlobParams p; p.all_merge = 5;
        defect_rules::apply_blob(v, p);
        bool ok = v.size() == 1 && v[0].center_x == 11.0f && v[0].min_x == 9 && v[0].max_x == 15;
        check("合併中心 = 面積加權（30@10 + 10@14 → 11）、外框聯集", ok,
              v.empty() ? "" : "cx=" + std::to_string(v[0].center_x));
    }
    {   // 形狀排除
        DefectInfo line = blob(100, 100, 150, false, 150, 1);
        line.perimeter = 2 * 150 + 2; line.feret_max = 150.0f; line.feret_min = 1.0f;
        DefectInfo sq = blob(300, 300, 100, false, 10, 10);
        sq.perimeter = 40; sq.feret_max = 14.1f; sq.feret_min = 10.0f;
        check("伸長比：1×150 直線 = 150、10×10 方塊 = 1",
              std::abs(defect_rules::blob_elongation_of(line) - 150.0) < 1e-6 &&
              std::abs(defect_rules::blob_elongation_of(sq) - 1.0) < 1e-6);
        std::vector<DefectInfo> v = {line, sq};
        BlobParams p; p.elongation = 100;
        defect_rules::apply_blob(v, p);
        check("BlobElongation 100（舊版預設）：直線 150 排除、方塊保留", v.size() == 1 && v[0].size == 100);
        v = {line, sq};
        p = BlobParams{}; p.feret_elong = 100;
        defect_rules::apply_blob(v, p);
        check("BlobFeretElong 100：直線 150/1 排除、方塊保留", v.size() == 1 && v[0].size == 100);
        DefectInfo scratch = blob(500, 500, 60, false, 60, 1);
        scratch.perimeter = 122; scratch.feret_max = 60.0f; scratch.feret_min = 1.0f;
        v = {scratch};
        p = BlobParams{}; p.elongation = 100; p.feret_elong = 100; p.min_size = 20;
        defect_rules::apply_blob(v, p);
        check("60 px 細長刮傷（伸長比 60 < 100）→ 保留（原本 GPU 長寬比 > 8 就丟）", v.size() == 1);
        DefectInfo nofeat = blob(10, 10, 200, false, 200, 1);   // 沒算形狀（兩段式 CPU 路徑）
        v = {nofeat};
        defect_rules::apply_blob(v, p);
        check("沒算形狀的 blob → 不做形狀排除", v.size() == 1);
    }
    {   // 效能 + 決定性：1 萬顆
        std::mt19937 rng(12345);
        std::uniform_real_distribution<float> ux(0, 8000), uy(0, 5000);
        std::uniform_int_distribution<int> us(1, 120), ub(0, 1);
        std::vector<DefectInfo> base;
        for (int i = 0; i < 10000; ++i) base.push_back(blob(ux(rng), uy(rng), us(rng), ub(rng) == 1, 5, 5));
        BlobParams p; p.min_size = 80; p.max_size = 100000; p.all_merge = 30; p.bright_merge = 20; p.dark_merge = 20;
        auto a = base, b = base;
        auto t0 = std::chrono::steady_clock::now();
        defect_rules::apply_blob(a, p);
        double ms = std::chrono::duration<double, std::milli>(std::chrono::steady_clock::now() - t0).count();
        defect_rules::apply_blob(b, p);
        bool same = a.size() == b.size();
        for (size_t i = 0; same && i < a.size(); ++i)
            same = a[i].label == b[i].label && a[i].size == b[i].size && a[i].center_x == b[i].center_x &&
                   a[i].center_y == b[i].center_y && a[i].merge_type == b[i].merge_type;
        check("1 萬顆、三種合併全開：兩次結果完全相同", same, "剩 " + std::to_string(a.size()) + " 顆");
        check("1 萬顆處理時間 < 50 ms（原本 O(n²) 秒級）", ms < 50.0, std::to_string(ms) + " ms");
        std::vector<DefectInfo> small;
        for (int i = 0; i < 50; ++i) small.push_back(blob(ux(rng), uy(rng), us(rng), ub(rng) == 1, 5, 5));
        t0 = std::chrono::steady_clock::now();
        for (int k = 0; k < 100; ++k) { auto c = small; defect_rules::apply_blob(c, p); }
        double per = std::chrono::duration<double, std::milli>(std::chrono::steady_clock::now() - t0).count() / 100.0;
        check("正常量（50 顆）每次 < 0.2 ms", per < 0.2, std::to_string(per) + " ms");
    }

    {   // 預篩不改結果：隨機密集資料、隨機參數，有 / 無預篩逐筆相同
        std::mt19937 rng(777);
        int bad = 0, trials = 400;
        for (int t = 0; t < trials; ++t) {
            std::uniform_real_distribution<float> uc(0, 60);
            std::uniform_int_distribution<int> us(1, 60), ub(0, 1), um(0, 8), umin(0, 90);
            std::vector<DefectInfo> base;
            int n = 20 + (int)(rng() % 200);
            for (int i = 0; i < n; ++i) base.push_back(blob(uc(rng), uc(rng), us(rng), ub(rng) == 1, 3, 3));
            BlobParams p; p.min_size = umin(rng); p.all_merge = um(rng); p.bright_merge = um(rng); p.dark_merge = um(rng);
            if (rng() % 3 == 0) p.all_merge = 0;
            auto a = base, b = base;
            defect_rules::apply_blob(a, p);
            p.no_prefilter = true;
            defect_rules::apply_blob(b, p);
            bool same = a.size() == b.size();
            for (size_t i = 0; same && i < a.size(); ++i)
                same = a[i].label == b[i].label && a[i].size == b[i].size && a[i].center_x == b[i].center_x &&
                       a[i].center_y == b[i].center_y && a[i].merge_type == b[i].merge_type && a[i].min_x == b[i].min_x;
            if (!same) ++bad;
        }
        check("預篩孤立小點不改結果（隨機 400 組密集資料 × 隨機距離 / MinSize）", bad == 0, std::to_string(bad) + " 組不同");
    }
    {   // 實際分布：大量 1–2 px 雜訊 + 少數真缺陷，舊版預設參數（Min 80、三種距離 1）
        std::mt19937 rng(99);
        std::uniform_real_distribution<float> ux(0, 8000), uy(0, 5000);
        std::vector<DefectInfo> base;
        for (int i = 0; i < 9950; ++i) base.push_back(blob(ux(rng), uy(rng), 1 + (int)(rng() % 2), rng() % 2 == 0, 1, 1));
        for (int i = 0; i < 50; ++i) base.push_back(blob(ux(rng), uy(rng), 80 + (int)(rng() % 200), rng() % 2 == 0, 12, 12));
        BlobParams p; p.min_size = 80; p.max_size = 100000; p.all_merge = 1; p.bright_merge = 1; p.dark_merge = 1;
        auto t0 = std::chrono::steady_clock::now();
        int reps = 20;
        size_t left = 0;
        for (int k = 0; k < reps; ++k) { auto c = base; defect_rules::apply_blob(c, p); left = c.size(); }
        double per = std::chrono::duration<double, std::milli>(std::chrono::steady_clock::now() - t0).count() / reps;
        check("9950 顆雜訊 + 50 顆真缺陷、舊版預設參數：每次 < 2 ms", per < 2.0 && left == 50,
              std::to_string(per) + " ms，剩 " + std::to_string(left));
    }

    std::printf("\n結果: PASS %d / FAIL %d (共 %d)%s\n", g_pass, g_fail, g_pass + g_fail, g_fail ? "" : " — ALL PASS");
    return g_fail ? 1 : 0;
}
