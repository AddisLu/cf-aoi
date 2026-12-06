"""rs_emu（CUDA kernel 的 CPU 模擬）對原型：整個 zone（同列比 + 轉換區上下比）逐像素比對。"""
import sys, json, subprocess, os
import cv2, numpy as np
S = sys.argv[1]
sys.path.insert(0, S + '/edge')
from edge_dyn import detect_dyn, prep16, table_pitch_q16
ROOT = '/home/user/Addis/test image/'
H = 5000
def tab(f, c):
    e = json.load(open(f))[c]; W = e['width']
    return [float('%.4f' % sum(co * ((x / W) ** (2 - i)) for i, co in enumerate(e['fit']))) for x in e['knots_x']], W
CASES = [('T550QVN10_TGT_PS', 'IP09', 5, [2196, 3018, 6474, 74154], S + '/pitch/PS_fix.json'),
         ('T550QVN10_TGT_PS', 'IP09', 12, [2196, 3018, 6474, 74154], S + '/pitch/PS_fix.json'),
         ('T550QVN10_TGT_PS', 'IP17', 22, [925, 75425, 1459, 146411], S + '/pitch/PS_fix.json'),
         ('T550QVN10_TGT_PS', 'IP08', 12, [6250, 3100, 6822, 74053], S + '/pitch/PS_fix.json'),
         ('T550QVN10_TGT_G', 'IP01', 26, [3618, 75613, 7576, 146190], S + '/pitch/G.json'),
         ('T550QVN10_TGT_G', 'IP04', 27, [1098, 75591, 7190, 146157], S + '/pitch/G.json')]
tot = 0
for model, c, s, z, ptf in CASES:
    img = cv2.imread(ROOT + '%s/%s/%s_Origin%06d.tif' % (model, c, c, s), cv2.IMREAD_UNCHANGED)
    vals, W = tab(ptf, c)
    x0, y0, x1, y1 = z[0], max(0, z[1] - s * H), min(8159, z[2] - 1), min(H - 1, z[3] - s * H)
    m = 8 * 27 + 8
    nx0, nx1 = max(0, x0 - m), min(8160, x1 + 1 + m)
    sub = np.ascontiguousarray(img[y0:y1 + 1, nx0:nx1]); a0 = x0 - nx0; a1 = a0 + (x1 - x0 + 1); w = sub.shape[1]
    p = table_pitch_q16(np.array(vals, np.float32).astype(np.float64), W, nx0, w)
    for R, fl in ((0.10, 8), (0.10, 3)):
        raw = S + '/edge/emu_in.raw'; out = S + '/edge/emu_out.bin'
        sub.tofile(raw)
        cmd = [S + '/rs_emu', raw, str(w), str(sub.shape[0]), '26', '18', str(R), '2', str(fl), str(a0), str(a1), str(nx0), '3', out, str(W)] + ['%.4f' % v for v in vals]
        r = subprocess.run(cmd, capture_output=True, text=True)
        cand = np.fromfile(out, np.uint32)
        emu = np.zeros(sub.shape, np.uint8); emu.ravel()[cand & 0x7FFFFFFF] = np.where(cand >> 31, 255, 128)
        res, L, Rr = detect_dyn(prep16(sub), p, a0, a1, dict(r=R, k=2.0, floor=fl, v=True, sigma_k=0), [])
        sing = np.zeros(sub.shape, bool)
        for E in (L, Rr):
            if E:
                for b, (t0, t1) in enumerate(E[0]):
                    sing[b * 64:(b + 1) * 64, max(0, t0 - 2):t1 + 3] = True
        nd = int((emu != res).sum()); tot += nd
        print('%s %s s%d 下限 %d：同列比（轉換區外）模擬 %d / 原型 %d 像素、不同 %d｜上下比（轉換區）模擬 %d / 原型 %d 像素、不同 %d｜原型的邊 L %s R %s%s' % (
            model[-6:], c, s, fl, int((emu != 0)[~sing].sum()), int((res != 0)[~sing].sum()), int(((emu != res) & ~sing).sum()),
            int((emu != 0)[sing].sum()), int((res != 0)[sing].sum()), int(((emu != res) & sing).sum()),
            L[0][len(L[0]) // 2] if L else None, Rr[0][len(Rr[0]) // 2] if Rr else None, '' if r.returncode == 0 else '｜模擬程式錯誤 ' + r.stderr[:120]))
print('總共不同的像素：', tot)
