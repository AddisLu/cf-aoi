"""fixplan.py — 接線情境 → 兩種修法。

  A「把線改回」：人員照著做的步驟（從哪個埠拔、插到哪個埠），也給 Control 畫教學（teach_steps）
  B「軟體配合現況」：不動線，改設定配合現在的接法（可行時）。每一步標動作等級：
      readonly   唯讀
      reversible 可還原（試套用 + 自動還原：NETSET 120 秒內沒 confirm 自動回復；宣告檔留 .bak）
      production 影響生產（要停 / 重啟取像，或改了別台機器才會通）
      forbidden  禁止（自動化不做，只能人工）
  B 的每一步只呼叫既有工具（節點代理 NETSET / ROUTES / SERVICE、cam_provision / iport_provision /
  gvcp_setip、直接寫 plant.json）；沒有既有工具可做的步驟標 manual（apply 不執行，列給工程師）。

純函式：吃 analyze() 的報告 + plant + 觀測，不碰硬體。
"""
import ipaddress

from model import Plant

LEVELS = {'readonly': '唯讀', 'reversible': '可還原', 'production': '影響生產', 'forbidden': '禁止'}
ORDER = ['readonly', 'reversible', 'production', 'forbidden']


def step(desc, level, action=None, verify=None, undo=None, manual=False):
    s = {'desc': desc, 'level': level, 'level_label': LEVELS[level], 'action': action or {'type': 'none'},
         'verify': verify or [], 'undo': undo, 'manual': manual or (action is None)}
    return s


def max_level(steps):
    lv = [s['level'] for s in steps] or ['readonly']
    return max(lv, key=ORDER.index)


def teach(text, from_port, to_port):
    return {'text': text, 'from_port': from_port or '', 'to_port': to_port or ''}


# ── 小工具 ────────────────────────────────────────────────────────────────
def _nic(plant, host, iface):
    return plant.nic(host, iface) or {}


def _main_addr(nic):
    """網卡的主要位址（略過 169.254）。"""
    for a in nic.get('addrs', []):
        if not ipaddress.ip_interface(a).ip.is_link_local:
            return a
    return (nic.get('addrs') or [None])[0]


def _ip(cidr):
    return cidr.split('/')[0] if cidr else ''


def _mtu_size(mtu):
    return int(mtu or 1500) - 28


def _verify_link(plant, host, iface, peer_ip=None, rdma=False):
    v = [{'type': 'link', 'host': host, 'iface': iface}]
    if peer_ip:
        mtu = _nic(plant, host, iface).get('mtu', 1500)
        v += [{'type': 'ping', 'host': host, 'iface': iface, 'ip': peer_ip},
              {'type': 'mtu', 'host': host, 'iface': iface, 'ip': peer_ip, 'size': _mtu_size(mtu)}]
    if rdma:
        v.append({'type': 'rdma', 'host': host, 'iface': iface})
    return v


def _cam(plant, cid):
    for c in plant.cameras:
        if c.get('id') == cid:
            return c
    return {}


def _cam_path(plant, cid, *keys):
    return ['cameras', plant.profile, {'id': cid}] + list(keys)


def _cam_tool(cam, mac, serial, ccd, ip, iface=None, srcip=None):
    """依相機選既有的設定工具。CCDnn 名稱 → cam_provision / iport_provision；調機站暫時名稱（M6_1）→ gvcp_setip。"""
    if ccd.startswith('CCD') and cam.get('kind') == 'iport':
        return {'type': 'cam_provision', 'tool': 'iport_provision', 'target': mac, 'ccd': ccd, 'ip': ip}
    if ccd.startswith('CCD'):
        return {'type': 'cam_provision', 'tool': 'cam_provision', 'target': serial, 'ccd': ccd, 'ip': ip}
    return {'type': 'cam_provision', 'tool': 'gvcp_setip', 'iface': iface, 'srcip': srcip, 'ip': ip,
            'ccd': ccd, 'target': mac}


def _swap_via_temp(plant, host, x, y, k=0, verify_x=None, verify_y=None):
    """同一台主機兩張網卡的設定互換。NETSET 不准兩張卡同網段 → 先把 x 移到暫存位址，再三步換完。
    每一步都是可還原的 NETSET（試套用，驗證過才 confirm）。"""
    nx, ny = _nic(plant, host, x), _nic(plant, host, y)
    tmp = f'198.18.{k}.1/24'
    mtu_x, mtu_y = nx.get('mtu'), ny.get('mtu')
    return [
        step(f'{host} {x} 先移到暫存位址 {tmp}（避開同網段檢查）', 'reversible',
             {'type': 'netset', 'host': host, 'iface': x, 'ipv4': [tmp]},
             verify=[{'type': 'link', 'host': host, 'iface': x}],
             undo={'type': 'netset', 'host': host, 'iface': x, 'ipv4': nx.get('addrs', []), 'mtu': mtu_x}),
        step(f'{host} {y} 套用原本 {x} 的設定 {",".join(nx.get("addrs", []))} MTU {mtu_x}', 'reversible',
             {'type': 'netset', 'host': host, 'iface': y, 'ipv4': nx.get('addrs', []), 'mtu': mtu_x},
             verify=verify_y or [{'type': 'link', 'host': host, 'iface': y}],
             undo={'type': 'netset', 'host': host, 'iface': y, 'ipv4': ny.get('addrs', []), 'mtu': mtu_y}),
        step(f'{host} {x} 套用原本 {y} 的設定 {",".join(ny.get("addrs", []))} MTU {mtu_y}', 'reversible',
             {'type': 'netset', 'host': host, 'iface': x, 'ipv4': ny.get('addrs', []), 'mtu': mtu_y},
             verify=verify_x or [{'type': 'link', 'host': host, 'iface': x}],
             undo={'type': 'netset', 'host': host, 'iface': x, 'ipv4': [tmp]}),
    ]


# ── 各情境 ────────────────────────────────────────────────────────────────
def plan_finding(f, plant, obs=None):
    """回 {'id','kind','summary','fix_a': {'steps':[...], 'teach_steps':[...]}, 'fix_b': {...}}。"""
    fn = PLANNERS.get(f['kind'], _plan_manual_only)
    a, tsteps, b = fn(f, plant, obs or {})
    if isinstance(b, str):
        b = {'available': False, 'reason': b, 'steps': [], 'level': 'forbidden'}
    else:
        b = {'available': True, 'reason': '', 'steps': b, 'level': max_level(b)}
    b['level_label'] = LEVELS[b['level']]
    b['manual_steps'] = sum(1 for s in b['steps'] if s['manual'])
    return {'id': f['id'], 'kind': f['kind'], 'summary': f['summary'],
            'fix_a': {'steps': a, 'teach_steps': tsteps}, 'fix_b': b}


def _plan_cam_port_moved(f, plant, obs):
    d = f['data']
    cid, sw, port, want = d['camera'], d['switch'], d['port'], d['port_expected']
    a = [f'{cid} 的網路線從 {sw} {port} 拔出', f'插回 {d.get("switch_expected") or sw} {want}',
         '看交換機那一格的燈亮（約 5 秒），按「重新檢查」']
    t = [teach(f'{cid} 的線從 {port} 拔出，插到 {want}', port, want)]
    host = (_cam(plant, cid).get('link') or {}).get('host')
    path = _cam_path(plant, cid, 'link')
    b = [step(f'宣告檔改成 {cid} 在 {sw} {port}（相機身分存在相機裡，換埠不影響取像）', 'reversible',
              {'type': 'plant_set', 'path': path + ['port'], 'value': port},
              verify=[{'type': 'cam', 'host': host, 'id': cid}])]
    if d.get('switch_expected') and d['switch_expected'] != sw:
        b.append(step(f'宣告檔改成 {cid} 在交換機 {sw}', 'reversible',
                      {'type': 'plant_set', 'path': path + ['switch'], 'value': sw}))
    return a, t, b


def _plan_cam_wrong_zone(f, plant, obs):
    """相機插到錯的區（中間 100G / 備用區 / 別台交換機）：只能改線，插到相機區任一空孔就好（不用找原本那一孔）。"""
    d = f['data']
    cid, where = d['camera'], d['where']
    to = (f' {d["switch_expected"]} ' if d.get('other_switch') else '') + (d.get('zone_target_label') or d['zone_expected_label'])
    a = [f'把 {cid} 的線從{where}（{d["port"]}）拔下', f'插到{to}任一空孔（哪一孔都可以，系統靠相機名稱 / MAC 認）',
         '看那一孔的燈亮（約 5 秒），按「重新檢查」']
    t = [teach(f'把 {cid} 的線從{where}拔下，插到{to}任一空孔', where, to.strip())]
    if d.get('other_switch'):
        return a, t, f'{cid} 插在另一台交換機 {d["switch"]}（另一排的相機網）→ 只能改線'
    return a, t, f'{where}不是相機區（交換機那幾孔的設定和相機區不同）→ 只能改線'


def _row_ip(plant, host, kind, cid):
    """相機在新那一排應有的 IP：CCDnn 照型號規則；主機相機網卡要有那個網段才算可行。"""
    ip = Plant.default_ip(cid, kind)
    if not ip:
        return None
    net = ipaddress.ip_network(ip.rsplit('.', 1)[0] + '.0/24')
    for n in (plant.host(host) or {}).get('nics', []):
        if n.get('use') != 'camera':
            continue
        for a in n.get('addrs', []):
            if ipaddress.ip_interface(a).network == net:
                return ip
    return None


def _plan_cam_wrong_row(f, plant, obs):
    d = f['data']
    cid, src, dst = d['camera'], d['from_host'], d['to_host']
    cam = _cam(plant, cid)
    link = cam.get('link') or {}
    where = f'{d.get("switch", "")} {d.get("port") or d.get("iface", "")}'.strip()
    back = f'{link.get("switch", "")} {link.get("port") or ("屬 " + src + " 的任一埠")}'.strip() \
        if link.get('switch') else f'{src} {link.get("iface")}'
    a = [f'{cid} 的網路線從 {where} 拔出', f'插回 {back}', '看燈亮，按「重新檢查」']
    t = [teach(f'{cid} 的線從 {where} 拔出，插到 {back}', d.get('port') or d.get('iface'),
               link.get('port') or link.get('iface'))]
    kinds = (plant.host(dst) or {}).get('camera_kinds')
    if kinds and cam.get('kind') not in kinds:
        names = {'basler': 'raL8192', 'iport': 'iPORT'}
        return a, t, (f'{dst} 的取像程式只開 {"/".join(names.get(k, k) for k in kinds)}，'
                      f'{cid} 是 {names.get(cam.get("kind"), cam.get("kind"))} → 只能把線插回 {src} 那一排')
    seen = next((c for c in obs.get('cameras', []) if c.get('mac') == (cam.get('mac') or '').lower()), {})
    ip = _row_ip(plant, dst, cam.get('kind'), cid) if cid.startswith('CCD') else None
    if not ip:
        return a, t, f'{dst} 的相機網卡沒有 {cid} 該用的網段（或 {cid} 不是 CCDnn 名稱）→ 只能改線'
    b = [step(f'停 {dst} 取像（設定相機時相機不能被開著）', 'production',
              {'type': 'service', 'host': dst, 'unit': 'cfaoi-grab', 'op': 'stop'},
              undo={'type': 'service', 'host': dst, 'unit': 'cfaoi-grab', 'op': 'start'}),
         step(f'在 {dst} 上把 {cid} 設成 {ip}（名稱不變）', 'production',
              _cam_tool(cam, seen.get('mac', cam.get('mac', '')), seen.get('serial', cam.get('serial', '')), cid, ip)
              | {'host': dst},
              verify=[{'type': 'cam', 'host': dst, 'id': cid, 'ip': ip}],
              undo=_cam_tool(cam, seen.get('mac', cam.get('mac', '')), seen.get('serial', cam.get('serial', '')),
                             cid, seen.get('ip') or plant.camera_target_ip(cam)) | {'host': dst}),
         step(f'宣告檔改成 {cid} 屬 {dst}（{where}）、IP {ip}', 'reversible',
              {'type': 'plant_set_many', 'sets': [
                  [_cam_path(plant, cid, 'link', 'host'), dst],
                  [_cam_path(plant, cid, 'link', 'port'), d.get('port')],
                  [_cam_path(plant, cid, 'ip'), ip]]}),
         step(f'送圖路由：{cid} 改由 {dst} 送到它的 Spark（Control「裝機設定 ② 運算分配」重新套用；該 Spark 要有 {cid} 的配方）',
              'production', None),
         step(f'重啟 {dst} 取像', 'production', {'type': 'service', 'host': dst, 'unit': 'cfaoi-grab', 'op': 'start'},
              verify=[{'type': 'cam', 'host': dst, 'id': cid}])]
    return a, t, b


def _plan_cam_nic_moved(f, plant, obs):
    d = f['data']
    cid, host, iface, want = d['camera'], d['host'], d['iface'], d['iface_expected']
    a = [f'{cid} 的網路線從 {host} {iface} 拔出', f'插回 {want}', '看網口燈亮，按「重新檢查」']
    t = [teach(f'{cid} 的線從 {iface} 拔出，插到 {want}', iface, want)]
    cam = _cam(plant, cid)
    on_iface = [c for c in obs.get('cameras', []) if c.get('host') == host and c.get('iface') == iface]
    if len(on_iface) != 1:
        return a, t, f'{host} {iface} 上看到 {len(on_iface)} 台相機（gvcp_setip 一次只能改單獨一台）→ 只能改線'
    src_cidr = _main_addr(_nic(plant, host, iface))
    if not src_cidr:
        return a, t, f'{host} {iface} 沒有宣告位址 → 不知道該改成哪個網段'
    old_ip = d.get('ip') or plant.camera_target_ip(cam)
    net = ipaddress.ip_interface(src_cidr).network
    new_ip = str(net.network_address + int(old_ip.rsplit('.', 1)[1]))
    # 撞到別台宣告的 IP：那台如果也換了網口（兩台互換）就不算撞 —— 兩台一起改完宣告檔才寫回
    moved = {c.get('mac') for c in obs.get('cameras', [])
             if c.get('host') == host and c.get('iface') != (_cam(plant, c.get('id')).get('link') or {}).get('iface')}
    clash = [c['id'] for c in plant.cameras if plant.camera_target_ip(c) == new_ip and c['id'] != cid
             and (c.get('mac') or '').lower() not in moved]
    if clash:
        return a, t, f'{new_ip} 已宣告給 {clash[0]} → 只能改線'
    mac = on_iface[0].get('mac', '')
    tool = _cam_tool(cam, mac, on_iface[0].get('serial', ''), cid, new_ip, iface=iface, srcip=_ip(src_cidr))
    undo = _cam_tool(cam, mac, on_iface[0].get('serial', ''), cid, old_ip, iface=iface, srcip=_ip(src_cidr))
    b = [step(f'{cid} 的 IP 從 {old_ip} 改成 {new_ip}（{iface} 的網段 {net}）', 'reversible',
              tool | {'host': host},
              verify=[{'type': 'cam', 'host': host, 'id': cid, 'ip': new_ip, 'iface': iface},
                      {'type': 'ping', 'host': host, 'iface': iface, 'ip': new_ip}],
              undo=undo | {'host': host}),
         step(f'宣告檔改成 {cid} 接 {iface}、IP {new_ip}', 'reversible',
              {'type': 'plant_set_many', 'sets': [[_cam_path(plant, cid, 'link', 'iface'), iface],
                                                  [_cam_path(plant, cid, 'ip'), new_ip]]})]
    return a, t, b


def _plan_rdma_swapped(f, plant, obs):
    pairs = f['data']['pairs']
    (ga, ia), (gb, ib) = [tuple(p['a']) for p in pairs]
    (sa, _), (sb, _) = [tuple(p['b_expected']) for p in pairs]
    a = [f'{ga} 和 {gb} 的 100G 線（往 Spark 那條，{ia}）在 Grab 端互換',
         f'換完：{ga} {ia} → {sa}、{gb} {ib} → {sb}', '看兩端網口燈亮，按「重新檢查」']
    t = [teach(f'{ga} 的 100G 線改插到 {sa}', sb, sa), teach(f'{gb} 的 100G 線改插到 {sb}', sa, sb)]
    na, nb = _nic(plant, ga, ia), _nic(plant, gb, ib)
    spa = _ip(_main_addr(plant.nic(sa, (pairs[0]['b_expected'][1])) or {}))
    spb = _ip(_main_addr(plant.nic(sb, (pairs[1]['b_expected'][1])) or {}))
    b = [
        step(f'{ga} {ia} 改成 {gb} 的 RDMA 位址 {",".join(nb.get("addrs", []))}（對 {sb}）', 'reversible',
             {'type': 'netset', 'host': ga, 'iface': ia, 'ipv4': nb.get('addrs', []), 'mtu': nb.get('mtu')},
             verify=_verify_link(plant, ga, ia, spb, rdma=True),
             undo={'type': 'netset', 'host': ga, 'iface': ia, 'ipv4': na.get('addrs', []), 'mtu': na.get('mtu')}),
        step(f'{gb} {ib} 改成 {ga} 的 RDMA 位址 {",".join(na.get("addrs", []))}（對 {sa}）', 'reversible',
             {'type': 'netset', 'host': gb, 'iface': ib, 'ipv4': na.get('addrs', []), 'mtu': na.get('mtu')},
             verify=_verify_link(plant, gb, ib, spa, rdma=True),
             undo={'type': 'netset', 'host': gb, 'iface': ib, 'ipv4': nb.get('addrs', []), 'mtu': nb.get('mtu')}),
        step(f'{ga} 送圖路由（rdma-dest-map）目的地 {spa} ↔ {spb} 互換', 'production',
             {'type': 'routes_swap', 'host': ga, 'swap': {spa: spb, spb: spa}},
             undo={'type': 'routes_swap', 'host': ga, 'swap': {spa: spb, spb: spa}}),
        step(f'{gb} 送圖路由（rdma-dest-map）目的地 {spa} ↔ {spb} 互換', 'production',
             {'type': 'routes_swap', 'host': gb, 'swap': {spa: spb, spb: spa}},
             undo={'type': 'routes_swap', 'host': gb, 'swap': {spa: spb, spb: spa}}),
        step(f'重啟 {ga}、{gb} 取像（路由與 RDMA 位址重啟後生效）', 'production',
             {'type': 'service_many', 'hosts': [ga, gb], 'unit': 'cfaoi-grab', 'op': 'restart'},
             verify=[{'type': 'rdma', 'host': ga, 'iface': ia}, {'type': 'rdma', 'host': gb, 'iface': ib}]),
        step(f'回程路由：{sa}（{spa}）的「192.168.10.0/24 via {_ip(_main_addr(na))}」現在指向 {gb} → {gb} 要開 ip_forward；'
             f'Control 的 Windows 路由改成 {spa.rsplit(".", 1)[0]}.0 經 {gb}、{spb.rsplit(".", 1)[0]}.0 經 {ga}'
             f'（route -p change / add）；{sb} 控制網 RJ45 沒接時要加 192.168.10.0/24 via {_ip(_main_addr(nb))}'
             '（沒有既有工具能改主機路由 → 工程師手動）', 'production', None),
        step(f'注意：上下排影像改由另一台 Spark 處理 → {sa}、{sb} 都要有對方那一排每台 CCD 的配方（IPnn）', 'production',
             None),
        step('宣告檔：兩台 Grab 的 RDMA 位址與對端互換', 'reversible',
             {'type': 'plant_rdma_swap', 'a': [ga, ia], 'b': [gb, ib]}),
    ]
    return a, t, b


def _plan_swap_same_host(f, plant, obs):
    d = f['data']
    host, (x, y) = d['host'], d['ifaces']
    act = d.get('actual') or {}

    def lbl(o):
        o = o or {}
        return f'{o.get("host") or o.get("switch") or "?"} {o.get("iface") or o.get("port") or ""}'.strip()
    a = [f'{host} 背板：{x}（現在接 {lbl(act.get(x))}）和 {y}（現在接 {lbl(act.get(y))}）兩條線互換',
         '看兩個網口燈亮，按「重新檢查」']
    t = [teach(f'{host} 插在 {x} 的線改插到 {y}', x, y), teach(f'{host} 插在 {y} 的線改插到 {x}', y, x)]
    nx, ny = _nic(plant, host, x), _nic(plant, host, y)
    uses = {nx.get('use'), ny.get('use')}
    if 'control' in uses:
        return a, t, ('控制網設定綁在固定網口，NETSET 只能改既有連線的 IP / MTU、不能把連線搬到另一張網卡；'
                      '而且控制網斷了 Control 與小助手都連不進這台 → 只能改線')
    if nx.get('card') != ny.get('card') or nx.get('mtu') != ny.get('mtu'):
        return a, t, f'{x} 和 {y} 不是同一種網卡 / MTU 不同（速度不同，100G 線不能接 1G 口）→ 只能改線'

    def peer_ip(n):
        p = n.get('peer') or {}
        return _ip(_main_addr(plant.nic(p.get('host'), p.get('iface')) or {})) if isinstance(p, dict) else None
    k = [h['name'] for h in plant.hosts].index(host)
    vx = _verify_link(plant, host, x, peer_ip(ny), rdma=ny.get('use') == 'rdma')
    vy = _verify_link(plant, host, y, peer_ip(nx), rdma=nx.get('use') == 'rdma')
    if nx.get('use') == 'camera':
        vy.append({'type': 'cam_any', 'host': host, 'iface': y})
    if ny.get('use') == 'camera':
        vx.append({'type': 'cam_any', 'host': host, 'iface': x})
    b = _swap_via_temp(plant, host, x, y, k=k, verify_x=vx, verify_y=vy)
    if (plant.host(host) or {}).get('role') == 'grab' and uses & {'rdma', 'camera'}:
        b.insert(0, step(f'停 {host} 取像（RDMA / 相機網卡要換設定）', 'production',
                         {'type': 'service', 'host': host, 'unit': 'cfaoi-grab', 'op': 'stop'},
                         undo={'type': 'service', 'host': host, 'unit': 'cfaoi-grab', 'op': 'start'}))
        b.append(step(f'重啟 {host} 取像', 'production',
                      {'type': 'service', 'host': host, 'unit': 'cfaoi-grab', 'op': 'start'}))
    b.append(step(f'宣告檔：{host} 的 {x} / {y} 設定互換（含相機、對端的引用）', 'reversible',
                  {'type': 'plant_swap_nics', 'host': host, 'a': x, 'b': y}))
    return a, t, b


def _plan_control_moved(f, plant, obs):
    d = f['data']
    if d.get('ifaces'):
        return _plan_swap_same_host(f, plant, obs)
    host, want, got = d['host'], d['iface'], d.get('actual_iface')
    a = [f'{host} 的控制網線從 {got} 拔出', f'插到 {want}（板載網口，貼「控制網」那一個）',
         '看網口燈亮，等 Control 主機燈號變綠']
    t = [teach(f'{host} 控制網線從 {got} 改插到 {want}', got, want)]
    return a, t, ('控制網設定綁在固定網口，NETSET 只能改既有連線的 IP / MTU、不能把連線搬到另一張網卡；'
                  '而且控制網斷了 Control 與小助手都連不進這台 → 只能改線')


def _plan_uplink_moved(f, plant, obs):
    d = f['data']
    a = [f'{d["host"]} {d["iface"]} 在交換機那一端從 {d["port_actual"]} 拔出，插回 {d["port_expected"]}']
    t = [teach(a[0], d['port_actual'], d['port_expected'])]
    b = [step(f'宣告檔改成 {d["host"]} {d["iface"]} 接 {d["switch"]} {d["port_actual"]}（交換機端任一同速埠皆可）',
              'reversible',
              {'type': 'plant_set', 'path': ['hosts', {'name': d['host']}, 'nics', {'iface': d['iface']}, 'uplink',
                                             'port'], 'value': d['port_actual']},
              verify=[{'type': 'link', 'host': d['host'], 'iface': d['iface']}])]
    return a, t, b


def _plan_manual_only(f, plant, obs):
    d = f['data']
    k = f['kind']
    if k == 'link_down':
        where = f'{d.get("host")} {d.get("iface")}'
        a = [f'把 {where} 的線兩端插好（聽到「卡」一聲）', '看網口燈亮；不亮換一條線', '按「重新檢查」']
        return a, [teach(f'{where} 的線插好', '', d.get('iface'))], '沒有線就沒有連線，軟體無從配合'
    if k == 'cam_missing':
        a = [f'檢查 {d["camera"]} 的網路線兩端與相機電源 / PoE 燈',
             '如果換了新相機，改用「偵測換硬體」（detect-changes）']
        return a, [teach(a[0], '', d.get('expected_port') or d.get('iface'))], '相機沒接上，軟體無從配合'
    if k == 'host_unreachable':
        a = [f'確認 {d["host"]} 的 Power 燈亮', f'確認 {d["host"]} 的控制網線插在板載控制網口']
        return a, [], '主機連不到，軟體無從配合'
    if k == 'p2p_wrong_port':
        a = [f'{d["host"]} {d["iface"]} 的線在對端改插到 {d["expected"][0]} {d["expected"][1] or ""}'.strip()]
        return a, [teach(a[0], d['actual'][1], d['expected'][1])], \
            '對端插到的那個口另有用途（會影響另一條線）→ 只能改線'
    if k == 'uplink_wrong_switch':
        a = [f'{d["host"]} {d["iface"]} 的線改插回宣告的交換機']
        return a, [teach(a[0], '', '')], '另一台交換機是另一排的相機網 → 只能改線'
    return [f['summary']], [], '這個情境沒有軟體配合的做法'


PLANNERS = {
    'cam_port_moved': _plan_cam_port_moved,
    'cam_wrong_row': _plan_cam_wrong_row,
    'cam_wrong_zone': _plan_cam_wrong_zone,
    'cam_nic_moved': _plan_cam_nic_moved,
    'rdma_swapped': _plan_rdma_swapped,
    'grab_ports_swapped': _plan_swap_same_host,
    'spark_link_swapped': _plan_swap_same_host,
    'nic_swapped': _plan_swap_same_host,
    'control_wrong_port': _plan_control_moved,
    'uplink_port_moved': _plan_uplink_moved,
}


def annotate(rep, plant, obs):
    """把修法摘要掛回報告的 findings（fix_a_steps / fix_b_available / level / teach_steps），並重算 Control 欄位。"""
    from wiring import to_control
    plans = []
    for f in rep['findings']:
        p = plan_finding(f, plant, obs)
        plans.append(p)
        f['fix_a_steps'] = p['fix_a']['steps']
        f['teach_steps'] = p['fix_a']['teach_steps']
        f['fix_b_available'] = p['fix_b']['available']
        f['fix_b_reason'] = p['fix_b']['reason']
        f['level'] = p['fix_b']['level']
        f['level_label'] = p['fix_b']['level_label']
    to_control(rep, plant)
    return plans


def plan_text(plans):
    out = []
    for i, p in enumerate(plans, 1):
        out.append(f'\n[{i}] {p["summary"]}')
        out.append('  A 把線改回：')
        out += [f'     {n}. {s}' for n, s in enumerate(p['fix_a']['steps'], 1)]
        b = p['fix_b']
        if not b['available']:
            out.append(f'  B 軟體配合現況：不可行 —— {b["reason"]}')
            continue
        out.append(f'  B 軟體配合現況（整體：{b["level_label"]}）：')
        for n, s in enumerate(b['steps'], 1):
            tag = '（人工）' if s['manual'] else ''
            out.append(f'     {n}. [{s["level_label"]}]{tag} {s["desc"]}')
    return '\n'.join(out) if out else '接線都和宣告一致，沒有要修的。'


