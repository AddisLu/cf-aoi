#!/usr/bin/env python3
"""離線測試 daily_digest.py + rootcause.py（假資料，不碰 /srv/cfaoi）。

  python3 tools/triage/test_daily_digest.py              跑全部測試，預期「全數通過」、exit 0
  python3 tools/triage/test_daily_digest.py --make-demo DIR   只造一份假機台資料夾（DIR/10_logs、DIR/40_defects），給人工跑 daily_digest

假資料：今天（2026-12-05）有 6 片，CCD07 掉張 / 送圖失敗多、CCD12 對位失敗、CCD03 爆量、IP 重啟 2 次、
P05/P04/P06/P10/P11 異常卡、frame_loss / cam_align_fail / defect_flood 行車紀錄（含節流行）、健檢 1 FAIL；
過去 7 天每天 5 片都正常 → 「和過去 7 天比」要抓到掉張、送圖失敗、對位失敗、爆量、IP 重啟變差。
"""
import datetime as dt
import json
import os
import shutil
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import daily_digest as D  # noqa: E402
import rootcause as R  # noqa: E402

FAIL = []
DAY = dt.date(2026, 12, 5)


def check(name, cond, detail=''):
    print(f"  {'PASS' if cond else 'FAIL'}  {name}{('  — ' + str(detail)[:300]) if detail and not cond else ''}")
    if not cond:
        FAIL.append(name)


def w(path, text):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, 'w', encoding='utf-8') as f:
        f.write(text)


def jl(rows):
    return ''.join(json.dumps(r, ensure_ascii=False) + '\n' for r in rows)


def iso(d, hh, mm, ss=0, ms=0):
    return f'{d:%Y-%m-%d}T{hh:02d}:{mm:02d}:{ss:02d}.{ms:03d}'


def make_day(home, day, bad=False):
    """在 home（機台資料夾格式）造一天的資料。bad=True → 今天的異常劇本。"""
    d = f'{day:%Y%m%d}'
    logs = os.path.join(home, '10_logs', d)
    defects = os.path.join(home, '40_defects', d)
    n_panels = 6 if bad else 5
    # Grab 每片報告
    panels = []
    for i in range(n_panels):
        t0 = dt.datetime.combine(day, dt.time(9, 0)) + dt.timedelta(minutes=10 * i)
        dur = 20 + i if not (bad and i == 5) else 41          # 今天最後一片超過節拍
        cams = []
        for cid in (3, 7, 12, 20):
            c = {'cam_id': cid, 'sent': 63, 'grabbed': 63, 'stitch_dropped': 0, 'send_failed': 0, 'faulted': False, 'error': ''}
            if bad and cid == 7:
                c.update(stitch_dropped=2, send_failed=3, sent=58)
            if bad and cid == 20 and i == 2:
                c.update(faulted=True, error='pylon: device removed', grabbed=30, sent=30)
            cams.append(c)
        panels.append({'panel_id': f'GL{d}{i:03d}', 'hash': 1000 + i, 'start': t0.isoformat(timespec='milliseconds'),
                       'end': (t0 + dt.timedelta(seconds=dur)).isoformat(timespec='milliseconds'), 'cams': cams})
    w(os.path.join(logs, f'grab_panels_{d}.jsonl'), jl(panels))
    # IP 結果（每台每片 1 個 ResultInfo；簡化）
    for i in range(n_panels):
        for cid in (3, 7, 12, 20):
            pid = f'CCD{cid:02d}_{i + 1:06d}'
            cnt = 10000 if (bad and cid == 3 and i < 2) else 2
            r = {'panel_id': pid, 'recipe_name': 'DEFAULT', 'DefectCnt': cnt, 'pass': cnt < 5,
                 'total_time_ms': 30.0 + i + (60 if bad and cid == 3 else 0)}
            if bad and cid == 7 and i == 1:
                r['frame_loss'] = {'panel_incomplete': True, 'lost_frames': 1, 'lost_slices': [12], 'unattributed': 0}
            w(os.path.join(defects, f'{pid}_DEFAULT', f'{pid}_DEFAULT_ResultInfo.json'), json.dumps(r))
    # IP 行車紀錄（歸檔後名稱 spark1_diag.jsonl / spark1_incident_*.json）
    diag = [{'type': 'session', 'ts': iso(day, 8, 0), 'mode': 'rdma-process', 'recipe': 'DEFAULT'},
            {'type': 'recipe', 'ts': iso(day, 8, 0, 5), 'label': 'DEFAULT', 'zones': []},
            {'type': 'stats', 'ts': iso(day, 9, 5), 'frames': 200, 'fps': 70.1, 'gpu_ms_p50': 7.4, 'gpu_ms_p95': 9.0,
             'gpu_ms_max': 14.0, 'defects_sum': 20, 'defects_max': 3, 'queue_peak': 2}]
    if bad:
        diag += [
            {'type': 'incident', 'ts': iso(day, 9, 10, 1, 1), 'kind': 'frame_loss', 'detail': 'cam7 本片遺失 1 幀 → panel_incomplete',
             'file': f'incident_{d}_091001_001.json'},
            {'type': 'incident', 'ts': iso(day, 9, 20, 2, 2), 'kind': 'cam_align_fail',
             'detail': 'CCD12 panel=1002 slice=3 → 不平移：score 0.31 < 0.5', 'file': f'incident_{d}_092002_002.json'},
            {'type': 'incident_suppressed', 'ts': iso(day, 9, 20, 5), 'kind': 'cam_align_fail', 'suppressed': 1},
            {'type': 'incident_suppressed', 'ts': iso(day, 9, 20, 9), 'kind': 'cam_align_fail', 'suppressed': 101},
            {'type': 'incident', 'ts': iso(day, 9, 30, 3, 3), 'kind': 'defect_flood', 'panel_id': 'CCD03_000001',
             'detail': '缺陷爆量 panel=CCD03_000001 GPU過濾前total=58000', 'file': f'incident_{d}_093003_003.json'},
            {'type': 'session', 'ts': iso(day, 9, 40), 'mode': 'rdma-process', 'recipe': 'DEFAULT'},
            {'type': 'session', 'ts': iso(day, 10, 5), 'mode': 'rdma-process', 'recipe': 'DEFAULT'},
        ]
        w(os.path.join(logs, 'spark1_incident_093003_003.json'),
          json.dumps({'type': 'incident', 'kind': 'defect_flood', 'ts': iso(day, 9, 30, 3, 3),
                      'current_frame': {'panel_id': 'CCD03_000001', 'cam_id': 3}}))
    w(os.path.join(logs, 'spark1_diag.jsonl'), jl(diag))
    # IP 狀態快照（cand_max / started_at）
    snaps = []
    for i in range(n_panels):
        sa = 1764900000 + (0 if i < 2 else (100 if i < 4 else 200)) if bad else 1764900000
        snaps.append({'started_at': sa, 'recipe_loaded': True,
                      'panel_report': {'3': {'panel': 1000 + i, 'cand_max': 14200 if bad and i < 2 else 3000 + 100 * i},
                                       '7': {'panel': 1000 + i, 'cand_max': 2500}}})
    w(os.path.join(logs, f'ip_status_{d}.jsonl'), jl(snaps))
    # Control
    iss = []
    if bad:
        iss = [
            {'time': iso(day, 9, 10, 2), 'action': 'raise', 'key': 'P05:7', 'code': 'P05', 'title': 'CCD07 這片有缺張', 'what': '傳輸中遺失 1 張', 'count': 1, 'is_new': True},
            {'time': iso(day, 9, 20, 3), 'action': 'raise', 'key': 'P05:7', 'code': 'P05', 'title': 'CCD07 這片有缺張', 'what': '有 3 張沒送到', 'count': 2, 'is_new': False},
            {'time': iso(day, 9, 20, 4), 'action': 'raise', 'key': 'P04:12', 'code': 'P04', 'title': 'CCD12 對位找不到 Mark', 'what': 'score 低', 'count': 1, 'is_new': True},
            {'time': iso(day, 9, 20, 5), 'action': 'note', 'key': 'P04:12', 'code': 'P04', 'title': '', 'what': '', 'note': '人員已看'},
            {'time': iso(day, 9, 30, 4), 'action': 'raise', 'key': 'P06', 'code': 'P06', 'title': '缺陷爆量：CCD03', 'what': '', 'is_new': True},
            {'time': iso(day, 9, 30, 5), 'action': 'raise', 'key': 'P11', 'code': 'P11', 'title': '候選點異常多（提醒）：CCD03', 'what': 'CCD03 這片在過濾前的候選點最多 14200 顆（提醒門檻 10000）', 'is_new': True},
            {'time': iso(day, 9, 40, 1), 'action': 'raise', 'key': 'P10:IpSpark', 'code': 'P10', 'title': 'IpSpark 重新啟動過', 'what': '', 'is_new': True},
            {'time': iso(day, 9, 41, 0), 'action': 'resolve', 'key': 'P10:IpSpark', 'code': 'P10', 'title': 'IpSpark 重新啟動過', 'what': '', 'resolved_by': 'auto'},
            {'time': iso(day, 10, 5, 1), 'action': 'raise', 'key': 'P10:IpSpark', 'code': 'P10', 'title': 'IpSpark 重新啟動過', 'what': '', 'is_new': True},
        ]
    w(os.path.join(logs, f'issues_{d}.jsonl'), jl(iss))
    cf = []
    for i in range(n_panels):
        t = f'{day:%Y-%m-%d} 09:{10 * i % 60:02d}:00.000'
        cf.append(f'{t}\tfrom=192.168.10.5:50000\tms=12\treq=CF_LOAD_RECIPE|DEFAULT|GL{i}\tresp=CF_LOAD_RECIPE|OK|||||||')
        resp = 'CF_GET_RESULT|ERR|result unavailable: IpSpark' if bad and i == 4 else 'CF_GET_RESULT|OK|2||||||'
        cf.append(f'{t}\tfrom=192.168.10.5:50000\tms={40 + i}\treq=CF_GET_RESULT|GL{i}\tresp={resp}')
    w(os.path.join(logs, f'cf_{d}.log'), '\n'.join(cf) + '\n')
    cl = [f'{day:%Y-%m-%d} 09:00:00.000 [INFO] 啟動']
    if bad:
        cl += [f'{day:%Y-%m-%d} 09:10:02.000 [WARN] [異常 P05] CCD07 這片有缺張：傳輸中遺失 1 張',
               f'{day:%Y-%m-%d} 09:40:00.000 [ERROR] IpSpark 連線中斷 (5000 ms)']
    w(os.path.join(logs, f'control_{d}.log'), '\n'.join(cl) + '\n')
    # 健檢
    items = [{'area': 'RDMA', 'level': 'OK', 'title': 'Grab ↔ Spark RDMA 正常'}]
    if bad:
        items += [{'area': '取像', 'level': 'FAIL', 'title': 'CCD07 掉封包（影像不完整）', 'evidence': '完整率 91%'},
                  {'area': '主機', 'level': 'WARN', 'title': 'Spark 和 Grab 時間差 +2.3 秒'}]
    w(os.path.join(logs, 'grab_triage_101500.json'),
      json.dumps({'time': f'{day:%Y-%m-%d}T10:15:00', 'machine': 'DownGrab', 'items': items, 'facts': {}}, ensure_ascii=False))


def make_demo(home):
    for i in range(1, 8):
        make_day(home, DAY - dt.timedelta(days=i))
    make_day(home, DAY, bad=True)


# ═══════════════════════════════════════════════════════════════════
def main():
    tmp = tempfile.mkdtemp(prefix='digest_test_')
    try:
        run(tmp)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    print('\n全數通過' if not FAIL else f'\n{len(FAIL)} 項失敗：{FAIL}')
    return 1 if FAIL else 0


def run(tmp):
    print('1. 真因對照表')
    ents = R.load_map()
    probs = R.check_map(ents)
    check('對照表格式 / 代碼齊全 / 程式位置存在', not probs, probs[:5])
    ids = {e['id'] for e in ents}
    for need in ('A1', 'A12', 'B7', 'C17', 'P01', 'P11', 'T01', 'T08', 'S01', 'S08'):
        check(f'含 {need}', need in ids)
    check('fault_inject 13 情境', sum(1 for e in ents if e['id'].startswith('FI-')) == 13)
    check('健檢規則條目 ≥ 30', sum(1 for e in ents if e['id'].startswith('TRG-')) >= 30)
    check('每條有知識庫頁名（CF-AOI 開頭或 37 路…）', all(all(k.startswith(('CF-AOI', '37 路')) for k in e['kb']) for e in ents))
    ex, rel = R.find(ents, 'p05')
    check('--code 不分大小寫', ex and ex[0]['id'] == 'P05')
    check('--code 列相關條目（A5 證據含 P05）', any(e['id'] == 'A5' for e in rel))
    p = subprocess.run([sys.executable, os.path.join(HERE, 'rootcause.py'), '--code', 'P05'], capture_output=True, text=True)
    check('CLI --code P05', p.returncode == 0 and '## P05' in p.stdout and 'IssueService.cs:228' in p.stdout and '[[CF-AOI' in p.stdout, p.stdout[:300])
    p = subprocess.run([sys.executable, os.path.join(HERE, 'rootcause.py'), '--code', 'Z99'], capture_output=True, text=True)
    check('CLI --code 不存在 → rc 1', p.returncode == 1 and '沒有' in p.stdout)
    p = subprocess.run([sys.executable, os.path.join(HERE, 'rootcause.py'), '--check'], capture_output=True, text=True)
    check('CLI --check', p.returncode == 0 and '全部通過' in p.stdout, p.stdout)

    print('2. rootcause 排序')
    tri = os.path.join(tmp, 'grab_triage_x.json')
    w(tri, json.dumps({'time': '2026-12-05T10:00:00', 'items': [
        {'area': '相機', 'level': 'FAIL', 'title': 'Grab 程式沒有回應（8100）'},
        {'area': '主機', 'level': 'OK', 'title': '主機設定正常'}]}, ensure_ascii=False))
    p = subprocess.run([sys.executable, os.path.join(HERE, 'rootcause.py'), tri, '--json', '--top', '5'], capture_output=True, text=True)
    j = json.loads(p.stdout)
    top = [c['id'] for c in j['candidates']]
    check('健檢 json → Grab 沒回應排第一群', j['kind'] == 'triage' and top and top[0] in ('TRG-grab-noresp', 'FI-grab_down'), top)
    check('OK 項不算證據', all('主機設定正常' not in ' '.join(c['evidence']) for c in j['candidates']))
    r = R.rank({'code:P05': 3, 'signal:drop': 7, 'signal:send_failed': 5}, [])
    check('P05 卡 → P05 條排第一（代碼本身 ×2）', r and r[0]['id'] == 'P05', [x['id'] for x in r])
    check('A5（吞吐）也進候選', any(x['id'] == 'A5' for x in r))
    check('無證據 → 空', R.rank({}, []) == [])

    print('3. daily_digest：機台資料夾（今天異常、過去 7 天正常）')
    home = os.path.join(tmp, 'srv')
    make_demo(home)
    m = D.build(DAY, home=home)
    check('來源齊全', all(m['sources'][k] for k in ('diag', 'incident', 'result', 'panels', 'issues', 'cf', 'control', 'triage', 'ip_status')), m['sources'])
    check('片數 6', m['panels']['count'] == 6, m['panels'])
    ts = m['panels']['time_s']
    check('每片時間 p50/p95/max', (ts['p50'], ts['p95'], ts['max']) == (22.0, 24.0, 41.0), ts)
    check('超過節拍 1 片', m['panels']['over_takt'] == 1)
    check('影像 24 張、爆量 2、NG 2、不完整 1', (m['images']['count'], m['images']['flood'], m['images']['ng'], m['images']['incomplete']) == (24, 2, 2, 1), m['images'])
    c7 = m['cams']['7']
    check('CCD07 掉張 = 拼接 2×6 + 遺失 1 = 13', c7['drop'] == 13, c7)
    check('CCD07 送圖失敗 18', c7['send_failed'] == 18, c7)
    check('CCD12 對位失敗 1（行車紀錄，P04 不重複算）', m['cams']['12']['align_fail'] == 1, m['cams']['12'])
    check('CCD03 爆量 2', m['cams']['3']['flood'] == 2, m['cams']['3'])
    check('CCD20 取像中斷 1 + 錯誤文字', m['cams']['20']['faulted'] == 1 and 'device removed' in m['cams']['20']['errors'][0])
    check('異常碼 P05 發生 2（is_new=false 也是再發生）', m['codes']['P05']['raise'] == 2, m['codes'].get('P05'))
    check('P10 發生 2、解除 1', (m['codes']['P10']['raise'], m['codes']['P10']['resolve']) == (2, 1))
    check('note 不算發生', m['codes']['P04']['raise'] == 1)
    check('時間線依時間排序', [t['time'] for t in m['code_timeline']] == sorted(t['time'] for t in m['code_timeline']))
    check('incident 計數', m['incidents'] == {'frame_loss': 1, 'cam_align_fail': 1, 'defect_flood': 1}, m['incidents'])
    check('節流筆數另計（101）', m['incidents_suppressed'] == {'cam_align_fail': 101}, m['incidents_suppressed'])
    check('IP 重啟 2（session 3 次 / started_at 變 2 次 / P10 2 次）', m['ip']['restarts'] == 2 and m['ip']['sessions'] == 3, m['ip'])
    cm = m['cand_max']
    check('cand_max 有 panel_report 與 P11 來源', set(cm['sources']) == {'panel_report', 'P11'}, cm)
    check('cand_max max 14200、超過門檻 3 筆', cm['max'] == 14200 and cm['over_warn'] == 3, cm)
    check('CF_GET_RESULT 失敗 1', m['cf']['errors'].get('CF_GET_RESULT') == 1, m['cf'])
    check('control log WARN 1 / ERROR 1', (m['control_log']['WARN'], m['control_log']['ERROR']) == (1, 1))
    check('健檢取最新一份的 FAIL/WARN', m['triage'] and len(m['triage']['items']) == 2)
    worse = {x['metric'] for x in m['compare']['worse']}
    check('過去 7 天有資料', m['compare']['days_with_data'] == 7, m['compare'])
    for k in ('drop', 'send_failed', 'align_fail', 'flood', 'ip_restarts', 'cand_p95', 'image_p95_ms', 'result_err'):
        check(f'變差：{k}', k in worse, sorted(worse))
    check('沒變的不列（每片時間 p95 只多幾秒）', 'panel_p95_s' not in worse)
    rc = [r['id'] for r in m['rootcause']]
    check('真因候選含 P05 / P06 / P10 / P04', {'P05', 'P06', 'P10', 'P04'} <= set(rc), rc)
    check('真因候選含健檢掉封包條目', any(i in rc for i in ('TRG-cap-pkt', 'FI-packet_loss')) or
          any(x['id'] in ('TRG-cap-pkt', 'FI-packet_loss') for x in R.rank(m['signals'], [(i['level'], i['title']) for i in m['triage']['items']], top=0)), rc)
    md = D.render(m)
    for s in ('# CF-AOI 每日摘要 2026-12-05', '| CCD07 |', '## 異常碼（P / S / T）', 'P05', 'cand_max 分布',
              '今天和過去 7 天比', '最可能的真因', 'IP 重啟：2 次', '程式位置', '知識庫'):
        check(f'Markdown 含「{s}」', s in md)
    rows = [ln for ln in md.splitlines() if ln.startswith('| CCD')]
    check('相機表依合計排序（CCD07 第一）', rows and rows[0].startswith('| CCD07'), rows[:3])

    print('4. 存檔 / 退路 / CLI')
    p = subprocess.run([sys.executable, os.path.join(HERE, 'daily_digest.py'), '20261205', '--home', home],
                       capture_output=True, text=True)
    out_md = os.path.join(home, '10_logs', '20261205', 'daily_digest.md')
    check('CLI 存到 <home>/10_logs/<日期>/daily_digest.md', p.returncode == 0 and os.path.exists(out_md), p.stderr[-300:])
    j = json.load(open(out_md.replace('.md', '.json'), encoding='utf-8'))
    check('JSON 有 metrics / signals / rootcause', all(k in j for k in ('metrics', 'signals', 'rootcause', 'cams', 'codes')))
    # 過去某天先放一份「快取」→ 比較時優先讀它
    d1 = os.path.join(home, '10_logs', '20261204')
    w(os.path.join(d1, 'daily_digest.json'), json.dumps({'date': '20261204', 'metrics': {'drop': 999}}))
    m2 = D.build(DAY, home=home)
    check('過去日優先讀已存的 daily_digest.json', not any(x['metric'] == 'drop' and x['baseline'] == 999 for x in m2['compare']['worse'])
          and 'drop' in {x['metric'] for x in m2['compare']['worse']})
    os.remove(os.path.join(d1, 'daily_digest.json'))
    # 不可寫 → --out
    ro = os.path.join(home, '10_logs', '20261205')
    alt = os.path.join(tmp, 'alt_out')
    if os.geteuid() != 0:
        os.chmod(ro, 0o555)
        try:
            p = subprocess.run([sys.executable, os.path.join(HERE, 'daily_digest.py'), '2026-12-05', '--home', home, '--out', alt],
                               capture_output=True, text=True)
            check('目錄不可寫 → 退到 --out', p.returncode == 0 and os.path.exists(os.path.join(alt, 'daily_digest.md')), p.stderr[-300:])
        finally:
            os.chmod(ro, 0o755)
    p = subprocess.run([sys.executable, os.path.join(HERE, 'daily_digest.py'), '20261205', '--home', os.path.join(tmp, 'nope')],
                       capture_output=True, text=True)
    check('機台資料夾不存在 → rc 2 + 提示 --src', p.returncode == 2 and '--src' in p.stderr)
    dj = out_md.replace('.md', '.json')
    p = subprocess.run([sys.executable, os.path.join(HERE, 'rootcause.py'), dj, '--top', '3'], capture_output=True, text=True)
    check('rootcause.py 讀 digest json', p.returncode == 0 and '候選真因（digest' in p.stdout and '分數' in p.stdout, p.stdout[:200])

    print('5. --src 收集資料夾（任意擺放、缺來源略過）')
    src = os.path.join(tmp, 'collected')
    # 只有 IP 的 _diag（原始名稱）+ 沒有日期資料夾的結果夾 + Control logs/
    w(os.path.join(src, 'spark', '_diag', '20261205.jsonl'), jl([
        {'type': 'session', 'ts': '2026-12-05T08:00:00.000'},
        {'type': 'incident', 'ts': '2026-12-05T09:00:00.000', 'kind': 'cuda_fatal', 'detail': 'x', 'file': 'incident_20261205_090000_000.json'},
        {'type': 'session', 'ts': '2026-12-05T09:00:05.000'}]))
    w(os.path.join(src, 'spark', '_diag', '20261204.jsonl'), jl([{'type': 'incident', 'ts': '2026-12-04T09:00:00.000', 'kind': 'bad_json', 'detail': 'y'}]))
    w(os.path.join(src, 'spark', '_diag', 'incident_20261205_090000_000.json'), json.dumps({'kind': 'cuda_fatal', 'current_frame': {'cam_id': 9}}))
    w(os.path.join(src, 'results', 'CCD09_000001_DEFAULT', 'CCD09_000001_DEFAULT_ResultInfo.json'),
      json.dumps({'panel_id': 'CCD09_000001', 'DefectCnt': 1, 'pass': True, 'total_time_ms': 12.5}))
    w(os.path.join(src, 'control', 'logs', 'issues_20261205.jsonl'), jl([{'Time': '2026-12-05T09:00:06', 'Action': 'raise', 'Key': 'P10:IpSpark', 'Code': 'P10', 'Title': 'x', 'What': ''}]))
    w(os.path.join(src, 'control', 'logs', 'issues_20261204.jsonl'), jl([{'time': '2026-12-04T09:00:06', 'action': 'raise', 'key': 'P07', 'code': 'P07'}]))
    m = D.build(DAY, src=src)
    check('只讀當日 _diag（20261204 的不算）', m['incidents'] == {'cuda_fatal': 1}, m['incidents'])
    check('欄位大小寫都吃（Code / Action）', m['codes'].get('P10', {}).get('raise') == 1 and 'P07' not in m['codes'], m['codes'])
    check('沒日期資料夾的 ResultInfo 算在指定那天', m['images']['count'] == 1)
    check('IP 重啟 1 + 崩潰 1', m['ip']['restarts'] == 1 and m['ip']['fatal'] == 1, m['ip'])
    check('缺 Grab 報告 → 片數 None、不當成 0', m['panels']['count'] is None)
    check('缺來源 → missing_source 訊號（C1）', m['signals'].get('signal:missing_source') == 0.5)
    rc = [r['id'] for r in m['rootcause']]
    check('崩潰 → P10 / INC-fatal 進候選', 'INC-fatal' in rc and 'P10' in rc, rc)
    check('前一天（只有 P07、bad_json）可比較', m['compare']['days_with_data'] >= 1, m['compare'])
    md = D.render(m)
    check('Markdown 列缺少的來源', '缺少的來源' in md and 'panels' in md)
    p = subprocess.run([sys.executable, os.path.join(HERE, 'daily_digest.py'), '20261205', '--src', src],
                       capture_output=True, text=True)
    check('--src 沒給 --out → 存在 src 內', p.returncode == 0 and os.path.exists(os.path.join(src, 'daily_digest.md')), p.stderr[-200:])
    empty = os.path.join(tmp, 'empty')
    os.makedirs(empty)
    m = D.build(DAY, src=empty)
    check('完全沒資料 → 不出錯、沒有真因', not any(m['sources'].values()) and m['rootcause'] == [] and '沒有任何資料' in D.render(m))

    print('6. 小工具')
    check('pct 最近秩（同 tick_stats）', D.pct([1, 2, 3, 4, 5, 6, 7, 8, 9, 10], 0.95) == 9 and D.pct([], 0.5) is None)
    check('parse_time ISO / epoch 秒 / 毫秒',
          D.parse_time('2026-12-05T09:00:00.500').minute == 0 and D.parse_time(1764900000).year == 2025
          and D.parse_time(1764900000000) == D.parse_time(1764900000))
    check('parse_date 多種寫法', D.parse_date('2026-12-05') == DAY == D.parse_date('20261205'))
    check('cam_of', (D.cam_of('CCD07_000001'), D.cam_of('cam12 本片遺失'), D.cam_of('IP05'), D.cam_of('panel=1002')) == (7, 12, 5, None))


if __name__ == '__main__':
    if len(sys.argv) == 3 and sys.argv[1] == '--make-demo':
        make_demo(sys.argv[2])
        print(f'假機台資料夾：{sys.argv[2]}（今天 {DAY}，另有前 7 天）')
        sys.exit(0)
    sys.exit(main())
