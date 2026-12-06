"""圖樣中間植入（動態 ROI 原型 edge_dyn.run）：比較不同設定的檢出率與原圖顆數。"""
import sys, json, random, os
S = sys.argv[1]
sys.path.insert(0, S + '/edge')
from edge_dyn import run, load_colcal
from concurrent.futures import ProcessPoolExecutor
ROOT = '/home/user/Addis/test image/'
SETS = {'PS': ('T550QVN10_TGT_PS', S + '/pitch/PS_fix.json', S + '/cfar/zones_PS_all.json', S + '/cfar/colcal_PS', [('IP18', 12), ('IP12', 12), ('IP05', 12), ('IP03', 22), ('IP07', 5), ('IP15', 22)]),
        'G': ('T550QVN10_TGT_G', S + '/pitch/G.json', S + '/ref/zones_G.json', '', [('IP04', 22), ('IP02', 22), ('IP08', 22), ('IP01', 12)])}
CFG = {'f8': dict(r=0.10, k=2.0, floor=8, v=True, sigma_k=0), 'f5': dict(r=0.10, k=2.0, floor=5, v=True, sigma_k=0), 'f3': dict(r=0.10, k=2.0, floor=3, v=True, sigma_k=0)}
def job(a):
    ds, c, s, n = a
    model, ptf, zf, ccd, _ = SETS[ds]
    Z = json.load(open(zf)); e = json.load(open(ptf))[c]; W = e['width']
    pt = dict(vals=[sum(co * ((x / W) ** (2 - i)) for i, co in enumerate(e['fit'])) for x in e['knots_x']], w=W)
    cc = load_colcal(ccd + '/%s.colcal' % c) if (ccd and os.environ.get('RS_GAIN') == '2') else None
    zs = Z[c]
    big = max(zs, key=lambda z: (z[2] - z[0]) * (1 if (z[1] <= s * 5000 + 2500 <= z[3]) else 0))
    rnd = random.Random(hash((c, s)) & 0xffff); inj = []
    for i in range(520):
        nn = 2 + i % 2; pol = 1 if (i // 2) % 2 else -1; con = (0.2, 0.3)[(i // 4) % 2]
        inj.append((rnd.randint(big[0] + 400, big[2] - 400), 60 + 9 * i, nn, pol, con))
    def do(img):
        for x, y, nn, pol, con in inj:
            blk = img[y:y + nn, x:x + nn].astype('float32') * (1 + pol * con)
            img[y:y + nn, x:x + nn] = blk.clip(0, 255).round().astype('uint8')
    path = ROOT + '%s/%s/%s_Origin%06d.tif' % (model, c, c, s)
    d0, _ = run(path, zs, CFG[n], 'dyn', pt, gain=cc)
    d1, _ = run(path, zs, CFG[n], 'dyn', pt, inject=do, gain=cc)
    st = {}
    for x, y, nn, pol, con in inj:
        h = any(b[0] - 2 <= x + nn - 1 and x <= b[2] + 2 and b[1] - 2 <= y + nn - 1 and y <= b[3] + 2 for b in d1)
        t = st.setdefault((nn, con), [0, 0]); t[0] += h; t[1] += 1
    return ds, c, s, n, len(d0), st
jobs = [(ds, c, s, n) for ds in sys.argv[2].split(',') for c, s in SETS[ds][4] for n in CFG]
with ProcessPoolExecutor(14) as ex:
    out = list(ex.map(job, jobs))
for ds in sys.argv[2].split(','):
    for n in CFG:
        rows = [o for o in out if o[0] == ds and o[3] == n]
        agg = {}
        for o in rows:
            for k, v in o[5].items():
                t = agg.setdefault(k, [0, 0]); t[0] += v[0]; t[1] += v[1]
        tot = [sum(v[0] for v in agg.values()), sum(v[1] for v in agg.values())]
        print('%s %s：植入檢出 %5.1f%%｜' % (ds, n, 100.0 * tot[0] / tot[1]) + '、'.join('%dx%d 對比 %.1f：%.0f%%' % (k[0], k[0], k[1], 100.0 * v[0] / v[1]) for k, v in sorted(agg.items())) + '｜原圖顆數 ' + ' '.join('%s:%d' % (o[1], o[4]) for o in rows))
