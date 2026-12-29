// ═══ 📖 手冊對照（docs/html/cf-aoi-training.html，開啟後 ⌘K 搜章節）═══
// [手冊 r1] R1.2 六種執行模式 / R1.3 本檔進入點表 / R1.4 管線八步（含計時動畫）
// [手冊 p4] process_image 的 Function 導師卡（讀碼三問）
// [手冊 ch6] defect_flood 觸發器與行車記錄 hooks（環形緩衝動畫）
// [手冊 r4] F3 送圖檢測端到端時序 / F4 生產取像鏈
// ═══════════════════════════════════════════════════════════════
/**
 * ============================================================================
 * CF-AOI IP 程式 — 進入點
 * ============================================================================
 *
 * 流程：
 *   1. 解析參數，建立 ZoneConfig（INI 預設 + 可選 recipe 覆蓋，多 zone）。
 *   2. 建 GpuPipeline（移植自 gpu_algo batch_detector）。
 *   3. 依 mode 建 IImageSource：
 *        offline-file → FileImageSource
 *        offline-tcp  → ControlServer(餵 FrameQueue) + TcpImageSource(消費)
 *        rdma-validate → RdmaImageSource（Step 3 N-slot ring buffer，需 CFAOI_HAS_RDMA）
 *   4. 迴圈：next_frame → 對每個 zone 裁切+process_frame+offset → 合併 → ResultSaver::save
 * ============================================================================
 */

#include <algorithm>
#include <cstdlib>
#include <atomic>
#include <chrono>
#include <thread>
#include <cmath>
#include <cstdio>
#include <iostream>
#include <map>
#include <memory>
#include <mutex>
#include <string>
#include <cstring>
#include <future>
#include <vector>
#include <sys/sysinfo.h>
#include <sys/socket.h>
#include <netinet/in.h>
#include <arpa/inet.h>
#include <filesystem>
#include <fstream>
#include <list>
#include <regex>
#include <set>
#include <sys/stat.h>
#include <unistd.h>
#include <limits.h>

#include <opencv2/opencv.hpp>
#include <nlohmann/json.hpp>

#include "align_engine.h"
#include "config/recipe_saving_config.h"
#include "config/share_flags.h"
#include "config/zone_config_adapter.h"
#include "defect_rules.h"
#include "diag/flight_recorder.h"
#include "edge_check.h"
#include "gpu/gpu_pipeline.h"
#include "image_source/file_source.h"
#include "image_source/source_image_writer.h"
#include "image_source/tcp_source.h"
#include "control_server.h"
#include "../../shared/cfaoi_version.h"
#include "result_saver.h"
#include "overlay_writer.h"
#include "async_image_writer.h"

#ifdef CFAOI_HAS_RDMA
#include "image_source/rdma_source.h"
#endif

using json = nlohmann::json;

namespace {

// ---- INI 路徑錨定（勿依賴 CWD）----
// 預設 "config/default_zone.ini" 是相對 CWD，但檔案實際在 ip/config/。從 repo 根目錄啟動
// （spark 的慣例）→ 開不到 → **靜默退回內建預設值**，整個 [Image]/[Pattern]/[Threshold]/
// [EdgeCheck] 全部沒載入而只印一行 Warning。2026-09-21 實測踩到：rdma-process 不帶 --ini
// 啟動時 width 用內建值而非 ini 的值。改為錨定「執行檔所在目錄的上一層」
// （二進位固定產出於 ip/build/ → 上一層 = ip/，與檔案實際位置一致），與 grab 端
// cam_config.json/cam_map.json 的處理一致（見 grab/src/main.cpp「設定檔路徑錨定」）。
// 顯式傳 --ini 時維持一般 CLI 語意（相對 CWD）。
static std::string exe_dir() {
    char buf[PATH_MAX];
    ssize_t n = ::readlink("/proc/self/exe", buf, sizeof(buf) - 1);
    if (n <= 0) return ".";                     // 取不到（極罕見）→ 退回 CWD
    buf[n] = '\0';
    std::string p(buf);
    auto slash = p.rfind('/');
    return (slash == std::string::npos) ? "." : p.substr(0, slash);
}

static bool file_exists(const std::string& p) {
    struct stat st{};
    return ::stat(p.c_str(), &st) == 0 && S_ISREG(st.st_mode);
}

static int g_edge_fill_override = -1;   // --edge-fill 0/1（-1 = 用 ini/ZoneConfig）
static double g_flood_pixel_ratio = 0.005;  // --flood-pixel-ratio：原始 blob 像素 > zone 面積此比例 → 爆量（2026-12-06）
static int g_col_flat_override = -1;    // --col-flat 0/1（-1 = 用配方 <ColFlat>）
// 逐欄固定圖樣校正表（RowStat；tools/eval/col_table.py 跑一片量出來）：感測器每一欄的偏移 a 與增益 b，偵測前 v' = (v − a) / b。
//   --col-cal <檔>      所有影像都用這一份
//   --col-cal-dir <夾>  依影像名稱第一個 '_' 前的字（IPnn）找 <夾>/IPnn.colcal；找不到 = 不校正
// 檔案格式（文字）：第一行 "CFAOI_COLCAL 1 <寬>"，接著 <寬> 行 "a b"。
struct ColCal { std::vector<float> a, b; };
static std::string g_col_cal_file, g_col_cal_dir;
static const ColCal* col_cal_for(const std::string& panel_id) {
    static std::mutex mtx;
    static std::map<std::string, std::unique_ptr<ColCal>> cache;     // 找不到 / 格式錯 → 存 nullptr（只警告一次）
    if (g_col_cal_file.empty() && g_col_cal_dir.empty()) return nullptr;
    std::string path = g_col_cal_file;
    if (path.empty()) {
        const size_t us = panel_id.find('_');
        path = g_col_cal_dir + "/" + (us == std::string::npos ? panel_id : panel_id.substr(0, us)) + ".colcal";
    }
    std::lock_guard<std::mutex> lk(mtx);
    auto it = cache.find(path);
    if (it != cache.end()) return it->second.get();
    std::unique_ptr<ColCal> cc;
    std::ifstream f(path);
    std::string magic; int ver = 0, w = 0;
    if (f && (f >> magic >> ver >> w) && magic == "CFAOI_COLCAL" && ver == 1 && w > 0 && w <= 65536) {
        cc = std::make_unique<ColCal>();
        cc->a.resize(w); cc->b.resize(w);
        for (int i = 0; i < w; ++i) if (!(f >> cc->a[i] >> cc->b[i])) { cc.reset(); break; }
    }
    if (cc) std::cout << "[ColCal] 載入 " << path << "（" << cc->a.size() << " 欄）\n";
    else if (!g_col_cal_file.empty()) std::cerr << "[ColCal] 讀不到或格式錯：" << path << "（不校正）\n";
    const ColCal* out = cc.get();
    cache.emplace(path, std::move(cc));
    return out;
}
static int g_edge_mode_override = -1;   // --edge-mode 0/1（-1 = 用配方 <EdgeMode>；舊版邊界比對，2026-12-06）
// 兩段式亮缺陷（2026-10-06 原型）：DIV 亮門檻放低到 t1 粗篩 → 只在亮候選點周圍小塊跑 DIV 投票確認（門檻 = 配方 BTH）
static float g_cascade_t1 = 0.0f;        // --cascade-bright <t1>（0 = 關）
static float g_cascade_t1d = 0.0f;       // --cascade-dark <t1>（0 = 關）：暗門檻放鬆到 t1 粗篩 → 投票確認（門檻 = 配方 DTH）
static int   g_cascade_pt = 1;           // --cascade-pitch-time（投票每方向看幾個 pitch）
static int   g_cascade_choose = 7;       // --cascade-choose（8×PitchTime 路中至少幾路超標）
static int   g_row_norm = 0;             // --row-norm 1：逐列亮度正規化（線掃光源閃爍 / 換張曝光跳動）
static int   g_edge_fill_guard = -1;     // --edge-fill-guard N：補過的邊最外 N 列/欄不報（覆寫 ini；-1 = 用 ini）

// 每個 zone 實際用的偵測參數：detect_set（LOAD_RECIPE detect / cam_detect）→ zone 值；否則 CLI 全域。
static int   zone_edge_mode(const ZoneConfig& z)  { return g_edge_mode_override >= 0 ? g_edge_mode_override : z.edge_mode; }
static int   zone_edge_fill(const ZoneConfig& z)  { return z.detect_set ? z.edge_fill : (g_edge_fill_override >= 0 ? g_edge_fill_override : z.edge_fill); }
static int   zone_edge_guard(const ZoneConfig& z) { return z.detect_set ? z.edge_fill_guard : (g_edge_fill_guard >= 0 ? g_edge_fill_guard : z.edge_fill_guard); }
static float zone_t1b(const ZoneConfig& z)        { return z.detect_set ? z.cascade_bright : g_cascade_t1; }
static float zone_t1d(const ZoneConfig& z)        { return z.detect_set ? z.cascade_dark : g_cascade_t1d; }
// LOAD_RECIPE detect / cam_detect → 該組 zones（沒指定的 edge_fill / guard 取 CLI 全域，再沒有取配方 / ini）。
// cascade 沒指定 = 0 = 該組關兩段式（明確語意：帶了 detect 就以它為準）。
static void apply_detect(std::vector<ZoneConfig>& zs, const DetectOpts& o) {
    for (auto& z : zs) {
        const int ef = g_edge_fill_override >= 0 ? g_edge_fill_override : z.edge_fill;
        const int eg = g_edge_fill_guard >= 0 ? g_edge_fill_guard : z.edge_fill_guard;
        z.detect_set      = true;
        z.cascade_bright  = o.cascade_bright;
        z.cascade_dark    = o.cascade_dark;
        z.edge_fill       = o.edge_fill >= 0 ? o.edge_fill : ef;
        z.edge_fill_guard = o.edge_fill_guard >= 0 ? o.edge_fill_guard : eg;
    }
}

struct Args {
    std::string mode = "offline-file";
    int control_port = 8200;
    std::string input;
    std::string output = "output";
    std::string recipe;            // RecipeInfo.xml 路徑（可選）
    std::string ini = "config/default_zone.ini";
    bool ini_explicit = false;     // 使用者有沒有顯式給 --ini（沒給 → 錨定執行檔位置）
    std::string ai_model_dir = "models/gpu_model";
    std::string ip_name = "IP01";  // 缺陷檔名 Defect_{IpName}_... 用
    bool use_ai = false;           // AI 分類過濾（預設停用：訓練資料不足）
    bool verify_deterministic = false;
    bool stitch = false;           // offline-file：把整個目錄的 slice 在 Y 方向拼成整片 panel 再偵測
                                   // （legacy 全 panel 拼接座標 recipe 用；Step B：跨 slice 鄰域 + remap 全域尺度）
    // 存圖選項（調參加速）
    bool save_patches = true;
    bool save_overlay = true;
    bool overlay_always = false;   // --overlay-always：rdma-process 也逐幀存 overlay（生產不建議）
    int  max_patches = -1;         // >=0 → 只存前 N 張缺陷小圖
    int  save_threads = 0;         // 0 → 自動
    // rdma-process overlay 背景寫檔（OverlayWriter）：檢測主迴圈不再等 1 秒的 PNG 壓縮
    int  overlay_threads  = 4;     // --overlay-threads N（背景寫檔緒數，低優先權）
    int  overlay_inflight = 6;     // --overlay-inflight N（同時持有幀數上限；滿了該張 overlay 略過）
    // rdma-process 缺陷小圖 / IOI 背景寫檔（AsyncImageWriter）：主迴圈不再等 IOI PNG（實測 avg 60 ms/張）
    int  async_save_threads = 6;   // --async-save-threads N（0 = 舊同步路徑）
    int  async_save_mb      = 1024;// --async-save-mb N（背景持有上限 MB；滿了等待，或 --save-drop-when-full 丟）
    bool save_drop_when_full = false;
    // rdma-process per-cam 對位背景化：Mark 所在 slice 的 run_align（~51 ms）交背景緒，該台後續幀排隊等
    int  align_threads  = 3;       // --align-threads N（0 = 舊同步路徑）
    int  align_hold_max = 32;      // --align-hold-max N（等對位的幀總數上限；滿了主迴圈等對位）
    // bench 模式（量純 GPU 運算速度）
    int  bench_iters = 100;
    int  bench_warmup = 10;
    // 單一全幅 zone 的覆寫（bench 用來掃缺陷負載上下界；<0/<=0 = 不覆寫）
    float ov_bth = -1.f, ov_dth = -1.f;
    int  ov_pitch_x = -1, ov_pitch_y = -1;
    int  ov_algo_mode = -1;        // --algo-mode 0/1/2：強制覆寫 zone 演算法(0 DIV / 1 SUB / 2 DIV-voting)
    int  ov_dark_eps  = -1;        // --dark-eps N：覆寫 DIV-voting 暗區棄權門檻
    int  ov_multiscale = -1;       // --multiscale 0/1/2：覆寫多尺度(0 關 / 1 +2× / 2 +2×+4×)大顆 Defect 補強
    // 驗證用覆寫（取代 buffer 計算器結果；-1 = 用計算器）
    int  max_queue_size    = -1;   // --max-queue-size N：覆寫 FrameQueue 上限（壓力測試用）
    int  max_src_ring_size = -1;   // --max-src-ring-size N：覆寫 SourceRing 上限（OOM 測試用）
    // MaxDefectCountPass CLI 覆寫（offline-file 驗決定性用；offline-tcp 由 LOAD_RECIPE 覆蓋）
    int  max_defect_count_pass = -1;  // --max-defect-count-pass N
    // rdma-process 連續爆點停算：同一台本片連續 N 張缺陷數 ≥ 爆點門檻 → 本片剩餘幀不送 GPU（判 NG）
    int  flood_skip_after = 3;        // --flood-skip-after N（0 = 關閉）
    // 壓力測試用：消費端人工延遲（模擬慢 GPU/慢磁碟，讓 queue 積累到滿觸發背壓 ERR）
    int  test_consumer_delay_ms = 0;  // --test-consumer-delay-ms N
    // 壓力測試用：SourceWriter 寫檔後人工延遲（模擬慢 HDD/NAS，讓 ring 積累到滿觸發 drop WARN）
    int  test_source_writer_delay_ms = 0;  // --test-source-writer-delay-ms N
    // RDMA（Step 3 rdma-validate 模式）
    std::string rdma_bind = "0.0.0.0";     // --rdma-bind
    std::string rdma_port = "18515";       // --rdma-port
    uint32_t    rdma_slots = 4;            // --rdma-slots N（N-slot ring 深度 = 初始 credit 數）
    // rdma-process：RDMA 斷線後回去等下一條連線（2026-12-07 起預設）；這個旗標恢復舊行為（斷線就結束行程，測試用）
    bool        rdma_exit_on_disconnect = false;  // --rdma-exit-on-disconnect
    // autotune-server（自動調參常駐服務，只綁本機）
    std::string autotune_bind = "127.0.0.1";  // --autotune-bind
    int         autotune_port = 8210;         // --autotune-port
    double      autotune_cache_gb = 60.0;     // --autotune-cache-gb（解碼後影像常駐上限）
};

void usage(const char* prog) {
    std::cout <<
    "用法: " << prog << " --mode offline-tcp|offline-file [options]\n"
    "  --mode <m>            offline-file（讀檔批次）或 offline-tcp（Control 傳影像）\n"
    "                        autotune-server：自動調參常駐服務（影像常駐記憶體、兩段式第一段快取；\n"
    "                        --autotune-bind 127.0.0.1 --autotune-port 8210 --autotune-cache-gb 60）\n"
    "  --input <path>        offline-file：影像檔或目錄\n"
    "  --output <dir>        結果輸出目錄（預設 output）\n"
    "  --recipe <xml>        legacy RecipeInfo.xml（多 ROI；三域守門 DIV / SUB / 融合，值域錯配拒載）\n"
    "  --ini <path>          預設參數 INI（不給則錨定執行檔上一層 = ip/config/default_zone.ini，\n"
"                        不隨 CWD 漂移；顯式給時為一般相對 CWD 語意）\n"
    "  --control-port <n>    offline-tcp 監聽 port（預設 8200）\n"
    "  --ai-model-dir <dir>  AI 模型目錄（預設 models/gpu_model；找不到則停用 AI）\n"
    "  --ip-name <name>      本機 IP 名稱（缺陷檔名 Defect_{IpName}_...，預設 IP01）\n"
    "  --use-ai              啟用 AI 分類過濾（預設停用：訓練資料不足，缺陷標待人工複核）\n"
    "  --no-save-images      只存 ResultInfo，不存任何缺陷小圖/overlay（調參加速）\n"
    "  --no-overlay          不存 overlay 全圖（仍存缺陷小圖）\n"
    "  --overlay-always      rdma-process：0 缺陷的幀也存 overlay（**生產不建議**：8160×5000 PNG\n"
    "                        實測 406-410ms/幀 = GPU 檢測的 56 倍，逐幀存只能到 2.4 幀/s）。\n"
    "                        rdma-process 預設只在有缺陷時存；offline-file/offline-tcp 調參路徑一律存。\n"
    "  --overlay-threads <n> rdma-process：overlay 背景寫檔緒數（預設 4，nice 10）。檢測主迴圈只交出\n"
    "                        buffer（零拷貝），不等 PNG 壓縮（Spark 實測 ~1.05s/張）\n"
    "  --overlay-inflight <n> rdma-process：背景同時持有幀數上限（預設 6 ≈ 246MB）。滿了該張 overlay\n"
    "                        略過（缺陷清單/小圖照存），寧可少一張疊圖也不讓管線塞車掉幀\n"
    "  --async-save-threads <n> rdma-process：缺陷小圖 / IOI 圖背景寫檔緒數（預設 6，nice 10；0 = 同步寫）。\n"
    "                        檔案內容與同步路徑相同（同 PNG 參數），寫檔順序不保證；ResultInfo 仍同步寫\n"
    "  --async-save-mb <n>   rdma-process：背景存圖持有上限（預設 1024 MB；IOI 幀 buffer 零拷貝計整幀）。\n"
    "                        滿了預設**等待**（主迴圈阻塞、不丟檔；>1s 記 incident save_backpressure）\n"
    "  --save-drop-when-full rdma-process：背景存圖滿了不等、該檔略過（incident save_drop）\n"
    "  --align-threads <n>   rdma-process：per-cam 對位（cam_goldens）背景緒數（預設 3；0 = 主迴圈同步）。\n"
    "                        對位中該台的幀排隊等、完成後依序處理（語意不變），其他台照常\n"
    "  --align-hold-max <n>  rdma-process：等對位的幀總數上限（預設 32 ≈ 1.3 GB；滿了主迴圈等對位完成）\n"
    "  --max-patches <n>     只存前 n 張缺陷小圖（調參加速）\n"
    "  --save-threads <n>    缺陷小圖平行寫入緒數（0=自動）\n"
    "  --verify-deterministic  offline-file：每張圖每個 zone 跑兩次比對 bit-exact，不一致則 fail\n"
    "  --edge-fill <0|1>     補邊：zone 四周補往內平移 3 pitch 的 pattern，消掉 kernel 邊緣死區（覆寫 ini edge_fill）\n"
    "  --col-flat <0|1>      逐欄平場校正（線掃暗角：每欄亮度拉平再偵測；覆寫配方 ColFlat）\n"
    "  --col-cal <檔> / --col-cal-dir <夾>  RowStat 逐欄固定圖樣校正表（tools/eval/col_table.py；夾內依 IPnn.colcal 找）\n"
    "  --flood-pixel-ratio <r> 爆量判斷：原始缺陷像素 > zone 面積 × r 判爆量 NG（預設 0.005；0 = 只看原始 blob 截斷）\n"
    "  --edge-mode <0|1|2>   邊界比對（覆寫配方 EdgeMode）：1 = SUB / 融合投票在 zone 邊用舊版 9 區塊規則（不補邊）；\n"
    "                        2 = 只用 zone 內方向投票、ChooseAmount 依有效路數等比例（角落退回 1），\n"
    "                        DIV 四邊都補邊（含影像內部的晶片邊）；0 = 原行為（只補碰到影像邊的邊）\n"
    "  --cascade-bright <t1> 兩段式亮缺陷（DIV zone）：亮門檻放低到 t1 粗篩，候選點小塊跑 DIV 投票確認（門檻 = 配方 BTH）\n"
    "  --row-norm <0|1>      逐列亮度正規化：每列平均 ÷ 同相位鄰列（±1..3 pitch，位移自動對齊）中位數 → 校正閃爍/曝光跳動列\n"
    "  --cascade-dark <t1>   兩段式暗缺陷：暗門檻放鬆到 t1 粗篩，候選小塊投票確認（門檻 = 配方 DTH）\n"
    "  --cascade-pitch-time <n> / --cascade-choose <n>  第二段投票參數（預設 1 / 7）\n"
    "  --mode bench           量純 GPU process_image 速度：一張圖重複跑，報 gpu_ms/wall_ms 統計\n"
    "  --bench-iters <n>      bench 量測張數（預設 100）\n"
    "  --bench-warmup <n>     bench 暖機張數（丟棄，預設 10；吸收 CUDA init/JIT）\n"
    "  --bth/--dth <f>        覆寫單一全幅 zone 的 BTH/DTH（bench 掃缺陷負載用）\n"
    "  --pitch-x/--pitch-y <n> 覆寫 pitch（bench 掃缺陷負載用）\n"
    "  --max-queue-size <n>   覆寫 FrameQueue 上限（取代 buffer 計算器；驗證背壓用）\n"
    "  --max-src-ring-size <n> 覆寫 SourceRing 上限（取代計算器；驗證 OOM 防護用）\n"
    "  --max-defect-count-pass <n> offline-file 模式設 MaxDefectCountPass 截斷（驗決定性用）\n"
    "  --flood-skip-after <n> rdma-process：同一台本片連續 n 張爆點（缺陷數 ≥ 配方 MaxDefectCountPass，\n"
    "                        未設則 1000）→ 本片剩餘幀停算、判 NG（DefectCnt=門檻值）。預設 3，0 = 關閉\n"
    "  --test-consumer-delay-ms <n> offline-tcp：每幀處理後人工延遲 N ms（模擬慢消費，觸發背壓 ERR 測試）\n"
    "  --test-source-writer-delay-ms <n> SourceWriter：每幀寫完後延遲 N ms（模擬慢 HDD，觸發 ring drop WARN 測試）\n"
    "\n[rdma-validate 模式（需 CFAOI_HAS_RDMA）]\n"
    "  --rdma-bind <ip>      RDMA server 綁定 IP（預設 0.0.0.0）\n"
    "  --rdma-port <port>    RDMA server port（預設 18515）\n"
    "  --rdma-slots <n>      N-slot ring 深度 = 初始 credit（預設 4，4×40MB=160MB）\n"
    "  --rdma-exit-on-disconnect  rdma-process：RDMA 斷線就結束行程（舊行為，測試用；預設斷線後等下一條連線）\n"
    "  --test-consumer-delay-ms 同樣有效：故意拖慢消費→ credit 耗盡→ Grab RNR 背壓\n";
}

bool parse_args(int argc, char** argv, Args& a) {
    for (int i = 1; i < argc; ++i) {
        std::string k = argv[i];
        auto next = [&](const char* name) -> std::string {
            if (i + 1 >= argc) { std::cerr << name << " 需要參數\n"; return ""; }
            return argv[++i];
        };
        if (k == "--mode") a.mode = next("--mode");
        else if (k == "--stitch") a.stitch = true;
        else if (k == "--edge-fill") g_edge_fill_override = std::stoi(next("--edge-fill"));
        else if (k == "--edge-mode") g_edge_mode_override = std::stoi(next("--edge-mode"));
        else if (k == "--col-flat") g_col_flat_override = std::stoi(next("--col-flat"));
        else if (k == "--col-cal") g_col_cal_file = next("--col-cal");
        else if (k == "--col-cal-dir") g_col_cal_dir = next("--col-cal-dir");
        else if (k == "--flood-pixel-ratio") g_flood_pixel_ratio = std::stod(next("--flood-pixel-ratio"));
        else if (k == "--cascade-bright") g_cascade_t1 = std::stof(next("--cascade-bright"));
        else if (k == "--cascade-dark") g_cascade_t1d = std::stof(next("--cascade-dark"));
        else if (k == "--row-norm") g_row_norm = std::stoi(next("--row-norm"));
        else if (k == "--edge-fill-guard") g_edge_fill_guard = std::stoi(next("--edge-fill-guard"));
        else if (k == "--cascade-pitch-time") g_cascade_pt = std::stoi(next("--cascade-pitch-time"));
        else if (k == "--cascade-choose") g_cascade_choose = std::stoi(next("--cascade-choose"));
        else if (k == "--input") a.input = next("--input");
        else if (k == "--autotune-bind") a.autotune_bind = next("--autotune-bind");
        else if (k == "--autotune-port") a.autotune_port = std::stoi(next("--autotune-port"));
        else if (k == "--autotune-cache-gb") a.autotune_cache_gb = std::stod(next("--autotune-cache-gb"));
        else if (k == "--output") a.output = next("--output");
        else if (k == "--recipe") a.recipe = next("--recipe");
        else if (k == "--ini") { a.ini = next("--ini"); a.ini_explicit = true; }
        else if (k == "--control-port") a.control_port = std::stoi(next("--control-port"));
        else if (k == "--ai-model-dir") a.ai_model_dir = next("--ai-model-dir");
        else if (k == "--ip-name") a.ip_name = next("--ip-name");
        else if (k == "--use-ai") a.use_ai = true;
        else if (k == "--no-save-images") { a.save_patches = false; a.save_overlay = false; }
        else if (k == "--no-overlay") a.save_overlay = false;
        else if (k == "--overlay-always") a.overlay_always = true;
        else if (k == "--max-patches") a.max_patches = std::stoi(next("--max-patches"));
        else if (k == "--save-threads") a.save_threads = std::stoi(next("--save-threads"));
        else if (k == "--overlay-threads") a.overlay_threads = std::stoi(next("--overlay-threads"));
        else if (k == "--overlay-inflight") a.overlay_inflight = std::stoi(next("--overlay-inflight"));
        else if (k == "--async-save-threads") a.async_save_threads = std::stoi(next("--async-save-threads"));
        else if (k == "--async-save-mb") a.async_save_mb = std::stoi(next("--async-save-mb"));
        else if (k == "--save-drop-when-full") a.save_drop_when_full = true;
        else if (k == "--align-threads") a.align_threads = std::stoi(next("--align-threads"));
        else if (k == "--align-hold-max") a.align_hold_max = std::stoi(next("--align-hold-max"));
        else if (k == "--bench-iters") a.bench_iters = std::stoi(next("--bench-iters"));
        else if (k == "--bench-warmup") a.bench_warmup = std::stoi(next("--bench-warmup"));
        else if (k == "--bth") a.ov_bth = std::stof(next("--bth"));
        else if (k == "--dth") a.ov_dth = std::stof(next("--dth"));
        else if (k == "--pitch-x") a.ov_pitch_x = std::stoi(next("--pitch-x"));
        else if (k == "--pitch-y") a.ov_pitch_y = std::stoi(next("--pitch-y"));
        else if (k == "--algo-mode") a.ov_algo_mode = std::stoi(next("--algo-mode"));
        else if (k == "--dark-eps") a.ov_dark_eps = std::stoi(next("--dark-eps"));
        else if (k == "--multiscale") a.ov_multiscale = std::stoi(next("--multiscale"));
        else if (k == "--verify-deterministic") a.verify_deterministic = true;
        else if (k == "--max-queue-size") a.max_queue_size = std::stoi(next("--max-queue-size"));
        else if (k == "--max-src-ring-size") a.max_src_ring_size = std::stoi(next("--max-src-ring-size"));
        else if (k == "--max-defect-count-pass") a.max_defect_count_pass = std::stoi(next("--max-defect-count-pass"));
        else if (k == "--flood-skip-after") a.flood_skip_after = std::stoi(next("--flood-skip-after"));
        else if (k == "--test-consumer-delay-ms") a.test_consumer_delay_ms = std::stoi(next("--test-consumer-delay-ms"));
        else if (k == "--test-source-writer-delay-ms") a.test_source_writer_delay_ms = std::stoi(next("--test-source-writer-delay-ms"));
        else if (k == "--rdma-bind")  a.rdma_bind  = next("--rdma-bind");
        else if (k == "--rdma-port")  a.rdma_port  = next("--rdma-port");
        else if (k == "--rdma-slots") a.rdma_slots = (uint32_t)std::stoul(next("--rdma-slots"));
        else if (k == "--rdma-exit-on-disconnect") a.rdma_exit_on_disconnect = true;
        else if (k == "-h" || k == "--help") { usage(argv[0]); return false; }
        else { std::cerr << "未知參數: " << k << "\n"; usage(argv[0]); return false; }
    }
    return true;
}

// 計算 zone 在影像內的有效 ROI rect（對位後用 eff_*，全幅或夾在影像範圍內）。
// I8（docs/code_review_20260802.md）修正：配方可用**整片 panel 座標**（legacy：ROI Y 可達 146k；
// 自動調參輸出亦同——晶片間隙只出現在某幾張 slice，bypass 必須以 panel 座標表達）。
// y_off = 本張 slice 在 panel 的起始列（sliceIndex × 張高）；與本張不相交的 zone 回空 rect（呼叫端略過），
// 不再 clamp 成 1px 長條照跑（舊行為 = 恆 0 缺陷、該區實際未檢）。
cv::Rect zone_rect(const ZoneConfig& z, int w, int h, long y_off = 0) {
    if (z.is_full_frame()) return cv::Rect(0, 0, w, h);
    const long ys = (long)z.eff_start_y() - y_off, ye = (long)z.eff_end_y() - y_off;
    if (ye < 0 || ys >= h) return cv::Rect();               // 不在本張
    int x1 = std::clamp(z.eff_start_x(), 0, w - 1);
    int y1 = (int)std::clamp(ys, 0L, (long)h - 1);
    int x2 = std::clamp(z.eff_end_x(), x1 + 1, w);
    int y2 = (int)std::clamp(ye, (long)y1 + 1, (long)h);
    return cv::Rect(x1, y1, x2 - x1, y2 - y1);
}

// 配方是否為 panel 座標：任一非全幅 zone 的 EndY 超出單張高 → 整份配方視為 panel 座標
// （單張座標配方 EndY ≤ 張高；panel 座標配方必有晶片在後面的 slice）。向下相容：舊單張配方行為不變。
bool recipe_is_panel_coords(const std::vector<ZoneConfig>& zones, int h) {
    for (const auto& z : zones)
        if (!z.is_full_frame() && z.eff_end_y() > h) return true;
    return false;
}

// IOI（#23）同 I8：panel 座標時依 slice 平移、只留與本張相交的部分（夾在本張內）。單張座標配方原樣回傳。
std::vector<IoiRect> ioi_for_slice(const std::vector<IoiRect>& in, const std::vector<ZoneConfig>& zones,
                                   int h, int slice_index) {
    bool panel = recipe_is_panel_coords(zones, h);
    for (const auto& io : in) panel = panel || std::max(io.start_y, io.end_y) > h;
    if (!panel) return in;
    const int off = slice_index * h;
    std::vector<IoiRect> out;
    for (auto io : in) {
        const int a = std::min(io.start_y, io.end_y) - off, b = std::max(io.start_y, io.end_y) - off;
        if (b <= 0 || a >= h) continue;
        io.start_y = std::max(a, 0);
        io.end_y = std::min(b, h);
        out.push_back(io);
    }
    return out;
}

// 平移量自動對齊：整數 pitch × 3 與真實週期可能差 1 px 以上（T550 Y：3×18 = 54，真實 3×18.41 ≈ 55.2）
// → 在 nominal ±3 內找與原圖最吻合（平均絕對差最小）的平移。axis 0 = 沿列（Y）、1 = 沿欄（X）。
// 快速版：一次走過資料，同時累加所有候選平移的 Σ|a−b|（整數），比較用的 d = Σ / 像素數 與舊版逐一 cv::norm 完全相同
// （cv::norm NORM_L1 對 uint8 回傳的就是精確整數和）→ 選出的平移相同。舊版保留為 best_shift_ref（CFAOI_SHIFT_REF=1 用舊版）。
int best_shift_ref(const cv::Mat& sub, int axis, bool from_end, int nominal, int L);
static const bool g_shift_ref = std::getenv("CFAOI_SHIFT_REF") != nullptr;
int best_shift(const cv::Mat& sub, int axis, bool from_end, int nominal, int L) {
    if (g_shift_ref) return best_shift_ref(sub, axis, from_end, nominal, L);
    const int n = axis == 0 ? sub.rows : sub.cols;
    const int s0 = std::max(1, nominal - 3), s1 = nominal + 3;
    long long acc[16] = {0};
    bool ok[16] = {false};
    for (int s = s0; s <= s1; ++s) ok[s - s0] = n >= s + L;
    const int a0 = from_end ? n - L : 0;
    if (axis == 0) {                                     // 沿列：第 a0+k 列 vs 第 b0(s)+k 列，整列 SAD
        const int W = sub.cols;
        for (int s = s0; s <= s1; ++s) {
            if (!ok[s - s0]) continue;
            const int b0 = from_end ? n - L - s : s;
            long long t = 0;
            for (int k = 0; k < L; ++k) {
                const uint8_t* a = sub.ptr<uint8_t>(a0 + k);
                const uint8_t* b = sub.ptr<uint8_t>(b0 + k);
                int r = 0;
                for (int x = 0; x < W; ++x) r += std::abs((int)a[x] - (int)b[x]);
                t += r;
            }
            acc[s - s0] = t;
        }
    } else {                                             // 沿欄：每列取 [a0, a0+L) vs [b0(s), b0(s)+L)
        for (int y = 0; y < sub.rows; ++y) {
            const uint8_t* row = sub.ptr<uint8_t>(y);
            const uint8_t* a = row + a0;
            for (int s = s0; s <= s1; ++s) {
                if (!ok[s - s0]) continue;
                const uint8_t* b = row + (from_end ? n - L - s : s);
                int r = 0;
                for (int k = 0; k < L; ++k) r += std::abs((int)a[k] - (int)b[k]);
                acc[s - s0] += r;
            }
        }
    }
    const double tot = axis == 0 ? (double)L * sub.cols : (double)sub.rows * L;
    int best = nominal; double bd = 1e18;
    for (int s = s0; s <= s1; ++s) {
        if (!ok[s - s0]) continue;
        const double d = (double)acc[s - s0] / tot;
        if (d < bd) { bd = d; best = s; }
    }
    return best;
}

int best_shift_ref(const cv::Mat& sub, int axis, bool from_end, int nominal, int L) {
    // from_end：用尾端（下/右）那段比對——補下/右邊時，相位要對齊的是尾端，不是開頭
    int best = nominal; double bd = 1e18;
    const int n = axis == 0 ? sub.rows : sub.cols;
    for (int s = std::max(1, nominal - 3); s <= nominal + 3; ++s) {
        if (n < s + L) continue;
        const int a0 = from_end ? n - L : 0, b0 = from_end ? n - L - s : s;
        cv::Mat a = axis == 0 ? sub.rowRange(a0, a0 + L) : sub.colRange(a0, a0 + L);
        cv::Mat b = axis == 0 ? sub.rowRange(b0, b0 + L) : sub.colRange(b0, b0 + L);
        const double d = cv::norm(a, b, cv::NORM_L1) / (double)a.total();
        if (d < bd) { bd = d; best = s; }
    }
    return best;
}

// 補邊（ZoneConfig::edge_fill）：只補「zone 碰到影像邊」的那幾邊（slice 接縫、CCD 左右——那裡外面其實還是 pattern，
// 只是這一張沒拍到）；zone 在影像內部的邊 = 晶片真正的邊（外面是外圍），不補，維持死區、交 IOI 給 AI。
// 實測 T550：晶片邊補了 → 1,845 顆假亮點（邊緣格子與內部 pattern 不同）；CCD 左右補了 → 0。
// 補的值 = 往內平移 shift 的像素（≈ 3 pitch，自動對齊）；先補左右（中段列），再補上下（含左右 → 四角也有值）。
struct Pad { int l = 0, r = 0, t = 0, b = 0; };
// 計時（CFAOI_PROF=1）：每張 process_image 印各段 ms；未設時只多一次 bool 判斷。
struct ProfAcc { double pad=0, s1gpu=0, s1cpu=0, mos=0, vgpu=0, vcpu=0, unpad=0, post=0, bs=0, ppad=0, up=0, det=0, sel=0; long cand=0, s1n=0; int zones=0; std::string shifts; };
static ProfAcc g_prof;
static const bool g_prof_on = std::getenv("CFAOI_PROF") != nullptr;
static inline double prof_ms(std::chrono::steady_clock::time_point a) {
    return std::chrono::duration<double, std::milli>(std::chrono::steady_clock::now() - a).count(); }

// dst != nullptr：直接寫進呼叫端的連續緩衝（大小須為 (H+t+b)×(W+l+r)，例如 GPU 上傳暫存區），省一次配置與複製。
cv::Mat periodic_pad(const cv::Mat& sub, const Pad& p, int sl, int sr, int st, int sb, uint8_t* dst = nullptr) {
    const int W = sub.cols, H = sub.rows;
    if ((p.l && (sl < p.l || W < sl)) || (p.r && (sr < p.r || W < sr)) ||
        (p.t && (st < p.t || H < st)) || (p.b && (sb < p.b || H < sb))) return cv::Mat();
    cv::Mat out = dst ? cv::Mat(H + p.t + p.b, W + p.l + p.r, CV_8UC1, dst) : cv::Mat(H + p.t + p.b, W + p.l + p.r, CV_8UC1);
    // 各列互不相依（左右補只讀本列；上下補的來源列 i+st ≥ p.t、p.t+H+i−sb < p.t+H 都在原影像區）→ 分段並行，結果不變
    cv::parallel_for_(cv::Range(0, H), [&](const cv::Range& rg) {
        for (int k = rg.start; k < rg.end; ++k) {
            const int r = p.t + k;
            uint8_t* row = out.ptr<uint8_t>(r);
            std::memcpy(row + p.l, sub.ptr<uint8_t>(k), W);
            for (int j = p.l - 1; j >= 0; --j) row[j] = row[j + sl];                          // 左：往內（右）平移
            for (int j = 0; j < p.r; ++j) row[p.l + W + j] = row[p.l + W + j - sr];          // 右：往內（左）
        }
    });
    for (int i = p.t - 1; i >= 0; --i) out.row(i + st).copyTo(out.row(i));                // 上：往內（下）
    for (int i = 0; i < p.b; ++i) out.row(p.t + H + i - sb).copyTo(out.row(p.t + H + i)); // 下：往內（上）
    return out;
}

// 補邊後的偵測結果 → 原 zone 座標：扣掉補邊、丟掉中心落在補邊區的缺陷；
// 補過的邊再留 guard 列/欄不報（實測 T550：slice 換張處前 1–2 列有相位跳動 → 單點假暗點，例 #18、#24 第 1 列）。
void unpad_result(DetectionResult& dr, const Pad& p, int guard, int W, int H) {
    const int x0 = p.l ? guard : 0, x1 = W - (p.r ? guard : 0);
    const int y0 = p.t ? guard : 0, y1 = H - (p.b ? guard : 0);
    std::vector<DefectInfo> keep;
    keep.reserve(dr.defects.size());
    for (auto d : dr.defects) {
        d.center_x -= p.l; d.center_y -= p.t;
        if (d.center_x < x0 || d.center_y < y0 || d.center_x >= x1 || d.center_y >= y1) continue;
        d.min_x = std::clamp(d.min_x - p.l, 0, W - 1); d.max_x = std::clamp(d.max_x - p.l, 0, W - 1);
        d.min_y = std::clamp(d.min_y - p.t, 0, H - 1); d.max_y = std::clamp(d.max_y - p.t, 0, H - 1);
        keep.push_back(d);
    }
    dr.defects.swap(keep);
    dr.num_defects = (int)dr.defects.size();
    dr.image_width = W;
    dr.image_height = H;
}

// 比對兩次 process_frame 結果是否 bit-exact。一致回傳空字串；否則回傳第一個差異點描述。
std::string first_determinism_diff(const DetectionResult& a, const DetectionResult& b) {
    if (a.num_defects != b.num_defects)
        return "缺陷數不同: run1=" + std::to_string(a.num_defects) +
               " run2=" + std::to_string(b.num_defects);
    for (size_t i = 0; i < a.defects.size(); ++i) {
        const auto& d1 = a.defects[i];
        const auto& d2 = b.defects[i];
        auto neq = [&](const char* f, double v1, double v2) {
            return std::string("defect[") + std::to_string(i) + "]." + f +
                   ": run1=" + std::to_string(v1) + " run2=" + std::to_string(v2);
        };
        if (d1.center_x != d2.center_x) return neq("center_x", d1.center_x, d2.center_x);
        if (d1.center_y != d2.center_y) return neq("center_y", d1.center_y, d2.center_y);
        if (d1.size     != d2.size)     return neq("size", d1.size, d2.size);
        if (d1.is_bright!= d2.is_bright)return neq("is_bright", d1.is_bright, d2.is_bright);
        if (d1.min_x != d2.min_x) return neq("min_x", d1.min_x, d2.min_x);
        if (d1.max_x != d2.max_x) return neq("max_x", d1.max_x, d2.max_x);
        if (d1.min_y != d2.min_y) return neq("min_y", d1.min_y, d2.min_y);
        if (d1.max_y != d2.max_y) return neq("max_y", d1.max_y, d2.max_y);
        if (d1.avg_brightness != d2.avg_brightness)
            return neq("avg_brightness", d1.avg_brightness, d2.avg_brightness);
    }
    return "";
}

// 行車紀錄：defect_flood 判定（「結果錯但不 crash」盲區的爆量半邊）。
// ⚠ 必須用 GPU **過濾前**計數（apply_blob 可把 10000 洗成幾十顆，訊號會被 Blob 過濾遮蔽）
// → 由 process_image 於 apply_blob 之前累計，迴圈結束後呼叫本函式。
// 任一 zone 觸頂 GPU cap（MAX_DEFECTS=10000，不變式 6；觸頂結果非 bit-exact、大概率
// Pitch 設錯/守門誤路由）或全 panel 過濾前總數 ≥ cap → 記 incident，自動把最近 64 張
// 現場（含正常張缺陷數基線 + 本幀完整 zone 參數）落地。節流由 recorder 統一處理。
// [手冊 ch6] defect_flood 動畫＋破案卡：訊號取「過濾前」計數的原因見 P2
constexpr int kDefectCap = 10000;   // = GPU MAX_DEFECTS（不變式 6）
// 爆點門檻預設（配方/CLI 未設 MaxDefectCountPass 時，連續爆點停算用）。與 Control 配方預設一致。
constexpr int kFloodThresholdDefault = 1000;

// systemd watchdog 健康（商業化階段 3）：8200 命令迴圈 + 檢測主迴圈。
//   - 8200 單一命令 >120s（LOAD_RECIPE/REVIEW 都是秒級）或 accept 迴圈退出
//   - 單張影像處理 >60s（正常 ~9ms；overlay 已改背景寫）= GPU/存檔卡死
// 等 Grab 連線、斷線後等下一條、佇列空等影像都不算 —— 那是正常閒置。
static std::string ip_health(const ControlServer& srv, const std::atomic<int64_t>& frame_since_ms) {
    std::string why = srv.liveness().check("IP 8200", 120000);
    if (!why.empty()) return why;
    const int64_t t = frame_since_ms.load();
    if (t != 0 && sdwd::now_ms() - t > 60000)
        return "單張影像處理已超過 " + std::to_string((sdwd::now_ms() - t) / 1000) + " 秒（GPU/存檔卡住？）";
    return "";
}
void record_defect_flood(const std::string& panel_id, int zone_capped,
                         int zone_defects, long pre_filter_total) {
    std::string detail = "缺陷爆量 panel=" + panel_id +
        " GPU過濾前total=" + std::to_string(pre_filter_total);
    if (zone_capped >= 0)
        detail += " zone" + std::to_string(zone_capped) + "=" +
                  std::to_string(zone_defects) + "(觸頂cap，結果已非bit-exact)";
    detail += "；第一懷疑：Pitch 設錯（不變式14）或演算法模式/閾值域錯配";
    FR_RECORD_INCIDENT("defect_flood", detail);
}

// 玻璃前緣/尾緣健檢（Align Fail 警告 + 傳送片檢查；docs plan「37 CCD 觸發設計」）。
// 純 CPU、在 GPU 計時區外呼叫；INI [EdgeCheck] enabled=0（預設）→ 直接 return，行為不變。
// counters 供 GET_STATUS 監控（control server 執行緒讀 → atomic）。
struct EdgeCheckCounters {
    std::atomic<long>   align_fail{0};
    std::atomic<long>   transport_warn{0};
    std::atomic<double> last_drift_pct{0.0};
};

void apply_edge_check(const EdgeCheckConfig& cfg, const cv::Mat& gray,
                      InspectionResult& res, EdgeCheckCounters& ctr) {
    if (!cfg.enabled) return;
    res.edge = EdgeCheck::run(gray.data, gray.cols, gray.rows, cfg);
    res.edge_drift_warn_pct = cfg.drift_warn_pct;
    const std::string sum = EdgeCheck::summary(res.edge, cfg);
    const bool align_ok = res.edge.align_ok();
    const bool transport_ok = res.edge.transport_ok(cfg.drift_warn_pct);
    if (!align_ok) {
        ctr.align_fail.fetch_add(1, std::memory_order_relaxed);
        std::cout << "[EdgeCheck] ⚠ Align Fail panel=" << res.panel_id << " " << sum << "\n";
        FR_RECORD_INCIDENT("align_fail",
            "玻璃前緣檢查失敗 panel=" + res.panel_id + "：" + sum +
            "；疑：進片sensor→取像延遲漂移超窗 / sensor未觸發 / 前緣不在第一張");
    }
    if (!transport_ok) {
        ctr.transport_warn.fetch_add(1, std::memory_order_relaxed);
        std::cout << "[EdgeCheck] ⚠ 傳送異常 panel=" << res.panel_id << " " << sum << "\n";
        FR_RECORD_INCIDENT("transport_anomaly",
            "玻璃尾緣/速度檢查失敗 panel=" + res.panel_id + "：" + sum +
            "；疑：片未走完 / 傳送速度漂移 / 取像張數不足");
    }
    if (res.edge.leading_found && res.edge.tail_found && res.edge.expected_lines > 0)
        ctr.last_drift_pct.store(res.edge.drift_pct, std::memory_order_relaxed);
    if (align_ok && transport_ok)
        std::cout << "[EdgeCheck] ✓ panel=" << res.panel_id << " " << sum << "\n";
}

// 逐 slice 模式（rdma-process，totalSlice>1）：slice0 找前緣、末 slice 找尾緣，中間 slice 零成本。
// per-cam 前緣行號存 state（single-consumer 主迴圈，無鎖）；37 台的 slice0 前緣 log 即啟動 skew 實測。
void apply_edge_check_slice(const EdgeCheckConfig& cfg, const cv::Mat& gray,
                            const FrameHeader& hdr, InspectionResult& res,
                            EdgeCheckCounters& ctr,
                            std::map<uint16_t, long>& leading_state) {
    if (!cfg.enabled) return;
    const uint16_t cam = hdr.camId;

    if (hdr.sliceIndex == 0) {
        leading_state.erase(cam);   // 新 panel：清舊狀態
        const int lead = EdgeCheck::find_leading(gray.data, gray.cols, gray.rows, cfg);
        res.edge.checked = true;
        res.edge.leading_found = (lead >= 0);
        res.edge.leading_line  = lead;
        if (lead >= 0 && cfg.expected_leading_line >= 0)
            res.edge.leading_in_range =
                std::abs(lead - cfg.expected_leading_line) <= cfg.leading_tolerance;
        else if (lead < 0)
            res.edge.leading_in_range = false;
        res.edge_drift_warn_pct = cfg.drift_warn_pct;

        if (!res.edge.align_ok()) {
            ctr.align_fail.fetch_add(1, std::memory_order_relaxed);
            std::cout << "[EdgeCheck] ⚠ Align Fail cam" << cam << " slice0 前緣="
                      << (lead >= 0 ? std::to_string(lead) : std::string("未找到")) << "\n";
            FR_RECORD_INCIDENT("align_fail",
                "玻璃前緣不在第一張 cam=" + std::to_string(cam) +
                " panel=" + res.panel_id + " leading=" + std::to_string(lead) +
                "；疑：觸發延遲漂移超窗 / sensor 未觸發");
        } else {
            leading_state[cam] = lead;
            std::cout << "[EdgeCheck] cam" << cam << " slice0 前緣=" << lead
                      << "（37 台此行號 spread = 啟動 skew 實測）\n";
        }
    }

    if (hdr.totalSlice > 1 && hdr.sliceIndex == hdr.totalSlice - 1) {
        const int tail_local = EdgeCheck::find_tail(gray.data, gray.cols, gray.rows, cfg);
        res.edge.checked = true;
        res.edge_drift_warn_pct = cfg.drift_warn_pct;
        res.edge.tail_found = (tail_local >= 0);
        auto it = leading_state.find(cam);
        if (tail_local >= 0) {
            const long tail_global = (long)hdr.sliceIndex * gray.rows + tail_local;
            res.edge.tail_line = (int)tail_global;
            if (it != leading_state.end()) {
                res.edge.leading_found = true;
                res.edge.leading_line  = (int)it->second;
                res.edge.measured_lines = tail_global - it->second;
                res.edge.expected_lines = cfg.expected_panel_lines;
                if (cfg.expected_panel_lines > 0)
                    res.edge.drift_pct = 100.0 *
                        ((double)res.edge.measured_lines - (double)cfg.expected_panel_lines)
                        / (double)cfg.expected_panel_lines;
            }
        }
        const bool tok = res.edge.transport_ok(cfg.drift_warn_pct);
        if (!tok) {
            ctr.transport_warn.fetch_add(1, std::memory_order_relaxed);
            std::cout << "[EdgeCheck] ⚠ 傳送異常 cam" << cam << " "
                      << EdgeCheck::summary(res.edge, cfg) << "\n";
            FR_RECORD_INCIDENT("transport_anomaly",
                "玻璃尾緣/速度檢查失敗 cam=" + std::to_string(cam) +
                " panel=" + res.panel_id + "：" + EdgeCheck::summary(res.edge, cfg) +
                "；疑：片未走完 / 傳送速度漂移 / 張數不足");
        } else {
            std::cout << "[EdgeCheck] ✓ cam" << cam << " "
                      << EdgeCheck::summary(res.edge, cfg) << "\n";
            if (res.edge.expected_lines > 0)
                ctr.last_drift_pct.store(res.edge.drift_pct, std::memory_order_relaxed);
        }
        leading_state.erase(cam);
    }
}

// 逐列亮度正規化（前處理）：線掃每一列是不同時間拍的，光源閃爍 / 換張曝光不穩會讓整列偏亮偏暗
// （實測 T550 IP05 #4 底部幾列亮度 112，正常 pattern 最亮 ≈ 94 → 兩段式在旁邊報出成排假暗點）。
// 每列平均 ÷ 同相位鄰列（±k·pitch_y，k=1..3）平均的中位數 = 該列增益；pitch_y 非整數（18.41）→ 每個 k 的位移
// 在 k·pitch_y ±2 內找與整張列剖面最吻合的整數（同 best_shift 想法）。增益夾在 0.7–1.4（防 pattern 結構被誤校）。
void row_normalize(cv::Mat& img, int pitch_y) {
    const int H = img.rows;
    std::vector<double> rm(H);
    for (int r = 0; r < H; ++r) rm[r] = cv::mean(img.row(r))[0];
    int sh[3];
    for (int k = 1; k <= 3; ++k) {
        int best = k * pitch_y; double bd = 1e18;
        for (int s = k * pitch_y - 2; s <= k * pitch_y + 2; ++s) {
            if (s <= 0 || s >= H) continue;
            double d = 0; for (int r = 0; r + s < H; ++r) d += std::abs(rm[r] - rm[r + s]);
            d /= (H - s);
            if (d < bd) { bd = d; best = s; }
        }
        sh[k - 1] = best;
    }
    std::vector<double> nb;
    for (int r = 0; r < H; ++r) {
        nb.clear();
        for (int k = 0; k < 3; ++k) {
            if (r - sh[k] >= 0) nb.push_back(rm[r - sh[k]]);
            if (r + sh[k] < H) nb.push_back(rm[r + sh[k]]);
        }
        if (nb.size() < 2 || rm[r] <= 1.0) continue;
        std::nth_element(nb.begin(), nb.begin() + nb.size() / 2, nb.end());
        const double g = std::clamp(rm[r] / std::max(1e-3, nb[nb.size() / 2]), 0.7, 1.4);
        if (std::abs(g - 1.0) < 0.01) continue;                      // 1% 以內不動（省時間、保 bit 不變）
        img.row(r).convertTo(img.row(r), CV_8U, 1.0 / g);
    }
}

// 與 GPU blob 統計（kernelFusedFlattenBlobStats + kernelSparseCollectDefects）相同規則的 CPU 版：
// 同極 8 連通；過濾 大小 1..300、長寬比 / 密度；center = Σx / 個數（float）、avg_brightness = Σ灰階 / 個數、
// label = 該 blob 最小像素索引（= GPU CCL 的 root）；依 canonical key 排序。沒有 MAX_DEFECTS / 雜湊上限 → 決定性。
// ── 稀疏 8 連通（同極）：mask 非零像素少時不必整張 connectedComponents（每次要配 W×H×4 bytes 標籤圖、掃全圖兩遍）。
// 依列掃描收集該極像素（列內 x 遞增），以「上一列 / 本列左鄰」union-find 合併；每個連通元件的統計
// （像素數、外接框、Σx、Σy、Σ灰階、最小像素索引）與 connectedComponentsWithStats + 逐像素累加完全相同。
// 回傳 false = 像素太多（> max_px），呼叫端改走整張 CCL（行為與舊版相同）。
struct SparseComp { int count = 0, x0 = 0, y0 = 0, x1 = 0, y1 = 0, first = -1; long long sx = 0, sy = 0, sb = 0; };
// 一次掃描收集兩極像素（mask 幾乎全 0 → 每次看 8 bytes，整段 0 直接跳過）。超過 max_px 回 false。
struct SparsePix { std::vector<int> xs[2], row_start[2]; };   // [0] = 255（亮）、[1] = 128（暗）
static bool sparse_collect(const uint8_t* m, int W, int H, size_t max_px, SparsePix& sp) {
    for (int p = 0; p < 2; ++p) { sp.xs[p].clear(); sp.row_start[p].assign(H + 1, 0); }
    size_t total = 0;
    for (int y = 0; y < H; ++y) {
        sp.row_start[0][y] = (int)sp.xs[0].size(); sp.row_start[1][y] = (int)sp.xs[1].size();
        const uint8_t* r = m + (size_t)y * W;
        int x = 0;
        for (; x + 8 <= W; x += 8) {
            uint64_t w; std::memcpy(&w, r + x, 8);
            if (!w) continue;
            for (int k = 0; k < 8; ++k) {
                const uint8_t b = r[x + k];
                if (b == 255) sp.xs[0].push_back(x + k); else if (b == 128) sp.xs[1].push_back(x + k); else continue;
                if (++total > max_px) return false;
            }
        }
        for (; x < W; ++x) {
            const uint8_t b = r[x];
            if (b == 255) sp.xs[0].push_back(x); else if (b == 128) sp.xs[1].push_back(x); else continue;
            if (++total > max_px) return false;
        }
    }
    sp.row_start[0][H] = (int)sp.xs[0].size(); sp.row_start[1][H] = (int)sp.xs[1].size();
    return true;
}
static void sparse_components(const std::vector<int>& xs, const std::vector<int>& row_start, int W, int H,
                              const cv::Mat* img, std::vector<SparseComp>& comps) {
    const int n = (int)xs.size();
    std::vector<int> par(n);
    for (int i = 0; i < n; ++i) par[i] = i;
    auto find = [&](int a) { while (par[a] != a) { par[a] = par[par[a]]; a = par[a]; } return a; };
    auto unite = [&](int a, int b) { a = find(a); b = find(b); if (a != b) { if (a < b) par[b] = a; else par[a] = b; } };
    for (int y = 0; y < H; ++y) {
        const int b0 = row_start[y], b1 = row_start[y + 1];
        if (b0 == b1) continue;
        for (int i = b0 + 1; i < b1; ++i) if (xs[i] == xs[i - 1] + 1) unite(i, i - 1);   // 本列左鄰
        if (y == 0) continue;
        const int a0 = row_start[y - 1], a1 = row_start[y];
        int j = a0;
        for (int i = b0; i < b1 && j < a1; ++i) {                                        // 上一列 x-1..x+1
            while (j < a1 && xs[j] < xs[i] - 1) ++j;
            for (int k = j; k < a1 && xs[k] <= xs[i] + 1; ++k) unite(i, k);
        }
    }
    std::vector<int> cid(n, -1);
    comps.clear();
    for (int y = 0; y < H; ++y) {
        const uint8_t* ir = img ? img->ptr<uint8_t>(y) : nullptr;
        for (int i = row_start[y]; i < row_start[y + 1]; ++i) {
            const int root = find(i);
            int& c = cid[root];
            if (c < 0) { c = (int)comps.size(); comps.push_back({}); comps.back().first = y * W + xs[i];
                         comps.back().x0 = comps.back().x1 = xs[i]; comps.back().y0 = comps.back().y1 = y; }
            SparseComp& s = comps[c];
            const int x = xs[i];
            ++s.count; s.sx += x; s.sy += y; if (ir) s.sb += ir[x];
            if (x < s.x0) s.x0 = x; if (x > s.x1) s.x1 = x; s.y1 = y;      // 依列遞增掃描：y0 = 第一個像素的列
        }
    }
}
// 稀疏連通 O(非零像素)、整張 CCL O(面積)；兩者輸出相同 → 門檻只影響速度。>25% 才退回整張（爆量張的拼圖投票也走稀疏）
static size_t sparse_max_px(int W, int H) { return std::max<size_t>(200000, (size_t)W * H / 4); }
static const bool g_sparse_off = std::getenv("CFAOI_SPARSE_CCL") && std::string(std::getenv("CFAOI_SPARSE_CCL")) == "0";
static const bool g_sparse_cmp = std::getenv("CFAOI_SPARSE_COMPARE") != nullptr;   // 稀疏 vs 整張 逐筆比對（驗證用）
static const bool g_stage_on = !(std::getenv("CFAOI_STAGE") && std::string(std::getenv("CFAOI_STAGE")) == "0");   // 直接寫 GPU 上傳暫存區
static const bool g_gpu_sparse = !(std::getenv("CFAOI_GPU_SPARSE") && std::string(std::getenv("CFAOI_GPU_SPARSE")) == "0");   // 第一段 GPU 壓縮回傳

static std::vector<DefectInfo> cpu_blobs_dense(const std::vector<uint8_t>& mask, const cv::Mat& img) {
    const int W = img.cols, H = img.rows;
    const cv::Mat m(H, W, CV_8UC1, const_cast<uint8_t*>(mask.data()));
    std::vector<DefectInfo> out;
    for (const int v : {255, 128}) {
        const cv::Mat bin = (m == v);
        cv::Mat lab, st, cen;
        const int n = cv::connectedComponentsWithStats(bin, lab, st, cen, 8, CV_32S);
        for (int k = 1; k < n; ++k) {
            const int count = st.at<int>(k, cv::CC_STAT_AREA);
            if (count < 1 || count > 300) continue;
            const int x0 = st.at<int>(k, cv::CC_STAT_LEFT), y0 = st.at<int>(k, cv::CC_STAT_TOP);
            const int bw = st.at<int>(k, cv::CC_STAT_WIDTH), bh = st.at<int>(k, cv::CC_STAT_HEIGHT);
            const float aspect = bh > 0 ? (float)bw / (float)bh : 999.0f;
            const float density = (float)count / (float)(bw * bh);
            if ((aspect > 5.0f && density < 0.3f) || (aspect < (1.0f / 5.0f) && density < 0.3f) ||
                aspect > 8.0f || aspect < 0.125f) continue;
            long long sx = 0, sy = 0, sb = 0;
            int first = -1;
            for (int y = y0; y < y0 + bh; ++y) {
                const int* lr = lab.ptr<int>(y);
                const uint8_t* ir = img.ptr<uint8_t>(y);
                for (int x = x0; x < x0 + bw; ++x)
                    if (lr[x] == k) {
                        if (first < 0) first = y * W + x;
                        sx += x; sy += y; sb += ir[x];
                    }
            }
            DefectInfo d{};
            d.label = first;
            d.center_x = (float)sx / (float)count;          // GPU：float 累加（整數和 < 2^24 為精確）再除以 count
            d.center_y = (float)sy / (float)count;
            d.size = count;
            d.avg_brightness = (float)sb / (float)count;
            d.min_x = x0; d.max_x = x0 + bw - 1; d.min_y = y0; d.max_y = y0 + bh - 1;
            d.is_bright = v == 255 ? 1 : 0;
            out.push_back(d);
        }
    }
    std::sort(out.begin(), out.end(), [](const DefectInfo& a, const DefectInfo& b) {
        if (a.label != b.label) return a.label < b.label;
        if (a.center_y != b.center_y) return a.center_y < b.center_y;
        if (a.center_x != b.center_x) return a.center_x < b.center_x;
        return a.size < b.size;
    });
    return out;
}

static bool blob_shape_ok(int count, int bw, int bh) {
    if (count < 1 || count > 300) return false;
    const float aspect = bh > 0 ? (float)bw / (float)bh : 999.0f;
    const float density = (float)count / (float)(bw * bh);
    return !((aspect > 5.0f && density < 0.3f) || (aspect < (1.0f / 5.0f) && density < 0.3f) ||
             aspect > 8.0f || aspect < 0.125f);
}
static void sort_canonical(std::vector<DefectInfo>& out) {
    std::sort(out.begin(), out.end(), [](const DefectInfo& a, const DefectInfo& b) {
        if (a.label != b.label) return a.label < b.label;
        if (a.center_y != b.center_y) return a.center_y < b.center_y;
        if (a.center_x != b.center_x) return a.center_x < b.center_x;
        return a.size < b.size;
    });
}
// SparsePix（兩極各自依列存 x）→ 缺陷清單（與 cpu_blobs_dense 同規則、同排序）。
static std::vector<DefectInfo> blobs_from_sparse(const SparsePix& sp, const cv::Mat& img) {
    std::vector<DefectInfo> out;
    std::vector<SparseComp> comps;
    for (const int v : {255, 128}) {
        const int p = v == 255 ? 0 : 1;
        sparse_components(sp.xs[p], sp.row_start[p], img.cols, img.rows, &img, comps);
        for (const auto& c : comps) {
            const int bw = c.x1 - c.x0 + 1, bh = c.y1 - c.y0 + 1;
            if (!blob_shape_ok(c.count, bw, bh)) continue;
            DefectInfo d{};
            d.label = c.first;
            d.center_x = (float)c.sx / (float)c.count;
            d.center_y = (float)c.sy / (float)c.count;
            d.size = c.count;
            d.avg_brightness = (float)c.sb / (float)c.count;
            d.min_x = c.x0; d.max_x = c.x1; d.min_y = c.y0; d.max_y = c.y1;
            d.is_bright = v == 255 ? 1 : 0;
            out.push_back(d);
        }
    }
    sort_canonical(out);
    return out;
}
// GPU 壓縮回傳的清單（線性索引遞增、值 128/255）→ SparsePix（列優先順序天然成立）。
static void sparse_from_list(const std::vector<int>& idx, const std::vector<uint8_t>& val, int W, int H, SparsePix& sp) {
    for (int p = 0; p < 2; ++p) { sp.xs[p].clear(); sp.row_start[p].assign(H + 1, 0); }
    int y = 0;
    for (size_t i = 0; i < idx.size(); ++i) {
        const int yy = idx[i] / W;
        while (y <= yy) { sp.row_start[0][y] = (int)sp.xs[0].size(); sp.row_start[1][y] = (int)sp.xs[1].size(); ++y; }
        sp.xs[val[i] == 255 ? 0 : 1].push_back(idx[i] - yy * W);
    }
    while (y <= H) { sp.row_start[0][y] = (int)sp.xs[0].size(); sp.row_start[1][y] = (int)sp.xs[1].size(); ++y; }
}

// 與 cpu_blobs_dense 輸出逐欄位相同（同規則、同排序）；像素太多時直接回 dense。
std::vector<DefectInfo> cpu_blobs(const std::vector<uint8_t>& mask, const cv::Mat& img) {
    const int W = img.cols, H = img.rows;
    if (g_sparse_off) return cpu_blobs_dense(mask, img);
    std::vector<DefectInfo> out;
    std::vector<SparseComp> comps;
    thread_local SparsePix sp;
    if (!sparse_collect(mask.data(), W, H, sparse_max_px(W, H), sp)) return cpu_blobs_dense(mask, img);
    for (const int v : {255, 128}) {
        const int p = v == 255 ? 0 : 1;
        sparse_components(sp.xs[p], sp.row_start[p], W, H, &img, comps);
        for (const auto& c : comps) {
            const int bw = c.x1 - c.x0 + 1, bh = c.y1 - c.y0 + 1;
            if (!blob_shape_ok(c.count, bw, bh)) continue;
            DefectInfo d{};
            d.label = c.first;
            d.center_x = (float)c.sx / (float)c.count;
            d.center_y = (float)c.sy / (float)c.count;
            d.size = c.count;
            d.avg_brightness = (float)c.sb / (float)c.count;
            d.min_x = c.x0; d.max_x = c.x1; d.min_y = c.y0; d.max_y = c.y1;
            d.is_bright = v == 255 ? 1 : 0;
            out.push_back(d);
        }
    }
    sort_canonical(out);
    if (g_sparse_cmp) {
        const auto ref = cpu_blobs_dense(mask, img);
        bool same = ref.size() == out.size();
        for (size_t i = 0; same && i < out.size(); ++i) {
            const auto &a = out[i], &b = ref[i];
            same = a.label == b.label && a.center_x == b.center_x && a.center_y == b.center_y && a.size == b.size &&
                   a.avg_brightness == b.avg_brightness && a.min_x == b.min_x && a.max_x == b.max_x &&
                   a.min_y == b.min_y && a.max_y == b.max_y && a.is_bright == b.is_bright;
        }
        std::cout << "[SparseCompare] blobs " << (same ? "same" : "DIFF") << " sparse=" << out.size() << " dense=" << ref.size() << "\n";
    }
    return out;
}

// 兩段式第一段：GPU 只做偵測（mask），連通統計一律在 CPU（cpu_blobs，同規則、無上限、無雜湊碰撞）。
// 為何不用 GPU blob 統計：第一段放鬆門檻時每 zone 上千～上萬候選——
//   ① 撞 MAX_DEFECTS(10000) 時留下哪些取決於執行緒競爭（spark-03：TGT_PS slice 8–15 --verify-deterministic 失敗）；
//   ② 沒撞上限也會穩定漏：label % 65536 雜湊碰撞把兩個 blob 的統計併成一筆，併後超過大小/形狀過濾就整筆消失
//      （2026-12-04 spark-03 CFAOI_STAGE1_COMPARE：IP03 150 zone 中 137 相同、13 個 GPU 少於 CPU，最多少 501 / 5631）。
// 正式 rdma-process（非兩段式、每張個位數缺陷）碰撞機率極低，維持 GPU。
// 環境變數 CFAOI_STAGE1_COMPARE=1：另算 GPU 版並印出比對（驗證用）。
// gpu：常駐服務傳 GPU 鎖進來 → 只在 GPU 運算時佔鎖，CPU 連通統計在鎖外（其他台的請求可同時用 GPU）。
DetectionResult stage1_detect(GpuPipeline& pipe, const cv::Mat& img, const ZoneConfig& zc,
                              std::recursive_mutex* gpu = nullptr) {
    static const bool compare = std::getenv("CFAOI_STAGE1_COMPARE") != nullptr;
    std::unique_lock<std::recursive_mutex> g;
    if (gpu) g = std::unique_lock<std::recursive_mutex>(*gpu);
    if (zc.enable_lsc || zc.col_flat == 1) return pipe.process_frame(img.data, img.cols, img.rows, zc);   // LSC / 逐欄平場改 GPU 端影像 → CPU 統計對不上
    DetectionResult dr;
    if (compare) dr = pipe.process_frame(img.data, img.cols, img.rows, zc);
    std::vector<uint8_t> mask;
    std::vector<int> sp_idx;
    std::vector<uint8_t> sp_val;
    bool dense = true;
    auto _p0 = std::chrono::steady_clock::now();
    const double ms = (g_gpu_sparse && !g_sparse_off)
        ? pipe.detect_sparse(img.data, img.cols, img.rows, zc, sparse_max_px(img.cols, img.rows), sp_idx, sp_val, mask, dense)
        : pipe.detect_mask(img.data, img.cols, img.rows, zc, mask);
    if (g_prof_on) { g_prof.s1gpu += prof_ms(_p0); const auto t = pipe.last_timing(); g_prof.up += t.upload; g_prof.det += t.detect; g_prof.sel += t.select; }
    if (g.owns_lock()) g.unlock();
    auto _p1 = std::chrono::steady_clock::now();
    std::vector<DefectInfo> cpu;
    if (dense) cpu = cpu_blobs(mask, img);                                  // 整張 mask（含爆量退回）
    else { thread_local SparsePix sp; sparse_from_list(sp_idx, sp_val, img.cols, img.rows, sp); cpu = blobs_from_sparse(sp, img); }
    if (g_prof_on) { g_prof.s1cpu += prof_ms(_p1); g_prof.s1n += (long)cpu.size(); }
    if (g_sparse_cmp && !dense) {                                           // GPU 壓縮 vs 整張 mask 整張 CCL
        std::vector<uint8_t> m2;
        if (gpu) g = std::unique_lock<std::recursive_mutex>(*gpu);
        pipe.detect_mask(img.data, img.cols, img.rows, zc, m2);
        if (g.owns_lock()) g.unlock();
        const auto ref = cpu_blobs_dense(m2, img);
        bool same = ref.size() == cpu.size();
        for (size_t i = 0; same && i < cpu.size(); ++i) {
            const auto &a = cpu[i], &b = ref[i];
            same = a.label == b.label && a.center_x == b.center_x && a.center_y == b.center_y && a.size == b.size &&
                   a.avg_brightness == b.avg_brightness && a.min_x == b.min_x && a.max_x == b.max_x &&
                   a.min_y == b.min_y && a.max_y == b.max_y && a.is_bright == b.is_bright;
        }
        std::cout << "[SparseCompare] gpu-list " << (same ? "same" : "DIFF") << " list=" << cpu.size() << " dense=" << ref.size() << "\n";
    }
    if (compare) {
        bool same = cpu.size() == dr.defects.size();
        for (size_t i = 0; same && i < cpu.size(); ++i) {
            const auto &a = cpu[i], &b = dr.defects[i];
            same = a.label == b.label && a.center_x == b.center_x && a.center_y == b.center_y && a.size == b.size &&
                   a.avg_brightness == b.avg_brightness && a.min_x == b.min_x && a.max_x == b.max_x &&
                   a.min_y == b.min_y && a.max_y == b.max_y && a.is_bright == b.is_bright;
        }
        std::cout << "[Stage1Compare] " << zc.panel_id << " " << (same ? "same" : "DIFF") << " gpu=" << dr.defects.size()
                  << " cpu=" << cpu.size() << "\n";
    }
    DetectionResult r;
    r.panel_id = zc.panel_id; r.image_width = img.cols; r.image_height = img.rows;
    r.process_time_ms = ms;
    r.defects = std::move(cpu);
    r.num_defects = (int)r.defects.size();
    for (const auto& d : r.defects) (d.is_bright ? r.num_bright : r.num_dark)++;
    r.pass = r.num_defects == 0;
    return r;
}

// 兩段式第二段的判定（CPU，決定性）。mask = 候選拼圖的投票結果（0 / 128 暗 / 255 亮，GPU detect_mask）。
// 規則與原本 GPU 路徑相同：同極 8 連通成 blob；blob 過濾同 kernelSparseCollectDefects（大小 1..300、長寬比 / 密度）；
// 任一通過的 blob，其外接框內任一點落在某候選格子核心 ±c、且同極 → 該候選保留。
// 為何不用 GPU blob 統計：拼圖在門檻鬆時 blob 可上萬，超過 MAX_DEFECTS(10000) / MAX_UNIQUE_LABELS(65536)
// 或 label 雜湊碰撞時，留下哪些取決於執行緒競爭 → 同一輸入兩次結果不同（2026-12-04 spark-03 實測 5 vs 3 顆）。
static std::vector<char> cascade_vote_ok_dense(const std::vector<uint8_t>& mask, int W, int H, const std::vector<DefectInfo>& cand,
                                  int pw, int ph, int cols, int c) {
    std::vector<char> ok(cand.size(), 0);
    const cv::Mat m(H, W, CV_8UC1, const_cast<uint8_t*>(mask.data()));
    for (const int v : {255, 128}) {
        const cv::Mat bin = (m == v);
        cv::Mat lab, st, cen;
        const int n = cv::connectedComponentsWithStats(bin, lab, st, cen, 8, CV_32S);
        const int is_b = v == 255 ? 1 : 0;
        for (int k = 1; k < n; ++k) {
            const int count = st.at<int>(k, cv::CC_STAT_AREA);
            if (count < 1 || count > 300) continue;
            const int x0 = st.at<int>(k, cv::CC_STAT_LEFT), y0 = st.at<int>(k, cv::CC_STAT_TOP);
            const int bw = st.at<int>(k, cv::CC_STAT_WIDTH), bh = st.at<int>(k, cv::CC_STAT_HEIGHT);
            const float aspect = bh > 0 ? (float)bw / (float)bh : 999.0f;
            const float density = (float)count / (float)(bw * bh);
            if ((aspect > 5.0f && density < 0.3f) || (aspect < (1.0f / 5.0f) && density < 0.3f) ||
                aspect > 8.0f || aspect < 0.125f) continue;
            for (int yy = y0; yy < y0 + bh; ++yy)
                for (int xx = x0; xx < x0 + bw; ++xx) {
                    const int col = xx / pw, row = yy / ph;
                    const size_t i = (size_t)row * cols + col;
                    if (col >= cols || i >= cand.size() || cand[i].is_bright != is_b) continue;
                    if (std::abs(xx - (col * pw + pw / 2)) <= c && std::abs(yy - (row * ph + ph / 2)) <= c) ok[i] = 1;
                }
        }
    }
    return ok;
}

// 稀疏版：與 cascade_vote_ok_dense 相同判定（blob 過濾後，外接框內任一點落在同極候選核心 ±c）。
std::vector<char> cascade_vote_ok(const std::vector<uint8_t>& mask, int W, int H, const std::vector<DefectInfo>& cand,
                                  int pw, int ph, int cols, int c) {
    if (g_sparse_off) return cascade_vote_ok_dense(mask, W, H, cand, pw, ph, cols, c);
    std::vector<char> ok(cand.size(), 0);
    std::vector<SparseComp> comps;
    thread_local SparsePix sp;
    if (!sparse_collect(mask.data(), W, H, sparse_max_px(W, H), sp)) return cascade_vote_ok_dense(mask, W, H, cand, pw, ph, cols, c);
    for (const int v : {255, 128}) {
        sparse_components(sp.xs[v == 255 ? 0 : 1], sp.row_start[v == 255 ? 0 : 1], W, H, nullptr, comps);
        const int is_b = v == 255 ? 1 : 0;
        for (const auto& s : comps) {
            const int x0 = s.x0, y0 = s.y0, bw = s.x1 - s.x0 + 1, bh = s.y1 - s.y0 + 1;
            if (!blob_shape_ok(s.count, bw, bh)) continue;
            for (int yy = y0; yy < y0 + bh; ++yy)
                for (int xx = x0; xx < x0 + bw; ++xx) {
                    const int col = xx / pw, row = yy / ph;
                    const size_t i = (size_t)row * cols + col;
                    if (col >= cols || i >= cand.size() || cand[i].is_bright != is_b) continue;
                    if (std::abs(xx - (col * pw + pw / 2)) <= c && std::abs(yy - (row * ph + ph / 2)) <= c) ok[i] = 1;
                }
        }
    }
    if (g_sparse_cmp) {
        const auto ref = cascade_vote_ok_dense(mask, W, H, cand, pw, ph, cols, c);
        std::cout << "[SparseCompare] vote " << (ref == ok ? "same" : "DIFF") << " n=" << ok.size() << "\n";
    }
    return ok;
}

// 兩段式第二段：dr 內「要確認」的那一極（亮 and/or 暗）的缺陷 = 第一段 DIV 用放鬆門檻抓的候選
// → 每顆切 (2·(mx+c)) × (2·(my+c)) 小塊拼成拼圖 → DIV 投票（mode 2）跑一次 → 拼圖裡核心 ±c 內有同極票的候選才留下。
// 不確認的那一極原樣保留。小塊邊界 = 投票 kernel 死區（pitch×PitchTime + search + 1）+ 3×3 SAD 多 1。
// bth / dth ≤ 0 表示該極不確認。回傳第二段花的時間（host 端到端，含 GPU）。
size_t at_stage1_max();   // 第一段每 zone 候選上限（CFAOI_STAGE1_MAX，預設 20000），定義見下方自動調參段

// flooded（可 nullptr）：第一段候選 > at_stage1_max() → 不建拼圖、不投票，候選原樣留在 dr（未確認），
// *flooded = true，由 process_image 截到 kDefectCap 並判該 zone 爆量（defect_flood → 連續爆點停算）。
// 2026-12-04 IP21 異常影像：每張 11–43 萬候選 → 拼圖數百萬列，1.5–4.7 s/張，投票 kernel grid.y 超限 →
// CUDA invalid argument（cuda_kernels.cu launchDivVotingKernel）→ 服務崩潰。
double cascade_verify(GpuPipeline& pipe, DetectionResult& dr, const cv::Mat& img, const ZoneConfig& zc,
                      float bth, float dth, bool* flooded = nullptr) {
    auto t0 = std::chrono::steady_clock::now();
    std::vector<DefectInfo> keep, cand;
    for (const auto& d : dr.defects)
        ((d.is_bright ? bth > 0 : dth > 0) ? cand : keep).push_back(d);
    if (cand.empty()) return 0.0;
    if (g_prof_on) g_prof.cand += (long)cand.size();
    if (cand.size() > at_stage1_max()) {
        if (flooded) *flooded = true;
        return std::chrono::duration<double, std::milli>(std::chrono::steady_clock::now() - t0).count();
    }
    auto _pm = std::chrono::steady_clock::now();
    const int c = 6;
    const int mx = zc.pitch_x * g_cascade_pt + zc.search_range_x + 2, my = zc.pitch_y * g_cascade_pt + zc.search_range_y + 2;
    const int pw = 2 * (mx + c), ph = 2 * (my + c);
    const int MW = 2048, cols = MW / pw, rows = ((int)cand.size() + cols - 1) / cols;
    ZoneConfig z2 = zc;
    z2.algo_mode = 2; z2.pitch_times = g_cascade_pt; z2.choose_amount = g_cascade_choose;
    z2.enable_multiscale = 0; z2.preproc_remap = false; z2.smooth_times2 = 0;
    z2.BTH = bth > 0 ? bth : 9.0f; z2.DTH = dth > 0 ? dth : 0.01f;
    // 投票 kernel 的 grid.y = ceil(高 / block_dim_y) 上限 65535 → 拼圖分批（整列小塊為單位，kernel 本體不動）。
    // 每塊核心 ±c 的取樣不出本塊（mx ≤ pw/2 − c），分批只在原本會超限（= 原本必崩）時才發生 → 能跑的情況結果不變。
    const int max_h = 65535 * std::max(1, zc.block_dim_y);
    const int rows_per = std::max(1, std::min(rows, max_h / ph));
    if (g_prof_on) g_prof.mos += prof_ms(_pm);
    double vote_ms = 0.0;
    std::vector<char> ok(cand.size(), 0);
    for (int r0 = 0; r0 < rows; r0 += rows_per) {
        _pm = std::chrono::steady_clock::now();
        const size_t i0 = (size_t)r0 * cols, i1 = std::min(cand.size(), (size_t)(r0 + rows_per) * cols);
        const std::vector<DefectInfo> bc(cand.begin() + i0, cand.begin() + i1);
        const int brows = ((int)bc.size() + cols - 1) / cols;
        cv::Mat mosaic = cv::Mat::zeros(brows * ph, MW, CV_8UC1);
        for (size_t i = 0; i < bc.size(); ++i) {
            const int cx = (int)std::lround(bc[i].center_x), cy = (int)std::lround(bc[i].center_y);
            const cv::Rect src(cx - pw / 2, cy - ph / 2, pw, ph), clip = src & cv::Rect(0, 0, img.cols, img.rows);
            if (clip.empty()) continue;
            const cv::Rect dst((int)(i % cols) * pw + (clip.x - src.x), (int)(i / cols) * ph + (clip.y - src.y), clip.width, clip.height);
            img(clip).copyTo(mosaic(dst));
        }
        z2.width = mosaic.cols; z2.height = mosaic.rows;
        std::vector<uint8_t> vmask;
        if (g_prof_on) g_prof.mos += prof_ms(_pm);
        auto _pv = std::chrono::steady_clock::now();
        vote_ms += pipe.detect_mask(mosaic.data, mosaic.cols, mosaic.rows, z2, vmask);
        if (g_prof_on) g_prof.vgpu += prof_ms(_pv);
        auto _pc = std::chrono::steady_clock::now();
        const std::vector<char> bok = cascade_vote_ok(vmask, mosaic.cols, mosaic.rows, bc, pw, ph, cols, c);
        if (g_prof_on) g_prof.vcpu += prof_ms(_pc);
        std::copy(bok.begin(), bok.end(), ok.begin() + i0);
    }
    for (size_t i = 0; i < cand.size(); ++i) if (ok[i]) keep.push_back(cand[i]);
    dr.defects.swap(keep);
    dr.num_defects = (int)dr.defects.size();
    const double host_ms = std::chrono::duration<double, std::milli>(std::chrono::steady_clock::now() - t0).count();
    return std::max(host_ms, vote_ms);
}

// [手冊 p4][手冊 r1] R1.4 步8：verify→blob→Rule→截斷 的順序是鐵律（詳見導師卡）
// 對一張影像跑所有 zone，回傳聚合結果。
// verify=true 時每個 zone 跑兩次比對 bit-exact，不一致則把 verify_failed 設 true 並印第一個差異。
// saving_cfg.max_defect_count_pass >= 0 時：累計缺陷超過上限後停止後續 zone（整數比較，zone 完成後才 break）。
InspectionResult process_image(GpuPipeline& pipe, const std::vector<ZoneConfig>& zones,
                               const cv::Mat& gray, const std::string& panel_id,
                               bool verify, bool& verify_failed,
                               const RecipeSavingConfig& saving_cfg = {},
                               const OpticalParams& optical = {},
                               int slice_index = 0) {
    InspectionResult agg;
    if (g_prof_on) g_prof = ProfAcc{};
    auto _ptot = std::chrono::steady_clock::now();
    agg.panel_id = panel_id;
    agg.image_width = gray.cols;
    agg.image_height = gray.rows;
    agg.ai_used = pipe.ai_enabled();   // 有效 AI 狀態（停用時缺陷標待人工複核）
    agg.opt_res_x = optical.opt_res_x;
    agg.opt_res_y = optical.opt_res_y;
    agg.ccd_index = optical.ccd_index;
    if (!zones.empty()) agg.recipe_name = zones.front().recipe_name;

    int total_defects_so_far = 0;
    int  flood_zone = -1, flood_zone_n = 0;   // defect_flood：GPU 過濾前訊號
    long pre_filter_total = 0;
    const long y_off = recipe_is_panel_coords(zones, gray.rows) ? (long)slice_index * gray.rows : 0;
    {   // 預先配到「整張 + 最大補邊」→ 同一張內 zone 尺寸變化不再觸發 GPU 重配（首張 / 換配方的尖峰）
        static thread_local long reserved = 0;
        int mpx = 0, mpy = 0;
        for (const auto& z : zones) { mpx = std::max(mpx, 2 * z.pitch_x + z.fast_search_range); mpy = std::max(mpy, 2 * z.pitch_y + z.fast_search_range); }
        const long need = (long)(gray.cols + 2 * mpx) * (gray.rows + 2 * mpy);
        if (need > reserved) { pipe.reserve(gray.cols + 2 * mpx, gray.rows + 2 * mpy); reserved = need; }
    }
    for (const auto& z : zones) {
        cv::Rect r = zone_rect(z, gray.cols, gray.rows, y_off);
        if (r.empty()) continue;                           // panel 座標：此 zone 不在本張
        // RowStat：子圖左右各外擴 3 個週期多一點（夾在影像內）給同列鄰點取樣；只有原 zone 的欄會輸出缺陷。
        // 動態 ROI（RowStatEdge，預設開）：外擴 6 個週期——晶片邊外的空白區只能往外取鄰點（1–6 個週期）。
        // 之後 r 一律當「子圖在影像的位置」用（座標位移），所以直接改 r。
        int rs_act_x0 = -1, rs_act_x1 = -1;
        int rs_sides = 3;
        if (z.algo_mode == 3 && z.rowstat_edge) {
            // 這一側的外面如果被同一份配方的另一個 zone 蓋住（配方分段，同一排、X 相接或重疊）→ 外面是同一片圖樣、
            // 不是晶片邊 → 不用找邊（spark-02：IP08 每張 5 個 zone、9 側都找要多 5.6 ms，其中 8 側是分段）。
            bool seg_l = false, seg_r = false;
            for (const auto& q : zones) {
                if (&q == &z) continue;
                const cv::Rect o = zone_rect(q, gray.cols, gray.rows, y_off);
                if (o.empty()) continue;
                const int ov = std::min(r.y + r.height, o.y + o.height) - std::max(r.y, o.y);
                if (ov * 2 < r.height) continue;                 // Y 方向重疊不到一半：不是同一排
                if (o.x < r.x && o.x + o.width >= r.x) seg_l = true;
                if (o.x <= r.x + r.width && o.x + o.width > r.x + r.width) seg_r = true;
            }
            rs_sides = (seg_l ? 0 : 1) | (seg_r ? 0 : 2);
        }
        if (z.algo_mode == 3) {
            // 取樣相位否決要取到左右 8 個週期（同相位的那一格最遠是第 8 格）
            const int m = (z.rowstat_veto ? 8 : (z.rowstat_edge ? 6 : 3)) * (z.pitch_x + 1) + 8;
            const int nx0 = std::max(0, r.x - m), nx1 = std::min(gray.cols, r.x + r.width + m);
            rs_act_x0 = r.x - nx0;
            rs_act_x1 = rs_act_x0 + r.width;
            r.x = nx0;
            r.width = nx1 - nx0;
        }
        cv::Mat sub = gray(r);
        // 不連續的 zone（非全寬）先不複製：補邊會產生新的連續影像；沒補邊時才在下方複製（GPU 上傳需要連續）。
        cv::Mat sub_cont = g_row_norm ? sub.clone() : sub;   // 正規化要改像素 → 複製
        if (g_row_norm) row_normalize(sub_cont, z.pitch_y);

        // 補邊：死區寬 = kernel margin（2×pitch + search），平移 3 pitch（見 periodic_pad）
        // 舊版邊界比對（--edge-mode 1 / 配方 EdgeMode）：投票模式在 kernel 內比到 zone 邊 → 不補邊；
        // DIV（mode0，Demo kernel 不能改）→ 四邊都補（含影像內部的晶片邊）。
        const int em = zone_edge_mode(z);
        const bool kernel_edge = (em == 1 || em == 2) && (z.algo_mode == 1 || z.algo_mode == 2);
        const int ef = (kernel_edge || z.algo_mode == 3) ? 0 : (em >= 1 ? 1 : zone_edge_fill(z));   // RowStat 只比同列，不需補邊
        Pad pad;
        const int zw = sub_cont.cols, zh = sub_cont.rows;
        auto _pp = std::chrono::steady_clock::now();
        if (g_prof_on) g_prof.zones++;
        if (ef) {
            const int mx = 2 * z.pitch_x + z.fast_search_range, my = 2 * z.pitch_y + z.fast_search_range;
            Pad want;
            want.l = (r.x == 0 || em >= 1) ? mx : 0;          // 只補碰到影像邊的那幾邊（edge-mode 1 / 2：四邊都補）
            want.r = (r.x + r.width == gray.cols || em >= 1) ? mx : 0;
            want.t = (r.y == 0 || em >= 1) ? my : 0;
            want.b = (r.y + r.height == gray.rows || em >= 1) ? my : 0;
            // 每一邊各自對齊（真實週期非整數 → 開頭與尾端的最佳整數平移可能不同）
            // 4 邊各自獨立（只讀 sub_cont）→ 並行；結果與依序呼叫相同
            // 只算真的要補的邊（沒補的邊 periodic_pad 不會用到它的平移量 → 結果不變）；要算的幾邊並行
            auto _pbs = std::chrono::steady_clock::now();
            const int sl = want.l ? best_shift(sub_cont, 1, false, 3 * z.pitch_x, std::max(mx, 8)) : 0;
            const int sr = want.r ? best_shift(sub_cont, 1, true,  3 * z.pitch_x, std::max(mx, 8)) : 0;
            const int st = want.t ? best_shift(sub_cont, 0, false, 3 * z.pitch_y, std::max(my, 8)) : 0;
            const int sb = want.b ? best_shift(sub_cont, 0, true,  3 * z.pitch_y, std::max(my, 8)) : 0;
            if (g_sparse_cmp) {                                   // 驗證：快速版 vs 舊版 cv::norm 版
                const bool same = (!want.l || sl == best_shift_ref(sub_cont, 1, false, 3 * z.pitch_x, std::max(mx, 8))) &&
                                  (!want.r || sr == best_shift_ref(sub_cont, 1, true,  3 * z.pitch_x, std::max(mx, 8))) &&
                                  (!want.t || st == best_shift_ref(sub_cont, 0, false, 3 * z.pitch_y, std::max(my, 8))) &&
                                  (!want.b || sb == best_shift_ref(sub_cont, 0, true,  3 * z.pitch_y, std::max(my, 8)));
                std::cout << "[SparseCompare] shift " << (same ? "same" : "DIFF") << "\n";
            }
            if (g_prof_on) g_prof.bs += prof_ms(_pbs);
            if (g_prof_on) g_prof.shifts += " z" + std::to_string(z.zone_index) + ":" + std::to_string(sl) + "/" + std::to_string(sr) + "/" + std::to_string(st) + "/" + std::to_string(sb);
            auto _ppd = std::chrono::steady_clock::now();
            // 補邊結果直接寫進 GPU 上傳暫存區（verify 會重跑同一 zone、中途被拼圖覆寫 → verify 時不用暫存區）
            uint8_t* stage = (g_stage_on && !verify) ? pipe.stage_input(zw + want.l + want.r, zh + want.t + want.b) : nullptr;
            cv::Mat padded = periodic_pad(sub_cont, want, sl, sr, st, sb, stage);
            if (g_prof_on) g_prof.ppad += prof_ms(_ppd);
            if (!padded.empty()) { pad = want; sub_cont = padded; }
        }
        if (!sub_cont.isContinuous()) {                     // 非全寬 zone：逐列直接抄進暫存區（省 clone 與上傳時的再複製）
            if (g_stage_on && !verify) {
                uint8_t* stage = pipe.stage_input(sub_cont.cols, sub_cont.rows);
                cv::Mat dst(sub_cont.rows, sub_cont.cols, CV_8UC1, stage);
                // 大的 zone 分 4 段並行抄（純複製，結果相同）。spark-02：TGT_G IP08 第 22 張 5 個 zone 共抄約 40 MB，
                // 單緒 3.4 ms（整張 10.2 ms，其中檢測只有 6.9 ms）。
                if ((size_t)sub_cont.rows * sub_cont.cols >= (size_t)(2u << 20)) {
                    const cv::Mat src = sub_cont;
                    cv::parallel_for_(cv::Range(0, src.rows), [&](const cv::Range& rg) {
                        for (int y = rg.start; y < rg.end; ++y) std::memcpy(dst.ptr(y), src.ptr(y), (size_t)src.cols);
                    }, 4);
                } else sub_cont.copyTo(dst);
                sub_cont = dst;
            } else sub_cont = sub_cont.clone();
        }
        if (g_prof_on) g_prof.pad += prof_ms(_pp);

        ZoneConfig zc = z;  // 帶入實際影像尺寸
        zc.width = sub_cont.cols;
        zc.height = sub_cont.rows;
        zc.panel_id = panel_id;
        zc.edge_mode = kernel_edge ? em : 0;  // 只有投票 kernel 吃（mode0 已用四邊補邊處理）
        zc.origin_x = r.x;                    // RowStat 查週期表用（mode 3 不補邊 → 子圖第 0 欄 = r.x）
        zc.act_x0 = rs_act_x0; zc.act_x1 = rs_act_x1;
        zc.rs_sides = rs_sides;
        if (z.algo_mode == 3) {
            if (const ColCal* cc = col_cal_for(panel_id)) {
                if ((int)cc->a.size() == gray.cols) { zc.colcal_a = cc->a.data(); zc.colcal_b = cc->b.data(); zc.colcal_w = gray.cols; }
            }
        }
        if (g_col_flat_override >= 0) zc.col_flat = g_col_flat_override;
        // 第二段投票門檻（配方 BTH）可以比 t1 低：t1 只決定「誰當候選」，把關的是投票（壓雜訊後亮門檻可到 ≈1.25）
        const float t1b = zone_t1b(z), t1d = zone_t1d(z);            // 配方帶（detect_set）優先，否則 CLI
        const bool cas_b = t1b > 0.0f && z.algo_mode == 0, cas_d = t1d > 0.0f && z.algo_mode == 0;
        const bool cascade = cas_b || cas_d;
        if (cas_b) zc.BTH = t1b;                                     // 第一段：放鬆門檻粗篩
        if (cas_d) zc.DTH = t1d;
        const float vb = cas_b ? z.BTH : 0.0f, vd = cas_d ? z.DTH : 0.0f;   // 第二段投票門檻 = 配方

        DetectionResult dr = cascade ? stage1_detect(pipe, sub_cont, zc)
                                     : pipe.process_frame(sub_cont.data, sub_cont.cols, sub_cont.rows, zc);
        bool s1_flood = false;
        if (cascade) dr.process_time_ms += cascade_verify(pipe, dr, sub_cont, zc, vb, vd, &s1_flood);
        const bool padded = pad.l || pad.r || pad.t || pad.b;
        auto _pu = std::chrono::steady_clock::now();
        if (padded) unpad_result(dr, pad, zone_edge_guard(z), zw, zh);
        if (g_prof_on) g_prof.unpad += prof_ms(_pu);
        if (s1_flood) {
            // 第一段爆量：不投票，候選（未確認）截到 GPU cap → 該 zone 判爆量（≥ 任何 MaxDefectCountPass 門檻 →
            // 連續爆點停算可接手）；defect_flood incident 由下方過濾前訊號記錄。
            const size_t n1 = dr.defects.size();
            if (dr.defects.size() > (size_t)kDefectCap) dr.defects.resize(kDefectCap);
            dr.num_defects = (int)dr.defects.size();
            std::cerr << "[Cascade] ⚠ 第一段候選爆量 panel=" << panel_id << " zone=" << z.zone_index
                      << " 候選=" << n1 << " > 上限 " << at_stage1_max()
                      << " → 不建拼圖、不投票，判爆量（缺陷數記 " << dr.num_defects << "）\n";
        }

        if (verify) {
            DetectionResult dr2 = cascade ? stage1_detect(pipe, sub_cont, zc)
                                          : pipe.process_frame(sub_cont.data, sub_cont.cols, sub_cont.rows, zc);
            bool s1_flood2 = false;
            if (cascade) cascade_verify(pipe, dr2, sub_cont, zc, vb, vd, &s1_flood2);
            if (padded) unpad_result(dr2, pad, zone_edge_guard(z), zw, zh);
            if (s1_flood2) {   // 同上方截斷（兩跑都要同樣處理才可比）
                if (dr2.defects.size() > (size_t)kDefectCap) dr2.defects.resize(kDefectCap);
                dr2.num_defects = (int)dr2.defects.size();
            }
            std::string diff = first_determinism_diff(dr, dr2);
            if (!diff.empty()) {
                verify_failed = true;
                std::cerr << "[Verify] ✗ NON-DETERMINISTIC panel=" << panel_id
                          << " zone=" << z.zone_index << " 第一個差異: " << diff << "\n";
            } else {
                std::cout << "[Verify] ✓ panel=" << panel_id << " zone=" << z.zone_index
                          << " bit-exact (" << dr.num_defects << " defects)\n";
            }
        }

        // defect_flood 訊號取樣：必須在 apply_blob 之前（過濾後爆量訊號會被洗掉）。
        // 2026-12-06：GPU 改收全部原始 blob（不再預濾大小、雜湊碰撞已修）→ 正常影像也常有上萬顆 1–2 px 雜訊點，
        // 「原始數 ≥ 10000」不再代表爆量。爆量改看：原始 blob 被截斷（> 131072）或原始缺陷像素 > zone 面積 × 比例
        // （預設 0.5%；Pitch 錯 / 對錯位時是大片連續誤判，雜訊點總面積只有萬分之幾）。
        const long long zone_area = (long long)sub_cont.cols * sub_cont.rows;
        const bool raw_flood = dr.raw_truncated ||
            (g_flood_pixel_ratio > 0.0 && (double)dr.raw_pixels > g_flood_pixel_ratio * (double)zone_area);
        pre_filter_total += std::min(dr.num_defects, kDefectCap);
        if ((raw_flood || s1_flood) && flood_zone < 0) {
            flood_zone = z.zone_index;
            flood_zone_n = dr.raw_blob_count;
        }

        // Step E Blob 過濾（size 範圍 + 鄰近合併；CPU 後處理，預設 0=關 → 不改結果）。
        // 置於 verify 之後、BypassEdge/Rule 之前（blob 連通元件過濾為最先的後處理層）。
        // 第一段爆量的 zone 不做 Blob / Rule：候選多是 1–數像素雜訊，BlobMinSize 會把 1 萬顆洗成 0 → 爆量影像反被判乾淨
        // （2026-12-04 IP21 實測 30 張爆量中 14 張變 0）。維持 cap 筆數 → 判 NG、連續爆點停算可接手。
        // 2026-12-05：一般路徑 GPU 觸頂（>= kDefectCap，非第一段爆量）同理——觸頂代表候選已被截斷、
        // 多半是對錯位 / Pitch 錯的雜訊，Blob 洗掉後反而判 PASS（靜默假 PASS）→ 一律不過濾、維持 NG。
        const bool gpu_capped = raw_flood;
        if (gpu_capped && !s1_flood) {      // 爆量：不做 Blob / Rule，截到上限 → 判 NG（同原本觸頂行為）
            if (dr.defects.size() > (size_t)kDefectCap) dr.defects.resize(kDefectCap);
            std::cerr << "[Flood] panel=" << panel_id << " zone=" << z.zone_index << " 原始 blob " << dr.raw_blob_count
                      << " 顆、像素 " << dr.raw_pixels << "（zone 面積 " << zone_area << "）→ 判爆量 NG\n";
        }
        if (!s1_flood && !gpu_capped) {
            defect_rules::apply_blob(dr.defects, defect_rules::blob_params_of(z));

            // #32 邊界略過 + #16 Rule 改判（CPU 後處理；預設全關 → 不改結果）。
            // 置於 verify 之後：verify 比的是 GPU 兩跑決定性（未過濾）；過濾本身亦決定性。
            defect_rules::apply(dr.defects, r.x, r.y, gray, gray.cols, gray.rows, saving_cfg);
        }
        if (dr.defects.size() > (size_t)kDefectCap) dr.defects.resize(kDefectCap);   // 最終缺陷上限（不變式 6）；已依 label 排序 → 決定性
        dr.num_defects = defect_rules::recount(dr.defects, dr.num_bright, dr.num_dark);
        dr.pass = (dr.num_defects == 0);

        total_defects_so_far += dr.num_defects;
        ZoneResult zr;
        zr.zone_index = z.zone_index;
        zr.roi_offset_x = r.x;
        zr.roi_offset_y = r.y;
        zr.zone = z;
        zr.zone.edge_fill = 0;   // DeathMargin 顯示：補過的邊 = 0、沒補的邊（晶片邊）照常
        zr.pad_l = pad.l ? 1 : 0; zr.pad_r = pad.r ? 1 : 0; zr.pad_t = pad.t ? 1 : 0; zr.pad_b = pad.b ? 1 : 0;
        zr.pad_guard = zone_edge_guard(z);
        zr.result = std::move(dr);
        agg.total_time_ms += zr.result.process_time_ms;
        agg.zones.push_back(std::move(zr));

        // MaxDefectCountPass：整數比較，zone GPU 完成後才 break（決定性不變式 #5）
        if (saving_cfg.max_defect_count_pass >= 0 &&
            total_defects_so_far > saving_cfg.max_defect_count_pass) {
            std::cout << "[MaxDefectCountPass] 累計缺陷=" << total_defects_so_far
                      << " > 上限=" << saving_cfg.max_defect_count_pass
                      << "，跳過剩餘 zone（panel=" << panel_id << "）\n";
            break;
        }
    }
    if (flood_zone >= 0)
        record_defect_flood(panel_id, flood_zone, flood_zone_n, pre_filter_total);
    agg.pre_filter_total = pre_filter_total;   // panel_report.cand_max（Control 只提醒，不改判定）
    if (g_prof_on) { std::printf("[PROF] %s zones=%d s1n=%ld cand=%ld total=%.2f pad=%.2f s1gpu=%.2f s1cpu=%.2f mos=%.2f vgpu=%.2f vcpu=%.2f unpad=%.2f bs=%.2f ppad=%.2f up=%.2f det=%.2f sel=%.2f shifts=%s\n", panel_id.c_str(), g_prof.zones, g_prof.s1n, g_prof.cand, prof_ms(_ptot), g_prof.pad, g_prof.s1gpu, g_prof.s1cpu, g_prof.mos, g_prof.vgpu, g_prof.vcpu, g_prof.unpad, g_prof.bs, g_prof.ppad, g_prof.up, g_prof.det, g_prof.sel, g_prof.shifts.c_str()); std::fflush(stdout); }
    return agg;
}

// 行車紀錄：ZoneConfig → ZoneSnap（含 SUB/融合欄位——出事時能回答「用哪個演算法跑的」）。
// make_scene_params（每幀現場）與 record_recipe（LOAD_RECIPE 留痕）共用。
std::vector<diag::ZoneSnap> zones_to_snaps(const std::vector<ZoneConfig>& zones) {
    std::vector<diag::ZoneSnap> out;
    out.reserve(zones.size());
    for (const auto& z : zones) {
        diag::ZoneSnap zs;
        zs.zone_index = z.zone_index;
        zs.BTH = z.BTH; zs.DTH = z.DTH;
        zs.pitch_x = z.pitch_x; zs.pitch_y = z.pitch_y;
        zs.search_x = z.search_range_x; zs.search_y = z.search_range_y;
        zs.roi_x1 = z.roi_start_x; zs.roi_y1 = z.roi_start_y;
        zs.roi_x2 = z.roi_end_x;   zs.roi_y2 = z.roi_end_y;
        zs.algo_mode = z.algo_mode;
        zs.enable_multiscale = z.enable_multiscale;
        zs.pitch_times = z.pitch_times;
        zs.choose_amount = z.choose_amount;
        zs.mean_low_threshold = z.mean_low_threshold;
        zs.blob_min = z.blob_min_size; zs.blob_max = z.blob_max_size;
        zs.blob_merge = z.blob_merge_distance;
        zs.smooth_times2 = z.smooth_times2;
        zs.preproc_remap = z.preproc_remap;
        zs.lsc = z.enable_lsc;
        out.push_back(zs);
    }
    return out;
}

// 行車紀錄：從 zones + FrameHeader 組「僅參數」現場（process 前 set_scene 用，
// 使 CUDA fatal 在運算中途也抓得到當下 panel/zone 參數）。
diag::FrameScene make_scene_params(const std::vector<ZoneConfig>& zones,
                                   const std::string& panel, const FrameHeader& hdr) {
    diag::FrameScene s;
    s.panel_id  = panel;
    s.frame_seq = hdr.frameSeq;
    s.cam_id    = hdr.camId;
    s.width     = (int)hdr.width;
    s.height    = (int)hdr.height;
    s.zones = zones_to_snaps(zones);
    return s;
}

// 把結果補進現場（process 後 record_frame 用）。
void fill_scene_results(diag::FrameScene& s, const InspectionResult& res) {
    s.gpu_ms = res.total_time_ms;
    int total = 0, bright = 0, dark = 0;
    for (size_t i = 0; i < res.zones.size(); ++i) {
        if (i < s.zones.size()) s.zones[i].defects = res.zones[i].result.num_defects;
        total  += res.zones[i].result.num_defects;
        bright += res.zones[i].result.num_bright;
        dark   += res.zones[i].result.num_dark;
    }
    s.num_defects = total; s.num_bright = bright; s.num_dark = dark;
    s.pass = (total == 0);
}

// ═════════════════════════════════════════════════════════════════════════════
// autotune-server：自動調參專用常駐服務（只綁本機；不碰 8200 / RDMA，與生產服務並存）
//
// 為何快：兩段式（--cascade-dark/--cascade-bright 都開）時，第一段（整張 DIV 粗篩 + 補邊）只吃固定的 t1，
// 跟要掃的門檻無關 → 每張圖每個 zone 只算一次並快取；掃門檻時只重跑第二段的候選小拼圖投票（毫秒級）。
// 影像解碼後常駐記憶體（以資料夾為單位），反覆驗證不再讀檔。
// 正確性：第一段/第二段/補邊還原/blob/規則 的順序與 process_image + cascade_verify 完全相同；
// "check":1 會對每個點另跑一次原本的 process_image 逐顆比對，證明快取路徑 bit-exact。
// 協定（每行一個 JSON）：
//   {"cmd":"load","dir":D}                                  → {"ok":true,"n":31,"ms":..}
//   {"cmd":"sweep","dir":D,"recipe_xml":X,"points":[[dth,bth],...],"check":0}
//       → 每個點一行 {"i":k,"dark":..,"bright":..,"n":..,"ms":..,"defects":[[slice,x,y,is_bright,size,gl],...]}
//         最後 {"done":true,"stage1_ms":..,"cached":bool}；client 中途斷線 = 停止掃描
//   {"cmd":"stats"} / {"cmd":"drop","dir":D}
// ═════════════════════════════════════════════════════════════════════════════
struct AtImage { int slice = 0; std::string name; cv::Mat gray; };

struct AtZone {                    // 一張圖、一個 zone 的第一段結果
    int zone_index = 0;
    cv::Rect r;
    ZoneConfig z;                  // 原 zone（blob/規則參數用）
    ZoneConfig z2;                 // 第二段投票設定（BTH/DTH 每點覆寫）
    Pad pad; int zw = 0, zh = 0, guard = 0;
    std::vector<DefectInfo> cand;  // 第一段候選（兩極都要確認 → 全部是候選）
    cv::Mat mosaic; int pw = 0, ph = 0, cols = 0, c = 6;
    bool flood = false;
};
struct AtStage1 {
    std::string key; std::vector<std::vector<AtZone>> per_image; double ms = 0;
    size_t bytes = 0;          // 拼圖 + 候選佔用（算進 --autotune-cache-gb）
    int flood_zones = 0;       // 第一段候選爆量（> CFAOI_STAGE1_MAX）而不建拼圖的 zone 數
};

// 第一段每個 zone 的候選上限：超過 = 雜訊爆量（粗篩門檻落在雜訊裡 / 影像異常）→ 不建拼圖、回報 flood，
// 由 run_glass 判重調 / 略過。2026-12-04 spark-02：T320 沒有上限時一台拼圖吃到 ~117 GB → 系統 OOM 砍掉服務。
size_t at_stage1_max() {
    static const size_t v = std::getenv("CFAOI_STAGE1_MAX") ? std::strtoul(std::getenv("CFAOI_STAGE1_MAX"), nullptr, 10) : 20000;
    return v;
}

bool at_fast_ok() { return g_cascade_t1 > 0.0f && g_cascade_t1d > 0.0f; }

// 每個 sweep 請求可指定自己的第一段粗篩門檻（依該台實測雜訊底線，見 run_glass.cascade_t1）：
// 在 gpu_mtx 內暫時換掉全域 g_cascade_t1 / g_cascade_t1d，離開範圍還原。只能在持有 gpu_mtx 時使用。
struct AtT1Guard {
    float ob, od;
    AtT1Guard(float b, float d) : ob(g_cascade_t1), od(g_cascade_t1d) {
        if (b > 0) g_cascade_t1 = b;
        if (d > 0) g_cascade_t1d = d;
    }
    ~AtT1Guard() { g_cascade_t1 = ob; g_cascade_t1d = od; }
};

// 一個 zone 進第一段前的準備（ROI 切出、逐列正規化、補邊）：與 process_image 的 zone 迴圈前半逐行相同。
struct AtPrep { cv::Rect r; cv::Mat sub; Pad pad; int zw = 0, zh = 0; ZoneConfig zc; };

// t1b / t1d：第一段粗篩門檻（≤ 0 = 用全域 --cascade-*）；明確傳值，多台並行時不必暫改全域。
bool at_prep(const ZoneConfig& z, const cv::Mat& gray, long y_off, const std::string& panel_id, AtPrep& o,
             float t1b = 0.0f, float t1d = 0.0f) {
        cv::Rect r = zone_rect(z, gray.cols, gray.rows, y_off);
        if (r.empty()) return false;
        cv::Mat sub = gray(r);
        cv::Mat sub_cont = (sub.isContinuous() && !g_row_norm) ? sub : sub.clone();
        if (g_row_norm) row_normalize(sub_cont, z.pitch_y);
        const int ef = g_edge_fill_override >= 0 ? g_edge_fill_override : z.edge_fill;
        Pad pad;
        const int zw = sub_cont.cols, zh = sub_cont.rows;
        if (ef) {
            const int mx = 2 * z.pitch_x + z.fast_search_range, my = 2 * z.pitch_y + z.fast_search_range;
            Pad want;
            want.l = r.x == 0 ? mx : 0;
            want.r = r.x + r.width == gray.cols ? mx : 0;
            want.t = r.y == 0 ? my : 0;
            want.b = r.y + r.height == gray.rows ? my : 0;
            const int sl = best_shift(sub_cont, 1, false, 3 * z.pitch_x, std::max(mx, 8));
            const int sr = best_shift(sub_cont, 1, true,  3 * z.pitch_x, std::max(mx, 8));
            const int st = best_shift(sub_cont, 0, false, 3 * z.pitch_y, std::max(my, 8));
            const int sb = best_shift(sub_cont, 0, true,  3 * z.pitch_y, std::max(my, 8));
            cv::Mat padded = periodic_pad(sub_cont, want, sl, sr, st, sb);
            if (!padded.empty()) { pad = want; sub_cont = padded; }
        }
        ZoneConfig zc = z;
        zc.width = sub_cont.cols;
        zc.height = sub_cont.rows;
        zc.panel_id = panel_id;
        zc.BTH = t1b > 0 ? t1b : g_cascade_t1;     // 兩極都開兩段式（at_fast_ok）且 algo_mode==0 才走這裡
        zc.DTH = t1d > 0 ? t1d : g_cascade_t1d;
        o.r = r; o.sub = sub_cont; o.pad = pad; o.zw = zw; o.zh = zh; o.zc = zc;
        return true;
}

// 第一段：準備（at_prep）→ 粗篩（stage1_detect）→ 照 cascade_verify 建拼圖。
// budget：這台第一段拼圖還能用的 bytes（建每個 zone 的拼圖前檢查；不夠 → 該 zone 標 flood、不建）
std::vector<AtZone> at_stage1(GpuPipeline& pipe, const std::vector<ZoneConfig>& zones, const cv::Mat& gray,
                              const std::string& panel_id, int slice_index, double* budget = nullptr,
                              float t1b = 0.0f, float t1d = 0.0f, std::recursive_mutex* gpu = nullptr) {
    std::vector<AtZone> out;
    const long y_off = recipe_is_panel_coords(zones, gray.rows) ? (long)slice_index * gray.rows : 0;
    for (const auto& z : zones) {
        AtPrep pp;
        if (!at_prep(z, gray, y_off, panel_id, pp, t1b, t1d)) continue;
        const cv::Rect r = pp.r;
        const cv::Mat sub_cont = pp.sub;
        const Pad pad = pp.pad;
        const int zw = pp.zw, zh = pp.zh;
        const ZoneConfig& zc = pp.zc;
        DetectionResult dr = stage1_detect(pipe, sub_cont, zc, gpu);

        AtZone a;
        a.zone_index = z.zone_index; a.r = r; a.z = z; a.pad = pad; a.zw = zw; a.zh = zh;
        a.guard = g_edge_fill_guard >= 0 ? g_edge_fill_guard : z.edge_fill_guard;
        a.cand = dr.defects;       // bth、dth 皆 > 0（掃描時關掉的極用 9.0 / 0.01，仍 > 0）→ 全部是候選
        if (a.cand.size() > at_stage1_max()) {                 // 爆量：不建拼圖（記憶體 / 時間都會失控）
            a.flood = true;
            a.cand.clear();
        }
        const int mx = zc.pitch_x * g_cascade_pt + zc.search_range_x + 2, my = zc.pitch_y * g_cascade_pt + zc.search_range_y + 2;
        a.pw = 2 * (mx + a.c); a.ph = 2 * (my + a.c);
        const int MW = 2048;
        a.cols = MW / a.pw;
        if (!a.cand.empty() && budget) {
            const double need = (double)((a.cand.size() + a.cols - 1) / a.cols) * a.ph * 2048 + a.cand.size() * sizeof(DefectInfo);
            if (need > *budget) { a.flood = true; a.cand.clear(); }   // 記憶體額度用完 → 這台本輪放棄（run_glass 判重調）
            else *budget -= need;
        }
        if (!a.cand.empty()) {
            const int rows = ((int)a.cand.size() + a.cols - 1) / a.cols;
            a.mosaic = cv::Mat::zeros(rows * a.ph, MW, CV_8UC1);
            for (size_t i = 0; i < a.cand.size(); ++i) {
                const int cx = (int)std::lround(a.cand[i].center_x), cy = (int)std::lround(a.cand[i].center_y);
                const cv::Rect src(cx - a.pw / 2, cy - a.ph / 2, a.pw, a.ph), clip = src & cv::Rect(0, 0, sub_cont.cols, sub_cont.rows);
                if (clip.empty()) continue;
                const cv::Rect dst((int)(i % a.cols) * a.pw + (clip.x - src.x), (int)(i / a.cols) * a.ph + (clip.y - src.y), clip.width, clip.height);
                sub_cont(clip).copyTo(a.mosaic(dst));
            }
        }
        a.z2 = zc;
        a.z2.algo_mode = 2; a.z2.pitch_times = g_cascade_pt; a.z2.choose_amount = g_cascade_choose;
        a.z2.enable_multiscale = 0; a.z2.preproc_remap = false; a.z2.smooth_times2 = 0;
        a.z2.width = a.mosaic.cols; a.z2.height = a.mosaic.rows;
        out.push_back(std::move(a));
    }
    return out;
}

// 第二段（GPU 部分）：本張每個 zone 的候選拼圖投票 → mask。GPU 一次只能一個呼叫端（gpu_mtx 內呼叫）。
void at_stage2_gpu(GpuPipeline& pipe, const std::vector<AtZone>& zs, float dth, float bth,
                   std::vector<std::vector<uint8_t>>& masks) {
    masks.assign(zs.size(), {});
    for (size_t k = 0; k < zs.size(); ++k) {
        const AtZone& a = zs[k];
        if (a.cand.empty()) continue;
        ZoneConfig z2 = a.z2;
        z2.BTH = bth > 0 ? bth : 9.0f; z2.DTH = dth > 0 ? dth : 0.01f;
        pipe.detect_mask(a.mosaic.data, a.mosaic.cols, a.mosaic.rows, z2, masks[k]);
    }
}

struct AtDef { int slice, x, y, bright, size; float gl; };


// 第二段（CPU 部分）+ 後處理：與 cascade_verify 後半 + process_image 後半相同（可多張平行）。
void at_stage2_cpu(const std::vector<AtZone>& zs, const std::vector<std::vector<uint8_t>>& masks, const cv::Mat& gray,
                   const RecipeSavingConfig& saving_cfg, int slice, std::vector<AtDef>& out) {
    for (size_t k = 0; k < zs.size(); ++k) {
        const AtZone& a = zs[k];
        DetectionResult dr;
        if (!a.cand.empty()) {
            const std::vector<char> ok = cascade_vote_ok(masks[k], a.mosaic.cols, a.mosaic.rows, a.cand, a.pw, a.ph, a.cols, a.c);
            for (size_t i = 0; i < a.cand.size(); ++i) if (ok[i]) dr.defects.push_back(a.cand[i]);
            dr.num_defects = (int)dr.defects.size();
        }
        if (a.pad.l || a.pad.r || a.pad.t || a.pad.b) unpad_result(dr, a.pad, a.guard, a.zw, a.zh);
        defect_rules::apply_blob(dr.defects, defect_rules::blob_params_of(a.z));
        defect_rules::apply(dr.defects, a.r.x, a.r.y, gray, gray.cols, gray.rows, saving_cfg);
        for (const auto& d : dr.defects)
            out.push_back({slice, a.r.x + (int)d.center_x, a.r.y + (int)d.center_y, d.is_bright ? 1 : 0, d.size, d.avg_brightness});
    }
}

nlohmann::json at_defects_of(const InspectionResult& res, int slice) {
    nlohmann::json out = nlohmann::json::array();
    for (const auto& z : res.zones)
        for (const auto& d : z.result.defects)
            out.push_back({slice, z.roi_offset_x + (int)d.center_x, z.roi_offset_y + (int)d.center_y, d.is_bright ? 1 : 0, d.size, d.avg_brightness});
    return out;
}

// 只保留幾何：去掉門檻值（同一台 CCD 的暗/亮掃描共用同一份第一段快取）
std::string at_geom_key(const std::string& dir, const std::string& xml) {
    static const std::regex th("<(BrightThreshold|DarkThreshold)>[^<]*</");
    return dir + "\n" + std::regex_replace(xml, th, "<$1></");
}

int run_autotune_server(GpuPipeline& pipe, const ZoneConfig& base, const std::string& bind_ip, int port,
                        double max_cache_gb) {
    using nlohmann::json;
    std::recursive_mutex gpu_mtx;          // 可重入：檢查路徑持鎖時呼叫 process_image → stage1_detect
    std::mutex cache_mtx, build_mtx;       // build_mtx：第一段一次只建一台（記憶體額度才算得準），但 CPU 部分不佔 GPU
    std::map<std::string, std::shared_ptr<std::vector<AtImage>>> images;     // dir → 解碼後影像
    std::map<std::string, std::list<std::string>::iterator> lru_pos;
    std::list<std::string> lru;                                              // 最近用的在前
    std::map<std::string, std::shared_ptr<AtStage1>> stage1;                  // dir → 最近一份第一段（每台一份）
    auto bytes_of = [&]() {                        // 影像 + 第一段拼圖（呼叫端持有 cache_mtx）
        double b = 0;
        for (auto& kv : images) for (auto& im : *kv.second) b += im.gray.total();
        for (auto& kv : stage1) b += kv.second->bytes;
        return b;
    };

    auto load_dir = [&](const std::string& dir, double& ms) -> std::shared_ptr<std::vector<AtImage>> {
        {
            std::lock_guard<std::mutex> lk(cache_mtx);
            auto it = images.find(dir);
            if (it != images.end()) {
                lru.erase(lru_pos[dir]); lru.push_front(dir); lru_pos[dir] = lru.begin();
                ms = 0; return it->second;
            }
        }
        auto t0 = std::chrono::steady_clock::now();
        std::vector<std::string> files;
        std::error_code ec;
        for (const auto& e : std::filesystem::directory_iterator(dir, ec)) {
            const std::string fn = e.path().filename().string();
            if (!e.is_regular_file() || fn.empty() || fn[0] == '.') continue;            // 略過 Mac 的 ._ 檔
            if (fn.find("_Origin") == std::string::npos) continue;
            const std::string ext = e.path().extension().string();
            if (ext != ".tif" && ext != ".tiff" && ext != ".png" && ext != ".bmp") continue;
            files.push_back(e.path().string());
        }
        if (ec || files.empty()) return nullptr;
        std::sort(files.begin(), files.end());
        auto v = std::make_shared<std::vector<AtImage>>(files.size());
        std::atomic<size_t> next{0};
        std::vector<std::thread> th;
        for (int t = 0; t < 8; ++t)
            th.emplace_back([&]() {
                static const std::regex kOrigin("Origin(\\d+)");
                for (size_t i; (i = next++) < files.size();) {
                    AtImage& im = (*v)[i];
                    im.name = std::filesystem::path(files[i]).stem().string();
                    cv::Mat m = cv::imread(files[i], cv::IMREAD_UNCHANGED);          // 不變式：不做後處理
                    if (m.channels() != 1) { std::vector<cv::Mat> ch; cv::split(m, ch); m = ch[0]; }
                    im.gray = m.depth() == CV_8U && m.isContinuous() ? m : cv::Mat();
                    std::smatch sm;
                    im.slice = std::regex_search(im.name, sm, kOrigin) ? std::stoi(sm[1].str()) : (int)i;
                }
            });
        for (auto& t : th) t.join();
        v->erase(std::remove_if(v->begin(), v->end(), [](const AtImage& im) { return im.gray.empty(); }), v->end());
        ms = std::chrono::duration<double, std::milli>(std::chrono::steady_clock::now() - t0).count();
        std::lock_guard<std::mutex> lk(cache_mtx);
        images[dir] = v; lru.push_front(dir); lru_pos[dir] = lru.begin();
        while (bytes_of() > max_cache_gb * 1e9 && lru.size() > 1) {                 // 超過上限 → 丟最久沒用的資料夾
            const std::string old = lru.back(); lru.pop_back();
            images.erase(old); lru_pos.erase(old); stage1.erase(old);
            std::cout << "[autotune] 快取超過 " << max_cache_gb << " GB，釋放 " << old << "\n" << std::flush;
        }
        return v;
    };

    auto client_gone = [](int fd) {                // 對方已關閉連線（recv 窺看回 0）
        char c;
        const ssize_t k = ::recv(fd, &c, 1, MSG_PEEK | MSG_DONTWAIT);
        return k == 0;
    };
    auto handle = [&](int fd) {
        auto send_line = [&](const json& j) -> bool {
            const std::string s = j.dump() + "\n";
            size_t off = 0;
            while (off < s.size()) {
                const ssize_t k = ::send(fd, s.data() + off, s.size() - off, MSG_NOSIGNAL);
                if (k <= 0) return false;
                off += (size_t)k;
            }
            return true;
        };
        std::string buf;
        char tmp[65536];
        for (;;) {
            size_t nl;
            while ((nl = buf.find('\n')) == std::string::npos) {
                const ssize_t k = ::recv(fd, tmp, sizeof(tmp), 0);
                if (k <= 0) { ::close(fd); return; }
                buf.append(tmp, (size_t)k);
            }
            const std::string line = buf.substr(0, nl);
            buf.erase(0, nl + 1);
            json req, resp;
            try { req = json::parse(line); } catch (...) { send_line({{"ok", false}, {"err", "bad json"}}); continue; }
            const std::string cmd = req.value("cmd", "");
            try {
                if (cmd == "stats") {
                    std::lock_guard<std::mutex> lk(cache_mtx);
                    json dirs = json::array();
                    for (auto& d : lru) dirs.push_back({{"dir", d}, {"n", images[d]->size()}, {"stage1", stage1.count(d) > 0}});
                    send_line({{"ok", true}, {"cache_gb", bytes_of() / 1e9}, {"max_cache_gb", max_cache_gb}, {"dirs", dirs},
                               {"fast", at_fast_ok()}, {"cascade_dark", g_cascade_t1d}, {"cascade_bright", g_cascade_t1},
                               {"edge_fill", g_edge_fill_override}, {"edge_fill_guard", g_edge_fill_guard}, {"row_norm", g_row_norm}});
                } else if (cmd == "drop") {
                    std::lock_guard<std::mutex> lk(cache_mtx);
                    const std::string d = req.value("dir", "");
                    if (lru_pos.count(d)) { lru.erase(lru_pos[d]); lru_pos.erase(d); }
                    images.erase(d); stage1.erase(d);
                    send_line({{"ok", true}});
                } else if (cmd == "load") {
                    double ms = 0;
                    auto v = load_dir(req.value("dir", ""), ms);
                    if (!v) send_line({{"ok", false}, {"err", "讀不到影像資料夾"}});
                    else send_line({{"ok", true}, {"n", v->size()}, {"ms", ms}});
                } else if (cmd == "t1probe") {
                    // 兩段式第一段粗篩門檻校準：抽樣（每 every 張取 1 張），由鬆到嚴試 levels [[暗, 亮], ...]，
                    // 回每一級「單張單 zone 的最大候選數」（暗 / 亮分開，計法同第一段 cpu_blobs）；兩極都 ≤ target 就停。
                    // run_glass 取兩極各自第一個 ≤ target 的級。2026-12-04：T320 由雜訊底線換算的 t1 仍在 DIV 雜訊裡，
                    // 8/10 台第一段每 zone 上萬候選 → 改以實測候選數決定。
                    const std::string dir = req.value("dir", "");
                    double load_ms = 0;
                    auto imgs = load_dir(dir, load_ms);
                    if (!imgs) { send_line({{"ok", false}, {"err", "讀不到影像資料夾"}}); continue; }
                    std::vector<ZoneConfig> zones = ZoneConfigAdapter::from_recipe_xml_content(req.value("recipe_xml", ""), base);
                    const int every = std::max(1, req.value("every", 6));
                    const size_t target = req.value("target", 8000);
                    auto t0 = std::chrono::steady_clock::now();
                    std::vector<AtPrep> preps;
                    for (size_t i = 0; i < imgs->size(); i += every) {
                        const auto& im = (*imgs)[i];
                        const long y_off = recipe_is_panel_coords(zones, im.gray.rows) ? (long)im.slice * im.gray.rows : 0;
                        for (const auto& z : zones) {
                            AtPrep pp;
                            if (at_prep(z, im.gray, y_off, im.name, pp)) preps.push_back(std::move(pp));
                        }
                    }
                    json levels = json::array();
                    bool gone = false, okd = false, okb = false;
                    // 一顆 zone 的某一極候選數，> cap 時只回 cap+1（夠判定就停）：先數像素（每個 blob ≥ 1 px，像素 ≤ cap 即不超過），
                    // 再數未過濾的連通元件（≥ 過濾後），都超過才跑完整 cpu_blobs 規則。
                    auto count_pol = [&](const std::vector<uint8_t>& mask, const cv::Mat& sub, int v, size_t cap) -> size_t {
                        const cv::Mat m(sub.rows, sub.cols, CV_8UC1, const_cast<uint8_t*>(mask.data()));
                        const cv::Mat bin = (m == v);
                        const size_t px = (size_t)cv::countNonZero(bin);
                        if (px <= cap) return px;                       // 上界已在額度內（實際 blob 數 ≤ 像素數）
                        cv::Mat lab;
                        const size_t ncc = (size_t)cv::connectedComponents(bin, lab, 8, CV_32S) - 1;
                        if (ncc <= cap) return ncc;                     // 未過濾的元件數也在額度內
                        size_t n = 0;
                        for (const auto& x : cpu_blobs(mask, sub)) if ((x.is_bright ? 255 : 128) == v) ++n;
                        return n;
                    };
                    for (const auto& lv : req["levels"]) {
                        if (client_gone(fd)) { gone = true; break; }
                        const float d = lv[0].get<float>(), b = lv[1].get<float>();
                        size_t md = 0, mb = 0;
                        bool fail_d = okd, fail_b = okb;               // 已找到的極不用再算（視同不必判）
                        for (const auto& pp : preps) {
                            if (fail_d && fail_b) break;                // 兩極在這一級都已確定超過 → 換下一級
                            ZoneConfig zc = pp.zc;
                            zc.DTH = d; zc.BTH = b;
                            std::vector<uint8_t> mask;
                            {
                                std::lock_guard<std::recursive_mutex> g(gpu_mtx); // 只在 GPU 運算時佔鎖；計數在鎖外，各台可同時算
                                pipe.detect_mask(pp.sub.data, pp.sub.cols, pp.sub.rows, zc, mask);
                            }
                            if (!fail_d) { md = std::max(md, count_pol(mask, pp.sub, 128, target)); fail_d = md > target; }
                            if (!fail_b) { mb = std::max(mb, count_pol(mask, pp.sub, 255, target)); fail_b = mb > target; }
                        }
                        levels.push_back({{"dark", d}, {"bright", b}, {"max_dark", okd ? 0 : md}, {"max_bright", okb ? 0 : mb},
                                          {"dark_ok", !okd && md <= target}, {"bright_ok", !okb && mb <= target}});
                        okd = okd || md <= target;
                        okb = okb || mb <= target;
                        if (okd && okb) break;
                    }
                    if (gone) { ::close(fd); return; }
                    send_line({{"ok", true}, {"levels", levels}, {"n_prep", preps.size()}, {"target", target},
                               {"ms", std::chrono::duration<double, std::milli>(std::chrono::steady_clock::now() - t0).count()}});
                } else if (cmd == "sweep") {
                    const std::string dir = req.value("dir", "");
                    double load_ms = 0;
                    auto imgs = load_dir(dir, load_ms);
                    if (!imgs) { send_line({{"ok", false}, {"err", "讀不到影像資料夾"}}); continue; }
                    const std::string xml = req.value("recipe_xml", "");
                    std::vector<ZoneConfig> zones = ZoneConfigAdapter::from_recipe_xml_content(xml, base);
                    const bool check = req.value("check", 0) != 0;
                    const int max_defects = req.value("max_defects", 0);
                    const float rq_b = req.value("cascade_bright", 0.0f), rq_d = req.value("cascade_dark", 0.0f);
                    bool fast = (rq_b > 0 ? rq_b : g_cascade_t1) > 0.0f && (rq_d > 0 ? rq_d : g_cascade_t1d) > 0.0f;
                    for (const auto& z : zones) if (z.algo_mode != 0) fast = false;
                    const RecipeSavingConfig saving;
                    std::shared_ptr<AtStage1> s1;
                    bool cached = false;
                    if (fast) {
                        const std::string key = at_geom_key(dir, xml) + "|t1=" + std::to_string(rq_b) + "/" + std::to_string(rq_d);
                        {
                            std::lock_guard<std::mutex> lk(cache_mtx);
                            auto it = stage1.find(dir);
                            if (it != stage1.end() && it->second->key == key) { s1 = it->second; cached = true; }
                        }
                        if (!s1) {
                            auto t0 = std::chrono::steady_clock::now();
                            s1 = std::make_shared<AtStage1>();
                            s1->key = key;
                            bool over = false, gone = false;
                            {
                                std::lock_guard<std::mutex> bl(build_mtx);   // 第一段一次只建一台 → 額度在鎖內算才準
                                double others = 0;
                                {
                                    std::lock_guard<std::mutex> lk(cache_mtx);
                                    stage1.erase(dir);                       // 同資料夾舊的第一段先放掉
                                    others = bytes_of();
                                }
                                double budget = std::max(0.0, max_cache_gb * 1e9 - others);
                                for (auto& im : *imgs) {
                                    if (client_gone(fd)) { gone = true; break; }   // client 已斷線（例：被 timeout 砍）→ 不再白算
                                    s1->per_image.push_back(at_stage1(pipe, zones, im.gray, im.name, im.slice, &budget,
                                                                      rq_b, rq_d, &gpu_mtx));
                                    for (const auto& a : s1->per_image.back()) {
                                        s1->bytes += a.mosaic.total() + a.cand.size() * sizeof(DefectInfo);
                                        s1->flood_zones += a.flood ? 1 : 0;
                                    }
                                    if (s1->flood_zones > 0) { over = true; break; }   // 已爆量 / 額度用完 → 不必建完
                                }
                            }
                            if (gone) { ::close(fd); return; }
                            s1->ms = std::chrono::duration<double, std::milli>(std::chrono::steady_clock::now() - t0).count();
                            if (over) {
                                std::cout << "[autotune] " << dir << " 第一段候選爆量或拼圖超過記憶體額度（" << s1->flood_zones
                                          << " 個 zone）→ 放棄這台\n" << std::flush;
                                send_line({{"ok", false}, {"err", "第一段候選爆量或拼圖超過記憶體額度"}, {"flood_zones", s1->flood_zones}});
                                continue;
                            }
                            std::lock_guard<std::mutex> lk(cache_mtx);
                            stage1[dir] = s1;
                            while (bytes_of() > max_cache_gb * 1e9 && lru.size() > 1) {   // 超過上限 → 放掉最久沒用的其他資料夾
                                std::string old;
                                for (auto it = lru.rbegin(); it != lru.rend(); ++it) if (*it != dir) { old = *it; break; }
                                if (old.empty()) break;
                                lru.erase(lru_pos[old]); lru_pos.erase(old); images.erase(old); stage1.erase(old);
                                std::cout << "[autotune] 記憶體超過 " << max_cache_gb << " GB，釋放 " << old << "\n" << std::flush;
                            }
                        }
                    }
                    bool alive = true;
                    const auto& pts = req["points"];
                    // （2026-12-04 試過「掃描中淘汰候選、重建拼圖」：重建改變相鄰格子，格子邊界的投票讀到不同鄰居 →
                    //  --check 在 TGT_PS IP03 t=0.91 不同，已撤掉。拼圖版面必須與第一段建好的完全一致。）
                    std::vector<std::vector<AtZone>> none;
                    std::vector<std::vector<AtZone>>& Z = s1 ? s1->per_image : none;
                    for (size_t k = 0; k < pts.size() && alive; ++k) {
                        const float dth = pts[k][0].get<float>(), bth = pts[k][1].get<float>();
                        auto t0 = std::chrono::steady_clock::now();
                        json defs = json::array();
                        int n = 0;
                        std::string check_msg;
                        {
                            std::unique_lock<std::recursive_mutex> g(gpu_mtx);
                            std::vector<ZoneConfig> zp = zones;
                            for (auto& z : zp) { z.DTH = dth; z.BTH = bth; }
                            if (fast) {
                                // GPU：逐張投票拿 mask（快）；CPU：連通 + 後處理分給多條執行緒（慢的部分），結果依原順序組回
                                // 分批（每批 8 張）：投票 mask 和拼圖一樣大，整台一次全留會讓記憶體翻倍
                                const size_t N = imgs->size(), B = 8;
                                std::vector<std::vector<AtDef>> per(N);
                                for (size_t b0 = 0; b0 < N; b0 += B) {
                                    const size_t b1 = std::min(N, b0 + B);
                                    std::vector<std::vector<std::vector<uint8_t>>> masks(b1 - b0);
                                    if (!g.owns_lock()) g.lock();
                                    for (size_t i = b0; i < b1; ++i) at_stage2_gpu(pipe, Z[i], dth, bth, masks[i - b0]);
                                    if (!check) g.unlock();                 // CPU 部分不佔 GPU 鎖 → 其他台的請求可同時用 GPU
                                    std::atomic<size_t> nx{b0};
                                    std::vector<std::thread> th;
                                    const int nt = (int)std::min<size_t>(b1 - b0, 8);
                                    for (int t = 0; t < nt; ++t)
                                        th.emplace_back([&]() {
                                            for (size_t i; (i = nx++) < b1;) {
                                                at_stage2_cpu(Z[i], masks[i - b0], (*imgs)[i].gray, saving, (*imgs)[i].slice, per[i]);
                                            }
                                        });
                                    for (auto& t : th) t.join();
                                }
                                for (const auto& v : per)
                                    for (const auto& d : v) { defs.push_back({d.slice, d.x, d.y, d.bright, d.size, d.gl}); ++n; }
                            } else {
                                AtT1Guard t1g(rq_b, rq_d);
                                bool vf = false;
                                for (auto& im : *imgs) {
                                    InspectionResult res = process_image(pipe, zp, im.gray, im.name, false, vf, saving, {}, im.slice);
                                    for (auto& d : at_defects_of(res, im.slice)) { defs.push_back(d); ++n; }
                                }
                            }
                            if (check && fast) {                            // 對照：原本的完整路徑
                                AtT1Guard t1g(rq_b, rq_d);
                                json ref = json::array();
                                bool vf = false;
                                for (auto& im : *imgs) {
                                    InspectionResult res = process_image(pipe, zp, im.gray, im.name, false, vf, saving, {}, im.slice);
                                    for (auto& d : at_defects_of(res, im.slice)) ref.push_back(d);
                                }
                                check_msg = ref == defs ? "same" : ("DIFF ref=" + std::to_string(ref.size()) + " fast=" + std::to_string(defs.size()));
                            }
                        }
                        json line = {{"i", k}, {"dark", dth}, {"bright", bth}, {"n", n},
                                     {"ms", std::chrono::duration<double, std::milli>(std::chrono::steady_clock::now() - t0).count()},
                                     {"defects", defs}};
                        if (max_defects > 0 && n > max_defects) {     // 太多 → 只回總數（client 不必收、也不必分類上萬顆）
                            line["defects"] = json::array();
                            line["truncated"] = true;
                        }
                        if (!check_msg.empty()) line["check"] = check_msg;
                        alive = send_line(line);
                    }
                    if (alive) send_line({{"done", true}, {"fast", fast}, {"cached", cached}, {"load_ms", load_ms},
                                          {"stage1_ms", s1 ? s1->ms : 0.0}, {"n_images", imgs->size()},
                                          {"flood_zones", s1 ? s1->flood_zones : 0},
                                          {"stage1_gb", s1 ? s1->bytes / 1e9 : 0.0}});
                } else {
                    send_line({{"ok", false}, {"err", "未知命令 " + cmd}});
                }
            } catch (const std::exception& e) {
                send_line({{"ok", false}, {"err", e.what()}});
            }
        }
    };

    const int lfd = ::socket(AF_INET, SOCK_STREAM, 0);
    int one = 1;
    ::setsockopt(lfd, SOL_SOCKET, SO_REUSEADDR, &one, sizeof(one));
    sockaddr_in addr{};
    addr.sin_family = AF_INET;
    addr.sin_port = htons((uint16_t)port);
    ::inet_pton(AF_INET, bind_ip.c_str(), &addr.sin_addr);
    if (::bind(lfd, (sockaddr*)&addr, sizeof(addr)) != 0 || ::listen(lfd, 16) != 0) {
        std::cerr << "[autotune] 無法監聽 " << bind_ip << ":" << port << "\n";
        return 1;
    }
    std::cout << "[autotune] 常駐調參服務 " << bind_ip << ":" << port << "  fast=" << (at_fast_ok() ? "yes" : "no（需同時開 --cascade-dark / --cascade-bright）")
              << "  快取上限 " << max_cache_gb << " GB\n" << std::flush;
    for (;;) {
        const int fd = ::accept(lfd, nullptr, nullptr);
        if (fd < 0) continue;
        std::thread(handle, fd).detach();
    }
}

}  // namespace

int main(int argc, char** argv) {
    Args args;
    if (!parse_args(argc, argv, args)) return 1;

    std::cout << "==== CF-AOI IP " << CFAOI_IP_VERSION << " (mode=" << args.mode << ") ====\n";

    // 沒給 --ini 且 CWD 相對路徑不存在 → 錨定到執行檔上一層（ip/config/…），不靜默用內建值
    if (!args.ini_explicit && !file_exists(args.ini)) {
        const std::string anchored = exe_dir() + "/../config/default_zone.ini";
        if (file_exists(anchored)) args.ini = anchored;
    }
    std::cout << "[INI] " << args.ini << (file_exists(args.ini) ? "" : "  ⚠ 不存在 → 使用內建預設值")
              << "\n";

    // ---- INI 預設參數 ----
    ZoneConfig base = ZoneConfigAdapter::from_ini(args.ini);
    const auto machine_optical = ZoneConfigAdapter::load_optical_params(args.ini);
    std::cout << "[Optical] opt_res=(" << machine_optical.opt_res_x
              << "," << machine_optical.opt_res_y
              << ") ccd_index=" << machine_optical.ccd_index << "\n";
    // 玻璃前緣/尾緣健檢設定（INI [EdgeCheck]；預設停用 → 行為不變）
    const EdgeCheckConfig edge_cfg = EdgeCheck::load_config(args.ini);
    EdgeCheckCounters edge_ctr;
    if (edge_cfg.enabled) {
        std::cout << "[EdgeCheck] enabled frame_lines=" << edge_cfg.frame_lines
                  << " min_contrast=" << edge_cfg.min_contrast
                  << " expected_leading=" << edge_cfg.expected_leading_line
                  << "±" << edge_cfg.leading_tolerance
                  << " expected_panel_lines=" << edge_cfg.expected_panel_lines
                  << " drift_warn=" << edge_cfg.drift_warn_pct << "%"
                  << " tail_frames=" << edge_cfg.tail_search_frames << "\n";
    }
    // bench 覆寫單一全幅 zone（掃缺陷負載上下界用；只對無 recipe 的單 zone 生效）
    if (args.ov_bth >= 0.f)  base.BTH = args.ov_bth;
    if (args.ov_dth >= 0.f)  base.DTH = args.ov_dth;
    if (args.ov_pitch_x > 0) base.pitch_x = args.ov_pitch_x;
    if (args.ov_pitch_y > 0) base.pitch_y = args.ov_pitch_y;

    // ---- GPU pipeline（先建：使行車紀錄拿得到 zero_copy/ai 狀態；CUDA init 也在 recipe 解析前）----
    GpuPipeline pipe(args.ai_model_dir);
    pipe.set_ai_active(args.use_ai);   // 預設停用 AI（訓練資料不足）
    std::cout << "[GPU] zero_copy=" << (pipe.is_zero_copy() ? "yes" : "no")
              << " ai=" << (pipe.ai_enabled() ? "on" : "off")
              << (pipe.ai_model_loaded() && !args.use_ai ? "（模型已載入但停用）" : "") << "\n";

    // ---- 行車紀錄 begin_session（bench 不啟用 → recorder 全程 no-op，gpu_ms 零擾動）----
    if (args.mode != "bench" && args.mode != "autotune-server") {
        diag::SessionInfo si;
        si.mode       = args.mode;
        si.ip_name    = args.ip_name;
        si.ini        = args.ini;
        si.recipe     = args.recipe;   // 空 → offline-tcp 由 LOAD_RECIPE 帶 inline xml
        si.output_dir = args.output;
        si.zero_copy  = pipe.is_zero_copy();
        si.ai_active  = pipe.ai_enabled();
        diag::FlightRecorder::instance().begin_session(si);
    }

    // ---- 建立 ZoneConfig（INI 預設 + 可選 recipe）----
    std::vector<ZoneConfig> zones;
    if (!args.recipe.empty()) {
        try {
            zones = ZoneConfigAdapter::from_recipe_xml(args.recipe, base);
        } catch (const RecipeError& e) {
            std::cerr << "[Recipe] 載入失敗: " << e.what() << "\n";
            FR_RECORD_INCIDENT("recipe_load", e.what());
            return 2;
        }
    } else {
        zones = { base };  // 單一全幅 zone
    }
    // CLI 演算法/閾值覆寫（offline 驗證/比較用：在既有 recipe 上強制換 algo_mode / 比值閾值 / 暗區門檻）。
    if (args.ov_algo_mode >= 0 || args.ov_bth >= 0.f || args.ov_dth >= 0.f ||
        args.ov_dark_eps >= 0 || args.ov_multiscale >= 0) {
        for (auto& z : zones) {
            if (args.ov_algo_mode >= 0)  z.algo_mode = args.ov_algo_mode;
            if (args.ov_bth >= 0.f)      z.BTH = args.ov_bth;
            if (args.ov_dth >= 0.f)      z.DTH = args.ov_dth;
            if (args.ov_dark_eps >= 0)   z.mean_low_threshold = args.ov_dark_eps;
            if (args.ov_multiscale >= 0) z.enable_multiscale = args.ov_multiscale;
        }
        std::cout << "[CLI override] algo_mode=" << args.ov_algo_mode
                  << " BTH=" << args.ov_bth << " DTH=" << args.ov_dth
                  << " dark_eps=" << args.ov_dark_eps << " → 套用至 " << zones.size() << " zones\n";
    }
    // 行車紀錄：配方載入成功留痕（offline-file/stitch 的啟動配方；含 CLI 覆寫後的實效值）。
    if (!args.recipe.empty())
        diag::FlightRecorder::instance().record_recipe(args.recipe, zones_to_snaps(zones));
    // #23 興趣區（offline-file：從 recipe 檔解析一次；offline-tcp 由 LOAD_RECIPE 解析）
    std::vector<IoiRect> file_ioi = args.recipe.empty()
        ? std::vector<IoiRect>{}
        : ZoneConfigAdapter::parse_ioi_list_from_file(args.recipe);
    std::cout << "[Zone] " << zones.size() << " 個檢測區\n";

    // 存圖選項（調參加速）
    SaveOptions save_opt;
    save_opt.save_patches = args.save_patches;
    save_opt.save_overlay = args.save_overlay;
    save_opt.max_patches  = args.max_patches;
    save_opt.threads      = args.save_threads;

    // CLI 覆寫 RecipeSavingConfig（offline-file 驗決定性；offline-tcp 由 LOAD_RECIPE 覆蓋）
    RecipeSavingConfig cli_saving_cfg;
    cli_saving_cfg.max_defect_count_pass = args.max_defect_count_pass;

    int processed = 0;

    if (args.mode == "autotune-server")
        return run_autotune_server(pipe, base, args.autotune_bind, args.autotune_port, args.autotune_cache_gb);

    if (args.mode == "offline-file" && args.stitch) {
        // ── Step B：全 panel 拼接 ──────────────────────────────────────────────
        // 把目錄內所有 slice 依檔名序在 Y 方向 vconcat 成整片 panel（8160×ΣH），
        // 再以 legacy 全 panel 座標 recipe（ROI Y 可達 146k）偵測一次。
        // 目的：① remap 的 min/max 取「整個 ROI（全 panel）」尺度（非單 slice）
        //       ② 8-Way 比對的鄰域可跨 slice（單 slice 邊界像素不再落 margin 被漏）。
        if (args.input.empty()) { std::cerr << "offline-file --stitch 需要 --input（目錄）\n"; return 1; }
        FileImageSource src(args.input);
        FrameHeader hdr;
        std::vector<uint8_t> payload;
        std::vector<cv::Mat> slices;
        std::string first_name;
        int W = 0;
        while (src.next_frame(hdr, payload)) {
            cv::Mat m(hdr.height, hdr.width, CV_8UC1, payload.data());
            slices.push_back(m.clone());   // payload 會被重用 → 必須 clone
            if (first_name.empty()) first_name = src.current_name();
            W = hdr.width;
        }
        if (slices.empty()) { std::cerr << "[stitch] 找不到影像\n"; return 1; }
        cv::Mat panel;
        cv::vconcat(slices, panel);
        std::cout << "[stitch] 拼接 " << slices.size() << " 張 → panel "
                  << panel.cols << "x" << panel.rows << "（" << first_name << " ...）\n";
        std::string pname = "PANEL_" + first_name;
        bool vf = false;
        InspectionResult res = process_image(pipe, zones, panel, pname,
                                             args.verify_deterministic, vf,
                                             cli_saving_cfg, machine_optical);
        res.ioi_list = file_ioi;
        apply_edge_check(edge_cfg, panel, res, edge_ctr);  // 前緣/尾緣健檢（GPU 計時區外）
        ResultSaver::save(res, panel.data, panel.cols, panel.rows, args.output, args.ip_name, save_opt);
        std::cout << "[Done] 拼接 panel 偵測完成，缺陷 " << res.total_defects() << "\n";

    } else if (args.mode == "offline-file") {
        if (args.input.empty()) { std::cerr << "offline-file 需要 --input\n"; return 1; }
        FileImageSource src(args.input);
        FrameHeader hdr;
        std::vector<uint8_t> payload;
        bool verify_failed = false;
        while (src.next_frame(hdr, payload)) {
            cv::Mat gray(hdr.height, hdr.width, CV_8UC1, payload.data());
            std::string name = src.current_name();
            diag::FrameScene scene = make_scene_params(zones, name, hdr);
            diag::FlightRecorder::instance().set_scene(scene);  // process 前：抓參數現場
            InspectionResult res = process_image(pipe, zones, gray, name,
                                                 args.verify_deterministic, verify_failed,
                                                 cli_saving_cfg, machine_optical, hdr.sliceIndex);
            res.ioi_list = ioi_for_slice(file_ioi, zones, gray.rows, hdr.sliceIndex);   // #23 興趣區
            fill_scene_results(scene, res);
            diag::FlightRecorder::instance().record_frame(scene);  // process 後：補結果（timed region 外）
            diag::FlightRecorder::instance().tick_stats(scene.gpu_ms, scene.num_defects,
                                                        scene.queue_depth);
            apply_edge_check(edge_cfg, gray, res, edge_ctr);  // 前緣/尾緣健檢（GPU 計時區外）
            ResultSaver::save(res, payload.data(), hdr.width, hdr.height, args.output, args.ip_name, save_opt);
            ++processed;
        }
        std::cout << "[Done] 處理 " << processed << " 張影像\n";
        if (args.verify_deterministic) {
            if (verify_failed) {
                std::cerr << "[Verify] ✗ 偵測到非決定性結果，驗證失敗\n";
                return 4;
            }
            std::cout << "[Verify] ✓ 全部影像兩次執行 bit-exact\n";
        }

    } else if (args.mode == "offline-tcp") {
        FrameQueue queue;
        SourceImageWriter src_writer;

        // ── Buffer 安全計算器 ─────────────────────────────────────────────────
        // host RAM 只算 FrameQueue payload（vector<uint8_t>）；GPU 持久 buffer
        // 用 cudaMalloc 配 device RAM，不影響 sysinfo().freeram，兩者不混用。
        // 保留一個 pinned slot（~幀大小）給 GPU pipeline 首幀分配（h_pinned/h_mapped_input）。
        {
            struct ::sysinfo si{};
            ::sysinfo(&si);
            const size_t frame_bytes =
                (size_t)(base.width  > 0 ? base.width  : 8192) *
                (size_t)(base.height > 0 ? base.height : 5000);
            const size_t host_free  = (size_t)si.freeram * si.mem_unit;
            const size_t host_avail = host_free > frame_bytes ? host_free - frame_bytes : 0;
            // 用 50% 可用 host RAM 給 FrameQueue，另 30% 給 SourceImageWriter ring（各不超過 8/4 幀）
            // --max-queue-size / --max-src-ring-size 可覆寫計算結果（驗證背壓 / OOM 防護用）。
            const size_t n_queue = args.max_queue_size > 0
                ? (size_t)args.max_queue_size
                : std::max<size_t>(1, std::min<size_t>(host_avail / 2 / frame_bytes, 8));
            const size_t n_src = args.max_src_ring_size > 0
                ? (size_t)args.max_src_ring_size
                : std::max<size_t>(1, std::min<size_t>(host_avail / 3 / frame_bytes, 4));
            queue.set_max_size(n_queue);
            std::cout << "[BufferCalc] host可用RAM=" << host_free / 1024 / 1024 << "MB"
                      << "  幀大小~" << frame_bytes / 1024 / 1024 << "MB"
                      << "  FrameQueue上限=" << n_queue << "幀"
                      << "  SourceRing上限=" << n_src << "幀\n";
            // SourceImageWriter 固定上限：啟動時一次配置，save_source_image 旗標決定是否呼叫 submit
            src_writer.init(n_src, args.output, frame_bytes, args.test_source_writer_delay_ms);
        }
        // ─────────────────────────────────────────────────────────────────────

        ControlServer server(args.control_port, queue);
        server.set_ai_enabled(pipe.ai_enabled());
        server.set_output_dir(args.output);   // 供 LIST_DEFECT_FOLDERS / SORT_DEFECTS 掃描

        std::mutex zones_mtx;  // LOAD_RECIPE 可在串流中更新 zones
        server.set_load_recipe_handler(
            [&](const std::string& recipe, const std::string& recipe_xml,
                const std::string& panel, std::string& err) -> bool {
                try {
                    // 跨機器：優先用配方 XML 內容（免共用檔案系統）；否則退回路徑。
                    auto z = recipe_xml.empty()
                        ? ZoneConfigAdapter::from_recipe_xml(recipe, base)
                        : ZoneConfigAdapter::from_recipe_xml_content(recipe_xml, base);
                    std::lock_guard<std::mutex> lk(zones_mtx);
                    zones = std::move(z);
                    std::cout << "[Recipe] LOAD_RECIPE "
                              << (recipe_xml.empty() ? ("'" + recipe + "'") : "(inline xml)")
                              << " panel=" << panel << " → " << zones.size() << " zones\n";
                    if (!server.cam_recipe_xmls().empty())
                        std::cerr << "[Recipe] ⚠ cam_recipes（per-cam 配方）僅 rdma-process 支援，"
                                     "本模式忽略、全部台用 recipe_xml\n";
                    // 行車紀錄：LOAD_RECIPE 成功留痕（守門判定後每 zone 的 algo_mode/參數）。
                    // 「載錯但合法」（守門誤分類/靜默預設/換錯配方）事後可從 _diag 還原。
                    diag::FlightRecorder::instance().record_recipe(
                        (recipe_xml.empty() ? recipe : recipe + " (inline xml)") +
                            " panel=" + panel,
                        zones_to_snaps(zones));
                    return true;
                } catch (const RecipeError& e) {
                    err = e.what();
                    FR_RECORD_INCIDENT("recipe_load", err);
                    return false;
                }
            });
        // SET_ALIGN 命令：套回 ShiftX/Y 到所有 zones（aligned_* 欄位）。
        // 每片一次：LOAD_RECIPE 清 aligned_*，SET_ALIGN 後偵測使用 eff_*。
        server.set_set_align_handler([&](double shift_x, double shift_y) {
            std::lock_guard<std::mutex> lk(zones_mtx);
            apply_align_shift(zones, shift_x, shift_y);  // F1：全幅 zone 跳過，不塌成 1px
        });

        server.set_status_provider([&]() -> std::string {
            json s;
            s["processed"] = processed;
            s["ai"] = pipe.ai_enabled();
            // 前緣/尾緣健檢 running counters（edge_check 停用時恆 0，收端容忍缺欄故直出）
            s["edge_align_fail"]     = edge_ctr.align_fail.load(std::memory_order_relaxed);
            s["edge_transport_warn"] = edge_ctr.transport_warn.load(std::memory_order_relaxed);
            s["edge_last_drift_pct"] = edge_ctr.last_drift_pct.load(std::memory_order_relaxed);
            std::lock_guard<std::mutex> lk(zones_mtx);
            s["zones"] = zones.size();
            return s.dump();
        });

        if (!server.start()) return 3;
        std::atomic<int64_t> frame_since_ms{0};
        sdwd::Pinger watchdog([&] { return ip_health(server, frame_since_ms); });

        TcpImageSource src(queue);
        FrameHeader hdr;
        std::vector<uint8_t> payload;
        while (src.next_frame(hdr, payload)) {
            sdwd::BusyGuard frame_busy(frame_since_ms);   // watchdog：單張處理計時
            cv::Mat gray(hdr.height, hdr.width, CV_8UC1, payload.data());
            std::string panel = src.current_panel_id();
            std::string name = panel.empty()
                ? ("cam" + std::to_string(hdr.camId) + "_seq" + std::to_string(hdr.frameSeq))
                : panel;
            std::vector<ZoneConfig> z_snapshot;
            { std::lock_guard<std::mutex> lk(zones_mtx); z_snapshot = zones; }
            bool vf = false;  // tcp 串流模式不做 deterministic 驗證
            RecipeSavingConfig saving_cfg = server.saving_config();
            ShareFlags sflags = server.share_flags();
            // SaveSourceImage：copy payload → SourceImageWriter ring（非同步寫磁碟，主路徑不阻塞）。
            if (sflags.save_source_image) {
                src_writer.submit(name, hdr.width, hdr.height,
                                  std::vector<uint8_t>(payload));  // copy（payload 仍供 gray mat 用）
            }
            diag::FrameScene scene = make_scene_params(z_snapshot, name, hdr);
            scene.queue_depth = (int64_t)queue.size();  // 水位快照（進 ring，incident 時可查）
            diag::FlightRecorder::instance().set_scene(scene);  // process 前：抓參數現場
            InspectionResult res = process_image(pipe, z_snapshot, gray, name, false, vf, saving_cfg, machine_optical,
                                                 hdr.sliceIndex);
            res.ioi_list = ioi_for_slice(server.ioi_list(), z_snapshot, gray.rows, hdr.sliceIndex);   // #23 興趣區（LOAD_RECIPE 解析）→ 存圖時裁切
            fill_scene_results(scene, res);
            diag::FlightRecorder::instance().record_frame(scene);  // process 後：補結果
            diag::FlightRecorder::instance().tick_stats(scene.gpu_ms, scene.num_defects,
                                                        scene.queue_depth);
            apply_edge_check(edge_cfg, gray, res, edge_ctr);  // 前緣/尾緣健檢（結果進 JSON 回 Control）
            // TuningRecipe：GPU 跑、結果仍回 TCP，但完全不寫磁碟（量速/調參模式）。
            if (sflags.tuning_recipe) {
                std::cout << "[TuningRecipe] 跳過存圖（結果仍回傳）panel=" << name << "\n";
            } else {
                // 調參(review)：預設只存結果+overlay；SEND_IMAGE_FOR_REVIEW debug=true 時才存全部 patch。
                // save_width/height/max_patches 來自 LOAD_RECIPE recipe_saving（-1 = 向下相容無上限）。
                SaveOptions review_opt = save_opt;
                review_opt.save_patches  = server.review_save_patches();
                review_opt.save_width    = saving_cfg.save_defect_width;
                review_opt.save_height   = saving_cfg.save_defect_height;
                review_opt.max_patches   = saving_cfg.max_save_defect_count;
                ResultSaver::save(res, payload.data(), hdr.width, hdr.height, args.output, args.ip_name, review_opt);
            }
            // 把結果經 TCP 回傳給等待中的 Control（跨機器免共用檔案系統）
            server.deliver_result(name, ResultSaver::to_json(res));
            if (args.test_consumer_delay_ms > 0)
                std::this_thread::sleep_for(std::chrono::milliseconds(args.test_consumer_delay_ms));
            ++processed;
        }
        server.stop();
        std::cout << "[Done] 處理 " << processed << " 張影像\n";

    } else if (args.mode == "bench") {
        // 速度量測：一張圖載入後重複跑 process_image（所有 zone），量純 GPU 與 wall 時間。
        if (args.input.empty()) { std::cerr << "bench 需要 --input\n"; return 1; }
        FileImageSource src(args.input);
        FrameHeader hdr;
        std::vector<uint8_t> payload;
        if (!src.next_frame(hdr, payload)) { std::cerr << "[Bench] 讀不到影像\n"; return 1; }
        cv::Mat gray(hdr.height, hdr.width, CV_8UC1, payload.data());
        const int w = hdr.width, h = hdr.height;
        std::string name = src.current_name();
        bool vf = false;

        std::cout << "[Bench] 影像 " << w << "x" << h << " | zones=" << zones.size()
                  << " | BTH=" << zones[0].BTH << " DTH=" << zones[0].DTH
                  << " pitch=(" << zones[0].pitch_x << "," << zones[0].pitch_y << ")"
                  << " | warmup=" << args.bench_warmup << " iters=" << args.bench_iters
                  << " | ai=" << (pipe.ai_enabled() ? "on" : "off") << "\n";

        auto now = [] { return std::chrono::steady_clock::now(); };
        auto ms = [](auto a, auto b) {
            return std::chrono::duration<double, std::milli>(b - a).count();
        };

        for (int i = 0; i < args.bench_warmup; ++i)
            process_image(pipe, zones, gray, name, false, vf);   // 暖機（吸收 CUDA init/JIT/malloc）

        std::vector<double> gpu, wall;
        gpu.reserve(args.bench_iters); wall.reserve(args.bench_iters);
        int ndef = 0;
        for (int i = 0; i < args.bench_iters; ++i) {
            auto t0 = now();
            InspectionResult res = process_image(pipe, zones, gray, name, false, vf);
            auto t1 = now();
            double g = 0; for (const auto& z : res.zones) g += z.result.process_time_ms;
            gpu.push_back(g);
            wall.push_back(ms(t0, t1));
            ndef = res.total_defects();
        }

        // 含存圖的 wall（full save 到暫存，5 次取樣）
        std::vector<double> wall_save;
        SaveOptions full; full.save_patches = true; full.save_overlay = true;
        for (int i = 0; i < 5; ++i) {
            auto t0 = now();
            InspectionResult res = process_image(pipe, zones, gray, name, false, vf);
            ResultSaver::save(res, payload.data(), w, h, "/tmp/bench_out", args.ip_name, full);
            wall_save.push_back(ms(t0, now()));
        }

        auto rep = [](const char* tag, std::vector<double> v) {
            std::sort(v.begin(), v.end());
            double s = 0; for (double x : v) s += x;
            double mean = s / v.size(), med = v[v.size() / 2];
            double p99 = v[(size_t)std::ceil(0.99 * v.size()) - 1];
            std::printf("  %-22s mean=%.2f  median=%.2f  P99=%.2f  min=%.2f  max=%.2f ms (n=%zu)\n",
                        tag, mean, med, p99, v.front(), v.back(), v.size());
        };
        std::cout << "[Bench] 缺陷數=" << ndef << "\n";
        rep("gpu_ms(cudaEvent)", gpu);
        rep("wall_ms(no save)", wall);
        rep("wall_ms(incl save)", wall_save);

        std::sort(gpu.begin(), gpu.end());
        double g_med = gpu[gpu.size() / 2];
        double total_s = 1110.0 * g_med / 1000.0;
        std::printf("[Bench] 容量換算：1110 張 × %.2fms(gpu median) = %.1f s/面板"
                    "（30s 節拍）→ N_spark = ceil(%.2f) = %d\n",
                    g_med, total_s, total_s / 30.0, (int)std::ceil(total_s / 30.0));

    } else if (args.mode == "rdma-validate") {
#ifndef CFAOI_HAS_RDMA
        std::cerr << "[rdma-validate] 未編譯 RDMA（找不到 libibverbs），無法使用此模式\n";
        return 1;
#else
        // ── Step 3 驗證模式：N-slot RDMA ring buffer + credit 背壓 ──────────────
        // 1. 連續流：Grab 連送 100+ 幀，IP N-slot 連續接，CRC 全對
        // 2. 背壓：--test-consumer-delay-ms → credit 耗盡 → Grab poll_one() 阻塞
        // 3. slot race：繞回（seq>N）時 CRC 仍正確
        // 4. flight_recorder：CRC/magic 驗證失敗 → frame_validation incident
        //    （credit 水位無低水位 incident——credit 隱含在 post_recv 深度，無法廉價觀測；
        //      塞車徵兆改由 scene.queue_depth + stats line 的 queue_peak 提供）
        // ────────────────────────────────────────────────────────────────────────

        // max_payload = 一幀最大 payload（以 INI/recipe 的 width×height 估算）
        const uint32_t img_w = (base.width  > 0) ? (uint32_t)base.width  : 8192u;
        const uint32_t img_h = (base.height > 0) ? (uint32_t)base.height : 5000u;
        const uint32_t max_payload = img_w * img_h;

        FrameQueue queue;
        // FrameQueue 上限：--max-queue-size 或 2×rdma_slots（rdma-validate 不需太大）
        {
            const size_t n = args.max_queue_size > 0
                ? (size_t)args.max_queue_size
                : std::max<size_t>(2, (size_t)args.rdma_slots * 2);
            queue.set_max_size(n);
            std::cout << "[rdma-validate] FrameQueue 上限=" << n << " 幀"
                      << "  rdma_slots=" << args.rdma_slots
                      << "  bind=" << args.rdma_bind << ":" << args.rdma_port << "\n";
        }

        FrameHeader hdr;
        std::vector<uint8_t> payload;
        std::atomic<uint64_t> ok_count{0}, err_count{0};
        uint64_t last_seq = UINT64_MAX;

        // 8200 於 rdma 模式亦開（Step 4/5 前置）：串流期間 Control 心跳/狀態查詢要通，
        // 否則相機一開 IP 燈就紅。影像注入命令擋掉（來源是 RDMA）；本模式無檢測管線 →
        // LOAD_RECIPE 誠實 ERR。
        // ⚠️ 必須在 rdma_src.init() **之前** start（rdma-validate 的 init 會阻塞等 Grab；rdma-process 只 listen 就返回）
        // 的 RDMA 連線；若 8200 排在其後，IP 起動到 Grab ARM 之間心跳連不上（實測 refused）。
        ControlServer ctrl_srv(args.control_port, queue);
        ctrl_srv.set_image_ingest_enabled(false);
        ctrl_srv.set_output_dir(args.output);
        ctrl_srv.set_load_recipe_handler(
            [](const std::string&, const std::string&, const std::string&, std::string& err) {
                err = "rdma-validate 模式無檢測管線，LOAD_RECIPE 不適用（用 rdma-process）";
                return false;
            });
        ctrl_srv.set_status_provider([&]() -> std::string {
            json s;
            s["mode"] = "rdma-validate";
            s["recv_ok"]  = ok_count.load();
            s["recv_err"] = err_count.load();
            s["queue"] = queue.size();
            return s.dump();
        });
        if (!ctrl_srv.start()) return 3;

        RdmaImageSource rdma_src;
        if (!rdma_src.init(args.rdma_bind, args.rdma_port,
                           args.rdma_slots, max_payload, queue)) {
            std::cerr << "[rdma-validate] RDMA 初始化失敗\n";
            return 3;
        }

        while (rdma_src.next_frame(hdr, payload)) {
            // 驗收：seq 必須遞增（RC QP 保序）
            if (last_seq != UINT64_MAX && hdr.frameSeq != last_seq + 1) {
                fprintf(stderr, "[rdma-validate] ERR seq 跳躍：expected=%llu got=%llu\n",
                        (unsigned long long)(last_seq + 1),
                        (unsigned long long)hdr.frameSeq);
                ++err_count;
            }
            last_seq = hdr.frameSeq;

            // 二次驗 CRC（rdma_source 已驗過一次；此處再驗確認 payload copy 正確）
            // ⚠️ CFAOI_RDMA_NOCRC=1 時送端把 crc32 填 0（不是「CRC 剛好是 0」），此處必須一併跳過，
            // 否則每一幀都會誤報二次 CRC 失敗（實測 ok=0 err=160，看起來像資料全壞，其實是誤報）。
            static const bool s_nocrc = std::getenv("CFAOI_RDMA_NOCRC") != nullptr;
            uint32_t crc2 = s_nocrc ? hdr.crc32 : crc32_ieee(payload.data(), hdr.payloadBytes);
            if (crc2 != hdr.crc32) {
                fprintf(stderr, "[rdma-validate] ERR 二次 CRC 失敗 seq=%llu"
                        " slot=%llu（got=0x%08x want=0x%08x）\n",
                        (unsigned long long)hdr.frameSeq,
                        (unsigned long long)(hdr.frameSeq % args.rdma_slots),
                        crc2, hdr.crc32);
                FR_RECORD_INCIDENT("rdma_validate",
                    "double-check crc seq=" + std::to_string(hdr.frameSeq));
                ++err_count;
            } else {
                ++ok_count;
                if (ok_count <= 5 || ok_count % 20 == 0)
                    printf("[rdma-validate] seq=%-6llu slot=%-2llu  CRC=OK  ok/err=%llu/%llu\n",
                           (unsigned long long)hdr.frameSeq,
                           (unsigned long long)(hdr.frameSeq % args.rdma_slots),
                           (unsigned long long)ok_count,
                           (unsigned long long)err_count);
            }

            if (args.test_consumer_delay_ms > 0)
                std::this_thread::sleep_for(
                    std::chrono::milliseconds(args.test_consumer_delay_ms));

            ++processed;
        }

        rdma_src.stop();
        ctrl_srv.stop();
        printf("[rdma-validate] 完成：ok=%llu err=%llu total=%llu\n",
               (unsigned long long)ok_count,
               (unsigned long long)err_count,
               (unsigned long long)processed);
        if (err_count > 0) {
            std::cerr << "[rdma-validate] ✗ 有 " << err_count << " 幀錯誤，驗證失敗\n";
            return 4;
        }
        std::cout << "[rdma-validate] ✓ 全部 " << ok_count << " 幀 CRC 正確\n";
#endif  // CFAOI_HAS_RDMA

    } else if (args.mode == "rdma-process") {
#ifndef CFAOI_HAS_RDMA
        std::cerr << "[rdma-process] 未編譯 RDMA（找不到 libibverbs），無法使用此模式\n";
        return 1;
#else
        // ── 檔案→RDMA 回放「運算」模式（Gap #27 收端 / Gap #17 離線子集）────────────
        // RdmaImageSource → FrameQueue → process_image（AOI）→ ResultSaver，與 offline-tcp 同處理路徑；
        // 來源換 RDMA、配方靜態載入（--recipe/--ini）。塞車監控：每幀 proc_ms + FrameQueue 深度 + 背壓幀數。
        // CRC 已於 rdma_source recv_thread（push 前）驗過，此處不重驗。
        const uint32_t img_w = (base.width  > 0) ? (uint32_t)base.width  : 8192u;
        const uint32_t img_h = (base.height > 0) ? (uint32_t)base.height : 5000u;
        const uint32_t max_payload = img_w * img_h;

        FrameQueue queue;
        {
            const size_t n = args.max_queue_size > 0
                ? (size_t)args.max_queue_size
                : std::max<size_t>(2, (size_t)args.rdma_slots * 2);
            queue.set_max_size(n);
            std::cout << "[rdma-process] FrameQueue 上限=" << n << " 幀  rdma_slots="
                      << args.rdma_slots << "  bind=" << args.rdma_bind << ":" << args.rdma_port
                      << "  zones=" << zones.size() << "\n";
        }

        // 生產（inline）存圖策略：0 缺陷的幀不寫 overlay。
        // 8160×5000×3ch PNG 實測 406–410ms/幀 = GPU 檢測(7.3ms) 的 56 倍 → 逐幀存上限僅 2.4 幀/s，
        // 而 37 台 @12kHz 需要 88.8 幀/s。0 缺陷的 overlay 只是原圖加空白疊圖、無資訊量。
        // --overlay-always 可還原逐幀存（僅供偵錯）；offline-file/offline-tcp 調參路徑不受影響。
        SaveOptions rdma_save_opt = save_opt;
        rdma_save_opt.overlay_on_defect_only = !args.overlay_always;
        std::cout << "[rdma-process] overlay 策略："
                  << (args.overlay_always ? "逐幀存（--overlay-always；生產不建議）"
                                          : "僅有缺陷時存（0 缺陷跳過，省 ~410ms/幀）")
                  << "\n";
        // overlay 改背景寫（OverlayWriter）：主迴圈 save() 不畫 overlay，存完 ResultInfo/小圖後
        // 把 payload buffer 整塊 move 給背景（零拷貝），寫完交還 FrameQueue 池。
        // 宣告在 queue 之後 → 解構順序先停 writer 再拆 queue（recycle 回呼引用 queue）。
        const bool overlay_async = rdma_save_opt.save_overlay && args.overlay_threads > 0;
        OverlayWriter overlay_writer(
            overlay_async ? (unsigned)args.overlay_threads : 1u,
            (unsigned)std::max(1, args.overlay_inflight),
            [&queue](std::vector<uint8_t>&& b) { queue.recycle(std::move(b)); });
        if (overlay_async) {
            rdma_save_opt.save_overlay = false;   // 主迴圈不寫；改由下方 try_submit
            std::cout << "[rdma-process] overlay 背景寫檔：" << args.overlay_threads << " 緒（nice 10）"
                      << "  上限 " << args.overlay_inflight << " 幀 in-flight（滿了略過該張 overlay）\n";
        } else if (rdma_save_opt.save_overlay) {
            std::cout << "[rdma-process] ⚠ --overlay-threads 0：overlay 同步寫（會卡檢測主迴圈 ~1s/張）\n";
        }
        // 缺陷小圖 / IOI 背景寫（AsyncImageWriter）：同 overlay，宣告在 queue 之後（recycle 回呼引用 queue）。
        // IOI 幀 payload 整塊 move 給 writer（零拷貝），寫完交還 FrameQueue 池。
        const bool save_async = args.async_save_threads > 0;
        AsyncImageWriter save_writer(
            save_async ? (unsigned)args.async_save_threads : 1u,
            (size_t)std::max(64, args.async_save_mb) << 20, args.save_drop_when_full,
            [&queue](std::vector<uint8_t>&& b) { queue.recycle(std::move(b)); });
        if (save_async) {
            rdma_save_opt.async = &save_writer;
            std::cout << "[rdma-process] 缺陷小圖/IOI 背景寫檔：" << args.async_save_threads << " 緒（nice 10）"
                      << "  上限 " << std::max(64, args.async_save_mb) << " MB  滿了"
                      << (args.save_drop_when_full ? "略過該檔（--save-drop-when-full）" : "等待（不丟檔）") << "\n";
        } else {
            std::cout << "[rdma-process] ⚠ --async-save-threads 0：缺陷小圖/IOI 同步寫（IOI 會卡主迴圈）\n";
        }
        std::atomic<unsigned> align_held_now{0}, align_held_peak{0};   // per-cam 對位等待幀（GET_STATUS）
        // 連續爆點停算計數（status provider 引用 → 宣告在它之前）
        std::atomic<uint64_t> flood_trips{0}, flood_skipped{0};
        std::cout << "[rdma-process] 連續爆點停算："
                  << (args.flood_skip_after > 0
                          ? "同一台本片連續 " + std::to_string(args.flood_skip_after) +
                                " 張 ≥ MaxDefectCountPass（未設 = " + std::to_string(kFloodThresholdDefault) +
                                "）→ 本片剩餘幀停算判 NG"
                          : std::string("關閉（--flood-skip-after 0）"))
                  << "\n";

        // 8200 於 rdma 模式亦開（Step 4/5 前置）：串流期間 Control 心跳/LOAD_RECIPE 預熱/
        // CHECK·SET_ALIGN/CF_GET_RESULT（LIST_DEFECT_FOLDERS 鏈）都要通。
        // 影像注入命令擋掉（來源是 RDMA，混入會弄壞 seq/遺失對帳）。
        // ⚠️ 必須在 rdma_src.init() **之前** start（rdma-validate 的 init 會阻塞等 Grab；rdma-process 只 listen 就返回）
        // 的 RDMA 連線；若 8200 排在其後，IP 起動到 Grab ARM 之間心跳連不上（實測 refused）。
        RdmaImageSource rdma_src;                // 先宣告（status provider 引用；計數器 pre-init 安全為 0）
        // 佇列塞車統計（status provider 讀，主迴圈寫 → atomic；斷線不結束行程後「完成」行不再出現，改從 GET_STATUS 看）
        std::atomic<size_t> st_max_queue_depth{0}, st_backpressure_hits{0};
        std::mutex zones_mtx;                    // LOAD_RECIPE 可在串流中更新 zones（含 cam_zones）
        // per-cam 配方（LOAD_RECIPE cam_recipes）：camId → 該台 zones；沒有的台用預設 zones。
        // 每次 LOAD_RECIPE 整表覆寫（沒帶 = 清空）；zones_mtx 保護。
        std::map<int, std::vector<ZoneConfig>> cam_zones;
        // per-cam 對位（LOAD_RECIPE cam_goldens）：每台每片最近一次結果（GET_STATUS 用）；zones_mtx 保護。
        // 只有 ctrl_srv 有該台對位設定的台才會出現在表內 → 沒帶 cam_goldens 時恆空。
        struct CamAlignState {
            uint32_t panel = 0;          // 本片 panelId
            bool attempted = false;      // 本片已在 Mark slice 試過（成功/失敗都算，每片只算一次）
            bool ok = false;
            int slice = -1;              // 跑對位的 slice
            double shift_x = 0.0, shift_y = 0.0, score = 0.0, angle_deg = 0.0;
            std::string error;
        };
        std::map<int, CamAlignState> cam_align_state;
        std::atomic<bool> recipe_loaded{false};  // 首次 LOAD_RECIPE 後改用 server 的 saving/ioi 設定
        // 每台本片收圖報告（GET_STATUS panel_report，2026-12-05）：Control 在 CF_GET_RESULT 據此判「待確認」
        // （缺張 received < total_slice、收圖遺失、未對位）。結果不可信的片不可回乾淨 PASS。
        struct CamPanelReport {
            uint32_t panel = 0; int total_slice = 0; int received = 0; int last_slice = -1;
            int lost_frames = 0; bool flood_skipped = false;
            long cand_max = 0;     // 本片各張「過濾前候選數」最大值（觀測用；候選異常多 → Control 提醒）
        };
        std::map<uint16_t, CamPanelReport> cam_panel_rep;
        std::mutex panel_rep_mtx;
        std::string loaded_recipe, loaded_panel;   // 最近一次成功的 LOAD_RECIPE（zones_mtx 保護）
        // 啟動時間：Control 看到它變了 = IP 重啟過（watchdog / 當機）→ 自動重送目前配方（重啟後回到 CLI 預設配方）
        const int64_t started_at = std::chrono::duration_cast<std::chrono::seconds>(
            std::chrono::system_clock::now().time_since_epoch()).count();
        ControlServer ctrl_srv(args.control_port, queue);
        ctrl_srv.set_image_ingest_enabled(false);
        ctrl_srv.set_ai_enabled(pipe.ai_enabled());
        ctrl_srv.set_output_dir(args.output);
        // 存原圖（LOAD_RECIPE share_flags.save_source_image；Control「自動調整 → 存原圖」）：raw Mono8 非同步寫
        // <output>/source/P{panelId}_CCD{camId}_S{slice}-{total}_Q{seq}_{W}x{H}_source.bin（ingest_source.py 轉成調參輸入）。
        // 2026-12-04 前 rdma-process 沒接這段（只有 offline-tcp 有）→ 旗標設了也不存。ring 滿 → drop + incident，主路徑不阻塞。
        SourceImageWriter src_writer;
        {
            const size_t frame_bytes = (size_t)(base.width > 0 ? base.width : 8192) * (size_t)(base.height > 0 ? base.height : 5000);
            size_t host_avail = 0;                                   // MemAvailable（含可回收的 page cache；freeram 會偏小）
            {
                std::ifstream mi("/proc/meminfo");
                std::string k; size_t v = 0; std::string unit;
                while (mi >> k >> v >> unit) if (k == "MemAvailable:") { host_avail = v * 1024; break; }
            }
            const size_t n_src = args.max_src_ring_size > 0
                ? (size_t)args.max_src_ring_size
                : std::max<size_t>(2, std::min<size_t>(host_avail / 4 / frame_bytes, 32));
            src_writer.init(n_src, args.output, frame_bytes, args.test_source_writer_delay_ms);
        }
        SourceSaveGuard src_guard(args.output);                      // 存滿 N 趟 / 硬碟剩 15% 自動停
        ctrl_srv.set_source_status([&src_guard] { return src_guard.status(); });
        ctrl_srv.set_load_recipe_handler(
            [&](const std::string& recipe, const std::string& recipe_xml,
                const std::string& panel, std::string& err) -> bool {
                try {
                    auto z = recipe_xml.empty()
                        ? ZoneConfigAdapter::from_recipe_xml(recipe, base)
                        : ZoneConfigAdapter::from_recipe_xml_content(recipe_xml, base);
                    // per-cam 配方：全部台解析成功才一起換上；任一台失敗 → 整筆 ERR（寫明哪一台），不半套用
                    std::map<int, std::vector<ZoneConfig>> cz;
                    std::string cam_list;
                    for (const auto& kv : ctrl_srv.cam_recipe_xmls()) {
                        char ipn[16];
                        std::snprintf(ipn, sizeof(ipn), "IP%02d", kv.first);
                        try {
                            cz[kv.first] = ZoneConfigAdapter::from_recipe_xml_content(kv.second, base);
                        } catch (const std::exception& e) {
                            throw RecipeError("cam_recipes camId " + std::to_string(kv.first) +
                                              "（" + ipn + "）配方解析失敗：" + e.what());
                        }
                        cam_list += (cam_list.empty() ? "" : ",") + std::string(ipn);
                    }
                    // 偵測參數跟著配方：detect → 預設 zones；cam_detect → 該台 zones（cam_detect 有、cam_recipes 沒有的台 → 警告忽略）
                    DetectOpts dopt;
                    const bool has_det = ctrl_srv.default_detect_opts(dopt);
                    if (has_det) apply_detect(z, dopt);
                    int n_det = 0;
                    for (const auto& kv : ctrl_srv.cam_detect_opts()) {
                        auto it = cz.find(kv.first);
                        if (it == cz.end()) {
                            std::cerr << "[rdma-process] ⚠ cam_detect camId " << kv.first << " 沒有對應的 cam_recipes → 忽略\n";
                            continue;
                        }
                        apply_detect(it->second, kv.second);
                        ++n_det;
                    }
                    const size_t n_cam = cz.size();
                    std::lock_guard<std::mutex> lk(zones_mtx);
                    zones = std::move(z);
                    cam_zones = std::move(cz);
                    recipe_loaded = true;
                    loaded_recipe = recipe;
                    loaded_panel = panel;
                    std::cout << "[rdma-process] LOAD_RECIPE "
                              << (recipe_xml.empty() ? ("'" + recipe + "'") : "(inline xml)")
                              << " panel=" << panel << " → " << zones.size() << " zones；per-cam 配方 "
                              << n_cam << " 台" << (n_cam ? "（" + cam_list + "）" : std::string())
                              << "；偵測參數 預設 " << (has_det ? "配方帶" : "CLI") << "、每台 " << n_det << " 台"
                              << "\n";
                    diag::FlightRecorder::instance().record_recipe(
                        (recipe_xml.empty() ? recipe : recipe + " (inline xml)") +
                            " panel=" + panel + " per_cam=" + std::to_string(n_cam) +
                            (n_cam ? " [" + cam_list + "]" : std::string()),
                        zones_to_snaps(zones));
                    return true;
                } catch (const RecipeError& e) {
                    err = e.what();
                    FR_RECORD_INCIDENT("recipe_load", err);
                    return false;
                }
            });
        ctrl_srv.set_set_align_handler([&](double shift_x, double shift_y) {
            const std::set<int> self_align = ctrl_srv.cam_align_cams();   // 先取（不在 zones_mtx 內拿另一把鎖）
            std::lock_guard<std::mutex> lk(zones_mtx);
            apply_align_shift(zones, shift_x, shift_y);  // F1：全幅 zone 跳過，不塌成 1px
            for (auto& kv : cam_zones)                   // per-cam 同步套回；有自己對位（cam_goldens）的台不覆寫
                if (!self_align.count(kv.first)) apply_align_shift(kv.second, shift_x, shift_y);
        });
        ctrl_srv.set_status_provider([&]() -> std::string {
            json s;
            s["mode"] = "rdma-process";
            s["processed"] = processed;
            s["ai"] = pipe.ai_enabled();
            s["queue"] = queue.size();
            s["recv_ok"]  = rdma_src.recv_ok();
            s["recv_err"] = rdma_src.recv_err();
            s["rdma_connected"] = rdma_src.connected();      // 目前有沒有送端連著
            s["rdma_conns"]     = rdma_src.conn_count();     // 本行程累計接受幾條連線
            s["rdma_rejected"]  = rdma_src.rejected();       // 服務中被拒絕的連線請求
            s["queue_max"]          = queue.max_size();
            s["queue_peak"]         = st_max_queue_depth.load();   // 行程啟動以來佇列最高水位
            s["backpressure_hits"]  = st_backpressure_hits.load(); // 取幀時佇列仍滿的次數（送端正被背壓）
            s["edge_align_fail"]     = edge_ctr.align_fail.load(std::memory_order_relaxed);
            s["edge_transport_warn"] = edge_ctr.transport_warn.load(std::memory_order_relaxed);
            s["edge_last_drift_pct"] = edge_ctr.last_drift_pct.load(std::memory_order_relaxed);
            {
                const auto ov = overlay_writer.stats();
                s["overlay_written"]  = ov.written;
                s["overlay_dropped"]  = ov.dropped;
                s["overlay_inflight"] = ov.inflight;
                const auto sw = save_writer.stats();
                s["save_async_written"]  = sw.written;
                s["save_async_failed"]   = sw.failed;
                s["save_async_dropped"]  = sw.dropped;
                s["save_async_queued"]   = sw.queued;
                s["save_async_peak"]     = sw.peak;
                s["save_async_peak_mb"]  = sw.peak_mb;
                s["save_async_waits"]    = sw.waits;
                s["save_async_wait_ms"]  = sw.wait_ms;
                s["align_held"]          = align_held_now.load();
                s["align_held_peak"]     = align_held_peak.load();
            }
            s["flood_trips"]   = flood_trips.load();
            s["flood_skipped"] = flood_skipped.load();
            s["started_at"]    = started_at;
            s["recipe_loaded"] = recipe_loaded.load();
            {
                std::lock_guard<std::mutex> pl(panel_rep_mtx);
                json pr = json::object();
                for (const auto& kv : cam_panel_rep) {
                    const auto& r = kv.second;
                    pr[std::to_string(kv.first)] = {
                        {"panel", r.panel}, {"total_slice", r.total_slice}, {"received", r.received},
                        {"last_slice", r.last_slice}, {"lost_frames", r.lost_frames},
                        {"flood_skipped", r.flood_skipped}, {"cand_max", r.cand_max},
                    };
                }
                s["panel_report"] = pr;
            }
            std::lock_guard<std::mutex> lk(zones_mtx);
            s["recipe"]   = loaded_recipe;
            s["panel_id"] = loaded_panel;
            s["zones"] = zones.size();
            s["cam_recipes"] = cam_zones.size();   // per-cam 配方台數（0 = 全部用預設配方）
            if (!cam_align_state.empty()) {        // per-cam 對位最近一次結果（沒帶 cam_goldens → 不出此欄）
                json ca = json::object();
                for (const auto& kv : cam_align_state) {
                    const auto& st = kv.second;
                    json o;
                    o["panel"]     = st.panel;
                    o["attempted"] = st.attempted;
                    o["ok"]        = st.ok;
                    o["slice"]     = st.slice;
                    o["shift_x"]   = st.shift_x;
                    o["shift_y"]   = st.shift_y;
                    o["score"]     = st.score;
                    o["angle_deg"] = st.angle_deg;
                    if (!st.error.empty()) o["error"] = st.error;
                    ca[std::to_string(kv.first)] = o;
                }
                s["cam_align"] = ca;
            }
            return s.dump();
        });
        if (!ctrl_srv.start()) return 3;
        // watchdog 在 rdma init 之前就起；等 Grab 連線 / 斷線後等下一條都是正常閒置（健康）
        std::atomic<int64_t> frame_since_ms{0};
        sdwd::Pinger watchdog([&] { return ip_health(ctrl_srv, frame_since_ms); });

        // 2026-12-07：斷線後回去等下一條連線（行程、8200、配方、每片紀錄都保留；不再觸發 Control P10 / 結果索引不會掉）
        if (!rdma_src.init(args.rdma_bind, args.rdma_port,
                           args.rdma_slots, max_payload, queue,
                           /*reconnect=*/!args.rdma_exit_on_disconnect)) {
            std::cerr << "[rdma-process] RDMA 初始化失敗\n";
            return 3;
        }

        FrameHeader hdr;
        std::vector<uint8_t> payload;
        bool verify_failed = false;
        double sum_proc_ms = 0.0, max_proc_ms = 0.0;
        size_t max_queue_depth = 0, backpressure_hits = 0;
        std::map<uint16_t, long> edge_leading_state;   // 逐 slice edge_check：per-cam slice0 前緣

        // ── 收圖遺失追蹤（非 ECC 記憶體 + 軟體 bug 的最後一道防線）────────────────
        // 被丟棄的幀不會進 FrameQueue，若不追蹤，上位機會拿到「看似正常的 PASS」，
        // 但其中一段影像根本沒進檢測 = 靜默漏檢。
        // per-cam 累計本片遺失；slice0 抵達 = 新的一片開始 → 歸零。
        std::map<uint16_t, FrameLossInfo> loss_by_cam;
        // 連續爆點停算：per-cam 本片狀態。新的一片 = panelId 變了（每次 CF_LOAD_RECIPE 換片）
        // 或 slice0 抵達（frames_per_panel>0 時）。連續模式（totalSlice=1）只靠 panelId 換片歸零。
        struct FloodState { uint32_t panel = 0; int consecutive = 0; bool tripped = false; };
        std::map<uint16_t, FloodState> flood_by_cam;
        uint64_t last_seq_seen = 0;      // 0 = 尚未收過任何幀
        uint64_t total_lost = 0;
        std::set<uint64_t> bypass_logged;   // (camId, panelId) 已印過「略過」的組合（每片每台只印一次）
        uint64_t bypassed_frames = 0;
        auto t_start = std::chrono::steady_clock::now();

        // CFAOI_PROF：主迴圈分段計時（每張一行 [LOOP]；未設時只多 bool 判斷）
        using lclk = std::chrono::steady_clock;
        auto lms = [](lclk::time_point a, lclk::time_point b) { return std::chrono::duration<double, std::milli>(b - a).count(); };
        lclk::time_point lp_end = lclk::now();
        // ── per-cam 對位背景化（--align-threads，2026-12-04）──────────────────────────────
        // 同步版：每台 Mark 所在 slice 在主迴圈跑 run_align（~51 ms）→ 75 台 = 3.8 s 全擋在 slice 0。
        // 背景版：該張交給對位緒，**該台**這張與之後的幀先排在 per-cam 等待佇列（payload move 出來，不佔 FrameQueue 槽），
        // 對位完成 → 套平移 → 依序處理；其他台照常。語意同同步版（先對位、本 slice 起用平移後的 ROI；失敗不平移、記 incident）。
        // 等待幀總數上限 --align-hold-max（滿了主迴圈等對位完成，= 退回同步行為）。
        struct HeldFrame {
            FrameHeader hdr;
            std::vector<uint8_t> payload;
            size_t depth = 0;
            FrameLossInfo loss;          // 收圖當下的遺失快照
            bool gated = false;          // true = 這張就是觸發對位的那張（完成後不再過對位閘）
            lclk::time_point t_recv;
        };
        struct AlignDone { int cam; uint32_t panel; uint16_t slice; AlignResult ar; };
        struct AlignJob  { int cam; uint32_t panel; uint16_t slice; cv::Mat win; AlignRoiConfig cfg; };
        std::map<int, std::deque<HeldFrame>> held_by_cam;
        std::set<int> align_pending;
        size_t held_now = 0;
        uint64_t align_async_n = 0, align_calls = 0, align_hold_waits = 0;
        double align_hold_wait_ms = 0.0, align_max_ms = 0.0, align_sum_ms = 0.0;
        std::mutex align_mtx;
        std::condition_variable align_cv;
        std::deque<AlignJob> align_jobs;
        std::deque<AlignDone> align_done;
        bool align_stop = false;
        std::vector<std::thread> align_pool;
        for (int i = 0; i < args.align_threads; ++i)
            align_pool.emplace_back([&] {
                for (;;) {
                    AlignJob j;
                    {
                        std::unique_lock<std::mutex> lk(align_mtx);
                        align_cv.wait(lk, [&] { return align_stop || !align_jobs.empty(); });
                        if (align_jobs.empty()) return;
                        j = std::move(align_jobs.front());
                        align_jobs.pop_front();
                    }
                    const auto ta = lclk::now();
                    AlignResult ar = run_align(j.win, j.cfg);
                    const double ms = lms(ta, lclk::now());
                    {
                        std::lock_guard<std::mutex> lk(align_mtx);
                        align_done.push_back(AlignDone{j.cam, j.panel, j.slice, std::move(ar)});
                        ++align_calls;
                        align_sum_ms += ms;
                        if (ms > align_max_ms) align_max_ms = ms;
                    }
                    align_cv.notify_all();
                    queue.wake();   // 主迴圈可能卡在 pop：叫醒它處理等待中的幀
                }
            });
        if (args.align_threads > 0)
            std::cout << "[rdma-process] per-cam 對位背景：" << args.align_threads << " 緒，等待幀上限 "
                      << args.align_hold_max << "（滿了主迴圈等對位）\n";
        else
            std::cout << "[rdma-process] per-cam 對位同步（--align-threads 0）\n";

        // 對位結果套進該台狀態（同步版原樣：OK → 平移 cam_zones、印 [cam-align]；失敗 → 不平移、incident）
        auto apply_align = [&](int cam, uint32_t panel, uint16_t slice, const AlignResult& ar) {
            std::lock_guard<std::mutex> lk(zones_mtx);
            CamAlignState& st = cam_align_state[cam];
            st.attempted = true;
            st.ok        = ar.ok;
            st.slice     = (int)slice;
            st.score     = ar.score;
            st.angle_deg = ar.angle_deg;
            st.shift_x   = ar.ok ? ar.shift_x : 0.0;
            st.shift_y   = ar.ok ? ar.shift_y : 0.0;
            st.error     = ar.error_msg;
            if (ar.ok) {
                auto cit = cam_zones.find(cam);
                if (cit != cam_zones.end()) apply_align_shift(cit->second, ar.shift_x, ar.shift_y);
                printf("[cam-align] CCD%02d panel=%u slice=%u shift=(%.2f,%.2f) score=%.3f angle=%.1f°\n",
                       cam, (unsigned)panel, (unsigned)slice,
                       ar.shift_x, ar.shift_y, ar.score, ar.angle_deg);
            } else {
                const std::string msg = "CCD" + std::to_string(cam) + " panel=" +
                    std::to_string(panel) + " slice=" + std::to_string(slice) +
                    " → 不平移：" + ar.error_msg;
                fprintf(stderr, "[cam-align] ⚠ %s\n", msg.c_str());
                FR_RECORD_INCIDENT("cam_align_fail", msg);
            }
        };

        // 對位閘（LOAD_RECIPE cam_goldens；該台 cam_recipes 的 <M_AlignRoi>）：
        //   新的一片（panelId 換 / slice0）→ 清該台 shift；收到含 ReferY 的 slice 時在 slice 內
        //   (ReferX, ReferY − slice×H) 周圍 SearchW×H 匹配 → OK 則平移該台 cam_zones（本 slice 起生效），
        //   失敗/分數低 → 不平移、記錄（GET_STATUS cam_align + incident）。沒帶 cam_goldens → 整段不執行。
        // 回傳 true = 已交背景對位（這張要等）；false = 可以直接處理（不需對位 / 同步已做完）。
        auto align_gate = [&](const FrameHeader& h, const cv::Mat& g) -> bool {
            AlignRoiConfig acfg;
            const int cam = (int)h.camId;
            if (!ctrl_srv.cam_align_config(cam, acfg)) return false;
            auto clear_shift = [](std::vector<ZoneConfig>& zs) {
                for (auto& z : zs)
                    z.aligned_start_x = z.aligned_start_y = z.aligned_end_x = z.aligned_end_y = -1;
            };
            const int H = (int)h.height;
            const int mark_slice = (acfg.refer_y >= 0 && H > 0) ? acfg.refer_y / H : -1;
            bool run_now = false;
            {
                std::lock_guard<std::mutex> lk(zones_mtx);
                CamAlignState& st = cam_align_state[cam];
                if (st.panel != h.panelId || (h.totalSlice > 1 && h.sliceIndex == 0)) {
                    st = CamAlignState{};
                    st.panel = h.panelId;
                    auto cit = cam_zones.find(cam);
                    if (cit != cam_zones.end()) clear_shift(cit->second);
                }
                run_now = !st.attempted && (int)h.sliceIndex == mark_slice;
            }
            if (!run_now) return false;
            // 搜尋窗中心 = Refer（不變式 F2）：超出本張的部分以 BORDER_REPLICATE 補，維持 SearchW×H
            const int sw = acfg.search_width, sh = acfg.search_height;
            const int cx = acfg.refer_x, cy = acfg.refer_y - (int)h.sliceIndex * H;
            const cv::Rect want(cx - sw / 2, cy - sh / 2, sw, sh);
            const cv::Rect in = want & cv::Rect(0, 0, g.cols, g.rows);
            AlignResult ar;
            if (sw <= 0 || sh <= 0 || in.area() <= 0) {
                ar.error_msg = "align_failed: search window outside slice";
                apply_align(cam, h.panelId, h.sliceIndex, ar);
                return false;
            }
            cv::Mat win;   // copyMakeBorder 產生獨立的一塊 → 背景用不依賴 payload
            cv::copyMakeBorder(g(in), win,
                               in.y - want.y, want.br().y - in.br().y,
                               in.x - want.x, want.br().x - in.br().x,
                               cv::BORDER_REPLICATE);
            if (args.align_threads <= 0) {
                const auto ta = lclk::now();
                ar = run_align(win, acfg);
                const double ms = lms(ta, lclk::now());
                ++align_calls;
                align_sum_ms += ms;
                if (ms > align_max_ms) align_max_ms = ms;
                apply_align(cam, h.panelId, h.sliceIndex, ar);
                return false;
            }
            {
                std::lock_guard<std::mutex> lk(align_mtx);
                align_jobs.push_back(AlignJob{cam, h.panelId, h.sliceIndex, std::move(win), std::move(acfg)});
            }
            align_cv.notify_all();
            align_pending.insert(cam);
            ++align_async_n;
            return true;
        };

        auto process_now = [&](const FrameHeader& hdr, std::vector<uint8_t>& payload, size_t depth,
                               const FrameLossInfo& loss_snap, lclk::time_point lp0, double lp_wait,
                               lclk::time_point lp_src, lclk::time_point lp_align) {
            sdwd::BusyGuard frame_busy(frame_since_ms);   // watchdog：單張處理計時
            lclk::time_point lp_snap{}, lp_proc{}, lp_ioi{}, lp_fr{}, lp_edge{}, lp_save{};
            cv::Mat gray(hdr.height, hdr.width, CV_8UC1, payload.data());
            char nm[40];
            std::snprintf(nm, sizeof(nm), "CCD%02u_%06llu",
                          (unsigned)hdr.camId, (unsigned long long)hdr.frameSeq);
            const std::string name = nm;
                // 該台有 per-cam 配方（LOAD_RECIPE cam_recipes）→ 用該台 zones；否則預設 zones
            std::vector<ZoneConfig> z_snapshot;
            {
                std::lock_guard<std::mutex> lk(zones_mtx);
                auto cit = cam_zones.find((int)hdr.camId);
                z_snapshot = (cit != cam_zones.end()) ? cit->second : zones;
            }
            // LOAD_RECIPE 過 → 用 server 解析的 saving/ioi（CF_ 鏈）；否則維持 CLI 靜態載入
            RecipeSavingConfig frame_saving_cfg =
                recipe_loaded.load() ? ctrl_srv.saving_config() : cli_saving_cfg;
            diag::FrameScene scene = make_scene_params(z_snapshot, name, hdr);
            scene.queue_depth = (int64_t)depth;   // 水位快照（原漏填 → incident 時查不到塞車徵兆）
            diag::FlightRecorder::instance().set_scene(scene);
            // 爆點門檻 = 配方 MaxDefectCountPass（≥0 才算有設），否則預設 1000（與 Control 配方預設一致）
            const int flood_thr = frame_saving_cfg.max_defect_count_pass >= 0
                                      ? frame_saving_cfg.max_defect_count_pass : kFloodThresholdDefault;
            FloodState& fst = flood_by_cam[hdr.camId];
            if (fst.panel != hdr.panelId || (hdr.totalSlice > 1 && hdr.sliceIndex == 0))
                fst = FloodState{hdr.panelId};
            auto t0 = std::chrono::steady_clock::now();
            if (g_prof_on) lp_snap = t0;
            InspectionResult res;
            if (fst.tripped) {
                // 停算：不送 GPU、不存小圖/overlay；仍寫 ResultInfo（DefectCnt=爆點門檻值、pass=false）
                // 讓上位機每張都有結果可對帳，且不會把未檢測的幀當成乾淨。
                res.panel_id     = name;
                res.image_width  = (int)hdr.width;
                res.image_height = (int)hdr.height;
                if (!z_snapshot.empty()) res.recipe_name = z_snapshot.front().recipe_name;
                res.flood_skip   = FloodSkipInfo{true, flood_thr, fst.consecutive};
                ++flood_skipped;
            } else {
                res = process_image(pipe, z_snapshot, gray, name,
                                    /*verify*/false, verify_failed,
                                    frame_saving_cfg, machine_optical, hdr.sliceIndex);
                if (args.flood_skip_after > 0) {
                    if (res.total_defects() >= flood_thr) {
                        if (++fst.consecutive >= args.flood_skip_after) {
                            fst.tripped = true;
                            ++flood_trips;
                            const std::string msg = "cam" + std::to_string(hdr.camId) + " 連續 " +
                                std::to_string(fst.consecutive) + " 張缺陷數 ≥ " + std::to_string(flood_thr) +
                                "（本張 " + std::to_string(res.total_defects()) + "，" + name +
                                "）→ 本片剩餘幀停算、判 NG";
                            fprintf(stderr, "[爆點] %s\n", msg.c_str());
                            FR_RECORD_INCIDENT("defect_flood_skip", msg);
                        }
                    } else {
                        fst.consecutive = 0;
                    }
                }
            }
            if (g_prof_on) lp_proc = lclk::now();
            res.ioi_list = ioi_for_slice(recipe_loaded.load() ? ctrl_srv.ioi_list_for_cam(hdr.camId) : file_ioi,
                                         z_snapshot, (int)hdr.height, hdr.sliceIndex);
            if (g_prof_on) lp_ioi = lclk::now();
            double proc_ms = std::chrono::duration<double, std::milli>(
                std::chrono::steady_clock::now() - t0).count();
            sum_proc_ms += proc_ms;
            if (proc_ms > max_proc_ms) max_proc_ms = proc_ms;
            fill_scene_results(scene, res);
            diag::FlightRecorder::instance().record_frame(scene);
            diag::FlightRecorder::instance().tick_stats(scene.gpu_ms, scene.num_defects,
                                                        scene.queue_depth);
            if (g_prof_on) lp_fr = lclk::now();
            // 前緣/尾緣健檢（GPU 計時區外）：多 slice → 逐 slice 模式（slice0 前緣/末 slice 尾緣，
            // 37 台 slice0 前緣行號 spread = 啟動 skew 實測）；單幀（totalSlice<=1）→ 全圖模式。
            if (hdr.totalSlice > 1)
                apply_edge_check_slice(edge_cfg, gray, hdr, res, edge_ctr, edge_leading_state);
            else
                apply_edge_check(edge_cfg, gray, res, edge_ctr);
            // 本片若有遺失 → 寫進 ResultInfo.json 的 frame_loss（XML 不動，保 CF_GET_RESULT 鏈）
            if (loss_snap.incomplete()) {   // 收圖當下的快照（等對位的幀稍後處理，語意同同步版）
                res.frame_loss = loss_snap;
                FR_RECORD_INCIDENT("frame_loss",
                    "cam" + std::to_string(hdr.camId) + " 本片遺失 " +
                    std::to_string(loss_snap.lost_frames) + " 幀 → panel_incomplete");
            }
            if (g_prof_on) lp_edge = lclk::now();
            // 缺陷小圖張數/尺寸依配方 recipe_saving（LOAD_RECIPE 後）；原本 rdma-process 只用 CLI 預設
            // （無上限），配方的 MaxSaveDefectCount 在生產路徑不生效 → 爆量時一張可寫 10000 張小圖。
            SaveOptions frame_save_opt = rdma_save_opt;
            if (recipe_loaded.load()) {
                frame_save_opt.max_patches = frame_saving_cfg.max_save_defect_count;
                frame_save_opt.save_width  = frame_saving_cfg.save_defect_width;
                frame_save_opt.save_height = frame_saving_cfg.save_defect_height;
            }
            // IOI 要存 → 幀 buffer 整塊交給背景 writer（零拷貝；IOI 是 ROI view，寫完交還池子）
            std::shared_ptr<std::vector<uint8_t>> frame_keep;
            if (save_async && frame_save_opt.save_patches && !res.ioi_list.empty()) {
                frame_keep = save_writer.adopt_frame(payload);
                frame_save_opt.frame_keep = frame_keep;   // nullptr（drop 模式滿了）→ IOI 改 clone 再交
            }
            const uint8_t* frame_px = frame_keep ? frame_keep->data() : payload.data();
            std::string panel_dir;
            ResultSaver::save(res, frame_px, hdr.width, hdr.height,
                              args.output, args.ip_name, frame_save_opt, &panel_dir);
            frame_save_opt.frame_keep.reset();
            ctrl_srv.note_panel_folder(hdr.panelId, panel_dir);   // CF_GET_RESULT 只回這一片
            {   // 本片收圖報告（GET_STATUS panel_report）：新的一片（panelId 換或 slice0）→ 重算
                std::lock_guard<std::mutex> pl(panel_rep_mtx);
                auto& pr = cam_panel_rep[hdr.camId];
                if (pr.panel != hdr.panelId || (hdr.totalSlice > 1 && hdr.sliceIndex == 0 && pr.received > 0))
                    pr = CamPanelReport{};
                pr.panel = hdr.panelId;
                pr.total_slice = hdr.totalSlice;
                ++pr.received;
                pr.last_slice = hdr.sliceIndex;
                pr.lost_frames = res.frame_loss.lost_frames;
                if (res.flood_skip.skipped) pr.flood_skipped = true;
                if (res.pre_filter_total > pr.cand_max) pr.cand_max = res.pre_filter_total;
            }
            if (frame_keep && overlay_async && (args.overlay_always || res.total_defects() > 0)) {
                // payload 已交給 save_writer，overlay 要另一塊（只有「有缺陷 + 有 IOI」的幀）
                payload = queue.take_buffer();
                payload.assign(frame_keep->begin(), frame_keep->end());
            }
            frame_keep.reset();   // 背景工作仍持有 → 寫完才交還
            if (g_prof_on) lp_save = lclk::now();
            if (overlay_async && (args.overlay_always || res.total_defects() > 0)) {
                const uint64_t dropped_before = overlay_writer.stats().dropped;
                if (!overlay_writer.try_submit(ResultSaver::overlay_file(panel_dir, res), payload,
                                               (int)hdr.width, (int)hdr.height,
                                               ResultSaver::overlay_boxes(res, (int)hdr.width, (int)hdr.height))) {
                    const uint64_t n = dropped_before + 1;
                    if (n <= 5 || n % 50 == 0)
                        fprintf(stderr, "[overlay] 背景忙碌（%d 幀 in-flight）→ 略過 %s 的 overlay"
                                "（累計略過 %llu；缺陷清單/小圖已完整寫出）\n",
                                args.overlay_inflight, name.c_str(), (unsigned long long)n);
                }
            }
            ++processed;
            lp_end = lclk::now();
            if (g_prof_on)
                printf("[LOOP] %s defects=%d wait=%.2f pre=%.2f align=%.2f snap=%.2f proc=%.2f ioi=%.2f fr=%.2f edge=%.2f save=%.2f ovl=%.2f busy=%.2f\n",
                       name.c_str(), res.total_defects(), lp_wait, lms(lp0, lp_src), lms(lp_src, lp_align),
                       lms(lp_align, lp_snap), lms(lp_snap, lp_proc), lms(lp_proc, lp_ioi), lms(lp_ioi, lp_fr),
                       lms(lp_fr, lp_edge), lms(lp_edge, lp_save), lms(lp_save, lp_end), lms(lp0, lp_end));
            if (processed <= 5 || processed % 20 == 0)
                printf("[rdma-process] #%d %s defects=%d proc=%.1fms queue=%zu/%zu recv_ok=%llu\n",
                       processed, name.c_str(), res.total_defects(), proc_ms,
                       queue.size(), queue.max_size(),
                       (unsigned long long)rdma_src.recv_ok());
        };

        auto hold = [&](FrameHeader& h, std::vector<uint8_t>& pl, size_t depth, const FrameLossInfo& loss, bool gated) {
            HeldFrame f;
            f.hdr = h; f.payload = std::move(pl); pl = {}; f.depth = depth; f.loss = loss; f.gated = gated;
            f.t_recv = lclk::now();
            held_by_cam[(int)h.camId].push_back(std::move(f));
            ++held_now;
            if (held_now > align_held_peak.load()) align_held_peak = (unsigned)held_now;
            align_held_now = (unsigned)held_now;
        };

        // 收完成的對位 → 套用 → 依序處理該台等待中的幀（遇到下一個需要對位的幀就停，等它完成）
        auto drain_align = [&]() {
            std::deque<AlignDone> done;
            {
                std::lock_guard<std::mutex> lk(align_mtx);
                done.swap(align_done);
            }
            for (auto& d : done) {
                apply_align(d.cam, d.panel, d.slice, d.ar);
                align_pending.erase(d.cam);
                auto& dq = held_by_cam[d.cam];
                while (!dq.empty() && !align_pending.count(d.cam)) {
                    HeldFrame& f = dq.front();
                    if (!f.gated) {
                        const cv::Mat g(f.hdr.height, f.hdr.width, CV_8UC1, f.payload.data());
                        if (align_gate(f.hdr, g)) { f.gated = true; break; }
                    }
                    HeldFrame cur = std::move(dq.front());
                    dq.pop_front();
                    --held_now;
                    align_held_now = (unsigned)held_now;
                    const auto t = lclk::now();
                    process_now(cur.hdr, cur.payload, cur.depth, cur.loss, t, 0.0, t, t);
                    queue.recycle(std::move(cur.payload));
                }
            }
        };

        for (;;) {
            const int got = (args.align_threads > 0) ? rdma_src.next_frame_or_wake(hdr, payload)
                                                     : (rdma_src.next_frame(hdr, payload) ? 1 : 0);
            if (got == 0) break;
            if (args.align_threads > 0) drain_align();
            if (got < 0) continue;   // 只是被對位完成叫醒
            const lclk::time_point lp0 = lclk::now();
            const double lp_wait = lms(lp_end, lp0);
            lclk::time_point lp_src{};
            // ① 新的一片（slice0）→ 該台的遺失計數歸零
            // ⚠️ 已知限制（docs/code_review_20260802.md I7）：連續模式 grab 送 totalSlice=1 →
            //    此歸零條件永不成立，一次 CRC 失敗後該 cam 之後每幀都被標 panel_incomplete（誤報方向，保守）。
            if (hdr.totalSlice > 1 && hdr.sliceIndex == 0) loss_by_cam[hdr.camId] = FrameLossInfo{};

            // ② 吸收收端記錄的遺失（CRC 失敗時 header 可信 → 可歸屬到 cam/slice）
            // ⚠️ 已知限制（docs/code_review_20260802.md I1）：標記只能「向後傳播」給同 cam 之後的幀 →
            //    (a) 末 slice 遺失時該片再無後續幀 → 沒有任何 ResultInfo 帶 frame_loss（標記蒸發）；
            //    (b) ①先歸零②才吸收 → 片界的遺失會被記到新片（舊片漏報、新片誤報）。應 ②先於①。
            for (const auto& lf : rdma_src.take_lost()) {
                ++total_lost;
                if (lf.header_ok) {
                    auto& fl = loss_by_cam[lf.cam_id];
                    ++fl.lost_frames;
                    fl.lost_slices.push_back((int)lf.slice_index);
                    fprintf(stderr, "[rdma-process] ⚠ 收圖遺失：cam%u slice%u/%u seq=%llu"
                            " → 該片標記不完整\n", lf.cam_id, lf.slice_index, lf.total_slice,
                            (unsigned long long)lf.frame_seq);
                } else {
                    // header 不可信 → 無法歸屬 → **保守**把所有進行中的片都標為不完整
                    // （AOI 寧可誤報也不能漏檢；誤報只是多一次人工複核）
                    fprintf(stderr, "[rdma-process] ⚠ 收圖遺失但 header 不可信 →"
                            " 保守標記所有進行中的片為不完整\n");
                    for (auto& kv : loss_by_cam) { ++kv.second.lost_frames; kv.second.unattributed = true; }
                    if (loss_by_cam.empty()) { auto& fl = loss_by_cam[hdr.camId]; ++fl.lost_frames; fl.unattributed = true; }
                }
            }

            // ③ seq 跳號備援：frame_seq 已保證全域單調（見 grab main.cpp），
            //    跳號 = 有幀沒到達消費端。這條抓得到「收端根本沒 poll 到」的遺失。
            // ⚠️ 已知限制（docs/code_review_20260802.md I2）：下方拿「本次區間 gap」比「session 累計
            //    total_lost」，量綱不一致 → 早期累積數筆 CRC 失敗後，之後 ≤ 該累計值的真跳號會被
            //    整個略過（靜默漏檢）；且 total_lost=gap 會覆寫累計帳。應改用「上次檢查點以來的區間量」比對。
            if (last_seq_seen != 0 && hdr.frameSeq > last_seq_seen + 1) {
                uint64_t gap = hdr.frameSeq - last_seq_seen - 1;
                // 已由 take_lost() 歸屬過的不重複計入
                if (gap > total_lost) {
                    uint64_t extra = gap - total_lost;
                    fprintf(stderr, "[rdma-process] ⚠ seq 跳號 %llu→%llu（%llu 幀未達消費端，"
                            "收端未記錄）→ 保守標記所有進行中的片\n",
                            (unsigned long long)last_seq_seen, (unsigned long long)hdr.frameSeq,
                            (unsigned long long)extra);
                    for (auto& kv : loss_by_cam) {
                        kv.second.lost_frames += (int)extra; kv.second.unattributed = true;
                    }
                    total_lost = gap;
                }
            }
            last_seq_seen = hdr.frameSeq;
            size_t depth = queue.size();                      // 取出本幀後佇列殘量（塞車徵兆）
            if (depth > max_queue_depth) max_queue_depth = depth;
            if (depth >= queue.max_size()) ++backpressure_hits;
            st_max_queue_depth = max_queue_depth; st_backpressure_hits = backpressure_hits;
            // 壓力測試：故意拖慢消費 → 佇列滿 → 不補 WQE → 送端 RNR 背壓（原本只有 offline-tcp / rdma-validate 生效）
            if (args.test_consumer_delay_ms > 0)
                std::this_thread::sleep_for(std::chrono::milliseconds(args.test_consumer_delay_ms));

            cv::Mat gray(hdr.height, hdr.width, CV_8UC1, payload.data());
            // 命名 CCD{camId}_{seq}（camId 由 sender 設為 CCD 編號；可逆對回來源/ground-truth）
            char nm[40];
            std::snprintf(nm, sizeof(nm), "CCD%02u_%06llu",
                          (unsigned)hdr.camId, (unsigned long long)hdr.frameSeq);
            std::string name = nm;

            // 略過的 CCD（相機 / 光源異常；Control 經 LOAD_RECIPE bypass_cams 指定）：照收、不檢測、不寫結果。
            // 上位機由 Control 的 CF_GET_RESULT 第 3 參數得知「未檢」（2026-12-04 Addis 決定：不檢並回報上位）。
            if (ctrl_srv.is_bypassed(hdr.camId)) {
                if (bypass_logged.insert(((uint64_t)hdr.camId << 32) | hdr.panelId).second)
                    printf("[rdma-process] CCD%02u 已設為略過（相機/光源異常）→ 本片不檢測 panel=%u\n",
                           (unsigned)hdr.camId, (unsigned)hdr.panelId);
                ++bypassed_frames;
                continue;
            }
            const ShareFlags sflags = ctrl_srv.share_flags();
            const std::string save_was = src_guard.status().stopped;
            const bool save_src = src_guard.allow(sflags.save_source_image, sflags.save_source_token, sflags.save_source_passes,
                                                  hdr.panelId, hdr.camId, hdr.sliceIndex, hdr.totalSlice, payload.size());
            if (const auto sg = src_guard.status(); sg.stopped != save_was && !sg.stopped.empty())
                printf("[SourceWriter] 自動停止存原圖：%s（已存 %d 趟）\n",
                       sg.stopped == "limit" ? "存滿設定的趟數" : "硬碟剩餘空間低於 15%", sg.passes);
            if (save_src && src_writer.has_room()) {   // 存原圖（略過的 CCD 不存；ring 滿不複製）
                char sn[96];
                std::snprintf(sn, sizeof(sn), "P%08X_CCD%02u_S%04u-%04u_Q%06llu_%ux%u",
                              (unsigned)hdr.panelId, (unsigned)hdr.camId, (unsigned)hdr.sliceIndex,
                              (unsigned)hdr.totalSlice, (unsigned long long)hdr.frameSeq,
                              (unsigned)hdr.width, (unsigned)hdr.height);
                src_writer.submit(sn, hdr.width, hdr.height, std::vector<uint8_t>(payload));   // copy：payload 之後還要用
            }

            if (g_prof_on) lp_src = lclk::now();
            const FrameLossInfo loss_snap = [&] {
                auto it = loss_by_cam.find(hdr.camId);
                return it != loss_by_cam.end() ? it->second : FrameLossInfo{};
            }();
            const int cam_i = (int)hdr.camId;
            // 等待幀滿了 → 主迴圈等對位完成（退回同步行為；先處理完成的那幾台）
            if (args.align_threads > 0 && held_now >= (size_t)std::max(1, args.align_hold_max) && !align_pending.empty()) {
                const auto tw = lclk::now();
                ++align_hold_waits;
                while (held_now >= (size_t)std::max(1, args.align_hold_max) && !align_pending.empty()) {
                    {
                        std::unique_lock<std::mutex> lk(align_mtx);
                        align_cv.wait(lk, [&] { return !align_done.empty(); });
                    }
                    drain_align();
                }
                align_hold_wait_ms += lms(tw, lclk::now());
            }
            if (align_pending.count(cam_i)) {            // 該台正在對位 → 排在後面
                hold(hdr, payload, depth, loss_snap, false);
                continue;
            }
            if (align_gate(hdr, gray)) {                  // 這張觸發對位 → 等完成再處理
                hold(hdr, payload, depth, loss_snap, true);
                continue;
            }
            const lclk::time_point lp_align = lclk::now();
            process_now(hdr, payload, depth, loss_snap, lp0, lp_wait, lp_src, lp_align);
        }
        // 收尾：等完所有對位、處理完等待中的幀
        while (!align_pending.empty()) {
            {
                std::unique_lock<std::mutex> lk(align_mtx);
                align_cv.wait(lk, [&] { return !align_done.empty(); });
            }
            drain_align();
        }
        {
            std::lock_guard<std::mutex> lk(align_mtx);
            align_stop = true;
        }
        align_cv.notify_all();
        for (auto& t : align_pool) t.join();
        if (align_calls > 0)
            printf("[rdma-process] per-cam 對位：%llu 次（背景 %llu）  每次 avg/max=%.1f/%.1fms  等待幀峰值 %u／上限 %d"
                   "  滿了等待 %llu 次 累計 %.0f ms\n",
                   (unsigned long long)align_calls, (unsigned long long)align_async_n,
                   align_sum_ms / (double)align_calls, align_max_ms,
                   align_held_peak.load(), args.align_hold_max,
                   (unsigned long long)align_hold_waits, align_hold_wait_ms);

        rdma_src.stop();
        if (bypassed_frames > 0)
            printf("[rdma-process] 略過的 CCD 共 %llu 幀未檢測（相機/光源異常，已由 Control 回報上位機）\n",
                   (unsigned long long)bypassed_frames);
        overlay_writer.stop();   // 寫完排隊中的 overlay（buffer 交還 queue 池）再收尾
        save_writer.stop();      // 寫完排隊中的缺陷小圖 / IOI
        if (save_async) {
            const auto sw = save_writer.stats();
            printf("[rdma-process] 背景存圖：寫出 %llu／失敗 %llu／略過 %llu  IOI 幀 %llu  峰值 %u 檔 %.0f MB"
                   "  主迴圈等待 %llu 次 累計 %.0f ms 最長 %.0f ms  每檔 avg/max=%.0f/%.0fms（不計入 proc）\n",
                   (unsigned long long)sw.written, (unsigned long long)sw.failed, (unsigned long long)sw.dropped,
                   (unsigned long long)sw.frames, sw.peak, sw.peak_mb, (unsigned long long)sw.waits,
                   sw.wait_ms, sw.wait_max_ms, sw.avg_ms, sw.max_ms);
        }
        if (flood_trips.load() > 0)
            printf("[rdma-process] 連續爆點停算：觸發 %llu 次（台×片），停算 %llu 幀（DefectCnt=門檻值、判 NG）\n",
                   (unsigned long long)flood_trips.load(), (unsigned long long)flood_skipped.load());
        if (overlay_async) {
            const auto ov = overlay_writer.stats();
            printf("[rdma-process] overlay 背景：寫出 %llu／略過 %llu／失敗 %llu  峰值 %u/%d 幀  "
                   "每張 avg/max=%.0f/%.0fms（不計入 proc）\n",
                   (unsigned long long)ov.written, (unsigned long long)ov.dropped,
                   (unsigned long long)ov.failed, ov.peak, args.overlay_inflight,
                   ov.avg_ms, ov.max_ms);
        }
        ctrl_srv.stop();
        double total_s = std::chrono::duration<double>(
            std::chrono::steady_clock::now() - t_start).count();
        if (total_lost > 0)
            fprintf(stderr, "[rdma-process] ⚠⚠ 本次共遺失 %llu 幀 → 受影響的片已在 ResultInfo.json "
                    "標記 frame_loss.panel_incomplete=true。**DefectCnt=0 不等於乾淨**，"
                    "缺陷數只代表「檢查過的部分」沒缺陷。\n", (unsigned long long)total_lost);
        printf("[rdma-process] 完成：%d 幀  全程 %.1fs（%.2f fps）  proc avg/max=%.1f/%.1fms"
               "  佇列峰值=%zu/%zu  背壓幀=%zu  recv ok/err=%llu/%llu\n",
               processed, total_s, total_s > 0 ? processed / total_s : 0.0,
               processed ? sum_proc_ms / processed : 0.0, max_proc_ms,
               max_queue_depth, queue.max_size(), backpressure_hits,
               (unsigned long long)rdma_src.recv_ok(),
               (unsigned long long)rdma_src.recv_err());
        // 常駐（reconnect）模式被 systemctl stop 是正常停止：沒收過圖也回 0。
        // 11ede23 起 SIGTERM 改走正常收尾，閒置時停會落到這裡回 4，systemd 記成 failed（2026-12-08 上ip 發現）。
        if (processed == 0 && RdmaImageSource::terminated_by_signal()) {
            printf("[rdma-process] 收到停止訊號，本次未收到圖（閒置中停止，正常）\n");
            return 0;
        }
        if (processed == 0) { std::cerr << "[rdma-process] ✗ 未收到任何幀\n"; return 4; }
#endif  // CFAOI_HAS_RDMA

    } else {
        std::cerr << "未知 mode: " << args.mode << "\n";
        usage(argv[0]);
        return 1;
    }

    return 0;
}
