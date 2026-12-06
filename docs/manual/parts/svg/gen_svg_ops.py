#!/usr/bin/env python3
"""操作手冊「圖解頁」SVG（2026-12 改版）：三段網路、維運小助手、網路健檢、接線與換硬體、備援、既有頁改圖。

輸出到 docs/manual/parts/svg/*.svg（build_manual.py 以 {{SVG:名稱}} 內嵌）。
設計：1600 寬 viewBox、字少圖多；顏色一律 class（svg.css 的 s-* token，淺色 / 深色 / 列印共用）；
每張都有 role="img" + aria-label（S.render 產生）。

用法：python3 docs/manual/parts/svg/gen_svg_ops.py
"""
import math
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from gen_svg import S as _S  # noqa: E402


class S(_S):
    """箭頭頭放大（1600 寬圖用）。"""

    def render(self):
        return super().render().replace('markerWidth="11" markerHeight="11"', 'markerWidth="22" markerHeight="22"')


# ════════════════════════════════════════════════════════════════════
# 小工具
# ════════════════════════════════════════════════════════════════════
def T(s, x, y, t, z=24, c="s-txt", a="", b=False, mono=False):
    cls = f"{c} s-z{z}" + (" s-b" if b else "") + (" s-mono" if mono else "") + {"": "", "m": " s-mid", "e": " s-end"}[a]
    s.text(x, y, t, cls)


def TL(s, x, y, arr, z=24, c="s-txt", a="", b=False, lh=None, mono=False):
    lh = lh or int(z * 1.35)
    for i, t in enumerate(arr):
        T(s, x, y + i * lh, t, z, c, a, b and i == 0, mono)


def N(s, x, y, n, tone="acc", r=22, z=26):
    """圓形編號。"""
    s.circ(x, y, r, f"s-f-{tone}")
    T(s, x, y + z * 0.36, str(n), z, "s-on", "m", True)


def lamp(s, x, y, r=12, tone="ok", glow=True):
    if glow:
        s.circ(x, y, r * 1.9, f"s-glow-{tone}" if tone in ("ok", "bad", "warn") else "s-f-card2")
    s.circ(x, y, r, f"s-f-{tone}")


def btn(s, x, y, w, h, label, tone="acc", z=26):
    s.rect(x, y, w, h, f"s-f-{tone}", h / 2)
    T(s, x + w / 2, y + h / 2 + z * 0.36, label, z, "s-on", "m", True)


def btn_ghost(s, x, y, w, h, label, tone="acc", z=24):
    s.rect(x, y, w, h, f"s-s-{tone}", h / 2)
    T(s, x + w / 2, y + h / 2 + z * 0.36, label, z, "s-txt", "m", True)


def cursor(s, x, y, k=1.0):
    pts = [(0, 0), (0, 40), (10, 31), (17, 46), (24, 43), (17, 28), (30, 28)]
    s.poly([(x + a * k, y + b * k) for a, b in pts], "s-f-ink")


def ok_mark(s, x, y, r=16):
    s.ok_icon(x, y, r)


def bad_mark(s, x, y, r=16):
    s.cross(x, y, r, "bad")


def tip(s, x, y, w, lines, tone="info", z=24, h=None):
    """提示框：左邊圓形 i、右邊一兩行字。"""
    h = h or (24 + len(lines) * int(z * 1.4))
    s.rect(x, y, w, h, f"s-s-{tone}", 12)
    s.circ(x + 34, y + h / 2, 18, f"s-f-{tone}")
    T(s, x + 34, y + h / 2 + 9, "i" if tone == "info" else ("!" if tone in ("warn", "bad") else "✓"), 26, "s-on", "m", True)
    TL(s, x + 66, y + h / 2 - (len(lines) - 1) * z * 0.7 + z * 0.36, lines, z, "s-txt", lh=int(z * 1.4))


# ── 設備小圖示（cx, cy = 中心） ──
def ic_pc(s, cx, cy, tone="acc", k=1.0):
    s.rect(cx - 32 * k, cy - 28 * k, 64 * k, 44 * k, f"s-f-{tone}", 5)
    s.rect(cx - 26 * k, cy - 22 * k, 52 * k, 32 * k, "s-f-card", 3)
    s.rect(cx - 4 * k, cy + 16 * k, 8 * k, 9 * k, "s-f-ink2", 1)
    s.rect(cx - 18 * k, cy + 24 * k, 36 * k, 6 * k, "s-f-ink2", 2)


def ic_server(s, cx, cy, tone="acc", k=1.0):
    s.rect(cx - 30 * k, cy - 28 * k, 60 * k, 56 * k, f"s-f-{tone}", 6)
    for i in range(3):
        s.rect(cx - 22 * k, cy - 19 * k + i * 15 * k, 32 * k, 7 * k, "s-f-card", 2)
    s.circ(cx + 18 * k, cy - 15 * k, 4 * k, "s-f-ok")


def ic_spark(s, cx, cy, tone="acc", k=1.0):
    s.rect(cx - 30 * k, cy - 26 * k, 60 * k, 52 * k, f"s-f-{tone}", 10)
    for i in range(3):
        for j in range(2):
            s.circ(cx - 14 * k + i * 14 * k, cy - 8 * k + j * 16 * k, 4 * k, "s-f-card")


def ic_switch(s, cx, cy, tone="info", k=1.0):
    s.rect(cx - 38 * k, cy - 16 * k, 76 * k, 32 * k, f"s-f-{tone}", 5)
    for i in range(6):
        s.rect(cx - 30 * k + i * 11 * k, cy - 6 * k, 8 * k, 8 * k, "s-f-card", 1)


def ic_cam(s, cx, cy, tone="upper", k=1.0):
    s.rect(cx - 18 * k, cy - 14 * k, 30 * k, 28 * k, f"s-f-{tone}", 4)
    s.rect(cx + 12 * k, cy - 9 * k, 9 * k, 18 * k, f"s-f-{tone}", 2)
    s.circ(cx - 3 * k, cy, 7 * k, "s-f-card")


ICONS = {"pc": ic_pc, "server": ic_server, "spark": ic_spark, "switch": ic_switch, "cam": ic_cam}


def host(s, x, y, w, h, tone, icon, name, lines=(), z=28, dashed=False):
    """設備卡：左上圖示、右邊名稱、下面幾行（第一行 mono）。"""
    s.rect(x, y, w, h, "s-ghostbox" if dashed else f"s-s-{tone}", 14)
    ICONS[icon](s, x + 48, y + 48, tone, 0.9)
    T(s, x + 96, y + 58, name, z, "s-ghosttxt" if dashed else "s-txt", b=True)
    for i, t in enumerate(lines):
        T(s, x + 22, y + 112 + i * 34, t, 24 if i == 0 else 22, "s-txt" if i == 0 else "s-txt2", mono=(i == 0))


def port(s, cx, cy, tone="ink2", led="ok", w=70, h=46):
    s.rect(cx - w / 2, cy - h / 2, w, h, "s-box2", 6)
    s.rect(cx - w / 2 + 10, cy - h / 2 + 12, w - 20, h - 22, f"s-f-{tone}", 3)
    if led:
        s.circ(cx + w / 2 - 9, cy - h / 2 + 7, 4, f"s-f-{led}")


def cable(s, d, tone, w=7, dash=False, arrow=None):
    cls = f"s-cable s-c-{tone}" + (" s-dash" if dash else "")
    if w != 7:
        cls = f"s-line s-c-{tone} s-w{w}" + (" s-dash" if dash else "")
    s.path(d, cls, arrow)


def legend_line(s, x, y, tone, label, dash=False, z=24):
    cable(s, f"M{x},{y} L{x + 60},{y}", tone, 7, dash)
    T(s, x + 74, y + 8, label, z)


# ════════════════════════════════════════════════════════════════════
# 三段網路
# ════════════════════════════════════════════════════════════════════
def net_all():
    s = S("na", 1600, 760, "三段網路總覽：控制網（藍，MTU 1500）連 Control、上 Grab、下 Grab、spark-03；"
                          "相機網（青，MTU 9000）由相機經 5945 交換機接到兩台 Grab；RDMA 直連（紫 / 桃紅，MTU 9000）"
                          "上 Grab 接 spark-02、下 Grab 接 spark-03；兩台 Spark 之間另有直連線只給小助手用。")
    # 控制網（先畫在底下）
    cable(s, "M150,300 L150,60 L1575,60 L1575,555 L1550,555", "acc", 5)
    cable(s, "M1000,60 L1000,110", "acc", 5)
    cable(s, "M150,430 L150,690 L1000,690 L1000,620", "acc", 5)
    # 相機網
    cable(s, "M520,160 L640,160 L640,335", "info", 3)
    cable(s, "M520,560 L640,560 L640,445", "info", 3)
    cable(s, "M800,372 L840,372 L840,175 L880,175", "info")
    cable(s, "M800,408 L840,408 L840,555 L880,555", "info")
    # RDMA
    cable(s, "M1120,175 L1310,175", "upper")
    cable(s, "M1120,555 L1310,555", "lower")
    T(s, 1215, 160, "RDMA", 22, "s-t-upper", "m", True)
    T(s, 1215, 540, "RDMA", 22, "s-t-lower", "m", True)
    # Spark ↔ Spark
    cable(s, "M1500,240 L1500,490", "ink2", 3, dash=True)
    T(s, 1486, 380, "177 / 178", 22, "s-txt2", "e", mono=True)
    T(s, 1486, 410, "小助手用", 22, "s-txt2", "e")

    host(s, 40, 300, 220, 130, "acc", "pc", "Control", ["192.168.10.1"])
    host(s, 880, 110, 240, 130, "upper", "server", "上 Grab", ["192.168.10.21"])
    host(s, 880, 490, 240, 130, "lower", "server", "下 Grab", ["192.168.10.22"])
    host(s, 1310, 110, 240, 130, "upper", "spark", "spark-02", ["192.168.3.1"])
    host(s, 1310, 490, 240, 130, "lower", "spark", "spark-03", ["192.168.10.12"])
    T(s, 1316, 270, "沒有控制網口", 22, "s-txt2")
    host(s, 560, 335, 240, 110, "info", "switch", "5945", [])
    T(s, 680, 432, "相機交換機", 22, "s-txt2", "m")
    for i in range(5):
        ic_cam(s, 336 + i * 40, 150, "upper", 0.75)
        ic_cam(s, 336 + i * 40, 550, "lower", 0.75)
    T(s, 420, 205, "上排 CCD01–37", 22, "s-t-upper", "m", True)
    T(s, 420, 605, "下排 CCD38–55", 22, "s-t-lower", "m", True)

    legend_line(s, 260, 735, "acc", "控制網  MTU 1500")
    legend_line(s, 700, 735, "info", "相機網  MTU 9000")
    legend_line(s, 1140, 735, "upper", "RDMA 直連  MTU 9000")
    s.save("net_all.svg")


def net_ctrl():
    s = S("nc", 1600, 720, "控制網 192.168.10.x，MTU 1500，不設閘道：Control 192.168.10.1、上 Grab 192.168.10.21、"
                          "下 Grab 192.168.10.22、spark-03 192.168.10.12；spark-02 沒有控制網口，Control 經上 Grab 轉送到 192.168.3.1。")
    bus_y = 360
    cable(s, f"M60,{bus_y} L1540,{bus_y}", "acc", 7)
    T(s, 70, bus_y + 44, "控制網 192.168.10.x", 26, "s-t-acc", b=True)
    cards = [(60, "acc", "pc", "Control", ["192.168.10.1", "任一網口"]),
             (450, "upper", "server", "上 Grab", ["192.168.10.21", "板載網口 enp3s0"]),
             (840, "lower", "server", "下 Grab", ["192.168.10.22", "板載網口"]),
             (1230, "lower", "spark", "spark-03", ["192.168.10.12", "RJ45 網口"])]
    for x, tone, ic, name, ls in cards:
        cable(s, f"M{x + 150},{90 + 180} L{x + 150},{bus_y}", "acc", 5)
        s.circ(x + 150, bus_y, 9, "s-f-acc")
        host(s, x, 90, 300, 180, tone, ic, name, ls)
    # spark-02 經上 Grab
    cable(s, f"M640,270 L640,{bus_y - 12}", "upper", 3, dash=True)
    cable(s, f"M640,{bus_y + 12} L640,470", "upper", 3, dash=True, arrow="upper")
    host(s, 450, 470, 300, 175, "upper", "spark", "spark-02", ["192.168.3.1", "沒有控制網口"], dashed=False)
    T(s, 660, 430, "經上 Grab 轉送", 22, "s-t-upper", b=True)
    # 右下：規則
    chips = [("MTU 1500", "acc"), ("不設閘道", "acc"), ("不連外網", "acc")]
    for i, (t, tone) in enumerate(chips):
        s.rect(850 + i * 230, 480, 210, 56, f"s-s-{tone}", 28)
        T(s, 955 + i * 230, 518, t, 26, "s-txt", "m", True)
    T(s, 850, 590, "服務埠", 24, "s-txt2", b=True)
    ports = [("8787", "上位機"), ("8100", "Grab"), ("8200", "Spark"), ("8300", "代理")]
    for i, (p, t) in enumerate(ports):
        x = 850 + i * 175
        s.rect(x, 605, 160, 80, "s-box2", 10)
        T(s, x + 80, 640, p, 28, "s-txt", "m", True, mono=True)
        T(s, x + 80, 672, t, 20, "s-txt2", "m")
    s.save("net_ctrl.svg")


def net_cam():
    s = S("nm", 1600, 760, "相機網 MTU 9000：相機插 5945 交換機任一 1G 埠都可以；上排 CCD01–37 為 192.168.5.nn、"
                          "下排 CCD38–55 為 192.168.4.nn；上 Grab 相機口 192.168.5.200 / 192.168.4.2 接 HGE1/0/25，"
                          "下 Grab 相機口 192.168.4.3 接 HGE1/0/27。")
    T(s, 60, 40, "上排 192.168.5.nn", 26, "s-t-upper", b=True, mono=True)
    T(s, 400, 40, "下排 192.168.4.nn", 26, "s-t-lower", b=True, mono=True)
    T(s, 740, 40, "nn = CCD 編號（CCD05 → 192.168.5.5）", 24, "s-txt2")
    # 交換機本體
    sx, sy, sw, sh = 60, 320, 1000, 200
    s.rect(sx, sy, sw, sh, "s-s-info", 16)
    T(s, sx + 780, sy + 186, "5945 交換機", 26, "s-txt", b=True)
    px = [sx + 40 + i * 33 for i in range(24)]
    for r in range(2):
        for i, x in enumerate(px):
            s.rect(x, sy + 64 + r * 46, 26, 34, "s-box2", 3)
            s.rect(x + 5, sy + 72 + r * 46, 16, 20, "s-f-ink2", 2)
    T(s, sx + 895, sy + 42, "100G", 24, "s-t-info", "m", True)
    for i, lab in enumerate(["25", "27"]):
        x = sx + 860 + i * 70
        port(s, x, sy + 110, "info", "ok", 58, 60)
        T(s, x, sy + 120, lab, 22, "s-on", "m", True, mono=True)
    up_ports = [1, 4, 3, 8, 10, 9, 14, 17]
    for i, pi in enumerate(up_ports):
        cx = 110 + i * 110
        ic_cam(s, cx, 110, "upper", 1.0)
        T(s, cx, 165, f"CCD{i + 1:02d}", 20, "s-txt2", "m", mono=True)
        x = px[pi] + 13
        cable(s, f"M{cx},{178} C{cx},{250} {x},{250} {x},{sy + 64}", "upper", 3)
    T(s, 990, 120, "…", 36, "s-txt2", "m")
    low_ports = [2, 6, 12, 15, 20]
    for i, pi in enumerate(low_ports):
        cx = 150 + i * 150
        ic_cam(s, cx, 660, "lower", 1.0)
        T(s, cx, 715, f"CCD{38 + i}", 20, "s-txt2", "m", mono=True)
        x = px[pi] + 13
        cable(s, f"M{cx},{640} C{cx},{580} {x},{580} {x},{sy + 144}", "lower", 3)
    T(s, 900, 670, "…", 36, "s-txt2", "m")
    # Grab
    cable(s, f"M{sx + 860},{sy + 80} L{sx + 860},200 L1180,200", "info")
    cable(s, f"M{sx + 930},{sy + 140} L{sx + 930},560 L1180,560", "info")
    host(s, 1180, 90, 390, 230, "upper", "server", "上 Grab 相機口", ["192.168.5.200", "192.168.4.2", "接 HGE1/0/25"], z=26)
    host(s, 1180, 470, 390, 190, "lower", "server", "下 Grab 相機口", ["192.168.4.3", "接 HGE1/0/27"], z=26)
    s.rect(1180, 690, 390, 56, "s-s-ok", 28)
    ok_mark(s, 1212, 718, 16)
    T(s, 1240, 727, "相機插任一 1G 埠都可以", 24, "s-txt", b=True)
    s.save("net_cam.svg")


def net_rdma():
    s = S("nr", 1600, 730, "RDMA 直連 MTU 9000：上 Grab 網卡 f0 192.168.3.2 接 spark-02 port0 192.168.3.1；"
                          "下 Grab 網卡 f0 192.168.17.2 接 spark-03 port0 192.168.17.1；f1 接相機交換機；"
                          "兩台 Spark 的 port1 互接（177 / 178），只給小助手用。f0 與 port0 的線不能插錯。")

    def row(y, tone, g, sp, gip, sip):
        s.rect(60, y, 520, 200, f"s-s-{tone}", 14)
        ic_server(s, 104, y + 44, tone, 0.75)
        T(s, 144, y + 54, f"{g} 網卡", 26, "s-txt", b=True)
        T(s, 200, y + 104, "f0", 24, "s-txt", "m", True)
        port(s, 200, y + 140, tone)
        T(s, 484, y + 150, "f1", 24, "s-txt", b=True)
        port(s, 440, y + 140, "info")
        s.rect(1020, y, 520, 200, f"s-s-{tone}", 14)
        ic_spark(s, 1064, y + 44, tone, 0.75)
        T(s, 1104, y + 54, sp, 26, "s-txt", b=True)
        T(s, 1160, y + 104, "port0", 24, "s-txt", "m", True)
        port(s, 1160, y + 140, tone)
        T(s, 1356, y + 150, "port1", 24, "s-txt", "e", True)
        port(s, 1400, y + 140, "ink2")
        cable(s, f"M200,{y + 163} L200,{y + 236} Q200,{y + 250} 214,{y + 250} L1146,{y + 250} Q1160,{y + 250} 1160,{y + 236} L1160,{y + 163}", tone)
        T(s, 600, y + 234, gip, 26, "s-txt", "m", True, mono=True)
        T(s, 800, y + 234, "↔", 26, "s-txt2", "m")
        T(s, 1000, y + 234, sip, 26, "s-txt", "m", True, mono=True)
        # f1 → 交換機（往上）
        top = y - 40 if y > 100 else 6
        cable(s, f"M440,{y + 117} L440,{top + 14}", "info", 5)
        T(s, 456, top + 30, "→ 相機交換機", 22, "s-t-info", b=True)

    row(40, "upper", "上 Grab", "spark-02", "192.168.3.2", "192.168.3.1")
    row(380, "lower", "下 Grab", "spark-03", "192.168.17.2", "192.168.17.1")
    cable(s, "M1400,203 L1400,497", "ink2", 3, dash=True)
    T(s, 1416, 340, "177 / 178", 22, "s-txt2", mono=True)
    T(s, 1416, 370, "小助手用", 22, "s-txt2")
    s.rect(60, 662, 1480, 60, "s-s-warn", 14)
    s.warn_icon(100, 692, 0.8)
    T(s, 136, 701, "f0 ↔ port0 固定，插錯就連不上 → 小助手會偵測並提示", 26, "s-txt", b=True)
    T(s, 1520, 701, "MTU 9000 ・ 100G", 22, "s-txt2", "e")
    s.save("net_rdma.svg")


# ════════════════════════════════════════════════════════════════════
# 共用：卡片、箭頭、迷你 Control 畫面
# ════════════════════════════════════════════════════════════════════
def card(s, x, y, w, h, tone, title, lines=(), z=30, lz=24, top=58, dashed=False):
    s.rect(x, y, w, h, "s-ghostbox" if dashed else f"s-s-{tone}", 16)
    T(s, x + w / 2, y + top, title, z, "s-ghosttxt" if dashed else "s-txt", "m", True)
    for i, t in enumerate(lines):
        T(s, x + w / 2, y + top + 44 + i * int(lz * 1.45), t, lz, "s-txt2", "m")


def arrow(s, x1, y1, x2, y2, tone="ink", w=4, dash=False):
    cls = "s-line" + ("" if tone == "ink" else f" s-c-{tone}") + f" s-w{w if w in (3, 5, 7) else 3}" + (" s-dash" if dash else "")
    s.line(x1, y1, x2, y2, cls, tone)


def arrow_p(s, d, tone="ink", w=3, dash=False):
    cls = "s-line" + ("" if tone == "ink" else f" s-c-{tone}") + f" s-w{w}" + (" s-dash" if dash else "")
    s.path(d, cls, tone)


def badge(s, x, y, n, tone="bad", r=16):
    s.circ(x, y, r, f"s-f-{tone}")
    T(s, x, y + 7, str(n), 20, "s-on", "m", True)


def ctl_bar(s, x, y, w, h=70, lit=True, badge_n=1):
    """Control 頂列：左邊名稱、右邊 4 個燈 + 「小助手」鈕（回傳鈕中心）。"""
    s.rect(x, y, w, h, "s-f-ink2", 12)
    T(s, x + 24, y + h / 2 + 9, "CF-AOI Control", 24, "s-on", b=True)
    bx = x + w - 170
    s.rect(bx, y + 12, 150, h - 24, "s-f-card", (h - 24) / 2)
    T(s, bx + 75, y + h / 2 + 9, "小助手", 24, "s-t-acc", "m", True)
    if badge_n:
        badge(s, bx + 146, y + 14, badge_n)
    for i in range(4):
        lamp(s, bx - 110 + i * 26, y + h / 2, 8, "ok" if lit else "bad", glow=False)
    return bx + 75, y + h / 2


def kbd(s, x, y, label, z=24, w=None):
    w = w or (len(label) * z * 0.62 + 28)
    s.rect(x, y, w, z + 20, "s-box2", 8)
    s.rect(x, y + z + 16, w, 4, "s-f-line", 2)
    T(s, x + w / 2, y + z + 4, label, z, "s-txt", "m", True, mono=True)
    return w


def check_row(s, x, y, label, state="ok", z=24):
    if state == "ok":
        ok_mark(s, x + 14, y - 8, 14)
    elif state == "bad":
        bad_mark(s, x + 14, y - 8, 14)
    elif state == "warn":
        s.circ(x + 14, y - 8, 14, "s-f-warn")
        T(s, x + 14, y, "!", 22, "s-on", "m", True)
    elif state == "run":
        s.circ(x + 14, y - 8, 12, "s-k-info")
        s.path(f"M{x + 14},{y - 20} A12,12 0 0 1 {x + 26},{y - 8}", "s-line s-c-info s-w5")
    else:
        s.circ(x + 14, y - 8, 12, "s-k-ink")
        T(s, x + 14, y - 1, "–", 20, "s-txt2", "m")
    T(s, x + 38, y, label, z, "s-txt")


# ════════════════════════════════════════════════════════════════════
# 維運小助手
# ════════════════════════════════════════════════════════════════════
def assist_open():
    s = S("ao", 1600, 760, "開啟小助手：按 Control 右上角「小助手」。跑貨中顯示 A（先停線才能開，網路健檢可以跑）；"
                          "已停線顯示 B（啟動約 3 分鐘）；C 連不到 Spark → 先跑網路健檢；D 問題解決、全部綠燈 → 結束並回生產。")
    bx, by = ctl_bar(s, 40, 30, 760)
    cursor(s, bx + 20, by + 8, 1.1)
    tip(s, 860, 30, 700, ["按右上角「小助手」", "畫面依現在狀態顯示 A–D"], "info", 26)
    W, H, Y = 360, 470, 260
    xs = [40, 440, 840, 1240]
    # 從頂列分到 A / B
    arrow_p(s, f"M220,100 L220,{Y - 6}", "warn", 5)
    arrow_p(s, f"M620,100 L620,{Y - 6}", "info", 5)
    T(s, 236, 190, "跑貨中", 26, "s-t-warn", b=True)
    T(s, 636, 190, "已停線", 26, "s-t-info", b=True)
    # A
    x = xs[0]
    card(s, x, Y, W, H, "warn", "A　生產中")
    s.warn_icon(x + W / 2, Y + 140, 1.6)
    TL(s, x + W / 2, Y + 230, ["先停線，", "才能開小助手"], 26, a="m", b=True)
    btn_ghost(s, x + 40, Y + 320, W - 80, 56, "網路健檢（可跑）", "ok", 24)
    TL(s, x + W / 2, Y + 420, ["小助手會用掉", "Spark 大部分記憶體"], 20, "s-txt2", "m")
    # B
    x = xs[1]
    card(s, x, Y, W, H, "info", "B　啟動中")
    T(s, x + W / 2, Y + 150, "約 3 分鐘", 44, "s-t-info", "m", True)
    check_row(s, x + 90, Y + 230, "停 IP", "ok", 26)
    check_row(s, x + 90, Y + 280, "知識庫", "ok", 26)
    check_row(s, x + 90, Y + 330, "載入模型", "run", 26)
    TL(s, x + W / 2, Y + 400, ["等的時候", "可以先跑網路健檢"], 22, "s-txt2", "m")
    # C
    x = xs[2]
    card(s, x, Y, W, H, "bad", "C　連不到 Spark")
    bad_mark(s, x + W / 2, Y + 140, 40)
    TL(s, x + W / 2, Y + 230, ["多半是網路問題"], 26, a="m", b=True)
    btn(s, x + 40, Y + 280, W - 80, 60, "網路健檢", "acc", 26)
    btn_ghost(s, x + 40, Y + 360, W - 80, 56, "看離線處理手冊", "acc", 24)
    # D
    x = xs[3]
    card(s, x, Y, W, H, "ok", "D　問題解決了")
    for i in range(5):
        lamp(s, x + 80 + i * 50, Y + 140, 13, "ok")
    TL(s, x + W / 2, Y + 230, ["自動重測", "全部綠燈"], 26, a="m", b=True)
    btn(s, x + 30, Y + 340, W - 60, 64, "結束並回生產", "ok", 28)
    s.save("assist_open.svg")


def assist_panel():
    s = S("ap", 1600, 760, "小助手面板：上方四個快捷按鈕 ① 網路健檢 ② 自我測試 ③ 看異常卡 ④ 收診斷包；"
                          "⑤ 下方輸入框可直接貼截圖（Ctrl+V）提問。原本的 Control 畫面不變。")
    # 背景：原本的 Control
    s.rect(40, 20, 1520, 720, "s-box2", 16)
    T(s, 300, 400, "原本的 Control 畫面（不變）", 26, "s-ghosttxt", "m")
    # 面板
    px, pw = 560, 480
    s.rect(px, 20, pw, 720, "s-box", 16)
    s.rect(px, 20, pw, 74, "s-f-acc", 16)
    s.rect(px, 70, pw, 24, "s-f-acc", 0)
    T(s, px + 28, 68, "小助手", 32, "s-on", b=True)
    T(s, px + pw - 30, 68, "×", 32, "s-on", "m", True)
    labels = ["網路健檢", "自我測試", "看異常卡", "收診斷包"]
    pos = [(px + 24, 120), (px + 252, 120), (px + 24, 230), (px + 252, 230)]
    for i, ((bx, by), lab) in enumerate(zip(pos, labels)):
        s.rect(bx, by, 204, 90, "s-s-acc", 14)
        T(s, bx + 102, by + 56, lab, 28, "s-txt", "m", True)
        N(s, bx + 4, by + 4, i + 1, "bad", 20, 24)
    # 對話
    s.rect(px + 200, 350, 256, 150, "s-s-info", 14)
    s.rect(px + 220, 366, 216, 86, "s-box2", 6)
    s.poly([(px + 236, 440), (px + 280, 392), (px + 312, 426), (px + 340, 404), (px + 420, 440)], "s-f-line")
    T(s, px + 328, 486, "下排不能跑", 24, "s-txt", "m", True)
    s.rect(px + 24, 520, 330, 110, "s-s-ok", 14)
    T(s, px + 44, 560, "Control 網路沒設好", 24, "s-txt", b=True)
    btn(s, px + 44, 578, 160, 40, "幫我修", "ok", 22)
    # 輸入框
    s.rect(px + 24, 656, pw - 48, 64, "s-box2", 32)
    T(s, px + 60, 698, "貼截圖或打字…", 24, "s-txt2")
    s.circ(px + pw - 60, 688, 24, "s-f-acc")
    s.poly([(px + pw - 70, 676), (px + pw - 70, 700), (px + pw - 48, 688)], "s-on")
    # 標註（左 ①③⑤、右 ②④）
    def co(n, x, y, title, sub, right=False, lx=None, ly=None):
        N(s, x, y, n, "bad", 24, 26)
        a = "" if right else "e"
        tx = x + 40 if right else x - 40
        T(s, tx, y + 2, title, 30, "s-txt", a, True)
        T(s, tx, y + 40, sub, 22, "s-txt2", a)
        if lx is not None:
            s.line(x + (-24 if right else 24), y, lx, ly, "s-line s-c-bad s-w3")

    co(1, 500, 150, "網路健檢", "一層一層查，離線可用", lx=px + 24, ly=165)
    co(3, 500, 290, "看異常卡", "用白話解釋現在的卡", lx=px + 24, ly=275)
    co(5, 500, 640, "貼截圖提問", "Ctrl+V 貼上，再打一句話", lx=px + 24, ly=688)
    co(2, 1100, 150, "自我測試", "自動測一輪，看哪裡不對", True, px + 456, 165)
    co(4, 1100, 290, "收診斷包", "打包交給工程師", True, px + 456, 275)
    s.save("assist_panel.svg")


def assist_ask():
    s = S("aq", 1600, 700, "貼截圖提問：1 用 Win+Shift+S 截圖；2 在小助手按 Ctrl+V 貼上，打一句話；"
                          "3 小助手自動讀截圖、跑網路健檢、讀 log、查 Spark；4 給出結論與「幫我修」按鈕。")
    W, Y, H = 350, 120, 520
    xs = [40, 430, 820, 1210]
    for i, x in enumerate(xs):
        s.rect(x, Y, W, H, "s-box", 16)
        N(s, x + 40, Y + 40, i + 1, "acc", 24, 28)
        if i < 3:
            arrow(s, x + W + 4, Y + H / 2, xs[i + 1] - 6, Y + H / 2, "ink", 5)
    T(s, 800, 70, "看不懂畫面？截圖貼給小助手就好", 32, "s-txt", "m", True)
    # 1 截圖
    x = xs[0]
    T(s, x + 80, Y + 50, "截圖", 30, "s-txt", b=True)
    s.rect(x + 40, Y + 100, 270, 170, "s-box2", 8)
    s.rect(x + 90, Y + 130, 170, 100, "s-ghost", 4)
    s.rect(x + 90, Y + 130, 170, 100, "s-redframe", 4)
    cx = x + 48
    w1 = kbd(s, cx, Y + 320, "Win", 26)
    T(s, cx + w1 + 12, Y + 352, "+", 26, "s-txt2")
    w2 = kbd(s, cx + w1 + 36, Y + 320, "Shift", 26)
    T(s, cx + w1 + w2 + 48, Y + 352, "+", 26, "s-txt2")
    kbd(s, cx + w1 + w2 + 72, Y + 320, "S", 26)
    T(s, x + W / 2, Y + 440, "框出有問題的地方", 24, "s-txt2", "m")
    # 2 貼上
    x = xs[1]
    T(s, x + 80, Y + 50, "貼上＋一句話", 30, "s-txt", b=True)
    s.rect(x + 40, Y + 100, 270, 140, "s-s-info", 12)
    s.rect(x + 60, Y + 116, 230, 70, "s-box2", 6)
    s.poly([(x + 76, Y + 176), (x + 120, Y + 136), (x + 150, Y + 166), (x + 178, Y + 146), (x + 270, Y + 176)], "s-f-line")
    T(s, x + 175, Y + 222, "下排不能跑", 24, "s-txt", "m", True)
    w1 = kbd(s, x + 90, Y + 320, "Ctrl", 26)
    T(s, x + 90 + w1 + 12, Y + 352, "+", 26, "s-txt2")
    kbd(s, x + 90 + w1 + 36, Y + 320, "V", 26)
    T(s, x + W / 2, Y + 440, "不用寫很多字", 24, "s-txt2", "m")
    # 3 自動檢查
    x = xs[2]
    T(s, x + 80, Y + 50, "自動檢查", 30, "s-txt", b=True)
    for j, t in enumerate(["讀截圖", "網路健檢", "讀 log", "查 Spark"]):
        check_row(s, x + 60, Y + 140 + j * 70, t, "ok", 28)
    T(s, x + W / 2, Y + 440, "你不用做任何事", 24, "s-txt2", "m")
    # 4 結論
    x = xs[3]
    T(s, x + 80, Y + 50, "結論", 30, "s-txt", b=True)
    s.rect(x + 30, Y + 90, 290, 300, "s-s-bad", 12)
    T(s, x + 175, Y + 136, "Control 網路沒設好", 24, "s-txt", "m", True)
    T(s, x + 175, Y + 186, "169.254.12.7", 24, "s-t-bad", "m", True, mono=True)
    T(s, x + 175, Y + 218, "↓", 24, "s-txt2", "m")
    T(s, x + 175, Y + 252, "192.168.10.1", 24, "s-t-ok", "m", True, mono=True)
    btn(s, x + 70, Y + 300, 210, 60, "幫我修", "ok", 28)
    T(s, x + W / 2, Y + 440, "附「為什麼」說明", 24, "s-txt2", "m")
    s.save("assist_ask.svg")


def assist_fix():
    s = S("af", 1600, 720, "幫我修與自動復原：按「幫我修」→ 小助手改設定 → 2 分鐘內按「保留」→ 自動重測，全部綠燈才算完成；"
                          "2 分鐘內沒按「保留」（或改完連不上）→ 自動復原成原本設定。")
    # 1 按幫我修
    btn(s, 40, 250, 240, 80, "幫我修", "ok", 34)
    cursor(s, 220, 300, 1.1)
    arrow(s, 290, 290, 366, 290, "ink", 5)
    # 2 改設定
    s.rect(372, 210, 250, 160, "s-box", 16)
    gx, gy = 497, 268
    s.circ(gx, gy, 30, "s-f-acc")
    for k in range(8):
        a = k * math.pi / 4
        s.rect(gx + 34 * math.cos(a) - 8, gy + 34 * math.sin(a) - 8, 16, 16, "s-f-acc", 3)
    s.circ(gx, gy, 12, "s-f-card")
    T(s, 497, 350, "改設定", 28, "s-txt", "m", True)
    arrow(s, 628, 290, 700, 290, "ink", 5)
    # 3 2 分鐘倒數
    cx, cy = 790, 290
    s.circ(cx, cy, 82, "s-s-warn")
    s.path(f"M{cx},{cy - 70} A70,70 0 1 1 {cx - 66},{cy - 23}", "s-line s-c-warn s-w7")
    T(s, cx, cy + 4, "2:00", 40, "s-txt", "m", True, mono=True)
    T(s, cx, cy + 40, "內按保留", 22, "s-txt2", "m")
    # 分支
    arrow_p(s, f"M{cx + 60},{cy - 58} L{cx + 60},150 L946,150", "ok", 5)
    arrow_p(s, f"M{cx + 60},{cy + 58} L{cx + 60},450 L946,450", "warn", 5)
    # 上：保留 → 重測 → 全綠
    s.rect(952, 90, 250, 120, "s-s-ok", 16)
    T(s, 1077, 140, "按「保留」", 30, "s-txt", "m", True)
    T(s, 1077, 180, "改好了", 22, "s-txt2", "m")
    arrow(s, 1208, 150, 1270, 150, "ok", 5)
    s.rect(1276, 90, 284, 120, "s-s-ok", 16)
    T(s, 1418, 140, "自動重測", 30, "s-txt", "m", True)
    T(s, 1418, 180, "不用你按", 22, "s-txt2", "m")
    arrow(s, 1418, 214, 1418, 262, "ok", 5)
    s.rect(1196, 268, 364, 120, "s-s-ok", 16)
    for i in range(6):
        lamp(s, 1236 + i * 46, 310, 12, "ok")
    T(s, 1378, 368, "全部綠燈 = 完成", 28, "s-txt", "m", True)
    # 下：沒按 → 自動復原
    s.rect(952, 390, 250, 120, "s-s-warn", 16)
    T(s, 1077, 440, "沒按 / 連不上", 28, "s-txt", "m", True)
    T(s, 1077, 480, "2 分鐘到", 22, "s-txt2", "m")
    arrow(s, 1208, 450, 1270, 450, "warn", 5)
    s.rect(1276, 390, 284, 120, "s-s-warn", 16)
    s.path("M1300,466 A22,22 0 1 1 1322,488", "s-line s-c-warn s-w5", "warn")
    T(s, 1440, 440, "自動復原", 30, "s-txt", "m", True)
    T(s, 1440, 480, "回到原本設定", 22, "s-txt2", "m")
    # 底部規則
    s.rect(40, 590, 740, 90, "s-s-ok", 16)
    ok_mark(s, 90, 635, 24)
    T(s, 130, 646, "全綠才算完成", 34, "s-txt", b=True)
    s.rect(820, 590, 740, 90, "s-s-bad", 16)
    bad_mark(s, 870, 635, 24)
    T(s, 910, 646, "還有紅燈 = 還沒好，繼續找", 34, "s-txt", b=True)
    s.save("assist_fix.svg")


def assist_stop():
    s = S("as", 1600, 640, "結束並回生產（一鍵停用小助手）：按一次 → 關小助手、釋放 Spark 記憶體 → 重新啟動檢測程式 → "
                          "自動重送配方 → 主控台燈號全綠、上位機問就緒回 OK。")
    btn(s, 40, 120, 380, 110, "結束並回生產", "ok", 40)
    cursor(s, 360, 190, 1.3)
    T(s, 230, 290, "按一次就好", 28, "s-txt2", "m", True)
    steps = [("關小助手", "釋放 Spark 記憶體", "info"),
             ("重啟檢測", "IP 程式自動開", "info"),
             ("重送配方", "自動，不用選", "info"),
             ("全綠・就緒", "上位機可送料", "ok")]
    x0, w, gap = 500, 240, 30
    for i, (t, sub, tone) in enumerate(steps):
        x = x0 + i * (w + gap)
        s.rect(x, 100, w, 160, f"s-s-{tone}", 16)
        N(s, x + 34, 134, i + 1, tone, 22, 26)
        T(s, x + w / 2, 186, t, 28, "s-txt", "m", True)
        T(s, x + w / 2, 226, sub, 22, "s-txt2", "m")
        if i < 3:
            arrow(s, x + w + 2, 180, x + w + gap - 2, 180, "ink", 3)
    arrow(s, 430, 180, 494, 180, "ink", 5)
    # 下方提示
    tip(s, 40, 360, 1520, ["小助手怪怪的、或要馬上跑貨 → 直接按「結束並回生產」，不會改到生產設定"], "info", 28, 90)
    tip(s, 40, 480, 1520, ["約 1–2 分鐘；主控台右上 3 個燈全綠就可以送料"], "ok", 28, 90)
    s.save("assist_stop.svg")


# ════════════════════════════════════════════════════════════════════
# 網路健檢
# ════════════════════════════════════════════════════════════════════
def nc_layers():
    s = S("nl", 1600, 700, "網路健檢分五層由近到遠檢查：1 本機 Control 網卡、2 控制網交換機、3 上下 Grab 與上下 Spark、"
                          "4 服務埠 8100 8200 8300 8787、5 相機網與 RDMA 網段。離線也能跑，不需要小助手。")
    T(s, 800, 50, "由近到遠，一層一層查", 34, "s-txt", "m", True)
    cols = [("本機", "Control 網卡", "IP 對不對", "pc", "acc"),
            ("交換機", "控制網", "通不通", "switch", "acc"),
            ("主機", "Grab / Spark", "ping 得到", "server", "upper"),
            ("服務埠", "8100 8200 8300", "程式有開", "port", "info"),
            ("網段", "相機網 / RDMA", "網段・MTU", "cam", "lower")]
    W, gap, Y, H = 272, 40, 110, 440
    for i, (t, sub, chk, ic, tone) in enumerate(cols):
        x = 40 + i * (W + gap)
        s.rect(x, Y, W, H, f"s-s-{tone}", 18)
        N(s, x + W / 2, Y, i + 1, tone, 28, 30)
        if ic == "port":
            for j, p in enumerate(["8100", "8200", "8300"]):
                s.rect(x + 50, Y + 70 + j * 46, W - 100, 38, "s-box2", 8)
                T(s, x + W / 2, Y + 97 + j * 46, p, 24, "s-txt", "m", True, mono=True)
        elif ic == "server":
            ic_server(s, x + W / 2 - 50, Y + 120, "upper", 0.9)
            ic_spark(s, x + W / 2 + 50, Y + 120, "lower", 0.9)
        elif ic == "cam":
            ic_cam(s, x + W / 2 - 50, Y + 120, "lower", 1.3)
            cable(s, f"M{x + W / 2 + 10},{Y + 120} L{x + W / 2 + 90},{Y + 120}", "upper", 7)
        else:
            ICONS[ic](s, x + W / 2, Y + 120, tone, 1.5)
        T(s, x + W / 2, Y + 270, t, 34, "s-txt", "m", True)
        T(s, x + W / 2, Y + 316, sub, 22, "s-txt2", "m")
        s.rect(x + 24, Y + 352, W - 48, 60, "s-box", 30)
        T(s, x + W / 2, Y + 391, chk, 24, "s-txt", "m", True)
        if i < 4:
            arrow(s, x + W + 4, Y + 180, x + W + gap - 4, Y + 180, "ink", 5)
    s.rect(40, 600, 1520, 80, "s-s-ok", 16)
    ok_mark(s, 90, 640, 22)
    T(s, 130, 651, "離線也能跑：不需要小助手、不需要 Spark", 32, "s-txt", b=True)
    s.save("nc_layers.svg")


def nc_colors():
    s = S("nk", 1600, 720, "網路健檢結果怎麼看：綠框 = 正常；紅色粗框 = 這裡壞；灰色虛線 = 上一層壞了，先不測。"
                          "例：Control 網路位址是 169.254.12.7（紅框），後面的交換機與四台主機都是虛線待測。先修紅框。")
    # 示意圖
    s.rect(40, 250, 250, 160, "s-s-bad", 14)
    s.rect(30, 240, 270, 180, "s-redframe", 18)
    ic_pc(s, 100, 300, "bad", 1.0)
    T(s, 150, 310, "Control", 28, "s-txt", b=True)
    T(s, 165, 380, "169.254.12.7", 22, "s-t-bad", "m", True, mono=True)
    arrow(s, 304, 330, 366, 330, "ink", 3)
    s.rect(372, 270, 230, 120, "s-ghostbox", 14)
    ic_switch(s, 420, 330, "info", 0.8)
    T(s, 470, 340, "交換機", 26, "s-ghosttxt", b=True)
    names = ["上 Grab", "下 Grab", "上 Spark", "下 Spark"]
    for i, n in enumerate(names):
        y = 40 + i * 135
        arrow_p(s, f"M606,330 L640,330 L640,{y + 52} L676,{y + 52}", "ink", 3, dash=True)
        s.rect(682, y, 300, 105, "s-ghostbox", 14)
        T(s, 712, y + 46, n, 28, "s-ghosttxt", b=True)
        T(s, 712, y + 84, "待測", 22, "s-ghosttxt")
    # 圖例
    lx = 1060
    T(s, lx, 80, "顏色怎麼看", 30, "s-txt", b=True)
    s.rect(lx, 120, 180, 100, "s-s-ok", 14)
    ok_mark(s, lx + 150, 145, 14)
    T(s, lx + 210, 182, "正常", 32, "s-txt", b=True)
    s.rect(lx, 260, 180, 100, "s-s-bad", 14)
    s.rect(lx - 8, 252, 196, 116, "s-redframe", 18)
    T(s, lx + 210, 322, "這裡壞", 32, "s-t-bad", b=True)
    s.rect(lx, 410, 180, 100, "s-ghostbox", 14)
    T(s, lx + 210, 450, "上一層壞了", 32, "s-txt", b=True)
    T(s, lx + 210, 492, "先不測", 26, "s-txt2")
    tip(s, 40, 600, 1520, ["先修紅框；修好後下一層會自動接著測"], "info", 30, 90)
    s.save("nc_colors.svg")


def nc_result():
    s = S("nt", 1600, 740, "網路健檢結果卡：① 看紅字結論（例：Control 電腦網路位址錯，應為 192.168.10.1）；② 按「幫我修」；"
                          "③ 看不懂按「問小助手」；④ 12 項明細是給工程師看的，人員不用看。")
    px, pw = 330, 820
    s.rect(px, 20, pw, 700, "s-box", 18)
    s.rect(px, 20, pw, 80, "s-f-ink2", 18)
    s.rect(px, 80, pw, 20, "s-f-ink2", 0)
    T(s, px + 30, 72, "網路健檢", 32, "s-on", b=True)
    s.rect(px + pw - 190, 38, 160, 44, "s-f-ok", 22)
    T(s, px + pw - 110, 68, "離線可用", 24, "s-on", "m", True)
    # 結論
    s.rect(px + 30, 130, pw - 60, 170, "s-s-bad", 14)
    bad_mark(s, px + 80, 190, 26)
    T(s, px + 124, 200, "Control 電腦網路位址錯", 34, "s-txt", b=True)
    T(s, px + 124, 254, "應為 192.168.10.1", 28, "s-txt2", mono=False)
    btn(s, px + 30, 330, 360, 80, "幫我修", "ok", 34)
    btn_ghost(s, px + 420, 330, 370, 80, "問小助手", "acc", 30)
    # 明細
    s.rect(px + 30, 440, pw - 60, 260, "s-box2", 14)
    T(s, px + 54, 482, "▸ 12 項明細（給工程師）", 26, "s-txt2", b=True)
    items = [("本機網卡", "bad"), ("主機 ping", "skip"), ("8100", "skip"), ("8200", "skip"),
             ("8300", "skip"), ("上位機 8787", "ok"), ("設定檔", "ok"), ("IP 衝突", "ok"),
             ("防火牆", "warn"), ("相機網段", "ok"), ("MTU", "ok"), ("RDMA 網段", "ok")]
    for i, (t, st) in enumerate(items):
        cx = px + 60 + (i % 4) * 185
        cy = 540 + (i // 4) * 56
        check_row(s, cx, cy, t, st, 22)
    # 標註
    def co(n, x, y, l1, l2, right, tx, ty):
        N(s, x, y, n, "bad", 26, 28)
        a = "" if right else "e"
        ox = x + 42 if right else x - 42
        T(s, ox, y + 4, l1, 30, "s-txt", a, True)
        T(s, ox, y + 42, l2, 22, "s-txt2", a)
        s.line(x + (-26 if right else 26), y, tx, ty, "s-line s-c-bad s-w3")

    co(1, 270, 210, "看紅字", "壞在哪、應該是什麼", False, px + 30, 210)
    co(2, 270, 370, "按幫我修", "2 分鐘內按保留", False, px + 30, 370)
    co(3, 1210, 370, "看不懂", "按問小助手", True, px + pw - 30, 370)
    co(4, 1210, 560, "明細", "人員不用看", True, px + pw - 30, 560)
    s.save("nc_result.svg")


ALL = [net_all, net_ctrl, net_cam, net_rdma,
       assist_open, assist_panel, assist_ask, assist_fix, assist_stop,
       nc_layers, nc_colors, nc_result]

if __name__ == "__main__":
    for f in ALL:
        f()
    print(f"ok：{len(ALL)} 張")
