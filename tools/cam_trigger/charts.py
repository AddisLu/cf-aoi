"""分析分頁的圖表（QPainter 繪製，風格參考「CCD 水平度分析工具 v10」）。

每個圖表都是一個 QWidget，呼叫 set_data(...) 後重畫；grab() 可直接存成 PNG。
"""
import math
import re

from PySide6 import QtCore, QtGui, QtWidgets

# 圖表顏色：螢幕上用深色（和 theme.py、相機工具 cam_align 同色系），存報告 PDF 時切成白底（set_dark(False)）。
# 這些 QColor 物件會被「原地」改值，別處拿到的參考（例如 charts.BAR）也會跟著變，所以不要重新指派。
_LIGHT = dict(INK="#1d2430", MUTE="#6b7380", GRID="#e3e6ea", OK="#38a169", WARN="#dd8b1c", NG="#d64545",
              REF="#2b6cb0", PREV="#c9c9c9", BAR="#7f8c9a", ALERT="#c53030", CBG="#ffffff", CFRAME="#e2e5ea",
              DASH="#b5bcc6", AXIS="#333333", DOT="#111111", PREV_TXT="#777777", TICK="#9aa3ad")
_DARK = dict(INK="#e8edf4", MUTE="#8b96a5", GRID="#262d38", OK="#3fb960", WARN="#e8a13c", NG="#e5534b",
             REF="#4f8ef7", PREV="#4a5361", BAR="#6f7c8c", ALERT="#ff7b72", CBG="#191e26", CFRAME="#2b323d",
             DASH="#5b6675", AXIS="#8b96a5", DOT="#e8edf4", PREV_TXT="#9aa3ad", TICK="#5b6675")
INK, MUTE, GRID, OK, WARN, NG, REF, PREV, BAR, ALERT, CBG, CFRAME, DASH, AXIS, DOT, PREV_TXT, TICK = (
    QtGui.QColor(_DARK[k]) for k in ("INK", "MUTE", "GRID", "OK", "WARN", "NG", "REF", "PREV", "BAR", "ALERT",
                                     "CBG", "CFRAME", "DASH", "AXIS", "DOT", "PREV_TXT", "TICK"))
DARK = True


def set_dark(on):
    """切換圖表配色（原地改 QColor）。螢幕＝深色；write_report_pdf 輸出前切 False、輸出後切回。"""
    global DARK
    DARK = bool(on)
    tab = _DARK if on else _LIGHT
    g = globals()
    for k, v in tab.items():
        g[k].setRgba(QtGui.QColor(v).rgba())


def alert_hex():
    return ALERT.name()

# 需要調整或注意的關鍵字：摘要、數據表、圖表裡出現時一律標紅色粗體。
# 「無掉幀」「未設定」這類否定或中性的說法不算（用 lookbehind / 精確字詞避開）。
ALERT_WORDS = ("粗比對", "失焦", "重新調焦", "比對失敗", "存檔失敗", "分析失敗", "失敗", "需調整", "幀號不連續",
               "有掉幀", "未設平台速度", "位置不完整", "無法量測", "無法算位置", "找不到", "間隙", "飽和", "偏暗", "在加減速", "不準", "⚠")
_ALERT_RE = re.compile("|".join(re.escape(w) for w in sorted(ALERT_WORDS, key=len, reverse=True)))


def is_alert(text):
    return bool(text) and _ALERT_RE.search(text) is not None


def mark_alert(html):
    """HTML 文字裡的關鍵字包成紅色粗體（只處理標籤外的文字）。"""
    parts = re.split(r"(<[^>]+>)", html)
    return "".join(x if x.startswith("<") else
                   _ALERT_RE.sub(lambda m: f"<span style='color:#e5534b'><b>{m.group(0)}</b></span>", x)
                   for x in parts)


def sev_color(v, tol, is_ref=False, ref_mode=False):
    """v10 的配色：允收內綠色、≤10 橘色、>10 紅色；相對基準模式下基準為藍色。"""
    if is_ref and ref_mode:
        return REF
    if v is None or (isinstance(v, float) and math.isnan(v)):
        return MUTE
    a = abs(v)
    return OK if a <= tol else (WARN if a <= 10 else NG)


def nice_step(v):
    if v <= 0:
        return 1
    p = 10 ** math.floor(math.log10(v))
    m = v / p
    return (1 if m < 1.5 else 2 if m < 3 else 5 if m < 7 else 10) * p


def fmt(v, nd=2, sign=True):
    if v is None or (isinstance(v, float) and math.isnan(v)):
        return "—"
    return (f"{v:+.{nd}f}" if sign else f"{v:.{nd}f}")


class Chart(QtWidgets.QWidget):
    """共用：白底、標題、字型工具。"""
    TITLE_H = 34

    def __init__(self, min_h=300):
        super().__init__()
        self.setMinimumHeight(min_h)
        self.setSizePolicy(QtWidgets.QSizePolicy.Expanding, QtWidgets.QSizePolicy.Fixed)
        self.title = ""
        self.empty = "尚無資料"
        self.has_data = False

    def font(self, size, bold=False):
        f = QtGui.QFont(self.fontInfo().family())
        f.setPixelSize(int(size))
        f.setBold(bold)
        return f

    def fit_font(self, p, text, max_w, size, min_size=9, bold=False):
        s = size
        while s > min_size:
            p.setFont(self.font(s, bold))
            if p.fontMetrics().horizontalAdvance(text) <= max_w:
                return
            s -= 0.5
        p.setFont(self.font(min_size, bold))

    def text(self, p, x, y, s, align=QtCore.Qt.AlignCenter, w=400, h=24):
        """以 (x, y) 為錨點畫字。align 決定錨點在文字框的哪裡。"""
        if align & QtCore.Qt.AlignHCenter:
            r = QtCore.QRectF(x - w / 2, y - h / 2, w, h)
        elif align & QtCore.Qt.AlignRight:
            r = QtCore.QRectF(x - w, y - h / 2, w, h)
        else:
            r = QtCore.QRectF(x, y - h / 2, w, h)
        p.drawText(r, int(align | QtCore.Qt.AlignVCenter), s)

    def paintEvent(self, e):
        p = QtGui.QPainter(self)
        p.setRenderHint(QtGui.QPainter.Antialiasing)
        p.fillRect(self.rect(), CBG)
        p.setPen(CFRAME)
        p.drawRect(self.rect().adjusted(0, 0, -1, -1))
        p.setPen(INK)
        p.setFont(self.font(16, True))
        p.drawText(QtCore.QRectF(14, 6, self.width() - 28, self.TITLE_H - 6),
                   int(QtCore.Qt.AlignLeft | QtCore.Qt.AlignVCenter), self.title)
        if not self.has_data:
            p.setPen(MUTE)
            p.setFont(self.font(14))
            p.drawText(QtCore.QRectF(0, self.TITLE_H, self.width(), self.height() - self.TITLE_H),
                       int(QtCore.Qt.AlignCenter), self.empty)
            return
        self.draw(p, QtCore.QRectF(0, self.TITLE_H, self.width(), self.height() - self.TITLE_H))

    def draw(self, p, r):
        pass


# =============================================================== 調整示意圖
class LayoutChart(Chart):
    """每支 CCD 畫成一根粗線，依（放大後的）角度旋轉；虛線＝參考方向。下方標角度、高低差與調整建議。"""

    def __init__(self):
        super().__init__(min_h=380)
        self.title = "調整示意圖"
        self.items = []
        self.tol = 2.0
        self.exag = 10
        self.ref_mode = False
        self.ref_name = ""

    def set_data(self, items, tol, exag, ref_mode, ref_name):
        """items: [dict(name, deg, jv(行), jum, is_ref)]，jv/deg 已依判定依據換算。"""
        self.items, self.tol, self.exag, self.ref_mode, self.ref_name = items, tol, exag, ref_mode, ref_name
        self.has_data = bool(items)
        basis = f"相對 {ref_name}（基準）" if ref_mode else "相對水平"
        line = f"基準 {ref_name} 的方向" if ref_mode else "水平"
        tilt = (f"線的傾斜已放大 {exag:g} 倍方便看出差異，實際角度以下方數字為準"
                if exag and exag != 1 else "線的傾斜為實際角度")
        self.title = f"調整示意圖：各 CCD {basis}的水平差異（{tilt}；灰色虛線＝{line}）"
        self.update()

    def draw(self, p, r):
        n = len(self.items)
        L, R = 20, 20
        cw = (r.width() - L - R) / n
        half = cw * 0.42
        cy = r.top() + 120
        pen = QtGui.QPen(DASH, 1.3, QtCore.Qt.DashLine)
        p.setPen(pen)
        p.drawLine(QtCore.QPointF(L, cy), QtCore.QPointF(r.width() - R, cy))
        for i, it in enumerate(self.items):
            cx = L + cw * (i + 0.5)
            col = sev_color(it["jv"], self.tol, it["is_ref"], self.ref_mode)
            p.setPen(col)
            self.fit_font(p, it["name"] + ("（基準）" if it["is_ref"] and self.ref_mode else ""), cw * 0.94, 18, 11, True)
            self.text(p, cx, r.top() + 32, it["name"] + ("（基準）" if it["is_ref"] and self.ref_mode else ""), w=cw)
            if it["deg"] is None or math.isnan(it["deg"]):
                p.setPen(MUTE)
                p.setFont(self.font(13))
                self.text(p, cx, cy, "無法量測", w=cw)
                continue
            th = math.atan(math.tan(math.radians(it["deg"])) * self.exag)
            dx, dy = half * math.cos(th), half * math.sin(th)
            pen = QtGui.QPen(col, max(4, min(8, cw * 0.06)), QtCore.Qt.SolidLine, QtCore.Qt.RoundCap)
            p.setPen(pen)
            p.drawLine(QtCore.QPointF(cx - dx, cy - dy), QtCore.QPointF(cx + dx, cy + dy))   # Y 往下：正＝右側偏低
            p.setPen(QtCore.Qt.NoPen)
            p.setBrush(DOT)
            p.drawEllipse(QtCore.QPointF(cx, cy), 4, 4)
            p.setBrush(QtCore.Qt.NoBrush)
            y = cy + 70
            p.setPen(INK)
            if it["is_ref"] and self.ref_mode:
                p.setFont(self.font(15))
                self.text(p, cx, y, "0（基準）", w=cw)
                continue
            p.setFont(self.font(15))
            self.fit_font(p, f"{fmt(it['deg'], 4)}°", cw * 0.94, 15, 10)
            self.text(p, cx, y, f"{fmt(it['deg'], 4)}°", w=cw)
            s = f"{fmt(it['jv'], 2)} px／{fmt(it['jum'], 1)} µm"
            self.fit_font(p, s, cw * 0.94, 14, 9)
            self.text(p, cx, y + 24, s, w=cw)
            ok = abs(it["jv"]) <= self.tol
            p.setPen(OK if ok else ALERT)
            s = "OK" if ok else (f"右端上移 {abs(it['jv']):.2f} px" if it["jv"] > 0 else f"右端下移 {abs(it['jv']):.2f} px")
            self.fit_font(p, s, cw * 0.94, 14, 9, True)
            self.text(p, cx, y + 50, s, w=cw)
        p.setPen(MUTE)
        p.setFont(self.font(12))
        self.text(p, r.width() - R, r.bottom() - 12,
                  f"正值＝右側偏低（影像 Y 往下為正）　允收 ±{self.tol:g} px　綠＝OK　橘＝≤10 px　紅＝>10 px",
                  QtCore.Qt.AlignRight, w=r.width())


# =============================================================== 長條圖
class BarChart(Chart):
    """通用長條圖：每支相機一根，可並列前次、可畫允收帶與參考線。"""

    def __init__(self, min_h=300):
        super().__init__(min_h=min_h)
        self.items = []
        self.ylabel = ""
        self.band = None        # 允收帶 ±band
        self.hline = None       # (值, 文字, 顏色) 參考線
        self.prev = None        # {名稱: 值}
        self.prev_label = ""
        self.nd = 2
        self.legend = ""

    def set_data(self, title, items, ylabel, nd=2, band=None, hline=None, prev=None, prev_label="", legend=""):
        """items: [dict(name, value, color, label(可省), sub(可省))]"""
        self.title, self.items, self.ylabel, self.nd = title, items, ylabel, nd
        self.band, self.hline, self.prev, self.prev_label, self.legend = band, hline, prev, prev_label, legend
        self.has_data = any(not math.isnan(it["value"]) for it in items) if items else False
        self.update()

    def draw(self, p, r):
        vals = [it["value"] for it in self.items if not math.isnan(it["value"])]
        if self.prev:
            vals += [v for v in self.prev.values() if v is not None and not math.isnan(v)]
        if self.band:
            vals += [self.band, -self.band]
        if self.hline:
            vals.append(self.hline[0])
        vmax, vmin = max(vals + [0]), min(vals + [0])
        if vmax == vmin:
            vmax += 1
        pad = (vmax - vmin) * 0.18
        vmax, vmin = vmax + (pad if vmax > 0 else 0), vmin - (pad if vmin < 0 else 0)
        L, R, T, B = 80, 20, r.top() + 14, 46
        ph = r.bottom() - B - T
        pw = r.width() - L - R
        sc = ph / (vmax - vmin)
        y0 = T + vmax * sc
        Y = lambda v: y0 - v * sc
        # 格線
        step = nice_step((vmax - vmin) / 5)
        p.setFont(self.font(12))
        v = math.ceil(vmin / step) * step
        while v <= vmax + 1e-9:
            p.setPen(GRID)
            p.drawLine(QtCore.QPointF(L, Y(v)), QtCore.QPointF(r.width() - R, Y(v)))
            p.setPen(MUTE)
            nd = 0 if step >= 1 else (1 if step >= 0.1 else (2 if step >= 0.01 else 3))
            self.text(p, L - 8, Y(v), f"{(0 if abs(v) < 1e-12 else v):.{nd}f}", QtCore.Qt.AlignRight, w=70)
            v += step
        if self.band:
            p.fillRect(QtCore.QRectF(L, Y(self.band), pw, Y(-self.band) - Y(self.band)), QtGui.QColor(OK.red(), OK.green(), OK.blue(), 34 if DARK else 28))
            pen = QtGui.QPen(OK, 1, QtCore.Qt.DashLine)
            p.setPen(pen)
            for b in (self.band, -self.band):
                p.drawLine(QtCore.QPointF(L, Y(b)), QtCore.QPointF(r.width() - R, Y(b)))
        if self.hline:
            hv, ht, hc = self.hline
            p.setPen(QtGui.QPen(QtGui.QColor(hc), 1.4, QtCore.Qt.DashLine))
            p.drawLine(QtCore.QPointF(L, Y(hv)), QtCore.QPointF(r.width() - R, Y(hv)))
            p.setPen(QtGui.QColor(hc))
            p.setFont(self.font(12))
            self.text(p, r.width() - R, Y(hv) - 9, ht, QtCore.Qt.AlignRight, w=500)
        p.setPen(QtGui.QPen(AXIS, 1))
        p.drawLine(QtCore.QPointF(L, y0), QtCore.QPointF(r.width() - R, y0))
        # Y 軸標題
        p.save()
        p.translate(16, T + ph / 2)
        p.rotate(-90)
        p.setPen(MUTE)
        p.setFont(self.font(12))
        p.drawText(QtCore.QRectF(-ph / 2, -10, ph, 20), int(QtCore.Qt.AlignCenter), self.ylabel)
        p.restore()
        n = len(self.items)
        gw = pw / max(1, n)
        has_prev = bool(self.prev)
        bw = min(70, gw * (0.34 if has_prev else 0.45))

        def bar(cx, v, col, lab, bold, lc):
            y = Y(v)
            p.fillRect(QtCore.QRectF(cx - bw / 2, min(y, y0), bw, max(1, abs(y - y0))), col)
            p.setPen(lc)
            self.fit_font(p, lab, gw * (0.5 if has_prev else 0.92), 13 if bold else 11, 8, bold)
            self.text(p, cx, y - 11 if v >= 0 else y + 11, lab, w=gw)

        for i, it in enumerate(self.items):
            cx = L + gw * (i + 0.5)
            if has_prev:
                pv = self.prev.get(it["name"])
                if pv is not None and not math.isnan(pv):
                    bar(cx - bw * 0.53, pv, PREV, fmt(pv, self.nd), False, PREV_TXT)
            v = it["value"]
            if not math.isnan(v):
                bar(cx + (bw * 0.53 if has_prev else 0), v, it["color"], it.get("label") or fmt(v, self.nd), True, INK)
            else:
                p.setPen(MUTE)
                p.setFont(self.font(12))
                self.text(p, cx, y0 - 12, "—", w=gw)
            p.setPen(INK)
            self.fit_font(p, it["name"], gw * 0.94, 14, 9)
            self.text(p, cx, r.bottom() - B + 18, it["name"], w=gw)
            if it.get("sub"):
                alert = is_alert(it["sub"])
                p.setPen(ALERT if alert else MUTE)
                self.fit_font(p, it["sub"], gw * 0.94, 11, 8, alert)
                self.text(p, cx, r.bottom() - B + 36, it["sub"], w=gw)
        # 圖例
        p.setFont(self.font(12))
        lx = r.width() - R
        if self.legend:
            p.setPen(MUTE)
            self.text(p, lx, r.top() - 18, self.legend, QtCore.Qt.AlignRight, w=900)
        if has_prev:
            p.fillRect(QtCore.QRectF(L + 260, r.top() - 24, 14, 11), PREV)
            p.setPen(INK)
            self.text(p, L + 280, r.top() - 18, f"前次（{self.prev_label}）", QtCore.Qt.AlignLeft, w=300)


# =============================================================== 相機排列俯視圖
class RigChart(Chart):
    """俯視圖：X = 沿尺的位置（mm），Y = 掃描方向前後落差（放大）。
    每支相機的感測線畫成一根依傾斜角（放大）旋轉的粗線，相鄰重疊區塗色。"""

    def __init__(self):
        super().__init__(min_h=330)
        self.title = "相機排列俯視圖"
        self.cams = []
        self.unit = "mm"

    def set_data(self, cams, unit, positioned, exag_deg, tol, pos_src=""):
        """cams: [dict(name, left, fov, off(前後落差), deg(傾斜), jv, is_ref)]，依沿尺順序。"""
        self.cams, self.unit, self.positioned, self.exag, self.tol = cams, unit, positioned, exag_deg, tol
        self.has_data = bool(cams)
        how = f"位置：{pos_src}" if positioned else "接縫比對不完整：依順序等距排列，僅示意"
        self.title = f"相機排列俯視圖（{how}；前後落差單位 {unit}，傾斜放大 {exag_deg} 倍）"
        self.update()

    def draw(self, p, r):
        cams = self.cams
        L, R = 70, 30
        top, bot = r.top() + 30, r.bottom() - 70
        xs0 = [c["left"] for c in cams]
        xs1 = [c["left"] + c["fov"] for c in cams]
        xmin, xmax = min(xs0), max(xs1)
        span = xmax - xmin or 1
        X = lambda v: L + (v - xmin) / span * (r.width() - L - R)
        offs = [c["off"] for c in cams if not math.isnan(c["off"])]
        omax = max([abs(o) for o in offs] + [1e-9])
        cy = (top + bot) / 2
        ysc = (bot - top) / 2 * 0.8 / omax if omax > 0 else 1
        Y = lambda v: cy + v * ysc
        # 參考線（前後落差 0）
        p.setPen(QtGui.QPen(DASH, 1.2, QtCore.Qt.DashLine))
        p.drawLine(QtCore.QPointF(L, cy), QtCore.QPointF(r.width() - R, cy))
        p.setPen(MUTE)
        p.setFont(self.font(11))
        self.text(p, L - 6, cy, "0", QtCore.Qt.AlignRight, w=60)
        if omax > 0:
            for v in (omax, -omax):
                self.text(p, L - 6, Y(v), f"{v:+.3g}", QtCore.Qt.AlignRight, w=60)
        # 掃描方向箭頭說明
        p.save()
        p.translate(14, cy)
        p.rotate(-90)
        p.drawText(QtCore.QRectF(-(bot - top) / 2, -9, bot - top, 18), int(QtCore.Qt.AlignCenter),
                   f"前後落差（{self.unit}）↓ 下游")
        p.restore()
        # 重疊區
        for a, b in zip(cams, cams[1:]):
            o0, o1 = b["left"], a["left"] + a["fov"]
            if self.positioned and o1 > o0:
                p.fillRect(QtCore.QRectF(X(o0), top, X(o1) - X(o0), bot - top), QtGui.QColor(REF.red(), REF.green(), REF.blue(), 45 if DARK else 30))
                p.setPen(REF)
                p.setFont(self.font(11, True))
                self.text(p, (X(o0) + X(o1)) / 2, top - 12, f"重疊 {o1 - o0:.2f}", w=120)
            elif self.positioned and o1 < o0:
                p.fillRect(QtCore.QRectF(X(o1), top, X(o0) - X(o1), bot - top), QtGui.QColor(NG.red(), NG.green(), NG.blue(), 55 if DARK else 40))
                p.setPen(NG)
                p.setFont(self.font(11, True))
                self.text(p, (X(o0) + X(o1)) / 2, top - 12, f"間隙 {o0 - o1:.2f}", w=120)
        for c in cams:
            x0, x1 = X(c["left"]), X(c["left"] + c["fov"])
            cx = (x0 + x1) / 2
            off = 0.0 if math.isnan(c["off"]) else c["off"]
            y = Y(off)
            half = (x1 - x0) / 2 * 0.96
            deg = 0.0 if math.isnan(c["deg"]) else c["deg"]
            th = math.atan(math.tan(math.radians(deg)) * self.exag)
            dx, dy = half * math.cos(th), half * math.sin(th)
            col = REF if c["is_ref"] else sev_color(c["jv"], self.tol)
            p.setPen(QtGui.QPen(col, 6, QtCore.Qt.SolidLine, QtCore.Qt.FlatCap))
            p.drawLine(QtCore.QPointF(cx - dx, y - dy), QtCore.QPointF(cx + dx, y + dy))
            p.setPen(INK)
            self.fit_font(p, c["name"] + ("（基準）" if c["is_ref"] else ""), (x1 - x0) * 0.95, 14, 9, True)
            self.text(p, cx, y - 18 if off <= 0 else y + 18, c["name"] + ("（基準）" if c["is_ref"] else ""), w=x1 - x0)
            p.setPen(MUTE)
            s = "—" if math.isnan(c["off"]) else f"{c['off']:+.3f} {self.unit}" if self.unit == "mm" else f"{c['off']:+.1f} {self.unit}"
            self.fit_font(p, s, (x1 - x0) * 0.95, 12, 8)
            self.text(p, cx, y + 18 if off <= 0 else y - 18, s, w=x1 - x0)
            # 下方：沿尺位置刻度
            p.setPen(TICK)
            p.drawLine(QtCore.QPointF(x0, bot + 8), QtCore.QPointF(x1, bot + 8))
            p.drawLine(QtCore.QPointF(x0, bot + 4), QtCore.QPointF(x0, bot + 12))
            p.drawLine(QtCore.QPointF(x1, bot + 4), QtCore.QPointF(x1, bot + 12))
            p.setPen(MUTE)
            p.setFont(self.font(11))
            if self.positioned:
                self.fit_font(p, f"{c['left']:.1f}–{c['left'] + c['fov']:.1f} mm", (x1 - x0) * 0.95, 11, 8)
                self.text(p, cx, bot + 26, f"{c['left']:.1f}–{c['left'] + c['fov']:.1f} mm", w=x1 - x0)
            else:
                self.text(p, cx, bot + 26, f"視野 {c['fov']:.1f} mm", w=x1 - x0)
        p.setPen(MUTE)
        p.setFont(self.font(12))
        self.text(p, r.width() - R, r.bottom() - 12,
                  "粗線＝各相機感測線（傾斜已放大）；藍底＝相鄰重疊、紅底＝間隙；往下＝比基準晚看到（下游）",
                  QtCore.Qt.AlignRight, w=r.width())
