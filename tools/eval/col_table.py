#!/usr/bin/env python3
"""
col_table — 跑一片量出每台相機的「逐欄固定圖樣校正表」（2026-12-06）

線掃感測器每一欄的增益 / 偏移略有不同（實測增益偏差標準差約 1%、個別欄 +5–13%；偏移標準差 0.4–0.8 灰階），而且是固定的：
同一台相機不同張之間逐欄殘差相關 0.97–0.98，TGT_G 與 TGT_PS 兩個型號各自量到的表相關 0.99。
RowStat 是同列跨欄比較，所以這個偏差會變成「固定幾欄一直多報」（TGT_PS IP05 內部、低下限的小亮點）。

做法：每一欄對「同列 ±1、±2、±3 個週期共 6 個鄰點的中位數」m 做線性回歸 f = a(x) + b(x)·m
     （跨多張累加；缺陷、非圖樣、對不齊的像素不算）。校正：f' = (f − a) / b。量不到的欄 a = 0、b = 1。
輸出：<out-dir>/IPnn.colcal（文字：第一行 "CFAOI_COLCAL 1 <寬>"，接著每欄一行 "a b"）→ cfaoi_ip --col-cal-dir <out-dir>
用法：python3 col_table.py --model-dir "<影像>/T550QVN10_TGT_G" --ccds IP02,IP03 --pitch-table pitch_G.json --out-dir colcal_G
"""
import argparse
import json
import os
from concurrent.futures import ProcessPoolExecutor

import cv2
import numpy as np


def col_pitch(vals, tab_w, width):
    n = len(vals); kw = tab_w / n
    t = np.arange(width) / kw - 0.5
    b0 = np.floor(t).astype(int); f = t - b0
    f = np.where((b0 < 0) | (b0 >= n - 1), 0.0, f); b0 = np.clip(b0, 0, n - 1)
    b1 = np.minimum(n - 1, b0 + 1)
    v = np.asarray(vals, np.float64)
    return v[b0] * (1 - f) + v[b1] * f


def one(a):
    path, vals, tab_w, step = a
    img = cv2.imread(path, cv2.IMREAD_UNCHANGED)
    if img is None:
        return None
    if img.ndim == 3:
        img = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
    f = img.astype(np.float32)[::step]
    w = f.shape[1]
    p = col_pitch(vals, tab_w, w)
    xs = np.arange(w, dtype=np.float64)
    nb = []; okc = np.ones(w, bool)
    for k in (1, 2, 3):
        for sgn in (-1, 1):
            pos = xs + sgn * k * p
            bad = (pos < 0) | (pos > w - 2); okc &= ~bad
            pos = np.clip(pos, 0, w - 2); i0 = np.floor(pos).astype(int); aa = (pos - i0).astype(np.float32)
            nb.append(f[:, i0] * (1 - aa) + f[:, i0 + 1] * aa)
    st = np.sort(np.stack(nb, 0), axis=0)
    m = 0.5 * (st[2] + st[3]); spread = st[4] - st[1]
    good = (np.abs(f - m) < 0.25 * (m + 8)) & (spread < 0.15 * (m + 8)) & okc[None, :]
    g = good.astype(np.float64); mm = m.astype(np.float64); ff = f.astype(np.float64)
    return np.stack([g.sum(0), (g * mm).sum(0), (g * ff).sum(0), (g * mm * mm).sum(0), (g * mm * ff).sum(0)])


def fit(acc):
    n, sm, sf, smm, smf = acc
    var = smm - sm * sm / np.maximum(n, 1)
    okv = (n > 800) & (var > n * 25.0)                      # 樣本夠、亮度範圍夠（標準差 > 5 灰階）才回歸
    if okv.any():
        okv &= n > 0.6 * np.median(n[okv])                  # 這一欄大部分的列都是圖樣才估（晶片邊附近會隨面板歪斜進出，不估）
    b = np.where(okv, (smf - sm * sf / np.maximum(n, 1)) / np.maximum(var, 1e-6), 1.0)
    a = np.where(okv, (sf - b * sm) / np.maximum(n, 1), 0.0)
    bad = ~okv | (np.abs(b - 1) > 0.15) | (np.abs(a) > 8)   # 感測器的逐欄偏差實測在 ±13% / ±5 灰階內；超過視為量錯
    a[bad] = 0.0; b[bad] = 1.0
    return a, b, ~bad


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--model-dir', required=True)
    ap.add_argument('--ccds', required=True)
    ap.add_argument('--pitch-table', required=True, help='tools/eval/pitch_table.py 的輸出')
    ap.add_argument('--slices', default='7,9,17,19,25', help='用哪幾張量（面板中間有圖樣的張）')
    ap.add_argument('--row-step', type=int, default=3, help='每幾列取 1 列')
    ap.add_argument('--out-dir', required=True)
    a = ap.parse_args()
    PT = json.load(open(a.pitch_table))
    os.makedirs(a.out_dir, exist_ok=True)
    md = os.path.expanduser(a.model_dir)
    with ProcessPoolExecutor(6) as ex:
        for ccd in a.ccds.split(','):
            e = PT.get(ccd)
            if not e:
                print('%s：週期表裡沒有這台，略過' % ccd); continue
            W = e['width']
            vals = [sum(c * ((x / W) ** (2 - i)) for i, c in enumerate(e['fit'])) for x in e['knots_x']]
            files = [os.path.join(md, ccd, '%s_Origin%06d.tif' % (ccd, int(s))) for s in a.slices.split(',')]
            parts = [r for r in ex.map(one, [(f, vals, W, a.row_step) for f in files if os.path.exists(f)]) if r is not None]
            if not parts:
                print('%s：沒有影像，略過' % ccd); continue
            A, B, ok = fit(sum(parts))
            with open(os.path.join(a.out_dir, ccd + '.colcal'), 'w') as fo:
                fo.write('CFAOI_COLCAL 1 %d\n' % len(A))
                for x in range(len(A)):
                    fo.write('%.4f %.6f\n' % (A[x], B[x]))
            print('%s：可估的欄 %.0f%%｜增益偏差 標準差 %.2f%%（最大 %+.1f%%）｜偏移 標準差 %.2f 灰階｜%d 張' % (
                ccd, ok.mean() * 100, (B - 1).std() * 100, (B - 1)[np.argmax(np.abs(B - 1))] * 100, A.std(), len(parts)), flush=True)


if __name__ == '__main__':
    main()
