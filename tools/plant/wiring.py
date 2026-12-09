"""wiring.py — 接線對帳：plant.json 宣告「誰接誰、哪個埠」vs 現場「實際誰接誰」。

人員只負責接線、看 Power 燈；這支判斷線插在哪、插錯成什麼情境，結論用一句話講清楚。

兩段，分開是為了離線測試：
  collect(plant)          → 觀測（observation）：交換機 MAC 表、各主機網卡 link / MAC、鄰居（ip neigh）、相機
  analyze(plant, obs)     → 報告（格式見 README「接線對帳 JSON」；頂層欄位對齊 Control 的 WiringReport.cs）

analyze 是純函式，只吃 dict，不碰任何硬體。觀測也可以存檔（--save-obs）再餵回（--obs），
下週實機模擬時可以把現場觀測帶回來重放。

對端怎麼認：
  - 交換機：MAC 表（哪個 MAC 在哪個埠）
  - 直連線（Grab↔Spark、Spark↔Spark、控制網）：對可能的對端位址 arping + 對 ff02::1 ping6，
    再讀 ip neigh —— 鄰居的 MAC 屬於哪台主機哪張網卡，就是對端。arping 不受網段限制
    （線對調時兩端位址不在同一網段也認得出來）。MAC 認不出來時，退而用「鄰居位址 = 宣告檔裡誰的位址」。
  - 相機：GVCP 探索（名稱 / MAC / 從哪張網卡看到）+ 交換機 MAC 表（在哪個埠）

只用標準庫。
"""
import ipaddress
import json
import socket

from model import expand_ports, norm_mac, port_key

# ── 情境代碼（findings[].kind）────────────────────────────────────────────
KINDS = {
    'link_down': '線沒插 / link down',
    'host_unreachable': '主機連不到',
    'cam_missing': '相機不見',
    'cam_port_moved': '相機換到同排別的埠',
    'cam_nic_moved': '相機換到同台主機別的網口',
    'cam_wrong_row': '相機插到另一排',
    'cam_wrong_zone': '相機插到錯的區',
    'cam_zone_unknown': '相機的宣告分區對不上',
    'rdma_swapped': 'Grab↔Spark 100G 對調',
    'grab_ports_swapped': 'Grab 相機口與 RDMA 口插反',
    'control_wrong_port': '控制網線插錯口',
    'spark_link_swapped': 'Spark↔Spark 直連接錯',
    'nic_swapped': '同一台主機兩條線對調',
    'p2p_wrong_port': '直連線插到對端別的口',
    'uplink_port_moved': '主機上行換到交換機別的埠',
    'uplink_wrong_switch': '主機上行插到別台交換機',
}

BAD_NEIGH = {'FAILED', 'INCOMPLETE', 'NOARP'}
VIRTUAL_PREFIX = ('lo', 'docker', 'virbr', 'veth', 'tailscale', 'br-', 'vnet', 'tun', 'tap', 'wg')


# ══════════════════════════════════════════════════════════════════════════
# 宣告端
# ══════════════════════════════════════════════════════════════════════════
def peer_of(nic):
    """nic 的直連對端 → {'host', 'iface'|None} 或 None。相容舊寫法 "peer": "spark-02"。"""
    p = nic.get('peer')
    if isinstance(p, str) and p:
        return {'host': p, 'iface': None}
    if isinstance(p, dict) and p.get('host'):
        return {'host': p['host'], 'iface': p.get('iface')}
    return None


def far_end(nic):
    """宣告的「這張網卡的線另一頭」：('nic', host, iface|None) / ('switch', sw, port|None) / None。"""
    p = peer_of(nic)
    if p:
        return ('nic', p['host'], p['iface'])
    up = nic.get('uplink')
    if up and up.get('switch'):
        return ('switch', up['switch'], up.get('port'))
    return None


def p2p_links(plant):
    """宣告的直連線（去重）：[{'a': (h, i), 'b': (h, i|None), 'use': ...}]。"""
    out, seen = [], set()
    for h in plant.hosts:
        for n in h.get('nics', []):
            p = peer_of(n)
            if not p:
                continue
            a, b = (h['name'], n['iface']), (p['host'], p['iface'])
            key = frozenset([a, b])
            if key in seen:
                continue
            seen.add(key)
            out.append({'a': a, 'b': b, 'use': n.get('use')})
    return out


def port_row_host(plant, sw_id, port):
    """交換機埠屬於哪一排（= 哪台 Grab）。switch.port_groups 有 host 的組優先，再看 switch.row_host；不知道 → None。"""
    sw = plant.switch(sw_id) or {}
    for g in sw.get('port_groups') or []:
        if g.get('host') and port in _expand_ports(g.get('ports', [])):
            return g['host']
    return sw.get('row_host')


_expand_ports = expand_ports


def zone_short(z):
    """分區的短稱（「右邊」）；沒寫 short 用 label。"""
    return (z or {}).get('short') or (z or {}).get('label') or (z or {}).get('id') or ''


def short_port(port, against):
    """宣告的 'WGE1/0/35' 和實際的 'WGE1/0/33' 同前綴 → 回 '/35'（一句話結論裡比較好讀）。"""
    a, _, b = (port or '').rpartition('/')
    c, _, _ = (against or '').rpartition('/')
    return f'/{b}' if a and a == c else port


# ══════════════════════════════════════════════════════════════════════════
# 觀測端（collect）—— 接硬體，離線測試不跑這段
# ══════════════════════════════════════════════════════════════════════════
def parse_ip_addr(text):
    """`ip -j addr show` → {iface: {mac, carrier, up, addrs, mtu}}。"""
    links = json.loads(text)
    st = {}
    for l in links:
        name = l.get('ifname')
        if not name or name == 'lo':
            continue
        st[name] = {
            'mac': norm_mac(l.get('address') or ''),
            'carrier': l.get('operstate') == 'UP',
            'up': 'UP' in (l.get('flags') or []),
            'addrs': [f"{a['local']}/{a['prefixlen']}" for a in l.get('addr_info', []) if a.get('family') == 'inet'],
            'mtu': l.get('mtu'),
        }
    return st


def parse_neigh(text):
    """`ip -j neigh show` → [{iface, ip, mac, state}]（沒有 lladdr 的略過）。"""
    out = []
    for e in json.loads(text or '[]'):
        mac = e.get('lladdr')
        if not mac:
            continue
        state = e.get('state') or []
        if isinstance(state, str):
            state = [state]
        out.append({'iface': e.get('dev', ''), 'ip': e.get('dst', ''), 'mac': norm_mac(mac),
                    'state': state[0] if state else ''})
    return out


def probe_targets(plant, host_name):
    """這台主機要 arping 的位址：其他主機所有「直連 / 控制網」網卡的位址（不受網段限制）。"""
    ips = []
    for h in plant.hosts:
        if h.get('name') == host_name:
            continue
        for n in h.get('nics', []):
            if peer_of(n) or n.get('use') in ('rdma', 'control', 'p2p'):
                for a in n.get('addrs', []):
                    ip = a.split('/')[0]
                    if not ipaddress.ip_address(ip).is_link_local and ip not in ips:
                        ips.append(ip)
    return ips[:24]


PROBE_MARK = '@@CFAOI_NEIGH@@'


def probe_script(targets):
    """一次往返：讀網卡 → 對每張有 link 的實體網卡 arping 可能的對端 + ping6 ff02::1 → 讀鄰居。
    全部唯讀（arping/ping 只送查詢封包），不用 sudo（arping 用 file capability）。"""
    skip = '|'.join(f'{p}*' for p in VIRTUAL_PREFIX)
    ip_list = ' '.join(targets)
    return (
        'ip -j addr show; echo; echo ' + PROBE_MARK + '; '
        'for d in /sys/class/net/*; do n=${d##*/}; case $n in ' + skip + ') continue;; esac; '
        '[ "$(cat $d/carrier 2>/dev/null)" = 1 ] || continue; '
        'for ip in ' + ip_list + '; do (arping -q -c 1 -w 1 -I $n $ip >/dev/null 2>&1 &); done; '
        '(ping -6 -q -c 2 -w 2 ff02::1%$n >/dev/null 2>&1 &); done; sleep 2.5; '
        'ip -j neigh show'
    )


def parse_probe(out):
    a, _, b = out.partition(PROBE_MARK)
    return parse_ip_addr(a.strip()), parse_neigh(b.strip() or '[]')


def line_json_call(hostport, cmd, params=None, timeout=30.0):
    """TCP 一行一個 JSON（節點代理 8300 / Grab 8100 同一種協定）。回整個回應；ERR → RuntimeError。"""
    host, _, port = hostport.rpartition(':')
    req = json.dumps({'cmd': cmd, 'seq': 1, 'params': params or {}}, ensure_ascii=False) + '\n'
    with socket.create_connection((host, int(port)), timeout=timeout) as s:
        s.sendall(req.encode())
        buf = b''
        while not buf.endswith(b'\n'):
            b = s.recv(65536)
            if not b:
                break
            buf += b
    r = json.loads(buf.decode('utf-8', 'replace') or '{}')
    if r.get('status') != 'OK':
        raise RuntimeError(r.get('error') or f'{cmd} 失敗')
    return r


def agent_call(hostport, cmd, params=None, timeout=30.0):
    """節點代理（cfaoi_agent）。回 data。"""
    return line_json_call(hostport, cmd, params, timeout).get('data') or {}


def agent_addrs(h):
    """一台主機的代理位址清單：agent（生產控制網）在前，agent_alt（實驗室 / 過渡期可達的位址）依序在後。"""
    out = [h['agent']] if h.get('agent') else []
    alt = h.get('agent_alt') or []
    out += [alt] if isinstance(alt, str) else list(alt)
    return out


def agent_any(h, agent, cmd, params=None, timeout=30.0):
    """依 agent_addrs 順序試，第一個成功的回 (位址, data)；全部失敗丟最後一個錯（附每個位址的原因）。"""
    errs = []
    for ap in agent_addrs(h):
        try:
            return ap, agent(ap, cmd, params, timeout=timeout) if params is not None else agent(ap, cmd)
        except Exception as e:                         # noqa: BLE001
            msg = str(e) or e.__class__.__name__
            if isinstance(e, (ConnectionResetError, ConnectionAbortedError)) or 'closed' in msg.lower() or msg == '':
                msg += '（連上就斷線 → 可能 ALLOW 沒放行本機）'
            errs.append(f'{ap} {msg}')
    raise RuntimeError('；'.join(errs) or '沒有代理位址')


def _netinfo_to_ifaces(data):
    st = {}
    for i in data.get('interfaces', []):
        st[i['name']] = {'mac': norm_mac(i.get('mac', '')), 'carrier': i.get('carrier') == 1,
                         'up': i.get('operstate') in ('up', 'unknown'), 'addrs': i.get('ipv4', []),
                         'mtu': i.get('mtu')}
    return st


def _cams_from_camnet(devs, host):
    return [{'id': d.get('user_id', ''), 'mac': norm_mac(d.get('mac', '')), 'ip': d.get('ip', ''),
             'model': d.get('model', ''), 'serial': d.get('serial', ''), 'kind': d.get('kind', ''),
             'host': host, 'iface': d.get('iface', '')} for d in devs]


def collect(plant, local_name=None, run=None, agent=agent_call, switch_state=None, cameras=True):
    """掃現場 → 觀測 dict。每台主機依序試：本機 → ssh → 節點代理（代理拿不到鄰居表，只有網卡）。"""
    import actual
    run = run or actual._run
    switch_state = switch_state or actual.switch_state
    local_name = local_name or socket.gethostname()
    obs = {'hosts': {}, 'switches': {}, 'cameras': [], 'collected_from': local_name}

    for h in plant.hosts:
        name = h['name']
        if h.get('collect') is False:
            continue
        rec = {'reachable': False, 'source': '', 'error': '', 'ifaces': {}, 'neigh': []}
        local = name == local_name
        if local or h.get('ssh'):
            rc, out = run(probe_script(probe_targets(plant, name)), ssh=None if local else h['ssh'], timeout=40)
            if rc == 0 and PROBE_MARK in out:
                try:
                    rec['ifaces'], rec['neigh'] = parse_probe(out)
                    rec.update(reachable=True, source='local' if local else 'ssh')
                except ValueError as e:
                    rec['error'] = f'讀網卡 / 鄰居表失敗：{e}'
            else:
                rec['error'] = (out or '').strip()[-200:]
        if not rec['reachable'] and agent_addrs(h):
            try:
                ap, data = agent_any(h, agent, 'NETINFO')
                rec['ifaces'] = _netinfo_to_ifaces(data)
                rec.update(reachable=True, source='agent', error='', agent=ap)
            except Exception as e:                     # noqa: BLE001
                rec['error'] = (rec['error'] + '；' if rec['error'] else '') + f'代理：{e}'
        obs['hosts'][name] = rec

        if cameras and rec['reachable'] and h.get('role') == 'grab':
            try:
                if agent_addrs(h) and not local:
                    devs = agent(rec.get('agent') or agent_addrs(h)[0], 'CAMNET', {'action': 'discover'}, timeout=90).get('devices', [])
                else:
                    import sys
                    sys.path.insert(0, str(actual.REPO / 'tools' / 'cam_align'))
                    import camnet
                    devs = camnet.discover()['devices']
                obs['cameras'] += _cams_from_camnet(devs, name)
            except Exception as e:                     # noqa: BLE001
                rec['camera_error'] = str(e)[:200]

    for sw in plant.switches:
        sid = sw['id']
        try:
            st = switch_state(sw)
            obs['switches'][sid] = {'reachable': True, 'name': st.get('name', ''), 'serial': st.get('serial', ''),
                                    'macs': {norm_mac(m): p for m, p in st.get('macs', {}).items()},
                                    'ports': st.get('ports', {})}
        except Exception as e:                         # noqa: BLE001
            obs['switches'][sid] = {'reachable': False, 'error': str(e)[:200], 'macs': {}, 'ports': {}}
    return obs


# ══════════════════════════════════════════════════════════════════════════
# 分析（純函式）
# ══════════════════════════════════════════════════════════════════════════
class _Ctx:
    """把宣告與觀測整理成好查的索引。"""

    def __init__(self, plant, obs):
        self.plant, self.obs = plant, obs
        self.hosts = obs.get('hosts', {})
        self.mac_owner = {}          # mac → ('nic', host, iface) / ('cam', id)
        self.ip_owner = {}           # ip → ('nic', host, iface)
        self.decl_nic = {}           # (host, iface) → nic dict
        for h in plant.hosts:
            for n in h.get('nics', []):
                ep = (h['name'], n['iface'])
                self.decl_nic[ep] = n
                if n.get('mac'):
                    self.mac_owner[norm_mac(n['mac'])] = ('nic',) + ep
                for a in n.get('addrs', []):
                    self.ip_owner[a.split('/')[0]] = ('nic',) + ep
        for hn, rec in self.hosts.items():
            for i, st in rec.get('ifaces', {}).items():
                if st.get('mac'):
                    self.mac_owner[st['mac']] = ('nic', hn, i)
        self.cams_decl = [] if not plant.profiles else plant.cameras
        for c in self.cams_decl:
            if c.get('mac'):
                self.mac_owner.setdefault(norm_mac(c['mac']), ('cam', c['id']))
        self.seen_cams = obs.get('cameras', [])
        for c in self.seen_cams:
            if c.get('mac') and c['mac'] not in self.mac_owner:
                self.mac_owner[c['mac']] = ('cam', c.get('id') or c['mac'])
        self.sw_loc = {}             # mac → (sw, port)
        for sid, s in obs.get('switches', {}).items():
            for m, p in (s.get('macs') or {}).items():
                self.sw_loc[norm_mac(m)] = (sid, p)
        # 非管理型交換機（控制網 SW-CTRL）：沒有 MAC 表 → 宣告接在它上面的網卡 = 成員；
        # 一張網卡的鄰居裡有成員 → 這張卡就是插在那台交換機上（埠號未知）
        self.unmanaged_member = {}   # (host, iface) → 交換機 id
        for s in plant.unmanaged_switches:
            for (h, i), n in self.decl_nic.items():
                if (n.get('uplink') or {}).get('switch') == s['id']:
                    self.unmanaged_member[(h, i)] = s['id']

    # ── 單張網卡 ──
    def iface(self, ep):
        return self.hosts.get(ep[0], {}).get('ifaces', {}).get(ep[1])

    def reachable(self, host):
        return self.hosts.get(host, {}).get('reachable', False)

    def mac(self, ep):
        st = self.iface(ep)
        if st and st.get('mac'):
            return st['mac']
        n = self.decl_nic.get(ep) or {}
        return norm_mac(n.get('mac', '')) or None

    def carrier(self, ep):
        st = self.iface(ep)
        return None if st is None else bool(st.get('carrier'))

    def neighbors(self, ep):
        """這張網卡的鄰居 → 擁有者集合（('nic',h,i) / ('cam',id) / ('ip',ip) 認不出來的）。"""
        out = set()
        for e in self.hosts.get(ep[0], {}).get('neigh', []):
            if e['iface'] != ep[1] or e['state'] in BAD_NEIGH:
                continue
            o = self.mac_owner.get(e['mac'])
            if o is None:
                o = self.ip_owner.get(e['ip'])
            if o is None:
                o = ('mac', e['mac'])
            if o[:3] != ('nic',) + ep:
                out.add(o)
        return out

    def actual_far(self, ep):
        """實際線的另一頭：{'nic': {(h,i)…}, 'switch': (sw,port)|None, 'cams': n}。
        反向也算：別台主機的鄰居表看到這張卡的 MAC → 那張卡是對端。"""
        nics, cams = set(), 0
        for o in self.neighbors(ep):
            if o[0] == 'nic' and o[1] != ep[0]:
                nics.add((o[1], o[2]))
            elif o[0] == 'cam':
                cams += 1
        m = self.mac(ep)
        if m:
            for hn, rec in self.hosts.items():
                if hn == ep[0]:
                    continue
                for e in rec.get('neigh', []):
                    if e['mac'] == m and e['state'] not in BAD_NEIGH:
                        nics.add((hn, e['iface']))
        sw = self.sw_loc.get(m) if m else None
        if sw is None:
            hit = sorted({self.unmanaged_member[x] for x in nics if x in self.unmanaged_member and x != ep})
            if hit:
                sw = (hit[0], None)
        return {'nic': nics, 'switch': sw, 'cams': cams}


def _ep(ep):
    return f'{ep[0]} {ep[1]}' if ep[1] else ep[0]


def _match_far(fe, af):
    """宣告的線另一頭 fe 是否就是實際看到的 af。"""
    if fe is None:
        return False
    if fe[0] == 'nic':
        if fe[1] != 'Control' and (af['switch'] or af['cams']):
            return False          # 線接在交換機上：鄰居表裡的主機是「交換機後面的」，不是直連對端
        return any(h == fe[1] and (fe[2] is None or i == fe[2]) for h, i in af['nic'])
    if fe[0] == 'switch':
        return (af['switch'] is not None and af['switch'][0] == fe[1]) or (af['cams'] > 0 and not af['nic'])
    return False


def _far_label(af):
    # 交換機優先：線接到交換機時，鄰居表會看到同一台交換機上的所有東西（相機、另一台 Grab）
    if af['switch']:
        return f'交換機 {af["switch"][0]}' + (f' {af["switch"][1]}' if af['switch'][1] else '')
    if af['cams']:
        return '相機網（看得到相機）'
    if af['nic']:
        return '、'.join(sorted(_ep(x) for x in af['nic']))
    return '認不出來'


def _b_obj(fe):
    if fe is None:
        return None
    if fe[0] == 'nic':
        return {'host': fe[1], 'iface': fe[2]}
    return {'switch': fe[1], 'port': fe[2]}


def _b_actual(af):
    if af['switch']:
        return {'switch': af['switch'][0], 'port': af['switch'][1]}
    if af['cams']:
        return {'switch': '?', 'port': None}
    if af['nic']:
        h, i = sorted(af['nic'])[0]
        return {'host': h, 'iface': i}
    return None


def analyze(plant, obs):
    """宣告 vs 觀測 → 報告 dict（Control 欄位 + connections / port_grid / findings / hardware）。"""
    cx = _Ctx(plant, obs)
    findings, links = [], {}
    covered = set()          # 已被某個情境解釋掉的網卡端點

    def add(kind, subjects, summary, **data):
        fid = f'{kind}:' + '+'.join(sorted(subjects))
        if any(f['id'] == fid for f in findings):
            return
        findings.append({'id': fid, 'kind': kind, 'kind_label': KINDS.get(kind, kind),
                         'summary': summary, 'subjects': sorted(subjects), 'data': data})

    def link_rec(ep, status, af=None):
        fe = far_end(cx.decl_nic.get(ep, {}))
        links[ep] = {'a': {'host': ep[0], 'iface': ep[1]}, 'b_expected': _b_obj(fe),
                     'b_actual': _b_actual(af) if af else None, 'status': status,
                     'use': cx.decl_nic.get(ep, {}).get('use')}

    # ── 0. 連不到的主機 ──
    for h in plant.hosts:
        if h.get('collect') is False:
            continue
        rec = cx.hosts.get(h['name'])
        if rec is not None and not rec.get('reachable'):
            add('host_unreachable', [h['name']],
                f'{h["name"]} 連不到（{rec.get("error") or "沒有回應"}）→ 先看 Power 燈；燈亮就是控制網線沒插或插錯口',
                host=h['name'])

    # 宣告有線另一頭的網卡（直連 / 上行 / 控制網）
    eps = [ep for ep, n in cx.decl_nic.items() if far_end(n) and cx.reachable(ep[0])]
    far = {ep: cx.actual_far(ep) for ep in eps}

    # ── 1. 同一台主機兩條線對調（相機口↔RDMA、控制網↔其他、Spark port1 兩條）──
    by_host = {}
    for ep in eps:
        by_host.setdefault(ep[0], []).append(ep)
    for hn, lst in by_host.items():
        for i, x in enumerate(lst):
            for y in lst[i + 1:]:
                fx, fy = far_end(cx.decl_nic[x]), far_end(cx.decl_nic[y])
                ax, ay = far[x], far[y]
                if _match_far(fx, ax) or _match_far(fy, ay):
                    continue
                if not (_match_far(fy, ax) or _match_far(fx, ay)):
                    continue
                if x in covered or y in covered:
                    continue
                uses = {cx.decl_nic[x].get('use'), cx.decl_nic[y].get('use')}
                if 'control' in uses:
                    kind = 'control_wrong_port'
                    ctrl, other = (x, y) if cx.decl_nic[x].get('use') == 'control' else (y, x)
                    summary = (f'{hn} 控制網線插在 {other[1]}（應為 {ctrl[1]}），'
                               f'{other[1]} 那條線（{cx.decl_nic[other].get("use")}）插在 {ctrl[1]} → 兩條線對調')
                elif uses == {'camera', 'rdma'}:
                    kind = 'grab_ports_swapped'
                    rd, cm = (x, y) if cx.decl_nic[x].get('use') == 'rdma' else (y, x)
                    summary = (f'{hn} 相機口和 RDMA 口插反：{rd[1]} 接到 {_far_label(far[rd])}'
                               f'（應接 {_ep(fx[1:] if rd == x else fy[1:])}），{cm[1]} 接到 {_far_label(far[cm])}')
                elif fx[0] == 'nic' and fy[0] == 'nic' and fx[1] == fy[1] and \
                        {plant.host(hn).get('role'), (plant.host(fx[1]) or {}).get('role')} == {'ip'}:
                    kind = 'spark_link_swapped'
                    summary = (f'{hn} ↔ {fx[1]} 的兩條直連線接錯：{x[1]} 接到 {_far_label(ax)}（應為 {_ep(fx[1:])}），'
                               f'{y[1]} 接到 {_far_label(ay)}（應為 {_ep(fy[1:])}）')
                else:
                    kind = 'nic_swapped'
                    summary = (f'{hn} 的 {x[1]} 和 {y[1]} 兩條線對調：{x[1]} 接到 {_far_label(ax)}，'
                               f'{y[1]} 接到 {_far_label(ay)}')
                add(kind, [f'{hn}/{x[1]}', f'{hn}/{y[1]}'], summary, host=hn, ifaces=[x[1], y[1]],
                    expected={x[1]: _b_obj(fx), y[1]: _b_obj(fy)},
                    actual={x[1]: _b_actual(ax), y[1]: _b_actual(ay)})
                covered.update([x, y])
                # 對端那一側同一組線也算解釋掉了（避免 Spark↔Spark 兩邊各報一次）
                for e in (fx, fy):
                    if e[0] == 'nic' and e[2]:
                        covered.add((e[1], e[2]))
                link_rec(x, 'swapped', ax)
                link_rec(y, 'swapped', ay)

    # ── 2. 兩組直連線交叉（UpGrab↔spark-02、DownGrab↔spark-03 → UpGrab↔spark-03…）──
    #    只要任一端看得到就算（另一台 Grab 連不到時，單邊證據也夠）。
    p2p = [l for l in p2p_links(plant) if l['b'][1] and (l['a'] in far or l['b'] in far)
           and l['a'] not in covered and l['b'] not in covered]

    def _sees(x, y):
        return x in far and _match_far(('nic',) + y, far[x])

    for i, l1 in enumerate(p2p):
        for l2 in p2p[i + 1:]:
            a, b, c, d = l1['a'], l1['b'], l2['a'], l2['b']
            if a[0] == c[0] or {a, b, c, d} & covered:
                continue
            if _sees(a, b) or _sees(b, a) or _sees(c, d) or _sees(d, c):
                continue
            if not any(_sees(x, y) or _sees(y, x) for x in (a, b) for y in (c, d)):
                continue
            rdma = l1['use'] == 'rdma' and l2['use'] == 'rdma'
            kind = 'rdma_swapped' if rdma else 'p2p_wrong_port'

            def side(x, want):
                if x in far:
                    return f'{_ep(x)} 的對端是 {_far_label(far[x])}（應為 {want[0]}）'
                return f'{_ep(x)} 看不到（{x[0]} 連不到）'
            summary = f'{side(a, b)}，{side(c, d)} → 兩條 {"100G 線" if rdma else "直連線"}對調'
            if a not in far and c not in far:
                summary = f'{side(b, a)}，{side(d, c)} → 兩條 {"100G 線" if rdma else "直連線"}對調'
            add(kind, [f'{a[0]}/{a[1]}', f'{c[0]}/{c[1]}'], summary, grabs=[a[0], c[0]],
                pairs=[{'a': list(a), 'b_expected': list(b), 'b_actual': _b_actual(far[a]) if a in far else None},
                       {'a': list(c), 'b_expected': list(d), 'b_actual': _b_actual(far[c]) if c in far else None}])
            covered.update([a, c, b, d])
            for x in (a, b, c, d):
                if x in far:
                    link_rec(x, 'swapped', far[x])

    # ── 3. 其他網卡逐條看 ──
    for ep in eps:
        if ep in links:
            continue
        n = cx.decl_nic[ep]
        fe, af = far_end(n), far[ep]
        if _match_far(fe, af):
            if fe[0] == 'switch' and fe[2] and af['switch'] and af['switch'] != (fe[1], fe[2]):
                if af['switch'][0] == fe[1]:
                    add('uplink_port_moved', [f'{ep[0]}/{ep[1]}'],
                        f'{_ep(ep)} 插在 {fe[1]} {af["switch"][1]}，宣告在 {short_port(fe[2], af["switch"][1])}'
                        '（交換機端任一同速埠都能用）', host=ep[0], iface=ep[1], switch=fe[1],
                        port_expected=fe[2], port_actual=af['switch'][1])
                    link_rec(ep, 'moved', af)
                    continue
            link_rec(ep, 'ok', af)
            continue
        if ep in covered:
            link_rec(ep, 'swapped', af)
            continue
        carrier = cx.carrier(ep)
        if fe[0] == 'switch' and af['switch'] and af['switch'][0] != fe[1]:
            add('uplink_wrong_switch', [f'{ep[0]}/{ep[1]}'],
                f'{_ep(ep)} 插在 {_far_label(af)[4:]}（應在 {_label_fe(fe)[4:]}）',
                host=ep[0], iface=ep[1])
            link_rec(ep, 'moved', af)
            continue
        if carrier is False or carrier is None:
            # 線沒插 —— 但同台主機有「宣告外的網卡」有 link，多半是插錯口
            alt = _undeclared_up(cx, ep[0])
            if alt and carrier is False:
                moved_to = alt[0]
                kind = 'control_wrong_port' if n.get('use') == 'control' else 'nic_swapped'
                what = '控制網線' if n.get('use') == 'control' else f'{n.get("use")} 線'
                add(kind, [f'{ep[0]}/{ep[1]}'],
                    f'{ep[0]} {what}插在 {moved_to}（應為 {ep[1]}）', host=ep[0], iface=ep[1],
                    actual_iface=moved_to, far_actual=_far_label(cx.actual_far((ep[0], moved_to))))
                link_rec(ep, 'moved', cx.actual_far((ep[0], moved_to)))
                links[ep]['a_actual'] = {'host': ep[0], 'iface': moved_to}
                continue
            if carrier is None:
                add('link_down', [f'{ep[0]}/{ep[1]}'],
                    f'{ep[0]} 找不到網卡 {ep[1]}（換過網卡？見 detect-changes）', host=ep[0], iface=ep[1],
                    missing_iface=True)
            else:
                # 同一條線兩端都報斷線 → 合成一項（id 相同就去重）
                subj = [f'{ep[0]}/{ep[1]}']
                if fe[0] == 'nic' and fe[2] and (fe[1], fe[2]) in cx.decl_nic and cx.reachable(fe[1]):
                    subj.append(f'{fe[1]}/{fe[2]}')
                add('link_down', subj,
                    f'{_ep(ep)} 沒有 link（線沒插、模組沒插好，或對端 {_label_fe(fe)} 沒開機）',
                    host=ep[0], iface=ep[1])
            link_rec(ep, 'down', af)
            continue
        if fe[0] == 'nic' and af['nic']:
            other = sorted(af['nic'])[0]
            add('p2p_wrong_port', [f'{ep[0]}/{ep[1]}'],
                f'{_ep(ep)} 的對端是 {_ep(other)}（應為 {_label_fe(fe)}）', host=ep[0], iface=ep[1],
                actual=list(other), expected=[fe[1], fe[2]])
            link_rec(ep, 'moved', af)
            continue
        link_rec(ep, 'unknown', af)

    # ── 4. 相機 ──
    cam_rows = _analyze_cameras(cx, add)

    # ── 5. 交換機埠格子 ──
    switch_ports = _switch_ports(cx, cam_rows)
    switch_zones = _switch_zones(cx, cam_rows)
    for f in findings:
        if f['kind'] == 'cam_wrong_zone':
            f['fix_a'] = f['data']['fix_a']

    try:
        from hwchange import detect as hw_detect  # 換硬體偵測與接線共用一份觀測
        new_hw = hw_detect(plant, obs)
    except ImportError:
        new_hw = []
    # 線對調之後，經那條線才連得到的主機本來就會連不到 → 不另外報
    swapped_hosts = {h for h, _ in covered}
    findings = [f for f in findings
                if not (f['kind'] == 'host_unreachable' and f['data'].get('host') in swapped_hosts)]
    # 「相機不見」其實是換了新相機 → 交給 detect-changes，不重複報
    replaced = {h['id'] for h in new_hw if h['kind'] in ('camera', 'iport')}
    findings = [f for f in findings if not (f['kind'] == 'cam_missing' and f['data'].get('camera') in replaced)]

    rep = {
        'version': 1,
        'phase': plant.phase,
        'profile': plant.profile if plant.profiles else None,
        # 完整資料（所有線 / 埠格子 / 每個情境）—— 給 plan / apply 與人看的摘要
        'connections': [links[k] for k in sorted(links)],
        'port_grid': switch_ports,
        'switch_zones': switch_zones,
        # 同區換孔：不是 finding、不用修，只告訴人「系統知道了」
        'notes': [r['note'] for r in cam_rows if r.get('note')],
        'findings': findings,
        'hardware': new_hw,
    }
    to_control(rep, plant, cam_rows)
    return rep


# ── Control 畫面的欄位（control/src/Services/WiringReport.cs 檔頭定義，以那份為準）──────────
def _peer_label(plant, host):
    h = plant.host(host) or {}
    return f'{host}（{h["label"]}）' if h.get('label') else host


def to_control(rep, plant, cam_rows=None):
    """在報告上補 Control 要的頂層欄位：ok / summary / links / cameras / switch_ports / changes /
    can_auto_fix / teach_steps。fixplan.annotate 之後會再呼叫一次，把 can_auto_fix / teach_steps 填好。"""
    if cam_rows is not None:
        cams = []
        for r in cam_rows:
            if not r['expected'] and not r['actual']:
                continue
            exp, act = r['expected'] or (None, None), r['actual'] or (None, None)
            if exp[0] is None and not r.get('actual'):
                continue
            cams.append({'ccd': r['id'], 'switch': exp[0] or act[0] or '',
                         'expected_port': exp[1] or '', 'actual_port': act[1] or '',
                         'ok': r['status'] in ('ok', 'unknown'),
                         # 分區（交換機沒分區 → 空字串，Control 照舊逐埠畫）
                         'zone_expected': r.get('zone_expected', ''), 'zone_actual': r.get('zone_actual', ''),
                         'moved': bool(r.get('moved')), 'note': r.get('note', ''),
                         'actual_switch': act[0] or '', 'fix_a': r.get('fix_a', '')})
        rep['cameras'] = cams
        sw = next((s['id'] for s in plant.switches), '')
        ports = {c['expected_port'] for c in cams if c['switch'] == sw} | \
                {c['actual_port'] for c in cams if c['switch'] == sw}
        rep['switch_ports'] = {'switch': sw, 'ports': sorted((p for p in ports if p), key=_port_key)}

    # links[]：只放 Grab ↔ Spark 的 100G（Control 畫交叉線用）；peer 用主機名，對調時兩條互為對方的 expected
    links = []
    for c in rep['connections']:
        h = plant.host(c['a']['host']) or {}
        if h.get('role', 'grab') != 'grab' or c.get('use') != 'rdma':
            continue
        exp = (c['b_expected'] or {}).get('host', '')
        act = (c['b_actual'] or {}).get('host') or (c['b_actual'] or {}).get('switch') or ''
        links.append({'grab': c['a']['host'], 'grab_label': f'{c["a"]["host"]} {c["a"]["iface"]}',
                      'expected_peer': exp, 'expected_label': _peer_label(plant, exp),
                      'actual_peer': act, 'actual_label': _peer_label(plant, act) if act else '（沒有 link）',
                      'ok': c['status'] == 'ok'})
    rep['links'] = links

    # changes[]：只放相機（Control 的文字固定是「偵測到新相機」）；網卡 / 交換機在 hardware[]
    rep['changes'] = [{'ccd': h['id'], 'kind': h.get('change', 'serial_changed'),
                       'old_serial': h.get('old_serial') or '', 'new_serial': h.get('new_serial') or ''}
                      for h in rep['hardware'] if h['kind'] in ('camera', 'iport')]
    # 宣告檔本身的問題也要讓 Control 看到（UpGrab 審查 12-06 c：lint 原本只印不傳 → ok=True 誤導）
    rep['lint'] = [f'{w}：{m}' for w, m in getattr(plant, 'problems', [])]
    n = len(rep['findings']) + len(rep['hardware']) + len(rep['lint'])
    rep['ok'] = n == 0
    if n == 0:
        rep['summary'] = '接線與硬體都和宣告一致'
        if rep.get('notes'):
            rep['summary'] += f'（{"、".join(rep["notes"])}，不用處理）'
    elif len(rep['findings']) == 1 and not rep['hardware'] and not rep['lint']:
        rep['summary'] = rep['findings'][0]['summary']
    else:
        parts = []
        if rep['lint']:
            parts.append(f'宣告檔有 {len(rep["lint"])} 個問題（{rep["lint"][0]}）')
        if rep['findings']:
            parts.append(f'{len(rep["findings"])} 處接線不一致')
        if rep['hardware']:
            parts.append(f'{len(rep["hardware"])} 項硬體換過')
        rep['summary'] = '、'.join(parts)
    fixable = [f for f in rep['findings'] if 'fix_b_available' in f]
    rep['can_auto_fix'] = bool(fixable) and len(fixable) == len(rep['findings']) and \
        all(f['fix_b_available'] for f in fixable)
    rep['teach_steps'] = [s for f in rep['findings'] for s in f.get('teach_steps', [])]
    return rep


def _port_key(p):
    tail = str(p).rpartition('/')[2]
    return (int(tail) if tail.isdigit() else 10 ** 6, str(p))


def _label_fe(fe):
    if fe[0] == 'nic':
        return _ep((fe[1], fe[2]))
    return f'交換機 {fe[1]} {fe[2] or ""}'.strip()


def _undeclared_up(cx, host):
    """這台主機「宣告檔沒寫、但有 link」的實體網卡。"""
    rec = cx.hosts.get(host, {})
    out = []
    for i, st in sorted(rec.get('ifaces', {}).items()):
        if i.startswith(VIRTUAL_PREFIX) or (host, i) in cx.decl_nic:
            continue
        if st.get('carrier'):
            out.append(i)
    # 宣告了但沒用（沒有線另一頭、也沒相機）的網卡也算候選
    for (h, i), n in cx.decl_nic.items():
        if h == host and not far_end(n) and n.get('use') != 'camera' and cx.carrier((h, i)):
            out.append(i)
    return out


def _cam_seen(cx, cam):
    mac = norm_mac(cam.get('mac', ''))
    for c in cx.seen_cams:
        if (mac and c.get('mac') == mac) or (not mac and c.get('id') and c['id'] == cam['id']):
            return c
    return None


def _analyze_cameras(cx, add):
    """回 [{id, mac, expected:(sw,port)|None, actual:(sw,port)|None, status}]，順便加 findings。"""
    plant = cx.plant
    rows = []
    for cam in cx.cams_decl:
        cid, link = cam['id'], cam.get('link') or {}
        seen = _cam_seen(cx, cam)
        mac = norm_mac(cam.get('mac', '')) or (seen or {}).get('mac', '')
        loc = cx.sw_loc.get(mac) if mac else None
        exp = (link['switch'], link.get('port')) if link.get('switch') else None
        row = {'id': cid, 'mac': mac, 'expected': exp, 'actual': loc, 'status': 'ok'}
        rows.append(row)

        if link.get('switch'):
            if loc is None and seen is None:
                sw_ok = (cx.obs.get('switches', {}).get(link['switch']) or {}).get('reachable')
                if not sw_ok and not cx.reachable(link.get('host')):
                    row['status'] = 'unknown'
                    continue
                row['status'] = 'down'
                add('cam_missing', [cid], f'{cid} 在交換機 MAC 表和相機探索都找不到 → 網路線沒插、PoE / 電源沒電，或換了新相機',
                    camera=cid, expected_port=link.get('port'))
                continue
            if loc is None:
                continue                  # 探索得到、交換機沒資料 → 無從比埠，不算錯
            zst, zexp = plant.camera_zone_status(cam)
            if zst == 'bad':              # 有分區但宣告對不上 → 一律算錯，不退回逐埠比（不可悄悄放行）
                row['status'] = 'moved'
                add('cam_zone_unknown', [cid], f'{cid} 的宣告分區對不上：{zexp} → 先修正宣告檔（plant.json）再判斷接線',
                    camera=cid, actual_port=loc[1])
                continue
            if zst == 'ok':               # 交換機有分區 → 以區為準（同區任一孔都對，身分在相機裡）
                _zone_check(plant, add, cam, row, link, loc, zexp)
                continue
            row_host = port_row_host(plant, loc[0], loc[1])
            if row_host and link.get('host') and row_host != link['host']:
                row['status'] = 'moved'
                add('cam_wrong_row', [cid],
                    f'{cid} 插到另一排：在 {loc[0]} {loc[1]}（屬 {row_host}），宣告屬 {link["host"]}'
                    + (f' {link["switch"]} {link["port"]}' if link.get('port') else ''),
                    camera=cid, kind_cam=cam.get('kind'), from_host=link['host'], to_host=row_host,
                    switch=loc[0], port=loc[1])
                continue
            if exp[1] and loc != exp:
                row['status'] = 'moved'
                where = f'{loc[1]}' if loc[0] == exp[0] else f'{loc[0]} {loc[1]}'
                add('cam_port_moved', [cid], f'{cid} 插在 {where}，宣告在 {short_port(exp[1], loc[1])}',
                    camera=cid, switch=loc[0], port=loc[1], port_expected=exp[1], switch_expected=exp[0])
            continue

        if link.get('iface'):                     # 調機站：相機直接插 Grab 的網口
            want = (link.get('host'), link['iface'])
            if seen is None:
                if not cx.reachable(want[0]):
                    row['status'] = 'unknown'
                    continue
                row['status'] = 'down'
                c = cx.carrier(want)
                squatter = [s['id'] or s['mac'] for s in cx.seen_cams
                            if (s.get('host'), s.get('iface')) == want]
                if squatter:
                    add('cam_missing', [cid],
                        f'{cid} 找不到：它的網口 {want[0]} {want[1]} 現在接的是 {"、".join(squatter)} → {cid} 的線沒插',
                        camera=cid, host=want[0], iface=want[1], occupied_by=squatter)
                    continue
                add('cam_missing', [cid],
                    f'{cid} 找不到（{want[0]} {want[1]} ' + ('沒有 link → 線沒插或相機沒電' if c is False
                                                         else '有 link 但探索不到 → 相機還在開機或 IP 設定有問題') + '）',
                    camera=cid, host=want[0], iface=want[1])
                continue
            got = (seen.get('host'), seen.get('iface'))
            row['actual_nic'] = got
            if got == want:
                continue
            row['status'] = 'moved'
            if got[0] == want[0]:
                add('cam_nic_moved', [cid], f'{cid} 插在 {got[1]}，宣告在 {want[1]}', camera=cid,
                    host=got[0], iface=got[1], iface_expected=want[1], ip=seen.get('ip'))
            else:
                add('cam_wrong_row', [cid], f'{cid} 插到 {got[0]} {got[1]}，宣告在 {want[0]} {want[1]}',
                    camera=cid, kind_cam=cam.get('kind'), from_host=want[0], to_host=got[0], iface=got[1])
    return rows


def _zone_check(plant, add, cam, row, link, loc, zexp):
    """相機實際所在的區 vs 宣告的區。
      同一台交換機、同一個相機區 → ok；宣告的孔不同就標 moved + note（不算 finding，也不用修）
      別區 / 別台交換機 → cam_wrong_zone，fix_a「改插 <正確區> 任一空孔」"""
    cid = cam['id']
    sw_exp, z = zexp
    zact = plant.zone_of(loc[0], loc[1])
    row['zone_expected'] = z.get('label') or z['id']
    row['zone_expected_id'] = z['id']
    row['zone_actual'] = (zact or {}).get('label') or ''
    row['zone_actual_id'] = (zact or {}).get('id') or ''
    # 同一台交換機上「用途 = 相機」的區都算對（Addis 2026-12-08：5945 左右兩邊小孔都接相機，任一孔都可以）
    same = zact is not None and (zact['id'] == z['id'] or (zact.get('use') == 'camera' and z.get('use') == 'camera'))
    if loc[0] == sw_exp and same:
        if zact['id'] != z['id']:
            row['moved'] = True
            row['note'] = f'{cid} 插在{zone_short(zact)}（也是相機區，不用改）'
        elif link.get('port') and loc[1] != link['port']:
            row['moved'] = True
            row['note'] = f'{cid} 在{zone_short(z)}換了孔'
        return
    row['status'] = 'moved'
    other_sw = loc[0] != sw_exp
    if other_sw:
        where = f'另一台交換機 {loc[0]}' + (f'（{zact.get("label") or zact["id"]}）' if zact else '')
    elif zact:
        where = zact.get('label') or zact['id']
    else:
        where = f'{loc[1]}（不在任何分區）'
    # 正確的地方：那台交換機上所有「相機區」（5945 左右兩邊都是 → 「左邊小孔或右邊小孔」）
    cz = [g for g in plant.zones(sw_exp) if g.get('use') == 'camera'] if z.get('use') == 'camera' else []
    target = '或'.join(g.get('label') or g['id'] for g in cz) if len(cz) > 1 else row['zone_expected']
    to = f' {sw_exp} {target}' if other_sw else target
    fix_a = f'改插{to}任一空孔'
    add('cam_wrong_zone', [cid], f'{cid} 插在{where}（{loc[1]}）→ {fix_a}',
        camera=cid, switch=loc[0], port=loc[1], switch_expected=sw_exp,
        zone_expected=z['id'], zone_expected_label=row['zone_expected'], zone_target_label=target,
        zone_actual=row['zone_actual_id'], zone_actual_label=row['zone_actual'], where=where,
        other_switch=other_sw, fix_a=fix_a)
    # Control 與人看的摘要都要的那一句，直接掛在 finding 上
    row['fix_a'] = fix_a


def _switch_zones(cx, cam_rows):
    """Control 畫三區用：[{switch, id, label, use, ports[], cameras_present[]}]（只列有分區的在線交換機）。"""
    plant = cx.plant
    out = []
    for sw in plant.switches:
        for g in plant.zones(sw['id']):
            ports = sorted(expand_ports(g.get('ports', [])), key=port_key)
            pset = set(ports)
            present = sorted(r['id'] for r in cam_rows if r['actual'] and r['actual'][0] == sw['id']
                             and r['actual'][1] in pset)
            out.append({'switch': sw['id'], 'id': g['id'], 'label': g.get('label') or g['id'],
                        'short': zone_short(g), 'use': g.get('use') or '', 'ports': ports,
                        'cameras_present': present})
    return out


def _switch_ports(cx, cam_rows):
    """交換機埠格子：[{switch, port, expected, actual, status}]。"""
    plant = cx.plant
    exp, act = {}, {}
    for r in cam_rows:
        # 以區為準的相機：宣告的孔只是參考，不佔埠格子的「應為」
        if r['expected'] and r['expected'][1] and 'zone_expected' not in r:
            exp[r['expected']] = r['id']
        if r['actual']:
            act[r['actual']] = r['id']
    for (h, i), n in cx.decl_nic.items():
        up = n.get('uplink') or {}
        if up.get('switch') and up.get('port'):
            exp[(up['switch'], up['port'])] = f'{h}/{i}'
    for m, loc in cx.sw_loc.items():
        o = cx.mac_owner.get(m)
        if o and o[0] == 'nic' and (o[1], o[2]) in cx.decl_nic:
            act.setdefault(loc, f'{o[1]}/{o[2]}')
    where_is = {v: k for k, v in act.items()}
    out = []
    active = {s['id'] for s in plant.switches}
    for key in sorted(set(exp) | set(act)):
        if key[0] not in active:
            continue
        e, a = exp.get(key), act.get(key)
        if e and a == e:
            st = 'ok'
        elif e and e in where_is:
            st = 'moved'                         # 該在這裡的東西在別的埠
        elif e and a is None:
            sw = cx.obs.get('switches', {}).get(key[0]) or {}
            st = 'down' if sw.get('reachable') else 'unknown'
        elif e is None and a is not None:
            # 沒指定埠的相機（相機可亂插，身分在相機裡）→ 不算錯
            # 以區為準的相機：在對的區就不算錯
            free = any(r['id'] == a and (r['status'] == 'ok' if 'zone_expected' in r
                                         else not (r['expected'] and r['expected'][1])) for r in cam_rows)
            st = 'ok' if free else 'unexpected'
        else:
            st = 'moved'
        out.append({'switch': key[0], 'port': key[1], 'expected': e, 'actual': a, 'status': st})
    return out


# ── 人看的摘要 ────────────────────────────────────────────────────────────
STATUS_ZH = {'ok': '正常', 'swapped': '對調', 'moved': '換位置', 'down': '斷線', 'unknown': '不明'}


def summary_text(rep):
    lines = []
    bad = [l for l in rep['connections'] if l['status'] != 'ok']
    lines.append(f'接線：{len(rep["connections"])} 條線，{len(rep["connections"]) - len(bad)} 條正常')
    for l in rep['connections']:
        b = l['b_expected'] or {}
        ba = l['b_actual'] or {}
        want = f'{b.get("host") or b.get("switch")} {b.get("iface") or b.get("port") or ""}'.strip()
        got = f'{ba.get("host") or ba.get("switch") or "?"} {ba.get("iface") or ba.get("port") or ""}'.strip() \
            if ba else '-'
        lines.append(f'  [{STATUS_ZH.get(l["status"], l["status"])}] {l["a"]["host"]} {l["a"]["iface"]}'
                     f' → 應接 {want}；實際 {got}')
    sp = [p for p in rep['port_grid'] if p['status'] != 'ok']
    if rep['port_grid']:
        lines.append(f'交換機埠：{len(rep["port_grid"])} 格，{len(sp)} 格不對')
        for p in sp:
            lines.append(f'  {p["switch"]} {p["port"]}：應為 {p["expected"] or "(空)"}，實際 {p["actual"] or "(空)"}')
    if rep.get('switch_zones'):
        lines.append('交換機分區（相機插對區就好，哪一孔都可以）：')
    for z in rep.get('switch_zones') or []:
        lines.append(f'  {z["switch"]} {z["label"]}（{z["use"]}）：{"、".join(z["cameras_present"]) or "沒有相機"}')
    for n in rep.get('notes') or []:
        lines.append(f'  ✓ {n} → 已自動更新（不用處理）')
    if rep['findings']:
        lines.append(f'\n結論（{len(rep["findings"])} 項）：')
        for i, f in enumerate(rep['findings'], 1):
            extra = ''
            if 'level' in f:
                extra = '  → 可自動設定' if f.get('fix_b_available') else '  → 只能改線'
            lines.append(f'  {i}. {f["summary"]}{extra}')
    else:
        lines.append('\n接線全部和宣告一致。')
    if rep.get('hardware'):
        lines.append('\n換過的硬體：')
        for h in rep['hardware']:
            lines.append(f'  {h["kind"]} {h["id"]}：{h.get("old_serial") or "?"} → {h.get("new_serial") or "?"}')
    return '\n'.join(lines)
