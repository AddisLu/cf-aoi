"""actual.py — 掃出三層的「實際狀態」，拿去和 plant.json 的宣告對帳。

只用標準庫；相機探索重用 tools/cam_align/gvcp_discover.py，交換器重用 tools/triage/switch_console.py，
所以這裡不重寫任何協定。

遠端主機（例如在 UpGrab 上查 DownGrab）走 ssh：plant.json 的 host 加一行 "ssh": "user@192.168.4.3"。
"""
import json
import subprocess
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / 'tools' / 'cam_align'))
sys.path.insert(0, str(REPO / 'tools' / 'triage'))


class ActualError(Exception):
    pass


def _run(cmd, ssh=None, timeout=25):
    """跑一行指令，必要時經 ssh。回傳 (rc, stdout)。"""
    argv = ['ssh', '-o', 'BatchMode=yes', '-o', 'ConnectTimeout=5', ssh, cmd] if ssh else ['bash', '-c', cmd]
    try:
        p = subprocess.run(argv, capture_output=True, text=True, timeout=timeout)
        return p.returncode, p.stdout
    except (OSError, subprocess.SubprocessError) as e:
        return 1, f'{e}'


# ── 主機層 ────────────────────────────────────────────────────────────────
def host_state(ssh=None):
    """{iface: {addrs:[cidr], mtu:int, up:bool, carrier:bool, mac:str}}"""
    rc, out = _run('ip -j addr show', ssh=ssh)
    if rc != 0:
        raise ActualError(f'讀不到網卡狀態：{out.strip()[:200]}')
    try:
        links = json.loads(out)
    except ValueError as e:
        raise ActualError(f'ip -j addr 回的不是 JSON：{e}')

    state = {}
    for l in links:
        name = l.get('ifname')
        if not name or name == 'lo':
            continue
        addrs = [f"{a['local']}/{a['prefixlen']}"
                 for a in l.get('addr_info', [])
                 if a.get('family') == 'inet']
        state[name] = {
            'addrs': addrs,
            'mtu': l.get('mtu'),
            'up': 'UP' in (l.get('flags') or []),
            'carrier': l.get('operstate') == 'UP',
            'mac': (l.get('address') or '').lower(),
        }
    return state


def rx_rings(ifaces, ssh=None):
    """{iface: rx} — 讀 ethtool -g 的 current。拿不到就留 None（不是錯誤）。"""
    out = {}
    for i in ifaces:
        rc, txt = _run(f'ethtool -g {i} 2>/dev/null', ssh=ssh, timeout=10)
        cur, seen_current = None, False
        for line in txt.splitlines():
            if 'Current hardware settings' in line:
                seen_current = True
            elif seen_current and line.strip().startswith('RX:'):
                try:
                    cur = int(line.split(':', 1)[1].strip())
                except ValueError:
                    pass
                break
        out[i] = cur
    return out


# ── 相機層 ────────────────────────────────────────────────────────────────
def camera_state(ssh=None):
    """[{id, mac, ip, model, serial, iface}] — GVCP 廣播探索。

    遠端走 ssh 時直接叫對方的 gvcp_discover.py --json。
    """
    if ssh:
        rc, out = _run(f'cd {REPO} && python3 tools/cam_align/gvcp_discover.py --json', ssh=ssh, timeout=90)
        if rc != 0:
            raise ActualError(f'遠端相機探索失敗：{out.strip()[:300]}')
        try:
            return json.loads(out)
        except ValueError as e:
            raise ActualError(f'遠端相機探索沒有回 JSON（對方版本可能沒有 --json）：{e}')

    import gvcp_discover as gd
    found = []
    for ifname, srcip in gd.local_ifaces():
        try:
            devs = gd.discover(ifname, srcip)
        except OSError:
            continue
        for ip, d in (devs or {}).items():
            # 名稱以暫存器為準：iPORT 的廣播回應會把 CCD53 回成 5DCC（每 4 bytes 反過來）
            real = gd.true_user_id(ifname, srcip, d.get('ip') or ip) if hasattr(gd, 'true_user_id') else None
            found.append({
                'id': real or d.get('user_id') or '',
                'mac': (d.get('mac') or '').lower(),
                'ip': d.get('ip') or ip,
                'model': d.get('model') or '',
                'serial': d.get('serial') or '',
                'iface': ifname,
            })
    # 同一台相機可能從多張網卡都看得到 → 以 MAC 去重，留第一筆
    uniq = {}
    for f in found:
        uniq.setdefault(f['mac'] or f['ip'], f)
    return sorted(uniq.values(), key=lambda c: (c['id'], c['ip']))


# ── 交換器層 ──────────────────────────────────────────────────────────────
def switch_state(sw):
    """{ports: {名稱: {link, speed, desc}}, macs: {mac: port}, name: str}"""
    from drivers import get_driver
    drv = get_driver(sw)
    with drv.open() as s:
        st = {'name': s.name, 'ports': s.ports(), 'macs': s.macs()}
        if hasattr(s, 'serial'):                   # 換交換機偵測（detect-changes）用
            try:
                st['serial'] = s.serial()
            except Exception:                      # noqa: BLE001 — 讀不到序號不影響對帳
                st['serial'] = ''
        return st
