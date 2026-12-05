#!/usr/bin/env python3
"""run_glass 狀態判定的離線單元測試（不需影像、IP、Spark；< 10 s）。

1. 連續 3 次不 OK → REVIEW：每片玻璃資料夾名不同（線上 P<片號>）也要累計；OK 歸零；scope（型號）分開計
2. 給人員看的 why 是白話（無內部名詞 / 路徑），技術原文在 why_detail
3. pitch 量不出來（analyze_strip 回 error）→ RETRY、不調參；pitch_warning 轉白話
4. 一台出錯不拖垮整輪：讀不到影像 / 沒影像 → ERROR；worker 被砍（BrokenProcessPool）只影響那台；
   整輪（main）全部台都出錯仍寫 glass_summary.json
5. mark_pick：沒有可用 Mark → 白話 + 三個選項 + advice 代碼
跑法：python3 tools/autotune/test_run_glass_status.py    預期「全數通過」、exit 0
"""
import json
import os
import subprocess
import sys
import tempfile
import types
from concurrent.futures import ProcessPoolExecutor

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import run_glass as RG  # noqa: E402
import mark_pick as MP  # noqa: E402

FAIL = []
TMP = tempfile.mkdtemp(prefix='rg_status_test_')
JARGON = ('sheet.png', 'artifacts/', '--', 'zone', 'floor', 'cascade', 'Traceback', 'Error:', '.json')


def check(name, cond, detail=''):
    print(f"  {'PASS' if cond else 'FAIL'}  {name}{('  — ' + str(detail)) if detail and not cond else ''}")
    if not cond:
        FAIL.append(name)


def plain_ok(s):
    return isinstance(s, str) and s and not any(j in s for j in JARGON)


def args(glass, scope='', out=None):
    return types.SimpleNamespace(state=os.path.join(TMP, 'state.json'), glass=glass, max_tries=3, scope=scope,
                                 out=out or os.path.join(TMP, 'out_' + os.path.basename(glass)))


def retry_row(ccd='IP05'):
    return {'ccd': ccd, 'th': [{'dark': 0.8, 'bright': 1.2}] * 3, 'candidates': [],
            'chips': [{'flags': []}, {'flags': ['雜訊壓不住']}, {'flags': ['點位過多，未收斂']}]}


def ok_row(ccd='IP05'):
    return {'ccd': ccd, 'th': [{'dark': 0.8, 'bright': 1.2}], 'candidates': [], 'chips': [{'flags': []}]}


print('1. 連續不 OK 計數（每片資料夾名不同）')
seq = []
for i, glass in enumerate(('/x/ingest/P11111111', '/x/ingest/P22222222', '/x/ingest/P33333333')):
    r = [retry_row()]
    RG.apply_decisions(r, args(glass))
    seq.append((r[0]['status'], r[0]['fails']))
check('第 1、2 片 RETRY（fails 1、2），第 3 片 REVIEW', seq == [('RETRY', 1), ('RETRY', 2), ('REVIEW', 3)], seq)
r = [retry_row()]
RG.apply_decisions(r, args('/x/ingest/P44444444'))
review_why = r[0]['status_why']
check('REVIEW 的 why 是白話、說要人員做什麼', plain_ok(review_why) and '人員' in review_why and '連續' in review_why, review_why)
check('REVIEW 的 why_detail 留技術原文', '雜訊壓不住' in r[0]['status_why_detail'], r[0]['status_why_detail'])
r = [ok_row()]
RG.apply_decisions(r, args('/x/ingest/P55555555'))
r2 = [retry_row()]
RG.apply_decisions(r2, args('/x/ingest/P66666666'))
check('OK 歸零後下一次不 OK 從 1 起算', r[0]['fails'] == 0 and r2[0]['status'] == 'RETRY' and r2[0]['fails'] == 1,
      (r[0]['fails'], r2[0]['status'], r2[0]['fails']))
r3 = [retry_row()]
RG.apply_decisions(r3, args('/x/ingest/P77777777', scope='T550'))
check('不同 scope（型號）分開計', r3[0]['fails'] == 1, r3[0]['fails'])
st = json.load(open(os.path.join(TMP, 'state.json')))
check('狀態檔鍵 = CCD / scope/CCD（不含玻璃資料夾名）', set(st) == {'IP05', 'T550/IP05'}, sorted(st))
res_json = os.path.join(TMP, 'out_P77777777', 'IP05', 'result.json')
rj = json.load(open(res_json)) if os.path.isfile(res_json) else {}
check('每台都寫 result.json（含 status / status_why / status_why_detail）',
      rj.get('status') == 'RETRY' and rj.get('status_why') and 'status_why_detail' in rj, rj.get('status'))
check('RETRY why 說哪顆晶片、建議檢查修正手動門檻',
      '晶片 1' in r3[0]['status_why'] and '晶片 2' in r3[0]['status_why'] and '檢查修正' in r3[0]['status_why']
      and plain_ok(r3[0]['status_why']), r3[0]['status_why'])

print('2. 白話 why / why_detail')
cases = {
    'floor': ({'ccd': 'IP01', 'anomaly': True, 'anomaly_kind': ['floor'], 'floor': {'floor_dark': 0.2, 'floor_bright': 1.6},
               'warning': '影像異常（雜訊底線 0.200/1.600 偏離全片中位數 0.720/1.220）→ …'}, 'BYPASS', '雜點比其他台多'),
    'cands': ({'ccd': 'IP01', 'anomaly': True, 'anomaly_kind': ['cands'], 'th': [], 'candidates': [{}] * 60,
               'warning': '影像異常（候選 60 顆 > 50）'}, 'BYPASS', '疑似缺陷太多'),
    'flood': ({'ccd': 'IP01', 'stage1_flood': True, 'warning': '第一段粗篩最嚴 (0.3, 2.4) 仍超過每 zone 8000 顆 → …'},
              'RETRY', '雜點太多'),
    'dark': ({'ccd': 'IP01', 'dark': True, 'glass_brightness': 9.1, 'warning': '影像偏暗（玻璃亮度中位數 9.1 < 15）'},
             'BYPASS', '影像太暗'),
    'nochip': ({'ccd': 'IP01', 'error': '找不到晶片（沒有 pattern？）'}, 'BYPASS', '找不到晶片'),
    'timeout': ({'ccd': 'IP01', 'timeout': True, 'warning': '本輪時間到，掃描未完成 → 下一輪再調'}, 'RETRY', '時間到'),
    'cluster': ({'ccd': 'IP01', 'th': [{'dark': .8, 'bright': 1.2}], 'chips': [{}], 'candidates': [],
                 'artifact_counts': {'cluster': 57}}, 'OK', '檢查修正看假點'),
    'dark_rel': ({'ccd': 'IP01', 'th': [{'dark': .8, 'bright': 1.2}], 'chips': [{}], 'candidates': [], 'dark_rel': [25, 60],
                  'warning': '比其他 CCD 暗（25 < 全片中位數 60 × 0.5）→ 查光源/相機'}, 'OK', '比其他台暗'),
    'crash': ({'ccd': 'IP01', 'crash': "OSError: 讀不到影像：/a/b.tif", 'crash_kind': 'image'}, 'ERROR', '讀不到'),
}
for name, (row, want_st, want_txt) in cases.items():
    st_, why, detail = RG.decide(row)
    check(f'{name}：{want_st}、白話含「{want_txt}」', st_ == want_st and want_txt in why and plain_ok(why), (st_, why))
    if name != 'cluster':
        check(f'{name}：why_detail 有技術原文', bool(detail), detail)
check('成串假點不再叫人看 artifacts/sheet.png', 'sheet.png' not in RG.decide(cases['cluster'][0])[1])

print('3. pitch 量不出來 → RETRY；pitch_warning 白話')
ccd = os.path.join(TMP, 'glassA', 'IP03')
os.makedirs(ccd)
open(os.path.join(ccd, 'IP03_Origin000000.tif'), 'wb').close()
fake_r = {'pitch': (26.0, 18.0), 'chips': [{'x0': 0, 'y0': 0, 'x1': 10, 'y1': 10}], 'dummy': [], 'roi_frac': 0.5,
          'pattern_frac': 0.5, 'slice_h': 10, 'width': 10, 'height': 10, 'glass_brightness': 60,
          'error': 'pitch 量不出來（沒有 pattern？）', 'pitch_est': {'first': None, 'vote': None}}
orig = RG.front_cached
RG.front_cached = lambda paths, compute: (fake_r, {'floor_dark': 0.7, 'floor_bright': 1.2}, False)
try:
    res = RG.one_ccd((ccd, '/bin/false', os.path.join(TMP, 'outA'), [], 5, 5, 0.03, (1, 1)))
    st_, why, detail = RG.decide(res)
    check('pitch_fail → RETRY、不調參（沒有 th）', res.get('pitch_fail') and 'th' not in res and st_ == 'RETRY', (st_, res.keys()))
    check('why = 量不到晶片週期 → 確認對焦 / pitch 提示', '量不到晶片週期' in why and 'pitch 提示' in why and plain_ok(why), why)
    check('why_detail 帶 analyze_strip 原文', 'pitch 量不出來' in detail, detail)
    fake_r2 = dict(fake_r, pitch_hint=[38.0, 27.0], pitch=(26.0, 18.0),
                   pitch_warning='pitch 26.00×18.00 離提示 38.00×27.00 31.6%（> 5%）→ 確認光學解析度 / 機種設定')
    fake_r2.pop('error')
    fake_r2['glass_brightness'] = 9                                   # 偏暗 → 不往下調參（不需 IP），但 pitch_warning 要在
    RG.front_cached = lambda paths, compute: (fake_r2, {'floor_dark': 0.7, 'floor_bright': 1.2}, False)
    res2 = RG.one_ccd((ccd, '/bin/false', os.path.join(TMP, 'outA'), [], 5, 5, 0.03, (1, 1)))
    pw = res2.get('pitch_warning', '')
    check('pitch_warning 白話、提示數字在、原文在 pitch_warning_detail',
          '跟設定的 pitch 提示' in pw and '38.0×27.0' in pw and plain_ok(pw) and '31.6%' in res2.get('pitch_warning_detail', ''), pw)
finally:
    RG.front_cached = orig

print('4. 一台出錯不拖垮整輪')
empty = os.path.join(TMP, 'glassB', 'IP07')
os.makedirs(empty)
r = RG.one_ccd((empty, '/bin/false', os.path.join(TMP, 'outB'), [], 5, 5, 0.03, (1, 1)))
check('沒影像 → crash_kind no_image、ERROR', r.get('crash_kind') == 'no_image' and RG.decide(r)[0] == 'ERROR', r)
bad = os.path.join(TMP, 'glassB', 'IP08')
os.makedirs(bad)
with open(os.path.join(bad, 'IP08_Origin000000.tif'), 'wb') as f:
    f.write(b'not a tiff')
RG.FRONT_CACHE = ''
r = RG.one_ccd((bad, '/bin/false', os.path.join(TMP, 'outB'), [], 5, 5, 0.03, (1, 1)))
check('壞圖 → crash_kind image、ERROR、why 白話', r.get('crash_kind') == 'image' and RG.decide(r)[0] == 'ERROR'
      and plain_ok(RG.decide(r)[1]), r)
check('前段（front_info）壞圖也只回錯誤列', RG.front_info(bad).get('crash_kind') == 'image')


def _work(x):
    if x == 2:
        os._exit(9)                                                   # 模擬 worker 被 OOM 砍掉
    return {'ccd': f'IP{x:02d}', 'v': x}


with ProcessPoolExecutor(1) as ex:
    out = RG.run_isolated(ex, _work, [1, 2, 3], lambda it, e: RG.crash_info(f'/g/IP{it:02d}', e))
check('worker 被砍 → 該台 ERROR(worker)，先完成的台結果保留',
      out[0].get('v') == 1 and out[1].get('crash_kind') == 'worker' and all('ccd' in o for o in out),
      [o.get('crash_kind') or o.get('v') for o in out])

outC = os.path.join(TMP, 'outC')
p = subprocess.run([sys.executable, os.path.join(HERE, 'run_glass.py'), '--glass', os.path.join(TMP, 'glassB'),
                    '--ip', '/bin/false', '--out', outC, '--state', os.path.join(TMP, 'stateC.json'),
                    '--jobs', '2', '--no-front-cache', '--budget-sec', '60'], capture_output=True, text=True, timeout=120)
gs = os.path.join(outC, 'glass_summary.json')
rows = json.load(open(gs)) if os.path.isfile(gs) else []
check('整輪全部台出錯：程式正常結束、glass_summary.json 照寫', p.returncode == 0 and len(rows) == 2,
      (p.returncode, p.stderr[-500:]))
check('glass_summary 每列 status=ERROR、有 status_why / status_why_detail',
      all(x.get('status') == 'ERROR' and plain_ok(x.get('status_why')) and x.get('status_why_detail') for x in rows),
      [(x.get('ccd'), x.get('status'), x.get('status_why')) for x in rows])

print('5. mark_pick：沒有可用 Mark')
w, adv = MP.advise(False, [], [{'uniq': 0.05}, {'uniq': 0.1}, {'uniq': 0.6}])
check('重複圖案 → advice periodic、三個選項、無指令列參數', adv == ['periodic'] and all(o in w[0] for o in MP.NO_MARK_OPTIONS)
      and '--' not in w[0], (adv, w))
w, adv = MP.advise(False, [], [{'uniq': 0.6, 'subpix_err': 0.9}])
check('自測不穩 → advice unstable', adv == ['unstable'], adv)
w, adv = MP.advise(True, [], [])
check('偏暗且沒候選 → advice [dark, none]、兩則白話', adv == ['dark', 'none'] and len(w) == 2 and '先調亮度' in w[0], (adv, w))
w, adv = MP.advise(False, [{'uniq': 0.6}], [{'uniq': 0.6}])
check('有通過 → 無警告', w == [] and adv == [])

print('\n' + ('全數通過' if not FAIL else f'失敗 {len(FAIL)} 項：{FAIL}'))
sys.exit(1 if FAIL else 0)
