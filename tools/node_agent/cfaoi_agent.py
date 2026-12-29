#!/usr/bin/env python3
"""
cfaoi_agent — CF-AOI 節點代理（Grab 主機 / Spark 各跑一支；商業化階段 2）

讓 Control（Windows，線上人員唯一的螢幕）遠端管理 Linux 節點：查狀態、重啟服務、
IP 切生產/調參、看 log、收診斷包、重開機。主程式（cfaoi_grab / cfaoi_ip）就算卡死，
代理仍在，Control 照樣救得回來。

協定：TCP 一行一個 JSON（與 Grab 8100 / IP 8200 相同）
  →  {"cmd": "STATUS", "seq": 1, "params": {...}}
  ←  {"seq": 1, "status": "OK"|"ERR", "data": {...}, "error": "..."}

安全：
  - 只接受白名單命令；SERVICE/LOGS 只接受本機角色的 cfaoi-* 服務；不提供任意 shell。
  - 只接受 ALLOW 網段來源（控制網 / RDMA 直連 / 本機 / 開發用 Tailscale）。
  - 以一般帳號執行；啟停服務、重開機靠 polkit 規則（install_linux_services.sh 安裝）。

設定（/etc/default/cfaoi-agent，systemd EnvironmentFile）：
  ROLE=grab|ip   REPO=<repo 路徑>   OUTPUT_DIR=<結果/日誌目錄>   PORT=8300
  ALLOW=127.0.0.0/8,192.168.10.0/24,192.168.3.0/24          （2026-12-09 拿掉 Tailscale：FAB 沒有外網）
  MAINT_ALLOW=127.0.0.0/8,192.168.10.1/32               MAINT 會改東西的動作（上傳、還原、換版、重啟代理）只收 Control
  機況助手（只在跑 LoopEngineering 的那台 Spark 設；scripts/deploy/setup_loop_mode.sh 寫入）：
  LOOP_ENABLED=1  LOOP_UNIT=loop-engineering（使用者層服務）  LOOP_URL=http://127.0.0.1:4711
  LOOP_MODEL=<Loop 本地模型 id>  LOOP_PUBLIC_URL=http://192.168.3.1:4711（Windows 開的網址）
  LOOP_ENV_FILE=<LoopEngineering .env，讀 LOOP_API_TOKEN>
  LOOP_CHAT_URL=<小助手問答用的 Loop>（選填；預設 = LOOP_URL，之後可指到訓練好的副本）
  PLANTCTL=<plantctl.py 路徑>（選填；預設 $REPO/tools/plant/plantctl.py，接線檢查 PLANT 用）
  LOOP_KB_VERSION_FILE=<知識庫版本檔>  LOOP_BACKUP_DIR=<知識庫備份資料夾>（選填；STATUS loop.kb 回報，Control 健康監看用）
  硬體健康（HEALTH；2026-12-08，cfaoi_health.py）：HEALTH_INTERVAL_S=15（主機取樣間隔）；
  SWITCH_CONSOLE=/dev/ttyUSB0（只在接交換機 console 的那台設；每 SWITCH_INTERVAL_S=60 秒唯讀讀一次）、
  SWITCH_NAME=<顯示名稱>、SWITCH_UPLINKS=HGE1/0/25,HGE1/0/27（斷線 = 紅）、
  SWITCH_MODULE_PORTS=<應插模組的埠，逗號分隔>（空籠 = 黃；有插但讀不到 / CFG_ERR 一律紅）。
  NVMe SMART 要 scripts/deploy/install_health_sudoers.sh 的唯讀 sudo 規則（沒裝 → 該項顯示「讀不到」，不影響燈號）。
  LOOP_PROXY_LISTEN=192.168.3.1:4711  Loop 只聽 127.0.0.1 → 代理在 RDMA 網段開轉送口給 Windows（只放行 ALLOW；
                                      不改 Loop 本身的設定，Tailscale 存取照舊）

運作模式（2026-10-05 定案）：生產（run 貨）只跑 Control / Grab / IP；機台有問題或調機時，由 Windows
Control「機況助手」→ LOOP start：啟動 Loop + 載入大模型（主力 Qwen3.8-27B 單台；LOOP_MODEL=qwen38-27b）；結束 → LOOP stop 釋放記憶體。
大模型佔 Spark 約 80% 統一記憶體，與 IP 生產並存時只剩約 5GB → 生產時不得載入。

主機與網路設定（Control「主機與網路設定」頁 + 主機離線診斷；2026-12-05）：
  NETINFO（唯讀，網卡 / IP / 速率 / MTU / RDMA + 同網段衝突）、NETTEST（從本機 ping + TCP 連線測試）、
  RESOURCE（唯讀，CPU / 記憶體 / GPU）、NETSET（改網卡 IP / MTU）。
  NETSET 預設只驗證（dry run）；apply=true 才經 NetworkManager（固定參數 nmcli，不用 sudo）套用，
  套用後倒數自動回復（預設 120 s），Control 用新位址送 confirm 才保留；代理重啟時有未確認的變更 → 直接回復。
  改到 Control 連進來那張網卡要額外帶 allow_control_iface=true。每次 NETSET 都記錄（journal + OUTPUT_DIR/netset_audit.log）。

版本（STATUS；2026-12-05）：agent_version = 本檔內容 sha256 前 12 碼（啟動時算，代表正在跑的版本）、
  tools_rev = `git log -1 --format=%h -- tools/`（非 git repo、或 tools/ 與 HEAD 不同 → null）、version = repo HEAD（舊欄位保留）。
  節點常只更新 tools/，HEAD 對不上實際代理 → Control 優先顯示 agent_version。

只用 Python 標準函式庫（產線機無網路，不裝 pip 套件）。
"""
import base64
import hashlib
import io
import ipaddress
import json
import os
import re
try:
    import resource                      # Linux 才有；只在 OCR 子行程 setrlimit 用
except ImportError:                      # Windows 離線測試（test_agent_*.py）
    resource = None
import secrets
import shutil
import socket
import socketserver
import subprocess
import tarfile
import threading
import time

ROLE = os.environ.get("ROLE", "grab")
REPO = os.environ.get("REPO", os.path.expanduser("~/Addis/cf-aoi"))
OUTPUT_DIR = os.path.expanduser(os.environ.get("OUTPUT_DIR", "~/cfaoi_output"))
PORT = int(os.environ.get("PORT", "8300"))
# ⚠ 預設 ALLOW 沒有下排 RDMA 192.168.17.0/24（2026-12-06 記錄，刻意不改預設）：下排經 RDMA 直連來的連線會被拒
#   → 代理直接斷線、Control 只看到「代理未回應即斷線」；Control 網路健檢會把這種情況判讀成「可能是 ALLOW 沒放行」。
ALLOW = [ipaddress.ip_network(n.strip()) for n in
         os.environ.get("ALLOW", "127.0.0.0/8,192.168.10.0/24,192.168.3.0/24").split(",")
         if n.strip()]

# 各角色可管理的服務（顯示順序 = 這裡的順序）
UNITS = {
    "grab": {"cfaoi-grab": "Grab 取像"},
    "ip":   {"cfaoi-ip-production": "IP 生產（rdma-process）",
             "cfaoi-ip-offline":    "IP 調參（offline-tcp）",
             "cfaoi-ip-manual":     "IP 手動 / 實驗"},
}.get(ROLE, {})
SERVICE_ACTIONS = ("start", "stop", "restart")

# 機況助手（LoopEngineering + 本地大模型）：只在 LOOP_ENABLED=1 的 Spark 上提供
LOOP_ENABLED = os.environ.get("LOOP_ENABLED", "0") == "1"
LOOP_UNIT = os.environ.get("LOOP_UNIT", "loop-engineering")
LOOP_URL = os.environ.get("LOOP_URL", "http://127.0.0.1:4711").rstrip("/")
# 小助手問答（LOOP chat）送去的 Loop；預設 = LOOP_URL。之後可指到「訓練好的副本」而不動啟停用的 Loop。
LOOP_CHAT_URL = (os.environ.get("LOOP_CHAT_URL", "").strip() or LOOP_URL).rstrip("/")
LOOP_MODEL = os.environ.get("LOOP_MODEL", "")
LOOP_PUBLIC_URL = os.environ.get("LOOP_PUBLIC_URL", "").rstrip("/")
LOOP_ENV_FILE = os.path.expanduser(os.environ.get("LOOP_ENV_FILE", "~/Addis/LoopEngineering/.env"))
LOOP_PROXY_LISTEN = os.environ.get("LOOP_PROXY_LISTEN", "")
# 小助手健康監看（Control 每分鐘看）：知識庫版本檔（一行文字）、備份資料夾（看最新檔的時間）。沒設 = 不回報。
LOOP_KB_VERSION_FILE = os.path.expanduser(os.environ.get("LOOP_KB_VERSION_FILE", ""))
LOOP_BACKUP_DIR = os.path.expanduser(os.environ.get("LOOP_BACKUP_DIR", ""))
SMALL_LINE = 64 * 1024              # 一般命令上限（UpGrab 審查 12-06：不讓每條連線都能緩衝 8 MB）
MAX_LINE = 8 * 1024 * 1024          # 一行命令上限：LOOP ocr 圖片 base64（≤ 5 MB 圖 ≈ 6.7 MB）、chat 20×8000 字
DIAG_CAP = 30 * 1024 * 1024          # 診斷包上限（壓縮後）
RELEASE = "V.Agent.2026.12.03"       # 發行版號（docs/VERSIONS.md；改代理就跳號）
VERSION = "1"                        # 協定版本（STATUS 的 agent_protocol）；代理程式版本看 AGENT_HASH


def _agent_hash():
    """代理檔案本身的內容雜湊（sha256 前 12 碼）。在啟動（import）時算 → 代表「正在跑的」程式碼，
    之後檔案被換掉、代理沒重啟，STATUS 仍回舊雜湊 → Control 看得出哪台還沒重啟到新版。"""
    try:
        with open(os.path.abspath(__file__), "rb") as f:
            return hashlib.sha256(f.read()).hexdigest()[:12]
    except OSError:
        return ""


AGENT_HASH = _agent_hash()


def run(args, timeout=30):
    """執行固定參數的指令（不經 shell），回傳 (rc, stdout, stderr)。"""
    try:
        p = subprocess.run(args, capture_output=True, text=True, timeout=timeout)
        return p.returncode, p.stdout, p.stderr
    except subprocess.TimeoutExpired:
        return 124, "", f"逾時 {timeout}s：{' '.join(args)}"
    except FileNotFoundError:
        return 127, "", f"找不到指令：{args[0]}"


def git_version():
    rc, out, _ = run(["git", "-C", REPO, "rev-parse", "--short", "HEAD"], 5)
    if rc != 0:
        return ""
    ver = out.strip()
    rc, _, _ = run(["git", "-C", REPO, "diff", "--quiet", "HEAD"], 5)
    return ver + ("-dirty" if rc == 1 else "")


def repo_releases():
    """REPO 目前檔案裡的 Grab / IP 發行版號（shared/cfaoi_version.h）。這是「原始碼」版號；
    實際在跑的執行檔版號看 Grab 8100 CHECK_HEALTH / IP 8200 GET_STATUS 的 version。讀不到 → {}。"""
    out = {}
    try:
        with open(os.path.join(REPO, "shared", "cfaoi_version.h"), encoding="utf-8") as f:
            for m in re.finditer(r'#define\s+CFAOI_(\w+)_VERSION\s+"([^"]+)"', f.read()):
                out[m.group(1).lower()] = m.group(2)
    except OSError:
        pass
    return out


def tools_rev():
    """REPO 裡最後一個動到 tools/ 的 commit 短碼；REPO 不是 git repo（或查不到）→ None。
    git log 只看 HEAD 歷史：節點常用 `git checkout <sha> -- tools/` 只更新 tools/（HEAD 不動），
    這時 tools/ 與 HEAD 不同、HEAD 歷史量不到實際版本 → 回 None（不回看似合理的錯值）。
    判斷實際跑的版本一律看 agent_version（檔案雜湊）。"""
    rc, _, _ = run(["git", "-C", REPO, "diff", "--quiet", "HEAD", "--", "tools/"], 5)
    if rc != 0:          # 1 = tools/ 與 HEAD 不同；其他 = 不是 git repo
        return None
    rc, out, _ = run(["git", "-C", REPO, "log", "-1", "--format=%h", "--", "tools/"], 5)
    out = out.strip()
    return out if rc == 0 and out else None


_PROPS = ["ActiveState", "SubState", "UnitFileState", "NRestarts", "MainPID",
          "ActiveEnterTimestamp", "LoadState"]


def _show(unit, user):
    args = ["show", unit, "-p", ",".join(_PROPS)]
    rc, out, _ = _user_systemctl(*args, timeout=5) if user else run(["systemctl", *args], 5)
    return dict(line.split("=", 1) for line in out.splitlines() if "=" in line)


def unit_is_user(unit):
    """服務在系統層沒有、使用者層有（spark-03 的 cfaoi-ip-* 是 systemctl --user）→ True。"""
    if _show(unit, False).get("LoadState") == "loaded":
        return False
    return _show(unit, True).get("LoadState") == "loaded"


def service_info(unit):
    user = unit_is_user(unit)
    d = _show(unit, user)
    return {
        "unit": unit,
        "scope": "user" if user else "system",
        "label": UNITS.get(unit, unit),
        "installed": d.get("LoadState") == "loaded",
        "active": d.get("ActiveState", "unknown"),
        "sub": d.get("SubState", ""),
        "enabled": d.get("UnitFileState", ""),
        "restarts": int(d.get("NRestarts", "0") or 0),
        "pid": int(d.get("MainPID", "0") or 0),
        "since": d.get("ActiveEnterTimestamp", ""),
    }


def timesync():
    """校時狀態：Grab 跑 chrony（校時伺服器），Spark 跑 systemd-timesyncd（跟 Grab 對時）。"""
    rc, out, _ = run(["chronyc", "-c", "tracking"], 3)
    if rc == 0 and out:
        f = out.strip().split(",")       # 0:ref id 1:ref name 2:stratum 4:system time offset(s)
        try:
            # 7F7F0101 = chrony `local stratum`：沒有上游（fab 內）時以本機時鐘當基準 ——
            # Grab 本來就是產線校時主機，這是正常狀態，不算「未同步」
            local = f[0].upper() == "7F7F0101"
            return {"daemon": "chrony", "source": "本機時鐘（校時主機）" if local else f[1],
                    "stratum": int(f[2]), "offset_s": float(f[4]), "local": local,
                    "synced": local or f[1] != ""}
        except (IndexError, ValueError):
            pass
    rc, out, _ = run(["timedatectl", "show-timesync", "-p", "ServerName", "-p", "NTPMessage"], 3)
    rc2, out2, _ = run(["timedatectl", "show", "-p", "NTPSynchronized"], 3)
    server = ""
    for line in out.splitlines():
        if line.startswith("ServerName="):
            server = line.split("=", 1)[1]
    return {"daemon": "timesyncd", "source": server,
            "synced": "NTPSynchronized=yes" in out2}


# ── 機況助手（Loop）────────────────────────────────────────────────────
def _loop_token():
    try:
        with open(LOOP_ENV_FILE, encoding="utf-8") as f:
            for line in f:
                if line.startswith("LOOP_API_TOKEN="):
                    return line.split("=", 1)[1].strip().strip('"').strip("'")
    except OSError:
        pass
    return ""


def _loop_http(method, path, body=None, timeout=3.0, base=None):
    """呼叫本機 LoopEngineering API；回 (http 狀態碼, JSON)；連不上回 (0, {})。base 空 = LOOP_URL。"""
    import urllib.error
    import urllib.request
    # POST 一律帶 JSON 內容：Loop（Fastify）對 Content-Type: application/json 的空內容直接回 400
    data = json.dumps(body if body is not None else {}).encode() if method == "POST" else None
    req = urllib.request.Request((base or LOOP_URL) + path, data=data, method=method,
                                 headers={"Content-Type": "application/json"})
    tok = _loop_token()
    if tok and (base is None or base.rstrip("/") == LOOP_URL.rstrip("/")):   # token 只送主 Loop，不外流到副本 / 別台
        req.add_header("Authorization", f"Bearer {tok}")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            raw = r.read() or b"{}"
            ctype = (r.headers.get("Content-Type") or "").lower()
            if "text/event-stream" in ctype or raw.lstrip().startswith(b"data:"):
                return r.status, _parse_sse_chat(raw)
            return r.status, json.loads(raw)
    except urllib.error.HTTPError as e:
        try:
            d = json.loads(e.read() or b"{}")
            if isinstance(d, dict) and d.get("message"):        # Fastify 錯誤：error=「Bad Request」、說明在 message
                d["error"] = f"{d.get('error') or ''} {d['message']}".strip()
            return e.code, d
        except ValueError:
            return e.code, {}
    except (OSError, ValueError):
        return 0, {}


def _parse_sse_chat(raw):
    """Loop /api/chat 一律回 SSE（帶 stream:false 也一樣）：逐行 data: {chunk}，
    串 choices[].delta.content（或 message.content）成 answer；依據取 loop_knowledge.sources / sources；
    遇 [DONE] 結束。回 {answer, sources[, error]}，跟非串流 JSON 一樣交給 loop_chat。"""
    parts, sources, err = [], [], None
    for line in raw.decode("utf-8", "replace").splitlines():
        line = line.strip()
        if not line.startswith("data:"):
            continue
        payload = line[5:].strip()
        if payload == "[DONE]":
            break
        try:
            c = json.loads(payload)
        except ValueError:
            continue
        if not isinstance(c, dict):
            continue
        if c.get("error"):
            e = c["error"]
            err = e.get("message") if isinstance(e, dict) else str(e)
        for ch in c.get("choices") or []:
            if not isinstance(ch, dict):
                continue
            for k in ("delta", "message"):
                v = ch.get(k)
                if isinstance(v, dict) and isinstance(v.get("content"), str):
                    parts.append(v["content"])
        lk = c.get("loop_knowledge")
        src = (lk.get("sources") if isinstance(lk, dict) else None) or c.get("sources")
        if isinstance(src, list) and src:
            sources = src
    ans = re.sub(r"<think>.*?</think>", "", "".join(parts), flags=re.S).strip()
    out = {"answer": ans, "sources": sources}
    if err and not ans:
        out["error"] = err
    return out


def _user_systemctl(*args, timeout=60):
    """使用者層 systemd（Loop 是 auo001 的 user service；代理以同帳號執行，linger 已開）。"""
    env = dict(os.environ)
    uid = os.getuid() if hasattr(os, "getuid") else 0          # Windows 離線測試沒有 getuid
    env.setdefault("XDG_RUNTIME_DIR", f"/run/user/{uid}")
    env.setdefault("DBUS_SESSION_BUS_ADDRESS", f"unix:path=/run/user/{uid}/bus")
    try:
        p = subprocess.run(["systemctl", "--user", *args], capture_output=True, text=True, timeout=timeout, env=env)
        return p.returncode, p.stdout, p.stderr
    except subprocess.TimeoutExpired:
        return 124, "", "逾時"
    except FileNotFoundError:                    # 同 run()：沒有 systemctl（容器 / 離線測試）不丟例外
        return 127, "", "找不到指令：systemctl"


def _kb_info():
    """知識庫版本與最新備份時間（epoch 秒）；沒設定或讀不到 → None。只讀檔，不碰 Loop。"""
    ver = None
    if LOOP_KB_VERSION_FILE:
        try:
            with open(LOOP_KB_VERSION_FILE, encoding="utf-8") as f:
                ver = f.readline().strip()[:80] or None
        except OSError:
            ver = None
    backup_at = None
    if LOOP_BACKUP_DIR and os.path.isdir(LOOP_BACKUP_DIR):
        try:
            with os.scandir(LOOP_BACKUP_DIR) as it:
                ts = [e.stat().st_mtime for e in it if e.is_file() or e.is_dir()]
            backup_at = round(max(ts), 1) if ts else None
        except OSError:
            backup_at = None
    return {"version": ver, "backup_at": backup_at,
            "configured": bool(LOOP_KB_VERSION_FILE or LOOP_BACKUP_DIR)}


def loop_status():
    """給 Control 的機況助手卡片：服務、模型狀態、可用記憶體、開畫面用的網址、知識庫版本與備份時間。"""
    if not LOOP_ENABLED:
        return {"enabled": False}
    rc, out, _ = _user_systemctl("is-active", LOOP_UNIT, timeout=5)
    service = out.strip() or "unknown"
    model = {"status": "idle", "loaded": None, "wanted": None, "error": None, "since": None}
    if service == "active":
        code, d = _loop_http("GET", "/api/local/models", timeout=5.0)
        if code == 200 and isinstance(d.get("state"), dict):
            model.update({k: d["state"].get(k) for k in model})
        elif code == 0:
            # 讀不到（剛啟動、或忙著做知識庫收錄 → API 逾時；2026-10-05 實測收錄時曾誤報成載入中）
            model["status"] = "unknown"
    tok = _loop_token()
    url = (LOOP_PUBLIC_URL + "/" + (f"?token={tok}" if tok else "")) if LOOP_PUBLIC_URL else ""
    return {"enabled": True, "service": service, "model": model, "model_id": LOOP_MODEL, "url": url, "kb": _kb_info(),
            # 診斷模式 = 大模型載入中或已載入（佔 Spark ~80% 記憶體）→ Control 據此擋 CF_READY。
            # Loop 服務本身很輕（實驗室開發時常駐），只有它在跑不算。
            # 讀不到狀態但 Loop 服務在跑 → 保守視為診斷模式（不讓上位機在可能佔著記憶體時送料）
            "active": model["status"] in ("starting", "ready") or (model["status"] == "unknown" and service == "active")}


# MAINT 只讀動作（info / fetch / update_status / backup）照 ALLOW；其餘（上傳、還原、換版、重啟）只收 Control 本身（2026-12-09 DownGrab 審查）
MAINT_ALLOW = [ipaddress.ip_network(n.strip()) for n in
               os.environ.get("MAINT_ALLOW", "127.0.0.0/8,192.168.10.1/32").split(",") if n.strip()]
MAINT_READONLY = {"info", "fetch", "update_status", "backup"}


def _allowed(addr):
    try:
        peer = ipaddress.ip_address(addr)
    except ValueError:
        return False
    return any(peer in n for n in ALLOW)


class _Pair:
    """一條轉送連線的兩個 socket：兩個方向都結束才關（HTTP/SSE/WebSocket 都是原始 TCP 照轉）。"""

    def __init__(self, a, b):
        self.a, self.b, self.left, self.lock = a, b, 2, threading.Lock()

    def pump(self, src, dst):
        try:
            while True:
                d = src.recv(65536)
                if not d:
                    break
                dst.sendall(d)
        except OSError:
            pass
        try:
            dst.shutdown(socket.SHUT_WR)
        except OSError:
            pass
        with self.lock:
            self.left -= 1
            done = self.left == 0
        if done:
            for x in (self.a, self.b):
                try:
                    x.close()
                except OSError:
                    pass


def loop_proxy():
    """LOOP_PROXY_LISTEN → LOOP_URL 的 TCP 轉送（Windows Control 開 Loop 畫面用）。綁不上（網卡還沒起）就每 10 秒重試。"""
    from urllib.parse import urlparse
    host, port = LOOP_PROXY_LISTEN.rsplit(":", 1)
    u = urlparse(LOOP_URL)
    target = (u.hostname or "127.0.0.1", u.port or 80)
    while True:
        try:
            ls = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            ls.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            ls.bind((host, int(port)))
            ls.listen(64)
            break
        except OSError as e:
            print(f"[agent] 機況助手轉送口 {LOOP_PROXY_LISTEN} 綁定失敗（{e}），10 秒後重試", flush=True)
            time.sleep(10)
    print(f"[agent] 機況助手轉送口 {LOOP_PROXY_LISTEN} → {target[0]}:{target[1]}", flush=True)
    while True:
        try:
            c, addr = ls.accept()
        except OSError:
            continue
        if not _allowed(addr[0]):
            c.close()
            continue
        try:
            t = socket.create_connection(target, timeout=5)
            t.settimeout(None)
        except OSError:
            c.close()                                  # Loop 沒在跑（生產模式）→ 連線直接結束
            continue
        pair = _Pair(c, t)
        threading.Thread(target=pair.pump, args=(c, t), daemon=True).start()
        threading.Thread(target=pair.pump, args=(t, c), daemon=True).start()


_TRIAGE_LOCK = threading.Lock()


def cmd_triage(p):
    """一鍵健檢（只在 Grab）：跑 tools/triage/cfaoi_triage.py，回傳報告 Markdown + 各項結果。
    交換機 console 同時只能一個程式用 → 一次只跑一個。"""
    if ROLE != "grab":
        raise ValueError("一鍵健檢在 Grab 主機上執行（它接著相機、交換機 console、RDMA 線）")
    if not _TRIAGE_LOCK.acquire(blocking=False):
        raise RuntimeError("健檢已在執行中，請稍候")
    try:
        args = ["python3", os.path.join(REPO, "tools", "triage", "cfaoi_triage.py"), "--json"]
        if p.get("gpu"):
            args.append("--gpu")
        rc, out, err = run(args, 900)
        try:
            j = json.loads(out.strip().splitlines()[-1]) if out.strip() else {}
        except ValueError:
            j = {}
        if not j.get("report"):
            raise RuntimeError(f"健檢沒有產生報告（rc={rc}）：{(err or out).strip()[-300:]}")
        with open(j["report"], encoding="utf-8") as f:
            md = f.read()
        items = j.get("items", [])
        return {"report": j["report"], "markdown": md, "exit": rc,
                "fail": sum(1 for i in items if i["level"] == "FAIL"),
                "warn": sum(1 for i in items if i["level"] == "WARN")}
    finally:
        _TRIAGE_LOCK.release()


# ── 裝機設定（Control「裝機設定」三步驟；2026-12-05）──────────────────────────
# ① CAMNET：在這台 Grab 主機的每張網卡上掃 GigE Vision 相機（GVCP 廣播，不靠 pylon/eBUS）、
#    設定名稱 CCDnn + persistent IP（tools/cam_align/camnet.py）。
# ② ROUTES：每台相機送哪台 Spark（Grab --rdma-dest-map 的 JSON），寫到 ROUTE_FILE；
#    Grab 重啟後生效（/etc/default/cfaoi-grab 的 GRAB_EXTRA 要帶 --rdma-dest-map <ROUTE_FILE>）。
ROUTE_FILE = os.path.expanduser(os.environ.get("ROUTE_FILE", "~/cfaoi_config/rdma_dest_map.json"))
_CAMNET_LOCK = threading.Lock()


def _camnet():
    import importlib
    import sys as _sys
    d = os.path.join(REPO, "tools", "cam_align")
    if d not in _sys.path:
        _sys.path.insert(0, d)
    return importlib.import_module("camnet")


def cmd_camnet(p):
    if ROLE != "grab":
        raise ValueError("相機掃描 / 設定 IP 在 Grab 主機上執行（相機網卡在 Grab）")
    action = p.get("action", "discover")
    if not _CAMNET_LOCK.acquire(timeout=20):
        raise RuntimeError("另一個相機設定正在執行，請稍候")
    try:
        cn = _camnet()
        if action == "discover":
            out = cn.discover()
            out["host"] = socket.gethostname()
            out["grab_active"] = service_info("cfaoi-grab")["active"] == "active"
            return out
        if action == "provision":
            return cn.provision_one(p.get("mac", ""), p.get("ccd", ""), p.get("ip", ""))
        raise ValueError("action 須為 discover / provision")
    finally:
        _CAMNET_LOCK.release()


def _dest_ok(s):
    host, _, port = str(s).rpartition(":")
    return bool(host) and port.isdigit() and 1 <= int(port) <= 65535


def validate_routes(m):
    """與 grab/src/rdma_dest_map.h 同規則（fail-fast）：回 {cam_id: dest}；格式錯丟 ValueError。"""
    if not isinstance(m, dict):
        raise ValueError("路由必須是 JSON 物件")
    cams = {}

    def add(cid, dest, where):
        if not isinstance(cid, int) or not 0 <= cid <= 65535:
            raise ValueError(f"{where}：cam_id {cid} 不合法")
        if not _dest_ok(dest):
            raise ValueError(f"{where}：目的地「{dest}」應為 IP:PORT")
        if cams.get(cid, dest) != dest:
            raise ValueError(f"{where}：cam_id {cid} 重複且目的地不同（{cams[cid]} vs {dest}）")
        cams[cid] = dest

    for k, v in m.items():
        if k.startswith("_"):
            continue
        if k == "default":
            if not _dest_ok(v):
                raise ValueError('"default" 必須是 "IP:PORT"')
        elif k == "cams":
            for ks, dest in (v or {}).items():
                if not str(ks).isdigit():
                    raise ValueError(f'"cams" 的鍵「{ks}」不是 cam_id')
                add(int(ks), dest, f'"cams"[{ks}]')
        elif k == "dests":
            for dest, ids in (v or {}).items():
                if not isinstance(ids, list):
                    raise ValueError(f'"dests"[{dest}] 必須是陣列')
                for cid in ids:
                    add(cid, dest, f'"dests"[{dest}]')
        else:
            raise ValueError(f"未知的頂層鍵「{k}」（可用 default / cams / dests）")
    return cams


def _grab_uses_route_file():
    """產線 Grab 目前的命令列有沒有帶 --rdma-dest-map ROUTE_FILE（沒帶 → 寫了也不會生效）。"""
    pid = service_info("cfaoi-grab")["pid"]
    if not pid:
        return None
    try:
        with open(f"/proc/{pid}/cmdline", "rb") as f:
            args = f.read().split(b"\0")
    except OSError:
        return None
    args = [a.decode("utf-8", "replace") for a in args]
    for i, a in enumerate(args):
        if a == "--rdma-dest-map" and i + 1 < len(args):
            return os.path.realpath(os.path.expanduser(args[i + 1])) == os.path.realpath(ROUTE_FILE)
    return False


def cmd_routes(p):
    if ROLE != "grab":
        raise ValueError("送圖路由寫在 Grab 主機上")
    action = p.get("action", "get")
    if action == "get":
        cur = None
        if os.path.isfile(ROUTE_FILE):
            with open(ROUTE_FILE, encoding="utf-8") as f:
                cur = json.load(f)
        return {"file": ROUTE_FILE, "map": cur, "grab_uses_file": _grab_uses_route_file()}
    if action == "set":
        m = p.get("map")
        cams = validate_routes(m)
        os.makedirs(os.path.dirname(ROUTE_FILE), exist_ok=True)
        if os.path.isfile(ROUTE_FILE):                 # 留上一版（改錯可退回）
            shutil.copy2(ROUTE_FILE, ROUTE_FILE + ".bak")
        tmp = ROUTE_FILE + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(m, f, ensure_ascii=False, indent=1)
        os.replace(tmp, ROUTE_FILE)
        return {"file": ROUTE_FILE, "cams": len(cams), "grab_uses_file": _grab_uses_route_file(),
                "note": "Grab 重啟（或下次開機）後生效"}
    raise ValueError("action 須為 get / set")


# ── 接線檢查（PLANT；只在 Grab，2026-12-06；設計稿「維運小助手」④）──────────────
# 一律在 repo 裡跑 python3 tools/plant/plantctl.py（PLANTCTL 環境變數可覆寫，測試用），回 plantctl 的 JSON。
# apply 會改交換機 / 相機設定 → 參數必須帶 confirm=true（= Control 端人員按過確認）才送，而且加 --yes。
PLANTCTL = os.path.expanduser(os.environ.get("PLANTCTL", os.path.join(REPO, "tools", "plant", "plantctl.py")))
PLANT_CHECK_TIMEOUT_S, PLANT_APPLY_TIMEOUT_S = 60, 300
_PLANT_FIX = {"wiring": ["--fix", "wiring"], "new_camera": ["--fix", "new_camera"]}
_PLANT_LOCK = threading.Lock()


def _plant_args(p):
    action = p.get("action", "check_wiring")
    fix = p.get("fix", "wiring")
    if fix not in _PLANT_FIX:
        raise ValueError("fix 須為 wiring / new_camera")
    fixargs = list(_PLANT_FIX[fix])
    ccd = p.get("ccd")
    if ccd is not None:
        # plant.json 的相機 id：CCDnn 或 M 名稱（M4_6；2026-12-08 起新裝相機寫 M 名稱）
        if not isinstance(ccd, str) or not re.fullmatch(r"CCD\d{2}|[A-Z][A-Za-z0-9]{0,3}(_\d{1,2})?", ccd):
            raise ValueError("ccd 須為 CCDnn 或相機名稱（例 M4_6）")
        fixargs += ["--ccd", ccd]
    if action == "check_wiring":
        return ["check", "--layer", "wiring", "--json"], PLANT_CHECK_TIMEOUT_S
    if action == "plan":
        return ["plan"] + fixargs + ["--json"], PLANT_CHECK_TIMEOUT_S
    if action == "apply_dryrun":
        return ["apply"] + fixargs + ["--dry-run", "--json"], PLANT_CHECK_TIMEOUT_S
    if action == "apply":
        if p.get("confirm") is not True:
            raise ValueError("apply 會改設定：須由 Control 端人員按確認後帶 confirm=true")
        # 產線 Grab 執行中時 plantctl 會拒絕（要暫停 Grab 才能設相機）。Control 只在人員按了
        # 「暫停這台 Grab 並設定（設完自動恢復）」時帶 allow_production=true（2026-12-08）
        extra = ["--allow-production"] if p.get("allow_production") is True else []
        return ["apply"] + fixargs + extra + ["--yes", "--json"], PLANT_APPLY_TIMEOUT_S
    if action == "detect_changes":
        return ["detect-changes", "--json"], PLANT_CHECK_TIMEOUT_S
    raise ValueError("action 須為 check_wiring / plan / apply_dryrun / apply / detect_changes")


def cmd_plant(p):
    if ROLE != "grab":
        raise ValueError("接線檢查在 Grab 主機上執行")
    args, timeout = _plant_args(p)
    if not os.path.isfile(PLANTCTL):
        raise RuntimeError(f"這台沒有 plantctl（{PLANTCTL}）→ 更新 tools/plant")
    if not _PLANT_LOCK.acquire(timeout=5):
        raise RuntimeError("另一個接線檢查 / 設定正在執行，請稍候")
    try:
        proc = subprocess.run(["python3", PLANTCTL] + args, capture_output=True, text=True, timeout=timeout, cwd=REPO)
        rc, out, err = proc.returncode, proc.stdout, proc.stderr
    except subprocess.TimeoutExpired:
        raise RuntimeError(f"plantctl {args[0]} 逾時（{timeout} 秒）") from None
    finally:
        _PLANT_LOCK.release()
    try:
        data = json.loads(out)
    except ValueError:
        tail = (err or out).strip()[-300:]
        raise RuntimeError(f"plantctl {args[0]} 沒有回 JSON（rc={rc}）：{tail}") from None
    # check 有差異時 rc 可能非 0 → 照樣回 JSON，rc 一併帶回讓 Control 判斷
    return {"rc": rc, "args": args, "result": data}


# ── 小助手問答 / 截圖辨識（LOOP chat / ocr；2026-12-06）──────────────────
CHAT_MAX_MSGS, CHAT_MAX_CHARS, CHAT_TIMEOUT_S, CHAT_MAX_TOKENS = 20, 8000, 240.0, 3000
OCR_MAX_BYTES, OCR_TIMEOUT_S, OCR_LANGS = 5 * 1024 * 1024, 60, "chi_tra+eng"
OCR_MAX_PIXELS = 40_000_000          # 解碼前先讀 PNG IHDR / JPEG SOF 擋超大圖（5 MB 單色 PNG 可解成上百億像素）
OCR_MEM_LIMIT = 2 * 1024 ** 3        # tesseract 子行程虛擬記憶體上限（RLIMIT_AS），不讓它把整機吃到 OOM
_OCR_LOCK = threading.Lock()         # 一次只跑一個 OCR，其餘直接回忙碌（不排隊）


def _image_size(raw):
    """回 (寬, 高)；讀不到回 None。只看檔頭，不解碼。"""
    if raw.startswith(b"\x89PNG\r\n\x1a\n") and len(raw) >= 24 and raw[12:16] == b"IHDR":
        return int.from_bytes(raw[16:20], "big"), int.from_bytes(raw[20:24], "big")
    if raw.startswith(b"\xff\xd8"):
        i = 2
        while i + 9 < len(raw):
            if raw[i] != 0xFF:
                i += 1
                continue
            m = raw[i + 1]
            if m in (0xD8, 0x01) or 0xD0 <= m <= 0xD7:
                i += 2
                continue
            seg = int.from_bytes(raw[i + 2:i + 4], "big")
            if 0xC0 <= m <= 0xCF and m not in (0xC4, 0xC8, 0xCC):
                return int.from_bytes(raw[i + 7:i + 9], "big"), int.from_bytes(raw[i + 5:i + 7], "big")
            i += 2 + seg
    return None


def _ocr_preexec():
    # fork 後只做 setrlimit 與寫 /proc（resource 已在模組頂端 import，避免子行程卡 import lock；UpGrab 覆核 C）
    if resource is not None:
        resource.setrlimit(resource.RLIMIT_AS, (OCR_MEM_LIMIT, OCR_MEM_LIMIT))
    try:
        with open("/proc/self/oom_score_adj", "w") as f:
            f.write("1000")
    except OSError:
        pass
OCR_MISSING = "這台沒有安裝 tesseract（或缺 chi_tra 語言包），無法辨識圖片 → 請打字描述"


def _chat_messages(v):
    if not isinstance(v, list) or not v:
        raise ValueError("messages 須為非空陣列")
    if len(v) > CHAT_MAX_MSGS:
        raise ValueError(f"messages 最多 {CHAT_MAX_MSGS} 則（收到 {len(v)}）")
    out = []
    for i, m in enumerate(v):
        if not isinstance(m, dict):
            raise ValueError(f"messages[{i}] 須為物件 {{role, content}}")
        role, content = m.get("role"), m.get("content")
        if role not in ("user", "assistant", "system"):
            raise ValueError(f"messages[{i}].role 須為 user / assistant / system")
        if not isinstance(content, str):
            raise ValueError(f"messages[{i}].content 須為字串")
        if len(content) > CHAT_MAX_CHARS:
            raise ValueError(f"messages[{i}] 超過 {CHAT_MAX_CHARS} 字（{len(content)}）")
        out.append({"role": role, "content": content})
    return out


def _chat_sources(d):
    """Loop 回的依據：字串或 {file|path|source|title}；只回檔名字串（去重、最多 10 筆）。"""
    raw = d.get("sources") or d.get("citations") or []
    out = []
    for x in raw if isinstance(raw, list) else []:
        s = x if isinstance(x, str) else next((x.get(k) for k in ("file", "path", "source", "title", "doc_title", "uri", "name")
                                               if isinstance(x, dict) and isinstance(x.get(k), str)), None)
        if s and s not in out:
            out.append(s)
    return out[:10]


def loop_chat(p):
    msgs = _chat_messages(p.get("messages"))
    knowledge = p.get("knowledge", True)
    if not isinstance(knowledge, bool):
        raise ValueError("knowledge 須為 true / false")
    body = {"messages": msgs, "knowledge": knowledge, "thinking": False, "max_tokens": CHAT_MAX_TOKENS}
    t0 = time.monotonic()
    code, d = _loop_http("POST", "/api/chat", body, timeout=CHAT_TIMEOUT_S, base=LOOP_CHAT_URL)
    if code == 0:
        raise RuntimeError("小助手沒有回應（Loop 沒在跑、模型還沒載入，或超過 240 秒）")
    if code != 200 or (d.get("error") and not d.get("answer")):
        raise RuntimeError(f"小助手回錯誤：{d.get('error') or f'HTTP {code}'}")
    ans = d.get("answer")
    if not isinstance(ans, str):
        msg = d.get("message")
        ans = msg.get("content") if isinstance(msg, dict) else d.get("content") if isinstance(d.get("content"), str) else ""
    return {"answer": (ans or "").strip(), "sources": _chat_sources(d), "elapsed_s": round(time.monotonic() - t0, 1)}


def loop_ocr(p):
    b64 = p.get("image")
    if not isinstance(b64, str) or not b64:
        raise ValueError("image 須為 png / jpg 的 base64 字串")
    if len(b64) > OCR_MAX_BYTES * 4 // 3 + 8:
        raise ValueError("圖片超過 5 MB")
    try:
        raw = base64.b64decode(b64, validate=True)
    except ValueError:
        raise ValueError("image 不是合法的 base64") from None
    if len(raw) > OCR_MAX_BYTES:
        raise ValueError("圖片超過 5 MB")
    if raw.startswith(b"\x89PNG\r\n\x1a\n"):
        ext = ".png"
    elif raw.startswith(b"\xff\xd8\xff"):
        ext = ".jpg"
    else:
        raise ValueError("只收 png / jpg 圖片")
    wh = _image_size(raw)
    if wh is None:
        raise ValueError("讀不到圖片尺寸（檔頭不完整）→ 請重新截圖")
    if wh[0] <= 0 or wh[1] <= 0 or wh[0] * wh[1] > OCR_MAX_PIXELS:
        raise ValueError(f"圖片太大（{wh[0]}×{wh[1]}，上限 {OCR_MAX_PIXELS // 1_000_000} MP）→ 請截小一點")
    if not _OCR_LOCK.acquire(blocking=False):
        raise RuntimeError("正在辨識另一張圖，請稍後再試")
    import tempfile
    try:
        fd, path = tempfile.mkstemp(prefix="cfaoi_ocr_", suffix=ext)
        try:
            with os.fdopen(fd, "wb") as f:
                f.write(raw)
            try:
                # OMP 單執行緒 + 限 malloc arena：RLIMIT_AS 是虛擬位址上限，多執行緒的 stack / arena 保留會先吃光（UpGrab 覆核 B）
                env = dict(os.environ, OMP_THREAD_LIMIT="1", MALLOC_ARENA_MAX="2")
                r = subprocess.run(["tesseract", path, "stdout", "-l", OCR_LANGS], capture_output=True, text=True,
                                   timeout=OCR_TIMEOUT_S, preexec_fn=_ocr_preexec, env=env)
                rc, out, err = r.returncode, r.stdout, r.stderr
            except FileNotFoundError:
                rc, out, err = 127, "", ""
            except subprocess.TimeoutExpired:
                raise RuntimeError(f"圖片辨識超過 {OCR_TIMEOUT_S} 秒 → 請打字描述") from None
        finally:
            try:
                os.remove(path)
            except OSError:
                pass
    finally:
        _OCR_LOCK.release()
    if rc == 127:
        raise RuntimeError(OCR_MISSING)
    if rc != 0:
        low = (err or "").lower()
        if "failed loading language" in low or "error opening data file" in low:
            raise RuntimeError(OCR_MISSING)
        raise RuntimeError(f"圖片辨識失敗（rc={rc}）：{(err or '').strip()[-200:]} → 請打字描述")
    return {"text": out.strip(), "bytes": len(raw), "langs": OCR_LANGS}


def cmd_loop(p):
    action = p.get("action", "status")
    if not LOOP_ENABLED:                              # OCR 也只在主 Spark（小助手所在那台；其餘 Grab / Spark 不跑 tesseract）。
        # 主 Spark 本身也跑 IP：靠 40 MP 上限、RLIMIT_AS 2 GB、單張鎖、oom_score_adj 1000 把影響壓到最小
        raise ValueError("這台沒有設定機況助手（LOOP_ENABLED=0）；Loop 只在主 Spark 上")
    if action == "ocr":                               # 只用本機 tesseract，不需要 Loop
        return loop_ocr(p)
    if action == "chat":
        return loop_chat(p)
    if action == "status":
        return loop_status()
    if action == "start":
        if not LOOP_MODEL:
            raise ValueError("未設定 LOOP_MODEL（要載入哪個本地模型）")
        rc, out, err = _user_systemctl("start", LOOP_UNIT)
        if rc != 0:
            raise RuntimeError(f"啟動 {LOOP_UNIT} 失敗：{(err or out).strip()}")
        for _ in range(40):                           # 等 Loop API 起來（通常 3–10 秒）
            code, _d = _loop_http("GET", "/api/status", timeout=1.0)
            if code:
                break
            time.sleep(0.5)
        else:
            raise RuntimeError("Loop 已啟動但 API 20 秒內沒有回應（看 journalctl --user -u loop-engineering）")
        code, d = _loop_http("POST", f"/api/local/models/{LOOP_MODEL}/load", timeout=15.0)
        if code != 200:
            raise RuntimeError(f"載入模型 {LOOP_MODEL} 被拒：{d.get('error') or f'HTTP {code}'}")
        return loop_status()                          # 載入在背景進行（數分鐘），Control 輪詢 STATUS 看進度
    if action == "stop":
        code, d = _loop_http("POST", "/api/local/stop", timeout=200.0)   # 停本機（叢集時兩台）的模型容器
        if code not in (0, 200, 404):
            raise RuntimeError(f"停止模型失敗：{d.get('error') or f'HTTP {code}'}")
        rc, out, err = _user_systemctl("stop", LOOP_UNIT)
        if rc != 0:
            raise RuntimeError(f"停止 {LOOP_UNIT} 失敗：{(err or out).strip()}")
        return loop_status()
    raise ValueError("action 須為 status / start / stop / chat / ocr")


# ── 硬體健康（HEALTH；2026-12-08）─────────────────────────────────────
# 24 小時跑貨：Control 頂端燈列每 15 秒來拿。取樣在背景執行緒做（每 15 秒），HEALTH 直接回快取 → 請求不會被
# nvidia-smi / sudo nvme / console 拖慢。交換機只在設了 SWITCH_CONSOLE 的那台（UpGrab）每 60 秒經 console 唯讀讀一次，
# 拿不到 console 鎖（健檢 / plantctl 正在用）就跳過這輪。分級邏輯在 cfaoi_health.py（可在 Windows 跑單元測試）。
import sys as _sys                                              # noqa: E402
_sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import cfaoi_health as H                                        # noqa: E402

HEALTH_INTERVAL_S = float(os.environ.get("HEALTH_INTERVAL_S", "15"))
SWITCH_CONSOLE = os.environ.get("SWITCH_CONSOLE", "")           # 例 /dev/ttyUSB0（只在接 console 的 Grab 設）
SWITCH_NAME = os.environ.get("SWITCH_NAME", "交換機")
SWITCH_INTERVAL_S = float(os.environ.get("SWITCH_INTERVAL_S", "60"))
SWITCH_UPLINKS = tuple(p.strip() for p in os.environ.get("SWITCH_UPLINKS", "HGE1/0/25,HGE1/0/27").split(",") if p.strip())
# 應該要插模組的埠（空的就亮黃；上行埠、有描述的埠本來就算）。例 WGE1/0/33,WGE1/0/34
SWITCH_MODULE_PORTS = tuple(p.strip() for p in os.environ.get("SWITCH_MODULE_PORTS", "").split(",") if p.strip())
_HEALTH = {"host": None, "switch": None, "thresholds": {}, "host_state": H.State(), "sw_state": H.State(),
           "sw_last_ok": None, "sw_error": ""}
_HEALTH_LOCK = threading.Lock()


def _health_ctx():
    paths = [("/", "系統碟")]
    if os.path.isdir(OUTPUT_DIR) and os.stat(OUTPUT_DIR).st_dev != os.stat("/").st_dev:
        paths.append((OUTPUT_DIR, "結果碟"))
    exp, cam_nics = H.load_camera_plan(H.PLANT_JSON or os.path.join(REPO, "tools", "plant", "plant.json"),
                                       socket.gethostname())
    return {"run": _run_c, "timesync": timesync, "services": lambda: [service_info(u) for u in UNITS],
            "is_ip": ROLE == "ip", "disk_paths": paths,
            "expected_cams": exp, "camera_nics": cam_nics,
            "discover": lambda: H.gige_discover(sorted(n for n in os.listdir(H.NET_SYS) if n in cam_nics))}


def health_sample_host():
    with _HEALTH_LOCK:
        th = dict(_HEALTH["thresholds"])
    r = H.sample_host(_health_ctx(), _HEALTH["host_state"], th)
    with _HEALTH_LOCK:
        _HEALTH["host"] = r
    return r


def health_sample_switch():
    """讀一輪交換機；拿不到 console 鎖 → 不更新（Control 看 at 時間判斷資料多舊）。"""
    tri = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "triage")
    if tri not in _sys.path:
        _sys.path.insert(0, tri)
    try:
        import switch_console as SC
        with SC.Switch(SWITCH_CONSOLE, lock_wait=0) as sw:
            data = H.read_switch(sw)
            name = getattr(sw, "name", "") or SWITCH_NAME
        with _HEALTH_LOCK:
            th = dict(H.DEFAULTS, **_HEALTH["thresholds"])
        items = H.switch_items(data, th, _HEALTH["sw_state"], time.time(), SWITCH_UPLINKS, SWITCH_MODULE_PORTS)
        now = time.time()
        r = {"at": now, "name": name, "level": H.worst(i["level"] for i in items), "items": items, "error": ""}
        with _HEALTH_LOCK:
            _HEALTH["switch"] = r
            _HEALTH["sw_last_ok"] = now
            _HEALTH["sw_error"] = ""
    except Exception as e:  # noqa: BLE001 — console 被占用 / 斷線 / 交換機沒開：記原因，不讓執行緒死掉
        with _HEALTH_LOCK:
            _HEALTH["sw_error"] = str(e)


def _health_loop(fn, interval):
    while True:
        t0 = time.time()
        try:
            fn()
        except Exception as e:  # noqa: BLE001
            print(f"[agent] 健康取樣錯誤：{e}", flush=True)
        time.sleep(max(1.0, interval - (time.time() - t0)))


def cmd_health(p):
    """HEALTH：回最新快取的主機健康（+ 交換機，若這台負責）。params.thresholds 可覆寫門檻（下一輪取樣生效）。"""
    th = (p or {}).get("thresholds")
    if isinstance(th, dict):
        clean = {k: float(v) for k, v in th.items() if k in H.DEFAULTS and isinstance(v, (int, float))}
        with _HEALTH_LOCK:
            _HEALTH["thresholds"] = clean
    with _HEALTH_LOCK:
        host = _HEALTH["host"]
    if host is None:                       # 代理剛啟動、背景還沒取樣完 → 當場取一次
        host = health_sample_host()
    with _HEALTH_LOCK:
        sw = _HEALTH["switch"]
        sw_info = None
        if SWITCH_CONSOLE:
            sw_info = {"configured": True, "name": SWITCH_NAME, "last_ok": _HEALTH["sw_last_ok"],
                       "error": _HEALTH["sw_error"], "data": sw}
    return {"role": ROLE, "hostname": socket.gethostname(), "now": time.time(),
            "interval_s": HEALTH_INTERVAL_S, "host": host, "switch": sw_info}


def status():
    du = shutil.disk_usage(OUTPUT_DIR if os.path.isdir(OUTPUT_DIR) else "/")
    mem = {}
    with open("/proc/meminfo") as f:
        for line in f:
            k, v = line.split(":", 1)
            mem[k] = int(v.split()[0])
    with open("/proc/uptime") as f:
        uptime = float(f.read().split()[0])
    return {
        # 版本：agent_version = 正在跑的代理檔案雜湊（Control 優先顯示）；tools_rev = tools/ 最後 commit；
        # version = repo HEAD（舊欄位，保留相容）；agent_protocol = 協定版本（原本 agent_version 的 "1"）
        "agent_version": AGENT_HASH or VERSION,
        "release": RELEASE,
        "repo_releases": repo_releases(),
        "agent_protocol": VERSION,
        "tools_rev": tools_rev(),
        "hostname": socket.gethostname(),
        "role": ROLE,
        "version": git_version(),
        "time_epoch": time.time(),
        "uptime_s": uptime,
        "load1": os.getloadavg()[0],
        "mem_total_mb": mem.get("MemTotal", 0) // 1024,
        "mem_avail_mb": mem.get("MemAvailable", 0) // 1024,
        "disk": {"path": OUTPUT_DIR, "total_gb": round(du.total / 1e9, 1),
                 "used_pct": round(du.used * 100 / du.total, 1)},
        "timesync": timesync(),
        "services": [service_info(u) for u in UNITS],
        "loop": loop_status(),
    }


def cmd_service(p):
    unit, action = p.get("unit", ""), p.get("action", "")
    if unit not in UNITS:
        raise ValueError(f"不允許的服務：{unit}（本機可管理：{', '.join(UNITS)}）")
    if action not in SERVICE_ACTIONS:
        raise ValueError(f"不允許的動作：{action}（{'/'.join(SERVICE_ACTIONS)}）")
    # --no-ask-password：沒有 polkit 規則時直接失敗，不會卡在等密碼
    if unit_is_user(unit):
        rc, out, err = _user_systemctl(action, unit, timeout=60)
    else:
        rc, out, err = run(["systemctl", "--no-ask-password", action, unit], 60)
    if rc != 0:
        raise RuntimeError(f"systemctl {action} {unit} 失敗：{(err or out).strip()}")
    time.sleep(1)
    return service_info(unit)


# 服務 stdout 寫到檔案、不進 journal 時的 log 檔（2026-12-05）。
# 先讀 unit 的 StandardOutput / StandardError（append:/file:/truncate:路徑）；讀不到再查這張對照表。
# 對照表可用環境變數 UNIT_LOGFILES 覆寫 / 增加：「unit=路徑;unit2=路徑」（~ 會展開）。
# spark-03 的 cfaoi-ip-manual 是 systemctl --user 服務，輸出在 ~/cfaoi_output/_diag/ip_rdma_manual.log。
UNIT_LOGFILES = {"cfaoi-ip-manual": os.path.join(OUTPUT_DIR, "_diag", "ip_rdma_manual.log")}
for _kv in os.environ.get("UNIT_LOGFILES", "").split(";"):
    if "=" in _kv:
        _k, _v = _kv.split("=", 1)
        if _k.strip() and _v.strip():
            UNIT_LOGFILES[_k.strip()] = os.path.expanduser(_v.strip())
LOGFILE_TAIL_CAP = 8 * 1024 * 1024       # 讀檔尾最多看這麼多 bytes（log 檔可能很大）


def _stdio_path(value):
    """systemd 的 StandardOutput 值 → 檔案路徑；不是寫檔（journal / inherit / null…）→ ""。"""
    for pre in ("append:", "file:", "truncate:"):
        if value.startswith(pre):
            return value[len(pre):].strip()
    return ""


def unit_log_file(unit, user=None):
    """服務對應的 log 檔（存在才回）：先看 unit 的 StandardOutput / StandardError，再看 UNIT_LOGFILES；沒有 → ""。"""
    if user is None:
        user = unit_is_user(unit)
    args = ["show", unit, "-p", "StandardOutput,StandardError"]
    rc, out, _ = _user_systemctl(*args, timeout=5) if user else run(["systemctl", *args], 5)
    props = dict(line.split("=", 1) for line in (out or "").splitlines() if "=" in line) if rc == 0 else {}
    for key in ("StandardOutput", "StandardError"):
        path = _stdio_path(props.get(key, ""))
        if path and os.path.isfile(path):
            return path
    path = UNIT_LOGFILES.get(unit, "")
    return path if path and os.path.isfile(path) else ""


def tail_file(path, lines):
    """檔尾 lines 行（只讀最後 LOGFILE_TAIL_CAP bytes；非 UTF-8 字元以 � 取代）。"""
    with open(path, "rb") as f:
        f.seek(0, os.SEEK_END)
        size = f.tell()
        f.seek(max(0, size - LOGFILE_TAIL_CAP))
        data = f.read()
    rows = data.decode("utf-8", "replace").splitlines()
    if size > LOGFILE_TAIL_CAP and rows:
        rows = rows[1:]                   # 第一行可能被切半
    return "\n".join(rows[-lines:]) + ("\n" if rows else "")


def _journal(unit, user, lines, timeout):
    sel = ["--user-unit", unit] if user else ["-u", unit]
    return run(["journalctl", *sel, "-n", str(lines), "--no-pager", "-o", "short-iso"], timeout)


def cmd_logs(p):
    unit = p.get("unit", "")
    if unit not in UNITS and unit not in ("cfaoi-agent", "cfaoi-cleanup"):
        raise ValueError(f"不允許的服務：{unit}")
    lines = max(1, min(int(p.get("lines", 300)), 5000))
    user = unit_is_user(unit)
    log_file = unit_log_file(unit, user)
    rc, out, err = _journal(unit, user, min(lines, 200) if log_file else lines, 20)
    if not log_file:
        if rc != 0:
            raise RuntimeError(err.strip() or "journalctl 失敗")
        return {"unit": unit, "text": out}
    # 程式輸出寫在檔案（不進 journal）：回檔尾 N 行，後面附 journal 的 systemd 事件（啟動 / 停止 / 當掉）
    try:
        body = tail_file(log_file, lines)
    except OSError as e:
        body = f"（讀不到 log 檔：{e}）\n"
    events = out if rc == 0 else f"（journalctl 失敗：{(err or '').strip()}）\n"
    text = (f"── 程式輸出：{log_file}（最後 {lines} 行）──\n{body}"
            f"\n── systemd 事件（journal）──\n{events}")
    return {"unit": unit, "text": text, "log_file": log_file}


def cmd_diag(_p):
    """診斷包：各服務 log、系統現況、機台設定、IP 行車紀錄（最近 20 筆）。回傳 tar.gz base64。"""
    buf = io.BytesIO()
    stamp = time.strftime("%Y%m%d_%H%M%S")
    host = socket.gethostname()
    root = f"diag_{host}_{stamp}"

    def add_text(tar, name, text):
        data = text.encode("utf-8", "replace")
        ti = tarfile.TarInfo(f"{root}/{name}")
        ti.size, ti.mtime = len(data), int(time.time())
        tar.addfile(ti, io.BytesIO(data))

    with tarfile.open(fileobj=buf, mode="w:gz") as tar:
        add_text(tar, "status.json", json.dumps(status(), ensure_ascii=False, indent=2))
        for unit in list(UNITS) + ["cfaoi-agent", "cfaoi-cleanup"]:
            user = unit_is_user(unit)
            _, out, _ = _journal(unit, user, 5000, 30)
            add_text(tar, f"journal_{unit}.log", out)
            log_file = unit_log_file(unit, user)       # stdout 寫檔的服務（spark-03 cfaoi-ip-manual）
            if log_file:
                try:
                    add_text(tar, f"logfile_{unit}.log", f"# {log_file}\n" + tail_file(log_file, 20000))
                except OSError as e:
                    add_text(tar, f"logfile_{unit}.log", f"# {log_file}\n讀不到：{e}\n")
        sysinfo = [
            ["ip", "-br", "addr"], ["ip", "route"], ["df", "-h"], ["free", "-m"], ["uptime"],
            ["timedatectl"], ["chronyc", "tracking"], ["chronyc", "sources"],
            ["systemctl", "--no-pager", "status", "cfaoi-*"],
            ["git", "-C", REPO, "log", "--oneline", "-10"], ["git", "-C", REPO, "status", "--short"],
            ["sysctl", "net.core.rmem_max", "net.ipv4.ip_forward"],
        ]
        text = ""
        for a in sysinfo:
            _, out, err = run(a, 15)
            text += f"$ {' '.join(a)}\n{out}{err}\n"
        add_text(tar, "system.txt", text)
        for path in ("/etc/default/cfaoi-grab", "/etc/default/cfaoi-agent",
                     os.path.join(REPO, "grab", "cam_config.json")):
            if os.path.isfile(path):
                tar.add(path, arcname=f"{root}/config/{os.path.basename(path)}")
        diag_dir = os.path.join(OUTPUT_DIR, "_diag")
        if os.path.isdir(diag_dir):
            files = sorted((os.path.join(diag_dir, f) for f in os.listdir(diag_dir)),
                           key=os.path.getmtime)[-20:]
            for f in files:
                if os.path.isfile(f) and os.path.getsize(f) < 5 * 1024 * 1024:
                    tar.add(f, arcname=f"{root}/ip_diag/{os.path.basename(f)}")
    raw = buf.getvalue()
    if len(raw) > DIAG_CAP:
        raise RuntimeError(f"診斷包過大（{len(raw) // 1024 // 1024}MB > 上限）")
    return {"filename": f"{root}.tar.gz", "size": len(raw),
            "base64": base64.b64encode(raw).decode("ascii")}


def cmd_power(p):
    action = p.get("action", "")
    if action not in ("reboot", "poweroff"):
        raise ValueError("action 須為 reboot 或 poweroff")
    if p.get("confirm") is not True:
        raise ValueError("需 confirm=true（防誤觸）")
    # 先回應再執行（否則 Control 收不到回覆就斷線）
    threading.Timer(1.5, lambda: run(["systemctl", "--no-ask-password", action], 30)).start()
    return {"action": action, "in_s": 1.5}


# ── 自動調參（Control「自動調整」頁 → 兩台 Spark 各跑半片）──────────────────────────────
# 代理只負責：起 / 查 / 停 run_glass.py（一次一輪），轉換線上存的原圖（ingest_source.py），回傳結果摘要與單台細節。
# 調參本身在 run_glass + 常駐 autotune-server（systemd-run --user，MemoryMax 40G、OOMScoreAdjust 1000）。
AT_PY = os.path.expanduser(os.environ.get("AUTOTUNE_PY", "python3"))              # 有 numpy / cv2 的 venv python
AT_REPO = os.path.expanduser(os.environ.get("AUTOTUNE_REPO", REPO))               # 含 tools/autotune 與 ip/build/cfaoi_ip
AT_SERVER = os.environ.get("AUTOTUNE_SERVER", "127.0.0.1:8210")
AT_ROOT = os.path.join(OUTPUT_DIR, "autotune")                                     # 每輪：<AT_ROOT>/<run_id>/
AT_GLASS_ROOTS = [os.path.realpath(os.path.expanduser(p)) for p in
                  os.environ.get("AUTOTUNE_GLASS_ROOTS", f"{OUTPUT_DIR},~/Addis/test image").split(",") if p.strip()]
AT_IP_ARGS = "--edge-fill 1 --cascade-dark 0.70 --cascade-bright 1.33 --edge-fill-guard 16"
_AT = {"proc": None, "run_id": "", "started": 0.0, "dir": ""}
_AT_LOCK = threading.Lock()


def _at_glass_ok(path):
    rp = os.path.realpath(os.path.expanduser(path))
    return os.path.isdir(rp) and any(rp == r or rp.startswith(r + os.sep) for r in AT_GLASS_ROOTS), rp


def _at_summary(run_dir):
    """glass_summary.json → 每台精簡結果（給總覽頁）。"""
    p = os.path.join(run_dir, "out", "glass_summary.json")
    if not os.path.isfile(p):
        return None
    rows = []
    for r in json.load(open(p, encoding="utf-8")):
        th = r.get("th") or []
        # why = 給人員看的白話（原因 → 該怎麼做）；why_detail = 技術原文（工程師看）；pitch_warning = 白話告警（離 pitch 提示 > 5%）
        rows.append({"ccd": r.get("ccd"), "status": r.get("status"), "why": r.get("status_why", ""),
                     "why_detail": r.get("status_why_detail", ""), "pitch_warning": r.get("pitch_warning"),
                     "max_tries": r.get("max_tries"),
                     "brightness": r.get("glass_brightness"), "n_chips": len(r.get("chips") or []),
                     "th_median": [round(sorted(t["dark"] for t in th)[len(th) // 2], 3),
                                   round(sorted(t["bright"] for t in th)[len(th) // 2], 3)] if th else None,
                     "candidates": len(r.get("candidates") or []), "artifacts": r.get("artifact_counts") or {},
                     "cascade_t1": r.get("cascade_t1"), "sec": r.get("sec"), "fails": r.get("fails")})
    return rows


def _at_detect(result_json):
    """這台調參時 IP 用的偵測參數（線上 IP 要用同一組，否則門檻不成立）→ LOAD_RECIPE cam_detect（ip/CLAUDE.md 不變式 26）。
    兩段式門檻取該台 result.json 的 cascade_t1 [暗, 亮]（t1probe 會逐台校準），補邊 / guard 取 AT_IP_ARGS。"""
    toks = AT_IP_ARGS.split()
    arg = lambda k, d: toks[toks.index(k) + 1] if k in toks and toks.index(k) + 1 < len(toks) else d
    det = {"cascade_dark": float(arg("--cascade-dark", 0)), "cascade_bright": float(arg("--cascade-bright", 0)),
           "edge_fill": int(arg("--edge-fill", 0)), "edge_fill_guard": int(arg("--edge-fill-guard", 2))}
    try:
        t1 = json.load(open(result_json, encoding="utf-8")).get("cascade_t1")
        if t1 and len(t1) == 2:
            det["cascade_dark"], det["cascade_bright"] = float(t1[0]), float(t1[1])
    except (OSError, ValueError):
        pass
    return det


_AT_INGEST_NOTE = {
    "incomplete_excluded": "中間缺 {n} 張 → 這台這一片不調（位置會錯開），換一片再調",
    "incomplete_kept": "中間缺 {n} 張 → 這台結果位置可能錯開，建議換一片",
    "trailing_missing": "最後缺 {n} 張 → 前面照常調，缺的那段調不到",
    "filled": "缺 {n} 張，已補黑圖 → 照常調，但補黑的位置不準",
}


def _at_panel_arg(p):
    """選用參數 panel：片號（8 位 hex，可帶前綴 P = 玻璃資料夾名）或格式 B 的前綴。不合格丟 ValueError。"""
    v = str(p.get("panel") or "").strip()
    if not v:
        return ""
    if len(v) == 9 and v[0] in "Pp" and all(ch in "0123456789abcdefABCDEF" for ch in v[1:]):
        v = v[1:]                                       # P1A2B3C4D（panels 回的 glass）→ 1A2B3C4D
    if len(v) > 64 or v.startswith("-") or not all(ch.isalnum() or ch in "_.-" for ch in v):
        raise ValueError(f"片號格式不對：{v}")
    return v


def _at_incomplete(glass):
    """manifest.json → 缺張的台（白話 note）＋略過檔數。"""
    try:
        man = json.load(open(os.path.join(glass, "manifest.json"), encoding="utf-8"))
    except (OSError, ValueError):
        return [], 0
    inc = []
    for c in man.get("ccds") or []:
        miss = c.get("missing") or []
        if not miss and c.get("status") == "ok":
            continue
        tmpl = _AT_INGEST_NOTE.get(c.get("status"), "缺 {n} 張")
        inc.append({"ccd": c.get("ccd"), "missing": miss, "status": c.get("status"),
                    "present": c.get("present"), "expected": c.get("expected_slices"),
                    "used": c.get("status") != "incomplete_excluded", "note": tmpl.format(n=len(miss))})
    return inc, len(man.get("skipped") or [])


def _at_ingest(p):
    """ingest_source.py：結束碼 0 = 全齊、2 = 有缺張 / 略過檔（輸出仍完成 → 當成功，回 incomplete）、其他 = 失敗。
    panel（選用）= 指定哪一片；不給 = 最新一片（與舊行為相同）。"""
    panel = _at_panel_arg(p)
    out = os.path.join(OUTPUT_DIR, "ingest")
    args = [AT_PY, os.path.join(AT_REPO, "tools/autotune/ingest_source.py"), OUTPUT_DIR, "--out", out, "--force"]
    args += ["--panel", panel] if panel else ["--latest", "1"]
    rc = subprocess.run(args, capture_output=True, text=True, timeout=300)
    log = (rc.stdout + rc.stderr).strip()
    if rc.returncode not in (0, 2):
        if panel and "找不到片號" in log:
            raise ValueError(f"找不到這一片（{panel}）→ 重新整理片清單再選")
        raise RuntimeError(f"轉檔失敗：{log[-300:]}")
    names = [ln.split("]", 1)[0][1:] for ln in rc.stdout.splitlines() if ln.startswith("[") and "]" in ln]
    if not names:
        raise RuntimeError(f"沒有可用的原圖（先開存原圖、取一片）：{log[-200:]}")
    glass = os.path.join(out, names[-1])
    ccds = sorted(d for d in os.listdir(glass) if d.startswith("IP") and os.path.isdir(os.path.join(glass, d)))
    inc, n_skip = _at_incomplete(glass)
    res = {"glass_dir": glass, "glass": names[-1], "ccds": ccds, "log": log[-1500:],
           "complete": rc.returncode == 0, "incomplete": inc, "skipped_files": n_skip}
    if not ccds:
        res["note"] = "這一片每台都缺張，不能調 → 換一片（確認存原圖有開、整片有取完）"
    elif inc or n_skip:
        res["note"] = "、".join(f"{c['ccd']} {c['note']}" for c in inc) + \
                      (f"{'；' if inc else ''}有 {n_skip} 個原圖檔名認不得，已略過" if n_skip else "")
    return res


def _at_panels(p):
    """最近存下的 N 片（新 → 舊）：{panels: [{panel, glass, time, epoch, n_ccd, ccds, files, fmt}], source_dir, skipped_files}。
    panel 可直接當 ingest 的 panel 參數。"""
    n = max(1, min(int(p.get("limit", 10)), 50))
    rc = subprocess.run([AT_PY, os.path.join(AT_REPO, "tools/autotune/ingest_source.py"), OUTPUT_DIR, "--list", "--json"],
                        capture_output=True, text=True, timeout=60)
    try:
        j = json.loads(rc.stdout.strip().splitlines()[-1]) if rc.stdout.strip() else None
    except ValueError:
        j = None
    if rc.returncode != 0 or not isinstance(j, dict):
        log = (rc.stderr or rc.stdout).strip()
        if "找不到來源目錄" in log:
            return {"panels": [], "source_dir": "", "skipped_files": 0, "note": "還沒有存下的原圖（先開存原圖、取一片）"}
        raise RuntimeError(f"讀片清單失敗：{log[-300:]}")
    j["panels"] = (j.get("panels") or [])[:n]
    if not j["panels"]:
        j["note"] = "還沒有存下的原圖（先開存原圖、取一片）"
    return j


def cmd_autotune(p):
    if ROLE != "ip":
        raise ValueError("自動調參只在 IP（Spark）節點")
    action = p.get("action", "status")
    with _AT_LOCK:
        proc = _AT["proc"]
        running = proc is not None and proc.poll() is None
        if action == "start":
            if running:
                raise RuntimeError(f"已有一輪在跑（{_AT['run_id']}）")
            ok, glass = _at_glass_ok(p.get("glass_dir", ""))
            if not ok:
                raise ValueError(f"glass_dir 不存在或不在允許的根目錄：{AT_GLASS_ROOTS}")
            ccds = [c for c in p.get("ccds", []) if isinstance(c, str) and len(c) == 4 and c[:2] == "IP" and c[2:].isdigit()]
            budget = max(60, min(int(p.get("budget_sec", 240)), 600))
            jobs = max(1, min(int(p.get("jobs", 6)), 8))
            t1_target = max(500, min(int(p.get("t1_target", 8000)), 20000))
            # pitch 提示（選用）：pitch_hint = [px, py] 或 "px,py"（px）；或 pitch_hint_um + um_per_px（µm 換算）
            hint = None
            if p.get("pitch_hint") not in (None, "", []):
                h = p["pitch_hint"]
                hint = [float(v) for v in (h.split(",") if isinstance(h, str) else h)]
            elif p.get("pitch_hint_um") not in (None, "", []):
                h, upp = p["pitch_hint_um"], float(p.get("um_per_px", 0))
                if upp <= 0:
                    raise ValueError("pitch_hint_um 需要 um_per_px")
                hint = [float(v) / upp for v in (h.split(",") if isinstance(h, str) else h)]
            if hint is not None and (len(hint) != 2 or not all(4.0 <= v <= 400.0 for v in hint)):
                raise ValueError(f"pitch_hint 要兩個 4–400 px 的數字：{hint}")
            # 連續不 OK 計數的範圍（選用）：型號 / 配方名；沒給 = 只依 CCD 編號。不能用玻璃資料夾（線上每片一個新資料夾）
            scope = str(p.get("scope") or "").strip()
            if len(scope) > 64 or any(ord(ch) < 32 for ch in scope):
                raise ValueError("scope（型號 / 配方名）最多 64 字、不可含控制字元")
            run_id = time.strftime("%Y%m%d_%H%M%S")
            run_dir = os.path.join(AT_ROOT, run_id)
            os.makedirs(run_dir, exist_ok=True)
            args = [AT_PY, "-u", os.path.join(AT_REPO, "tools/autotune/run_glass.py"), "--glass", glass,
                    "--ip", os.path.join(AT_REPO, "ip/build/cfaoi_ip"), "--server", AT_SERVER,
                    "--jobs", str(jobs), "--budget-sec", str(budget), "--t1-target", str(t1_target),
                    "--out", os.path.join(run_dir, "out"), "--ip-args", AT_IP_ARGS,
                    "--state", os.path.join(AT_ROOT, "state.json"), f"--scope={scope}"]
            if ccds:
                args += ["--ccds", ",".join(ccds)]
            if hint:
                args += ["--pitch-hint", f"{hint[0]:.4f},{hint[1]:.4f}"]
            log = open(os.path.join(run_dir, "run.log"), "w", encoding="utf-8")
            _AT.update(proc=subprocess.Popen(args, stdout=log, stderr=subprocess.STDOUT, cwd=AT_REPO,
                                             start_new_session=True),
                       run_id=run_id, started=time.time(), dir=run_dir)
            json.dump({"glass_dir": glass, "ccds": ccds, "budget_sec": budget, "jobs": jobs, "t1_target": t1_target,
                       "pitch_hint": hint, "scope": scope, "started": _AT["started"]}, open(os.path.join(run_dir, "params.json"), "w"), ensure_ascii=False)
            return {"run_id": run_id, "running": True}
        if action == "stop":
            if not running:
                return {"run_id": _AT["run_id"], "running": False}
            os.killpg(proc.pid, 15)                    # 自己起的那一組（start_new_session）
            proc.wait(timeout=20)
            return {"run_id": _AT["run_id"], "running": False, "stopped": True}
    if action == "status":
        run_id = p.get("run_id") or _AT["run_id"]
        run_dir = os.path.join(AT_ROOT, run_id) if run_id else ""
        if not run_dir or not os.path.isdir(run_dir):
            return {"run_id": run_id, "running": False, "exists": False}
        tail = ""
        try:
            with open(os.path.join(run_dir, "run.log"), encoding="utf-8", errors="replace") as f:
                tail = "".join(f.readlines()[-30:])
        except OSError:
            pass
        out_dir = os.path.join(run_dir, "out")
        done_ccds = sorted(d for d in (os.listdir(out_dir) if os.path.isdir(out_dir) else [])
                           if os.path.isfile(os.path.join(out_dir, d, "result.json")))
        is_cur = run_id == _AT["run_id"] and _AT["proc"] is not None
        return {"run_id": run_id, "running": bool(is_cur and _AT["proc"].poll() is None),
                "returncode": _AT["proc"].poll() if is_cur else None,
                "elapsed_s": round(time.time() - _AT["started"], 1) if is_cur else None,
                "done_ccds": done_ccds, "summary": _at_summary(run_dir), "log_tail": tail}
    if action == "detail":                             # 單台：晶片框、門檻、候選、假點、曲線（給檢查修正頁）
        run_id, ccd = p.get("run_id", ""), p.get("ccd", "")
        if not (run_id.replace("_", "").isdigit() and len(ccd) == 4 and ccd.startswith("IP") and ccd[2:].isdigit()):
            raise ValueError("run_id / ccd 格式不對")
        f = os.path.join(AT_ROOT, run_id, "out", ccd, "result.json")
        if not os.path.isfile(f):
            raise ValueError(f"{ccd} 沒有結果（略過或還沒跑完）")
        r = json.load(open(f, encoding="utf-8"))
        keep = ("ccd", "pitch", "chips", "ioi", "th", "plateau", "curve_dark", "curve_bright", "candidates", "artifacts",
                "artifact_counts", "edge_fix", "cascade_t1", "glass_brightness", "inspected_of_glass", "warning", "note_loose",
                "slice_h", "width", "height", "n_slices", "status", "fails", "max_tries", "pitch_warning")
        return {k: r.get(k) for k in keep} | {"why": r.get("status_why", ""), "why_detail": r.get("status_why_detail", "")}
    if action == "ingest":                             # 存原圖 → 調參輸入：一片 .bin 轉成 <OUTPUT_DIR>/ingest/<玻璃>/IPnn/*.tif
        return _at_ingest(p)
    if action == "panels":                             # 最近存下的幾片（給人員挑哪一片來調）
        return _at_panels(p)
    if action in ("preview", "recipe", "marks"):       # 檢查修正頁：整條縮圖 / 依人工修正重產配方 / 對位 Mark 候選
        run_id, ccd = p.get("run_id", ""), p.get("ccd", "")
        if not (run_id.replace("_", "").isdigit() and len(ccd) == 4 and ccd.startswith("IP") and ccd[2:].isdigit()):
            raise ValueError("run_id / ccd 格式不對")
        ccd_out = os.path.join(AT_ROOT, run_id, "out", ccd)
        tool = os.path.join(AT_REPO, "tools/autotune/review_tool.py")
        if action == "preview":
            jpg = os.path.join(ccd_out, "preview.jpg")
            if not (os.path.isfile(jpg) and os.path.isfile(jpg + ".json")):
                params = json.load(open(os.path.join(AT_ROOT, run_id, "params.json"), encoding="utf-8"))
                ok, glass = _at_glass_ok(params.get("glass_dir", ""))
                if not ok:
                    raise ValueError("這一輪的玻璃資料夾已不存在")
                rc = subprocess.run([AT_PY, tool, "preview", "--ccd-dir", os.path.join(glass, ccd), "--out", jpg],
                                    capture_output=True, text=True, timeout=120)
                if rc.returncode != 0:
                    raise RuntimeError(f"縮圖失敗：{(rc.stderr or rc.stdout).strip()[-300:]}")
            meta = json.load(open(jpg + ".json"))
            with open(jpg, "rb") as f:
                meta["jpg_base64"] = base64.b64encode(f.read()).decode()
            return meta
        res = os.path.join(ccd_out, "result.json")
        if not os.path.isfile(res):
            raise ValueError(f"{ccd} 沒有結果（略過或還沒跑完）")
        if action == "marks":                          # mark_pick.py（每台 ≤ 10 s，結果快取 marks.json）
            params = json.load(open(os.path.join(AT_ROOT, run_id, "params.json"), encoding="utf-8"))
            ok, glass = _at_glass_ok(params.get("glass_dir", ""))
            if not ok:
                raise ValueError("這一輪的玻璃資料夾已不存在")
            rc = subprocess.run([AT_PY, tool, "marks", "--ccd-dir", os.path.join(glass, ccd), "--result", res,
                                 "--out", os.path.join(ccd_out, "marks.json")], capture_output=True, text=True, timeout=120)
            if rc.returncode != 0:
                raise RuntimeError(f"挑 Mark 失敗：{(rc.stderr or rc.stdout).strip()[-300:]}")
            return json.loads(rc.stdout)
        args = [AT_PY, tool, "recipe", "--result", res]
        edits = p.get("edits")
        if edits:
            ef = os.path.join(ccd_out, "edits.json")     # 留檔：人工改了什麼（之後回饋演算法）
            json.dump(edits, open(ef, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
            args += ["--edits", ef]
        rc = subprocess.run(args, capture_output=True, text=True, timeout=30)
        if rc.returncode != 0:
            raise ValueError((rc.stderr or rc.stdout).strip()[-300:])
        return {"ccd": ccd, "xml": rc.stdout, "edited": bool(edits), "detect": _at_detect(res)}
    if action == "list":
        runs = sorted(os.listdir(AT_ROOT))[-20:] if os.path.isdir(AT_ROOT) else []
        return {"runs": runs, "current": _AT["run_id"]}
    raise ValueError("action 須為 start / status / stop / detail / preview / recipe / marks / ingest / panels / list")


# ── 主機與網路設定（Control「主機與網路設定」頁 + 主機離線診斷；2026-12-05）──────────────────
# 4 台 Linux（上/下排 Grab、上/下排 Spark）都跑本代理；與 ROLE 無關。拓撲見 docs/CLAUDE.md「實機網路與 IP 配置」。
# 測試可替換：NET_SYS / PROC_ROUTE（假 /sys 樹）、_ipv4_addrs / _route_iface / _nmcli（假執行器）。
NET_SYS = "/sys/class/net"
PROC_ROUTE = "/proc/net/route"
NET_SKIP_PREFIX = ("docker", "veth", "tailscale", "br-", "virbr")
NETSET_STATE_FILE = os.path.join(OUTPUT_DIR, "netset_pending.json")   # 未確認的變更（代理重啟時據此回復）
NETSET_LOG = os.path.join(OUTPUT_DIR, "netset_audit.log")
NETSET_ROLLBACK_S = 120
NETSET_ROLLBACK_MIN, NETSET_ROLLBACK_MAX = 30, 600
MTU_MIN, MTU_MAX = 1280, 9216
NETTEST_MAX, NETTEST_BUDGET_S = 16, 6.0
_IFNAME_RE = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9_.-]{0,14}$")
_IPV4_RE = re.compile(r"^\d{1,3}(\.\d{1,3}){3}$")
_CIDR_RE = re.compile(r"^\d{1,3}(\.\d{1,3}){3}/\d{1,2}$")
_NS = {"pending": None, "timer": None, "last": None}
_NS_LOCK = threading.RLock()


def _run_c(args, timeout):
    """同 run()，但 LC_ALL=C（nmcli / ping 的訊息才是英文、好解析；本機預設中文）。"""
    env = dict(os.environ, LC_ALL="C", LANG="C", LANGUAGE="C")
    try:
        p = subprocess.run(args, capture_output=True, text=True, timeout=timeout, env=env)
        return p.returncode, p.stdout, p.stderr
    except subprocess.TimeoutExpired:
        return 124, "", f"timeout {timeout}s"
    except FileNotFoundError:
        return 127, "", f"not found: {args[0]}"


def _rd(path, default=None):
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            return f.read().strip()
    except OSError:
        return default


def _net_skip(name):
    return name == "lo" or name.startswith(NET_SKIP_PREFIX)


def _ipv4_addrs():
    """{網卡: ["a.b.c.d/nn", ...]}（ip -o -4 addr show；含 lo / docker，呼叫端自己濾）。"""
    rc, out, _ = _run_c(["ip", "-o", "-4", "addr", "show"], 5)
    res = {}
    for line in out.splitlines() if rc == 0 else []:
        t = line.split()
        if len(t) >= 4 and "inet" in t:
            name = t[1].rstrip(":").split("@")[0]
            res.setdefault(name, []).append(t[t.index("inet") + 1])
    return res


def _route_iface(ip):
    """本機送往 ip 走哪張網卡（ip -o route get）；查不到回 ""。"""
    try:
        ipaddress.ip_address(ip)
    except ValueError:
        return ""
    rc, out, _ = _run_c(["ip", "-o", "route", "get", str(ip)], 3)
    t = out.split()
    return t[t.index("dev") + 1] if rc == 0 and "dev" in t[:-1] else ""


def _default_route_iface():
    best = None
    try:
        with open(PROC_ROUTE) as f:
            next(f, None)
            for line in f:
                c = line.split()
                if len(c) >= 8 and c[1] == "00000000" and c[7] == "00000000":
                    if best is None or int(c[6]) < best[0]:
                        best = (int(c[6]), c[0])
    except (OSError, ValueError):
        pass
    return best[1] if best else ""


def _iface_list():
    try:
        names = os.listdir(NET_SYS)
    except OSError:
        return []
    return sorted(n for n in names if not _net_skip(n) and os.path.isdir(os.path.join(NET_SYS, n)))


def _iface_info(name, addrs):
    base = os.path.join(NET_SYS, name)

    def num(fn, default):
        try:
            return int(_rd(os.path.join(base, fn), ""))
        except ValueError:                             # 沒接線 / 沒起來時 speed、carrier 讀出 EINVAL
            return default

    speed = num("speed", -1)
    drv = os.path.join(base, "device", "driver")
    ib = os.path.join(base, "device", "infiniband")
    rdma = sorted(os.listdir(ib)) if os.path.isdir(ib) else []
    return {"name": name, "mac": _rd(os.path.join(base, "address"), ""),
            "operstate": _rd(os.path.join(base, "operstate"), "unknown"),
            "carrier": num("carrier", None), "speed_mbps": speed if 0 < speed < 10 ** 7 else -1,
            "mtu": num("mtu", 0), "ipv4": list(addrs),
            "driver": os.path.basename(os.readlink(drv)) if os.path.islink(drv) else "",
            "is_rdma": bool(rdma), "rdma_dev": rdma[0] if rdma else ""}


def subnet_conflicts(iface_addrs):
    """不同網卡的 IPv4 網段重疊（同一台主機兩張網卡同網段 → 路由亂走；2026-12-03 下排 RDMA 192.168.6.x 撞模組相機）。
    iface_addrs = {網卡: ["a.b.c.d/nn"]}；回 [{ifaces, ipv4, subnet, link_local, message}]。"""
    nets = []
    for name, lst in sorted(iface_addrs.items()):
        if _net_skip(name):
            continue
        for c in lst:
            try:
                nets.append((name, c, ipaddress.ip_interface(c).network))
            except ValueError:
                pass
    out = []
    for i, (a, ca, na) in enumerate(nets):
        for b, cb, nb in nets[i + 1:]:
            if a == b or not na.overlaps(nb):
                continue
            big = na if na.prefixlen <= nb.prefixlen else nb
            ll = na.is_link_local and nb.is_link_local
            out.append({"ifaces": [a, b], "ipv4": [ca, cb], "subnet": str(big), "link_local": ll,
                        "message": f"{a}（{ca}）與 {b}（{cb}）在同一網段 {big} → 封包可能從錯的網卡出去"
                                   + ("（169.254 自動位址，通常無害）" if ll else "；改其中一張的網段")})
    return out


def cmd_netinfo(_p):
    addrs = _ipv4_addrs()
    names = _iface_list()
    return {"hostname": socket.gethostname(), "role": ROLE, "default_route_iface": _default_route_iface(),
            "interfaces": [_iface_info(n, addrs.get(n, [])) for n in names],
            "conflicts": subnet_conflicts({n: addrs.get(n, []) for n in names})}


def _ipv4_literal(s):
    """只接受點分十進位 IPv4（不收主機名 / 空白 / 任何 shell 字元）。"""
    if not isinstance(s, str) or not _IPV4_RE.match(s):
        raise ValueError(f"host 必須是 IPv4 位址（a.b.c.d）：{s!r}")
    ip = ipaddress.IPv4Address(s)                      # >255、前導 0 → ValueError
    if ip.is_multicast or ip.is_unspecified or s == "255.255.255.255":
        raise ValueError(f"不能測這個位址：{s}")
    return s


def _src_iface_for(ip, addrs):
    """本機哪張網卡跟 ip 同網段（最長前綴）→ (網卡, 本機位址)；沒有 → ("", "")。"""
    best = (-1, "", "")
    a = ipaddress.IPv4Address(ip)
    for name, lst in addrs.items():
        if name == "lo":
            continue
        for c in lst:
            try:
                itf = ipaddress.ip_interface(c)
            except ValueError:
                continue
            if a in itf.network and itf.network.prefixlen > best[0]:
                best = (itf.network.prefixlen, name, str(itf.ip))
    return best[1], best[2]


def _ping(host, iface):
    args = ["ping", "-n", "-q", "-c", "2", "-i", "0.2", "-W", "1"] + (["-I", iface] if iface else []) + [host]
    rc, out, err = _run_c(args, 4)
    m = re.search(r"= [\d.]+/([\d.]+)/", out)
    loss = re.search(r"(\d+(?:\.\d+)?)% packet loss", out)
    tail = (err.strip() or out.strip()).splitlines()
    return {"ok": rc == 0, "avg_ms": round(float(m.group(1)), 3) if m else None,
            "loss_pct": float(loss.group(1)) if loss else None,
            "ping_error": "" if rc == 0 else (tail[-1][:200] if tail else f"rc={rc}")}


def _tcp_probe(host, port):
    t0 = time.monotonic()
    try:
        socket.create_connection((host, port), timeout=1.0).close()
        return {"port_ok": True, "port_ms": round((time.monotonic() - t0) * 1000, 2), "port_error": ""}
    except ConnectionRefusedError:
        return {"port_ok": False, "port_ms": None, "port_error": "refused"}
    except socket.timeout:
        return {"port_ok": False, "port_ms": None, "port_error": "timeout"}
    except OSError as e:
        return {"port_ok": False, "port_ms": None, "port_error": str(e)[:200]}


def _nettest_hint(r):
    if r.get("error"):
        return "測試逾時"
    lead = "" if r["local_subnet"] else \
        f"本機沒有網卡在這個網段（{'經路由走 ' + r['via'] if r['via'] else '也沒有路由'}）"
    if r["ok"]:
        if r["port"] is None or r["port_ok"]:
            return lead or "正常"
        return (lead + "；" if lead else "") + (
            f"主機在，但 {r['port']} 埠沒有服務在聽（服務沒起來？）" if r["port_error"] == "refused"
            else f"主機在，但 {r['port']} 埠連不上（{r['port_error']}；防火牆？）")
    if r["port_ok"]:
        return (lead + "；" if lead else "") + "ping 不通但埠連得上（對方擋 ICMP）→ 視為正常"
    return (lead + "；" if lead else "") + "不通 → 檢查網路線 / 對方是否開機 / 對方 IP 是否正確 / 兩端是否同網段"


def cmd_nettest(p):
    tg = p.get("targets")
    if not isinstance(tg, list) or not 1 <= len(tg) <= NETTEST_MAX:
        raise ValueError(f"targets 必須是 1–{NETTEST_MAX} 個 {{host, port?}}")
    items = []
    for t in tg:                                       # 先全部驗證，有一個不合格就整批拒絕（不跑任何東西）
        if not isinstance(t, dict):
            raise ValueError("targets 的每一項必須是 {host, port?}")
        host = _ipv4_literal(t.get("host"))
        port = t.get("port")
        if port is not None and (isinstance(port, bool) or not isinstance(port, int) or not 1 <= port <= 65535):
            raise ValueError(f"port 必須是 1–65535 的整數：{port!r}")
        items.append((host, port))
    addrs = _ipv4_addrs()
    results = [None] * len(items)

    def work(i, host, port):
        iface, src = _src_iface_for(host, addrs)
        r = {"host": host, "port": port, "via": iface or _route_iface(host), "src": src, "local_subnet": bool(iface)}
        r.update(_ping(host, iface))
        r.update(_tcp_probe(host, port) if port is not None else {"port_ok": None, "port_ms": None, "port_error": ""})
        r["hint"] = _nettest_hint(r)
        results[i] = r

    t0 = time.monotonic()
    ths = [threading.Thread(target=work, args=(i, h, pt), daemon=True) for i, (h, pt) in enumerate(items)]
    for th in ths:
        th.start()
    for th in ths:
        th.join(max(0.0, NETTEST_BUDGET_S - (time.monotonic() - t0)))
    for i, (h, pt) in enumerate(items):
        if results[i] is None:
            results[i] = {"host": h, "port": pt, "via": "", "src": "", "local_subnet": False, "ok": False,
                          "avg_ms": None, "loss_pct": None, "ping_error": "", "port_ok": None, "port_ms": None,
                          "port_error": "", "error": "timeout", "hint": "測試逾時"}
    return {"from": socket.gethostname(), "role": ROLE, "elapsed_s": round(time.monotonic() - t0, 2),
            "results": results}


def _cpu_sample():
    with open("/proc/stat") as f:
        v = [int(x) for x in f.readline().split()[1:9]]
    return v[3] + v[4], sum(v)                         # idle + iowait, total（guest 已含在 user 內）


def cmd_resource(_p):
    i0, t0 = _cpu_sample()
    time.sleep(0.3)
    i1, t1 = _cpu_sample()
    cpu = round(100.0 * (1 - (i1 - i0) / (t1 - t0)), 1) if t1 > t0 else 0.0
    mem = {}
    with open("/proc/meminfo") as f:
        for line in f:
            k, v = line.split(":", 1)
            mem[k] = int(v.split()[0])
    total, avail = mem.get("MemTotal", 0), mem.get("MemAvailable", 0)
    with open("/proc/uptime") as f:
        uptime = float(f.read().split()[0])
    res = {"hostname": socket.gethostname(), "role": ROLE, "cpu_pct": max(0.0, min(100.0, cpu)),
           "cpu_count": os.cpu_count(), "mem_total_mb": total // 1024, "mem_avail_mb": avail // 1024,
           "mem_used_pct": round(100.0 * (total - avail) / total, 1) if total else 0.0,
           "load1": round(os.getloadavg()[0], 2), "uptime_s": round(uptime, 1), "gpu": []}
    if shutil.which("nvidia-smi"):
        rc, out, _ = _run_c(["nvidia-smi", "--query-gpu=index,name,memory.used,memory.total,utilization.gpu",
                             "--format=csv,noheader,nounits"], 3)
        if rc == 0:
            def n(s):
                try:
                    return float(s)
                except ValueError:                     # Spark（GB10 統一記憶體）memory 欄是 [N/A]
                    return None
            for line in out.strip().splitlines():
                c = [x.strip() for x in line.split(",")]
                if len(c) >= 5:
                    res["gpu"].append({"index": int(n(c[0]) or 0), "name": c[1], "mem_used_mb": n(c[2]),
                                       "mem_total_mb": n(c[3]), "util_pct": n(c[4])})
    return res


# ── NETSET：改網卡 IP / MTU（危險 → 預設只驗證；套用後自動回復，要 confirm 才保留）────────────
def _nmcli(*args, timeout=30):
    return _run_c(["nmcli", *args], timeout)


def _nm_error(rc, msg):
    low = (msg or "").lower()
    if rc == 127:
        return "這台沒有 NetworkManager（找不到 nmcli）→ 需由工程師手動設定 IP"
    if any(k in low for k in ("not authorized", "insufficient privileges", "permission denied", "not allowed",
                              "access denied")):
        return ("代理沒有 NetworkManager 權限 → 請工程師安裝 polkit 規則，允許 cfaoi-agent 的帳號修改網路設定"
                "（org.freedesktop.NetworkManager.settings.modify.system、network-control）；代理不會使用 sudo")
    return f"nmcli 失敗（rc={rc}）：{(msg or '').strip()[-300:]}"


def _nm_terse(line):
    return [x.replace("\\:", ":").replace("\\\\", "\\") for x in re.split(r"(?<!\\):", line)]


def _nm_conn_for(iface):
    """iface 上作用中的 NM 連線 → ({name, uuid, type}, "") 或 (None, 錯誤說明)。"""
    rc, out, err = _nmcli("-t", "-f", "NAME,UUID,TYPE,DEVICE", "con", "show", "--active", timeout=10)
    if rc != 0:
        return None, _nm_error(rc, err or out)
    for line in out.splitlines():
        f = _nm_terse(line)
        if len(f) >= 4 and f[3] == iface:
            return {"name": f[0], "uuid": f[1], "type": f[2]}, ""
    return None, f"{iface} 沒有作用中的 NetworkManager 連線設定 → 需由工程師先建立（nmcli con add）"


def _nm_mtu_prop(ctype):
    return {"802-3-ethernet": "802-3-ethernet.mtu", "infiniband": "infiniband.mtu"}.get(ctype, "")


def _nm_snapshot(conn):
    props = ["ipv4.method", "ipv4.addresses"] + ([_nm_mtu_prop(conn["type"])] if _nm_mtu_prop(conn["type"]) else [])
    rc, out, err = _nmcli("-g", ",".join(props), "con", "show", "uuid", conn["uuid"], timeout=10)
    if rc != 0:
        raise RuntimeError(_nm_error(rc, err or out))
    vals = out.split("\n")
    vals += [""] * (len(props) - len(vals))
    snap = {"method": vals[0].strip(), "addresses": ",".join(a.strip() for a in vals[1].split(",") if a.strip())}
    if len(props) > 2:
        snap["mtu"] = vals[2].strip()
    return snap


def _parse_new_ipv4(v, problems):
    lst = [v] if isinstance(v, str) else v
    if not isinstance(lst, list) or not 1 <= len(lst) <= 4:
        problems.append("ipv4 須為 \"a.b.c.d/nn\" 或 1–4 個這樣的字串")
        return []
    out = []
    for c in lst:
        if not isinstance(c, str) or not _CIDR_RE.match(c):
            problems.append(f"ipv4 格式不對（要 a.b.c.d/nn）：{c!r}")
            continue
        try:
            itf = ipaddress.IPv4Interface(c)
        except ValueError:
            problems.append(f"ipv4 不合法：{c}")
            continue
        n = itf.network
        if not 8 <= n.prefixlen <= 30:
            problems.append(f"{c}：遮罩須在 /8–/30")
        elif itf.ip in (n.network_address, n.broadcast_address):
            problems.append(f"{c}：不能用網段位址或廣播位址")
        elif itf.ip.is_loopback or itf.ip.is_multicast or itf.ip.is_unspecified or itf.ip.is_reserved:
            problems.append(f"{c}：不能用這個位址")
        else:
            out.append(str(itf))
    return out


def netset_validate(p, peer):
    """NETSET 的驗證（dry run 直接回傳；apply 前也跑同一份）。"""
    problems, warnings = [], []
    iface = p.get("iface")
    if not isinstance(iface, str) or not _IFNAME_RE.match(iface) or _net_skip(iface) \
            or not os.path.isdir(os.path.join(NET_SYS, iface)):
        raise ValueError(f"沒有這張網卡（或不允許改）：{iface!r}")
    if p.get("ipv4") in (None, "", []) and p.get("mtu") in (None, ""):
        raise ValueError("至少要給 ipv4 或 mtu")
    addrs = _ipv4_addrs()
    cur = addrs.get(iface, [])
    info = _iface_info(iface, cur)
    new = (_parse_new_ipv4(p["ipv4"], problems) or None) if p.get("ipv4") not in (None, "", []) else None
    mtu = p.get("mtu")
    if mtu not in (None, ""):
        if isinstance(mtu, bool) or not isinstance(mtu, int) or not MTU_MIN <= mtu <= MTU_MAX:
            problems.append(f"mtu 須為 {MTU_MIN}–{MTU_MAX} 的整數：{mtu!r}")
            mtu = None
    else:
        mtu = None
    for c in new or []:
        n = ipaddress.ip_interface(c).network
        for other, lst in sorted(addrs.items()):
            if other in (iface, "lo"):
                continue
            for oc in lst:
                try:
                    on = ipaddress.ip_interface(oc).network
                except ValueError:
                    continue
                if n.overlaps(on):
                    problems.append(f"{c} 與 {other}（{oc}）同網段 → 同一台主機兩張網卡不能同網段（會路由亂走）")
    peer_if = _route_iface(peer) if peer else ""
    cut = bool(peer_if) and peer_if == iface
    if cut and p.get("allow_control_iface") is not True:
        problems.append(f"Control（{peer}）就是經 {iface} 連到這台 → 改錯會斷線；確定要改請帶 allow_control_iface=true"
                        "（套用後仍有自動回復保護）")
    removes = [c for c in cur if new is not None and c not in new]
    if removes:
        warnings.append(f"會移除 {iface} 現有位址：{', '.join(removes)}（ipv4 是整組取代，要保留請一併列出）")
    if mtu is not None and info["is_rdma"] and mtu != info["mtu"]:
        warnings.append("RDMA 直連兩端 MTU 必須一致 → 對端主機也要改成同一值")
    if iface == _default_route_iface():
        warnings.append(f"{iface} 是本機預設路由的網卡")
    conn, err = _nm_conn_for(iface)
    if conn is None:
        problems.append(err)
    elif mtu is not None and not _nm_mtu_prop(conn["type"]):
        problems.append(f"連線類型 {conn['type']} 不支援經代理改 MTU")
    return {"iface": iface, "connection": conn["name"] if conn else None,
            "current": {"ipv4": cur, "mtu": info["mtu"]},
            "new": {"ipv4": new if new is not None else cur, "mtu": mtu if mtu is not None else info["mtu"]},
            "removes": removes, "peer": peer, "peer_route_iface": peer_if, "would_cut_control": cut,
            "problems": problems, "warnings": warnings, "ok": not problems, "_conn": conn,
            "_set_ipv4": new, "_set_mtu": mtu}


def _netset_log(msg):
    line = f"{time.strftime('%Y-%m-%d %H:%M:%S')} {msg}"
    print(f"[agent] NETSET {msg}", flush=True)
    try:
        os.makedirs(os.path.dirname(NETSET_LOG), exist_ok=True)
        with open(NETSET_LOG, "a", encoding="utf-8") as f:
            f.write(line + "\n")
    except OSError:
        pass


def _netset_save(st):
    try:
        os.makedirs(os.path.dirname(NETSET_STATE_FILE), exist_ok=True)
        tmp = NETSET_STATE_FILE + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(st, f, ensure_ascii=False)
        os.replace(tmp, NETSET_STATE_FILE)
    except OSError as e:
        _netset_log(f"警告：寫不進未確認狀態檔 {NETSET_STATE_FILE}（{e}）→ 代理重啟時無法自動回復")


def _netset_clear_file():
    try:
        os.remove(NETSET_STATE_FILE)
    except OSError:
        pass


def _restore_method(prev):
    """還原用的 ipv4.method。舊值讀不到（空）時不可退成 auto（DHCP；控制網沒有 DHCP → 主機直接失聯）：
    有舊位址 → manual + 舊位址；連位址都沒有 → disabled（manual 不能沒有位址）。"""
    m = (prev.get("method") or "").strip()
    if m:
        return m
    return "manual" if (prev.get("addresses") or "").strip() else "disabled"


def _netset_restore(st):
    """把連線改回 st["previous"] 並重新啟用；回 (成功, 錯誤說明)。"""
    prev, conn = st["previous"], st["conn"]
    args = ["con", "modify", "uuid", conn["uuid"], "ipv4.method", _restore_method(prev),
            "ipv4.addresses", prev["addresses"]]
    if "mtu" in prev and _nm_mtu_prop(conn["type"]):
        args += [_nm_mtu_prop(conn["type"]), "0" if prev["mtu"] in ("", "auto") else prev["mtu"]]
    rc, out, err = _nmcli(*args)
    if rc != 0:
        return False, _nm_error(rc, err or out)
    rc, out, err = _nmcli("-w", "20", "con", "up", "uuid", conn["uuid"], timeout=30)
    if rc != 0:
        return False, _nm_error(rc, err or out)
    return True, ""


def _netset_finish(event, ok=True, error=""):
    """（持鎖呼叫）結束目前的待確認變更，記錄最後事件。"""
    st = _NS["pending"]
    if _NS["timer"]:
        _NS["timer"].cancel()
    _NS.update(pending=None, timer=None,
               last={"event": event, "iface": st["iface"], "connection": st["conn"]["name"], "ok": ok,
                     "error": error, "time": time.time(), "new": st["new"], "previous": st["previous"]})
    _netset_clear_file()
    _netset_log(f"{event} {st['iface']} ok={ok}{(' ' + error) if error else ''}")


def _netset_auto_rollback(token):
    with _NS_LOCK:
        st = _NS["pending"]
        if not st or st["token"] != token:
            return
        ok, err = _netset_restore(st)
        _netset_finish("auto_rollback", ok, err)


def netset_recover_on_start():
    """代理（重新）啟動：上次有未確認的變更 → 直接回復（倒數計時器隨舊行程消失了）。"""
    try:
        with open(NETSET_STATE_FILE, encoding="utf-8") as f:
            st = json.load(f)
    except (OSError, ValueError):
        return None
    with _NS_LOCK:
        _NS["pending"] = st
        ok, err = _netset_restore(st)
        _netset_finish("restart_rollback", ok, err)
    return ok


def _netset_pending_view():
    st = _NS["pending"]
    if not st:
        return None
    return {"iface": st["iface"], "connection": st["conn"]["name"], "new": st["new"], "previous": st["previous"],
            "peer": st["peer"], "remaining_s": round(max(0.0, st["deadline"] - time.time()), 1)}


def _netset_apply(p, peer):
    if _NS["pending"]:
        v = _netset_pending_view()
        raise RuntimeError(f"上一個網路變更（{v['iface']}）還沒確認，{v['remaining_s']:.0f} 秒後自動回復 → 先確認或回復")
    v = netset_validate(p, peer)
    if v["problems"]:
        raise ValueError("；".join(v["problems"]))
    conn = v["_conn"]
    prev = _nm_snapshot(conn)
    try:
        rb = int(p.get("rollback_s", NETSET_ROLLBACK_S))
    except (TypeError, ValueError):
        rb = NETSET_ROLLBACK_S
    rb = max(NETSET_ROLLBACK_MIN, min(rb, NETSET_ROLLBACK_MAX))
    token = secrets.token_hex(8)
    st = {"token": token, "iface": v["iface"], "conn": conn, "previous": prev, "peer": peer,
          "new": {"ipv4": v["new"]["ipv4"], "mtu": v["new"]["mtu"]}, "deadline": time.time() + rb,
          "rollback_s": rb}
    args = ["con", "modify", "uuid", conn["uuid"]]
    if v["_set_ipv4"] is not None:
        args += ["ipv4.method", "manual", "ipv4.addresses", ",".join(v["_set_ipv4"])]
    if v["_set_mtu"] is not None:
        args += [_nm_mtu_prop(conn["type"]), str(v["_set_mtu"])]
    _netset_save(st)                                   # 先存（改到一半代理死掉 → 重啟時回復）
    _NS["pending"] = st
    rc, out, err = _nmcli(*args)
    if rc != 0:
        _NS.update(pending=None)
        _netset_clear_file()
        e = _nm_error(rc, err or out)
        _netset_log(f"apply {v['iface']} 失敗（未變更）：{e}")
        raise RuntimeError(e)
    rc, out, err = _nmcli("-w", "20", "con", "up", "uuid", conn["uuid"], timeout=30)
    if rc != 0:
        e = _nm_error(rc, err or out)
        ok, err2 = _netset_restore(st)
        _netset_finish("apply_failed_rollback", ok, err2)
        raise RuntimeError(f"套用失敗（{e}）→ " + ("已回復原設定" if ok else f"回復也失敗，請工程師處理：{err2}"))
    st["deadline"] = time.time() + rb                  # 從真正生效起算
    _netset_save(st)
    t = threading.Timer(rb, _netset_auto_rollback, args=(token,))
    t.daemon = True
    _NS["timer"] = t
    t.start()
    _netset_log(f"apply {v['iface']} {st['new']}（原 {prev}）token={token[:4]}… {rb}s 內未確認就回復")
    return {"applied": True, "token": token, "rollback_in_s": rb, "iface": v["iface"],
            "connection": conn["name"], "new": st["new"], "previous": prev,
            "would_cut_control": v["would_cut_control"], "warnings": v["warnings"],
            "note": f"請在 {rb} 秒內（用新位址連線）送 NETSET {{action:\"confirm\", token}}，否則自動回復原設定"}


def cmd_netset(p):
    peer = str(p.pop("_peer", "") or "")               # 由 Handler 填入真正的來源位址（不採用客戶端給的值）
    action = p.get("action", "set")
    _netset_log(f"request from {peer or '?'} {json.dumps({k: v for k, v in p.items() if k != 'token'}, ensure_ascii=False)}")
    with _NS_LOCK:
        if action == "status":
            return {"pending": _netset_pending_view(), "last": _NS["last"]}
        if action == "set":
            if p.get("apply") is True:
                return _netset_apply(p, peer)
            v = netset_validate(p, peer)
            return {"dry_run": True} | {k: x for k, x in v.items() if not k.startswith("_")}
        if action in ("confirm", "rollback"):
            st = _NS["pending"]
            tok = p.get("token")
            if not st:
                last = _NS["last"]
                raise ValueError("沒有待確認的網路變更" + (f"（最後一次：{last['event']} {last['iface']}）" if last else ""))
            if action == "confirm" and tok != st["token"]:
                raise ValueError("token 不符（不是這次變更的 token）")
            if action == "rollback" and tok not in (None, "") and tok != st["token"]:
                raise ValueError("token 不符（不是這次變更的 token）")
            if action == "confirm":
                view = _netset_pending_view()
                _netset_finish("confirmed")
                return {"confirmed": True, "iface": view["iface"], "connection": view["connection"], "new": view["new"]}
            ok, err = _netset_restore(st)
            view = _netset_pending_view()
            _netset_finish("rollback", ok, err)
            if not ok:
                raise RuntimeError(f"回復失敗，請工程師處理：{err}")
            return {"rolled_back": True, "iface": view["iface"], "restored": view["previous"]}
        raise ValueError("action 須為 set / confirm / rollback / status")


# ── VERIFY（驗收「使用者回 OK 是否真的完成」；2026-12-05）─────────────────
#   ⚠ 不全是唯讀：service / cameras / ip_status 唯讀；testall 會起子行程（最長 900 s、寫報告檔、吃 CPU）、
#     golden_replay 會經 RDMA 送圖到測試 instance（產生流量與運算）→ 這兩個只限測試目標。
#     VERIFY 走網路（只靠 ALLOW 擋），不可因為「驗證」就放寬 ALLOW。
#   {"cmd":"VERIFY","params":{"action":"service|cameras|ip_status|testall|golden_replay", ...}}
#   每個 action 回 {"pass": bool, "checks": [{"name", "pass", "detail"}], "evidence": {...}}。
#   參數不足 / 被拒（例：golden_replay 指到正式服務）→ 丟 ValueError → 代理回 ERR（訊息寫明缺什麼 / 為什麼拒絕）。
#   service       unit（預設本機角色的主服務）、port（預設 grab 8100 / ip 8200）、host（預設 127.0.0.1）
#   cameras       expected（必填：[1,2,"CCD05","38-43", {"ccd":7,"mac":"..","ip":".."}]）、row（upper=192.168.5 / lower=192.168.4；
#                 沒給依型號：raL8192 → .5、iPORT → .4）、whitelist（[{mac,cam_id}] 或 {mac: cam_id}；沒給讀 Grab 的 cam_map.json）
#   ip_status     host / port（預設 127.0.0.1:8200）、recipe（預期配方名，選填）、started_at（上次看到的值，選填 → 檢查沒重啟）、
#                 cams（預期在 panel_report 出現的 camId，選填）
#   testall       timeout（預設 900 s）；tools/testall/cfaoi_test_all.py 不存在 → pass=false、「尚未安裝」
#   golden_replay glass、ccds（IP01,IP02）或 cams（1=IP01,…）、dest（測試 instance RDMA host:port）、ip（測試 instance 控制埠
#                 host:port）、instance（測試服務名，例 cfaoi-ip-manual）、baseline（{camId: 缺陷數} 或 json 檔路徑）、tolerance（預設 0）、
#                 slices、wait_s（預設 120）。正式服務（cfaoi-ip-production / VERIFY_PROD_HOSTS / 本機正式服務的埠）一律拒絕。
VERIFY_PROD_HOSTS = [h.strip() for h in os.environ.get("VERIFY_PROD_HOSTS", "192.168.3.1").split(",") if h.strip()]
VERIFY_TEST_TARGETS = [h.strip() for h in os.environ.get("VERIFY_TEST_TARGETS", "").split(",") if h.strip()]
# 正式埠：任何主機上的 8200（IP 控制）/ 18515（RDMA）一律視為正式或 cfaoi-ip-manual，golden_replay 拒絕。
# 下排 spark-03 的正式與測試在同一個位址（192.168.17.1），只能用埠區分；測試 instance 用 8201 / 18516。
_PROD_PORTS_DEFAULT = frozenset({8200, 18515})


def _parse_prod_ports(raw):
    """解析 VERIFY_PROD_PORTS。**只能加、不能減**：結果 = 預設 {8200, 18515} ∪ 設定值。
    設定寫錯（空 / 打錯字）或貼成測試埠（8201,18516）都不會縮小守門（只能更嚴，同三域守門原則）；
    解析不出埠時印警告。要改正式埠號本身須改程式（刻意，不開放用設定縮小保護）。"""
    extra = {int(x) for x in (raw or "").split(",") if x.strip().isdigit()}
    if raw is not None and not extra:
        print(f"[agent] ⚠ VERIFY_PROD_PORTS={raw!r} 解析不出任何埠 → 只用預設 8200,18515", flush=True)
    return set(_PROD_PORTS_DEFAULT) | extra


VERIFY_PROD_PORTS = _parse_prod_ports(os.environ.get("VERIFY_PROD_PORTS"))
VERIFY_DEFAULT_PORT = {"cfaoi-grab": 8100, "cfaoi-ip-production": 8200, "cfaoi-ip-offline": 8200, "cfaoi-ip-manual": 8200}
VERIFY_PROD_UNIT = "cfaoi-ip-production"
TESTALL_PATH = os.path.join(REPO, "tools", "testall", "cfaoi_test_all.py")
_VERIFY_LOCK = threading.Lock()


def _vchk(name, ok, detail=""):
    return {"name": name, "pass": bool(ok), "detail": str(detail)}


def _vres(checks, evidence):
    return {"pass": bool(checks) and all(c["pass"] for c in checks), "checks": checks, "evidence": evidence}


def _tcp_json(host, port, cmd, params=None, timeout=5.0):
    """Grab 8100 / IP 8200 / 代理 8300 同一協定：一行 JSON → 一行 JSON。連不上 / 回應壞 → 丟 OSError / ValueError。"""
    with socket.create_connection((host, int(port)), timeout=timeout) as s:
        s.settimeout(timeout)
        s.sendall((json.dumps({"cmd": cmd, "seq": 1, "params": params or {}}) + "\n").encode())
        buf = b""
        while not buf.endswith(b"\n"):
            b = s.recv(65536)
            if not b:
                break
            buf += b
    if not buf.strip():
        raise ValueError(f"{cmd} 沒有回應內容")
    return json.loads(buf)


def _port_open(host, port, timeout=2.0):
    try:
        with socket.create_connection((host, int(port)), timeout=timeout):
            return True
    except OSError:
        return False


def _hostport(s, what):
    host, _, port = str(s or "").strip().rpartition(":")
    if not host or not port.isdigit() or not 1 <= int(port) <= 65535:
        raise ValueError(f"{what} 須為 host:port（收到「{s}」）")
    return host, int(port)


def verify_service(p):
    default_unit = {"grab": "cfaoi-grab", "ip": VERIFY_PROD_UNIT}.get(ROLE, "")
    unit = p.get("unit") or default_unit
    if unit not in UNITS:
        raise ValueError(f"不認得的服務：{unit}（本機：{', '.join(UNITS) or '無'}）")
    host = p.get("host", "127.0.0.1")
    port = int(p.get("port") or VERIFY_DEFAULT_PORT.get(unit, 0) or 0)
    if not port:
        raise ValueError(f"{unit} 沒有預設埠，請帶 port")
    info = service_info(unit)
    checks = [_vchk("服務 active", info["active"] == "active",
                    f'{unit}：{info["active"]}/{info["sub"]}（重啟 {info["restarts"]} 次，since {info["since"]}）')]
    listening = _port_open(host, port)
    checks.append(_vchk(f"埠 {port} 在聽", listening, f"{host}:{port} {'可連線' if listening else '連不上'}"))
    health = None
    if listening:
        try:
            health = _tcp_json(host, port, "CHECK_HEALTH", timeout=float(p.get("timeout", 5)))
            ok = health.get("status") == "OK"
            checks.append(_vchk("CHECK_HEALTH 正常", ok, json.dumps(health, ensure_ascii=False)[:200]))
        except (OSError, ValueError) as e:
            checks.append(_vchk("CHECK_HEALTH 正常", False, f"{e.__class__.__name__}: {e}"))
    else:
        checks.append(_vchk("CHECK_HEALTH 正常", False, "埠沒在聽，略過"))
    return _vres(checks, {"unit": unit, "service": info, "host": host, "port": port, "health": health})


def _parse_expected(v):
    """[1, "CCD05", "38-43", {"ccd": 7, "mac": "..", "ip": ".."}] → {n: {"mac":..,"ip":..}}。"""
    if v in (None, "", []):
        raise ValueError("cameras 需要 expected（預期相機清單，例 [1,2,3] 或 \"1-37\"）")
    items = v if isinstance(v, list) else str(v).split(",")
    out = {}
    cl = _camlayout()
    for it in items:
        if isinstance(it, dict):
            n = it.get("ccd", it.get("cam_id"))
            if n is None and it.get("name"):
                n = cl.resolve(it["name"])[0] or None
            elif isinstance(n, str) and not n.upper().replace("CCD", "").isdigit():
                n = cl.resolve(n)[0] or None          # "M4_6" → 20
            n = int(str(n).upper().replace("CCD", "")) if n is not None else None
            if not n:
                raise ValueError(f"expected 條目缺 ccd：{it}")
            out[n] = {"mac": it.get("mac", ""), "ip": it.get("ip", "")}
            continue
        if cl.resolve(str(it))[1] == "module":        # 相機名稱（M4_6）
            out[cl.resolve(str(it))[0]] = {}
            continue
        s = str(it).strip().upper().replace("CCD", "")
        m = re.fullmatch(r"(\d{1,2})\s*-\s*(\d{1,2})", s)
        if m:
            for n in range(int(m.group(1)), int(m.group(2)) + 1):
                out[n] = {}
        elif s.isdigit() and int(s) > 0:
            out[int(s)] = {}
        else:
            raise ValueError(f"expected 看不懂：{it}")
    return out


def _norm_mac(m):
    return re.sub(r"[^0-9a-f]", "", str(m or "").lower())


def _grab_cam_map_path():
    """產線 Grab 的 --cam-map（沒帶 → <repo>/grab/cam_map.json，與 grab/src/main.cpp 預設相同）。"""
    pid = service_info("cfaoi-grab")["pid"] if "cfaoi-grab" in UNITS else 0
    if pid:
        try:
            with open(f"/proc/{pid}/cmdline", "rb") as f:
                args = [a.decode("utf-8", "replace") for a in f.read().split(b"\0")]
            for i, a in enumerate(args):
                if a == "--cam-map" and i + 1 < len(args):
                    return os.path.expanduser(args[i + 1])
        except OSError:
            pass
    return os.path.join(REPO, "grab", "cam_map.json")


def _wl_entries(entries):
    """cam_map 條目 → {鍵: cam_id}。鍵 = 正規化 MAC，或 "name:<相機名字>"（V.Grab.2026.12.02 名稱對照條目）。"""
    out = {}
    for e in entries:
        if not isinstance(e, dict) or e.get("cam_id") is None:
            continue
        if e.get("mac"):
            out[_norm_mac(e["mac"])] = int(e["cam_id"])
        if e.get("user_id"):
            out["name:" + str(e["user_id"]).strip().upper()] = int(e["cam_id"])
    return out


def _wl_lookup(wl, d):
    """這台相機 Grab 會當成哪個 cam_id（與 grab CamManager::resolve 同順序）：
    名字本身是 CCDnn → 直接取號；否則名稱對照（user_id）；再否則 MAC 綁定。"""
    if d.get("name_kind") == "ccd" or (d.get("name_kind") is None and re.fullmatch(r"CCD\d{2}", str(d.get("user_id") or ""))):
        # MAC 條目對到別的編號 = cam_map 寫錯（Grab 以名字為準，但對照檔不一致要指出來）
        by_mac = wl.get(_norm_mac(d.get("mac")))
        return by_mac if by_mac is not None and by_mac != d.get("ccd") else d.get("ccd")
    got = wl.get("name:" + str(d.get("user_id") or "").strip().upper()) if d.get("user_id") else None
    return got if got is not None else wl.get(_norm_mac(d.get("mac")))


def _load_whitelist(p):
    """回 ({mac 或 name:名字: cam_id}, 來源說明)；找不到 → (None, 說明)。"""
    wl = p.get("whitelist")
    if isinstance(wl, dict):
        return {_norm_mac(k): int(v) for k, v in wl.items()}, "參數 whitelist"
    if isinstance(wl, list):
        return _wl_entries(wl), "參數 whitelist"
    path = p.get("cam_map") or _grab_cam_map_path()
    if not os.path.isfile(path):
        return None, f"找不到 {path}"
    with open(path, encoding="utf-8") as f:
        j = json.load(f)
    return _wl_entries(j.get("cameras", [])), path


def verify_cameras(p):
    if ROLE != "grab":
        raise ValueError("cameras 在 Grab 主機上驗（相機網卡在 Grab）")
    expected = _parse_expected(p.get("expected"))
    row = p.get("row")
    if row not in (None, "", "upper", "lower"):
        raise ValueError("row 須為 upper / lower")
    if not _CAMNET_LOCK.acquire(timeout=20):
        raise RuntimeError("另一個相機設定正在執行，請稍候")
    try:
        cn = _camnet()
        disc = cn.discover()
    finally:
        _CAMNET_LOCK.release()
    prov = _provision()
    devs = disc.get("devices", [])
    grab_active = service_info("cfaoi-grab")["active"] == "active" if "cfaoi-grab" in UNITS else False
    by_ccd = {}
    for d in devs:
        by_ccd.setdefault(d.get("ccd") or 0, []).append(d)
    checks = []
    missing = sorted(n for n in expected if n not in by_ccd)
    checks.append(_vchk(f"預期 {len(expected)} 台都掃到", not missing,
                        "缺 " + "、".join(f"CCD{n:02d}" for n in missing) if missing else f"掃到 {len(devs)} 台"))
    dup = sorted(n for n, ds in by_ccd.items() if n and len(ds) > 1)
    checks.append(_vchk("名稱 CCDnn 不重複", not dup, "重複：" + "、".join(
        f"CCD{n:02d}（{', '.join(x['mac'] for x in by_ccd[n])}）" for n in dup) if dup else "OK"))
    unnamed = [d for d in devs if not d.get("ccd")]
    bad_ip, unreach, busy, mac_mis = [], [], [], []
    for n in sorted(expected):
        for d in by_ccd.get(n, [])[:1]:
            want = expected[n].get("ip") or ""
            if not want:
                if row:
                    want = f"192.168.{5 if row == 'upper' else 4}.{n}"
                else:
                    try:
                        want = prov.default_ip(d.get("kind", ""), n)
                    except ValueError:
                        want = "?"
            if d.get("ip") != want:
                bad_ip.append(f"CCD{n:02d} {d.get('ip')}（應 {want}）")
            if d.get("reachable") is False:
                unreach.append(f"CCD{n:02d} {d.get('ip')}（網卡 {d.get('iface')} 沒有同網段位址）")
            if d.get("busy") and not grab_active:
                busy.append(f"CCD{n:02d}")
            if expected[n].get("mac") and _norm_mac(expected[n]["mac"]) != _norm_mac(d.get("mac")):
                mac_mis.append(f"CCD{n:02d} 是 {d.get('mac')}（應 {expected[n]['mac']}）")
    checks.append(_vchk("IP 符合規則", not bad_ip, "；".join(bad_ip) or "OK"))
    checks.append(_vchk("IP 可達（Grab 網卡有同網段）", not unreach, "；".join(unreach) or "OK"))
    checks.append(_vchk("沒被其他程式占用", not busy,
                        ("被占用：" + "、".join(busy)) if busy else
                        ("Grab 取像程式在跑（相機被它開著屬正常，不判）" if grab_active else "OK")))
    if mac_mis:
        checks.append(_vchk("MAC 與預期相同", False, "；".join(mac_mis)))
    wl, wl_src = _load_whitelist(p)
    if wl is None:
        checks.append(_vchk("白名單（cam_map）", False, f"{wl_src}（裝機設定 ② 套用後 Grab 才只開自己那排）"))
    else:
        wl_bad = []
        for n in sorted(expected):
            d = (by_ccd.get(n) or [None])[0]
            if d is None:
                continue
            got = _wl_lookup(wl, d)
            if got != n:
                wl_bad.append(f"CCD{n:02d}（{d.get('mac')}）白名單 {'沒有' if got is None else f'對到 {got}'}")
        extra = sorted(v for v in wl.values() if v not in expected)
        if extra:
            wl_bad.append("白名單多了預期外的 cam_id：" + "、".join(map(str, extra)))
        checks.append(_vchk("白名單（cam_map）與預期一致", not wl_bad, "；".join(wl_bad) or f"OK（{wl_src}）"))
    others = sorted(n for n in by_ccd if n and n not in expected)
    return _vres(checks, {"host": disc.get("host", socket.gethostname()), "grab_active": grab_active,
                          "found": len(devs), "expected": sorted(expected), "missing": missing,
                          "unnamed": [{"mac": d.get("mac"), "ip": d.get("ip"), "model": d.get("model")} for d in unnamed],
                          "other_ccds_seen": others, "whitelist_source": wl_src,
                          "devices": [{k: d.get(k) for k in ("ccd", "user_id", "name_kind", "mac", "ip", "model", "kind",
                                                             "iface", "busy", "reachable")}
                                      for d in devs]})


def _provision():
    """tools/cam_align/provision.py（IP 規則 default_ip，與 camnet / Control 裝機設定同一份）。"""
    import importlib
    import sys as _sys
    d = os.path.join(REPO, "tools", "cam_align")
    if d not in _sys.path:
        _sys.path.insert(0, d)
    return importlib.import_module("provision")


def _camlayout():
    """tools/cam_align/camlayout.py（相機名字 M4_6 ↔ Camera 20；讀 shared/camera_layout.json）。"""
    _provision()                       # 同一個資料夾已加進 sys.path
    import importlib
    return importlib.import_module("camlayout")


def verify_ip_status(p):
    host = p.get("host", "127.0.0.1")
    port = int(p.get("port", 8200))
    try:
        r = _tcp_json(host, port, "GET_STATUS", timeout=float(p.get("timeout", 5)))
    except (OSError, ValueError) as e:
        return _vres([_vchk("GET_STATUS 回應", False, f"{host}:{port} {e.__class__.__name__}: {e}")],
                     {"host": host, "port": port})
    data = r.get("data") if isinstance(r.get("data"), dict) else {}
    checks = [_vchk("GET_STATUS 回應", r.get("status") == "OK", r.get("error", "OK"))]
    checks.append(_vchk("配方已載入（recipe_loaded）", data.get("recipe_loaded") is True,
                        f"recipe_loaded={data.get('recipe_loaded')} recipe={data.get('recipe', '')}"))
    if p.get("recipe"):
        checks.append(_vchk("配方名稱正確", data.get("recipe") == p["recipe"],
                            f"現在 {data.get('recipe')!r}，預期 {p['recipe']!r}"))
    sa = data.get("started_at")
    now = time.time()
    sa_ok = isinstance(sa, (int, float)) and 0 < sa <= now + 60
    checks.append(_vchk("started_at 合理", sa_ok,
                        f"started_at={sa}（{time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(sa)) if sa_ok else '缺 / 不合理'}）"))
    if p.get("started_at") is not None and sa_ok:
        checks.append(_vchk("期間沒有重啟", int(sa) == int(p["started_at"]),
                            f"現在 {sa}，上次 {p['started_at']}" + ("" if int(sa) == int(p["started_at"]) else " → 重啟過（配方回預設，Control 會重送）")))
    pr = data.get("panel_report")
    bad = []
    if pr is None:
        checks.append(_vchk("panel_report 合理", False, "沒有 panel_report 欄（IP 版本太舊或不是 rdma-process）"))
    else:
        for cam, rep in pr.items():
            try:
                tot, rec = int(rep.get("total_slice", 0)), int(rep.get("received", 0))
                last, lost = int(rep.get("last_slice", -1)), int(rep.get("lost_frames", 0))
                fs = int(rep.get("flood_skipped", 0))
            except (TypeError, ValueError, AttributeError):
                bad.append(f"cam{cam} 欄位型別錯")
                continue
            if tot < 0 or rec < 0 or lost < 0 or fs < 0:
                bad.append(f"cam{cam} 有負值")
            if tot and rec > tot:
                bad.append(f"cam{cam} received {rec} > total_slice {tot}")
            if tot and last >= tot:
                bad.append(f"cam{cam} last_slice {last} ≥ total_slice {tot}")
            if fs > rec:
                bad.append(f"cam{cam} flood_skipped {fs} > received {rec}")
        want = [str(c) for c in (p.get("cams") or [])]
        miss = [c for c in want if c not in pr]
        if miss:
            bad.append("panel_report 沒有 cam " + "、".join(miss))
        incomplete = [f"cam{c}（{v.get('received')}/{v.get('total_slice')}，遺失 {v.get('lost_frames')}）"
                      for c, v in pr.items() if isinstance(v, dict) and
                      (int(v.get("lost_frames", 0) or 0) > 0 or int(v.get("received", 0) or 0) < int(v.get("total_slice", 0) or 0))]
        checks.append(_vchk("panel_report 合理", not bad, "；".join(bad) or f"{len(pr)} 台" +
                            (f"（本片未收齊：{'、'.join(incomplete)}）" if incomplete else "")))
    ev = {"host": host, "port": port, "mode": data.get("mode"), "recipe": data.get("recipe"),
          "recipe_loaded": data.get("recipe_loaded"), "started_at": sa, "processed": data.get("processed"),
          "panel_report": pr, "cam_align": data.get("cam_align")}
    return _vres(checks, ev)


def verify_testall(p):
    path = p.get("_path") or TESTALL_PATH
    if not os.path.isfile(path):
        return _vres([_vchk("cfaoi_test_all.py 已安裝", False, f"尚未安裝（{path} 不存在）")],
                     {"installed": False, "path": path})
    os.makedirs(os.path.join(OUTPUT_DIR, "verify"), exist_ok=True)
    rep = os.path.join(OUTPUT_DIR, "verify", f"testall_{time.strftime('%Y%m%d_%H%M%S')}_{secrets.token_hex(3)}.md")
    rc, out, err = run(["python3", path, "--quick", "--out", rep], int(p.get("timeout", 900)))
    summary, failed = None, []
    j = None
    try:
        with open(rep[:-3] + ".json", encoding="utf-8") as f:
            j = json.load(f)
    except (OSError, ValueError):
        for line in reversed((out or "").strip().splitlines()):     # 沒有報告檔 → 試最後一行 JSON
            try:
                j = json.loads(line)
                break
            except ValueError:
                continue
    if isinstance(j, dict):
        summary = j.get("totals", j)
        failed = [r.get("name") or r.get("id") for r in (j.get("results") or [])
                  if isinstance(r, dict) and str(r.get("status", r.get("result", ""))).upper() == "FAIL"][:20]
    detail = f"rc={rc}" + (f"；結果 {json.dumps(summary, ensure_ascii=False)}" if isinstance(summary, dict) else "")
    if failed:
        detail += "；失敗：" + "、".join(map(str, failed))
    elif rc:
        detail += f"：{(err or out).strip()[-300:]}"
    checks = [_vchk("cfaoi_test_all.py 已安裝", True, path), _vchk("--quick 全部通過", rc == 0, detail)]
    return _vres(checks, {"installed": True, "path": path, "rc": rc, "summary": summary, "failed": failed,
                          "report": rep if os.path.exists(rep) else None,
                          "tail": (out or "").strip().splitlines()[-20:], "stderr_tail": (err or "").strip()[-500:]})


def _production_ports():
    """本機正式服務在用的 (控制埠, RDMA 埠)；沒在跑 → 預設值（仍視為正式埠）。"""
    ctrl, rdma = 8200, 18515
    if VERIFY_PROD_UNIT in UNITS:
        pid = service_info(VERIFY_PROD_UNIT)["pid"]
        if pid:
            try:
                with open(f"/proc/{pid}/cmdline", "rb") as f:
                    args = [a.decode("utf-8", "replace") for a in f.read().split(b"\0")]
                for i, a in enumerate(args[:-1]):
                    if a == "--control-port":
                        ctrl = int(args[i + 1])
                    elif a == "--rdma-port":
                        rdma = int(args[i + 1])
            except (OSError, ValueError):
                pass
            return ctrl, rdma, True
    return ctrl, rdma, False


def _local_host(h):
    if h in ("127.0.0.1", "localhost", "::1", socket.gethostname()):
        return True
    try:
        return any(h == a for _n, a, _p in _ipv4_addrs())
    except Exception:  # noqa: BLE001
        return False


def _refuse_production(inst, dest, ip):
    """測試 instance 守門：任何一條像正式服務就丟 ValueError（不送任何圖）。"""
    if "production" in inst or inst == VERIFY_PROD_UNIT:
        raise ValueError(f"拒絕：{inst} 是正式服務，golden_replay 只能對測試 instance（例 cfaoi-ip-prof，8201 / 18516）")
    if "manual" in inst:
        raise ValueError(f"拒絕：{inst} 是現場在用的服務（cfaoi-ip-manual 不可碰），golden_replay 只能對測試 instance")
    for (h, prt), what in ((dest, "dest"), (ip, "ip")):
        if prt in VERIFY_PROD_PORTS:
            raise ValueError(f"拒絕：{what} {h}:{prt} 是正式埠（VERIFY_PROD_PORTS；測試 instance 用 8201 / 18516）")
        if h in VERIFY_PROD_HOSTS:
            raise ValueError(f"拒絕：{what} {h} 是正式 Spark（VERIFY_PROD_HOSTS）")
        if VERIFY_TEST_TARGETS and h not in VERIFY_TEST_TARGETS:
            raise ValueError(f"拒絕：{what} {h} 不在測試目標清單 VERIFY_TEST_TARGETS（{', '.join(VERIFY_TEST_TARGETS)}）")
    ctrl, rdma, running = _production_ports()
    if running:
        if _local_host(ip[0]) and ip[1] == ctrl:
            raise ValueError(f"拒絕：{ip[0]}:{ip[1]} 是本機正式服務 {VERIFY_PROD_UNIT} 的控制埠")
        if _local_host(dest[0]) and dest[1] == rdma:
            raise ValueError(f"拒絕：{dest[0]}:{dest[1]} 是本機正式服務 {VERIFY_PROD_UNIT} 的 RDMA 埠")


def _load_baseline(b):
    if isinstance(b, str):
        path = os.path.expanduser(b)
        if not os.path.isfile(path):
            raise ValueError(f"baseline 檔不存在：{path}")
        with open(path, encoding="utf-8") as f:
            b = json.load(f)
        b = b.get("per_cam", b) if isinstance(b, dict) else b
    if not isinstance(b, dict) or not b:
        raise ValueError("golden_replay 需要 baseline（{camId: 缺陷數} 或 json 檔路徑）")
    out = {}
    for k, v in b.items():
        m = re.search(r"(\d+)", str(k))
        if not m:
            raise ValueError(f"baseline 鍵看不出 camId：{k}")
        out[int(m.group(1))] = int(v)
    return out


def _folder_cam(name):
    m = re.search(r"(?:CCD|IP)0*(\d{1,3})(?!\d)", str(name), re.I)
    return int(m.group(1)) if m else None


def _replay_run(args, timeout):
    """跑重播腳本（測試時替換）。回 (rc, stdout, stderr)。"""
    return run(args, timeout)


def verify_golden_replay(p):
    need = [k for k in ("glass", "dest", "ip", "instance", "baseline") if not p.get(k)]
    if not (p.get("ccds") or p.get("cams")):
        need.append("ccds 或 cams")
    if need:
        raise ValueError("golden_replay 參數不足：缺 " + "、".join(need) +
                         "（範例 {glass, ccds:'IP01,IP02', dest:'192.168.17.1:18516', ip:'192.168.17.1:8201', "
                         "instance:'cfaoi-ip-prof', baseline:{1:12,2:7}}）")
    inst = str(p["instance"]).strip()
    dest = _hostport(p["dest"], "dest")
    ip = _hostport(p["ip"], "ip")
    _refuse_production(inst, dest, ip)
    glass = os.path.realpath(os.path.expanduser(p["glass"]))
    if not os.path.isdir(glass):
        raise ValueError(f"glass 資料夾不存在：{glass}")
    base = _load_baseline(p["baseline"])
    tol = int(p.get("tolerance", 0))
    tool = os.path.join(AT_REPO, "tools", "autotune", "replay_glass.py")
    if not os.path.isfile(tool):
        raise ValueError(f"找不到 {tool}")
    if not _VERIFY_LOCK.acquire(blocking=False):
        raise RuntimeError("另一個 golden_replay 正在執行")
    try:
        checks = []
        try:
            st = _tcp_json(ip[0], ip[1], "GET_STATUS", timeout=5)
            sd = st.get("data") or {}
            ok = st.get("status") == "OK" and sd.get("mode", "rdma-process") == "rdma-process"
            checks.append(_vchk("測試 instance 在線（rdma-process）", ok, f"mode={sd.get('mode')} recipe={sd.get('recipe')}"))
        except (OSError, ValueError) as e:
            return _vres([_vchk("測試 instance 在線（rdma-process）", False, f"{ip[0]}:{ip[1]} {e}")],
                         {"instance": inst, "ip": f"{ip[0]}:{ip[1]}"})
        if not checks[-1]["pass"]:
            return _vres(checks, {"instance": inst, "status": sd})
        before = {f.get("folder_name") for f in (_tcp_json(ip[0], ip[1], "LIST_DEFECT_FOLDERS", timeout=15).get("folders") or [])}
        panel = int(p.get("panel") or secrets.randbits(32) or 1)
        args = [AT_PY, tool, "--glass", glass, "--dest", f"{dest[0]}:{dest[1]}", "--panel", f"0x{panel:08X}"]
        args += ["--cams", str(p["cams"])] if p.get("cams") else ["--ccds", str(p["ccds"])]
        if p.get("slices"):
            args += ["--slices", str(int(p["slices"]))]
        t0 = time.time()
        rc, out, err = _replay_run(args, int(p.get("timeout", 600)))
        checks.append(_vchk("重播送完", rc == 0, f"rc={rc} " + ((err or out).strip()[-200:] if rc else (out or "").strip()[-120:])))
        got, folders, stable = {}, [], 0
        deadline = time.time() + float(p.get("wait_s", 120))
        last_n = -1
        while time.time() < deadline:
            r = _tcp_json(ip[0], ip[1], "LIST_DEFECT_FOLDERS", {"panel_hash": panel}, timeout=15)
            folders = [f for f in (r.get("folders") or []) if r.get("panel_filtered") or f.get("folder_name") not in before]
            if not r.get("panel_filtered"):
                r2 = _tcp_json(ip[0], ip[1], "LIST_DEFECT_FOLDERS", timeout=15)
                folders = [f for f in (r2.get("folders") or []) if f.get("folder_name") not in before]
            stable = stable + 1 if len(folders) == last_n and folders else 0
            last_n = len(folders)
            if stable >= int(p.get("stable_polls", 2)):
                break
            time.sleep(float(p.get("poll_s", 2)))
        for f in folders:
            c = _folder_cam(f.get("folder_name"))
            if c is not None:
                got[c] = got.get(c, 0) + max(0, int(f.get("defect_count", 0) or 0))
        checks.append(_vchk("收到結果", bool(folders), f"{len(folders)} 個結果夾（panel 0x{panel:08X}）"))
        diffs = []
        for cam in sorted(base):
            g = got.get(cam)
            ok = g is not None and abs(g - base[cam]) <= tol
            checks.append(_vchk(f"CCD{cam:02d} 缺陷數與基準相同", ok,
                                f"{'沒有結果' if g is None else g} vs 基準 {base[cam]}（容許 ±{tol}）"))
            if not ok:
                diffs.append(cam)
        return _vres(checks, {"instance": inst, "dest": f"{dest[0]}:{dest[1]}", "ip": f"{ip[0]}:{ip[1]}",
                              "panel": f"0x{panel:08X}", "per_cam": {str(k): v for k, v in sorted(got.items())},
                              "baseline": {str(k): v for k, v in sorted(base.items())}, "diff_cams": diffs,
                              "folders": len(folders), "sec": round(time.time() - t0, 1), "replay_rc": rc})
    finally:
        _VERIFY_LOCK.release()


VERIFY_ACTIONS = {"service": verify_service, "cameras": verify_cameras, "ip_status": verify_ip_status,
                  "testall": verify_testall, "golden_replay": verify_golden_replay}


def cmd_verify(p):
    action = p.get("action", "")
    if action not in VERIFY_ACTIONS:
        raise ValueError(f"action 須為 {' / '.join(VERIFY_ACTIONS)}")
    r = VERIFY_ACTIONS[action](p)
    r["action"] = action
    r["host"] = socket.gethostname()
    r["at"] = time.strftime("%Y-%m-%dT%H:%M:%S")
    return r


COMMANDS = {
    "CHECK_HEALTH": lambda p: {"role": ROLE},
    "VERIFY": cmd_verify,
    "NETINFO": cmd_netinfo,
    "NETTEST": cmd_nettest,
    "RESOURCE": cmd_resource,
    "NETSET": cmd_netset,
    "AUTOTUNE": cmd_autotune,
    "STATUS": lambda p: status(),
    "HEALTH": cmd_health,
    "SERVICE": cmd_service,
    "LOGS": cmd_logs,
    "DIAG": cmd_diag,
    "POWER": cmd_power,
    "LOOP": cmd_loop,
    "TRIAGE": cmd_triage,
    "CAMNET": cmd_camnet,
    "PLANT": cmd_plant,
    "ROUTES": cmd_routes,
}

# 備份還原 / 換版（Control「系統設定 → 備份還原」；2026-12-09，cfaoi_maint.py）
import types as _types                                           # noqa: E402
import cfaoi_maint as M                                          # noqa: E402  （與 cfaoi_health 同資料夾，已在 sys.path）
M.init(_types.SimpleNamespace(run=run, ROLE=ROLE, REPO=REPO, OUTPUT_DIR=OUTPUT_DIR, UNITS=UNITS, RELEASE=RELEASE,
                              unit_is_user=unit_is_user, user_systemctl=_user_systemctl, service_info=service_info))
COMMANDS["MAINT"] = M.cmd_maint
import cfaoi_images as IMG                                       # noqa: E402  （原圖空間 / 縮圖；Control「取像與看圖」，2026-12-29）
COMMANDS["IMAGES"] = lambda p: IMG.command(p, OUTPUT_DIR, ROLE)
BIG_CMDS = (b"LOOP", b"MAINT")                                   # 可以超過 64 KB 的命令（圖片 / 上傳分段）


def _log_params(cmd, params):
    """journal 用的參數摘要：LOOP chat / ocr 不印內容（問答全文、圖片 base64 可達數 MB）。"""
    if cmd == "LOOP" and isinstance(params, dict) and params.get("action") in ("chat", "ocr"):
        a = params.get("action")
        n = len(params.get("messages") or []) if a == "chat" else len(params.get("image") or "")
        return json.dumps({"action": a, ("messages" if a == "chat" else "image_b64_len"): n})
    return json.dumps(params, ensure_ascii=False)


class Handler(socketserver.StreamRequestHandler):
    def handle(self):
        peer = ipaddress.ip_address(self.client_address[0])
        if not any(peer in n for n in ALLOW):
            print(f"[agent] 拒絕來源 {peer}（不在 ALLOW）", flush=True)
            return
        while True:
            line = self.rfile.readline(SMALL_LINE + 1)
            if not line:
                return
            if len(line) > SMALL_LINE and not line.endswith(b"\n"):
                # 只有 LOOP（chat / ocr 帶長文字或圖片）可以超過 64 KB，其餘命令過長直接拒絕
                if re.search(rb'"cmd"\s*:\s*"(LOOP|MAINT)"', line[:4096]):
                    line += self.rfile.readline(MAX_LINE + 1 - len(line))
                else:
                    self._send({"seq": 0, "status": "ERR", "error": "命令過長"})
                    return
            if len(line) > MAX_LINE:
                self._send({"seq": 0, "status": "ERR", "error": "命令過長"})
                return
            seq = 0
            try:
                req = json.loads(line)
                seq = req.get("seq", 0)
                cmd = req.get("cmd", "")
                if len(line) > SMALL_LINE + 1 and not (cmd == "LOOP" or (cmd == "MAINT" and (req.get("params") or {})
                                                                         .get("action") == "put_chunk")):    # 重複鍵等手法騙過前面的 regex → 解析後再確認（覆核 D）
                    raise ValueError("命令過長")
                if cmd not in COMMANDS:
                    raise ValueError(f"不支援的命令：{cmd}")
                params = req.get("params") or {}
                if (cmd == "MAINT" and isinstance(params, dict) and params.get("action") not in MAINT_READONLY
                        and not any(peer in n for n in MAINT_ALLOW)):
                    raise ValueError(f"MAINT {params.get('action')} 只接受 Control（MAINT_ALLOW），來源 {peer} 不行")
                if cmd == "NETSET" and isinstance(params, dict):
                    params["_peer"] = str(peer)        # 判斷「會不會切斷 Control」用；一律以真正來源覆蓋
                data = COMMANDS[cmd](params)
                quiet = cmd == "MAINT" and params.get("action") in ("fetch", "put_chunk", "update_status", "info")
                if cmd not in ("CHECK_HEALTH", "STATUS", "HEALTH") and not quiet:
                    print(f"[agent] {peer} {cmd} {_log_params(cmd, req.get('params') or {})} → OK", flush=True)
                self._send({"seq": seq, "status": "OK", "data": data})
            except Exception as e:  # noqa: BLE001 — 任何錯誤都回 ERR，不讓代理死掉
                print(f"[agent] {peer} → ERR {e}", flush=True)
                self._send({"seq": seq, "status": "ERR", "error": str(e)})

    def _send(self, obj):
        self.wfile.write((json.dumps(obj, ensure_ascii=False) + "\n").encode("utf-8"))
        self.wfile.flush()


class Server(socketserver.ThreadingTCPServer):
    allow_reuse_address = True
    daemon_threads = True


def main():
    if LOOP_ENABLED and LOOP_PROXY_LISTEN:
        threading.Thread(target=loop_proxy, daemon=True).start()
    threading.Thread(target=netset_recover_on_start, daemon=True).start()   # 上次未確認的網路變更 → 回復
    threading.Thread(target=_health_loop, args=(health_sample_host, HEALTH_INTERVAL_S), daemon=True).start()
    if SWITCH_CONSOLE:
        threading.Thread(target=_health_loop, args=(health_sample_switch, SWITCH_INTERVAL_S), daemon=True).start()
    with Server(("0.0.0.0", PORT), Handler) as srv:
        print(f"[agent] CF-AOI 節點代理 v{VERSION}  role={ROLE}  port={PORT}  "
              f"units={','.join(UNITS)}  allow={','.join(map(str, ALLOW))}"
              f"{f'  機況助手={LOOP_UNIT}/{LOOP_MODEL}' if LOOP_ENABLED else ''}", flush=True)
        srv.serve_forever()


if __name__ == "__main__":
    main()
