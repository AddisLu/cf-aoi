#!/usr/bin/env python3
"""把一片玻璃的測試影像（<glass>/IPnn/IPnn_Origin*.tif）經 RDMA 重播進 IP rdma-process（相機不在 / 實驗室無玻璃時驗線上路徑）。

照實際取像順序：每張 slice 輪流送各台（cam_id = nn，與 IPnn / camId 同號），帶 slice / total / panel，
IP 端走跟相機一樣的逐片邏輯（每台配方、每台對位、存原圖、略過 CCD）。送端 = grab/build/image_replay_sender。

  python3 replay_glass.py --glass "~/Addis/test image/T550QVN10_TGT_G" --ccds IP01,IP02 --dest 192.168.17.1:18515 --panel 0xA1B2C3D4
"""
import argparse
import glob
import os
import subprocess
import sys
import time

import cv2


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--glass', required=True)
    ap.add_argument('--ccds', required=True, help='IP01,IP02,…')
    ap.add_argument('--dest', default='192.168.17.1:18515')
    ap.add_argument('--panel', default='0xA1B2C3D4', help='panelId（hex）；每次重播換一個 = 新的一片')
    ap.add_argument('--slices', type=int, default=0, help='只送前 N 張（0 = 全部）')
    ap.add_argument('--sender', default=os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                                     '../../grab/build/image_replay_sender'))
    a = ap.parse_args()
    glass = os.path.expanduser(a.glass)
    ccds = [c.strip() for c in a.ccds.split(',') if c.strip()]
    paths = {c: sorted(glob.glob(os.path.join(glass, c, f'{c}_Origin*.tif'))) for c in ccds}
    n = min(len(p) for p in paths.values())
    if a.slices:
        n = min(n, a.slices)
    first = cv2.imread(paths[ccds[0]][0], cv2.IMREAD_GRAYSCALE)
    h, w = first.shape
    host, port = a.dest.split(':')
    panel = int(a.panel, 16)
    print(f'[replay_glass] {len(ccds)} 台 × {n} 張 {w}×{h} → {a.dest} panel={panel:08X}', flush=True)
    p = subprocess.Popen([a.sender, host, port, str(w), str(h)], stdin=subprocess.PIPE)
    t0, seq = time.time(), 0
    try:
        for i in range(n):
            for c in ccds:
                img = cv2.imread(paths[c][i], cv2.IMREAD_GRAYSCALE)
                if img is None or img.shape != (h, w):
                    raise SystemExit(f'{paths[c][i]} 讀不到或尺寸不符')
                p.stdin.write(f'{int(c[2:])} {seq} {i} {n} {panel:x}\n'.encode())
                p.stdin.write(img.tobytes())
                seq += 1
        p.stdin.close()
    finally:
        rc = p.wait()
    print(f'[replay_glass] 送完 {seq} 幀、{time.time() - t0:.1f} s、sender rc={rc}', flush=True)
    sys.exit(rc)


if __name__ == '__main__':
    main()
