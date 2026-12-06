#!/usr/bin/env python3
"""
truth_eval — 用標準答案（tools/autotune/truth/<型號>.json）淘汰演算法方案、再比速度（2026-12-06）

Addis：「後續和標準答案不同的即可跳出，再比較速度」。每組設定：
  1. 門檻由嚴到鬆（configs 的 calib）二分找「抓齊全部真缺陷（label=true）」的最嚴門檻
     → 找不到 = 淘汰（列出漏的點）
  2. 在那個門檻下：已知誤判（label=false）被報幾顆、這些 slice 平均每張總缺陷數、GPU ms/張
配方：每台用一個整張 ROI 的配方（pitch 依 --pitch），各組設定只改演算法欄位 → 公平比較，不受自動調整配方好壞影響。
用法：
  python3 tools/eval/truth_eval.py --images "~/Addis/test image/T550QVN10_TGT_G" --truth tools/autotune/truth/T550QVN10_TGT_G.json \
      --pitch 26x18 --ip <cfaoi_ip> --configs tools/eval/configs_r2.json --out /tmp/te_G --budget-sec 300
"""
import argparse
import glob
import json
import os
import re
import shutil
import subprocess
import time
from concurrent.futures import ThreadPoolExecutor

import cv2

BASE = """<?xml version="1.0" encoding="utf-8"?>
<Recipe>
  <DetectRoiList>
    <DetectRoi>
      <StartX>0</StartX><StartY>0</StartY><EndX>{ex}</EndX><EndY>{ey}</EndY>
      <PitchX>{px}</PitchX><PitchY>{py}</PitchY><SearchX>1</SearchX><SearchY>1</SearchY>
      <M_AlgorithmWayCompare>Awc_None</M_AlgorithmWayCompare><AlgorithmCompare>DIV</AlgorithmCompare>
      <BrightThreshold>1.4</BrightThreshold><DarkThreshold>0.6</DarkThreshold>
    </DetectRoi>
  </DetectRoiList>
  <DetectIoiList />
</Recipe>
"""


def set_tags(xml, sets):
    def fix(m):
        b = m.group(0)
        for k, v in sets.items():
            v = str(v)
            if re.search(r'<%s>[^<]*</%s>' % (k, k), b):
                b = re.sub(r'<%s>[^<]*</%s>' % (k, k), '<%s>%s</%s>' % (k, v, k), b)
            else:
                b = b.replace('</DetectRoi>', '<%s>%s</%s></DetectRoi>' % (k, v, k))
        return b
    return re.sub(r'<DetectRoi>.*?</DetectRoi>', fix, xml, flags=re.S)


def run_ip(ip, in_dir, recipe, out_dir, args, timeout):
    shutil.rmtree(out_dir, ignore_errors=True)
    os.makedirs(out_dir, exist_ok=True)
    p = subprocess.run([ip, '--mode', 'offline-file', '--input', in_dir, '--recipe', recipe, '--output', out_dir,
                        '--no-save-images'] + args, capture_output=True, text=True, timeout=timeout)
    if p.returncode != 0:
        raise RuntimeError((p.stderr or p.stdout)[-600:])
    res = {}
    for f in glob.glob(os.path.join(out_dir, '**', '*_ResultInfo.json'), recursive=True):
        j = json.load(open(f))
        m = re.search(r'Origin(\d+)', j.get('panel_id', '') + os.path.basename(f))
        if not m:
            continue
        dets = [(d['X_Min'], d['Y_Min'], d['X_Max'], d['Y_Max']) for r in j.get('RoiInfoList', []) for d in r.get('DefectInfoList', [])]
        res[int(m.group(1))] = dict(dets=dets, ms=j.get('total_time_ms', 0.0), cnt=j.get('DefectCnt', len(dets)))
    return res


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--images', required=True)
    ap.add_argument('--truth', required=True)
    ap.add_argument('--pitch', required=True)
    ap.add_argument('--ip', required=True)
    ap.add_argument('--configs', required=True)
    ap.add_argument('--out', required=True)
    ap.add_argument('--recipes', default='', help='底下有 IPnn/RecipeInfo.xml（用實際晶片 ROI；沒有的台用整張）')
    ap.add_argument('--tol', type=int, default=4)
    ap.add_argument('--jobs', type=int, default=6)
    ap.add_argument('--budget-sec', type=float, default=300)
    ap.add_argument('--tt-ms', type=float, default=17.0)
    ap.add_argument('--max-avg', type=float, default=30.0, help='抓齊時每張平均缺陷數上限（超過 = 誤報過多，淘汰）')
    a = ap.parse_args()
    t0 = time.time()
    images = os.path.expanduser(a.images)
    truth = json.load(open(a.truth))['defects']
    configs = json.load(open(a.configs))
    px, py = a.pitch.lower().split('x')
    work = os.path.join(a.out, 'work')
    os.makedirs(work, exist_ok=True)
    # 每台 CCD：只放有標註的 slice
    ccds = {}
    for t in truth:
        ccds.setdefault(t['ccd'], set()).add(t['slice'])
    in_dirs = {}
    shape = None
    for ccd, ss in ccds.items():
        d = os.path.join(work, 'in_' + ccd)
        os.makedirs(d, exist_ok=True)
        for s in ss:
            f = os.path.join(images, ccd, '%s_Origin%06d.tif' % (ccd, s))
            if os.path.exists(f):
                dst = os.path.join(d, os.path.basename(f))
                if not os.path.exists(dst):
                    os.symlink(f, dst)
                if shape is None:
                    shape = cv2.imread(f, cv2.IMREAD_UNCHANGED).shape
        in_dirs[ccd] = d
    H, W = shape[:2]
    base = BASE.format(ex=W - 1, ey=H - 1, px=px, py=py)
    bases = {}
    for ccd in in_dirs:
        rp0 = os.path.join(os.path.expanduser(a.recipes), ccd, 'RecipeInfo.xml') if a.recipes else ''
        bases[ccd] = open(rp0, encoding='utf-8').read() if rp0 and os.path.exists(rp0) else base
    print('用實際配方 ROI 的台：%s' % ','.join(sorted(c for c in in_dirs if bases[c] is not base)) or '無', flush=True)

    def near(t, dets):
        return any(d[0] - a.tol <= t['x'] <= d[2] + a.tol and d[1] - a.tol <= t['y'] <= d[3] + a.tol for d in dets)

    def evaluate(c, th):
        sets = dict(c.get('set', {}))
        if th is not None:
            sets.update(BrightThreshold=th[0], DarkThreshold=th[1])
        tag = c['name'] + ('_%s_%s' % tuple(th) if th else '')
        out = {}
        for ccd, d in in_dirs.items():
            rp = os.path.join(work, 'r_%s_%s.xml' % (tag, ccd))
            open(rp, 'w').write(set_tags(bases[ccd], sets))
            out[ccd] = run_ip(a.ip, d, rp, os.path.join(work, 'o_%s_%s' % (tag, ccd)), c.get('args', []), a.budget_sec)
        miss, fhit, tot, ms = [], 0, [], []
        for t in truth:
            r = out.get(t['ccd'], {}).get(t['slice'])
            if r is None:
                continue
            hit = near(t, r['dets'])
            if t['label'] and not hit:
                miss.append('%s s%d (%d,%d)' % (t['ccd'], t['slice'], t['x'], t['y']))
            if not t['label'] and hit:
                fhit += 1
        for ccd, rr in out.items():
            ordered = [rr[k] for k in sorted(rr)]
            for i, r in enumerate(ordered):
                tot.append(r['cnt'])
                if i > 0 or len(ordered) == 1:    # 每個行程第一張含 CUDA 暖機（spark-02 實測約 40 ms）→ 不算進速度
                    ms.append(r['ms'])
        ms.sort()
        flood = any(x >= 10000 for x in tot)
        return dict(miss=miss, false_hits=fhit, avg_cnt=sum(tot) / max(len(tot), 1), ms=(ms[len(ms) // 2] if ms else 0.0), th=th, flood=flood)

    results = {}

    def run_config(c):
        if time.time() - t0 > a.budget_sec:
            results[c['name']] = dict(status='沒跑（超時）'); return
        try:
            calib = c.get('calib')
            if not calib:
                r = evaluate(c, None)
                st = ('淘汰：漏 %d 顆' % len(r['miss'])) if r['miss'] else ('可行' if r['avg_cnt'] <= a.max_avg else '淘汰：每張 %.0f 顆（誤報過多）' % r['avg_cnt'])
                results[c['name']] = dict(status=st, **r); return
            cache = {}
            def ev(k):
                if k not in cache: cache[k] = evaluate(c, calib[k])
                return cache[k]
            # 1) 找最鬆而且不爆量（每張 < 10000）的門檻：爆量會被判 NG 並截斷，再鬆沒有意義
            lo, hi = 0, len(calib) - 1
            if ev(0)['flood']:
                results[c['name']] = dict(status='淘汰：最嚴門檻 %s 就爆量' % (calib[0],), **ev(0)); return
            while lo < hi:
                mid = (lo + hi + 1) // 2
                if not ev(mid)['flood']: lo = mid
                else: hi = mid - 1
            loose = lo
            if ev(loose)['miss']:
                r = ev(loose)
                results[c['name']] = dict(status='淘汰：不爆量的最鬆門檻 %s 仍漏 %d 顆' % (calib[loose], len(r['miss'])), **r); return
            # 2) 在 0..loose 裡找抓齊全部真缺陷的最嚴門檻（誤報最少）
            lo, hi = 0, loose
            while lo < hi:
                mid = (lo + hi) // 2
                if not ev(mid)['miss']: hi = mid
                else: lo = mid + 1
            r = ev(lo)
            st = '可行' if r['avg_cnt'] <= a.max_avg else '淘汰：抓齊時每張 %.0f 顆（誤報過多 > %.0f）' % (r['avg_cnt'], a.max_avg)
            results[c['name']] = dict(status=st, tries=len(cache), **r)
        except Exception as e:
            results[c['name']] = dict(status='錯誤：' + str(e)[:200])
        print('[完成] %-22s %s' % (c['name'], results[c['name']]['status']), flush=True)

    with ThreadPoolExecutor(max_workers=a.jobs) as ex:
        list(ex.map(run_config, configs))

    nt = sum(1 for t in truth if t['label']); nf = len(truth) - nt
    lines = ['# 標準答案比對（%s）' % os.path.basename(a.truth), '',
             '真缺陷 %d 顆、已知誤判 %d 顆；ROI：%s（沒有配方的台用整張，pitch %s）。門檻：可行者 = 抓齊全部真缺陷的最嚴門檻；淘汰者 = 不爆量的最鬆門檻' % (nt, nf, a.recipes or '整張', a.pitch), '',
             '| 設定 | 結果 | 門檻 | 已知誤判被報 | 每張平均缺陷數 | GPU ms/張（中位數、去暖機；平行跑會偏高）| TT |', '|---|---|---|---|---|---|---|']
    order = sorted(configs, key=lambda c: (len(results.get(c['name'], {}).get('miss', [])) if 'miss' in results.get(c['name'], {}) else 999,
                                           results.get(c['name'], {}).get('ms', 1e9)))
    for c in order:
        r = results.get(c['name'], {})
        ms = r.get('ms', 0)
        lines.append('| %s | %s | %s | %s | %s | %s | %s |' % (
            c['name'], r.get('status', ''), r.get('th', ''), r.get('false_hits', ''),
            ('%.1f' % r['avg_cnt']) if 'avg_cnt' in r else '', ('%.2f' % ms) if ms else '',
            ('✗ %.0f>%.0f' % (ms, a.tt_ms)) if ms > a.tt_ms else ('✓' if ms else '')))
    lines += ['', '## 漏抓明細', '']
    for c in configs:
        r = results.get(c['name'], {})
        if r.get('miss'):
            lines.append('- **%s**：%s' % (c['name'], '；'.join(r['miss'])))
    open(os.path.join(a.out, 'summary.md'), 'w').write('\n'.join(lines) + '\n')
    json.dump(results, open(os.path.join(a.out, 'summary.json'), 'w'), ensure_ascii=False, indent=1)
    print('\n'.join(lines))
    print('總時間 %.0f s' % (time.time() - t0))


if __name__ == '__main__':
    main()
