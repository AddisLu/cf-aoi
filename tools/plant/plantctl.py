#!/usr/bin/env python3
"""plantctl — Switch / Grab / Camera 三層網路設定對帳工具。

一份宣告檔（plant.json）說「應該長怎樣」，這支工具去現場掃「實際長怎樣」，把不一致列出來。

  plantctl lint                      只檢查宣告檔本身（離線，不碰硬體）
  plantctl import-csv --host DownGrab --profile bench-module [--write]
                                     從「多模組一鍵取像」的 CSV 匯入相機與網口
  plantctl show   [--layer ...]      只看實際狀態
  plantctl check  [--layer ...]      宣告 vs 實際，列出差異（預設全部三層）
  plantctl plan   [--layer ...]      列出「要怎麼改才會一致」的指令，不執行

--layer 可以是 switch / grab / camera / all（預設 all）。
宣告檔預設找同目錄的 plant.json，可用 --file 指定。

全部只用標準庫（FAB 離線）。
"""
import argparse
import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import actual                      # noqa: E402
import csv_import                  # noqa: E402
import fixplan                     # noqa: E402
import wiring                      # noqa: E402
from model import Plant, PlantError, norm_mac   # noqa: E402

OK, DIFF, MISS, EXTRA = '一致', '不同', '缺少', '多出'


# ── 輸出 ──────────────────────────────────────────────────────────────────
def table(rows, headers):
    if not rows:
        return '  （無）'
    cols = list(zip(*([headers] + rows)))
    w = [max(_w(str(c)) for c in col) for col in cols]
    out = ['  ' + '  '.join(_pad(h, w[i]) for i, h in enumerate(headers)),
           '  ' + '  '.join('-' * w[i] for i in range(len(headers)))]
    for r in rows:
        out.append('  ' + '  '.join(_pad(str(c), w[i]) for i, c in enumerate(r)))
    return '\n'.join(out)


def _w(s):
    """中日韓字元佔兩格。"""
    return sum(2 if ord(ch) > 0x2E80 else 1 for ch in s)


def _pad(s, width):
    return s + ' ' * max(0, width - _w(s))


def section(title):
    print(f'\n=== {title} ===')


# ── 各層對帳 ──────────────────────────────────────────────────────────────
def check_grab(plant, only_host=None):
    rows, bad = [], 0
    for h in plant.hosts:
        name = h.get('name')
        if only_host and name != only_host:
            continue
        if h.get('role', 'grab') != 'grab':
            continue                     # Spark / Control 只在接線對帳（--layer wiring）用到
        ssh = h.get('ssh')
        local = name == _hostname()
        try:
            st = actual.host_state(ssh=None if local else ssh)
        except actual.ActualError as e:
            rows.append([name, '-', '!', str(e)[:60], ''])
            bad += 1
            continue
        if not local and not ssh:
            rows.append([name, '-', '略過', '不是本機也沒有 ssh 欄位', ''])
            continue

        for n in h.get('nics', []):
            iface = n.get('iface')
            want_addrs = sorted(n.get('addrs', []))
            want_mtu = n.get('mtu')
            a = st.get(iface)
            if a is None:
                rows.append([name, iface, MISS, '宣告有、機器上沒有這張網卡', ''])
                bad += 1
                continue
            # 空槽：調機站的相機埠沒插相機時沒有 carrier，NetworkManager 就不會啟用設定檔，
            # 位址自然是空的。這不是設定錯誤，整張網卡跳過比對，只報一行狀態。
            if n.get('use') == 'camera' and not a['carrier'] and not plant.cameras_on(name, iface):
                rows.append([name, iface, '空槽', '沒接相機（本 profile 未指派）',
                             f'設定檔備妥 {",".join(want_addrs) or "(無位址)"}'])
                continue

            got_addrs = sorted(a['addrs'])
            if got_addrs != want_addrs:
                rows.append([name, iface, DIFF, '宣告 ' + (','.join(want_addrs) or '(無)'),
                             '實際 ' + (','.join(got_addrs) or '(無)')])
                bad += 1
            if want_mtu and a['mtu'] != want_mtu:
                rows.append([name, iface, DIFF, f'MTU 宣告 {want_mtu}', f'實際 {a["mtu"]}'])
                bad += 1
            # 到這裡表示這張網卡不是空槽；沒 link 就真的是問題（profile 有相機掛在這裡）。
            if n.get('use') == 'camera' and not a['carrier']:
                rows.append([name, iface, '斷線', '這個 profile 有相機掛在這裡，但沒有 link', ''])
                bad += 1

        declared = {n.get('iface') for n in h.get('nics', [])}
        for iface, a in sorted(st.items()):
            if iface not in declared and a['addrs']:
                rows.append([name, iface, EXTRA, '機器上有位址但宣告檔沒寫',
                             ','.join(a['addrs'])])
    return rows, bad


def check_camera(plant, ssh=None):
    rows, bad = [], 0
    try:
        live = actual.camera_state(ssh=ssh)
    except actual.ActualError as e:
        return [['-', '!', str(e)[:80], '']], 1

    by_mac = {c['mac']: c for c in live if c['mac']}
    by_id = {c['id']: c for c in live if c['id']}
    seen = set()

    for cam in plant.cameras:
        cid = cam.get('id')
        mac = norm_mac(cam.get('mac', ''))
        want_ip = plant.camera_target_ip(cam)
        got = by_mac.get(mac) or by_id.get(cid)
        if got is None:
            rows.append([cid, MISS, '宣告有、現場掃不到', f'期望 {want_ip or "?"}'])
            bad += 1
            continue
        seen.add(got['mac'] or got['ip'])
        if got['id'] != cid:
            rows.append([cid, DIFF, f'名稱 實際是 {got["id"] or "(空)"}', f'MAC {got["mac"]}'])
            bad += 1
        if want_ip and got['ip'] != want_ip:
            rows.append([cid, DIFF, f'IP 宣告 {want_ip}', f'實際 {got["ip"]}'])
            bad += 1
        if mac and got['mac'] and got['mac'] != mac:
            rows.append([cid, DIFF, f'MAC 宣告 {mac}', f'實際 {got["mac"]}'])
            bad += 1

    for c in live:
        if (c['mac'] or c['ip']) not in seen:
            rows.append([c['id'] or '(無名)', EXTRA, f'現場有、宣告沒有', f'{c["ip"]} {c["mac"]}'])
    return rows, bad


def check_switch(plant):
    rows, bad = [], 0
    for sw in plant.switches:
        sid = sw.get('id')
        try:
            st = actual.switch_state(sw)
        except Exception as e:                      # noqa: BLE001 — 驅動會丟自己的例外
            rows.append([sid, '-', '!', str(e)[:70], ''])
            bad += 1
            continue
        ports = st['ports']
        for port, want in (sw.get('ports') or {}).items():
            a = ports.get(port)
            if a is None:
                rows.append([sid, port, MISS, '宣告有、交換器上沒這個埠', ''])
                bad += 1
                continue
            desc = want.get('desc')
            if desc and a.get('desc') != desc:
                rows.append([sid, port, DIFF, f'描述 宣告「{desc}」', f'實際「{a.get("desc") or "(空)"}」'])
                bad += 1
            if want.get('expect_up') and a.get('link') != 'UP':
                rows.append([sid, port, '斷線', f'期望 UP，實際 {a.get("link")}', ''])
                bad += 1
        rows.append([sid, f'({st["name"]})', OK, f'{sum(1 for p in ports.values() if p["link"] == "UP")} 個埠 UP',
                     f'MAC 表 {len(st["macs"])} 筆'])
    return rows, bad


# ── 指令 ──────────────────────────────────────────────────────────────────
def _hostname():
    import socket
    return socket.gethostname()


def cmd_lint(args, plant):
    if plant.problems:
        print(f'宣告檔有 {len(plant.problems)} 個問題：')
        print(table([[w, m] for w, m in plant.problems], ['位置', '問題']))
        return 1
    print(f'宣告檔沒問題。profile：{plant.profile}（可選：{", ".join(plant.profiles)}）')
    um = plant.unmanaged_switches
    print(f'  交換器 {len(plant.switches)} 台'
          + (f'（另有非管理型 {len(um)} 台：{"、".join(s["id"] for s in um)}，不讀 console）' if um else '')
          + f'、主機 {len(plant.hosts)} 台、'
          f'相機 {len(plant.cameras)} 台')
    return 0


def cmd_import(args, plant):
    try:
        cams, nics = csv_import.import_dir(args.dir)
    except csv_import.CsvError as e:
        print(f'匯入失敗：{e}')
        return 1
    print(f'從 CSV 讀到 {len(cams)} 台相機、{len(nics)} 個網口')
    print(table([[c['id'], c['kind'], c['mac'], c['ip'], c['link']['iface']] for c in cams],
                ['相機', '種類', 'MAC', 'IP', '網口']))
    if not args.write:
        print('\n（未寫入；要真的寫進宣告檔請加 --write）')
        return 0
    data = csv_import.merge_into(plant.data, args.host, args.profile, cams, nics)
    path = Path(args.file)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    print(f'\n已寫入 {path}（profile「{args.profile}」的相機整組換掉，其餘網卡保留）')
    return 0


def cmd_show(args, plant):
    rc = 0
    if args.layer == 'wiring':
        obs = _observe(args, plant)
        print(json.dumps(obs, ensure_ascii=False, indent=1))
        return 0
    if args.layer in ('all', 'grab'):
        section('Grab：實際網卡')
        for h in plant.hosts:
            if h.get('role', 'grab') != 'grab':
                continue
            ssh = None if h.get('name') == _hostname() else h.get('ssh')
            if h.get('name') != _hostname() and not ssh:
                continue
            try:
                st = actual.host_state(ssh=ssh)
            except actual.ActualError as e:
                print(f'  {h.get("name")}: {e}')
                rc = 1
                continue
            print(f'  [{h.get("name")}]')
            print(table([[i, ','.join(a['addrs']) or '-', a['mtu'], 'UP' if a['carrier'] else 'down']
                         for i, a in sorted(st.items()) if a['addrs'] or a['carrier']],
                        ['網卡', '位址', 'MTU', 'link']))
    if args.layer in ('all', 'camera'):
        section('Camera：現場掃到的')
        try:
            live = actual.camera_state()
            print(table([[c['id'] or '(無名)', c['model'], c['serial'], c['mac'], c['ip'], c['iface']]
                         for c in live], ['名稱', '型號', '序號', 'MAC', 'IP', '網卡']))
        except actual.ActualError as e:
            print(f'  {e}')
            rc = 1
    if args.layer in ('all', 'switch'):
        section('Switch：埠況')
        for sw in plant.switches:
            try:
                st = actual.switch_state(sw)
            except Exception as e:                  # noqa: BLE001
                print(f'  {sw.get("id")}: {e}')
                rc = 1
                continue
            print(f'  [{sw.get("id")} = {st["name"]}]')
            print(table([[p, v['link'], v['speed'], v['desc']]
                         for p, v in sorted(st['ports'].items()) if v['link'] != 'DOWN'],
                        ['埠', 'link', '速率', '描述']))
    return rc


def _observe(args, plant):
    """接線觀測：--obs 給檔就讀檔（離線重放 / 模擬），否則掃現場；--save-obs 存一份。"""
    if getattr(args, 'obs', None):
        obs = json.loads(Path(args.obs).read_text(encoding='utf-8'))
    else:
        obs = wiring.collect(plant, local_name=_hostname())
    if getattr(args, 'save_obs', None):
        Path(args.save_obs).write_text(json.dumps(obs, ensure_ascii=False, indent=1) + '\n', encoding='utf-8')
    return obs


def wiring_report(args, plant, obs=None):
    """check --layer wiring 的完整報告（含每個情境的修法摘要，給 Control 畫圖與兩個按鈕用）。"""
    obs = obs if obs is not None else _observe(args, plant)
    rep = wiring.analyze(plant, obs)
    plans = fixplan.annotate(rep, plant, obs)
    return rep, obs, plans


def cmd_check_wiring(args, plant):
    rep, _, _ = wiring_report(args, plant)
    if args.json:
        print(json.dumps(rep, ensure_ascii=False, indent=1))
    else:
        section('接線：宣告 vs 實際')
        print(wiring.summary_text(rep))
    return 1 if rep['findings'] or rep['hardware'] else 0


def cmd_check(args, plant):
    if args.layer == 'wiring':
        return cmd_check_wiring(args, plant)
    total = 0
    if plant.problems:
        section('宣告檔本身')
        print(table([[w, m] for w, m in plant.problems], ['位置', '問題']))
        total += len(plant.problems)
    if args.layer in ('all', 'grab'):
        section('Grab：宣告 vs 實際')
        rows, bad = check_grab(plant)
        print(table(rows, ['主機', '網卡', '狀態', '宣告', '實際']))
        total += bad
    if args.layer in ('all', 'camera'):
        section(f'Camera：宣告（profile {plant.profile}）vs 實際')
        rows, bad = check_camera(plant)
        print(table(rows, ['相機', '狀態', '說明', '補充']))
        total += bad
    if args.layer in ('all', 'switch'):
        section('Switch：宣告 vs 實際')
        rows, bad = check_switch(plant)
        print(table(rows, ['交換器', '埠', '狀態', '宣告', '實際']))
        total += bad
    print(f'\n共 {total} 處不一致。' if total else '\n三層都一致。')
    return 1 if total else 0


def cmd_plan_wiring(args, plant):
    rep, _, plans = wiring_report(args, plant)
    if args.json:
        print(json.dumps({'ok': rep['ok'], 'summary': rep['summary'], 'can_auto_fix': rep['can_auto_fix'],
                          'teach_steps': rep['teach_steps'], 'plans': plans}, ensure_ascii=False, indent=1))
    else:
        section('接線修法（A 把線改回 / B 軟體配合現況）')
        print(fixplan.plan_text(plans))
    return 0


def cmd_apply(args, plant):
    """執行 B 方案。預設 dry-run；--yes 才動；影響生產的步驟另要 --allow-production。"""
    import applier
    if args.fix == 'new_camera':
        import hwchange
        obs = _observe(args, plant)
        plans = hwchange.plans(plant, obs, only_cameras=True, ccd=args.ccd)
    else:
        _, _, plans = wiring_report(args, plant)
    only = list(args.finding or []) + ([args.ccd] if args.ccd else [])
    yes = args.yes and not args.dry_run
    if yes and getattr(args, 'obs', None):
        print('警告：--obs 是離線觀測檔，--yes 仍會對實機下指令；請確認觀測是剛掃的', file=sys.stderr)
    ex = applier.Executor(plant, _hostname())
    res = applier.apply_plans(plant, plans, ex, yes=yes, allow_production=args.allow_production,
                              only=only or None, log_path=args.log or applier.DEFAULT_LOG,
                              plant_path=args.file)
    if args.json:
        print(json.dumps(res, ensure_ascii=False, indent=1))
    else:
        section('套用 B 方案（軟體配合現況）' + ('' if yes else '— dry-run'))
        for i in res['items']:
            print(f'  [{i["status"]}] {i.get("summary", i["id"])}' + (f'  — {i["note"]}' if i.get('note') else ''))
            for s in i.get('steps', []):
                print(f'      - [{s["level"]}] {s["desc"]}：{s["status"]} {s.get("detail", "")}')
        print(f'\n{res["message"]}\n驗證：{res["verify"]["note"]}')
    return 0 if res['ok'] else 1


def cmd_detect(args, plant):
    """換硬體偵測：比對 MAC / 序號，列出換過的相機 / iPORT / 網卡 / 交換機與復原步驟。"""
    import applier
    import hwchange
    obs = _observe(args, plant)
    hws = hwchange.detect(plant, obs, include_missing=True)
    pl = hwchange.plans(plant, obs)
    changes = [{'ccd': h['id'] or h.get('new_mac', ''), 'kind': h['change'], 'old_serial': h.get('old_serial') or '',
                'new_serial': h.get('new_serial') or ''} for h in hws if h['kind'] in ('camera', 'iport')]
    learned = hwchange.learn(plant, obs) if args.learn else []
    written = False
    if learned and args.yes:
        new = applier.apply_plant_ops(plant.data, [{'type': 'plant_set_many', 'sets': learned}])
        applier.write_plant(args.file, new)
        written = True
    if args.json:
        print(json.dumps({'changes': changes, 'hardware': hws, 'plans': pl,
                          'learn': [{'path': p, 'value': v} for p, v in learned], 'learn_written': written},
                         ensure_ascii=False, indent=1))
    else:
        section('換硬體偵測')
        if not hws:
            print('  沒有換過的硬體（宣告檔沒填 MAC / 序號的偵測不到，可用 --learn 補）')
        print(fixplan.plan_text(pl) if pl else '')
        for h in hws:
            if h['change'] == 'missing':
                print(f'  {h["id"]} 不見了（現場找不到，也沒有新相機在它的位置）')
        if learned:
            print(f'\n可從現場補進宣告檔的基準 {len(learned)} 筆' + ('（已寫入）' if written else '（加 --yes 寫入）'))
            for path, v in learned:
                print(f'  {"/".join(str(list(x.values())[0]) if isinstance(x, dict) else str(x) for x in path)} = {v}')
    return 1 if hws else 0


def cmd_plan(args, plant):
    """列出要怎麼改才會一致 —— 只印指令，不執行。"""
    if getattr(args, 'fix', None) == 'wiring' or args.layer == 'wiring':
        return cmd_plan_wiring(args, plant)
    section('要讓實際符合宣告，需要做的事')
    n = 0
    rows, _ = check_grab(plant)
    for host, iface, state, want, got in rows:
        if state == DIFF and want.startswith('宣告 '):
            addrs = want[3:].strip()
            if addrs != '(無)':
                n += 1
                print(f'  # {host} {iface}')
                print(f'  nmcli con mod <設定檔> ipv4.addresses {addrs} && nmcli con up <設定檔>')
        elif state == DIFF and want.startswith('MTU'):
            n += 1
            print(f'  # {host} {iface}')
            print(f'  nmcli con mod <設定檔> 802-3-ethernet.mtu {want.split()[-1]}')
    rows, _ = check_camera(plant)
    for cid, state, info, extra in rows:
        if state == DIFF and info.startswith('IP 宣告'):
            n += 1
            print(f'  # 相機 {cid}')
            print(f'  python3 tools/cam_align/cam_align.py   # 或 grab/build/'
                  f'{"iport_provision" if cid.startswith("CCD") else "cam_provision"} set <序號> {cid}')
    for sw in plant.switches:
        for port, want in (sw.get('ports') or {}).items():
            if want.get('desc'):
                n += 1
                print(f'  # {sw["id"]} {port}')
                print(f'  interface {port} / description {want["desc"]}'
                      + (' / stp edged-port' if want.get('stp_edged') else ''))
    print(f'\n共 {n} 項。這支指令只印不做；套用請用各層原本的工具，或等 apply 實作完成。')
    return 0


def _obs_args(p):
    p.add_argument('--json', action='store_true', help='輸出 JSON（給 Control）')
    p.add_argument('--obs', help='接線觀測檔（不掃現場，離線重放 / 模擬）')
    p.add_argument('--save-obs', help='把這次掃到的接線觀測存檔')


def main(argv=None):
    ap = argparse.ArgumentParser(description='Switch / Grab / Camera 三層網路設定對帳')
    ap.add_argument('--file', default=str(HERE / 'plant.json'), help='宣告檔（預設 tools/plant/plant.json）')
    ap.add_argument('--profile', help='相機編址 profile（預設用檔裡的 profiles.active）')
    sub = ap.add_subparsers(dest='cmd', required=True)

    for name, fn, lay in (('lint', cmd_lint, False), ('show', cmd_show, True),
                          ('check', cmd_check, True), ('plan', cmd_plan, True)):
        p = sub.add_parser(name)
        if lay:
            p.add_argument('--layer', choices=['all', 'switch', 'grab', 'camera', 'wiring'], default='all',
                           help='all = switch+grab+camera；wiring（接線對帳）要明講')
            _obs_args(p)
        if name == 'plan':
            p.add_argument('--fix', choices=['wiring'], help='wiring = 接線情境的 A / B 修法')
        p.set_defaults(func=fn)

    p = sub.add_parser('apply', help='執行 B 方案（預設 dry-run）')
    p.add_argument('--fix', choices=['wiring', 'new_camera'], default='wiring')
    p.add_argument('--finding', action='append', help='只處理這個 finding id / 情境代碼（可重複）')
    p.add_argument('--ccd', help='只處理這台相機（例 CCD12）')
    p.add_argument('--yes', action='store_true', help='真的執行（沒加就是 dry-run）')
    p.add_argument('--dry-run', action='store_true', help='只列步驟（即使有 --yes）')
    p.add_argument('--allow-production', action='store_true', help='允許「影響生產」的步驟（停 / 重啟取像等）')
    p.add_argument('--log', default=None, help='紀錄檔（預設 ~/cfaoi_output/plant_apply_log.jsonl）')
    _obs_args(p)
    p.set_defaults(func=cmd_apply)

    p = sub.add_parser('detect-changes', help='換硬體偵測（相機 / iPORT / 網卡 / 交換機）')
    p.add_argument('--learn', action='store_true', help='把現場 MAC / 序號補進宣告檔空白欄位（要 --yes 才寫）')
    p.add_argument('--yes', action='store_true')
    _obs_args(p)
    p.set_defaults(func=cmd_detect)

    p = sub.add_parser('import-csv')
    p.add_argument('--host', required=True, help='這些相機接在哪台主機（例 DownGrab）')
    p.add_argument('--dir', help='CCD_IP設定紀錄 資料夾（預設桌面上的那個）')
    p.add_argument('--write', action='store_true', help='真的寫回宣告檔')
    p.set_defaults(func=cmd_import)

    args = ap.parse_args(argv)
    if getattr(args, 'profile', None) is None:
        args.profile = None
    try:
        plant = Plant.load(args.file, profile=args.profile)
    except PlantError as e:
        print(f'錯誤：{e}')
        return 2
    if args.cmd == 'import-csv' and not args.profile:
        args.profile = plant.profile
    return args.func(args, plant)


if __name__ == '__main__':
    sys.exit(main())
