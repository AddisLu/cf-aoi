#!/usr/bin/env python3
"""離線測試 cfaoi_agent 的接線檢查（PLANT 命令）：假 plantctl（記錄參數、回固定 JSON），真的啟動代理行程。

驗：只在 Grab 角色、各 action 對應的 plantctl 參數（check --layer wiring --json / plan / apply --dry-run /
apply --yes / detect-changes）、apply 沒帶 confirm=true 被拒、非 JSON 輸出回清楚錯誤、check rc 非 0 仍回 JSON。
跑法：python3 tools/node_agent/test_agent_plant.py    預期「全數通過」、exit 0
"""
import json
import os
import socket
import subprocess
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
TMP = tempfile.mkdtemp(prefix="agent_plant_test_")
FAIL = []


def check(name, cond, detail=""):
    print(f"  {'PASS' if cond else 'FAIL'}  {name}{('  — ' + str(detail)) if detail and not cond else ''}")
    if not cond:
        FAIL.append(name)


argsfile = os.path.join(TMP, "args.txt")
modefile = os.path.join(TMP, "mode.txt")
fake = os.path.join(TMP, "plantctl.py")
with open(fake, "w") as f:
    f.write(f"""import json, os, sys
open({argsfile!r}, "a").write(" ".join(sys.argv[1:]) + "\\n")
mode = open({modefile!r}).read().strip() if os.path.exists({modefile!r}) else "ok"
if mode == "garbage":
    print("Traceback: boom"); sys.exit(2)
if sys.argv[1] == "check":
    print(json.dumps({{"ok": False, "summary": "1 處接線不一致",
                      "links": [{{"grab": "UpGrab", "expected_peer": "spark-02", "actual_peer": "spark-03", "ok": False}}],
                      "cameras": [], "changes": []}}))
    sys.exit(1)
print(json.dumps({{"ok": True, "cmd": sys.argv[1]}}))
""")


def start_agent(role):
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    env = dict(os.environ, ROLE=role, PORT=str(port), OUTPUT_DIR=TMP, REPO=TMP, ALLOW="127.0.0.0/8", PLANTCTL=fake)
    p = subprocess.Popen([sys.executable, os.path.join(HERE, "cfaoi_agent.py")], env=env,
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    for _ in range(50):
        try:
            socket.create_connection(("127.0.0.1", port), timeout=0.2).close()
            break
        except OSError:
            time.sleep(0.1)
    return p, port


def call(port, cmd, params=None):
    with socket.create_connection(("127.0.0.1", port), timeout=30) as c:
        c.sendall((json.dumps({"cmd": cmd, "seq": 1, "params": params or {}}) + "\n").encode())
        buf = b""
        while not buf.endswith(b"\n"):
            chunk = c.recv(65536)
            if not chunk:
                break
            buf += chunk
    return json.loads(buf)


def lines():
    return open(argsfile).read().strip().splitlines() if os.path.exists(argsfile) else []


def last_args():
    ls = lines()
    return ls[-1] if ls else ""


print("1. 非 Grab 拒絕")
p, port = start_agent("ip")
r = call(port, "PLANT", {"action": "check_wiring"})
check("IP 角色 → ERR", r["status"] == "ERR" and "Grab" in r["error"], r)
p.terminate()
p.wait()

print("2. Grab")
p, port = start_agent("grab")
try:
    r = call(port, "PLANT", {"action": "check_wiring"})
    check("check_wiring → check --layer wiring --json", r["status"] == "OK" and last_args() == "check --layer wiring --json", r)
    check("rc 非 0 仍回 JSON（含 rc）", r["data"]["rc"] == 1 and r["data"]["result"]["links"][0]["actual_peer"] == "spark-03", r)
    r = call(port, "PLANT", {"action": "plan"})
    check("plan → plan --fix wiring --json", r["status"] == "OK" and last_args() == "plan --fix wiring --json", last_args())
    r = call(port, "PLANT", {"action": "apply_dryrun"})
    check("apply_dryrun → apply --fix wiring --dry-run --json", last_args() == "apply --fix wiring --dry-run --json", last_args())
    n = len(lines())
    r = call(port, "PLANT", {"action": "apply"})
    check("apply 沒帶 confirm → 拒絕、沒跑 plantctl", r["status"] == "ERR" and "confirm" in r["error"] and len(lines()) == n, r)
    r = call(port, "PLANT", {"action": "apply", "confirm": True})
    check("apply confirm=true → apply --fix wiring --yes --json",
          r["status"] == "OK" and last_args() == "apply --fix wiring --yes --json", last_args())
    r = call(port, "PLANT", {"action": "apply", "confirm": True, "fix": "new_camera", "ccd": "CCD07"})
    check("設定新相機 → apply --fix new_camera --ccd CCD07 --yes --json",
          last_args() == "apply --fix new_camera --ccd CCD07 --yes --json", last_args())
    r = call(port, "PLANT", {"action": "apply", "confirm": True, "fix": "new_camera", "ccd": "CCD07; rm -rf /"})
    check("ccd 格式不對 → 拒絕", r["status"] == "ERR", r)
    r = call(port, "PLANT", {"action": "detect_changes"})
    check("detect_changes → detect-changes --json", last_args() == "detect-changes --json", last_args())
    r = call(port, "PLANT", {"action": "reboot-switch"})
    check("未知動作被拒", r["status"] == "ERR" and "check_wiring" in r["error"], r)
    with open(modefile, "w") as f:
        f.write("garbage")
    r = call(port, "PLANT", {"action": "check_wiring"})
    check("plantctl 沒回 JSON → ERR 帶尾段", r["status"] == "ERR" and "沒有回 JSON" in r["error"] and "boom" in r["error"], r)
finally:
    p.terminate()
    p.wait()

import shutil  # noqa: E402
shutil.rmtree(TMP, ignore_errors=True)
print("全數通過" if not FAIL else f"失敗 {len(FAIL)} 項：{FAIL}")
sys.exit(1 if FAIL else 0)
