#!/usr/bin/env python3
"""產生 CF-AOI 手冊內嵌 SVG（輸出到 docs/manual/parts/svg/）。顏色只用 class（見 svg.css）。"""
import os, math
from xml.sax.saxutils import escape

OUT = os.path.dirname(os.path.abspath(__file__))
COLORS = ["ink", "acc", "ok", "warn", "bad", "info", "upper", "lower"]


class S:
    def __init__(self, p, w, h, label):
        self.p, self.w, self.h, self.label = p, w, h, label
        self.b = []
        self.y0 = 0

    def add(self, s): self.b.append(s); return self

    # ── 基本形 ──
    def rect(self, x, y, w, h, cls="s-box", rx=8, extra=""):
        return self.add(f'<rect x="{x:.1f}" y="{y:.1f}" width="{w:.1f}" height="{h:.1f}" rx="{rx}" class="{cls}"{extra}/>')

    def circ(self, x, y, r, cls):
        return self.add(f'<circle cx="{x:.1f}" cy="{y:.1f}" r="{r}" class="{cls}"/>')

    def poly(self, pts, cls):
        return self.add('<polygon points="' + " ".join(f"{a:.1f},{b:.1f}" for a, b in pts) + f'" class="{cls}"/>')

    def path(self, d, cls, arrow=None, start=False):
        m = f' marker-end="url(#{self.p}-ah-{arrow})"' if arrow else ""
        if arrow and start: m += f' marker-start="url(#{self.p}-ah-{arrow})"'
        return self.add(f'<path d="{d}" class="{cls}"{m}/>')

    def line(self, x1, y1, x2, y2, cls="s-line", arrow=None, start=False):
        return self.path(f"M{x1:.1f},{y1:.1f} L{x2:.1f},{y2:.1f}", cls, arrow, start)

    def text(self, x, y, s, cls="s-txt s-md", extra=""):
        return self.add(f'<text x="{x:.1f}" y="{y:.1f}" class="{cls}"{extra}>{escape(s)}</text>')

    def lines(self, x, y, arr, cls="s-txt s-md", lh=20):
        for i, s in enumerate(arr): self.text(x, y + i * lh, s, cls)
        return self

    # ── 元件 ──
    def num(self, x, y, n, color="acc", r=13):
        """圓形編號（實心 + card 色字）。"""
        self.circ(x, y, r, f"s-f-{color}")
        return self.text(x, y + 5, str(n), "s-on s-md s-b s-mid")

    def button(self, x, y, label, color="acc", w=None):
        w = w or (len(label) * 15 + 40)
        self.rect(x, y, w, 28, f"s-f-{color}", 14)
        self.poly([(x + 12, y + 8), (x + 12, y + 20), (x + 22, y + 14)], "s-on")
        self.text(x + 28, y + 19, label, "s-on s-sm s-b")
        return w

    def warn_icon(self, x, y, s=1.0):
        self.poly([(x, y - 18 * s), (x + 20 * s, y + 16 * s), (x - 20 * s, y + 16 * s)], "s-f-warn")
        self.rect(x - 2 * s, y - 6 * s, 4 * s, 12 * s, "s-on", 1)
        return self.circ(x, y + 10 * s, 2.4 * s, "s-on")

    def stop_icon(self, x, y, r=18):
        self.circ(x, y, r, "s-f-bad")
        return self.rect(x - r * 0.62, y - r * 0.17, r * 1.24, r * 0.34, "s-on", 2)

    def info_icon(self, x, y, r=18):
        self.circ(x, y, r, "s-f-info")
        self.circ(x, y - r * 0.45, r * 0.13, "s-on")
        return self.rect(x - r * 0.1, y - r * 0.2, r * 0.2, r * 0.68, "s-on", 1)

    def ok_icon(self, x, y, r=12):
        self.circ(x, y, r, "s-f-ok")
        return self.path(f"M{x-r*.45:.1f},{y:.1f} L{x-r*.1:.1f},{y+r*.4:.1f} L{x+r*.5:.1f},{y-r*.4:.1f}", "s-on-stroke")

    def cross(self, x, y, r=12, color="bad"):
        self.circ(x, y, r, f"s-f-{color}")
        k = r * 0.42
        self.add(f'<path d="M{x-k:.1f},{y-k:.1f} L{x+k:.1f},{y+k:.1f} M{x+k:.1f},{y-k:.1f} L{x-k:.1f},{y+k:.1f}" class="s-x"/>')
        return self

    # ── 等角盒子 ──
    def iso(self, fx, fy, w, d, h, tone=""):
        """fx,fy = 地面最前角的螢幕座標；w 沿右下、d 沿左下、h 往上。回傳頂面中心。"""
        ex = (0.866, 0.5); ey = (-0.866, 0.5)
        ox = fx - w * ex[0] - d * ey[0]; oy = fy - w * ex[1] - d * ey[1]
        P = lambda a, b, z: (ox + a * ex[0] + b * ey[0], oy + a * ex[1] + b * ey[1] - z)
        suf = f"-{tone}" if tone else ""
        self.poly([P(0, d, 0), P(w, d, 0), P(w, d, h), P(0, d, h)], f"s-iso-l{suf}")   # 左前面
        self.poly([P(w, 0, 0), P(w, d, 0), P(w, d, h), P(w, 0, h)], f"s-iso-r{suf}")   # 右前面
        self.poly([P(0, 0, h), P(w, 0, h), P(w, d, h), P(0, d, h)], f"s-iso-top{suf}") # 頂面
        return P(w / 2, d / 2, h), P

    def render(self):
        defs = "".join(
            f'<marker id="{self.p}-ah-{c}" viewBox="0 0 10 10" refX="8.5" refY="5" markerWidth="7" markerHeight="7" '
            f'orient="auto-start-reverse" markerUnits="userSpaceOnUse"><path d="M0,0 L10,5 L0,10 z" class="s-ah-{c}"/></marker>'
            for c in COLORS)
        # markerUnits=userSpaceOnUse → 用 markerWidth 放大
        defs = defs.replace('markerWidth="7" markerHeight="7"', 'markerWidth="11" markerHeight="11"')
        return (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 {self.y0} {self.w} {self.h}" class="s-fig" '
                f'role="img" aria-label="{escape(self.label)}" font-family="inherit">\n'
                f'<title id="{self.p}-title">{escape(self.label)}</title>\n<defs>{defs}</defs>\n'
                + "\n".join(self.b) + "\n</svg>\n")

    def save(self, name):
        with open(os.path.join(OUT, name), "w", encoding="utf-8", newline="\n") as f:   # Windows 上也寫 LF（與 repo 一致）
            f.write(self.render())


def chip(s, x, y, w, h, color, title, sub=None, num=None, title_cls="s-txt s-md s-b"):
    s.rect(x, y, w, h, f"s-s-{color}", 10)
    tx = x + (40 if num is not None else 14)
    if num is not None: s.num(x + 20, y + 22, num, color)
    s.text(tx, y + 27, title, title_cls)
    if sub:
        for i, t in enumerate(sub): s.text(tx, y + 50 + i * 19, t, "s-txt2 s-sm")


# ════════════════════════════════════════════════════════════════════
# 1. 系統總覽（等角）
# ════════════════════════════════════════════════════════════════════
def overview():
    s = S("ov", 900, 700, "系統總覽：上位機（產線主控電腦）送命令給 Control；Control 經控制網指揮上排與下排 Grab（取像主機）、上ip 與 下ip（檢測主機）；"
                         "上排 37 台 raL8192 相機與下排 18 台 L803K 相機經 HPE 5945 交換機接到 Grab；Grab 用粗線直連 ip 送圖（RDMA）。")
    # 地板
    s.y0, s.h = 70, 630
    s.poly([(450, 92), (880, 340), (450, 590), (20, 340)], "s-floor")

    # ── 連線先畫（在盒子下面） ──
    # 上位機 → Control
    s.line(200, 196, 318, 196, "s-line s-thick", "ink")
    # Control → Grab 上/下（8100）
    s.path("M392,214 L392,262 L470,262", "s-line", "ink")
    s.path("M392,214 L392,392 L470,392", "s-line", "ink")
    # Control → Spark（8200，經控制網）
    s.path("M412,172 L440,172 L440,138 L880,138 L880,384 L812,384", "s-line s-dash", "ink")
    s.path("M760,138 L760,206", "s-line s-dash", "ink")
    # Grab → Spark RDMA
    s.line(566, 262, 700, 262, "s-k-upper s-thick", "upper")
    s.line(566, 392, 700, 392, "s-k-lower s-thick", "lower")
    # Spark ↔ Spark
    s.line(760, 300, 760, 340, "s-k-acc s-dot", "acc", start=True)
    # 交換機 → Grab
    s.path("M410,540 L410,482 L508,482 L508,422", "s-k-lower s-thick", "lower")
    s.path("M362,530 L362,440 L452,440 L452,300 L494,300", "s-k-upper s-thick", "upper")

    # ── 上位機 ──
    top, P = s.iso(150, 228, 56, 46, 58)
    # 螢幕（左前面上畫一塊）
    a, b = P(6, 46, 50), P(50, 46, 50)
    c, d = P(50, 46, 16), P(6, 46, 16)
    s.poly([a, b, c, d], "s-f-ink2")
    s.text(100, 262, "上位機", "s-txt s-md s-b s-mid")
    s.text(100, 280, "產線主控電腦", "s-txt2 s-sm s-mid")

    # ── Control ──
    top, P = s.iso(370, 230, 70, 54, 54, "acc")
    s.text(300, 248, "Control", "s-txt s-md s-b s-end")
    s.text(300, 266, "192.168.10.1", "s-txt2 s-sm s-end s-mono")
    s.text(300, 283, "Windows", "s-txt2 s-sm s-end")

    # 8787 標籤
    s.rect(222, 172, 74, 22, "s-box", 11); s.text(259, 188, "送命令", "s-txt s-sm s-b s-mid")
    s.rect(330, 300, 58, 22, "s-box", 11); s.text(359, 316, "指揮", "s-txt s-sm s-b s-mid")
    s.rect(560, 127, 58, 22, "s-box", 11); s.text(589, 143, "指揮", "s-txt s-sm s-b s-mid")

    # ── Grab ×2 ──
    s.iso(530, 300, 66, 44, 50, "upper")
    s.text(470, 230, "上排 Grab", "s-t-upper s-md s-b s-end")
    s.text(470, 247, "192.168.10.21", "s-txt2 s-sm s-end s-mono")
    s.iso(530, 430, 66, 44, 50, "lower")
    s.text(560, 458, "下排 Grab", "s-t-lower s-md s-b")
    s.text(560, 475, "192.168.10.22", "s-txt2 s-sm s-mono")

    # RDMA 標籤
    s.rect(604, 236, 60, 22, "s-s-upper", 11); s.text(634, 252, "粗線", "s-txt s-sm s-b s-mid")
    s.text(634, 282, "192.168.3.x", "s-txt2 s-sm s-mid s-mono")
    s.rect(604, 366, 60, 22, "s-s-lower", 11); s.text(634, 382, "粗線", "s-txt s-sm s-b s-mid")
    s.text(634, 412, "192.168.17.x", "s-txt2 s-sm s-mid s-mono")

    # ── Spark ×2（小方塊） ──
    s.iso(760, 296, 50, 50, 34, "upper")
    s.text(748, 190, "上ip", "s-t-upper s-md s-b s-end")
    s.text(748, 207, "上排檢測", "s-txt2 s-sm s-end")
    s.iso(760, 426, 50, 50, 34, "lower")
    s.text(760, 452, "下ip", "s-t-lower s-md s-b s-mid")
    s.text(760, 469, "下排檢測", "s-txt2 s-sm s-mid")

    # ── 交換機 ──
    top, P = s.iso(420, 610, 150, 40, 18)
    for i in range(12):  # 埠
        q = P(10 + i * 11, 40, 12); q2 = P(17 + i * 11, 40, 12)
        q3 = P(17 + i * 11, 40, 5); q4 = P(10 + i * 11, 40, 5)
        s.poly([q, q2, q3, q4], "s-f-ink2")
    s.text(420, 640, "HPE 5945 交換機", "s-txt s-md s-b s-mid")
    s.text(420, 658, "相機網路", "s-txt2 s-sm s-mid")

    # ── 相機陣列（上排 37、下排 18） ──
    def row(n, fx0, fy0, tone):
        pts = []
        for i in range(n):
            fx = fx0 + i * 6.9; fy = fy0 + i * 4.0
            s.iso(fx, fy, 6, 6, 9, tone)
            pts.append((fx, fy))
        return pts
    up = row(37, 28, 316, "upper")
    lo = row(18, 20, 400, "lower")
    # 相機 → 交換機（細虛線，代表很多條）
    s.path(f"M{up[-1][0]+2:.0f},{up[-1][1]+2:.0f} L330,522", "s-k-upper s-dash")
    s.path(f"M{up[18][0]:.0f},{up[18][1]+2:.0f} L318,528", "s-k-upper s-dash")
    s.path(f"M{lo[-1][0]+2:.0f},{lo[-1][1]+2:.0f} L304,536", "s-k-lower s-dash")
    s.path(f"M{lo[8][0]:.0f},{lo[8][1]+2:.0f} L296,540", "s-k-lower s-dash")

    s.text(150, 344, "上排相機 37 台", "s-t-upper s-md s-b")
    s.text(150, 361, "CCD01–37 ・ raL8192", "s-txt2 s-sm")
    s.text(24, 498, "下排相機 18 台", "s-t-lower s-md s-b")
    s.text(24, 516, "CCD38–55 ・ L803K + iPORT", "s-txt2 s-sm")

    # ── 圖例 ──
    lx, ly = 560, 560
    s.rect(lx, ly, 320, 124, "s-box", 10)
    s.line(lx + 16, ly + 24, lx + 60, ly + 24, "s-line s-thick")
    s.text(lx + 70, ly + 29, "控制網（命令）", "s-txt s-sm")
    s.line(lx + 16, ly + 50, lx + 60, ly + 50, "s-line s-dash")
    s.text(lx + 70, ly + 55, "控制網 → ip", "s-txt s-sm")
    s.line(lx + 16, ly + 76, lx + 38, ly + 76, "s-k-upper s-thick")
    s.line(lx + 40, ly + 76, lx + 60, ly + 76, "s-k-lower s-thick")
    s.text(lx + 70, ly + 81, "粗線送圖 / 相機網路", "s-txt s-sm")
    s.rect(lx + 16, ly + 94, 16, 16, "s-f-upper", 3); s.text(lx + 38, ly + 107, "上排", "s-txt s-sm")
    s.rect(lx + 90, ly + 94, 16, 16, "s-f-lower", 3); s.text(lx + 112, ly + 107, "下排", "s-txt s-sm")
    s.text(lx + 164, ly + 107, "顏色只是分類", "s-txt2 s-sm")
    # Spark↔Spark 說明
    s.text(770, 326, "互連", "s-t-acc s-sm")
    s.save("overview_iso.svg")


# ════════════════════════════════════════════════════════════════════
# 2. 開機 / 關機
# ════════════════════════════════════════════════════════════════════
def icon_switch(s, x, y, tone=""):
    s.rect(x - 34, y - 10, 68, 20, "s-box2", 4)
    for i in range(6): s.rect(x - 28 + i * 10, y - 4, 6, 8, "s-f-ink2", 1)


def icon_camera(s, x, y, tone="upper"):
    s.rect(x - 14, y - 12, 28, 24, f"s-f-{tone}", 4)
    s.circ(x, y, 7, "s-f-card")
    s.circ(x, y, 3.5, f"s-f-{tone}")


def icon_server(s, x, y, tone="acc"):
    for i in range(3):
        s.rect(x - 22, y - 22 + i * 15, 44, 12, f"s-s-{tone}", 3)
        s.circ(x + 14, y - 16 + i * 15, 2.4, f"s-f-{tone}")


def icon_monitor(s, x, y, tone="acc"):
    s.rect(x - 26, y - 22, 52, 34, f"s-s-{tone}", 4)
    s.rect(x - 4, y + 12, 8, 8, "s-f-ink2", 0)
    s.rect(x - 14, y + 20, 28, 4, "s-f-ink2", 2)


def icon_pc(s, x, y):
    s.rect(x - 30, y - 22, 40, 30, "s-box2", 4)
    s.rect(x - 14, y + 8, 8, 8, "s-f-ink2", 0)
    s.rect(x + 16, y - 24, 16, 44, "s-box2", 3)
    s.circ(x + 24, y - 14, 2.4, "s-f-ink2")


def icon_lamps(s, x, y, colors=("ok", "ok", "ok", "ok")):
    for i, c in enumerate(colors): s.circ(x + i * 16, y, 5.5, f"s-f-{c}")


def steps_row(s, items, y0, arrow_color="ink"):
    """items: (編號, 標題, 圖示函式, 等待文字, 色)"""
    n = len(items); gap = 26; w = (900 - 40 - gap * (n - 1)) / n; h = 210
    for i, (no, title, sub, draw, wait, col) in enumerate(items):
        x = 20 + i * (w + gap)
        s.rect(x, y0, w, h, "s-box", 12)
        s.num(x + 24, y0 + 26, no, col, 15)
        s.text(x + 46, y0 + 32, title, "s-txt s-md s-b")
        if sub: s.text(x + 46, y0 + 52, sub, "s-txt2 s-sm")
        draw(x + w / 2, y0 + 105)
        # 等待列
        s.rect(x + 10, y0 + h - 52, w - 20, 42, "s-s-warn", 8)
        hx, hy = x + 28, y0 + h - 31   # 沙漏
        s.poly([(hx - 7, hy - 11), (hx + 7, hy - 11), (hx, hy), (hx + 7, hy + 11), (hx - 7, hy + 11), (hx, hy)], "s-f-warn")
        for j, t in enumerate(wait): s.text(x + 44, (y0 + h - 26) if len(wait) == 1 else (y0 + h - 35 + j * 17), t, "s-txt s-sm")
        if i < n - 1:
            s.line(x + w + 2, y0 + h / 2, x + w + gap - 2, y0 + h / 2, "s-line", arrow_color)


def power_on():
    s = S("pon", 900, 330, "開機順序：① 交換機與相機上電 ② 等 4 台主機（上Grab、下Grab、上ip、下ip）自己開機，電源燈亮 ③ 開 Control 看燈號全綠 ④ 上位機問「就緒？」回就緒。順序錯也會自動重連，只是要等。")
    s.text(20, 30, "開機（建議順序）", "s-txt s-lg s-b")
    items = [
        (1, "交換機 + 相機", "上電", lambda x, y: (icon_switch(s, x, y + 18), icon_camera(s, x - 22, y - 16, "upper"), icon_camera(s, x + 22, y - 16, "lower")), ["相機開機約 30 秒", "交換機孔燈亮"], "acc"),
        (2, "等 4 台主機", "自己開機（不用按）", lambda x, y: (icon_server(s, x - 30, y, "upper"), icon_server(s, x + 30, y, "lower")), ["電源燈亮", "程式自動起來"], "acc"),
        (3, "Control", "開啟，自動連線", lambda x, y: (icon_monitor(s, x, y), icon_lamps(s, x - 18, y - 5)), ["上方燈號", "全部變綠"], "acc"),
        (4, "上位機", "問「就緒？」", lambda x, y: (icon_pc(s, x - 6, y), s.ok_icon(x + 34, y + 18, 11)), ["回「就緒」", "才開始送片"], "ok"),
    ]
    steps_row(s, items, 46)
    s.info_icon(34, 296, 13)
    s.text(56, 302, "順序錯也會自動重連（Control 每 2.5 秒重試），只是要等。主機設成來電自動開機：機櫃上電＝全系統自己起來。", "s-txt s-sm")
    s.save("power_on.svg")


def power_off():
    s = S("poff", 900, 330, "關機順序：① 上位機在兩片之間停止送料 ② Grab 與 ip 按主機電源鍵關機（系統狀態只有「重新開機」，沒有關機）③ 先關 CF-AOI Control 程式視窗，再按 Windows 開始 → 電源 → 關機 ④ 最後關交換機與相機。產線在送料時不要斷電：先請上位機暫停送料。")
    s.text(20, 30, "關機（與開機相反）", "s-txt s-lg s-b")

    def draw1(x, y):
        icon_pc(s, x - 10, y)
        s.rect(x + 30, y - 4, 26, 26, "s-f-warn", 4)
        s.rect(x + 36, y + 2, 5, 14, "s-on", 1); s.rect(x + 45, y + 2, 5, 14, "s-on", 1)

    def draw3(x, y):
        icon_server(s, x - 30, y, "upper"); icon_server(s, x + 30, y, "lower")

    def draw4(x, y):
        icon_switch(s, x, y + 18); icon_camera(s, x - 22, y - 16, "upper"); icon_camera(s, x + 22, y - 16, "lower")

    items = [
        (1, "上位機停止送料", "在兩片之間", draw1, ["這片結果", "已取完"], "acc"),
        (2, "Grab / ip", "按主機電源鍵關機", draw3, ["電源燈熄"], "acc"),
        (3, "關 Control 電腦", "先關程式視窗", lambda x, y: icon_monitor(s, x, y), ["再按 開始 → 電源", "→ 關機"], "acc"),
        (4, "交換機 + 相機", "最後斷電", draw4, ["全部燈熄"], "acc"),
    ]
    steps_row(s, items, 46)
    s.stop_icon(34, 296, 13)
    s.text(56, 302, "產線在送料時不要關機或斷電：先請上位機暫停送料（主控台沒有「取像中」燈）。", "s-txt s-sm")
    s.save("power_off.svg")


# ════════════════════════════════════════════════════════════════════
# 3. 一片玻璃的流程（泳道）
# ════════════════════════════════════════════════════════════════════
def panel_flow():
    s = S("pf", 900, 520, "生產時一片玻璃的流程：上位機（產線主控電腦）送配方並讓相機預熱，再叫 55 台相機同時取像（每台 63 張、每張 0.392 秒），"
                         "Grab 用粗線把影像直接送到 ip，ip 先找對位記號再檢測，最後上位機要結果：缺陷數與未檢或待確認的 CCD。")
    SUB = ' style="font-size:14px"'   # 小字放大：頁面縮放後約 22 px
    lanes = [("上位機", ""), ("Control", "acc"), ("Grab ×2", "upper"), ("ip ×2", "lower")]
    ly0, lh, lx = 64, 108, 116
    cols = [lx + 18 + i * 128 for i in range(6)]   # 每欄左緣，寬 112
    cw = 114
    # 欄頭
    heads = ["① 載配方", "② 取像", "③ 送圖", "④ 對位", "⑤ 檢測", "⑥ 取結果"]
    for i, t in enumerate(heads):
        s.text(cols[i] + cw / 2, 40, t, "s-txt s-md s-b s-mid")
    for k, (name, tone) in enumerate(lanes):
        y = ly0 + k * lh
        s.rect(10, y, 880, lh - 6, "s-lane" if k % 2 == 0 else "s-lane2", 8)
        s.rect(10, y, 96, lh - 6, f"s-s-{tone}" if tone else "s-box2", 8)
        s.text(58, y + lh / 2 + 2, name, "s-txt s-md s-b s-mid")

    def box(col, lane, title, sub=(), tone="", cmd=False):
        x = cols[col]; y = ly0 + lane * lh + 12
        cls = f"s-s-{tone}" if tone else "s-box"
        s.rect(x, y, cw, lh - 30, cls, 8)
        s.text(x + cw / 2, y + 26, title, ("s-txt s-sm s-b s-mid s-mono" if cmd else "s-txt s-md s-b s-mid"))
        for j, t in enumerate(sub): s.text(x + cw / 2, y + 47 + j * 18, t, "s-txt2 s-sm s-mid", SUB)
        return x, y

    box(0, 0, "送配方", ("配方名＋片號",))
    box(1, 0, "開始取像", ("55 台一起拍",))
    box(5, 0, "要結果", ("缺陷數＋待確認",))
    box(0, 1, "轉送", ("配方全送",), "acc")
    box(1, 1, "轉送", ("取像命令",), "acc")
    box(5, 1, "合併結果", ("未檢 / 待確認", "CCD 清單"), "acc")
    box(0, 2, "相機預熱", ("55 台待命",), "upper")
    box(1, 2, "55 台同時", ("63 張 / 台", "0.392 s / 張"), "upper")
    box(2, 2, "粗線直送", ("每張即送",), "upper")
    box(0, 3, "載配方", ("每台相機",), "lower")
    box(3, 3, "找對位記號", ("算平移",), "lower")
    box(4, 3, "檢測", ("缺陷數",), "lower")

    cx = lambda c: cols[c] + cw / 2
    top = lambda l: ly0 + l * lh + 12
    bot = lambda l: ly0 + l * lh + lh - 18
    # 垂直箭頭
    s.line(cx(0), bot(0), cx(0), top(1), "s-line", "ink")
    s.path(f"M{cx(0)-20},{bot(1)} L{cx(0)-20},{top(2)}", "s-line", "ink")
    s.path(f"M{cols[0]+cw+6},{ly0+lh+50} L{cols[0]+cw+8},{ly0+lh+50} L{cols[0]+cw+8},{top(3)+40} L{cols[0]+cw+2},{top(3)+40}", "s-line", "ink")
    s.line(cx(1), bot(0), cx(1), top(1), "s-line", "ink")
    s.line(cx(1), bot(1), cx(1), top(2), "s-line", "ink")
    s.line(cols[1] + cw, top(2) + 39, cols[2], top(2) + 39, "s-k-upper", "upper")
    s.path(f"M{cx(2)},{bot(2)} L{cx(2)},{top(3)+39} L{cols[3]},{top(3)+39}", "s-k-upper s-thick", "upper")
    s.line(cols[3] + cw, top(3) + 39, cols[4], top(3) + 39, "s-k-lower", "lower")
    s.path(f"M{cols[4]+cw},{top(3)+39} L{cols[5]-8},{top(3)+39} L{cols[5]-8},{top(1)+39} L{cols[5]},{top(1)+39}", "s-k-lower", "lower")
    s.line(cx(5), top(1), cx(5), bot(0), "s-line", "ink")
    # 時間軸
    s.line(cols[1], 500, cols[4] + cw, 500, "s-thin", "ink")
    s.text(cols[1], 494, "掃描約 24.7 秒", "s-txt2 s-sm", SUB)
    s.text(cols[4] + cw, 494, "每片約 30 秒", "s-txt2 s-sm s-end", SUB)
    s.save("panel_flow.svg")


# ════════════════════════════════════════════════════════════════════
# 4. 異常卡
# ════════════════════════════════════════════════════════════════════
def issue_card():
    s = S("ic", 900, 560, "異常卡四段式：發生什麼、這片會怎樣、你要做的 1-2-3（可帶按鈕）、即時紀錄；代碼顏色：藍色系統已自動處理、黃色操作員照步驟、黃代碼加紅框（寫「需要工程師」）找工程師；代碼開頭 S 小助手・裝機、T 換型號、P 生產、H 機台狀況、C 設定檔。")
    x0, y0, W = 20, 20, 620
    s.rect(x0, y0, W, 520, "s-box", 14)
    s.rect(x0, y0, 8, 520, "s-f-warn", 4)
    # 標題列
    s.rect(x0 + 24, y0 + 18, 56, 28, "s-f-warn", 6); s.text(x0 + 52, y0 + 38, "P04", "s-on s-md s-b s-mid s-mono")
    s.text(x0 + 92, y0 + 39, "CCD12 對位找不到 Mark", "s-txt s-lg s-b")
    s.text(x0 + W - 18, y0 + 38, "10:21:41 ・ 發生 2 次", "s-txt2 s-sm s-end")

    def sec(n, y, title):
        s.num(x0 + 40, y, n, "acc", 13)
        s.text(x0 + 62, y + 6, title, "s-txt s-md s-b")

    sec(1, y0 + 82, "發生什麼")
    s.text(x0 + 62, y0 + 108, "這片 CCD12 找不到對位 Mark。", "s-txt2 s-md")
    sec(2, y0 + 148, "這片會怎樣")
    s.rect(x0 + 62, y0 + 162, 150, 26, "s-s-warn", 13); s.text(x0 + 137, y0 + 180, "回報「待確認」", "s-txt s-sm s-b s-mid")
    s.text(x0 + 224, y0 + 180, "用沒平移的位置照常檢測", "s-txt2 s-sm")
    sec(3, y0 + 224, "你要做的")
    steps = [("偶爾一片 → 重新定位 / 清潔後重跑", None),
             ("每片都失敗 → 重新選這台的 Mark", "開自動調整"),
             ("很多台同時失敗 → 叫工程師", "收診斷包")]
    for i, (t, b) in enumerate(steps):
        yy = y0 + 250 + i * 40
        s.rect(x0 + 62, yy, W - 82, 34, "s-box2", 8)
        s.text(x0 + 76, yy + 23, f"{i+1}", "s-t-acc s-md s-b")
        s.text(x0 + 96, yy + 23, t, "s-txt s-sm")
        if b: s.button(x0 + W - 34 - (len(b) * 15 + 40), yy + 3, b, "acc")
    sec(4, y0 + 392, "即時紀錄（有紀錄才顯示）")
    for i, (t, m) in enumerate([("10:21:41.2", "系統自動檢查的結果"), ("10:23:10.5", "人員已清潔鏡頭")]):
        yy = y0 + 420 + i * 22
        s.circ(x0 + 70, yy - 5, 4, "s-f-ink2")
        s.text(x0 + 84, yy, t, "s-txt2 s-sm s-mono")
        s.text(x0 + 184, yy, m, "s-txt s-sm")
    s.line(x0 + 70, y0 + 415, x0 + 70, y0 + 437, "s-thin")
    # 關閉按鈕
    s.rect(x0 + W - 230, y0 + 470, 210, 34, "s-boxd", 17)
    s.text(x0 + W - 125, y0 + 492, "我已處理，關閉這張", "s-txt s-sm s-b s-mid")

    # ── 圖例 ──
    lx = 670
    s.text(lx, 52, "代碼顏色", "s-txt s-md s-b")
    leg = [("info", "藍", "系統已自動處理", "只通知"), ("warn", "黃", "操作員", "照步驟排除"), ("bad", "黃", "需要工程師", "紅框・收診斷包")]
    for i, (c, w, a, b) in enumerate(leg):
        yy = 74 + i * 72
        s.rect(lx, yy, 210, 60, f"s-s-{c}", 10)
        s.rect(lx + 12, yy + 14, 34, 32, "s-f-warn" if c == "bad" else f"s-f-{c}", 6)
        if c == "bad":
            s.rect(lx + 8, yy + 10, 42, 40, "s-k-bad", 8)
        s.text(lx + 29, yy + 36, w, "s-on s-md s-b s-mid")
        s.text(lx + 58, yy + 28, a, "s-txt s-md s-b")
        s.text(lx + 58, yy + 48, b, "s-txt2 s-sm")
    s.text(lx, 316, "代碼開頭", "s-txt s-md s-b")
    for i, (k, t) in enumerate([("S", "小助手・裝機"), ("T", "換型號"), ("P", "生產"), ("H", "機台狀況"), ("C", "設定檔")]):
        xx, yy = (lx, 334 + i * 38) if i < 3 else (lx + 128, 334 + (i - 3) * 38)
        s.rect(xx, yy, 34, 28, "s-boxd", 6); s.text(xx + 17, yy + 20, k, "s-txt s-md s-b s-mid s-mono")
        s.text(xx + 42, yy + 20, t, "s-txt s-sm")
    s.info_icon(lx + 14, 470, 12)
    s.lines(lx + 34, 466, ["不確定的結果", "不會回報成 PASS"], "s-txt2 s-sm", 18)
    s.save("issue_card.svg")


# ════════════════════════════════════════════════════════════════════
# 5. 自動調整
# ════════════════════════════════════════════════════════════════════
def autotune():
    s = S("at", 900, 560, "自動調整流程：開存原圖、上位機送一片、使用最新原圖轉檔、開始自動調整（兩台 ip 平分）；結果分為可用、重調、要人看、略過、沒結果；"
                         "要人看的台進檢查修正，最後套用並自動備份舊配方。")
    W = 200; gap = 26; y = 24; h = 78
    top = [(1, "開存原圖", ["存圖開關"]), (2, "送一片", ["上位機送新型號"]), (3, "使用最新原圖", ["ip 轉檔"]), (4, "開始自動調整", ["兩台 ip 平分", "每輪上限 4 分鐘"])]
    for i, (n, t, sub) in enumerate(top):
        x = 20 + i * (W + gap)
        chip(s, x, y, W, h + 6, "acc", t, sub, n)
        if i < 3: s.line(x + W + 2, y + 42, x + W + gap - 2, y + 42, "s-line", "ink")
    # 結果分類
    res = [("ok", "可用", ["參數已調好"]), ("warn", "重調", ["下一片再調", "最多 3 次"]),
           ("bad", "要人看", ["連續 3 次不 OK", "人檢查修正"]), ("info", "略過", ["太暗 / 找不到", "晶片"]),
           ("bad", "沒結果", ["ip 中途斷線"])]
    rw, rg, ry, rh = 158, 22, 196, 104
    xs = [20 + i * (rw + rg) for i in range(5)]
    hub_y = 158
    s.path(f"M{20+3*(W+gap)+W/2},{y+h+6} L{20+3*(W+gap)+W/2},{hub_y} L{xs[0]+rw/2},{hub_y}", "s-line")
    s.line(xs[0] + rw / 2, hub_y, xs[-1] + rw / 2, hub_y, "s-line")
    for i, (c, t, sub) in enumerate(res):
        x = xs[i]
        s.line(x + rw / 2, hub_y, x + rw / 2, ry - 2, f"s-k-{c}", c)
        s.rect(x, ry, rw, rh, f"s-s-{c}", 10)
        s.rect(x, ry, rw, 34, f"s-f-{c}", 10); s.rect(x, ry + 24, rw, 10, f"s-f-{c}", 0)
        s.text(x + rw / 2, ry + 24, t, "s-on s-md s-b s-mid")
        for j, l in enumerate(sub): s.text(x + rw / 2, ry + 60 + j * 19, l, "s-txt s-sm s-mid")
    # 下排：檢查修正 → 套用
    by = 380; bh = 80
    fx, fw = 290, 230
    ax, aw = 610, 270
    chip(s, fx, by, fw, bh, "warn", "檢查修正", ["拉門檻看檢出數", "改晶片框 / 選 Mark"], 5)
    chip(s, ax, by, aw, bh, "ok", "套用", ["寫入每台配方", "舊版自動備份，可還原"], 6)
    s.line(fx + fw + 2, by + 40, ax - 2, by + 40, "s-line", "ink")
    # 分支線
    s.path(f"M{xs[2]+rw/2},{ry+rh} L{xs[2]+rw/2},{by-2}", "s-k-bad", "bad")
    s.path(f"M{xs[0]+rw/2},{ry+rh} L{xs[0]+rw/2},{by+bh+30} L{ax+aw/2-20},{by+bh+30} L{ax+aw/2-20},{by+bh+2}", "s-k-ok", "ok")
    s.path(f"M{xs[3]+rw/2},{ry+rh} L{xs[3]+rw/2},{350} L{ax+40},{350} L{ax+40},{by-2}", "s-k-info s-dash", "info")
    s.text(xs[3] + rw / 2 + 8, 344, "寫入略過清單", "s-t-info s-sm")
    # 迴圈
    s.path(f"M{xs[1]+rw-20},{ry} L{xs[1]+rw-20},{176} L{20+1*(W+gap)+W-30},{176} L{20+1*(W+gap)+W-30},{y+h+8}", "s-k-warn s-dash", "warn")
    s.text(20 + 1 * (W + gap) + W - 24, 140, "下一片", "s-t-warn s-sm")
    s.path(f"M{xs[4]+rw-22},{ry} L{xs[4]+rw-22},{y+h+10}", "s-k-bad s-dash", "bad")
    s.text(xs[4] + 8, ry + rh + 22, "恢復後「重調未完成的 N 台」", "s-t-bad s-sm")
    # 底註
    s.info_icon(34, 528, 12)
    s.text(54, 533, "套用後存原圖自動關閉；上位機下一次載配方（CF_LOAD_RECIPE）時生效。", "s-txt s-sm")
    s.save("autotune_flow.svg")


# ════════════════════════════════════════════════════════════════════
# 6. 裝機設定
# ════════════════════════════════════════════════════════════════════
def setup():
    s = S("su", 900, 400, "裝機設定四步：⓪ 主機與網路、① 相機 IP 與綁定、② 運算分配、③ 自動調整，每步列出 2 到 3 個關鍵動作。")
    cards = [
        ("⓪", "主機與網路", "acc", [("重新讀取", "4 台都「線上」＊"), ("看網口檢查", "全部打勾"), ("全部連線測試", "全部綠點")]),
        ("①", "相機 IP 與綁定", "upper", [("掃描相機", "自動認相機"), ("新相機套用", "寫名稱 + IP 讀回"), ("看 55 格", "綠＝在線相符")]),
        ("②", "運算分配", "lower", [("平分", "依編號平分"), ("填送圖位址", "工程師填"), ("套用分配", "Grab 重啟後生效；有 ⚠ 再按一次")]),
        ("③", "自動調整", "ok", [("開存原圖", "送一片新型號"), ("開始自動調整", "看結果分類"), ("套用", "自動備份")]),
    ]
    W, gap = 200, 26
    for i, (n, t, c, acts) in enumerate(cards):
        x = 20 + i * (W + gap); y = 20
        s.rect(x, y, W, 330, "s-box", 12)
        s.rect(x, y, W, 60, f"s-f-{c}", 12); s.rect(x, y + 48, W, 12, f"s-f-{c}", 0)
        s.text(x + 18, y + 40, n, "s-on s-xl s-b")
        s.text(x + 50, y + 38, t, "s-on s-md s-b")
        for j, (a, b) in enumerate(acts):
            yy = y + 80 + j * 82
            s.rect(x + 12, yy, W - 24, 68, f"s-s-{c}", 8)
            s.poly([(x + 24, yy + 15), (x + 24, yy + 29), (x + 35, yy + 22)], f"s-f-{c}")
            s.text(x + 42, yy + 27, a, "s-txt s-md s-b")
            s.text(x + 24, yy + 52, b, "s-txt2 s-sm")
        if i < 3: s.line(x + W + 2, y + 30, x + W + gap - 2, y + 30, "s-line", "ink")
    s.warn_icon(36, 375, 0.6)
    s.text(56, 382, "改網口 IP：120 秒內按「確認保留」否則自動還原；生產中（60 秒內有取像）不能改。", "s-txt s-sm")
    s.save("setup_flow.svg")


# ════════════════════════════════════════════════════════════════════
# 7. 離線判斷樹
# ════════════════════════════════════════════════════════════════════
def offline():
    # 2026-12-08 審稿：字太小 → 改 1600 寬、字 21–24（頁面縮放約 1.08 → ≥ 22 px）；原本右側三張卡片的內容併進圖裡。
    s = S("ol", 1600, 700, "離線判斷樹：每 2.5 秒問一次，連續 2 次沒回應（約 5–13 秒）判離線；接著自動檢查 ① 主機有沒有回應、② 主機上的管理程式、③ 取像 / 檢測程式，"
                         "分別判斷為主機關機或斷線、主機卡住、程式停了，各有處理步驟；等不及修好可降級運轉（先經班長或維修工程師同意）；恢復時先重送配方再回就緒，卡片自己消失。")

    def t(x, y, txt, z=21, cls="s-txt", b=False, a=""):
        s.text(x, y, txt, f"{cls}{' s-b' if b else ''}{' s-' + a if a else ''}", f' style="font-size:{z}px"')

    cx = 640
    s.rect(cx - 230, 8, 460, 76, "s-box2", 12)
    t(cx, 40, "每 2.5 秒問一次", 24, b=True, a="mid")
    t(cx, 70, "第 1 次沒回應：只記錄", 21, "s-txt2", a="mid")
    s.line(cx, 84, cx, 102, "s-line", "ink")
    s.rect(cx - 300, 104, 600, 54, "s-s-warn", 12)
    t(cx, 139, "連續 2 次沒回應（約 5–13 秒）→ 判離線（P01 卡）", 23, b=True, a="mid")
    s.line(cx, 158, cx, 198, "s-line", "ink")

    ds = [(1, "主機有回應？", 245), (2, "管理程式？", 385), (3, "檢測程式？", 525)]
    concl = [("bad", "主機關機 / 斷線", ["看電源燈 → 開機", "查網路線兩端燈號", "當機 → 長按電源重開"]),
             ("warn", "主機卡住", ["等 1 分鐘", "系統狀態「重新開機」", "不行 → 按主機電源"]),
             ("warn", "程式停了", ["自動重啟，等 30 秒", "30 秒沒好 → 通知維修工程師（卡片有「重新啟動」鈕）", "常發生 → 收診斷包"])]
    for i, (n, label, cy) in enumerate(ds):
        s.poly([(cx, cy - 44), (cx + 130, cy), (cx, cy + 44), (cx - 130, cy)], "s-s-acc")
        s.circ(cx - 84, cy, 17, "s-f-acc")
        t(cx - 84, cy + 8, str(n), 21, "s-on", True, "mid")
        t(cx + 14, cy + 8, label, 23, b=True, a="mid")
        s.line(cx + 130, cy, 856, cy, "s-k-bad", "bad")
        t(800, cy - 12, "✕", 22, "s-t-bad", True, "mid")
        c, title, steps = concl[i]
        bx, by = 860, cy - 64
        s.rect(bx, by, 720, 128, f"s-s-{c}", 12)
        t(bx + 20, by + 34, title, 24, b=True)
        for j, l in enumerate(steps):
            t(bx + 20, by + 64 + j * 26, f"{j + 1}  {l}", 21)
        if i < 2:
            s.line(cx, cy + 44, cx, ds[i + 1][2] - 46, "s-k-ok", "ok")
            t(cx + 14, cy + 74, "✓ 通", 21, "s-t-ok", True)
    s.line(cx, 569, cx, 590, "s-k-ok", "ok")
    s.rect(cx - 190, 592, 380, 44, "s-box2", 10)
    t(cx, 622, "判斷不出（剛恢復 / 網路抖動）", 21, "s-txt2", a="mid")
    # 左側：恢復、離線期間
    s.rect(20, 181, 380, 200, "s-s-ok", 12)
    t(40, 218, "恢復時", 24, b=True)
    for j, l in enumerate(["① 先重送配方、重新預熱", "② 完成前回「未就緒」", "③ 卡片自己消失"]):
        t(40, 258 + j * 36, l, 21)
    s.rect(20, 401, 380, 188, "s-box2", 12)
    t(40, 438, "離線期間", 24, b=True)
    for j, l in enumerate(["上位機問「就緒」", "→ 回「未就緒」（附原因）", "不送新片"]):
        t(40, 478 + j * 36, l, 21, "s-txt2")
    # 底部：降級
    s.path(f"M{cx},636 L{cx},648", "s-k-info", "info")
    s.rect(20, 650, 1560, 48, "s-s-info", 12)
    t(40, 682, "等不及修好？", 23, b=True)
    s.rect(200, 655, 150, 38, "s-f-info", 19)
    s.poly([(216, 664), (216, 684), (232, 674)], "s-on")
    t(242, 682, "降級運轉", 21, "s-on", True)
    t(370, 682, "Grab 離線 → 改用一台 Grab ・ ip 離線 → 改由一台 ip 算", 21)
    t(1560, 682, "先經班長或維修工程師同意", 21, "s-t-warn", True, "end")
    s.save("offline_tree.svg")


# ════════════════════════════════════════════════════════════════════
# 8. 降級
# ════════════════════════════════════════════════════════════════════
def degrade():
    s = S("dg", 900, 640, "降級運轉三種：A 停用相機（缺的相機每片回報未檢）、B 改用一台 Grab（活著的 Grab 開接替程式取兩排）、C 改由一台 ip 計算（會變慢但不漏檢）。"
                         "規則：先檢查全部通過才能切、只在兩片之間切換、恢復要人按。")

    def node(x, y, t, tone, dead=False, w=74):
        s.rect(x, y, w, 30, f"s-s-{tone}" if not dead else "s-ghost", 6)
        s.text(x + w / 2, y + 20, t, ("s-txt" if not dead else "s-txt2") + " s-sm s-b s-mid")
        if dead: s.cross(x + w - 4, y + 2, 9)

    def cams(x, y, n, tone, dead_idx=()):
        for i in range(n):
            if i in dead_idx:
                s.rect(x + i * 16, y, 12, 12, "s-ghost", 2)
            else:
                s.rect(x + i * 16, y, 12, 12, f"s-f-{tone}", 2)

    rows = [("A", "停用相機", "相機找不到"), ("B", "改用一台 Grab", "Grab 離線"), ("C", "改由一台 ip 算", "ip 離線")]
    for r, (k, t, why) in enumerate(rows):
        y = 16 + r * 170
        s.rect(10, y, 880, 156, "s-box", 12)
        s.rect(10, y, 150, 156, "s-box2", 12)
        s.rect(28, y + 18, 38, 38, "s-f-info", 8); s.text(47, y + 45, k, "s-on s-lg s-b s-mid")
        s.lines(28, y + 82, [t], "s-txt s-md s-b")
        s.text(28, y + 106, why, "s-txt2 s-sm")
        s.text(250, y + 24, "正常", "s-txt2 s-sm s-b s-mid")
        s.text(560, y + 24, "降級後", "s-t-info s-sm s-b s-mid")
        s.line(395, y + 80, 425, y + 80, "s-k-info s-thick", "info")
        by = y + 40
        if k == "A":
            for (ox, dead) in [(180, False), (470, True)]:
                cams(ox, by + 6, 6, "upper", (2,) if dead else ())
                if dead: s.cross(ox + 2 * 16 + 6, by + 2, 8)
                for i in range(6):
                    if not (dead and i == 2): s.line(ox + 6 + i * 16, by + 20, ox + 50, by + 60, "s-hair")
                node(ox + 14, by + 62, "Grab", "upper")
            s.text(680, by + 30, "其他相機照常", "s-txt s-sm")
            s.text(680, by + 52, "這台每片回報", "s-txt s-sm")
            s.text(680, by + 72, "「未檢 CCD」", "s-txt s-sm s-b")
            s.text(680, by + 98, "超過 3 台會提醒", "s-txt2 s-sm")
        elif k == "B":
            for (ox, dead) in [(180, False), (470, True)]:
                cams(ox, by + 6, 4, "upper"); cams(ox + 100, by + 6, 4, "lower")
                node(ox + 0, by + 66, "上排 Grab", "upper", w=88)
                node(ox + 100, by + 66, "下排 Grab", "lower", dead, w=88)
                s.line(ox + 30, by + 20, ox + 40, by + 64, "s-k-upper", "upper")
                if not dead:
                    s.line(ox + 130, by + 20, ox + 140, by + 64, "s-k-lower", "lower")
                else:
                    s.path(f"M{ox+120},{by+20} L{ox+60},{by+64}", "s-k-lower s-dash", "lower")
            s.text(700, by + 30, "接替程式取兩排", "s-txt s-sm")
            s.text(700, by + 52, "需：交換機接到", "s-txt2 s-sm")
            s.text(700, by + 72, "這台、頻寬夠", "s-txt2 s-sm")
        else:
            for (ox, dead) in [(180, False), (470, True)]:
                node(ox, by + 4, "上排 Grab", "upper", w=88)
                node(ox + 100, by + 4, "下排 Grab", "lower", w=88)
                node(ox, by + 74, "上ip", "upper", w=88)
                node(ox + 100, by + 74, "下ip", "lower", dead, w=88)
                s.line(ox + 44, by + 36, ox + 44, by + 72, "s-k-upper", "upper")
                if not dead:
                    s.line(ox + 144, by + 36, ox + 144, by + 72, "s-k-lower", "lower")
                else:
                    s.path(f"M{ox+134},{by+36} L{ox+70},{by+72}", "s-k-lower s-dash", "lower")
            s.text(700, by + 30, "上ip 多收一排", "s-txt s-sm")
            s.text(700, by + 52, "會變慢", "s-t-warn s-sm s-b")
            s.text(700, by + 72, "但不漏檢", "s-t-ok s-sm s-b")
    # 規則列
    y = 534
    s.rect(10, y, 880, 94, "s-s-info", 12)
    rules = [(1, "先檢查", "全部 ✓ 才能切"), (2, "兩片之間切換", "下一片生效"), (3, "恢復要人按", "「恢復正常配置」")]
    for i, (n, a, b) in enumerate(rules):
        x = 40 + i * 290
        s.num(x + 14, y + 46, n, "info", 16)
        s.text(x + 40, y + 42, a, "s-txt s-md s-b")
        s.text(x + 40, y + 64, b, "s-txt2 s-sm")
        if i < 2: s.line(x + 230, y + 46, x + 270, y + 46, "s-k-info", "info")
    s.save("degrade.svg")


# ════════════════════════════════════════════════════════════════════
# 9. 符號說明
# ════════════════════════════════════════════════════════════════════
def symbols():
    s = S("sy", 900, 470, "符號說明：警告、危險或禁止、提示、標註編號、按鈕；異常代碼 S 小助手・裝機、T 換型號、P 生產、H 機台狀況、C 設定檔；代碼顏色藍 = 自動處理、黃 = 操作員、黃代碼加紅框 = 需要工程師；相機格子狀態燈綠、青、灰、紅與未綁定。")
    s.text(20, 30, "圖示", "s-txt s-md s-b")
    W = 164; y = 44
    items = [("warn", "警告", "照做可避免出錯"), ("stop", "危險 / 禁止", "不可以這樣做"), ("info", "提示", "知道就好"),
             ("num", "標註編號", "對照圖上位置"), ("btn", "按鈕", "畫面上按這個")]
    for i, (k, t, d) in enumerate(items):
        x = 20 + i * (W + 10)
        s.rect(x, y, W, 120, "s-box", 10)
        cx, cy = x + W / 2, y + 42
        if k == "warn": s.warn_icon(cx, cy, 0.9)
        elif k == "stop": s.stop_icon(cx, cy, 18)
        elif k == "info": s.info_icon(cx, cy, 18)
        elif k == "num": s.num(cx - 20, cy, 1, "acc", 15); s.num(cx + 20, cy, 2, "acc", 15)
        else: s.button(cx - 40, cy - 14, "按鈕", "acc", 80)
        s.text(cx, y + 88, t, "s-txt s-md s-b s-mid")
        s.text(cx, y + 108, d, "s-txt2 s-sm s-mid")

    s.text(20, 196, "異常代碼", "s-txt s-md s-b")
    y = 210
    for i, (k, t) in enumerate([("S", "小助手・裝機"), ("T", "換型號"), ("P", "生產"), ("H", "機台狀況"), ("C", "設定檔")]):
        x = 20 + [0, 160, 270, 360, 500][i]
        s.rect(x, y, 34, 30, "s-boxd", 6); s.text(x + 17, y + 21, k, "s-txt s-md s-b s-mid s-mono")
        s.text(x + 42, y + 21, t, "s-txt s-sm")
    y = 250
    for i, (c, t) in enumerate([("info", "藍 系統已自動處理"), ("warn", "黃 操作員"), ("bad", "黃＋紅框 需要工程師")]):
        x = 20 + i * 280
        s.rect(x, y, 56, 30, "s-f-warn" if c == "bad" else f"s-f-{c}", 6); s.text(x + 28, y + 21, "P10" if c == "info" else ("P04" if c == "warn" else "P07"), "s-on s-sm s-b s-mid s-mono")
        if c == "bad":
            s.rect(x - 4, y - 4, 64, 38, "s-k-bad", 8)
        s.text(x + 68, y + 21, t, "s-txt s-sm")

    s.text(20, 320, "相機格子（裝機設定 ①）", "s-txt s-md s-b")
    y = 336
    lamps = [("ok", "在線且相符"), ("acc", "已綁定（未掃描）"), ("ink2", "已綁定但沒掃到"), ("bad", "衝突"), (None, "未綁定")]
    for i, (c, t) in enumerate(lamps):
        x = 20 + i * 178
        if c: s.rect(x, y, 34, 34, f"s-f-{c}", 6)
        else: s.rect(x, y, 34, 34, "s-box2", 6)
        s.text(x + 17, y + 23, "12", ("s-on" if c else "s-txt2") + " s-sm s-b s-mid")
        s.text(x + 44, y + 23, t, "s-txt s-sm")
    s.text(20, 410, "主機燈號 / 負載", "s-txt s-md s-b")
    y = 426
    for i, (c, t) in enumerate([("ok", "線上 / 正常"), ("warn", "注意（負載 ≥ 85%）"), ("bad", "離線 / 超過 100%")]):
        x = 20 + i * 240
        s.circ(x + 10, y + 12, 9, f"s-f-{c}")
        s.text(x + 28, y + 17, t, "s-txt s-sm")
    s.save("symbols.svg")


# ════════════════════════════════════════════════════════════════════
# 10. 安全注意
# ════════════════════════════════════════════════════════════════════
def safety():
    s = S("sf", 900, 300, "安全注意：產線在送料時不要拔相機線或斷電（主控台沒有「取像中」燈，先請上位機暫停送料）；改 IP 前確認沒在跑片；關機照順序；異常卡處理完才關閉，不確定就收診斷包。")
    W, gap = 204, 14
    tiles = [("stop", "送料中勿拔線", ["相機線、電源", "都不要動"]),
             ("stop", "跑片中不改位址", ["先請上位機", "暫停送片"]),
             ("warn", "關機照順序", ["上位機 → 主機", "→ Control → 交換機"]),
             ("warn", "處理完才關卡", ["不確定就按", "「收診斷包」"])]
    for i, (k, t, d) in enumerate(tiles):
        x = 20 + i * (W + gap); y = 16
        c = "bad" if k == "stop" else "warn"
        s.rect(x, y, W, 268, f"s-s-{c}", 14)
        cx, cy = x + W / 2, y + 92
        s.circ(cx, cy, 58, "s-f-card")
        if i == 0:
            icon_camera(s, cx - 14, cy - 6, "upper")
            s.path(f"M{cx},{cy-6} C{cx+20},{cy-6} {cx+14},{cy+24} {cx+30},{cy+24}", "s-line s-thick")
            s.stop_icon(cx + 30, cy + 26, 16)
        elif i == 1:
            s.rect(cx - 36, cy - 26, 60, 40, "s-box2", 4)
            s.text(cx - 6, cy - 1, "IP", "s-txt s-md s-b s-mid s-mono")
            s.stop_icon(cx + 26, cy + 20, 16)
        elif i == 2:
            for j in range(4):
                s.num(cx - 36 + j * 24, cy - 6 + (j % 2) * 18, j + 1, "warn", 11)
        else:
            s.rect(cx - 34, cy - 32, 60, 56, "s-box", 6)
            s.rect(cx - 34, cy - 32, 7, 56, "s-f-warn", 3)
            for j in range(3): s.rect(cx - 20, cy - 20 + j * 14, 36, 5, "s-bar", 2)
            s.warn_icon(cx + 30, cy + 22, 0.7)
        s.text(cx, y + 186, t, "s-txt s-md s-b s-mid")
        for j, l in enumerate(d): s.text(cx, y + 214 + j * 20, l, "s-txt2 s-sm s-mid")
    s.save("safety.svg")


if __name__ == "__main__":
    os.makedirs(OUT, exist_ok=True)
    for f in (overview, power_on, power_off, panel_flow, issue_card, autotune, setup, offline, degrade, symbols, safety):
        f()
    print("ok")
