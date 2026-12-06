#!/usr/bin/env python3
"""
pitch_table — 跑一片就自動量出每台 CCD「各欄位置的 X 週期表」（2026-12-06，Addis：「不要讓人去設定，直接跑一片取圖就知道
各個地方的 Pitch，做成 table 直接套用」）

做法（不需要人給任何週期）：
  1. 基本週期：取面板中間幾張的中段，平移 6–130 px 找「不相似度最小」的最小平移量（倍數的不相似度也小，取最小的那個）
  2. 各欄位置的小數週期：影像切成 N 個欄帶，在基本週期 ± 1 px 內以 0.01 px 找 |f(x) − f(x ± 3p)| 最小的 p
  3. 多張取中位數（順便給各張之間的離散度 = 穩定度），再擬合成平滑曲線（二次式；鏡頭畸變是平滑的）
輸出 JSON：{ccd: {base, knots_x: [...], pitch: [...], fit: [a, b, c], std_px, n_slices}}
用法：python3 pitch_table.py --model-dir "<影像>/T550QVN10_TGT_G" --ccds IP02,IP03 --out pitch_TGT_G.json
"""
import argparse
import glob
import json
import os
from concurrent.futures import ProcessPoolExecutor

import cv2
import numpy as np


def base_period(f, lo=6, hi=130):
    h, w = f.shape
    c = f[h // 2 - 600:h // 2 + 600, w // 2 - 1500:w // 2 + 1500]
    d = {k: float(np.abs(c[:, :-k] - c[:, k:]).mean()) for k in range(lo, hi + 1)}
    mn = min(d.values())
    avg = sum(d.values()) / len(d)
    k = min(k for k, v in d.items() if v <= mn * 1.2)
    # 實際週期不是整數時，整數位移在「週期的整數倍剛好是整數」的地方最像（例 25.75 × 4 = 103）→ 會取到倍數。
    # 檢查 k / 2 … k / 6：那附近（±1）的不相似度明顯低於平均（有極小值）→ 用除回去的值；後面再用小數搜尋量精確週期。
    for dv in (6, 5, 4, 3, 2):
        kk = int(round(k / dv))
        if kk < lo + 1:
            continue
        near = min(d.get(kk + o, 1e18) for o in (-1, 0, 1))
        if near < 0.6 * avg:
            k = kk
            break
    return k, 1.0 - mn / (avg + 1e-9)


def band_pitch(f, base, bands, mult=3, half=1.0, step=0.01):
    h, w = f.shape
    rows = f[h // 10:h - h // 10:37]
    cands = np.arange(base - half, base + half + 1e-9, step)
    bw = w / bands
    xs = np.arange(w, dtype=np.float32)
    out = np.full(bands, np.nan, np.float32)
    for b in range(bands):
        x0, x1 = int(round(b * bw)), int(round((b + 1) * bw))
        errs = []
        for p in cands:
            sh = mult * p
            xa = xs[x0:x1]
            xb = xa + (sh if x1 + sh < w - 2 else -sh)
            i0 = np.floor(xb).astype(np.int32); a = xb - i0
            errs.append(float(np.abs(rows[:, x0:x1] - (rows[:, i0] * (1 - a) + rows[:, i0 + 1] * a)).mean()))
        errs = np.array(errs)
        j = int(np.argmin(errs))
        if errs[j] < 0.8 * errs.mean() and 0 < j < len(cands) - 1:        # 有清楚的極小值才算
            # 拋物線內插到比 step 更細
            den = errs[j - 1] - 2 * errs[j] + errs[j + 1]
            off = 0.5 * (errs[j - 1] - errs[j + 1]) / den if den > 0 else 0.0
            out[b] = cands[j] + off * step
    return out


def one(args):
    path, base, bands = args
    img = cv2.imread(path, cv2.IMREAD_UNCHANGED)
    f = cv2.GaussianBlur(img.astype(np.float32), (3, 3), 0)
    if base is None:
        return path, base_period(f), None
    return path, None, band_pitch(f, base, bands)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--model-dir', required=True)
    ap.add_argument('--ccds', required=True)
    ap.add_argument('--slices', default='6,7,8,11,12,16,17,21,22,26', help='面板中間有圖樣的張')
    ap.add_argument('--bands', type=int, default=32)
    ap.add_argument('--out', required=True)
    a = ap.parse_args()
    md = os.path.expanduser(a.model_dir)
    res = {}
    with ProcessPoolExecutor(max_workers=10) as ex:
        for ccd in a.ccds.split(','):
            files = [os.path.join(md, ccd, '%s_Origin%06d.tif' % (ccd, int(s))) for s in a.slices.split(',')]
            files = [f for f in files if os.path.exists(f)]
            if not files:
                continue
            bases = [r[1] for r in ex.map(one, [(f, None, a.bands) for f in files[:4]])]
            good = [b for b in bases if b[1] > 0.5] or bases
            base = int(np.median([b[0] for b in good]))
            tabs = np.array([r[2] for r in ex.map(one, [(f, base, a.bands) for f in files])])
            med = np.nanmedian(tabs, axis=0)
            std = np.nanstd(tabs, axis=0)
            W = cv2.imread(files[0], cv2.IMREAD_UNCHANGED).shape[1]
            kx = (np.arange(a.bands) + 0.5) * W / a.bands
            ok = ~np.isnan(med)
            fit = np.polyfit(kx[ok] / W, med[ok], 2) if ok.sum() >= 4 else [0, 0, float(np.nanmedian(med))]
            resid = med[ok] - np.polyval(fit, kx[ok] / W)
            res[ccd] = dict(base=base, width=int(W), knots_x=[round(float(v), 1) for v in kx], pitch=[None if np.isnan(v) else round(float(v), 3) for v in med],
                            fit=[float(v) for v in fit], std_px=round(float(np.nanmedian(std)), 4), fit_resid_px=round(float(np.abs(resid).max()), 4),
                            n_slices=len(files), bands_ok=int(ok.sum()))
            p = np.polyval(fit, np.array([0.0, 0.5, 1.0]))
            print('%s 基本週期 %d｜左 %.3f 中 %.3f 右 %.3f｜各張之間離散 %.4f px｜離平滑曲線最大 %.4f px｜可用欄帶 %d/%d（%d 張）' % (
                ccd, base, p[0], p[1], p[2], res[ccd]['std_px'], res[ccd]['fit_resid_px'], ok.sum(), a.bands, len(files)), flush=True)
    json.dump(res, open(a.out, 'w'), ensure_ascii=False, indent=1)


if __name__ == '__main__':
    main()
