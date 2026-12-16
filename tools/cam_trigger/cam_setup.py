"""「相機設定」分頁：取像參數面板 + 裝置設定（命名、永久 IP）。

參考「相機工具（cam_align）」的做法，改用 pypylon（本程式已經開著相機，直接改，不必關程式）：
- 參數：曝光、增益、行頻、每張行數；單支或「套用到全部」，寫入後讀回顯示實際值。
  「存進相機」= 存 UserSet1 並設為開機預設；「輸出 pfs」存到桌面設定檔資料夾。
- 裝置設定：CCD 名稱（DeviceUserID）＋永久 IP（PersistentIP，DHCP 關），
  檢查撞名、撞 IP、IP 不在相機所接網口的網段 → 拒絕並說明；寫完讀回核對，斷電保留。

相機操作都在背景執行緒（Worker）做，這裡只放 UI 與可以單獨測試的函式。
"""
import ipaddress
import json
import math
import os
import re
import subprocess

from pypylon import pylon, genicam
from PySide6 import QtCore, QtGui, QtWidgets

import modules

import app_paths
PFS_DIR = app_paths.pfs_dir()    # 程式旁的「raL8192-12gm設定檔」，開發機上是桌面那份

# 參數 → 依序嘗試的節點名稱（不同機型名稱不同）
PARAMS = {
    "exposure": ("ExposureTimeAbs", "ExposureTime"),
    "gain": ("GainRaw", "Gain"),
    "rate": ("AcquisitionLineRateAbs", "AcquisitionLineRate"),
    "height": ("Height",),
}
LABELS = {"exposure": "曝光 (µs)", "gain": "增益", "rate": "行頻 (Hz)", "height": "每張行數"}


# ================================================================ 節點小工具
def _node(cam, name):
    try:
        n = cam.GetNodeMap().GetNode(name)
    except genicam.GenericException:
        return None
    return n


def _find(cam, key):
    for nm in PARAMS[key]:
        n = _node(cam, nm)
        if n is not None and genicam.IsAvailable(n) and genicam.IsReadable(n):
            return nm, n
    return None, None


def _read(n):
    try:
        return n.GetValue()
    except genicam.GenericException:
        return None


def _is_iport(cam):
    return getattr(type(cam), "is_iport", False)   # pylon 相機對任何屬性都回 PlaceholderParameter，要看類別


def param_info(cam, key):
    """回傳 dict(node, value, min, max, inc, writable, is_int) 或 None。"""
    if _is_iport(cam):
        return cam.param_info(key)
    nm, n = _find(cam, key)
    if n is None:
        return None
    try:
        inc = 1
        if hasattr(n, "GetInc"):
            try:
                inc = n.GetInc() or 1
            except genicam.GenericException:
                inc = 1
        return dict(node=nm, value=n.GetValue(), min=n.GetMin(), max=n.GetMax(), inc=inc,
                     writable=genicam.IsWritable(n))
    except genicam.GenericException:
        return None


def set_param(cam, key, value):
    """寫入一個參數（夾在範圍內、整數對齊步進）；回傳 (寫入後讀回值, 訊息)。"""
    if _is_iport(cam):
        return cam.set_param(key, value)
    nm, n = _find(cam, key)
    if n is None:
        return None, "相機沒有這個參數"
    if not genicam.IsWritable(n):
        return _read(n), "目前不能寫（取像中或被鎖住）"
    try:
        lo, hi = n.GetMin(), n.GetMax()
        if isinstance(n.GetValue(), int):
            inc = 1
            try:
                inc = n.GetInc() or 1
            except genicam.GenericException:
                pass
            v = int(round((min(hi, max(lo, value)) - lo) / inc)) * inc + lo
        else:
            v = float(min(hi, max(lo, value)))
        n.SetValue(v)
        msg = "" if (lo <= value <= hi) else f"超出範圍 {lo:g}–{hi:g}，已夾到 {v:g}"
        return _read(n), msg
    except genicam.GenericException as e:
        return _read(n), short_err(e)


def resulting_rate(cam):
    if _is_iport(cam):
        return cam.resulting_rate()
    for nm in ("ResultingLineRateAbs", "ResultingLineRate"):
        n = _node(cam, nm)
        if n is not None and genicam.IsReadable(n):
            v = _read(n)
            if v:
                return float(v)
    return None


def short_err(e):
    """pylon 例外訊息很長，只留第一句。"""
    t = str(e).splitlines()[0] if str(e) else repr(e)
    return t.split(" : ")[0][:160]


def _ip_str(v):
    try:
        return str(ipaddress.ip_address(int(v)))
    except (TypeError, ValueError):
        return ""


def _mac_str(v):
    try:
        v = int(v)
        return ":".join(f"{(v >> (8 * k)) & 0xFF:02x}" for k in range(5, -1, -1))
    except (TypeError, ValueError):
        return ""


def host_ipv4():
    """[(網口名稱, IPv4Interface)]。"""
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


def identity(cam):
    """相機身分：名稱、型號、序號、韌體、MAC、目前 IP、永久 IP、所接網口。"""
    if _is_iport(cam):
        return cam.identity()
    def g(nm):
        n = _node(cam, nm)
        if n is None or not genicam.IsReadable(n):
            return None
        try:
            return n.ToString() if hasattr(n, "GetEntries") else n.GetValue()
        except genicam.GenericException:
            return None
    info = cam.GetDeviceInfo()
    cur_ip = _ip_str(g("GevCurrentIPAddress")) or (info.GetIpAddress() if hasattr(info, "GetIpAddress") else "")
    iface_ip = ""
    try:
        iface_ip = info.GetInterface()
    except (AttributeError, genicam.GenericException):
        pass
    ifname, net = "", ""
    for n_, a in host_ipv4():
        if str(a.ip) == iface_ip:
            ifname, net = n_, str(a.network)
    # 永久 IP / DHCP 開關：raL8192 沒開放成參數，改讀 GigE 的 IP 設定暫存器（裝置資訊 IpConfigCurrent：1=永久 IP、2=DHCP、4=LLA）
    pon, don = g("GevCurrentIPConfigurationPersistentIP"), g("GevCurrentIPConfigurationDHCP")
    try:
        cfg = int(info.GetIpConfigCurrent())
        pon = bool(cfg & 1) if pon is None else pon
        don = bool(cfg & 2) if don is None else don
    except (AttributeError, ValueError, TypeError, genicam.GenericException):
        pass
    mac_raw = ""
    try:
        mac_raw = info.GetMacAddress()
    except (AttributeError, genicam.GenericException):
        pass
    return dict(mac_raw=mac_raw,
        name=g("DeviceUserID") or "",
        model=g("DeviceModelName") or info.GetModelName(),
        serial=g("DeviceSerialNumber") or g("DeviceID") or info.GetSerialNumber(),
        firmware=g("DeviceFirmwareVersion") or "",
        mac=_mac_str(g("GevMACAddress")) or (info.GetMacAddress() if hasattr(info, "GetMacAddress") else ""),
        ip=cur_ip,
        persistent_ip=_ip_str(g("GevPersistentIPAddress")),
        persistent_mask=_ip_str(g("GevPersistentSubnetMask")),
        persistent_on=bool(pon), dhcp_on=bool(don),
        iface=ifname, iface_ip=iface_ip, iface_net=net,
    )


def read_params(cam):
    out = {k: param_info(cam, k) for k in PARAMS}
    out["resulting_rate"] = resulting_rate(cam)
    return out


# ================================================================ 裝置設定的檢查（不碰相機，可單獨測試）
def validate_identity(rows, others=(), host_addrs=None):
    """rows: [dict(cam=原名稱, name=新名稱, ip=新 IP, iface_net=相機所接網口網段 '192.168.6.0/24')]
    others: 網路上其他（不屬於本程式）的相機 IP。
    回傳 (錯誤清單, 每列訊息 dict)。有錯誤就整批不寫。
    """
    host_addrs = host_ipv4() if host_addrs is None else host_addrs
    host_ips = {str(a.ip) for _, a in host_addrs}
    errs, per = [], {}
    names = [r["name"].strip() for r in rows]
    ips = [r["ip"].strip() for r in rows]
    for r, nm, ip in zip(rows, names, ips):
        m = []
        if not nm:
            m.append("名稱不能空白")
        elif not re.fullmatch(r"[A-Za-z0-9_\-\.]{1,32}", nm):
            m.append("名稱只能用英數字、底線、減號、點，最多 32 字")
        elif names.count(nm) > 1:
            m.append(f"名稱 {nm} 重複")
        elif r.get("kind") == "iport" and len(nm) > 15:
            m.append("iPORT 名稱最多 15 字")
        try:
            a = ipaddress.ip_address(ip)
        except ValueError:
            m.append(f"IP「{ip}」格式不對")
            a = None
        if a is not None:
            if ips.count(ip) > 1:
                m.append(f"IP {ip} 重複")
            if ip in host_ips:
                m.append(f"IP {ip} 是電腦自己的網口位址")
            if ip in others:
                m.append(f"IP {ip} 已被網路上其他相機使用")
            net = r.get("iface_net")
            if net:
                nw = ipaddress.ip_network(net)
                if a not in nw:
                    m.append(f"IP 不在相機所接網口的網段 {net}，寫入後會連不到")
                elif a in (nw.network_address, nw.broadcast_address):
                    m.append("IP 不能是網段的網路位址或廣播位址")
        if m:
            per[r["cam"]] = m
            errs += [f"{r['cam']}：{x}" for x in m]
    return errs, per


def suggest_ip(cur_ip, iface_net, taken):
    """沿用目前 IP（已在網口網段內且沒被佔用）；否則從網段 .1 起找空的。"""
    if not iface_net:
        return cur_ip
    nw = ipaddress.ip_network(iface_net)
    try:
        if ipaddress.ip_address(cur_ip) in nw and cur_ip not in taken:
            return cur_ip
    except ValueError:
        pass
    for h in nw.hosts():
        if str(h) not in taken:
            return str(h)
    return cur_ip


def broadcast_identity(mac_raw, name, ip, mask):
    """用 pylon 的 IP 設定廣播（同 Basler IP Configurator）寫 CCD 名稱 + 永久 IP（DHCP 關、LLA 保留），
    再讓相機立刻套用並重新列舉讀回核對。相機不能被任何程式開著（本程式會先放開）。回傳 (成功, 訊息)。"""
    import time
    tl = pylon.TlFactory.GetInstance().CreateTl("BaslerGigE")
    try:
        if not tl.BroadcastIpConfiguration(mac_raw, True, False, ip, mask, "0.0.0.0", name):
            return False, "相機沒有回應寫入"
        tl.RestartIpConfiguration(mac_raw)
    except genicam.GenericException as e:
        return False, short_err(e)
    # 讀回：等相機套用新 IP 後重新列舉
    for _ in range(20):
        time.sleep(0.5)
        for d in tl.EnumerateAllDevices():
            if d.GetMacAddress() != mac_raw:
                continue
            try:
                cfg = int(d.GetIpConfigCurrent())
            except (ValueError, TypeError):
                cfg = -1
            if d.GetUserDefinedName() == name and d.GetIpAddress() == ip and d.GetSubnetMask() == mask \
                    and cfg >= 0 and cfg & 1 and not cfg & 2:
                return True, ""
            last = (d.GetUserDefinedName(), d.GetIpAddress(), d.GetSubnetMask(), cfg)
    try:
        return False, f"讀回不符：名稱 {last[0]}、IP {last[1]}/{last[2]}、設定 {last[3]}"
    except NameError:
        return False, "寫入後找不到這支相機（IP 不在網口網段？）"


def write_iport_identity(idn, name, ip):
    """iPORT（L803K）寫名稱＋永久 IP：沿用相機工具 provision.py（GVCP WRITEREG＋讀回）。
    iPORT 要先放開（rig.close 會釋放控制權）。回傳 (成功, 訊息)。"""
    import iport_cam  # noqa: F401  —— 匯入時會把 ../cam_align 加進 sys.path
    import provision
    from gvcp_setip import Gvcp
    if not idn.get("iface") or not idn.get("iface_ip"):
        return False, "找不到 iPORT 所接的網口"
    try:
        g = Gvcp(idn["iface"], idn["iface_ip"])
    except OSError as e:
        return False, f"開網口失敗：{e}"
    try:
        ok, log = provision.provision(g, dict(mac=idn.get("mac", ""), ip=idn.get("ip", ""),
                                              model=idn.get("model", "iPORT")), name, ip)
    except OSError as e:
        return False, f"GVCP 錯誤：{e}"
    finally:
        g.s.close()
    return ok, "" if ok else "；".join(x for x in log if x.startswith("✗")) or "；".join(log)


def pfs_name(model, frames, exposure, rate, speed):
    m = re.sub(r"[^A-Za-z0-9\-]", "", model or "camera")
    s = f"{m}_TEST-SWTRIG_{frames}_{exposure:g}us_{rate:.0f}Hz"
    if speed:
        s += f"_{speed:g}mms"
    return s + ".pfs"


def health_text(h):
    """取像健檢 → (簡短文字, 是否有問題)。h 來自 CameraRig.shoot 的 health[名稱]。"""
    if not h:
        return "", False
    parts, bad = [], False
    if h.get("complete_pct", 100) < 100:
        parts.append(f"⚠ 完整度 {h['complete_pct']:.0f}%（{h['frames_ok']}/{h['frames_expected']} 張）")
        bad = True
    else:
        parts.append("完整度 100%")
    fp = h.get("failed_packets")
    if fp:
        parts.append(f"⚠ 掉包 {fp}")
        bad = True
    elif fp == 0:
        parts.append("掉包 0")
    if h.get("resend_requests"):
        parts.append(f"重送 {h['resend_requests']}")
    if h.get("failed_buffers"):
        parts.append(f"⚠ 壞幀 {h['failed_buffers']}")
        bad = True
    nd = h.get("nic_drops")
    if nd:
        parts.append(f"⚠ 網卡丟包 {nd}（{h.get('iface', '')}）")
        bad = True
    return "｜".join(parts), bad


# ================================================================ 畫面
def _alert(t):
    return f"<span style='color:#ff7b72'><b>{t}</b></span>"


class SetupTab(QtWidgets.QWidget):
    """job 由 Worker.setup_job 執行，結果回 on_result。"""
    request = QtCore.Signal(object)

    COLS = ["相機", "曝光 (µs)", "增益", "行頻 (Hz)", "每張行數", "實際行頻", "Y 每行 (µm)"]
    ID_COLS = ["相機（目前名稱）", "型號 / 序號", "MAC", "網口（網段）", "目前 IP", "永久 IP",
               "新名稱", "新 IP", "狀態"]

    def __init__(self, names, speed_getter=lambda: 0.0, frames_getter=lambda: 1):
        super().__init__()
        self.names = list(names)
        self.speed_getter = speed_getter
        self.frames_getter = frames_getter
        self.data = {}          # 名稱 -> dict(params=..., id=...)
        self.busy = False

        # ---------------- 參數
        self.ptab = QtWidgets.QTableWidget(len(self.names) + 1, len(self.COLS))
        self.ptab.setHorizontalHeaderLabels(self.COLS)
        self.ptab.verticalHeader().setVisible(False)
        self.ptab.horizontalHeader().setSectionResizeMode(QtWidgets.QHeaderView.Stretch)
        self.spins = {}         # (列名稱, key) -> spinbox；列名稱 "*" = 全部
        rows = ["*"] + self.names
        for r, nm in enumerate(rows):
            it = QtWidgets.QTableWidgetItem(f"全部（一次改 {len(self.names)} 支）" if nm == "*" else nm)
            f = it.font(); f.setBold(True); it.setFont(f)
            if nm == "*":
                it.setBackground(QtGui.QColor("#1c2b40"))
            self.ptab.setItem(r, 0, it)
            for c, key in enumerate(("exposure", "gain", "rate", "height"), start=1):
                sp = QtWidgets.QDoubleSpinBox()
                sp.setDecimals(1 if key in ("exposure", "rate") else 0)
                sp.setRange(0, 1e7)
                sp.setKeyboardTracking(False)
                sp.setButtonSymbols(QtWidgets.QAbstractSpinBox.NoButtons)
                if nm == "*":
                    sp.setSpecialValueText("—")
                    sp.setValue(0)
                    sp.setStyleSheet("background:#1c2b40")
                    sp.valueChanged.connect(lambda v, k=key: self._set_all(k, v))
                self.spins[(nm, key)] = sp
                self.ptab.setCellWidget(r, c, sp)
            for c in (5, 6):
                self.ptab.setItem(r, c, QtWidgets.QTableWidgetItem(""))
        self.ptab.setMinimumHeight(30 * (len(rows) + 1) + 10)

        self.b_read = QtWidgets.QPushButton("從相機讀回")
        self.b_apply = QtWidgets.QPushButton("套用到相機")
        self.b_apply.setProperty("role", "primary")
        self.b_save = QtWidgets.QPushButton("存進相機（開機預設 UserSet1）")
        self.b_save.setProperty("role", "warn")
        self.b_export = QtWidgets.QPushButton("輸出 pfs 到設定檔資料夾")
        self.b_load = QtWidgets.QPushButton("從 pfs 載入…")
        for b, fn in ((self.b_read, self.read), (self.b_apply, self.apply), (self.b_save, self.save_userset),
                      (self.b_export, self.export_pfs), (self.b_load, self.load_pfs)):
            b.clicked.connect(fn)
        pb = QtWidgets.QHBoxLayout()
        for b in (self.b_read, self.b_apply, self.b_save, self.b_export, self.b_load):
            pb.addWidget(b)
        pb.addStretch(1)
        p_tip = QtWidgets.QLabel(
            "「全部」那一列填了數字（不是 —）的欄位會套用到 6 支；其他列是各支自己的值。"
            "按「套用到相機」才會寫入，寫完讀回實際值（超出範圍會夾到上下限並提示）。"
            "套用只在本次有效，相機斷電後回到開機預設；要保留請按「存進相機」。")
        p_tip.setWordWrap(True)
        p_tip.setStyleSheet("color:#8b96a5")
        pbox = QtWidgets.QGroupBox("取像參數")
        pl = QtWidgets.QVBoxLayout(pbox)
        # 全線時：「全部」列可以只套用到某個模組
        self.all_scope = QtWidgets.QComboBox()
        self.all_scope.addItem(modules.scope_label(self.names), None)
        for m_ in modules.modules(self.names):
            self.all_scope.addItem(modules.scope_label(self.names, m_), m_)
        self.all_scope.currentIndexChanged.connect(self._scope_changed)
        sc_row = QtWidgets.QHBoxLayout()
        sc_row.addWidget(QtWidgets.QLabel("「全部」列套用到："))
        sc_row.addWidget(self.all_scope)
        sc_row.addStretch(1)
        pl.addWidget(p_tip)
        if len(modules.modules(self.names)) > 1:
            pl.addLayout(sc_row)
        pl.addWidget(self.ptab); pl.addLayout(pb)

        # ---------------- 裝置設定
        self.itab = QtWidgets.QTableWidget(len(self.names), len(self.ID_COLS))
        self.itab.setHorizontalHeaderLabels(self.ID_COLS)
        self.itab.verticalHeader().setVisible(False)
        self.itab.horizontalHeader().setSectionResizeMode(QtWidgets.QHeaderView.ResizeToContents)
        self.itab.horizontalHeader().setStretchLastSection(True)
        self.ed_name, self.ed_ip = {}, {}
        for r, nm in enumerate(self.names):
            for c in range(6):
                self.itab.setItem(r, c, QtWidgets.QTableWidgetItem(""))
            self.itab.item(r, 0).setText(nm)
            en, ei = QtWidgets.QLineEdit(nm), QtWidgets.QLineEdit()
            en.setMaxLength(32)
            self.ed_name[nm], self.ed_ip[nm] = en, ei
            self.itab.setCellWidget(r, 6, en)
            self.itab.setCellWidget(r, 7, ei)
            self.itab.setItem(r, 8, QtWidgets.QTableWidgetItem(""))
        self.itab.setMinimumHeight(30 * (len(self.names) + 1) + 10)
        self.prefix = QtWidgets.QLineEdit()
        self.prefix.setPlaceholderText("例如 M1")
        self.prefix.setMaximumWidth(90)
        b_pref = QtWidgets.QPushButton("依前綴改名")
        b_pref.setToolTip("把新名稱改成「前綴_原本結尾的數字」，例如 M3_4 → M1_4（數字沿用，確認位置對再寫入）")
        b_pref.clicked.connect(self._apply_prefix)
        b_auto = QtWidgets.QPushButton("依網口自動配 IP")
        b_auto.setToolTip("目前 IP 已在相機所接網口的網段內就沿用；否則從該網段 .1 起找空的")
        b_auto.clicked.connect(self._auto_ip)
        self.b_write = QtWidgets.QPushButton("寫入相機（名稱＋永久 IP）")
        self.b_write.setProperty("role", "danger")
        self.b_write.clicked.connect(self.write_identity)
        ib = QtWidgets.QHBoxLayout()
        ib.addWidget(QtWidgets.QLabel("名稱前綴：")); ib.addWidget(self.prefix); ib.addWidget(b_pref)
        b_rec = QtWidgets.QPushButton("輸出 IP 紀錄")
        b_rec.setToolTip("把所有相機的名稱 / 型號 / 序號 / MAC / IP 與所接主機網口（IP、MTU）存成 CSV，\n"
                         "放在程式旁的「CCD_IP設定紀錄」資料夾（每次開程式也會自動更新「最新」那份）")
        b_rec.clicked.connect(self.save_ip_record)
        ib.addWidget(b_auto); ib.addWidget(b_rec); ib.addStretch(1); ib.addWidget(self.b_write)
        i_tip = QtWidgets.QLabel(
            "填好新名稱 / 新 IP → 「寫入相機」：先檢查撞名、撞 IP、IP 不在網口網段等，有問題整批不寫；"
            "寫入後讀回核對，斷電保留（永久 IP、DHCP 關）。<b>寫入時會先放開相機，完成後程式自動重新開啟。</b>")
        i_tip.setWordWrap(True)
        i_tip.setStyleSheet("color:#8b96a5")
        ibox = QtWidgets.QGroupBox("裝置設定（CCD 名稱、永久 IP）")
        il = QtWidgets.QVBoxLayout(ibox)
        il.addWidget(i_tip); il.addWidget(self.itab); il.addLayout(ib)

        self.status = QtWidgets.QLabel("按「從相機讀回」讀取目前設定。")
        self.status.setWordWrap(True)
        self.status.setTextInteractionFlags(QtCore.Qt.TextSelectableByMouse)

        inner = QtWidgets.QWidget()
        lay = QtWidgets.QVBoxLayout(inner)
        lay.addWidget(pbox); lay.addWidget(ibox); lay.addWidget(self.status); lay.addStretch(1)
        sc = QtWidgets.QScrollArea()
        sc.setWidgetResizable(True)
        sc.setWidget(inner)
        outer = QtWidgets.QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.addWidget(sc)

    # ---------------------------------------------------------------- 送工作
    def _send(self, job, txt):
        if self.busy:
            return
        self.busy = True
        for b in (self.b_read, self.b_apply, self.b_save, self.b_export, self.b_load, self.b_write):
            b.setEnabled(False)
        self.status.setText(txt)
        self.request.emit(job)

    def read(self):
        self._send(dict(kind="read"), "讀取中…")

    def save_ip_record(self):
        import ip_record
        try:
            d, stamped, n = ip_record.save(force=True)
        except Exception as e:  # noqa: BLE001
            self.status.setText(f"<span style='color:#ff7b72'><b>IP 紀錄輸出失敗：</b>{short_err(e)}</span>")
            return
        self.status.setText(f"已輸出 {n} 支相機的 IP 紀錄：{os.path.join(d, stamped)}（另有「CCD_IP紀錄_最新.csv」、"
                            f"「主機網口設定.csv」）")
        QtGui.QDesktopServices.openUrl(QtCore.QUrl.fromLocalFile(d))

    def _scope_names(self):
        mod = self.all_scope.currentData()
        return self.names if mod is None else [n for n in self.names if modules.module_of(n) == mod]

    def _scope_changed(self, *_):
        n = len(self._scope_names())
        mod = self.all_scope.currentData()
        self.ptab.item(0, 0).setText(f"全部（一次改 {n} 支）" if mod is None else f"{mod} 全部（一次改 {n} 支）")

    def _set_all(self, key, v):
        """「全部」列改了 → 同一欄、套用範圍內的相機一起改（還沒寫入，按「套用到相機」才寫）。"""
        if v <= 0:
            return
        for nm in self._scope_names():
            sp = self.spins[(nm, key)]
            if sp.isEnabled():
                sp.setValue(v)

    def _collect(self):
        out = {}
        for nm in self.names:
            d = {}
            for key in ("exposure", "gain", "rate", "height"):
                v = self.spins[(nm, key)].value()
                cur = (self.data.get(nm, {}).get("params", {}).get(key) or {}).get("value")
                if cur is None or abs(float(cur) - v) > 1e-6:
                    d[key] = v
            if d:
                out[nm] = d
        return out

    def apply(self):
        vals = self._collect()
        if not vals:
            self.status.setText("沒有變更。")
            return
        self._send(dict(kind="apply", values=vals), "寫入參數中（會暫停取像一下）…")

    def save_userset(self):
        r = QtWidgets.QMessageBox.question(
            self, "存進相機",
            "把 6 支相機「目前的設定」存進 UserSet1，並設為開機預設？\n"
            "（包含曝光、增益、行頻、行數、軟體觸發與每次張數；相機原本的 UserSet1 會被覆蓋）")
        if r == QtWidgets.QMessageBox.Yes:
            self._send(dict(kind="save_userset"), "存進相機中…")

    def export_pfs(self):
        os.makedirs(PFS_DIR, exist_ok=True)
        self._send(dict(kind="export_pfs", folder=PFS_DIR, speed=self.speed_getter(),
                        frames=self.frames_getter()), "輸出 pfs 中…")

    def load_pfs(self):
        path, _ = QtWidgets.QFileDialog.getOpenFileName(self, "選擇 pfs 設定檔", PFS_DIR, "pylon 設定檔 (*.pfs)")
        if path:
            self._send(dict(kind="load_pfs", path=path), "載入 pfs 中（會暫停取像一下）…")

    def _apply_prefix(self):
        p = self.prefix.text().strip()
        if not p:
            return
        for nm in self.names:
            m = re.search(r"(\d+)$", nm)
            if m:
                self.ed_name[nm].setText(f"{p}_{m.group(1)}")

    def _auto_ip(self):
        taken = set(self.data.get("_others", []))
        for nm in self.names:
            idn = self.data.get(nm, {}).get("id") or {}
            ip = suggest_ip(idn.get("ip", ""), idn.get("iface_net", ""), taken)
            taken.add(ip)
            self.ed_ip[nm].setText(ip)

    def write_identity(self):
        rows = []
        for nm in self.names:
            idn = self.data.get(nm, {}).get("id") or {}
            rows.append(dict(cam=nm, name=self.ed_name[nm].text().strip(), ip=self.ed_ip[nm].text().strip(),
                             iface_net=idn.get("iface_net", ""), cur_ip=idn.get("ip", ""), kind=idn.get("kind", ""),
                             cur_name=idn.get("name", nm), cur_pip=idn.get("persistent_ip", "")))
        if not any(self.data.get(nm, {}).get("id") for nm in self.names):
            self.status.setText(_alert("請先按「從相機讀回」"))
            return
        errs, per = validate_identity(rows, others=self.data.get("_others", []))
        for r_, nm in enumerate(self.names):
            self.itab.item(r_, 8).setText("；".join(per.get(nm, [])))
            self.itab.item(r_, 8).setForeground(QtGui.QColor("#ff7b72" if nm in per else "#e8edf4"))
        if errs:
            self.status.setText(_alert("⚠ 檢查沒過，沒有寫入：") + "<br>" + "<br>".join(errs))
            return
        changed = [r for r in rows if r["name"] != r["cur_name"] or r["ip"] != r["cur_pip"]]
        if not changed:
            self.status.setText("名稱與永久 IP 都和相機裡的一樣，不用寫。")
            return
        txt = "\n".join(f"{r['cam']}：名稱 {r['cur_name']} → {r['name']}，永久 IP {r['cur_pip'] or '—'} → {r['ip']}"
                        for r in changed)
        if QtWidgets.QMessageBox.question(self, "寫入相機", f"確定寫入以下設定（斷電保留）？\n\n{txt}\n\n寫入時會先放開相機，完成後程式會自動重新開啟，新名稱 / IP 才生效。") \
                != QtWidgets.QMessageBox.Yes:
            return
        self._send(dict(kind="write_identity", rows=changed), "寫入名稱與永久 IP 中…")

    # ---------------------------------------------------------------- 結果
    def on_result(self, r):
        self.busy = False
        for b in (self.b_read, self.b_apply, self.b_save, self.b_export, self.b_load, self.b_write):
            b.setEnabled(True)
        if r.get("data"):
            self._fill(r["data"])
        msg = r.get("msg", "")
        if r.get("error"):
            msg = _alert("⚠ " + r["error"]) + ("<br>" + msg if msg else "")
        self.status.setText(msg)

    def _fill(self, data):
        self.data.update(data)
        speed = self.speed_getter()
        for r, nm in enumerate(self.names, start=1):
            d = data.get(nm)
            if not d:
                continue
            p = d.get("params") or {}
            for key in ("exposure", "gain", "rate", "height"):
                sp = self.spins[(nm, key)]
                info = p.get(key)
                sp.blockSignals(True)
                if info:
                    sp.setRange(float(info["min"]), float(info["max"]))
                    sp.setValue(float(info["value"]))
                    sp.setEnabled(True)
                    sp.setToolTip(f"{info['node']}：{info['min']:g} – {info['max']:g}")
                else:
                    sp.setEnabled(False)
                    sp.setToolTip("相機沒有這個參數")
                sp.blockSignals(False)
            rr = p.get("resulting_rate")
            set_rate = (p.get("rate") or {}).get("value")
            it = self.ptab.item(r, 5)
            it.setText("" if rr is None else f"{rr:,.1f}")
            low = rr is not None and set_rate and rr < set_rate * 0.999
            it.setForeground(QtGui.QColor("#ff7b72" if low else "#e8edf4"))
            f = it.font(); f.setBold(bool(low)); it.setFont(f)
            it.setToolTip("實際行頻低於設定：曝光太長，相機跑不到設定的行頻" if low else "")
            self.ptab.item(r, 6).setText(f"{speed / rr * 1000:.3f}" if (rr and speed) else "")
            idn = d.get("id")
            if idn:
                row = r - 1
                self.itab.item(row, 0).setText(idn.get("name") or nm)
                self.itab.item(row, 1).setText(f"{idn.get('model', '')} / {idn.get('serial', '')}")
                self.itab.item(row, 2).setText(idn.get("mac", ""))
                self.itab.item(row, 3).setText(f"{idn.get('iface', '')}（{idn.get('iface_net', '')}）")
                self.itab.item(row, 4).setText(idn.get("ip", ""))
                pip = idn.get("persistent_ip", "")
                st = pip + ("" if idn.get("persistent_on") else "（未啟用）")
                self.itab.item(row, 5).setText(st)
                self.itab.item(row, 5).setForeground(
                    QtGui.QColor("#e8edf4" if idn.get("persistent_on") and pip == idn.get("ip") else "#ff7b72"))
                if not self.ed_ip[nm].text():
                    self.ed_ip[nm].setText(pip if idn.get("persistent_on") and pip else idn.get("ip", ""))
        # 全部列：各支一樣就顯示該值，不一樣顯示 —
        for key in ("exposure", "gain", "rate", "height"):
            vals = {round(float((data.get(nm, {}).get("params", {}).get(key) or {}).get("value") or -1), 3)
                    for nm in self.names}
            sp = self.spins[("*", key)]
            sp.blockSignals(True)
            sp.setValue(vals.pop() if len(vals) == 1 and -1 not in vals else 0)
            sp.blockSignals(False)


# ================================================================ 背景工作（Worker 執行緒裡呼叫）
def run_job(rig, job):
    """執行 SetupTab 送來的工作；回傳 dict(data=..., msg=..., error=..., names_changed=...)。"""
    kind = job["kind"]
    cams = rig.all_cams()
    names = list(rig.names)
    ipn = set(rig.iport_names())
    IP_SKIP = "（iPORT／L803K 不支援，請用「相機工具」）"  # 只剩存進相機 / pfs；名稱 / IP 已支援

    def snapshot(with_id=True):
        data = {}
        for nm, cam in zip(names, cams):
            d = dict(params=read_params(cam))
            if with_id:
                d["id"] = identity(cam)
            data[nm] = d
        if with_id:
            mine = {d["id"]["ip"] for d in data.values()}
            try:
                tl = pylon.TlFactory.GetInstance().CreateTl("BaslerGigE")
                data["_others"] = sorted({d.GetIpAddress() for d in tl.EnumerateAllDevices()} - mine)
            except genicam.GenericException:
                data["_others"] = []
        return data

    def pause():
        rig.pause()

    def resume():
        for i, nm in enumerate(names):
            v = (param_info(cams[i], "height") or {}).get("value")
            if v:
                rig.heights[nm] = int(v)
            rig.rates[nm] = resulting_rate(cams[i]) or rig.rates.get(nm)
        rig.set_frames(rig.frames)
        rig.refresh_info()

    if kind == "read":
        return dict(data=snapshot(), msg="已讀取 {} 支相機的設定。".format(len(names)))

    if kind == "apply":
        pause()
        lines, bad = [], False
        try:
            for nm, vals in job["values"].items():
                cam = cams[names.index(nm)]
                parts = []
                # 先曝光再行頻：行頻上限受曝光限制
                for key in ("exposure", "gain", "height", "rate"):
                    if key in vals:
                        got, m = set_param(cam, key, vals[key])
                        parts.append(f"{LABELS[key]} {got:g}" + (f"（{m}）" if m else ""))
                        bad |= bool(m)
                rr = resulting_rate(cam)
                sr = (param_info(cam, "rate") or {}).get("value")
                if rr and sr and rr < sr * 0.999:
                    parts.append(f"<span style='color:#ff7b72'><b>實際行頻只有 {rr:,.1f} Hz（曝光太長）</b></span>")
                    bad = True
                lines.append(f"{nm}：" + "、".join(parts))
        finally:
            resume()
        return dict(data=snapshot(with_id=False), msg=("已寫入（本次有效，斷電後回開機預設；要保留請按「存進相機」）：<br>"
                                                    + "<br>".join(lines)), refresh=True)

    if kind == "save_userset":
        pause()
        out = []
        try:
            for nm, cam in zip(names, cams):
                if nm in ipn:
                    out.append(f"{nm} 略過{IP_SKIP}")
                    continue
                try:
                    cam.GetNodeMap().GetNode("UserSetSelector").FromString("UserSet1")
                    cam.GetNodeMap().GetNode("UserSetSave").Execute()
                    for dn in ("UserSetDefaultSelector", "UserSetDefault"):
                        n = _node(cam, dn)
                        if n is not None and genicam.IsWritable(n):
                            n.FromString("UserSet1")
                            break
                    out.append(f"{nm} ✓")
                except genicam.GenericException as e:
                    out.append(f"<span style='color:#ff7b72'><b>{nm} 存檔失敗：{short_err(e)}</b></span>")
        finally:
            resume()
        fail = any("失敗" in x for x in out)
        if all(nm in ipn for nm in names):
            return dict(msg="沒有存任何相機：" + "、".join(out))
        return dict(msg=("<span style='color:#ff7b72'><b>部分相機存檔失敗</b></span>：" if fail
                         else "已存進相機 UserSet1 並設為開機預設：") + "、".join(out))

    if kind == "export_pfs":
        # 6 支的主要參數一樣 → 存一個檔；不一樣 → 每支各存一個（檔名加相機名）
        keys = []
        cams = [c for nm, c in zip(names, cams) if nm not in ipn]
        names = [nm for nm in names if nm not in ipn]
        for cam in cams:
            p = read_params(cam)
            keys.append(tuple(round(float((p.get(k) or {}).get("value") or 0), 1) for k in PARAMS))
        same = len(set(keys)) == 1
        saved = []
        for nm, cam, k in zip(names, cams, keys):
            idn = identity(cam)
            rate = resulting_rate(cam) or k[2]
            fn = pfs_name(idn["model"], job.get("frames") or rig.frames, k[0], rate, job.get("speed"))
            if not same:
                fn = fn[:-4] + f"_{nm}.pfs"
            path = os.path.join(job["folder"], fn)
            pylon.FeaturePersistence.Save(path, cam.GetNodeMap())
            saved.append(path)
            if same:
                break
        note = f"<br>{'、'.join(sorted(ipn))} 沒有存{IP_SKIP}" if ipn else ""
        return dict(msg=("6 支設定相同，" if same else "各支設定不同，各存一個：") + "已存：<br>" + "<br>".join(saved) + note)

    if kind == "load_pfs":
        pause()
        out = []
        try:
            for i, (nm, cam) in enumerate(zip(names, cams)):
                if nm in ipn:
                    out.append(f"{nm} 略過{IP_SKIP}")
                    continue
                try:
                    pylon.FeaturePersistence.Load(job["path"], cam.GetNodeMap(), True)
                    out.append(f"{nm} ✓")
                except genicam.GenericException as e:
                    out.append(f"<span style='color:#ff7b72'><b>{nm} 載入失敗：{short_err(e)}</b></span>")
                rig._apply_mode(i)            # 觸發方式、封包大小回到本程式需要的狀態
        finally:
            resume()
        return dict(data=snapshot(with_id=False), refresh=True,
                    msg=f"已載入 {os.path.basename(job['path'])}（本次有效；要保留請按「存進相機」）：" + "、".join(out))

    if kind == "write_identity":
        # 要先放開相機（IP 設定廣播只對沒被開著的相機有效）；寫完程式會自動重開，新名稱 / IP 才會生效
        # iPORT（L803K）：pylon 看不到，改走相機工具的 provision（GVCP 寫 0x00E8 名稱＋永久 IP，讀回核對）
        plan = []
        for r in job["rows"]:
            idn = identity(cams[names.index(r["cam"])])
            if r["cam"] in ipn:
                plan.append((r, idn, "255.255.255.0"))     # provision 固定 /24
                continue
            mask = str(ipaddress.ip_network(idn["iface_net"]).netmask) if idn["iface_net"] else "255.255.255.0"
            plan.append((r, idn, mask))
        rig.close()
        out, ok_all = [], True
        for r, idn, mask in plan:
            if r["cam"] in ipn:
                ok, m = write_iport_identity(idn, r["name"], r["ip"])
            else:
                ok, m = broadcast_identity(idn["mac_raw"], r["name"], r["ip"], mask)
            ok_all &= ok
            out.append(f"{r['cam']} → {r['name']}，永久 IP {r['ip']}/{mask}："
                       + ("讀回一致 ✓" if ok else f"<span style='color:#ff7b72'><b>失敗：{m}</b></span>"))
        return dict(restart=True, ok=ok_all,
                    msg=("已寫入相機（斷電保留）。" if ok_all else "<span style='color:#ff7b72'><b>部分寫入失敗</b></span>。")
                    + "<br>" + "<br>".join(out))
    return dict(error=f"未知工作 {kind}")
