"""尺規影像分析：解析度、視野、水平度（傾斜）、相機間前後落差與重疊。

來源：光學人員的「多模組一鍵取像」（~/Addis/cam_trigger/ruler_analysis.py），
2026-12-03 原封搬進 cf-aoi，讓 cam_align 兩種相機（raL8192 與 L803K 經 iPORT）
都能用同一套分析。演算法一行未改——這是現場調出來的，不該由我重寫。
需要 numpy 與 OpenCV；cam_align 以選擇性匯入載它，沒裝就只是少了分析分頁。

座標約定
- X：相機感測器方向（像素，0–8191）。
- Y：掃描方向（行，line）。Y 的實際長度 = 平台速度 / 行頻。
- 尺的長邊沿 X 擺放；尺的水平邊（亮 → 暗交界）用來量傾斜與前後落差，
  尺的垂直刻度用來量 X 解析度。

所有函式只吃 numpy uint8 影像，不碰相機，可離線對存檔重跑。
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field, asdict

import cv2
import numpy as np

INCH_MM = 25.4


# ---------------------------------------------------------------- 小工具
def _smooth(x, sigma):
    k = int(sigma * 4) * 2 + 1
    return cv2.GaussianBlur(x.reshape(-1, 1).astype(np.float32), (1, k), 0, sigmaY=sigma).ravel()


def _parabolic(y, i):
    """回傳 i 附近極值的次像素位置。"""
    if i <= 0 or i >= len(y) - 1:
        return float(i)
    a, b, c = y[i - 1], y[i], y[i + 1]
    d = a - 2 * b + c
    return float(i) if d == 0 else i + 0.5 * (a - c) / d


def _robust_line(x, y, k=2.5, iters=5):
    """y = a + b x，反覆剔除離群點。回傳 (a, b, 殘差 std, 保留遮罩)。"""
    x = np.asarray(x, float); y = np.asarray(y, float)
    m = np.ones(len(x), bool)
    a = b = 0.0
    for _ in range(iters):
        if m.sum() < 3:
            break
        b, a = np.polyfit(x[m], y[m], 1)
        r = y - (a + b * x)
        s = 1.4826 * np.median(np.abs(r[m])) + 1e-9
        m_new = np.abs(r) < k * s
        if (m_new == m).all():
            break
        m = m_new
    r = y - (a + b * x)
    return a, b, float(np.std(r[m])) if m.sum() > 2 else float("nan"), m


# ---------------------------------------------------------------- 尺影像對焦
FOCUS_ZONES = 16
FOCUS_W_GOOD, FOCUS_W_BAD = 3.0, 10.0    # 邊緣寬度（10–90%，px）≤3 → 100 分、≥10 → 0 分


def _edge_width_score(w):
    return float(np.clip((FOCUS_W_BAD - w) / (FOCUS_W_BAD - FOCUS_W_GOOD), 0, 1) * 100) if not math.isnan(w) else float("nan")


def ruler_edges(img, band, blk=48):
    """尺上的直刻線（X 方向的明暗邊緣）逐條量 10–90% 上升寬度。

    每 blk 行平均成一條亮度剖面（刻線是直的，平均後雜訊小、邊緣不變），找梯度極值當邊緣，
    以兩側平坦處為 0%/100% 量寬度。只看 X 方向：鏡頭對焦只影響這個方向（Y 方向是掃描）。
    回傳 array[N, 3] = (x, 寬度 px, 對比)。
    """
    r0, r1 = int(band[0]), int(band[1])
    H, W = img.shape
    out = []
    for y in range(max(0, r0), min(H, r1) - blk, blk):
        prof = img[y:y + blk].astype(np.float32).mean(0)
        g = np.diff(cv2.GaussianBlur(prof.reshape(1, -1), (0, 0), 0.7).ravel())
        noise = 1.4826 * float(np.median(np.abs(g - np.median(g))))
        ag = np.abs(g)
        pk = (ag > max(6 * noise, 3.0)) & (ag >= np.r_[0, ag[:-1]]) & (ag >= np.r_[ag[1:], 0])
        for i in np.nonzero(pk)[0]:
            if i < 20 or i > W - 20:
                continue
            up = g[i] > 0
            a_, b_ = prof[i - 14:i - 5], prof[i + 6:i + 15]
            lo_s, hi_s = (a_, b_) if up else (b_, a_)
            lo, hi = float(np.median(lo_s)), float(np.median(hi_s))
            c = hi - lo
            if c < 20 or lo_s.std() > 0.15 * c or hi_s.std() > 0.15 * c:
                continue
            seg = prof[i - 8:i + 10] if up else prof[i + 9:i - 9:-1]      # 一律由暗到亮
            t = (seg - lo) / c

            def cross(v):
                k = np.nonzero(t >= v)[0]
                if len(k) == 0 or k[0] == 0:
                    return float("nan")
                k = int(k[0])
                return k - 1 + (v - t[k - 1]) / (t[k] - t[k - 1] + 1e-9)
            w = cross(0.9) - cross(0.1)
            if not math.isnan(w) and 0.3 < w < 14:
                out.append((float(i), w, c))
    return np.array(out).reshape(-1, 3)


def ruler_focus(img, band, zones=FOCUS_ZONES):
    """用尺的刻線評對焦：各段 / 整體 / 左右的分數（0–100，越高越清楚）與邊緣寬度。"""
    H, W = img.shape
    e = ruler_edges(img, band)
    zw = W / zones
    nanz = np.full(zones, np.nan)
    res = dict(score=nanz.copy(), width=nanz.copy(), n=np.zeros(zones, int), overall=float("nan"),
               width_all=float("nan"), left=float("nan"), right=float("nan"), edges=len(e),
               mean=np.zeros(zones), sat=np.zeros(zones), dim=np.zeros(zones, bool), lines=H)
    r0, r1 = max(0, int(band[0])), min(H, int(band[1]))
    if r1 > r0:
        sub = img[r0:r1:8]
        for z in range(zones):
            blk = sub[:, int(z * zw):int((z + 1) * zw):4]
            res["mean"][z] = float(blk.mean()); res["sat"][z] = float((blk >= 250).mean())
    if len(e) < 20:
        return res
    # 照明不足的地方（該段刻線對比不到整體的 70%）邊緣量不準（寬度會偏窄、分數虛高），那一段不算
    cmed = float(np.median(e[:, 2]))
    z = np.minimum((e[:, 0] / zw).astype(int), zones - 1)
    keep = np.zeros(len(e), bool)
    res["dim"] = np.zeros(zones, bool)
    for k in range(zones):
        m = z == k
        if m.sum() >= 8 and np.median(e[m, 2]) < 0.7 * cmed:
            res["dim"][k] = True
            continue
        m &= e[:, 2] >= 0.4 * cmed
        keep |= m
        res["n"][k] = int(m.sum())
        if m.sum() >= 8:
            res["width"][k] = float(np.median(e[m, 1]))
            res["score"][k] = _edge_width_score(res["width"][k])
    e, z = e[keep], z[keep]
    if len(e) < 20:
        return res
    q = max(1, zones // 4)
    res["width_all"] = float(np.median(e[:, 1]))
    res["overall"] = _edge_width_score(res["width_all"])
    # 左 / 右：從兩端往內取 4 段有量到的（尺沒蓋到或太暗的段跳過）
    ok_z = [k for k in range(zones) if not math.isnan(res["width"][k])]
    if len(ok_z) >= 2 * q:
        for key, zs in (("left", ok_z[:q]), ("right", ok_z[-q:])):
            sl = np.isin(z, zs)
            res[key] = _edge_width_score(float(np.median(e[sl, 1])))
    return res


# ---------------------------------------------------------------- 單相機
@dataclass
class CamResult:
    name: str
    ok: bool = False
    msg: str = ""
    height: int = 0
    width: int = 0
    band: tuple = (0, 0)              # 尺所在的行範圍
    edge_kind: str = ""               # "trailing"(亮→暗) / "leading"(暗→亮)
    edge_y_center: float = float("nan")   # 邊緣在 X 中心的行位置
    edge_slope: float = float("nan")      # 行 / 像素
    edge_rms: float = float("nan")        # 邊緣擬合殘差（行）
    edge_points: list = field(default_factory=list)   # [(x, y)]
    # 水平度：尺上多條水平刻線各自擬合，取斜率中位數（同 v10 工具的作法）
    hlines: list = field(default_factory=list)        # [dict(slope, icpt, rms, inl, tot)]
    level_slope: float = float("nan")                 # 行 / 像素（影像 Y 往下為正）
    level_dpx: float = float("nan")                   # 左端 → 右端高低差（行）：+ = 右側偏低
    level_spread_px: float = float("nan")             # 各刻線斜率差（換算成左→右行數）
    level_src: str = ""                               # "刻線 n 條" / "尺邊緣"
    tick_period_px: float = float("nan")  # 最小刻度間距（像素）
    major_px: float = float("nan")        # 數字間距（像素）
    major_x0: float = float("nan")        # 畫面中最左邊數字線的 X（像素）
    tick_rows: tuple = (0, 0)             # 量刻度用的橫條行範圍
    left_mm: float = float("nan")         # 相機左緣在尺上的位置（mm，需輸入數字）
    pos_x0: float = float("nan")          # 算位置用的那條數字線 X（像素，標註圖洋紅色線）
    tick_count: int = 0
    tick_rms_px: float = float("nan")     # 刻度位置對等距格線的殘差
    focus: dict = field(default_factory=dict)           # 尺刻線對焦分數（ruler_focus，數值轉成 list）
    tick_positions: list = field(default_factory=list)
    subdiv: int = 0                   # 每一個數字間距分成幾格
    unit_mm: float = float("nan")     # 數字間距（mm）
    unit_auto: str = ""
    mm_per_px: float = float("nan")
    um_per_px: float = float("nan")
    fov_mm: float = float("nan")
    scale_lr_pct: float = float("nan")    # 右半 vs 左半 解析度差（%），透視/鏡頭不正指標
    # 需要平台速度/行頻才算得出的
    mm_per_line: float = float("nan")
    tilt_deg: float = float("nan")
    edge_dy_fov_mm: float = float("nan")  # 整個視野寬度上邊緣的 Y 落差（mm）


def find_band(img):
    """找出尺（亮區）所在的連續行範圍。"""
    rowm = img.mean(axis=1).astype(np.float32)
    lo, hi = np.percentile(rowm, (5, 95))
    if hi - lo < 8:
        return None
    thr = (lo + hi) / 2
    bright = (rowm > thr).astype(np.uint8)
    # 把尺內部的暗線（刻度橫線、數字）補起來
    k = max(3, min(201, img.shape[0] // 20) | 1)
    bright = cv2.morphologyEx(bright.reshape(-1, 1), cv2.MORPH_CLOSE,
                              np.ones((k, 1), np.uint8)).ravel()
    # 找最長的一段連續亮行
    padded = np.concatenate(([0], bright, [0])).astype(np.int8)
    d = np.diff(padded)
    starts, ends = np.where(d == 1)[0], np.where(d == -1)[0]
    if len(starts) == 0:
        return None
    i = int(np.argmax(ends - starts))
    best = (int(starts[i]), int(ends[i]))
    if best[1] - best[0] < 20:
        return None
    return best, rowm, thr


def _box(a, w):
    k = np.ones(w) / w
    pad = w // 2
    ap = np.pad(a, pad, mode="edge")
    return np.convolve(ap, k, mode="valid")[:len(a)]


def _track_line(img, y0, xc, blk, win, y_lo, y_hi):
    """從 (xc, y0) 往左右逐塊追一條暗的水平刻線，跟著斜率走。回傳擬合結果或 None。"""
    h, w = img.shape
    nb = w // blk
    c0 = min(nb - 1, max(0, int(xc // blk)))
    gate = max(4, round(win * 0.6))
    L = 2 * win + 1

    def meas(bi, yp):
        yt = int(round(yp)) - win
        if yt < y_lo or yt + L > y_hi:
            return None
        col = img[yt:yt + L, bi * blk:(bi + 1) * blk].mean(axis=1)
        cs = np.convolve(np.pad(col, 1, mode="edge"), [0.25, 0.5, 0.25], mode="valid")
        k = int(np.argmin(cs))
        if k < 1 or k >= L - 1:
            return None
        a, b, c = cs[k - 1], cs[k], cs[k + 1]
        if a - 2 * b + c <= 0 or np.median(cs) - b < 5:
            return None
        # 寬刻槽中間可能有反光亮脊（兩個暗瓣），用整條暗帶的加權中心
        bg = np.sort(cs)[int(0.85 * (L - 1))]
        if bg - b < 5:
            return yt + k + 0.5 * (a - c) / (a - 2 * b + c)
        thr = (bg + b) / 2
        i0 = k
        while i0 > 0 and cs[i0 - 1] < thr:
            i0 -= 1
        i1 = k
        while i1 < L - 1 and cs[i1 + 1] < thr:
            i1 += 1
        if i0 == 0 or i1 == L - 1:
            return None          # 暗帶跑出視窗（碰到垂直刻度或數字）：略過這塊
        wts = np.maximum(0, thr - cs[i0:i1 + 1])
        return yt + float((wts * np.arange(i0, i1 + 1)).sum() / wts.sum()) if wts.sum() > 0 else None

    xs, ys = [], []
    def slope_now():
        if len(xs) < 6:
            return 0.0
        return float(np.polyfit(xs, ys, 1)[0])
    for direction in (1, -1):
        last_x, last_y = xc, y0
        if direction < 0 and xs:
            last_x, last_y = xs[0], ys[0]
        bi = c0 if direction > 0 else c0 - 1
        while 0 <= bi < nb:
            x = bi * blk + blk / 2
            yp = last_y + slope_now() * (x - last_x)
            y = meas(bi, yp)
            if y is not None and abs(y - yp) <= gate:
                xs.append(x); ys.append(y); last_x, last_y = x, y
            bi += direction
    if len(xs) < 20:
        return None
    xs, ys = np.array(xs), np.array(ys)
    m = np.ones(len(xs), bool)
    for _ in range(8):
        b, a = np.polyfit(xs[m], ys[m], 1)
        r = ys - (a + b * xs)
        sd = float(np.sqrt((r[m] ** 2).mean()))
        m = np.abs(r) < max(3 * sd, 0.4)
        if m.sum() < 10:
            return None
    b, a = np.polyfit(xs[m], ys[m], 1)
    r = ys - (a + b * xs)
    return dict(slope=float(b), icpt=float(a), rms=float(np.sqrt((r[m] ** 2).mean())),
                inl=int(m.sum()), tot=len(xs), yc=float(a + b * w / 2))


def measure_level(img, band):
    """在尺的範圍內找所有清楚的水平刻線，各自擬合；水平度 = 斜率中位數。"""
    h, w = img.shape
    y_lo, y_hi = max(0, band[0] - 5), min(h, band[1] + 5)
    sw = max(64, round(w / 8))
    blk = max(8, round(32 * w / 8192))
    win, dist = 20, 40
    found = []
    imgf = img  # uint8，切片後再轉 float
    for f in (0.5, 0.3, 0.7, 0.15, 0.85):
        xa = max(0, round(f * w - sw / 2)); xb = min(w, xa + sw)
        prof = imgf[y_lo:y_hi, xa:xb:2].astype(np.float32).mean(axis=1)
        if len(prof) < 3 * dist:
            continue
        pr = _smooth(prof, 2)
        loc = pr - _box(pr, 51)
        for i in range(30, len(loc) - 30):
            if -loc[i] < 12:
                continue
            j0, j1 = max(0, i - dist), min(len(loc), i + dist + 1)
            if loc[i] > loc[j0:j1].min() or np.argmin(loc[j0:j1]) + j0 != i:
                continue
            y = y_lo + i
            if y - win - 1 < y_lo or y + win + 1 >= y_hi:
                continue
            xc = (xa + xb) / 2
            if any(abs(l["slope"] * xc + l["icpt"] - y) < 8 for l in found):
                continue
            fl = _track_line(img, y, xc, blk, win, y_lo, y_hi)
            if fl:
                found.append(fl)
    found.sort(key=lambda l: (-l["inl"], l["rms"]))
    lines = []
    for l in found:
        if not any(abs(q["yc"] - l["yc"]) < 8 and abs(q["slope"] - l["slope"]) * w < 8 for q in lines):
            lines.append(l)
    good = [l for l in lines if l["rms"] < 1.0 and l["inl"] >= 0.6 * l["tot"]]
    if not good:
        good = sorted([l for l in lines if l["rms"] < 2.5], key=lambda l: l["rms"])[:2]
    if len(good) >= 3:
        m0 = np.median([l["slope"] for l in good])
        mad = np.median([abs(l["slope"] - m0) for l in good])
        th = max(3 / (w - 1), 4 * mad)
        kept = [l for l in good if abs(l["slope"] - m0) <= th]
        if len(kept) >= 2:
            good = kept
    return sorted(good, key=lambda l: l["yc"])


def measure_edge(img, band, kind, block=256, search=60):
    """在每個 X 區塊找尺邊緣的次像素行位置。kind: 'trailing'(band 結尾) / 'leading'(band 開頭)。"""
    h, w = img.shape
    y0 = band[1] if kind == "trailing" else band[0]
    r0, r1 = max(0, y0 - search), min(h, y0 + search)
    if r1 - r0 < 10:
        return []
    sub = img[r0:r1].astype(np.float32)
    pts, strengths = [], []
    for x0 in range(0, w - block + 1, block):
        prof = _smooth(sub[:, x0:x0 + block].mean(axis=1), 1.5)
        g = np.gradient(prof)
        if kind == "trailing":
            g = -g          # 亮 → 暗 為正
        i = int(np.argmax(g))
        strengths.append(g[i])
        pts.append((x0 + block / 2, r0 + _parabolic(g, i), g[i]))
    if not pts:
        return []
    med = np.median(strengths)
    return [(x, y) for x, y, s in pts if s > 0.35 * med and s > 1.0]


def _profile(img_rows):
    """欄平均 → 高通 → 刻度變成正的尖峰。回傳 (neg, valid)。"""
    col = img_rows.astype(np.float32).mean(axis=0)
    base = _smooth(col, 40)
    valid = base > 0.35 * np.median(base)          # 兩端漸暈太暗的地方不用
    # 刻度是約 15 px 寬的刻槽，兩側各一條暗邊；先平滑成單一暗谷再定位中心
    neg = _smooth(base - col, 5.0)
    neg[~valid] = 0
    return neg, valid


def _dips(neg, valid, k=4.0, nms=30):
    """找刻度暗谷。門檻 = 最深刻度的 30%（刻度很密時雜訊估計會被刻度本身拉高，不能只靠 MAD）。"""
    if not valid.any():
        return []
    v = neg[valid]
    mad = 1.4826 * np.median(np.abs(v - np.median(v))) + 1e-6
    thr = max(0.3 * np.percentile(v, 99.5), min(k, 2.5) * mad)
    w = len(neg)
    return [j for j in range(nms, w - nms)
            if valid[j] and neg[j] > thr and neg[j] == neg[j - nms:j + nms + 1].max()]


def _mode_spacing(peaks, lo=20, hi=4000):
    d = np.diff(peaks)
    d = d[(d > lo) & (d < hi)]
    if len(d) < 3:
        return None, 0
    hist, edges = np.histogram(d, bins=np.arange(lo, hi + 2, 4))
    mode = edges[np.argmax(hist)] + 2
    near = d[np.abs(d - mode) < 0.12 * mode]
    return (float(np.median(near)) if len(near) else float(mode)), int(len(near))


def _grid_fit(pos, p0):
    """把刻度位置對齊到等距格線，回傳 (精修週期, 殘差, 保留的 index, 保留的位置)。"""
    pos = np.asarray(pos, float)
    p = p0
    for _ in range(4):
        idx = np.round((pos - pos[0]) / p)
        a, p, rms, keep = _robust_line(idx, pos, k=3)
    return p, rms, idx[keep], pos[keep]


UNIT_BY_SUBDIV = {8: (INCH_MM, "英制 1/8 吋"), 16: (INCH_MM, "英制 1/16 吋"), 32: (INCH_MM, "英制 1/32 吋"),
                  10: (10.0, "公制 1 mm"), 20: (10.0, "公制 0.5 mm")}


def _subdivision(neg_full, x0, p, w, valid):
    """沿格線 x0 + k p 取欄平均深度（刻度越長越深），找數字線的倍數 m。"""
    ks = np.arange(-int(x0 // p), int((w - x0) // p) + 1)
    xs = x0 + ks * p
    ok = (xs >= 3) & (xs < w - 3)
    ks, xs = ks[ok], xs[ok]
    ok = np.array([valid[int(round(x))] for x in xs], bool)
    ks, xs = ks[ok], xs[ok]
    if len(ks) < 12:
        return 0, 0.0, float("nan")
    d = np.array([neg_full[int(round(x)) - 3:int(round(x)) + 4].max() for x in xs])
    best = {}
    for m in (2, 4, 5, 8, 10, 16, 20):
        if len(ks) < 1.5 * m:
            continue
        sc = [(d[(ks - ph) % m == 0].mean(), ph) for ph in range(m) if ((ks - ph) % m == 0).any()]
        best[m] = max(sc)
    if not best:
        return 0, 0.0, float("nan")
    top = max(v[0] for v in best.values())
    for m in sorted(best):
        if best[m][0] >= 0.93 * top:
            contrast = (best[m][0] - d.mean()) / (d.std() + 1e-6)
            ph = best[m][1]
            k0 = ks[(ks - ph) % m == 0].min()          # 畫面中最左邊那條數字線
            return m, float(contrast), float(x0 + k0 * p)
    return 0, 0.0, float("nan")


def _major_phase(img, band, tick_positions, p, m):
    """已知細分數 m 時，在刻度格線上找最長的那組（數字線），回傳最左邊數字線的 X。"""
    if not tick_positions or not m:
        return float("nan")
    r0, r1 = band
    mrg = max(2, (r1 - r0) // 25)
    neg, valid = _profile(img[r0 + mrg:r1 - mrg])
    w = img.shape[1]
    x0 = tick_positions[0]
    ks = np.arange(-int(x0 // p), int((w - x0) // p) + 1)
    xs = x0 + ks * p
    ok = (xs >= 3) & (xs < w - 3)
    ks, xs = ks[ok], xs[ok]
    ok = np.array([valid[int(round(x))] for x in xs], bool)
    ks, xs = ks[ok], xs[ok]
    if len(ks) < m:
        return float("nan")
    d = np.array([neg[int(round(x)) - 3:int(round(x)) + 4].max() for x in xs])
    ph = max(range(m), key=lambda q: d[(ks - q) % m == 0].mean() if ((ks - q) % m == 0).any() else -1)
    k0 = ks[(ks - ph) % m == 0].min()
    return float(x0 + k0 * p)


def measure_ticks(img, band, unit_override_mm=None, nstrips=None):
    """量 X 解析度。

    1. 把尺切成橫條，每條各自找等距刻度並擬合格線（只留擬合乾淨的）。
    2. 在整條尺的欄平均上，沿這組格線取刻度深度：數字線最長最深 → 找出每隔 m 格一條數字線。
    3. m = 8、16 → 英制（數字間距 25.4 mm）；m = 10、20 → 公制（10 mm）。mm/px = 數字間距 /（m × p）。
    英制、公制刻度都看得到時兩組各算一次，互相驗證。
    """
    r0, r1 = band
    mrg = min(15, max(2, (r1 - r0) // 25))
    rows = img[r0 + mrg:r1 - mrg]
    if rows.shape[0] < 20:
        return None
    w = img.shape[1]
    if nstrips is None:
        nstrips = int(np.clip(rows.shape[0] // 120, 6, 24))   # 每條約 120 行
    neg_full, valid_full = _profile(rows)
    cands = []
    cuts = np.linspace(0, rows.shape[0], nstrips + 1).astype(int)
    for s0, s1 in zip(cuts[:-1], cuts[1:]):
        if s1 - s0 < 8:
            continue
        n_, v_ = _profile(rows[s0:s1])
        pk = _dips(n_, v_, k=4)
        sp, cnt = _mode_spacing(pk)
        if not sp or cnt < 4:
            continue
        pos = np.array([_parabolic(n_, j) for j in pk])
        # 只留落在格線上的刻度
        idx = np.round((pos - pos[0]) / sp)
        on = np.abs(pos - pos[0] - idx * sp) < 0.15 * sp
        if on.sum() < 5:
            continue
        p, rms, idx_k, pos_k = _grid_fit(pos[on], sp)
        if len(pos_k) < 5 or rms > 0.03 * p:
            continue
        m, contrast, major_x0 = _subdivision(neg_full, pos_k[0], p, w, valid_full)
        cands.append(dict(p=p, rms=rms, idx=idx_k, pos=pos_k, m=m, contrast=contrast, major_x0=major_x0,
                          rows=(r0 + mrg + int(s0), r0 + mrg + int(s1))))
    if not cands:
        return None
    opts = _options(cands, unit_override_mm)
    if opts:
        best = _pick(opts)
        res = _cand_result(best["cand"], best["n"], best["unit"], unit_override_mm, opts)
    else:
        main = max(cands, key=lambda c: (len(c["pos"]), -c["rms"]))
        res = _cand_result(main, 0, float("nan"), unit_override_mm, [])
    res["cands"], res["opts"] = cands, opts
    return res


def _options(cands, unit_override_mm=None):
    """每組刻度依它的細分數換算出一個解析度候選（µm/px）。"""
    opts = []
    for c in cands:
        n = c["m"]
        if n not in UNIT_BY_SUBDIV or c["contrast"] < 0.5:
            continue
        unit = UNIT_BY_SUBDIV[n][0]
        if unit_override_mm:
            if (unit_override_mm > 20) != (unit > 20):
                continue                      # 使用者指定的單位和這組刻度不符
            unit = float(unit_override_mm)
        opts.append(dict(res=unit / (n * c["p"]) * 1000, w=len(c["pos"]), cand=c, n=n, unit=unit))
    return opts


def _pick(opts, target=None, tol=0.03):
    """多數決：選被最多刻度支持的解析度；有 target 時選最接近 target（容差 tol）。"""
    if target is not None:
        near = [o for o in opts if abs(o["res"] - target) / target < tol]
        return max(near, key=lambda o: o["w"]) if near else None
    def support(o):
        return sum(q["w"] for q in opts if abs(q["res"] - o["res"]) / o["res"] < 0.015)
    return max(opts, key=lambda o: (support(o), o["w"]))


def _cand_result(c, n, unit_mm, unit_override_mm, opts):
    p, rms, idx_k, pos_k = c["p"], c["rms"], c["idx"], c["pos"]
    lr = float("nan")
    if len(pos_k) >= 10:
        mid = np.median(pos_k)
        L, R = pos_k < mid, pos_k >= mid
        if L.sum() >= 4 and R.sum() >= 4:
            pl = np.polyfit(idx_k[L], pos_k[L], 1)[0]
            pr = np.polyfit(idx_k[R], pos_k[R], 1)[0]
            lr = (pr - pl) / ((pr + pl) / 2) * 100
    if n:
        label = UNIT_BY_SUBDIV[n][1]
        auto = ("手動：數字間距 %g mm，" % unit_mm if unit_override_mm else "自動：") + label
        others = sorted({(UNIT_BY_SUBDIV[o["n"]][1], round(o["res"], 3)) for o in opts
                         if o["cand"] is not c and abs(o["res"] - unit_mm / (n * p) * 1000) / o["res"] < 0.015})
        if others:
            auto += "；另一組刻度驗證 " + "、".join(f"{lb} {v:.3f}" for lb, v in others[:2])
    else:
        auto = "無法判斷刻度單位，請手動設定數字間距"
    return dict(period=p, count=len(pos_k), rms=rms, positions=pos_k.tolist(), lr=lr, rows=c["rows"],
                subdiv=n, unit_mm=unit_mm if n else float("nan"), major_px=n * p if n else float("nan"),
                major_x0=c["major_x0"] if (n and c["m"] == n) else float("nan"), auto=auto)


def _apply_ticks(r, t, width):
    r.tick_period_px = t["period"]; r.tick_count = t["count"]; r.tick_rms_px = t["rms"]
    r.tick_positions = t["positions"]; r.scale_lr_pct = t["lr"]; r.major_px = t["major_px"]
    r.major_x0 = t["major_x0"]; r.tick_rows = t.get("rows", (0, 0))
    r.subdiv = t["subdiv"]; r.unit_mm = t["unit_mm"]; r.unit_auto = t["auto"]
    if r.subdiv and not math.isnan(r.unit_mm):
        r.mm_per_px = r.unit_mm / (r.subdiv * r.tick_period_px)
        r.um_per_px = r.mm_per_px * 1000
        r.fov_mm = r.mm_per_px * width
    else:
        r.mm_per_px = r.um_per_px = r.fov_mm = float("nan")


def analyze_camera(name, img, unit_override_mm=None, edge_kind=None):
    r = CamResult(name=name, height=img.shape[0], width=img.shape[1])
    r.cands, r.opts = [], []          # 不進 dataclass（不輸出到報告），給整組相機多數決用
    fb = find_band(img)
    if fb is None:
        r.msg = "找不到尺（影像沒有明顯亮區）"
        return r
    band, _, _ = fb
    r.band = band
    h = img.shape[0]
    kinds = []
    if band[1] < h - 30:
        kinds.append("trailing")
    if band[0] > 30:
        kinds.append("leading")
    if edge_kind:
        kinds = [edge_kind] if edge_kind in kinds else []
    if kinds:
        r.edge_kind = kinds[0]
        pts = measure_edge(img, band, r.edge_kind)
        if len(pts) >= 4:
            xs, ys = zip(*pts)
            a, b, rms, keep = _robust_line(xs, ys)
            r.edge_slope = b
            r.edge_y_center = a + b * (img.shape[1] / 2)
            r.edge_rms = rms
            r.edge_points = [(float(x), float(y)) for x, y, k in zip(xs, ys, keep) if k]
    lines = measure_level(img, band)
    if lines:
        r.hlines = lines
        sl = [l["slope"] for l in lines]
        r.level_slope = float(np.median(sl))
        r.level_spread_px = (max(sl) - min(sl)) * (img.shape[1] - 1)
        r.level_src = f"刻線 {len(lines)} 條"
    elif not math.isnan(r.edge_slope):
        r.level_slope = r.edge_slope
        r.level_spread_px = float("nan")
        r.level_src = "尺邊緣（找不到清楚的水平刻線）"
    if not math.isnan(r.level_slope):
        r.level_dpx = r.level_slope * (img.shape[1] - 1)
    t = measure_ticks(img, band, unit_override_mm)
    r.cands, r.opts = [], []          # 不進 dataclass（不輸出到報告），給整組相機多數決用
    if t is not None:
        _apply_ticks(r, t, img.shape[1])
        r.cands, r.opts = t["cands"], t["opts"]
    _update_ok(r)
    return r


def _update_ok(r):
    problems = []
    if math.isnan(r.level_slope):
        problems.append("找不到水平刻線或尺邊緣，量不到水平度")
    if math.isnan(r.edge_slope):
        problems.append("找不到尺的邊緣，量不到前後落差（尺要完整通過）")
    if math.isnan(r.mm_per_px):
        problems.append("量不到刻度解析度")
    r.ok = not problems
    r.msg = "；".join(problems)


# ---------------------------------------------------------------- 相機之間
def _tukey(n, frac):
    w = np.ones(n)
    m = max(1, int(n * frac))
    ramp = 0.5 - 0.5 * np.cos(np.pi * np.arange(m) / m)
    w[:m] = ramp
    w[n - m:] = ramp[::-1]
    return w


def _hipass(a, r):
    return a - cv2.blur(a, (2 * r + 1, 2 * r + 1), borderType=cv2.BORDER_REFLECT)


def _ncc(P, Q, dx, dy):
    """Q(u, v) 對 P(u+dx, v+dy) 的重疊區相關係數。"""
    h, w = P.shape
    u0, u1 = max(0, -dx), min(w, w - dx)
    v0, v1 = max(0, -dy), min(h, h - dy)
    if u1 - u0 < 4 or v1 - v0 < 20:
        return -1.0
    q = Q[v0:v1, u0:u1].ravel()
    p_ = P[v0 + dy:v1 + dy, u0 + dx:u1 + dx].ravel()
    q = q - q.mean(); p_ = p_ - p_.mean()
    d = math.sqrt(float((q * q).sum()) * float((p_ * p_).sum()))
    return float((q * p_).sum() / d) if d > 1e-9 else -1.0


def match_seam(img_a, band_a, img_b, band_b, dy_hint=0.0, strip=2600, ds=4, dy_range=None):
    """接縫比對；平台加減速時兩支相機的尺高（行數）可能差好幾 %，連粗比對都對不上。
    一般比對失敗、而兩邊尺高差 ≥ 1% 時，先把 B 依尺高比例在 Y 方向拉成和 A 一樣再比對，結果換回原始 B 的行。"""
    m = _match_seam_core(img_a, band_a, img_b, band_b, dy_hint, strip, ds, dy_range)
    ha, hb = band_a[1] - band_a[0], band_b[1] - band_b[0]
    if (m and m.get("ok")) or ha < 80 or hb < 80:
        return m
    k = hb / ha
    if abs(k - 1) < 0.01:
        return m
    w = img_b.shape[1]
    cb = (band_b[0] + band_b[1]) / 2.0
    ca = (band_a[0] + band_a[1]) / 2.0
    # 拉伸後 B 的第 r 行 = 原始 B 的第 cb + (r − cb)·k 行（尺中心不動）
    r0, r1 = int(cb - ha / 2) - 400, int(cb + ha / 2) + 400
    r0, r1 = max(r0, 0), min(r1, img_b.shape[0], int((img_b.shape[0] - 1 - cb) / k + cb))
    if r1 - r0 < ha:
        return m
    rows = np.arange(r0, r1, dtype=np.float32)
    my = (cb + (rows - cb) * k).astype(np.float32)
    sub = cv2.remap(img_b, np.tile(np.arange(w, dtype=np.float32), (len(rows), 1)),
                    np.repeat(my[:, None], w, 1), cv2.INTER_LINEAR, borderMode=cv2.BORDER_REPLICATE)
    img_b2 = np.zeros_like(img_b)
    img_b2[r0:r1] = sub
    band_b2 = (int(round(cb - ha / 2)), int(round(cb + ha / 2)))
    hint2 = None
    if dy_hint:
        hint2 = cb + (ca + dy_hint - cb) / k - ca
    m2 = _match_seam_core(img_a, band_a, img_b2, band_b2, hint2 or 0.0, strip, ds,
                          dy_range if dy_range is not None else (None if hint2 is None else 60))
    if not (m2 and m2.get("ok")):
        return m if (m and (not m2 or m.get("ncc", -1) >= m2.get("ncc", -1))) else m2
    # 換回原始 B：A 尺中心那一行對到拉伸後 B 的 ca + dy 行 → 原始 B 的行
    b_raw = cb + (ca + m2["dy"] - cb) * k
    m2["dy"] = b_raw - ca
    for key in ("scale", "scale_max"):
        s = m2.get(key, float("nan"))
        m2[key] = (k - 1) + (0.0 if math.isnan(s) else s)
    m2["scale_comp"] = True
    m2["prescale"] = k
    return m2


def _match_seam_core(img_a, band_a, img_b, band_b, dy_hint=0.0, strip=2600, ds=4, dy_range=None):
    """找相鄰兩支相機共同拍到的那段尺（作法同 v10）：A 的右邊條 vs B 的左邊條。

    回傳 dict(ov_px=重疊寬度(像素), dx, dy=B 相對 A 的行差, ncc) 或 None。
    dy_hint：由水平刻線配對得到的 B−A 行差，可大幅縮小搜尋、避免被週期刻度騙到。
    """
    h_a, w = img_a.shape
    sw = min(strip, int(w * 0.45))
    # 取兩張影像都有尺的行：A 的尺範圍，B 對應位移 dy_hint
    dyh = int(round(dy_hint or 0))
    r0 = max(band_a[0], band_b[0] - dyh, 0)
    r1 = min(band_a[1], band_b[1] - dyh, h_a, img_b.shape[0] - dyh)
    if r1 - r0 < 80:
        return None
    rows = slice(r0, r1)
    if r0 + dyh < 0 or r1 + dyh > img_b.shape[0]:
        return None
    P_full = img_a[rows, w - sw:].astype(np.float32)
    Q_full = img_b[r0 + dyh:r1 + dyh, :sw].astype(np.float32)
    # 降解析度做 FFT 相位相關
    P = cv2.resize(P_full, (sw // ds, (r1 - r0) // ds), interpolation=cv2.INTER_AREA)
    Q = cv2.resize(Q_full, (sw // ds, (r1 - r0) // ds), interpolation=cv2.INTER_AREA)
    P, Q = _hipass(P, 8), _hipass(Q, 8)
    h, wd = P.shape
    nx, ny = 1 << int(math.ceil(math.log2(2 * wd))), 1 << int(math.ceil(math.log2(2 * h)))
    win = np.outer(_tukey(h, 0.04), _tukey(wd, 0.02)).astype(np.float32)

    def spec(a):
        z = np.zeros((ny, nx), np.float32)
        z[:h, :wd] = (a - a.mean()) * win
        return np.fft.rfft2(z)
    FA, FB = spec(P), spec(Q)
    cp = FA * np.conj(FB)
    cp /= np.abs(cp) + 1e-9
    corr = np.fft.irfft2(cp, s=(ny, nx))
    # 候選：dx 在 (4, wd-6)，dy 在允許範圍內
    lim = (dy_range if dy_range is not None else (8 if dy_hint else h - 25)) // ds + 1
    cand = []
    flat = np.argsort(corr.ravel())[::-1][:4000]
    for idx in flat:
        y, x = divmod(int(idx), nx)
        dx = x if x < nx // 2 else x - nx
        dy = y if y < ny // 2 else y - ny
        if dx < 4 or dx > wd - 6 or abs(dy) > lim:
            continue
        cand.append((dx, dy))
        if len(cand) >= 40:
            break
    if not cand:
        return None
    best = max(((_ncc(P, Q, dx, dy), dx, dy) for dx, dy in cand))
    n0, dx0, dy0 = best
    if n0 < 0.3:
        return dict(ok=False, ncc=n0)
    Hf = P_full.shape[0]
    # Y 比例差：平台在加減速時，前後位置不同的兩支相機看到尺的速度不同，影像 Y 方向長短不一，
    # 細紋理越往兩端錯得越多。先逐段量位移、擬合比例，必要時把 B 依比例重新取樣再精修。
    dyc = dy0 * ds
    drift = _seam_drift(P_full, Q_full, dx0 * ds, dyc, ds)
    v_lo, v_hi = 0, Hf
    warp = None
    if drift and abs(drift[2]) >= 0.002:
        yy = np.arange(Hf, dtype=np.float64)
        fy = np.polyval(drift[0], yy)
        my = (yy - dyc + fy).astype(np.float32)
        mx = np.arange(sw, dtype=np.float32)
        Q_full = cv2.remap(Q_full, np.tile(mx, (Hf, 1)), np.repeat(my[:, None], sw, 1),
                           cv2.INTER_LINEAR, borderMode=cv2.BORDER_REFLECT)
        ok_rows = np.nonzero((my >= 0) & (my <= Hf - 1))[0]
        v_lo, v_hi = int(ok_rows[0]), int(ok_rows[-1]) + 1
        warp = drift[0]
        dy0 = 0
    # 全解析度精修（行數太多時只取中間 800 行加速）
    mid = (v_lo + v_hi) // 2
    c0 = max(v_lo, mid - 400); c1 = min(v_hi, c0 + 800)
    # 精修前先輕微模糊：鋼尺拉絲紋理與像素雜訊在兩支相機間對不太上，只留刻度/數字等結構
    Pf = _hipass(cv2.GaussianBlur(P_full, (0, 0), 2), 8)
    Qf = _hipass(cv2.GaussianBlur(Q_full, (0, 0), 2), 8)
    bestf = (-2, 0, 0)
    for ddy in range(-ds, ds + 1):
        for ddx in range(-ds, ds + 1):
            dx, dy = dx0 * ds + ddx, dy0 * ds + ddy
            n = _ncc_rows(Pf, Qf, dx, dy, c0, c1)
            if n > bestf[0]:
                bestf = (n, dx, dy)
    n, dx, dy = bestf
    blur = 0.0
    if max(n, n0) < 0.5:
        # 退路：其中一支失焦時，細紋理（拉絲、雜訊）兩邊長得不一樣，細比對會失敗。
        # 改成更模糊（σ=4、8 px）只比刻度/數字等粗結構，位置仍在低解析度找到的附近精修。
        # 粗結構很稀疏（刻線、數字），用全部行；行方向也模糊過，隔 2 行取一行即可，行差搜尋放寬到 ±4·ds 行。
        for s in (4.0, 8.0):
            Ps = _hipass(cv2.GaussianBlur(P_full, (0, 0), s), int(4 * s))
            Qs = _hipass(cv2.GaussianBlur(Q_full, (0, 0), s), int(4 * s))
            P2, Q2 = Ps[::2], Qs[::2]
            bs = (-2, 0, 0)
            for ddy in range(-2 * ds, 2 * ds + 1):           # 以 2 行為單位
                for ddx in range(-ds, ds + 1):
                    v = _ncc_rows(P2, Q2, dx0 * ds + ddx, (dy0 * ds) // 2 + ddy, v_lo // 2, v_hi // 2)
                    if v > bs[0]:
                        bs = (v, dx0 * ds + ddx, ((dy0 * ds) // 2 + ddy) * 2)
            if bs[0] >= 0.5:
                n, dx, dy = bs
                Pf, Qf, blur = Ps, Qs, s
                c0, c1 = v_lo, v_hi
                break
    l_, r_ = _ncc_rows(Pf, Qf, dx - 1, dy, c0, c1), _ncc_rows(Pf, Qf, dx + 1, dy, c0, c1)
    den = l_ - 2 * n + r_
    sub = max(-0.5, min(0.5, 0.5 * (l_ - r_) / den)) if abs(den) > 1e-9 else 0.0
    dxs = dx + sub
    # 判定：全解析度或低解析度任一 ≥ 0.5，且兩者找到的位置一致（精修只在 ±ds 內搜尋，本來就一致）
    ok = max(n, n0) >= 0.5
    if warp is not None:
        # B 已依比例重新取樣：換回原始 B 的行差（取重疊行的中間那一行為準）
        # P 行 yc 對到重取樣後 B 的第 yc − dy 行 = 原始 B 的第 (yc − dy) − dyc + f(yc − dy) 行
        yc = (v_lo + v_hi) / 2
        dy = yc - ((yc - dy) - dyc + float(np.polyval(warp, yc - dy)))
    ok = max(n, n0) >= 0.5
    res = dict(ok=ok, ncc=max(n, n0), ncc_full=n, ncc_coarse=n0, dx=dxs, ov_px=sw - dxs, dy=dyh - dy, blur=blur,
               scale=drift[1] if drift else float("nan"), scale_max=drift[2] if drift else float("nan"),
               scale_comp=warp is not None)
    # 兩支的清晰度（重疊區裡「細尺度 ÷ 粗尺度」的邊緣強度，數字小的比較糊）
    ov = max(0, int(round(sw - dx)))
    res["sharp_a"], res["sharp_b"] = _sharpness(P_full[:, sw - ov:]), _sharpness(Q_full[v_lo:v_hi, :ov])
    # Q(u, v) = P(u+dx, v+dy) → 同一點在 B 的行 = 在 A 的行 − dy；再加回事先位移的 dy_hint
    return res


def _seam_drift(P, Q, dx, dy, ds, seg=96, step=48, R=90):
    """重疊區逐段比對 B 相對 A 的行位移，擬合 位移 = f(行)（二次曲線）。

    P 行 y 名義上對到 Q 行 y − dy + f(y)；回傳 (f 係數, 比例差中位數, 比例差最大值, 段數) 或 None。
    比例差 = f'(y)，就是兩支相機的 Y 比例差。
    """
    H, sw = P.shape
    ov = sw - dx
    if ov < 60:
        return None
    Pb = _hipass(cv2.GaussianBlur(P, (0, 0), 1.5), 6)
    Qb = _hipass(cv2.GaussianBlur(Q, (0, 0), 1.5), 6)
    m = ds + 10
    ys, sh = [], []
    for y in range(0, H - seg, step):
        q0 = y - dy - R
        if q0 < 0 or q0 + seg + 2 * R > H:
            continue
        t = Pb[y:y + seg, dx + m:sw - m]
        if t.shape[1] < 30 or t.std() < 1e-3:
            continue
        s = Qb[q0:q0 + seg + 2 * R, 10:ov - 10]
        r = cv2.matchTemplate(s, t, cv2.TM_CCOEFF_NORMED)
        _, q, _, loc = cv2.minMaxLoc(r)
        if q > 0.5 and 0 < loc[1] < 2 * R:
            ys.append(y + seg / 2); sh.append(loc[1] - R)
    if len(ys) < 6 or (max(ys) - min(ys)) < 0.3 * H:
        return None
    ys, sh = np.asarray(ys, float), np.asarray(sh, float)
    # 加減速時比例本身也在變（位移對行數是曲線），用二次曲線擬合並反覆剔除離群段
    deg = 2 if len(ys) >= 10 else 1
    keep = np.ones(len(ys), bool)
    for _ in range(5):
        c = np.polyfit(ys[keep], sh[keep], deg)
        r = sh - np.polyval(c, ys)
        sd = 1.4826 * np.median(np.abs(r[keep])) + 0.5
        kn = np.abs(r) < 3 * sd
        if kn.sum() < 6 or (kn == keep).all():
            break
        keep = kn
    if keep.sum() < 6:
        return None
    k = np.polyval(np.polyder(c), ys[keep])          # 各段的比例差
    return c, float(np.median(k)), float(k[np.argmax(np.abs(k))]), int(keep.sum())


def _sharpness(a):
    """細(σ=1)/粗(σ=3) 尺度的 X 方向邊緣強度比（×100），越大越清楚；與對焦輔助同一種量法的簡化版。"""
    if a.size == 0 or a.shape[1] < 32:
        return float("nan")
    b = cv2.blur(a, (1, 16))[::16]

    def e(s):
        r = int(math.ceil(4 * s)); x = np.arange(-r, r + 1, dtype=np.float64)
        k = -x * np.exp(-x * x / (2 * s * s)); k /= np.abs((k * x).sum())
        return float((cv2.filter2D(b, -1, k[::-1].reshape(1, -1).astype(np.float32)) ** 2).mean())
    e1, e3 = e(1.0), e(3.0)
    return 100.0 * math.sqrt(e1 / e3) if e3 > 0 else float("nan")


def _ncc_rows(P, Q, dx, dy, c0, c1):
    """在 Q 的第 c0–c1 行範圍內算重疊區相關係數（加速用）。"""
    h, w = P.shape
    u0, u1 = max(0, -dx), min(w, w - dx)
    v0, v1 = max(c0, -dy), min(c1, h - dy)
    if u1 - u0 < 4 or v1 - v0 < 20:
        return -1.0
    q = Q[v0:v1, u0:u1].ravel()
    p_ = P[v0 + dy:v1 + dy, u0 + dx:u1 + dx].ravel()
    q = q - q.mean(); p_ = p_ - p_.mean()
    d = math.sqrt(float((q * q).sum()) * float((p_ * p_).sum()))
    return float((q * p_).sum() / d) if d > 1e-9 else -1.0


def _line_offset(c, cr, coarse=None, tol=3.0):
    """用水平刻線算兩支相機的前後落差（行）。

    兩支相機拍到的是同一組刻線，刻線之間的間距排列相同；找一個位移讓最多條刻線對上，
    有多個位移都對得上時（間距剛好重複），取最接近 coarse（尺邊緣估計）的那個。
    """
    A = [l["yc"] for l in c.hlines]
    B = [l["yc"] for l in cr.hlines]
    if len(A) < 2 or len(B) < 2:
        return None
    best = None
    for a in A:
        for b in B:
            d = a - b
            pairs = []
            for ai in A:
                j = min(B, key=lambda bj: abs(ai - bj - d))
                if abs(ai - j - d) < tol:
                    pairs.append(ai - j)
            if len(pairs) < 2:
                continue
            dd = float(np.mean(pairs))
            key = (len(pairs), -(abs(dd - coarse) if coarse is not None and not math.isnan(coarse) else 0))
            if best is None or key > best[0]:
                best = (key, dd, len(pairs))
    if best is None:
        return None
    return best[1], best[2]


def analyze_rig(images, order, speed_mm_s=None, line_rates=None, trig_offsets_s=None,
                unit_override_mm=None, ref=None, first_numbers=None, use_matching=True,
                position_scale="metric", flip_v=False):
    """images: {名稱: uint8 影像}；order: 沿尺由小到大的相機順序。

    line_rates: {名稱: 行頻 Hz}；trig_offsets_s: {名稱: 該相機觸發送出時間相對第一支（秒）}；
    first_numbers: {名稱: 畫面中最左邊的完整數字}（選填，用來算各相機在尺上的絕對位置）；
    position_scale: "metric"（數字 = 公分）/ "inch"（數字 = 英吋），first_numbers 指的是哪一種刻度。
    flip_v: 影像上下鏡射後再分析（平台往反方向掃描時，讓正負號和現場方向一致）。
    """
    if flip_v:
        images = {k: v[::-1] for k, v in images.items()}
    order = [n for n in order if n in images] + [n for n in images if n not in order]
    cams = {}
    for n in order:
        cams[n] = analyze_camera(n, images[n], unit_override_mm)
    # 1) 所有相機用同一種邊緣（看得最多的那種）
    kinds = [c.edge_kind for c in cams.values() if c.edge_kind]
    common = max(set(kinds), key=kinds.count) if kinds else None
    for n in order:
        if common and cams[n].edge_kind != common:
            cams[n] = analyze_camera(n, images[n], unit_override_mm, edge_kind=common)
    # 2) 同一把尺、同樣的鏡頭：所有相機的解析度候選一起多數決，偏離太多的相機改選最接近的候選
    all_opts = [o for c in cams.values() for o in c.opts]
    if all_opts:
        g = _pick(all_opts)["res"]
        for n in order:
            c = cams[n]
            if not math.isnan(c.um_per_px) and abs(c.um_per_px - g) / g < 0.03:
                continue
            o = _pick(c.opts, target=g) if c.opts else None
            if o is not None:
                t = _cand_result(o["cand"], o["n"], o["unit"], unit_override_mm, c.opts)
                t["auto"] += "（依全部相機多數決選定）"
            else:
                # 單位判斷失敗：找一組刻度，用某種細分數換算後最接近多數決結果
                best = None
                for cd in c.cands:
                    for sub, (unit, _) in UNIT_BY_SUBDIV.items():
                        if unit_override_mm and (unit_override_mm > 20) != (unit > 20):
                            continue
                        u = float(unit_override_mm or unit)
                        err = abs(u / (sub * cd["p"]) * 1000 - g) / g
                        if err < 0.03 and (best is None or err < best[0]):
                            best = (err, cd, sub, u)
                if best is None:
                    c.mm_per_px = c.um_per_px = c.fov_mm = float("nan")
                    c.unit_auto = f"量到的刻度和其他相機（{g:.3f} µm/px）對不起來"
                    _update_ok(c)
                    continue
                _, cd, sub, u = best
                t = _cand_result(cd, sub, u, unit_override_mm, [])
                t["major_x0"] = _major_phase(images[n], c.band, list(cd["pos"]), cd["p"], sub)
                t["auto"] = f"沿用其他相機的判斷：{UNIT_BY_SUBDIV[sub][1]}"
            _apply_ticks(c, t, c.width)
            _update_ok(c)

    # 3) Y 方向：每行多少 mm、傾斜角；順便用尺的刻線評對焦
    for n, c in cams.items():
        if c.band != (0, 0):
            f = ruler_focus(images[n], c.band)
            c.focus = {k: (v.tolist() if isinstance(v, np.ndarray) else v) for k, v in f.items()}
        lr = (line_rates or {}).get(n)
        if speed_mm_s and lr:
            c.mm_per_line = speed_mm_s / lr
        if not math.isnan(c.level_slope) and not math.isnan(c.mm_per_px):
            ymm = c.mm_per_line if not math.isnan(c.mm_per_line) else c.mm_per_px  # 沒速度就假設方形像素
            c.tilt_deg = math.degrees(math.atan(c.level_slope * ymm / c.mm_per_px))
            c.edge_dy_fov_mm = c.level_slope * (c.width - 1) * ymm

    # 4) 前後落差、傾斜差（相對參考相機）
    ref = ref if ref in cams else (order[0] if order else None)
    offsets = {}
    for n in order:
        c, cr = cams[n], cams.get(ref)
        o = dict(raw_lines=float("nan"), corr_lines=float("nan"), mm=float("nan"),
                 tilt_diff_deg=float("nan"), trig_ms=float("nan"), src="")
        if trig_offsets_s and n in trig_offsets_s and ref in trig_offsets_s:
            o["trig_ms"] = (trig_offsets_s[n] - trig_offsets_s[ref]) * 1000
        coarse = (c.edge_y_center - cr.edge_y_center) if cr and not math.isnan(c.edge_y_center) \
            and not math.isnan(cr.edge_y_center) else float("nan")
        raw = float("nan")
        if cr is c:
            raw, o["src"] = 0.0, "參考"
        elif cr:
            lo = _line_offset(c, cr, coarse)
            if lo:
                raw, o["src"] = lo[0], f"刻線 {lo[1]} 條對齊"
            elif not math.isnan(coarse):
                raw, o["src"] = coarse, "尺邊緣（刻線對不上）"
        if not math.isnan(raw):
            o["raw_lines"] = raw
            corr = raw
            lr = (line_rates or {}).get(n)
            if lr and not math.isnan(o["trig_ms"]):
                # 晚觸發的相機影像起點較晚 → 同一條刻線出現在較前面的行，要加回來
                # （影像上下鏡射時時間方向相反，修正量也要反號）
                corr = raw + (-1 if flip_v else 1) * o["trig_ms"] / 1000 * lr
            o["corr_lines"] = corr
            if not math.isnan(c.mm_per_line):
                o["mm"] = corr * c.mm_per_line
        if cr and not math.isnan(c.tilt_deg) and not math.isnan(cr.tilt_deg):
            o["tilt_diff_deg"] = c.tilt_deg - cr.tilt_deg
        offsets[n] = o

    # 5) 沿尺的絕對位置：使用者輸入畫面最左邊的數字（指定刻度種類，所有相機用同一種刻度算）
    inch = position_scale == "inch"
    scale_unit = INCH_MM if inch else 10.0
    for n, c in cams.items():
        if math.isnan(c.mm_per_px):
            continue
        x0 = float("nan")
        if c.subdiv and (c.unit_mm > 20) == inch and not math.isnan(c.major_x0):
            x0 = c.major_x0
        else:
            # 用該刻度種類的候選刻度找數字線位置
            for cd in sorted(c.cands, key=lambda q: -len(q["pos"])):
                for sub in ((8, 16, 32) if inch else (10, 20)):
                    if abs(scale_unit / (sub * cd["p"]) - c.mm_per_px) / c.mm_per_px < 0.03:
                        x0 = _major_phase(images[n], c.band, list(cd["pos"]), cd["p"], sub)
                        break
                if not math.isnan(x0):
                    break
        c.pos_x0 = x0
        num = (first_numbers or {}).get(n)
        if num is None:
            continue
        if math.isnan(x0):
            c.msg = "；".join([m for m in [c.msg, f"畫面中找不到{'英吋' if inch else '公分'}數字線，無法算位置"] if m])
            continue
        c.left_mm = num * scale_unit - x0 * c.mm_per_px
    # 6) 相鄰接縫：影像比對（同 v10）求重疊，刻度數字（有填的話）用來交叉驗證
    pairs = []
    for a, b in zip(order, order[1:]):
        ca, cb = cams[a], cams[b]
        p = dict(a=a, b=b, gap_mm=float("nan"), pitch_mm=float("nan"), ov_src="",
                 ov_img_px=float("nan"), ov_img_mm=float("nan"), pitch_img_mm=float("nan"), ncc=float("nan"),
                 ov_num_mm=float("nan"), pitch_num_mm=float("nan"))
        if not math.isnan(ca.left_mm) and not math.isnan(cb.left_mm):
            p["ov_num_mm"] = (ca.left_mm + ca.fov_mm) - cb.left_mm
            p["pitch_num_mm"] = (cb.left_mm + cb.fov_mm / 2) - (ca.left_mm + ca.fov_mm / 2)
        if use_matching and ca.band != (0, 0) and cb.band != (0, 0):
            ra_, rb_ = offsets[a]["raw_lines"], offsets[b]["raw_lines"]
            hint = (rb_ - ra_) if not (math.isnan(ra_) or math.isnan(rb_)) else None
            m = match_seam(images[a], ca.band, images[b], cb.band, dy_hint=hint or 0.0,
                           dy_range=None if hint is not None else None)
            # 尺碰到影像上/下緣＝沒拍完整（取像時機太早/太晚），比對失敗時提示重拍
            cut = [nm for nm, c_ in ((a, ca), (b, cb))
                   if c_.band[0] <= 2 or c_.band[1] >= images[nm].shape[0] - 2]
            if cut:
                p["ruler_cut"] = cut
            if m:
                p["ncc"] = m["ncc"]
                if m.get("ok"):
                    um = np.nanmean([ca.mm_per_px, cb.mm_per_px])
                    p["ov_img_px"] = m["ov_px"]
                    p["ov_img_mm"] = m["ov_px"] * um
                    p["pitch_img_mm"] = (ca.width - m["ov_px"]) * um
                    p["dy_img"] = m["dy"]
                    sa, sb = m.get("sharp_a", float("nan")), m.get("sharp_b", float("nan"))
                    p["sharp"] = {a: sa, b: sb}
                    # 清晰度差 10% 以上才算其中一支失焦（差一點點是正常的鏡頭差異）
                    if not (math.isnan(sa) or math.isnan(sb)) and abs(sa - sb) / max(sa, sb) >= 0.10:
                        p["blurry"] = a if sa < sb else b
                    if m.get("blur"):
                        # 細比對失敗、改用粗結構比對成功：精度較低
                        p["coarse_match"] = m["blur"]
                k = m.get("scale", float("nan"))
                if not math.isnan(k):
                    p["y_scale"] = k
                    p["y_scale_max"] = m.get("scale_max", k)
                    p["y_scale_comp"] = m.get("scale_comp", False)
                    # 兩支看到同一點的時間差（行）：用修正觸發時間後的前後落差，沒有就用影像行差
                    ca_, cb_ = offsets[a]["corr_lines"], offsets[b]["corr_lines"]
                    dl = (cb_ - ca_) if not (math.isnan(ca_) or math.isnan(cb_)) else m.get("dy", float("nan"))
                    lr_ = (line_rates or {}).get(a) or (line_rates or {}).get(b)
                    if speed_mm_s and lr_ and not math.isnan(dl) and abs(dl) >= 15:
                        p["accel"] = abs(k) * speed_mm_s * lr_ / abs(dl)
        if not math.isnan(p["ov_img_mm"]):
            p["gap_mm"], p["pitch_mm"], p["ov_src"] = -p["ov_img_mm"], p["pitch_img_mm"], "影像比對"
        elif not math.isnan(p["ov_num_mm"]):
            p["gap_mm"], p["pitch_mm"], p["ov_src"] = -p["ov_num_mm"], p["pitch_num_mm"], "刻度數字"
        pairs.append(p)
    # 沒填刻度數字的相機：用影像比對的接縫串出相對位置（以第一支有位置的相機為起點，沒有就以第一支左緣 = 0）
    pos_src = "刻度數字" if all(not math.isnan(cams[n].left_mm) for n in order) else ""
    if not pos_src:
        anchor = next((n for n in order if not math.isnan(cams[n].left_mm)), None)
        if anchor is None and order and not math.isnan(cams[order[0]].mm_per_px):
            cams[order[0]].left_mm = 0.0
            anchor = order[0]
            pos_src = f"影像比對（以 {order[0]} 左緣為 0）"
        else:
            pos_src = "影像比對（從有填數字的相機串接）"
        ok_chain = anchor is not None
        idx = order.index(anchor) if anchor else 0
        for i in range(idx, len(order) - 1):           # 往右串
            p, ca, cb = pairs[i], cams[order[i]], cams[order[i + 1]]
            if not math.isnan(cb.left_mm):
                continue
            if not math.isnan(p["ov_img_px"]) and not math.isnan(ca.left_mm):
                cb.left_mm = ca.left_mm + (ca.width - p["ov_img_px"]) * ca.mm_per_px
            else:
                ok_chain = False
        for i in range(idx - 1, -1, -1):                # 往左串
            p, ca, cb = pairs[i], cams[order[i]], cams[order[i + 1]]
            if not math.isnan(ca.left_mm):
                continue
            if not math.isnan(p["ov_img_px"]) and not math.isnan(cb.left_mm):
                ca.left_mm = cb.left_mm - (ca.width - p["ov_img_px"]) * ca.mm_per_px
            else:
                ok_chain = False
        if not ok_chain:
            pos_src += "；部分接縫比對失敗，位置不完整"

    # 6) 有絕對位置時，把「尺本身放歪」從前後落差裡扣掉
    skew = None
    pts = [(c.left_mm + c.fov_mm / 2, offsets[n]["mm"]) for n, c in cams.items()
           if not math.isnan(c.left_mm) and not math.isnan(offsets[n]["mm"])]
    if len(pts) >= 3:
        xs, ys = zip(*pts)
        b_, a_ = np.polyfit(xs, ys, 1)
        skew = dict(deg=math.degrees(math.atan(b_)))
        for n, c in cams.items():
            if not math.isnan(c.left_mm) and not math.isnan(offsets[n]["mm"]):
                offsets[n]["mm_detrend"] = offsets[n]["mm"] - (a_ + b_ * (c.left_mm + c.fov_mm / 2))
    return dict(order=order, ref=ref, cams=cams, pairs=pairs, offsets=offsets, pos_src=pos_src,
                common_edge=common, ruler_skew=skew, flip_v=flip_v, images_shape={k: v.shape for k, v in images.items()})


def result_to_dict(res):
    out = dict(res)
    out["cams"] = {k: asdict(v) for k, v in res["cams"].items()}
    for v in out["cams"].values():
        v.pop("tick_positions", None)
    return out


def overlay(img, cam: CamResult, scale=8):
    """產生標註圖：紅線 = 擬合的尺邊緣，綠點 = 邊緣量測點，黃短線 = 偵測到的刻度。"""
    small = img[::scale, ::scale]
    lo, hi = np.percentile(small, (0.5, 99.5))
    g = np.clip((small.astype(np.float32) - lo) * 255 / max(1, hi - lo), 0, 255).astype(np.uint8)
    vis = cv2.cvtColor(g, cv2.COLOR_GRAY2BGR)
    if cam.band != (0, 0):
        for y in cam.band:
            cv2.line(vis, (0, int(y / scale)), (vis.shape[1], int(y / scale)), (255, 160, 0), 1)
    ty0, ty1 = cam.tick_rows if cam.tick_rows != (0, 0) else (cam.band[0], cam.band[0] + 12 * scale)
    for x in cam.tick_positions:
        cv2.line(vis, (int(x / scale), int(ty0 / scale)), (int(x / scale), int(ty1 / scale)), (0, 220, 255), 1)
    if not math.isnan(cam.pos_x0) and cam.band != (0, 0):
        x = int(round(cam.pos_x0 / scale))
        cv2.line(vis, (x, int(cam.band[0] / scale)), (x, int(cam.band[1] / scale)), (255, 0, 255), 2)
        cv2.putText(vis, "N?", (x + 4, int(cam.band[0] / scale) + 22), cv2.FONT_HERSHEY_SIMPLEX, 0.7,
                    (255, 0, 255), 2, cv2.LINE_AA)
    for l in cam.hlines:
        p0 = (0, int(round(l["icpt"] / scale)))
        p1 = (vis.shape[1], int(round((l["icpt"] + l["slope"] * (cam.width - 1)) / scale)))
        cv2.line(vis, p0, p1, (64, 64, 255), 1)
        cv2.line(vis, p0, (vis.shape[1], p0[1]), (255, 192, 64), 1, cv2.LINE_4)
    if not math.isnan(cam.edge_slope):
        a = cam.edge_y_center - cam.edge_slope * cam.width / 2
        p0 = (0, int(round(a / scale)))
        p1 = (vis.shape[1], int(round((a + cam.edge_slope * cam.width) / scale)))
        cv2.line(vis, p0, p1, (0, 0, 255), 1)
        for x, y in cam.edge_points:
            cv2.circle(vis, (int(x / scale), int(y / scale)), 2, (0, 255, 0), -1)
    return vis
