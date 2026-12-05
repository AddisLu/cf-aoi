#pragma once
// grab_flow.h — GRAB_ARM / GRAB_START 的狀態轉移 + 每片取像報告（2026-12-05）
//
// 從 main.cpp 的 lambda 抽出來，理由只有一個：**能用 pylon stub 測**（grab/test/grab_flow/）。
// main.cpp 仍持有 RDMA 目的地、cam_config 等細節，經 ArmHooks 注入。
//
// 修的洞（審計 2026-12-05）：
//   ① 重 ARM 失敗殘留舊狀態：舊碼失敗路徑只 stop_all()/disconnect_all()，`armed` 仍是上一次成功的
//      true → 下一發 GRAB_START 跳過 ARM、對 0 台 start_all 並回 OK（「零台成功取像」）。
//      現在：**任何 ARM 失敗 → 停相機 + 斷 RDMA + armed=false**；GRAB_START 觸發前再驗台數，
//      0 台或少於要求一律 ERR，絕不回 OK。
//   ② ARM 失敗給 Control 機器可讀的 detail（err 字串維持舊文字相容）。
//   ③ 每片取像報告 panel_report：Control 據此告訴上位機「這一片不可信」。
//
// 執行緒：除 PanelReport::on_frame（相機 thread 呼叫、只碰 atomic）與 BgTask/StopTrace（自帶鎖，見下）外，
//   全部由呼叫端持 state_mtx 呼叫。parse_arm_request 為純函式（不需鎖）。

#include "cam_manager.h"

#include <nlohmann/json.hpp>

#include <algorithm>
#include <atomic>
#include <chrono>
#include <condition_variable>
#include <cerrno>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <ctime>
#include <fstream>
#include <functional>
#include <memory>
#include <mutex>
#include <string>
#include <thread>
#include <vector>

#include <sys/stat.h>

namespace grab_flow {

using json = nlohmann::json;

// ---- 8100 ERR 的 detail（GRAB_ARM / GRAB_START）----
// 形狀固定（Control 好解析）：
//   {"kind":"cam_count"|"cam_open"|"cam_identity"|"rdma"|"busy",
//    "requested":N(0=ALL), "available":N(-1=未知), "missing":[...], "failed":[{cam,cam_id,ccd_id,serial,error}],
//    "dest":"IP:PORT"(僅 rdma，其餘 "")}
inline json make_detail(const std::string& kind, int requested, int available) {
    return json{{"kind", kind}, {"requested", requested}, {"available", available},
                {"missing", json::array()}, {"failed", json::array()}, {"dest", ""}};
}

inline json detail_from_open(const CamManager::OpenFailure& f) {
    json d = make_detail(f.kind.empty() ? "cam_open" : f.kind, f.requested, f.available);
    for (const auto& m : f.missing) d["missing"].push_back(m);
    for (const auto& x : f.failed)
        d["failed"].push_back({{"cam", x.cam_id >= 0 ? "cam" + std::to_string(x.cam_id) : std::string()},
                               {"cam_id", x.cam_id}, {"ccd_id", x.ccd_id},
                               {"serial", x.serial}, {"error", x.error}});
    return d;
}

// ---- 降級運轉參數（GRAB_ARM / GRAB_START 的 params.disabled / params.cam_count；2026-12-05）----
// given=false：命令沒帶這兩個欄位（或 params 缺/空）→ 呼叫端照舊（逐字相同）。
// want：本次 ARM 的 want（cam_count 明給 → 它；否則 CLI --cam-count；0 = ALL）。
struct ArmRequest {
    bool given = false;
    int  want  = 0;
    CamManager::OpenOpts opts;
};

// 解析 + 驗證。失敗回 false、err 為給操作員看的中文訊息（呼叫端回 ERR，detail.kind="params"）。
//   disabled：cam_id 整數陣列（0–65535；重複自動去重；空陣列 = 不停用）
//   cam_count：≥1 的整數，或 "ALL"（= 列舉到的全部，扣掉停用者）
inline bool parse_arm_request(const json& params, int cli_want, ArmRequest& out, std::string& err) {
    out = ArmRequest{};
    out.want = cli_want;
    if (!params.is_object()) return true;
    if (params.contains("disabled")) {
        const json& d = params["disabled"];
        if (!d.is_array()) { err = "params.disabled 必須是 cam_id 整數陣列（例：[3,17]）"; return false; }
        for (const auto& x : d) {
            if (!x.is_number_integer()) {
                err = "params.disabled 內含非整數值 " + x.dump() + "；必須是 cam_id 整數陣列（例：[3,17]）";
                return false;
            }
            const long long v = x.get<long long>();
            if (v < 0 || v > 65535) {
                err = "params.disabled 的 cam_id " + std::to_string(v) + " 超出範圍（0–65535）";
                return false;
            }
            out.opts.disabled.push_back((int)v);
        }
        std::sort(out.opts.disabled.begin(), out.opts.disabled.end());
        out.opts.disabled.erase(std::unique(out.opts.disabled.begin(), out.opts.disabled.end()),
                                out.opts.disabled.end());
        out.given = true;
    }
    if (params.contains("cam_count")) {
        const json& c = params["cam_count"];
        if (c.is_string() && (c == "ALL" || c == "all")) {
            out.want = 0;
        } else if (c.is_number_integer() && c.get<long long>() >= 1 && c.get<long long>() <= 999) {
            out.want = (int)c.get<long long>();
        } else {
            err = "params.cam_count 必須是 1–999 的整數或 \"ALL\"（收到 " + c.dump() + "）";
            return false;
        }
        out.opts.count_explicit = true;
        out.given = true;
    }
    return true;
}

// GRAB_ARM OK / GRAB_START OK 的附加欄位（只在降級時附；沒帶參數 → 回應逐字同舊版）
inline json degraded_fields(const CamManager& mgr) {
    return json{{"disabled_cams", mgr.open_opts().disabled},
                {"required_cams", mgr.required()},
                {"opened_cams", (int)mgr.size()}};
}

// ---- ARM ----
struct ArmHooks {
    // 相機開好之後：cam_id 覆寫（單台 legacy）+ 套 cam_config。不會失敗（套不進只警告，與舊行為同）。
    std::function<void()> configure;
    // 連本次需要的 RDMA 目的地；成功時呼叫端自行記 armed_dests。
    // 失敗回 false 並填 dest（"IP:PORT"）與 err（舊字串："RDMA connect failed[: IP:PORT]"）。
    std::function<bool(std::string& dest, std::string& err)> connect;
    // 斷開全部 RDMA 目的地 + 清 armed_dests。
    std::function<void()> disconnect;
};

// 失敗時的統一收尾：不留半套狀態（相機關、RDMA 斷、armed=false）
inline void teardown(CamManager& mgr, const ArmHooks& h, bool& armed) {
    if (h.disconnect) h.disconnect();
    mgr.stop_all();
    armed = false;
}

// ARM 本體（冪等）：開陣列 → configure → 連 RDMA。成功 armed=true；**任何失敗 armed=false**。
inline bool arm(CamManager& mgr, int want, const std::string& serial, int64_t pkt_size,
                const ArmHooks& h, bool& armed, std::string& err, json& detail,
                const CamManager::OpenOpts& opts = CamManager::OpenOpts{}) {
    if (!mgr.open_all(want, serial, pkt_size, err, opts)) {
        detail = detail_from_open(mgr.last_open_failure());
        teardown(mgr, h, armed);   // open_all 已全關相機；這裡補斷上次 ARM 留著的 RDMA
        return false;
    }
    if (h.configure) h.configure();
    std::string dest;
    if (h.connect && !h.connect(dest, err)) {
        detail = make_detail("rdma", opts.degraded() ? mgr.required() : (want > 0 ? want : 0), (int)mgr.size());
        detail["dest"] = dest;
        teardown(mgr, h, armed);
        return false;
    }
    armed = true;
    return true;
}

// GRAB_START 觸發前守門：已開相機 0 台、或少於要求台數 → ERR（不可對 0 台 start_all 回 OK）。
// 降級陣列（GRAB_ARM 帶 disabled/cam_count）→ 以 ARM 時算出的要求台數為準。
inline bool check_ready(CamManager& mgr, int want, std::string& err, json& detail) {
    if (mgr.open_opts().degraded()) want = mgr.required();
    const size_t n = mgr.size();
    if (n == 0) {
        err = "沒有任何已開啟的相機（0 台），拒絕開始取像；請先 GRAB_ARM 並確認相機在線";
    } else if (want > 0 && n < (size_t)want) {
        err = "已開啟相機 " + std::to_string(n) + " 台 < 要求 " + std::to_string(want) +
              " 台，拒絕開始取像；請 GRAB_STOP → 排除 → GRAB_ARM";
    } else {
        return true;
    }
    detail = make_detail("cam_count", want > 0 ? want : 0, (int)n);
    return false;
}

// GRAB_START 的前半：未 ARM → 先 ARM；再過台數守門。守門不過 → 收尾（armed=false），下一發會重新 ARM。
// req（可為 nullptr = 命令沒帶降級參數）：
//   未 ARM → 依 req（沒有就 CLI 預設）隱含 ARM；
//   已 ARM 且 req 與目前陣列設定不同 → 依 req 重 ARM（open_all 會關掉重開）；
//   已 ARM 且沒帶 req → 沿用目前 ARM（含其降級設定）。
inline bool prepare_start(CamManager& mgr, int want, const std::string& serial, int64_t pkt_size,
                          const ArmHooks& h, bool& armed, std::string& err, json& detail,
                          bool* did_arm = nullptr, const ArmRequest* req = nullptr) {
    if (did_arm) *did_arm = false;
    const bool differs = req && req->given &&
                         (req->opts != mgr.open_opts() ||
                          (req->opts.degraded() && req->want != mgr.open_want()));
    if (!armed || differs) {
        if (did_arm) *did_arm = true;
        const int w = (req && req->given) ? req->want : want;
        const CamManager::OpenOpts o = (req && req->given) ? req->opts : CamManager::OpenOpts{};
        if (!arm(mgr, w, serial, pkt_size, h, armed, err, detail, o)) return false;
    }
    if (!check_ready(mgr, want, err, detail)) {
        teardown(mgr, h, armed);
        return false;
    }
    return true;
}

// ---- 每片取像報告（8100 CHECK_HEALTH data.panel_report）----
// 「目前 / 最後一片」：GRAB_START 歸零；GRAB_STOP / 重 ARM 之前 freeze()，相機關掉後仍回最後一片的值。
// 形狀：
//   {"panel_id", "started":bool, "frames_per_panel":N(0=連續), "done":bool, "complete":bool,
//    "cams":[{"cam_id","ccd_id","sent","grabbed","stitch_dropped","send_failed","faulted","error"}]}
//   sent           = 本片該台 RDMA 實際送出張數（送出前後 sent_frames 有增加才算）
//   grabbed        = 本片該台組好的送出幀數（相機層；> sent 表示 RDMA 那段漏了）
//   stitch_dropped = 本片該台作廢的**相機幀**數（拼接到一半掉幀 → 半張作廢 + BlockID 缺口；G120）
//   send_failed    = 本片交給 RDMA 但沒送出的張數（RDMA 已斷 → 靜默丟棄的那些）
//   done           = 已 GRAB_START 且本片所有相機都已停（收滿 / 故障 / GRAB_STOP）
//   complete       = done && frames_per_panel>0 && 每台 sent==frames_per_panel、未故障、
//                    stitch_dropped==0、send_failed==0 —— **false 時這片不可信**
//
// 落地（問題清單 C1，2026-12-05）：每片結束時 take_record() 產生一行 JSON（上面形狀 + panel_hash /
//   start / end / last_frame / end_reason），由 main 交給狀態 thread 在 state_mtx 外 append 到
//   <diag-dir>/_diag/grab_panels_<yyyyMMdd>.jsonl（append_panel_line）。每片只記一次。
inline int64_t wall_ms() {
    return (int64_t)std::chrono::duration_cast<std::chrono::milliseconds>(
        std::chrono::system_clock::now().time_since_epoch()).count();
}
// 本機時間 "2026-12-05 14:03:22.123"（0 = 空字串）
inline std::string local_stamp(int64_t ms) {
    if (ms <= 0) return "";
    const time_t sec = (time_t)(ms / 1000);
    struct tm tmv{};
    localtime_r(&sec, &tmv);
    char buf[96];
    std::snprintf(buf, sizeof(buf), "%04d-%02d-%02d %02d:%02d:%02d.%03d", tmv.tm_year + 1900, tmv.tm_mon + 1,
                  tmv.tm_mday, tmv.tm_hour, tmv.tm_min, tmv.tm_sec, (int)(ms % 1000));
    return buf;
}

class PanelReport {
public:
    // GRAB_START：取像 thread 啟動**之前**呼叫（持 state_mtx）。panel_hash = FrameHeader 的 frame_panel_hash(panel_id)
    void reset(const std::string& panel_id, uint32_t frames_per_panel, CamManager& mgr, uint32_t panel_hash = 0) {
        panel_id_ = panel_id;
        fpp_      = frames_per_panel;
        hash_     = panel_hash;
        start_ms_ = wall_ms();
        last_frame_ms_.store(0, std::memory_order_relaxed);
        started_  = true;
        frozen_   = false;
        logged_   = false;
        slots_.clear();
        by_id_.clear();
        for (auto& e : mgr.entries()) {
            auto s = std::make_unique<Slot>();
            s->cam_id = e.cam_id;
            s->ccd_id = e.ccd_id;
            s->cam    = e.cam.get();
            if ((size_t)e.cam_id >= by_id_.size()) by_id_.resize((size_t)e.cam_id + 1, nullptr);
            by_id_[e.cam_id] = s.get();
            slots_.push_back(std::move(s));
        }
    }

    // frame_cb（相機 thread，併發）：sent = 這張真的送出了；false = 交給 RDMA 但被丟（已斷線）
    void on_frame(uint16_t cam_id, bool sent) {
        if (cam_id >= by_id_.size() || !by_id_[cam_id]) return;
        (sent ? by_id_[cam_id]->sent : by_id_[cam_id]->send_failed).fetch_add(1, std::memory_order_relaxed);
        last_frame_ms_.store(wall_ms(), std::memory_order_relaxed);   // 只一次 atomic store（熱路徑不做 I/O）
    }

    // 本片結束 → 產生落地用的一行 JSON（持 state_mtx 呼叫；只做記憶體，**I/O 由呼叫端在鎖外做**）。
    //   reason：done（收滿 / 全部停）、grab_stop、load_recipe（下一片換 panel）、grab_start（沒換 panel 直接下一片）、
    //           rearm（重 ARM）、shutdown（行程結束）。
    // 沒開始過 / 這片已記過 → false。之後同一片不會再記（reset 才重來）。
    bool take_record(CamManager& mgr, const std::string& reason, std::string& line, int64_t end_ms = 0) {
        if (!started_ || logged_) return false;
        json j = to_json(mgr);
        if (end_ms <= 0) end_ms = wall_ms();
        char hx[16];
        std::snprintf(hx, sizeof(hx), "0x%08x", hash_);
        const int64_t lf = last_frame_ms_.load(std::memory_order_relaxed);
        j["panel_hash"]    = hx;
        j["start_ms"]      = start_ms_;
        j["end_ms"]        = end_ms;
        j["start"]         = local_stamp(start_ms_);
        j["end"]           = local_stamp(end_ms);
        j["last_frame_ms"] = lf;
        j["last_frame"]    = local_stamp(lf);
        j["end_reason"]    = reason;
        // 相機 SDK 的故障字串不保證是合法 UTF-8 → replace，不可讓 dump 丟例外
        line = j.dump(-1, ' ', false, json::error_handler_t::replace);
        logged_ = true;
        return true;
    }
    bool needs_record() const { return started_ && !logged_; }

    // 相機即將被關（GRAB_STOP / 重 ARM / 結束）前呼叫：抓下最後的計數，之後不再讀相機物件
    void freeze(CamManager& mgr) {
        if (!started_ || frozen_) return;
        refresh(mgr);
        frozen_ = true;
    }

    json to_json(CamManager& mgr) {
        if (started_ && !frozen_) refresh(mgr);
        json cams = json::array();
        bool any_running = false, all_ok = !slots_.empty();
        for (auto& s : slots_) {
            const uint64_t sent = s->sent.load(std::memory_order_relaxed);
            const uint64_t sfail = s->send_failed.load(std::memory_order_relaxed);
            any_running = any_running || s->running;
            std::string err;
            if (s->faulted)            err = s->fault.empty() ? "相機故障" : s->fault;
            else if (sfail > 0)        err = "RDMA 未送出 " + std::to_string(sfail) + " 張（連線已斷）";
            else if (s->dropped > 0)   err = "拼接中掉幀，作廢 " + std::to_string(s->dropped) + " 張相機幀（G120）";
            else if (fpp_ > 0 && !s->running && sent < fpp_)
                err = "只送出 " + std::to_string(sent) + "/" + std::to_string(fpp_) + " 張";
            if (!(fpp_ > 0 && sent == fpp_ && !s->faulted && s->dropped == 0 && sfail == 0)) all_ok = false;
            cams.push_back({{"cam_id", s->cam_id}, {"ccd_id", s->ccd_id},
                            {"sent", sent}, {"grabbed", s->grabbed},
                            {"stitch_dropped", s->dropped}, {"send_failed", sfail},
                            {"faulted", s->faulted}, {"error", err}});
        }
        const bool done = started_ && !any_running;
        return json{{"panel_id", panel_id_}, {"started", started_},
                    {"frames_per_panel", fpp_}, {"done", done},
                    {"complete", done && fpp_ > 0 && all_ok}, {"cams", cams}};
    }

private:
    struct Slot {
        uint16_t    cam_id = 0;
        std::string ccd_id;
        ICamera*    cam = nullptr;       // reset 當下的相機物件；freeze 後不再碰
        std::atomic<uint64_t> sent{0}, send_failed{0};
        // 以下由 refresh 自相機讀（state_mtx 內）
        uint64_t    grabbed = 0, dropped = 0;
        bool        running = false, faulted = false;
        std::string fault;
    };

    void refresh(CamManager& mgr) {
        for (auto& s : slots_) {
            // 只讀「reset 當下那個」相機物件：重 ARM 換了物件就不讀（避免拿新物件的 0 蓋掉上一片）
            ICamera* c = nullptr;
            for (auto& e : mgr.entries())
                if (e.cam_id == s->cam_id && e.cam.get() == s->cam) { c = s->cam; break; }
            if (!c) { s->running = false; continue; }
            s->grabbed = c->grabbed();
            s->dropped = c->dropped();
            s->running = c->is_running();
            s->faulted = c->is_faulted();
            s->fault   = s->faulted ? c->fault_message() : std::string();
        }
    }

    std::string panel_id_;
    uint32_t    fpp_ = 0;
    uint32_t    hash_ = 0;
    int64_t     start_ms_ = 0;
    std::atomic<int64_t> last_frame_ms_{0};   // frame_cb 寫（relaxed），take_record 讀
    bool        started_ = false, frozen_ = false, logged_ = false;
    std::vector<std::unique_ptr<Slot>> slots_;
    std::vector<Slot*>                 by_id_;   // cam_id → slot（reset 後唯讀，frame_cb 免鎖查）
};

// ---- 每片報告落地檔（問題清單 C1，2026-12-05）----
// <dir>/_diag/grab_panels_<yyyyMMdd>.jsonl（日期 = 寫入當下本機日期）；dir 開頭的 "~" 展開成 $HOME。
inline std::string expand_home(const std::string& p) {
    if (p.empty() || p[0] != '~') return p;
    const char* h = std::getenv("HOME");
    return std::string(h ? h : "") + p.substr(1);
}
inline std::string panel_log_path(const std::string& dir, int64_t ms) {
    const time_t sec = (time_t)(ms / 1000);
    struct tm tmv{};
    localtime_r(&sec, &tmv);
    char d[48];
    std::snprintf(d, sizeof(d), "%04d%02d%02d", tmv.tm_year + 1900, tmv.tm_mon + 1, tmv.tm_mday);
    return expand_home(dir) + "/_diag/grab_panels_" + d + ".jsonl";
}
// append 一行（必要時建 <dir> 與 <dir>/_diag）。失敗回 false + err（呼叫端只印 stderr，不影響取像）。
// **不可**在 frame_cb 或持 state_mtx 時呼叫（磁碟慢會拖住取像 / 8100）。
inline bool append_panel_line(const std::string& dir, const std::string& line, std::string& err, int64_t ms = 0) {
    if (dir.empty()) { err = "未設定 diag 目錄"; return false; }
    const std::string diag = expand_home(dir) + "/_diag";
    for (size_t i = 1; i <= diag.size(); ++i) {          // mkdir -p
        if (i < diag.size() && diag[i] != '/') continue;
        const std::string d = diag.substr(0, i);
        if (::mkdir(d.c_str(), 0755) != 0 && errno != EEXIST) {
            err = "建立 " + d + " 失敗：" + std::strerror(errno);
            return false;
        }
    }
    const std::string path = panel_log_path(dir, ms > 0 ? ms : wall_ms());
    std::ofstream f(path, std::ios::app | std::ios::binary);
    if (!f) { err = "開不了 " + path + "：" + std::strerror(errno); return false; }
    f << line << '\n';
    f.flush();
    if (!f) { err = "寫入 " + path + " 失敗"; return false; }
    return true;
}

// ---- GRAB_STOP 有限等待（2026-12-05：eBUS 實機 GRAB_STOP 後 8100 永久卡死）----
// 8100 是單連線、單 thread：handler 卡住 = 全部命令（含 CHECK_HEALTH）都卡、listen 佇列滿。
// 停止本體（停相機 + 斷 RDMA，持 state_mtx）改在背景 thread 跑，8100 只等 timeout：
//   完成 → 回 OK（與舊版相同）；逾時 → 回 ERR（附卡在哪一台、哪一步），本體繼續在背景跑，
//   期間其他命令回 busy、CHECK_HEALTH 回上一份快照 + busy 欄位（不碰 state_mtx）。
// 卡住的停止**不可中途放棄**（相機物件正被 SDK 使用）→ 背景 thread 不取消；行程結束時若仍卡住
// 由 main 直接 _Exit（不解構）。systemd watchdog 照樣在卡滿 120s 時重啟（main 的 Pinger 有看這裡）。

// 停止進度：哪一台 / 哪一步（相機 stop() 內的細步由 ICamera::stop_phase 提供）
class StopTrace {
public:
    void at_cam(ICamera* cam, int cam_id, const std::string& ccd) {
        std::lock_guard<std::mutex> lk(m_); cam_ = cam; cam_id_ = cam_id; ccd_ = ccd; step_.clear();
    }
    void at_step(const std::string& step) {
        std::lock_guard<std::mutex> lk(m_); cam_ = nullptr; cam_id_ = -1; ccd_.clear(); step_ = step;
    }
    void clear() { at_step(""); }
    // 給人看的一句話，例「cam53（CCD53）stop()：關閉:PvStream::Close」
    std::string describe() const {
        std::lock_guard<std::mutex> lk(m_);
        if (cam_) {
            const std::string ph = cam_->stop_phase();   // atomic；cam_ 在 at_step/clear 之前不會被解構
            return "cam" + std::to_string(cam_id_) + (ccd_.empty() ? "" : "（" + ccd_ + "）") + " stop()" +
                   (ph.empty() ? "" : "：" + ph);
        }
        return step_;
    }
private:
    mutable std::mutex m_;
    ICamera*    cam_ = nullptr;
    int         cam_id_ = -1;
    std::string ccd_, step_;
};

// 逐台停相機並記錄進度，再交給 stop_all 解構（解構也可能卡：例 eBUS 的 PvDeviceAdapter）。
// 呼叫端持 state_mtx。stop() 冪等，stop_all 再呼叫一次只剩解構。
inline void stop_cams_traced(CamManager& mgr, StopTrace& t) {
    for (auto& e : mgr.entries()) {
        if (!e.cam) continue;
        t.at_cam(e.cam.get(), e.cam_id, e.ccd_id);
        e.cam->stop();
    }
    t.at_step("釋放相機物件（解構）");
    mgr.stop_all();
    t.clear();
}

// 背景跑一個工作、呼叫端有限等待。只由單一 thread（8100）launch/wait；busy()/elapsed_ms() 任何 thread 可讀。
class BgTask {
public:
    ~BgTask() {
        if (!th_.joinable()) return;
        if (busy()) th_.detach();      // 仍卡著：main 應已 _Exit；保險起見不讓 ~thread terminate
        else th_.join();
    }
    bool busy() const { return busy_.load(); }
    int64_t elapsed_ms() const {
        return busy() ? now_ms() - since_ms_.load() : 0;
    }
    // 前一個工作必須已結束（busy()==false）
    void launch(std::function<void()> fn) {
        if (th_.joinable()) th_.join();
        { std::lock_guard<std::mutex> lk(m_); done_ = false; }
        since_ms_ = now_ms();
        busy_ = true;
        th_ = std::thread([this, fn] {
            try { fn(); } catch (...) {}
            { std::lock_guard<std::mutex> lk(m_); done_ = true; busy_ = false; }
            cv_.notify_all();
        });
    }
    // 等到完成或逾時；完成回 true（並回收 thread）
    bool wait_ms(int64_t ms) {
        std::unique_lock<std::mutex> lk(m_);
        const bool ok = cv_.wait_for(lk, std::chrono::milliseconds(ms), [this] { return done_; });
        lk.unlock();
        if (ok && th_.joinable()) th_.join();
        return ok;
    }
private:
    static int64_t now_ms() {
        return std::chrono::duration_cast<std::chrono::milliseconds>(
            std::chrono::steady_clock::now().time_since_epoch()).count();
    }
    std::thread th_;
    std::mutex m_;
    std::condition_variable cv_;
    bool done_ = true;
    std::atomic<bool>    busy_{false};
    std::atomic<int64_t> since_ms_{0};
};

} // namespace grab_flow
