"""動態 ROI 追邊原型：每 64 列一段，用 E(x) = 同列 |f(x) − f(x ± p)| 找「週期中斷」的欄 → 該段的實際圖樣邊；
kernel 的鄰點取樣界線改用這個邊（圖樣 / dummy / 空白 三區），不再逐像素猜。"""
import sys, json, os, time
import cv2, numpy as np
sys.path.insert(0, '/home/user/Addis/cf-aoi/tools/eval')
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
    """與 ip/src/gpu/rowstat_edge.h::find_side 相同。回傳 (每段 (t0, t1) 的清單, 每段的上下比外緣 vb)，或 None。
    vb：轉換區裡最內層的邊界（例：細紋帶 | 亮線＋dummy 欄）；上下比只做 vb 到圖樣之間（dummy 欄），更外面的層不檢。"""
    nb = Ein_i.shape[0]
    out = [None] * nb
    for b in range(nb):
        Ein = Ein_i[b] / 4096.0; Eout = Eout_i[b] / 4096.0
        base = float(np.median(np.minimum(Ein, Eout)))
        lvl = float(np.median(Cm_i[b] / 4096.0))
        thr_hi = max(4.0 * base, base + 1.5, 0.12 * (lvl + 8.0))   # 有沒有邊：週期中斷的幅度要達亮度的 12%
        thr_lo = max(2.0 * base, base + 0.5)                       # 邊的範圍：延伸到回到背景為止
        runs_i = _runs(Ein > thr_lo, pn // 2)
        ri = [r for r in runs_i if (Ein[r[0]:r[1] + 1] > thr_hi).any()]
        ro = [r for r in _runs(Eout > thr_lo, pn // 2) if (Eout[r[0]:r[1] + 1] > thr_hi).any()]
        if not ri or not ro:
            continue
        ai, zi = max(ri, key=lambda r: r[1] - r[0]); ao, zo = max(ro, key=lambda r: r[1] - r[0])
        if zi - ai + 1 < 0.9 * pn or zo - ao + 1 < 0.9 * pn:
            continue
        # 晶片邊外可能有好幾層（暗帶、細紋帶、亮線、dummy 欄）：層與層之間各有一段高 E、層內是均勻的低 E。
        # 轉換區 = 最外那段強片段的外端 … 最內那段強片段的內端。
        if side == 'L':
            ao = min(r[0] for r in ro); inner = max(ri, key=lambda r: r[1])
        else:
            zo = max(r[1] for r in ro); inner = min(ri, key=lambda r: r[0])
        # 緊鄰內側（2 個週期內）還有「中等」的片段（最大值達高門檻的一半、至少半個週期長）→ 也併進轉換區
        # （TGT_PS IP08：圖樣和暗區之間有一條點狀帶，圖樣 | 點狀帶 的邊界比 點狀帶 | 暗區 弱）。只併一次，不連鎖。
        mid = [r for r in runs_i if r not in ri and r[1] - r[0] + 1 >= pn // 2 and float(Ein[r[0]:r[1] + 1].max()) > 0.5 * thr_hi]
        if side == 'L':
            cand = [r for r in mid if r[0] > inner[1] and r[0] - inner[1] <= 2 * pn]
            if cand:
                inner = min(cand, key=lambda r: r[0])
            zi = inner[1]; vb = inner[0] + pn
        else:
            cand = [r for r in mid if r[1] < inner[0] and inner[0] - r[1] <= 2 * pn]
            if cand:
                inner = max(cand, key=lambda r: r[1])
            ai = inner[0]; vb = inner[1] - pn
        t0, t1 = (ao + x0, zi + x0) if side == 'L' else (ai + x0, zo + x0)
        if t0 > t1:
            t0 = t1 = (t0 + t1) // 2
        vb = min(max(vb + x0, t0), t1)
        out[b] = (t0, t1, vb)
    found = [o for o in out if o]
    if len(found) < 0.5 * nb:
        return None
    arr = np.array([o if o else (np.nan, np.nan, np.nan) for o in out], np.float64)
    sm = np.empty_like(arr)
    for b in range(nb):
        win = arr[max(0, b - 2):b + 3]
        ok = ~np.isnan(win[:, 0])
        sm[b] = np.median(win[ok], axis=0) if ok.any() else np.nanmedian(arr, axis=0)
    k1 = 1 if side == 'L' else 0                                 # 連續性看圖樣那一側的邊界
    dev = np.abs(arr[:, k1] - sm[:, k1]); dev = dev[~np.isnan(dev)]
    if (dev <= max(4, pn // 2)).sum() < 0.8 * len(found):      # 容許半個週期（低門檻延伸的端點會差幾 px；亂跳的假邊差 50 px 以上）
        return None
    return [(int(np.rint(a)), int(np.rint(b))) for a, b, _ in sm], [int(np.rint(v)) for _, _, v in sm]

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
    return (res[0], 1.0, res[1], side) if res else None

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

# ───────────────────────── 晶片邊轉換區：每欄自己的上下重複距離（與 CUDA 相同的整數算法）─────────────────────────
TRK_ROWS = 32          # 蛇行軌跡：每 32 列對位一次
VLAG_MIN_Q8, VLAG_MAX_Q8, VLAG_STEP_Q8 = 6 * 256, 26 * 256, 128      # 上下重複距離 6–26 px、步距 0.5
V_ROWSTEP = 8          # 找距離時每 8 列取 1 列
V_CHUNKS = 16          # 取樣列分 16 組，各組平均後取中位數（缺陷只佔少數幾組）
V_KD_Q4 = int(round(float(os.environ.get('RS_VKD', '3')) * 16))      # 上下比的下限 = max(固定下限, K × 該欄的上下差)
V_MAXD_PCT = int(os.environ.get('RS_VMAXD', '6'))                    # 最佳距離的上下差仍超過亮度的 6% → 這一欄不檢
V_MAXW_P = 16          # 轉換區最多處理 16 個週期寬

def coarse_traj_q8(inner, h):
    """粗軌跡（同 rowstat_edge.h::trajectory_q8）：各段內緣做 5 段移動平均，段中心之間線性內插，兩端持平。回傳每列 Q8。"""
    nb = len(inner)
    sm = [sum(inner[min(nb - 1, max(0, k))] for k in range(b - 2, b + 3)) / 5.0 for b in range(nb)]
    out = np.empty(h, np.int64)
    for y in range(h):
        t = (y - 0.5 * BAND) / BAND
        b0 = int(np.floor(t)); f = t - b0
        if b0 < 0: b0, f = 0, 0.0
        if b0 >= nb - 1: b0, f = nb - 1, 0.0
        b1 = min(nb - 1, b0 + 1)
        v = (sm[b0] * (1.0 - f) + sm[b1] * f) * 256.0
        out[y] = int(np.floor(v + 0.5))
    return out

TRK_MARGIN = 48        # 對位視窗比欄帶左右各多 48 欄（一張之內蛇行的總位移上限）
TRK_HALF = 3           # 每一組在前一組的結果 ±3 px 內找（相鄰兩組的蛇行不到 1 px）
TRK_CSTEP = 2          # 對位時每 2 欄取 1 欄

def fine_track_q8(s16, xa, xb, ec_q8):
    """蛇行軌跡的次像素追蹤（同 rowstat_edge.h::fine_track）：每 32 列一組，把轉換區的橫向輪廓和參考輪廓（影像中間那一組）對位。
    接力追蹤：從中間那一組往上、往下，每一組以前一組的結果為中心 ±3 px 找 SAD 最小、拋物線內插（都是和同一個參考輪廓比，不會累積誤差）。
    不依賴各段的整數邊界——那個邊界有 ±10 px 的跳動（低門檻延伸），TGT_PS IP09 第 5 張頂端會差到 15 px。回傳每列 Q8 與 e_ref。"""
    h, w = s16.shape
    ng = (h + TRK_ROWS - 1) // TRK_ROWS
    eref = int(ec_q8[h // 2])
    gref = min(ng - 1, (h // 2) // TRK_ROWS)
    ca, cb = max(1, xa - TRK_MARGIN), min(w - 2, xb + TRK_MARGIN)
    ncp = cb - ca + 1
    prof = np.stack([s16[g * TRK_ROWS:min(h, (g + 1) * TRK_ROWS), ca:cb + 1].astype(np.int64).sum(axis=0) / float(min(h, (g + 1) * TRK_ROWS) - g * TRK_ROWS) for g in range(ng)])
    off0 = xa - ca
    ii = np.arange(0, xb - xa + 1, TRK_CSTEP, dtype=np.int64)
    Rf = prof[gref][off0 + ii]
    fine = np.zeros(ng)
    for step in (1, -1):
        prev = 0.0
        g = gref + step
        while 0 <= g < ng:
            k0 = int(np.floor(prev)); f = prev - k0
            Q = prof[g][:-1] * (1.0 - f) + prof[g][1:] * f
            sad = []
            for d in range(-TRK_HALF, TRK_HALF + 1):
                idx = np.clip(off0 + ii + k0 + d, 0, ncp - 2)
                sad.append(float(np.abs(Q[idx] - Rf).sum()))
            j = 0
            for q in range(1, len(sad)):
                if sad[q] < sad[j]: j = q
            off = 0.0
            if 0 < j < len(sad) - 1:
                den = sad[j - 1] - 2 * sad[j] + sad[j + 1]
                if den > 1e-9:
                    off = min(0.5, max(-0.5, 0.5 * (sad[j - 1] - sad[j + 1]) / den))
            fine[g] = prev + (j - TRK_HALF) + off
            prev = fine[g]
            g += step
    fm = np.empty(ng)
    for g in range(ng):
        v = sorted(fine[max(0, g - 1):g + 2])
        fm[g] = v[1] if len(v) == 3 else 0.5 * (v[0] + v[-1])
    out = np.empty(h, np.int64)
    for y in range(h):
        t = (y - 0.5 * TRK_ROWS) / TRK_ROWS
        g0 = int(np.floor(t)); f = t - g0
        if g0 < 0: g0, f = 0, 0.0
        if g0 >= ng - 1: g0, f = ng - 1, 0.0
        g1 = min(ng - 1, g0 + 1)
        out[y] = eref + int(np.floor((fm[g0] * (1.0 - f) + fm[g1] * f) * 256.0 + 0.5))
    return out, eref

def detect_v(s16, edges, P, res, act_x0, act_x1, vinfo=None, vbs=None, side='L', pn=27):
    """晶片邊的轉換區（暗帶、細紋帶、亮線、dummy 欄、點狀帶…）：每一層沿掃描方向都有自己的重複距離（實測暗帶 7.0、細紋帶 9.0、
    dummy 欄 18.25 px；均勻的層任何距離都可以）。每一欄自己找「上下最像」的距離 L，和同欄上下 1、2、3 個 L 比
    （先依次像素追蹤的蛇行軌跡拉直；三組上下成對平均取中位數）。下限隨該欄的上下差調整。找不到像樣距離的欄不檢。"""
    h, w = s16.shape
    nb = len(edges)
    t0s = [e[0] for e in edges]; t1s = [e[1] for e in edges]
    inner = t1s if side == 'L' else t0s
    lagmax = VLAG_MAX_Q8 >> 8
    if h < 8 * lagmax:
        return
    ec = coarse_traj_q8(inner, h)
    wd = min(max(t1s[b] - t0s[b] for b in range(nb)), V_MAXW_P * pn)
    er0 = int(ec[h // 2]) >> 8
    if side == 'L':
        xa, xb = er0 - wd - GUARD - 1, er0 + GUARD + 2
    else:
        xa, xb = er0 - GUARD - 1, er0 + wd + GUARD + 2
    xa = max(xa, 1); xb = min(xb, w - 3)
    if xb - xa < 4:
        return
    eq, eref = fine_track_q8(s16, xa, xb, ec)
    nc = xb - xa + 1
    # 拉直後的欄帶（整數，灰階 ×4096）：每列取 x + (e(y) − e_ref)，Q8 小數、線性內插
    posq = (np.arange(xa, xb + 1, dtype=np.int64)[None, :] << 8) + (eq - eref)[:, None]
    posq = np.clip(posq, 0, (w - 2) << 8)
    i0 = posq >> 8; a8 = posq & 255
    rr = np.arange(h)[:, None]
    st = s16[rr, i0].astype(np.int64) * (256 - a8) + s16[rr, i0 + 1].astype(np.int64) * a8
    xo = (posq + 128) >> 8                                       # 寫回的原圖欄（最近像素）
    def at(lag_q8, k, cols):
        yq = (np.arange(h, dtype=np.int64) << 8) + k * lag_q8
        bad = (yq < 0) | (yq > ((h - 2) << 8))
        yq = np.clip(yq, 0, (h - 2) << 8)
        j0 = yq >> 8; b8 = (yq & 255)[:, None]
        return (st[j0][:, cols] * (256 - b8) + st[j0 + 1][:, cols] * b8) >> 8, bad
    # ① 每欄找上下重複距離
    nr = (h - lagmax - 2 + V_ROWSTEP - 1) // V_ROWSTEP
    rows = np.arange(nr, dtype=np.int64) * V_ROWSTEP
    chunk = (np.arange(nr, dtype=np.int64) * V_CHUNKS) // nr
    cnt = np.bincount(chunk, minlength=V_CHUNKS).astype(np.int64)
    lags = np.arange(VLAG_MIN_Q8, VLAG_MAX_Q8 + 1, VLAG_STEP_Q8, dtype=np.int64)
    D = np.empty((len(lags), nc), np.int64)
    for li, lq in enumerate(lags):
        yq = (rows << 8) + lq
        j0 = yq >> 8; b8 = (yq & 255)[:, None]
        v = (st[j0] * (256 - b8) + st[j0 + 1] * b8) >> 8
        df = np.abs(st[rows] - v)
        cm = np.stack([df[chunk == c].sum(axis=0) // max(int(cnt[c]), 1) for c in range(V_CHUNKS)])
        cm.sort(axis=0)
        D[li] = (cm[V_CHUNKS // 2 - 1] + cm[V_CHUNKS // 2]) // 2
    lvl = st[rows].sum(axis=0) // nr + 8 * 4096
    dmin = D.min(axis=0)
    okl = D * 100 <= dmin[None, :] * 115
    li_best = (len(lags) - 1) - np.argmax(okl[::-1], axis=0)      # 差不多的裡面取最大的距離（大缺陷才不會自己跟自己比）
    lag_c = lags[li_best]; d_c = D[li_best, np.arange(nc)]
    valid = d_c * 100 <= V_MAXD_PCT * lvl
    if vinfo is not None:
        vinfo['py'] = float(np.median(lag_c)) / 256.0; vinfo['strip'] = (xa, xb)
        vinfo['lags'] = [(xa + i, float(lag_c[i]) / 256.0, round(float(100.0 * d_c[i] / lvl[i]), 1)) for i in range(0, nc, 8)]
        vinfo['nvalid'] = int(valid.sum()); vinfo['ncol'] = nc
    # ② 用各欄自己的距離做上下比
    dark = np.zeros(st.shape, bool); bright = np.zeros(st.shape, bool)
    rq = int(round(P['r'] * 1024)); kq = int(round(P['k'] * 16))
    fl_c = np.maximum(P['floor'] * 4096, (V_KD_Q4 * d_c) >> 4)
    for lq in np.unique(lag_c[valid]):
        cols = np.nonzero(valid & (lag_c == lq))[0]
        ms, av = [], []
        for kk in (1, 2, 3):
            u, b1 = at(int(lq), -kk, cols); d, b2 = at(int(lq), kk, cols)
            av.append(~(b1 | b2)); ms.append((u + d) >> 1)
        m1, m2, m3 = ms
        mx = np.maximum(m1, np.maximum(m2, m3)); mn = np.minimum(m1, np.minimum(m2, m3))
        ref = m1 + m2 + m3 - mx - mn
        sp = mx - mn + 4096
        # 影像最上 / 最下：第 3 組取不到（離邊界 2–3 個距離）→ 用前兩組的平均；連第 2 組都取不到 → 不檢
        two = (av[0] & av[1] & ~av[2])[:, None]
        ref = np.where(two, (m1 + m2) >> 1, ref)
        sp = np.where(two, np.abs(m1 - m2) + 4096, sp)
        okr = (av[0] & av[1])[:, None]
        c = st[:, cols]
        dd = ref - c; db = c - ref
        base = ref + 8 * 4096
        fl = fl_c[cols][None, :]
        dk = (dd >= fl) & (dd * 1024 >= rq * base) & (dd * 16 >= kq * sp) & okr
        dark[:, cols] = dk
        bright[:, cols] = (db >= fl) & (db * 1024 >= rq * base) & (db * 16 >= kq * sp) & okr & ~dk
    # 寫回原座標：只寫該段的轉換區 [t0 − G, t1 + G]、而且在 zone 輸出範圍內
    bidx = np.minimum(np.arange(h) // BAND, nb - 1)
    lo_b = np.array(t0s)[bidx] - GUARD; hi_b = np.array(t1s)[bidx] + GUARD
    inz = (xo >= max(act_x0, 2)) & (xo < min(act_x1, w - 2)) & (xo >= lo_b[:, None]) & (xo <= hi_b[:, None])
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
                bxe = act_x0 if E[3] == 'L' else act_x1
                detect_v(s16, E[0], P, res, act_x0, act_x1, vi, E[2], E[3], int(p[min(max(bxe, 0), w - 1)] >> 16) + 1)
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
