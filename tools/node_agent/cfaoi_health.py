"""cfaoi_health — 節點硬體健康取樣與分級（cfaoi_agent HEALTH 指令用；2026-12-08）。

24 小時跑貨要能「一眼看到」每台機台的狀況：代理背景每 15 秒取樣一次、快取，Control 的燈列每 15 秒來拿。
每一項回傳 {id, cat, label, value, unit, level, why, warn, crit}，level：
  ok   正常
  warn 注意（可繼續生產，要排時間處理）
  bad  不可生產 / 硬體有立即風險
  na   讀不到（沒權限、沒這個感測器）—— 不影響燈號，只在細項說明原因
燈號（整台 = 所有項目裡最差的一項）與防抖（連續 2 次才轉色）在 Control 端做；這裡只給「這一次」的判定。

依據：ISA-18.2 / IEC 62682（告警分級、一個問題一個告警、只在異常時上色）、NVMe SMART（critical_warning、
percentage_used、media_errors）、SFF-8472 DOM（光模組自帶的 warning / alarm 門檻）、IF-MIB（CRC / error 增量）、
NVIDIA DCGM 健康項目（溫度、降頻原因、Xid）。

本模組只用標準函式庫、import 時不碰 Linux 專屬模組（Windows 上也能跑單元測試）；
sysfs 路徑都是模組常數，測試可以改指向假目錄，外部指令一律經呼叫端給的 run(args, timeout)。
"""
import json
import os
import re
import socket
import struct
import time

HWMON_SYS = "/sys/class/hwmon"
NET_SYS = "/sys/class/net"
IB_SYS = "/sys/class/infiniband"
NVME_SYS = "/sys/class/nvme"
NET_SKIP_PREFIX = ("lo", "docker", "veth", "tailscale", "br-", "virbr", "wg", "tun", "tap",
                   "enx", "usb")      # USB 網卡（手機分享 / 臨時加的）不是產線網路，不監控（2026-12-08 Addis）


def _is_wireless_nic(path):
    """WiFi 網卡（/sys/class/net/<n>/wireless 存在）：不是產線網路（Spark 內建 wlP9s9、DownGrab 借網的 USB WiFi），
    不監控——關掉 WiFi 不該亮紅燈（2026-12-20：兩台 Spark 的 wlP9s9 斷線被報異常）。"""
    return os.path.isdir(os.path.join(path, "wireless"))


def _is_usb_nic(path):
    """/sys/class/net/<n>/device 實體路徑經過 usb 匯流排 → USB 網卡（名稱不一定是 enx…）。"""
    try:
        return "/usb" in os.path.realpath(os.path.join(path, "device"))
    except OSError:
        return False

# 預設門檻（Control 可用 HEALTH params.thresholds 覆寫同名鍵）
DEFAULTS = {
    "cpu_temp_warn": 85.0, "cpu_temp_crit": 95.0,
    "gpu_temp_warn": 83.0, "gpu_temp_crit": 90.0,
    "nvme_temp_warn": 70.0, "nvme_temp_crit": 80.0,
    "other_temp_warn": 90.0, "other_temp_crit": 105.0,     # 感測器沒自帶 max / crit 時用
    "nvme_used_warn": 80.0, "nvme_used_crit": 95.0,        # NVMe percentage_used（壽命耗用 %）
    "disk_warn": 85.0, "disk_crit": 95.0,                  # 同 cfaoi_triage
    "mem_avail_warn": 15.0, "mem_avail_crit": 5.0,         # 可用記憶體 %（低於）
    "nic_err_warn": 1.0, "nic_err_crit": 100.0,            # CRC + rx_errors 每分鐘增量
    "time_offset_warn": 1.0,                               # 秒（同 Control 不變式：>1 秒結果日期會對不上）
    "reboot_recent_s": 600.0,                              # 開機不到 10 分鐘 → 注意（意外重開？）
    "switch_crc_warn": 1.0, "switch_crc_crit": 100.0,      # 交換機埠 CRC 每分鐘增量
}

CPU_CHIPS = ("coretemp", "k10temp", "zenpower", "cpu_thermal", "cpu-thermal", "acpitz", "soc_thermal", "tegra")
# NVIDIA Xid（同 tools/triage/cfaoi_triage.py XID_HW / XID_APP）
XID_HW = {48: "GPU 記憶體雙位元錯誤（DBE）", 62: "GPU 內部微控制器停止", 63: "ECC 頁面退役", 64: "ECC 頁面退役失敗",
          74: "NVLink 錯誤", 79: "GPU 從匯流排掉線", 92: "高單位元 ECC 錯誤率", 94: "可修正 ECC 錯誤（已隔離）",
          95: "不可修正 ECC 錯誤", 119: "GSP 逾時", 120: "GSP 錯誤", 122: "SPI PMU RPC 讀取失敗", 123: "SPI PMU RPC 寫入失敗",
          140: "ECC 未修復錯誤"}
RANK = {"na": 0, "ok": 1, "warn": 2, "bad": 3}


def worst(levels):
    lv = "ok"
    for x in levels:
        if RANK.get(x, 0) > RANK[lv]:
            lv = x
    return lv


def item(id_, cat, label, value=None, unit="", level="ok", why="", warn=None, crit=None):
    return {"id": id_, "cat": cat, "label": label, "value": value, "unit": unit,
            "level": level, "why": why, "warn": warn, "crit": crit}


def _rd(path, default=None):
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            return f.read().strip()
    except OSError:
        return default


def _num(s, scale=1.0):
    try:
        return float(s) / scale
    except (TypeError, ValueError):
        return None


def _hi(value, warn, crit, unit, what):
    """越高越糟：>= crit → bad、>= warn → warn。"""
    if value is None:
        return "na", f"讀不到{what}"
    if crit is not None and value >= crit:
        return "bad", f"{what} {value:g}{unit} ≥ 上限 {crit:g}{unit}"
    if warn is not None and value >= warn:
        return "warn", f"{what} {value:g}{unit} ≥ 注意值 {warn:g}{unit}"
    return "ok", ""


class State:
    """兩次取樣之間要記的東西（計數器前值、看過 UP 的介面），算每分鐘增量用。"""

    def __init__(self):
        self.prev = {}          # key -> (t, value)
        self.seen_up = set()    # 曾經 carrier=1 / ACTIVE 的介面（之後掉了才算異常；從沒接的埠不列）
        self.max_speed = {}     # iface -> 看過的最高速率
        self.mod_seen = set()   # 交換機：看過有模組的埠（之後變空 = 被拔 / 脫落）
        self.mod_gone = {}      # 交換機：埠 -> 模組消失的時間（非預期埠 1 小時後不再列）
        self.nodom = {}         # 交換機：確認過「不支援 diagnosis」的埠 -> 當時 log 裡這埠最後一次插拔的時間（模組換過就忘掉）

    def rate_per_min(self, key, value, now):
        """計數器每分鐘增量；第一次 / 計數器歸零（重開機、驅動重載）→ None。"""
        p = self.prev.get(key)
        self.prev[key] = (now, value)
        if p is None or value < p[1] or now <= p[0]:
            return None
        return (value - p[1]) * 60.0 / (now - p[0])


# ── 主機 ─────────────────────────────────────────────────────────────
def hwmon_items(th):
    """每顆晶片一項（取該晶片最熱的感測器），風扇每顆一項。"""
    out = []
    try:
        chips = sorted(os.listdir(HWMON_SYS))
    except OSError:
        return out
    for hw in chips:
        base = os.path.join(HWMON_SYS, hw)
        name = _rd(os.path.join(base, "name"), hw) or hw
        try:
            files = sorted(os.listdir(base))
        except OSError:
            continue
        hottest = None     # (value, label, max, crit)
        for fn in files:
            m = re.match(r"^temp(\d+)_input$", fn)
            if not m:
                continue
            v = _num(_rd(os.path.join(base, fn)), 1000.0)
            if v is None or v <= -40 or v > 200:          # 未接的感測器常回 -128 / 255
                continue
            n = m.group(1)
            lab = _rd(os.path.join(base, f"temp{n}_label"), f"temp{n}")
            mx = _num(_rd(os.path.join(base, f"temp{n}_max")), 1000.0)
            cr = _num(_rd(os.path.join(base, f"temp{n}_crit")), 1000.0)
            if hottest is None or v > hottest[0]:
                hottest = (v, lab, mx, cr)
        if hottest is not None:
            v, lab, mx, cr = hottest
            low = name.lower()
            if any(c in low for c in CPU_CHIPS):
                cat, w, c, what = "主機", th["cpu_temp_warn"], th["cpu_temp_crit"], "CPU 溫度"
            elif low.startswith("nvme"):
                cat, w, c, what = "儲存", th["nvme_temp_warn"], th["nvme_temp_crit"], "NVMe 溫度"
            else:
                # 其他晶片（網卡、主機板…）：以感測器自帶的 max / crit 為準（合理範圍內），沒有才用通用值
                cat, what = "主機", ("網卡晶片溫度" if low.startswith(("mlx", "ixgbe", "i40e", "ice", "bnxt"))
                                     else "Wi-Fi 晶片溫度" if low.startswith(("mt79", "iwl", "ath")) else "溫度")
                # 同型晶片多顆（4 張 mlx5 都叫 mlx5）→ 附上它掛的網卡名，才分得出是哪一張
                try:
                    nets = sorted(os.listdir(os.path.join(base, "device", "net")))
                except OSError:
                    nets = []
                if nets:
                    lab = nets[0]
                w = mx if mx and 40 < mx < 150 else th["other_temp_warn"]
                c = cr if cr and 40 < cr < 160 else th["other_temp_crit"]
                if c <= w:
                    c = w + 10
            lv, why = _hi(round(v, 1), w, c, "°C", what)
            out.append(item(f"temp:{name}:{hw}", cat, f"{what}（{name}{'' if lab.startswith('temp') else ' ' + lab}）",
                            round(v, 1), "°C", lv, why, w, c))
        for fn in files:
            m = re.match(r"^fan(\d+)_input$", fn)
            if not m:
                continue
            n = m.group(1)
            rpm = _num(_rd(os.path.join(base, fn)))
            mn = _num(_rd(os.path.join(base, f"fan{n}_min")))
            lab = _rd(os.path.join(base, f"fan{n}_label"), f"fan{n}")
            if rpm is None:
                continue
            if rpm <= 0 and (mn or 0) > 0:
                lv, why = "bad", "風扇停轉（0 rpm）"
            elif mn and rpm < mn:
                lv, why = "warn", f"轉速 {rpm:g} rpm 低於下限 {mn:g}"
            else:
                lv, why = "ok", ""
            if rpm <= 0 and not mn:
                continue       # 沒設下限又是 0 → 多半是沒接的風扇插座，不列
            out.append(item(f"fan:{name}:{n}", "主機", f"風扇（{name} {lab}）", rpm, "rpm", lv, why, mn, 0))
    return out


def memory_item(th, meminfo_path="/proc/meminfo"):
    mem = {}
    try:
        with open(meminfo_path) as f:
            for line in f:
                k, v = line.split(":", 1)
                mem[k] = int(v.split()[0])
    except (OSError, ValueError):
        return item("mem", "主機", "可用記憶體", None, "%", "na", "讀不到 /proc/meminfo")
    tot, av = mem.get("MemTotal", 0), mem.get("MemAvailable", 0)
    if not tot:
        return item("mem", "主機", "可用記憶體", None, "%", "na", "讀不到總記憶體")
    pct = round(av * 100.0 / tot, 1)
    w, c = th["mem_avail_warn"], th["mem_avail_crit"]
    lv, why = ("bad", f"可用記憶體只剩 {pct}%（< {c:g}%）") if pct < c else \
              ("warn", f"可用記憶體 {pct}%（< {w:g}%）") if pct < w else ("ok", "")
    return item("mem", "主機", "可用記憶體", pct, "%", lv, why, w, c)


def disk_item(path, th, label):
    try:
        st = os.statvfs(path)
    except (OSError, AttributeError):
        return item(f"disk:{path}", "儲存", label, None, "%", "na", f"讀不到 {path}")
    total = st.f_blocks * st.f_frsize
    free = st.f_bavail * st.f_frsize
    if not total:
        return item(f"disk:{path}", "儲存", label, None, "%", "na", "容量 0")
    pct = round((total - free) * 100.0 / total, 1)
    lv, why = _hi(pct, th["disk_warn"], th["disk_crit"], "%", "使用率")
    return item(f"disk:{path}", "儲存", f"{label}（{path}，{total / 1e9:.0f} GB）", pct, "%", lv, why,
                th["disk_warn"], th["disk_crit"])


def uptime_item(th, uptime_path="/proc/uptime"):
    up = _num((_rd(uptime_path, "") or "").split(" ")[0])
    if up is None:
        return item("uptime", "主機", "開機時間", None, "s", "na", "讀不到 /proc/uptime")
    if up < th["reboot_recent_s"]:
        return item("uptime", "主機", "開機時間", round(up), "s", "warn",
                    f"{int(up // 60)} 分鐘前才開機（有排定的重開嗎？意外重開要查電源）", th["reboot_recent_s"])
    d, h = int(up // 86400), int(up % 86400 // 3600)
    return item("uptime", "主機", "開機時間", f"{d} 天 {h} 小時" if d else f"{h} 小時 {int(up % 3600 // 60)} 分", "", "ok", "")


def timesync_item(ts, th):
    if not ts:
        return item("time", "主機", "時間同步", None, "", "na", "讀不到校時狀態")
    off = ts.get("offset_s")
    src = ts.get("source") or ""
    if not ts.get("synced"):
        return item("time", "主機", "時間同步", off, "s", "warn",
                    f"未同步（{ts.get('daemon', '')} {src}）→ 結果日期 / log 時間可能對不上")
    if off is not None and abs(off) > th["time_offset_warn"]:
        return item("time", "主機", "時間同步", round(off, 3), "s", "warn",
                    f"時間差 {off:+.3f}s > {th['time_offset_warn']:g}s", th["time_offset_warn"])
    if off is None:
        return item("time", "主機", "時間同步", "已同步", "", "ok", src)
    return item("time", "主機", "時間同步", f"已同步（差 {off * 1000:+.0f} ms）", "", "ok", src)


def service_items(services, is_ip):
    """服務：開機自啟（enabled）卻沒在跑 → bad；Grab 異常重生 → warn（IP 舊版每片重生，次數無意義）。
    IP 生產 / 調參 / 手動互斥 → 只要有一個在跑就算正常。"""
    out = []
    services = [s for s in (services or []) if s.get("installed", True)]
    if not services:
        return out
    if is_ip:
        running = [s for s in services if s.get("active") == "active"]
        failed = [s for s in services if s.get("active") == "failed"]
        if running:
            lv, why = "ok", "、".join(s.get("label", s["unit"]) for s in running) + " 運作中"
        elif any(s.get("enabled") == "enabled" for s in services) or failed:
            lv, why = "bad", "IP 檢測沒有任何模式在跑" + ("（服務失敗）" if failed else "")
        else:
            lv, why = "ok", "手動模式，目前未啟動"
        out.append(item("svc:ip", "服務", "IP 檢測服務", len(running), "", lv, why))
        return out
    for s in services:
        act, en, rs = s.get("active", "unknown"), s.get("enabled", ""), int(s.get("restarts") or 0)
        if act == "failed" or (en == "enabled" and act != "active"):
            lv, why = "bad", f"{s.get('label', s['unit'])} 沒在跑（{act}）"
        elif rs > 0:
            lv, why = "warn", f"異常重生 {rs} 次"
        elif act == "active":
            lv, why = "ok", "運作中"
        else:
            lv, why = "ok", "手動，未啟動"
        out.append(item(f"svc:{s['unit']}", "服務", s.get("label", s["unit"]), act, "", lv, why))
    return out


def gpu_items(run, th):
    """nvidia-smi：溫度、功耗、降頻原因（熱 / 電源）。新版欄位 clocks_event_reasons，舊版 clocks_throttle_reasons。"""
    base = "index,name,temperature.gpu,power.draw"
    out = []
    rows = None
    for reasons in ("clocks_event_reasons", "clocks_throttle_reasons"):
        q = f"{base},{reasons}.hw_thermal_slowdown,{reasons}.sw_thermal_slowdown,{reasons}.hw_power_brake_slowdown"
        rc, txt, _ = run(["nvidia-smi", f"--query-gpu={q}", "--format=csv,noheader,nounits"], 5)
        if rc == 127:
            return out                     # 沒有 GPU / 驅動 → 不列
        if rc == 0:
            rows = [[c.strip() for c in l.split(",")] for l in txt.strip().splitlines() if l.strip()]
            break
    if rows is None:
        rc, txt, err = run(["nvidia-smi", f"--query-gpu={base}", "--format=csv,noheader,nounits"], 5)
        if rc != 0:
            return [item("gpu", "GPU", "GPU", None, "", "bad", f"nvidia-smi 失敗：{(err or txt).strip()[:120]}")]
        rows = [[c.strip() for c in l.split(",")] + ["", "", ""] for l in txt.strip().splitlines() if l.strip()]
    for r in rows:
        if len(r) < 4:
            continue
        idx, name, temp = r[0], r[1], _num(r[2])
        lv, why = _hi(temp, th["gpu_temp_warn"], th["gpu_temp_crit"], "°C", "GPU 溫度")
        flags = [lbl for v, lbl in zip(r[4:7], ("硬體過熱降頻", "軟體過熱降頻", "電源降頻")) if v.lower() == "active"]
        if flags and lv == "ok":
            lv, why = "warn", "、".join(flags)
        elif flags:
            why += "；" + "、".join(flags)
        out.append(item(f"gpu:{idx}", "GPU", f"GPU {idx} 溫度（{name}）", temp, "°C", lv, why,
                        th["gpu_temp_warn"], th["gpu_temp_crit"]))
        pw = _num(r[3])
        if pw is not None:
            out.append(item(f"gpu_power:{idx}", "GPU", f"GPU {idx} 功耗", pw, "W", "ok", ""))
    return out


def xid_item(run):
    """近 24 小時 kernel log 的 NVIDIA Xid：硬體類 → bad、其他 → warn。讀不到 journal（權限）→ na。"""
    rc, txt, err = run(["journalctl", "-k", "--since", "-24h", "--no-pager", "-q", "-g", "NVRM: Xid"], 10)
    # 不在 systemd-journal 群組時 journalctl 照樣 rc=1（「沒有符合」）+ 提示「not seeing messages from other users
    # and the system」→ 那其實是看不到 kernel log，不能當成 0 次（12-08 下ip：sudoers 裝了但 user 服務還沒拿到新群組）
    if rc not in (0, 1) or re.search(r"(?i)not seeing messages|permission denied|no journal files", err or ""):
        return item("xid", "GPU", "GPU 錯誤（Xid，24 小時）", None, "", "na",
                    f"讀不到 kernel log（{(err or '').strip()[:80] or rc}）→ 代理帳號要在 systemd-journal 群組（重新登入 / 重開機後生效）")
    hw, app = [], []
    for line in (txt or "").splitlines():
        m = re.search(r"Xid \([^)]*\): (\d+)", line)
        if m:
            x = int(m.group(1))
            (hw if x in XID_HW else app).append(x)
    if hw:
        return item("xid", "GPU", "GPU 錯誤（Xid，24 小時）", len(hw) + len(app), "次", "bad",
                    "硬體類 Xid：" + "、".join(f"{x} {XID_HW[x]}" for x in sorted(set(hw))))
    if app:
        return item("xid", "GPU", "GPU 錯誤（Xid，24 小時）", len(app), "次", "warn",
                    "程式類 Xid：" + "、".join(str(x) for x in sorted(set(app))) + "（看是哪支程式）")
    return item("xid", "GPU", "GPU 錯誤（Xid，24 小時）", 0, "次", "ok", "")


def nvme_items(run, th, st, now):
    """NVMe SMART（sudo -n nvme smart-log，靠 install_health_sudoers.sh 的唯讀規則）。"""
    out = []
    try:
        devs = sorted(d for d in os.listdir(NVME_SYS) if re.match(r"^nvme\d+$", d))
    except OSError:
        return out
    for d in devs:
        model = (_rd(os.path.join(NVME_SYS, d, "model"), "") or "").strip()
        rc, txt, err = run(["sudo", "-n", "/usr/sbin/nvme", "smart-log", f"/dev/{d}", "-o", "json"], 8)
        lab = f"{d}{'（' + model + '）' if model else ''}"
        if rc != 0:
            out.append(item(f"nvme:{d}", "儲存", f"硬碟健康 {lab}", None, "", "na",
                            "讀不到 SMART（未安裝 install_health_sudoers.sh 規則或沒有 nvme-cli）"))
            continue
        try:
            js = json.loads(txt)
        except ValueError:
            out.append(item(f"nvme:{d}", "儲存", f"硬碟健康 {lab}", None, "", "na", "SMART 輸出看不懂"))
            continue
        cw = int(js.get("critical_warning", 0) or 0)
        used = _num(js.get("percent_used", js.get("percentage_used")))
        media = int(js.get("media_errors", 0) or 0)
        rate = st.rate_per_min(f"nvme_media:{d}", media, now)
        if cw:
            bits = [b for i, b in enumerate(("備用區不足", "溫度超限", "可靠度下降", "唯讀模式", "揮發性備份失效",
                                            "持久記憶體異常")) if cw & (1 << i)]
            lv, why = "bad", "critical_warning：" + "、".join(bits or [str(cw)])
        elif used is not None and used >= th["nvme_used_crit"]:
            lv, why = "bad", f"壽命已用 {used:g}%（≥ {th['nvme_used_crit']:g}%）→ 盡快換碟"
        elif rate:
            lv, why = "warn", f"媒體錯誤增加（累計 {media}）"
        elif used is not None and used >= th["nvme_used_warn"]:
            lv, why = "warn", f"壽命已用 {used:g}%（≥ {th['nvme_used_warn']:g}%）→ 排換碟"
        else:
            lv, why = "ok", f"壽命已用 {used:g}%、媒體錯誤 {media}" if used is not None else ""
        out.append(item(f"nvme:{d}", "儲存", f"硬碟健康 {lab}", used, "%", lv, why,
                        th["nvme_used_warn"], th["nvme_used_crit"]))
    return out


BLOCK_SYS = "/sys/block"


def sata_items(run, st, now):
    """SATA / SAS 硬碟 SMART（sudo -n smartctl -j -a，靠 install_health_sudoers.sh 的唯讀規則）。
    2026-12-08：Grab 兩台是 SATA 碟，原本只讀 NVMe → 沒有硬碟溫度 / 健康。USB 隨身碟不列。"""
    out = []
    try:
        devs = sorted(d for d in os.listdir(BLOCK_SYS) if re.match(r"^sd[a-z]+$", d))
    except OSError:
        return out
    for d in devs:
        base = os.path.join(BLOCK_SYS, d)
        if _rd(os.path.join(base, "removable")) == "1" or _is_usb_nic(base):
            continue
        rc, txt, err = run(["sudo", "-n", "/usr/sbin/smartctl", "-j", "-a", f"/dev/{d}"], 15)
        try:
            js = json.loads(txt or "")
        except ValueError:
            js = None
        model = ((js or {}).get("model_name") or _rd(os.path.join(base, "device", "model"), "") or "").strip()
        lab = f"{d}{'（' + model + '）' if model else ''}"
        # smartctl 的 rc 是位元旗標：bit0/1 = 指令 / 開裝置失敗；其他位元是健康狀態，照樣有 JSON
        if js is None or (rc & 0x3):
            out.append(item(f"sata:{d}", "儲存", f"硬碟健康 {lab}", None, "", "na",
                            "讀不到 SMART（未安裝 install_health_sudoers.sh 規則或沒有 smartmontools）"))
            continue
        hdd = int((js.get("rotation_rate") or 0)) > 0
        attrs = {a.get("id"): a for a in ((js.get("ata_smart_attributes") or {}).get("table") or [])}
        raw = lambda i: int(((attrs.get(i) or {}).get("raw") or {}).get("value") or 0)
        realloc, pending, uncorr = raw(5), raw(197), raw(198)
        passed = (js.get("smart_status") or {}).get("passed")
        temp = _num((js.get("temperature") or {}).get("current"))
        grow = st.rate_per_min(f"sata_realloc:{d}", realloc + pending + uncorr, now)
        if passed is False:
            lv, why = "bad", "SMART 自我評估失敗 → 立刻備份、換碟"
        elif pending or uncorr:
            lv, why = "warn", f"待重映射 {pending}、無法修正 {uncorr} 個磁區 → 排程換碟"
        elif grow:
            lv, why = "warn", f"重映射磁區增加（累計 {realloc}）→ 排程換碟"
        else:
            lv, why = "ok", f"SMART 通過、重映射 {realloc}"
        out.append(item(f"sata:{d}", "儲存", f"硬碟健康 {lab}", "通過" if passed else ("失敗" if passed is False else "—"), "", lv, why))
        if temp is not None:
            w, c = (55, 60) if hdd else (70, 80)
            tlv, twhy = _hi(temp, w, c, "°C", "硬碟溫度")
            out.append(item(f"temp:sata:{d}", "儲存", f"硬碟溫度 {lab}", temp, "°C", tlv, twhy, w, c))
    return out


def nic_items(th, st, now, camera_nics=()):
    """實體網卡：曾經接上又斷 → bad；速率掉到比看過的低 → warn；CRC + rx_errors 每分鐘增量分級。
    camera_nics：這台有「預期相機清單」時的相機網孔（plant.json use=camera）——斷線不單獨報，改由 camera_items 的
    「相機到齊沒」判定（相機換插別的網孔、空網孔拔線都不該亮紅燈；2026-12-28 Addis：M6 六顆都偵測到就綠燈）。"""
    out = []
    try:
        names = sorted(os.listdir(NET_SYS))
    except OSError:
        return out
    for n in names:
        if n.startswith(NET_SKIP_PREFIX) or not os.path.exists(os.path.join(NET_SYS, n, "device")) \
                or _is_usb_nic(os.path.join(NET_SYS, n)) or _is_wireless_nic(os.path.join(NET_SYS, n)):
            continue
        p = os.path.join(NET_SYS, n)
        carrier = _rd(os.path.join(p, "carrier"))
        up = carrier == "1"
        if up:
            st.seen_up.add(n)
        elif n not in st.seen_up:
            continue                        # 從沒接過的埠不列
        if not up:
            if n in camera_nics:
                continue                    # 相機網孔：看相機到齊沒（camera_items）
            out.append(item(f"nic:{n}", "網路", f"網卡 {n}", "DOWN", "", "bad", "連線中斷（原本有接）"))
            continue
        speed = _num(_rd(os.path.join(p, "speed")))
        if speed is not None and speed > 0:
            st.max_speed[n] = max(st.max_speed.get(n, 0), speed)
        errs = 0
        for k in ("rx_crc_errors", "rx_errors"):
            v = _num(_rd(os.path.join(p, "statistics", k)))
            errs += int(v or 0)
        rate = st.rate_per_min(f"nic_err:{n}", errs, now)
        lv, why = "ok", ""
        # speed -1 = 驅動不回報（USB 網卡 enx…）→ 不比速率（原本 0 > -1 成立，再讀 max_speed[n] KeyError，整段網卡檢查中斷）
        if speed is not None and speed > 0 and st.max_speed.get(n, 0) > speed:
            lv, why = "warn", f"速率 {speed:g} Mb/s 低於原本 {st.max_speed[n]:g} Mb/s（線材 / 模組？）"
        if rate is not None and rate >= th["nic_err_crit"]:
            lv, why = "bad", f"接收錯誤每分鐘 {rate:.0f} 筆"
        elif rate is not None and rate >= th["nic_err_warn"] and lv == "ok":
            lv, why = "warn", f"接收錯誤增加（每分鐘 {rate:.1f} 筆，CRC / rx_errors）"
        out.append(item(f"nic:{n}", "網路", f"網卡 {n}", f"{speed:g} Mb/s" if speed and speed > 0 else "UP", "", lv, why))
    return out


# ── 相機到齊（GigE Vision 探索；2026-12-28）──────────────────────────────
# 預期清單 = plant.json 現用 profile 裡 link.host 是這台、沒標 "enabled": false 的相機。
# 比對用 MAC / 相機名稱（DeviceUserID）/ 序號，接在哪張網卡都算（實際 IP、網孔和 plant 不同也不影響）。
PLANT_JSON = os.environ.get("CFAOI_PLANT_JSON", "")
GVCP_PORT = 3956


def _norm_mac(m):
    return re.sub(r"[^0-9a-f]", "", (m or "").lower())


def load_camera_plan(path, host):
    """→ (預期相機 [{id, mac, serial}], 相機網孔 set)。讀不到 / 這台沒有相機 → ([], set())。"""
    try:
        with open(path, encoding="utf-8") as f:
            p = json.load(f)
    except (OSError, ValueError):
        return [], set()
    prof = (p.get("profiles") or {}).get("active") or ""
    cams = (p.get("cameras") or {}).get(prof) or []
    hl = host.lower()
    exp = [{"id": c.get("id") or "", "mac": _norm_mac(c.get("mac")), "serial": str(c.get("serial") or "")}
           for c in cams if isinstance(c, dict) and c.get("enabled", True) is not False
           and str((c.get("link") or {}).get("host") or "").lower() == hl]
    nics = set()
    for h in p.get("hosts") or []:
        if str(h.get("name") or "").lower() == hl:
            nics = {n.get("iface") for n in h.get("nics") or [] if n.get("use") == "camera" and n.get("iface")}
    return exp, (nics if exp else set())


def _iface_ipv4(n):
    """網卡的第一個 IPv4（ip -4 -o addr 太重；用 SIOCGIFADDR）。沒有 → None。"""
    try:
        import fcntl
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            r = fcntl.ioctl(s.fileno(), 0x8915, struct.pack("256s", n[:15].encode()))
            return socket.inet_ntoa(r[20:24])
        finally:
            s.close()
    except (OSError, ImportError):
        return None


def gige_discover(ifaces, wait=1.0):
    """在每張網卡同時送 GVCP DISCOVERY（要求廣播回覆），收 wait 秒。→ {mac: {name, serial, ip, iface, model}}。"""
    socks, found = [], {}
    pkt = struct.pack(">BBHHH", 0x42, 0x11, 0x0002, 0, 1)
    for n in ifaces:
        ip = _iface_ipv4(n)
        if not ip:
            continue
        try:
            s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            s.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
            try:
                s.setsockopt(socket.SOL_SOCKET, 25, n.encode())      # SO_BINDTODEVICE：廣播一定從這張網卡出去
                s.bind(("", 0))     # 綁網卡、不綁 IP：相機不在同網段時回的是廣播，綁單一 IP 會收不到
            except OSError:
                s.bind((ip, 0))
            s.setblocking(False)
            for d in ("255.255.255.255", ip.rsplit(".", 1)[0] + ".255"):
                try:
                    s.sendto(pkt, (d, GVCP_PORT))
                except OSError:
                    pass
            socks.append((n, s))
        except OSError:
            continue
    import select
    end = time.time() + wait
    try:
        while socks and time.time() < end:
            r, _, _ = select.select([s for _, s in socks], [], [], max(0.0, end - time.time()))
            for s in r:
                n = next(k for k, v in socks if v is s)
                try:
                    data, _ = s.recvfrom(2048)
                except OSError:
                    continue
                if len(data) < 8 + 248:
                    continue
                q = data[8:]
                mac = "".join("%02x" % b for b in q[10:16])
                txt = lambda a, b: q[a:b].split(b"\0")[0].decode("ascii", "replace").strip()
                found[mac] = {"name": txt(232, 248), "serial": txt(216, 232), "model": txt(104, 136),
                              "ip": socket.inet_ntoa(q[36:40]), "iface": n}
    finally:
        for _, s in socks:
            s.close()
    return found


def camera_items(expected, discover):
    """預期相機都找到 → ok；少任何一顆 → bad（列出缺哪幾顆）。expected 空 → 不列。"""
    if not expected:
        return []
    try:
        found = discover()
    except Exception as e:  # noqa: BLE001
        return [item("cams", "相機", "相機到齊", None, "", "na", f"相機探索失敗：{e}")]
    names = {v["name"].lower(): k for k, v in found.items() if v.get("name")}
    serials = {v["serial"]: k for k, v in found.items() if v.get("serial")}
    missing = [c["id"] for c in expected
               if not ((c["mac"] and c["mac"] in found) or (c["id"] and c["id"].lower() in names)
                       or (c["serial"] and c["serial"] in serials))]
    ok = len(expected) - len(missing)
    val = f"{ok}/{len(expected)}"
    if missing:
        return [item("cams", "相機", "相機到齊", val, "", "bad",
                     "沒偵測到：" + "、".join(missing) + "（看相機電源 / 網路線 / 網孔燈）")]
    return [item("cams", "相機", "相機到齊", val, "", "ok", "")]


RDMA_COUNTERS = ("out_of_sequence", "packet_seq_err", "local_ack_timeout_err", "rnr_nak_retry_err")


def rdma_items(st, now):
    out = []
    try:
        devs = sorted(os.listdir(IB_SYS))
    except OSError:
        return out
    for d in devs:
        try:
            ports = sorted(os.listdir(os.path.join(IB_SYS, d, "ports")))
        except OSError:
            continue
        for pn in ports:
            p = os.path.join(IB_SYS, d, "ports", pn)
            state = (_rd(os.path.join(p, "state"), "") or "")
            active = "ACTIVE" in state
            key = f"{d}/{pn}"
            if active:
                st.seen_up.add("ib:" + key)
            elif "ib:" + key not in st.seen_up:
                continue
            if not active:
                out.append(item(f"rdma:{key}", "網路", f"RDMA {key}", state, "", "bad", "RDMA 埠不是 ACTIVE（原本是）"))
                continue
            total, have = 0, False
            for c in RDMA_COUNTERS:
                v = _num(_rd(os.path.join(p, "hw_counters", c)))
                if v is not None:
                    total += int(v)
                    have = True
            sym = _num(_rd(os.path.join(p, "counters", "symbol_error")))
            if sym is not None:
                total += int(sym)
                have = True
            rate = st.rate_per_min(f"rdma:{key}", total, now) if have else None
            lv, why = ("warn", f"RDMA 重傳 / 序號錯誤增加（每分鐘 {rate:.1f}）") if rate else ("ok", "")
            out.append(item(f"rdma:{key}", "網路", f"RDMA {key}", "ACTIVE", "", lv, why))
    return out


def sample_host(ctx, st, th=None):
    """一次完整取樣。ctx：run(args, timeout)、timesync()、services()、is_ip、disk_paths [(path, label)]。"""
    th = dict(DEFAULTS, **(th or {}))
    now = time.time()
    items = []
    for fn in (lambda: hwmon_items(th),
               lambda: [memory_item(th)],
               lambda: [disk_item(p, th, lab) for p, lab in ctx.get("disk_paths", [("/", "系統碟")])],
               lambda: [uptime_item(th)],
               lambda: [timesync_item(ctx["timesync"](), th)] if ctx.get("timesync") else [],
               lambda: service_items(ctx["services"](), ctx.get("is_ip", False)) if ctx.get("services") else [],
               lambda: gpu_items(ctx["run"], th),
               lambda: [xid_item(ctx["run"])] if os.path.exists("/proc/driver/nvidia") or ctx.get("force_xid") else [],
               lambda: nvme_items(ctx["run"], th, st, now),
               lambda: sata_items(ctx["run"], st, now),
               lambda: nic_items(th, st, now, ctx.get("camera_nics", ())),
               lambda: camera_items(ctx.get("expected_cams", []), ctx.get("discover") or (lambda: {})),
               lambda: rdma_items(st, now)):
        try:
            items.extend(fn())
        except Exception as e:  # noqa: BLE001 — 單一項目壞掉不能讓整份健康報告消失
            items.append(item("sampler", "主機", "健康取樣", None, "", "na", f"取樣程式錯誤：{e}"))
    items.sort(key=lambda x: (-RANK.get(x["level"], 0), x["cat"], x["label"]))
    return {"at": now, "level": worst(i["level"] for i in items), "items": items}


# ── 交換機（HPE Comware 5945，經 console；只用 display 指令）──────────────────
PORT_FULL = {"WGE": "Twenty-FiveGigE", "HGE": "HundredGigE", "XGE": "Ten-GigabitEthernet", "GE": "GigabitEthernet",
             "FGE": "FortyGigE"}
_FULL2SHORT = sorted(((v, k) for k, v in PORT_FULL.items()), key=lambda x: -len(x[0]))


def short_port(name):
    for full, short in _FULL2SHORT:
        if name.startswith(full):
            return short + name[len(full):]
    return name


def parse_environment(txt):
    """display environment → [{slot, sensor, temp, lower, warn, alarm}]。
    Comware：Slot  Sensor  Temperature  Lower  Warning  Alarm  Shutdown（sensor 名稱可能含空白，例 hotspot 1）。"""
    out = []
    for line in txt.splitlines():
        m = re.match(r"^\s*(\d+)\s+(.+?)\s+(-?\d+)\s+(-?\d+|NA)\s+(-?\d+|NA)\s+(-?\d+|NA)(?:\s+(-?\d+|NA))?\s*$", line)
        if not m:
            continue
        def n(x):
            return None if x in (None, "NA") else float(x)
        out.append({"slot": m.group(1), "sensor": m.group(2).strip(), "temp": float(m.group(3)),
                    "lower": n(m.group(4)), "warn": n(m.group(5)), "alarm": n(m.group(6))})
    return out


def parse_fans(txt):
    """display fan → [{fan, state}]。支援「Fan 1: / State : Normal」與「Fan-tray 1 ... State: Normal」兩種排版。"""
    out, cur = [], None
    for line in txt.splitlines():
        m = re.match(r"^\s*Fan(?:[- ]?tray| Frame)?\s*(\d+)\s*:?\s*(?:State\s*:\s*(\w+))?", line, re.I)
        if m:
            cur = m.group(1)
            if m.group(2):
                out.append({"fan": cur, "state": m.group(2)})
                cur = None
            continue
        m = re.match(r"^\s*State\s*:\s*(\w+)", line, re.I)
        if m and cur is not None:
            out.append({"fan": cur, "state": m.group(1)})
            cur = None
    return out


def parse_power(txt):
    """display power → [{psu, state}]（表格：PowerID State Mode ...）。"""
    out = []
    for line in txt.splitlines():
        m = re.match(r"^\s*(\d+)\s+(Normal|Absent|Fault|Abnormal|Failed|NotSupply|Not-supply)\b", line, re.I)
        if m:
            out.append({"psu": m.group(1), "state": m.group(2)})
    return out


_DIAG_KEYS = ("temp", "volt", "bias", "rx", "tx")


def parse_transceiver_diag(txt):
    """display transceiver diagnosis interface → {short_port: {cur:{temp,volt,bias,rx,tx}, alarm:{hi,lo}, warn:{hi,lo}} | {nodiag: True}}。
    SFF-8472 DOM；不支援（多半是副廠電口模組）→ nodiag。console 雜訊多，只抓數字列。"""
    out = {}
    blocks = re.split(r"(?m)^\s*(?=(?:[A-Za-z-]+GigE|GigabitEthernet|Ten-GigabitEthernet|HundredGigE)\S*\s+transceiver)", txt)
    for b in blocks:
        # 埠名必須是介面名（實機：console 回顯的「display transceiver ...」指令行曾被當成埠「display」）
        m = re.match(r"\s*([A-Za-z-]+(?:GigE|Ethernet)\d+/\d+/\d+)\s+transceiver", b)
        if not m:
            continue
        port = short_port(m.group(1))
        if re.search(r"(?i)\babsent\b|not present|no transceiver", b):
            out[port] = {"absent": True}        # 空籠（不是「不回報溫度」）
            continue
        if re.search(r"(?i)does not support|not support", b):
            # 交換機明講不支援 → 模組沒有 DOM：它回報的溫度 / 光功率 / 偏壓 / 電壓告警旗標不可信（見 module_items）
            out[port] = {"nodiag": True, "nodom": True}
            continue
        if re.search(r"(?i)fail", b):
            out[port] = {"nodiag": True}        # 讀取失敗 ≠ 沒有 DOM → 不當成「告警不可信」
            continue
        sec, d = None, {"cur": {}, "alarm": {"hi": {}, "lo": {}}, "warn": {"hi": {}, "lo": {}}}
        for line in b.splitlines():
            low = line.lower()
            if "current diagnostic" in low:
                sec = "cur"
                continue
            if "alarm threshold" in low:
                sec = "alarm"
                continue
            if "warning threshold" in low or "warn threshold" in low:
                sec = "warn"
                continue
            nums = re.findall(r"-?\d+(?:\.\d+)?", line)
            if sec == "cur" and len(nums) >= 5 and not re.search(r"(?i)param", line):
                d["cur"] = dict(zip(_DIAG_KEYS, map(float, nums[-5:])))
            elif sec in ("alarm", "warn") and len(nums) >= 5:
                key = "hi" if re.search(r"(?i)\bhigh\b", line) else "lo" if re.search(r"(?i)\blow\b", line) else None
                if key:
                    d[sec][key] = dict(zip(_DIAG_KEYS, map(float, nums[-5:])))
        out[port] = d if d["cur"] else {"nodiag": True}
    return out


def _dom_level(d):
    """光模組：超過模組自帶 alarm → bad、warning → warn（SFF-8472）。"""
    names = {"temp": "溫度", "volt": "電壓", "bias": "偏壓電流", "rx": "收光功率", "tx": "發光功率"}
    worst_lv, whys = "ok", []
    for k, v in d["cur"].items():
        for sec, lv in (("alarm", "bad"), ("warn", "warn")):
            hi, lo = d[sec]["hi"].get(k), d[sec]["lo"].get(k)
            if (hi is not None and v > hi) or (lo is not None and v < lo):
                if RANK[lv] > RANK[worst_lv]:
                    worst_lv = lv
                whys.append(f"{names[k]} {v:g} 超出{'告警' if lv == 'bad' else '注意'}範圍"
                            f"（{lo if lo is not None else '-'}～{hi if hi is not None else '-'}）")
                break
    return worst_lv, "；".join(whys)


# ── 光電轉換模組：在位 / 讀得到 / 交換機告警 / OPTMOD 紀錄（2026-12-08）──────────────────────────
# 12-07 36 埠副廠模組燒毀前，交換機報了 UNKNOWN_SFP_PLUS（模組讀不到）+ CFG_ERR（型號與埠設定不符）；
# 11-04 55 埠：「No connector」= 空籠、「UNKNOWN_SFP_PLUS」= 有插但讀不到 —— display interface brief 兩者都只是 DOWN。
_PORT_LINE = re.compile(r"^([A-Za-z-]+(?:GigE|Ethernet)\d+/\d+/\d+)\b")


def parse_port_hwtype(txt):
    """display interface | include GigE[0-9]|hardware type → {short_port: 'port hardware type' 值}。
    每埠兩行：埠名一行，接著「Media type is ..., port hardware type is UNKNOWN_SFP_PLUS」。"""
    out, cur = {}, None
    for line in txt.splitlines():
        s = line.strip()
        m = _PORT_LINE.match(s)
        if m and "hardware type" not in s.lower():
            cur = short_port(m.group(1))
            continue
        m = re.search(r"(?i)port hardware type is\s+(.+?)\.?\s*$", s)
        if m and cur:
            out[cur] = m.group(1).strip()
            cur = None
    return out


def module_state(hw):
    """'empty'（空籠）/ 'unreadable'（有插但讀不到）/ 'ok'（認得型號）/ None（沒資料）。"""
    if not hw:
        return None
    h = hw.lower()
    if "no connector" in h or "absent" in h or "not present" in h:
        return "empty"
    if "unknown" in h or "fail" in h or "unreadable" in h:
        return "unreadable"
    if not re.search(r"sfp|qsfp|xfp|cfp", h):
        return None         # 固定電口（管理口 M-GE、GE1/0/57-58 的 1000_BASE_T）不是模組籠，不算
    return "ok"


def parse_transceiver_alarm(txt):
    """display transceiver alarm interface → {short_port: [告警文字]}（空籠 / 無告警的埠不列）。"""
    out = {}
    blocks = re.split(r"(?m)^\s*(?=[A-Za-z-]+(?:GigE|Ethernet)\d+/\d+/\d+\s+transceiver)", txt)
    for b in blocks:
        m = re.match(r"\s*([A-Za-z-]+(?:GigE|Ethernet)\d+/\d+/\d+)\s+transceiver", b)
        if not m:
            continue
        alarms = []
        for line in b.splitlines()[1:]:
            s = line.strip().strip(".")
            if not s or re.search(r"(?i)^(none|no alarm|no current alarm)|absent|not present|does not support|^error:?$|^<|^\[", s):
                continue
            alarms.append(re.sub(r"^\s*(?:Error:\s*)?", "", s))
        if alarms:
            out[short_port(m.group(1))] = alarms
    return out


_ALM_BAD = re.compile(r"(?i)tx fault|module fault|\bfault\b|mismatch|not supported|unsupported|checksum|i2c|eeprom|"
                      r"temp(?:erature)?\s*(?:is\s*)?high|over-?heat|vcc\s*high|bias\s*high|tx power high")
_ALM_LINKISH = re.compile(r"(?i)rx loss|loss of signal|signal loss|\blos\b|rx power low|link down|no signal")
# DOM 門檻類告警（SFF-8472 flag）。實機 CFAOI-SW1 文字：「RX power high alarm」「TX bias high warning」「Temp high warning」「Voltage low warning」
_ALM_DOM = re.compile(r"(?i)^\s*(?:rx power|tx power|(?:tx )?bias|temp(?:erature)?|volt(?:age)?|vcc)\s+(?:high|low)\s+(?:alarm|warning)\s*$")

_MONTHS = {m: i for i, m in enumerate(("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"), 1)}


def _log_ts(s):
    """Comware log 時間「%Dec  7 16:40:12:345 2026」→ epoch（交換機本地時間，只拿來算相對時差）。"""
    m = re.search(r"([A-Z][a-z]{2})\s+(\d{1,2})\s+(\d{1,2}):(\d{2}):(\d{2})(?::\d+)?\s+(\d{4})", s)
    if not m or m.group(1) not in _MONTHS:
        return None
    import calendar
    return calendar.timegm((int(m.group(6)), _MONTHS[m.group(1)], int(m.group(2)),
                            int(m.group(3)), int(m.group(4)), int(m.group(5)), 0, 0, 0))


def parse_switch_clock(txt):
    """display clock →（交換機本地時間）epoch。Comware 7：「08:52:10.316 UTC Tue 12/08/2026」。"""
    m = re.search(r"(\d{1,2}):(\d{2}):(\d{2})\S*\s+\S+\s+[A-Z][a-z]{2}\s+(\d{1,2})/(\d{1,2})/(\d{4})", txt)
    if not m:
        return None
    import calendar
    return calendar.timegm((int(m.group(6)), int(m.group(4)), int(m.group(5)),
                            int(m.group(1)), int(m.group(2)), int(m.group(3)), 0, 0, 0))


def parse_optmod_log(txt):
    """display logbuffer reverse | include OPTMOD → [{ts, sev, code, port, msg}]（新到舊）。
    例：%Dec  7 16:40:12:345 2026 CFAOI-SW1 OPTMOD/3/CFG_ERR: Twenty-FiveGigE1/0/36: Transceiver type and port configuration mismatched."""
    out = []
    for line in txt.splitlines():
        m = re.search(r"OPTMOD/(\d)/([A-Z0-9_]+):\s*(?:([A-Za-z-]+(?:GigE|Ethernet)\d+/\d+/\d+):?\s*)?(.*)$", line)
        if m:
            out.append({"ts": _log_ts(line), "sev": int(m.group(1)), "code": m.group(2),
                        "port": short_port(m.group(3)) if m.group(3) else "", "msg": m.group(4).strip()})
    return out


_LOG_INFO_CODES = ("PHONY_MODULE", "MODULE_IN", "MODULE_OUT", "MOD_ALM_OFF")


def module_items(sw_data, st, now, expected, uplinks):
    """模組在位 / 讀得到 / 告警 / 近 24 小時 OPTMOD 錯誤紀錄 → items。expected：應該要有模組的埠。"""
    items = []
    ports = sw_data.get("ports") or {}
    hw = parse_port_hwtype(sw_data.get("hwtype", ""))
    if hw:
        present, unreadable = [], []
        for p, h in sorted(hw.items()):
            s = module_state(h)
            if s in ("ok", "unreadable"):
                present.append(p)
                st.mod_seen.add(p)
                st.mod_gone.pop(p, None)
            if s == "unreadable":
                unreadable.append(p)
                items.append(item(f"sw_mod:{p}", "交換機", f"模組 {p}", h, "", "bad",
                                  "有插模組但交換機讀不到（故障 / 不相容）。12-07 36 埠燒毀前就是這個狀態 → 拔下檢查外觀、換一顆"))
            elif s == "empty":
                exp = p in expected or p in uplinks or (ports.get(p, {}).get("desc") or "").strip()
                if p in st.mod_seen and p not in st.mod_gone:
                    st.mod_gone[p] = now
                gone_at = st.mod_gone.get(p)
                if exp:
                    items.append(item(f"sw_mod:{p}", "交換機", f"模組 {p}", "沒插", "",
                                      "bad" if p in uplinks else "warn",
                                      "這個埠應該要有模組（上行 / 有描述 / 列在 SWITCH_MODULE_PORTS）但現在是空的"))
                elif gone_at is not None and now - gone_at < 3600:
                    items.append(item(f"sw_mod:{p}", "交換機", f"模組 {p}", "被拔出", "", "warn",
                                      "原本有模組、現在空了（人員拔除 / 脫落？）；1 小時後不再列"))
        items.append(item("sw_mods", "交換機", "光電轉換模組在位", f"{len(present)} 顆", "",
                          "ok" if not unreadable else "bad",
                          "" if not unreadable else f"{len(unreadable)} 顆讀不到：{', '.join(unreadable)}"))
    else:
        items.append(item("sw_mods", "交換機", "光電轉換模組在位", None, "", "na", "display interface（hardware type）沒讀到"))

    alarms = parse_transceiver_alarm(sw_data.get("alarm", ""))
    # 2026-12-16：新一批副廠 SFP-GE-T（WGE1/0/1–7、49–56）不支援 DOM，卻每顆都回報同一組 7 個告警
    # （RX power high alarm + RX signal loss、Temp high warning…，沒接線也一樣、互相矛盾）= 模組旗標亂寫。
    # → 交換機明講「不支援 diagnosis」的模組，DOM 門檻類與 RX signal loss 不採信；checksum / fault / mismatch 等照常判。
    #   diagnosis 沒讀到或讀取失敗時不過濾（寧可誤紅，不漏掉真的告警）。
    #   9600 鮑率 console 偶爾把某埠的 diagnosis 讀壞（12-16 實機：56 埠這輪沒解析到 → 假告警又亮紅）
    #   → 記住確認過沒有 DOM 的模組；拔掉（空籠）、讀到 DOM 數值、或 log 有比當時更新的插拔紀錄才忘掉。
    diag = parse_transceiver_diag(sw_data.get("diag", ""))
    optlog = parse_optmod_log(sw_data.get("log", ""))
    mem = st.__dict__.setdefault("nodom", {})

    def _last_move(port):
        return max((e["ts"] for e in optlog if e["port"] == port and e["ts"] is not None
                    and e["code"] in ("MODULE_IN", "MODULE_OUT")), default=None)

    now_nodom = {p for p, d in diag.items() if d.get("nodom")}
    for p in now_nodom:
        mem[p] = _last_move(p)
    for p, d in diag.items():
        if p not in now_nodom and (d.get("cur") or d.get("absent")):
            mem.pop(p, None)
    for p, h in hw.items():
        if module_state(h) == "empty":
            mem.pop(p, None)
    for p in list(mem):
        lm = _last_move(p)
        if p not in now_nodom and lm is not None and (mem[p] is None or lm > mem[p]):
            mem.pop(p)          # 確認之後這埠插拔過 → 可能換了模組，等下一輪重新確認
    nodom = now_nodom | set(mem)
    ignored = []
    for p, al in sorted(alarms.items()):
        if p in nodom:
            fake = [a for a in al if _ALM_DOM.search(a) or _ALM_LINKISH.search(a)]
            if fake:
                ignored.append(p)
                al = [a for a in al if a not in fake]
            if not al:
                continue
        bad = [a for a in al if _ALM_BAD.search(a)]
        linkish = [a for a in al if _ALM_LINKISH.search(a) and a not in bad]
        other = [a for a in al if a not in bad and a not in linkish]
        exp = p in expected or p in uplinks or "sw:" + p in st.seen_up or (ports.get(p, {}).get("desc") or "").strip()
        if bad:
            lv, show = "bad", bad
        elif other or (linkish and exp):
            lv, show = "warn", other + (linkish if exp else [])
        else:
            continue        # 只有「沒收到光 / 沒線」且這埠本來就沒接 → 正常，不列
        items.append(item(f"sw_alm:{p}", "交換機", f"模組告警 {p}", "；".join(show)[:80], "", lv,
                          "交換機回報的模組告警（display transceiver alarm）"))
    if ignored:
        items.append(item("sw_alm_nodom", "交換機", f"不採信的模組告警（{len(ignored)} 顆）", f"{len(ignored)} 顆", "", "na",
                          "這些模組不支援 DOM，回報的溫度 / 光功率 / 偏壓 / 電壓告警與 RX signal loss 是模組資料亂寫、不採信"
                          "（checksum、fault 等其他告警照常判）；溫度看不到 → 需人工巡檢：" + ", ".join(ignored)))

    log = parse_optmod_log(sw_data.get("log", ""))
    if log:
        sw_now = parse_switch_clock(sw_data.get("clock", "")) or max((e["ts"] for e in log if e["ts"]), default=None)
        recent = [e for e in log if e["ts"] is not None and sw_now is not None and sw_now - e["ts"] <= 86400]
        errs = [e for e in recent if e["code"] not in _LOG_INFO_CODES and e["sev"] <= 4]
        phony = len({e["port"] for e in log if e["code"] == "PHONY_MODULE"})
        moves = [e for e in recent if e["code"] in ("MODULE_IN", "MODULE_OUT")]
        if errs:
            # 錯誤之後這埠沒再插拔過、模組還在 → 同一顆有問題的模組還插著 → 紅（36 埠 CFG_ERR 就是這樣）
            present_now = {p for p, h in hw.items() if module_state(h) in ("ok", "unreadable")}
            still = []
            for i, e in enumerate(log):
                if e not in errs or not e["port"] or e["port"] not in present_now:
                    continue
                newer = log[:i]
                if not any(x["port"] == e["port"] and x["code"] in ("MODULE_IN", "MODULE_OUT") for x in newer):
                    still.append(e["port"])
            seen, txt = set(), []
            for e in errs:
                k = (e["port"], e["code"])
                if k not in seen:
                    seen.add(k)
                    txt.append(f"{e['port'] or '?'} {e['code']}")
            lv = "bad" if still else "warn"
            why = ("交換機 log 記錄到模組錯誤（" + errs[0]["msg"][:60] + "）；"
                   + (f"出錯的模組還插著（{', '.join(sorted(set(still)))}）→ 拔下檢查、換原廠或相容模組"
                      if still else "模組已換過 / 拔除，24 小時後自動消"))
            items.append(item("sw_optlog", "交換機", "模組錯誤紀錄（24 小時）", "、".join(txt)[:80], "", lv, why))
        info = []
        if moves:
            info.append(f"24 小時內插拔 {len(moves)} 次")
        if phony:
            info.append(f"非原廠模組 {phony} 顆（交換機提醒，不影響運作）")
        if info:
            items.append(item("sw_optinfo", "交換機", "模組紀錄", "；".join(info), "", "na", "只提醒，不影響燈號"))
    return items


def switch_items(sw_data, th, st, now, uplinks=("HGE1/0/25", "HGE1/0/27"), expected=()):
    """sw_data：{'environment': txt, 'fan': txt, 'power': txt, 'ports': {port:{link,...,desc}},
    'diag': txt, 'crc': {port: crc}, 'hwtype': txt, 'alarm': txt, 'log': txt, 'clock': txt}。"""
    items = module_items(sw_data, st, now, set(expected), set(uplinks))
    env = parse_environment(sw_data.get("environment", ""))
    if env:
        hot = max(env, key=lambda e: e["temp"])
        lv, why = "ok", ""
        for e in env:
            if e["alarm"] is not None and e["temp"] >= e["alarm"]:
                lv, why = "bad", f"{e['sensor']} {e['temp']:g}°C ≥ 告警 {e['alarm']:g}°C"
                break
            if e["warn"] is not None and e["temp"] >= e["warn"] and lv == "ok":
                lv, why = "warn", f"{e['sensor']} {e['temp']:g}°C ≥ 注意 {e['warn']:g}°C"
        items.append(item("sw_temp", "交換機", f"機內溫度（{len(env)} 點，最高 {hot['sensor']}）", hot["temp"], "°C",
                          lv, why, hot["warn"], hot["alarm"]))
    else:
        items.append(item("sw_temp", "交換機", "機內溫度", None, "°C", "na", "display environment 沒讀到"))
    for key, label, rows, idk in (("fan", "風扇", parse_fans(sw_data.get("fan", "")), "fan"),
                                  ("psu", "電源", parse_power(sw_data.get("power", "")), "psu")):
        if not rows:
            items.append(item(f"sw_{key}", "交換機", label, None, "", "na", f"display {key if key == 'fan' else 'power'} 沒讀到"))
            continue
        present = [r for r in rows if r["state"].lower() != "absent"]
        bad = [r for r in present if r["state"].lower() != "normal"]
        if present and len(bad) == len(present):
            lv, why = "bad", f"{label}全部異常"
        elif bad:
            lv, why = "warn", "、".join(f"{label} {r[idk]} {r['state']}" for r in bad) + "（備援還在，要換）"
        else:
            lv, why = "ok", ""
        items.append(item(f"sw_{key}", "交換機", f"{label}（{len(present)} 顆）",
                          f"{len(present) - len(bad)}/{len(present)} Normal", "", lv, why))
    ports = sw_data.get("ports") or {}
    for p, info in sorted(ports.items()):
        up = info.get("link") == "UP"
        if up:
            st.seen_up.add("sw:" + p)
        is_uplink = p in uplinks
        if not up and (is_uplink or "sw:" + p in st.seen_up or (info.get("desc") or "").strip()):
            items.append(item(f"sw_port:{p}", "交換機", f"埠 {p}{' ' + info['desc'] if info.get('desc') else ''}",
                              info.get("link"), "", "bad" if is_uplink else "warn",
                              "上行 100G 斷線 → 這排無法取像" if is_uplink else "原本有接的埠斷線（相機 / 線材 / 模組？）"))
    if ports:
        n_up = sum(1 for i in ports.values() if i.get("link") == "UP")
        items.append(item("sw_ports", "交換機", "埠連線", f"{n_up} 個 UP", "", "ok", ""))
    for p, crc in sorted((sw_data.get("crc") or {}).items()):
        rate = st.rate_per_min(f"sw_crc:{p}", crc, now)
        if rate is None:
            continue
        if rate >= th["switch_crc_crit"]:
            items.append(item(f"sw_crc:{p}", "交換機", f"埠 {p} 輸入錯誤", round(rate, 1), "/分", "bad",
                              "輸入錯誤（含 CRC）大量增加"))
        elif rate >= th["switch_crc_warn"]:
            items.append(item(f"sw_crc:{p}", "交換機", f"埠 {p} 輸入錯誤", round(rate, 1), "/分", "warn",
                              "輸入錯誤（含 CRC）增加（線材 / 模組 / 接頭）"))
    diag = parse_transceiver_diag(sw_data.get("diag", ""))
    unreadable = {p for p, h in parse_port_hwtype(sw_data.get("hwtype", "")).items() if module_state(h) == "unreadable"}
    nodiag = sorted(p for p, d in diag.items() if d.get("nodiag") and p not in unreadable)
    for p, d in sorted(diag.items()):
        if d.get("nodiag") or d.get("absent"):
            continue
        lv, why = _dom_level(d)
        items.append(item(f"sw_dom:{p}", "交換機", f"光模組 {p}", d["cur"].get("temp"), "°C", lv, why))
    if nodiag:
        items.append(item("sw_dom_nodiag", "交換機", f"不回報溫度的模組（{len(nodiag)} 顆）", ", ".join(nodiag), "",
                          "na", "這些模組不回報 DOM（溫度 / 光功率）：交換機看不到它們多熱、過熱也不會告警 → 需人工巡檢（摸、看、聞）"))
    items.sort(key=lambda x: (-RANK.get(x["level"], 0), x["label"]))
    return items


def parse_inbound_errors(txt):
    """display counters inbound interface → {short_port: 輸入錯誤封包累計}。
    表格：Interface  Total(pkts)  Broadcast(pkts)  Multicast(pkts)  Err(pkts)，最後一欄是錯誤（含 CRC）。
    一張表一次讀完全部埠（逐埠 display interface 在 9600 鮑率要幾十秒）。"""
    out = {}
    for line in txt.splitlines():
        m = re.match(r"^\s*((?:WGE|HGE|GE|XGE|FGE)\d+/\d+/\d+)\s+((?:\d+\s+){3}\d+)\s*$", line)
        if m:
            out[m.group(1)] = int(m.group(2).split()[-1])
    return out


def read_switch(sw):
    """用 switch_console.Switch（已開好、已拿到 console 鎖）讀一輪唯讀資料（9600 鮑率約 20–30 秒）。"""
    return {"environment": sw.cmd("display environment", 4),
            "fan": sw.cmd("display fan", 3),
            "power": sw.cmd("display power", 3),
            "ports": sw.ports(),
            "crc": parse_inbound_errors(sw.cmd("display counters inbound interface", 6)),
            # 模組在位 / 讀得到（只傳埠名與 hardware type 兩種行，交換機端過濾，console 流量小）
            "hwtype": sw.cmd("display interface | include GigE[0-9]|Ethernet[0-9]|hardware type", 8),
            "alarm": sw.cmd("display transceiver alarm interface", 8),
            "clock": sw.cmd("display clock", 2),
            "log": sw.cmd("display logbuffer reverse | include OPTMOD", 6),
            "diag": sw.cmd("display transceiver diagnosis interface", 15)}
