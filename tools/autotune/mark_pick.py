#!/usr/bin/env python3
"""
mark_pick — 自動挑對位 Mark（M_AlignRoi golden）候選：系統列出前 K 個，人員只要點一個。

為什麼難：面板大部分是週期性畫素圖案，週期區裡任何一塊都會在 ±1 pitch 處出現同樣好的匹配（不唯一）；
直線邊（晶片上下邊、dummy 帶的線）沿著線方向平移也一樣好。好 Mark 必須「兩個方向都不自我相似」：
晶片角、晶片邊被 pad/標記打斷處、dummy 帶交界、對位圈、玻璃角等。

做法（一台 CCD 實測 7–9 s；cv2 4 執行緒，只有「兩張 slice 並行準備」那一段短暫到 8 核）：
  0. pitch：3 張 slice × 8 區塊 FFT（autotune_engine.estimate_pitch）分群取主群（邊緣台常混到外圍的假週期）
  1. 挑 slice：31 張都用 1/8 縮圖（讀檔時直接縮，4 路並行）算粗分 → 取前 N 張（預設 2，可 --slices 指定）
  2. 提案（1/4 縮圖），兩種來源：
     a. 自我相似度：帶通（去 σ8 低頻）後，每點 W 視窗與「自己平移 s」的局部 NCC，s = ±1/±2 pitch、斜向、±W/2、±W；
        同時算 s/2，NCC(s/2) > NCC(s) 表示 s 只是主峰山坡（大箭頭、三角）不是另一個峰 → 扣掉。U = 1 − max_s
     b. 特徵中心：帶通影像對同一組平移（再加 ±12…96 px）逐點取 |差| 的最小值 = 任何平移都解釋不了的殘差
        → 視窗平均的峰 = 角、叉、標記、pad 端點（a 的視窗極大常落在特徵旁邊，b 直接置中）
     兩者都乘 對比係數（σ1.5 去雜訊後的全解析度 sd；平坦區＋雜訊 → 0）× 對焦係數（細頻帶 σ1−σ3 能量 / sd；
     載台/滾輪那種失焦環狀反光 → 0）；整台偏暗時對比門檻依玻璃亮度等比例放寬
  3. 驗證（全解析度，真的 template matching）：先 ±W/4 斜角微調位置，再試 128/192/256 方塊，±search（預設 300）內
     TM_CCOEFF_NORMED；自峰 = 1，次峰 = 排除自身 ±4 px 後「5×5 局部極大」的最高者
     → 唯一性 = 1 − 次峰（= 最佳與次佳的差距），並記次峰偏移、±150 內的唯一性（IP 實際搜尋區）
  4. 次像素自測：依分數對前 3K 個做快速找回（半像素平移、0.5° 旋轉，與 IP 同演算法），
     誤差 ≤ 0.4 px、唯一性 ≥ 0.2、沒失焦的才算「通過」，排前面；不夠 K 個才補沒通過的（標旗）
     中間台前兩張不夠 K 個 → 在時間上限內補掃玻璃前/後緣那張、再依粗分順序
  5. 說明為什麼唯一：Mark 四個象限各量「X、Y 兩向都週期」（= 晶片 pattern）與「玻璃外黑區」
     → 晶片角 / 晶片邊 / 非週期結構 / 玻璃邊；點狀異物（殘差集中在小點）標「疑似異物」並降分

實測發現的 IP 對位限制（ip/src/align_engine.cpp，本工具只模擬、不改）：
  - rotate_template 用 BORDER_CONSTANT 0 補角：亮背景的 golden 一旋轉，四個黑角就主宰 NCC → 真的轉了 0.5°
    IP 仍常選 0°，結構偏一邊的 Mark 次像素就偏 0.5–0.7 px。改 BORDER_REPLICATE 或帶 mask 的 matchTemplate 可解。
  - 次像素是 X、Y 各自 3 點拋物線：Mark 以斜邊為主（▽ 三角）時峰是斜向的脊，半像素平移誤差可到 0.6 px。
  → 所以第 4 步用同一套演算法自測，把這兩類 Mark 擋到後面。

驗證（--verify）：同一張圖人為平移（+7.3,−12）、（−3.6,+5.45）、旋轉 0.5°＋平移、−0.3°＋平移（繞 slice 中心），
加 σ=1.5 雜訊，用與 ip/src/align_engine.cpp 相同的流程（±3°/0.5° 13 角 × TM_CCOEFF_NORMED × X/Y 拋物線
sub-pixel，搜尋區 = 原位置 ±search）找回，回報誤差（px）。

用法：
  python3 mark_pick.py <CCD 資料夾 | tif…> [-k 5] [--slices 0,15] [--pitch 25.8,18.5]
                       [--search 300] [--verify] [--preview out.png] [--json out.json]
座標：x / y = Mark 中心（slice 本地座標，GlobalPosX/Y 同系）；x0 / y0 = golden 左上角；
      panel_y = slice × 張高 + y（I8：panel 座標）。
"""
import argparse
import glob
import json
import os
import re
import sys
import time

import numpy as np
import cv2

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import autotune_engine as E  # noqa: E402  load / estimate_pitch（唯讀借用）

SIZES = (128, 192, 256)   # 候選 golden 邊長（px）
SEARCH = 300              # 驗證搜尋範圍 ±px（IP 端 Control 裁 500×500 ≈ ±150～170；300 較嚴）
INNER = 150               # 參考用的較小搜尋範圍（IP 實際 ±~150）
EXCL = 4                  # 次峰排除自身 ±px
DS = 4                    # 提案用縮小倍率
RANK_DS = 8               # 挑 slice 用縮小倍率
N_PROP = 8                # 每張 slice 送驗證的提案數（自我相似度圖）
N_SAL = 6                 # 每張 slice 另送的特徵中心提案數（殘差圖）
MIN_SEP = 600             # 最終 K 個候選彼此至少相距（px，同一張 slice 內）
LP_STD_MIN = 4.0          # golden 去雜訊後（σ=1.5 模糊）標準差下限：低於此 = 平坦區＋雜訊，雜訊「唯一」但下一片不會一樣
BP_SIGMA = 8.0            # 提案自我相似度的帶通（全解析度 px）
TIME_BUDGET = 9.5         # 一台 CCD 的時間上限（s）：不夠 K 個時補掃 slice 到此為止
THREADS = 4               # cv2 執行緒上限（DownGrab 同時跑別的分析，別吃滿 32 核）

NAME_RE = re.compile(r'Origin(\d+)\.(tif|tiff|png|bmp)$', re.I)


# ───────────────────────── 檔案 ─────────────────────────
def list_slices(srcs):
    """CCD 資料夾或檔案清單 → [(slice 序號, 路徑)]；略過 Mac 的 ._*、.CRC_BAD 等雜檔。"""
    files = []
    for s in srcs:
        files += sorted(glob.glob(os.path.join(s, '*'))) if os.path.isdir(s) else [s]
    out = []
    for f in files:
        b = os.path.basename(f)
        m = NAME_RE.search(b)
        if b.startswith('._') or not m:
            continue
        out.append((int(m.group(1)), f))
    return sorted(out)


def read_reduced(path, ds):
    flag = {2: cv2.IMREAD_REDUCED_GRAYSCALE_2, 4: cv2.IMREAD_REDUCED_GRAYSCALE_4,
            8: cv2.IMREAD_REDUCED_GRAYSCALE_8}[ds]
    im = cv2.imread(path, flag)
    if im is None:
        raise IOError(f'讀不到影像：{path}')
    return im


# ───────────────────────── 自我相似度（提案） ─────────────────────────
def _warp(a, dx, dy, mode=cv2.BORDER_REFLECT):
    """out(p) = a(p + (dx, dy))（次像素，線性內插）。"""
    M = np.float32([[1, 0, dx], [0, 1, dy]])
    return cv2.warpAffine(a, M, (a.shape[1], a.shape[0]), flags=cv2.INTER_LINEAR | cv2.WARP_INVERSE_MAP,
                          borderMode=mode)


def selfsim(g, win, shifts, eps=1.0, slope=True):
    """每點：以該點為中心的 win×win 視窗，與「平移 s 後」視窗的 NCC（= TM 在偏移 s 的值），取所有 s 的最大值。
    只看單一偏移分不出「另一個峰」和「主峰的山坡」：大塊箭頭平移 26 px 仍有 0.6，但那是山坡、TM 次峰不在那。
    → 同時算 s/2：若 NCC(s/2) > NCC(s)（還在往下掉）= 山坡，扣掉差距；週期區 NCC(s/2) 低、NCC(s) 高 → 不扣；
      直線邊沿線平移兩者一樣高 → 不扣（直線本來就不唯一）。另回局部標準差。"""
    k = (win, win)
    m = cv2.boxFilter(g, -1, k, borderType=cv2.BORDER_REFLECT)
    v = np.maximum(cv2.boxFilter(g * g, -1, k, borderType=cv2.BORDER_REFLECT) - m * m, 0) + eps
    cache = {}
    def ncc(dx, dy):
        key = (round(dx, 3), round(dy, 3))
        if key not in cache:
            gs, ms, vs = _warp(g, dx, dy), _warp(m, dx, dy), _warp(v, dx, dy)
            c = cv2.subtract(cv2.boxFilter(cv2.multiply(g, gs), -1, k, borderType=cv2.BORDER_REFLECT),
                             cv2.multiply(m, ms))
            cache[key] = cv2.divide(c, cv2.sqrt(cv2.multiply(v, vs)))
        return cache[key]
    best = np.full(g.shape, -1.0, np.float32)
    for dx, dy in shifts:
        n1 = ncc(dx, dy)
        if slope:
            n1 = cv2.subtract(n1, cv2.max(cv2.subtract(ncc(dx / 2, dy / 2), n1), 0.0))
        cv2.max(best, n1, dst=best)
    return best, np.sqrt(v)


def shift_set(px, py, W, ds, coarse=False):
    """提案用的平移集合（縮圖座標）：lattice（±1/±2 pitch、斜向）＋ 一般尺度（±W/2、±W，抓直線/其他週期）。
    coarse（1/8 縮圖挑 slice 用，lattice 已平均掉）：只留 ±1 pitch 與 ±W/2、±W。"""
    s = set()
    pxs, pys = np.atleast_1d(px), np.atleast_1d(py)
    for k in ((1,) if coarse else (1, 2)):
        for sg in (1, -1):
            s.update((sg * k * float(p) / ds, 0.0) for p in pxs)
            s.update((0.0, sg * k * float(p) / ds) for p in pys)
    for sx in (1, -1):
        for sy in (1, -1):
            if not coarse:
                s.add((sx * float(pxs[0]) / ds, sy * float(pys[0]) / ds))
    for d in (W / 2, W):
        for sg in (1, -1):
            s.add((sg * d / ds, 0.0))
            s.add((0.0, sg * d / ds))
    return sorted(s)


def _win_std(x, size, k):
    """全解析度 x → 縮圖座標每個 k 視窗的標準差（INTER_AREA 縮圖 + box = 線性 → E[x]、E[x²] 精確）。"""
    m1 = cv2.boxFilter(cv2.resize(x, size, interpolation=cv2.INTER_AREA), -1, k)
    m2 = cv2.boxFilter(cv2.resize(x * x, size, interpolation=cv2.INTER_AREA), -1, k)
    return np.sqrt(np.maximum(m2 - m1 * m1, 0))


def detail_maps(img, ds, win):
    """回 (sd, focus)，縮圖座標、每個 win×win（縮圖）視窗：
      sd    = σ=1.5 去雜訊後全解析度影像的標準差（純雜訊平坦區 ≈ 0：雜訊「唯一」但下一片不會一樣）
      focus = 細頻帶（σ1−σ3 差分）標準差 / sd —— 失焦物件邊寬十幾 px，能量全在低頻。
              實測（T550/T320 角落台）：載台/滾輪環狀反光 0.03–0.07；pad、標記、箭頭、叉、晶片角 0.15–0.5
    ds == 1（已是 1/8 縮圖、細節解析不到）改用 (σ0.5−σ1.5)/(σ1.5−σ4) 頻帶比：環 0.40–0.56、好特徵 0.73–2.5。"""
    f = img.astype(np.float32)
    size = (img.shape[1] // ds, img.shape[0] // ds)
    k = (win, win)
    if ds == 1:
        b05, b15, b4 = (cv2.GaussianBlur(f, (0, 0), s_) for s_ in (0.5, 1.5, 4.0))
        sd = _win_std(b15, size, k)
        fine, mid = _win_std(b05 - b15, size, k), _win_std(b15 - b4, size, k)
        return sd, np.clip((fine / (mid + 0.5) - 0.6) / 0.2, 0, 1)
    b1, b15, b3 = (cv2.GaussianBlur(f, (0, 0), s_) for s_ in (1.0, 1.5, 3.0))
    sd = _win_std(b15, size, k)
    fine = _win_std(b1 - b3, size, k)
    return sd, np.clip((fine / (sd + 1.0) - 0.08) / 0.06, 0, 1)


def proposal_map(g, px, py, W, ds, margin, dark_thr, sd_full=None, slope=True, cs=1.0):
    """縮圖 g → 提案分數圖 = 唯一性代理 × 對比係數 × 對焦係數（越高越可能是好 Mark）。sd_full = detail_maps() 的 (sd, focus)。"""
    g = g.astype(np.float32)
    win = max(8, int(round(W / ds)))
    # 自我相似度在帶通影像上算：大塊實心圖形（箭頭、三角）平移一個 pitch 仍高度相關，但在 TM 裡那只是主峰的山坡、
    # 不是另一個峰；去掉低頻後只剩輪廓 → 平移就對不上 → 正確判為唯一。週期 pattern 帶通後仍週期 → 照樣判不唯一。
    bp = g - cv2.GaussianBlur(g, (0, 0), BP_SIGMA / ds)
    best, sd = selfsim(bp, win, shift_set(px, py, W, ds, coarse=not slope), eps=0.05, slope=slope)
    uniq = np.clip(1.0 - best, 0, 1)
    if sd_full is not None:
        sd_full, focus = sd_full
        contrast = np.clip((sd_full - LP_STD_MIN * cs) / (8.0 * cs), 0, 1) * focus   # 去雜訊 sd：4 → 0、12 → 1（×亮度係數）；失焦 → 0
    else:
        contrast = np.minimum(1.0, sd / max(1e-3, float(np.percentile(sd, 90)) * 0.5))
    score = uniq * contrast
    dark = cv2.boxFilter((g < dark_thr).astype(np.float32), -1, (win, win))
    valid = np.zeros(g.shape, bool)
    mg = int(np.ceil(margin / ds))
    valid[mg:g.shape[0] - mg, mg:g.shape[1] - mg] = True
    valid &= dark < 0.5                                          # 一半以上是玻璃外黑區 → 不要
    return np.where(valid, score, 0).astype(np.float32)


def saliency_map(img, px, py, ds, margin, dark_thr, win=48, focus=None):
    """特徵中心提案（補 proposal_map 的不足：視窗分數極大常落在特徵旁邊、對位叉/小標記被框在邊角）。
    帶通後每點對一組平移（±1/±2 pitch、斜向、±12…96 px）取 |差| 的最小值 = 「任何平移都解釋不了」的殘差，
    再取 win 視窗平均 → 峰值 = 角、叉、標記、pad 端點等 2D 特徵的中心。週期區、直線邊（沿線平移即吻合）≈ 0。"""
    size = (img.shape[1] // ds, img.shape[0] // ds)
    g = cv2.resize(img, size, interpolation=cv2.INTER_AREA).astype(np.float32)
    b = g - cv2.GaussianBlur(g, (0, 0), BP_SIGMA / ds)
    sh = set()
    for p_ in np.atleast_1d(px):
        for k in (1, 2):
            sh.update({(k * float(p_), 0.0), (-k * float(p_), 0.0)})
    for p_ in np.atleast_1d(py):
        for k in (1, 2):
            sh.update({(0.0, k * float(p_)), (0.0, -k * float(p_))})
    p0, q0 = float(np.atleast_1d(px)[0]), float(np.atleast_1d(py)[0])
    sh.update({(p0, q0), (p0, -q0), (-p0, q0), (-p0, -q0)})
    for d in (12, 16, 24, 32, 48, 64, 96):
        sh.update({(d, 0.0), (-d, 0.0), (0.0, d), (0.0, -d)})
    f = None
    for dx, dy in sorted(sh):
        r = cv2.absdiff(b, _warp(b, dx / ds, dy / ds))
        f = r if f is None else cv2.min(f, r, dst=f)
    f = cv2.boxFilter(f, -1, (max(3, win // ds),) * 2)
    mg = int(np.ceil(margin / ds))
    v = np.zeros_like(f)
    v[mg:-mg, mg:-mg] = f[mg:-mg, mg:-mg]
    dark = cv2.boxFilter((g < dark_thr).astype(np.float32), -1, (max(3, 192 // ds),) * 2)
    v[dark >= 0.5] = 0
    if focus is not None:
        v *= focus                                               # 失焦（載台/滾輪環）不提
    return v


def peaks(score, sep, n):
    """非極大值抑制：回前 n 個 (y, x, score)。"""
    k = max(3, int(sep) | 1)
    dil = cv2.dilate(score, np.ones((k, k), np.uint8))
    ys, xs = np.nonzero((score >= dil) & (score > 0))
    order = np.argsort(-score[ys, xs])
    out = []
    for i in order:
        y, x = int(ys[i]), int(xs[i])
        if all(abs(y - a) > sep // 2 or abs(x - b) > sep // 2 for a, b, _ in out):
            out.append((y, x, float(score[y, x])))
        if len(out) >= n:
            break
    return out


# ───────────────────────── 真實 template matching 驗證 ─────────────────────────
_GRIDS = {}


def _grid(R):
    if R not in _GRIDS:
        _GRIDS[R] = np.mgrid[-R:R + 1, -R:R + 1]
    return _GRIDS[R]


def uniqueness(img, cx, cy, W, R=SEARCH, excl=EXCL):
    """golden = img 以 (cx, cy) 為中心 W×W；在 ±R 內 TM_CCOEFF_NORMED。
    回 (唯一性 = 1 − 次峰, 次峰值, 次峰偏移 (dx, dy), 自峰曲率)；搜尋區不完整回 None。"""
    x0, y0 = cx - W // 2, cy - W // 2
    if x0 - R < 0 or y0 - R < 0 or x0 + W + R > img.shape[1] or y0 + W + R > img.shape[0]:
        return None
    T = img[y0:y0 + W, x0:x0 + W]
    S = img[y0 - R:y0 + W + R, x0 - R:x0 + W + R]
    if float(T.std()) < 1.0:
        return None
    res = cv2.matchTemplate(S, T, cv2.TM_CCOEFF_NORMED)
    dil = cv2.dilate(res, np.ones((5, 5), np.uint8))
    yy, xx = _grid(R)
    cand = (res >= dil) & ((np.abs(yy) > excl) | (np.abs(xx) > excl))
    if not cand.any():
        p2, d2 = -1.0, (0, 0)
    else:
        v = np.where(cand, res, -2)
        j = int(np.argmax(v))
        p2, d2 = float(v.flat[j]), (int(xx.flat[j]), int(yy.flat[j]))
    c = res[R, R]
    curv = float(min(2 * c - res[R, R - 1] - res[R, R + 1], 2 * c - res[R - 1, R] - res[R + 1, R]))
    # 也算 ±INNER（IP 實際：Control 裁 500×500 搜尋區，扣掉 golden 後約 ±150）內的唯一性，供參考
    ri = min(R, INNER)
    sub = np.where(cand, res, -2)[R - ri:R + ri + 1, R - ri:R + ri + 1]
    p2i = float(sub.max()) if (sub > -2).any() else -1.0
    return min(1.0, 1.0 - p2), p2, d2, curv, min(1.0, 1.0 - p2i)


def _ncc(a, b):
    a = a.astype(np.float32) - a.mean()
    b = b.astype(np.float32) - b.mean()
    d = float(np.sqrt((a * a).sum() * (b * b).sum()))
    return float((a * b).sum() / d) if d > 0 else 0.0


def is_periodic(img, x0, y0, Q, px, py, dark_thr):
    """區塊 [x0, x0+Q)×[y0, y0+Q) 是否為晶片 pattern（X、Y 兩向對 ±pitch 都對得上）；回 'P' / 'D'（黑） / '-'。"""
    H, W = img.shape
    ipx, ipy = int(round(px)), int(round(py))
    if x0 < 0 or y0 < 0 or x0 + Q + ipx > W or y0 + Q + ipy > H:
        return '?'
    a = img[y0:y0 + Q + ipy, x0:x0 + Q + ipx]
    if (a[:Q, :Q] < dark_thr).mean() > 0.5:
        return 'D'
    f = a.astype(np.float32)
    f = f - cv2.GaussianBlur(f, (0, 0), 4.0)                     # 去低頻：模糊大圖形平移幾十 px 仍相關，不能算週期
    b = f[:Q, :Q]
    if b.std() < 1.5:
        return '-'
    nx = _ncc(b, f[:Q, ipx:ipx + Q])
    ny = _ncc(b, f[ipy:ipy + Q, :Q])
    return 'P' if nx > 0.6 and ny > 0.6 else '-'


def explain(img, cx, cy, W, px, py, dark_thr, d2):
    """為什麼唯一：看 Mark 四個象限（各 W/2 見方、離中心 W/4）是不是 pattern / 玻璃外，加上點狀異物檢查。"""
    Q = max(48, W // 2)
    off = W // 8
    q = {'左上': is_periodic(img, cx - off - Q, cy - off - Q, Q, px, py, dark_thr),
         '右上': is_periodic(img, cx + off, cy - off - Q, Q, px, py, dark_thr),
         '左下': is_periodic(img, cx - off - Q, cy + off, Q, px, py, dark_thr),
         '右下': is_periodic(img, cx + off, cy + off, Q, px, py, dark_thr)}
    P = [k for k, v in q.items() if v == 'P']
    D = [k for k, v in q.items() if v == 'D']
    if D:
        kind, tag = ('玻璃角' if len(D) == 1 or len(D) == 3 else '玻璃邊'), 'glass-edge'
        why = f'{"、".join(D)}是玻璃外黑區'
    elif len(P) == 1:
        kind, tag, why = '晶片角（外角）', 'chip-corner', f'只有{P[0]}是晶片 pattern'
    elif len(P) == 3:
        kind, tag = '晶片角（內角）', 'chip-corner'
        why = f'{"".join(k for k in q if k not in P)}不是 pattern、其他三象限是'
    elif len(P) == 2:
        side = {frozenset(['左上', '右上']): '下緣', frozenset(['左下', '右下']): '上緣',
                frozenset(['左上', '左下']): '右緣', frozenset(['右上', '右下']): '左緣'}.get(frozenset(P))
        kind, tag = (f'晶片{side}' if side else '晶片斜角'), 'chip-edge'
        why = f'{"、".join(P)}是 pattern（邊被非週期結構打斷才唯一）'
    elif len(P) == 4:
        kind, tag, why = '週期區內的不規則', 'in-pattern', '四象限都是 pattern —— 可能是缺陷/異物，慎用'
    else:
        kind, tag, why = '非週期結構（pad/標記/dummy 交界）', 'structure', '四象限都不是晶片 pattern'
    if d2 != (0, 0):
        why += f'；次峰在 ({d2[0]:+d}, {d2[1]:+d})'
    return kind, tag, why, q


def speck_ratio(T, px, py):
    """非週期殘差的空間分佈：殘差 = |T − T 平移 ±pitch| 的最小值（X、Y 取大）。
    回「殘差能量 80% 集中的面積比例」——很小（< 3%）= 點狀（異物/缺陷，下一片不一定有）。"""
    f = T.astype(np.float32)
    ipx, ipy = int(round(px)), int(round(py))
    def res(d, ax):
        a = np.abs(f - np.roll(f, d, ax))
        b = np.abs(f - np.roll(f, -d, ax))
        return np.minimum(a, b)
    r = np.maximum(res(ipx, 1), res(ipy, 0))
    r = cv2.GaussianBlur(r, (0, 0), 2)
    m = max(ipx, ipy) + 2
    r = r[m:-m, m:-m].ravel()
    if r.sum() <= 0:
        return 1.0
    s = np.sort(r)[::-1]
    c = np.cumsum(s)
    return float(np.searchsorted(c, 0.8 * c[-1]) + 1) / len(s)


# ───────────────────────── 主流程 ─────────────────────────
def levels(g):
    """(玻璃外黑區門檻, 對比係數 cs)。對比門檻（LP_STD_MIN 等）以正常亮度（玻璃 90 分位 ≈ 128）訂；
    整台偏暗（實測 T550 TGT_G IP06：中位數 6–9、90 分位 ≈ 17）時等比例放寬——NCC 本身與亮度無關，
    暗圖雜訊也小（shot noise）。黑區 = 低於 90 分位 15%。"""
    p90 = float(np.percentile(g, 90))
    return max(2.0, 0.15 * p90), float(np.clip(p90 / 128.0, 0.1, 1.0))


def robust_pitch(allsl, progress=print):
    """3 張 slice × 8 區塊估 pitch，每軸把樣本分群（±3%）：取樣本最多的一群；若另一群 ≈ 它的 2、3 倍
    （例：T320 Y 有 10 / 30 兩群），取倍數那群——位移整數倍週期一定對得上，反之不一定。
    回 ((px, py), (X 各群, Y 各群))；各群都會放進提案的 lattice 位移集合。"""
    n = len(allsl)
    xs, ys = [], []
    for i in sorted({n // 3, n // 2, 2 * n // 3}):
        p = E.estimate_pitch(E.load(allsl[i][1]), nblocks=8)
        if p:
            xs += [a for a, _ in p['samples']]
            ys += [b for _, b in p['samples']]
    def pick(v, default):
        if not v:
            return default, [default]
        cl = []
        for a in sorted(v):
            if cl and a <= cl[-1][0] * 1.03:
                cl[-1].append(a)
            else:
                cl.append([a])
        cl = [(float(np.median(c)), len(c)) for c in cl]
        keep = [c for c in cl if c[1] >= max(2, 0.2 * len(v))] or [max(cl, key=lambda c: c[1])]
        main = max(keep, key=lambda c: c[1])[0]
        for c, _ in keep:
            for m in (2, 3):
                if abs(c - m * main) / (m * main) < 0.03:
                    main = c
        return main, [c for c, _ in keep]
    (px, ax), (py, ay) = pick(xs, 26.0), pick(ys, 18.0)
    return (px, py), (ax, ay)


def _rank_one(args):
    idx, path, alts, W, margin = args
    g = read_reduced(path, RANK_DS).astype(np.float32)
    dark, cs = levels(g)
    win = max(8, int(round(W / RANK_DS)))
    sm = proposal_map(g, alts[0], alts[1], W, RANK_DS, margin, dark, cs=cs,
                      sd_full=detail_maps(g, 1, win), slope=False)  # 1/8 縮圖的 sd（細節已平均掉，只用來排序）
    return (float(np.percentile(sm[sm > 0], 99.9)) if (sm > 0).any() else 0.0, idx, path,
            float(np.percentile(g, 90)))


def rank_slices(slices, alts, W, margin, n, threads=THREADS):
    """1/8 縮圖粗分（讀檔時直接縮）：每張提案分數的 99.9 分位 → 取前 n 張。4 執行緒並行讀檔＋計算。"""
    from concurrent.futures import ThreadPoolExecutor
    nt = cv2.getNumThreads()
    cv2.setNumThreads(1)                                         # 外層已 threads 路並行，內層單執行緒 → 總共 ≤ threads 核
    try:
        with ThreadPoolExecutor(max(1, threads)) as ex:
            scores = list(ex.map(_rank_one, [(i, p, alts, W, margin) for i, p in slices]))
    finally:
        cv2.setNumThreads(nt)
    scores.sort(reverse=True)
    return scores[:n], scores


# 沒有可用 Mark 時給人員的三個選項（Control 檢查修正頁；文字固定，Control 可直接顯示成按鈕 / 說明）
NO_MARK_OPTIONS = ['先調亮度（光源 / 曝光）再挑', '換一段找（例如玻璃前緣或後緣那幾張）', '這台不對位（不設 Mark）']
ADVICE_REASON = {
    'dark': '整台偏暗，圖案對比不夠',
    'periodic': '畫面大多是重複的圖案，到處長得差不多，找不到不會認錯位置的地方',
    'unstable': '找到的圖案模糊或偏一邊，下一片可能對不準',
    'none': '畫面裡沒有明顯可用的圖案',
}


def advise(dark, passed, out):
    """→ (warnings[] 白話, advice[] 代碼)。advice：dark / periodic / unstable / none（機器用，欄位穩定）。"""
    warn, advice = [], []
    if dark:
        advice.append('dark')
        warn.append('整台偏暗，Mark 看不清楚 → 先調亮度（光源 / 曝光）再挑 Mark')
    if not passed:
        if out:
            n_rep = sum(c.get('uniq', 0) < UNIQ_OK for c in out)
            code = 'periodic' if n_rep * 2 >= len(out) else 'unstable'
        else:
            code = 'none'
        if code not in advice:
            advice.append(code)
        reason = '；'.join(ADVICE_REASON[c] for c in advice)
        warn.append(f'找不到夠可靠的對位 Mark（{reason}）。可以：① {NO_MARK_OPTIONS[0]}；② {NO_MARK_OPTIONS[1]}；'
                    f'③ {NO_MARK_OPTIONS[2]}')
    return warn, advice


def pick_marks(srcs, k=5, pitch=None, slices=None, n_slices=2, R=SEARCH, sizes=SIZES, progress=print):
    t0 = time.time()
    allsl = list_slices(srcs)
    if not allsl:
        raise SystemExit(f'找不到影像：{srcs}')
    W0 = sizes[len(sizes) // 2]
    margin = max(sizes) // 2 + R
    if pitch is None:
        pitch, alts = robust_pitch(allsl if len(allsl) >= 3 else allsl * 3)
        progress(f'pitch 估計 {pitch[0]:.2f} × {pitch[1]:.2f}（各群 X {[round(a, 1) for a in alts[0]]}、'
                 f'Y {[round(a, 1) for a in alts[1]]}；{time.time() - t0:.1f}s）')
    else:
        alts = ([pitch[0]], [pitch[1]])
    px, py = pitch
    if slices is not None:
        chosen = [(0.0, i, p, 0.0) for i, p in allsl if i in slices]
        ranking = chosen
    else:
        chosen, ranking = rank_slices(allsl, alts, W0, margin, n_slices)
        progress(f'挑 slice：{[c[1] for c in chosen]}（全部 {len(allsl)} 張粗分，累計 {time.time() - t0:.1f}s；'
                 f'前 6：{[(c[1], round(c[0], 3)) for c in ranking[:6]]}）')
    def prepare(item):
        """一張 slice 的提案（讀檔、縮圖、兩種提案圖）。兩張 slice 並行（各張內 cv2 自己多執行緒）。"""
        idx, path = item[1], item[2]
        img = E.load(path)
        dark, cs = levels(img[::8, ::8])
        g = cv2.resize(img, (img.shape[1] // DS, img.shape[0] // DS), interpolation=cv2.INTER_AREA)
        det = detail_maps(img, DS, max(8, int(round(W0 / DS))))
        sm = proposal_map(g, alts[0], alts[1], W0, DS, margin, dark, sd_full=det, cs=cs)
        props = peaks(sm, int(MIN_SEP / 2 / DS), N_PROP)
        sal = saliency_map(img, alts[0], alts[1], DS, margin, dark, focus=det[1])
        for yy, xx, sc in peaks(sal, int(MIN_SEP / 4 / DS), N_SAL):
            if all(abs(yy - a) > 48 // DS or abs(xx - b) > 48 // DS for a, b, _ in props):
                props.append((yy, xx, -sc))                      # 負分 = 特徵中心提案（已置中，不做位置微調）
        return idx, path, img, dark, cs, props

    def evaluate_slice(idx, path, img, dark, cs, props):
        out = []
        h_slice = img.shape[0]
        def evaluate(x, y, W, r=R):
            u = uniqueness(img, x, y, W, r)
            if u is None:
                return None
            T = img[y - W // 2:y - W // 2 + W, x - W // 2:x - W // 2 + W]
            tl = cv2.GaussianBlur(T.astype(np.float32), (0, 0), 1.5)
            lstd = float(tl.std())
            if lstd < LP_STD_MIN * cs:
                return None                                      # 平坦＋雜訊：雜訊「唯一」但下一片不會一樣
            # 唯一性 × 對比；同分偏好中間尺寸（大方塊旋轉敏感、慢；小方塊脈絡少）
            key = u[0] * min(1.0, lstd / (12.0 * cs)) - 0.01 * abs(W - W0) / 64
            return (key, W, u, T, tl, lstd, x, y)
        for yy, xx, sc in props:
            cx, cy = int(xx * DS + DS // 2), int(yy * DS + DS // 2)
            # 位置微調：自我相似度提案的中心是「視窗」分數極大 → 特徵常偏在框邊；試中心＋4 個斜角 ±W/4
            best = None
            q = W0 // 4
            for ox, oy in (((0, 0),) if sc < 0 else ((0, 0), (-q, -q), (q, -q), (-q, q), (q, q))):
                e = evaluate(cx + ox, cy + oy, W0, R // 2)         # 微調只比相對好壞 → 搜尋範圍減半（快 ~3×）
                if e is not None and (best is None or e[0] > best[0]):
                    best = e
            if best is None or best[0] < 0.05:
                continue                                         # 平坦，或微調後仍幾乎不唯一（週期區/直線）
            cx, cy = best[6], best[7]
            best = None
            for W in sizes:
                e = evaluate(cx, cy, W)
                if e is not None and (best is None or e[0] > best[0]):
                    best = e
            if best is None:
                continue
            _, W, (uq, p2, d2, curv, uqi), T, tl, lstd, _, _ = best
            gx = cv2.Sobel(T, cv2.CV_32F, 1, 0)
            gy = cv2.Sobel(T, cv2.CV_32F, 0, 1)
            grad = float(np.mean(np.sqrt(gx * gx + gy * gy)))
            tf = T.astype(np.float32)
            foc = float((cv2.GaussianBlur(tf, (0, 0), 1.0) - cv2.GaussianBlur(tf, (0, 0), 3.0)).std()) / (lstd + 1.0)
            kind, tag, why, quad = explain(img, cx, cy, W, px, py, dark, d2)
            sp = speck_ratio(T, px, py)
            flags = []
            pen = 1.0
            if sp < 0.03 and tag in ('in-pattern', 'structure'):
                flags.append('疑似異物（殘差集中在小點）')
                pen *= 0.5
            if tag == 'in-pattern':
                pen *= 0.6
            if tag == 'glass-edge':
                flags.append('玻璃邊位置隨切割公差變，不一定跟 pattern 走')
                pen *= 0.8
            if foc < 0.1:
                flags.append('失焦（細頻帶能量極低：多半是載台/滾輪等機台物件，不跟玻璃走）')
                pen *= 0.2
            if lstd < 8 * cs:
                flags.append('對比低（旋轉搜尋時 golden 黑角佔比大，次像素較不準）')
            out.append({'slice': idx, 'file': os.path.basename(path), 'x': cx, 'y': cy,
                        'x0': cx - W // 2, 'y0': cy - W // 2, 'size': W, 'panel_y': idx * h_slice + cy,
                        'uniq': round(uq, 4), 'uniq_150': round(uqi, 4), 'second_peak': round(p2, 4),
                        'second_dxdy': list(d2), 'peak_curv': round(curv, 4), 'std': round(float(T.std()), 1),
                        'lp_std': round(lstd, 1), 'grad': round(grad, 1), 'focus': round(foc, 3),
                        'speck': round(sp, 4), 'kind': kind, 'tag': tag, 'why': why, 'quadrants': quad,
                        'flags': flags, 'score': round(uq * pen * min(1.0, lstd / (12.0 * cs)), 4),
                        'proposal': round(sc, 3)})
        return out

    cands, imgs, used = [], {}, []
    def scan(batch):
        from concurrent.futures import ThreadPoolExecutor
        with ThreadPoolExecutor(2) as ex:
            prepared = list(ex.map(prepare, batch))
        for idx, path, img, dark, cs, props in prepared:
            imgs[idx] = (img, path)
            used.append(idx)
            cands.extend(evaluate_slice(idx, path, img, dark, cs, props))

    def near(c, lst):
        return any(o['slice'] == c['slice'] and abs(o['x'] - c['x']) < MIN_SEP and abs(o['y'] - c['y']) < MIN_SEP
                   for o in lst)

    def select():
        """次像素自測：IP 的 X/Y 分開拋物線擬合在斜向脊上會偏、rotate_template 黑角讓角度選錯（見檔頭）
        → 依分數對前 3K 個做快速找回（半像素平移、0.5° 旋轉 + 平移，3 角），通過的排前面。結果快取在候選上。"""
        cands.sort(key=lambda c: -c['score'])
        passed, failed, tested = [], [], 0
        for c in cands:
            if len(passed) >= k or tested >= 3 * k:
                break
            if c['uniq'] <= 0.05 or near(c, passed):
                continue
            if 'subpix_err' not in c:
                v = verify(imgs[c['slice']][0], c, R=R, cases=QUICK_CASES, ang_range=0.5)
                c['subpix_err'] = round(max(x['err'] for x in v), 3)
                if c['subpix_err'] > SUBPIX_MAX:
                    c['flags'].append(f'次像素自測誤差 {c["subpix_err"]:.2f} px（斜向脊/結構偏一邊/模糊；見檔頭說明）')
                if c['uniq'] < UNIQ_OK:
                    c['flags'].append(f'唯一性 {c["uniq"]:.2f} < {UNIQ_OK}（次峰太接近，換片/光源變化時可能跳錯位置）')
            tested += 1
            ok = c['subpix_err'] <= SUBPIX_MAX and c['uniq'] >= UNIQ_OK and c['focus'] >= 0.1
            (passed if ok else failed).append(c)
        return passed, failed, tested

    scan(chosen)
    t1 = time.time()
    passed, failed, tested = select()
    progress(f'slice {used}：提案＋TM 驗證 {len(cands)} 個、自測後通過 {len(passed)}（累計 {t1 - t0:.1f}s）')
    # 不夠 K 個且還有時間 → 補掃玻璃前緣 / 後緣那張（中間台的好 Mark 幾乎都在那裡：dummy 帶、對位叉、pad 端點），
    # 再依粗分順序；每張 ~2–3 s，總時間不超過 TIME_BUDGET
    if slices is None and len(passed) < k:
        glass = [c for c in ranking if c[3] > 0.3 * max(r[3] for r in ranking)]
        glass_by_idx = sorted(glass, key=lambda c: c[1])
        extra = [c for c in (glass_by_idx[:1] + glass_by_idx[-1:]) if c[1] not in used]
        extra += [c for c in ranking if c[1] not in used and c not in extra]
        for c in extra:
            if len(passed) >= k or time.time() - t0 > TIME_BUDGET - 2.5:
                break
            scan([c])
            passed, failed, tested = select()
            progress(f'補掃 slice {c[1]}：通過 {len(passed)}（累計 {time.time() - t0:.1f}s）')
    out = list(passed)
    for c in failed:                                              # 通過的不夠 K 個才補沒通過的（已標旗）
        if len(out) >= k:
            break
        if not near(c, out):
            out.append(c)
    for i, c in enumerate(out):
        c['rank'] = i + 1
        c['passed'] = c in passed
    warn, advice = advise(imgs and max(levels(imgs[i][0][::8, ::8])[1] for i in imgs) < 0.3, passed, out)
    return {'warnings': warn, 'advice': advice, 'options': NO_MARK_OPTIONS if not passed else [],
            'pitch': [round(px, 3), round(py, 3)], 'search': R, 'slices_used': used,
            'slice_ranking': [[c[1], round(c[0], 4)] for c in ranking], 'candidates': out,
            'n_verified': len(cands), 'n_subpix_tested': tested, 'elapsed_s': round(time.time() - t0, 2)}, imgs


# ───────────────────────── 找回驗證（模擬 ip/src/align_engine.cpp） ─────────────────────────
def rotate_template(T, ang):
    if abs(ang) < 1e-6:
        return T
    M = cv2.getRotationMatrix2D((T.shape[1] * 0.5, T.shape[0] * 0.5), ang, 1.0)
    return cv2.warpAffine(T, M, (T.shape[1], T.shape[0]), flags=cv2.INTER_LINEAR,
                          borderMode=cv2.BORDER_CONSTANT, borderValue=0)


def run_align(search, golden, rng=3.0, step=0.5):
    """= ip/src/align_engine.cpp run_align：多角度 TM_CCOEFF_NORMED + X/Y 各自 3 點拋物線；回 (中心 x, y, 分數, 角度)。"""
    best = (-2.0, 0.0, 0.0, 0.0)
    n = int(round(2 * rng / step)) + 1
    for ai in range(n):
        ang = -rng + ai * step
        res = cv2.matchTemplate(search, rotate_template(golden, ang), cv2.TM_CCOEFF_NORMED)
        _, mx, _, (bc, br) = cv2.minMaxLoc(res)
        if mx > best[0]:
            sc, sr = float(bc), float(br)
            if 0 < bc < res.shape[1] - 1:
                a, b, c = res[br, bc - 1], res[br, bc], res[br, bc + 1]
                d = a - 2 * b + c
                if abs(d) > 1e-9:
                    sc = bc - 0.5 * (c - a) / d
            if 0 < br < res.shape[0] - 1:
                a, b, c = res[br - 1, bc], res[br, bc], res[br + 1, bc]
                d = a - 2 * b + c
                if abs(d) > 1e-9:
                    sr = br - 0.5 * (c - a) / d
            best = (mx, sc, sr, ang)
    mx, sc, sr, ang = best
    return sc + golden.shape[1] * 0.5, sr + golden.shape[0] * 0.5, mx, ang


CASES = [('平移 (+7.3, −12)', 0.0, 7.3, -12.0),
         ('平移 (−3.6, +5.45)', 0.0, -3.6, 5.45),
         ('旋轉 0.5° + (+7.3, −12)', 0.5, 7.3, -12.0),
         ('旋轉 −0.3° + (−4.2, +9.7)', -0.3, -4.2, 9.7)]


QUICK_CASES = [('半像素平移 (+0.5, +0.5)', 0.0, 0.5, 0.5), ('旋轉 0.5° + (+0.25, −0.35)', 0.5, 0.25, -0.35)]
SUBPIX_MAX = 0.4          # 次像素自測誤差上限（px）；要求 < 0.5，留餘裕
UNIQ_OK = 0.2             # 唯一性（1 − 次峰）低於此不算「通過」，只在湊不滿 K 個時補位


def verify(img, c, R=SEARCH, noise=1.5, seed=0, cases=None, ang_range=3.0):
    """對整張 slice 做仿射（繞 slice 中心旋轉 + 平移），只算 Mark 附近那塊；用原位置 ±R 搜尋找回。"""
    W, x0, y0 = c['size'], c['x0'], c['y0']
    P = np.array([x0 + W * 0.5, y0 + W * 0.5, 1.0])            # golden 中心（IP 旋轉中心同此）
    golden = img[y0:y0 + W, x0:x0 + W]
    sx0, sy0, sw = x0 - R, y0 - R, W + 2 * R                    # 搜尋 ROI = 以原位置為中心
    rnd = np.random.default_rng(seed)
    out = []
    for name, ang, dx, dy in (cases or CASES):
        M = cv2.getRotationMatrix2D((img.shape[1] * 0.5, img.shape[0] * 0.5), ang, 1.0)
        M[0, 2] += dx
        M[1, 2] += dy
        Mc = M.copy()
        Mc[0, 2] -= sx0
        Mc[1, 2] -= sy0
        roi = cv2.warpAffine(img, Mc, (sw, sw), flags=cv2.INTER_LINEAR, borderMode=cv2.BORDER_REFLECT)
        if noise > 0:
            roi = np.clip(roi + rnd.normal(0, noise, roi.shape), 0, 255).astype(np.uint8)
        ex, ey = M @ P
        fx, fy, sc, fa = run_align(roi, golden, rng=ang_range)
        err = float(np.hypot(fx + sx0 - ex, fy + sy0 - ey))
        out.append({'case': name, 'err': round(err, 3), 'score': round(float(sc), 4), 'angle': fa,
                    'exp_shift': [round(ex - P[0], 2), round(ey - P[1], 2)]})
    return out


# ───────────────────────── 預覽圖 ─────────────────────────
def _font(size):
    for f in ('/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc',
              '/usr/share/fonts/truetype/arphic/uming.ttc'):
        if os.path.exists(f):
            try:
                from PIL import ImageFont
                return ImageFont.truetype(f, size)
            except Exception:
                pass
    return None


COLORS = [(255, 64, 64), (64, 200, 64), (64, 128, 255), (255, 170, 0), (200, 64, 255), (0, 200, 200)]


def preview(res, imgs, path, title='', scale=6, crop=256):
    """每張用到的 slice 縮小 scale 倍並排，畫 K 個候選框（實框 = golden、虛框 = ±search）；
    下方一排 = 各候選 1:1 放大圖（golden 外多帶一圈脈絡）。"""
    from PIL import Image, ImageDraw
    font, small = _font(22), _font(16)
    cs = res['candidates']
    used = sorted({c['slice'] for c in cs}) or sorted(imgs)[:1]
    tiles = []
    for s in used:
        im = imgs[s][0]
        t = cv2.resize(im, (im.shape[1] // scale, im.shape[0] // scale), interpolation=cv2.INTER_AREA)
        t = cv2.normalize(t, None, 0, 255, cv2.NORM_MINMAX)
        tiles.append((s, Image.fromarray(t).convert('RGB')))
    tw = sum(t.width for _, t in tiles) + 10 * (len(tiles) - 1)
    th = max(t.height for _, t in tiles)
    cell = crop + 40
    H = 40 + th + 30 + cell + 80
    canvas = Image.new('RGB', (max(tw, cell * max(1, len(cs))), H), (30, 30, 30))
    d = ImageDraw.Draw(canvas)
    d.text((8, 6), title, fill=(255, 255, 255), font=font)
    xoff = 0
    origin = {}
    for s, t in tiles:
        canvas.paste(t, (xoff, 40))
        d.text((xoff + 6, 44), f'slice {s}', fill=(255, 255, 0), font=font)
        origin[s] = xoff
        xoff += t.width + 10
    R = res['search']
    for c in cs:
        col = COLORS[(c['rank'] - 1) % len(COLORS)]
        ox, oy = origin[c['slice']], 40
        x0, y0, W = c['x0'], c['y0'], c['size']
        d.rectangle([ox + (x0 - R) / scale, oy + (y0 - R) / scale, ox + (x0 + W + R) / scale,
                     oy + (y0 + W + R) / scale], outline=col, width=1)
        d.rectangle([ox + x0 / scale, oy + y0 / scale, ox + (x0 + W) / scale, oy + (y0 + W) / scale],
                    outline=col, width=3)
        d.text((ox + (x0 + W + R) / scale + 4, oy + (y0 - R) / scale), f'#{c["rank"]}', fill=col, font=font)
        # 下方放大圖
        im = imgs[c['slice']][0]
        pad = (crop - W) // 2 if W < crop else 0
        cy0, cx0 = max(0, y0 - pad), max(0, x0 - pad)
        z = im[cy0:cy0 + max(W, crop), cx0:cx0 + max(W, crop)]
        z = cv2.normalize(z, None, 0, 255, cv2.NORM_MINMAX)
        z = cv2.resize(z, (crop, crop), interpolation=cv2.INTER_NEAREST)
        zx, zy = (c['rank'] - 1) * cell + 10, 40 + th + 30
        canvas.paste(Image.fromarray(z).convert('RGB'), (zx, zy))
        f = crop / max(W, crop)
        d.rectangle([zx + (x0 - cx0) * f, zy + (y0 - cy0) * f, zx + (x0 - cx0 + W) * f, zy + (y0 - cy0 + W) * f],
                    outline=col, width=2)
        d.text((zx, zy - 26), f'#{c["rank"]} s{c["slice"]} ({c["x"]},{c["y"]}) {W}px',
               fill=col, font=small)
        d.text((zx, zy + crop + 4), f'唯一性 {c["uniq"]:.2f}  自測 {c.get("subpix_err", 0):.2f}px  '
               + ('✓通過' if c.get('passed') else '✗未過'), fill=col, font=small)
        d.text((zx, zy + crop + 24), c['kind'][:14], fill=col, font=small)
        if c['flags']:
            d.text((zx, zy + crop + 44), c['flags'][0][:16], fill=(200, 200, 200), font=small)
    canvas.save(path)
    return path


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('src', nargs='+', help='CCD 資料夾，或一張/多張 slice tif')
    ap.add_argument('-k', type=int, default=5)
    ap.add_argument('--pitch', help='px,py（不給就估）')
    ap.add_argument('--slices', help='指定 slice 序號，例：0,15（不給就自動挑）')
    ap.add_argument('--n-slices', type=int, default=2)
    ap.add_argument('--search', type=int, default=SEARCH)
    ap.add_argument('--verify', action='store_true', help='平移/旋轉找回驗證')
    ap.add_argument('--preview', help='預覽圖輸出路徑（.png）')
    ap.add_argument('--json', help='結果 JSON 輸出路徑')
    ap.add_argument('--threads', type=int, default=THREADS)
    a = ap.parse_args()
    cv2.setNumThreads(a.threads)
    pitch = tuple(float(v) for v in a.pitch.split(',')) if a.pitch else None
    sl = [int(v) for v in a.slices.split(',')] if a.slices else None
    if sl is None and len(a.src) == 1 and os.path.isfile(a.src[0]):
        sl = [i for i, _ in list_slices(a.src)]
    res, imgs = pick_marks(a.src, k=a.k, pitch=pitch, slices=sl, n_slices=a.n_slices, R=a.search)
    print(f'pitch {res["pitch"]}，slice {res["slices_used"]}，驗證 {res["n_verified"]} 個提案，'
          f'{res["elapsed_s"]} s')
    for w in res['warnings']:
        print('⚠', w)
    for c in res['candidates']:
        print(f'#{c["rank"]} slice {c["slice"]:2d} 中心 ({c["x"]:4d},{c["y"]:4d}) {c["size"]}px  '
              f'唯一性 ±{res["search"]} {c["uniq"]:.3f} / ±{INNER} {c["uniq_150"]:.3f}'
              f'（次峰 {c["second_peak"]:.3f} @ {tuple(c["second_dxdy"])}）  '
              f'對比 {c["lp_std"]:.1f}  次像素自測 {c["subpix_err"]:.2f}px  {c["kind"]}：{c["why"]}'
              + (f'  ⚠ {"；".join(c["flags"])}' if c['flags'] else ''))
    if a.verify:
        for c in res['candidates']:
            v = verify(imgs[c['slice']][0], c, R=a.search)
            c['verify'] = v
            print(f'  #{c["rank"]} 找回誤差：' + '，'.join(f'{x["case"]} {x["err"]:.3f}px' for x in v))
    if a.preview:
        preview(res, imgs, a.preview, title=os.path.basename(os.path.normpath(a.src[0])))
        print('預覽：', a.preview)
    if a.json:
        with open(a.json, 'w') as f:
            json.dump(res, f, ensure_ascii=False, indent=1)


if __name__ == '__main__':
    main()
