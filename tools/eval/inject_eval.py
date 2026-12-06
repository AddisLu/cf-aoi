#!/usr/bin/env python3
"""
inject_eval — 植入缺陷量檢出率（新舊演算法比對 / 調參用；2026-12-06）

做法：取真實 L8A slice，在配方的晶片 ROI 內「中心 / 邊 / 角」植入已知大小、極性、對比的缺陷，
用 cfaoi_ip offline-file 跑多組設定，統計每組：
  - 檢出率：依位置（center / edge / corner）× 大小 × 對比 × 極性
  - 誤報：乾淨原圖（沒植入）的缺陷數（扣掉真值檔標 true 的）、植入圖中「不在植入點也不在原圖」的新增缺陷
  - 每張 GPU 時間（ResultInfo total_time_ms）與整體牆鐘
「非 1×1 都要檢出」= 所有大小 ≥ 2 px 的植入點在各對比等級的檢出率。

用法（Spark；需要 numpy + opencv 的 python）：
  python3 tools/eval/inject_eval.py --images "~/Addis/test image/T550QVN10_TGT_G" --ccds IP04,IP08 \
      --slices 3,10,27 --recipes ~/autotune_runs/TGT_G --ip ~/tmp/cfaoi_x/ip/build/cfaoi_ip \
      --configs tools/eval/configs_default.json --out /tmp/eval_TGT_G --budget-sec 300
  --recipes：底下有 IPnn/RecipeInfo.xml（自動調整產出；同夾有 DetectOptions.json 會轉成 --cascade-* / --edge-fill 參數）
  --configs：JSON 陣列，每組 {"name", "set": {配方欄位: 值}, "args": [cfaoi_ip 額外參數], "use_detect_opts": true/false}
  --budget-sec：整體時間上限，超過就停下、輸出已完成的部分（Addis：一輪實驗 3–5 分鐘）
結果：<out>/summary.json、<out>/summary.md（表格）
"""
import argparse
import glob
import json
import os
import random
import re
import shutil
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor

import numpy as np
import cv2

SHAPES = [(2, 1), (1, 2), (2, 2), (3, 3), (5, 5), (1, 8), (8, 1), (12, 12), (25, 25)]   # (寬, 高)；不含 1×1
LOCS = ['center', 'edge', 'corner']


# ── 配方 ────────────────────────────────────────────────────────────────────
def roi_blocks(xml):
    return re.findall(r'<DetectRoi>.*?</DetectRoi>', xml, flags=re.S)


def tag(blk, name, default=None):
    m = re.search(r'<%s>([^<]*)</%s>' % (name, name), blk)
    return m.group(1).strip() if m else default


def rois_of(xml, W):
    out = []
    for b in roi_blocks(xml):
        sx, sy, ex, ey = (int(float(tag(b, k, '-1'))) for k in ('StartX', 'StartY', 'EndX', 'EndY'))
        px, py = int(float(tag(b, 'PitchX', '26'))), int(float(tag(b, 'PitchY', '19')))
        if sx < 0: sx = 0
        if ex < 0: ex = W - 1
        out.append(dict(x0=sx, y0=sy, x1=ex, y1=ey, px=px, py=py))
    return out


def set_tags(xml, sets):
    """把 sets 的每個欄位套到每個 DetectRoi（有就改、沒有就加在 </DetectRoi> 前）。"""
    def fix(m):
        b = m.group(0)
        for k, v in sets.items():
            v = str(v)
            if re.search(r'<%s>[^<]*</%s>' % (k, k), b):
                b = re.sub(r'<%s>[^<]*</%s>' % (k, k), '<%s>%s</%s>' % (k, v, k), b)
            elif re.search(r'<%s\s*/>' % k, b):
                b = re.sub(r'<%s\s*/>' % k, '<%s>%s</%s>' % (k, v, k), b)
            else:
                b = b.replace('</DetectRoi>', '  <%s>%s</%s>\n    </DetectRoi>' % (k, v, k))
        return b
    return re.sub(r'<DetectRoi>.*?</DetectRoi>', fix, xml, flags=re.S)


def detect_opts_args(rdir):
    f = os.path.join(rdir, 'DetectOptions.json')
    if not os.path.exists(f):
        return []
    o = json.load(open(f))
    a = []
    if o.get('cascade_dark'): a += ['--cascade-dark', str(o['cascade_dark'])]
    if o.get('cascade_bright'): a += ['--cascade-bright', str(o['cascade_bright'])]
    if 'edge_fill' in o: a += ['--edge-fill', str(int(o['edge_fill']))]
    if 'edge_fill_guard' in o: a += ['--edge-fill-guard', str(int(o['edge_fill_guard']))]
    return a


# ── 植入 ────────────────────────────────────────────────────────────────────
def pick_points(rois, s, H, rng, contrasts, per_loc, avoid):
    """slice s 的植入清單：每個 ROI 依位置類別取點；回傳 [(x, y, w, h, polarity, contrast, loc)]（slice 本地座標）"""
    pts = []
    for r in rois:
        y0, y1 = r['y0'], r['y1']
        if y1 >= H or y0 >= H:                      # 拼接座標配方：取與本張相交的帶
            y0, y1 = max(y0 - s * H, 0), min(y1 - s * H, H - 1)
            if y1 <= y0:
                continue
            top_is_edge = r['y0'] >= s * H          # ROI 上緣在本張內才算邊
            bot_is_edge = r['y1'] < (s + 1) * H
        else:
            top_is_edge = bot_is_edge = True
        x0, x1 = r['x0'], r['x1']
        px, py = r['px'], r['py']
        if x1 - x0 < 8 * px + 30 or y1 - y0 < 8 * py + 30:     # 要放得下最大植入形狀（25）
            continue
        for loc in LOCS:
            for _ in range(per_loc):
                w, h = SHAPES[rng.randrange(len(SHAPES))]
                for _try in range(30):
                    if loc == 'center':
                        x = rng.randint(x0 + 4 * px, x1 - 4 * px - w)
                        y = rng.randint(y0 + 4 * py, y1 - 4 * py - h)
                    elif loc == 'edge':
                        side = rng.choice(['l', 'r'] + (['t'] if top_is_edge else []) + (['b'] if bot_is_edge else []))
                        d = rng.randint(1, int(1.5 * max(px, py)))       # 離 ROI 邊 1 ~ 1.5 pitch（舊版死區範圍內）
                        if side == 'l': x, y = x0 + d, rng.randint(y0 + 4 * py, y1 - 4 * py - h)
                        elif side == 'r': x, y = x1 - d - w, rng.randint(y0 + 4 * py, y1 - 4 * py - h)
                        elif side == 't': x, y = rng.randint(x0 + 4 * px, x1 - 4 * px - w), y0 + d
                        else: x, y = rng.randint(x0 + 4 * px, x1 - 4 * px - w), y1 - d - h
                    else:
                        if not (top_is_edge or bot_is_edge):
                            break
                        dx, dy = rng.randint(1, px), rng.randint(1, py)
                        left, top = rng.random() < 0.5, (top_is_edge if not bot_is_edge else (rng.random() < 0.5 if top_is_edge else False))
                        x = x0 + dx if left else x1 - dx - w
                        y = y0 + dy if top else y1 - dy - h
                    if y < 2 or y + h >= H - 2:
                        continue
                    if any(abs(x - ax) < 6 * px and abs(y - ay) < 6 * py for ax, ay in avoid):
                        continue
                    pol = rng.choice(['bright', 'dark'])
                    c = rng.choice(contrasts)
                    pts.append((x, y, w, h, pol, c, loc))
                    avoid.append((x, y))
                    break
    return pts


def inject(img, pts):
    out = img.astype(np.float32)
    for x, y, w, h, pol, c, _ in pts:
        patch = out[y:y + h, x:x + w]
        out[y:y + h, x:x + w] = patch * (1.0 + c) if pol == 'bright' else patch * (1.0 - c)
    return np.clip(out, 0, 255).astype(np.uint8)


# ── 執行 cfaoi_ip ───────────────────────────────────────────────────────────
def run_ip(ip, in_dir, recipe, out_dir, args, timeout):
    shutil.rmtree(out_dir, ignore_errors=True)
    os.makedirs(out_dir, exist_ok=True)
    cmd = [ip, '--mode', 'offline-file', '--input', in_dir, '--recipe', recipe, '--output', out_dir,
           '--no-save-images'] + args
    t0 = time.time()
    p = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    wall = time.time() - t0
    if p.returncode != 0:
        raise RuntimeError('cfaoi_ip 失敗（%d）：%s' % (p.returncode, (p.stderr or p.stdout)[-800:]))
    res = {}
    for f in glob.glob(os.path.join(out_dir, '**', '*_ResultInfo.json'), recursive=True):
        j = json.load(open(f))
        m = re.search(r'Origin(\d+)', j.get('panel_id', '') + os.path.basename(f))
        if not m:
            continue
        s = int(m.group(1))
        dets = []
        for roi in j.get('RoiInfoList', []):
            for d in roi.get('DefectInfoList', []):
                dets.append((d['X_Min'], d['Y_Min'], d['X_Max'], d['Y_Max'], d.get('Type', ''), d.get('Size', 0)))
        res[s] = dict(dets=dets, ms=j.get('total_time_ms', 0.0), cnt=j.get('DefectCnt', len(dets)))
    return res, wall


def overlaps(a, b, tol):
    return not (a[2] + tol < b[0] or b[2] + tol < a[0] or a[3] + tol < b[1] or b[3] + tol < a[1])


# ── 主流程 ──────────────────────────────────────────────────────────────────
def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--images', required=True)
    ap.add_argument('--ccds', required=True)
    ap.add_argument('--slices', default='3,15,27')
    ap.add_argument('--recipes', required=True)
    ap.add_argument('--ip', required=True)
    ap.add_argument('--configs', required=True)
    ap.add_argument('--out', required=True)
    ap.add_argument('--contrasts', default='0.2,0.35,0.5')
    ap.add_argument('--per-loc', type=int, default=4, help='每個 ROI 每種位置植入幾顆')
    ap.add_argument('--truth', default='')
    ap.add_argument('--seed', type=int, default=20261206)
    ap.add_argument('--tol', type=int, default=2)
    ap.add_argument('--budget-sec', type=float, default=300)
    ap.add_argument('--col-cal-dir', default='', help='tools/eval/col_table.py 的輸出夾；設定檔裡 "col_cal": true 的組會帶 --col-cal-dir 給 IP')
    ap.add_argument('--only', default='', help='只跑這幾組設定（逗號）')
    ap.add_argument('--tt-ms', type=float, default=17.0, help='每張 GPU 時間預算（L8B 28/27 台分配 ≈ 17 ms）；超過標「TT 不合規」')
    ap.add_argument('--jobs', type=int, default=6, help='同一台 CCD 的各組設定同時跑幾組（預設 6）')
    ap.add_argument('--fp-target', type=float, default=2.0,
                    help='有 calib 的設定：原圖平均每張誤報 ≤ 此值的最鬆門檻當操作點（同誤報水準下比檢出率）')
    ap.add_argument('--max-fp-per-slice', type=float, default=30.0,
                    help='快速淘汰：原圖（沒植入）平均每張誤報超過此值或觸頂 → 該設定標「不可行」，後面的 CCD 都不跑（Addis：大量檢出就直接回不可行）')
    a = ap.parse_args()

    t_start = time.time()
    images = os.path.expanduser(a.images)
    rng = random.Random(a.seed)
    contrasts = [float(c) for c in a.contrasts.split(',')]
    slices = [int(s) for s in a.slices.split(',')]
    configs = json.load(open(a.configs))
    if a.only:
        keep = set(a.only.split(','))
        configs = [c for c in configs if c['name'] in keep]
    truth = json.load(open(a.truth))['defects'] if a.truth else []
    os.makedirs(a.out, exist_ok=True)

    plan = {}          # ccd → {slice: pts}
    work = os.path.join(a.out, 'work')
    stats = {c['name']: dict(hit={}, n={}, fp_clean=0, fp_new=0, ms=[], wall=0.0, err='', dead='') for c in configs}
    stopped = ''
    for ccd in a.ccds.split(','):
        rdir = os.path.join(os.path.expanduser(a.recipes), ccd)
        rpath = os.path.join(rdir, 'RecipeInfo.xml')
        if not os.path.exists(rpath):
            print('[略過] %s 沒有配方 %s' % (ccd, rpath)); continue
        base_xml = open(rpath, encoding='utf-8').read()
        files = {}
        for s in slices:
            f = os.path.join(images, ccd, '%s_Origin%06d.tif' % (ccd, s))
            if os.path.exists(f): files[s] = f
        if not files:
            print('[略過] %s 找不到影像' % ccd); continue
        if all(stats[c['name']]['dead'] for c in configs):
            stopped = '全部設定都已淘汰'; break
        H, W = cv2.imread(next(iter(files.values())), cv2.IMREAD_UNCHANGED).shape[:2]
        rois = rois_of(base_xml, W)
        clean_dir = os.path.join(work, ccd, 'clean'); inj_dir = os.path.join(work, ccd, 'inj')
        os.makedirs(clean_dir, exist_ok=True); os.makedirs(inj_dir, exist_ok=True)
        avoid = [(t['x'], t['y']) for t in truth if t['ccd'] == ccd]
        plan[ccd] = {}
        for s, f in files.items():
            img = cv2.imread(f, cv2.IMREAD_UNCHANGED)
            dst = os.path.join(clean_dir, os.path.basename(f))
            if not os.path.exists(dst): os.symlink(f, dst)
            pts = pick_points(rois, s, H, rng, contrasts, a.per_loc, list(avoid) + [(t['x'], t['y']) for t in truth if t['ccd'] == ccd and t['slice'] == s])
            plan[ccd][s] = pts
            cv2.imwrite(os.path.join(inj_dir, os.path.basename(f)), inject(img, pts))

        def run_config(c):
            st = stats[c['name']]
            if st['dead'] or time.time() - t_start > a.budget_sec:
                return
            args = (detect_opts_args(rdir) if c.get('use_detect_opts', True) else []) + c.get('args', [])
            if c.get('col_cal') and a.col_cal_dir:
                args = args + ['--col-cal-dir', os.path.abspath(os.path.expanduser(a.col_cal_dir))]
            rp = os.path.join(work, ccd, 'recipe_%s.xml' % c['name'])
            out_clean = os.path.join(work, ccd, 'out_clean_' + c['name'])
            w2 = 0.0
            try:
                calib = c.get('calib')            # [[BTH, DTH], …] 由嚴到鬆（越鬆誤報越多 → 單調）
                clean, w1 = None, 0.0
                if calib:
                    cache = {}
                    def probe(k):                 # 回傳 (可行, 結果)
                        nonlocal w1
                        if k not in cache:
                            th = calib[k]
                            open(rp, 'w', encoding='utf-8').write(set_tags(base_xml, dict(c.get('set', {}), BrightThreshold=th[0], DarkThreshold=th[1])))
                            cr, w = run_ip(a.ip, clean_dir, rp, out_clean, args, a.budget_sec)
                            w1 += w
                            cn = [v['cnt'] for v in cr.values()] or [0]
                            cache[k] = (max(cn) < 10000 and sum(cn) / len(cn) <= a.fp_target, cr, sum(cn) / len(cn))
                        return cache[k]
                    ok0 = probe(0)
                    if not ok0[0]:
                        st['dead'] = '不可行：%s 最嚴門檻 %s 原圖平均每張就 %.0f 顆' % (ccd, calib[0], ok0[2])
                        st['wall'] += w1
                        print('[淘汰] %-22s %s' % (c['name'], st['dead']), flush=True)
                        return
                    lo, hi = 0, len(calib) - 1    # 二分：找最後一個可行（lo 一定可行）
                    while lo < hi:
                        mid = (lo + hi + 1) // 2
                        if probe(mid)[0]: lo = mid
                        else: hi = mid - 1
                    chosen, clean = calib[lo], cache[lo][1]
                    st.setdefault('th', {})[ccd] = chosen
                    open(rp, 'w', encoding='utf-8').write(set_tags(base_xml, dict(c.get('set', {}), BrightThreshold=chosen[0], DarkThreshold=chosen[1])))
                    print('[校準] %-22s %s 門檻 %s（試 %d 次）' % (c['name'], ccd, chosen, len(cache)), flush=True)
                else:
                    open(rp, 'w', encoding='utf-8').write(set_tags(base_xml, c.get('set', {})))
                    clean, w1 = run_ip(a.ip, clean_dir, rp, out_clean, args, a.budget_sec)
                cnts = [v['cnt'] for v in clean.values()] or [0]
                avg = sum(cnts) / len(cnts)
                if max(cnts) >= 10000 or avg > a.max_fp_per_slice:
                    st['dead'] = '不可行：%s 原圖平均每張 %.0f 顆（最多 %d）' % (ccd, avg, max(cnts))
                    st['wall'] += w1
                    print('[淘汰] %-22s %s' % (c['name'], st['dead']), flush=True)
                    return
                injr, w2 = run_ip(a.ip, inj_dir, rp, os.path.join(work, ccd, 'out_inj_' + c['name']), args, a.budget_sec)
            except Exception as e:
                st['err'] = str(e)[:400]; print('[錯誤] %s %s：%s' % (c['name'], ccd, st['err'])); return
            st['wall'] += w1 + w2
            for s, pts in plan[ccd].items():
                cd = clean.get(s, dict(dets=[], ms=0)); idet = injr.get(s, dict(dets=[], ms=0))
                st['ms'] += [cd['ms'], idet['ms']]
                tpos = [(t['x'], t['y']) for t in truth if t['ccd'] == ccd and t['slice'] == s and t['label']]
                st['fp_clean'] += sum(1 for d in cd['dets'] if not any(d[0] - 5 <= x <= d[2] + 5 and d[1] - 5 <= y <= d[3] + 5 for x, y in tpos))
                used = set()
                for (x, y, w, h, pol, con, loc) in pts:
                    rect = (x, y, x + w - 1, y + h - 1)
                    hit = False
                    for k, d in enumerate(idet['dets']):
                        if overlaps(rect, d, a.tol):
                            hit = True; used.add(k)
                    key = '%s|%dx%d|%.2f|%s' % (loc, w, h, con, pol)
                    st['n'][key] = st['n'].get(key, 0) + 1
                    st['hit'][key] = st['hit'].get(key, 0) + (1 if hit else 0)
                for k, d in enumerate(idet['dets']):
                    if k in used: continue
                    if not any(overlaps(d, e, 3) for e in cd['dets']):
                        st['fp_new'] += 1
            print('[完成] %-22s %s  %.1f s' % (c['name'], ccd, w1 + w2), flush=True)

        # 各組設定平行跑（GPU 用量小、時間多在讀圖與 IP 啟動；Addis：「請根據第一輪經驗加快驗證速度」）
        with ThreadPoolExecutor(max_workers=max(1, a.jobs)) as ex:
            list(ex.map(run_config, configs))
        if time.time() - t_start > a.budget_sec:
            stopped = '超過時間上限 %.0f s（%s 之後沒跑）' % (a.budget_sec, ccd)
        if stopped: break

    # ── 彙總 ──
    def agg(st, f):
        n = h = 0
        for k, v in st['n'].items():
            loc, sz, con, pol = k.split('|')
            if f(loc, sz, float(con), pol):
                n += v; h += st['hit'][k]
        return h, n
    lines = ['# 植入缺陷檢出率', '', '影像 `%s`，CCD %s，slice %s，對比 %s，seed %d%s' % (
        a.images, a.ccds, a.slices, a.contrasts, a.seed, '（%s）' % stopped if stopped else ''), '']
    hdr = '| 設定 | 全部 | 中心 | 邊 | 角 | ' + ' | '.join('對比 %.2f' % c for c in contrasts) + ' | 2px 級 | 誤報(原圖) | 新增誤報 | GPU ms/張 | 錯誤 |'
    lines += [hdr, '|' + '---|' * (hdr.count('|') - 1)]
    summary = {}
    for c in configs:
        st = stats[c['name']]
        def pct(f):
            h, n = agg(st, f)
            return ('%.1f%% (%d/%d)' % (100.0 * h / n, h, n)) if n else '—', h, n
        row = [pct(lambda *_: True)[0]] + [pct(lambda l, *_ , L=L: l == L)[0] for L in LOCS]
        row += [pct(lambda l, s, con, p, C=C: abs(con - C) < 1e-6)[0] for C in contrasts]
        row += [pct(lambda l, s, con, p: s in ('2x1', '1x2', '2x2'))[0]]
        ms = [m for m in st['ms'] if m] or [0]
        avg_ms = sum(ms) / len(ms)
        tt = ('TT 不合規（%.0f > %.0f ms）' % (avg_ms, a.tt_ms)) if avg_ms > a.tt_ms else ''
        row += [str(st['fp_clean']), str(st['fp_new']), '%.2f' % avg_ms, '；'.join(x for x in (st['dead'], st['err'][:60], tt) if x)]
        lines.append('| %s | %s |' % (c['name'], ' | '.join(row)))
        miss = sorted(((st['n'][k] - st['hit'][k], k) for k in st['n'] if st['hit'][k] < st['n'][k]), reverse=True)[:12]
        summary[c['name']] = dict(stats=st, worst_miss=miss)
    lines += ['', '## 各設定漏抓最多的類別（位置|大小|對比|極性：漏 / 共）', '']
    for c in configs:
        st = stats[c['name']]
        miss = summary[c['name']]['worst_miss']
        th = st.get('th', {})
        verdict = '；'.join('%s %d/%d' % (k, m, st['n'][k]) for m, k in miss) or ('全中' if st['n'] else '未測（' + (st['dead'] or st['err'] or '沒有植入點') + '）')
        lines.append('- **%s**：' % c['name'] + verdict +
                     ('（校準門檻 %s）' % '、'.join('%s=%s' % kv for kv in th.items()) if th else ''))
    json.dump(summary, open(os.path.join(a.out, 'summary.json'), 'w'), ensure_ascii=False, indent=1)
    open(os.path.join(a.out, 'summary.md'), 'w').write('\n'.join(lines) + '\n')
    print('\n'.join(lines))
    print('總時間 %.0f s' % (time.time() - t_start))


if __name__ == '__main__':
    main()
