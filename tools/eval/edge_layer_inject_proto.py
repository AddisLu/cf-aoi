"""晶片邊各層的植入檢出率（動態 ROI 原型）：暗帶 / 細紋帶 / dummy 欄 / 緊鄰的幾格 / 圖樣最外 3 個週期 / 圖樣中間。"""
import sys, json, random, os
S = sys.argv[1]
sys.path.insert(0, S + '/edge')
from edge_dyn import run, BAND
from concurrent.futures import ProcessPoolExecutor
ROOT = '/home/user/Addis/test image/'
CASES = [('T550QVN10_TGT_PS', 'IP09', 12, S + '/pitch/PS_fix.json', S + '/cfar/zones_PS_all.json', 'PS'),
         ('T550QVN10_TGT_PS', 'IP17', 5, S + '/pitch/PS_fix.json', S + '/cfar/zones_PS_all.json', 'PS'),
         ('T550QVN10_TGT_PS', 'IP17', 22, S + '/pitch/PS_fix.json', S + '/cfar/zones_PS_all.json', 'PS'),
         ('T550QVN10_TGT_G', 'IP01', 22, S + '/pitch/G.json', S + '/ref/zones_G.json', 'G'),
         ('T550QVN10_TGT_G', 'IP01', 26, S + '/pitch/G.json', S + '/ref/zones_G.json', 'G')]
# 各層相對於圖樣內緣 t1 的 x 範圍（px）
LAYERS = {'PS': {'暗帶': (-245, -128), '細紋帶': (-112, -62), 'dummy欄': (-48, -30), '緊鄰幾格': (-24, -3), '圖樣外3格': (4, 78)},
          'G': {'dummy欄': (-38, -6), '圖樣外3格': (4, 78)}}
def P(fl): return dict(r=0.10, k=2.0, floor=fl, v=True, sigma_k=0)
def load(case):
    model, c, s, ptf, zf, tag = case
    Z = json.load(open(zf)); e = json.load(open(ptf))[c]; W = e['width']
    pt = dict(vals=[sum(co * ((x / W) ** (2 - i)) for i, co in enumerate(e['fit'])) for x in e['knots_x']], w=W)
    return ROOT + '%s/%s/%s_Origin%06d.tif' % (model, c, c, s), Z[c], pt
def base(case):
    path, zs, pt = load(case)
    d, info = run(path, zs, P(8), 'dyn', pt)
    e = [i for i in info if i.get('Lall')]
    return case, (e[0] if e else None), len(d)
def job(a):
    case, e, con, fl = a
    path, zs, pt = load(case)
    tag = case[5]; ed = e['Lall']; a0, a1 = e['act']
    rnd = random.Random(hash((case[1], case[2], con)) & 0xffff); inj = []
    names = list(LAYERS[tag]) + ['圖樣中間']
    for i in range(540):
        y = 60 + 9 * i
        t0, t1 = ed[min(len(ed) - 1, y // BAND)]
        reg = names[i % len(names)]
        lo, hi = (t1 + 700, t1 + 1500) if reg == '圖樣中間' else (t1 + LAYERS[tag][reg][0], t1 + LAYERS[tag][reg][1])
        if reg != '圖樣中間':
            lo, hi = max(lo, a0 + 3), min(hi, a1 - 6)
            if hi - lo < 4: continue
        inj.append((reg, rnd.randint(lo, hi), y, 2 + (i // len(names)) % 2, 1 if (i // (2 * len(names))) % 2 else -1))
    def do(img):
        for reg, x, y, n, pol in inj:
            blk = img[y:y + n, x:x + n].astype('float32') * (1 + pol * con)
            img[y:y + n, x:x + n] = blk.clip(0, 255).round().astype('uint8')
    d, _ = run(path, zs, P(fl), 'dyn', pt, inject=do)
    st, used = {}, set()
    for reg, x, y, n, pol in inj:
        hit = False
        for i, b in enumerate(d):
            if b[0] - 2 <= x + n - 1 and x <= b[2] + 2 and b[1] - 2 <= y + n - 1 and y <= b[3] + 2:
                hit = True; used.add(i)
        t = st.setdefault((reg, n), [0, 0]); t[1] += 1; t[0] += hit
    return case[5], con, fl, st, len(d) - len(used)
if __name__ == '__main__':
    with ProcessPoolExecutor(5) as ex:
        bases = list(ex.map(base, CASES))
    for case, e, n in bases:
        print('%s s%d：%s，無植入時 %d 顆' % (case[1], case[2], ('邊（中段）%s，zone X %s' % (e['Lall'][len(e['Lall']) // 2], e['act'])) if e else '沒追到邊', n))
    jobs = [(case, e, con, fl) for case, e, n in bases if e for con in (0.3, 0.5) for fl in (8, 5)]
    with ProcessPoolExecutor(14) as ex:
        out = list(ex.map(job, jobs))
    agg = {}
    for tag, con, fl, st, extra in out:
        for (reg, n), (h, t) in st.items():
            a = agg.setdefault((tag, reg, con, fl), [0, 0]); a[0] += h; a[1] += t
        agg.setdefault((tag, '~植入以外多報', con, fl), [0, 0])[0] += extra
    for tag in ('PS', 'G'):
        regs = list(LAYERS[tag]) + ['圖樣中間', '~植入以外多報']
        print('\\n%s：各層植入檢出率（2×2 與 3×3 合計）' % ('TGT_PS（IP09、IP17 左邊）' if tag == 'PS' else 'TGT_G（IP01 左邊）'))
        for reg in regs:
            cells = []
            for con in (0.3, 0.5):
                for fl in (8, 5):
                    v = agg.get((tag, reg, con, fl))
                    if not v: cells.append('   —  '); continue
                    cells.append(('%4d 顆' % v[0]) if reg.startswith('~') else ('%5.1f%%' % (100.0 * v[0] / max(v[1], 1))))
            print('  %-10s 對比 0.3：下限 8 %s、下限 5 %s｜對比 0.5：下限 8 %s、下限 5 %s' % (reg.lstrip('~'), cells[0], cells[1], cells[2], cells[3]))
