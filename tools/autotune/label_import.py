#!/usr/bin/env python3
"""
label_import — 把標註頁匯出的 labels.json 併進 truth/<型號>.json（真值檔）。

  python3 label_import.py labels.json            # 依每筆的 glass 欄位分到各型號的真值檔
  python3 label_import.py labels.json --dry-run  # 只顯示會新增 / 更新什麼

規則：同型號、同 CCD、同 slice、座標 ±4 px 視為同一顆 → 更新 label；否則新增。
label=null（不確定）不寫入。每筆記 src（標註頁）與日期。
"""
import argparse
import json
import os
import time


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('labels')
    ap.add_argument('--truth-dir', default=os.path.join(os.path.dirname(os.path.abspath(__file__)), 'truth'))
    ap.add_argument('--dry-run', action='store_true')
    a = ap.parse_args()
    rows = [r for r in json.load(open(a.labels)) if r.get('label') is not None]
    today = time.strftime('%Y-%m-%d')
    by = {}
    for r in rows:
        by.setdefault(r['glass'], []).append(r)
    for glass, rs in by.items():
        p = os.path.join(a.truth_dir, f'{glass}.json')
        t = json.load(open(p)) if os.path.exists(p) else {
            'glass': glass, 'note': '人工確認。座標 = 該張 slice 的本地座標（GlobalPosX/Y）。label: true = 真缺陷、false = 誤判', 'defects': []}
        add = upd = 0
        for r in rs:
            same = [d for d in t['defects'] if d['ccd'] == r['ccd'] and d['slice'] == r['slice']
                    and abs(d['x'] - r['x']) <= 4 and abs(d['y'] - r['y']) <= 4]
            if same:
                if same[0]['label'] != r['label']:
                    same[0]['label'] = r['label']
                    same[0]['src'] = f'{today} 標註頁（更新）'
                    upd += 1
            else:
                t['defects'].append({'ccd': r['ccd'], 'slice': r['slice'], 'x': r['x'], 'y': r['y'],
                                     'label': r['label'], 'src': f'{today} 標註頁'})
                add += 1
        print(f'{glass}：新增 {add}、更新 {upd}（共 {len(t["defects"])} 筆）' + ('（dry-run，未寫入）' if a.dry_run else ''))
        if not a.dry_run:
            json.dump(t, open(p, 'w'), ensure_ascii=False, indent=1)


if __name__ == '__main__':
    main()
