"""CCD IP 設定紀錄：相機名稱 / 型號 / 序號 / MAC / IP / 永久 IP 狀態，以及所接的主機網口（IP、MTU、收包環）。

只用 GigE 列舉讀資料，不必開啟相機（程式取像中也能讀）。寫成 CSV（UTF-8 BOM，Excel 直接開）：
    CCD_IP設定紀錄/CCD_IP紀錄_最新.csv            每次開程式更新
    CCD_IP設定紀錄/CCD_IP紀錄_<日期時間>.csv       有變動（或手動按「輸出 IP 紀錄」）時另存一份
    CCD_IP設定紀錄/主機網口設定.csv                 主機網路設定.sh 用來在新電腦設定網口
"""
import csv
import datetime
import ipaddress
import os
import subprocess

import app_paths

CAM_COLS = ["相機名稱", "模組", "型號", "序號", "MAC", "相機 IP", "子網路遮罩", "IP 設定",
            "主機網口", "主機網口 IP", "網口 MTU", "網口收包環(RX)"]
HOST_COLS = ["網口", "IP/前綴", "MTU", "RX 收包環", "接的相機"]


def _cfg_text(v):
    try:
        v = int(v)
    except (TypeError, ValueError):
        return ""
    out = [t for bit, t in ((1, "永久 IP"), (2, "DHCP"), (4, "自動 LLA")) if v & bit]
    return "＋".join(out)


def _read(path):
    try:
        with open(path) as f:
            return f.read().strip()
    except OSError:
        return ""


def _ring_rx(ifn):
    try:
        out = subprocess.run(["ethtool", "-g", ifn], capture_output=True, text=True, timeout=3).stdout
    except (OSError, subprocess.SubprocessError):
        return ""
    cur = out.split("Current hardware settings:")[-1] if "Current" in out else ""
    for line in cur.splitlines():
        if line.strip().startswith("RX:"):
            return line.split(":", 1)[1].strip()
    return ""


def collect():
    """回傳 (相機列, 主機網口列)。"""
    from pypylon import pylon
    import modules
    from cam_setup import host_ipv4
    hosts = host_ipv4()                      # [(網口, IPv4Interface)]
    by_ip = {str(a.ip): (n, a) for n, a in hosts}
    tl = pylon.TlFactory.GetInstance()
    cams = []
    for d in tl.EnumerateDevices():
        if d.GetDeviceClass() != "BaslerGigE":
            continue
        iface_ip = d.GetInterface() if hasattr(d, "GetInterface") else ""
        ifn, a = by_ip.get(iface_ip, ("", None))
        try:
            cfg = d.GetIpConfigCurrent()
        except Exception:  # noqa: BLE001
            cfg = ""
        name = d.GetUserDefinedName() or ""
        mac = d.GetMacAddress()
        mac = ":".join(mac[i:i + 2] for i in range(0, len(mac), 2)).lower() if len(mac) == 12 else mac
        cams.append({
            "相機名稱": name, "模組": modules.module_of(name) if name else "",
            "型號": d.GetModelName(), "序號": d.GetSerialNumber(), "MAC": mac,
            "相機 IP": d.GetIpAddress(), "子網路遮罩": d.GetSubnetMask(), "IP 設定": _cfg_text(cfg),
            "主機網口": ifn, "主機網口 IP": str(a) if a else iface_ip,
            "網口 MTU": _read(f"/sys/class/net/{ifn}/mtu") if ifn else "",
            "網口收包環(RX)": _ring_rx(ifn) if ifn else "",
        })
    order = {n: i for i, n in enumerate(modules.auto_order([c["相機名稱"] for c in cams]))}
    cams.sort(key=lambda c: order.get(c["相機名稱"], 999))
    used = {}
    for c in cams:
        if c["主機網口"]:
            used.setdefault(c["主機網口"], []).append(c["相機名稱"])
    host_rows = []
    for n, a in hosts:
        if n not in used:
            continue
        host_rows.append({"網口": n, "IP/前綴": str(a), "MTU": _read(f"/sys/class/net/{n}/mtu"),
                          "RX 收包環": _ring_rx(n), "接的相機": "、".join(used[n])})
    return cams, host_rows


def _write(path, cols, rows):
    with open(path, "w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=cols)
        w.writeheader()
        w.writerows(rows)


def _key(rows):
    return sorted((r["相機名稱"], r["MAC"], r["相機 IP"], r["IP 設定"], r["主機網口"]) for r in rows)


def save(force=False):
    """更新「最新」紀錄；內容有變（或 force）時另存一份含日期時間的。回傳 (資料夾, 另存的檔名或 "", 相機數)。"""
    cams, hosts = collect()
    d = app_paths.records_dir()
    if not cams:                    # 沒接相機（例如在辦公室開程式）：不要把紀錄蓋成空的
        return d, "", 0
    latest = os.path.join(d, "CCD_IP紀錄_最新.csv")
    old = []
    if os.path.exists(latest):
        with open(latest, encoding="utf-8-sig") as f:
            old = list(csv.DictReader(f))
    changed = _key(old) != _key(cams) if all(k in (old[0] if old else {}) for k in ("相機名稱", "MAC")) else True
    _write(latest, CAM_COLS, cams)
    if hosts:
        _write(os.path.join(d, "主機網口設定.csv"), HOST_COLS, hosts)
    stamped = ""
    if cams and (changed or force):
        stamped = f"CCD_IP紀錄_{datetime.datetime.now():%Y%m%d_%H%M%S}.csv"
        _write(os.path.join(d, stamped), CAM_COLS, cams)
    return d, stamped, len(cams)


if __name__ == "__main__":
    print(save(force=True))
