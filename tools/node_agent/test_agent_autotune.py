#!/usr/bin/env python3
"""離線測試 cfaoi_agent 的 AUTOTUNE（轉檔 / 片清單 / 總覽欄位）：不需 Spark / IP / 相機。

假的原圖（IP SaveSourceImage 格式 A 檔名、16×8 Mono8）放在暫存 OUTPUT_DIR/source/，真的啟動代理行程、
真的跑 tools/autotune/ingest_source.py，驗：
  ingest 不帶參數 = 最新一片（舊行為）；指定 panel（片號或 P+片號）可挑舊的一片；
  有缺張（ingest_source 結束碼 2）= 成功，回 glass_dir + incomplete[{ccd, missing, note}]；
  panels = 最近 N 片（新 → 舊，含時間、CCD 數）；片號不合格 / 不存在 → 清楚錯誤；
  status 總覽每列帶 why / why_detail / pitch_warning；detail 帶 status / why / why_detail。
跑法：python3 tools/node_agent/test_agent_autotune.py    預期「全數通過」、exit 0（需 numpy + cv2）
"""
import json
import os
import socket
import subprocess
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(os.path.dirname(HERE))
TMP = tempfile.mkdtemp(prefix="agent_autotune_test_")
FAIL = []


def check(name, cond, detail=""):
    print(f"  {'PASS' if cond else 'FAIL'}  {name}{('  — ' + str(detail)) if detail and not cond else ''}")
    if not cond:
        FAIL.append(name)


# ── 假原圖：片 AAAA0001（舊；IP02 中間缺第 1 張）、片 AAAA0002（新；全齊）──
src = os.path.join(TMP, "source")
os.makedirs(src)
W, H = 16, 8


def put(panel, cam, s, total, seq, mtime):
    fn = os.path.join(src, f"P{panel}_CCD{cam}_S{s}-{total}_Q{seq}_{W}x{H}_source.bin")
    with open(fn, "wb") as f:
        f.write(bytes([(cam * 10 + s) % 256]) * (W * H))
    os.utime(fn, (mtime, mtime))


now = time.time()
for cam in (1, 2):
    for s in range(3):
        if cam == 2 and s == 1:
            continue
        put("AAAA0001", cam, s, 3, s, now - 100)
for cam in (1, 2, 3):
    for s in range(3):
        put("AAAA0002", cam, s, 3, s, now - 10)


def start_agent():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    env = dict(os.environ, ROLE="ip", PORT=str(port), OUTPUT_DIR=TMP, REPO=REPO, AUTOTUNE_REPO=REPO,
               AUTOTUNE_PY=sys.executable, ALLOW="127.0.0.0/8")
    p = subprocess.Popen([sys.executable, os.path.join(HERE, "cfaoi_agent.py")], env=env,
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    for _ in range(50):
        try:
            socket.create_connection(("127.0.0.1", port), timeout=0.2).close()
            break
        except OSError:
            time.sleep(0.1)
    return p, port


def call(port, params):
    with socket.create_connection(("127.0.0.1", port), timeout=120) as c:
        c.sendall((json.dumps({"cmd": "AUTOTUNE", "seq": 1, "params": params}) + "\n").encode())
        buf = b""
        while not buf.endswith(b"\n"):
            chunk = c.recv(65536)
            if not chunk:
                break
            buf += chunk
    return json.loads(buf)


proc, port = start_agent()
try:
    print("1. panels：最近幾片")
    r = call(port, {"action": "panels"})
    d = r.get("data") or {}
    pl = d.get("panels") or []
    check("OK、2 片、新 → 舊", r["status"] == "OK" and [x["panel"] for x in pl] == ["AAAA0002", "AAAA0001"], r)
    check("每片有 glass / time / n_ccd / ccds", pl and pl[0]["glass"] == "PAAAA0002" and pl[0]["n_ccd"] == 3
          and pl[1]["ccds"] == ["IP01", "IP02"] and len(pl[0]["time"]) == 19, pl[:1])
    r = call(port, {"action": "panels", "limit": 1})
    check("limit=1 只回 1 片", len((r.get("data") or {}).get("panels") or []) == 1, r)

    print("2. ingest 不帶參數 = 最新一片（全齊）")
    r = call(port, {"action": "ingest"})
    d = r.get("data") or {}
    check("OK、glass = PAAAA0002、3 台", r["status"] == "OK" and d.get("glass") == "PAAAA0002"
          and d.get("ccds") == ["IP01", "IP02", "IP03"], r)
    check("complete = true、incomplete = []", d.get("complete") is True and d.get("incomplete") == [], d.get("incomplete"))

    print("3. ingest 指定舊的一片（有缺張 → 結束碼 2 也算成功）")
    r = call(port, {"action": "ingest", "panel": "PAAAA0001"})
    d = r.get("data") or {}
    inc = d.get("incomplete") or []
    check("OK、glass = PAAAA0001", r["status"] == "OK" and d.get("glass") == "PAAAA0001", r)
    check("complete = false、IP02 缺 [1]、不使用（中間缺）", d.get("complete") is False and len(inc) == 1
          and inc[0]["ccd"] == "IP02" and inc[0]["missing"] == [1] and inc[0]["used"] is False, inc)
    check("note 白話", "中間缺 1 張" in (inc[0]["note"] if inc else "") and "換一片" in d.get("note", ""), d.get("note"))
    check("ccds 只列可調的台（IP01）", d.get("ccds") == ["IP01"], d.get("ccds"))
    check("glass_dir 存在", os.path.isdir(d.get("glass_dir", "")), d.get("glass_dir"))
    r = call(port, {"action": "ingest", "panel": "AAAA0001"})
    check("片號不帶 P 也可", r["status"] == "OK" and (r.get("data") or {}).get("glass") == "PAAAA0001", r)

    print("4. 片號錯誤")
    r = call(port, {"action": "ingest", "panel": "--force"})
    check("不合格片號 → ERR", r["status"] == "ERR" and "片號" in r.get("error", ""), r)
    r = call(port, {"action": "ingest", "panel": "BBBB0009"})
    check("不存在的片 → ERR 白話", r["status"] == "ERR" and "找不到這一片" in r.get("error", ""), r)

    print("5. status 總覽 / detail 欄位")
    run_id = "20261205_120000"
    out = os.path.join(TMP, "autotune", run_id, "out")
    os.makedirs(os.path.join(out, "IP01"))
    row = {"ccd": "IP01", "status": "RETRY", "status_why": "量不到晶片週期 → 確認對焦，或在自動調整設定填入 pitch 提示（第 1/3 次）",
           "status_why_detail": "pitch 量不出來（沒有 pattern？）", "fails": 1, "max_tries": 3,
           "pitch_warning": "量到的晶片週期 … → 確認 pitch 提示", "chips": [], "th": []}
    json.dump([row], open(os.path.join(out, "glass_summary.json"), "w"), ensure_ascii=False)
    json.dump(row, open(os.path.join(out, "IP01", "result.json"), "w"), ensure_ascii=False)
    r = call(port, {"action": "status", "run_id": run_id})
    s = ((r.get("data") or {}).get("summary") or [{}])[0]
    check("summary 列有 why / why_detail / pitch_warning / max_tries",
          s.get("why", "").startswith("量不到晶片週期") and s.get("why_detail", "").startswith("pitch 量不出來")
          and s.get("pitch_warning") and s.get("max_tries") == 3, s)
    r = call(port, {"action": "detail", "run_id": run_id, "ccd": "IP01"})
    d = r.get("data") or {}
    check("detail 有 status / why / why_detail / pitch_warning", d.get("status") == "RETRY" and d.get("why")
          and d.get("why_detail") and d.get("pitch_warning"), d)
finally:
    proc.terminate()
    proc.wait(timeout=10)

print("\n" + ("全數通過" if not FAIL else f"失敗 {len(FAIL)} 項：{FAIL}"))
sys.exit(1 if FAIL else 0)
