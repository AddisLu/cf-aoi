#!/usr/bin/env python3
"""
daily_digest.py — CF-AOI 每日摘要（規則引擎，不靠大模型）。

  daily_digest.py 20261205                       讀機台資料夾 /srv/cfaoi（10_logs/<日期>/、40_defects/<日期>/）
  daily_digest.py 2026-12-05 --home /srv/cfaoi   同上（日期可寫 yyyyMMdd / yyyy-MM-dd / today / yesterday）
  daily_digest.py 20261205 --src <收集好的資料夾> 讀任意擺放的收集資料夾（遞迴找檔）
  daily_digest.py 20261205 --out <資料夾>         目標資料夾不可寫時改存這裡
  daily_digest.py 20261205 --print               另把 Markdown 印到 stdout

輸出 daily_digest.md + daily_digest.json：機台模式存 <home>/10_logs/<日期>/；--src 模式存 --out（沒給就存 <src>）；
不可寫 → --out → ~/cfaoi_logs/digest/<日期>/。

讀的來源（讀不到的項目略過，摘要裡列「缺少的來源」）：
  IP 行車紀錄   _diag/<yyyyMMdd>.jsonl、incident_<yyyyMMdd>_*.json（歸檔後為 10_logs/<d>/<節點>_diag.jsonl、
                <節點>_incident_<HHMMSS>_<ms>.json；格式見 ip/src/diag/flight_recorder.cpp、ip/CLAUDE.md 不變式 16）
  IP 結果       <...>/<yyyyMMdd>/<panelId>_<recipe>/*ResultInfo.json（DefectCnt / pass / total_time_ms / frame_loss / flood_skip）
  IP 狀態快照   ip_status_<yyyyMMdd>.jsonl（選用；GET_STATUS 每行一筆 → started_at、panel_report.cand_max）
  Grab 每片報告 grab_panels_<yyyyMMdd>.jsonl（panel_id、hash、開始 / 結束時間、cams[]：cam_id / sent / grabbed /
                stitch_dropped / send_failed / faulted / error）
  Control      logs/issues_<yyyyMMdd>.jsonl（{time, action, key, code, title, what, …}）、logs/cf_<yyyyMMdd>.log
                （時間\\tfrom=\\tms=\\treq=\\tresp=）、logs/control_<yyyyMMdd>.log（yyyy-MM-dd HH:mm:ss.fff [LEVEL] 訊息）
  健檢          grab_triage_*.json / *.triage.json（cfaoi_triage.py 輸出，取當日最新一份）

「和過去 7 天比」：過去每天優先讀該日已存的 daily_digest.json（metrics），沒有就現算。
最後依 rootcause_map.json 列最可能的真因與建議處置（rootcause.py）。只用 Python 標準函式庫。
"""
import argparse
import datetime as dt
import glob
import json
import os
import re
import statistics
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import rootcause  # noqa: E402

DEFAULT_HOME = os.environ.get('CFAOI_HOME', '/srv/cfaoi')
FLOOD_CAP = 10000
CAND_WARN = 10000                 # Control 配方 CandWarnCount 預設
TAKT_S = 30.0                     # 每片節拍
DATE_RE = re.compile(r'^20\d{6}$')
CAM_RE = re.compile(r'(?:CCD|IP|cam|camId\s*)0*(\d{1,3})(?!\d)', re.I)
INC_TS_RE = re.compile(r'(\d{6})_(\d{3})\.json$')


# ── 小工具 ───────────────────────────────────────────────────────────
def pct(vals, p):
    """最近秩分位數（與 flight_recorder tick_stats 同法：索引 = p × (n − 1) 取整）。"""
    v = sorted(x for x in vals if x is not None)
    if not v:
        return None
    return v[int(p * (len(v) - 1))]


def dist(vals):
    v = [x for x in vals if x is not None]
    if not v:
        return {'n': 0, 'p50': None, 'p95': None, 'max': None}
    return {'n': len(v), 'p50': pct(v, 0.50), 'p95': pct(v, 0.95), 'max': max(v)}


def gkey(d, *names, default=None):
    """不分大小寫取欄位（Control 的 jsonl 可能是 Code / code）。"""
    if not isinstance(d, dict):
        return default
    low = {k.lower(): v for k, v in d.items()}
    for n in names:
        if n in d:
            return d[n]
        if n.lower() in low:
            return low[n.lower()]
    return default


def num(x, default=0):
    try:
        return float(x) if x is not None and x != '' else default
    except (TypeError, ValueError):
        return default


def parse_time(x):
    """ISO 字串 / epoch 秒 / epoch 毫秒 → datetime（本地）。失敗 → None。"""
    if x is None or x == '':
        return None
    if isinstance(x, (int, float)):
        v = float(x)
        if v > 1e12:
            v /= 1000.0
        try:
            return dt.datetime.fromtimestamp(v)
        except (OverflowError, OSError, ValueError):
            return None
    s = str(x).strip()
    if re.fullmatch(r'\d+(\.\d+)?', s):
        return parse_time(float(s))
    s = s.replace('Z', '+00:00')
    for cand in (s, s.replace(' ', 'T', 1)):
        try:
            t = dt.datetime.fromisoformat(cand)
            return t.astimezone().replace(tzinfo=None) if t.tzinfo else t
        except ValueError:
            pass
    m = re.match(r'(\d{4}-\d{2}-\d{2})[ T](\d{2}:\d{2}:\d{2})', s)
    if m:
        return dt.datetime.fromisoformat(f'{m.group(1)}T{m.group(2)}')
    return None


def hhmmss(t):
    return t.strftime('%H:%M:%S') if isinstance(t, dt.datetime) else str(t or '')


def cam_of(s):
    m = CAM_RE.search(str(s or ''))
    return int(m.group(1)) if m else None


def read_jsonl(path):
    out = []
    try:
        with open(path, encoding='utf-8', errors='replace') as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    j = json.loads(line)
                except ValueError:
                    continue
                if isinstance(j, dict):
                    out.append(j)
    except OSError:
        pass
    return out


def read_json(path):
    try:
        with open(path, encoding='utf-8', errors='replace') as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


def parse_date(s):
    s = (s or 'today').strip().lower()
    today = dt.date.today()
    if s == 'today':
        return today
    if s == 'yesterday':
        return today - dt.timedelta(days=1)
    s = s.replace('-', '').replace('/', '')
    return dt.datetime.strptime(s, '%Y%m%d').date()


def ymd(d):
    return d.strftime('%Y%m%d')


# ── 找檔 ─────────────────────────────────────────────────────────────
KINDS = ('diag', 'incident', 'result', 'panels', 'issues', 'cf', 'control', 'triage', 'ip_status')


def classify(path):
    """檔案 → (種類, 檔名內日期或 None)。"""
    b = os.path.basename(path)
    parent = os.path.basename(os.path.dirname(path))
    m = re.fullmatch(r'(\d{8})\.jsonl', b)
    if m and parent == '_diag':
        return 'diag', m.group(1)
    if b.endswith('_diag.jsonl'):
        return 'diag', None
    m = re.fullmatch(r'incident_(\d{8})_\d{6}_?\d*\.json', b)
    if m:
        return 'incident', m.group(1)
    if re.fullmatch(r'.+_incident_\d{6}_?\d*\.json', b):
        return 'incident', None
    if b.endswith('ResultInfo.json'):
        return 'result', None
    for kind, rx in (('panels', r'(?:.*_)?grab_panels_(\d{8})\.jsonl'), ('issues', r'(?:.*_)?issues_(\d{8})\.jsonl'),
                     ('cf', r'(?:.*_)?cf_(\d{8})\.log'), ('control', r'(?:.*_)?control_(\d{8})\.log'),
                     ('ip_status', r'(?:.*_)?ip_status_(\d{8})\.jsonl')):
        m = re.fullmatch(rx, b)
        if m:
            return kind, m.group(1)
    if b.endswith('.json') and 'triage' in b and 'baseline' not in b:
        return 'triage', None
    return None, None


def path_date(path):
    """路徑中最後一個 yyyyMMdd 夾名（沒有 → None）。"""
    for part in reversed(os.path.normpath(path).split(os.sep)[:-1]):
        if DATE_RE.match(part):
            return part
    return None


def find_sources(day, home=None, src=None):
    """回傳 {種類: [路徑]}。home 模式只看 10_logs/<d>、40_defects/<d>；src 模式遞迴整個資料夾並依日期過濾。"""
    d = ymd(day)
    found = {k: [] for k in KINDS}
    if src:
        cands = []
        for r, dirs, fs in os.walk(src):
            dirs[:] = [x for x in dirs if not x.startswith('.')]
            cands += [os.path.join(r, f) for f in fs]
    else:
        cands = []
        for base in (os.path.join(home, '10_logs', d),):
            for r, dirs, fs in os.walk(base):
                cands += [os.path.join(r, f) for f in fs]
        cands += glob.glob(os.path.join(home, '40_defects', d, '*', '*ResultInfo.json'))
    for p in cands:
        kind, fdate = classify(p)
        if not kind:
            continue
        if kind == 'triage':
            j = read_json(p)
            if not isinstance(j, dict) or 'items' not in j:
                continue
            t = str(j.get('time', ''))[:10].replace('-', '')
            if t and t != d:
                continue
            if not t and (path_date(p) or d) != d:
                continue
        elif fdate:
            if fdate != d:
                continue
        else:
            pd = path_date(p)
            if pd and pd != d:
                continue
            if not pd and src and kind in ('diag', 'incident', 'result') and _TARGET.get('day') != day:
                continue
        found[kind].append(p)
    for k in found:
        found[k].sort()
    return found


_TARGET = {}          # src 模式裡沒有日期資訊的檔：只算在「要求的那一天」（build 設定）


# ── 解析 ─────────────────────────────────────────────────────────────
def new_cam():
    return {'drop': 0, 'send_failed': 0, 'faulted': 0, 'align_fail': 0, 'flood': 0, 'frame_loss': 0,
            'sent': 0, 'grabbed': 0, 'panels': 0, 'errors': []}


def analyze_day(day, home=None, src=None, cand_warn=CAND_WARN, takt=TAKT_S):
    """單日指標（不含跨日比較）。"""
    S = find_sources(day, home, src)
    cams = {}

    def C(cid):
        cid = int(cid)
        return cams.setdefault(cid, new_cam())

    # IP 行車紀錄 ---------------------------------------------------
    inc_count, inc_timeline, supp_extra = {}, [], {}
    sessions, recipe_loads, stats = [], [], []
    inc_lines_by_ts = {}
    run_supp = {}
    for p in S['diag']:
        for j in read_jsonl(p):
            t = j.get('type')
            if t == 'session':
                sessions.append({'ts': j.get('ts'), 'mode': j.get('mode'), 'recipe': j.get('recipe')})
            elif t == 'incident':
                k = j.get('kind', '?')
                supp_flush(run_supp, k, supp_extra)
                inc_count[k] = inc_count.get(k, 0) + 1
                inc_timeline.append({'ts': j.get('ts'), 'kind': k, 'detail': str(j.get('detail', ''))[:160],
                                     'panel_id': j.get('panel_id')})
                m = INC_TS_RE.search(str(j.get('file', '')))
                if m:
                    inc_lines_by_ts[m.group(1) + '_' + m.group(2)] = inc_timeline[-1]
            elif t == 'incident_suppressed':
                k = j.get('kind', '?')
                run_supp[k] = max(run_supp.get(k, 0), int(num(j.get('suppressed'))))
            elif t == 'recipe':
                recipe_loads.append({'ts': j.get('ts'), 'label': j.get('label')})
            elif t == 'stats':
                stats.append(j)
    for k in list(run_supp):
        supp_flush(run_supp, k, supp_extra)
    inc_cam = {}
    for p in S['incident']:
        j = read_json(p)
        if not isinstance(j, dict):
            continue
        m = INC_TS_RE.search(os.path.basename(p))
        key = (m.group(1) + '_' + m.group(2)) if m else None
        cf = j.get('current_frame') or {}
        cid = cf.get('cam_id') if isinstance(cf, dict) else None
        if key and key in inc_lines_by_ts:
            if cid is not None:
                inc_lines_by_ts[key]['cam'] = cid
            continue
        if not S['diag'] or key not in inc_lines_by_ts:      # 只有 incident 檔、沒有對應 jsonl 行 → 從檔案計數
            k = j.get('kind', '?')
            inc_count[k] = inc_count.get(k, 0) + 1
            inc_timeline.append({'ts': j.get('ts'), 'kind': k, 'detail': str(j.get('detail', ''))[:160],
                                 'panel_id': cf.get('panel_id') if isinstance(cf, dict) else None, 'cam': cid})
    for it in inc_timeline:
        cid = it.get('cam')
        if cid is None:
            cid = cam_of(it.get('detail')) if it['kind'] in ('cam_align_fail', 'frame_loss') else cam_of(it.get('panel_id'))
        if cid is None:
            continue
        if it['kind'] == 'cam_align_fail':
            C(cid)['align_fail'] += 1
        elif it['kind'] == 'defect_flood':
            inc_cam[cid] = inc_cam.get(cid, 0) + 1
    inc_timeline.sort(key=lambda x: str(x.get('ts') or ''))

    # IP 結果 -------------------------------------------------------
    img_times, images, ng, flood_imgs, flood_skip, incomplete = [], 0, 0, 0, 0, 0
    cand_vals = []
    for p in S['result']:
        j = read_json(p)
        if not isinstance(j, dict):
            continue
        images += 1
        cnt = int(num(j.get('DefectCnt')))
        cid = cam_of(j.get('panel_id')) or cam_of(os.path.basename(os.path.dirname(p)))
        if j.get('pass') is False:
            ng += 1
        if j.get('total_time_ms') is not None:
            img_times.append(num(j.get('total_time_ms'), None))
        fl = j.get('frame_loss') or {}
        if fl.get('panel_incomplete'):
            incomplete += 1
            if cid is not None:
                C(cid)['frame_loss'] += int(num(fl.get('lost_frames'), 1)) or 1
        if (j.get('flood_skip') or {}).get('skipped'):
            flood_skip += 1
        if cnt >= FLOOD_CAP or (j.get('flood_skip') or {}).get('skipped'):
            flood_imgs += 1
            if cid is not None:
                C(cid)['flood'] += 1
        cv = gkey(j, 'cand_max', 'pre_filter_total')
        if cv is not None:
            cand_vals.append(('ResultInfo', num(cv)))
    for cid, n in inc_cam.items():          # 沒有 ResultInfo 的爆量（例：只有行車紀錄）
        if C(cid)['flood'] < n:
            C(cid)['flood'] = n

    # IP 狀態快照（選用）---------------------------------------------
    started, cand_panel = [], {}
    for p in S['ip_status']:
        for j in read_jsonl(p):
            data = j.get('data') if isinstance(j.get('data'), dict) else j
            sa = data.get('started_at')
            if sa is not None and (not started or started[-1] != sa):
                started.append(sa)
            for cam_s, r in (data.get('panel_report') or {}).items():
                if isinstance(r, dict) and r.get('cand_max') is not None:
                    cand_panel[(cam_s, r.get('panel'))] = num(r.get('cand_max'))
    cand_vals += [('panel_report', v) for v in cand_panel.values()]

    # Grab 每片報告 ---------------------------------------------------
    panels, panel_times, slow = {}, [], 0
    for p in S['panels']:
        for j in read_jsonl(p):
            pid = str(gkey(j, 'panel_id', 'panel', default='') or gkey(j, 'hash', default=''))
            t0 = parse_time(gkey(j, 'start', 'started_at', 'start_time', 't_start', 'begin', 'started'))
            t1 = parse_time(gkey(j, 'end', 'ended_at', 'end_time', 't_end', 'finish', 'finished', 'ended'))
            dur = gkey(j, 'duration_s', 'elapsed_s')
            if dur is None and gkey(j, 'duration_ms', 'elapsed_ms') is not None:
                dur = num(gkey(j, 'duration_ms', 'elapsed_ms')) / 1000.0
            if dur is None and t0 and t1:
                dur = (t1 - t0).total_seconds()
            key = (pid, str(gkey(j, 'hash', default='')), str(t0))
            panels[key] = {'panel_id': pid, 'start': t0, 'dur': dur}
            if dur is not None:
                panel_times.append(float(dur))
                if dur > takt:
                    slow += 1
            for c in gkey(j, 'cams', default=[]) or []:
                cid = gkey(c, 'cam_id', 'cam', 'ccd')
                if cid is None:
                    continue
                r = C(cid)
                r['panels'] += 1
                r['sent'] += int(num(gkey(c, 'sent')))
                r['grabbed'] += int(num(gkey(c, 'grabbed')))
                r['drop'] += int(num(gkey(c, 'stitch_dropped')))
                r['send_failed'] += int(num(gkey(c, 'send_failed')))
                err = gkey(c, 'error', default='') or ''
                if gkey(c, 'faulted') or err:
                    r['faulted'] += 1
                    if err and len(r['errors']) < 3 and err not in r['errors']:
                        r['errors'].append(str(err)[:120])
                if gkey(c, 'cand_max') is not None:
                    cand_vals.append(('grab_panels', num(gkey(c, 'cand_max'))))
    for r in cams.values():
        r['drop'] += r['frame_loss']

    # Control：異常卡 ------------------------------------------------
    codes, timeline = {}, []
    for p in S['issues']:
        for j in read_jsonl(p):
            act = str(gkey(j, 'action', 'act', default='')).lower()
            code = str(gkey(j, 'code', default='') or '')
            key = str(gkey(j, 'key', default='') or code)
            if not code and key:
                code = key.split(':')[0]
            if not code:
                continue
            c = codes.setdefault(code, {'raise': 0, 'resolve': 0, 'keys': []})
            if act in ('raise', 'new', 'add', '發生'):      # Raise() 每呼叫一次 = 發生一次（is_new=false 是再次發生）
                c['raise'] += 1
            elif act in ('resolve', 'resolved', '解除'):
                c['resolve'] += 1
            if key not in c['keys']:
                c['keys'].append(key)
            if act in ('raise', 'resolve', 'new', 'resolved'):
                timeline.append({'time': str(gkey(j, 'time', 'ts', 'at', default='')), 'action': act, 'code': code,
                                 'key': key, 'title': str(gkey(j, 'title', default=''))[:80],
                                 'what': str(gkey(j, 'what', default=''))[:120]})
            if code == 'P04' and act == 'raise':
                cid = cam_of(key.split(':', 1)[-1]) if ':' in key else None
                if cid is not None and not any(it['kind'] == 'cam_align_fail' for it in inc_timeline):
                    C(cid)['align_fail'] += 1
            if code == 'P11' and act == 'raise':
                m = re.search(r'最多\s*(\d+)\s*顆', str(gkey(j, 'what', default='')))
                if m:
                    cand_vals.append(('P11', float(m.group(1))))
            if code == 'P03' and act == 'raise' and not S['panels']:
                cid = cam_of(key.split(':', 1)[-1]) if ':' in key else None
                if cid is not None:
                    C(cid)['faulted'] += 1
    timeline.sort(key=lambda x: x['time'])

    # Control：CF 命令 / 一般 log --------------------------------------
    cf_cmd, cf_err, cf_ms = {}, {}, []
    for p in S['cf']:
        try:
            lines = open(p, encoding='utf-8', errors='replace').read().splitlines()
        except OSError:
            continue
        for line in lines:
            f = dict(x.split('=', 1) for x in line.split('\t')[1:] if '=' in x)
            m = re.search(r'CF_[A-Z_]+', f.get('req', '') or line)
            name = m.group(0) if m else '（看不懂的命令）'
            cf_cmd[name] = cf_cmd.get(name, 0) + 1
            resp = f.get('resp', '')
            if re.search(r'ERR|NG\b|失敗', resp):
                cf_err[name] = cf_err.get(name, 0) + 1
            if f.get('ms'):
                cf_ms.append(num(f['ms'], None))
    clog = {'WARN': 0, 'ERROR': 0, 'top': {}}
    for p in S['control']:
        try:
            lines = open(p, encoding='utf-8', errors='replace').read().splitlines()
        except OSError:
            continue
        for line in lines:
            m = re.match(r'\S+ \S+ \[(INFO|WARN|ERROR)\] (.*)', line)
            if not m:
                continue
            lvl, msg = m.groups()
            if lvl in ('WARN', 'ERROR'):
                clog[lvl] += 1
                k = re.sub(r'\d+', '#', msg)[:80]
                clog['top'][k] = clog['top'].get(k, 0) + 1
            if not S['issues']:                       # 沒有 issues jsonl → 從 log 的「[異常 Pxx]」補
                mm = re.match(r'\[異常 ([PST]\d\d)\] (.*)', msg)
                if mm:
                    c = codes.setdefault(mm.group(1), {'raise': 0, 'resolve': 0, 'keys': []})
                    c['raise'] += 1
                    timeline.append({'time': line[:23], 'action': 'raise', 'code': mm.group(1), 'key': mm.group(1),
                                     'title': mm.group(2)[:80], 'what': ''})
    clog['top'] = sorted(clog['top'].items(), key=lambda kv: -kv[1])[:5]

    # 健檢 -----------------------------------------------------------
    tri = None
    for p in S['triage']:
        j = read_json(p)
        if isinstance(j, dict) and (tri is None or str(j.get('time', '')) >= str(tri['time'])):
            tri = {'file': p, 'time': j.get('time', ''), 'machine': j.get('machine', ''),
                   'items': [{'level': i.get('level'), 'area': i.get('area'), 'title': i.get('title')}
                             for i in j.get('items', []) if i.get('level') in ('FAIL', 'WARN')]}

    # IP 重啟 --------------------------------------------------------
    fatal = sum(inc_count.get(k, 0) for k in ('cuda_fatal', 'uncaught_exception'))
    p10 = codes.get('P10', {}).get('raise', 0)
    restarts = max(len(sessions) - 1 if sessions else 0, len(started) - 1 if started else 0, p10)

    cand = dist([v for _, v in cand_vals])
    cand['sources'] = sorted({s for s, _ in cand_vals})
    cand['over_warn'] = sum(1 for _, v in cand_vals if v >= cand_warn)
    cand['warn'] = cand_warn

    n_panels = len(panels) or None
    m = {
        'date': ymd(day),
        'sources': {k: len(v) for k, v in S.items()},
        'source_files': {k: v[:20] for k, v in S.items()},
        'panels': {'count': len(panels) if S['panels'] else None, 'time_s': dist(panel_times), 'over_takt': slow, 'takt_s': takt},
        'images': {'count': images, 'ng': ng, 'flood': flood_imgs, 'flood_skip': flood_skip, 'incomplete': incomplete,
                   'time_ms': dist(img_times)},
        'cams': {str(k): v for k, v in sorted(cams.items())},
        'codes': codes, 'code_timeline': timeline[:200],
        'incidents': inc_count, 'incidents_suppressed': supp_extra, 'incident_timeline': inc_timeline[:200],
        'ip': {'sessions': len(sessions), 'session_times': [s['ts'] for s in sessions][:50], 'started_at_changes': max(len(started) - 1, 0),
               'p10': p10, 'fatal': fatal, 'restarts': restarts, 'recipe_loads': len(recipe_loads),
               'stats': {'windows': len(stats), 'gpu_ms_p95_max': max((num(s.get('gpu_ms_p95'), 0) for s in stats), default=None),
                         'fps_min': min((num(s.get('fps'), 0) for s in stats), default=None),
                         'queue_peak_max': max((num(s.get('queue_peak'), 0) for s in stats), default=None)}},
        'cand_max': cand,
        'cf': {'commands': cf_cmd, 'errors': cf_err, 'ms': dist(cf_ms)},
        'control_log': clog,
        'triage': tri,
    }
    m['metrics'] = scalar_metrics(m, n_panels)
    return m


def supp_flush(run_supp, kind, extra):
    """節流期間被抑制的筆數（incident_suppressed 行的累計值）→ 遇到下一筆完整 incident 時結算。"""
    n = run_supp.pop(kind, 0)
    if n:
        extra[kind] = extra.get(kind, 0) + n
    return n


def scalar_metrics(m, n_panels):
    """跨日比較用的純量（None = 當天沒有這項資料）。計數類若有片數 → 換算每片。"""
    cams = m['cams'].values()
    has_grab = m['sources']['panels'] > 0
    has_res = m['sources']['result'] > 0
    has_diag = m['sources']['diag'] + m['sources']['incident'] > 0
    has_issue = m['sources']['issues'] + m['sources']['control'] > 0
    per = (lambda x: round(x / n_panels, 3)) if n_panels else (lambda x: x)
    img = m['images']
    return {
        'panel_p95_s': m['panels']['time_s']['p95'],
        'image_p95_ms': img['time_ms']['p95'],
        'ng_rate': round(img['ng'] / img['count'], 4) if img['count'] else None,
        'drop': per(sum(c['drop'] for c in cams)) if (has_grab or has_res) else None,
        'send_failed': per(sum(c['send_failed'] for c in cams)) if has_grab else None,
        'faulted': per(sum(c['faulted'] for c in cams)) if has_grab else None,
        'align_fail': per(sum(c['align_fail'] for c in cams)) if (has_diag or has_issue) else None,
        'flood': per(sum(c['flood'] for c in cams)) if (has_res or has_diag) else None,
        'issues': per(sum(c['raise'] for c in m['codes'].values())) if has_issue else None,
        'incidents': per(sum(m['incidents'].values())) if has_diag else None,
        'ip_restarts': m['ip']['restarts'] if (has_diag or has_issue or m['sources']['ip_status']) else None,
        'cand_p95': m['cand_max']['p95'],
        'result_err': m['cf']['errors'].get('CF_GET_RESULT', 0) if m['sources']['cf'] else None,
    }


METRIC_NAME = {'panel_p95_s': '每片時間 p95（秒）', 'image_p95_ms': '每張處理時間 p95（ms）', 'ng_rate': 'NG 比例',
               'drop': '掉張', 'send_failed': '送圖失敗', 'faulted': '取像中斷', 'align_fail': '對位失敗',
               'flood': '爆量', 'issues': '異常卡次數', 'incidents': '行車紀錄事件', 'ip_restarts': 'IP 重啟',
               'cand_p95': 'cand_max p95', 'result_err': 'CF_GET_RESULT 失敗'}
# 每項的最小絕對差（避免 0→1 這種雜訊被當成變差）
# 計數類有片數時已換算成「每片」→ 0.1 = 每 10 片多 1 次
MIN_ABS = {'panel_p95_s': 2.0, 'image_p95_ms': 10.0, 'ng_rate': 0.05, 'drop': 0.1, 'send_failed': 0.1, 'faulted': 0.1,
           'align_fail': 0.1, 'flood': 0.1, 'issues': 0.3, 'incidents': 0.3, 'ip_restarts': 1, 'cand_p95': 1000,
           'result_err': 1}


def compare(today, past):
    """today / past[i] = metrics dict。回傳 (變差清單, 比較用的天數)。規則：today > 基準 × 1.5 且差 ≥ MIN_ABS。"""
    worse = []
    used = sum(1 for p in past if p and any(v is not None for v in p.values()))
    for k, v in today.items():
        if v is None:
            continue
        hist = [p.get(k) for p in past if p and p.get(k) is not None]
        if not hist:
            continue
        base = statistics.median(hist)
        if v > base * 1.5 and v - base >= MIN_ABS.get(k, 0):
            worse.append({'metric': k, 'name': METRIC_NAME.get(k, k), 'today': v, 'baseline': base,
                          'days': len(hist), 'ratio': round(v / base, 2) if base else None})
    worse.sort(key=lambda w: -(w['ratio'] or 99))
    return worse, used


def past_metrics(day, home, src, n=7, **kw):
    out = []
    for i in range(1, n + 1):
        d = day - dt.timedelta(days=i)
        cached = None
        for base in ([os.path.join(home, '10_logs', ymd(d))] if home else []) + ([src] if src else []):
            for name in ('daily_digest.json', f'daily_digest_{ymd(d)}.json'):
                j = read_json(os.path.join(base, name))
                if isinstance(j, dict) and j.get('date') == ymd(d) and isinstance(j.get('metrics'), dict):
                    cached = j['metrics']
                    break
            if cached:
                break
        if cached is None:
            r = analyze_day(d, home, src, **kw)
            cached = r['metrics'] if any(r['sources'].values()) else None
        out.append(cached)
    return out


# ── 訊號（給 rootcause）──────────────────────────────────────────────
def build_signals(m, worse, slow_image_ms=500.0):
    s = {}

    def add(k, v):
        if v:
            s[k] = s.get(k, 0) + v
    for code, c in m['codes'].items():
        add(f'code:{code}', c['raise'])
    for k, v in m['incidents'].items():
        add(f'incident:{k}', v)
    cams = m['cams'].values()
    for k in ('drop', 'send_failed', 'faulted', 'align_fail', 'flood'):
        add(f'signal:{k}', sum(c[k] for c in cams))
    add('signal:flood_skip', m['images']['flood_skip'])
    add('signal:incomplete', m['images']['incomplete'])
    add('signal:ip_restart', m['ip']['restarts'])
    add('signal:ip_fatal', m['ip']['fatal'])
    add('signal:cand_high', m['cand_max']['over_warn'])
    add('signal:slow_panel', m['panels']['over_takt'])
    p95 = m['images']['time_ms']['p95']
    if p95 is not None and p95 > slow_image_ms:
        add('signal:slow_image', 1)
    add('signal:result_err', m['cf']['errors'].get('CF_GET_RESULT', 0))
    add('signal:recipe_reject', m['cf']['errors'].get('CF_LOAD_RECIPE', 0))
    for w in worse:
        add(f'signal:regress:{w["metric"]}', 1)
        if w['metric'] == 'image_p95_ms':
            add('signal:slow_image', 1)
    missing = [k for k in ('issues', 'panels') if not m['sources'][k]]
    if missing and any(m['sources'].values()):
        add('signal:missing_source', 0.5)
    return s


def build(day, home=None, src=None, days_back=7, cand_warn=CAND_WARN, takt=TAKT_S, top=8):
    _TARGET['day'] = day
    m = analyze_day(day, home, src, cand_warn=cand_warn, takt=takt)
    past = past_metrics(day, home, src, days_back, cand_warn=cand_warn, takt=takt)
    _TARGET['day'] = day
    worse, used = compare(m['metrics'], past)
    m['compare'] = {'days_back': days_back, 'days_with_data': used, 'worse': worse}
    m['signals'] = build_signals(m, worse)
    titles = [(i['level'], i['title']) for i in (m['triage'] or {}).get('items', [])]
    m['rootcause'] = rootcause.rank(m['signals'], titles, top=top)
    m['generated_at'] = dt.datetime.now().isoformat(timespec='seconds')
    m['input'] = {'home': home, 'src': src}
    return m


# ── Markdown ─────────────────────────────────────────────────────────
def f(v, nd=1):
    if v is None:
        return '—'
    if isinstance(v, float):
        return f'{v:.{nd}f}' if v != int(v) or nd == 0 else f'{int(v)}'
    return str(v)


def render(m):
    d = m['date']
    L = [f'# CF-AOI 每日摘要 {d[:4]}-{d[4:6]}-{d[6:]}', '',
         f'產生時間 {m["generated_at"]}；來源：' + '、'.join(f'{k} {v}' for k, v in m['sources'].items() if v)
         + ('' if any(m['sources'].values()) else '（這天沒有任何資料）'), '']
    miss = [k for k, v in m['sources'].items() if not v]
    if miss:
        L += [f'缺少的來源（略過）：{"、".join(miss)}', '']

    # 結論
    L += ['## 一眼看完', '']
    pn = m['panels']
    img = m['images']
    L.append(f'- 片數：{f(pn["count"]) if pn["count"] is not None else "—（沒有 Grab 每片報告）"}；'
             f'影像 {img["count"]} 張、NG {img["ng"]}、爆量 {img["flood"]}、爆點停算 {img["flood_skip"]}、缺張不完整 {img["incomplete"]}')
    ts = pn['time_s']
    L.append(f'- 每片處理時間（Grab 開始→結束）：p50 {f(ts["p50"])} s、p95 {f(ts["p95"])} s、max {f(ts["max"])} s'
             f'（{ts["n"]} 片；超過節拍 {f(pn["takt_s"], 0)} s：{pn["over_takt"]} 片）')
    tm = img['time_ms']
    L.append(f'- 每張處理時間（ResultInfo total_time_ms）：p50 {f(tm["p50"])} ms、p95 {f(tm["p95"])} ms、max {f(tm["max"])} ms')
    ip = m['ip']
    L.append(f'- IP 重啟：{ip["restarts"]} 次（行車紀錄啟動 {ip["sessions"]} 次、started_at 變化 {ip["started_at_changes"]}、'
             f'P10 卡 {ip["p10"]}、崩潰 incident {ip["fatal"]}）')
    nraise = sum(c['raise'] for c in m['codes'].values())
    L.append(f'- 異常卡：{nraise} 次；行車紀錄事件：{sum(m["incidents"].values())} 筆')
    w = m['compare']['worse']
    L.append('- 和過去 7 天比：' + ('、'.join(f'{x["name"]} 變差' for x in w[:4]) if w else
                                 ('沒有明顯變差' if m['compare']['days_with_data'] else '過去 7 天沒有資料，無法比較')))
    if m['rootcause']:
        r = m['rootcause'][0]
        L.append(f'- 最可能的真因：**{r["id"]} {r["title"]}**（{r["causes"][0]["cause"] if r["causes"] else ""}）')
    L.append('')

    # 相機
    L += ['## 相機（前 10 名）', '']
    rows = []
    for cid, c in m['cams'].items():
        tot = c['drop'] + c['send_failed'] + c['faulted'] + c['align_fail'] + c['flood']
        if tot:
            rows.append((tot, int(cid), c))
    rows.sort(key=lambda r: (-r[0], r[1]))
    if rows:
        L += ['| 相機 | 掉張 | 送圖失敗 | 取像中斷 | 對位失敗 | 爆量 | 合計 | 備註 |', '|---|---|---|---|---|---|---|---|']
        for tot, cid, c in rows[:10]:
            L.append(f'| CCD{cid:02d} | {c["drop"]} | {c["send_failed"]} | {c["faulted"]} | {c["align_fail"]} | {c["flood"]} | {tot} | '
                     + '；'.join(c['errors'])[:80] + ' |')
    else:
        L.append('沒有相機異常紀錄。' if m['cams'] else '沒有每台資料。')
    L.append('')

    # 異常碼
    L += ['## 異常碼（P / S / T）', '']
    if m['codes']:
        L += ['| 代碼 | 發生 | 解除 | 鍵 |', '|---|---|---|---|']
        for code in sorted(m['codes']):
            c = m['codes'][code]
            L.append(f'| {code} | {c["raise"]} | {c["resolve"]} | {"、".join(c["keys"][:6])}{" …" if len(c["keys"]) > 6 else ""} |')
        L += ['', '時間線（前 40 筆）：', '']
        for t in m['code_timeline'][:40]:
            tt = t['time'][11:19] if len(t['time']) >= 19 else t['time']
            L.append(f'- {tt} {t["action"]} {t["key"]} {t["title"]}')
    else:
        L.append('沒有異常卡紀錄。')
    L.append('')

    # 行車紀錄
    L += ['## IP 行車紀錄', '']
    if m['incidents']:
        L.append('- ' + '、'.join(f'{k} × {v}' for k, v in sorted(m['incidents'].items(), key=lambda kv: -kv[1]))
                 + (f'（另被節流約 {sum(m["incidents_suppressed"].values())} 筆）' if m['incidents_suppressed'] else ''))
        for it in m['incident_timeline'][:20]:
            t = str(it.get('ts') or '')
            L.append(f'  - {t[11:19] if len(t) >= 19 else t} {it["kind"]}：{it["detail"][:100]}')
    else:
        L.append('- 沒有 incident。')
    st = ip['stats']
    if st['windows']:
        L.append(f'- 效能統計 {st["windows"]} 窗：gpu_ms p95 最高 {f(st["gpu_ms_p95_max"])}、fps 最低 {f(st["fps_min"])}、'
                 f'佇列峰值 {f(st["queue_peak_max"], 0)}')
    L.append('')

    # cand_max
    cm = m['cand_max']
    L += ['## cand_max 分布（P11 門檻校準用）', '']
    if cm['n']:
        L.append(f'- {cm["n"]} 筆（來源 {"、".join(cm["sources"])}）：p50 {f(cm["p50"], 0)}、p95 {f(cm["p95"], 0)}、max {f(cm["max"], 0)}；'
                 f'≥ 提醒門檻 {cm["warn"]} 的有 {cm["over_warn"]} 筆')
        L.append('- 校準：用正常片「每片 cand_max」序列取 p95 以上當 CandWarnCount（不要用每張候選數）。')
    else:
        L.append('- 沒有資料（IP 只在 GET_STATUS panel_report 回報；需要 ip_status_<日期>.jsonl 快照或 P11 紀錄）。')
    L.append('')

    # Control
    if m['cf']['commands'] or m['control_log']['WARN'] or m['control_log']['ERROR']:
        L += ['## Control', '']
        if m['cf']['commands']:
            L.append('- 上位機命令：' + '、'.join(f'{k} {v}' + (f'（失敗 {m["cf"]["errors"][k]}）' if k in m['cf']['errors'] else '')
                                             for k, v in sorted(m['cf']['commands'].items())))
            if m['cf']['ms']['n']:
                L.append(f'- 回覆耗時：p95 {f(m["cf"]["ms"]["p95"])} ms、max {f(m["cf"]["ms"]["max"])} ms')
        cl = m['control_log']
        if cl['WARN'] or cl['ERROR']:
            L.append(f'- control log：WARN {cl["WARN"]}、ERROR {cl["ERROR"]}；最多的：' + '；'.join(f'{k}（{v}）' for k, v in cl['top']))
        L.append('')

    # 健檢
    if m['triage']:
        t = m['triage']
        L += [f'## 健檢（{t["time"]}）', '']
        L += [f'- {i["level"]} [{i["area"]}] {i["title"]}' for i in t['items']] or ['- 全部正常']
        L.append('')

    # 比較
    L += ['## 今天和過去 7 天比', '']
    if w:
        L += ['| 指標 | 今天 | 過去中位數 | 倍數 | 比較天數 |', '|---|---|---|---|---|']
        for x in w:
            L.append(f'| {x["name"]} | {f(x["today"], 2)} | {f(x["baseline"], 2)} | '
                     f'{f(x["ratio"], 2) if x["ratio"] else "新出現"} | {x["days"]} |')
        L.append('')
        L.append('（計數類有片數時換算成每片；規則：今天 > 過去中位數 × 1.5 且差距超過最小門檻）')
    else:
        L.append('沒有明顯變差。' if m['compare']['days_with_data'] else '過去 7 天沒有資料，無法比較。')
    L.append('')

    # 真因
    L += ['## 最可能的真因與建議處置', '']
    L.append(rootcause.ranked_md(m['rootcause'][:5]))
    L.append('')
    return '\n'.join(L)


# ── 存檔 ─────────────────────────────────────────────────────────────
def _writable(d):
    try:
        os.makedirs(d, exist_ok=True)
        probe = os.path.join(d, '.digest_write_test')
        with open(probe, 'w') as fh:
            fh.write('x')
        os.remove(probe)
        return True
    except OSError:
        return False


def save(m, md, primary, fallback):
    for d in [x for x in (primary, fallback, os.path.expanduser(f'~/cfaoi_logs/digest/{m["date"]}')) if x]:
        if _writable(d):
            mp, jp = os.path.join(d, 'daily_digest.md'), os.path.join(d, 'daily_digest.json')
            with open(mp, 'w', encoding='utf-8') as fh:
                fh.write(md + '\n')
            with open(jp, 'w', encoding='utf-8') as fh:
                json.dump(m, fh, ensure_ascii=False, indent=1, default=str)
            return mp, jp
    raise OSError('沒有可寫的輸出位置')


def main(argv=None):
    ap = argparse.ArgumentParser(description='CF-AOI 每日摘要（規則引擎）')
    ap.add_argument('date', nargs='?', default='yesterday', help='yyyyMMdd / yyyy-MM-dd / today / yesterday（預設 yesterday）')
    ap.add_argument('--home', default=None, help=f'機台資料夾（預設 {DEFAULT_HOME}）')
    ap.add_argument('--src', default=None, help='收集好的資料夾（遞迴找檔）')
    ap.add_argument('--out', default=None, help='目標不可寫時改存這裡（--src 模式的預設輸出）')
    ap.add_argument('--days-back', type=int, default=7)
    ap.add_argument('--cand-warn', type=int, default=CAND_WARN)
    ap.add_argument('--takt', type=float, default=TAKT_S)
    ap.add_argument('--print', action='store_true', help='Markdown 也印到 stdout')
    ap.add_argument('--no-write', action='store_true')
    a = ap.parse_args(argv)
    day = parse_date(a.date)
    home = None if a.src else (a.home or DEFAULT_HOME)
    if home and not os.path.isdir(home):
        print(f'找不到機台資料夾 {home}（用 --src 指定收集好的資料夾）', file=sys.stderr)
        return 2
    if a.src and not os.path.isdir(a.src):
        print(f'找不到 {a.src}', file=sys.stderr)
        return 2
    m = build(day, home, a.src, a.days_back, a.cand_warn, a.takt)
    md = render(m)
    if not a.no_write:
        primary = os.path.join(home, '10_logs', ymd(day)) if home else (a.out or a.src)
        mp, jp = save(m, md, primary, a.out)
        print(f'（摘要：{mp}；JSON：{jp}）', file=sys.stderr)
    if a.print or a.no_write:
        print(md)
    return 0


if __name__ == '__main__':
    sys.exit(main())
