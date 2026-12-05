#!/usr/bin/env python3
"""自動調參「檢查修正」頁的後端小工具（marks：對位 Mark 候選＋樣板圖，見 marks()）（節點代理 AUTOTUNE preview / recipe 呼叫；也可手動跑）。

  preview：整條（一台 CCD 全部 slice）縮圖 → JPEG，給 Control 畫晶片框 / IOI / 候選。
      review_tool.py preview --ccd-dir <玻璃>/IP05 --out <run>/out/IP05/preview.jpg [--max-h 9000]
      stdout：{"scale_x", "scale_y", "width": 縮圖寬, "height": 縮圖高, "src_width": W, "src_height": H, "slice_h": h}
      縮圖座標 × scale_x / scale_y = 原圖整條座標（與 result.json 的晶片 x0/y0/x1/y1 同一套）。

  recipe：result.json ＋ 人工修正 → RecipeInfo.xml（stdout）。
      review_tool.py recipe --result <run>/out/IP05/result.json [--edits edits.json]
      edits.json：{"th": [{"dark": .., "bright": ..}, ...]（每顆晶片，可 null = 沿用自動值）,
                   "mark": {"x": 中心x, "y": 整條中心y, "search": 600, "pattern": "mark_IP05.png"}（可省略 = 不對位）,
                   "chips": [{"x0":..,"y0":..,"x1":..,"y1":..}, ...]（可省略 = 沿用；長度須與自動結果相同）}
"""
import argparse
import glob
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))


def preview(a):
    import cv2
    import numpy as np
    paths = sorted(glob.glob(os.path.join(a.ccd_dir, '*_Origin*.tif')))
    if not paths:
        raise SystemExit(f'{a.ccd_dir} 沒有 *_Origin*.tif')
    first = cv2.imread(paths[0], cv2.IMREAD_GRAYSCALE)
    h, w = first.shape
    total = h * len(paths)
    scale = max(4, -(-total // a.max_h))                     # 整數縮小倍數（天花板除法）
    ws, hs = max(1, round(w / scale)), max(1, round(h / scale))
    parts = []
    for i, p in enumerate(paths):
        im = first if i == 0 else cv2.imread(p, cv2.IMREAD_GRAYSCALE)
        if im is None or im.shape != (h, w):
            im = np.zeros((h, w), np.uint8)                  # 壞圖 / 缺張：補黑，位置不錯開
        parts.append(cv2.resize(im, (ws, hs), interpolation=cv2.INTER_AREA))
    img = np.vstack(parts)
    os.makedirs(os.path.dirname(os.path.abspath(a.out)), exist_ok=True)
    cv2.imwrite(a.out + '.tmp.jpg', img, [cv2.IMWRITE_JPEG_QUALITY, 80])
    os.replace(a.out + '.tmp.jpg', a.out)
    # 每張各自縮到 hs 列 → 原圖 y = 縮圖 y × scale_y 在每張交界都對齊（不累積誤差）
    meta = {'scale_x': w / ws, 'scale_y': h / hs, 'width': img.shape[1], 'height': img.shape[0],
            'src_width': w, 'src_height': total, 'slice_h': h}
    json.dump(meta, open(a.out + '.json', 'w'))
    print(json.dumps(meta))


def marks(a):
    """對位 Mark 候選（mark_pick.py）＋每個候選的樣板圖（全解析度 PNG base64）→ stdout JSON；結果快取在 --out。"""
    import base64
    import subprocess
    import cv2
    if not (os.path.isfile(a.out) and os.path.getmtime(a.out) >= os.path.getmtime(a.result)):
        r = json.load(open(a.result, encoding='utf-8'))
        args = [sys.executable, os.path.join(os.path.dirname(os.path.abspath(__file__)), 'mark_pick.py'),
                a.ccd_dir, '-k', str(a.k), '--json', a.out + '.raw.json']
        if r.get('pitch'):
            args += ['--pitch', f'{r["pitch"][0]},{r["pitch"][1]}']
        rc = subprocess.run(args, capture_output=True, text=True, timeout=90)
        if rc.returncode != 0:
            raise SystemExit(f'mark_pick 失敗：{(rc.stderr or rc.stdout).strip()[-300:]}')
        m = json.load(open(a.out + '.raw.json', encoding='utf-8'))
        out = []
        for c in m.get('candidates', [])[:a.k]:
            img = cv2.imread(os.path.join(a.ccd_dir, c['file']), cv2.IMREAD_GRAYSCALE)
            if img is None:
                continue
            g = img[c['y0']:c['y0'] + c['size'], c['x0']:c['x0'] + c['size']]
            ok, png = cv2.imencode('.png', g)
            out.append({k: c.get(k) for k in ('rank', 'slice', 'x', 'y', 'x0', 'y0', 'size', 'panel_y', 'uniq', 'uniq_150',
                                              'subpix_err', 'passed', 'kind', 'tag', 'why', 'flags')}
                       | {'golden_png_base64': base64.b64encode(png.tobytes()).decode() if ok else ''})
        res = {'ccd': r.get('ccd'), 'search': m.get('search'), 'warnings': m.get('warnings', []),
               'advice': m.get('advice', []), 'options': m.get('options', []),
               'elapsed_s': m.get('elapsed_s'), 'candidates': out}
        json.dump(res, open(a.out + '.tmp', 'w', encoding='utf-8'), ensure_ascii=False)
        os.replace(a.out + '.tmp', a.out)
    sys.stdout.write(open(a.out, encoding='utf-8').read())


def recipe(a):
    import recipe_writer as W
    r = json.load(open(a.result, encoding='utf-8'))
    if not r.get('chips') or not r.get('th'):
        raise SystemExit(f'{r.get("ccd")} 沒有可用的調參結果（略過或沒調完）')
    chips = [dict(c) for c in r['chips']]
    th = [dict(t) for t in r['th']]
    e = json.load(open(a.edits, encoding='utf-8')) if a.edits else {}
    for i, t in enumerate(e.get('th') or []):
        if t and i < len(th):
            d, b = float(t['dark']), float(t['bright'])
            if not (0.05 <= d < 1.0 < b <= 5.0):
                raise SystemExit(f'晶片 {i} 門檻不合理：暗 {d} / 亮 {b}')
            th[i] = {'dark': round(d, 3), 'bright': round(b, 3)}
    if e.get('chips'):
        if len(e['chips']) != len(chips):
            raise SystemExit(f'晶片數不符：自動 {len(chips)} 顆、修正 {len(e["chips"])} 顆')
        for c, n in zip(chips, e['chips']):
            x0, y0, x1, y1 = (int(n[k]) for k in ('x0', 'y0', 'x1', 'y1'))
            if not (0 <= x0 < x1 and 0 <= y0 < y1):
                raise SystemExit(f'晶片框不合理：{n}')
            c.update(x0=x0, y0=y0, x1=x1, y1=y1)
            c.pop('ex0', None)                               # 人工框 = 實際檢測範圍
            c.pop('ex1', None)
    xml = W.make_recipe(chips, r.get('ioi') or [], tuple(r['pitch_int']), th, (1, 1))
    mk = e.get('mark')
    if mk:   # 人員選定的對位 Mark：ReferX / ReferY = Mark 中心（整條座標，與晶片框同一套）；樣板檔由 Control 存在該台配方資料夾
        x, y, sw = int(mk['x']), int(mk['y']), int(mk.get('search', 600))
        if not (0 <= x and 0 <= y and 100 <= sw <= 4000):
            raise SystemExit(f'Mark 不合理：{mk}')
        pat = os.path.basename(str(mk.get('pattern', f'mark_{r.get("ccd", "")}.png')))
        i0, i1 = xml.index('<M_AlignRoi>'), xml.index('</M_AlignRoi>') + len('</M_AlignRoi>')
        xml = xml[:i0] + f"""<M_AlignRoi>
    <AlignEnable>true</AlignEnable>
    <AlignResultSave>true</AlignResultSave>
    <PatternPath>{pat}</PatternPath>
    <ReferX>{x}</ReferX>
    <ReferY>{y}</ReferY>
    <SearchWidth>{sw}</SearchWidth>
    <SearchHeight>{sw}</SearchHeight>
  </M_AlignRoi>""" + xml[i1:]
    sys.stdout.write(xml)


def main():
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest='cmd', required=True)
    p = sub.add_parser('preview')
    p.add_argument('--ccd-dir', required=True)
    p.add_argument('--out', required=True)
    p.add_argument('--max-h', type=int, default=9000)
    p = sub.add_parser('marks')
    p.add_argument('--ccd-dir', required=True)
    p.add_argument('--result', required=True)
    p.add_argument('--out', required=True)
    p.add_argument('-k', type=int, default=4)
    p = sub.add_parser('recipe')
    p.add_argument('--result', required=True)
    p.add_argument('--edits')
    a = ap.parse_args()
    {'preview': preview, 'recipe': recipe, 'marks': marks}[a.cmd](a)


if __name__ == '__main__':
    main()
