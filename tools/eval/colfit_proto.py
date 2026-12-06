"""逐欄校正（增益 + 偏移）：每一欄對「同列 6 個鄰點的中位數」做線性回歸 f = a(x) + b(x)·m（跨多張累加、去掉離群點）。校正後 f' = (f − a) / b。"""
import sys, json
import cv2, numpy as np
from concurrent.futures import ProcessPoolExecutor
ROOT = '/home/user/Addis/test image/'
def one(a):
    path, vals, W = a
    img = cv2.imread(path, cv2.IMREAD_UNCHANGED)
    if img is None: return None
    f = img.astype(np.float32)[::3]
    w = f.shape[1]; n = len(vals); kw = W / n
    t = np.arange(w) / kw - 0.5; b0 = np.clip(np.floor(t).astype(int), 0, n - 1); fr = np.clip(t - np.floor(t), 0, 1)
    fr = np.where((np.floor(t) < 0) | (np.floor(t) >= n - 1), 0, fr); b1 = np.minimum(n - 1, b0 + 1)
    p = np.array(vals)[b0] * (1 - fr) + np.array(vals)[b1] * fr
    xs = np.arange(w, dtype=np.float64)
    nb = []; okc = np.ones(w, bool)
    for k in (1, 2, 3):
        for sgn in (-1, 1):
            pos = xs + sgn * k * p; bad = (pos < 0) | (pos > w - 2); okc &= ~bad
            pos = np.clip(pos, 0, w - 2); i0 = np.floor(pos).astype(int); aa = (pos - i0).astype(np.float32)
            nb.append(f[:, i0] * (1 - aa) + f[:, i0 + 1] * aa)
    st = np.sort(np.stack(nb, 0), axis=0)
    m = 0.5 * (st[2] + st[3]); spread = st[4] - st[1]
    good = (np.abs(f - m) < 0.25 * (m + 8)) & (spread < 0.15 * (m + 8)) & okc[None, :]      # 去掉缺陷 / 非圖樣 / 對不齊
    g = good.astype(np.float64); mm = m.astype(np.float64); ff = f.astype(np.float64)
    return np.stack([g.sum(0), (g * mm).sum(0), (g * ff).sum(0), (g * mm * mm).sum(0), (g * mm * ff).sum(0)])
def calib(model, ccd, slices, vals, W):
    with ProcessPoolExecutor(6) as ex:
        acc = sum(r for r in ex.map(one, [(ROOT + '%s/%s/%s_Origin%06d.tif' % (model, ccd, ccd, s), vals, W) for s in slices]) if r is not None)
    n, sm, sf, smm, smf = acc
    var = smm - sm * sm / np.maximum(n, 1)
    okv = (n > 800) & (var > n * 25.0)                     # 樣本夠、亮度範圍夠（標準差 > 5 灰階）才回歸
    b = np.where(okv, (smf - sm * sf / np.maximum(n, 1)) / np.maximum(var, 1e-6), 1.0)
    a = np.where(okv, (sf - b * sm) / np.maximum(n, 1), 0.0)
    bad = ~okv | (np.abs(b - 1) > 0.3) | (np.abs(a) > 20)
    a[bad] = 0.0; b[bad] = 1.0
    return a.astype(np.float32), b.astype(np.float32), float(okv.mean())
if __name__ == '__main__':
    S = sys.argv[1]
    for model, tag, ptf, cams, div in (('T550QVN10_TGT_PS', 'PS', S + '/pitch/PS_all.json', ['IP03', 'IP05', 'IP12', 'IP14', 'IP18'], {'IP14': 4}),
                                       ('T550QVN10_TGT_G', 'G', S + '/pitch/G.json', ['IP02', 'IP03', 'IP04', 'IP05', 'IP08']) + ({},)):
        PT = json.load(open(ptf))
        for c in cams:
            e = PT[c]; W = e['width']; d = div.get(c, 1)
            vals = [sum(co * ((x / W) ** (2 - i)) for i, co in enumerate(e['fit'])) / d for x in e['knots_x']]
            a, b, frac = calib(model, c, (7, 9, 17, 19, 25), vals, W)
            np.save(S + '/cfar/AB_%s_%s.npy' % (tag, c), np.stack([a, b]))
            print('%s %s：可估的欄 %.0f%%｜增益偏差 標準差 %.2f%%（最大 %+.1f%%）｜偏移 標準差 %.2f 灰階（最大 %+.1f / %+.1f）' % (tag, c, frac * 100, (b - 1).std() * 100, (b - 1)[np.argmax(np.abs(b - 1))] * 100, a.std(), a.max(), a.min()))
