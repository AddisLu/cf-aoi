#!/usr/bin/env python3
"""
build_algo — 產生「演算法說明.html」（單檔、離線可用；版型與 CF-AOI_Manual.html 相同：16:9 頁面、目錄、搜尋、深淺色）

  python3 make_algo_assets.py        # 先從 L8A 測試影像產生小圖與量測數據（algo_assets/）
  python3 build_algo.py [輸出檔]     # 預設輸出到這個資料夾的 演算法說明.html

內容在 algo_template.html；圖由這支程式用 algo_assets/data.json（實測）畫成內嵌 SVG，真實影像以 base64 內嵌。
重用 build_manual.py 的頁面包裝 / 目錄 / 章節首頁，與 parts/*.css、manual.js、deck.js。

數字來源（不是這支程式量的，寫死在下面 EVAL）：2026-12-06 的評測紀錄
  - 現行 CUDA（blob-legacy 1e79fee）每張顆數、速度：上ip（spark-02）truth_eval / nsys 回報
  - 動態 ROI：下Grab（DownGrab）上的 CPU 原型（tools/eval/edge_dyn_proto.py）在 TGT_G 的結果；CUDA 版（aeefef8）已在上ip、下ip 實測，誤報與速度用實測值
"""
import base64
import html
import json
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import build_manual as bm   # noqa: E402

ASSETS = os.path.join(HERE, "algo_assets")
D = json.load(open(os.path.join(ASSETS, "data.json"), encoding="utf-8"))
FW, FH = 1600, 740

# ── 評測結果（2026-12-06；來源見檔頭）
EVAL = dict(
    floors=[8, 6, 5, 4],
    cuda_fp=[17.8, 40.3, 63.0, 83.3],          # 現行 CUDA 1e79fee，TGT_G 配方 ROI，全部台同一組參數，每張平均顆數
    dyn_fp=[0.6, 0.9, 1.1, 1.1],               # 動態 ROI CUDA aeefef8，spark-02 實測，同條件（35 張）；CPU 原型是 0.62 / 0.91 / 1.00 / 1.03
    ip08_cuda=[582, 751, 1330], ip08_dyn=[0, 1, 0],   # IP08 第 22 / 25 / 27 張，下限 4
    inject=[("圖樣最外 3 個週期", "3×3", 60.8, 97.4, 100.0), ("圖樣最外 3 個週期", "2×2", 49.7, 89.9, 93.9),
            ("dummy 欄", "3×3", 11.2, 96.6, 100.0), ("dummy 欄", "2×2", 4.4, 86.8, 93.9)],   # 固定 ROI＋對稱 / 動態 ROI / 圖樣中間
    speed_roi=(2.62, 2.62), k_prep=0.737, k_rowstat=0.628, tt=10.0,   # 952c594：動態 ROI ＋ 取樣相位否決（aeefef8 是 2.40–2.42；不找邊 2.28 ms）；kernel 兩個數字是 aeefef8 量的
)

# ── 適用版號與編修日期（格式見 docs/VERSIONS.md：V.<元件>.<年>.<月>.<當月第幾版>）
#    內容對到這兩個版號：演算法 = RowStat 最終版 e8dd824；之後與檢測結果、結果判定有關的改動見「版本紀錄」頁（sub-release）。
#    程式碼的版號跳了、這份還沒跟著改 → build 時會印警告（不擋）。
REL_IP = "V.IP.2026.12.02"
REL_CONTROL = "V.Control.2026.12.05"
EDIT_DATE = "2026-12-08"


def _check_release():
    repo = os.path.normpath(os.path.join(HERE, "..", ".."))
    for path, want in ((os.path.join(repo, "shared", "cfaoi_version.h"), REL_IP),
                       (os.path.join(repo, "control", "src", "AppVersion.cs"), REL_CONTROL)):
        try:
            src = open(path, encoding="utf-8").read()
        except OSError:
            continue
        found = re.findall(r'"(V\.(?:IP|Control)\.\d{4}\.\d{2}\.\d{2})"', src)
        if found and want not in found:
            print("警告：%s 的版號是 %s，這份文件標的是 %s → 確認內容後改 build_algo.py 的 REL_*" % (os.path.relpath(path, repo), "、".join(found), want))


RED, YEL, CYA, GRN, MAG ="#ff4d4d", "#ffd21f", "#27d3e6", "#4ade80", "#ff7ad9"


def esc(s):
    return html.escape(str(s), quote=True)


_img_cache = {}


def data_uri(name):
    if name not in _img_cache:
        raw = open(os.path.join(ASSETS, name), "rb").read()
        mime = "image/png" if name.endswith(".png") else "image/jpeg"
        _img_cache[name] = "data:%s;base64,%s" % (mime, base64.b64encode(raw).decode())
    return _img_cache[name]


def image(name, x, y, w, h, pix=True):
    st = ' style="image-rendering:pixelated"' if pix else ""
    return '<image href="%s" x="%.1f" y="%.1f" width="%.1f" height="%.1f" preserveAspectRatio="none"%s/>' % (data_uri(name), x, y, w, h, st)


def T(x, y, s, size=24, cls="s-txt", anchor="", bold=False, fill="", extra=""):
    a = {"m": " s-mid", "e": " s-end"}.get(anchor, "")
    return '<text x="%.1f" y="%.1f" class="%s%s%s" font-size="%d"%s%s>%s</text>' % (
        x, y, cls, a, " s-b" if bold else "", size, ' fill="%s"' % fill if fill else "", extra, esc(s))


def OT(x, y, s, size=22, fill=YEL, anchor=""):
    """疊在影像上的字：先畫黑色外框再畫字（淺色、深色主題都看得清楚）。"""
    a = {"m": ' text-anchor="middle"', "e": ' text-anchor="end"'}.get(anchor, "")
    return ('<text x="%.1f" y="%.1f" font-size="%d" font-weight="700"%s fill="%s" stroke="#000" stroke-width="5" paint-order="stroke" '
            'stroke-linejoin="round">%s</text>') % (x, y, size, a, fill, esc(s))


def rect(x, y, w, h, cls="s-box", rx=10, extra=""):
    return '<rect x="%.1f" y="%.1f" width="%.1f" height="%.1f" rx="%d" class="%s"%s/>' % (x, y, w, h, rx, cls, extra)


def line(x1, y1, x2, y2, cls="s-line", extra=""):
    return '<line x1="%.1f" y1="%.1f" x2="%.1f" y2="%.1f" class="%s"%s/>' % (x1, y1, x2, y2, cls, extra)


def cline(x1, y1, x2, y2, color, w=3, dash=""):
    return '<line x1="%.1f" y1="%.1f" x2="%.1f" y2="%.1f" stroke="%s" stroke-width="%s"%s/>' % (
        x1, y1, x2, y2, color, w, ' stroke-dasharray="%s"' % dash if dash else "")


def ring(x, y, r, color, w=3.5):
    return ('<circle cx="%.1f" cy="%.1f" r="%.1f" fill="none" stroke="#000" stroke-width="%.1f"/>'
            '<circle cx="%.1f" cy="%.1f" r="%.1f" fill="none" stroke="%s" stroke-width="%.1f"/>') % (x, y, r, w + 3, x, y, r, color, w)


def arrow(x1, y1, x2, y2, color="var(--ink2)", w=3):
    import math
    ang = math.atan2(y2 - y1, x2 - x1)
    L = 14
    p1 = (x2 - L * math.cos(ang - 0.42), y2 - L * math.sin(ang - 0.42))
    p2 = (x2 - L * math.cos(ang + 0.42), y2 - L * math.sin(ang + 0.42))
    return ('<line x1="%.1f" y1="%.1f" x2="%.1f" y2="%.1f" stroke="%s" stroke-width="%s"/>'
            '<path d="M%.1f,%.1f L%.1f,%.1f L%.1f,%.1f z" fill="%s"/>') % (x1, y1, x2, y2, color, w, x2, y2, p1[0], p1[1], p2[0], p2[1], color)


def svg(body, label, w=FW, h=FH):
    return '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 %d %d" class="s-fig" role="img" aria-label="%s">%s</svg>' % (w, h, esc(label), body)


class Chart:
    """簡單的折線 / 長條圖座標框。"""

    def __init__(self, x, y, w, h, xmin, xmax, ymin, ymax):
        self.x, self.y, self.w, self.h = x, y, w, h
        self.xmin, self.xmax, self.ymin, self.ymax = xmin, xmax, ymin, ymax

    def px(self, v):
        return self.x + (v - self.xmin) / (self.xmax - self.xmin) * self.w

    def py(self, v):
        return self.y + self.h - (v - self.ymin) / (self.ymax - self.ymin) * self.h

    def frame(self, xt, yt, xfmt="%g", yfmt="%g", xlabel="", ylabel="", size=20):
        o = [rect(self.x, self.y, self.w, self.h, "s-box2", 4)]
        for v in yt:
            o.append(line(self.x, self.py(v), self.x + self.w, self.py(v), "s-hair"))
            o.append(T(self.x - 10, self.py(v) + 7, yfmt % v, size, "s-txt2", "e"))
        for v in xt:
            o.append(line(self.px(v), self.y + self.h, self.px(v), self.y + self.h + 8, "s-thin"))
            o.append(T(self.px(v), self.y + self.h + 32, xfmt % v, size, "s-txt2", "m"))
        if xlabel:
            o.append(T(self.x + self.w / 2, self.y + self.h + 64, xlabel, size, "s-txt2", "m"))
        if ylabel:
            o.append(T(self.x, self.y - 14, ylabel, size, "s-txt2"))
        return "".join(o)

    def poly(self, pts, color, w=3.5, dash=""):
        d = " ".join("%.1f,%.1f" % (self.px(a), min(max(self.py(b), self.y), self.y + self.h)) for a, b in pts)
        return '<polyline points="%s" fill="none" stroke="%s" stroke-width="%s" stroke-linejoin="round"%s/>' % (
            d, color, w, ' stroke-dasharray="%s"' % dash if dash else "")

    def dots(self, pts, color, r=4):
        return "".join('<circle cx="%.1f" cy="%.1f" r="%s" fill="%s"/>' % (self.px(a), self.py(b), r, color) for a, b in pts)

    def hline(self, v, color, label="", dash="10 6", size=20, anchor="e"):
        o = '<line x1="%.1f" y1="%.1f" x2="%.1f" y2="%.1f" stroke="%s" stroke-width="2.5" stroke-dasharray="%s"/>' % (
            self.x, self.py(v), self.x + self.w, self.py(v), color, dash)
        if label:
            xx = self.x + self.w - 10 if anchor == "e" else self.x + 10
            o += '<text x="%.1f" y="%.1f" font-size="%d" font-weight="700" fill="%s"%s>%s</text>' % (
                xx, self.py(v) - 8, size, color, ' text-anchor="end"' if anchor == "e" else "", esc(label))
        return o


C = ["var(--acc)", "var(--upper)", "var(--warn)", "var(--ok)", "var(--lower)", "var(--bad)"]

# ══════════════════════════════════════════════════ 圖


def fig_pattern():
    c = D["crops"]["pattern_ip04_s22"]
    s = 4.0
    x0, y0 = 30, 70
    px, py = c["pitch_x"], c["pitch_y"]
    o = [image("pattern_ip04_s22.png", x0, y0, c["w"] * s, c["h"] * s)]
    ax, ay = x0 + 40 * s, y0 + c["h"] * s - 26
    o.append(cline(ax, ay, ax + px * s, ay, YEL, 5))
    o.append(cline(ax, ay - 14, ax, ay + 14, YEL, 5) + cline(ax + px * s, ay - 14, ax + px * s, ay + 14, YEL, 5))
    o.append(OT(ax + px * s / 2, ay - 18, "X 週期 %.2f px" % px, 26, YEL, "m"))
    bx, by = x0 + c["w"] * s - 60, y0 + 30 * s
    o.append(cline(bx, by, bx, by + py * s, CYA, 5))
    o.append(cline(bx - 14, by, bx + 14, by, CYA, 5) + cline(bx - 14, by + py * s, bx + 14, by + py * s, CYA, 5))
    o.append(OT(bx - 20, by + py * s / 2 + 8, "Y 週期 %.2f px" % py, 26, CYA, "e"))
    o.append(T(x0, 44, "真實影像（%s %s 第 %d 張，放大 4 倍）" % ("T550QVN10_TGT_G", c["ccd"], c["slice"]), 24, "s-txt2"))
    X = 1110
    facts = [("每張影像", "8160 × 5000 px", "8 bit 灰階"), ("每台相機一片", "約 31 張", "L8A 測試影像"),
             ("X 週期（沿相機）", "%.2f px" % px, "不是整數，各欄還不同"), ("Y 週期（沿掃描）", "%.2f px" % py, "隨載台速度變")]
    for i, (a, b, cc) in enumerate(facts):
        yy = 70 + i * 152
        o.append(rect(X, yy, 460, 136, "s-box"))
        o.append(T(X + 24, yy + 40, a, 24, "s-txt2"))
        o.append(T(X + 24, yy + 86, b, 40, "s-txt", bold=True))
        o.append(T(X + 24, yy + 120, cc, 22, "s-txt2"))
    return svg("".join(o), "一張真實影像：週期圖樣，X 週期與 Y 週期都不是整數")


def fig_vignette():
    v = D["vignette"]
    o = [T(30, 44, "同一張影像（TGT_G IP03 第 %d 張，整張縮圖）" % v["IP03"]["slice"], 24, "s-txt2"),
         image("thumb_ip03.jpg", 30, 60, 640, 392, pix=False)]
    o.append(arrow(120, 500, 40, 500) + arrow(580, 500, 660, 500))
    o.append(T(350, 508, "兩端明顯比中間暗", 26, "s-txt", "m", True))
    ch = Chart(790, 70, 770, 520, 0, 8160, 0, 110)
    o.append(ch.frame([0, 2000, 4000, 6000, 8000], [0, 25, 50, 75, 100], xlabel="欄位置 X（px）", ylabel="欄平均亮度（去掉圖樣後的包絡，灰階）"))
    for i, ccd in enumerate(("IP03", "IP02", "IP05")):
        e = v[ccd]
        pts = [(j * e["step"], val) for j, val in enumerate(e["env"])]
        o.append(ch.poly(pts, C[i], 4))
        o.append('<rect x="%.1f" y="%.1f" width="34" height="8" fill="%s"/>' % (ch.x + 24 + i * 150, ch.y + 26, C[i]))
        o.append('<text x="%.1f" y="%.1f" font-size="22" font-weight="700" fill="%s">%s</text>' % (ch.x + 66 + i * 150, ch.y + 38, C[i], ccd))
    rows = []
    for ccd in ("IP03", "IP02", "IP05"):
        e = v[ccd]
        rows.append("%s：左端 %d%%、右端 %d%%" % (ccd, round(100 * e["left"] / e["mid"]), round(100 * e["right"] / e["mid"])))
    o.append(rect(30, 540, 640, 170, "s-s-warn"))
    o.append(T(54, 580, "兩端亮度 ÷ 中間亮度（實測）", 24, "s-txt", bold=True))
    for i, r in enumerate(rows):
        o.append(T(54, 618 + i * 34, r, 24, "s-txt"))
    return svg("".join(o), "暗角：線掃影像兩端比中間暗，實測兩端只剩中間的三到七成")


def fig_pitch():
    pt = D["pitch_tables"]
    o = []
    ch = Chart(100, 80, 880, 520, 0, 8160, 25.55, 25.95)
    o.append(ch.frame([0, 2000, 4000, 6000, 8000], [25.6, 25.7, 25.8, 25.9], yfmt="%.1f", xlabel="欄位置 X（px）", ylabel="T550（TGT_G）各台的 X 週期（px）"))
    for i, (ccd, e) in enumerate(sorted(pt["TGT_G"].items())):
        W = e["width"]
        fit = [(x, e["fit"][0] * (x / W) ** 2 + e["fit"][1] * (x / W) + e["fit"][2]) for x in range(0, W + 1, 120)]
        o.append(ch.poly(fit, C[i % len(C)], 3.5))
        o.append(ch.dots([(x, p) for x, p in zip(e["knots_x"], e["pitch"]) if p is not None], C[i % len(C)], 4))
        yy = fit[len(fit) // 2][1]
        o.append('<text x="%.1f" y="%.1f" font-size="21" font-weight="700" fill="%s">%s</text>' % (ch.px(600 + i * 1500), ch.py(25.575), C[i % len(C)], ccd))
    o.append(T(100, 690, "點 = 每個欄帶量到的值；線 = 平滑曲線（鏡頭畸變是平滑的）。配方寫 26，實際 25.6–25.9。", 22, "s-txt2"))
    ch2 = Chart(1130, 80, 430, 300, 0, 8160, 41.30, 41.60)
    o.append(ch2.frame([0, 4000, 8000], [41.3, 41.4, 41.5, 41.6], yfmt="%.1f", ylabel="T320 的 X 週期（px）"))
    for i, (ccd, e) in enumerate(sorted(pt["T320"].items())):
        W = e["width"]
        fit = [(x, e["fit"][0] * (x / W) ** 2 + e["fit"][1] * (x / W) + e["fit"][2]) for x in range(0, W + 1, 120)]
        o.append(ch2.poly(fit, C[i + 2], 3.5))
        o.append(ch2.dots([(x, p) for x, p in zip(e["knots_x"], e["pitch"]) if p is not None], C[i + 2], 4))
    o.append(T(1130, 452, "配方寫 41，實際 41.3–41.6", 22, "s-txt2"))
    sd = [e["std_px"] for m in pt.values() for e in m.values()]
    o.append(rect(1130, 480, 430, 200, "s-s-ok"))
    o.append(T(1154, 524, "同一台、不同張", 24, "s-txt2"))
    o.append(T(1154, 576, "只差 %.3f–%.3f px" % (min(sd), max(sd)), 34, "s-txt", bold=True))
    o.append(T(1154, 616, "→ 跑一片量一次就能一直用", 24, "s-txt"))
    o.append(T(1154, 652, "（週期表，見第 4 章）", 22, "s-txt2"))
    return svg("".join(o), "X 週期不是整數：各台、各欄位置都不同，但同一台很穩定")


def fig_drift():
    tr = D["edge_track"]["IP01"]
    pts = []
    for s in sorted(tr, key=int):
        e = tr[s]
        if not e:
            continue
        for b, (t0, t1) in enumerate(e):
            pts.append((int(s) + b / len(e), t1))
    ys = [p[1] for p in pts]
    ch = Chart(110, 80, 980, 520, 1, 29, 3520, 3700)
    o = [ch.frame([1, 5, 10, 15, 20, 25, 29], [3550, 3600, 3650, 3700], xlabel="第幾張（沿掃描方向，每張 5000 列）", ylabel="IP01 晶片左邊（圖樣第一欄）的 X 位置（px）；每 64 列量一次")]
    o.append(ch.dots(pts, "var(--acc)", 2.6))
    o.append('<line x1="%.1f" y1="%.1f" x2="%.1f" y2="%.1f" stroke="var(--bad)" stroke-width="3" stroke-dasharray="10 6"/>' % (ch.px(1), ch.py(3564), ch.px(14), ch.py(3564)))
    o.append('<line x1="%.1f" y1="%.1f" x2="%.1f" y2="%.1f" stroke="var(--bad)" stroke-width="3" stroke-dasharray="10 6"/>' % (ch.px(15), ch.py(3618), ch.px(29), ch.py(3618)))
    o.append('<text x="%.1f" y="%.1f" font-size="21" font-weight="700" fill="var(--bad)">配方 ROI 左邊界 3564（固定）</text>' % (ch.px(1.3), ch.py(3564) - 44))
    o.append('<text x="%.1f" y="%.1f" font-size="21" font-weight="700" fill="var(--bad)" text-anchor="end">配方 ROI 左邊界 3618（固定）</text>' % (ch.px(28.8), ch.py(3618) + 34))
    o.append(T(110, 700, "第 14、15 張是兩顆晶片之間，沒有圖樣。", 21, "s-txt2"))
    lo, hi = min(ys), max(ys)
    X = 1150
    o.append(rect(X, 80, 410, 190, "s-s-warn"))
    o.append(T(X + 24, 124, "面板是歪的", 28, "s-txt", bold=True))
    o.append(T(X + 24, 174, "%d → %d px" % (lo, hi), 38, "s-txt", bold=True))
    o.append(T(X + 24, 214, "28 張漂了約 %d px" % (hi - lo), 24, "s-txt"))
    o.append(T(X + 24, 248, "（約 %.1f 個週期）" % ((hi - lo) / 25.7), 22, "s-txt2"))
    e8 = D["edge_track"]["IP08"].get("27")
    o.append(rect(X, 296, 410, 190, "s-s-info"))
    o.append(T(X + 24, 340, "單張內還有蛇行", 28, "s-txt", bold=True))
    if e8:
        a, b = e8[0][1], max(t1 for _, t1 in e8)
        o.append(T(X + 24, 390, "%d → %d px" % (a, b), 38, "s-txt", bold=True))
        o.append(T(X + 24, 430, "IP08 第 27 張，一張內 %d px" % (b - a), 24, "s-txt"))
    o.append(rect(X, 512, 410, 150, "s-s-bad"))
    o.append(T(X + 24, 556, "結論", 24, "s-txt2"))
    o.append(T(X + 24, 600, "固定的 ROI 對不準晶片邊", 28, "s-txt", bold=True))
    o.append(T(X + 24, 638, "→ 第 6 章：動態 ROI 追邊", 24, "s-txt"))
    return svg("".join(o), "IP01 晶片左邊的實際位置：逐張往右漂，固定的配方 ROI 對不準")


def _mode_panel(x, y, w, title, sub, marks, lines_):
    c = D["crops"]["pattern_ip04_s22"]
    s = w / c["w"]
    h = c["h"] * s
    o = [image("pattern_ip04_s22.png", x, y, w, h)]
    cx, cy = x + w / 2, y + h / 2
    for dx, dy in lines_:
        o.append(cline(cx, cy, cx + dx * s, cy + dy * s, YEL, 2))
    for dx, dy, col in marks:
        o.append(ring(cx + dx * s, cy + dy * s, 9, col, 3))
    o.append(ring(cx, cy, 11, RED, 4))
    o.append(T(x + w / 2, y + h + 44, title, 28, "s-txt", "m", True))
    for i, t in enumerate(sub):
        o.append(T(x + w / 2, y + h + 82 + i * 32, t, 22, "s-txt2", "m"))
    return "".join(o)


def fig_modes():
    c = D["crops"]["pattern_ip04_s22"]
    px, py = c["pitch_x"], c["pitch_y"]
    d8 = [(0, -1), (1, -1), (1, 0), (1, 1), (0, 1), (-1, 1), (-1, 0), (-1, -1)]
    w, gap = 364, 36
    o = [T(30, 40, "紅圈 = 要判的像素；黃圈 = 拿來比的鄰點（疊在真實影像上）", 24, "s-txt2")]
    one = [(dx * px, dy * py, YEL) for dx, dy in d8]
    two = one + [(2 * dx * px, 2 * dy * py, YEL) for dx, dy in d8]
    row = [(k * px, 0, YEL) for k in (-3, -2, -1, 1, 2, 3)]
    panels = [
        ("DIV（mode 0）", ["中心 ÷ 8 個鄰點的平均", "比值超過門檻 = 缺陷", "門檻例：亮 1.4、暗 0.6"], one, []),
        ("SUB 8 路投票（mode 1）", ["中心 − 每個鄰點（灰階差）", "8 方向 × PitchTime 路各自投票", "門檻例：亮 +17、暗 −16"], two, [(2 * dx * px, 2 * dy * py) for dx, dy in d8]),
        ("DIV 投票（mode 2）", ["每一路算比值再投票", "鄰點太暗的那一路棄權", "新版保留（比舊版好）"], two, [(2 * dx * px, 2 * dy * py) for dx, dy in d8]),
        ("RowStat（mode 3，新）", ["只比同一列 ±1、±2、±3 個週期", "6 點排序，取第 2 小 / 第 2 大", "週期用小數（%.2f px）" % px], row, [(-3 * px, 0), (3 * px, 0)]),
    ]
    for i, (t, sub, marks, ln) in enumerate(panels):
        o.append(_mode_panel(30 + i * (w + gap), 70, w, t, sub, marks, ln))
    y = 70 + c["h"] * (w / c["w"]) + 190
    o.append(rect(30, y, 1540, 150, "s-box2"))
    o.append(T(54, y + 44, "共同點：都假設「隔一個週期的地方長得一樣」。", 26, "s-txt", bold=True))
    o.append(T(54, y + 84, "差別：DIV / SUB 要用到上下列（不同時間拍的），週期只能給整數；RowStat 只用同一列（同一瞬間拍的），週期可以是小數。", 23, "s-txt"))
    o.append(T(54, y + 122, "圖中 SUB / DIV 投票以 PitchTime = 2 示意（每個方向比 1 倍與 2 倍週期，共 16 路）。", 22, "s-txt2"))
    return svg("".join(o), "四種比對方式的鄰點位置，疊在真實影像上")


def fig_rowstat_strip():
    b = D["rowstat_example"]
    c = b["crop"]
    s = 7.0
    x0, y0 = 30, 76
    o = [T(30, 44, "真實缺陷（TGT_G %s 第 %d 張，X %d、Y %d；放大 7 倍）" % (b["ccd"], b["slice"], b["x"], b["y"]), 24, "s-txt2"),
         image("rowstat_example.png", x0, y0, c["w"] * s, c["h"] * s)]
    cx = x0 + (b["x"] - c["x0"] + 0.5) * s
    cy = y0 + (b["y"] - c["y0"] + 0.5) * s
    o.append(cline(x0, cy, x0 + c["w"] * s, cy, YEL, 1.5, "6 6"))
    ks = (-3, -2, -1, 1, 2, 3)
    for k in ks:
        xx = cx + k * b["pitch"] * s
        o.append(ring(xx, cy, 16, YEL, 4))
        o.append(OT(xx, cy - 30, "%+d 個週期" % k, 22, YEL, "m"))
    o.append(ring(cx, cy, 20, RED, 5))
    o.append(OT(cx, cy + 56, "要判的像素", 24, RED, "m"))
    # 長條：6 個鄰點與中心的實際灰階
    ch = Chart(190, 440, 1220, 230, -3.6, 3.6, 0, 110)
    o.append(ch.frame([], [0, 50, 100], ylabel="3×3 平滑後的實際灰階"))
    vals = dict(zip(ks, b["nb"]))
    for k in (-3, -2, -1, 0, 1, 2, 3):
        v = b["c"] if k == 0 else vals[k]
        col = "var(--bad)" if k == 0 else "var(--warn)"
        o.append('<rect x="%.1f" y="%.1f" width="100" height="%.1f" fill="%s" rx="4"/>' % (ch.px(k) - 50, ch.py(v), ch.py(0) - ch.py(v), col))
        o.append(T(ch.px(k), ch.py(v) - 10, "%.1f" % v, 24, "s-txt", "m", True))
        o.append(T(ch.px(k), ch.y + ch.h + 34, "中心" if k == 0 else "%+d" % k, 22, "s-txt2", "m"))
    o.append(T(1424, 520, "鄰點 %.1f–%.1f" % (min(b["nb"]), max(b["nb"])), 22, "s-txt"))
    o.append(T(1424, 558, "中心 %.1f" % b["c"], 22, "s-txt", bold=True))
    o.append(T(1424, 596, "→ 暗了 %.1f" % b["d"], 22, "s-txt", bold=True, fill="var(--bad)"))
    return svg("".join(o), "RowStat：同一列左右各 1、2、3 個週期的 6 個鄰點，與一顆真實缺陷的實際灰階")


def fig_rowstat_rule():
    b = D["rowstat_example"]
    sv = b["sorted"]
    floor, R, K = 3, 0.10, 2.0      # 程式預設：RowStatFloor 3、RowStatSigmaK 5 → 下限 max(3, 5σ)；R 由配方 0.10 / 0.10
    o = [T(30, 50, "① 6 個鄰點由小排到大（上一頁那顆真缺陷的實際數字）", 26, "s-txt", bold=True)]
    bw, gap, x0, y0 = 180, 24, 60, 80
    for i, v in enumerate(sv):
        hi = i in (1, 4)
        o.append(rect(x0 + i * (bw + gap), y0, bw, 110, "s-s-acc" if hi else "s-box2"))
        o.append(T(x0 + i * (bw + gap) + bw / 2, y0 + 68, "%.1f" % v, 44, "s-txt", "m", True))
        lab = {0: "最小（丟掉）", 1: "第 2 小", 4: "第 2 大", 5: "最大（丟掉）"}.get(i, "")
        o.append(T(x0 + i * (bw + gap) + bw / 2, y0 + 146, lab, 22, "s-t-acc" if hi else "s-txt2", "m", hi))
    o.append(rect(1320, y0, 240, 110, "s-s-bad"))
    o.append(T(1440, y0 + 68, "%.1f" % b["c"], 44, "s-txt", "m", True))
    o.append(T(1440, y0 + 146, "中心像素", 22, "s-t-bad", "m", True))
    o.append(T(30, 290, "② 暗缺陷分數 d = 第 2 小 − 中心；亮缺陷分數 d = 中心 − 第 2 大", 26, "s-txt", bold=True))
    o.append(T(60, 334, "= 6 個鄰點至少 5 個都說「你不一樣」才算（容許 1 個鄰點自己有問題）。這顆：d = %.1f − %.1f = %.1f" % (sv[1], b["c"], b["d"]), 24, "s-txt"))
    o.append(T(30, 400, "③ 三個條件都過才判缺陷（全部台同一組參數）", 26, "s-txt", bold=True))
    conds = [("雜訊下限", "d ≥ max(3, 5σ) 灰階", "%.1f ≥ %d（這一塊 5σ 較大時改用 5σ）" % (b["d"], floor), b["d"] >= floor, "σ = 每 64×64 區塊的雜訊（預設 RowStatFloor 3、SigmaK 5）"),
             ("相對對比 R", "d ≥ R ×（鄰點中位數 + 8）", "%.1f ≥ %.2f × (%.1f + 8) = %.1f" % (b["d"], R, b["med"], R * (b["med"] + 8)), b["d"] >= R * (b["med"] + 8), "亮度、光源、換線都不影響"),
             ("鄰點一致性 K", "d ≥ K ×（第 2 大 − 第 2 小 + 1）", "%.1f ≥ %g × (%.1f + 1) = %.1f" % (b["d"], K, b["spread"], K * (b["spread"] + 1)), b["d"] >= K * (b["spread"] + 1), "鄰點彼此不一致（非圖樣區、邊緣）就不報")]
    for i, (name, rule, num, ok, why) in enumerate(conds):
        yy = 430 + i * 96
        o.append(rect(60, yy, 1500, 82, "s-box"))
        o.append(T(84, yy + 52, name, 26, "s-txt", bold=True))
        o.append(T(320, yy + 52, rule, 25, "s-txt"))
        o.append(T(800, yy + 36, num, 23, "s-txt"))
        o.append(T(800, yy + 68, why, 21, "s-txt2"))
        o.append('<circle cx="1510" cy="%.1f" r="24" fill="var(--%s)"/>' % (yy + 41, "ok" if ok else "bad"))
        o.append('<path d="M1498,%.1f l9,9 l16,-18" fill="none" stroke="#fff" stroke-width="5" stroke-linecap="round" stroke-linejoin="round"/>' % (yy + 42))
    return svg("".join(o), "RowStat 判定：6 個鄰點排序，取第 2 小與第 2 大，三個條件都過才判缺陷")


def fig_why_row():
    o = []
    # 左：線掃示意
    o.append(T(30, 50, "線掃相機：一次只拍一列，玻璃往前走", 26, "s-txt", bold=True))
    o.append(rect(60, 90, 560, 380, "s-box2"))
    for i in range(9):
        yy = 120 + i * 38
        cls = "s-s-acc" if i == 4 else "s-box"
        o.append(rect(90, yy, 500, 26, cls, 4))
    o.append(T(340, 291, "同一列 = 同一瞬間拍的", 22, "s-t-acc", "m", True))
    o.append(arrow(660, 130, 660, 440, "var(--ink2)", 4))
    o.append(T(680, 290, "掃描方向", 22, "s-txt2"))
    o.append(T(680, 322, "（時間）", 22, "s-txt2"))
    o.append(T(60, 520, "上下列是不同時間拍的 → 會受這三件事影響：", 24, "s-txt"))
    haz = [("蛇行", "載台左右擺，上下列圖樣錯開"), ("Y 週期不是整數", "載台速度不均"), ("光源閃爍", "不同列亮度不同")]
    for i, (a, b) in enumerate(haz):
        yy = 546 + i * 62
        o.append(rect(60, yy, 700, 52, "s-s-warn"))
        o.append(T(84, yy + 35, a, 24, "s-txt", bold=True))
        o.append(T(330, yy + 35, b, 22, "s-txt"))
    # 右：左右對稱抵銷亮度斜坡
    X = 860
    o.append(T(X, 50, "同一列左右對稱取點 → 亮度斜坡自己抵銷", 26, "s-txt", bold=True))
    ch = Chart(X + 40, 100, 640, 300, -3.6, 3.6, 40, 100)
    o.append(rect(ch.x, ch.y, ch.w, ch.h, "s-box2", 4))
    o.append(ch.poly([(-3.6, 52), (3.6, 88)], "var(--ink2)", 3, "8 6"))
    for k in (-3, -2, -1, 1, 2, 3):
        o.append('<circle cx="%.1f" cy="%.1f" r="12" fill="var(--warn)"/>' % (ch.px(k), ch.py(70 + 5 * k)))
        o.append(T(ch.px(k), ch.y + ch.h + 32, "%+d" % k, 22, "s-txt2", "m"))
    o.append('<circle cx="%.1f" cy="%.1f" r="14" fill="var(--ok)"/>' % (ch.px(0), ch.py(70)))
    o.append(T(ch.px(0), ch.y + ch.h + 32, "中心", 22, "s-txt2", "m"))
    o.append(T(ch.px(0) + 24, ch.py(70) + 44, "正常像素落在鄰點中間 → 不報", 22, "s-t-ok", bold=True))
    o.append('<circle cx="%.1f" cy="%.1f" r="14" fill="var(--bad)"/>' % (ch.px(0), ch.py(47)))
    o.append(T(ch.px(0) + 24, ch.py(47) + 8, "缺陷比第 2 小還暗 → 報", 22, "s-t-bad", bold=True))
    o.append(T(X + 40, 470, "暗角在 ±3 個週期內近似一條斜線：", 24, "s-txt"))
    o.append(T(X + 40, 506, "左邊 3 點偏暗、右邊 3 點偏亮，中心剛好在中間。", 24, "s-txt"))
    o.append(rect(X + 40, 546, 660, 164, "s-s-ok"))
    o.append(T(X + 64, 590, "所以 RowStat 不需要", 24, "s-txt2"))
    o.append(T(X + 64, 632, "平場校正、Remap、局部搜尋", 30, "s-txt", bold=True))
    o.append(T(X + 64, 676, "最多一次 3×3 平滑（SmoothTimes2 > 0）→ 快", 24, "s-txt"))
    return svg("".join(o), "為什麼只比同一列：同一列是同一瞬間拍的，不受蛇行、Y 週期、閃爍影響；左右對稱抵銷亮度斜坡")


def fig_truth():
    tc = D["truth_crops"]
    o = [T(30, 44, "標準答案裡「一定要抓到」的真缺陷（每格 56 × 56 px 原圖放大；缺陷在正中央）", 24, "s-txt2")]
    n = len(tc)
    cols = 8
    cw, gap = 176, 16
    for i, t in enumerate(tc[:16]):
        r, c = divmod(i, cols)
        x, y = 30 + c * (cw + gap), 70 + r * (cw + 66)
        o.append(image(t["file"], x, y, cw, cw))
        o.append(ring(x + cw / 2, y + cw / 2, 30, YEL, 3))
        o.append(T(x + cw / 2, y + cw + 30, "%s %s 第 %d 張" % ("G" if t["model"].endswith("_G") else "PS", t["ccd"], t["slice"]), 20, "s-txt2", "m"))
    y = 70 + 2 * (cw + 66) + 20
    o.append(rect(30, y, 1540, 110, "s-box2"))
    o.append(T(54, y + 46, "G = T550QVN10_TGT_G（13 顆）、PS = T550QVN10_TGT_PS（3 顆）。T320 在可比對範圍內沒有真缺陷，檢出率改用植入缺陷量。", 23, "s-txt"))
    o.append(T(54, y + 84, "另有「已知誤判」（回歸時不得再報）：TGT_G 81 顆、TGT_PS 7 顆、T320 128 顆。共 %d 顆必抓。" % n, 23, "s-txt"))
    return svg("".join(o), "標準答案裡必須抓到的真缺陷小圖")


def fig_smooth():
    o = [T(30, 50, "RowStat 偵測前：3×3 二項式平滑", 26, "s-txt", bold=True)]
    k = [[1, 2, 1], [2, 4, 2], [1, 2, 1]]
    for r in range(3):
        for c in range(3):
            o.append(rect(80 + c * 100, 84 + r * 100, 90, 90, "s-s-acc" if (r, c) == (1, 1) else "s-box2"))
            o.append(T(80 + c * 100 + 45, 84 + r * 100 + 60, str(k[r][c]), 42, "s-txt", "m", True))
    o.append(T(400, 220, "÷ 16", 40, "s-txt", bold=True))
    o.append(T(80, 420, "作用 1：把 1×1 的單點雜訊壓下去", 22, "s-txt"))
    o.append(T(80, 454, "作用 2：≥ 2 px 的缺陷訊號變集中（匹配濾波）", 22, "s-txt"))
    o.append(T(80, 488, "結果存成 16 bit（灰階 × 16），不四捨五入", 22, "s-txt"))
    o.append(T(80, 522, "SmoothTimes2 寫 1 或 5 都只做一次；寫 0 = 不平滑", 22, "s-txt", bold=True))
    o.append(rect(60, 544, 680, 172, "s-box2"))
    o.append(T(80, 576, "可選的前處理（預設都不做）", 21, "s-txt", bold=True))
    for j, l in enumerate(("・逐欄平場：配方 ColFlat = 1；欄平均用 max(64, 4×PitchX) 欄寬平滑", "　在平滑之前、四種方式都適用（下一頁）",
                           "・逐欄校正表：ip 參數 --col-cal / --col-cal-dir（只給 RowStat）",
                           "・逐列亮度正規化：ip 參數 --row-norm 1（光源閃爍、曝光跳動）")):
        o.append(T(80, 610 + j * 30, l, 18, "s-txt"))
    X = 760
    o.append(T(X, 50, "關鍵：平滑結果保留 16 bit，不量化回 8 bit", 26, "s-txt", bold=True))
    ch = Chart(X + 60, 110, 640, 360, 0, 3, 0, 380)
    o.append(ch.frame([], [0, 100, 200, 300], ylabel="每張報出的顆數（CPU 原型模擬）"))
    for i, (lab, v, col) in enumerate((("十字形 ÷8、量化回 8 bit", 339, "var(--bad)"), ("3×3 二項式、保留 16 bit", 64, "var(--ok)"))):
        xx = ch.px(0.75 + i * 1.5)
        o.append('<rect x="%.1f" y="%.1f" width="200" height="%.1f" fill="%s" rx="6"/>' % (xx - 100, ch.py(v), ch.py(0) - ch.py(v), col))
        o.append(T(xx, ch.py(v) - 12, str(v), 34, "s-txt", "m", True))
        o.append(T(xx, ch.y + ch.h + 36, lab, 22, "s-txt2", "m"))
    o.append(rect(X + 60, 560, 640, 130, "s-s-info"))
    o.append(T(X + 84, 606, "量化回 8 bit 後，小數週期內插出來的值", 23, "s-txt"))
    o.append(T(X + 84, 642, "會一格一格跳 → 原型模擬誤報多 5 倍。", 23, "s-txt"))
    o.append(T(X + 84, 676, "現行 kernel：整數運算（灰階 × 4096），結果可重現。", 22, "s-txt2"))
    return svg("".join(o), "前處理：3×3 二項式平滑，保留 16 bit 不量化")


def fig_flat():
    v = D["vignette"]["IP03"]
    o = [T(30, 44, "平場前（原圖）", 24, "s-txt", bold=True), image("thumb_ip03.jpg", 30, 60, 500, 306, pix=False),
         T(560, 44, "平場後（用同一張的欄亮度模擬）", 24, "s-txt", bold=True), image("flat_ip03.jpg", 560, 60, 500, 306, pix=False)]
    o.append(arrow(536, 213, 556, 213, "var(--ink2)", 4))
    ch = Chart(100, 440, 960, 230, 0, 8160, 0, 100)
    o.append(ch.frame([0, 2000, 4000, 6000, 8000], [0, 50, 100], xlabel="欄位置 X（px）", ylabel="欄平均亮度"))
    o.append(ch.poly([(j * v["step"], val) for j, val in enumerate(v["env"])], "var(--bad)", 4))
    o.append(ch.poly([(j * v["step"], val) for j, val in enumerate(v["env_flat"])], "var(--ok)", 4))
    o.append('<text x="%.1f" y="%.1f" font-size="22" font-weight="700" fill="var(--bad)">平場前</text>' % (ch.px(300), ch.py(v["env"][10]) + 40))
    o.append('<text x="%.1f" y="%.1f" font-size="22" font-weight="700" fill="var(--ok)">平場後</text>' % (ch.px(300), ch.py(v["env_flat"][10]) - 14))
    X = 1110
    cards = [("s-s-acc", "做法", ["每一欄乘上一個增益，", "把欄平均亮度拉到同一個值", "（配方 ColFlat / ColFlatTarget）"]),
             ("s-s-ok", "給誰用", ["SUB / DIV 投票：門檻是絕對值，", "換線、換光源後亮度變了也能", "用同一組門檻（統一參數）"]),
             ("s-box2", "RowStat 不需要", ["門檻本來就是相對亮度，", "左右對稱又抵銷斜坡", "→ 省掉這一步"])]
    for i, (cls, t, ls) in enumerate(cards):
        yy = 60 + i * 216
        o.append(rect(X, yy, 450, 196, cls))
        o.append(T(X + 24, yy + 44, t, 26, "s-txt", bold=True))
        for j, l in enumerate(ls):
            o.append(T(X + 24, yy + 88 + j * 34, l, 22, "s-txt"))
    return svg("".join(o), "逐欄平場：把線掃的暗角拉平，讓 SUB 與 DIV 可以全部台用同一組門檻")


def _flow(steps, y, x0=30, w=FW - 60, h=200, cls=None):
    n = len(steps)
    gap = 44
    bw = (w - gap * (n - 1)) / n
    o = []
    for i, (t, ls) in enumerate(steps):
        x = x0 + i * (bw + gap)
        o.append(rect(x, y, bw, h, (cls[i] if cls else "s-box")))
        o.append('<circle cx="%.1f" cy="%.1f" r="22" fill="var(--dark)"/>' % (x + 38, y + 42))
        o.append(T(x + 38, y + 51, str(i + 1), 24, "s-on", "m", True))
        o.append(T(x + 72, y + 51, t, 25, "s-txt", bold=True))
        for j, l in enumerate(ls):
            o.append(T(x + 20, y + 98 + j * 32, l, 21, "s-txt"))
        if i < n - 1:
            o.append(arrow(x + bw + 6, y + h / 2, x + bw + gap - 6, y + h / 2, "var(--ink2)", 4))
    return "".join(o)


def fig_ptable():
    o = [T(30, 50, "不用人設定：跑一片，自動量出每台相機、每個欄位置的 X 週期", 26, "s-txt", bold=True)]
    o.append(_flow([("取中間幾張", ["面板中段有圖樣", "的 10 張"]), ("找基本週期", ["平移 6–130 px，", "找最像自己的位移"]),
                    ("32 個欄帶各量", ["在基本週期 ±1 px 內", "用 0.01 px 細找"]), ("多張取中位數", ["順便得到穩定度", "（各張差多少）"]),
                    ("擬合平滑曲線", ["寫進配方", "PitchTableX"])], 90, h=190))
    pt = D["pitch_tables"]["TGT_G"]
    ch = Chart(110, 380, 860, 270, 0, 8160, 25.55, 25.95)
    o.append(ch.frame([0, 2000, 4000, 6000, 8000], [25.6, 25.8], yfmt="%.1f", xlabel="欄位置 X（px）", ylabel="量出來的週期表（TGT_G 五台）"))
    for i, (ccd, e) in enumerate(sorted(pt.items())):
        W = e["width"]
        o.append(ch.poly([(x, e["fit"][0] * (x / W) ** 2 + e["fit"][1] * (x / W) + e["fit"][2]) for x in range(0, W + 1, 120)], C[i % len(C)], 3.5))
        o.append(ch.dots([(x, p) for x, p in zip(e["knots_x"], e["pitch"]) if p is not None], C[i % len(C)], 3.5))
    X = 1060
    o.append(rect(X, 360, 500, 150, "s-s-ok"))
    o.append(T(X + 24, 404, "套用後", 24, "s-txt2"))
    o.append(T(X + 24, 448, "每張不必再校準週期", 28, "s-txt", bold=True))
    o.append(T(X + 24, 486, "沒有表的台：每張在 GPU 上自動校準", 22, "s-txt"))
    o.append(rect(X, 530, 500, 150, "s-s-warn"))
    o.append(T(X + 24, 574, "已知限制", 24, "s-txt2"))
    o.append(T(X + 24, 614, "很暗、圖樣很淡的區域量不到", 24, "s-txt", bold=True))
    o.append(T(X + 24, 650, "（IP08 X > 6630）→ 用曲線外推", 22, "s-txt"))
    return svg("".join(o), "週期表：跑一片自動量出各台各欄位置的週期，寫進配方直接套用")


def fig_pitch_cal():
    """沒有週期表時每張自己校準週期（cuda_kernels.cu launchRowStatKernel / kernelRowPitchSad）；週期表的規則（zone_config_adapter.cpp）。"""
    o = [T(30, 50, "沒有週期表（PitchTableX）的 zone：每張影像在 GPU 上自己量 X 週期，再開始 RowStat", 26, "s-txt", bold=True)]
    o.append(_flow([("分欄帶", ["約每 512 px 一帶", "（寬度 ÷ 512 帶，", "至少 1 帶）"]),
                    ("試 65 個週期", ["配方 PitchX ± 0.8 px", "每 0.025 px 一個"]),
                    ("比 32 列", ["平均分布的 32 列", "x 對 x + 3 個週期", "（出界改 x − 3 個）"]),
                    ("挑差最小的", ["最小 < 平均 × 0.8", "而且不在搜尋兩端", "→ 這一帶採用"]),
                    ("補洞＋內插", ["沒採用的帶 =", "採用帶的中位數", "都沒有 → 整數 PitchX"])], 84, h=210))
    o.append(T(30, 336, "差 = 灰階差的總和（SAD）；最後在各帶中心之間線性內插到每一欄，兩端持平。", 22, "s-txt2"))
    X1, X2 = 30, 820
    o.append(rect(X1, 364, 760, 352, "s-s-ok"))
    o.append(T(X1 + 24, 404, "有週期表就不校準：PitchTableX / PitchTableW", 24, "s-txt", bold=True))
    for j, l in enumerate(("・PitchTableX = 逗號分隔的週期值，最多讀 64 個節點",
                           "・每個值要 > 2 且 < 1000；有一個不合格 → 整張表不用",
                           "・PitchTableW < 16 或沒有值 → 不用表（改每張校準）",
                           "・節點均勻分布在 PitchTableW 寬上，各在自己那一格的中心",
                           "・節點之間線性內插；超出頭尾 = 用頭尾的值（不外推）",
                           "・用整張影像的欄位置查表（zone 在哪都對得上）",
                           "・只有 RowStat（mode 3）讀週期表")):
        o.append(T(X1 + 24, 448 + j * 38, l, 20, "s-txt"))
    o.append(rect(X2, 364, 750, 170, "s-box2"))
    o.append(T(X2 + 24, 404, "精度", 24, "s-txt", bold=True))
    o.append(T(X2 + 24, 444, "週期存成 Q16 定點（1/65536 px）", 21, "s-txt"))
    o.append(T(X2 + 24, 478, "取鄰點時兩個像素線性內插，權重 8 bit（1/256）", 21, "s-txt"))
    o.append(T(X2 + 24, 512, "→ 不必在附近搜尋「最像的位置」", 21, "s-txt2"))
    o.append(rect(X2, 548, 750, 168, "s-s-info"))
    o.append(T(X2 + 24, 588, "週期表怎麼來", 24, "s-txt", bold=True))
    o.append(T(X2 + 24, 628, "tools/eval/pitch_table.py 跑一片量（上一頁）", 21, "s-txt"))
    o.append(T(X2 + 24, 662, "→ to_rowstat.py --pitch-table 寫進每台配方", 21, "s-txt"))
    o.append(T(X2 + 24, 696, "沒給 --pitch-table → 配方沒有表 → 每張自己校準", 20, "s-txt2"))
    return svg("".join(o), "沒有週期表時每張影像在 GPU 上校準週期：每 512 px 一帶、65 個候選、32 列比對；週期表的格式與內插規則")


def fig_blob():
    o = [T(30, 50, "kernel 判出來的是「像素」；連起來成一顆一顆（Blob）後，依舊版的順序過濾與合併", 26, "s-txt", bold=True)]
    o.append(_flow([("形狀排除", ["太細長的不要", "BlobElongation", "BlobFeretElong"]), ("預篩孤立小點", ["附近沒有同伴的", "小碎點先拿掉", "（新版加的，為了速度）"]),
                    ("亮 / 暗各自合併", ["距離內的同類合一顆", "BlobBright / Dark", "MergeDistance"]), ("全部合併", ["亮暗一起合", "BlobAllMergeDistance", "→ PointMergeAll"]),
                    ("大小過濾", ["合併之後才看", "BlobMinSize", "BlobMaxSize"])], 90, h=230,
                   cls=["s-box", "s-s-info", "s-box", "s-box", "s-box"]))
    # 示意：碎裂型缺陷先合併再過濾
    y = 390
    o.append(T(30, y + 10, "為什麼順序重要：碎成好幾塊的缺陷", 24, "s-txt", bold=True))
    for j, (title, keep, cls) in enumerate((("先過濾、再合併（之前的新版）", False, "s-s-bad"), ("先合併、再過濾（舊版；現在照這個）", True, "s-s-ok"))):
        x = 30 + j * 780
        o.append(rect(x, y + 34, 750, 250, cls))
        o.append(T(x + 24, y + 76, title, 24, "s-txt", bold=True))
        for i, (dx, dy) in enumerate(((0, 0), (26, 8), (52, -4), (14, 30))):
            o.append('<rect x="%.1f" y="%.1f" width="18" height="18" fill="var(--ink)"/>' % (x + 70 + dx, y + 150 + dy))
        o.append(arrow(x + 190, y + 168, x + 270, y + 168, "var(--ink2)", 4))
        if keep:
            o.append('<rect x="%.1f" y="%.1f" width="92" height="64" rx="8" fill="none" stroke="var(--ok)" stroke-width="4"/>' % (x + 300, y + 134))
            for i, (dx, dy) in enumerate(((0, 0), (26, 8), (52, -4), (14, 30))):
                o.append('<rect x="%.1f" y="%.1f" width="18" height="18" fill="var(--ink)"/>' % (x + 312 + dx, y + 150 + dy))
            o.append(T(x + 430, y + 160, "合成一顆，面積夠大", 24, "s-txt"))
            o.append(T(x + 430, y + 198, "→ 保留", 26, "s-t-ok", bold=True))
        else:
            o.append(T(x + 300, y + 160, "每塊都小於 BlobMinSize", 24, "s-txt"))
            o.append(T(x + 300, y + 198, "→ 全部被丟掉（漏檢）", 26, "s-t-bad", bold=True))
        o.append(T(x + 24, y + 258, "4 個小碎塊，各 1–2 px", 21, "s-txt2"))
    return svg("".join(o), "Blob 規則：形狀排除、預篩、亮暗各自合併、全部合併、最後才做大小過濾")


def fig_flood():
    o = [T(30, 50, "異常影像（週期設錯、相機異常、非圖樣區）會一次冒出幾十萬個點 → 要能判 NG，又不能把 TT 拖垮", 25, "s-txt", bold=True)]
    items = [("131072", "GPU 原始 blob 上限", ["整張連通的路徑才用", "（RowStat 稀疏路徑不走這裡）", "超過 → 截斷、判爆量"], "s-box"),
             ("10000", "每個 zone 最終缺陷上限", ["過濾 / 合併之後", "每個 zone 最多留這麼多顆", "（不是每張）"], "s-box"),
             ("0.5 %", "缺陷像素佔 zone 面積", ["超過 → 這個 zone 判爆量：", "不做 Blob 過濾、判 NG", "（--flood-pixel-ratio）"], "s-s-warn"),
             ("200000", "RowStat 稀疏路徑", ["GPU 候選最多收 1,048,576 個", "> 20 萬 → 留索引最小 20 萬", "→ 一定判爆量（raw_truncated）"], "s-s-info")]
    w, gap = 360, 33
    for i, (big, t, ls, cls) in enumerate(items):
        x = 30 + i * (w + gap)
        o.append(rect(x, 86, w, 300, cls))
        o.append(T(x + w / 2, 166, big, 56, "s-txt", "m", True))
        o.append(T(x + w / 2, 216, t, 24, "s-txt", "m", True))
        for j, l in enumerate(ls):
            o.append(T(x + w / 2, 266 + j * 34, l, 20, "s-txt2", "m"))
    o.append(rect(30, 404, 1540, 320, "s-box2"))
    o.append(T(54, 444, "原則", 22, "s-txt2"))
    o.append(T(54, 484, "爆量 = 這一片判 NG，不會被洗成「乾淨」", 28, "s-txt", bold=True))
    lines = [("配方 MaxDefectCountPass：一張影像累計缺陷 > 這個值 → 後面的 zone 不做（已做完的照報）。", "s-txt"),
             ("連續爆點停算（rdma-process；--flood-skip-after，預設開 = 3）：同一台這一片連續 3 張缺陷數 ≥ MaxDefectCountPass（沒設 = 1000）", "s-txt"),
             ("→ 這一片剩下的張不送 GPU；結果檔 DefectCnt 寫門檻值、pass = false，JSON 多一段 flood_skip（看的是缺陷數，不是像素比例）。", "s-txt"),
             ("工程師注意（現行行為）：Control 的 P06 只在某張 DefectCnt ≥ 10000 時開；停算的張寫的是門檻值（預設 1000），不會開 P06。", "s-t-warn"),
             ("第一個要懷疑的永遠是週期（Pitch）設錯：差 1–4 px 就會整張爆。", "s-txt2")]
    for j, (l, cls) in enumerate(lines):
        o.append(T(54, 526 + j * 38, l, 20, cls, bold=(cls == "s-t-warn")))
    return svg("".join(o), "爆量保護：原始 blob、每個 zone 的最終缺陷、像素比例、RowStat 候選各有上限；連續爆點停算預設開")


def _edge_band():
    c = D["crops"]["edge_ip01_s22"]
    e = D["edge_track"]["IP01"]["22"]
    b = (c["y0"] + c["h"] // 2) // 64
    return e[min(b, len(e) - 1)]


def fig_edge_anatomy():
    c = D["crops"]["edge_ip01_s22"]
    s = 3.8
    x0, y0 = 190, 126
    t0, t1 = _edge_band()
    o = [T(30, 40, "真實影像（TGT_G IP01 第 %d 張，X %d–%d，放大 3.8 倍）" % (c["slice"], c["x0"], c["x0"] + c["w"]), 22, "s-txt2"),
         image("edge_ip01_s22.png", x0, y0, c["w"] * s, c["h"] * s)]
    xa, xb = x0 + (t0 - c["x0"]) * s, x0 + (t1 + 1 - c["x0"]) * s
    H = c["h"] * s
    o.append('<rect x="%.1f" y="%.1f" width="%.1f" height="%.1f" fill="%s" fill-opacity="0.18"/>' % (xa, y0, xb - xa, H, MAG))
    o.append(cline(xa, y0 - 14, xa, y0 + H, MAG, 3.5) + cline(xb, y0 - 14, xb, y0 + H, MAG, 3.5))
    xr = x0 + (3618 - c["x0"]) * s
    o.append(cline(xr, y0, xr, y0 + H, RED, 3, "10 8"))
    o.append(OT(xr + 12, y0 + 34, "配方 ROI 左邊界（固定在 X 3618）", 22, RED))
    o.append(T((x0 + xa) / 2, y0 - 50, "① 空白區", 28, "s-txt", "m", True))
    o.append(T((x0 + xa) / 2, y0 - 20, "沒有圖樣", 21, "s-txt2", "m"))
    o.append(T((xa + xb) / 2, y0 - 50, "② dummy 欄", 28, "s-txt", "m", True, fill="var(--lower)"))
    o.append(T((xa + xb) / 2, y0 - 20, "形狀和裡面不一樣", 21, "s-txt2", "m"))
    o.append(T((xb + x0 + c["w"] * s) / 2 + 40, y0 - 50, "③ 正常圖樣", 28, "s-txt", "m", True))
    o.append(T((xb + x0 + c["w"] * s) / 2 + 40, y0 - 20, "每隔一個週期都一樣", 21, "s-txt2", "m"))
    o.append(OT(xa - 8, y0 + H - 16, "X %d" % t0, 22, MAG, "e"))
    o.append(OT(xb + 8, y0 + H - 16, "X %d" % t1, 22, MAG))
    return svg("".join(o), "晶片邊的實際長相：空白區、一欄形狀不同的 dummy 像素、正常圖樣")


def _e_ratio(name):
    p = D["e_profiles"][name]
    lvl = sorted(p["lvl"])[len(p["lvl"]) // 2]
    return max(p["e"]), lvl


def fig_edge3():
    o = [T(30, 44, "三個都是「zone 邊界附近」，但只有前兩個是真的晶片邊（真實影像，放大 1.6 倍；IP08 已拉高對比）", 24, "s-txt2")]
    s = 1.6
    items = [("edge_ip01_s22", "ip01_edge", "IP01 第 22 張：真的晶片邊", "空白 → dummy → 圖樣", True),
             ("edge_ip08_s27", "ip08_edge", "IP08 第 27 張：很暗的淡邊", "圖樣很淡地結束，外面較亮", True),
             ("band_ip02_s4", "ip02_band", "IP02 第 4 張：不是邊", "正常圖樣上一條縱向暗帶", False)]
    for i, (img_, prof, t, sub, real) in enumerate(items):
        c = D["crops"][img_]
        x = 30 + i * 524
        o.append(image(img_ + ".png", x, 66, c["w"] * s, c["h"] * s))
        o.append(T(x, 66 + c["h"] * s + 40, t, 25, "s-txt", bold=True))
        o.append(T(x, 66 + c["h"] * s + 74, sub, 22, "s-txt2"))
        pk, lvl = _e_ratio(prof)
        yy = 66 + c["h"] * s + 100
        o.append(rect(x, yy, 512, 250, "s-s-ok" if real else "s-s-warn"))
        o.append(T(x + 24, yy + 42, "週期中斷幅度 ÷（亮度 ＋ 8）（實測）", 22, "s-txt2"))
        o.append(T(x + 24, yy + 106, "%.0f %%" % (100 * pk / (lvl + 8)), 60, "s-txt", bold=True))
        o.append(T(x + 190, yy + 96, "中斷 %.1f 灰階" % pk, 22, "s-txt"))
        o.append(T(x + 190, yy + 126, "亮度 %.0f 灰階" % lvl, 22, "s-txt"))
        o.append(T(x + 24, yy + 176, "門檻 12 %% → %s" % ("當成邊，逐段追蹤" if real else "不當成邊"), 25, "s-t-ok" if real else "s-t-warn", bold=True))
        o.append(T(x + 24, yy + 214, "分區各自比" if real else "照常左右對稱比", 22, "s-txt"))
    return svg("".join(o), "真的晶片邊、暗區淡邊、縱向暗帶：用週期中斷幅度佔亮度的比例分辨")


def fig_old_edge():
    c = D["crops"]["edge_ip08_s27"]
    xs = [c["x0"] + 4 * i for i in range(len(c["col_mean"]))]
    ch = Chart(110, 90, 900, 420, c["x0"], c["x0"] + c["w"], 10, 24)
    o = [T(30, 50, "之前的做法：kernel 對每個像素自己猜「這裡是不是晶片邊」，猜是就只跟內側比", 26, "s-txt", bold=True)]
    o.append(ch.frame([6700, 6800, 6900, 7000], [10, 15, 20], ylabel="IP08 第 27 張的欄平均亮度（實測）；橫軸 = 欄位置 X"))
    o.append('<rect x="%.1f" y="%.1f" width="%.1f" height="%.1f" fill="var(--bad)" fill-opacity="0.16"/>' % (ch.px(6800), ch.y, ch.px(6866) - ch.px(6800), ch.h))
    o.append(ch.poly(list(zip(xs, c["col_mean"])), "var(--acc)", 4))
    o.append('<line x1="%.1f" y1="%.1f" x2="%.1f" y2="%.1f" stroke="var(--bad)" stroke-width="3" stroke-dasharray="10 6"/>' % (ch.px(6886), ch.y, ch.px(6886), ch.y + ch.h))
    o.append('<text x="%.1f" y="%.1f" font-size="21" font-weight="700" fill="var(--bad)">配方 ROI 右邊界 6886</text>' % (ch.px(6886) + 10, ch.y + 30))
    o.append('<text x="%.1f" y="%.1f" font-size="22" font-weight="700" fill="var(--bad)" text-anchor="middle">誤報全在這裡</text>' % (ch.px(6833), ch.y + ch.h - 20))
    o.append(T(ch.px(6745), ch.py(11.6), "內側約 14", 22, "s-txt", "m"))
    o.append(T(ch.px(6950), ch.py(21.0), "外側約 20", 22, "s-txt", "m"))
    o.append(image("edge_ip08_s27.png", 110, 600, 900, 100))
    o.append(T(110, 592, "↓ 同一段影像（已拉高對比）", 20, "s-txt2"))
    X = 1090
    o.append(rect(X, 90, 480, 250, "s-s-bad"))
    o.append(T(X + 24, 134, "出了什麼事", 24, "s-txt2"))
    for i, l in enumerate(("亮度在這裡是一個台階，", "站在台階上的正常像素", "只跟內側（較暗）比", "→ 被判成「亮點」")):
        o.append(T(X + 24, 180 + i * 38, l, 25, "s-txt", bold=(i == 3)))
    o.append(rect(X, 364, 480, 240, "s-box2"))
    o.append(T(X + 24, 408, "實測（現行 CUDA，1e79fee）", 22, "s-txt2"))
    o.append(T(X + 24, 452, "下限 8：這一張 272 顆", 26, "s-txt", bold=True))
    o.append(T(X + 24, 492, "下限 5：三張 436 / 466 / 1059 顆", 24, "s-txt"))
    o.append(T(X + 24, 532, "100% 在邊界往內 80 px、全是亮點", 23, "s-txt"))
    o.append(T(X + 24, 572, "改成一律左右對稱 → 0 顆（CPU 重現）", 23, "s-t-ok", bold=True))
    o.append(T(X, 650, "但一律對稱 → 真晶片邊內側幾乎檢不到。", 23, "s-txt"))
    o.append(T(X, 686, "→ 需要知道邊到底在哪：下一頁。", 23, "s-txt", bold=True))
    return svg("".join(o), "舊做法為什麼誤報：逐像素猜晶片邊，在亮度台階上猜錯")


def fig_e_profiles():
    o = [T(30, 46, "每 64 列一段，量 Ein(x) = 同一列上「這一欄」和「往內一個週期那一欄」差多少（Eout 同理、往外）", 25, "s-txt", bold=True)]
    items = [("ip01_edge", "IP01：真的晶片邊（Ein）", True), ("ip04_seg", "IP04：只是配方分段", False), ("ip02_band", "IP02：縱向暗帶", False)]
    for i, (name, t, real) in enumerate(items):
        p = D["e_profiles"][name]
        lvl = sorted(p["lvl"])[len(p["lvl"]) // 2]
        thr = 0.12 * (lvl + 8)
        ch = Chart(90 + i * 520, 110, 430, 360, p["x0"], p["x0"] + len(p["e"]), 0, 40)
        o.append(ch.frame([p["x0"], p["bx"], p["x0"] + len(p["e"])], [0, 10, 20, 30, 40], ylabel=t))
        o.append(ch.poly([(p["x0"] + j, v) for j, v in enumerate(p["e"])], "var(--acc)", 3.5))
        o.append(ch.hline(thr, "var(--bad)", "（亮度＋8）× 12%% = %.1f" % thr, size=19))
        pk = max(p["e"])
        cls = "s-s-ok" if real else "s-box2"
        o.append(rect(ch.x - 50, 600, 480, 110, cls))
        o.append(T(ch.x - 26, 640, "最高 %.1f 灰階（亮度 %.0f）" % (pk, lvl), 23, "s-txt"))
        o.append(T(ch.x - 26, 680, "超過門檻、長度夠 → 是邊" if real else "沒有超過門檻 → 不是邊", 23, "s-t-ok" if real else "s-txt", bold=True))
    o.append(T(40, 548, "怎麼算：每段 64 列分 8 組、每組 8 列先平均，再取 8 組的中位數（Ein、Eout 各算一份）。高門檻 = max（12% ×（亮度＋8），4 × 基準，基準＋1.5）；", 19, "s-txt"))
    o.append(T(40, 578, "基準 = 這一段 min(Ein, Eout) 的中位數。搜尋範圍：zone 邊界往外 89 px、往內 14 個週期；轉換區兩側各多留 2 欄不當鄰點。", 19, "s-txt2"))
    return svg("".join(o), "週期中斷量 E 的實測輪廓：真晶片邊遠高於門檻，配方分段與縱向暗帶都在門檻以下")


def fig_three_zone():
    c = D["crops"]["edge_ip01_s22"]
    s = 4.0
    x0, y0 = 30, 70
    t0, t1 = _edge_band()
    px, py = 25.7, 18.46
    H, W = c["h"] * s, c["w"] * s
    o = [T(30, 44, "知道邊在哪以後：每個像素只跟「同一區」的鄰點比（疊在真實影像上，放大 4 倍）", 24, "s-txt2"),
         image("edge_ip01_s22.png", x0, y0, W, H)]
    xa, xb = x0 + (t0 - c["x0"]) * s, x0 + (t1 + 1 - c["x0"]) * s
    o.append(cline(xa, y0, xa, y0 + H, MAG, 3) + cline(xb, y0, xb, y0 + H, MAG, 3))
    # ③ 圖樣：靠邊的像素 → 外側 3 個鄰點落在 dummy / 空白（無效）→ 改用內側第 4–6 個
    cx, cy = xb + 0.55 * px * s, y0 + 38 * s
    for k in (1, 2, 3):
        o.append(ring(cx + k * px * s, cy, 12, YEL))
        xx = cx - k * px * s
        if xx > x0 + 10:
            o.append(cline(xx - 11, cy - 11, xx + 11, cy + 11, RED, 5) + cline(xx - 11, cy + 11, xx + 11, cy - 11, RED, 5))
    for k in (4, 5, 6):
        if cx + k * px * s < x0 + W - 6:
            o.append(ring(cx + k * px * s, cy, 12, GRN))
    o.append(ring(cx, cy, 14, RED, 4.5))
    o.append(OT(cx + 2 * px * s, cy - 26, "內側 3 點照用", 21, YEL, "m"))
    o.append(OT(cx + 5 * px * s - 20, cy + 44, "外側無效 → 改用內側第 4–6 個", 21, GRN, "m"))
    # ② dummy：同欄上下比
    dx, dy = (xa + xb) / 2, y0 + H / 2 + 10 * s
    for k in (-3, -2, -1, 1, 2, 3):
        yy = dy + k * py * s
        if y0 + 8 < yy < y0 + H - 8:
            o.append(ring(dx, yy, 12, CYA))
    o.append(ring(dx, dy, 14, RED, 4.5))
    o.append(OT(dx, y0 + H - 14, "上下比", 22, CYA, "m"))
    # ① 空白：往外比
    bx, by = xa - 22 * s, y0 + 120 * s
    for k in (1, 2, 3):
        if bx - k * px * s > x0 + 6:
            o.append(ring(bx - k * px * s, by, 12, YEL))
    o.append(ring(bx, by, 14, RED, 4.5))
    o.append(OT(bx - 1.5 * px * s, by - 26, "往外比", 22, YEL, "m"))
    X = 1340
    cards = [("s-box", "① 空白區", ["只跟空白比", "（往外 1–6 個週期）"]), ("s-s-lower", "② dummy 欄", ["左右沒有同類 →", "同欄上下 ±1–3 個 L", "L = 該欄自找 6–26 px"]),
             ("s-s-ok", "③ 圖樣", ["落到別區的鄰點不用，", "改用另一側", "第 4–6 個週期"]), ("s-box2", "配方分段", ["外面還是同一片圖樣", "→ 照常左右對稱"])]
    for i, (cls, t, ls) in enumerate(cards):
        yy = 60 + i * 168
        o.append(rect(X, yy, 240, 154, cls))
        o.append(T(X + 18, yy + 38, t, 24, "s-txt", bold=True))
        for j, l in enumerate(ls):
            o.append(T(X + 18, yy + 72 + j * 28, l, 19, "s-txt"))
    return svg("".join(o), "動態 ROI 分三區：空白只跟空白比、dummy 欄上下比、圖樣只跟圖樣比")


def fig_fp():
    E = EVAL
    ch = Chart(110, 100, 860, 480, 0, 4, 0, 90)
    o = [T(30, 50, "TGT_G、全部台同一組參數、配方 ROI：每張平均報幾顆（已知誤判 0 / 81 都沒被報）", 25, "s-txt", bold=True)]
    o.append(ch.frame([], [0, 20, 40, 60, 80], ylabel="每張平均顆數（越低越好）"))
    for i, f in enumerate(E["floors"]):
        xa, xb = ch.px(i + 0.32), ch.px(i + 0.68)
        a, b = E["cuda_fp"][i], E["dyn_fp"][i]
        o.append('<rect x="%.1f" y="%.1f" width="70" height="%.1f" fill="var(--bad)" rx="5"/>' % (xa - 35, ch.py(a), ch.py(0) - ch.py(a)))
        o.append(T(xa, ch.py(a) - 10, "%.1f" % a, 26, "s-txt", "m", True))
        o.append('<rect x="%.1f" y="%.1f" width="70" height="%.1f" fill="var(--ok)" rx="5"/>' % (xb - 35, min(ch.py(b), ch.py(0) - 4), max(ch.py(0) - ch.py(b), 4)))
        o.append(T(xb, ch.py(b) - 12, "%.1f" % b, 26, "s-t-ok", "m", True))
        o.append(T(ch.px(i + 0.5), ch.y + ch.h + 36, "雜訊下限 %d" % f, 23, "s-txt2", "m"))
    o.append('<rect x="130" y="640" width="30" height="24" fill="var(--bad)" rx="4"/>' + T(170, 660, "前一版 CUDA（1e79fee，ip 實測）", 22, "s-txt"))
    o.append('<rect x="560" y="640" width="30" height="24" fill="var(--ok)" rx="4"/>' + T(600, 660, "動態 ROI（CUDA aeefef8，ip 實測）", 22, "s-txt"))
    X = 1040
    o.append(rect(X, 100, 520, 250, "s-box2"))
    o.append(T(X + 24, 144, "IP08（暗區）第 22 / 25 / 27 張，下限 4", 23, "s-txt2"))
    o.append(T(X + 24, 200, "%d / %d / %d 顆" % tuple(E["ip08_cuda"]), 36, "s-t-bad", bold=True))
    o.append(arrow(X + 60, 222, X + 60, 262, "var(--ink2)", 4))
    o.append(T(X + 24, 314, "%d / %d / %d 顆" % tuple(E["ip08_dyn"]), 36, "s-t-ok", bold=True))
    o.append(rect(X, 374, 520, 286, "s-s-warn"))
    o.append(T(X + 24, 418, "為什麼一定要追邊", 26, "s-t-warn", bold=True))
    for i, l in enumerate(("IP01 第 26 / 28 張：dummy 落在 ROI 內", "一律左右對稱：230 / 247 顆（全是暗點）", "動態 ROI：2 / 1 顆", "必抓 13 顆中有 1 顆兩邊都漏", "（IP04 第 25 張，只有 1 個像素過門檻）。")):
        o.append(T(X + 24, 462 + i * 38, l, 23, "s-txt"))
    return svg("".join(o), "誤報比較：前一版 CUDA 每張 17.8 到 83.3 顆，動態 ROI 實測 0.6 到 1.1 顆")


def fig_inject():
    E = EVAL
    ch = Chart(110, 100, 970, 470, 0, 4, 0, 105)
    o = [T(30, 50, "在真實影像上植入缺陷（IP01 四張，雜訊下限 5、對比 0.3）：抓到幾成", 25, "s-txt", bold=True)]
    o.append(ch.frame([], [0, 25, 50, 75, 100], ylabel="檢出率（%）"))
    cols = ("var(--bad)", "var(--ok)", "var(--ink3)")
    for i, (reg, size, a, b, m) in enumerate(E["inject"]):
        for j, v in enumerate((a, b, m)):
            xx = ch.px(i + 0.24 + j * 0.26)
            o.append('<rect x="%.1f" y="%.1f" width="56" height="%.1f" fill="%s" rx="5"/>' % (xx - 28, ch.py(v), ch.py(0) - ch.py(v), cols[j]))
            o.append(T(xx, ch.py(v) - 9, "%g" % v, 22, "s-txt", "m", True))
        o.append(T(ch.px(i + 0.5), ch.y + ch.h + 34, reg, 22, "s-txt", "m", True))
        o.append(T(ch.px(i + 0.5), ch.y + ch.h + 64, size, 22, "s-txt2", "m"))
    for j, lab in enumerate(("固定 ROI ＋ 左右對稱", "動態 ROI（dummy 欄用上下比）", "圖樣中間（對照）")):
        o.append('<rect x="%.1f" y="668" width="30" height="24" fill="%s" rx="4"/>' % (130 + j * 370, cols[j]) + T(170 + j * 370, 688, lab, 22, "s-txt"))
    X = 1170
    o.append(rect(X, 100, 400, 210, "s-s-ok"))
    o.append(T(X + 24, 144, "邊緣追上中間", 28, "s-txt", bold=True))
    o.append(T(X + 24, 190, "最外 3 個週期：61% → 97%", 24, "s-txt"))
    o.append(T(X + 24, 228, "dummy 欄：11% → 97%", 24, "s-txt"))
    o.append(T(X + 24, 270, "（3×3、對比 0.3）", 21, "s-txt2"))
    o.append(rect(X - 30, 330, 460, 240, "s-s-warn"))
    o.append(T(X - 6, 374, "進行中 / 限制", 26, "s-t-warn", bold=True))
    for i, l in enumerate(("CPU 原型、只測 IP01。", "植入以外多報的顆數（4 張合計）：", "固定 ROI ＋ 對稱約 215；動態 ROI 1–5；", "加上 dummy 上下比 2–13。")):
        o.append(T(X - 6, 416 + i * 36, l, 21, "s-txt"))
    return svg("".join(o), "邊緣植入檢出率：動態 ROI 讓圖樣最外三個週期與 dummy 欄追上圖樣中間")


PARITY = [("A", "主程式、上位機命令、對位、結果", 84, 17, 33, 12, 21, 1), ("B", "CUDA 演算法、配方每個欄位", 91, 11, 37, 27, 12, 4),
          ("C", "設定、設定編輯器", 165, 23, 33, 18, 91, 0), ("D", "取像、工具、log、部署", 67, 30, 13, 6, 15, 3)]


def fig_parity():
    o = [T(30, 50, "2026-12-06 逐項對照舊版 PrjCfAoi 原始碼：共 407 項（下圖是對照當時的狀態）", 25, "s-txt", bold=True)]
    cols = [("已有", "var(--ok)"), ("部分", "var(--warn)"), ("缺", "var(--bad)"), ("不需要", "var(--line2)"), ("待確認", "var(--upper)")]
    x0, wmax = 520, 1030
    for i, (g, name, tot, *vals) in enumerate(PARITY):
        y = 110 + i * 120
        o.append(T(30, y + 34, g, 40, "s-txt", bold=True))
        o.append(T(84, y + 22, name, 23, "s-txt"))
        o.append(T(84, y + 54, "%d 項" % tot, 22, "s-txt2"))
        x = x0
        for (lab, col), v in zip(cols, vals):
            w = v / 165.0 * wmax
            if v:
                o.append('<rect x="%.1f" y="%.1f" width="%.1f" height="64" fill="%s"/>' % (x, y, w, col))
                if w > 34:
                    o.append('<text x="%.1f" y="%.1f" font-size="24" font-weight="700" text-anchor="middle" fill="%s">%d</text>' % (
                        x + w / 2, y + 42, "var(--ink)" if lab == "不需要" else "#fff", v))
            x += w
    for j, (lab, col) in enumerate(cols):
        o.append('<rect x="%.1f" y="610" width="30" height="24" fill="%s" rx="4"/>' % (x0 + j * 200, col) + T(x0 + 40 + j * 200, 630, lab, 22, "s-txt"))
    o.append(T(30, 690, "合計：已有 81、部分 116、缺 63、不需要 139（多為死碼）、待確認 8。明細：docs/review/legacy_parity_2026-12-06/", 22, "s-txt2"))
    return svg("".join(o), "舊版與新版 407 項功能對照總覽")


def _old_fig_speed():
    E = EVAL
    ch = Chart(330, 110, 1000, 380, 0, 12, 0, 4)
    o = [T(30, 50, "每張影像的 GPU 處理時間（ip 實測，DGX Spark GB10）", 26, "s-txt", bold=True)]
    o.append(rect(ch.x, ch.y, ch.w, ch.h, "s-box2", 4))
    for v in (0, 2, 4, 6, 8, 10, 12):
        o.append(line(ch.px(v), ch.y, ch.px(v), ch.y + ch.h, "s-hair"))
        o.append(T(ch.px(v), ch.y + ch.h + 32, "%d ms" % v, 21, "s-txt2", "m"))
    rows = [("RowStat 全部開", E["speed_roi"][1], "%.2f ms" % E["speed_roi"][1], "var(--ok)", "動態 ROI ＋ 相位否決，TGT_G"),
            ("其中 3×3 平滑 kernel", E["k_prep"], "%.2f ms" % E["k_prep"], "var(--acc)", "整張一個 ROI"),
            ("其中 RowStat kernel", E["k_rowstat"], "%.2f ms" % E["k_rowstat"], "var(--acc)", "整張一個 ROI"),
            ("DIV（對照，2026-06）", 7.4, "約 7.4 ms", "var(--ink3)", "正常面板、個位數缺陷")]
    for i, (lab, v, txt, col, note) in enumerate(rows):
        yy = ch.y + 26 + i * 88
        o.append(T(ch.x - 16, yy + 30, lab, 24, "s-txt", "e", True))
        o.append(T(ch.x - 16, yy + 60, note, 20, "s-txt2", "e"))
        o.append('<rect x="%.1f" y="%.1f" width="%.1f" height="44" fill="%s" rx="5"/>' % (ch.x, yy, ch.px(v) - ch.x, col))
        o.append(T(ch.px(v) + 14, yy + 32, txt, 26, "s-txt", bold=True))
    o.append('<line x1="%.1f" y1="%.1f" x2="%.1f" y2="%.1f" stroke="var(--bad)" stroke-width="4" stroke-dasharray="12 7"/>' % (ch.px(E["tt"]), ch.y - 20, ch.px(E["tt"]), ch.y + ch.h))
    o.append('<text x="%.1f" y="%.1f" font-size="24" font-weight="700" fill="var(--bad)" text-anchor="middle">TT 上限 10 ms</text>' % (ch.px(E["tt"]), ch.y - 30))
    cards = [("s-s-ok", "為什麼快", ["只讀同一列附近的記憶體", "99.9% 的像素看 2 個鄰點就跳出", "候選像素直接下載，免整張連通標記"]),
             ("s-box2", "產線條件", ["L8B 55 台相機，分 28 / 27 給上ip、下ip", "每張要在 10 ms 內做完", "（原本的預算是 17 ms）"]),
             ("s-s-warn", "補充", ["不找邊（一律對稱）2.28 ms，追邊只多 0.12", "整張一個 ROI（沒配方的台）約 3.3–3.6 ms", "第一版追邊曾到 7.9 ms（分段也找邊），已改"])]
    for i, (cls, t, ls) in enumerate(cards):
        x = 30 + i * 520
        o.append(rect(x, 560, 500, 164, cls))
        o.append(T(x + 24, 600, t, 25, "s-txt", bold=True))
        for j, l in enumerate(ls):
            o.append(T(x + 24, 636 + j * 30, l, 21, "s-txt"))
    return svg("".join(o), "速度：RowStat 加動態 ROI，配方 ROI 實測 2.40 到 2.42 毫秒，TT 上限 10 毫秒")


def fig_truthcount():
    o = [T(30, 50, "標準答案：先定義「對」是什麼，之後每次改演算法都跟它比", 26, "s-txt", bold=True)]
    models = [("T550QVN10_TGT_G", 13, 8, 81, "13 顆必抓：Addis 確認 / 舊機台報告 / 自建中明顯的"),
              ("T550QVN10_TGT_PS", 3, 1, 7, "自建（參考偵測器 ＋ 目視判定）"),
              ("T320XVN04_XG_PS", 0, 0, 128, "可比對範圍內沒有真缺陷 → 檢出率改用植入缺陷量")]
    for i, (m, a, b, f, note) in enumerate(models):
        y = 90 + i * 150
        o.append(rect(30, y, 1540, 134, "s-box"))
        o.append(T(54, y + 46, m, 28, "s-txt", bold=True))
        o.append(T(54, y + 92, note, 21, "s-txt2"))
        for j, (lab, v, cls) in enumerate((("必抓（A）", a, "s-s-ok"), ("弱缺陷（B，只統計）", b, "s-s-info"), ("已知誤判（不得再報）", f, "s-s-warn"))):
            x = 800 + j * 256
            o.append(rect(x, y + 16, 240, 102, cls))
            o.append(T(x + 120, y + 62, str(v), 40, "s-txt", "m", True))
            o.append(T(x + 120, y + 98, lab, 20, "s-txt2", "m"))
    o.append(_flow([("標準答案淘汰", ["漏抓必抓的 → 淘汰", "報出已知誤判 → 記錄"]), ("誤報上限", ["每張平均超過 30 顆", "→ 淘汰"]),
                    ("速度", ["每張超過 10 ms", "→ TT 不合規"]), ("植入檢出率", ["真實影像上植入", "2×2、3×3 缺陷"])], 560, h=160))
    return svg("".join(o), "三個型號的標準答案數量與評測流程")


# ══════════════════════════════════════════════════ 動畫（SVG ＋ CSS；prefers-reduced-motion 時靜止 = 完整的最後一格）
KF = {}          # keyframes 名稱 → CSS（main() 會加進樣式）


def _kf(name, stops):
    KF[name] = "@keyframes %s{%s}" % (name, "".join("%s%%{%s}" % (("%.2f" % p).rstrip("0").rstrip("."), v) for p, v in stops))
    return name


def kf_slot(a, b, lo=0.18):
    """只在 a%–b% 這段亮起來，其他時間變淡（靜止時 = 全亮）。"""
    st = []
    if a > 0:
        st += [(0, "opacity:%s" % lo), (max(a - 2, 0), "opacity:%s" % lo)]
    st += [(a, "opacity:1"), (b, "opacity:1")]
    if b < 100:
        st += [(min(b + 2, 100), "opacity:%s" % lo), (100, "opacity:%s" % lo)]
    return _kf("an-s-%d-%d" % (a, b), st)


def kf_in(a):
    """a% 之後才出現並留到最後（靜止時 = 出現）。"""
    return _kf("an-in-%d" % a, [(0, "opacity:0"), (max(a - 3, 0), "opacity:0"), (a, "opacity:1"), (100, "opacity:1")])


def an(name, dur=14, extra=""):
    return ' class="an" style="animation:%s %ss linear infinite;%s"' % (name, dur, extra)


def G(inner, attrs=""):
    return "<g%s>%s</g>" % (attrs, inner)


def sub_image(name, x, y, w, h, sx, sy, sw, sh):
    """只顯示影像的一塊（來源座標 sx, sy, sw, sh）。"""
    return ('<svg x="%.1f" y="%.1f" width="%.1f" height="%.1f" viewBox="%s %s %s %s" preserveAspectRatio="none">'
            '<image href="%s" x="0" y="0" width="%s" height="%s" preserveAspectRatio="none" style="image-rendering:pixelated"/></svg>') % (
        x, y, w, h, sx, sy, sw, sh, data_uri(name), _img_size(name)[0], _img_size(name)[1])


_sz = {}


def _img_size(name):
    if name not in _sz:
        import struct
        raw = open(os.path.join(ASSETS, name), "rb").read(32)
        _sz[name] = struct.unpack(">II", raw[16:24])          # PNG IHDR
    return _sz[name]


def check(x, y, r=22, ok=True):
    return ('<circle cx="%.1f" cy="%.1f" r="%d" fill="var(--%s)"/>'
            '<path d="M%.1f,%.1f l%.1f,%.1f l%.1f,%.1f" fill="none" stroke="#fff" stroke-width="5" stroke-linecap="round" stroke-linejoin="round"/>') % (
        x, y, r, "ok" if ok else "bad", x - r * 0.5, y + 1, r * 0.38, r * 0.38, r * 0.68, -r * 0.76)


def cross(x, y, r=13, w=6):
    return cline(x - r, y - r, x + r, y + r, RED, w) + cline(x - r, y + r, x + r, y - r, RED, w)


def fig_anim_rowstat():
    b = D["rowstat_example"]
    c = b["crop"]
    DUR = 16
    s = 5.0
    x0, y0 = 30, 64
    o = [image("rowstat_example.png", x0, y0, c["w"] * s, c["h"] * s)]
    cx = x0 + (b["x"] - c["x0"] + 0.5) * s
    cy = y0 + (b["y"] - c["y0"] + 0.5) * s
    ks = (-3, -2, -1, 1, 2, 3)
    rings = "".join(ring(cx + k * b["pitch"] * s, cy, 14, YEL, 4) for k in ks) + cline(x0, cy, x0 + c["w"] * s, cy, YEL, 1.5, "6 6")
    o.append(G(rings, an(kf_slot(0, 24, 0.35), DUR)))
    o.append(ring(cx, cy, 17, RED, 5))
    # 步驟條
    steps = [("① 取同一列的 6 個鄰點", 0, 24), ("② 由小排到大", 24, 46), ("③ 取第 2 小 / 第 2 大", 46, 62), ("④ 三個條件都過才算", 62, 100)]
    for i, (t, a, e) in enumerate(steps):
        yy = 70 + i * 58
        o.append(G(rect(1180, yy, 390, 48, "s-s-acc", 24) + T(1204, yy + 33, t, 24, "s-txt", bold=True), an(kf_slot(a, e, 0.3), DUR)))
    # 六個數值方塊：靜止 = 排好序；動畫開頭在「原本的左右位置」
    bw, gap, bx0, by = 150, 20, 60, 330
    order = sorted(range(6), key=lambda i: b["nb"][i])          # 排序後第 j 格放的是原本第 order[j] 個鄰點
    o.append(T(bx0, by - 16, "6 個鄰點的灰階（3×3 平滑後的實際數字）", 22, "s-txt2"))
    for j, src in enumerate(order):
        dx = (src - j) * (bw + gap)
        name = _kf("an-mv-%d" % (dx), [(0, "transform:translateX(%dpx)" % dx), (24, "transform:translateX(%dpx)" % dx), (42, "transform:translateX(0px)"), (100, "transform:translateX(0px)")])
        box = rect(bx0 + j * (bw + gap), by, bw, 96, "s-box2") + T(bx0 + j * (bw + gap) + bw / 2, by + 56, "%.1f" % b["nb"][src], 38, "s-txt", "m", True) + \
            T(bx0 + j * (bw + gap) + bw / 2, by + 86, "%+d 個週期" % ks[src], 19, "s-txt2", "m")
        o.append(G(box, an(name, DUR)))
    # 中心
    ccx = bx0 + 6 * (bw + gap) + 60
    o.append(rect(ccx, by, bw + 20, 96, "s-s-bad") + T(ccx + (bw + 20) / 2, by + 56, "%.1f" % b["c"], 38, "s-txt", "m", True) + T(ccx + (bw + 20) / 2, by + 86, "中心像素", 19, "s-t-bad", "m", True))
    # ③ 第 2 小 / 第 2 大
    hl = ""
    for j, lab in ((1, "第 2 小"), (4, "第 2 大")):
        xx = bx0 + j * (bw + gap)
        hl += '<rect x="%.1f" y="%.1f" width="%d" height="108" rx="12" fill="none" stroke="var(--acc)" stroke-width="6"/>' % (xx - 6, by - 6, bw + 12)
        hl += T(xx + bw / 2, by + 136, lab, 24, "s-t-acc", "m", True)
    hl += T(ccx - 20, by + 136, "d = %.1f − %.1f = %.1f（暗）" % (b["sorted"][1], b["c"], b["d"]), 26, "s-txt", bold=True)
    o.append(G(hl, an(kf_in(48), DUR)))
    # ④ 三個條件
    floor, R, K = 3, 0.10, 2.0      # 程式預設下限 max(3, 5σ)（這裡以 3 示意）
    conds = [("雜訊下限 max(3, 5σ)", "%.1f ≥ %d（5σ 較大時用 5σ）" % (b["d"], floor)), ("相對對比", "%.1f ≥ %.2f ×（%.1f + 8）= %.1f" % (b["d"], R, b["med"], R * (b["med"] + 8))),
             ("鄰點一致", "%.1f ≥ %g ×（%.1f + 1）= %.1f" % (b["d"], K, b["spread"], K * (b["spread"] + 1)))]
    for i, (n, t) in enumerate(conds):
        xx = 60 + i * 510
        o.append(G(rect(xx, 520, 480, 96, "s-box") + T(xx + 24, 560, n, 24, "s-txt", bold=True) + T(xx + 24, 596, t, 22, "s-txt") + check(xx + 436, 568), an(kf_in(64 + i * 9), DUR)))
    o.append(G(rect(60, 640, 1500, 70, "s-s-bad") + T(810, 686, "三個都過 → 這個像素是缺陷（暗點）", 30, "s-txt", "m", True), an(kf_in(90), DUR)))
    return svg("".join(o), "RowStat 逐步動畫：取 6 個鄰點、排序、取第 2 小與第 2 大、三個條件")


def _t320_pitch():
    e = sorted(D["pitch_tables"]["T320"].items())[0][1]
    return e["fit"][0] * 0.25 + e["fit"][1] * 0.5 + e["fit"][2]


def fig_anim_pitch():
    c = D["crops"]["pattern_ip04_s22"]
    px = c["pitch_x"]
    DUR = 12
    s = 6.0
    x0, y0, rows = 20, 96, 46
    o = [T(20, 40, "真實影像（放大 6 倍）：綠線 = 實際週期 %.2f px；紅線 = 配方寫的整數 26 px。每多一個週期，就多差 %.2f px" % (px, 26 - px), 23, "s-txt2"),
         sub_image("pattern_ip04_s22.png", x0, y0, c["w"] * s, rows * s, 0, 52, c["w"], rows)]
    ref = 9.0
    N = 9
    for k in range(N + 1):
        xg, xr = x0 + (ref + k * px) * s, x0 + (ref + k * 26) * s
        o.append(cline(xg, y0 - 8, xg, y0 + rows * s + 8, GRN, 3))
        o.append(cline(xr, y0 - 26, xr, y0 + rows * s * 0.42, RED, 3, "8 5"))
        if k in (3, 6, 9):
            o.append(OT(xr + 6, y0 - 12, "差 %.2f px" % (k * (26 - px)), 21, RED))
    # 逐格移動的框
    stops = []
    for k in range(N + 1):
        stops += [(k * 100.0 / (N + 1), "transform:translateX(%.1fpx)" % (k * px * s)), ((k + 1) * 100.0 / (N + 1) - 0.01, "transform:translateX(%.1fpx)" % (k * px * s))]
    nm = _kf("an-hop-x", stops)
    o.append('<rect x="%.1f" y="%.1f" width="%.1f" height="%.1f" rx="6" fill="%s" fill-opacity="0.16" stroke="%s" stroke-width="3"%s/>' % (
        x0 + (ref - 3) * s, y0 - 4, 9 * s, rows * s + 8, YEL, YEL, an(nm, DUR, "transform:translateX(%.1fpx);" % (3 * px * s))))
    # 下方：累積錯位長條
    p320 = _t320_pitch()
    ch = Chart(110, 440, 900, 230, 0.4, 6.6, 0, 3.0)
    o.append(ch.frame([1, 2, 3, 4, 5, 6], [0, 1, 2, 3], xlabel="往旁邊數第幾個週期", ylabel="用整數週期時，取樣點離正確位置多遠（px）"))
    for k in range(1, 7):
        for j, (err, col) in enumerate((((26 - px) * k, "var(--acc)"), ((p320 - 41) * k, "var(--warn)"))):
            xx = ch.px(k) - 34 + j * 40
            o.append('<rect x="%.1f" y="%.1f" width="32" height="%.1f" fill="%s" rx="3"/>' % (xx, ch.py(err), ch.py(0) - ch.py(err), col))
            o.append(T(xx + 16, ch.py(err) - 6, "%.1f" % err, 17, "s-txt", "m"))
    o.append(ch.hline(1.0, "var(--bad)"))
    o.append('<text x="%.1f" y="%.1f" font-size="19" font-weight="700" fill="var(--bad)">1 px</text>' % (ch.x + ch.w + 8, ch.py(1.0) + 6))
    o.append('<rect x="%.1f" y="%.1f" width="%.1f" height="%.1f" fill="var(--ok)" fill-opacity="0.12"/>' % (ch.px(0.5), ch.y, ch.px(3.5) - ch.px(0.5), ch.h))
    o.append(T(ch.px(2), ch.y + 24, "RowStat 用到 ±1 – ±3", 20, "s-t-ok", "m", True))
    X = 1070
    o.append('<rect x="%d" y="446" width="26" height="20" fill="var(--acc)"/>' % X + T(X + 36, 464, "T550：寫 26、實際 %.2f" % px, 22, "s-txt"))
    o.append('<rect x="%d" y="482" width="26" height="20" fill="var(--warn)"/>' % X + T(X + 36, 500, "T320：寫 41、實際 %.2f" % p320, 22, "s-txt"))
    o.append(T(X, 530, "紅虛線 = 差 1 px：2×2 的缺陷已經對錯一半", 20, "s-t-bad", bold=True))
    o.append(rect(X, 548, 500, 168, "s-s-ok"))
    o.append(T(X + 22, 586, "解法", 22, "s-txt2"))
    o.append(T(X + 22, 624, "週期用小數，鄰點用內插取值", 27, "s-txt", bold=True))
    o.append(T(X + 22, 660, "週期存 Q16（1/65536 px）；內插權重 8 bit（1/256）", 21, "s-txt"))
    o.append(T(X + 22, 694, "→ 不必在附近搜尋「最像的位置」", 21, "s-txt"))
    return svg("".join(o), "非整數週期為什麼會慢慢錯位：每多一個週期就多差一點，T320 到第三個週期已超過一個像素")


def _slice_edge():
    """每張的晶片邊內緣（各段中位數）；沒資料的張用前後內插。"""
    tr = D["edge_track"]["IP01"]
    med = {}
    for s, e in tr.items():
        if e:
            v = sorted(t1 for _, t1 in e)
            med[int(s)] = v[len(v) // 2]
    out = {}
    ks = sorted(med)
    for s in range(1, 29):
        if s in med:
            out[s] = med[s]
        else:
            lo = max(k for k in ks if k < s)
            hi = min(k for k in ks if k > s)
            out[s] = med[lo] + (med[hi] - med[lo]) * (s - lo) / (hi - lo)
    return out


def fig_anim_snake():
    ed = _slice_edge()
    DUR = 16
    X0, X1 = 3480, 3720
    sc = 2.5
    bx, by, bw, bh = 40, 110, (X1 - X0) * sc, 400
    stat = 22                                               # 靜止時顯示第 22 張
    o = [T(40, 44, "相機視野的一小段（示意；位置是實測）：玻璃往前走，晶片邊在畫面裡慢慢往右移", 24, "s-txt", bold=True)]
    o.append('<clipPath id="snk"><rect x="%d" y="%d" width="%d" height="%d" rx="8"/></clipPath>' % (bx, by, bw, bh))
    o.append(rect(bx, by, bw, bh, "s-box2", 8))
    # 會動的部分：dummy（粉紅）＋ 圖樣（直條）；畫在「邊 = X0」的位置，再用 translate 移到實測位置
    mv = '<rect x="%d" y="%d" width="%.1f" height="%d" fill="%s" fill-opacity="0.55"/>' % (bx - 38 * sc, by, 38 * sc, bh, MAG)
    for i in range(14):
        mv += '<rect x="%.1f" y="%d" width="%.1f" height="%d" fill="var(--ink2)"/>' % (bx + i * 25.7 * sc + 6, by, 25.7 * sc - 12, bh)
    stops = [((s - 1) * 100.0 / 27, "transform:translateX(%.1fpx)" % ((ed[s] - X0) * sc)) for s in range(1, 29)]
    nm = _kf("an-snake", stops)
    o.append('<g clip-path="url(#snk)">' + G(mv, an(nm, DUR, "transform:translateX(%.1fpx);" % ((ed[stat] - X0) * sc))) + "</g>")
    for x, lab, sl in ((3564, "配方 ROI 3564", "第 1–14 張用"), (3618, "配方 ROI 3618", "第 15–28 張用")):
        xx = bx + (x - X0) * sc
        o.append(cline(xx, by - 34, xx, by + bh + 10, RED, 3.5, "10 7"))
        o.append('<text x="%.1f" y="%d" font-size="20" font-weight="700" fill="var(--bad)" text-anchor="%s">%s</text>' % (xx + (-8 if x == 3564 else 8), by - 14, "end" if x == 3564 else "start", lab))
        o.append('<text x="%.1f" y="%d" font-size="18" fill="var(--bad)" text-anchor="%s">%s</text>' % (xx + (-8 if x == 3564 else 8), by + bh + 30, "end" if x == 3564 else "start", sl))
    o.append(T(bx + 14, by + bh - 16, "空白", 22, "s-txt2"))
    o.append('<text x="%.1f" y="%d" font-size="21" font-weight="700" fill="var(--lower)">粉紅 = dummy 欄；深色直條 = 圖樣</text>' % (bx, by + bh + 74))
    o.append(T(bx, by + bh + 110, "ROI 是固定的，邊卻一直在動：有時 dummy 在 ROI 外，有時在 ROI 裡。", 22, "s-txt"))
    # 右：軌跡 ＋ 同步移動的游標
    tr = D["edge_track"]["IP01"]
    pts = []
    for s in sorted(tr, key=int):
        e = tr[s]
        if e:
            pts += [(int(s) + b / len(e), t1) for b, (t0, t1) in enumerate(e)]
    ch = Chart(790, 110, 760, 400, 1, 29, 3520, 3700)
    o.append(ch.frame([1, 5, 10, 15, 20, 25, 29], [3550, 3600, 3650, 3700], xlabel="第幾張", ylabel="晶片邊的 X 位置（每 64 列量一次，實測）"))
    o.append(ch.dots(pts, "var(--acc)", 2.4))
    o.append('<line x1="%.1f" y1="%.1f" x2="%.1f" y2="%.1f" stroke="var(--bad)" stroke-width="2.5" stroke-dasharray="10 6"/>' % (ch.px(1), ch.py(3564), ch.px(14), ch.py(3564)))
    o.append('<line x1="%.1f" y1="%.1f" x2="%.1f" y2="%.1f" stroke="var(--bad)" stroke-width="2.5" stroke-dasharray="10 6"/>' % (ch.px(15), ch.py(3618), ch.px(29), ch.py(3618)))
    nm2 = _kf("an-cursor", [(0, "transform:translateX(0px)"), (100, "transform:translateX(%.1fpx)" % (ch.px(28) - ch.px(1)))])
    o.append('<g%s><line x1="%.1f" y1="%d" x2="%.1f" y2="%d" stroke="%s" stroke-width="4"/><circle cx="%.1f" cy="%d" r="9" fill="%s"/></g>' % (
        an(nm2, DUR, "transform:translateX(%.1fpx);" % (ch.px(stat) - ch.px(1))), ch.px(1), ch.y, ch.px(1), ch.y + ch.h, "var(--warn)", ch.px(1), ch.y, "var(--warn)"))
    lo, hi = min(p_[1] for p_ in pts), max(p_[1] for p_ in pts)
    o.append(rect(790, 600, 760, 110, "s-s-warn"))
    o.append(T(814, 644, "28 張：X %d → %d（差 %d px）；單張內再蛇行十幾 px" % (lo, hi, hi - lo), 24, "s-txt", bold=True))
    o.append(T(814, 684, "橘線 = 左圖現在是第幾張（靜止時停在第 %d 張）" % stat, 21, "s-txt2"))
    return svg("".join(o), "蛇行與面板歪斜讓晶片邊在畫面裡移動，固定的配方 ROI 對不準")


def fig_anim_scan():
    sc = D["scan"]
    DUR = 12
    s = 2.1
    x0, y0 = 60, 66
    W, H = sc["w"] * s, sc["h"] * s
    nb = len(sc["bands"])
    bh = H / nb
    o = [T(60, 40, "真實影像（IP01 第 %d 張，列 %d–%d；每 64 列一段）" % (sc["slice"], sc["y0"], sc["y0"] + sc["h"]), 22, "s-txt2"),
         image("scan_ip01_s22.png", x0, y0, W, H)]
    for i, b in enumerate(sc["bands"]):
        yy = y0 + i * bh
        a, e = i * 100 // nb, (i + 1) * 100 // nb
        o.append(line(x0, yy, x0 + W, yy, "s-thin"))
        xa, xb = x0 + (b["t0"] - sc["x0"]) * s, x0 + (b["t1"] + 1 - sc["x0"]) * s
        marks = cline(xb, yy + 4, xb, yy + bh - 4, CYA, 6) + cline(xa, yy + 4, xa, yy + bh - 4, MAG, 4) + OT(xb + 10, yy + bh / 2 + 8, "內緣 X %d" % b["t1"], 22, CYA)
        o.append(G(marks, an(kf_slot(a, e, 0.45), DUR)))
        o.append('<rect x="%.1f" y="%.1f" width="%.1f" height="%.1f" fill="%s" fill-opacity="0.14" stroke="%s" stroke-width="4"%s/>' % (
            x0 - 6, yy, W + 12, bh, YEL, YEL, an(kf_slot(a, e, 0.0), DUR, "opacity:0;")))
        o.append(T(x0 - 14, yy + bh / 2 + 8, "第 %d 段" % b["b"], 20, "s-txt2", "e"))
    o.append(T(x0, y0 + H + 34, "黃框 = 正在量的那一段；青線 = 這一段量到的圖樣內緣", 21, "s-txt2"))
    # 中：這一段的 E 輪廓（實測）
    p = D["e_profiles"]["ip01_edge"]
    lvl = sorted(p["lvl"])[len(p["lvl"]) // 2]
    thr = 0.12 * (lvl + 8)
    ch = Chart(560, 110, 560, 330, p["x0"], p["x0"] + len(p["e"]), 0, 40)
    o.append(ch.frame([p["x0"], p["bx"], p["x0"] + len(p["e"])], [0, 10, 20, 30, 40], ylabel="每一段都量：這一欄和往內一個週期那一欄差多少"))
    o.append(ch.poly([(p["x0"] + j, v) for j, v in enumerate(p["e"])], "var(--acc)", 3.5))
    o.append(ch.hline(thr, "var(--bad)", "門檻（12%% 項）%.1f" % thr, size=20))
    hi_x = [p["x0"] + j for j, v in enumerate(p["e"]) if v > thr]
    if hi_x:
        o.append('<rect x="%.1f" y="%.1f" width="%.1f" height="%.1f" fill="%s" fill-opacity="0.18"/>' % (ch.px(hi_x[0]), ch.y, ch.px(hi_x[-1]) - ch.px(hi_x[0]), ch.h, MAG))
        o.append(T((ch.px(hi_x[0]) + ch.px(hi_x[-1])) / 2, ch.y + 28, "週期在這裡中斷", 20, "s-txt", "m", True))
        o.append(arrow(ch.px(hi_x[-1]) + 70, ch.y + 90, ch.px(hi_x[-1]) + 4, ch.y + 150, "var(--acc)", 3))
        o.append(T(ch.px(hi_x[-1]) + 76, ch.y + 84, "內端 = 圖樣內緣", 20, "s-t-acc", bold=True))
    o.append(T(560, 500, "X（px）；第 47 段的實測輪廓", 20, "s-txt2"))
    cards = [("幅度夠大", "≥ 高門檻（至少 12% ×（亮度 ＋ 8））"), ("夠長", "Ein、Eout 高區都 ≥ 0.9 ×（週期取整＋1）"), ("連續", "一半以上段找到；八成離 5 段中位數 ≤ 半週期")]
    for i, (a, t) in enumerate(cards):
        yy = 530 + i * 62
        o.append(rect(560, yy, 560, 52, "s-box") + check(590, yy + 26, 16) + T(620, yy + 35, a, 23, "s-txt", bold=True) + T(730, yy + 34, t, 17, "s-txt"))
    X = 1170
    o.append(rect(X, 110, 400, 190, "s-s-ok"))
    o.append(T(X + 22, 152, "三個都成立 → 真的晶片邊", 24, "s-txt", bold=True))
    o.append(T(X + 22, 194, "這一段的邊界就用量到的位置", 21, "s-txt"))
    o.append(T(X + 22, 228, "（不是配方裡固定的 ROI）", 21, "s-txt"))
    o.append(T(X + 22, 270, "不成立 → 當成配方分段，照常比", 21, "s-txt2"))
    o.append(rect(X, 320, 400, 200, "s-box2"))
    o.append(T(X + 22, 362, "成本（ip 實測）", 21, "s-txt2"))
    o.append(T(X + 22, 408, "一張 5000 列 = 79 段", 25, "s-txt", bold=True))
    o.append(T(X + 22, 448, "主機端找邊：每側 0.076 ms", 23, "s-txt"))
    o.append(T(X + 22, 484, "整張只多 0.12 ms", 23, "s-txt"))
    o.append(rect(X, 540, 400, 176, "s-s-info"))
    o.append(T(X + 22, 582, "為什麼 8 列一組平均、8 組取中位數", 21, "s-txt2"))
    o.append(T(X + 22, 622, "邊上剛好有缺陷或異物時，", 22, "s-txt"))
    o.append(T(X + 22, 656, "只佔少數幾組，", 22, "s-txt"))
    o.append(T(X + 22, 690, "不會把邊的位置帶歪", 22, "s-txt"))
    return svg("".join(o), "每 64 列一段追邊：量週期在哪裡中斷，三個條件成立才當成真的晶片邊")


def fig_anim_dummy():
    c = D["crops"]["edge_ip01_s22"]
    DUR = 12
    s = 4.0
    sx, sw = 40, 180                                        # 只顯示 X 3520–3700
    x0, y0 = 40, 70
    t0, t1 = _edge_band()
    px, py = 25.7, D["crops"]["pattern_ip04_s22"]["pitch_y"]
    o = [T(40, 44, "真實影像（IP01 第 22 張，放大 4 倍）：紅圈 = dummy 欄裡要判的像素；青圈 = 同一欄上下 ±1–3 個 L（圖中 L 以 Y 週期示意）", 22, "s-txt2"),
         sub_image("edge_ip01_s22.png", x0, y0, sw * s, c["h"] * s, sx, 0, sw, c["h"])]
    def X(ax):
        return x0 + (ax - c["x0"] - sx) * s
    xa, xb = X(t0), X(t1 + 1)
    H = c["h"] * s
    o.append(cline(xa, y0, xa, y0 + H, MAG, 3) + cline(xb, y0, xb, y0 + H, MAG, 3))
    dx, dy = (xa + xb) / 2, y0 + H / 2
    # 階段一：左右（不行）
    h1 = ""
    for k in (-1, 1):
        xx = dx + k * px * s
        h1 += ring(xx, dy, 14, YEL) + cross(xx, dy - 34, 12, 6)
    h1 += cline(dx - px * s, dy, dx + px * s, dy, YEL, 2, "6 6")
    h1 += OT(dx - px * s, dy + 46, "左邊是空白", 21, YEL, "m") + OT(dx + px * s + 10, dy + 46, "右邊是圖樣", 21, YEL, "m")
    o.append(G(h1, an(kf_slot(0, 42, 0.3), DUR)))
    # 階段二：上下（可以）
    h2 = cline(dx, y0 + 6, dx, y0 + H - 6, CYA, 2, "6 6")
    for k in (-3, -2, -1, 1, 2, 3):
        yy = dy + k * py * s
        if y0 + 10 < yy < y0 + H - 10:
            h2 += ring(dx, yy, 13, CYA)
            h2 += OT(dx + 22, yy + 8, "%+d L" % k, 21, CYA)
    o.append(G(h2, an(kf_slot(46, 100, 0.3), DUR)))
    o.append(ring(dx, dy, 16, RED, 5))
    X2 = 820
    o.append(G(rect(X2, 70, 750, 150, "s-s-bad") + T(X2 + 24, 116, "① 左右比：不行", 28, "s-txt", bold=True) +
               T(X2 + 24, 158, "dummy 欄的形狀和裡面的圖樣不一樣，左邊又是空白；", 22, "s-txt") +
               T(X2 + 24, 192, "同一列上找不到「應該長得一樣」的鄰點。", 22, "s-txt"), an(kf_slot(0, 42, 0.35), DUR)))
    vl = ("每一欄自己找上下最像的距離 L（6–26 px，每 0.5 px 一個，共 41 個）",
          "和同欄上下 ±1、±2、±3 個 L 成對平均比 → 三組取中位數",
          "（第 3 組超出影像 → 用前兩組平均；第 2 組也超出 → 不檢）",
          "下限 = max（固定下限，3 × 這一欄的上下差）；不用 5σ、不做相位否決",
          "上下差 > 亮度 6% 的欄不檢；轉換區最多處理 16 個週期寬",
          "蛇行先拉直：每 32 列對位一次，從中間往兩端、每組 ±3 px")
    box2 = rect(X2, 232, 750, 252, "s-s-ok") + T(X2 + 24, 270, "② 改跟同一欄的上下比：可以", 26, "s-txt", bold=True)
    for j, l in enumerate(vl):
        box2 += T(X2 + 24, 304 + j * 31, l, 18, "s-txt")
    o.append(G(box2, an(kf_slot(46, 100, 0.35), DUR)))
    E = EVAL["inject"]
    o.append(rect(X2, 496, 750, 220, "s-box2"))
    o.append(T(X2 + 24, 532, "dummy 欄的植入檢出率（CPU 原型，IP01 四張，下限 5、對比 0.3）", 21, "s-txt2"))
    for i, (reg, size, a, b_, m) in enumerate(E[2:4]):
        yy = 552 + i * 76
        o.append(T(X2 + 24, yy + 40, size, 26, "s-txt", bold=True))
        o.append('<rect x="%d" y="%d" width="%.1f" height="26" fill="var(--bad)" rx="4"/>' % (X2 + 110, yy + 4, a * 4.4))
        o.append(T(X2 + 120 + a * 4.4, yy + 25, "左右比 %g%%" % a, 20, "s-txt"))
        o.append('<rect x="%d" y="%d" width="%.1f" height="26" fill="var(--ok)" rx="4"/>' % (X2 + 110, yy + 36, b_ * 4.4))
        o.append(T(X2 + 120 + b_ * 4.4, yy + 57, "上下比 %g%%" % b_, 20, "s-txt", bold=True))
    return svg("".join(o), "dummy 欄左右沒有同類鄰點，改跟同一欄上下一、二、三個週期比")


# ══════════════════════════════════════════════════ 版本演進（前 → 後、加了什麼、量到什麼）
STATIONS = [   # (短名, 兩行說明（｜分行）, 量到的數字或 "", 階段)
    ("舊版", "Windows ＋ MIL｜整數週期、固定 ROI", "", "old"),
    ("新版 DIV", "全 GPU｜中心 ÷ 8 鄰點", "約 7.4 ms", "base"),
    ("SUB / DIV 投票", "舊版 8 路投票移植｜比值投票", "", "base"),
    ("照舊版改回", "上位機、ChooseAmount｜Blob、邊界比對", "407 項對照", "base"),
    ("逐欄平場", "暗角拉平｜→ 統一參數", "兩端 29–67% → 平", "base"),
    ("RowStat v1", "同列 6 點排序｜平滑回 8 bit", "339 顆/張", "rs"),
    ("16 bit 平滑", "3×3 二項式｜不量化", "64 顆/張", "rs"),
    ("週期表", "跑一片自動量｜小數週期", "各張差 ≤ 0.009 px", "rs"),
    ("稀疏輸出", "提早跳出｜候選直接下載", "約 2.0 ms", "rs"),
    ("外擴取樣", "鄰點讀 zone 外的｜真實影像", "IP08：560 → 308", "edge"),
    ("逐像素猜邊", "內外差太多｜就改單側", "17.8–83.3 顆/張", "edge"),
    ("動態 ROI", "每 64 列追邊｜分三區", "0.6–1.1 顆、7.9 ms", "edge"),
    ("加速", "配方分段｜不找邊", "0.6–1.1 顆、2.40 ms", "edge"),
    ("雜訊下限", "下限跟著每一塊｜的雜訊走", "T320：506 → 72 顆", "rs"),
    ("逐欄偏差", "每欄增益 / 偏移｜跑幾張量表", "IP05：173 → 38（預設不用）", "rs"),
    ("取樣相位否決", "對齊像素格的小亮點｜不當缺陷", "TGT_PS 內部全清、+0.12 ms", "rs"),
    ("晶片邊分層", "每欄自己的上下距離｜蛇行次像素", "IP08 / IP17 邊緣直條消失", "edge"),
    ("接力＋統一參數", "蛇行接力追蹤、參數用預設｜暫存區一次配足", "13/18 → 0 顆；最慢 6.8 ms", "now"),
]
PH = {"old": ("s-box2", "var(--ink3)"), "base": ("s-s-info", "var(--acc)"), "rs": ("s-s-ok", "var(--ok)"), "edge": ("s-s-warn", "var(--warn)"), "now": ("s-s-ok", "var(--ok)"), "todo": ("s-ghost", "var(--warn)")}


def fig_timeline():
    o = [T(30, 40, "一路改了什麼：%d 站（下面每一站一頁「之前 → 之後、加了什麼、量到什麼」）" % len(STATIONS), 25, "s-txt", bold=True)]
    per = 6
    bw, bh, gx = 236, 150, 24
    pos = []
    for i in range(len(STATIONS)):
        r, c = divmod(i, per)
        cc = c if r % 2 == 0 else per - 1 - c              # 蛇形：第二排由右往左
        pos.append((30 + cc * (bw + gx), 66 + r * 204))
    path = "M%.1f,%.1f " % (pos[0][0] + bw / 2, pos[0][1] + bh / 2) + " ".join("L%.1f,%.1f" % (x + bw / 2, y + bh / 2) for x, y in pos[1:])
    o.append('<path d="%s" fill="none" stroke="var(--line2)" stroke-width="10" stroke-linejoin="round"/>' % path)
    now_i = max(i for i, st_ in enumerate(STATIONS) if st_[3] == "now")
    for i, ((name, sub, num, ph), (x, y)) in enumerate(zip(STATIONS, pos)):
        cls, col = PH[ph]
        o.append(rect(x, y, bw, bh, "s-box", 14) if ph == "todo" else "")
        o.append(rect(x, y, bw, bh, cls, 14))
        o.append('<circle cx="%.1f" cy="%.1f" r="20" fill="%s"/>' % (x + 30, y + 32, col) + T(x + 30, y + 40, str(i + 1), 22, "s-on", "m", True))
        o.append(T(x + 58, y + 40, name, 22, "s-txt", bold=True))
        for j, wds in enumerate(sub.split("｜")[:2]):
            o.append(T(x + 14, y + 74 + j * 24, wds, 18, "s-txt2"))
        if num:
            o.append('<text x="%.1f" y="%.1f" font-size="%d" font-weight="700" fill="%s">%s</text>' % (x + 14, y + bh - 12, 19 if len(num) < 17 else 16, col, esc(num)))
        if ph == "todo":
            o.append(T(x + bw / 2, y - 14, "已寫好、待 GPU 實測", 20, "s-t-warn", "m", True))
    x, y = pos[now_i]
    nm = _kf("an-now", [(0, "opacity:1"), (50, "opacity:.15"), (100, "opacity:1")])
    o.append('<rect x="%.1f" y="%.1f" width="%d" height="%d" rx="18" fill="none" stroke="var(--ok)" stroke-width="6"%s/>' % (x - 7, y - 7, bw + 14, bh + 14, an(nm, 2.4)))
    o.append(T(x + bw / 2, y - 14, "現在在這裡（上ip／下ip 實測，e8dd824）", 19, "s-t-ok", "m", True))
    leg = [("old", "舊版"), ("base", "新版基礎與對齊舊版"), ("rs", "RowStat"), ("edge", "邊緣處理")]
    for j, (ph, lab) in enumerate(leg):
        o.append(rect(30 + j * 300, 692, 34, 30, PH[ph][0], 6) + T(74 + j * 300, 715, lab, 21, "s-txt"))
    return svg("".join(o), "版本演進時間軸：從舊版 PrjCfAoi 到晶片邊分層共 %d 站" % len(STATIONS))


def _evo(n, before_t, after_t, tag, draw_b, draw_a, added, measured, note=""):
    """一站一頁：左「之前」、右「之後」、下方「加了什麼」「量到什麼」。draw_x(x, y, w, h) 回傳 SVG 片段。"""
    o = []
    cw, chh, y0 = 690, 400, 60
    for x, t, cls, lab in ((30, before_t, "s-box2", "之前"), (880, after_t, "s-box", "之後")):
        o.append(rect(x, y0, cw, chh, cls, 16))
        o.append(rect(x + 18, y0 + 16, 86, 40, "s-s-warn" if lab == "之前" else "s-s-ok", 20) + T(x + 61, y0 + 44, lab, 22, "s-txt", "m", True))
        o.append(T(x + 120, y0 + 46, t, 27, "s-txt", bold=True))
    o.append(draw_b(30 + 20, y0 + 74, cw - 40, chh - 90))
    o.append(draw_a(880 + 20, y0 + 74, cw - 40, chh - 90))
    o.append(arrow(732, y0 + chh / 2, 868, y0 + chh / 2, "var(--acc)", 8))
    for j, tline in enumerate(tag):
        o.append(T(800, y0 + chh / 2 - 34 - (len(tag) - 1 - j) * 26, tline, 19, "s-txt2", "m", j == 0))
    yb = 490
    o.append(T(30, yb + 6, "加了什麼", 23, "s-txt2"))
    x, row = 30, 0
    for a in added:
        w = 36 + sum(24 if ord(ch_) > 255 else 13.5 for ch_ in a)
        if x + w > 880:
            x, row = 30, row + 1
        o.append(rect(x, yb + 22 + row * 62, w, 52, "s-s-acc", 26) + T(x + w / 2, yb + 57 + row * 62, a, 23, "s-txt", "m", True))
        x += w + 14
    o.append(T(900, yb + 6, "量到什麼", 23, "s-txt2"))
    for j, (big, small) in enumerate(measured[:3]):
        xm = 900 + j * 226
        o.append(rect(xm, yb + 22, 214, 120, "s-s-ok" if big else "s-box2", 12))
        o.append(T(xm + 107, yb + 76, big or "—", 30 if len(big) < 9 else 24, "s-txt", "m", True))
        for q, sl in enumerate(small.split("｜")):
            o.append(T(xm + 107, yb + 104 + q * 22, sl, 17, "s-txt2", "m"))
    if note:
        o.append(rect(30, 660, 1540, 60, "s-box2", 10) + T(54, 699, note, 22, "s-txt"))
    o.append('<circle cx="800" cy="%d" r="30" fill="var(--dark)"/>' % (y0 + chh / 2 + 60) + T(800, y0 + chh / 2 + 70, str(n), 28, "s-on", "m", True))
    return "".join(o)


def _mini_mode(x, y, w, marks, lines_=()):
    c = D["crops"]["pattern_ip04_s22"]
    s = w / c["w"]
    h = c["h"] * s
    o = [image("pattern_ip04_s22.png", x, y, w, h)]
    cx, cy = x + w / 2, y + h / 2
    for dx, dy in lines_:
        o.append(cline(cx, cy, cx + dx * s, cy + dy * s, YEL, 2))
    for dx, dy, col in marks:
        o.append(ring(cx + dx * s, cy + dy * s, 8, col, 3))
    o.append(ring(cx, cy, 10, RED, 4))
    return "".join(o), h


def _lines(x, y, ls, size=22, gap=32, cls="s-txt"):
    return "".join(T(x, y + i * gap, l, size, cls) for i, l in enumerate(ls))


def _d8():
    c = D["crops"]["pattern_ip04_s22"]
    return c["pitch_x"], c["pitch_y"], [(0, -1), (1, -1), (1, 0), (1, 1), (0, 1), (-1, 1), (-1, 0), (-1, -1)]


def fig_evo1():
    px, py, d8 = _d8()

    def b(x, y, w, h):
        o = ""
        for i, t in enumerate(("Windows 電腦", "MIL 影像函式庫", "取像卡（硬體觸發）")):
            o += rect(x + 10, y + 10 + i * 66, 300, 54, "s-box", 8) + T(x + 160, y + 46 + i * 66, t, 23, "s-txt", "m")
        o += _lines(x + 340, y + 40, ["預設 4 路相減", "（4-Way-Arrow-Sub）", "週期只能給整數", "固定 ROI", "＋ 左右不可用區"], 22, 34)
        o += T(x + 10, y + 250, "每個像素：中心 − 鄰點（灰階差）→ 投票", 21, "s-txt2")
        return o

    def a(x, y, w, h):
        m, hh = _mini_mode(x + 6, y + 6, 330, [(dx * px, dy * py, YEL) for dx, dy in d8])
        o = m + T(x + 171, y + hh + 38, "中心 ÷ 8 個鄰點的平均（比值）", 20, "s-txt2", "m")
        o += _lines(x + 360, y + 34, ["Linux ＋ CUDA", "DGX Spark（GPU）", "Grab → RDMA → ip", "連通標記、Blob", "都在 GPU 上做"], 22, 34)
        return o
    return svg(_evo(2, "舊版 PrjCfAoi", "新版：全 GPU 的 DIV", ["移植", "2026-06"], b, a,
                    ["全 GPU 管線", "配方守門（對不上就拒載）", "同一張跑兩次結果相同", "爆量保護"],
                    [("約 7.4 ms", "每張（GB10，2026-06）"), ("", "舊版沒有可比的｜速度紀錄"), ("", "")],
                    "DIV 的 kernel 來自 Demo 程式，規定不能改；之後新增的比對方式都另外寫。"), "第 1 到第 2 站：舊版 PrjCfAoi 移植成全 GPU 的 DIV")


def fig_evo2():
    px, py, d8 = _d8()
    two = [(dx * px, dy * py, YEL) for dx, dy in d8] + [(2 * dx * px, 2 * dy * py, YEL) for dx, dy in d8]
    ln = [(2 * dx * px, 2 * dy * py) for dx, dy in d8]

    def b(x, y, w, h):
        m, hh = _mini_mode(x + 150, y + 6, 340, [(dx * px, dy * py, YEL) for dx, dy in d8])
        return m + T(x + 320, y + hh + 40, "只有 DIV：8 個鄰點平均成一個數再比", 21, "s-txt2", "m") + T(x + 320, y + hh + 72, "只支援 DIV 這一種", 21, "s-txt2", "m")

    def a(x, y, w, h):
        m1, hh = _mini_mode(x + 6, y + 6, 310, two, ln)
        m2, _ = _mini_mode(x + 334, y + 6, 310, two, ln)
        return (m1 + m2 + T(x + 161, y + hh + 36, "SUB 8 路投票", 22, "s-txt", "m", True) + T(x + 161, y + hh + 64, "灰階差，每一路各投一票", 18, "s-txt2", "m") +
                T(x + 489, y + hh + 36, "DIV 投票", 22, "s-txt", "m", True) + T(x + 489, y + hh + 64, "比值投票，太暗的那路棄權", 18, "s-txt2", "m"))
    return svg(_evo(3, "只有 DIV", "加上 SUB 8 路投票與 DIV 投票", ["新增", "2026-06-23"], b, a,
                    ["舊版 8 路投票忠實移植", "比值逐路投票", "暗區棄權", "Remap、3×3 平滑"],
                    [("", "這一站沒有留下｜可比的數字"), ("", ""), ("", "")],
                    "每一路用 3×3 區塊在附近找最像的位置再比（SearchX / SearchY）——這是為了對付蛇行與非整數週期。"), "第 3 站：加入 SUB 8 路投票與 DIV 投票")


def _frag(x, y, keep):
    o = ""
    for dx, dy in ((0, 0), (24, 8), (48, -4), (12, 28)):
        o += '<rect x="%.1f" y="%.1f" width="16" height="16" fill="var(--ink)"/>' % (x + dx, y + dy)
    if keep:
        o += '<rect x="%.1f" y="%.1f" width="84" height="60" rx="8" fill="none" stroke="var(--ok)" stroke-width="4"/>' % (x - 10, y - 14)
    else:
        o += cline(x - 8, y - 12, x + 72, y + 46, RED, 5) + cline(x - 8, y + 46, x + 72, y - 12, RED, 5)
    return o


def fig_evo3():
    def b(x, y, w, h):
        o = ""
        rows = [("ChooseAmount ≤ 0", "變成「任一路超標」＝ 最鬆"), ("碎成小塊的缺陷", "先過濾 → 全被丟掉"), ("大缺陷、刮傷", "GPU 寫死 300 px、長寬比 → 丟掉"), ("對位命令", "每片回錯"), ("配方不存在", "自動生成、仍回 OK")]
        for i, (a_, b_) in enumerate(rows):
            o += rect(x + 6, y + 6 + i * 60, w - 12, 52, "s-s-bad", 8) + T(x + 22, y + 40 + i * 60, a_, 21, "s-txt", bold=True) + T(x + 250, y + 40 + i * 60, b_, 20, "s-txt")
        return o

    def a(x, y, w, h):
        o = ""
        rows = [("ChooseAmount ≤ 0", "每一路都要超標（同舊版）"), ("碎成小塊的缺陷", "先合併、最後才看大小"), ("大缺陷、刮傷", "形狀規則交給配方"), ("對位命令", "回 OK，驗參數"), ("配方不存在", "回錯")]
        for i, (a_, b_) in enumerate(rows):
            o += rect(x + 6, y + 6 + i * 60, w - 12, 52, "s-s-ok", 8) + T(x + 22, y + 40 + i * 60, a_, 21, "s-txt", bold=True) + T(x + 250, y + 40 + i * 60, b_, 20, "s-txt")
        return o
    return svg(_evo(4, "新版和舊版不一樣的地方", "照舊版改回", ["對齊舊版", "2026-12-06"], b, a,
                    ["上位機 5 項", "ChooseAmount", "Blob 規則", "邊界 9 區塊比對"],
                    [("407 項", "逐項對照舊版原始碼"), ("10 / 51 / 22", "回歸全過（IP / 守門 /｜Blob）"), ("", "")],
                    "原則：先把差異分成「改回」和「保留」兩類再動手（DIV 投票、TT 設計都保留）。明細見第 7 章。"), "第 4 站：照舊版改回上位機命令、ChooseAmount、Blob 規則與邊界比對")


def _mini_curve(x, y, w, h, env, color, ymax=110):
    ch = Chart(x, y, w, h, 0, len(env) - 1, 0, ymax)
    return rect(x, y, w, h, "s-box2", 4) + ch.poly(list(enumerate(env)), color, 4)


def fig_evo4():
    v = D["vignette"]["IP03"]

    def b(x, y, w, h):
        return (image("thumb_ip03.jpg", x + 6, y + 6, 300, 184, pix=False) + _mini_curve(x + 330, y + 6, 310, 184, v["env"], "var(--bad)") +
                T(x + 485, y + 220, "欄亮度：兩端只剩中間 %d%% / %d%%" % (round(100 * v["left"] / v["mid"]), round(100 * v["right"] / v["mid"])), 20, "s-txt", "m") +
                T(x + 6, y + 260, "門檻是絕對灰階差 → 亮的地方和暗的地方不能用同一個值", 21, "s-txt2"))

    def a(x, y, w, h):
        return (image("flat_ip03.jpg", x + 6, y + 6, 300, 184, pix=False) + _mini_curve(x + 330, y + 6, 310, 184, v["env_flat"], "var(--ok)") +
                T(x + 485, y + 220, "每一欄乘上增益 → 拉平（此圖為模擬）", 20, "s-txt", "m") +
                T(x + 6, y + 260, "全部台、換線、換光源都能用同一組門檻", 21, "s-txt2"))
    return svg(_evo(5, "線掃的暗角", "逐欄平場", ["新增", "59c6366"], b, a,
                    ["ColFlat", "固定目標亮度 ColFlatTarget", "給 SUB / DIV 用"],
                    [("69.4 %", "植入檢出率｜平場 ＋ SUB 8 路"), ("6 ＋ 5 顆", "同一測試的原圖誤報｜（TGT_G IP04 / IP05）"), ("", "")],
                    "舊版沒有做鏡頭亮度校正（LSC）。後來的 RowStat 用相對對比、左右對稱取樣，不需要這一步。"), "第 5 站：逐欄平場把暗角拉平")


def _kernel(x, y, k, div, hl=None):
    o = ""
    for r in range(3):
        for c in range(3):
            o += rect(x + c * 70, y + r * 70, 62, 62, "s-s-acc" if (r, c) == (1, 1) else "s-box", 8) + T(x + c * 70 + 31, y + r * 70 + 42, str(k[r][c]), 30, "s-txt", "m", True)
    return o + T(x + 226, y + 118, "÷ %d" % div, 30, "s-txt", bold=True)


def fig_evo5():
    def b(x, y, w, h):
        return (_kernel(x + 10, y + 10, [[0, 1, 0], [1, 4, 1], [0, 1, 0]], 8) + _lines(x + 340, y + 50, ["十字形平滑", "結果四捨五入", "回 8 bit"], 24, 38) +
                T(x + 10, y + 262, "小數週期內插出來的值一格一格跳 → 誤報", 21, "s-txt2"))

    def a(x, y, w, h):
        return (_kernel(x + 10, y + 10, [[1, 2, 1], [2, 4, 2], [1, 2, 1]], 16) + _lines(x + 340, y + 50, ["3×3 二項式", "保留 16 bit", "（灰階 × 16）"], 24, 38) +
                T(x + 10, y + 262, "之後全部用整數運算，結果可重現", 21, "s-txt2"))
    return svg(_evo(7, "RowStat 第 1 版", "16 bit 二項式平滑", ["修正", "c8fe6fc"], b, a,
                    ["RowStat：同列 6 點排序", "小數週期", "16 bit 平滑"],
                    [("339 → 64", "每張顆數｜（CPU 原型模擬）"), ("", ""), ("", "")],
                    "第 6 站（dfa4187）先把 RowStat 寫成 CUDA；第 7 站發現平滑量化是誤報多的原因。"), "第 6 到第 7 站：RowStat 第一版到 16 bit 二項式平滑")


def fig_evo6():
    pt = D["pitch_tables"]["TGT_G"]
    sd = [e["std_px"] for m in D["pitch_tables"].values() for e in m.values()]

    def b(x, y, w, h):
        o = T(x + 10, y + 30, "每一張都在 GPU 上重新校準：", 22, "s-txt")
        for i in range(33):
            xx = x + 20 + i * 18
            o += cline(xx, y + 60, xx, y + 150 - (40 if i == 14 else 0) + 40, "var(--ink3)" if i != 14 else "var(--ok)", 3)
        o += T(x + 320, y + 230, "65 個候選週期 × 每個欄帶，找最像的", 21, "s-txt2", "m")
        o += T(x + 10, y + 272, "很暗、沒圖樣的張會校不準", 21, "s-txt2")
        return o

    def a(x, y, w, h):
        ch = Chart(x + 50, y + 16, 580, 200, 0, 8160, 25.55, 25.95)
        o = ch.frame([0, 4000, 8000], [25.6, 25.8], yfmt="%.1f", size=17)
        for i, (ccd, e) in enumerate(sorted(pt.items())):
            W = e["width"]
            o += ch.poly([(xx, e["fit"][0] * (xx / W) ** 2 + e["fit"][1] * (xx / W) + e["fit"][2]) for xx in range(0, W + 1, 160)], C[i % len(C)], 3)
        return o + T(x + 10, y + 276, "跑一片量一次，寫進配方；之後每張直接查表", 21, "s-txt2")
    return svg(_evo(8, "每張自己校準週期", "週期表：跑一片自動量", ["新增", "bc29c4d"], b, a,
                    ["跑一片自動量", "每台每個欄位置一個值", "不用人設定"],
                    [("%.3f–%.3f" % (min(sd), max(sd)), "px：同一台｜各張之間的差"), ("25.6–25.9", "T550 實際週期｜（配方寫 26）"), ("41.3–41.6", "T320 實際週期｜（配方寫 41）")],
                    "Addis：「不要讓人去設定，直接跑一片取圖就知道各個地方的 Pitch，做成 table 直接套用」。"), "第 8 站：週期表，跑一片自動量出各台各欄位置的週期")


def _pipe(x, y, items, w=150, h=62, gap=26):
    o = ""
    for i, (t, cls) in enumerate(items):
        xx = x + i * (w + gap)
        o += rect(xx, y, w, h, cls, 10)
        for j, l in enumerate(t.split("｜")):
            o += T(xx + w / 2, y + (38 if "｜" not in t else 28) + j * 24, l, 20, "s-txt", "m", j == 0)
        if i < len(items) - 1:
            o += arrow(xx + w + 3, y + h / 2, xx + w + gap - 3, y + h / 2, "var(--ink2)", 3)
    return o


def fig_evo7():
    def b(x, y, w, h):
        return (_pipe(x + 4, y + 30, [("RowStat｜kernel", "s-box"), ("整張｜0 / 1 圖", "s-box"), ("連通標記", "s-s-bad"), ("Blob 統計", "s-s-bad")]) +
                T(x + 10, y + 150, "每個像素都取 6 個鄰點、排序", 22, "s-txt") +
                T(x + 10, y + 186, "整張做連通標記與統計：佔 GPU 時間一半以上", 22, "s-txt") +
                T(x + 10, y + 250, "但正常的張只有幾十個候選像素", 21, "s-txt2"))

    def a(x, y, w, h):
        return (_pipe(x + 4, y + 30, [("RowStat｜kernel", "s-s-ok"), ("候選像素｜清單", "s-s-ok"), ("主機做｜8 連通", "s-box")], w=190) +
                T(x + 10, y + 150, "先看 ±1 週期的 2 個鄰點：都差不多就跳出", 22, "s-txt") +
                T(x + 10, y + 186, "（99.9% 的像素走這條，結果不變）", 22, "s-txt") +
                T(x + 10, y + 250, "有週期表就不做每張校準", 21, "s-txt2"))
    return svg(_evo(9, "整張都做完整流程", "稀疏輸出 ＋ 提早跳出", ["加速", "5d9f6d0"], b, a,
                    ["提早跳出", "候選像素直接下載", "主機端連通"],
                    [("約 2.0 ms", "每張（整張一個 ROI）"), ("0.73 ＋ 0.60", "ms：平滑 ＋ RowStat｜kernel"), ("27 張相同", "稀疏與整張兩條路徑｜逐筆一致")],
                    "這一版在 TGT_G 用同一組參數（R 0.10、下限 8、K 2）：必抓 13 顆只漏 1 顆、已知誤判 0 / 81。"), "第 9 站：稀疏輸出與提早跳出，每張約兩毫秒")


def _zone_pic(x, y, w, mode):
    """zone 邊緣的取樣示意：mode = one（只在 zone 內單側）/ ext（外擴，讀 zone 外）/ guess（逐像素猜）。"""
    o = rect(x, y, w, 120, "s-box2", 6)
    zx = x + w * 0.62
    o += '<rect x="%.1f" y="%.1f" width="%.1f" height="120" fill="var(--acc)" fill-opacity="0.12"/>' % (x, y, zx - x)
    o += cline(zx, y - 8, zx, y + 128, RED, 3, "8 6") + T(zx, y - 14, "zone 邊界", 18, "s-t-bad", "m", True)
    cx, cy, p = zx - 46, y + 60, 60
    o += '<circle cx="%.1f" cy="%.1f" r="10" fill="%s"/>' % (cx, cy, RED)
    for k in (1, 2, 3):
        o += '<circle cx="%.1f" cy="%.1f" r="8" fill="var(--warn)"/>' % (cx - k * p, cy)
    if mode == "one":
        for k in (4, 5, 6):
            if cx - k * p > x + 8:
                o += '<circle cx="%.1f" cy="%.1f" r="8" fill="var(--ok)"/>' % (cx - k * p, cy)
        o += T(zx + 14, cy + 8, "zone 外不讀", 19, "s-txt2")
    else:
        for k in (1, 2, 3):
            if cx + k * p < x + w - 8:
                o += '<circle cx="%.1f" cy="%.1f" r="8" fill="var(--warn)"/>' % (cx + k * p, cy)
    return o


def fig_evo8():
    def b(x, y, w, h):
        return (_zone_pic(x + 10, y + 30, w - 20, "one") + T(x + 10, y + 196, "靠近 zone 邊的像素只能跟內側比（單側）", 22, "s-txt") +
                T(x + 10, y + 232, "但配方把一顆晶片切成好幾個 zone，", 22, "s-txt") + T(x + 10, y + 266, "邊界外其實還是同一片圖樣", 22, "s-txt"))

    def a(x, y, w, h):
        return (_zone_pic(x + 10, y + 30, w - 20, "ext") + T(x + 10, y + 196, "外擴：鄰點照樣讀 zone 外的真實影像", 22, "s-txt") +
                T(x + 10, y + 232, "再逐像素猜：外側和內側差太多 → 改單側", 22, "s-txt") + T(x + 10, y + 266, "在亮度台階上會猜錯（第 6 章）", 22, "s-t-bad", bold=True))
    return svg(_evo(11, "zone 邊緣只能單側取樣", "外擴取樣 ＋ 逐像素猜邊", ["268ba55", "→ 1e79fee"], b, a,
                    ["子圖左右外擴", "最外 2 欄不判", "逐像素猜邊", "單側時扣亮度趨勢"],
                    [("560→308→272", "IP08 第 27 張的顆數"), ("17.8–83.3", "每張顆數（下限 8–4）｜TGT_G，1e79fee"), ("2.33 ms", "每張（配方 ROI）")],
                    "誤報 100% 擠在 zone 邊界往內 80 px。問題不在怎麼比，而在「不知道邊在哪」。"), "第 10 到第 11 站：zone 外擴取樣與逐像素猜邊，誤報仍多")


def fig_evo9():
    E = EVAL

    def bars(x, y, vals, labs, ymax, fmt, cols):
        ch = Chart(x + 40, y, 280, 190, 0, len(vals), 0, ymax)
        o = rect(ch.x, ch.y, ch.w, ch.h, "s-box2", 4)
        for i, v in enumerate(vals):
            xx = ch.px(i + 0.5)
            o += '<rect x="%.1f" y="%.1f" width="56" height="%.1f" fill="%s" rx="4"/>' % (xx - 28, min(ch.py(v), ch.py(0) - 4), max(ch.py(0) - ch.py(v), 4), cols[i])
            o += T(xx, min(ch.py(v), ch.py(0) - 4) - 8, fmt % v, 21, "s-txt", "m", True)
            o += T(xx, ch.y + ch.h + 26, labs[i], 16, "s-txt2", "m")
        return o

    def b(x, y, w, h):
        return (bars(x, y + 40, [17.8, 0.6], ["猜邊", "動態 ROI"], 22, "%.1f", ["var(--bad)", "var(--ok)"]) + T(x + 180, y + 22, "每張顆數（下限 8）", 20, "s-txt2", "m") +
                bars(x + 320, y + 40, [2.33, 7.9], ["猜邊", "動態 ROI"], 10, "%.2f", ["var(--ok)", "var(--bad)"]) + T(x + 500, y + 22, "每張 ms", 20, "s-txt2", "m") +
                T(x + 10, y + 296, "誤報解決了，但變慢：IP08 每張 5 個 zone、9 側都找邊", 20, "s-txt2"))

    def a(x, y, w, h):
        return (bars(x, y + 40, [0.6, 0.6], ["第一版", "加速版"], 22, "%.1f", ["var(--ok)", "var(--ok)"]) + T(x + 180, y + 22, "每張顆數（下限 8）", 20, "s-txt2", "m") +
                bars(x + 320, y + 40, [7.9, 2.40], ["第一版", "加速版"], 10, "%.2f", ["var(--bad)", "var(--ok)"]) + T(x + 500, y + 22, "每張 ms", 20, "s-txt2", "m") +
                T(x + 10, y + 296, "配方分段不找邊：9 側 → 1 側；主機找邊 0.53 → 0.076 ms", 20, "s-txt2"))
    return svg(_evo(13, "動態 ROI 第一版（f4c4b79）", "加速版（aeefef8）", ["加速", "aeefef8"], b, a,
                    ["每 64 列追邊", "分三區各自比", "dummy 欄上下比", "配方分段不找邊"],
                    [("0.6–1.1 顆", "每張（下限 8–4）｜原本 17.8–83.3"), ("2.40 ms", "每張（不找邊是 2.28）"), ("230 → 2", "IP01 第 26 張｜（第 28 張 247 → 1）")],
                    "上ip、下ip 編譯與回歸全過；稀疏與整張路徑逐筆一致、重跑相同。左半 = 第 12 站，右半 = 第 13 站。"), "第 12 到第 13 站：動態 ROI 解決誤報，加速版把時間拉回 2.40 毫秒")


def fig_evo_chart():
    o = [T(30, 46, "RowStat 邊緣處理四個版本：誤報與時間（TGT_G、配方 ROI、全部台同一組參數、雜訊下限 8；ip 實測）", 23, "s-txt", bold=True)]
    vers = [("268ba55", "外擴取樣", 15.2, 2.33), ("1e79fee", "逐像素猜邊", 17.8, 2.33), ("f4c4b79", "動態 ROI", 0.6, 7.9), ("aeefef8", "動態 ROI 加速", 0.6, 2.40)]
    ch = Chart(120, 110, 640, 430, 0, 4, 0, 22)
    o.append(ch.frame([], [0, 5, 10, 15, 20], ylabel="每張平均顆數（越低越好）"))
    ch2 = Chart(900, 110, 640, 430, 0, 4, 0, 11)
    o.append(ch2.frame([], [0, 2, 4, 6, 8, 10], ylabel="每張 GPU 時間（ms，越低越好）"))
    o.append(ch2.hline(10, "var(--bad)", "TT 上限 10 ms", size=20))
    for i, (sha, name, fp, ms) in enumerate(vers):
        for c_, v, fmt, good in ((ch, fp, "%.1f", fp < 2), (ch2, ms, "%.2f", ms < 3)):
            xx = c_.px(i + 0.5)
            o.append('<rect x="%.1f" y="%.1f" width="90" height="%.1f" fill="var(--%s)" rx="6"/>' % (xx - 45, min(c_.py(v), c_.py(0) - 4), max(c_.py(0) - c_.py(v), 4), "ok" if good else "bad"))
            o.append(T(xx, min(c_.py(v), c_.py(0) - 4) - 10, fmt % v, 26, "s-txt", "m", True))
            o.append(T(xx, c_.y + c_.h + 32, name, 20, "s-txt", "m", True))
            o.append(T(xx, c_.y + c_.h + 60, sha, 18, "s-txt2", "m", extra=' font-family="Consolas,monospace"'))
    o.append(rect(120, 640, 1420, 76, "s-s-ok"))
    o.append(T(144, 688, "兩個都要低：只有最後一版同時做到（0.6 顆、2.40 ms）。1e79fee 的時間取實測 2.31–2.35 ms 的中間值。", 23, "s-txt"))
    return svg("".join(o), "四個版本的誤報與時間：只有動態 ROI 加速版兩者都低")


# ══════════════════════════════════════════════════ 舊版 vs 新版：同一件事，左右對照
def _cmp(topic, left, right, draw_l, draw_r, foot):
    o = [T(30, 46, topic, 27, "s-txt", bold=True)]
    cw, chh, y0 = 750, 520, 70
    for x, t, cls, lab, pc in ((30, left, "s-box2", "舊版 PrjCfAoi", "s-plain"), (820, right, "s-box", "新版 cf-aoi", "s-s-ok")):
        o.append(rect(x, y0, cw, chh, cls, 16))
        o.append(rect(x + 18, y0 + 16, 190, 42, pc, 21) + T(x + 113, y0 + 45, lab, 22, "s-txt", "m", True))
        o.append(T(x + 226, y0 + 46, t, 26, "s-txt", bold=True))
    o.append(draw_l(50, y0 + 80, cw - 40, chh - 96))
    o.append(draw_r(840, y0 + 80, cw - 40, chh - 96))
    o.append(rect(30, 612, 1540, 104, "s-s-info", 12))
    for i, l in enumerate(foot):
        o.append(T(54, 654 + i * 38, l, 23, "s-txt", bold=(i == 0)))
    return "".join(o)


def fig_cmp_neighbors():
    px, py, d8 = _d8()
    two = [(dx * px, dy * py, YEL) for dx, dy in d8] + [(2 * dx * px, 2 * dy * py, YEL) for dx, dy in d8]

    def l(x, y, w, h):
        m, hh = _mini_mode(x + 150, y, 410, two, [(2 * dx * px, 2 * dy * py) for dx, dy in d8])
        return m + _lines(x + 10, y + hh + 44, ["上下左右、斜向都比（要用到上下列）", "週期給整數；對不準就在附近搜尋最像的位置", "門檻 = 灰階差（例：亮 +17、暗 −16）", "預設是 4 路（4-Way-Arrow-Sub）；圖為 8 路"], 22, 36)

    def r(x, y, w, h):
        m, hh = _mini_mode(x + 150, y, 410, [(k * px, 0, YEL) for k in (-3, -2, -1, 1, 2, 3)], [(-3 * px, 0), (3 * px, 0)])
        return m + _lines(x + 10, y + hh + 44, ["只比同一列的左右 6 點（同一瞬間拍的）", "週期用小數（%.2f px），不用搜尋" % px, "門檻 = 相對對比（例：10%），和亮度無關", "6 點排序取第 2 小 / 第 2 大（容許 1 個鄰點有問題）"], 22, 36)
    return svg(_cmp("跟誰比", "8 方向相減、投票", "RowStat：同列順序統計", l, r,
                    ["為什麼換：線掃的上下列是不同時間拍的，會受蛇行、Y 週期、光源閃爍影響。",
                     "舊的 SUB 8 路投票仍然保留（配方含 Sub 就走它）；RowStat 是另外新增的一種。"]), "舊版與新版對照：跟誰比")


def fig_cmp_pitch():
    c = D["crops"]["pattern_ip04_s22"]
    px = c["pitch_x"]
    pt = D["pitch_tables"]["TGT_G"]

    def strip(x, y, w, per, col, dash=""):
        s = w / c["w"]
        o = sub_image("pattern_ip04_s22.png", x, y, w, 40 * s, 0, 55, c["w"], 40)
        for k in range(10):
            xx = x + (9 + k * per) * s
            if xx < x + w:
                o += cline(xx, y - 8, xx, y + 40 * s + 8, col, 3, dash)
        return o, 40 * s

    def l(x, y, w, h):
        st, hh = strip(x + 10, y + 16, w - 20, 26, RED, "8 5")
        return st + _lines(x + 10, y + hh + 70, ["人在配方裡填 PitchX = 26（整數）", "實際是 %.2f：越往旁邊數越對不準" % px, "靠 SearchX / SearchY 在附近找最像的位置補救", "換型號、換相機都要重新量、重新填"], 22, 38)

    def r(x, y, w, h):
        st, hh = strip(x + 10, y + 16, w - 20, px, GRN)
        ch = Chart(x + 380, y + hh + 60, 320, 150, 0, 8160, 25.55, 25.95)
        o = st + rect(ch.x, ch.y, ch.w, ch.h, "s-box2", 4)
        for i, (ccd, e) in enumerate(sorted(pt.items())):
            W = e["width"]
            o += ch.poly([(xx, e["fit"][0] * (xx / W) ** 2 + e["fit"][1] * (xx / W) + e["fit"][2]) for xx in range(0, W + 1, 160)], C[i % len(C)], 3)
        o += T(ch.x + ch.w / 2, ch.y + ch.h + 28, "五台的週期表（實測）", 18, "s-txt2", "m")
        return o + _lines(x + 10, y + hh + 70, ["跑一片，自動量出小數週期", "每台、每個欄位置各一個值", "同一台各張只差", "0.003–0.009 px"], 22, 38)
    return svg(_cmp("週期怎麼來", "人填整數，靠搜尋補救", "跑一片自動量小數週期表", l, r,
                    ["紅虛線 = 整數 26 px 的位置；綠線 = 實際週期的位置（真實影像，同一段）。",
                     "舊版 SearchX / SearchY 上限 5 px；新版 RowStat 不搜尋。"]), "舊版與新版對照：週期怎麼來")


def fig_cmp_brightness():
    v = D["vignette"]["IP03"]

    def l(x, y, w, h):
        o = _mini_curve(x + 10, y + 6, 330, 170, v["env"], "var(--bad)")
        o += T(x + 175, y + 204, "欄亮度（IP03 實測）", 18, "s-txt2", "m")
        o += rect(x + 370, y + 6, 330, 78, "s-box", 8) + T(x + 535, y + 54, "門檻：亮 +17、暗 −16（灰階）", 21, "s-txt", "m")
        o += rect(x + 370, y + 98, 330, 78, "s-box", 8) + T(x + 535, y + 146, "Remap：整張對比拉伸", 21, "s-txt", "m")
        return o + _lines(x + 10, y + 256, ["門檻是絕對的灰階差：中間亮、兩端暗，同一個值不可能都合適", "沒有鏡頭亮度校正（LSC）", "每台、每個 ROI 各調一組門檻"], 22, 38)

    def r(x, y, w, h):
        o = _mini_curve(x + 10, y + 6, 330, 170, v["env_flat"], "var(--ok)")
        o += T(x + 175, y + 204, "逐欄平場後（模擬）", 18, "s-txt2", "m")
        o += rect(x + 370, y + 6, 330, 78, "s-s-ok", 8) + T(x + 535, y + 54, "RowStat：差 ≥ 10% ×（亮度 + 8）", 21, "s-txt", "m")
        o += rect(x + 370, y + 98, 330, 78, "s-s-ok", 8) + T(x + 535, y + 146, "SUB / DIV：先逐欄平場", 21, "s-txt", "m")
        return o + _lines(x + 10, y + 256, ["RowStat 的門檻是相對的，左右對稱又抵銷亮度斜坡", "SUB / DIV 可先逐欄平場到固定亮度", "TGT_G 六台用同一組參數：必抓 12 / 13、已知誤判 0 / 81"], 22, 38)
    return svg(_cmp("亮度不均怎麼辦", "絕對門檻，逐台調", "相對門檻或先平場，全部台一組", l, r,
                    ["Addis：「我希望後續能統一參數，特別是線掃亮度會根據光源而變化」。",
                     "線掃兩端只剩中間的三到七成亮度（第 2 章）。"]), "舊版與新版對照：亮度不均怎麼辦")


def fig_cmp_edge():
    c = D["crops"]["edge_ip01_s22"]
    t0, t1 = _edge_band()

    def pic(x, y, w, dyn):
        s = w / 200.0
        hh = 110 * s
        o = sub_image("edge_ip01_s22.png", x, y, w, hh, 40, 20, 200, 110)
        X = lambda ax: x + (ax - c["x0"] - 40) * s
        if dyn:
            o += '<rect x="%.1f" y="%.1f" width="%.1f" height="%.1f" fill="%s" fill-opacity="0.22"/>' % (X(t0), y, X(t1 + 1) - X(t0), hh, MAG)
            o += cline(X(t0), y, X(t0), y + hh, MAG, 3) + cline(X(t1 + 1), y, X(t1 + 1), y + hh, MAG, 3)
            o += OT(X(t1 + 1) + 8, y + 26, "這一段量到的邊", 20, MAG)
        else:
            o += cline(X(3618), y - 6, X(3618), y + hh + 6, RED, 3.5, "10 7") + OT(X(3618) + 8, y + 26, "固定的 ROI 邊界", 20, RED)
        return o, hh

    def l(x, y, w, h):
        p, hh = pic(x + 130, y, 450, False)
        return p + _lines(x + 10, y + hh + 44, ["ROI 位置固定（配方 ＋ 每片對位平移一次）", "相機左右不可用區：IndentLeft / IndentRight", "ROI 邊緣用單邊、加倍距離補比（9 區塊）", "圖樣邊緣放寬門檻（EdgePass）"], 22, 36)

    def r(x, y, w, h):
        p, hh = pic(x + 130, y, 450, True)
        return p + _lines(x + 10, y + hh + 44, ["每張、每 64 列自己找晶片邊（跟著蛇行走）", "分三區：空白 / dummy / 圖樣，各跟同類比", "dummy 欄改跟同一欄的上下比", "配方分段（外面還是圖樣）照常左右對稱"], 22, 36)
    return svg(_cmp("晶片邊怎麼處理", "固定 ROI ＋ 邊緣特例", "動態 ROI：每張自己追邊", l, r,
                    ["實測：面板是歪的，IP01 的晶片邊 28 張漂了 144 px；固定 ROI 一定有幾張對不準。",
                     "IP01 第 26 / 28 張（dummy 落在 ROI 內）：一律對稱 230 / 247 顆 → 動態 2 / 1 顆（ip 實測）。"]), "舊版與新版對照：晶片邊怎麼處理")


# ══════════════════════════════════════════════════ 為什麼一定要追邊、低下限的雜訊
def fig_why_track():
    o = [T(30, 46, "IP01 五張（ip GPU 實測，同一組參數）：一律左右對稱 vs 動態 ROI，每張報幾顆", 24, "s-txt", bold=True)]
    sl = [8, 12, 22, 26, 28]
    sym = [1, 0, 1, 230, 247]
    dyn = [1, 0, 1, 2, 1]
    ch = Chart(110, 110, 800, 420, 0, 5, 0, 270)
    o.append(ch.frame([], [0, 50, 100, 150, 200, 250], ylabel="每張顆數"))
    ed = _slice_edge()
    for i, s in enumerate(sl):
        xa, xb = ch.px(i + 0.32), ch.px(i + 0.68)
        for xx, v, col in ((xa, sym[i], "var(--bad)"), (xb, dyn[i], "var(--ok)")):
            o.append('<rect x="%.1f" y="%.1f" width="64" height="%.1f" fill="%s" rx="5"/>' % (xx - 32, min(ch.py(v), ch.py(0) - 4), max(ch.py(0) - ch.py(v), 4), col))
            o.append(T(xx, min(ch.py(v), ch.py(0) - 4) - 10, str(v), 24, "s-txt", "m", True))
        roi = 3564 if s <= 14 else 3618
        inside = ed[s] > roi + 12
        where = "dummy 在 ROI 內" if inside else ("只有幾 px 在 ROI 內" if ed[s] > roi + 1 else "dummy 在 ROI 外")
        o.append(T(ch.px(i + 0.5), ch.y + ch.h + 34, "第 %d 張" % s, 23, "s-txt", "m", True))
        o.append(T(ch.px(i + 0.5), ch.y + ch.h + 62, "邊在 X %d" % round(ed[s]), 18, "s-txt2", "m"))
        o.append(T(ch.px(i + 0.5), ch.y + ch.h + 86, where, 16, "s-t-bad" if inside else "s-txt2", "m", inside))
    o.append('<rect x="130" y="664" width="30" height="24" fill="var(--bad)" rx="4"/>' + T(170, 684, "一律左右對稱（不找邊）", 22, "s-txt"))
    o.append('<rect x="500" y="664" width="30" height="24" fill="var(--ok)" rx="4"/>' + T(540, 684, "動態 ROI", 22, "s-txt"))
    X = 970
    o.append(rect(X, 110, 600, 200, "s-s-bad"))
    o.append(T(X + 24, 154, "只關掉「猜邊」不夠", 28, "s-txt", bold=True))
    o.append(T(X + 24, 198, "面板歪 → 到後面幾張，dummy 欄跑進 ROI 裡。", 22, "s-txt"))
    o.append(T(X + 24, 234, "dummy 的左右鄰點不是同類 → 整欄被報：", 22, "s-txt"))
    o.append(T(X + 24, 276, "230 / 247 顆，都在 X 3600–3650、全是暗點", 23, "s-txt", bold=True))
    o.append(rect(X, 330, 600, 200, "s-s-ok"))
    o.append(T(X + 24, 374, "追到邊以後", 28, "s-txt", bold=True))
    o.append(T(X + 24, 418, "dummy 欄改上下比 → 2 / 1 顆。", 22, "s-txt"))
    o.append(T(X + 24, 454, "dummy 不在 ROI 內的張（第 8 / 12 / 22 張）", 22, "s-txt"))
    o.append(T(X + 24, 490, "兩種做法結果相同（1 / 0 / 1）。", 22, "s-txt"))
    o.append(rect(X, 550, 600, 150, "s-box2"))
    o.append(T(X + 24, 592, "剩下的", 22, "s-txt2"))
    o.append(T(X + 24, 630, "第 26 張的 2 顆在影像最底列：", 22, "s-txt"))
    o.append(T(X + 24, 666, "dummy 上下只剩一側可比（晶片上下邊，未處理）", 22, "s-txt"))
    return svg("".join(o), "為什麼一定要追邊：dummy 欄落在配方 ROI 內的兩張，一律對稱報兩百多顆，動態 ROI 只報一兩顆")


def fig_noise():
    o = [T(30, 46, "雜訊下限調低時 TGT_PS IP18 的多報（下ip 實測，加取樣相位否決之前）——當時以為是那一張比較吵", 24, "s-txt", bold=True)]
    fl = [8, 6, 5, 4]
    fp = [0, 1.0, 40, 135]
    ch = Chart(110, 110, 640, 430, 0, 4, 0, 150)
    o.append(ch.frame([], [0, 30, 60, 90, 120, 150], ylabel="IP18 每張平均顆數"))
    o.append(ch.hline(30, "var(--bad)", "淘汰線：每張 30 顆", size=20, anchor="s"))
    for i, (f, v) in enumerate(zip(fl, fp)):
        xx = ch.px(i + 0.5)
        o.append('<rect x="%.1f" y="%.1f" width="90" height="%.1f" fill="var(--%s)" rx="6"/>' % (xx - 45, min(ch.py(v), ch.py(0) - 4), max(ch.py(0) - ch.py(v), 4), "ok" if v < 30 else "bad"))
        o.append(T(xx, min(ch.py(v), ch.py(0) - 4) - 10, "%g" % v, 28, "s-txt", "m", True))
        o.append(T(xx, ch.y + ch.h + 36, "下限 %d" % f, 23, "s-txt", "m", True))
    X = 820
    o.append(rect(X, 110, 750, 250, "s-box2"))
    o.append(T(X + 24, 152, "下限 5 的 161 顆長什麼樣", 23, "s-txt2"))
    facts = [("160 / 161", "是亮點"), ("113 / 161", "只有 2 個像素大"), ("76 %", "擠在最吵的第 25 張")]
    for i, (a, b_) in enumerate(facts):
        xx = X + 24 + i * 240
        o.append(T(xx, 220, a, 36, "s-txt", bold=True))
        o.append(T(xx, 256, b_, 21, "s-txt"))
    o.append(T(X + 24, 310, "第 25 張：同列隔一個週期相減的標準差約 3.0（其他張 2.4–2.7）", 21, "s-txt"))
    o.append(T(X + 24, 342, "→ 2 個像素同時偏亮 5 灰階，在這張不算稀奇", 21, "s-txt", bold=True))
    o.append(rect(X, 380, 370, 160, "s-s-ok"))
    o.append(T(X + 22, 422, "真正的原因", 22, "s-txt2"))
    o.append(T(X + 22, 462, "取樣相位", 27, "s-txt", bold=True))
    o.append(T(X + 22, 500, "對齊像素格的小亮點（第 3 章）", 20, "s-txt"))
    o.append(rect(X + 390, 380, 360, 160, "s-s-ok"))
    o.append(T(X + 412, 422, "加上否決之後", 22, "s-txt2"))
    o.append(T(X + 412, 462, "下限 3 也全清", 27, "s-txt", bold=True))
    o.append(T(X + 412, 500, "TGT_PS 15 台圖樣內部（ip）", 20, "s-txt"))
    o.append(rect(110, 620, 1460, 96, "s-s-info"))
    o.append(T(134, 660, "線索其實在左上：多報的幾乎全是 2 px 的亮點、位置固定——雜訊不會這麼整齊。", 22, "s-txt"))
    o.append(T(134, 696, "雜訊自適應下限也試了（第 4 章）：TGT_PS 的背景雜訊只有 0.3–0.8 灰階，幾乎沒作用；真正有效的是取樣相位否決。", 22, "s-txt"))
    return svg("".join(o), "還沒解決：雜訊下限調低時，較吵的張會多報兩像素的亮點")


# ══════════════════════════════════════════════════ 3D 頁
def three_data():
    v = D["vignette"]
    curves = []
    for ccd in ("IP03", "IP02", "IP05"):
        e = v[ccd]
        curves.append(dict(ccd=ccd, env=e["env"][::2], mid=e["mid"], left=e["left"], right=e["right"],
                           lp=round(100 * e["left"] / e["mid"]), rp=round(100 * e["right"] / e["mid"])))
    tr = D["edge_track"]["IP01"]
    slices = {}
    for s, e in tr.items():
        if e:
            st = max(1, len(e) // 20)
            slices[s] = [[t0, t1] for t0, t1 in e[::st]]
    ed = _slice_edge()
    wd = sorted(t1 - t0 for e in tr.values() if e for t0, t1 in e)
    dw = wd[len(wd) // 2]
    L = D["layers"]
    lay3 = dict(w=L["hf"]["w"], h=L["hf"]["h"], b64=L["hf"]["b64"], x0=L["x0"],
                layers=[dict(name=la["name"], x0=la["x0"], x1=la["x1"], color=LAY_COL[la["name"]],
                             dist={"暗帶": "上下 7.0 px", "細紋帶": "上下 9.0 px", "亮線": "均勻", "dummy 欄": "上下 18.25 px", "圖樣": "同列左右比", "空白": "均勻"}[la["name"]]) for la in L["layers"]])
    return dict(defect=D["three"]["defect"], zones=D["three"]["zones"], layers=lay3,
                vignette=dict(thumb=data_uri("thumb_ip03.jpg"), curves=curves),
                track=dict(xmin=3470, xmax=3730, nslice=28, dw=dw, slices=slices, first=round(ed[1]), last=round(ed[28]),
                           roi=[dict(x=3564, s0=1, s1=14), dict(x=3618, s0=15, s1=28)]))


def three_box(scene, fallback, hint, aria):
    return ('<div class="three-box" data-scene="%s" role="region" aria-label="%s"><div class="three-stage"></div>'
            '<figure class="diagram three-fallback">%s</figure>'
            '<div class="three-ui"><button type="button" data-act="reset">重設視角</button></div>'
            '<div class="three-hint">%s</div></div>') % (scene, esc(aria), FIGS[fallback](), esc(hint))


# ══════════════════════════════════════════════════ 第二批圖：取樣相位、逐欄偏差、晶片邊分層、FFT、雜訊下限
# 原型 / Spark 的評測數字（2026-12-06 晚到 12-07；來源：主線回報與 scratchpad/edge/final_reg.out）
EVAL2 = dict(
    ps_final={"IP09": [[13, 0, 2], [17, 0, 2], [18, 0, 2]], "IP17": [[0, 8, 0], [0, 8, 0], [0, 9, 0]], "IP08": [[0, 0, 0], [0, 0, 0], [0, 1, 4]]},   # 下限 8 / 5 / 3 × 第 5 / 12 / 22 張（原型，92ae52a 的做法）
    ps_prev={"IP09": [[8, 3, 4], [26, 17, 25], [26, 21, 29]], "IP08": [[0, 0, 0], [0, 0, 0], [5, 42, 4]]},                                       # 上一版（每欄用圖樣的 Y 週期）
    ps_total=[26, 31, 38],                       # TGT_PS 15 台 × 3 張合計顆數，下限 8 / 5 / 3（原型）
    layer_inj=[("暗帶", 76, 80), ("細紋帶", 88, 91), ("dummy 欄", 94, 97), ("緊鄰幾格", 92, 97), ("圖樣最外 3 格", 92, 92), ("圖樣中間", 95, 95)],   # 對比 0.5、下限 5，2×2 ＋ 3×3 合計（原型）
    layer_inj03=[("暗帶", 15, 17), ("細紋帶", 43, 49), ("dummy 欄", 72, 76), ("圖樣中間", 86, 86)],                                                # 對比 0.3、下限 5
    layer_dist=[("暗帶", "7.0 px", 1.6, 7.1), ("細紋帶", "9.0 px", 2.0, 5.7), ("亮線", "均勻", 1.3, None), ("dummy 欄", "18.25 px", 2.0, None)],   # 上下差 %：用自己的距離 / 用圖樣的 18.5 px
    g_final=dict(f8=(11, 13, 3, 0.59), f5=(11, 13, 4, 0.94)),   # 原型 TGT_G：必抓 / 總數 / 弱 / 每張（34 張；IP05 第 29 張沒有配方 ROI 未評）
    ip01_sym=[221, 223], ip01_dyn=[0, 0],        # IP01 第 26 / 28 張，下限 8（原型）
    speed_g=2.62,                                # 952c594，TGT_G 配方 ROI（Spark）
)


def _tile(name, k, x, y, size, tile):
    """phase_tiles.png 裡第 k 張小圖（每張 tile × tile px）。"""
    return sub_image(name, x, y, size, size, k * tile, 0, tile, tile)


def fig_anim_phase():
    p = D["phase"]
    DUR = 12
    o = [T(30, 42, "真實影像（TGT_PS %s 第 %d 張）：同一列上連續 9 格的同一個小亮點（每格 11×11 px 放大）；週期 %.2f px" % (p["ccd"], p["slice"], p["p"]), 23, "s-txt2")]
    ks = list(range(-4, 5))
    sz, gap, x0, y0 = 150, 22, 30, 62
    ch = Chart(x0, y0 + sz + 64, 9 * (sz + gap) - gap, 150, 0, 9, 85, 115)
    o.append(rect(ch.x, ch.y, ch.w, ch.h, "s-box2", 4))
    for i, k in enumerate(ks):
        j = p["ks"].index(k)
        xx = x0 + i * (sz + gap)
        off, v = p["offs"][j], p["cen"][j]
        al = abs(off) < 0.12
        o.append(_tile("phase_tiles.png", j, xx, y0, sz, p["tile"]))
        o.append('<rect x="%.1f" y="%.1f" width="%d" height="%d" fill="none" stroke="%s" stroke-width="%d"/>' % (xx, y0, sz, sz, GRN if al else "var(--line2)", 5 if al else 2))
        o.append(T(xx + sz / 2, y0 + sz + 26, "第 %+d 格" % k if k else "中心", 20, "s-txt", "m", True))
        o.append(T(xx + sz / 2, y0 + sz + 50, "偏 %+.2f px" % off, 19, "s-t-ok" if al else "s-txt2", "m", al))
        bx = ch.px(i + 0.5)
        o.append('<rect x="%.1f" y="%.1f" width="70" height="%.1f" fill="var(--%s)" rx="4"/>' % (bx - 35, ch.py(v), ch.py(85) - ch.py(v), "ok" if al else "ink3"))
        o.append(T(bx, ch.py(v) - 8, "%.1f" % v, 21, "s-txt", "m", True))
    o.append(T(ch.x, ch.y + ch.h + 28, "↑ 每一格那個小亮點的灰階（3×3 平滑後，實測）：剛好對齊像素格的（綠）特別亮，每 4 格一次", 21, "s-txt2"))
    stops = []
    for i in range(9):
        stops += [(i * 100.0 / 9, "transform:translateX(%.1fpx)" % (i * (sz + gap))), ((i + 1) * 100.0 / 9 - 0.01, "transform:translateX(%.1fpx)" % (i * (sz + gap)))]
    nm = _kf("an-hop-ph", stops)
    o.append('<rect x="%.1f" y="%.1f" width="%d" height="%d" rx="6" fill="none" stroke="%s" stroke-width="5"%s/>' % (x0 - 7, y0 - 7, sz + 14, sz + 14, YEL, an(nm, DUR, "transform:translateX(%.1fpx);" % (4 * (sz + gap)))))
    # 下方：示意——像素格固定，小亮點落在格子的哪裡
    y1 = 500
    o.append(T(30, y1, "為什麼（示意）：像素格是固定的；週期 25.75 px → 每過一格，圖樣往右多偏 0.75 px，每 4 格回到原位", 23, "s-txt", bold=True))
    for i, (off, lab) in enumerate(((0.0, "對齊：一個像素吃到整顆"), (0.75, "偏 0.75 px：跨兩格"), (0.5, "偏 0.5 px：各一半"), (0.25, "偏 0.25 px：跨兩格"))):
        xx = 30 + i * 300
        cw = 70
        frac = off if off <= 0.5 else off - 1.0
        vals = [0.0, 0.0, 0.0]
        vals[1] = 1 - abs(frac)
        vals[2 if frac > 0 else 0] += abs(frac)
        for j in range(3):
            g_ = int(60 + 190 * vals[j])
            o.append('<rect x="%.1f" y="%d" width="%d" height="%d" fill="rgb(%d,%d,%d)" stroke="var(--ink2)" stroke-width="2"/>' % (xx + j * cw, y1 + 22, cw, cw, g_, g_, g_))
        o.append('<circle cx="%.1f" cy="%d" r="15" fill="none" stroke="%s" stroke-width="4"/>' % (xx + 1.5 * cw + frac * cw, y1 + 22 + cw / 2, YEL))
        o.append(T(xx + 1.5 * cw, y1 + 22 + cw + 28, lab, 19, "s-txt", "m", i == 0))
        o.append(T(xx + 1.5 * cw, y1 + 22 + cw + 54, "最亮的像素 = %d%%" % round(100 * max(vals)), 19, "s-t-ok" if i == 0 else "s-txt2", "m", i == 0))
    o.append(rect(1240, y1 + 10, 330, 150, "s-s-warn"))
    o.append(T(1260, y1 + 50, "和它比的 ±1、±2、±3 格", 21, "s-txt"))
    o.append(T(1260, y1 + 82, "都沒對齊 → 都比較暗", 21, "s-txt"))
    o.append(T(1260, y1 + 122, "→ 被當成「亮點缺陷」", 23, "s-t-bad", bold=True))
    o.append(T(30, 706, "黃圈 = 小亮點的實際位置（寬約 1 px）；方格 = 三個相鄰像素量到的亮度。三次內插補不回來（IP05：173 → 523 顆，反而更多）。", 20, "s-txt2"))
    return svg("".join(o), "取樣相位：週期 25.75 像素，圖樣上的小亮點每 4 格剛好對齊像素格一次，那一格特別亮")


def fig_phase_veto():
    p = D["phase"]
    o = [T(30, 46, "證據與對策（TGT_PS %s 第 %d 張，雜訊下限 %d，圖樣內部一塊 %d×%d px；本機重算）" % (p["ccd"], p["slice"], p["floor"], p["region"][2] - p["region"][0], p["region"][3] - p["region"][1]), 23, "s-txt", bold=True)]
    ch = Chart(90, 110, 620, 280, 0, 16, 0, max(p["hist4"]) * 1.2)
    o.append(ch.frame([0, 4, 8, 12, 16], [0, 20, 40, 60], ylabel="不否決時多報的 %d 顆：落在「每 4 個週期」裡的哪個位置（分 16 格）" % p["n"]))
    for i, v in enumerate(p["hist4"]):
        if v:
            o.append('<rect x="%.1f" y="%.1f" width="%.1f" height="%.1f" fill="var(--bad)" rx="3"/>' % (ch.px(i) + 3, ch.py(v), ch.px(i + 1) - ch.px(i) - 6, ch.py(0) - ch.py(v)))
            o.append(T(ch.px(i + 0.5), ch.py(v) - 8, str(v), 22, "s-txt", "m", True))
    o.append(T(ch.x + ch.w / 2, ch.y + ch.h + 60, "全部擠在同一個位置（頭尾兩格相鄰）＝ 鎖在圖樣單元的固定處", 21, "s-txt", "m", True))
    n12 = p["shapes"].get("1x2", 0)
    o.append(rect(90, 480, 620, 110, "s-box2"))
    o.append(T(114, 524, "%d 顆裡 %d 顆是 1×2 的亮點" % (p["n"], n12), 26, "s-txt", bold=True))
    o.append(T(114, 562, "其餘也都只有 2–6 個像素", 21, "s-txt2"))
    # 否決規則（用上面那顆的實際數字）
    X = 780
    o.append(T(X, 104, "取樣相位否決（定案版 952c594）：再看遠一點的第 4–8 格", 24, "s-txt", bold=True))
    o.append(rect(X, 124, 790, 118, "s-box"))
    o.append(T(X + 22, 164, "中心 %.1f；±1–3 格的第 2 大 %.1f → 亮了 %.1f（過下限，本來會報）" % (p["c"], p["hi2"], p["d"]), 22, "s-txt"))
    o.append(T(X + 22, 204, "第 4–8 格「左右成對平均」5 組：", 22, "s-txt"))
    bw = 132
    for i, v in enumerate(p["pairs"]):
        close = abs(p["c"] - v) < 0.5 * p["d"]
        xx = X + 22 + i * (bw + 14)
        o.append(rect(xx, 258, bw, 96, "s-s-ok" if close else "s-box2", 10))
        o.append(T(xx + bw / 2, 300, "%.1f" % v, 32, "s-txt", "m", True))
        o.append(T(xx + bw / 2, 336, "第 %d 格" % (i + 4), 19, "s-txt2", "m"))
        if close:
            o.append(T(xx + bw / 2, 380, "和中心只差 %.1f" % abs(p["c"] - v), 19, "s-t-ok", "m", True))
    o.append(rect(X, 400, 790, 84, "s-s-ok"))
    o.append(T(X + 22, 436, "有 1 組和中心接近（差不到「亮了多少」的一半 = %.1f）" % (0.5 * p["d"]), 22, "s-txt"))
    o.append(T(X + 22, 468, "→ 這是圖樣本來就有的亮點，不是缺陷 → 否決", 22, "s-txt", bold=True))
    cards = [("TGT_PS 15 台", "內部全清", "下限 3；IP03 / IP14 各剩 1 顆"), ("TGT_G", "逐筆相同", "和不否決比；必抓只漏 1 顆"), ("植入檢出", "不變", "TGT_PS 70.6%（下限 8）｜80.6%（下限 3）"), ("時間", "+0.12 ms", "每張（ip 實測）")]
    for i, (a, b, c_) in enumerate(cards):
        xx = X + i * 200
        o.append(rect(xx, 506, 190, 130, "s-box2", 10))
        o.append(T(xx + 95, 538, a, 19, "s-txt2", "m"))
        o.append(T(xx + 95, 578, b, 26, "s-txt", "m", True))
        for q, l in enumerate(c_.split("｜")):
            o.append(T(xx + 95, 604 + q * 20, l, 15, "s-txt2", "m"))
    o.append(rect(90, 620, 620, 96, "s-s-info"))
    o.append(T(114, 658, "為什麼用「左右成對平均」：靠影像邊亮度沿 X 變很快，", 20, "s-txt"))
    o.append(T(114, 688, "只看單側遠處的鄰點會誤把真的暗缺陷否決掉（83659d2 吃掉 1 顆）", 20, "s-txt"))
    o.append(T(X, 676, "三步：17ccf4f 只看同相位那一組 → 83659d2 第 4–8 格共 10 點 → 952c594 成對平均 5 組。", 20, "s-txt2"))
    o.append(T(X, 706, "右邊四格是上ip、下ip 的實測；左邊的直方圖與上面的數字是用同一張影像在本機重算的。", 20, "s-txt2"))
    return svg("".join(o), "取樣相位否決：多報的小亮點全部鎖在每四個週期的同一個位置；再看第四到第八格的成對平均就能分辨")


def fig_colfix():
    cc = D["colcal"]
    e = cc["IP05"]
    n = len(e["gain_g"])
    lo, hi = 0.96, 1.07
    ch = Chart(100, 110, 980, 380, e["x0"], e["x0"] + n, lo, hi)
    o = [T(30, 46, "感測器每一欄的增益都差一點點，而且是固定的（IP05，X %d–%d；兩個型號各自量到的表疊在一起）" % (e["x0"], e["x0"] + n), 23, "s-txt", bold=True)]
    o.append(ch.frame([e["x0"], e["x0"] + n // 2, e["x0"] + n], [0.98, 1.00, 1.02, 1.04, 1.06], yfmt="%.2f", xlabel="欄位置 X（px）", ylabel="每一欄的增益（1.00 = 和左右鄰欄一樣）"))
    o.append(ch.poly([(e["x0"] + i, v) for i, v in enumerate(e["gain_g"])], "var(--acc)", 3.5))
    o.append(ch.poly([(e["x0"] + i, v) for i, v in enumerate(e["gain_ps"])], "var(--warn)", 2.2, "5 4"))
    o.append('<rect x="120" y="582" width="40" height="8" fill="var(--acc)"/>' + T(170, 594, "用 TGT_G 的影像量到的", 22, "s-txt"))
    o.append('<line x1="480" y1="586" x2="520" y2="586" stroke="var(--warn)" stroke-width="4" stroke-dasharray="6 4"/>' + T(530, 594, "用 TGT_PS 的影像量到的", 22, "s-txt"))
    o.append(T(100, 644, "兩條線幾乎重疊 → 這是相機本身的特性，和拍什麼型號無關。", 23, "s-txt", bold=True))
    o.append(T(100, 680, "RowStat 是同列跨欄比較，所以某一欄偏亮 1–2% 就會變成「那一欄一直多報」。", 21, "s-txt"))
    X = 1130
    st = [("兩個型號的表相關", "%.3f / %.3f" % (cc["IP05"]["corr"], cc["IP03"]["corr"]), "IP05 / IP03"),
          ("增益偏差（標準差）", "約 %.0f%%" % (100 * cc["IP05"]["std"]), "個別欄 +%.0f–%.0f%%" % (100 * (cc["IP05"]["gmax"] - 1), 100 * (cc["IP03"]["gmax"] - 1))),
          ("同一台不同張", "0.97–0.98", "逐欄殘差的相關")]
    for i, (a, b, c_) in enumerate(st):
        yy = 100 + i * 122
        o.append(rect(X, yy, 440, 108, "s-box"))
        o.append(T(X + 22, yy + 36, a, 20, "s-txt2"))
        o.append(T(X + 22, yy + 76, b, 32, "s-txt", bold=True))
        o.append(T(X + 250, yy + 76, c_, 19, "s-txt2"))
    o.append(rect(X, 474, 440, 116, "s-s-ok"))
    o.append(T(X + 22, 512, "跑幾張量一張表，之後直接除掉", 22, "s-txt", bold=True))
    o.append(T(X + 22, 546, "IP05 下限 8：78 / 173 / 214", 21, "s-txt"))
    o.append(T(X + 22, 576, "→ 27 / 38 / 45 顆（ip）", 21, "s-txt"))
    o.append(rect(X, 604, 440, 112, "s-s-warn"))
    o.append(T(X + 22, 642, "決定：預設不用（功能保留）", 22, "s-txt", bold=True))
    o.append(T(X + 22, 674, "有了取樣相位否決後幾乎沒有額外好處", 19, "s-txt"))
    o.append(T(X + 22, 700, "（15 台只差 1 顆；IP09 邊緣反而變差）", 19, "s-txt"))
    return svg("".join(o), "逐欄固定圖樣：感測器每一欄的增益偏差是固定的，兩個型號量到的表相關零點九九")


LAY_COL = {"空白": "#9aa6b2", "暗帶": "#6a3cb4", "細紋帶": "#0b7d8c", "亮線": "#ffd21f", "dummy 欄": "#ff7ad9", "圖樣": "#22c55e"}


def fig_layers():
    L = D["layers"]
    s = 3.5
    x0, y0 = 60, 176
    rows = 100
    W, H = (L["x1"] - L["x0"]) * s, rows * s
    o = [T(60, 36, "真實影像（TGT_PS %s 第 %d 張，X %d–%d，放大 3.5 倍）：晶片邊不是一條線，是一層一層的" % (L["ccd"], L["slice"], L["x0"], L["x1"]), 22, "s-txt2"),
         sub_image("layers_ip09.png", x0, y0, W, H, 0, 0, L["x1"] - L["x0"], rows)]
    dist = {n: (d, r, r185) for n, d, r, r185 in EVAL2["layer_dist"]}
    for i, la in enumerate(L["layers"]):
        xa, xb = x0 + (la["x0"] - L["x0"]) * s, x0 + (la["x1"] - L["x0"]) * s
        col = LAY_COL[la["name"]]
        o.append('<rect x="%.1f" y="%.1f" width="%.1f" height="14" fill="%s"/>' % (xa, y0 - 18, xb - xa, col))
        if i:
            o.append(cline(xa, y0 - 18, xa, y0 + H, col, 2.5, "8 6"))
        mid = (xa + xb) / 2
        narrow = xb - xa < 110
        ty = y0 - 70 if not narrow else (y0 - 104 if la["name"] == "亮線" else y0 - 70)
        tx = mid if not narrow else (mid - 30 if la["name"] == "亮線" else mid + 50)
        o.append(T(tx, ty, la["name"], 24, "s-txt", "m", True))
        o.append(T(tx, ty + 26, "亮度 %d" % round(la["mean"]), 18, "s-txt2", "m"))
        if narrow:
            o.append(line(tx, ty + 32, mid, y0 - 20, "s-thin"))
    # 下方：每層自己的上下距離
    yb = y0 + H + 28
    o.append(T(60, yb + 6, "每一層沿掃描方向（上下）都有自己的重複距離；用對的距離比，上下差都只有亮度的 1–2%（原型量測）", 22, "s-txt", bold=True))
    cells = [("暗帶", "7.0 px"), ("細紋帶", "9.0 px"), ("亮線", "均勻"), ("dummy 欄", "18.25 px")]
    for i, (n, dtxt) in enumerate(cells):
        d, r, r185 = dist[n]
        xx = 60 + i * 300
        o.append(rect(xx, yb + 22, 284, 92, "s-box", 10))
        o.append('<rect x="%.1f" y="%.1f" width="10" height="92" fill="%s"/>' % (xx, yb + 22, LAY_COL[n]))
        o.append(T(xx + 26, yb + 54, n, 21, "s-txt", bold=True) + T(xx + 136, yb + 54, dtxt, 23, "s-txt", bold=True))
        o.append(T(xx + 26, yb + 84, "上下差 %.1f%%" % r, 19, "s-t-ok", bold=True) + (T(xx + 136, yb + 84, "（用 18.5 px：%.1f%%）" % r185, 17, "s-t-bad") if r185 else ""))
    o.append(rect(1260, yb + 22, 310, 92, "s-s-warn", 10))
    o.append(T(1280, yb + 56, "轉換區超過 200 px", 22, "s-txt", bold=True))
    o.append(T(1280, yb + 86, "原本往內只找 6 個週期 → 不夠", 18, "s-txt"))
    return svg("".join(o), "晶片邊的分層：空白、暗帶、細紋帶、亮線、dummy 欄、圖樣，每一層沿掃描方向都有自己的重複距離")


def fig_anim_coldist():
    L = D["layers"]
    dm = L["demo"]["細紋帶"]
    cc = L["col_crop"]
    DUR = 14
    s = 6.6
    x0, y0 = 60, 76
    W, H = cc["w"] * s, cc["h"] * s
    o = [T(60, 44, "細紋帶的一欄（X %d，真實影像放大）" % dm["x"], 21, "s-txt2"), image("layers_col.png", x0, y0, W, H)]
    cx, cy = x0 + (dm["x"] - cc["x0"] + 0.5) * s, y0 + H / 2
    o.append(cline(cx, y0, cx, y0 + H, CYA, 1.5, "5 5"))
    ds, rs = dm["d"], dm["r"]
    sel = [(d, r) for d, r in zip(ds, rs) if d >= 6]
    best = 9.0
    ch = Chart(420, 110, 700, 380, 6, 26, 0, 18)
    o.append(ch.frame([6, 9, 13, 18, 22, 26], [0, 6, 12, 18], xlabel="試的上下距離（px）", ylabel="這一欄：中心和「上下成對平均」差多少（佔亮度 %，實測）"))
    o.append(ch.poly(sel, "var(--acc)", 4))
    o.append(ch.hline(6, "var(--bad)", "超過 6% = 找不到像樣的距離 → 這一欄不檢", size=19))
    rb = [r for d, r in sel if d == best][0]
    o.append('<circle cx="%.1f" cy="%.1f" r="12" fill="none" stroke="var(--ok)" stroke-width="5"/>' % (ch.px(best), ch.py(rb)))
    o.append(T(ch.px(best) + 16, ch.py(rb) + 34, "9 px：差 %.1f%%" % rb, 22, "s-t-ok", bold=True))
    # 動畫：距離從 6 掃到 26，圖上的點與左邊的兩個鄰點一起動
    st_dot, st_up, st_dn = [], [], []
    step = [(d, r) for d, r in sel if abs(d * 2 - round(d * 2)) < 1e-6]
    for i, (d, r) in enumerate(step):
        pc = i * 88.0 / (len(step) - 1)
        st_dot.append((pc, "transform:translate(%.1fpx,%.1fpx)" % (ch.px(d) - ch.px(best), ch.py(min(r, 18)) - ch.py(rb))))
        st_up.append((pc, "transform:translateY(%.1fpx)" % (-(d - best) * s)))
        st_dn.append((pc, "transform:translateY(%.1fpx)" % ((d - best) * s)))
    for lst in (st_dot, st_up, st_dn):
        lst += [(92, "transform:translate(0px,0px)"), (100, "transform:translate(0px,0px)")]
    o.append('<circle cx="%.1f" cy="%.1f" r="9" fill="%s"%s/>' % (ch.px(best), ch.py(rb), "var(--warn)", an(_kf("an-cd-dot", st_dot), DUR)))
    o.append(G(ring(cx, cy - best * s, 13, YEL), an(_kf("an-cd-up", st_up), DUR)))
    o.append(G(ring(cx, cy + best * s, 13, YEL), an(_kf("an-cd-dn", st_dn), DUR)))
    o.append(ring(cx, cy, 15, RED, 5))
    o.append(T(x0, y0 + H + 30, "紅 = 要判的像素；黃 = 上下各隔一個距離", 19, "s-txt2"))
    o.append(T(420, 600, "距離對了（9、13 px…）上下兩點和中心一樣 → 差很小。", 21, "s-txt"))
    o.append(T(420, 634, "每一欄各自找「差最小」的距離（6–26 px），不用人設定。", 21, "s-txt", bold=True))
    X = 1170
    rules = [("① 找距離", "每一欄自己找上下最像的距離"), ("② 比", "和同欄上下 1、2、3 個距離的成對平均比"), ("③ 下限", "max（固定下限，3 × 這一欄的上下差）"), ("④ 找不到", "上下差 > 亮度 6% → 這一欄不檢")]
    for i, (a, b) in enumerate(rules):
        yy = 110 + i * 100
        o.append(rect(X, yy, 400, 86, "s-box", 10))
        o.append(T(X + 20, yy + 34, a, 23, "s-txt", bold=True))
        o.append(T(X + 20, yy + 66, b, 18, "s-txt"))
    o.append(rect(X, 520, 400, 96, "s-s-ok", 10))
    o.append(T(X + 20, 556, "ip 實測（92ae52a 起）", 22, "s-t-ok", bold=True))
    o.append(T(X + 20, 588, "與原型逐格一致；選距離的中位數在 GPU 算", 18, "s-txt"))
    o.append(T(420, 690, "同一張圖上其他層：暗帶在 7 / 10 px、dummy 欄與圖樣在 18 px 附近最小（各欄自己量）。", 20, "s-txt2"))
    return svg("".join(o), "轉換區每一欄自己找上下最像的距離：細紋帶在九像素時上下差最小")


def _old_fig_snake_sub():
    sn = D["snake"]
    sh = sn["shift"]
    n = len(sh)
    ys = [(i + 0.5) * sn["step"] for i in range(n)]
    lo, hi = min(sh) - 1, max(sh) + 1
    ch = Chart(110, 110, 1000, 430, 0, n * sn["step"], lo, hi)
    o = [T(30, 46, "同一張影像內晶片邊左右移多少（TGT_PS %s 第 %d 張；每 32 列用轉換區的橫向輪廓對位，本機實測）" % (sn["ccd"], sn["slice"]), 23, "s-txt", bold=True)]
    o.append(ch.frame([0, 1000, 2000, 3000, 4000, 5000], list(range(int(lo // 2 * 2), int(hi) + 1, 2)), xlabel="列（沿掃描方向）", ylabel="晶片邊的橫向位移（px；相對於這張的中間）"))
    for a, b in ((0, 256), (n * sn["step"] - 256, n * sn["step"])):
        o.append('<rect x="%.1f" y="%.1f" width="%.1f" height="%.1f" fill="var(--warn)" fill-opacity="0.16"/>' % (ch.px(a), ch.y, ch.px(b) - ch.px(a), ch.h))
    st = []
    for i, v in enumerate(sn["shift64"]):
        st += [(i * 64, v), ((i + 1) * 64, v)]
    o.append(ch.poly(st, "var(--bad)", 2.5))
    o.append(ch.poly(list(zip(ys, sh)), "var(--acc)", 4))
    o.append('<rect x="130" y="626" width="40" height="8" fill="var(--acc)"/>' + T(180, 638, "每 32 列、次像素（新）", 22, "s-txt"))
    o.append('<rect x="480" y="626" width="40" height="8" fill="var(--bad)"/>' + T(530, 638, "每 64 列、整數（原本）", 22, "s-txt"))
    o.append(T(ch.px(128), ch.y + 28, "頭", 22, "s-t-warn", "m", True) + T(ch.px(n * sn["step"] - 128), ch.y + 28, "尾", 22, "s-t-warn", "m", True))
    d_head = sh[7] - sh[0]
    X = 1160
    o.append(rect(X, 110, 410, 170, "s-s-warn"))
    o.append(T(X + 22, 152, "頭尾蛇行最快", 26, "s-txt", bold=True))
    o.append(T(X + 22, 194, "開頭 256 列就移了 %.1f px" % abs(d_head), 22, "s-txt"))
    o.append(T(X + 22, 228, "（%.1f → %.1f）" % (sh[0], sh[7]), 20, "s-txt2"))
    o.append(T(X + 22, 260, "中段幾乎不動", 20, "s-txt2"))
    o.append(rect(X, 300, 410, 200, "s-box2"))
    o.append(T(X + 22, 342, "為什麼要次像素", 22, "s-txt2"))
    o.append(T(X + 22, 380, "轉換區的每一層都很細，", 21, "s-txt"))
    o.append(T(X + 22, 412, "上下比的時候鄰點要跟著邊移；", 21, "s-txt"))
    o.append(T(X + 22, 444, "差 0.5 px 就會把正常的紋路", 21, "s-txt"))
    o.append(T(X + 22, 476, "當成缺陷", 21, "s-txt"))
    o.append(rect(X, 520, 410, 110, "s-s-ok"))
    o.append(T(X + 22, 560, "新做法（92ae52a）", 22, "s-txt", bold=True))
    o.append(T(X + 22, 594, "每 32 列對位一次，取到小數", 20, "s-txt"))
    o.append(T(110, 690, "IP09 第 5 張的邊緣誤報原本集中在頭尾 200 列，就是因為每 64 列一個整數值跟不上。", 21, "s-txt2"))
    return svg("".join(o), "蛇行次像素追蹤：一張影像的頭尾兩百列晶片邊移得最快，每六十四列一個整數值跟不上")


def fig_layer_result():
    E = EVAL2
    o = [T(30, 46, "晶片邊每層各自的上下距離（TGT_PS）：圖是 CPU 原型的數字；ip 實測與原型逐格一致", 24, "s-txt", bold=True)]
    # 左：三台 × 三張的顆數（下限 5）
    ch = Chart(100, 120, 600, 300, 0, 6, 0, 30)
    o.append(ch.frame([], [0, 10, 20, 30], ylabel="每張顆數（雜訊下限 5；上一版 → 新做法）"))
    items = [("IP09", 0, "第 5 張"), ("IP09", 1, "第 12 張"), ("IP09", 2, "第 22 張"), ("IP08", 0, "第 5 張"), ("IP08", 1, "第 12 張"), ("IP08", 2, "第 22 張")]
    for i, (ccd, j, lab) in enumerate(items):
        a = E["ps_prev"][ccd][1][j]
        b = E["ps_final"][ccd][1][j]
        for xx, v, col in ((ch.px(i + 0.32), a, "var(--bad)"), (ch.px(i + 0.68), b, "var(--ok)")):
            o.append('<rect x="%.1f" y="%.1f" width="30" height="%.1f" fill="%s" rx="3"/>' % (xx - 15, min(ch.py(v), ch.py(0) - 3), max(ch.py(0) - ch.py(v), 3), col))
            o.append(T(xx, min(ch.py(v), ch.py(0) - 3) - 7, str(v), 19, "s-txt", "m", True))
        o.append(T(ch.px(i + 0.5), ch.y + ch.h + 26, ccd, 19, "s-txt", "m", True) + T(ch.px(i + 0.5), ch.y + ch.h + 48, lab, 16, "s-txt2", "m"))
    o.append('<rect x="120" y="500" width="26" height="20" fill="var(--bad)" rx="3"/>' + T(154, 517, "上一版（每欄用圖樣的 Y 週期）", 19, "s-txt"))
    o.append('<rect x="460" y="500" width="26" height="20" fill="var(--ok)" rx="3"/>' + T(494, 517, "新做法", 19, "s-txt"))
    o.append(rect(100, 546, 600, 170, "s-box2"))
    o.append(T(122, 582, "之後在 ip 上（預設參數）：", 20, "s-txt2"))
    o.append(T(122, 614, "IP09 第 5 張頂端的 13–18 顆 → 接力追蹤後 0 顆", 20, "s-txt", bold=True))
    o.append(T(122, 644, "IP17 第 12 張 6 顆：空白區裡真的有兩個深色標記", 20, "s-txt"))
    o.append(T(122, 674, "TGT_PS 15 台 × 3 張：每張平均 0.6 顆", 20, "s-txt"))
    o.append(T(122, 704, "TGT_G：必抓 12 / 13、已知誤判 0、每張 0.71 顆", 20, "s-txt"))
    # 右：各層植入檢出率
    X = 800
    o.append(T(X, 104, "各層的植入檢出率（CPU 原型；2×2 ＋ 3×3；雜訊下限 5）", 22, "s-txt", bold=True))
    for i, (n, lo, hi) in enumerate(E["layer_inj"]):
        yy = 126 + i * 54
        o.append(T(X + 150, yy + 28, n, 20, "s-txt", "e", True))
        o.append('<rect x="%d" y="%d" width="%.1f" height="30" fill="var(--ok)" rx="4"/>' % (X + 164, yy + 6, hi * 4.6))
        o.append(T(X + 172 + hi * 4.6, yy + 28, ("%d–%d%%" % (lo, hi)) if lo != hi else "%d%%" % hi, 20, "s-txt", bold=True))
    o.append(T(X + 164, 126 + 6 * 54 + 22, "↑ 對比 0.5：每一層都和圖樣中間差不多", 19, "s-t-ok", bold=True))
    o.append(rect(X, 500, 770, 122, "s-s-warn"))
    o.append(T(X + 22, 536, "對比 0.3 時，暗的層受固定下限限制（灰階只有 22 / 41）", 21, "s-txt", bold=True))
    o.append(T(X + 22, 570, "　".join("%s %s%%" % (n, ("%d–%d" % (lo, hi)) if lo != hi else str(hi)) for n, lo, hi in E["layer_inj03"]), 20, "s-txt"))
    o.append(T(X + 22, 602, "對比 0.3 在灰階 22 上只差 6–7 灰階，接近下限 5", 18, "s-txt2"))
    o.append(rect(X, 640, 770, 76, "s-box2"))
    o.append(T(X + 22, 672, "TGT_G IP01（同一套做法）：dummy 欄 98–99%、圖樣最外 3 格 100%、中間 100%", 20, "s-txt"))
    o.append(T(X + 22, 702, "IP01 第 26 / 28 張（原型）：一律對稱 %d / %d 顆 → %d / %d 顆" % (E["ip01_sym"][0], E["ip01_sym"][1], E["ip01_dyn"][0], E["ip01_dyn"][1]), 20, "s-txt"))
    return svg("".join(o), "晶片邊每層各自的上下距離：原型結果，各層的植入檢出率都接近圖樣中間")


def fig_fft():
    o = [T(30, 46, "「不能用 FFT 和反 FFT 快速濾除不同週期的影像嗎？」——原型試了（逐列 FFT、1024 px 一塊、自動挖掉週期的峰）", 23, "s-txt", bold=True)]
    rows = [("IP05 第 12 張", "週期剛好 25.75 px", "0 顆", "68.3%", "s-s-ok", "可行"),
            ("IP18 第 12 張", "週期會漂（25.59–25.60）", "1087 顆", "41.5%", "s-s-bad", "峰變寬，挖不乾淨"),
            ("IP09 第 5 張", "含晶片邊", "6712 顆", "—", "s-s-bad", "全在晶片邊 320 px 內（振鈴）")]
    heads = [("影像", 60), ("特性", 330), ("原圖多報", 760), ("植入檢出", 960), ("結果", 1150)]
    for h, x in heads:
        o.append(T(x, 110, h, 21, "s-txt2", bold=True))
    for i, (a, b, c_, d, cls, e) in enumerate(rows):
        yy = 130 + i * 100
        o.append(rect(40, yy, 1520, 84, cls, 12))
        o.append(T(60, yy + 52, a, 25, "s-txt", bold=True) + T(330, yy + 52, b, 22, "s-txt") + T(760, yy + 54, c_, 30, "s-txt", bold=True) +
                 T(960, yy + 54, d, 30, "s-txt", bold=True) + T(1150, yy + 52, e, 22, "s-txt"))
    y = 450
    o.append(T(40, y + 10, "同一件事的兩種算法", 24, "s-txt", bold=True))
    for i, (t, ls, cls) in enumerate((("FFT 挖峰", ["把「每隔一個週期重複」的成分從頻率上拿掉", "週期要很準、整塊都要是同一種圖樣", "遇到邊界會振鈴，影響幾百 px"], "s-box"),
                                      ("和隔幾個週期的鄰點比（現在的做法）", ["直接拿隔一個週期的像素相減", "週期可以每欄不同、每層不同", "只影響鄰點碰到的那幾格"], "s-s-ok"))):
        xx = 40 + i * 770
        o.append(rect(xx, y + 30, 750, 170, cls, 12))
        o.append(T(xx + 24, y + 70, t, 24, "s-txt", bold=True))
        for j, l in enumerate(ls):
            o.append(T(xx + 24, y + 106 + j * 30, l, 20, "s-txt"))
    o.append(rect(40, 666, 1520, 56, "s-s-info", 10))
    o.append(T(64, 702, "結論：FFT 放在「跑一片」的校準階段找各層的週期；線上維持同列 / 同欄比較。（CPU 每張 1.6 秒只是參考，GPU 時間沒量。）", 21, "s-txt"))
    return svg("".join(o), "FFT 挖峰和鄰點相減是同一件事的兩種算法；週期會漂或遇到晶片邊時 FFT 效果差")


def fig_noise_adapt():
    nm = D.get("noise_map", {})
    o = [T(30, 46, "雜訊自適應下限：下限 = max（固定下限，K × 這一塊量到的雜訊）；每 64×64 px 一塊", 24, "s-txt", bold=True)]
    o.append(T(40, 96, "T320 IP22 第 15 張（縮圖）", 21, "s-txt2") + image("noise_t320_thumb.jpg", 40, 110, 530, 325, pix=False))
    o.append(T(610, 96, "每塊的雜訊（越亮越吵；本機示意計算）", 21, "s-txt2") + image("noise_t320_map.png", 610, 110, 530, 325))
    o.append(arrow(574, 272, 606, 272, "var(--ink2)", 4))
    o.append(T(40, 476, "圖樣區很安靜（多數區塊約 %.1f 灰階）；非圖樣區、邊框很吵（最高 %.0f）→ 固定下限在那裡會大量多報" % (nm.get("p50", 0), nm.get("mx", 0)), 21, "s-txt"))
    X = 1190
    cards = [("s-s-ok", "T320 IP22 第 15 張", "506 → 72 顆", "第一版量到的；最終版是 244 → 56"),
             ("s-box2", "量雜訊的 kernel", "6.63 → 0.46 ms", "改寫後；開啟時每張多約 0.65 ms"),
             ("s-s-warn", "TGT_G / TGT_PS", "等於沒作用", "背景雜訊只有 0.3–0.8 灰階，5σ 沒超過 3")]
    for i, (cls, a, b, c_) in enumerate(cards):
        yy = 96 + i * 130
        o.append(rect(X, yy, 380, 116, cls))
        o.append(T(X + 20, yy + 34, a, 20, "s-txt2") + T(X + 20, yy + 74, b, 30, "s-txt", bold=True) + T(X + 20, yy + 102, c_, 17, "s-txt"))
    o.append(rect(40, 520, 1530, 190, "s-box2"))
    o.append(T(64, 560, "所以 IP18 低下限多報的不是「那一張比較吵」這麼簡單", 23, "s-txt", bold=True))
    o.append(T(64, 598, "後來查到真正的原因是取樣相位（對齊像素格的小亮點）與逐欄偏差：加上取樣相位否決後，TGT_PS 15 台圖樣內部在下限 3 也全清。", 20, "s-txt"))
    o.append(T(64, 632, "最終版把它設成預設（RowStatSigmaK = 5）：下限 = max(3, 5σ)。T320 IP22 第 15 張 244 → 56 顆；TGT_G 與固定下限 3 逐筆相同。", 20, "s-txt"))
    o.append(T(64, 676, "右上的雜訊圖是用「同列隔一個週期相減的離散度」在本機算的示意，和 kernel 的算法不完全相同。", 18, "s-txt2"))
    return svg("".join(o), "雜訊自適應下限：下限跟著每個區塊的雜訊走，主要壓非圖樣區的多報")


# ── 版本演進新增的四站
def fig_evo10():
    def b(x, y, w, h):
        return (rect(x + 10, y + 20, 300, 150, "s-box", 8) + T(x + 160, y + 80, "下限 = 8", 34, "s-txt", "m", True) + T(x + 160, y + 124, "整張同一個值", 21, "s-txt2", "m") +
                _lines(x + 340, y + 50, ["圖樣區安靜、", "非圖樣區與邊框吵", "→ 吵的地方多報"], 23, 38))

    def a(x, y, w, h):
        return (image("noise_t320_map.png", x + 10, y + 6, 300, 184) + T(x + 160, y + 216, "每 64×64 一塊的雜訊（示意）", 18, "s-txt2", "m") +
                _lines(x + 340, y + 50, ["下限 = max（固定，", "K × 這一塊的雜訊）", "吵的地方自動放寬"], 23, 38))
    return svg(_evo(14, "整張同一個雜訊下限", "雜訊自適應下限", ["新增", "de549b1", "→ 6ac5fd0"], b, a,
                    ["每塊量雜訊", "RowStatSigmaK", "量測 kernel 加速"],
                    [("506 → 72", "T320 IP22 第 15 張｜（顆）"), ("6.63→0.46", "ms：量雜訊的 kernel"), ("+0.65 ms", "開啟時每張")],
                    "TGT_G / TGT_PS 的背景雜訊只有 0.3–0.8 灰階，5σ 沒超過 3 → 這兩個型號等於沒作用。當時預設關，第 18 站改成預設 5σ。"), "第 14 站：雜訊自適應下限")


def fig_evo11():
    e = D["colcal"]["IP05"]
    n = len(e["gain_g"])

    def curve(x, y, w, h, flat):
        ch = Chart(x, y, w, h, 0, n, 0.96, 1.07)
        o = rect(x, y, w, h, "s-box2", 4)
        if flat:
            return o + ch.poly([(0, 1.0), (n, 1.0)], "var(--ok)", 4)
        return o + ch.poly(list(enumerate(e["gain_g"])), "var(--bad)", 2.5)

    def b(x, y, w, h):
        return curve(x + 10, y + 6, w - 20, 170, False) + _lines(x + 10, y + 214, ["每一欄的增益差約 1%（個別欄 +5–13%）", "同列跨欄比較 → 固定幾欄一直多報"], 21, 34)

    def a(x, y, w, h):
        return curve(x + 10, y + 6, w - 20, 170, True) + _lines(x + 10, y + 214, ["跑幾張量一張表（增益 ＋ 偏移），之後直接校正", "兩個型號量到的表相關 0.99 → 是相機的特性"], 21, 34)
    return svg(_evo(15, "每一欄的增益不一樣", "逐欄固定圖樣校正表", ["新增", "8d17a6a"], b, a,
                    ["跑幾張量表", "--col-cal-dir", "找邊加寬"],
                    [("173 → 38", "IP05 第 12 張｜下限 8（顆）"), ("0.99", "兩個型號的表相關"), ("預設不用", "有取樣相位否決後｜15 台只差 1 顆")],
                    "同一版也把找邊的範圍加寬：TGT_PS 的晶片邊轉換區超過 200 px，原本只往內找 6 個週期。"), "第 15 站：逐欄固定圖樣校正表")


def fig_evo12():
    p = D["phase"]

    def tiles(x, y, sz, hl):
        o = ""
        for i, k in enumerate(range(-4, 5)):
            j = p["ks"].index(k)
            xx = x + i * (sz + 6)
            al = abs(p["offs"][j]) < 0.12
            o += _tile("phase_tiles.png", j, xx, y, sz, p["tile"])
            o += '<rect x="%.1f" y="%.1f" width="%d" height="%d" fill="none" stroke="%s" stroke-width="%d"/>' % (xx, y, sz, sz, (GRN if al else "var(--line2)") if hl else "var(--line2)", 4 if (al and hl) else 1.5)
        return o

    def b(x, y, w, h):
        return (tiles(x + 6, y + 10, 64, False) + T(x + 10, y + 112, "同一個小亮點，連續 9 格（真實影像）", 18, "s-txt2") +
                _lines(x + 10, y + 160, ["只和 ±1、±2、±3 格比", "剛好對齊像素格的那一格特別亮", "→ 被當成亮點缺陷（1×2）"], 22, 36))

    def a(x, y, w, h):
        return (tiles(x + 6, y + 10, 64, True) + T(x + 10, y + 112, "綠框 = 同樣對齊的格（每 4 格一次）", 18, "s-txt2") +
                _lines(x + 10, y + 160, ["再看第 4–8 格的左右成對平均", "有 1 組和中心接近 → 是圖樣本來就有的", "→ 否決，不當缺陷"], 22, 36))
    return svg(_evo(16, "對齊像素格的小亮點被當成缺陷", "取樣相位否決", ["三步", "17ccf4f → 83659d2", "→ 952c594"], b, a,
                    ["只看同相位那組", "第 4–8 格共 10 點", "成對平均 5 組（定案）"],
                    [("27/38/45→0", "IP05 下限 8｜三張的顆數"), ("全清", "TGT_PS 15 台內部｜下限 3"), ("+0.12 ms", "每張；TGT_G 2.62 ms")],
                    "第二步曾吃掉 TGT_G 一顆弱的真暗缺陷（IP03 第 3 張，靠影像右邊亮度變很快）→ 改成左右成對平均後，TGT_G 與不否決逐筆相同。"), "第 16 站：取樣相位否決的三步演進")


def fig_evo13():
    L = D["layers"]

    def pic(x, y, w, same):
        s = w / (L["x1"] - L["x0"])
        hh = 60 * s
        o = sub_image("layers_ip09.png", x, y, w, hh, 0, 0, L["x1"] - L["x0"], 60)
        for la in L["layers"]:
            xa, xb = x + (la["x0"] - L["x0"]) * s, x + (la["x1"] - L["x0"]) * s
            col = "#9aa6b2" if same else LAY_COL[la["name"]]
            if la["name"] in ("暗帶", "細紋帶", "dummy 欄"):
                o += '<rect x="%.1f" y="%.1f" width="%.1f" height="12" fill="%s"/>' % (xa, y + hh + 4, xb - xa, col)
                d = "18.5" if same else {"暗帶": "7.0", "細紋帶": "9.0", "dummy 欄": "18.25"}[la["name"]]
                o += T((xa + xb) / 2, y + hh + 40, d, 18, "s-txt", "m", True)
        o += T(x, y + hh + 40, "上下距離", 16, "s-txt2")
        return o, hh

    def b(x, y, w, h):
        p_, hh = pic(x + 70, y + 6, w - 90, True)
        return p_ + _lines(x + 10, y + hh + 84, ["轉換區每一欄都用圖樣的 Y 週期比", "暗帶、細紋帶的紋路不是這個距離 → 整條多報", "蛇行每 64 列一個整數值，頭尾跟不上"], 21, 34)

    def a(x, y, w, h):
        p_, hh = pic(x + 70, y + 6, w - 90, False)
        return p_ + _lines(x + 10, y + hh + 84, ["每一欄自己找上下最像的距離（6–26 px）", "下限 = max（固定，3 × 該欄上下差）", "蛇行每 32 列、次像素；找邊往內 14 個週期"], 21, 34)
    E = EVAL2
    return svg(_evo(17, "轉換區用圖樣的距離比", "每一層用自己的上下距離", ["ip 實測", "92ae52a"], b, a,
                    ["每欄自己找距離", "蛇行次像素追蹤", "找邊往內 14 個週期", "弱邊界併入"],
                    [("直條消失", "TGT_PS IP08 / IP17 邊緣｜與原型逐格一致"), ("76–97 %", "各層植入檢出（CPU 原型）｜對比 0.5、下限 5"), ("10 / 55 / 22", "回歸全過；nvcc 一次編過")],
                    "Addis：「請再找尋更好的方案避免邊緣殘留問題，讓該檢查的都檢查的到」。實測後剩三個問題（頂端殘留、多 1.3 ms、IP08 右側多 4 顆）→ 第 18 站。"), "第 17 站：晶片邊每一層用自己的上下距離")


# ══════════════════════════════════════════════════ 最終版（blob-legacy e8dd824；結果與 caec810 / 0452fa6 逐筆相同；兩台 Spark GPU 實測，2026-12-07）
FINAL = dict(
    g=dict(must=(12, 13), false=(0, 81), weak=(3, 8), avg=0.71, avg_f8=0.63, per={"IP01": 0.0, "IP02": 1.2, "IP03": 0.5, "IP04": 0.8, "IP05": 1.5, "IP08": 0.2},
           gpu=3.29, gpu_f3=2.70, gpu_f8=2.58),
    ps=dict(must=(3, 3), weak=(1, 1), avg=0.6, nz={"IP08": [0, 0, 4], "IP09": [0, 0, 3], "IP17": [0, 6, 1], "IP14": [0, 1, 0], "IP11": [0, 0, 1], "IP12": [0, 0, 1], "IP19": [0, 0, 1]}, zero=8,
            gpu_ip18=1.05, gpu_ip09=1.11, gpu_ip02=4.00, gpu_slow=1.64),
    t320=dict(avg=11.9, avg_f8=36.7, ip22=(244, 56)),
    inj=dict(g=dict(all=50.9, f8=38.5, n="177/348", c=54.8, e=47.6, con=(27.5, 52.4, 76.0), px2=24.8, fp=3),
             ps=dict(all=80.6, f8=70.6, n="145/180", c=86.7, e=74.4, con=(50.8, 90.6, 100.0), px2=61.3, fp=1)),
    wall=(9.2, 9.6), wall_before=10.1, wall_other=(4, 6), reg="10 / 55 / 22",
)


def fig_unified():
    o = [T(30, 46, "統一參數：RowStat* 欄位用程式預設，門檻、平滑、Blob 由 to_rowstat.py 寫進配方（三個型號同一組；上ip／下ip 實測，e8dd824）", 22, "s-txt", bold=True)]
    chips = [("相對對比", "0.10", "配方寫：亮、暗門檻都 0.10"), ("一致性 K", "2", "鄰點彼此差多少的 2 倍"), ("雜訊下限", "max(3, 5σ)", "每 64×64 一塊量雜訊"),
             ("取樣相位否決", "開", "對齊像素格的小亮點不算"), ("動態 ROI", "開", "每張自己追晶片邊"), ("逐欄校正", "不做", "有了相位否決就不需要")]
    w, gap = 244, 15
    for i, (a, b, c_) in enumerate(chips):
        x = 30 + i * (w + gap)
        o.append(rect(x, 80, w, 170, "s-s-ok" if b != "不做" else "s-box2", 14))
        o.append(T(x + w / 2, 122, a, 23, "s-txt2", "m"))
        o.append(T(x + w / 2, 178, b, 40 if len(b) < 6 else 30, "s-txt", "m", True))
        o.append(T(x + w / 2, 222, c_, 18, "s-txt2", "m"))
    # 之前 → 之後
    y = 274
    o.append(rect(30, y, 700, 276, "s-box2", 14))
    o.append(rect(48, y + 16, 86, 40, "s-s-warn", 20) + T(91, y + 44, "之前", 22, "s-txt", "m", True) + T(150, y + 46, "每台、每個 ROI 各調一組", 26, "s-txt", bold=True))
    for i in range(6):
        xx, yy = 60 + (i % 3) * 220, y + 84 + (i // 3) * 80
        o.append(rect(xx, yy, 200, 60, "s-box", 8) + T(xx + 100, yy + 26, "IP%02d" % (i + 1), 18, "s-txt2", "m") + T(xx + 100, yy + 50, "門檻 %s / %s" % (("+17", "−16"), ("+21", "−19"), ("1.40", "0.60"), ("+15", "−18"), ("1.33", "0.70"), ("+19", "−16"))[i], 18, "s-txt", "m"))
    o.append(T(60, y + 258, "（數字為示意）換線、換光源就要重調", 18, "s-txt2"))
    o.append(arrow(742, y + 138, 858, y + 138, "var(--acc)", 8))
    o.append(rect(870, y, 700, 276, "s-box", 14))
    o.append(rect(888, y + 16, 86, 40, "s-s-ok", 20) + T(931, y + 44, "之後", 22, "s-txt", "m", True) + T(990, y + 46, "全部台同一組：配方一定要有這幾項", 24, "s-txt", bold=True))
    mono = ' font-family="Consolas,monospace"'
    o.append(rect(890, y + 64, 660, 116, "s-s-ok", 8))
    for j, l in enumerate(("M_AlgorithmWayCompare = Awc_RowStat", "BrightThreshold = DarkThreshold = 0.10",
                           "SmoothTimes2 = 1、BlobMinSize = 2、其他 Blob 欄 = 0", "PitchTableX / PitchTableW（有量週期表時）")):
        o.append(T(906, y + 88 + j * 26, l, 17, "s-txt", bold=(j < 2), extra=mono))
    o.append(T(890, y + 208, "一律用 tools/eval/to_rowstat.py 產生（不寫 RowStat* 欄 = 用程式預設）", 18, "s-txt", bold=True))
    o.append(T(890, y + 236, "只寫 Awc_RowStat 一行 → 門檻用 ini 預設 1.40 / 0.60（不在 0–1）→ 拒載", 17, "s-t-bad"))
    o.append(T(890, y + 262, "Control 新增 zone 預設（1.4 / 0.6、BlobMinSize 80）不適用；Elongation > 0 → 不走稀疏路徑", 15, "s-txt2"))
    cards = [("為什麼可以統一", ["門檻是相對亮度 → 光源、換線不影響", "下限跟著每一塊的雜訊走", "週期、晶片邊、蛇行都是每張自己量"], "s-s-info"),
             ("驗過什麼", ["TGT_G：預設與固定下限 3 逐筆相同", "三個型號用同一組跑過（T320 只能整張）", "回歸 %s 全過；跑兩次逐筆相同" % FINAL["reg"]], "s-box2"),
             ("Addis 的要求", ["「我希望後續能統一參數，", "　特別是線掃亮度會根據光源而變化」", ""], "s-box2")]
    for i, (t, ls, cls) in enumerate(cards):
        x = 30 + i * 520
        o.append(rect(x, 568, 500, 150, cls, 12))
        o.append(T(x + 22, 604, t, 23, "s-txt", bold=True))
        for j, l in enumerate(ls):
            o.append(T(x + 22, 638 + j * 30, l, 19, "s-txt"))
    return svg("".join(o), "統一參數：RowStat 欄位用程式預設（K 二、下限取三與五倍雜訊的較大值、取樣相位否決開、動態 ROI 開），門檻 0.10、SmoothTimes2 1、BlobMinSize 2 由 to_rowstat.py 寫進配方")


def fig_final():
    F = FINAL
    o = [T(30, 46, "最終版（e8dd824）：三個型號用同一組預設參數，上ip、下ip 實測", 24, "s-txt", bold=True)]
    cw = 500
    # TGT_G
    x = 30
    g = F["g"]
    o.append(rect(x, 70, cw, 560, "s-box", 14) + T(x + 22, 112, "T550QVN10_TGT_G", 26, "s-txt", bold=True) + T(x + 22, 140, "6 台、標準答案張", 19, "s-txt2"))
    for i, (big, lab, cls) in enumerate((("%d / %d" % g["must"], "必抓", "s-s-ok"), ("%d / %d" % g["false"], "已知誤判被報", "s-s-ok"), ("%d / %d" % g["weak"], "弱缺陷", "s-box2"))):
        xx = x + 20 + i * 156
        o.append(rect(xx, 160, 146, 96, cls, 10) + T(xx + 73, 204, big, 30, "s-txt", "m", True) + T(xx + 73, 238, lab, 18, "s-txt2", "m"))
    o.append(T(x + 22, 300, "每張平均 %.2f 顆" % g["avg"], 30, "s-txt", bold=True) + T(x + 290, 300, "（固定下限 8：%.2f）" % g["avg_f8"], 19, "s-txt2"))
    ch = Chart(x + 60, 330, cw - 100, 150, 0, 6, 0, 2)
    o.append(rect(ch.x, ch.y, ch.w, ch.h, "s-box2", 4))
    for i, (ccd, v) in enumerate(g["per"].items()):
        xx = ch.px(i + 0.5)
        o.append('<rect x="%.1f" y="%.1f" width="44" height="%.1f" fill="var(--acc)" rx="3"/>' % (xx - 22, min(ch.py(v), ch.py(0) - 3), max(ch.py(0) - ch.py(v), 3)))
        o.append(T(xx, min(ch.py(v), ch.py(0) - 3) - 6, "%.1f" % v, 19, "s-txt", "m", True) + T(xx, ch.y + ch.h + 24, ccd, 17, "s-txt2", "m"))
    o.append(T(x + 22, 548, "唯一漏的：IP04 第 25 張 (6996, 4996)", 20, "s-txt", bold=True))
    o.append(T(x + 22, 578, "2×3 px 的小暗點，在這張的最底邊，被 K = 2 擋掉", 18, "s-txt2"))
    o.append(T(x + 22, 612, "預設（max(3, 5σ)）與固定下限 3 逐筆相同", 18, "s-txt2"))
    # TGT_PS
    x = 550
    p = F["ps"]
    o.append(rect(x, 70, cw, 560, "s-box", 14) + T(x + 22, 112, "T550QVN10_TGT_PS", 26, "s-txt", bold=True) + T(x + 22, 140, "15 台 × 第 5 / 12 / 22 張", 19, "s-txt2"))
    for i, (big, lab, cls) in enumerate((("%d / %d" % p["must"], "必抓", "s-s-ok"), ("%d / %d" % p["weak"], "弱缺陷", "s-s-ok"), ("%d 台" % p["zero"], "三張全 0 顆", "s-s-ok"))):
        xx = x + 20 + i * 156
        o.append(rect(xx, 160, 146, 96, cls, 10) + T(xx + 73, 204, big, 30, "s-txt", "m", True) + T(xx + 73, 238, lab, 18, "s-txt2", "m"))
    o.append(T(x + 22, 300, "每張平均 %.1f 顆" % p["avg"], 30, "s-txt", bold=True))
    o.append(T(x + 22, 340, "有報的 7 台（第 5 / 12 / 22 張的顆數）", 19, "s-txt2"))
    for i, (ccd, v) in enumerate(p["nz"].items()):
        xx, yy = x + 22 + (i % 2) * 236, 356 + (i // 2) * 44
        big = max(v) >= 4
        o.append(rect(xx, yy, 224, 36, "s-s-warn" if big else "s-box2", 8) + T(xx + 14, yy + 26, ccd, 19, "s-txt", bold=True) + T(xx + 210, yy + 26, " / ".join(str(q) for q in v), 19, "s-txt", "e"))
    o.append(T(x + 22, 560, "最多的一張：IP17 第 12 張 6 顆", 20, "s-txt", bold=True))
    o.append(T(x + 22, 590, "空白區裡真的有兩個深色設計標記", 18, "s-txt2"))
    o.append(T(x + 22, 616, "IP09 第 5 張頂端的 13–18 顆 → 0（接力追蹤）", 18, "s-txt2"))
    # T320
    x = 1070
    t = F["t320"]
    o.append(rect(x, 70, cw, 560, "s-s-warn", 14) + T(x + 22, 112, "T320XVN04_XG_PS", 26, "s-txt", bold=True) + T(x + 22, 140, "沒有可用的配方 ROI → 只能整張跑", 19, "s-txt2"))
    o.append(rect(x + 20, 160, cw - 40, 96, "s-box", 10) + T(x + cw / 2, 204, "每張 %.1f 顆" % t["avg"], 30, "s-txt", "m", True) + T(x + cw / 2, 238, "標準答案張（IP02 六張 ＋ IP22 一張）；固定下限 8 是 %.1f" % t["avg_f8"], 16, "s-txt2", "m"))
    o.append(rect(x + 20, 272, cw - 40, 96, "s-box", 10) + T(x + cw / 2, 316, "%d → %d 顆" % t["ip22"], 30, "s-txt", "m", True) + T(x + cw / 2, 350, "IP22 第 15 張：雜訊下限的效果", 18, "s-txt2", "m"))
    for i, l in enumerate(("舊配方的週期不收斂，沒有晶片 ROI", "整張掃描：面板最上面那張、", "左右兩端的台會爆量（晶片外的區域）", "→ 要先有正確的配方 ROI 才能判斷")):
        o.append(T(x + 22, 420 + i * 34, l, 20, "s-txt", bold=(i == 3)))
    o.append(T(x + 22, 590, "列在「還沒解決」", 20, "s-t-warn", bold=True))
    o.append(rect(30, 650, 1540, 70, "s-box2", 10))
    o.append(T(54, 694, "共同：回歸 %s 全過；跑兩次逐筆相同；稀疏輸出 = 整張輸出；e8dd824 與 caec810 / 0452fa6 逐筆相同（TGT_G 24 個輸出目錄、TGT_PS 15 台）。" % F["reg"], 22, "s-txt"))
    return svg("".join(o), "最終版結果：TGT_G 必抓十三顆抓到十二顆、每張零點七一顆；TGT_PS 每張零點六顆；T320 沒有配方 ROI")


def fig_final_inject():
    I = FINAL["inj"]
    o = [T(30, 46, "最終版植入檢出率：在真實影像上植入缺陷，抓到幾成（上ip／下ip 實測；預設參數 vs 固定下限 8）", 24, "s-txt", bold=True)]
    for mi, (key, name, sub) in enumerate((("g", "TGT_G", I["g"]["n"]), ("ps", "TGT_PS", "IP18 / IP12 / IP15，%s" % I["ps"]["n"]))):
        d = I[key]
        x = 60 + mi * 780
        o.append(T(x, 100, name, 28, "s-txt", bold=True) + T(x + 130, 100, sub, 19, "s-txt2"))
        ch = Chart(x + 40, 130, 680, 380, 0, 7, 0, 110)
        o.append(ch.frame([], [0, 25, 50, 75, 100]))
        bars = [("固定下限 8", d["f8"], "var(--ink3)"), ("預設", d["all"], "var(--ok)"), ("對比 0.20", d["con"][0], "var(--acc)"), ("對比 0.35", d["con"][1], "var(--acc)"),
                ("對比 0.50", d["con"][2], "var(--acc)"), ("中心", d["c"], "var(--upper)"), ("邊", d["e"], "var(--warn)")]
        for i, (lab, v, col) in enumerate(bars):
            xx = ch.px(i + 0.5)
            o.append('<rect x="%.1f" y="%.1f" width="64" height="%.1f" fill="%s" rx="5"/>' % (xx - 32, ch.py(v), ch.py(0) - ch.py(v), col))
            o.append(T(xx, ch.py(v) - 8, "%g" % v, 22, "s-txt", "m", True))
            o.append(T(xx, ch.y + ch.h + 28, lab, 17, "s-txt", "m", i == 1))
        o.append(line(ch.px(2), ch.y, ch.px(2), ch.y + ch.h + 40, "s-hair") + line(ch.px(5), ch.y, ch.px(5), ch.y + ch.h + 40, "s-hair"))
        o.append(T(ch.px(1), ch.y + ch.h + 58, "整體", 18, "s-txt2", "m") + T(ch.px(3.5), ch.y + ch.h + 58, "依對比（預設）", 18, "s-txt2", "m") + T(ch.px(6), ch.y + ch.h + 58, "依位置（預設）", 18, "s-txt2", "m"))
        o.append(rect(x + 40, 600, 680, 60, "s-box2", 10))
        o.append(T(x + 60, 638, "2 px 級 %.1f%%｜原圖誤報 %d 顆｜植入後新增誤報 0 顆" % (d["px2"], d["fp"]), 20, "s-txt"))
    o.append(rect(60, 676, 1480, 48, "s-s-warn", 10))
    o.append(T(84, 708, "預設（下限 max(3, 5σ)）比固定下限 8 多抓 10–12 個百分點；邊（圖樣最外幾格與 zone 邊）仍比中心低 7–12 個百分點 → 還沒解決。", 20, "s-txt"))
    return svg("".join(o), "最終版植入檢出率：TGT_G 百分之五十點九、TGT_PS 百分之八十點六；邊比中心低")


def fig_speed():
    o = [T(30, 44, "每張影像的時間（上ip、下ip 實測，GB10，e8dd824，預設參數）；Addis 的要求：每張 ≤ 10 ms", 24, "s-txt", bold=True)]
    X0, WD = 470, 820

    def px(v):
        return X0 + v / 12.0 * WD

    def group(y, title, sub, rows, col):
        hgt = 40 + len(rows) * 50
        o.append(rect(30, y, 1320, hgt, "s-box2", 12))
        o.append(T(50, y + 30, title, 23, "s-txt", bold=True) + T(50 + 26 * len(title) + 10, y + 30, sub, 18, "s-txt2"))
        for v in (0, 2, 4, 6, 8, 10, 12):
            o.append(line(px(v), y + 40, px(v), y + hgt - 6, "s-hair"))
        for i, (lab, lo, hi, txt, note) in enumerate(rows):
            yy = y + 46 + i * 50
            o.append(T(X0 - 14, yy + 20, lab, 20, "s-txt", "e", True) + T(X0 - 14, yy + 40, note, 15, "s-txt2", "e"))
            o.append('<rect x="%.1f" y="%.1f" width="%.1f" height="30" fill="%s" rx="5"/>' % (px(lo), yy, max(px(hi) - px(lo), 8), col))
            o.append(T(px(hi) + 12, yy + 23, txt, 22, "s-txt", bold=True))
        return hgt

    y1 = 66
    h1 = group(y1, "① GPU 純運算", "不含主機端複製與存結果", [
        ("TGT_G 平均", 0, 3.29, "3.29 ms", "含雜訊地圖"),
        ("TGT_PS 各台", 1.0, 1.6, "1.0–1.6 ms", "配方 ROI"),
        ("TGT_PS IP02", 0, 4.0, "4.0 ms", "沒有配方，整張一個 ROI")], "var(--acc)")
    y2 = y1 + h1 + 14
    h2 = group(y2, "② 整張實際經過時間", "從拿到影像到結果出來；要 ≤ 10 ms 的是這個", [
        ("TGT_G IP01 / IP02", 3.5, 4.9, "3.5–4.9 ms", "IP01 3.5–4.0、IP02 4.3–4.9"),
        ("TGT_G 最慢", 0, 6.52, "6.5 ms", "IP08 第 25 / 22 / 27 張：6.52 / 6.39 / 6.24"),
        ("TGT_PS 45 張平均", 0, 5.26, "5.26 ms", "15 台 × 3 張，穩態"),
        ("TGT_PS 最慢", 0, 6.83, "6.83 ms", "IP11 第 22 張")], "var(--ok)")
    for v in (0, 2, 4, 6, 8, 10, 12):
        o.append(T(px(v), y2 + h2 + 22, "%d ms" % v, 18, "s-txt2", "m"))
    o.append('<line x1="%.1f" y1="%.1f" x2="%.1f" y2="%.1f" stroke="var(--bad)" stroke-width="4" stroke-dasharray="12 7"/>' % (px(10), y1 + 40, px(10), y2 + h2))
    o.append('<text x="%.1f" y="%.1f" font-size="21" font-weight="700" fill="var(--bad)" text-anchor="middle">上限 10 ms</text>' % (px(10), y1 + 30))
    # 右：為什麼原本貼近 10 ms
    X = 1370
    o.append(rect(X, y1, 210, y2 + h2 - y1, "s-s-ok", 12))
    for i, (l, big) in enumerate((("原本最慢那張", False), ("10.1 ms", True), ("↓ 並行複製", False), ("9.4 ms", True), ("↓ 暫存區一次配足", False), ("6.0 ms", True), ("", False), ("TGT_G IP08", False), ("第 22 張", False))):
        o.append(T(X + 105, y1 + 40 + i * 42, l, 30 if big else 17, "s-txt" if big else "s-txt2", "m", big))
    yb = y2 + h2 + 40
    cards = [("s-s-ok", "原本為什麼貼近 10 ms", ["不是那張慢：同一份配方上下兩排晶片的 zone 寬度不同", "（4780 對 4844 欄）→ 換排的第一張，5 塊 GPU 暫存區", "釋放再重配（約 4.3 ms）。改成一次配到整張影像大小。"]),
             ("s-box2", "確認", ["nsys：除了行程第一張，其餘張配置 / 釋放 0 次", "TGT_PS IP07 第 22 張 9.63 → 4.85 ms", "結果與前兩版逐筆相同"]),
             ("s-box2", "另外", ["每個行程的第一張 43–49 ms（CUDA 初始化）；", "常駐服務只在啟動後第一片付一次", "產線：55 台分 28 / 27 給上ip、下ip"])]
    for i, (cls, t, ls) in enumerate(cards):
        x = 30 + i * 520
        o.append(rect(x, yb, 500, 740 - yb - 8, cls))
        o.append(T(x + 20, yb + 30, t, 21, "s-txt", bold=True))
        for j, l in enumerate(ls):
            o.append(T(x + 20, yb + 56 + j * 23, l, 17, "s-txt"))
    return svg("".join(o), "速度：GPU 純運算一到四毫秒；整張實際經過時間最慢六點八毫秒，在十毫秒上限以內")


def fig_snake_sub():
    """蛇行接力追蹤（動畫）：從影像中間那一組往上、往下，每一組以前一組的結果為中心 ±3 px 對位。"""
    sn = D["snake"]
    sh = sn["shift"]
    n = len(sh)
    DUR = 12
    ys = [(i + 0.5) * sn["step"] for i in range(n)]
    lo, hi = min(sh) - 1.5, max(sh) + 1.5
    ch = Chart(110, 110, 1000, 420, 0, n * sn["step"], lo, hi)
    o = [T(30, 46, "蛇行接力追蹤：一張影像內晶片邊左右移多少（TGT_PS %s 第 %d 張；每 32 列一組；軌跡為本機量測）" % (sn["ccd"], sn["slice"]), 23, "s-txt", bold=True)]
    o.append(ch.frame([0, 1000, 2000, 3000, 4000, 5000], list(range(int(lo // 2 * 2), int(hi) + 1, 2)), xlabel="列（沿掃描方向）", ylabel="晶片邊的橫向位移（px；相對於中間那一組）"))
    for a, b in ((0, 300), (n * sn["step"] - 300, n * sn["step"])):
        o.append('<rect x="%.1f" y="%.1f" width="%.1f" height="%.1f" fill="var(--warn)" fill-opacity="0.14"/>' % (ch.px(a), ch.y, ch.px(b) - ch.px(a), ch.h))
    st = []
    for i, v in enumerate(sn["shift64"]):
        st += [(i * 64, v), ((i + 1) * 64, v)]
    o.append(ch.poly(st, "var(--bad)", 2, "5 4"))
    mid = n // 2
    xm = ch.px(ys[mid])
    o.append('<line x1="%.1f" y1="%.1f" x2="%.1f" y2="%.1f" stroke="var(--ok)" stroke-width="3" stroke-dasharray="4 4"/>' % (xm, ch.y, xm, ch.y + ch.h))
    o.append(T(xm, ch.y - 10, "從中間這一組開始", 20, "s-t-ok", "m", True))
    kf = _kf("an-relay", [(0, "stroke-dashoffset:1"), (6, "stroke-dashoffset:1"), (86, "stroke-dashoffset:0"), (100, "stroke-dashoffset:0")])
    for seg in (list(zip(ys[mid:], sh[mid:])), list(zip(ys[mid::-1], sh[mid::-1]))):
        d = " ".join("%.1f,%.1f" % (ch.px(a), ch.py(b)) for a, b in seg)
        o.append('<polyline points="%s" fill="none" stroke="var(--acc)" stroke-width="4.5" stroke-linejoin="round" pathLength="1" stroke-dasharray="1"%s/>' % (d, an(kf, DUR, "stroke-dashoffset:0;")))
    # 兩個往外走的 ±3 px 搜尋窗
    half = ch.px(ys[-1]) - xm
    for sgn in (1, -1):
        k2 = _kf("an-relay-w%d" % (1 if sgn > 0 else 0), [(0, "transform:translateX(0px);opacity:1"), (6, "transform:translateX(0px);opacity:1"), (86, "transform:translateX(%.1fpx);opacity:1" % (sgn * half)), (92, "transform:translateX(%.1fpx);opacity:0" % (sgn * half)), (100, "transform:translateX(%.1fpx);opacity:0" % (sgn * half))])
        o.append('<rect x="%.1f" y="%.1f" width="12" height="%.1f" fill="%s" fill-opacity="0.35" stroke="%s" stroke-width="2"%s/>' % (xm - 6, ch.y, ch.h, YEL, YEL, an(k2, DUR, "opacity:0;")))
    o.append('<rect x="130" y="622" width="40" height="8" fill="var(--acc)"/>' + T(180, 634, "接力追蹤（新）：每 32 列、取到小數", 21, "s-txt"))
    o.append('<line x1="600" y1="626" x2="640" y2="626" stroke="var(--bad)" stroke-width="3" stroke-dasharray="5 4"/>' + T(650, 634, "之前：每 64 列一個整數值", 21, "s-txt"))
    o.append(T(110, 678, "之前：先有一條粗軌跡，再在它附近 ±6 px 找；各段整數邊界會跳 ±10 px，頂端差到 15 px 就追不到 → IP09 第 5 張頂端殘留 13–18 顆。", 19, "s-txt2"))
    o.append(T(110, 708, "頭尾各 300 列蛇行最快：頂端 300 列亮線移了 7.7 px（ip 的量測）。", 19, "s-txt2"))
    X = 1150
    rules = [("① 從中間開始", "影像中間那一組當參考輪廓"), ("② 一格一格接力", "每一組以前一組的結果為中心，只找 ±3 px"), ("③ 都跟同一個參考比", "不是跟前一組比 → 誤差不會累積"),
             ("④ 細節", "視窗左右各多 48 欄、每 2 欄取 1 欄、｜3 點中位數、線性內插到每一列")]
    for i, (a, b) in enumerate(rules):
        yy = 100 + i * 96
        o.append(rect(X, yy, 420, 84, "s-box", 10) + T(X + 18, yy + 32, a, 22, "s-txt", bold=True))
        for q, l in enumerate(b.split("｜")):
            o.append(T(X + 18, yy + 58 + q * 20, l, 16 if "｜" in b else 17, "s-txt"))
    o.append(rect(X, 490, 420, 112, "s-s-ok", 10))
    o.append(T(X + 18, 528, "IP09 第 5 張：13 / 18 顆 → 0 顆", 24, "s-txt", bold=True))
    o.append(T(X + 18, 562, "ip 實測（bcfb644 起）", 18, "s-txt2"))
    o.append(T(X + 18, 588, "黃條 = 正在對位的那一組（±3 px）", 17, "s-txt2"))
    return svg("".join(o), "蛇行接力追蹤：從影像中間那一組往上往下一格一格接力，每一組只在前一組結果的正負三像素內找")


def fig_evo14():
    def b(x, y, w, h):
        rows = [("蛇行", "粗軌跡 ±6 px；頂端差 15 px 追不到", "IP09 第 5 張頂端殘留 13–18 顆"), ("選上下距離", "中位數在主機端算", "有晶片邊的張 0.94 → 2.25 ms"), ("雜訊下限", "預設關（固定下限）", "TGT_G IP08 右側下限 3 多 4 顆")]
        o = ""
        for i, (a_, b_, c_) in enumerate(rows):
            o += rect(x + 6, y + 6 + i * 94, w - 12, 84, "s-s-bad", 8) + T(x + 22, y + 40 + i * 94, a_, 22, "s-txt", bold=True) + T(x + 180, y + 40 + i * 94, b_, 20, "s-txt") + T(x + 180, y + 70 + i * 94, c_, 18, "s-txt2")
        return o

    def a(x, y, w, h):
        rows = [("蛇行", "從中間往兩端接力，每組 ±3 px", "13 / 18 顆 → 0 顆"), ("選上下距離", "16 組中位數搬到 GPU（3.6 µs）", "2.25 → 1.11 ms"), ("雜訊下限", "預設 max(3, 5σ)", "那 4 顆回去了；統一參數 = 程式預設")]
        o = ""
        for i, (a_, b_, c_) in enumerate(rows):
            o += rect(x + 6, y + 6 + i * 94, w - 12, 84, "s-s-ok", 8) + T(x + 22, y + 40 + i * 94, a_, 22, "s-txt", bold=True) + T(x + 180, y + 40 + i * 94, b_, 20, "s-txt") + T(x + 180, y + 70 + i * 94, c_, 18, "s-txt", bold=True)
        return o
    F = FINAL
    return svg(_evo(18, "晶片邊分層實測後剩三個問題", "接力追蹤 ＋ 統一參數", ["ip 實測", "bcfb644 caec810", "0452fa6 e8dd824"], b, a,
                    ["蛇行接力追蹤", "中位數搬到 GPU", "雜訊下限預設開", "zone 複製 4 段並行", "暫存區一次配足"],
                    [("13/18 → 0", "IP09 第 5 張頂端｜（顆）"), ("2.25→1.11", "ms：有晶片邊的張"), ("0.71 / 0.6", "每張顆數｜TGT_G / TGT_PS")],
                    "三個型號同一組程式預設參數。暫存區一次配到整張大小：換排第一張不再重配（省約 4.3 ms），整張最慢 10.1 → 6.8 ms。回歸 %s 全過。" % F["reg"]), "第 18 站：蛇行接力追蹤、中位數搬到 GPU、雜訊下限預設開，統一參數等於程式預設")


# ══════════════════════════════════════════════════ 2026.12.01：結果判定與收圖資料流（8b013b6、11ede23、db42995）


def _stack(x, y, w, h, cls, title, subs, tsize=23, ssize=18):
    """一個方塊：粗體標題 ＋ 幾行小字。"""
    o = rect(x, y, w, h, cls, 10) + T(x + 20, y + 34, title, tsize, "s-txt", bold=True)
    for j, s_ in enumerate(subs):
        o += T(x + 20, y + 62 + j * 25, s_, ssize, "s-txt2")
    return o


def fig_result_unreadable():
    """結果檔讀不到（defect_count = −1）：之前當 0 顆 = 假 PASS；現在整台列待確認 ＋ P12（8b013b6）。"""
    o = [T(30, 46, "上位機拿到的缺陷數怎麼來：ip 每張存一個結果檔，Control 每台加總；讀不到的不可當 0 顆", 25, "s-txt", bold=True)]
    o.append(_flow([("ip 存結果", ["每張一個結果夾", "<夾>_ResultInfo.json", "DefectCnt = 顆數"]),
                    ("ip 列結果夾", ["LIST_DEFECT_FOLDERS", "每夾回 defect_count", "讀不到 → −1"]),
                    ("Control 每台加總", ["同一台的張加起來", "= CF_GET_RESULT", "第 2 參數"]),
                    ("回上位機", ["OK|路徑|缺陷數|待確認台", "第 3 參數 = 這片", "結果不可信的台"])], 72, h=196,
                   cls=["s-box", "s-s-warn", "s-box", "s-box"]))
    y = 300
    o.append(T(30, y, "−1 的三種情況（ip/src/control_server.cpp read_defect_cnt）", 21, "s-txt2"))
    for i, t in enumerate(("檔案不存在：還沒寫完就來取", "JSON 壞了：寫到一半斷電、硬碟有問題", "檔案裡沒有 DefectCnt")):
        o.append(rect(30 + i * 520, y + 14, 500, 50, "s-s-warn", 25) + T(30 + i * 520 + 250, y + 48, t, 21, "s-txt", "m", True))

    def tiles(x, y, vals):
        s_ = ""
        for k, (v, bad) in enumerate(vals):
            xx = x + k * 112
            s_ += rect(xx, y, 96, 70, "s-s-bad" if bad else "s-box2", 8)
            s_ += T(xx + 48, y + 28, "第 %d 張" % (k + 1), 16, "s-txt2", "m") + T(xx + 48, y + 58, v, 24, "s-t-bad" if bad else "s-txt", "m", True)
        return s_
    yp, hp = 390, 300
    # 之前
    o.append(rect(30, yp, 750, hp, "s-s-bad", 14))
    o.append(T(54, yp + 40, "之前：Math.Max(0, −1) = 0", 25, "s-txt", bold=True))
    o.append(T(54, yp + 74, "例：CCD07 這片 3 張，後 2 張結果檔讀不到", 20, "s-txt2"))
    o.append(tiles(54, yp + 96, [("0", False), ("−1", True), ("−1", True)]))
    o.append(arrow(400, yp + 131, 460, yp + 131, "var(--ink2)", 4))
    o.append(T(476, yp + 122, "CCD07 = 0 顆", 26, "s-txt", bold=True) + T(476, yp + 152, "第 3 參數沒有它", 20, "s-txt2"))
    o.append(rect(54, yp + 192, 702, 88, "s-box", 10))
    o.append(T(76, yp + 228, "上位機看到 CCD07 乾淨 → PASS（假 PASS）", 23, "s-t-bad", bold=True))
    o.append(T(76, yp + 260, "讀不到的 2 張根本沒人知道有沒有缺陷", 20, "s-txt"))
    # 現在
    o.append(rect(820, yp, 750, hp, "s-s-ok", 14))
    o.append(T(844, yp + 40, "現在（8b013b6）：整台列「待確認」＋ P12", 25, "s-txt", bold=True))
    o.append(T(844, yp + 74, "同一個例子", 20, "s-txt2"))
    o.append(tiles(844, yp + 96, [("0", False), ("−1", True), ("−1", True)]))
    o.append(arrow(1190, yp + 131, 1250, yp + 131, "var(--ink2)", 4))
    o.append(T(1266, yp + 122, "第 2 參數：0", 24, "s-txt", bold=True) + T(1266, yp + 152, "（只算讀得到的張）", 18, "s-txt2"))
    o.append(T(1266, yp + 182, "第 3 參數：CCD07", 24, "s-t-ok", bold=True))
    o.append(rect(844, yp + 192, 702, 88, "s-box", 10))
    o.append(T(866, yp + 228, "上位機收到「CCD07 待確認」：不會判成 PASS", 23, "s-t-ok", bold=True))
    o.append(T(866, yp + 260, "主控台開 P12 卡（工程師）；下一片讀得到 → 自動解除", 20, "s-txt"))
    o.append(T(30, 724, "程式：control/src/Controllers/UpstreamWiring.cs（UnreadableCams、PerCamSummary）、Services/IssueService.cs（P12）；驗證：--selftest issues / upstream。", 18, "s-txt2"))
    return svg("".join(o), "結果檔讀不到：之前當成 0 顆、上位機判 PASS；現在那一台列入待確認並開 P12 卡")


def fig_rdma_reconnect():
    """RDMA 斷線：之前行程結束重開（記憶體裡的每片紀錄清空）；現在回去等下一條連線（11ede23）。"""
    o = [T(30, 46, "RDMA 連線斷了之後（rdma-process）：以前整個行程結束重開，現在回去等下一條連線（11ede23）", 25, "s-txt", bold=True)]
    # 左：之前
    o.append(rect(30, 70, 750, 500, "s-box2", 16))
    o.append(rect(48, 86, 86, 40, "s-s-warn", 20) + T(91, 114, "之前", 22, "s-txt", "m", True) + T(150, 116, "到 2026-12-06", 24, "s-txt", bold=True))
    steps = [("s-box", "連線斷了", ["CF_STOP、Grab 重啟、重播送完、網路瞬斷"]),
             ("s-box", "佇列關閉 → 行程結束 → systemd 重開", ["8200 跟著斷一下"]),
             ("s-s-warn", "記憶體裡的東西全部清空", ["片號 → 結果夾、panel_report、cam_align", "配方回到啟動預設"]),
             ("s-s-bad", "這片 CF_GET_RESULT 回 ERR（P08）", ["Control 開 P10、重送配方", "下一張又付一次 CUDA 初始化（43–49 ms）"])]
    y = 142
    for i, (cls, t, subs) in enumerate(steps):
        hh = 52 + 24 * len(subs)
        o.append(_stack(50, y, 710, hh, cls, t, subs))
        if i < len(steps) - 1:
            o.append(arrow(405, y + hh + 2, 405, y + hh + 18, "var(--ink2)", 4))
        y += hh + 20
    # 右：現在（循環）
    o.append(rect(820, 70, 750, 500, "s-box", 16))
    o.append(rect(838, 86, 86, 40, "s-s-ok", 20) + T(881, 114, "現在", 22, "s-txt", "m", True) + T(940, 116, "斷線 = 回去等，行程不結束", 24, "s-txt", bold=True))
    nodes = [(850, 150, "① 等連線", ["只 listen，8200 照常回"]), (1210, 150, "② 接受", ["重建 CQ + QP", "預掛 N 個 WQE"]),
             (1210, 316, "③ 收圖", ["memcpy → CRC → 放進佇列", "（佇列滿就等：背壓）"]), (850, 316, "④ 斷線", ["拆這條線", "印「連線結束」一行"])]
    for x, yy, t, subs in nodes:
        o.append(_stack(x, yy, 330, 120, "s-s-info" if t.startswith("③") else "s-box2", t, subs, 24, 18))
    o.append(arrow(1182, 210, 1208, 210, "var(--acc)", 5))
    o.append(arrow(1375, 272, 1375, 314, "var(--acc)", 5))
    o.append(arrow(1208, 376, 1182, 376, "var(--acc)", 5))
    o.append(arrow(1015, 314, 1015, 272, "var(--acc)", 5))
    for j, (t, cls) in enumerate((("服務中又來一條 → 直接拒絕（rdma_rejected +1），送端立刻失敗、不卡住", "s-txt"),
                                  ("WC 錯誤（不是正常斷線）→ 記遺失 ＋ incident，拆這條線再等", "s-txt"),
                                  ("只有 SIGTERM / SIGINT 才結束（先等背景存圖寫完）", "s-txt"),
                                  ("--rdma-exit-on-disconnect = 舊行為（測試用）", "s-txt2"))):
        o.append(T(850, 476 + j * 26, ("・" if j < 3 else "") + t, 18, cls))
    o.append(arrow(784, 320, 816, 320, "var(--acc)", 7))
    # 下：保留什麼、對檢測結果的影響
    o.append(rect(30, 588, 750, 140, "s-s-ok", 12))
    o.append(T(54, 624, "斷線後保留（不再清空）", 23, "s-txt", bold=True))
    for j, t in enumerate(("配方、片號 → 結果夾（最近 16 片）、panel_report、cam_align", "收圖用的 pinned ring / PD / MR：整個行程只配一次", "→ 那一片照樣取得到結果；Control 不再因斷線開 P10、重送配方")):
        o.append(T(54, 656 + j * 26, t, 19, "s-txt"))
    o.append(rect(820, 588, 750, 140, "s-box2", 12))
    o.append(T(844, 624, "對檢測結果：不變", 23, "s-txt", bold=True))
    for j, t in enumerate(("同一張影像算出來一樣；斷線前已進佇列的幀照常做完", "一片中途斷線缺的張，照常由 panel_report 反映（P05 待確認）", "驗證：下Grab 本機自連 85 次送→斷→再送，785 幀 0 錯")):
        o.append(T(844, 656 + j * 26, t, 19, "s-txt"))
    return svg("".join(o), "RDMA 斷線之後：以前行程結束重開、每片紀錄清空、那一片取不到結果；現在回去等下一條連線，紀錄與配方都保留")


def fig_rdma_stat():
    """收圖資料流各段在哪裡量：GET_STATUS 的 queue_* / backpressure_hits / rdma_*，與「連線結束」那一行（db42995、11ede23）。"""
    o = [T(30, 46, "收圖資料流的每一段在哪裡量：8200 GET_STATUS 與「連線結束」那一行（db42995）", 25, "s-txt", bold=True)]
    boxes = [(30, 230, "Grab 送端", ["相機影像", "+ FrameHeader"], "s-box2"),
             (300, 250, "RDMA slot × 4", ["每個 slot 一個 credit", "（--rdma-slots）"], "s-box"),
             (590, 370, "收圖執行緒（單執行緒）", ["① memcpy：slot → 主機記憶體", "② CRC：驗這張資料", "③ push：放進佇列"], "s-s-info"),
             (1000, 250, "FrameQueue", ["上限 = queue_max", "（預設 slot × 2 = 8）"], "s-box"),
             (1290, 280, "主迴圈", ["GPU 檢測 → 存結果", "每取一幀量一次佇列"], "s-box2")]
    for i, (x, w, t, subs, cls) in enumerate(boxes):
        o.append(_stack(x, 76, w, 150, cls, t, subs, 23, 18))
        if i < len(boxes) - 1:
            o.append(arrow(x + w + 4, 140, boxes[i + 1][0] - 4, 140, "var(--ink2)", 4))
    # 背壓回路
    o.append('<path d="M1125,230 L1125,262 L155,262 L155,232" fill="none" stroke="var(--warn)" stroke-width="3.5" stroke-dasharray="10 6"/>')
    o.append('<path d="M155,228 L147,244 L163,244 z" fill="var(--warn)"/>')
    o.append(T(640, 288, "佇列滿 → ③ 等位置 → 不補 credit → Grab 收 RNR、降速等（背壓：變慢，不掉張）", 19, "s-t-warn", "m", True))
    # 量測點
    tags = [(30, [("rdma_connected", "現在有沒有送端連著"), ("rdma_conns", "累計接受幾條連線"), ("rdma_rejected", "服務中被拒幾次"), ("recv_ok / recv_err", "收到的好幀 / 錯幀")]),
            (590, [("「連線結束」那一行", ""), ("每幀均 CRC= memcpy= push=", "（ms）")]),
            (1000, [("queue", "現在佇列裡幾幀"), ("queue_peak", "最高到過幾幀"), ("backpressure_hits", "取幀時佇列仍滿的次數")])]
    for x, ls in tags:
        for j, (k, d_) in enumerate(ls):
            o.append('<text x="%.1f" y="%.1f" font-size="18"><tspan class="s-txt" font-weight="700">%s</tspan><tspan class="s-txt2">　%s</tspan></text>'
                     % (x, 322 + j * 26, esc(k), esc(d_)))
    # 怎麼看
    o.append(T(30, 448, "怎麼看", 22, "s-txt2"))
    cards = [("s-s-warn", "push 平均變大", ["佇列常滿、在等主迴圈", "→ 慢在檢測 / 存檔，不是網路"]),
             ("s-box2", "CRC 平均", ["收端複驗這張資料的時間", "CFAOI_RDMA_NOCRC=1 時是 0（兩端要一起設）"]),
             ("s-box2", "memcpy 平均", ["純複製約 1.7 ms（程式註解的實測）", "遠大於這個 → 查記憶體配置"]),
             ("s-box2", "queue_peak = queue_max", ["曾經塞滿過；偶爾一次正常", "（換片、存檔尖峰）"]),
             ("s-s-warn", "backpressure_hits 一直增加", ["取像比檢測快，Grab 被背壓降速", "片會變慢，但不會掉張"]),
             ("s-box2", "rdma_rejected > 0", ["服務中又有第二個送端連進來", "（例：重播程式重複開）"])]
    for i, (cls, t, ls) in enumerate(cards):
        x, yy = 30 + (i % 3) * 520, 462 + (i // 3) * 120
        o.append(_stack(x, yy, 500, 108, cls, t, ls, 21, 18))
    o.append(T(30, 724, "數字都是行程啟動以來的累計（不會每條連線歸零）：要看某一段，拿前後兩次相減。「連線結束」那一行在 ip 服務的 log（journalctl）。", 18, "s-txt2"))
    return svg("".join(o), "收圖資料流：Grab、RDMA slot、收圖執行緒、佇列、主迴圈，各段對應的 GET_STATUS 數字與怎麼判讀")


FIGS = {k[4:]: v for k, v in list(globals().items()) if k.startswith("fig_")}

CH_LEAD = {
    "1": "現在做到哪：一頁看完；適用版號與這一版改了什麼。",
    "2": "線掃影像的四個現實：週期不是整數、暗角、蛇行、面板歪斜。",
    "3": "DIV、SUB 投票、DIV 投票、RowStat：鄰點在哪、怎麼判；取樣相位。",
    "4": "偵測前：3×3 平滑（SmoothTimes2 ≥ 1 才做）與可選的逐欄 / 逐列校正；週期表或每張自動校準週期。",
    "5": "像素連成一顆一顆之後：過濾、合併、爆量保護；結果怎麼回上位機。",
    "6": "晶片邊長什麼樣、為什麼誤報、怎麼追邊、每一層怎麼比。",
    "7": "同一件事舊版怎麼做、新版怎麼做；哪些改回、哪些保留。",
    "8": "18 站：每一站之前 → 之後、加了什麼、量到什麼。",
    "9": "統一參數、最終版結果、TT 10 ms 內、收圖資料流、還沒解決的。",
}


def chapters_html(body):
    cards = "".join('<a href="#%s" class="toc-card"><b>%s</b><span>%s</span></a>' % (bm.ch_target(ch, sid), esc(ch), esc(t))
                    for ch, t, sid in bm.chapters(body))
    return '<div class="toc-grid">%s</div>' % cards


def main():
    out = sys.argv[1] if len(sys.argv) > 1 else os.path.join(HERE, "演算法說明.html")
    t = bm.read(os.path.join(HERE, "algo_template.html"))
    t = t.replace("{{CHAPTERS}}", chapters_html(t))
    bm.CH_LEAD.clear()
    bm.CH_LEAD.update(CH_LEAD)
    t = bm.add_chapter_covers(t)
    missing = []

    def fig_sub(m):
        f = FIGS.get(m.group(1))
        if not f:
            missing.append(m.group(1))
            return '<div class="shot-missing">缺圖：%s</div>' % m.group(1)
        return f()
    t = re.sub(r"\{\{FIG:([a-z0-9_]+)\}\}", fig_sub, t)
    t = re.sub(r"\{\{THREE:([a-z]+)\|([a-z0-9_]+)\|([^|}]*)\|([^}]*)\}\}", lambda m: three_box(m.group(1), m.group(2), m.group(3), m.group(4)), t)
    _check_release()
    t = t.replace("{{VERSION}}", EDIT_DATE).replace("{{REL_IP}}", REL_IP).replace("{{REL_CONTROL}}", REL_CONTROL)
    t = bm.wrap_slides(t)
    # 頁尾：左邊書名（build_manual 的頁尾第一格是操作手冊的書名 → 換掉）；右邊頁碼前加適用版號
    #   （頁尾中間會被浮動工具列蓋住，版號放右邊）
    t = re.sub(r'(<footer class="slide-foot">)<span>[^<]*</span>', r'\1<span>CF-AOI 演算法說明</span>', t)
    t = t.replace('<span class="sp"></span><span class="pg">',
                  '<span class="sp"></span><span class="foot-rel">適用 %s／%s</span><span class="pg">' % (REL_IP, REL_CONTROL))
    css = "\n".join(bm.read(os.path.join(bm.PARTS, f)) for f in ("manual.css", os.path.join("svg", "svg.css"), "content.css", "deck.css", "device.css", "design.css"))
    css += "\n/* 演算法說明：沒有異常代碼 → 收起代碼查詢 */\n#code-fld,#btn-codes{display:none!important}\n" \
           ".stage .st-list{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:16px 28px;flex:1 1 auto;min-height:0;align-content:start}\n" \
           ".stage .st-list.one{grid-template-columns:1fr}\n" \
           ".stage .st-list{grid-auto-rows:1fr}\n" \
           ".stage .st-item{border:1.5px solid var(--line);border-radius:14px;padding:18px 26px;background:var(--card);font-size:25px;line-height:1.45;display:flex;flex-direction:column;justify-content:center}\n" \
           ".stage .st-item b{display:block;font-size:30px;margin-bottom:4px}\n.stage .st-item span.d{color:var(--ink2);font-size:25px}\n" \
           ".stage .st-item .pill{align-self:flex-start;margin-bottom:6px;font-size:22px}\n" \
           ".pill.wip{color:var(--warn);background:var(--warn-soft)}\n" \
           ".slide-foot .foot-rel{font-size:16px;color:var(--ink2);white-space:nowrap;margin-right:14px;font-variant-numeric:tabular-nums}\n"
    # 動畫：只動 .an；使用者要求減少動態效果或列印時靜止（靜止的那一格本身就是完整的圖）
    css += "\n/* 動畫 keyframes（build_algo.py 產生） */\n" + "\n".join(KF[k] for k in sorted(KF)) + \
           "\n@media (prefers-reduced-motion: reduce){.an{animation:none!important}}\n@media print{.an{animation:none!important}}\n" \
           "html.no-anim .an{animation:none!important}\n"
    t = t.replace("{{CSS}}", css)
    tb = bm.read(os.path.join(bm.PARTS, "toolbar.html")).replace("Control 操作手冊", "演算法說明")
    t = t.replace("{{TOOLBAR}}", tb)
    js = "\n".join(bm.read(os.path.join(bm.PARTS, f)) for f in ("manual.js", "deck.js", "algo_three.js"))
    t = t.replace("{{JS}}", js.replace("</script", "<\\/script"))
    # three.js：內嵌 vendor 檔（離線可用）；找不到檔就留空 → 3D 頁自動改顯示靜態圖
    three = bm.read(os.path.join(HERE, "vendor", bm.THREE_FILE))
    if not three:
        missing.append("vendor/" + bm.THREE_FILE + "（3D 頁改顯示靜態圖）")
    lic = bm.read(os.path.join(HERE, "vendor", "LICENSE-three.js.txt")).split("-" * 20)[-1].strip().lstrip("-").strip()
    t = t.replace("{{THREE_LICENSE}}", lic.replace("</script", "<\\/script"))
    t = t.replace("{{THREE_LIB}}", three.replace("</script", "<\\/script"))
    t = t.replace("{{THREE_DATA}}", json.dumps(three_data(), ensure_ascii=False, separators=(",", ":")).replace("</", "<\\/"))
    t = t.replace("{{TOC}}", bm.toc_html(t))
    t = t.replace("{{PAGECOUNT}}", str(len(bm.SEC_RE.findall(t))))
    bad = bm.check_links(t)
    if bad:
        print("錯誤：這些 #連結找不到對應的頁：" + "、".join(bad))
        return 1
    with open(out, "w", encoding="utf-8") as f:
        f.write(t)
    print("完成 → %s（%.2f MB，%d 頁）%s" % (out, os.path.getsize(out) / 1e6, len(bm.SEC_RE.findall(t)), ("；缺圖：" + "、".join(missing)) if missing else ""))
    return 0


if __name__ == "__main__":
    sys.exit(main())
