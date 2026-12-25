#pragma once
// RdmaSender — Grab 端 RDMA 發送（N-buffer 非同步 pipeline）
// 封裝 RcConn::connect → MrInfoEx 握手 → 多筆 in-flight post_send。
// （2026-07-30：資料路徑由 post_write_imm 改為 post_send，避免 slot 覆寫損毀；見 rdma_common.h）
// 2026-06-23：由「single-slot 同步逐幀 poll」升級為「N 緩衝、≤N 筆 in-flight、lazy FIFO poll」，
// 解除送端逐幀等待的吞吐瓶頸（wire 格式不變，與 IP/grab 完全相容）。

#include "rdma_common.h"
#include "../../shared/FrameHeader.h"

#include <cstdint>
#include <string>
#include <vector>

class RdmaSender {
public:
    // connect：向 IP server 建立 RDMA 連線，並完成 MrInfoEx N-slot 握手（驗 n_slots/slot_size）。
    // max_payload_bytes：一幀最大影像位元組數（由 pylon PayloadSize 取得）。
    // 成功回傳 true；失敗印 stderr 並回傳 false。
    bool connect(const char* spark_ip, const char* port, size_t max_payload_bytes);

    // app-CRC 計算。**必須在 send_mtx 之外呼叫**，算完再把結果傳給 send_frame——
    // CRC 是整個送端最貴的一步（生產幀 40.8MB 實測 ~16ms），留在鎖內會讓 37 台全部序列化。
    // CFAOI_RDMA_NOCRC=1 → 回 0（跳過）。
    static uint32_t crc_of(const uint8_t* payload, uint32_t payload_bytes);

    // send_frame：組 FrameHeader + 複製影像 → post_send → poll_one。
    // 呼叫前必須先 connect()。panel_id_hash 由呼叫端用 frame_panel_hash() 計算。
    // slice_index/total_slice：每片 N 張切片標記（預設 0/1 = legacy 單幀語意，舊呼叫端不變）。
    // payload_crc32：呼叫端用 crc_of() 先算好（見上）。
    // ⚠ 非 thread-safe：多相機 thread 共用一條 QP 時，呼叫端負責序列化（見 main.cpp send_mtx）。
    void send_frame(uint16_t cam_id, uint64_t frame_seq, uint32_t panel_id_hash,
                    const uint8_t* payload, uint32_t payload_bytes,
                    uint32_t width, uint32_t height,
                    uint16_t slice_index, uint16_t total_slice,
                    uint32_t payload_crc32);

    void disconnect();

    // 閒置時確認對端還在：讀 rdma_cm 事件（不阻塞）+ QP 狀態。對端行程結束 / 重啟 → 回 false 並把 connected_ 設 false。
    // is_connected() 只有「送圖失敗」才會變 false，閒置中 ip 重啟看不出來（2026-12-25）。
    // 呼叫端須持 send_mtx，且不可有相機正在送圖。
    bool peer_alive();
    void wait_one();     // 等一筆送出完成；對端消失 → 擲例外

    bool        is_connected() const { return connected_; }
    uint64_t    sent_frames()  const { return sent_frames_; }
    uint64_t    sent_bytes()   const { return sent_bytes_; }

private:
    void      release();               // 釋放 QP / MR / PD / id（可重複呼叫；斷線後也要清，否則每次重連漏一份）
    RcConn    conn_;
    MrInfoEx  remote_{};   // Step 3：N-slot 握手（addr/rkey/n_slots/slot_size）
    ibv_mr*   mr_      = nullptr;
    ibv_mr*   ctrl_mr_ = nullptr;
    std::vector<uint8_t> txbuf_;     // N_buf × frame_cap（多緩衝環，多筆 in-flight）
    std::vector<uint8_t> ctrl_buf_;
    size_t   frame_cap_   = 0;       // 每幀緩衝大小 = sizeof(FrameHeader)+max_payload
    uint32_t n_buf_       = 1;       // 送端緩衝數（= remote n_slots）
    uint32_t posted_      = 0;       // 已 post 未 poll 的 SEND 數（pipeline 深度，≤ n_buf_；舊註解寫 WRITE 為 ★2 改法前殘留）
    // ⚠️ 已知限制（docs/code_review_20260802.md B13）：connected_/sent_* 由 frame_cb（send_mtx 內）寫、
    // status/do_arm（state_mtx 內）讀——兩把不同的鎖，監控用途 x86 實務可用，正式屬 data race。
    bool     connected_   = false;
    uint64_t sent_frames_ = 0;
    uint64_t sent_bytes_  = 0;
};
