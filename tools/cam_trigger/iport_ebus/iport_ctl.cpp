// iport_ctl — 一台 iPORT 的控制小程式：用原廠 eBUS SDK 持有控制權，負責 GenICam 參數、開始 / 停止、
// 以及 L803K 的序列埠（曝光 / 增益 / 行頻 / 曝光模式）。影像不經過這裡，直接送到 Python 收的 UDP 埠。
//
// 為什麼要它：iPORT 同時只給一個程式控制；Python 自己寫序列埠暫存器在 M7_10 上會讓 iPORT 卡死（12/23），
// 原廠文件寫明那塊位址不可由使用者直接寫 → 改由 eBUS 的 PvDeviceSerialPort 收發。
//
// 用法：iport_ctl <IP> [--sim-serial ok|edge|perr|old|mute|dead]   （由 iport_ebus_cam.py 啟動，環境變數也由它設）
// 每行一個命令，回一行「@{JSON}」；記錄寫到 stderr。stdin 關閉（主程式結束或當掉）→ 收乾淨後離開。
#include "l800.h"

#include <PvDevice.h>
#include <PvDeviceAdapter.h>
#include <PvDeviceGEV.h>
#include <PvDeviceSerialPort.h>

#include <csignal>
#include <cstdarg>
#include <iostream>
#include <memory>
#include <mutex>
#include <poll.h>
#include <sstream>
#include <unistd.h>

void logf(const char* fmt, ...) {
    const auto now = std::chrono::system_clock::now();
    const time_t t = std::chrono::system_clock::to_time_t(now);
    const int ms = int(std::chrono::duration_cast<std::chrono::milliseconds>(now.time_since_epoch()).count() % 1000);
    char ts[32]; std::strftime(ts, sizeof ts, "%m-%d %H:%M:%S", std::localtime(&t));
    std::fprintf(stderr, "%s.%03d ", ts, ms);
    va_list ap; va_start(ap, fmt); std::vfprintf(stderr, fmt, ap); va_end(ap);
    std::fputc('\n', stderr); std::fflush(stderr);
}

static volatile sig_atomic_t g_stop = 0;

static std::string js(const std::string& s) {
    std::string o = "\"";
    for (char c : s) { if (c == '"' || c == '\\') { o += '\\'; o += c; } else if ((unsigned char)c < 0x20) o += ' '; else o += c; }
    return o + "\"";
}
static std::string rs(const PvResult& r) { return std::string(r.GetCodeString().GetAscii()) + " " + r.GetDescription().GetAscii(); }
static void reply(const std::string& body) { std::printf("@{%s}\n", body.c_str()); std::fflush(stdout); }
static void ok(const std::string& extra = "") { reply("\"ok\":true" + (extra.empty() ? "" : "," + extra)); }
static void fail(const std::string& e, bool dead = false) { logf("✗ %s", e.c_str()); reply("\"ok\":false,\"err\":" + js(e) + (dead ? ",\"dead\":true" : "")); }

class EbusLink : public Link {
public:
    explicit EbusLink(PvDeviceGEV* d) : dev_(d) {}
    ~EbusLink() override { close(); }
    bool open(std::string& err) {
        PvGenParameterArray* p = dev_->GetParameters();
        // UserSet1 已經是這組設定；相同就不寫，減少動到 iPORT。不碰 BulkSoftReset（手冊：UART 模式不適用）。
        p->SetEnumValue("BulkSelector", "Bulk0");
        static const char* want[][2] = {{"BulkMode", "UART"}, {"BulkBaudRate", "Baud9600"},
                                        {"BulkNumOfStopBits", "One"}, {"BulkParity", "None"}};
        for (auto& w : want) {
            PvString cur;
            if (p->GetEnumValue(w[0], cur).IsOK() && cur == PvString(w[1])) continue;
            const PvResult r = p->SetEnumValue(w[0], w[1]);
            logf("設 %s=%s（原本 %s）→ %s", w[0], w[1], cur.GetAscii(), rs(r).c_str());
            if (!r.IsOK()) { err = std::string("序列埠設定失敗：") + w[0]; return false; }
        }
        bool loop = false;
        if (p->GetBooleanValue("BulkLoopback", loop).IsOK() && loop) p->SetBooleanValue("BulkLoopback", false);
        ad_ = std::make_unique<PvDeviceAdapter>(dev_);
        if (!PvDeviceSerialPort::IsSupported(ad_.get(), PvDeviceSerialBulk0)) { err = "這台 iPORT 不支援 Bulk0 序列埠"; close(); return false; }
        logf("開 Bulk0 序列埠…");
        const PvResult r = port_.Open(ad_.get(), PvDeviceSerialBulk0);
        logf("開 Bulk0 → %s", rs(r).c_str());
        if (!r.IsOK()) { err = "序列埠開不了：" + rs(r); close(); return false; }
        port_.SetRxBufferSize(4096);
        return true;
    }
    void close() {   // 順序同原廠範例：port.Close → 刪 adapter → 之後才 PvDevice::Free
        if (port_.IsOpened()) port_.Close();
        ad_.reset();
    }
    bool send(const Bytes& f) override {
        uint32_t w = 0;
        const PvResult r = port_.Write(f.data(), uint32_t(f.size()), w);
        if (r.IsOK() && w == f.size()) return true;
        logf("序列埠寫入 %u/%zu：%s", w, f.size(), rs(r).c_str());
        return false;
    }
    void recv(Bytes& out, uint32_t ms) override {
        uint8_t b[256]; uint32_t n = 0;
        port_.Read(b, sizeof b, n, ms);
        out.insert(out.end(), b, b + n);
    }
    void flush() override { port_.FlushRxBuffer(); }
    bool alive() override { uint32_t v; return dev_->IsConnected() && dev_->ReadRegister(0x0A00, v).IsOK(); }
private:
    PvDeviceGEV* dev_;
    std::unique_ptr<PvDeviceAdapter> ad_;   // 宣告在 port_ 前：port_ 先解構
    PvDeviceSerialPort port_;
};

class Ctl {
public:
    explicit Ctl(std::string sim) : sim_(std::move(sim)) {}
    ~Ctl() { shutdown(); }

    bool connect(const std::string& ip) {
        logf("連線 %s（eBUS）…", ip.c_str());
        PvResult r;
        PvDevice* d = nullptr;
        // 上次程式當掉時，iPORT 要等心跳逾時才放出控制權 → 「寫入保護」就等一下再試（最多約 14 秒）
        for (int t = 0; t < 8 && !d; ++t) {
            d = PvDevice::CreateAndConnect(PvString(ip.c_str()), &r);
            if (d || !std::strstr(r.GetDescription().GetAscii(), "rite protect")) break;
            logf("控制權還被占用，2 秒後再試");
            std::this_thread::sleep_for(std::chrono::seconds(2));
        }
        dev_ = dynamic_cast<PvDeviceGEV*>(d);
        if (!dev_) { if (d) PvDevice::Free(d); fail("連不上 iPORT（被其他程式占用、沒開機或網段不同）：" + rs(r)); return false; }
        p_ = dev_->GetParameters();
        int64_t w = 0, h = 0;
        p_->GetIntegerValue("Width", w); p_->GetIntegerValue("Height", h);
        PvString mode; p_->GetEnumValue("AcquisitionMode", mode); mode0_ = mode.GetAscii();
        PvString pf; p_->GetEnumValue("PixelFormat", pf); pf0_ = pf.GetAscii();
        if (pf0_ != "Mono8") p_->SetEnumValue("PixelFormat", "Mono8");
        logf("已連線：%lldx%lld %s %s", (long long)w, (long long)h, pf0_.c_str(), mode0_.c_str());
        std::ostringstream o; o << "\"width\":" << w << ",\"height\":" << h << ",\"warn\":" << js(check_format(w));
        ok(o.str());
        return true;
    }

    void run() {
        std::string buf;
        while (!g_stop) {
            pollfd pf{0, POLLIN, 0};
            if (::poll(&pf, 1, 500) <= 0) continue;
            char t[512];
            const ssize_t n = ::read(0, t, sizeof t);
            if (n <= 0) { logf("主程式已離開（stdin 關閉）"); return; }
            buf.append(t, size_t(n));
            size_t k;
            while ((k = buf.find('\n')) != std::string::npos) {
                std::string line = buf.substr(0, k); buf.erase(0, k + 1);
                if (line == "quit") { ok(); return; }
                handle(line);
            }
        }
    }

private:
    std::string sim_, mode0_, pf0_;
    PvDeviceGEV* dev_ = nullptr;
    PvGenParameterArray* p_ = nullptr;
    std::unique_ptr<Link> link_;
    std::unique_ptr<L800> cam_;
    bool locked_ = false, continuous_ = false, dest_ = false;

    // iPORT 端的格式要和 L803K 輸出一致（iPORT 手冊第 9 章）。只檢查、不改；要改用「設定新iPORT.py」。
    std::string check_format(int64_t w) {
        static const char* want[][2] = {{"DeviceScanType", "Linescan"}, {"SensorDigitizationTaps", "Two"}, {"TestPattern", "Off"}};
        std::string s;
        for (auto& k : want) {
            PvString cur;
            if (p_->GetEnumValue(k[0], cur).IsOK() && cur != PvString(k[1]))
                s += (s.empty() ? "" : "、") + std::string(k[0]) + "=" + cur.GetAscii() + "（應為 " + k[1] + "）";
        }
        bool pocl = false;                                               // L803K 吃 7 W，PoCL 只有 4 W → 一定是外部 12 V
        if (p_->GetBooleanValue("ClSafePowerActive", pocl).IsOK() && pocl) s += (s.empty() ? "" : "、") + std::string("PoCL 供電開著（應關）");
        if (w != 8160) s += (s.empty() ? "" : "、") + std::string("Width=") + std::to_string(w) + "（應為 8160）";
        if (!s.empty()) logf("⚠ iPORT 設定：%s", s.c_str());
        return s;
    }

    bool alive() { uint32_t v; return dev_->IsConnected() && dev_->ReadRegister(0x0A00, v).IsOK(); }
    void unlock() { if (locked_) { dev_->StreamDisable(); locked_ = false; } }
    void res(const PvResult& r, const char* what) { if (r.IsOK()) ok(); else fail(std::string(what) + "：" + rs(r), !alive()); }

    void send_state(const std::string& note = "") {
        L800::State s;
        if (!cam_->state(s)) return cam_fail();
        const std::string health = cam_->health();
        char t[512];
        std::snprintf(t, sizeof t, "\"exposure\":[%.4f,%.4f,%.4f],\"gain\":[%.4f,%.4f,%.4f],\"rate\":[%.3f,%.3f,%.3f],\"period\":%.4f,\"mode\":%u",
                      s.expo, s.expo_min, s.expo_max, s.gain, s.gain_min, s.gain_max,
                      1e6 / s.period, 1e6 / s.period_max, 14100.0, s.period, s.mode);
        ok(std::string(t) + ",\"note\":" + js(note) + ",\"health\":" + js(health));
    }
    void cam_fail() { fail(cam_->err, link_ && !link_->alive()); }

    void handle(const std::string& line) {
        std::istringstream in(line);
        std::string c; in >> c;
        if (c != "get") logf("> %s", line.c_str());
        if (c == "get") {
            std::string n; in >> n; int64_t v = 0;
            const PvResult r = p_->GetIntegerValue(n.c_str(), v);
            if (!r.IsOK()) return fail("讀 " + n + " 失敗：" + rs(r), !alive());
            int64_t lo = 0, hi = 0, inc = 1;
            if (PvGenInteger* g = p_->GetInteger(n.c_str())) { g->GetMin(lo); g->GetMax(hi); g->GetIncrement(inc); }
            std::ostringstream o; o << "\"value\":" << v << ",\"min\":" << lo << ",\"max\":" << hi << ",\"inc\":" << inc;
            ok(o.str());
        } else if (c == "height") {
            int64_t v = 0; in >> v; unlock();
            res(p_->SetIntegerValue("Height", v), "設高度");
        } else if (c == "frames") {
            int64_t n = 1; in >> n; unlock();
            PvResult r = p_->SetEnumValue("AcquisitionMode", "MultiFrame");
            continuous_ = !r.IsOK();                                   // 只有 Continuous 的裝置：收完由主程式叫 stop
            if (!continuous_) r = p_->SetIntegerValue("AcquisitionFrameCount", n);
            if (!continuous_ && !r.IsOK()) return fail("設張數：" + rs(r), !alive());
            ok(std::string("\"continuous\":") + (continuous_ ? "true" : "false"));
        } else if (c == "dest") {
            std::string ip; unsigned port = 0, pkt = 1476; in >> ip >> port >> pkt;
            PvResult r = dev_->SetPacketSize(pkt);
            if (!r.IsOK()) return fail("設封包大小：" + rs(r), !alive());
            r = dev_->SetStreamDestination(ip.c_str(), uint16_t(port));
            dest_ = r.IsOK();
            res(r, "設影像目的地");
        } else if (c == "start") {
            if (!locked_) { const PvResult r = dev_->StreamEnable(); if (!r.IsOK()) return fail("StreamEnable：" + rs(r), !alive()); locked_ = true; }
            res(p_->ExecuteCommand("AcquisitionStart"), "開始取像");
        } else if (c == "stop") {
            res(p_->ExecuteCommand("AcquisitionStop"), "停止取像");
        } else if (c == "serial") {
            if (cam_) return send_state();
            std::string e;
            if (sim_.empty()) {
                auto l = std::make_unique<EbusLink>(dev_);
                if (!l->open(e)) return fail(e, !alive());
                link_ = std::move(l);
            } else link_ = std::make_unique<SimLink>(sim_);
            cam_ = std::make_unique<L800>(*link_);
            L800::State s;
            if (!cam_->state(s)) {                                       // 沒接通就關掉，不要把序列埠留在半開
                const std::string er = cam_->err; const bool dead = !link_->alive();
                cam_.reset(); link_.reset();
                return fail(er, dead);
            }
            send_state();
        } else if (c == "read" || c == "set" || c == "fixed") {
            if (!cam_) return fail("還沒連到 L803K 序列埠");
            if (c == "read") return send_state();
            if (c == "fixed") return send_fixed();
            std::string k, note; double v = 0; in >> k >> v;
            if (in.fail()) return fail("命令格式錯誤");
            const bool good = k == "exposure" ? cam_->set_expo(float(v), note) : k == "gain" ? cam_->set_gain(float(v), note)
                            : k == "rate" ? cam_->set_rate(float(v), note) : k == "mode" ? cam_->set_mode(unsigned(v)) : false;
            if (!good) return cam_->err.empty() ? fail("沒有這個參數") : cam_fail();
            send_state(note);
        } else fail("不認得的命令：" + c);
    }

    void send_fixed() {   // 應該全部相機都一樣的項目（只讀）
        static const struct { const char* k; uint16_t a; uint8_t n; } R[] = {
            {"exp_mode", csr::EXP_MODE, 1}, {"out_mode", csr::OUT_MODE, 1}, {"test_image", csr::TEST_IMG, 1},
            {"two_line_avg", csr::AVG2, 1}, {"shading", csr::SHADING, 1}, {"dark_noise", csr::DARK, 1},
            {"defect_pixel", csr::DEFECT, 1}, {"aoi_start", csr::AOI_START, 2}, {"aoi_length", csr::AOI_LEN, 2},
            {"stamp", csr::STAMP, 1}, {"version", csr::VERSION, 3}};
        std::ostringstream o;
        for (auto& r : R) {   // 某一項讀不到就略過（相機版本不同），iPORT 沒回應才算失敗
            unsigned v;
            if (!cam_->rd_u(r.a, r.n, v, 1)) { if (!link_->alive()) return cam_fail(); continue; }
            o << "\"" << r.k << "\":" << v << ","; }
        float off; if (!cam_->rd_f32(csr::OFFSET, off)) return cam_fail();
        o << "\"offset\":" << off;
        ok("\"fixed\":{" + o.str() + "}");
    }

    void shutdown() {
        if (!dev_) return;
        logf("關閉…");
        if (dev_->IsConnected()) p_->ExecuteCommand("AcquisitionStop");
        cam_.reset(); link_.reset();                                     // 先關序列埠
        unlock();
        if (dev_->IsConnected()) {
            if (dest_) dev_->ResetStreamDestination();
            if (!mode0_.empty()) p_->SetEnumValue("AcquisitionMode", mode0_.c_str());
            if (pf0_ != "Mono8" && !pf0_.empty()) p_->SetEnumValue("PixelFormat", pf0_.c_str());
            dev_->Disconnect();
        }
        PvDevice::Free(dev_); dev_ = nullptr;
        logf("已關閉");
    }
};

int main(int argc, char** argv) {
    std::string ip, sim;
    for (int i = 1; i < argc; ++i) {
        if (std::string(argv[i]) == "--sim-serial" && i + 1 < argc) sim = argv[++i];
        else ip = argv[i];
    }
    if (ip.empty()) { std::fprintf(stderr, "用法：%s <iPORT IP> [--sim-serial ok|edge|mute|dead]\n", argv[0]); return 1; }
    std::signal(SIGINT, SIG_IGN);                                        // 終端機 Ctrl+C：等主程式關 stdin 再收
    std::signal(SIGPIPE, SIG_IGN);
    std::signal(SIGTERM, [](int) { g_stop = 1; });
    Ctl c(sim);
    if (!c.connect(ip)) return 2;
    c.run();
    return 0;
}
