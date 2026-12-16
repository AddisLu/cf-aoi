"""對焦輔助：清晰度計算 + 「對焦輔助」分頁。

多張影像合併判斷（平台可以照常移動）
- 平台在動時，每張影像拍到的東西都不一樣，單張的「細節多寡」主要反映畫面內容，不是對焦。
  所以改用「細節比例」：同一個地方，細尺度（σ=1 px）的邊緣強度 ÷ 粗尺度（σ=3 px）的邊緣強度。
  亮度、對比、紋理多寡都會在比值裡消掉；失焦時細尺度先被抹掉，比值就變小。
  （理想刀邊：完全清楚時約 173，模糊 3 px 時約 134。）
- 每張影像：每 YB 行平均成一條（降雜訊、但不會把移動中的畫面抹糊），切成 64 px 的小格，
  只用「粗尺度邊緣明顯高於雜訊」的小格，扣掉雜訊的貢獻後各段分別加總。
- 顯示的數字 = 最近 POOL 張影像的加總再算比值（多張合併），所以畫面內容換來換去也不會亂跳。
- 數字越大越清楚；最佳值在湊滿 POOL 張之後才開始記。
- 平台停著也可以用（每張拍到同一條線，合併只是讓數字更穩）。
"""
import collections
import math
import time

import cv2
import numpy as np
from PySide6 import QtCore, QtGui, QtWidgets

import modules

ZONES = 16
YB = 16                      # 每 16 行平均成一條（106 mm/s、12 kHz 時 ≈ 0.14 mm；只看 X 方向，Y 方向平均不影響）
WIN = 64                     # 小格寬（px）
S_FINE, S_COARSE = 1.0, 3.0  # 細 / 粗尺度
VALID_TH = 100.0             # 小格粗尺度能量 > 雜訊能量的 100 倍才算「有東西」（細尺度對雜訊敏感 27 倍，門檻低會被雜訊騙）
VALID_TH_LO = 25.0           # 很糊或很暗、夠格的小格太少時，退回這個寬鬆門檻（數字比較不穩）
MIN_WIN = 20                 # 每段合併後至少要有這麼多有效小格才顯示
FOCUS_HEIGHT = 1024          # 對焦時每張只取 1024 行，更新比較快
POOL_DEFAULT = 8             # 預設合併最近 8 張（每秒約 4~5 張 → 約 2 秒）
HIST_SEC = 60.0              # 歷史曲線長度
HIST_N = 20                  # 掃尺模式：歷史曲線顯示最近幾次
RULER_LOW, RULER_LR = 15, 20  # 掃尺模式：比最清楚那支低 15 分以上、或左右差 20 分以上 → 紅色（與分析報告相同）


def _dog(sig):
    r = int(math.ceil(4 * sig))
    x = np.arange(-r, r + 1, dtype=np.float64)
    k = -x * np.exp(-x * x / (2 * sig * sig))
    k /= np.abs((k * x).sum())                    # 對斜率 1 的直線輸出 1
    # filter2D 是相關運算，核要反過來才是卷積；回傳 (核, 白雜訊經過濾波後的變異數倍率)
    return k[::-1].reshape(1, -1).astype(np.float32), float((k ** 2).sum())


K_FINE, N_FINE = _dog(S_FINE)
K_COARSE, N_COARSE = _dog(S_COARSE)


def focus_metrics(img, zones=ZONES):
    """單張影像 → 各段的細/粗尺度邊緣能量（還沒算比值，給多張合併用）。

    回傳 dict(e1[zones], e2[zones], n[zones]（有效小格數）, 以及寬鬆門檻的 e1_lo/e2_lo/n_lo,
             total（每段小格總數）,
             mean[zones], sat[zones], noise, lines)。
    """
    a = np.asarray(img)
    H, W = a.shape
    yb = max(1, min(YB, H))
    nb = H // yb
    f = a[: nb * yb].astype(np.float32)
    # 雜訊：相鄰兩行相減的中位數絕對差（只有平坦處決定結果；移動時略為高估 → 分數偏保守）
    nrow = min(H - 1, 400)
    if nrow > 0:
        d = (f[1:nrow + 1] - f[:nrow])[:, ::4]
        sig_px = 1.4826 * float(np.median(np.abs(d - np.median(d)))) / math.sqrt(2)
    else:
        sig_px = 0.0
    sn2 = (sig_px * sig_px) / yb                          # 每條（yb 行平均）剩下的雜訊變異
    blk = f.reshape(nb, yb, W).mean(axis=1)
    g1 = cv2.filter2D(blk, -1, K_FINE, borderType=cv2.BORDER_REFLECT) ** 2
    g2 = cv2.filter2D(blk, -1, K_COARSE, borderType=cv2.BORDER_REFLECT) ** 2
    nw = W // WIN
    e1w = g1[:, : nw * WIN].reshape(nb, nw, WIN).mean(axis=2)
    e2w = g2[:, : nw * WIN].reshape(nb, nw, WIN).mean(axis=2)
    wz = nw // zones
    e1w = e1w[:, : wz * zones] - N_FINE * sn2
    e2w = e2w[:, : wz * zones]
    out = {}
    for tag, th in (("", VALID_TH), ("_lo", VALID_TH_LO)):
        ok = e2w >= max(th * N_COARSE * sn2, 1e-3)
        zs = lambda v: v.reshape(nb, zones, wz).sum(axis=(0, 2))
        out["e1" + tag] = zs(np.where(ok, e1w, 0.0)).astype(np.float64)
        out["e2" + tag] = zs(np.where(ok, e2w - N_COARSE * sn2, 0.0)).astype(np.float64)
        out["n" + tag] = zs(ok).astype(np.int64)
    zw = W // zones
    mean = np.array([float(blk[:, z * zw:(z + 1) * zw].mean()) for z in range(zones)])
    sat = np.array([float((a[: nb * yb:8, z * zw:(z + 1) * zw:4] >= 250).mean()) for z in range(zones)])
    return dict(out, total=nb * wz, mean=mean, sat=sat, noise=sig_px, lines=H)


def _ratio(e1, e2, n):
    return 100.0 * math.sqrt(max(e1, 0.0) / e2) if n >= MIN_WIN and e2 > 0 else float("nan")


def pooled_metrics(frames, zones=ZONES):
    """多張影像的 focus_metrics 合併 → 清晰度分數（各段 / 整體 / 左 / 右）。"""
    S = {key: np.sum([m[key] for m in frames], axis=0)
         for key in ("e1", "e2", "n", "e1_lo", "e2_lo", "n_lo")}
    total = sum(m["total"] for m in frames)
    k = max(1, zones // 4)

    def part(sl):
        # 先用嚴格門檻；有效小格不夠（很糊或很暗）才退回寬鬆門檻
        for tag in ("", "_lo"):
            n_ = int(S["n" + tag][sl].sum())
            if n_ >= MIN_WIN:
                return _ratio(float(S["e1" + tag][sl].sum()), float(S["e2" + tag][sl].sum()), n_)
        return float("nan")

    n = S["n"]
    return dict(score=np.array([part(slice(z, z + 1)) for z in range(zones)]),
                overall=part(slice(None)), left=part(slice(0, k)), right=part(slice(zones - k, zones)),
                valid=n / max(1, total), frames=len(frames),
                mean=np.mean([m["mean"] for m in frames], axis=0),
                sat=np.max([m["sat"] for m in frames], axis=0),
                lines=frames[-1]["lines"])


# ================================================================ 畫面
C_INK = QtGui.QColor("#e8edf4")
C_MUTE = QtGui.QColor("#8b96a5")
C_GRID = QtGui.QColor("#2b323d")
C_OK = QtGui.QColor("#3fb960")
C_WARN = QtGui.QColor("#e8a13c")
C_NG = QtGui.QColor("#e5534b")
C_SEL = QtGui.QColor("#4f8ef7")
C_BEST = QtGui.QColor("#6f7c8c")


def _ratio_color(r, ok=0.95, warn=0.85):
    if r is None or math.isnan(r):
        return C_MUTE
    return C_OK if r >= ok else (C_WARN if r >= warn else C_NG)


def _zone_color(r):
    # 單一段的樣本少、最佳值容易被雜訊拉高，門檻放寬一點
    return _ratio_color(r, 0.92, 0.82)


class FocusBoard(QtWidgets.QWidget):
    """每支相機一列：名稱、整體分數（目前/最佳）、歷史曲線、16 段長條（灰線=該段最佳）。"""
    picked = QtCore.Signal(str, int)

    def __init__(self):
        super().__init__()
        self.names = []
        self.cur = {}
        self.best = {}       # nm -> dict(overall, score[zones])
        self.hist = {}       # nm -> [(t, overall)]
        self.sel = (None, None)
        self.ruler = False   # 掃尺模式：分數 0–100（長條從 0 起算）、歷史曲線按掃描次數
        self.setMinimumHeight(300)
        self.setSizePolicy(QtWidgets.QSizePolicy.Expanding, QtWidgets.QSizePolicy.Expanding)

    def set_names(self, names):
        self.names = list(names)
        self.update()

    def reset_best(self):
        self.best.clear()
        self.hist.clear()
        self.cur.clear()
        self.update()

    def push(self, pooled, full):
        """收到新的合併結果。full=已湊滿合併張數，這時才更新最佳值（張數太少的數字不穩）。"""
        t = time.time()
        for nm, m in pooled.items():
            self.cur[nm] = m
            b = self.best.setdefault(nm, dict(overall=float("nan"), score=np.full(ZONES, np.nan)))
            o = m["overall"]
            if full.get(nm):
                if not math.isnan(o) and (math.isnan(b["overall"]) or o > b["overall"]):
                    b["overall"] = o
                s = m["score"]
                upd = ~np.isnan(s) & (np.isnan(b["score"]) | (s > b["score"]))
                b["score"][upd] = s[upd]
            h = self.hist.setdefault(nm, [])
            if full.get(nm):             # 湊滿張數才記歷史，前幾張不穩的數字不畫
                h.append((t, o))
            if self.ruler:
                del h[:-HIST_N]
            while not self.ruler and h and t - h[0][0] > HIST_SEC:
                h.pop(0)
        self.update()

    def _geom(self):
        n = max(1, len(self.names))
        row_h = max(40, (self.height() - 24) / n)
        return n, row_h

    def mousePressEvent(self, e):
        n, row_h = self._geom()
        i = int((e.position().y() - 24) // row_h)
        x0, x1 = self._bars_x()
        x = e.position().x()
        if 0 <= i < len(self.names) and x0 <= x <= x1:
            z = int((x - x0) / (x1 - x0) * ZONES)
            self.sel = (self.names[i], min(ZONES - 1, max(0, z)))
            self.picked.emit(*self.sel)
            self.update()

    def _bars_x(self):
        return 512, self.width() - 12

    def paintEvent(self, _):
        p = QtGui.QPainter(self)
        p.setRenderHint(QtGui.QPainter.Antialiasing)
        p.fillRect(self.rect(), QtGui.QColor("#191e26"))
        n, row_h = self._geom()
        bx0, bx1 = self._bars_x()
        # 掃尺模式：分數是絕對值，顏色跟「這次最清楚的那支」比，看得出哪支 / 哪一段比較糊
        ref = max((m["overall"] for m in self.cur.values() if not math.isnan(m["overall"])), default=float("nan"))
        f = p.font()
        f.setPointSize(9)
        p.setFont(f)
        p.setPen(C_MUTE)
        p.drawText(QtCore.QRectF(8, 2, 100, 20), QtCore.Qt.AlignVCenter, "相機")
        p.drawText(QtCore.QRectF(80, 2, 170, 20), QtCore.Qt.AlignVCenter,
                   "對焦分數 本次 / 最佳" if self.ruler else "清晰度 目前 / 最佳")
        p.drawText(QtCore.QRectF(312, 2, 200, 20), QtCore.Qt.AlignVCenter,
                   f"最近 {HIST_N} 次掃尺" if self.ruler else f"最近 {HIST_SEC:.0f} 秒")
        p.drawText(QtCore.QRectF(bx0, 2, bx1 - bx0, 20), QtCore.Qt.AlignVCenter,
                   f"視野左 → 右，分 {ZONES} 段（灰線＝該段看過的最佳值；"
                   + ("顏色＝和這次最清楚那支比，橘＝低 15 分、紅＝低 25 分；" if self.ruler else "")
                   + "點一下看放大）")
        for i, nm in enumerate(self.names):
            y = 24 + i * row_h
            if i % 2:
                p.fillRect(QtCore.QRectF(0, y, self.width(), row_h), QtGui.QColor("#1e242d"))
            m = self.cur.get(nm)
            b = self.best.get(nm)
            f.setPointSize(12); f.setBold(True); p.setFont(f)
            p.setPen(C_INK)
            p.drawText(QtCore.QRectF(8, y, 70, row_h), QtCore.Qt.AlignVCenter, nm)
            if m is None:
                f.setPointSize(10); f.setBold(False); p.setFont(f)
                p.setPen(C_MUTE)
                p.drawText(QtCore.QRectF(80, y, 300, row_h), QtCore.Qt.AlignVCenter, "等待影像…")
                continue
            o, bo = m["overall"], b["overall"]
            r = o / bo if (not math.isnan(o) and not math.isnan(bo) and bo > 0) else float("nan")
            f.setPointSize(18); p.setFont(f)
            if self.ruler:
                lrd = abs(m["left"] - m["right"]) if not (math.isnan(m["left"]) or math.isnan(m["right"])) else 0
                p.setPen(C_MUTE if math.isnan(o) else
                         C_NG if (ref - o >= RULER_LOW or lrd >= RULER_LR) else C_WARN if ref - o >= 8 else C_OK)
            else:
                p.setPen(_ratio_color(r))
            p.drawText(QtCore.QRectF(80, y, 90, row_h), QtCore.Qt.AlignVCenter | QtCore.Qt.AlignRight,
                       "—" if math.isnan(o) else (f"{o:.0f}" if self.ruler else f"{o:.1f}"))
            f.setPointSize(10); f.setBold(False); p.setFont(f)
            p.setPen(C_MUTE)
            sub = "" if math.isnan(bo) else (f"/ {bo:.0f}" if self.ruler else f"/ {bo:.1f}")
            if not math.isnan(r):
                sub += f"  ({r * 100:.0f}%)"
            p.drawText(QtCore.QRectF(176, y, 130, row_h * 0.5), QtCore.Qt.AlignBottom, sub)
            lr = ""
            if not (math.isnan(m["left"]) or math.isnan(m["right"])):
                lr = (f"左 {m['left']:.0f}｜右 {m['right']:.0f}" if self.ruler
                      else f"左 {m['left']:.1f}｜右 {m['right']:.1f}")
                if self.ruler and abs(m["left"] - m["right"]) >= RULER_LR:
                    lr += f"  ⚠ {'右' if m['right'] < m['left'] else '左'}邊糊"
            if "⚠" in lr:
                p.setPen(C_NG)
            p.drawText(QtCore.QRectF(176, y + row_h * 0.5, 136, row_h * 0.5), QtCore.Qt.AlignTop, lr)
            mean_all = float(np.mean(m["mean"]))
            warn = ""
            if math.isnan(o):
                warn = "找不到尺" if self.ruler else "紋理不足"
            elif float(np.max(m["sat"])) > 0.01:
                warn = f"亮度{mean_all:.0f} 飽和"
            elif mean_all < 25:
                warn = f"亮度{mean_all:.0f} 偏暗"
            if warn:
                p.setPen(C_NG)                       # 需要注意的字一律紅色粗體
                f.setBold(True); p.setFont(f)
                p.drawText(QtCore.QRectF(8, y + row_h * 0.62, 70, row_h * 0.38), QtCore.Qt.AlignTop, warn)
                f.setBold(False); p.setFont(f)
            # 歷史曲線
            h = self.hist.get(nm, [])
            hx0, hx1, hy0, hy1 = 312, 500, y + 6, y + row_h - 6
            p.setPen(QtGui.QPen(C_GRID, 1))
            p.drawRect(QtCore.QRectF(hx0, hy0, hx1 - hx0, hy1 - hy0))
            vals = [v for _, v in h if not math.isnan(v)]
            if len(vals) >= 2:
                lo, hi = min(vals), max(vals)
                if hi - lo < 1e-6:
                    hi = lo + 1
                t_end = h[-1][0]
                path = QtGui.QPainterPath()
                first = True
                for k, (t, v) in enumerate(h):
                    if math.isnan(v):
                        continue
                    if self.ruler:
                        xx = hx1 - (len(h) - 1 - k) / max(1, HIST_N - 1) * (hx1 - hx0)
                    else:
                        xx = hx1 - (t_end - t) / HIST_SEC * (hx1 - hx0)
                    yy = hy1 - (v - lo) / (hi - lo) * (hy1 - hy0)
                    if first:
                        path.moveTo(xx, yy); first = False
                    else:
                        path.lineTo(xx, yy)
                p.setPen(QtGui.QPen(C_SEL, 1.6))
                p.drawPath(path)
            # 分段長條：高度用 (分數 − 100) 放大差異（模糊到底約 100，完全清楚約 173）
            s, bs = m["score"], b["score"]
            floor = 0.0 if self.ruler else 100.0
            vmax = np.nanmax(bs) if np.any(~np.isnan(bs)) else (np.nanmax(s) if np.any(~np.isnan(s)) else 1.0)
            span = max(1e-6, vmax - floor)
            zw = (bx1 - bx0) / ZONES
            by0, by1 = y + 4, y + row_h - 4
            for z in range(ZONES):
                xz = bx0 + z * zw
                p.setPen(QtGui.QPen(C_GRID, 1))
                p.setBrush(QtCore.Qt.NoBrush)
                p.drawRect(QtCore.QRectF(xz + 1, by0, zw - 2, by1 - by0))
                if not math.isnan(s[z]):
                    rz = s[z] / bs[z] if (not math.isnan(bs[z]) and bs[z] > 0) else float("nan")
                    hh = (by1 - by0) * min(1.0, max(0.03, (s[z] - floor) / span))
                    if self.ruler:
                        d = ref - s[z]
                        zc = C_NG if d >= 25 else (C_WARN if d >= 15 else C_OK)
                    else:
                        zc = _zone_color(rz)
                    p.fillRect(QtCore.QRectF(xz + 2, by1 - hh, zw - 4, hh), zc)
                if not math.isnan(bs[z]):
                    yb = by1 - (by1 - by0) * min(1.0, max(0.0, (bs[z] - floor) / span))
                    p.setPen(QtGui.QPen(C_BEST, 2))
                    p.drawLine(QtCore.QPointF(xz + 2, yb), QtCore.QPointF(xz + zw - 2, yb))
                if m["sat"][z] > 0.01:
                    p.setPen(C_NG)
                    p.drawText(QtCore.QRectF(xz, by0, zw, 14), QtCore.Qt.AlignCenter, "飽和")
                elif self.ruler and m.get("dim") is not None and m["dim"][z]:
                    p.setPen(C_NG)
                    p.drawText(QtCore.QRectF(xz, by0, zw, 14), QtCore.Qt.AlignCenter, "偏暗")
                if self.sel == (nm, z):
                    p.setPen(QtGui.QPen(C_SEL, 2.5))
                    p.setBrush(QtCore.Qt.NoBrush)
                    p.drawRect(QtCore.QRectF(xz + 0.5, by0 - 2, zw - 1, by1 - by0 + 4))
        p.end()


class ProfilePlot(QtWidgets.QWidget):
    """選取段裡邊緣最明顯那一條（YB 行平均）的亮度剖面。"""

    def __init__(self):
        super().__init__()
        self.cur = None
        self.title = ""
        self.setMinimumHeight(150)

    def set_data(self, cur, title):
        self.cur, self.title = cur, title
        self.update()

    def paintEvent(self, _):
        p = QtGui.QPainter(self)
        p.setRenderHint(QtGui.QPainter.Antialiasing)
        p.fillRect(self.rect(), QtGui.QColor("#191e26"))
        p.setPen(C_MUTE)
        p.drawText(QtCore.QRectF(8, 2, self.width() - 16, 18), QtCore.Qt.AlignVCenter,
                   self.title + "　（邊緣最明顯那一條；邊緣越陡越清楚）")
        a = self.cur
        if a is None or len(a) < 2:
            p.end()
            return
        lo, hi = float(a.min()), float(a.max())
        if hi - lo < 1e-6:
            hi = lo + 1
        x0, x1, y0, y1 = 8, self.width() - 8, 24, self.height() - 8
        p.setPen(QtGui.QPen(C_GRID, 1))
        p.drawRect(QtCore.QRectF(x0, y0, x1 - x0, y1 - y0))
        n = len(a)
        path = QtGui.QPainterPath()
        for k in range(n):
            xx = x0 + k / max(1, n - 1) * (x1 - x0)
            yy = y1 - (float(a[k]) - lo) / (hi - lo) * (y1 - y0)
            path.moveTo(xx, yy) if k == 0 else path.lineTo(xx, yy)
        p.setPen(QtGui.QPen(C_SEL, 1.6))
        p.drawPath(path)
        p.end()


class FocusTab(QtWidgets.QWidget):
    """「對焦輔助」分頁。按開始 → 連續取像（每張 FOCUS_HEIGHT 行）→ 合併最近幾張算清晰度。"""
    start_req = QtCore.Signal()
    stop_req = QtCore.Signal()
    shot_req = QtCore.Signal()
    ruler_req = QtCore.Signal()       # 掃尺模式：用目前的取像設定拍一次（平台帶尺通過），算尺刻線對焦分數

    def __init__(self, names):
        super().__init__()
        self.running = False
        self.images = {}
        self.pooled = {}
        self.pool = {}               # nm -> deque(單張 focus_metrics)
        self.frames = 0
        self.t_last = None

        self.mode = QtWidgets.QComboBox()
        self.mode.addItems(["連續取像（任何紋路）", "掃尺（每次取像掃一次尺）"])
        self.mode.setToolTip("連續取像：平台照常移動，數字即時更新、看相對變化。\n"
                             "掃尺：每按一次就用目前的取像設定拍一次，讓尺通過相機，"
                             "用刻線的邊緣寬度算 0–100 的對焦分數（越高越清楚），各支相機可以互相比較。")
        self.mode.currentIndexChanged.connect(self._mode_changed)
        self.btn = QtWidgets.QPushButton("開始對焦")
        self.btn.setMinimumHeight(44)
        f = self.btn.font(); f.setPointSize(14); f.setBold(True); self.btn.setFont(f)
        self.btn.clicked.connect(self.toggle)
        self.btn.setProperty("role", "go")
        reset = QtWidgets.QPushButton("重設最佳值")
        reset.setProperty("role", "subtle")
        reset.clicked.connect(self.reset_best)
        self.n_pool = QtWidgets.QSpinBox()
        self.n_pool.setRange(2, 40)
        self.n_pool.setValue(POOL_DEFAULT)
        self.n_pool.setSuffix(" 張")
        self.n_pool.setToolTip("每個數字由最近幾張影像合起來算：張數多 → 數字穩但反應慢；張數少 → 反應快但會跳")
        self.n_pool.valueChanged.connect(self._pool_changed)
        pool_box = QtWidgets.QHBoxLayout()
        pool_box.addWidget(QtWidgets.QLabel("合併"))
        pool_box.addWidget(self.n_pool)
        self.status = QtWidgets.QLabel(
            "平台<b>可以照常移動</b>（停著也可以），拍有細紋路的東西（尺的刻度、面板點陣）。"
            "每個數字是最近幾張影像合起來算的，轉對焦環後等 1~2 秒讓數字穩定："
            "變大＝更清楚，轉過頭會變小，停在最大（100%）的位置。換了被拍物請按「重設最佳值」。")
        self.status.setWordWrap(True)
        self.pool_w = QtWidgets.QWidget()
        self.pool_w.setLayout(pool_box)
        pool_box.setContentsMargins(0, 0, 0, 0)
        # 顯示哪個模組（全線 37 支一次全列會太擠；對焦時通常一次調一個模組）
        self.all_names = list(names)
        self.mod_sel = QtWidgets.QComboBox()
        self.mod_sel.setToolTip("只顯示這個模組的相機（取像仍是全部相機）")
        self.mod_sel.currentIndexChanged.connect(self._mod_changed)
        top = QtWidgets.QHBoxLayout()
        top.addWidget(self.mod_sel)
        top.addWidget(self.mode)
        top.addWidget(self.btn)
        top.addWidget(reset)
        top.addWidget(self.pool_w)
        top.addWidget(self.status, 1)

        self.board = FocusBoard()
        self.board.picked.connect(self._picked)
        self._fill_mods()
        self.zoom = QtWidgets.QLabel("點上面任一段，這裡顯示該段原始影像（放大 2 倍）")
        self.zoom.setAlignment(QtCore.Qt.AlignCenter)
        self.zoom.setMinimumHeight(170)
        self.zoom.setStyleSheet("background:#0b0e13;color:#8b96a5;border-radius:8px")
        self.plot = ProfilePlot()
        bottom = QtWidgets.QHBoxLayout()
        bottom.addWidget(self.zoom, 1)
        bottom.addWidget(self.plot, 1)

        lay = QtWidgets.QVBoxLayout(self)
        lay.addLayout(top)
        lay.addWidget(self.board, 3)
        lay.addLayout(bottom, 1)

    def set_order(self, names):
        self.all_names = list(names)
        self._fill_mods()

    def _fill_mods(self):
        """模組下拉：只有一個模組時隱藏；全線時預設第一個模組（12 支以內才預設「全部」）。"""
        mods = modules.modules(self.all_names)
        cur = self.mod_sel.currentData() if self.mod_sel.count() else "__first__"
        self.mod_sel.blockSignals(True)
        self.mod_sel.clear()
        if len(self.all_names) <= 12:
            self.mod_sel.addItem(modules.scope_label(self.all_names), None)
        for m in mods:
            self.mod_sel.addItem(modules.scope_label(self.all_names, m), m)
        if len(self.all_names) > 12:
            self.mod_sel.addItem(modules.scope_label(self.all_names), None)
        i = self.mod_sel.findData(cur)
        self.mod_sel.setCurrentIndex(i if i >= 0 else 0)
        self.mod_sel.blockSignals(False)
        self.mod_sel.setVisible(len(mods) > 1)
        self._mod_changed()

    def _mod_changed(self, *_):
        mod = self.mod_sel.currentData()
        keep = [n for n in self.all_names if mod is None or modules.module_of(n) == mod]
        self.board.set_names(keep)

    @property
    def ruler(self):
        return self.mode.currentIndex() == 1

    RULER_TIP = ("<b>掃尺模式：</b>先讓平台開始帶尺移動，再按「掃尺取像」（用分析頁的取像設定拍一次）。"
                 "分數 0–100 由尺刻線的邊緣寬度換算，<b>越高越清楚，各支相機可以直接比較</b>；"
                 "左右分數差很多＝一邊清楚一邊糊（鏡頭或尺傾斜）。轉一點對焦環 → 再掃一次，停在分數最高的位置。")

    def _mode_changed(self, _):
        if self.running:
            self.stop()
        self.board.ruler = self.ruler
        self.board.reset_best()
        self.pool.clear()
        self.images = {}
        self.pooled = {}
        self.pool_w.setVisible(not self.ruler)
        self.btn.setText("掃尺取像" if self.ruler else "開始對焦")
        self.status.setText(self.RULER_TIP if self.ruler else
                            "平台<b>可以照常移動</b>（停著也可以），拍有細紋路的東西（尺的刻度、面板點陣）。"
                            "轉對焦環後等 1~2 秒讓數字穩定：變大＝更清楚，停在最大（100%）的位置。")

    def toggle(self):
        if self.ruler:
            self.btn.setEnabled(False)
            self.btn.setText("取像中…")
            self.status.setText("取像中：請讓尺通過相機…")
            self.ruler_req.emit()
            return
        if self.running:
            self.stop()
        else:
            self.running = True
            self._btn_role("danger")
            self.btn.setText("停止對焦")
            self.btn.setEnabled(False)
            self.status.setText("切換到對焦模式中…")
            self.start_req.emit()

    def stop(self):
        if not self.running:
            return
        self.running = False
        self._btn_role("go")
        self.btn.setText("開始對焦")
        self.btn.setEnabled(False)
        self.stop_req.emit()

    def _btn_role(self, name):
        """按鈕顏色：開始＝綠、對焦中（按下會停止）＝紅（樣式見 theme.py）。"""
        self.btn.setProperty("role", name)
        self.btn.style().unpolish(self.btn)
        self.btn.style().polish(self.btn)

    def reset_best(self):
        self.board.reset_best()
        self.pool.clear()            # 換了被拍物：舊的影像也不要再算進去

    def _pool_changed(self, n):
        for nm, dq in list(self.pool.items()):
            self.pool[nm] = collections.deque(dq, maxlen=n)

    # ---- 由 worker 回呼
    def started(self, err):
        self.btn.setEnabled(True)
        if err:
            self.running = False
            self._btn_role("go")
            self.btn.setText("開始對焦")
            self.status.setText(f"<span style='color:#ff7b72'>無法進入對焦模式：{err}</span>")
            return
        self.frames = 0
        self.pool.clear()
        self.shot_req.emit()

    def stopped(self, err):
        self.btn.setEnabled(True)
        self.status.setText("已停止，相機高度已還原。" + (f" ⚠ {err}" if err else ""))

    def on_shot(self, r):
        if r.get("error"):
            self.status.setText(f"<span style='color:#ff7b72'>取像錯誤：{r['error']}</span>")
        else:
            self.images = r["images"]
            npool = self.n_pool.value()
            full = {}
            for nm, m in r["metrics"].items():
                dq = self.pool.setdefault(nm, collections.deque(maxlen=npool))
                dq.append(m)
                self.pooled[nm] = pooled_metrics(list(dq))
                full[nm] = len(dq) >= npool
            self.board.push({k: self.pooled[k] for k in r["metrics"]}, full)
            self.frames += 1
            now = time.time()
            fps = "" if self.t_last is None else f"，每秒 {1 / max(1e-3, now - self.t_last):.1f} 張"
            self.t_last = now
            lines = next(iter(r["metrics"].values()))["lines"] if r["metrics"] else 0
            have = min((len(d) for d in self.pool.values()), default=0)
            wait = "" if have >= npool else f"　<b>湊滿 {npool} 張前數字還不穩（目前 {have} 張）</b>"
            errs = r.get("errors") or {}
            e = ("　⚠ " + "，".join(f"{k}:{v}" for k, v in errs.items())) if errs else ""
            self.status.setText(f"對焦中：第 {self.frames} 張（每張 {lines} 行{fps}；每個數字合併最近 {npool} 張）{wait}{e}")
            if self.board.sel[0]:
                self._picked(*self.board.sel)
        if self.running:
            QtCore.QTimer.singleShot(0, self.shot_req.emit)
        else:
            self.t_last = None

    def on_ruler(self, r):
        """掃尺模式：收到一次取像的尺刻線對焦結果。"""
        self.btn.setEnabled(True)
        self.btn.setText("掃尺取像")
        if r.get("error"):
            self.status.setText(f"<span style='color:#ff7b72'><b>取像失敗：</b>{r['error']}</span>")
            return
        self.images = r["images"]
        self.pooled = r["metrics"]
        self.board.push(r["metrics"], {k: True for k in r["metrics"]})
        self.frames += 1
        miss = [k for k, m in r["metrics"].items() if math.isnan(m["overall"])]
        errs = r.get("errors") or {}
        e = ("　⚠ " + "，".join(f"{k}:{v}" for k, v in errs.items())) if errs else ""
        self.status.setText(f"第 {self.frames} 次掃尺完成。"
                            + (f"<span style='color:#ff7b72'><b>⚠ {'、'.join(miss)} 找不到尺</b></span>，"
                               "請確認尺有完整通過相機。" if miss else "")
                            + "轉一點對焦環 → 再按「掃尺取像」，停在分數最高的位置。" + e)
        if self.board.sel[0]:
            self._picked(*self.board.sel)

    def _picked(self, nm, z):
        img = self.images.get(nm)
        m = self.pooled.get(nm)
        if img is None or m is None:
            return
        H, W = img.shape
        zw = W // ZONES
        x0 = z * zw
        seg = img[:, x0:x0 + zw].astype(np.float32)
        # 找這一段裡邊緣最明顯的那一條（YB 行平均），移動中每張拍到的東西不同，只看目前這張
        nb = max(1, H // YB)
        rows = seg[: nb * YB].reshape(nb, YB, zw).mean(axis=1) if H >= YB else seg
        g = cv2.filter2D(rows, -1, K_COARSE, borderType=cv2.BORDER_REFLECT)
        i = int(np.argmax((g * g).mean(axis=1)))
        yc = i * YB + YB // 2
        y0 = max(0, min(H - 80, yc - 40))
        crop = seg[y0:y0 + 80]
        lo, hi = np.percentile(crop, (0.5, 99.5))
        if hi - lo < 1:
            hi = lo + 1
        c8 = np.clip((crop - lo) * 255.0 / (hi - lo), 0, 255).astype(np.uint8)
        c8 = np.ascontiguousarray(np.repeat(np.repeat(c8, 2, 0), 2, 1))
        h, w = c8.shape
        q = QtGui.QImage(c8.data, w, h, w, QtGui.QImage.Format_Grayscale8).copy()
        pix = QtGui.QPixmap.fromImage(q)
        self.zoom.setPixmap(pix.scaled(self.zoom.width(), self.zoom.height(), QtCore.Qt.KeepAspectRatio,
                                       QtCore.Qt.FastTransformation))
        s = m["score"][z]
        if self.ruler:
            w = m["width"][z]
            self.plot.set_data(rows[i], f"{nm} 第 {z + 1} 段（X {x0}–{x0 + zw - 1}）對焦分數 "
                               + ("—（" + ("偏暗" if m["dim"][z] else "刻線不足") + "）" if math.isnan(s)
                                  else f"{s:.0f}（邊緣寬 {w:.1f} px）"))
            return
        self.plot.set_data(rows[i],
                           f"{nm} 第 {z + 1} 段（X {x0}–{x0 + zw - 1}）清晰度 "
                           + ("—（紋理不足）" if math.isnan(s) else f"{s:.1f}")
                           + f"　亮度 {m['mean'][z]:.0f}　有紋理 {m['valid'][z] * 100:.0f}%")
