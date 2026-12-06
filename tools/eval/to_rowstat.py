#!/usr/bin/env python3
"""
to_rowstat — 把既有配方（自動調整產出的每台 IPnn/RecipeInfo.xml）轉成 RowStat（同列順序統計，algo_mode 3）配方（2026-12-07）

保留：每個 DetectRoi 的晶片 ROI（StartX/Y、EndX/Y）、PitchX / PitchY、對位設定（M_AlignRoi）與樣板檔、IOI。
改寫：M_AlgorithmWayCompare = Awc_RowStat、AlgorithmCompare = ROWSTAT、BrightThreshold / DarkThreshold = 0.10、SmoothTimes2 = 1、
      BlobMinSize = 2、其他 Blob 過濾關掉（統一參數；其餘 RowStat 欄不寫 = 用 IP 預設：K 2、下限 max(3, 5σ)、否決 1、動態 ROI）。
      有 --pitch-table（tools/eval/pitch_table.py 的輸出）→ 寫進該台的 PitchTableX / PitchTableW；沒有 → IP 每張自己校準週期。
不複製 DetectOptions.json（兩段式門檻 / 補邊是 DIV 用的，RowStat 不需要）。

用法：
  python3 to_rowstat.py --src ~/cf-aoi/recipes/T550 --dst ~/cf-aoi/recipes/T550_RS [--pitch-table pitch_T550.json] [--r 0.10]
之後在 Control 選配方 T550_RS（或上位機 CF_LOAD_RECIPE T550_RS）即可；原配方不動。
"""
import argparse
import json
import os
import re
import shutil
import sys

SETS = {'M_AlgorithmWayCompare': 'Awc_RowStat', 'AlgorithmCompare': 'ROWSTAT', 'SmoothTimes2': 1,
        'BlobMinSize': 2, 'BlobMaxSize': 0, 'BlobAllMergeDistance': 0, 'BlobBrightMergeDistance': 0,
        'BlobDarkMergeDistance': 0, 'BlobElongation': 0, 'BlobFeretElong': 0}
DROP = ('PitchTableX', 'PitchTableW', 'RowStatK', 'RowStatFloor', 'RowStatEdge', 'RowStatSigmaK', 'RowStatPhaseVeto')


def set_tags(xml, sets):
    def fix(m):
        b = m.group(0)
        for k in DROP:
            b = re.sub(r'\s*<%s>[^<]*</%s>' % (k, k), '', b)
        for k, v in sets.items():
            v = str(v)
            if re.search(r'<%s>[^<]*</%s>' % (k, k), b):
                b = re.sub(r'<%s>[^<]*</%s>' % (k, k), '<%s>%s</%s>' % (k, v, k), b)
            else:
                b = b.replace('</DetectRoi>', '  <%s>%s</%s>\n    </DetectRoi>' % (k, v, k))
        return b
    return re.sub(r'<DetectRoi>.*?</DetectRoi>', fix, xml, flags=re.S)


def ptab_sets(e):
    W = e['width']
    vals = [sum(c * ((x / W) ** (2 - i)) for i, c in enumerate(e['fit'])) for x in e['knots_x']]   # 擬合的平滑曲線
    if not vals or min(vals) <= 2 or max(vals) >= 1000:
        return {}
    return {'PitchTableX': ','.join('%.4f' % v for v in vals[:64]), 'PitchTableW': W}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--src', required=True, help='來源配方資料夾（底下是 IP0、IPnn）')
    ap.add_argument('--dst', required=True, help='輸出配方資料夾（不可已存在，避免蓋掉東西）')
    ap.add_argument('--pitch-table', default='', help='pitch_table.py 的輸出 JSON（key = IPnn）')
    ap.add_argument('--r', type=float, default=0.10, help='相對對比門檻（亮 / 暗共用），預設 0.10')
    a = ap.parse_args()
    src, dst = os.path.expanduser(a.src), os.path.expanduser(a.dst)
    if not os.path.isdir(src):
        sys.exit('找不到來源配方：%s' % src)
    if os.path.exists(dst):
        sys.exit('輸出資料夾已存在：%s（請換名字或先自行移走）' % dst)
    if not (0 < a.r < 1):
        sys.exit('--r 要在 0 和 1 之間')
    ptabs = json.load(open(os.path.expanduser(a.pitch_table))) if a.pitch_table else {}
    sets = dict(SETS, BrightThreshold=a.r, DarkThreshold=a.r)
    done = []
    for name in sorted(os.listdir(src)):
        sdir = os.path.join(src, name)
        if not os.path.isdir(sdir):
            if name.lower().endswith('.xml'):                                  # RecipeSetting.xml 等配方層級的檔
                os.makedirs(dst, exist_ok=True)
                shutil.copy2(sdir, os.path.join(dst, name))
            continue
        rp = os.path.join(sdir, 'RecipeInfo.xml')
        if not os.path.exists(rp):
            continue
        xml = open(rp, encoding='utf-8').read()
        n = len(re.findall(r'<DetectRoi>', xml))
        per = dict(sets, **(ptab_sets(ptabs[name]) if name in ptabs else {}))
        os.makedirs(os.path.join(dst, name))
        open(os.path.join(dst, name, 'RecipeInfo.xml'), 'w', encoding='utf-8').write(set_tags(xml, per))
        for f in os.listdir(sdir):                                             # 對位樣板等附檔
            if f.lower().endswith(('.png', '.bmp', '.tif')):
                shutil.copy2(os.path.join(sdir, f), os.path.join(dst, name, f))
        done.append('%s（%d 個 ROI%s）' % (name, n, '、有週期表' if 'PitchTableX' in per else '、每張自己校準週期'))
    if not done:
        sys.exit('來源底下沒有任何 IPnn/RecipeInfo.xml')
    print('已轉成 RowStat：%s' % dst)
    for d in done:
        print('  ' + d)


if __name__ == '__main__':
    main()
