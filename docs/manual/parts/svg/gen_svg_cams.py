#!/usr/bin/env python3
"""相機名稱對照與現場操作台（2026-12-08）用的圖解 SVG。

  cam_front    上排 37 台正視圖：一鍵取像名稱（M1_6…M6_1、C1）↔ 全線位置 #1–37 ↔ CCD01–37
  cam_find     「這支相機是哪一台？」：在相機上看名稱 → 查表 → Grab 自動對到 CCD 槽位
  kvm_ports    ATEN CS784H 正面 / 背面：埠 1 Control、埠 2 上Grab、埠 3 下Grab；切換熱鍵
  kvm_remote   一組螢幕鍵盤：KVM 切三台；IP 機（spark）從上下Grab 桌面用 RustDesk 連

資料：shared/camera_layout.json（tools/cam_names/gen_layout.py 產生）。
CS784H 外觀依 ATEN CS782H/CS784H 快速安裝卡（正面 / 背面接頭與熱鍵）重畫成線稿，不嵌原廠圖。
畫法與 gen_svg_ops.py 相同（1600 寬、顏色只用 s-* class、每張 aria-label）。
用法：python -I -X utf8 docs/manual/parts/svg/gen_svg_cams.py（gen_svg_ops.py 也會一起跑）
"""
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from gen_svg_ops import S, T, TL, N, lamp, tip, ic_pc, ic_server, ic_spark, arrow, arrow_p, kbd  # noqa: E402

LAYOUT = os.path.join(HERE, "..", "..", "..", "..", "shared", "camera_layout.json")


def layout():
    with open(LAYOUT, encoding="utf-8") as f:
        return json.load(f)


def groups(cams):
    out, cur = [], None
    for c in cams:
        if not cur or cur[0] != c["module"]:
            cur = (c["module"], [])
            out.append(cur)
        cur[1].append(c)
    return out


# ════════════════════════════════════════════════════════════════════
def cam_front():
    # 2026-12-08 審稿：圖內字 ≥ 22 px（本圖在頁面約縮放 1.1 → 字用 24 起）；「方向待核對、序號不符」只放維修手冊（sub-setup-1-table）
    d = layout()
    cams = d["cameras"]
    s = S("cf", 1600, 660, "上排 37 台相機正視圖（站在機台正面看）：由左到右 M1、M2、M3 各 6 台，中間 C1 一台，再 M4、M5、M6 各 6 台。"
                          "模組內由左到右是 _6 到 _1。全線位置 1 到 37 就是 CCD01 到 CCD37；"
                          "例：M4_6 = 位置 20 = CCD20，M4_1 = CCD25。綠框是已接好的相機。")
    T(s, 40, 52, "上排 37 台：名稱 ↔ 位置 ↔ CCD（正視圖，站在機台正面看）", 32, "s-txt", b=True)
    cw, step, gap, x = 34, 38, 12, 84
    y0 = 150
    for gi, (mod, cs) in enumerate(groups(cams)):
        center = mod == "C1"
        done = any("site" in c for c in cs)
        tone = "acc" if center else "upper"
        w = len(cs) * step - (step - cw)
        s.rect(x - 6, y0 - 58, w + 12, 300, "s-s-ok" if done else ("s-s-acc" if center else "s-box2"), 12)
        T(s, x + w / 2, y0 - 18, mod, 30, "s-t-acc" if center else "s-txt", "m", True)
        for i, c in enumerate(cs):
            cx = x + i * step
            s.rect(cx, y0, cw, 64, f"s-f-{tone}", 5)
            s.circ(cx + cw / 2, y0 + 78, 8, "s-f-ink2")             # 鏡頭（朝下看玻璃）
            T(s, cx + cw / 2, y0 + 42, "C1" if center else "_" + c["name"].split("_")[1], 23, "s-on", "m", True)
            T(s, cx + cw / 2, y0 + 130, str(c["pos"]), 24, "s-txt", "m", True, mono=True)
            T(s, cx + cw / 2, y0 + 166, f'{c["pos"]:02d}', 24, "s-t-acc", "m", mono=True)
        if done:
            T(s, x + w / 2, y0 + 218, "已接好", 26, "s-t-ok", "m", True)
        x += w + gap
    T(s, 22, y0 + 130, "位置", 24, "s-txt2", b=True)
    T(s, 22, y0 + 166, "CCD", 24, "s-t-acc", b=True)
    # 玻璃與左右半
    s.rect(84, 410, 1470, 40, "s-box2", 6)
    T(s, 819, 439, "玻璃（相機在玻璃上方往下拍）", 24, "s-ghosttxt", "m")
    T(s, 84, 490, "← 左半 #1–18", 24, "s-txt2")
    T(s, 1554, 490, "右半 #20–37 →", 24, "s-txt2", "e")
    T(s, 819, 490, "中心 #19 = C1", 24, "s-t-acc", "m", True)
    # 例子
    s.rect(40, 516, 1520, 130, "s-s-upper", 16)
    T(s, 70, 562, "讀法：模組 M4、序號 _6 →「M4_6」", 28, "s-txt", b=True)
    TL(s, 70, 612, ["M4_6 = 位置 20 = CCD20"], 28, "s-txt")
    TL(s, 820, 612, ["M4_1 = 位置 25 = CCD25"], 28, "s-txt")
    s.save("cam_front.svg")


# ════════════════════════════════════════════════════════════════════
def cam_find():
    s = S("cn", 1600, 560, "相機的名字從哪來、怎麼對到 CCD：一鍵取像把「模組_序號」（例 M4_6）寫進相機；"
                          "Grab 開機讀相機名稱，查 cam_map.json 的名稱對照，得到 CCD20；Control 相機頁的「綁定方式」顯示「名稱對照」。")
    T(s, 40, 52, "相機名字 → CCD 槽位：Grab 自動對，不用手動改相機", 30, "s-txt", b=True)
    steps = [("upper", "1", "相機裡的名字", ["一鍵取像寫進相機", "例：M4_6"], "cam"),
             ("info", "2", "Grab 開機讀名字", ["名字是 CCDnn → 直接用", "不是 → 查對照表"], "server"),
             ("acc", "3", "cam_map.json 對照", ['"user_id": "M4_6"', '"cam_id": 20 → CCD20'], "file"),
             ("ok", "4", "Control 相機頁", ["CCD20 有影像", "綁定方式：名稱對照"], "pc")]
    for i, (tone, n, title, ls, ic) in enumerate(steps):
        x = 40 + i * 390
        s.rect(x, 100, 350, 300, f"s-s-{tone}", 18)
        N(s, x + 44, 148, n, tone)
        T(s, x + 82, 158, title, 28, "s-txt", b=True)
        if ic == "server":
            ic_server(s, x + 175, 240, tone, 1.1)
        elif ic == "pc":
            ic_pc(s, x + 175, 240, tone, 1.1)
        elif ic == "cam":
            s.rect(x + 145, 206, 60, 66, "s-f-upper", 6)
            s.circ(x + 175, 286, 12, "s-f-ink2")
            T(s, x + 175, 246, "M4_6", 18, "s-on", "m", True)
        else:
            s.rect(x + 140, 200, 70, 84, "s-box", 6)
            for k in range(4):
                s.rect(x + 152, 216 + k * 16, 46 - (k % 2) * 14, 6, "s-f-acc", 2)
        TL(s, x + 175, 330, ls, 23, "s-txt", "m", lh=34, mono=(ic == "file"))
        if i < 3:
            arrow(s, x + 352, 250, x + 388, 250, "ink", 4)
    tip(s, 40, 430, 1520, ["換相機：用一鍵取像把新相機寫成同一個名字（例 M4_6）就好，cam_map.json 不用改",
                           "新增一個模組：維修工程師用 tools/cam_names/gen_cam_map.py 產生新的 cam_map.json"], "info", 24, 100)
    s.save("cam_find.svg")


# ════════════════════════════════════════════════════════════════════
PORT_USE = {1: ("Control", "acc", "主控台"), 2: ("上Grab", "upper", "取像・上排"), 3: ("下Grab", "lower", "取像・下排"),
            4: ("未用", "line", "預留")}


def kvm_ports():
    s = S("kv", 1600, 900, "ATEN CS784H 四埠 HDMI KVM 切換器。正面：遙控切換孔、音源、鍵盤、滑鼠、兩個 USB、四個埠按鈕與燈。"
                          "背面：電源、HDMI 輸出接螢幕、四組 USB-B 加 HDMI 輸入。埠 1 Control、埠 2 上Grab、埠 3 下Grab、埠 4 未用。"
                          "熱鍵：Scroll Lock 按兩下，再按埠號和 Enter。")
    T(s, 40, 52, "一組螢幕鍵盤切三台：ATEN CS784H", 30, "s-txt", b=True)
    # 正面
    T(s, 40, 112, "正面", 26, "s-txt2", b=True)
    s.rect(40, 126, 1000, 150, "s-chassis", 16)
    parts = [(90, "遙控切換"), (190, "音源"), (300, "鍵盤"), (410, "滑鼠"), (520, "USB"), (610, "USB")]
    for px, lb in parts:
        if lb in ("遙控切換", "音源"):
            s.circ(px, 186, 14, "s-hole")
        else:
            s.rect(px - 26, 174, 52, 24, "s-hole", 3)
        T(s, px, 250, lb, 19, "s-ondark", "m")
    for p in range(1, 5):
        bx = 690 + (p - 1) * 86
        name, tone, _ = PORT_USE[p]
        s.circ(bx + 30, 152, 7, f"s-f-{'ok' if p == 1 else 'line'}")
        s.rect(bx, 168, 60, 48, "s-metal", 10)
        T(s, bx + 30, 202, str(p), 26, "s-txt", "m", True)
        T(s, bx + 30, 250, name, 19, "s-ondark", "m", True)
    TL(s, 1070, 170, ["按正面 1–4 按鈕 = 切到那一台", "按鈕上方燈亮 = 目前在看這台",
                      "（滑鼠滾輪切換：出廠關閉，不用）"], 23, "s-txt", lh=36)
    # 背面
    T(s, 40, 330, "背面（每台電腦一組：USB-B ＋ HDMI 輸入）", 26, "s-txt2", b=True)
    s.rect(40, 344, 1520, 190, "s-chassis", 16)
    s.circ(96, 420, 16, "s-hole")
    T(s, 96, 500, "電源", 19, "s-ondark", "m")
    s.rect(160, 404, 76, 32, "s-hole", 4)
    T(s, 198, 480, "HDMI 輸出", 19, "s-ondark", "m", True)
    T(s, 198, 504, "→ 螢幕", 19, "s-ondark", "m")
    for p in range(1, 5):
        gx = 300 + (p - 1) * 310
        name, tone, host = PORT_USE[p]
        s.rect(gx, 360, 286, 158, "s-chassis2", 12)
        s.rect(gx + 30, 404, 40, 34, "s-hole", 4)
        s.rect(gx + 110, 404, 76, 32, "s-hole", 4)
        T(s, gx + 50, 470, "USB", 18, "s-ondark", "m")
        T(s, gx + 148, 470, "HDMI 入", 18, "s-ondark", "m")
        N(s, gx + 240, 420, p, tone if tone != "line" else "ink2", 24, 26)
        T(s, gx + 143, 506, f"{name}（{host}）", 20, "s-ondark", "m", True)
    # 熱鍵
    T(s, 40, 592, "鍵盤熱鍵切換（不用伸手按切換器）", 26, "s-txt", b=True)
    rows = [("切到第 n 台", ["Scroll Lock", "Scroll Lock", "n", "Enter"], "例：n = 2 → 上Grab"),
            ("切到下一台", ["Scroll Lock", "Scroll Lock", "Enter"], "1 → 2 → 3 → 4 → 1")]
    for i, (lb, keys, note) in enumerate(rows):
        y = 620 + i * 84
        T(s, 40, y + 44, lb, 24, "s-txt", b=True)
        kx = 230
        for k in keys:
            w = 30 + len(k) * 14
            kbd(s, kx, y + 10, k, 22, w)
            kx += w + 16
        T(s, kx + 10, y + 44, note, 22, "s-txt2")
    tip(s, 40, 790, 1520, ["Scroll Lock 是連按兩下；沒有 Scroll Lock 鍵 → 直接按切換器正面 1／2／3 按鈕",
                           "切到埠 4 是黑畫面＝沒接電腦，不是故障；看完切回 1（Control）"], "info", 22, 92)
    s.save("kvm_ports.svg")


def kvm_remote():
    s = S("kr", 1600, 680, "現場只有一組螢幕鍵盤，接在 KVM 切換器上：埠 1 Control（主控台）、埠 2 上Grab、埠 3 下Grab；看完切回埠 1。"
                          "上ip、下ip 沒有螢幕，維修工程師從上Grab 或下Grab 的桌面打開 RustDesk 遠端連過去。")
    T(s, 40, 52, "要操作哪台？切 KVM 切換器；ip 用 RustDesk（維修工程師用）", 30, "s-txt", b=True)
    # 螢幕鍵盤
    s.rect(40, 230, 190, 150, "s-box", 14)
    ic_pc(s, 135, 290, "ink2", 1.2)
    T(s, 135, 362, "螢幕＋鍵盤", 22, "s-txt", "m", True)
    s.rect(300, 250, 170, 110, "s-chassis", 12)
    T(s, 385, 300, "CS784H", 24, "s-ondark", "m", True)
    T(s, 385, 334, "KVM", 20, "s-ondark", "m")
    arrow(s, 232, 305, 296, 305, "ink", 4)
    hosts = [(1, "acc", "Control（主控台）", "平常停在這台", 120, "pc"),
             (2, "upper", "上Grab", "取像主機（上排）", 290, "server"),
             (3, "lower", "下Grab", "取像主機（下排）", 460, "server")]
    for p, tone, name, sub, y, ic in hosts:
        arrow_p(s, f"M472,305 C560,305 560,{y + 50} 640,{y + 50}", tone, 4)
        N(s, 560, (305 + y + 50) / 2, p, tone, 20, 22)
        s.rect(650, y, 400, 100, f"s-s-{tone}", 14)
        (ic_pc if ic == "pc" else ic_server)(s, 700, y + 50, tone, 0.8)
        T(s, 750, y + 44, name, 26, "s-txt", b=True)
        T(s, 750, y + 78, sub, 20, "s-txt2")
    # RustDesk
    s.rect(1180, 130, 396, 420, "s-ghost", 16)
    T(s, 1378, 172, "維修工程師用", 24, "s-t-warn", "m", True)
    for gy, sy, tone, sp, label in [(290, 230, "upper", "上ip", "上Grab 桌面"),
                                    (460, 430, "lower", "下ip", "下Grab 桌面")]:
        arrow_p(s, f"M1052,{gy + 50} C1120,{gy + 50} 1120,{sy + 50} 1190,{sy + 50}", tone, 4, dash=True)
        T(s, 1120, (gy + sy) / 2 + 8, "RustDesk", 20, f"s-t-{tone}", "m", True)
        s.rect(1196, sy, 364, 100, f"s-s-{tone}", 14)
        ic_spark(s, 1246, sy + 50, tone, 0.8)
        T(s, 1296, sy + 44, sp, 26, "s-txt", b=True)
        T(s, 1296, sy + 78, "沒有螢幕，從" + label + "連", 20, "s-txt2")
    tip(s, 40, 590, 1520, ["維修工程師用：RustDesk 是遠端桌面程式；在 Grab 桌面打開 RustDesk 連上ip／下ip。操作員平常不用"],
        "info", 22, 64)
    s.save("kvm_remote.svg")


ALL = [cam_front, cam_find, kvm_ports, kvm_remote]


def main():
    for f in ALL:
        f()
    return len(ALL)


if __name__ == "__main__":
    print(f"ok：{main()} 張")
