import sys, json, cv2, numpy as np
sys.path.insert(0, "/home/user/Addis/cam_trigger")
import ruler_analysis as ra
D = sys.argv[1]; A, B = sys.argv[2], sys.argv[3]
a = json.load(open(D + "/analysis.json"))
cams = a["cams"]; cams = {c["name"]: c for c in (cams if isinstance(cams, list) else cams.values())}
im = {n: cv2.imread(f"{D}/{n}.png", 0) for n in (A, B)}
orig = ra._seam_drift
def spy(P, Q, dx, dy, ds, **kw):
    r = orig(P, Q, dx, dy, ds, **kw)
    print("drift", r, "H", P.shape, "dx", dx, "dy", dy)
    # quadratic check
    return r
ra._seam_drift = spy
ba, bb = tuple(cams[A]["band"]), tuple(cams[B]["band"])
hint = cams[B]["edge_y_center"] - cams[A]["edge_y_center"]
m = ra.match_seam(im[A], ba, im[B], bb, dy_hint=hint)
print({k: (round(v, 3) if isinstance(v, float) else v) for k, v in m.items()})
# 逐段位移 + 殘差
h_a, w = im[A].shape; sw = 2600; dyh = int(round(hint))
r0 = max(ba[0], bb[0] - dyh, 0); r1 = min(ba[1], bb[1] - dyh, h_a, im[B].shape[0] - dyh)
P = im[A][r0:r1, w - sw:].astype(np.float32); Q = im[B][r0 + dyh:r1 + dyh, :sw].astype(np.float32)
Pb = ra._hipass(cv2.GaussianBlur(P, (0, 0), 1.5), 6); Qb = ra._hipass(cv2.GaussianBlur(Q, (0, 0), 1.5), 6)
dx, dy, R, seg = 1788, 4, 90, 96; ov = sw - dx
ys, sh, xs, qs = [], [], [], []
for y in range(0, P.shape[0] - seg, 48):
    q0 = y - dy - R
    if q0 < 0 or q0 + seg + 2 * R > P.shape[0]: continue
    t = Pb[y:y + seg, dx + 14:sw - 14]; s = Qb[q0:q0 + seg + 2 * R, 10:ov - 10]
    r = cv2.matchTemplate(s, t, cv2.TM_CCOEFF_NORMED); _, q, _, loc = cv2.minMaxLoc(r)
    ys.append(y); sh.append(loc[1] - R); xs.append(loc[0] - 4); qs.append(q)
ys, sh = np.array(ys), np.array(sh)
c2 = np.polyfit(ys, sh, 2); c1 = np.polyfit(ys, sh, 1)
print("lin res std", np.std(sh - np.polyval(c1, ys)).round(2), "quad res std", np.std(sh - np.polyval(c2, ys)).round(2), "quad", c2)
for y, s_, x_, q in zip(ys, sh, xs, qs): print(y, s_, round(s_ - np.polyval(c1, y), 1), x_, round(q, 2))
