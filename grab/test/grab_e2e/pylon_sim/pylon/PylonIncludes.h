#pragma once
// 假相機（整合測試用）：每台獨立、依 12000 Hz 即時出圖，讓真的 cfaoi_grab 主程式不接相機也能跑完整流程。
// CFAOI_SIM_CAMS = 台數；CFAOI_SIM_EDGE = 檔案，內容 = 第 0 台的 Edge 行號（每次 StartGrabbing 重讀；第 i 台再 +20*i；負值 = 沒有 Edge）。
// CFAOI_SIM_OPENLOG = 每次 Open() 加一行（驗證「重連時相機沒有重開」）。

#include <chrono>
#include <cstdlib>
#include <fstream>
#include <memory>
#include <thread>
#include <cstddef>
#include <cstdint>
#include <cstring>
#include <cstdio>
#include <exception>
#include <map>
#include <set>
#include <string>
#include <vector>

namespace Pylon {

// pylon 的字串型別：呼叫端一律 .c_str() 後塞進 std::string
class String_t {
public:
    String_t() = default;
    String_t(const char* s) : s_(s ? s : "") {}
    const char* c_str() const { return s_.c_str(); }
private:
    std::string s_;
};

} // namespace Pylon

namespace GenICam {
// 真實 pylon：GenericException 繼承 std::exception。
// cam_pylon.cpp 的 catch 順序（GenericException 先於 std::exception）正確性依賴這條繼承關係。
class GenericException : public std::exception {
public:
    const char* GetDescription() const { return "stub-description"; }
    const char* what() const noexcept override { return "stub-what"; }
};
} // namespace GenICam

namespace GenApi {
class INodeMap { public: int dummy_ = 0; };
} // namespace GenApi

// ── 故障注入開關（B1 行為測試用；真 pylon 無此物）──────────────────────────
namespace PylonStub {
inline int throw_on_start    = 0;   // StartGrabbing 擲 GenericException（模擬 ARM 當下已斷線）
inline int throw_on_retrieve = 0;   // RetrieveResult 擲 GenericException（模擬取像途中拔線）
inline int throw_on_stop     = 0;   // StopGrabbing 擲（斷線後收尾自己也會擲 → 必須被吞）
inline int deliver_frames    = 0;   // RetrieveResult 回幾張成功的幀（測 frame_cb 擲例外）
inline int grabbing_ticks    = 0;   // IsGrabbing 回 true 的剩餘次數

// 拼接測試用：依腳本逐張交出幀（優先於 deliver_frames）
struct ScriptFrame {
    bool     ok = true;          // false = GrabFailed
    int64_t  block_id = 0;
    uint64_t skipped = 0;
    uint8_t  fill = 0;           // 整張填同一值，方便驗拼接順序
    size_t   size = 0;
    uint32_t width = 0, height = 0;
};
inline std::vector<ScriptFrame> script;
inline size_t                   script_pos = 0;

// GenICam 整數節點模擬：SetValue 超過 int_max 擲例外；PayloadSize 由 Width×Height 推得
inline std::map<std::string, int64_t> ints;
inline std::map<std::string, int64_t> int_max;

// 列舉/開機模擬（grab_flow 測試用；2026-12-05）：EnumerateDevices 回 devices；
// CreateDevice(序號) 後 Open() 時，序號在 fail_open 內 → 擲例外（模擬被佔用/斷線的相機）。
struct Dev { std::string sn, mac, uid; };
inline std::vector<Dev>      devices;
inline std::set<std::string> fail_open;
inline std::string           last_create_sn;
inline std::vector<std::string> opened;     // Open() 成功的序號（降級測試：驗「停用的台沒被開」）

inline void reset() { throw_on_start = throw_on_retrieve = throw_on_stop
                    = deliver_frames = grabbing_ticks = 0;
                      script.clear(); script_pos = 0; ints.clear(); int_max.clear();
                      devices.clear(); fail_open.clear(); last_create_sn.clear(); opened.clear(); }
} // namespace PylonStub

namespace Pylon {

using GenICam::GenericException;

enum EGrabStrategy    { GrabStrategy_OneByOne };
enum EGrabLoop        { GrabLoop_ProvidedByUser };
enum ETimeoutHandling { TimeoutHandling_Return };

inline void PylonInitialize() {}
inline void PylonTerminate()  {}

class CDeviceInfo {
public:
    CDeviceInfo() = default;
    explicit CDeviceInfo(const PylonStub::Dev& d) : sn_(d.sn), mac_(d.mac), uid_(d.uid) {}   // stub only
    void     SetSerialNumber(const char* s) { sn_ = s ? s : ""; }
    String_t GetModelName()    const { return String_t("stub-model"); }
    String_t GetSerialNumber() const { return String_t(sn_.c_str()); }
    String_t GetDeviceClass()  const { return String_t("BaslerGigE"); }
    String_t GetMacAddress()   const { return String_t(mac_.c_str()); }
    String_t GetIpAddress()    const { return String_t("192.168.1.10"); }
    String_t GetIpConfigCurrent() const { return String_t("Persistent"); }
    String_t GetUserDefinedName() const { return String_t(uid_.c_str()); }
    std::string sn_ = "stub-sn", mac_ = "003053531941", uid_ = "CCD00";   // stub only
    bool IsUserDefinedNameAvailable() const { return true; }
    bool IsMacAddressAvailable()     const { return true; }
    bool IsIpAddressAvailable()      const { return true; }
    bool IsIpConfigCurrentAvailable()const { return true; }
    bool IsPersistentIpActive()      const { return true; }
};

using DeviceInfoList_t = std::vector<CDeviceInfo>;

class IPylonDevice {};

class CTlFactory {
public:
    static CTlFactory& GetInstance() { static CTlFactory f; return f; }
    IPylonDevice* CreateFirstDevice() { PylonStub::last_create_sn = "auto"; return nullptr; }
    IPylonDevice* CreateDevice(const CDeviceInfo& d) { PylonStub::last_create_sn = d.sn_; return nullptr; }
    int EnumerateDevices(DeviceInfoList_t& out) {
        out.clear();
        const int n = std::getenv("CFAOI_SIM_CAMS") ? std::atoi(std::getenv("CFAOI_SIM_CAMS")) : 4;
        for (int i = 0; i < n; ++i) {
            char sn[16], mac[16], uid[16];
            std::snprintf(sn, sizeof sn, "S%03d", i); std::snprintf(mac, sizeof mac, "0030530000%02X", i);
            std::snprintf(uid, sizeof uid, "CCD%02d", i + 1);
            out.emplace_back(PylonStub::Dev{sn, mac, uid});
        }
        return (int)out.size();
    }
};

class CGrabResultData {
public:
    bool     GrabSucceeded()           const { return ok_; }
    uint64_t GetNumberOfSkippedImages()const { return skipped_; }
    int64_t  GetBlockID()              const { return block_id_; }
    const void* GetBuffer()            const { return buf_.empty() ? nullptr : buf_.data(); }
    size_t   GetImageSize()            const { return buf_.size(); }
    uint32_t GetWidth()                const { return w_; }
    uint32_t GetHeight()               const { return h_; }
    String_t GetErrorDescription()     const { return String_t("stub-err"); }

    void stub_load(const PylonStub::ScriptFrame& f) {   // stub only
        ok_ = f.ok; block_id_ = f.block_id; skipped_ = f.skipped;
        buf_.assign(f.size, f.fill); w_ = f.width; h_ = f.height;
    }
    void sim_load(int64_t id, uint32_t w, uint32_t h, int64_t row0, int64_t edge) {
        ok_ = true; block_id_ = id; w_ = w; h_ = h; buf_.resize((size_t)w * h);
        for (uint32_t y = 0; y < h; ++y)
            std::memset(buf_.data() + (size_t)y * w, edge >= 0 && row0 + y >= edge ? 130 : 25, w);
    }
private:
    bool     ok_ = true;
    int64_t  block_id_ = 0;
    uint64_t skipped_ = 0;
    std::vector<uint8_t> buf_;
    uint32_t w_ = 0, h_ = 0;
};

class CGrabResultPtr {
public:
    explicit operator bool() const { return p_ != nullptr; }
    bool operator!()         const { return p_ == nullptr; }
    CGrabResultData* operator->() const { return p_; }
    void stub_set(CGrabResultData* p) { p_ = p; }   // stub only
private:
    CGrabResultData* p_ = nullptr;
};

class CInstantCamera {
public:
    int64_t MaxNumBuffer = 0;
    void Attach(IPylonDevice*) { sn_ = PylonStub::last_create_sn; }
    void Open() { if (const char* p = std::getenv("CFAOI_SIM_OPENLOG")) std::ofstream(p, std::ios::app) << sn_ << "\n"; }
    void Close() {}
    GenApi::INodeMap& GetNodeMap() { return nm_; }
    const CDeviceInfo& GetDeviceInfo() const { return di_; }
    void StartGrabbing(EGrabStrategy) {
        const int i = sn_.size() > 1 ? std::atoi(sn_.c_str() + 1) : 0;
        long e = 2500;
        if (const char* p = std::getenv("CFAOI_SIM_EDGE")) std::ifstream(p) >> e;
        edge_ = e < 0 ? -1 : e + 20 * i;
        t0_ = std::chrono::steady_clock::now(); n_ = 0; on_ = true;
    }
    void StartGrabbing(int, EGrabStrategy s, EGrabLoop) { StartGrabbing(s); }
    void StopGrabbing() { on_ = false; }
    bool IsGrabbing() const { return on_; }
    void RetrieveResult(int, CGrabResultPtr& r, ETimeoutHandling) {
        const uint32_t w = (uint32_t)PylonStub::ints["Width"], h = (uint32_t)PylonStub::ints["Height"];
        ++n_;
        std::this_thread::sleep_until(t0_ + std::chrono::microseconds((int64_t)(n_ * h / 12000.0 * 1e6)));
        d_.sim_load(n_, w, h, (n_ - 1) * (int64_t)h, edge_);
        r.stub_set(&d_);
    }
private:
    std::string sn_;
    bool on_ = false;
    int64_t n_ = 0, edge_ = 0;
    std::chrono::steady_clock::time_point t0_;
    CGrabResultData  d_;
    GenApi::INodeMap nm_;
    CDeviceInfo      di_;
};

} // namespace Pylon
