"""applier.py — 執行 plan 的 B 方案（軟體配合現況）。預設 dry-run，要 --yes 才真的動。

規則：
  - 只呼叫既有工具：網卡 = 節點代理 NETSET（試套用 → 驗證 → confirm；驗證失敗 → rollback）、
    送圖路由 = 代理 ROUTES、取像服務 = 代理 SERVICE、相機 = grab/build/cam_provision / iport_provision、
    tools/cam_align/gvcp_setip.py；宣告檔直接寫 plant.json（留 .bak）。這裡不重寫它們的功能。
  - 每一步做完就驗證（link / ping / MTU ping -M do / RDMA 埠狀態 / 相機列舉）；失敗 → 這一步還原，
    前面已完成的步驟照相反順序還原。
  - 影響生產的步驟要另外加 --allow-production；人工步驟（manual）不執行，列在結果裡。
  - 宣告檔的修改延到最後：全部步驟都過了才寫，寫之前再跑一次 lint。
  - 每次執行（含失敗）都寫一筆紀錄（JSON Lines）：時間、情境、修法、每步結果、驗證結果。

Executor 把「怎麼跑指令 / 怎麼叫代理」包起來，離線測試換成假的。
"""
import fixplan
import copy
import json
import os
import shlex
import time
from pathlib import Path

from model import Plant

DEFAULT_LOG = os.environ.get('PLANT_APPLY_LOG', os.path.expanduser('~/cfaoi_output/plant_apply_log.jsonl'))


class Executor:
    """真的執行：本機直接跑、別台走 plant.json 的 ssh；代理走 plant.json 的 agent（host:8300）。"""

    def __init__(self, plant, local_name, run=None, agent=None, sleep=time.sleep):
        import actual
        import wiring
        self.plant, self.local = plant, local_name
        self._run = run or actual._run
        self._agent = agent or wiring.agent_call
        self.sleep = sleep
        self.repo = str(actual.REPO)

    def host_repo(self, host):
        return (self.plant.host(host) or {}).get('repo') or ('~/Addis/cf-aoi' if host != self.local else self.repo)

    def run(self, host, cmd, timeout=60):
        if host == self.local:
            return self._run(cmd, timeout=timeout)
        ssh = (self.plant.host(host) or {}).get('ssh')
        if not ssh:
            return 1, f'沒辦法在 {host} 執行指令（宣告檔沒有 ssh 欄位）'
        return self._run(cmd, ssh=ssh, timeout=timeout)

    def agent(self, host, cmd, params=None, timeout=60):
        import wiring
        h = self.plant.host(host) or {}
        if not wiring.agent_addrs(h):
            raise RuntimeError(f'{host} 沒有節點代理位址（宣告檔 agent / agent_alt 欄位）')
        return wiring.agent_any(h, self._agent, cmd, params or {}, timeout=timeout)[1]

    def grab(self, host, cmd, params=None, timeout=60):
        """Grab 控制埠（8100）：SET_CAM_PARAMS / SET_CAM_MAP。回整個回應。"""
        import wiring
        gp = (self.plant.host(host) or {}).get('grab')
        if not gp:
            raise RuntimeError(f'{host} 沒有 Grab 控制埠位址（宣告檔 grab 欄位）')
        return wiring.line_json_call(gp, cmd, params or {}, timeout=timeout)


# ── 驗證 ──────────────────────────────────────────────────────────────────
def _q(s):
    return shlex.quote(str(s))


def verify_one(ex, v, tries=3, wait=2.0):
    """回 {'type', 'ok', 'detail'}。link / 相機要等一下才會好 → 重試幾次。"""
    t, host = v['type'], v.get('host')
    last = ''
    for i in range(tries):
        try:
            ok, last = _verify_once(ex, v)
        except Exception as e:                         # noqa: BLE001
            ok, last = False, str(e)[:200]
        if ok:
            return {'type': t, 'host': host, 'ok': True, 'detail': last}
        if i + 1 < tries:
            ex.sleep(wait)
    return {'type': t, 'host': host, 'ok': False, 'detail': last}


def _verify_once(ex, v):
    t, host, iface = v['type'], v.get('host'), v.get('iface')
    if t == 'link':
        rc, out = ex.run(host, f'cat /sys/class/net/{_q(iface)}/carrier', timeout=10)
        return rc == 0 and out.strip() == '1', f'{host} {iface} carrier={out.strip() or "?"}'
    if t == 'ping':
        rc, out = ex.run(host, f'ping -n -q -c 3 -W 1 -I {_q(iface)} {_q(v["ip"])}', timeout=15)
        return rc == 0, f'{host} {iface} ping {v["ip"]} ' + ('通' if rc == 0 else '不通')
    if t == 'mtu':
        rc, out = ex.run(host, f'ping -n -q -c 2 -W 1 -M do -s {int(v["size"])} -I {_q(iface)} {_q(v["ip"])}', timeout=15)
        return rc == 0, f'{host} {iface} 不分段 {v["size"]} bytes → {v["ip"]} ' + ('通' if rc == 0 else '不通（MTU 不一致？）')
    if t == 'rdma':
        rc, out = ex.run(host, 'rdma link show 2>/dev/null || ibv_devinfo 2>/dev/null', timeout=15)
        for line in out.splitlines():
            if f'netdev {iface}' in line:
                ok = 'state ACTIVE' in line
                return ok, f'{host} {iface} RDMA 埠 ' + ('ACTIVE' if ok else line.strip()[:80])
        return False, f'{host} {iface} 找不到對應的 RDMA 裝置（rdma link show）'
    if t in ('cam', 'cam_any'):
        devs = ex.agent(host, 'CAMNET', {'action': 'discover'}, timeout=90).get('devices', [])
        for d in devs:
            if t == 'cam_any' and d.get('iface') == iface:
                return True, f'{host} {iface} 看得到相機 {d.get("user_id") or d.get("mac")}'
            if t == 'cam' and d.get('user_id') == v['id'] and (not v.get('ip') or d.get('ip') == v['ip']) \
                    and (not v.get('iface') or d.get('iface') == v['iface']):
                return True, f'{host} 列舉到 {v["id"]}（{d.get("ip")}，{d.get("iface")}）'
        return False, f'{host} 列舉不到 ' + (v.get('id') or f'{iface} 上的相機')
    return False, f'不認得的驗證：{t}'


def run_verify(ex, vs):
    res = [verify_one(ex, v) for v in vs]
    return all(r['ok'] for r in res), res


# ── 各種動作 ──────────────────────────────────────────────────────────────
def _netset(ex, a, verify):
    """試套用 → 驗證 → confirm；驗證失敗 → rollback（代理自己也會在 120 秒後自動還原）。"""
    params = {'action': 'set', 'iface': a['iface'], 'ipv4': a['ipv4'], 'apply': True, 'rollback_s': 120}
    if a.get('mtu'):
        params['mtu'] = a['mtu']
    r = ex.agent(a['host'], 'NETSET', params)
    token = r.get('token')
    ok, vres = run_verify(ex, verify)
    if ok:
        ex.agent(a['host'], 'NETSET', {'action': 'confirm', 'token': token})
        return True, f'{a["host"]} {a["iface"]} → {",".join(a["ipv4"])} 已確認保留', vres
    try:
        ex.agent(a['host'], 'NETSET', {'action': 'rollback', 'token': token})
        note = '驗證沒過 → 已還原'
    except Exception as e:                             # noqa: BLE001
        note = f'驗證沒過，送還原失敗（代理 120 秒後仍會自動還原）：{e}'
    return False, f'{a["host"]} {a["iface"]} {note}', vres


def _cam_cmd(ex, a):
    host = a['host']
    repo = ex.host_repo(host)
    if a['tool'] == 'gvcp_setip':
        return (f'cd {repo} && python3 tools/cam_align/gvcp_setip.py {_q(a["iface"])} {_q(a["srcip"])} '
                f'{_q(a["ip"])} --persist')
    return f'cd {repo} && grab/build/{a["tool"]} set {_q(a["target"])} {_q(a["ccd"])} {_q(a["ip"])}'


def _do(ex, a):
    """執行一個非 NETSET 動作 → (ok, detail)。"""
    t = a['type']
    if t == 'cam_provision':
        rc, out = ex.run(a['host'], _cam_cmd(ex, a), timeout=120)
        return rc == 0, (out.strip().splitlines() or [''])[-1][:200]
    if t == 'routes_swap':
        cur = ex.agent(a['host'], 'ROUTES', {'action': 'get'})
        if cur.get('grab_uses_file') is False:
            return False, f'{a["host"]} 的 Grab 沒有帶 --rdma-dest-map（改路由檔不會生效）→ 改 /etc/default/cfaoi-grab 的 RDMA_DEST'
        m = cur.get('map') or {}
        new = swap_dests(m, a['swap'])
        if not m:
            return False, f'{a["host"]} 沒有路由檔 → 改 /etc/default/cfaoi-grab 的 RDMA_DEST（人工）'
        ex.agent(a['host'], 'ROUTES', {'action': 'set', 'map': new})
        return True, f'{a["host"]} 路由目的地互換'
    if t == 'service':
        ex.agent(a['host'], 'SERVICE', {'unit': a['unit'], 'action': a['op']})
        return True, f'{a["host"]} {a["unit"]} {a["op"]}'
    if t == 'cam_params_restore':
        # Grab 開相機後，把 cam_config.json 裡這台的曝光 / 增益寫回相機（SET_CAM_PARAMS 本身也會存回 cam_config）
        rc, out = ex.run(a['host'], f'cat {ex.host_repo(a["host"])}/grab/cam_config.json', timeout=10)
        try:
            cfg = json.loads(out) if rc == 0 else {}
        except ValueError:
            cfg = {}
        e = next((c for c in cfg.get('cameras', []) if c.get('cam_id') == a['cam_id']), None)
        if e is None:
            return True, f'cam_config 沒有 cam_id {a["cam_id"]} 的條目 → 用相機預設值'
        ex.grab(a['host'], 'SET_CAM_PARAMS', {'cam_id': a['cam_id'], 'exposure_us': e['exposure_us'],
                                              'gain_raw': e['gain_raw']})
        return True, f'cam_id {a["cam_id"]} 曝光 {e["exposure_us"]} µs、增益 {e["gain_raw"]} 已寫回'
    if t == 'cam_map_update':
        rc, out = ex.run(a['host'], f'cat {ex.host_repo(a["host"])}/grab/cam_map.json', timeout=10)
        try:
            entries = (json.loads(out) if rc == 0 else {}).get('cameras', [])
        except ValueError:
            entries = []
        hit = [e for e in entries if e.get('cam_id') == a['cam_id']
               or str(e.get('mac', '')).lower().replace('-', ':') == a['old_mac']]
        if not hit:
            return True, 'cam_map 沒有這台（身分靠相機名稱 CCDnn）→ 不用改'
        for e in hit:
            e['mac'] = a['new_mac']
        ex.grab(a['host'], 'SET_CAM_MAP', {'entries': entries})
        return True, f'cam_map cam_id {a["cam_id"]} → {a["new_mac"]}'
    if t == 'service_many':
        for h in a['hosts']:
            ex.agent(h, 'SERVICE', {'unit': a['unit'], 'action': a['op']})
        return True, f'{"、".join(a["hosts"])} {a["unit"]} {a["op"]}'
    return False, f'不認得的動作：{t}'


def swap_dests(m, swap):
    """rdma-dest-map 裡所有「IP:PORT」的 IP 照 swap 對照互換（default / cams / dests 三種寫法都處理）。"""
    def sw(dest):
        host, _, port = str(dest).rpartition(':')
        return f'{swap.get(host, host)}:{port}' if host else dest
    out = copy.deepcopy(m)
    if 'default' in out:
        out['default'] = sw(out['default'])
    if isinstance(out.get('cams'), dict):
        out['cams'] = {k: sw(v) for k, v in out['cams'].items()}
    if isinstance(out.get('dests'), dict):
        out['dests'] = {sw(k): v for k, v in out['dests'].items()}
    return out


# ── 宣告檔修改 ────────────────────────────────────────────────────────────
def _select(lst, sel):
    k, v = next(iter(sel.items()))
    for x in lst:
        if x.get(k) == v:
            return x
    raise KeyError(f'找不到 {k}={v}')


def _set_path(data, path, value):
    cur = data
    for i, p in enumerate(path):
        last = i == len(path) - 1
        if isinstance(p, dict):
            cur = _select(cur, p)
            continue
        if last:
            if value is None:
                cur.pop(p, None)
            else:
                cur[p] = value
        else:
            cur = cur.setdefault(p, {})


def apply_plant_ops(data, ops):
    """回改好的新 dict（不動原本的）。"""
    d = copy.deepcopy(data)
    for a in ops:
        t = a['type']
        if t == 'plant_set':
            _set_path(d, a['path'], a['value'])
        elif t == 'plant_set_many':
            for path, value in a['sets']:
                _set_path(d, path, value)
        elif t == 'plant_swap_nics':
            _swap_nic_names(d, a['host'], a['a'], a['b'])
        elif t == 'plant_rdma_swap':
            _rdma_swap(d, a['a'], a['b'])
        elif t == 'plant_rename_nic':
            _rename_nic(d, a['host'], a['old'], a['new'], a.get('mac'))
        else:
            raise ValueError(f'不認得的宣告檔動作：{t}')
    return d


def _swap_nic_names(d, host, x, y):
    """兩張網卡的設定互換 = 宣告檔裡兩筆的 iface 名稱對調，連同所有指到它們的引用。"""
    h = _select(d['hosts'], {'name': host})
    nx, ny = _select(h['nics'], {'iface': x}), _select(h['nics'], {'iface': y})
    nx['iface'], ny['iface'] = y, x
    ren = {x: y, y: x}
    for hh in d['hosts']:
        for n in hh.get('nics', []):
            p = n.get('peer')
            if isinstance(p, dict) and p.get('host') == host and p.get('iface') in ren:
                p['iface'] = ren[p['iface']]
    for prof, cams in d.get('cameras', {}).items():
        if not isinstance(cams, list):
            continue
        for c in cams:
            l = c.get('link') or {}
            if l.get('host') == host and l.get('iface') in ren:
                l['iface'] = ren[l['iface']]


def _rename_nic(d, host, old, new, mac=None):
    """換卡後介面名稱變了：宣告檔那張卡改名（含相機、對端引用），MAC 換新。"""
    n = _select(_select(d['hosts'], {'name': host})['nics'], {'iface': old})
    n['iface'] = new
    if mac:
        n['mac'] = mac
    for hh in d['hosts']:
        for x in hh.get('nics', []):
            p = x.get('peer')
            if isinstance(p, dict) and p.get('host') == host and p.get('iface') == old:
                p['iface'] = new
    for cams in d.get('cameras', {}).values():
        if isinstance(cams, list):
            for c in cams:
                l = c.get('link') or {}
                if l.get('host') == host and l.get('iface') == old:
                    l['iface'] = new


def _rdma_swap(d, a, b):
    """兩台 Grab 的 RDMA 網卡：位址與對端互換（線沒動，改設定配合）。"""
    na = _select(_select(d['hosts'], {'name': a[0]})['nics'], {'iface': a[1]})
    nb = _select(_select(d['hosts'], {'name': b[0]})['nics'], {'iface': b[1]})
    na['addrs'], nb['addrs'] = nb['addrs'], na['addrs']
    na['peer'], nb['peer'] = nb.get('peer'), na.get('peer')
    for nic, me in ((na, a), (nb, b)):
        p = nic.get('peer')
        if isinstance(p, dict) and p.get('iface'):
            sp = _select(_select(d['hosts'], {'name': p['host']})['nics'], {'iface': p['iface']})
            sp['peer'] = {'host': me[0], 'iface': me[1]}


def write_plant(path, data):
    path = Path(path)
    if path.exists():
        path.with_suffix(path.suffix + '.bak').write_text(path.read_text(encoding='utf-8'), encoding='utf-8')
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')


# ── 主流程 ────────────────────────────────────────────────────────────────
def apply_plans(plant, plans, ex, yes=False, allow_production=False, only=None, log_path=DEFAULT_LOG,
                plant_path=None, now=time.time):
    """回 Control 要的 {ok, rolled_back, message, verify:{ok, note}} + 細節 items[]。"""
    items, all_ops, verify_all = [], [], []
    rolled_back = failed = False
    targets = [p for p in plans if not only or p['id'] in only or p['kind'] in only
               or any(o in p['id'] for o in only)]
    for p in targets:
        b = p['fix_b']
        it = {'id': p['id'], 'kind': p['kind'], 'summary': p['summary'], 'fix': 'B', 'level': b['level'],
              'status': '', 'steps': [], 'manual_pending': []}
        items.append(it)
        if not b['available']:
            it['status'] = 'not_available'
            it['note'] = b['reason']
            continue
        need_prod = fixplan.ORDER.index(b['level']) >= fixplan.ORDER.index('production') and not allow_production
        if not yes:
            it['status'] = 'dry_run'
            it['steps'] = [{'desc': s['desc'], 'level': s['level'], 'manual': s['manual'], 'status': 'dry_run'}
                           for s in b['steps']]
            if any(s['level'] == 'forbidden' for s in b['steps']):
                it['note'] = '含「禁止自動」的步驟 → 真的執行時整個方案不會自動跑，只能照步驟人工處理'
            elif need_prod:
                it['note'] = '真的執行時要加 --allow-production（含「影響生產」的步驟）'
            continue
        # 含 forbidden 步驟 → 整個方案不自動執行（dry-run 仍列出步驟給人看，覆核 F）
        if any(s['level'] == 'forbidden' for s in b['steps']):
            it['status'] = 'blocked'
            it['steps'] = [{'desc': s['desc'], 'level': s['level'], 'manual': True, 'status': 'manual'} for s in b['steps']]
            it['note'] = '方案含「禁止自動」的步驟 → 整個方案不自動執行，請照步驟人工處理'
            continue
        if need_prod:
            it['status'] = 'blocked'
            it['note'] = '含「影響生產」的步驟 → 要加 --allow-production（請在兩片之間、停線時做）'
            continue
        done, ops = [], []
        for s in b['steps']:
            a = s['action']
            rec = {'desc': s['desc'], 'level': s['level'], 'status': '', 'detail': '', 'verify': []}
            it['steps'].append(rec)
            if s['manual']:
                rec['status'] = 'manual'
                it['manual_pending'].append(s['desc'])
                continue
            if a['type'].startswith('plant_'):
                # 宣告檔最後一起寫；這一步附的驗證（例：相機還列舉得到）現在就跑，沒過就不寫
                ok, vres = run_verify(ex, s['verify']) if s['verify'] else (True, [])
                verify_all += vres
                rec.update(status='deferred' if ok else 'failed', verify=vres,
                           detail='' if ok else '驗證沒過 → 不改宣告檔')
                if ok:
                    ops.append(a)
                    continue
                failed = True
                it['status'] = 'rolled_back'
                it['undo'] = [_undo_rec(ex, d) for d in reversed(done) if d.get('undo')]
                rolled_back = True
                break
            if s['level'] == 'forbidden':
                rec['status'] = 'skipped'
                continue
            try:
                if a['type'] == 'netset' and a.get('fallback_manual'):
                    # 新網卡：卡上可能還沒有 NetworkManager 連線 → NETSET 會拒絕，改列 nmcli 指令給工程師
                    try:
                        ok, detail, vres = _netset(ex, a, s['verify'])
                    except Exception as e:                 # noqa: BLE001
                        rec.update(status='manual', detail=f'NETSET 不能套用（{e}）→ 改由工程師執行 nmcli')
                        it['manual_pending'].append(a['fallback_manual'])
                        continue
                elif a['type'] == 'netset':
                    ok, detail, vres = _netset(ex, a, s['verify'])
                else:
                    ok, detail = _do(ex, a)
                    vres = []
                    if ok and s['verify']:
                        ok, vres = run_verify(ex, s['verify'])
                        if not ok and s.get('undo'):
                            _undo(ex, s['undo'])
            except Exception as e:                         # noqa: BLE001
                ok, detail, vres = False, f'{type(e).__name__}: {e}', []
            rec.update(status='ok' if ok else 'failed', detail=detail, verify=vres)
            verify_all += vres
            if ok:
                done.append(s)
                continue
            failed = True
            it['status'] = 'rolled_back'
            it['undo'] = [_undo_rec(ex, d) for d in reversed(done) if d.get('undo')]
            rolled_back = rolled_back or all(u['ok'] for u in it['undo']) or not it['undo']
            break
        else:
            it['status'] = 'done' if not it['manual_pending'] else 'done_manual_pending'
            all_ops += ops

    written = False
    if yes and all_ops and not failed:
        new = apply_plant_ops(plant.data, all_ops)
        probs = Plant(new, profile=plant.profile).problems
        if probs:
            failed = True
            items.append({'id': 'plant.json', 'status': 'failed',
                          'note': '改完的宣告檔沒過 lint，沒有寫入：' + '；'.join(f'{w}: {m}' for w, m in probs)})
        elif plant_path:
            write_plant(plant_path, new)
            written = True

    ok = bool(targets) and not failed and all(i['status'] in ('done', 'done_manual_pending', 'dry_run')
                                              for i in items if i.get('id') != 'plant.json')
    v_ok = all(v['ok'] for v in verify_all)
    kinds = sorted({v['type'] for v in verify_all})
    note = (f'{len(verify_all)} 項驗證（{" / ".join(kinds)}）' + ('全部通過' if v_ok else '有沒過的')) \
        if verify_all else ('沒有執行（dry-run）' if not yes else '這次沒有需要驗證的網路 / 相機步驟')
    pending = [m for i in items for m in i.get('manual_pending', [])]
    if not targets:
        msg = '沒有要修的接線'
    elif not yes:
        msg = 'dry-run：列出會做的步驟，沒有動任何東西（加 --yes 才執行）'
    elif failed:
        msg = '有步驟失敗' + ('，已自動復原' if rolled_back else '，請工程師確認') + '：' + \
            next((s['detail'] for i in items for s in i.get('steps', []) if s.get('status') == 'failed'),
                 next((i.get('note', '') for i in items if i['status'] == 'failed'), ''))
    else:
        msg = '已完成' + ('，宣告檔已更新' if written else '') + (f'；還有 {len(pending)} 個人工步驟' if pending else '')
    blocked = [i for i in items if i['status'] in ('blocked', 'not_available')]
    if blocked and not failed:
        msg += '；' + '；'.join(f'{i["summary"]} → {i["note"]}' for i in blocked)
    result = {'ok': ok and not blocked, 'rolled_back': bool(failed and rolled_back), 'message': msg,
              'verify': {'ok': bool(verify_all) and v_ok, 'note': note},
              'dry_run': not yes, 'plant_written': written, 'items': items, 'manual_pending': pending}
    if yes and log_path:
        write_log(log_path, {'time': time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(now())),
                             'items': [{k: i.get(k) for k in ('id', 'kind', 'summary', 'fix', 'level', 'status',
                                                              'steps', 'undo', 'manual_pending', 'note')}
                                       for i in items],
                             'ok': result['ok'], 'rolled_back': result['rolled_back'], 'verify': result['verify'],
                             'plant_written': written})
    return result


def _undo(ex, a):
    if a['type'] == 'netset':
        r = ex.agent(a['host'], 'NETSET', {'action': 'set', 'iface': a['iface'], 'ipv4': a['ipv4'], 'apply': True,
                                           'rollback_s': 120} | ({'mtu': a['mtu']} if a.get('mtu') else {}))
        ex.agent(a['host'], 'NETSET', {'action': 'confirm', 'token': r.get('token')})
        return True, f'{a["host"]} {a["iface"]} 改回 {",".join(a["ipv4"])}'
    return _do(ex, a)


def _undo_rec(ex, s):
    try:
        ok, detail = _undo(ex, s['undo'])
    except Exception as e:                             # noqa: BLE001
        ok, detail = False, str(e)[:200]
    return {'desc': '還原：' + s['desc'], 'ok': ok, 'detail': detail}


def write_log(path, rec):
    try:
        p = Path(path)
        p.parent.mkdir(parents=True, exist_ok=True)
        with p.open('a', encoding='utf-8') as f:
            f.write(json.dumps(rec, ensure_ascii=False) + '\n')
    except OSError:
        pass
