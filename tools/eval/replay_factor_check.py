#!/usr/bin/env python3
"""答案庫重跑：驗證「相對靈敏度」滑桿（每顆晶片自動門檻 × 整體倍率 f）。
近似：DIV ±pitch 四鄰比值，取標記點 ±R 視窗的最小／最大比值；正式 IP 還有 8 向投票、兩段式、Blob 過濾 → 本檢查偏嚴（會多報）。
f = 1 → 自動調參原值；f < 1 → 門檻往 1 靠（更嚴、多報）；f > 1 → 更鬆。"""
import json, glob, os, sys
from concurrent.futures import ProcessPoolExecutor
import numpy as np
from PIL import Image

S = os.environ.get('AT_RUNS', os.path.expanduser('~/autotune_runs_copy'))   # 放 v10_TGT_G/IP*/result.json 的上層（spark-03 ~/autotune_runs 複製過來）
IMG = '/home/user/Addis/test image/T550QVN10_TGT_G'
TRUTH = '/home/user/Addis/cf-aoi/tools/autotune/truth/T550QVN10_TGT_G.json'
R = 6
SLICE_H = 5000

res = {}
for f in glob.glob(S + '/v10_TGT_G/IP*/result.json'):
    d = json.load(open(f)); res[d['ccd']] = d

def chip_of(d, x, gy):
    ths = d['th'] if isinstance(d['th'], list) else [d['th']]
    best = None
    for i, c in enumerate(d['chips']):
        if c['x0'] <= x < c['x1'] and c['y0'] <= gy < c['y1'] and i < len(ths) and ths[i]:
            return i, ths[i]
        # 最近的晶片（標記在框外時）
        dx = 0 if c['x0'] <= x < c['x1'] else min(abs(x - c['x0']), abs(x - c['x1']))
        dy = 0 if c['y0'] <= gy < c['y1'] else min(abs(gy - c['y0']), abs(gy - c['y1']))
        if i < len(ths) and ths[i] and (best is None or dx + dy < best[0]):
            best = (dx + dy, i, ths[i])
    return (best[1], best[2]) if best else (None, None)

def measure(item):
    ccd, sl, pts = item
    d = res[ccd]; px, py = d['pitch_int']
    im = np.asarray(Image.open('%s/%s/%s_Origin%06d.tif' % (IMG, ccd, ccd, sl))).astype(np.float32) + 1
    H, W = im.shape
    out = []
    for p in pts:
        x, y = p['x'], p['y']
        x0, x1 = max(px + 1, x - R), min(W - px - 1, x + R + 1)
        y0, y1 = max(py + 1, y - R), min(H - py - 1, y + R + 1)
        if x0 >= x1 or y0 >= y1:
            out.append((p, None, None)); continue
        c = im[y0:y1, x0:x1]
        nb = (im[y0:y1, x0 - px:x1 - px] + im[y0:y1, x0 + px:x1 + px] + im[y0 - py:y1 - py, x0:x1] + im[y0 + py:y1 + py, x0:x1]) / 4
        r = c / nb
        out.append((p, float(r.min()), float(r.max())))
    return out

def main():
    T = json.load(open(TRUTH))['defects']
    groups = {}
    for p in T:
        if p['ccd'] in res:
            groups.setdefault((p['ccd'], p['slice']), []).append(p)
    with ProcessPoolExecutor(16) as ex:
        meas = [m for part in ex.map(measure, [(k[0], k[1], v) for k, v in groups.items()]) for m in part]
    rows = []
    for p, rmin, rmax in meas:
        if rmin is None: continue
        d = res[p['ccd']]
        i, th = chip_of(d, p['x'], p['slice'] * SLICE_H + p['y'])
        if th is None: continue
        rows.append(dict(ccd=p['ccd'], label=p['label'], tier=p.get('tier', ''), pol=p.get('pol'), rmin=rmin, rmax=rmax, chip=i, td=th['dark'], tb=th['bright']))
    nt = sum(r['label'] for r in rows); nf = len(rows) - nt
    print('標記點：真缺陷 %d、誤判 %d（%d 台）' % (nt, nf, len({r['ccd'] for r in rows})))

    def near(curve, t):
        return min(curve, key=lambda e: abs(e[0] - t))[1]

    def total_det(f):
        tot = 0; ex_ = 0
        for d in res.values():
            ths = d['th'] if isinstance(d['th'], list) else [d['th']]
            cd, cb = d.get('curve_dark'), d.get('curve_bright')
            if not cd or not cb: continue
            for i, th in enumerate(ths):
                if not th: continue
                dd = 1 - (1 - th['dark']) * f; bb = 1 + (th['bright'] - 1) * f
                lo_d = min(e[0] for e in cd); hi_b = max(e[0] for e in cb)
                try:
                    n = near(cd, max(dd, lo_d))[i] + near(cb, min(bb, hi_b))[i]
                except IndexError:
                    continue
                tot += n
        return tot

    print('\n倍率 f（1=自動值，<1 更嚴）｜ 真缺陷抓到 ｜ 已知誤判仍報 ｜ 整片檢出（17 台）')
    out = []
    for f in [0.6, 0.7, 0.8, 0.9, 1.0, 1.1, 1.2, 1.35, 1.5, 1.75, 2.0]:
        tp = fp = 0
        for r in rows:
            dd = 1 - (1 - r['td']) * f; bb = 1 + (r['tb'] - 1) * f
            hit = r['rmin'] < dd or r['rmax'] > bb
            if r['label']: tp += hit
            else: fp += hit
        td = total_det(f)
        out.append(dict(f=f, tp=tp, nt=nt, fp=fp, nf=nf, total=td))
        print('  %.2f ｜ %2d / %d ｜ %2d / %d ｜ %d' % (f, tp, nt, fp, nf, td))
    miss = [r for r in rows if r['label'] and not (r['rmin'] < r['td'] or r['rmax'] > r['tb'])]
    print('\nf=1 沒抓到的真缺陷：')
    for r in miss:
        print('  %s 晶片%s tier %s 比值 %.3f/%.3f 門檻 %.3f/%.3f' % (r['ccd'], r['chip'], r['tier'], r['rmin'], r['rmax'], r['td'], r['tb']))
    fps = [r for r in rows if not r['label'] and (r['rmin'] < r['td'] or r['rmax'] > r['tb'])]
    print('f=1 仍會報的已知誤判：%d 個，分布 %s' % (len(fps), sorted({r['ccd'] for r in fps})))
    json.dump(dict(rows=rows, sweep=out), open(os.environ.get('OUT', 'replay_rel.json'), 'w'), ensure_ascii=False, indent=1)

if __name__ == '__main__':
    main()
