#!/usr/bin/env python3
"""多模組一鍵取像 + 尺規分析。

取像
- 按一下按鈕（或空白鍵 / Enter），6 支 Basler GigE 線掃相機同時軟體觸發；
  iPORT（L803K 經 Pleora CL-GigE）也一起取像（iport_cam.py，不經 pylon）。
- 每次連續取 N 張（每張 = 相機設定的高度，例如 3000 行），在電腦端上下拼成一張長圖；
  平台不必和取像同步，只要 N 張的時間夠尺完整通過。
- 觸發用 AcquisitionStart（一次觸發 → 相機連續輸出 N 張、張與張之間不斷行）；
  相機不支援時退回 FrameStart 逐張觸發（張與張之間可能有空隙，會在畫面上警告）。
- 存成 <輸出資料夾>/<日期_時間>/<相機名>.png（原始像素）+ capture.json（行頻、觸發時間、幀號）。

分析（尺規）
- 每支相機：X 解析度（µm/px）、視野（mm）、Y 解析度（平台速度 / 行頻）、傾斜（水平度）、
  視野內左右解析度差。
- 相機之間：前後落差（扣掉觸發時間差）、傾斜差、相鄰間隙 / 重疊（需輸入各相機畫面最左邊的數字）。
- 關閉程式時把相機觸發設定還原，pylon Viewer 之後照常可用。
"""
import os
import sys
import json
import math
import time
import datetime
import threading
import ipaddress
import subprocess
from concurrent.futures import ThreadPoolExecutor

import numpy as np
from PIL import Image
from pypylon import pylon, genicam
from PySide6 import QtCore, QtGui, QtWidgets

import ruler_analysis as ra
import charts
import focus
import cam_setup
import iport_cam
import iport_ebus_cam
import theme
import modules
import help_tab

DEFAULT_OUT = os.path.expanduser("~/cam_captures")
THUMB_STEP = 16
DEFAULT_ORDER = "M3_6,M3_5,M3_4,M3_3,M3_2,M3_1"
DEFAULT_REF = "M3_4"          # 基準參考相機一律用第 4 支（換模組時用名稱結尾 _4 的那支）
PACKET_SIZE = 8192            # GigE 封包大小（主機網口 MTU 9000）；開啟時設定，不寫進相機
REF_SUFFIX = 4

# 全線排序、基準選擇（M1…M3、C1、M4…M6；單一模組基準 _4、多模組基準 C1）見 modules.py
auto_order = modules.auto_order
auto_ref = modules.auto_ref
DEFAULT_SPEED = 106.0         # 平台速度 mm/s
DEFAULT_ACCEL = 200.0         # 平台加減速 mm/s²
Image.MAX_IMAGE_PIXELS = None   # 長圖可能超過 PIL 預設上限


# ================================================================ 相機參數小工具
def node(cam, name):
    try:
        return cam.GetNodeMap().GetNode(name)
    except genicam.GenericException:
        return None


def get_val(cam, name):
    n = node(cam, name)
    if n is None or not genicam.IsReadable(n):
        return None
    try:
        return n.ToString() if hasattr(n, "GetEntries") else n.GetValue()   # 列舉回字串，其餘回原值
    except genicam.GenericException:
        return None


def set_enum(cam, name, value):
    n = node(cam, name)
    if n is None or not genicam.IsWritable(n):
        return False
    try:
        n.FromString(value)
        return True
    except genicam.GenericException:
        return False


def set_int(cam, name, value):
    n = node(cam, name)
    if n is None or not genicam.IsWritable(n):
        return False
    try:
        v = max(n.GetMin(), min(n.GetMax(), int(value)))
        n.SetValue(v)
        return True
    except genicam.GenericException:
        return False


def enum_symbolics(cam, name):
    n = node(cam, name)
    if n is None or not genicam.IsReadable(n):
        return []
    return [e.GetSymbolic() for e in n.GetEntries() if genicam.IsAvailable(e)]


def line_rate(cam):
    for n in ("ResultingLineRateAbs", "ResultingLineRate", "AcquisitionLineRateAbs", "AcquisitionLineRate"):
        v = get_val(cam, n)
        if v:
            try:
                return float(v)
            except (TypeError, ValueError):
                pass
    return None


# ================================================================ 網段自動修正
def host_ipv4():
    """回傳 [(網口名稱, IPv4Interface)]（不含 loopback）。"""
    try:
        out = subprocess.run(["ip", "-j", "-4", "addr"], capture_output=True, text=True, timeout=5).stdout
        data = json.loads(out or "[]")
    except Exception:  # noqa: BLE001
        return []
    res = []
    for it in data:
        for a in it.get("addr_info", []):
            if a.get("family") == "inet" and not a["local"].startswith("127."):
                res.append((it["ifname"], ipaddress.ip_interface(f"{a['local']}/{a['prefixlen']}")))
    return res


def fix_camera_ips():
    """找出「插在網段不符的網口」而連不上的 GigE 相機，下暫時 IP（ForceIP）改成所在網口的網段。

    暫時 IP 不改相機裡存的永久 IP；相機斷電後恢復原值，下次開程式會再自動處理。
    回傳 [說明文字]。
    """
    msgs = []
    try:
        tl = pylon.TlFactory.GetInstance().CreateTl("BaslerGigE")
    except genicam.GenericException:
        return msgs
    addrs = host_ipv4()
    used = set()
    todo = []
    for d in tl.EnumerateAllDevices():
        try:
            cam_ip = ipaddress.ip_address(d.GetIpAddress())
            iface_ip = ipaddress.ip_address(d.GetInterface())
        except (ValueError, genicam.GenericException):
            continue
        used.add(cam_ip)
        # 找到發現這台相機的網口，以及該網口所有 IPv4 位址
        ifname = next((n for n, a in addrs if a.ip == iface_ip), None)
        nets = [a for n, a in addrs if n == ifname]
        if any(cam_ip in a.network for a in nets):
            continue                                   # 已在同網段，正常
        # 優先用非 169.254 的網段
        nets.sort(key=lambda a: a.ip.is_link_local)
        if not nets:
            continue
        todo.append((d, ifname, nets[0]))
    for d, ifname, net in todo:
        name = d.GetUserDefinedName() or d.GetSerialNumber()
        # 新 IP：該網段 .1 起找沒人用、也不是主機自己的位址
        hosts = {a.ip for _, a in addrs}
        new = next((h for h in net.network.hosts() if h not in used and h not in hosts), None)
        if new is None:
            msgs.append(f"{name}：{ifname} 網段沒有可用位址，無法修正")
            continue
        try:
            tl.ForceIp(d.GetMacAddress(), str(new), str(net.netmask), "0.0.0.0")
            used.add(new)
            msgs.append(f"{name} 插在 {ifname}（相機 IP {d.GetIpAddress()} 不在此網段）→ 暫時改為 {new}")
        except genicam.GenericException as e:
            msgs.append(f"{name}：暫時改 IP 失敗（{str(e).splitlines()[0]}）")
    if todo:
        time.sleep(2.0)                                # 等相機套用新 IP
    return msgs


# ================================================================ 相機組
class CameraRig:
    """Basler GigE（pypylon，self.cams）＋ iPORT/L803K（iport_cam，self.iports）。

    self.names = Basler 名稱（索引與 self.cams 一致）＋ iPORT 名稱接在後面。
    self.size() 只算 Basler（pylon 陣列的索引用）；全部相機用 self.all_cams()。
    """

    def __init__(self):
        self.cams = None
        self.iports = []
        self.names = []
        self.prev = {}          # i -> {"trigger": {selector: mode}, "frame_count": int}
        self.mode = None        # "acq"（AcquisitionStart + FrameCount，連續不斷行）/ "frame"（逐張觸發）
        self.frames = 1
        self.heights = {}
        self.rates = {}
        self.ip_fixes = []      # 開啟時自動修正網段的說明（也放 iPORT 連不上的提醒）
        self.focus_saved = None  # 對焦模式中：原本的 heights / frames
        self.info = {}          # 名稱 -> 身分與參數（寫進 capture.json）
        self.ifaces = {}        # 名稱 -> 主機網口名稱（健檢讀網卡丟包用）

    # ---------------------------------------------------------------- 開關
    def open(self):
        tl = pylon.TlFactory.GetInstance()
        dev_class = os.environ.get("CAM_DEVICE_CLASS", "BaslerGigE")   # 測試可用 BaslerCamEmu
        if dev_class == "BaslerGigE":
            self.ip_fixes = fix_camera_ips()
        devs = [d for d in tl.EnumerateDevices() if d.GetDeviceClass() == dev_class]
        if os.environ.get("CAM_ONLY_IPORT"):      # 只看下排 iPORT（例如單支對焦，更新較快）
            devs = []
        ip_infos = []
        if dev_class == "BaslerGigE" and not os.environ.get("CAM_NO_IPORT"):
            try:
                ip_infos, bad = iport_cam.discover()
                self.ip_fixes += bad
            except Exception as e:  # noqa: BLE001
                self.ip_fixes.append(f"iPORT 搜尋失敗：{e}")
        if not devs and not ip_infos:
            raise RuntimeError("找不到任何相機（Basler GigE / iPORT）")
        if devs:
            devs.sort(key=lambda d: (d.GetUserDefinedName() or d.GetSerialNumber()))
            self.cams = pylon.InstantCameraArray(len(devs))
            for i, d in enumerate(devs):
                self.cams[i].Attach(tl.CreateDevice(d))
                self.names.append(d.GetUserDefinedName() or d.GetSerialNumber())
            self.cams.Open()
            modes = []
            for i in range(self.size()):
                modes.append(self._prepare(i))
            self.mode = "acq" if all(m == "acq" for m in modes) else "frame"
            for i in range(self.size()):
                self._apply_mode(i)
                self.heights[self.names[i]] = int(get_val(self.cams[i], "Height") or 0)
                self.rates[self.names[i]] = line_rate(self.cams[i])
        else:
            self.mode = "acq"
        ebus = iport_ebus_cam.enabled()       # 控制走原廠 eBUS：可即時改 L803K 曝光 / 增益 / 行頻
        ip_infos = sorted(ip_infos, key=lambda x: (x.get("user_id") or x["mac"]))
        opened = []
        for info in ip_infos:
            c = (iport_ebus_cam.EbusIportCam if ebus else iport_cam.IportCam)(info)
            if c.name in self.names or c.name in [o[0].name for o in opened]:
                c.name = f"{c.name}_{info['mac'][-5:].replace(':', '')}"
            opened.append((c, info))

        def try_open(c):
            try:
                c.open()
            except Exception as e:  # noqa: BLE001
                return e
        with ThreadPoolExecutor(max_workers=(len(opened) or 1) if ebus else 1) as ex:   # eBUS 每支一個程序，可同時開
            results = list(ex.map(try_open, [c for c, _i in opened]))
        for (c, info), e in zip(opened, results):
            if e is not None:
                try:
                    c.close()
                except Exception:  # noqa: BLE001
                    pass
                self.ip_fixes.append(f"iPORT {c.name}（{c.ip}）沒有開啟：{e}")
                continue
            if c.serial_err:
                self.ip_fixes.append(f"{c.name}：{c.serial_err}")
            self.iports.append(c)
            self.names.append(c.name)
            self.heights[c.name] = c.get_int("Height") or 0
            self.rates[c.name] = c.resulting_rate()
        if not self.names:
            raise RuntimeError("相機都開不起來：" + "；".join(self.ip_fixes))
        self.set_frames(1)
        self.refresh_info()

    def all_cams(self):
        """全部相機物件（順序同 self.names）：pylon InstantCamera 或 IportCam。"""
        out = [self.cams[i] for i in range(self.size())]
        return out + list(self.iports)

    def iport_names(self):
        return [c.name for c in self.iports]

    def refresh_info(self):
        """讀每支相機的身分與目前參數（開啟時、改參數後）。"""
        for nm, cam in zip(self.names, self.all_cams()):
            try:
                idn = cam_setup.identity(cam)
            except Exception:  # noqa: BLE001
                idn = {}
            p = {}
            for key in cam_setup.PARAMS:
                inf = cam_setup.param_info(cam, key)
                if inf:
                    p[key] = inf["value"]
            p["resulting_rate"] = cam_setup.resulting_rate(cam)
            self.info[nm] = dict(idn, params=p)
            self.ifaces[nm] = idn.get("iface", "")
        for c in self.iports:
            self.rates[c.name] = self.info[c.name]["params"].get("resulting_rate") or self.rates.get(c.name)

    # ---------------------------------------------------------------- 健檢（每次取像前後讀統計，算差值）
    STATS = ("Statistic_Total_Buffer_Count", "Statistic_Failed_Buffer_Count", "Statistic_Buffer_Underrun_Count",
             "Statistic_Total_Packet_Count", "Statistic_Failed_Packet_Count",
             "Statistic_Resend_Request_Count", "Statistic_Resend_Packet_Count")

    def _stats(self):
        out = {}
        for i in range(self.size()):
            d = {}
            try:
                sg = self.cams[i].GetStreamGrabberNodeMap()
                for k in self.STATS:
                    n = sg.GetNode(k)
                    if n is not None and genicam.IsReadable(n):
                        d[k] = int(n.GetValue())
            except Exception:  # noqa: BLE001
                pass
            out[self.names[i]] = d
        return out

    def _nic(self):
        out = {}
        for ifn in set(self.ifaces.values()):
            if not ifn:
                continue
            d = 0
            for f in ("rx_dropped", "rx_missed_errors", "rx_fifo_errors"):
                try:
                    with open(f"/sys/class/net/{ifn}/statistics/{f}") as fh:
                        d += int(fh.read().strip() or 0)
                except (OSError, ValueError):
                    pass
            out[ifn] = d
        return out

    def _prepare(self, i):
        cam = self.cams[i]
        sels = enum_symbolics(cam, "TriggerSelector")
        trig = {}
        for s in sels:
            set_enum(cam, "TriggerSelector", s)
            trig[s] = get_val(cam, "TriggerMode")
        fc = get_val(cam, "AcquisitionFrameCount")
        self.prev[i] = dict(trigger=trig, frame_count=fc, selectors=sels)
        can_acq = ("AcquisitionStart" in sels and node(cam, "AcquisitionFrameCount") is not None)
        if can_acq:
            set_enum(cam, "TriggerSelector", "AcquisitionStart")
            can_acq = "Software" in enum_symbolics(cam, "TriggerSource")
        return "acq" if can_acq else "frame"

    def _apply_mode(self, i):
        cam = self.cams[i]
        sels = self.prev[i]["selectors"]
        set_enum(cam, "AcquisitionMode", "Continuous")
        # 封包大小 8192、間隔 0（新相機出廠是 1500，會大量掉包）；只在本次使用，不存進相機
        if node(cam, "GevSCPSPacketSize") is not None:
            before = get_val(cam, "GevSCPSPacketSize")
            set_int(cam, "GevSCPSPacketSize", PACKET_SIZE)
            set_int(cam, "GevSCPD", 0)
            after = get_val(cam, "GevSCPSPacketSize")
            if before != after:
                self.ip_fixes.append(f"{self.names[i]} 封包大小 {before} → {after}")
        if self.mode == "acq":
            if "FrameStart" in sels:
                set_enum(cam, "TriggerSelector", "FrameStart")
                set_enum(cam, "TriggerMode", "Off")
            set_enum(cam, "TriggerSelector", "AcquisitionStart")
            set_enum(cam, "TriggerMode", "On")
            if not set_enum(cam, "TriggerSource", "Software"):
                raise RuntimeError(f"{self.names[i]}: 無法設定 AcquisitionStart 軟體觸發")
        else:
            if "AcquisitionStart" in sels and "FrameStart" in sels:
                set_enum(cam, "TriggerSelector", "AcquisitionStart")
                set_enum(cam, "TriggerMode", "Off")
            target = "FrameStart" if "FrameStart" in sels else "AcquisitionStart"
            set_enum(cam, "TriggerSelector", target)
            set_enum(cam, "TriggerMode", "On")
            if not set_enum(cam, "TriggerSource", "Software"):
                raise RuntimeError(f"{self.names[i]}: 無法設定 {target} 軟體觸發")

    def pause(self):
        """停止 pylon 取像（改高度等參數前）。iPORT 平常就是停的，不用動。"""
        if self.cams is not None and self.cams.IsGrabbing():
            self.cams.StopGrabbing()

    def set_frames(self, n):
        """設定每次觸發連續取幾張。需要停止取像再改。"""
        n = max(1, min(iport_cam.MAX_FRAMES, int(n)))
        self.pause()
        for i in range(self.size()):
            cam = self.cams[i]
            if self.mode == "acq":
                set_int(cam, "AcquisitionFrameCount", n)
            cam.MaxNumBuffer.Value = n + 4
        for c in self.iports:
            c.set_frames(n)
        self.frames = n
        if self.cams is not None:
            self.cams.StartGrabbing(pylon.GrabStrategy_OneByOne)

    # ---------------------------------------------------------------- 對焦模式
    def focus_begin(self, lines):
        """對焦用：每張只取 lines 行、每次 1 張（更新快）。原本的高度/張數記下來，focus_end 還原。"""
        if self.focus_saved is not None:
            return
        self.pause()
        self.focus_saved = dict(heights=dict(self.heights), frames=self.frames)
        for i in range(self.size()):
            nm, cam = self.names[i], self.cams[i]
            h = lines
            mx = node(cam, "Height")
            if mx is not None:
                h = min(lines, int(cam.Height.Max))
            set_int(cam, "Height", h)
            self.heights[nm] = int(get_val(cam, "Height") or h)
        for c in self.iports:
            got, _m = c.set_param("height", lines)
            self.heights[c.name] = int(got or lines)
        self.set_frames(1)

    def focus_end(self):
        if self.focus_saved is None:
            return
        self.pause()
        for i in range(self.size()):
            nm = self.names[i]
            h = self.focus_saved["heights"].get(nm)
            if h:
                set_int(self.cams[i], "Height", h)
                self.heights[nm] = int(get_val(self.cams[i], "Height") or h)
        for c in self.iports:
            h = self.focus_saved["heights"].get(c.name)
            if h:
                got, _m = c.set_param("height", h)
                self.heights[c.name] = int(got or h)
        frames = self.focus_saved["frames"]
        self.focus_saved = None
        self.set_frames(frames)

    def close(self):
        if self.focus_saved is not None:          # 對焦中直接關程式：iPORT 高度還原（Basler 在下面）
            for c in self.iports:
                h = self.focus_saved["heights"].get(c.name)
                if h:
                    c.set_param("height", h)
        for c in self.iports:
            try:
                c.close()
            except Exception:  # noqa: BLE001
                pass
        self.iports = []
        if self.cams is None:
            self.focus_saved = None
            return
        try:
            if self.cams.IsGrabbing():
                self.cams.StopGrabbing()
        except genicam.GenericException:
            pass
        if self.focus_saved is not None:          # 對焦中直接關程式：高度還原
            for i in range(self.size()):
                h = self.focus_saved["heights"].get(self.names[i])
                try:
                    if h:
                        set_int(self.cams[i], "Height", h)
                except genicam.GenericException:
                    pass
            self.focus_saved = None
        for i in range(self.cams.GetSize()):
            cam = self.cams[i]
            p = self.prev.get(i, {})
            try:
                for s, mode in p.get("trigger", {}).items():
                    set_enum(cam, "TriggerSelector", s)
                    # 取像觸發一律回到 Off（自由取像，pylon Viewer 預設）；
                    # 就算上次程式異常結束、開啟時讀到的是 On，也不會把相機卡在等觸發。
                    # 行觸發（LineStart）等其他選擇器照原值還原。
                    if s in ("AcquisitionStart", "FrameStart"):
                        set_enum(cam, "TriggerMode", "Off")
                    else:
                        set_enum(cam, "TriggerMode", mode or "Off")
                if p.get("frame_count"):
                    set_int(cam, "AcquisitionFrameCount", p["frame_count"])
            except genicam.GenericException:
                pass
        try:
            self.cams.Close()
        except genicam.GenericException:
            pass
        self.cams = None

    def size(self):
        """Basler（pylon 陣列）支數。全部相機數 = len(self.names)。"""
        return 0 if self.cams is None else self.cams.GetSize()

    # ---------------------------------------------------------------- 取像
    def _drain(self):
        """丟掉上一次殘留在佇列裡的影像。"""
        if self.cams is not None:
            while True:
                res = self.cams.RetrieveResult(0, pylon.TimeoutHandling_Return)
                if res is None or not res.IsValid():
                    break
                res.Release()
        for c in self.iports:
            c.drain()

    def shoot(self, only=None):
        """觸發一次，每支相機取 self.frames 張並拼接。only＝只取這一支（Basler 或 iPORT；單顆對焦用，更新較快）。

        回傳 dict(images={名稱: ndarray 或 None}, errors={名稱: 訊息}, trig_s={名稱: 觸發時間}, gaps={...})。
        """
        n = self.size()
        N = self.frames
        # 單顆：only 是 Basler → 只觸發這一支、不收 iPORT；only 是 iPORT → Basler 都不觸發
        act = [i for i in range(n) if not only or self.names[i] == only]
        bnames = [self.names[i] for i in act]
        self._drain()
        st0, nic0 = self._stats(), self._nic()
        trig = {}
        if act and self.mode == "acq":
            # 確認每支都在等觸發
            for i in act:
                cam = self.cams[i]
                ready = True
                if node(cam, "AcquisitionStatusSelector") is not None:
                    set_enum(cam, "AcquisitionStatusSelector", "AcquisitionTriggerWait")
                    t_end = time.time() + 2
                    while not bool(get_val(cam, "AcquisitionStatus")) and time.time() < t_end:
                        time.sleep(0.005)
                    ready = bool(get_val(cam, "AcquisitionStatus"))
                if not ready:
                    raise RuntimeError(f"{self.names[i]} 尚未就緒（沒有在等觸發）")
        elif act:
            for i in act:
                if not self.cams[i].WaitForFrameTriggerReady(2000, pylon.TimeoutHandling_Return):
                    raise RuntimeError(f"{self.names[i]} 尚未就緒")
        t0 = time.perf_counter()
        for i in act:
            a = time.perf_counter()
            if self.mode == "acq":
                self.cams[i].TriggerSoftware.Execute()
            else:
                self.cams[i].ExecuteSoftwareTrigger()
            trig[self.names[i]] = (a + time.perf_counter()) / 2 - t0
        # iPORT：L803K 自由取像，叫 iPORT 開始收 N 張（緊接在 Basler 觸發之後）
        errors = {}
        started = []
        for c in self.iports:
            if only and c.name != only:
                continue
            a = time.perf_counter()
            if c.start():
                started.append(c)
            else:
                errors[c.name] = (getattr(c, "is_ebus", False) and c.serial_err) or "iPORT 開始取像失敗（沒有回應）"
            trig[c.name] = (a + time.perf_counter()) / 2 - t0

        frames = {nm: [] for nm in self.names}
        block_ids = {nm: [] for nm in self.names}
        need = {nm: N for nm in bnames}
        # 每張 = 高度 / 行頻 秒；多給一些餘裕
        per_frame = max([(self.heights[nm] / self.rates[nm]) if self.rates.get(nm) else 1.0
                         for nm in self.names] or [1.0])
        deadline = time.time() + per_frame * N * 1.5 + 5
        ipres = {}

        def run_iport(c):
            ipres[c.name] = c.collect(deadline)
        threads = [threading.Thread(target=run_iport, args=(c,), daemon=True) for c in started]
        for t in threads:
            t.start()
        retriggered = 1
        while any(v > 0 for v in need.values()) and time.time() < deadline:
            if self.mode == "frame" and retriggered < N and all(
                    len(frames[nm]) + (1 if nm in errors else 0) >= retriggered for nm in bnames):
                for i in act:
                    self.cams[i].WaitForFrameTriggerReady(2000, pylon.TimeoutHandling_Return)
                    self.cams[i].ExecuteSoftwareTrigger()
                retriggered += 1
            res = self.cams.RetrieveResult(500, pylon.TimeoutHandling_Return)
            if res is None or not res.IsValid():
                continue
            try:
                nm = self.names[res.GetCameraContext()]
                if need.get(nm, 0) <= 0:
                    continue
                need[nm] -= 1
                if res.GrabSucceeded():
                    frames[nm].append(res.GetArray().copy())
                    block_ids[nm].append(int(res.GetBlockID()))
                else:
                    errors[nm] = res.GetErrorDescription().splitlines()[0]
            finally:
                res.Release()
        for t in threads:
            t.join(max(0.0, deadline - time.time()) + 2)
        ipstat = {}
        for c in started:
            fr, ids, err, st = ipres.get(c.name, ([], [], "沒有收到影像", {}))
            frames[c.name], block_ids[c.name], ipstat[c.name] = fr, ids, st
            if err:
                errors[c.name] = err
        images, gaps = {}, {}
        for nm in self.names:
            if nm in need and need[nm] > 0 and nm not in errors:
                errors[nm] = f"逾時：只收到 {N - need[nm]}/{N} 張"
            ids = block_ids[nm]
            gaps[nm] = [b - a - 1 for a, b in zip(ids, ids[1:]) if b - a != 1]
            if nm in errors or len(frames[nm]) != N:
                images[nm] = None
            else:
                images[nm] = frames[nm][0] if N == 1 else np.vstack(frames[nm])
        # 健檢：完整度（收到完整的張數 / 應有張數）、掉包、重送、網卡丟包（取像期間的增量）
        st1, nic1 = self._stats(), self._nic()
        health = {}
        for nm in self.names:
            ifn = self.ifaces.get(nm, "")
            ok_n = len(frames[nm])
            h = dict(frames_ok=ok_n, frames_expected=N, complete_pct=100.0 * ok_n / max(1, N),
                     iface=ifn, nic_drops=(nic1.get(ifn, 0) - nic0.get(ifn, 0)) if ifn in nic0 else None,
                     frame_gaps=sum(gaps[nm]) if gaps[nm] else 0)
            if nm in ipstat or nm in self.iport_names():
                s = ipstat.get(nm, {})
                h.update(failed_buffers=None, underrun=None, packets=s.get("packets"),
                         failed_packets=s.get("lost_packets"), resend_requests=None, kind="iport")
            else:
                a, b = st0.get(nm, {}), st1.get(nm, {})
                dd = {k: b[k] - a[k] for k in b if k in a}
                h.update(failed_buffers=dd.get("Statistic_Failed_Buffer_Count"),
                         underrun=dd.get("Statistic_Buffer_Underrun_Count"),
                         packets=dd.get("Statistic_Total_Packet_Count"),
                         failed_packets=dd.get("Statistic_Failed_Packet_Count"),
                         resend_requests=dd.get("Statistic_Resend_Request_Count"))
            health[nm] = h
        return dict(images=images, errors=errors, trig_s=trig, gaps=gaps, block_ids=block_ids, health=health)


# ================================================================ 存檔 / 縮圖
def display_thumb(arr, max_h=None):
    """縮圖並拉對比（只用於畫面顯示，存檔仍是原始像素）。"""
    step_y = THUMB_STEP
    if max_h and arr.shape[0] / step_y > max_h:
        step_y = int(math.ceil(arr.shape[0] / max_h))
    t = arr[::step_y, ::THUMB_STEP].astype(np.float32)
    lo, hi = np.percentile(t, (0.5, 99.5))
    if hi - lo < 1:
        hi = lo + 1
    return np.ascontiguousarray(np.clip((t - lo) * (255.0 / (hi - lo)), 0, 255).astype(np.uint8))


def save_image(path, arr):
    if path.endswith(".tif"):
        Image.fromarray(arr).save(path)
    else:
        Image.fromarray(arr).save(path, compress_level=1)


def load_capture(folder, names=None, pool=None):
    """讀一次取像的資料夾：影像 + capture.json。names＝只讀這些相機；pool＝並行解碼（37 支時快很多）。"""
    meta = {}
    mp = os.path.join(folder, "capture.json")
    if os.path.exists(mp):
        with open(mp, encoding="utf-8") as f:
            meta = json.load(f)
    files = {}
    # 有 capture.json 的相機清單就只讀這些（資料夾裡另存的報告圖等不會被當成相機）
    known = set(meta.get("frame_height") or meta.get("line_rate_hz") or ())
    for fn in sorted(os.listdir(folder)):
        base, ext = os.path.splitext(fn)
        if ext.lower() in (".png", ".tif", ".tiff") and not base.startswith(("overlay_", "analysis_report")) \
                and (not known or base in known) and (names is None or base in names):
            files[base] = os.path.join(folder, fn)

    def rd(path):
        return np.asarray(Image.open(path).convert("L"))
    if pool is not None:
        futs = {k: pool.submit(rd, p) for k, p in files.items()}
        images = {k: f.result() for k, f in futs.items()}
    else:
        images = {k: rd(p) for k, p in files.items()}
    return images, meta


def to_qpixmap(gray_or_bgr):
    a = np.ascontiguousarray(gray_or_bgr)
    if a.ndim == 2:
        h, w = a.shape
        q = QtGui.QImage(a.data, w, h, w, QtGui.QImage.Format_Grayscale8).copy()
    else:
        h, w, _ = a.shape
        rgb = np.ascontiguousarray(a[:, :, ::-1])
        q = QtGui.QImage(rgb.data, w, h, 3 * w, QtGui.QImage.Format_RGB888).copy()
    return QtGui.QPixmap.fromImage(q)


# ================================================================ 背景工作
class Worker(QtCore.QObject):
    shot_done = QtCore.Signal(object)
    shot_failed = QtCore.Signal(str)
    analysis_done = QtCore.Signal(object)
    analysis_failed = QtCore.Signal(str)
    frames_set = QtCore.Signal(int, str)
    focus_started = QtCore.Signal(str)
    focus_stopped = QtCore.Signal(str)
    focus_shot = QtCore.Signal(object)
    focus_ruler_shot = QtCore.Signal(object)
    setup_done = QtCore.Signal(object)
    tune_done = QtCore.Signal(object)

    def __init__(self, rig):
        super().__init__()
        self.rig = rig
        # 存檔 / 縮圖 / 分析並行：37 支全線時用到 32 核（至少 6）
        self.pool = ThreadPoolExecutor(max_workers=max(6, min(32, os.cpu_count() or 6, rig.size() or 6)))
        self.lock = threading.Lock()
        self.focus_only = None      # 對焦輔助單顆取像：只取這一支（None＝全部）
        self.save_mods = None       # 要存檔的模組（None＝全部）；取像頁的勾選設定

    @QtCore.Slot(int)
    def set_frames(self, n):
        with self.lock:
            try:
                self.rig.set_frames(n)
                self.frames_set.emit(n, "")
            except Exception as e:  # noqa: BLE001
                self.frames_set.emit(self.rig.frames, str(e).splitlines()[0])

    @QtCore.Slot(str, str)
    def shoot(self, out_root, fmt):
        if not self.lock.acquire(blocking=False):
            return
        try:
            t0 = time.perf_counter()
            r = self.rig.shoot()
            t_grab = time.perf_counter() - t0
            stamp = datetime.datetime.now().strftime("%Y%m%d_%H%M%S_%f")[:-3]
            folder = os.path.join(out_root, stamp)
            os.makedirs(folder, exist_ok=True)
            ext = ".tif" if fmt == "TIFF" else ".png"
            mods = self.save_mods
            saved = [nm for nm, arr in r["images"].items()
                     if arr is not None and (mods is None or modules.module_of(nm) in mods)]
            futs = [self.pool.submit(save_image, os.path.join(folder, nm + ext), r["images"][nm]) for nm in saved]
            meta = dict(saved=saved, time=stamp, mode=self.rig.mode, frames=self.rig.frames,
                        frame_height=self.rig.heights, line_rate_hz=self.rig.rates,
                        trigger_offset_s=r["trig_s"], frame_gaps=r["gaps"], errors=r["errors"],
                        block_ids=r["block_ids"], health=r.get("health", {}), cameras=self.rig.info)
            with open(os.path.join(folder, "capture.json"), "w", encoding="utf-8") as f:
                json.dump(meta, f, ensure_ascii=False, indent=1)
            tf = {nm: self.pool.submit(display_thumb, arr, max_h=400) for nm, arr in r["images"].items()
                  if arr is not None}
            thumbs = {nm: (tf[nm].result() if nm in tf else None) for nm in r["images"]}
            for fu in futs:
                fu.result()
            skew = (max(r["trig_s"].values()) - min(r["trig_s"].values())) * 1000 if r["trig_s"] else 0
            self.shot_done.emit(dict(folder=folder, thumbs=thumbs, images=r["images"], meta=meta, health=r.get("health", {}),
                                     shapes={k: None if v is None else v.shape for k, v in r["images"].items()},
                                     errors=r["errors"], gaps=r["gaps"], skew=skew,
                                     t_grab=t_grab, t_all=time.perf_counter() - t0))
        except Exception as e:  # noqa: BLE001
            self.shot_failed.emit(str(e).splitlines()[0] if str(e) else repr(e))
        finally:
            self.lock.release()

    # ---------------------------------------------------------------- 對焦
    @QtCore.Slot()
    def focus_begin(self):
        with self.lock:
            try:
                self.rig.focus_begin(focus.FOCUS_HEIGHT)
                self.focus_started.emit("")
            except Exception as e:  # noqa: BLE001
                self.focus_started.emit(str(e).splitlines()[0] if str(e) else repr(e))

    @QtCore.Slot()
    def focus_end(self):
        with self.lock:
            try:
                self.rig.focus_end()
                self.focus_stopped.emit("")
            except Exception as e:  # noqa: BLE001
                self.focus_stopped.emit(str(e).splitlines()[0] if str(e) else repr(e))

    @QtCore.Slot()
    def focus_shoot(self):
        if not self.lock.acquire(blocking=False):
            return
        try:
            if self.rig.focus_saved is None:
                return
            r = self.rig.shoot(only=self.focus_only)
            imgs = {k: v for k, v in r["images"].items() if v is not None}
            futs = {k: self.pool.submit(focus.focus_metrics, v) for k, v in imgs.items()}
            metrics = {k: f.result() for k, f in futs.items()}
            self.focus_shot.emit(dict(images=imgs, metrics=metrics, errors=r["errors"]))
        except Exception as e:  # noqa: BLE001
            self.focus_shot.emit(dict(error=str(e).splitlines()[0] if str(e) else repr(e)))
        finally:
            self.lock.release()

    @QtCore.Slot(object)
    def tune_job(self, job):
        """讀 / 改 L803K 參數（即時調整列）。看影像時排在兩張影像之間執行，不用停止。"""
        cams = [c for c in self.rig.iports if c.name in job["names"] and getattr(c, "is_ebus", False)]
        errs, notes = {}, {}

        def one(c):
            try:
                if job["op"] == "read" or c.state is None:
                    notes[c.name] = c.connect_serial()
                if job["op"] == "set":
                    notes[c.name] = c.tune(job["key"], job["value"])
                    if job["key"] == "mode":
                        c.connect_serial()            # 固定項目也重讀
            except Exception as e:  # noqa: BLE001
                errs[c.name] = str(e).splitlines()[0] if str(e) else repr(e)
        with self.lock:
            with ThreadPoolExecutor(max_workers=max(1, len(cams))) as ex:
                list(ex.map(one, cams))
            for c in cams:
                if c.state is None:
                    continue
                self.rig.rates[c.name] = c.state["rate"][0]
                p = self.rig.info.setdefault(c.name, {}).setdefault("params", {})     # capture.json 記實際值
                p.update({k: c.state[k][0] for k in ("exposure", "gain", "rate")}, resulting_rate=c.state["rate"][0])
        self.tune_done.emit(dict(job=job, errors=errs, notes=notes,
                                 states={c.name: dict(c.state) for c in cams if c.state and c.name not in errs},
                                 fixed={c.name: dict(c.fixed) for c in cams if c.fixed},
                                 problems=iport_ebus_cam.fixed_problems(
                                     [c for c in self.rig.iports if getattr(c, "is_ebus", False)])))

    @QtCore.Slot(object)
    def setup_job(self, job):
        with self.lock:
            try:
                r = cam_setup.run_job(self.rig, job)
            except Exception as e:  # noqa: BLE001
                r = dict(error=str(e).splitlines()[0] if str(e) else repr(e))
            self.setup_done.emit(r)

    @QtCore.Slot()
    def focus_ruler_shoot(self):
        """掃尺對焦：用目前的取像設定拍一次（尺要通過相機），每支相機算尺刻線對焦分數。"""
        if not self.lock.acquire(blocking=False):
            self.focus_ruler_shot.emit(dict(error="相機正在忙（取像或對焦中），請稍候再按"))
            return
        try:
            r = self.rig.shoot(only=self.focus_only)
            imgs = {k: v for k, v in r["images"].items() if v is not None}

            def one(img):
                fb = ra.find_band(img)
                band = fb[0] if fb else (0, 0)
                m = ra.ruler_focus(img, band)
                # 放大檢視只需要尺那一段
                crop = img[band[0]:band[1]] if band[1] > band[0] else img[:1024]
                return m, np.ascontiguousarray(crop)
            futs = {k: self.pool.submit(one, v) for k, v in imgs.items()}
            out = {k: f.result() for k, f in futs.items()}
            self.focus_ruler_shot.emit(dict(metrics={k: v[0] for k, v in out.items()},
                                            images={k: v[1] for k, v in out.items()}, errors=r["errors"]))
        except Exception as e:  # noqa: BLE001
            self.focus_ruler_shot.emit(dict(error=str(e).splitlines()[0] if str(e) else repr(e)))
        finally:
            self.lock.release()

    @QtCore.Slot(object)
    def analyze(self, job):
        try:
            images, meta = job.get("images"), job.get("meta")
            want = set(job["order"]) if job.get("scope") else None
            if images is None:
                images, meta = load_capture(job["folder"], names=want, pool=self.pool)
            images = {k: v for k, v in images.items() if v is not None and (want is None or k in want)}
            if not images:
                raise RuntimeError("資料夾裡沒有影像")
            meta = meta or {}
            res = ra.analyze_rig(images, job["order"], speed_mm_s=job["speed"] or None,
                                 line_rates=meta.get("line_rate_hz"),
                                 trig_offsets_s=meta.get("trigger_offset_s"),
                                 unit_override_mm=job["unit"], ref=job["ref"],
                                 first_numbers=job["first_numbers"],
                                 position_scale=job.get("position_scale", "metric"),
                                 flip_v=job.get("flip_v", False))
            overlays = {}
            for nm, img in images.items():
                c = res["cams"][nm]
                ov = ra.overlay(img[::-1] if job.get("flip_v") else img, c, scale=8)
                if c.band != (0, 0):        # 只顯示尺附近
                    y0 = max(0, c.band[0] // 8 - 40)
                    y1 = min(ov.shape[0], c.band[1] // 8 + 40)
                    ov = ov[y0:y1]
                overlays[nm] = ov
            report = ra.result_to_dict(res)
            report.update(settings=dict(speed_mm_s=job["speed"], unit_override_mm=job["unit"],
                                        first_numbers=job["first_numbers"],
                                 position_scale=job.get("position_scale", "metric")), capture=meta)
            folder = job.get("folder")
            if folder:
                fn = f"analysis_{job['scope']}.json" if job.get("scope") else "analysis.json"
                with open(os.path.join(folder, fn), "w", encoding="utf-8") as f:
                    json.dump(report, f, ensure_ascii=False, indent=1, default=float)
            self.analysis_done.emit(dict(res=res, overlays=overlays, folder=folder, meta=meta))
        except Exception as e:  # noqa: BLE001
            import traceback
            traceback.print_exc()
            self.analysis_failed.emit(str(e).splitlines()[0] if str(e) else repr(e))


# ================================================================ 介面元件
class ImageTile(QtWidgets.QFrame):
    def __init__(self, name, compact=False):
        super().__init__()
        self.setObjectName("tile")
        lay = QtWidgets.QVBoxLayout(self)
        lay.setContentsMargins(*((5, 3, 5, 3) if compact else (8, 6, 8, 6)))
        lay.setSpacing(2 if compact else 6)
        self.compact = compact
        self.title = QtWidgets.QLabel(name)
        self.title.setObjectName("tileTitle")
        self.img = QtWidgets.QLabel("（尚未取像）")
        self.img.setAlignment(QtCore.Qt.AlignCenter)
        self.img.setMinimumSize(*((90, 40) if compact else (200, 100)))
        self.img.setSizePolicy(QtWidgets.QSizePolicy.Expanding, QtWidgets.QSizePolicy.Expanding)
        self.status = QtWidgets.QLabel("")
        self.status.setWordWrap(True)
        lay.addWidget(self.title)
        lay.addWidget(self.img, 1)
        lay.addWidget(self.status)
        self._pix = None

    def set_pixmap(self, pix, text, ok=True):
        self._pix = pix
        if pix is None:
            self.img.setPixmap(QtGui.QPixmap())
            self.img.setText("取像失敗" if not ok else "")
        self._rescale()
        self.status.setText(text)
        self.setToolTip(f"{self.title.text()}\n{text}")
        small = " font-size: 11px;" if self.compact else ""
        self.status.setStyleSheet(("color: #1E7A50;" if ok else "color: #C0202C; font-weight: bold;") + small)
        theme.set_flag(self, "bad", not ok)

    def _rescale(self):
        if self._pix is not None:
            self.img.setPixmap(self._pix.scaled(self.img.size(), QtCore.Qt.KeepAspectRatio,
                                                QtCore.Qt.SmoothTransformation))

    def resizeEvent(self, e):
        super().resizeEvent(e)
        self._rescale()


def fmt(v, nd=3, sign=False):
    if v is None or (isinstance(v, float) and math.isnan(v)):
        return "—"
    return f"{v:+.{nd}f}" if sign else f"{v:.{nd}f}"


def write_report_pdf(path, blocks, title, info=""):
    """把一串 QWidget（摘要、圖表、表格）排進 A4 橫向 PDF。

    - 每頁上下各留 14 mm 白邊，頁首（標題＋資訊）與頁尾（頁碼）都在白邊內側，內容不會貼邊或被切。
    - 區塊等比縮放到內容寬度；放不下就換頁，一個區塊不會被拆到兩頁（比整頁還高時縮小到剛好一頁）。
    - 用 QWidget.render 畫進 PDF，文字和線條都是向量，放大不會糊。
    """
    from PySide6.QtGui import QPageLayout, QPageSize, QPdfWriter
    wr = QPdfWriter(path)
    wr.setResolution(300)
    wr.setTitle(title)
    wr.setCreator("多模組一鍵取像")
    wr.setPageLayout(QPageLayout(QPageSize(QPageSize.A4), QPageLayout.Landscape,
                                 QtCore.QMarginsF(12, 14, 12, 14), QPageLayout.Millimeter))
    mm = wr.resolution() / 25.4
    W, H = wr.width(), wr.height()                    # 扣掉頁邊後可畫的範圍（裝置像素）
    head_h, foot_h, gap = 11 * mm, 7 * mm, 4 * mm
    top, bottom = head_h, H - foot_h
    p = QtGui.QPainter(wr)
    pages = [0]

    def deco():
        p.save()
        f = QtGui.QFont(p.font()); f.setPointSizeF(11); f.setBold(True); p.setFont(f)
        p.setPen(QtGui.QColor("#1d2430"))
        p.drawText(QtCore.QRectF(0, 0, W, head_h * 0.6), QtCore.Qt.AlignLeft | QtCore.Qt.AlignVCenter, title)
        f.setPointSizeF(8); f.setBold(False); p.setFont(f)
        p.setPen(QtGui.QColor("#6b7380"))
        p.drawText(QtCore.QRectF(0, 0, W, head_h * 0.6), QtCore.Qt.AlignRight | QtCore.Qt.AlignVCenter, info)
        p.setPen(QtGui.QPen(QtGui.QColor("#cfd4da"), 0.25 * mm))
        p.drawLine(QtCore.QPointF(0, head_h * 0.75), QtCore.QPointF(W, head_h * 0.75))
        p.drawLine(QtCore.QPointF(0, bottom + foot_h * 0.3), QtCore.QPointF(W, bottom + foot_h * 0.3))
        p.setPen(QtGui.QColor("#6b7380"))
        p.drawText(QtCore.QRectF(0, bottom + foot_h * 0.3, W, foot_h * 0.7), QtCore.Qt.AlignRight | QtCore.Qt.AlignVCenter,
                   f"第 {pages[0] + 1} 頁")
        p.restore()

    def full_table(t):
        """表格在畫面上可能比視窗寬（有捲軸）；印 PDF 時暫時撐開到全部欄位、拿掉捲軸。回傳還原用的函式。"""
        old = (t.minimumSize(), t.maximumSize(), t.horizontalScrollBarPolicy(), t.verticalScrollBarPolicy())
        t.setHorizontalScrollBarPolicy(QtCore.Qt.ScrollBarAlwaysOff)
        t.setVerticalScrollBarPolicy(QtCore.Qt.ScrollBarAlwaysOff)
        fw = 2 * t.frameWidth()
        wd = fw + (t.verticalHeader().width() if t.verticalHeader().isVisible() else 0) \
            + sum(t.columnWidth(c) for c in range(t.columnCount()) if not t.isColumnHidden(c))
        ht = fw + (t.horizontalHeader().height() if t.horizontalHeader().isVisible() else 0) \
            + sum(t.rowHeight(r_) for r_ in range(t.rowCount()) if not t.isRowHidden(r_))
        t.setFixedSize(wd, ht)

        def restore():
            t.setMinimumSize(old[0]); t.setMaximumSize(old[1])
            t.setHorizontalScrollBarPolicy(old[2]); t.setVerticalScrollBarPolicy(old[3])
        return restore

    # 畫面是深色主題；PDF 要白底列印：圖表切白底配色，其他區塊（摘要、表格）暫時套白底樣式，印完還原
    charts.set_dark(False)
    deco()
    y = top
    try:
        for w_ in blocks:
            restore = full_table(w_) if isinstance(w_, QtWidgets.QTableView) else None
            old_ss = None
            if not isinstance(w_, charts.Chart):
                old_ss = w_.styleSheet()
                w_.setStyleSheet(theme.PRINT_QSS)
                w_.ensurePolished()
            try:
                y = _pdf_block(p, wr, w_, y, W, top, bottom, gap, pages, deco)
            finally:
                if restore:
                    restore()
                if old_ss is not None:
                    w_.setStyleSheet(old_ss)
    finally:
        charts.set_dark(True)
    p.end()


def _pdf_block(p, wr, w_, y, W, top, bottom, gap, pages, deco):
    """把一個區塊畫到 PDF 的 y 位置（放不下就換頁），回傳下一個區塊的 y。"""
    sz = w_.size()
    if sz.width() < 2 or sz.height() < 2:
        return y
    s = W / sz.width()
    h = sz.height() * s
    if h > bottom - top:                          # 比一整頁還高：縮小到剛好一頁
        s = (bottom - top) / sz.height()
        h = bottom - top
    if y > top and y + h > bottom:                # 放不下 → 換頁
        wr.newPage()
        pages[0] += 1
        deco()
        y = top
    p.save()
    p.translate((W - sz.width() * s) / 2, y)
    p.scale(s, s)
    w_.render(p, QtCore.QPoint(0, 0), QtGui.QRegion(), QtWidgets.QWidget.DrawChildren)
    p.restore()
    return y + h + gap


def nan(v):
    return v is None or (isinstance(v, float) and math.isnan(v))


SEAM_BLUR_NOTE = ("接縫的清晰度說明：相鄰兩支在重疊區拍到同一段尺，可直接比誰比較清楚。"
                  "其中一支低 10% 以上時，再看「對焦分數（尺刻線）」：\n"
                  "・尺刻線分數也偏低 → 標「⚠ X 失焦」，請重新調焦。\n"
                  "・尺刻線分數正常 → 只標「X 清晰度略低 N%」（灰字），通常是鄰居特別清楚或鏡頭個體差，不用處理。\n"
                  "・沒有尺刻線分數可確認 → 標「⚠ X 可能失焦」，請用「對焦」分頁的掃尺模式確認。\n"
                  "對焦好不好以尺刻線分數為準。")


def seam_blur(pr, fl):
    """接縫重疊區清晰度差（≥10%）要和尺刻線對焦分數一起看，回傳 (文字, 是否警示) 或 (\"\", False)。
    fl＝AnalysisTab._focus_flags() 的結果。"""
    cam = pr.get("blurry") if pr else None
    if not cam:
        return "", False
    sh = pr.get("sharp") or {}
    try:
        lo, hi = sorted(sh.values())[:2]
        pct = f" {(hi - lo) / hi * 100:.0f}%"
    except (ValueError, TypeError, ZeroDivisionError):
        pct = ""
    d = (fl or {}).get(cam)
    if d is None:
        return f"⚠ {cam} 可能失焦（無尺刻線分數可確認）", True
    if d["low"] or d["side"]:
        return f"⚠ {cam} 失焦（尺刻線分數也偏低）", True
    return f"{cam} 清晰度略低{pct}（尺刻線正常）", False


def seam_txt(pr, fl=None):
    """數據表「接縫比對」欄：影像比對相關係數，以及和刻度數字的差。"""
    if not pr:
        return "—"
    if not nan(pr.get("ov_img_mm", float("nan"))):
        t = f"{'粗比對' if pr.get('coarse_match') else '影像'}（相關 {pr['ncc']:.2f}）"
        bt, _ = seam_blur(pr, fl)
        if bt:
            t += "，" + bt.replace("⚠ ", "")
        if pr.get("y_scale_comp"):
            t += f"，Y 比例差 {pr['y_scale'] * 100:+.1f}% 已補償"
        if not nan(pr.get("ov_num_mm", float("nan"))):
            t += f"，數字差 {pr['ov_img_mm'] - pr['ov_num_mm']:+.3f} mm"
        return t
    if pr.get("ov_src") == "刻度數字":
        return f"數字（影像比對失敗，相關 {pr.get('ncc', float('nan')):.2f}）"
    return f"失敗（相關 {pr.get('ncc', float('nan')):.2f}）" if not nan(pr.get("ncc", float("nan"))) else "—"


class AnalysisTab(QtWidgets.QWidget):
    """尺規分析：設定 → 圖表（調整示意圖、高低差、排列俯視圖、前後落差、接縫、解析度）→ 數據表 → 標註圖。"""
    request = QtCore.Signal(object)

    COLS = ["相機", "X 解析度\nµm/px", "Y 解析度\nµm/行", "視野\nmm", "傾斜角\n°", "左→右高低差\npx",
            "高低差\nµm", "方向", "相對基準\n°", "相對基準\npx", "判定", "調整建議",
            "前後落差\nmm", "前後落差\n行", "左緣位置\nmm", "與下一支\n重疊(+)/間隙(−) mm", "Pitch\nmm",
            "接縫比對", "擬合品質", "備註"]

    def __init__(self, settings, names):
        super().__init__()
        self.settings = settings
        self.names = names
        self.last_folder = None
        self.last_capture = None
        self.overlays = {}
        self.out = None
        S = settings

        def spin(lo, hi, dec, val, suffix="", step=None):
            w = QtWidgets.QDoubleSpinBox()
            w.setRange(lo, hi); w.setDecimals(dec); w.setValue(float(val))
            if suffix:
                w.setSuffix(suffix)
            if step:
                w.setSingleStep(step)
            return w

        # ---------- 設定
        self.speed = spin(0, 100000, 3, S.value("speed", DEFAULT_SPEED), " mm/s")
        self.accel = spin(0, 1000000, 1, S.value("accel", DEFAULT_ACCEL), " mm/s²")
        self.accel.setSpecialValueText("未設定")
        self.speed.setSpecialValueText("未設定（Y 以方形像素估算）")
        self.unit = QtWidgets.QComboBox()
        self.unit.addItems(["自動判斷", "10 mm（公制，數字 = 公分）", "25.4 mm（英制，數字 = 英吋）"])
        self.unit.setCurrentIndex(int(S.value("unit_idx", 0)))
        self.flip = QtWidgets.QComboBox()
        self.flip.addItems(["原始影像（不轉）", "上下鏡射（掃描方向相反）"])
        self.flip.setCurrentIndex(int(S.value("flip_v", 0)))
        self.tol = spin(0, 1000, 2, S.value("tol_px", 2), " px", 0.5)
        self.judge = QtWidgets.QComboBox()
        self.judge.addItems(["相對水平（基準調平後）", "相對基準（目前狀態）"])
        self.judge.setCurrentIndex(int(S.value("judge", 0)))
        self.min_ov = spin(0, 100, 2, S.value("min_ov", 0), " mm", 0.5)
        self.min_ov.setSpecialValueText("0（只需 > 0）")
        self.exag = QtWidgets.QComboBox()
        self.exag.addItems(["10", "20", "50", "100", "200", "500"])
        self.exag.setCurrentText(str(S.value("exag", "10")))
        saved_order = [x.strip() for x in (S.value("order", DEFAULT_ORDER) or "").split(",") if x.strip()]
        self.auto_note = ""
        if set(saved_order) != set(names):
            # 換了一組相機（名稱不同）：依名稱自動排列，基準選 _4
            new_order = auto_order(names)
            self.auto_note = (f"相機名稱和上次不同（上次：{','.join(saved_order) or '無'}），已自動排列為 "
                              f"{','.join(new_order)}，基準 {auto_ref(names)}；排列不對請直接修改。")
            saved_order = new_order
            S.setValue("order", ",".join(new_order))
            S.setValue("ref", auto_ref(names))
        self.order = QtWidgets.QLineEdit(",".join(saved_order))
        self.order.setToolTip("沿著尺由小數字到大數字（畫面由左到右）的相機順序，用逗號分隔")
        self.ref = QtWidgets.QComboBox()
        self.ref.addItems(names)
        r = S.value("ref", DEFAULT_REF)
        self.ref.setCurrentText(r if r in names else auto_ref(names))
        # 分析範圍：全線（所有模組，含跨模組接縫，基準 C1）或單一模組（基準該模組 _4）
        self.mods = modules.modules(names)
        self.scope = QtWidgets.QComboBox()
        self.scope.addItem(modules.scope_label(names), None)
        for m_ in self.mods:
            self.scope.addItem(modules.scope_label(names, m_), m_)
        self.scope.setToolTip("全線：所有相機一起分析，含跨模組接縫（例如 M3_1–C1、C1–M4_6），基準用中間的 C1。\n"
                              "單一模組：只分析該模組 6 支，基準用該模組的 _4（和實驗室一次一個模組時相同）。")
        self.scope.currentIndexChanged.connect(self._scope_changed)

        g = QtWidgets.QGridLayout()
        def add(row, col, label, w):
            box = QtWidgets.QVBoxLayout()
            lb = QtWidgets.QLabel(label); lb.setStyleSheet("color:#56636F; font-size:12px;")
            box.addWidget(lb); box.addWidget(w)
            g.addLayout(box, row, col)
        add(0, 0, "平台速度", self.speed)
        add(0, 1, "平台加減速", self.accel)
        add(0, 2, "尺的數字間距", self.unit)
        add(0, 3, "影像方向", self.flip)
        add(0, 4, "基準 CCD", self.ref)
        add(1, 0, "允收高低差（左→右）", self.tol)
        add(1, 1, "判定依據", self.judge)
        add(1, 2, "最小 Overlap 允收", self.min_ov)
        add(1, 3, "角度放大倍率（示意圖）", self.exag)
        if len(self.mods) > 1:
            add(1, 4, "分析範圍", self.scope)
        ob = QtWidgets.QHBoxLayout()
        ob.addWidget(QtWidgets.QLabel("相機排列（尺的數字由小到大＝畫面由左到右）："))
        ob.addWidget(self.order, 1)

        nums_box = QtWidgets.QGroupBox("選填：各相機標註圖上洋紅色線（N?）那條刻線的數字。重疊與 Pitch 會由相鄰影像自動比對算出；"
                                       "填了數字會另外換算成尺上的絕對位置，並和影像比對交叉驗證（0 = 不填）")
        nv = QtWidgets.QVBoxLayout(nums_box)
        nl = QtWidgets.QHBoxLayout()
        nv.addLayout(nl)
        self.pos_scale = QtWidgets.QComboBox()
        self.pos_scale.addItems(["公制數字（公分）", "英制數字（英吋）"])
        self.pos_scale.setCurrentIndex(int(S.value("pos_scale", 0)))
        nl.addWidget(QtWidgets.QLabel("數字種類：")); nl.addWidget(self.pos_scale); nl.addStretch(1)
        self.first_num = {}
        saved = json.loads(S.value("first_numbers", "{}") or "{}")
        ng = QtWidgets.QGridLayout()
        nv.addLayout(ng)
        per_row = 6 if len(self.mods) > 1 else 8       # 全線：一個模組一排
        r_ = c_ = 0
        prev_mod = None
        for nm in auto_order(names):
            mod = modules.module_of(nm)
            if len(self.mods) > 1 and prev_mod is not None and mod != prev_mod or c_ >= per_row:
                r_, c_ = r_ + 1, 0
            prev_mod = mod
            sb = QtWidgets.QSpinBox(); sb.setRange(0, 999); sb.setValue(int(saved.get(nm, 0)))
            ng.addWidget(QtWidgets.QLabel(nm), r_, 2 * c_, QtCore.Qt.AlignRight)
            ng.addWidget(sb, r_, 2 * c_ + 1)
            self.first_num[nm] = sb
            c_ += 1
        ng.setColumnStretch(2 * per_row, 1)

        btns = QtWidgets.QHBoxLayout()
        self.btn_last = QtWidgets.QPushButton("分析最近一次取像")
        self.btn_folder = QtWidgets.QPushButton("開啟資料夾分析…")
        self.btn_prev = QtWidgets.QPushButton("把本次存為「前次」")
        self.btn_clr_prev = QtWidgets.QPushButton("清除前次")
        self.btn_png = QtWidgets.QPushButton("存成報告 PDF")
        self.auto = QtWidgets.QCheckBox("取像後自動分析")
        self.auto.setChecked(S.value("auto", "true") == "true")
        for b_ in (self.btn_prev, self.btn_png):
            b_.setEnabled(False)
        self.btn_last.clicked.connect(self.analyze_last)
        self.btn_folder.clicked.connect(self.analyze_folder)
        self.btn_prev.clicked.connect(self.save_prev)
        self.btn_clr_prev.clicked.connect(self.clear_prev)
        self.btn_png.clicked.connect(self.save_pdf)
        theme.role(self.btn_last, "primary")
        theme.role(self.btn_clr_prev, "subtle")
        for b_ in (self.btn_last, self.btn_folder, self.btn_prev, self.btn_clr_prev, self.btn_png):
            btns.addWidget(b_)
        btns.addWidget(self.auto); btns.addStretch(1)

        self.summary = QtWidgets.QLabel("尚未分析。讓尺完整通過所有相機拍一次，再按「分析最近一次取像」。"
                                        + (f"<br><span style='color:#8F5D00'>⚠ {self.auto_note}</span>" if self.auto_note else ""))
        self.summary.setWordWrap(True)
        self.summary.setTextInteractionFlags(QtCore.Qt.TextSelectableByMouse)
        self.summary.setObjectName("summary")

        # ---------- 圖表
        import charts
        self.ch_layout = charts.LayoutChart()
        self.ch_level = charts.BarChart(300)
        self.ch_rig = charts.RigChart()
        self.ch_off = charts.BarChart(280)
        self.ch_seam = charts.BarChart(280)
        self.ch_res = charts.BarChart(260)
        self.ch_focus = charts.BarChart(280)
        self.ch_focus.title = "對焦分數（尺刻線）"
        self.ch_level.title = "左→右高低差比較"
        self.ch_off.title = "相機間前後落差"
        self.ch_seam.title = "接縫重疊量（Overlap）"
        self.ch_res.title = "各相機解析度"

        # ---------- 數據表
        self.table = QtWidgets.QTableWidget(0, len(self.COLS))
        self.table.setHorizontalHeaderLabels(self.COLS)
        hi = self.table.horizontalHeaderItem(self.COLS.index("接縫比對"))
        if hi is not None:
            hi.setToolTip(SEAM_BLUR_NOTE)
        self.table.verticalHeader().setVisible(False)
        self.table.setEditTriggers(QtWidgets.QAbstractItemView.NoEditTriggers)
        self.table.setSelectionBehavior(QtWidgets.QAbstractItemView.SelectRows)
        self.table.horizontalHeader().setSectionResizeMode(QtWidgets.QHeaderView.ResizeToContents)
        self.table.setMinimumHeight(240)
        self.table.itemSelectionChanged.connect(self._show_selected_overlay)

        # ---------- 標註圖
        ov_box = QtWidgets.QGroupBox("各相機標註圖（紅線＝擬合的水平刻線，淺藍＝左端水平參考，綠點＝尺邊緣，"
                                     "黃短線＝最小刻度，洋紅 N?＝請把這條線的數字填到上方）")
        ol = QtWidgets.QVBoxLayout(ov_box)
        top = QtWidgets.QHBoxLayout()
        self.ov_sel = QtWidgets.QComboBox(); self.ov_sel.addItems(names)
        self.ov_sel.currentTextChanged.connect(self._show_overlay)
        top.addWidget(QtWidgets.QLabel("相機：")); top.addWidget(self.ov_sel); top.addStretch(1)
        ol.addLayout(top)
        self.ov_label = QtWidgets.QLabel()
        self.ov_label.setAlignment(QtCore.Qt.AlignCenter)
        self.ov_label.setMinimumHeight(300)
        ol.addWidget(self.ov_label, 1)

        # ---------- 組合（整頁可捲動）
        content = QtWidgets.QWidget()
        cl = QtWidgets.QVBoxLayout(content)
        cl.addLayout(g); cl.addLayout(ob); cl.addWidget(nums_box); cl.addLayout(btns)
        self.report = QtWidgets.QWidget()          # 報告圖範圍：摘要 + 圖表 + 數據表
        rl = QtWidgets.QVBoxLayout(self.report)
        rl.setContentsMargins(0, 0, 0, 0)
        blocks = self.report_blocks()
        rl.addWidget(blocks[0])                    # 摘要：跟視窗同寬
        # 圖表＋數據表放在可左右捲動的區域：全線 37 支時圖表比視窗寬，只捲這一區，上方設定與摘要不被撐寬
        self.chart_inner = QtWidgets.QWidget()
        il = QtWidgets.QVBoxLayout(self.chart_inner)
        il.setContentsMargins(0, 0, 0, 0)
        for w_ in blocks[1:]:
            il.addWidget(w_)
        self.chart_scroll = QtWidgets.QScrollArea()
        self.chart_scroll.setWidgetResizable(True)
        self.chart_scroll.setFrameShape(QtWidgets.QFrame.NoFrame)
        self.chart_scroll.setVerticalScrollBarPolicy(QtCore.Qt.ScrollBarAlwaysOff)
        self.chart_scroll.setWidget(self.chart_inner)
        rl.addWidget(self.chart_scroll)
        self._fit_charts()
        cl.addWidget(self.report)
        cl.addWidget(ov_box)
        scroll = QtWidgets.QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setWidget(content)
        lay = QtWidgets.QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.addWidget(scroll)

        # 改判定類設定時直接重畫，不必重新分析
        for w_ in (self.tol, self.min_ov):
            w_.valueChanged.connect(self.redraw)
        for w_ in (self.judge, self.exag):
            w_.currentIndexChanged.connect(self.redraw)
        self.ref.currentIndexChanged.connect(self._ref_changed)

    # ---------------------------------------------------------------- 設定
    def _save_settings(self):
        s = self.settings
        s.setValue("speed", self.speed.value())
        s.setValue("accel", self.accel.value())
        s.setValue("unit_idx", self.unit.currentIndex())
        if self.scope.currentData() is None:       # 單一模組範圍是暫時的，不記成下次開啟的排列
            s.setValue("order", self.order.text())
            s.setValue("ref", self.ref.currentText())
        s.setValue("auto", "true" if self.auto.isChecked() else "false")
        s.setValue("first_numbers", json.dumps({k: v.value() for k, v in self.first_num.items()}))
        s.setValue("pos_scale", self.pos_scale.currentIndex())
        s.setValue("flip_v", self.flip.currentIndex())
        s.setValue("tol_px", self.tol.value())
        s.setValue("judge", self.judge.currentIndex())
        s.setValue("min_ov", self.min_ov.value())
        s.setValue("exag", self.exag.currentText())

    def job(self, folder=None, images=None, meta=None):
        self._save_settings()
        unit = {0: None, 1: 10.0, 2: 25.4}[self.unit.currentIndex()]
        return dict(folder=folder, images=images, meta=meta, speed=self.speed.value(), unit=unit,
                    scope=self.scope.currentData(),
                    order=[x.strip() for x in self.order.text().split(",") if x.strip()],
                    ref=self.ref.currentText(), flip_v=self.flip.currentIndex() == 1,
                    first_numbers={k: v.value() for k, v in self.first_num.items() if v.value() > 0},
                    position_scale="inch" if self.pos_scale.currentIndex() == 1 else "metric")

    def set_capture(self, folder, images, meta):
        self.last_capture = dict(folder=folder, images=images, meta=meta)

    def analyze_last(self):
        if not self.last_capture:
            if self.last_folder:
                self._start(self.job(folder=self.last_folder))
                return
            QtWidgets.QMessageBox.information(self, "分析", "這次開程式後還沒取像；可以用「開啟資料夾分析…」選以前的取像。")
            return
        self._start(self.job(**self.last_capture))

    def analyze_folder(self):
        d = QtWidgets.QFileDialog.getExistingDirectory(self, "選擇一次取像的資料夾", self.last_folder or DEFAULT_OUT)
        if d:
            self.last_capture = None
            self._start(self.job(folder=d))

    def _fit_charts(self):
        """圖表捲動區的高度＝裡面所有圖表＋表格的高度（只左右捲，上下跟整頁一起捲）。"""
        self.chart_inner.adjustSize()
        h = self.chart_inner.sizeHint().height()
        sb = self.chart_scroll.horizontalScrollBar()
        need_sb = self.chart_inner.minimumSizeHint().width() > self.chart_scroll.viewport().width()
        self.chart_scroll.setFixedHeight(h + (sb.sizeHint().height() if need_sb else 0))

    def _scope_changed(self):
        """分析範圍改了 → 相機排列與基準跟著換（全線基準 C1、單一模組基準 _4）；按「分析」才重新分析。"""
        mod = self.scope.currentData()
        subset = self.names if mod is None else modules.members(self.names, mod)
        self.order.setText(",".join(auto_order(subset)))
        self.ref.setCurrentText(auto_ref(subset))

    def _ref_changed(self):
        # 基準改變會影響前後落差（以基準為 0），需要重新分析
        if self.out is not None:
            self.analyze_last()

    def _start(self, job):
        self.btn_last.setEnabled(False); self.btn_folder.setEnabled(False)
        self.summary.setText("分析中…")
        self.request.emit(job)

    def failed(self, msg):
        self.btn_last.setEnabled(True); self.btn_folder.setEnabled(True)
        self.summary.setText(f"<span style='color:#C0202C'><b>分析失敗：{msg}</b></span>")

    # ---------------------------------------------------------------- 前次
    def _prev(self):
        try:
            return json.loads(self.settings.value("prev_levels", "") or "null")
        except ValueError:
            return None

    def save_prev(self):
        if not self.out:
            return
        rows = self._rows()
        v = {r["name"]: r["jv"] for r in rows if not nan(r["jv"])}
        when = datetime.datetime.now().strftime("%m/%d %H:%M")
        self.settings.setValue("prev_levels", json.dumps(dict(mode=self.judge.currentIndex(), when=when, v=v)))
        self.redraw()

    def clear_prev(self):
        self.settings.remove("prev_levels")
        self.redraw()

    def save_pdf(self):
        """報告存成 PDF（A4 橫向、向量）：摘要、各圖表、數據表依序排版，區塊不會被切到兩頁；
        每頁上下留白，頁首標題／資料夾、頁尾頁碼。"""
        if not self.out:
            return
        folder = self.out.get("folder") or DEFAULT_OUT
        path = os.path.join(folder, "analysis_report.pdf")
        try:
            write_report_pdf(path, [w_ for w_ in self.report_blocks() if w_.isVisibleTo(self.report)],
                             title="多模組水平度分析報告",
                             info=f"資料夾：{folder}　　輸出：{datetime.datetime.now():%Y-%m-%d %H:%M}")
        except Exception as e:  # noqa: BLE001
            self.summary.setText(self.summary.text() + f"<br><span style='color:#C0202C'><b>報告 PDF 存檔失敗：{e}</b></span>")
            return
        self.summary.setText(self.summary.text() + f"<br><b>報告 PDF 已存：</b>{path}")

    # 尺刻線對焦的判定：比最清楚那支低 FOCUS_LOW 分以上＝比較糊；左右差 FOCUS_LR 分以上＝一邊糊
    FOCUS_LOW, FOCUS_LR = 15, 20

    def _focus_flags(self, rows):
        fs = {r["name"]: r["c"].focus for r in rows if r["c"].focus and not nan(r["c"].focus.get("overall", float("nan")))}
        best = max((f["overall"] for f in fs.values()), default=float("nan"))
        out = {}
        for nm, f in fs.items():
            low = best - f["overall"] >= self.FOCUS_LOW
            l_, r_ = f.get("left", float("nan")), f.get("right", float("nan"))
            side = "" if nan(l_) or nan(r_) or abs(l_ - r_) < self.FOCUS_LR else ("右" if r_ < l_ else "左")
            out[nm] = dict(f=f, low=low, side=side, best=best)
        return out

    def _draw_focus(self, rows):
        fl = self._focus_flags(rows)
        if not fl:
            self.ch_focus.title = "對焦分數（尺刻線）"
            self.ch_focus.empty = "畫面中找不到尺的刻線，無法評對焦"
            self.ch_focus.has_data = False
            self.ch_focus.update()
            return
        items = []
        for r in rows:
            d = fl.get(r["name"])
            if d is None:
                items.append(dict(name=r["name"], value=float("nan"), color=charts.BAR, sub="找不到刻線"))
                continue
            f = d["f"]
            sub = f"左 {fmt(f.get('left'), 0, False)}｜右 {fmt(f.get('right'), 0, False)}"
            if d["side"]:
                sub += f"｜⚠ {d['side']}邊失焦"
            elif d["low"]:
                sub += "｜⚠ 需調整"
            col = charts.NG if (d["low"] or d["side"]) else charts.OK
            items.append(dict(name=r["name"], value=f["overall"], color=col, label=f"{f['overall']:.0f}", sub=sub))
        best = next(iter(fl.values()))["best"]
        self.ch_focus.set_data(
            f"對焦分數（尺刻線的邊緣寬度換算，0–100，越高越清楚；紅色＝比最清楚的低 {self.FOCUS_LOW} 分以上，"
            f"或左右差 {self.FOCUS_LR} 分以上）",
            items, "對焦分數", nd=0, hline=(best, f"最清楚 {best:.0f}", "#4f8ef7"))

    def report_blocks(self):
        return [self.summary, self.ch_layout, self.ch_level, self.ch_rig, self.ch_off, self.ch_seam,
                self.ch_res, self.ch_focus, self.table]

    # ---------------------------------------------------------------- 計算判定用的列
    def _rows(self):
        res = self.out["res"]
        cams, offs = res["cams"], res["offsets"]
        order = res["order"]
        ref = res["ref"]
        rel = self.judge.currentIndex() == 1
        tol = self.tol.value()
        cr = cams.get(ref)
        speed_set = self.speed.value() > 0
        rows = []
        for nm in order:
            c, o = cams[nm], offs[nm]
            ymm = c.mm_per_line if not nan(c.mm_per_line) else c.mm_per_px     # 每行多少 mm
            dpx = c.level_dpx
            deg = c.tilt_deg
            rdeg = (deg - cr.tilt_deg) if cr is not None and not nan(deg) and not nan(cr.tilt_deg) else float("nan")
            rpx = (dpx - cr.level_dpx) if cr is not None and not nan(dpx) and not nan(cr.level_dpx) else float("nan")
            is_ref = nm == ref
            jv = (0.0 if is_ref else rpx) if rel else dpx
            jdeg = (0.0 if is_ref else rdeg) if rel else deg
            jum = jv * ymm * 1000 if not nan(jv) and not nan(ymm) else float("nan")
            ok = (not nan(jv)) and abs(jv) <= tol
            if nan(jv):
                advice = "—"
            elif abs(jv) < 0.05:
                advice = "已水平"
            elif jv < 0:
                advice = f"右側下移 {-jv:.2f} px（約 {-jum:.0f} µm），或順時針轉 {abs(jdeg):.4f}°"
            else:
                advice = f"右側上移 {jv:.2f} px（約 {jum:.0f} µm），或逆時針轉 {abs(jdeg):.4f}°"
            rows.append(dict(name=nm, c=c, o=o, ymm=ymm, dpx=dpx, deg=deg, rdeg=rdeg, rpx=rpx, is_ref=is_ref,
                             jv=jv, jdeg=jdeg, jum=jum, ok=ok, advice=advice, speed_set=speed_set))
        return rows

    # ---------------------------------------------------------------- 顯示結果
    def show_result(self, out):
        self.btn_last.setEnabled(True); self.btn_folder.setEnabled(True)
        self.btn_prev.setEnabled(True); self.btn_png.setEnabled(True)
        self.out = out
        self.last_folder = out["folder"] or self.last_folder
        self.overlays = out["overlays"]
        self.redraw()
        self._show_overlay(self.ov_sel.currentText())

    def redraw(self):
        if not self.out:
            return
        self._save_settings()
        import charts
        res, meta = self.out["res"], self.out["meta"] or {}
        rows = self._rows()
        cams, pairs = res["cams"], {p["a"]: p for p in res["pairs"]}
        tol, rel = self.tol.value(), self.judge.currentIndex() == 1
        # 相機多（全線 37 支）時圖表加寬、整頁可左右捲動，每支至少約 90 px 才看得清楚
        wide = len(rows) * 90 if len(rows) > 12 else 0
        for ch in (self.ch_layout, self.ch_level, self.ch_rig, self.ch_off, self.ch_seam, self.ch_res, self.ch_focus):
            ch.setMinimumWidth(wide)
        QtCore.QTimer.singleShot(0, self._fit_charts)
        speed_set = self.speed.value() > 0
        min_ov = self.min_ov.value()
        ref = res["ref"]

        # ---- 調整示意圖
        self.ch_layout.set_data([dict(name=r["name"], deg=r["jdeg"], jv=r["jv"], jum=r["jum"], is_ref=r["is_ref"])
                                 for r in rows], tol, int(self.exag.currentText()), rel, ref)
        # ---- 高低差長條圖（可比前次）
        prev = self._prev()
        pv = prev["v"] if prev and prev.get("mode") == self.judge.currentIndex() else None
        self.ch_level.set_data(
            f"左→右高低差比較（{'相對 ' + ref if rel else '相對水平'}；綠帶＝允收 ±{tol:g} px）",
            [dict(name=r["name"] + ("（基準）" if r["is_ref"] and rel else ""), value=r["jv"],
                  color=charts.sev_color(r["jv"], tol, r["is_ref"], rel),
                  label=f"{fmt(r['jv'], 2, True)} px", sub=f"{fmt(r['jdeg'], 4, True)}°") for r in rows],
            "左→右高低差 (px)", nd=2, band=tol, prev={(k + ("（基準）" if k == ref and rel else "")): v
                                                    for k, v in (pv or {}).items()} if pv else None,
            prev_label=prev["when"] if pv else "",
            legend="灰色＝前次、彩色＝本次（顏色＝判定）" if pv else "提示：按「把本次存為前次」，調整後再分析即可並列比較")
        # ---- 相機排列俯視圖
        positioned = all(not nan(r["c"].left_mm) for r in rows)
        pos_src = res.get("pos_src", "")
        off_unit = "mm" if speed_set else "行"
        rig = []
        x = 0.0
        for r in rows:
            c = r["c"]
            fov = c.fov_mm if not nan(c.fov_mm) else 66.0
            left = c.left_mm if positioned else x
            x += fov * 1.08
            off = r["o"]["mm"] if speed_set else r["o"]["corr_lines"]
            rig.append(dict(name=r["name"], left=left, fov=fov, off=off, deg=r["deg"], jv=r["jv"], is_ref=r["is_ref"]))
        self.ch_rig.set_data(rig, off_unit, positioned, int(self.exag.currentText()), tol, pos_src)
        # ---- 前後落差
        offs = [(r["o"]["mm"] if speed_set else r["o"]["corr_lines"]) for r in rows]
        self.ch_off.set_data(
            f"相機間前後落差（對 {ref}，已扣觸發時間差；+＝比基準晚看到＝下游）" + ("" if speed_set else "：未設平台速度，單位為行"),
            [dict(name=r["name"] + ("（基準）" if r["is_ref"] else ""), value=v,
                  color=charts.REF if r["is_ref"] else charts.BAR,
                  label=(f"{fmt(v, 3, True)}" if speed_set else f"{fmt(v, 1, True)}"),
                  sub=r["o"].get("src", "")) for r, v in zip(rows, offs)],
            "前後落差 (mm)" if speed_set else "前後落差 (行)", nd=3 if speed_set else 1)
        # ---- 接縫
        self._fl = self._focus_flags(rows)
        seam_items = []
        for a, b in zip(res["order"], res["order"][1:]):
            pr = pairs.get(a, {})
            g_ = pr.get("gap_mm", float("nan"))
            ov = -g_ if not nan(g_) else float("nan")
            good = not nan(ov) and ov > 0 and ov >= min_ov - 1e-9
            sub = f"Pitch {fmt(pr.get('pitch_mm'), 2, False)} mm" if not nan(pr.get("pitch_mm", float('nan'))) else ""
            if not nan(pr.get("ov_img_mm", float("nan"))) and not nan(pr.get("ov_num_mm", float("nan"))):
                sub += f"｜數字驗證差 {pr['ov_img_mm'] - pr['ov_num_mm']:+.3f}"
            if pr.get("coarse_match") and not nan(ov):
                sub += "｜⚠ 粗比對"
            bt, _ = seam_blur(pr, self._fl)
            if bt and not nan(ov):
                sub += "｜" + bt
            elif nan(ov):
                sub = f"比對失敗（相關 {pr.get('ncc', float('nan')):.2f}）"
                if pr.get("ruler_cut"):
                    sub = f"比對失敗：{'、'.join(pr['ruler_cut'])} 的尺被影像上/下緣切到，請重拍"
            seam_items.append(dict(name=f"{a}–{b}", value=ov,
                                   color=charts.BAR if good else charts.NG,
                                   label=fmt(ov, 2, False) if not nan(ov) else None, sub=sub))
        if any(not nan(it["value"]) for it in seam_items):
            vals = [it["value"] for it in seam_items if not nan(it["value"])]
            mn = min(vals)
            for it in seam_items:
                if it["value"] == mn and it["color"] is charts.BAR:
                    it["color"] = charts.WARN
            srcs = {pairs[a]["ov_src"] for a in res["order"][:-1] if pairs.get(a, {}).get("ov_src")}
            self.ch_seam.set_data(f"接縫重疊量（{'、'.join(sorted(srcs))}）：{len(vals)}/{len(seam_items)} 個接縫可量測，"
                                  f"{min(vals):.2f}~{max(vals):.2f} mm（橘色＝最小，紅色＝低於允收或間隙）",
                                  seam_items, "Overlap (mm)", nd=2,
                                  hline=(min_ov, f"允收下限 {min_ov:g} mm", "#ff7b72") if min_ov > 0 else None,
                                  legend=("小字「⚠ X 失焦」＝重疊區較糊且尺刻線分數也偏低；"
                                          "「清晰度略低」＝尺刻線正常，不用處理（滑鼠移到圖上看說明）"))
            self.ch_seam.setToolTip(SEAM_BLUR_NOTE)
        else:
            self.ch_seam.title = "接縫重疊量（Overlap）"
            self.ch_seam.empty = "相鄰影像比對失敗（尺要同時出現在相鄰兩支相機的接縫處）；也可以在上方填刻度數字改用數字計算"
            self.ch_seam.has_data = False
            self.ch_seam.update()
        # ---- 解析度
        ums = [r["c"].um_per_px for r in rows if not nan(r["c"].um_per_px)]
        mean_um = sum(ums) / len(ums) if ums else float("nan")
        self.ch_res.set_data(
            f"各相機 X 解析度（平均 {mean_um:.3f} µm/px，相機間差 {(max(ums) - min(ums)) / mean_um * 100:.2f}%）" if ums else "各相機解析度",
            [dict(name=r["name"], value=r["c"].um_per_px, color=charts.BAR, label=fmt(r["c"].um_per_px, 3),
                  sub=f"視野 {fmt(r['c'].fov_mm, 2)} mm") for r in rows],
            "µm/px", nd=3, hline=(mean_um, f"平均 {mean_um:.3f}", "#4f8ef7") if ums else None)
        # 解析度長條圖的 Y 軸從 0 開始看不出差異：改成以平均為中心
        if ums:
            self.ch_res.items = [dict(it, value=it["value"] - mean_um if not nan(it["value"]) else it["value"],
                                      label=fmt(it["value"], 3)) for it in self.ch_res.items]
            self.ch_res.hline = (0, f"平均 {mean_um:.3f} µm/px", "#4f8ef7")
            self.ch_res.ylabel = "與平均差 (µm/px)"
            self.ch_res.update()

        # ---- 對焦（尺刻線）
        self._draw_focus(rows)

        # ---- 數據表
        self.table.setRowCount(len(rows))
        for i, r in enumerate(rows):
            c, o, pr = r["c"], r["o"], pairs.get(r["name"], {})
            um_line = c.mm_per_line * 1000 if not nan(c.mm_per_line) else float("nan")
            g_ = pr.get("gap_mm", float("nan"))
            q = (f"良好（{c.level_src}，差 {c.level_spread_px:.2f} px）" if c.level_src.startswith("刻線")
                 and not nan(c.level_spread_px) and c.level_spread_px < 2 else (c.level_src or "—"))
            dirn = "—" if nan(r["dpx"]) else ("水平" if abs(r["dpx"]) < 0.05 else ("右側偏高" if r["dpx"] < 0 else "右側偏低"))
            vals = [r["name"] + ("（基準）" if r["is_ref"] else ""),
                    fmt(c.um_per_px, 3), fmt(um_line, 3) if speed_set else "—", fmt(c.fov_mm, 2),
                    fmt(r["deg"], 4, True), fmt(r["dpx"], 2, True), fmt(r["dpx"] * r["ymm"] * 1000, 1, True), dirn,
                    "0（基準）" if r["is_ref"] else fmt(r["rdeg"], 4, True), "0" if r["is_ref"] else fmt(r["rpx"], 2, True),
                    "OK" if r["ok"] else ("—" if nan(r["jv"]) else "需調整"), r["advice"],
                    fmt(o["mm"], 3, True), fmt(o["corr_lines"], 1, True), fmt(c.left_mm, 2),
                    fmt(-g_, 2, True) if not nan(g_) else "—", fmt(pr.get("pitch_mm"), 2), seam_txt(pr, self._fl), q,
                    (c.unit_auto + ("｜⚠ " + c.msg if c.msg else ""))]
            for col, t in enumerate(vals):
                it = QtWidgets.QTableWidgetItem(t)
                if col not in (0, 7, 10, 11, 17, 18, 19):
                    it.setTextAlignment(QtCore.Qt.AlignRight | QtCore.Qt.AlignVCenter)
                if col == 10:
                    it.setForeground(QtGui.QBrush(QtGui.QColor("#1E7A50" if r["ok"] else "#C0202C")))
                    f = it.font(); f.setBold(True); it.setFont(f)
                # 需要調整或注意的格子：紅色粗體（接縫粗比對/失敗、備註警告、判定不合格時的調整建議）
                if charts.is_alert(t) or (col == 11 and not r["ok"] and not nan(r["jv"])):
                    it.setForeground(QtGui.QBrush(charts.ALERT))
                    f = it.font(); f.setBold(True); it.setFont(f)
                self.table.setItem(i, col, it)
        self.table.resizeRowsToContents()
        self.table.resizeColumnsToContents()
        h = (self.table.horizontalHeader().sizeHint().height()
             + sum(self.table.rowHeight(i) for i in range(len(rows)))
             + self.table.horizontalScrollBar().sizeHint().height() + 2 * self.table.frameWidth() + 8)
        self.table.setFixedHeight(max(160, h))

        # ---- 摘要
        nOK = sum(1 for r in rows if r["ok"])
        worst = max((r for r in rows if not r["is_ref"] and not nan(r["jv"])), key=lambda r: abs(r["jv"]), default=None)
        lines = [f"<b>判定：</b>{nOK}/{len(rows)} 支 OK（允收左→右 ±{tol:g} px，依{'相對基準 ' + ref if rel else '相對水平'}）"
                 + (f"；偏差最大 {worst['name']}（{fmt(worst['jv'], 2, True)} px，{fmt(worst['jdeg'], 4, True)}°）" if worst else "")]
        if ums:
            lines.append(f"<b>解析度：</b>{min(ums):.3f}–{max(ums):.3f} µm/px（平均 {mean_um:.3f}，相機間差 "
                         f"{(max(ums) - min(ums)) / mean_um * 100:.2f}%）；視野約 "
                         f"{sum(r['c'].fov_mm for r in rows if not nan(r['c'].fov_mm)) / max(1, len(ums)):.2f} mm")
        if any(not nan(v) for v in offs):
            vv = [v for v in offs if not nan(v)]
            lines.append(f"<b>前後落差：</b>{min(vv):+.3f} ~ {max(vv):+.3f} {off_unit}（全距 {max(vv) - min(vv):.3f} {off_unit}，對 {ref}，已扣觸發時間差）"
                         + ("" if speed_set else "；輸入平台速度即可換算成 mm"))
        if res.get("pos_src"):
            lines.append(f"<b>相機位置 / 重疊：</b>{res['pos_src']}")
        prs = res.get("pairs", [])
        coarse = [pr for pr in prs if pr.get("coarse_match")]
        if coarse:
            lines.append("<span style='color:#8F5D00'><b>⚠ 接縫粗比對：</b>"
                         + "、".join(f"{pr['a']}–{pr['b']}" for pr in coarse)
                         + " 兩邊細紋理對不上，改用刻線、數字等粗結構比對（誤差約 ±2 px）。</span>")
        # 失焦改由下方「對焦（尺刻線）」判斷（比接縫重疊區準），這裡不重複
        sc = [pr for pr in prs if not nan(pr.get("y_scale", float("nan")))]
        if sc and max(abs(pr["y_scale"]) for pr in sc) >= 0.003:
            worst = max(sc, key=lambda pr: abs(pr["y_scale"]))
            accs = [pr["accel"] for pr in sc if not nan(pr.get("accel", float("nan")))]
            acc_txt = f"約 {float(np.median(accs)):.0f} mm/s²，" if accs else ""
            lines.append("<span style='color:#8F5D00'><b>⚠ 尺通過時平台在加減速：</b>"
                         f"{acc_txt}前後位置不同的相機看到的速度不一樣，接縫兩邊 Y 比例最多差 "
                         f"{abs(worst['y_scale']) * 100:.1f}%（{worst['a']}–{worst['b']}）。"
                         "接縫重疊量已補償比例，但每行 mm、前後落差 mm 等 Y 方向數據不準，"
                         "請讓尺完整在等速段通過所有相機（離起停點更遠或拉長行程）後再取像。</span>")
        fl = self._focus_flags(rows)
        if fl:
            txt = "、".join(f"{nm} {d['f']['overall']:.0f}" for nm, d in fl.items())
            bad = []
            for nm, d in fl.items():
                f = d["f"]
                if d["side"]:
                    bad.append(f"{nm} {d['side']}邊失焦（左 {f['left']:.0f}｜右 {f['right']:.0f}，鏡頭或尺可能有傾斜）")
                elif d["low"]:
                    bad.append(f"{nm} 比最清楚的低 {d['best'] - f['overall']:.0f} 分，需調整")
            lines.append(f"<b>對焦（尺刻線）：</b>{txt}"
                         + (f"<br><span style='color:#8F5D00'><b>⚠ 失焦：</b>{'；'.join(bad)}。"
                            "可到「對焦輔助」選「掃尺」模式邊調邊看。</span>" if bad else "；各支差不多"))
        if res.get("ruler_skew"):
            lines.append(f"<b>尺的擺放：</b>相對平台移動方向歪 {res['ruler_skew']['deg']:+.3f}°（數據表的前後落差未扣除；"
                         "水平度結果也含尺的擺放傾斜，要分離可把尺轉 180° 再掃一次取平均）")
        if meta:
            gaps = {k: v for k, v in (meta.get("frame_gaps") or {}).items() if v}
            fh = next(iter((meta.get("frame_height") or {"": "?"}).values()))
            lines.append(f"<b>取像：</b>{meta.get('frames', '?')} 張 × {fh} 行，"
                         f"{'AcquisitionStart 連續' if meta.get('mode') == 'acq' else 'FrameStart 逐張'}"
                         + (f"；⚠ 有掉幀 {gaps}" if gaps else "；幀號連續、無掉幀")
                         + f"；影像方向：{self.flip.currentText()}")
        if self.out.get("folder"):
            lines.append(f"<span style='color:#56636F'>資料夾：{self.out['folder']}（analysis.json 已存）</span>")
        if not speed_set:
            lines.append("<span style='color:#8F5D00'>未設平台速度：µm 換算與角度暫以「Y 像素 = X 像素」估算。</span>")
        else:
            v, acc = self.speed.value(), self.accel.value()
            rate = next((x for x in (meta.get("line_rate_hz") or {}).values() if x), None)
            txt = f"<b>平台：</b>{v:g} mm/s"
            if rate:
                txt += f"，行頻 {rate:,.0f} Hz → Y 解析度 {v / rate * 1000:.3f} µm/行"
            if acc > 0:
                t_acc, d_acc = v / acc, v * v / (2 * acc)
                txt += (f"；加減速 {acc:g} mm/s² → 加速段 {t_acc:.2f} s／{d_acc:.1f} mm。"
                        "<span style='color:#8F5D00'>Y 方向換算假設尺在等速段通過相機，"
                        f"請讓尺離起停點至少 {d_acc:.0f} mm。</span>")
            lines.append(txt)
        self.summary.setText(charts.mark_alert("<br>".join(lines)))

    # ---------------------------------------------------------------- 標註圖
    def _show_selected_overlay(self):  # noqa: D401
        rows = self.table.selectionModel().selectedRows()
        if rows:
            item = self.table.item(rows[0].row(), 0)
            if item:
                self.ov_sel.setCurrentText(item.text().replace("（基準）", ""))

    def _show_overlay(self, nm):
        ov = self.overlays.get(nm)
        if ov is None:
            self.ov_label.setText("（沒有標註圖）")
            self._ov_pix = None
            return
        self._ov_pix = to_qpixmap(ov)
        self._rescale_ov()

    def _rescale_ov(self):
        if getattr(self, "_ov_pix", None) is not None:
            w = max(400, self.ov_label.width())
            pix = self._ov_pix.scaledToWidth(w, QtCore.Qt.SmoothTransformation)
            if pix.height() > 700:
                pix = self._ov_pix.scaledToHeight(700, QtCore.Qt.SmoothTransformation)
            self.ov_label.setPixmap(pix)

    def resizeEvent(self, e):
        super().resizeEvent(e)
        self._rescale_ov()


# ================================================================ 主視窗
class MainWindow(QtWidgets.QWidget):
    request_shot = QtCore.Signal(str, str)
    request_frames = QtCore.Signal(int)

    def __init__(self, rig):
        super().__init__()
        self.rig = rig
        self.count = 0
        self.settings = QtCore.QSettings("cfaoi", "six_cam_trigger")
        self.setWindowTitle(f"多模組一鍵取像（{len(rig.names)} 支）")   # 含 iPORT（rig.size() 只算 Basler）

        # ---------- 取像分頁
        cap = QtWidgets.QWidget()
        self.btn = QtWidgets.QPushButton("取像（空白鍵 / Enter）")
        self.btn.setMinimumHeight(60)
        f = self.btn.font(); f.setPointSize(16); f.setBold(True); self.btn.setFont(f)
        theme.role(self.btn, "go")
        self.btn.clicked.connect(self.shoot)

        self.out_edit = QtWidgets.QLineEdit(self.settings.value("out_dir", DEFAULT_OUT))
        browse = QtWidgets.QPushButton("選擇資料夾…"); browse.clicked.connect(self.browse)
        open_btn = QtWidgets.QPushButton("開啟最近一次"); open_btn.clicked.connect(self.open_last)
        self.fmt_box = QtWidgets.QComboBox(); self.fmt_box.addItems(["PNG", "TIFF"])
        self.fmt_box.setCurrentText(self.settings.value("fmt", "PNG"))
        self.frames = QtWidgets.QSpinBox(); self.frames.setRange(1, 40)
        self.frames.setValue(int(self.settings.value("frames", 1)))
        self.frames.valueChanged.connect(self._frames_changed)
        self.frames_info = QtWidgets.QLabel()
        self.last_folder = None

        row1 = QtWidgets.QHBoxLayout()
        row1.addWidget(QtWidgets.QLabel("存檔位置：")); row1.addWidget(self.out_edit, 1)
        row1.addWidget(browse); row1.addWidget(open_btn)
        row1.addWidget(QtWidgets.QLabel("格式：")); row1.addWidget(self.fmt_box)
        row2 = QtWidgets.QHBoxLayout()
        row2.addWidget(QtWidgets.QLabel("每次連續取：")); row2.addWidget(self.frames)
        row2.addWidget(QtWidgets.QLabel("張")); row2.addWidget(self.frames_info, 1)

        grid = QtWidgets.QGridLayout()
        grid.setSpacing(6)
        self.tiles = {}
        mods = modules.modules(rig.names)
        self.multi = len(mods) > 1 and len(rig.names) > 6
        if not self.multi:
            # 單一模組（實驗室）：3 欄，依沿尺由左到右
            for i, name in enumerate(auto_order(rig.names)):
                t = ImageTile(name)
                self.tiles[name] = t
                grid.addWidget(t, i // 3, i % 3)
        else:
            # 全線：每個模組一排（M1…M3、C1、M4…M6），模組內由左到右 _6 → _1
            for r_, mod in enumerate(mods):
                lb = QtWidgets.QLabel(mod)
                lb.setObjectName("modLabel")
                lb.setAlignment(QtCore.Qt.AlignCenter)
                grid.addWidget(lb, r_, 0)
                for c_, name in enumerate(modules.members(rig.names, mod)):
                    t = ImageTile(name, compact=True)
                    self.tiles[name] = t
                    grid.addWidget(t, r_, c_ + 1)
            for c_ in range(1, 7):
                grid.setColumnStretch(c_, 1)
        # 存檔範圍（全線時才顯示）：只存勾選的模組，省硬碟與時間；畫面縮圖與自動分析仍是全部
        self.save_box = {}
        save_row = QtWidgets.QHBoxLayout()
        if self.multi:
            save_row.addWidget(QtWidgets.QLabel("存檔模組："))
            saved_mods = (self.settings.value("save_mods", "") or "").split(",")
            for mod in mods:
                cb = QtWidgets.QCheckBox(mod)
                cb.setChecked(not saved_mods[0] or mod in saved_mods)
                cb.toggled.connect(self._save_mods_changed)
                self.save_box[mod] = cb
                save_row.addWidget(cb)
            b_all = QtWidgets.QPushButton("全選")
            theme.role(b_all, "subtle")
            b_all.clicked.connect(lambda: [cb.setChecked(True) for cb in self.save_box.values()])
            save_row.addWidget(b_all)
            self.save_info = QtWidgets.QLabel()
            self.save_info.setStyleSheet("color:#56636F")
            save_row.addWidget(self.save_info, 1)
        self.info = QtWidgets.QLabel("就緒。" + (
            "<br><span style='color:#8F5D00'>⚠ 開啟時自動修正（只在本次使用，不寫進相機）：<br>"
            + "<br>".join(rig.ip_fixes) + "</span>" if rig.ip_fixes else ""))
        self.info.setWordWrap(True)
        cl = QtWidgets.QVBoxLayout(cap)
        cl.addLayout(row1); cl.addLayout(row2)
        if self.multi:
            cl.addLayout(save_row)
        cl.addWidget(self.btn)
        cl.addLayout(grid, 1); cl.addWidget(self.info)

        # ---------- 分析分頁
        self.ana = AnalysisTab(self.settings, rig.names)

        self.tabs = QtWidgets.QTabWidget()
        self.tabs.addTab(cap, "取像")
        self.tabs.addTab(self.ana, "分析")
        # ---------- 對焦輔助分頁（列的順序 = 分析頁的相機排列，畫面由左到右）
        order = [x.strip() for x in self.ana.order.text().split(",") if x.strip()]
        if set(order) != set(rig.names):
            order = auto_order(rig.names)
        self.focus_tab = focus.FocusTab(order, sorted(
            [c.name for c in rig.iports if getattr(c, "is_ebus", False)],
            key=lambda n: (modules.split_name(n)[0], modules.split_name(n)[1] or 0, n)))
        self.tabs.addTab(self.focus_tab, "對焦輔助")
        # ---------- 相機設定分頁（參數面板、裝置設定）
        self.setup_tab = cam_setup.SetupTab(order, speed_getter=lambda: self.ana.speed.value(),
                                            frames_getter=lambda: self.frames.value())
        self.tabs.addTab(self.setup_tab, "相機設定")
        # ---------- 說明分頁（現場調整手法，給後續使用者看）
        self.help_tab = help_tab.HelpTab()
        self.tabs.addTab(self.help_tab, "說明")
        self.tabs.currentChanged.connect(self._tab_changed)
        if os.environ.get("CAM_FOCUS_IMAGE_ONLY"):     # 調機看影像用：一開就停在對焦輔助
            QtCore.QTimer.singleShot(0, lambda: self.tabs.setCurrentWidget(self.focus_tab))
        lay = QtWidgets.QVBoxLayout(self)
        lay.addWidget(self.tabs)

        for key in (QtCore.Qt.Key_Space, QtCore.Qt.Key_Return, QtCore.Qt.Key_Enter):
            sc = QtGui.QShortcut(QtGui.QKeySequence(key), cap, activated=self.shoot)
            sc.setContext(QtCore.Qt.WidgetWithChildrenShortcut)

        # ---------- 背景執行緒
        self.thread = QtCore.QThread(self)
        self.worker = Worker(rig)
        self.worker.moveToThread(self.thread)
        self._save_mods_changed()
        self.request_shot.connect(self.worker.shoot)
        self.request_frames.connect(self.worker.set_frames)
        self.ana.request.connect(self.worker.analyze)
        self.worker.shot_done.connect(self.on_done)
        self.worker.shot_failed.connect(self.on_failed)
        self.worker.analysis_done.connect(self.ana.show_result)
        self.worker.analysis_failed.connect(self.ana.failed)
        self.worker.frames_set.connect(self._frames_applied)
        self.focus_tab.start_req.connect(self.worker.focus_begin)
        self.focus_tab.stop_req.connect(self.worker.focus_end)
        self.focus_tab.shot_req.connect(self.worker.focus_shoot)
        self.focus_tab.start_req.connect(lambda: self.btn.setEnabled(False))
        self.worker.focus_started.connect(self.focus_tab.started)
        self.worker.focus_stopped.connect(self.focus_tab.stopped)
        self.worker.focus_stopped.connect(lambda _e: self._reset_btn())
        self.worker.focus_shot.connect(self.focus_tab.on_shot)
        self.focus_tab.ruler_req.connect(self.worker.focus_ruler_shoot)
        self.worker.focus_ruler_shot.connect(self.focus_tab.on_ruler)
        self.worker.focus_only = self.focus_tab.only
        self.focus_tab.only_changed.connect(lambda nm: setattr(self.worker, "focus_only", nm),
                                            QtCore.Qt.DirectConnection)
        if self.focus_tab.tune is not None:
            tb = self.focus_tab.tune
            tb.request.connect(self.worker.tune_job)
            self.worker.tune_done.connect(tb.on_result)
        self.setup_tab.request.connect(self.worker.setup_job)
        self.worker.setup_done.connect(self.setup_tab.on_result)
        self.worker.setup_done.connect(self._setup_done)
        self.thread.start()
        self._update_frames_info()
        if self.frames.value() != 1:
            self._frames_changed(self.frames.value())
        self.resize(1400, 950)

    # ---------------------------------------------------------------- 取像
    def _update_frames_info(self):
        h = next(iter(self.rig.heights.values()), 0)
        rate = next((v for v in self.rig.rates.values() if v), None)
        n = self.frames.value()
        t = f"，約 {n * h / rate:.2f} 秒" if rate else ""
        mode = "連續不斷行" if self.rig.mode == "acq" else "⚠ 相機不支援連續觸發，改逐張觸發（張與張之間可能有空隙）"
        rate_txt = f"行頻 {rate:,.0f} Hz" if rate else "行頻未知"
        self.frames_info.setText(f"每張 {h} 行 → 共 {n * h:,} 行{t}（{rate_txt}，{mode}）")

    def _frames_changed(self, n):
        self.btn.setEnabled(False)
        self.request_frames.emit(n)

    def _frames_applied(self, n, err):
        self.btn.setEnabled(True)
        self.settings.setValue("frames", n)
        if err:
            self.info.setText(f"<span style='color:#C0202C'>改張數失敗：{err}</span>")
        self._update_frames_info()

    def browse(self):
        d = QtWidgets.QFileDialog.getExistingDirectory(self, "選擇存檔資料夾", self.out_edit.text())
        if d:
            self.out_edit.setText(d)

    def open_last(self):
        if self.last_folder:
            QtGui.QDesktopServices.openUrl(QtCore.QUrl.fromLocalFile(self.last_folder))

    def _save_mods_changed(self, *_):
        """取像頁「存檔模組」勾選 → 告訴 worker 只存這些模組（全線時才有勾選）。"""
        if not self.save_box:
            self.worker.save_mods = None
            return
        mods = [m for m, cb in self.save_box.items() if cb.isChecked()]
        self.worker.save_mods = None if len(mods) == len(self.save_box) else set(mods)
        self.settings.setValue("save_mods", ",".join(mods) if len(mods) < len(self.save_box) else "")
        n = sum(len(modules.members(self.rig.names, m)) for m in mods)
        gb = n * self.rig.frames * max(self.rig.heights.values() or [0]) * 8192 / 1e9 * 0.5   # PNG 約一半
        self.save_info.setText(f"每次存 {n}/{len(self.rig.names)} 支，約 {gb:.1f} GB"
                               + ("（未勾的模組只顯示縮圖、不存檔）" if n < len(self.rig.names) else ""))

    def shoot(self):
        if not self.btn.isEnabled():
            return
        self.settings.setValue("out_dir", self.out_edit.text())
        self.settings.setValue("fmt", self.fmt_box.currentText())
        self.btn.setEnabled(False)
        self.btn.setText("取像中…")
        self.info.setText("觸發中…")
        self.request_shot.emit(self.out_edit.text(), self.fmt_box.currentText())

    def _reset_btn(self):
        self.btn.setEnabled(True)
        self.btn.setText("取像（空白鍵 / Enter）")

    def on_done(self, r):
        self.count += 1
        self.last_folder = r["folder"]
        ok = 0
        bad_h = []
        for name, thumb in r["thumbs"].items():
            if thumb is None:
                ht, _ = cam_setup.health_text(r.get("health", {}).get(name))
                self.tiles[name].set_pixmap(None, r["errors"].get(name, "失敗") + (f"\n{ht}" if ht else ""), ok=False)
            else:
                ok += 1
                h, w = r["shapes"][name]
                gap = r["gaps"].get(name)
                ht, hbad = cam_setup.health_text(r.get("health", {}).get(name))
                if hbad:
                    bad_h.append(name)
                txt = f"OK  {w}×{h}" + (f"　⚠ 幀號不連續 {gap}" if gap else "") + (f"\n{ht}" if ht else "")
                self.tiles[name].set_pixmap(to_qpixmap(thumb), txt, ok=not gap and not hbad)
        n = len(r["thumbs"])
        color = "#1E7A50" if ok == n else "#C0202C"
        self.info.setText(
            f"<span style='color:{color}'><b>第 {self.count} 次：{ok}/{n} 成功</b></span>　"
            f"觸發時間差 {r['skew']:.1f} ms　取像 {r['t_grab']:.2f} s　含存檔 {r['t_all']:.2f} s　→ {r['folder']}"
            "　（縮圖已拉對比，存檔為原始影像）"
            + (f"<br><span style='color:#C0202C'><b>⚠ 取像健檢異常：{'、'.join(bad_h)}</b></span>"
               "（掉包／網卡丟包多半是網路線、網卡或頻寬問題；請看各相機下方的說明）" if bad_h else
               "<br><span style='color:#1E7A50'>取像健檢：全部完整、無掉包。</span>"))
        self._reset_btn()
        self.ana.set_capture(r["folder"], r["images"], r["meta"])
        if self.ana.auto.isChecked() and ok:
            self.ana.analyze_last()

    def on_failed(self, msg):
        self.info.setText(f"<span style='color:#C0202C'><b>錯誤：</b>{msg}</span>")
        self._reset_btn()

    def _setup_done(self, r):
        if r.get("refresh"):
            self._update_frames_info()
        if r.get("restart"):
            # 寫了名稱 / IP：相機已放開，重新開啟程式讓新設定生效
            txt = QtGui.QTextDocumentFragment.fromHtml(r.get("msg", "")).toPlainText()
            QtWidgets.QMessageBox.information(self, "裝置設定", txt + "\n\n按確定後程式會重新開啟。")
            self._restart = True
            self.close()

    def _tab_changed(self, idx):
        # 離開對焦分頁就停止對焦（相機高度還原），避免和取像互相搶
        if self.tabs.widget(idx) is not self.focus_tab and self.focus_tab.running:
            self.focus_tab.stop()
        if self.tabs.widget(idx) is self.setup_tab and not self.setup_tab.data:
            self.setup_tab.read()

    def closeEvent(self, e):
        self.focus_tab.running = False
        self.ana._save_settings()
        self.thread.quit()
        self.thread.wait(30000)
        self.rig.close()
        super().closeEvent(e)
        if getattr(self, "_restart", False):
            exe, args = (sys.executable, sys.argv[1:]) if getattr(sys, "frozen", False) \
                else (sys.executable, [os.path.abspath(sys.argv[0])] + sys.argv[1:])
            QtCore.QProcess.startDetached(exe, args)


def selftest():
    """--selftest：不開視窗，開相機 → 取像一次 → 分析 → 印結果。用來檢查打包後的程式或新電腦。"""
    print(f"pylon {pylon.GetPylonVersionString()}，"
          f"列舉到：{[d.GetUserDefinedName() or d.GetSerialNumber() for d in pylon.TlFactory.GetInstance().EnumerateDevices()]}")
    rig = CameraRig()
    try:
        rig.open()
        for m_ in rig.ip_fixes:
            print("自動修正：" + m_)
        print(f"自動排列：{auto_order(rig.names)}，基準 {auto_ref(rig.names)}")
        print(f"開啟 {rig.names}，模式 {rig.mode}，行頻 {rig.rates}")
        r = rig.shoot()
        for nm, img in r["images"].items():
            print(f"  {nm}: {'OK ' + str(img.shape) if img is not None else '失敗 ' + r['errors'].get(nm, '')}")
        imgs = {k: v for k, v in r["images"].items() if v is not None}
        if imgs:
            res = ra.analyze_rig(imgs, auto_order(list(imgs)), ref=auto_ref(list(imgs)), line_rates=rig.rates,
                                 trig_offsets_s=r["trig_s"])
            for nm in res["order"]:
                c = res["cams"][nm]
                print(f"  分析 {nm}: {c.um_per_px:.3f} µm/px，左→右 {c.level_dpx:+.2f} px {c.msg}")
        return 0 if len(imgs) == len(rig.names) else 2
    finally:
        rig.close()
        print("已關閉相機")


def main():
    if "--selftest" in sys.argv:
        return selftest()
    app = QtWidgets.QApplication(sys.argv)
    theme.apply_theme(app)
    rig = CameraRig()
    try:
        rig.open()
    except Exception as e:  # noqa: BLE001
        rig.close()
        msg = str(e).splitlines()[0] if str(e) else repr(e)
        if "controlled by another application" in str(e):
            msg += "\n\n相機正被其他程式使用（例如 pylon Viewer 或另一個本程式視窗），請先關閉後再開。"
        QtWidgets.QMessageBox.critical(None, "無法開啟相機", msg)
        return 1
    try:
        import ip_record
        ip_record.save()        # 更新 CCD_IP設定紀錄/CCD_IP紀錄_最新.csv（有變動才另存一份含日期的）
    except Exception as e:  # noqa: BLE001
        print("IP 紀錄更新失敗：", e)
    w = MainWindow(rig)
    w.show()
    try:
        return app.exec()
    finally:
        rig.close()


if __name__ == "__main__":
    sys.exit(main())
