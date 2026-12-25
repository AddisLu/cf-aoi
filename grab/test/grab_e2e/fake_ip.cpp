// 假 ip：只收不算。fake_ip <IP> <port> <payload bytes>；一條連線斷了就結束（同真的 ip）
#include "rdma_sender.h"
#include <chrono>
#include <thread>
#include <string>
#include <vector>
static const uint32_t SLOTS = 4;
int main(int argc, char** argv) {
    const char *ip = argv[1], *port = argv[2]; const uint32_t PAY = (uint32_t)atoi(argv[3]);
    try {
        RcConn c; c.serve(ip, port);
        // 第 4 個參數：mute = 收到連線但不回應；nomr = 接受連線但不送緩衝資訊（模擬 ip 卡住）
        const std::string mode = argc > 4 ? argv[4] : "";
        if (mode == "mute") for (;;) std::this_thread::sleep_for(std::chrono::seconds(1));
        const uint32_t slot = sizeof(FrameHeader) + PAY;
        std::vector<uint8_t> ring((size_t)SLOTS * slot), ctl(sizeof(MrInfoEx));
        ibv_mr* mr = c.reg(ring.data(), ring.size(), IBV_ACCESS_LOCAL_WRITE);
        ibv_mr* cm = c.reg(ctl.data(), ctl.size(), IBV_ACCESS_LOCAL_WRITE);
        for (uint32_t i = 0; i < SLOTS; ++i) c.post_recv(mr, ring.data() + i * slot, slot, i);
        c.accept_conn();
        if (mode == "nomr") for (;;) std::this_thread::sleep_for(std::chrono::seconds(1));
        std::this_thread::sleep_for(std::chrono::milliseconds(100));
        MrInfoEx m{}; m.n_slots = SLOTS; m.slot_size = slot;
        memcpy(ctl.data(), &m, sizeof m);
        c.post_send(cm, ctl.data(), sizeof m);
        for (;;) { ibv_wc w = c.poll_one(); if (w.opcode == IBV_WC_RECV) c.post_recv(mr, ring.data() + w.wr_id * slot, slot, w.wr_id); }
    } catch (...) {}
    return 0;
}
