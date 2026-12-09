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
ZONE_USES = ('camera', 'uplink100g', 'spare')   # switch.port_groups[].use：相機區 / 100G 上行 / 備用（不該插相機）
UNMANAGED_DRIVERS = ('none', 'unmanaged')        # 非管理型交換機（插上就通、沒有 console / MAC 表）：例 控制網 1G 交換機 SW-CTRL


def is_unmanaged(sw):
    """非管理型交換機：沒有 console 可讀，不參與 MAC 表對帳 / 換機偵測 / 埠況。"""
    return (sw or {}).get('driver') in UNMANAGED_DRIVERS or (sw or {}).get('managed') is False


def expand_ports(spec):
    """['WGE1/0/1-24', 'HGE1/0/25'] → 展開成集合（只展開最後一段的 a-b）。"""
    # 也支援沒有「/」的埠名（SN2201 / Cumulus 的 swp1-24），UpGrab 審查 12-06
    import re as _re
    out = set()
    for s in spec if isinstance(spec, list) else [spec]:
        s = str(s)
        m = _re.match(r'^(.*\D)(\d+)-(\d+)$', s)
        if m and int(m.group(2)) <= int(m.group(3)):
            out.update(f'{m.group(1)}{i}' for i in range(int(m.group(2)), int(m.group(3)) + 1))
            continue
        out.add(s)
    return out


def port_key(p):
    """埠名照面板編號排序用（'WGE1/0/33' → 33）。"""
    tail = str(p).rpartition('/')[2]
    return (int(tail) if tail.isdigit() else 10 ** 6, str(p))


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
        """只回目前階段在線、可管理（有 console / MAC 表）的交換器；沒寫 phase 的視為一直都在。
        非管理型（driver none，例 控制網 SW-CTRL）不在這裡 → collect / 埠況 / 換機偵測都不會去連它；見 unmanaged_switches。"""
        return [s for s in self.all_switches
                if s.get('phase') in (None, self.phase) and not is_unmanaged(s)]

    @property
    def unmanaged_switches(self):
        """目前階段在線的非管理型交換機（接線對帳靠「鄰居表看得到同一台交換機上的其他主機」判斷）。"""
        return [s for s in self.all_switches
                if s.get('phase') in (None, self.phase) and is_unmanaged(s)]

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

    # ── 交換機分區（port_groups 裡有 id 的那幾組）──────────────────────
    def zones(self, sid):
        """交換機的分區：port_groups 裡有 id 的組（只有 host 的舊寫法 = 分排，不算分區）。"""
        sw = self.switch(sid) or {}
        return [g for g in sw.get('port_groups') or [] if isinstance(g, dict) and g.get('id')]

    def zone(self, sid, zid):
        return next((g for g in self.zones(sid) if g['id'] == zid), None)

    def zone_of(self, sid, port):
        """這個埠屬於哪一區 → 分區 dict 或 None。"""
        for g in self.zones(sid):
            if port in expand_ports(g.get('ports', [])):
                return g
        return None

    def camera_zone_status(self, cam):
        """('nozones', None)：交換機沒分區 → 照舊逐埠比
           ('ok', (sid, z))：宣告的區
           ('bad', 原因)：交換機有分區、但宣告對不上（zone 打錯字 / 孔不在任何區 / 沒宣告且相機區不只一個）
           → 不可退回逐埠比（會悄悄放行任何孔，UpGrab 審查 12-06 c）"""
        link = cam.get('link') or {}
        sid = link.get('switch')
        if not sid or not self.zones(sid):
            return ('nozones', None)
        if link.get('zone'):
            z = self.zone(sid, link['zone'])
            return ('ok', (sid, z)) if z else ('bad', f'link.zone「{link["zone"]}」不在 {sid} 的分區裡（打錯字？）')
        if link.get('port'):
            z = self.zone_of(sid, link['port'])
            return ('ok', (sid, z)) if z else ('bad', f'宣告的孔 {link["port"]} 不在 {sid} 任何分區裡')
        cams = [g for g in self.zones(sid) if g.get('use') == 'camera']
        if len(cams) == 1:
            return ('ok', (sid, cams[0]))
        return ('bad', f'{sid} 有 {len(cams)} 個相機區、這台沒宣告 zone')

    def camera_zone(self, cam):
        """相機宣告在哪一區 → (交換機 id, 分區 dict)；交換機沒分區 → None（照舊逐埠比）。
        有分區但宣告對不上 → 丟 PlantError（不可回 None：None 代表「沒分區」，會悄悄放行任何孔；UpGrab 審查 12-06）。"""
        st, v = self.camera_zone_status(cam)
        if st == 'bad':
            raise PlantError(v)
        return v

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
                self._add(f'switch {sid}', '沒有 driver（comware / sn2201；非管理型寫 none）')
            if is_unmanaged(s) and (s.get('ports') or s.get('port_groups')):
                self._add(f'switch {sid}', '非管理型交換機不能宣告 ports / port_groups（讀不到埠，沒辦法對帳）')
            self._check_zones(s)

    def _check_zones(self, s):
        """port_groups：有 id 的是分區（id / label / ports / use），只有 host 的是舊寫法分排。分區之間不可重疊。"""
        sid = s['id']
        groups = s.get('port_groups')
        if groups is None:
            return
        if not isinstance(groups, list):
            self._add(f'switch {sid}', 'port_groups 要是清單')
            return
        ids, owner = set(), {}
        for i, g in enumerate(groups):
            if not isinstance(g, dict):
                self._add(f'switch {sid}', f'port_groups[{i}] 要是物件')
                continue
            ports = g.get('ports')
            if not ports or not isinstance(ports, (list, str)):
                self._add(f'switch {sid}', f'port_groups[{i}] 沒有 ports')
                continue
            if not g.get('id'):
                if not g.get('host'):
                    self._add(f'switch {sid}', f'port_groups[{i}] 要有 id（分區）或 host（分排）')
                continue
            zid = g['id']
            where = f'switch {sid} 分區 {zid}'
            if zid in ids:
                self._add(where, 'id 重複')
            ids.add(zid)
            if not g.get('label'):
                self._add(where, '沒有 label（人看得懂的字，例「右邊小孔」）')
            if g.get('use') not in ZONE_USES:
                self._add(where, f'use 要是 {"/".join(ZONE_USES)}，目前是 {g.get("use")!r}')
            for p in sorted(expand_ports(ports), key=port_key):
                if p in owner and owner[p] != zid:
                    self._add(where, f'{p} 和分區 {owner[p]} 重疊')
                owner.setdefault(p, zid)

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
                elif up and up.get('port') and is_unmanaged(self.switch(up.get('switch'))):
                    self._add(f'{name}/{iface}', f'{up["switch"]} 是非管理型交換機，uplink 不要寫 port（讀不到埠）')
                if up and n.get('peer'):
                    self._add(f'{name}/{iface}', 'peer（直連）和 uplink（接交換機）只能寫一個')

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
                self._check_cam_zone(where, link)

    def _check_cam_zone(self, where, link):
        """相機與交換機分區：
          link.zone（只宣告區、不宣告孔）→ 要有 link.switch、區要存在且是相機區；同時寫了 port 要在那一區裡。
          只寫 link.port、交換機有分區 → 那個埠要在相機區裡（插到 100G / 備用區的宣告一定是寫錯）。"""
        zid, sid, port = link.get('zone'), link.get('switch'), link.get('port')
        if zid and not sid:
            self._add(where, f'link.zone {zid} 要搭配 link.switch')
            return
        if not sid or not self.switch(sid):
            return                                         # 沒接交換機 / 交換器不存在（上面已報）
        if zid:
            z = self.zone(sid, zid)
            if z is None:
                have = '、'.join(g['id'] for g in self.zones(sid)) or '無（沒有 port_groups 分區）'
                self._add(where, f'link.zone {zid} 不在 {sid} 的分區裡（有：{have}）')
                return
            if port and port not in expand_ports(z.get('ports', [])):
                self._add(where, f'link.port {port} 不在 link.zone {zid}（{z.get("label") or zid}）裡')
        elif port and self.zones(sid):
            z = self.zone_of(sid, port)
            if z is None:
                self._add(where, f'link.port {port} 不在 {sid} 任何分區裡')
                return
        else:
            return
        if z.get('use') != 'camera':
            self._add(where, f'{z.get("label") or z["id"]}（{z["id"]}）不是相機區（use={z.get("use")}）')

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
