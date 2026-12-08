#pragma once
// ─────────────────────────────────────────────────────────────────────────────
// cam_config.json 安全讀寫（2026-12-08 盤點 F6；取代 main.cpp 原本的 load/save_cam_config）
//
// 原本的問題：
//   ① 每次 ARM 逐台「讀 → 設進相機 → 整檔重寫」，37 台 = 37 次直接覆寫（ofstream 截斷再寫），任何一次寫到一半
//      斷電 → 檔案損毀。
//   ② 讀到損毀檔 catch(...) 靜默回出廠值 70µs / 256 並**設進相機**；接著重寫時以空 JSON 為底 → 其他台的設定全洗掉。
//      = 一次斷電，下一片全部相機曝光被改回出廠值（影像全錯，但流程照跑）。
//
// 現在：
//   寫：tmp → fsync → rename（正式檔不是舊的就是新的），目前的檔讀得懂才先存成 .bak（上一份好的）。
//   讀：正式檔損毀 / 空 / 不見 → 用 .bak 並還原（壞檔留 .corrupt-時間）；兩者都壞 → Corrupt，由呼叫端**不套用、不覆寫**。
//   ARM：整份讀一次、全部台套完、有變才寫一次。
// 只用 std + POSIX + nlohmann，可單獨測試（grab/test/cam_config_io）。
// ─────────────────────────────────────────────────────────────────────────────
#include <nlohmann/json.hpp>

#include <cerrno>
#include <cmath>
#include <cstring>
#include <ctime>
#include <fstream>
#include <sstream>
#include <string>

#include <fcntl.h>
#include <sys/stat.h>
#include <unistd.h>

namespace cam_config_io {

using json = nlohmann::json;

struct CamCfg {
    float exposure_us = 70.0f;   // Stage 0 actual: raL8192-12gm 出廠預設
    int   gain_raw    = 256;     // Stage 0 actual: min raw = 0dB 基準
};

enum class LoadStatus { Ok, FromBackup, Missing, Corrupt };

struct Loaded {
    json        doc = json::object();
    LoadStatus  status = LoadStatus::Missing;
    std::string why;             // FromBackup / Corrupt 的原因（給 log）
};

inline bool read_file(const std::string& p, std::string& out) {
    std::ifstream f(p, std::ios::binary);
    if (!f.is_open()) return false;
    std::ostringstream ss; ss << f.rdbuf();
    out = ss.str();
    return true;
}

inline bool parse_doc(const std::string& s, json& j, std::string& why) {
    if (s.empty()) { why = "檔案是空的（可能寫到一半斷電）"; return false; }
    try {
        j = json::parse(s);
        if (!j.is_object()) { why = "最外層不是 JSON 物件"; return false; }
        if (j.contains("cameras") && !j["cameras"].is_array()) { why = "cameras 不是陣列"; return false; }
        return true;
    } catch (const std::exception& e) { why = e.what(); return false; }
}

inline bool write_durable(const std::string& p, const std::string& data, std::string& why) {
    int fd = ::open(p.c_str(), O_WRONLY | O_CREAT | O_TRUNC | O_CLOEXEC, 0644);
    if (fd < 0) { why = "開檔失敗 " + p + "：" + std::strerror(errno); return false; }
    size_t off = 0;
    while (off < data.size()) {
        ssize_t n = ::write(fd, data.data() + off, data.size() - off);
        if (n < 0) {
            if (errno == EINTR) continue;
            why = "寫入失敗 " + p + "：" + std::strerror(errno); ::close(fd); return false;
        }
        off += (size_t)n;
    }
    if (::fsync(fd) != 0) { why = "fsync 失敗 " + p + "：" + std::strerror(errno); ::close(fd); return false; }
    ::close(fd);
    return true;
}

inline void fsync_dir_of(const std::string& p) {
    auto slash = p.find_last_of('/');
    std::string d = slash == std::string::npos ? "." : (slash == 0 ? "/" : p.substr(0, slash));
    int fd = ::open(d.c_str(), O_RDONLY | O_DIRECTORY | O_CLOEXEC);
    if (fd >= 0) { ::fsync(fd); ::close(fd); }
}

inline std::string stamp() {
    std::time_t t = std::time(nullptr);
    std::tm tmv{}; localtime_r(&t, &tmv);
    char b[32]; std::strftime(b, sizeof b, "%Y%m%d-%H%M%S", &tmv);
    return b;
}

/// 安全寫入：目前的檔讀得懂 → 先存 .bak；新內容 tmp → fsync → rename → fsync 目錄。
inline bool save_doc(const std::string& path, const json& j, std::string& why) {
    std::string cur, w; json cj;
    if (read_file(path, cur) && parse_doc(cur, cj, w)) {
        std::string wb;
        if (write_durable(path + ".bak.tmp", cur, wb)) ::rename((path + ".bak.tmp").c_str(), (path + ".bak").c_str());
    }
    const std::string tmp = path + ".tmp";
    if (!write_durable(tmp, j.dump(2) + "\n", why)) return false;
    if (::rename(tmp.c_str(), path.c_str()) != 0) { why = "rename 失敗：" + std::string(std::strerror(errno)); return false; }
    fsync_dir_of(path);
    return true;
}

/// 讀整份：Ok / FromBackup（已還原）/ Missing（兩者都沒有 = 新機，doc = {}）/ Corrupt（兩者都壞，doc = {}，不可寫回）。
inline Loaded load_doc(const std::string& path) {
    Loaded L;
    std::string s, why;
    const bool has = read_file(path, s);
    if (has && parse_doc(s, L.doc, why)) { L.status = LoadStatus::Ok; return L; }

    std::string b, wb; json jb;
    const bool has_bak = read_file(path + ".bak", b);
    if (has_bak && parse_doc(b, jb, wb)) {
        if (has) ::rename(path.c_str(), (path + ".corrupt-" + stamp()).c_str());
        std::string wr;
        if (write_durable(path + ".tmp", b, wr)) { ::rename((path + ".tmp").c_str(), path.c_str()); fsync_dir_of(path); }
        L.doc = jb;
        L.status = LoadStatus::FromBackup;
        L.why = has ? ("損毀（" + why + "）→ 已改用上一份好的 .bak 並還原") : "不見了 → 已從 .bak 還原";
        return L;
    }
    L.doc = json::object();
    if (!has && !has_bak) { L.status = LoadStatus::Missing; return L; }
    L.status = LoadStatus::Corrupt;
    L.why = (has ? why : std::string("正式檔不見")) + (has_bak ? "；備份也讀不懂（" + wb + "）" : "；沒有備份");
    return L;
}

/// 找某台的設定；有 → 寫進 out 回 true；沒有（或欄位型別錯）→ out 不動回 false。
inline bool find_cam(const json& doc, int cam_id, CamCfg& out) {
    try {
        if (!doc.is_object() || !doc.contains("cameras") || !doc["cameras"].is_array()) return false;
        for (const auto& c : doc["cameras"]) {
            if (!c.is_object() || c.value("cam_id", -1) != cam_id) continue;
            CamCfg t = out;
            t.exposure_us = c.value("exposure_us", t.exposure_us);
            t.gain_raw    = c.value("gain_raw", t.gain_raw);
            out = t;
            return true;
        }
    } catch (const std::exception&) {}
    return false;
}

/// 更新（沒有就新增）某台；回傳內容是否有變（沒變就不用寫檔）。
inline bool set_cam(json& doc, int cam_id, float exp_us, int gain_raw) {
    if (!doc.is_object()) doc = json::object();
    if (!doc.contains("cameras") || !doc["cameras"].is_array()) doc["cameras"] = json::array();
    for (auto& c : doc["cameras"]) {
        if (!c.is_object() || c.value("cam_id", -1) != cam_id) continue;
        bool same = false;
        try {
            same = std::fabs(c.value("exposure_us", -1.0f) - exp_us) < 0.01f && c.value("gain_raw", -1) == gain_raw;
        } catch (const std::exception&) {}
        if (same) return false;
        c["exposure_us"] = exp_us;
        c["gain_raw"]    = gain_raw;
        return true;
    }
    doc["cameras"].push_back({{"cam_id", cam_id}, {"exposure_us", exp_us}, {"gain_raw", gain_raw}});
    return true;
}

}  // namespace cam_config_io
