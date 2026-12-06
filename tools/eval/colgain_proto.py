"""逐欄固定圖樣校正（跑一片量一次）：G(x) = 對所有列、幾張影像取中位數的 f(x, y) / 同列 6 個鄰點（±1、±2、±3 週期）的中位數。
感測器固定 → 存成表，偵測前每欄除以 G。"""
import sys, json, os
import cv2, numpy as np
from concurrent.futures import ProcessPoolExecutor
ROOT = '/home/user/Addis/test image/'

def one(a):
    path, vals, W = a
    img = cv2.imread(path, cv2.IMREAD_UNCHANGED)
    if img is None: return None
    f = img.astype(np.float32)[::3]                       # 每 3 列取 1 列（夠了）
    w = f.shape[1]
    n = len(vals); kw = W / n
    t = np.arange(w) / kw - 0.5; b0 = np.clip(np.floor(t).astype(int), 0, n - 1); fr = np.clip(t - b0, 0, 1); b1 = np.minimum(n - 1, b0 + 1)
    fr = np.where(np.floor(t) < 0, 0, fr); fr = np.where(np.floor(t) >= n - 1, 0, fr)
    p = np.array(vals)[b0] * (1 - fr) + np.array(vals)[b1] * fr
    xs = np.arange(w, dtype=np.float64)
    nb = []
    okc = np.ones(w, bool)
    for k in (1, 2, 3):
        for sgn in (-1, 1):
            pos = xs + sgn * k * p
            bad = (pos < 0) | (pos > w - 2); okc &= ~bad
            pos = np.clip(pos, 0, w - 2); i0 = np.floor(pos).astype(int); aa = (pos - i0).astype(np.float32)
            nb.append(f[:, i0] * (1 - aa) + f[:, i0 + 1] * aa)
    med = np.median(np.stack(nb, 0), axis=0)
    ratio = f / np.maximum(med, 4.0)
    ratio[med < 12] = np.nan                               # 太暗的像素不拿來估
    g = np.nanmedian(ratio, axis=0)
    g[~okc] = 1.0
    return g

def calib(model, ccd, slices, vals, W):
    with ProcessPoolExecutor(6) as ex:
        gs = [g for g in ex.map(one, [(ROOT + '%s/%s/%s_Origin%06d.tif' % (model, ccd, ccd, s), vals, W) for s in slices]) if g is not None]
    G = np.nanmedian(np.stack(gs, 0), axis=0)
    G[~np.isfinite(G)] = 1.0
    return np.clip(G, 0.8, 1.25), np.stack(gs, 0)

if __name__ == '__main__':
    S = sys.argv[1]
    out = {}
    for model, ptf, cams, div in (('T550QVN10_TGT_PS', S + '/pitch/PS_all.json', ['IP03', 'IP05', 'IP08', 'IP09', 'IP12', 'IP14', 'IP17', 'IP18'], {'IP14': 4, 'IP19': 2}),
                                  ('T550QVN10_TGT_G', S + '/pitch/G.json', ['IP02', 'IP03', 'IP04', 'IP05', 'IP08'], {})):
        PT = json.load(open(ptf))
        for c in cams:
            e = PT[c]; W = e['width']; d = div.get(c, 1)
            vals = [sum(co * ((x / W) ** (2 - i)) for i, co in enumerate(e['fit'])) / d for x in e['knots_x']]
            G, gs = calib(model, c, (7, 9, 17, 19, 25), vals, W)
            np.save(S + '/cfar/G_%s_%s.npy' % (model[-2:] if model.endswith('PS') else 'G', c), G.astype(np.float32))
            dev = (G - 1) * 100
            cc = np.corrcoef(gs[0], gs[-1])[0, 1]
            print('%s %s：逐欄偏差 標準差 %.2f%%、最大 %+.1f%% / %+.1f%%、超過 ±3%% 的欄 %d、超過 ±1.5%% 的欄 %d；第 7 張與第 25 張各自估的相關 %.2f' % (
                model[-6:], c, dev.std(), dev.max(), dev.min(), int((np.abs(dev) > 3).sum()), int((np.abs(dev) > 1.5).sum()), cc))
