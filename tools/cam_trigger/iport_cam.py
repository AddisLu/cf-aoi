"""iPORT（Pleora CL-GigE）＋ Basler L803K 取像後端，給多模組一鍵取像用。

pylon 看不到 iPORT（非 Basler 裝置），所以這裡不經 pypylon，直接走 GigE Vision：
  - 控制：GVCP（genicam_client.GevDevice，讀 iPORT 自己的 GenICam XML）
  - 影像：GVSP（本檔自己收 UDP 封包、依 block ID 組回每張）
  - L803K 的曝光 / 增益 / 行頻：經 iPORT 的 Camera Link 序列埠（l800_serial）

做法沿用 cf-aoi tools/cam_align（相機工具，2026-12-16 實機驗證過），GVCP/GenICam/序列埠模組直接用它那份。
取像方式：iPORT 設 MultiFrame + AcquisitionFrameCount=N，按一次 AcquisitionStart 就連續收 N 張。
L803K 自由取像（行頻由序列埠設定），所以「觸發」= 叫 iPORT 開始收。

注意（iPORT 韌體的坑）：
  - 序列埠事件通道開著時程式被硬殺，iPORT 會一直對已關閉的埠重送事件，累積會讓 GVCP 當掉
    （只能斷電重開）。所以序列埠只在讀寫參數時開、用完馬上關；開啟時也先清一次殘留設定。
  - 廣播回來的名稱每 4 bytes 反過來，名稱一律讀暫存器 0xE8（gvcp_discover.true_user_id）。
"""
import contextlib
import ipaddress
import os
import socket
import struct
import subprocess
import threading
import time

import numpy as np

# GVCP / GenICam / L800 序列埠模組在 cf-aoi tools/cam_align（相機工具）裡，和它共用同一份。
# 本資料夾有同名檔（舊的獨立部署）就用本地的；否則從旁邊的 cam_align 匯入。
_HERE = os.path.dirname(os.path.abspath(__file__))
if not os.path.exists(os.path.join(_HERE, "gvcp_setip.py")):
    import sys as _sys
    _sys.path.insert(0, os.path.normpath(os.path.join(_HERE, "..", "cam_align")))

from genicam_client import GevDevice
from gvcp_discover import discover as gvcp_discover, true_user_id
from gvcp_setip import (REG_CCP, REG_NET_IF_CONFIG, REG_PERSISTENT_IP, REG_PERSISTENT_MASK,
                        CFG_PERSISTENT, CFG_DHCP)
from l800_serial import attach as l800_attach, set_line_rate_hz

# GigE Vision bootstrap
REG_SCP0, REG_SCPS0, REG_SCDA0 = 0x0D00, 0x0D04, 0x0D18
REG_HB_TIMEOUT = 0x0938
HB_TIMEOUT_MS = 10000          # 取像期間心跳逾時拉長；結束還原
DO_NOT_FRAGMENT = 0x40000000
GVSP_LEADER, GVSP_TRAILER, GVSP_PAYLOAD = 1, 2, 3
MAX_FRAMES = 255               # iPORT AcquisitionFrameCount 上限

# 序列埠事件殘留設定（上次被硬殺留下的）
_STALE = ((0x00016000, 0),     # Bulk0 事件通知關
          (0x0B00, 0),         # message channel port 歸零
          (0x20017830, 0))     # 序列埠 loopback 關


def is_iport(model, manufacturer=""):
    return "iPORT" in (model or "") or "Pleora" in (manufacturer or "")


def _addrs():
    """{網口: [(ip, prefix)]}"""
    out = subprocess.run(["ip", "-o", "-4", "addr"], capture_output=True, text=True).stdout
    res = {}
    for line in out.splitlines():
        f = line.split()
        if f[1] == "lo" or f[1].startswith(("tailscale", "docker", "virbr")):
            continue
        ip, pfx = f[3].split("/")
        res.setdefault(f[1], []).append((ip, int(pfx)))
    return res


def _pick_src(addrs, devip):
    d = ipaddress.ip_address(devip)
    for ip, pfx in addrs:
        if d in ipaddress.ip_network(f"{ip}/{pfx}", strict=False):
            return ip, pfx
    # 網段對不上時看系統路由（例：某網口只加 /32 位址＋到這支 iPORT 的單一路由）
    try:
        r = subprocess.run(["ip", "-o", "route", "get", devip],
                           capture_output=True, text=True).stdout.split()
        src = r[r.index("src") + 1] if "src" in r else None
        for ip, pfx in addrs:
            if ip == src:
                return ip, pfx
    except (OSError, ValueError, IndexError):
        pass
    return None, None


def discover():
    """找網路上的 iPORT。回傳 (可用清單 [info], 連不上的說明 [str])。

    info: ip / mac / model / version / serial / user_id / iface / srcip / iface_net
    """
    amap = _addrs()
    found = {}
    for ifn, addrs in amap.items():
        if ifn.startswith("wl"):
            continue
        for src, _p in addrs:
            try:
                devs = gvcp_discover(ifn, src, timeout=1.0)
            except OSError:
                continue
            for ip, info in devs.items():
                if not is_iport(info.get("model"), info.get("manufacturer")):
                    continue
                dip = info.get("ip") or ip
                srcip, pfx = _pick_src(addrs, dip)
                prev = found.get(info["mac"])
                if prev and prev.get("srcip"):
                    continue
                info = dict(info, ip=dip, iface=ifn, srcip=srcip,
                            iface_net=str(ipaddress.ip_network(f"{srcip}/{pfx}", strict=False)) if srcip else "")
                found[info["mac"]] = info
    ok, bad = [], []
    for info in found.values():
        if not info["srcip"]:
            bad.append(f"iPORT {info['ip']}（{info['iface']}）：主機這個網口沒有同網段位址，連不上")
            continue
        try:
            real = true_user_id(info["iface"], info["srcip"], info["ip"])
            if real:
                info["user_id"] = real
        except OSError:
            pass
        ok.append(info)
    return ok, bad


class IportCam:
    """一台 iPORT＋L803K。所有 GVCP 收發都在 self.lock 裡（心跳執行緒共用同一個 socket）。"""

    is_iport = True

    def __init__(self, info):
        self.info = info
        self.ip = info["ip"]
        mac = info["mac"].replace(":", "")
        self.name = info.get("user_id") or f"iPORT_{mac[-4:]}"
        self.lock = threading.RLock()
        self.dev = None
        self.g = None
        self.ctrl = {}
        self.orig = {}
        self.rx = None
        self.packet = 1500
        self.l800 = None            # (bridge, L800) —— 序列埠，平常關著
        self.limits = {}            # exposure / gain / rate → (min, max)
        self.serial_err = ""
        self._hb_stop = threading.Event()
        self._hb = None
        self.frames = 1
        self.stats = dict(frames=0, packets=0, lost_packets=0, failed=0)

    # ------------------------------------------------------------ 開關
    def open(self):
        self.dev = GevDevice(self.info["iface"], self.info["srcip"], self.ip)
        self.g = self.dev.g
        with self.lock:
            ccp = self.g.read_reg(self.ip, REG_CCP)
            if ccp is None:
                raise RuntimeError(f"{self.name}（{self.ip}）沒有回應：iPORT 斷電重開後再試")
            if ccp[0] != 0:
                raise RuntimeError(f"{self.name}（{self.ip}）被其他程式占用（相機工具、eBUS Player 或產線 Grab）")
            r = self.g.write_reg(self.ip, [(REG_CCP, 2)])
            if r is None or r[0] != 0:
                raise RuntimeError(f"{self.name}：取得控制權失敗")
            for reg, val in _STALE:                       # 清上次硬殺留下的序列埠事件設定
                self.g.write_reg(self.ip, [(reg, val)])
            hb = self.g.read_reg(self.ip, REG_HB_TIMEOUT)
            if hb is not None:
                self.orig["hb"] = hb[0]
                self.g.write_reg(self.ip, [(REG_HB_TIMEOUT, HB_TIMEOUT_MS)])
        self._hb = threading.Thread(target=self._heartbeat, daemon=True)
        self._hb.start()
        with self.lock:
            self.dev.load()
            for n in ("AcquisitionMode", "AcquisitionStart", "AcquisitionStop", "AcquisitionFrameCount",
                      "PixelFormat", "Width", "Height"):
                f = self.dev.resolve(n)
                if f is not None:
                    self.ctrl[n] = f
            for n in ("AcquisitionMode", "PixelFormat", "AcquisitionFrameCount"):
                f = self.ctrl.get(n)
                if f is not None:
                    try:
                        self.orig[n] = self.dev.get(f)
                    except Exception:  # noqa: BLE001
                        pass
            if not self.get_int("Width"):
                raise RuntimeError(f"{self.name}：Width=0，L803K 沒有訊號（Camera Link 線 / 相機電源）")
            pf = self.ctrl.get("PixelFormat")
            if pf is not None and self.orig.get("PixelFormat") != "Mono8":
                self.dev.set(pf, "Mono8")
            b = self.g.read_reg(self.ip, REG_SCP0, REG_SCPS0, REG_SCDA0)
            if b is None:
                raise RuntimeError(f"{self.name}：讀串流設定失敗")
            self.orig["scp"], self.orig["scps"], self.orig["scda"] = b
            self.rx = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            self.rx.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 64 * 1024 * 1024)
            self.rx.bind((self.info["srcip"], 0))
            self.rx.settimeout(0.2)
            self.packet = 9000 if _mtu(self.info["iface"]) >= 9000 else 1500
            self.g.write_reg(self.ip, [(REG_SCPS0, DO_NOT_FRAGMENT | self.packet)])
            self.g.write_reg(self.ip, [(REG_SCDA0, struct.unpack(">I", socket.inet_aton(self.info["srcip"]))[0])])
            self.g.write_reg(self.ip, [(REG_SCP0, (self.orig["scp"] & ~0xFFFF) | self.rx.getsockname()[1])])
        self._attach_serial()
        self.set_frames(1)

    def _attach_serial(self):
        """建序列埠、讀參數範圍，然後關掉（要用時再開，見 serial()）。失敗不擋取像。"""
        # 2026-12-23：M7_10（iPORT 韌體 1.03.05.119，DownGrab enp11s0）寫序列埠 TX 視窗（WRITEMEM）
        # 當下 iPORT 的 GVCP 整個沒回應（ping 仍通，只能斷電重開），3 次重現；原因未明。
        # 設 CAM_IPORT_NO_SERIAL=1 就不碰序列埠：照常取像，曝光 / 增益 / 行頻維持相機現值。
        if os.environ.get("CAM_IPORT_NO_SERIAL"):
            self.serial_err = "已設定不開序列埠（CAM_IPORT_NO_SERIAL）：曝光 / 增益 / 行頻維持相機現值"
            return
        with self.lock:
            try:
                br, cam = l800_attach(self.g, self.ip, self.info["srcip"])
                try:
                    self.limits["gain"] = cam.gain_limits()
                    self.limits["exposure"] = cam.expo_limits()
                    pmin, pmax = cam.line_period_limits()
                    self.limits["rate"] = (round(1e6 / pmax), 14100.0)   # 上限用 L803K 規格（同相機工具）
                finally:
                    br.close()
                self.l800 = (br, cam)
                self.serial_err = ""
            except Exception as e:  # noqa: BLE001
                self.l800 = None
                self.serial_err = f"L803K 序列埠連不上（曝光 / 增益不能調）：{e}"

    @contextlib.contextmanager
    def serial(self):
        if self.l800 is None:
            raise RuntimeError(self.serial_err or "序列埠未連線")
        br, cam = self.l800
        with self.lock:
            br.open()
            try:
                yield cam
            finally:
                br.close()

    def _heartbeat(self):
        while not self._hb_stop.wait(1.0):
            try:
                with self.lock:
                    if self.g is not None:
                        self.g.read_reg(self.ip, REG_CCP)
            except Exception:  # noqa: BLE001
                pass

    def close(self):
        if self.g is None:
            return
        self._hb_stop.set()
        with self.lock:
            try:
                self._cmd("AcquisitionStop")
                if self.l800 is not None:
                    self.l800[0].close()
                for reg, val in _STALE:
                    self.g.write_reg(self.ip, [(reg, val)])
                for n in ("AcquisitionMode", "AcquisitionFrameCount", "PixelFormat"):
                    f = self.ctrl.get(n)
                    if f is not None and self.orig.get(n) is not None:
                        try:
                            self.dev.set(f, self.orig[n])
                        except Exception:  # noqa: BLE001
                            pass
                if "scp" in self.orig:
                    self.g.write_reg(self.ip, [(REG_SCPS0, self.orig["scps"])])
                    self.g.write_reg(self.ip, [(REG_SCP0, self.orig["scp"])])
                    self.g.write_reg(self.ip, [(REG_SCDA0, self.orig["scda"])])
                if "hb" in self.orig:
                    self.g.write_reg(self.ip, [(REG_HB_TIMEOUT, self.orig["hb"])])
            finally:
                self.g.write_reg(self.ip, [(REG_CCP, 0)])
                for s in (self.rx, self.g.s, self.l800[0].ev if self.l800 else None):
                    try:
                        if s is not None:
                            s.close()
                    except OSError:
                        pass
                self.g = None

    # ------------------------------------------------------------ GenICam 小工具
    def _cmd(self, name):
        f = self.ctrl.get(name)
        return bool(f) and self.dev.set(f, None)[0]

    def get_int(self, name):
        f = self.ctrl.get(name)
        if f is None:
            return None
        with self.lock:
            try:
                return int(self.dev.get(f))
            except Exception:  # noqa: BLE001
                return None

    def set_frames(self, n):
        n = max(1, min(MAX_FRAMES, int(n)))
        with self.lock:
            am = self.ctrl.get("AcquisitionMode")
            if am is not None and am.entries and "MultiFrame" in am.entries:
                self.dev.set(am, "MultiFrame")
                fc = self.ctrl.get("AcquisitionFrameCount")
                if fc is not None:
                    self.dev.set(fc, n)
            elif am is not None and am.entries and "SingleFrame" in am.entries:
                self.dev.set(am, "SingleFrame")
                n = 1
        self.frames = n
        return n

    # ------------------------------------------------------------ 取像
    def drain(self):
        try:
            while True:
                self.rx.recv(16384)
        except (socket.timeout, BlockingIOError, OSError):
            pass

    def start(self):
        """開始收 self.frames 張（呼叫前先 drain）。回傳是否成功。"""
        with self.lock:
            return self._cmd("AcquisitionStart")

    def collect(self, deadline):
        """收 self.frames 張，到 deadline（time.time()）為止。

        回傳 (frames [ndarray], block_ids [int], err 或 "", 封包統計 dict)。
        """
        want = self.frames
        blocks = {}                         # block_id -> dict(parts, w, h, done)
        order, done = [], []
        pk = lost = 0
        while len(done) < want and time.time() < deadline:
            try:
                pkt = self.rx.recv(self.packet + 64)
            except socket.timeout:
                continue
            p = _parse(pkt)
            if p is None:
                continue
            bid, fmt, pid, body = p
            b = blocks.get(bid)
            if b is None:
                if fmt != GVSP_LEADER and not order:
                    continue                # 上一次殘留的尾巴
                b = blocks[bid] = dict(parts={}, w=0, h=0, done=False)
                order.append(bid)
            pk += 1
            if fmt == GVSP_LEADER and len(body) >= 24:
                b["w"], b["h"] = struct.unpack(">II", body[16:24])
            elif fmt == GVSP_PAYLOAD:
                b["parts"][pid] = body
            elif fmt == GVSP_TRAILER and not b["done"]:
                b["done"] = True
                done.append(bid)
        frames, ids, err = [], [], ""
        for bid in done[:want]:
            b = blocks[bid]
            w, h = b["w"], b["h"]
            if not w or not h:
                err = "收到的影像沒有尺寸資訊"
                break
            data = b"".join(b["parts"][i] for i in sorted(b["parts"]))
            exp = w * h
            if len(data) < exp:
                lost += (exp - len(data) + self.packet - 1) // self.packet
                err = err or f"影像不完整（{100.0 * len(data) / exp:.1f}%）"
            data = (data + b"\x00" * exp)[:exp]
            frames.append(np.frombuffer(data, np.uint8).reshape(h, w))
            ids.append(int(bid))
        if len(done) < want and not err:
            err = f"逾時：只收到 {len(done)}/{want} 張"
        if len(done) < want:
            with self.lock:
                self._cmd("AcquisitionStop")
        self.stats["frames"] += len(frames)
        return frames, ids, err, dict(packets=pk, lost_packets=lost)

    # ------------------------------------------------------------ 參數（介面同 cam_setup 的 pylon 版本）
    def param_info(self, key):
        try:
            if key == "height":
                f = self.ctrl.get("Height")
                if f is None:
                    return None
                with self.lock:
                    lo, hi, inc = self.dev.limits(f)
                    v = int(self.dev.get(f))
                return dict(node="Height", value=v, min=lo, max=hi, inc=inc or 1, writable=True)
            if self.l800 is None or key not in ("exposure", "gain", "rate"):
                return None
            with self.serial() as cam:
                v = {"exposure": cam.expo_us, "gain": cam.gain_db,
                     "rate": lambda: 1e6 / cam.line_period_us()}[key]()
            lo, hi = self.limits.get(key, (None, None))
            node = {"exposure": "L803K 曝光 (µs)", "gain": "L803K 增益 (dB)", "rate": "L803K 行頻 (Hz)"}[key]
            return dict(node=node, value=float(v), min=lo, max=hi, inc=0.1 if key == "gain" else 1,
                        writable=True)
        except Exception:  # noqa: BLE001
            return None

    def set_param(self, key, value):
        try:
            if key == "height":
                f = self.ctrl.get("Height")
                with self.lock:
                    lo, hi, _ = self.dev.limits(f)
                    v = int(min(hi, max(lo, value)))
                    self.dev.set(f, v)
                    got = int(self.dev.get(f))
                return got, ("" if lo <= value <= hi else f"超出範圍 {lo:g}–{hi:g}，已夾到 {v:g}")
            if self.l800 is None:
                return None, self.serial_err or "序列埠未連線"
            lo, hi = self.limits.get(key, (None, None))
            v = float(value)
            msg = ""
            if lo is not None and hi is not None and not lo <= v <= hi:
                v = min(hi, max(lo, v))
                msg = f"超出範圍 {lo:g}–{hi:g}，已夾到 {v:g}"
            with self.serial() as cam:
                if key == "exposure":
                    got = cam.set_expo_us(v)
                elif key == "gain":
                    got = cam.set_gain_db(v)
                elif key == "rate":
                    set_line_rate_hz(cam, v)
                    got = 1e6 / cam.line_period_us()
                else:
                    return None, "相機沒有這個參數"
            return float(got), msg
        except Exception as e:  # noqa: BLE001
            return None, str(e)[:160]

    def resulting_rate(self):
        """L803K 沒有 ResultingLineRate；行週期讀回來就是相機夾完的實際值。"""
        if self.l800 is None:
            return None
        try:
            with self.serial() as cam:
                return 1e6 / cam.line_period_us()
        except Exception:  # noqa: BLE001
            return None

    def identity(self):
        i = self.info
        pip = pmask = ""
        pon = don = False
        with self.lock:
            r = self.g.read_reg(self.ip, REG_PERSISTENT_IP, REG_PERSISTENT_MASK, REG_NET_IF_CONFIG) if self.g else None
        if r:
            pip, pmask = socket.inet_ntoa(struct.pack(">I", r[0])), socket.inet_ntoa(struct.pack(">I", r[1]))
            pon, don = bool(r[2] & CFG_PERSISTENT), bool(r[2] & CFG_DHCP)
        return dict(mac_raw="", name=i.get("user_id", ""), model=i.get("model", "iPORT"),
                    serial=i.get("serial", ""), firmware=i.get("version", ""), mac=i.get("mac", ""),
                    ip=self.ip, persistent_ip=pip, persistent_mask=pmask, persistent_on=pon, dhcp_on=don,
                    iface=i.get("iface", ""), iface_ip=i.get("srcip", ""), iface_net=i.get("iface_net", ""),
                    kind="iport")


def _mtu(ifn):
    try:
        with open(f"/sys/class/net/{ifn}/mtu") as fh:
            return int(fh.read().strip())
    except (OSError, ValueError):
        return 1500


def _parse(pkt):
    """GVSP 封包 → (block_id, fmt, packet_id, body)；無效回 None。標準 ID 與擴充 ID 都支援。"""
    if len(pkt) < 8:
        return None
    st = struct.unpack(">H", pkt[:2])[0]
    if st != 0 and (st & 0xC000) != 0x4000:
        return None
    if pkt[4] & 0x80:
        if len(pkt) < 20:
            return None
        return struct.unpack(">Q", pkt[8:16])[0], pkt[4] & 0x0F, struct.unpack(">I", pkt[16:20])[0], pkt[20:]
    return struct.unpack(">H", pkt[2:4])[0], pkt[4] & 0x0F, int.from_bytes(pkt[5:8], "big"), pkt[8:]


if __name__ == "__main__":      # 單機測試：.venv/bin/python iport_cam.py [張數]
    import sys
    cams, bad = discover()
    print("找到：", [(c["ip"], c.get("user_id"), c["iface"]) for c in cams], bad)
    for info in cams:
        c = IportCam(info)
        c.open()
        try:
            print(c.name, "序列埠：", c.serial_err or "OK", c.limits)
            for k in ("exposure", "gain", "rate", "height"):
                print(" ", k, c.param_info(k))
            c.set_frames(int(sys.argv[1]) if len(sys.argv) > 1 else 2)
            c.drain()
            t = time.time()
            c.start()
            fr, ids, err, st = c.collect(time.time() + 10)
            print(f"  收到 {len(fr)} 張 {[f.shape for f in fr]} id={ids} err={err!r} {st} {time.time() - t:.2f}s"
                  f" 平均灰階 {[round(float(f.mean()), 1) for f in fr]}")
        finally:
            c.close()
