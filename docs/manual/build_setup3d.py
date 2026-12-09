#!/usr/bin/env python3
"""產生 Control「裝機設定」內嵌的全機接線圖：單一 HTML，離線可用（2026-12-08）。

用法：python3 docs/manual/build_setup3d.py [輸出檔]
  輸出預設 docs/setup3d.html；Control 建置時連結到程式目錄 docs/setup3d.html（WebView2 開啟）。

內嵌：three.js r158（MIT，授權聲明保留在檔頭）、parts/three_pages.js（共用 3D 工具）、parts/setup3d.js（場景），
資料：tools/plant/plant.json（主機、網卡、交換機分區）+ shared/camera_layout.json（上排 37 台 M 名稱）+ 下排 CCD38–55。
網址加 ?demo=guide|ask|3d 可看示範（截圖用）。
"""
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.normpath(os.path.join(HERE, '..', '..'))


def read(p):
    with open(p, encoding='utf-8') as f:
        return f.read()


def data():
    plant = json.loads(read(os.path.join(REPO, 'tools', 'plant', 'plant.json')))
    lay = json.loads(read(os.path.join(REPO, 'shared', 'camera_layout.json')))
    keep_host = ('name', 'role', 'agent', 'nics')
    keep_nic = ('iface', 'use', 'addrs', 'mtu', 'peer', 'uplink')
    hosts = [{k: h[k] for k in keep_host if k in h} for h in plant.get('hosts', [])]
    for h in hosts:
        h['nics'] = [{k: n[k] for k in keep_nic if k in n} for n in h.get('nics', [])]
    # driver / managed：setup3d.js 分辨相機交換機（SW1）和控制網非管理型交換機（SW-CTRL，driver none）
    switches = [{k: s[k] for k in ('id', 'phase', 'model', 'driver', 'managed', 'port_groups') if k in s}
                for s in plant.get('switches', [])]
    cams = [{'n': c['pos'], 'name': c['name'], 'ccd': c['ccd_id'], 'mod': c['module'], 'row': 'up'} for c in lay['cameras']]
    n_up = len(cams)
    cams += [{'n': n, 'name': f'CCD{n:02d}', 'ccd': f'CCD{n:02d}', 'mod': '', 'row': 'down'} for n in range(n_up + 1, n_up + 19)]
    return {'plant': {'hosts': hosts, 'switches': switches}, 'cams': cams}


CSS = """
:root{--card2:#1b1f25;--card:#22262d;--ink:#e6e8eb;--ink2:#a6aab0;--line:#3a4049;--acc:#1cb4c6;--info:#3fa7b0;
--upper:#a585f0;--lower:#e27bb0;--ok:#42c57e;--bad:#e85f4d;--warn:#e5b045;--off:#5b616a;--ctl:#7d8794;
--ok-soft:rgba(66,197,126,.15);--bad-soft:rgba(232,95,77,.15);--acc-soft:rgba(28,180,198,.15);--shadow:0 6px 20px rgba(0,0,0,.45)}
*{box-sizing:border-box}html,body{margin:0;height:100%;background:var(--card2);color:var(--ink);
font-family:"Microsoft JhengHei UI","Microsoft JhengHei","Noto Sans TC",sans-serif;overflow:hidden;user-select:none}
.three-box{position:absolute;inset:0}
.three-stage{position:absolute;inset:0;display:none}
.three-stage canvas{width:100%;height:100%;display:block;cursor:grab;touch-action:none}
.three-stage canvas.drag{cursor:grabbing}
.three-box.three-ok .three-stage{display:block}
.three-fallback{position:absolute;inset:0;display:flex;align-items:center;justify-content:center;font-size:18px;color:var(--ink2);padding:24px;text-align:center}
.three-box.three-ok .three-fallback{display:none}
.three-ui{position:absolute;left:12px;top:12px;display:flex;gap:8px;z-index:2}
.three-ui button{font:inherit;font-size:15px;font-weight:700;padding:5px 16px;border-radius:999px;border:2px solid var(--acc);background:var(--card);color:var(--ink);cursor:pointer}
.three-ui button.on{background:var(--acc);color:#11151a}
.three-hint{position:absolute;left:12px;bottom:10px;font-size:14px;color:var(--ink2);background:var(--card);padding:3px 10px;border-radius:8px;opacity:.92}
.three-status{position:absolute;right:12px;bottom:10px;font-size:18px;font-weight:800;padding:6px 18px;border-radius:12px;z-index:2;max-width:46%;text-align:right}
.three-status[hidden]{display:none}
.three-status.ok{background:var(--ok-soft);color:var(--ok);border:2px solid var(--ok)}
.three-status.bad{background:var(--bad-soft);color:var(--bad);border:2px solid var(--bad)}
.three-status.acc{background:var(--acc-soft);color:var(--acc);border:2px solid var(--acc)}
.three-label{position:absolute;transform:translate(-50%,-100%);font-size:14px;font-weight:700;color:var(--ink);background:var(--card);border:1px solid var(--line);border-radius:6px;padding:0 7px;white-space:nowrap;pointer-events:none}
.three-label.up{color:var(--upper);border-color:var(--upper)}
.three-label.lo{color:var(--lower);border-color:var(--lower)}
.three-label.acc{color:var(--acc);border-color:var(--acc)}
.three-label.side{transform:translate(-100%,-50%)}
.three-label.port{font-size:12px;padding:0 5px;transform:translate(-50%,0)}
.three-label.cam{font-size:11px;padding:0 2px;border-radius:4px;color:var(--upper);border-color:var(--upper)}
.three-label.cam.num{color:var(--ink);border-color:var(--line);transform:translate(-50%,0)}
.three-box.mode-3d .three-label.cam{display:none!important}
@media (max-width:900px){.three-label.cam{display:none!important}.three-hint{display:none}.three-status{left:8px;right:8px;max-width:none;text-align:center;font-size:15px;white-space:normal;overflow-wrap:anywhere}}
.three-info{position:absolute;right:12px;top:12px;width:380px;background:var(--card);border:2px solid var(--acc);border-radius:12px;padding:10px 14px;box-shadow:var(--shadow);font-size:15px;z-index:3;white-space:pre-line}
.three-info[hidden]{display:none}
.three-info .ti-name{font-size:18px;font-weight:800;margin-bottom:4px;padding-right:30px}
.three-info .ti-row{display:flex;gap:10px}.three-info .ti-row span{color:var(--ink2);min-width:2.5em}
.three-info .ti-lamp{margin-top:6px;padding:6px 10px;border-radius:8px;background:var(--ok-soft)}
.three-info .ti-lamp i{display:inline-block;width:11px;height:11px;border-radius:50%;background:var(--ok);margin-right:8px}
.three-info .ti-close{position:absolute;right:8px;top:6px;border:0;background:none;color:var(--ink2);font-size:22px;cursor:pointer}
"""

BODY = """<div class="three-box" data-scene="plant">
<div class="three-stage"></div>
<div class="three-fallback">這台電腦無法顯示 3D 圖（WebGL）。請改看右邊的清單與正視圖。</div>
<div class="three-ui"><button type="button" data-mode="2d">正面看</button><button type="button" data-mode="3d">立體</button><button type="button" data-act="reset">重設視角</button></div>
<div class="three-status" hidden></div>
<div class="three-hint">點任何東西看它是什麼、接哪裡・立體模式可拖曳旋轉、滾輪縮放</div>
<div class="three-info" hidden></div>
</div>"""


def main(out=None):
    out = out or os.path.join(REPO, 'docs', 'setup3d.html')
    three = read(os.path.join(HERE, 'vendor', 'three-0.158.0.min.js'))
    lic = read(os.path.join(HERE, 'vendor', 'LICENSE-three.js.txt'))
    js = read(os.path.join(HERE, 'parts', 'three_pages.js')) + '\n' + read(os.path.join(HERE, 'parts', 'setup3d.js'))
    d = json.dumps(data(), ensure_ascii=False, separators=(',', ':')).replace('</', '<\\/')
    html = ('<!doctype html>\n<html lang="zh-Hant" data-theme="dark"><head><meta charset="utf-8">\n'
            '<meta name="viewport" content="width=device-width,initial-scale=1">\n<title>全機接線圖</title>\n'
            f'<!-- three.js r158 授權（MIT）：\n{lic.replace("--", "- -")}\n-->\n'
            f'<style>{CSS}</style></head><body>\n{BODY}\n'
            f'<script>{three}</script>\n<script>window.SETUP3D_DATA={d};</script>\n<script>{js}</script>\n</body></html>\n')
    os.makedirs(os.path.dirname(out), exist_ok=True)
    with open(out, 'w', encoding='utf-8', newline='\n') as f:
        f.write(html)
    print(f'完成 → {out}（{len(html.encode()) / 1e6:.2f} MB）')
    return out


if __name__ == '__main__':
    main(sys.argv[1] if len(sys.argv) > 1 else None)
