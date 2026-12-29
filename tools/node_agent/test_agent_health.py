#!/usr/bin/env python3
"""cfaoi_health 單元測試（假 sysfs、假 nvidia-smi / nvme / journalctl、假交換機 console 輸出）。
不需要 Linux 硬體；Windows 上也能跑：python -I tools/node_agent/test_agent_health.py"""
import json
import os
import shutil
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import cfaoi_health as H  # noqa: E402

FAIL = []


def check(name, cond, detail=""):
    print(("  ✓ " if cond else "  ✗ ") + name + ("" if cond else f"  → {detail}"))
    if not cond:
        FAIL.append(name)


def w(path, text):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        f.write(str(text))


TMP = tempfile.mkdtemp(prefix="agent_health_test_")
H.HWMON_SYS = os.path.join(TMP, "hwmon")
H.NET_SYS = os.path.join(TMP, "net")
H.IB_SYS = os.path.join(TMP, "ib")
H.NVME_SYS = os.path.join(TMP, "nvme")
TH = dict(H.DEFAULTS)


def by_id(items, prefix):
    return [i for i in items if i["id"].startswith(prefix)]


print("== hwmon 溫度 / 風扇")
w(f"{H.HWMON_SYS}/hwmon0/name", "coretemp")
w(f"{H.HWMON_SYS}/hwmon0/temp1_input", 52000)
w(f"{H.HWMON_SYS}/hwmon0/temp1_label", "Package id 0")
w(f"{H.HWMON_SYS}/hwmon0/temp2_input", 87000)            # 最熱的那顆 → 代表這顆晶片
w(f"{H.HWMON_SYS}/hwmon1/name", "nvme")
w(f"{H.HWMON_SYS}/hwmon1/temp1_input", 81500)
w(f"{H.HWMON_SYS}/hwmon2/name", "mlx5")
w(f"{H.HWMON_SYS}/hwmon2/temp1_input", 65000)
w(f"{H.HWMON_SYS}/hwmon2/temp1_crit", 105000)
w(f"{H.HWMON_SYS}/hwmon3/name", "nct6798")
w(f"{H.HWMON_SYS}/hwmon3/temp1_input", -128000)          # 未接感測器 → 忽略
w(f"{H.HWMON_SYS}/hwmon3/fan1_input", 0)
w(f"{H.HWMON_SYS}/hwmon3/fan1_min", 300)                  # 有下限又 0 rpm → 停轉
w(f"{H.HWMON_SYS}/hwmon3/fan2_input", 0)                  # 沒下限的 0 rpm → 空插座，不列
w(f"{H.HWMON_SYS}/hwmon3/fan3_input", 1200)
items = H.hwmon_items(TH)
cpu = by_id(items, "temp:coretemp")
check("CPU 取最熱 87°C、≥85 → warn", cpu and cpu[0]["value"] == 87.0 and cpu[0]["level"] == "warn", cpu)
nv = by_id(items, "temp:nvme")
check("NVMe 81.5°C ≥ 80 → bad、歸「儲存」", nv and nv[0]["level"] == "bad" and nv[0]["cat"] == "儲存", nv)
mlx = by_id(items, "temp:mlx5")
check("網卡 65°C 用自帶 crit 105 → ok", mlx and mlx[0]["level"] == "ok" and mlx[0]["crit"] == 105.0, mlx)
check("-128°C 未接感測器不列", not by_id(items, "temp:nct6798"), by_id(items, "temp:nct6798"))
fans = by_id(items, "fan:")
check("風扇：停轉 → bad；空插座不列；1200 rpm ok", len(fans) == 2 and fans[0]["level"] == "bad" and fans[1]["level"] == "ok",
      fans)

print("== 記憶體 / 開機 / 校時 / 服務")
mi = os.path.join(TMP, "meminfo")
w(mi, "MemTotal: 1000000 kB\nMemAvailable: 40000 kB\n")
m = H.memory_item(TH, mi)
check("可用 4% < 5% → bad", m["level"] == "bad" and m["value"] == 4.0, m)
w(mi, "MemTotal: 1000000 kB\nMemAvailable: 500000 kB\n")
check("可用 50% → ok", H.memory_item(TH, mi)["level"] == "ok")
up = os.path.join(TMP, "uptime")
w(up, "120.5 300.0")
check("開機 2 分鐘 → warn", H.uptime_item(TH, up)["level"] == "warn")
w(up, "99999 1")
check("開機很久 → ok", H.uptime_item(TH, up)["level"] == "ok")
check("未校時 → warn", H.timesync_item({"synced": False, "daemon": "timesyncd", "source": "x"}, TH)["level"] == "warn")
check("時間差 1.5s → warn", H.timesync_item({"synced": True, "offset_s": 1.5}, TH)["level"] == "warn")
check("校時正常 → ok", H.timesync_item({"synced": True, "offset_s": 0.001}, TH)["level"] == "ok")
grab = H.service_items([{"unit": "cfaoi-grab", "label": "Grab 取像", "active": "inactive", "enabled": "enabled",
                         "restarts": 0, "installed": True}], False)
check("Grab 開機自啟卻沒在跑 → bad", grab[0]["level"] == "bad", grab)
grab = H.service_items([{"unit": "cfaoi-grab", "label": "Grab 取像", "active": "inactive", "enabled": "disabled",
                         "restarts": 0, "installed": True}], False)
check("Grab 手動未啟動 → ok（實驗室常態）", grab[0]["level"] == "ok", grab)
grab = H.service_items([{"unit": "cfaoi-grab", "label": "Grab 取像", "active": "active", "enabled": "enabled",
                         "restarts": 2, "installed": True}], False)
check("Grab 異常重生 2 次 → warn", grab[0]["level"] == "warn", grab)
ip = H.service_items([{"unit": "cfaoi-ip-production", "active": "inactive", "enabled": "enabled", "installed": True},
                      {"unit": "cfaoi-ip-manual", "label": "IP 手動", "active": "active", "enabled": "", "installed": True},
                      {"unit": "cfaoi-ip-offline", "active": "inactive", "enabled": "", "installed": False}], True)
check("IP 任一模式在跑 → ok（spark-03 手動）", len(ip) == 1 and ip[0]["level"] == "ok", ip)
ip = H.service_items([{"unit": "cfaoi-ip-production", "active": "failed", "enabled": "enabled", "installed": True}], True)
check("IP 全沒跑且生產服務失敗 → bad", ip[0]["level"] == "bad", ip)


print("== GPU / Xid（假指令）")


def fake_run_factory(table):
    def run(args, timeout):
        key = args[0] if args[0] != "sudo" else args[2]
        q = " ".join(args)
        for k, v in table.items():
            if k in q:
                return v
        return (127, "", f"not found: {key}")
    return run


run = fake_run_factory({"clocks_event_reasons": (0, "0, NVIDIA GB10, 91, 45.2, Not Active, Active, Not Active\n", "")})
g = H.gpu_items(run, TH)
check("GPU 91°C ≥ 90 → bad，附「軟體過熱降頻」", g[0]["level"] == "bad" and "軟體過熱降頻" in g[0]["why"], g)
check("GPU 功耗一項", by_id(g, "gpu_power:0") and by_id(g, "gpu_power:0")[0]["value"] == 45.2, g)
run = fake_run_factory({"clocks_event_reasons": (2, "", "bad field"),
                        "clocks_throttle_reasons": (0, "0, A100, 60, [N/A], Not Active, Not Active, Active\n", "")})
g = H.gpu_items(run, TH)
check("舊驅動欄位名 → 改用 throttle；電源降頻 → warn；功耗 [N/A] 不列",
      g[0]["level"] == "warn" and "電源降頻" in g[0]["why"] and not by_id(g, "gpu_power"), g)
check("沒有 nvidia-smi → 不列", H.gpu_items(fake_run_factory({}), TH) == [])
run = fake_run_factory({"journalctl": (0, "Dec 07 kernel: NVRM: Xid (PCI:0000:01:00): 79, pid=1, GPU has fallen off\n"
                                          "Dec 07 kernel: NVRM: Xid (PCI:0000:01:00): 13, pid=2, name=cfaoi_ip\n", "")})
x = H.xid_item(run)
check("Xid 79 → bad", x["level"] == "bad" and "79" in x["why"], x)
run = fake_run_factory({"journalctl": (0, "kernel: NVRM: Xid (PCI:0000:01:00): 31, pid=2\n", "")})
check("Xid 31（程式類）→ warn", H.xid_item(run)["level"] == "warn")
run = fake_run_factory({"journalctl": (1, "", "")})
check("沒有 Xid（grep rc=1）→ ok", H.xid_item(run)["level"] == "ok")
run = fake_run_factory({"journalctl": (2, "", "Hint: You are currently not seeing messages from other users")})
check("journal 沒權限 → na", H.xid_item(run)["level"] == "na")
run = fake_run_factory({"journalctl": (1, "", "Hint: You are currently not seeing messages from other users and the system.\n")})
check("rc=1 但其實看不到 kernel log → na（不是 0 次）", H.xid_item(run)["level"] == "na")

print("== SATA SMART")
H.BLOCK_SYS = os.path.join(TMP, "block")
w(f"{H.BLOCK_SYS}/sda/removable", 0)
w(f"{H.BLOCK_SYS}/sdb/removable", 1)                      # 隨身碟 → 不列
sm = {"model_name": "WDC WD40EZAX", "rotation_rate": 5400, "smart_status": {"passed": True},
      "temperature": {"current": 57}, "ata_smart_attributes": {"table": [{"id": 5, "raw": {"value": 0}}, {"id": 197, "raw": {"value": 0}}]}}
s = H.sata_items(fake_run_factory({"smartctl": (0, json.dumps(sm), "")}), H.State(), 0.0)
lv = {i["id"]: i["level"] for i in s}
check("SATA：SMART 通過 ok、HDD 57°C ≥ 55 → warn、隨身碟不列",
      lv == {"sata:sda": "ok", "temp:sata:sda": "warn"}, s)
sm["ata_smart_attributes"]["table"][1]["raw"]["value"] = 8
s = H.sata_items(fake_run_factory({"smartctl": (4, json.dumps(sm), "")}), H.State(), 0.0)
check("待重映射磁區 > 0 → warn", {i["id"]: i["level"] for i in s}["sata:sda"] == "warn", s)
sm["smart_status"]["passed"] = False
s = H.sata_items(fake_run_factory({"smartctl": (8, json.dumps(sm), "")}), H.State(), 0.0)
check("SMART 自我評估失敗 → bad", {i["id"]: i["level"] for i in s}["sata:sda"] == "bad", s)
s = H.sata_items(fake_run_factory({"smartctl": (1, "", "sudo: a password is required")}), H.State(), 0.0)
check("沒 sudoers → na", s and s[0]["level"] == "na", s)

print("== NVMe SMART")
w(f"{H.NVME_SYS}/nvme0/model", "Samsung SSD 990 PRO")
st = H.State()
smart = {"critical_warning": 0, "percent_used": 3, "media_errors": 0}
run = fake_run_factory({"smart-log": (0, json.dumps(smart), "")})
n = H.nvme_items(run, TH, st, 1000.0)
check("健康 NVMe → ok", n[0]["level"] == "ok" and n[0]["value"] == 3.0, n)
smart["media_errors"] = 2
n = H.nvme_items(fake_run_factory({"smart-log": (0, json.dumps(smart), "")}), TH, st, 1060.0)
check("媒體錯誤增加 → warn", n[0]["level"] == "warn", n)
smart.update(critical_warning=4)
n = H.nvme_items(fake_run_factory({"smart-log": (0, json.dumps(smart), "")}), TH, st, 1120.0)
check("critical_warning 可靠度下降 → bad", n[0]["level"] == "bad" and "可靠度下降" in n[0]["why"], n)
smart = {"critical_warning": 0, "percentage_used": 96, "media_errors": 0}
n = H.nvme_items(fake_run_factory({"smart-log": (0, json.dumps(smart), "")}), TH, H.State(), 1.0)
check("壽命用 96% → bad", n[0]["level"] == "bad", n)
n = H.nvme_items(fake_run_factory({"smart-log": (1, "", "sudo: a password is required")}), TH, H.State(), 1.0)
check("沒裝 sudoers → na（不影響燈號）", n[0]["level"] == "na" and "sudoers" in n[0]["why"], n)

print("== 網卡 / RDMA")
st = H.State()


def nic(name, carrier, speed, crc, err):
    w(f"{H.NET_SYS}/{name}/carrier", carrier)
    w(f"{H.NET_SYS}/{name}/speed", speed)
    w(f"{H.NET_SYS}/{name}/statistics/rx_crc_errors", crc)
    w(f"{H.NET_SYS}/{name}/statistics/rx_errors", err)
    os.makedirs(f"{H.NET_SYS}/{name}/device", exist_ok=True)


nic("enp1s0f1np1", 1, 100000, 0, 0)
nic("enp3s0", 0, -1, 0, 0)                       # 從沒接過 → 不列
os.makedirs(f"{H.NET_SYS}/lo", exist_ok=True)
w(f"{H.NET_SYS}/docker0/carrier", 1)
r = H.nic_items(TH, st, 0.0)
check("只列接著的實體網卡", [i["id"] for i in r] == ["nic:enp1s0f1np1"], r)
nic("enp1s0f1np1", 1, 100000, 5, 5)
r = H.nic_items(TH, st, 60.0)
check("每分鐘 10 筆錯誤 → warn", r[0]["level"] == "warn", r)
nic("enp1s0f1np1", 1, 25000, 5, 5)
r = H.nic_items(TH, st, 120.0)
check("速率從 100G 掉到 25G → warn", r[0]["level"] == "warn" and "低於原本" in r[0]["why"], r)
nic("enp1s0f1np1", 1, 100000, 500, 5)
r = H.nic_items(TH, st, 180.0)
check("每分鐘 495 筆錯誤 → bad", r[0]["level"] == "bad", r)
nic("enp1s0f1np1", 0, -1, 500, 5)
r = H.nic_items(TH, st, 240.0)
check("原本有接的網卡斷線 → bad", r[0]["level"] == "bad" and r[0]["value"] == "DOWN", r)
nic("enx462915a23ad2", 1, -1, 0, 0)               # USB 網卡 speed -1（12-08 下Grab 實機：KeyError 讓整段網卡檢查中斷）
r = H.nic_items(TH, st, 300.0)
check("USB 網卡（enx…）不監控、其他網卡照常列", not any(i["id"] == "nic:enx462915a23ad2" for i in r) and r, r)
nic("enp9s0", 1, -1, 0, 0)                        # 非 USB 但 speed -1：不能再 KeyError
r = H.nic_items(TH, st, 360.0)
check("speed -1 → 列 UP、不出錯", any(i["id"] == "nic:enp9s0" and i["value"] == "UP" for i in r), r)
nic("wlP9s9", 1, -1, 0, 0)
os.makedirs(f"{H.NET_SYS}/wlP9s9/wireless", exist_ok=True)
r = H.nic_items(TH, st, 420.0)
nic("wlP9s9", 0, -1, 0, 0)
r = H.nic_items(TH, st, 480.0)
check("WiFi 網卡（有 wireless 目錄）接上又斷 → 不監控、不亮紅燈", not any(i["id"] == "nic:wlP9s9" for i in r) and r, r)
p = f"{H.IB_SYS}/mlx5_1/ports/1"
w(f"{p}/state", "4: ACTIVE")
w(f"{p}/hw_counters/out_of_sequence", 10)
w(f"{p}/counters/symbol_error", 0)
st = H.State()
check("RDMA ACTIVE 第一次 → ok", H.rdma_items(st, 0.0)[0]["level"] == "ok")
w(f"{p}/hw_counters/out_of_sequence", 40)
check("RDMA 序號錯誤增加 → warn", H.rdma_items(st, 60.0)[0]["level"] == "warn")
w(f"{p}/state", "1: DOWN")
check("RDMA 原本 ACTIVE 變 DOWN → bad", H.rdma_items(st, 120.0)[0]["level"] == "bad")

print("== sample_host 整合（單項壞掉不拖垮整份）")
ctx = {"run": fake_run_factory({}), "timesync": lambda: {"synced": True, "offset_s": 0.0},
       "services": lambda: (_ for _ in ()).throw(RuntimeError("systemctl 掛了")), "is_ip": False,
       "disk_paths": [(TMP, "結果碟")]}
r = H.sample_host(ctx, H.State())
check("回傳 at / level / items", {"at", "level", "items"} <= set(r) and r["items"], r.keys())
check("服務取樣錯誤 → 一項 na，其他照常", any(i["id"] == "sampler" and "systemctl" in i["why"] for i in r["items"]),
      [i for i in r["items"] if i["level"] == "na"])
check("整台燈號 = 最差一項（有 bad 的 NVMe 溫度）", r["level"] == "bad", r["level"])
check("排序：最嚴重的在最前", r["items"][0]["level"] == "bad", r["items"][0])
check("門檻覆寫：CPU 注意值調到 90 → 87°C 變 ok",
      [i for i in H.sample_host(ctx, H.State(), {"cpu_temp_warn": 90.0})["items"]
       if i["id"].startswith("temp:coretemp")][0]["level"] == "ok")

print("== 交換機解析（Comware 5945 console 輸出）")
ENV = """<HPE>display environment
 System temperature information (degree centigrade):
 ----------------------------------------------------------------------
 Slot  Sensor            Temperature  Lower  Warning  Alarm  Shutdown
 1     hotspot 1         36           0      70       80     NA
 1     hotspot 2         49           0      70       80     NA
 1     inflow 1          30           0      55       65     NA
"""
FAN = """<HPE>display fan
 Slot 1:
 Fan 1:
 State    : Normal
 Fan 2:
 State    : Normal
 Fan 3:
 State    : Fault
 Fan 4:
 State    : Normal
 Fan 5:
 State    : Normal
"""
PWR = """<HPE>display power
 Slot 1:
 PowerID State    Mode   Current(A)  Voltage(V)  Power(W)  FanDirection
 1       Normal   AC     --          --          66        Port-to-power
 2       Normal   AC     --          --          67        Port-to-power
"""
DIAG = """<HPE>display transceiver diagnosis interface
Twenty-FiveGigE1/0/33 transceiver diagnostic information:
  The transceiver does not support this function.
HundredGigE1/0/25 transceiver diagnostic information:
  Current diagnostic parameters:
    Parameters         Temp.(°C)  Voltage(V)  Bias(mA)  RX power(dBm)  TX power(dBm)
                       41         3.28        6.50      -2.10          -1.90
  Alarm thresholds:
    Parameters         Temp.(°C)  Voltage(V)  Bias(mA)  RX power(dBm)  TX power(dBm)
    High               75         3.63        13.00     3.40           2.40
    Low                -5         2.97        1.00      -12.00         -8.00
  Warning thresholds:
    Parameters         Temp.(°C)  Voltage(V)  Bias(mA)  RX power(dBm)  TX power(dBm)
    High               40         3.46        12.00     2.40           1.40
    Low                0          3.13        2.00      -10.00         -7.00
"""
CNT = """<HPE>display counters inbound interface
Interface            Total(pkts)   Broadcast(pkts)   Multicast(pkts)  Err(pkts)
HGE1/0/25            123456        10                20               0
WGE1/0/33            999           1                 2                3
"""
env = H.parse_environment(ENV)
check("environment 3 點，sensor 名含空白", len(env) == 3 and env[1]["sensor"] == "hotspot 2" and env[1]["alarm"] == 80, env)
fans = H.parse_fans(FAN)
check("fan 5 顆、第 3 顆 Fault", len(fans) == 5 and fans[2]["state"] == "Fault", fans)
check("power 2 顆 Normal", [r["state"] for r in H.parse_power(PWR)] == ["Normal", "Normal"])
dg = H.parse_transceiver_diag(DIAG)
check("副廠電口模組 → nodiag（交換機明講不支援 → nodom）", dg.get("WGE1/0/33") == {"nodiag": True, "nodom": True}, dg.get("WGE1/0/33"))
check("100G 模組 DOM 讀到 41°C 與 alarm / warning 門檻",
      dg.get("HGE1/0/25", {}).get("cur", {}).get("temp") == 41.0 and dg["HGE1/0/25"]["warn"]["hi"]["temp"] == 40.0, dg)
check("counters inbound Err 欄", H.parse_inbound_errors(CNT) == {"HGE1/0/25": 0, "WGE1/0/33": 3})
st = H.State()
ports = {"HGE1/0/25": {"link": "UP", "desc": "UpGrab 相機網 100G"}, "HGE1/0/27": {"link": "DOWN", "desc": ""},
         "WGE1/0/33": {"link": "UP", "desc": "CCD00-Camera-1G"}, "WGE1/0/40": {"link": "DOWN", "desc": ""}}
data = {"environment": ENV, "fan": FAN, "power": PWR, "ports": ports, "diag": DIAG, "crc": H.parse_inbound_errors(CNT)}
si = H.switch_items(data, TH, st, 0.0)
lv = {i["id"]: i["level"] for i in si}
check("機內溫度 49°C < 70 → ok", lv.get("sw_temp") == "ok", si)
check("風扇 1 顆 Fault → warn（備援還在）", lv.get("sw_fan") == "warn")
check("電源全 Normal → ok", lv.get("sw_psu") == "ok")
check("上行 HGE1/0/27 DOWN → bad", lv.get("sw_port:HGE1/0/27") == "bad")
check("沒接過、沒描述的 WGE1/0/40 DOWN → 不列", "sw_port:WGE1/0/40" not in lv)
check("光模組 41°C 超過 warning 40 → warn", lv.get("sw_dom:HGE1/0/25") == "warn")
check("副廠模組列「需人工巡檢」na", lv.get("sw_dom_nodiag") == "na")
check("第一次讀 CRC 不算增量", not any(k.startswith("sw_crc") for k in lv))
ports["WGE1/0/33"]["link"] = "DOWN"
data["crc"] = {"HGE1/0/25": 0, "WGE1/0/33": 3 + 200}
si = H.switch_items(data, TH, st, 60.0)
lv = {i["id"]: i["level"] for i in si}
check("原本 UP 的相機埠斷線 → warn", lv.get("sw_port:WGE1/0/33") == "warn")
check("輸入錯誤每分鐘 200 → bad", lv.get("sw_crc:WGE1/0/33") == "bad")
check("最差一項排第一", si[0]["level"] == "bad")
si = H.switch_items({"environment": "", "fan": "", "power": "", "ports": {}, "diag": "", "crc": {}}, TH, H.State(), 0)
check("console 全空 → 各項 na，不誤判紅", all(i["level"] == "na" for i in si), si)

# ── 光電轉換模組：在位 / 讀不到 / 告警 / OPTMOD log（12-07 36 埠情境）──
HW = """<HPE>display interface | include GigE[0-9]|hardware type
HundredGigE1/0/25
 Media type is optical fiber, port hardware type is 100G_QSFP28_SR4
HundredGigE1/0/27
 Media type is not sure, port hardware type is No connector
Twenty-FiveGigE1/0/33
 Media type is twisted pair, port hardware type is 1000_BASE_T_AN_SFP
Twenty-FiveGigE1/0/36
 Media type is not sure, port hardware type is UNKNOWN_SFP_PLUS
Twenty-FiveGigE1/0/40
 Media type is not sure, port hardware type is No connector
Twenty-FiveGigE1/0/41
 Media type is twisted pair, port hardware type is 1000_BASE_T_AN_SFP
"""
hw = H.parse_port_hwtype(HW)
check("hardware type 解析 6 埠", len(hw) == 6 and hw["WGE1/0/36"] == "UNKNOWN_SFP_PLUS", hw)
check("No connector → empty、UNKNOWN → unreadable、型號 → ok",
      [H.module_state(hw[p]) for p in ("HGE1/0/27", "WGE1/0/36", "WGE1/0/33")] == ["empty", "unreadable", "ok"])
ALM = """<HPE>display transceiver alarm interface
HundredGigE1/0/25 transceiver current alarm information:
  None
Twenty-FiveGigE1/0/33 transceiver current alarm information:
  The transceiver does not support this function.
Twenty-FiveGigE1/0/36 transceiver current alarm information:
  TX fault
  RX loss of signal
Twenty-FiveGigE1/0/41 transceiver current alarm information:
  RX loss of signal
"""
al = H.parse_transceiver_alarm(ALM)
check("告警解析：只列有告警的埠", set(al) == {"WGE1/0/36", "WGE1/0/41"} and "TX fault" in al["WGE1/0/36"], al)
LOG = """<HPE>display logbuffer reverse | include OPTMOD
%Dec  7 16:40:12:345 2026 CFAOI-SW1 OPTMOD/3/CFG_ERR: Twenty-FiveGigE1/0/36: Transceiver type and port configuration mismatched.
%Dec  7 16:40:10:100 2026 CFAOI-SW1 OPTMOD/4/PHONY_MODULE: Twenty-FiveGigE1/0/33: This transceiver is NOT sold by H3C.
%Dec  7 16:40:09:000 2026 CFAOI-SW1 OPTMOD/5/MODULE_IN: Twenty-FiveGigE1/0/36: The transceiver is 1000_BASE_T_AN_SFP.
%Dec  1 08:00:00:000 2026 CFAOI-SW1 OPTMOD/3/CHKSUM_ERR: Twenty-FiveGigE1/0/40: Transceiver information checksum error.
"""
lg = H.parse_optmod_log(LOG)
check("OPTMOD log 4 筆、第一筆 CFG_ERR 36 埠", len(lg) == 4 and lg[0]["code"] == "CFG_ERR" and lg[0]["port"] == "WGE1/0/36", lg)
check("display clock 解析", H.parse_switch_clock("08:52:10.316 UTC Tue 12/08/2026") is not None)
dg2 = H.parse_transceiver_diag("""Twenty-FiveGigE1/0/40 transceiver diagnostic information:
  The transceiver is absent.
""")
check("空籠 → absent（不是「不回報溫度」）", dg2.get("WGE1/0/40") == {"absent": True}, dg2)

st = H.State()
ports = {"HGE1/0/25": {"link": "UP", "desc": "UpGrab"}, "HGE1/0/27": {"link": "DOWN", "desc": ""},
         "WGE1/0/33": {"link": "UP", "desc": "CCD00"}, "WGE1/0/36": {"link": "DOWN", "desc": ""},
         "WGE1/0/40": {"link": "DOWN", "desc": ""}, "WGE1/0/41": {"link": "DOWN", "desc": ""}}
data = {"environment": ENV, "fan": FAN, "power": PWR, "ports": ports, "diag": DIAG, "crc": {},
        "hwtype": HW, "alarm": ALM, "log": LOG, "clock": "17:00:00.000 UTC Mon 12/07/2026"}
si = H.switch_items(data, TH, st, 0.0)
lv = {i["id"]: i["level"] for i in si}
check("36 埠有插但讀不到 → bad", lv.get("sw_mod:WGE1/0/36") == "bad", si)
check("模組總數項 bad（1 顆讀不到）", lv.get("sw_mods") == "bad")
check("上行 HGE1/0/27 沒插模組 → bad", lv.get("sw_mod:HGE1/0/27") == "bad")
check("沒描述、沒看過的空籠 40 → 不列", "sw_mod:WGE1/0/40" not in lv)
check("36 埠 TX fault → bad", lv.get("sw_alm:WGE1/0/36") == "bad")
check("41 埠沒接線只有 RX LOS → 不列", "sw_alm:WGE1/0/41" not in lv)
check("CFG_ERR 後模組沒換、還插著 → log 項 bad", lv.get("sw_optlog") == "bad", [i for i in si if i["id"] == "sw_optlog"])
check("12-01 的舊 CHKSUM_ERR 超過 24 小時不算", "WGE1/0/40" not in next(i["value"] for i in si if i["id"] == "sw_optlog"))
check("非原廠提醒只列 na", lv.get("sw_optinfo") == "na")
check("36 埠讀不到不重複列在「需人工巡檢」", "WGE1/0/36" not in str([i for i in si if i["id"] == "sw_dom_nodiag"]))
# 換了模組（MODULE_IN 在 CFG_ERR 之後）→ log 降黃
data["log"] = "%Dec  7 18:00:00:000 2026 CFAOI-SW1 OPTMOD/5/MODULE_IN: Twenty-FiveGigE1/0/36: The transceiver is 1000_BASE_T_AN_SFP.\n" + LOG
data["hwtype"] = HW.replace("UNKNOWN_SFP_PLUS", "1000_BASE_T_AN_SFP")
data["alarm"] = ""
si = H.switch_items(data, TH, st, 60.0)
lv = {i["id"]: i["level"] for i in si}
check("換模組後 36 埠不再紅、log 項降黃", "sw_mod:WGE1/0/36" not in lv and lv.get("sw_optlog") == "warn", si)
# 33 埠模組被拔
data["hwtype"] = HW.replace("1000_BASE_T_AN_SFP\nTwenty-FiveGigE1/0/36", "No connector\nTwenty-FiveGigE1/0/36", 1)
ports["WGE1/0/33"]["desc"] = ""
si = H.switch_items(data, TH, st, 120.0)
lv = {i["id"]: i["level"] for i in si}
check("原本有模組的 33 埠被拔 → warn", lv.get("sw_mod:WGE1/0/33") == "warn", [i for i in si if "33" in i["id"]])
si = H.switch_items(data, TH, st, 120.0 + 3700)
check("被拔 1 小時後不再列（非預期埠）", "sw_mod:WGE1/0/33" not in {i["id"] for i in si})
si = H.switch_items(data, TH, st, 120.0 + 3700, expected=("WGE1/0/33",))
# 實機格式（2026-12-08 UpGrab 抓的 CFAOI-SW1）：Description 行、固定電口、指令回顯
HW_REAL = """display interface | include GigE[0-9]|Ethernet[0-9]|hardware type
GigabitEthernet1/0/57
Media type is not sure, port hardware type is No connector
HundredGigE1/0/25
HundredGigE1/0/32
Description: HundredGigE1/0/32 Interface
M-GigabitEthernet0/0/1
Port hardware type is 1000_BASE_T
Twenty-FiveGigE1/0/33
Media type is optical fiber, port hardware type is 1000_BASE_SX_SFP
Twenty-FiveGigE1/0/36
Description: Twenty-FiveGigE1/0/36 Interface
Media type is twisted pair, port hardware type is 1000_BASE_T_AN_SFP
<CFAOI-SW1>
"""
hr = H.parse_port_hwtype(HW_REAL)
check("實機：Description 行不影響、管理口 1000_BASE_T 不算模組",
      H.module_state(hr.get("WGE1/0/36")) == "ok" and H.module_state(hr.get("WGE1/0/33")) == "ok"
      and H.module_state(hr.get("M-GE0/0/1", hr.get("MGE0/0/1", ""))) is None and "HGE1/0/32" not in hr, hr)
dg3 = H.parse_transceiver_diag("""display transceiver diagnosis interface
HundredGigE1/0/25 transceiver diagnostic information:
  The transceiver does not support this function.
""")
check("實機：指令回顯不當成埠「display」", set(dg3) == {"HGE1/0/25"}, dg3)
check("列在 SWITCH_MODULE_PORTS 的空籠 → 一直 warn", {i["id"]: i["level"] for i in si}.get("sw_mod:WGE1/0/33") == "warn")

# ── 2026-12-16 實機：新一批副廠 SFP-GE-T 不支援 DOM，卻每顆回報同一組 7 個矛盾告警（沒接線也 RX power high）──
FAKE7 = """  RX power high alarm
  RX power high warning
  TX power high warning
  TX bias high warning
  Temp high warning
  Voltage low warning
  RX signal loss
"""
ALM16 = ("display transceiver alarm interface\n"
         "Twenty-FiveGigE1/0/1 transceiver current alarm information:\n" + FAKE7 +
         "Twenty-FiveGigE1/0/33 transceiver current alarm information:\n  None\n"
         "Twenty-FiveGigE1/0/49 transceiver current alarm information:\n" + FAKE7 +
         "Twenty-FiveGigE1/0/50 transceiver current alarm information:\n" + FAKE7 +
         "Twenty-FiveGigE1/0/53 transceiver current alarm information:\n" + FAKE7 + "  Transceiver info checksum error\n"
         "HundredGigE1/0/25 transceiver current alarm information:\n  Temp high warning\n<CFAOI-SW1>\n")
NODOM = "The transceiver does not support this function.\n<CFAOI-SW1>"
DIAG16 = ("display transceiver diagnosis interface\n" +
          "".join(f"Twenty-FiveGigE1/0/{i} transceiver diagnostic information:\n  {NODOM}\n" for i in (1, 33, 49, 53)) +
          DIAG.split("\n", 1)[1].split("HundredGigE1/0/25", 1)[0].replace("Twenty-FiveGigE1/0/33 transceiver diagnostic information:\n  The transceiver does not support this function.\n", "")
          + "HundredGigE1/0/25" + DIAG.split("HundredGigE1/0/25", 1)[1])
st = H.State()
ports16 = {"HGE1/0/25": {"link": "UP", "desc": "UpGrab"}, "WGE1/0/1": {"link": "UP", "desc": "CCD10"},
           "WGE1/0/33": {"link": "UP", "desc": "CCD00"}, "WGE1/0/49": {"link": "DOWN", "desc": ""},
           "WGE1/0/50": {"link": "DOWN", "desc": ""}, "WGE1/0/53": {"link": "DOWN", "desc": ""}}
data16 = {"environment": ENV, "fan": FAN, "power": PWR, "ports": ports16, "diag": DIAG16, "crc": {},
          "hwtype": "", "alarm": ALM16, "log": "", "clock": ""}
si = H.switch_items(data16, TH, st, 0.0)
lv = {i["id"]: i["level"] for i in si}
check("無 DOM 模組的 7 個假告警 → 不列（49 沒接線）", "sw_alm:WGE1/0/49" not in lv, [i for i in si if "49" in i["id"]])
check("無 DOM 模組接了相機（1 埠 UP）的假 RX signal loss → 也不列", "sw_alm:WGE1/0/1" not in lv)
check("53 埠 checksum 照樣 bad、只顯示 checksum", lv.get("sw_alm:WGE1/0/53") == "bad"
      and next(i["value"] for i in si if i["id"] == "sw_alm:WGE1/0/53") == "Transceiver info checksum error", si)
check("50 埠 diagnosis 沒讀到 → 不過濾、照樣 bad", lv.get("sw_alm:WGE1/0/50") == "bad")
check("有 DOM 的 100G 模組 Temp high warning → 照樣 bad", lv.get("sw_alm:HGE1/0/25") == "bad")
nd = next((i for i in si if i["id"] == "sw_alm_nodom"), None)
check("不採信的告警列一項 na、列出 1/49/53", nd and nd["level"] == "na" and nd["value"] == "3 顆"
      and "WGE1/0/1, WGE1/0/49, WGE1/0/53" in nd["why"], nd)
data16["diag"] = DIAG16.replace("Twenty-FiveGigE1/0/49 transceiver diagnostic information:\n  " + NODOM,
                                "Twenty-FiveGigE1/0/49 transceiver diagnostic information:\n  Error: Operation fail.\n<CFAOI-SW1>")
lv = {i["id"]: i["level"] for i in H.switch_items(data16, TH, H.State(), 0.0)}
check("diagnosis 讀取失敗（fail）≠ 不支援 → 不過濾", lv.get("sw_alm:WGE1/0/49") == "bad", lv)
# 雜訊把某一輪 49 埠的 diagnosis 讀壞（沒解析到）→ 記得它沒有 DOM，不亮紅
st = H.State()
data16["diag"] = DIAG16
H.switch_items(data16, TH, st, 0.0)
garbled = DIAG16.replace("Twenty-FiveGigE1/0/49 transceiver diagnostic information:\n  " + NODOM,
                         "Twenty-FiveGi~eE1/0/49 transceiver diagnost\ufffdc information:\n  The tr~nsceiver does n\ufffdt support")
lv = {i["id"]: i["level"] for i in H.switch_items(dict(data16, diag=garbled), TH, st, 60.0)}
check("上一輪確認過沒有 DOM、這輪 diagnosis 被雜訊讀壞 → 仍不採信假告警", "sw_alm:WGE1/0/49" not in lv, lv)
lv = {i["id"]: i["level"] for i in H.switch_items(dict(data16, diag=garbled), TH, H.State(), 60.0)}
check("沒有記憶（新 State）時讀壞 → 照樣 bad（不亂猜）", lv.get("sw_alm:WGE1/0/49") == "bad", lv)
MOVE = "%Feb  4 20:47:26:498 2001 CFAOI-SW1 OPTMOD/4/MODULE_IN: Twenty-FiveGigE1/0/49: The transceiver is 1000_BASE_SX_SFP.\n"
lv = {i["id"]: i["level"] for i in H.switch_items(dict(data16, diag=garbled, log=MOVE), TH, st, 120.0)}
check("確認之後 49 埠插拔過（換模組）、這輪又讀壞 → 忘掉記憶、照樣 bad", lv.get("sw_alm:WGE1/0/49") == "bad", lv)
lv = {i["id"]: i["level"] for i in H.switch_items(dict(data16, log=MOVE), TH, st, 180.0)}
check("換過的模組重新確認不支援 → 又不採信", "sw_alm:WGE1/0/49" not in lv, lv)
HW49 = "Twenty-FiveGigE1/0/49\n Media type is not sure, port hardware type is No connector\n"
H.switch_items(dict(data16, diag=garbled, log=MOVE, hwtype=HW49), TH, st, 240.0)
check("模組拔掉（空籠）→ 記憶清掉", "WGE1/0/49" not in st.nodom, st.nodom)
check("真的 RX signal loss（有 DOM、接過的埠）歸 link 類 → warn 不是 bad",
      H._ALM_LINKISH.search("RX signal loss") and not H._ALM_BAD.search("RX signal loss"))

# ── 相機到齊（2026-12-28：M6 六顆都偵測到就綠燈；比 MAC / 名稱 / 序號，接哪個網孔都算）──
EXP = [{"id": f"M6_{k}", "mac": f"00305354e32{k}", "serial": f"2556317{k}"} for k in range(1, 7)]
ALL6 = {f"00305354e32{k}": {"name": f"M6_{k}", "serial": f"2556317{k}", "ip": "x", "iface": "e", "model": "m"}
        for k in range(1, 7)}
c = H.camera_items(EXP, lambda: ALL6)[0]
check("六顆都在 → 相機到齊 ok 6/6", c["level"] == "ok" and c["value"] == "6/6", c)
c = H.camera_items(EXP, lambda: {k: v for k, v in ALL6.items() if v["name"] != "M6_3"})[0]
check("少 M6_3 → bad 並寫出缺哪顆", c["level"] == "bad" and "M6_3" in c["why"] and c["value"] == "5/6", c)
byname = {"aaaaaaaaaaaa": dict(ALL6["00305354e321"], serial="")}
check("MAC 不同但名稱對 → 也算找到",
      "M6_1" not in H.camera_items(EXP[:1], lambda: byname)[0]["why"], H.camera_items(EXP[:1], lambda: byname))
check("沒有預期相機 → 不列這一項", H.camera_items([], lambda: ALL6) == [])
PJ = os.path.join(TMP, "plant_cam.json")
with open(PJ, "w", encoding="utf-8") as f:
    json.dump({"profiles": {"active": "b"}, "hosts": [{"name": "DownGrab", "nics": [
        {"iface": "enp2s0f0", "use": "camera"}, {"iface": "enp13s0", "use": "control"}]}],
        "cameras": {"b": [{"id": "M6_1", "mac": "00:30:53:54:e3:26", "link": {"host": "DownGrab"}},
                          {"id": "CCD53", "enabled": False, "link": {"host": "DownGrab"}},
                          {"id": "M1_1", "link": {"host": "UpGrab"}}]}}, f)
exp, cn = H.load_camera_plan(PJ, "downgrab")
check("plant：只取這台、跳過 enabled=false、相機網孔只含 use=camera",
      [e["id"] for e in exp] == ["M6_1"] and cn == {"enp2s0f0"}, (exp, cn))
check("plant：這台沒有相機 → 相機網孔不豁免", H.load_camera_plan(PJ, "spark-02") == ([], set()))

shutil.rmtree(TMP, ignore_errors=True)
print()
if FAIL:
    print(f"✗ {len(FAIL)} 項失敗：{FAIL}")
    sys.exit(1)
print("✓ 全部通過")
