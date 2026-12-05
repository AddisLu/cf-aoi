#!/usr/bin/env python3
"""cfaoi_test_all.py 的離線測試（用假的測試命令；不跑真的 Control / grab / IP 測試）。
涵蓋：Control selftest 名稱自動列出與排除、grab README 的 g++ 命令解析、python 測試缺套件判 SKIP、
斷點分類、逾時（整個 process group 被砍、算 FAIL）、平行上限與同 lock 互斥、--only / --quick 篩選、
矩陣 Markdown + JSON 輸出、失敗附最後 30 行、結束碼 0/1/2、輸出目錄退回。
跑法：python3 tools/testall/test_cfaoi_test_all.py    預期「全數通過」、exit 0（< 15 s）
"""
import json
import os
import sys
import tempfile
import threading
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
TMP = tempfile.mkdtemp(prefix='testall_')
os.environ['CFAOI_TESTALL_CACHE'] = os.path.join(TMP, 'cache')
import cfaoi_test_all as TA  # noqa: E402

FAIL = []


def check(name, cond, detail=''):
    print(f"  {'PASS' if cond else 'FAIL'}  {name}{('  — ' + str(detail)) if detail and not cond else ''}")
    if not cond:
        FAIL.append(name)


PY = sys.executable


def fake(name, code, bps=('RDMA',), **kw):
    return TA.Item(name, kw.pop('kind', 'py'), list(bps), cmd=[PY, '-c', code], cwd=TMP, est=kw.pop('est', 1), **kw)


# ── 假 repo：SelfTest*.cs / grab/test README / tools 測試 ──
REPO = os.path.join(TMP, 'repo')
os.makedirs(os.path.join(REPO, 'control/src/Services'))
with open(os.path.join(REPO, 'control/src/Services/SelfTest.cs'), 'w', encoding='utf-8') as f:
    f.write('switch (sub) {\n case "parse":  return 0;\n case "upstream": return 1;\n'
            ' case "agents":    return 2;\n case "heartbeat": return 3;\n case "brandnew": return 4;\n}\n'
            'switch (cmd) { case "LIST_CAMERAS": break; }\n')
with open(os.path.join(REPO, 'control/src/Services/SelfTest.Logging.cs'), 'w', encoding='utf-8') as f:
    f.write('// case "logging": 在別的檔\nswitch(x){ case "logging": return 0; case "upstream": return 0; }\n')
os.makedirs(os.path.join(REPO, 'grab/test/foo'))
with open(os.path.join(REPO, 'grab/test/foo/README.md'), 'w', encoding='utf-8') as f:
    f.write('# foo\n\n```bash\ng++ -std=c++17 -Wall \\\n    -Igrab/src grab/test/foo/foo.cpp \\\n'
            '    -o /tmp/foo_test && /tmp/foo_test\n```\n')
os.makedirs(os.path.join(REPO, 'grab/test/nobuild'))
with open(os.path.join(REPO, 'grab/test/nobuild/README.md'), 'w', encoding='utf-8') as f:
    f.write('# 沒有編譯指令\n')
for d in ('tools/alpha', 'tools/archive/old', 'tools/cam_align'):
    os.makedirs(os.path.join(REPO, d))
open(os.path.join(REPO, 'tools/alpha/test_ok.py'), 'w').write('import json\nimport helper\n')
open(os.path.join(REPO, 'tools/alpha/helper.py'), 'w').write('import no_such_pkg_xyz\n')
open(os.path.join(REPO, 'tools/alpha/test_plain.py'), 'w').write('import os, sys\n')
open(os.path.join(REPO, 'tools/alpha/test_hw.py'), 'w').write('# testall: hardware\nimport os\n')
open(os.path.join(REPO, 'tools/archive/old/test_old.py'), 'w').write('import os\n')
open(os.path.join(REPO, 'tools/alpha/test_str.py'), 'w').write('x = "# testall: hardware"\n')
open(os.path.join(REPO, 'tools/cam_align/test_live.py'), 'w').write('import os\n')
CAP = dict(host='x', dotnet='/bin/dotnet', control_dll='/x/CfAoiControl.dll', grab_build=None, gxx='/usr/bin/g++',
           ip_bins={}, gpu=False, opencv_dev=False, role='Control')

print('1. 自動列出 / 分類 / 排除')
names = TA.control_names(REPO)
check('Control selftest 名稱從 case 抓、跨檔、去重、不抓大寫命令', names == ['parse', 'upstream', 'agents', 'heartbeat',
                                                         'brandnew', 'logging'], names)
ci = {i.name: i for i in TA.control_items(CAP, REPO)}
check('agents / parse 列為排除（要正式機 / 參數）', ci['control:agents'].excluded and ci['control:parse'].excluded)
check('heartbeat 以 auto 執行', ci['control:heartbeat'].cmd[-2:] == ['heartbeat', 'auto'], ci['control:heartbeat'].cmd)
check('upstream 斷點 = 上位機協議', ci['control:upstream'].bps == ['上位機協議'])
check('沒在分類表的新 selftest → 未分類', ci['control:brandnew'].bps == [TA.UNCLASSIFIED])
ci2 = TA.control_items(dict(CAP, dotnet=None), REPO)
check('沒有 dotnet → 全部 SKIP 並寫原因', all(i.skip and 'dotnet' in i.skip for i in ci2 if not i.excluded))
argv, o = TA.readme_compile(os.path.join(REPO, 'grab/test/foo/README.md'))
check('README g++ 命令解析（續行合併、取 -o）', argv[0] == 'g++' and o == '/tmp/foo_test' and 'grab/test/foo/foo.cpp' in argv, argv)
gi = {i.name: i for i in TA.grab_items(CAP, REPO)}
check('grab 測試：-o 改到快取目錄、編完執行', gi['grab:foo'].prepare and gi['grab:foo'].cmd[0].startswith(TA.CACHE)
      and gi['grab:foo'].prepare[0][gi['grab:foo'].prepare[0].index('-o') + 1] == gi['grab:foo'].cmd[0])
check('README 沒編譯指令 → SKIP', 'g++' in (gi['grab:nobuild'].skip or ''))
check('沒有 grab/build → print_routes SKIP', gi['grab:print_routes'].skip)
ii = {i.name: i for i in TA.ip_items(CAP, REPO)}
check('沒有 ip/build：純 CPU 的 crc 現編、OpenCV 的 align SKIP',
      ii['ip:crc_verify'].prepare and not ii['ip:crc_verify'].skip and 'OpenCV' in (ii['ip:align_verify'].skip or ''))
check('沒有 GPU → cfaoi_ip 主程式排除', ii['ip:cfaoi_ip'].excluded)
pi = {i.name: i for i in TA.py_items(CAP, REPO)}
check('tools/archive 不收', not any('archive' in n for n in pi), list(pi))
check('本地模組間接 import 的缺套件 → SKIP（原因寫套件名）', 'no_such_pkg_xyz' in (pi['py:alpha/test_ok.py'].skip or ''))
check('只用標準庫 → 可跑', not pi['py:alpha/test_plain.py'].skip and not pi['py:alpha/test_plain.py'].excluded)
check('# testall: hardware → 排除', pi['py:alpha/test_hw.py'].excluded)
check('標記只出現在字串裡 → 不排除', not pi['py:alpha/test_str.py'].excluded)
check('cam_align/test_live.py → 排除（要相機）', pi['py:cam_align/test_live.py'].excluded)
check('python 測試斷點依目錄猜（cam_align → 相機與交換機）', pi['py:cam_align/test_live.py'].bps == ['相機與交換機'])

print('2. 執行：PASS / FAIL / 逾時 / SKIP')
items = [
    fake('ok', 'print("hi")', ('RDMA',)),
    fake('bad', 'import sys\nfor i in range(100): print("line", i)\nsys.exit(3)', ('IP 演算法', '結果可信度')),
    fake('slow', 'import time, subprocess, sys\n'
                 'subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])\ntime.sleep(60)', ('逾時',),
         timeout=1.5),
    fake('nomod', 'import no_such_pkg_xyz', ('紀錄',)),
    TA.Item('skipme', 'py', ['降級'], needs_reason='沒有 GPU'),
    TA.Item('excl', 'py', ['node agent'], excluded='要正式機'),
]
t0 = time.time()
res = TA.run_items(items, jobs=4, timeout=30)
wall = time.time() - t0
r = {x['name']: x for x in res}
check('PASS', r['ok']['status'] == 'PASS' and r['ok']['sec'] >= 0)
check('FAIL 附最後 30 行', r['bad']['status'] == 'FAIL' and len(r['bad']['tail']) == 30
      and r['bad']['tail'][-1] == 'line 99' and 'rc=3' in r['bad']['note'], r['bad'])
check('逾時 → FAIL、註明逾時、不等滿 60 s', r['slow']['status'] == 'FAIL' and r['slow'].get('timed_out')
      and '逾時' in r['slow']['note'] and wall < 20, (r['slow'], wall))
check('執行時 ModuleNotFoundError → SKIP（缺套件）', r['nomod']['status'] == 'SKIP' and 'no_such_pkg_xyz' in r['nomod']['note'])
check('能力不足 → SKIP 附原因', r['skipme']['status'] == 'SKIP' and r['skipme']['note'] == '沒有 GPU')
check('排除 → EXCLUDED', r['excl']['status'] == 'EXCLUDED')
check('結果順序同輸入', [x['name'] for x in res] == [i.name for i in items])
check('結束碼：有 FAIL → 2', TA.exit_code(res) == 2)
check('結束碼：只有 SKIP → 1', TA.exit_code([r['ok'], r['skipme'], r['excl']]) == 1)
check('結束碼：全過（排除不算）→ 0', TA.exit_code([r['ok'], r['excl']]) == 0)

print('3. 平行上限與互斥')
lock = threading.Lock()
state = dict(cur=0, peak=0)
orig = TA.run_item


def spy(it, timeout):
    with lock:
        state['cur'] += 1
        state['peak'] = max(state['peak'], state['cur'])
    time.sleep(0.2)
    with lock:
        state['cur'] -= 1
    return dict(name=it.name, kind=it.kind, breakpoints=it.bps, status='PASS', sec=0.2, note='', tail=[])


TA.run_item = spy
TA.run_items([fake(f'p{i}', '') for i in range(8)], jobs=3, timeout=5)
check('同時數不超過 jobs=3', state['peak'] == 3, state)
state.update(cur=0, peak=0)
TA.run_items([fake(f'c{i}', '', kind='control') for i in range(6)], jobs=6, timeout=5, kind_limit={'control': 2})
check('Control 類另限同時 2', state['peak'] == 2, state)
state.update(cur=0, peak=0)
TA.run_items([fake(f'l{i}', '', lock='recipes') for i in range(3)], jobs=3, timeout=5)
check('同 lock 的項目不同時跑', state['peak'] == 1, state)
TA.run_item = orig

print('4. --only / --quick 篩選')
pool = [fake('control:upstream', '', ('上位機協議',), est=5), fake('grab:rdma_dest_map', '', ('RDMA', '降級'), est=5),
        fake('py:big', '', ('自動調整',), est=200)]
run, out = TA.select(pool, only='RDMA')
check('--only 斷點名', [i.name for i in run] == ['grab:rdma_dest_map'])
run, out = TA.select(pool, only='control:up, 自動調整')
check('--only 名稱片段 + 斷點（逗號）', [i.name for i in run] == ['control:upstream', 'py:big'])
run, out = TA.select(pool, quick=True)
check('--quick 篩掉預估 > 60 s 的，列為未跑（不算 SKIP）', [i.name for i in out] == ['py:big'] and len(run) == 2
      and '--quick' in out[0].note)

print('5. 矩陣與報告')
m = TA.matrix(res)
check('矩陣列出全部 11 個斷點', all(b in m for b in TA.BREAKPOINTS))
check('多斷點的項目每個斷點各算一次', m['IP 演算法']['FAIL'] == 1 and m['結果可信度']['FAIL'] == 1)
check('排除不進矩陣', all(n != 'excl' for row in m.values() for n, _ in row['items']))
check('逾時歸到「逾時」斷點的 FAIL', m['逾時']['FAIL'] == 1)
meta = dict(host='h', started='2026-12-05 10:00:00', capabilities='角色 X', git='abc', args='--quick', jobs=2,
            timeout=180, wall_sec=1.0, exit=TA.exit_code(res))
md = TA.render_md(meta, res)
check('Markdown 有矩陣表頭與每個斷點一列', '| 斷點 | PASS | FAIL | SKIP |' in md and all(f'| {b} |' in md for b in TA.BREAKPOINTS))
check('Markdown 有失敗輸出區塊（只有最後 30 行：line 70–99）', '### `bad`' in md and 'line 99' in md
      and 'line 70' in md and 'line 69' not in md)
check('Markdown 寫出結束碼', '結束碼 2' in md)
outdir = os.path.join(TMP, 'out')
mdp, jsp = TA.out_paths(outdir + os.sep, dt_now := __import__('datetime').datetime(2026, 12, 5, 9, 8, 7))
check('--out 給目錄 → 目錄/testall_<時間>.md', mdp == os.path.join(outdir, 'testall_090807.md') and jsp.endswith('.json'))
TA.write_reports(meta, res, mdp, jsp)
j = json.load(open(jsp, encoding='utf-8'))
check('JSON：meta / totals / matrix / results', j['totals']['FAIL'] == 2 and j['matrix']['RDMA']['PASS'] == 1
      and len(j['results']) == len(res) and j['meta']['exit'] == 2, j['totals'])
mdp2, _ = TA.out_paths(os.path.join(TMP, 'x', 'r.md'))
check('--out 給檔名 → 用那個檔名', mdp2 == os.path.join(TMP, 'x', 'r.md'))
ro = os.path.join(TMP, 'ro')
os.makedirs(ro)
os.chmod(ro, 0o555)
fb, _ = TA.out_paths(os.path.join(ro, 'sub', 'r.md'), dt_now)
os.chmod(ro, 0o755)
check('輸出目錄不可寫 → 退回 ~/cfaoi_logs/testall/', fb.startswith(os.path.expanduser('~/cfaoi_logs/testall/')), fb)
if os.path.exists(fb):
    os.remove(fb)

print('6. 實測耗時快取')
TA.save_durations([dict(name='a', status='PASS', sec=12.3), dict(name='b', status='FAIL', sec=99, timed_out=True),
                   dict(name='c', status='SKIP', sec=0)])
d = TA.load_durations()
check('只記 PASS/FAIL 且非逾時的實測秒數', d.get('a') == 12.3 and 'b' not in d and 'c' not in d, d)

print('全數通過' if not FAIL else f'失敗 {len(FAIL)} 項：{FAIL}')
sys.exit(1 if FAIL else 0)
