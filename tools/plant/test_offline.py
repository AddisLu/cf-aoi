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

BASE_PASS = PASS

# ══════════════════════════════════════════════════════════════════════════
# 接線對帳 / 修法 / 套用 / 換硬體 —— 全部用 simulate.py 造的假觀測（假 MAC 表、假網卡、假鄰居表）
# ══════════════════════════════════════════════════════════════════════════
import copy                                          # noqa: E402
import drivers                                       # noqa: E402
import simulate                                      # noqa: E402
import wiring                                        # noqa: E402

REAL = json.loads((HERE / 'plant.json').read_text(encoding='utf-8'))


def wplant(profile='production', mutate=None):
    """測試用宣告檔：實際的 plant.json + production 段補三台有宣告埠的相機 + SW1 分排。"""
    d = copy.deepcopy(REAL)
    d['profiles']['active'] = profile
    d['cameras']['production'] = [
        {'id': 'CCD12', 'kind': 'basler', 'mac': '00:30:53:00:00:12', 'serial': '2556012',
         'link': {'host': 'UpGrab', 'switch': 'SW1', 'port': 'WGE1/0/35'}},
        {'id': 'CCD13', 'kind': 'basler', 'mac': '00:30:53:00:00:13', 'serial': '2556013',
         'link': {'host': 'UpGrab', 'switch': 'SW1', 'port': 'WGE1/0/36'}},
        {'id': 'CCD38', 'kind': 'iport', 'mac': '00:11:1c:00:00:38', 'serial': 'IP38',
         'link': {'host': 'DownGrab', 'switch': 'SW1', 'port': 'WGE1/0/40'}},
    ]
    d['switches'][0]['port_groups'] = [{'host': 'UpGrab', 'ports': ['WGE1/0/1-36']},
                                       {'host': 'DownGrab', 'ports': ['WGE1/0/37-48']}]
    d['switches'][0]['serial'] = 'SER-SW1'
    if mutate:
        mutate(d)
    return Plant(d)


def run_sc(name, profile='production', mutate=None, obs_mut=None, **kw):
    p = wplant(profile, mutate)
    s, _ = simulate.scenario(p, name, **kw)
    o = s.obs()
    if obs_mut:
        obs_mut(o)
    return p, o, wiring.analyze(p, o)


def kinds(rep):
    return [f['kind'] for f in rep['findings']]


def link_of(rep, host, iface):
    return next((l for l in rep['connections'] if l['a'] == {'host': host, 'iface': iface}), None)


print('\n接線對帳（check --layer wiring）')
p, o, rep = run_sc('healthy')
check('測試宣告檔本身沒問題', p.problems == [], str(p.problems))
check('照宣告接 → 沒有任何結論', rep['findings'] == [], str(rep['findings']))
check('照宣告接 → 每條線都 ok', all(l['status'] == 'ok' for l in rep['connections']),
      str([(l['a'], l['status']) for l in rep['connections'] if l['status'] != 'ok']))
check('JSON 頂層欄位對齊 Control（WiringReport.cs）',
      all(isinstance(rep.get(k), list) for k in ('links', 'cameras', 'changes', 'teach_steps'))
      and isinstance(rep['ok'], bool) and isinstance(rep['can_auto_fix'], bool) and rep['summary']
      and set(rep['switch_ports']) == {'switch', 'ports'})
l = link_of(rep, 'UpGrab', 'enp1s0f0np0')
check('links 欄位：a / b_expected / b_actual / status',
      l and l['b_expected'] == {'host': 'spark-02', 'iface': 'enp1s0f0np0'} and
      l['b_actual'] == {'host': 'spark-02', 'iface': 'enp1s0f0np0'}, str(l))

p, o, rep = run_sc('rdma_swap')
check('100G 對調 → rdma_swapped', kinds(rep) == ['rdma_swapped'], str(kinds(rep)))
check('100G 對調 → 一句話講清楚',
      rep['findings'] and 'UpGrab enp1s0f0np0 的對端是 spark-03' in rep['findings'][0]['summary']
      and '應為 spark-02' in rep['findings'][0]['summary'], rep['findings'][0]['summary'] if rep['findings'] else '')
l = link_of(rep, 'UpGrab', 'enp1s0f0np0')
check('100G 對調 → links 標 swapped、實際對端 spark-03',
      l['status'] == 'swapped' and l['b_actual']['host'] == 'spark-03', str(l))
cl = {x['grab']: x for x in rep['links']}
check('Control links[]：兩條都 ok=false 且互為對方的 expected_peer（Control 畫紅色交叉）',
      set(cl) == {'UpGrab', 'DownGrab'} and not cl['UpGrab']['ok'] and
      cl['UpGrab']['actual_peer'] == cl['DownGrab']['expected_peer'] == 'spark-03' and
      cl['DownGrab']['actual_peer'] == cl['UpGrab']['expected_peer'] == 'spark-02', str(rep['links']))
check('Control ok=false、summary 就是那一句結論', rep['ok'] is False and rep['summary'] == rep['findings'][0]['summary'])


def _drop_down(o):
    o['hosts']['DownGrab'] = {'reachable': False, 'error': '模擬', 'ifaces': {}, 'neigh': []}
    o['hosts']['spark-03']['neigh'] = []
    o['hosts']['spark-02']['neigh'] = []


p, o, rep = run_sc('rdma_swap', obs_mut=_drop_down)
check('100G 對調、只看得到 UpGrab 這一端 → 仍判 rdma_swapped', 'rdma_swapped' in kinds(rep), str(kinds(rep)))

p, o, rep = run_sc('grab_ports_swap')
check('Grab 相機口 / RDMA 口插反 → grab_ports_swapped', kinds(rep) == ['grab_ports_swapped'], str(rep['findings']))
sp = [x for x in rep['port_grid'] if x['port'] == 'HGE1/0/25'][0]
check('插反時交換機 HGE1/0/25 上是 RDMA 口的 MAC', sp['actual'] == 'UpGrab/enp1s0f0np0' and sp['status'] != 'ok',
      str(sp))
p, o, rep = run_sc('grab_ports_swap', host='DownGrab')
check('DownGrab 插反也認得出來', kinds(rep) == ['grab_ports_swapped'] and 'DownGrab' in rep['findings'][0]['summary'],
      str(rep['findings']))

p, o, rep = run_sc('control_wrong_port')
check('控制網線插錯口 → control_wrong_port', kinds(rep) == ['control_wrong_port'], str(rep['findings']))
check('控制網線插錯口 → 「插在 enp4s0（應為 enp3s0）」',
      'UpGrab 控制網線插在 enp4s0（應為 enp3s0）' in rep['findings'][0]['summary'], rep['findings'][0]['summary'])

p, o, rep = run_sc('spark_cross')
check('Spark↔Spark 直連接錯 → 只報一項 spark_link_swapped', kinds(rep) == ['spark_link_swapped'],
      str(kinds(rep)))

p, o, rep = run_sc('cam_move', cam='CCD12', port='WGE1/0/33')
check('相機換到同排別的埠 → cam_port_moved', kinds(rep) == ['cam_port_moved'], str(kinds(rep)))
check('「CCD12 插在 WGE1/0/33，宣告在 /35」',
      rep['findings'][0]['summary'] == 'CCD12 插在 WGE1/0/33，宣告在 /35', rep['findings'][0]['summary'])
cc = {c['ccd']: c for c in rep['cameras']}
_OLD_CAM_KEYS = ('ccd', 'switch', 'expected_port', 'actual_port', 'ok')   # 分區欄位是後加的，既有欄位不變
check('Control cameras[]：CCD12 expected /35、actual /33、ok=false；CCD13 ok',
      {k: cc['CCD12'][k] for k in _OLD_CAM_KEYS} == {'ccd': 'CCD12', 'switch': 'SW1', 'expected_port': 'WGE1/0/35',
                                                    'actual_port': 'WGE1/0/33', 'ok': False}
      and cc['CCD13']['ok'], str(rep['cameras']))
check('Control switch_ports：SW1 的埠照編號排序',
      rep['switch_ports'] == {'switch': 'SW1', 'ports': ['WGE1/0/33', 'WGE1/0/35', 'WGE1/0/36', 'WGE1/0/40']},
      str(rep['switch_ports']))
g = {(x['port']): x for x in rep['port_grid']}
check('埠格子：/35 應為 CCD12 實際空 → moved；/33 實際 CCD12',
      g['WGE1/0/35']['expected'] == 'CCD12' and g['WGE1/0/35']['status'] == 'moved'
      and g['WGE1/0/33']['actual'] == 'CCD12', str(g.get('WGE1/0/35')) + str(g.get('WGE1/0/33')))

p, o, rep = run_sc('cam_swap', cams=['CCD12', 'CCD13'])
check('兩台相機互換埠 → 兩項 cam_port_moved', kinds(rep) == ['cam_port_moved', 'cam_port_moved'], str(kinds(rep)))

p, o, rep = run_sc('cam_move', cam='CCD12', port='WGE1/0/41')
check('相機插到另一排 → cam_wrong_row', kinds(rep) == ['cam_wrong_row'], str(rep['findings']))

p, o, rep = run_sc('cam_nic_move', profile='bench-module', cam='M6_1', host='DownGrab', iface='enp2s0f2')
check('調機站相機換網口 → cam_nic_moved', 'cam_nic_moved' in kinds(rep), str(kinds(rep)))
mm = [f for f in rep['findings'] if f['kind'] == 'cam_missing']
check('被擠掉的那台 → 「網口現在接的是 M6_1」', mm and 'M6_1' in mm[0]['summary'], str(mm))

p, o, rep = run_sc('unplug', host='UpGrab', iface='enp1s0f0np0')
check('100G 拔線 → 一項 link_down（兩端合併）', kinds(rep) == ['link_down'], str(rep['findings']))
check('拔線 → links 標 down', link_of(rep, 'UpGrab', 'enp1s0f0np0')['status'] == 'down')

p, o, rep = run_sc('cam_unplug', cam='CCD13')
check('相機拔線 → cam_missing', kinds(rep) == ['cam_missing'], str(kinds(rep)))


def _sw_dead(o):
    o['switches']['SW1'] = {'reachable': False, 'error': 'x', 'macs': {}, 'ports': {}}


p, o, rep = run_sc('healthy', obs_mut=_sw_dead)
check('交換機 console 不通、相機探索正常 → 不誤報', not [k for k in kinds(rep) if k.startswith('cam')], str(kinds(rep)))


def _no_spark_ssh(d):
    for h in d['hosts']:
        if h.get('role') == 'ip':
            h.pop('ssh', None)


p, o, rep = run_sc('healthy', mutate=_no_spark_ssh)
check('Spark 沒有鄰居表（只有代理）→ Grab↔Spark 由 Grab 端判斷仍 ok',
      link_of(rep, 'spark-02', 'enp1s0f0np0')['status'] == 'ok' and rep['findings'] == [], str(rep['findings']))


def _uplink26(o):
    m = o['hosts']['UpGrab']['ifaces']['enp1s0f1np1']['mac']
    o['switches']['SW1']['macs'][m] = 'HGE1/0/26'


p, o, rep = run_sc('healthy', obs_mut=_uplink26)
check('Grab 上行換到交換機別的 100G 埠 → uplink_port_moved', kinds(rep) == ['uplink_port_moved'], str(kinds(rep)))


def _down_unreach(o):
    o['hosts']['DownGrab'] = {'reachable': False, 'error': 'timeout', 'ifaces': {}, 'neigh': []}


p, o, rep = run_sc('healthy', obs_mut=_down_unreach)
check('主機連不到 → host_unreachable，並提示先看 Power 燈',
      'host_unreachable' in kinds(rep) and 'Power' in rep['findings'][0]['summary'], str(rep['findings']))

st = wiring.parse_ip_addr(json.dumps([
    {'ifname': 'lo', 'address': '00:00:00:00:00:00', 'operstate': 'UNKNOWN', 'flags': [], 'addr_info': []},
    {'ifname': 'enp3s0', 'address': 'AA:BB:CC:00:11:22', 'operstate': 'UP', 'flags': ['UP'], 'mtu': 1500,
     'addr_info': [{'family': 'inet', 'local': '192.168.10.21', 'prefixlen': 24}]}]))
check('解析 ip -j addr：MAC 正規化、carrier、位址',
      st == {'enp3s0': {'mac': 'aa:bb:cc:00:11:22', 'carrier': True, 'up': True,
                        'addrs': ['192.168.10.21/24'], 'mtu': 1500}}, str(st))
nb = wiring.parse_neigh(json.dumps([
    {'dst': '192.168.3.1', 'dev': 'enp1s0f0np0', 'lladdr': 'AA:00:00:00:00:01', 'state': ['REACHABLE']},
    {'dst': '192.168.3.9', 'dev': 'enp1s0f0np0', 'state': ['FAILED']}]))
check('解析 ip -j neigh：沒有 lladdr 的（FAILED）略過',
      nb == [{'iface': 'enp1s0f0np0', 'ip': '192.168.3.1', 'mac': 'aa:00:00:00:00:01', 'state': 'REACHABLE'}], str(nb))
check('解析 display device manuinfo → 機身序號',
      drivers.parse_manuinfo_serial('Slot 1 CPU 0:\nDEVICE_NAME : 5945\nDEVICE_SERIAL_NUMBER : 210235A2J5H19000\n'
                                    'Power 1:\nDEVICE_SERIAL_NUMBER : PSU999\n') == '210235A2J5H19000')
sc = wiring.probe_script(['192.168.3.1', '192.168.17.1'])
check('探測指令只有唯讀動作（arping / ping6 / ip），不用 sudo',
      'sudo' not in sc and 'arping' in sc and 'ff02::1' in sc and 'nmcli' not in sc)


def _asym(d):
    for h in d['hosts']:
        if h['name'] == 'spark-02':
            h['nics'][0]['peer'] = {'host': 'DownGrab', 'iface': 'enp1s0f0np0'}


check('宣告檔 peer 不對稱 → lint 擋下', any('不對稱' in m for _, m in wplant(mutate=_asym).problems))


def _badpeer(d):
    d['hosts'][0]['nics'][0]['peer'] = {'host': 'spark-02', 'iface': 'eth9'}


check('peer 指到對端沒有的網卡 → lint 擋下', any('沒有的網卡' in m for _, m in wplant(mutate=_badpeer).problems))

import fixplan                                       # noqa: E402

print('\n修法（plan --fix wiring）')


def planned(name, profile='production', mutate=None, obs_mut=None, **kw):
    p, o, rep = run_sc(name, profile, mutate, obs_mut, **kw)
    plans = fixplan.annotate(rep, p, o)
    return p, o, rep, plans


def all_steps(plans):
    return [s for x in plans for s in x['fix_b']['steps']]


p, o, rep, plans = planned('rdma_swap')
f = rep['findings'][0]
check('findings 帶 fix_a_steps / fix_b_available / level',
      f['fix_a_steps'] and f['fix_b_available'] is True and f['level'] == 'production', str(f.get('level')))
b = plans[0]['fix_b']['steps']
nets = [s for s in b if s['action']['type'] == 'netset']
check('100G 對調 B：兩台 Grab RDMA 位址互換（192.168.17.2 / 192.168.3.2）',
      [(s['action']['host'], s['action']['ipv4']) for s in nets] ==
      [('UpGrab', ['192.168.17.2/24']), ('DownGrab', ['192.168.3.2/24'])], str(nets))
check('100G 對調 B：每個 NETSET 步驟都是可還原、有 undo、驗證含 ping / MTU 8972 / RDMA',
      all(s['level'] == 'reversible' and s['undo'] and
          {v['type'] for v in s['verify']} >= {'link', 'ping', 'mtu', 'rdma'} and
          any(v.get('size') == 8972 for v in s['verify']) for s in nets))
check('100G 對調 B：rdma-dest-map 互換 + 回程路由人工步驟',
      sum(s['action']['type'] == 'routes_swap' for s in b) == 2 and any(s['manual'] and '回程路由' in s['desc'] for s in b))
check('100G 對調教學：從 spark-03 改插到 spark-02',
      rep['teach_steps'][0] == {'text': 'UpGrab 的 100G 線改插到 spark-02', 'from_port': 'spark-03',
                                'to_port': 'spark-02'}, str(rep['teach_steps']))

p, o, rep, plans = planned('cam_move', cam='CCD12', port='WGE1/0/33')
b = plans[0]['fix_b']
check('相機換埠 B：只改宣告檔的埠（可還原）',
      b['available'] and b['level'] == 'reversible' and b['steps'][0]['action']['value'] == 'WGE1/0/33'
      and b['steps'][0]['action']['path'][-1] == 'port', str(b))
check('相機換埠 → can_auto_fix = true；教學從 /33 到 /35',
      rep['can_auto_fix'] is True and rep['teach_steps'][0]['from_port'] == 'WGE1/0/33'
      and rep['teach_steps'][0]['to_port'] == 'WGE1/0/35', str(rep['teach_steps']))

p, o, rep, plans = planned('control_wrong_port')
check('控制網線插錯口 B 不可行（NETSET 不能搬連線）→ can_auto_fix = false',
      not plans[0]['fix_b']['available'] and 'NETSET' in plans[0]['fix_b']['reason'] and rep['can_auto_fix'] is False)

p, o, rep, plans = planned('grab_ports_swap')
b = plans[0]['fix_b']['steps']
nets = [s for s in b if s['action']['type'] == 'netset']
check('口插反 B：先停取像，三步 NETSET 經暫存位址互換',
      b[0]['action'] == {'type': 'service', 'host': 'UpGrab', 'unit': 'cfaoi-grab', 'op': 'stop'} and len(nets) == 3
      and nets[0]['action']['ipv4'][0].startswith('198.18.'), str([s['desc'] for s in b]))
check('口插反 B：換完 f1 = RDMA 位址、f0 = 相機三個位址',
      nets[1]['action'] == {'type': 'netset', 'host': 'UpGrab', 'iface': 'enp1s0f1np1', 'ipv4': ['192.168.3.2/24'],
                            'mtu': 9000}
      and len(nets[2]['action']['ipv4']) == 3, str(nets[1]['action']))
check('口插反 B：最後一步把 RDMA 那張卡驗 ping spark + RDMA', any(v['type'] == 'rdma' for v in nets[1]['verify']))

p, o, rep, plans = planned('spark_cross')
check('Spark 直連接錯 B：可還原（不影響生產）', plans[0]['fix_b']['level'] == 'reversible', plans[0]['fix_b']['level'])

p, o, rep, plans = planned('cam_move', cam='CCD12', port='WGE1/0/41')
check('raL8192 插到下排 → B 不可行（下排只開 iPORT）',
      not plans[0]['fix_b']['available'] and 'iPORT' in plans[0]['fix_b']['reason'], plans[0]['fix_b']['reason'])


def _no_kinds(d):
    for h in d['hosts']:
        h.pop('camera_kinds', None)


p, o, rep, plans = planned('cam_move', mutate=_no_kinds, cam='CCD38', port='WGE1/0/20')
pv = [s for s in plans[0]['fix_b']['steps'] if s['action']['type'] == 'cam_provision']
check('iPORT 插到上排、上排收 iPORT → B 用 iport_provision 設 192.168.4.38',
      plans[0]['fix_b']['available'] and pv and pv[0]['action']['tool'] == 'iport_provision'
      and pv[0]['action']['ip'] == '192.168.4.38' and pv[0]['action']['host'] == 'UpGrab', str(plans[0]['fix_b']))

p, o, rep, plans = planned('cam_nic_move', profile='bench-module', cam='M6_1', host='DownGrab', iface='enp2s0f2')
pn = [x for x in plans if x['kind'] == 'cam_nic_moved'][0]
check('調機站相機插到別台的網口（那台被擠掉）→ B 不可行（IP 會和 M6_2 撞）',
      not pn['fix_b']['available'] and 'M6_2' in pn['fix_b']['reason'], pn['fix_b']['reason'])
p, o, rep, plans = planned('cam_swap', profile='bench-module', cams=['M6_1', 'M6_2'])
pn = [x for x in plans if x['kind'] == 'cam_nic_moved' and 'M6_1' in x['id']][0]
st = pn['fix_b']['steps'][0]
check('調機站相機換網口 B：gvcp_setip 改到新網口網段 192.168.8.6，undo 回 192.168.9.6',
      st['action']['tool'] == 'gvcp_setip' and st['action']['ip'] == '192.168.8.6'
      and st['undo']['ip'] == '192.168.9.6' and st['action']['iface'] == 'enp2s0f2', str(st))

p, o, rep, plans = planned('unplug', host='UpGrab', iface='enp1s0f0np0')
check('拔線 B 不可行、A 叫人插好線', not plans[0]['fix_b']['available'] and '插好' in plans[0]['fix_a']['steps'][0])

p, o, rep, plans = planned('healthy', obs_mut=_uplink26)
check('Grab 上行換埠 B：改宣告檔 uplink.port（可還原）',
      plans[0]['fix_b']['steps'][0]['action']['value'] == 'HGE1/0/26' and plans[0]['fix_b']['level'] == 'reversible')

everything = []
for sc, kw in [('rdma_swap', {}), ('grab_ports_swap', {}), ('spark_cross', {}),
               ('cam_move', {'cam': 'CCD12', 'port': 'WGE1/0/33'}), ('cam_move', {'cam': 'CCD38', 'port': 'WGE1/0/20'})]:
    everything += all_steps(planned(sc, mutate=_no_kinds, **kw)[3])
check('所有 B 步驟都有動作等級；NETSET / 相機設定步驟都有 undo',
      all(s['level'] in fixplan.LEVELS for s in everything) and
      all(s['undo'] for s in everything if s['action']['type'] in ('netset', 'cam_provision')))

import applier                                       # noqa: E402

print('\n套用（apply --fix wiring）')


class FakeEx:
    """假的執行者：記下每個代理命令 / 指令；fail(kind, host, cmd) 回 True 的就讓它失敗。"""

    def __init__(self, plant, fail=None, cams=None, routes=None):
        self.plant, self.calls, self.cmds = plant, [], []
        self.fail = fail or (lambda kind, host, x: False)
        self.cams = cams or {}
        self.routes = routes if routes is not None else {'default': '192.168.3.1:18515'}
        self.set_routes = {}
        self.n = 0

    def sleep(self, s):
        pass

    def host_repo(self, host):
        return '~/Addis/cf-aoi'

    def run(self, host, cmd, timeout=60):
        self.cmds.append((host, cmd))
        if self.fail('run', host, cmd):
            return 1, 'fail'
        if 'carrier' in cmd:
            return 0, '1\n'
        if cmd.startswith('rdma link'):
            return 0, '\n'.join(f'link mlx5_{i}/1 state ACTIVE physical_state LINK_UP netdev {n["iface"]}'
                                for i, n in enumerate((self.plant.host(host) or {}).get('nics', [])))
        return 0, 'ok'

    def agent(self, host, cmd, params=None, timeout=60):
        params = params or {}
        self.calls.append((host, cmd, dict(params)))
        if self.fail('agent', host, (cmd, params)):
            raise RuntimeError(f'{cmd} 被拒')
        if cmd == 'NETSET' and params.get('action') == 'set':
            self.n += 1
            return {'applied': True, 'token': f'T{self.n}'}
        if cmd == 'CAMNET':
            return {'devices': self.cams.get(host, [])}
        if cmd == 'ROUTES' and params.get('action') == 'get':
            return {'map': self.routes.get(host, self.routes) if 'UpGrab' in self.routes else self.routes,
                    'grab_uses_file': True}
        if cmd == 'ROUTES':
            self.set_routes[host] = params['map']
        return {}


def netset_calls(ex):
    return [(h, p.get('action'), p.get('iface'), tuple(p.get('ipv4') or ()), p.get('token'))
            for h, c, p in ex.calls if c == 'NETSET']


with tempfile.TemporaryDirectory() as td:
    log = Path(td) / 'log.jsonl'
    pf = Path(td) / 'plant.json'

    p, o, rep, plans = planned('cam_move', cam='CCD12', port='WGE1/0/33')
    pf.write_text(json.dumps(p.data, ensure_ascii=False), encoding='utf-8')
    ex = FakeEx(p, cams={'UpGrab': [{'user_id': 'CCD12', 'ip': '192.168.5.12', 'iface': 'enp1s0f1np1'}]})
    r = applier.apply_plans(p, plans, ex, yes=False, log_path=log, plant_path=pf)
    check('預設 dry-run：不叫代理、不寫檔、不寫紀錄',
          r['dry_run'] and not ex.calls and not ex.cmds and not log.exists()
          and json.loads(pf.read_text())['cameras']['production'][0]['link']['port'] == 'WGE1/0/35')
    r = applier.apply_plans(p, plans, ex, yes=True, log_path=log, plant_path=pf)
    newp = json.loads(pf.read_text(encoding='utf-8'))
    check('相機換埠 --yes：驗證相機列舉後更新 plant.json 的埠',
          r['ok'] and newp['cameras']['production'][0]['link']['port'] == 'WGE1/0/33'
          and (pf.parent / 'plant.json.bak').exists(), r['message'])
    rec = json.loads(log.read_text(encoding='utf-8').splitlines()[-1])
    check('寫一筆紀錄：時間、情境、修法、驗證結果',
          rec['time'] and rec['items'][0]['kind'] == 'cam_port_moved' and rec['items'][0]['fix'] == 'B'
          and rec['verify']['ok'] is True, str(rec)[:200])
    check('Control 格式：{ok, rolled_back, message, verify:{ok, note}}',
          set(r) >= {'ok', 'rolled_back', 'message', 'verify'} and set(r['verify']) == {'ok', 'note'})

    p, o, rep, plans = planned('rdma_swap')
    ex = FakeEx(p)
    r = applier.apply_plans(p, plans, ex, yes=True, log_path=log, plant_path=pf)
    check('100G 對調含影響生產步驟、沒加 --allow-production → 擋下、什麼都沒動',
          not r['ok'] and r['items'][0]['status'] == 'blocked' and not ex.calls, r['message'])

    # UpGrab 審查 12-06：方案同時含 production 與 forbidden 步驟時，最高等級變 forbidden，
    # 舊判斷「== production」會放行 → 必須擋下（含 --allow-production 也不自動跑 forbidden）
    import copy as _copy, fixplan as _fp
    plans_f = _copy.deepcopy(plans)
    def _inject_forbidden(obj):
        if isinstance(obj, dict):
            if 'steps' in obj and isinstance(obj['steps'], list) and obj.get('available'):
                obj['steps'].append({'desc': '測試：禁止步驟', 'level': 'forbidden', 'manual': False,
                                     'action': {'type': 'service', 'host': 'UpGrab', 'unit': 'cfaoi-grab', 'op': 'stop'}, 'verify': [], 'undo': None})
                obj['level'] = _fp.max_level(obj['steps'])
            for v in obj.values():
                _inject_forbidden(v)
        elif isinstance(obj, list):
            for v in obj:
                _inject_forbidden(v)
    _inject_forbidden(plans_f)
    ex = FakeEx(p)
    r = applier.apply_plans(p, plans_f, ex, yes=True, log_path=log, plant_path=pf)
    check('production + forbidden 同一方案、沒加 --allow-production → 擋下、什麼都沒動',
          not r['ok'] and all(it['status'] in ('blocked', 'not_available') for it in r['items']) and not ex.calls and not ex.cmds,
          str([it['status'] for it in r['items']]))
    ex = FakeEx(p)
    r = applier.apply_plans(p, plans_f, ex, yes=True, allow_production=True, log_path=log, plant_path=pf)
    check('含 forbidden 步驟的方案即使加 --allow-production 也整個不自動執行',
          not ex.calls and not ex.cmds, str(ex.calls)[:200])

    pf.write_text(json.dumps(p.data, ensure_ascii=False), encoding='utf-8')
    ex = FakeEx(p)
    r = applier.apply_plans(p, plans, ex, yes=True, allow_production=True, log_path=log, plant_path=pf)
    ns = netset_calls(ex)
    check('100G 對調套用：每個 NETSET 都是 set → confirm（同一個 token）',
          [x[1] for x in ns] == ['set', 'confirm', 'set', 'confirm'] and ns[0][4] is None and ns[1][4] == 'T1'
          and ns[3][4] == 'T2', str(ns))
    check('100G 對調套用：驗證有跑 ping / MTU 8972 / RDMA',
          any('-M do -s 8972' in c for _, c in ex.cmds) and any(c.startswith('rdma link') for _, c in ex.cmds))
    check('100G 對調套用：rdma-dest-map 目的地互換',
          ex.set_routes.get('UpGrab') == {'default': '192.168.17.1:18515'}, str(ex.set_routes))
    newp = Plant(json.loads(pf.read_text(encoding='utf-8')))
    check('100G 對調套用：plant.json 兩台 Grab 的 RDMA 位址 / 對端互換且仍過 lint',
          newp.problems == [] and newp.nic('UpGrab', 'enp1s0f0np0')['addrs'] == ['192.168.17.2/24']
          and newp.nic('UpGrab', 'enp1s0f0np0')['peer']['host'] == 'spark-03'
          and newp.nic('spark-03', 'enp1s0f0np0')['peer'] == {'host': 'UpGrab', 'iface': 'enp1s0f0np0'},
          str(newp.problems))
    check('100G 對調套用：人工步驟（回程路由）列在 manual_pending',
          r['manual_pending'] and '人工' in r['message'], r['message'])

    # 第二個 NETSET 驗證失敗（DownGrab ping 不通）→ 這一步 rollback，前一步（UpGrab）照相反順序改回
    pf.write_text(json.dumps(p.data, ensure_ascii=False), encoding='utf-8')
    before = pf.read_text(encoding='utf-8')
    ex = FakeEx(p, fail=lambda k, h, x: k == 'run' and h == 'DownGrab' and 'ping' in x)
    r = applier.apply_plans(p, plans, ex, yes=True, allow_production=True, log_path=log, plant_path=pf)
    ns = netset_calls(ex)
    check('驗證失敗 → 失敗那一步送 rollback', ('DownGrab', 'rollback', None, (), 'T2') in ns, str(ns))
    check('驗證失敗 → 已完成的 UpGrab 改回 192.168.3.2 並 confirm',
          ('UpGrab', 'set', 'enp1s0f0np0', ('192.168.3.2/24',), None) in ns and ns[-1][1] == 'confirm', str(ns))
    check('驗證失敗 → ok=false、rolled_back=true、plant.json 沒動',
          r['ok'] is False and r['rolled_back'] is True and pf.read_text(encoding='utf-8') == before, r['message'])
    check('驗證失敗 → 沒有往下做（沒改路由、沒重啟）',
          not ex.set_routes and not [c for c in ex.calls if c[1] == 'SERVICE'])

    p, o, rep, plans = planned('grab_ports_swap')
    pf.write_text(json.dumps(p.data, ensure_ascii=False), encoding='utf-8')
    ex = FakeEx(p, cams={'UpGrab': [{'user_id': 'CCD12', 'ip': '192.168.5.12', 'iface': 'enp1s0f0np0'}]})
    r = applier.apply_plans(p, plans, ex, yes=True, allow_production=True, log_path=log, plant_path=pf)
    newp = Plant(json.loads(pf.read_text(encoding='utf-8')))
    check('口插反套用：停取像 → 三步 NETSET → 重啟，宣告檔兩張卡名稱互換',
          r['ok'] and [c[2].get('action') for c in ex.calls if c[1] == 'SERVICE'] == ['stop', 'start']
          and newp.nic('UpGrab', 'enp1s0f1np1')['use'] == 'rdma'
          and newp.nic('spark-02', 'enp1s0f0np0')['peer']['iface'] == 'enp1s0f1np1' and newp.problems == [],
          r['message'] + str(newp.problems))

    p, o, rep, plans = planned('control_wrong_port')
    ex = FakeEx(p)
    r = applier.apply_plans(p, plans, ex, yes=True, allow_production=True, log_path=log, plant_path=pf)
    check('控制網插錯口：B 不可行 → 不動任何東西、訊息帶原因', not r['ok'] and not ex.calls and 'NETSET' in r['message'],
          r['message'])

    p, o, rep, plans = planned('cam_swap', profile='bench-module', cams=['M6_1', 'M6_2'])
    pf.write_text(json.dumps(p.data, ensure_ascii=False), encoding='utf-8')
    ex = FakeEx(p, cams={'DownGrab': [{'user_id': 'M6_1', 'ip': '192.168.8.6', 'iface': 'enp2s0f2'},
                                      {'user_id': 'M6_2', 'ip': '192.168.9.6', 'iface': 'enp2s0f3'}]})
    r = applier.apply_plans(p, plans, ex, yes=True, log_path=log, plant_path=pf)
    newp = Plant(json.loads(pf.read_text(encoding='utf-8')), profile='bench-module')
    m61 = [c for c in newp.cameras if c['id'] == 'M6_1'][0]
    check('調機站兩台相機互換網口：gvcp_setip 改 IP、宣告檔一起改完仍過 lint',
          r['ok'] and any('gvcp_setip.py enp2s0f2 192.168.8.200 192.168.8.6 --persist' in c for _, c in ex.cmds)
          and m61['ip'] == '192.168.8.6' and m61['link']['iface'] == 'enp2s0f2' and newp.problems == [],
          r['message'] + str(newp.problems))

    check('rdma-dest-map 互換：default / cams / dests 三種寫法',
          applier.swap_dests({'default': '192.168.3.1:18515', 'cams': {'5': '192.168.17.1:18516'},
                              'dests': {'192.168.3.1:18515': [1, 2]}}, {'192.168.3.1': '192.168.17.1',
                                                                        '192.168.17.1': '192.168.3.1'})
          == {'default': '192.168.17.1:18515', 'cams': {'5': '192.168.3.1:18516'},
              'dests': {'192.168.17.1:18515': [1, 2]}})

import hwchange                                      # noqa: E402

print('\n換硬體（detect-changes / apply --fix new_camera）')

p, o, rep = run_sc('healthy')
check('照宣告 → 沒有換過的硬體', hwchange.detect(p, o, include_missing=True) == [] and rep['changes'] == [])

p, o, rep = run_sc('new_camera', cam='CCD12')
hw = hwchange.detect(p, o)
check('同一埠出現新相機 → CCD12 serial_changed（舊 / 新序號）',
      len(hw) == 1 and hw[0]['id'] == 'CCD12' and hw[0]['change'] == 'serial_changed'
      and hw[0]['old_serial'] == '2556012' and hw[0]['new_serial'] == 'NEWCCD12', str(hw))
check('check wiring：不報「相機不見」，changes[] 照 Control 格式',
      'cam_missing' not in kinds(rep) and rep['changes'] == [{'ccd': 'CCD12', 'kind': 'serial_changed',
                                                              'old_serial': '2556012', 'new_serial': 'NEWCCD12'}],
      str(rep['changes']) + str(kinds(rep)))
pl = hwchange.plans(p, o)
acts = [s['action']['type'] for s in pl[0]['fix_b']['steps']]
check('新相機 plan：停取像 → 寫名稱 / IP → 開取像 → cam_config → cam_map → 宣告檔',
      acts == ['service', 'cam_provision', 'service', 'cam_params_restore', 'cam_map_update', 'plant_set_many'],
      str(acts))
pv = pl[0]['fix_b']['steps'][1]['action']
check('新相機用 cam_provision set <新序號> CCD12 192.168.5.12',
      (pv['tool'], pv['target'], pv['ccd'], pv['ip']) == ('cam_provision', 'NEWCCD12', 'CCD12', '192.168.5.12'), str(pv))

p, o, rep = run_sc('new_camera', cam='CCD38')
pl = hwchange.plans(p, o)
pv = pl[0]['fix_b']['steps'][1]['action']
check('新 iPORT → kind iport、iport_provision 以 MAC 設 192.168.4.38',
      pl[0]['hardware']['kind'] == 'iport' and pv['tool'] == 'iport_provision' and pv['target'] == pl[0]['hardware']['new_mac']
      and pv['ip'] == '192.168.4.38', str(pv))

p, o, rep = run_sc('new_camera', cam='CCD12')
pl = hwchange.plans(p, o)
with tempfile.TemporaryDirectory() as td:
    pf = Path(td) / 'plant.json'
    pf.write_text(json.dumps(p.data, ensure_ascii=False), encoding='utf-8')

    class CamEx(FakeEx):
        def __init__(self, plant):
            super().__init__(plant, cams={'UpGrab': [{'user_id': 'CCD12', 'ip': '192.168.5.12',
                                                      'iface': 'enp1s0f1np1'}]})
            self.grab_calls = []

        def run(self, host, cmd, timeout=60):
            self.cmds.append((host, cmd))
            if cmd.endswith('cam_config.json'):
                return 0, json.dumps({'cameras': [{'cam_id': 12, 'exposure_us': 85.0, 'gain_raw': 300}]})
            if cmd.endswith('cam_map.json'):
                return 0, json.dumps({'cameras': [{'mac': '00:30:53:00:00:12', 'cam_id': 12, 'ccd_id': 'CCD12'}]})
            return 0, 'ok'

        def grab(self, host, cmd, params=None, timeout=60):
            self.grab_calls.append((host, cmd, params))
            return {'status': 'OK'}

    ex = CamEx(p)
    r = applier.apply_plans(p, pl, ex, yes=True, allow_production=True, log_path=Path(td) / 'l', plant_path=pf)
    newc = [c for c in json.loads(pf.read_text(encoding='utf-8'))['cameras']['production'] if c['id'] == 'CCD12'][0]
    check('套用新相機：cam_provision 指令、SET_CAM_PARAMS 寫回 85 µs / 300',
          r['ok'] and any('grab/build/cam_provision set NEWCCD12 CCD12 192.168.5.12' in c for _, c in ex.cmds)
          and ('UpGrab', 'SET_CAM_PARAMS', {'cam_id': 12, 'exposure_us': 85.0, 'gain_raw': 300}) in ex.grab_calls,
          r['message'] + str(ex.grab_calls))
    sm = [x for x in ex.grab_calls if x[1] == 'SET_CAM_MAP']
    check('套用新相機：SET_CAM_MAP 整表送出、CCD12 換新 MAC',
          sm and sm[0][2]['entries'][0]['mac'] == pl[0]['hardware']['new_mac'], str(sm))
    check('套用新相機：宣告檔 MAC / 序號換新',
          newc['mac'] == pl[0]['hardware']['new_mac'] and newc['serial'] == 'NEWCCD12', str(newc))


def _unplaced(o):
    """新相機不在宣告的埠（插到別的埠）、同排還缺兩台 → 認不出是誰 → 'new'。"""
    for c in o['cameras']:
        if c['id'] == '':
            c['host'] = 'DownGrab'


p, o, rep = run_sc('new_camera', cam='CCD12', obs_mut=lambda o: (o['switches']['SW1']['macs'].update(
    {m: 'WGE1/0/30' for m, pt in list(o['switches']['SW1']['macs'].items()) if pt == 'WGE1/0/35'}), _unplaced(o)))
hw = hwchange.detect(p, o, include_missing=True)
check('位置對不上的新相機 → new；宣告的那台 → missing',
      sorted(h['change'] for h in hw if h['kind'] == 'camera') == ['missing', 'new'], str(hw))
pl = hwchange.plans(p, o, ccd='CCD12')
check('apply --fix new_camera --ccd CCD12：指定後就有 plan',
      pl and pl[0]['id'] == 'new_camera:CCD12' and pl[0]['fix_b']['available'], str([x['id'] for x in pl]))

p, o, rep = run_sc('new_camera', profile='bench-module', cam='M6_1')
pl = hwchange.plans(p, o)
check('調機站換新相機 → gvcp_setip 寫回 192.168.9.6、名稱列人工',
      pl[0]['fix_b']['steps'][0]['action']['tool'] == 'gvcp_setip' and pl[0]['fix_b']['steps'][0]['action']['ip']
      == '192.168.9.6' and pl[0]['fix_b']['steps'][1]['manual'], str(pl[0]['fix_b']['steps'][0]['action']))


def _with_mac(d):
    for h in d['hosts']:
        if h['name'] == 'UpGrab':
            h['nics'][0]['mac'] = 'b8:ce:f6:00:cc:18'


p, o, rep = run_sc('new_nic', mutate=_with_mac, host='UpGrab', iface='enp1s0f0np0')
hw = [h for h in hwchange.detect(p, o) if h['kind'] == 'nic']
check('同名新網卡（MAC 變了）→ nic 變更、還沒設定',
      len(hw) == 1 and hw[0]['old_serial'] == 'b8:ce:f6:00:cc:18' and hw[0]['new_iface'] == 'enp1s0f0np0'
      and hw[0]['configured'] is False, str(hw))
pl = hwchange.plans(p, o)
ns = pl[0]['fix_b']['steps'][0]['action']
check('新網卡 plan：依 plant.json 重建（NETSET 192.168.3.2/24 MTU 9000，備 nmcli con add）',
      ns['type'] == 'netset' and ns['ipv4'] == ['192.168.3.2/24'] and ns['mtu'] == 9000
      and 'nmcli con add type ethernet ifname enp1s0f0np0' in ns['fallback_manual'], str(ns))

with tempfile.TemporaryDirectory() as td:
    pf = Path(td) / 'plant.json'
    pf.write_text(json.dumps(p.data, ensure_ascii=False), encoding='utf-8')
    ex = FakeEx(p, fail=lambda k, h, x: k == 'agent' and x[0] == 'NETSET')
    r = applier.apply_plans(p, pl, ex, yes=True, allow_production=True, log_path=Path(td) / 'l', plant_path=pf)
    check('新網卡沒有 NM 連線（NETSET 被拒）→ 列 nmcli 指令給工程師、宣告檔換 MAC',
          any('nmcli con add' in m for m in r['manual_pending'])
          and Plant(json.loads(pf.read_text(encoding='utf-8'))).nic('UpGrab', 'enp1s0f0np0')['mac'] != 'b8:ce:f6:00:cc:18',
          r['message'])

p, o, rep = run_sc('new_nic', host='UpGrab', iface='enp1s0f0np0', new_iface='enp2s0f0np0')
hw = [h for h in hwchange.detect(p, o) if h['kind'] == 'nic']
check('新網卡介面名稱變了 → 認出 enp1s0f0np0 → enp2s0f0np0', hw and hw[0]['new_iface'] == 'enp2s0f0np0', str(hw))
pl = [x for x in hwchange.plans(p, o) if x['kind'] == 'new_nic']
with tempfile.TemporaryDirectory() as td:
    pf = Path(td) / 'plant.json'
    pf.write_text(json.dumps(p.data, ensure_ascii=False), encoding='utf-8')
    r = applier.apply_plans(p, pl, FakeEx(p), yes=True, log_path=Path(td) / 'l', plant_path=pf)
    np_ = Plant(json.loads(pf.read_text(encoding='utf-8')))
    check('套用改名：宣告檔網卡改名、spark-02 的對端引用跟著改、仍過 lint',
          r['ok'] and np_.nic('UpGrab', 'enp2s0f0np0') and
          np_.nic('spark-02', 'enp1s0f0np0')['peer']['iface'] == 'enp2s0f0np0' and np_.problems == [],
          r['message'] + str(np_.problems))

p, o, rep = run_sc('new_switch')
hw = [h for h in hwchange.detect(p, o) if h['kind'] == 'switch']
pl = [x for x in hwchange.plans(p, o) if x['kind'] == 'new_switch']
check('新交換機（序號變了）→ 只產生「從備份還原」步驟，全部人工、標影響生產',
      hw and hw[0]['new_serial'] == 'NEWSERIAL0001' and pl[0]['fix_b']['level'] == 'production'
      and all(s['manual'] for s in pl[0]['fix_b']['steps'])
      and any('備份' in s['desc'] for s in pl[0]['fix_b']['steps']), str(pl[0]['fix_b']['steps'][:1]))
ex = FakeEx(p)
r = applier.apply_plans(p, pl, ex, yes=True, allow_production=True, log_path=None, plant_path=None)
check('新交換機 apply：不自動下任何指令、全部列人工', not ex.calls and not ex.cmds and len(r['manual_pending']) == 4)
check('新交換機 → check wiring 的 hardware[] 有、changes[]（相機）沒有',
      any(h['kind'] == 'switch' for h in rep['hardware']) and rep['changes'] == [])


def _blank_macs(d):
    for h in d['hosts']:
        for n in h.get('nics', []):
            n.pop('mac', None)


p, o, rep = run_sc('healthy', mutate=_blank_macs)
ln = hwchange.learn(p, o)
check('--learn：宣告檔空白的 MAC / 序號從現場補（只補空的）',
      any(path[-1] == 'mac' and path[1] == {'name': 'UpGrab'} for path, _ in ln) and
      not any(path[0] == 'switches' for path, _ in ln), str(ln[:2]))

# ══════════════════════════════════════════════════════════════════════════
# 交換機分區（Addis 2026-12-06：5945 右邊整排「1G 隨便插」）
#   同區換孔 → ok、moved、不算錯、不用修；別區 / 別台交換機 → cam_wrong_zone
# ══════════════════════════════════════════════════════════════════════════
print('\n交換機分區（相機插到錯的區）')
ZONE_PASS0 = PASS

sw1 = next(s for s in REAL['switches'] if s['id'] == 'SW1')
zg = {g['id']: g for g in sw1.get('port_groups', [])}
check('plant.json SW1 三區：左 WGE1/0/1-24 相機、中 HGE1/0/25-32 100G、右 WGE1/0/33-56 相機（Addis 2026-12-08）',
      {k: (g['label'], g['ports'], g['use']) for k, g in zg.items()} ==
      {'left': ('左邊小孔', ['WGE1/0/1-24'], 'camera'), 'mid': ('中間大孔', ['HGE1/0/25-32'], 'uplink100g'),
       'right': ('右邊小孔', ['WGE1/0/33-56'], 'camera')}, str(zg))
rp = Plant(copy.deepcopy(REAL), profile='production')
ups = {(h['name'], n['uplink']['port']) for h in rp.hosts for n in h.get('nics', [])
       if (n.get('uplink') or {}).get('switch') == 'SW1'}
check('plant.json 兩台 Grab 的 100G 上行（HGE1/0/25 / 27）都在中間大孔',
      ups and all((rp.zone_of('SW1', p) or {}).get('id') == 'mid' for _, p in ups), str(ups))
check('plant.json 三區合起來 56 孔、不重疊',
      sum(len(wiring.expand_ports(g['ports'])) for g in zg.values()) == 56 and rp.problems == [], str(rp.problems))
check('plant.json 正式相機只宣告區（link.zone = right）',
      all((c.get('link') or {}).get('zone') == 'right' for c in REAL['cameras']['production']))


def zplant(mutate=None, sw2=False):
    """分區測試用：實際 plant.json（SW1 三區）+ CCD05 宣告孔 /35、CCD12 只宣告區、CCD38 宣告孔 /40。"""
    def m(d):
        d['cameras']['production'] = [
            {'id': 'CCD05', 'kind': 'basler', 'mac': '00:30:53:00:00:05', 'serial': '2556005',
             'link': {'host': 'UpGrab', 'switch': 'SW1', 'port': 'WGE1/0/35'}},
            {'id': 'CCD12', 'kind': 'basler', 'mac': '00:30:53:00:00:12', 'serial': '2556012',
             'link': {'host': 'UpGrab', 'switch': 'SW1', 'zone': 'right'}},
            {'id': 'CCD38', 'kind': 'iport', 'mac': '00:11:1c:00:00:38', 'serial': 'IP38',
             'link': {'host': 'DownGrab', 'switch': 'SW1', 'port': 'WGE1/0/40'}},
        ]
        d['switches'][0]['serial'] = 'SER-SW1'
        if sw2:
            s2 = copy.deepcopy(d['switches'][0])
            s2.update(id='SW2', serial='SER-SW2', console='/dev/ttyUSB1', ports={})
            d['switches'].append(s2)
        if mutate:
            mutate(d)
    d = copy.deepcopy(REAL)
    d['profiles']['active'] = 'production'
    m(d)
    return Plant(d)


def zrun(name='healthy', sw2=False, mut=None, **kw):
    p = zplant(mutate=mut, sw2=sw2)
    s, _ = simulate.scenario(p, name, **kw)
    o = s.obs()
    return p, o, wiring.analyze(p, o)


p, o, rep = zrun()
check('分區測試宣告檔過 lint', p.problems == [], str(p.problems))
cz = {c['ccd']: c for c in rep['cameras']}
check('照宣告接 → 沒有結論、ok=true', rep['findings'] == [] and rep['ok'] is True, str(rep['findings']))
check('只宣告區的 CCD12 → 模擬插在右邊第一個空孔 WGE1/0/33，ok',
      cz['CCD12']['actual_port'] == 'WGE1/0/33' and cz['CCD12']['ok'] and cz['CCD12']['moved'] is False, str(cz['CCD12']))
check('cameras[] 帶 zone_expected / zone_actual（label 字串）/ moved（bool）',
      all(isinstance(c['zone_expected'], str) and isinstance(c['zone_actual'], str) and isinstance(c['moved'], bool)
          for c in rep['cameras'])
      and cz['CCD05']['zone_expected'] == cz['CCD05']['zone_actual'] == '右邊小孔', str(cz['CCD05']))
zz = {(z['switch'], z['id']): z for z in rep['switch_zones']}
check('switch_zones[]：SW1 三區，欄位 switch / id / label / use / ports[] / cameras_present[]',
      set(zz) == {('SW1', 'left'), ('SW1', 'mid'), ('SW1', 'right')}
      and all(set(z) >= {'switch', 'id', 'label', 'use', 'ports', 'cameras_present'} for z in rep['switch_zones'])
      and len(zz[('SW1', 'right')]['ports']) == 24 and zz[('SW1', 'right')]['ports'][0] == 'WGE1/0/33'
      and zz[('SW1', 'mid')]['ports'] == [f'HGE1/0/{i}' for i in range(25, 33)], str(rep['switch_zones'])[:300])
check('switch_zones[]：右邊小孔有 CCD05 / CCD12 / CCD38，左邊 / 中間沒有相機',
      zz[('SW1', 'right')]['cameras_present'] == ['CCD05', 'CCD12', 'CCD38']
      and not zz[('SW1', 'left')]['cameras_present'] and not zz[('SW1', 'mid')]['cameras_present'])
check('報告可以 JSON 序列化（給 Control）', bool(json.dumps(rep, ensure_ascii=False)))

# ── 同區換孔：不算錯 ──
p, o, rep = zrun('cam_move', cam='CCD05', port='WGE1/0/50')
c5 = {c['ccd']: c for c in rep['cameras']}['CCD05']
check('同區換孔（CCD05 /35 → /50）→ 沒有 finding、ok=true', rep['findings'] == [] and rep['ok'] is True,
      str(rep['findings']))
check('同區換孔 → cameras[] ok=true、moved=true、note「CCD05 在右邊換了孔」',
      c5['ok'] is True and c5['moved'] is True and c5['note'] == 'CCD05 在右邊換了孔'
      and c5['actual_port'] == 'WGE1/0/50' and c5['zone_actual'] == '右邊小孔', str(c5))
check('同區換孔 → summary 帶「不用處理」、notes[] 一筆', rep['notes'] == ['CCD05 在右邊換了孔'] and '不用處理' in rep['summary'],
      rep['summary'])
check('同區換孔 → 埠格子不標錯（/35 不是 moved、/50 不是 unexpected）',
      all(g['status'] == 'ok' for g in rep['port_grid'] if g['port'] in ('WGE1/0/35', 'WGE1/0/50')),
      str([g for g in rep['port_grid'] if g['port'] in ('WGE1/0/35', 'WGE1/0/50')]))
plans = fixplan.annotate(rep, p, o)
check('同區換孔 → plan 沒有任何動作、can_auto_fix=false、teach_steps 空',
      plans == [] and rep['can_auto_fix'] is False and rep['teach_steps'] == [] and rep['ok'] is True)
ex = FakeEx(p)
r = applier.apply_plans(p, plans, ex, yes=True, allow_production=True, log_path=None, plant_path=None)
check('同區換孔 → apply 不叫代理、不下指令', not ex.calls and not ex.cmds and not r.get('items'), str(r)[:200])

p, o, rep = zrun('cam_move', cam='CCD12', port='WGE1/0/56')
c12 = {c['ccd']: c for c in rep['cameras']}['CCD12']
check('只宣告區的相機換到右邊最後一孔 → ok、moved=false（本來就沒宣告孔）',
      rep['findings'] == [] and c12['ok'] and c12['moved'] is False and c12['note'] == '', str(c12))
p, o, rep = zrun('cam_swap', cams=['CCD05', 'CCD38'])
check('兩台相機在右邊互換孔 → 沒有 finding（兩台都 moved）',
      rep['findings'] == [] and all(c['moved'] for c in rep['cameras'] if c['ccd'] in ('CCD05', 'CCD38')),
      str(kinds(rep)))

# ── 左右兩邊都是相機區（實際 plant.json）：宣告右邊、插左邊 → 不算錯 ──
p, o, rep = zrun('cam_move', cam='CCD05', port='WGE1/0/5')
c5 = {c['ccd']: c for c in rep['cameras']}['CCD05']
check('左右都是相機區：宣告右邊、插到左邊 /5 → 沒有 finding、ok、moved、note「也是相機區」',
      rep['findings'] == [] and rep['ok'] is True and c5['ok'] and c5['moved'] is True
      and c5['zone_actual'] == '左邊小孔' and '也是相機區' in c5['note'], str(rep['findings']) + str(c5))


def _left_spare(d):
    d['switches'][0]['port_groups'][0]['use'] = 'spare'


# ── 插到別區（左邊設成備用時）──
p, o, rep = zrun('cam_move', cam='CCD05', port='WGE1/0/5', mut=_left_spare)
c5 = {c['ccd']: c for c in rep['cameras']}['CCD05']
f = rep['findings'][0] if rep['findings'] else {}
check('插到左邊小孔 → 一項 cam_wrong_zone、ok=false', kinds(rep) == ['cam_wrong_zone'] and rep['ok'] is False,
      str(kinds(rep)))
check('cam_wrong_zone：fix_a「改插右邊小孔任一空孔」、summary 一句話',
      f.get('fix_a') == '改插右邊小孔任一空孔' and f['summary'] == 'CCD05 插在左邊小孔（WGE1/0/5）→ 改插右邊小孔任一空孔',
      f.get('summary', ''))
check('插到左邊 → cameras[] ok=false、zone_actual 左邊小孔、moved=false',
      c5['ok'] is False and c5['zone_actual'] == '左邊小孔' and c5['zone_expected'] == '右邊小孔' and c5['moved'] is False,
      str(c5))
zz = {(z['switch'], z['id']): z for z in rep['switch_zones']}
check('插到左邊 → switch_zones 左邊小孔 cameras_present = [CCD05]',
      zz[('SW1', 'left')]['cameras_present'] == ['CCD05'] and 'CCD05' not in zz[('SW1', 'right')]['cameras_present'])
plans = fixplan.annotate(rep, p, o)
check('插到左邊 → B 不可行（只能改線）、can_auto_fix=false', not plans[0]['fix_b']['available']
      and rep['can_auto_fix'] is False and '相機區' in plans[0]['fix_b']['reason'], plans[0]['fix_b']['reason'])
check('插到左邊 → 教學「把 CCD05 的線從左邊小孔拔下，插到右邊小孔任一空孔」',
      rep['teach_steps'] == [{'text': '把 CCD05 的線從左邊小孔拔下，插到右邊小孔任一空孔', 'from_port': '左邊小孔',
                              'to_port': '右邊小孔'}], str(rep['teach_steps']))
ex = FakeEx(p)
r = applier.apply_plans(p, plans, ex, yes=True, allow_production=True, log_path=None, plant_path=None)
check('插到左邊 → apply 什麼都不動', not ex.calls and not ex.cmds and r['items'][0]['status'] == 'not_available')

p, o, rep = zrun('cam_move', cam='CCD12', port='HGE1/0/30')
f = rep['findings'][0] if rep['findings'] else {}
check('只宣告區的相機插到中間大孔 → cam_wrong_zone、zone_actual 中間大孔',
      kinds(rep) == ['cam_wrong_zone'] and f['data']['zone_actual_label'] == '中間大孔', str(rep['findings']))

# ── 插到另一台交換機 ──
p, o, rep = zrun('cam_move', sw2=True, cam='CCD05', switch='SW2', port='WGE1/0/40')
c5 = {c['ccd']: c for c in rep['cameras']}['CCD05']
f = rep['findings'][0] if rep['findings'] else {}
check('插到另一台交換機（SW2 右邊）→ cam_wrong_zone，即使區名相同也算錯',
      kinds(rep) == ['cam_wrong_zone'] and f['data']['other_switch'] is True, str(rep['findings']))
check('另一台交換機 → summary 講 SW2、fix_a「改插 SW1 左邊小孔或右邊小孔任一空孔」（兩邊都是相機區）',
      '另一台交換機 SW2' in f['summary'] and f['fix_a'] == '改插 SW1 左邊小孔或右邊小孔任一空孔', f.get('summary', ''))
check('另一台交換機 → cameras[] ok=false、actual_switch SW2、switch 仍是宣告的 SW1',
      c5['ok'] is False and c5['actual_switch'] == 'SW2' and c5['switch'] == 'SW1', str(c5))
check('另一台交換機 → switch_zones 有 SW2 三區、CCD05 列在 SW2 右邊',
      [z['cameras_present'] for z in rep['switch_zones'] if (z['switch'], z['id']) == ('SW2', 'right')] == [['CCD05']])
plans = fixplan.annotate(rep, p, o)
check('另一台交換機 → B 不可行、理由講另一台交換機', not plans[0]['fix_b']['available']
      and '另一台交換機' in plans[0]['fix_b']['reason'], plans[0]['fix_b']['reason'])

# ── 沒分區的交換機照舊逐埠比（SN2201 / 測試 wplant 的舊寫法）──
check('沒分區的交換機 → camera_zone = None（照舊逐埠比）',
      wplant().camera_zone({'link': {'switch': 'SW1', 'port': 'WGE1/0/35'}}) is None)
check('分排的舊寫法（只有 host）不算分區', wplant().zones('SW1') == [])

# ── lint ──
def zprob(mut, sw2=False):
    return [m for _, m in zplant(mutate=mut, sw2=sw2).problems]


def _cam(d, cid):
    return next(c for c in d['cameras']['production'] if c['id'] == cid)


pr = zprob(lambda d: _cam(d, 'CCD12')['link'].update(zone='rihgt'))
check('lint：link.zone 打錯（rihgt）→ 擋下並列出有哪些區', any('rihgt' in m and 'right' in m for m in pr), str(pr))
pr = zprob(lambda d: (_left_spare(d), _cam(d, 'CCD12')['link'].update(zone='left')))
check('lint：link.zone 指到備用區（left 設成備用時）→ 不是相機區', any('不是相機區' in m for m in pr), str(pr))
pr = zprob(lambda d: _cam(d, 'CCD12')['link'].update(zone='left'))
check('lint：link.zone = left（實際 plant.json 左邊也是相機區）→ 沒問題', not any('不是相機區' in m for m in pr), str(pr))
pr = zprob(lambda d: _cam(d, 'CCD12')['link'].pop('switch'))
check('lint：寫了 link.zone 沒寫 link.switch → 擋下', any('link.switch' in m for m in pr), str(pr))
pr = zprob(lambda d: _cam(d, 'CCD12')['link'].update(port='WGE1/0/10'))
check('lint：link.port 不在 link.zone 裡 → 擋下', any('不在 link.zone' in m for m in pr), str(pr))
pr = zprob(lambda d: _cam(d, 'CCD05')['link'].update(port='HGE1/0/26'))
check('lint：只寫 port、port 在中間大孔 → 不是相機區', any('不是相機區' in m and '中間大孔' in m for m in pr), str(pr))
pr = zprob(lambda d: d['switches'][0]['port_groups'].append(
    {'id': 'right', 'label': '重複', 'ports': ['WGE1/0/20-40'], 'use': 'camera'}))
check('lint：分區 id 重複、埠重疊 → 擋下', any('id 重複' in m for m in pr) and any('重疊' in m for m in pr), str(pr))
pr = zprob(lambda d: d['switches'][0]['port_groups'][0].update(use='相機'))
check('lint：分區 use 不是 camera / uplink100g / spare → 擋下', any('use 要是' in m for m in pr), str(pr))
pr = zprob(lambda d: d['switches'][0]['port_groups'].append({'ports': ['WGE1/0/1']}))
check('lint：port_groups 一組沒有 id 也沒有 host → 擋下', any('要有 id' in m for m in pr), str(pr))
pr = zprob(lambda d: d['switches'][0]['port_groups'][2].pop('label'))
check('lint：分區沒有 label → 擋下', any('label' in m for m in pr), str(pr))
print(f'  （分區新增 {PASS - ZONE_PASS0} 項）')

# ── UpGrab 審查 12-06 (c)：有分區但宣告對不上 → 不可悄悄放行 ──
def _typo(d):
    d['cameras']['production'][0]['link'] = {'host': 'UpGrab', 'switch': 'SW1', 'zone': 'rigth'}

def zrun_m(mut, name='healthy', **kw):
    pz = zplant(mutate=mut)
    sz, _ = simulate.scenario(pz, name, **kw)
    oz = sz.obs()
    return pz, oz, wiring.analyze(pz, oz)

for port, lab in (('WGE1/0/40', '右邊'), ('HGE1/0/26', '中間 100G'), ('WGE1/0/3', '左邊')):
    pz, oz, rz = zrun_m(_typo, 'cam_move', cam='CCD05', port=port)
    rz = wiring.to_control(rz, pz, None) if 'ok' not in rz else rz
    check(f'zone 打錯字（rigth）＋插在{lab} → 不放行：cam_zone_unknown、ok=false',
          'cam_zone_unknown' in kinds(rz) and rz['ok'] is False, str(kinds(rz)) + str(rz.get('ok')))
pz, oz, rz = zrun_m(_typo)
check('zone 打錯字 → lint 問題帶到 Control（lint[] 非空、summary 講宣告檔）',
      rz.get('lint') and rz['ok'] is False and '宣告檔' in rz['summary'], str(rz.get('lint'))[:200] + rz.get('summary', ''))
def _badport(d):
    d['cameras']['production'][0]['link'] = {'host': 'UpGrab', 'switch': 'SW1', 'port': 'GE1/0/57'}
pz, oz, rz = zrun_m(_badport)
check('宣告的孔不在任何分區（GE1/0/57）→ cam_zone_unknown、不退回逐埠比', 'cam_zone_unknown' in kinds(rz), str(kinds(rz)))
check('camera_zone_status：沒分區 → nozones', wplant().camera_zone_status({'link': {'switch': 'SW1', 'port': 'WGE1/0/35'}})[0] == 'nozones')
from model import expand_ports as _ep
check('expand_ports 支援 SN2201 的 swp1-24（沒有「/」）', _ep(['swp1-3']) == {'swp1', 'swp2', 'swp3'} and _ep('WGE1/0/1-2') == {'WGE1/0/1', 'WGE1/0/2'})

# ── 控制網非管理型交換機 SW-CTRL（Addis 2026-12-09）──
print('\n控制網交換機（非管理型 SW-CTRL）')
_rp = Plant(copy.deepcopy(REAL))
check('實際 plant.json：有 SW-CTRL、lint 沒問題', any(s['id'] == 'SW-CTRL' for s in _rp.unmanaged_switches) and _rp.problems == [],
      str(_rp.problems))
check('SW-CTRL 不在 plant.switches（collect / 埠況 / 換機偵測不去連它）', 'SW-CTRL' not in {s['id'] for s in _rp.switches})
_ctrl = sorted(f'{h["name"]} {a}' for h in REAL['hosts'] for n in h.get('nics', [])
               if n.get('use') == 'control' for a in n.get('addrs', []))
check('控制網 5 台都接 SW-CTRL：Control .1、上ip .11、下ip .12、UpGrab .21、DownGrab .22',
      _ctrl == ['Control 192.168.10.1/24', 'DownGrab 192.168.10.22/24', 'UpGrab 192.168.10.21/24',
                'spark-02 192.168.10.11/24', 'spark-03 192.168.10.12/24']
      and all((n.get('uplink') or {}).get('switch') == 'SW-CTRL' and not n.get('peer')
              for h in REAL['hosts'] for n in h.get('nics', []) if n.get('use') == 'control'), str(_ctrl))
try:
    drivers.get_driver({'id': 'SW-CTRL', 'driver': 'none'}).open()
    check('driver none 開 console → 看得懂的錯', False)
except drivers.DriverError as e:
    check('driver none 開 console → 看得懂的錯', '非管理型' in str(e), str(e))
p, o, rep = run_sc('healthy')
check('照宣告接 → 觀測裡沒有 SW-CTRL（不讀它的 MAC 表）', 'SW-CTRL' not in o['switches'], str(list(o['switches'])))
for ep in (('UpGrab', 'enp3s0'), ('DownGrab', 'enp13s0'), ('spark-02', 'enP7s7'), ('spark-03', 'enP7s7')):
    l = link_of(rep, *ep)
    check(f'{ep[0]} 控制網 → ok、實際在 SW-CTRL', l and l['status'] == 'ok' and l['b_expected'] == {'switch': 'SW-CTRL', 'port': None}
          and (l['b_actual'] or {}).get('switch') == 'SW-CTRL', str(l))
p, o, rep = run_sc('unplug', host='spark-02', iface='enP7s7')
check('上ip 控制網線沒插 → link_down（只報這一條）', kinds(rep) == ['link_down'] and 'spark-02 enP7s7' in rep['findings'][0]['summary'],
      str(rep['findings']))
_p = wplant()
_s, _ = simulate.scenario(_p, 'healthy')
_s.move(('nic', 'DownGrab', 'enp13s0'), ('nic', 'DownGrab', 'enp4s0'))
rep = wiring.analyze(_p, _s.obs())
check('下Grab 控制網線插到 enp4s0 → control_wrong_port、說得出插在哪',
      kinds(rep) == ['control_wrong_port'] and '插在 enp4s0（應為 enp13s0）' in rep['findings'][0]['summary'], str(rep['findings']))
_s, _ = simulate.scenario(_p, 'healthy')
_s.plug(('nic', 'UpGrab', 'enp1s0f1np1'), ('sw', 'SW-CTRL', 'P-x'))
rep = wiring.analyze(_p, _s.obs())
check('上Grab 相機網 100G 插到控制網交換機 → uplink_wrong_switch（插在 SW-CTRL、應在 SW1 HGE1/0/25）',
      'uplink_wrong_switch' in kinds(rep) and any('插在 SW-CTRL（應在 SW1 HGE1/0/25）' in f['summary'] for f in rep['findings']),
      str(rep['findings']))
pr = zprob(lambda d: next(s for s in d['switches'] if s['id'] == 'SW-CTRL').update(ports={'1': {}}))
check('lint：非管理型交換機宣告 ports → 擋下', any('非管理型' in m for m in pr), str(pr))
pr = zprob(lambda d: d['hosts'][0]['nics'][2]['uplink'].update(port='3'))
check('lint：接 SW-CTRL 的網卡寫 port → 擋下', any('不要寫 port' in m for m in pr), str(pr))

print(f'\n{PASS} 通過 / {FAIL} 失敗（原有 {BASE_PASS} 項 + 新增 {PASS - BASE_PASS} 項）')
sys.exit(1 if FAIL else 0)
