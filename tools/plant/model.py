"""model.py — 讀取並檢查 plant.json（宣告狀態）。

只用標準庫（FAB 離線）。這一層不碰硬體，純粹把宣告檔讀成好用的物件並擋掉明顯寫錯的地方，
所以離線測試可以完整覆蓋。

相機編號與 IP 的規則沿用 tools/cam_align/provision.py（docs/CLAUDE.md §2）：
  raL8192 → 192.168.5.nn；iPORT（L803K）→ 192.168.4.nn；nn = CCD 編號。
bench-module 這類暫時編址不套這條規則，照宣告檔寫的值走。
"""
import ipaddress
import json
import re
from pathlib import Path

CCD_RE = re.compile(r'^CCD(\d{2})$')
MAC_RE = re.compile(r'^[0-9a-f]{2}(:[0-9a-f]{2}){5}$')
NIC_USES = ('camera', 'rdma', 'control', 'p2p', 'office', 'other')
KINDS = ('basler', 'iport')


class PlantError(Exception):
    pass


def norm_mac(m):
    h = re.sub(r'[^0-9a-fA-F]', '', m or '').lower()
    return ':'.join(h[i:i + 2] for i in range(0, 12, 2)) if len(h) == 12 else (m or '').lower()


class Plant:
    """一份 plant.json。`profile` 決定用哪一組相機編址。"""

    def __init__(self, data, profile=None, path=None):
        self.data = data
        self.path = path
        self.profile = profile or data.get('profiles', {}).get('active') or 'production'
        self.problems = []
        self._check()

    # ── 載入 ──────────────────────────────────────────────────────────────
    @classmethod
    def load(cls, path, profile=None):
        p = Path(path)
        try:
            data = json.loads(p.read_text(encoding='utf-8'))
        except FileNotFoundError:
            raise PlantError(f'找不到宣告檔 {p}（可從 plant.example.json 複製一份）')
        except ValueError as e:
            raise PlantError(f'{p} 不是合法 JSON：{e}')
        return cls(data, profile=profile, path=p)

    # ── 取用 ──────────────────────────────────────────────────────────────
    @property
    def phase(self):
        """目前的拓樸階段。交換器分階段上線（SN2201 未到貨 → interim 只有一台 5945）。"""
        return self.data.get('topology', {}).get('active_phase', 'interim')

    @property
    def all_switches(self):
        return self.data.get('switches', [])

    @property
    def switches(self):
        """只回目前階段在線的交換器；沒寫 phase 的視為一直都在。"""
        return [s for s in self.all_switches
                if s.get('phase') in (None, self.phase)]

    @property
    def hosts(self):
        return self.data.get('hosts', [])

    @property
    def profiles(self):
        # 底線開頭的鍵是註解（例 "_comment"），不是 profile
        return sorted(k for k, v in self.data.get('cameras', {}).items()
                      if not k.startswith('_') and isinstance(v, list))

    @property
    def cameras(self):
        cams = self.data.get('cameras', {})
        if self.profile not in self.profiles:
            raise PlantError(f'宣告檔沒有 profile「{self.profile}」（有：{", ".join(self.profiles) or "無"}）')
        return cams[self.profile]

    def switch(self, sid):
        """依 id 找交換器（含還沒上線的階段，給 uplink 檢查用）。"""
        for s in self.all_switches:
            if s.get('id') == sid:
                return s
        return None

    def host(self, name):
        for h in self.hosts:
            if h.get('name') == name:
                return h
        return None

    def nic(self, host_name, iface):
        h = self.host(host_name) or {}
        for n in h.get('nics', []):
            if n.get('iface') == iface:
                return n
        return None

    def cameras_on(self, host_name, iface=None):
        out = []
        for c in self.cameras:
            link = c.get('link', {})
            if link.get('host') != host_name:
                continue
            if iface is not None and link.get('iface') != iface:
                continue
            out.append(c)
        return out

    # ── 檢查宣告檔本身 ────────────────────────────────────────────────────
    def _add(self, where, msg):
        self.problems.append((where, msg))

    def _check(self):
        if self.data.get('version') != 1:
            self._add('檔案', f'version 應為 1，目前是 {self.data.get("version")!r}')
        self._check_switches()
        self._check_hosts()
        self._check_cameras()

    def _check_switches(self):
        seen = set()
        for s in self.all_switches:
            sid = s.get('id')
            if not sid:
                self._add('switch', '有一台交換器沒有 id')
                continue
            if sid in seen:
                self._add(f'switch {sid}', 'id 重複')
            seen.add(sid)
            if not s.get('driver'):
                self._add(f'switch {sid}', '沒有 driver（comware / sn2201）')

    def _check_hosts(self):
        seen = set()
        for h in self.hosts:
            name = h.get('name')
            if not name:
                self._add('host', '有一台主機沒有 name')
                continue
            if name in seen:
                self._add(f'host {name}', 'name 重複')
            seen.add(name)

            nets = {}          # 網段 → 介面，用來抓同一台機器上撞網段
            ifaces = set()
            for n in h.get('nics', []):
                iface = n.get('iface')
                if not iface:
                    self._add(f'host {name}', '有一張網卡沒有 iface')
                    continue
                if iface in ifaces:
                    self._add(f'{name}/{iface}', 'iface 重複')
                ifaces.add(iface)

                use = n.get('use')
                if use not in NIC_USES:
                    self._add(f'{name}/{iface}', f'use 要是 {"/".join(NIC_USES)}，目前是 {use!r}')

                mtu = n.get('mtu', 1500)
                if not isinstance(mtu, int) or not 1280 <= mtu <= 9978:
                    self._add(f'{name}/{iface}', f'mtu 超出範圍：{mtu!r}')

                for a in n.get('addrs', []):
                    try:
                        itf = ipaddress.ip_interface(a)
                    except ValueError:
                        self._add(f'{name}/{iface}', f'位址寫錯：{a!r}')
                        continue
                    net = itf.network
                    if net.prefixlen >= 16 and net in nets and nets[net] != iface:
                        # 同一台主機兩張網卡在同一個網段 → 核心路由會二選一，一定出事
                        self._add(f'{name}/{iface}',
                                  f'{net} 和 {nets[net]} 撞網段（同一台主機不能有兩張網卡在同網段）')
                    nets.setdefault(net, iface)

                up = n.get('uplink')
                if up and up.get('switch') and not self.switch(up['switch']):
                    self._add(f'{name}/{iface}', f'uplink 指向不存在的交換器 {up["switch"]}')

                mac = norm_mac(n.get('mac', ''))
                if mac and not MAC_RE.match(mac):
                    self._add(f'{name}/{iface}', f'MAC 寫錯：{n.get("mac")!r}')
                self._check_peer(name, iface, n)

    def _check_peer(self, name, iface, n):
        """直連對端（接線對帳用）：對端主機 / 網卡要存在，而且對端如果也寫了 peer 要指回來。"""
        p = n.get('peer')
        if not isinstance(p, dict) or not p.get('host'):
            return                                     # 舊寫法 "peer": "spark-02" 照收
        other = self.host(p['host'])
        if other is None:
            self._add(f'{name}/{iface}', f'peer 指向不存在的主機 {p["host"]}')
            return
        if not p.get('iface'):
            return
        on = self.nic(p['host'], p['iface'])
        if on is None:
            self._add(f'{name}/{iface}', f'peer 指向 {p["host"]} 沒有的網卡 {p["iface"]}')
            return
        back = on.get('peer')
        if isinstance(back, dict) and back.get('host') and \
                (back['host'] != name or (back.get('iface') and back['iface'] != iface)):
            self._add(f'{name}/{iface}', f'peer 不對稱：這裡寫接 {p["host"]}/{p["iface"]}，'
                                         f'那邊卻寫接 {back["host"]}/{back.get("iface") or "?"}')

    def _check_cameras(self):
        for prof, cams in self.data.get('cameras', {}).items():
            if prof.startswith('_') or not isinstance(cams, list):
                continue        # 註解鍵
            ids, macs, ips = {}, {}, {}
            for c in cams:
                cid = c.get('id')
                where = f'camera[{prof}] {cid or "?"}'
                if not cid:
                    self._add(f'camera[{prof}]', '有一台相機沒有 id')
                    continue
                if cid in ids:
                    self._add(where, 'id 重複')
                ids[cid] = c

                kind = c.get('kind')
                if kind not in KINDS:
                    self._add(where, f'kind 要是 {"/".join(KINDS)}，目前是 {kind!r}')

                mac = norm_mac(c.get('mac', ''))
                if mac:
                    if not MAC_RE.match(mac):
                        self._add(where, f'MAC 寫錯：{c.get("mac")!r}')
                    elif mac in macs:
                        self._add(where, f'MAC 和 {macs[mac]} 重複')
                    else:
                        macs[mac] = cid

                ip = c.get('ip') or self.default_ip(cid, kind)
                if ip:
                    try:
                        ipaddress.ip_address(ip)
                    except ValueError:
                        self._add(where, f'IP 寫錯：{ip!r}')
                    else:
                        if ip in ips:
                            self._add(where, f'IP {ip} 和 {ips[ip]} 撞號')
                        ips[ip] = cid

                link = c.get('link') or {}
                hn = link.get('host')
                if hn and not self.host(hn):
                    self._add(where, f'link.host 指向不存在的主機 {hn}')
                if link.get('iface') and hn and not self.nic(hn, link['iface']):
                    self._add(where, f'link.iface {link["iface"]} 不在 {hn} 的網卡清單裡')
                if link.get('switch') and not self.switch(link['switch']):
                    self._add(where, f'link.switch 指向不存在的交換器 {link["switch"]}')

    # ── 規則 ──────────────────────────────────────────────────────────────
    @staticmethod
    def default_ip(cam_id, kind):
        """CCDnn 的慣例位址；不是 CCDnn 格式（例 M6_1）就回 None，照宣告檔的 ip 走。"""
        m = CCD_RE.match(cam_id or '')
        if not m:
            return None
        n = int(m.group(1))
        if kind == 'basler':
            return f'192.168.5.{n}'
        if kind == 'iport':
            return f'192.168.4.{n}'
        return None

    def camera_target_ip(self, cam):
        return cam.get('ip') or self.default_ip(cam.get('id'), cam.get('kind'))
