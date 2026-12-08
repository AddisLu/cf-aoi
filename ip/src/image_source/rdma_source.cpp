// ═══ 📖 手冊對照（docs/html/cf-aoi-training.html，開啟後 ⌘K 搜章節）═══
// [手冊 ch5] N-slot ring + credit 背壓動畫（slot=seq%4、RNR 等待可視化）
// [手冊 r2] R2.3 兩端握手/背壓對照圖（本檔=IP 半邊）
// [手冊 p2] frame_validation 破案卡（NOCRC 兩端一致性）
// ═══════════════════════════════════════════════════════════════
// =============================================================================
// rdma_source.cpp — RdmaImageSource N-slot ring buffer 實作
// 改自 Reference/cfaoi_phase1/t40_e2e_server.cpp，升級為 N-slot + credit 背壓。
// =============================================================================
#include "rdma_source.h"
#include "diag/flight_recorder.h"
#include "FrameHeader.h"

#include <arpa/inet.h>
#include <chrono>
#include <cstring>
#include <cstdlib>
#include <cstdio>
#include <stdexcept>
#include <thread>
#include <csignal>
#include <poll.h>
#include <signal.h>

#include <cuda_runtime.h>

#define CUDA_OK(x) do {                                                    \
    cudaError_t _e = (x);                                                  \
    if (_e != cudaSuccess)                                                 \
        throw std::runtime_error(std::string("CUDA: ") +                  \
                                 cudaGetErrorString(_e));                  \
} while(0)

// ---------------------------------------------------------------------------
// SIGTERM / SIGINT（reconnect 模式才安裝）：收圖執行緒看到後關 queue → 主迴圈照正常路徑收尾
// （背景存圖寫完、印統計）再結束。第二次訊號恢復預設 = 立刻結束。
namespace {
std::atomic<bool> g_rdma_term{false};
extern "C" void rdma_term_handler(int sig) {
    g_rdma_term.store(true);
    std::signal(sig, SIG_DFL);
}
}  // namespace

bool RdmaImageSource::terminated_by_signal() {
    return g_rdma_term.load(std::memory_order_relaxed);
}

bool RdmaImageSource::stopping() const {
    return !running_.load(std::memory_order_relaxed) || g_rdma_term.load(std::memory_order_relaxed);
}

// ---------------------------------------------------------------------------
bool RdmaImageSource::init(const std::string& bind_ip, const std::string& port,
                            uint32_t n_slots, uint32_t max_payload,
                            FrameQueue& queue, bool reconnect) {
    n_slots_   = n_slots;
    slot_size_ = (uint32_t)(sizeof(FrameHeader) + max_payload);
    queue_     = &queue;
    reconnect_ = reconnect;

    size_t ring_bytes = (size_t)n_slots_ * slot_size_;

    printf("[rdma_source] 初始化 N-slot ring：n_slots=%u slot_size=%uMB total=%zuMB%s\n",
           n_slots_, slot_size_ >> 20, ring_bytes >> 20,
           reconnect_ ? "  斷線後重新等待連線（不結束行程）" : "");

    // ── ① 配置 N-slot pinned memory（GB10：cudaHostAlloc，不用 nvidia_peermem）────
    //    整個行程只配一次；之後每條連線都重用同一塊（MR 也重用，見 ensure_pd_and_mrs）。
    try {
        CUDA_OK(cudaHostAlloc(&ring_buf_, ring_bytes,
                              cudaHostAllocPortable | cudaHostAllocMapped));
        memset(ring_buf_, 0, ring_bytes);
    } catch (const std::exception& e) {
        fprintf(stderr, "[rdma_source] cudaHostAlloc 失敗：%s\n", e.what());
        return false;
    }
    rx_small_ = new uint8_t[4]();
    ctrl_buf_.assign(sizeof(MrInfoEx), 0);

    // ── ② listen（不再阻塞等第一條連線；接受連線在收圖執行緒裡做）──────────────
    try {
        conn_.listen_on(bind_ip.c_str(), port.c_str());
    } catch (const std::exception& e) {
        fprintf(stderr, "[rdma_source] RDMA listen 失敗：%s\n", e.what());
        conn_.close();
        if (ring_buf_) { cudaFreeHost(ring_buf_); ring_buf_ = nullptr; }
        return false;
    }

    if (reconnect_) {
        struct sigaction sa{};
        sa.sa_handler = rdma_term_handler;
        sigemptyset(&sa.sa_mask);
        sigaction(SIGTERM, &sa, nullptr);
        sigaction(SIGINT, &sa, nullptr);
    }

    running_.store(true);
    if (!reconnect_) {
        // 舊行為：init 阻塞到第一條連線建立（rdma-validate 依賴）
        if (!accept_one()) {
            running_.store(false);
            fprintf(stderr, "[rdma_source] 等待連線失敗\n");
            return false;
        }
    }
    // ── ⑤ 啟動收圖執行緒 ─────────────────────────────────────────────────────
    recv_thread_ = std::thread([this] { recv_thread_fn(); });
    return true;
}

// ---------------------------------------------------------------------------
// PD + MR：第一條連線時建立；之後的連線若在同一個 verbs context（同一張網卡）就直接重用。
// 萬一換了 context（理論上 bind 固定 IP 不會發生）→ 解除註冊、換新 PD、重新註冊。
bool RdmaImageSource::ensure_pd_and_mrs(ibv_context* ctx) {
    if (conn_.pd && conn_.pd->context == ctx) return true;
    if (conn_.pd) {
        fprintf(stderr, "[rdma_source] WARN: 新連線的 verbs context 不同 → 重建 PD 並重新註冊 MR\n");
        if (ctrl_mr_) { ibv_dereg_mr(ctrl_mr_); ctrl_mr_ = nullptr; }
        if (rx_mr_)   { ibv_dereg_mr(rx_mr_);   rx_mr_   = nullptr; }
        if (ring_mr_) { ibv_dereg_mr(ring_mr_); ring_mr_ = nullptr; }
        ibv_dealloc_pd(conn_.pd); conn_.pd = nullptr;
    }
    conn_.pd = ibv_alloc_pd(ctx);
    if (!conn_.pd) { perror("ibv_alloc_pd"); return false; }
    const size_t ring_bytes = (size_t)n_slots_ * slot_size_;
    ring_mr_ = conn_.reg(ring_buf_, ring_bytes, IBV_ACCESS_LOCAL_WRITE | IBV_ACCESS_REMOTE_WRITE);
    rx_mr_   = conn_.reg(rx_small_, 4, IBV_ACCESS_LOCAL_WRITE);
    ctrl_mr_ = conn_.reg(ctrl_buf_.data(), ctrl_buf_.size(), IBV_ACCESS_LOCAL_WRITE);
    return true;
}

void RdmaImageSource::reject_request(rdma_cm_event* ev) {
    rdma_cm_id* req = ev->id;
    char who[64] = "?";
    if (req) {
        const sockaddr* sa = rdma_get_peer_addr(req);
        if (sa && sa->sa_family == AF_INET)
            inet_ntop(AF_INET, &((const sockaddr_in*)sa)->sin_addr, who, sizeof(who));
    }
    rdma_reject(req, nullptr, 0);
    rdma_ack_cm_event(ev);
    rdma_destroy_id(req);
    ++rejected_;
    fprintf(stderr, "[rdma_source] ⚠ 已有一條連線在服務中 → 拒絕 %s 的新連線請求（一次只接一條）\n", who);
    FR_RECORD_INCIDENT("rdma_conn_rejected",
        std::string("服務中又來連線請求，已 reject：peer=") + who +
        "（兩個送端指到同一個 IP？或前一條連線卡住沒斷）");
}

// ---------------------------------------------------------------------------
// 等一條連線：CONNECT_REQUEST → 建 QP、預掛 N 個 WQE → accept → ESTABLISHED → min_rnr_timer
// → SEND MrInfoEx。每 200ms 看一次 stop/SIGTERM。成功回 true（connected_=true）。
bool RdmaImageSource::accept_one() {
    for (;;) {
        if (stopping()) return false;
        pollfd pfd{}; pfd.fd = conn_.ec->fd; pfd.events = POLLIN;
        const int pr = ::poll(&pfd, 1, 200);
        if (pr <= 0) continue;
        rdma_cm_event* ev = nullptr;
        if (rdma_get_cm_event(conn_.ec, &ev) != 0) continue;
        const rdma_cm_event_type et = ev->event;

        if (et == RDMA_CM_EVENT_CONNECT_REQUEST) {
            if (conn_.id) { reject_request(ev); continue; }   // 握手進行中又來一條
            rdma_cm_id* cm = ev->id;
            rdma_ack_cm_event(ev);
            try {
                if (!ensure_pd_and_mrs(cm->verbs)) throw std::runtime_error("PD/MR 建立失敗");
                conn_.open_conn(cm);
                // ── ③ 預掛 N 個 post_recv，每個指向一個 slot（= N 個初始 credit）。必須在 accept 前掛好。
                for (uint32_t i = 0; i < n_slots_; ++i)
                    conn_.post_recv(ring_mr_, (uint8_t*)ring_buf_ + (size_t)i * slot_size_,
                                    slot_size_, /*wr_id=*/i);
                conn_.accept_async();
            } catch (const std::exception& e) {
                fprintf(stderr, "[rdma_source] 接受連線失敗：%s → 回去等下一條\n", e.what());
                FR_RECORD_INCIDENT("rdma_conn_error", std::string("accept 失敗：") + e.what());
                if (!conn_.id) { rdma_reject(cm, nullptr, 0); rdma_destroy_id(cm); }
                else conn_.close_conn();
            }
            continue;
        }

        if (conn_.id && ev->id == conn_.id) {
            rdma_ack_cm_event(ev);
            if (et != RDMA_CM_EVENT_ESTABLISHED) {
                fprintf(stderr, "[rdma_source] 握手未完成（cm event %s）→ 回去等下一條\n", rdma_event_str(et));
                conn_.close_conn();
                continue;
            }
            printf("[rdma] connection established (server)\n");
            // ── ③.5 min_rnr_timer index 12 ≈ 0.64ms（預設 655ms 會讓吞吐崩潰，見不變式 23）
            {
                ibv_qp_attr qa{}; qa.min_rnr_timer = 12;
                int e = ibv_modify_qp(conn_.id->qp, &qa, IBV_QP_MIN_RNR_TIMER);
                if (e) fprintf(stderr, "[rdma_source] WARN: set min_rnr_timer 失敗 (%d)\n", e);
                else   printf("[rdma_source] min_rnr_timer = index 12 (~0.64ms)\n");
            }
            // ── ④ SEND MrInfoEx（N-slot 握手）；等送出完成最多 5 s
            MrInfoEx mi{};
            mi.addr      = (uint64_t)ring_buf_;
            mi.rkey      = ring_mr_->rkey;
            mi.len       = (uint32_t)((size_t)n_slots_ * slot_size_);
            mi.crc       = 0;
            mi.n_slots   = n_slots_;
            mi.slot_size = slot_size_;
            memcpy(ctrl_buf_.data(), &mi, sizeof(mi));
            bool sent = false;
            try {
                conn_.post_send(ctrl_mr_, ctrl_buf_.data(), sizeof(mi));
                const auto t0 = std::chrono::steady_clock::now();
                while (std::chrono::steady_clock::now() - t0 < std::chrono::seconds(5)) {
                    ibv_wc wc{};
                    const int n = ibv_poll_cq(conn_.cq, 1, &wc);
                    if (n < 0) break;
                    if (n == 0) { std::this_thread::sleep_for(std::chrono::microseconds(100)); continue; }
                    sent = (wc.status == IBV_WC_SUCCESS);
                    break;
                }
            } catch (const std::exception& e) {
                fprintf(stderr, "[rdma_source] MrInfoEx 送出失敗：%s\n", e.what());
            }
            if (!sent) {
                fprintf(stderr, "[rdma_source] MrInfoEx 握手沒完成 → 拆線，回去等下一條\n");
                FR_RECORD_INCIDENT("rdma_conn_error", "MrInfoEx 握手沒完成（5 s 內沒有送出完成）");
                conn_.close_conn();
                continue;
            }
            printf("[rdma_source] MrInfoEx 已送出：addr=0x%lx rkey=0x%x n_slots=%u slot_size=%uMB\n",
                   (unsigned long)ring_buf_, ring_mr_->rkey, n_slots_, slot_size_ >> 20);
            ++conn_count_;
            connected_.store(true);
            printf("[rdma_source] 開始接收幀（第 %llu 條連線，Grab 可送幀了）...\n",
                   (unsigned long long)conn_count_.load());
            return true;
        }

        rdma_ack_cm_event(ev);   // 其他（舊連線的 TIMEWAIT_EXIT 等）忽略
    }
}

// 服務中處理一個 CM 事件：回 true = 本連線已斷
bool RdmaImageSource::handle_cm_event_while_serving() {
    pollfd pfd{}; pfd.fd = conn_.ec->fd; pfd.events = POLLIN;
    if (::poll(&pfd, 1, 0) <= 0) return false;
    rdma_cm_event* ev = nullptr;
    if (rdma_get_cm_event(conn_.ec, &ev) != 0) return false;
    if (ev->event == RDMA_CM_EVENT_CONNECT_REQUEST) { reject_request(ev); return false; }
    const bool mine = (ev->id == conn_.id);
    const bool disc = mine && (ev->event == RDMA_CM_EVENT_DISCONNECTED ||
                               ev->event == RDMA_CM_EVENT_DEVICE_REMOVAL);
    rdma_ack_cm_event(ev);
    return disc;
}

// ---------------------------------------------------------------------------
// 外層：接受 → 收圖 → 拆線 →（reconnect）再接受。只有 stop()/SIGTERM 或非 reconnect 模式才關 queue。
void RdmaImageSource::recv_thread_fn() {
    double sum_crc_ms = 0, sum_cpy_ms = 0, sum_push_ms = 0;   // [診斷] 收端各階段累計
    bool first = true;
    while (!stopping()) {
        if (!(first && !reconnect_)) {          // 非 reconnect 模式的第一條已在 init 接好
            if (!accept_one()) break;
        }
        first = false;
        try {
            serve_conn(sum_crc_ms, sum_cpy_ms, sum_push_ms);
        } catch (const std::exception& e) {      // 例：斷線瞬間重掛 WQE 失敗（QP 已進錯誤狀態）
            fprintf(stderr, "[rdma_source] 收圖例外：%s → 拆這條連線\n", e.what());
            FR_RECORD_INCIDENT("rdma_conn_error", std::string("收圖例外：") + e.what());
        }
        connected_.store(false);
        conn_.close_conn();
        if (!reconnect_) break;
        if (!stopping())
        {
            const uint64_t n = recv_ok_.load() ? recv_ok_.load() : 1;
            printf("[rdma_source] 連線結束（累計 ok=%llu err=%llu｜每幀均 CRC=%.1fms memcpy=%.1fms push=%.1fms）"
                   "→ 回到等待下一條連線；配方、每片紀錄保留\n",
                   (unsigned long long)recv_ok_.load(), (unsigned long long)recv_err_.load(),
                   sum_crc_ms / n, sum_cpy_ms / n, sum_push_ms / n);
            fflush(stdout);
        }
    }
    if (g_rdma_term.load()) printf("[rdma_source] 收到停止訊號 → 結束收圖、讓主迴圈收尾\n");
    {
        uint64_t n = recv_ok_.load() ? recv_ok_.load() : 1;
        printf("[rdma_source] recv_thread 結束（ok=%llu err=%llu 連線 %llu 條、拒絕 %llu）｜每幀均: CRC=%.1fms memcpy=%.1fms push=%.1fms\n",
               (unsigned long long)recv_ok_.load(), (unsigned long long)recv_err_.load(),
               (unsigned long long)conn_count_.load(), (unsigned long long)rejected_.load(),
               sum_crc_ms / n, sum_cpy_ms / n, sum_push_ms / n);
    }
    // 收圖結束 → 關 queue 讓主迴圈的 next_frame/pop 回 false（佇列裡已收的幀主迴圈會先處理完）。
    // stop() 正常路徑也會呼叫 queue_->close()，重複呼叫安全（FrameQueue::close 是冪等的）。
    if (queue_) queue_->close();
}

// ---------------------------------------------------------------------------
// 一條連線的收圖迴圈：非阻塞 poll + 100μs sleep（可被 stop/SIGTERM 中斷）。
//
// ★ 釘點 1 的正確順序（sequential statements in single thread）：
// [手冊 ch5] ring 動畫的三步就是下面 [1][2][3]——順序不可換（換了=slot 覆寫風險）
//   [1] memcpy slot → payload（CPU 讀 pinned memory，slot data 安全複製出來）
//   [2] push_blocking（阻塞等 FrameQueue 有位置，payload 已 move 進佇列）
//   [3] post_recv（補 credit，此後 Grab 可重用此 slot）
//   C++17 happens-before + mutex release in push_blocking → 不需額外 fence。
//   只要 post_recv 在 push_blocking 之後，slot 就不會被 Grab 在 CPU 讀期間覆蓋。
// ---------------------------------------------------------------------------
void RdmaImageSource::serve_conn(double& sum_crc_ms, double& sum_cpy_ms, double& sum_push_ms) {
    while (!stopping()) {
        ibv_wc wc{};
        const int n = ibv_poll_cq(conn_.cq, 1, &wc);
        if (n < 0) {
            fprintf(stderr, "[rdma_source] ibv_poll_cq 失敗 → 拆這條連線\n");
            FR_RECORD_INCIDENT("rdma_conn_error", "ibv_poll_cq 失敗");
            return;
        }
        if (n == 0) {
            // RoCE v2：Grab 斷線後 WR_FLUSH_ERR 不保證立即出現 → 輪詢 CM 事件頻道（不變式 23）
            if (handle_cm_event_while_serving()) {
                printf("[rdma_source] 偵測到 Grab 斷線（CM DISCONNECTED）\n");
                return;
            }
            std::this_thread::sleep_for(std::chrono::microseconds(100));
            continue;
        }
        if (wc.status != IBV_WC_SUCCESS) {
            // 斷線時未用的 WQE 會以 WR_FLUSH_ERR 出現 = 正常斷線，不算錯。
            // 其他狀態（例：相機幀 > slot → LOC_LEN_ERR）＝ QP 已進錯誤狀態、這筆資料不可用：
            // 記遺失（header 不可信）＋ incident，拆線後回去等下一條（code_review I10：原本整個 session 結束）。
            if (wc.status == IBV_WC_WR_FLUSH_ERR) {
                printf("[rdma_source] 連線已關閉（WR_FLUSH_ERR）\n");
            } else {
                fprintf(stderr, "[rdma_source] WC 錯誤：%s（wr_id=%llu byte_len=%u）→ 拆這條連線\n",
                        ibv_wc_status_str(wc.status), (unsigned long long)wc.wr_id, wc.byte_len);
                ++recv_err_;
                {
                    LostFrame lf; lf.header_ok = false;
                    std::lock_guard<std::mutex> lk(lost_mtx_);
                    if (lost_.size() < 4096) lost_.push_back(lf);
                }
                FR_RECORD_INCIDENT("rdma_conn_error",
                    std::string("WC 錯誤 ") + ibv_wc_status_str(wc.status) +
                    " byte_len=" + std::to_string(wc.byte_len) +
                    "（LOC_LEN_ERR 多半是相機幀大於 slot：檢查 IP 的 width/height 設定）");
            }
            return;
        }

        if (wc.opcode != IBV_WC_RECV) {
            fprintf(stderr, "[rdma_source] WARN: 非 SEND/RECV（opcode=%d）\n",
                    (int)wc.opcode);
            continue;
        }

        // 資料落在哪個 slot 由「我們自己掛的 WQE」決定 → wr_id 即 slot 編號（不再由 seq 推算）
        uint32_t slot_id = (uint32_t)wc.wr_id;
        if (slot_id >= n_slots_) {          // 防呆：理論上不可能，錯了寧可拆線也不要亂讀記憶體
            fprintf(stderr, "[rdma_source] ERR wr_id=%llu 超出 slot 範圍（n_slots=%u）\n",
                    (unsigned long long)wc.wr_id, n_slots_);
            FR_RECORD_INCIDENT("rdma_conn_error", "wr_id 超出 slot 範圍");
            return;
        }
        uint8_t* slot = (uint8_t*)ring_buf_ + (size_t)slot_id * slot_size_;

        // 讀取 FrameHeader（pinned memory，CPU 直讀，無需 cudaMemcpy）
        FrameHeader h{};
        memcpy(&h, slot, sizeof(h));
        // seq 改由 header 取（SEND 無 imm）；uint64 全幅，不再受 imm 的 32-bit 截斷限制
        uint64_t seq = h.frameSeq;

        // 補 credit＝重掛「指向同一個 slot」的 WQE（錯誤幀也要補，否則 credit 漏光會假死）
        auto repost_slot = [&]() {
            conn_.post_recv(ring_mr_, slot, slot_size_, /*wr_id=*/slot_id);
        };
        // 記錄被丟棄的幀，供消費端標記「該片不完整」（不記＝靜默漏檢）
        auto record_lost = [&](bool header_ok) {
            LostFrame lf;
            lf.header_ok = header_ok;
            if (header_ok) {
                lf.cam_id = h.camId; lf.slice_index = h.sliceIndex;
                lf.total_slice = h.totalSlice; lf.frame_seq = h.frameSeq;
            }
            std::lock_guard<std::mutex> lk(lost_mtx_);
            if (lost_.size() < 4096) lost_.push_back(lf);   // 上限防爆（極端故障時不無限累積）
        };

        // magic / version 快速檢查
        if (h.magic != FRAME_MAGIC || h.version != FRAME_VERSION) {
            fprintf(stderr, "[rdma_source] ERR seq=%llu slot=%u magic/version 不符"
                    "（magic=0x%08x）\n", (unsigned long long)seq, slot_id, h.magic);
            FR_RECORD_INCIDENT("frame_validation",
                "rdma magic/version seq=" + std::to_string(seq) +
                " slot=" + std::to_string(slot_id));
            ++recv_err_;
            record_lost(/*header_ok=*/false);   // header 本身不可信 → 無法歸屬 cam/slice
            repost_slot();
            continue;
        }

        // payload 大小防呆（含尺寸一致性：畸形 header 不得帶著錯誤 w×h 進 cv::Mat）
        // SEND 另有 wc.byte_len＝對端實際送出的位元組數 → 可直接與 header 宣告值對帳（WRITE 時沒有）
        size_t total = sizeof(FrameHeader) + h.payloadBytes;
        const bool dim_ok = h.width >= 1 && h.width <= 16384 &&
                            h.height >= 1 && h.height <= 16384 &&
                            (uint64_t)h.payloadBytes == (uint64_t)h.width * h.height;
        const bool len_ok = (size_t)wc.byte_len == total;
        if (total > slot_size_ || !dim_ok || !len_ok) {
            fprintf(stderr, "[rdma_source] ERR seq=%llu slot=%u total=%zu byte_len=%u slot_size=%u"
                    " w=%u h=%u payload=%u（尺寸/大小不合法）\n",
                    (unsigned long long)seq, slot_id, total, wc.byte_len, slot_size_,
                    h.width, h.height, h.payloadBytes);
            FR_RECORD_INCIDENT("frame_validation",
                "rdma payload/尺寸不合法 seq=" + std::to_string(seq) +
                " slot=" + std::to_string(slot_id) +
                " byte_len=" + std::to_string(wc.byte_len) +
                " w=" + std::to_string(h.width) + " h=" + std::to_string(h.height) +
                " payload=" + std::to_string(h.payloadBytes));
            ++recv_err_;
            record_lost(/*header_ok=*/false);   // 尺寸不合法 → header 不可信
            repost_slot();
            continue;
        }

        // ── ★ 釘點 1 [1]：memcpy slot → payload ──────────────────────────────────
        // 資料路徑改 SEND 後，slot 的安全性已由「WQE 尚未重掛」保證（Grab 無處可放 → RNR 等待），
        // 不再依賴這裡的複製速度。仍先複製出來的理由：後續 CRC/push 只碰自己的副本，
        // 讓 slot 能在 push_blocking 前就邏輯上「用完」，語意單純。
        auto _tm0 = std::chrono::steady_clock::now();
        // ⚠️ 用 range constructor（配置 + 複製一趟完成），**不可**寫成
        //   std::vector<uint8_t> payload(n); memcpy(...);
        // 後者是「配置 → 全 n bytes 歸零初始化 → 再 memcpy」＝三趟 40.8MB。
        // 實測：純 memcpy 本身只要 1.69ms（24GB/s，Portable|Mapped 與一般 malloc 幾無差別），
        // 但舊寫法整段量到 10.6–12.3ms —— 多出來的全是 vector 歸零 + 新頁 page fault。
        // 這是 37 台 @12kHz 的關鍵：收端 recv_thread 是單執行緒，每幀預算只有 11.3ms。
        // 先跟 FrameQueue 要一塊回收的 buffer（capacity 夠就不會重新配置、也不會歸零）；
        // 拿不到才由 assign 自行配置。這一步把 page fault 從「每幀」降成「暖機期幾次」。
        const uint8_t* src = slot + sizeof(FrameHeader);
        std::vector<uint8_t> payload = queue_->take_buffer();
        payload.assign(src, src + h.payloadBytes);
        sum_cpy_ms += std::chrono::duration<double, std::milli>(std::chrono::steady_clock::now() - _tm0).count();

        // CRC 驗證（對**已複製出來的 payload**做，不再碰 slot）
        // CFAOI_RDMA_NOCRC=1：跳過收端 app-CRC 複驗（RDMA RC 已保證有序無損送達；省 ~16ms/幀）。
        //   預設關閉(=做 CRC，較保守)；可信 fabric 求吞吐時開啟。資料若真損壞，下游缺陷結果會偏離 golden→仍可抓。
        static const bool s_nocrc = std::getenv("CFAOI_RDMA_NOCRC") != nullptr;
        if (!s_nocrc) {
            auto _tc0 = std::chrono::steady_clock::now();
            uint32_t crc = crc32_ieee(payload.data(), h.payloadBytes);
            sum_crc_ms += std::chrono::duration<double, std::milli>(std::chrono::steady_clock::now() - _tc0).count();
            if (crc != h.crc32) {
                fprintf(stderr, "[rdma_source] ERR seq=%llu slot=%u CRC 不符"
                        "（got=0x%08x want=0x%08x）\n",
                        (unsigned long long)seq, slot_id, crc, h.crc32);
                FR_RECORD_INCIDENT("frame_validation",
                    "rdma crc seq=" + std::to_string(seq) +
                    " slot=" + std::to_string(slot_id));
                ++recv_err_;
                // header 已過 magic/尺寸/byte_len 驗證（256B vs 40.8MB payload，
                // 位元翻轉剛好落在 header 又通過全部檢查的機率極低）→ 視為可歸屬
                record_lost(/*header_ok=*/true);
                repost_slot();
                continue;
            }
        }

        // （memcpy 已上移到碰 slot 的第一步；此後不再讀 slot）
        // panel_id：RDMA 模式以 "rdma_seq_NNN" 合成（FrameHeader 只帶 hash，不帶字串）
        std::string panel = "rdma_seq_" + std::to_string(seq);

        // ── ★ 釘點 1 [2]：push_blocking（阻塞等 FrameQueue 有位置）─────────────
        // 佇列滿時此處阻塞 → recv_thread 不繼續 post_recv → Grab credit 耗盡 → RNR
        // 返回後 payload 已 move 進 FrameQueue（payload 現為空 vector）
        auto _tp0 = std::chrono::steady_clock::now();
        queue_->push_blocking(h, panel, std::move(payload));
        sum_push_ms += std::chrono::duration<double, std::milli>(std::chrono::steady_clock::now() - _tp0).count();

        // ── ★ 釘點 1 [3]：重掛指向本 slot 的 WQE（= 釋放此 slot 給 Grab）──────────
        // 位置刻意仍放在 push_blocking 之後 → 佇列滿時不補 WQE → Grab SEND 收 RNR → 背壓（行為不變）。
        // 與舊版的差別：現在「不補 WQE」是**真的**擋得住資料落地（SEND 沒有落點就不放資料），
        // 舊版 WRITE 是送端自己決定位址，不補 WQE 只擋 imm、payload 照樣寫進來 → 覆寫損毀。
        repost_slot();

        ++recv_ok_;

        if (recv_ok_.load() % 20 == 0 || recv_ok_.load() <= 5) {
            printf("[rdma_source] 已收 %llu 幀 ok / %llu err（slot=%u seq=%llu CRC=OK）\n",
                   (unsigned long long)recv_ok_.load(),
                   (unsigned long long)recv_err_.load(),
                   slot_id, (unsigned long long)seq);
        }
    }
}

// ---------------------------------------------------------------------------
std::vector<RdmaImageSource::LostFrame> RdmaImageSource::take_lost() {
    std::lock_guard<std::mutex> lk(lost_mtx_);
    std::vector<LostFrame> out;
    out.swap(lost_);
    return out;
}

bool RdmaImageSource::next_frame(FrameHeader& hdr, std::vector<uint8_t>& payload) {
    FrameQueue::Item item;
    // 把呼叫端「上一幀用完」的 buffer 帶進 pop()，由它收進 free_ 池供收端重用。
    // 少了這行，pop() 拿到的永遠是剛建立的空 Item（capacity=0）→ 池子收不到任何東西，
    // 收端每幀仍要新配置 40.8MB（實測 ~10ms 的 page fault，佔了 memcpy 計時的絕大部分）。
    item.payload = std::move(payload);
    if (!queue_->pop(item)) return false;   // 關閉時呼叫端 payload 為空屬正常（停機路徑）
    hdr      = item.hdr;
    payload  = std::move(item.payload);
    panel_id_ = item.panel_id;
    return true;
}

int RdmaImageSource::next_frame_or_wake(FrameHeader& hdr, std::vector<uint8_t>& payload) {
    FrameQueue::Item item;
    item.payload = std::move(payload);
    const int r = queue_->pop_or_wake(item);
    if (r != 1) { payload = std::move(item.payload); return r; }   // 喚醒 / 結束：buffer 還給呼叫端
    hdr      = item.hdr;
    payload  = std::move(item.payload);
    panel_id_ = item.panel_id;
    return 1;
}

// ---------------------------------------------------------------------------
void RdmaImageSource::stop() {
    if (!running_.exchange(false)) return;  // 避免重複 stop

    // ① 關閉 FrameQueue → push_blocking / pop 均感知 closed_ 並返回
    if (queue_) queue_->close();

    // ② 等 recv_thread 退出（running_=false + queue close → poll 迴圈自然結束）
    if (recv_thread_.joinable()) recv_thread_.join();

    // ③ 釋放 RDMA MR（必須在 conn_.close() 之前）
    if (ctrl_mr_) { ibv_dereg_mr(ctrl_mr_); ctrl_mr_ = nullptr; }
    if (rx_mr_)   { ibv_dereg_mr(rx_mr_);   rx_mr_   = nullptr; }
    if (ring_mr_) { ibv_dereg_mr(ring_mr_); ring_mr_ = nullptr; }

    // ④ 關閉 QP/CQ/PD/CM（recv_thread 已退出，安全）
    conn_.close();

    // ⑤ 釋放 pinned memory
    if (ring_buf_) { cudaFreeHost(ring_buf_); ring_buf_ = nullptr; }
    delete[] rx_small_; rx_small_ = nullptr;

    printf("[rdma_source] 已停止\n");
}
