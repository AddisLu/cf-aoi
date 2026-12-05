#!/usr/bin/env python3
"""
fault_inject.py — 實驗室故障注入（驗證一鍵健檢與機況助手能不能幫線上人員判斷）。**只在實驗室用**。

每個情境：注入 → 等穩定 → 跑 cfaoi_triage.py（存報告）→ **一定還原**（finally）→ 再跑一次確認恢復。
結果寫進 <out>/<情境>.json（症狀、注入方式、健檢報告路徑與結論），給 eval 與案例紀錄用。

  fault_inject.py list
  fault_inject.py run cam_missing [--out DIR]
  fault_inject.py run all

情境（相機以 CCD 編號指定，交換機埠用相機 MAC 即時查，不依賴埠位）
  cam_missing     CCD05 所插的交換機埠 shutdown           → 模擬：CCD05 線斷/沒電
  packet_loss     CCD03 所插的埠最大框長 9416→1536          → 模擬：CCD03 掉封包（交換機 jumbo 沒開）
  param_drift     CCD02 曝光 70→10 µs                       → 模擬：有人調機沒還原（影像偏暗）
  uplink_down     交換機 → Grab 100G 上行 shutdown          → 模擬：全部相機不見（上行線斷）
  switch_reset    CCD05 所插埠所屬 port-group 取消 speed 1000 → 模擬：換交換機/重置後設定沒還原
  ip_down         Spark cfaoi-ip-production 停止            → 模擬：RDMA「機器/程式」問題（線是好的）
  cam_ip_changed  CCD04 ForceIP → 192.168.6.4（暫時）           → 模擬：相機 IP 被改到別網段
  dup_name        CCD06 改名成 CCD03                         → 模擬：換相機名稱寫錯（撞名）
  cam_busy        拿走 CCD02 控制權並持續心跳                → 模擬：pylon Viewer/相機工具開著沒關
  line_rate       CCD01 行速率 12000 → 11001 Hz              → 模擬：UserSet 鎖住舊行速率（歷史事故）
  grab_down       停止 cfaoi-grab                             → 模擬：Grab 程式當掉
  ip_offline_mode Spark 切到 cfaoi-ip-offline                 → 模擬：調參後沒切回生產
  ini_changed     Spark default_zone.ini DTH 0.60→0.30（--gpu）→ 模擬：有人改了 IP 預設參數
  （RDMA「線」、MTU、轉送需 sudo → 另見 rdma_cable_test.sh、host_sudo_test.sh）

第三輪（2026-12-05，管線審查 A/C/N 代號）——**只作用在「測試 instance」**（預設 spark-03 的 cfaoi-ip-prof，
RDMA 18516 / 控制 8201；可用 --spark-host / --test-service / --test-rdma-port / --test-ctl-port 改）：
  spark_hang          測試 IP 行程 SIGSTOP N 秒再 SIGCONT          → Spark 卡住沒死（A6 / A9）
  rdma_mid_disconnect 取像中途停掉測試 IP，再取下一片                → send_failed、下一片 GRAB_START（A7 / N4）
  slow_consumer       測試 IP 帶 --test-consumer-delay-ms 重啟        → 背壓（A5 / A6）
  disk_full           測試 IP 的 --output 指到寫滿的小檔案系統         → 不可崩潰循環（C8）；做不到 → 標「需 sudo」+ 手動步驟
  stop_then_result    CF_STOP（IP 重啟）後 CF_GET_RESULT              → 要回 ERR、不可回 0 缺陷（A1b / A11）
  degrade_fail        單 Spark 降級時目標（測試埠）不可達             → 失敗要回滾或至少被偵測（C11 / N3）
防呆：目標服務名是 cfaoi-ip-production / cfaoi-ip-manual、或埠是正式的 18515 / 8200 → **拒絕執行**；
注入前再讀遠端行程的命令列確認埠真的是測試埠、PID 不是正式服務的；要驅動取像時 Grab 的送圖目的地也必須全是測試埠。
  fault_inject.py show spark_hang        # 印出預期正確行為 / 目前已知行為
  fault_inject.py run spark_hang --control 127.0.0.1:8787 --grab 127.0.0.1:8100
"""
import argparse
import json
import os
import re
import shlex
import socket
import subprocess
import sys
import threading
import time

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.abspath(os.path.join(HERE, '..', '..'))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(REPO, 'tools', 'cam_align'))
from switch_console import Switch, find_port  # noqa: E402

SPARK = 'auo001@192.168.3.1'


def baseline():
    for p in ('/srv/cfaoi/60_config/current/grab_triage_baseline.json',
              os.path.expanduser('~/cfaoi_logs/triage/grab_triage_baseline.json')):
        if os.path.exists(p):
            with open(p, encoding='utf-8') as f:
                return json.load(f)
    sys.exit('先在系統正常時跑 cfaoi_triage.py --save-baseline')


def cam_port(ccd):
    import cam_align as ca
    ca.do_discover()                    # 相機閒置不送封包，交換機 MAC 會過期 → 先掃描讓它回應
    mac = baseline()['macs'][ccd]
    with Switch() as sw:
        p = find_port(mac, sw.macs())
    if not p:
        raise RuntimeError(f'{ccd}（{mac}）目前不在交換機 MAC 表')
    return p


def triage(tag, out, extra=()):
    t0 = time.time()
    p = subprocess.run([sys.executable, os.path.join(HERE, 'cfaoi_triage.py'), '--json', '--out', out, *extra],
                       capture_output=True, text=True, timeout=900)
    try:
        j = json.loads(p.stdout)
    except ValueError:
        j = {'error': p.stdout[-500:] + p.stderr[-500:]}
    os.replace(j['report'], os.path.join(out, f'{tag}.md')) if j.get('report') else None
    jr = j.get('report', '').replace('.md', '.json')
    if jr and os.path.exists(jr):
        os.replace(jr, os.path.join(out, f'{tag}.triage.json'))
    return dict(exit=p.returncode, sec=round(time.time() - t0, 1), report=os.path.join(out, f'{tag}.md'),
                problems=[f'{i["level"]} [{i["area"]}] {i["title"]}' for i in j.get('items', []) if i['level'] in ('FAIL', 'WARN')])


def set_expo(ccd, val):
    import cam_align as ca
    ca.do_discover()
    c = next(x for x in ca.CAMS.values() if x.info.get('user_id') == ccd)
    for _ in range(60):
        if c.ready():
            break
        time.sleep(0.2)
    return c.set_feature('expo', val)


def cam_dev(ccd=None, mac=None):
    import cam_align as ca
    ca.do_discover()
    for d in ca.INVENTORY.values():
        if (ccd and d.get('user_id') == ccd) or (mac and d['mac'].lower() == mac.lower()):
            return d
    raise RuntimeError(f'掃描不到 {ccd or mac}')


def gvcp(d):
    from gvcp_setip import Gvcp
    return Gvcp(d['iface'], d['srcip'])


def force_ip(ctx, ccd, ip):
    d = cam_dev(ccd, ctx.get('mac'))
    ctx['mac'] = d['mac']
    g = gvcp(d)
    try:
        return g.force_ip(d['mac'], ip, '255.255.255.0', '0.0.0.0')
    finally:
        g.s.close()


def rename(ctx, mac_or_ccd, new):
    import provision
    from gvcp_setip import REG_CCP
    d = cam_dev(ccd=None if ':' in mac_or_ccd else mac_or_ccd, mac=mac_or_ccd if ':' in mac_or_ccd else None)
    ctx['mac'] = d['mac']
    g = gvcp(d)
    try:
        g.write_reg(d['ip'], [(REG_CCP, 2)])
        for a, v in provision.pack_name(new):
            g.write_reg(d['ip'], [(a, v)])
    finally:
        g.write_reg(d['ip'], [(REG_CCP, 0)])
        g.s.close()


def hold_ccp(ctx, ccd):
    """模擬「pylon Viewer 開著沒關」：拿走相機控制權並持續心跳，直到 ctx['stop'] 被設。"""
    import threading
    from gvcp_setip import REG_CCP
    d = cam_dev(ccd)
    g = gvcp(d)
    if not g.write_reg(d['ip'], [(REG_CCP, 2)]):
        raise RuntimeError('拿不到控制權')
    ctx['stop'] = threading.Event()

    def beat():
        while not ctx['stop'].wait(1.0):
            g.read_reg(d['ip'], REG_CCP)
        g.write_reg(d['ip'], [(REG_CCP, 0)])
        g.s.close()
    ctx['thread'] = threading.Thread(target=beat, daemon=True)
    ctx['thread'].start()


def release_ccp(ctx):
    ctx['stop'].set()
    ctx['thread'].join(5)


def set_lrate(ctx, ccd, val):
    import cam_align as ca
    ca.do_discover()
    c = next(x for x in ca.CAMS.values() if x.info.get('user_id') == ccd)
    for _ in range(60):
        if c.ready():
            break
        time.sleep(0.2)
    if 'lrate0' not in ctx:
        ctx['lrate0'] = next(f['value'] for f in c.list_features() if f['key'] == 'lrate')
    return c.set_feature('lrate', val if val is not None else ctx['lrate0'])


def ssh(cmd):
    r = subprocess.run(['ssh', '-o', 'BatchMode=yes', SPARK, cmd], capture_output=True, text=True, timeout=60)
    if r.returncode != 0:
        raise RuntimeError(f'ssh 失敗：{(r.stderr or r.stdout).strip()[-200:]}')
    return r


# ═══════════════ 第三輪：測試 instance 情境（2026-12-05）═══════════════
# 只動「測試 instance」。正式服務名 / 正式埠一律拒絕（程式防呆，不靠人記）。
PROTECTED_SERVICES = frozenset({'cfaoi-ip-production', 'cfaoi-ip-manual'})
PROTECTED_PORTS = frozenset({18515, 8200})
IP_DEFAULT_PORTS = {'--rdma-port': 18515, '--control-port': 8200}   # cfaoi_ip 不帶參數時的預設 = 正式埠
TRANSIENT_UNIT = 'cfaoi-ip-faultinj'                                 # 帶故障參數重啟時用的暫時服務名

TEST_CFG = dict(
    spark_host=os.environ.get('CFAOI_FI_SPARK', 'auo001@192.168.17.1'),   # spark-03（DownGrab RDMA 直連網段）
    ip_addr='192.168.17.1',          # 從這台連測試 IP 8201 用的位址
    service='cfaoi-ip-prof', scope='user',
    rdma_port=18516, ctl_port=8201,
    control=None,                    # Control 測試副本 host:port（送 CF_；它的 IP 必須設成測試 instance）
    grab=None,                       # 測試 Grab host:port（8100；送圖目的地必須全是測試埠）
    grab_agent=None,                 # degrade_fail：Grab 主機的節點代理 host:port（8300）
    grab_unit='cfaoi-grab', allow_grab_restart=False,
    recipe='DEFAULT', grab_timeout_ms=40000,
    hang_sec=15, delay_ms=400, disk_mb=64, mid_stop_sec=2.0,
)


class GuardError(RuntimeError):
    """防呆拒絕：目標不是測試 instance。"""


def guard_cfg(cfg):
    svc = str(cfg.get('service', ''))
    if svc in PROTECTED_SERVICES or 'production' in svc or 'manual' in svc:
        raise GuardError(f'拒絕：{svc} 是正式服務（只准動測試 instance，例 cfaoi-ip-prof）')
    if TRANSIENT_UNIT in PROTECTED_SERVICES:
        raise GuardError('暫時服務名與正式服務撞名')
    for k in ('rdma_port', 'ctl_port'):
        if int(cfg.get(k, 0)) in PROTECTED_PORTS:
            raise GuardError(f'拒絕：{k}={cfg[k]} 是正式埠（正式 18515 / 8200；測試用 18516 / 8201）')
    return True


def argv_ports(argv):
    """cfaoi_ip 命令列 → {'--rdma-port': n, '--control-port': n}；沒帶的用程式預設（= 正式埠）。"""
    out = dict(IP_DEFAULT_PORTS)
    for i, a in enumerate(argv):
        for k in out:
            if a == k and i + 1 < len(argv):
                out[k] = int(argv[i + 1])
            elif a.startswith(k + '='):
                out[k] = int(a.split('=', 1)[1])
    return out


def guard_argv(argv, cfg):
    """遠端行程 / ExecStart 的命令列必須真的用測試埠。"""
    if not argv:
        raise GuardError('讀不到測試 instance 的命令列，不敢動')
    p = argv_ports(argv)
    if p['--rdma-port'] in PROTECTED_PORTS or p['--control-port'] in PROTECTED_PORTS:
        raise GuardError(f'拒絕：行程用的是正式埠 {p}（{" ".join(argv[:3])} …）')
    if p['--rdma-port'] != int(cfg['rdma_port']) or p['--control-port'] != int(cfg['ctl_port']):
        raise GuardError(f'拒絕：行程的埠 {p} 和設定的測試埠 {cfg["rdma_port"]}/{cfg["ctl_port"]} 不一致')
    return True


def guard_pid(pid, protected_pids):
    if not pid or pid <= 1:
        raise GuardError(f'測試 instance 沒在跑（MainPID={pid}）')
    if pid in set(protected_pids):
        raise GuardError(f'拒絕：PID {pid} 屬於正式服務')
    return True


def _dest_port(d):
    try:
        return int(str(d).rpartition(':')[2])
    except ValueError:
        return None


def guard_grab_dests(health, cfg):
    """要驅動取像前：Grab 的送圖目的地（rdma_dest + rdma_dests）必須全是測試埠，否則取像會打到正式 IP。"""
    dests = [health.get('rdma_dest')] if health.get('rdma_dest') else []
    for d in health.get('rdma_dests') or []:
        dests.append(d.get('dest') if isinstance(d, dict) else d)
    if not dests:
        raise GuardError('Grab CHECK_HEALTH 沒回送圖目的地，無法確認不會打到正式 IP')
    bad = [d for d in dests if _dest_port(d) != int(cfg['rdma_port'])]
    if bad:
        raise GuardError(f'拒絕：Grab 送圖目的地含非測試埠 {bad}（測試 Grab 要帶 --rdma-dest {cfg["ip_addr"]}:{cfg["rdma_port"]}）')
    return True


def parse_execstart(s):
    """systemctl show -p ExecStart --value → argv list。格式：{ path=… ; argv[]=a b c ; ignore_errors=no ; … }"""
    m = re.search(r'argv\[\]=(.*?) ;', s or '')
    return shlex.split(m.group(1)) if m else []


def with_args(argv, extra):
    """把 extra（{'--output': '/x', '--test-consumer-delay-ms': '400'}）蓋進 argv（已有的換值，沒有的加在後面）。"""
    argv = list(argv)
    for k, v in extra.items():
        if k in argv:
            i = argv.index(k)
            if v is None:
                del argv[i:i + 2]
            else:
                argv[i + 1] = str(v)
        elif v is not None:
            argv += [k, str(v)]
    return argv


class Remote:
    """經 SSH 操作 Spark（測試時可換成假的）。"""

    def __init__(self, host, scope='user'):
        self.host, self.scope = host, scope

    def sh(self, cmd, timeout=60, check=True):
        r = subprocess.run(['ssh', '-o', 'BatchMode=yes', '-o', 'ConnectTimeout=8', self.host, cmd],
                           capture_output=True, text=True, timeout=timeout)
        if check and r.returncode != 0:
            raise RuntimeError(f'ssh {cmd[:60]} 失敗：{(r.stderr or r.stdout).strip()[-200:]}')
        return r.stdout

    def sc(self, *args, check=True):
        flag = '--user' if self.scope == 'user' else '--no-ask-password'
        return self.sh('systemctl ' + flag + ' ' + ' '.join(shlex.quote(a) for a in args), check=check)

    def main_pid(self, unit):
        try:
            return int(self.sc('show', '-p', 'MainPID', '--value', unit, check=False).strip() or 0)
        except ValueError:
            return 0

    def nrestarts(self, unit):
        try:
            return int(self.sc('show', '-p', 'NRestarts', '--value', unit, check=False).strip() or 0)
        except ValueError:
            return -1

    def active(self, unit):
        return self.sc('is-active', unit, check=False).strip()

    def cmdline(self, pid):
        return [a for a in self.sh(f"tr '\\0' '\\n' < /proc/{int(pid)}/cmdline", check=False).split('\n') if a]

    def protected_pids(self):
        pids = []
        for u in PROTECTED_SERVICES:
            for scope in ('--user', '--no-ask-password'):
                out = self.sh(f'systemctl {scope} show -p MainPID --value {u}', check=False).strip()
                if out.isdigit() and int(out) > 0:
                    pids.append(int(out))
        return pids

    def exec_argv(self, unit):
        return parse_execstart(self.sc('show', '-p', 'ExecStart', '--value', unit, check=False))


def jcmd(hostport, cmd, params=None, timeout=5.0):
    """8100 / 8201 newline JSON 一問一答。"""
    host, _, port = hostport.rpartition(':')
    with socket.create_connection((host, int(port)), timeout=timeout) as s:
        s.settimeout(timeout)
        s.sendall((json.dumps({'cmd': cmd, 'seq': 1, 'params': params or {}}) + '\n').encode())
        buf = b''
        while not buf.endswith(b'\n'):
            b = s.recv(65536)
            if not b:
                break
            buf += b
    return json.loads(buf.decode('utf-8'))


def upstream(hostport, line, timeout=60.0):
    """對 Control 8787 送一行 CF_ 命令，回一行回應（OK|… / ERR|…）。"""
    host, _, port = hostport.rpartition(':')
    with socket.create_connection((host, int(port)), timeout=timeout) as s:
        s.settimeout(timeout)
        s.sendall((line + '\r\n').encode())
        buf = b''
        while b'\n' not in buf:
            b = s.recv(65536)
            if not b:
                break
            buf += b
    return buf.decode('utf-8', 'replace').strip()


def probe(fn, *a, **k):
    """觀察用：成功回值，失敗回 {'error': …}（觀察不可讓注入流程中斷）。"""
    t0 = time.time()
    try:
        v = fn(*a, **k)
        return {'ok': True, 'sec': round(time.time() - t0, 2), 'value': v}
    except Exception as e:  # noqa: BLE001
        return {'ok': False, 'sec': round(time.time() - t0, 2), 'error': f'{e.__class__.__name__}: {e}'}


class TestTarget:
    """一個情境用的測試 instance 操作集合；cfg 決定目標，remote 可注入假的。"""

    def __init__(self, cfg, remote=None):
        guard_cfg(cfg)
        self.cfg = cfg
        self.r = remote or Remote(cfg['spark_host'], cfg['scope'])

    @property
    def ip(self):
        return f"{self.cfg['ip_addr']}:{self.cfg['ctl_port']}"

    def check_live(self):
        """注入前：服務在跑、PID 不是正式服務、命令列埠是測試埠。回 (pid, argv)。"""
        pid = self.r.main_pid(self.cfg['service'])
        guard_pid(pid, self.r.protected_pids())
        argv = self.r.cmdline(pid)
        guard_argv(argv, self.cfg)
        return pid, argv

    def ip_health(self):
        return probe(jcmd, self.ip, 'CHECK_HEALTH', timeout=3.0)

    def grab_health(self):
        if not self.cfg.get('grab'):
            return {'ok': False, 'error': '沒給 --grab'}
        return probe(jcmd, self.cfg['grab'], 'CHECK_HEALTH', timeout=5.0)

    def require_drive(self):
        """要驅動取像：--control 與 --grab 都要有，且 Grab 送圖目的地全是測試埠。"""
        if not self.cfg.get('control') or not self.cfg.get('grab'):
            raise GuardError('這個情境要驅動取像：請給 --control（Control 測試副本 8787）與 --grab（測試 Grab 8100）')
        h = jcmd(self.cfg['grab'], 'CHECK_HEALTH', timeout=5.0)
        guard_grab_dests(h, self.cfg)

    def cf(self, line, timeout=60.0):
        return probe(upstream, self.cfg['control'], line, timeout=timeout)

    def load_and_start(self, panel):
        ts = time.strftime('%Y-%m-%d-%H-%M-%S')
        return {'load': self.cf(f"CF_LOAD_RECIPE|{self.cfg['recipe']}|{panel}|{ts}||||||0"),
                'start': self.cf(f"CF_GRAB_START|{self.cfg['grab_timeout_ms']}", timeout=self.cfg['grab_timeout_ms'] / 1000 + 20)}

    def restart_with(self, extra):
        """停測試服務 → 用同一條命令列 + extra 參數起暫時服務（systemd-run --user，Restart=on-failure 模擬正式行為）。"""
        argv = self.r.exec_argv(self.cfg['service'])
        guard_argv(argv, self.cfg)
        new = with_args(argv, extra)
        guard_argv(new, self.cfg)
        if self.cfg['scope'] != 'user':
            raise GuardError('測試服務是系統服務：systemd-run 需 sudo → 請改用 --user 測試服務，或依 show 的手動步驟')
        self.r.sc('stop', self.cfg['service'])
        self.r.sc('reset-failed', TRANSIENT_UNIT, check=False)
        self.r.sh('systemd-run --user --collect --unit ' + TRANSIENT_UNIT +
                  ' -p Restart=on-failure -p RestartSec=2 ' + ' '.join(shlex.quote(a) for a in new))
        return new

    def back_to_normal(self):
        """還原：停暫時服務（若有）→ 啟動測試服務。重複呼叫無害。"""
        self.r.sc('stop', TRANSIENT_UNIT, check=False)
        self.r.sc('reset-failed', TRANSIENT_UNIT, check=False)
        if self.r.active(self.cfg['service']) != 'active':
            self.r.sc('start', self.cfg['service'])

    def recovered(self):
        h = self.ip_health()
        return {'service': self.r.active(self.cfg['service']), 'ip_health': h,
                'ok': self.r.active(self.cfg['service']) == 'active' and h.get('ok')}


def _panel(tag):
    return f'FI{tag}{time.strftime("%H%M%S")}'


def _send_failed(h):
    pr = ((h or {}).get('value') or {}).get('panel_report') or {}
    cams = pr.get('cams') or []
    return {'send_failed': sum(int(c.get('send_failed', 0)) for c in cams),
            'sent': sum(int(c.get('sent', 0)) for c in cams),
            'stitch_dropped': sum(int(c.get('stitch_dropped', 0)) for c in cams),
            'complete': pr.get('complete')}


# ── 各情境的注入 / 觀察 / 還原（ctx['t'] = TestTarget）──

def fi_spark_hang_inject(ctx, t):
    t.check_live()
    pid = t.r.main_pid(t.cfg['service'])
    ctx['pid'] = pid
    if t.cfg.get('control') and t.cfg.get('grab'):
        t.require_drive()
        ctx['drive'] = {}
        ctx['drive_thread'] = threading.Thread(
            target=lambda: ctx['drive'].update(t.load_and_start(_panel('H'))), daemon=True)
    ctx['touched'] = True
    t.r.sh(f'kill -STOP {pid}')
    ctx['stopped_at'] = time.time()
    if ctx.get('drive_thread'):
        ctx['drive_thread'].start()


def fi_spark_hang_observe(ctx, t):
    obs = {'during': []}
    end = ctx['stopped_at'] + t.cfg['hang_sec']
    while time.time() < end:
        obs['during'].append({'t': round(time.time() - ctx['stopped_at'], 1), 'ip': t.ip_health(),
                              'grab': t.grab_health(),
                              'cf_ready': t.cf('CF_READY', timeout=8) if t.cfg.get('control') else None})
        time.sleep(max(0.0, min(3.0, end - time.time())))
    return obs


def fi_spark_hang_restore(ctx, t):
    if ctx.get('pid'):
        # 行程可能已被 systemd watchdog 換掉（hang 超過 WatchdogSec → SIGABRT → 重生）→ ESRCH 不算還原失敗；
        # 恢復與否由框架之後的「再確認恢復」（健康檢查 / 服務 active）判定
        t.r.sh(f'kill -CONT {ctx["pid"]} 2>/dev/null || true')
    if ctx.get('drive_thread') and ctx['drive_thread'].is_alive():
        ctx['drive_thread'].join(30)


def fi_mid_disconnect_inject(ctx, t):
    t.check_live()
    t.require_drive()
    ctx['drive'] = {}
    th = threading.Thread(target=lambda: ctx['drive'].update(t.load_and_start(_panel('D'))), daemon=True)
    th.start()
    time.sleep(t.cfg['mid_stop_sec'])
    ctx['touched'] = True
    t.r.sc('stop', t.cfg['service'])
    ctx['stopped'] = True
    th.join(t.cfg['grab_timeout_ms'] / 1000 + 30)


def fi_mid_disconnect_observe(ctx, t):
    obs = {'first_panel': ctx.get('drive'), 'grab_after_cut': t.grab_health()}
    obs['first_panel_counts'] = _send_failed(obs['grab_after_cut'])
    t.r.sc('start', t.cfg['service'])          # IP 回來，但 Grab 沒重 ARM（A7）
    time.sleep(5)
    obs['next_panel'] = t.load_and_start(_panel('N'))
    obs['grab_next'] = t.grab_health()
    obs['next_panel_counts'] = _send_failed(obs['grab_next'])
    obs['result'] = t.cf('CF_GET_RESULT', timeout=30)
    return obs


def fi_restart_restore(ctx, t):
    t.back_to_normal()


def fi_slow_consumer_inject(ctx, t):
    t.check_live()
    t.require_drive()
    ctx['touched'] = True
    ctx['argv'] = ' '.join(t.restart_with({'--test-consumer-delay-ms': t.cfg['delay_ms']}))
    time.sleep(5)


def fi_slow_consumer_observe(ctx, t):
    t0 = time.time()
    d = t.load_and_start(_panel('S'))
    obs = {'panel': d, 'panel_sec': round(time.time() - t0, 1), 'grab': t.grab_health()}
    obs['counts'] = _send_failed(obs['grab'])
    obs['result'] = t.cf('CF_GET_RESULT', timeout=60)
    obs['ip_health'] = t.ip_health()
    obs['nrestarts'] = t.r.nrestarts(TRANSIENT_UNIT)
    return obs


DISK_FULL_MANUAL = """需 sudo 的手動步驟（在 spark-03，只動測試 instance）：
  1. sudo mkdir -p /mnt/cfaoi_full && sudo mount -t tmpfs -o size=64m,uid=$(id -u) tmpfs /mnt/cfaoi_full
  2. fallocate -l 63M /mnt/cfaoi_full/fill || dd if=/dev/zero of=/mnt/cfaoi_full/fill bs=1M
  3. systemctl --user stop cfaoi-ip-prof；用 cfaoi-ip-prof 的命令列把 --output 換成 /mnt/cfaoi_full 啟動
     （systemd-run --user --unit cfaoi-ip-faultinj -p Restart=on-failure -p RestartSec=2 <命令列>）
  4. 送一片（CF_LOAD_RECIPE → CF_GRAB_START → CF_GET_RESULT），看 systemctl --user show -p NRestarts cfaoi-ip-faultinj
  5. 還原：systemctl --user stop cfaoi-ip-faultinj；sudo umount /mnt/cfaoi_full；systemctl --user start cfaoi-ip-prof"""


def fi_disk_full_inject(ctx, t):
    t.check_live()
    base = '~/cfaoi_faultinj/disk_full'
    # 使用者層：ext4 映像檔 + fuse2fs 掛載（不需 sudo）；沒有 fuse2fs → 需 sudo，給手動步驟
    have = t.r.sh('command -v fuse2fs >/dev/null && command -v mkfs.ext4 >/dev/null && test -w /dev/fuse && echo yes',
                  check=False).strip()
    if have != 'yes':
        ctx['needs_sudo'] = True
        raise GuardError('需 sudo：spark-03 沒有 fuse2fs（或 /dev/fuse 不可寫），無法在使用者層做小檔案系統。\n'
                         + DISK_FULL_MANUAL)
    mb = int(t.cfg['disk_mb'])
    ctx['touched'] = True
    t.r.sh(f'mkdir -p {base}/mnt && rm -f {base}/img && truncate -s {mb}M {base}/img && '
           f'mkfs.ext4 -q -F -m 0 {base}/img && fuse2fs -o fakeroot {base}/img {base}/mnt && '
           f'(dd if=/dev/zero of={base}/mnt/fill bs=1M 2>/dev/null; true) && df -h {base}/mnt | tail -1')
    ctx['mounted'] = base
    out = t.r.sh(f'readlink -f {base}/mnt').strip()
    ctx['argv'] = ' '.join(t.restart_with({'--output': out}))
    time.sleep(5)


def fi_disk_full_observe(ctx, t):
    obs = {'ip_health_0': t.ip_health(), 'nrestarts_0': t.r.nrestarts(TRANSIENT_UNIT)}
    if t.cfg.get('control') and t.cfg.get('grab'):
        t.require_drive()
        obs['panel'] = t.load_and_start(_panel('F'))
        obs['result'] = t.cf('CF_GET_RESULT', timeout=60)
    time.sleep(10)
    obs['ip_health_1'] = t.ip_health()
    obs['nrestarts_1'] = t.r.nrestarts(TRANSIENT_UNIT)
    obs['crash_loop'] = obs['nrestarts_1'] > obs['nrestarts_0']
    return obs


def fi_disk_full_restore(ctx, t):
    t.back_to_normal()
    if ctx.get('mounted'):
        b = ctx['mounted']
        t.r.sh(f'fusermount -u {b}/mnt || fusermount3 -u {b}/mnt; rm -f {b}/img', check=False)


def fi_stop_result_inject(ctx, t):
    t.check_live()
    t.require_drive()
    ctx['pid0'] = t.r.main_pid(t.cfg['service'])
    ctx['touched'] = True
    ctx['panel'] = t.load_and_start(_panel('R'))
    ctx['stop'] = t.cf('CF_STOP', timeout=30)


def fi_stop_result_observe(ctx, t):
    for _ in range(20):                         # 等 IP 重啟（MainPID 換了）
        if t.r.main_pid(t.cfg['service']) not in (0, ctx['pid0']):
            break
        time.sleep(1)
    obs = {'pid_before': ctx['pid0'], 'pid_after': t.r.main_pid(t.cfg['service']),
           'nrestarts': t.r.nrestarts(t.cfg['service'])}
    time.sleep(3)
    r = t.cf('CF_GET_RESULT', timeout=30)
    obs['result'] = r
    obs['verdict'] = classify_get_result(str(r.get('value') or '') if r.get('ok') else '')
    return obs


def classify_get_result(v):
    """CF_GET_RESULT 回應（OK|路徑們|缺陷數們|未檢 CCD|… / ERR|…）→ stop_then_result 的判定。"""
    if not v:
        return '待人判讀：Control 沒回應'
    f = v.split('|')
    if f[0] == 'ERR':
        return 'PASS：回 ERR'
    if f[0] != 'OK':
        return f'待人判讀：{v[:80]}'
    counts = [c for c in (f[2] if len(f) > 2 else '').split(',') if c.strip()]
    not_insp = (f[3] if len(f) > 3 else '').strip()
    if all(c.strip() == '0' for c in counts) and not not_insp:
        return 'FAIL：回 OK 且 0 缺陷（假 PASS，A1b）'
    if not_insp:
        return f'部分可接受：回 OK 但列了未檢 {not_insp}（待確認）'
    return f'待人判讀：回 OK 且有缺陷數 {",".join(counts)}（IP 重啟後還查得到這片？）'


def fi_stop_result_restore(ctx, t):
    if t.r.active(t.cfg['service']) != 'active':
        t.r.sc('start', t.cfg['service'])


def agent(hostport, cmd, params, timeout=70.0):
    r = jcmd(hostport, cmd, params, timeout=timeout)
    if r.get('status') != 'OK':
        raise RuntimeError(f'代理 {cmd} 失敗：{r.get("error")}')
    return r.get('data')


def fi_degrade_fail_inject(ctx, t):
    c = t.cfg
    if not c.get('grab_agent') or not c.get('grab'):
        raise GuardError('degrade_fail 要 --grab-agent（Grab 主機代理 8300）與 --grab（8100）')
    if not c.get('allow_grab_restart'):
        raise GuardError('degrade_fail 會改 Grab 送圖路由並重啟取像服務：確認是實驗室 Grab 後加 --allow-grab-restart')
    t.check_live()
    cur = agent(c['grab_agent'], 'ROUTES', {'action': 'get'})
    if not cur or cur.get('map') is None:
        raise GuardError('Grab 上沒有現行路由檔，無法保證還原 → 不做')
    if not cur.get('grab_uses_file'):
        raise GuardError('Grab 沒帶 --rdma-dest-map 路由檔，改路由不會生效 → 不做')
    ctx['saved_map'] = cur['map']
    dest = f"{c['ip_addr']}:{c['rdma_port']}"
    if _dest_port(dest) in PROTECTED_PORTS:
        raise GuardError('降級目標是正式埠')
    ctx['touched'] = True
    t.r.sc('stop', c['service'])                         # 目標不可達
    ctx['target_down'] = True
    agent(c['grab_agent'], 'ROUTES', {'action': 'set', 'map': {'default': dest}})
    ctx['routes_changed'] = True
    agent(c['grab_agent'], 'SERVICE', {'unit': c['grab_unit'], 'action': 'restart'})
    time.sleep(8)


def fi_degrade_fail_observe(ctx, t):
    obs = {'grab_health': t.grab_health(),
           'grab_arm': probe(jcmd, t.cfg['grab'], 'GRAB_ARM', {}, timeout=30.0)}
    arm = obs['grab_arm'].get('value') or {}
    obs['detected'] = arm.get('status') == 'ERR'
    obs['verdict'] = ('偵測到：GRAB_ARM 回 ERR ' + json.dumps(arm.get('detail', {}), ensure_ascii=False)[:160]
                      if obs['detected'] else 'FAIL：目標不可達但 GRAB_ARM 沒回 ERR（沒被偵測）')
    return obs


def fi_degrade_fail_restore(ctx, t):
    c = t.cfg
    errs = []
    if ctx.get('routes_changed'):
        try:
            agent(c['grab_agent'], 'ROUTES', {'action': 'set', 'map': ctx['saved_map']})
            agent(c['grab_agent'], 'SERVICE', {'unit': c['grab_unit'], 'action': 'restart'})
        except Exception as e:  # noqa: BLE001
            errs.append(f'路由還原失敗：{e}')
    if ctx.get('target_down'):
        try:
            t.back_to_normal()
        except Exception as e:  # noqa: BLE001
            errs.append(f'測試服務還原失敗：{e}')
    if errs:
        raise RuntimeError('；'.join(errs))


# 每個情境：預期正確行為 / 目前已知行為（引用 CF-AOI 問題與修正清單代號）
TEST_SCENARIOS = {
    'spark_hang': dict(
        symptom='產線突然停住：上位機送料後一直等不到結果，Control 的 IP 燈還是綠的，Grab 也沒報錯。',
        expected='IP 心跳逾時 → Control 連續 2 次判離線、CF_READY 未就緒、P01 卡；Grab 送圖有逾時可中斷、8100 照答、'
                 'GRAB_STOP 不卡；SIGCONT 後自動恢復，下一片正常。',
        known='A6（B5）poll_one 無逾時、RNR 無限重試 → Grab 取像執行緒與 GRAB_STOP 會一起卡；'
              'A9（K2）Control 心跳在 IsBusy 時當存活、整片 30 s 節拍無偵測；A10 GRAB_* 呼叫沒逾時。',
        inject=fi_spark_hang_inject, observe=fi_spark_hang_observe, restore=fi_spark_hang_restore, settle=0),
    'rdma_mid_disconnect': dict(
        symptom='取像到一半 Spark 那邊程式重開了，這片結果怪怪的，下一片好像也沒有圖。',
        expected='這片 panel_report 記到 send_failed>0、complete=false → CF_GET_RESULT 把這台列待確認（P05）；'
                 '下一片 GRAB_START 前發現 RDMA 已斷 → 重 ARM 重連，或回 ERR（不可回 OK 卻沒送圖）。',
        known='A7（B2）斷線後每張靜默丟棄、不重連，armed 狀態 GRAB_START 不查連線；N4 下一片 GRAB_START 仍回 OK'
              '（grab_flow.h:185）；C4 斷線瞬間在途 4 張算已送；A11 IP 重啟後結果夾索引清空。',
        inject=fi_mid_disconnect_inject, observe=fi_mid_disconnect_observe, restore=fi_restart_restore, settle=2),
    'slow_consumer': dict(
        symptom='最近每片結果都比較慢回來，有時候某幾台相機的影像缺一段。',
        expected='背壓一路傳回 Grab 時要看得見：panel_report stitch_dropped / 缺張計入、CF_GET_RESULT 把不完整的台列待確認；'
                 '片逾時有偵測；IP 不重啟（NRestarts 不變）。',
        known='A5 單 QP 吞吐不足；A6 poll_one 卡 → 取像執行緒卡 → 驅動緩衝滿 → BlockID 缺口；A8 掉一張後 slice 編號全錯位；'
              'A9 整片超過節拍無偵測。',
        inject=fi_slow_consumer_inject, observe=fi_slow_consumer_observe, restore=fi_restart_restore, settle=2),
    'disk_full': dict(
        symptom='Spark 硬碟滿了之後，IP 燈一直紅綠閃，結果都拿不到。',
        expected='寫檔失敗要被接住（error_code）→ 記 incident / 回 ERR，IP 程式不退出、不崩潰循環（NRestarts 不增加），'
                 'CHECK_HEALTH 照答並回報磁碟問題。',
        known='C8 磁碟滿時 result_saver create_directories 丟例外 → 崩潰循環（result_saver.cpp:314）；'
              '8200 參數型別錯也會整支重啟（control_server.cpp:433）。',
        inject=fi_disk_full_inject, observe=fi_disk_full_observe, restore=fi_disk_full_restore, settle=2,
        manual=DISK_FULL_MANUAL),
    'stop_then_result': dict(
        symptom='上位機每片都會送 CF_STOP，之後再要結果，有時候回來是 0 顆缺陷、判 OK。',
        expected='CF_STOP 讓 IP 重啟後，CF_GET_RESULT 查不到這片 → 回 ERR（P08），絕不可回 OK|…|0。',
        known='A1b 已修（6be542b）：panel_known=false 且無結果夾 → ERR；但 A11：IP 依設計在 Grab 斷線（CF_STOP）後退出重啟，'
              '記憶體裡的結果夾索引清空 → 結果還在磁碟卻查不到（長期修法：索引落地或不退出）。',
        inject=fi_stop_result_inject, observe=fi_stop_result_observe, restore=fi_stop_result_restore, settle=1),
    'degrade_fail': dict(
        symptom='Spark 壞了一台，按了「單 Spark 降級」之後還是全部沒結果，按「恢復」也回不去。',
        expected='降級目標不可達 → 降級前檢查擋下，或執行中失敗時把已改的路由回滾、重啟 Grab 回原狀；'
                 '至少 GRAB_ARM 回 ERR（detail.dest 指出哪個目的地）讓 Control 開卡。',
        known='C11 單 Spark 降級中途失敗不回滾路由、不檢查是否生產中；N3 失敗後路由半改、按「恢復」不會還原'
              '（DegradeService.cs:222,227,295）。本情境以節點代理 ROUTES/SERVICE 重現 Control 降級的 Grab 端動作。',
        inject=fi_degrade_fail_inject, observe=fi_degrade_fail_observe, restore=fi_degrade_fail_restore, settle=1),
}


def test_scenarios(cfg=None, remote=None):
    """把 TEST_SCENARIOS 綁上 TestTarget → 與舊情境同格式（inject/restore 收 ctx）。防呆在建 TestTarget 時與注入前各做一次。"""
    cfg = dict(TEST_CFG, **(cfg or {}))
    out = {}
    for name, sc in TEST_SCENARIOS.items():
        def bind(fn):
            def f(ctx):
                t = ctx.get('t')
                if t is None:
                    t = ctx['t'] = TestTarget(cfg, remote)
                return fn(ctx, t)
            return f
        d = dict(sc)
        d['inject'] = bind(sc['inject'])
        d['observe'] = bind(sc['observe'])
        rest = sc['restore']

        def restore(ctx, rest=rest):
            if ctx.get('t') is None or not ctx.get('touched'):   # 防呆拒絕 / 還沒動到任何東西 → 不需要還原
                return
            return rest(ctx, ctx['t'])
        d['restore'] = restore
        d['test_instance'] = True
        d['recovered'] = lambda ctx: ctx['t'].recovered() if ctx.get('t') else None
        out[name] = d
    return out


# 每個情境：(症狀描述（線上人員看到的）, 注入, 還原, 等待秒數)
def scenarios(cfg=None, remote=None):
    st = {}

    def sw_do(fn):
        with Switch() as sw:
            return fn(sw)

    st['cam_missing'] = dict(
        symptom='Control 主畫面 CCD05 一直沒有影像，其他相機正常；產線停在等待取像。',
        inject=lambda ctx: (ctx.__setitem__('port', cam_port('CCD05')), sw_do(lambda s: s.shutdown(ctx['port'], True))),
        restore=lambda ctx: sw_do(lambda s: s.shutdown(ctx['port'], False)), settle=6)
    # 5945 不支援入方向限速（qos lr inbound → The operation is not supported，2026-10-05 實測）→ 改用最大框長：
    # 相機送 jumbo 封包，該埠最大框長調成 1536 → 大封包被交換機丟（= 換別牌交換機沒開 jumbo 的典型狀況）
    st['packet_loss'] = dict(
        symptom='CCD03 的影像有時候缺一截、有黑色橫條，結果圖常判 NG，其他相機正常。',
        inject=lambda ctx: (ctx.__setitem__('port', cam_port('CCD03')),
                            sw_do(lambda s: s._sys(f'interface {ctx["port"]}', 'jumboframe enable 1536', 'quit'))),
        restore=lambda ctx: sw_do(lambda s: s._sys(f'interface {ctx["port"]}', 'jumboframe enable 9416', 'quit')), settle=3)
    st['param_drift'] = dict(
        symptom='CCD02 的影像比其他台暗很多，缺陷數也變得很奇怪；昨天有人來調過機。',
        inject=lambda ctx: set_expo('CCD02', 10.0), restore=lambda ctx: set_expo('CCD02', 70.0), settle=1)
    st['uplink_down'] = dict(
        symptom='開機後 Control 顯示所有相機都沒有影像，Grab 燈號是綠的。',
        inject=lambda ctx: (ctx.__setitem__('port', baseline()['uplink']), sw_do(lambda s: s.shutdown(ctx['port'], True))),
        restore=lambda ctx: sw_do(lambda s: s.shutdown(ctx['port'], False)), settle=8)
    st['switch_reset'] = dict(
        symptom='交換機壞掉換了一台新的（或被重置過），接回去後有兩台相機（CCD05、CCD06）一直連不上，線都換過了還是一樣。',
        inject=lambda ctx: (ctx.__setitem__('port', cam_port('CCD05')), sw_do(lambda s: s.speed(ctx['port'], None))),
        restore=lambda ctx: sw_do(lambda s: s.speed(ctx['port'], '1000')), settle=8)
    st['ip_down'] = dict(
        symptom='上位機送料後一直沒有結果回來，Control 的 IP 燈是紅的，Grab 燈是綠的。是不是 Grab 跟 Spark 中間的線壞了？',
        inject=lambda ctx: ssh('systemctl --no-ask-password stop cfaoi-ip-production'),
        restore=lambda ctx: ssh('systemctl --no-ask-password start cfaoi-ip-production'), settle=3)
    # ── 第二輪（2026-10-05）──
    st['cam_ip_changed'] = dict(
        symptom='CCD04 沒有影像，可是交換機燈有亮、相機燈也有亮，線也重插過了。',
        inject=lambda ctx: force_ip(ctx, 'CCD04', '192.168.6.4'),
        restore=lambda ctx: force_ip(ctx, 'CCD04', '192.168.5.4'), settle=3)
    st['dup_name'] = dict(
        symptom='剛換了一台相機（CCD06 的位置），換完之後 CCD06 沒有影像，而且 CCD03 的影像好像怪怪的。',
        inject=lambda ctx: rename(ctx, 'CCD06', 'CCD03'),
        restore=lambda ctx: rename(ctx, ctx['mac'], 'CCD06'), settle=2)
    st['cam_busy'] = dict(
        symptom='按開始取像之後 CCD02 一直失敗，其他台都正常；早上工程師有來看過相機。',
        inject=lambda ctx: hold_ccp(ctx, 'CCD02'), restore=release_ccp, settle=2)
    st['line_rate'] = dict(
        symptom='CCD01 拍出來的影像好像被壓扁/拉長了，跟旁邊相機接不起來，缺陷位置也對不上。',
        inject=lambda ctx: set_lrate(ctx, 'CCD01', 11001.1),
        restore=lambda ctx: set_lrate(ctx, 'CCD01', None), settle=1)
    st['grab_down'] = dict(
        symptom='Control 上 Grab 的燈是紅的，按什麼都沒反應，相機看起來都有開。',
        inject=lambda ctx: subprocess.run(['systemctl', '--no-ask-password', 'stop', 'cfaoi-grab'], check=True),
        restore=lambda ctx: subprocess.run(['systemctl', '--no-ask-password', 'start', 'cfaoi-grab'], check=True), settle=3)
    st['ip_offline_mode'] = dict(
        symptom='昨天工程師在調參數，今天開線送料後一直沒有結果，Control 的 IP 燈是綠的。',
        inject=lambda ctx: ssh('systemctl --no-ask-password start cfaoi-ip-offline'),
        restore=lambda ctx: ssh('systemctl --no-ask-password start cfaoi-ip-production'), settle=4)
    st['ini_changed'] = dict(
        symptom='重開機之後，暗的缺陷好像都抓不到了，以前會抓到的點現在都沒有；最近有人動過 Spark。',
        inject=lambda ctx: ssh("cd ~/Addis/cf-aoi && sed -i 's/^DTH = 0.60/DTH = 0.30/' ip/config/default_zone.ini && grep '^DTH' ip/config/default_zone.ini"),
        restore=lambda ctx: ssh('cd ~/Addis/cf-aoi && git checkout -- ip/config/default_zone.ini && git status --porcelain ip/config'),
        settle=1, triage_args=('--gpu',))
    st.update(test_scenarios(cfg, remote))
    return st


def _jsonable(v):
    try:
        json.dumps(v, ensure_ascii=False)
        return True
    except (TypeError, ValueError):
        return False


def run_one(name, sc, out, triage_fn=None, sleep=time.sleep, run_triage=True):
    """注入 → 等穩定 → （觀察）→ 跑健檢 → finally 一定還原 → 再確認恢復。triage_fn / sleep 可注入（單元測試用）。"""
    triage_fn = triage_fn or triage
    print(f'═══ {name} ═══ 症狀：{sc["symptom"]}', flush=True)
    ctx, res = {}, {'scenario': name, 'symptom': sc['symptom']}
    for k in ('expected', 'known'):
        if sc.get(k):
            res[k] = sc[k]
    try:
        sc['inject'](ctx)
        res['injected'] = {k: v for k, v in ctx.items()
                           if isinstance(v, (str, int, float, bool, type(None)))}
        sleep(sc['settle'])
        if sc.get('observe'):
            res['observe'] = {k: v for k, v in (sc['observe'](ctx) or {}).items() if _jsonable(v)}
        if run_triage:
            res['fault'] = triage_fn(name, out, sc.get('triage_args', ()))
            print('  健檢：' + ('；'.join(res['fault']['problems']) or '（沒有異常！）'), flush=True)
    except Exception as e:  # noqa: BLE001
        res['error'] = f'{e.__class__.__name__}: {e}'
        res['refused'] = isinstance(e, GuardError)
        print('  ✗', res['error'], flush=True)
    finally:
        try:
            sc['restore'](ctx)
            res['restored'] = True
        except Exception as e:  # noqa: BLE001
            res['restored'] = False
            res['restore_error'] = str(e)
            print(f'  ⚠⚠ 還原失敗：{e} —— 需手動處理！', flush=True)
    if res.get('refused') and not ctx.get('touched'):
        pass                                    # 防呆拒絕、什麼都沒動 → 不用等、不用再健檢
    else:
        sleep(sc['settle'] + 6)
        if sc.get('recovered'):
            try:
                res['recovered'] = sc['recovered'](ctx)
            except Exception as e:  # noqa: BLE001
                res['recovered'] = {'ok': False, 'error': str(e)}
        if run_triage:
            res['after'] = triage_fn(name + '.after', out)
            print('  還原後：' + ('；'.join(res['after']['problems']) or '正常'), flush=True)
    with open(os.path.join(out, f'{name}.json'), 'w', encoding='utf-8') as f:
        json.dump(res, f, ensure_ascii=False, indent=1, default=str)
    return res


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument('action', choices=['list', 'run', 'show'])
    ap.add_argument('names', nargs='*')
    ap.add_argument('--out', default=os.path.expanduser('~/cfaoi_logs/fault_exp'))
    g = ap.add_argument_group('測試 instance（第三輪情境）')
    g.add_argument('--spark-host', default=TEST_CFG['spark_host'], help='SSH 目標（預設 spark-03）')
    g.add_argument('--ip-addr', default=TEST_CFG['ip_addr'], help='從這台連測試 IP 控制埠的位址')
    g.add_argument('--test-service', default=TEST_CFG['service'])
    g.add_argument('--test-scope', choices=['user', 'system'], default=TEST_CFG['scope'])
    g.add_argument('--test-rdma-port', type=int, default=TEST_CFG['rdma_port'])
    g.add_argument('--test-ctl-port', type=int, default=TEST_CFG['ctl_port'])
    g.add_argument('--control', help='Control 測試副本 host:8787（它的 IP 要設成測試 instance）')
    g.add_argument('--grab', help='測試 Grab host:8100（送圖目的地必須全是測試埠）')
    g.add_argument('--grab-agent', help='degrade_fail：Grab 主機節點代理 host:8300')
    g.add_argument('--grab-unit', default=TEST_CFG['grab_unit'])
    g.add_argument('--allow-grab-restart', action='store_true', help='degrade_fail 允許改路由並重啟 Grab（只限實驗室）')
    g.add_argument('--recipe', default=TEST_CFG['recipe'])
    g.add_argument('--hang-sec', type=float, default=TEST_CFG['hang_sec'])
    g.add_argument('--delay-ms', type=int, default=TEST_CFG['delay_ms'])
    g.add_argument('--disk-mb', type=int, default=TEST_CFG['disk_mb'])
    g.add_argument('--no-triage', action='store_true', help='不跑一鍵健檢（只做注入 / 觀察 / 還原）')
    a = ap.parse_args(argv)
    cfg = dict(spark_host=a.spark_host, ip_addr=a.ip_addr, service=a.test_service, scope=a.test_scope,
               rdma_port=a.test_rdma_port, ctl_port=a.test_ctl_port, control=a.control, grab=a.grab,
               grab_agent=a.grab_agent, grab_unit=a.grab_unit, allow_grab_restart=a.allow_grab_restart,
               recipe=a.recipe, hang_sec=a.hang_sec, delay_ms=a.delay_ms, disk_mb=a.disk_mb)
    st = scenarios(cfg)
    if a.action == 'list':
        for k, v in st.items():
            print(f'{k:20} {"[測試 instance] " if v.get("test_instance") else ""}{v["symptom"]}')
        return 0
    if a.action == 'show':
        for n in a.names or [k for k, v in st.items() if v.get('test_instance')]:
            v = st[n]
            print(f'═══ {n} ═══\n症狀：{v["symptom"]}\n預期正確行為：{v.get("expected", "—")}\n'
                  f'目前已知行為：{v.get("known", "—")}' + (f'\n{v["manual"]}' if v.get('manual') else '') + '\n')
        return 0
    unknown = [n for n in a.names if n != 'all' and n not in st]
    if unknown:
        print(f'✗ 沒有這些情境：{unknown}（用 list 看）')
        return 2
    if any(st[n].get('test_instance') for n in a.names if n in st) or a.names in ([], ['all']):
        try:
            guard_cfg(dict(TEST_CFG, **cfg))
        except GuardError as e:
            print(f'✗ {e}')
            return 3
    os.makedirs(a.out, exist_ok=True)
    names = list(st) if a.names in ([], ['all']) else a.names
    for n in names:
        run_one(n, st[n], a.out, run_triage=not a.no_triage)
    return 0


if __name__ == '__main__':
    sys.exit(main())
