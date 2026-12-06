#!/usr/bin/env python3
"""
rowstat_proto — 「同列、同相位鄰點的順序統計」偵測器 CPU 原型（2026-12-06；驗證方向用，之後才寫 CUDA）

成像原理：
  線掃相機同一列是同一瞬間拍的 → 同列鄰點不受蛇行（載台左右擺）、掃描速度不均（Y 週期非整數）、光源閃爍影響；
  同列相鄰 1–3 個週期的亮度落差（暗角）很小而且左右對稱 → 取中位數自然抵銷，不需要平場。
  所以每個像素只跟「同一列、左右各 1、2、3 個週期」的 6 個鄰點比（週期用小數、依欄位置校準 → 吃鏡頭畸變與 41.5 這種非整數週期）：
    暗缺陷分數 d = 第 2 小的鄰點 − 中心；亮缺陷分數 = 中心 − 第 2 大的鄰點（= 6 路裡至少 5 路成立的投票，容許 1 個鄰點本身有問題）
    相對對比 r = d / (鄰點中位數 + m0)   ← 亮度、光源、換線都不影響（統一參數）
    鄰點離散度 s = 第 2 大 − 第 2 小     ← 鄰點彼此不一致（非週期區、對不齊）時自動變大 → 不報
用法：python3 rowstat_proto.py --model-dir <影像> --truth <json> --pitch 26 [--ks 1,2,3] --out <dir>
輸出每顆候選的 (r, d, s, med, size)，再掃門檻找「抓齊全部真缺陷」時每張報幾顆。
"""
import argparse
import json
import os
import time
from concurrent.futures import ProcessPoolExecutor

import cv2
import numpy as np


def est_pitch(f, nominal, bands=16, mult=3):
    """每個欄帶的次像素週期：在 nominal ± 0.6 內找讓 |f(x) − f(x + mult·p)| 最小的 p。"""
    h, w = f.shape
    rows = f[h // 8:h - h // 8:23]
    cands = np.arange(nominal - 0.6, nominal + 0.6001, 0.02)
    bw = w // bands
    out = np.full(bands, nominal, np.float32)
    xs = np.arange(w, dtype=np.float32)
    for b in range(bands):
        x0, x1 = b * bw, min(w, (b + 1) * bw)
        best = (1e18, nominal)
        for p in cands:
            sh = mult * p
            xa = xs[x0:x1]
            xb = xa + (sh if x1 + sh < w - 2 else -sh)
            i0 = np.floor(xb).astype(np.int32); a = xb - i0
            n = rows[:, i0] * (1 - a) + rows[:, i0 + 1] * a
            e = float(np.abs(rows[:, x0:x1] - n).mean())
            if e < best[0]:
                best = (e, p)
        out[b] = best[1]
    centers = (np.arange(bands) + 0.5) * bw
    return np.interp(np.arange(w), centers, out).astype(np.float32), out


def neighbors(f, pcol, ks):
    h, w = f.shape
    xs = np.arange(w, dtype=np.float32)
    kmax = max(ks)
    outs = []
    for sgn in (-1, 1):
        for k in ks:
            xb = xs + sgn * k * pcol
            bad = (xb < 1) | (xb > w - 2)
            xb = np.where(bad, xs - sgn * (k + kmax) * pcol, xb)      # 出界 → 改用另一側更遠的同相位點
            xb = np.clip(xb, 0, w - 2)
            i0 = np.floor(xb).astype(np.int32); a = (xb - i0).astype(np.float32)
            outs.append(f[:, i0] * (1 - a) + f[:, i0 + 1] * a)
    return np.stack(outs, 0)


def detect(path, nominal, ks, r_loose=0.08, d_loose=3.0, m0=8.0):
    img = cv2.imread(path, cv2.IMREAD_UNCHANGED)
    if img.ndim == 3:
        img = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
    if os.environ.get('RS_SMOOTH') == 'plus8':                    # 模擬 CUDA 第一版：十字形 /8、結果量化回 8-bit
        k = np.array([[0, 1, 0], [1, 4, 1], [0, 1, 0]], np.float32) / 8.0
        f = np.floor(cv2.filter2D(img.astype(np.float32), -1, k, borderType=cv2.BORDER_REPLICATE) + 0.5)
    elif os.environ.get('RS_SMOOTH') == 'binom_q':                # 3×3 二項式 /16、量化回 8-bit
        f = np.floor(cv2.GaussianBlur(img.astype(np.float32), (3, 3), 0) + 0.5)
    else:
        f = cv2.GaussianBlur(img.astype(np.float32), (3, 3), 0)   # ≥2 px 缺陷的匹配濾波，同時壓 1×1 雜訊（3×3 二項式）
    pcol, pb = est_pitch(f, nominal)
    if os.environ.get('RS_ENV') == '1':
        # 亮度包絡正規化：欄平均 → 以「剛好一個週期」的小數寬度做移動平均去掉圖樣 = 亮度包絡 E(x)；
        # 再除以更平滑的包絡（16 個週期）→ 只拿掉中等尺度的亮度彎曲（暗帶、暗角轉折），整體亮度不變（雜訊不被放大）
        C = f.mean(axis=0).astype(np.float64)
        w = len(C)
        S = np.concatenate([[0.0], np.cumsum(C)])
        xs = np.arange(w, dtype=np.float64) + 0.5
        lo = np.clip(xs - pcol / 2.0, 0, w); hi = np.clip(xs + pcol / 2.0, 0, w)
        Si = lambda t: np.interp(t, np.arange(w + 1, dtype=np.float64), S)
        E = (Si(hi) - Si(lo)) / np.maximum(hi - lo, 1e-6)
        k = int(16 * nominal) | 1
        Es = cv2.blur(E.reshape(1, -1).astype(np.float32), (k, 1), borderType=cv2.BORDER_REPLICATE).ravel()
        g = np.clip(Es / np.maximum(E, 1e-3), 0.5, 2.0).astype(np.float32)
        f = f * g[None, :]
    nb = neighbors(f, pcol, ks)
    nb.sort(axis=0)
    n = nb.shape[0]
    lo2, hi2 = nb[1], nb[n - 2]
    med = 0.5 * (nb[n // 2 - 1] + nb[n // 2])
    spread = hi2 - lo2
    del nb
    out = []
    for pol, d in (('dark', lo2 - f), ('bright', f - hi2)):
        r = d / (med + m0)
        mask = ((r >= r_loose) & (d >= d_loose)).astype(np.uint8)
        cnt, lab, st, cen = cv2.connectedComponentsWithStats(mask, connectivity=8)
        for i in range(1, cnt):
            x, y, ww, hh, s = st[i]
            if s < 2:
                continue
            sel = lab[y:y + hh, x:x + ww] == i
            rr = r[y:y + hh, x:x + ww][sel]
            j = int(np.argmax(rr))
            out.append(dict(x0=int(x), y0=int(y), x1=int(x + ww - 1), y1=int(y + hh - 1), size=int(s), pol=pol,
                            r=float(rr[j]), d=float(d[y:y + hh, x:x + ww][sel][j]),
                            s=float(spread[y:y + hh, x:x + ww][sel][j]), med=float(med[y:y + hh, x:x + ww][sel][j])))
    return out, [float(v) for v in pb]


def work(args):
    path, nominal, ks = args
    t = time.time()
    dets, pb = detect(path, nominal, ks)
    return path, dets, pb, time.time() - t


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--model-dir', required=True)
    ap.add_argument('--truth', required=True)
    ap.add_argument('--pitch', type=float, required=True)
    ap.add_argument('--ks', default='1,2,3')
    ap.add_argument('--workers', type=int, default=10)
    ap.add_argument('--tol', type=int, default=4)
    ap.add_argument('--out', required=True)
    a = ap.parse_args()
    truth = json.load(open(a.truth))['defects']
    ks = [int(k) for k in a.ks.split(',')]
    keys = sorted({(t['ccd'], t['slice']) for t in truth})
    jobs = [(os.path.join(os.path.expanduser(a.model_dir), c, '%s_Origin%06d.tif' % (c, s)), a.pitch, ks) for c, s in keys]
    jobs = [j for j in jobs if os.path.exists(j[0])]
    res = {}
    t0 = time.time()
    with ProcessPoolExecutor(max_workers=a.workers) as ex:
        for path, dets, pb, dt in ex.map(work, jobs):
            b = os.path.basename(path)
            res[(b[:4], int(b[-10:-4]))] = dets
            print('%s %5d 候選  %.1fs  週期 %.2f–%.2f' % (b, len(dets), dt, min(pb), max(pb)), flush=True)
    os.makedirs(a.out, exist_ok=True)
    json.dump({'%s_%d' % k: v for k, v in res.items()}, open(os.path.join(a.out, 'cands.json'), 'w'))

    def hits(t, dets):
        return [d for d in dets if d['x0'] - a.tol <= t['x'] <= d['x1'] + a.tol and d['y0'] - a.tol <= t['y'] <= d['y1'] + a.tol]
    trues = [t for t in truth if t['label'] and (t['ccd'], t['slice']) in res]
    falses = [t for t in truth if not t['label'] and (t['ccd'], t['slice']) in res]
    print('\n真缺陷的分數（r = 相對對比、d = 灰階差、s = 鄰點離散度、d/s）：')
    for t in trues:
        h = hits(t, res[(t['ccd'], t['slice'])])
        best = max(h, key=lambda d: d['r']) if h else None
        print('  %s s%-2d (%d,%d) %s' % (t['ccd'], t['slice'], t['x'], t['y'],
              ('%s sz%d r=%.2f d=%.0f s=%.1f d/s=%.1f med=%.0f' % (best['pol'][0], best['size'], best['r'], best['d'], best['s'], best['d'] / (best['s'] + 1), best['med'])) if best else '沒有候選'))
    print('\n門檻掃描（r ≥ R 且 d ≥ K × (s + 1)）：真缺陷抓到 / 已知誤判被報 / 每張平均顆數（整張、沒有 ROI）')
    n = max(len(res), 1)
    rows = []
    for R in (0.10, 0.12, 0.14, 0.16, 0.18, 0.20, 0.24):
        for K in (0.0, 0.5, 1.0, 1.5, 2.0):
            ok = lambda d: d['r'] >= R and d['d'] >= K * (d['s'] + 1)
            tp = sum(1 for t in trues if any(ok(d) for d in hits(t, res[(t['ccd'], t['slice'])])))
            fp = sum(1 for t in falses if any(ok(d) for d in hits(t, res[(t['ccd'], t['slice'])])))
            tot = sum(sum(1 for d in v if ok(d)) for v in res.values())
            rows.append((R, K, tp, fp, tot / n))
    for R, K, tp, fp, avg in rows:
        if tp >= len(trues) - 2:
            print('  R=%.2f K=%.1f  真 %d/%d  誤判 %d/%d  每張 %.1f' % (R, K, tp, len(trues), fp, len(falses), avg))
    print('總時間 %.0f s（%d 張）' % (time.time() - t0, len(res)))


if __name__ == '__main__':
    main()
