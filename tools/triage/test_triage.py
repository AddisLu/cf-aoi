#!/usr/bin/env python3
"""離線測試一鍵健檢的判斷邏輯（不需交換機/相機/Spark）：解析與決策用假資料驗。

涵蓋：Switch 類別方法齊全（防止模組層函式插進類別中間把類別切斷 —— 2026-10-05 實際踩到）、
交換機輸出解析（含 console 亂碼）、MAC 容錯比對、設定共識比對不誤報、Xid 硬體/程式分類、
RDMA 決策表（線 / 設定 / MTU / IP 程式 / 正常）、報告輸出結論排序。
跑法：python3 tools/triage/test_triage.py   預期「全數通過」、exit 0
"""
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import cfaoi_triage as T  # noqa: E402
import switch_console as S  # noqa: E402

FAIL = []


def check(name, cond, detail=''):
    print(f"  {'PASS' if cond else 'FAIL'}  {name}{('  — ' + str(detail)) if detail and not cond else ''}")
    if not cond:
        FAIL.append(name)


print('1. 交換機模組')
need = {'cmd', 'ports', 'macs', 'counters', 'running_config', 'config_lines', 'config_consensus', 'shutdown', 'rate_limit', 'speed'}
check('Switch 類別方法齊全', need <= set(dir(S.Switch)), need - set(dir(S.Switch)))
check('find_port 在模組層', callable(getattr(S, 'find_port', None)))


class FakeSw(S.Switch):
    def __init__(self, outputs):
        self.outputs = outputs           # cmd → list of outputs（依序）
        self.n = {}

    def cmd(self, c, wait=3.0):
        i = self.n.get(c, 0)
        self.n[c] = i + 1
        o = self.outputs.get(c, [''])
        return o[min(i, len(o) - 1)]


brief = """Interface            Link Speed     Duplex Type PVID Description
HGE1/0/25            UP   100G(a)   F(a)   A    1    uplink
WGE1/0/35            UP   1G        F(a)   A    1
WGE1/0/33            UP   1G        F(a)   A    1
WGE1/0/35            ADM  1G        A      A    1
WGE1/0/37            DOWN 1G        A      A    1
"""
sw = FakeSw({'display interface brief': [brief]})
p = sw.ports()
check('埠狀態解析（UP/ADM/DOWN）', p.get('WGE1/0/35', {}).get('link') == 'ADM' and p['HGE1/0/25']['speed'] == '100G(a)', p)
cnt = """ Input (total):  1592847 packets, 14280776156 bytes
 Input:  26 i~puu errors, 0 runts, 26 giants, 0 throttles
\t 3 CRC, 0 frame, - overruns, 0 aborts
 Output (total): 25406 packets, 2905307 bytes
 Output: 0 output errors, - underruns, 0 buffer failures
Maximum frame length: 9416
1000Mbps-speed mode, full-duplex mode
Current state: UP
Curr�nt system time:2001-01-07 10:24:32"""
c = FakeSw({'display interface WGE1/0/35': [cnt]}).counters('WGE1/0/35')
check('計數解析容忍亂碼（i~puu errors）', c.get('in_err') == 26 and c.get('crc') == 3 and c.get('speed_mbps') == 1000, c)
check('交換機年份（亂碼也解析）', c.get('sys_year') == 2001, c)
tbl = {'00:30:53:54:e3:19': 'WGE1/0/43', '00:30:53:54:e3:15': 'WGE1/0/33'}
check('MAC 完全相同才對到', S.find_port('00:30:53:54:e3:19', tbl) == 'WGE1/0/43' and S.find_port('00-30-53-54-E3-19', tbl) == 'WGE1/0/43')
check('連號相機 MAC 差 1 字不可錯配（CCD05 e3:16 ≠ CCD01 e3:19）', S.find_port('00:30:53:54:e3:16', tbl) is None)
macs_txt = ['0030-5354-e316   1        Learned        WGE1/0/35   AGING\n', '0030-5754-e316   1        Learned        WGE1/0/35   AGING\n',
            '0030-5354-e316   1        Learned        WGE1/0/35   AGING\n']
macs_txt[1] = '0030-5354-e316   1        Learned        HGE3/0/25   AGING\n'   # 埠欄亂碼（實測）
m3 = FakeSw({'display mac-address': macs_txt, 'display interface brief': [brief]}).macs()
check('MAC 表讀 3 次取聯集（一次讀錯仍找得到）', S.find_port('00:30:53:54:e3:16', m3) == 'WGE1/0/35', m3)

cfg = "#\ninterface Twenty-FiveGigE1/0/35\n port link-mode bridge\n speed 1000\n stp edged-port\n#\n sysname SW\n"
garbled = cfg.replace('stp edged-port', 'stp edgcd-port')
sw = FakeSw({'display current-configuration': [cfg, garbled, cfg]})
stable, union, noisy = sw.config_consensus(3)
check('共識：亂碼行不進 stable、原行仍在', 'interface Twenty-FiveGigE1/0/35 | stp edged-port' in stable
      and any('edgcd' in x for x in union) and noisy)
check('設定行帶段落', any(x.startswith('interface Twenty-FiveGigE1/0/35 | speed 1000') for x in stable), stable)

print('2. Xid 分類')
lines = ['2026-09-29T23:51:31+08:00 k: NVRM: Xid (PCI:000f:01:00): 13, Graphics SM Warp Exception',
         '2026-09-30T06:38:55+08:00 k: NVRM: Xid (PCI:000f:01:00): 31, pid=1, name=ccl_bench, channel 0x1e',
         '2026-10-01T01:00:00+08:00 k: NVRM: Xid (PCI:000f:01:00): 79, GPU has fallen off the bus']
x = T.parse_xid(lines)
check('解析 Xid 碼與程式名', [(c, p) for c, p, _ in x] == [(13, ''), (31, 'ccl_bench'), (79, '')], x)
check('79 = 硬體類、13/31 = 程式類', 79 in T.XID_HW and 13 not in T.XID_HW and 31 in T.XID_APP)

print('3. RDMA 決策表')


def rdma_case(carrier, ping, jumbo, spark, iph=True):
    rep = T.Report()
    T.nic_with_ip = lambda prefix: 'enp1s0f0np0'
    T.sysfs = lambda nic, name, default=None: {'carrier': '1' if carrier else '0', 'speed': '100000', 'mtu': '9000'}.get(name, default)
    T.run = lambda cmd, timeout=20, shell=False: ((0 if ping else 1, '', '') if cmd[0] == 'ping' and '8972' not in cmd
                                                   else (0 if jumbo else 1, '', '') if cmd[0] == 'ping'
                                                   else (0, 'link rocep1s0f0/1 state ACTIVE physical_state LINK_UP netdev enp1s0f0np0', ''))
    T.ssh_spark = lambda script, timeout=25: (0, '\n'.join(f'{k}={v}' for k, v in spark.items()), '') if spark else (255, '', 'x')
    T.tcp_cmd = lambda addr, cmd, params=None, timeout=5.0: {'status': 'OK'} if iph else None
    T.check_rdma(rep, None, {}, None)
    return rep.items[0]


ok_sp = dict(carrier='1', mtu='9000', rdma='state ACTIVE', svc='active', svc_off='inactive', listen='4')
r = rdma_case(False, False, False, None)
check('無 link → 判「線或 Spark 沒開機」', r['level'] == 'FAIL' and '線' in r['title'], r['title'])
r = rdma_case(True, False, False, None)
check('有 link 不通 → 判「設定問題，不是線」', '不是線' in r['title'], r['title'])
r = rdma_case(True, True, False, ok_sp)
check('大封包不通 → MTU', 'MTU' in r['title'], r['title'])
r = rdma_case(True, True, True, dict(ok_sp, svc='inactive'))
check('IP 服務停 → 判「機器/程式，不是線」', '不是線' in r['title'] and 'IP 程式' in r['title'], r['title'])
r = rdma_case(True, True, True, ok_sp)
check('全部正常 → OK', r['level'] == 'OK', r)

print('4. 主機檢查')


def host_case(mtu='9000', fwd='1', route='192.168.10.1 via 192.168.3.2 dev enp1s0f0np0', disk='29', skew=0.0):
    import builtins, io
    rep = T.Report()
    T.nic_with_ip = lambda prefix: 'eth0'
    T.sysfs = lambda nic, name, default=None: mtu if name == 'mtu' else default
    real_open = builtins.open
    builtins.open = lambda f, *a, **k: io.StringIO(fwd) if f == '/proc/sys/net/ipv4/ip_forward' else real_open(f, *a, **k)
    T.ssh_spark = lambda script, timeout=25: (0, f'route={route}\ndisk={disk}\nnow={T.time.time() + skew}\n', '')
    try:
        T.check_host(rep, None, {}, None)
    finally:
        builtins.open = real_open
    return [(i['level'], i['title']) for i in rep.items]


r = host_case()
check('主機全正常 → OK', r and r[-1][0] == 'OK', r)
r = host_case(mtu='1500')
check('網卡 MTU 1500 → FAIL', any(l == 'FAIL' and 'MTU 1500' in t for l, t in r), r)
r = host_case(fwd='0')
check('ip_forward=0 → FAIL（Control 連不到 Spark）', any(l == 'FAIL' and 'ip_forward=0' in t for l, t in r), r)
r = host_case(route='192.168.10.1 via 100.64.0.1 dev tailscale0')
check('Spark 沒有回程路由 → FAIL', any(l == 'FAIL' and '回 Control 的路由' in t for l, t in r), r)
r = host_case(disk='96')
check('Spark 磁碟 96% → FAIL', any(l == 'FAIL' and '96%' in t for l, t in r), r)
r = host_case(disk='88')
check('Spark 磁碟 88% → WARN', any(l == 'WARN' and '88%' in t for l, t in r), r)
r = host_case(skew=5.0)
check('時間差 5 秒 → WARN', any(l == 'WARN' and '時間差' in t for l, t in r), r)

print('5. 取像：多台掉封包收斂成共用根因')
import threading, types


def capture_case(stats_by_ccd, mtu='9000'):
    class Cam:
        def __init__(self, st):
            self.stats, self.lock = st, threading.Lock()
        def ready(self):
            return True
        def list_features(self):
            return [{'key': 'expo', 'value': 70.0}, {'key': 'gain', 'value': 256}, {'key': 'lrate', 'value': 12004.8}]
    ca = types.SimpleNamespace(MAX_CAMS=6, STATE_LOCK=threading.Lock(), CAMS={}, start_cams=lambda ips: ips, stop_cams=lambda: None)
    devs = []
    for i, (ccd, st) in enumerate(sorted(stats_by_ccd.items())):
        ip = f'192.168.5.{int(ccd[3:])}'
        ca.CAMS[ip] = Cam(st)
        devs.append({'ip': ip, 'mac': f'00:00:00:00:00:{i:02x}', 'user_id': ccd, 'kind': 'basler', 'busy': False})
    sys.modules['cam_align'] = ca
    T.nic_with_ip = lambda prefix: 'eth1'
    T.sysfs = lambda nic, name, default=None: mtu if name == 'mtu' else default
    T.nic_stats = lambda nic: {}
    rep = T.Report()
    rep.facts.update(_devs=devs, grab_health={})
    T.check_capture(rep, None, {}, types.SimpleNamespace(capture_sec=0))
    return [(i['level'], i['title']) for i in rep.items if i['area'] == '取像']


bad = {'frames': 4, 'complete': 60.0, 'lost': 1, 'mean': 2.8, 'err': ''}
good = {'frames': 4, 'complete': 100.0, 'lost': 0, 'mean': 2.8, 'err': ''}
r = capture_case({f'CCD0{i}': dict(bad) for i in range(1, 7)}, mtu='1500')
check('6 台掉封包 + MTU 1500 → 收斂成 1 條共用根因', len([t for l, t in r if '掉封包' in t]) == 1 and any('6 台相機同時掉封包' in t for l, t in r), r)
r = capture_case({'CCD01': dict(bad), **{f'CCD0{i}': dict(good) for i in range(2, 7)}})
check('只有 CCD01 掉封包 → 仍逐台報（不收斂）', [t for l, t in r if '掉封包' in t] == ['CCD01 掉封包（影像不完整）'], r)
sys.modules.pop('cam_align', None)

print('6. 報告輸出')
rep = T.Report()
rep.add('相機', 'OK', '相機 6 台都在')
rep.add('RDMA', 'WARN', '某注意事項', cause='c', action='a')
rep.add('相機', 'FAIL', 'CCD05 不見了', cause='線', action='重插', who='設備工程')
md = T.render(rep, 'TEST')
check('結論列出異常與注意（異常在前）', md.index('CCD05 不見了') < md.index('某注意事項') and '❌ 1 項異常' in md)
check('worst = FAIL', rep.worst() == 0)

print('7. 故障注入（第三輪測試 instance 情境；純邏輯，不連任何真機）')
import tempfile  # noqa: E402
import fault_inject as F  # noqa: E402

NEW6 = ['spark_hang', 'rdma_mid_disconnect', 'slow_consumer', 'disk_full', 'stop_then_result', 'degrade_fail']
st = F.scenarios()
check('6 個新情境都註冊', all(n in st for n in NEW6), [n for n in NEW6 if n not in st])
check('舊 13 個情境還在', all(n in st for n in ('cam_missing', 'ip_down', 'ini_changed', 'grab_down')))
for n in NEW6:
    sc = st[n]
    check(f'{n}：有 inject / observe / restore / 預期 / 已知 / 測試 instance 標記',
          all(callable(sc.get(k)) for k in ('inject', 'observe', 'restore'))
          and sc.get('expected') and sc.get('known') and sc.get('test_instance'))
codes = {'spark_hang': 'A6', 'rdma_mid_disconnect': 'A7', 'disk_full': 'C8', 'stop_then_result': 'A1b',
         'degrade_fail': 'C11', 'slow_consumer': 'A9'}
check('已知行為引用問題清單代號', all(c in st[n]['known'] for n, c in codes.items()),
      {n: c for n, c in codes.items() if c not in st[n]['known']})


def refused(cfg):
    try:
        F.guard_cfg(dict(F.TEST_CFG, **cfg))
        return False
    except F.GuardError:
        return True


check('防呆：cfaoi-ip-production 拒絕', refused({'service': 'cfaoi-ip-production'}))
check('防呆：cfaoi-ip-manual 拒絕', refused({'service': 'cfaoi-ip-manual'}))
check('防呆：正式 RDMA 埠 18515 拒絕', refused({'rdma_port': 18515}))
check('防呆：正式控制埠 8200 拒絕', refused({'ctl_port': 8200}))
check('防呆：測試 instance（cfaoi-ip-prof 18516/8201）放行', not refused({}))


def argv_refused(argv):
    try:
        F.guard_argv(argv, F.TEST_CFG)
        return False
    except F.GuardError:
        return True


check('命令列沒帶埠（= 程式預設正式埠）拒絕', argv_refused(['cfaoi_ip', '--mode', 'rdma-process']))
check('命令列 --rdma-port 18515 拒絕', argv_refused(['cfaoi_ip', '--rdma-port', '18515', '--control-port', '8201']))
check('命令列測試埠放行', not argv_refused(['cfaoi_ip', '--rdma-port', '18516', '--control-port=8201']))
check('空命令列（讀不到）拒絕', argv_refused([]))
try:
    F.guard_pid(123, [99, 123])
    check('PID 屬正式服務拒絕', False)
except F.GuardError:
    check('PID 屬正式服務拒絕（guard_pid）', True)
try:
    F.guard_grab_dests({'rdma_dest': '192.168.17.1:18516',
                        'rdma_dests': [{'dest': '192.168.17.1:18516'}, {'dest': '192.168.3.1:18515'}]}, F.TEST_CFG)
    check('Grab 送圖目的地含正式埠 → 拒絕驅動取像', False)
except F.GuardError:
    check('Grab 送圖目的地含正式埠 → 拒絕驅動取像', True)
check('Grab 送圖目的地全是測試埠 → 放行',
      F.guard_grab_dests({'rdma_dest': '192.168.17.1:18516', 'rdma_dests': [{'dest': '192.168.17.1:18516'}]}, F.TEST_CFG))
es = ('{ path=/home/a/cfaoi_ip ; argv[]=/home/a/cfaoi_ip --mode rdma-process --rdma-port 18516 --control-port 8201 '
      '--output /home/a/out ; ignore_errors=no ; start_time=[n/a] }')
av = F.parse_execstart(es)
check('ExecStart 解析', av[:2] == ['/home/a/cfaoi_ip', '--mode'] and av[-1] == '/home/a/out', av)
nv = F.with_args(av, {'--output': '/x', '--test-consumer-delay-ms': 400})
check('with_args：換 --output、補延遲參數、埠不動', nv[nv.index('--output') + 1] == '/x'
      and nv[-2:] == ['--test-consumer-delay-ms', '400'] and F.argv_ports(nv)['--rdma-port'] == 18516, nv)
check('CF_GET_RESULT：ERR → PASS', F.classify_get_result('ERR|||||||||result unavailable').startswith('PASS'))
check('CF_GET_RESULT：OK 0 缺陷無未檢 → 假 PASS', F.classify_get_result('OK|a.xml|0,0|').startswith('FAIL'))
check('CF_GET_RESULT：OK 但列未檢 → 不算假 PASS', not F.classify_get_result('OK|a.xml|0|CCD05').startswith('FAIL'))


class FakeRemote:
    """記錄所有遠端命令；可指定正式服務 PID 與測試服務命令列。"""
    def __init__(self, test_argv, prod_pids=(), test_pid=4242):
        self.calls, self.test_argv, self.prod_pids, self.test_pid = [], test_argv, list(prod_pids), test_pid

    def sh(self, cmd, timeout=60, check=True):
        self.calls.append(cmd)
        return ''

    def sc(self, *a, check=True):
        self.calls.append('systemctl ' + ' '.join(a))
        return ''

    def main_pid(self, unit):
        return self.test_pid

    def nrestarts(self, unit):
        return 0

    def active(self, unit):
        return 'inactive'

    def cmdline(self, pid):
        return self.test_argv

    def protected_pids(self):
        return self.prod_pids

    def exec_argv(self, unit):
        return self.test_argv


TEST_ARGV = ['cfaoi_ip', '--mode', 'rdma-process', '--rdma-port', '18516', '--control-port', '8201']
tmp = tempfile.mkdtemp(prefix='fi_')
nosleep = (lambda s: None)
fake_triage = (lambda tag, out, extra=(): {'exit': 0, 'problems': []})

# (a) 測試 instance 其實跑著正式埠 → 注入前拒絕、沒有任何 kill / stop
fr = FakeRemote(['cfaoi_ip', '--mode', 'rdma-process'])
res = F.run_one('spark_hang', F.scenarios(remote=fr)['spark_hang'], tmp, fake_triage, nosleep, run_triage=False)
check('行程用正式埠 → spark_hang 拒絕且沒送任何 kill', res.get('refused') and not any('kill' in c for c in fr.calls), fr.calls)
# (b) PID 是正式服務的 → 拒絕
fr = FakeRemote(TEST_ARGV, prod_pids=[4242])
res = F.run_one('spark_hang', F.scenarios(remote=fr)['spark_hang'], tmp, fake_triage, nosleep, run_triage=False)
check('PID 屬正式服務 → 拒絕且沒送 kill', res.get('refused') and not any('kill' in c for c in fr.calls), fr.calls)
# (c) 正常注入：SIGSTOP 後觀察出錯，finally 一定 SIGCONT
fr = FakeRemote(TEST_ARGV)
sc = dict(F.scenarios(remote=fr)['spark_hang'])


def boom(ctx):
    raise RuntimeError('觀察中途出錯')


sc['observe'] = boom
res = F.run_one('spark_hang', sc, tmp, fake_triage, nosleep, run_triage=False)
stop_i = next((i for i, c in enumerate(fr.calls) if c == 'kill -STOP 4242'), None)
cont_i = next((i for i, c in enumerate(fr.calls) if c.startswith('kill -CONT 4242')), None)
check('觀察出錯 → 還原（SIGCONT）照樣執行', stop_i is not None and cont_i is not None and cont_i > stop_i
      and res.get('restored') is True and 'error' in res, fr.calls)
# (d) slow_consumer：沒給 --control/--grab → 拒絕驅動、測試服務不被停
fr = FakeRemote(TEST_ARGV)
res = F.run_one('slow_consumer', F.scenarios(remote=fr)['slow_consumer'], tmp, fake_triage, nosleep, run_triage=False)
check('slow_consumer 沒給 Control/Grab → 拒絕、沒停任何服務',
      res.get('refused') and not any(' stop ' in f' {c} ' for c in fr.calls), fr.calls)
# (e) 注入本身中途失敗（已動手）→ 還原一定跑：back_to_normal 會停暫時服務並啟動測試服務
fr = FakeRemote(TEST_ARGV)
sc = dict(F.scenarios(remote=fr)['slow_consumer'])


def half(ctx):
    ctx['t'] = F.TestTarget(dict(F.TEST_CFG), fr)
    ctx['touched'] = True
    raise RuntimeError('systemd-run 失敗')


sc['inject'] = half
res = F.run_one('slow_consumer', sc, tmp, fake_triage, nosleep, run_triage=False)
check('注入中途失敗 → 還原照跑（停暫時服務、啟動測試服務）',
      res.get('restored') and any(F.TRANSIENT_UNIT in c and 'stop' in c for c in fr.calls)
      and any(c == 'systemctl start cfaoi-ip-prof' for c in fr.calls), fr.calls)
check('還原只碰測試服務 / 暫時服務，從不碰正式服務',
      not any(p in c for c in fr.calls for p in F.PROTECTED_SERVICES), fr.calls)
# (f) 還原本身失敗 → 標 restored=False、結果檔寫出
sc = {'symptom': 's', 'inject': lambda ctx: None, 'restore': lambda ctx: (_ for _ in ()).throw(RuntimeError('x')),
      'settle': 0}
res = F.run_one('restore_fail', sc, tmp, fake_triage, nosleep)
check('還原失敗 → restored=False 並寫結果檔', res['restored'] is False and os.path.exists(os.path.join(tmp, 'restore_fail.json')))
# (g) 用正式服務名建 TestTarget → 直接拒絕
try:
    F.TestTarget(dict(F.TEST_CFG, service='cfaoi-ip-production'), FakeRemote(TEST_ARGV))
    check('TestTarget 用正式服務名 → 拒絕', False)
except F.GuardError:
    check('TestTarget 用正式服務名 → 拒絕', True)
check('CLI：--test-service cfaoi-ip-manual → 結束碼 3（拒絕）',
      F.main(['run', 'spark_hang', '--test-service', 'cfaoi-ip-manual', '--out', tmp]) == 3)

print('全數通過' if not FAIL else f'失敗 {len(FAIL)} 項：{FAIL}')
sys.exit(1 if FAIL else 0)
