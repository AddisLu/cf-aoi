"""camnet.py — 相機網路盤點與設定（Control「裝機設定 ① 相機 IP 與綁定」的後端；2026-12-05）

由節點代理（tools/node_agent/cfaoi_agent.py 的 CAMNET 命令）在每台 Grab 主機上呼叫：
  discover()             對本機每張網卡（含同一張卡上的每個 IP）送 GVCP 廣播 → 列出所有 GigE Vision 裝置。
                         不靠 pylon / eBUS SDK，raL8192（Basler）與 iPORT（L803K）一次都掃得到；
                         相機插在交換機（HPE 5945 / SN2201）或直接插在 Grab 網卡上都一樣，
                         只要這台主機有一張網卡在那個 L2 網段。
  provision(mac, ccd, ip) 名稱 CCDnn + persistent IP（規則與 provision.py / cam_align 相同，撞名撞 IP 拒絕）。

只用標準函式庫（產線機無網路）。與 cam_align.py 的 do_discover/api_provision 同邏輯，但不帶取像
狀態（cam_align 是調機站的網頁工具；這裡給代理用，無全域相機物件）。
"""
import ipaddress
import os
import subprocess
import sys
import threading

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import camlayout  # noqa: E402
import provision  # noqa: E402
from gvcp_discover import discover as gvcp_discover  # noqa: E402
from gvcp_setip import REG_CCP, Gvcp  # noqa: E402

_LOCK = threading.Lock()
_INVENTORY = {}          # mac → 最近一次掃描結果（provision 要用：哪張網卡、目前 IP）


def iface_addrs():
    """{網卡: [(ip, prefix), ...]}；略過 lo / tailscale / docker / virbr。"""
    out = subprocess.run(['ip', '-o', '-4', 'addr'], capture_output=True, text=True).stdout
    res = {}
    for line in out.splitlines():
        f = line.split()
        if len(f) < 4:
            continue
        name, cidr = f[1], f[3]
        if name == 'lo' or name.startswith(('tailscale', 'docker', 'virbr', 'br-', 'veth')):
            continue
        ip, pfx = cidr.split('/')
        res.setdefault(name, []).append((ip, int(pfx)))
    return res


def pick_src(addrs, devip):
    """本機在相機所在網段的位址；沒有 → None（相機在別的網段，單播連不到，只能 ForceIP）。"""
    try:
        d = ipaddress.ip_address(devip)
    except ValueError:
        return None
    for ip, pfx in addrs:
        if d in ipaddress.ip_network(f'{ip}/{pfx}', strict=False):
            return ip
    return None


def _read_name(iface, src, ip):
    """名稱以暫存器 0x00E8 為準（iPORT 韌體的廣播回應每 4 bytes 反序，見 gvcp_discover.true_user_id）。"""
    try:
        g = Gvcp(iface, src)
        try:
            vals = g.read_reg(ip, *[0x00E8 + 4 * i for i in range(4)])
        finally:
            g.s.close()
        return provision.unpack_name(vals) if vals else None
    except Exception:
        return None


def _read_busy(iface, src, ip):
    """CCP ≠ 0 → 有程式（產線 Grab / pylon Viewer / eBUS Player）正握著控制權。讀不到 → None。"""
    try:
        g = Gvcp(iface, src)
        try:
            r = g.read_reg(ip, REG_CCP)
        finally:
            g.s.close()
        return None if r is None else bool(r[0])
    except Exception:
        return None


def _probe(info):
    if not info['reachable']:
        info['busy'] = None
        return
    name = _read_name(info['iface'], info['srcip'], info['ip'])
    if name and name != info.get('user_id'):
        info['user_id_broadcast'] = info.get('user_id', '')
        info['user_id'] = name
    info['busy'] = _read_busy(info['iface'], info['srcip'], info['ip'])


def discover(rounds=2, _disc=gvcp_discover, _ifaces=iface_addrs, _probe_fn=_probe):
    """回傳 {'ifaces': [...], 'devices': [...]}；devices 依 MAC 合併（同一台從兩張卡都看得到 → 一筆）。"""
    ifmap = _ifaces()
    found = {}
    for _ in range(rounds):
        for ifname, addrs in ifmap.items():
            for src, _pfx in addrs:          # 同一張卡的每個 IP 都要掃：廣播來源位址決定 ACK 回不回得來
                try:
                    res = _disc(ifname, src)
                except Exception:
                    continue
                for ip, d in res.items():
                    mac = (d.get('mac') or '').lower()
                    if not mac or mac in found:
                        continue
                    s = pick_src(addrs, ip)
                    found[mac] = dict(
                        mac=mac, ip=ip, subnet=d.get('subnet', ''), gateway=d.get('gateway', ''),
                        model=(d.get('model') or '').strip() or '未知型號',
                        manufacturer=d.get('manufacturer', ''), serial=d.get('serial', ''),
                        version=d.get('version', ''), user_id=d.get('user_id', ''),
                        kind=provision.camera_kind(d.get('model', ''), d.get('manufacturer', '')),
                        iface=ifname, srcip=s or src, reachable=s is not None)
    threads = [threading.Thread(target=_probe_fn, args=(i,)) for i in found.values()]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=3)
    for i in found.values():
        i.setdefault('busy', None)
        # 已命名 → 綁定的 Camera 編號：CCDnn 直接取號；M 名稱（M4_6）查 shared/camera_layout.json；
        # 其他（出廠名 / 空白）= 新相機（name_kind='factory'，Control 會問「裝在哪」）
        i['ccd'], i['name_kind'] = camlayout.resolve(i.get('user_id', ''))
    with _LOCK:
        _INVENTORY.clear()
        _INVENTORY.update({k: dict(v) for k, v in found.items()})
    ifaces = [{'name': n, 'addrs': [f'{ip}/{p}' for ip, p in a]} for n, a in sorted(ifmap.items())]
    devs = sorted(found.values(), key=lambda d: (d['ccd'] or 999, d['ip']))
    return {'ifaces': ifaces, 'devices': devs}


def provision_one(mac, ccd, ip='', _ifaces=iface_addrs, _gvcp=Gvcp, _prov=provision.provision):
    """把 mac 那台設成名稱 ccd（CCDnn）+ persistent IP。ip 空 → 依型號規則（raL8192 .5.nn / iPORT .4.nn）。
    回 {'ok', 'log', 'ccd', 'ip'}；先擋撞名撞 IP、主機沒有目標網段、相機被佔用。"""
    mac = (mac or '').lower()
    with _LOCK:
        dev = dict(_INVENTORY.get(mac) or {})
        others = [dict(v) for v in _INVENTORY.values()]
    if not dev:
        return {'ok': False, 'log': ['找不到這台（先重新掃描）']}
    ccd = (ccd or '').strip().upper()
    ip = (ip or '').strip()
    # 名字可以是 CCDnn，或對照表內的 M 名稱（上排 M4_6 = Camera 20；2026-12-08 起新裝 / 換相機寫 M 名稱）
    n, nkind = camlayout.resolve(ccd)
    if not n:
        return {'ok': False, 'log': [f'名稱須為 CCDnn（例 CCD05、CCD38）或對照表裡的名字（例 M4_6），收到「{ccd}」']}
    # 同一個 Camera 編號不能有兩個名字（例：舊相機叫 CCD20、新相機要叫 M4_6）
    for o in others:
        if o.get('mac', '').lower() != mac and o.get('ccd') == n:
            who = f"{o.get('model', '?')} {o.get('serial', '')}（{o.get('ip', '?')}，名字 {o.get('user_id', '')}）"
            return {'ok': False, 'log': [f'✗ Camera {n} 已被 {who} 使用 → 先把那台改名或拔掉']}
    if not ip:
        try:
            ip = provision.default_ip(dev.get('kind', ''), n)
        except ValueError as e:
            return {'ok': False, 'log': [f'{e}（或直接指定 IP）']}
    if not provision.valid_ip(ip):
        return {'ok': False, 'log': [f'IP 不合法：{ip}']}
    err = provision.check_conflicts(others, mac, ccd, ip)
    if err:
        return {'ok': False, 'log': ['✗ ' + err]}
    addrs = _ifaces().get(dev['iface'], [])
    src = pick_src(addrs, ip)
    if not src:
        have = ', '.join(f'{a}/{p}' for a, p in addrs) or '無'
        return {'ok': False, 'log': [f'✗ 這台 Grab 的網卡 {dev["iface"]}（{have}）沒有 {ip} 所在網段的位址，'
                                     '改完會連不到。上排相機網卡要有 192.168.5.x/24，下排要有 192.168.4.x/24']}
    if dev.get('busy'):
        return {'ok': False, 'log': ['✗ 這台正被其他程式控制（產線 Grab 取像中？）→ 先到「系統狀態」停該台 Grab 再設定']}
    g = _gvcp(dev['iface'], src)
    try:
        ok, log = _prov(g, dev, ccd, ip)
    finally:
        try:
            g.s.close()
        except Exception:
            pass
    if ok:
        with _LOCK:
            d = _INVENTORY.get(mac)
            if d is not None:
                d.update(ip=ip, user_id=ccd, ccd=n, name_kind=nkind, srcip=src, reachable=True)
    return {'ok': ok, 'log': log, 'ccd': ccd, 'cam': n, 'ip': ip}
