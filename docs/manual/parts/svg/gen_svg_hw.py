#!/usr/bin/env python3
"""操作手冊「認識機器背面」與接線圖用的實體外觀線稿（2026-12-06）。

原則（Addis 2026-12-06）：不能虛構外觀。每個背板 / 面板 / 網卡擋板都依原廠官方文件的圖重畫成線稿，
接口種類、數量、左右順序、相對位置照官方圖；官方文件沒有的就畫成「示意」並標「待現場照片確認」。
原廠圖片與產品照片不嵌入手冊（著作權），只放這裡重畫的線稿。

來源（文件都在 cfaoi-assist/dl_manuals/，頁碼 = 文件印刷頁碼，括號為 PDF 頁）：
  DGX Spark 背板        DGX Spark User Guide §2.3.3.1 Rear Panel，p.13–14（PDF 19–20）
  Spark 左 / 右 QSFP     同上 §2.5.3.1.2 QSFP Ports and Cables p.25（PDF 31）、Table 4 p.28（PDF 34）
  IMB-M47 背板 I/O       ADLINK IMB-M47 User's Manual Rev 1.2，Figure 2 / Table 1，p.9（PDF 17）；LAN 燈 §4.1.5 p.17（PDF 25）
  ConnectX-5 擋板 / 燈   ConnectX-5 EN User Manual，Dual-port Tall Bracket p.88（PDF 89）；LED Interface p.15（PDF 17）
  ConnectX-6 Dx 擋板 / 燈 ConnectX-6 Dx User Manual §7.9.2 Bracket p.55；§2.3 LEDs Scheme 2 p.17–18（PDF 18–19）
  HPE 5945 正面          HPE 5945 QuickSpecs a00047323enw，JQ074A 正面圖 p.2（面板絲印）＋ Technical Specifications（埠數）
  racer 背面             Basler racer GigE User's Manual AW00118308 §7.1 Fig. 16，p.52–53（PDF 61–62）
  L800k 背面 / 燈        Basler L800k User's Manual Fig. 2-1 / 2-2 p.2-3 / 2-4（PDF 17 / 20）；Table 6-1 p.6-1（PDF 153）
  iPORT CL-GigE          Pleora DS-0014 Datasheet p.2 Connectors 表（無外觀圖 → 示意）

2026-12-06（第二版）外觀再對照原廠產品圖（docs/manual/vendor_img/，來源見 SOURCES.md）調整材質與比例：
  DGX Spark 金色機身        nvidia_dgx-spark_rear.png（孔位）＋ nvidia_dgx-spark_front.jpg / _stack.jpg（金色、疊放）
  IMB-M47 背板              adlink_imb-m47_io.png（銀色 I/O 擋片、藍色 USB、彩色音源孔）
  ConnectX-5 / 6 Dx 擋板    nvidia_cx5_dual_bracket.png、nvidia_cx6dx_dual_bracket.png（銀色金屬、散熱孔、印 1 / 2）
  HPE 5945 正面 / 背面       hpe_5945_front.png、hpe_5945_rear.png（黑色 1U、三區、背面 5 風扇 2 電源）
  racer / L803k / iPORT      basler_racer_fig16.png、basler_l800k_fig2-1.png、pleora_iport_cl-gige.png（iPORT 黑色機殼）
材質 class（svg.css）：s-gold / s-gold2 / s-goldmesh、s-chassis / s-chassis2、s-metal、s-cage、s-ondark —— 固定實物色，不跟深淺色主題變。

用法：由 gen_svg_ops.py 一起產生（python3 docs/manual/parts/svg/gen_svg_ops.py）。
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from gen_svg_ops import S, T, TL, N, lamp, cable, tip, ok_mark, bad_mark, ic_pc  # noqa: E402

# ════════════════════════════════════════════════════════════════════
# 共用零件
# ════════════════════════════════════════════════════════════════════
SRC = {
    "spark": "來源：NVIDIA DGX Spark User Guide §2.3.3.1 Rear Panel p.13–14；§2.5.3.1 QSFP p.25、Table 4 p.28",
    "imb": "來源：ADLINK IMB-M47 User's Manual Rev 1.2，Figure 2 p.9；LAN 燈號 §4.1.5 p.17",
    "cx5": "來源：NVIDIA ConnectX-5 EN User Manual，Dual-port Tall Bracket p.88；LED Interface p.15",
    "cx6": "來源：NVIDIA ConnectX-6 Dx User Manual §7.9.2 Bracket p.55；§2.3.2 LED Scheme 2 p.17–18",
    "sw": "來源：HPE 5945 QuickSpecs（a00047323enw）JQ074A 正面圖 p.2 面板絲印；I/O ports 規格",
    "racer": "來源：Basler racer GigE User's Manual AW00118308 §7.1，Fig. 16 p.52–53",
    "l800": "來源：Basler L800k User's Manual Fig. 2-1 / 2-2 p.2-3–2-4；LED 表 6-1 p.6-1",
    "iport": "來源：Pleora iPORT CL-GigE Datasheet DS-0014 p.2（只有接頭清單，沒有外觀圖）",
}


def src(s, x, y, key, z=20):
    T(s, x, y, SRC[key], z, "s-txt2")


def callout(s, n, px, py, lx, ly, lines, tone="acc", right=True, z=26):
    """編號圈 + 引線 + 一到兩行字。(px,py)=指到的孔；(lx,ly)=編號圈位置。"""
    s.line(px, py, lx, ly, f"s-line s-c-{tone} s-w3")
    s.circ(px, py, 7, f"s-f-{tone}")
    N(s, lx, ly, n, tone, 24, 26)
    a = "" if right else "e"
    tx = lx + 34 if right else lx - 34
    for i, t in enumerate(lines):
        T(s, tx, ly + 9 + i * int(z * 1.25), t, z if i == 0 else z - 4, "s-txt" if i == 0 else "s-txt2", a, i == 0)


def badge_todo(s, x, y, text="待現場照片確認", w=None, z=20):
    w = w or (len(text) * z + 26)
    s.rect(x, y, w, z + 16, "s-s-warn", (z + 16) / 2)
    T(s, x + w / 2, y + z + 3, text, z, "s-txt", "m", True)
    return w


def badge_doc(s, x, y, text="依官方圖", w=None, z=20):
    w = w or (len(text) * z + 26)
    s.rect(x, y, w, z + 16, "s-s-ok", (z + 16) / 2)
    T(s, x + w / 2, y + z + 3, text, z, "s-txt", "m", True)
    return w


def rj45(s, x, y, w=60, h=52, cls="s-f-ink2", leds=False):
    """RJ45 母座正面：方框 + 上方卡榫缺口。(x,y)=左上。"""
    s.rect(x, y + h * 0.18, w, h * 0.82, cls, 3)
    s.rect(x + w * 0.3, y, w * 0.4, h * 0.22, cls, 2)
    s.rect(x + w * 0.18, y + h * 0.42, w * 0.64, h * 0.42, "s-f-card2", 2)
    if leds:
        s.rect(x + 4, y + h - 9, w * 0.22, 6, "s-f-ok", 2)
        s.rect(x + w - 4 - w * 0.22, y + h - 9, w * 0.22, 6, "s-f-warn", 2)


def usbc(s, cx, cy, h=46, w=20, cls="s-f-ink2"):
    s.rect(cx - w / 2, cy - h / 2, w, h, cls, w / 2)
    s.rect(cx - 3, cy - h / 2 + 8, 6, h - 16, "s-f-card2", 3)


def usba(s, x, y, w=44, h=18, cls="s-f-ink2"):
    s.rect(x, y, w, h, cls, 2)
    s.rect(x + 5, y + 4, w - 10, 5, "s-f-card2", 1)


def hdmi(s, x, y, w=80, h=32, cls="s-f-ink2"):
    s.poly([(x, y), (x + w, y), (x + w, y + h * 0.62), (x + w - h * 0.38, y + h), (x + h * 0.38, y + h), (x, y + h * 0.62)], cls)
    s.rect(x + 8, y + 7, w - 16, h * 0.32, "s-f-card2", 2)


def dsub(s, x, y, w=76, h=34, cls="s-f-ink2"):
    s.poly([(x, y), (x + w, y), (x + w - 7, y + h), (x + 7, y + h)], cls)
    s.circ(x - 9, y + h / 2, 5, "s-k-ink")
    s.circ(x + w + 9, y + h / 2, 5, "s-k-ink")


def audio(s, cx, cy, r=13, cls="s-k-ink"):
    s.circ(cx, cy, r, cls)
    s.circ(cx, cy, r * 0.4, "s-f-ink2")


def qsfp(s, x, y, w, h, cls="s-f-ink2", tone=None):
    """QSFP 籠：粗框 + 內槽。tone = 標示色（外框）。"""
    if tone:
        s.rect(x - 6, y - 6, w + 12, h + 12, f"s-k-{tone}", 6)
        s.rect(x - 7, y - 7, w + 14, h + 14, f"s-k-{tone}", 7)
    s.rect(x, y, w, h, cls, 3)
    s.rect(x + w * 0.08, y + h * 0.18, w * 0.84, h * 0.64, "s-f-card2", 2)


def sfp(s, x, y, w, h, cls="s-box2", filled=False, tone=None):
    s.rect(x, y, w, h, f"s-s-{tone}" if tone else cls, 2)
    s.rect(x + w * 0.15, y + h * 0.22, w * 0.7, h * 0.56, "s-f-ink2" if filled else "s-f-card2", 1)


def hirose(s, cx, cy, r, pins):
    s.circ(cx, cy, r, "s-k-ink")
    s.circ(cx, cy, r * 0.78, "s-box2")
    import math
    for i in range(pins):
        a = 2 * math.pi * i / pins
        s.circ(cx + r * 0.5 * math.cos(a), cy + r * 0.5 * math.sin(a), max(2.2, r * 0.07), "s-f-ink2")


def screw(s, cx, cy, r=7):
    s.circ(cx, cy, r, "s-k-ink")
    s.line(cx - r * 0.6, cy, cx + r * 0.6, cy, "s-line")


def photo_slot(s, x, y, w, h, who):
    """SVG 內的照片框（給 3D 備用圖 / 小圖用）；頁面上的照片框由 build_manual.py {{PHOTO:}} 產生。"""
    s.rect(x, y, w, h, "s-ghostbox", 12)
    T(s, x + w / 2, y + h / 2, "現場照片", 26, "s-ghosttxt", "m", True)
    T(s, x + w / 2, y + h / 2 + 34, who, 20, "s-ghosttxt", "m")


# ════════════════════════════════════════════════════════════════════
# 1. DGX Spark 背面（依 User Guide Rear Panel 線稿；左→右：ON/OFF、Power USB-C、USB-C ×3、HDMI、RJ45、QSFP ×2）
# ════════════════════════════════════════════════════════════════════
# 官方線稿座標（2283 寬圖，機身 x 140–2115、y 115–720）：取機身內相對座標
SPARK = {
    "W": 1975.0, "H": 605.0,
    "plate": (145, 335, 1690, 205),
    "onoff": (200, 377, 42, 118),
    "usbc": [(300, 375), (398, 375), (496, 375), (594, 375)],   # 左上角；寬 52、高 125；第一個是 Power
    "hdmi": (725, 420, 200, 80),
    "rj45": (1013, 383, 172, 137),
    "qsfp": [(1288, 395, 224, 95), (1538, 395, 224, 95)],       # 左 = port 0、右 = port 1
    "qframe": (1275, 375, 503, 128),
}


def spark_rear(s, ox, oy, W, hl=None, name=None, tone="ink2"):
    """畫一台 DGX Spark 背面。回傳各孔中心 {key: (x, y)}。hl = {key: tone} 外框標示。"""
    hl = hl or {}
    k = W / SPARK["W"]
    X = lambda v: ox + v * k
    Y = lambda v: oy + v * k
    H = SPARK["H"] * k
    s.rect(ox, oy, W, H, "s-gold", 10)
    s.rect(ox + 60 * k, oy + 4, W - 120 * k, H * 0.5, "s-goldmesh", 6)       # 上半部散熱網（簡化）
    px, py, pw, ph = SPARK["plate"]
    s.rect(X(px), Y(py), pw * k, ph * k, "s-gold2", 40 * k)
    c = {}
    x, y, w, h = SPARK["onoff"]
    s.rect(X(x), Y(y), w * k, h * k, "s-k-ink", 12 * k)
    s.circ(X(x + w / 2), Y(y + h / 2), 7 * k, "s-f-ink2")
    c["onoff"] = (X(x + w / 2), Y(y + h / 2))
    for i, (x, y) in enumerate(SPARK["usbc"]):
        usbc(s, X(x + 26), Y(y + 62), 125 * k, 52 * k)
        c["power" if i == 0 else f"usb{i}"] = (X(x + 26), Y(y + 62))
    s.rect(X(300), Y(515), 52 * k, 6 * k, "s-f-ink2", 1)                       # Power 下方 ⎓ 記號
    s.rect(X(300), Y(527), 20 * k, 6 * k, "s-f-ink2", 1)
    s.rect(X(332), Y(527), 20 * k, 6 * k, "s-f-ink2", 1)
    x, y, w, h = SPARK["hdmi"]
    hdmi(s, X(x), Y(y), w * k, h * k)
    c["hdmi"] = (X(x + w / 2), Y(y + h / 2))
    x, y, w, h = SPARK["rj45"]
    rj45(s, X(x), Y(y), w * k, h * k)
    c["rj45"] = (X(x + w / 2), Y(y + h / 2))
    x, y, w, h = SPARK["qframe"]
    s.rect(X(x), Y(y), w * k, h * k, "s-f-ink2", 6)
    for i, (x, y, w, h) in enumerate(SPARK["qsfp"]):
        key = "qL" if i == 0 else "qR"
        s.rect(X(x), Y(y), w * k, h * k, "s-cage", 2)
        s.rect(X(x + 14), Y(y + 14), (w - 28) * k, (h - 28) * k, "s-f-ink2", 2)
        if key in hl:
            s.rect(X(x) - 8, Y(y) - 8, w * k + 16, h * k + 16, f"s-k-{hl[key]}", 6)
            s.rect(X(x) - 10, Y(y) - 10, w * k + 20, h * k + 20, f"s-k-{hl[key]}", 7)
        c[key] = (X(x + w / 2), Y(y + h / 2))
    for key in ("rj45", "power", "onoff"):
        if key in hl:
            cx, cy = c[key]
            s.circ(cx, cy, 44 * k + 12, f"s-k-{hl[key]}")
    if name:
        T(s, ox + 24, oy + 44, name, 30, f"s-t-{tone}" if tone != "ink2" else "s-txt", b=True)
    return c


def hw_spark():
    s = S("hs", 1240, 900, "DGX Spark 背面（依 NVIDIA DGX Spark User Guide 背板線稿重畫）：由左到右 ON/OFF 鍵、USB-C 電源、"
                          "3 個 USB-C、HDMI、RJ45 網口、2 個 QSFP 粗線孔。兩台疊放：最右邊的 QSFP 孔用一條粗線互接（小助手用）；"
                          "左邊的 QSFP 孔用粗線接各自的 Grab 網卡；RJ45 兩台都用細網路線接控制網交換機（上ip 192.168.10.11、下ip 192.168.10.12）；電源接 USB-C Power 孔。")
    T(s, 40, 44, "從背後看（有很多孔那面）", 28, "s-txt", b=True)
    badge_doc(s, 430, 18, "依官方背板圖")
    W = 820
    top = spark_rear(s, 40, 90, W, {"qR": "ink2", "qL": "upper", "rj45": "acc"}, "上ip　上排檢測", "upper")
    bot = spark_rear(s, 40, 440, W, {"qR": "ink2", "qL": "lower", "rj45": "acc"}, "下ip　下排檢測", "lower")
    # 兩台互接（右 QSFP ↔ 右 QSFP）
    (ax, ay), (bx, by) = top["qR"], bot["qR"]
    for c in (top, bot):
        T(s, c["qL"][0], c["qL"][1] - 40, "左", 22, "s-txt", "m", True)
        T(s, c["qR"][0], c["qR"][1] - 40, "右", 22, "s-txt", "m", True)
    cable(s, f"M{ax},{ay} C{ax + 120},{ay + 60} {bx + 120},{by - 60} {bx},{by}", "ink2")
    # 左 QSFP → Grab
    for c, tone, who, yy in ((top, "upper", "→ 上Grab 網卡 ①", 400), (bot, "lower", "→ 下Grab 網卡 ①", 770)):
        x0, y0 = c["qL"]
        cable(s, f"M{x0},{y0} C{x0},{yy} {x0 - 80},{yy} {x0 - 290},{yy}", tone)
        T(s, x0 - 300, yy + 9, who, 24, f"s-t-{tone}", "e", True)
    # RJ45：兩台都接控制網交換機（Addis 2026-12-09；12-08 曾是「都沒接」）
    x0, y0 = bot["rj45"]
    cable(s, f"M{x0},{y0} L{x0},{806}", "acc", 5)
    T(s, x0 + 14, 838, "細網路線 → 控制網交換機（.12）", 22, "s-t-acc", "", True)
    x1, y1 = top["rj45"]
    cable(s, f"M{x1},{y1} L{x1},{338}", "acc", 5)
    T(s, x1 - 14, 352, "細網路線 → 控制網交換機（.11）", 22, "s-t-acc", "e", True)
    # 編號說明（右欄）
    callout(s, 1, ax + 30, ay - 20, 980, 200, ["右 QSFP", "兩台互接", "小助手用"], "ink2")
    callout(s, 2, top["qL"][0], top["qL"][1] - 26, 980, 380, ["左 QSFP", "粗線到 Grab", "跑貨用"], "upper")
    callout(s, 3, bot["rj45"][0] + 30, bot["rj45"][1] - 26, 980, 560, ["RJ45", "細網路線", "→ 控制網交換機"], "acc")
    callout(s, 4, bot["power"][0], bot["power"][1] + 26, 980, 740, ["Power（USB-C）", "原廠電源線"], "ink2")
    T(s, 40, 880, "QSFP 粗線：拉環朝上、滑進去，不要硬推（User Guide p.25）", 24, "s-txt", b=True)
    s.save("hw_spark.svg")


# ════════════════════════════════════════════════════════════════════
# 2. Grab 主機（ADLINK IMB-M47 背板 I/O + 網卡擋板）
# ════════════════════════════════════════════════════════════════════
def imb_io(s, ox, oy, W, hl=None):
    """IMB-M47 背板 I/O（Figure 2，左→右 6 組）。回傳 {'LAN1','LAN2','LAN3': (x,y)}。"""
    hl = hl or {}
    k = W / 1150.0
    X = lambda v: ox + v * k
    Y = lambda v: oy + v * k
    s.rect(ox, oy, W, 230 * k, "s-metal", 8)
    c = {}

    def lan(name, x, y):
        rj45(s, X(x), Y(y), 120 * k, 92 * k)
        c[name] = (X(x + 60), Y(y + 50))
        if name in hl:
            s.rect(X(x) - 7, Y(y) - 7, 120 * k + 14, 92 * k + 14, f"s-k-{hl[name]}", 6)
            s.rect(X(x) - 9, Y(y) - 9, 120 * k + 18, 92 * k + 18, f"s-k-{hl[name]}", 7)
    # 組 1：LAN3 / USB / USB
    lan("LAN3", 20, 14)
    usba(s, X(28), Y(124), 104 * k, 36 * k)
    usba(s, X(28), Y(172), 104 * k, 36 * k)
    # 組 2：COM1 上、HDMI + DP 下
    dsub(s, X(190), Y(24), 150 * k, 64 * k)
    hdmi(s, X(170), Y(150), 90 * k, 40 * k)
    s.rect(X(280), Y(146), 90 * k, 46 * k, "s-f-ink2", 3)       # DP
    s.rect(X(290), Y(156), 70 * k, 20 * k, "s-f-card2", 2)
    # 組 3：COM2 上、VGA 下
    dsub(s, X(420), Y(24), 150 * k, 64 * k)
    dsub(s, X(420), Y(134), 150 * k, 64 * k)
    # 組 4：LAN2 / USB / Type-C
    lan("LAN2", 640, 14)
    usba(s, X(648), Y(124), 104 * k, 36 * k)
    s.rect(X(668), Y(176), 64 * k, 24 * k, "s-f-ink2", 12 * k)
    # 組 5：LAN1 / USB / USB
    lan("LAN1", 820, 14)
    usba(s, X(828), Y(124), 104 * k, 36 * k)
    usba(s, X(828), Y(172), 104 * k, 36 * k)
    # 組 6：音源三孔
    for i in range(3):
        audio(s, X(1060), Y(50 + i * 64), 24 * k)
    for name in ("LAN3", "LAN2", "LAN1"):
        x, y = c[name]
        T(s, x, Y(-6), name, 18, "s-txt2", "m", True, mono=True)
    return c


def nic_bracket(s, x, y, h, ports=2, label_nums=True, hl=None, kind="qsfp", w=None):
    """直立的 PCIe 網卡擋板（螺絲片在上）。ports 個孔由上往下；回傳各孔中心 list。
    kind = qsfp（ConnectX，官方擋板圖印 1 / 2）或 rj45（多埠 PoE 卡，示意）。"""
    hl = hl or {}
    w = w or h * 0.2
    s.rect(x - w * 0.12, y - 10, w * 1.5, 14, "s-metal", 3)              # 上方 L 形螺絲片
    screw(s, x + w * 0.95, y - 3, 6)
    s.rect(x, y, w, h, "s-metal", 6)
    s.rect(x + w * 0.3, y + h, w * 0.4, 18, "s-metal", 3)               # 下方插槽舌片
    for j in range(5):                                                   # 散熱孔
        s.rect(x + w * 0.15 + (j % 3) * w * 0.25, y + h * 0.18 + (j // 3) * 14, w * 0.18, 9, "s-hole", 2)
    centers = []
    if kind == "qsfp":
        top0 = y + h * 0.3
        ch = h * 0.24
        gap = h * 0.06
        for i in range(ports):
            cy0 = top0 + i * (ch + gap)
            qsfp(s, x + w * 0.16, cy0, w * 0.62, ch, tone=hl.get(i))
            if label_nums:
                T(s, x + w * 0.9, cy0 + ch / 2 + 9, str(i + 1), 22, "s-txt", "m", True, mono=True)
            centers.append((x + w * 0.47, cy0 + ch / 2))
    else:
        top0 = y + h * 0.3
        ch = min(h * 0.62 / ports - 10, w * 0.62)
        for i in range(ports):
            cy0 = top0 + i * (ch + 10)
            rj45(s, x + w * 0.16, cy0, w * 0.62, ch)
            if hl.get(i):
                s.rect(x + w * 0.16 - 6, cy0 - 6, w * 0.62 + 12, ch + 12, f"s-k-{hl[i]}", 5)
            centers.append((x + w * 0.47, cy0 + ch / 2))
    return centers


def hw_grab(up=True):
    tone = "upper" if up else "lower"
    name = "上Grab" if up else "下Grab"
    nic = "ConnectX-5" if up else "ConnectX-6 Dx"
    spark = "上ip" if up else "下ip"
    sw = "中間大孔左起第 1 個上面（25）" if up else "中間大孔左起第 2 個上面（27）"
    pfx = "hu" if up else "hd"
    label = (f"{name}背面：上方是主機板背板（ADLINK IMB-M47，依官方 Figure 2 重畫：左到右 LAN3＋2 USB、COM1＋HDMI＋DP、COM2＋VGA、"
             f"LAN2＋USB＋Type-C、LAN1＋2 USB、音源 3 孔）；下方是 {nic} 雙孔網卡擋板（官方擋板圖印 1、2，擋板直立時 1 在上）。"
             f"網卡 ① 孔粗線接 {spark} 左邊 QSFP；② 孔粗線接交換機中間大孔；主機板三個網口其中一個是控制網（用閃燈找）。")
    if not up:
        label += "另有 4 孔與 2 孔 PoE 網卡（調機用模組相機，示意）。"
    s = S(pfx, 1240, 900, label)
    T(s, 40, 44, "① 主機板背板 I/O", 28, "s-txt", b=True)
    badge_doc(s, 300, 18, "依官方背板圖")
    io = imb_io(s, 40, 80, 1160, {"LAN1": "acc", "LAN2": "acc", "LAN3": "acc"})
    T(s, 620, 336, "三個網口其中一個 = 控制網（細網路線）→ 用「閃燈」找是哪一個", 24, "s-t-acc", "m", True)
    T(s, 620, 368, "網口燈：一顆 亮 = 有接通、閃 = 有資料；另一顆 橘 = 1G、綠 = 2.5G", 20, "s-txt2", "m")
    # 網卡擋板
    T(s, 40, 420, f"② {nic} 網卡擋板（插在背面擴充槽）", 28, "s-txt", b=True)
    badge_doc(s, 40, 436, "擋板依官方圖（印 1 / 2）", z=18)
    bx, by, bh = 110, 490, 360
    ctr = nic_bracket(s, bx, by, bh, 2, True, {0: tone, 1: "info"})
    callout(s, 1, ctr[0][0], ctr[0][1], 300, 530, [f"印「1」的孔（上）", f"粗線 → {spark} 左 QSFP"], tone)
    callout(s, 2, ctr[1][0], ctr[1][1], 300, 660, ["印「2」的孔（下）", f"粗線 → 交換機{sw}"], "info")
    T(s, 300, 768, "擋板直立、螺絲片在上：1 在上、2 在下", 21, "s-txt2")
    T(s, 300, 798, "1／2 對應系統名稱：待閃燈確認", 21, "s-t-warn", b=True)
    if not up:
        T(s, 300, 838, "燈：綠亮 = 接通・黃亮 = 接通但較慢・黃慢閃 = 閃燈點到", 19, "s-txt2")
        T(s, 300, 866, "　　黃快閃 = 錯誤・旁邊小綠燈閃 = 有資料", 19, "s-txt2")
    if up:
        # 燈號（ConnectX-5：每孔一顆黃綠雙色燈）
        x0 = 800
        s.rect(x0, 440, 400, 400, "s-box2", 14)
        T(s, x0 + 24, 482, "網卡燈（每孔一顆）", 26, "s-txt", b=True)
        rows = [("ok", "綠燈恆亮", "有接通"), ("ok", "綠燈閃", "有資料在跑"),
                ("warn", "黃燈慢閃（1 秒 1 次）", "＝被「閃燈」點到"), ("warn", "黃燈快閃", "＝這個孔有錯誤")]
        for i, (t, a, b) in enumerate(rows):
            yy = 540 + i * 74
            lamp(s, x0 + 40, yy - 8, 13, t)
            T(s, x0 + 70, yy, a, 23, "s-txt", b=True)
            T(s, x0 + 70, yy + 30, b, 21, "s-txt2")
    else:
        # 下Grab 另有兩張 PoE 多孔卡（示意）
        x0 = 760
        T(s, x0 - 20, 470, "③ 調機用 PoE 網卡（生產不用）", 24, "s-txt", b=True)
        nic_bracket(s, x0 + 20, 520, 300, 4, False, kind="rj45", w=78)
        nic_bracket(s, x0 + 200, 520, 300, 2, False, kind="rj45", w=78)
        T(s, x0 + 59, 870, "4 孔", 22, "s-txt2", "m", True)
        T(s, x0 + 239, 870, "2 孔", 22, "s-txt2", "m", True)
        badge_todo(s, x0 + 300, 600, "示意")
        TL(s, x0 + 300, 680, ["模組相機一鍵取像", "外觀待現場照片確認"], 21, "s-txt2")
    s.save(f"hw_grab_{'up' if up else 'down'}.svg")


# ════════════════════════════════════════════════════════════════════
# 3. HPE 5945 交換機正面（依 QuickSpecs 正面圖面板絲印：左 SFP28 1–24、中 QSFP28 25–32、右 SFP28 33–56；奇數在上、偶數在下）
# ════════════════════════════════════════════════════════════════════
def switch_front(s, ox, oy, W, zones=True, mark=None, small=False):
    """畫 5945 正面三區。回傳 {port_no: (cx, cy)}。mark = {port: tone}。"""
    mark = mark or {}
    k = W / 1500.0
    X = lambda v: ox + v * k
    Y = lambda v: oy + v * k
    H = 210 * k
    s.rect(ox, oy, W, H, "s-chassis", 8)
    pos = {}
    # 區塊位置（官方圖比例：左 12 欄、中 2 組 ×2 欄、右 12 欄）
    zl = (30, 545)
    zm = (585, 870)
    zr = (905, 1475)
    if zones:
        s.rect(X(zl[0] - 10), Y(36), (zl[1] - zl[0] + 20) * k, 160 * k, "s-s-info", 8)   # 左右兩邊都是相機區（Addis 2026-12-08）
        s.rect(X(zm[0] - 10), Y(36), (zm[1] - zm[0] + 20) * k, 160 * k, "s-s-acc", 8)
        s.rect(X(zr[0] - 10), Y(36), (zr[1] - zr[0] + 20) * k, 160 * k, "s-s-info", 8)
    # 左右 SFP：每欄上下兩孔（奇上偶下）
    for base, (a, b) in ((1, zl), (33, zr)):
        cw = (b - a) / 12.0
        for col in range(12):
            for row in range(2):
                n = base + col * 2 + row
                x = X(a + col * cw + 3)
                y = Y(56 + row * 66)
                tone = mark.get(n)
                sfp(s, x, y, (cw - 6) * k, 56 * k, cls="s-cage", tone=tone, filled=bool(tone))
                pos[n] = (x + (cw - 6) * k / 2, y + 28 * k)
    # 中間 QSFP：2 組 × 2 欄 × 上下（25 26 | 27 28 || 29 30 | 31 32）
    qx = [zm[0], zm[0] + 68, zm[0] + 150, zm[0] + 218]
    for col in range(4):
        for row in range(2):
            n = 25 + col * 2 + row
            x = X(qx[col])
            y = Y(52 + row * 74)
            qsfp(s, x, y, 62 * k, 62 * k, tone=mark.get(n))
            pos[n] = (x + 31 * k, y + 31 * k)
    if not small:
        z = 18
        T(s, X(zl[0]), Y(30), "△1  2▽", z, "s-ondark", mono=True)
        T(s, X(zl[1]), Y(30), "△23  24▽", z, "s-ondark", "e", mono=True)
        T(s, X(zm[0]), Y(30), "△25", z, "s-ondark", mono=True)
        T(s, X(zm[1] - 70), Y(30), "32▽", z, "s-ondark", "e", mono=True)
        T(s, X(zr[0]), Y(30), "△33  34▽", z, "s-ondark", mono=True)
        T(s, X(zr[1]), Y(30), "△55  56▽", z, "s-ondark", "e", mono=True)
    return pos


def hw_switch():
    s = S("hw", 1240, 900, "HPE 5945 交換機正面（依 HPE QuickSpecs 正面圖重畫）：分三區。左右兩邊小孔（1–24、33–56）= 相機 1G，"
                          "哪個孔都可以，系統靠相機名稱與 MAC 自動認；中間 8 個大孔（25–32）= 100G 粗線：第 1 欄上面（25）接上Grab、"
                          "第 2 欄上面（27）接下Grab。2027/1 底前只接上排 37 台。每個孔上下排：單號在上、雙號在下。")
    T(s, 40, 44, "正面（有很多孔那面）", 28, "s-txt", b=True)
    badge_doc(s, 330, 18, "依官方正面圖")
    pos = switch_front(s, 20, 90, 1200, True, {25: "upper", 27: "lower", 1: "info", 3: "info", 5: "info", 33: "info", 35: "info", 37: "info", 39: "info", 41: "info", 43: "info"})
    # 三區標題
    T(s, 20 + 287 * 0.8, 290, "左區：相機 1G", 26, "s-t-info", "m", True)
    T(s, 20 + 287 * 0.8, 322, "哪個孔都可以", 22, "s-t-info", "m", True)
    T(s, 20 + 727 * 0.8, 290, "中間：100G 粗線", 26, "s-t-acc", "m", True)
    T(s, 20 + 727 * 0.8, 322, "接上Grab、下Grab", 22, "s-t-acc", "m")
    T(s, 20 + 1190 * 0.8, 290, "右區：相機 1G", 26, "s-t-info", "m", True)
    T(s, 20 + 1190 * 0.8, 322, "哪個孔都可以", 22, "s-t-info", "m", True)
    # 右區說明
    s.rect(750, 350, 470, 230, "s-s-info", 16)
    ok_mark(s, 784, 396, 20)
    T(s, 814, 406, "相機：哪個孔都可以", 30, "s-txt", b=True)
    TL(s, 770, 456, ["認相機的名字和 MAC，不看幾號孔", "左區、右區都可以（共 48 孔）", "先插「1G 轉網路線」小模組，再插網路線"], 23, "s-txt2", lh=38)
    # 中間說明
    (ux, uy), (lx, ly) = pos[25], pos[27]
    callout(s, 1, ux, uy - 18, 390, 400, ["左起第 1 個・上面（印 25）", "粗線 → 上Grab 網卡 ②"], "upper")
    callout(s, 2, lx, ly - 18, 390, 500, ["左起第 2 個・上面（印 27）", "粗線 → 下Grab 網卡 ②"], "lower")
    T(s, 356, 600, "中間其他大孔：空著", 23, "s-txt2")
    # 燈號
    s.rect(20, 640, 1200, 200, "s-box2", 14)
    T(s, 44, 682, "孔旁的燈（面板上印的）", 26, "s-txt", b=True)
    lamp(s, 70, 732, 13, "ok")
    T(s, 96, 740, "小孔：綠 = 25G、黃 = 10G", 24, "s-txt")
    lamp(s, 70, 786, 13, "ok")
    T(s, 96, 794, "大孔：綠 = 100G、黃 = 40 / 10G", 24, "s-txt")
    TL(s, 640, 740, ["相機是 1G：燈色面板沒印，", "以現場為準（有亮 = 有接上）"], 23, "s-t-warn", lh=40)
    T(s, 20, 880, "每欄上下兩孔：單號在上、雙號在下（面板絲印 △1 2▽）", 23, "s-txt2", b=True)
    s.save("hw_switch.svg")


def hw_switch_rear():
    s = S("hr", 1240, 760, "HPE 5945 背面（示意，待現場照片確認）：依 QuickSpecs 規格，本機有 2 個電源槽、5 個風扇槽、1 個 console 孔、"
                          "1 個 mini USB、1 個 USB、2 個管理網口（光、銅各一）與 2 個 1G SFP 孔；正面圖沒有這些孔，所以在背面（電源側）。"
                          "實際排列以現場照片為準。console 孔接 Grab 的 USB 轉序列線（9600）。")
    T(s, 40, 44, "背面（電源與風扇那面）", 28, "s-txt", b=True)
    badge_todo(s, 360, 18, "示意：位置待現場照片確認", z=20)
    s.rect(20, 100, 1200, 220, "s-ghostbox", 10)
    for i in range(5):
        x = 60 + i * 130
        s.rect(x, 130, 110, 160, "s-box2", 8)
        for j in range(4):
            s.circ(x + 55, 160 + j * 36, 12, "s-k-ink")
        T(s, x + 55, 316, f"風扇 {i + 1}", 18, "s-txt2", "m")
    for i in range(2):
        x = 740 + i * 150
        s.rect(x, 130, 130, 160, "s-box2", 8)
        s.rect(x + 40, 150, 50, 34, "s-k-ink", 4)
        lamp(s, x + 65, 220, 9, "ok", glow=False)
        T(s, x + 65, 316, f"電源 {i + 1}", 18, "s-txt2", "m")
    s.rect(1060, 130, 140, 160, "s-box2", 8)
    rj45(s, 1080, 150, 46, 36)
    T(s, 1103, 210, "console", 16, "s-txt2", "m", mono=True)
    rj45(s, 1140, 150, 46, 36)
    T(s, 1163, 210, "管理", 16, "s-txt2", "m")
    sfp(s, 1080, 236, 40, 26)
    sfp(s, 1140, 236, 40, 26)
    T(s, 1130, 284, "1G SFP ×2", 16, "s-txt2", "m")
    # 說明
    rows = [("電源", "2 個電源槽（現在兩顆都裝）", "ok"), ("風扇", "5 個風扇槽：氣流 孔側 → 電源側", "info"),
            ("console", "接 Grab 的 USB 轉序列線（9600）", "acc"), ("管理口 / 1G SFP", "目前沒用", "ink2")]
    for i, (a, b, t) in enumerate(rows):
        y = 400 + i * 74
        N(s, 60, y, i + 1, t if t != "ink2" else "acc", 22, 24)
        T(s, 100, y + 9, a, 26, "s-txt", b=True)
        T(s, 330, y + 9, b, 24, "s-txt2")
    T(s, 40, 730, "來源：HPE 5945 QuickSpecs I/O ports 規格（數量）；位置示意", 20, "s-txt2")
    s.save("hw_switch_rear.svg")


# ════════════════════════════════════════════════════════════════════
# 4. 上位 PC（Control 電腦）：型號未知 → 示意
# ════════════════════════════════════════════════════════════════════
def hw_control():
    s = S("hc", 1240, 760, "Control 電腦（上位 PC）背面（示意，待現場照片確認）：一個網口用 1G 細網路線接控制網交換機（上Grab、下Grab、上ip、下ip 也都接這台），網路位址 192.168.10.1；"
                          "要找是哪一個網口，用網路健檢第 1 層或 Windows 網路設定看「已連線」的那個。")
    T(s, 40, 44, "Control 電腦（上位 PC）背面", 28, "s-txt", b=True)
    badge_todo(s, 440, 18, "示意：機型待現場照片確認", z=20)
    s.rect(80, 100, 300, 600, "s-ghostbox", 14)
    for j in range(6):
        s.rect(110, 130 + j * 24, 240, 12, "s-f-line", 4)
    for j in range(3):
        usba(s, 120, 330 + j * 34, 70, 22)
    rj45(s, 230, 330, 90, 76)
    s.rect(220, 320, 110, 96, "s-k-acc", 6)
    s.rect(216, 316, 118, 104, "s-k-acc", 7)
    for j in range(4):
        s.rect(110, 480 + j * 40, 240, 24, "s-box2", 4)
    T(s, 230, 670, "擴充槽", 20, "s-ghosttxt", "m")
    callout(s, 1, 330, 368, 480, 368, ["RJ45 網口（任一個）", "細網路線 → 控制網交換機"], "acc")
    s.rect(440, 480, 760, 200, "s-s-info", 14)
    T(s, 470, 530, "這台的位址：192.168.10.1", 28, "s-txt", b=True, mono=False)
    TL(s, 470, 580, ["經控制網交換機連上Grab、下Grab、上ip、下ip", "哪個孔有接：Windows「網路連線」顯示「已連線」那個"], 23, "s-txt2", lh=40)
    s.save("hw_control.svg")


# ════════════════════════════════════════════════════════════════════
# 5. 相機
# ════════════════════════════════════════════════════════════════════
def hw_cam_racer():
    s = S("hk", 1240, 820, "Basler racer（raL8192，上排 CCD01–37）背面（依 racer GigE 手冊 Fig. 16 重畫）：左上 6 針圓形接頭 = 電源，"
                          "右上 12 針圓形接頭 = I/O（觸發），左中 RJ45 = 網路（1G，接交換機右區），RJ45 下方綠燈 = 有連線、黃燈 = 有在傳資料；"
                          "RJ45 下方 FE = 接地螺絲。")
    T(s, 40, 44, "racer 背面（上排相機）", 28, "s-txt", b=True)
    badge_doc(s, 360, 18, "依官方背面圖")
    x0, y0, w0, h0 = 80, 100, 520, 600
    s.rect(x0, y0, w0, h0, "s-box", 18)
    for cx, cy in ((x0 + 24, y0 + 24), (x0 + w0 - 24, y0 + 24), (x0 + 24, y0 + h0 - 24), (x0 + w0 - 24, y0 + h0 - 24)):
        screw(s, cx, cy, 10)
    hirose(s, x0 + 150, y0 + 120, 54, 6)
    hirose(s, x0 + 360, y0 + 120, 66, 12)
    rj45(s, x0 + 50, y0 + 270, 150, 120)
    s.rect(x0 + 62, y0 + 400, 40, 14, "s-f-ok", 3)
    s.rect(x0 + 148, y0 + 400, 40, 14, "s-f-warn", 3)
    screw(s, x0 + 60, y0 + 470, 9)
    T(s, x0 + 84, y0 + 478, "FE", 20, "s-txt2", mono=True)
    s.rect(x0 + 260, y0 + 260, 220, 190, "s-box2", 8)
    T(s, x0 + 370, y0 + 300, "BASLER", 22, "s-txt2", "m", True)
    T(s, x0 + 370, y0 + 336, "型號／序號標籤", 18, "s-txt2", "m")
    callout(s, 1, x0 + 125, y0 + 330, 720, 440, ["RJ45 網路孔", "網路線 → 交換機右區任一孔"], "info")
    callout(s, 2, x0 + 150, y0 + 120, 720, 200, ["6 針圓形：電源", "12–24 V 電源線"], "warn")
    callout(s, 3, x0 + 360, y0 + 120, 720, 320, ["12 針圓形：I/O", "觸發線（光學／機台）"], "ink2")
    s.rect(680, 540, 520, 180, "s-box2", 14)
    lamp(s, 716, 590, 13, "ok")
    T(s, 744, 598, "綠燈亮 = 網路有接通", 24, "s-txt", b=True)
    lamp(s, 716, 650, 13, "warn")
    T(s, 744, 658, "黃燈亮 = 有在傳影像", 24, "s-txt", b=True)
    T(s, 40, 790, "相機的名字（CCD 編號）和 IP 存在相機裡：換交換機孔不用重設", 24, "s-t-ok", b=True)
    s.save("hw_cam_racer.svg")


def hw_cam_iport():
    s = S("hi", 1240, 820, "下排相機 Basler L803k（依 L800k 手冊 Fig. 2-2 重畫）背面：6 針圓形電源、狀態燈、26 針 MDR 影像接頭；"
                          "影像線（Camera Link）接到 Pleora iPORT CL-GigE（示意，官方 datasheet 只列接頭：SDR-26 影像、RJ45 網路、12 針 GPIO／電源），"
                          "iPORT 的 RJ45 再用網路線接交換機右區任一孔。L803k 燈號：橘燈恆亮 = 正常；紅燈閃 = 過電壓；橘燈閃 = 錯誤。")
    T(s, 40, 44, "下排相機：L803k ＋ iPORT 轉接盒", 28, "s-txt", b=True)
    # L803k 背面
    x0, y0 = 60, 100
    s.rect(x0, y0, 400, 400, "s-box", 14)
    for cx, cy in ((x0 + 20, y0 + 20), (x0 + 380, y0 + 20), (x0 + 20, y0 + 380), (x0 + 380, y0 + 380)):
        screw(s, cx, cy, 8)
    hirose(s, x0 + 270, y0 + 150, 44, 6)
    s.circ(x0 + 110, y0 + 210, 12, "s-f-warn")
    s.rect(x0 + 120, y0 + 270, 180, 50, "s-f-ink2", 6)
    s.rect(x0 + 134, y0 + 282, 152, 26, "s-f-card2", 3)
    screw(s, x0 + 106, y0 + 295, 7)
    screw(s, x0 + 314, y0 + 295, 7)
    badge_doc(s, 560, 18, "L803k 依官方背面圖")
    # iPORT（示意）
    x1, y1 = 700, 140
    s.rect(x1, y1, 440, 260, "s-ghostbox", 14)
    T(s, x1 + 220, y1 + 40, "iPORT CL-GigE", 26, "s-txt", "m", True)
    s.rect(x1 + 40, y1 + 90, 150, 46, "s-f-ink2", 6)
    T(s, x1 + 115, y1 + 166, "影像（SDR-26）", 18, "s-txt2", "m")
    rj45(s, x1 + 230, y1 + 80, 80, 66)
    T(s, x1 + 270, y1 + 166, "RJ45", 18, "s-txt2", "m")
    hirose(s, x1 + 370, y1 + 112, 30, 12)
    T(s, x1 + 370, y1 + 166, "12 針", 18, "s-txt2", "m")
    badge_todo(s, x1 + 80, y1 + 200, "示意：排列待現場照片確認", z=19)
    # 線
    cable(s, f"M{x0 + 210},{y0 + 295} C{x0 + 450},{y0 + 330} {x1 - 100},{y1 + 113} {x1 + 40},{y1 + 113}", "lower", 9)
    T(s, 540, 480, "影像線（Camera Link，粗扁頭）", 22, "s-t-lower", "m", True)
    cable(s, f"M{x1 + 270},{y1 + 146} L{x1 + 270},{y1 + 330}", "info", 5)
    T(s, x1 + 290, y1 + 330, "網路線 → 交換機右區", 22, "s-t-info", b=True)
    callout(s, 1, x0 + 270, y0 + 150, 520, 150, ["6 針：電源"], "warn", z=24)
    callout(s, 2, x0 + 110, y0 + 210, 110, 580, ["狀態燈"], "warn", z=24)
    callout(s, 3, x0 + 210, y0 + 320, 300, 580, ["26 針：影像線"], "lower", z=24)
    s.rect(640, 560, 580, 200, "s-box2", 14)
    T(s, 664, 600, "L803k 狀態燈", 24, "s-txt", b=True)
    lamp(s, 690, 644, 12, "warn")
    T(s, 716, 652, "橘燈恆亮 = 有電、正常", 23, "s-txt")
    lamp(s, 690, 694, 12, "bad")
    T(s, 716, 702, "紅燈一直閃 = 電壓過高", 23, "s-txt")
    T(s, 716, 744, "橘燈一直閃 = 錯誤（找工程師）", 23, "s-txt")
    T(s, 40, 800, "iPORT 的名字（CCD38–55）和 IP 存在 iPORT 裡：換交換機孔不用重設", 24, "s-t-ok", b=True)
    s.save("hw_cam_iport.svg")


# ════════════════════════════════════════════════════════════════════
# 6. 總覽：三種線 + 設備在哪
# ════════════════════════════════════════════════════════════════════
def hw_cables():
    s = S("hx", 1600, 760, "三種線一眼認：粗線（QSFP 100G，頭很大、有拉環）接 Grab 網卡、ip 左右 QSFP、交換機中間大孔；"
                          "細網路線（RJ45，有卡榫）接 Grab ↔ Control 與相機；相機進交換機右區時先插「1G 轉網路線」小模組（SFP）再插網路線。")
    cards = [("粗線（100G）", "acc", "QSFP：頭很大、有拉環", ["Grab 網卡 ① ② 孔", "ip 左 / 右 QSFP", "交換機中間大孔"]),
             ("細網路線", "info", "RJ45：水晶頭、有卡榫", ["控制網（Control、Grab、ip → 控制網交換機）", "相機 → 交換機左右小孔"]),
             ("1G 小模組", "warn", "SFP：插在交換機右區", ["先插模組、再插網路線", "目前裝在 33、35…43 號孔"])]
    for i, (t, tone, sub, ls) in enumerate(cards):
        x = 40 + i * 520
        s.rect(x, 20, 500, 640, f"s-s-{tone}", 18)
        T(s, x + 250, 76, t, 36, "s-txt", "m", True)
        T(s, x + 250, 120, sub, 24, "s-txt2", "m")
        cx = x + 250
        if i == 0:
            s.rect(cx - 150, 190, 200, 110, "s-f-ink2", 10)
            s.rect(cx - 130, 210, 160, 70, "s-f-card2", 6)
            cable(s, f"M{cx + 50},{245} C{cx + 130},{245} {cx + 130},{330} {cx + 170},{360}", "acc")
            s.path(f"M{cx - 150},{220} C{cx - 230},{220} {cx - 230},{270} {cx - 150},{270}", "s-line s-c-acc s-w7")
            T(s, cx - 200, 330, "拉環", 22, "s-t-acc", "m", True)
        elif i == 1:
            s.rect(cx - 90, 200, 140, 90, "s-f-ink2", 8)
            s.rect(cx - 70, 180, 60, 26, "s-f-ink2", 4)
            for j in range(8):
                s.rect(cx - 80 + j * 15, 270, 8, 16, "s-f-warn", 1)
            cable(s, f"M{cx + 50},245 C{cx + 130},245 {cx + 130},330 {cx + 170},360", "info", 7)
        else:
            s.rect(cx - 140, 200, 160, 70, "s-box2", 6)
            s.rect(cx + 20, 210, 70, 50, "s-f-ink2", 4)
            rj45(s, cx + 24, 208, 60, 52, "s-f-ink2")
            s.rect(cx - 140, 200, 30, 70, "s-f-line", 3)
        for j, l in enumerate(ls):
            ok_mark(s, x + 50, 440 + j * 64 - 8, 13)
            T(s, x + 76, 440 + j * 64, l, 26, "s-txt")
    tip(s, 40, 680, 1520, ["粗線插不進去 → 翻面（拉環朝上）；不要硬推"], "warn", 28, 70)
    s.save("hw_cables.svg")


# ════════════════════════════════════════════════════════════════════
# 7. SOP：讓網口燈閃
# ════════════════════════════════════════════════════════════════════
def hw_blink():
    s = S("hb", 1600, 760, "找出是哪個孔：讓網口燈閃。1 在 Control 的網口清單按該孔的「閃燈」（功能待實作，先請工程師下指令）；"
                          "2 走到機器背後，看哪一個孔的燈在閃（ConnectX 網卡是黃燈每秒閃一次）；3 那個孔就是它，貼上標籤。"
                          "工程師：sudo ethtool -p <介面> 10（閃 10 秒）。ip 的 QSFP 孔官方文件沒寫燈號，若看不到燈改用拔插法。")
    W, Y, H = 470, 30, 470
    xs = [40, 565, 1090]
    heads = ["按「閃燈」", "看背後哪個在閃", "貼標籤"]
    for i, x in enumerate(xs):
        s.rect(x, Y, W, H, "s-s-acc" if i < 2 else "s-s-ok", 18)
        N(s, x + 46, Y + 46, i + 1, "acc" if i < 2 else "ok", 30, 34)
        T(s, x + W / 2, Y + 440, heads[i], 36, "s-txt", "m", True)
        if i < 2:
            from gen_svg_ops import arrow
            arrow(s, x + W + 4, Y + H / 2, xs[i + 1] - 6, Y + H / 2, "ink", 5)
    # 1：Control 清單
    x = xs[0]
    s.rect(x + 50, Y + 100, 370, 230, "s-box", 12)
    for j, (n, hot) in enumerate((("上Grab 網卡 ①", True), ("上Grab 網卡 ②", False), ("下Grab 網卡 ①", False))):
        yy = Y + 130 + j * 66
        T(s, x + 70, yy + 26, n, 22, "s-txt", b=hot)
        s.rect(x + 300, yy, 100, 40, "s-f-acc" if hot else "s-box2", 20)
        T(s, x + 350, yy + 28, "閃燈", 20, "s-on" if hot else "s-txt2", "m", True)
    from gen_svg_ops import cursor
    cursor(s, x + 370, Y + 150, 1.0)
    badge_todo(s, x + 100, Y + 350, "Control 閃燈鈕：待實作", z=19)
    # 2：背後
    x = xs[1]
    nic_bracket(s, x + 100, Y + 110, 250, 2, True, {0: "warn"})
    s.circ(x + 160, Y + 110 + 250 * 0.42, 60, "s-glow-warn")
    T(s, x + 290, Y + 200, "黃燈", 28, "s-t-warn", b=True)
    T(s, x + 290, Y + 240, "每秒閃一次", 24, "s-txt2")
    # 3：標籤
    x = xs[2]
    s.rect(x + 90, Y + 140, 290, 90, "s-f-card", 10)
    s.rect(x + 90, Y + 140, 290, 90, "s-k-ok", 10)
    T(s, x + 235, Y + 196, "上Grab ①", 32, "s-txt", "m", True)
    T(s, x + 235, Y + 300, "線兩頭都貼", 26, "s-txt2", "m")
    # 工程師
    s.rect(40, 540, 1520, 200, "s-box2", 16)
    T(s, 70, 590, "給工程師", 28, "s-txt", b=True)
    T(s, 70, 640, "sudo ethtool -p enp1s0f0np0 10", 30, "s-txt", b=True, mono=True)
    T(s, 640, 640, "← 換成要找的介面名；10 = 閃 10 秒", 24, "s-txt2")
    TL(s, 70, 690, ["ConnectX 網卡：黃燈 1 秒閃 1 次（官方 LED 表的 Beacon）；ip QSFP 孔文件沒寫燈號，看不到就用「拔一頭、看哪個介面變斷線」"], 22, "s-txt2")
    s.save("hw_blink.svg")


# ════════════════════════════════════════════════════════════════════
# 8. 總覽地圖（每台設備去哪看）
# ════════════════════════════════════════════════════════════════════
def hw_map():
    s = S("hm", 1600, 700, "認識機器背面：本章每台設備一頁。DGX Spark 兩台、上Grab、下Grab、HPE 5945 交換機（正面、背面）、"
                          "Control 電腦、上排相機 racer、下排相機 L803k＋iPORT；正式上線用的 SN2201（尚未到貨）；最後一頁教你用「閃燈」找孔。每台設備都有原廠產品圖加編號，下一頁是插拔注意與線材。")
    items = [("DGX Spark ×2", "sub-hw-spark", "spark"), ("上Grab", "sub-hw-upgrab", "server"), ("下Grab", "sub-hw-downgrab", "server"),
             ("交換機正面", "sub-hw-switch", "switch"), ("交換機背面", "sub-hw-switch-rear", "switch"), ("Control 電腦", "sub-hw-control", "pc"),
             ("上排相機", "sub-hw-racer", "cam"), ("下排相機", "sub-hw-iport", "cam"), ("SN2201（未到貨）", "sub-hw-sn2201", "switch"),
             ("找孔：讓燈閃", "sub-hw-blink", "blink")]
    from gen_svg_ops import ICONS
    for i, (t, href, ic) in enumerate(items):
        r, c = divmod(i, 5)
        x = 40 + c * 310
        y = 30 + r * 330
        s.add(f'<a href="#{href}">')
        s.rect(x, y, 290, 300, "s-s-ok" if ic == "blink" else "s-box", 18)
        if ic == "blink":
            lamp(s, x + 145, y + 110, 34, "warn")
        else:
            ICONS[ic](s, x + 145, y + 110, "acc", 2.0)
        T(s, x + 145, y + 240, t, 32, "s-txt", "m", True)
        s.add("</a>")
    s.save("hw_map.svg")


ALL = [hw_spark, lambda: hw_grab(True), lambda: hw_grab(False), hw_switch, hw_switch_rear, hw_control,
       hw_cam_racer, hw_cam_iport, hw_cables, hw_blink, hw_map]


def main():
    for f in ALL:
        f()
    return len(ALL)


if __name__ == "__main__":
    print(f"ok：{main()} 張")
