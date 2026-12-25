// ═══ 📖 手冊對照（docs/html/cf-aoi-training.html，開啟後 ⌘K 搜章節）═══
// [手冊 r2] Grab 架構與狀態機 / R2.4 8100 命令表
// [手冊 p2] 「線不動了」破案卡（grabbed 漲、sent_frames 凍=送端斷）
// ═══════════════════════════════════════════════════════════════
// =============================================================================
// cfaoi_grab — Grab 主程式（截取中心 damac，x86 Linux）
// -----------------------------------------------------------------------------
// 狀態機：
//   IDLE → (LOAD_RECIPE) → IDLE（更新 panel_id）
//        → (GRAB_START)  → GRABBING（開相機陣列 + 連 RDMA + 送幀）
//        → (GRAB_STOP)   → IDLE（停相機 + 斷 RDMA）
//
// 軟體觸發架構（docs plan「37 CCD 觸發設計」）：GRAB_START = 觸發。
//   逐台平行 arm（啟動 skew 由 IP 端玻璃前緣對位吸收），每台收滿
//   frames_per_panel 張 × 5000 條自動停；sliceIndex/totalSlice 進 FrameHeader。
//
// 用法：
//   cfaoi_grab --rdma-dest 192.168.3.1:18515 [options]
//
// 選項：
//   --rdma-dest   IP:PORT    Spark IP 端的 RDMA server（必填；--rdma-dest-map 有 "default" 時可省略）
//   --rdma-dest-map PATH     選填：每台相機各自的 RDMA 目的地 JSON（格式見 rdma_dest_map.h）。
//                            每個不同目的地一條連線（一個 RdmaSender + 自己的 send 鎖與 seq）；
//                            ARM 時「本次開啟的相機用到的目的地」全部連上才算成功。不給 = 全部走 --rdma-dest。
//   --print-rdma-routes      印出 cam_id→目的地路由表後直接結束（不開相機、不連 RDMA；查設定用）
//   --cam-count   N|ALL      啟用相機台數（預設 1；ALL = 列舉到的全部）
//   --frames-per-panel N     每片每台張數（預設 0 = 連續；GRAB_START params 可覆蓋）
//   --cam-id      N          單台模式 cam_id（預設 0；多台依列舉順序 0..N-1）
//   --serial      STRING     pylon 序號；auto = 第一台（僅單台模式，預設 auto）
//   --pkt-size    N          GevSCPSPacketSize（預設 9000 = 相機出廠值；主機 NIC MTU 需 9000、
//                            交換機 jumbo 9416。2026-09-21 前預設 8192，等於每次 open 把相機
//                            從 9000 降級，白白多 10% 封包數）
//   --line-rate   max|keep|N 相機行速率（Hz）。**預設 12000 = 產線 96mm/s ÷ 8µm/line**（2026-09-21
//                            Addis 確認）——free-run 下這個值決定影像比例尺，不是快慢，故取產線值
//                            而非相機上限 12195。max = 節點上限（bench 用）；keep = 不動相機現值。
//                            ⚠️ 不設會繼承相機 flash：2026-09-21 實測四台不一致（兩台被 UserSet1
//                            鎖在 11,001 Hz、兩台出廠 12,195 Hz），吞吐差 11% 而無人察覺。
//                            ⚠️ 曝光會壓它：行週期 = max(82.0µs, 曝光+5.4µs)，曝光 >76.6µs 起 1:1 變慢。
//                            ⚠️ **生產必須顯式指定，不可用 max**：free-run 下
//                            Y 解析度(µm/line) = 產線速度(µm/s) ÷ 行速率(Hz)，
//                            行速率決定影像比例尺而非快慢（96mm/s + 8µm/line → 12000）。
//                            見 grab/CLAUDE.md 不變式 11。
//   --width       N          相機 ROI 寬（預設 8192；0 = 不動相機現值）
//   --height      N          送出的每幀行數（預設 5000）。超過相機單幀上限（raL8192@8192 寬 = 3573）時
//                            自動設相機 Height=N/k 並每 k 張拼成一張；0 = 不動相機現值、不拼接
//   --ctrl-port   N          等 Control 連入的 port（預設 8100）
//   --cam-config  PATH       相機參數 JSON（預設 <exe上一層>/cam_config.json = grab/，
//                            不隨 CWD 漂移；每台一筆 cam_id 條目）
//   --cam-map     PATH       MAC↔cam_id 備援映射（預設 <exe上一層>/cam_map.json；Gap #21）
//                            CCD 身分以相機 DeviceUserID（CCDnn）為準，此檔為過渡/備援；
//                            任一來源存在 → 嚴格模式（無身分/重複拒開）；皆無 → 列舉順序暫派 + WARN
//   --camera      pylon|ebus 相機後端（預設 pylon）。pylon = Basler raL8192-12gm（原生 GigE）；
//                            ebus = Basler L803K（Camera Link）經 Pleora iPORT CL-GigE（eBUS SDK）。
//                            ebus 時 --width 預設 8160（L803K 雙 tap 寬），曝光/增益/行速率走 CL 序列埠。
//   --cpus        pcore|all|LIST  行程 CPU 親和性（預設 pcore）。pcore = Intel 混合架構只用大核
//                            （讀 /sys/devices/cpu_core/cpus；非混合架構自動等同 all）；LIST 如 0-7,12。
//                            啟動第一步就設 → pylon 取像 thread / RDMA / 8100 全部繼承。
//                            小核行頻 4.4GHz vs 大核 5.7GHz，CRC/拼接 memcpy 在小核慢 1.1–2.5 倍。
//                            ⚠️ 只管本行程；網卡中斷（kernel 收包）照舊分散在所有核，不受影響。
//   --diag-dir    PATH       每片取像報告落地目錄（預設 ~/cfaoi_logs）：每片結束 append 一行 JSON 到
//                            PATH/_diag/grab_panels_<yyyyMMdd>.jsonl（grab/CLAUDE.md 不變式 17）。
//                            寫失敗只印 stderr，不影響取像。
// =============================================================================

#include "cam_manager.h"
#include "control_server.h"
#include "rdma_sender.h"
#include "rdma_dest_map.h"
#include "grab_flow.h"
#include "edge_probe.h"
#include "cam_config_io.h"
#include "../../shared/FrameHeader.h"
#include "../../shared/cfaoi_version.h"

#include <sched.h>

#include <algorithm>
#include <atomic>
#include <chrono>
#include <csignal>
#include <cstdio>
#include <cstdlib>
#include <cerrno>
#include <cstring>
#include <fstream>
#include <map>
#include <memory>
#include <mutex>
#include <string>
#include <thread>
#include <vector>

#include <limits.h>
#include <sys/stat.h>
#include <unistd.h>

#include <nlohmann/json.hpp>
using json = nlohmann::json;

// ---- cam_config.json helpers（每台一筆 {cam_id, exposure_us, gain_raw}）----
// 安全讀寫在 cam_config_io.h（2026-12-08 盤點 F6，取代 B12 的「壞檔靜默回出廠值 + 直接覆寫」）。
using cam_config_io::CamCfg;

static cam_config_io::Loaded load_cam_doc(const std::string& path) {
    auto L = cam_config_io::load_doc(path);
    if (L.status == cam_config_io::LoadStatus::FromBackup)
        printf("[main] 警告：cam_config %s %s\n", path.c_str(), L.why.c_str());
    else if (L.status == cam_config_io::LoadStatus::Corrupt)
        printf("[main] 錯誤：cam_config %s 損毀且無可用備份（%s）\n", path.c_str(), L.why.c_str());
    return L;
}

// 單台查詢（GET_CAM_PARAMS 相機未開 / 啟動訊息用）；沒有該台或檔案壞 → 出廠值（只顯示，不套用）
static CamCfg load_cam_config(const std::string& path, int cam_id) {
    CamCfg cfg;
    cam_config_io::find_cam(load_cam_doc(path).doc, cam_id, cfg);
    return cfg;
}

// 單台寫回（SET_CAM_PARAMS / TUNE_MEAN：人員明確設定的值）。檔案損毀且無備份 → 壞檔留 .corrupt-時間，以新檔存這一台。
static bool save_cam_config(const std::string& path, int cam_id, float exp_us, int gain_raw) {
    auto L = load_cam_doc(path);
    if (L.status == cam_config_io::LoadStatus::Corrupt) {
        ::rename(path.c_str(), (path + ".corrupt-" + cam_config_io::stamp()).c_str());
        printf("[main] 警告：cam_config 損毀檔已改名保留，以新檔存 cam%d（其他台設定需重設）\n", cam_id);
        L.doc = json::object();
    }
    if (!cam_config_io::set_cam(L.doc, cam_id, exp_us, gain_raw)) return true;   // 沒變 → 不寫
    std::string why;
    if (!cam_config_io::save_doc(path, L.doc, why)) {
        printf("[main] 錯誤：cam_config 寫入失敗（%s）\n", why.c_str());
        return false;
    }
    return true;
}

// ---- 全域停止旗標（SIGINT/SIGTERM 用）----
static std::atomic<bool> g_shutdown{false};
static void sig_handler(int) { g_shutdown = true; }

// ---- 設定檔路徑錨定（cam_config.json / cam_map.json 勿依賴 CWD）----
// 預設路徑錨定在「執行檔所在目錄的上一層」（二進位固定產出於 grab/build/ → 上一層 = grab/，
// 與 .gitignore 及文件所指位置一致）。從任何 CWD 啟動都讀寫同一份，SET_CAM_PARAMS 回寫、
// GRAB_ARM 重套、SET_CAM_MAP 綁定才不會依啟動位置漂移（2026-07-30 實測 grab/ 與
// grab/build/ 兩份 cam_config 已不同步；cam_map 換 CWD 啟動更會被當成「不存在」而
// 靜默丟失 MAC 綁定）。明確傳 --cam-config/--cam-map 時維持一般 CLI 語意（相對 CWD）。

static std::string exe_dir() {
    char buf[PATH_MAX];
    ssize_t n = ::readlink("/proc/self/exe", buf, sizeof(buf) - 1);
    if (n <= 0) return ".";                     // 取不到（極罕見）→ 退回 CWD
    buf[n] = '\0';
    std::string p(buf);
    auto slash = p.rfind('/');
    return (slash == std::string::npos) ? "." : p.substr(0, slash);
}

// 轉絕對路徑；檔案尚不存在（首次啟動）時正規化其目錄再接檔名
static std::string abs_path(const std::string& p) {
    char buf[PATH_MAX];
    if (::realpath(p.c_str(), buf)) return buf;
    auto slash = p.rfind('/');
    std::string dir  = (slash == std::string::npos) ? "." : p.substr(0, slash);
    std::string base = (slash == std::string::npos) ? p   : p.substr(slash + 1);
    if (::realpath(dir.c_str(), buf)) return std::string(buf) + "/" + base;
    return p;
}

static bool same_file(const std::string& a, const std::string& b) {
    struct stat sa{}, sb{};
    if (::stat(a.c_str(), &sa) != 0 || ::stat(b.c_str(), &sb) != 0) return false;
    return sa.st_dev == sb.st_dev && sa.st_ino == sb.st_ino;
}

// ---- 從 "IP:PORT" 字串切開 ----
static bool parse_host_port(const std::string& s, std::string& host, std::string& port) {
    auto colon = s.rfind(':');
    if (colon == std::string::npos || colon == 0 || colon + 1 >= s.size()) return false;
    host = s.substr(0, colon);
    port = s.substr(colon + 1);
    return true;
}

// ---- CPU 親和性（--cpus）----
// 解析 "0-15" / "0-7,12,14-15" 形式；格式錯回 false。
static bool parse_cpu_list(const std::string& s, cpu_set_t& set) {
    CPU_ZERO(&set);
    size_t i = 0; int n = 0;
    while (i < s.size()) {
        size_t j = s.find(',', i); if (j == std::string::npos) j = s.size();
        const std::string tok = s.substr(i, j - i);
        char* end = nullptr;
        long a = strtol(tok.c_str(), &end, 10), b = a;
        if (end == tok.c_str()) return false;
        if (*end == '-') { const char* p = end + 1; b = strtol(p, &end, 10); if (end == p) return false; }
        if (*end != '\0' || a < 0 || b < a || b >= CPU_SETSIZE) return false;
        for (long c = a; c <= b; ++c) { CPU_SET((int)c, &set); ++n; }
        i = j + 1;
    }
    return n > 0;
}

// spec = "all" → 不動；"pcore" → 混合架構只用大核（非混合架構 = all）；其他 = CPU 清單。
// 回傳 false 只在使用者給了明確清單但格式錯/設不進去（fail-fast，別默默跑在錯的核上）。
static bool apply_cpu_affinity(const std::string& spec) {
    if (spec == "all") { printf("[main] CPU 親和性：不限制（--cpus all）\n"); return true; }
    std::string list = spec;
    if (spec == "pcore") {
        std::ifstream f("/sys/devices/cpu_core/cpus");   // Intel 混合架構才有（大核清單）
        if (!(f >> list)) {
            printf("[main] CPU 親和性：非 Intel 混合架構，不限制\n");
            return true;
        }
    }
    cpu_set_t set;
    if (!parse_cpu_list(list, set)) {
        fprintf(stderr, "[main] --cpus 格式錯誤：%s（例：pcore / all / 0-15）\n", spec.c_str());
        return false;
    }
    if (sched_setaffinity(0, sizeof(set), &set) != 0) {
        fprintf(stderr, "[main] sched_setaffinity(%s) 失敗：%s\n", list.c_str(), strerror(errno));
        return false;
    }
    printf("[main] CPU 親和性：%s（%s，%d 個邏輯核；所有取像/RDMA thread 繼承）\n",
           list.c_str(), spec == "pcore" ? "大核" : "指定", CPU_COUNT(&set));
    return true;
}

int main(int argc, char** argv) {
    printf("==== CF-AOI Grab %s ====\n", CFAOI_GRAB_VERSION);
    fflush(stdout);
    // ---- 解析 CLI ----
    std::string rdma_dest;
    std::string rdma_map_path;                 // 空 = 不分流（全部走 --rdma-dest，舊行為）
    bool        print_routes = false;
    int         cam_count   = 1;       // 1 = 單台（legacy）；0 = ALL；N = 前 N 台
    int         cli_frames  = 0;       // 每片每台張數預設（0 = 連續；GRAB_START 可覆蓋）
    uint16_t    cam_id      = 0;       // 單台模式使用；多台依列舉順序派 0..N-1
    std::string serial      = "auto";
    int64_t     pkt_size    = 9000;    // 相機出廠值；8192 等於每次 open 把它降級
    // 12000 Hz = 產線 96mm/s ÷ 8µm/line（free-run 無 encoder → 行速率 = 影像比例尺）。
    // 相機上限 12195，故餘裕僅 1.6%；<0 = 節點上限（bench）；0 = 不動相機現值。
    double      line_rate   = 12000;
    Roi         roi{8192, 5000};           // 設不進相機 → 開相機失敗（fail-fast）；5000 行 = 相機 2×2500 拼接
    int         ctrl_port   = 8100;
    std::string cam_cfg_path;                  // 空 = 預設 exe 上一層/cam_config.json
    std::string cam_map_path;                  // 空 = 預設 exe 上一層/cam_map.json
    std::string cpus        = "pcore";        // 預設只用大核（混合架構）；all = 不限制
    std::string camera      = "pylon";        // 相機後端：pylon（raL8192）| ebus（L803K 經 iPORT）
    bool        width_given = false;          // --width 有沒有指定（沒有 → 依後端給預設）
    std::string diag_dir    = "~/cfaoi_logs"; // 每片報告落地：<diag_dir>/_diag/grab_panels_<yyyyMMdd>.jsonl

    for (int i = 1; i < argc; ++i) {
        std::string a = argv[i];
        auto next = [&]() -> const char* {
            return (i + 1 < argc) ? argv[++i] : "";
        };
        if      (a == "--rdma-dest")   rdma_dest    = next();
        else if (a == "--rdma-dest-map") rdma_map_path = next();
        else if (a == "--print-rdma-routes") print_routes = true;
        else if (a == "--cam-count")   { std::string v = next();
                                         cam_count = (v == "ALL" || v == "all") ? 0 : atoi(v.c_str()); }
        else if (a == "--frames-per-panel") cli_frames = atoi(next());
        else if (a == "--cam-id")      cam_id       = (uint16_t)atoi(next());
        else if (a == "--serial")      serial       = next();
        else if (a == "--pkt-size")    pkt_size     = atoll(next());
        else if (a == "--line-rate") {
            const std::string v = next();
            line_rate = (v == "max") ? -1 : (v == "keep") ? 0 : atof(v.c_str());
        }
        else if (a == "--width")       { roi.width  = atoll(next()); width_given = true; }
        else if (a == "--height")      roi.height   = atoll(next());
        else if (a == "--ctrl-port")   ctrl_port    = atoi(next());
        else if (a == "--cam-config")  cam_cfg_path = next();
        else if (a == "--cam-map")     cam_map_path = next();
        else if (a == "--cpus")        cpus         = next();
        else if (a == "--camera")      camera       = next();
        else if (a == "--diag-dir")    diag_dir     = next();
        else { fprintf(stderr, "未知參數：%s\n", a.c_str()); return 1; }
    }

    // ---- 每台 RDMA 目的地（--rdma-dest-map）；格式錯 = 啟動中止（不可默默全送預設）----
    RdmaDestMap dest_map;
    if (!rdma_map_path.empty()) {
        std::string map_err;
        if (!rdma_dest_map_load(rdma_map_path, dest_map, map_err)) {
            fprintf(stderr, "[main] --rdma-dest-map 載入失敗：%s\n", map_err.c_str()); return 1;
        }
        if (!dest_map.default_dest.empty()) {
            if (!rdma_dest.empty() && rdma_dest != dest_map.default_dest) {
                fprintf(stderr, "[main] --rdma-dest %s 與 --rdma-dest-map 的 default %s 不一致；"
                        "擇一指定或改成相同\n", rdma_dest.c_str(), dest_map.default_dest.c_str());
                return 1;
            }
            rdma_dest = dest_map.default_dest;
        }
    }
    if (rdma_dest.empty()) {
        fprintf(stderr, "必填：--rdma-dest IP:PORT\n"); return 1;
    }
    // 必須在建立任何 thread（pylon / 8100 / RDMA）之前設：thread 建立時繼承呼叫端的親和性
    if (!apply_cpu_affinity(cpus)) return 1;
    if (camera != "pylon" && camera != "ebus") {
        fprintf(stderr, "--camera 只接受 pylon 或 ebus（收到 %s）\n", camera.c_str()); return 1;
    }
    const CamBackend backend = camera == "ebus" ? CamBackend::Ebus : CamBackend::Pylon;
    if (backend == CamBackend::Ebus && !width_given) roi.width = 8160;   // L803K 雙 tap 寬
#ifndef CFAOI_EBUS_ROOT
    if (backend == CamBackend::Ebus) {
        fprintf(stderr, "--camera ebus：本 grab 編譯時沒有找到 eBUS SDK（/opt/pleora/ebus）→ 先裝 eBUS 再重新建置\n");
        return 1;
    }
#endif
    std::string rdma_host, rdma_port;
    if (!parse_host_port(rdma_dest, rdma_host, rdma_port)) {
        fprintf(stderr, "--rdma-dest 格式錯誤，應為 IP:PORT\n"); return 1;
    }
    if (!rdma_map_path.empty() || print_routes) {
        // 路由表：明列的 cam_id → 指定目的地；其餘 → default（= --rdma-dest）
        std::map<std::string, std::vector<int>> by_dest;
        for (auto& kv : dest_map.cams) by_dest[kv.second].push_back(kv.first);
        printf("[main] RDMA 路由：default → %s（未列出的 cam_id）\n", rdma_dest.c_str());
        for (auto& kv : by_dest) {
            std::string ids;
            for (int id : kv.second) ids += (ids.empty() ? "" : ",") + std::to_string(id);
            printf("[main] RDMA 路由：%s ← %zu 台 cam_id [%s]\n", kv.first.c_str(), kv.second.size(), ids.c_str());
        }
        if (print_routes) return 0;
    }

    // ---- 設定檔路徑解析（見 exe_dir 註解；一律印絕對路徑，漂移可直接從 log 看出）----
    {
        const std::string cfg_root = exe_dir() + "/..";
        if (cam_cfg_path.empty()) cam_cfg_path = cfg_root + "/cam_config.json";
        if (cam_map_path.empty()) cam_map_path = cfg_root + "/cam_map.json";
        cam_cfg_path = abs_path(cam_cfg_path);
        cam_map_path = abs_path(cam_map_path);
        printf("[main] cam_config → %s\n", cam_cfg_path.c_str());
        printf("[main] cam_map    → %s\n", cam_map_path.c_str());
        // 遷移守衛：CWD 下有同名檔但不是採用的那份（多半是舊版從該目錄啟動所留的副本）
        struct { const char* name; const std::string& used; } files[] = {
            {"cam_config.json", cam_cfg_path}, {"cam_map.json", cam_map_path}};
        for (auto& f : files) {
            struct stat st{};
            if (::stat(f.name, &st) == 0 && !same_file(f.name, f.used))
                fprintf(stderr, "[main] ⚠ 目前目錄下的 %s 不會被使用（採用 %s）；"
                        "若為舊版殘留，請人工併值後刪除，避免誤判生效中的參數\n",
                        f.name, f.used.c_str());
        }
    }

    ::signal(SIGINT,  sig_handler);
    ::signal(SIGTERM, sig_handler);

    // ---- 元件 ----
    CamManager    mgr;
    mgr.set_backend(backend);
    mgr.set_roi(roi);
    mgr.set_line_rate(line_rate);
    ControlServer ctrl(ctrl_port);

    // ---- RDMA 目的地：每個不同 IP:PORT 一個 RdmaSender（--rdma-dest-map；沒給 = 只有 default 一個）----
    // 每個目的地自己的 send 鎖與 frame seq：
    //  - 鎖：各條 QP 互不相干 → 不同 Spark 的送圖可平行（單一目的地時等同原本的 send_mtx）。
    //  - seq：rdma_sender 以 buf_idx=seq%n_buf 選送端緩衝、流量控制是計數式 → 每條 QP 上的 seq 必須
    //    連續（順序 == wire 順序）；IP 端 rdma-process 也以「seq 跳號」判定掉幀並把進行中的片全標不完整。
    //    若沿用全域 seq 分給兩台 Spark，兩邊都會看到連續跳號 → 送端緩衝錯位 + IP 端每片都被判漏幀。
    //    故 seq 為「每目的地」唯一且單調（單一目的地時與原本全域 seq 完全相同）。
    struct RdmaDest {
        std::string host, port;
        RdmaSender  sender;
        std::mutex  send_mtx;
        uint64_t    seq = 0;                 // send_mtx 保護；跨片不歸零（理由見 GRAB_START 註解）
        std::vector<int> cams_cfg;           // map 明列送這裡的 cam_id（default 另含未列出者）
    };
    std::map<std::string, std::unique_ptr<RdmaDest>> rdma_dests;   // key = "IP:PORT"
    auto get_dest = [&](const std::string& d) -> RdmaDest* {
        auto& p = rdma_dests[d];
        if (!p) { p.reset(new RdmaDest); parse_host_port(d, p->host, p->port); }
        return p.get();
    };
    RdmaDest* const default_dest = get_dest(rdma_dest);
    std::vector<RdmaDest*> route_tbl;        // cam_id → 目的地（nullptr/越界 = default）；啟動後唯讀
    for (auto& kv : dest_map.cams) {
        RdmaDest* d = get_dest(kv.second);
        d->cams_cfg.push_back(kv.first);
        if ((size_t)kv.first >= route_tbl.size()) route_tbl.resize((size_t)kv.first + 1, nullptr);
        route_tbl[(size_t)kv.first] = d;
    }
    auto route = [&](int cid) -> RdmaDest* {
        return (cid >= 0 && (size_t)cid < route_tbl.size() && route_tbl[cid]) ? route_tbl[cid] : default_dest;
    };
    std::vector<RdmaDest*> armed_dests;      // 本次 ARM 連上的目的地（state_mtx 保護）
    // 聚合統計（狀態 JSON 原欄位 = 全部目的地加總）
    auto sum_sent_frames = [&] { uint64_t n = 0; for (auto& kv : rdma_dests) n += kv.second->sender.sent_frames(); return n; };
    auto sum_sent_bytes  = [&] { uint64_t n = 0; for (auto& kv : rdma_dests) n += kv.second->sender.sent_bytes();  return n; };
    // rdma_connected：本次 ARM 用到的目的地全部仍連著（單一目的地時 = 原 sender.is_connected()）
    auto all_connected = [&] {
        if (armed_dests.empty()) return false;
        for (auto* d : armed_dests) if (!d->sender.is_connected()) return false;
        return true;
    };
    // 閒置時的真實連線狀態（對端重啟也看得出來）。呼叫端須持 state_mtx。
    // 取像中不可查（frame_cb 可能握著 send_mtx 等背壓）→ 退回 all_connected()。
    auto links_alive = [&] {
        if (mgr.running_count() > 0) return all_connected();
        bool ok = !armed_dests.empty();
        for (auto* d : armed_dests) {
            std::lock_guard<std::mutex> sl(d->send_mtx);
            if (!d->sender.peer_alive()) ok = false;
        }
        return ok;
    };
    auto dead_dests = [&] {
        std::string s;
        for (auto* d : armed_dests) if (!d->sender.is_connected()) s += (s.empty() ? "" : ",") + d->host + ":" + d->port;
        return s;
    };
    // 每目的地明細（狀態 JSON 的 rdma_dests）；呼叫端須持 state_mtx（讀 mgr.entries/armed_dests）。
    // cams = 目前開啟且路由到此的 cam_id（未 ARM 時為空）；cams_cfg = map 明列；default=true 收未列出者。
    auto dests_json = [&]() -> json {
        json arr = json::array();
        for (auto& kv : rdma_dests) {
            RdmaDest* d = kv.second.get();
            json cams = json::array();
            for (auto& e : mgr.entries()) if (route(e.cam_id) == d) cams.push_back(e.cam_id);
            const bool in_use = std::find(armed_dests.begin(), armed_dests.end(), d) != armed_dests.end();
            arr.push_back({{"dest", kv.first}, {"default", d == default_dest},
                           {"in_use", in_use},
                           {"connected", d->sender.is_connected()},
                           {"sent_frames", d->sender.sent_frames()},
                           {"sent_bytes", d->sender.sent_bytes()},
                           {"cams", cams}, {"cams_cfg", d->cams_cfg}});
        }
        return arr;
    };
    auto disconnect_all = [&] {
        for (auto& kv : rdma_dests) kv.second->sender.disconnect();
        armed_dests.clear();
    };

    // ---- Gap #21：MAC↔cam_id 穩定映射（越早載越好，LIST_CAMERAS/ARM 都要用）----
    // 檔案不存在 = 合法的舊行為（warn 提示）；檔案存在但格式錯 = 直接中止，
    // 不可默默退回不穩定的列舉順序（那會讓生產機在無人察覺下把槽位對錯台）。
    {
        std::string map_err, map_warn;
        if (!mgr.load_map(cam_map_path, map_err, map_warn)) {
            fprintf(stderr, "[main] cam_map 載入失敗：%s\n", map_err.c_str());
            return 1;
        }
        if (!map_warn.empty()) fprintf(stderr, "[main] ⚠ %s\n", map_warn.c_str());
    }

    // ---- 狀態（mutex 保護，跨 ControlServer thread 與 N 個 cam grab thread）----
    // timed_mutex：CHECK_HEALTH 在「GRAB_STOP 背景停止持鎖中」時要能放棄等待（見 set_status_provider）
    std::timed_mutex    state_mtx;
    bool                grabbing    = false;   // GRAB_START 後為 true（收滿自動停不清，GRAB_STOP 才清）
    bool                armed       = false;   // GRAB_ARM 後為 true（相機開+參數套+RDMA 連）
    std::string         panel_id    = "PANEL";

    // ---- 本機狀態畫面（tools/status_board）用：最近一次錯誤 + 最近一道命令。自己的鎖，不碰 state_mtx ----
    // 錯誤代碼表：shared/error_codes.json（G1xx 相機 / G2xx RDMA / G3xx 控制）。
    struct Note {
        std::mutex  m;
        std::string err_code, err_msg, cmd, cmd_status;
        int64_t     err_ts_ms = 0, cmd_ts_ms = 0;
    } note;
    auto now_ms = [] {
        return (int64_t)std::chrono::duration_cast<std::chrono::milliseconds>(
            std::chrono::system_clock::now().time_since_epoch()).count();
    };
    const int64_t started_ms = now_ms();
    auto note_cmd = [&](const char* cmd, bool ok, const std::string& err = "") {
        std::lock_guard<std::mutex> lk(note.m);
        note.cmd = cmd; note.cmd_status = ok ? "OK" : "ERR"; note.cmd_ts_ms = now_ms();
        if (!ok) {
            // ARM 失敗只有兩種來源：RDMA 連不上（G201）或相機開不起來（G101）；其餘歸 G302（命令被拒）
            note.err_code = err.rfind("RDMA connect failed", 0) == 0 ? "G201"
                          : (std::string(cmd) == "GRAB_ARM" || err.find("相機") != std::string::npos ||
                             err.find("cam") != std::string::npos) ? "G101" : "G302";
            note.err_msg = std::string(cmd) + "：" + err;
            note.err_ts_ms = note.cmd_ts_ms;
        }
    };
    // panel_hash 刻意用 atomic 而非 state_mtx 保護：frame_cb 只讀這一個 uint32，若在回呼裡取
    // state_mtx，會與「GRAB_STOP 持 state_mtx → stop_all() → thread.join()」形成鎖環而死結
    // （2026-07-30 實機 gdb 確認：連續模式必死，state_mtx 永久被持有 → 8100 全掛，只能 kill -9）。
    std::atomic<uint32_t> panel_hash{frame_panel_hash(panel_id)};

    // ---- 每片切片狀態（GRAB_START 時設定；grab threads 啟動前就緒）----
    // send 鎖改為每目的地一把（RdmaDest::send_mtx）：共用同一條 QP 的相機 thread 才需要序列化
    std::atomic<uint32_t> total_slice{1};      // frames_per_panel（0/連續 → 1，legacy 語意）
    std::vector<uint32_t> slice_seq;           // 每台自己的 slice 計數（各 thread 只動自己那格）
    // 每片取像報告（8100 CHECK_HEALTH data.panel_report；GRAB_START 歸零）。見 grab_flow.h
    grab_flow::PanelReport panel_report;
    EdgeProbe edge_probe;                      // 觸發調機（GRAB_START edge_probe>0 才算；GET_EDGE 讀）
    // ---- 每片報告落地（問題清單 C1，2026-12-05）----
    // 片結束（done / GRAB_STOP / 下一片 LOAD_RECIPE / 下一發 GRAB_START / 重 ARM / 結束）→ 持 state_mtx 時只把
    // 一行 JSON 排進佇列（記憶體），**實際寫檔由狀態 thread 在 state_mtx 外做**（flush_panel_log）。
    // frame_cb 熱路徑完全不碰；寫失敗只印 stderr。
    std::mutex               panel_log_m;
    std::vector<std::string> panel_log_q;
    auto queue_panel_record = [&](const char* reason) {        // 呼叫端須持 state_mtx
        std::string line;
        if (!panel_report.take_record(mgr, reason, line)) return;   // 沒開始過 / 已記過
        std::lock_guard<std::mutex> lk(panel_log_m);
        panel_log_q.push_back(std::move(line));
    };
    auto flush_panel_log = [&] {                               // 不可持 state_mtx
        std::vector<std::string> q;
        { std::lock_guard<std::mutex> lk(panel_log_m); q.swap(panel_log_q); }
        for (const auto& l : q) {
            std::string err;
            if (!grab_flow::append_panel_line(diag_dir, l, err))
                fprintf(stderr, "[main] ⚠ 每片報告落地失敗（不影響取像）：%s\n", err.c_str());
        }
    };
    printf("[main] 每片報告落地 → %s\n", grab_flow::panel_log_path(diag_dir, grab_flow::wall_ms()).c_str());

    // ---- GRAB_STOP 背景停止（見 set_grab_stop）----
    grab_flow::BgTask    stopper;
    grab_flow::StopTrace stop_trace;
    // 8100 等停止完成的上限（預設 30s；CFAOI_GRAB_STOP_TIMEOUT_MS 可改）。正常 eBUS/pylon 停止 <數秒；
    // 37 台 pylon 逐台關約十秒級，故不設太短。
    const int64_t stop_timeout_ms = [] {
        const char* e = std::getenv("CFAOI_GRAB_STOP_TIMEOUT_MS");
        const long long v = e ? atoll(e) : 0;
        return (int64_t)(v > 0 ? v : 30000);
    }();
    std::mutex  status_cache_m;              // CHECK_HEALTH 上一份回應（背景停止持鎖時回這份）
    std::string status_cache;

    // ---- 每幀回呼（跑在各 CamPylon 的 grab thread 裡，併發）----
    FrameCb frame_cb = [&](uint16_t cid, const uint8_t* data,
                           uint32_t bytes, uint32_t w, uint32_t h) {
        uint32_t total = total_slice.load(std::memory_order_relaxed);
        uint16_t slice = 0;
        if (total > 1) {
            if (cid >= slice_seq.size()) return;      // 防呆：未知 cam
            uint32_t s = slice_seq[cid]++;            // 該台自己的 thread 才會動這格
            if (s >= total) return;                   // 收滿後的殘幀不送（自動停前的競態）
            slice = (uint16_t)s;
        }
        uint32_t phash = panel_hash.load(std::memory_order_relaxed);  // 不取 state_mtx（見宣告處註解）
        // app-CRC **必須在 send_mtx 之外算**：它是送端最貴的一步（40.8MB 實測 ~16ms/幀），
        // 留在鎖內會讓 37 台共用的單一 QP 全部序列化（上限 ~50 幀/s < 需求 88.8 幀/s）。
        // 此處 data 是本相機 thread 自己的 pylon 緩衝，併發計算彼此無關，安全。
        const uint32_t crc = RdmaSender::crc_of(data, bytes);
        RdmaDest* d = route(cid);                     // 啟動後唯讀表，免鎖
        // 觸發調機：找玻璃前緣（只有 edge_probe 開著的前幾張才算；在 send_mtx 外、只讀影像）
        if (edge_probe.wants(cid, slice)) edge_probe.on_frame(cid, data, w, h);
        std::lock_guard<std::mutex> lk(d->send_mtx);
        // ⚠️ seq 必須在 send_mtx 內指派：送端 buffer(rdma_sender buf_idx=seq%n_buf) 與遠端
        // slot(slot_id=seq%n_slots) 都由 seq 導出，但流量控制是「計數式」(poll_one / posted-recv
        // credit) → 只有「seq 順序 == wire 順序」時環才安全。若在鎖外指派，多相機 thread 會讓
        // 兩者成為置換關係 → slot 可能在收端 memcpy 前被重寫（2026-07-30 實機：2 台+背壓 err=9/20
        // CRC 損毀，1 台或無背壓皆 0）。
        // （多目的地：seq 為每目的地計數，理由見 RdmaDest 註解；單一目的地 = 原全域 seq）
        uint64_t seq = ++d->seq;     // d->send_mtx 內：該 QP 上唯一且單調，順序 == wire 順序
        const uint64_t before = d->sender.sent_frames();
        d->sender.send_frame(cid, seq, phash, data, bytes, w, h,
                          slice, (uint16_t)(total > 65535u ? 65535u : total), crc);
        // send_frame 斷線後靜默丟幀（B2）→ 以 sent_frames 有沒有增加判定這張是否真的送出
        panel_report.on_frame(cid, d->sender.sent_frames() > before);
    };

    // ---- Control 回呼 ----
    ctrl.set_load_recipe([&](const std::string& recipe, const std::string& pid) {
        std::lock_guard<std::timed_mutex> lk(state_mtx);
        queue_panel_record("load_recipe");   // 換 panel 前：上一片還沒記（例：連續模式沒停）→ 先記下
        panel_id = pid.empty() ? recipe : pid;
        const uint32_t h = frame_panel_hash(panel_id);
        panel_hash.store(h, std::memory_order_relaxed);
        printf("[main] LOAD_RECIPE recipe=%s panel_id=%s hash=0x%08x\n",
               recipe.c_str(), panel_id.c_str(), h);
        note_cmd("LOAD_RECIPE", true);
    });

    // ---- ARM（預熱，冪等）：開陣列 → 套每台曝光/增益 → 連 RDMA。呼叫端須已持 state_mtx。
    // 軟體觸發架構（docs plan「37 CCD 觸發設計」）：冷啟重活（開 37 台=秒級、RDMA connect）
    // 全部提前到這裡（掛在 LOAD_RECIPE 後的空檔）；GRAB_START 觸發本體只剩 ms 級 start_all。
    // 狀態轉移在 grab_flow::arm：**任何失敗 → 停相機 + 斷 RDMA + armed=false**（2026-12-05 修：
    // 舊碼失敗時 armed 殘留上次的 true → 下一發 GRAB_START 對 0 台 start_all 回 OK）。
    grab_flow::ArmHooks arm_hooks;
    arm_hooks.configure = [&] {
        // 單台模式沿用 --cam-id（legacy：FrameHeader.camId 可自訂）；多台依列舉順序 0..N-1
        // ⚠️ 已知限制（docs/code_review_20260802.md B7）：有 cam_map 時這行仍會把 MAC 綁定查回的
        //   cam_id 蓋成 CLI 值（預設 0）→ 單台隔離測試時 camId／cam_config 歸屬對錯台。
        // 降級 ARM（disabled/cam_count）不做這個覆寫：身分必須來自相機（不變式 15）
        if (cam_count == 1 && !mgr.empty() && !mgr.open_opts().degraded()) mgr.entries().front().cam_id = cam_id;

        // 每台套用 cam_config.json 對應條目的曝光/增益（read-back actual）。
        // 盤點 F6（2026-12-08）：整份讀一次（壞 → .bak）、全部台套完、有變才寫一次（原本每台各覆寫一次）。
        // 檔案損毀且無備份 → 不套用（相機維持目前曝光/增益，不改回出廠值）、不覆寫檔案（原本會洗掉其他台設定）。
        auto cam_doc = load_cam_doc(cam_cfg_path);
        if (cam_doc.status == cam_config_io::LoadStatus::Corrupt) {
            printf("[main] 錯誤：cam_config 讀不到 → 本次 ARM 不套曝光/增益，相機維持目前值；"
                   "請從備份還原 %s 或重設各台曝光\n", cam_cfg_path.c_str());
            return;
        }
        bool cam_doc_changed = false;
        for (auto& e : mgr.entries()) {
            CamCfg cfg;
            cam_config_io::find_cam(cam_doc.doc, e.cam_id, cfg);   // 沒有該台 → 出廠值（新相機，同舊行為）
            float exp_actual; int gain_actual;
            if (e.cam->set_params(cfg.exposure_us, cfg.gain_raw, exp_actual, gain_actual)) {
                cam_doc_changed |= cam_config_io::set_cam(cam_doc.doc, e.cam_id, exp_actual, gain_actual);
                printf("[main] cam%u 套用 cam_config：exp=%.1f→%.1fµs  gain=%d→%d raw\n",
                       e.cam_id, cfg.exposure_us, exp_actual, cfg.gain_raw, gain_actual);
            } else {
                printf("[main] 警告：cam%u cam_config 套用失敗，使用相機目前曝光/增益\n",
                       e.cam_id);
            }
        }
        if (cam_doc_changed) {
            std::string why;
            if (!cam_config_io::save_doc(cam_cfg_path, cam_doc.doc, why))
                printf("[main] 錯誤：cam_config 寫入失敗（%s）\n", why.c_str());
        }
    };
    // 連 RDMA（冪等；frame_cap = 陣列最大 PayloadSize）。
    // 需要的目的地 = 本次開啟的相機路由到的目的地；**全部**連上才算 ARM 成功，
    // 任一連不上 → 回 false，由 grab_flow 全部斷開 + 停相機 + armed=false（不可半連：那幾台會靜默丟幀）。
    arm_hooks.connect = [&](std::string& dest, std::string& err) -> bool {
        std::vector<RdmaDest*> need;
        for (auto& e : mgr.entries()) {
            RdmaDest* d = route(e.cam_id);
            if (std::find(need.begin(), need.end(), d) == need.end()) need.push_back(d);
        }
        if (need.empty()) need.push_back(default_dest);   // 防呆（open_all 成功時不會空）
        // 上次 ARM 用到、這次不用的目的地 → 斷開（避免佔著 Spark 端連線）
        for (auto& kv : rdma_dests)
            if (std::find(need.begin(), need.end(), kv.second.get()) == need.end())
                kv.second->sender.disconnect();
        for (auto* d : need) {
            if (d->sender.is_connected()) continue;
            if (!d->sender.connect(d->host.c_str(), d->port.c_str(), (size_t)mgr.max_payload())) {
                dest = d->host + ":" + d->port;
                // 單一目的地（沒給 map）維持原字串；多目的地附上是哪一個
                err = rdma_map_path.empty() ? "RDMA connect failed" : "RDMA connect failed: " + dest;
                return false;
            }
        }
        armed_dests = need;
        return true;
    };
    arm_hooks.disconnect = [&] { disconnect_all(); };

    auto do_arm = [&](std::string& err, json& detail, const grab_flow::ArmRequest& req) -> bool {
        panel_report.freeze(mgr);   // 重 ARM 可能關掉/換掉相機物件 → 先抓下上一片的最終計數
        queue_panel_record("rearm");
        if (!grab_flow::arm(mgr, req.given ? req.want : cam_count, serial, pkt_size, arm_hooks, armed, err, detail,
                            req.given ? req.opts : CamManager::OpenOpts{})) {
            fprintf(stderr, "[main] GRAB_ARM 失敗（已停相機、斷 RDMA、armed=false）：%s\n", err.c_str());
            return false;
        }
        if (rdma_map_path.empty()) {
            printf("[main] GRAB_ARM  %zu 台就緒  rdma→%s:%s（等觸發）\n",
                   mgr.size(), rdma_host.c_str(), rdma_port.c_str());
        } else {
            std::string ds;
            for (auto* d : armed_dests) {
                size_t n = 0;
                for (auto& e : mgr.entries()) n += route(e.cam_id) == d ? 1 : 0;
                ds += (ds.empty() ? "" : "  ") + d->host + ":" + d->port + "(" + std::to_string(n) + "台)";
            }
            printf("[main] GRAB_ARM  %zu 台就緒  rdma→%s（等觸發）\n", mgr.size(), ds.c_str());
        }
        return true;
    };

    // params 的降級參數（disabled / cam_count）解析；格式錯 → ERR detail.kind="params"
    auto parse_req = [&](const std::string& params, grab_flow::ArmRequest& req,
                         std::string& err, std::string& detail_out) -> bool {
        json p = json::object();
        if (!params.empty()) { try { p = json::parse(params); } catch (...) {} }
        if (grab_flow::parse_arm_request(p, cam_count, req, err)) return true;
        detail_out = grab_flow::make_detail("params", cam_count, -1).dump();
        return false;
    };

    ctrl.set_grab_arm([&](const std::string& params, std::string& err, std::string& detail_out,
                          std::string& extra) -> bool {
        grab_flow::ArmRequest req;
        if (!parse_req(params, req, err, detail_out)) { note_cmd("GRAB_ARM", false, err); return false; }
        std::lock_guard<std::timed_mutex> lk(state_mtx);
        if (grabbing && mgr.running_count() > 0) {
            err = "grabbing 中，不可 ARM";
            detail_out = grab_flow::make_detail("busy", cam_count, (int)mgr.size()).dump();
            note_cmd("GRAB_ARM", false, err);
            return false;
        }
        json detail;
        // 已預熱但 RDMA 斷了（ip 重啟）→ 只重連，相機不重開；連不上也保留相機，下次再試（GRAB_START 有連線守門）
        if (armed && !links_alive()) {
            printf("[main] GRAB_ARM：RDMA 已斷（%s）→ 重新連線\n", dead_dests().c_str());
            std::string dest;
            if (!arm_hooks.connect(dest, err)) {
                detail = grab_flow::make_detail("rdma", mgr.required() > 0 ? mgr.required() : cam_count, (int)mgr.size());
                detail["dest"] = dest;
                detail_out = detail.dump();
                note_cmd("GRAB_ARM", false, err);
                return false;
            }
        }
        const bool ok = do_arm(err, detail, req);
        if (!ok) { detail_out = detail.dump(); grabbing = false; }   // 相機已全關：不留「DONE」假象
        if (ok && req.opts.degraded()) extra = grab_flow::degraded_fields(mgr).dump();
        note_cmd("GRAB_ARM", ok, err);
        return ok;
    });

    // GRAB_START = 觸發本體：已 ARM → 只做切片歸零 + start_all（ms 級）。
    // 未 ARM → 自動先 ARM（相容 nc 手動測試；代價 = 冷啟秒級，產線流程應先 ARM）。
    // frames_per_panel（命令參數優先，其次 --frames-per-panel CLI）>0 → 每台收滿自動停。
    // ⚠️ 已知限制（docs/code_review_20260802.md B8）：timeout_ms 在此被忽略——收滿無 watchdog，
    //   任一台 0 幀時 panel 永不完成（running 永 ≥1），逾時控管完全依賴上位機。
    //   （2026-12-05 評估後仍不在 Grab 端實作逾時停機：要在 state_mtx 外起計時 thread 停相機，
    //   與 GRAB_STOP/stop_all 的 join 有鎖環風險。Control 可輪詢 CHECK_HEALTH data.panel_report：
    //   逾時仍 done=false 即可判這片不可信，再下 GRAB_STOP。）
    // 台數守門（2026-12-05）：已開相機 0 台或少於 --cam-count → ERR + detail，絕不對 0 台回 OK。
    ctrl.set_grab_start([&](int /*timeout_ms*/, int frames_per_panel, const std::string& params,
                            std::string& err, std::string& detail_out, std::string& extra) -> bool {
        grab_flow::ArmRequest req;
        if (!parse_req(params, req, err, detail_out)) { note_cmd("GRAB_START", false, err); return false; }
        std::lock_guard<std::timed_mutex> lk(state_mtx);
        // 收滿自動停後 running_count=0 → 視為上一片完成，允許直接開下一片
        if (grabbing && mgr.running_count() > 0) {
            err = "already grabbing";
            detail_out = grab_flow::make_detail("busy", cam_count, (int)mgr.size()).dump();
            note_cmd("GRAB_START", false, err);
            return false;
        }
        // 已預熱但 RDMA 斷了 → 拒絕（原本回 OK、整片影像靜默丟棄）。不在這裡重連：會拖慢觸發，由 GRAB_ARM 重連
        if (armed && !links_alive()) {
            const std::string dead = dead_dests();
            err = "RDMA 已斷線（" + dead + "），影像送不到 ip；請重新預熱（GRAB_ARM）";
            json d = grab_flow::make_detail("rdma", cam_count, (int)mgr.size());
            d["dest"] = dead;
            detail_out = d.dump();
            fprintf(stderr, "[main] GRAB_START 拒絕：%s\n", err.c_str());
            note_cmd("GRAB_START", false, err);
            return false;
        }
        if (!armed) printf("[main] GRAB_START 未 ARM → 自動預熱（冷啟；產線請先 GRAB_ARM）\n");
        panel_report.freeze(mgr);
        queue_panel_record("grab_start");    // 上一片若還沒記（done 後狀態 thread 未及 1 秒）→ 先記
        json detail;
        bool did_arm = false;
        if (!grab_flow::prepare_start(mgr, cam_count, serial, pkt_size, arm_hooks, armed,
                                      err, detail, &did_arm, req.given ? &req : nullptr)) {
            grabbing = false;
            detail_out = detail.dump();
            fprintf(stderr, "[main] GRAB_START 拒絕（armed=false）：%s\n", err.c_str());
            note_cmd(did_arm ? "GRAB_ARM" : "GRAB_START", false, err);
            return false;
        }
        const int n_frames = frames_per_panel > 0 ? frames_per_panel : cli_frames;

        // 切片狀態就緒後才 start（grab threads 啟動前 slice_seq 已定，無競態）
        // ⚠️ 不重置 frame seq（每目的地 RdmaDest::seq）：它在該 QP 上「唯一且單調」，跨片歸零會 ①片界連續兩筆打到同一 slot
        //   （slot=seq%n_slots）→ 覆寫風險 ②IP 端 rdma-validate 報 seq 跳躍 ③rdma-process 以
        //   frameSeq 命名 panel 夾 → 下一片與上一片同名，result_saver 清舊檔會抹掉上一片結果。
        //   片內序號請用 sliceIndex/totalSlice（下面 slice_seq 才是 per-panel 狀態）。
        uint16_t max_id = 0;
        for (auto& e : mgr.entries()) max_id = std::max(max_id, e.cam_id);
        slice_seq.assign((size_t)max_id + 1, 0u);   // 以 cam_id 直接索引（含 --cam-id 自訂值）
        total_slice.store(n_frames > 0 ? (uint32_t)n_frames : 1u);
        panel_report.reset(panel_id, n_frames > 0 ? (uint32_t)n_frames : 0u, mgr,
                           panel_hash.load(std::memory_order_relaxed));   // thread 啟動前歸零

        {   // 觸發調機參數（選填）：edge_probe = 每台前幾張找前緣；沒帶 = 關
            int probe = 0, contrast = 0;
            if (!params.empty()) try {
                const json p = json::parse(params);
                probe = p.value("edge_probe", 0);
                contrast = p.value("edge_contrast", 0);
            } catch (...) {}
            if (n_frames <= 1) probe = 0;      // 連續模式沒有張序
            std::vector<std::pair<uint16_t, std::string>> ids;
            for (auto& e : mgr.entries()) ids.emplace_back((uint16_t)e.cam_id, e.ccd_id);
            edge_probe.reset(probe, contrast, now_ms(), ids);
        }

        mgr.start_all((uint64_t)(n_frames > 0 ? n_frames : 0), frame_cb);
        grabbing = true;
        printf("[main] GRAB_START  %zu 台  rdma→%s:%s  panel=%s  frames/panel=%d%s\n",
               mgr.size(), rdma_host.c_str(), rdma_port.c_str(), panel_id.c_str(),
               n_frames, n_frames > 0 ? "" : "(連續)");
        if (req.opts.degraded()) extra = grab_flow::degraded_fields(mgr).dump();
        note_cmd("GRAB_START", true);
        return true;
    });

    // GET_EDGE：觸發調機結果（最近一次帶 edge_probe 的 GRAB_START）
    ctrl.set_get_edge_handler([&]() -> std::string {
        json j = edge_probe.to_json();
        std::lock_guard<std::timed_mutex> lk(state_mtx);
        j["done"]        = grabbing && mgr.running_count() == 0;
        j["panel_id"]    = panel_id;
        j["frame_lines"] = roi.height;
        j["line_rate"]   = line_rate > 0 ? (double)line_rate : 0.0;   // 0 = 不知道（相機現值）
        return j.dump();
    });

    // GRAB_STOP（2026-12-05 改為有限等待）：停止本體在背景 thread 跑（持 state_mtx），8100 最多等
    // stop_timeout_ms。完成 → OK（同舊版）；逾時 → ERR + 卡在哪（StopTrace），本體繼續在背景跑，
    // 期間 busy_check 擋掉其他命令、CHECK_HEALTH 回快照 + busy。背景卡 >120s → watchdog 重啟（見 Pinger）。
    // 起因：eBUS 實機 GRAB_STOP 後 8100 thread 永久卡在 futex（grab/CLAUDE.md 不變式 14 補充）。
    ctrl.set_grab_stop([&](std::string& err) -> bool {
        if (!stopper.busy()) {
            {
                std::lock_guard<std::timed_mutex> lk(state_mtx);
                if (!grabbing && !armed) return true;      // 沒東西可停（同舊版：直接 OK）
            }
            stop_trace.at_step("開始停止");
            stopper.launch([&] {
                std::lock_guard<std::timed_mutex> lk(state_mtx);
                if (!grabbing && !armed) { stop_trace.clear(); return; }
                panel_report.freeze(mgr);    // 相機關掉前抓下本片最終計數（之後 panel_report 仍回這片）
                queue_panel_record("grab_stop");   // 只排佇列；狀態 thread 在鎖外寫檔
                grab_flow::stop_cams_traced(mgr, stop_trace);
                stop_trace.at_step("斷開 RDMA（等送出中的幀完成 / 釋放 QP）");
                disconnect_all();
                stop_trace.clear();
                grabbing = false;
                armed    = false;
                printf("[main] GRAB_STOP  已送 %llu 幀（%llu bytes）\n",
                       (unsigned long long)sum_sent_frames(),
                       (unsigned long long)sum_sent_bytes());
                note_cmd("GRAB_STOP", true);
            });
        }
        if (stopper.wait_ms(stop_timeout_ms)) return true;
        err = "GRAB_STOP 逾時：已等 " + std::to_string(stopper.elapsed_ms() / 1000) + " 秒仍未停完，卡在「" +
              stop_trace.describe() + "」；停止在背景繼續，期間其他命令回 busy。"
              "若持續卡住請重啟 cfaoi_grab（必要時相機/iPORT 重新上電）";
        fprintf(stderr, "[main] ⚠ %s\n", err.c_str());
        note_cmd("GRAB_STOP", false, err);
        return false;
    });
    ctrl.set_busy_check([&]() -> std::string {
        if (!stopper.busy()) return "";
        return "Grab 正在停止相機（GRAB_STOP 背景進行中 " + std::to_string(stopper.elapsed_ms() / 1000) +
               " 秒，卡在「" + stop_trace.describe() + "」）；請稍後再試或重啟 cfaoi_grab";
    });

    // Gap #2：SET_CAM_PARAMS handler（依 cam_id 路由；該台未開 → 只存 JSON，啟動時套用）
    ctrl.set_cam_params_handler([&](int cid, float exp_us, int gain_raw,
                                     float& exp_actual, int& gain_actual,
                                     std::string& err) -> bool {
        std::lock_guard<std::timed_mutex> lk(state_mtx);
        ICamera* c = mgr.get(cid);
        // 陣列已開卻找不到該 cam_id → 誠實 ERR（不可默默寫進 cam_config 假裝成功）
        if (!c && !mgr.empty()) { err = "unknown cam_id " + std::to_string(cid); return false; }
        if (!c || !c->is_open()) {
            save_cam_config(cam_cfg_path, cid, exp_us, gain_raw);
            exp_actual  = exp_us;
            gain_actual = gain_raw;
            printf("[main] SET_CAM_PARAMS: cam%d 未開，已存 cam_config exp=%.1fµs gain=%d raw\n",
                   cid, exp_us, gain_raw);
            return true;
        }
        if (!c->set_params(exp_us, gain_raw, exp_actual, gain_actual)) {
            err = "相機寫入失敗";
            return false;
        }
        save_cam_config(cam_cfg_path, cid, exp_actual, gain_actual);
        return true;
    });

    // Gap #2：GET_CAM_PARAMS handler（該台未開 → 回 cam_config.json 對應條目）
    ctrl.get_cam_params_handler([&](int cid,
                                     float& exp_actual, int& gain_actual,
                                     std::string& err) -> bool {
        std::lock_guard<std::timed_mutex> lk(state_mtx);
        ICamera* c = mgr.get(cid);
        if (!c && !mgr.empty()) { err = "unknown cam_id " + std::to_string(cid); return false; }
        if (!c || !c->is_open()) {
            auto cfg = load_cam_config(cam_cfg_path, cid);
            exp_actual  = cfg.exposure_us;
            gain_actual = cfg.gain_raw;
            return true;
        }
        if (!c->get_params(exp_actual, gain_actual)) {
            err = "相機讀取失敗";
            return false;
        }
        return true;
    });

    // 相機陣列總覽：LIST_CAMERAS（唯讀列舉，不開相機、不改相機）
    ctrl.set_list_cameras_handler([&]() -> std::string {
        auto cams = mgr.enumerate();
        mgr.annotate(cams);   // 依 DeviceUserID（CCDnn）/ cam_map.json 填 cam_id/ccd_id/bound
        json arr = json::array();
        for (const auto& c : cams) {
            arr.push_back({
                {"cam_id",       c.cam_id},
                {"ccd_id",       c.ccd_id},   // 未綁定為空字串
                {"bound",        c.bound},    // false = 無 CCD 身分（不得當成已就位）
                {"bind_source",  c.bind_source},  // "user_id" / "mac" / ""
                {"user_id",      c.user_id},      // 相機 DeviceUserID
                {"mac",          c.mac},
                {"model",        c.model},
                {"serial",       c.serial},
                {"ip",           c.ip},
                {"online",       c.online},
                {"persistent",   c.persistent},
                {"ip_config",    c.ip_config},
                {"device_class", c.device_class}
            });
        }
        size_t nbound = 0;
        for (const auto& c : cams) nbound += c.bound ? 1 : 0;
        printf("[main] LIST_CAMERAS → %zu 台（已綁定 %zu / 未綁定 %zu；cam_map %zu 筆）\n",
               cams.size(), nbound, cams.size() - nbound, mgr.map_size());
        return arr.dump();
    });

    // GET_CAM_NODES：回 GigE 機器層參數（PixelFormat/Auto/Trigger/ROI/封包），供 UI 顯示
    ctrl.set_get_nodes_handler([&](int cid, std::string& js, std::string& err) -> bool {
        std::lock_guard<std::timed_mutex> lk(state_mtx);
        // 依 cam_id 路由；陣列未開時退回 primary（單台 legacy 行為不變）
        // ⚠️ 已知限制（docs/code_review_20260802.md B6）：idle（陣列未開）第一發會開「列舉第一台」
        //   並以請求的 cam_id 回聲——有 cam_map 且該台非第一台時 = 靜默回錯台（★4 的 idle 殘留孔）。
        ICamera* c = mgr.get(cid);
        if (!c && mgr.empty()) c = mgr.get_or_open_primary(serial, pkt_size);
        if (!c) { err = "unknown cam_id " + std::to_string(cid); return false; }
        MachineParams mp;
        if (!c->read_machine_params(mp, err)) return false;
        json j = {
            {"pixel_format",     mp.pixel_format},
            {"exposure_auto",    mp.exposure_auto},
            {"gain_auto",        mp.gain_auto},
            {"trigger_mode",     mp.trigger_mode},
            {"trigger_selector", mp.trigger_selector},
            {"trigger_source",   mp.trigger_source},
            {"width",            mp.width},
            {"height",           mp.height},
            {"packet_size",      mp.packet_size},
            {"scpd",             mp.scpd},
            {"line_rate_set",       mp.line_rate_set},
            {"line_rate_resulting", mp.line_rate_resulting}
        };
        js = j.dump();
        return true;
    });

    // Gap #21 綁定動作：SET_CAM_MAP（Control 送完整映射表 → 寫 cam_map.json 並重載）
    ctrl.set_cam_map_handler([&](const std::string& entries_json,
                                 int& written, std::string& path, std::string& err) -> bool {
        std::lock_guard<std::timed_mutex> lk(state_mtx);
        // ⚠️ 取像中一律拒絕：cam_id 決定 FrameHeader.camId 與 IP 端輸出夾，
        // 途中換映射等於同一片面板前後半段的影像被歸給不同 CCD → 資料對錯台。
        if (grabbing || armed) {
            err = "取像中/已 ARM，無法變更相機映射；請先 GRAB_STOP";
            return false;
        }
        path = cam_map_path;
        if (!mgr.write_map(cam_map_path, entries_json, err)) return false;
        written = (int)mgr.map_size();
        printf("[main] SET_CAM_MAP → %s（%d 筆），已重載\n", cam_map_path.c_str(), written);
        return true;
    });

    // 調參效果確認：TUNE_MEAN（開相機免 RDMA → 設曝光/增益 → 抓 1 幀回 mean gray）
    ctrl.set_tune_mean_handler([&](int cid, float exp_us, int gain_raw,
                                   float& ea, int& ga, double& mean,
                                   std::string& err) -> bool {
        std::lock_guard<std::timed_mutex> lk(state_mtx);
        if (grabbing) { err = "取像中，請先 GRAB_STOP 再調參預覽"; return false; }
        ICamera* c = mgr.get(cid);
        // 陣列已開時不得 fallback 到 primary，否則 cam1 的調參會靜默套到 cam0
        // ⚠️ 已知限制（B6）：idle 第一發同 GET_CAM_NODES 會開列舉第一台；且量測後 save_cam_config(cid)
        //   會把「錯台的實測值」寫進請求 cam_id 的設定槽（下次 ARM 套錯）。
        if (!c && mgr.empty()) c = mgr.get_or_open_primary(serial, pkt_size);
        if (!c) {
            err = mgr.empty() ? "開相機失敗" : ("unknown cam_id " + std::to_string(cid));
            return false;
        }
        if (!c->set_params(exp_us, gain_raw, ea, ga)) { err = "相機寫入失敗"; return false; }
        save_cam_config(cam_cfg_path, cid, ea, ga);
        return c->grab_one_mean(mean, err);
    });

    // ⚠️ 已知限制（docs/code_review_20260802.md B9）：計數仍只回全陣列總和（grabbed/dropped/running），
    //   無 per-cam 幀數明細——6 台時無法從 8100 定位哪台「少幀但還活著」，只能翻 stdout log。
    //   （B1 修法已補 faulted/faulted_cams：**掉線**的台可從 8100 直接定位到 cam_id + 原因。）
    ctrl.set_status_provider([&]() -> std::string {
        bool g, a;
        size_t cams, running;
        uint64_t grabbed, dropped, sent_f, sent_b;
        uint32_t tslice;
        std::vector<CamManager::Fault> faults;
        json dj;                             // 有 --rdma-dest-map 才附 rdma_dests（沒給 = 回應與舊版逐字相同）
        json pr;                             // 每片取像報告（2026-12-05；附在最後，舊欄位不變）
        json link;                           // 已預熱才有：RDMA 是否真的還連著（Control 據此自動重連）
        json degraded;                       // 降級陣列才有（disabled_cams/required_cams；沒降級 = 不附）
        {
            // 不可無限等 state_mtx：GRAB_STOP 逾時後停止本體在背景持鎖（可能永遠卡住）。
            // 拿不到 → 回上一份快照 + busy（平常 8100 單 thread、只有狀態檔 thread 會短暫持鎖，300ms 足夠）。
            std::unique_lock<std::timed_mutex> lk(state_mtx, std::defer_lock);
            if (!lk.try_lock_for(std::chrono::milliseconds(300))) {
                json j = json::object();
                { std::lock_guard<std::mutex> ck(status_cache_m);
                  if (!status_cache.empty()) { try { j = json::parse(status_cache); } catch (...) {} } }
                j["busy"] = {{"cmd", stopper.busy() ? "GRAB_STOP" : ""}, {"ms", stopper.elapsed_ms()},
                             {"where", stop_trace.describe()}, {"stale", true}};
                return j.dump();
            }
            g       = grabbing;
            a       = armed;
            cams    = mgr.size();
            running = mgr.running_count();
            grabbed = mgr.total_grabbed();
            dropped = mgr.total_dropped();
            sent_f  = sum_sent_frames();
            sent_b  = sum_sent_bytes();
            tslice  = total_slice.load(std::memory_order_relaxed);
            faults  = mgr.faults();          // B1：拔線/斷電中止的台（本行程仍活著）
            if (!rdma_map_path.empty()) dj = dests_json();
            pr      = panel_report.to_json(mgr);
            if (armed) link = links_alive();
            if (mgr.open_opts().degraded())
                degraded = {{"disabled_cams", mgr.open_opts().disabled}, {"required_cams", mgr.required()}};
        }
        char buf[352];
        snprintf(buf, sizeof(buf),
                 "{\"grabbing\":%s,\"armed\":%s,\"cams\":%zu,\"running\":%zu,"
                 "\"frames_per_panel\":%u,\"grabbed\":%llu,\"dropped\":%llu,"
                 "\"sent_frames\":%llu,\"sent_bytes\":%llu",
                 g ? "true" : "false", a ? "true" : "false", cams, running,
                 tslice > 1 ? tslice : 0,
                 (unsigned long long)grabbed,
                 (unsigned long long)dropped,
                 (unsigned long long)sent_f,
                 (unsigned long long)sent_b);

        // B1：故障台明細另用 nlohmann 組（例外訊息含引號/反斜線，手工拼字串會產出壞 JSON）。
        // faulted>0 = 有相機掉線但行程仍存活；running 少掉的台**不是**收滿，是斷了。
        json fj = json::array();
        for (const auto& f : faults) {
            fj.push_back({{"cam_id", f.cam_id},
                          {"ccd_id", f.ccd_id},
                          {"err",    f.message}});
        }
        std::string out = buf;
        out += ",\"faulted\":" + std::to_string(faults.size());
        out += ",\"faulted_cams\":" + fj.dump();
        if (!rdma_map_path.empty()) out += ",\"rdma_dests\":" + dj.dump();
        out += ",\"panel_report\":" + pr.dump();
        if (!link.is_null()) out += ",\"rdma_ok\":" + link.dump();
        if (!degraded.is_null())
            out += ",\"disabled_cams\":" + degraded["disabled_cams"].dump() +
                   ",\"required_cams\":" + degraded["required_cams"].dump();
        out += "}";
        { std::lock_guard<std::mutex> ck(status_cache_m); status_cache = out; }
        return out;
    });

    // ---- 啟動 ----
    if (!ctrl.start()) {
        fprintf(stderr, "[main] ControlServer 啟動失敗\n");
        return 1;
    }
    {
        auto cfg = load_cam_config(cam_cfg_path, 0);
        printf("[main] cfaoi_grab 就緒  camera=%s  ctrl_port=%d  rdma→%s:%s  cam_count=%s  frames/panel=%d  roi=%lldx%lld\n",
               mgr.backend_name(), ctrl_port, rdma_host.c_str(), rdma_port.c_str(),
               cam_count == 0 ? "ALL" : std::to_string(cam_count).c_str(), cli_frames,
               (long long)roi.width, (long long)roi.height);
        printf("[main] pkt_size=%lld  line_rate=%s\n", (long long)pkt_size,
               line_rate < 0 ? "max（不設限，bench 用）"
               : line_rate == 0 ? "keep（不動相機現值）"
               : (std::to_string((long long)line_rate) + " Hz → 每張 " +
                  std::to_string((long long)roi.height) + " 行 = " +
                  std::to_string(roi.height / line_rate * 1000.0).substr(0, 5) + " ms").c_str());
        printf("[main] cam_config=%s  cam0: exp=%.1fµs  gain=%d raw\n",
               cam_cfg_path.c_str(), cfg.exposure_us, cfg.gain_raw);
    }

    // ---- systemd watchdog（商業化階段 3）：8100 命令迴圈在、且單一命令不超過 120s ----
    // ARM 37 台冷啟 ~20s、TUNE_MEAN 數秒 → 120s 已很寬；卡死（例：GRAB_STOP 被 RDMA 背壓卡住，
    // code_review B5）或 accept 迴圈退出（B11）→ 停止回報 → systemd 於 WatchdogSec 後重啟。
    // 手動執行（不在 systemd 下）時什麼都不做。
    // GRAB_STOP 逾時後 8100 不再卡（背景停止），故另看背景停止本身：卡 >120s 視同 8100 卡死 → 照樣重啟。
    sdwd::Pinger watchdog([&] {
        std::string why = ctrl.liveness().check("Grab 8100", 120000);
        if (why.empty() && stopper.elapsed_ms() > 120000)
            why = "GRAB_STOP 背景停止已卡 " + std::to_string(stopper.elapsed_ms() / 1000) + " 秒（" +
                  stop_trace.describe() + "）";
        return why;
    });

    // ---- 本機狀態檔（每秒；tools/status_board 的狀態畫面讀它）----
    // 為什麼不讓畫面直接問 8100：8100 一次只服務一條連線，Control 連著時畫面問不到。
    // 寫到 tmpfs（預設 /dev/shm/cfaoi/grab_status.json，CFAOI_STATUS_DIR 可改），先寫暫存檔再 rename（讀到的一定完整）。
    // state_mtx 用 try_lock：命令卡住（例：GRAB_STOP 被 RDMA 卡死）時狀態檔照樣更新，並標 busy_ms —— 畫面才看得出「卡住了」。
    std::string status_dir = std::getenv("CFAOI_STATUS_DIR") ? std::getenv("CFAOI_STATUS_DIR") : "/dev/shm/cfaoi";
    ::mkdir(status_dir.c_str(), 0755);
    const std::string status_path = status_dir + "/grab_status.json";
    auto write_status = [&](const json& j) {
        const std::string tmp = status_path + ".tmp";
        { std::ofstream f(tmp, std::ios::trunc); if (!f) return; f << j.dump(); }
        ::rename(tmp.c_str(), status_path.c_str());
    };
    std::atomic<bool> status_run{true};
    std::thread status_thread([&] {
        json last = json::object();
        int64_t busy_since = 0;
        while (status_run) {
            json j = last;
            j["role"] = "grab";
            j["pid"] = (int)::getpid();
            j["ts_ms"] = now_ms();
            j["started_ms"] = started_ms;
            j["backend"] = mgr.backend_name();
            j["cam_count_want"] = cam_count;          // 0 = ALL
            j["rdma_dest"] = rdma_host + ":" + rdma_port;   // default 目的地（分流明細見 rdma_dests）
            j["ctrl_port"] = ctrl_port;
            j["control_client"] = ctrl.client_ip();   // 空字串 = 沒有 Control 連著
            {
                std::lock_guard<std::mutex> lk(note.m);
                j["last_cmd"] = {{"name", note.cmd}, {"status", note.cmd_status}, {"ts_ms", note.cmd_ts_ms}};
                j["last_error"] = {{"code", note.err_code}, {"msg", note.err_msg}, {"ts_ms", note.err_ts_ms}};
            }
            std::unique_lock<std::timed_mutex> lk(state_mtx, std::try_to_lock);
            if (stopper.busy())                        // GRAB_STOP 背景停止中：卡在哪（卡住時畫面看得到）
                j["stopping"] = {{"ms", stopper.elapsed_ms()}, {"where", stop_trace.describe()}};
            else
                j.erase("stopping");
            if (!lk.owns_lock()) {
                if (!busy_since) busy_since = now_ms();
                j["busy_ms"] = now_ms() - busy_since;  // 命令執行中拿不到鎖；持續很久 = 卡住
            } else {
                busy_since = 0;
                j["busy_ms"] = 0;
                const size_t running = mgr.running_count();
                if (armed) links_alive();                      // 閒置中對端斷線也要反映在畫面
                const auto faults = mgr.faults();
                const uint32_t tslice = total_slice.load(std::memory_order_relaxed);
                j["armed"] = armed;
                j["grabbing"] = grabbing;
                j["panel_id"] = panel_id;
                j["frames_per_panel"] = tslice > 1 ? tslice : 0;
                j["cams"] = mgr.size();
                j["running"] = running;
                j["grabbed"] = mgr.total_grabbed();
                j["dropped"] = mgr.total_dropped();
                j["sent_frames"] = sum_sent_frames();          // 全部目的地加總
                j["sent_bytes"] = sum_sent_bytes();
                j["rdma_connected"] = all_connected();         // 本次 ARM 用到的目的地全部連著
                j["rdma_dests"] = dests_json();
                j["faulted"] = faults.size();
                json cd = json::array();
                for (auto& e : mgr.entries()) {
                    if (!e.cam) continue;
                    cd.push_back({{"cam_id", e.cam_id}, {"ccd_id", e.ccd_id}, {"serial", e.serial},
                                  {"running", e.cam->is_running()}, {"grabbed", e.cam->grabbed()},
                                  {"dropped", e.cam->dropped()}, {"faulted", e.cam->is_faulted()},
                                  {"fault", e.cam->is_faulted() ? e.cam->fault_message() : ""}});
                }
                j["cams_detail"] = cd;
                j["disabled_cams"] = mgr.open_opts().disabled;   // 降級運轉停用的 cam_id（沒有 = []）
                j["required_cams"] = mgr.required();
                j["panel_report"] = panel_report.to_json(mgr);
                if (j["panel_report"].value("done", false)) queue_panel_record("done");   // 收滿 / 全部停 → 本片結束
                // 目前成立的異常（畫面的紅/黃條）：代碼見 shared/error_codes.json
                json act = json::array();
                for (const auto& f : faults)
                    act.push_back({{"code", "G110"}, {"level", "error"},
                                   {"msg", "cam" + std::to_string(f.cam_id) +
                                           (f.ccd_id.empty() ? "" : "（" + f.ccd_id + "）") + " 取像中斷：" + f.message}});
                if (armed && !all_connected()) {
                    std::string which;
                    for (auto* d : armed_dests)
                        if (!d->sender.is_connected()) which += (which.empty() ? "" : ",") + d->host + ":" + d->port;
                    act.push_back({{"code", "G202"}, {"level", "error"}, {"msg", "RDMA 已斷線" +
                                   (rdma_map_path.empty() ? std::string() : "（" + which + "）") +
                                   "（Control 會自動重連；沒開 Control 時請重新 GRAB_ARM）"}});
                }
                if (mgr.total_dropped() > 0)
                    act.push_back({{"code", "G120"}, {"level", "warn"},
                                   {"msg", "有 " + std::to_string(mgr.total_dropped()) + " 張相機幀不完整被作廢（網路掉包）"}});
                j["active"] = act;
                j["state"] = !faults.empty() ? "FAULT"
                           : (armed && !all_connected()) ? "FAULT"
                           : (grabbing && running > 0) ? "GRABBING"
                           : grabbing ? "DONE"            // 收滿自動停，等下一片或 GRAB_STOP
                           : armed ? "ARMED" : "IDLE";
                lk.unlock();
            }
            flush_panel_log();                         // 每片報告落地（已放開 state_mtx）
            write_status(j);
            last = j;
            for (int i = 0; i < 10 && status_run; ++i) std::this_thread::sleep_for(std::chrono::milliseconds(100));
        }
    });

    // ---- 主迴圈：等信號 ----
    while (!g_shutdown) {
        std::this_thread::sleep_for(std::chrono::milliseconds(200));
    }

    printf("[main] 收到停止信號，清理中...\n");
    status_run = false;
    if (status_thread.joinable()) status_thread.join();
    write_status({{"role", "grab"}, {"pid", (int)::getpid()}, {"ts_ms", now_ms()}, {"started_ms", started_ms},
                  {"state", "STOPPED"}});
    // GRAB_STOP 背景停止仍卡著 → 相機/RDMA 物件正被它使用，不可再碰也不可解構 → 直接結束行程
    if (stopper.busy() && !stopper.wait_ms(5000)) {
        fprintf(stderr, "[main] ⚠ GRAB_STOP 背景停止仍卡住（%s，%llds）→ 直接結束行程（不清理相機/RDMA）\n",
                stop_trace.describe().c_str(), (long long)(stopper.elapsed_ms() / 1000));
        fflush(stdout); fflush(stderr);
        std::_Exit(3);
    }
    {
        std::lock_guard<std::timed_mutex> lk(state_mtx);
        if (grabbing) {
            panel_report.freeze(mgr);
            queue_panel_record("shutdown");
            mgr.stop_all();
            disconnect_all();
            grabbing = false;
        } else {
            queue_panel_record("shutdown");      // 已停但狀態 thread 還沒記到的最後一片
        }
    }
    flush_panel_log();                           // 狀態 thread 已停 → 這裡補寫（state_mtx 已放開）
    ctrl.stop();
    printf("[main] 結束\n");
    return 0;
}
