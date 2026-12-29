#!/usr/bin/env python3
"""光學調機工具 v2 — 支援任何 GigE Vision 相機（最多 6 台同時）。

支援機型：Basler raL8192-12gm（原生 GigE）、L803K（經 iPORT CL-GigE）、
OPT 等任何 GigE Vision / GenICam 相機 —— Gain/曝光/行率等參數從相機
自己的 GenICam XML 解出（genicam_client.py），不寫死任何機型。

零相依：標準庫 http.server + 自製 GVCP/GVSP（WRITEREG 路徑）。
桌面圖示雙擊 → 本機伺服器(127.0.0.1:8765) → 自動開瀏覽器。

用法：
  python3 cam_align.py           # 啟動並開瀏覽器
  python3 cam_align.py --test    # 無 GUI 自我測試
"""
import argparse
import io
import ipaddress
import signal
import json
import os
from pathlib import Path
import socket
import struct
import subprocess
import sys
import subprocess
import threading
import time
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse, parse_qs

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from gvcp_setip import REG_CCP, Gvcp  # noqa: E402
import provision  # noqa: E402
from gvcp_discover import discover as gvcp_discover  # noqa: E402
from genicam_client import GevDevice, CURATED, READONLY  # noqa: E402
from l800_serial import attach as l800_attach, set_line_rate_hz  # noqa: E402
from PIL import Image  # noqa: E402

# GigE Vision bootstrap（所有相機一致）
REG_SCP0, REG_SCPS0, REG_SCDA0 = 0x0D00, 0x0D04, 0x0D18
REG_HB_TIMEOUT = 0x0938           # GevHeartbeatTimeout（ms）；取一張最久 4s 不送心跳 → 工作期間拉長
HB_TIMEOUT_MS = 10000
DO_NOT_FRAGMENT = 0x40000000
GVSP_LEADER, GVSP_TRAILER, GVSP_PAYLOAD = 1, 2, 3

PORT = 8765
MAX_CAMS = 6
UI_DIR = Path(__file__).resolve().parent.parent.parent / 'assets' / 'ui'
UI_FILES = {
    'cfaoi-ui.css': 'text/css; charset=utf-8',
    'cfaoi-ui.js': 'text/javascript; charset=utf-8',
    'icons.svg': 'image/svg+xml',
    'fonts/BarlowSemiCondensed-Medium.ttf': 'font/ttf',
    'fonts/BarlowSemiCondensed-Bold.ttf': 'font/ttf',
}
COLORS = ['#4fc3f7', '#ffb74d', '#81c784', '#e57373', '#ba68c8', '#fff176']
# speed_mm_s：平台速度（mm/s）。只用來算「Y 每行 µm」＝ 速度 ÷ 行頻，不會寫進相機。
CFG = {'row': 0.5, 'interval': 0.3, 'speed_mm_s': 0.0}
CFG_LOCK = threading.Lock()
ORIENT_STORE = os.path.expanduser('~/.config/cam_align/orient.json')


def load_orients():
    try:
        with open(ORIENT_STORE) as f:
            return json.load(f)
    except Exception:
        return {}


def save_orient(mac, orient):
    os.makedirs(os.path.dirname(ORIENT_STORE), exist_ok=True)
    d = load_orients()
    d[mac] = orient
    with open(ORIENT_STORE, 'w') as f:
        json.dump(d, f)


def transform_img(img, orient):
    """依安裝方向轉顯示影像：先鏡像再順時針旋轉。"""
    if orient.get('flip'):
        img = img.transpose(Image.FLIP_LEFT_RIGHT)
    rot = orient.get('rot', 0) % 360
    if rot == 90:
        img = img.transpose(Image.ROTATE_270)   # PIL ROTATE_* 為逆時針
    elif rot == 180:
        img = img.transpose(Image.ROTATE_180)
    elif rot == 270:
        img = img.transpose(Image.ROTATE_90)
    return img


def display_to_source(fx, fy, orient):
    """顯示座標(比例) -> 感測器座標(比例)，transform_img 的逆映射。"""
    rot = orient.get('rot', 0) % 360
    if rot == 90:
        x, y = fy, 1 - fx
    elif rot == 180:
        x, y = 1 - fx, 1 - fy
    elif rot == 270:
        x, y = 1 - fy, fx
    else:
        x, y = fx, fy
    if orient.get('flip'):
        x = 1 - x
    return x, y


def iface_addrs():
    out = subprocess.run(['ip', '-o', '-4', 'addr'], capture_output=True, text=True).stdout
    res = {}
    for line in out.splitlines():
        f = line.split()
        name, cidr = f[1], f[3]
        if name == 'lo' or name.startswith(('tailscale', 'docker', 'virbr')):
            continue
        ip, pfx = cidr.split('/')
        res.setdefault(name, []).append((ip, int(pfx)))
    return res


def pick_src(addrs, devip):
    d = ipaddress.ip_address(devip)
    for ip, pfx in addrs:
        if d in ipaddress.ip_network(f'{ip}/{pfx}', strict=False):
            return ip
    return None


class SerialFeat:
    """L803K 經 CL 序列埠的參數，介面上與 GenICam 參數同樣操作。"""

    def __init__(self, name, unit, vmin, vmax, inc, getter, setter, access='RW'):
        self.name, self.unit = name, unit
        self.kind, self.access = 'float', access
        self.vmin, self.vmax, self.inc = vmin, vmax, inc
        self.entries = {}
        self._get, self._set = getter, setter

    def as_dict(self):
        return dict(name=self.name, kind=self.kind, access=self.access,
                    min=self.vmin, max=self.vmax, inc=self.inc,
                    unit=self.unit, entries={})


class Cam:
    """一台相機：GenICam 裝置 + worker + 統計。"""

    def __init__(self, info):
        self.info = info                   # ip/mac/model/version/iface/srcip/reachable
        self.ip = info['ip']
        self.dev = GevDevice(info['iface'], info['srcip'], self.ip)
        self.gvcp_lock = threading.RLock()  # worker 與設定 API 共用同一 GVCP socket
        self.feats = None                   # key -> (label, Feature)
        self.ctrl = {}
        self.feat_err = ''
        self.worker = None
        self.lock = threading.Lock()
        self.latest = None                  # (seq, bytes, w, h)
        self.seq = 0
        self.stats = {'dur_ms': 0, 'lost': 0, 'complete': 100.0, 'mean': 0, 'frames': 0, 'err': ''}
        self.packet = 9000
        self.orient = load_orients().get(info['mac'], {'rot': 0, 'flip': False})
        self.serial = None                  # (bridge, L800) —— L803K 序列埠
        self.attach_busy = False

    def _attach_serial(self, feats):
        """iPORT 機型：經 CL 序列埠把 L803K 的 Gain/曝光/行率 變成一般參數。
        全程持 gvcp_lock（與 worker 共用同一 socket，不加鎖會交錯收發）；
        CCP 只在無人持有時暫取，worker 取像中則沿用它的控制權、絕不釋放。"""
        g = self.dev.g
        with self.gvcp_lock:
            live = self.running()
            if not live:
                r = g.write_reg(self.ip, [(REG_CCP, 2)])
                if r is None or r[0] != 0:
                    raise RuntimeError('取得控制權失敗（eBUS Player 開著？）')
            try:
                br, cam = l800_attach(g, self.ip, self.info['srcip'])
                gmin, gmax = cam.gain_limits()
                emin, emax = cam.expo_limits()
                pmin, pmax = cam.line_period_limits()
            finally:
                if not live:
                    g.write_reg(self.ip, [(REG_CCP, 0)])
        self.serial = (br, cam)
        feats['gain'] = ('增益 Gain', SerialFeat(
            'L800 Gain (CL 序列)', 'dB', round(gmin, 2), round(gmax, 2), 0.1,
            cam.gain_db, cam.set_gain_db))
        feats['expo'] = ('曝光 Exposure', SerialFeat(
            'L800 ExposureTime (CL 序列)', 'µs', round(emin, 2), round(emax, 2), 1.0,
            cam.expo_us, cam.set_expo_us))
        # 上限用 L803k 規格值：Absolute Min 是動態的（受目前曝光牽制），
        # 用它當上限會誤導；實際 clamp 交給 set_line_rate_hz（會先收曝光）
        feats['lrate'] = ('行率 LineRate', SerialFeat(
            'L800 LineRate (CL 序列)', 'Hz', round(1e6 / pmax), 14100, 100,
            lambda: 1e6 / cam.line_period_us(),
            lambda v: set_line_rate_hz(cam, v)))
        # L803K 沒有 ResultingLineRate 節點；行週期讀回來就是相機夾完的實際值
        feats['rlrate'] = ('實際行頻', SerialFeat(
            'L800 行週期讀回換算 (CL 序列)', 'Hz', None, None, None,
            lambda: 1e6 / cam.line_period_us(), None, access='RO'))

    def load_features(self):
        try:
            with self.gvcp_lock:
                if 'iPORT' in self.info.get('model', ''):
                    _sanitize_iport(self)     # 鎖內消毒，避免與其他執行緒搶 socket
                self.dev.load()
                feats = {}
                for key, label, names in CURATED + READONLY:
                    f = self.dev.resolve_first(names)
                    if f is not None:
                        feats[key] = (label, f)
                for n in ('AcquisitionMode', 'AcquisitionStart', 'AcquisitionStop',
                          'AcquisitionFrameCount', 'TLParamsLocked', 'PixelFormat',
                          'Width', 'Height'):
                    f = self.dev.resolve(n)
                    if f is not None:
                        self.ctrl[n] = f
            if 'gain' not in feats and 'iPORT' in self.info.get('model', ''):
                try:
                    self._attach_serial(feats)
                except Exception as e:
                    self.feat_err = f'序列埠附掛失敗: {e}'
            self.feats = feats               # 附掛完成後才發佈（ready 才轉真）
        except Exception as e:
            self.feat_err = str(e)

    def kick_reattach(self):
        """背景重試序列附掛（開設定視窗時自動觸發）。冪等。"""
        if self.attach_busy or not self.ready() or 'gain' in self.feats \
                or 'iPORT' not in self.info.get('model', ''):
            return False
        self.attach_busy = True

        def run():
            try:
                feats = dict(self.feats)
                self._attach_serial(feats)
                self.feats = feats
                self.feat_err = ''
            except Exception as e:
                self.feat_err = f'序列埠附掛失敗: {e}'
            finally:
                self.attach_busy = False
        threading.Thread(target=run, daemon=True).start()
        return True

    def ready(self):
        return self.feats is not None

    def running(self):
        return bool(self.worker and self.worker.is_alive())

    def list_features(self):
        out = []
        if not self.ready():
            return out
        with self.gvcp_lock:
            for key, (label, f) in self.feats.items():
                try:
                    if isinstance(f, SerialFeat):
                        v = self._serial_op(f._get)
                    else:
                        v = self.dev.get(f)
                    if isinstance(v, float):
                        v = round(v, 2)
                except Exception:
                    v = None
                # GenICam 參數的上下限可能是公式（隨其他參數變動）→ 用 describe 取當下值
                d = f.as_dict() if isinstance(f, SerialFeat) else self.dev.describe(f)
                d.update(key=key, label=label, value=v)
                out.append(d)
        out.append(self._um_per_line(out))
        return [d for d in out if d]

    @staticmethod
    def _um_per_line(feats):
        """Y 每行（µm/行）＝ 平台速度 ÷ 行頻。純計算，不碰相機。

        行頻優先用「實際行頻」（相機夾完的值）；沒有就用設定值。
        平台速度沒填（0）就不顯示這一欄——寧可不給，也不要給一個錯的解析度。
        """
        with CFG_LOCK:
            speed = float(CFG.get('speed_mm_s') or 0.0)
        if speed <= 0:
            return None
        rate = None
        for key in ('rlrate', 'lrate'):
            d = next((x for x in feats if x.get('key') == key), None)
            if d and isinstance(d.get('value'), (int, float)) and d['value'] > 0:
                rate = float(d['value'])
                break
        if not rate:
            return None
        return dict(key='umline', label='Y 每行', name=f'平台 {speed:g} mm/s ÷ 行頻',
                    kind='float', access='RO', unit='µm/行', entries={},
                    min=None, max=None, inc=None, value=round(speed * 1000.0 / rate, 4))

    def save_userset(self):
        """把目前參數存進相機，當開機預設（Basler：UserSet1）。斷電保留。

        L803K 的參數在相機端、經 CL 序列埠設定，iPORT 的 UserSet 存的是 iPORT 自己的
        設定、不含相機參數 → 這種情況誠實回報做不到，不假裝成功。
        """
        if not self.ready():
            return False, '參數尚未載入'
        if any(isinstance(f, SerialFeat) for _, f in self.feats.values()):
            return False, ('這台的增益/曝光/行頻在 L803K 相機端（經 CL 序列埠），'
                           'iPORT 的 UserSet 只存 iPORT 自己的設定、存不到相機參數。'
                           '要做需要 L800k 手冊裡的儲存命令位址。')
        sel = self.dev.resolve('UserSetSelector')
        save = self.dev.resolve('UserSetSave')
        if sel is None or save is None:
            return False, '這台相機沒有 UserSet（XML 裡找不到 UserSetSelector / UserSetSave）'
        live = self.running()
        with self.gvcp_lock:
            if not live:
                self.dev.g.write_reg(self.ip, [(REG_CCP, 2)])
            try:
                ok, _ = self.dev.set(sel, 'UserSet1')
                if not ok:
                    return False, '選不到 UserSet1'
                self.dev.set(save, 1)          # command 節點：寫 1 = 執行
                # 開機預設指向 UserSet1（節點名兩種都有相機在用）
                for n in ('UserSetDefaultSelector', 'UserSetDefault'):
                    d = self.dev.resolve(n)
                    if d is not None:
                        self.dev.set(d, 'UserSet1')
                        break
            finally:
                if not live:
                    self.dev.g.write_reg(self.ip, [(REG_CCP, 0)])
        return True, ''

    def _serial_op(self, fn, *args):
        """序列埠操作需要 CCP；worker 執行中已持有（同 socket），否則暫取。
        韌體在 CCP 釋放時會清掉 message channel，因此每次都先 rearm。"""
        live = self.running()
        if not live:
            self.dev.g.write_reg(self.ip, [(REG_CCP, 2)])
        try:
            self.serial[0].rearm()
            return fn(*args)
        finally:
            if not live:
                self.dev.g.write_reg(self.ip, [(REG_CCP, 0)])

    def set_feature(self, key, value):
        if not self.ready() or key not in self.feats:
            return False, None, '此相機沒有這個參數'
        _, f = self.feats[key]
        with self.gvcp_lock:
            if isinstance(f, SerialFeat):
                try:
                    back = self._serial_op(f._set, float(value))
                    return True, round(back, 2), ''
                except Exception as e:
                    return False, None, str(e)
            live = self.running()
            if not live:                    # 無 worker 持有控制權 → 暫取
                self.dev.g.write_reg(self.ip, [(REG_CCP, 2)])
            try:
                ok, back = self.dev.set(f, value)
            finally:
                if not live:
                    self.dev.g.write_reg(self.ip, [(REG_CCP, 0)])
        return ok, back, '' if ok else '寫入被拒'


# ── 參數檔（.pfs 相容）────────────────────────────────────────────────────
# 光學人員的工具用 Basler pylon 的 .pfs（tab 分隔，可能有 {Selector=值} 中間欄）。
# 這裡沿用同一格式，讓兩邊的檔案能互通；L803K 走序列埠的參數 pylon 沒有對應節點，
# 另外用 "# cam_align-serial" 註解行帶著走（pylon 會當註解略過，我們讀得回來）。
PFS_HEADER = ('# {05D8C294-F295-4dfb-9D01-096BD04049F4}\n'
              '# GenApi persistence file (version 3.5.0)\n')
SERIAL_TAG = '# cam_align-serial'


def pfs_dump(cam):
    """把一台相機目前的參數輸出成 .pfs 相容文字。"""
    lines = [PFS_HEADER.rstrip('\n'),
             f'# cam_align 匯出 {time.strftime("%Y-%m-%d %H:%M:%S")} '
             f'{cam.info.get("user_id") or ""} {cam.info.get("model", "")} '
             f'{cam.info.get("serial", "")}'.rstrip()]
    for d in cam.list_features():
        if d['access'] == 'RO' or d['value'] is None:
            continue                       # 唯讀回讀值不寫進檔案，載入時沒意義
        if d['name'].startswith('L800 '):
            lines.append(f'{SERIAL_TAG}\t{d["key"]}\t{d["value"]}')
        else:
            lines.append(f'{d["name"]}\t{d["value"]}')
    return '\n'.join(lines) + '\n'


def pfs_parse(text):
    """.pfs 文字 → [(節點名或 serial key, 值字串, 是否序列埠參數)]。"""
    out = []
    for raw in text.splitlines():
        line = raw.rstrip('\n')
        if line.startswith(SERIAL_TAG):
            parts = line.split('\t')
            if len(parts) >= 3:
                out.append((parts[1].strip(), parts[-1].strip(), True))
            continue
        if not line.strip() or line.lstrip().startswith('#'):
            continue
        parts = [x for x in line.split('\t') if x != '']
        if len(parts) < 2:
            continue
        out.append((parts[0].strip(), parts[-1].strip(), False))
    return out


def pfs_apply(cam, text):
    """把參數檔套到一台相機。回傳 (套用清單, 略過清單)。

    只套 cam_align 管得到的那幾個參數；.pfs 裡其他上百個節點一律略過並列出來，
    不假裝整份都吃下去了。
    """
    if not cam.ready():
        return [], [('(全部)', '參數尚未載入')]
    # 節點名 → 我們的 key（用相機自己解出來的節點名比對，不寫死機型）
    by_node = {}
    for d in cam.list_features():
        if d['access'] != 'RO' and not d['name'].startswith('L800 '):
            by_node[d['name'].lower()] = d['key']
    done, skipped = [], []
    for name, val, is_serial in pfs_parse(text):
        key = name if is_serial else by_node.get(name.lower())
        if not key or key not in (cam.feats or {}):
            skipped.append((name, '這台沒有這個參數'))
            continue
        ok, back, err = cam.set_feature(key, val)
        (done if ok else skipped).append((name, back if ok else (err or '寫入被拒')))
    return done, skipped


# ── 尺規分析（選擇性相依：numpy + OpenCV）────────────────────────────────
# 演算法整包來自光學人員的「多模組一鍵取像」，原封不動搬進 ruler_analysis.py。
# 這裡只負責：把 cam_align 的畫面接成它要的 numpy 影像、把結果轉成 JSON。
# 沒裝 numpy/cv2 就只是少了這塊，核心取像調機不受影響（FAB 離線不新增硬相依）。
_RA = [None]        # [模組 or False]


def ruler_mod():
    if _RA[0] is None:
        try:
            sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
            import ruler_analysis
            _RA[0] = ruler_analysis
        except Exception:
            _RA[0] = False
    return _RA[0] or None


def _as_img(frame):
    """cam_align 的 (seq, bytes, w, h) → numpy uint8 影像。"""
    import numpy as np
    _, data, w, h = frame
    return np.frombuffer(data, np.uint8)[:w * h].reshape(h, w)


def collect_rig():
    """目前畫面上每台相機的最新一張影像 + 分析要用的參數。

    回傳 (images{名稱: img}, order[名稱], line_rates{名稱: Hz}, missing[名稱])。
    名稱用 CCD 編號（操作員看的是編號，不是 IP）。
    """
    images, order, rates, missing = {}, [], {}, []
    with STATE_LOCK:
        cams = list(CAMS.values())
    cams.sort(key=lambda c: (c.info.get('user_id') or '~', c.ip))
    for c in cams:
        name = c.info.get('user_id') or c.ip
        with c.lock:
            f = c.latest
        if not f:
            missing.append(name)
            continue
        images[name] = _as_img(f)
        order.append(name)
        d = next((x for x in c.list_features() if x.get('key') in ('rlrate', 'lrate')
                  and isinstance(x.get('value'), (int, float))), None)
        if d:
            rates[name] = float(d['value'])
    return images, order, rates, missing


def api_analyze(body):
    ra = ruler_mod()
    if ra is None:
        return {'err': '這台沒有 numpy / OpenCV，尺規分析不能用（核心取像不受影響）'}
    images, order, rates, missing = collect_rig()
    if not order:
        return {'err': '沒有任何畫面可以分析——先按「全部開始」取像', 'missing': missing}
    with CFG_LOCK:
        speed = float(CFG.get('speed_mm_s') or 0.0)
    unit = body.get('unit_mm')
    try:
        res = ra.analyze_rig(images, order,
                             speed_mm_s=(speed or None),
                             line_rates=(rates or None),
                             unit_override_mm=(float(unit) if unit else None))
        out = _json_safe(ra.result_to_dict(res))
    except Exception as e:
        return {'err': f'分析失敗：{e}'}
    ANALYSIS[0] = (time.time(), out)
    return {'ok': True, 'result': out, 'missing': missing,
            'speed_mm_s': speed, 'cams': len(order),
            'note': ('' if speed > 0 else
                     '平台速度沒填 → Y 方向（掃描方向）的長度算不出來，只有 X 方向的結果。')}


def _json_safe(o):
    """把 NaN / Inf 換成 None。

    分析結果裡「算不出來」是正常的（例：合成或無結構的畫面對焦分數是 NaN），
    但 json.dumps 會輸出裸 NaN，瀏覽器 JSON.parse 直接丟例外 → 整頁掛掉。
    """
    if isinstance(o, float):
        return None if (o != o or o in (float('inf'), float('-inf'))) else o
    if isinstance(o, dict):
        return {k: _json_safe(v) for k, v in o.items()}
    if isinstance(o, (list, tuple)):
        return [_json_safe(v) for v in o]
    return o


ANALYSIS = [None]       # (時間, 結果 dict)


class Worker(threading.Thread):
    """SingleFrame 快照輪詢；GVCP 控制與設定 API 共用 cam.dev 同一 socket。"""

    def __init__(self, cam):
        super().__init__(daemon=True)
        self.cam = cam
        self.stop_flag = threading.Event()
        self.rx = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.rx.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 32 * 1024 * 1024)
        self.rx.bind((cam.info['srcip'], 0))
        self.rx.settimeout(0.5)
        self.orig = {}

    def _cmd(self, name):
        f = self.cam.ctrl.get(name)
        return bool(f) and self.cam.dev.set(f, None)[0]

    def _setup(self):
        c = self.cam
        if not c.info.get('reachable', True):
            raise RuntimeError('主機無同網段位址')
        if not c.ready():
            raise RuntimeError(c.feat_err or '參數載入中，稍候再按開始')
        g = c.dev.g
        r = g.write_reg(c.ip, [(REG_CCP, 2)])
        if r is None:
            raise RuntimeError('裝置沒回應')
        if r[0] != 0:
            raise RuntimeError('取得控制權失敗（被其他軟體占用？例如產線 Grab → 按上方「暫停產線 Grab」）')
        # 取一張最久 4 秒不送心跳，超過多數相機預設的 3 秒心跳逾時 → 工作期間拉長到 10 秒、結束還原
        hb = g.read_reg(c.ip, REG_HB_TIMEOUT)
        if hb is not None:
            self.orig['hb'] = hb[0]
            g.write_reg(c.ip, [(REG_HB_TIMEOUT, HB_TIMEOUT_MS)])
        for n in ('AcquisitionMode', 'PixelFormat', 'TLParamsLocked'):
            f = c.ctrl.get(n)
            if f and f.kind != 'command':
                try:
                    self.orig[n] = c.dev.get(f)
                except Exception:
                    pass
        b = g.read_reg(c.ip, REG_SCP0, REG_SCPS0, REG_SCDA0)
        if b is None:
            raise RuntimeError('讀 bootstrap 失敗')
        self.orig['scp'], self.orig['scps'], self.orig['scda'] = b
        pf = c.ctrl.get('PixelFormat')
        if pf and pf.entries and self.orig.get('PixelFormat') != 'Mono8' \
                and 'Mono8' in pf.entries:
            c.dev.set(pf, 'Mono8')          # 顯示假設 8-bit
        am = c.ctrl.get('AcquisitionMode')
        if am and am.entries:
            if 'SingleFrame' in am.entries:
                c.dev.set(am, 'SingleFrame')
            elif 'MultiFrame' in am.entries:
                c.dev.set(am, 'MultiFrame')
                fc = c.ctrl.get('AcquisitionFrameCount')
                if fc:
                    c.dev.set(fc, 1)
        tl = c.ctrl.get('TLParamsLocked')
        if tl:
            c.dev.set(tl, 1)
        port = self.rx.getsockname()[1]
        g.write_reg(c.ip, [(REG_SCPS0, DO_NOT_FRAGMENT | c.packet)])
        g.write_reg(c.ip, [(REG_SCDA0,
                            struct.unpack('>I', socket.inet_aton(c.info['srcip']))[0])])
        g.write_reg(c.ip, [(REG_SCP0, (self.orig['scp'] & ~0xFFFF) | port)])
        w = c.ctrl.get('Width')
        if w and not c.dev.get(w):
            raise RuntimeError('Width=0（相機端無訊號）')

    def _teardown(self):
        c = self.cam
        with c.gvcp_lock:
            self._cmd('AcquisitionStop')
            tl = c.ctrl.get('TLParamsLocked')
            if tl and 'TLParamsLocked' in self.orig:
                try:
                    c.dev.set(tl, self.orig['TLParamsLocked'])
                except Exception:
                    pass
            for n in ('AcquisitionMode', 'PixelFormat'):
                f = c.ctrl.get(n)
                if f and self.orig.get(n) is not None:
                    try:
                        c.dev.set(f, self.orig[n])
                    except Exception:
                        pass
            if 'scp' in self.orig:
                g = c.dev.g
                g.write_reg(c.ip, [(REG_SCPS0, self.orig['scps'])])
                g.write_reg(c.ip, [(REG_SCP0, self.orig['scp'])])
                g.write_reg(c.ip, [(REG_SCDA0, self.orig['scda'])])
            if 'hb' in self.orig:
                c.dev.g.write_reg(c.ip, [(REG_HB_TIMEOUT, self.orig['hb'])])
            c.dev.g.write_reg(c.ip, [(REG_CCP, 0)])
        self.rx.close()

    def _grab_one(self, timeout=4.0):
        c = self.cam
        try:
            while True:
                self.rx.recv(16384)
        except (socket.timeout, BlockingIOError):
            pass
        with c.gvcp_lock:
            if not self._cmd('AcquisitionStart'):
                c.stats['err'] = 'AcquisitionStart 失敗'
                return None
        t0 = time.time()
        parts, maxpid, done = {}, 0, False
        w = h = 0
        while time.time() < t0 + timeout:
            try:
                pkt = self.rx.recv(c.packet + 64)
            except socket.timeout:
                continue
            parsed = parse_gvsp(pkt)
            if parsed is None:
                continue
            fmt, pid, body = parsed
            if fmt == GVSP_LEADER:
                w, h = struct.unpack('>II', body[16:24])
            elif fmt == GVSP_PAYLOAD:
                parts[pid] = body
                maxpid = max(maxpid, pid)
            elif fmt == GVSP_TRAILER:
                done = True
                break
        if not done or not w:
            return None
        data = b''.join(parts[i] for i in sorted(parts))
        expect = w * h
        # 完整度 = 實收影像 bytes / 應有 bytes（舊的 maxpid-len(parts) 漏算尾端遺失）。
        # Camera Link 資料腳接觸不良 = 隨機缺行 → 完整度 < 99.5%（cl_health.py 同判準）
        complete = min(100.0, 100.0 * len(data) / max(1, expect))
        data = (data + b'\x00' * expect)[:expect]
        return data, w, h, maxpid - len(parts), time.time() - t0, complete

    def run(self):
        c = self.cam
        try:
            with c.gvcp_lock:
                self._setup()
        except Exception as e:
            c.stats['err'] = str(e)
            try:
                self._teardown()
            except Exception:
                pass
            return
        last_hb = time.time()
        fell_back = False
        try:
            while not self.stop_flag.is_set():
                if time.time() - last_hb > 1.0:
                    with c.gvcp_lock:
                        c.dev.g.read_reg(c.ip, REG_CCP)   # heartbeat（同 socket 才有效）
                    last_hb = time.time()
                r = self._grab_one()
                if r is None:
                    if not fell_back and c.packet > 1500:
                        fell_back = True                  # jumbo 不通 → 自動降 1500
                        c.packet = 1500
                        with c.gvcp_lock:
                            c.dev.g.write_reg(c.ip, [(REG_SCPS0,
                                                      DO_NOT_FRAGMENT | 1500)])
                        c.stats['err'] = '9000 逾時，已改用 1500'
                        continue
                    c.stats['err'] = c.stats['err'] or '取像逾時'
                    continue
                data, w, h, lost, dur, complete = r
                sample = data[::997]
                mean = sum(sample) / max(1, len(sample))
                with c.lock:
                    c.seq += 1
                    c.latest = (c.seq, data, w, h)
                    c.stats.update(dur_ms=round(dur * 1000), lost=lost, complete=round(complete, 2),
                                   mean=round(mean, 1), err='',
                                   frames=c.stats['frames'] + 1)
                with CFG_LOCK:
                    iv = CFG['interval']
                self.stop_flag.wait(iv)
        finally:
            self._teardown()


def parse_gvsp(pkt):
    """GVSP 封包 → (fmt, packet_id, body)；不是有效資料封包回 None。

    表頭長度依 ID 型式而不同：標準 ID 8 bytes、擴充 ID 20 bytes。trailer 本體只有
    8 bytes → 標準 ID 的 trailer 整包僅 16 bytes。舊碼一律要求 >=20 會把它丟掉，
    raL8192（標準 ID）因此永遠等不到 trailer = 「取像逾時」；iPORT 走擴充 ID 才沒踩到。
    """
    if len(pkt) < 8:
        return None
    st = struct.unpack('>H', pkt[:2])[0]
    # 0x4xxx 為 GEV 警告類狀態（如 Extended Status Codes 開啟時的 0x4008），資料有效
    if st != 0 and (st & 0xC000) != 0x4000:
        return None
    if pkt[4] & 0x80:                      # 擴充 ID
        if len(pkt) < 20:
            return None
        return pkt[4] & 0x0F, struct.unpack('>I', pkt[16:20])[0], pkt[20:]
    return pkt[4] & 0x0F, int.from_bytes(pkt[5:8], 'big'), pkt[8:]


def _sanitize_iport(cam):
    """清掉先前 session 硬殺留下的事件/序列殘設定（否則韌體對著
    已關閉的埠重送事件，累積會把 GVCP 服務打掛）。只在 CCP 空閒時做。"""
    g = cam.dev.g
    try:
        ccp = g.read_reg(cam.ip, REG_CCP)
        if ccp is None or ccp[0] != 0:
            return
        if g.write_reg(cam.ip, [(REG_CCP, 2)]) is None:
            return
        for reg, val in ((0x00016000, 0),    # Bulk0 事件通知關
                         (0x0B00, 0),        # message channel port 歸零
                         (0x20017830, 0)):   # loopback 關
            g.write_reg(cam.ip, [(reg, val)])
        g.write_reg(cam.ip, [(REG_CCP, 0)])
    except Exception:
        pass


CAMS = {}
STATE_LOCK = threading.Lock()
LAST_SEEN = [time.time()]     # 最近一次收到頁面請求
LAST_TICK = [0.0]             # 最近一次 /api/status（頁面 tick 心跳）
BYE_AT = [None]               # 頁面明確關閉的時間


INVENTORY = {}                # mac -> 掃描到的所有裝置（不限 MAX_CAMS；裝置設定用）
IDLE_RELEASE_S = 15             # 沒有頁面心跳多久就釋放相機（秒）
GRAB_PAUSED = [False]         # 本工具暫停了產線 Grab → 關閉時自動恢復


def _probe_busy(info):
    """讀 CCP：非 0 = 已有程式取得控制權（產線 Grab / pylon Viewer / eBUS Player…）。跨網段讀不到 → None。"""
    if not info.get('reachable'):
        info['busy'] = None
        return
    try:
        g = Gvcp(info['iface'], info['srcip'])
        r = g.read_reg(info['ip'], REG_CCP)
        g.s.close()
        info['busy'] = None if r is None else bool(r[0])
    except Exception:
        info['busy'] = None


def _fix_user_id(info):
    """CCD 名稱以暫存器 0x00E8–0x00F7 為準，不信 DISCOVERY_ACK 裡的那一份。

    實測（2026-12-03，iPORT CL-GigE PT01 韌體 1.03.03.109）：暫存器裡寫的是 CCD53
    （0x43434435 0x33000000 = "CCD5" "3"），但它在 DISCOVERY_ACK 的同一個欄位回的是
    "5DCC" —— 每 4 bytes 被反過來放。Basler 回的是對的，所以不是我們解析錯，是這台
    韌體的廣播回應跟暫存器不一致。

    名稱就是操作員唯一認得的身分（docs：只告訴操作員 CCD 編號），顯示錯等於指錯相機，
    所以連得到的裝置一律回頭讀暫存器覆蓋。讀不到就維持廣播給的值。
    """
    if not info.get('reachable'):
        return
    try:
        g = Gvcp(info['iface'], info['srcip'])
        vals = g.read_reg(info['ip'], *[0x00E8 + 4 * i for i in range(4)])
        name = provision.unpack_name(vals) if vals else ''
    except Exception:
        return
    if name and name != info.get('user_id'):
        info['user_id_raw'] = info.get('user_id', '')
        info['user_id'] = name


def do_discover():
    found = {}
    ifmap = iface_addrs()
    for _ in range(2):
        for ifname, addrs in ifmap.items():
            try:
                for ip, info in gvcp_discover(ifname, addrs[0][0]).items():
                    src = pick_src(addrs, ip)
                    found[ip] = dict(ip=ip, mac=info['mac'], version=info['version'],
                                     model=(info['model'].strip() or '未知型號'),
                                     manufacturer=info.get('manufacturer', ''),
                                     serial=info.get('serial', ''), user_id=info.get('user_id', ''),
                                     subnet=info.get('subnet', ''),
                                     kind=provision.camera_kind(info['model'], info.get('manufacturer', '')),
                                     iface=ifname, srcip=src or addrs[0][0],
                                     reachable=src is not None)
            except Exception:
                pass
    for info in found.values():
        _fix_user_id(info)
    with STATE_LOCK:
        running = {c.info['mac'] for c in CAMS.values() if c.running()}
    probes = [threading.Thread(target=_probe_busy, args=(i,)) for i in found.values()
              if i['mac'] not in running]
    for t in probes:
        t.start()
    for t in probes:
        t.join(timeout=3)
    with STATE_LOCK:
        INVENTORY.clear()
        for info in found.values():
            INVENTORY[info['mac']] = dict(info)
        for ip in list(CAMS):
            if ip not in found and not CAMS[ip].running():
                del CAMS[ip]
        for ip, info in sorted(found.items())[:MAX_CAMS]:
            old = CAMS.get(ip)
            if old and not old.running() and (old.info.get('iface'), old.info.get('srcip')) \
                    != (info['iface'], info['srcip']):
                del CAMS[ip]            # 主機網口位址變了（例如剛補上同網段 IP）→ 舊 socket 綁錯來源，重建
            if ip not in CAMS:
                cam = Cam(info)
                CAMS[ip] = cam
                threading.Thread(target=cam.load_features, daemon=True).start()
            else:
                CAMS[ip].info.update(info)
    return list(CAMS.values())


def start_cams(ips):
    started = []
    with STATE_LOCK:
        for ip in ips:
            c = CAMS.get(ip)
            if not c or c.running():
                continue
            c.stats['err'] = ''
            c.worker = Worker(c)
            c.worker.start()
            started.append(ip)
    return started


def stop_cams():
    with STATE_LOCK:
        ws = [c.worker for c in CAMS.values() if c.worker]
    for w in ws:
        if w.is_alive():
            w.stop_flag.set()
    for w in ws:
        w.join(timeout=8)


def api_provision(body):
    """裝置設定：命名 CCDnn + persistent IP（規則同 grab 的 cam_provision / iport_provision）。"""
    with STATE_LOCK:
        if any(c.running() for c in CAMS.values()):
            return {'ok': False, 'log': ['請先按「停止」再設定（取像中不能改 IP/名稱）']}
        dev = INVENTORY.get((body.get('mac') or '').lower())
        others = list(INVENTORY.values())
    if not dev:
        return {'ok': False, 'log': ['找不到這台（先按「掃描相機」）']}
    ccd = (body.get('ccd') or '').strip().upper()
    ip = (body.get('ip') or '').strip()
    # 名稱規則只在「要靠規則推 IP」時才強制 CCDnn。
    # 調機站的相機叫 M6_3 這種（模組_序號，光學人員的命名），自己指定 IP 時不該被擋下來
    # ——否則換網段之後連搬都搬不了。grab 綁身分看的是 DeviceUserID，名稱格式由上層決定。
    if not ip:
        try:
            ip = provision.default_ip(dev.get('kind', ''), provision.parse_ccd(ccd))
        except ValueError as e:
            return {'ok': False, 'log': [f'{e}（或直接指定 IP，名稱就不限 CCDnn）']}
    elif not ccd:
        return {'ok': False, 'log': ['要給名稱']}
    if not provision.valid_ip(ip):
        return {'ok': False, 'log': [f'IP 不合法：{ip}']}
    err = provision.check_conflicts(others, dev['mac'], ccd, ip)
    if err:
        return {'ok': False, 'log': ['✗ ' + err]}
    addrs = iface_addrs().get(dev['iface'], [])
    src = pick_src(addrs, ip)
    if not src:
        return {'ok': False, 'log': [f'✗ 主機網卡 {dev["iface"]} 沒有 {ip} 所在網段的位址，改完會連不到'
                                     '（相機網卡應有 192.168.5.200/24 與 192.168.4.2/24）']}
    if dev.get('busy'):
        return {'ok': False, 'log': ['✗ 這台被其他程式使用中（產線 Grab？先按「暫停產線 Grab」）']}
    g = Gvcp(dev['iface'], src)
    try:
        ok, log = provision.provision(g, dev, ccd, ip)
    finally:
        g.s.close()
    if ok:
        do_discover()
    return {'ok': ok, 'log': log}


def api_grabsvc(action):
    """產線 Grab（cfaoi-grab 服務）暫停/恢復：調機時相機要讓給本工具（同時只能一個控制端）。
    靠 polkit 免密碼（install_linux_services.sh 安裝）；本工具暫停的，關閉時自動恢復。"""
    def state():
        inst = subprocess.run(['systemctl', 'cat', 'cfaoi-grab'], capture_output=True).returncode == 0
        act = subprocess.run(['systemctl', 'is-active', '-q', 'cfaoi-grab']).returncode == 0
        return {'installed': inst, 'active': act, 'paused_by_tool': GRAB_PAUSED[0]}
    if action in ('pause', 'resume'):
        verb = 'stop' if action == 'pause' else 'start'
        r = subprocess.run(['systemctl', '--no-ask-password', verb, 'cfaoi-grab'],
                           capture_output=True, text=True)
        out = state()
        if r.returncode != 0:
            out['err'] = (r.stderr or r.stdout).strip() or f'systemctl {verb} 失敗'
        else:
            GRAB_PAUSED[0] = action == 'pause'
            out['paused_by_tool'] = GRAB_PAUSED[0]
        return out
    return state()


def restore_grab():
    if GRAB_PAUSED[0]:
        print('恢復產線 Grab（本工具先前暫停的）')
        subprocess.run(['systemctl', '--no-ask-password', 'start', 'cfaoi-grab'])
        GRAB_PAUSED[0] = False


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def parse_request(self):
        ok = super().parse_request()
        if ok:
            LAST_SEEN[0] = time.time()
            if self.path.startswith('/api/status'):
                LAST_TICK[0] = time.time()     # 活頁面的心跳
            if self.path != '/api/bye':
                BYE_AT[0] = None          # 任何新請求都取消關閉倒數
        return ok

    def _json(self, obj, code=200):
        b = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header('Content-Type', 'application/json')
        self.send_header('Content-Length', str(len(b)))
        self.end_headers()
        self.wfile.write(b)

    def _img(self, img, fmt='JPEG'):
        buf = io.BytesIO()
        img.save(buf, fmt, quality=82)
        b = buf.getvalue()
        self.send_response(200)
        self.send_header('Content-Type', f'image/{fmt.lower()}')
        self.send_header('Content-Length', str(len(b)))
        self.send_header('Cache-Control', 'no-store')
        self.end_headers()
        self.wfile.write(b)

    def _latest(self, ip):
        c = CAMS.get(ip)
        if not c:
            return None
        with c.lock:
            return c.latest

    def do_GET(self):
        u = urlparse(self.path)
        q = {k: v[0] for k, v in parse_qs(u.query).items()}
        if u.path == '/':
            b = PAGE.encode()
            self.send_response(200)
            self.send_header('Content-Type', 'text/html; charset=utf-8')
            self.send_header('Content-Length', str(len(b)))
            self.send_header('Cache-Control', 'no-store')   # 永遠拿最新版頁面
            self.end_headers()
            self.wfile.write(b)
        elif u.path.startswith('/ui/') and u.path[4:] in UI_FILES:
            # 共用設計檔（repo 的 assets/ui；白名單）
            try:
                b = (UI_DIR / u.path[4:]).read_bytes()
            except OSError:
                self.send_error(404); return
            self.send_response(200)
            self.send_header('Content-Type', UI_FILES[u.path[4:]])
            self.send_header('Content-Length', str(len(b)))
            self.send_header('Cache-Control', 'max-age=300')
            self.end_headers()
            self.wfile.write(b)
        elif u.path == '/api/devices':
            with STATE_LOCK:
                devs = [dict(c.info, running=c.running(), ready=c.ready(),
                             feat_err=c.feat_err, color=COLORS[i % len(COLORS)],
                             packet=c.packet, orient=c.orient)
                        for i, c in enumerate(CAMS.values())]
            self._json(dict(devices=devs, cfg=CFG))
        elif u.path == '/api/inventory':
            with STATE_LOCK:
                live = {c.info['mac'] for c in CAMS.values()}
                inv = [dict(d, live=d['mac'] in live) for d in INVENTORY.values()]
            inv.sort(key=lambda d: (d.get('user_id') or '~', d['ip']))
            self._json({'devices': inv})
        elif u.path == '/api/grabsvc':
            self._json(api_grabsvc(''))
        elif u.path == '/api/status':
            out = {}
            with STATE_LOCK:
                cams = list(CAMS.values())
            for c in cams:
                with c.lock:
                    out[c.ip] = dict(c.stats, seq=c.seq, running=c.running(),
                                     ready=c.ready())
            self._json(out)
        elif u.path == '/api/features':
            c = CAMS.get(q.get('ip', ''))
            if not c:
                self._json({'err': 'no cam'}, 404)
                return
            note = ''
            if c.ready() and c.serial:
                note = ('Gain/曝光/行率 經 CL 序列埠直達 L803K 相機本體（設定存於相機）。'
                        '提高行率會自動把曝光收進允許範圍。')
            elif c.ready() and 'gain' not in c.feats and 'iPORT' in c.info['model']:
                c.kick_reattach()
                note = ('Gain/曝光 序列埠附掛中… 幾秒後重開此視窗即可。'
                        if c.attach_busy else
                        'CL 序列埠附掛失敗，關閉後重開此視窗會自動重試。')
            self._json({'ready': c.ready(), 'err': c.feat_err, 'cfg': dict(CFG),
                        'features': c.list_features(), 'note': note})
        elif u.path == '/api/frame':
            c = CAMS.get(q.get('ip', ''))
            f = self._latest(q.get('ip', ''))
            if not f or not c:
                self._json({'err': 'no frame'}, 404)
                return
            _, data, w, h = f
            img = transform_img(Image.frombytes('L', (w, h), data), c.orient)
            size = (420, 720) if (c.orient.get('rot', 0) % 360) in (90, 270) \
                else (720, 420)
            self._img(img.resize(size, Image.NEAREST))
        elif u.path == '/api/crop':
            c = CAMS.get(q.get('ip', ''))
            f = self._latest(q.get('ip', ''))
            if not f or not c:
                self._json({'err': 'no frame'}, 404)
                return
            _, data, w, h = f
            sx, sy = display_to_source(float(q.get('fx', .5)),
                                       float(q.get('fy', .5)), c.orient)
            rot = c.orient.get('rot', 0) % 360
            cw, ch = (300, 520) if rot in (90, 270) else (520, 300)
            x0 = max(0, min(max(0, w - cw), int(sx * w) - cw // 2))
            y0 = max(0, min(max(0, h - ch), int(sy * h) - ch // 2))
            crop = Image.frombytes('L', (w, h), data).crop(
                (x0, y0, min(w, x0 + cw), min(h, y0 + ch)))
            self._img(transform_img(crop, c.orient), 'PNG')
        elif u.path == '/api/overlay':
            ra = ruler_mod()
            c = CAMS.get(q.get('ip', ''))
            if ra is None or not c:
                self._json({'err': '沒有 numpy/OpenCV 或找不到相機'}, 404)
                return
            with c.lock:
                f = c.latest
            if not f:
                self._json({'err': 'no frame'}, 404)
                return
            try:
                img = _as_img(f)
                name = c.info.get('user_id') or c.ip
                cr = ra.analyze_camera(name, img)
                png = ra.overlay(img, cr)
                import numpy as np                       # noqa: F401
                ok, buf = __import__('cv2').imencode('.png', png)
                if not ok:
                    raise RuntimeError('疊圖編碼失敗')
                body = buf.tobytes()
            except Exception as e:
                self._json({'err': f'疊圖失敗：{e}'}, 500)
                return
            self.send_response(200)
            self.send_header('Content-Type', 'image/png')
            self.send_header('Content-Length', str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        elif u.path == '/api/paramfile':
            c = CAMS.get(q.get('ip', ''))
            if not c:
                self._json({'err': 'no cam'}, 404)
                return
            name = (c.info.get('user_id') or c.info.get('serial') or c.ip).replace('/', '_')
            body = pfs_dump(c).encode('utf-8')
            self.send_response(200)
            self.send_header('Content-Type', 'text/plain; charset=utf-8')
            self.send_header('Content-Disposition',
                             f'attachment; filename="{name}.pfs"')
            self.send_header('Content-Length', str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        elif u.path == '/api/profile':
            f = self._latest(q.get('ip', ''))
            if not f:
                self._json({'err': 'no frame'}, 404)
                return
            _, data, w, h = f
            with CFG_LOCK:
                row = min(h - 1, int(CFG['row'] * h))
            line = data[row * w:(row + 1) * w]
            step = max(1, w // 1632)
            self._json(dict(w=w, row=row, v=list(line[::step])))
        else:
            self._json({'err': 'not found'}, 404)

    def do_POST(self):
        n = int(self.headers.get('Content-Length') or 0)
        body = json.loads(self.rfile.read(n) or b'{}') if n else {}
        u = urlparse(self.path)
        if u.path == '/api/discover':
            with STATE_LOCK:
                busy = any(c.running() for c in CAMS.values())
            if busy:
                self._json({'err': '請先按「停止」再掃描'}, 409)
                return
            self._json({'devices': [c.info for c in do_discover()]})
        elif u.path == '/api/start':
            ips = body.get('ips') or list(CAMS)
            self._json({'started': start_cams(ips[:MAX_CAMS])})
        elif u.path == '/api/stop':
            stop_cams()
            self._json({'ok': True})
        elif u.path == '/api/set':
            tgt, key, val = body.get('ip'), body.get('key'), body.get('value')
            results = {}
            with STATE_LOCK:
                cams = list(CAMS.values())
            for c in cams:
                if tgt != '__all__' and c.ip != tgt:
                    continue
                if not c.ready() or key not in (c.feats or {}):
                    if tgt != '__all__':
                        results[c.ip] = dict(ok=False, err='此相機沒有這個參數')
                    continue
                ok, back, err = c.set_feature(key, val)
                results[c.ip] = dict(ok=ok, value=back, err=err)
            self._json({'results': results})
        elif u.path == '/api/orient':
            c = CAMS.get(body.get('ip', ''))
            if not c:
                self._json({'err': 'no cam'}, 404)
                return
            c.orient = {'rot': int(body.get('rot', 0)) % 360,
                        'flip': bool(body.get('flip', False))}
            save_orient(c.info['mac'], c.orient)
            self._json({'orient': c.orient})
        elif u.path == '/api/config':
            with CFG_LOCK:
                if 'row' in body:
                    CFG['row'] = min(1.0, max(0.0, float(body['row'])))
                if 'interval' in body:
                    CFG['interval'] = max(0.0, float(body['interval']))
                if 'speed_mm_s' in body:
                    CFG['speed_mm_s'] = max(0.0, float(body['speed_mm_s'] or 0))
            self._json({'cfg': CFG})
        elif u.path == '/api/analyze':
            self._json(api_analyze(body))
        elif u.path == '/api/usersave':
            tgt = body.get('ip')
            results = {}
            with STATE_LOCK:
                cams = list(CAMS.values())
            for c in cams:
                if tgt != '__all__' and c.ip != tgt:
                    continue
                ok, err = c.save_userset()
                results[c.ip] = dict(ok=ok, err=err)
            self._json({'results': results})
        elif u.path == '/api/paramfile':
            tgt, text = body.get('ip'), body.get('text') or ''
            results = {}
            with STATE_LOCK:
                cams = list(CAMS.values())
            for c in cams:
                if tgt != '__all__' and c.ip != tgt:
                    continue
                done, skipped = pfs_apply(c, text)
                results[c.ip] = dict(applied=[list(x) for x in done],
                                     skipped=[list(x) for x in skipped])
            self._json({'results': results})
        elif u.path == '/api/bye':
            BYE_AT[0] = time.time()       # 頁面關閉（sendBeacon），3 秒後熄燈
            self._json({'ok': True})
        elif u.path == '/api/provision':
            self._json(api_provision(body))
        elif u.path == '/api/grabsvc':
            self._json(api_grabsvc(body.get('action', '')))
        elif u.path == '/api/snapshot':
            ts = time.strftime('%Y%m%d_%H%M%S')
            # 機台資料夾在 → 50_raw/align/<yyyyMMdd_HHmmss>/（統一歸檔、命名規則見 /srv/cfaoi/README.md）
            arc = os.environ.get('CFAOI_HOME', '/srv/cfaoi')
            outdir = (os.path.join(arc, '50_raw', 'align', ts) if os.path.isdir(os.path.join(arc, '50_raw'))
                      else os.path.expanduser(f'~/CamAlign_{ts}'))
            saved = []
            with STATE_LOCK:
                cams = list(CAMS.values())
            for c in cams:
                with c.lock:
                    f = c.latest
                if not f:
                    continue
                os.makedirs(outdir, exist_ok=True)
                _, data, w, h = f
                name = c.info.get('user_id') or f'cam_{c.ip.replace(".", "_")}'   # 有 CCD 名稱就用名稱
                base = os.path.join(outdir, name)
                with open(base + '.raw', 'wb') as fh:
                    fh.write(data)
                Image.frombytes('L', (w, h), data).save(base + '.png')
                meta = {k: c.info.get(k) for k in ('user_id', 'model', 'serial', 'mac', 'ip', 'version')}
                meta.update(width=w, height=h, time=ts, stats=dict(c.stats))
                try:                                         # 當下參數（曝光/增益/行速率…）
                    with c.gvcp_lock:
                        meta['params'] = {f['key']: f.get('value') for f in c.list_features()}
                except Exception as e:
                    meta['params_err'] = str(e)
                with open(base + '.json', 'w', encoding='utf-8') as fh:
                    json.dump(meta, fh, ensure_ascii=False, indent=2)
                saved.append(base + '.png')
            self._json({'saved': saved, 'dir': outdir if saved else ''})
        else:
            self._json({'err': 'not found'}, 404)


PAGE = r'''<!DOCTYPE html><html lang="zh-TW" translate="no"><head><meta charset="utf-8">
<meta name="google" content="notranslate">
<link rel="stylesheet" href="/ui/cfaoi-ui.css"><script src="/ui/cfaoi-ui.js"></script>
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>相機工具</title><style>
/* 色彩沿用 assets/ui 設計系統（灰階為底、顏色只給狀態）；相機畫面與剖面圖維持深色量測底 */
:root{--bg:var(--bench);--panel:var(--sheet);--panel2:var(--sheet2);--line:var(--rule);
 --tx:var(--ink);--dim:var(--slate);--acc:var(--ready);--ok:var(--run);--warn:var(--caution);--bad:var(--fault);
 --scope:#1B2630}
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--tx);
 font:16px/1.6 var(--cjk)}
header{display:flex;gap:10px;align-items:center;padding:10px 16px;
 background:var(--panel);border-bottom:1px solid var(--line);
 position:sticky;top:0;z-index:10}
header h1{font-size:var(--t-m);margin:0 14px 0 0;font-weight:700;display:flex;align-items:center;gap:8px}
header{flex-wrap:wrap}
.btn{border:1px solid var(--line);background:var(--panel2);color:var(--tx);
 border-radius:var(--r1);padding:8px 16px;font-size:16px;font-weight:600;cursor:pointer;
 display:inline-flex;align-items:center;gap:7px}
.btn:hover{border-color:var(--ink);background:var(--sheet)}
.btn:focus-visible{outline:2px solid var(--acc);outline-offset:2px}
.btn.primary{background:var(--ink);border-color:var(--ink);color:var(--sheet);font-weight:700}
.btn.primary:hover{filter:brightness(1.08)}
.btn.danger{background:transparent;border-color:var(--bad);color:var(--bad)}
.btn.danger:hover{background:var(--fault-wash)}
.btn:disabled{opacity:.4;cursor:default}
.mono{font-family:var(--mono)}
.num{font-variant-numeric:tabular-nums}
.pill{display:inline-flex;align-items:center;gap:6px;border-radius:999px;
 padding:2px 10px;font-size:12px;flex:none;border:1px solid var(--line);
 background:var(--panel2);color:var(--dim)}
.pill::before{content:"";width:7px;height:7px;border-radius:50%;background:var(--dim)}
.pill.run{color:var(--run);border-color:var(--run)}
.pill.run::before{background:var(--ok)}
.pill.err{color:var(--fault);border-color:var(--fault)}
.pill.err::before{border-radius:1px}
.pill.err::before{background:var(--bad)}
.pill.load{color:var(--caution-text);border-color:var(--caution)}
.pill.load::before{transform:rotate(45deg) scale(.85);border-radius:1px}
.pill.load::before{background:var(--warn)}
#msg{margin-left:auto;color:var(--dim);font-size:13px;max-width:40%;
 white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
#grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(290px,1fr));
 gap:10px;padding:10px 16px}
.card{background:var(--panel);border:1px solid var(--line);border-radius:var(--r2);padding:0;
 overflow:hidden;border-top:4px solid var(--line)}
.card .hd{display:flex;align-items:center;gap:8px;padding:8px 12px}
.card .num{font-family:var(--num);width:28px;height:28px;border-radius:var(--r1);display:flex;
 align-items:center;justify-content:center;font-weight:700;color:#10131a}
.card .who{flex:1;min-width:0}
.card .who b{display:block;font-size:14px;white-space:nowrap;
 overflow:hidden;text-overflow:ellipsis}
.card .who span{font-size:12px;color:var(--dim)}
.card .imgwrap{position:relative;background:#000;cursor:crosshair;
 aspect-ratio:16/8}
.card img.live{width:100%;height:100%;object-fit:fill;display:block;
 image-rendering:pixelated}
.rowline{position:absolute;left:0;right:0;border-top:1.5px dashed #ff5252;
 pointer-events:none}
.midline{position:absolute;top:0;bottom:0;left:50%;
 border-left:1px dashed rgba(120,180,255,.35);pointer-events:none}
.card .ft{display:flex;align-items:center;gap:8px;padding:8px 12px}
.card .st::before{content:none;display:none}
.card .st{display:block;flex:1;font-size:13px;color:var(--dim);white-space:nowrap;
 overflow:hidden;text-overflow:ellipsis}
.card .st.err{color:var(--fault);font-weight:600}
.sbtn{border:1px solid var(--line);background:var(--panel2);color:var(--tx);
 border-radius:var(--r1);padding:5px 12px;font-size:14px;font-weight:600;cursor:pointer}
.sbtn:hover{border-color:var(--ink);background:var(--sheet)}
#low{display:flex;gap:10px;padding:0 16px 14px;flex-wrap:wrap}
.box{background:var(--panel);border:1px solid var(--line);border-radius:var(--r2);
 padding:12px}
.box .t{font-size:14px;color:var(--ink);font-weight:600;flex-wrap:wrap;margin-bottom:8px;display:flex;
 gap:12px;align-items:center}
#profbox{flex:2;min-width:420px}
#zoombox{flex:1;min-width:340px}
canvas{display:block;background:var(--scope);border-radius:var(--r1);width:100%}
#zoom{width:100%;background:#000;border-radius:var(--r1);image-rendering:pixelated}
input[type=range]{accent-color:var(--acc)}
dialog{border:1px solid var(--line);border-radius:var(--r2);background:var(--panel);
 color:var(--tx);padding:0;min-width:430px;max-width:94vw}
dialog::backdrop{background:rgba(0,0,0,.55)}
.dlg-hd{display:flex;align-items:center;padding:14px 18px;
 border-bottom:1px solid var(--line);font-weight:700}
.dlg-hd .x{margin-left:auto;cursor:pointer;color:var(--dim);font-size:20px;
 background:none;border:none}
.dlg-bd{padding:8px 18px 16px}
.frow{display:flex;align-items:center;gap:8px;padding:9px 0;
 border-bottom:1px solid var(--line)}
.frow:last-child{border-bottom:none}
.frow .lb{flex:1}
.frow .lb small{display:block;color:var(--dim)}
.frow input.val{width:110px;text-align:center;background:var(--panel2);
 border:1px solid var(--line);color:var(--tx);border-radius:8px;padding:7px}
.frow select{background:var(--panel2);border:1px solid var(--line);
 color:var(--tx);border-radius:8px;padding:7px}
.step{width:38px;height:38px;font-size:18px;border-radius:8px;
 border:1px solid var(--line);background:var(--panel2);color:var(--tx);
 cursor:pointer}
.note{display:block;font-size:13.5px;color:var(--caution-ink);background:var(--caution-wash);border:1px solid var(--caution);
 border-left-width:4px;border-radius:var(--r1);padding:8px 10px;margin-top:10px}
.applyall{display:flex;align-items:center;gap:8px;margin-top:12px;
 font-size:13px;color:var(--dim)}
.ro{color:var(--dim);font-size:13px}
.chip{font-size:12.5px;border-radius:999px;padding:4px 11px;border:1px solid var(--line);
 color:var(--dim);white-space:nowrap}
.chip.on{color:var(--run);border-color:var(--run)}.chip.off{color:var(--caution-text);border-color:var(--caution)}
table.inv{width:100%;border-collapse:collapse;font-size:13.5px}
table.inv th{text-align:left;color:var(--dim);font-weight:500;padding:6px 8px;
 border-bottom:1px solid var(--line);white-space:nowrap}
table.inv td{padding:7px 8px;border-bottom:1px solid var(--line);vertical-align:middle}
table.inv input{width:86px;background:var(--panel2);border:1px solid var(--line);color:var(--tx);
 border-radius:7px;padding:5px 7px}
table.inv input.ip{width:128px}
.tag{font-size:11.5px;border-radius:6px;padding:1px 7px;border:1px solid var(--line);color:var(--dim)}
.tag.ok{color:var(--run);border-color:var(--run)}.tag.bad{color:var(--fault);border-color:var(--fault)}
.tag.warn{color:var(--caution-text);border-color:var(--caution)}
#provlog{white-space:pre-wrap;font-size:13px;margin-top:10px;background:var(--sheet2);font-family:var(--mono);
 border-radius:8px;padding:8px 10px;min-height:40px;color:var(--dim)}
#metrics{width:100%;border-collapse:collapse;font-size:13px;margin-top:8px}
#metrics td,#metrics th{padding:4px 8px;border-bottom:1px solid var(--line);text-align:left}
#metrics th{color:var(--dim);font-weight:500}
.help li{margin:6px 0}.help b{color:var(--ink)}
[data-theme="night"] .note{color:var(--caution-text)}
</style></head><body>
<header>
 <span class="cf-mark" aria-hidden="true"><i></i><i></i><i></i></span>
 <h1><svg class="i"><use href="/ui/icons.svg#i-camera"/></svg> 相機工具</h1>
 <button class="btn" onclick="discover()"><svg class="i"><use href="/ui/icons.svg#i-search"/></svg> 掃描相機</button>
 <button class="btn" onclick="openSetup()"><svg class="i"><use href="/ui/icons.svg#i-setup"/></svg> 裝置設定</button>
 <button class="btn primary" onclick="startAll()"><svg class="i"><use href="/ui/icons.svg#i-play"/></svg> 全部開始</button>
 <button class="btn danger" onclick="stopAll()"><svg class="i"><use href="/ui/icons.svg#i-stop"/></svg> 停止</button>
 <button class="btn" onclick="snapshot()"><svg class="i"><use href="/ui/icons.svg#i-download"/></svg> 存快照</button>
 <span class="chip" id="grabchip" title="產線 Grab 開著時會占用相機">產線 Grab：…</span>
 <button class="btn" id="grabbtn" onclick="toggleGrab()" style="display:none">⏸ 暫停產線 Grab</button>
 <button class="btn" onclick="$('help').showModal()"><svg class="i"><use href="/ui/icons.svg#i-book"/></svg> 說明</button>
 <button class="btn theme-toggle" data-theme-toggle title="日班／夜班配色"><svg class="i"><use href="/ui/icons.svg#i-moon"/></svg></button>
 <span id="msg">啟動中…</span>
</header>
<div id="grid"></div>
<div id="low">
 <div class="box" id="profbox">
  <div class="t">📏 尺規分析 — 解析度、視野、水平度、相機間前後落差與重疊
   <span style="margin-left:auto">
    尺刻度 <input id="unitmm" value="" placeholder="自動" style="width:70px">mm
    <button class="sbtn" onclick="runAnalyze()">開始分析</button></span></div>
  <div id="ruler" class="ro" style="padding:8px 0">
    先「全部開始」取像、把尺放進視野，再按「開始分析」。
    Y 方向（掃描方向）要先在 ⚙ 設定裡填平台速度才算得出來。</div>
 </div>
 <div class="box">
  <div class="t">📈 亮度剖面疊圖 — 各相機同一列的曲線，特徵位置對齊 = 直
   <span style="margin-left:auto">剖面列
    <input type="range" id="row" min="0" max="100" value="50"
      oninput="setRow(this.value)" style="width:150px;vertical-align:middle">
    <span id="rowv">50%</span></span></div>
  <canvas id="prof" height="230"></canvas>
  <table id="metrics"></table>
 </div>
 <div class="box" id="zoombox">
  <div class="t" id="zoomtitle">🔎 1:1 放大 — 點任一相機畫面</div>
  <img id="zoom">
 </div>
</div>
<dialog id="dlg">
 <div class="dlg-hd"><span id="dlg-title">設定</span>
  <button class="x" onclick="dlg.close()">✕</button></div>
 <div class="dlg-bd" id="dlg-body">載入中…</div>
</dialog>
<dialog id="setup" style="min-width:900px">
 <div class="dlg-hd"><span>🛠 裝置設定 — 命名 CCDnn ＋ 固定 IP（存在相機裡，換主機也不用重設）</span>
  <button class="x" onclick="setup.close()">✕</button></div>
 <div class="dlg-bd">
  <div class="note" style="margin-top:6px">規則：名稱 <b>CCDnn</b>（01 起）；IP 尾碼 = 編號 —
   raL8192 → <span class="mono">192.168.5.nn</span>、L803K（iPORT）→ <span class="mono">192.168.4.nn</span>。
   名稱或 IP 撞到別台會被擋下；要交換編號時先把其中一台設到暫時位址（例 .101）。
   出廠 IP 在別的網段的新相機也能直接設（會先強制改 IP）。設定前請先「⏹ 停止」取像。</div>
  <div style="max-height:52vh;overflow:auto;margin-top:10px"><table class="inv" id="invtbl"></table></div>
  <div id="provlog">選一台填好名稱後按「寫入」。</div>
  <div style="text-align:right;margin-top:10px">
   <button class="sbtn" onclick="loadInv(true)">🔍 重新掃描</button></div>
 </div>
</dialog>
<dialog id="help" style="max-width:760px">
 <div class="dlg-hd"><span>❓ 使用說明（新相機接上後照順序做）</span>
  <button class="x" onclick="help.close()">✕</button></div>
 <div class="dlg-bd help"><ol>
  <li><b>讓出相機</b>：產線 Grab 開著時會占用相機 → 按上方「⏸ 暫停產線 Grab」（關閉本工具會自動恢復）。</li>
  <li><b>掃描</b>：按「🔍 掃描相機」。看不到相機 → 檢查電源、網路線、交換機埠是否 1G。</li>
  <li><b>命名＋設 IP</b>：「🛠 裝置設定」→ 每台填 CCD 編號（上方 raL8192 CCD01–37、下方 L803K CCD38–55）→ 寫入。
      寫完再掃一次，名稱與 IP 應都正確。</li>
  <li><b>取像</b>：「▶ 全部開始」（最多同時 6 台）或卡片上「▶ 單獨」。</li>
  <li><b>設定參數</b>：卡片「⚙ 設定」→ 曝光、增益、行速率、行數等；可勾「同時套用到全部相機」讓同模組一致。
      L803K 的參數走 Camera Link 序列埠，設定介面相同。<b>同一批相機行速率必須一致</b>（決定影像比例尺）。</li>
  <li><b>調機</b>：下方剖面圖把各台同一列的亮度疊在一起，表格顯示每台的
      <b>對焦度</b>（越高越清楚，轉焦距時看它到最高）與相對第一台的<b>偏移</b>（像素，越接近 0 越對齊）。
      點畫面任一處可看 1:1 放大。</li>
  <li><b>健檢</b>：卡片狀態列的<b>完整度</b> < 99.5% 會變黃 → 多半是 Camera Link 線鬆了（斷電、兩端重插鎖螺絲），
      或網路掉包。</li>
  <li><b>存檔</b>：「💾 存快照」存到機台資料夾 /srv/cfaoi/50_raw/align/時間/（沒有機台資料夾時存家目錄 CamAlign_時間/），每台一組 PNG＋RAW＋JSON（含當下參數）。</li>
  <li><b>收尾</b>：「⏹ 停止」（相機設定自動還原）→ 關閉分頁（產線 Grab 自動恢復）。</li>
 </ol></div>
</dialog>
<script>
let DEVS=[], zoomIp=null, zoomF={fx:.5,fy:.5};
function rowLineCss(o,pct){          // 感測器「列」在顯示上的位置
  const rot=(o&&o.rot||0)%360;
  if(rot===90)  return {v:true,  pos:100-pct};
  if(rot===270) return {v:true,  pos:pct};
  if(rot===180) return {v:false, pos:100-pct};
  return {v:false, pos:pct};
}
function applyRowLines(){
  DEVS.forEach((d,i)=>{const e=$('rl_'+i); if(!e)return;
    const c=rowLineCss(d.orient, +$('row').value);
    if(c.v){e.style.top='0';e.style.bottom='0';e.style.left=c.pos+'%';e.style.right='auto';
            e.style.borderTop='none';e.style.borderLeft='1.5px dashed #ff5252';e.style.height='auto';}
    else{e.style.left='0';e.style.right='0';e.style.top=c.pos+'%';e.style.bottom='auto';
         e.style.borderLeft='none';e.style.borderTop='1.5px dashed #ff5252';}
  });
}
const $=id=>document.getElementById(id), dlg=$('dlg');
const jget=async u=>(await fetch(u)).json();
const jpost=async(u,b)=>(await fetch(u,{method:'POST',body:JSON.stringify(b||{})})).json();
const say=t=>$('msg').textContent=t;

async function discover(){
  say('掃描中…請稍候');
  const r=await jpost('/api/discover');
  if(r.err){say(r.err);return}
  await refresh(); say(`找到 ${DEVS.length} 台相機`);
}
async function refresh(){
  const r=await jget('/api/devices'); DEVS=r.devices;
  $('grid').innerHTML=DEVS.map((d,i)=>`
   <div class="card" style="border-top-color:${d.color}">
    <div class="hd">
     <div class="num" style="background:${d.color}">${i+1}</div>
     <div class="who"><b title="${d.model}">${d.user_id?d.user_id+' · ':''}${d.model}</b>
      <span class="mono">${d.ip}　fw ${d.version}</span></div>
     <span class="pill" id="pl_${i}">待機</span>
    </div>
    <div class="imgwrap" style="aspect-ratio:${(d.orient&&(d.orient.rot%180))?'9/16':'16/8'}"
      onclick="pick(event,'${d.ip}')">
     <img class="live" id="img_${i}">
     <div class="rowline" id="rl_${i}" style="top:50%"></div>
     <div class="midline"></div>
    </div>
    <div class="ft">
     <span class="st" id="st_${i}">待機</span>
     <button class="sbtn" onclick="startOne('${d.ip}')">▶ 單獨</button>
     <button class="sbtn" onclick="openCfg('${d.ip}')">⚙ 設定</button>
    </div>
   </div>`).join('');
  applyRowLines();
}
async function startAll(){const r=await jpost('/api/start',{});
  say(r.started.length?`已開始 ${r.started.length} 台`:'沒有可開始的相機')}
async function startOne(ip){await jpost('/api/start',{ips:[ip]});say(ip+' 已開始')}
async function stopAll(){say('停止中…');await jpost('/api/stop');
  say('已停止（相機設定已還原）')}
async function snapshot(){const r=await jpost('/api/snapshot');
  say(r.dir?`已存 ${r.saved.length} 張 → ${r.dir}`:'沒有影像可存（先按開始）')}
async function runAnalyze(){
  const el=$('ruler'); el.textContent='分析中…（每台一張，約數秒）';
  const u=parseFloat($('unitmm').value);
  const r=await jpost('/api/analyze',u>0?{unit_mm:u}:{});
  if(r.err){el.innerHTML='<b style="color:#ff7b72">'+r.err+'</b>'+
    (r.missing&&r.missing.length?'<br><small>沒有畫面：'+r.missing.join('、')+'</small>':'');return}
  const cams=(r.result&&r.result.cams)||{};
  const f=x=>(x==null?'—':(typeof x==='number'?(Math.abs(x)<1000?x.toFixed(3):x.toFixed(1)):x));
  let h='<table style="width:100%;border-collapse:collapse;font-size:13px">'+
    '<tr><th align="left">相機</th><th>X 解析度 µm/px</th><th>視野 mm</th>'+
    '<th>水平度 °</th><th>對焦</th><th align="left">狀態</th></tr>';
  for(const k of Object.keys(cams)){
    const v=cams[k]||{};
    h+=`<tr><td class="mono">${k}</td><td align="center">${f(v.um_per_px)}</td>`+
       `<td align="center">${f(v.fov_mm)}</td><td align="center">${f(v.tilt_deg)}</td>`+
       `<td align="center">${f(v.focus&&v.focus.overall)}</td>`+
       `<td>${v.ok?'<span style="color:#3fb960">OK</span>':
             '<span style="color:#e8a13c">'+(v.why||v.note||'看細節')+'</span>'}</td></tr>`;
  }
  h+='</table>';
  if(r.result&&r.result.seams&&Object.keys(r.result.seams).length)
    h+='<div style="margin-top:8px"><b>相機間（前後落差 / 重疊）</b><pre class="mono" '+
       'style="white-space:pre-wrap;font-size:12px">'+
       JSON.stringify(r.result.seams,null,1)+'</pre></div>';
  if(r.note)h+='<div class="note" style="margin-top:6px">💡 '+r.note+'</div>';
  h+='<div style="margin-top:6px"><small>分析 '+r.cams+' 台'+
     (r.speed_mm_s?('，平台速度 '+r.speed_mm_s+' mm/s'):'')+
     (r.missing&&r.missing.length?('；沒有畫面：'+r.missing.join('、')):'')+'</small></div>';
  el.innerHTML=h;
}
function setRow(v){$('rowv').textContent=v+'%';jpost('/api/config',{row:v/100});
  applyRowLines()}
function pick(ev,ip){const r=ev.currentTarget.getBoundingClientRect();
  zoomIp=ip;zoomF={fx:(ev.clientX-r.left)/r.width,fy:(ev.clientY-r.top)/r.height};
  $('zoomtitle').textContent=`🔎 1:1 放大 — ${ip}`}

// ---- 設定視窗 ----
let cfgIp=null;
async function openCfg(ip){
  cfgIp=ip; $('dlg-title').textContent='設定 — '+ip;
  $('dlg-body').innerHTML='載入中…'; dlg.showModal();
  const r=await jget('/api/features?ip='+ip);
  if(!r.ready){$('dlg-body').innerHTML=
    (r.err?'參數載入失敗：'+r.err:'參數載入中，請稍候再開')+
    '<div style="text-align:right;margin-top:10px">'+
    '<button class="sbtn" onclick="openCfg(cfgIp)">重試</button></div>';return}
  let h=r.features.map(f=>{
    const id='f_'+f.key;
    if(f.kind==='enum'){
      const opts=Object.keys(f.entries).map(e=>
        `<option ${e==f.value?'selected':''}>${e}</option>`).join('');
      return `<div class="frow"><div class="lb">${f.label}
        <small>${f.name}</small></div>
        <select id="${id}">${opts}</select>
        <button class="sbtn" onclick="apply('${f.key}','enum')">套用</button></div>`;
    }
    if(f.access==='RO')return `<div class="frow"><div class="lb">${f.label}
        <small>${f.name}</small></div><span class="ro">${f.value}（唯讀）</span></div>`;
    const rng=(f.min!=null&&f.max!=null)?`${f.min} ~ ${f.max}`:'';
    return `<div class="frow"><div class="lb">${f.label}
      <small>${f.name}${f.unit?' ('+f.unit+')':''}　${rng}</small></div>
      <button class="step" onclick="nudge('${id}',-1,${f.inc||1})">−</button>
      <input class="val" id="${id}" value="${f.value??''}">
      <button class="step" onclick="nudge('${id}',1,${f.inc||1})">＋</button>
      <button class="sbtn" onclick="apply('${f.key}','num')">套用</button></div>`;
  }).join('');
  if(!h)h='<div class="ro" style="padding:12px 0">此相機沒有可調參數</div>';
  const dv=DEVS.find(d=>d.ip===ip)||{}, o=dv.orient||{rot:0,flip:false};
  h+=`<div class="frow"><div class="lb">顯示方向<small>依相機安裝方式，只影響顯示（依 MAC 記住）</small></div>
    <select id="o_rot">${[0,90,180,270].map(r=>
      `<option value="${r}" ${r===(o.rot||0)?'selected':''}>旋轉 ${r}°</option>`).join('')}</select>
    <label style="display:flex;align-items:center;gap:5px;font-size:13px">
      <input type="checkbox" id="o_flip" ${o.flip?'checked':''}>鏡像</label>
    <button class="sbtn" onclick="setOrient()">套用</button></div>`;
  if(r.note)h+=`<div class="note">💡 ${r.note}</div>`;
  h+=`<div class="frow"><div class="lb">平台速度
      <small>只用來算上面的「Y 每行 µm」＝ 速度 ÷ 行頻，不會寫進相機（全機共用）</small></div>
    <input class="val" id="f_speed" value="${(r.cfg&&r.cfg.speed_mm_s)||''}" placeholder="mm/s">
    <button class="sbtn" onclick="setSpeed()">套用</button></div>`;
  h+=`<label class="applyall"><input type="checkbox" id="applyall">
      同時套用到全部相機（相同參數）</label>`;
  h+=`<div class="frow"><div class="lb">參數檔 / 存進相機
      <small>存進相機＝寫 UserSet1 並設為開機預設，斷電保留；上面的「套用」只在本次有效</small></div>
    <button class="sbtn" onclick="userSave()">存進相機</button>
    <button class="sbtn" onclick="exportPfs()">輸出 .pfs</button>
    <button class="sbtn" onclick="document.getElementById('pfsfile').click()">從 .pfs 載入…</button>
    <input type="file" id="pfsfile" accept=".pfs,.txt,.json" style="display:none"
           onchange="importPfs(this)"></div>`;
  $('dlg-body').innerHTML=h;
}
async function setSpeed(){
  const v=parseFloat($('f_speed').value||0);
  await jpost('/api/config',{speed_mm_s:v});
  say(v>0?('平台速度 '+v+' mm/s；Y 每行已重算'):'平台速度清掉，不顯示 Y 每行');
  openCfg(cfgIp);
}
async function userSave(){
  const tgt=$('applyall').checked?'__all__':cfgIp;
  if(!confirm('把目前參數存進相機的 UserSet1 並設為開機預設？\n（會覆蓋相機裡原本的開機設定）'))return;
  const r=await jpost('/api/usersave',{ip:tgt});
  const bad=Object.entries(r.results).filter(([,v])=>!v.ok);
  say(bad.length?('存進相機失敗：'+bad.map(([ip,v])=>ip+' '+v.err).join('；'))
                :('已存進相機（UserSet1）：'+Object.keys(r.results).length+' 台'));
}
function exportPfs(){window.location='/api/paramfile?ip='+encodeURIComponent(cfgIp)}
async function importPfs(inp){
  const f=inp.files[0]; if(!f)return; inp.value='';
  const text=await f.text();
  const tgt=$('applyall').checked?'__all__':cfgIp;
  const r=await jpost('/api/paramfile',{ip:tgt,text});
  const one=r.results[cfgIp]||Object.values(r.results)[0]||{applied:[],skipped:[]};
  say(`${f.name}：套用 ${one.applied.length} 項，略過 ${one.skipped.length} 項`+
      (one.applied.length?('（'+one.applied.map(a=>a[0]+'='+a[1]).join('、')+'）'):''));
  openCfg(cfgIp);
}
function nudge(id,dir,inc){const e=$(id);
  e.value=(parseFloat(e.value||0)+dir*inc).toString()}
async function setOrient(){
  await jpost('/api/orient',{ip:cfgIp,rot:+$('o_rot').value,flip:$('o_flip').checked});
  await refresh(); say('顯示方向已更新');
}
async function apply(key,kind){
  const e=$('f_'+key);
  const val=kind==='enum'?e.value:parseFloat(e.value);
  const tgt=$('applyall').checked?'__all__':cfgIp;
  const r=await jpost('/api/set',{ip:tgt,key,value:val});
  const res=r.results[cfgIp]||Object.values(r.results)[0]||{};
  if(res.ok){say(`已套用 ${key} = ${res.value??val}`);
    if(res.value!=null&&kind!=='enum')e.value=res.value;}
  else say('套用失敗：'+(res.err||'未知'));
}

// ---- 更新迴圈 ----
async function tick(){
  try{
    const st=await jget('/api/status');
    let n=0;
    for(let i=0;i<DEVS.length;i++){
      const d=DEVS[i],s=st[d.ip],el=$('st_'+i);
      if(!el)continue;
      const pl=$('pl_'+i);
      if(!s){el.textContent='—';continue}
      if(s.err){el.textContent='⚠ '+s.err;el.className='st err';
        if(pl){pl.className='pill err';pl.textContent='錯誤'}continue}
      el.className='st';
      if(!s.running){
        el.textContent=s.ready?'待機':'正在讀取相機參數…';
        if(pl){pl.className=s.ready?'pill':'pill load';
               pl.textContent=s.ready?'待機':'載入中'}
        continue}
      n++;
      if(pl){pl.className='pill run';pl.textContent='取像中'}
      const cp=(s.complete??100), bad=cp<99.5;
      el.className=bad?'st err':'st';
      el.innerHTML=`第 <span class="num">${s.frames}</span> 張・`+
        `<span class="num">${s.dur_ms}</span>ms・完整度 <span class="num">${cp.toFixed(1)}%</span>`+
        `・亮度 <span class="num">${s.mean}</span>`+(bad?'・⚠ 缺資料（Camera Link 線？）':'');
      const im=$('img_'+i);
      if(im.dataset.seq!=s.seq){im.dataset.seq=s.seq;
        im.src=`/api/frame?ip=${d.ip}&s=${s.seq}`}
    }
    drawProfiles(st);
    if(zoomIp&&st[zoomIp]&&st[zoomIp].running)
      $('zoom').src=`/api/crop?ip=${zoomIp}&fx=${zoomF.fx}&fy=${zoomF.fy}&s=${st[zoomIp].seq}`;
  }catch(e){}
  setTimeout(tick,500);
}
async function drawProfiles(st){
  const c=$('prof'); c.width=c.clientWidth*devicePixelRatio;
  const W=c.width,H=c.height,g=c.getContext('2d');
  g.clearRect(0,0,W,H); g.strokeStyle='#242b36'; g.lineWidth=1; g.beginPath();
  for(let y=1;y<4;y++){g.moveTo(0,y*H/4);g.lineTo(W,y*H/4)} g.stroke();
  g.fillStyle='#5b6675';g.font='11px ui-monospace';
  g.fillText('255',6,14);g.fillText('128',6,H/2+4);g.fillText('0',6,H-6);
  const got=[];
  for(let i=0;i<DEVS.length;i++){
    const d=DEVS[i];if(!st[d.ip]||!st[d.ip].running)continue;
    try{
      const p=await jget('/api/profile?ip='+d.ip);
      if(!p.v)continue;
      got.push({i,d,p});
      g.strokeStyle=d.color;g.lineWidth=1.6;g.beginPath();
      const n=p.v.length;
      for(let k=0;k<n;k++){const x=k/(n-1)*W,y=H-4-(p.v[k]/255)*(H-8);
        k?g.lineTo(x,y):g.moveTo(x,y)}
      g.stroke();
    }catch(e){}
  }
  drawMetrics(got);
}
// 調機指標：對焦度 = 剖面相鄰差的平均（邊緣越銳利越大）；偏移 = 與第一台的互相關最大位移（取樣點 → 像素）
function focusScore(v){let s=0;for(let k=1;k<v.length;k++)s+=Math.abs(v[k]-v[k-1]);return s/(v.length-1)}
function bestLag(a,b){
  const n=Math.min(a.length,b.length),mx=Math.floor(n/4);
  const ma=a.reduce((x,y)=>x+y,0)/n, mb=b.reduce((x,y)=>x+y,0)/n;
  let best=0,bv=-Infinity;
  for(let L=-mx;L<=mx;L++){let s=0,c=0;
    for(let k=Math.max(0,-L);k<Math.min(n,n-L);k++){s+=(a[k]-ma)*(b[k+L]-mb);c++}
    if(c&&s/c>bv){bv=s/c;best=L}}
  return best;
}
function drawMetrics(got){
  const t=$('metrics');
  if(!got.length){t.innerHTML='';return}
  const ref=got[0];
  t.innerHTML='<tr><th>相機</th><th>對焦度</th><th>相對 '+(ref.d.user_id||('#'+(ref.i+1)))+
    ' 偏移（px）</th><th>剖面列</th></tr>'+got.map(x=>{
      const step=x.p.w/x.p.v.length, lag=x===ref?0:bestLag(ref.p.v,x.p.v)*step;
      return `<tr><td><span style="color:${x.d.color}">■</span> ${x.d.user_id||('#'+(x.i+1))}</td>`+
        `<td class="num">${focusScore(x.p.v).toFixed(2)}</td>`+
        `<td class="num">${x===ref?'（基準）':(lag>0?'+':'')+lag.toFixed(0)}</td>`+
        `<td class="num">${x.p.row}</td></tr>`}).join('');
}

// ---- 裝置設定（命名 + IP）----
const setup=$('setup'), help=$('help');
let INV=[];
async function openSetup(){setup.showModal();await loadInv(false)}
async function loadInv(rescan){
  if(rescan){$('provlog').textContent='掃描中…';const r=await jpost('/api/discover');
    if(r.err){$('provlog').textContent=r.err;return}}
  const r=await jget('/api/inventory'); INV=r.devices;
  const kindTxt={iport:'L803K（iPORT）',basler:'raL8192'};
  $('invtbl').innerHTML='<tr><th>目前名稱</th><th>型號</th><th>序號</th><th>目前 IP</th><th>狀態</th>'+
    '<th>新名稱</th><th>新 IP（空白=依規則）</th><th></th></tr>'+INV.map((d,k)=>{
      const st=d.busy?'<span class="tag bad">使用中</span>':(!d.reachable?'<span class="tag warn">跨網段</span>':
        '<span class="tag ok">可設定</span>');
      return `<tr><td><b>${d.user_id||'<span class="ro">未命名</span>'}</b></td>`+
        `<td>${d.model}<br><span class="ro">${kindTxt[d.kind]||'未知類型'}</span></td>`+
        `<td class="mono">${d.serial||''}</td><td class="mono">${d.ip}</td><td>${st}</td>`+
        `<td><input id="ccd_${k}" placeholder="CCD01" value="${d.user_id||''}" oninput="hintIp(${k})"></td>`+
        `<td><input class="ip mono" id="ip_${k}" placeholder="${d.kind?'自動':'必填'}"></td>`+
        `<td><button class="sbtn" onclick="prov(${k})">寫入</button></td></tr>`}).join('')+
    (INV.length?'':'<tr><td colspan="8" class="ro">沒有找到相機（先按「重新掃描」）</td></tr>');
  if(rescan)$('provlog').textContent=`找到 ${INV.length} 台`;
  INV.forEach((d,k)=>hintIp(k));
}
function hintIp(k){const d=INV[k],m=/^CCD(\d{2})$/i.exec($('ccd_'+k).value.trim());
  const n=m?parseInt(m[1],10):0;
  $('ip_'+k).placeholder=(n&&d.kind)?(d.kind==='iport'?'192.168.4.':'192.168.5.')+n:(d.kind?'自動':'必填');}
async function prov(k){
  const d=INV[k],ccd=$('ccd_'+k).value.trim().toUpperCase(),ip=$('ip_'+k).value.trim();
  $('provlog').textContent=`寫入 ${d.model} ${d.serial||d.mac} → ${ccd} ${ip||'（依規則）'}…`;
  const r=await jpost('/api/provision',{mac:d.mac,ccd,ip});
  $('provlog').textContent=(r.log||[]).join('\n')||(r.ok?'完成':'失敗');
  if(r.ok){await loadInv(false);await refresh();}
}

// ---- 產線 Grab 暫停 / 恢復 ----
let GRAB={};
async function grabState(){try{GRAB=await jget('/api/grabsvc');}catch(e){return}
  const c=$('grabchip'),b=$('grabbtn');
  if(!GRAB.installed){c.textContent='產線 Grab：未安裝';c.className='chip';b.style.display='none';return}
  c.textContent='產線 Grab：'+(GRAB.active?'運作中（占用相機）':(GRAB.paused_by_tool?'已暫停（關閉本工具會恢復）':'未運作'));
  c.className='chip '+(GRAB.active?'on':'off');
  b.style.display=''; b.textContent=GRAB.active?'⏸ 暫停產線 Grab':'▶ 恢復產線 Grab';}
async function toggleGrab(){
  const act=GRAB.active?'pause':'resume';
  if(act==='pause'&&!confirm('暫停產線 Grab？產線取像會停止，直到按「恢復」或關閉本工具。'))return;
  const r=await jpost('/api/grabsvc',{action:act});
  say(r.err?('失敗：'+r.err):(act==='pause'?'產線 Grab 已暫停':'產線 Grab 已恢復'));
  grabState();}
grabState(); setInterval(grabState,5000);
addEventListener('pagehide',()=>navigator.sendBeacon('/api/bye',''));
refresh().then(()=>{if(!DEVS.length)discover();else say('就緒')});
tick();
</script></body></html>'''


def run_test():
    devs = do_discover()
    print(f'找到 {len(devs)} 台：')
    for c in devs:
        print(f"  {c.ip}  {c.info['model']}  fw={c.info['version']}")
    if not devs:
        return 1
    t0 = time.time()
    while time.time() - t0 < 30 and not all(c.ready() or c.feat_err for c in devs):
        time.sleep(0.5)
    for c in devs:
        if c.ready():
            print(f'  {c.ip} 參數: ' + ', '.join(
                f"{d['label']}={d['value']}" for d in c.list_features()))
            if c.feat_err:
                print(f'  {c.ip} !! {c.feat_err}')
        else:
            print(f'  {c.ip} 參數載入失敗: {c.feat_err}')
    start_cams([c.ip for c in devs])
    time.sleep(6)
    ok = True
    for c in devs:
        with c.lock:
            s, f = dict(c.stats), c.latest
        print(f'  {c.ip}: ' + (f'{s["frames"]} 張 {s["dur_ms"]}ms/張 掉包{s["lost"]} '
                               f'亮度{s["mean"]}' if f else f'無影像 ({s["err"]})'))
        ok = ok and f is not None
    c = devs[0]
    if c.ready() and 'height' in c.feats:
        _, back, _ = c.set_feature('height', 500)
        print(f'  執行中 set height=500 -> 讀回 {back}')
        time.sleep(2)
        with c.lock:
            print(f'  下一張尺寸: {c.latest[2]}x{c.latest[3]}' if c.latest else '  無')
        c.set_feature('height', 1000)
    stop_cams()
    print('測試通過' if ok else '測試失敗')
    return 0 if ok else 1


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--test', action='store_true')
    ap.add_argument('--no-browser', action='store_true')
    a = ap.parse_args()
    if a.test:
        return run_test()
    try:
        srv = ThreadingHTTPServer(('127.0.0.1', PORT), Handler)
    except OSError:
        print(f'PORT {PORT} 已被占用（另一份伺服器在跑）—— 本次啟動放棄，只開瀏覽器分頁')
        webbrowser.open(f'http://127.0.0.1:{PORT}/')
        return 0
    def watchdog():
        # 頁面關閉（beacon）3 秒、或 90 秒無任何請求（涵蓋背景分頁節流）→ 收攤
        while True:
            time.sleep(1)
            now = time.time()
            if BYE_AT[0] is not None and now - BYE_AT[0] > 3:
                # bye 之後還收到心跳 = 還有別的分頁開著 → 忽略這次 bye。
                # （舊判斷「5 秒內有心跳」會把關閉的那頁自己最後一次心跳也算進去，bye 永遠被忽略，
                #   只剩 90 秒無請求才收攤 → 關掉相機工具後相機還被占用一分多鐘。）
                if LAST_TICK[0] > BYE_AT[0] + 0.3:
                    BYE_AT[0] = None
                else:
                    break
            if now - LAST_SEEN[0] > 90:
                break
            # 頁面不見了（瀏覽器整個關掉、分頁當掉、beacon 沒送到）但伺服器還在：
            # 15 秒沒有頁面心跳就先停止取像、釋放相機，讓 pylon Viewer / 一鍵取像馬上能用。
            # 頁面在前景每 0.5 秒 tick；背景分頁要隱藏 5 分鐘以上才會被瀏覽器節流到超過 15 秒。
            if now - LAST_TICK[0] > IDLE_RELEASE_S:
                with STATE_LOCK:
                    live = [c for c in CAMS.values() if c.running()]
                if live:
                    stop_cams()
                    for c in live:
                        c.stats['err'] = '頁面關閉或閒置，已自動停止並釋放相機（按「全部開始」繼續）'
        print('頁面已關閉，停止相機並結束伺服器')
        stop_cams()
        restore_grab()
        srv.shutdown()

    # kill 也走優雅清理。shutdown() 會等 serve_forever 結束，而訊號處理在主執行緒（就是跑 serve_forever 的那條）裡執行，
    # 直接呼叫會自己等自己 → 卡死、kill 無效。改丟到另一條執行緒去做。
    signal.signal(signal.SIGTERM, lambda *a: threading.Thread(target=srv.shutdown, daemon=True).start())
    threading.Thread(target=watchdog, daemon=True).start()
    threading.Thread(target=do_discover, daemon=True).start()
    print(f'調機介面: http://127.0.0.1:{PORT}/')
    if not a.no_browser:
        threading.Timer(0.6, lambda: webbrowser.open(f'http://127.0.0.1:{PORT}/')).start()
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        stop_cams()
        restore_grab()
    return 0


if __name__ == '__main__':
    sys.exit(main())
