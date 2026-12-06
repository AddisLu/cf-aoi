#!/usr/bin/env python3
"""離線測試 cfaoi_agent 的主機與網路命令：NETINFO / NETTEST / RESOURCE / NETSET。

  - NETINFO：假的 /sys/class/net 樹（暫存目錄）+ 假的 IPv4 清單 / 預設路由 → 欄位、略過 lo/docker/veth、同網段衝突。
  - NETTEST：參數驗證（主機名 / shell 字元 / 前導 0 / 埠型別 / 超過 16 個 → 整批拒絕、什麼都不跑）、
    對 127.0.0.1 實測 ping + TCP（開著的埠 / 關著的埠）、總時間上限。
  - RESOURCE：真的讀本機 /proc（唯讀）。
  - NETSET：驗證（網段重疊、遮罩、MTU、會切斷 Control）、apply / confirm / 自動回復 / 手動回復 / 代理重啟回復 /
    nmcli 不存在 / polkit 拒絕 —— 全部用「假 nmcli」（注入），**絕不動本機真的網卡**。
  - 版本：agent_version = 代理檔案雜湊、tools_rev（git repo / 非 git repo → None）、STATUS 保留舊欄位 version。
  - LOGS / DIAG：服務 stdout 寫檔（StandardOutput=append:… 或 UNIT_LOGFILES 對照表）→ 回檔尾 N 行 + journal 事件（假 systemctl）。
  - 最後真的啟動代理行程（ROLE=grab、OUTPUT_DIR=暫存），經 TCP 跑 NETINFO / RESOURCE / NETTEST 錯誤 / NETSET dry run
    （只驗證；不帶 apply）。
跑法：python3 tools/node_agent/test_agent_net.py    預期「全數通過」、exit 0
"""
import json
import os
import socket
import subprocess
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
TMP = tempfile.mkdtemp(prefix="agent_net_test_")
os.environ.update(OUTPUT_DIR=os.path.join(TMP, "out"), ROLE="grab", ALLOW="127.0.0.0/8")
sys.path.insert(0, HERE)
import cfaoi_agent as A  # noqa: E402

FAIL = []


def check(name, cond, detail=""):
    print(f"  {'PASS' if cond else 'FAIL'}  {name}{('  — ' + str(detail)) if detail and not cond else ''}")
    if not cond:
        FAIL.append(name)


def raises(fn, *a, contains=""):
    try:
        fn(*a)
    except (ValueError, RuntimeError) as e:
        return contains in str(e)
    return False


# ── 假 /sys/class/net ──
SYS = os.path.join(TMP, "sys", "class", "net")
DRV = os.path.join(TMP, "drivers")


def mk_iface(name, mac, oper, mtu, speed=None, carrier=None, driver=None, rdma=None):
    d = os.path.join(SYS, name)
    os.makedirs(d)
    for fn, v in (("address", mac), ("operstate", oper), ("mtu", str(mtu))):
        open(os.path.join(d, fn), "w").write(v + "\n")
    if speed is not None:
        open(os.path.join(d, "speed"), "w").write(f"{speed}\n")
    if carrier is not None:
        open(os.path.join(d, "carrier"), "w").write(f"{carrier}\n")
    if driver:
        os.makedirs(os.path.join(DRV, driver), exist_ok=True)
        os.makedirs(os.path.join(d, "device"), exist_ok=True)
        os.symlink(os.path.join(DRV, driver), os.path.join(d, "device", "driver"))
    if rdma:
        os.makedirs(os.path.join(d, "device", "infiniband", rdma))


mk_iface("lo", "00:00:00:00:00:00", "unknown", 65536)
mk_iface("docker0", "02:42:00:00:00:01", "down", 1500)
mk_iface("veth1234", "02:42:00:00:00:02", "up", 1500)
mk_iface("enp13s0", "aa:bb:cc:00:00:13", "up", 1500, speed=2500, carrier=1, driver="igc")
mk_iface("enp1s0f0np0", "aa:bb:cc:00:cc:18", "up", 9000, speed=100000, carrier=1, driver="mlx5_core", rdma="rocep1s0f0")
mk_iface("enp2s0f0", "aa:bb:cc:00:00:20", "up", 9000, speed=1000, carrier=1, driver="igb")
mk_iface("enp12s0", "aa:bb:cc:00:00:12", "down", 1500, speed=-1, driver="igc")     # 沒接線：speed = -1、無 carrier
ROUTE = os.path.join(TMP, "route")
open(ROUTE, "w").write(
    "Iface\tDestination\tGateway \tFlags\tRefCnt\tUse\tMetric\tMask\t\tMTU\tWindow\tIRTT\n"
    "enp1s0f0np0\t0011A8C0\t00000000\t0001\t0\t0\t101\t00FFFFFF\t0\t0\t0\n"
    "enp13s0\t00000000\t010AA8C0\t0003\t0\t0\t100\t00000000\t0\t0\t0\n")

ADDRS = {"lo": ["127.0.0.1/8"], "docker0": ["172.17.0.1/16"], "enp13s0": ["192.168.10.22/24"],
         "enp1s0f0np0": ["192.168.6.2/24"], "enp2s0f0": ["192.168.6.200/24", "169.254.0.5/16"],
         "enp12s0": []}
ROUTE_OF = {"192.168.10.1": "enp13s0", "127.0.0.1": "lo"}
A.NET_SYS, A.PROC_ROUTE = SYS, ROUTE
A._ipv4_addrs = lambda: {k: list(v) for k, v in ADDRS.items()}
A._route_iface = lambda ip: ROUTE_OF.get(ip, "")


# ── 假 nmcli（記錄每次呼叫、模擬連線設定）──
class FakeNM:
    def __init__(self):
        self.calls = []
        self.conns = {"enp13s0": {"name": "cfaoi-ctrl", "uuid": "u-ctrl", "type": "802-3-ethernet",
                                  "ipv4.method": "manual", "ipv4.addresses": "192.168.10.22/24", "mtu": "auto"},
                      "enp1s0f0np0": {"name": "cfaoi:rdma", "uuid": "u-rdma", "type": "802-3-ethernet",
                                      "ipv4.method": "manual", "ipv4.addresses": "192.168.6.2/24", "mtu": "9000"},
                      "enp2s0f0": {"name": "cam", "uuid": "u-cam", "type": "802-3-ethernet",
                                   "ipv4.method": "manual", "ipv4.addresses": "192.168.6.200/24, 169.254.0.5/16",
                                   "mtu": "9000"}}
        self.fail = {}                                 # {"modify"|"up"|"show": (rc, stderr)}
        self.ups = 0

    def by_uuid(self, u):
        return next(c for c in self.conns.values() if c["uuid"] == u)

    def __call__(self, *args, timeout=30):
        a = list(args)
        self.calls.append(a)
        if "show" in a and "--active" in a:
            if "show" in self.fail:
                return self.fail["show"][0], "", self.fail["show"][1]
            return 0, "".join(f"{c['name'].replace(':', chr(92) + ':')}:{c['uuid']}:{c['type']}:{dev}\n"
                              for dev, c in self.conns.items()), ""
        if a[:1] == ["-g"]:
            c = self.by_uuid(a[-1])
            vals = {"ipv4.method": c["ipv4.method"], "ipv4.addresses": c["ipv4.addresses"],
                    "802-3-ethernet.mtu": c["mtu"]}
            return 0, "\n".join(vals[k] for k in a[1].split(",")) + "\n", ""
        if a[:2] == ["con", "modify"]:
            if "modify" in self.fail:
                return self.fail["modify"][0], "", self.fail["modify"][1]
            c = self.by_uuid(a[3])
            kv = a[4:]
            for k, v in zip(kv[::2], kv[1::2]):
                c["mtu" if k.endswith(".mtu") else k] = v
            return 0, "", ""
        if "up" in a:
            self.ups += 1
            if "up" in self.fail:
                rc, msg = self.fail.pop("up")         # 只失敗一次（回復時的 up 成功）
                return rc, "", msg
            return 0, "", ""
        return 1, "", "unexpected"


NM = FakeNM()
A._nmcli = NM
A.NETSET_ROLLBACK_MIN = 1

print("1. NETINFO（假 /sys 樹）")
d = A.cmd_netinfo({})
names = [i["name"] for i in d["interfaces"]]
check("略過 lo / docker / veth", names == ["enp12s0", "enp13s0", "enp1s0f0np0", "enp2s0f0"], names)
rd = {i["name"]: i for i in d["interfaces"]}
x = rd["enp1s0f0np0"]
check("RDMA 卡欄位", x["is_rdma"] and x["rdma_dev"] == "rocep1s0f0" and x["driver"] == "mlx5_core"
      and x["speed_mbps"] == 100000 and x["mtu"] == 9000 and x["mac"] == "aa:bb:cc:00:cc:18"
      and x["ipv4"] == ["192.168.6.2/24"] and x["operstate"] == "up" and x["carrier"] == 1, x)
x = rd["enp12s0"]
check("沒接線的卡：speed -1、carrier None、非 RDMA", x["speed_mbps"] == -1 and x["carrier"] is None
      and not x["is_rdma"] and x["operstate"] == "down" and x["ipv4"] == [], x)
check("預設路由網卡", d["default_route_iface"] == "enp13s0", d["default_route_iface"])
check("hostname / role", d["hostname"] and d["role"] == "grab", d)
cf = d["conflicts"]
check("同網段衝突：enp1s0f0np0 vs enp2s0f0（192.168.6.0/24）", len(cf) == 1 and cf[0]["ifaces"] == ["enp1s0f0np0", "enp2s0f0"]
      and cf[0]["subnet"] == "192.168.6.0/24" and not cf[0]["link_local"], cf)

print("2. subnet_conflicts")
c = A.subnet_conflicts({"a": ["10.0.0.1/16"], "b": ["10.0.5.1/24"], "c": ["10.1.0.1/24"]})
check("/16 包住 /24 也算衝突、取大網段", len(c) == 1 and c[0]["subnet"] == "10.0.0.0/16", c)
c = A.subnet_conflicts({"a": ["169.254.0.1/16"], "b": ["169.254.0.2/16"]})
check("169.254 兩張 → link_local=true", len(c) == 1 and c[0]["link_local"], c)
check("同一張卡多個位址不算", A.subnet_conflicts({"a": ["10.0.0.1/24", "10.0.0.2/24"]}) == [])
check("docker / lo 不算", A.subnet_conflicts({"lo": ["127.0.0.1/8"], "docker0": ["10.0.0.1/24"],
                                           "a": ["10.0.0.2/24"]}) == [])

print("3. NETTEST 參數驗證（整批拒絕、什麼都不跑）")
ran = []
real_ping = A._ping
A._ping = lambda h, i: ran.append(h) or {"ok": True, "avg_ms": 0.1, "loss_pct": 0.0, "ping_error": ""}
bad = ["example.com", "1.2.3.4; rm -rf /", "1.2.3.4 -f", " 1.2.3.4", "1.2.3.256", "01.2.3.4", "$(id)",
       "1.2.3.4\n", "-I", "", None, 123, "224.0.0.1", "0.0.0.0", "255.255.255.255", "::1"]
for h in bad:
    check(f"拒絕 host {h!r}", raises(A.cmd_nettest, {"targets": [{"host": "127.0.0.1"}, {"host": h}]}))
for pt in ("80", 0, 70000, True, 1.5):
    check(f"拒絕 port {pt!r}", raises(A.cmd_nettest, {"targets": [{"host": "127.0.0.1", "port": pt}]}, contains="port"))
check("拒絕 0 個 / 17 個 / 非陣列 / 非物件",
      raises(A.cmd_nettest, {"targets": []}) and raises(A.cmd_nettest, {"targets": [{"host": "127.0.0.1"}] * 17})
      and raises(A.cmd_nettest, {"targets": "127.0.0.1"}) and raises(A.cmd_nettest, {"targets": ["127.0.0.1"]}))
check("驗證失敗時沒有跑任何 ping", ran == [], ran)

A.NETTEST_BUDGET_S = 0.5
A._ping = lambda h, i: time.sleep(3) or {"ok": True, "avg_ms": 1, "loss_pct": 0, "ping_error": ""}
t0 = time.monotonic()
r = A.cmd_nettest({"targets": [{"host": "127.0.0.1"}]})
check("總時間上限：卡住的目標回 timeout、整體不等它", time.monotonic() - t0 < 1.5
      and r["results"][0]["error"] == "timeout", r)
A._ping, A.NETTEST_BUDGET_S = real_ping, 6.0

print("4. NETTEST 實測 127.0.0.1（真 ping + TCP）")
ls = socket.socket()
ls.bind(("127.0.0.1", 0))
ls.listen(4)
open_port = ls.getsockname()[1]
s2 = socket.socket()
s2.bind(("127.0.0.1", 0))
closed_port = s2.getsockname()[1]
s2.close()
A._ipv4_addrs = lambda: {"lo": ["127.0.0.1/8"]}
t0 = time.monotonic()
r = A.cmd_nettest({"targets": [{"host": "127.0.0.1", "port": open_port}, {"host": "127.0.0.1", "port": closed_port},
                               {"host": "127.0.0.1"}]})
el = time.monotonic() - t0
res = r["results"]
check("ping 127.0.0.1 ok + avg_ms", res[0]["ok"] and isinstance(res[0]["avg_ms"], float) and res[0]["loss_pct"] == 0.0, res[0])
check("開著的埠 port_ok=true", res[0]["port_ok"] is True and res[0]["port_ms"] is not None, res[0])
check("關著的埠 port_ok=false、refused、白話提示", res[1]["port_ok"] is False and res[1]["port_error"] == "refused"
      and "沒有服務在聽" in res[1]["hint"], res[1])
check("沒給 port → port_ok=None", res[2]["port_ok"] is None, res[2])
check(f"3 個目標並行 < 6 s（{el:.2f}s）", el < 6.0)
ls.close()
A._ipv4_addrs = lambda: {k: list(v) for k, v in ADDRS.items()}
iface, src = A._src_iface_for("192.168.6.9", ADDRS)
check("自動選 -I：最長前綴同網段的網卡", (iface, src) in (("enp1s0f0np0", "192.168.6.2"), ("enp2s0f0", "192.168.6.200")), iface)
check("沒有同網段 → 不帶 -I", A._src_iface_for("10.9.9.9", ADDRS) == ("", ""))

print("5. RESOURCE（真的讀本機 /proc，唯讀）")
r = A.cmd_resource({})
check("欄位齊、範圍合理", 0 <= r["cpu_pct"] <= 100 and r["mem_total_mb"] > 0 and 0 <= r["mem_used_pct"] <= 100
      and r["uptime_s"] > 0 and isinstance(r["gpu"], list) and r["load1"] >= 0, r)

print("6. NETSET 驗證（dry run）")
check("不存在的網卡 → ERR", raises(A.cmd_netset, {"_peer": "192.168.10.1", "iface": "eth9", "ipv4": "10.0.0.1/24"},
                                  contains="沒有這張網卡"))
for bad_if in ("lo", "docker0", "enp13s0;ls", "-x", "../etc", "a" * 20):
    check(f"拒絕 iface {bad_if!r}", raises(A.cmd_netset, {"iface": bad_if, "ipv4": "10.0.0.1/24"}))
check("ipv4 / mtu 都沒給 → ERR", raises(A.cmd_netset, {"iface": "enp12s0"}, contains="至少"))
v = A.cmd_netset({"_peer": "192.168.10.1", "iface": "enp12s0", "ipv4": "192.168.20.1/24"})
check("網卡沒有 NM 連線 → problem 說明要工程師建立", not v["ok"] and any("nmcli con add" in s for s in v["problems"]), v)
NM.conns["enp12s0"] = {"name": "spare", "uuid": "u-spare", "type": "802-3-ethernet", "ipv4.method": "disabled",
                       "ipv4.addresses": "", "mtu": "auto"}
v = A.cmd_netset({"_peer": "192.168.10.1", "iface": "enp12s0", "ipv4": "192.168.20.1/24", "mtu": 9000})
check("乾淨的變更 → ok、dry_run、不切斷 Control、沒有內部欄位", v["dry_run"] and v["ok"] and not v["would_cut_control"]
      and v["new"] == {"ipv4": ["192.168.20.1/24"], "mtu": 9000} and v["connection"] == "spare"
      and not any(k.startswith("_") for k in v), v)
v = A.cmd_netset({"_peer": "192.168.10.1", "iface": "enp12s0", "ipv4": "192.168.6.50/24"})
check("與其他網卡同網段 → problem（2026-12-03 事故）", not v["ok"] and any("同網段" in s for s in v["problems"])
      and sum("同網段" in s for s in v["problems"]) == 2, v["problems"])
v = A.cmd_netset({"_peer": "192.168.10.1", "iface": "enp12s0", "ipv4": "192.168.0.0/16"})
check("大網段包住別人 / 網段位址 → problem", not v["ok"], v["problems"])
for bad_ip in ("1.2.3.4/33", "1.2.3.4", "192.168.20.0/24", "192.168.20.255/24", "127.0.0.5/8", "a.b.c.d/24",
               "1.2.3.4/24; reboot", "192.168.20.1/4"):
    v = A.cmd_netset({"_peer": "", "iface": "enp12s0", "ipv4": bad_ip})
    check(f"拒絕 ipv4 {bad_ip!r}", not v["ok"], v)
for bad_mtu in (100, 9217, "9000", True):
    v = A.cmd_netset({"_peer": "", "iface": "enp12s0", "mtu": bad_mtu})
    check(f"拒絕 mtu {bad_mtu!r}", not v["ok"] and any("mtu" in s for s in v["problems"]), v["problems"])
v = A.cmd_netset({"_peer": "192.168.10.1", "iface": "enp13s0", "ipv4": "192.168.10.23/24"})
check("改到 Control 那張 → would_cut_control + problem", v["would_cut_control"] and v["peer_route_iface"] == "enp13s0"
      and not v["ok"] and any("allow_control_iface" in s for s in v["problems"]), v)
v = A.cmd_netset({"_peer": "192.168.10.1", "iface": "enp13s0", "ipv4": "192.168.10.23/24", "allow_control_iface": True})
check("帶 allow_control_iface=true → ok（仍標 would_cut_control）", v["ok"] and v["would_cut_control"], v["problems"])
v = A.cmd_netset({"_peer": "192.168.10.1", "iface": "enp2s0f0", "ipv4": "192.168.7.200/24"})
check("整組取代 → 警告會移除哪些位址", v["removes"] == ["192.168.6.200/24", "169.254.0.5/16"]
      and any("會移除" in w for w in v["warnings"]), v)
v = A.cmd_netset({"_peer": "192.168.10.1", "iface": "enp1s0f0np0", "mtu": 1500})
check("RDMA 卡改 MTU → 警告兩端要一致", v["ok"] and any("RDMA" in w for w in v["warnings"]), v)
check("dry run 只叫唯讀的 nmcli（沒有 modify / up）", all("modify" not in c and "up" not in c for c in NM.calls), NM.calls)
NM.fail["show"] = (127, "not found: nmcli")
v = A.cmd_netset({"_peer": "", "iface": "enp12s0", "ipv4": "192.168.20.1/24"})
check("沒有 nmcli → 清楚的中文說明", not v["ok"] and any("NetworkManager" in s for s in v["problems"]), v["problems"])
del NM.fail["show"]
check("一般 ValueError 例外不殺代理（未知 action）", raises(A.cmd_netset, {"action": "zap"}, contains="action"))

print("7. NETSET apply / confirm / 自動回復 / 手動回復（假 nmcli）")
spare = NM.conns["enp12s0"]
r = A.cmd_netset({"_peer": "192.168.10.1", "iface": "enp12s0", "ipv4": "192.168.20.1/24", "mtu": 9000,
                  "apply": True, "rollback_s": 5})
check("apply → applied + token + rollback_in_s", r["applied"] and len(r["token"]) == 16 and r["rollback_in_s"] == 5
      and r["previous"] == {"method": "disabled", "addresses": "", "mtu": "auto"}, r)
check("nmcli 改了設定並 up", spare["ipv4.addresses"] == "192.168.20.1/24" and spare["ipv4.method"] == "manual"
      and spare["mtu"] == "9000" and NM.ups == 1, spare)
check("未確認狀態檔已寫（代理重啟可回復）", os.path.isfile(A.NETSET_STATE_FILE))
check("status 有 pending、不洩漏 token", (lambda s: s["pending"]["iface"] == "enp12s0" and "token" not in json.dumps(s))(
    A.cmd_netset({"action": "status"})))
check("還沒確認又來一次 apply → 拒絕", raises(A.cmd_netset, {"iface": "enp12s0", "ipv4": "192.168.21.1/24", "apply": True},
                                         contains="還沒確認"))
check("confirm token 錯 → ERR", raises(A.cmd_netset, {"action": "confirm", "token": "nope"}, contains="token"))
c = A.cmd_netset({"action": "confirm", "token": r["token"]})
check("confirm → 保留新設定、計時器取消、狀態檔刪除", c["confirmed"] and spare["ipv4.addresses"] == "192.168.20.1/24"
      and A._NS["timer"] is None and A._NS["pending"] is None and not os.path.isfile(A.NETSET_STATE_FILE), c)
check("confirm 之後再 confirm → 沒有待確認", raises(A.cmd_netset, {"action": "confirm", "token": r["token"]},
                                              contains="沒有待確認"))

r = A.cmd_netset({"_peer": "192.168.10.1", "iface": "enp12s0", "ipv4": "192.168.22.1/24", "apply": True, "rollback_s": 1})
check("apply（1 s 回復）", r["applied"] and spare["ipv4.addresses"] == "192.168.22.1/24", r)
time.sleep(1.6)
st = A.cmd_netset({"action": "status"})
check("逾時自動回復原設定", spare["ipv4.addresses"] == "192.168.20.1/24" and spare["mtu"] == "9000"
      and st["pending"] is None and st["last"]["event"] == "auto_rollback" and st["last"]["ok"], (spare, st))
check("逾時後 confirm → 沒有待確認（說明最後事件）", raises(A.cmd_netset, {"action": "confirm", "token": r["token"]},
                                                 contains="auto_rollback"))

r = A.cmd_netset({"_peer": "192.168.10.1", "iface": "enp12s0", "ipv4": "192.168.23.1/24", "apply": True, "rollback_s": 30})
rb = A.cmd_netset({"action": "rollback"})
check("手動 rollback → 立即回復", rb["rolled_back"] and spare["ipv4.addresses"] == "192.168.20.1/24"
      and A._NS["pending"] is None and A._NS["timer"] is None, (rb, spare))

r = A.cmd_netset({"_peer": "192.168.10.1", "iface": "enp12s0", "ipv4": "192.168.24.1/24", "apply": True, "rollback_s": 30})
A._NS["timer"].cancel()                                # 模擬代理死掉：計時器沒了、記憶體狀態沒了，只剩狀態檔
A._NS.update(pending=None, timer=None)
ok = A.netset_recover_on_start()
check("代理重啟 → 依狀態檔回復", ok is True and spare["ipv4.addresses"] == "192.168.20.1/24"
      and not os.path.isfile(A.NETSET_STATE_FILE) and A._NS["last"]["event"] == "restart_rollback", spare)
check("沒有狀態檔 → 重啟不做事", A.netset_recover_on_start() is None)

NM.fail["modify"] = (4, "Error: Failed to modify connection 'spare': Insufficient privileges")
check("polkit 拒絕 → 中文說明請工程師給權限、不用 sudo",
      raises(A.cmd_netset, {"iface": "enp12s0", "ipv4": "192.168.25.1/24", "apply": True}, contains="polkit"))
check("modify 失敗 → 沒有 pending、沒有狀態檔", A._NS["pending"] is None and not os.path.isfile(A.NETSET_STATE_FILE))
del NM.fail["modify"]
NM.fail["up"] = (4, "Error: Connection activation failed: IP configuration could not be reserved")
check("up 失敗 → 立即回復並回報",
      raises(A.cmd_netset, {"iface": "enp12s0", "ipv4": "192.168.26.1/24", "apply": True}, contains="已回復原設定"))
check("up 失敗後設定是原值、無 pending", spare["ipv4.addresses"] == "192.168.20.1/24" and A._NS["pending"] is None, spare)
check("apply 時驗證不過 → 不叫 modify", (lambda n: raises(A.cmd_netset, {"iface": "enp12s0", "ipv4": "192.168.6.9/24",
                                                                       "apply": True}, contains="同網段")
                                       and n == sum(c[:2] == ["con", "modify"] for c in NM.calls))(
    sum(c[:2] == ["con", "modify"] for c in NM.calls)))
log = open(A.NETSET_LOG, encoding="utf-8").read()
check("稽核記錄：每個請求都有、含來源", log.count("request from") >= 20 and "192.168.10.1" in log
      and "auto_rollback" in log and "confirmed" in log, log[-500:])
check("nmcli 一律以 uuid 指定連線（名稱含冒號也安全）", all(c[c.index("uuid") + 1].startswith("u-")
                                                    for c in NM.calls if "uuid" in c))

print("7a. NETSET 還原：舊 ipv4.method 讀不到（空）→ 不可退成 auto（DHCP）")
check("_restore_method：有舊位址 → manual", A._restore_method({"method": "", "addresses": "192.168.10.22/24"}) == "manual")
check("_restore_method：沒位址 → disabled", A._restore_method({"method": "", "addresses": ""}) == "disabled")
check("_restore_method：有舊 method 照用", A._restore_method({"method": "auto", "addresses": ""}) == "auto"
      and A._restore_method({"method": "manual", "addresses": "1.2.3.4/24"}) == "manual")
ctrl = NM.conns["enp13s0"]
ctrl["ipv4.method"] = ""                               # 模擬 nmcli 讀回空的 method
r = A.cmd_netset({"_peer": "192.168.10.1", "iface": "enp13s0", "ipv4": "192.168.10.23/24", "apply": True,
                  "allow_control_iface": True, "rollback_s": 30})
check("apply 時記下的舊 method 是空值", r["previous"]["method"] == "" and r["previous"]["addresses"] == "192.168.10.22/24", r)
rb = A.cmd_netset({"action": "rollback"})
check("rollback → manual + 舊位址（不是 auto）", rb["rolled_back"] and ctrl["ipv4.method"] == "manual"
      and ctrl["ipv4.addresses"] == "192.168.10.22/24", ctrl)
check("nmcli 呼叫沒有任何 ipv4.method auto", not any("ipv4.method" in c and c[c.index("ipv4.method") + 1] == "auto"
                                                     for c in NM.calls), [c for c in NM.calls if "ipv4.method" in c][-2:])

print("7b. 版本：agent_version / tools_rev")
import hashlib  # noqa: E402
with open(os.path.join(HERE, "cfaoi_agent.py"), "rb") as f:
    want_hash = hashlib.sha256(f.read()).hexdigest()[:12]
check("AGENT_HASH = 代理檔案 sha256 前 12 碼", A.AGENT_HASH == want_hash, A.AGENT_HASH)
_repo0 = A.REPO
try:
    A.REPO = TMP                                       # 暫存目錄：不是 git repo
    check("tools_rev：非 git repo → None", A.tools_rev() is None, A.tools_rev())
    A.REPO = os.path.join(TMP, "不存在")
    check("tools_rev：REPO 不存在 → None", A.tools_rev() is None)
    # 暫存 git repo：tools/ 與 HEAD 一致 → 最後 commit 短碼；只 checkout tools/（HEAD 不動、tools/ 不同）→ None
    g = os.path.join(TMP, "gitrepo")
    os.makedirs(os.path.join(g, "tools"), exist_ok=True)
    G = lambda *a: subprocess.run(["git", "-C", g, "-c", "user.name=t", "-c", "user.email=t@t", *a],
                                  capture_output=True, text=True)
    G("init", "-q")
    open(os.path.join(g, "tools", "a.py"), "w").write("1\n")
    G("add", "-A"); G("commit", "-qm", "c1")
    A.REPO = g
    want = G("log", "-1", "--format=%h", "--", "tools/").stdout.strip()
    check("tools_rev：tools/ 與 HEAD 一致 → tools/ 最後 commit 短碼", A.tools_rev() == want and bool(want), (A.tools_rev(), want))
    open(os.path.join(g, "tools", "a.py"), "w").write("2\n")
    G("add", "tools/")                                 # 模擬 checkout <sha> -- tools/：進 index、HEAD 不動
    check("tools_rev：tools/ 與 HEAD 不同（只更新 tools/）→ None", A.tools_rev() is None, A.tools_rev())
    A.REPO = TMP
    st = A.status()
    check("STATUS：agent_version / agent_protocol / tools_rev / 舊欄位 version 都在",
          st["agent_version"] == want_hash and st["agent_protocol"] == A.VERSION
          and "tools_rev" in st and st["tools_rev"] is None and "version" in st, st)
finally:
    A.REPO = _repo0

print("7c. LOGS / DIAG：服務 stdout 寫檔（spark-03 cfaoi-ip-manual，systemctl --user）")
import base64 as _b64, io as _io, tarfile as _tar  # noqa: E401,E402
_saved = {k: getattr(A, k) for k in ("run", "_user_systemctl", "unit_is_user", "UNITS", "status")}
LOGDIR = os.path.join(TMP, "unitlogs")
os.makedirs(LOGDIR)
manual_log = os.path.join(LOGDIR, "ip_rdma_manual.log")
with open(manual_log, "w", encoding="utf-8") as f:
    f.write("".join(f"rdma line {i}\n" for i in range(1, 1001)))
JOURNAL = "2026-12-05T10:00:00+0800 spark-03 systemd[1234]: Started cfaoi-ip-manual.service.\n"
SHOW = {}                                      # unit → systemctl show 的 StandardOutput/StandardError 輸出
CALLS = []


def fake_run(args, timeout=30):
    CALLS.append(list(args))
    if args[:2] == ["systemctl", "show"]:
        return 0, SHOW.get(args[2], "StandardOutput=journal\nStandardError=inherit\n"), ""
    if args[0] == "journalctl":
        return 0, JOURNAL, ""
    return 0, "", ""


def fake_user_systemctl(*args, timeout=60):
    CALLS.append(["systemctl", "--user", *args])
    if args[:1] == ("show",):
        return 0, SHOW.get(args[1], "StandardOutput=journal\nStandardError=inherit\n"), ""
    return 0, "", ""


try:
    A.run, A._user_systemctl = fake_run, fake_user_systemctl
    A.UNITS = {"cfaoi-ip-production": "IP 生產", "cfaoi-ip-manual": "IP 手動"}
    A.unit_is_user = lambda u: u == "cfaoi-ip-manual"
    A.status = lambda: {"hostname": "fake"}
    check("_stdio_path：append:/file:/truncate: → 路徑；journal → 空",
          A._stdio_path("append:/a/b.log") == "/a/b.log" and A._stdio_path("file:/x") == "/x"
          and A._stdio_path("truncate:/y") == "/y" and A._stdio_path("journal") == "" and A._stdio_path("") == "")

    # (1) unit 的 StandardOutput=append:… → 讀這個檔（使用者層用 systemctl --user show）
    SHOW["cfaoi-ip-manual"] = f"StandardOutput=append:{manual_log}\nStandardError=inherit\n"
    CALLS.clear()
    r = A.cmd_logs({"unit": "cfaoi-ip-manual", "lines": 5})
    check("unit_log_file：使用者層 unit 用 systemctl --user show 讀 StandardOutput",
          any(c[:3] == ["systemctl", "--user", "show"] for c in CALLS), CALLS)
    check("LOGS：回 log_file 路徑", r.get("log_file") == manual_log, r)
    t = r["text"]
    check("LOGS：檔尾 N 行（996–1000）、不含更早的行",
          "rdma line 996\n" in t and "rdma line 1000\n" in t and "rdma line 995\n" not in t, t[:300])
    check("LOGS：附 journal 的 systemd 事件、在程式輸出之後",
          "Started cfaoi-ip-manual" in t and t.index("systemd 事件") > t.index("rdma line 1000"), t[-300:])
    check("LOGS：journal 用 --user-unit", any(c[:3] == ["journalctl", "--user-unit", "cfaoi-ip-manual"] for c in CALLS), CALLS)

    # (2) StandardOutput 沒寫檔 → 用對照表 UNIT_LOGFILES
    SHOW["cfaoi-ip-manual"] = "StandardOutput=journal\nStandardError=inherit\n"
    _map0 = dict(A.UNIT_LOGFILES)
    A.UNIT_LOGFILES["cfaoi-ip-manual"] = manual_log
    r = A.cmd_logs({"unit": "cfaoi-ip-manual", "lines": 3})
    check("LOGS：StandardOutput 不是檔 → 用 UNIT_LOGFILES 對照表", r.get("log_file") == manual_log
          and "rdma line 998\n" in r["text"] and "rdma line 997\n" not in r["text"], r)
    check("UNIT_LOGFILES 預設：cfaoi-ip-manual → OUTPUT_DIR/_diag/ip_rdma_manual.log",
          _map0.get("cfaoi-ip-manual") == os.path.join(A.OUTPUT_DIR, "_diag", "ip_rdma_manual.log"), _map0)

    # (3) 檔案不存在 → 退回只有 journal（舊行為：沒有 log_file 欄位）
    A.UNIT_LOGFILES["cfaoi-ip-manual"] = os.path.join(LOGDIR, "不存在.log")
    SHOW["cfaoi-ip-manual"] = f"StandardOutput=append:{os.path.join(LOGDIR, '也不存在.log')}\n"
    r = A.cmd_logs({"unit": "cfaoi-ip-manual", "lines": 3})
    check("LOGS：log 檔不存在 → 只回 journal（舊格式）", r == {"unit": "cfaoi-ip-manual", "text": JOURNAL}, r)

    # (4) 系統層服務、journal 輸出 → 舊行為不變（-u、無 log_file）
    CALLS.clear()
    r = A.cmd_logs({"unit": "cfaoi-ip-production", "lines": 10})
    check("LOGS：一般 journal 服務 → 舊格式、用 -u", r == {"unit": "cfaoi-ip-production", "text": JOURNAL}
          and any(c[:3] == ["journalctl", "-u", "cfaoi-ip-production"] for c in CALLS), (r, CALLS))
    check("LOGS：不允許的服務仍擋", raises(A.cmd_logs, {"unit": "sshd"}, contains="不允許"))

    # (5) 檔尾讀取：大檔只讀最後一段、第一行切半丟掉
    _cap0 = A.LOGFILE_TAIL_CAP
    A.LOGFILE_TAIL_CAP = 100
    tl = A.tail_file(manual_log, 1000)
    check("tail_file：大檔只讀最後 CAP bytes、行完整", tl.endswith("rdma line 1000\n")
          and all(x.startswith("rdma line ") for x in tl.splitlines()) and len(tl) <= 100, tl)
    A.LOGFILE_TAIL_CAP = _cap0
    empty = os.path.join(LOGDIR, "empty.log"); open(empty, "w").close()
    check("tail_file：空檔 → 空字串", A.tail_file(empty, 10) == "")

    # (6) DIAG：診斷包帶 logfile_<unit>.log
    A.UNIT_LOGFILES["cfaoi-ip-manual"] = manual_log
    d = A.cmd_diag({})
    with _tar.open(fileobj=_io.BytesIO(_b64.b64decode(d["base64"])), mode="r:gz") as tf:
        names = tf.getnames()
        lf = [n for n in names if n.endswith("/logfile_cfaoi-ip-manual.log")]
        body = tf.extractfile(lf[0]).read().decode("utf-8") if lf else ""
    check("DIAG：含 logfile_cfaoi-ip-manual.log（檔頭路徑 + 內容）",
          bool(lf) and body.startswith(f"# {manual_log}") and "rdma line 1000" in body, names)
    check("DIAG：journal_cfaoi-ip-manual.log 仍在、沒寫檔的服務不多出 logfile_",
          any(n.endswith("/journal_cfaoi-ip-manual.log") for n in names)
          and not any(n.endswith("/logfile_cfaoi-ip-production.log") for n in names), names)
    A.UNIT_LOGFILES.clear(); A.UNIT_LOGFILES.update(_map0)
finally:
    for k, v in _saved.items():
        setattr(A, k, v)

# ip 角色的服務清單：label 中性（在不是 --user 跑的主機上也不誤導）
_r = subprocess.run([sys.executable, "-c", "import json,cfaoi_agent as A; print(json.dumps(A.UNITS, ensure_ascii=False))"],
                    cwd=HERE, capture_output=True, text=True, env={**os.environ, "ROLE": "ip"}, timeout=30)
_ip_units = json.loads(_r.stdout.strip().splitlines()[-1]) if _r.returncode == 0 and _r.stdout.strip() else {}
check("ip 角色 UNITS：production / offline / manual，manual label =「IP 手動 / 實驗」（不寫使用者層）",
      list(_ip_units) == ["cfaoi-ip-production", "cfaoi-ip-offline", "cfaoi-ip-manual"]
      and _ip_units.get("cfaoi-ip-manual") == "IP 手動 / 實驗", (_ip_units, _r.stderr[-300:]))

print("8. 真的啟動代理（TCP；只跑唯讀命令與 dry run）")
s = socket.socket()
s.bind(("127.0.0.1", 0))
port = s.getsockname()[1]
s.close()
env = dict(os.environ, ROLE="grab", PORT=str(port), OUTPUT_DIR=os.path.join(TMP, "e2e"), ALLOW="127.0.0.0/8",
           REPO=TMP)                                   # 非 git repo → tools_rev 應為 null
proc = subprocess.Popen([sys.executable, os.path.join(HERE, "cfaoi_agent.py")], env=env,
                        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
for _ in range(50):
    try:
        socket.create_connection(("127.0.0.1", port), timeout=0.2).close()
        break
    except OSError:
        time.sleep(0.1)


def call(cmd, params):
    with socket.create_connection(("127.0.0.1", port), timeout=30) as c:
        c.sendall((json.dumps({"cmd": cmd, "seq": 7, "params": params}) + "\n").encode())
        buf = b""
        while not buf.endswith(b"\n"):
            chunk = c.recv(65536)
            if not chunk:
                break
            buf += chunk
    return json.loads(buf)


try:
    r = call("STATUS", {})
    d = r.get("data") or {}
    check("STATUS（TCP）：agent_version = 檔案雜湊、tools_rev = null、version 保留", r["status"] == "OK"
          and d.get("agent_version") == want_hash and "tools_rev" in d and d["tools_rev"] is None
          and d.get("version") == "" and d.get("agent_protocol") == "1", d)
    r = call("NETINFO", {})
    d = r.get("data") or {}
    check("NETINFO OK、有網卡、沒有 lo", r["status"] == "OK" and r["seq"] == 7 and d["interfaces"]
          and all(i["name"] != "lo" for i in d["interfaces"]), r)
    r = call("RESOURCE", {})
    check("RESOURCE OK", r["status"] == "OK" and r["data"]["mem_total_mb"] > 0, r)
    r = call("NETTEST", {"targets": [{"host": "127.0.0.1; reboot"}]})
    check("NETTEST 壞主機 → ERR", r["status"] == "ERR" and "IPv4" in r["error"], r)
    r = call("NETTEST", {"targets": [{"host": "127.0.0.1", "port": port}]})
    check("NETTEST 127.0.0.1 + 代理埠", r["status"] == "OK" and r["data"]["results"][0]["ok"]
          and r["data"]["results"][0]["port_ok"] is True, r)
    # dry run：找一張有位址的卡 A 與另一張卡 B，把 A 的網段給 B → 必須報同網段（唯讀，不帶 apply）
    ifs = [i for i in d["interfaces"]]
    a = next((i for i in ifs if any(not c.startswith("169.254.") for c in i["ipv4"])), None)
    b = next((i for i in ifs if a and i["name"] != a["name"]), None)
    if a and b:
        ca = next(c for c in a["ipv4"] if not c.startswith("169.254."))
        import ipaddress
        n = ipaddress.ip_interface(ca).network
        probe = f"{n.network_address + 1 if str(n.network_address + 1) != ca.split('/')[0] else n.network_address + 2}/{n.prefixlen}"
        r = call("NETSET", {"iface": b["name"], "ipv4": probe, "_peer": "192.168.10.1"})
        v = r.get("data") or {}
        check(f"NETSET dry run（{b['name']} ← {probe}）→ 同網段 problem、未套用", r["status"] == "OK" and v.get("dry_run")
              and not v["ok"] and any("同網段" in s for s in v["problems"]), r)
        check("_peer 由代理以真正來源覆蓋（客戶端偽造無效）", v.get("peer") == "127.0.0.1"
              and v.get("would_cut_control") is False, v.get("peer"))
    else:
        print("  SKIP  本機網卡不足，略過真機 dry run")
    r = call("NETSET", {"action": "status"})
    check("NETSET status：沒有 pending", r["status"] == "OK" and r["data"]["pending"] is None, r)
finally:
    proc.terminate()
    proc.wait(timeout=10)

print("\n" + ("全數通過" if not FAIL else f"失敗 {len(FAIL)} 項：{FAIL}"))
sys.exit(1 if FAIL else 0)
