#!/usr/bin/env python3
"""
cfaoi_test_all.py — CF-AOI 測試總入口（一台機器上「跑得起來的測試」全部跑一次，輸出「斷點 × 結果」矩陣）。

  python3 tools/testall/cfaoi_test_all.py               # 全量
  python3 tools/testall/cfaoi_test_all.py --quick       # 只跑預估 1 分鐘內的
  python3 tools/testall/cfaoi_test_all.py --list        # 只列出（含這台能不能跑、原因），不執行
  python3 tools/testall/cfaoi_test_all.py --only RDMA,control:upstream
  python3 tools/testall/cfaoi_test_all.py --out /tmp/x.md --jobs 2 --timeout 180

自動判斷這台的能力：~/.dotnet 與 Control build、grab/build、ip/build 的 *_verify、GPU、g++、OpenCV、各 python 測試的套件。
跑不起來的標「SKIP（原因）」；設計上就不在這裡跑的（要連正式機 / 要接相機 / 要 sudo）列在「排除」，不影響結束碼。

涵蓋
  control:<名稱>  Control `--selftest <名稱>`：從 control/src/Services/SelfTest*.cs 的 `case "xxx"` 自動列出
  grab:<目錄>     grab/test/<目錄>/README.md 裡的 g++ 一行編譯（pylon stub，不需相機）→ 執行
  grab:print_routes  grab/build/cfaoi_grab --rdma-dest-map 解析（好檔 OK、壞檔要拒絕）
  ip:<x>_verify   ip/build*/ 的 crc/align/coord/edge/rules_verify；沒有 build 時純 CPU 的（crc/coord）現編，
                  要 OpenCV 的（align/edge/rules）有 OpenCV 開發檔才現編
  py:<路徑>       tools/**/test_*.py（排除 tools/archive 與要硬體的）

結果：PASS / FAIL / SKIP + 耗時；FAIL 附最後 30 行輸出；逾時算 FAIL（註明「逾時」）。
輸出：--out（預設 /srv/cfaoi/10_logs/<yyyyMMdd>/testall_<HHMMSS>.md，不可寫退回 ~/cfaoi_logs/testall/）＋同名 .json。
結束碼：0 全過、1 有 SKIP（沒有 FAIL）、2 有 FAIL。
"""
import argparse
import ast
import datetime as dt
import glob
import importlib.util
import json
import os
import re
import shlex
import shutil
import signal
import socket
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.abspath(os.path.join(HERE, '..', '..'))

BREAKPOINTS = ['上位機協議', '相機與交換機', 'Grab 取像', 'RDMA', 'IP 演算法', '結果可信度',
               '逾時', '紀錄', '降級', '自動調整', 'node agent']
UNCLASSIFIED = '未分類'

DEFAULT_TIMEOUT = 180
QUICK_LIMIT = 60
TAIL_LINES = 30
CACHE = os.path.expanduser(os.environ.get('CFAOI_TESTALL_CACHE', '~/.cache/cfaoi_testall'))

# ── 分類表（斷點）。新增測試沒列在這裡 → 依目錄猜，猜不到標「未分類」並在報告提醒補表 ──
CONTROL_BP = {
    'parse': ['結果可信度'], 'recipe': ['結果可信度'], 'send': ['IP 演算法', '結果可信度'],
    'fft': ['自動調整'], 'store': ['結果可信度'], 'heartbeat': ['逾時'],
    'sort': ['結果可信度'], 'patches': ['結果可信度'], 'settings': ['結果可信度'],
    'camera': ['相機與交換機'], 'topology': ['相機與交換機'], 'singleccd': ['相機與交換機'],
    'upstream': ['上位機協議'], 'grabtrigger': ['上位機協議', 'Grab 取像'],
    'remoteimg': ['結果可信度'], 'recipemgmt': ['結果可信度'], 'recipesaving': ['結果可信度', '上位機協議'],
    'workbench': ['相機與交換機'], 'speed': ['相機與交換機'], 'agents': ['node agent'],
    'autotune': ['自動調整'], 'autotune-live': ['自動調整'], 'multiip': ['上位機協議', '結果可信度'],
    'setup': ['相機與交換機', 'RDMA'], 'issues': ['結果可信度', '上位機協議'], 'issues-live': ['結果可信度'],
    'hosts': ['降級', 'node agent'], 'agentver': ['node agent'], 'logging': ['紀錄'], 'timeouts': ['逾時'],
    'netcheck': ['降級', 'node agent'], 'assistant': ['降級', 'node agent'],
}
# 不在總入口跑：要連正式機 / 要真 IP 與影像 / 會寫正式配方目錄
CONTROL_EXCLUDE = {
    'agents': '連 appsettings 的真實節點代理（正式機）',
    'autotune-live': '連真的 Spark 節點代理跑一輪（實機）',
    'issues-live': '真 Grab + 真 IP（實機）',
    'send': '要真 IP 與影像參數 <image> <recipe>',
    'parse': '要 IP 輸出的 <json> <xml> 參數',
    'recipe': '要 <recipeName>，且寫進正式配方目錄',
}
PATTERN_PNG = os.path.join(CACHE, 'pattern_26x19.png')   # fft 用的合成週期影像（pitch 26×19）
CONTROL_ARGS = {'heartbeat': ['heartbeat', 'auto'],      # 不帶 auto = 連真 IP 觀察 30 s
                'fft': ['fft', PATTERN_PNG]}
CONTROL_PREPARE = {'fft': [[sys.executable, os.path.abspath(__file__), '--make-pattern', PATTERN_PNG]]}
CONTROL_LOCK = {'store': 'control-recipes', 'recipemgmt': 'control-recipes'}

GRAB_BP = {
    'b1_fault_containment': ['Grab 取像'], 'ccd_identity': ['相機與交換機'],
    'grab_flow': ['Grab 取像', '降級', '結果可信度'], 'rdma_dest_map': ['RDMA', '降級'],
    'stitch': ['Grab 取像'], 'stop_busy': ['逾時', 'Grab 取像'], 'print_routes': ['RDMA'],
    'panel_log': ['紀錄', 'Grab 取像'],
}
GRAB_EXCLUDE = {
    'ebus_sim': '要 sudo 建 netns（run_sim_netns.sh）',
    'rdma_nslot_test': '要 RDMA 對端（Spark 收圖程式）',
}

IP_VERIFY = {   # 名稱 → (斷點, 現編用的來源檔, 是否需要 OpenCV)
    'crc_verify': (['RDMA'], ['crc_verify.cpp'], False),
    'align_verify': (['IP 演算法'], ['align_verify.cpp', 'align_engine.cpp'], True),
    'coord_verify': (['IP 演算法', '結果可信度'], ['coord_verify.cpp', 'config/zone_config_adapter.cpp'], False),
    'edge_verify': (['IP 演算法', '逾時'], ['edge_verify.cpp', 'edge_check.cpp'], True),
    'rules_verify': (['IP 演算法', '結果可信度'], ['rules_verify.cpp'], True),
    'gate_verify': (['IP 演算法', '結果可信度'], ['gate_verify.cpp', 'config/zone_config_adapter.cpp'], False),   # 三域守門（不變式 9）
    'blob_verify': (['IP 演算法', '結果可信度'], ['blob_verify.cpp'], False),   # Blob 形狀排除 / 合併 / 大小過濾（舊版順序，2026-12-06）
}

PY_BP = {
    'autotune/test_autotune.py': ['自動調整', 'IP 演算法'],
    'autotune/test_run_glass_status.py': ['自動調整'],
    'cam_align/test_offline.py': ['相機與交換機'],
    'node_agent/test_agent_autotune.py': ['node agent', '自動調整'],
    'node_agent/test_agent_chat.py': ['node agent', '降級'],
    'node_agent/test_agent_loop.py': ['node agent'],
    'node_agent/test_agent_net.py': ['node agent', '降級'],
    'node_agent/test_agent_plant.py': ['node agent', '相機與交換機'],
    'plant/test_offline.py': ['相機與交換機'],
    'triage/test_triage.py': ['相機與交換機', 'RDMA', '降級'],
    'triage/test_daily_digest.py': ['紀錄'],
    'upstream_tester/test_upstream_tester.py': ['上位機協議'],
    'testall/test_cfaoi_test_all.py': ['紀錄'],
}
PY_DIR_BP = {'autotune': ['自動調整'], 'node_agent': ['node agent'], 'cam_align': ['相機與交換機'],
             'plant': ['相機與交換機'], 'triage': ['相機與交換機'], 'upstream_tester': ['上位機協議'],
             'hw_manager': ['相機與交換機'], 'grab_setup': ['相機與交換機'], 'status_board': ['紀錄'],
             'archive': ['紀錄'], 'remote': ['node agent'], 'golden_maker': ['IP 演算法'], 'testall': ['紀錄']}
PY_EXCLUDE = {
    'cam_align/test_live.py': '要接相機（實機掃測）',
    'cam_align/test_multiframe.py': '要接相機（GVCP/GVSP 取像）',
}
HW_MARK = '# testall: hardware'   # 測試檔裡寫這行 = 要硬體，總入口不跑

# 預估秒數（沒有實測紀錄時用；跑過一次後用 ~/.cache/cfaoi_testall/durations.json 的實測值）
EST_DEFAULT = {'control': 20, 'grab': 25, 'ip': 15, 'py': 20}
EST = {'py:autotune/test_autotune.py': 90, 'py:node_agent/test_agent_net.py': 45,
       'control:heartbeat': 15, 'control:autotune': 40, 'control:hosts': 30, 'control:issues': 40}

# 每台機器同時跑幾項（機器名 → 上限；沒列 = 依核心數 nproc//4，介於 1–4）。Control 測試另限同時 3 項（dotnet 吃記憶體）
HOST_JOBS = {'DownGrab': 4, 'UpGrab': 4, 'spark-02': 2, 'spark-03': 2}
KIND_LIMIT = {'control': 3}


class Item:
    def __init__(self, name, kind, bps, cmd=None, cwd=None, est=None, timeout=None, needs_reason=None,
                 excluded=None, prepare=None, lock=None, env=None, note=''):
        self.name, self.kind = name, kind
        self.bps = list(bps) or [UNCLASSIFIED]
        self.cmd = cmd                    # list[str] 或 None
        self.cwd = cwd or REPO
        self.est = est
        self.timeout = timeout
        self.skip = needs_reason          # 這台跑不起來的原因（→ SKIP）
        self.excluded = excluded          # 設計上不在這裡跑（→ 排除，不算 SKIP）
        self.prepare = prepare or []      # 執行前要先跑的命令（例：g++ 編譯）list[list[str]]
        self.lock = lock
        self.env = env
        self.note = note

    def to_dict(self):
        return dict(name=self.name, kind=self.kind, breakpoints=self.bps, est_sec=self.est,
                    skip=self.skip, excluded=self.excluded, note=self.note)


# ═════════════════════════ 能力偵測 ═════════════════════════

def _newest(paths):
    paths = [p for p in paths if os.path.exists(p)]
    return max(paths, key=os.path.getmtime) if paths else None


def detect(repo=REPO):
    cap = {'host': socket.gethostname()}
    dn = os.path.expanduser('~/.dotnet/dotnet')
    cap['dotnet'] = dn if os.access(dn, os.X_OK) else shutil.which('dotnet')
    dll = _newest(glob.glob(os.path.join(repo, 'control/src/bin/*/net8.0/CfAoiControl.dll')))
    cap['control_dll'] = dll
    cap['control_stale'] = False
    if dll:
        srcs = glob.glob(os.path.join(repo, 'control/src/Services/SelfTest*.cs'))
        newest_src = _newest(srcs)
        cap['control_stale'] = bool(newest_src and os.path.getmtime(newest_src) > os.path.getmtime(dll) + 1)
    gb = os.path.join(repo, 'grab/build/cfaoi_grab')
    cap['grab_build'] = gb if os.access(gb, os.X_OK) else None
    cap['gxx'] = shutil.which('g++')
    ipb = {}
    for d in sorted(glob.glob(os.path.join(repo, 'ip/build*'))):
        for n in list(IP_VERIFY) + ['cfaoi_ip']:
            p = os.path.join(d, n)
            if n not in ipb and os.access(p, os.X_OK):
                ipb[n] = p
    cap['ip_bins'] = ipb
    cap['gpu'] = bool(shutil.which('nvidia-smi') or os.path.exists('/dev/nvidia0'))
    try:
        cap['opencv_dev'] = subprocess.run(['pkg-config', '--exists', 'opencv4'], timeout=10).returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        cap['opencv_dev'] = False
    roles = []
    if cap['grab_build']:
        roles.append('Grab')
    if cap['dotnet'] and dll:
        roles.append('Control')
    if cap['gpu'] and 'cfaoi_ip' in ipb:
        roles.append('IP/Spark')
    cap['role'] = '+'.join(roles) or '純開發機'
    return cap


def cap_summary(cap):
    yn = lambda b: '有' if b else '無'  # noqa: E731
    ctl = 'Control build ' + (os.path.relpath(cap['control_dll'], REPO) if cap['control_dll'] else '無')
    if cap.get('control_stale'):
        ctl += '（⚠ 比 SelfTest 原始碼舊，新加的 selftest 可能不認得 → 先 dotnet build）'
    return '；'.join([
        f"角色 {cap['role']}", f"dotnet {yn(cap['dotnet'])}", ctl,
        f"grab/build {yn(cap['grab_build'])}", f"g++ {yn(cap['gxx'])}",
        f"ip/build {('、'.join(sorted(cap['ip_bins'])) or '無')}", f"GPU {yn(cap['gpu'])}",
        f"OpenCV 開發檔 {yn(cap['opencv_dev'])}"])


# ═════════════════════════ 測試清單 ═════════════════════════

def control_names(repo=REPO):
    """從 SelfTest*.cs 的 RunAsync switch 抓 `case "xxx":`（只抓小寫名稱；大寫是假 server 的命令分派）。"""
    names = []
    files = sorted(glob.glob(os.path.join(repo, 'control/src/Services/SelfTest*.cs')),
                   key=lambda p: (os.path.basename(p) != 'SelfTest.cs', p))   # 主檔的 switch 順序在前
    for f in files:
        with open(f, encoding='utf-8', errors='replace') as fh:
            for m in re.finditer(r'case\s+"([a-z][a-z0-9-]*)"\s*:', fh.read()):
                if m.group(1) not in names:
                    names.append(m.group(1))
    return names


def control_items(cap, repo=REPO):
    out = []
    for n in control_names(repo):
        excl = CONTROL_EXCLUDE.get(n)
        skip = None
        if not cap.get('dotnet'):
            skip = '沒有 dotnet（~/.dotnet 或 PATH）'
        elif not cap.get('control_dll'):
            skip = '沒有 Control build（control/src/bin/*/net8.0/CfAoiControl.dll）'
        cmd = [cap['dotnet'], cap['control_dll'], '--selftest', *CONTROL_ARGS.get(n, [n])] if not skip else None
        out.append(Item(f'control:{n}', 'control', CONTROL_BP.get(n, []), cmd=cmd, cwd=os.path.join(repo, 'control/src'),
                        needs_reason=skip, excluded=excl, lock=CONTROL_LOCK.get(n),
                        prepare=CONTROL_PREPARE.get(n) if not skip else None,
                        note=' '.join(CONTROL_ARGS.get(n, [])) and f"以 --selftest {' '.join(CONTROL_ARGS[n])} 執行"))
    return out


def readme_compile(readme):
    """README 的 ```bash 區塊裡第一個 g++ 命令 → (argv, 原本的 -o 路徑)。"""
    try:
        with open(readme, encoding='utf-8') as f:
            txt = f.read()
    except OSError:
        return None
    for blk in re.findall(r'```(?:bash|sh)?\n(.*?)```', txt, re.S):
        joined = re.sub(r'\\\n\s*', ' ', blk)
        for line in joined.splitlines():
            if 'g++' not in line:
                continue
            first = line.split('&&')[0].strip()
            argv = shlex.split(first)
            if '-o' in argv:
                return argv, argv[argv.index('-o') + 1]
    return None


def grab_items(cap, repo=REPO):
    out = []
    bdir = os.path.join(CACHE, 'bin')
    for readme in sorted(glob.glob(os.path.join(repo, 'grab/test/*/README.md'))):
        d = os.path.basename(os.path.dirname(readme))
        rc = readme_compile(readme)
        skip, cmd, prep = None, None, []
        if not rc:
            skip = 'README 沒有 g++ 編譯指令'
        elif not cap.get('gxx'):
            skip = '沒有 g++'
        else:
            argv, _o = rc
            exe = os.path.join(bdir, f'grab_{d}')
            argv = list(argv)
            argv[argv.index('-o') + 1] = exe
            prep, cmd = [argv], [exe]
        out.append(Item(f'grab:{d}', 'grab', GRAB_BP.get(d, ['Grab 取像']), cmd=cmd, needs_reason=skip, prepare=prep,
                        note='README 一行編譯（pylon stub）'))
    for d, why in GRAB_EXCLUDE.items():
        out.append(Item(f'grab:{d}', 'grab', ['RDMA'] if 'rdma' in d else ['相機與交換機'], excluded=why))
    # cfaoi_grab 本體：路由檔解析（不開相機、不連 RDMA）
    skip = None if cap.get('grab_build') else '沒有 grab/build/cfaoi_grab'
    cmd = None
    if not skip:
        good = json.dumps({"default": "192.168.17.1:18515", "cams": {"5": "192.168.3.1:18516"}})
        bad = json.dumps({"default": "192.168.17.1:18515", "bogus": 1})
        script = (f"set -e; t=$(mktemp -d); echo '{good}' > $t/ok.json; echo '{bad}' > $t/bad.json; "
                  f"timeout 20 {shlex.quote(cap['grab_build'])} --rdma-dest-map $t/ok.json --print-rdma-routes | tee $t/out; "
                  f"grep -q '18516' $t/out; "
                  f"if timeout 20 {shlex.quote(cap['grab_build'])} --rdma-dest-map $t/bad.json --print-rdma-routes; "
                  f"then echo '✗ 壞路由檔沒有被拒絕'; exit 1; else echo '✓ 壞路由檔被拒絕'; fi; rm -rf $t")
        cmd = ['bash', '-c', script]
    out.append(Item('grab:print_routes', 'grab', GRAB_BP['print_routes'], cmd=cmd, needs_reason=skip,
                    note='cfaoi_grab --print-rdma-routes（好檔 / 壞檔）'))
    return out


def ip_items(cap, repo=REPO):
    out = []
    bdir = os.path.join(CACHE, 'bin')
    src = os.path.join(repo, 'ip/src')
    for n, (bps, srcs, cv) in IP_VERIFY.items():
        b = cap.get('ip_bins', {}).get(n)
        skip, cmd, prep, note = None, None, [], ''
        if b:
            cmd, note = [b], os.path.relpath(b, repo)
        elif not cap.get('gxx'):
            skip = '沒有 ip/build，也沒有 g++ 可現編'
        elif cv and not cap.get('opencv_dev'):
            skip = '沒有 ip/build（這台沒編 IP），也沒有 OpenCV 開發檔可現編'
        else:
            exe = os.path.join(bdir, f'ip_{n}')
            argv = ['g++', '-std=c++17', '-O2', f'-I{src}', f'-I{src}/config', *[os.path.join(src, s) for s in srcs],
                    '-o', exe]
            if cv:
                argv += shlex.split(subprocess.run(['pkg-config', '--cflags', '--libs', 'opencv4'],
                                                   capture_output=True, text=True).stdout)
            prep, cmd, note = [argv], [exe], '沒有 ip/build → 現編（純 CPU）' if not cv else '沒有 ip/build → 現編（OpenCV）'
        out.append(Item(f'ip:{n}', 'ip', bps, cmd=cmd, cwd=os.path.join(repo, 'ip'), needs_reason=skip, prepare=prep,
                        note=note))
    if 'cfaoi_ip' not in cap.get('ip_bins', {}) or not cap.get('gpu'):
        why = '沒有 GPU' if not cap.get('gpu') else '沒有 ip/build/cfaoi_ip'
        out.append(Item('ip:cfaoi_ip', 'ip', ['IP 演算法'],
                        excluded=f'主程式要 GPU + 測試影像（{why}）；離線演算法驗證見 docs/verification'))
    return out


_STDLIB = set(getattr(sys, 'stdlib_module_names', ()))


def _imports(path):
    try:
        with open(path, encoding='utf-8') as f:
            tree = ast.parse(f.read(), path)
    except (OSError, SyntaxError, ValueError):
        return set()
    mods = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            mods.update(a.name.split('.')[0] for a in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
            mods.add(node.module.split('.')[0])
    return mods


def missing_modules(test_path, repo=REPO, depth=2):
    """測試檔與它 import 的本地模組（tools/* 底下的 .py，往下兩層）用到、這台裝不到的第三方套件。"""
    local_dirs = [os.path.dirname(test_path)] + sorted(glob.glob(os.path.join(repo, 'tools', '*')))
    seen, missing = set(), set()

    def walk(p, d):
        for m in _imports(p):
            if m in seen:
                continue
            seen.add(m)
            loc = next((os.path.join(x, m + '.py') for x in local_dirs if os.path.isfile(os.path.join(x, m + '.py'))), None)
            if loc:
                if d > 0:
                    walk(loc, d - 1)
                continue
            if m in _STDLIB or m == '__future__':
                continue
            try:
                if importlib.util.find_spec(m) is None:
                    missing.add(m)
            except (ImportError, ValueError):
                missing.add(m)
    walk(test_path, depth)
    return sorted(missing)


def py_items(cap, repo=REPO):
    out = []
    tools = os.path.join(repo, 'tools')
    for p in sorted(glob.glob(os.path.join(tools, '**', 'test_*.py'), recursive=True)):
        rel = os.path.relpath(p, tools)
        if rel.split(os.sep)[0] == 'archive' or '__pycache__' in rel:
            continue
        top = rel.split(os.sep)[0]
        bps = PY_BP.get(rel) or PY_DIR_BP.get(top, [])
        excl = PY_EXCLUDE.get(rel)
        if not excl:
            try:
                with open(p, encoding='utf-8', errors='replace') as f:
                    if re.search(r'^' + re.escape(HW_MARK) + r'\s*$', f.read(), re.M):   # 要整行，避免測試碼字串誤判
                        excl = '測試檔標了要硬體（# testall: hardware）'
            except OSError:
                pass
        skip = None
        if not excl:
            miss = missing_modules(p, repo)
            if miss:
                skip = '缺 python 套件：' + '、'.join(miss)
        out.append(Item(f'py:{rel}', 'py', bps, cmd=[sys.executable, p], cwd=os.path.dirname(p),
                        needs_reason=skip, excluded=excl))
    return out


def load_durations():
    try:
        with open(os.path.join(CACHE, 'durations.json'), encoding='utf-8') as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def save_durations(results):
    d = load_durations()
    for r in results:
        if r['status'] in ('PASS', 'FAIL') and not r.get('timed_out'):
            d[r['name']] = r['sec']
    try:
        os.makedirs(CACHE, exist_ok=True)
        with open(os.path.join(CACHE, 'durations.json'), 'w', encoding='utf-8') as f:
            json.dump(d, f, ensure_ascii=False, indent=1)
    except OSError:
        pass


def all_items(cap, repo=REPO):
    items = control_items(cap, repo) + grab_items(cap, repo) + ip_items(cap, repo) + py_items(cap, repo)
    dur = load_durations()
    for it in items:
        if it.est is None:
            it.est = dur.get(it.name, EST.get(it.name, EST_DEFAULT.get(it.kind, 30)))
    return items


def select(items, only=None, quick=False, quick_limit=QUICK_LIMIT):
    """回 (要跑的, 這次不跑的〔--only / --quick 篩掉，不算 SKIP〕)。"""
    run, out = [], []
    keys = [k.strip().lower() for k in (only or '').split(',') if k.strip()]
    for it in items:
        if keys and not any(k == b.lower() for k in keys for b in it.bps) \
                and not any(k in it.name.lower() for k in keys):
            continue
        if quick and not it.skip and not it.excluded and (it.est or 0) > quick_limit:
            it.note = (it.note + '；' if it.note else '') + f'--quick 未跑（預估 {it.est:.0f} s）'
            out.append(it)
            continue
        run.append(it)
    return run, out


# ═════════════════════════ 執行 ═════════════════════════

def _run_cmd(argv, cwd, timeout, env=None):
    """跑一個命令；逾時整個 process group 一起砍。回 (rc, 輸出, 是否逾時)。"""
    try:
        p = subprocess.Popen(argv, cwd=cwd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, env=env,
                             start_new_session=True)
    except OSError as e:
        return 127, f'無法執行 {argv[0]}：{e}', False
    try:
        out, _ = p.communicate(timeout=timeout)
        return p.returncode, out.decode('utf-8', 'replace'), False
    except subprocess.TimeoutExpired:
        for sig in (signal.SIGTERM, signal.SIGKILL):
            try:
                os.killpg(p.pid, sig)
            except (ProcessLookupError, PermissionError):
                pass
            try:
                out, _ = p.communicate(timeout=5)
                break
            except subprocess.TimeoutExpired:
                out = b''
        return -9, (out or b'').decode('utf-8', 'replace'), True


_MOD_RE = re.compile(r"ModuleNotFoundError: No module named '([^']+)'")


def run_item(it, timeout):
    t0 = time.time()
    res = dict(name=it.name, kind=it.kind, breakpoints=it.bps, status='SKIP', sec=0.0, note=it.note, tail=[])
    if it.excluded:
        res.update(status='EXCLUDED', note=it.excluded)
        return res
    if it.skip:
        res['note'] = it.skip
        return res
    budget = it.timeout or timeout
    log = []
    for argv in it.prepare:
        os.makedirs(os.path.dirname(argv[argv.index('-o') + 1]) if '-o' in argv else CACHE, exist_ok=True)
        rc, out, to = _run_cmd(argv, it.cwd, max(1, budget - (time.time() - t0)), it.env)
        log.append(out)
        if rc != 0:
            res.update(status='FAIL', sec=round(time.time() - t0, 1), timed_out=to,
                       note=('逾時（編譯）' if to else f'編譯失敗 rc={rc}'),
                       tail=''.join(log).splitlines()[-TAIL_LINES:])
            return res
    remain = budget - (time.time() - t0)
    rc, out, to = _run_cmd(it.cmd, it.cwd, max(1, remain), it.env)
    log.append(out)
    text = ''.join(log)
    res['sec'] = round(time.time() - t0, 1)
    res['rc'] = rc
    if to:
        res.update(status='FAIL', timed_out=True, note=f'逾時（{budget:.0f} s）')
    elif rc == 0:
        res['status'] = 'PASS'
    else:
        m = _MOD_RE.search(text)
        if m and it.kind == 'py':
            res.update(status='SKIP', note=f'缺 python 套件：{m.group(1)}')
        else:
            res.update(status='FAIL', note=(it.note + '；' if it.note else '') + f'rc={rc}')
    if res['status'] == 'FAIL':
        res['tail'] = text.splitlines()[-TAIL_LINES:]
    return res


def default_jobs(host=None):
    host = host or socket.gethostname()
    if host in HOST_JOBS:
        return HOST_JOBS[host]
    return max(1, min(4, (os.cpu_count() or 4) // 4))


def run_items(items, jobs=None, timeout=DEFAULT_TIMEOUT, progress=None, kind_limit=None):
    """平行跑（總數上限 jobs、每類上限 kind_limit、同 lock 互斥）；回結果 list（順序同 items）。"""
    jobs = jobs or default_jobs()
    kind_limit = KIND_LIMIT if kind_limit is None else kind_limit
    sems = {k: threading.Semaphore(v) for k, v in kind_limit.items()}
    locks = {}
    for it in items:
        if it.lock:
            locks.setdefault(it.lock, threading.Lock())
    results = [None] * len(items)

    def one(i):
        it = items[i]
        sem = sems.get(it.kind) if not (it.skip or it.excluded) else None
        lk = locks.get(it.lock) if not (it.skip or it.excluded) else None
        if sem:
            sem.acquire()
        if lk:
            lk.acquire()
        try:
            r = run_item(it, timeout)
        except Exception as e:  # noqa: BLE001  — 總入口本身不能因單項例外而中斷
            r = dict(name=it.name, kind=it.kind, breakpoints=it.bps, status='FAIL', sec=0.0,
                     note=f'testall 內部錯誤：{e.__class__.__name__}: {e}', tail=[])
        finally:
            if lk:
                lk.release()
            if sem:
                sem.release()
        results[i] = r
        if progress:
            progress(r)
        return r

    with ThreadPoolExecutor(max_workers=max(1, jobs)) as ex:
        list(ex.map(one, range(len(items))))
    return results


# ═════════════════════════ 矩陣與報告 ═════════════════════════

def matrix(results):
    """{斷點: {PASS, FAIL, SKIP, sec, items:[(name,status)]}}；一項可屬多個斷點（每個斷點都算一次）。"""
    rows = {b: dict(PASS=0, FAIL=0, SKIP=0, sec=0.0, items=[]) for b in BREAKPOINTS}
    for r in results:
        if r['status'] not in ('PASS', 'FAIL', 'SKIP'):
            continue
        for b in r['breakpoints'] or [UNCLASSIFIED]:
            row = rows.setdefault(b, dict(PASS=0, FAIL=0, SKIP=0, sec=0.0, items=[]))
            row[r['status']] += 1
            row['sec'] = round(row['sec'] + r['sec'], 1)
            row['items'].append((r['name'], r['status']))
    return rows


def exit_code(results):
    st = {r['status'] for r in results}
    return 2 if 'FAIL' in st else 1 if 'SKIP' in st else 0


def totals(results):
    t = dict(PASS=0, FAIL=0, SKIP=0, EXCLUDED=0, NOTRUN=0)
    for r in results:
        t[r['status']] = t.get(r['status'], 0) + 1
    return t


ICON = {'PASS': '✅ PASS', 'FAIL': '❌ FAIL', 'SKIP': '⏭ SKIP', 'EXCLUDED': '— 排除', 'NOTRUN': '· 未跑'}


def render_md(meta, results):
    t = totals(results)
    rows = matrix(results)
    L = [f"# CF-AOI 測試總表 {meta['host']} {meta['started']}", '',
         f"- 機器：**{meta['host']}**（{meta['capabilities']}）",
         f"- 版本：`{meta['git']}`　參數：`{meta['args']}`　同時：{meta['jobs']} 項　每項上限 {meta['timeout']} s",
         f"- 合計：PASS {t['PASS']}、FAIL {t['FAIL']}、SKIP {t['SKIP']}（排除 {t['EXCLUDED']}、這次未跑 {t['NOTRUN']}）"
         f"，總耗時 {meta['wall_sec']} s，**結束碼 {meta['exit']}**（0 全過 / 1 有 SKIP / 2 有 FAIL）", '',
         '## 斷點 × 結果', '',
         '| 斷點 | PASS | FAIL | SKIP | 耗時 s | 項目 |', '|---|---:|---:|---:|---:|---|']
    for b, row in rows.items():
        names = '、'.join(f"{'❌' if s == 'FAIL' else '⏭' if s == 'SKIP' else '✅'}{n}" for n, s in row['items']) or '（沒有測試）'
        L.append(f"| {b} | {row['PASS']} | {row['FAIL']} | {row['SKIP']} | {row['sec']} | {names} |")
    if UNCLASSIFIED in rows:
        L += ['', f'> ⚠ 有「{UNCLASSIFIED}」的測試：請在 tools/testall/cfaoi_test_all.py 的分類表補上斷點。']
    L += ['', '## 逐項', '', '| 項目 | 斷點 | 結果 | 耗時 s | 備註 |', '|---|---|---|---:|---|']
    for r in results:
        L.append(f"| `{r['name']}` | {'、'.join(r['breakpoints'])} | {ICON.get(r['status'], r['status'])} | "
                 f"{r['sec'] if r['status'] in ('PASS', 'FAIL') else ''} | {(r.get('note') or '').replace('|', '/')} |")
    fails = [r for r in results if r['status'] == 'FAIL']
    if fails:
        L += ['', '## 失敗輸出（最後 30 行）']
        for r in fails:
            L += ['', f"### `{r['name']}` — {r.get('note', '')}", '', '```', *r.get('tail', []), '```']
    return '\n'.join(L) + '\n'


def git_rev(repo=REPO):
    try:
        rev = subprocess.run(['git', 'rev-parse', '--short', 'HEAD'], cwd=repo, capture_output=True, text=True,
                             timeout=10).stdout.strip()
        dirty = subprocess.run(['git', 'status', '--porcelain', '--untracked-files=no'], cwd=repo,
                               capture_output=True, text=True, timeout=10).stdout.strip()
        return rev + ('-dirty' if dirty else '') if rev else '?'
    except (OSError, subprocess.TimeoutExpired):
        return '?'


def out_paths(out, now=None):
    """--out 決定 .md 路徑：給目錄 → 目錄/testall_<時間>.md；預設 /srv/cfaoi/10_logs/<日期>/；不可寫退回 ~/cfaoi_logs/testall/。"""
    now = now or dt.datetime.now()
    fname = f"testall_{now:%H%M%S}.md"
    cands = []
    if out:
        cands.append(os.path.join(out, fname) if (out.endswith(os.sep) or os.path.isdir(out)) else out)
    else:
        cands.append(os.path.join('/srv/cfaoi/10_logs', f'{now:%Y%m%d}', fname))
    cands.append(os.path.join(os.path.expanduser('~/cfaoi_logs/testall'), f"testall_{now:%Y%m%d_%H%M%S}.md"))
    for md in cands:
        d = os.path.dirname(os.path.abspath(md))
        try:
            os.makedirs(d, exist_ok=True)
            if os.access(d, os.W_OK):
                return md, os.path.splitext(md)[0] + '.json'
        except OSError:
            continue
    raise OSError('沒有可寫的輸出目錄')


def write_reports(meta, results, md_path, json_path):
    with open(md_path, 'w', encoding='utf-8') as f:
        f.write(render_md(meta, results))
    rows = matrix(results)
    with open(json_path, 'w', encoding='utf-8') as f:
        json.dump(dict(meta=meta, totals=totals(results),
                       matrix={b: {k: v for k, v in r.items()} for b, r in rows.items()},
                       results=results), f, ensure_ascii=False, indent=1)


def print_list(items, cap):
    print(f'這台：{cap_summary(cap)}\n')
    print(f"{'項目':42} {'預估s':>6}  狀態  斷點")
    for it in items:
        st = f'排除：{it.excluded}' if it.excluded else f'SKIP：{it.skip}' if it.skip else '可跑'
        if it.note and '--quick' in it.note:
            st = it.note
        print(f"{it.name:42} {it.est or 0:6.0f}  {st}  [{'、'.join(it.bps)}]")


def make_pattern_png(path, w=520, h=380, px=26, py=19):
    """純標準庫寫一張 8-bit 灰階 PNG：週期 px×py 的格點（給 Control --selftest fft 用）。"""
    import struct
    import zlib
    rows = b''.join(b'\x00' + bytes(60 if (x % px < 3 or y % py < 3) else 200 for x in range(w)) for y in range(h))
    def chunk(t, d):
        return struct.pack('>I', len(d)) + t + d + struct.pack('>I', zlib.crc32(t + d) & 0xffffffff)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, 'wb') as f:
        f.write(b'\x89PNG\r\n\x1a\n' + chunk(b'IHDR', struct.pack('>IIBBBBB', w, h, 8, 0, 0, 0, 0))
                + chunk(b'IDAT', zlib.compress(rows, 6)) + chunk(b'IEND', b''))
    return path


def main(argv=None):
    if argv is None and len(sys.argv) == 3 and sys.argv[1] == '--make-pattern':
        make_pattern_png(sys.argv[2])
        return 0
    ap = argparse.ArgumentParser(description='CF-AOI 測試總入口（斷點 × 結果矩陣）')
    ap.add_argument('--only', help='逗號分隔：斷點名（例 RDMA、上位機協議）或項目名片段（例 control:upstream、grab_flow）')
    ap.add_argument('--list', action='store_true', help='只列出項目與這台能不能跑')
    ap.add_argument('--quick', action='store_true', help=f'只跑預估 {QUICK_LIMIT} s 內的')
    ap.add_argument('--out', help='報告 .md 路徑或目錄（同名 .json 一起寫）')
    ap.add_argument('--jobs', type=int, default=None, help='同時跑幾項（預設依機器）')
    ap.add_argument('--timeout', type=int, default=DEFAULT_TIMEOUT, help='每項上限秒數')
    a = ap.parse_args(argv)

    cap = detect()
    items = all_items(cap)
    run, notrun = select(items, a.only, a.quick)
    if a.list:
        print_list(run + notrun, cap)
        return 0
    if not run:
        print('沒有符合 --only 的項目（用 --list 看全部）')
        return 1
    jobs = a.jobs or default_jobs(cap['host'])
    started = dt.datetime.now()
    print(f'這台：{cap_summary(cap)}', flush=True)
    print(f'執行 {sum(1 for i in run if not i.skip and not i.excluded)} 項（同時 {jobs}，每項上限 {a.timeout} s）…', flush=True)

    def progress(r):
        if r['status'] != 'EXCLUDED':
            print(f"  {ICON.get(r['status'], r['status']):8} {r['name']:44} {r['sec']:6.1f}s  {r.get('note') or ''}",
                  flush=True)
    results = run_items(run, jobs=jobs, timeout=a.timeout, progress=progress)
    for it in notrun:
        results.append(dict(name=it.name, kind=it.kind, breakpoints=it.bps, status='NOTRUN', sec=0.0,
                            note=it.note, tail=[]))
    save_durations(results)
    code = exit_code(results)
    meta = dict(host=cap['host'], started=started.strftime('%Y-%m-%d %H:%M:%S'), capabilities=cap_summary(cap),
                git=git_rev(), args=' '.join(sys.argv[1:] if argv is None else argv) or '（全量）', jobs=jobs,
                timeout=a.timeout, wall_sec=round((dt.datetime.now() - started).total_seconds(), 1), exit=code)
    md, js = out_paths(a.out, started)
    write_reports(meta, results, md, js)
    t = totals(results)
    print(f"\nPASS {t['PASS']}  FAIL {t['FAIL']}  SKIP {t['SKIP']}  排除 {t['EXCLUDED']}  未跑 {t['NOTRUN']}"
          f"  → 結束碼 {code}\n報告：{md}\n      {js}")
    return code


if __name__ == '__main__':
    sys.exit(main())
