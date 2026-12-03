"""csv_import.py — 把「多模組一鍵取像」寫出的紀錄匯入成 plant.json 的 cameras / hosts 段。

光學人員每次調機，SixCamTrigger 都會在
  ~/桌面/多模組一鍵取像/CCD_IP設定紀錄/
寫出 `CCD_IP紀錄_最新.csv`（相機 + 它接在哪個網口）與 `主機網口設定.csv`（網口設定）。
那兩份就是相機層與主機層的實際狀態，不要再手打一次。

只用標準庫。CSV 有 UTF-8 BOM，用 utf-8-sig 讀。
"""
import csv
import re
from pathlib import Path

DEFAULT_DIR = Path.home() / '桌面' / '多模組一鍵取像' / 'CCD_IP設定紀錄'
CAM_CSV = 'CCD_IP紀錄_最新.csv'
NIC_CSV = '主機網口設定.csv'

# CSV 欄名 → 我們要的鍵。欄名以「包含」比對，避免全形空格/括號的小差異造成整支壞掉。
CAM_COLS = {
    'id': '相機名稱', 'module': '模組', 'model': '型號', 'serial': '序號',
    'mac': 'MAC', 'ip': '相機 IP', 'mask': '子網路遮罩', 'ip_mode': 'IP 設定',
    'iface': '主機網口', 'host_addr': '主機網口 IP', 'mtu': '網口 MTU', 'rx_ring': '網口收包環',
}
NIC_COLS = {
    'iface': '網口', 'addr': 'IP/前綴', 'mtu': 'MTU', 'rx_ring': 'RX 收包環', 'camera': '接的相機',
}


class CsvError(Exception):
    pass


def norm_mac(m):
    h = re.sub(r'[^0-9a-fA-F]', '', m or '').lower()
    return ':'.join(h[i:i + 2] for i in range(0, 12, 2)) if len(h) == 12 else (m or '').strip().lower()


def _pick(row, want):
    """在 row 裡找欄名包含 want 的那一欄（容忍空白與括號差異）。"""
    for k, v in row.items():
        if k and want in k.replace(' ', '').replace('　', '') or (k and want.replace(' ', '') in k.replace(' ', '')):
            return (v or '').strip()
    return ''


def _rows(path):
    try:
        text = Path(path).read_text(encoding='utf-8-sig')
    except OSError as e:
        raise CsvError(f'讀不到 {path}：{e}')
    rows = list(csv.DictReader(text.splitlines()))
    if not rows:
        raise CsvError(f'{path} 沒有資料列')
    return rows


def _int(s, default=None):
    try:
        return int(str(s).strip())
    except (TypeError, ValueError):
        return default


def read_cameras(path):
    """CCD_IP紀錄_最新.csv → [{id, kind, serial, mac, ip, link:{iface}}, ...]（依 id 排序）"""
    out = []
    for row in _rows(path):
        cid = _pick(row, CAM_COLS['id'])
        if not cid:
            continue
        model = _pick(row, CAM_COLS['model'])
        cam = {
            'id': cid,
            'kind': 'iport' if 'L803' in model.upper() else 'basler',
            'model': model,
            'serial': _pick(row, CAM_COLS['serial']),
            'mac': norm_mac(_pick(row, CAM_COLS['mac'])),
            'ip': _pick(row, CAM_COLS['ip']),
            'link': {'iface': _pick(row, CAM_COLS['iface'])},
        }
        mod = _pick(row, CAM_COLS['module'])
        if mod:
            cam['module'] = mod
        out.append(cam)
    return sorted(out, key=lambda c: c['id'])


def read_nics(path):
    """主機網口設定.csv → [{iface, addrs:[...], mtu, rx_ring, cameras:[...]}, ...]

    同一個網口可能有多列（例 enp9s0 有 169.254 與 192.168.5 兩個位址）→ 合併。
    """
    merged = {}
    for row in _rows(path):
        iface = _pick(row, NIC_COLS['iface'])
        if not iface:
            continue
        n = merged.setdefault(iface, {'iface': iface, 'use': 'camera', 'addrs': [],
                                      'mtu': 1500, 'rx_ring': None, 'cameras': []})
        addr = _pick(row, NIC_COLS['addr'])
        if addr and addr not in n['addrs']:
            n['addrs'].append(addr)
        mtu = _int(_pick(row, NIC_COLS['mtu']))
        if mtu:
            n['mtu'] = mtu
        rx = _int(_pick(row, NIC_COLS['rx_ring']))
        if rx:
            n['rx_ring'] = rx
        cam = _pick(row, NIC_COLS['camera'])
        if cam and cam not in n['cameras']:
            n['cameras'].append(cam)
    return [merged[k] for k in sorted(merged)]


def import_dir(directory=None):
    """回傳 (cameras, nics)。directory 省略時用桌面上的預設位置。"""
    d = Path(directory or DEFAULT_DIR)
    cam_path, nic_path = d / CAM_CSV, d / NIC_CSV
    if not cam_path.exists():
        raise CsvError(f'找不到 {cam_path}（光學人員跑過「多模組一鍵取像」之後才會有）')
    cams = read_cameras(cam_path)
    nics = read_nics(nic_path) if nic_path.exists() else []
    return cams, nics


def merge_into(plant_data, host_name, profile, cameras, nics):
    """把匯入結果寫回 plant.json 的資料結構（不落地，呼叫端自己存檔）。

    相機：整個 profile 換掉，並補上 link.host。
    網卡：只更新 CSV 有提到的那幾張，其餘（rdma / control / 100G）原樣保留。
    """
    for c in cameras:
        c.setdefault('link', {})['host'] = host_name

    plant_data.setdefault('cameras', {})[profile] = cameras

    host = None
    for h in plant_data.setdefault('hosts', []):
        if h.get('name') == host_name:
            host = h
            break
    if host is None:
        host = {'name': host_name, 'role': 'grab', 'nics': []}
        plant_data['hosts'].append(host)

    by_iface = {n.get('iface'): n for n in host.setdefault('nics', [])}
    for n in nics:
        cur = by_iface.get(n['iface'])
        if cur is None:
            host['nics'].append({k: v for k, v in n.items() if k != 'cameras'})
        else:
            cur['addrs'] = n['addrs']
            cur['mtu'] = n['mtu']
            if n['rx_ring']:
                cur['rx_ring'] = n['rx_ring']
    host['nics'].sort(key=lambda n: n.get('iface', ''))
    return plant_data
