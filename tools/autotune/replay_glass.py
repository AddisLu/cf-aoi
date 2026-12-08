#!/usr/bin/env python3
"""把一片玻璃的測試影像（<glass>/IPnn/IPnn_Origin*.tif）經 RDMA 重播進 IP rdma-process（相機不在 / 實驗室無玻璃時驗線上路徑）。

照實際取像順序：每張 slice 輪流送各台（cam_id = nn，與 IPnn / camId 同號），帶 slice / total / panel，
IP 端走跟相機一樣的逐片邏輯（每台配方、每台對位、存原圖、略過 CCD）。送端 = grab/build/image_replay_sender。

  python3 replay_glass.py --glass "~/Addis/test image/T550QVN10_TGT_G" --ccds IP01,IP02 --dest 192.168.17.1:18515 --panel 0xA1B2C3D4

算力驗證（L8B 一台 Spark 的量）：
  --cams 1=IP01,2=IP02,…,25=IP01      camId=來源台（可重複用同一台影像湊台數；camId 決定 IP 用哪台配方）
  --slices-per-cam 63                 每台送幾張（來源張數不夠就循環；slice 編號 0..N-1、total = N）
  --preload                           先全部解碼進記憶體再送（送圖速度不受讀檔限制；24 台 × 31 張約 30 GB）

缺張測試（模擬取像中斷）：
  --send-limit 15                     標頭 total 照整片張數（例 31），每台只送前 15 張就斷線
                                      → IP received 15 < total_slice 31 → Control 列待確認 P05。
                                      ⚠ 不要用 --slices 15 測缺張：那會連 total 一起改成 15 = 告訴 IP「這片就 15 張」（2026-12-08）。
"""
import argparse
import glob
import os
import subprocess
import sys
import time

import zlib

import cv2


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--glass', required=True)
    ap.add_argument('--ccds', default='', help='IP01,IP02,…（camId = nn）')
    ap.add_argument('--cams', default='', help='camId=來源台，例 1=IP01,25=IP01（與 --ccds 擇一）')
    ap.add_argument('--dest', default='192.168.17.1:18515')
    ap.add_argument('--panel', default='0xA1B2C3D4', help='panelId（hex）；每次重播換一個 = 新的一片')
    ap.add_argument('--slices', type=int, default=0, help='只送前 N 張（0 = 全部；與 --slices-per-cam 擇一）')
    ap.add_argument('--slices-per-cam', type=int, default=0, help='每台送幾張（來源不夠就循環）')
    ap.add_argument('--send-limit', type=int, default=0,
                    help='缺張測試：標頭 total 不變，每台只送前 K 張（0 = 全送；不可與 --slices 混用來測缺張）')
    ap.add_argument('--preload', action='store_true', help='先全部解碼進記憶體')
    ap.add_argument('--sender', default=os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                                     '../../grab/build/image_replay_sender'))
    a = ap.parse_args()
    glass = os.path.expanduser(a.glass)
    if a.cams:
        cams = [(int(k), v.strip()) for k, v in (x.split('=') for x in a.cams.split(',') if x.strip())]
    else:
        cams = [(int(c.strip()[2:]), c.strip()) for c in a.ccds.split(',') if c.strip()]
    srcs = sorted({s for _, s in cams})
    paths = {c: sorted(glob.glob(os.path.join(glass, c, f'{c}_Origin*.tif'))) for c in srcs}
    nsrc = min(len(p) for p in paths.values())
    n = a.slices_per_cam or (min(nsrc, a.slices) if a.slices else nsrc)
    k = n if a.send_limit <= 0 else min(a.send_limit, n)       # 實際送出張數（標頭 total 仍是 n）
    first = cv2.imread(paths[srcs[0]][0], cv2.IMREAD_GRAYSCALE)
    h, w = first.shape
    cache = {}
    if a.preload:
        t0 = time.time()
        for c in srcs:
            for i, p in enumerate(paths[c][:nsrc]):
                img = cv2.imread(p, cv2.IMREAD_GRAYSCALE)
                if img is None or img.shape != (h, w):
                    raise SystemExit(f'{p} 讀不到或尺寸不符')
                b = img.tobytes()
                cache[(c, i)] = (b, zlib.crc32(b))      # CRC 先算好（= 送端 crc_of 的 IEEE CRC-32）
        print(f'[replay_glass] 預載 {len(cache)} 張、{len(cache) * w * h / 2**30:.1f} GB、{time.time() - t0:.0f} s', flush=True)

    def frame(c, i):
        j = i % nsrc
        if a.preload:
            return cache[(c, j)]
        img = cv2.imread(paths[c][j], cv2.IMREAD_GRAYSCALE)
        if img is None or img.shape != (h, w):
            raise SystemExit(f'{paths[c][j]} 讀不到或尺寸不符')
        b = img.tobytes()
        return b, zlib.crc32(b)

    host, port = a.dest.split(':')
    panel = int(a.panel, 16)
    only = f'（只送前 {k} 張，標頭 total={n}）' if k < n else ''
    print(f'[replay_glass] {len(cams)} 台 × {n} 張{only} {w}×{h} → {a.dest} panel={panel:08X}', flush=True)
    p = subprocess.Popen([a.sender, host, port, str(w), str(h)], stdin=subprocess.PIPE, bufsize=0)
    t0, seq = time.time(), 0
    try:
        for i in range(k):
            for cam, src in cams:
                b, crc = frame(src, i)
                p.stdin.write(f'{cam} {seq} {i} {n} {panel:x} {crc:x}\n'.encode())
                p.stdin.write(b)
                seq += 1
        p.stdin.close()
    finally:
        rc = p.wait()
    el = time.time() - t0
    print(f'[replay_glass] 送完 {seq} 幀、{el:.1f} s（{seq / el:.1f} 幀/s）、sender rc={rc}', flush=True)
    sys.exit(rc)


if __name__ == '__main__':
    main()
