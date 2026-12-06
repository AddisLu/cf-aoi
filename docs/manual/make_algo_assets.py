#!/usr/bin/env python3
"""
make_algo_assets — 產生「演算法說明.html」用的真實影像小圖與量測數據（2026-12-06）

  python3 make_algo_assets.py [--images "~/Addis/test image"] [--proto-dir <含 edge_dyn*.py 的資料夾>] [--pitch-dir <pitch_table 輸出>]

輸出到 docs/manual/algo_assets/：*.png / *.jpg（從 L8A 測試影像裁的小圖）＋ data.json（量測數字，build_algo.py 會讀）。
所有數字都是這支程式當場從影像量出來的；植入檢出率、CUDA 實測速度等「評測結果」寫在 build_algo.py（來源見該檔註解）。
追邊用 tools/eval/edge_dyn_proto.py 的 find_side（CPU 原型；CUDA 版實作中）。
"""
import argparse
import importlib
import json
import os
import sys
from concurrent.futures import ProcessPoolExecutor

import cv2
import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.join(HERE, "algo_assets")
G = "T550QVN10_TGT_G"
PS = "T550QVN10_TGT_PS"
A = None          # argparse 結果（子行程也要用 → 模組層）
ED = None         # edge_dyn 原型模組


def load(model, ccd, s):
    p = os.path.join(os.path.expanduser(A.images), model, ccd, "%s_Origin%06d.tif" % (ccd, s))
    im = cv2.imread(p, cv2.IMREAD_UNCHANGED)
    if im is None:
        raise SystemExit("讀不到影像：" + p)
    return im if im.ndim == 2 else cv2.cvtColor(im, cv2.COLOR_BGR2GRAY)


def stretch(c, lo_p=0.5, hi_p=99.5):
    lo, hi = np.percentile(c, lo_p), np.percentile(c, hi_p)
    hi = max(hi, lo + 1)
    return np.clip((c.astype(np.float32) - lo) * (255.0 / (hi - lo)), 0, 255).astype(np.uint8), float(lo), float(hi)


def save_png(name, img):
    cv2.imwrite(os.path.join(OUT, name), img, [cv2.IMWRITE_PNG_COMPRESSION, 9])


def proto():
    global ED
    if ED is None:
        sys.path.insert(0, os.path.expanduser(A.proto_dir))
        try:
            ED = importlib.import_module("edge_dyn")
        except ImportError:
            ED = importlib.import_module("edge_dyn_proto")
    return ED


def frac_shift(blk, xs, shift):
    xb = xs + shift
    i0 = np.floor(xb).astype(int)
    a = (xb - i0).astype(np.float32)
    return blk[:, i0] * (1 - a) + blk[:, i0 + 1] * a


def e_profile(f, x0, x1, y0, pitch, inward):
    """E(x) = 64 列內 |f(x) − f(x 往內一個週期)| 的中位數（灰階），與該段欄平均亮度。"""
    blk = f[y0:y0 + 64]
    xs = np.arange(x0, x1, dtype=np.float32)
    e = np.median(np.abs(blk[:, x0:x1] - frac_shift(blk, xs, inward * pitch)), axis=0)
    return [round(float(v), 2) for v in e], [round(float(v), 1) for v in blk[:, x0:x1].mean(axis=0)]


def track(args):
    """一張影像、一個 zone 邊：回傳每段（64 列）的 (t0, t1)（整張影像座標）；沒找到邊 → None。"""
    model, ccd, s, bx, side, pitch = args
    ed = proto()
    im = load(model, ccd, s)
    m = 170
    W = im.shape[1]
    if side == "L":
        nx0, nx1 = max(0, bx - m), min(W, bx + 8 * 27 + 40)
        a0 = bx - nx0
    else:
        nx0, nx1 = max(0, bx - 8 * 27 - 40), min(W, bx + m)
        a0 = bx - nx0
    s16 = ed.prep16(im[:, nx0:nx1])
    p = np.full(nx1 - nx0, int(round(pitch * 65536)), np.int64)
    r = ed.find_side(s16, p, a0, side)
    if not r:
        return s, None
    return s, [(int(t0 + nx0), int(t1 + nx0)) for t0, t1 in r[0]]


def main():
    global A
    ap = argparse.ArgumentParser()
    ap.add_argument("--images", default="~/Addis/test image")
    ap.add_argument("--proto-dir", default=os.path.join(HERE, "..", "..", "tools", "eval"))
    ap.add_argument("--pitch-dir", default="", help="pitch_table.py 的輸出資料夾（G.json / PS.json / T320.json）；沒給就沿用 data.json 既有的")
    ap.add_argument("--col-dir", default="", help="逐欄固定圖樣表（AB_G_IPnn.npy / AB_PS_IPnn.npy）所在的資料夾")
    ap.add_argument("--part", type=int, default=0, help="2 = 只重算第二批（取樣相位、逐欄偏差、晶片邊分層、蛇行、雜訊地圖）")
    A = ap.parse_args()
    os.makedirs(OUT, exist_ok=True)
    dj = os.path.join(OUT, "data.json")
    D = json.load(open(dj, encoding="utf-8")) if os.path.exists(dj) else {}
    if A.part == 2:
        extra2(D)
        json.dump(D, open(dj, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
        print("第二批完成：", {k: (v if not isinstance(v, (list, dict)) else "…") for k, v in D["phase"].items()})
        print("分層：", [(l["name"], l["mean"], l["dist"], l["res"], l["res185"]) for l in D["layers"]["layers"]])
        print("逐欄：", {c: {k: v for k, v in e.items() if not isinstance(v, list)} for c, e in D.get("colcal", {}).items()})
        print("蛇行：前 8 段", D["snake"]["shift"][:8], "中段", D["snake"]["shift"][76:80], "後 8 段", D["snake"]["shift"][-8:])
        print("雜訊地圖：", {k: v for k, v in D.get("noise_map", {}).items()})
        return

    # ── 1. 週期表（跑一片量出來的；pitch_table.py）
    if A.pitch_dir:
        pt = {}
        for key, fn in (("TGT_G", "G.json"), ("TGT_PS", "PS.json"), ("T320", "T320.json")):
            f = os.path.join(os.path.expanduser(A.pitch_dir), fn)
            if os.path.exists(f):
                pt[key] = {c: dict(knots_x=e["knots_x"], pitch=e["pitch"], fit=e["fit"], width=e["width"], std_px=e["std_px"])
                           for c, e in json.load(open(f)).items()}
        D["pitch_tables"] = pt
    pt = D.get("pitch_tables", {})

    def table_pitch(key, ccd, x, default):
        e = pt.get(key, {}).get(ccd)
        if not e:
            return default
        t = x / e["width"]
        return e["fit"][0] * t * t + e["fit"][1] * t + e["fit"][2]

    # ── 2. 暗角：整張縮圖 + 欄亮度曲線 + 逐欄平場（模擬）
    vig = {}
    for ccd, s in (("IP03", 12), ("IP02", 12), ("IP05", 12), ("IP08", 22)):
        im = load(G, ccd, s)
        col = im.mean(axis=0)
        k = 261                                                   # 約 10 個週期的移動平均 → 去掉圖樣，只留亮度包絡
        env = np.convolve(np.pad(col, k // 2, mode="edge"), np.ones(k) / k, mode="valid")
        mid = float(env[len(env) // 2 - 400:len(env) // 2 + 400].mean())
        vig[ccd] = dict(slice=s, env=[round(float(v), 1) for v in env[::32]], step=32, mid=round(mid, 1),
                        left=round(float(env[:200].mean()), 1), right=round(float(env[-200:].mean()), 1),
                        peak=round(float(env.max()), 1), min=round(float(env.min()), 1))
        if ccd == "IP03":
            th = cv2.resize(im, (816, 500), interpolation=cv2.INTER_AREA)
            scale = 255.0 / max(float(np.percentile(th, 99.8)), 1)
            cv2.imwrite(os.path.join(OUT, "thumb_ip03.jpg"), np.clip(th * scale, 0, 255).astype(np.uint8), [cv2.IMWRITE_JPEG_QUALITY, 72])
            gain = (np.median(env) / np.maximum(env, 1.0)).astype(np.float32)
            flat = np.clip(im.astype(np.float32) * gain[None, :], 0, 255)
            th2 = cv2.resize(flat, (816, 500), interpolation=cv2.INTER_AREA)
            cv2.imwrite(os.path.join(OUT, "flat_ip03.jpg"), np.clip(th2 * scale, 0, 255).astype(np.uint8), [cv2.IMWRITE_JPEG_QUALITY, 72])
            col2 = flat.mean(axis=0)
            env2 = np.convolve(np.pad(col2, k // 2, mode="edge"), np.ones(k) / k, mode="valid")
            vig[ccd]["env_flat"] = [round(float(v), 1) for v in env2[::32]]
    D["vignette"] = vig

    # ── 3. 邊緣與正常圖樣的小圖
    crops = {}
    for name, model, ccd, s, x0, y0, w, h in (("edge_ip01_s22", G, "IP01", 22, 3480, 3000, 320, 160),
                                               ("edge_ip08_s27", G, "IP08", 27, 6700, 3000, 320, 160),
                                               ("band_ip02_s4", G, "IP02", 4, 7620, 2000, 320, 160),
                                               ("pattern_ip04_s22", G, "IP04", 22, 4000, 2400, 260, 150)):
        im = load(model, ccd, s)
        c, lo, hi = stretch(im[y0:y0 + h, x0:x0 + w])
        save_png(name + ".png", c)
        crops[name] = dict(model=model, ccd=ccd, slice=s, x0=x0, y0=y0, w=w, h=h, gray_lo=lo, gray_hi=hi,
                           col_mean=[round(float(v), 1) for v in im[:, x0:x0 + w].mean(axis=0)[::4]])
    # 正常圖樣那張：X / Y 週期（X 用週期表；Y 用同欄相隔 3 個週期的差最小）
    im = load(G, "IP04", 22)
    f = cv2.GaussianBlur(im.astype(np.float32), (3, 3), 0)
    crops["pattern_ip04_s22"]["pitch_x"] = round(table_pitch("TGT_G", "IP04", 4130, 25.84), 3)
    crops["pattern_ip04_s22"]["pitch_y"] = round(proto().est_py(f[:, 4000:4064] * 16.0), 2)
    D["crops"] = crops

    # ── 4. 週期中斷量 E 的實測輪廓（真晶片邊 / 配方分段 / 縱向暗帶 / 暗區淡邊）
    prof = {}
    for name, ccd, s, bx, inward, y0, pd in (("ip01_edge", "IP01", 22, 3618, +1, 3008, 25.70), ("ip04_seg", "IP04", 22, 1098, +1, 2000, None),
                                              ("ip02_band", "IP02", 4, 7830, -1, 2000, None), ("ip08_edge", "IP08", 27, 6886, -1, 3008, None)):
        im = load(G, ccd, s)
        f = cv2.GaussianBlur(im.astype(np.float32), (3, 3), 0)
        pitch = pd or table_pitch("TGT_G", ccd, bx, 25.8)
        x0, x1 = bx - 150, bx + 150
        e, c = e_profile(f, x0, x1, y0, pitch, inward)
        prof[name] = dict(ccd=ccd, slice=s, bx=bx, x0=x0, y0=y0, pitch=round(pitch, 3), inward=inward, e=e, lvl=c)
    D["e_profiles"] = prof

    # ── 5. 追邊：IP01 晶片左邊逐張、逐段位置（面板歪斜 + 蛇行）；IP08 右邊
    jobs = [(G, "IP01", s, 3564 if s <= 14 else 3618, "L", 25.70) for s in range(1, 29) if s not in (14, 15)]
    jobs += [(G, "IP08", s, 6707 if s <= 14 else 6886, "R", 25.82) for s in (8, 22, 25, 27)]
    with ProcessPoolExecutor(max_workers=10) as ex:
        res = list(ex.map(track, jobs))
    tr = {"IP01": {}, "IP08": {}}
    for j, (s, e) in zip(jobs, res):
        tr[j[1]][str(s)] = e
    D["edge_track"] = tr

    # ── 6. 真缺陷小圖（標準答案 tier A）＋ 其中一顆的 RowStat 實際數字
    truth_dir = os.path.join(HERE, "..", "..", "tools", "autotune", "truth")
    tcrops = []
    for model in (G, PS):
        for t in json.load(open(os.path.join(truth_dir, model + ".json"), encoding="utf-8"))["defects"]:
            if not (t.get("label") and t.get("tier") == "A"):
                continue
            im = load(model, t["ccd"], t["slice"])
            H, W = im.shape
            r = 28
            x0, y0 = min(max(t["x"] - r, 0), W - 2 * r), min(max(t["y"] - r, 0), H - 2 * r)
            c, lo, hi = stretch(im[y0:y0 + 2 * r, x0:x0 + 2 * r], 1, 99.9)
            name = "truth_%s_%s_s%d_%d_%d.png" % ("G" if model == G else "PS", t["ccd"], t["slice"], t["x"], t["y"])
            save_png(name, c)
            tcrops.append(dict(file=name, model=model, ccd=t["ccd"], slice=t["slice"], x=t["x"], y=t["y"], src=t.get("src", "")))
    D["truth_crops"] = tcrops

    # 一顆真缺陷：同列 6 個鄰點的實際灰階（3×3 二項式平滑後）
    t = dict(ccd="IP04", slice=27, x=5894, y=725)
    im = load(G, t["ccd"], t["slice"])
    f = cv2.GaussianBlur(im.astype(np.float32), (3, 3), 0)
    p = table_pitch("TGT_G", t["ccd"], t["x"], 25.84)
    best = None
    for y in range(t["y"] - 6, t["y"] + 7):
        for x in range(t["x"] - 6, t["x"] + 7):
            nb = []
            for k in (-3, -2, -1, 1, 2, 3):
                xb = x + k * p
                i0 = int(np.floor(xb)); a = xb - i0
                nb.append(float(f[y, i0] * (1 - a) + f[y, i0 + 1] * a))
            sv = sorted(nb)
            c = float(f[y, x])
            d = max(sv[1] - c, c - sv[4])
            if best is None or d > best["d"]:
                best = dict(x=x, y=y, c=round(c, 1), nb=[round(v, 1) for v in nb], sorted=[round(v, 1) for v in sv], d=round(d, 1),
                            pol="dark" if sv[1] - c > c - sv[4] else "bright", med=round(0.5 * (sv[2] + sv[3]), 1), spread=round(sv[4] - sv[1], 1))
    best["pitch"] = round(p, 3)
    x0, y0, w, h = best["x"] - 110, best["y"] - 22, 220, 44
    c, lo, hi = stretch(im[y0:y0 + h, x0:x0 + w], 0.5, 99.9)
    save_png("rowstat_example.png", c)
    best["crop"] = dict(x0=x0, y0=y0, w=w, h=h)
    best.update(ccd=t["ccd"], slice=t["slice"])
    D["rowstat_example"] = best

    # ── 7. 3D 頁用的原始灰階（base64 的 uint8；3×3 二項式平滑後四捨五入）
    import base64
    d3 = {}
    # (a) 真缺陷附近的高度場：同列 ±3 個週期都在範圍內
    hw, hh = 106, 20
    x0, y0 = best["x"] - hw, best["y"] - hh
    patch = np.clip(np.rint(f[y0:y0 + 2 * hh, x0:x0 + 2 * hw]), 0, 255).astype(np.uint8)
    d3["defect"] = dict(w=2 * hw, h=2 * hh, x0=x0, y0=y0, cx=best["x"] - x0, cy=best["y"] - y0, pitch=best["pitch"],
                        ccd=best["ccd"], slice=best["slice"], nb=best["nb"], c=best["c"], b64=base64.b64encode(patch.tobytes()).decode())
    # (d) 晶片邊三區：IP01 第 22 張
    im = load(G, "IP01", 22)
    fz = cv2.GaussianBlur(im.astype(np.float32), (3, 3), 0)
    zx0, zy0, zw, zh = 3520, 3008, 224, 128
    patch = np.clip(np.rint(fz[zy0:zy0 + zh, zx0:zx0 + zw]), 0, 255).astype(np.uint8)
    e22 = tr["IP01"]["22"]
    d3["zones"] = dict(w=zw, h=zh, x0=zx0, y0=zy0, roi_x=3618, pitch_x=25.70, pitch_y=crops["pattern_ip04_s22"]["pitch_y"],
                       bands=[dict(y0=b * 64, t0=e22[b][0], t1=e22[b][1]) for b in range(zy0 // 64, (zy0 + zh) // 64)],
                       b64=base64.b64encode(patch.tobytes()).decode())
    D["three"] = d3

    # ── 8. 追邊動畫用的長條（5 段 × 64 列）與每段追到的邊
    sx0, sy0, sw, sh = 3540, 2880, 176, 320
    c, lo, hi = stretch(im[sy0:sy0 + sh, sx0:sx0 + sw])
    save_png("scan_ip01_s22.png", c)
    D["scan"] = dict(x0=sx0, y0=sy0, w=sw, h=sh, ccd="IP01", slice=22,
                     bands=[dict(b=b, t0=e22[b][0], t1=e22[b][1]) for b in range(sy0 // 64, (sy0 + sh) // 64)])

    extra2(D)
    json.dump(D, open(dj, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    tot = sum(os.path.getsize(os.path.join(OUT, f)) for f in os.listdir(OUT))
    print("完成 → %s（%d 個檔，%.0f KB）" % (OUT, len(os.listdir(OUT)), tot / 1024))
    print("暗角：", {c: (v["left"], v["mid"], v["right"], v["peak"]) for c, v in vig.items()})
    print("追邊 IP01：", {s: (e[0], e[len(e) // 2], e[-1]) if e else None for s, e in tr["IP01"].items()})
    print("追邊 IP08：", {s: (e[0], e[len(e) // 2], e[-1]) if e else None for s, e in tr["IP08"].items()})
    print("RowStat 例子：", best)
    print("圖樣週期：", crops["pattern_ip04_s22"]["pitch_x"], crops["pattern_ip04_s22"]["pitch_y"])



# ══════════════════════════════════════════════════ 第二批（2026-12-06 晚）：取樣相位、逐欄偏差、晶片邊分層、蛇行次像素、雜訊地圖
def _fit_pitch(e, x):
    t = np.asarray(x, np.float64) / e["width"]
    return e["fit"][0] * t * t + e["fit"][1] * t + e["fit"][2]


def extra2(D):
    import base64
    ps_fix = os.path.join(os.path.expanduser(A.pitch_dir), "PS_fix.json") if A.pitch_dir else ""
    if ps_fix and os.path.exists(ps_fix):
        D["pitch_ps"] = {c: dict(fit=e["fit"], width=e["width"]) for c, e in json.load(open(ps_fix)).items() if c in ("IP05", "IP09", "IP03")}
    PP = D.get("pitch_ps", {})

    # ── 9. 取樣相位：TGT_PS IP05 第 12 張，圖樣內部殘留的小亮點
    c, sl = "IP05", 12
    im = load(PS, c, sl)
    f = cv2.GaussianBlur(im.astype(np.float32), (3, 3), 0)
    X0, X1, Y0, Y1 = 2600, 5400, 1200, 3800
    e = PP[c]
    pcol = _fit_pitch(e, np.arange(e["width"]))
    xs = np.arange(X0, X1, dtype=np.float64)
    blk = f[Y0:Y1]
    nb = []
    for k in (-3, -2, -1, 1, 2, 3):
        xb = xs + k * pcol[X0:X1]
        i0 = np.floor(xb).astype(int); a = (xb - i0).astype(np.float32)
        nb.append(blk[:, i0] * (1 - a) + blk[:, i0 + 1] * a)
    nb = np.sort(np.stack(nb, 0), axis=0)
    cc = blk[:, X0:X1]
    db = cc - nb[4]
    med = 0.5 * (nb[2] + nb[3]); spr = nb[4] - nb[1]
    floor = 5
    mask = ((db >= floor) & (db >= 0.10 * (med + 8)) & (db >= 2.0 * (spr + 1))).astype(np.uint8)
    del nb
    n, lab, st, cen = cv2.connectedComponentsWithStats(mask, connectivity=8)
    cand = [(int(st[i][0] + X0), int(st[i][1] + Y0), int(st[i][2]), int(st[i][3]), int(st[i][4])) for i in range(1, n) if st[i][4] >= 2]
    phase = np.cumsum(1.0 / pcol)
    cx = np.array([x + w / 2.0 for x, y, w, h, s_ in cand])
    hist4 = np.histogram((phase[np.clip(cx.astype(int), 0, len(phase) - 1)] / 4.0) % 1.0, bins=16)[0].tolist() if len(cand) else [0] * 16
    shapes = {}
    for x, y, w, h, s_ in cand:
        shapes["%dx%d" % (w, h)] = shapes.get("%dx%d" % (w, h), 0) + 1
    ph = dict(ccd=c, slice=sl, region=[X0, Y0, X1, Y1], floor=floor, n=len(cand), hist4=hist4, shapes=shapes,
              pitch=round(float(pcol[(X0 + X1) // 2]), 3))
    if cand:
        # 挑最亮的一顆：沿同一列往左右各 8 個週期取小圖，看每一格的小亮點有多亮
        best = max(cand, key=lambda q: float(db[q[1] - Y0:q[1] - Y0 + q[3], q[0] - X0:q[0] - X0 + q[2]].max()))
        sub = db[best[1] - Y0:best[1] - Y0 + best[3], best[0] - X0:best[0] - X0 + best[2]]
        iy, ix = np.unravel_index(int(sub.argmax()), sub.shape)
        xc, yc = best[0] + ix, best[1] + iy
        p0 = float(pcol[xc])
        ks = list(range(-8, 9))
        R = 5
        tiles, peaks, offs, cen_v = [], [], [], []
        for k in ks:
            xf = xc + k * p0
            xi = int(round(xf))
            t = im[yc - R:yc + R + 1, xi - R:xi + R + 1]
            tiles.append(t)
            peaks.append(float(im[yc - 1:yc + 2, xi - 1:xi + 2].max()))
            cen_v.append(round(float(f[yc, xi]), 1))
            offs.append(round(float(xf - xi), 2))
        strip = np.concatenate(tiles, axis=1)
        lo, hi = float(np.percentile(strip, 1)), float(strip.max())
        save_png("phase_tiles.png", np.clip((strip.astype(np.float32) - lo) * 255.0 / max(hi - lo, 1), 0, 255).astype(np.uint8))
        # 取樣相位否決用的成對平均：第 4–8 格
        def at(k):
            xb = xc + k * p0; i0 = int(np.floor(xb)); a = xb - i0
            return float(f[yc, i0] * (1 - a) + f[yc, i0 + 1] * a)
        cval = float(f[yc, xc])
        nb6 = sorted(at(k) for k in (-3, -2, -1, 1, 2, 3))
        pairs = [round(0.5 * (at(-k) + at(k)), 1) for k in (4, 5, 6, 7, 8)]
        ph.update(x=int(xc), y=int(yc), p=round(p0, 3), ks=ks, peaks=peaks, cen=cen_v, offs=offs, tile=2 * R + 1,
                  c=round(cval, 1), hi2=round(nb6[4], 1), d=round(cval - nb6[4], 1), pairs=pairs)
        # 一段連續的真實影像（9 格）
        w9 = int(round(8.6 * p0))
        cr, lo, hi = stretch(im[yc - 14:yc + 15, xc - int(4.3 * p0):xc - int(4.3 * p0) + w9], 0.5, 99.9)
        save_png("phase_strip.png", cr)
        ph["strip"] = dict(x0=int(xc - int(4.3 * p0)), y0=int(yc - 14), w=w9, h=29)
    D["phase"] = ph

    # ── 10. 逐欄固定圖樣：主線量好的增益表（scratchpad/cfar/G_<型號>_<台>.npy；兩個型號各自量）
    if A.col_dir:
        cd = os.path.expanduser(A.col_dir)
        col = {}
        for ccd in ("IP05", "IP03"):
            fg, fp = os.path.join(cd, "G_G_%s.npy" % ccd), os.path.join(cd, "G_PS_%s.npy" % ccd)
            if not (os.path.exists(fg) and os.path.exists(fp)):
                continue
            g, p_ = np.load(fg), np.load(fp)
            ok = (g != 1.0) & (p_ != 1.0)
            xa, xb = 3000, 3360
            col[ccd] = dict(x0=xa, gain_g=[round(float(v), 4) for v in g[xa:xb]], gain_ps=[round(float(v), 4) for v in p_[xa:xb]],
                            corr=round(float(np.corrcoef(g[ok], p_[ok])[0, 1]), 3), std=round(float(g[ok].std()), 4),
                            gmax=round(float(g[ok].max()), 3), gmin=round(float(g[ok].min()), 3), n_ok=int(ok.sum()))
        D["colcal"] = col

    # ── 11. 晶片邊分層：TGT_PS IP09 第 5 張 X 2130–2550
    im = load(PS, "IP09", 5)
    f = cv2.GaussianBlur(im.astype(np.float32), (3, 3), 0)
    x0, x1, ya, yb = 2130, 2550, 2400, 2656
    cr, lo, hi = stretch(im[ya:ya + 150, x0:x1])
    save_png("layers_ip09.png", cr)
    blk = f[ya - 40:yb + 40, x0:x1]
    ys = np.arange(40, blk.shape[0] - 40)

    def Rv(d):
        def at(yy):
            i = np.floor(yy).astype(int); a = (yy - i)[:, None]
            return blk[i] * (1 - a) + blk[i + 1] * a
        return np.abs(blk[ys] - 0.5 * (at(ys - d) + at(ys + d))).mean(axis=0)
    ds = np.arange(3, 26.01, 0.25)
    RR = np.array([Rv(d) for d in ds])
    mean = blk[ys].mean(axis=0)
    rel = RR / (mean[None, :] + 8.0)
    inr = ds >= 6
    small = np.array([ds[inr][np.nonzero(rel[inr, j] <= 1.15 * rel[inr, j].min())[0][0]] for j in range(rel.shape[1])])
    layers = [("空白", 2130, 2178), ("暗帶", 2178, 2313), ("細紋帶", 2313, 2378), ("亮線", 2378, 2384), ("dummy 欄", 2384, 2412), ("圖樣", 2412, 2550)]   # 由欄亮度與截圖判讀
    lay = []
    for name, a, b in layers:
        sl_ = slice(a - x0 + 2, b - x0 - 2) if b - a > 8 else slice(a - x0, b - x0)
        lay.append(dict(name=name, x0=a, x1=b, mean=round(float(mean[sl_].mean()), 1), dist=float(np.median(small[sl_])),
                        res=round(float(100 * np.median(rel[inr][:, sl_].min(axis=0))), 1), res185=round(float(100 * np.median(Rv(18.5)[sl_] / (mean[sl_] + 8))), 1)))
    demo = {}
    for name, xx in (("暗帶", 2240), ("細紋帶", 2345), ("dummy 欄", 2398), ("圖樣", 2460)):
        demo[name] = dict(x=xx, d=[float(v) for v in ds], r=[round(float(100 * v), 2) for v in rel[:, xx - x0]])
    cr2, lo, hi = stretch(im[ya:ya + 96, 2333:2357], 1, 99.5)
    save_png("layers_col.png", cr2)
    patch = np.clip(np.rint(f[ya:ya + 88, x0:x1]), 0, 255).astype(np.uint8)
    D["layers"] = dict(ccd="IP09", slice=5, x0=x0, x1=x1, y0=ya, h=150, layers=lay, col_mean=[round(float(v), 1) for v in mean],
                       small=[float(v) for v in small], res=[round(float(100 * v), 2) for v in rel[inr].min(axis=0)], demo=demo,
                       col_crop=dict(x0=2333, y0=ya, w=24, h=96), hf=dict(w=x1 - x0, h=88, b64=base64.b64encode(patch.tobytes()).decode()))

    # ── 12. 蛇行次像素：IP09 第 5 張，每 32 列用轉換區的橫向輪廓對位
    xa, xb = 2150, 2450
    H = f.shape[0]
    nb32 = H // 32
    prof = np.array([f[b * 32:(b + 1) * 32, xa:xb].mean(axis=0) for b in range(nb32)])
    ref = prof[nb32 // 2]
    sh = []
    for b in range(nb32):
        best, sc = 0, []
        for s_ in range(-24, 25):
            a = prof[b][max(0, s_) + 24:len(ref) - 24 + min(0, s_) + (24 if s_ <= 0 else 24) - 24] if False else None
            lo_, hi_ = 24, len(ref) - 24
            seg = prof[b][lo_ + s_:hi_ + s_]
            sc.append(-float(np.abs(seg - ref[lo_:hi_]).mean()))
        j = int(np.argmax(sc))
        off = 0.0
        if 0 < j < len(sc) - 1:
            den = sc[j - 1] - 2 * sc[j] + sc[j + 1]
            off = 0.5 * (sc[j - 1] - sc[j + 1]) / den if den < 0 else 0.0
        sh.append(round(j - 24 + off, 2))
    sh64 = [int(round(float(np.median(sh[b:b + 2])))) for b in range(0, nb32 - 1, 2)]
    D["snake"] = dict(ccd="IP09", slice=5, step=32, shift=sh, shift64=sh64, x_ref=[xa, xb])

    # ── 13. 雜訊地圖（示意計算）：T320 IP22 第 15 張，每 64×64 區塊「同列隔一個週期相減」的穩健標準差
    try:
        im = load("T320XVN04_XG_PS", "IP22", 15)
        f = cv2.GaussianBlur(im.astype(np.float32), (3, 3), 0)
        p_ = 41.4
        xs = np.arange(0, f.shape[1] - 48, dtype=np.float32)
        xb_ = xs + p_
        i0 = np.floor(xb_).astype(int); a = xb_ - i0
        dif = f[:, :len(xs)] - (f[:, i0] * (1 - a) + f[:, i0 + 1] * a)
        by, bx = dif.shape[0] // 64, dif.shape[1] // 64
        m = np.zeros((by, bx), np.float32)
        for j in range(by):
            row = np.abs(dif[j * 64:(j + 1) * 64, :bx * 64]).reshape(64, bx, 64)
            m[j] = 1.4826 * np.median(row.transpose(1, 0, 2).reshape(bx, -1), axis=1) / 1.414
        th = cv2.resize(im, (408, 250), interpolation=cv2.INTER_AREA)
        cv2.imwrite(os.path.join(OUT, "noise_t320_thumb.jpg"), np.clip(th * (255.0 / max(float(np.percentile(th, 99.8)), 1)), 0, 255).astype(np.uint8), [cv2.IMWRITE_JPEG_QUALITY, 72])
        save_png("noise_t320_map.png", np.clip(m * (255.0 / 8.0), 0, 255).astype(np.uint8))
        D["noise_map"] = dict(model="T320XVN04_XG_PS", ccd="IP22", slice=15, bx=bx, by=by, vmax=8.0,
                              p10=round(float(np.percentile(m, 10)), 2), p50=round(float(np.percentile(m, 50)), 2), p90=round(float(np.percentile(m, 90)), 2), mx=round(float(m.max()), 1))
    except SystemExit:
        pass
    return D

if __name__ == "__main__":
    main()
