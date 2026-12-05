#!/usr/bin/env python3
"""
ingest_source — 把 IP 線上存的原圖（SaveSourceImage 的 raw .bin）轉成 run_glass.py 吃的格式：

    <out>/<玻璃名>/IPnn/IPnn_Origin%06d.tif   （nn = camId；%06d = sliceIndex，從 0 起；8-bit 無壓縮 TIFF）
    <out>/<玻璃名>/manifest.json              （每台幾張、缺哪幾張、來源檔、狀態）

  python3 ingest_source.py <IP output 目錄或其 source/ 子夾> --out /tmp/ingest --list
  python3 ingest_source.py <src> --out /tmp/ingest                       # 最近 1 片
  python3 ingest_source.py <src> --out /tmp/ingest --latest 3            # 最近 3 片
  python3 ingest_source.py <src> --out /tmp/ingest --panel 1A2B3C4D --name T550_G

IP 端寫檔：{output}/source/{name}_source.bin，內容 = payload 原樣（width*height bytes Mono8），**無 header**
（ip/src/image_source/source_image_writer.h:51,132-137）。所以 CCD / 片 / 第幾張 / 寬高只能從檔名來。
認得的檔名（{name} 部分）：

  A  P{panelId 8 hex}_CCD{camId}_S{sliceIndex}-{totalSlice}_Q{frameSeq}_{W}x{H}
       ← 建議 IP rdma-process 採用的命名（目前 IP 尚未接線，見交接回報）；資訊齊全、可偵測尾端缺張
  B  [前綴]IPnn_Origin%06d
       ← offline-tcp：Control 送圖時 panel_id = 檔名主幹（OfflineReviewService），送的是舊機台命名圖時落成此名
          寬高要 --width（或自動試 8192/8160），總張數要 --expect-slices 才能抓尾端缺張
  其他（如 offline-tcp 後備名 cam{camId}_seq{frameSeq}、rdma-process 結果名 CCDnn_{frameSeq}）
       ← 沒有 sliceIndex，**不猜**（用檔案排序/seq 排序在缺張時會錯位）→ 列在 manifest.skipped

slice 位置一律依 sliceIndex，不依檔案排序。run_glass 是用「排序後第幾個檔」當 slice 位置
（run_glass.py compute_front / one_ccd：sorted(glob('*_Origin*.tif')) + enumerate），中間缺張會讓後面全部錯位，
所以缺張處理（--missing）：
  exclude（預設）中間或開頭缺張的 CCD 改放 <玻璃名>/_incomplete/IPnn/（run_glass 只掃 IP*，不會誤用）；
                 只缺尾端的照放 IPnn/（前面位置都對），manifest 標 trailing_missing
  keep           照 sliceIndex 檔名放 IPnn/、留洞（給日後依檔名取 slice 的工具；現行 run_glass 會錯位）
  fill           缺的位置補一張全黑同尺寸圖（位置正確，但黑圖會影響亮度/邊界判斷），manifest 標 filled
結束碼：0 全齊、2 有缺張/略過檔（輸出仍完成）、1 錯誤。
"""
import argparse
import json
import os
import re
import sys
import time

import numpy as np

try:
    import cv2
except ImportError:  # pragma: no cover
    cv2 = None

SUFFIX = '_source.bin'
RE_A = re.compile(r'^P(?P<panel>[0-9A-Fa-f]{8})_CCD(?P<cam>\d+)_S(?P<slice>\d+)-(?P<total>\d+)'
                  r'_Q(?P<seq>\d+)_(?P<w>\d+)x(?P<h>\d+)$')
RE_B = re.compile(r'^(?P<prefix>.*?)IP(?P<cam>\d{2})_Origin(?P<slice>\d{6})$', re.I)
RE_NOSLICE = re.compile(r'^(cam\d+_seq\d+|CCD\d+_\d+)$', re.I)
AUTO_WIDTHS = (8192, 8160)
MAX_DIM = 16384


def parse_name(fname):
    """檔名 → dict（panel/cam/slice/total/seq/w/h，缺的為 None）；認不得回 (None, 原因)。"""
    if not fname.endswith(SUFFIX):
        return None, '不是 *_source.bin'
    stem = fname[:-len(SUFFIX)]
    m = RE_A.match(stem)
    if m:
        return {'fmt': 'A', 'panel': m['panel'].upper(), 'cam': int(m['cam']), 'slice': int(m['slice']),
                'total': int(m['total']), 'seq': int(m['seq']), 'w': int(m['w']), 'h': int(m['h'])}, None
    m = RE_B.match(stem)
    if m:
        return {'fmt': 'B', 'panel': m['prefix'].rstrip('_-') or '_offline', 'cam': int(m['cam']),
                'slice': int(m['slice']), 'total': None, 'seq': None, 'w': None, 'h': None}, None
    if RE_NOSLICE.match(stem):
        return None, '檔名沒有 sliceIndex（cam/seq 命名）→ 無法確定第幾張，不猜'
    return None, '檔名格式不認得'


def resolve_dims(info, size, width_arg, height_arg):
    """回 (w, h, 備註)；失敗回 (None, None, 原因)。"""
    if info['w'] is not None:
        if info['w'] * info['h'] != size:
            return None, None, f'檔案大小 {size} ≠ 檔名寬高 {info["w"]}x{info["h"]}'
        return info['w'], info['h'], None
    if width_arg:
        if size % width_arg:
            return None, None, f'檔案大小 {size} 不是 --width {width_arg} 的整數倍'
        h = size // width_arg
        if height_arg and h != height_arg:
            return None, None, f'推得高 {h} ≠ --height {height_arg}'
        return width_arg, h, None
    cands = [w for w in AUTO_WIDTHS if size % w == 0 and 1 <= size // w <= MAX_DIM
             and (not height_arg or size // w == height_arg)]
    if len(cands) == 1:
        return cands[0], size // cands[0], f'寬由檔案大小推得 {cands[0]}（請用 --width 明確指定）'
    return None, None, f'檔名無寬高、無法由大小 {size} 唯一推得寬（請給 --width）'


def scan(src):
    d = src
    if os.path.isdir(os.path.join(src, 'source')) and not any(
            f.endswith(SUFFIX) for f in os.listdir(src)):
        d = os.path.join(src, 'source')
    if not os.path.isdir(d):
        raise SystemExit(f'找不到來源目錄：{src}')
    frames, skipped = [], []
    for f in sorted(os.listdir(d)):
        p = os.path.join(d, f)
        if not os.path.isfile(p) or not f.endswith(SUFFIX):
            continue
        info, why = parse_name(f)
        if info is None:
            skipped.append({'src': p, 'reason': why})
            continue
        st = os.stat(p)
        info.update(src=p, size=st.st_size, mtime=st.st_mtime)
        frames.append(info)
    return d, frames, skipped


def group_panels(frames):
    g = {}
    for fr in frames:
        g.setdefault(fr['panel'], []).append(fr)
    # 依該片最後寫入時間排序（舊 → 新）
    return dict(sorted(g.items(), key=lambda kv: max(x['mtime'] for x in kv[1])))


def write_tif(path, img):
    tmp = path + '.tmp.tif'
    if not cv2.imwrite(tmp, img, [cv2.IMWRITE_TIFF_COMPRESSION, 1]):
        raise IOError(f'寫 TIFF 失敗：{path}')
    os.replace(tmp, path)


def ingest_panel(panel, frs, glass_dir, a, skipped_global):
    glass = os.path.basename(glass_dir)
    by_cam = {}
    notes, skipped = [], []
    for fr in frs:
        w, h, note = resolve_dims(fr, fr['size'], a.width, a.height)
        if w is None:
            skipped.append({'src': fr['src'], 'reason': note})
            continue
        if note and note not in notes:
            notes.append(note)
        fr['w'], fr['h'] = w, h
        by_cam.setdefault(fr['cam'], {}).setdefault(fr['slice'], []).append(fr)

    totals = {fr['total'] for fr in frs if fr['total']}
    total_hdr = max(totals) if totals else None
    if len(totals) > 1:
        notes.append(f'各檔 totalSlice 不一致 {sorted(totals)}，以最大值 {total_hdr} 為準')
    expected = a.expect_slices or total_hdr

    ccds, any_missing = [], False
    for cam in sorted(by_cam):
        slices = by_cam[cam]
        dups = []
        chosen = {}
        for s, lst in slices.items():
            # 同一張出現多次（同片號重拍 / 重送）→ 取最後一筆（frameSeq 大者，無 seq 則 mtime 新者）
            lst.sort(key=lambda x: (x['seq'] if x['seq'] is not None else -1, x['mtime']))
            chosen[s] = lst[-1]
            if len(lst) > 1:
                dups.append({'slice': s, 'used': lst[-1]['src'], 'ignored': [x['src'] for x in lst[:-1]]})
        n_exp = expected if expected else max(chosen) + 1
        out_of_range = sorted(s for s in chosen if s >= n_exp)
        missing = [s for s in range(n_exp) if s not in chosen]
        last_present = max((s for s in chosen if s < n_exp), default=-1)
        interior = [s for s in missing if s < last_present]
        trailing = [s for s in missing if s > last_present]
        sizes = {(x['w'], x['h']) for x in chosen.values()}

        name = f'IP{cam:02d}'
        if interior:
            status = {'exclude': 'incomplete_excluded', 'keep': 'incomplete_kept', 'fill': 'filled'}[a.missing]
        elif trailing:
            status = 'trailing_missing' if a.missing != 'fill' else 'filled'
        else:
            status = 'ok'
        if missing:
            any_missing = True
        sub = os.path.join('_incomplete', name) if status == 'incomplete_excluded' else name
        ccd_dir = os.path.join(glass_dir, sub)
        files = []
        if not a.dry_run:
            os.makedirs(ccd_dir, exist_ok=True)
        for s in sorted(chosen):
            fr = chosen[s]
            dst = os.path.join(ccd_dir, f'{name}_Origin{s:06d}.tif')
            files.append({'slice': s, 'src': fr['src'], 'dst': dst, 'frameSeq': fr['seq'],
                          'width': fr['w'], 'height': fr['h']})
            if a.dry_run:
                continue
            if os.path.exists(dst) and not a.force:
                raise SystemExit(f'輸出已存在（加 --force 覆蓋）：{dst}')
            img = np.fromfile(fr['src'], dtype=np.uint8)
            if img.size != fr['w'] * fr['h']:
                raise SystemExit(f'讀檔大小不符：{fr["src"]}')
            write_tif(dst, img.reshape(fr['h'], fr['w']))
        filled = []
        if a.missing == 'fill' and missing:
            if len(sizes) != 1:
                notes.append(f'{name} 各張尺寸不一致 {sorted(sizes)}，無法補黑圖')
            else:
                w, h = next(iter(sizes))
                for s in missing:
                    dst = os.path.join(ccd_dir, f'{name}_Origin{s:06d}.tif')
                    filled.append({'slice': s, 'dst': dst})
                    if not a.dry_run:
                        write_tif(dst, np.zeros((h, w), np.uint8))
        ccds.append({'ccd': name, 'cam_id': cam, 'dir': ccd_dir, 'status': status,
                     'expected_slices': n_exp, 'present': len(chosen), 'missing': missing,
                     'missing_interior': interior, 'missing_trailing': trailing,
                     'out_of_range': out_of_range, 'duplicates': dups, 'filled': filled,
                     'sizes': [f'{w}x{h}' for w, h in sorted(sizes)], 'files': files})

    if expected is None:
        notes.append('檔名沒有 totalSlice 且未給 --expect-slices → 每台以「最大 sliceIndex+1」為張數，'
                     '尾端缺張偵測不到')
    man = {'tool': 'tools/autotune/ingest_source.py', 'created': time.strftime('%Y-%m-%d %H:%M:%S'),
           'glass': glass, 'panel_key': panel, 'source_dir': a.src_dir,
           'expected_slices': expected, 'expected_from': ('--expect-slices' if a.expect_slices else
                                                         'totalSlice(檔名)' if total_hdr else 'max sliceIndex+1'),
           'missing_policy': a.missing, 'ccds': ccds, 'skipped': skipped_global + skipped, 'notes': notes,
           'run_glass': f'python3 run_glass.py --glass {glass_dir} --ip <cfaoi_ip> --out <dir>'}
    if not a.dry_run:
        os.makedirs(glass_dir, exist_ok=True)
        with open(os.path.join(glass_dir, 'manifest.json'), 'w') as f:
            json.dump(man, f, ensure_ascii=False, indent=1)
    return man, any_missing or bool(skipped)


def list_json(src_dir, panels, skipped):
    """每片一筆（新 → 舊）：panel = 可給 --panel 的片號；glass = 轉檔後的玻璃資料夾名。"""
    rows = []
    for k, frs in reversed(list(panels.items())):
        t = max(x['mtime'] for x in frs)
        cams = sorted({x['cam'] for x in frs})
        rows.append({'panel': k, 'glass': f'P{k}' if frs[0]['fmt'] == 'A' else k, 'fmt': frs[0]['fmt'],
                     'files': len(frs), 'ccds': [f'IP{c:02d}' for c in cams], 'n_ccd': len(cams),
                     'epoch': round(t, 1), 'time': time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(t))})
    return {'source_dir': src_dir, 'panels': rows, 'skipped_files': len(skipped)}


def main():
    ap = argparse.ArgumentParser(description='IP SaveSourceImage .bin → run_glass 的 IPnn/IPnn_Origin%06d.tif')
    ap.add_argument('src', help='IP 的 --output 目錄（含 source/）或 source/ 本身')
    ap.add_argument('--out', help='輸出根目錄（每片一個 <玻璃名>/ 子夾）')
    ap.add_argument('--list', action='store_true', help='只列出有哪些片（不轉檔）')
    ap.add_argument('--panel', action='append', default=[], help='片號（格式 A 的 8 位 hex panelId，或格式 B 的前綴）；可重複')
    ap.add_argument('--latest', type=int, default=1, help='沒給 --panel 時取最近 N 片（依寫檔時間）')
    ap.add_argument('--name', help='玻璃資料夾名（只轉一片時可用；預設 P<panelId>）')
    ap.add_argument('--width', type=int, help='檔名沒寬高時用（格式 B）')
    ap.add_argument('--height', type=int, help='（選）核對用高度')
    ap.add_argument('--expect-slices', type=int, help='每台應有張數（覆蓋檔名 totalSlice；格式 B 要給才抓得到尾端缺張）')
    ap.add_argument('--missing', choices=('exclude', 'keep', 'fill'), default='exclude', help='缺張處理（見檔頭說明）')
    ap.add_argument('--force', action='store_true', help='輸出 tif 已存在時覆蓋')
    ap.add_argument('--dry-run', action='store_true', help='只算 manifest、印結果，不寫檔')
    ap.add_argument('--json', action='store_true', help='配 --list：輸出一行 JSON（新 → 舊；節點代理 AUTOTUNE panels 用）')
    a = ap.parse_args()

    a.src_dir, frames, skipped = scan(a.src)
    panels = group_panels(frames)
    if a.list and a.json:
        print(json.dumps(list_json(a.src_dir, panels, skipped), ensure_ascii=False))
        return 0
    if a.list or not a.out:
        print(f'來源 {a.src_dir}：{len(frames)} 檔可解析、{len(skipped)} 檔略過')
        for k, frs in panels.items():
            cams = sorted({x['cam'] for x in frs})
            t = time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(max(x['mtime'] for x in frs)))
            print(f'  {k:<16} 格式 {frs[0]["fmt"]}  {len(frs):4d} 張  CCD {cams}  最後寫入 {t}')
        for s in skipped[:20]:
            print(f'  略過 {os.path.basename(s["src"])}：{s["reason"]}')
        if not a.out and not a.list:
            print('（沒給 --out，只列出）')
        return 0

    if cv2 is None:
        raise SystemExit('需要 python3 cv2（opencv-python）')
    if a.panel:
        want = []
        for p in a.panel:
            key = p.upper() if p.upper() in panels else p
            if key not in panels:
                raise SystemExit(f'找不到片號 {p}；有：{list(panels)}')
            want.append(key)
    else:
        want = list(panels)[-a.latest:] if panels else []
    if not want:
        print(f'來源 {a.src_dir} 沒有可解析的原圖', file=sys.stderr)
        for s in skipped[:20]:
            print(f'  略過 {os.path.basename(s["src"])}：{s["reason"]}', file=sys.stderr)
        return 1
    if a.name and len(want) > 1:
        raise SystemExit('--name 只能用在單一片')

    rc = 0
    for k in want:
        gname = a.name or (f'P{k}' if panels[k][0]['fmt'] == 'A' else k)
        man, warn = ingest_panel(k, panels[k], os.path.join(a.out, gname), a, skipped)
        print(f'[{gname}] 每台應有 {man["expected_slices"] or "?"} 張（{man["expected_from"]}）'
              f'{"  (dry-run)" if a.dry_run else ""}')
        for c in man['ccds']:
            extra = ''
            if c['missing']:
                extra = f'  缺 {c["missing"]}'
            if c['duplicates']:
                extra += f'  重複 {len(c["duplicates"])} 張（取 frameSeq 最新）'
            print(f'  {c["ccd"]}: {c["present"]}/{c["expected_slices"]} 張  {c["status"]}{extra}  → {c["dir"]}')
        for n in man['notes']:
            print(f'  註：{n}')
        if man['skipped']:
            print(f'  略過 {len(man["skipped"])} 檔（原因見 manifest.json skipped）')
        if warn:
            rc = 2
    return rc


if __name__ == '__main__':
    sys.exit(main())
