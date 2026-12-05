// ─────────────────────────────────────────────────────────────────────────────
// panel_log 測試 — 每片取像報告落地 _diag/grab_panels_<yyyyMMdd>.jsonl（問題清單 C1，2026-12-05）
//
// 驗證 src/grab_flow.h 的 PanelReport::take_record + append_panel_line（main.cpp 只是把兩者串起來：
// 持 state_mtx 時 take_record 排佇列、狀態 thread 在鎖外 append）。用假相機（直接塞進 mgr.entries()），
// 不需相機、不需 RDMA。建置方式同 ../grab_flow（借 b1 的 pylon stub 讓 cam_manager.cpp 能編）。
// ─────────────────────────────────────────────────────────────────────────────
#include "grab_flow.h"
#include "../../../shared/FrameHeader.h"

#include <cstdio>
#include <cstdlib>
#include <ctime>
#include <fstream>
#include <string>
#include <thread>
#include <vector>
#include <unistd.h>

using grab_flow::json;

static int g_fail = 0;
static void check(bool ok, const std::string& name, const std::string& detail = "") {
    printf("  %s  %s%s\n", ok ? "PASS" : "FAIL", name.c_str(),
           detail.empty() ? "" : ("  [" + detail + "]").c_str());
    if (!ok) ++g_fail;
}

struct FakeCam : ICamera {
    uint64_t g = 0, d = 0; bool run = false, flt = false; std::string msg;
    bool open(const std::string&, int64_t, Roi, double) override { return true; }
    int64_t  payload_size() const override { return 0; }
    uint32_t stitch_count() const override { return 1; }
    void set_frame_callback(FrameCb) override {}
    void start(uint16_t) override {}
    void stop() override { run = false; }
    void set_max_frames(uint64_t) override {}
    bool is_open() const override { return true; }
    bool is_running() const override { return run; }
    uint64_t grabbed() const override { return g; }
    uint64_t dropped() const override { return d; }
    bool is_faulted() const override { return flt; }
    std::string fault_message() const override { return msg; }
    bool set_params(float, int, float&, int&) override { return true; }
    bool get_params(float&, int&) override { return true; }
    bool grab_one_mean(double&, std::string&) override { return false; }
    bool read_machine_params(MachineParams&, std::string&) override { return false; }
};
static FakeCam* add_fake(CamManager& m, uint16_t id, const std::string& ccd) {
    CamManager::Entry e;
    auto* c = new FakeCam;
    e.cam.reset(c); e.cam_id = id; e.ccd_id = ccd; e.serial = "F" + std::to_string(id);
    m.entries().push_back(std::move(e));
    return c;
}
static std::vector<std::string> read_lines(const std::string& p) {
    std::vector<std::string> v; std::ifstream f(p); std::string l;
    while (std::getline(f, l)) v.push_back(l);
    return v;
}
static const json* cam_of(const json& pr, int id) {
    for (const auto& c : pr["cams"]) if (c["cam_id"] == id) return &c;
    return nullptr;
}
static std::string today_ymd() {
    time_t t = time(nullptr); struct tm tmv{}; localtime_r(&t, &tmv);
    char b[48]; snprintf(b, sizeof(b), "%04d%02d%02d", tmv.tm_year + 1900, tmv.tm_mon + 1, tmv.tm_mday);
    return b;
}

int main() {
    char tmpl[] = "/tmp/panel_log_test_XXXXXX";
    const std::string tmp = mkdtemp(tmpl);
    const std::string dir = tmp + "/nested/logs";          // 不存在的多層目錄 → 要自動建
    const std::string path = dir + "/_diag/grab_panels_" + today_ymd() + ".jsonl";
    std::string err;

    printf("[1] 沒開始過的片不記\n");
    {
        CamManager mgr; grab_flow::PanelReport pr; std::string line;
        check(!pr.take_record(mgr, "done", line) && !pr.needs_record(), "未 GRAB_START → take_record=false");
    }

    printf("[2] 收滿 done → 一行 JSON\n");
    CamManager mgr;
    FakeCam* c1 = add_fake(mgr, 1, "CCD01");
    FakeCam* c2 = add_fake(mgr, 2, "CCD02");
    grab_flow::PanelReport pr;
    const uint32_t h1 = frame_panel_hash("P-LOG-001");
    c1->run = c2->run = true;
    pr.reset("P-LOG-001", 3, mgr, h1);
    // 兩台各 3 張；CCD02 有 1 張 RDMA 沒送出、拼接作廢 2 張相機幀
    std::thread t1([&] { for (int i = 0; i < 3; ++i) pr.on_frame(1, true); });
    std::thread t2([&] { pr.on_frame(2, true); pr.on_frame(2, true); pr.on_frame(2, false); });
    t1.join(); t2.join();
    c1->g = 3; c2->g = 3; c2->d = 2;
    {
        std::string line;
        check(pr.to_json(mgr)["done"] == false && pr.needs_record(), "取像中 done=false（狀態 thread 不會記）");
        c1->run = c2->run = false;                          // 收滿自動停
        const json now = pr.to_json(mgr);
        check(now["done"] == true, "全部停 → done=true");
        check(pr.take_record(mgr, "done", line), "take_record(done) = true");
        std::string again;
        check(!pr.take_record(mgr, "grab_stop", again) && !pr.needs_record(), "同一片第二次不再記（GRAB_STOP 跟在 done 後面）");
        check(grab_flow::append_panel_line(dir, line, err), "append 成功（自動建多層目錄）", err);
    }

    printf("[3] GRAB_STOP 中途停 → 也記一行（done=false）\n");
    const uint32_t h2 = frame_panel_hash("P-LOG-002");
    c1->run = c2->run = true; c1->g = c2->g = 0; c2->d = 0;
    pr.reset("P-LOG-002", 5, mgr, h2);
    pr.on_frame(1, true); pr.on_frame(2, true);
    c1->g = 1; c2->g = 1;
    c2->flt = true; c2->msg = std::string("Pylon 斷線 \xff\xfe 亂碼");   // SDK 字串不保證合法 UTF-8
    pr.freeze(mgr);                                          // main：GRAB_STOP 先 freeze 再 take_record
    {
        std::string line;
        bool threw = false, ok = false;
        try { ok = pr.take_record(mgr, "grab_stop", line); } catch (...) { threw = true; }
        check(ok && !threw, "故障字串非 UTF-8 也不丟例外");
        check(grab_flow::append_panel_line(dir, line, err), "append 第二行", err);
    }

    printf("[4] 下一片 LOAD_RECIPE 換 panel（連續模式沒停）→ 記 load_recipe\n");
    c2->flt = false; c2->msg.clear(); c1->run = c2->run = true;
    pr.reset("P-LOG-003", 0, mgr, frame_panel_hash("P-LOG-003"));
    pr.on_frame(1, true);
    {
        std::string line;
        check(pr.take_record(mgr, "load_recipe", line), "未 freeze 也能記（連續模式）");
        check(grab_flow::append_panel_line(dir, line, err), "append 第三行", err);
    }

    printf("[5] 檔案內容\n");
    const auto lines = read_lines(path);
    check(lines.size() == 3, "3 片 = 3 行（檔名 grab_panels_" + today_ymd() + ".jsonl）", std::to_string(lines.size()));
    std::vector<json> js;
    for (const auto& l : lines) { try { js.push_back(json::parse(l)); } catch (...) { check(false, "每行都是合法 JSON", l); } }
    if (js.size() == 3) {
        const json& a = js[0];
        char hx[16]; snprintf(hx, sizeof(hx), "0x%08x", h1);
        check(a["panel_id"] == "P-LOG-001" && a["panel_hash"] == hx, "panel_id + panel_hash（= FrameHeader frame_panel_hash）",
              a["panel_hash"].dump());
        check(a["end_reason"] == "done" && a["done"] == true && a["complete"] == false, "end_reason=done、done、complete=false（CCD02 有問題）");
        check(a["start_ms"].get<int64_t>() > 0 && a["end_ms"].get<int64_t>() >= a["start_ms"].get<int64_t>()
              && a["start"].get<std::string>().size() == 23 && a["end"].get<std::string>().size() == 23,
              "開始 / 結束時間（ms + 本機時間字串 yyyy-MM-dd HH:mm:ss.fff）", a["start"].dump() + " → " + a["end"].dump());
        check(a["last_frame_ms"].get<int64_t>() >= a["start_ms"].get<int64_t>(), "last_frame_ms = 最後一張送出時間");
        check(a["frames_per_panel"] == 3 && a["cams"].size() == 2, "frames_per_panel + 每台一筆");
        const json* k1 = cam_of(a, 1); const json* k2 = cam_of(a, 2);
        check(k1 && (*k1)["ccd_id"] == "CCD01" && (*k1)["sent"] == 3 && (*k1)["grabbed"] == 3 && (*k1)["stitch_dropped"] == 0
              && (*k1)["send_failed"] == 0 && (*k1)["faulted"] == false && (*k1)["error"] == "", "CCD01：sent 3 / grabbed 3 / 無錯");
        check(k2 && (*k2)["sent"] == 2 && (*k2)["grabbed"] == 3 && (*k2)["stitch_dropped"] == 2 && (*k2)["send_failed"] == 1
              && !(*k2)["error"].get<std::string>().empty(), "CCD02：sent 2 / grabbed 3 / stitch_dropped 2 / send_failed 1 / error 有字",
              k2 ? k2->dump() : "");
        const json& b = js[1];
        // main 的 GRAB_STOP 是「freeze（相機還在跑）→ take_record → 停相機」→ 中途停的片 done=false
        check(b["panel_id"] == "P-LOG-002" && b["end_reason"] == "grab_stop" && b["done"] == false
              && b["complete"] == false && b["frames_per_panel"] == 5,
              "GRAB_STOP 中途停：end_reason=grab_stop、done=false、complete=false");
        const json* b2 = cam_of(b, 2);
        check(b2 && (*b2)["faulted"] == true && (*b2)["error"].get<std::string>().find("Pylon 斷線") != std::string::npos,
              "faulted + error 帶故障訊息（非法位元組已替換）");
        const json& c = js[2];
        check(c["panel_id"] == "P-LOG-003" && c["end_reason"] == "load_recipe" && c["done"] == false && c["frames_per_panel"] == 0,
              "LOAD_RECIPE 換片：end_reason=load_recipe、done=false（還在跑）");
        bool keys = true;
        for (const auto& j : js)
            for (const char* k : {"panel_id", "panel_hash", "start", "end", "start_ms", "end_ms", "end_reason", "done", "complete", "cams"})
                keys = keys && j.contains(k);
        check(keys, "每行都有 panel_id / panel_hash / start / end / end_reason / done / complete / cams");
        check(lines[0].find('\n') == std::string::npos && lines[0].find("CCD01") != std::string::npos, "一片一行（compact）");
    }

    printf("[6] 寫不進去 → 回 false + 原因（不丟例外）；~ 展開\n");
    {
        const std::string blocker = tmp + "/file_not_dir";
        { std::ofstream f(blocker); f << "x"; }
        std::string e2;
        bool threw = false, ok = true;
        try { ok = grab_flow::append_panel_line(blocker + "/sub", "{}", e2); } catch (...) { threw = true; }
        check(!ok && !threw && !e2.empty(), "目錄位置是檔案 → false", e2);
        std::string e3;
        check(!grab_flow::append_panel_line("", "{}", e3) && !e3.empty(), "沒設目錄 → false", e3);

        setenv("HOME", tmp.c_str(), 1);
        std::string e4;
        check(grab_flow::append_panel_line("~/homelogs", "{\"x\":1}", e4)
              && read_lines(tmp + "/homelogs/_diag/grab_panels_" + today_ymd() + ".jsonl").size() == 1,
              "~/homelogs → $HOME/homelogs/_diag/", e4);
    }

    std::string rm = "rm -rf '" + tmp + "'";
    if (std::system(rm.c_str()) != 0) {}
    printf(g_fail == 0 ? "全數通過\n" : "%d 項 FAIL\n", g_fail);
    return g_fail == 0 ? 0 : 1;
}
