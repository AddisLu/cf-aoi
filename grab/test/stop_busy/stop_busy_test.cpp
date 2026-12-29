// ─────────────────────────────────────────────────────────────────────────────
// stop_busy 測試 — GRAB_STOP 卡住時 8100 不可跟著卡死（2026-12-05 eBUS 實機事故的 stub 重現）
//
// 事故：eBUS 實機 GRAB_STOP → 8100 thread 永久卡在 futex（相機 stop/解構卡住，持 state_mtx）→
//   單連線 8100 全部命令（含 CHECK_HEALTH）無回應、listen 佇列滿。
// 這裡用**真的 ControlServer**（TCP）+ 一台 stop() 會卡住的假相機，接線方式同 main.cpp：
//   GRAB_STOP 在 grab_flow::BgTask 背景跑、8100 只等 CFAOI_GRAB_STOP_TIMEOUT_MS；
//   busy_check 擋其他命令；CHECK_HEALTH 用 try_lock_for + 快照。
// 驗：GRAB_STOP 逾時回 ERR（指出卡在哪台哪一步）、CHECK_HEALTH 照答（busy.where）、GRAB_ARM 回 busy；
//     放行後 GRAB_STOP OK、命令恢復。舊接線（handler 直接 stop_all）在此會整支卡住 → 測試逾時 = 失敗。
// ─────────────────────────────────────────────────────────────────────────────
#include "control_server.h"
#include "grab_flow.h"

#include <arpa/inet.h>
#include <netinet/in.h>
#include <sys/socket.h>
#include <unistd.h>

#include <atomic>
#include <chrono>
#include <cstdio>
#include <mutex>
#include <string>
#include <thread>

using grab_flow::json;

static int g_fail = 0;
static void check(bool ok, const std::string& name, const std::string& detail = "") {
    printf("  %s  %s%s\n", ok ? "PASS" : "FAIL", name.c_str(), detail.empty() ? "" : ("  [" + detail + "]").c_str());
    if (!ok) ++g_fail;
}

struct HangCam : ICamera {
    std::atomic<bool> release{false};
    std::atomic<const char*> ph{""};
    bool open(const std::string&, int64_t, Roi, double) override { return true; }
    int64_t  payload_size() const override { return 0; }
    uint32_t stitch_count() const override { return 1; }
    void set_frame_callback(FrameCb) override {}
    void start(uint16_t) override {}
    void stop() override {
        ph = "關閉:PvDevice::Disconnect";
        while (!release) std::this_thread::sleep_for(std::chrono::milliseconds(5));
        ph = "";
    }
    void set_max_frames(uint64_t) override {}
    bool is_open() const override { return true; }
    bool is_running() const override { return false; }
    uint64_t grabbed() const override { return 3; }
    uint64_t dropped() const override { return 0; }
    bool is_faulted() const override { return false; }
    std::string fault_message() const override { return ""; }
    std::string stop_phase() const override { return ph.load(); }
    bool set_params(float, int, float&, int&) override { return true; }
    bool get_params(float&, int&) override { return true; }
    bool grab_one_mean(double&, std::string&) override { return false; }
    bool read_machine_params(MachineParams&, std::string&) override { return false; }
};

// 一條 8100 連線：送一行、收一行（附逾時，卡住時測試不會跟著永遠卡）
struct Client {
    int fd = -1;
    std::string buf;
    bool connect_to(int port) {
        fd = ::socket(AF_INET, SOCK_STREAM, 0);
        sockaddr_in a{}; a.sin_family = AF_INET; a.sin_port = htons((uint16_t)port);
        a.sin_addr.s_addr = htonl(INADDR_LOOPBACK);
        timeval tv{8, 0};
        ::setsockopt(fd, SOL_SOCKET, SO_RCVTIMEO, &tv, sizeof(tv));
        for (int i = 0; i < 50; ++i) {
            if (::connect(fd, (sockaddr*)&a, sizeof(a)) == 0) return true;
            std::this_thread::sleep_for(std::chrono::milliseconds(20));
        }
        return false;
    }
    json cmd(const std::string& c, const json& params = json::object(), double* secs = nullptr) {
        const auto t0 = std::chrono::steady_clock::now();
        const std::string line = json{{"cmd", c}, {"seq", 1}, {"params", params}}.dump() + "\n";
        ::send(fd, line.data(), line.size(), 0);
        for (;;) {
            auto nl = buf.find('\n');
            if (nl != std::string::npos) {
                std::string l = buf.substr(0, nl); buf.erase(0, nl + 1);
                if (secs) *secs = std::chrono::duration<double>(std::chrono::steady_clock::now() - t0).count();
                return json::parse(l);
            }
            char tmp[4096];
            ssize_t n = ::recv(fd, tmp, sizeof(tmp), 0);
            if (n <= 0) return json{{"status", "NO_RESPONSE"}};
            buf.append(tmp, (size_t)n);
        }
    }
};

int main() {
    setvbuf(stdout, nullptr, _IONBF, 0);
    ::setenv("CFAOI_GRAB_STOP_TIMEOUT_MS", "300", 1);
    const int port = 18100 + (int)(getpid() % 800);

    // ---- 與 main.cpp 同樣的接線（精簡版）----
    CamManager mgr;
    auto* hc = new HangCam;
    { CamManager::Entry e; e.cam.reset(hc); e.cam_id = 53; e.ccd_id = "CCD53"; mgr.entries().push_back(std::move(e)); }
    std::timed_mutex state_mtx;
    bool armed = true, grabbing = true;
    grab_flow::BgTask stopper; grab_flow::StopTrace stop_trace;
    const int64_t stop_timeout_ms = atoll(std::getenv("CFAOI_GRAB_STOP_TIMEOUT_MS"));
    std::mutex cache_m; std::string cache;
    int arm_calls = 0;

    ControlServer ctrl(port);
    ctrl.set_grab_stop([&](std::string& err) -> bool {
        if (!stopper.busy()) {
            { std::lock_guard<std::timed_mutex> lk(state_mtx); if (!grabbing && !armed) return true; }
            stopper.launch([&] {
                std::lock_guard<std::timed_mutex> lk(state_mtx);
                grab_flow::stop_cams_traced(mgr, stop_trace);
                grabbing = armed = false;
            });
        }
        if (stopper.wait_ms(stop_timeout_ms)) return true;
        err = "GRAB_STOP 逾時：卡在「" + stop_trace.describe() + "」";
        return false;
    });
    ctrl.set_busy_check([&]() -> std::string {
        return stopper.busy() ? "Grab 正在停止相機（" + stop_trace.describe() + "）" : "";
    });
    ctrl.set_grab_arm([&](const std::string& params, std::string&, std::string&, std::string& extra) -> bool {
        std::lock_guard<std::timed_mutex> lk(state_mtx); ++arm_calls;
        // 同 main.cpp：帶降級參數 → handler 回附加欄位（grab_flow::degraded_fields），由 ControlServer 併進回應
        if (!params.empty() && params != "{}")
            extra = json{{"disabled_cams", json::array()}, {"required_cams", 16}, {"opened_cams", 16}}.dump();
        return true;
    });
    ctrl.set_status_provider([&]() -> std::string {
        std::unique_lock<std::timed_mutex> lk(state_mtx, std::defer_lock);
        if (!lk.try_lock_for(std::chrono::milliseconds(300))) {
            json j = json::object();
            { std::lock_guard<std::mutex> ck(cache_m); if (!cache.empty()) j = json::parse(cache); }
            j["busy"] = {{"cmd", "GRAB_STOP"}, {"ms", stopper.elapsed_ms()}, {"where", stop_trace.describe()}, {"stale", true}};
            return j.dump();
        }
        std::string out = json{{"armed", armed}, {"grabbing", grabbing}, {"cams", mgr.size()}}.dump();
        { std::lock_guard<std::mutex> ck(cache_m); cache = out; }
        return out;
    });
    if (!ctrl.start()) { printf("ControlServer 起不來（port %d）\n", port); return 1; }

    Client c;
    check(c.connect_to(port), "連上 8100（測試 port）", std::to_string(port));
    json r = c.cmd("CHECK_HEALTH");
    check(r["status"] == "OK" && r["data"]["armed"] == true && !r["data"].contains("busy"), "平常 CHECK_HEALTH 無 busy 欄位", r.dump());

    printf("== 相機 stop() 卡住\n");
    double s = 0;
    r = c.cmd("GRAB_STOP", json::object(), &s);
    check(r["status"] == "ERR" && s < 3.0, "GRAB_STOP 在逾時後回 ERR（不永久卡）", r.dump() + " " + std::to_string(s) + "s");
    check(r.value("error", "").find("cam53（CCD53） stop()：關閉:PvDevice::Disconnect") != std::string::npos,
          "ERR 指出卡在哪台哪一步", r.value("error", ""));
    r = c.cmd("CHECK_HEALTH", json::object(), &s);
    check(r["status"] == "OK" && r["data"].contains("busy") && r["data"]["busy"]["stale"] == true &&
          r["data"]["armed"] == true && s < 2.0,
          "CHECK_HEALTH 照答：上一份快照 + busy.where", r.dump());
    r = c.cmd("GRAB_ARM", json{{"disabled", {4}}});
    check(r["status"] == "ERR" && r["detail"]["kind"] == "busy" && arm_calls == 0,
          "GRAB_ARM → ERR busy（沒去搶 state_mtx）", r.dump());
    r = c.cmd("GRAB_STOP", json::object(), &s);
    check(r["status"] == "ERR" && s < 3.0, "再發 GRAB_STOP：仍卡 → 再等一次逾時、回 ERR", r.dump());

    printf("== 放行（卡住的呼叫終於返回）\n");
    hc->release = true;
    r = c.cmd("GRAB_STOP");
    check(r["status"] == "OK" && !r.contains("error"), "GRAB_STOP → OK（回應同舊版）", r.dump());
    r = c.cmd("CHECK_HEALTH");
    check(r["status"] == "OK" && !r["data"].contains("busy") && r["data"]["armed"] == false && r["data"]["cams"] == 0,
          "CHECK_HEALTH 恢復即時值、無 busy", r.dump());
    r = c.cmd("GRAB_ARM");
    check(r["status"] == "OK" && arm_calls == 1 && r.size() == 2, "GRAB_ARM 恢復；沒帶參數 → 回應只有 seq/status", r.dump());
    // 2026-12-19 UpGrab 實機：GRAB_ARM 帶 cam_count → 相機/RDMA 都就緒，但 8100 併附加欄位時
    // 對已銷毀的暫存 json 迭代（range-for 裡 json::parse(extra).items()）→ 空轉不回、看門狗重啟。
    r = c.cmd("GRAB_ARM", json{{"cam_count", 16}}, &s);
    check(r["status"] == "OK" && r.value("required_cams", 0) == 16 && r.value("opened_cams", 0) == 16 &&
          r.contains("disabled_cams") && r["disabled_cams"].is_array() && s < 2.0,
          "GRAB_ARM 帶 cam_count → 回應附降級欄位、不卡", r.dump() + " " + std::to_string(s) + "s");
    r = c.cmd("GRAB_STOP");
    check(r["status"] == "OK", "沒東西可停 → GRAB_STOP 直接 OK");

    ::close(c.fd);
    ctrl.stop();
    printf("\n%s\n", g_fail == 0 ? "全數通過" : "有失敗項");
    return g_fail == 0 ? 0 : 1;
}
