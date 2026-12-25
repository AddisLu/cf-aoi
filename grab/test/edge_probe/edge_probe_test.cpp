// EdgeProbe 單元測試（無相機 / RDMA）。
// g++ -std=c++17 -O2 -pthread -I src test/edge_probe/edge_probe_test.cpp -o /tmp/edge_probe_test && /tmp/edge_probe_test
#include "edge_probe.h"
#include <chrono>
#include <cstdio>
#include <random>
#include <thread>
static int fails = 0;
static void check(const char* name, bool ok, const std::string& d = "") {
    printf("  %s %s %s\n", ok ? "PASS" : "FAIL", name, d.c_str()); if (!ok) ++fails;
}
// 一台相機 n 張，前緣在 edge 行（<0 = 全背景）；帶雜訊
static void feed(EdgeProbe& p, uint16_t cam, int n, int edge, int bg, int glass, uint32_t w = 1024, uint32_t h = 5000) {
    std::mt19937 rng(cam + 1); std::uniform_int_distribution<int> noise(-6, 6);
    std::vector<uint8_t> img((size_t)w * h);
    for (int s = 0; s < n; ++s) {
        for (uint32_t y = 0; y < h; ++y) {
            const int v = edge >= 0 && (int)(s * h + y) >= edge ? glass : bg;
            for (uint32_t x = 0; x < w; ++x) img[(size_t)y * w + x] = (uint8_t)std::max(0, std::min(255, v + noise(rng)));
        }
        if (p.wants(cam, s)) p.on_frame(cam, img.data(), w, h);
    }
}
int main() {
    struct { const char* name; int edge, bg, glass; } cs[] = {
        {"第 1 張中間", 2500, 20, 120}, {"第 3 張", 11234, 20, 120}, {"剛好在兩張交界", 5000, 20, 120},
        {"交界前 3 行", 4997, 20, 120}, {"交界後 5 行", 5005, 20, 120}, {"玻璃比背景暗", 7000, 200, 90},
        {"對比剛過門檻", 3000, 60, 85}, {"沒有前緣", -1, 20, 0}, {"對比不足", 3000, 60, 70}};
    EdgeProbe p;
    std::vector<std::pair<uint16_t, std::string>> ids;
    const int N = (int)(sizeof cs / sizeof cs[0]);
    for (int i = 0; i < N; ++i) ids.emplace_back((uint16_t)i, "CCD" + std::to_string(i));
    p.reset(5, 0, 123, ids);
    std::vector<std::thread> th;
    for (int i = 0; i < N; ++i) th.emplace_back([&, i] { feed(p, (uint16_t)i, 7, cs[i].edge, cs[i].bg, cs[i].glass); });
    for (auto& t : th) t.join();
    auto j = p.to_json();
    for (int i = 0; i < N; ++i) {
        const int got = j["cams"][i]["edge_line"], want = cs[i].glass - cs[i].bg == 10 ? -1 : cs[i].edge;
        check(cs[i].name, want < 0 ? got < 0 : std::abs(got - want) <= 2, "want " + std::to_string(want) + " got " + std::to_string(got));
    }
    check("只算前 5 張", j["cams"][0]["frames"] == 5 && j["cams"][0]["rows"] == 25000);
    check("亮度帶 200 格", j["cams"][0]["strip"].size() == 200);
    check("前後亮度", std::abs(j["cams"][0]["before"].get<double>() - 20) < 3 && std::abs(j["cams"][0]["after"].get<double>() - 120) < 3);
    check("未知相機不收", !p.wants(200, 0));
    p.reset(0, 0, 0, ids);
    check("關閉時不算", !p.wants(0, 0) && p.to_json()["cams"].empty());
    std::vector<uint8_t> big(8192u * 5000u, 30);
    p.reset(5, 0, 0, ids);
    auto t0 = std::chrono::steady_clock::now();
    p.on_frame(0, big.data(), 8192, 5000);
    printf("  （8192x5000 一張 %.1f ms）\n", std::chrono::duration<double, std::milli>(std::chrono::steady_clock::now() - t0).count());
    printf(fails ? "FAIL %d\n" : "ALL PASS\n", fails);
    return fails ? 1 : 0;
}
