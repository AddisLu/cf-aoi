#include "cam_manager.h"
#include "cam_pylon.h"
#include "ebus_plugin.h"

#include <algorithm>
#include <cctype>
#include <cstdio>
#include <fstream>
#include <set>

#include <nlohmann/json.hpp>

// pylon / GenICam「被別的程式佔用」的原文 → detail.kind=busy（調機工具、pylon Viewer、一鍵取像等）
static bool is_busy_error(const std::string& w) {
    return w.find("controlled by another application") != std::string::npos ||
           w.find("Access denied") != std::string::npos || w.find("ACCESS_DENIED") != std::string::npos;
}
using json = nlohmann::json;

// ---------------------------------------------------------------------------
// Gap #21：MAC ↔ cam_id 穩定映射
// ---------------------------------------------------------------------------
std::string CamManager::normalize_mac(const std::string& s) {
    std::string out;
    out.reserve(12);
    for (char c : s) {
        if (c == ':' || c == '-' || c == '.' || c == ' ') continue;
        out += (char)std::toupper((unsigned char)c);
    }
    return out;
}

bool CamManager::load_map(const std::string& path, std::string& err, std::string& warn) {
    mac_map_.clear();
    name_map_.clear();

    std::ifstream f(path);
    if (!f) {
        warn = "找不到 " + path + "：CCD 身分僅由相機 DeviceUserID（CCDnn）決定；"
               "相機未設 UserID 時 cam_id 退回列舉順序暫派，**重插拔/加減相機後會對到別台**。";
        return true;      // 沒有檔案 = 合法的舊行為，不算錯誤
    }

    json j;
    try {
        f >> j;
    } catch (const std::exception& e) {
        err = path + " 解析失敗：" + e.what();
        return false;
    }
    if (!j.contains("cameras") || !j["cameras"].is_array()) {
        err = path + " 缺少 cameras 陣列";
        return false;
    }

    // 每筆用 mac 或 user_id（相機名稱，例 M4_6；2026-12-08 起）其中一個當比對鍵，不可兩個都給或都沒給。
    std::set<uint16_t>    seen_id;
    auto bad = [&](const std::string& m) { err = path + " " + m; mac_map_.clear(); name_map_.clear(); return false; };
    for (const auto& c : j["cameras"]) {
        const bool has_mac = c.contains("mac"), has_name = c.contains("user_id");
        if (!c.contains("cam_id") || has_mac == has_name)
            return bad("有條目格式不對：每筆要有 cam_id，並且 mac、user_id 二選一");
        const int id = c["cam_id"].get<int>();
        if (id < 0 || id > 65535) return bad("cam_id 超出範圍：" + std::to_string(id));
        MacBinding b{(uint16_t)id, c.value("ccd_id", std::string())};
        if (has_mac) {
            const std::string key = normalize_mac(c["mac"].get<std::string>());
            if (key.size() != 12)
                return bad("MAC 格式不正確：" + c["mac"].get<std::string>() + "（正規化後應為 12 碼 hex）");
            if (!mac_map_.emplace(key, b).second) return bad("MAC 重複：" + c["mac"].get<std::string>());
        } else {
            const std::string name = c["user_id"].get<std::string>();
            uint16_t dummy = 0;
            if (name.empty()) return bad("user_id 不可空白");
            if (parse_ccd_name(name, dummy))
                return bad("user_id " + name + " 已是 CCDnn 格式，相機自帶身分，不必（也不可）再列對照");
            if (!name_map_.emplace(name, b).second) return bad("user_id 重複：" + name);
        }
        if (!seen_id.insert((uint16_t)id).second)
            return bad("cam_id 重複：" + std::to_string(id) + "（一個槽位只能綁一台）");
    }
    if (!has_map()) {
        warn = path + " 的 cameras 為空 → 等同無映射，cam_id 退回列舉順序暫派。";
        return true;
    }
    printf("[cam_manager] cam_map 已載入：名稱對照 %zu 筆、MAC 綁定 %zu 筆（CCDnn 名稱優先；無身分的相機將拒開）\n",
           name_map_.size(), mac_map_.size());
    return true;
}

bool CamManager::write_map(const std::string& path, const std::string& entries_json,
                           std::string& err) {
    // ── ① 先組出完整檔案內容（帶說明，讓人直接看檔也懂）──────────────────────
    json entries;
    try {
        entries = json::parse(entries_json);
    } catch (const std::exception& e) {
        err = std::string("entries JSON 解析失敗：") + e.what();
        return false;
    }
    if (!entries.is_array()) { err = "entries 必須是陣列"; return false; }
    // Control 的綁定畫面只送 MAC 條目。這次沒帶任何 user_id 條目 → 保留原檔的名稱對照（不被整包覆蓋掉）
    {
        bool any_name = false;
        for (const auto& e : entries) any_name = any_name || (e.is_object() && e.contains("user_id"));
        std::ifstream cur(path);
        json old;
        if (!any_name && cur.good()) {
            try { cur >> old; } catch (...) { old = json(); }
            if (old.is_object() && old.contains("cameras") && old["cameras"].is_array())
                for (const auto& e : old["cameras"])
                    if (e.is_object() && e.contains("user_id")) entries.push_back(e);
        }
    }

    json doc;
    doc["_comment"] = "MAC ↔ cam_id（CCD 槽位）穩定映射 — Gap #21。由 Control 的 SET_CAM_MAP 寫入。";
    doc["_note"]    = "手動編輯亦可；格式與規則見 cam_map.example.json。cam_id/MAC 皆不可重複。";
    doc["cameras"]  = entries;

    // ── ② 寫暫存檔 → **用 load_map 自己驗一次** → 過了才 rename ────────────────
    // 為什麼要這樣：驗證規則只有一份（load_map），不會出現「寫得進去但下次開機載不起來」。
    const std::string tmp = path + ".tmp";
    {
        std::ofstream f(tmp, std::ios::trunc);
        if (!f) { err = "無法寫入暫存檔 " + tmp; return false; }
        f << doc.dump(2) << "\n";
        if (!f.good()) { err = "寫入暫存檔失敗 " + tmp; return false; }
    }

    // 用一個暫時的 CamManager 驗（不動自己的 mac_map_，驗失敗時現況完全不受影響）
    {
        CamManager probe;
        std::string verr, vwarn;
        if (!probe.load_map(tmp, verr, vwarn)) {
            std::remove(tmp.c_str());
            err = "新映射未通過驗證（已放棄，原檔不動）：" + verr;
            return false;
        }
        if (!probe.has_map()) {
            std::remove(tmp.c_str());
            err = "新映射為空（至少要有一筆；若要停用映射請直接刪檔）";
            return false;
        }
    }

    // ── ③ 備份原檔（有的話）→ rename 上線（rename 為原子操作，不會留半寫的檔）──
    {
        std::ifstream cur(path);
        if (cur.good()) {
            cur.close();
            std::remove((path + ".bak").c_str());
            std::rename(path.c_str(), (path + ".bak").c_str());   // 失敗不阻斷，只是少一份備份
        }
    }
    if (std::rename(tmp.c_str(), path.c_str()) != 0) {
        std::remove(tmp.c_str());
        err = "rename 失敗，映射未更新：" + path;
        return false;
    }

    // ── ④ 重載進本實例（此後 open_all / annotate 立即使用新映射）─────────────
    std::string lerr, lwarn;
    if (!load_map(path, lerr, lwarn)) {
        err = "已寫檔但重載失敗（下次啟動會中止，請檢查 " + path + "）：" + lerr;
        return false;
    }
    printf("[cam_manager] cam_map 已更新：名稱對照 %zu 筆、MAC %zu 筆（備份 %s.bak）\n",
           name_map_.size(), mac_map_.size(), path.c_str());
    return true;
}

bool CamManager::parse_ccd_name(const std::string& s, uint16_t& cam_id) {
    if (s.size() != 5 || s.compare(0, 3, "CCD") != 0) return false;
    if (!std::isdigit((unsigned char)s[3]) || !std::isdigit((unsigned char)s[4])) return false;
    cam_id = (uint16_t)((s[3] - '0') * 10 + (s[4] - '0'));
    return true;
}

bool CamManager::resolve(std::vector<CamInfo>& infos, std::string& err) const {
    bool strict = has_map();
    std::vector<std::string> unbound;
    for (size_t i = 0; i < infos.size(); ++i) {
        CamInfo& ci = infos[i];
        uint16_t uid = 0;
        auto it = mac_map_.find(normalize_mac(ci.mac));
        auto nt = ci.user_id.empty() ? name_map_.end() : name_map_.find(ci.user_id);
        if (parse_ccd_name(ci.user_id, uid)) {
            // ① 相機自帶身分（權威）
            strict = true;
            ci.cam_id = uid;
            ci.ccd_id = ci.user_id;
            ci.bound = true;
            ci.bind_source = "user_id";
            if (it != mac_map_.end() && it->second.cam_id != uid)
                fprintf(stderr, "[cam_manager] ⚠ SN=%s DeviceUserID=%s 與 cam_map（MAC→cam%u）不一致，"
                                "以 DeviceUserID 為準；請更新或刪除 cam_map.json 該筆\n",
                        ci.serial.c_str(), ci.user_id.c_str(), it->second.cam_id);
        } else if (nt != name_map_.end()) {
            // ② 相機名稱（非 CCDnn，例：一鍵取像寫的 M4_6）→ cam_map.json 的名稱對照
            ci.cam_id = nt->second.cam_id;
            ci.ccd_id = nt->second.ccd_id.empty() ? ci.user_id : nt->second.ccd_id;
            ci.bound = true;
            ci.bind_source = "name";
            if (it != mac_map_.end() && it->second.cam_id != nt->second.cam_id)
                fprintf(stderr, "[cam_manager] ⚠ SN=%s 名稱 %s（→cam%u）與 MAC 綁定（→cam%u）不一致，"
                                "以名稱為準；請更新或刪除 cam_map.json 的 MAC 那筆\n",
                        ci.serial.c_str(), ci.user_id.c_str(), nt->second.cam_id, it->second.cam_id);
        } else if (it != mac_map_.end()) {
            // ② MAC 映射（過渡/備援）
            ci.cam_id = it->second.cam_id;
            ci.ccd_id = it->second.ccd_id;
            ci.bound = true;
            ci.bind_source = "mac";
        } else {
            // 未綁定：維持列舉 index，但誠實標 bound=false（不假裝已就位）
            ci.cam_id = (int)i;
            ci.ccd_id.clear();
            ci.bound = false;
            ci.bind_source.clear();
            unbound.push_back((ci.mac.empty() ? std::string("(無MAC)") : ci.mac) + " SN=" + ci.serial +
                              (ci.user_id.empty() ? "" : " UserID=\"" + ci.user_id + "\"（非 CCDnn 格式，也不在 cam_map 名稱對照）"));
        }
    }
    if (!strict) return true;

    std::vector<std::string> problems;
    if (!unbound.empty()) {
        // 不默默以列舉順序暫派：未知相機一旦頂用某個 CCD 槽位，配方/曝光/座標全會錯配
        std::string m = "下列相機沒有 CCD 身分（請設 Device User ID = CCDnn，"
                        "或把相機名稱 / MAC 補進 cam_map.json）：";
        for (size_t k = 0; k < unbound.size(); ++k) m += (k ? "、" : "") + unbound[k];
        problems.push_back(m);
    }
    std::map<int, std::string> seen;
    for (const auto& ci : infos) {
        if (!ci.bound) continue;
        auto ins = seen.emplace(ci.cam_id, ci.serial);
        if (!ins.second)
            problems.push_back("cam_id " + std::to_string(ci.cam_id) + "（" + ci.ccd_id + "）重複：SN=" +
                               ins.first->second + " 與 SN=" + ci.serial + "（換相機後舊機請改名或移除）");
    }
    if (problems.empty()) return true;
    err.clear();
    for (size_t k = 0; k < problems.size(); ++k) err += (k ? "；" : "") + problems[k];
    return false;
}

void CamManager::annotate(std::vector<CamInfo>& infos) const {
    std::string ignored;
    resolve(infos, ignored);
}

bool CamManager::open_all(int want, const std::string& cli_serial,
                          int64_t pkt_size, std::string& err, const OpenOpts& opts_in) {
    open_fail_ = OpenFailure{};
    open_fail_.requested = want > 0 ? want : 0;
    OpenOpts opts = opts_in;                                   // 正規化：排序去重
    std::sort(opts.disabled.begin(), opts.disabled.end());
    opts.disabled.erase(std::unique(opts.disabled.begin(), opts.disabled.end()), opts.disabled.end());
    const bool degraded = opts.degraded();
    const int  want_in  = want;     // 呼叫端給的 want（下方停用扣台數會改 want）
    // 成功時記下本陣列的設定（CHECK_HEALTH disabled_cams / GRAB_START 守門台數用）
    auto commit = [&](int required) { opts_ = opts; required_ = required; want_ = want_in; return true; };
    // 失敗時記結構化明細（err 字串不變）
    auto fail = [&](const char* kind, const std::string& msg) {
        open_fail_.kind = kind;
        err = msg;
        return false;
    };
    auto add_failed = [&](int cid, const std::string& ccd, const std::string& sn, const std::string& e) {
        open_fail_.failed.push_back(OpenFailure::Failed{cid, ccd, sn, e});
    };
    if (!cams_.empty()) {
        // ⚠️ 2026-07-30 實機抓到的靜默失效：
        //   idle 調參路徑（GET_CAM_NODES / TUNE_MEAN）會經 get_or_open_primary 開「一台」進 cams_。
        //   舊碼在 want<=0（ALL）時**無條件重用** cams_ → 之後的 GRAB_ARM 回 OK、armed=true，
        //   但實際只有那一台在取像（實測 CHECK_HEALTH cams=1）。37 台時等於整片面板少 36 顆 CCD，
        //   且沒有任何錯誤訊息。→ 只要目前這組是 idle 路徑開的，一律關掉重開。
        if (primary_only_) {
            stop_all();
        } else {
            // ARM 冪等：台數符合需求（或 ALL）直接重用已開陣列（每片重 ARM 零冷啟成本）；
            // 台數需求改變才關掉重開。重插拔相機請先 GRAB_STOP 再 ARM。
            // 降級設定（停用清單/台數覆蓋）與目前陣列不同 → 一律重開（舊陣列可能開著現在要停用的台）。
            if (opts != opts_) {
                stop_all();
            } else if (degraded) {
                if (want == want_) return true;
                stop_all();
            } else {
                if (want <= 0 || cams_.size() == (size_t)want) return true;
                stop_all();
            }
        }
    }
    primary_only_ = false;   // 以下為正式開陣列路徑

    auto infos = enumerate();
    open_fail_.available = (int)infos.size();
    if (infos.empty()) {
        for (const auto& b : all_bindings())    // 有映射 = 確知應在的槽位全數列為 missing
            open_fail_.missing.push_back(b.ccd_id.empty() ? "cam" + std::to_string(b.cam_id)
                                                                  : b.ccd_id);
        return fail("cam_count", "enumerate 找不到任何相機");
    }

    std::string rerr;
    if (!resolve(infos, rerr)) {
        // 身分不合：未綁定的台 + cam_id 重複的台逐一列出
        std::map<int, int> cnt;
        for (const auto& ci : infos) if (ci.bound) ++cnt[ci.cam_id];
        for (const auto& ci : infos) {
            if (!ci.bound)
                add_failed(-1, "", ci.serial, "無 CCD 身分" + (ci.user_id.empty() ? std::string()
                                                       : "（UserID=\"" + ci.user_id + "\" 非 CCDnn，也不在 cam_map 名稱對照）"));
            else if (cnt[ci.cam_id] > 1)
                add_failed(ci.cam_id, ci.ccd_id, ci.serial, "cam_id " + std::to_string(ci.cam_id) + " 重複");
        }
        return fail("cam_identity", rerr);
    }
    const std::set<int> dis(opts.disabled.begin(), opts.disabled.end());
    // cam_map 有綁定但這次沒列舉到的槽位（只列得出「有映射」者；純 UserID 陣列無法得知誰該在）
    // 已停用的槽位不算 missing（操作員明示「這台不要」）。
    {
        std::set<int> seen;
        for (const auto& ci : infos) if (ci.bound) seen.insert(ci.cam_id);
        for (const auto& b : all_bindings())
            if (!seen.count(b.cam_id) && !dis.count(b.cam_id))
                open_fail_.missing.push_back(b.ccd_id.empty() ? "cam" + std::to_string(b.cam_id)
                                                                      : b.ccd_id);
    }
    bool strict = false;
    for (const auto& ci : infos) strict = strict || ci.bound;

    // ---- 降級運轉：停用清單 → 實際要求台數 ----
    std::vector<int> dis_unknown;     // 停用了但列舉/cam_map 都找不到的 cam_id（不扣台數，見 OpenOpts 註解）
    std::string dis_note;             // 附在台數不足訊息後
    if (!dis.empty()) {
        if (!strict)
            return fail("cam_identity", "相機皆無 CCD 身分（DeviceUserID CCDnn / cam_map.json）→ cam_id 只是列舉順序，"
                                        "無法依 cam_id 停用相機；請先設定相機名稱或 cam_map");
        std::set<int> known;
        for (const auto& ci : infos) if (ci.bound) known.insert(ci.cam_id);
        for (const auto& b : all_bindings()) known.insert(b.cam_id);
        int sub = 0;
        for (int d : dis) { if (known.count(d)) ++sub; else dis_unknown.push_back(d); }
        std::string ids;
        for (int d : dis) ids += (ids.empty() ? "" : ",") + std::to_string(d);
        dis_note = "（已停用 cam_id [" + ids + "]";
        if (!dis_unknown.empty()) {
            std::string u;
            for (int d : dis_unknown) u += (u.empty() ? "" : ",") + std::to_string(d);
            dis_note += "；其中 [" + u + "] 不在列舉結果也不在 cam_map，未從要求台數扣除——"
                        "若該台確實缺席，請同時給 cam_count，或把它補進 cam_map.json";
            fprintf(stderr, "[cam_manager] ⚠ 停用的 cam_id [%s] 不在列舉結果也不在 cam_map → 不扣要求台數\n", u.c_str());
        }
        dis_note += "）";
        if (!opts.count_explicit && want > 0) {
            want = want - sub;
            if (want <= 0)
                return fail("cam_count", "停用 " + std::to_string(sub) + " 台後要求台數為 0，拒絕 ARM（至少要留一台）" + dis_note);
        }
        open_fail_.requested = want > 0 ? want : 0;
        // 停用的台不開（在線也不開）：從列舉結果拿掉
        for (const auto& ci : infos)
            if (ci.bound && dis.count(ci.cam_id))
                printf("[cam_manager] 降級運轉：cam%d%s%s 在線但已停用 → 不開啟\n", ci.cam_id,
                       ci.ccd_id.empty() ? "" : " = ", ci.ccd_id.c_str());
        infos.erase(std::remove_if(infos.begin(), infos.end(),
                                   [&](const CamInfo& ci) { return ci.bound && dis.count(ci.cam_id); }),
                    infos.end());
        if (infos.empty())
            return fail("cam_count", "停用後沒有任何可開的相機" + dis_note);
    }
    // 非嚴格 + 單台：沿用舊語意（auto/指定序號）。
    if (!strict && want == 1) {
        Entry e;
        e.cam = make_camera();
        if (!e.cam) {
            add_failed(0, "", cli_serial, "eBUS 外掛不可用");
            return fail("cam_open", "eBUS 外掛不可用（見上方訊息）");
        }
        e.cam_id = 0;
        e.serial = cli_serial;
        if (!e.cam->open(cli_serial, pkt_size, roi_, line_rate_hz_)) {
            const std::string why = e.cam->open_error();
            if (is_busy_error(why)) {
                add_failed(0, "", cli_serial, "相機被其他程式使用中（" + why + "）");
                return fail("busy", std::string(backend_name()) + " open failed (serial=" + cli_serial + ")：相機被其他程式使用中");
            }
            add_failed(0, "", cli_serial, why.empty() ? "open 失敗" : why);
            return fail("cam_open", std::string(backend_name()) + " open failed (serial=" + cli_serial + ")");
        }
        cams_.push_back(std::move(e));
        return commit(want);
    }

    // 決定「開哪些、各自的 cam_id 是多少」
    struct Pick { uint16_t cam_id; std::string serial, mac, ccd_id, source; };
    std::vector<Pick> picks;
    for (const auto& ci : infos)
        picks.push_back({(uint16_t)ci.cam_id, ci.serial, ci.mac, ci.ccd_id, ci.bind_source});

    if (strict) {
        // 依 cam_id 由小到大（--cam-count N 取前 N 台時才是決定性的，不隨列舉順序飄）
        std::sort(picks.begin(), picks.end(),
                  [](const Pick& a, const Pick& b) { return a.cam_id < b.cam_id; });
        // 單台且指定序號 → 只留該台（--serial 語意不變）
        if (!degraded && want == 1 && !cli_serial.empty() && cli_serial != "auto") {
            picks.erase(std::remove_if(picks.begin(), picks.end(),
                                       [&](const Pick& p) { return p.serial != cli_serial; }),
                        picks.end());
            if (picks.empty()) {
                open_fail_.missing.push_back("SN=" + cli_serial);
                return fail("cam_count", "列舉中找不到序號 " + cli_serial);
            }
        }
    } else {
        // ── 無任何身分來源：舊行為（列舉順序暫派）+ 明確警告 ──────────────────
        fprintf(stderr,
                "[cam_manager] ⚠ 相機皆無 DeviceUserID（CCDnn）且無 cam_map.json → cam_id 依列舉順序暫派 0..N-1；"
                "重插拔或加減相機後會對到別台。請在 pylon Viewer 設 Device User ID。\n");
    }

    // ⚠️ 已知限制（docs/code_review_20260802.md B4）：want<=0（ALL）無「應到幾台」基準——
    //   即使 cam_map 有 6 筆、只列舉到 5 台也照開照回 OK（fail-fast 只保護 want>0 的路徑）。
    size_t n = (want <= 0) ? picks.size() : std::min<size_t>((size_t)want, picks.size());
    if (want > 0 && picks.size() < (size_t)want) {
        open_fail_.available = (int)picks.size();
        return fail("cam_count", "可用相機 " + std::to_string(picks.size()) + " 台 < 要求 " +
                                 std::to_string(want) + " 台" + dis_note);
    }

    for (size_t i = 0; i < n; ++i) {
        Entry e;
        e.cam = make_camera();
        if (!e.cam) {
            add_failed(picks[i].cam_id, picks[i].ccd_id, picks[i].serial, "eBUS 外掛不可用");
            stop_all();
            return fail("cam_open", "eBUS 外掛不可用（見上方訊息）");
        }
        e.cam_id = picks[i].cam_id;
        e.serial = picks[i].serial;
        e.mac    = picks[i].mac;
        e.ccd_id = picks[i].ccd_id;
        e.bind_source = picks[i].source;
        if (!e.cam->open(e.serial, pkt_size, roi_, line_rate_hz_)) {
            const std::string why = e.cam->open_error();
            const bool busy = is_busy_error(why);
            add_failed(e.cam_id, e.ccd_id, e.serial,
                       busy ? "相機被其他程式使用中（" + why + "）" : (why.empty() ? "open 失敗" : why));
            stop_all();                     // fail-fast：不留半開陣列
            return fail(busy ? "busy" : "cam_open", "cam" + std::to_string(e.cam_id) + " (SN=" + e.serial + ") open 失敗" +
                        (busy ? "：相機被其他程式使用中" : ""));
        }
        cams_.push_back(std::move(e));
    }
    printf("[cam_manager] 開啟 %zu/%zu 台相機（want=%d）\n", cams_.size(), infos.size(), want);
    for (const auto& e : cams_)
        printf("[cam_manager]   cam%u%s%s  SN=%s  MAC=%s  來源=%s\n",
               e.cam_id, e.ccd_id.empty() ? "" : " = ", e.ccd_id.c_str(),
               e.serial.c_str(), e.mac.empty() ? "-" : e.mac.c_str(),
               e.bind_source.empty() ? "列舉順序(暫派)" : e.bind_source.c_str());
    if (degraded)
        printf("[cam_manager] 降級運轉：要求 %d 台%s%s\n", want, opts.count_explicit ? "（cam_count 覆蓋 CLI）" : "",
               dis_note.c_str());
    return commit(want);
}

void CamManager::start_all(uint64_t max_frames_per_cam, FrameCb cb) {
    for (auto& e : cams_) {
        e.cam->set_frame_callback(cb);      // 同一 cb，多 thread 併發呼叫（呼叫端 thread-safe）
        e.cam->set_max_frames(max_frames_per_cam);
        e.cam->start(e.cam_id);             // 逐台 arm；skew 由 IP 端玻璃前緣對位吸收
    }
    printf("[cam_manager] 啟動 %zu 台（每台 %llu 張%s）\n",
           cams_.size(), (unsigned long long)max_frames_per_cam,
           max_frames_per_cam == 0 ? "，連續" : "自動停");
}

void CamManager::stop_all() {
    for (auto& e : cams_) if (e.cam) e.cam->stop();
    cams_.clear();
    primary_only_ = false;
    opts_ = OpenOpts{};
    required_ = want_ = 0;
}

ICamera* CamManager::get(int cam_id) {
    for (auto& e : cams_)
        if ((int)e.cam_id == cam_id) return e.cam.get();
    return nullptr;
}

ICamera* CamManager::get_or_open_primary(const std::string& cli_serial, int64_t pkt_size) {
    if (!cams_.empty()) return cams_.front().cam.get();
    Entry e;
    e.cam = make_camera();
    if (!e.cam) return nullptr;
    e.cam_id = 0;
    e.serial = cli_serial;
    if (!e.cam->open(cli_serial, pkt_size, roi_, line_rate_hz_)) return nullptr;
    cams_.push_back(std::move(e));
    // 標記「這組是 idle 調參路徑開的、不是完整陣列」→ 下次 open_all 必須重開，
    // 否則 GRAB_ARM(ALL) 會把這一台當成整個陣列（靜默少台，見 open_all 註解）。
    primary_only_ = true;
    return cams_.front().cam.get();
}

int64_t CamManager::max_payload() const {
    int64_t m = 0;
    for (const auto& e : cams_) m = std::max(m, e.cam->payload_size());
    return m;
}

uint64_t CamManager::total_grabbed() const {
    uint64_t s = 0;
    for (const auto& e : cams_) s += e.cam->grabbed();
    return s;
}

uint64_t CamManager::total_dropped() const {
    uint64_t s = 0;
    for (const auto& e : cams_) s += e.cam->dropped();
    return s;
}

size_t CamManager::running_count() const {
    size_t n = 0;
    for (const auto& e : cams_) if (e.cam->is_running()) ++n;
    return n;
}

// B1：故障台彙總。故障後該台 is_running()==false，與「收滿自動停」外觀相同 →
// 必須靠 is_faulted() 區分，否則斷線會被當成正常收完（靜默假完成）。
size_t CamManager::faulted_count() const {
    size_t n = 0;
    for (const auto& e : cams_) if (e.cam->is_faulted()) ++n;
    return n;
}

std::vector<CamManager::Fault> CamManager::faults() const {
    std::vector<Fault> out;
    for (const auto& e : cams_) {
        if (!e.cam->is_faulted()) continue;
        out.push_back(Fault{e.cam_id, e.ccd_id, e.cam->fault_message()});
    }
    return out;
}


std::vector<CamInfo> CamManager::enumerate() const {
    if (backend_ == CamBackend::Ebus) {
        std::vector<CamInfo> out;
        if (ebus_plugin().enumerate) ebus_plugin().enumerate(&out);
        return out;
    }
    return CamPylon::enumerate_cameras();
}

std::unique_ptr<ICamera> CamManager::make_camera() const {
    // eBUS 外掛載不進來 → nullptr（呼叫端報錯）。不可退回 pylon 物件：會開到錯的相機。
    if (backend_ == CamBackend::Ebus)
        return ebus_plugin().create ? std::unique_ptr<ICamera>(ebus_plugin().create()) : nullptr;
    return std::make_unique<CamPylon>();
}
