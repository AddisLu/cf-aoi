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
        return {"active": active, "enabled": enabled}
    return _cached("unit:" + unit, 3.0, q)


def git_version():
    return _cached("git", 60, lambda: _run(["git", "-C", ROOT, "log", "-1", "--format=%h %cd", "--date=format:%m-%d %H:%M"]))


def detect_roles(status_dir, want):
    if want in ROLES:
        return [want]
    found = [r for r, c in ROLES.items()
             if proc_pids(c["proc"]) or os.path.exists(os.path.join(status_dir, c["file"]))
             or unit_state(c["unit"])["enabled"] in ("enabled", "disabled")]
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
            alarms.append(describe(cfg["no_file"]))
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
        "role": role, "title": cfg["title"], "state": state, "color": color,
        "running": running, "pids": pids, "unit": dict(unit_state(cfg["unit"]), name=cfg["unit"]),
        "status": st, "age_s": age, "alarms": alarms, "status_path": path,
    }


def build(status_dir, want):
    return {
        "host": socket.gethostname(), "now_ms": int(time.time() * 1000), "version": git_version(),
        "roles": [build_role(r, status_dir) for r in detect_roles(status_dir, want)],
    }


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
        self._send(404, "text/plain; charset=utf-8", b"not found")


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
