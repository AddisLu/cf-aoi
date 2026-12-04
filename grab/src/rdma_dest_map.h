#pragma once
// rdma_dest_map.h — 每台相機各自指定 RDMA 目的地（--rdma-dest-map，2026-12-04）
//
// 用途：55 台 CCD 平分到兩台 Spark（27/28），降低每台 IP 的處理量。
// 檔案格式（JSON；"cams" 與 "dests" 擇一或並用，同一台出現兩次且目的地不同 → 錯誤）：
//   {
//     "default": "192.168.17.1:18515",                  // 選填：未列出的台送這裡；省略 = 用 --rdma-dest
//     "cams":  { "0": "192.168.17.1:18515", "5": "192.168.177.12:18515" },   // cam_id → IP:PORT
//     "dests": { "192.168.177.12:18515": [5, 6, 7] }    // IP:PORT → cam_id 陣列（多台時好寫）
//   }
// 以 "_" 開頭的頂層鍵視為註解忽略；其他未知鍵 → 錯誤（fail-fast，與 cam_map 同哲學：
// 設定寫錯不可默默退回「全部送預設」，那會讓某台 Spark 在無人察覺下吃下全部流量）。
// 純邏輯、header-only：grab/test/rdma_dest_map/ 直接 include 測。

#include <nlohmann/json.hpp>

#include <cstdlib>
#include <fstream>
#include <map>
#include <string>

struct RdmaDestMap {
    std::string                default_dest;   // 空 = 檔案沒給（由呼叫端以 --rdma-dest 補）
    std::map<int, std::string> cams;           // cam_id → "IP:PORT"
};

// "IP:PORT" 驗證（host 非空、port 為 1..65535 的十進位）
inline bool rdma_dest_valid(const std::string& s) {
    auto colon = s.rfind(':');
    if (colon == std::string::npos || colon == 0 || colon + 1 >= s.size()) return false;
    const std::string port = s.substr(colon + 1);
    for (char c : port) if (c < '0' || c > '9') return false;
    if (port.size() > 5) return false;
    const long p = std::strtol(port.c_str(), nullptr, 10);
    return p >= 1 && p <= 65535;
}

// 由已 parse 的 JSON 建表；失敗回 false 並填 err（訊息指明哪一筆）
inline bool rdma_dest_map_from_json(const nlohmann::json& j, RdmaDestMap& out, std::string& err) {
    out = RdmaDestMap{};
    if (!j.is_object()) { err = "頂層必須是 JSON 物件"; return false; }
    auto add_cam = [&](long id, const std::string& dest, const std::string& where) -> bool {
        if (id < 0 || id > 65535) { err = where + "：cam_id " + std::to_string(id) + " 超出 0..65535"; return false; }
        if (!rdma_dest_valid(dest)) { err = where + "：目的地「" + dest + "」格式錯誤，應為 IP:PORT"; return false; }
        auto it = out.cams.find((int)id);
        if (it != out.cams.end() && it->second != dest) {
            err = where + "：cam_id " + std::to_string(id) + " 重複指定且目的地不同（" +
                  it->second + " vs " + dest + "）";
            return false;
        }
        out.cams[(int)id] = dest;
        return true;
    };
    for (auto it = j.begin(); it != j.end(); ++it) {
        const std::string& k = it.key();
        if (!k.empty() && k[0] == '_') continue;              // 註解
        if (k == "default") {
            if (!it->is_string() || !rdma_dest_valid(it->get<std::string>())) {
                err = "\"default\" 必須是 \"IP:PORT\" 字串"; return false;
            }
            out.default_dest = it->get<std::string>();
        } else if (k == "cams") {
            if (!it->is_object()) { err = "\"cams\" 必須是物件 {\"cam_id\":\"IP:PORT\"}"; return false; }
            for (auto c = it->begin(); c != it->end(); ++c) {
                const std::string& ks = c.key();
                char* end = nullptr;
                const long id = std::strtol(ks.c_str(), &end, 10);
                if (ks.empty() || *end != '\0') { err = "\"cams\" 的鍵「" + ks + "」不是 cam_id 整數"; return false; }
                if (!c->is_string()) { err = "\"cams\"[" + ks + "] 必須是 \"IP:PORT\" 字串"; return false; }
                if (!add_cam(id, c->get<std::string>(), "\"cams\"[" + ks + "]")) return false;
            }
        } else if (k == "dests") {
            if (!it->is_object()) { err = "\"dests\" 必須是物件 {\"IP:PORT\":[cam_id,...]}"; return false; }
            for (auto d = it->begin(); d != it->end(); ++d) {
                if (!d->is_array()) { err = "\"dests\"[" + d.key() + "] 必須是 cam_id 陣列"; return false; }
                for (auto& v : *d) {
                    if (!v.is_number_integer()) { err = "\"dests\"[" + d.key() + "] 內含非整數"; return false; }
                    if (!add_cam(v.get<long>(), d.key(), "\"dests\"[" + d.key() + "]")) return false;
                }
            }
        } else {
            err = "未知的頂層鍵「" + k + "」（可用 default / cams / dests；註解請用 _ 開頭）";
            return false;
        }
    }
    return true;
}

inline bool rdma_dest_map_load(const std::string& path, RdmaDestMap& out, std::string& err) {
    std::ifstream f(path);
    if (!f.is_open()) { err = "打不開 " + path; return false; }
    nlohmann::json j;
    try { j = nlohmann::json::parse(f); }
    catch (const std::exception& e) { err = path + " JSON 格式錯：" + e.what(); return false; }
    if (!rdma_dest_map_from_json(j, out, err)) { err = path + "：" + err; return false; }
    return true;
}
