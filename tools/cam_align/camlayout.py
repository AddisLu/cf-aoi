"""camlayout.py — 相機名稱 ↔ Camera 編號（2026-12-08；裝機設定「插上就好」）

上排 37 台相機的名字從 CCDnn 改成一鍵取像的 M 名稱（M4_6、C1…），對照表在 shared/camera_layout.json
（gen_layout.py 產生；Control 也內嵌同一份）。下排 18 台還沒有 M 名稱 → 沿用 CCD38–55。

resolve(name) → (n, kind)
  'CCD20' → (20, 'ccd')      名字就是 CCDnn
  'M4_6'  → (20, 'module')   對照表內的名字
  其他    → (0, 'factory')   出廠名 / 空白 / 不認得 → 新相機，要問「裝在哪」
name_for(n) → 寫進相機的名字：上排有 M 名稱就用 M 名稱，否則 CCDnn。

找對照表的順序：環境變數 CFAOI_CAMERA_LAYOUT → <repo>/shared/camera_layout.json。
找不到 → 只認 CCDnn（和舊版行為相同，不會因為少一個檔就壞）。
只用標準函式庫。
"""
import json
import os
import re

_HERE = os.path.dirname(os.path.abspath(__file__))
_DEFAULT = os.path.normpath(os.path.join(_HERE, '..', '..', 'shared', 'camera_layout.json'))
_cache = {}


def layout_path():
    return os.environ.get('CFAOI_CAMERA_LAYOUT') or _DEFAULT


def load(path=None):
    """{名字: cam_id}（讀不到 → {}）。依檔案 mtime 快取。"""
    path = path or layout_path()
    try:
        mt = os.path.getmtime(path)
    except OSError:
        return {}
    hit = _cache.get(path)
    if hit and hit[0] == mt:
        return hit[1]
    try:
        with open(path, encoding='utf-8') as f:
            j = json.load(f)
        m = {}
        for c in j.get('cameras', []):
            name, n = str(c.get('name', '')).strip(), int(c.get('cam_id') or c.get('pos') or 0)
            if name and n > 0:
                m[name.upper()] = n
    except (OSError, ValueError, TypeError):
        m = {}
    _cache[path] = (mt, m)
    return m


def resolve(name, table=None):
    s = (name or '').strip().upper()
    m = re.fullmatch(r'CCD([0-9]{2})', s)
    if m and int(m.group(1)) > 0:
        return int(m.group(1)), 'ccd'
    t = load() if table is None else table
    if s and s in t:
        return t[s], 'module'
    return 0, 'factory'


def name_for(n, table=None):
    t = load() if table is None else table
    for k, v in t.items():
        if v == n:
            return k
    return f'CCD{n:02d}'
