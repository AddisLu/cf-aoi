// ─────────────────────────────────────────────────────────────────────────────
// grab_flow 測試 — GRAB_ARM / GRAB_START 狀態轉移 + ARM 失敗 detail + panel_report（2026-12-05）
//
// 用 b1 的 pylon stub（已加 devices / fail_open 腳本）驅動**真的** CamManager::open_all；
// RDMA 以 ArmHooks 注入（連不連得上由測試決定）。不需相機、不需 RDMA 對端。
//
// 核心迴歸（審計 2026-12-05）：ARM 成功 → 重 ARM 失敗 → GRAB_START **必須 ERR**。
//   舊碼：失敗路徑不清 armed → GRAB_START 跳過 ARM、對 0 台 start_all 回 OK。
// ─────────────────────────────────────────────────────────────────────────────
#include "grab_flow.h"
#include "cam_pylon.h"
#include <pylon/PylonIncludes.h>

#include <chrono>
#include <cstdio>
#include <fstream>
#include <string>
#include <thread>
#include <unistd.h>

using grab_flow::json;

static int g_fail = 0;
static void check(bool ok, const std::string& name, const std::string& detail = "") {
    printf("  %s  %s%s\n", ok ? "PASS" : "FAIL", name.c_str(),
           detail.empty() ? "" : ("  [" + detail + "]").c_str());
    if (!ok) ++g_fail;
}

// ---- RDMA 假端：connected 狀態 + 能不能連 ----
struct FakeRdma {
    bool reachable = true;
    bool connected = false;
    int  disconnects = 0;
    grab_flow::ArmHooks hooks() {
        grab_flow::ArmHooks h;
        h.configure = [] {};
        h.connect = [this](std::string& dest, std::string& err) {
            if (connected) return true;               // 同 main：已連著的目的地跳過
            if (!reachable) { dest = "10.0.0.1:18515"; err = "RDMA connect failed"; return false; }
            connected = true;
            return true;
        };
        h.disconnect = [this] { connected = false; ++disconnects; };
        return h;
    }
};

// ---- panel_report 用的假相機（直接塞進 mgr.entries()）----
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
static const json* cam_of(const json& pr, int id) {
    for (const auto& c : pr["cams"]) if (c["cam_id"] == id) return &c;
    return nullptr;
}

static void two_cams() {
    PylonStub::reset();
    PylonStub::devices = {{"SN1", "003053000001", "CCD01"}, {"SN2", "003053000002", "CCD02"}};
}

int main() {
    setvbuf(stdout, nullptr, _IONBF, 0);   // 被 terminate 殺掉時也看得到跑到哪
    // ══ 1) 重 ARM 失敗 → armed=false → GRAB_START ERR ═════════════════════════
    printf("== 1a. ARM 成功 → 重 ARM 時 RDMA 連不上\n");
    {
        two_cams();
        CamManager mgr; FakeRdma rd; auto h = rd.hooks();
        bool armed = false; std::string err; json det = json::object();
        check(grab_flow::arm(mgr, 2, "auto", 9000, h, armed, err, det), "第一次 ARM 成功", err);
        check(armed && mgr.size() == 2, "armed=true、開 2 台");

        rd.connected = false; rd.reachable = false;      // Spark 重啟：連線掉了、也連不回去
        err.clear(); det = json::object();
        check(!grab_flow::arm(mgr, 2, "auto", 9000, h, armed, err, det), "重 ARM 回失敗");
        check(err == "RDMA connect failed", "err 字串維持舊文字（相容）", err);
        check(!armed, "失敗後 armed=false（舊碼殘留 true = 本次修的洞）");
        check(mgr.size() == 0, "相機已全關");
        check(det.value("kind", "") == "rdma" && det.value("dest", "") == "10.0.0.1:18515" &&
              det.value("requested", -1) == 2 && det.value("available", -1) == 2,
              "detail kind=rdma / dest / requested / available", det.dump());

        err.clear(); det = json::object();
        bool did_arm = false;
        check(!grab_flow::prepare_start(mgr, 2, "auto", 9000, h, armed, err, det, &did_arm),
              "接著 GRAB_START → ERR（不可回 OK）", err);
        check(did_arm && det.value("kind", "") == "rdma", "GRAB_START 走隱含 ARM 並帶 detail", det.dump());

        rd.reachable = true;
        err.clear();
        check(grab_flow::prepare_start(mgr, 2, "auto", 9000, h, armed, err, det, &did_arm) && armed &&
              mgr.size() == 2, "RDMA 恢復後 GRAB_START 自動重 ARM 成功", err);
    }

    printf("== 1b. armed=true 但 0 台（舊 bug 的殘留狀態）→ GRAB_START 守門 ERR\n");
    {
        two_cams();
        CamManager mgr; FakeRdma rd; auto h = rd.hooks();
        bool armed = false; std::string err; json det = json::object();
        grab_flow::arm(mgr, 2, "auto", 9000, h, armed, err, det);
        mgr.stop_all();                                  // 模擬：相機被關了但 armed 還是 true
        err.clear(); det = json::object();
        check(!grab_flow::prepare_start(mgr, 2, "auto", 9000, h, armed, err, det), "GRAB_START → ERR");
        check(err.find("0 台") != std::string::npos, "訊息寫明 0 台", err);
        check(det.value("kind", "") == "cam_count" && det.value("available", -1) == 0,
              "detail kind=cam_count available=0", det.dump());
        check(!armed && !rd.connected, "守門失敗也收尾：armed=false、RDMA 已斷");
    }

    printf("== 1c. 重 ARM 時相機少一台（2 台要求、只剩 1）\n");
    {
        two_cams();
        CamManager mgr; FakeRdma rd; auto h = rd.hooks();
        bool armed = false; std::string err; json det = json::object();
        grab_flow::arm(mgr, 2, "auto", 9000, h, armed, err, det);
        mgr.stop_all();                                  // 強制重開（例：idle 調參路徑後、或重插拔）
        PylonStub::devices.pop_back();
        err.clear(); det = json::object();
        check(!grab_flow::arm(mgr, 2, "auto", 9000, h, armed, err, det), "ARM 失敗");
        check(err == "可用相機 1 台 < 要求 2 台", "err 字串不變", err);
        check(det.value("kind", "") == "cam_count" && det.value("requested", -1) == 2 &&
              det.value("available", -1) == 1, "detail requested=2 available=1", det.dump());
        check(!armed && rd.disconnects > 0, "armed=false 且 RDMA 已斷（不留上次的連線）");
        err.clear();
        check(!grab_flow::prepare_start(mgr, 2, "auto", 9000, h, armed, err, det), "GRAB_START 仍 ERR", err);
    }

    printf("== 1d. 某台 open 失敗 → kind=cam_open + failed[]\n");
    {
        two_cams();
        PylonStub::fail_open = {"SN2"};
        CamManager mgr; FakeRdma rd; auto h = rd.hooks();
        bool armed = true;                               // 上一輪留下的 true
        std::string err; json det = json::object();
        check(!grab_flow::arm(mgr, 2, "auto", 9000, h, armed, err, det), "ARM 失敗");
        check(err == "cam2 (SN=SN2) open 失敗", "err 字串不變", err);
        check(!armed, "armed 由 true 改為 false");
        const json& f = det["failed"];
        check(det.value("kind", "") == "cam_open" && f.size() == 1 && f[0].value("cam", "") == "cam2" &&
              f[0].value("serial", "") == "SN2" && f[0].value("ccd_id", "") == "CCD02",
              "failed=[{cam:cam2, serial:SN2, ccd_id:CCD02}]", det.dump());
    }

    printf("== 1e. cam_map 綁定的槽位列舉不到 → missing[]\n");
    {
        PylonStub::reset();
        PylonStub::devices = {{"SN1", "003053000001", ""}};
        const std::string path = "/tmp/grab_flow_test_map_" + std::to_string(getpid()) + ".json";
        std::ofstream(path) << R"({"cameras":[{"mac":"00:30:53:00:00:01","cam_id":1,"ccd_id":"CCD01"},
                                              {"mac":"00:30:53:00:00:02","cam_id":2,"ccd_id":"CCD02"}]})";
        CamManager mgr; std::string e1, w1;
        check(mgr.load_map(path, e1, w1), "載入 cam_map", e1);
        ::unlink(path.c_str());
        FakeRdma rd; auto h = rd.hooks();
        bool armed = false; std::string err; json det = json::object();
        check(!grab_flow::arm(mgr, 2, "auto", 9000, h, armed, err, det), "ARM 失敗");
        check(det.value("kind", "") == "cam_count" && det["missing"] == json::array({"CCD02"}),
              "missing=[CCD02]", det.dump());
    }

    printf("== 1f. 身分重複 → kind=cam_identity；列舉 0 台（ALL）→ cam_count\n");
    {
        PylonStub::reset();
        PylonStub::devices = {{"SN1", "003053000001", "CCD01"}, {"SN9", "003053000009", "CCD01"}};
        CamManager mgr; FakeRdma rd; auto h = rd.hooks();
        bool armed = false; std::string err; json det = json::object();
        check(!grab_flow::arm(mgr, 2, "auto", 9000, h, armed, err, det), "重複 CCD01 → ARM 失敗");
        check(det.value("kind", "") == "cam_identity" && det["failed"].size() == 2,
              "kind=cam_identity、failed 2 筆", det.dump());

        PylonStub::devices.clear();
        err.clear(); det = json::object();
        check(!grab_flow::prepare_start(mgr, 0, "auto", 9000, h, armed, err, det), "ALL + 0 台 → GRAB_START ERR");
        check(err == "enumerate 找不到任何相機" && det.value("kind", "") == "cam_count" &&
              det.value("available", -1) == 0 && det.value("requested", -1) == 0,
              "detail cam_count available=0 requested=0(ALL)", det.dump());
    }

    // ══ 3) panel_report ═══════════════════════════════════════════════════════
    printf("== 3a. 未 GRAB_START 前\n");
    {
        CamManager mgr; grab_flow::PanelReport pr;
        json j = pr.to_json(mgr);
        check(j["started"] == false && j["done"] == false && j["complete"] == false && j["cams"].empty(),
              "started/done/complete=false、cams 空", j.dump());
    }

    printf("== 3b. 一片 3 張：正常 / 拼接掉幀+RDMA 漏送 / 故障\n");
    {
        CamManager mgr; grab_flow::PanelReport pr;
        FakeCam* c1 = add_fake(mgr, 1, "CCD01");
        FakeCam* c2 = add_fake(mgr, 2, "CCD02");
        FakeCam* c3 = add_fake(mgr, 3, "CCD03");
        pr.reset("P-001", 3, mgr);
        c1->run = c2->run = c3->run = true;
        for (int i = 0; i < 3; ++i) pr.on_frame(1, true);
        pr.on_frame(2, true); pr.on_frame(2, true); pr.on_frame(2, false);
        pr.on_frame(3, true);
        pr.on_frame(7, true);                            // 未知 cam：忽略、不炸
        c1->g = 3; c2->g = 3; c2->d = 2; c3->g = 1;

        json j = pr.to_json(mgr);
        check(j["panel_id"] == "P-001" && j["frames_per_panel"] == 3 && j["started"] == true,
              "panel_id / frames_per_panel / started");
        check(j["done"] == false, "還有相機在跑 → done=false");

        c1->run = false; c2->run = false; c3->run = false;
        c3->flt = true; c3->msg = "pylon: 線斷了";
        j = pr.to_json(mgr);
        check(j["done"] == true && j["complete"] == false, "全停 → done=true；有問題 → complete=false", j.dump());
        const json* a = cam_of(j, 1); const json* b = cam_of(j, 2); const json* c = cam_of(j, 3);
        check(a && (*a)["sent"] == 3 && (*a)["stitch_dropped"] == 0 && (*a)["faulted"] == false &&
              (*a)["error"] == "" && (*a)["ccd_id"] == "CCD01", "cam1 正常", a ? a->dump() : "");
        check(b && (*b)["sent"] == 2 && (*b)["send_failed"] == 1 && (*b)["stitch_dropped"] == 2 &&
              (*b)["grabbed"] == 3 && !(*b)["error"].get<std::string>().empty(),
              "cam2 sent=2 send_failed=1 stitch_dropped=2", b ? b->dump() : "");
        check(c && (*c)["faulted"] == true && (*c)["error"] == "pylon: 線斷了" && (*c)["sent"] == 1,
              "cam3 faulted + 原因", c ? c->dump() : "");
        check(pr.to_json(mgr)["cams"].size() == 3, "未知 cam_id 沒有多出一列");

        // GRAB_STOP：先 freeze 再關相機 → 之後仍回最後一片
        pr.freeze(mgr);
        mgr.stop_all();
        j = pr.to_json(mgr);
        check(j["panel_id"] == "P-001" && cam_of(j, 2) && (*cam_of(j, 2))["stitch_dropped"] == 2 &&
              (*cam_of(j, 3))["faulted"] == true && j["done"] == true,
              "相機關掉後仍回最後一片的計數", j.dump());
    }

    printf("== 3c. 全部收滿 → complete=true；下一片 GRAB_START 歸零\n");
    {
        CamManager mgr; grab_flow::PanelReport pr;
        add_fake(mgr, 1, "CCD01"); add_fake(mgr, 2, "CCD02");
        pr.reset("P-002", 2, mgr);
        // 兩台 thread 併發送 → atomic 計數不掉
        std::thread t1([&] { for (int i = 0; i < 2; ++i) pr.on_frame(1, true); });
        std::thread t2([&] { for (int i = 0; i < 2; ++i) pr.on_frame(2, true); });
        t1.join(); t2.join();
        json j = pr.to_json(mgr);
        check(j["done"] == true && j["complete"] == true, "complete=true", j.dump());
        pr.reset("P-003", 2, mgr);
        j = pr.to_json(mgr);
        check(j["panel_id"] == "P-003" && (*cam_of(j, 1))["sent"] == 0 && (*cam_of(j, 2))["sent"] == 0 &&
              j["complete"] == false, "新片計數歸零", j.dump());
    }

    printf("== 3d. 連續模式（frames_per_panel=0）永不 complete\n");
    {
        CamManager mgr; grab_flow::PanelReport pr;
        add_fake(mgr, 1, "CCD01");
        pr.reset("P-C", 0, mgr);
        pr.on_frame(1, true);
        json j = pr.to_json(mgr);
        check(j["frames_per_panel"] == 0 && j["complete"] == false, "complete=false", j.dump());
    }

    printf("== 3e. 端到端：stub 相機 ARM → GRAB_START → 收滿 3 張\n");
    {
        PylonStub::reset();
        PylonStub::devices = {{"SN1", "003053000001", "CCD01"}};
        CamManager mgr; FakeRdma rd; auto h = rd.hooks();
        bool armed = false; std::string err; json det = json::object();
        check(grab_flow::prepare_start(mgr, 1, "auto", 9000, h, armed, err, det), "GRAB_START（隱含 ARM）OK", err);
        grab_flow::PanelReport pr;
        pr.reset("P-E2E", 3, mgr);
        PylonStub::grabbing_ticks = 100;
        PylonStub::deliver_frames = 3;
        mgr.start_all(3, [&](uint16_t cid, const uint8_t*, uint32_t, uint32_t, uint32_t) { pr.on_frame(cid, true); });
        for (int i = 0; i < 500 && mgr.running_count() > 0; ++i)
            std::this_thread::sleep_for(std::chrono::milliseconds(10));
        json j = pr.to_json(mgr);
        const json* c = cam_of(j, 1);
        check(c && (*c)["sent"] == 3 && (*c)["grabbed"] == 3 && j["done"] == true && j["complete"] == true,
              "cam1 sent=3 grabbed=3 done complete", j.dump());
        mgr.stop_all();
    }

    // ══ 4) 降級運轉：GRAB_ARM params.disabled / params.cam_count（不變式 15）════════
    // 6 台陣列（CCD01–CCD06）用的列舉腳本；skip = 缺席的那台
    auto six_cams = [](int skip) {
        PylonStub::reset();
        for (int i = 1; i <= 6; ++i) {
            if (i == skip) continue;
            char sn[8], mac[16], uid[8];
            snprintf(sn, sizeof(sn), "SN%d", i);
            snprintf(mac, sizeof(mac), "0030530000%02d", i);
            snprintf(uid, sizeof(uid), "CCD%02d", i);
            PylonStub::devices.push_back({sn, mac, uid});
        }
    };
    auto parse = [](const std::string& js, grab_flow::ArmRequest& r, std::string& e) {
        return grab_flow::parse_arm_request(json::parse(js), 6, r, e);
    };
    auto opened_has = [](const std::string& sn) {
        for (const auto& s : PylonStub::opened) if (s == sn) return true;
        return false;
    };

    printf("== 4a. 參數解析：沒帶 = 舊行為；格式錯 → ERR（中文訊息）\n");
    {
        grab_flow::ArmRequest r; std::string e;
        check(parse("{}", r, e) && !r.given && r.want == 6 && !r.opts.degraded(), "params {} → given=false、want=CLI");
        check(grab_flow::parse_arm_request(json(), 6, r, e) && !r.given, "params 缺（null）→ given=false");
        check(parse(R"({"disabled":[]})", r, e) && r.given && !r.opts.degraded(), "disabled=[] → 不降級");
        check(parse(R"({"disabled":[4,2,4]})", r, e) && r.opts.disabled == std::vector<int>({2, 4}) && r.want == 6,
              "disabled 排序去重 [2,4]、want 仍 = CLI");
        check(parse(R"({"cam_count":5})", r, e) && r.want == 5 && r.opts.count_explicit, "cam_count=5 覆蓋");
        check(parse(R"({"cam_count":"ALL"})", r, e) && r.want == 0 && r.opts.count_explicit, "cam_count=\"ALL\" → 0");
        e.clear(); check(!parse(R"({"disabled":3})", r, e) && e.find("disabled") != std::string::npos, "disabled 非陣列 → ERR", e);
        e.clear(); check(!parse(R"({"disabled":["CCD04"]})", r, e) && e.find("非整數") != std::string::npos, "disabled 含字串 → ERR", e);
        e.clear(); check(!parse(R"({"disabled":[-1]})", r, e) && e.find("超出範圍") != std::string::npos, "disabled 負值 → ERR", e);
        e.clear(); check(!parse(R"({"cam_count":0})", r, e) && e.find("cam_count") != std::string::npos, "cam_count=0 → ERR", e);
        e.clear(); check(!parse(R"({"cam_count":"5"})", r, e), "cam_count 字串數字 → ERR", e);
    }

    printf("== 4b. 要求 6 台、CCD04 缺席（cam_map 知道它）+ disabled=[4] → ARM OK 5 台\n");
    {
        six_cams(4);
        const std::string path = "/tmp/grab_flow_test_map6_" + std::to_string(getpid()) + ".json";
        {
            std::ofstream f(path);
            f << R"({"cameras":[)";
            for (int i = 1; i <= 6; ++i)
                f << (i > 1 ? "," : "") << R"({"mac":"0030530000)" << (i < 10 ? "0" : "") << i
                  << R"(","cam_id":)" << i << R"(,"ccd_id":"CCD0)" << i << R"("})";
            f << "]}";
        }
        CamManager mgr; std::string e1, w1;
        check(mgr.load_map(path, e1, w1), "載入 6 筆 cam_map", e1);
        ::unlink(path.c_str());
        FakeRdma rd; auto h = rd.hooks();
        bool armed = false; std::string err; json det = json::object();
        check(!grab_flow::arm(mgr, 6, "auto", 9000, h, armed, err, det), "不停用 → ARM 失敗（舊行為不變）");
        check(err == "可用相機 5 台 < 要求 6 台" && det["missing"] == json::array({"CCD04"}),
              "err 字串與 missing 同舊版", err + " " + det.dump());

        grab_flow::ArmRequest r; std::string pe;
        check(parse(R"({"disabled":[4]})", r, pe), "parse disabled=[4]");
        err.clear(); det = json::object();
        check(grab_flow::arm(mgr, r.want, "auto", 9000, h, armed, err, det, r.opts) && armed, "disabled=[4] → ARM OK", err);
        check(mgr.size() == 5 && mgr.required() == 5 && !mgr.get(4), "開 5 台、要求 5、沒有 cam4");
        json f = grab_flow::degraded_fields(mgr);
        check(f["disabled_cams"] == json::array({4}) && f["required_cams"] == 5 && f["opened_cams"] == 5,
              "回應附 disabled_cams=[4] required_cams=5 opened_cams=5", f.dump());

        // GRAB_START 不帶參數 → 沿用降級 ARM，守門以 5 台為準（不是 CLI 的 6）
        err.clear(); det = json::object(); bool did_arm = true;
        check(grab_flow::prepare_start(mgr, 6, "auto", 9000, h, armed, err, det, &did_arm) && !did_arm,
              "GRAB_START（不帶參數）沿用降級 ARM、守門過", err);
        // GRAB_START 帶同樣參數 → 不重開
        err.clear(); did_arm = true;
        check(grab_flow::prepare_start(mgr, 6, "auto", 9000, h, armed, err, det, &did_arm, &r) && !did_arm,
              "GRAB_START 帶相同 disabled → 不重 ARM", err);
        // GRAB_ARM 不帶參數 → 回到舊行為（6 台）→ 失敗、armed=false
        err.clear(); det = json::object();
        check(!grab_flow::arm(mgr, 6, "auto", 9000, h, armed, err, det) && !armed && mgr.size() == 0,
              "之後不帶參數的 ARM = 舊行為（要求 6 台）→ ERR、armed=false", err);
        // GRAB_START 隱含 ARM 帶 disabled
        err.clear(); det = json::object(); did_arm = false;
        check(grab_flow::prepare_start(mgr, 6, "auto", 9000, h, armed, err, det, &did_arm, &r) && did_arm &&
              mgr.size() == 5, "GRAB_START 隱含 ARM 帶 disabled=[4] → OK 5 台", err);
        mgr.stop_all();
        check(!mgr.open_opts().degraded() && mgr.required() == 0, "stop_all 後降級設定清空（CHECK_HEALTH 不再附）");
    }

    printf("== 4c. 停用的台在線 → 不開啟（保持關閉）\n");
    {
        six_cams(0);
        CamManager mgr; FakeRdma rd; auto h = rd.hooks();
        bool armed = false; std::string err; json det = json::object();
        grab_flow::ArmRequest r; std::string pe;
        parse(R"({"disabled":[3]})", r, pe);
        check(grab_flow::arm(mgr, r.want, "auto", 9000, h, armed, err, det, r.opts), "ARM OK", err);
        check(mgr.size() == 5 && !mgr.get(3) && mgr.required() == 5, "開 5 台、cam3 不在陣列");
        check(!opened_has("SN3") && PylonStub::opened.size() == 5, "SN3 從未被 Open()",
              std::to_string(PylonStub::opened.size()));
        // 已 ARM（6 台都在、沒停用）→ 再 ARM 帶 disabled → 必須重開（不可沿用開著 cam3 的陣列）
        mgr.stop_all(); PylonStub::opened.clear();
        check(grab_flow::arm(mgr, 6, "auto", 9000, h, armed, err, det) && mgr.size() == 6 && mgr.get(3), "不停用 → 6 台含 cam3");
        PylonStub::opened.clear();
        check(grab_flow::arm(mgr, r.want, "auto", 9000, h, armed, err, det, r.opts) && mgr.size() == 5 && !mgr.get(3),
              "改帶 disabled=[3] 重 ARM → 關掉重開、cam3 不在", err);
        check(!opened_has("SN3"), "重開時 SN3 沒被 Open()");
    }

    printf("== 4d. cam_count 覆蓋 CLI；未知 cam_id 不扣台數；無身分不可停用\n");
    {
        six_cams(4);                                     // 純 UserID 陣列、CCD04 缺席、無 cam_map
        CamManager mgr; FakeRdma rd; auto h = rd.hooks();
        bool armed = false; std::string err; json det = json::object();
        grab_flow::ArmRequest r; std::string pe;
        parse(R"({"cam_count":5})", r, pe);
        check(grab_flow::arm(mgr, r.want, "auto", 9000, h, armed, err, det, r.opts) && mgr.size() == 5 &&
              mgr.required() == 5, "cam_count=5 → ARM OK 5 台（CLI 6）", err);
        json f = grab_flow::degraded_fields(mgr);
        check(f["disabled_cams"] == json::array() && f["required_cams"] == 5, "disabled_cams=[] required_cams=5", f.dump());

        // 純 UserID：缺席的 4 不在列舉也不在 cam_map → 不扣 → 5 < 6 → ERR，訊息教人怎麼辦
        mgr.stop_all();
        parse(R"({"disabled":[4]})", r, pe);
        err.clear(); det = json::object();
        check(!grab_flow::arm(mgr, r.want, "auto", 9000, h, armed, err, det, r.opts), "未知 cam_id 4 → 不扣台數 → ERR");
        check(err.find("可用相機 5 台 < 要求 6 台") == 0 && err.find("cam_count") != std::string::npos,
              "訊息含舊字串 + 提示給 cam_count", err);
        // disabled + cam_count 一起給 → OK
        parse(R"({"disabled":[4],"cam_count":5})", r, pe);
        err.clear();
        check(grab_flow::arm(mgr, r.want, "auto", 9000, h, armed, err, det, r.opts) && mgr.size() == 5, "disabled+cam_count → OK", err);

        // 打錯的 cam_id（99）不可默默少開一台
        mgr.stop_all();
        six_cams(0);
        parse(R"({"disabled":[99]})", r, pe);
        err.clear();
        check(grab_flow::arm(mgr, r.want, "auto", 9000, h, armed, err, det, r.opts) && mgr.size() == 6,
              "disabled=[99]（不存在）→ 照開 6 台，不扣", err);

        // 停到 0 台 → ERR
        mgr.stop_all();
        PylonStub::reset(); PylonStub::devices = {{"SN1", "003053000001", "CCD01"}};
        parse(R"({"disabled":[1]})", r, pe);
        err.clear(); det = json::object();
        check(!grab_flow::arm(mgr, 1, "auto", 9000, h, armed, err, det, r.opts) && err.find("至少要留一台") != std::string::npos,
              "CLI 1 台又停用它 → ERR（至少留一台）", err);

        // 無任何身分（非嚴格）→ 不可依 cam_id 停用
        PylonStub::reset(); PylonStub::devices = {{"SN1", "003053000001", ""}, {"SN2", "003053000002", ""}};
        err.clear(); det = json::object();
        grab_flow::ArmRequest r2; parse(R"({"disabled":[1]})", r2, pe);
        check(!grab_flow::arm(mgr, 2, "auto", 9000, h, armed, err, det, r2.opts) &&
              det.value("kind", "") == "cam_identity" && err.find("無法依 cam_id 停用") != std::string::npos,
              "無 CCD 身分 → kind=cam_identity ERR", err);
    }

    // ══ 5) GRAB_STOP 有限等待：stop() 卡住 → 背景繼續、呼叫端拿得到「卡在哪」══════════
    printf("== 5. BgTask + StopTrace：相機 stop() 卡住\n");
    {
        struct HangCam : FakeCam {
            std::atomic<bool> release{false};
            std::atomic<const char*> ph{""};
            void stop() override {
                ph = "關閉:PvStream::Close";
                while (!release) std::this_thread::sleep_for(std::chrono::milliseconds(5));
                ph = "";
                run = false;
            }
            std::string stop_phase() const override { return ph.load(); }
        };
        CamManager mgr;
        add_fake(mgr, 1, "CCD01");
        CamManager::Entry e; auto* hc = new HangCam; e.cam.reset(hc); e.cam_id = 53; e.ccd_id = "CCD53";
        mgr.entries().push_back(std::move(e));
        grab_flow::BgTask bg; grab_flow::StopTrace tr;
        std::timed_mutex mtx;
        bg.launch([&] { std::lock_guard<std::timed_mutex> lk(mtx); grab_flow::stop_cams_traced(mgr, tr); });
        const auto t0 = std::chrono::steady_clock::now();
        check(!bg.wait_ms(200), "等 200ms 未完成 → 呼叫端回得來（不永久卡）");
        check(std::chrono::steady_clock::now() - t0 < std::chrono::seconds(2), "wait_ms 有上限");
        check(bg.busy() && bg.elapsed_ms() >= 150, "busy=true、elapsed 有在算", std::to_string(bg.elapsed_ms()));
        const std::string where = tr.describe();
        check(where == "cam53（CCD53） stop()：關閉:PvStream::Close", "describe 指出哪台哪一步", where);
        check(!mtx.try_lock_for(std::chrono::milliseconds(50)), "停止本體仍持鎖 → CHECK_HEALTH 要走 try_lock 快照路徑");
        hc->release = true;
        check(bg.wait_ms(2000) && !bg.busy() && mgr.size() == 0, "放行後完成、相機已釋放");
        check(tr.describe().empty(), "完成後 describe 清空");
    }

    printf("\n%s\n", g_fail == 0 ? "全數通過" : "有失敗項");
    return g_fail == 0 ? 0 : 1;
}
