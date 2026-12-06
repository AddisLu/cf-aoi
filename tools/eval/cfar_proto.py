"""雜訊自適應下限（CFAR）原型：每 64×64 區塊量雜訊 σ（中心減 ±1 週期成對平均的殘差；8 列一組取平均絕對值、再取各組中位數），
下限 = max(Fmin, k × σ)。和固定下限比較：標準答案、每張顆數、植入檢出率。全部台、全部型號同一組參數。"""
import sys, json, os, random
import cv2, numpy as np
S = sys.argv[1]
sys.path.insert(0, '/home/user/Addis/cf-aoi/tools/eval')
from rowstat_ref import prep16, table_pitch_q16, gather
from concurrent.futures import ProcessPoolExecutor
ROOT = '/home/user/Addis/test image/'
SETS = {'G': ('T550QVN10_TGT_G', S + '/pitch/G.json', S + '/ref/zones_G.json', 26),
        'PS': ('T550QVN10_TGT_PS', S + '/pitch/PS.json', S + '/cfar/zones_PS.json', 26),
        'T320': ('T320XVN04_XG_PS', S + '/pitch/T320.json', '', 41)}
CFG = [('R.10 F8', 0.10, 8, 0), ('R.08 F5', 0.08, 5, 0), ('R.10 F5', 0.10, 5, 0), ('R.10 F4', 0.10, 4, 0), ('R.10 F3', 0.10, 3, 0), ('R.12 F4', 0.12, 4, 0), ('R.10 F3 kσ5', 0.10, 3, 5), ('R.10 F4 kσ5', 0.10, 4, 5)]
H = 5000

def noise_map(s16, c, v0, v1):
    """σ（灰階 ×4096）：殘差 r = c − (v(−1p) + v(+1p)) / 2；64×64 區塊、8 列一組的平均 |r|，取 8 組中位數，÷ 0.798 → 標準差"""
    h, w = c.shape
    r = np.abs(c - ((v0 + v1) >> 1)).astype(np.float32)
    nb, nc = (h + 63) // 64, (w + 63) // 64
    out = np.zeros((nb, nc), np.float32)
    for b in range(nb):
        blk = r[b * 64:(b + 1) * 64]
        ng = (len(blk) + 7) // 8
        g = np.stack([np.add.reduceat(blk[k * 8:(k + 1) * 8].mean(axis=0), np.arange(0, w, 64)) / np.diff(np.append(np.arange(0, w, 64), w)) for k in range(ng)])
        out[b] = np.median(g, axis=0)
    return out / 0.798

INTERP = os.environ.get('RS_INTERP', 'linear')
KS = [int(v) for v in os.environ.get('RS_KS', '1,2,3').split(',')]      # 鄰點在幾個週期外（左右各一）
ONLY = os.environ.get('RS_ONLY', '')

def gather_cubic(s16, pos):
    """Catmull-Rom 三次內插（4 點）：線性內插會把銳利的小亮點 / 暗點削平（中心沒被削 → 假的亮點），三次內插保留峰值。回傳灰階 ×4096。"""
    w = s16.shape[1]
    i0 = (pos >> 16).astype(np.int64)
    a = ((pos >> 8) & 0xFF).astype(np.float64) / 256.0
    wm = (-a ** 3 + 2 * a ** 2 - a) / 2; w0 = (3 * a ** 3 - 5 * a ** 2 + 2) / 2; w1 = (-3 * a ** 3 + 4 * a ** 2 + a) / 2; w2 = (a ** 3 - a ** 2) / 2
    im = np.clip(i0 - 1, 0, w - 1); i1 = np.clip(i0 + 1, 0, w - 1); i2 = np.clip(i0 + 2, 0, w - 1)
    v = s16[:, im] * wm[None, :] + s16[:, i0] * w0[None, :] + s16[:, i1] * w1[None, :] + s16[:, i2] * w2[None, :]
    return np.rint(v * 256.0).astype(np.int32)

def analyse(sub, p, a0, a1):
    s16 = prep16(sub)
    h, w = s16.shape
    xs = np.arange(w, dtype=np.int64); xq = xs << 16; lim = (w - 2) << 16
    c = s16 * 256
    vs, ok = [], np.ones(w, bool)
    for j in range(6):
        k = KS[j >> 1]; sgn = 1 if (j & 1) else -1
        pos = xq + sgn * k * p
        bad = (pos < 0) | (pos > lim); ok &= ~bad
        vs.append((gather_cubic if INTERP == 'cubic' else gather)(s16, np.where(bad, 0, pos)))
    nm = noise_map(s16, c, vs[0], vs[1])
    st = np.sort(np.stack(vs, 0), axis=0); del vs
    lo2, hi2 = st[1], st[4]
    base = ((st[2] + st[3]) >> 1).astype(np.int64) + 8 * 4096
    sp = (hi2 - lo2).astype(np.int64) + 4096
    del st
    dd = (lo2 - c).astype(np.int64); db = (c - hi2).astype(np.int64)
    valid = ok & (xs >= max(a0, 2)) & (xs < min(a1, w - 2))
    sig = np.repeat(np.repeat(nm, 64, axis=0), 64, axis=1)[:h, :w]
    return dd, db, base, sp, valid, sig, nm

def detect(A, R, F, k, K=2.0):
    dd, db, base, sp, valid, sig, _ = A
    fl = np.maximum(F * 4096.0, k * sig) if k else F * 4096.0
    rq = int(round(R * 1024)); kq = int(round(K * 16))
    out = []
    for d, pol in ((dd, 'dark'), (db, 'bright')):
        m = ((d >= fl) & (d * 1024 >= rq * base) & (d * 16 >= kq * sp) & valid[None, :]).astype(np.uint8)
        n, _, stt, _ = cv2.connectedComponentsWithStats(m, connectivity=8)
        out += [(int(stt[i][0]), int(stt[i][1]), int(stt[i][0] + stt[i][2] - 1), int(stt[i][1] + stt[i][3] - 1)) for i in range(1, n) if stt[i][4] >= 2]
    return out

def job(a):
    ds, ccd, s, zones, ptab, nominal, inj_seed = a
    model = SETS[ds][0]
    img = cv2.imread(ROOT + '%s/%s/%s_Origin%06d.tif' % (model, ccd, ccd, s), cv2.IMREAD_UNCHANGED)
    if img is None:
        return None
    Hh, W = img.shape
    zs = zones or [[0, 0, W - 1, Hh - 1]]
    panel = any(z[3] >= Hh for z in zs)
    res = {c[0]: [] for c in CFG}; inj_all = []; sig_stat = []
    for zi, z in enumerate(zs):
        zy0, zy1 = (z[1] - s * Hh, z[3] - s * Hh) if panel else (z[1], z[3])
        x0, y0, x1, y1 = max(0, z[0]), max(0, zy0), min(W - 1, z[2]), min(Hh - 1, zy1)
        if x1 - x0 < 400 or y1 - y0 < 200:
            if x1 < x0 or y1 < y0: continue
        m = max(KS) * (nominal + 1) + 8
        nx0, nx1 = max(0, x0 - m), min(W, x1 + 1 + m)
        sub = np.ascontiguousarray(img[y0:y1 + 1, nx0:nx1])
        a0 = x0 - nx0; a1 = a0 + (x1 - x0 + 1)
        inj = []
        if inj_seed is not None and x1 - x0 > 800 and y1 - y0 > 400:
            rnd = random.Random(inj_seed * 1000 + zi)
            for i in range((y1 - y0 - 80) // 9):
                n = 2 + i % 2; pol = 1 if (i // 2) % 2 else -1; con = (0.2, 0.3)[(i // 4) % 2]
                x = rnd.randint(a0 + 200, a1 - 200); y = 40 + 9 * i
                blk = sub[y:y + n, x:x + n].astype(np.float32) * (1 + pol * con)
                sub[y:y + n, x:x + n] = blk.clip(0, 255).round().astype(np.uint8)
                inj.append((x + nx0, y + y0, n, con))
        p = table_pitch_q16(ptab['vals'], ptab['w'], nx0, nx1 - nx0) if ptab else np.full(nx1 - nx0, nominal << 16, np.int64)
        A = analyse(sub, p, a0, a1)
        sig_stat.append(float(np.median(A[6])) / 4096.0)
        for name, R, F, k in CFG:
            res[name] += [(b[0] + nx0, b[1] + y0, b[2] + nx0, b[3] + y0) for b in detect(A, R, F, k)]
        inj_all += inj
    return ds, ccd, s, res, inj_all, sig_stat

def main():
    mode = sys.argv[2]          # truth / inject
    jobs = []; truths = {}
    for ds, (model, ptf, zf, nominal) in SETS.items():
        if ONLY and ds not in ONLY.split(','): continue
        truth = json.load(open('/home/user/Addis/cf-aoi/tools/autotune/truth/%s.json' % model))['defects']
        truths[ds] = truth
        PT = json.load(open(ptf)); Z = json.load(open(zf)) if zf and os.path.exists(zf) else {}
        for ccd, s in sorted({(t['ccd'], t['slice']) for t in truth}):
            if ds == 'G' and ccd not in Z and s == 29: continue
            e = PT.get(ccd)
            pt = dict(vals=[sum(co * ((x / e['width']) ** (2 - i)) for i, co in enumerate(e['fit'])) for x in e['knots_x']], w=e['width']) if e else None
            jobs.append((ds, ccd, s, Z.get(ccd), pt, nominal, (hash((ccd, s)) & 0xfff) if mode == 'inject' else None))
    with ProcessPoolExecutor(12) as ex:
        out = [o for o in ex.map(job, jobs) if o]
    for ds in SETS:
        rows = [o for o in out if o[0] == ds]
        if not rows: continue
        truth = truths[ds]
        print('\n== %s（%d 張）；各台雜訊 σ（平滑後影像，灰階）：%s' % (SETS[ds][0], len(rows), {c: round(float(np.median([v for o in rows if o[1] == c for v in o[5]])), 2) for c in sorted({o[1] for o in rows})}))
        for name, R, F, k in CFG:
            res = {(o[1], o[2]): o[3][name] for o in rows}
            if mode == 'truth':
                hit = lambda t: any(d[0] - 4 <= t['x'] <= d[2] + 4 and d[1] - 4 <= t['y'] <= d[3] + 4 for d in res.get((t['ccd'], t['slice']), []))
                A = [t for t in truth if t['label'] and t.get('tier') == 'A' and (t['ccd'], t['slice']) in res]
                B = [t for t in truth if t['label'] and t.get('tier') == 'B' and (t['ccd'], t['slice']) in res]
                Fk = [t for t in truth if not t['label'] and (t['ccd'], t['slice']) in res]
                per = {}
                for (c, s), d in res.items(): per.setdefault(c, []).append(len(d))
                print('  %-18s 必抓 %d/%d 弱 %d/%d 已知誤判 %d/%d 每張 %6.1f  各台 %s 最多的張 %d' % (name, sum(map(hit, A)), len(A), sum(map(hit, B)), len(B), sum(map(hit, Fk)), len(Fk),
                      sum(len(d) for d in res.values()) / len(res), {c: round(float(np.mean(v)), 1) for c, v in sorted(per.items())}, max(len(d) for d in res.values())))
            else:
                st = {}
                for o in rows:
                    dets = o[3][name]
                    for x, y, n, con in o[4]:
                        h = any(b[0] - 2 <= x + n - 1 and x <= b[2] + 2 and b[1] - 2 <= y + n - 1 and y <= b[3] + 2 for b in dets)
                        t = st.setdefault((n, con), [0, 0]); t[0] += h; t[1] += 1
                tot = [sum(v[0] for v in st.values()), sum(v[1] for v in st.values())]
                print('  %-18s 植入檢出 %5.1f%%（%d 顆）｜' % (name, 100.0 * tot[0] / max(tot[1], 1), tot[1]) + '、'.join('%dx%d 對比 %.1f：%.0f%%' % (k[0], k[0], k[1], 100.0 * v[0] / v[1]) for k, v in sorted(st.items())))
main()
