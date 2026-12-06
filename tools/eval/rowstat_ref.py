#!/usr/bin/env python3
"""
rowstat_ref — RowStat CUDA kernel（ip/src/gpu/cuda_kernels.cu::kernelRowStat）的 CPU 整數參考實作（2026-12-06）

目的：沒有 GPU 的機器（DownGrab）也能逐像素重現 CUDA 的結果，含 main.cpp 的「zone 左右外擴」與 zone 邊緣處理，
      之後改 kernel 先在這裡驗（幾十秒），再派 Spark 實測。
與 CUDA 一致的部分：16-bit 3×3 二項式（×16）、Q16 週期、線性內插（小數 8 bit）、出界改另一側 4–6 週期、
      6 元排序、d ≥ floor / d·1024 ≥ R·(median + 8) / d·16 ≥ K·(spread + 1)、最外 2 欄不判、8 連通（亮暗各自）、BlobMinSize。
--edge 選邊緣處理：
  cuda   = 1e79fee：zone 邊 3 週期內、外側與內側中位數差 > floor → 改單側 1–6 週期並扣線性趨勢
  sym    = 一律左右對稱（不做單側）
  ratio  = 外側 / 內側中位數相差超過 --edge-ratio（預設 25%）才算真晶片邊，單側比較時門檻不變
用法：
  python3 rowstat_ref.py --model-dir <影像>/T550QVN10_TGT_G --truth <json> --pitch-table G.json --zones zones.json \
      --r 0.10 --floor 8 --k 2 --edge cuda --out <dir>
  zones.json：{"IP08": [[x0, y0, x1, y1], ...]}（含端點；沒有的台 = 整張）
"""
import argparse
import json
import os
import time
from concurrent.futures import ProcessPoolExecutor

import cv2
import numpy as np


def prep16(img):
    """3×3 二項式（總和 16），邊界以最近像素補 → int32（灰階 ×16）。"""
    p = cv2.copyMakeBorder(img, 1, 1, 1, 1, cv2.BORDER_REPLICATE).astype(np.int32)
    h, w = img.shape
    return (p[0:h, 0:w] + 2 * p[0:h, 1:w + 1] + p[0:h, 2:w + 2]
            + 2 * p[1:h + 1, 0:w] + 4 * p[1:h + 1, 1:w + 1] + 2 * p[1:h + 1, 2:w + 2]
            + p[2:h + 2, 0:w] + 2 * p[2:h + 2, 1:w + 1] + p[2:h + 2, 2:w + 2])


def table_pitch_q16(vals, tab_w, x0, width):
    n = len(vals)
    kw = tab_w / n
    t = (x0 + np.arange(width, dtype=np.float64)) / kw - 0.5
    b0 = np.floor(t).astype(np.int64)
    f = t - b0
    f = np.where(b0 < 0, 0.0, f); b0 = np.maximum(b0, 0)
    f = np.where(b0 >= n - 1, 0.0, f); b0 = np.minimum(b0, n - 1)
    b1 = np.minimum(n - 1, b0 + 1)
    v = np.asarray(vals, np.float64)
    return np.rint((v[b0] * (1.0 - f) + v[b1] * f) * 65536.0).astype(np.int64)


def gather(s16, pos):
    """pos：每欄的 Q16 位置（已保證在界內）→ 灰階 ×4096。"""
    i0 = (pos >> 16).astype(np.int64)
    a = ((pos >> 8) & 0xFF).astype(np.int32)
    return s16[:, i0] * (256 - a)[None, :] + s16[:, i0 + 1] * a[None, :]


def sample(s16, xq, p, lim, j):
    k = (j >> 1) + 1
    sgn = 1 if (j & 1) else -1
    pos = xq + sgn * k * p
    oob = (pos < 0) | (pos > lim)
    pos = np.where(oob, xq - sgn * (k + 3) * p, pos)
    bad = (pos < 0) | (pos > lim)
    pos = np.where(bad, 0, pos)
    return gather(s16, pos), ~bad


def at(s16, xq, p, lim, ks):
    pos = xq + ks * p
    bad = (pos < 0) | (pos > lim)
    return gather(s16, np.where(bad, 0, pos)), ~bad


def med3(a, b, c):
    return np.maximum(np.minimum(a, b), np.minimum(np.maximum(a, b), c))


def tdiv3(t, m):
    """C 的 t * m / 3（向 0 截斷）。"""
    v = t.astype(np.int64) * m
    return (np.sign(v) * (np.abs(v) // 3)).astype(np.int32)


def detect_zone(s16, p, act_x0, act_x1, R_b, R_d, K, floor, edge='cuda', edge_ratio=0.25, stats=None):
    """s16：外擴後的子圖（int32 ×16）；p：每欄週期 Q16；回傳 res（uint8：0 / 128 暗 / 255 亮），只在 act 範圍內有值。"""
    h, w = s16.shape
    xs = np.arange(w, dtype=np.int64)
    xq = xs << 16
    lim = (w - 2) << 16
    floor256 = int(floor) * 4096
    m0 = 8 * 4096
    c = s16 * 256
    vs, ok = [], np.ones(w, bool)
    for j in range(6):
        v, o = sample(s16, xq, p, lim, j)
        vs.append(v); ok &= o
    if edge != 'sym':
        e = 3 * p + 65536
        nearL = (xq - (act_x0 << 16)) < e
        nearR = ((act_x1 << 16) - xq) <= e
        one = nearL ^ nearR
        cols = np.nonzero(one & ok & (xs >= act_x0) & (xs < act_x1))[0]
        if len(cols):
            L = nearL[cols]
            sub = [v[:, cols] for v in vs]
            mo = np.where(L[None, :], med3(sub[0], sub[2], sub[4]), med3(sub[1], sub[3], sub[5]))
            mi = np.where(L[None, :], med3(sub[1], sub[3], sub[5]), med3(sub[0], sub[2], sub[4]))
            if edge == 'ratio':
                trig = np.abs(mo - mi).astype(np.int64) * 100 > int(edge_ratio * 100) * (np.maximum(mo, mi).astype(np.int64) + m0)
            else:
                trig = np.abs(mo - mi) > floor256
            ins = np.where(L, 1, -1).astype(np.int64)
            us, ok2 = [], np.ones(len(cols), bool)
            for m in range(1, 7):
                pos = xq[cols] + ins * m * p[cols]
                bad = (pos < 0) | (pos > lim)
                ok2 &= ~bad
                pos = np.where(bad, 0, pos)
                i0 = pos >> 16; a = ((pos >> 8) & 0xFF).astype(np.int32)
                us.append(s16[:, i0] * (256 - a)[None, :] + s16[:, i0 + 1] * a[None, :])
            tr = med3(us[3], us[4], us[5]) - med3(us[0], us[1], us[2])
            use = trig & ok2[None, :]
            if stats is not None:
                stats['edge_cols'] = stats.get('edge_cols', 0) + len(cols)
                stats['edge_px'] = stats.get('edge_px', 0) + int(use.sum())
                stats['edge_px_all'] = stats.get('edge_px_all', 0) + use.size
            for j in range(6):
                vs[j][:, cols] = np.where(use, us[j] - tdiv3(tr, j + 1), sub[j])
    st = np.sort(np.stack(vs, 0), axis=0)
    del vs
    lo2, hi2 = st[1], st[4]
    base = ((st[2] + st[3]) >> 1).astype(np.int64) + m0
    sp = (hi2 - lo2).astype(np.int64) + 4096
    del st
    dd = (lo2 - c).astype(np.int64); db = (c - hi2).astype(np.int64)
    rb, rd, kq = int(round(R_b * 1024)), int(round(R_d * 1024)), int(round(K * 16))
    dark = (dd >= floor256) & (dd * 1024 >= rd * base) & (dd * 16 >= kq * sp)
    bright = (db >= floor256) & (db * 1024 >= rb * base) & (db * 16 >= kq * sp) & ~dark
    valid = ok & (xs >= act_x0) & (xs < act_x1) & (xs >= 2) & (xs < w - 2)
    res = np.zeros((h, w), np.uint8)
    res[dark & valid[None, :]] = 128
    res[bright & valid[None, :]] = 255
    return res


def blobs(res, min_size, ox, oy):
    out = []
    for val, pol in ((128, 'dark'), (255, 'bright')):
        m = (res == val).astype(np.uint8)
        if not m.any():
            continue
        n, _, st, _ = cv2.connectedComponentsWithStats(m, connectivity=8)
        for i in range(1, n):
            x, y, ww, hh, s = st[i]
            if s >= min_size:
                out.append([int(ox + x), int(oy + y), int(ox + x + ww - 1), int(oy + y + hh - 1), int(s), pol])
    return out


def run_image(args):
    path, zones, ptab, nominal, P = args
    t0 = time.time()
    img = cv2.imread(path, cv2.IMREAD_UNCHANGED)
    if img.ndim == 3:
        img = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
    H, W = img.shape
    dets, stats = [], {}
    sl = int(os.path.basename(path)[-10:-4])
    panel = bool(zones) and any(z[3] >= H for z in zones)      # 配方 Y 是整片拼接座標 → 換成本張
    for z in (zones or [[0, 0, W - 1, H - 1]]):
        zy0, zy1 = (z[1] - sl * H, z[3] - sl * H) if panel else (z[1], z[3])
        x0, y0, x1, y1 = max(0, z[0]), max(0, zy0), min(W - 1, z[2]), min(H - 1, zy1)
        if x1 < x0 or y1 < y0:
            continue
        m = 3 * (nominal + 1) + 8
        nx0, nx1 = max(0, x0 - m), min(W, x1 + 1 + m)
        sub = img[y0:y1 + 1, nx0:nx1]
        s16 = prep16(sub)                      # 與 CUDA 相同：平滑只看子圖（上下邊界以子圖的列補）
        if ptab:
            p = table_pitch_q16(ptab['vals'], ptab['w'], nx0, nx1 - nx0)
        else:
            p = np.full(nx1 - nx0, int(round(nominal * 65536)), np.int64)
        res = detect_zone(s16, p, x0 - nx0, x0 - nx0 + (x1 - x0 + 1), P['rb'], P['rd'], P['k'], P['floor'],
                          P['edge'], P['edge_ratio'], stats)
        dets += blobs(res, P['min_size'], nx0, y0)
    return path, dets, stats, time.time() - t0


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--model-dir', required=True)
    ap.add_argument('--truth', required=True)
    ap.add_argument('--pitch-table', default='')
    ap.add_argument('--pitch', type=float, default=26)
    ap.add_argument('--zones', default='')
    ap.add_argument('--ccds', default='')
    ap.add_argument('--r', type=float, default=0.10)
    ap.add_argument('--floor', type=int, default=8)
    ap.add_argument('--k', type=float, default=2.0)
    ap.add_argument('--min-size', type=int, default=2)
    ap.add_argument('--edge', default='cuda')
    ap.add_argument('--edge-ratio', type=float, default=0.25)
    ap.add_argument('--workers', type=int, default=8)
    ap.add_argument('--tol', type=int, default=4)
    ap.add_argument('--out', required=True)
    a = ap.parse_args()
    truth = json.load(open(a.truth))['defects']
    zones = json.load(open(a.zones)) if a.zones else {}
    ptabs = json.load(open(a.pitch_table)) if a.pitch_table else {}
    only = set(a.ccds.split(',')) if a.ccds else None
    keys = sorted({(t['ccd'], t['slice']) for t in truth if not only or t['ccd'] in only})
    P = dict(rb=a.r, rd=a.r, k=a.k, floor=a.floor, min_size=a.min_size, edge=a.edge, edge_ratio=a.edge_ratio)
    jobs = []
    for c, s in keys:
        f = os.path.join(os.path.expanduser(a.model_dir), c, '%s_Origin%06d.tif' % (c, s))
        if not os.path.exists(f):
            continue
        e = ptabs.get(c)
        pt = None
        if e:
            Wt = e['width']
            pt = dict(vals=[sum(co * ((x / Wt) ** (2 - i)) for i, co in enumerate(e['fit'])) for x in e['knots_x']], w=Wt)
        jobs.append((f, zones.get(c), pt, int(round(a.pitch)), P))
    res = {}
    with ProcessPoolExecutor(max_workers=a.workers) as ex:
        for path, dets, stats, dt in ex.map(run_image, jobs):
            b = os.path.basename(path)
            res[(b[:4], int(b[-10:-4]))] = dets
            print('%s %5d 顆  %.1fs  %s' % (b, len(dets), dt, stats or ''), flush=True)
    os.makedirs(a.out, exist_ok=True)
    json.dump({'%s_%d' % k: v for k, v in res.items()}, open(os.path.join(a.out, 'dets.json'), 'w'))

    def hit(t):
        return any(d[0] - a.tol <= t['x'] <= d[2] + a.tol and d[1] - a.tol <= t['y'] <= d[3] + a.tol for d in res.get((t['ccd'], t['slice']), []))
    A = [t for t in truth if t['label'] and t.get('tier') == 'A' and (t['ccd'], t['slice']) in res]
    B = [t for t in truth if t['label'] and t.get('tier') == 'B' and (t['ccd'], t['slice']) in res]
    F = [t for t in truth if not t['label'] and (t['ccd'], t['slice']) in res]
    per = {}
    for (c, s), v in res.items():
        per.setdefault(c, []).append((s, len(v)))
    print('\nR=%.2f 下限 %d K=%.1f edge=%s：必抓 %d/%d｜弱 %d/%d｜已知誤判 %d/%d｜每張 %.1f' % (
        a.r, a.floor, a.k, a.edge, sum(hit(t) for t in A), len(A), sum(hit(t) for t in B), len(B), sum(hit(t) for t in F), len(F),
        sum(len(v) for v in res.values()) / max(len(res), 1)))
    for t in A:
        if not hit(t):
            print('  漏：%s s%d (%d,%d)' % (t['ccd'], t['slice'], t['x'], t['y']))
    for c in sorted(per):
        print('  %s：%s' % (c, ' '.join('s%d=%d' % sv for sv in sorted(per[c]))))


if __name__ == '__main__':
    main()
