#!/usr/bin/env python3
"""見 run.sh。驗：量 Edge、ip 閒置中消失 → 觸發被拒、ip 回來 → 只重連不重開相機、之後正常送圖。"""
import json, os, socket, subprocess, sys, time
IP, W = sys.argv[1:3]
PORT, CTRL, CAMS, WID = "28516", 18100, 8, 256
env = dict(os.environ, CFAOI_SIM_CAMS=str(CAMS), CFAOI_SIM_EDGE=W + "/edge", CFAOI_SIM_OPENLOG=W + "/open.log", CFAOI_STATUS_DIR=W + "/st")
os.makedirs(W + "/st", exist_ok=True)
if os.path.exists(W + "/open.log"): os.remove(W + "/open.log")
fails = 0
def check(n, ok, d=""):
    global fails
    print(("  PASS " if ok else "  FAIL ") + n, d); fails += not ok
def edge(v): open(W + "/edge", "w").write(str(v))
def ip(*mode):
    p = subprocess.Popen([W + "/fake_ip", IP, PORT, str(WID * 5000), *mode], stdout=subprocess.DEVNULL); time.sleep(0.4); return p
def opens(): return len(open(W + "/open.log").read().split())
edge(2500)
fip = ip()
g = subprocess.Popen([W + "/grab_sim", "--rdma-dest", f"{IP}:{PORT}", "--cam-count", str(CAMS), "--width", str(WID), "--ctrl-port", str(CTRL),
                      "--cam-config", W + "/cam_config.json", "--cam-map", W + "/cam_map.json", "--diag-dir", W + "/diag"],
                     env=env, stdout=open(W + "/grab.log", "w"), stderr=subprocess.STDOUT)
try:
    for _ in range(50):
        try: s = socket.create_connection(("127.0.0.1", CTRL), 1); break
        except OSError: time.sleep(0.1)
    s.settimeout(20); f = s.makefile("r"); seq = 0
    def cmd(c, **p):
        global seq; seq += 1
        s.sendall((json.dumps({"cmd": c, "seq": seq, "params": p}) + "\n").encode()); return json.loads(f.readline())
    health = lambda: cmd("CHECK_HEALTH")["data"]
    def wait_done():
        for _ in range(60):
            if health()["running"] == 0: return
            time.sleep(0.1)
    check("沒預熱時不報 rdma_ok", "rdma_ok" not in health())
    r = cmd("GRAB_ARM"); check("預熱", r["status"] == "OK" and health()["rdma_ok"] is True, r.get("error", ""))
    r = cmd("GRAB_START", frames_per_panel=5, edge_probe=5); check("觸發", r["status"] == "OK")
    check("取像中 GET_EDGE done=false", cmd("GET_EDGE")["data"]["done"] is False)
    wait_done(); d = cmd("GET_EDGE")["data"]
    check("量到每台 Edge", d["done"] and [c["edge_line"] for c in d["cams"]] == [2500 + 20 * i for i in range(CAMS)], str([c["edge_line"] for c in d["cams"]]))
    check("影像全部送到 ip", health()["panel_report"]["complete"])
    edge(12345); cmd("GRAB_START", frames_per_panel=5, edge_probe=5); wait_done()
    check("第 3 張的 Edge", cmd("GET_EDGE")["data"]["cams"][0]["edge_line"] == 12345)
    edge(-1); cmd("GRAB_START", frames_per_panel=5, edge_probe=5); wait_done()
    check("沒有 Edge → -1", all(c["edge_line"] == -1 for c in cmd("GET_EDGE")["data"]["cams"]))
    cmd("GRAB_START", frames_per_panel=2); wait_done()
    check("一般取像不量", cmd("GET_EDGE")["data"]["slices"] == 0 and health()["panel_report"]["complete"])
    n = opens()
    fip.kill(); fip.wait(); time.sleep(0.5)
    h = health(); check("閒置中 ip 消失 → rdma_ok=false、相機仍開著", h["rdma_ok"] is False and h["armed"] and h["cams"] == CAMS)
    t = time.time(); r = cmd("GRAB_START", frames_per_panel=2)
    check("斷線時觸發 → 立刻 ERR", r["status"] == "ERR" and r["detail"]["kind"] == "rdma" and time.time() - t < 0.1, r.get("error", ""))
    r = cmd("GRAB_ARM"); h = health()
    check("ip 還沒回來 → 重連失敗但相機保留", r["status"] == "ERR" and r["detail"]["kind"] == "rdma" and h["armed"] and h["cams"] == CAMS)
    fip = ip(); t = time.time(); r = cmd("GRAB_ARM"); dt = time.time() - t
    check("ip 回來 → 重連", r["status"] == "OK" and health()["rdma_ok"] is True, f"{dt:.2f} s")
    check("相機沒有重開", opens() == n, f"{n} → {opens()}")
    r = cmd("GRAB_START", frames_per_panel=3); wait_done()
    check("重連後影像全部送到", r["status"] == "OK" and health()["panel_report"]["complete"])
    edge(100000); cmd("GRAB_START", frames_per_panel=8); time.sleep(0.6); fip.kill(); fip.wait(); wait_done()
    pr = health()["panel_report"]; check("取像中 ip 消失 → 這片標不完整", pr["done"] and not pr["complete"])
    fip = ip(); check("再次重連", cmd("GRAB_ARM")["status"] == "OK"); cmd("GRAB_START", frames_per_panel=2); wait_done()
    check("再次正常", health()["panel_report"]["complete"])
    check("GRAB_STOP", cmd("GRAB_STOP")["status"] == "OK" and not health()["armed"])
    # 停用相機的預熱：回應要附 cam_count 等欄位（2026-12-25 修 merge_extra 用到已釋放的 JSON → 8100 卡死）
    for i in range(5):
        fip.kill(); fip.wait(); fip = ip()      # 假 ip 一條連線斷了就不再服務 → 每次停止後重開
        r = cmd("GRAB_ARM", disabled=[3], cam_count=CAMS - 1)
        check(f"停用 1 台預熱 #{i + 1}", r["status"] == "OK" and health()["cams"] == CAMS - 1, json.dumps(r, ensure_ascii=False)[:160])
        cmd("GRAB_STOP")
    # ip 開著但卡住（2026-12-25 加逾時；原本 8100 會一直卡住）
    for m, why in (("mute", "ip 不回應連線"), ("nomr", "ip 連上後沒下文")):
        fip.kill(); fip.wait(); fip = ip(m)
        t = time.time(); r = cmd("GRAB_ARM"); dt = time.time() - t
        check(f"{why} → 約 8 秒回 ERR", r["status"] == "ERR" and r["detail"]["kind"] == "rdma" and 7 < dt < 10, f"{dt:.1f} s {r.get('error', '')}")
        t = time.time(); health(); check("之後照常回應", time.time() - t < 0.5)
    fip.kill(); fip.wait(); fip = ip(); check("ip 恢復 → 預熱成功", cmd("GRAB_ARM")["status"] == "OK")
    cmd("GRAB_START", frames_per_panel=2); wait_done(); check("影像全部送到", health()["panel_report"]["complete"])
finally:
    g.terminate()
    try: g.wait(10)
    except subprocess.TimeoutExpired: g.kill(); check("正常結束", False)
    fip.kill()
print("ALL PASS" if not fails else f"FAIL {fails}"); sys.exit(bool(fails))
