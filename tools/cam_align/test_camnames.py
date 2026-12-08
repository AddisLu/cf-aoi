"""test_camnames.py — 相機名字 M4_6 ↔ Camera 20（camlayout / camnet / 代理 VERIFY 白名單；不需相機）

python3 tools/cam_align/test_camnames.py
"""
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import camlayout  # noqa: E402
import camnet  # noqa: E402

fails = 0


def check(ok, name, detail=''):
    global fails
    print(('  ✓ ' if ok else '  ✗ FAIL ') + name + (f'（{detail}）' if detail and not ok else ''))
    if not ok:
        fails += 1


# ── camlayout：讀 repo 的 shared/camera_layout.json ──
t = camlayout.load()
check(len(t) == 37, '對照表 37 個名字', len(t))
check(camlayout.resolve('M4_6') == (20, 'module'), 'M4_6 → Camera 20', camlayout.resolve('M4_6'))
check(camlayout.resolve('m4_6') == (20, 'module'), '大小寫不拘')
check(camlayout.resolve('C1') == (19, 'module'), 'C1 → Camera 19')
check(camlayout.resolve('CCD07') == (7, 'ccd'), 'CCD07 → 7（ccd）')
check(camlayout.resolve('CCD00')[0] == 0, 'CCD00 不算')
check(camlayout.resolve('raL8192-8gm') == (0, 'factory'), '出廠名 → factory')
check(camlayout.resolve('') == (0, 'factory'), '空白 → factory')
check(camlayout.name_for(20) == 'M4_6', 'Camera 20 寫 M4_6')
check(camlayout.name_for(40) == 'CCD40', '下排 Camera 40 寫 CCD40')
check(camlayout.resolve('M4_6', table={}) == (0, 'factory'), '沒有對照表 → 只認 CCDnn')

# ── camnet.discover：名字換算 ccd / name_kind ──
def fake_disc(ifname, src):
    return {
        '192.168.5.20': {'mac': '00:30:53:00:00:20', 'model': 'raL8192-8gm', 'manufacturer': 'Basler', 'user_id': 'M4_6'},
        '192.168.5.7': {'mac': '00:30:53:00:00:07', 'model': 'raL8192-8gm', 'manufacturer': 'Basler', 'user_id': 'CCD07'},
        '192.168.30.9': {'mac': '00:30:53:00:00:99', 'model': 'raL8192-8gm', 'manufacturer': 'Basler', 'user_id': ''},
    }


res = camnet.discover(rounds=1, _disc=fake_disc, _ifaces=lambda: {'enp1s0f1np1': [('192.168.5.200', 24)]},
                      _probe_fn=lambda i: None)
by = {d['mac']: d for d in res['devices']}
check(by['00:30:53:00:00:20']['ccd'] == 20 and by['00:30:53:00:00:20']['name_kind'] == 'module', 'discover：M4_6 → ccd 20 / module')
check(by['00:30:53:00:00:07']['name_kind'] == 'ccd', 'discover：CCD07 → ccd')
check(by['00:30:53:00:00:99']['ccd'] == 0 and by['00:30:53:00:00:99']['name_kind'] == 'factory', 'discover：空白 → 新相機')

# ── camnet.provision_one：寫 M 名稱 ──
class FakeG:
    def __init__(self, *a):
        class S:
            def close(self):
                pass
        self.s = S()


calls = []


def fake_prov(g, dev, name, ip):
    calls.append((dev['mac'], name, ip))
    return True, ['ok']


ifs = lambda: {'enp1s0f1np1': [('192.168.5.200', 24)]}
r = camnet.provision_one('00:30:53:00:00:99', 'M4_5', '', _ifaces=ifs, _gvcp=FakeG, _prov=fake_prov)
check(r['ok'] and r['cam'] == 21 and r['ip'] == '192.168.5.21', 'provision：新相機寫 M4_5 → Camera 21、IP .5.21', r)
check(calls and calls[-1][1] == 'M4_5', '寫進相機的名字是 M4_5')
r = camnet.provision_one('00:30:53:00:00:99', 'CCD20', '', _ifaces=ifs, _gvcp=FakeG, _prov=fake_prov)
check(not r['ok'] and 'Camera 20' in r['log'][0], '同一個 Camera 20 已有 M4_6 → 擋（不能再叫 CCD20）', r)
r = camnet.provision_one('00:30:53:00:00:99', 'XYZ', '', _ifaces=ifs, _gvcp=FakeG, _prov=fake_prov)
check(not r['ok'], '不認得的名字 → 擋')

# ── 代理 VERIFY：expected 收名字、白名單看名稱對照 ──
sys.path.insert(0, os.path.join(HERE, '..', 'node_agent'))
os.environ.setdefault('CFAOI_AGENT_ROLE', 'grab')
if sys.platform == 'win32':                      # 代理只跑 Linux；Windows 上測純函式時補空模組
    import types
    for _m in ('resource', 'fcntl', 'pwd', 'grp'):
        sys.modules.setdefault(_m, types.ModuleType(_m))
import cfaoi_agent as ag  # noqa: E402

exp = ag._parse_expected(['M4_6', 'CCD07', '38-39', {'name': 'C1'}])
check(sorted(exp) == [7, 19, 20, 38, 39], 'expected：M4_6 / CCD07 / 範圍 / {name:C1}', sorted(exp))
wl = ag._wl_entries([{'user_id': 'M4_6', 'cam_id': 20}, {'mac': '00:30:53:00:00:99', 'cam_id': 21}])
check(ag._wl_lookup(wl, {'user_id': 'M4_6', 'name_kind': 'module', 'mac': 'aa'}) == 20, '白名單：名稱對照 M4_6 → 20')
check(ag._wl_lookup(wl, {'user_id': 'CCD07', 'name_kind': 'ccd', 'ccd': 7, 'mac': 'bb'}) == 7, '白名單：名字 CCDnn 直接取號')
check(ag._wl_lookup(wl, {'user_id': '', 'name_kind': 'factory', 'mac': '00:30:53:00:00:99'}) == 21, '白名單：MAC 綁定')
check(ag._wl_lookup(wl, {'user_id': 'M5_1', 'name_kind': 'module', 'mac': 'cc'}) is None, '白名單：沒對照 → None')
try:
    ag._plant_args({'action': 'apply', 'fix': 'new_camera', 'ccd': 'M4_6', 'confirm': True, 'allow_production': True})
    a, _ = ag._plant_args({'action': 'apply', 'fix': 'new_camera', 'ccd': 'M4_6', 'confirm': True, 'allow_production': True})
    check('--allow-production' in a and 'M4_6' in a, 'PLANT apply：接受 M 名稱、帶 --allow-production', a)
    a, _ = ag._plant_args({'action': 'apply', 'fix': 'new_camera', 'confirm': True})
    check('--allow-production' not in a, 'PLANT apply：沒要求就不帶 --allow-production')
except ValueError as e:
    check(False, 'PLANT 參數', str(e))

print('全部通過' if fails == 0 else f'{fails} 項失敗')
sys.exit(1 if fails else 0)
