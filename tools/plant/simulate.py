"""simulate.py — 由 plant.json 造出「假現場觀測」，再套上接錯線 / 換硬體的情境。

給兩個用途：
  1. 離線測試（test_offline.py）：假 MAC 表、假網卡、假鄰居表，不碰任何硬體
  2. 實機模擬前的預演：python3 tools/plant/simulate.py rdma_swap > /tmp/obs.json
     python3 tools/plant/plantctl.py check --layer wiring --obs /tmp/obs.json
     先看「系統應該怎麼判斷」，實機做出來的結果拿來對照

模型：一條線 = 兩個端點。端點是 ('nic', 主機, 網卡) / ('sw', 交換機, 埠) / ('cam', 相機 id)。
健康狀態的線由宣告檔推出來（peer、uplink、camera.link），情境就是對線做修改。
"""
import hashlib
import json
import sys

from model import expand_ports, norm_mac, port_key
from wiring import far_end

SPARE_IFACES = {'grab': ['enp4s0', 'enp5s0']}     # Grab 板載未用的網口（插錯控制網線最常見的落點）


def fake_mac(*parts, prefix='02'):
    h = hashlib.md5('/'.join(parts).encode()).hexdigest()
    return norm_mac(prefix + h[:10])


class Sim:
    def __init__(self, plant):
        self.plant = plant
        self.cables = []                 # [(端點, 端點)]
        self.nic_mac = {}                # (h, i) → mac
        self.addrs = {}                  # (h, i) → [cidr]，可被情境覆蓋（模擬改過設定）
        self.cam = {}                    # id → {mac, serial, model, kind, ip}
        self.sw_serial = {}
        self.extra_ifaces = {}           # host → [iface]（宣告外的實體網口）
        self.no_neigh = set()            # 拿不到鄰居表的主機（只有代理、沒有 ssh）
        self.unreachable = set()
        self.dead_switch = set()
        self._build()

    # ── 健康狀態 ──
    def _build(self):
        p = self.plant
        seen = set()
        for h in p.hosts:
            for n in h.get('nics', []):          # 不蒐集的主機（Control）也要有 MAC，別人的鄰居表才看得到它
                ep = (h['name'], n['iface'])
                self.nic_mac[ep] = norm_mac(n['mac']) if n.get('mac') else fake_mac(*ep)
                self.addrs[ep] = list(n.get('addrs', []))
            if h.get('collect') is False:
                continue
            for i in SPARE_IFACES.get(h.get('role', 'grab'), []):
                if not p.nic(h['name'], i):
                    self.extra_ifaces.setdefault(h['name'], []).append(i)
                    self.nic_mac[(h['name'], i)] = fake_mac(h['name'], i)
                    self.addrs[(h['name'], i)] = []
            if not h.get('ssh') and h.get('role') != 'grab':
                self.no_neigh.add(h['name'])
        for h in p.hosts:
            for n in h.get('nics', []):
                fe = far_end(n)
                a = ('nic', h['name'], n['iface'])
                if fe is None:
                    continue
                if fe[0] == 'nic':
                    b = ('nic', fe[1], fe[2] or self._first_iface(fe[1]))
                else:
                    # 沒寫埠（非管理型交換機 SW-CTRL）→ 每條線各給一個假埠，別擠在同一孔
                    b = ('sw', fe[1], fe[2] or f'P-{h["name"]}-{n["iface"]}')
                key = frozenset([a, b])
                if key not in seen:
                    seen.add(key)
                    self.cables.append((a, b))
        cams = p.cameras if p.profiles else []
        # 只宣告區（link.zone）、沒寫孔的相機 → 依序插那一區還沒人用的孔（跟現場一樣：哪一孔都可以）
        used = {((c.get('link') or {}).get('switch'), (c.get('link') or {}).get('port')) for c in cams}
        zone_port = {}
        for c in cams:
            link = c.get('link') or {}
            if link.get('switch') and link.get('zone') and not link.get('port'):
                z = p.zone(link['switch'], link['zone']) or {}
                free = [x for x in sorted(expand_ports(z.get('ports', [])), key=port_key)
                        if (link['switch'], x) not in used]
                if free:
                    zone_port[c['id']] = free[0]
                    used.add((link['switch'], free[0]))
        for c in cams:
            mac = norm_mac(c['mac']) if c.get('mac') else fake_mac('cam', c['id'], prefix='00')
            self.cam[c['id']] = {'mac': mac, 'serial': c.get('serial') or f'SN{c["id"]}',
                                 'model': 'L803K iPORT' if c.get('kind') == 'iport' else 'raL8192-12gm',
                                 'kind': c.get('kind'), 'ip': p.camera_target_ip(c) or ''}
            link = c.get('link') or {}
            if link.get('switch'):
                self.cables.append((('cam', c['id']), ('sw', link['switch'], link.get('port') or zone_port.get(c['id'])
                                                                   or f'GE-{c["id"]}')))
            elif link.get('iface'):
                self.cables.append((('cam', c['id']), ('nic', link['host'], link['iface'])))
        for s in p.switches:
            self.sw_serial[s['id']] = s.get('serial') or f'SER-{s["id"]}'

    def _first_iface(self, host):
        h = self.plant.host(host) or {}
        return (h.get('nics') or [{'iface': 'lan'}])[0]['iface']

    # ── 改線 ──
    def _find(self, ep):
        for i, (a, b) in enumerate(self.cables):
            if a == ep:
                return i, b
            if b == ep:
                return i, a
        return None, None

    def other_end(self, ep):
        return self._find(ep)[1]

    def unplug(self, ep):
        i, _ = self._find(ep)
        if i is not None:
            self.cables.pop(i)

    def plug(self, a, b):
        self.unplug(a)
        self.unplug(b)
        self.cables.append((a, b))

    def swap_ends(self, ep1, ep2):
        """把插在 ep1 和 ep2 的兩條線互換（拔起來插到對方的孔）。"""
        o1, o2 = self.other_end(ep1), self.other_end(ep2)
        self.unplug(ep1)
        self.unplug(ep2)
        if o2 is not None:
            self.cables.append((ep1, o2))
        if o1 is not None:
            self.cables.append((ep2, o1))

    def move(self, ep_from, ep_to):
        """把插在 ep_from 的線拔起來改插 ep_to。"""
        o = self.other_end(ep_from)
        self.unplug(ep_from)
        if o is not None:
            self.unplug(ep_to)
            self.cables.append((o, ep_to))

    # ── 產生觀測 ──
    def obs(self):
        p = self.plant
        conn = {}
        for a, b in self.cables:
            conn.setdefault(a, []).append(b)
            conn.setdefault(b, []).append(a)
        # 交換機：埠上是誰的 MAC（相機 / 主機網卡）
        sw_macs = {}
        for ep, others in conn.items():
            if ep[0] != 'sw':
                continue
            for o in others:
                m = self._mac(o)
                if m:
                    sw_macs.setdefault(ep[1], {})[m] = ep[2]
        out = {'hosts': {}, 'switches': {}, 'cameras': [], 'collected_from': 'simulate'}
        for h in p.hosts:
            if h.get('collect') is False:
                continue
            name = h['name']
            if name in self.unreachable:
                out['hosts'][name] = {'reachable': False, 'error': '模擬：連不到', 'ifaces': {}, 'neigh': []}
                continue
            ifaces, neigh = {}, []
            names = [n['iface'] for n in h.get('nics', [])] + self.extra_ifaces.get(name, [])
            for i in names:
                ep = ('nic', name, i)
                if (name, i) not in self.nic_mac:
                    continue                            # 這張卡被拔掉了（換卡模擬）
                n = p.nic(name, i) or {}
                ifaces[i] = {'mac': self.nic_mac[(name, i)], 'carrier': ep in conn,
                             'up': True, 'addrs': list(self.addrs.get((name, i), [])), 'mtu': n.get('mtu', 1500)}
                if name in self.no_neigh:
                    continue
                for o in conn.get(ep, []):
                    for peer in self._behind(o, conn, ep):
                        neigh.append({'iface': i, 'ip': self._ip(peer), 'mac': self._mac(peer), 'state': 'REACHABLE'})
            out['hosts'][name] = {'reachable': True, 'source': 'sim', 'error': '', 'ifaces': ifaces, 'neigh': neigh}
            # 相機探索（Grab 才掃）：從哪張網卡看得到哪台相機
            if h.get('role', 'grab') == 'grab':
                for i in names:
                    ep = ('nic', name, i)
                    for o in conn.get(ep, []):
                        for peer in self._behind(o, conn, ep):
                            if peer[0] == 'cam':
                                c = self.cam[peer[1]]
                                cid = c.get('user_id', peer[1])
                                out['cameras'].append({'id': cid, 'mac': c['mac'], 'ip': c['ip'],
                                                       'model': c['model'], 'serial': c['serial'],
                                                       'kind': c['kind'], 'host': name, 'iface': i})
        # 同一台相機從兩台 Grab 都看得到（共用交換機）→ 每台 Grab 各列一筆，跟現場一樣
        for s in p.switches:
            sid = s['id']
            if sid in self.dead_switch:
                out['switches'][sid] = {'reachable': False, 'error': '模擬：console 不通', 'macs': {}, 'ports': {}}
                continue
            out['switches'][sid] = {'reachable': True, 'name': sid, 'serial': self.sw_serial.get(sid, ''),
                                    'macs': sw_macs.get(sid, {}), 'ports': {}}
        return out

    def _mac(self, ep):
        if ep[0] == 'nic':
            return self.nic_mac.get((ep[1], ep[2]))
        if ep[0] == 'cam':
            return self.cam[ep[1]]['mac']
        return None

    def _ip(self, ep):
        if ep[0] == 'cam':
            return self.cam[ep[1]]['ip']
        a = self.addrs.get((ep[1], ep[2])) or (self.plant.nic(ep[1], ep[2]) or {}).get('addrs') or ['']
        return a[0].split('/')[0]

    def _behind(self, o, conn, me):
        """線另一頭是交換機 → 回同一台交換機上其他所有端點；否則就是那一頭本身。"""
        if o[0] != 'sw':
            return [o]
        out = []
        for ep, others in conn.items():
            if ep[0] == 'sw' and ep[1] == o[1]:
                out += [x for x in others if x != me]
        return out


# ── 情境（下週模擬的那幾種）─────────────────────────────────────────────
def scenario(plant, name, **kw):
    """回 (sim, 說明)。"""
    s = Sim(plant)
    if name == 'healthy':
        return s, '全部照宣告接'
    if name == 'rdma_swap':
        s.swap_ends(('nic', 'UpGrab', 'enp1s0f0np0'), ('nic', 'DownGrab', 'enp1s0f0np0'))
        return s, '兩台 Grab 的 100G（往 Spark）在 Grab 端對調'
    if name == 'grab_ports_swap':
        h = kw.get('host', 'UpGrab')
        s.swap_ends(('nic', h, 'enp1s0f0np0'), ('nic', h, 'enp1s0f1np1'))
        return s, f'{h} 的 RDMA 口和相機口插反'
    if name == 'control_wrong_port':
        h = kw.get('host', 'UpGrab')
        s.move(('nic', h, 'enp3s0'), ('nic', h, kw.get('to', 'enp4s0')))
        return s, f'{h} 控制網線插到 {kw.get("to", "enp4s0")}'
    if name == 'spark_cross':
        s.swap_ends(('nic', 'spark-03', 'enp1s0f1np1'), ('nic', 'spark-03', 'enP2p1s0f1np1'))
        return s, 'Spark↔Spark 兩條直連線在 spark-03 端對調'
    if name == 'cam_move':
        cid, port = kw['cam'], kw['port']
        sw = kw.get('switch', 'SW1')
        s.move(('cam', cid), ('sw', sw, port))
        s.unplug(('cam', cid))
        s.plug(('cam', cid), ('sw', sw, port))
        return s, f'{cid} 改插 {sw} {port}'
    if name == 'cam_swap':
        a, b = kw['cams']
        pa, pb = s.other_end(('cam', a)), s.other_end(('cam', b))
        s.plug(('cam', a), pb)
        s.plug(('cam', b), pa)
        return s, f'{a} 與 {b} 互換埠'
    if name == 'cam_nic_move':
        cid, host, iface = kw['cam'], kw['host'], kw['iface']
        s.unplug(('cam', cid))
        s.plug(('cam', cid), ('nic', host, iface))
        return s, f'{cid} 改插 {host} {iface}'
    if name == 'unplug':
        s.unplug(('nic', kw['host'], kw['iface']))
        return s, f'{kw["host"]} {kw["iface"]} 拔線'
    if name == 'cam_unplug':
        s.unplug(('cam', kw['cam']))
        return s, f'{kw["cam"]} 拔線'
    if name == 'new_camera':
        cid = kw['cam']
        c = s.cam[cid]
        c.update(mac=fake_mac('newcam', cid, prefix='00'), serial=f'NEW{cid}', ip='192.168.0.20' if c['kind'] == 'basler'
                 else '169.254.7.7', user_id='')
        return s, f'{cid} 換新相機（出廠設定：沒有名稱、出廠 IP）'
    if name == 'new_nic':
        h, i = kw['host'], kw['iface']
        new_i = kw.get('new_iface', i)
        o = s.other_end(('nic', h, i))
        s.unplug(('nic', h, i))
        old_addrs = s.addrs.pop((h, i), [])
        s.nic_mac.pop((h, i), None)
        s.nic_mac[(h, new_i)] = fake_mac('newnic', h, new_i)
        s.addrs[(h, new_i)] = kw.get('addrs', [])          # 新卡沒有設定
        if new_i != i:
            s.extra_ifaces.setdefault(h, []).append(new_i)
        if o is not None:
            s.plug(('nic', h, new_i), o)
        _ = old_addrs
        return s, f'{h} 換網卡 {i} → {new_i}'
    if name == 'new_switch':
        s.sw_serial[kw.get('switch', 'SW1')] = 'NEWSERIAL0001'
        return s, '換一台新交換機（序號不同）'
    raise ValueError(f'不認得的情境：{name}')


def main(argv=None):
    import argparse
    from pathlib import Path
    from model import Plant
    ap = argparse.ArgumentParser(description='造假現場觀測（給 plantctl --obs 用）')
    ap.add_argument('scenario')
    ap.add_argument('--file', default=str(Path(__file__).resolve().parent / 'plant.json'))
    ap.add_argument('--profile')
    ap.add_argument('--kw', default='{}', help='情境參數 JSON，例 {"cam":"CCD12","port":"WGE1/0/33"}')
    a = ap.parse_args(argv)
    plant = Plant.load(a.file, profile=a.profile)
    s, desc = scenario(plant, a.scenario, **json.loads(a.kw))
    o = s.obs()
    o['_scenario'] = desc
    print(json.dumps(o, ensure_ascii=False, indent=1))
    return 0


if __name__ == '__main__':
    sys.exit(main())


