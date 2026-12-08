// ─────────────────────────────────────────────────────────────────────────────
// cam_config_io 測試 — cam_config.json 安全讀寫（2026-12-08 盤點 F6）
//
// 模擬寫到一半斷電（截斷）、正式檔不見、正式檔與備份都壞，確認：
//   壞檔 → 用 .bak 並還原（壞檔留 .corrupt-*）；都壞 → Corrupt（呼叫端不套用、不覆寫）；
//   寫入是 tmp → rename（沒有殘留 .tmp）、舊的好檔留 .bak、壞檔不會蓋掉好的 .bak；
//   set_cam 沒變就回 false（ARM 不必每次寫檔）；find_cam 欄位型別錯不丟例外。
// 只需 nlohmann/json（header-only），不需相機 / RDMA。
// ─────────────────────────────────────────────────────────────────────────────
#include "cam_config_io.h"

#include <cstdio>
#include <cstdlib>
#include <dirent.h>
#include <fstream>
#include <string>
#include <unistd.h>

using namespace cam_config_io;

static int g_fail = 0;
static void check(bool ok, const std::string& name, const std::string& detail = "") {
    printf("  %s  %s%s\n", ok ? "PASS" : "FAIL", name.c_str(), detail.empty() ? "" : ("  [" + detail + "]").c_str());
    if (!ok) ++g_fail;
}
static bool exists(const std::string& p) { return ::access(p.c_str(), F_OK) == 0; }
static std::string slurp(const std::string& p) { std::string s; read_file(p, s); return s; }
static void put(const std::string& p, const std::string& s) { std::ofstream(p, std::ios::binary) << s; }
static void truncate_half(const std::string& p) { auto s = slurp(p); put(p, s.substr(0, s.size() / 2)); }
static int count_prefix(const std::string& dir, const std::string& prefix) {
    int n = 0; DIR* d = opendir(dir.c_str()); if (!d) return 0;
    while (auto* e = readdir(d)) if (std::string(e->d_name).rfind(prefix, 0) == 0) ++n;
    closedir(d); return n;
}

int main() {
    char tmpl[] = "/tmp/cam_cfg_test_XXXXXX";
    std::string dir = mkdtemp(tmpl);
    std::string p = dir + "/cam_config.json";

    printf("[1] 讀：新機 / 正常\n");
    auto L0 = load_doc(p);
    check(L0.status == LoadStatus::Missing && L0.doc.is_object(), "兩者都沒有 → Missing（新機，doc = {}）");

    json d = json::object();
    check(set_cam(d, 1, 120.f, 300), "新增 cam1 → 有變");
    check(set_cam(d, 2, 80.f, 256), "新增 cam2 → 有變");
    std::string why;
    check(save_doc(p, d, why) && !exists(p + ".tmp") && !exists(p + ".bak"), "第一次寫：只有正式檔，沒有殘留 .tmp", why);
    CamCfg c1; check(find_cam(load_doc(p).doc, 1, c1) && c1.exposure_us == 120.f && c1.gain_raw == 300, "讀回 cam1 = 120µs / 300");
    check(!set_cam(d, 1, 120.f, 300), "同值再設 → 沒變（ARM 不用寫檔）");

    printf("[2] 寫：舊的好檔留 .bak\n");
    set_cam(d, 1, 150.f, 300);
    check(save_doc(p, d, why) && exists(p + ".bak"), "第二次寫：舊檔存成 .bak", why);
    CamCfg cb; find_cam(json::parse(slurp(p + ".bak")), 1, cb);
    check(cb.exposure_us == 120.f, ".bak 是上一份（cam1 = 120µs）");

    printf("[3] 寫到一半斷電 → 用 .bak\n");
    truncate_half(p);
    auto L1 = load_doc(p);
    CamCfg r1, r2;
    check(L1.status == LoadStatus::FromBackup && find_cam(L1.doc, 1, r1) && r1.exposure_us == 120.f && find_cam(L1.doc, 2, r2),
          "截斷 → FromBackup，cam1 / cam2 都還在（不是出廠值）", L1.why);
    check(load_doc(p).status == LoadStatus::Ok, "已把 .bak 還原回正式檔");
    check(count_prefix(dir, "cam_config.json.corrupt-") == 1, "壞檔留成 .corrupt-時間");

    printf("[4] 壞檔不會蓋掉好的 .bak\n");
    put(p, "{壞");
    json d2 = json::object(); set_cam(d2, 9, 99.f, 999);
    check(save_doc(p, d2, why), "正式檔已壞時寫入新內容", why);
    CamCfg bb; check(find_cam(json::parse(slurp(p + ".bak")), 1, bb) && bb.exposure_us == 120.f, ".bak 仍是好的那份（不是壞檔）");

    printf("[5] 正式檔不見 → 從 .bak 還原\n");
    ::unlink(p.c_str());
    auto L2 = load_doc(p);
    check(L2.status == LoadStatus::FromBackup && exists(p), "不見 → FromBackup 並寫回正式檔", L2.why);

    printf("[6] 兩者都壞 → Corrupt（不可回出廠值套用）\n");
    put(p, "{壞"); put(p + ".bak", "");
    auto L3 = load_doc(p);
    check(L3.status == LoadStatus::Corrupt && !L3.why.empty(), "Corrupt，附原因", L3.why);
    check(slurp(p) == "{壞", "讀取不會動到壞檔（留給人查）");

    printf("[7] 欄位型別錯不丟例外\n");
    json bad = json::parse(R"({"cameras":[{"cam_id":3,"exposure_us":"abc","gain_raw":1}, 5]})");
    CamCfg c3; bool f3 = true;
    try { f3 = find_cam(bad, 3, c3); } catch (...) { f3 = true; c3.exposure_us = -1; }
    check(!f3 && c3.exposure_us == 70.f, "exposure_us 是字串 → 當沒有（不丟例外、不改 out）");
    put(p, R"({"cameras":"x"})");
    check(load_doc(p).status != LoadStatus::Ok, "cameras 不是陣列 → 不算正常");

    std::string cmd = "rm -rf '" + dir + "'"; if (std::system(cmd.c_str()) != 0) {}
    printf(g_fail == 0 ? "全數通過\n" : "失敗 %d 項\n", g_fail);
    return g_fail == 0 ? 0 : 1;
}
