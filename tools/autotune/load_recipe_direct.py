#!/usr/bin/env python3
"""不經 Control，直接對 IP（控制 port 8200）送 LOAD_RECIPE——格式與 Control 的 IpClient.LoadRecipeAsync 相同
（recipe_xml + cam_recipes / cam_goldens / cam_detect + bypass_cams + share_flags）。實驗室驗證 / Control 不在時用。

配方資料夾格式同 Control：<dir>/IP0/RecipeInfo.xml（預設）、<dir>/IPnn/{RecipeInfo.xml, mark_IPnn.png, DetectOptions.json}。

  python3 load_recipe_direct.py --dir ~/recipes/DEFAULT --host 127.0.0.1 --panel HWT00010 \
      [--alias 25=IP01,26=IP02]   # camId 25 用 IP01 的配方（湊台數做算力驗證）
      [--bypass 5,12] [--save-source]
"""
import argparse
import base64
import glob
import json
import os
import re
import socket
import sys


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--dir', required=True, help='配方資料夾（含 IP0/ 與 IPnn/）')
    ap.add_argument('--host', default='127.0.0.1')
    ap.add_argument('--port', type=int, default=8200)
    ap.add_argument('--recipe', default='DEFAULT')
    ap.add_argument('--panel', default='HWT00000')
    ap.add_argument('--alias', default='', help='camId=IPnn，用某台的配方當另一個 camId')
    ap.add_argument('--bypass', default='')
    ap.add_argument('--save-source', action='store_true')
    ap.add_argument('--no-detect', action='store_true', help='不送 cam_detect（改用 IP 啟動參數）')
    a = ap.parse_args()
    d = os.path.expanduser(a.dir)
    default_xml = open(os.path.join(d, 'IP0', 'RecipeInfo.xml'), encoding='utf-8').read()
    per = {}
    for sub in glob.glob(os.path.join(d, 'IP[0-9][0-9]')):
        name = os.path.basename(sub)
        if os.path.isfile(os.path.join(sub, 'RecipeInfo.xml')):
            per[int(name[2:])] = sub
    for k, v in (x.split('=') for x in a.alias.split(',') if x.strip()):
        src = os.path.join(d, v.strip())
        if not os.path.isfile(os.path.join(src, 'RecipeInfo.xml')):
            raise SystemExit(f'alias {k}={v}：{src} 沒有 RecipeInfo.xml')
        per[int(k)] = src
    cam_recipes, cam_goldens, cam_detect = {}, {}, {}
    for cam, sub in sorted(per.items()):
        xml = open(os.path.join(sub, 'RecipeInfo.xml'), encoding='utf-8').read()
        cam_recipes[str(cam)] = xml
        m = re.search(r'<AlignEnable>\s*true\s*</AlignEnable>', xml, re.I)
        pat = re.search(r'<PatternPath>([^<]+)</PatternPath>', xml)
        if m and pat and os.path.isfile(os.path.join(sub, os.path.basename(pat.group(1)))):
            cam_goldens[str(cam)] = base64.b64encode(open(os.path.join(sub, os.path.basename(pat.group(1))), 'rb').read()).decode()
        det = os.path.join(sub, 'DetectOptions.json')
        if not a.no_detect and os.path.isfile(det):
            cam_detect[str(cam)] = json.load(open(det))
    params = {'recipe': a.recipe, 'recipe_xml': default_xml, 'panel_id': a.panel,
              'share_flags': {'tuning_recipe': False, 'save_source_image': a.save_source},
              'bypass_cams': [int(x) for x in a.bypass.split(',') if x.strip()]}
    if cam_recipes:
        params['cam_recipes'] = cam_recipes
    if cam_goldens:
        params['cam_goldens'] = cam_goldens
    if cam_detect:
        params['cam_detect'] = cam_detect
    print(f'cam_recipes {sorted(map(int, cam_recipes))}；cam_goldens {sorted(map(int, cam_goldens))}；'
          f'cam_detect {sorted(map(int, cam_detect))}', flush=True)
    s = socket.create_connection((a.host, a.port), timeout=60)
    s.sendall((json.dumps({'cmd': 'LOAD_RECIPE', 'seq': 1, 'params': params}, ensure_ascii=False) + '\n').encode())
    buf = b''
    while not buf.endswith(b'\n'):
        chunk = s.recv(65536)
        if not chunk:
            break
        buf += chunk
    s.close()
    resp = buf.decode(errors='replace').strip()
    print(resp)
    sys.exit(0 if '"OK"' in resp else 1)


if __name__ == '__main__':
    main()
