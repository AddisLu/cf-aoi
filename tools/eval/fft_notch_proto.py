"""逐列 FFT 挖峰（自動找峰、不需要週期）對 RowStat 的小比較。
做法：沿 X 切成寬 N 的塊（Hann 視窗、50% 重疊）；每 64 列一段，把這一段各列的頻譜振幅取平均，
     高於「局部中位數 × K」的頻率 = 週期成分（含取樣相位造成的次諧波）→ 挖掉（左右各多挖 1 格）→ 反轉換、重疊相加 → 殘差。
     殘差做 3×3 二項式平滑，|殘差| ≥ max(下限, R ×（局部亮度 + 8））且面積 ≥ 2 → 缺陷。"""
import sys, json, time, random
import cv2, numpy as np
S = sys.argv[1]
M = '/home/user/Addis/test image/T550QVN10_TGT_PS/'
Z = json.load(open(S + '/cfar/zones_PS_all.json'))
def residual(img, N=1024, K=4.0, band=64):
    h, w = img.shape
    f = img.astype(np.float32)
    hop = N // 2
    win = np.hanning(N + 1)[:N].astype(np.float32)
    pad = (-(w - N) % hop) if w > N else N - w
    fp = np.pad(f, ((0, 0), (hop, pad + hop)), mode='reflect')
    out = np.zeros_like(fp); wsum = np.zeros(fp.shape[1], np.float32)
    for x0 in range(0, fp.shape[1] - N + 1, hop):
        blk = fp[:, x0:x0 + N] * win[None, :]
        F = np.fft.rfft(blk, axis=1)
        mag = np.abs(F)
        for b in range(0, h, band):
            m = mag[b:b + band].mean(axis=0)
            med = cv2.medianBlur(m.reshape(1, -1).astype(np.float32), 5).ravel()
            base = np.sort(np.lib.stride_tricks.sliding_window_view(np.pad(m, 16, mode='reflect'), 33), axis=1)[:, 16]   # 33 格中位數
            pk = m > K * np.maximum(base, 1e-3)
            pk[:3] = False                                           # 低頻（亮度）不動
            pk = pk | np.roll(pk, 1) | np.roll(pk, -1)
            pk[:3] = False
            F[b:b + band][:, pk] = 0
        r = np.fft.irfft(F, n=N, axis=1).astype(np.float32)
        # 低頻也拿掉（殘差只留缺陷尺度）：減掉 31 px 的移動平均
        out[:, x0:x0 + N] += r * win[None, :]
        wsum[x0:x0 + N] += win * win
    out = out / np.maximum(wsum[None, :], 1e-6)
    out = out[:, hop:hop + w]
    out = out - cv2.blur(out, (31, 1))
    return out
def detect(img, r, zone, R, F):
    x0, y0, x1, y1 = zone
    sm = cv2.GaussianBlur(r, (3, 3), 0)
    lvl = cv2.blur(img.astype(np.float32), (31, 31))
    thr = np.maximum(F, R * (lvl + 8))
    dets = []
    for m in ((sm >= thr), (sm <= -thr)):
        mm = np.zeros_like(m, np.uint8); mm[y0:y1 + 1, x0:x1 + 1] = m[y0:y1 + 1, x0:x1 + 1]
        n, lab = cv2.connectedComponentsWithAlgorithm(mm, 8, cv2.CV_32S, cv2.CCL_WU)
        if n > 1:
            ys, xs = np.nonzero(lab)
            ids = lab[ys, xs]; cnt = np.bincount(ids, minlength=n)
            for i in np.nonzero(cnt >= 2)[0]:
                if i == 0: continue
                sel = ids == i
                dets.append((int(xs[sel].min()), int(ys[sel].min()), int(xs[sel].max()), int(ys[sel].max())))
    return dets
for c, s, zi, lab in (('IP05', 12, 1, '內部（取樣相位最嚴重的一台）'), ('IP18', 12, 0, '內部（乾淨的一台）'), ('IP09', 5, 0, '含晶片左邊')):
    img = cv2.imread(M + '%s/%s_Origin%06d.tif' % (c, c, s), cv2.IMREAD_UNCHANGED)
    z = Z[c][zi]; zone = (z[0], 0, min(8159, z[2] - 1), 4999)
    rnd = random.Random(5); inj = []
    img2 = img.copy()
    for i in range(520):
        n = 2 + i % 2; pol = 1 if (i // 2) % 2 else -1; con = (0.2, 0.3)[(i // 4) % 2]
        x = rnd.randint(zone[0] + 500, zone[2] - 500); y = 60 + 9 * i
        blk = img2[y:y + n, x:x + n].astype(np.float32) * (1 + pol * con)
        img2[y:y + n, x:x + n] = blk.clip(0, 255).round().astype(np.uint8)
        inj.append((x, y, n, con))
    t = time.time(); r0 = residual(img); dt = time.time() - t
    r1 = residual(img2)
    print('%s s%d %s｜CPU 單緒 FFT 時間 %.1f s（只供參考）' % (c, s, lab, dt))
    for R, F in ((0.10, 8), (0.10, 5), (0.10, 3)):
        d0 = detect(img, r0, zone, R, F); d1 = detect(img2, r1, zone, R, F)
        hit = sum(any(b[0] - 2 <= x + n - 1 and x <= b[2] + 2 and b[1] - 2 <= y + n - 1 and y <= b[3] + 2 for b in d1) for x, y, n, con in inj)
        edge = sum(1 for b in d0 if b[0] < zone[0] + 320) if c == 'IP09' else 0
        print('    R %.2f 下限 %d：原圖 %5d 顆%s｜植入檢出 %5.1f%%' % (R, F, len(d0), ('（其中晶片邊 320 px 內 %d 顆）' % edge) if c == 'IP09' else '', 100.0 * hit / len(inj)))
