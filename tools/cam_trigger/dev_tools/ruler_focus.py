"""用尺的直刻線量 X 方向邊緣寬度（10–90%），越窄越清楚。"""
import sys, json, numpy as np, cv2
sys.path.insert(0, "/home/user/Addis/cam_trigger")
import ruler_analysis as ra

def edge_widths(img, band, blk=48, zones=8):
    r0, r1 = band
    H, W = img.shape
    out = []   # (x, width_px, contrast)
    for y in range(r0, r1 - blk, blk):
        prof = img[y:y + blk].astype(np.float32).mean(0)
        sm = cv2.GaussianBlur(prof.reshape(1, -1), (0, 0), 0.7).ravel()
        g = np.diff(sm)
        noise = 1.4826 * np.median(np.abs(g - np.median(g)))
        thr = max(6 * noise, 3.0)
        # 找梯度極值（邊緣）
        cand = np.nonzero((np.abs(g) > thr) & (np.abs(g) >= np.abs(np.r_[0, g[:-1]])) & (np.abs(g) >= np.abs(np.r_[g[1:], 0])))[0]
        for i in cand:
            s = np.sign(g[i])
            # 平台：邊緣兩側 6~14 px 的中位數
            if i < 20 or i > W - 20: continue
            lo_side = prof[i - 14:i - 5] if s > 0 else prof[i + 6:i + 15]
            hi_side = prof[i + 6:i + 15] if s > 0 else prof[i - 14:i - 5]
            lo, hi = np.median(lo_side), np.median(hi_side)
            c = hi - lo
            if c < 25 or lo_side.std() > 0.15 * c or hi_side.std() > 0.15 * c: continue
            seg = prof[i - 8:i + 10] if s > 0 else prof[i + 9:i - 9:-1]   # 由暗到亮
            t = (seg - lo) / c
            def cross(v):
                k = np.nonzero(t >= v)[0]
                if len(k) == 0 or k[0] == 0: return np.nan
                k = k[0]; return k - 1 + (v - t[k - 1]) / (t[k] - t[k - 1] + 1e-9)
            w = cross(0.9) - cross(0.1)
            if np.isfinite(w) and 0.3 < w < 12:
                out.append((i, w, c))
    return np.array(out)

D = sys.argv[1]
a = json.load(open(D + "/analysis.json"))
cs = a["cams"]; cs = cs if isinstance(cs, list) else list(cs.values())
for c in sorted(cs, key=lambda c: c["name"]):
    im = cv2.imread(f"{D}/{c['name']}.png", 0)
    e = edge_widths(im, tuple(c["band"]))
    W = im.shape[1]; z = (e[:, 0] * 8 // W).astype(int)
    med = [np.median(e[z == k, 1]) if (z == k).sum() > 5 else np.nan for k in range(8)]
    print(c["name"], "n", len(e), "全 %.2f px" % np.median(e[:, 1]), "分區", " ".join(f"{m:.2f}" for m in med))
