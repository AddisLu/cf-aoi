#include "control_server.h"

#include <arpa/inet.h>
#include <netinet/in.h>
#include <netinet/tcp.h>
#include <poll.h>
#include <sys/socket.h>
#include <unistd.h>

#include <algorithm>
#include <cerrno>
#include <chrono>
#include <cstdio>
#include <cstring>
#include <functional>
#include <string>
#include <thread>
#include <vector>

#include <nlohmann/json.hpp>

#include "../../shared/cfaoi_version.h"

using json = nlohmann::json;

// ---- 連線讀輔助（與 IP 端 control_server.cpp 相同模式）----
// 阻塞式 recv 累積進緩衝、以 '\n' 切行（尾端 '\r' 相容 CRLF）。
// ⚠️ 已知限制（docs/code_review_20260802.md B16）：buf 無上限——客戶端持續送不含 '\n' 的資料會無限累積。
// B10 已修（2026-12-09）：收資料前先 wait（poll，每秒醒來看 stop / 新連線），stop() 也會 shutdown 目前的
// client fd → systemctl stop 不再卡 90 秒等 systemd 強殺。
namespace {

struct ConnReader {
    int fd;
    std::vector<uint8_t> buf;
    std::function<bool()> wait;   // 回 false = 不要再讀（stop / 被新連線取代）
    explicit ConnReader(int f) : fd(f) {}

    bool fill() {
        if (wait && !wait()) return false;
        uint8_t tmp[4096];
        ssize_t n = ::recv(fd, tmp, sizeof(tmp), 0);
        if (n <= 0) return false;
        buf.insert(buf.end(), tmp, tmp + n);
        return true;
    }

    bool read_line(std::string& line) {
        while (true) {
            auto it = std::find(buf.begin(), buf.end(), (uint8_t)'\n');
            if (it != buf.end()) {
                size_t len = it - buf.begin();
                line.assign((char*)buf.data(), len);
                if (!line.empty() && line.back() == '\r') line.pop_back();
                buf.erase(buf.begin(), it + 1);
                return true;
            }
            if (!fill()) return false;
        }
    }
};

bool send_line(int fd, const std::string& s) {
    std::string msg = s + "\n";
    size_t off = 0;
    while (off < msg.size()) {
        ssize_t n = ::send(fd, msg.data() + off, msg.size() - off, 0);
        if (n <= 0) return false;
        off += (size_t)n;
    }
    return true;
}

// 死連線偵測（2026-12-09 換控制網交換機時，Control 端消失但 FIN/RST 沒送到 → 8100 一直被半開連線佔住，
// 新連線全卡在 backlog）：keepalive 閒置 10s 起每 5s 探一次、3 次沒回 → 核心關掉連線，約 25s 偵測到；
// TCP_USER_TIMEOUT 30s：送出的資料 30s 沒被確認也算斷。
void tune_client_socket(int fd) {
    int on = 1, idle = 10, intvl = 5, cnt = 3;
    unsigned int user_timeout_ms = 30000;
    ::setsockopt(fd, SOL_SOCKET, SO_KEEPALIVE, &on, sizeof(on));
    ::setsockopt(fd, IPPROTO_TCP, TCP_KEEPIDLE, &idle, sizeof(idle));
    ::setsockopt(fd, IPPROTO_TCP, TCP_KEEPINTVL, &intvl, sizeof(intvl));
    ::setsockopt(fd, IPPROTO_TCP, TCP_KEEPCNT, &cnt, sizeof(cnt));
    ::setsockopt(fd, IPPROTO_TCP, TCP_USER_TIMEOUT, &user_timeout_ms, sizeof(user_timeout_ms));
}

int64_t mono_ms() {
    return std::chrono::duration_cast<std::chrono::milliseconds>(
        std::chrono::steady_clock::now().time_since_epoch()).count();
}

// 目前的 client 閒置超過這麼久、又有新連線在排隊 → 讓新連線接手（Control 心跳每幾秒一次，活著的不會閒置這麼久）
constexpr int64_t kReplaceIdleMs = 20000;

} // namespace

// -----------------------------------------------------------------------

ControlServer::ControlServer(int port) : port_(port) {}

ControlServer::~ControlServer() { stop(); }

bool ControlServer::start() {
    listen_fd_ = ::socket(AF_INET, SOCK_STREAM, 0);
    if (listen_fd_ < 0) { perror("[ctrl] socket"); return false; }

    int opt = 1;
    ::setsockopt(listen_fd_, SOL_SOCKET, SO_REUSEADDR, &opt, sizeof(opt));

    sockaddr_in addr{};
    addr.sin_family      = AF_INET;
    addr.sin_addr.s_addr = INADDR_ANY;
    addr.sin_port        = htons((uint16_t)port_);

    if (::bind(listen_fd_, (sockaddr*)&addr, sizeof(addr)) < 0) {
        perror("[ctrl] bind"); ::close(listen_fd_); listen_fd_ = -1; return false;
    }
    if (::listen(listen_fd_, 1) < 0) {
        perror("[ctrl] listen"); ::close(listen_fd_); listen_fd_ = -1; return false;
    }

    running_ = true;
    // watchdog：listen 已成功 = 迴圈即將開跑；在這裡就標記在線，否則 Pinger 首次檢查可能早於
    // run() 第一行 → 誤報「命令迴圈已退出」（2026-10-05 Spark 每次啟動都印一次）
    live_.loop_alive = true;
    thread_  = std::thread(&ControlServer::run, this);
    printf("[ctrl] Grab 命令 server 監聽 port %d\n", port_);
    return true;
}

void ControlServer::stop() {
    live_.stopping = true;   // watchdog：正常結束，不是卡死
    running_ = false;
    if (listen_fd_ >= 0) { ::shutdown(listen_fd_, SHUT_RDWR); ::close(listen_fd_); listen_fd_ = -1; }
    // 連著的 client 也要解開，否則命令 thread 停在 recv、join 不回來（B10）
    const int cfd = client_fd_.load();
    if (cfd >= 0) ::shutdown(cfd, SHUT_RDWR);
    if (thread_.joinable()) thread_.join();
}

void ControlServer::run() {
    while (running_) {
        sockaddr_in peer{};
        socklen_t plen = sizeof(peer);
        int fd = ::accept(listen_fd_, (sockaddr*)&peer, &plen);
        if (fd < 0) {
            if (!running_) break;
            // B11 已修：暫時性錯誤不再永久退出 accept 迴圈（舊版 8100 會靜默死亡而行程續活）
            if (errno == EINTR || errno == ECONNABORTED || errno == EPROTO) continue;
            if (errno == EMFILE || errno == ENFILE || errno == ENOBUFS || errno == ENOMEM) {
                perror("[ctrl] accept（資源暫時不足，1 秒後重試）");
                std::this_thread::sleep_for(std::chrono::seconds(1));
                continue;
            }
            perror("[ctrl] accept");
            break;
        }
        tune_client_socket(fd);
        char ip[INET_ADDRSTRLEN];
        ::inet_ntop(AF_INET, &peer.sin_addr, ip, sizeof(ip));
        printf("[ctrl] Control 連入：%s\n", ip);
        fflush(stdout);
        { std::lock_guard<std::mutex> lk(client_mtx_); client_ip_ = ip; }
        client_fd_ = fd;
        const char* why = handle_client(fd);
        client_fd_ = -1;
        { std::lock_guard<std::mutex> lk(client_mtx_); client_ip_.clear(); }
        ::close(fd);
        printf("[ctrl] Control 斷線（%s）\n", why);
        fflush(stdout);
    }
    live_.loop_alive = false;
}

// ---------------------------------------------------------------------------
// handle_client — 單客戶端命令迴圈（11 命令 dispatch；一次服一個 client，序列處理——
// 所有命令 handler 都跑在這條 thread 上，彼此天然序列化，不需對 mac_map_ 等再加鎖）。
// 錯誤語意約定：
//   - 缺 params 而分支直接取 req["params"] 者（LOAD_RECIPE / SET_CAM_PARAMS / TUNE_MEAN）：
//     nlohmann 對剛插入的 null 呼叫 .value() 會擲 type_error → 外層 catch 回 ERR "parse error"
//     （誠實 ERR、不 crash；訊息歸類稍粗但可接受）。
//   - cam_id 邊界：這層只擋明顯非法（<0）；「該 cam_id 是否存在」由 main.cpp handler 對照
//     實際相機清單判定（★5 修法：不可在這層寫死 cam_id==0，否則第二台起全被擋死）。
// ---------------------------------------------------------------------------
const char* ControlServer::handle_client(int fd) {
    ConnReader reader(fd);
    std::string line;
    int64_t last_activity = mono_ms();
    const char* why = "對方關閉或連線中斷";
    // 收下一筆前：每秒醒來一次。stop → 結束；閒置 20s 又有新連線排隊 → 讓新的接手（舊的多半是死連線）
    reader.wait = [&]() -> bool {
        while (true) {
            if (!running_) { why = "Grab 停止中"; return false; }
            pollfd p[2] = {{fd, POLLIN, 0}, {listen_fd_, POLLIN, 0}};
            const int lfd = listen_fd_;
            const nfds_t n = lfd >= 0 ? 2 : 1;
            if (lfd < 0) p[1].fd = -1;
            int r = ::poll(p, n, 1000);
            if (r < 0) { if (errno == EINTR) continue; why = "poll 失敗"; return false; }
            if (!running_) { why = "Grab 停止中"; return false; }   // stop() shutdown client fd 也會喚醒 poll
            if (p[0].revents) return true;   // 有資料 / 對方關閉 / 錯誤 → 交給 recv 判斷
            if (n == 2 && (p[1].revents & POLLIN) && mono_ms() - last_activity >= kReplaceIdleMs) {
                why = "閒置 20 秒以上且有新連線，由新連線接手";
                return false;
            }
        }
    };

    while (running_ && reader.read_line(line)) {
        if (line.empty()) continue;
        sdwd::BusyGuard busy(live_.busy_since_ms);   // watchdog：單一命令卡超過上限 → systemd 重啟

        json resp;
        try {
            json req = json::parse(line);
            int  seq = req.value("seq", 0);
            std::string cmd = req.value("cmd", "");
            resp["seq"] = seq;
            // params 原樣交給 handler（降級參數等）；缺 = ""
            const std::string params = req.contains("params") ? req["params"].dump() : std::string();
            // 成功時把 handler 給的附加欄位併進回應（空 = 不附，回應與舊版逐字相同）
            auto merge_extra = [&](const std::string& extra) {
                if (extra.empty()) return;
                // ⚠️ 解析結果必須先存進具名變數再迭代：range-for 只延長 items() 回傳的 proxy 的壽命，
                //    不延長它參考的暫存 json → 直接寫 json::parse(extra).items() 會對已銷毀的物件迭代
                //    （2026-12-19 UpGrab 實機：GRAB_ARM 帶 cam_count → 8100 執行緒空轉、不回覆、看門狗重啟）。
                try {
                    const json ex = json::parse(extra);
                    for (auto& kv : ex.items()) resp[kv.key()] = kv.value();
                } catch (...) {}
            };
            // 背景停止進行中（GRAB_STOP 逾時後）：除 CHECK_HEALTH / GRAB_STOP 外一律回 busy，
            // 不讓命令去搶被停止流程持有的 state_mtx（否則 8100 又被卡死）。平常 busy_fn_ 回 "" → 不影響。
            const std::string busy = (busy_fn_ && cmd != "CHECK_HEALTH" && cmd != "GRAB_STOP") ? busy_fn_() : "";

            if (!busy.empty()) {
                resp["status"] = "ERR";
                resp["error"]  = busy;
                resp["detail"] = {{"kind", "busy"}, {"requested", 0}, {"available", -1},
                                  {"missing", json::array()}, {"failed", json::array()}, {"dest", ""}};
                printf("[ctrl] %s → ERR（busy：%s）\n", cmd.c_str(), busy.c_str());

            } else if (cmd == "CHECK_HEALTH") {
                resp["status"] = "OK";
                resp["version"] = CFAOI_GRAB_VERSION;
                if (status_fn_) {
                    // status_fn_ 回傳 JSON 物件字串，嵌入 data 欄位
                    try { resp["data"] = json::parse(status_fn_()); }
                    catch (...) { resp["data"] = status_fn_(); }
                }

            } else if (cmd == "LOAD_RECIPE") {
                // 更新 panel_id/panel_hash（不取像）。params 缺席 → 擲例外 → ERR（見函式頭約定）。
                // ⚠️ 已知限制（B18）：無 handler 時仍回 OK（靜默成功反模式；實務上 main.cpp 必接線）。
                std::string recipe   = req["params"].value("recipe",   "");
                std::string panel_id = req["params"].value("panel_id", "");
                if (recipe_fn_) recipe_fn_(recipe, panel_id);
                resp["status"] = "OK";
                printf("[ctrl] LOAD_RECIPE recipe=%s panel_id=%s\n",
                       recipe.c_str(), panel_id.c_str());

            } else if (cmd == "GRAB_ARM") {
                if (!arm_fn_) {
                    resp["status"] = "ERR";
                    resp["error"]  = "no handler";
                } else {
                    std::string err, detail, extra;
                    bool ok = arm_fn_(params, err, detail, extra);
                    resp["status"] = ok ? "OK" : "ERR";
                    if (ok) merge_extra(extra);
                    if (!ok) resp["error"] = err;
                    if (!ok && !detail.empty()) {
                        try { resp["detail"] = json::parse(detail); } catch (...) {}
                    }
                }
                printf("[ctrl] GRAB_ARM → %s\n", resp["status"].get<std::string>().c_str());

            } else if (cmd == "GRAB_START") {
                // timeout_ms 這裡有解析、有印 log，但 main.cpp 的 handler 目前忽略它
                // （⚠️ docs/code_review_20260802.md B8：Grab 端無 per-panel watchdog，逾時控管在上位機）。
                int timeout_ms = 40000;
                int frames_per_panel = 0;   // 0 = 連續（legacy）；>0 = 每台收滿 N 張自動停
                if (req.contains("params")) {
                    if (req["params"].contains("timeout_ms"))
                        timeout_ms = req["params"]["timeout_ms"].get<int>();
                    if (req["params"].contains("frames_per_panel"))
                        frames_per_panel = req["params"]["frames_per_panel"].get<int>();
                }

                if (!start_fn_) {
                    resp["status"] = "ERR";
                    resp["error"]  = "no handler";
                } else {
                    std::string err, detail, extra;
                    bool ok = start_fn_(timeout_ms, frames_per_panel, params, err, detail, extra);
                    resp["status"] = ok ? "OK" : "ERR";
                    if (ok) merge_extra(extra);
                    if (!ok) resp["error"] = err;
                    if (!ok && !detail.empty()) {
                        try { resp["detail"] = json::parse(detail); } catch (...) {}
                    }
                }
                printf("[ctrl] GRAB_START timeout_ms=%d frames_per_panel=%d → %s\n",
                       timeout_ms, frames_per_panel,
                       resp["status"].get<std::string>().c_str());

            } else if (cmd == "GRAB_STOP") {
                // ⚠️ 已知限制（B18）：無 handler 時仍回 OK（同 LOAD_RECIPE 註記）。
                std::string err;
                const bool ok = stop_fn_ ? stop_fn_(err) : true;
                resp["status"] = ok ? "OK" : "ERR";
                if (!ok) resp["error"] = err;
                printf("%s\n", ok ? "[ctrl] GRAB_STOP" : "[ctrl] GRAB_STOP → ERR（逾時，停止在背景繼續）");

            } else if (cmd == "SET_CAM_PARAMS") {
                auto& prms   = req["params"];
                int   cam_id  = prms.value("cam_id",      0);
                float exp_us  = prms.value("exposure_us", 0.0f);
                int   gain_raw= prms.value("gain_raw",    256);

                // cam_id 的有效性由 handler 對照實際相機清單判定（這裡只擋明顯非法值）；
                // 舊版寫死 cam_id != 0 → ERR，導致第二台起完全無法調曝光/增益。
                // 邊界出處（Gap #2 Stage 0：probe_cam_nodes 對 raL8192-12gm 實測）：
                //   exposure_us ∈ [2,10000]µs——下限=相機最小曝光；上限為保護值（線掃 3000 行
                //   × 10000µs = 30s/幀，已遠超 TUNE_MEAN 自適應逾時上限 15s，再大無意義）。
                //   gain_raw ∈ [256,2047]——GainRaw 節點實測 min/max（256 = 0dB 基準）。
                if (cam_id < 0) {
                    resp["status"] = "ERR";
                    resp["error"]  = "invalid cam_id " + std::to_string(cam_id);
                } else if (exp_us < 2.0f || exp_us > 10000.0f) {
                    resp["status"] = "ERR";
                    resp["error"]  = "exposure_us out of range [2.0, 10000.0]";
                } else if (gain_raw < 256 || gain_raw > 2047) {
                    resp["status"] = "ERR";
                    resp["error"]  = "gain_raw out of range [256, 2047]";
                } else if (!set_cam_fn_) {
                    resp["status"] = "ERR";
                    resp["error"]  = "no handler";
                } else {
                    float exp_actual; int gain_actual;
                    std::string err;
                    bool ok = set_cam_fn_(cam_id, exp_us, gain_raw,
                                          exp_actual, gain_actual, err);
                    if (ok) {
                        resp["status"]             = "OK";
                        resp["cam_id"]             = cam_id;
                        resp["exposure_us"]        = exp_us;
                        resp["gain_raw"]           = gain_raw;
                        resp["exposure_us_actual"] = exp_actual;
                        resp["gain_raw_actual"]    = gain_actual;
                    } else {
                        resp["status"] = "ERR";
                        resp["error"]  = err;
                    }
                    printf("[ctrl] SET_CAM_PARAMS cam=%d exp=%.1f gain=%d → %s\n",
                           cam_id, exp_us, gain_raw,
                           resp["status"].get<std::string>().c_str());
                }

            } else if (cmd == "GET_CAM_PARAMS") {
                // 依 cam_id 讀該台實際曝光/增益；該台未開 → handler 回 cam_config.json 條目（main.cpp）。
                int cam_id = req.contains("params")
                             ? req["params"].value("cam_id", 0) : 0;

                if (cam_id < 0) {
                    resp["status"] = "ERR";
                    resp["error"]  = "invalid cam_id " + std::to_string(cam_id);
                } else if (!get_cam_fn_) {
                    resp["status"] = "ERR";
                    resp["error"]  = "no handler";
                } else {
                    float exp_actual; int gain_actual;
                    std::string err;
                    bool ok = get_cam_fn_(cam_id, exp_actual, gain_actual, err);
                    if (ok) {
                        resp["status"]      = "OK";
                        resp["cam_id"]      = cam_id;
                        resp["exposure_us"] = exp_actual;
                        resp["gain_raw"]    = gain_actual;
                    } else {
                        resp["status"] = "ERR";
                        resp["error"]  = err;
                    }
                }

            } else if (cmd == "GET_EDGE") {
                if (!get_edge_fn_) {
                    resp["status"] = "ERR";
                    resp["error"]  = "no handler";
                } else {
                    resp["status"] = "OK";
                    resp["data"]   = json::parse(get_edge_fn_());
                }

            } else if (cmd == "LIST_CAMERAS") {
                // 唯讀列舉（不開相機、不改相機）+ cam_map annotate；串流中並存已實測不掉幀（STATUS）。
                if (!list_cam_fn_) {
                    resp["status"] = "ERR";
                    resp["error"]  = "no handler";
                } else {
                    resp["status"] = "OK";
                    // list_cam_fn_ 回傳 cameras JSON array 字串，嵌入 cameras 欄位
                    try { resp["cameras"] = json::parse(list_cam_fn_()); }
                    catch (...) { resp["cameras"] = json::array(); }
                }

            } else if (cmd == "GET_CAM_NODES") {
                // ★4 修法：依 cam_id 路由 + 回聲；未知 cam_id 回 ERR（不再靜默回第一台的值）。
                int cam_id = req.contains("params")
                             ? req["params"].value("cam_id", 0) : 0;
                if (!get_nodes_fn_) {
                    resp["status"] = "ERR"; resp["error"] = "no handler";
                } else if (cam_id < 0) {
                    resp["status"] = "ERR"; resp["error"] = "invalid cam_id " + std::to_string(cam_id);
                } else {
                    std::string js, err;
                    resp["cam_id"] = cam_id;          // 回聲 cam_id，讓呼叫端能確認問到的是哪一台
                    if (get_nodes_fn_(cam_id, js, err)) {
                        resp["status"] = "OK";
                        try { resp["nodes"] = json::parse(js); }
                        catch (...) { resp["nodes"] = json::object(); }
                    } else {
                        resp["status"] = "ERR"; resp["error"] = err;
                    }
                }

            } else if (cmd == "SET_CAM_MAP") {
                // Gap #21 綁定動作：Control 送完整映射表 → 寫 cam_map.json 並重載。
                // 刻意要求「完整表」而非增量：增量語意（改一筆、刪一筆）在兩端各自維護狀態時
                // 極易分歧；一次覆蓋全表，Control 畫面上看到什麼就是檔案裡的什麼。
                if (!set_map_fn_) {
                    resp["status"] = "ERR"; resp["error"] = "no handler";
                } else if (!req.contains("params") || !req["params"].contains("entries")
                           || !req["params"]["entries"].is_array()) {
                    resp["status"] = "ERR"; resp["error"] = "params.entries 必須是陣列";
                } else {
                    int written = 0; std::string path, err;
                    if (set_map_fn_(req["params"]["entries"].dump(), written, path, err)) {
                        resp["status"]  = "OK";
                        resp["written"] = written;
                        resp["path"]    = path;
                    } else {
                        resp["status"] = "ERR"; resp["error"] = err;
                    }
                    printf("[ctrl] SET_CAM_MAP %d 筆 → %s\n", written,
                           resp["status"].get<std::string>().c_str());
                }

            } else if (cmd == "TUNE_MEAN") {
                // 邊界同 SET_CAM_PARAMS（出處見該分支註解）。params 缺席 → 擲例外 → ERR（函式頭約定）。
                // ⚠️ 測完曝光/增益會留在相機與 cam_config（runbook §5：調參後務必 SET_CAM_PARAMS 復原）。
                auto& prms    = req["params"];
                int   cam_id  = prms.value("cam_id",      0);
                float exp_us  = prms.value("exposure_us", 0.0f);
                int   gain_raw= prms.value("gain_raw",    256);
                if (cam_id < 0) {
                    resp["status"] = "ERR"; resp["error"] = "invalid cam_id " + std::to_string(cam_id);
                } else if (exp_us < 2.0f || exp_us > 10000.0f) {
                    resp["status"] = "ERR"; resp["error"] = "exposure_us out of range [2.0, 10000.0]";
                } else if (gain_raw < 256 || gain_raw > 2047) {
                    resp["status"] = "ERR"; resp["error"] = "gain_raw out of range [256, 2047]";
                } else if (!tune_mean_fn_) {
                    resp["status"] = "ERR"; resp["error"] = "no handler";
                } else {
                    float exp_actual; int gain_actual; double mean; std::string err;
                    bool ok = tune_mean_fn_(cam_id, exp_us, gain_raw,
                                            exp_actual, gain_actual, mean, err);
                    if (ok) {
                        resp["status"]             = "OK";
                        resp["cam_id"]             = cam_id;
                        resp["exposure_us_actual"] = exp_actual;
                        resp["gain_raw_actual"]    = gain_actual;
                        resp["mean_gray"]          = mean;
                    } else {
                        resp["status"] = "ERR";
                        resp["error"]  = err;
                    }
                    printf("[ctrl] TUNE_MEAN cam=%d exp=%.1f gain=%d → %s\n",
                           cam_id, exp_us, gain_raw,
                           resp["status"].get<std::string>().c_str());
                }

            } else {
                resp["status"] = "ERR";
                resp["error"]  = "unknown command: " + cmd;
            }

        } catch (const std::exception& e) {
            resp["status"] = "ERR";
            resp["error"]  = std::string("parse error: ") + e.what();
        }

        send_line(fd, resp.dump());
        last_activity = mono_ms();   // 從命令「做完」起算閒置：長命令（ARM 數十秒）不會被誤判成死連線
    }
    return why;
}
