#!/usr/bin/env python3
"""硬體裝置管理（HW Manager）— grab 主機的整機硬體總覽 + 網卡設定，瀏覽器介面。

只用 Python 標準庫；只綁 127.0.0.1。
  python3 hw_manager.py [--port 8766] [--no-browser]

網卡設定走 NetworkManager（nmcli，本機桌面使用者有 settings.modify.system 權限，不需 sudo）。
只寫自己的設定檔：同網卡上已有的 cfaoi-* 設定檔優先沿用，否則建立 hwm-<網卡名>。
"""
import argparse
import http.server
import ipaddress
import json
import os
import re
import secrets
import socket
import subprocess
import sys
import threading
import time
import webbrowser
from pathlib import Path

HERE = Path(__file__).resolve().parent
UI_DIR = HERE.parent.parent / "assets" / "ui"
UI_FILES = {
    "cfaoi-ui.css": "text/css; charset=utf-8",
    "cfaoi-ui.js": "text/javascript; charset=utf-8",
    "icons.svg": "image/svg+xml",
    "fonts/BarlowSemiCondensed-Medium.ttf": "font/ttf",
    "fonts/BarlowSemiCondensed-Bold.ttf": "font/ttf",
}
TOKEN = secrets.token_urlsafe(24)   # 每次啟動隨機；只嵌在本機頁面，其他網站讀不到
PORT = 8766
ENV = dict(os.environ, LC_ALL="C.UTF-8", LANG="C.UTF-8")
SERVICES = ["cfaoi-grab", "NetworkManager", "chrony", "ssh", "smbd"]


# ── 小工具 ──────────────────────────────────────────────────────────────────
def run(cmd, timeout=15):
    """執行外部指令（不經 shell）。回傳 (returncode, stdout, stderr)。"""
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, env=ENV)
        return p.returncode, p.stdout, p.stderr
    except FileNotFoundError:
        return 127, "", f"找不到指令：{cmd[0]}"
    except subprocess.TimeoutExpired:
        return 124, "", f"逾時：{' '.join(cmd[:3])}"


def read(path, default=""):
    try:
        return Path(path).read_text().strip()
    except OSError:
        return default


def split_nm(line):
    """nmcli -t 輸出以未跳脫的 ':' 分欄（值內的 ':' 被寫成 '\\:'）。"""
    out, cur, esc = [], "", False
    for ch in line:
        if esc:
            cur += ch
            esc = False
        elif ch == "\\":
            esc = True
        elif ch == ":":
            out.append(cur)
            cur = ""
        else:
            cur += ch
    out.append(cur)
    return out


# ── 總覽 ────────────────────────────────────────────────────────────────────
_cpu_prev = {"t": None}


def cpu_percent():
    f = read("/proc/stat").splitlines()[0].split()[1:]
    vals = list(map(int, f))
    idle = vals[3] + vals[4]
    total = sum(vals)
    prev = _cpu_prev["t"]
    _cpu_prev["t"] = (idle, total)
    if not prev or total == prev[1]:
        return None
    return round(100 * (1 - (idle - prev[0]) / (total - prev[1])), 1)


def meminfo():
    m = {}
    for line in read("/proc/meminfo").splitlines():
        k, v = line.split(":", 1)
        m[k] = int(v.split()[0]) * 1024
    total, avail = m.get("MemTotal", 0), m.get("MemAvailable", 0)
    return {"total": total, "used": total - avail,
            "swap_total": m.get("SwapTotal", 0), "swap_used": m.get("SwapTotal", 0) - m.get("SwapFree", 0)}


def temperatures():
    out = []
    for hw in sorted(Path("/sys/class/hwmon").glob("hwmon*")):
        name = read(hw / "name", hw.name)
        for t in sorted(hw.glob("temp*_input")):
            try:
                val = int(t.read_text()) / 1000
            except (OSError, ValueError):
                continue
            label = read(str(t).replace("_input", "_label"), t.name.replace("_input", ""))
            out.append({"chip": name, "label": label, "c": round(val, 1)})
    return out


def cpu_model():
    for line in read("/proc/cpuinfo").splitlines():
        if line.startswith("model name"):
            return line.split(":", 1)[1].strip()
    return ""


def disks():
    rc, out, _ = run(["lsblk", "-J", "-b", "-e", "7", "-o", "NAME,SIZE,TYPE,MODEL,FSTYPE,MOUNTPOINT,FSUSED,FSSIZE"])
    if rc != 0:
        return []
    try:
        return json.loads(out).get("blockdevices", [])
    except ValueError:
        return []


def usb_devices():
    rc, out, _ = run(["lsusb"])
    res = []
    for line in out.splitlines():
        m = re.match(r"Bus (\d+) Device (\d+): ID ([0-9a-f]{4}:[0-9a-f]{4}) ?(.*)", line)
        if m:
            res.append({"bus": m[1], "dev": m[2], "id": m[3], "name": m[4] or "(未知)"})
    return res


def pci_devices():
    rc, out, _ = run(["lspci", "-mm"])
    res = []
    for line in out.splitlines():
        parts = re.findall(r'"([^"]*)"|(\S+)', line)
        parts = [a or b for a, b in parts]
        if len(parts) >= 4:
            res.append({"slot": parts[0], "cls": parts[1], "vendor": parts[2], "device": parts[3]})
    return res


def services():
    res = []
    for s in SERVICES:
        rc, out, _ = run(["systemctl", "is-active", s], timeout=5)
        rc2, en, _ = run(["systemctl", "is-enabled", s], timeout=5)
        res.append({"name": s, "active": out.strip() or "unknown", "enabled": en.strip() or "n/a"})
    return res


def overview():
    os_name = ""
    for line in read("/etc/os-release").splitlines():
        if line.startswith("PRETTY_NAME="):
            os_name = line.split("=", 1)[1].strip('"')
    vendor = read("/sys/class/dmi/id/sys_vendor")
    board = read("/sys/class/dmi/id/board_name") or read("/sys/class/dmi/id/product_name")
    return {
        "hostname": socket.gethostname(),
        "os": os_name,
        "kernel": os.uname().release,
        "machine": " ".join(x for x in (vendor, board) if x),
        "cpu": cpu_model(),
        "cpu_cores": os.cpu_count(),
        "cpu_percent": cpu_percent(),
        "load": os.getloadavg(),
        "mem": meminfo(),
        "uptime": float(read("/proc/uptime", "0 0").split()[0]),
        "temps": temperatures(),
        "disks": disks(),
        "usb": usb_devices(),
        "pci": pci_devices(),
        "services": services(),
        "time": time.time(),
    }


# ── 網卡 ────────────────────────────────────────────────────────────────────
def default_route_ifaces():
    rc, out, _ = run(["ip", "-j", "route", "show", "default"])
    try:
        return {r.get("dev") for r in json.loads(out)}
    except ValueError:
        return set()


def rdma_map():
    m = {}
    for ib in Path("/sys/class/infiniband").glob("*"):
        for n in (ib / "device" / "net").glob("*"):
            m[n.name] = {"dev": ib.name, "state": read(ib / "ports" / "1" / "state")}
    return m


def nm_active():
    """{介面: {name, uuid, method}}"""
    res = {}
    rc, out, _ = run(["nmcli", "-t", "-f", "DEVICE,NAME,UUID", "con", "show", "--active"])
    for line in out.splitlines():
        dev, name, uuid = (split_nm(line) + ["", "", ""])[:3]
        if dev and dev != "lo":
            rc2, m, _ = run(["nmcli", "-g", "ipv4.method", "con", "show", "uuid", uuid])
            res[dev] = {"name": name, "uuid": uuid, "method": m.strip()}
    return res


def nics():
    rc, out, _ = run(["ip", "-j", "addr", "show"])
    try:
        addrs = {a["ifname"]: a for a in json.loads(out)}
    except ValueError:
        addrs = {}
    defaults = default_route_ifaces()
    rdma = rdma_map()
    active = nm_active()
    res = []
    for p in sorted(Path("/sys/class/net").iterdir()):
        n = p.name
        if n == "lo":
            continue
        dev = p / "device"
        if p.joinpath("wireless").exists():
            kind = "wifi"
        elif dev.exists():
            kind = "ethernet"
        else:
            kind = "virtual"
        drv = os.path.basename(os.readlink(dev / "driver")) if (dev / "driver").exists() else ""
        a = addrs.get(n, {})
        spd = read(p / "speed", "-1")
        res.append({
            "name": n, "kind": kind, "driver": drv,
            "pci": os.path.basename(os.readlink(dev)) if dev.exists() else "",
            "mac": read(p / "address"),
            "state": read(p / "operstate"),
            "carrier": read(p / "carrier") == "1",
            "speed": int(spd) if spd.lstrip("-").isdigit() and int(spd) > 0 else None,
            "mtu": int(read(p / "mtu", "0") or 0),
            "addrs": [f'{x["local"]}/{x["prefixlen"]}' for x in a.get("addr_info", []) if x.get("family") == "inet"],
            "addrs6": [f'{x["local"]}/{x["prefixlen"]}' for x in a.get("addr_info", [])
                       if x.get("family") == "inet6" and not x["local"].startswith("fe80")],
            "default_route": n in defaults,
            "rdma": rdma.get(n),
            "profile": active.get(n),
            "configurable": kind == "ethernet",
        })
    return res


def find_profile(iface):
    """找該網卡的 NM 設定檔：interface-name 相符者優先（cfaoi-* 最優先）。"""
    rc, out, _ = run(["nmcli", "-t", "-f", "NAME,UUID,TYPE", "con", "show"])
    cands = []
    for line in out.splitlines():
        name, uuid, typ = (split_nm(line) + ["", "", ""])[:3]
        if typ != "802-3-ethernet":
            continue
        rc2, ifn, _ = run(["nmcli", "-g", "connection.interface-name", "con", "show", "uuid", uuid])
        if ifn.strip() == iface:
            cands.append((name, uuid))
    cands.sort(key=lambda c: (not c[0].startswith("cfaoi-"), not c[0].startswith("hwm-")))
    return cands


def apply_nic(req):
    """req: {iface, method:'manual'|'auto', addresses:'a/24,b/16', mtu, force, dry_run}"""
    iface = str(req.get("iface", ""))
    info = next((x for x in nics() if x["name"] == iface), None)
    if not info:
        return 404, {"error": f"找不到網卡 {iface}"}
    if not info["configurable"]:
        return 400, {"error": f"{iface} 不是有線乙太網卡，這裡不設定"}
    method = req.get("method")
    if method not in ("manual", "auto"):
        return 400, {"error": "方法必須是 manual 或 auto"}
    try:
        mtu = int(req.get("mtu") or 1500)
    except ValueError:
        return 400, {"error": "MTU 必須是整數"}
    if not 576 <= mtu <= 9216:
        return 400, {"error": "MTU 範圍 576–9216"}
    addrs = []
    if method == "manual":
        for raw in str(req.get("addresses", "")).replace("\n", ",").split(","):
            raw = raw.strip()
            if not raw:
                continue
            if "/" not in raw:
                return 400, {"error": f"要附遮罩長度：{raw}（例如 {raw}/24）"}
            try:
                ifc = ipaddress.ip_interface(raw)
            except ValueError:
                return 400, {"error": f"IP 格式錯誤：{raw}（要寫成 192.168.5.200/24）"}
            if ifc.version != 4:
                return 400, {"error": f"只支援 IPv4：{raw}"}
            addrs.append(str(ifc))
        if not addrs:
            return 400, {"error": "手動模式至少要一個 IP"}
    if info["default_route"] and not req.get("force"):
        return 409, {"error": f"{iface} 目前承載預設路由（上網 / 遠端連線），改動可能讓你斷線。確定要改請勾選「我知道」。",
                     "needs_force": True}

    cands = find_profile(iface)
    ipv4 = ["ipv4.method", method, "ipv4.addresses", ",".join(addrs),
            "802-3-ethernet.mtu", str(mtu), "connection.interface-name", iface,
            "connection.autoconnect", "yes"]
    if cands:
        name, uuid = cands[0]
        cmds = [["nmcli", "con", "mod", "uuid", uuid] + ipv4]
        target = name
        up = ["nmcli", "con", "up", "uuid", uuid]
    else:
        target = f"hwm-{iface}"
        cmds = [["nmcli", "con", "add", "type", "ethernet", "con-name", target, "ifname", iface,
                 "ipv6.method", "ignore"] + ipv4]
        up = ["nmcli", "con", "up", "id", target]
    # 同卡上其他自動連線的設定檔會搶 → 關 autoconnect（與 bootstrap.sh 同規則）
    for name2, uuid2 in cands[1:]:
        cmds.append(["nmcli", "con", "mod", "uuid", uuid2, "connection.autoconnect", "no"])
    cmds.append(up)

    if req.get("dry_run"):
        return 200, {"dry_run": True, "profile": target, "commands": [" ".join(c) for c in cmds]}
    log = []
    for c in cmds:
        rc, out, err = run(c, timeout=30)
        if c is up:
            log.append("已啟用" if rc == 0 else f"設定已存好，但尚未啟用（{(err or out).strip()}）— 通常是沒接線，接上後自動生效")
        elif rc != 0:
            return 500, {"error": f"指令失敗：{' '.join(c)}\n{(err or out).strip()}", "log": log}
        else:
            log.append(f"OK：{' '.join(c[:4])}…")
    return 200, {"ok": True, "profile": target, "log": log}


def set_link(req):
    iface = str(req.get("iface", ""))
    info = next((x for x in nics() if x["name"] == iface), None)
    if not info or not info["configurable"]:
        return 404, {"error": f"找不到可操作的網卡 {iface}"}
    if info["default_route"] and not req.get("force"):
        return 409, {"error": f"{iface} 承載預設路由，停用會斷線。", "needs_force": True}
    cmd = ["nmcli", "dev", "connect" if req.get("up") else "disconnect", iface]
    if req.get("dry_run"):
        return 200, {"dry_run": True, "commands": [" ".join(cmd)]}
    rc, out, err = run(cmd, timeout=30)
    if rc != 0:
        return 500, {"error": (err or out).strip()}
    return 200, {"ok": True, "log": [(out or "OK").strip()]}


# ── HTTP ────────────────────────────────────────────────────────────────────
class Handler(http.server.BaseHTTPRequestHandler):
    server_version = "HWManager/1.0"

    def log_message(self, *a):
        pass

    def _host_ok(self):
        host = (self.headers.get("Host") or "").rsplit(":", 1)[0]
        return host in ("127.0.0.1", "localhost")      # 擋 DNS rebinding

    def _send(self, code, body, ctype="application/json; charset=utf-8"):
        data = body if isinstance(body, bytes) else json.dumps(body, ensure_ascii=False).encode()
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Security-Policy", "default-src 'self' 'unsafe-inline'")
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        if not self._host_ok():
            return self._send(403, {"error": "bad host"})
        path = self.path.split("?")[0]
        try:
            if path == "/":
                html = (HERE / "index.html").read_text().replace("__TOKEN__", TOKEN)
                return self._send(200, html.encode(), "text/html; charset=utf-8")
            if path.startswith("/ui/") and path[4:] in UI_FILES:
                # 共用設計檔（repo 的 assets/ui；白名單）
                return self._send(200, (UI_DIR / path[4:]).read_bytes(), UI_FILES[path[4:]])
            if path == "/api/ping":
                return self._send(200, {"app": "hw_manager", "ok": True})
            if path == "/api/overview":
                return self._send(200, overview())
            if path == "/api/nics":
                return self._send(200, nics())
        except Exception as e:  # 回報給前端而不是讓連線斷掉
            return self._send(500, {"error": f"{type(e).__name__}: {e}"})
        self._send(404, {"error": "not found"})

    def do_POST(self):
        if not self._host_ok() or self.headers.get("X-HWM-Token") != TOKEN:
            return self._send(403, {"error": "forbidden"})
        try:
            n = int(self.headers.get("Content-Length") or 0)
            req = json.loads(self.rfile.read(min(n, 65536)) or b"{}")
            if self.path == "/api/nic/apply":
                code, body = apply_nic(req)
            elif self.path == "/api/nic/link":
                code, body = set_link(req)
            else:
                code, body = 404, {"error": "not found"}
            self._send(code, body)
        except ValueError:
            self._send(400, {"error": "bad json"})
        except Exception as e:
            self._send(500, {"error": f"{type(e).__name__}: {e}"})


class Server(http.server.ThreadingHTTPServer):
    allow_reuse_address = True
    daemon_threads = True


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=PORT)
    ap.add_argument("--no-browser", action="store_true")
    a = ap.parse_args()
    try:
        srv = Server(("127.0.0.1", a.port), Handler)
    except OSError as e:
        print(f"無法在 127.0.0.1:{a.port} 啟動：{e}", file=sys.stderr)
        return 1
    url = f"http://127.0.0.1:{a.port}/"
    print(f"HW Manager：{url}（Ctrl+C 結束）", flush=True)
    cpu_percent()
    if not a.no_browser:
        threading.Timer(0.5, lambda: webbrowser.open(url)).start()
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
