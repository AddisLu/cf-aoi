"""動態 ROI 追邊原型：每 64 列一段，用 E(x) = 同列 |f(x) − f(x ± p)| 找「週期中斷」的欄 → 該段的實際圖樣邊；
kernel 的鄰點取樣界線改用這個邊（圖樣 / dummy / 空白 三區），不再逐像素猜。"""
import sys, json, os, time
import cv2, numpy as np
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from rowstat_ref import prep16, table_pitch_q16, blobs, detect_zone
from rowstat_proto import est_pitch

BAND = 64
PREP_BOX = os.environ.get('RS_PREP') == 'box'      # 3×3 均勻視窗（能量守恆：次像素位置不同時，尖銳小亮點的值不變）取代二項式
VETO_P = int(os.environ.get('RS_VETO_P', '1'))       # > 0：否決用第 4–8 格的「左右成對平均」（5 組），有 P 組以上和中心接近就否決（不受亮度漸變影響）
VETO_N = int(os.environ.get('RS_VETO_N', '3'))       # > 0：否決改看第 4–8 格左右共 10 點，有 N 點以上和中心接近（差不到一半）就否決
K3_VETO = os.environ.get('RS_K3', 'veto') == 'veto'         # 6 點規則照舊；另取一組相位相同的鄰點當「否決」：中心和它們也要差一半以上才算
K3_ADD = os.environ.get('RS_K3') == 'add'           # 另外加一組相位相同的鄰點（共 8 點，仍容許 1 個不同）
K3_AUTO = os.environ.get('RS_K3') == 'auto'        # 第三組鄰點改取「取樣相位相同」的那一格（k·週期最接近整數；3–8 格內）

def k3_of(p, kmin=3):
    """每欄相位相同鄰點的格數：k = kmin..8 中讓 k·p 的小數部分最小的（略偏好近的）。p：Q16。與 CUDA 相同的整數算法。"""
    p = p.astype(np.int64)
    best = np.full(len(p), kmin, np.int64); cost = np.full(len(p), 0x7FFFFFFF, np.int64)
    for k in range(kmin, 9):
        f = (k * p) & 0xFFFF
        cs = np.minimum(f, 65536 - f) + 655 * k
        upd = cs < cost
        best = np.where(upd, k, best); cost = np.where(upd, cs, cost)
    return best

def box_from_binom_input(v):
    """v：整數影像（×16 或原值）；回傳 3×3 總和（邊界以最近像素補）。"""
    p = np.pad(v, 1, mode='edge'); h, w = v.shape
    return (p[0:h, 0:w] + p[0:h, 1:w + 1] + p[0:h, 2:w + 2] + p[1:h + 1, 0:w] + p[1:h + 1, 1:w + 1] + p[1:h + 1, 2:w + 2]
            + p[2:h + 2, 0:w] + p[2:h + 2, 1:w + 1] + p[2:h + 2, 2:w + 2])
VP = 2.5        # dummy 區上下比只做轉換區最內側幾個週期
PN_V = 26       # （原型用固定值；CUDA 用該欄的週期）
GUARD = 2

def frac_gather(blk, pos_q16):
    i0 = (pos_q16 >> 16).astype(np.int64); a = ((pos_q16 >> 8) & 0xFF).astype(np.int32)
    return blk[:, i0] * (256 - a)[None, :] + blk[:, i0 + 1] * a[None, :]

def _runs(hi, gap):
    runs, i, n = [], 0, len(hi)
    while i < n:
        if hi[i]:
            j = i
            while j + 1 < n and (hi[j + 1] or hi[j + 1:j + 1 + gap].any()):
                j += 1
            while not hi[j]:
                j -= 1
            runs.append((i, j)); i = j + 1
        else:
            i += 1
    return runs

SUBR = 8
IN_P = int(os.environ.get('RS_IN_P', '14'))      # 往 zone 邊界內找幾個週期（TGT_PS 的晶片邊轉換區 200 px 以上）
WIDE = os.environ.get('RS_WIDE', '1') == '1'    # 轉換區取「最外的強片段 … 最內的強片段」（中間可以有均勻帶）

def side_window(w, bx, pn, side):
    x0 = max(2 + pn, bx - 89 + pn) if side == 'L' else max(2 + pn, bx - IN_P * pn)
    x1 = min(w - 3 - pn, bx + IN_P * pn) if side == 'L' else min(w - 3 - pn, bx + 89 - pn)
    return x0, x1

def side_E(s16, p, x0, x1, side):
    """與 CUDA kernelRowEdgeE 相同的整數算法：每段 64 列分 8 組（各 8 列）取平均，再取各組的中位數（缺陷 / 異物只佔少數列，不影響）。
    回傳 Ein / Eout / cm：nb × nx（灰階 ×4096）。"""
    h, w = s16.shape
    sgn = 1 if side == 'L' else -1
    xs = np.arange(x0, x1, dtype=np.int64)
    pin = (xs << 16) + sgn * p[x0:x1]
    pout = (xs << 16) - sgn * p[x0:x1]
    nb = int(np.ceil(h / BAND))
    Ein = np.zeros((nb, x1 - x0), np.int64); Eout = np.zeros_like(Ein); Cm = np.zeros_like(Ein)
    for b in range(nb):
        blk = s16[b * BAND:min(h, (b + 1) * BAND)]
        c = blk[:, x0:x1].astype(np.int64) * 256
        di = np.abs(c - frac_gather(blk, pin)); do = np.abs(c - frac_gather(blk, pout))
        ns = int(np.ceil(len(blk) / SUBR))
        gi = np.stack([di[k * SUBR:(k + 1) * SUBR].sum(axis=0) // len(di[k * SUBR:(k + 1) * SUBR]) for k in range(ns)])
        go = np.stack([do[k * SUBR:(k + 1) * SUBR].sum(axis=0) // len(do[k * SUBR:(k + 1) * SUBR]) for k in range(ns)])
        gi.sort(axis=0); go.sort(axis=0)
        Ein[b] = (gi[(ns - 1) // 2] + gi[ns // 2]) // 2
        Eout[b] = (go[(ns - 1) // 2] + go[ns // 2]) // 2
        Cm[b] = c.sum(axis=0) // len(blk)
    return Ein, Eout, Cm

def _runs(hi, gap):
    runs, i, n = [], 0, len(hi)
    while i < n:
        if hi[i]:
            j = i
            while j + 1 < n and (hi[j + 1] or hi[j + 1:j + 1 + gap].any()):
                j += 1
            while not hi[j]:
                j -= 1
            runs.append((i, j)); i = j + 1
        else:
            i += 1
    return runs

def find_from_E(Ein_i, Eout_i, Cm_i, x0, pn, side):
    """與 ip/src/gpu/rowstat_edge.h::find_side 相同。回傳每段 (t0, t1) 的清單，或 None。"""
    nb = Ein_i.shape[0]
    out = [None] * nb
    for b in range(nb):
        Ein = Ein_i[b] / 4096.0; Eout = Eout_i[b] / 4096.0
        base = float(np.median(np.minimum(Ein, Eout)))
        lvl = float(np.median(Cm_i[b] / 4096.0))
        thr_hi = max(4.0 * base, base + 1.5, 0.12 * (lvl + 8.0))   # 有沒有邊：週期中斷的幅度要達亮度的 12%
        thr_lo = max(2.0 * base, base + 0.5)                       # 邊的範圍：延伸到回到背景為止
        ri = [r for r in _runs(Ein > thr_lo, pn // 2) if (Ein[r[0]:r[1] + 1] > thr_hi).any()]
        ro = [r for r in _runs(Eout > thr_lo, pn // 2) if (Eout[r[0]:r[1] + 1] > thr_hi).any()]
        if not ri or not ro:
            continue
        ai, zi = max(ri, key=lambda r: r[1] - r[0]); ao, zo = max(ro, key=lambda r: r[1] - r[0])
        if zi - ai + 1 < 0.9 * pn or zo - ao + 1 < 0.9 * pn:
            continue
        if WIDE:
            # 晶片邊外可能有好幾層（暗帶、細紋帶、亮線、dummy 欄）：層與層之間各有一段高 E、層內是均勻的低 E。
            # 轉換區 = 最外那段強片段的外端 … 最內那段強片段的內端。
            if side == 'L':
                ao = min(r[0] for r in ro); zi = max(r[1] for r in ri)
            else:
                ai = min(r[0] for r in ri); zo = max(r[1] for r in ro)
        t0, t1 = (ao + x0, zi + x0) if side == 'L' else (ai + x0, zo + x0)
        if t0 > t1:
            t0 = t1 = (t0 + t1) // 2
        out[b] = (t0, t1)
    found = [o for o in out if o]
    if len(found) < 0.5 * nb:
        return None
    arr = np.array([o if o else (np.nan, np.nan) for o in out], np.float64)
    sm = np.empty_like(arr)
    for b in range(nb):
        win = arr[max(0, b - 2):b + 3]
        ok = ~np.isnan(win[:, 0])
        sm[b] = np.median(win[ok], axis=0) if ok.any() else np.nanmedian(arr, axis=0)
    dev = np.abs(arr[:, 1] - sm[:, 1]); dev = dev[~np.isnan(dev)]
    if (dev <= max(4, pn // 2)).sum() < 0.8 * len(found):      # 容許半個週期（低門檻延伸的端點會差幾 px；亂跳的假邊差 50 px 以上）
        return None
    return [(int(np.rint(a)), int(np.rint(b))) for a, b in sm]

DUMP = None      # 設成 list → 每次找邊把 E 與結果記下來（給 C++ 對照測試用）

def find_side(s16, p, bx, side, m=89):
    """回傳 (每段的 (t0, t1) 清單, 找到比例) 或 None。side = 'L'（圖樣在右）/ 'R'。"""
    h, w = s16.shape
    pn = int(p[min(max(bx, 0), w - 1)] >> 16) + 1
    x0, x1 = side_window(w, bx, pn, side)
    if x1 - x0 < 2 * pn:
        return None
    Ein, Eout, Cm = side_E(s16, p, x0, x1, side)
    res = find_from_E(Ein, Eout, Cm, x0, pn, side)
    if DUMP is not None:
        DUMP.append(dict(side=side, x0=x0, pn=pn, Ein=Ein, Eout=Eout, Cm=Cm, res=res, h=h))
    return (res, 1.0) if res else None

def band_ranges(L, R, b, w, xs):
    """與 CUDA rsRange 相同：這一段每一欄可取鄰點的範圍 [lo, hi] 與是否在轉換區。"""
    lo = np.zeros(len(xs), np.int64); hi = np.full(len(xs), w - 1, np.int64); sing = np.zeros(len(xs), bool)
    if L:
        t0, t1 = L[0][b]
        left = xs < t0 - GUARD; right = xs > t1 + GUARD
        hi = np.where(left, t0 - 1 - GUARD, hi); lo = np.where(right, t1 + 1 + GUARD, lo); sing |= ~(left | right)
    if R:
        t0, t1 = R[0][b]
        right = xs > t1 + GUARD; left = xs < t0 - GUARD
        lo = np.where(right, np.maximum(lo, t1 + 1 + GUARD), lo); hi = np.where(left & ~right, np.minimum(hi, t0 - 1 - GUARD), hi); sing |= ~(left | right)
    return lo, hi, sing

def noise_sigma(s16, p, L, R):
    """與 CUDA kernelRowNoiseG / M 相同的整數算法。回傳 nb × nbx（灰階 ×4096；−1 = 沒有有效樣本）。"""
    h, w = s16.shape
    nbx, nb, ngr = (w + 63) // 64, (h + 63) // 64, (h + 7) // 8
    xs = np.array([bc * 64 + 2 + 4 * i for bc in range(nbx) for i in range(16) if bc * 64 + 2 + 4 * i < w], np.int64)
    blk_of = xs // 64
    xq = xs << 16
    pa = xq - p[xs]; pb = xq + p[xs]
    gmean = np.full((ngr, nbx), -1, np.int64)
    for b in range(nb):
        lo, hi, sing = band_ranges(L, R, b, w, xs)
        valid = ~sing & (pa >= (lo << 16)) & (pb <= ((hi - 1) << 16))
        rows = s16[b * 64:min(h, (b + 1) * 64)]
        va = frac_gather(rows, np.where(valid, pa, 0)).astype(np.int64); vb = frac_gather(rows, np.where(valid, pb, 0)).astype(np.int64)
        r = np.abs(rows[:, xs].astype(np.int64) * 256 - ((va + vb) >> 1))
        r[:, ~valid] = 0
        for j in range((len(rows) + 7) // 8):
            g = r[j * 8:(j + 1) * 8]; nr = len(g)
            ssum = np.bincount(blk_of, weights=g.sum(axis=0).astype(np.float64), minlength=nbx).astype(np.int64)
            cnt = np.bincount(blk_of, weights=valid.astype(np.float64) * nr, minlength=nbx).astype(np.int64)
            tot = np.bincount(blk_of, minlength=nbx).astype(np.int64) * nr
            okb = (cnt > 0) & (cnt * 2 >= tot)
            gmean[b * 8 + j] = np.where(okb, ssum // np.maximum(cnt, 1), -1)
    sig = np.full((nb, nbx), -1, np.int64)
    for b in range(nb):
        gs = gmean[b * 8:min(ngr, b * 8 + 8)]
        for bc in range(nbx):
            v = sorted(int(x) for x in gs[:, bc] if x >= 0)
            if v:
                n = len(v)
                sig[b, bc] = ((v[(n - 1) // 2] + v[n // 2]) // 2) * 1253 // 1000
    return sig

def detect_range(blk, p, cols, lo, hi, P, sig_cols=None):
    """cols：要判的欄；鄰點只能落在 [lo, hi]（同一區）。出界 → 改另一側 k + 3；再出界 → 不判。"""
    xq = cols.astype(np.int64) << 16
    pc = p[cols]
    lo_q, hi_q = lo << 16, (hi - 1) << 16
    vs, ok = [], np.ones(len(cols), bool)
    k3c = k3_of(pc) if K3_AUTO else None
    for j in range(6):
        k = (j >> 1) + 1; sgn = 1 if (j & 1) else -1
        if K3_AUTO and k == 3:
            pos = xq + sgn * k3c * pc
            oob = (pos < lo_q) | (pos > hi_q)
            pos = np.where(oob, xq - sgn * 2 * k3c * pc, pos)
        else:
            pos = xq + sgn * k * pc
            oob = (pos < lo_q) | (pos > hi_q)
            pos = np.where(oob, xq - sgn * (k + 3) * pc, pos)
        bad = (pos < lo_q) | (pos > hi_q)
        ok &= ~bad
        vs.append(frac_gather(blk, np.where(bad, lo_q, pos)))
    st = np.sort(np.stack(vs, 0), axis=0)
    c = blk[:, cols] * 256
    lo2, hi2 = st[1], st[4]
    base = ((st[2] + st[3]) >> 1).astype(np.int64) + 8 * 4096
    veto = None
    if K3_VETO:
        k4c = k3_of(pc, 4)
        ex, ok8 = [], np.ones(len(cols), bool)
        for sgn in (-1, 1):
            pos = xq + sgn * k4c * pc
            oob = (pos < lo_q) | (pos > hi_q)
            pos = np.where(oob, xq - sgn * 2 * k4c * pc, pos)
            bad = (pos < lo_q) | (pos > hi_q)
            ok8 &= ~bad
            ex.append(frac_gather(blk, np.where(bad, lo_q, pos)))
        veto = (np.maximum(ex[0], ex[1]), np.minimum(ex[0], ex[1]), ok8)
    if K3_ADD:
        # 另外加一組「取樣相位相同」的鄰點（k = 4..8 中 k·週期最接近整數的那一格；出界改另一側 2k）：共 8 點、仍容許 1 個不同。
        # 這一組取不到的欄（窄 zone）維持 6 點。與 CUDA 相同的整數算法。
        k4c = k3_of(pc, 4)
        ex, ok8 = [], np.ones(len(cols), bool)
        for sgn in (-1, 1):
            pos = xq + sgn * k4c * pc
            oob = (pos < lo_q) | (pos > hi_q)
            pos = np.where(oob, xq - sgn * 2 * k4c * pc, pos)
            bad = (pos < lo_q) | (pos > hi_q)
            ok8 &= ~bad
            ex.append(frac_gather(blk, np.where(bad, lo_q, pos)))
        st8 = np.sort(np.stack(vs + ex, 0), axis=0)
        u8 = ok8[None, :]
        lo2 = np.where(u8, st8[1], lo2); hi2 = np.where(u8, st8[6], hi2)
        base = np.where(u8, ((st8[3] + st8[4]) >> 1).astype(np.int64) + 8 * 4096, base)
    sp = (hi2 - lo2).astype(np.int64) + 4096
    dd = (lo2 - c).astype(np.int64); db = (c - hi2).astype(np.int64)
    fl = P['floor'] * 4096; rq = int(round(P['r'] * 1024)); kq = int(round(P['k'] * 16))
    if sig_cols is not None:
        ksq = int(round(P['sigma_k'] * 16))
        fl = np.where(sig_cols > 0, np.maximum(fl, (ksq * sig_cols) >> 4), fl)[None, :]
    dark = (dd >= fl) & (dd * 1024 >= rq * base) & (dd * 16 >= kq * sp) & ok[None, :]
    bright = (db >= fl) & (db * 1024 >= rq * base) & (db * 16 >= kq * sp) & ok[None, :] & ~dark
    if veto is not None and VETO_N > 0:
        # 只在候選像素上算（稀疏）：第 4–8 格左右共 10 點，有 VETO_N 點以上和中心接近（差不到 6 點差的一半）就不報
        yy, ci = np.nonzero(dark | bright)
        if len(yy):
            isb = bright[yy, ci]
            cv_ = c[yy, ci].astype(np.int64)
            dsel = np.where(isb, db[yy, ci], dd[yy, ci]).astype(np.int64)
            close = np.zeros(len(yy), np.int64)
            xqc = xq[ci]; pcc = pc[ci]
            for k in range(4, 9):
                es, oks = [], []
                for sgn in (-1, 1):
                    pos = xqc + sgn * k * pcc
                    okk = (pos >= lo_q) & (pos <= hi_q)
                    pos = np.where(okk, pos, lo_q)
                    i0 = pos >> 16; a8 = (pos >> 8) & 0xFF
                    e = blk[yy, i0].astype(np.int64) * (256 - a8) + blk[yy, i0 + 1].astype(np.int64) * a8
                    es.append(e); oks.append(okk)
                    if not VETO_P:
                        df = np.where(isb, cv_ - e, e - cv_)
                        close += (okk & (df * 2 < dsel)).astype(np.int64)
                if VETO_P:
                    # 左右成對平均：亮度沿 X 漸變時，單側遠處的鄰點會偏亮 / 偏暗（spark-02：IP03 第 3 張靠右邊的真暗缺陷被右側變暗的鄰點否決）
                    m = (es[0] + es[1]) >> 1
                    df = np.where(isb, cv_ - m, m - cv_)
                    close += (oks[0] & oks[1] & (df * 2 < dsel)).astype(np.int64)
            kill = close >= (VETO_P if VETO_P else VETO_N)
            dark[yy[kill], ci[kill]] = False
            bright[yy[kill], ci[kill]] = False
    elif veto is not None:
        # 否決：取樣相位相同的兩個鄰點（k·週期最接近整數的那一格）也要和中心差一半以上。
        # 尖銳的小亮點在「剛好對齊像素格」的那一格特別亮，隔 1–3 格的鄰點都比較暗（取樣造成，不是缺陷）；相位相同的鄰點會一樣亮 → 否決。
        mx, mn, ok8 = veto
        u = ok8[None, :]
        bright &= ~u | ((c - mx).astype(np.int64) * 2 >= db)
        dark &= ~u | ((mn - c).astype(np.int64) * 2 >= dd)
    return dark, bright

def est_py(strip, nominal=18.0):
    rows = strip.astype(np.float32)
    h = rows.shape[0]
    best = (1e18, nominal)
    ys = np.arange(60, h - 60, dtype=np.float32)
    for py in np.arange(nominal - 0.8, nominal + 0.8001, 0.02):
        yb = ys + 3 * py
        i0 = np.floor(yb).astype(int); a = (yb - i0)[:, None]
        ok = i0 + 1 < h
        e = float(np.abs(rows[60:h - 60][ok] - (rows[i0[ok]] * (1 - a[ok]) + rows[i0[ok] + 1] * a[ok])).mean())
        if e < best[0]:
            best = (e, float(py))
    return best[1]

def detect_v(s16, edges, P, res, act_x0, act_x1, vinfo=None):
    """dummy / 轉換區 [t0, t1]：水平方向沒有同類鄰點 → 和同一欄的上下 1、2、3 個週期比（先依追到的邊把蛇行拉直）。
    參考值 = 三組「上下成對平均」的中位數（成對平均會抵銷線性的蛇行與亮度漂移）。"""
    h, w = s16.shape
    nb = len(edges)
    t0s = np.array([e[0] for e in edges], np.float64); t1s = np.array([e[1] for e in edges], np.float64)
    k = np.ones(5) / 5.0
    e_sm = np.convolve(np.pad(t1s, 2, mode='edge'), k, mode='valid')          # 蛇行軌跡（每段一個值，平滑成小數）
    yc = (np.arange(nb) + 0.5) * BAND
    e_row = np.interp(np.arange(h), yc, e_sm)
    e_ref = float(np.median(e_sm))
    wd = float(np.median(t1s - t0s))
    wd = min(wd, VP * PN_V)                                   # 轉換區很寬（BM 邊框）時只檢最內側 VP 個週期（dummy 欄）
    xa = int(np.floor(e_ref - wd)) - GUARD - 1; xb = int(np.ceil(e_ref)) + GUARD + 1
    xs = np.arange(xa, xb + 1, dtype=np.float64)
    # 拉直：每列取 x + (e(y) − e_ref)
    pos = xs[None, :] + (e_row - e_ref)[:, None]
    pos = np.clip(pos, 0, w - 2)
    i0 = np.floor(pos).astype(np.int64); a = pos - i0
    rr = np.arange(h)[:, None]
    st = (s16[rr, i0] * (1 - a) + s16[rr, i0 + 1] * a) * 256.0               # 灰階 ×4096
    py = est_py(st)
    if vinfo is not None:
        vinfo['py'] = py; vinfo['strip'] = (xa, xb)
    ys = np.arange(h, dtype=np.float64)
    def at(dy):
        yb = ys + dy
        bad = (yb < 0) | (yb > h - 2)
        yb = np.clip(yb, 0, h - 2)
        j0 = np.floor(yb).astype(np.int64); b = (yb - j0)[:, None]
        return st[j0] * (1 - b) + st[j0 + 1] * b, bad
    ms, okr = [], np.ones(h, bool)
    for kk in (1, 2, 3):
        u, b1 = at(-kk * py); d, b2 = at(kk * py)
        # 靠上下邊界：缺一邊就用另一邊（單側）
        m = np.where(b1[:, None], d, np.where(b2[:, None], u, 0.5 * (u + d)))
        okr &= ~(b1 & b2)
        ms.append(m)
    srt = np.sort(np.stack(ms, 0), axis=0)
    ref = srt[1]; sp = srt[2] - srt[0] + 4096.0
    fl = P['floor'] * 4096.0; base = ref + 8 * 4096.0
    dd = ref - st; db = st - ref
    dark = (dd >= fl) & (dd >= P['r'] * base) & (dd >= P['k'] * sp) & okr[:, None]
    bright = (db >= fl) & (db >= P['r'] * base) & (db >= P['k'] * sp) & okr[:, None]
    # 寫回原座標（最近像素），只寫 dummy 區、而且在 zone 輸出範圍內
    xo = np.rint(pos).astype(np.int64)
    inz = (xo >= max(act_x0, 2)) & (xo < min(act_x1, w - 2))
    bidx = np.minimum(np.arange(h) // BAND, nb - 1)
    lo_b = np.maximum(t0s, t1s - VP * PN_V)[bidx] - GUARD; hi_b = t1s[bidx] + GUARD
    inz &= (xo >= lo_b[:, None]) & (xo <= hi_b[:, None])
    for mask, val in ((dark, 128), (bright, 255)):
        yy, xx = np.nonzero(mask & inz)
        res[yy, xo[yy, xx]] = val

def detect_dyn(s16, p, act_x0, act_x1, P, info=None):
    h, w = s16.shape
    L = find_side(s16, p, act_x0, 'L') if act_x0 > 0 else None
    R = find_side(s16, p, act_x1, 'R') if act_x1 < w else None
    if info is not None:
        info.append(dict(L=(L[1], L[0][len(L[0]) // 2]) if L else None, R=(R[1], R[0][len(R[0]) // 2]) if R else None))
    res = np.zeros((h, w), np.uint8)
    nb = int(np.ceil(h / BAND))
    xs = np.arange(w)
    sig = noise_sigma(s16, p, L, R) if P.get('sigma_k') else None
    outm = (xs >= max(act_x0, 2)) & (xs < min(act_x1, w - 2))
    for b in range(nb):
        y0, y1 = b * BAND, min(h, (b + 1) * BAND)
        blk = s16[y0:y1]
        ranges = []
        pl, pr = 0, w - 1
        if L:
            t0, t1 = L[0][b]
            ranges.append((0, t0 - 1 - GUARD)); pl = t1 + 1 + GUARD
        if R:
            t0, t1 = R[0][b]
            ranges.append((t1 + 1 + GUARD, w - 1)); pr = t0 - 1 - GUARD
        ranges.append((pl, pr))
        for lo, hi in ranges:
            if hi - lo < 16:
                continue
            cols = xs[(xs >= lo) & (xs <= hi) & outm]
            if len(cols) == 0:
                continue
            dark, bright = detect_range(blk, p, cols, lo, hi, P, sig[b][cols >> 6] if sig is not None else None)
            sub = res[y0:y1]
            sub[:, cols] = np.where(dark, 128, np.where(bright, 255, 0)).astype(np.uint8)
    if P.get('v'):
        for E in (L, R):
            if E:
                vi = {}
                detect_v(s16, E[0], P, res, act_x0, act_x1, vi)
                if info is not None:
                    info[-1].setdefault('v', []).append(vi)
    return res, L, R

def prep16f(sub_f):
    """同 prep16，但輸入是浮點（先做過逐欄校正）；輸出灰階 ×16 的整數。"""
    p = cv2.copyMakeBorder(sub_f, 1, 1, 1, 1, cv2.BORDER_REPLICATE)
    h, w = sub_f.shape
    v = (p[0:h, 0:w] + 2 * p[0:h, 1:w + 1] + p[0:h, 2:w + 2] + 2 * p[1:h + 1, 0:w] + 4 * p[1:h + 1, 1:w + 1] + 2 * p[1:h + 1, 2:w + 2]
         + p[2:h + 2, 0:w] + 2 * p[2:h + 2, 1:w + 1] + p[2:h + 2, 2:w + 2])
    return np.rint(v).astype(np.int32)

def load_colcal(path):
    """讀 .colcal（tools/eval/col_table.py）→ (a, b) float32；讀不到 → None"""
    if not path or not os.path.exists(path):
        return None
    with open(path) as f:
        hd = f.readline().split()
        arr = np.loadtxt(f, dtype=np.float64)
    return np.stack([arr[:, 0], arr[:, 1]]).astype(np.float32)

def prep16cal(sub, a, b):
    """與 CUDA kernelRowStatPrep（有逐欄校正表）相同的整數算法：v16 = max(0, ((v·16 − a·16) × (16384 / b)) >> 14)，再 3×3 二項式，(Σ + 8) >> 4。"""
    aq = np.rint(a.astype(np.float32) * np.float32(16.0)).astype(np.int64)
    ib = np.rint(16384.0 / b.astype(np.float64)).astype(np.int64)
    v = ((sub.astype(np.int64) * 16 - aq[None, :]) * ib[None, :]) >> 14
    v = np.maximum(v, 0)
    p = np.pad(v, 1, mode='edge')
    h, w = sub.shape
    t = (p[0:h, 0:w] + 2 * p[0:h, 1:w + 1] + p[0:h, 2:w + 2] + 2 * p[1:h + 1, 0:w] + 4 * p[1:h + 1, 1:w + 1] + 2 * p[1:h + 1, 2:w + 2]
         + p[2:h + 2, 0:w] + 2 * p[2:h + 2, 1:w + 1] + p[2:h + 2, 2:w + 2])
    return np.minimum((t + 8) >> 4, 65535).astype(np.int32)

def run(path, zones, P, mode, ptab=None, inject=None, gain=None):
    img = cv2.imread(path, cv2.IMREAD_UNCHANGED)
    H, W = img.shape
    sl = int(os.path.basename(path)[-10:-4])
    if inject:
        img = img.copy(); inject(img)
    dets, info = [], []
    panel = any(z[3] >= H for z in zones)
    f = cv2.GaussianBlur(img.astype(np.float32), (3, 3), 0)
    pcol = None
    for z in zones:
        zy0, zy1 = (z[1] - sl * H, z[3] - sl * H) if panel else (z[1], z[3])
        x0, y0, x1, y1 = max(0, z[0]), max(0, zy0), min(W - 1, z[2]), min(H - 1, zy1)
        if x1 < x0 or y1 < y0:
            continue
        m = (8 * 27 + 8 if (K3_AUTO or K3_ADD or K3_VETO) else 170) if mode == 'dyn' else 89
        nx0, nx1 = max(0, x0 - m), min(W, x1 + 1 + m)
        if PREP_BOX:
            subi = img[y0:y1 + 1, nx0:nx1]
            if gain is not None and gain.ndim == 2:
                aq = np.rint(gain[0][nx0:nx1].astype(np.float32) * np.float32(16.0)).astype(np.int64)
                ib = np.rint(16384.0 / gain[1][nx0:nx1].astype(np.float64)).astype(np.int64)
                v16 = np.maximum(((subi.astype(np.int64) * 16 - aq[None, :]) * ib[None, :]) >> 14, 0)
            else:
                v16 = subi.astype(np.int64) * 16
            s16 = ((box_from_binom_input(v16) * 2 + 9) // 18).astype(np.int32)        # ÷ 9（四捨五入），單位仍是灰階 ×16
        elif gain is None:
            s16 = prep16(img[y0:y1 + 1, nx0:nx1])
        elif gain.ndim == 2:                                    # [偏移 a, 增益 b]：f' = (f − a) / b（整數算法同 CUDA）
            s16 = prep16cal(img[y0:y1 + 1, nx0:nx1], gain[0][nx0:nx1], gain[1][nx0:nx1])
        else:
            s16 = prep16f(img[y0:y1 + 1, nx0:nx1].astype(np.float32) / gain[None, nx0:nx1])
        if ptab:
            p = table_pitch_q16(ptab['vals'], ptab['w'], nx0, nx1 - nx0)
        else:
            if pcol is None:
                pcol, _ = est_pitch(f, 26)
            p = np.rint(pcol[nx0:nx1].astype(np.float64) * 65536).astype(np.int64)
        a0, a1 = x0 - nx0, x0 - nx0 + (x1 - x0 + 1)
        if mode == 'dyn':
            res, L, R = detect_dyn(s16, p, a0, a1, P, info)
        else:
            res = detect_zone(s16, p, a0, a1, P['r'], P['r'], P['k'], P['floor'], mode)
        dets += blobs(res, 2, nx0, y0)
        if mode == 'dyn' and (L or R):
            info[-1]['off'] = nx0
            info[-1]['Lall'] = [(a + nx0, b + nx0) for a, b in L[0]] if L else None
            info[-1]['Rall'] = [(a + nx0, b + nx0) for a, b in R[0]] if R else None
            info[-1]['act'] = (x0, x1)
            info[-1]['Lb'] = [L[0][i] for i in range(0, len(L[0]), max(1, len(L[0]) // 8))] if L else None
            info[-1]['Rb'] = [R[0][i] for i in range(0, len(R[0]), max(1, len(R[0]) // 8))] if R else None
    return dets, info
