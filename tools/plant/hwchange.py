"""hwchange.py — 換硬體偵測（detect-changes）與復原 plan。

拿 plant.json 宣告的 MAC / 序號 / 型號，比對現場觀測（同一份 wiring 觀測）：
  新相機 / 新 iPORT   宣告的那台 MAC 不見了，同一個位置（交換機同一埠、同一個網口、或同名）出現一台沒見過的
  新網卡             宣告的 MAC 變了（同介面名），或宣告的介面不見、多出一張沒宣告的（介面名變了）
  新交換機           機身序號和宣告不同

復原 plan 的格式和 fixplan 一樣（A / B，每步標動作等級），apply 共用：
  新相機   停取像 → 寫回名稱 CCDnn + IP（cam_provision / iport_provision）→ 開取像 → 寫回 cam_config 的曝光 / 增益
           （SET_CAM_PARAMS）→ 更新 cam_map 的 MAC（SET_CAM_MAP）→ 宣告檔換 MAC / 序號
  新網卡   依 plant.json 重建設定：卡上已有 NetworkManager 連線 → NETSET 試套用；沒有 → 列 nmcli 指令給工程師
  新交換機 只產生「從備份還原設定」的步驟，全部標「影響生產」、人工執行
宣告檔沒填 MAC / 序號的，偵測不到「換過」→ 先用 detect-changes --learn --yes 從現場補基準。
"""
from model import norm_mac
from fixplan import LEVELS, max_level, step, _verify_link, _main_addr, _ip
from wiring import VIRTUAL_PREFIX


def _kind_of(model_kind, model=''):
    if model_kind == 'iport' or 'iport' in (model or '').lower() or 'pleora' in (model or '').lower():
        return 'iport'
    return 'camera'


def detect(plant, obs, include_missing=False):
    out = []
    out += _detect_cameras(plant, obs, include_missing)
    out += _detect_nics(plant, obs)
    out += _detect_switches(plant, obs)
    return out


def _detect_cameras(plant, obs, include_missing):
    if not plant.profiles:
        return []
    known = set()
    for prof in plant.profiles:
        for c in plant.data['cameras'][prof]:
            if c.get('mac'):
                known.add(norm_mac(c['mac']))
    seen = {}
    for c in obs.get('cameras', []):
        if c.get('mac'):
            seen.setdefault(c['mac'], c)
    sw_loc = {}
    for sid, s in obs.get('switches', {}).items():
        for m, p in (s.get('macs') or {}).items():
            sw_loc[norm_mac(m)] = (sid, p)
    unknown = {m: c for m, c in seen.items() if m not in known}
    used, out = set(), []

    def rec(cam, change, new=None):
        r = {'kind': _kind_of(cam.get('kind')), 'id': cam['id'], 'change': change,
             'old_serial': cam.get('serial', ''), 'new_serial': (new or {}).get('serial', ''),
             'old_mac': norm_mac(cam.get('mac', '')), 'new_mac': (new or {}).get('mac', ''),
             'host': (new or {}).get('host') or (cam.get('link') or {}).get('host'),
             'iface': (new or {}).get('iface'), 'ip_now': (new or {}).get('ip', ''),
             'model': (new or {}).get('model', '')}
        return r

    missing = []
    for cam in plant.cameras:
        mac = norm_mac(cam.get('mac', ''))
        link = cam.get('link') or {}
        if not mac:
            # 宣告沒 MAC：只能靠「同名但序號不同」認（已有人先設好名稱的新相機）
            byname = [c for c in seen.values() if c.get('id') == cam['id']]
            if byname and cam.get('serial') and byname[0].get('serial') and byname[0]['serial'] != cam['serial']:
                out.append(rec(cam, 'serial_changed', byname[0]))
                used.add(byname[0]['mac'])
            continue
        if mac in seen or mac in sw_loc:
            continue
        cand = None
        if link.get('port'):
            for m, loc in sw_loc.items():
                if loc == (link.get('switch'), link['port']) and m in unknown:
                    cand = unknown[m]
        if cand is None and link.get('iface'):
            cand = next((c for c in unknown.values() if (c.get('host'), c.get('iface')) == (link.get('host'),
                                                                                             link['iface'])), None)
        if cand is None:
            cand = next((c for c in unknown.values() if c.get('id') == cam['id']), None)
        if cand is not None and cand['mac'] not in used:
            used.add(cand['mac'])
            out.append(rec(cam, 'serial_changed', cand))
        else:
            missing.append(cam)
    # 位置對不上的：同一台主機只缺一台、只多一台同型號 → 就是它
    for cam in list(missing):
        host = (cam.get('link') or {}).get('host')
        k = _kind_of(cam.get('kind'))
        same_missing = [c for c in missing if (c.get('link') or {}).get('host') == host and _kind_of(c.get('kind')) == k]
        cands = [c for m, c in unknown.items() if m not in used and c.get('host') == host
                 and _kind_of(c.get('kind'), c.get('model')) == k]
        if len(same_missing) == 1 and len(cands) == 1:
            used.add(cands[0]['mac'])
            out.append(rec(cam, 'serial_changed', cands[0]))
            missing.remove(cam)
    if include_missing:
        out += [rec(c, 'missing') for c in missing]
    for m, c in unknown.items():
        if m in used:
            continue
        out.append({'kind': _kind_of(c.get('kind'), c.get('model')), 'id': c.get('id') or '', 'change': 'new',
                    'old_serial': '', 'new_serial': c.get('serial', ''), 'old_mac': '', 'new_mac': m,
                    'host': c.get('host'), 'iface': c.get('iface'), 'ip_now': c.get('ip', ''),
                    'model': c.get('model', '')})
    return out


def _detect_nics(plant, obs):
    out = []
    declared_macs = {norm_mac(n['mac']) for h in plant.hosts for n in h.get('nics', []) if n.get('mac')}
    for h in plant.hosts:
        rec = obs.get('hosts', {}).get(h['name'])
        if not rec or not rec.get('reachable') or rec.get('source') == 'agent' and not rec.get('ifaces'):
            continue
        ifs = rec.get('ifaces', {})
        declared = {n['iface'] for n in h.get('nics', [])}
        spare = [i for i, st in sorted(ifs.items()) if i not in declared and not i.startswith(VIRTUAL_PREFIX)
                 and st.get('mac') not in declared_macs]
        for n in h.get('nics', []):
            want = norm_mac(n.get('mac', ''))
            st = ifs.get(n['iface'])
            if st is not None:
                if want and st.get('mac') and st['mac'] != want:
                    out.append({'kind': 'nic', 'id': f'{h["name"]}/{n["iface"]}', 'change': 'serial_changed',
                                'old_serial': want, 'new_serial': st['mac'], 'host': h['name'],
                                'old_iface': n['iface'], 'new_iface': n['iface'],
                                'configured': sorted(st.get('addrs', [])) == sorted(n.get('addrs', []))})
                continue
            # 介面不見了：換卡後名稱變了（PCIe 槽位 / 型號不同）
            pick = spare if len(spare) == 1 else [i for i in spare if ifs[i].get('carrier')]
            new_if = pick[0] if len(pick) == 1 else None
            out.append({'kind': 'nic', 'id': f'{h["name"]}/{n["iface"]}', 'change': 'serial_changed',
                        'old_serial': want, 'new_serial': ifs[new_if]['mac'] if new_if else '', 'host': h['name'],
                        'old_iface': n['iface'], 'new_iface': new_if, 'configured': False,
                        'candidates': spare})
            if new_if:
                spare.remove(new_if)
    return out


def _detect_switches(plant, obs):
    out = []
    for s in plant.switches:
        o = obs.get('switches', {}).get(s['id']) or {}
        if o.get('reachable') and s.get('serial') and o.get('serial') and o['serial'] != s['serial']:
            out.append({'kind': 'switch', 'id': s['id'], 'change': 'serial_changed',
                        'old_serial': s['serial'], 'new_serial': o['serial']})
    return out


# ── 復原 plan ─────────────────────────────────────────────────────────────
def _cam_index(plant, cid):
    return ['cameras', plant.profile, {'id': cid}]


def plan_one(hw, plant, obs):
    fn = {'camera': _plan_camera, 'iport': _plan_camera, 'nic': _plan_nic, 'switch': _plan_switch}[hw['kind']]
    summary, a, t, b = fn(hw, plant, obs)
    if isinstance(b, str):
        fb = {'available': False, 'reason': b, 'steps': [], 'level': 'forbidden'}
    else:
        fb = {'available': True, 'reason': '', 'steps': b, 'level': max_level(b)}
    fb['level_label'] = LEVELS[fb['level']]
    fb['manual_steps'] = sum(1 for s in fb['steps'] if s['manual'])
    return {'id': f'new_{hw["kind"]}:{hw["id"] or hw.get("new_mac")}', 'kind': f'new_{hw["kind"]}',
            'summary': summary, 'hardware': hw, 'fix_a': {'steps': a, 'teach_steps': t}, 'fix_b': fb}


def assign(hws, plant, ccd):
    """apply --fix new_camera --ccd CCDnn：只有一台「沒對上位置的新相機」時，指定它就是宣告檔裡不見的 CCDnn。"""
    if any(h['id'] == ccd and h['change'] == 'serial_changed' for h in hws):
        return hws
    new = [h for h in hws if h['change'] == 'new' and h['kind'] in ('camera', 'iport')]
    cam = next((c for c in plant.cameras if c['id'] == ccd), None)
    if len(new) != 1 or cam is None:
        return hws
    h = dict(new[0])
    h.update(id=ccd, change='serial_changed', old_serial=cam.get('serial', ''), old_mac=norm_mac(cam.get('mac', '')))
    return [x for x in hws if x is not new[0] and x['id'] != ccd] + [h]


def plans(plant, obs, only_cameras=False, include_missing=False, ccd=None):
    out = []
    hws = detect(plant, obs, include_missing=include_missing)
    if ccd:
        hws = assign(hws, plant, ccd)
    for hw in hws:
        if only_cameras and hw['kind'] not in ('camera', 'iport'):
            continue
        if hw['change'] == 'missing':
            continue
        out.append(plan_one(hw, plant, obs))
    return out


def _plan_camera(hw, plant, obs):
    cid = hw['id']
    name = 'iPORT' if hw['kind'] == 'iport' else '相機'
    if hw['change'] == 'new':
        s = f'偵測到新{name}（MAC {hw["new_mac"]}、序號 {hw["new_serial"] or "?"}，在 {hw.get("host")} {hw.get("iface")}）'
        return s, ['確認這台要當哪一個 CCD，再用 apply --fix new_camera --ccd CCDnn 或在宣告檔指定'], [], \
            '還不知道它要當哪一台（宣告檔沒有對應的位置）→ 先在宣告檔 / Control 指定 CCD 編號'
    cam = next(c for c in plant.cameras if c['id'] == cid)
    host = hw.get('host') or (cam.get('link') or {}).get('host')
    summary = f'{cid} 換了新{name}：序號 {hw["old_serial"] or "?"} → {hw["new_serial"] or "?"}（MAC {hw["new_mac"]}）'
    a = [f'新{name}裝好、接上網路線與電源，確認 Power 燈亮', '其他交給「自動設定好」']
    ip = plant.camera_target_ip(cam)
    hdef = plant.host(host) or {}
    steps = []
    is_ccd = cid.startswith('CCD')
    grab_svc = hdef.get('role') == 'grab' and hdef.get('grab')
    if not is_ccd:
        # 調機站暫時名稱：只能寫 IP（gvcp_setip），名稱由調機工具設定
        src = _main_addr((plant.nic(host, hw.get('iface') or '') or {}))
        if not (src and ip and hw.get('iface')):
            return summary, a, [], f'{cid} 不是 CCDnn 名稱、也找不到它的網口網段 → 用「多模組一鍵取像」設定'
        steps.append(step(f'把新{name} IP 設成 {ip}', 'reversible',
                          {'type': 'cam_provision', 'tool': 'gvcp_setip', 'host': host, 'iface': hw['iface'],
                           'srcip': _ip(src), 'ip': ip, 'ccd': cid, 'target': hw['new_mac']},
                          verify=[{'type': 'ping', 'host': host, 'iface': hw['iface'], 'ip': ip}],
                          undo={'type': 'cam_provision', 'tool': 'gvcp_setip', 'host': host, 'iface': hw['iface'],
                                'srcip': _ip(src), 'ip': hw.get('ip_now') or ip, 'ccd': cid,
                                'target': hw['new_mac']}))
        steps.append(step(f'名稱 {cid} 請在「多模組一鍵取像」設定（調機站名稱不是 CCDnn，沒有 CLI 工具）', 'reversible',
                          None))
    else:
        n = int(cid[3:])
        if grab_svc:
            steps.append(step(f'停 {host} 取像（設定相機時不能被開著）', 'production',
                              {'type': 'service', 'host': host, 'unit': 'cfaoi-grab', 'op': 'stop'},
                              undo={'type': 'service', 'host': host, 'unit': 'cfaoi-grab', 'op': 'start'}))
        tool = 'iport_provision' if hw['kind'] == 'iport' else 'cam_provision'
        target = hw['new_mac'] if tool == 'iport_provision' else hw['new_serial']
        steps.append(step(f'寫回名稱 {cid} + IP {ip}（{tool}）', 'production',
                          {'type': 'cam_provision', 'tool': tool, 'host': host, 'target': target, 'ccd': cid, 'ip': ip},
                          verify=[{'type': 'cam', 'host': host, 'id': cid, 'ip': ip}]))
        if grab_svc:
            steps.append(step(f'開 {host} 取像', 'production',
                              {'type': 'service', 'host': host, 'unit': 'cfaoi-grab', 'op': 'start'}))
            steps.append(step(f'寫回 cam_config 的曝光 / 增益（cam_id {n}，SET_CAM_PARAMS）', 'production',
                              {'type': 'cam_params_restore', 'host': host, 'cam_id': n}))
            if hw.get('old_mac'):
                steps.append(step(f'cam_map：cam_id {n} 的 MAC {hw["old_mac"]} → {hw["new_mac"]}（SET_CAM_MAP，有這筆才改）',
                                  'production',
                                  {'type': 'cam_map_update', 'host': host, 'cam_id': n, 'old_mac': hw['old_mac'],
                                   'new_mac': hw['new_mac'], 'ccd': cid}))
    steps.append(step(f'宣告檔：{cid} 的 MAC / 序號換成新的', 'reversible',
                      {'type': 'plant_set_many', 'sets': [[_cam_index(plant, cid) + ['mac'], hw['new_mac']],
                                                          [_cam_index(plant, cid) + ['serial'], hw['new_serial']]]},
                      verify=[{'type': 'cam', 'host': host, 'id': cid, 'ip': ip}] if is_ccd else []))
    return summary, a, [], steps


def _nmcli_add(iface, nic):
    name = f'cf-{iface}'
    cmd = (f'nmcli con add type ethernet ifname {iface} con-name {name} ipv4.method manual '
           f'ipv4.addresses {",".join(nic.get("addrs", []))} ipv6.method link-local '
           f'802-3-ethernet.mtu {nic.get("mtu", 1500)} && nmcli con up {name}')
    return cmd


def _plan_nic(hw, plant, obs):
    host, old, new = hw['host'], hw['old_iface'], hw.get('new_iface')
    nic = plant.nic(host, old) or {}
    summary = (f'{host} 換了網卡：{old}' + (f' → {new}' if new and new != old else '') +
               f'（MAC {hw["old_serial"] or "?"} → {hw["new_serial"] or "?"}）')
    a = [f'確認新網卡裝好、{nic.get("use")} 那條線插在新卡上（原本 {old} 的位置）']
    if not new:
        cands = '、'.join(hw.get('candidates') or []) or '沒有'
        return summary, a, [], f'{host} 找不到 {old}，候選的新介面：{cands} → 無法確定是哪一張，請工程師指定'
    peer = nic.get('peer') if isinstance(nic.get('peer'), dict) else None
    peer_ip = _ip(_main_addr(plant.nic(peer['host'], peer.get('iface')) or {})) if peer and peer.get('iface') else None
    steps = []
    if not hw.get('configured'):
        steps.append(step(f'{host} {new} 套用 {old} 的設定 {",".join(nic.get("addrs", []))} MTU {nic.get("mtu")}'
                          '（卡上已有 NetworkManager 連線才行；NETSET 試套用）', 'reversible',
                          {'type': 'netset', 'host': host, 'iface': new, 'ipv4': nic.get('addrs', []),
                           'mtu': nic.get('mtu'), 'fallback_manual': _nmcli_add(new, nic)},
                          verify=_verify_link(plant, host, old, peer_ip, rdma=nic.get('use') == 'rdma')
                          if new == old else [{'type': 'link', 'host': host, 'iface': new}],
                          undo=None))
        steps.append(step(f'若上一步回「沒有作用中的 NetworkManager 連線」→ 工程師在 {host} 本機執行：'
                          f'{_nmcli_add(new, nic)}', 'reversible', None))
    sets = [[['hosts', {'name': host}, 'nics', {'iface': old}, 'mac'], hw['new_serial']]]
    if new != old:
        steps.append(step(f'宣告檔：{host} 的 {old} 改名 {new}（含相機、對端引用）、MAC 換新', 'reversible',
                          {'type': 'plant_rename_nic', 'host': host, 'old': old, 'new': new, 'mac': hw['new_serial']}))
    else:
        steps.append(step(f'宣告檔：{host} {old} 的 MAC 換成 {hw["new_serial"]}', 'reversible',
                          {'type': 'plant_set_many', 'sets': sets}))
    return summary, a, [], steps


def _plan_switch(hw, plant, obs):
    sw = plant.switch(hw['id']) or {}
    summary = f'交換機 {hw["id"]} 換了一台（序號 {hw["old_serial"]} → {hw["new_serial"]}）'
    a = ['所有線照原本的埠插回新交換機（相機埠任一皆可，Grab 上行插 100G 埠）', '交換機 Power 燈亮']
    b = [step(f'確認新交換機 console 可連、型號與序號（plantctl show --layer switch）', 'readonly', None),
         step(f'從備份還原設定：{sw.get("config_backup") or "cfaoi_triage.py --save-baseline 存的 switch_cfg"}；'
              '相機埠 speed 1000 + stp edged-port、上行 100G、jumbo（見 docs/troubleshooting_線上異常處理.md「交換機更換」）'
              '→ save force', 'production', None),
         step(f'宣告檔 switches[{hw["id"]}].serial 改成 {hw["new_serial"]}（確認還原完成後）', 'production', None),
         step('重跑 plantctl check --layer wiring，全部一致才算恢復', 'readonly', None)]
    return summary, a, [], b


def learn(plant, obs):
    """把現場 MAC / 序號補進宣告檔空白欄位（只補空的，不覆蓋）。回 [(路徑, 值)]。"""
    sets = []
    for h in plant.hosts:
        rec = obs.get('hosts', {}).get(h['name']) or {}
        for n in h.get('nics', []):
            st = (rec.get('ifaces') or {}).get(n['iface'])
            if st and st.get('mac') and not n.get('mac'):
                sets.append([['hosts', {'name': h['name']}, 'nics', {'iface': n['iface']}, 'mac'], st['mac']])
    for s in plant.switches:
        o = obs.get('switches', {}).get(s['id']) or {}
        if o.get('serial') and not s.get('serial'):
            sets.append([['switches', {'id': s['id']}, 'serial'], o['serial']])
    if plant.profiles:
        by_id = {c.get('id'): c for c in obs.get('cameras', []) if c.get('id')}
        for c in plant.cameras:
            got = by_id.get(c['id'])
            if not got:
                continue
            if not c.get('mac') and got.get('mac'):
                sets.append([_cam_index(plant, c['id']) + ['mac'], got['mac']])
            if not c.get('serial') and got.get('serial'):
                sets.append([_cam_index(plant, c['id']) + ['serial'], got['serial']])
    return sets


