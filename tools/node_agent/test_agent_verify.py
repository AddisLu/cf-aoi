#!/usr/bin/env python3
"""離線測試 cfaoi_agent 的 VERIFY 命令（假資料；不碰真的服務、相機、IP、RDMA）。

  - service       假 systemctl（service_info 注入）+ 本機假 TCP 服務回 CHECK_HEALTH；埠關著 / 服務停 / 不認得的服務。
  - cameras       假 camnet.discover（注入）+ 假 cam_map.json 白名單：全對、缺台、IP 不符、撞名、被占用、白名單不符 / 不存在、
                  expected 範圍寫法、row、參數不足。
  - ip_status     本機假 IP（8200 協定）回 GET_STATUS：正常、配方不符、重啟過、panel_report 不合理、沒有 panel_report、連不上。
  - testall       腳本不存在 →「尚未安裝」；假腳本 rc 0 / 1。
  - golden_replay 參數不足、正式服務 / 正式主機 / 測試目標清單 / 本機正式埠一律拒絕（且不送圖）、
                  假重播（注入）+ 假 IP 結果夾 → 與基準相同 pass / 不同 fail、baseline 檔、測試 instance 不是 rdma-process。
  - 經 TCP（同行程啟動代理 Server）：VERIFY 回 OK + 結構、錯 action 回 ERR。
跑法：python3 tools/node_agent/test_agent_verify.py    預期「全數通過」、exit 0
"""
import json
import os
import socket
import socketserver
import sys
import tempfile
import threading

HERE = os.path.dirname(os.path.abspath(__file__))
TMP = tempfile.mkdtemp(prefix="agent_verify_test_")
os.environ.update(OUTPUT_DIR=os.path.join(TMP, "out"), ROLE="grab", ALLOW="127.0.0.0/8",
                  VERIFY_PROD_HOSTS="192.168.3.1", VERIFY_TEST_TARGETS="")
sys.path.insert(0, HERE)
import cfaoi_agent as A  # noqa: E402

FAIL = []


def check(name, cond, detail=""):
    print(f"  {'PASS' if cond else 'FAIL'}  {name}{('  — ' + str(detail)[:400]) if detail and not cond else ''}")
    if not cond:
        FAIL.append(name)


def raises(fn, *a, contains=""):
    try:
        fn(*a)
    except Exception as e:  # noqa: BLE001
        return contains in str(e), str(e)
    return False, "沒有丟例外"


def shape_ok(r):
    return (isinstance(r, dict) and isinstance(r.get("pass"), bool) and isinstance(r.get("checks"), list)
            and all(set(c) == {"name", "pass", "detail"} for c in r["checks"]) and isinstance(r.get("evidence"), dict))


def by_name(r, prefix):
    return next((c for c in r["checks"] if c["name"].startswith(prefix)), None)


class FakeNode:
    """本機假 TCP 服務（Grab 8100 / IP 8200 協定）：handler(cmd, params) → dict。"""

    def __init__(self, handler):
        node = self

        class H(socketserver.StreamRequestHandler):
            def handle(self):
                for line in self.rfile:
                    req = json.loads(line)
                    node.calls.append((req["cmd"], req.get("params") or {}))
                    resp = node.handler(req["cmd"], req.get("params") or {})
                    resp.setdefault("seq", req.get("seq", 0))
                    self.wfile.write((json.dumps(resp, ensure_ascii=False) + "\n").encode())

        self.handler, self.calls = handler, []
        self.srv = socketserver.ThreadingTCPServer(("127.0.0.1", 0), H)
        self.srv.daemon_threads = True
        self.port = self.srv.server_address[1]
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()

    def close(self):
        self.srv.shutdown()
        self.srv.server_close()


def free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


SVC = {}
A.service_info = lambda u: dict({"unit": u, "scope": "system", "label": u, "installed": True, "active": "active",
                                 "sub": "running", "enabled": "enabled", "restarts": 0, "pid": 0, "since": "x"}, **SVC.get(u, {}))

# ═══════════════════════════════════════════════════════════════════
print("1. service")
node = FakeNode(lambda c, p: {"status": "OK", "role": "grab"} if c == "CHECK_HEALTH" else {"status": "ERR", "error": "?"})
r = A.verify_service({"port": node.port})
check("正常 → pass", r["pass"] and shape_ok(r), r)
check("預設服務 = cfaoi-grab", r["evidence"]["unit"] == "cfaoi-grab")
check("三項檢查", [c["name"] for c in r["checks"]] == ["服務 active", f"埠 {node.port} 在聽", "CHECK_HEALTH 正常"], r["checks"])
SVC["cfaoi-grab"] = {"active": "failed", "sub": "failed", "restarts": 3}
r = A.verify_service({"port": node.port})
check("服務停 → fail（埠仍在聽也不行）", not r["pass"] and not by_name(r, "服務 active")["pass"] and "failed" in by_name(r, "服務 active")["detail"])
SVC.clear()
r = A.verify_service({"port": free_port()})
check("埠沒在聽 → fail、CHECK_HEALTH 略過", not r["pass"] and not by_name(r, "埠")["pass"] and "略過" in by_name(r, "CHECK_HEALTH")["detail"])
bad = FakeNode(lambda c, p: {"status": "ERR", "error": "busy"})
r = A.verify_service({"port": bad.port})
check("CHECK_HEALTH 回 ERR → fail", not r["pass"] and not by_name(r, "CHECK_HEALTH")["pass"])
bad.close()
ok, msg = raises(A.verify_service, {"unit": "sshd"}, contains="不認得的服務")
check("不認得的服務 → 錯誤", ok, msg)

# ═══════════════════════════════════════════════════════════════════
print("2. cameras")


def dev(n, ip=None, mac=None, kind="basler", busy=False, reachable=True, user_id=None):
    return {"ccd": n, "mac": mac or f"00:30:53:00:00:{n:02x}", "ip": ip or f"192.168.5.{n}", "model": "raL8192-12gm",
            "kind": kind, "iface": "enp1s0", "busy": busy, "reachable": reachable, "user_id": user_id or f"CCD{n:02d}"}


DEVS = []


class FakeCamnet:
    @staticmethod
    def discover():
        return {"ifaces": [], "devices": [dict(d) for d in DEVS], "host": "fake-grab"}


A._camnet = lambda: FakeCamnet
cam_map = os.path.join(TMP, "cam_map.json")


def write_map(ids, override=None):
    cams = [{"mac": f"00:30:53:00:00:{n:02x}", "cam_id": n, "ccd_id": f"CCD{n:02d}"} for n in ids]
    for c in cams:
        c.update((override or {}).get(c["cam_id"], {}))
    with open(cam_map, "w") as f:
        json.dump({"cameras": cams}, f)


SVC["cfaoi-grab"] = {"active": "inactive"}
DEVS[:] = [dev(1), dev(2), dev(3), dev(41, ip="192.168.4.41", kind="iport")]
write_map([1, 2, 3])
r = A.verify_cameras({"expected": [1, 2, "CCD03"], "cam_map": cam_map})
check("全對 → pass", r["pass"] and shape_ok(r), [c for c in r["checks"] if not c["pass"]])
check("另一排看得到的相機只列證據、不判失敗", r["evidence"]["other_ccds_seen"] == [41])
r = A.verify_cameras({"expected": "1-3", "cam_map": cam_map})
check("expected 範圍寫法 1-3", r["pass"] and r["evidence"]["expected"] == [1, 2, 3])
r = A.verify_cameras({"expected": [1, 2, 3, 4], "cam_map": cam_map})
check("缺台 → fail 並指名", not r["pass"] and "CCD04" in by_name(r, "預期")["detail"] and r["evidence"]["missing"] == [4])
DEVS[1] = dev(2, ip="192.168.6.2")
r = A.verify_cameras({"expected": [1, 2, 3], "cam_map": cam_map})
check("IP 不符規則 → fail", not r["pass"] and "CCD02 192.168.6.2（應 192.168.5.2）" in by_name(r, "IP 符合")["detail"])
DEVS[1] = dev(2)
r = A.verify_cameras({"expected": [41], "row": "lower", "whitelist": {"00:30:53:00:00:29": 41}})
check("row=lower → 192.168.4.nn、inline 白名單", r["pass"], [c for c in r["checks"] if not c["pass"]])
r = A.verify_cameras({"expected": [41], "whitelist": [{"mac": "00-30-53-00-00-29", "cam_id": 41}]})
check("依型號 iPORT → 192.168.4.nn；MAC 寫法不同也對得上", r["pass"], [c for c in r["checks"] if not c["pass"]])
DEVS.append(dev(3, mac="00:30:53:00:00:99"))
r = A.verify_cameras({"expected": [1, 2, 3], "cam_map": cam_map})
check("撞名 → fail", not r["pass"] and "CCD03" in by_name(r, "名稱")["detail"])
DEVS.pop()
DEVS[0] = dev(1, busy=True)
r = A.verify_cameras({"expected": [1, 2, 3], "cam_map": cam_map})
check("Grab 沒在跑、相機被占用 → fail", not r["pass"] and "CCD01" in by_name(r, "沒被")["detail"])
SVC["cfaoi-grab"] = {"active": "active"}
r = A.verify_cameras({"expected": [1, 2, 3], "cam_map": cam_map})
check("Grab 在跑時被它占用屬正常", r["pass"] and "屬正常" in by_name(r, "沒被")["detail"], [c for c in r["checks"] if not c["pass"]])
SVC["cfaoi-grab"] = {"active": "inactive"}
DEVS[0] = dev(1, reachable=False)
r = A.verify_cameras({"expected": [1, 2, 3], "cam_map": cam_map})
check("網卡沒有同網段 → fail", not r["pass"] and not by_name(r, "IP 可達")["pass"])
DEVS[0] = dev(1)
write_map([1, 2, 3], {2: {"cam_id": 22}})
r = A.verify_cameras({"expected": [1, 2, 3], "cam_map": cam_map})
c = by_name(r, "白名單")
check("白名單對錯台 → fail 並指名", not r["pass"] and "CCD02" in c["detail"] and "對到 22" in c["detail"], c)
write_map([1, 2, 3, 40])
r = A.verify_cameras({"expected": [1, 2, 3], "cam_map": cam_map})
check("白名單多了預期外 cam_id → fail", not r["pass"] and "40" in by_name(r, "白名單")["detail"])
r = A.verify_cameras({"expected": [1, 2, 3], "cam_map": os.path.join(TMP, "nope.json")})
check("找不到白名單 → fail（提示裝機設定 ②）", not r["pass"] and "裝機設定" in by_name(r, "白名單")["detail"])
r = A.verify_cameras({"expected": [{"ccd": 1, "mac": "00:30:53:00:00:ff"}, 2, 3], "cam_map": cam_map})
check("expected 帶 MAC 不符 → fail", not r["pass"] and not by_name(r, "MAC")["pass"])
ok, msg = raises(A.verify_cameras, {}, contains="expected")
check("沒給 expected → 參數不足", ok, msg)
ok, msg = raises(A.verify_cameras, {"expected": [1], "row": "middle"}, contains="row")
check("row 錯 → 錯誤", ok, msg)
A.ROLE = "ip"
ok, msg = raises(A.verify_cameras, {"expected": [1]}, contains="Grab")
check("非 Grab 角色 → 錯誤", ok, msg)
A.ROLE = "grab"

# ═══════════════════════════════════════════════════════════════════
print("3. ip_status")
import time  # noqa: E402

ST = {}


def ip_handler(cmd, params):
    if cmd == "GET_STATUS":
        return {"status": "OK", "data": ST}
    if cmd == "CHECK_HEALTH":
        return {"status": "OK"}
    return {"status": "ERR", "error": "?"}


ip = FakeNode(ip_handler)
NOW = int(time.time()) - 3600
ST.update(mode="rdma-process", recipe_loaded=True, recipe="T550", started_at=NOW, processed=120,
          panel_report={"1": {"panel": 7, "total_slice": 63, "received": 63, "last_slice": 62, "lost_frames": 0, "flood_skipped": 0, "cand_max": 300},
                        "2": {"panel": 7, "total_slice": 63, "received": 62, "last_slice": 62, "lost_frames": 1, "flood_skipped": 0, "cand_max": 200}})
r = A.verify_ip_status({"port": ip.port, "recipe": "T550", "started_at": NOW, "cams": [1, 2]})
check("正常 → pass", r["pass"] and shape_ok(r), [c for c in r["checks"] if not c["pass"]])
check("未收齊的台只寫在說明（不算不合理）", "cam2（62/63，遺失 1）" in by_name(r, "panel_report")["detail"])
check("證據帶 panel_report / started_at", r["evidence"]["started_at"] == NOW and "1" in r["evidence"]["panel_report"])
r = A.verify_ip_status({"port": ip.port, "recipe": "L8A"})
check("配方名稱不符 → fail", not r["pass"] and not by_name(r, "配方名稱")["pass"])
r = A.verify_ip_status({"port": ip.port, "started_at": NOW - 100})
check("started_at 變了 → 重啟過 fail", not r["pass"] and "重啟過" in by_name(r, "期間沒有重啟")["detail"])
ST["recipe_loaded"] = False
r = A.verify_ip_status({"port": ip.port})
check("recipe_loaded=false → fail", not r["pass"] and not by_name(r, "配方已載入")["pass"])
ST["recipe_loaded"] = True
ST["panel_report"]["1"]["received"] = 70
r = A.verify_ip_status({"port": ip.port, "cams": [1, 2, 5]})
d = by_name(r, "panel_report")["detail"]
check("received > total、缺預期台 → fail", not r["pass"] and "received 70 > total_slice 63" in d and "沒有 cam 5" in d, d)
ST["panel_report"]["1"]["received"] = 63
ST["started_at"] = int(time.time()) + 3600
r = A.verify_ip_status({"port": ip.port})
check("started_at 在未來 → fail", not r["pass"] and not by_name(r, "started_at")["pass"])
ST["started_at"] = NOW
del ST["panel_report"]
r = A.verify_ip_status({"port": ip.port})
check("沒有 panel_report → fail", not r["pass"] and "沒有 panel_report" in by_name(r, "panel_report")["detail"])
r = A.verify_ip_status({"port": free_port()})
check("連不上 → fail（不丟例外）", not r["pass"] and shape_ok(r) and len(r["checks"]) == 1)

# ═══════════════════════════════════════════════════════════════════
print("4. testall")
r = A.verify_testall({"_path": os.path.join(TMP, "no_such.py")})
check("不存在 → 尚未安裝", not r["pass"] and "尚未安裝" in r["checks"][0]["detail"] and r["evidence"]["installed"] is False)
check("預設路徑 = tools/testall/cfaoi_test_all.py", A.TESTALL_PATH.endswith(os.path.join("tools", "testall", "cfaoi_test_all.py")))
fake = os.path.join(TMP, "fake_testall.py")
with open(fake, "w") as f:
    f.write('import sys, json\nassert "--quick" in sys.argv\nprint("x")\nprint(json.dumps({"pass": 12, "fail": 0}))\n')
r = A.verify_testall({"_path": fake})
check("rc 0 → pass、沒有報告檔時讀最後一行 JSON", r["pass"] and r["evidence"]["summary"] == {"pass": 12, "fail": 0}, r)
with open(fake, "w") as f:
    f.write('import sys, json\na = sys.argv\nassert "--quick" in a\nout = a[a.index("--out") + 1]\n'
            'open(out, "w").write("# r")\n'
            'json.dump({"totals": {"PASS": 40, "FAIL": 2}, "results": [{"name": "py:tools/x/test_a.py", "status": "FAIL"},'
            ' {"name": "grab:flow", "status": "FAIL"}, {"name": "ok", "status": "PASS"}]}, open(out[:-3] + ".json", "w"))\n'
            'sys.exit(1)\n')
r = A.verify_testall({"_path": fake})
d = by_name(r, "--quick")["detail"]
check("讀 --out 報告：totals 與失敗項目", not r["pass"] and r["evidence"]["summary"] == {"PASS": 40, "FAIL": 2}
      and r["evidence"]["failed"] == ["py:tools/x/test_a.py", "grab:flow"] and "grab:flow" in d and r["evidence"]["report"], r)
check("報告寫在 OUTPUT_DIR/verify（不寫進 repo）", r["evidence"]["report"].startswith(os.path.join(TMP, "out", "verify")))
with open(fake, "w") as f:
    f.write('import sys\nprint("boom", file=sys.stderr)\nsys.exit(1)\n')
r = A.verify_testall({"_path": fake})
check("rc 1 沒有報告 → fail、附錯誤尾段", not r["pass"] and "boom" in by_name(r, "--quick")["detail"])

# ═══════════════════════════════════════════════════════════════════
print("5a. VERIFY_PROD_PORTS 解析不可 fail-open")
check("預設 → {8200, 18515}", A._parse_prod_ports(None) == {8200, 18515}, A._parse_prod_ports(None))
for raw in ("", "none", "abc", " , "):
    check(f"錯誤設定 {raw!r} → 退回預設（守門不關）", A._parse_prod_ports(raw) == {8200, 18515}, A._parse_prod_ports(raw))
check("合法設定 '8200,18515,9000' → 預設 + 9000", A._parse_prod_ports("8200,18515,9000") == {8200, 18515, 9000})
check("只寫 '8200' → 18515 仍在（只能加不能減）", A._parse_prod_ports("8200") == {8200, 18515}, A._parse_prod_ports("8200"))
check("貼成測試埠 '8201,18516' → 正式埠仍擋（另加這兩個）", {8200, 18515} <= A._parse_prod_ports("8201,18516"), A._parse_prod_ports("8201,18516"))

print("5. golden_replay")
glass = os.path.join(TMP, "glass")
os.makedirs(os.path.join(glass, "IP01"))
REPLAYS = []
OUT = {"before": [{"folder_name": "CCD01_000001_DEFAULT", "defect_count": 99}], "after": []}


def gr_handler(cmd, params):
    if cmd == "GET_STATUS":
        return {"status": "OK", "data": {"mode": GR_MODE[0], "recipe": "T550"}}
    if cmd == "LIST_DEFECT_FOLDERS":
        if "panel_hash" in params:
            known = bool(REPLAYS)
            return {"status": "OK", "panel_filtered": True, "panel_known": known,
                    "folders": OUT["after"] if known and params["panel_hash"] == REPLAYS[-1] else []}
        return {"status": "OK", "folders": OUT["before"] + (OUT["after"] if REPLAYS else [])}
    return {"status": "ERR", "error": "?"}


GR_MODE = ["rdma-process"]
gr = FakeNode(gr_handler)


def fake_replay(args, timeout):
    i = args.index("--panel")
    REPLAYS.append(int(args[i + 1], 16))
    fake_replay.args = args
    return 0, "[replay_glass] 送完", ""


A._replay_run = fake_replay
A._production_ports = lambda: (8200, 18515, False)
OUT["after"] = [{"folder_name": "CCD01_000002_DEFAULT", "defect_count": 12}, {"folder_name": "CCD01_000003_DEFAULT", "defect_count": 3},
                {"folder_name": "CCD02_000002_DEFAULT", "defect_count": 7}]
base = {"glass": glass, "ccds": "IP01,IP02", "dest": "127.0.0.1:18516", "ip": f"127.0.0.1:{gr.port}",
        "instance": "cfaoi-ip-prof", "baseline": {"1": 15, "IP02": 7}, "wait_s": 5, "poll_s": 0}
ok, msg = raises(A.verify_golden_replay, {"glass": glass}, contains="參數不足")
check("參數不足 → 錯誤列出缺哪些", ok and all(k in msg for k in ("dest", "ip", "instance", "baseline", "ccds 或 cams")), msg)
for label, over, want in [("instance=production", {"instance": "cfaoi-ip-production"}, "正式服務"),
                          ("instance=manual（現場在用）", {"instance": "cfaoi-ip-manual"}, "不可碰"),
                          ("dest 是正式 Spark", {"dest": "192.168.3.1:18516"}, "正式 Spark"),
                          ("ip 是正式 Spark", {"ip": "192.168.3.1:8201"}, "正式 Spark"),
                          ("dest 是正式埠 18515（任何主機，含 spark-03 同址的正式 / manual）", {"dest": "192.168.17.1:18515"}, "正式埠"),
                          ("ip 是正式埠 8200（任何主機）", {"ip": "192.168.17.1:8200"}, "正式埠")]:
    n0 = len(REPLAYS)
    ok, msg = raises(A.verify_golden_replay, dict(base, **over), contains=want)
    check(f"拒絕：{label}（且沒有送圖）", ok and len(REPLAYS) == n0, msg)
A.VERIFY_TEST_TARGETS = ["192.168.17.1"]
ok, msg = raises(A.verify_golden_replay, dict(base), contains="VERIFY_TEST_TARGETS")
check("設了測試目標清單 → 清單外拒絕", ok, msg)
A.VERIFY_TEST_TARGETS = []
A._production_ports = lambda: (gr.port, 18515, True)
ok, msg = raises(A.verify_golden_replay, dict(base), contains="本機正式服務")
check("本機正式服務的控制埠 → 拒絕", ok, msg)
A._production_ports = lambda: (8200, 18516, True)
ok, msg = raises(A.verify_golden_replay, dict(base), contains="RDMA 埠")
check("本機正式服務的 RDMA 埠 → 拒絕", ok, msg)
A._production_ports = lambda: (8200, 18515, False)
ok, msg = raises(A.verify_golden_replay, dict(base, dest="nohostport"), contains="host:port")
check("dest 格式錯 → 錯誤", ok, msg)
ok, msg = raises(A.verify_golden_replay, dict(base, glass=os.path.join(TMP, "nope")), contains="不存在")
check("glass 不存在 → 錯誤", ok, msg)
check("上面全部都沒送圖", not REPLAYS)

r = A.verify_golden_replay(dict(base))
check("與基準相同 → pass", r["pass"] and shape_ok(r), [c for c in r["checks"] if not c["pass"]])
check("每台缺陷數只算這一片（舊結果夾 99 不算）", r["evidence"]["per_cam"] == {"1": 15, "2": 7}, r["evidence"])
a = fake_replay.args
check("呼叫 replay_glass.py 帶 glass / ccds / dest / panel",
      a[1].endswith(os.path.join("tools", "autotune", "replay_glass.py")) and a[a.index("--ccds") + 1] == "IP01,IP02"
      and a[a.index("--dest") + 1] == "127.0.0.1:18516" and a[a.index("--glass") + 1] == os.path.realpath(glass), a)
check("panel hash 與查結果一致", r["evidence"]["panel"] == f"0x{REPLAYS[-1]:08X}")
r = A.verify_golden_replay(dict(base, baseline={"1": 14, "2": 7}))
c = by_name(r, "CCD01")
check("差 1 顆 → fail 並寫數字", not r["pass"] and "15 vs 基準 14" in c["detail"] and r["evidence"]["diff_cams"] == [1], c)
r = A.verify_golden_replay(dict(base, baseline={"1": 14, "2": 7}, tolerance=1))
check("容許 ±1 → pass", r["pass"])
r = A.verify_golden_replay(dict(base, baseline={"1": 15, "2": 7, "3": 4}))
check("基準有、結果沒有的台 → fail（沒有結果）", not r["pass"] and "沒有結果" in by_name(r, "CCD03")["detail"])
bf = os.path.join(TMP, "golden.json")
with open(bf, "w") as f:
    json.dump({"glass": "T550", "per_cam": {"IP01": 15, "IP02": 7}}, f)
r = A.verify_golden_replay(dict(base, baseline=bf, cams="1=IP01,2=IP02", ccds=None))
check("baseline 檔（per_cam）+ cams 寫法", r["pass"] and "--cams" in fake_replay.args, [c for c in r["checks"] if not c["pass"]])
GR_MODE[0] = "offline-tcp"
n0 = len(REPLAYS)
r = A.verify_golden_replay(dict(base))
check("測試 instance 不是 rdma-process → fail 且不送圖", not r["pass"] and len(REPLAYS) == n0)
GR_MODE[0] = "rdma-process"
r = A.verify_golden_replay(dict(base, ip=f"127.0.0.1:{free_port()}"))
check("測試 instance 連不上 → fail（不丟例外）", not r["pass"] and shape_ok(r))
A._replay_run = lambda args, timeout: (1, "", "RDMA connect failed")
r = A.verify_golden_replay(dict(base))
check("重播失敗 → fail 附原因", not r["pass"] and "RDMA connect failed" in by_name(r, "重播送完")["detail"])

# ═══════════════════════════════════════════════════════════════════
print("6. 經 TCP（代理 Handler）")
agent = A.Server(("127.0.0.1", 0), A.Handler)
threading.Thread(target=agent.serve_forever, daemon=True).start()


def agent_cmd(cmd, params):
    with socket.create_connection(("127.0.0.1", agent.server_address[1]), timeout=10) as s:
        s.sendall((json.dumps({"cmd": cmd, "seq": 7, "params": params}) + "\n").encode())
        buf = b""
        while not buf.endswith(b"\n"):
            buf += s.recv(65536)
    return json.loads(buf)


SVC.clear()
r = agent_cmd("VERIFY", {"action": "service", "port": node.port})
check("VERIFY service 經 TCP → OK + pass/checks/evidence", r["status"] == "OK" and r["seq"] == 7 and shape_ok(r["data"])
      and r["data"]["pass"] and r["data"]["action"] == "service", r)
r = agent_cmd("VERIFY", {"action": "reboot"})
check("錯 action → ERR 列出可用 action", r["status"] == "ERR" and "golden_replay" in r["error"], r)
r = agent_cmd("VERIFY", {"action": "golden_replay", "glass": glass})
check("golden_replay 參數不足 → ERR 訊息明確", r["status"] == "ERR" and "參數不足" in r["error"], r)
check("VERIFY 在命令白名單", "VERIFY" in A.COMMANDS)
agent.shutdown()
for n in (node, ip, gr):
    n.close()

print("\n全數通過" if not FAIL else f"\n{len(FAIL)} 項失敗：{FAIL}")
sys.exit(1 if FAIL else 0)
