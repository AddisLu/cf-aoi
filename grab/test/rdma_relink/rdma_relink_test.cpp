// RDMA 斷線偵測 / 重連測試：同一台機器用自己的 RoCE IP 自連，子行程假裝 ip（不碰真的 ip）。
//   g++ -std=c++17 -O2 -I. -I src test/rdma_relink/rdma_relink_test.cpp src/rdma_sender.cpp -lrdmacm -libverbs -lz -lpthread -o /tmp/rdma_relink
//   /tmp/rdma_relink <本機 RoCE IP> [port]
#include "rdma_sender.h"
#include <chrono>
#include <csignal>
#include <fstream>
#include <sys/wait.h>
#include <thread>
#include <unistd.h>
static const uint32_t SLOTS = 4, PAY = 1 << 20;
static pid_t serve(const char* ip, const char* port) {
    const pid_t p = fork();
    if (p) return p;
    try {
        RcConn c; c.serve(ip, port);
        const uint32_t slot = sizeof(FrameHeader) + PAY;
        std::vector<uint8_t> ring((size_t)SLOTS * slot), ctl(sizeof(MrInfoEx));
        ibv_mr* mr = c.reg(ring.data(), ring.size(), IBV_ACCESS_LOCAL_WRITE);
        ibv_mr* cm = c.reg(ctl.data(), ctl.size(), IBV_ACCESS_LOCAL_WRITE);
        for (uint32_t i = 0; i < SLOTS; ++i) c.post_recv(mr, ring.data() + i * slot, slot, i);
        c.accept_conn();
        std::this_thread::sleep_for(std::chrono::milliseconds(100));
        MrInfoEx m{}; m.n_slots = SLOTS; m.slot_size = slot;
        memcpy(ctl.data(), &m, sizeof m);
        c.post_send(cm, ctl.data(), sizeof m);
        for (;;) { ibv_wc w = c.poll_one(); if (w.opcode == IBV_WC_RECV) c.post_recv(mr, ring.data() + w.wr_id * slot, slot, w.wr_id); }
    } catch (...) {}
    _exit(0);
}
static long rss_locked() {   // VmPin(kB)：註冊給網卡的記憶體
    std::ifstream f("/proc/self/status"); std::string k; while (f >> k) if (k == "VmPin:") { long v; f >> v; return v; } return -1;
}
int main(int argc, char** argv) {
    if (argc < 2) return 2;
    const char *ip = argv[1], *port = argc > 2 ? argv[2] : "28515";
    int fails = 0;
    auto check = [&](const char* n, bool ok) { printf("  %s %s\n", ok ? "PASS" : "FAIL", n); fflush(stdout); if (!ok) ++fails; };
    auto nap = [](int ms) { std::this_thread::sleep_for(std::chrono::milliseconds(ms)); };
    std::vector<uint8_t> pay(PAY, 7);
    RdmaSender s; uint64_t seq = 0; long pin1 = 0;
    check("沒有 ip 時連線失敗、不當掉", !s.connect(ip, port, PAY));
    for (int round = 1; round <= 4; ++round) {
        const pid_t p = serve(ip, port); nap(400);
        check("連線", s.connect(ip, port, PAY));
        for (int i = 0; i < 10; ++i) s.send_frame(0, ++seq, 1, pay.data(), PAY, 1024, 1024, 0, 1, 0);
        nap(100);
        check("送圖後仍判定連著", s.peer_alive() && s.sent_frames() == (uint64_t)round * 10);
        if (round == 1) pin1 = rss_locked();
        kill(p, SIGKILL); waitpid(p, nullptr, 0); nap(500);
        check("閒置中 ip 消失 → 偵測到", s.is_connected() && !s.peer_alive() && !s.is_connected());
        s.disconnect();
    }
    printf("  註冊記憶體：第 1 輪 %ld kB，4 輪斷線後 %ld kB\n", pin1, rss_locked());
    check("重連不漏註冊記憶體", rss_locked() <= pin1);
    printf(fails ? "FAIL %d\n" : "ALL PASS\n", fails);
    return fails ? 1 : 0;
}
