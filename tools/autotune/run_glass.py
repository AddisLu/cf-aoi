#!/usr/bin/env python3
"""
run_glass — 整片玻璃（多台 CCD）自動調參：每台 CCD 區域 → IP 掃門檻 → 找「平台」→ 配方 + 缺陷候選小圖。

沒有真值（舊機台缺陷清單）時不能用「0 誤判」校準（真缺陷會被當誤判把門檻推鬆）。改用**平台法**：
  門檻從敏感往鬆掃，雜訊檢出數隨門檻指數下降；真缺陷少且不隨門檻變 → 檢出數第一次降到 ≤ plateau 的門檻
  = 雜訊剛好壓住的點，再留 safety。平台上剩下的點 = 缺陷候選，裁小圖給人確認（介面「③ 確認缺陷」）。

在 Spark 跑：python3 run_glass.py --glass ~/cfaoi_reference/T550_G --ip ip/build_at/cfaoi_ip --out /tmp/glass
"""
import argparse
import glob
import json
import os
import sys
import time
from concurrent.futures import ProcessPoolExecutor

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import autotune_engine as E      # noqa: E402
import autotune_strip as S       # noqa: E402
import recipe_writer as W        # noqa: E402
import validate_ip as V          # noqa: E402

try:
    import cv2
except ImportError:  # pragma: no cover
    cv2 = None


DARK_ABS = 15        # 玻璃亮度中位數低於此值 = 偏暗，不調參（T550 正常 CCD 55–75、IP06 9.1、IP08 24.6）
DARK_REL = 0.5       # 低於全片中位數 × 此值 = 偏暗（相對其他 CCD）
FLOOR_DEV_DARK = 0.20    # 暗底線比全片中位數低超過此值 = 影像異常（IP21：0.207 vs 0.72）
FLOOR_DEV_BRIGHT = 0.30  # 亮底線比全片中位數高超過此值 = 影像異常（IP21：1.622 vs 1.22）
CAND_MAX = 50            # 一台 CCD 候選超過此數 = 平台法壓不住（正常台 0–10；IP21 531）


def count(ip, r, pi, search, th, strip, out, extra):
    V.IP_EXTRA[:] = extra
    xml = W.make_recipe(r['chips'], r['dummy'], pi, th, search)
    res, _, log = V.run_ip(ip, xml, strip, out)
    return V.collect(res), log


# ── 依位置分類（2026-12-04 Addis：位置在 ROI 邊緣 → 邊緣設定問題；在 AA 區內 → 亮暗門檻問題）──
SEAM_G = 24          # 換張接縫：slice 上下各這麼多列內 = 接縫類（IP 補邊 guard 16 之外仍常見假點，實測 y=16）
EDGE_PITCH = 2       # 晶片內側邊（非影像邊）往內 EDGE_PITCH 個 pitch 內 = ROI 邊緣類
CLUSTER_N, CLUSTER_PITCH = 4, 3   # 同張同極 CLUSTER_PITCH 個 pitch 內 ≥ CLUSTER_N 顆 = 成串（髒污/刮傷/角落效應）→ 只算 1 顆
CLUSTER_WARN = 20    # 一台成串 / 直線假點 ≥ 此數 → 可用但告警（實測 T550 TGT_G IP17：57 顆）
LINE_TOL = 3         # 同極、同一欄 / 同一列（±LINE_TOL px）≥ CLUSTER_N 顆 = 直線（欄 / 列效應），不限距離
AA_ONLY = True       # 掃門檻時只用 AA 區（內部）候選計數：邊緣類不會把整顆晶片的門檻拖鬆，也讓平台更快出現


def where(d, chips, h, W, H, px, py):
    """一顆候選的位置類別：'seam' / 'edge:<晶片>:<邊>' / 'aa:<晶片>' / 'out'。"""
    Y = d['slice'] * h + d['y']
    if d['y'] < SEAM_G or d['y'] >= h - SEAM_G:
        return 'seam'
    if d['x'] < EDGE_PITCH * px or d['x'] >= W - EDGE_PITCH * px:
        return 'imgedge'                                 # 影像左右邊（補邊區附近，實測 T550 IP15 x=29/31 一對亮點）
    for i, c in enumerate(chips):
        if c['y0'] <= Y < c['y1'] and c['x0'] <= d['x'] < c['x1']:
            bx, by = EDGE_PITCH * px, EDGE_PITCH * py
            # 亮度分段（split_bands）的段界不是晶片邊：只有 ex0 == x0（最左段）/ ex1 == x1（最右段）才是真的左右邊
            real_l, real_r = c.get('ex0', c['x0']) == c['x0'], c.get('ex1', c['x1']) == c['x1']
            for side, dist, inner in (('L', d['x'] - c['x0'], c['x0'] > 0 and real_l), ('R', c['x1'] - 1 - d['x'], c['x1'] < W and real_r),
                                      ('T', Y - c['y0'], c['y0'] > 0), ('B', c['y1'] - 1 - Y, c['y1'] < H)):
                if inner and dist < (bx if side in 'LR' else by):
                    return f'edge:{i}:{side}'
            return f'aa:{i}'
    return 'out'


def classify(defs, r, px, py):
    """每顆候選加 'where'（位置）與 'cluster'（成串時 = 群組代表的索引）。不改動原 list 的內容以外的東西。"""
    h, W, H, chips = r['slice_h'], r['width'], r['height'], r['chips']
    for d in defs:
        d['where'] = where(d, chips, h, W, H, px, py)
        d.pop('cluster', None)
    by = {}
    for k, d in enumerate(defs):
        by.setdefault((d['slice'], d['type']), []).append(k)
    # 直線：同極、同一欄（x ±LINE_TOL）或同一列（panel Y ±LINE_TOL）≥ CLUSTER_N 顆，不限距離、可跨張
    # （實測 T550 TGT_G：IP01 #29 x≈3671、IP09 #28–29 x≈2535 整欄成線 = 晶片角落 / 欄效應，不是點缺陷）
    for axis in ('x', 'Y'):
        grp = {}
        for k, d in enumerate(defs):
            v = d['x'] if axis == 'x' else d['slice'] * h + d['y']
            grp.setdefault(d['type'], []).append((v, k))
        for lst in grp.values():
            lst.sort()
            i = 0
            while i < len(lst):
                j = i
                while j + 1 < len(lst) and lst[j + 1][0] - lst[i][0] <= LINE_TOL:
                    j += 1
                if j - i + 1 >= CLUSTER_N:
                    ks = [lst[t][1] for t in range(i, j + 1)]
                    mn = min(ks)
                    for t in ks:
                        defs[t]['cluster'] = min(mn, defs[t].get('cluster', 10 ** 9))
                i = j + 1
    rad = CLUSTER_PITCH * max(px, py)
    for ks in by.values():
        if len(ks) < CLUSTER_N:
            continue
        # 格點分桶（格寬 = rad）：「±rad 方框內」的點一定在本格或相鄰 8 格 → 結果與逐對比較相同，
        # 但不是 O(n²)（2026-12-04 spark-03：T320 每點上萬顆，逐對比較卡到整輪 timeout）
        cell = {}
        for k in ks:
            cell.setdefault((int(defs[k]['x'] // rad), int(defs[k]['y'] // rad)), []).append(k)
        for k in ks:
            cx, cy = int(defs[k]['x'] // rad), int(defs[k]['y'] // rad)
            near = [j for gx in (cx - 1, cx, cx + 1) for gy in (cy - 1, cy, cy + 1) for j in cell.get((gx, gy), ())
                    if abs(defs[j]['x'] - defs[k]['x']) <= rad and abs(defs[j]['y'] - defs[k]['y']) <= rad]
            if len(near) >= CLUSTER_N:
                mn = min(near)                                   # 先算一次（密集時 near 很大，逐顆重算是 O(m²)）
                for j in near:
                    defs[j]['cluster'] = min(mn, defs[j].get('cluster', 10 ** 9))
    return defs


def per_chip(defs, chips, h, r=None, pxy=None):
    """每顆晶片的檢出數。AA_ONLY 且給了 r / pxy：只數 AA 區內的候選，成串的整串只算 1 顆。"""
    n = [0] * len(chips)
    if AA_ONLY and r is not None:
        seen = set()
        for d in classify(defs, r, *pxy):
            if not d['where'].startswith('aa:'):
                continue
            if 'cluster' in d:
                if d['cluster'] in seen:
                    continue
                seen.add(d['cluster'])
            n[int(d['where'][3:])] += 1
        return n
    for d in defs:
        Y = d['slice'] * h + d['y']
        for i, c in enumerate(chips):
            if c['y0'] <= Y < c['y1'] and c['x0'] <= d['x'] < c['x1']:
                n[i] += 1
                break
    return n


def budgets(chips, p):
    """雜訊配額：整台 CCD 共 p 顆，依面積分給各段（舊版每段 p 顆 → 分段後一台最多 10×p 顆雜訊）。"""
    a = [(c['x1'] - c['x0']) * (c['y1'] - c['y0']) for c in chips]
    tot = float(sum(a)) or 1.0
    return [max(1, int(round(p * x / tot))) for x in a]


FLAT_MAX = 8        # 檢出數 ≤ 此值且連續 3 個門檻不變 = 平台（剩下的是真缺陷，不再往鬆壓）


CTF = True          # 常駐服務時用先粗後細（--full-sweep = 舊的逐點掃完）
SERVER = None       # (host, port)：cfaoi_ip --mode autotune-server（影像常駐、兩段式第一段快取）；None = 逐點啟動 IP


def sweep_points(polarity, start, stop, step):
    """與舊版逐點迴圈完全相同的門檻序列（含浮點累加的捨入）。"""
    pts, t = [], start
    while (t >= stop) if polarity == 'dark' else (t <= stop):
        pts.append(round(t, 4))
        t = t - step if polarity == 'dark' else t + step
    return pts


def cascade_t1(base):
    """第一段粗篩門檻：底線正常時用固定值（暗 0.70 / 亮 1.33）；底線明顯比固定值鬆（暗 < 0.65、亮 > 1.40）
    才改成 暗 = 底線 − 0.02、亮 = 底線 + 0.09，讓粗篩門檻落在雜訊外。
    T550 正常 CCD 底線 0.68–0.80 / 1.17–1.29 → 不變（與舊固定值相同，結果不變）；
    T320 底線 ≈ 0.43 / 1.60 → 0.41 / 1.69——舊的固定 0.70 落在雜訊裡，第一段每 zone 上萬候選，
    一台要 45 分鐘且撞 GPU 上限（2026-12-04 spark-02 實測）。"""
    fd, fb = base['floor_dark'], base['floor_bright']
    return (T1_DARK if fd >= 0.65 else round(fd - 0.02, 3), T1_BRIGHT if fb <= 1.40 else round(fb + 0.09, 3))


T1_DARK, T1_BRIGHT = 0.70, 1.33
# 第一段粗篩門檻校準（常駐服務）：由鬆到嚴試這些級，兩極各取第一個「單張單 zone 最大候選 ≤ T1_TARGET」的級。
# 第一級 = 舊固定值 0.70 / 1.33 → 候選不多的台（T550 正常台）結果與以前相同。
T1_LEVELS = [(0.70, 1.33), (0.66, 1.40), (0.62, 1.47), (0.58, 1.55), (0.54, 1.63), (0.50, 1.72),
             (0.46, 1.82), (0.42, 1.93), (0.38, 2.05), (0.34, 2.20), (0.30, 2.40)]
T1_TARGET = 8000     # 單張單 zone 第一段候選上限（服務端爆量保護是 2 萬）
T1_EVERY = 6         # 校準時每幾張取 1 張
T1_PROBE = True      # False = 舊的「依雜訊底線換算」


def probe_t1(r, pi, search, strip):
    """常駐服務 t1probe：回 ((暗, 亮) 或 None, 每級紀錄)。"""
    import socket
    req = {'cmd': 't1probe', 'dir': os.path.abspath(strip), 'every': T1_EVERY, 'target': T1_TARGET,
           'recipe_xml': W.make_recipe(r['chips'], r['dummy'], pi, {'dark': 0.5, 'bright': 1.5}, search),
           'levels': [list(l) for l in T1_LEVELS]}
    with socket.create_connection(SERVER) as s:
        s.sendall((json.dumps(req) + '\n').encode())
        m = json.loads(s.makefile('rb').readline())
    if not m.get('ok'):
        return None, m
    lv = m['levels']
    d = next((l['dark'] for l in lv if l.get('dark_ok', l['max_dark'] <= T1_TARGET)), None)
    b = next((l['bright'] for l in lv if l.get('bright_ok', l['max_bright'] <= T1_TARGET)), None)
    probe = {'levels': lv, 'ms': round(m.get('ms', 0)), 'n_prep': m.get('n_prep')}
    if d is None or b is None:
        return None, probe
    return (round(d, 3), round(b, 3)), probe
ADAPTIVE_T1 = True   # False = 一律用 --ip-args 的固定值（舊行為）


def with_t1(extra, t1):
    """把 --cascade-dark / --cascade-bright 換成這台的值（其他參數不動）。"""
    out, i = [], 0
    while i < len(extra):
        if extra[i] in ('--cascade-dark', '--cascade-bright') and i + 1 < len(extra):
            out += [extra[i], str(t1[0] if extra[i] == '--cascade-dark' else t1[1])]
            i += 2
        else:
            out.append(extra[i])
            i += 1
    return out


def sweep_server(r, pi, search, strip, polarity, start, stop, step, p, extra=()):
    """同 sweep()，但一次把所有門檻送給常駐服務、邊收邊判斷平台，夠了就斷線（服務端隨即停掃）。"""
    import socket
    curve, h = [], r['slice_h']
    bud = budgets(r['chips'], p)
    pts = sweep_points(polarity, start, stop, step)
    th0 = {'dark': pts[0], 'bright': 9.0} if polarity == 'dark' else {'dark': 0.01, 'bright': pts[0]}
    req = {'cmd': 'sweep', 'dir': os.path.abspath(strip), 'recipe_xml': W.make_recipe(r['chips'], r['dummy'], pi, th0, search),
           'points': [[t, 9.0] if polarity == 'dark' else [0.01, t] for t in pts], 'check': CHECK}
    ex = dict(zip(extra[::2], extra[1::2]))
    if '--cascade-dark' in ex:
        req['cascade_dark'] = float(ex['--cascade-dark'])
    if '--cascade-bright' in ex:
        req['cascade_bright'] = float(ex['--cascade-bright'])
    s = socket.create_connection(SERVER)
    f = s.makefile('rb')
    s.sendall((json.dumps(req) + '\n').encode())
    meta = {}
    try:
        for line in f:
            m = json.loads(line)
            if 'err' in m:
                raise SystemExit(f'autotune-server 錯誤：{m["err"]}')
            if m.get('done'):
                meta = m
                break
            if CHECK and m.get('check') != 'same':
                raise SystemExit(f'快取路徑和原本路徑結果不同：{strip} {polarity} t={pts[m["i"]]} {m.get("check")}')
            d = [{'slice': a[0], 'x': a[1], 'y': a[2], 'type': 'PointBright' if a[3] else 'PointDark', 'size': a[4], 'gl': a[5]}
                 for a in m['defects']]
            curve.append((pts[m['i']], per_chip(d, r['chips'], h, r, pi)))
            if all(plateau(curve, i, bud[i], final=False)[1] for i in range(len(r['chips']))):
                break
    finally:
        f.close()
        s.close()
    return curve


def _server_stream(req, pts, on_point):
    """送一個 sweep 請求、逐點收結果；on_point(i, defects) 回 True = 夠了，斷線（服務端隨即停掃）。"""
    import socket
    s = socket.create_connection(SERVER)
    f = s.makefile('rb')
    s.sendall((json.dumps(req) + '\n').encode())
    try:
        for line in f:
            m = json.loads(line)
            if 'err' in m:
                return m                                   # 例：第一段拼圖超過記憶體上限 → 呼叫端判這台重調，不中斷整輪
            if m.get('done'):
                return m
            if CHECK and m.get('check') != 'same':
                raise SystemExit(f'快取路徑和原本路徑結果不同：{req["dir"]} t={pts[m["i"]]} {m.get("check")}')
            if m.get('truncated'):
                d = int(m['n'])                                  # 這一點缺陷太多（服務端只回總數）→ 一定還沒到平台
            else:
                d = [{'slice': a[0], 'x': a[1], 'y': a[2], 'type': 'PointBright' if a[3] else 'PointDark', 'size': a[4], 'gl': a[5]}
                     for a in m['defects']]
            if on_point(m['i'], d):
                return {}
    finally:
        f.close()
        s.close()


POINT_MAX = 20000   # 一個門檻點缺陷超過此數 → 服務端只回總數（不傳明細、不分類），該點視為未到平台
COARSE = 4          # 先粗後細：粗掃每 COARSE 格（0.01 × 4 = 0.04）取一點
MAX_POINTS = 45     # 每台每個極性最多算幾個門檻點（粗 + 細）；到上限還沒收斂 → 先停（「點位過多，未收斂」）。
                    # 30 時 TGT_PS IP04/05（多顆晶片各要掃到 ~0.45）會觸頂；整輪時間由 --budget-sec 控制
DEADLINE = None     # 整輪的截止時間（time.time()）；過了就停，沒調完的 CCD 標「本輪時間到」


def sweep_ctf(r, pi, search, strip, polarity, start, stop, p, extra):
    """先粗後細的掃描（常駐服務）。門檻格點與舊版逐點完全相同（0.01）：
    ① 粗掃（每 COARSE 格一點）到每顆晶片都有一個粗點的檢出數 ≤ max(配額, FLAT_MAX)（或點數上限 / 截止時間）。
       平台的兩個條件（≤ 配額；≤ FLAT_MAX 且連 3 點不變）都要檢出數 ≤ FLAT_MAX，而檢出數隨門檻單調 →
       最後一個 > 的粗點之前不可能有平台。
    ② 細掃：從那之後逐格（已算過的粗點不重算），每顆晶片在自己的連續細曲線上用同一個 plateau() 判斷，
       全部到平台就停。→ 與逐點掃完結果相同（模擬 2000 組驗證），點數約少一半以上。
    回 (紀錄用曲線, 每顆晶片 [(門檻, 是否壓住)], 旗標 {'cap', 'timeout', 'points'})。"""
    h, nchip = r['slice_h'], len(r['chips'])
    bud = budgets(r['chips'], p)
    lim = [max(b, FLAT_MAX) for b in bud]
    fine = sweep_points(polarity, start, stop, 0.01)
    th0 = {'dark': fine[0], 'bright': 9.0} if polarity == 'dark' else {'dark': 0.01, 'bright': fine[0]}
    base_req = {'cmd': 'sweep', 'dir': os.path.abspath(strip), 'recipe_xml': W.make_recipe(r['chips'], r['dummy'], pi, th0, search),
                'check': CHECK, 'max_defects': POINT_MAX}
    ex = dict(zip(extra[::2], extra[1::2]))
    if '--cascade-dark' in ex:
        base_req['cascade_dark'] = float(ex['--cascade-dark'])
    if '--cascade-bright' in ex:
        base_req['cascade_bright'] = float(ex['--cascade-bright'])
    pt = lambda t: [t, 9.0] if polarity == 'dark' else [0.01, t]
    got, flags = {}, {'cap': False, 'timeout': False}
    def run(idx, enough):
        pts = [fine[j] for j in idx]
        def on_point(i, d):
            if DEADLINE and time.time() > DEADLINE:              # 先檢查時限，再做分類（分類可能很久）
                flags['timeout'] = True
                return True
            got[idx[i]] = [d] * nchip if isinstance(d, int) else per_chip(d, r['chips'], h, r, pi)
            return enough()
        if idx:
            meta = _server_stream(dict(base_req, points=[pt(t) for t in pts]), pts, on_point) or {}
            if meta.get('err'):
                flags['error'] = meta['err']
            if meta.get('flood_zones'):
                flags['flood'] = max(flags.get('flood', 0), int(meta['flood_zones']))
    coarse = list(range(0, len(fine), COARSE))[:MAX_POINTS]
    located = lambda: all(any(j in got and got[j][i] <= lim[i] for j in coarse) for i in range(nchip))
    run(coarse, located)
    if flags.get('error') or flags.get('flood'):
        return [(fine[j], got[j]) for j in sorted(got)], [(fine[0], False)] * nchip, dict(flags, points=len(got))
    if flags['timeout']:
        return [(fine[j], got[j]) for j in sorted(got)], [(fine[0], False)] * nchip, dict(flags, points=len(got))
    if not located():
        flags['cap'] = len([j for j in coarse if j in got]) >= MAX_POINTS
    lo = []
    for i in range(nchip):
        big = [j for j in coarse if j in got and got[j][i] > lim[i]]
        lo.append(big[-1] + 1 if big else 0)
    def sub(i):                                         # 第 i 顆晶片從 lo[i] 起的連續細曲線
        out, j = [], lo[i]
        while j < len(fine) and j in got:
            out.append((fine[j], got[j]))
            j += 1
        return out
    def done_i(i):
        c = sub(i)
        return bool(c) and plateau(c, i, bud[i], final=False)[1]
    done = lambda: all(done_i(i) for i in range(nchip))
    # 細掃只補每顆晶片自己的視窗 [lo_i, 該晶片第一個「≤ 上限」粗點 + 2]，各視窗聯集一次送；沒到平台的晶片再往後延 COARSE 格。
    # （舊版從 min(lo) 一路連續掃到底：只要一顆晶片要掃到很嚴的門檻，中間每一格都得掃 → TGT_PS IP03 晶片 2、7 超過 30 點。）
    last_c = max([j for j in coarse if j in got], default=0)
    ends = []
    for i in range(nchip):
        loc = [j for j in coarse if j in got and got[j][i] <= lim[i]]
        ends.append(min(len(fine) - 1, (loc[0] if loc else last_c) + 2))
    while not done() and not flags['timeout']:
        want = sorted({j for i in range(nchip) if not done_i(i) for j in range(lo[i], ends[i] + 1) if j not in got})
        if not want:
            grow = [i for i in range(nchip) if not done_i(i) and ends[i] < len(fine) - 1]
            if not grow:
                break
            for i in grow:
                ends[i] = min(len(fine) - 1, ends[i] + COARSE)
            continue
        left = MAX_POINTS - len(got)                                      # 每極總點數（粗 + 細）≤ MAX_POINTS
        if left <= 0:
            flags['cap'] = True
            break
        if len(want) > left:
            flags['cap'] = True
            want = want[:left]
        run(want, done)
    res = []
    for i in range(nchip):
        c = sub(i)
        res.append(plateau(c, i, bud[i]) if c else (fine[0], False))
    flags['points'] = len(got)
    return [(fine[j], got[j]) for j in sorted(got)], res, flags


CHECK = 0           # 1 = 每個點也跑原本的完整路徑逐顆比對（驗證用，較慢）
FRONT_CACHE = os.path.expanduser('~/.cache/cfaoi_autotune')   # '' = 不快取
PITCH_HINT = None   # (px, py)：--pitch-hint / --pitch-hint-um；進前段快取鍵


def front_cached(paths, compute):
    """前段（自動 ROI + 雜訊底線）只取決於影像和分析程式本身 → 結果存檔，反覆驗證時直接拿。
    鍵 = 每張影像的路徑/大小/修改時間 + autotune_strip.py / autotune_engine.py 的內容雜湊；任何一項變了就重算。
    回 (r, base, 是否取自快取)。"""
    import hashlib
    import pickle
    if not FRONT_CACHE:
        return (*compute(), False)
    hh = hashlib.sha256()
    for p in paths:
        st = os.stat(p)
        hh.update(f'{os.path.abspath(p)}|{st.st_size}|{st.st_mtime_ns}\n'.encode())
    here = os.path.dirname(os.path.abspath(__file__))
    for f in ('autotune_strip.py', 'autotune_engine.py'):
        hh.update(open(os.path.join(here, f), 'rb').read())
    if PITCH_HINT:
        hh.update(f'pitch_hint={PITCH_HINT[0]:.4f},{PITCH_HINT[1]:.4f}\n'.encode())
    fn = os.path.join(FRONT_CACHE, hh.hexdigest()[:32] + '.pkl')
    try:
        with open(fn, 'rb') as f:
            r, base = pickle.load(f)
        return r, base, True
    except Exception:
        pass
    r, base = compute()
    try:
        os.makedirs(FRONT_CACHE, exist_ok=True)
        tmp = fn + f'.{os.getpid()}.tmp'
        with open(tmp, 'wb') as f:
            pickle.dump((r, base), f)
        os.replace(tmp, fn)
    except OSError:
        pass                                      # 快取寫不進去不影響結果
    return r, base, False


def check_server(extra):
    """常駐服務的兩段式/補邊設定必須和這次的 --ip-args 一樣，否則掃出來的曲線不是同一個演算法。"""
    import socket
    with socket.create_connection(SERVER) as s:
        s.sendall(b'{"cmd":"stats"}\n')
        st = json.loads(s.makefile('rb').readline())
    want = {'--cascade-dark': ('cascade_dark', 0.0), '--cascade-bright': ('cascade_bright', 0.0),
            '--edge-fill': ('edge_fill', -1), '--edge-fill-guard': ('edge_fill_guard', -1), '--row-norm': ('row_norm', 0)}
    got = dict(zip(extra[::2], extra[1::2]))
    for flag, (key, default) in want.items():
        if abs(float(got.get(flag, default)) - float(st[key])) > 1e-6:
            raise SystemExit(f'autotune-server 的 {flag}={st[key]} 和 --ip-args 的 {got.get(flag, default)} 不同 → 用同樣參數重啟服務')
    print(f'autotune-server OK：fast={st["fast"]}、已常駐 {st["cache_gb"]:.1f} GB（{len(st["dirs"])} 個資料夾）', flush=True)


def sweep(ip, r, pi, search, strip, out, extra, polarity, start, stop, step, p):
    """每段的檢出數曲線：[(門檻, [n...])]。所有段都「≤ 配額」或「≤ FLAT_MAX 且已連續 3 點不變」就停。
    暗：亮門檻關（9.0）、亮：暗門檻關（0.01）。"""
    if SERVER:
        return sweep_server(r, pi, search, strip, polarity, start, stop, step, p, extra)
    curve, h = [], r['slice_h']
    bud = budgets(r['chips'], p)
    t = start
    while (t >= stop) if polarity == 'dark' else (t <= stop):
        th = {'dark': round(t, 4), 'bright': 9.0} if polarity == 'dark' else {'dark': 0.01, 'bright': round(t, 4)}
        d, _ = count(ip, r, pi, search, th, strip, out, extra)
        curve.append((round(t, 4), per_chip(d, r['chips'], h, r, pi)))
        if all(plateau(curve, i, bud[i], final=False)[1] for i in range(len(r['chips']))):
            break
        t = t - step if polarity == 'dark' else t + step
    return curve


def plateau(curve, i, p, final=True):
    """第 i 段的門檻（由敏感往鬆）：第一個「檢出 ≤ p」或「檢出 ≤ FLAT_MAX 且和後兩個門檻一樣」的點。
    舊版只看 ≤ p：真缺陷也佔名額 → 配額小的段門檻被推鬆到連真缺陷都消失（實測 8 台真缺陷 9/10 → 4/10）。
    回傳 (門檻, 是否壓住)；final=False 時只回報「現在能不能停」。"""
    n = [c[1][i] for c in curve]
    for k, v in enumerate(n):
        if v <= p:
            return curve[k][0], True
        if v <= FLAT_MAX and k + 2 < len(n) and n[k + 1] == v and n[k + 2] == v:
            return curve[k][0], True
    return curve[-1][0], False


EDGE_FIX_MIN = 3     # 同一顆晶片同一條內側邊有 ≥ 此數的假點 → 該邊往內縮 EDGE_PITCH 個 pitch（移到 IOI）
DARK_NB = 20         # 候選周圍（±pitch 鄰居）亮度中位數低於此 = 暗區假點（實測已知誤判 6–13，真缺陷 ≥ 48）
CONTRAST_MIN = 0.12  # 候選與 ±pitch 同相位鄰居的相對差低於此 = 小圖看不出東西（實測真缺陷 ≥ 0.19）


def _contrast(im, x, y, px, py):
    """(鄰居亮度中位數, 與 ±pitch 同相位鄰居的最大相對差)。"""
    nb, best = [], 0.0
    a = im[max(0, y - 2):y + 3, max(0, x - 2):x + 3].astype(np.float64)
    for dx, dy in ((px, 0), (-px, 0), (0, py), (0, -py)):
        b = im[max(0, y - 2 + dy):y + 3 + dy, max(0, x - 2 + dx):x + 3 + dx].astype(np.float64)
        if b.size:
            nb.append(float(b.mean()))
        if a.shape == b.shape and a.size:
            d = np.abs(a - b) / (b + 8)
            best = max(best, float(np.median(np.sort(d.ravel())[-3:])))
    return (float(np.median(nb)) if nb else 0.0), best


def triage(defs, r, px, py, paths, allow_fix=True):
    """最終候選分流（2026-12-04 Addis：線上面板不該有怪點；位置在 ROI 邊緣 → 邊緣設定問題、在 AA 區內 → 亮暗門檻）。
    回 (候選, 假點[每顆帶 why], 邊緣修正清單)。假點類別：
      seam  接縫（slice 上下 SEAM_G 列）    imgedge  影像左右邊 EDGE_PITCH 個 pitch 內（補邊區）
      edge  晶片內側邊 EDGE_PITCH 個 pitch 內
      cluster 成串（同張同極 ≥ CLUSTER_N 顆）  out  晶片外    dark  暗區    flat  小圖看不出東西
    allow_fix：同一邊 ≥ EDGE_FIX_MIN 顆 edge 假點 → 直接把 r['chips'] 該邊往內縮，回傳修正清單（呼叫端重寫配方、重算）。"""
    classify(defs, r, px, py)
    cands, arts, by_edge = [], [], {}
    ims = {}
    for d in defs:
        w = d['where']
        why = None
        if w in ('seam', 'imgedge'):
            why = w
        elif w.startswith('edge:'):
            why = 'edge'
            by_edge.setdefault(w, []).append(d)
        elif w == 'out':
            why = 'out'
        elif 'cluster' in d:
            why = 'cluster'
        else:
            s = d['slice']
            if s not in ims:
                ims[s] = E.load(paths[s])
            nb, ct = _contrast(ims[s], int(d['x']), int(d['y']), int(round(px)), int(round(py)))
            d['nb'], d['contrast'] = round(nb, 1), round(ct, 3)
            why = 'dark' if nb < DARK_NB else ('flat' if ct < CONTRAST_MIN else None)
        if why:
            arts.append(dict(d, why=why))
        else:
            cands.append(d)
    fixes = []
    if allow_fix:
        for w, ds in sorted(by_edge.items()):
            if len(ds) < EDGE_FIX_MIN:
                continue
            _, ci, side = w.split(':')
            c = r['chips'][int(ci)]
            sh = int(round(EDGE_PITCH * (px if side in 'LR' else py)))
            key = {'L': 'x0', 'R': 'x1', 'T': 'y0', 'B': 'y1'}[side]
            c[key] += sh if side in 'LT' else -sh
            if side in 'LR':                                         # 配方用 ex0 / ex1 當處理範圍 → 一起移
                c['ex' + key[1]] = c[key]
            fixes.append({'chip': int(ci), 'side': side, 'n': len(ds), 'shrink_px': sh})
    return cands, arts, fixes


def crops(strip_paths, defs, out, pitch_x=26, half=20, zoom=6):
    """每個候選：[缺陷 40×40 放大 6 倍 | 隔一個 pitch 的正常格子]，方便人看「跟鄰居哪裡不一樣」。"""
    os.makedirs(out, exist_ok=True)
    tiles = []
    for i, d in enumerate(defs[:60]):
        im = E.load(strip_paths[d['slice']])
        x, y = int(d['x']), int(d['y'])
        def cut(cx):
            c = np.zeros((2 * half, 2 * half), np.uint8)
            a = im[max(0, y - half):y + half, max(0, cx - half):cx + half]
            c[:a.shape[0], :a.shape[1]] = a
            return cv2.cvtColor(cv2.resize(c, (2 * half * zoom, 2 * half * zoom), interpolation=cv2.INTER_NEAREST),
                                cv2.COLOR_GRAY2BGR)
        ref_x = x + pitch_x if x + pitch_x + half < im.shape[1] else x - pitch_x
        a, b = cut(x), cut(ref_x)
        col = (0, 0, 255) if d['type'] == 'PointDark' else (0, 200, 255)
        cv2.circle(a, (half * zoom, half * zoom), 4 * zoom, col, 1)
        cv2.putText(a, f"#{d['slice']} ({x},{y}) {d['type'][5:]} s{d['size']}", (4, 16),
                    cv2.FONT_HERSHEY_SIMPLEX, 0.5, (0, 255, 0), 1)
        cv2.putText(b, 'ref +1 pitch', (4, 16), cv2.FONT_HERSHEY_SIMPLEX, 0.5, (200, 200, 200), 1)
        t = np.hstack([a, np.full((a.shape[0], 4, 3), 255, np.uint8), b])
        cv2.imwrite(os.path.join(out, f"cand_{i:02d}_s{d['slice']}_x{x}_y{y}.png"), t)
        tiles.append(t)
    if tiles:
        while len(tiles) % 3:
            tiles.append(np.zeros_like(tiles[0]))
        sheet = np.vstack([np.hstack(tiles[i:i + 3]) for i in range(0, len(tiles), 3)])
        cv2.imwrite(os.path.join(out, 'sheet.png'), sheet)


def _worker_init(nthr):
    """平行程序：OpenCV 執行緒數 = 核心數 ÷ jobs（2026-12-04 spark-03：6 程序各開滿核心，前段 24 台 219 s）。"""
    if cv2 is not None:
        cv2.setNumThreads(nthr)


def compute_front(paths):
    """前段：自動 ROI（晶片 / IOI / pitch）+ 雜訊底線。"""
    r = S.analyze_strip(paths, progress=lambda s: None, pitch_hint=PITCH_HINT)
    px, py = r['pitch']
    pi = (int(round(px)), int(round(py)))
    imgs, masks, k = [], [], 0
    for i, p in enumerate(paths):
        rects = S.rects_for_slice(r['chips'], i, r['slice_h'])
        if rects:
            if k % max(1, E.FLOOR_EVERY) == 0:                         # 雜訊底線抽樣：只讀要用的那幾張
                im = E.load(p)
                imgs.append(im)
                masks.append(S.roi_mask(im.shape, rects))
            k += 1
    base = E.estimate_thresholds(imgs, pi[0], pi[1], 'div', masks, margin=0.0, every=1) if imgs else None
    return r, base


def _ccd_paths(ccd_dir):
    paths = sorted(glob.glob(os.path.join(ccd_dir, '*_Origin*.tif')))
    if not paths:
        raise NoImage(f'{ccd_dir} 沒有 *_Origin*.tif')
    return paths


class NoImage(Exception):
    """CCD 資料夾裡沒有影像。"""


def crash_info(ccd_dir, e):
    """一台 CCD 處理時丟例外 → 結果列（狀態 ERROR，見 decide()）。crash_kind 決定給人員看的白話原因。"""
    import traceback
    from concurrent.futures.process import BrokenProcessPool
    if isinstance(e, NoImage):
        kind = 'no_image'
    elif isinstance(e, BrokenProcessPool):
        kind = 'worker'                                  # 平行程序被系統砍掉（多半記憶體不足）
    elif isinstance(e, (ConnectionError, TimeoutError)):
        kind = 'service'                                 # 常駐 autotune-server 連不上 / 斷線
    elif isinstance(e, OSError):
        kind = 'image'
    else:
        kind = 'program'
    tb = ''.join(traceback.format_exception(type(e), e, e.__traceback__)[-3:]) if e.__traceback__ else ''
    return {'ccd': os.path.basename(ccd_dir.rstrip('/')), 'dir': ccd_dir, 'glass_dir': os.path.dirname(ccd_dir.rstrip('/')),
            'crash': f'{type(e).__name__}: {e}', 'crash_kind': kind, 'crash_trace': tb[-2000:]}


def front_info(ccd_dir):
    """第一階段：只跑前段（結果進快取，第二階段直接拿），回這台的亮度 / 底線 / 晶片數，供全片比較。
    一台出錯（讀不到影像等）只回錯誤列，不中斷整輪。pitch 量不出來的台不回底線（用錯 pitch 算的底線不可比）。"""
    try:
        paths = _ccd_paths(ccd_dir)
        r, base, _ = front_cached(paths, lambda: compute_front(paths))
    except (Exception, SystemExit) as e:  # noqa: BLE001 — 一台的錯誤不能拖垮整片
        return crash_info(ccd_dir, e)
    return {'ccd': os.path.basename(ccd_dir.rstrip('/')), 'dir': ccd_dir, 'glass_brightness': r.get('glass_brightness'),
            'floor': None if r.get('error') else base, 'pitch_fail': bool(r.get('error')), 'n_chips': len(r['chips'])}


def one_ccd(args):
    """第二階段一台：任何例外 → 錯誤列（狀態 ERROR），不讓 ex.map 中斷整輪、glass_summary 照寫。"""
    try:
        return _one_ccd(args)
    except (Exception, SystemExit) as e:  # noqa: BLE001
        return crash_info(args[0], e)


def plain_pitch_warning(r):
    """analyze_strip 的 pitch_warning（離提示 > 5%）→ 給人員看的白話。"""
    p, h = r.get('pitch'), r.get('pitch_hint')
    if p and h:
        return (f'量到的晶片週期 {p[0]:.1f}×{p[1]:.1f} 跟設定的 pitch 提示 {h[0]:.1f}×{h[1]:.1f} 差超過 5% '
                f'→ 確認自動調整設定裡的 pitch 提示（或光學解析度）是否填對、鏡頭是否對焦')
    return '量到的晶片週期跟設定的 pitch 提示差超過 5% → 確認自動調整設定裡的 pitch 提示是否填對、鏡頭是否對焦'


def _one_ccd(args):
    ccd_dir, ip, out_root, extra, p_dark, p_bright, safety, search = args
    name = os.path.basename(ccd_dir.rstrip('/'))
    out = os.path.join(out_root, name)
    os.makedirs(out, exist_ok=True)
    t0 = time.time()
    paths = _ccd_paths(ccd_dir)
    r, base, cached = front_cached(paths, lambda: compute_front(paths))
    px, py = r['pitch']
    pi = (int(round(px)), int(round(py)))
    h = r['slice_h']
    res = {'glass_dir': os.path.dirname(ccd_dir.rstrip('/')), 'ccd': name, 'pitch': [round(px, 2), round(py, 2)], 'pitch_int': pi, 'chips': r['chips'], 'ioi': r['dummy'],
           'roi_frac': r['roi_frac'], 'pattern_frac': r['pattern_frac'], 'n_slices': len(paths),
           'slice_h': h, 'width': r['width'], 'height': r['height']}
    res['glass_brightness'] = r.get('glass_brightness')
    if r.get('pitch_first'):
        res['pitch_first'] = r['pitch_first']
    for k in ('pitch_est', 'pitch_hint'):
        if r.get(k):
            res[k] = r[k]
    if r.get('pitch_warning'):                         # 技術原文留 pitch_warning_detail；pitch_warning = 給人員看的白話
        res['pitch_warning_detail'] = r['pitch_warning']
        res['pitch_warning'] = plain_pitch_warning(res)
    if (r.get('glass_brightness') or 0) < DARK_ABS:   # 絕對偏暗才不調參；相對偏暗（比其他 CCD 暗一半）照調、告警
        # 偏暗（光源/相機/曝光異常）：不調參——門檻會被放到很鬆把問題蓋掉（實測 T550 IP06 → 0.47/1.59）
        res['dark'] = True
        res['warning'] = f'影像偏暗（玻璃亮度中位數 {r.get("glass_brightness")} < {DARK_ABS}）→ 先查光源/相機/曝光，不自動調參'
        return res
    if r.get('error'):
        # pitch 量不出來：analyze_strip 退回 26×18 並回 error。用錯的 pitch 掃門檻 / 畫晶片框都不可信 → 這台重調（RETRY），不調參
        res.update({'pitch_fail': True, 'pitch_error': r['error'], 'sec': round(time.time() - t0),
                    'warning': f'{r["error"]}（退回預設 26×18，不調參）'})
        return res
    if not r['chips'] or base is None:
        res['error'] = '找不到晶片（沒有 pattern？）'
        return res
    work = os.path.join(out, 'run')
    # 兩段式（--cascade-*）時第二段投票門檻可以比 DIV 雜訊底線鬆很多（實測 IP04 暗 0.834、亮 1.174）→ 從更鬆的地方開始掃
    casc = any(a.startswith('--cascade') for a in extra)
    if casc and ADAPTIVE_T1:
        if SERVER and T1_PROBE:
            t1, probe = probe_t1(r, pi, search, ccd_dir)
            res['t1_probe'] = probe
            if t1 is None:                                            # 最嚴的級也壓不住 → 這台第一段必爆，不必掃
                res.update({'stage1_flood': True, 'sec': round(time.time() - t0),
                            'warning': f'第一段粗篩最嚴 {T1_LEVELS[-1]} 仍超過每 zone {T1_TARGET} 顆 → 影像雜訊過大，這台本輪不調'})
                return res
            res['cascade_t1'] = list(t1)
        else:
            res['cascade_t1'] = list(cascade_t1(base))
        extra = with_t1(extra, res['cascade_t1'])
    d0 = 0.95 if casc else round(base['floor_dark'], 2)
    # 暗門檻掃描終點：預設 0.40；粗篩門檻比 0.40 嚴（雜訊大的型號，例 T320 0.34）時跟著往下延，否則平台可能在掃描範圍外
    # （2026-12-04 T320 IP03 晶片 2、3：掃到 0.40 仍「雜訊壓不住」，雜訊底線 ~0.43）
    d_stop = min(0.40, res['cascade_t1'][0]) if res.get('cascade_t1') else 0.40
    b0 = 1.05 if casc else round(base['floor_bright'], 2)
    if DEADLINE and time.time() > DEADLINE:
        res['timeout'] = True
        res['warning'] = '本輪時間到，這台還沒開始調 → 下一輪再調'
        return res
    bd, bb = budgets(r['chips'], p_dark), budgets(r['chips'], p_bright)
    sweep_flags = {}
    if SERVER and CTF:
        cd, pdk, fd = sweep_ctf(r, pi, search, ccd_dir, 'dark', d0, d_stop, p_dark, extra)
        cb, pbr, fb = sweep_ctf(r, pi, search, ccd_dir, 'bright', b0, 2.5, p_bright, extra)
        sweep_flags = {'dark': fd, 'bright': fb}
    else:
        cd = sweep(ip, r, pi, search, ccd_dir, work, extra, 'dark', d0, d_stop, 0.01, p_dark)
        cb = sweep(ip, r, pi, search, ccd_dir, work, extra, 'bright', b0, 2.5, 0.01, p_bright)
        pdk = [plateau(cd, i, bd[i]) for i in range(len(r['chips']))]
        pbr = [plateau(cb, i, bb[i]) for i in range(len(r['chips']))]
    bad = [f.get('error') or (f'{f["flood"]} 個 zone' if f.get('flood') else '') for f in sweep_flags.values()]
    bad = [b for b in bad if b]
    if bad:
        # 第一段候選爆量：粗篩門檻落在雜訊裡或影像異常 → 這台不調（門檻會被假的低計數帶偏），判重調
        res.update({'stage1_flood': True, 'sweep_flags': sweep_flags, 'sec': round(time.time() - t0),
                    'warning': f'第一段候選爆量（{bad[0]}）→ 影像雜訊過大或粗篩門檻不當，這台本輪不調'})
        return res
    if any(f.get('timeout') for f in sweep_flags.values()):
        res.update({'timeout': True, 'sweep_flags': sweep_flags, 'curve_dark': cd, 'curve_bright': cb,
                    'warning': '本輪時間到，掃描未完成 → 下一輪再調', 'sec': round(time.time() - t0)})
        return res
    cap = any(f.get('cap') for f in sweep_flags.values())
    # 每顆晶片各自的門檻：一塊區域出問題（外圍被當晶片、髒污、真缺陷群）不會把整片拖鬆
    ths, plats, flags = [], [], []
    for i in range(len(r['chips'])):
        (td, okd), (tb, okb) = pdk[i], pbr[i]
        plats.append([td, tb])
        ths.append({'dark': round(td * (1 - safety), 3), 'bright': round(tb * (1 + safety), 3)})
        flags.append([] if okd and okb else (['點位過多，未收斂'] if cap else ['雜訊壓不住']))
    # 某顆晶片門檻明顯比其他鬆：只告警、不判重調。只數 AA 區後多數晶片在掃描起點就到平台（中位數被拉到 ~0.93），
    # 亮度分段（暗段）本來就需要較鬆的門檻 → 用「偏離中位數」判失敗會大量誤判（2026-12-04 TGT_PS：8 台被誤判重調）。
    md, mb = float(np.median([t[0] for t in plats])), float(np.median([t[1] for t in plats]))
    loose = [f'晶片 {i}（{r["chips"][i].get("band", "")}）{td}/{tb}' for i, (td, tb) in enumerate(plats)
             if td < md - 0.08 or tb > mb + 0.12]
    if loose:
        res['loose_chips'] = [i for i, (td, tb) in enumerate(plats) if td < md - 0.08 or tb > mb + 0.12]
        res['note_loose'] =f'門檻比其他晶片鬆（中位數 {md:.2f}/{mb:.2f}）：' + '、'.join(loose)
    th = ths
    defs, log = count(ip, r, pi, search, th, ccd_dir, work, extra)
    # 依位置 / 類別分流：AA 區內、有對比 → 候選（送標註）；其餘 → 假點（不送標註），並依位置修正設定
    cands, arts, edge_fix = triage(defs, r, px, py, paths)
    if edge_fix:
        # ROI 邊緣集中假點 = 邊緣設定問題：該晶片該邊往內縮（移到 IOI），門檻不動（AA 計數本來就不含邊緣）
        open(os.path.join(out, 'RecipeInfo.xml'), 'w').write(W.make_recipe(r['chips'], r['dummy'], pi, th, search))
        defs2, log = count(ip, r, pi, search, th, ccd_dir, work, extra)
        cands, arts2, _ = triage(defs2, r, px, py, paths, allow_fix=False)
        arts = arts + [a for a in arts2 if a not in arts]
    roi_a, eff_a = V.inspected_area(log)
    glass = r['width'] * (r['height'] - min([d['y0'] for d in r['dummy']] + [c['y0'] for c in r['chips']]))
    open(os.path.join(out, 'RecipeInfo.xml'), 'w').write(W.make_recipe(r['chips'], r['dummy'], pi, th, search))
    for c, f in zip(r['chips'], flags):
        c['flags'] = f
    crops(paths, cands, os.path.join(out, 'candidates'), pi[0])
    crops(paths, arts, os.path.join(out, 'artifacts'), pi[0])
    res.update({'floor': base, 'curve_dark': cd, 'curve_bright': cb, 'plateau': plats, 'th': th, 'chips': r['chips'],
                'candidates': cands, 'artifacts': arts, 'edge_fix': edge_fix,
                'artifact_counts': {k: sum(a['why'] == k for a in arts) for k in sorted({a['why'] for a in arts})},
                'inspected_of_glass': round(eff_a / glass, 4) if glass else None,
                'roi_of_glass': round(roi_a / glass, 4) if glass else None, 'sec': round(time.time() - t0),
                'front_cached': cached, 'sweep_flags': sweep_flags})
    json.dump(res, open(os.path.join(out, 'result.json'), 'w'), ensure_ascii=False, indent=1)
    return res


def score_truth(res, truth):
    """候選 vs 真值（±4 px）：抓到的真缺陷、漏掉的真缺陷、又報出的已知誤判、新出現（未標）的候選。"""
    tr = [t for t in truth if t['ccd'] == res['ccd']]
    near = lambda a, b: a['slice'] == b['slice'] and abs(a['x'] - b['x']) <= 4 and abs(a['y'] - b['y']) <= 4
    c = res.get('candidates') or []
    hit = [t for t in tr if t['label'] and any(near(t, d) for d in c)]
    miss = [t for t in tr if t['label'] and not any(near(t, d) for d in c)]
    fp = [d for d in c if any(near(t, d) for t in tr if not t['label'])]
    new = [d for d in c if not any(near(t, d) for t in tr)]
    return {'tp': len(hit), 'n_true': sum(t['label'] for t in tr), 'miss': miss, 'known_fp': fp, 'new': new}


def fmt_th(th):
    return '、'.join(f'{t["dark"]:.3f}/{t["bright"]:.3f}' for t in (th if isinstance(th, list) else [th]))


def main():
    global T1_PROBE, T1_TARGET, MAX_POINTS
    ap = argparse.ArgumentParser()
    ap.add_argument('--glass', required=True, help='含 IPnn/ 子目錄的整片玻璃資料夾')
    ap.add_argument('--ip', required=True)
    ap.add_argument('--out', default='/tmp/glass')
    ap.add_argument('--ccds', default='', help='只跑這些，如 IP01,IP02')
    ap.add_argument('--ip-args', default='--edge-fill 1')
    ap.add_argument('--plateau-dark', type=int, default=5, help='檢出數 ≤ 此值視為壓住雜訊（每台整條）')
    ap.add_argument('--plateau-bright', type=int, default=5)
    ap.add_argument('--safety', type=float, default=0.03)
    ap.add_argument('--jobs', type=int, default=3)
    ap.add_argument('--truth', default='', help='真值檔（tools/autotune/truth/*.json）→ 每台 TP/漏/已知誤判/新候選')
    ap.add_argument('--server', default='', help='host:port 的 cfaoi_ip autotune-server（影像常駐；需與 --ip-args 同樣的兩段式設定啟動）')
    ap.add_argument('--check', action='store_true', help='每個門檻點另跑原本完整路徑逐顆比對（驗證快取路徑，較慢）')
    ap.add_argument('--no-front-cache', action='store_true', help='前段（自動 ROI + 雜訊底線）不用快取，一律重算')
    ap.add_argument('--state', default='~/.cache/cfaoi_autotune/state.json', help='連續調參不 OK 次數的狀態檔（跨次保存）')
    ap.add_argument('--max-tries', type=int, default=3, help='同一台 CCD 連續幾次調參不 OK 就轉人員確認')
    ap.add_argument('--scope', default='', help='連續不 OK 計數的範圍（型號 / 配方名）；空 = 只依 CCD 編號（不依玻璃資料夾）')
    ap.add_argument('--fixed-t1', action='store_true', help='兩段式第一段門檻固定用 --ip-args 的值（不依雜訊底線調整）')
    ap.add_argument('--t1-from-floor', action='store_true', help='第一段門檻用雜訊底線換算（舊），不做實測校準')
    ap.add_argument('--t1-target', type=int, default=T1_TARGET,
                    help='第一段粗篩門檻校準：單張單 zone 候選上限（越小 → 粗篩越嚴、第二段越快，但極弱缺陷第一段就不會抓）')
    ap.add_argument('--budget-sec', type=float, default=240, help='整輪時間上限（秒，0 = 不限）；時間到沒調完的台標「本輪時間到」')
    ap.add_argument('--max-points', type=int, default=MAX_POINTS, help='每台每個極性的總點數上限（粗 + 細）；到了還沒收斂就先停')
    ap.add_argument('--full-sweep', action='store_true', help='不用先粗後細，逐點掃完（舊行為，驗證用）')
    ap.add_argument('--pitch-hint', default='', help='px,py：pitch 提示（px）；只在 ±15%% 內找，結果離提示 > 5%% 記警告')
    ap.add_argument('--pitch-hint-um', default='', help='x,y：pitch 提示（µm），配 --um-per-px 換算成 px')
    ap.add_argument('--um-per-px', type=float, default=0.0, help='光學解析度 µm/px（--pitch-hint-um 用；例 12 / 8）')
    a = ap.parse_args()
    global SERVER, CHECK, FRONT_CACHE, ADAPTIVE_T1, CTF, DEADLINE, PITCH_HINT
    if a.pitch_hint:
        PITCH_HINT = tuple(float(v) for v in a.pitch_hint.split(','))
    elif a.pitch_hint_um:
        if a.um_per_px <= 0:
            raise SystemExit('--pitch-hint-um 需要 --um-per-px')
        PITCH_HINT = tuple(float(v) / a.um_per_px for v in a.pitch_hint_um.split(','))
    if PITCH_HINT and (len(PITCH_HINT) != 2 or min(PITCH_HINT) <= 0):
        raise SystemExit(f'pitch 提示格式錯：{PITCH_HINT}（要 px,py）')
    if PITCH_HINT:
        print(f'pitch 提示 {PITCH_HINT[0]:.2f}×{PITCH_HINT[1]:.2f} px（±{S.PITCH_HINT_RANGE * 100:.0f}% 內找）', flush=True)
    ADAPTIVE_T1 = not a.fixed_t1
    T1_PROBE = not a.t1_from_floor
    T1_TARGET = a.t1_target
    CTF, MAX_POINTS = not a.full_sweep, a.max_points
    DEADLINE = time.time() + a.budget_sec if a.budget_sec > 0 else None
    if a.no_front_cache:                         # 不用舊快取：本輪用一個新的暫存資料夾（兩階段之間仍共用）
        import tempfile
        FRONT_CACHE = tempfile.mkdtemp(prefix='cfaoi_front_')
    if a.server:
        host, port = a.server.rsplit(':', 1)
        SERVER, CHECK = (host, int(port)), int(a.check)
        check_server(a.ip_args.split())
    dirs = sorted(d for d in glob.glob(os.path.join(a.glass, 'IP*')) if os.path.isdir(d))
    if a.ccds:
        dirs = [d for d in dirs if os.path.basename(d) in a.ccds.split(',')]
    # 兩階段：① 全部 CCD 先跑前段（進快取）→ 全片比較雜訊底線，影像異常的台直接略過、不浪費時間掃門檻
    #         ② 其餘台掃門檻（先粗後細、點數上限、整輪截止時間）
    t_round = time.time()
    nthr = max(1, (os.cpu_count() or 8) // max(1, a.jobs))
    with ProcessPoolExecutor(a.jobs, initializer=_worker_init, initargs=(nthr,)) as ex:
        fronts = run_isolated(ex, front_info, dirs, lambda d, e: crash_info(d, e))
    skip = {f['ccd']: f for f in fronts if f.get('crash')}            # 前段就出錯（讀不到影像等）→ 不進第二階段
    fl = [f['floor'] for f in fronts if f.get('floor')]
    if len(fl) >= 3:
        md, mb = float(np.median([f['floor_dark'] for f in fl])), float(np.median([f['floor_bright'] for f in fl]))
        for f in fronts:
            b = f.get('floor')
            if b and (b['floor_dark'] < md - FLOOR_DEV_DARK or b['floor_bright'] > mb + FLOOR_DEV_BRIGHT):
                skip[f['ccd']] = {'ccd': f['ccd'], 'glass_brightness': f['glass_brightness'], 'floor': b, 'anomaly': True,
                                  'anomaly_kind': ['floor'],
                                  'warning': f'影像異常（雜訊底線 {b["floor_dark"]:.3f}/{b["floor_bright"]:.3f} 偏離全片中位數 '
                                             f'{md:.3f}/{mb:.3f}）→ 先查光源/曝光/鏡頭髒污，不掃門檻、不套用'}
    print(f'前段完成 {len(fronts)} 台（{time.time() - t_round:.0f} s）；略過：{sorted(skip) or "無"}', flush=True)
    todo = [d for d in dirs if os.path.basename(d.rstrip('/')) not in skip]
    jobs = [(d, a.ip, a.out, a.ip_args.split(), a.plateau_dark, a.plateau_bright, a.safety, (1, 1)) for d in todo]
    with ProcessPoolExecutor(a.jobs, initializer=_worker_init, initargs=(nthr,)) as ex:
        done = {r['ccd']: r for r in run_isolated(ex, one_ccd, jobs, lambda j, e: crash_info(j[0], e))}
    results = [skip.get(os.path.basename(d.rstrip('/'))) or done[os.path.basename(d.rstrip('/'))] for d in dirs]
    print(f'本輪 {time.time() - t_round:.0f} s（上限 {a.budget_sec} s）', flush=True)
    post_checks(results)
    apply_decisions(results, a)
    os.makedirs(a.out, exist_ok=True)
    json.dump(results, open(os.path.join(a.out, 'glass_summary.json'), 'w'), ensure_ascii=False, indent=1)
    print_table(results)
    if a.truth:
        print_truth(results, json.load(open(a.truth))['defects'])
        json.dump(results, open(os.path.join(a.out, 'glass_summary.json'), 'w'), ensure_ascii=False, indent=1)


def run_isolated(ex, fn, items, on_fail):
    """ex.map 的替代：每台各自取結果；worker 被砍（BrokenProcessPool）等例外只影響那幾台 → on_fail(item, e) 的錯誤列。"""
    futs = []
    for it in items:
        try:
            futs.append(ex.submit(fn, it))
        except Exception as e:  # noqa: BLE001 — 池已壞，後面送不進去
            futs.append(e)
    out = []
    for it, f in zip(items, futs):
        if isinstance(f, Exception):
            out.append(on_fail(it, f))
            continue
        try:
            out.append(f.result())
        except (Exception, SystemExit) as e:  # noqa: BLE001
            out.append(on_fail(it, e))
    return out


def post_checks(results):
    """全片比較（第二階段後）：相對偏暗告警、雜訊底線偏離 / 候選過多 → 影像異常。"""
    bs = [r['glass_brightness'] for r in results if r.get('glass_brightness')]
    med = float(np.median(bs)) if bs else 0
    for r in results:
        if r.get('glass_brightness') and r['glass_brightness'] < DARK_REL * med:
            r['dark_rel'] = [r['glass_brightness'], round(med)]
            if 'warning' not in r:
                r['warning'] = f'比其他 CCD 暗（{r["glass_brightness"]} < 全片中位數 {med:.0f} × {DARK_REL}）→ 查光源/相機'
    # 影像異常（過曝 / 髒污 / 局部亮帶）：雜訊底線明顯偏離其他 CCD，或候選數異常多 → 平台法壓不住，
    # 門檻與候選都不可信。實測 2026-12-04 T550QVN10_TGT_G IP21：亮度 110（全片最亮）、底線 0.207/1.622
    # （其他台 ≈ 0.72/1.22）、候選 531 顆集中在 #6 y≈4000–4800。
    fl = [r['floor'] for r in results if r.get('floor')]
    if len(fl) >= 3:
        md, mb = float(np.median([f['floor_dark'] for f in fl])), float(np.median([f['floor_bright'] for f in fl]))
        for r in results:
            f = r.get('floor')
            if not f:
                continue
            why = []
            if f['floor_dark'] < md - FLOOR_DEV_DARK or f['floor_bright'] > mb + FLOOR_DEV_BRIGHT:
                why.append(f'雜訊底線 {f["floor_dark"]:.3f}/{f["floor_bright"]:.3f} 偏離全片中位數 {md:.3f}/{mb:.3f}')
            if len(r.get('candidates') or []) > CAND_MAX:
                why.append(f'候選 {len(r["candidates"])} 顆 > {CAND_MAX}')
            kinds = (['floor'] if why and why[0].startswith('雜訊底線') else []) + (['cands'] if len(r.get('candidates') or []) > CAND_MAX else [])
            if why and not r.get('anomaly'):
                r['anomaly'] = True
                r['anomaly_kind'] = kinds
                r['warning'] = '影像異常（' + '；'.join(why) + '）→ 先查光源/曝光/鏡頭髒污，門檻與候選不採用、不送標註' + \
                               (f'；另：{r["warning"]}' if r.get('warning') else '')


def print_table(results):
    print(f'{"CCD":5s} {"pitch":>13s} {"晶片":>4s} {"IOI":>3s} {"底線 暗/亮":>13s} {"門檻 暗/亮":>13s} {"候選":>4s} {"實檢":>7s}')
    for r in results:
        if r['status'] != 'OK' or r.get('status_why'):
            print(f'{r["ccd"]:5s} [{STATUS_TEXT.get(r["status"], r["status"])}] {r["status_why"]}')
            if r.get('status_why_detail'):
                print(f'{"":5s}   細節：{r["status_why_detail"]}')
        if 'th' not in r or 'candidates' not in r:
            continue
        print(f'{r["ccd"]:5s} {r["pitch"][0]:6.2f}×{r["pitch"][1]:5.2f} {len(r["chips"]):4d} {len(r["ioi"]):3d} '
              f'{r["floor"]["floor_dark"]:.3f}/{r["floor"]["floor_bright"]:.3f} '
              f'{fmt_th(r["th"])} '
              f'{len(r["candidates"]):4d} {r["inspected_of_glass"] or 0:7.2%}  亮度 {r.get("glass_brightness")}  ({r["sec"]}s)'
              + (f'  ⚠ {r["warning"]}' if r.get('warning') else ''))


def print_truth(results, truth):
    tot = {'tp': 0, 'n_true': 0, 'fp': 0, 'new': 0}
    print('真值對照（±4 px）：')
    for r in results:
        if 'candidates' not in r:
            continue
        sc = score_truth(r, truth)
        r['truth'] = sc
        tot['tp'] += sc['tp']; tot['n_true'] += sc['n_true']; tot['fp'] += len(sc['known_fp']); tot['new'] += len(sc['new'])
        print(f'  {r["ccd"]}: 真缺陷 {sc["tp"]}/{sc["n_true"]}  已知誤判又報 {len(sc["known_fp"])}  新候選 {len(sc["new"])}'
              + (f'  漏 {[(t["slice"], t["x"], t["y"]) for t in sc["miss"]]}' if sc['miss'] else '')
              + (f'  新 {[(d["slice"], d["x"], d["y"], d["type"][5:], d["size"]) for d in sc["new"]][:6]}' if sc['new'] else ''))
    print(f'  合計：真缺陷 {tot["tp"]}/{tot["n_true"]}、已知誤判又報 {tot["fp"]}、新候選 {tot["new"]}')


STATUS_TEXT = {'OK': '可用', 'BYPASS': '略過：硬體/光源', 'RETRY': '重調', 'REVIEW': '人員確認', 'ERROR': '程式出錯'}

# 一台 CCD 處理時丟例外（crash_info 的 crash_kind）→ 給人員看的 (原因, 該怎麼做)
CRASH_PLAIN = {
    'no_image': ('這台沒有影像', '確認這片有取到這台的圖（存原圖要開），再轉檔重調'),
    'image': ('這台的影像讀不到或檔案壞掉', '重新取一片、轉檔後再調'),
    'service': ('調參服務連不上', '到系統狀態重啟 IP 調參服務後再調'),
    'worker': ('這台處理到一半被系統中止（多半是記憶體不足）', '減少同時調的台數後再調'),
    'program': ('這台處理時程式出錯', '下一片再調；一直出現請把診斷包交給工程師'),
}


def _chips_txt(ids):
    return '、'.join(str(i) for i in ids)


def _decide(r):
    """→ (狀態, 原因, 該怎麼做, 技術細節)。原因 / 該怎麼做 = 給線上人員看的白話（不放內部名詞、檔案路徑）。"""
    if r.get('crash'):
        reason, act = CRASH_PLAIN.get(r.get('crash_kind'), CRASH_PLAIN['program'])
        return 'ERROR', reason, act, r['crash']
    if r.get('timeout'):
        return 'RETRY', '這一輪時間到，這台還沒調完', '下一片自動再調', r.get('warning', '本輪時間到')
    if r.get('stage1_flood'):
        return ('RETRY', '這台雜點太多，粗篩就壓不住（鏡頭髒、光源閃爍或玻璃表面）', '擦鏡頭、查光源後下一片自動重調',
                r.get('warning', '第一段粗篩爆量'))
    if r.get('dark'):
        return ('BYPASS', f'影像太暗（亮度 {r.get("glass_brightness")}）', '查光源有沒有亮、曝光時間、相機；這台先略過，修好後再調',
                r.get('warning', ''))
    if r.get('pitch_fail'):
        return 'RETRY', '量不到晶片週期', '確認對焦，或在自動調整設定填入 pitch 提示', r.get('pitch_error') or r.get('warning', '')
    if 'error' in r:
        return 'BYPASS', '找不到晶片', '確認相機有對到玻璃、對焦清楚、光源有開；這台先略過', r['error']
    if r.get('anomaly'):
        kinds = r.get('anomaly_kind') or ['floor']
        parts = []
        if 'floor' in kinds:
            parts.append('這台雜點比其他台多很多（鏡頭髒、光源閃爍或玻璃表面）')
        if 'cands' in kinds:
            parts.append(f'這台抓到的疑似缺陷太多（{len(r.get("candidates") or [])} 顆，正常 0–10 顆），門檻不可信')
        return 'BYPASS', '；'.join(parts), '擦鏡頭、查光源後下一片再重調', r.get('warning', '')
    if 'warning' in r and 'th' not in r:
        return 'BYPASS', '這台影像不能用', '查光源、相機、鏡頭後再調', r['warning']
    chips = r.get('chips') or []
    bad = [f'晶片 {i}：{"、".join(c.get("flags") or [])}' for i, c in enumerate(chips) if c.get('flags')]
    if bad:
        noise = [i for i, c in enumerate(chips) if '雜訊壓不住' in (c.get('flags') or [])]
        cap = [i for i, c in enumerate(chips) if '點位過多，未收斂' in (c.get('flags') or [])]
        parts = ([f'晶片 {_chips_txt(noise)} 雜點壓不住'] if noise else []) + \
                ([f'晶片 {_chips_txt(cap)} 雜點太多，這輪沒調完'] if cap else [])
        return ('RETRY', '；'.join(parts) or '有晶片沒調好', '到檢查修正手動填這幾顆晶片的亮暗門檻，或等下一片自動重調',
                '；'.join(bad))
    plain, detail = [], []
    if r.get('dark_rel'):
        plain.append(f'這台比其他台暗（亮度 {r["dark_rel"][0]}，全片中位數 {r["dark_rel"][1]}）→ 可以用，建議查光源 / 相機')
    if r.get('warning'):
        detail.append(r['warning'])
    if r.get('note_loose'):
        ids = r.get('loose_chips')
        plain.append(f'晶片 {_chips_txt(ids)} 的門檻比其他晶片鬆（可能少抓缺陷）→ 可以用；要更嚴可到檢查修正手動調' if ids else
                     '部分晶片的門檻比其他晶片鬆（可能少抓缺陷）→ 可以用；要更嚴可到檢查修正手動調')
        detail.append(r['note_loose'])
    ncl = (r.get('artifact_counts') or {}).get('cluster', 0)
    if ncl >= CLUSTER_WARN:
        # 成串 / 直線不影響門檻、不進點缺陷標註，但可能是真的線狀缺陷（刮傷）或鏡頭 / 玻璃髒污 → 交人員看假點
        plain.append(f'有 {ncl} 顆成串或成直線的假點（疑似刮傷或髒污）→ 到檢查修正看假點')
        detail.append(f'成串/直線假點 {ncl} 顆（artifact_counts.cluster ≥ {CLUSTER_WARN}）')
    return 'OK', '；'.join(plain), '', '；'.join(detail)


def decide(r):
    """一台 CCD 的調參結果 → (狀態, why = 給人員看的白話＋該怎麼做, why_detail = 技術原文)。
    ERROR ：這台處理時程式丟例外（讀不到影像、服務斷線、worker 被砍）→ 其他台照常；算「不 OK」次數（連續達上限 → REVIEW）。
            Control 未認得的狀態一律當「沒結果」（可重調），所以不需改 Control 也能顯示。
    BYPASS：相機 / 光源 / 鏡頭問題（影像本身不可用）→ 這台不自動調參、不套用，立即通知人員查硬體；其他 CCD 照常。
    RETRY ：影像可用但調參不理想（雜訊壓不住、量不到 pitch、時間到）→ 換下一片再調；連續失敗達上限 → REVIEW。
    OK    ：可套用（「比其他 CCD 暗」等只告警，照常可用）。"""
    st, reason, act, detail = _decide(r)
    return st, (f'{reason} → {act}' if act else reason), detail


def state_key(scope, ccd):
    """連續不 OK 計數的鍵：同一型號 / 配方（scope）內的同一台 CCD。
    不能用玻璃資料夾名：線上轉檔每片一個新資料夾（P<片號>），計數永遠到不了上限。"""
    return f'{scope}/{ccd}' if scope else ccd


def apply_decisions(results, a):
    """每台 CCD 給狀態，並累計「連續調參不 OK」次數（狀態檔跨次保存，鍵見 state_key）；達 --max-tries 次 → 轉人員確認。
    OK 歸零；RETRY / ERROR 加一；BYPASS 不動（硬體問題，與調參無關）。
    BYPASS / REVIEW 的配方改名 RecipeInfo.rejected.xml（不會被當成可套用的配方），並寫 STATUS.txt；
    每台都寫 result.json（含 status / status_why / status_why_detail），略過 / 出錯的台在檢查修正頁也看得到原因。"""
    import time as _t
    path = os.path.expanduser(a.state)
    try:
        state = json.load(open(path))
    except Exception:
        state = {}
    scope = getattr(a, 'scope', '') or ''
    for r in results:
        st, reason, act, detail = _decide(r)
        why = f'{reason} → {act}' if act else reason
        s = state.setdefault(state_key(scope, r['ccd']), {'fails': 0, 'history': []})
        if st == 'OK':
            s['fails'] = 0
        elif st in ('RETRY', 'ERROR'):
            s['fails'] += 1
            if s['fails'] >= a.max_tries:
                detail = f'{st}：{reason}（{detail}）' if detail else f'{st}：{reason}'
                st, why = 'REVIEW', f'連續 {s["fails"]} 片都調不好（最近一次：{reason}）→ 請人員到檢查修正確認，手動調整後再套用'
            else:
                why = f'{why}（第 {s["fails"]}/{a.max_tries} 次）'
        s['last'] = st
        s['history'] = (s['history'] + [{'time': _t.strftime('%Y-%m-%d %H:%M:%S'), 'status': st, 'why': why,
                                         'glass': os.path.basename(os.path.normpath(a.glass))}])[-20:]
        r['status'], r['status_why'], r['status_why_detail'], r['fails'] = st, why, detail, s['fails']
        r['max_tries'] = a.max_tries
        d = os.path.join(a.out, r['ccd'])
        os.makedirs(d, exist_ok=True)
        rp = os.path.join(d, 'RecipeInfo.xml')
        if st in ('BYPASS', 'REVIEW') and os.path.exists(rp):
            os.replace(rp, os.path.join(d, 'RecipeInfo.rejected.xml'))
        open(os.path.join(d, 'STATUS.txt'), 'w').write(f'{st}\n{why}\n{detail}\n')
        try:
            json.dump(r, open(os.path.join(d, 'result.json.tmp'), 'w'), ensure_ascii=False, indent=1)
            os.replace(os.path.join(d, 'result.json.tmp'), os.path.join(d, 'result.json'))
        except (OSError, TypeError, ValueError) as e:
            print(f'⚠ {r["ccd"]} result.json 寫不進去：{e}')
    try:
        os.makedirs(os.path.dirname(path) or '.', exist_ok=True)
        json.dump(state, open(path + '.tmp', 'w'), ensure_ascii=False, indent=1)
        os.replace(path + '.tmp', path)
    except OSError:
        print(f'⚠ 狀態檔寫不進去：{path}（連續失敗次數不會累計）')
    n = {k: sum(r['status'] == k for r in results) for k in STATUS_TEXT}
    print('判定：' + '、'.join(f'{STATUS_TEXT[k]} {v} 台' for k, v in n.items() if v or k != 'ERROR'), flush=True)


def resheet(out_root, glass_dir=None):
    """由既有 result.json 重做候選小圖（不重跑 IP）。"""
    for f in sorted(glob.glob(os.path.join(out_root, 'IP*', 'result.json'))):
        r = json.load(open(f))
        if r.get('candidates') is None:
            continue
        g = r.get('glass_dir') or glass_dir
        paths = sorted(glob.glob(os.path.join(g, r['ccd'], '*_Origin*.tif'))) if g else None
        if paths:
            crops(paths, r['candidates'], os.path.join(os.path.dirname(f), 'candidates'), r['pitch_int'][0])


if __name__ == '__main__':
    if len(sys.argv) >= 3 and sys.argv[1] == '--resheet':
        resheet(sys.argv[2], sys.argv[3] if len(sys.argv) > 3 else None)
    else:
        main()
