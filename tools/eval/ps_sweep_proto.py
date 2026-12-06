import sys, json, collections, os
S = sys.argv[1]
sys.path.insert(0, S + '/edge')
from edge_dyn import run
from concurrent.futures import ProcessPoolExecutor
M = '/home/user/Addis/test image/T550QVN10_TGT_PS/'
Z = json.load(open(S + '/cfar/zones_PS_all.json'))
PT = json.load(open(S + '/pitch/PS_fix.json'))
DIV = {}                         # pitch_table 的基本週期取到 4 倍 / 2 倍（整數位移剛好對上）→ 換回一個週期
def pt(c):
    e = PT[c]; W = e['width']; d = DIV.get(c, 1)
    fit = [sum(co * ((x / W) ** (2 - i)) for i, co in enumerate(e['fit'])) / d for x in e['knots_x']]
    if os.environ.get('RS_PT') == 'meas':                    # 直接用各欄帶量到的值（量不到的才用擬合）
        return dict(vals=[(m / d if m is not None else f) for m, f in zip(e['pitch'], fit)], w=W)
    return dict(vals=fit, w=W)
CFG = {'f8': dict(r=0.10, k=float(os.environ.get('RS_K', '2.0')), floor=8, v=True, sigma_k=0), 'f5': dict(r=0.10, k=float(os.environ.get('RS_K', '2.0')), floor=5, v=True, sigma_k=0),
       'f3': dict(r=0.10, k=float(os.environ.get('RS_K', '2.0')), floor=3, v=True, sigma_k=0), 'f3s5': dict(r=0.10, k=2.0, floor=3, v=True, sigma_k=5.0)}
cams = sys.argv[2].split(',') if len(sys.argv) > 2 else sorted(Z)
names = sys.argv[3].split(',') if len(sys.argv) > 3 else list(CFG)
import os, numpy as np
GAIN = os.environ.get('RS_GAIN', '0')
def job(a):
    c, s, n = a
    from edge_dyn import load_colcal
    g = np.load(S + '/cfar/G_PS_%s.npy' % c) if GAIN == '1' else (load_colcal(S + '/cfar/colcal_PS/%s.colcal' % c) if GAIN == '2' else None)
    d, info = run(M + '%s/%s_Origin%06d.tif' % (c, c, s), Z[c], CFG[n], 'dyn', pt(c), gain=g)
    edges = ['%s%s' % ('L' if i.get('Lall') else 'R', (i.get('Lall') or i.get('Rall'))[len(i.get('Lall') or i.get('Rall')) // 2]) for i in info if i.get('Lall') or i.get('Rall')]
    return c, s, n, len(d), sorted(collections.Counter(b[0] // 50 * 50 for b in d).items(), key=lambda t: -t[1])[:4], edges
SL = [int(v) for v in os.environ.get('RS_SLICES', '5,12,22').split(',')]
jobs = [(c, s, n) for c in cams for s in SL for n in names]
with ProcessPoolExecutor(14) as ex:
    out = list(ex.map(job, jobs))
r = {(c, s, n): (k, h, e) for c, s, n, k, h, e in out}
for c in cams:
    print('%s：' % c + '｜'.join('s%d ' % s + ' / '.join('%s %d' % (n, r[(c, s, n)][0]) for n in names) for s in SL))
    for s in SL:
        for n in names:
            k, h, e = r[(c, s, n)]
            if k > 30 and os.environ.get('RS_DETAIL'):
                print('     s%d %s 最多的 x：%s；追到的邊 %s' % (s, n, h, e))
