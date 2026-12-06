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
    ap.add_argument('--tt-ms', type=float, default=10.0)
    ap.add_argument('--col-cal-dir', default='', help='tools/eval/col_table.py 的輸出夾（IPnn.colcal）；設定檔裡 "col_cal": true 的組會帶 --col-cal-dir 給 IP')
    ap.add_argument('--pitch-table', default='', help='tools/eval/pitch_table.py 的輸出；RowStat 設定會把該台的週期表寫進配方（不做每張校準）')
    ap.add_argument('--all-truth', action='store_true', help='自建的弱缺陷也列入必須抓到')
    ap.add_argument('--per-ccd', type=int, default=1, help='1 = 每台 CCD 各自校準門檻（預設，同生產）；0 = 全部台共用一組')
    ap.add_argument('--max-avg', type=float, default=30.0, help='抓齊時每張平均缺陷數上限（超過 = 誤報過多，淘汰）')
    a = ap.parse_args()
    t0 = time.time()
    images = os.path.expanduser(a.images)
    truth = json.load(open(a.truth))['defects']
    # 等級：A = Addis 確認 / 舊機台報告（必須抓到）；B = Claude 自建的弱缺陷（2–3 px、對比約 0.1；只統計抓到幾顆，不列入淘汰條件，
    # 除非 --all-truth）。Addis：「後續上線不會用這麼嚴苛的條件(>1x1就檢出)」。
    for t in truth:
        if a.all_truth or not t['label']:
            t['tier'] = 'A'
        elif 'tier' not in t:
            t['tier'] = 'B' if 'Claude' in t.get('src', '') else 'A'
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

    ptabs = json.load(open(a.pitch_table)) if a.pitch_table else {}

    def ptab_sets(ccd):
        e = ptabs.get(ccd)
        if not e:
            return {}
        n = len(e['knots_x']); W = e['width']
        vals = [sum(c * ((x / W) ** (2 - i)) for i, c in enumerate(e['fit'])) for x in e['knots_x']]   # 用擬合的平滑曲線
        return {'PitchTableX': ','.join('%.4f' % v for v in vals), 'PitchTableW': W}

    def near(t, dets):
        return any(d[0] - a.tol <= t['x'] <= d[2] + a.tol and d[1] - a.tol <= t['y'] <= d[3] + a.tol for d in dets)

    def evaluate(c, th, ccds):
        sets = dict(c.get('set', {}))
        if th is not None:
            sets.update(BrightThreshold=th[0], DarkThreshold=th[1])
        tag = c['name'] + ('_%s_%s' % tuple(th) if th else '')
        out = {}
        for ccd in ccds:
            d = in_dirs[ccd]
            rp = os.path.join(work, 'r_%s_%s.xml' % (tag, ccd))
            per = dict(sets, **ptab_sets(ccd)) if (c.get('pitch_table', True) and 'RowStat' in str(sets.get('M_AlgorithmWayCompare', ''))) else sets
            open(rp, 'w').write(set_tags(bases[ccd], per))
            xargs = list(c.get('args', [])) + (['--col-cal-dir', os.path.abspath(os.path.expanduser(a.col_cal_dir))] if (c.get('col_cal') and a.col_cal_dir) else [])
            out[ccd] = run_ip(a.ip, d, rp, os.path.join(work, 'o_%s_%s' % (tag, ccd)), xargs, a.budget_sec)
        miss, fhit, tot, ms, hits, b_hit, b_tot = [], 0, [], [], set(), 0, 0
        for ti, t in enumerate(truth):
            if t['ccd'] not in out:
                continue
            r = out[t['ccd']].get(t['slice'])
            if r is None:
                continue
            hit = near(t, r['dets'])
            if t['label'] and t['tier'] == 'B':
                b_tot += 1; b_hit += 1 if hit else 0
                continue
            if t['label'] and hit:
                hits.add(ti)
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
        return dict(miss=miss, false_hits=fhit, avg_cnt=sum(tot) / max(len(tot), 1), n_slices=len(tot), ms_list=ms, b_hit=b_hit, b_tot=b_tot,
                    ms=(ms[len(ms) // 2] if ms else 0.0), th=th, flood=flood, hits=hits)

    def calibrate(c, ccds):
        """回傳 (狀態字串, 結果 dict)。ccds = 這次一起校準的台（每台各自校準時只有一台）。"""
        need = {i for i, t in enumerate(truth) if t['label'] and t['tier'] == 'A' and t['ccd'] in ccds}
        calib = c.get('calib')
        if not calib:
            r = evaluate(c, None, ccds)
            return (('漏 %d 顆' % len(r['miss'])) if r['miss'] else '可行'), r
        # 亮 / 暗分開校準（TGT_G 真缺陷幾乎都是暗點、誤報多為 2–3 px 亮點 → 共用門檻會為了暗點把亮端也放鬆）
        B = [t[0] for t in calib]; D = [t[1] for t in calib]
        cache = {}
        def ev(kb, kd):
            if (kb, kd) not in cache: cache[(kb, kd)] = evaluate(c, [B[kb], D[kd]], ccds)
            return cache[(kb, kd)]
        if ev(0, 0)['flood']:
            return '最嚴門檻 %s 就爆量' % (calib[0],), ev(0, 0)
        def loosest(axis):                     # 另一軸最嚴時，這一軸不爆量的最鬆
            lo, hi = 0, len(calib) - 1
            while lo < hi:
                mid = (lo + hi + 1) // 2
                r = ev(mid, 0) if axis == 'b' else ev(0, mid)
                if not r['flood']: lo = mid
                else: hi = mid - 1
            return lo
        kb_max, kd_max = loosest('b'), loosest('d')
        hb, hd = ev(kb_max, 0)['hits'], ev(0, kd_max)['hits']
        if need - (hb | hd):                   # 亮、暗各自放到最鬆（另一端最嚴）都抓不到的才淘汰
            r = dict(ev(kb_max, 0) if len(hb) >= len(hd) else ev(0, kd_max))
            r['miss'] = ['%s s%d (%d,%d)' % (truth[i]['ccd'], truth[i]['slice'], truth[i]['x'], truth[i]['y']) for i in sorted(need - (hb | hd))]
            return '亮 / 暗各自放到不爆量最鬆（亮 %s、暗 %s）仍漏 %d 顆' % (B[kb_max], D[kd_max], len(r['miss'])), r
        base_hit = ev(0, 0)['hits']
        need_d = (need & hd) - base_hit - hb
        need_b = (need & hb) - base_hit - hd
        def tight(axis, target, kmax):         # 抓齊 target 的最嚴索引
            if not target: return 0
            lo, hi = 0, kmax
            while lo < hi:
                mid = (lo + hi) // 2
                h = (ev(0, mid) if axis == 'd' else ev(mid, 0))['hits']
                if target <= h: hi = mid
                else: lo = mid + 1
            return lo
        kd = tight('d', need_d, kd_max); kb = tight('b', need_b, kb_max)
        r = ev(kb, kd)
        if r['miss'] or r['flood']:            # 兩端合起來才爆量或還有漏 → 逐步放寬（不超過各自最鬆）
            for k in range(max(kb, kd), max(kb_max, kd_max) + 1):
                r2 = ev(max(kb, min(k, kb_max)), max(kd, min(k, kd_max)))
                if not r2['miss'] and not r2['flood']:
                    r = r2; break
        if r['flood']: return '亮暗合起來爆量', r
        if r['miss']: return '漏 %d 顆' % len(r['miss']), r
        return '可行', r

    results = {}

    def run_config(c):
        if time.time() - t0 > a.budget_sec:
            results[c['name']] = dict(status='沒跑（超時）'); return
        try:
            groups = [[ccd] for ccd in sorted(in_dirs)] if a.per_ccd else [sorted(in_dirs)]
            parts = [(g, *calibrate(c, g)) for g in groups]   # 每台 CCD 各自校準門檻（生產上每台本來就有自己的門檻）
            miss = [m for _, _, r in parts for m in r['miss']]
            n = sum(r['n_slices'] for _, _, r in parts)
            avg = sum(r['avg_cnt'] * r['n_slices'] for _, _, r in parts) / max(n, 1)
            ms = sorted(x for _, _, r in parts for x in r['ms_list'])
            bad = ['%s：%s' % (','.join(g), st) for g, st, _ in parts if st != '可行']
            fixed = not c.get('calib')
            r = dict(miss=miss, false_hits=sum(r['false_hits'] for _, _, r in parts), avg_cnt=avg,
                     ms=(ms[len(ms) // 2] if ms else 0.0),
                     b_hit=sum(r['b_hit'] for _, _, r in parts), b_tot=sum(r['b_tot'] for _, _, r in parts),
                     th=('固定 [%s, %s]' % (c['set'].get('BrightThreshold'), c['set'].get('DarkThreshold'))) if fixed else
                        '；'.join('%s %s' % (','.join(g), r['th']) for g, _, r in parts))
            if bad:
                st = '淘汰：' + '；'.join(bad)
            elif avg > a.max_avg:
                st = '淘汰：抓齊時每張 %.0f 顆（誤報過多 > %.0f）' % (avg, a.max_avg)
            else:
                st = '可行'
            results[c['name']] = dict(status=st, **r)
        except Exception as e:
            results[c['name']] = dict(status='錯誤：' + str(e)[:200])
        print('[完成] %-22s %s' % (c['name'], results[c['name']]['status']), flush=True)

    with ThreadPoolExecutor(max_workers=a.jobs) as ex:
        list(ex.map(run_config, configs))

    # 速度另外量（Addis：「目前已有標準答案，這個測試應該很快才對」）：校準 / 準確度可以平行跑（結果不受影響），
    # 只有 GPU 時間會被平行干擾 → 校準完，對每組用它最後的門檻「單獨」再跑一次量真實速度。
    if a.jobs > 1:
        for c in configs:
            r = results.get(c['name'])
            if not r or 'th' not in r or r.get('status', '').startswith('錯誤'):
                continue
            ths = {}
            if not c.get('calib'):
                ms = []
                for ccd in sorted(in_dirs):
                    ms += evaluate(c, None, [ccd])['ms_list']
                ms.sort()
                if ms: r['ms'] = ms[len(ms) // 2]
                continue
            for part in str(r['th']).split('；'):
                m = re.match(r'\s*(\S+)\s+\[(.*?),\s*(.*?)\]', part)
                if m: ths[m.group(1)] = [m.group(2), m.group(3)]
            ms = []
            for ccd in sorted(in_dirs):
                th = ths.get(ccd) or (next(iter(ths.values())) if ths else None)
                if th is None:
                    continue
                rr = evaluate(c, th, [ccd])
                ms += rr['ms_list']
            ms.sort()
            if ms:
                r['ms'] = ms[len(ms) // 2]
                r['ms_solo'] = True
        print('（速度：各組單獨重跑一次，中位數、去暖機）', flush=True)

    nt = sum(1 for t in truth if t['label'] and t['tier'] == 'A'); nf = sum(1 for t in truth if not t['label'])
    nb = sum(1 for t in truth if t['label'] and t['tier'] == 'B')
    lines = ['# 標準答案比對（%s）' % os.path.basename(a.truth), '',
             '必抓真缺陷 %d 顆（另有自建弱缺陷 %d 顆只統計）、已知誤判 %d 顆；ROI：%s（沒有配方的台用整張，pitch %s）。門檻 [亮, 暗] 分開、%s校準：各自取抓齊該極性真缺陷的最嚴值' % (nt, nb, nf, a.recipes or '整張', a.pitch, '每台' if a.per_ccd else '全部台共用'), '',
             '| 設定 | 結果 | 門檻 | 弱缺陷抓到（不列入淘汰） | 已知誤判被報 | 每張平均缺陷數 | GPU ms/張（單獨重跑的中位數、去暖機）| TT |', '|---|---|---|---|---|---|---|---|']
    order = sorted(configs, key=lambda c: (len(results.get(c['name'], {}).get('miss', [])) if 'miss' in results.get(c['name'], {}) else 999,
                                           results.get(c['name'], {}).get('ms', 1e9)))
    for c in order:
        r = results.get(c['name'], {})
        ms = r.get('ms', 0)
        lines.append('| %s | %s | %s | %s | %s | %s | %s | %s |' % (
            c['name'], r.get('status', ''), r.get('th', ''), ('%d/%d' % (r['b_hit'], r['b_tot'])) if 'b_tot' in r else '', r.get('false_hits', ''),
            ('%.1f' % r['avg_cnt']) if 'avg_cnt' in r else '', ('%.2f' % ms) if ms else '',
            ('✗ %.0f>%.0f' % (ms, a.tt_ms)) if ms > a.tt_ms else ('✓' if ms else '')))
    lines += ['', '## 漏抓明細', '']
    for c in configs:
        r = results.get(c['name'], {})
        if r.get('miss'):
            lines.append('- **%s**：%s' % (c['name'], '；'.join(r['miss'])))
    open(os.path.join(a.out, 'summary.md'), 'w').write('\n'.join(lines) + '\n')
    for v in results.values(): v.pop('hits', None)
    json.dump(results, open(os.path.join(a.out, 'summary.json'), 'w'), ensure_ascii=False, indent=1)
    print('\n'.join(lines))
    print('總時間 %.0f s' % (time.time() - t0))


if __name__ == '__main__':
    main()
