#!/usr/bin/env python3
"""CF-AOI 本機狀態畫面（Grab / IP 共用）。

Grab 與 IP 都是背景程式，機台前的人看不出「有沒有開、有沒有在動、出了什麼錯」。
這支程式在本機開一個網頁（預設 http://127.0.0.1:8310），每秒更新，只顯示、不操作。

資料來源（不碰 8100 / 8200 —— 那兩個埠一次只服務 Control 一條連線）：
  1. 狀態檔：cfaoi_grab / cfaoi_ip 每秒寫的 JSON（預設 /dev/shm/cfaoi/{grab,ip}_status.json）
  2. 行程是否存在（pgrep）、systemd 服務狀態
  3. 錯誤代碼表：shared/error_codes.json

用法：
  python3 tools/status_board/cfaoi_status.py                 # 自動判斷角色（看本機有哪個程式/狀態檔）
  python3 tools/status_board/cfaoi_status.py --role ip --port 8310
只用標準函式庫，x86 的 Grab 與 ARM 的 Spark 同一份。
"""
import argparse
import json
import os
import socket
import subprocess
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.abspath(os.path.join(HERE, "..", ".."))
STALE_S = 5.0          # 狀態檔超過這麼久沒更新 = 程式沒回應
BUSY_STUCK_MS = 15000  # 單一命令佔住狀態鎖超過這麼久 = 卡住

ROLES = {
    "grab": {"title": "Grab（取像）", "proc": "cfaoi_grab", "unit": "cfaoi-grab", "file": "grab_status.json",
             "not_running": "G001", "stale": "G002", "stuck": "G303", "no_control": "G310", "no_file": None},
    "ip": {"title": "IP（運算）", "proc": "cfaoi_ip", "unit": "cfaoi-ip", "file": "ip_status.json",
           "units": ["cfaoi-ip", "cfaoi-ip-production", "cfaoi-ip-manual"],
           "not_running": "I001", "stale": "I002", "stuck": None, "no_control": "I310", "no_file": "I003"},
}

STATE_TEXT = {
    # state: (顯示文字, 顏色)
    "IDLE": ("待命", "idle"),
    "ARMED": ("已預熱，等觸發", "ready"),
    "GRABBING": ("取像中", "run"),
    "DONE": ("本片收滿", "ready"),
    "LISTENING": ("待命，等 Grab 連入", "idle"),
    "RECEIVING": ("收圖運算中", "run"),
    "FAULT": ("故障", "error"),
    "STOPPED": ("已停止", "error"),
}

_cache = {}


def _cached(key, ttl, fn):
    now = time.time()
    hit = _cache.get(key)
    if hit and now - hit[0] < ttl:
        return hit[1]
    val = fn()
    _cache[key] = (now, val)
    return val


def _run(args):
    try:
        return subprocess.run(args, capture_output=True, text=True, timeout=3).stdout.strip()
    except Exception:
        return ""


def load_codes():
    def read():
        try:
            with open(os.path.join(ROOT, "shared", "error_codes.json"), encoding="utf-8") as f:
                return json.load(f).get("codes", {})
        except Exception:
            return {}
    return _cached("codes", 30, read)


def proc_pids(name):
    return _cached("pid:" + name, 1.0, lambda: [int(x) for x in _run(["pgrep", "-x", name]).split() if x.isdigit()])


def unit_state(unit):
    def q():
        active = _run(["systemctl", "is-active", unit]) or "unknown"
        enabled = _run(["systemctl", "is-enabled", unit]) or "unknown"
        if enabled == "not-found" or active in ("unknown", ""):   # spark-03 的服務是 systemd --user
            ua = _run(["systemctl", "--user", "is-active", unit]) or "unknown"
            ue = _run(["systemctl", "--user", "is-enabled", unit]) or "unknown"
            if ue != "not-found" and ua not in ("unknown", ""):
                return {"active": ua, "enabled": ue, "scope": "user"}
        return {"active": active, "enabled": enabled}
    return _cached("unit:" + unit, 3.0, q)


def pick_unit(cfg):
    """這台實際在用的服務名：依序找 cfg["units"]，第一個 active 的；都沒有就第一個存在的；再沒有就預設名。"""
    names = cfg.get("units") or [cfg["unit"]]
    states = [(n, unit_state(n)) for n in names]
    for n, st in states:
        if st["active"] == "active":
            return n, st
    for n, st in states:
        if st["enabled"] not in ("not-found", "unknown"):
            return n, st
    return states[0]


def git_version():
    return _cached("git", 60, lambda: _run(["git", "-C", ROOT, "log", "-1", "--format=%h %cd", "--date=format:%m-%d %H:%M"]))


def detect_roles(status_dir, want):
    if want in ROLES:
        return [want]
    found = [r for r, c in ROLES.items()
             if proc_pids(c["proc"]) or os.path.exists(os.path.join(status_dir, c["file"]))
             or any(unit_state(u)["enabled"] in ("enabled", "disabled", "static", "transient", "generated")
                    for u in (c.get("units") or [c["unit"]]))]
    return found or ["grab"]


def describe(code, msg="", level=None):
    c = load_codes().get(code, {})
    return {"code": code, "level": level or c.get("level", "error"), "title": c.get("title", code),
            "action": c.get("action", ""), "msg": msg}


def build_role(role, status_dir):
    cfg = ROLES[role]
    pids = proc_pids(cfg["proc"])
    path = os.path.join(status_dir, cfg["file"])
    st, age = None, None
    try:
        with open(path, encoding="utf-8") as f:
            st = json.load(f)
        age = time.time() - (st.get("ts_ms", 0) / 1000.0)
    except Exception:
        st = None

    alarms = []
    running = bool(pids)
    if st and st.get("pid") and running and st["pid"] not in pids:
        st = None                                   # 狀態檔是上一個行程留下的
    if not running:
        state, color = "未啟動", "error"
        alarms.append(describe(cfg["not_running"]))
        if st and st.get("state") != "STOPPED":
            st = None                               # 行程不在了，舊狀態不可信
    elif st is None:
        state, color = "執行中（無狀態檔）", "idle"
        if cfg["no_file"]:
            alarms.append(describe(cfg["no_file"], level="info"))   # 說明，不算「需要處理」
        else:
            alarms.append(describe(cfg["stale"], "找不到狀態檔 " + path))
            color = "error"
    elif age is not None and age > STALE_S:
        state, color = "沒有回應", "error"
        alarms.append(describe(cfg["stale"], "狀態已 %.0f 秒沒更新" % age))
    else:
        text, color = STATE_TEXT.get(st.get("state", ""), (st.get("state", "?"), "idle"))
        state = text
        if cfg["stuck"] and st.get("busy_ms", 0) > BUSY_STUCK_MS:
            state, color = "命令卡住", "error"
            last = (st.get("last_cmd") or {}).get("name", "")
            alarms.append(describe(cfg["stuck"], "已 %.0f 秒%s" % (st["busy_ms"] / 1000.0, "（上一道命令 " + last + "）" if last else "")))
        elif st.get("busy_ms", 0) > 1500:
            state = state + "（命令執行中）"
        for a in st.get("active") or []:
            alarms.append(describe(a.get("code", "?"), a.get("msg", ""), a.get("level")))
        if "control_client" in st and not st.get("control_client") and cfg["no_control"]:
            alarms.append(describe(cfg["no_control"]))

    if color != "error" and any(a["level"] == "error" for a in alarms):
        color = "error"
    elif color in ("run", "ready", "idle") and any(a["level"] == "warn" for a in alarms):
        color = "warn" if color != "run" else "run-warn"

    return {
        "bin_version": bin_version(pids[0]) if pids else "",
        "role": role, "title": cfg["title"], "state": state, "color": color,
        "running": running, "pids": pids, "unit": dict(pick_unit(cfg)[1], name=pick_unit(cfg)[0]),
        "status": st, "age_s": age, "alarms": alarms, "status_path": path,
    }


AGENT_ADDR = (os.environ.get("CFAOI_AGENT_HOST", "127.0.0.1"), int(os.environ.get("CFAOI_AGENT_PORT", "8300")))
LEVEL_RANK = {"ok": 0, "na": 0, "warn": 1, "bad": 2}


def agent_call(cmd, params=None, addr=AGENT_ADDR, timeout=3.0):
    """問節點代理（8300，可同時多連線，不會跟 Control 搶）。失敗丟例外。"""
    with socket.create_connection(addr, timeout=timeout) as s:
        s.settimeout(timeout)
        s.sendall((json.dumps({"cmd": cmd, "seq": 1, "params": params or {}}) + "\n").encode("utf-8"))
        buf = b""
        while not buf.endswith(b"\n"):
            chunk = s.recv(65536)
            if not chunk:
                break
            buf += chunk
    resp = json.loads(buf.decode("utf-8"))
    if resp.get("status") != "OK":
        raise RuntimeError(resp.get("error") or "代理回 ERR")
    return resp.get("data") or {}


def machine_health():
    """機台狀況（代理 HEALTH 的主機項目）：溫度、記憶體、硬碟、網卡、RDMA、時間同步…。5 秒快取。"""
    def q():
        try:
            host = (agent_call("HEALTH") or {}).get("host") or {}
        except Exception as e:  # noqa: BLE001
            return {"level": "bad", "error": "節點代理（8300）沒回應：%s" % e, "items": [], "count": 0}
        items = host.get("items") or []
        # 全部列出（Addis 12-09：「監控沒有東西看？」）：異常 / 注意排前面
        items = sorted(items, key=lambda i: -LEVEL_RANK.get(i.get("level"), 0))
        return {"level": host.get("level") or "ok", "error": host.get("error") or "",
                "items": items, "count": len(items), "at": host.get("at")}
    return _cached("health", 5.0, q)


def rdma_dest_host(st):
    """這台 Grab 送圖的目標 IP 主機：狀態檔的 rdma_dest，沒有就讀 /etc/default/cfaoi-grab。"""
    dest = (st or {}).get("rdma_dest") or ""
    if not dest:
        def read():
            try:
                with open("/etc/default/cfaoi-grab", encoding="utf-8") as f:
                    for line in f:
                        if "RDMA" in line.upper() and "=" in line and not line.lstrip().startswith("#"):
                            v = line.split("=", 1)[1].strip().strip('"').strip("'").split(",")[0].split()[0:1]
                            if v and v[0][:1].isdigit():
                                return v[0]
            except Exception:
                pass
            return ""
        dest = _cached("rdma_env", 30, read)
    return dest.split(":")[0] if dest else ""


def ip_host_link(host):
    """IP 主機在不在線：問它的節點代理（8300）。不碰 8200（一次只服務 Control 一條連線）。5 秒快取。"""
    if not host:
        return {"host": "", "ok": None, "msg": "不知道 IP 主機位址"}
    def q():
        t0 = time.time()
        last = _IPLINK_LAST.get(host)
        try:
            d = agent_call("STATUS", addr=(host, 8300), timeout=9.0)   # 下ip 代理 STATUS 實測 2.5–5 秒
            ip_units = [s for s in d.get("services") or [] if str(s.get("unit", "")).startswith("cfaoi-ip")]
            running = [s["unit"] for s in ip_units if s.get("active") == "active"]
            r = {"host": host, "ok": bool(running), "ms": round((time.time() - t0) * 1000),
                 "name": d.get("hostname", ""), "msg": ("IP 程式執行中（%s）" % ", ".join(running)) if running
                 else "主機在線，但 IP 程式沒在跑", "fails": 0}
        except Exception as e:  # noqa: BLE001
            fails = (last or {}).get("fails", 0) + 1
            # Addis 12-09「ip 主機狀態會一直切換」：偶爾一次慢 / 沒回不翻紅，連續 3 次（約 15 秒）才算連不上
            if last and last.get("ok") and fails < 3:
                r = dict(last, fails=fails)
            else:
                r = {"host": host, "ok": False, "msg": "連不上 IP 主機（%s）" % e.__class__.__name__, "fails": fails}
        _IPLINK_LAST[host] = r
        return r
    return _cached("iplink:" + host, 5.0, q)


_IPLINK_LAST = {}


def bin_version(pid):
    """正在跑的執行檔裡的版本字串（V.Grab.2026.12.03）—— repo HEAD 不等於正在跑的程式（換版前會誤導）。"""
    def q():
        import re
        try:
            with open("/proc/%d/exe" % pid, "rb") as f:
                m = re.search(rb"V\.(Grab|IP)\.\d{4}\.\d{2}\.\d{2}", f.read())
            return m.group(0).decode() if m else ""
        except OSError:
            return ""
    return _cached("binver:%d" % pid, 60, q)


def build(status_dir, want):
    roles = [build_role(r, status_dir) for r in detect_roles(status_dir, want)]
    for r in roles:
        if r["role"] == "grab":
            r["ip_link"] = link = ip_host_link(rdma_dest_host(r.get("status")))
            # 2026-12-20（Addis：上ip 關了，上Grab 畫面還是只有一項）：影像送不出去 → 列進「需要處理」
            if link.get("ok") is False:
                gone = "連不上" in link.get("msg", "")
                r["alarms"].append(describe("G312" if gone else "G311",
                                            "%s（%s）" % (link.get("msg", ""), link.get("host", ""))))
    return {
        "host": socket.gethostname(), "now_ms": int(time.time() * 1000), "version": git_version(),
        "roles": roles, "machine": machine_health(), "ui_rev": ui_rev(),
    }


def ui_rev():
    """畫面檔（index.html、assets/ui）的修改時間：換版後已開著的畫面看到它變了就自己重新整理。"""
    t = 0
    for f in [os.path.join(HERE, "index.html")] + [os.path.join(UI_DIR, r) for r, _ in UI_FILES.values()]:
        try:
            t = max(t, int(os.path.getmtime(f)))
        except OSError:
            pass
    return t


class Handler(BaseHTTPRequestHandler):
    status_dir = "/dev/shm/cfaoi"
    want = "auto"

    def log_message(self, *a):          # 每秒一次的輪詢不進 log
        pass

    def _send(self, code, ctype, body):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.path.startswith("/api/status"):
            body = json.dumps(build(self.status_dir, self.want), ensure_ascii=False).encode("utf-8")
            return self._send(200, "application/json; charset=utf-8", body)
        if self.path in ("/", "/index.html"):
            with open(os.path.join(HERE, "index.html"), "rb") as f:
                return self._send(200, "text/html; charset=utf-8", f.read())
        if self.path.split("?")[0] in UI_FILES:            # 共用外觀（assets/ui）：只給白名單檔名
            rel, ctype = UI_FILES[self.path.split("?")[0]]
            try:
                with open(os.path.join(UI_DIR, rel), "rb") as f:
                    body = f.read()
            except OSError:
                return self._send(404, "text/plain; charset=utf-8", b"not found")
            self.send_response(200)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "max-age=300")
            self.end_headers()
            return self.wfile.write(body)
        self._send(404, "text/plain; charset=utf-8", b"not found")


# 共用介面設計檔（assets/ui，見其 README.md）
UI_DIR = os.path.join(ROOT, "assets", "ui")
UI_FILES = {
    "/ui/cfaoi-ui.css": ("cfaoi-ui.css", "text/css; charset=utf-8"),
    "/ui/cfaoi-ui.js": ("cfaoi-ui.js", "text/javascript; charset=utf-8"),
    "/ui/icons.svg": ("icons.svg", "image/svg+xml"),
    "/ui/fonts/BarlowSemiCondensed-Medium.ttf": ("fonts/BarlowSemiCondensed-Medium.ttf", "font/ttf"),
    "/ui/fonts/BarlowSemiCondensed-Bold.ttf": ("fonts/BarlowSemiCondensed-Bold.ttf", "font/ttf"),
}


def main():
    ap = argparse.ArgumentParser(description="CF-AOI 本機狀態畫面")
    ap.add_argument("--role", default="auto", choices=["auto", "grab", "ip"])
    ap.add_argument("--port", type=int, default=8310)
    ap.add_argument("--bind", default="0.0.0.0", help="0.0.0.0 = Control 那台也能用瀏覽器看；只給本機看用 127.0.0.1")
    ap.add_argument("--status-dir", default=os.environ.get("CFAOI_STATUS_DIR", "/dev/shm/cfaoi"))
    ap.add_argument("--once", action="store_true", help="印一次狀態 JSON 就結束（除錯用）")
    a = ap.parse_args()
    if a.once:
        print(json.dumps(build(a.status_dir, a.role), ensure_ascii=False, indent=1))
        return
    Handler.status_dir, Handler.want = a.status_dir, a.role
    srv = ThreadingHTTPServer((a.bind, a.port), Handler)
    print("CF-AOI 狀態畫面：http://127.0.0.1:%d  （role=%s，狀態檔目錄 %s）" % (a.port, a.role, a.status_dir), flush=True)
    srv.serve_forever()


if __name__ == "__main__":
    main()
