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


BOOK_TPL = {"op": "manual_template.html", "mt": "maintenance_template.html"}   # 2026-12-08 拆成兩本
BOOK_SHORT = {"op": "操作手冊", "mt": "維修手冊"}


def book_of(sec_id):
    """(書, 章號)：先找操作手冊模板，再找維修保養手冊模板。"""
    import re
    for key, fn in BOOK_TPL.items():
        tpl = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", fn)
        if not os.path.exists(tpl):
            continue
        with open(tpl, encoding="utf-8") as f:
            m = re.search(rf'<section class="page" id="{re.escape(sec_id)}"[^>]*\sdata-ch="([^"]*)"', f.read())
        if m:
            return key, m.group(1)
    raise SystemExit(f"manual_template.html / maintenance_template.html 都找不到頁 #{sec_id}")


def ch_of(sec_id):
    """章號跟著模板走（新增章節後重跑本程式，圖上的「第 N 章」自動更新）。"""
    return book_of(sec_id)[1]


def ch_ref(sec_id, here="op"):
    """「第 N 章」；頁在另一本手冊 →「維修手冊第 N 章」/「操作手冊第 N 章」。"""
    key, ch = book_of(sec_id)
    return f"第 {ch} 章" if key == here else f"{BOOK_SHORT[key]}第 {ch} 章"


def href_ref(sec_id, here="op"):
    """SVG 內連結：同一本 "#id"；另一本 "@mt#id"（build 時換成檔名）。"""
    key = book_of(sec_id)[0]
    return f"#{sec_id}" if key == here else f"@{key}#{sec_id}"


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
    s = S("na", 1600, 760, "三段網路總覽（圖上的顏色是分類用，不是線皮顏色）：控制網（藍，細網路線）：Control、上Grab、下Grab、上ip、下ip 都接控制網交換機（1G 非管理型）；"
                          "相機網（青）：相機插交換機左右兩邊小孔，Grab 網卡 ② 孔用粗線接交換機中間大孔；取像直連（紫 / 桃紅，粗線）："
                          "Grab 網卡 ① 孔接 ip 背面左邊的 QSFP 孔；兩台 ip 背面右邊的 QSFP 孔互接，只給小助手用。")
    # 控制網（先畫在底下）：左上角控制網交換機 → Control、上Grab、上ip（上面那條）、下Grab、下ip（下面那條）
    cable(s, "M150,96 L150,300", "acc", 5)
    cable(s, "M280,62 L1430,62", "acc", 5)
    cable(s, "M1000,62 L1000,110", "acc", 5)
    cable(s, "M1430,62 L1430,110", "acc", 5)
    cable(s, "M40,62 L22,62 L22,692 L1525,692 L1525,620", "acc", 5)
    cable(s, "M1000,692 L1000,620", "acc", 5)
    for x, y in ((1000, 62), (1430, 62), (1000, 692), (150, 62)):  # 下ip 的線從右下角進（避開「RJ45 → 控制網」字）
        s.circ(x, y, 8, "s-f-acc")
    # 相機網
    cable(s, "M520,160 L640,160 L640,335", "info", 3)
    cable(s, "M520,560 L640,560 L640,445", "info", 3)
    cable(s, "M800,372 L840,372 L840,175 L880,175", "info")
    cable(s, "M800,408 L840,408 L840,555 L880,555", "info")
    T(s, 530, 300, "插左右小孔", 20, "s-t-info", b=True)
    T(s, 850, 290, "② → 中間大孔", 20, "s-t-info", b=True)
    # 取像直連（RDMA）
    cable(s, "M1120,175 L1310,175", "upper")
    cable(s, "M1120,555 L1310,555", "lower")
    T(s, 1215, 160, "粗線直連", 22, "s-t-upper", "m", True)
    T(s, 1215, 540, "粗線直連", 22, "s-t-lower", "m", True)
    T(s, 1128, 206, "網卡①", 20, "s-t-upper", b=True)
    T(s, 1302, 206, "左 QSFP", 20, "s-t-upper", "e", True)
    T(s, 1128, 586, "網卡①", 20, "s-t-lower", b=True)
    T(s, 1302, 586, "左 QSFP", 20, "s-t-lower", "e", True)
    # Spark ↔ Spark
    cable(s, "M1500,240 L1500,490", "ink2", 3, dash=True)
    T(s, 1486, 380, "右 QSFP 互接", 22, "s-txt2", "e", True)
    T(s, 1486, 410, "小助手用", 22, "s-txt2", "e")

    s.rect(40, 30, 240, 66, "s-s-acc", 12)
    ic_switch(s, 80, 63, "acc", 0.7)
    T(s, 118, 58, "控制網交換機", 20, "s-txt", b=True)
    T(s, 124, 86, "1G・插上就通", 18, "s-txt2")
    host(s, 40, 300, 220, 130, "acc", "pc", "Control", ["192.168.10.1"])
    host(s, 880, 110, 240, 130, "upper", "server", "上Grab", ["主機板網口"])
    host(s, 880, 490, 240, 130, "lower", "server", "下Grab", ["主機板網口"])
    host(s, 1310, 110, 240, 130, "upper", "spark", "上ip", ["上排檢測"])
    host(s, 1310, 490, 240, 130, "lower", "spark", "下ip", ["下排檢測"])
    T(s, 1316, 650, "RJ45 → 控制網", 22, "s-t-acc")
    T(s, 1316, 270, "RJ45 → 控制網", 22, "s-t-acc")
    host(s, 560, 335, 240, 110, "info", "switch", "5945", [])
    T(s, 680, 432, "相機交換機", 22, "s-txt2", "m")
    for i in range(5):
        ic_cam(s, 336 + i * 40, 150, "upper", 0.75)
        ic_cam(s, 336 + i * 40, 550, "lower", 0.75)
    T(s, 420, 205, "上排相機 37 台", 22, "s-t-upper", "m", True)
    T(s, 420, 605, "下排相機 18 台", 22, "s-t-lower", "m", True)

    legend_line(s, 60, 735, "acc", "控制網：細網路線 → 控制網交換機")
    legend_line(s, 520, 735, "info", "相機網：相機 → 交換機 → Grab")
    legend_line(s, 1060, 735, "upper", "取像直連：粗線 Grab → ip")
    s.save("net_all.svg")


def net_ctrl():
    s = S("nc", 1600, 720, "控制網（細網路線，Control 用來指揮各主機）：一台 1G 非管理型控制網交換機（插上就通、不用設定），"
                          "Control、上Grab、下Grab、上ip、下ip 各用一條 1G 細網路線接到交換機任一孔。"
                          "網路位址 192.168.10.x：Control .1、上ip .11、下ip .12、上Grab .21、下Grab .22；MTU 1500、不設閘道。")
    # 中間：控制網交換機（非管理型）
    SX, SY, SW, SH = 520, 270, 560, 140
    s.rect(SX, SY, SW, SH, "s-s-acc", 16)
    ic_switch(s, SX + 60, SY + 50, "acc", 1.0)
    T(s, SX + 116, SY + 58, "控制網交換機", 30, "s-txt", b=True)
    T(s, SX + 116, SY + 96, "1G 非管理型・插上就通・任一孔都可以", 22, "s-txt2")
    # 五條細網路線（星狀）
    drops = [(550, 200, SY, "upper"), (1050, 200, SY, "lower"), (550, 480, SY + SH, "upper"), (1050, 480, SY + SH, "lower")]
    for x, y0, y1, _ in drops:
        cable(s, f"M{x},{y0} L{x},{y1}", "acc", 6)
        s.rect(x - 14, (y1 - 12) if y1 == SY else (y1 - 4), 28, 16, "s-f-acc", 3)
    cable(s, f"M330,{SY + 70} L{SX},{SY + 70}", "acc", 6)
    s.rect(SX - 4, SY + 62, 16, 16, "s-f-acc", 3)
    host(s, 400, 30, 300, 170, "upper", "server", "上Grab", ["192.168.10.21", "主機板網口（閃燈找）"])
    host(s, 900, 30, 300, 170, "lower", "server", "下Grab", ["192.168.10.22", "主機板網口（閃燈找）"])
    host(s, 30, 255, 300, 170, "acc", "pc", "Control", ["192.168.10.1", "任一網口"])
    host(s, 400, 480, 300, 170, "upper", "spark", "上ip", ["192.168.10.11", "背面 RJ45"])
    host(s, 900, 480, 300, 170, "lower", "spark", "下ip", ["192.168.10.12", "背面 RJ45"])
    # 右邊：門號（給工程師）
    s.rect(1250, 30, 320, 395, "s-box2", 16)
    T(s, 1410, 74, "程式的門號（給工程師）", 22, "s-txt", "m", True)
    ports = [("8787", "上位機命令"), ("8100", "Grab 取像"), ("8200", "ip 檢測"), ("8300", "節點代理")]
    for i, (p, lab) in enumerate(ports):
        y = 100 + i * 78
        s.rect(1272, y, 276, 64, "s-box", 10)
        T(s, 1300, y + 42, p, 28, "s-txt", b=True, mono=True)
        T(s, 1392, y + 41, lab, 20, "s-txt2")
    # 右下：規則
    chips = [("只連機台內", "acc"), ("不連外網", "acc"), ("MTU 1500", "acc")]
    for i, (t, tone) in enumerate(chips):
        s.rect(1250, 470 + i * 70, 320, 56, f"s-s-{tone}", 28)
        T(s, 1410, 508 + i * 70, t, 24, "s-txt", "m", True, mono=(i == 2))
    T(s, 30, 700, "192.168.10.x = 網路位址（像門牌）。交換機不用設定，換孔也不用改設定；全部主機都不通 → 先看交換機電源燈。", 22, "s-txt2")
    s.save("net_ctrl.svg")


def net_cam():
    from gen_svg_hw import switch_front
    s = S("nm", 1600, 760, "相機網：相機的網路線插在 5945 交換機正面左右兩邊小孔任一孔都可以；上Grab 網卡 ② 孔用粗線接中間大孔"
                          "左起第 1 個上面（印 25），下Grab 網卡 ② 孔接左起第 2 個上面（印 27）。2027/1 底前只接上排 37 台。"
                          "相機位址：上排 192.168.5.編號、下排 192.168.4.編號（存在相機裡）。")
    pos = switch_front(s, 40, 250, 1100, True, {25: "upper", 27: "lower"})
    T(s, 40 + 287 * 1100 / 1500, 432, "左區：相機", 24, "s-t-info", "m", True)
    T(s, 40 + 820 * 1100 / 1500, 432, "中間：100G 粗線", 24, "s-t-acc", "m", True)
    T(s, 40 + 1190 * 1100 / 1500, 432, "右區：相機", 24, "s-t-info", "m", True)
    # 相機 → 右區（亂插也可以）
    picks = [(3, "upper"), (10, "upper"), (35, "upper"), (44, "upper"), (49, "upper"), (52, "upper")]
    for i, (p, tone) in enumerate(picks):
        cx = 720 + i * 72
        ic_cam(s, cx, 90, tone, 1.0)
        x, y = pos[p]
        cable(s, f"M{cx},{106} C{cx},{180} {x},{180} {x},{y - 20}", tone, 3)
    T(s, 720, 50, "相機插左區、右區任一孔（現在只接上排）", 24, "s-txt", b=True)
    T(s, 1180, 98, "…", 36, "s-txt2", "m")
    # Grab ② ← 中間大孔
    (ux, uy), (lx, ly) = pos[25], pos[27]
    cable(s, f"M{ux},{uy} C{ux},{560} {ux - 100},{560} {ux - 200},{600}", "upper")
    cable(s, f"M{lx},{ly} C{lx},{640} {lx - 60},{680} {lx - 120},{690}", "lower")
    host(s, 40, 540, 360, 120, "upper", "server", "上Grab", ["網卡 ② 孔（粗線）"], z=26)
    host(s, 430, 620, 380, 120, "lower", "server", "下Grab", ["網卡 ② 孔（粗線）"], z=26)
    s.rect(1180, 250, 380, 220, "s-s-ok", 18)
    ok_mark(s, 1220, 296, 18)
    T(s, 1250, 306, "換孔不用重設", 28, "s-txt", b=True)
    TL(s, 1206, 354, ["相機的名字和位址", "存在相機裡", "系統認名字，不認孔"], 23, "s-txt2", lh=34)
    s.rect(900, 560, 660, 180, "s-box2", 16)
    T(s, 930, 604, "相機位址（給工程師）", 24, "s-txt", b=True)
    T(s, 930, 650, "上排 192.168.5.編號", 24, "s-t-upper", b=True, mono=True)
    T(s, 930, 696, "下排 192.168.4.編號", 24, "s-t-lower", b=True, mono=True)
    T(s, 1290, 674, "例：CCD05 → .5", 22, "s-txt2")
    s.save("net_cam.svg")


def net_rdma():
    from gen_svg_hw import spark_rear, nic_bracket
    s = S("nr", 1600, 760, "取像直連（RDMA，粗線 100G）：上Grab 網卡印「1」的孔（上面）接 上ip 背面左邊的 QSFP 孔；"
                          "下Grab 網卡印「1」的孔接 下ip 背面左邊的 QSFP 孔；網卡印「2」的孔接交換機中間大孔；"
                          "兩台 ip 背面右邊的 QSFP 孔互接，只給小助手用。①↔左 QSFP 這條線不能插錯。"
                          "位址：上 192.168.3.2 ↔ 192.168.3.1，下 192.168.17.2 ↔ 192.168.17.1。")

    def row(y, tone, g, sp, gip, sip, sw):
        T(s, 60, y + 20, f"{g} 網卡", 28, f"s-t-{tone}", b=True)
        c = nic_bracket(s, 160, y + 50, 250, 2, True, {0: tone, 1: "info"})
        T(s, 130, c[0][1] + 10, "①", 30, f"s-t-{tone}", "m", True)
        T(s, 130, c[1][1] + 10, "②", 30, "s-t-info", "m", True)
        sc = spark_rear(s, 820, y + 40, 700, {"qL": tone, "qR": "ink2"}, sp, tone)
        T(s, sc["qL"][0], sc["qL"][1] - 34, "左", 22, "s-txt", "m", True)
        T(s, sc["qR"][0], sc["qR"][1] - 34, "右", 22, "s-txt", "m", True)
        (x0, y0), (x1, y1) = c[0], sc["qL"]
        cable(s, f"M{x0},{y0} C{x0 + 420},{y0} {x1},{y1 + 150} {x1},{y1}", tone)
        T(s, 520, y + 120, "粗線：① → 左 QSFP", 26, f"s-t-{tone}", "m", True)
        T(s, 840, y + 300, f"位址 {gip} ↔ {sip}", 20, "s-txt2", mono=True)
        # ② → 交換機
        x2, y2 = c[1]
        cable(s, f"M{x2},{y2} L{x2 + 90},{y2} L{x2 + 90},{y + 300}", "info", 5)
        T(s, x2 + 104, y + 300, f"→ 交換機中間大孔（{sw}）", 22, "s-t-info", b=True)
        return sc

    a = row(20, "upper", "上Grab", "上ip", "192.168.3.2", "192.168.3.1", "印 25")
    b = row(380, "lower", "下Grab", "下ip", "192.168.17.2", "192.168.17.1", "印 27")
    (ax, ay), (bx, by) = a["qR"], b["qR"]
    cable(s, f"M{ax},{ay} C{ax + 90},{ay + 80} {bx + 90},{by - 80} {bx},{by}", "ink2", 3, dash=True)
    T(s, 1560, (ay + by) / 2, "右 QSFP 互接", 22, "s-txt2", "e", True)
    T(s, 1560, (ay + by) / 2 + 30, "小助手用", 22, "s-txt2", "e")
    s.rect(60, 690, 1480, 60, "s-s-warn", 14)
    s.warn_icon(100, 720, 0.8)
    T(s, 136, 729, "網卡 ① ↔ ip 左 QSFP 固定，插錯就連不上 → 小助手會偵測並提示", 26, "s-txt", b=True)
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
    s = S("ao", 1600, 760, "開啟小助手：按 Control 右上角「小助手」。沒開時按「開啟小助手」→「確定開啟」。跑貨中顯示 A（先停線才能開，網路健檢可以跑）；"
                          "已停線顯示 B（在 下ip 一台載入模型，約 5 分鐘；第一次約 18 分鐘）；C 連不到下ip → 先跑網路健檢；D 問題解決、全部綠燈 → 結束並回生產。")
    bx, by = ctl_bar(s, 40, 30, 760)
    cursor(s, bx + 20, by + 8, 1.1)
    tip(s, 860, 30, 700, ["按右上角「小助手」；沒開 → 按「開啟小助手」", "→「確定開啟」；之後依狀態顯示 A–D"], "info", 26)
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
    btn_ghost(s, x + 40, Y + 320, W - 80, 56, "網路健檢（可以跑）", "ok", 24)
    TL(s, x + W / 2, Y + 420, ["小助手會用掉", "下ip 大部分記憶體"], 20, "s-txt2", "m")
    # B
    x = xs[1]
    card(s, x, Y, W, H, "info", "B　啟動中")
    T(s, x + W / 2, Y + 140, "約 5 分鐘", 44, "s-t-info", "m", True)
    T(s, x + W / 2, Y + 184, "第一次約 18 分鐘・下ip", 22, "s-txt2", "m")
    check_row(s, x + 90, Y + 230, "停 IP", "ok", 26)
    check_row(s, x + 90, Y + 280, "知識庫", "ok", 26)
    check_row(s, x + 90, Y + 330, "載入模型", "run", 26)
    TL(s, x + W / 2, Y + 400, ["等的時候", "可以先跑網路健檢"], 22, "s-txt2", "m")
    # C
    x = xs[2]
    card(s, x, Y, W, H, "bad", "C　連不到下ip")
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
    T(s, px + 44, 560, "上Grab 相機網口 MTU 不對", 24, "s-txt", b=True)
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
    co(4, 1100, 290, "收診斷包", "打包交給維修工程師", True, px + 456, 275)
    s.save("assist_panel.svg")


def assist_ask():
    s = S("aq", 1600, 700, "貼截圖提問：1 用 Win+Shift+S 截圖；2 在小助手按 Ctrl+V 貼上，打一句話；"
                          "3 小助手自動讀截圖、跑網路健檢、讀 log、查 ip；4 給出結論與「幫我修」按鈕。")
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
    for j, t in enumerate(["讀截圖", "網路健檢", "讀紀錄", "查 ip"]):
        check_row(s, x + 60, Y + 140 + j * 70, t, "ok", 28)
    T(s, x + W / 2, Y + 440, "你不用做任何事", 24, "s-txt2", "m")
    # 4 結論
    x = xs[3]
    T(s, x + 80, Y + 50, "結論", 30, "s-txt", b=True)
    s.rect(x + 30, Y + 90, 290, 300, "s-s-bad", 12)
    T(s, x + 175, Y + 136, "上Grab 相機網口 MTU", 24, "s-txt", "m", True)
    T(s, x + 175, Y + 186, "1500", 24, "s-t-bad", "m", True, mono=True)
    T(s, x + 175, Y + 218, "↓", 24, "s-txt2", "m")
    T(s, x + 175, Y + 252, "9000", 24, "s-t-ok", "m", True, mono=True)
    btn(s, x + 70, Y + 300, 210, 60, "幫我修", "ok", 28)
    T(s, x + W / 2, Y + 440, "附「為什麼」說明", 24, "s-txt2", "m")
    s.save("assist_ask.svg")


def assist_fix():
    s = S("af", 1600, 720, "幫我修與自動復原：按「幫我修」→ 再按「確定」→ 小助手改設定 → 120 秒內按「保留」→ 自動重測，全部綠燈才算完成；"
                          "120 秒內沒按「保留」（或改完連不上）→ 自動復原成原本設定。修完還是紅燈 → 收診斷包，通知維修工程師。")
    # 1 按幫我修
    btn(s, 40, 250, 240, 80, "幫我修", "ok", 34)
    cursor(s, 220, 300, 1.1)
    T(s, 160, 380, "再按「確定」", 28, "s-txt", "m", True)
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
    T(s, cx, cy + 4, "120 秒", 36, "s-txt", "m", True)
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
    T(s, 1077, 480, "120 秒到", 22, "s-txt2", "m")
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
    T(s, 910, 646, "還是紅燈 → 收診斷包、通知維修工程師", 30, "s-txt", b=True)
    s.save("assist_fix.svg")


def assist_stop():
    s = S("as", 1600, 640, "結束並回生產：按鈕在小助手 D（問題解決了），或系統設定 → 系統狀態 →「機況助手」卡。按一次 → 關小助手、釋放下ip 記憶體 → 重新啟動檢測程式 → "
                          "自動重送配方 → 三燈綠、燈列沒有紅燈、沒有 P01 / P09 卡，上位機問就緒回 OK。")
    btn(s, 40, 120, 380, 110, "結束並回生產", "ok", 40)
    cursor(s, 360, 190, 1.3)
    T(s, 230, 290, "按一次就好", 28, "s-txt2", "m", True)
    steps = [("關小助手", "釋放下ip 記憶體", "info"),
             ("重啟檢測", "檢測程式自動開", "info"),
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
    tip(s, 40, 360, 1520, ["按鈕在哪：小助手 D「問題解決了」；或 系統設定 → 系統狀態 →「機況助手」卡（要馬上跑貨時）"], "info", 28, 90)
    tip(s, 40, 480, 1520, ["約 1–2 分鐘；三燈綠＋燈列沒有紅燈＋沒有 P01 / P09 卡，就可以送料"], "ok", 28, 90)
    s.save("assist_stop.svg")


# ════════════════════════════════════════════════════════════════════
# 網路健檢
# ════════════════════════════════════════════════════════════════════
def nc_layers():
    s = S("nl", 1600, 700, "網路健檢由近到遠檢查（程式分 6 層，這裡合併成 5 格）：1 本機 Control 網卡、2 控制網交換機與細網路線（不直接測：主機全部不通時推論是交換機、Control 那條線或 Control 網卡）、3 上下Grab 與上下ip、"
                          "4 各主機的程式有沒有開（工程師看門號 8100 8200 8300 8787）、5 相機網與取像直連的網路位址。離線也能跑，不需要小助手。")
    T(s, 800, 50, "由近到遠，一層一層查", 34, "s-txt", "m", True)
    cols = [("本機", "Control 網卡", "位址對不對", "pc", "acc"),
            ("交換機", "控制網交換機・細線", "全不通→推論", "wire", "acc"),
            ("主機", "Grab / ip", "ping 得到", "server", "upper"),
            ("程式", "取像・檢測程式", "有開嗎", "port", "info"),
            ("位址", "相機網 / 粗線直連", "位址對嗎", "cam", "lower")]
    W, gap, Y, H = 272, 40, 110, 440
    for i, (t, sub, chk, ic, tone) in enumerate(cols):
        x = 40 + i * (W + gap)
        s.rect(x, Y, W, H, f"s-s-{tone}", 18)
        N(s, x + W / 2, Y, i + 1, tone, 28, 30)
        if ic == "port":
            for j, p in enumerate(["取像", "檢測", "管理"]):
                s.rect(x + 50, Y + 70 + j * 46, W - 100, 38, "s-box2", 8)
                T(s, x + W / 2, Y + 97 + j * 46, p, 24, "s-txt", "m", True)
        elif ic == "server":
            ic_server(s, x + W / 2 - 50, Y + 120, "upper", 0.9)
            ic_spark(s, x + W / 2 + 50, Y + 120, "lower", 0.9)
        elif ic == "wire":
            cable(s, f"M{x + 50},{Y + 120} L{x + W - 50},{Y + 120}", "acc", 7)
            s.rect(x + 34, Y + 104, 34, 32, "s-box2", 6)
            s.rect(x + W - 68, Y + 104, 34, 32, "s-box2", 6)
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
    T(s, 130, 651, "離線也能跑：不需要小助手、不需要 ip", 32, "s-txt", b=True)
    s.save("nc_layers.svg")


def nc_colors():
    s = S("nk", 1600, 720, "網路健檢結果怎麼看：綠框 = 正常；紅色粗框 = 這裡壞；灰色虛線 = 上一層壞了，先不測。"
                          "例：Control 網路位址是 169.254.12.7（紅框），後面的控制網交換機與四台主機都是虛線待測。先修紅框。")
    # 示意圖
    s.rect(40, 250, 250, 160, "s-s-bad", 14)
    s.rect(30, 240, 270, 180, "s-redframe", 18)
    ic_pc(s, 100, 300, "bad", 1.0)
    T(s, 150, 310, "Control", 28, "s-txt", b=True)
    T(s, 165, 380, "169.254.12.7", 22, "s-t-bad", "m", True, mono=True)
    arrow(s, 304, 330, 366, 330, "ink", 3)
    s.rect(372, 270, 230, 120, "s-ghostbox", 14)
    T(s, 487, 340, "控制網交換機", 26, "s-ghosttxt", "m", True)
    names = ["上Grab", "下Grab", "上ip", "下ip"]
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
    s = S("nt", 1600, 740, "網路健檢結果卡：① 看紅字結論（例：上Grab 相機網口 MTU 1500，應為 9000）；② 按「幫我修」；"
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
    T(s, px + 124, 200, "上Grab 相機網口 MTU 不對", 34, "s-txt", b=True)
    T(s, px + 124, 254, "現在 1500，應為 9000", 28, "s-txt2", mono=False)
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


# ════════════════════════════════════════════════════════════════════
# 接線與換硬體
# ════════════════════════════════════════════════════════════════════
def plug_icon(s, cx, cy, tone="acc", k=1.0):
    """網路線接頭插進網口。"""
    s.rect(cx + 10 * k, cy - 40 * k, 90 * k, 80 * k, "s-box2", 8)
    s.rect(cx + 24 * k, cy - 22 * k, 62 * k, 44 * k, "s-f-ink2", 4)
    s.circ(cx + 90 * k, cy - 32 * k, 5 * k, "s-f-ok")
    s.rect(cx - 70 * k, cy - 16 * k, 70 * k, 32 * k, f"s-f-{tone}", 4)
    s.rect(cx - 4 * k, cy - 12 * k, 30 * k, 24 * k, f"s-f-{tone}", 2)
    cable(s, f"M{cx - 70 * k},{cy} C{cx - 120 * k},{cy} {cx - 120 * k},{cy + 70 * k} {cx - 170 * k},{cy + 70 * k}", tone)
    arrow(s, cx - 50 * k, cy - 34 * k, cx + 6 * k, cy - 34 * k, "ink", 3)


def wire_three():
    s = S("w3", 1600, 720, "人員只做三件事：1 接線；2 看 Power 燈亮；3 按「自動設定好」（換新相機按「設定新相機」）→「確定」。IP、名稱、相機參數、送圖路由由小助手自動完成，"
                          "完成後自動驗證連線。Power 燈不亮 → 查電源線、插座、開關。")
    W, Y, H = 470, 30, 430
    xs = [40, 565, 1090]
    titles = ["接線", "看 Power 燈", "按「自動設定好」"]
    subs = ["插到底、卡榫要扣上", "亮 = 有電", "其他交給小助手"]
    for i, x in enumerate(xs):
        s.rect(x, Y, W, H, "s-s-acc" if i < 2 else "s-s-ok", 18)
        N(s, x + 46, Y + 46, i + 1, "acc" if i < 2 else "ok", 30, 34)
        T(s, x + W / 2, Y + 330, titles[i], 40, "s-txt", "m", True)
        T(s, x + W / 2, Y + 380, subs[i], 26, "s-txt2", "m")
        if i < 2:
            arrow(s, x + W + 4, Y + H / 2, xs[i + 1] - 6, Y + H / 2, "ink", 5)
    plug_icon(s, xs[0] + 250, Y + 170, "acc", 1.2)
    # Power 燈
    x = xs[1]
    s.rect(x + 95, Y + 90, 280, 160, "s-f-ink2", 14)
    s.rect(x + 115, Y + 110, 140, 14, "s-f-line", 4)
    s.rect(x + 115, Y + 134, 140, 14, "s-f-line", 4)
    lamp(s, x + 320, Y + 170, 26, "ok")
    T(s, x + 320, Y + 230, "POWER", 20, "s-on", "m", True, mono=True)
    # 自動設定鈕
    x = xs[2]
    btn(s, x + 70, Y + 140, 330, 90, "自動設定好", "ok", 36)
    cursor(s, x + 340, Y + 200, 1.4)
    # 自動完成
    T(s, 40, 530, "小助手自動完成", 30, "s-txt", b=True)
    items = ["位址", "名稱", "相機參數", "送圖設定", "驗證連線"]
    x = 300
    for t in items:
        w = len(t) * 28 + 90
        s.rect(x, 495, w, 56, "s-s-ok", 28)
        ok_mark(s, x + 30, 523, 15)
        T(s, x + 56, 533, t, 26, "s-txt", b=True)
        x += w + 18
    tip(s, 40, 600, 1520, ["Power 燈不亮 → 查電源線、插座、開關；還是不亮 → 找工程師"], "warn", 28, 90)
    s.save("wire_three.svg")


def wire_swap():
    s = S("ws", 1600, 720, "100G 粗線對調：正確是上Grab 網卡 ① 孔接 上ip 背面左邊 QSFP、下Grab 網卡 ① 孔接 下ip 背面左邊 QSFP。"
                          "對調時上Grab 接到 下ip、下Grab 接到 上ip；小助手會偵測，可選「自動設定好」或「教我把線改回」。")

    def panel(x, tone, title, swapped):
        s.rect(x, 20, 740, 540, f"s-s-{tone}", 18)
        (ok_mark if not swapped else bad_mark)(s, x + 50, 70, 22)
        T(s, x + 86, 82, title, 34, "s-txt", b=True)
        boxes = [("上Grab", "upper", x + 40, 140), ("下Grab", "lower", x + 40, 360),
                 ("上ip", "upper", x + 460, 140), ("下ip", "lower", x + 460, 360)]
        for n, t, bx, by in boxes:
            s.rect(bx, by, 240, 120, f"s-s-{t}", 14)
            (ic_server if "Grab" in n else ic_spark)(s, bx + 50, by + 60, t, 0.9)
            T(s, bx + 96, by + 60, n, 30, "s-txt", b=True)
            T(s, bx + (226 if "Grab" in n else 14), by + 104, "網卡 ①" if "Grab" in n else "左 QSFP", 22,
              "s-txt2", "e" if "Grab" in n else "", True)
        c = "ok" if not swapped else "bad"
        if not swapped:
            cable(s, f"M{x + 280},200 L{x + 460},200", c)
            cable(s, f"M{x + 280},420 L{x + 460},420", c)
        else:
            cable(s, f"M{x + 280},200 C{x + 370},200 {x + 370},420 {x + 460},420", c)
            cable(s, f"M{x + 280},420 C{x + 370},420 {x + 370},200 {x + 460},200", c)
            s.circ(x + 370, 310, 30, "s-f-card")
            bad_mark(s, x + 370, 310, 26)
            T(s, x + 370, 530, "上Grab 接到 下ip", 28, "s-t-bad", "m", True)

    panel(40, "ok", "正確", False)
    panel(820, "bad", "對調了", True)
    T(s, 40, 640, "小助手偵測到 →", 32, "s-txt", b=True)
    btn(s, 330, 600, 380, 76, "自動設定好", "ok", 32)
    T(s, 520, 708, "不用動線", 22, "s-txt2", "m")
    btn_ghost(s, 760, 600, 380, 76, "教我把線改回", "acc", 30)
    T(s, 950, 708, "一步一張圖", 22, "s-txt2", "m")
    s.save("wire_swap.svg")


def wire_port():
    from gen_svg_hw import switch_front
    s = S("wp", 1600, 720, "相機插到別的孔：在交換機正面左右兩邊小孔之間換孔都不算錯，系統靠相機名字自動跟上，不用處理；"
                          "插到中間大孔，或插到另一台交換機（兩台 SN2201 以後），才要處理：照小助手提示改插回左右兩邊任一小孔。")
    pos = switch_front(s, 40, 300, 1100, True, {33: "ok", 9: "ok", 29: "bad", 31: "bad"})
    T(s, 40 + 1190 * 1100 / 1500, 482, "右區：相機區", 24, "s-t-info", "m", True)
    T(s, 40 + 287 * 1100 / 1500, 482, "左區：相機區", 24, "s-t-info", "m", True)
    T(s, 40 + 820 * 1100 / 1500, 482, "中間大孔", 24, "s-t-acc", "m", True)
    # 右區內換孔：OK
    ic_cam(s, 920, 110, "upper", 1.8)
    T(s, 920, 180, "CCD12", 26, "s-txt", "m", True, mono=True)
    (ax, ay), (bx, by) = pos[33], pos[9]
    cable(s, f"M900,200 C900,250 {ax},250 {ax},{ay - 18}", "ok", 5, dash=True)
    cable(s, f"M940,200 C940,250 {bx},250 {bx},{by - 18}", "ok")
    T(s, 560, 545, "左右區之間換孔：OK", 28, "s-t-ok", b=True)
    # 插到別區：要處理
    ic_cam(s, 300, 110, "upper", 1.8)
    T(s, 300, 180, "CCD07", 26, "s-txt", "m", True, mono=True)
    (cx, cy), (dx, dy) = pos[29], pos[31]
    cable(s, f"M290,200 C290,250 {cx},250 {cx},{cy - 18}", "bad")
    cable(s, f"M320,200 C320,260 {dx},240 {dx},{dy - 18}", "bad", 5, dash=True)
    T(s, 60, 590, "插到中間大孔：要處理", 28, "s-t-bad", b=True)
    # 右欄說明
    s.rect(1180, 40, 380, 230, "s-s-ok", 16)
    ok_mark(s, 1220, 86, 20)
    T(s, 1252, 96, "不用處理", 30, "s-txt", b=True)
    TL(s, 1206, 146, ["左右兩邊任一小孔", "系統認相機名字", "自動跟上"], 24, "s-txt2", lh=36)
    s.rect(1180, 300, 380, 230, "s-s-bad", 16)
    bad_mark(s, 1220, 346, 20)
    T(s, 1252, 356, "要處理", 30, "s-txt", b=True)
    TL(s, 1206, 406, ["插到中間大孔", "插到另一台交換機", "→ 改插回左右任一小孔"], 24, "s-txt2", lh=36)
    tip(s, 40, 610, 1520, ["插錯區：「掃描相機」會少這台（S12）→ 改插回左右任一小孔，再掃一次",
                           "另一台交換機：2027/1 底換兩台 SN2201 以後才有（現在只有一台 5945）；到時小助手會提示"], "warn", 24, 100)
    s.save("wire_port.svg")


def wire_newcam():
    s = S("wn", 1600, 700, "換新相機：1 裝上新相機、接線、看 Power 燈；2 小助手偵測「CCD07 序號變了」；3 按「設定新相機」→ 確認框按「確定」（最多等 5 分鐘）；"
                          "4 IP、名稱、參數自動寫回，並自動驗證連線。")
    W, Y, H = 350, 30, 560
    xs = [40, 430, 820, 1210]
    heads = ["裝上新相機", "自動偵測", "按一下＋確定", "自動寫回"]
    for i, x in enumerate(xs):
        s.rect(x, Y, W, H, "s-box" if i < 3 else "s-s-ok", 16)
        N(s, x + 40, Y + 40, i + 1, "acc" if i < 3 else "ok", 24, 28)
        T(s, x + 76, Y + 50, heads[i], 30, "s-txt", b=True)
        if i < 3:
            arrow(s, x + W + 4, Y + H / 2, xs[i + 1] - 6, Y + H / 2, "ink", 5)
    x = xs[0]
    ic_cam(s, x + 175, Y + 200, "upper", 3.0)
    lamp(s, x + 120, Y + 330, 14, "ok")
    T(s, x + 145, Y + 338, "Power 亮", 26, "s-txt", b=True)
    T(s, x + W / 2, Y + 450, "接線、看燈就好", 24, "s-txt2", "m")
    x = xs[1]
    s.rect(x + 25, Y + 120, 300, 230, "s-s-warn", 14)
    s.warn_icon(x + 175, Y + 180, 1.2)
    T(s, x + 175, Y + 260, "偵測到新相機", 28, "s-txt", "m", True)
    T(s, x + 175, Y + 310, "CCD07 序號變了", 26, "s-txt2", "m")
    T(s, x + W / 2, Y + 450, "不用查序號", 24, "s-txt2", "m")
    x = xs[2]
    btn(s, x + 25, Y + 200, 300, 84, "設定新相機", "ok", 32)
    cursor(s, x + 270, Y + 260, 1.3)
    T(s, x + W / 2, Y + 450, "生產中不會自動設定", 24, "s-txt2", "m")
    x = xs[3]
    for j, t in enumerate(["IP 192.168.5.7", "名稱 CCD07", "曝光等參數", "驗證連線"]):
        check_row(s, x + 30, Y + 150 + j * 76, t, "ok", 26)
    T(s, x + W / 2, Y + 450, "失敗會自動復原", 24, "s-txt2", "m")
    tip(s, 40, 610, 1520, ["相機的編號與 IP 存在相機裡：同一台相機換孔不用重設"], "info", 26, 76)
    s.save("wire_newcam.svg")


def wire_paths():
    s = S("wa", 1600, 720, "小助手發現接法和設定不同時有兩條路：「自動設定好」不用動線，系統配合現在的接法；"
                          "「教我把線改回」一步一張圖，插完自動重查。設定失敗自動復原、完成後自動驗證連線、生產中不會自動設定。")

    def col(x, tone, title, tag, steps, solid):
        s.rect(x, 20, 740, 500, f"s-s-{tone}", 18)
        (btn if solid else btn_ghost)(s, x + 40, 50, 420, 84, title, tone, 36)
        if tag:
            s.rect(x + 500, 66, 130, 52, "s-f-warn", 26)
            T(s, x + 565, 101, tag, 26, "s-on", "m", True)
        for j, t in enumerate(steps):
            N(s, x + 80, 210 + j * 100, j + 1, tone, 28, 30)
            T(s, x + 130, 222 + j * 100, t, 32, "s-txt", b=(j == 0))

    col(40, "ok", "自動設定好", "建議", ["不用動線", "系統配合現在的接法", "自動驗證連線"], True)
    col(820, "acc", "教我把線改回", "", ["一步一張圖", "照圖拔、插", "插完自動重查"], False)
    chips = [("設定失敗自動復原", "ok"), ("完成後自動驗證連線", "ok"), ("生產中不會自動設定", "warn")]
    for i, (t, tone) in enumerate(chips):
        x = 40 + i * 515
        s.rect(x, 580, 490, 90, f"s-s-{tone}", 45)
        (ok_mark(s, x + 50, 625, 22) if tone == "ok" else s.warn_icon(x + 50, 625, 0.9))
        T(s, x + 88, 636, t, 30, "s-txt", b=True)
    s.save("wire_paths.svg")


# ════════════════════════════════════════════════════════════════════
# 備援
# ════════════════════════════════════════════════════════════════════
def dr_where():
    s = S("dw", 1600, 720, "小助手在哪裡：只在 下ip（一台）跑模型；上ip 放同一份模型當備援，下ip 掛了改由 上ip 載入；每天 03:30 把資料備份到下Grab 與上Grab。"
                          "Control 電腦上的操作手冊、網路健檢、異常卡不靠 ip，ip 都掛了也能用。")
    host(s, 60, 40, 420, 180, "lower", "spark", "下ip", ["主力：小助手在這台跑", "載入約 5 分鐘"], z=32)
    host(s, 1120, 40, 420, 180, "upper", "spark", "上ip", ["備援：放同一份模型", "平常不跑"], z=32)
    s.rect(380, 52, 130, 44, "s-f-ok", 22)
    T(s, 445, 82, "主", 26, "s-on", "m", True)
    s.rect(1440, 52, 80, 44, "s-f-info", 22)
    T(s, 1480, 82, "備", 26, "s-on", "m", True)
    cable(s, "M480,130 L1120,130", "ink2", 3, dash=True)
    T(s, 800, 116, "平常只有 下ip 跑", 24, "s-txt2", "m")
    # 備份
    host(s, 60, 400, 420, 170, "lower", "server", "下Grab", ["資料備份（主檔）"], z=30)
    host(s, 590, 400, 420, 170, "upper", "server", "上Grab", ["資料備份（第三份）"], z=30)
    cable(s, "M270,222 L270,300 L1330,300 L1330,222", "ink2", 3, dash=True)
    arrow_p(s, "M270,300 L270,394", "ink", 3)
    arrow_p(s, "M800,300 L800,394", "ink", 3)
    T(s, 820, 286, "每天 03:30 備份", 26, "s-txt2", b=True)
    # Control
    s.rect(1120, 380, 440, 280, "s-s-acc", 18)
    ic_pc(s, 1170, 430, "acc", 0.9)
    T(s, 1220, 442, "Control 電腦", 32, "s-txt", b=True)
    for j, t in enumerate(["操作手冊（離線）", "網路健檢", "異常卡・收診斷包"]):
        check_row(s, 1150, 518 + j * 46, t, "ok", 26)
    T(s, 1340, 690, "不靠 ip，都能用", 26, "s-t-acc", "m", True)
    s.save("dr_where.svg")


def dr_spark03():
    s = S("d3", 1600, 720, "下ip 掛了：下排檢測改用降級運轉 C，由 上ip 算（變慢不漏檢）；小助手改由 上ip 載入同一個模型（約 5 分鐘；第一次約 18 分鐘）。"
                          "人員：看異常卡 → 降級運轉 C → 通知工程師 → 等待時網路健檢、手冊、異常卡照常可用。")
    host(s, 40, 60, 380, 170, "bad", "spark", "下ip", ["掛了"], z=34)
    s.rect(30, 50, 400, 190, "s-redframe", 20)
    host(s, 40, 380, 380, 170, "ok", "spark", "上ip", ["接手"], z=34)
    arrow_p(s, "M230,244 L230,370", "ok", 7)
    # 兩件事
    s.rect(520, 60, 1040, 150, "s-box", 16)
    T(s, 550, 110, "下排檢測", 32, "s-txt", b=True)
    T(s, 550, 160, "降級運轉 C：改由 上ip 算", 28, "s-txt")
    T(s, 1530, 160, "變慢・不漏檢", 26, "s-t-ok", "e", True)
    s.rect(520, 240, 1040, 150, "s-box", 16)
    T(s, 550, 290, "小助手", 32, "s-txt", b=True)
    T(s, 550, 340, "改由 上ip 載入同一個模型", 28, "s-txt")
    T(s, 1530, 340, "約 5 分鐘（第一次 18）", 26, "s-t-warn", "e", True)
    # 人員步驟
    T(s, 520, 460, "你要做的", 30, "s-txt", b=True)
    steps = ["看異常卡 P01", "降級運轉 C", "通知工程師", "照常用健檢・手冊"]
    for i, t in enumerate(steps):
        x = 520 + i * 265
        s.rect(x, 490, 245, 120, "s-s-acc", 14)
        N(s, x + 34, 524, i + 1, "acc", 22, 26)
        T(s, x + 122, 580, t, 26, "s-txt", "m", True)
        if i < 3:
            arrow(s, x + 247, 550, x + 263, 550, "ink", 3)
    T(s, 520, 680, f"降級怎麼切 → {ch_ref('sub-degrade', 'mt')}", 26, "s-t-acc", b=True)   # 本圖在維修保養手冊
    s.save("dr_spark03.svg")


def dr_both():
    s = S("db", 1600, 720, "兩台 ip 都掛：產線停（不能檢測）。還能用：異常卡、網路健檢、操作手冊、收診斷包。不能用：檢測、小助手。"
                          "工程師先恢復檢測（約 4 小時），小助手約 1–2 天。人員：收診斷包、通知工程師。")
    for i, n in enumerate(["上ip", "下ip"]):
        y = 40 + i * 200
        host(s, 40, y, 380, 160, "bad", "spark", n, ["掛了"], z=32)
        s.rect(30, y - 10, 400, 180, "s-redframe", 20)
    s.rect(40, 450, 380, 100, "s-s-bad", 16)
    T(s, 230, 512, "產線停", 40, "s-t-bad", "m", True)
    # 還能用 / 不能用
    s.rect(480, 40, 520, 510, "s-s-ok", 18)
    T(s, 520, 100, "還能用", 36, "s-txt", b=True)
    for j, t in enumerate(["異常卡", "網路健檢", "操作手冊", "收診斷包"]):
        check_row(s, 520, 180 + j * 70, t, "ok", 32)
    s.rect(520, 450, 440, 80, "s-s-bad", 14)
    bad_mark(s, 560, 490, 18)
    T(s, 594, 502, "不能用：檢測、小助手", 28, "s-txt", b=True)
    # 時間線
    s.rect(1060, 40, 500, 510, "s-box", 18)
    T(s, 1090, 100, "工程師恢復順序", 32, "s-txt", b=True)
    N(s, 1110, 190, 1, "warn", 26, 28)
    T(s, 1150, 200, "先恢復檢測", 30, "s-txt", b=True)
    T(s, 1150, 244, "約 4 小時", 26, "s-txt2")
    arrow(s, 1110, 270, 1110, 330, "ink", 3)
    N(s, 1110, 370, 2, "info", 26, 28)
    T(s, 1150, 380, "再恢復小助手", 30, "s-txt", b=True)
    T(s, 1150, 424, "約 1–2 天", 26, "s-txt2")
    tip(s, 40, 600, 1520, ["你要做的：收診斷包 → 通知工程師"], "warn", 32, 96)
    s.save("dr_both.svg")


# ════════════════════════════════════════════════════════════════════
# 3D 備用圖（WebGL 載入失敗時顯示）
# ════════════════════════════════════════════════════════════════════
def machine_top():
    s = S("mt", 1600, 720, "機台俯視平面圖（3D 備用圖）：上排 37 台相機（紫）與下排 18 台相機（桃紅）橫跨玻璃；"
                          "右側機櫃有 Control、5945 相機交換機、上Grab、下Grab、上ip、下ip。")
    T(s, 40, 50, "俯視圖（3D 無法顯示時）", 30, "s-txt", b=True)
    gx, gy, gw, gh = 60, 150, 1060, 460
    s.rect(gx, gy, gw, gh, "s-box2", 10)
    T(s, gx + gw / 2, gy + gh / 2 + 10, "玻璃基板（掃描方向 ↕）", 28, "s-ghosttxt", "m")
    s.rect(gx - 20, gy + 70, gw + 40, 50, "s-s-upper", 8)
    for i in range(37):
        x = gx + 14 + i * (gw - 28) / 36
        s.rect(x - 11, gy + 80, 22, 30, "s-f-upper", 3)
    T(s, gx, gy + 60, "上排 CCD01–37（玻璃上方）", 24, "s-t-upper", b=True)
    s.rect(gx - 20, gy + 330, gw + 40, 50, "s-s-lower", 8)
    for i in range(18):
        x = gx + 30 + i * (gw - 60) / 17
        s.rect(x - 13, gy + 340, 26, 30, "s-f-lower", 3)
    T(s, gx, gy + 420, "下排 CCD38–55（玻璃下方）", 24, "s-t-lower", b=True)
    rx = 1220
    s.rect(rx, 90, 340, 590, "s-box", 14)
    T(s, rx + 170, 130, "機櫃", 28, "s-txt", "m", True)
    items = [("Control", "acc", "pc"), ("5945 交換機", "info", "switch"), ("上Grab", "upper", "server"),
             ("下Grab", "lower", "server"), ("上ip", "upper", "spark"), ("下ip", "lower", "spark")]
    for i, (n, t, ic) in enumerate(items):
        y = 160 + i * 86
        s.rect(rx + 20, y, 300, 72, f"s-s-{t}", 10)
        ICONS[ic](s, rx + 62, y + 36, t, 0.6)
        T(s, rx + 100, y + 46, n, 26, "s-txt", b=True)
    s.save("machine_top.svg")


# ════════════════════════════════════════════════════════════════════
# 既有頁改圖（原本是表格或大段文字）
# ════════════════════════════════════════════════════════════════════
def ex_safety2():
    s = S("es", 1600, 680, "改設定前五件事。改位址或相機名稱、改網口、切換降級運轉：這些只有維修工程師能改，操作員看到要改請通知維修工程師。"
                          "改位址前先確認沒在跑片；改網口用「試套用」，120 秒沒確認自動還原；降級運轉要經班長或維修工程師同意，只在兩片之間切，恢復要人按；"
                          "異常卡 1-2-3 做完再關；Control 電腦不連外網、不自動更新。")
    s.rect(40, 0, 1520, 64, "s-s-bad", 14)
    T(s, 800, 44, "前三項只有維修工程師能改：操作員看到要改 → 通知維修工程師", 30, "s-txt", "m", True)
    s.add('<g transform="translate(0,80)">')
    W = 290
    data = [("改位址 / 名稱", ["維修工程師改", "先確認沒在跑片"], "warn"),
            ("改網口", ["維修工程師用", "「試套用」"], "info"),
            ("降級運轉", ["班長或維修工程師", "同意才切"], "warn"),
            ("異常卡", ["1-2-3 做完", "再關"], "info"),
            ("Control 電腦", ["不連外網", "不自動更新"], "bad")]
    for i, (t, ls, tone) in enumerate(data):
        x = 40 + i * 312
        cx = x + W / 2
        s.rect(x, 20, W, 560, f"s-s-{tone}", 18)
        s.circ(cx, 170, 92, "s-f-card")
        if i == 0:
            ic_cam(s, cx - 10, 170, "upper", 2.4)
            s.circ(cx + 50, 215, 28, "s-f-warn")
            s.rect(cx + 39, 200, 8, 30, "s-on", 2)
            s.rect(cx + 53, 200, 8, 30, "s-on", 2)
        elif i == 1:
            s.circ(cx, 170, 62, "s-k-info")
            s.path(f"M{cx},{108} A62,62 0 1 1 {cx - 59},{151}", "s-line s-c-info s-w7")
            T(s, cx, 182, "120 秒", 30, "s-txt", "m", True)
        elif i == 2:
            arrow(s, cx - 60, 145, cx + 60, 145, "warn", 7)
            arrow(s, cx + 60, 200, cx - 60, 200, "ink", 7)
            T(s, cx, 260, "片 ｜ 片", 24, "s-txt2", "m")
        elif i == 3:
            s.rect(cx - 55, 105, 110, 130, "s-box", 8)
            s.rect(cx - 55, 105, 12, 130, "s-f-warn", 4)
            for j in range(3):
                N(s, cx - 15, 135 + j * 36, j + 1, "info", 13, 18)
                s.rect(cx + 4, 128 + j * 36, 38, 10, "s-bar", 3)
        else:
            ic_pc(s, cx - 15, 165, "acc", 1.7)
            s.circ(cx + 50, 215, 28, "s-f-bad")
            s.add(f'<path d="M{cx + 38},{203} L{cx + 62},{227} M{cx + 62},{203} L{cx + 38},{227}" class="s-x"/>')
        T(s, cx, 340, t, 32, "s-txt", "m", True)
        for j, l in enumerate(ls):
            T(s, cx, 400 + j * 44, l, 26, "s-txt2", "m")
    s.add("</g>")
    s.save("ex_safety2.svg")


def ex_devices():
    s = S("ed", 1600, 600, "設備與位址：上位機（產線主控電腦）送命令給 Control；Control 192.168.10.1；上Grab 192.168.10.21 取 CCD01–37；"
                          "下Grab 192.168.10.22 取 CCD38–55；5945 相機交換機；上ip 192.168.3.1 上排檢測；下ip 192.168.17.1 下排檢測。")
    data = [("上位機", "pc", "acc", "產線主控電腦", "送命令給 Control"),
            ("Control", "pc", "acc", "唯一操作畫面", "192.168.10.1"),
            ("上Grab", "server", "upper", "CCD01–37 取像", "192.168.10.21"),
            ("下Grab", "server", "lower", "CCD38–55 取像", "192.168.10.22"),
            ("5945", "switch", "info", "相機交換機", "相機插右區任一孔"),
            ("上ip", "spark", "upper", "上排檢測", "192.168.3.1"),
            ("下ip", "spark", "lower", "下排檢測", "192.168.17.1")]
    for i, (n, ic, tone, role, ip) in enumerate(data):
        r, c = divmod(i, 4)
        x = 40 + c * 392 + (196 if r else 0)
        y = 20 + r * 300
        s.rect(x, y, 370, 270, f"s-s-{tone}", 16)
        ICONS[ic](s, x + 70, y + 70, tone, 1.3)
        T(s, x + 130, y + 84, n, 34, "s-txt", b=True)
        T(s, x + 30, y + 170, role, 28, "s-txt")
        T(s, x + 30, y + 225, ip, 26, "s-txt", b=True, mono=True)
    s.save("ex_devices.svg")


def ex_nav():
    # 本圖在操作手冊；裝機設定、相機工作台、系統設定 2026-12-08 移到維修保養手冊 → 標「維修手冊第 N 章」、連到另一本
    r = {k: ch_ref(k) for k in ("sec-issue", "sec-setup", "sec-tools", "sec-autotune", "sub-review", "sub-defectsort", "sec-status")}
    s = S("en", 1600, 720, f"左側選單：主控台（每天生產，{r['sec-issue']}）、裝機設定（新機台、換相機，{r['sec-setup']}）、相機工作台（單台架設，{r['sec-tools']}）、"
                          f"自動調整（換型號，{r['sec-autotune']}）、檢測複判（有疑問時重測，{r['sub-review']}）、缺陷分類（標 T / P，{r['sub-defectsort']}）、"
                          f"系統設定（狀態、重啟、診斷包，{r['sec-status']}）、操作手冊。")
    items = [("主控台", "每天生產：看燈號、異常卡", "sec-issue"), ("裝機設定", "新機台・換相機・換主機（維修）", "sec-setup"),
             ("相機工作台", "單台相機架設（維修）", "sec-tools"), ("自動調整", "線上換型號", "sec-autotune"),
             ("檢測複判", "有疑問時重測", "sub-review"), ("缺陷分類", "小圖標 T / P", "sub-defectsort"),
             ("系統設定", "狀態・重啟・診斷包（維修）", "sec-status"), ("操作手冊", "開啟本手冊", "")]
    items = [(n, d, r[k].replace("第 ", "").replace(" 章", "") if k else "", href_ref(k) if k else "") for n, d, k in items]
    s.rect(40, 20, 400, 680, "s-f-ink2", 16)
    for i, (n, d, ch, href) in enumerate(items):
        y = 40 + i * 82
        hot = i == 0
        s.rect(56, y, 368, 66, "s-f-card" if hot else "s-f-ink2", 10)
        s.rect(76, y + 21, 24, 24, "s-f-acc" if hot else "s-f-card", 5)
        T(s, 118, y + 44, n, 30, "s-t-acc" if hot else "s-on", b=True)
        s.line(440, y + 33, 520, y + 33, "s-hair")
        T(s, 540, y + 44, d, 28, "s-txt")
        if ch:
            other = href.startswith("@")      # 另一本手冊：較寬的鈕、橘框
            s.add(f'<a href="{href}">')
            w = 300 if other else 180
            s.rect(1560 - w, y + 6, w, 54, "s-s-warn" if other else "s-s-acc", 27)
            T(s, 1560 - w / 2, y + 43, (ch.replace("維修手冊", "維修手冊 ") if other else f"第 {ch}") + " 章 →", 26, "s-txt", "m", True)
            s.add("</a>")
    s.save("ex_nav.svg")


def ex_lamps():
    s = S("el", 1600, 560, "開好了沒：主控台右上 IP、Grab、上位機三個燈全綠，機台狀況燈列沒有紅燈，而且沒有 P01 / P09 異常卡 → 上位機問「就緒？」回 OK，可以送料。"
                          f"有燈是紅的 → 看第 {ch_of('sec-offline')} 章主機離線。")
    s.rect(40, 60, 900, 300, "s-f-ink2", 20)
    for i, t in enumerate(["IP", "Grab", "上位機"]):
        cx = 170 + i * 230
        lamp(s, cx, 170, 44, "ok")
        T(s, cx, 290, t, 34, "s-on", "m", True)
        T(s, cx, 332, ["ip 檢測主機", "取像主機", "產線主控電腦"][i], 20, "s-on", "m")
    s.rect(730, 100, 190, 130, "s-f-card", 14)
    T(s, 825, 148, "燈列沒紅燈", 24, "s-txt", "m", True)
    T(s, 825, 196, "沒 P01 / P09", 24, "s-txt", "m", True)
    arrow(s, 950, 210, 1030, 210, "ok", 7)
    s.rect(1040, 60, 520, 300, "s-s-ok", 20)
    ok_mark(s, 1120, 150, 36)
    T(s, 1180, 166, "可以送料", 44, "s-txt", b=True)
    T(s, 1080, 250, "三燈綠＋燈列＋卡片", 32, "s-txt", b=True)
    T(s, 1080, 300, "上位機問「就緒？」回 OK", 26, "s-txt2")
    s.rect(40, 420, 1520, 100, "s-s-bad", 16)
    lamp(s, 100, 470, 18, "bad")
    T(s, 140, 482, f"有紅燈 → 第 {ch_of('sec-offline')} 章「主機離線」", 32, "s-txt", b=True)
    s.save("ex_lamps.svg")


def ex_cmds():
    s = S("ec", 1600, 700, "上位機（產線主控電腦）送給 Control 的四種命令：問「就緒？」確認全部連線，回 OK 代表可送料；送配方、相機預熱，回 OK 代表 55 台都開好；"
                          "開始取像，55 台同時拍，每台 63 張；要結果，取回這一片的缺陷數與待確認 CCD。待確認不等於 PASS。命令的程式名稱在維修保養手冊。")
    T(s, 250, 40, "上位機送", 26, "s-txt2", "m", True)
    T(s, 800, 40, "Control 做", 26, "s-txt2", "m", True)
    T(s, 1340, 40, "回 OK 代表", 26, "s-txt2", "m", True)
    rows = [("問「就緒？」", "查全部連線", "可以送料"), ("送配方", "送配方・相機預熱", "55 台都開好"),
            ("開始取像", "55 台取像（63 張）", "取像開始"), ("要結果", "取回這一片結果", "缺陷數＋待確認")]
    for i, (c, d, r) in enumerate(rows):
        y = 70 + i * 120
        N(s, 30, y + 50, i + 1, "acc", 22, 26)
        s.rect(60, y, 400, 100, "s-f-acc", 50)
        T(s, 260, y + 62, c, 32, "s-on", "m", True)
        arrow(s, 466, y + 50, 534, y + 50, "ink", 5)
        s.rect(540, y, 520, 100, "s-box", 16)
        T(s, 800, y + 62, d, 30, "s-txt", "m", True)
        arrow(s, 1066, y + 50, 1134, y + 50, "ok", 5)
        s.rect(1140, y, 420, 100, "s-s-ok", 16)
        T(s, 1350, y + 62, r, 30, "s-txt", "m", True)
    s.rect(60, 580, 1500, 96, "s-s-warn", 16)
    s.warn_icon(110, 628, 1.0)
    T(s, 150, 640, "「待確認」≠ PASS：不確定的片不會回成 0 缺陷", 32, "s-txt", b=True)
    s.save("ex_cmds.svg")


def ex_issue_steps():
    s = S("ei", 1600, 700, "異常卡處理步驟：1 點左邊的異常卡；2 看發生什麼、這片會怎樣；3 照 1-2-3 做，重新啟動、降級運轉這類按鈕先通知維修工程師；"
                          "4 看即時紀錄，自動恢復時卡片自己消失；5 按「我已處理，關閉這張」。代碼顏色：藍 = 系統已自動處理、黃 = 操作員照卡片做、黃代碼加紅框（寫「需要工程師」）= 找維修工程師。")
    steps = [("點左邊的", "異常卡"), ("看發生什麼", "這片會怎樣"), ("照 1-2-3 做", "重啟類先問維修"),
             ("看即時紀錄", "自動恢復會消失"), ("按「我已處理」", "關閉這張")]
    W = 286
    for i, (t, sub) in enumerate(steps):
        x = 40 + i * 306
        s.rect(x, 20, W, 380, "s-box", 16)
        N(s, x + W / 2, 20, i + 1, "acc", 28, 30)
        cx = x + W / 2
        if i == 0:
            s.rect(cx - 110, 100, 220, 70, "s-box2", 12)
            s.rect(cx - 96, 116, 70, 38, "s-f-warn", 6)
            T(s, cx - 61, 144, "P01", 24, "s-on", "m", True, mono=True)
            T(s, cx + 30, 146, "離線", 26, "s-txt", "m", True)
            cursor(s, cx + 60, 140, 1.2)
        elif i == 1:
            s.rect(cx - 90, 90, 180, 130, "s-box2", 10)
            s.rect(cx - 90, 90, 12, 130, "s-f-warn", 4)
            for j in range(3):
                s.rect(cx - 64, 112 + j * 34, 130 - j * 30, 12, "s-bar", 4)
        elif i == 2:
            for j in range(3):
                N(s, cx - 60 + j * 60, 150, j + 1, "warn", 24, 28)
        elif i == 3:
            for j in range(4):
                s.circ(cx - 80, 108 + j * 34, 7, "s-f-info")
                s.rect(cx - 62, 102 + j * 34, 140, 12, "s-bar", 4)
        else:
            btn(s, cx - 120, 120, 240, 70, "我已處理", "ok", 28)
        T(s, cx, 290, t, 30, "s-txt", "m", True)
        T(s, cx, 340, sub, 24, "s-txt2", "m")
        if i < 4:
            arrow(s, x + W + 2, 210, x + 304, 210, "ink", 3)
    chips = [("P05", "auto", "acc", "藍：系統已自動處理"), ("P02", "op", "warn", "黃：照卡片做"), ("P07", "eng", "bad", "紅框：需要工程師")]
    for i, (code, _, tone, t) in enumerate(chips):
        x = 40 + i * 515
        s.rect(x, 460, 495, 110, f"s-s-{tone}", 16)
        s.rect(x + 24, 487, 96, 56, "s-f-warn" if tone == "bad" else f"s-f-{tone}", 10)
        if tone == "bad":
            s.rect(x + 18, 481, 108, 68, "s-k-bad", 13)
        T(s, x + 72, 525, code, 28, "s-on", "m", True, mono=True)
        T(s, x + 140, 526, t, 28, "s-txt", b=True)
    tip(s, 40, 600, 1520, ["右上「代碼」打 P04 → 直接跳到故障排除表"], "info", 28, 84)
    s.save("ex_issue_steps.svg")


def ex_tune_state():
    s = S("et", 1600, 720, "自動調整結果狀態：可用 → 直接套用；重調 → 下一片自動再調（第 n/3 次）；要人看 → 檢查修正，門檻拉到 20 顆以下；"
                          "略過 → 查光源、對焦、鏡頭後重調這台；沒結果 → ip 恢復後按「重調未完成的 N 台」。找不到 Mark（T07）：先調亮度、換一段或手動框選、或這台不對位。")
    rows = [("可用", "ok", "直接套用"), ("重調", "info", "下一片自動再調（n/3）"), ("要人看", "warn", "檢查修正：門檻 ≤ 20 顆"),
            ("略過", "bad", "查光源・對焦・鏡頭 → 重調這台"), ("沒結果", "ink2", "ip 恢復後「重調未完成的 N 台」")]
    for i, (t, tone, act) in enumerate(rows):
        y = 20 + i * 108
        if tone == "ink2":
            s.rect(40, y, 260, 88, "s-box2", 44)
            T(s, 170, y + 56, t, 32, "s-txt2", "m", True)
        else:
            s.rect(40, y, 260, 88, f"s-s-{tone}", 44)
            T(s, 170, y + 56, t, 32, f"s-t-{tone}" if tone != "warn" else "s-txt", "m", True)
        arrow(s, 310, y + 44, 380, y + 44, "ink", 5)
        T(s, 400, y + 56, act, 32, "s-txt", b=(i == 2))
    s.rect(40, 580, 1520, 120, "s-box", 16)
    T(s, 70, 630, "找不到對位 Mark（T07）三選一", 28, "s-txt", b=True)
    for j, t in enumerate(["先調亮度", "換一段 / 手動框選", "這台不對位"]):
        x = 560 + j * 330
        N(s, x, 640, j + 1, "acc", 20, 24)
        T(s, x + 30, 650, t, 26, "s-txt")
    s.save("ex_tune_state.svg")


def ex_tune_fix():
    s = S("ef", 1600, 640, "檢查修正：1 在總覽點黃色台號（要人看 / 重調）；2 拉門檻看即時檢出數，降到 20 顆以下；"
                          "3 必要時改晶片框、重選對位 Mark；4 修不好的台按「略過」並回報維修工程師。")
    W = 350
    xs = [40, 430, 820, 1210]
    heads = ["點黃色台號", "拉門檻", "改框 / 重選 Mark", "修不好就略過"]
    for i, x in enumerate(xs):
        s.rect(x, 20, W, 500, "s-box" if i < 3 else "s-s-warn", 16)
        N(s, x + 40, 60, i + 1, "acc", 24, 28)
        T(s, x + W / 2, 440, heads[i], 32, "s-txt", "m", True)
        if i < 3:
            arrow(s, x + W + 4, 270, xs[i + 1] - 6, 270, "ink", 5)
    x = xs[0]
    for r in range(3):
        for c in range(4):
            tone = "warn" if (r, c) == (1, 2) else "ok"
            s.rect(x + 50 + c * 64, 140 + r * 64, 54, 54, f"s-s-{tone}" if tone == "ok" else "s-f-warn", 8)
    cursor(s, x + 210, 230, 1.2)
    x = xs[1]
    s.rect(x + 40, 250, 270, 12, "s-bar", 6)
    s.rect(x + 40, 250, 150, 12, "s-f-acc", 6)
    s.circ(x + 190, 256, 22, "s-f-acc")
    T(s, x + W / 2, 180, "18 顆", 44, "s-t-ok", "m", True)
    T(s, x + W / 2, 340, "目標 ≤ 20 顆", 26, "s-txt2", "m")
    x = xs[2]
    s.rect(x + 50, 130, 250, 220, "s-box2", 8)
    s.rect(x + 80, 160, 190, 130, "s-k-acc", 4)
    s.rect(x + 200, 290, 50, 40, "s-k-warn", 4)
    T(s, x + 225, 318, "Mark", 18, "s-t-warn", "m", True)
    x = xs[3]
    btn_ghost(s, x + 75, 170, 200, 70, "略過", "warn", 30)
    T(s, x + W / 2, 330, "並回報維修工程師", 26, "s-txt2", "m")
    s.save("ex_tune_fix.svg")


def ex_setup_colors():
    s = S("ec2", 1600, 700, "裝機設定顏色：① 相機格子 綠 = 在線且名稱 IP 相符、青 = 已綁定還沒掃描、灰 = 沒掃到查電源與網路線（S12）、"
                          "紅 = 名稱或 IP 衝突（S04）、暗底 = 還沒綁。② ip 負載 綠 < 85%、黃 ≥ 85%、紅 > 100% 會延遲出資料（S06）；套用分配後要重啟 Grab（S08）。")
    T(s, 40, 50, "① 相機格子", 34, "s-txt", b=True)
    rows = [("s-s-ok", "在線、相符", ""), ("s-s-info", "還沒掃", "按「掃描相機」"), ("s-f-line", "沒掃到", "查電源、網路線 S12"),
            ("s-s-bad", "衝突", "名稱 / IP 撞到 S04"), ("s-f-ink2", "還沒綁", "")]
    for i, (cls, t, sub) in enumerate(rows):
        y = 80 + i * 108
        s.rect(40, y, 90, 90, cls, 12)
        T(s, 85, y + 56, f"{i + 1:02d}" if i < 4 else "", 26, "s-txt", "m", True, mono=True)
        T(s, 160, y + 46, t, 32, "s-txt", b=True)
        if sub:
            T(s, 160, y + 84, sub, 24, "s-txt2")
    x0 = 860
    T(s, x0, 50, "② ip 負載", 34, "s-txt", b=True)
    s.rect(x0, 120, 500, 60, "s-f-ok", 0)
    s.rect(x0 + 500, 120, 100, 60, "s-f-warn", 0)
    s.rect(x0 + 600, 120, 100, 60, "s-f-bad", 0)
    T(s, x0 + 500, 220, "85%", 26, "s-txt", "m", True)
    T(s, x0 + 600, 220, "100%", 26, "s-txt", "m", True)
    T(s, x0 + 250, 162, "正常", 28, "s-on", "m", True)
    T(s, x0 + 550, 162, "偏高", 24, "s-on", "m", True)
    T(s, x0 + 650, 162, "超過", 24, "s-on", "m", True)
    s.rect(x0, 280, 700, 110, "s-s-bad", 16)
    T(s, x0 + 30, 330, "紅 > 100%（S06）", 30, "s-txt", b=True)
    T(s, x0 + 30, 372, "依負載自動平衡，或降級 / 加 ip", 24, "s-txt2")
    s.rect(x0, 420, 700, 130, "s-s-warn", 16)
    s.warn_icon(x0 + 50, 482, 1.0)
    T(s, x0 + 90, 474, "按「套用分配」後", 30, "s-txt", b=True)
    T(s, x0 + 90, 518, "要重新啟動 Grab 才生效（S08）", 26, "s-txt2")
    s.save("ex_setup_colors.svg")


def ex_degrade_kinds():
    s = S("eg", 1600, 680, "三種降級：A 停用相機，缺的台列入未檢 CCD；B 改用一台 Grab 取兩排；C 改由一台 ip 算，變慢但不漏檢。"
                          "規則：先經班長或維修工程師同意；先按「檢查」，全部打勾才能「確認切換」；只在兩片之間切；修好後按「恢復正常配置」，不會自動切回。")
    data = [("A", "停用相機", ["缺的台列入", "「未檢 CCD」"]), ("B", "改用一台 Grab", ["活著的 Grab", "取兩排"]),
            ("C", "改由一台 ip 算", ["變慢", "但不漏檢"])]
    for i, (k_, t, ls) in enumerate(data):
        x = 40 + i * 515
        s.rect(x, 20, 495, 390, "s-s-warn", 18)
        N(s, x + 50, 70, k_, "warn", 30, 34)
        cx = x + 247
        if i == 0:
            ic_cam(s, cx, 150, "upper", 2.6)
            bad_mark(s, cx + 50, 190, 22)
        elif i == 1:
            ic_server(s, cx - 60, 150, "upper", 1.4)
            ic_server(s, cx + 60, 150, "lower", 1.4)
            bad_mark(s, cx + 90, 185, 20)
        else:
            ic_spark(s, cx - 60, 150, "upper", 1.4)
            ic_spark(s, cx + 60, 150, "lower", 1.4)
            bad_mark(s, cx + 90, 185, 20)
        T(s, cx, 280, t, 32, "s-txt", "m", True)
        for j, l in enumerate(ls):
            T(s, cx, 330 + j * 38, l, 26, "s-txt2", "m")
    flow = [("檢查", "acc", True), ("全部 ✓", "ok", False), ("確認切換", "acc", True), ("修好後", "ink2", False), ("恢復正常配置", "ok", True)]
    x = 40
    for i, (t, tone, solid) in enumerate(flow):
        w = len(t) * 30 + 70
        if tone == "ink2":
            T(s, x + w / 2, 530, t, 28, "s-txt2", "m", True)
        elif solid:
            btn(s, x, 490, w, 64, t, tone, 28)
        else:
            btn_ghost(s, x, 490, w, 64, t, tone, 28)
        x += w
        if i < 4:
            arrow(s, x + 8, 522, x + 56, 522, "ink", 3)
            x += 64
    T(s, 40, 640, "先經班長或維修工程師同意；只在兩片之間切；不會自動切回", 28, "s-t-warn", b=True)
    s.save("ex_degrade_kinds.svg")


def ex_status_btns():
    s = S("eb", 1600, 420, "系統狀態按鈕：重新啟動 / 停止 / 啟動（停止中不取像也不檢測，做完記得按啟動）；看 log 紀錄（最近 300 行）；"
                          "收集診斷包（全部主機的 log 與設定打包）；一鍵健檢（相機、取像、交換機、RDMA、GPU 全部檢查）。")
    data = [("重新啟動", "acc", ["停止中不取像", "做完按「啟動」"]), ("看紀錄 log", "info", ["最近 300 行", "查原因用"]),
            ("收集診斷包", "warn", ["全部主機打包", "給軟體工程師查"]), ("一鍵健檢", "ok", ["相機・交換機", "粗線直連・GPU"])]
    for i, (t, tone, ls) in enumerate(data):
        x = 40 + i * 390
        s.rect(x, 20, 370, 380, "s-box", 18)
        btn(s, x + 45, 70, 280, 84, t, tone, 34)
        cursor(s, x + 290, 125, 1.1)
        for j, l in enumerate(ls):
            T(s, x + 185, 260 + j * 52, l, 30, "s-txt", "m", j == 0)
    s.save("ex_status_btns.svg")


def ex_tools_notes():
    s = S("eo", 1600, 560, "注意事項：檢測複判只用來重測看結果，操作員不要按「儲存配方」（會改到生產配方），要改配方請通知維修工程師，換型號用自動調整；"
                          "缺陷分類標 T（真缺陷）/ P（微粒）即時存檔；相機工作台照 1 綁定、2 取像、3 對位、4 調參、5 套用的順序做。")
    s.rect(40, 20, 740, 250, "s-s-warn", 18)
    T(s, 80, 80, "檢測複判", 34, "s-txt", b=True)
    T(s, 80, 140, "不要按「儲存配方」", 30, "s-txt", b=True)
    T(s, 80, 196, "要改配方 → 通知維修工程師", 28, "s-txt2")
    T(s, 80, 240, "換型號 → 用自動調整", 28, "s-txt2")
    s.rect(820, 20, 740, 250, "s-s-ok", 18)
    T(s, 860, 80, "缺陷分類", 34, "s-txt", b=True)
    for j, (k_, t) in enumerate([("T", "真缺陷"), ("P", "微粒")]):
        x = 860 + j * 280
        s.rect(x, 116, 64, 64, "s-f-acc", 10)
        T(s, x + 32, 160, k_, 34, "s-on", "m", True, mono=True)
        T(s, x + 80, 160, t, 30, "s-txt")
    T(s, 860, 236, "每標一張即時存檔", 28, "s-txt2")
    s.rect(40, 310, 1520, 230, "s-box", 18)
    T(s, 80, 370, "相機工作台：照順序做", 34, "s-txt", b=True)
    for j, t in enumerate(["綁定", "取像", "對位", "調參", "套用"]):
        x = 80 + j * 300
        s.rect(x, 410, 240, 90, "s-s-acc", 45)
        N(s, x + 46, 455, j + 1, "acc", 24, 28)
        T(s, x + 140, 466, t, 32, "s-txt", "m", True)
        if j < 4:
            arrow(s, x + 246, 455, x + 296, 455, "ink", 3)
    s.save("ex_tools_notes.svg")


ALL = [net_all, net_ctrl, net_cam, net_rdma,
       assist_open, assist_panel, assist_ask, assist_fix, assist_stop,
       nc_layers, nc_colors, nc_result,
       wire_three, wire_swap, wire_port, wire_newcam, wire_paths,
       dr_where, dr_spark03, dr_both, machine_top,
       ex_safety2, ex_devices, ex_nav, ex_lamps, ex_cmds, ex_issue_steps, ex_tune_state, ex_tune_fix,
       ex_setup_colors, ex_degrade_kinds, ex_status_btns, ex_tools_notes]

if __name__ == "__main__":
    for f in ALL:
        f()
    import gen_svg_hw   # 「認識機器背面」實體外觀線稿（依官方文件重畫）
    n_hw = gen_svg_hw.main()
    import gen_svg_health   # 機台狀況燈列、監控資料流、光模組、更新部署（2026-12-08）
    n_hl = gen_svg_health.main()
    import gen_svg_cams   # 相機名稱對照、KVM 切換、RustDesk（2026-12-08）
    n_cm = gen_svg_cams.main()
    print(f"ok：{len(ALL) + n_hw + n_hl + n_cm} 張")
