#!/usr/bin/env python3
"""
truth_builder — 建立標準答案用的「獨立參考偵測器」＋ 對照圖（2026-12-06，Addis：「你自行建立標準答案」）

和受測的 IP 演算法無關（純 CPU numpy / OpenCV），避免球員兼裁判：
  1. pitch：每台 CCD 用中段影像的自相關量 X / Y 週期（不靠配方）
  2. 偵測：每個像素和 8 方向 × 1、2 倍 pitch 共 16 個同週期鄰居比相對差（鄰居取 ±1 列中最像的，容忍蛇行）；
     ≥ --votes 路同號且 |差| > --contrast → 候選像素；連通 ≥ 2 px（1×1 不算，Addis 規格）
  3. 每顆候選輸出：位置、大小、極性、對比、票數；裁「缺陷 ｜ 隔 1 pitch 正常格」對照小圖，拼成總覽圖給人（或模型）目視判定
用法：
  python3 truth_builder.py scan --model-dir "~/Addis/test image/T550QVN10_TGT_G" --ccds IP04 --slices 21,24 --out /tmp/tb
  python3 truth_builder.py sheets --cands /tmp/tb/candidates.json --model-dir ... --out /tmp/tb/sheets
"""
import argparse
import glob
import json
import os
import sys
from concurrent.futures import ProcessPoolExecutor

import cv2
import numpy as np

DIRS = [(0, -1), (1, -1), (1, 0), (1, 1), (0, 1), (-1, 1), (-1, 0), (-1, -1)]


def measure_pitch(img, lo=6, hi=90):
    """中段 2048×2048：平移 k 像素後的平均絕對差最小者 = 週期（倍頻差也小，取「≤ 最小值 × 1.15」中最小的 k 當基頻）。
    回傳 (px, 品質), (py, 品質)；品質 = 1 − 最小差 / 平均差（越接近 1 越週期性）。"""
    h, w = img.shape
    c = img[h // 2 - 1024:h // 2 + 1024, w // 2 - 1024:w // 2 + 1024].astype(np.float32)
    out = []
    for axis in (1, 0):
        diffs = {}
        for k in range(lo, hi + 1):
            a = c[:, :-k] if axis == 1 else c[:-k, :]
            b = c[:, k:] if axis == 1 else c[k:, :]
            diffs[k] = float(np.abs(a - b).mean())
        mn = min(diffs.values())
        avg = sum(diffs.values()) / len(diffs)
        best = min(k for k, v in diffs.items() if v <= mn * 1.15)
        out.append((best, round(1.0 - diffs[best] / (avg + 1e-9), 3)))
    return out[0], out[1]


def shifted(img, dx, dy):
    """out[y, x] = img[y+dy, x+dx]（越界補 0，之後用 valid 遮掉）；dx / dy 可為小數（線性內插，給非整數週期如 T320 的 41.5）"""
    if dx != int(dx) or dy != int(dy):
        M = np.float32([[1, 0, -dx], [0, 1, -dy]])
        return cv2.warpAffine(img, M, (img.shape[1], img.shape[0]), flags=cv2.INTER_LINEAR, borderValue=0)
    dx, dy = int(dx), int(dy)
    h, w = img.shape
    out = np.zeros_like(img)
    ys0, ys1 = max(0, -dy), min(h, h - dy)
    xs0, xs1 = max(0, -dx), min(w, w - dx)
    out[ys0:ys1, xs0:xs1] = img[ys0 + dy:ys1 + dy, xs0 + dx:xs1 + dx]
    return out


def row_normalize(f, py):
    """逐列亮度正規化（同 IP --row-norm 思路）：每列平均 ÷ 同相位鄰列（±1..3 個 py）平均的中位數 → 校正閃爍 / 曝光跳動列。"""
    rm = f.mean(axis=1)
    h = len(rm)
    ref = np.empty_like(rm)
    for y in range(h):
        ks = [y + int(round(d * py)) for d in (-3, -2, -1, 1, 2, 3) if 0 <= y + int(round(d * py)) < h]
        ref[y] = np.median(rm[ks]) if ks else rm[y]
    g = ref / np.maximum(rm, 1e-3)
    return f * g[:, None]


def detect(img, px, py, contrast, votes, min_size, rownorm=False, search_y=1):
    f = img.astype(np.float32) + 1.0
    if rownorm:
        f = row_normalize(f, py)
    h, w = f.shape
    # 分母 = 一個週期範圍的局部平均亮度（不是鄰點本身）：暗點 / 暗線附近（值接近 0）不會因為些微錯位讓比值爆掉
    den = np.maximum(cv2.blur(f, (max(3, int(round(px)) | 1), max(3, int(round(py)) | 1))), 4.0)
    pos = np.zeros((h, w), np.uint8)
    neg = np.zeros((h, w), np.uint8)
    rsum = np.zeros((h, w), np.float32)
    for k in (1, 2):
        for wx, wy in DIRS:
            best = None
            for sy in range(-search_y, search_y + 1):   # ±search_y 列搜尋（容忍蛇行）：取差異絕對值最小的鄰居
                n = shifted(f, wx * px * k, wy * py * k + sy)
                r = (f - n) / den
                if best is None:
                    best = r
                else:
                    np.copyto(best, r, where=np.abs(r) < np.abs(best))
            pos += (best > contrast)
            neg += (best < -contrast)
            rsum += best
    m = int(2 * py + 2)
    mx = int(2 * px + 1)
    valid = np.zeros((h, w), bool)
    valid[m:h - m, mx:w - mx] = True
    out = []
    for pol, cnt in (('bright', pos), ('dark', neg)):
        mask = ((cnt >= votes) & valid).astype(np.uint8)
        n, lab, st, cen = cv2.connectedComponentsWithStats(mask, connectivity=8)
        for i in range(1, n):
            x, y, ww, hh, s = st[i]
            if s < min_size:
                continue
            sel = lab[y:y + hh, x:x + ww] == i
            mr = float((rsum[y:y + hh, x:x + ww][sel] / 16.0).mean())
            out.append(dict(x=int(cen[i][0]), y=int(cen[i][1]), x0=int(x), y0=int(y), x1=int(x + ww - 1), y1=int(y + hh - 1),
                            size=int(s), pol=pol, contrast=round(mr, 3),
                            votes=int(cnt[y:y + hh, x:x + ww][sel].max())))
    return out


def scan_one(args):
    path, px, py, contrast, votes, min_size, search_y, rownorm = args
    img = cv2.imread(path, cv2.IMREAD_UNCHANGED)
    if img is None:
        return path, []
    if img.ndim == 3:
        img = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
    return path, detect(img, px, py, contrast, votes, min_size, rownorm=rownorm, search_y=search_y)


def cmd_scan(a):
    model_dir = os.path.expanduser(a.model_dir)
    ccds = a.ccds.split(',')
    res = dict(model=os.path.basename(os.path.normpath(model_dir)), params=vars(a), ccds={}, candidates=[])
    jobs = []
    for ccd in ccds:
        files = sorted(f for f in glob.glob(os.path.join(model_dir, ccd, '%s_Origin*.tif' % ccd)) if not os.path.basename(f).startswith('._'))
        if a.slices:
            keep = {int(s) for s in a.slices.split(',')}
            files = [f for f in files if int(f[-10:-4]) in keep]
        if not files:
            continue
        if a.skip_slices:
            skip = {int(x) for x in a.skip_slices.split(',')}
            files = [f for f in files if int(f[-10:-4]) not in skip]
        ref = cv2.imread(files[len(files) // 2], cv2.IMREAD_UNCHANGED)
        if a.pitch:
            px, py = (float(v) for v in a.pitch.lower().split('x')); sx = sy = -1.0
        else:
            (px, sx), (py, sy) = measure_pitch(ref)
        res['ccds'][ccd] = dict(pitch_x=px, pitch_y=py, ac_x=round(sx, 3), ac_y=round(sy, 3), slices=len(files))
        print('[pitch] %s %s × %s（品質 %.2f / %.2f）' % (ccd, px, py, sx, sy), flush=True)
        for f in files:
            jobs.append((ccd, f, px, py))
    with ProcessPoolExecutor(max_workers=a.workers) as ex:
        futs = {ex.submit(scan_one, (f, px, py, a.contrast, a.votes, a.min_size, a.search_y, a.rownorm)): (ccd, f) for ccd, f, px, py in jobs}
        for fu in futs:
            ccd, f = futs[fu]
            _, cands = fu.result()
            s = int(os.path.basename(f)[-10:-4])
            cands = [c for c in cands if c['votes'] >= a.keep_votes and abs(c['contrast']) >= a.keep_contrast]
            for c in cands:
                c.update(ccd=ccd, slice=s)
                res['candidates'].append(c)
            print('[掃描] %s slice %2d：%d 顆' % (ccd, s, len(cands)), flush=True)
    os.makedirs(a.out, exist_ok=True)
    json.dump(res, open(os.path.join(a.out, 'candidates.json'), 'w'), ensure_ascii=False, indent=1)
    print('候選共 %d 顆 → %s' % (len(res['candidates']), os.path.join(a.out, 'candidates.json')))


def crop(img, cx, cy, half):
    h, w = img.shape
    x0, y0 = max(0, cx - half), max(0, cy - half)
    x1, y1 = min(w, cx + half), min(h, cy + half)
    c = np.full((2 * half, 2 * half), 0, np.uint8)
    c[y0 - (cy - half):y0 - (cy - half) + (y1 - y0), x0 - (cx - half):x0 - (cx - half) + (x1 - x0)] = img[y0:y1, x0:x1]
    return c


def cmd_sheets(a):
    d = json.load(open(a.cands))
    model_dir = os.path.expanduser(a.model_dir)
    cands = d['candidates']
    if a.ids:
        keep = set(a.ids.split(','))
        cands = [c for c in cands if c.get('id') in keep]
    for i, c in enumerate(d['candidates']):
        c.setdefault('id', '%s_s%02d_%d_%d' % (c['ccd'], c['slice'], c['x'], c['y']))
    os.makedirs(a.out, exist_ok=True)
    cache = {}
    tiles = []
    half, z = a.half, a.zoom
    for n, c in enumerate(cands):
        key = (c['ccd'], c['slice'])
        if key not in cache:
            cache.clear()
            cache[key] = cv2.imread(os.path.join(model_dir, c['ccd'], '%s_Origin%06d.tif' % key), cv2.IMREAD_UNCHANGED)
        img = cache[key]
        px = d['ccds'][c['ccd']]['pitch_x']
        a1 = crop(img, c['x'], c['y'], half)
        a2 = crop(img, c['x'] + int(round(px * (3 if c['x'] < img.shape[1] // 2 else -3))), c['y'], half)   # 隔 3 pitch 的正常格
        lo, hi = np.percentile(np.concatenate([a1, a2]), (1, 99))
        def norm(t): return np.clip((t.astype(np.float32) - lo) * 255.0 / max(hi - lo, 1), 0, 255).astype(np.uint8)
        t = np.hstack([cv2.resize(norm(a1), None, fx=z, fy=z, interpolation=cv2.INTER_NEAREST),
                       np.full((2 * half * z, 4), 255, np.uint8),
                       cv2.resize(norm(a2), None, fx=z, fy=z, interpolation=cv2.INTER_NEAREST)])
        t = cv2.cvtColor(t, cv2.COLOR_GRAY2BGR)
        cc = half * z
        cv2.rectangle(t, (cc - z * 4, cc - z * 4), (cc + z * 4, cc + z * 4), (0, 0, 255), 1)
        lab = '#%d %s s%d (%d,%d) %s sz%d c%.2f' % (n, c['ccd'], c['slice'], c['x'], c['y'], c['pol'][0], c['size'], c['contrast'])
        bar = np.full((22, t.shape[1], 3), 255, np.uint8)
        cv2.putText(bar, lab, (3, 16), cv2.FONT_HERSHEY_SIMPLEX, 0.5, (0, 0, 0), 1, cv2.LINE_AA)
        tiles.append(np.vstack([bar, t]))
        c['sheet_index'] = n
    per = a.cols * a.rows
    for s in range(0, len(tiles), per):
        group = tiles[s:s + per]
        while len(group) < per:
            group.append(np.full_like(tiles[0], 255))
        rows = [np.hstack([np.pad(g, ((4, 4), (4, 4), (0, 0)), constant_values=200) for g in group[r * a.cols:(r + 1) * a.cols]]) for r in range(a.rows)]
        cv2.imwrite(os.path.join(a.out, 'sheet_%03d.png' % (s // per)), np.vstack(rows))
    json.dump(cands, open(os.path.join(a.out, 'index.json'), 'w'), ensure_ascii=False, indent=1)
    print('對照圖 %d 張 → %s' % ((len(tiles) + per - 1) // per, a.out))


def main():
    ap = argparse.ArgumentParser()
    sp = ap.add_subparsers(dest='cmd', required=True)
    s = sp.add_parser('scan')
    s.add_argument('--model-dir', required=True)
    s.add_argument('--ccds', required=True)
    s.add_argument('--slices', default='')
    s.add_argument('--skip-slices', default='0,14,15,29,30', help='沒有圖樣的張（玻璃頭尾、兩片中間的縫）')
    s.add_argument('--rownorm', type=int, default=0, help='1 = 逐列亮度正規化（T320 每列閃爍 22%%）')
    s.add_argument('--search-y', type=int, default=1, help='鄰點垂直搜尋 ±N 列（T320 蛇行大，要 3 以上）')
    s.add_argument('--pitch', default='', help='指定 pitch（例 26x18；不給就自動量）')
    s.add_argument('--contrast', type=float, default=0.12)
    s.add_argument('--votes', type=int, default=12)
    s.add_argument('--min-size', type=int, default=2)
    s.add_argument('--keep-votes', type=int, default=14, help='留下的候選：16 路中至少幾路同號')
    s.add_argument('--keep-contrast', type=float, default=0.15, help='留下的候選：16 路平均相對差絕對值下限（TGT_G 已確認真缺陷 0.27–0.35）')
    s.add_argument('--workers', type=int, default=24)
    s.add_argument('--out', required=True)
    t = sp.add_parser('sheets')
    t.add_argument('--cands', required=True)
    t.add_argument('--model-dir', required=True)
    t.add_argument('--out', required=True)
    t.add_argument('--ids', default='')
    t.add_argument('--half', type=int, default=24)
    t.add_argument('--zoom', type=int, default=4)
    t.add_argument('--cols', type=int, default=4)
    t.add_argument('--rows', type=int, default=4)
    a = ap.parse_args()
    cmd_scan(a) if a.cmd == 'scan' else cmd_sheets(a)


if __name__ == '__main__':
    main()
