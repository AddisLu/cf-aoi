"""沒有實機時測 iport_ebus_cam：軟體假 iPORT（grab/build/ebus_sim）＋假 L803K（iport_ctl --sim-serial）。

用法：.venv/bin/python dev_tools/ebus_sim_test.py [網口=enp1s0f0np0]
只測流程與通訊格式；真的 iPORT 序列埠、真的影像亮度變化要上機才算數。
"""
import os
import re
import subprocess
import sys
import threading
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, ".."))
import iport_cam  # noqa: E402
import iport_ebus_cam as E  # noqa: E402

IFACE = sys.argv[1] if len(sys.argv) > 1 and __name__ == "__main__" else "enp1s0f0np0"
SIM = os.path.join(HERE, "../../../grab/build/ebus_sim")


def start_sim(w=8160, h=1024, fps=5):
    p = subprocess.Popen([SIM, IFACE, str(w), str(h), str(fps), "SIM0001"], env=E.ebus_env(),
                         stdout=subprocess.PIPE, text=True)
    for line in p.stdout:
        if "已啟動" in line:
            break
    else:
        raise RuntimeError("ebus_sim 沒有啟動")
    ip = iport_cam._addrs()[IFACE][0][0]
    info = dict(ip=ip, srcip=ip, iface=IFACE, mac="02:00:00:00:00:01", user_id="SIM_1", model="iPORT sim",
                version="", serial="SIM0001", iface_net="")
    return p, info


def grab(c, n=1):
    c.drain()
    assert c.start(), c.serial_err
    fr, _i, err, st = c.collect(time.time() + 8)
    return fr, err, st


def others(c):
    """扣掉模擬器本身就有的 Areascan 提示。"""
    return [x for x in E.fixed_problems([c]) if "Areascan" not in x]


def main():
    res = []

    def check(name, ok, extra=""):
        res.append(bool(ok))
        print("✓" if ok else "✗", name, extra, flush=True)

    p, info = start_sim()
    try:
        os.environ["CAM_IPORT_SIM_SERIAL"] = "ok"
        c = E.EbusIportCam(info)
        t = time.time(); c.open()
        check("連線", True, f"{time.time() - t:.1f}s 高度 {c.get_int('Height')} continuous={c.continuous}")
        good = 0
        for _ in range(5):
            fr, err, st = grab(c)
            good += bool(fr) and not err and fr[0].shape == (1024, 8160)
        check("連續取像 5 次", good >= 4, f"{good}/5 {err} {st}")
        check("沒連序列埠時改值要被擋", c.set_param("gain", 3)[0] is None)
        c.connect_serial()
        check("讀參數", abs(c.state["exposure"][0] - 100) < .1, str(c.state))
        check("固定項目", others(c) == [], str(c.fixed))
        check("iPORT 格式不符會列出（模擬器是 Areascan）", "DeviceScanType=Areascan" in c.warn and len(E.fixed_problems([c])) == 1, c.warn)
        c.tune("gain", 6.5); check("增益 6.5", abs(c.state["gain"][0] - 6.5) < .01)
        c.tune("exposure", 150); check("曝光 150", abs(c.state["exposure"][0] - 150) < .01)
        m = c.tune("exposure", 900); check("曝光超範圍會夾住並說明", abs(c.state["exposure"][0] - 208) < .1 and m, m)
        m = c.tune("rate", 12000)
        check("行頻 12000：曝光自動縮短", abs(c.state["rate"][0] - 12000) < 5 and c.state["exposure"][0] < 81.4 and m, m)
        m = c.tune("rate", 20000); check("行頻超上限", abs(c.state["rate"][0] - 14098.4) < 1 and m, m)
        c.tune("rate", 14100); check("行頻 14100：以相機下限 70.93 µs 寫入", abs(c.state["period"] - 70.93) < .01, c.state["period"])
        c.tune("rate", 4762)
        m = c.tune("exposure", 15); check("曝光低於行週期 10% 會提醒", "10%" in m, m)
        c.tune("exposure", 100)
        c.fixed["shading"] = 2; m = c.tune("gain", 3); check("明暗校正開著時改增益會提醒", "PRNU" in m, m)
        c.fixed["shading"] = 0
        got = []
        th = threading.Thread(target=lambda: got.append(grab(c)))
        th.start(); time.sleep(.05); t = time.time(); c.tune("gain", 2.0); dt = time.time() - t; th.join()
        check("取像進行中同時改增益", bool(got[0][0]) and abs(c.state["gain"][0] - 2) < .01, f"{dt * 1000:.0f} ms {got[0][1]}")
        c.close()
        check("關閉後小程式已結束", c.proc is None)

        for kind, word in (("mute", "L803K 沒有回應"), ("dead", "斷電重開")):
            os.environ["CAM_IPORT_SIM_SERIAL"] = kind
            c = E.EbusIportCam(info); c.open()
            try:
                c.connect_serial(); msg = ""
            except RuntimeError as e:
                msg = str(e)
            fr, err, _ = grab(c)
            check(f"序列埠 {kind}：訊息清楚、仍可取像", word in msg and bool(fr), msg)
            c.close()
        os.environ["CAM_IPORT_SIM_SERIAL"] = "perr"
        c = E.EbusIportCam(info); c.open(); m = c.connect_serial()
        check("相機回報參數錯誤：看得到", "參數錯誤" in m and any("參數錯誤" in x for x in E.fixed_problems([c])), m)
        c.close()
        os.environ["CAM_IPORT_SIM_SERIAL"] = "old"
        c = E.EbusIportCam(info); c.open(); m = c.connect_serial(); c.tune("gain", 4)
        check("相機沒有狀態暫存器：仍可讀可調", m == "" and "stamp" not in c.fixed and others(c) == [] and
              abs(c.state["gain"][0] - 4) < .01, m)
        c.close()
        os.environ["CAM_IPORT_SIM_SERIAL"] = "edge"
        c = E.EbusIportCam(info); c.open(); c.connect_serial()
        v, m = c.set_param("exposure", 120)
        check("曝光模式不對：擋下並說明", v is None and "模式" in m, m)
        check("固定項目會列出", any("曝光模式" in x for x in E.fixed_problems([c])))
        c.tune("mode", 0); c.tune("exposure", 120)
        check("切模式後可改曝光", abs(c.state["exposure"][0] - 120) < .01)
        os.kill(c.proc.pid, 9); time.sleep(.3)
        check("小程式被殺：不會卡住", not c.start(), c.serial_err)
        c.close()

        # 主程式被硬殺：小程式要自己收乾淨離開（iPORT 的坑：事件通道沒關會累積到當掉）
        code = ("import sys,time;sys.path[:0]=%r;import iport_ebus_cam as E;c=E.EbusIportCam(%r);c.open();"
                "c.connect_serial();print(c.proc.pid,flush=True);time.sleep(60)" % (sys.path[:3], info))
        q = subprocess.Popen([sys.executable, "-c", code], stdout=subprocess.PIPE, text=True)
        pid = int(q.stdout.readline()); q.kill(); q.wait(); time.sleep(2.5)
        log = open(sorted((os.path.join(E.LOG_DIR, f) for f in os.listdir(E.LOG_DIR) if f.startswith("SIM_1")),
                          key=os.path.getmtime)[-1], encoding="utf-8").read()
        check("主程式被硬殺：小程式自己關乾淨", not os.path.exists(f"/proc/{pid}") and log.rstrip().endswith("已關閉"))
        check("讀曝光封包與手冊相同", "TX 01 0C 04 01 15 1C 03" in log)
        check("讀行週期封包與手冊相同", "TX 01 0C 04 01 16 1F 03" in log)
        assert re.search(r"RX ", log)
    finally:
        p.terminate(); p.wait()
    print(f"\n{sum(res)}/{len(res)} 通過")
    return 0 if all(res) else 1


if __name__ == "__main__":
    sys.exit(main())
