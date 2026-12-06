#!/usr/bin/env python3
"""離線測試 cfaoi_agent 的小助手問答 / 截圖辨識（LOOP chat / ocr）：不需 Spark / LoopEngineering / tesseract。

假的 Loop HTTP server（/api/chat）+ PATH 裡假的 tesseract，真的啟動代理行程，經 TCP 送 LOOP chat / ocr，驗：
  chat：轉送 POST /api/chat（messages、knowledge 預設 true、thinking false、max_tokens 3000、Bearer token）、
        回 answer + sources（只留檔名字串）、LOOP_CHAT_URL 覆寫（預設 = LOOP_URL）、參數上限（20 則 / 8000 字）、
        Loop 回錯誤 / 連不上 → ERR 帶原因、未設定機況助手 → 拒絕。
  ocr：png / jpg 才收、5 MB 上限、base64 不合法、tesseract 參數（chi_tra+eng）、沒有 tesseract → 「請打字描述」、
        ocr 不需要 Loop（LOOP_ENABLED=0 也可以）、log 不印圖片內容。
跑法：python3 tools/node_agent/test_agent_chat.py    預期「全數通過」、exit 0
"""
import base64
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HERE = os.path.dirname(os.path.abspath(__file__))
TMP = tempfile.mkdtemp(prefix="agent_chat_test_")
FAIL = []


def check(name, cond, detail=""):
    print(f"  {'PASS' if cond else 'FAIL'}  {name}{('  — ' + str(detail)) if detail and not cond else ''}")
    if not cond:
        FAIL.append(name)


def fake_loop(tag):
    st = {"bodies": [], "auth": [], "mode": "ok", "tag": tag}

    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def _send(self, code, obj):
            b = json.dumps(obj).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(b)))
            self.end_headers()
            self.wfile.write(b)

        def do_GET(self):
            self._send(200, {"paused": False})

        def do_POST(self):
            n = int(self.headers.get("Content-Length") or 0)
            body = json.loads(self.rfile.read(n) or b"{}")
            if self.path != "/api/chat":
                return self._send(404, {"error": "nf"})
            st["bodies"].append(body)
            st["auth"].append(self.headers.get("Authorization"))
            if st["mode"] == "err":
                return self._send(503, {"error": "model not loaded"})
            if st["mode"] == "alt":
                return self._send(200, {"message": {"role": "assistant", "content": "  另一種格式  "},
                                        "citations": [{"path": "kb/net.md"}, {"title": "x"}, 5]})
            return self._send(200, {"answer": f"{st['tag']}：Control 網卡沒設好",
                                    "sources": ["network_kb.md", {"file": "cfaoi_triage.py"}, "network_kb.md"]})

    srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, st


main_srv, MAIN = fake_loop("主")
chat_srv, CHAT = fake_loop("副本")

bindir = os.path.join(TMP, "bin")
os.makedirs(bindir)
tess_args = os.path.join(TMP, "tess_args")
with open(os.path.join(bindir, "tesseract"), "w") as f:
    f.write(f"""#!/bin/bash
echo "$*" > {tess_args}
echo "OMP=$OMP_THREAD_LIMIT ARENA=$MALLOC_ARENA_MAX" > {tess_args}.env
if [ -f {TMP}/tess_nolang ]; then echo "Error opening data file chi_tra.traineddata" >&2; echo "Failed loading language 'chi_tra'" >&2; exit 1; fi
echo "IP 169.254.12.7"
echo "連線逾時"
""")
os.chmod(os.path.join(bindir, "tesseract"), 0o755)
with open(os.path.join(bindir, "systemctl"), "w") as f:
    f.write("#!/bin/bash\nexit 0\n")
os.chmod(os.path.join(bindir, "systemctl"), 0o755)
envfile = os.path.join(TMP, "loop.env")
with open(envfile, "w") as f:
    f.write("LOOP_API_TOKEN=tok9\n")

LOGS = []


def start_agent(extra, path_bins=True):
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    path = (bindir + ":" if path_bins else "") + "/usr/bin:/bin"
    env = dict(os.environ, PATH=path, ROLE="ip", PORT=str(port), OUTPUT_DIR=TMP, REPO=TMP,
               ALLOW="127.0.0.0/8", LOOP_ENV_FILE=envfile, **extra)
    env.pop("LOOP_CHAT_URL", None) if "LOOP_CHAT_URL" not in extra else None
    log = open(os.path.join(TMP, f"agent_{port}.log"), "w")
    LOGS.append(log.name)
    p = subprocess.Popen([sys.executable, os.path.join(HERE, "cfaoi_agent.py")], env=env, stdout=log, stderr=log)
    for _ in range(50):
        try:
            socket.create_connection(("127.0.0.1", port), timeout=0.2).close()
            break
        except OSError:
            time.sleep(0.1)
    return p, port


def call(port, cmd, params=None):
    with socket.create_connection(("127.0.0.1", port), timeout=30) as c:
        c.sendall((json.dumps({"cmd": cmd, "seq": 1, "params": params or {}}, ensure_ascii=False) + "\n").encode())
        buf = b""
        while not buf.endswith(b"\n"):
            chunk = c.recv(65536)
            if not chunk:
                break
            buf += chunk
    return json.loads(buf)


def _png(w, h):
    return b"\x89PNG\r\n\x1a\n" + b"\x00\x00\x00\x0dIHDR" + w.to_bytes(4, "big") + h.to_bytes(4, "big") + b"\x08\x00\x00\x00\x00" + b"\x00" * 40


PNG = _png(640, 200)
HUGE_PNG = _png(100000, 100000)                      # 檔很小、宣告 100 億像素
JPG = (b"\xff\xd8" + b"\xff\xe0\x00\x10" + b"JFIF\x00" + b"\x00" * 9
       + b"\xff\xc0\x00\x11\x08" + (300).to_bytes(2, "big") + (400).to_bytes(2, "big") + b"\x01" + b"\x00" * 8)
Q = [{"role": "user", "content": "下排不能跑"}]

print("0. 未設定機況助手（生產 Grab / Spark）：chat、ocr 都拒絕（UpGrab 審查 12-06：不讓生產機跑 tesseract）")
p, port = start_agent({})
try:
    r = call(port, "LOOP", {"action": "chat", "messages": Q})
    check("chat 被拒並說明 LOOP_ENABLED", r["status"] == "ERR" and "LOOP_ENABLED" in r["error"], r)
    r = call(port, "LOOP", {"action": "ocr", "image": base64.b64encode(PNG).decode()})
    check("ocr 被拒並說明 LOOP_ENABLED", r["status"] == "ERR" and "LOOP_ENABLED" in r["error"], r)
    long_cmd = {"cmd": "STATUS", "seq": 1, "params": {"pad": "x" * (200 * 1024)}}
    with socket.create_connection(("127.0.0.1", port), timeout=10) as c:
        c.sendall((json.dumps(long_cmd) + "\n").encode())
        buf = b""
        while not buf.endswith(b"\n"):
            chunk = c.recv(65536)
            if not chunk:
                break
            buf += chunk
    rr = json.loads(buf or b"{}")
    check("非 LOOP 命令超過 64 KB → 命令過長（不給每條連線 8 MB 緩衝）", rr.get("status") == "ERR" and "過長" in rr.get("error", ""), rr)
    dup = '{"cmd": "LOOP", "cmd": "STATUS", "seq": 1, "params": {"pad": "' + "x" * (200 * 1024) + '"}}\n'
    with socket.create_connection(("127.0.0.1", port), timeout=10) as c:
        c.sendall(dup.encode())
        buf = b""
        while not buf.endswith(b"\n"):
            chunk = c.recv(65536)
            if not chunk:
                break
            buf += chunk
    rr = json.loads(buf or b"{}")
    check("重複鍵騙過 regex（cmd 最後是 STATUS）→ 解析後仍判命令過長", rr.get("status") == "ERR" and "過長" in rr.get("error", ""), rr)
finally:
    p.terminate(); p.wait()

print("1. 主 Spark：ocr（只用本機 tesseract，不需要 Loop 在跑）")
p, port = start_agent({"LOOP_ENABLED": "1", "LOOP_URL": "http://127.0.0.1:9", "LOOP_MODEL": "m"})
try:
    r = call(port, "LOOP", {"action": "ocr", "image": base64.b64encode(PNG).decode()})
    check("ocr 回文字", r["status"] == "OK" and "169.254.12.7" in r["data"]["text"] and "連線逾時" in r["data"]["text"], r)
    args = open(tess_args).read()
    check("tesseract 帶 -l chi_tra+eng、輸出 stdout、暫存檔 .png", "-l chi_tra+eng" in args and " stdout " in args
          and ".png" in args, args)
    check("暫存圖片已刪", not os.path.exists(args.split()[0]), args)
    envl = open(tess_args + ".env").read()
    check("tesseract 單執行緒、限 malloc arena（OMP_THREAD_LIMIT=1、MALLOC_ARENA_MAX=2）", "OMP=1 ARENA=2" in envl, envl)
    r = call(port, "LOOP", {"action": "ocr", "image": base64.b64encode(JPG).decode()})
    check("jpg 也收", r["status"] == "OK" and ".jpg" in open(tess_args).read(), r)
    r = call(port, "LOOP", {"action": "ocr", "image": base64.b64encode(HUGE_PNG).decode()})
    check("宣告超大像素的 PNG → 解碼前就拒絕（防 OOM）", r["status"] == "ERR" and "太大" in r["error"], r)
    r = call(port, "LOOP", {"action": "ocr", "image": base64.b64encode(b"\x89PNG\r\n\x1a\n" + b"\0" * 4).decode()})
    check("PNG 檔頭不完整 → ERR", r["status"] == "ERR", r)
    r = call(port, "LOOP", {"action": "ocr", "image": base64.b64encode(b"GIF89a" + b"\0" * 20).decode()})
    check("gif 被拒（只收 png / jpg）", r["status"] == "ERR" and "png" in r["error"], r)
    r = call(port, "LOOP", {"action": "ocr", "image": "不是base64!!"})
    check("base64 不合法 → ERR", r["status"] == "ERR" and "base64" in r["error"], r)
    r = call(port, "LOOP", {"action": "ocr"})
    check("沒給 image → ERR", r["status"] == "ERR" and "image" in r["error"], r)
    big = base64.b64encode(PNG + b"\0" * (5 * 1024 * 1024)).decode()
    r = call(port, "LOOP", {"action": "ocr", "image": big})
    check("超過 5 MB → ERR（不是斷線、不是「命令過長」）", r["status"] == "ERR" and "5 MB" in r["error"], r.get("error"))
    open(os.path.join(TMP, "tess_nolang"), "w").close()
    r = call(port, "LOOP", {"action": "ocr", "image": base64.b64encode(PNG).decode()})
    check("缺 chi_tra 語言包 → 清楚錯誤、請打字描述", r["status"] == "ERR" and "請打字描述" in r["error"], r)
    os.remove(os.path.join(TMP, "tess_nolang"))
    time.sleep(0.2)
    log = open(LOGS[-1], encoding="utf-8").read()
    check("journal 不印圖片 base64", base64.b64encode(PNG).decode()[:20] not in log and "image_b64_len" in log, log[-400:])
finally:
    p.terminate(); p.wait()

print("2. 沒有 tesseract")
p, port = start_agent({"LOOP_ENABLED": "1", "LOOP_URL": "http://127.0.0.1:9", "LOOP_MODEL": "m"}, path_bins=False)
try:
    if shutil.which("tesseract", path="/usr/bin:/bin"):
        print("  （本機 /usr/bin 有真的 tesseract，略過此項）")
    else:
        r = call(port, "LOOP", {"action": "ocr", "image": base64.b64encode(PNG).decode()})
        check("回清楚錯誤：沒有安裝 tesseract、請打字描述", r["status"] == "ERR" and "tesseract" in r["error"]
              and "請打字描述" in r["error"], r)
finally:
    p.terminate(); p.wait()

print("3. 主 Spark（LOOP_ENABLED=1）：chat 轉送")
loop_url = f"http://127.0.0.1:{main_srv.server_address[1]}"
p, port = start_agent({"LOOP_ENABLED": "1", "LOOP_URL": loop_url, "LOOP_MODEL": "m"})
try:
    r = call(port, "LOOP", {"action": "chat", "messages": Q + [{"role": "assistant", "content": "收到"},
                                                              {"role": "user", "content": "怎麼修"}]})
    check("chat 回 OK + answer", r["status"] == "OK" and r["data"]["answer"] == "主：Control 網卡沒設好", r)
    check("sources 只留檔名字串、去重", r["data"]["sources"] == ["network_kb.md", "cfaoi_triage.py"], r["data"])
    b = MAIN["bodies"][-1]
    check("送 POST /api/chat：messages 原樣、knowledge 預設 true", len(b["messages"]) == 3 and b["knowledge"] is True
          and b["messages"][0] == {"role": "user", "content": "下排不能跑"}, b)
    check("thinking false、max_tokens 3000", b["thinking"] is False and b["max_tokens"] == 3000, b)
    check("帶 Bearer token", MAIN["auth"][-1] == "Bearer tok9", MAIN["auth"])
    call(port, "LOOP", {"action": "chat", "messages": Q, "knowledge": False})
    check("knowledge=false 照送", MAIN["bodies"][-1]["knowledge"] is False)
    MAIN["mode"] = "alt"
    r = call(port, "LOOP", {"action": "chat", "messages": Q})
    check("相容 message.content / citations 格式", r["status"] == "OK" and r["data"]["answer"] == "另一種格式"
          and r["data"]["sources"] == ["kb/net.md", "x"], r)
    MAIN["mode"] = "err"
    r = call(port, "LOOP", {"action": "chat", "messages": Q})
    check("Loop 回 503 → ERR 帶原因", r["status"] == "ERR" and "model not loaded" in r["error"], r)
    MAIN["mode"] = "ok"
    n0 = len(MAIN["bodies"])
    bad = [
        ("messages 不是陣列", {"messages": "hi"}),
        ("messages 空", {"messages": []}),
        ("超過 20 則", {"messages": Q * 21}),
        ("超過 8000 字", {"messages": [{"role": "user", "content": "字" * 8001}]}),
        ("role 不對", {"messages": [{"role": "root", "content": "x"}]}),
        ("content 不是字串", {"messages": [{"role": "user", "content": 5}]}),
        ("knowledge 不是布林", {"messages": Q, "knowledge": "yes"}),
    ]
    for name, prm in bad:
        r = call(port, "LOOP", dict(action="chat", **prm))
        check(f"拒絕：{name}", r["status"] == "ERR", r)
    check("參數不合法時沒有送到 Loop", len(MAIN["bodies"]) == n0)
    r = call(port, "LOOP", {"action": "chat", "messages": Q * 20})
    check("剛好 20 則可以", r["status"] == "OK", r.get("error"))
    r = call(port, "LOOP", {"action": "chat", "messages": [{"role": "user", "content": "字" * 8000}]})
    check("剛好 8000 字可以（中文 24 KB，超過舊的 64 KB 行上限也不會斷）", r["status"] == "OK", r.get("error"))
    time.sleep(0.2)
    log = open(LOGS[-1], encoding="utf-8").read()
    check("journal 不印問答全文", "下排不能跑" not in log and '"messages": 1' in log, log[-300:])
finally:
    p.terminate(); p.wait()

print("4. LOOP_CHAT_URL 覆寫（只影響 chat）")
chat_url = f"http://127.0.0.1:{chat_srv.server_address[1]}"
p, port = start_agent({"LOOP_ENABLED": "1", "LOOP_URL": loop_url, "LOOP_MODEL": "m", "LOOP_CHAT_URL": chat_url + "/"})
try:
    n0 = len(MAIN["bodies"])
    r = call(port, "LOOP", {"action": "chat", "messages": Q})
    check("chat 走 LOOP_CHAT_URL（副本）", r["status"] == "OK" and r["data"]["answer"].startswith("副本")
          and len(MAIN["bodies"]) == n0, r)
    check("主 Loop 的 token 不送到副本（UpGrab 審查 12-06）", CHAT["auth"][-1] is None, CHAT["auth"])
finally:
    p.terminate(); p.wait()

print("5. Loop 沒在跑")
s = socket.socket(); s.bind(("127.0.0.1", 0)); dead = s.getsockname()[1]; s.close()
p, port = start_agent({"LOOP_ENABLED": "1", "LOOP_URL": f"http://127.0.0.1:{dead}", "LOOP_MODEL": "m"})
try:
    r = call(port, "LOOP", {"action": "chat", "messages": Q})
    check("連不上 Loop → ERR「小助手沒有回應」", r["status"] == "ERR" and "沒有回應" in r["error"], r)
    r = call(port, "LOOP", {"action": "zap"})
    check("未知動作被拒（訊息列出 chat / ocr）", r["status"] == "ERR" and "chat" in r["error"] and "ocr" in r["error"], r)
finally:
    p.terminate(); p.wait()
    main_srv.shutdown(); chat_srv.shutdown()

shutil.rmtree(TMP, ignore_errors=True)
print("全數通過" if not FAIL else f"失敗 {len(FAIL)} 項：{FAIL}")
sys.exit(1 if FAIL else 0)
