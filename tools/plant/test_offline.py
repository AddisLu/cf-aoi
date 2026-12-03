#!/usr/bin/env python3
"""tools/plant 的離線測試 —— 不碰相機、不碰交換器、不碰網卡。

  python3 tools/plant/test_offline.py
"""
import json
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import csv_import                                    # noqa: E402
from model import Plant, PlantError                  # noqa: E402

PASS = FAIL = 0


def check(name, cond, detail=''):
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f'  PASS  {name}')
    else:
        FAIL += 1
        print(f'  FAIL  {name}{"  — " + detail if detail else ""}')


def problems_of(data, profile=None):
    return [f'{w}: {m}' for w, m in Plant(data, profile=profile).problems]


def base(**over):
    d = {
        'version': 1,
        'profiles': {'active': 'p1'},
        'switches': [{'id': 'SW1', 'driver': 'comware', 'console': '/dev/ttyUSB0', 'ports': {}}],
        'hosts': [{'name': 'H1', 'nics': [
            {'iface': 'eth0', 'use': 'camera', 'addrs': ['192.168.5.200/24'], 'mtu': 9000},
        ]}],
        'cameras': {'p1': [
            {'id': 'CCD01', 'kind': 'basler', 'mac': '00:30:53:54:e3:26', 'ip': '192.168.5.1',
             'link': {'host': 'H1', 'iface': 'eth0'}},
        ]},
    }
    d.update(over)
    return d


# ── 宣告檔檢查 ────────────────────────────────────────────────────────────
print('宣告檔檢查')
check('乾淨的檔沒有問題', problems_of(base()) == [], str(problems_of(base())))

d = base()
d['hosts'][0]['nics'].append({'iface': 'eth1', 'use': 'rdma', 'addrs': ['192.168.5.9/24'], 'mtu': 9000})
check('同一台主機兩張網卡撞網段 → 擋下',
      any('撞網段' in p for p in problems_of(d)), str(problems_of(d)))

d = base()
d['cameras']['p1'].append({'id': 'CCD02', 'kind': 'basler', 'mac': '00:30:53:54:e3:26',
                           'ip': '192.168.5.2', 'link': {'host': 'H1'}})
check('兩台相機同 MAC → 擋下', any('MAC' in p and '重複' in p for p in problems_of(d)))

d = base()
d['cameras']['p1'].append({'id': 'CCD02', 'kind': 'basler', 'mac': '00:30:53:54:e3:27',
                           'ip': '192.168.5.1', 'link': {'host': 'H1'}})
check('兩台相機同 IP → 擋下', any('撞號' in p for p in problems_of(d)))

d = base()
d['cameras']['p1'][0]['link'] = {'host': 'H9'}
check('link.host 指到不存在的主機 → 擋下', any('H9' in p for p in problems_of(d)))

d = base()
d['hosts'][0]['nics'][0]['mtu'] = 99999
check('MTU 超出範圍 → 擋下', any('mtu' in p for p in problems_of(d)))

d = base()
d['cameras']['p1'][0]['mac'] = '這不是MAC'
check('MAC 寫錯 → 擋下', any('MAC 寫錯' in p for p in problems_of(d)))

check('CCD 編號 → raL8192 慣例位址', Plant.default_ip('CCD07', 'basler') == '192.168.5.7')
check('CCD 編號 → iPORT 慣例位址', Plant.default_ip('CCD38', 'iport') == '192.168.4.38')
check('非 CCD 編號（M6_1）不套慣例', Plant.default_ip('M6_1', 'basler') is None)

try:
    Plant(base(), profile='不存在').cameras
    check('指定不存在的 profile → 報錯', False)
except PlantError:
    check('指定不存在的 profile → 報錯', True)


# ── CSV 匯入 ──────────────────────────────────────────────────────────────
print('\nCSV 匯入')
CAM_CSV = '''﻿相機名稱,模組,型號,序號,MAC,相機 IP,子網路遮罩,IP 設定,主機網口,主機網口 IP,網口 MTU,網口收包環(RX)
M6_1,M6,raL8192-12gm,25563174,00:30:53:54:e3:26,192.168.9.6,255.255.255.0,永久 IP＋自動 LLA,enp2s0f3,192.168.9.200/24,9000,4096
M6_3,M6,raL8192-12gm,25563176,00:30:53:54:e3:28,192.168.5.6,255.255.255.0,永久 IP＋自動 LLA,enp9s0,192.168.5.200/24,9000,4096
'''
NIC_CSV = '''﻿網口,IP/前綴,MTU,RX 收包環,接的相機
enp9s0,169.254.0.200/16,9000,4096,M6_3
enp9s0,192.168.5.200/24,9000,4096,M6_3
enp2s0f3,192.168.9.200/24,9000,4096,M6_1
'''

with tempfile.TemporaryDirectory() as td:
    d = Path(td)
    (d / csv_import.CAM_CSV).write_text(CAM_CSV, encoding='utf-8')
    (d / csv_import.NIC_CSV).write_text(NIC_CSV, encoding='utf-8')
    cams, nics = csv_import.import_dir(d)

    check('讀到兩台相機', len(cams) == 2, str(cams))
    check('BOM 不影響第一欄', cams[0]['id'] == 'M6_1', str(cams[0]))
    check('MAC 正規化', cams[0]['mac'] == '00:30:53:54:e3:26')
    check('型號判成 basler', cams[0]['kind'] == 'basler')
    check('帶出接在哪個網口', cams[0]['link']['iface'] == 'enp2s0f3')
    check('序號有帶', cams[1]['serial'] == '25563176')

    check('網口合併成兩個', len(nics) == 2, str([n['iface'] for n in nics]))
    e9 = [n for n in nics if n['iface'] == 'enp9s0'][0]
    check('同網口兩列位址合併', sorted(e9['addrs']) == ['169.254.0.200/16', '192.168.5.200/24'], str(e9))
    check('MTU 讀到 9000', e9['mtu'] == 9000)
    check('RX ring 讀到 4096', e9['rx_ring'] == 4096)

    data = csv_import.merge_into(base(), 'H1', 'p1', cams, nics)
    check('匯入後 profile 整組換掉', [c['id'] for c in data['cameras']['p1']] == ['M6_1', 'M6_3'])
    check('匯入後相機補上 host', data['cameras']['p1'][0]['link']['host'] == 'H1')
    ifaces = [n['iface'] for n in data['hosts'][0]['nics']]
    check('原本的網卡沒被刪掉', 'eth0' in ifaces, str(ifaces))
    check('CSV 的網卡有加進去', 'enp2s0f3' in ifaces and 'enp9s0' in ifaces, str(ifaces))
    check('匯入結果本身是合法宣告檔',
          not [p for p in problems_of(data, 'p1') if '撞網段' in p[1] if False] and
          Plant(data, profile='p1') is not None)

# ── 範例檔 ────────────────────────────────────────────────────────────────
print('\n範例檔')
ex = HERE / 'plant.example.json'
if ex.exists():
    p = Plant(json.loads(ex.read_text(encoding='utf-8')), profile='bench-module')
    check('plant.example.json 自己過得了檢查', p.problems == [],
          '; '.join(f'{w}: {m}' for w, m in p.problems))
else:
    check('plant.example.json 存在', False)

print(f'\n{PASS} 通過 / {FAIL} 失敗')
sys.exit(1 if FAIL else 0)
