"""iPORT 取像（控制走原廠 eBUS）：可以一邊看影像、一邊改 L803K 的曝光 / 增益 / 行頻。

和 iport_cam.IportCam 的差別只有「控制」：
  - 控制權、GenICam 參數、L803K 序列埠 → iport_ebus/build/iport_ctl（C++，原廠 eBUS SDK）
  - 影像 → 照舊由 Python 收（IportCam.collect）
原因：Python 自己寫序列埠暫存器會讓 M7_10 卡死（2026-12-23）；原廠文件寫明那塊位址不可由使用者直接寫。

序列埠不會自動開：開程式只連影像，按「讀取參數」（connect_serial）才連 L803K。
環境變數：CAM_IPORT_EBUS=1 啟用；CAM_IPORT_SIM_SERIAL=ok|edge|perr|old|mute|dead 用軟體假 L803K（測試用）。
記錄：~/cfaoi_logs/iport_ebus/<名稱>_<日期>.log（每個序列封包送出前先記，卡死時看最後一行）。
"""
import datetime
import glob
import json
import os
import select
import socket
import struct
import subprocess
import time

import iport_cam
from gvcp_setip import Gvcp

HERE = os.path.dirname(os.path.abspath(__file__))
CTL = os.path.join(HERE, "iport_ebus", "build", "iport_ctl")
LOG_DIR = os.path.expanduser("~/cfaoi_logs/iport_ebus")
# 應該每支都一樣的相機內部設定。值＝自由取像 + iPORT 雙 tap 8-bit 的必要條件；None＝只比對各支是否相同。
FIXED = {"exp_mode": ("曝光模式", 0), "out_mode": ("輸出格式", 1), "aoi_start": ("起始像素", 1),
         "aoi_length": ("像素數", 8160), "test_image": ("測試圖", 0), "two_line_avg": ("雙行平均", 0),
         "shading": ("明暗校正", None), "dark_noise": ("暗雜訊消除", None), "defect_pixel": ("壞點補償", None),
         "offset": ("Offset", None),
         "stamp": ("行尾戳記", 0)}
# 斷電順序照 iPORT 手冊：先關相機再關 iPORT；開機相反（先 iPORT、燈綠了再開相機）
POWER_CYCLE = "先關 L803K、再關這台 iPORT；重開時先開 iPORT，燈綠了再開 L803K"


def enabled():
    return bool(os.environ.get("CAM_IPORT_EBUS"))


def ebus_env():
    roots = sorted(glob.glob("/opt/pleora/ebus/*/include/PvDevice.h"))
    if not roots:
        raise RuntimeError("這台電腦沒有安裝 eBUS SDK（/opt/pleora/ebus）")
    root = os.path.dirname(os.path.dirname(roots[0]))
    gen = root + "/lib/genicam"
    cache = os.path.expanduser("~/.config/Pleora/genicam_cache_v3_4")
    os.makedirs(cache, exist_ok=True)
    log = gen + "/log/config/DefaultLogging.properties"
    # eBUS 函式庫載入時就檢查這些變數，所以要在啟動小程式前給
    return dict(os.environ, PUREGEV_ROOT=root, GENICAM_ROOT=gen, GENICAM_ROOT_V3_4=gen, GENICAM_LOG_CONFIG=log,
                GENICAM_LOG_CONFIG_V3_4=log, GENICAM_CACHE=cache, GENICAM_CACHE_V3_4=cache)


class EbusIportCam(iport_cam.IportCam):
    is_ebus = True

    def __init__(self, info):
        super().__init__(info)
        self.proc = None
        self.state = None            # 最近一次讀回的 L803K 參數；None＝序列埠還沒連
        self.fixed = {}
        self.continuous = False
        self.dead = False
        self._buf = b""
        self._ident = {}
        self._height = 0
        self.serial_err = ""
        self.warn = ""               # iPORT 端格式和 L803K 不一致的說明
        self.version = ""
        self.health = ""             # L803K 自我檢查的錯誤說明

    # ------------------------------------------------------------ 小程式
    def _call(self, cmd, timeout=8.0):
        """送一行命令、等一行回應。失敗丟 RuntimeError（訊息可直接給人看）。"""
        with self.lock:
            if self.proc is None or self.proc.poll() is not None:
                raise RuntimeError("iPORT 控制程式已結束，請重開程式")
            if cmd:
                try:
                    self.proc.stdin.write((cmd + "\n").encode())
                    self.proc.stdin.flush()
                except OSError as e:
                    raise RuntimeError("iPORT 控制程式已結束，請重開程式") from e
            end = time.time() + timeout
            while True:
                while b"\n" in self._buf:
                    line, self._buf = self._buf.split(b"\n", 1)
                    if not line.startswith(b"@"):
                        continue                                # eBUS 函式庫自己印的東西
                    r = json.loads(line[1:])
                    if r.get("ok"):
                        return r
                    if r.get("dead"):
                        self.dead = True
                        raise RuntimeError("iPORT 沒有回應了，請斷電重開：" + POWER_CYCLE)
                    raise RuntimeError(r.get("err") or "未知錯誤")
                left = end - time.time()
                if left <= 0 or not select.select([self.proc.stdout], [], [], left)[0]:
                    # 逾時後回應可能晚到，會和下一個命令錯位 → 這支不再使用
                    self._kill()
                    self.dead = True
                    raise RuntimeError("iPORT 控制逾時，請斷電重開，再重開程式：" + POWER_CYCLE)
                chunk = os.read(self.proc.stdout.fileno(), 65536)
                if not chunk:
                    raise RuntimeError("iPORT 控制程式已結束，請重開程式")
                self._buf += chunk

    def _kill(self):
        p, self.proc = self.proc, None
        if p is None:
            return
        try:
            p.stdin.close()                                     # 讓它自己關序列埠、放控制權
            p.wait(5)
        except (OSError, subprocess.TimeoutExpired):
            p.kill()
            p.wait()
        p.stdout.close()

    # ------------------------------------------------------------ 開關
    def open(self):
        if not os.path.exists(CTL):
            raise RuntimeError("還沒編譯 iport_ctl：先執行 iport_ebus/build.sh")
        self._ident = self._read_identity()                      # 之後控制都走 eBUS，不再另外送 GVCP
        os.makedirs(LOG_DIR, exist_ok=True)
        path = os.path.join(LOG_DIR, f"{self.name}_{datetime.date.today():%Y%m%d}.log")
        args = [CTL, self.ip]
        sim = os.environ.get("CAM_IPORT_SIM_SERIAL")
        if sim:
            args += ["--sim-serial", sim]
        with open(path, "ab") as log:
            self.proc = subprocess.Popen(args, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=log,
                                         env=ebus_env())
        try:
            r = self._call("", timeout=45)                       # 連線結果
            if not r["width"]:
                raise RuntimeError(f"{self.name}：Width=0，L803K 沒有訊號（Camera Link 線 / 相機電源）")
            self.warn = r.get("warn", "")
            self._height = r["height"]
            self.orig["height"] = r["height"]
            self.rx = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            self.rx.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 64 * 1024 * 1024)
            self.rx.bind((self.info["srcip"], 0))
            self.rx.settimeout(0.2)
            self.packet = 9000 if iport_cam._mtu(self.info["iface"]) >= 9000 else 1500
            self._call(f"dest {self.info['srcip']} {self.rx.getsockname()[1]} {self.packet}")
            self.set_frames(1)
        except Exception:
            self.close()
            raise

    def _read_identity(self):
        g = Gvcp(self.info["iface"], self.info["srcip"])
        self.g = g
        try:
            return iport_cam.IportCam.identity(self)
        finally:
            g.s.close()
            self.g = None

    def identity(self):
        return dict(self._ident)

    def close(self):
        with self.lock:
            self._kill()
            if self.rx is not None:
                self.rx.close()
                self.rx = None

    # ------------------------------------------------------------ iPORT 參數 / 取像
    def _cmd(self, name):
        try:
            self._call({"AcquisitionStart": "start", "AcquisitionStop": "stop"}[name])
            return True
        except RuntimeError as e:
            self.serial_err = str(e)
            return False

    def get_int(self, name):
        try:
            return int(self._call(f"get {name}")["value"])
        except RuntimeError:
            return None

    def set_frames(self, n):
        n = max(1, min(iport_cam.MAX_FRAMES, int(n)))
        self.continuous = self._call(f"frames {n}")["continuous"]
        self.frames = n
        return n

    def drain(self):
        """清掉上次殘留的封包。最多 0.1 秒：萬一影像沒停、封包一直來，也不會卡在這裡。"""
        self.rx.setblocking(False)
        end = time.time() + 0.1
        try:
            while time.time() < end:
                self.rx.recv(16384)
        except OSError:                                         # 沒有封包了
            pass
        finally:
            self.rx.settimeout(0.2)

    def collect(self, deadline):
        r = super().collect(deadline)
        if self.continuous:
            self._cmd("AcquisitionStop")
        return r

    # ------------------------------------------------------------ L803K 參數
    def _keep(self, r):
        self.state = {k: r[k] for k in ("exposure", "gain", "rate", "period", "mode")}
        self.limits = {k: tuple(r[k][1:]) for k in ("exposure", "gain", "rate")}
        self.serial_err = ""
        self.health = r.get("health", "")
        notes = [r.get("note", ""), "相機回報：" + self.health if self.health else ""]
        if self.state["mode"] == 0 and self.state["exposure"][0] < self.state["period"] * 0.1:
            notes.append("曝光低於行週期的 10%，亮度會不成比例（手冊不建議）")
        return "；".join(n for n in notes if n)

    def connect_serial(self):
        """連 L803K 序列埠並讀參數（可重複呼叫＝重讀）。"""
        note = self._keep(self._call("serial", timeout=20))
        self.fixed = self._call("fixed", timeout=30)["fixed"]
        self.version = f"{int(self.fixed.pop('version', 0)):06X}"    # BCD；手冊 DA000688-08 適用版本 ID 05
        return note

    def tune(self, key, value):
        """改一個參數（exposure µs / gain dB / rate Hz / mode），回傳提示文字；self.state 是讀回的實際值。"""
        note = self._keep(self._call(f"set {key} {float(value):.4f}", timeout=20))
        if key == "gain" and int(self.fixed.get("shading", 0)) & 2:
            note += ("；" if note else "") + "相機內的明暗校正（PRNU）開著，改增益後校正值要重做"
        return note

    def param_info(self, key):
        try:
            if key == "height":
                r = self._call("get Height")
                return dict(node="Height", value=r["value"], min=r["min"], max=r["max"], inc=r["inc"] or 1, writable=True)
            if self.state is None or key not in ("exposure", "gain", "rate"):
                return None
            v, lo, hi = self.state[key]
            node = {"exposure": "L803K 曝光 (µs)", "gain": "L803K 增益 (dB)", "rate": "L803K 行頻 (Hz)"}[key]
            return dict(node=node, value=v, min=lo, max=hi, inc=0.1 if key == "gain" else 1, writable=True)
        except RuntimeError:
            return None

    def set_param(self, key, value):
        try:
            if key == "height":
                r = self._call("get Height")
                inc = r["inc"] or 1
                v = int(min(r["max"], max(r["min"], value)))
                v = r["min"] + (v - r["min"]) // inc * inc
                self._call(f"height {v}")
                self._height = v
                return v, "" if v == value else f"可用範圍 {r['min']}–{r['max']}，已改用 {v}"
            if self.state is None:
                return None, "還沒讀取相機參數：到「對焦輔助」按「讀取參數」"
            msg = self.tune(key, value)
            return self.state[key][0], msg
        except (RuntimeError, KeyError) as e:
            return None, str(e)[:160]

    def resulting_rate(self):
        return self.state["rate"][0] if self.state else None


def fixed_problems(cams):
    """固定項目檢查：和必要值不同、或各支彼此不同 → [說明]。"""
    out = []
    cams = [c for c in cams if c.fixed]
    for key, (label, want) in FIXED.items():
        vals = {c.name: c.fixed[key] for c in cams if key in c.fixed}
        if want is not None:
            bad = [n for n, v in vals.items() if v != want]
            if bad:
                out.append(f"{label} 應為 {want}：" + "、".join(f"{n}={vals[n]:g}" for n in bad))
        elif len(set(vals.values())) > 1:
            out.append(f"{label} 各支不同：" + "、".join(f"{n}={v:g}" for n, v in vals.items()))
    out += [f"{c.name} iPORT 設定：{c.warn}" for c in cams if c.warn]
    out += [f"{c.name} 相機回報：{c.health}" for c in cams if c.health]
    rates = {c.name: c.state["rate"][0] for c in cams if c.state}
    if rates and max(rates.values()) > min(rates.values()) * 1.002:
        out.append("Line Rate 各支不同：" + "、".join(f"{n}={v:.0f}" for n, v in rates.items()))
    return out


if __name__ == "__main__":
    # 單支驗證：.venv/bin/python iport_ebus_cam.py 192.168.4.55            只取像
    #                                               … 192.168.4.55 read       取像 + 讀參數
    #                                               … 192.168.4.55 try        取像 + 每項小改、讀回、改回原值
    import sys
    if len(sys.argv) < 2:
        sys.exit("用法：iport_ebus_cam.py <iPORT IP> [read|try]")
    step = sys.argv[2] if len(sys.argv) > 2 else "grab"
    infos = [i for i in iport_cam.discover()[0] if i["ip"] == sys.argv[1]]
    if not infos:
        sys.exit(f"✗ 找不到 {sys.argv[1]}")
    cam = EbusIportCam(infos[0])

    def grab(tag):
        cam.drain()
        t = time.time()
        if not cam.start():
            sys.exit("✗ 開始取像失敗：" + cam.serial_err)
        fr, _ids, err, st = cam.collect(time.time() + 10)
        mean = f"{fr[0].mean():.1f}" if fr else "—"
        print(f"  {'✗' if err or not fr else '✓'} {tag}：亮度 {mean}  {time.time() - t:.2f} 秒  掉包 {st['lost_packets']}  {err}")
    try:
        cam.open()
        print(f"✓ 已連線 {cam.name}", f" ⚠ iPORT 設定：{cam.warn}" if cam.warn else "")
        grab("取像")
        if step in ("read", "try"):
            note = cam.connect_serial()
            show = lambda: "  ".join(f"{k} {cam.state[k][0]:.1f}" for k in ("exposure", "gain", "rate"))
            print("✓ 讀到參數：", show(), " 模式", cam.state["mode"])
            if note:
                print("⚠", note)
            print("  相機版本：", cam.version)
            print("  固定項目：", cam.fixed, fixed_problems([cam]) or "✓")
            grab("讀參數後取像")
        if step == "try":
            old = {k: cam.state[k][0] for k in ("exposure", "gain", "rate")}
            try:
                for k, v in (("exposure", max(10, old["exposure"] * 0.7)), ("gain", old["gain"] + 1), ("rate", old["rate"] * 0.9)):
                    print(f"✓ {k} → {v:.1f} ", cam.tune(k, v), show())
                    grab("改完取像")
            finally:
                for k in ("rate", "exposure", "gain"):
                    cam.tune(k, old[k])
                print("✓ 已改回原值：", show())
    except RuntimeError as e:
        print("✗", e)
        print("  記錄：", LOG_DIR)
        sys.exit(1)
    finally:
        cam.close()
