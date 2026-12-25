// Basler L800（L803K）二進位序列協定。依原廠手冊 DA000688 第 4 章；封包格式同 grab/src/cam_ebus.cpp、
// tools/cam_align/l800_serial.py（2026-12-16 實機驗證過）。只負責「組封包 / 解封包 / 安全的改值順序」，
// 真正收發由 Link 決定：eBUS 序列埠（iport_ctl.cpp）或軟體假相機（SimLink，沒有實機時測試用）。
#pragma once
#include <algorithm>
#include <chrono>
#include <cmath>
#include <cstdint>
#include <cstdio>
#include <cstring>
#include <map>
#include <string>
#include <thread>
#include <vector>

using Bytes = std::vector<uint8_t>;

void logf(const char* fmt, ...) __attribute__((format(printf, 1, 2)));

inline std::string hex(const Bytes& b) {
    std::string s; char t[4];
    for (uint8_t x : b) { std::snprintf(t, sizeof t, "%02X ", x); s += t; }
    return s;
}

struct Link {
    virtual ~Link() = default;
    virtual bool send(const Bytes& f) = 0;
    virtual void recv(Bytes& out, uint32_t timeout_ms) = 0;   // 有多少收多少，附加在 out 後面
    virtual void flush() = 0;
    virtual bool alive() { return true; }                      // iPORT 本身還有沒有回應
};

namespace csr {   // 暫存器位址（手冊 4.2.2.2）
constexpr uint16_t EXP_MODE = 0x1401, OUT_MODE = 0x1701, TEST_IMG = 0x1801, AVG2 = 0x1C01, SHADING = 0x2001,
                   DARK = 0x1481, DEFECT = 0x3101, AOI_START = 0x1001, AOI_LEN = 0x100B, OFFSET = 0x0F01,
                   STAMP = 0x2B01, VERSION = 0x0501, STATUS = 0x0C01;
constexpr uint16_t EXPO = 0x1501, PERIOD = 0x1601, GAIN = 0x0E01;   // f32；+4 = min、+8 = max
}

class L800 {
public:
    explicit L800(Link& l) : l_(l) {}
    std::string err;

    static Bytes frame(const Bytes& body) {
        uint8_t bcc = 0;
        for (uint8_t b : body) bcc ^= b;
        Bytes f{0x01};
        f.insert(f.end(), body.begin(), body.end());
        f.push_back(bcc); f.push_back(0x03);
        return f;
    }

    bool read(uint16_t addr, uint8_t n, Bytes& out, int tries = 3) {
        const Bytes f = frame({0x0C, n, uint8_t(addr & 0xFF), uint8_t(addr >> 8)});
        for (int t = 0; t < tries; ++t) {
            Bytes raw;
            if (!tx(f)) return false;                      // 送不出去＝iPORT 端有事，不要再重試加壓
            const auto until = clock::now() + std::chrono::milliseconds(800);
            while (clock::now() < until) {
                l_.recv(raw, 50);
                if (parse(raw, n, out)) { logf("RX %s", hex(raw).c_str()); return true; }
            }
            logf("RX（第 %d 次，解不出）%s", t + 1, hex(raw).c_str());
            if (!l_.alive()) { err = "iPORT 沒有回應"; return false; }
        }
        err = "L803K 沒有回應（相機電源 / Camera Link 線）";
        return false;
    }

    bool write(uint16_t addr, const Bytes& data) {
        Bytes body{0x04, uint8_t(data.size()), uint8_t(addr & 0xFF), uint8_t(addr >> 8)};
        body.insert(body.end(), data.begin(), data.end());
        const Bytes f = frame(body);
        for (int t = 0; t < 3; ++t) {
            Bytes raw;
            if (!tx(f)) return false;
            const auto until = clock::now() + std::chrono::milliseconds(800);
            bool nak = false;
            while (clock::now() < until && !nak) {
                l_.recv(raw, 50);
                for (uint8_t b : raw) {
                    if (b == 0x06) { logf("RX %s", hex(raw).c_str()); return true; }
                    if (b == 0x15) { nak = true; break; }
                }
            }
            logf("RX（第 %d 次，%s）%s", t + 1, nak ? "NAK" : "沒有 ACK", hex(raw).c_str());
            if (!l_.alive()) { err = "iPORT 沒有回應"; return false; }
        }
        err = "L803K 不接受寫入（NAK 或沒有 ACK）";
        return false;
    }

    bool rd_f32(uint16_t a, float& v) { Bytes d; if (!read(a, 4, d)) return false; std::memcpy(&v, d.data(), 4); return ok_float(v); }
    bool wr_f32(uint16_t a, float v) { Bytes d(4); std::memcpy(d.data(), &v, 4); return write(a, d); }
    bool rd_u(uint16_t a, uint8_t n, unsigned& v, int tries = 3) {
        Bytes d; if (!read(a, n, d, tries)) return false;
        v = 0; for (int i = n - 1; i >= 0; --i) v = v << 8 | d[i];
        return true;
    }

    struct State { float expo, expo_min, expo_max, gain, gain_min, gain_max, period, period_min, period_max; unsigned mode; };

    bool state(State& s) {
        return rd_u(csr::EXP_MODE, 1, s.mode)
            && rd3(csr::EXPO, s.expo, s.expo_min, s.expo_max)
            && rd3(csr::GAIN, s.gain, s.gain_min, s.gain_max)
            && rd3(csr::PERIOD, s.period, s.period_min, s.period_max);
    }

    // 相機自我檢查（手冊 4-9）。參數錯誤時相機會改送「每行都一樣的暗影像」，只看影像分不出來。
    // 讀不到不算失敗：不同版本的相機可能沒有這個暫存器（手冊：未知位址只回 ACK、不回資料）。
    std::string health() {
        unsigned v;
        if (no_status_) return "";
        if (!rd_u(csr::STATUS, 4, v, 1)) { no_status_ = true; err.clear(); return ""; }
        static const struct { int bit; const char* text; } B[] = {
            {6, "電壓過高，感測器已自動關閉（查 12 V 電源）"}, {3, "參數錯誤，相機只會送出暗影像"}, {4, "開機設定組載入失敗"},
            {5, "相機檔案存取失敗"}, {16, "相機 FPGA 異常"}, {17, "超過最高 Line Rate 或缺少觸發"}, {19, "上次明暗校正產生失敗"}};
        std::string s;
        for (auto& b : B) if (v >> b.bit & 1) s += (s.empty() ? "" : "、") + std::string(b.text);
        return s;
    }

    // ── 改值：一律「讀範圍 → 夾住 → 寫 → 讀回」。相機對超範圍的寫入也回 ACK，只有讀回才知道有沒有生效。
    bool set_expo(float us, std::string& note) {
        unsigned mode;
        if (!rd_u(csr::EXP_MODE, 1, mode)) return false;
        if (mode != 0x00 && mode != 0x05) { err = "目前的曝光模式不吃曝光設定，請先切成可調曝光"; return false; }
        float cur, lo, hi;
        if (!rd3(csr::EXPO, cur, lo, hi)) return false;
        const float v = clamp_note(us, lo, hi, "µs", note);
        return wr_f32(csr::EXPO, v) && verify(csr::EXPO, v, 0.2f, "曝光");
    }
    bool set_gain(float db, std::string& note) {
        float cur, lo, hi;
        if (!rd3(csr::GAIN, cur, lo, hi)) return false;
        const float v = clamp_note(db, lo, hi, "dB", note);
        return wr_f32(csr::GAIN, v) && verify(csr::GAIN, v, 0.1f, "增益");
    }
    // 行週期的下限會跟著曝光變（曝光越長，週期下限越大）→ 先壓曝光再改週期；失敗就把曝光放回去。
    bool set_rate(float hz, std::string& note) {
        if (!(hz >= 10.0f)) { err = "行頻要 ≥ 10 Hz"; return false; }
        if (hz > 14100.0f) { hz = 14100.0f; note = "行頻上限 14100 Hz，已改用上限"; }
        float want = 1e6f / hz;
        float expo;
        if (!rd_f32(csr::EXPO, expo)) return false;
        const float cap = std::max(10.0f, want - 2.0f);
        const bool cut = expo > cap;
        if (cut && !(wr_f32(csr::EXPO, cap) && verify(csr::EXPO, cap, 0.2f, "曝光"))) return false;
        // 下限以相機回報為準：雙 tap 70.93 µs（14100 Hz 是 70.92，差 0.01 相機就不執行）、單 tap 或雙行平均 141.86 µs
        float now, lo, hi;
        if (!rd3(csr::PERIOD, now, lo, hi)) return false;
        if (want < lo) {
            if (lo - want > 0.05f) note = "目前輸出格式的 Line Rate 上限 " + num(1e6f / lo) + " Hz，已改用上限";
            want = lo;
        }
        if (wr_f32(csr::PERIOD, want) && verify(csr::PERIOD, want, std::max(0.2f, want * 0.002f), "行週期")) {
            if (cut) note += (note.empty() ? "" : "；") + std::string("曝光太長，已自動縮短到 ") + num(cap) + " µs";
            return true;
        }
        const std::string e = err;
        if (cut) wr_f32(csr::EXPO, expo);
        err = e;
        return false;
    }
    bool set_mode(unsigned m) {
        if (m != 0x00) { err = "只允許切成 0x00（自由取像、可調曝光）"; return false; }
        unsigned got;
        if (!write(csr::EXP_MODE, {uint8_t(m)}) || !rd_u(csr::EXP_MODE, 1, got)) return false;
        if (got != m) { err = "曝光模式沒有改成功"; return false; }
        return true;
    }

private:
    using clock = std::chrono::steady_clock;
    Link& l_;
    bool no_status_ = false;

    bool tx(const Bytes& f) {
        l_.flush();
        logf("TX %s", hex(f).c_str());                      // 先記再送：iPORT 若在這裡卡死，記錄檔最後一行就是它
        if (l_.send(f)) return true;
        err = l_.alive() ? "序列埠送不出去" : "iPORT 沒有回應";
        logf("TX 失敗：%s", err.c_str());
        return false;
    }
    bool ok_float(float v) { if (std::isfinite(v)) return true; err = "L803K 回傳的數值不合理"; return false; }
    bool rd3(uint16_t a, float& v, float& lo, float& hi) { return rd_f32(a, v) && rd_f32(a + 4, lo) && rd_f32(a + 8, hi); }
    static std::string num(float v) { char t[32]; std::snprintf(t, sizeof t, "%.1f", v); return t; }
    static float clamp_note(float v, float lo, float hi, const char* unit, std::string& note) {
        const float c = std::min(hi, std::max(lo, v));
        if (std::fabs(c - v) > 0.05f) note = "可用範圍 " + num(lo) + "–" + num(hi) + " " + unit + "，已改用 " + num(c);
        return c;
    }
    bool verify(uint16_t a, float want, float tol, const char* what) {
        float got;
        if (!rd_f32(a, got)) return false;
        if (std::fabs(got - want) <= tol) return true;
        err = std::string(what) + "沒有改成功（要 " + num(want) + "，讀回 " + num(got) + "）";
        return false;
    }
    // 掃描 01 FTF(0x10..0x17) n data [BCC] 03；ACK 可能在前或在後
    static bool parse(const Bytes& r, uint8_t n, Bytes& out) {
        for (size_t i = 0; i + 3 <= r.size(); ++i) {
            if (r[i] != 0x01 || (r[i + 1] & 0xF8) != 0x10 || r[i + 2] != n) continue;
            const bool bcc = r[i + 1] & 0x04;
            const size_t end = i + 3 + n + (bcc ? 1 : 0);
            if (end >= r.size()) return false;
            uint8_t x = 0;
            for (size_t k = i + 1; k < i + 3 + n; ++k) x ^= r[k];
            if ((bcc && x != r[i + 3 + n]) || r[end] != 0x03) continue;
            out.assign(r.begin() + i + 3, r.begin() + i + 3 + n);
            return true;
        }
        return false;
    }
};

// 軟體假 L803K：照手冊回應，含「超範圍也回 ACK 但不執行」「範圍互相牽動」。只供沒有實機時測流程。
class SimLink : public Link {
public:
    explicit SimLink(const std::string& kind) : kind_(kind) { mode_ = kind == "edge" ? 0x02 : 0x00; }
    bool send(const Bytes& f) override {
        if (kind_ == "dead") { dead_ = true; return false; }
        if (kind_ == "mute") return true;
        if (f.size() < 7 || f[0] != 1 || f.back() != 3) return true;
        uint8_t x = 0;
        for (size_t i = 1; i + 2 < f.size(); ++i) x ^= f[i];
        if (x != f[f.size() - 2]) { rx_ = {0x15}; return true; }
        const uint16_t a = f[3] | f[4] << 8;
        const uint8_t n = f[2];
        std::this_thread::sleep_for(std::chrono::milliseconds(15));   // 9600 baud 的量級
        if (f[1] == 0x0C) {
            Bytes b{0x14, n}, d = get(a, n);
            b.insert(b.end(), d.begin(), d.end());
            rx_ = {0x06};
            if (kind_ == "old" && (a == csr::STATUS || a == csr::STAMP || a == csr::VERSION)) return true;
            const Bytes r = L800::frame(b);
            rx_.insert(rx_.end(), r.begin(), r.end());
        } else if (f[1] == 0x04) { set(a, Bytes(f.begin() + 5, f.begin() + 5 + n)); rx_ = {0x06}; }
        else rx_ = {0x15};
        return true;
    }
    void recv(Bytes& out, uint32_t ms) override {
        if (rx_.empty()) { std::this_thread::sleep_for(std::chrono::milliseconds(ms)); return; }
        out.insert(out.end(), rx_.begin(), rx_.end()); rx_.clear();
    }
    void flush() override { rx_.clear(); }
    bool alive() override { return !dead_; }
private:
    std::string kind_; Bytes rx_; bool dead_ = false;
    uint8_t mode_; float expo_ = 100, gain_ = 0, period_ = 210;
    static Bytes f32(float v) { Bytes d(4); std::memcpy(d.data(), &v, 4); return d; }
    float pmin() const { return std::max(70.93f, expo_ + 2.0f); }
    Bytes get(uint16_t a, uint8_t n) {
        switch (a) {
            case 0x1501: return f32(expo_); case 0x1505: return f32(10); case 0x1509: return f32(period_ - 2);
            case 0x0E01: return f32(gain_); case 0x0E05: return f32(-3.01f); case 0x0E09: return f32(20);
            case 0x1601: return f32(period_); case 0x1605: return f32(pmin()); case 0x1609: return f32(100000);
            case 0x0C01: return {uint8_t(kind_ == "perr" ? 0x08 : 0x04), 0, 0, 0};
            case 0x0F01: return f32(0);
            case 0x1401: return {mode_}; case 0x1701: return {1};
            case 0x1001: return {1, 0}; case 0x100B: return {0xE0, 0x1F};
        }
        return Bytes(n, 0);
    }
    void set(uint16_t a, const Bytes& d) {
        float v = 0;
        if (d.size() == 4) std::memcpy(&v, d.data(), 4);
        if (a == 0x1501 && v >= 10 && v <= period_ - 1.99f) expo_ = v;
        else if (a == 0x0E01 && v >= -3.02f && v <= 20) gain_ = v;
        else if (a == 0x1601 && v >= pmin() - 0.001f && v <= 100000) period_ = v;
        else if (a == 0x1401) mode_ = d[0];
    }
};
