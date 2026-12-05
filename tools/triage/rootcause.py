#!/usr/bin/env python3
"""
rootcause.py — CF-AOI 真因對照（規則比對，不靠大模型）。

對照表：同目錄 rootcause_map.json（症狀 / 證據 → 可能真因＋信心 → 檢查 → 處置 → 驗證；附程式位置與知識庫頁名）。

  rootcause.py --code P05                     查單一代碼（P/S/T 異常卡、A/B/C 問題清單、TRG-/FI-/INC- 條目）
  rootcause.py <daily_digest.json>            依每日摘要的訊號排序候選真因
  rootcause.py <grab_triage_*.json>           依健檢報告的 FAIL / WARN 項目排序
  rootcause.py <json> --json --top 5          輸出 JSON
  rootcause.py --check                        驗證對照表（格式、代碼齊全、程式位置存在）

訊號格式（daily_digest 的 "signals"）：{"code:P05": 3, "incident:frame_loss": 2, "signal:drop": 7,
"signal:regress:drop": 1, …}；健檢標題另以 triage 清單比對（每條 entry 的 match.triage 是正規式）。

排序分數 = 最高信心 ×（1 + log10(1 + 命中權重)）×（1 + 0.25 ×（命中的證據種類 − 1））；
條目編號就是命中的異常碼本身（例 P05 卡 → P05 條）再 ×2。只用 Python 標準函式庫。
"""
import argparse
import json
import math
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.abspath(os.path.join(HERE, '..', '..'))
MAP_PATH = os.path.join(HERE, 'rootcause_map.json')
LEVEL_W = {'FAIL': 3.0, 'WARN': 1.0, 'INFO': 0.3, 'OK': 0.0}

# 對照表必須涵蓋的代碼（--check 與測試用）
REQUIRED_IDS = (
    [f'A{i}' for i in range(1, 13)] + [f'B{i}' for i in range(1, 8)] + [f'C{i}' for i in range(1, 18)]
    + [f'P{i:02d}' for i in range(1, 12)] + [f'T{i:02d}' for i in range(1, 9)] + [f'S{i:02d}' for i in range(1, 9)]
    + [f'FI-{n}' for n in ('cam_missing', 'packet_loss', 'param_drift', 'uplink_down', 'switch_reset', 'ip_down',
                           'cam_ip_changed', 'dup_name', 'cam_busy', 'line_rate', 'grab_down', 'ip_offline_mode',
                           'ini_changed')])
REQUIRED_FIELDS = ('id', 'group', 'title', 'symptoms', 'match', 'causes', 'checks', 'actions', 'verify', 'code', 'kb')


def load_map(path=None):
    with open(path or MAP_PATH, encoding='utf-8') as f:
        return json.load(f)['entries']


def find(entries, code):
    """單一代碼：完全相同的 id 優先；其次「match.codes / incidents 含這個代碼」的條目（列為相關）。"""
    c = code.strip()
    exact = [e for e in entries if e['id'].lower() == c.lower()]
    related = [e for e in entries if e not in exact and (
        c.upper() in [x.upper() for x in e.get('match', {}).get('codes', [])]
        or c in e.get('match', {}).get('incidents', []))]
    return exact, related


# ── 訊號 ─────────────────────────────────────────────────────────────
def signals_from_triage(j):
    """健檢 json（cfaoi_triage.py 輸出）→ (signals, triage_titles)。titles = [(level, title)]。"""
    titles = [(i.get('level', ''), i.get('title', '')) for i in j.get('items', []) if i.get('level') in ('FAIL', 'WARN', 'INFO')]
    return {}, titles


def signals_from_digest(j):
    titles = [(t.get('level', ''), t.get('title', '')) for t in (j.get('triage') or {}).get('items', [])]
    return dict(j.get('signals') or {}), titles


def load_input(path):
    with open(path, encoding='utf-8') as f:
        j = json.load(f)
    if 'signals' in j:
        return ('digest',) + signals_from_digest(j)
    if 'items' in j:
        return ('triage',) + signals_from_triage(j)
    raise ValueError(f'{path}：看不出是 daily_digest 還是健檢報告（沒有 signals / items）')


def _hits(entry, signals, titles):
    """回傳 (命中清單 [(種類, 證據, 權重)])。"""
    m = entry.get('match') or {}
    out = []
    for c in m.get('codes', []):
        w = signals.get(f'code:{c}', 0)
        if w:
            out.append(('code', f'異常卡 {c} × {w:g}', float(w)))
    for k in m.get('incidents', []):
        w = signals.get(f'incident:{k}', 0)
        if w:
            out.append(('incident', f'行車紀錄 {k} × {w:g}', float(w)))
    for s in m.get('signals', []):
        w = signals.get(f'signal:{s}', 0)
        if w:
            out.append(('signal', f'指標 {s} = {w:g}', float(w)))
    for pat in m.get('triage', []):
        rx = re.compile(pat)
        for lvl, t in titles:
            if rx.search(t) and LEVEL_W.get(lvl, 0) > 0:
                out.append(('triage', f'健檢 {lvl}：{t}', LEVEL_W[lvl]))
    return out


def rank(signals, titles=(), entries=None, top=10):
    entries = entries if entries is not None else load_map()
    res = []
    for e in entries:
        hits = _hits(e, signals, titles)
        if not hits:
            continue
        w = sum(h[2] for h in hits)
        kinds = len({h[0] for h in hits})
        conf = max((c.get('confidence', 0) for c in e.get('causes', [])), default=0)
        score = conf * (1 + math.log10(1 + w)) * (1 + 0.25 * (kinds - 1))
        if signals.get(f'code:{e["id"]}'):
            score *= 2.0                 # 條目就是人員看到的那張卡 → 排前面（它的步驟最直接）
        res.append({'id': e['id'], 'group': e['group'], 'title': e['title'], 'score': round(score, 3),
                    'evidence': [h[1] for h in hits][:6],
                    'causes': sorted(e.get('causes', []), key=lambda c: -c.get('confidence', 0)),
                    'checks': e.get('checks', []), 'actions': e.get('actions', []), 'verify': e.get('verify', ''),
                    'code': e.get('code', []), 'kb': e.get('kb', []), 'status': e.get('status', '')})
    res.sort(key=lambda r: (-r['score'], r['id']))
    return res[:top] if top else res


# ── 輸出 ─────────────────────────────────────────────────────────────
def entry_md(e, head='###'):
    L = [f'{head} {e["id"]}　{e["title"]}' + (f'（{e["group"]}）' if e.get('group') else '')]
    if e.get('status'):
        L.append(f'- 狀態：{e["status"]}')
    if e.get('evidence'):
        L.append('- 證據：' + '；'.join(e['evidence']))
    if e.get('symptoms'):
        L.append('- 症狀：' + '；'.join(e['symptoms']))
    for c in sorted(e.get('causes', []), key=lambda c: -c.get('confidence', 0)):
        L.append(f'- 可能真因（信心 {c.get("confidence", 0):.0%}）：{c["cause"]}')
    if e.get('checks'):
        L.append('- 檢查：' + ' → '.join(e['checks']))
    if e.get('actions'):
        L.append('- 處置：' + ' → '.join(e['actions']))
    if e.get('verify'):
        L.append(f'- 驗證：{e["verify"]}')
    if e.get('code'):
        L.append('- 程式位置：' + '、'.join(f'`{c}`' for c in e['code']))
    if e.get('kb'):
        L.append('- 知識庫：' + '、'.join(f'[[{k}]]' for k in e['kb']))
    return '\n'.join(L)


def ranked_md(ranked):
    if not ranked:
        return '（沒有符合任何對照條目的證據）'
    return '\n\n'.join(entry_md(dict(r, title=f'{r["title"]}　分數 {r["score"]}'), head='###') for r in ranked)


# ── 驗證 ─────────────────────────────────────────────────────────────
def check_map(entries, repo=REPO):
    """回傳問題清單（空 = 通過）。"""
    probs = []
    ids = [e.get('id') for e in entries]
    dup = {i for i in ids if ids.count(i) > 1}
    if dup:
        probs.append(f'id 重複：{sorted(dup)}')
    for r in REQUIRED_IDS:
        if r not in ids:
            probs.append(f'缺代碼 {r}')
    lines_cache = {}
    for e in entries:
        for f in REQUIRED_FIELDS:
            if f not in e:
                probs.append(f'{e.get("id")} 缺欄位 {f}')
        for c in e.get('causes', []):
            if not (0 <= c.get('confidence', -1) <= 1) or not c.get('cause'):
                probs.append(f'{e.get("id")} 真因格式錯：{c}')
        if not e.get('code'):
            probs.append(f'{e.get("id")} 沒有程式位置')
        for ref in e.get('code', []):
            m = re.fullmatch(r'(.+?):(\d+)', ref)
            if not m:
                probs.append(f'{e["id"]} 程式位置須為 檔案:行號：{ref}')
                continue
            p = os.path.join(repo, m.group(1))
            if not os.path.isfile(p):
                probs.append(f'{e["id"]} 檔案不存在：{m.group(1)}')
                continue
            if p not in lines_cache:
                with open(p, 'rb') as fh:
                    lines_cache[p] = fh.read().count(b'\n') + 1
            if int(m.group(2)) > lines_cache[p]:
                probs.append(f'{e["id"]} 行號超出檔案：{ref}（{lines_cache[p]} 行）')
        if not e.get('kb'):
            probs.append(f'{e.get("id")} 沒有知識庫頁名')
        for pat in (e.get('match') or {}).get('triage', []):
            try:
                re.compile(pat)
            except re.error as ex:
                probs.append(f'{e["id"]} triage 正規式錯：{pat}（{ex}）')
    return probs


def main(argv=None):
    ap = argparse.ArgumentParser(description='CF-AOI 真因對照')
    ap.add_argument('input', nargs='?', help='daily_digest.json 或健檢 json')
    ap.add_argument('--code', help='查單一代碼，例 P05 / A8 / TRG-cap-pkt')
    ap.add_argument('--top', type=int, default=10)
    ap.add_argument('--json', action='store_true')
    ap.add_argument('--map', default=MAP_PATH)
    ap.add_argument('--check', action='store_true')
    a = ap.parse_args(argv)
    entries = load_map(a.map)
    if a.check:
        probs = check_map(entries)
        print(f'對照表 {len(entries)} 條；' + ('全部通過' if not probs else f'{len(probs)} 個問題'))
        for p in probs:
            print('  ✗ ' + p)
        return 1 if probs else 0
    if a.code:
        exact, related = find(entries, a.code)
        if a.json:
            print(json.dumps({'exact': exact, 'related': related}, ensure_ascii=False, indent=1))
        else:
            if not exact and not related:
                print(f'對照表沒有「{a.code}」')
                return 1
            for e in exact:
                print(entry_md(e, '##'))
            if related:
                print(f'\n## 相關條目（證據含 {a.code}）')
                for e in related:
                    print(f'- {e["id"]}　{e["title"]}')
        return 0 if exact or related else 1
    if not a.input:
        ap.error('請給 json 檔或 --code / --check')
    kind, signals, titles = load_input(a.input)
    ranked = rank(signals, titles, entries, a.top)
    if a.json:
        print(json.dumps({'input': a.input, 'kind': kind, 'candidates': ranked}, ensure_ascii=False, indent=1))
    else:
        print(f'# 候選真因（{kind}：{os.path.basename(a.input)}）\n')
        print(ranked_md(ranked))
    return 0


if __name__ == '__main__':
    sys.exit(main())
