#!/usr/bin/env python3
"""產生 CF-AOI Control 操作手冊（單一 HTML，離線可看：截圖 base64 內嵌、SVG 內嵌、不連外網）。

用法：python3 docs/manual/build_manual.py <截圖資料夾> [輸出檔]
  截圖資料夾 = Control `--snapshot <資料夾>` 產生的 PNG（dash_issues、setup_*、autotune_overview、settings_status）
  輸出預設 docs/manual/CF-AOI_Manual.html；Control 建置時複製到程式目錄 docs/CF-AOI_Manual.html（左側選單「操作手冊」開啟）

內容來源（同一份內容也給 Claude Design 畫布用，見 build_canvas.py）：
  manual_template.html   章節與文字（{{SVG:x}} {{SHOT:x}} {{CODES}} {{CHANGES}} {{VERSION}} 佔位）
                         {{NAV}} 導覽頁、{{CHAPTERS}} 目錄卡（都由 data-ch 自動產生，新增章節自動帶入）
                         {{PHOTO:名稱|說明}} 現場照片框：截圖資料夾有 <名稱>.png 就嵌入，沒有顯示待補框
                         所有 href="#id" 在 build 時檢查，指到不存在的頁就失敗（不輸出）
  parts/svg/*.svg        流程圖 / 示意圖（顏色用 svg.css 的 s-* class → 跟著淺色 / 深色 token）
  parts/callouts.json    截圖 ①–⑧ 標註框（比例座標）與操作步驟
  parts/manual.css       外框、token、元件；parts/content.css 本手冊專用元件；parts/deck.css 16:9 全螢幕頁面與 A4 橫式列印
  parts/deck.js          等比縮放、翻頁（← → PageUp PageDown）、頁碼；?only=N 只顯示第 N 頁（截圖用）
  parts/toolbar.html + parts/manual.js   搜尋、代碼查詢、返回、頂端、深色、列印
  parts/svg/gen_svg_ops.py             圖解頁 SVG（三段網路、小助手、網路健檢、接線、備援、既有頁改圖）
  parts/svg/gen_svg_hw.py              「認識機器背面」：依原廠官方文件重畫的背板線稿（來源頁碼見檔頭）
  parts/three_pages.js + vendor/three-0.158.0.min.js   3D 互動頁（機台 3D、接線 3D）；three.js r158 內嵌，
                                       授權 vendor/LICENSE-three.js.txt（MIT）；WebGL 不能用時顯示 SVG 平面圖
  parts/svg/gen_svg_health.py          機台狀況燈列、細項頁、監控資料流、防抖、光模組、更新流程（2026-12-08）
  parts/book.css                       兩本共用的補充樣式：對象標籤、跨書連結、檢查表（2026-12-08）

兩本手冊（2026-12-08 拆書）：本檔產生《操作手冊》（操作員日常）；build_maintenance.py 用同一套函式、樣式、SVG、
devices.py 產生《維修保養手冊》（maintenance_template.html，系統面、維修工程師）。
  跨書連結：模板寫 href="@mt#頁id" 或 {{XREF:mt:頁id}}（自動寫成「《維修保養手冊》第 N 章「章名」」），
            build 時檢查另一本模板裡真的有這頁，沒有就失敗（不輸出）。
  每章第一頁 data-aud="操作員 / 維修工程師"（章節首頁顯示對象）、data-lead="一句話"（章節首頁副標）。
  封面版本：{{SWVER}}（適用軟體版號）、{{EDITDATE}}（編修日期）。
  截圖資料夾找不到 <名稱>.png 時會用 <名稱>.jpg（docs/manual/shots/ 放從前一版手冊取回的截圖，已 gitignore）。
"""
import base64
import datetime
import html
import io
import json
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
PARTS = os.path.join(HERE, "parts")
sys.path.insert(0, PARTS)   # parts/devices.py（設備頁資料）
THREE_FILE = "three-0.158.0.min.js"   # cdnjs 官方 three.js 0.158.0（來源與 SRI 見 vendor/LICENSE-three.js.txt）
CAM_LAYOUT = os.path.join(HERE, "..", "..", "shared", "camera_layout.json")   # tools/cam_names/gen_layout.py 產生


def cam_layout():
    with open(CAM_LAYOUT, encoding="utf-8") as f:
        return json.load(f)["cameras"]


def cam_table_html():
    """{{CAMTABLE}}：上排 37 台名稱對照表（左半 #1–19、右半 #20–37 兩欄並排）。"""
    cams = cam_layout()

    def tbl(rows):
        out = ['<table class="tbl xdense cam-tbl"><thead><tr><th>位置</th><th>相機名稱</th><th>CCD</th><th>接在</th><th>序號</th></tr></thead><tbody>']
        for c in rows:
            site = c.get("site")
            ser = site["serial"] if site else c["serial_xlsx"]
            note = "" if not c.get("serial_mismatch") else '<span class="cam-warn" title="模組標號表寫 %s">⚠</span>' % c["serial_xlsx"]
            cls = ' class="cam-c1"' if c["module"] == "C1" else (' class="cam-on"' if site else "")
            out.append(f'<tr{cls}><td class="mono">#{c["pos"]}</td><td class="mono"><b>{c["name"]}</b></td>'
                       f'<td class="mono">{c["ccd_id"]}</td><td>{"上Grab" if site else "—"}</td>'
                       f'<td class="mono">{ser}{note}</td></tr>')
        return "".join(out) + "</tbody></table>"
    return f'<div class="cam-tbls">{tbl(cams[:19])}{tbl(cams[19:])}</div>'


def cam_json_attr():
    """{{CAMJSON}}：給 3D / 2D 相機對照頁（three_pages.js buildCamNames）的資料，放在 data-cams 屬性。"""
    rows = [{"n": c["pos"], "name": c["name"], "mod": c["module"], "ccd": c["ccd_id"],
             "ser": (c.get("site") or {}).get("serial", c["serial_xlsx"]), "host": (c.get("site") or {}).get("host", ""),
             "ip": (c.get("site") or {}).get("ip", "")} for c in cam_layout()]
    return html.escape(json.dumps(rows, ensure_ascii=False, separators=(",", ":")), quote=True)


# ── {{NETIP:…}} 網路與 IP 一覽（2026-12-09）：資料一律讀 tools/plant/plant.json，改網路只改 plant.json、重 build 手冊 ──
PLANT_JSON = os.path.join(HERE, "..", "..", "tools", "plant", "plant.json")
HOST_LABEL = {"UpGrab": "上Grab", "DownGrab": "下Grab", "spark-02": "上ip", "spark-03": "下ip", "Control": "Control"}
HOST_EXTRA = {"spark-02": "spark-02 / spark-3961", "spark-03": "spark-03 / spark-010f"}
USE_LABEL = {"control": "控制網", "camera": "相機網", "rdma": "取像直連（RDMA 100G）", "p2p": "兩台 ip 互連（小助手）"}
TBD = '<span class="tbd">未定</span>'


def plant_data():
    with open(PLANT_JSON, encoding="utf-8") as f:
        return json.load(f)


def _hl(name):
    lab = HOST_LABEL.get(name, name)
    return f"{lab}（{HOST_EXTRA.get(name, name)}）" if lab != name else name


def _sw_label(p, sid, port=None):
    sw = next((s for s in p.get("switches", []) if s.get("id") == sid), {})
    if sw.get("driver") in ("none", "unmanaged") or sw.get("managed") is False:
        return "控制網交換機（1G 非管理型）任一孔"
    name = "相機交換機 " + (sw.get("model") or sid).split("（")[0]
    if not port:
        return name
    zone = next((g for g in sw.get("port_groups") or [] if port in _expand(g.get("ports", []))), None)
    num = port.rpartition("/")[2]
    return f"{name} {zone.get('label', '') if zone else ''} {num}（<span class=\"mono\">{port}</span>）".replace("  ", " ")


def _expand(spec):
    out = set()
    for s in spec if isinstance(spec, list) else [spec]:
        m = re.match(r"^(.*\D)(\d+)-(\d+)$", str(s))
        if m:
            out.update(f"{m.group(1)}{i}" for i in range(int(m.group(2)), int(m.group(3)) + 1))
        else:
            out.add(str(s))
    return out


def _nic_where(p, host, n):
    """這張網卡的線接到哪（plant.json：uplink = 交換機、peer = 直連對端、相機 link = 直插相機）。"""
    up, peer = n.get("uplink") or {}, n.get("peer")
    if up.get("switch"):
        return _sw_label(p, up["switch"], up.get("port"))
    if isinstance(peer, dict) and peer.get("host"):
        return f"{HOST_LABEL.get(peer['host'], peer['host'])} <span class=\"mono\">{peer.get('iface') or ''}</span>"
    cams = [c["id"] for prof, cs in (p.get("cameras") or {}).items() if not prof.startswith("_") and isinstance(cs, list)
            for c in cs if (c.get("link") or {}).get("host") == host and (c.get("link") or {}).get("iface") == n.get("iface")]
    if n.get("slot"):
        return f"調機用模組相機（槽 {n['slot']}，直插）" + (f"：{'、'.join(cams)}" if cams else "")
    return "—"


def net_ip_html(what):
    """{{NETIP:nets}} 三段網路總表＋控制網五台；{{NETIP:hosts:A,B}} 指定主機的每張網卡。"""
    p = plant_data()
    hosts = {h["name"]: h for h in p.get("hosts", [])}
    if what == "nets":
        sw = {s["id"]: s for s in p.get("switches", [])}
        cam_sw = [s for s in p.get("switches", []) if s.get("driver") not in ("none", "unmanaged")]
        cn = (p.get("topology") or {}).get("control_net") or {}
        csw = sw.get(cn.get("switch") or "", {})
        cur = next((s for s in cam_sw if s.get("phase") in (None, (p.get("topology") or {}).get("active_phase"))), {})
        tgt = [s["id"] for s in cam_sw if s.get("phase") == "target"]
        rows = [
            ("控制網", "<span class=\"mono\">192.168.10.0/24</span>",
             f"{csw.get('model', TBD)}（<span class=\"mono\">{csw.get('id', '')}</span>）；插上就通、不用設定；廠牌型號、埠數 {TBD}",
             str(cn.get("mtu", 1500)), "Control 指揮各主機：上位機命令、取像 / 檢測程式、節點代理、小助手"),
            ("相機網", "上排 <span class=\"mono\">192.168.5.0/24</span>（相機 5.編號）<br>下排 <span class=\"mono\">192.168.4.0/24</span>（相機 4.編號）"
             "<br><span class=\"mono\">169.254.0.0/16</span>（新相機出廠位址用）"
             "<br>調機站（下Grab 槽 1–8 直插）：<span class=\"mono\">192.168.6 / 7 / 8 / 9 / 11 / 16 / 12 / 13.0/24</span>",
             f"現在：{(cur.get('model') or TBD).split('（')[0]}（<span class=\"mono\">{cur.get('id', '')}</span>，暫用）；"
             f"2027/1 底後：{' / '.join(tgt) or TBD}（未到貨）", "9000", "相機 → 交換機 → Grab 網卡 ②（取影像）"),
            ("取像直連", "上 <span class=\"mono\">192.168.3.0/24</span>（上Grab .2 ↔ 上ip .1）<br>下 <span class=\"mono\">192.168.17.0/24</span>（下Grab .2 ↔ 下ip .1）",
             "沒有交換機：100G 粗線直連（Grab 網卡 ① ↔ ip 背面左 QSFP）", "9000", "Grab 把影像用 RDMA 直接寫進 ip（埠 18515）"),
            ("ip 互連", "<span class=\"mono\">192.168.177.0/24</span>、<span class=\"mono\">192.168.178.0/24</span>（上ip .12 ↔ 下ip .13）",
             "沒有交換機：100G 粗線直連（兩台 ip 背面右 QSFP）", "9000", "只給小助手（大模型）用，不跑貨"),
        ]
        t1 = ['<div class="tbl-wrap"><table class="tbl dense"><tr><th>網路</th><th>網段</th><th>交換機</th><th>MTU</th><th>用途</th></tr>']
        t1 += [f"<tr><td><b>{a}</b></td><td>{b}</td><td>{c}</td><td class=\"mono\">{d}</td><td>{e}</td></tr>" for a, b, c, d, e in rows]
        t1.append("</table></div>")
        ctl = []
        for name in ("Control", "spark-02", "spark-03", "UpGrab", "DownGrab"):
            h = hosts.get(name) or {}
            for n in h.get("nics", []):
                if n.get("use") != "control":
                    continue
                iface = n.get("iface")
                iface = TBD + "（Windows 介面名）" if name == "Control" and iface == "lan" else f'<span class="mono">{iface}</span>'
                if n.get("_verify"):
                    iface += "（待實機核對）"
                ctl.append(f"<tr><td><b>{_hl(name)}</b></td><td class=\"mono\">{'、'.join(n.get('addrs', []))}</td>"
                           f"<td>{iface}</td><td>{_nic_where(p, name, n)}</td></tr>")
        t2 = ('<div class="tbl-wrap" style="margin-top:12px"><table class="tbl dense"><tr><th>控制網（192.168.10.0/24，MTU 1500，不設閘道）</th>'
              '<th>位址</th><th>網卡</th><th>接到</th></tr>' + "".join(ctl) + "</table></div>")
        return "".join(t1) + t2
    if what.startswith("hosts:"):
        rows = ['<div class="tbl-wrap"><table class="tbl xdense"><tr><th>主機</th><th>網卡</th><th>位址</th><th>用途</th><th>接到</th><th>MTU</th></tr>']
        for name in what[6:].split(","):
            h = hosts.get(name)
            if not h:
                raise SystemExit(f"{{{{NETIP:{what}}}}}：plant.json 沒有主機 {name}")
            nics = h.get("nics", [])
            for i, n in enumerate(nics):
                use = USE_LABEL.get(n.get("use"), n.get("use") or "")
                if n.get("card"):
                    use += f"（{n['card']}）"
                if n.get("_todo"):
                    use += f'<br><span class="small">{html.escape(n["_todo"])}</span>'
                iface = n.get("iface")
                iface = TBD if name == "Control" and iface == "lan" else f'<span class="mono">{iface}</span>'
                if n.get("_verify"):
                    iface += '<br><span class="small">待實機核對</span>'
                head = f'<td rowspan="{len(nics)}"><b>{_hl(name)}</b></td>' if i == 0 else ""
                rows.append(f"<tr>{head}<td>{iface}</td><td class=\"mono\">{'<br>'.join(n.get('addrs', []))}</td>"
                            f"<td>{use}</td><td>{_nic_where(p, name, n)}</td><td class=\"mono\">{n.get('mtu', 1500)}</td></tr>")
        rows.append("</table></div>")
        return "".join(rows)
    raise SystemExit(f"不認得的 {{{{NETIP:{what}}}}}")

CODES = [
    # 代碼, 你看到, 系統會自動, 你要做的（操作手冊）, 類別(auto/op/eng)[, 你要做的（維修保養手冊；沒寫 = 同操作手冊）]
    # 2026-12-08 審稿：操作員不該做的動作（插拔線、重啟、改設定）在操作手冊一律寫「通知維修工程師」；維修手冊另寫實際步驟。
    ("S01", "小助手不能用（異常卡）", "不影響生產；問答暫停，網路健檢 / 幫我修照常", "看頂端燈列上ip、下ip 是不是綠燈 → 通知維修工程師", "op",
     "看燈列上ip、下ip → 網路健檢；下ip 掛了照小助手備援（上ip 接手）"),
    ("S02", "小助手知識庫版本不對（異常卡）", "不影響生產；回答可能是舊資料", "不影響生產；通知維修工程師", "eng",
     "更新下ip 上的知識庫"),
    ("S03", "小助手知識庫備份太舊（異常卡）", "不影響生產", "不影響生產；通知維修工程師", "eng",
     "檢查知識庫自動備份（每天 03:30 備份、05:00 verify）"),
    ("S11", "掃描時一台 Grab 的相機全部沒有", "列出是哪台 Grab 沒回應", "記下是哪台 Grab → 通知維修工程師", "op",
     "系統狀態看該 Grab → 重新啟動 → 30 秒後再掃；仍不行查主機電源與網路線"),
    ("S12", "掃描少了幾台相機", "格子標出沒掃到的編號", "記下少了哪幾台 CCD → 通知維修工程師；不要自己插拔交換機的線", "op",
     "電源燈 → 網路線兩端燈號 → 換線 / 換交換機右區另一個孔 → 再掃；燈都亮仍沒有 → 換一台相機試"),
    ("S13", "新相機的位址不在本機網段", "套用時自動改成正確位址（IP）", "不用處理（維修工程師綁定、套用時自動改）", "auto",
     "直接綁定、套用"),
    ("S04", "名稱或位址（IP）撞到別台", "擋下，指出撞到哪台", "通知維修工程師", "op",
     "先把那台改到別的編號或暫時位址（例 .101）"),
    ("S05", "相機取像中不能改", "擋下", "通知維修工程師", "op",
     "確認沒在跑片 → 「暫停這台 Grab 並設定」（設完自動恢復）"),
    ("S06", "ip 負載超過 100%", "標紅、算出掃描完要多久才出完", "通知維修工程師", "op",
     "「依負載自動平衡」或手動搬幾台；仍超過 → 降級或加 ip"),
    ("S08", "送圖設定套用了但沒生效", "提醒要重啟哪台 Grab", "通知維修工程師", "op",
     "系統狀態把該 Grab「重新啟動」"),
    ("T01", "沒有原圖 / 有缺張", "列出缺哪幾台；中間缺張的台這輪不參與", "開存原圖 → 再跑一片", "op"),
    ("T02", "自動調整：影像太暗", "這台略過", "其他台照常套用；記下 CCD 編號，通知維修工程師查光源", "op",
     "查光源、曝光 → 重調這台"),
    ("T03", "自動調整：找不到晶片", "這台略過", "其他台照常套用；記下 CCD 編號，通知維修工程師查對焦、鏡頭", "op",
     "查對焦、視野、鏡頭蓋"),
    ("T04", "自動調整：雜訊太多", "下一片自動重調", "等下一片自動重調；還是不行 → 通知維修工程師", "op",
     "擦鏡頭、查光源閃爍、玻璃表面"),
    ("T05", "某顆晶片點數收斂不了", "轉「要人看」", "檢查修正：手動門檻拉到 20 顆以下，或縮框避開邊緣", "op"),
    ("T06", "連續 3 次不 OK", "轉「要人看」", "檢查修正手動調門檻；不行 → 略過這台並回報維修工程師", "op",
     "先排除硬體 → 手動門檻，或略過這台並回報"),
    ("T07", "找不到可用的對位 Mark", "列出候選與不能用的原因", "先調亮度 → 換一段找 / 手動框選 → 或這台不對位", "op"),
    ("T08", "自動調整中 ip 斷線", "它負責的台標「沒結果」，本輪照常結束", "ip 恢復後按「重調未完成的台」", "auto"),
    ("P01", "Grab / ip 離線","連續 2 次沒回應才判離線；自動三項檢查；恢復後重送配方才回就緒", "照卡片步驟，通知維修工程師；等不及 → 經班長或維修工程師同意後降級運轉", "op",
     "照卡片步驟（依離線種類不同）；等不及 → 降級運轉"),
    ("P02", "相機開不起來 / 被其他程式佔用", "這片不取像，回報上位機原因（少哪台 / 被佔用）", "記下 CCD 編號（例 CCD20／M4_6），通知維修工程師；不要自己插拔線。急 → 經班長或維修工程師同意後降級運轉", "op",
     "掃描找少的台查線；被佔用 → 關掉一鍵取像 / pylon Viewer；急 → 降級停用缺的相機"),
    ("P03", "取像中某台相機斷線", "其他台照常，這台這片回報「待確認」", "記下 CCD 編號，通知維修工程師；不要自己插拔相機線。反覆斷 → 收診斷包", "op",
     "查那台電源與網路線；反覆斷 → 收診斷包"),
    ("P04", "某台對位找不到 Mark", "這台用原位置檢測，這片回報「待確認」", "看現場圖；連續失敗 → 重選這台的 Mark；仍失敗 → 通知維修工程師", "op",
     "看現場圖 → 重新定位 / 清潔；連續失敗 → 重選 Mark"),
    ("P05", "這片有缺張", "這台這片回報「待確認」；下一片正常自動解除", "偶爾一片不用處理；每片都缺 → 記下 CCD 編號（例 CCD20／M4_6），通知維修工程師。不要自己插拔交換機的線", "auto",
     "偶爾不用處理；每片都缺 → 查網路線 / 換交換機右區另一個孔"),
    ("P06", "某台缺陷爆量（單張 ≥ 10000 點）", "這片判 NG（不會當 PASS）", "剛換型號 → 重新自動調整；否則記下 CCD 編號，通知維修工程師查鏡頭、光源", "op",
     "剛換型號 → 重新自動調整；否則查鏡頭髒污、光源"),
    ("P07", "配方載入被拒", "保留上一個配方，這片不跑，回報原因", "確認配方名 → 重新套用自動調整結果；仍拒 → 收診斷包，通知維修工程師", "eng",
     "確認配方名 → 重新套用自動調整結果；仍拒 → 收診斷包"),
    ("P08", "取不到檢測結果", "回報上位機 ERR result unavailable（結果取得失敗，不會當 0 缺陷）", "看頂端燈列 / 主控台 ip 是否斷線；恢復後請上位機重送這片", "eng"),
    ("P09", "上位機問「就緒」：未就緒", "主控台顯示原因", "照原因處理（某台未連線 / 診斷模式中 → 小助手按「結束並回生產」/ 剛恢復正在重送配方）", "op"),
    ("P10", "ip（檢測程式）重新啟動過", "自動重送目前配方", "不用處理；一天多次 → 收診斷包，通知維修工程師", "auto",
     "不用處理；一天多次 → 收診斷包"),
    ("P11", "候選點異常多（提醒）", "只提醒，這片結果照常回報上位機（不改判）", "剛換型號 → 確認晶片間距（Pitch）/ 對位；沒換 → 看玻璃放置；連續多片 → 收診斷包，通知維修工程師", "op",
     "剛換型號 → 確認晶片間距（Pitch）/ 對位；沒換 → 查鏡頭、光源、玻璃放置；連續多片 → 收診斷包"),
    # 2026-12-08：結果檔讀不到不再當 0 缺陷（IssueService.P12）
    ("P12", "某台結果檔讀不到（顯示「待確認」）", "這台這片回報上位機「待確認」，不會當成 0 缺陷 PASS；下一片讀得到自動解除", "偶爾一次：請上位機重送或人工判定；每片都發生 → 通知維修工程師查這台 ip 的硬碟", "eng",
     "偶爾一次：請上位機重送或人工判定；每片都發生 → 查這台 ip 的磁碟、SMART、dmesg"),
    # 2026-12-08：機台狀況燈列（HealthService：轉紅開卡、離開紅自動解除）
    ("H01", "頂端燈列某台主機紅燈（上Grab／下Grab／上ip／下ip）", "連 2 次超標或連 2 次連不上才轉紅；恢復（連 3 次正常）自動解除", "按燈看哪一項紅 → 通知維修工程師；這台硬體有立即風險，依工程師指示決定是否停線", "eng",
     "按燈看哪一項紅 → 查門檻與原因（機台狀況監控細項）"),
    ("H02", "頂端燈列「交換機」紅燈", "經上Grab 的 console 每 60 秒讀一次；10 分鐘仍讀不到才判紅；恢復自動解除", "通知維修工程師；有焦味、風扇不轉 → 立刻停線、不要再插拔模組", "eng"),
    ("H03", "頂端燈列「Control」紅燈", "Control 本機（連線、磁碟、溫度、硬碟）轉紅開卡；恢復自動解除", "按燈看哪一項紅 → 通知維修工程師；斷線類照 P01 處理", "eng",
     "按燈看哪一項紅；斷線類照 P01；磁碟、溫度見 Control 本機門檻"),
    # 2026-12-08：設定檔安全寫入（AtomicFile；IssueService.C01）
    ("C01", "設定檔損毀（已用備份還原 / 無法還原）", "自動改用上一份好的設定（.bak）；都壞 → 以預設啟動，不能生產", "已還原：照常生產，通知維修工程師確認；無法還原：停線，通知維修工程師", "eng",
     "已還原：照常生產，確認 .corrupt 檔並交軟體工程師；無法還原：停線，手動還原"),
]

# 代碼 → 相關章節（故障排除表「詳見」欄）。值開頭是 @mt# / @op# → 連到另一本手冊（見 BOOKS、resolve_xrefs）
#    兩本都會用：一律寫明 @op# / @mt#，build 哪一本就把那一本的連結換成 #id。維修手冊另有 CODE_SEE（use_book 覆寫）。
CODE_SEE = {"S01": "@op#sec-assist", "P01": "@op#sec-offline", "P02": "@op#sec-safety", "S06": "@mt#sub-setup-2", "S08": "@mt#sub-setup-2",
            "S11": "@mt#sub-setup-cards", "S12": "@mt#sub-setup-cards", "S13": "@mt#sub-setup-cards", "S04": "@mt#sub-setup-home", "S05": "@mt#sub-setup-home",
            "T07": "@op#sec-autotune", "T08": "@op#sec-autotune", "T05": "@op#sub-autotune-state", "T06": "@op#sub-autotune-state",
            "P09": "@op#sec-power", "P12": "@op#sub-panel-result", "H01": "@op#sub-health-act", "H02": "@op#sub-health-act",
            "H03": "@op#sub-health-act", "C01": "@mt#sub-backup-cfg"}
GROUPS = [("S", "S　小助手（S01–S03）・裝機設定（S04–S13）", "S01–S03 小助手異常卡；S04–S13 掃描、綁定、分配時（畫面只顯示訊息）"),
          ("T", "T　換型號（自動調整）", "存原圖、自動調整、檢查修正時"),
          ("P", "P　生產", "上位機送料、取像、檢測時"),
          ("H", "H　機台狀況（燈列）", "頂端燈列轉紅時"),
          ("C", "C　設定檔", "Control 設定檔損毀時")]

# ── 兩本手冊（2026-12-08 拆書）：操作手冊（操作員日常）＋維修保養手冊（系統面、維修工程師）
#    模板裡寫 href="@mt#頁id"（連到維修保養手冊）/ href="@op#頁id"（連到操作手冊）→ build 時換成檔名並檢查頁 id 存在；
#    {{XREF:mt:頁id}} → 「《維修保養手冊》第 N 章「章名」」連結（章號、章名自動從另一本模板讀）。
SW_VER = "V.Control.2026.12.05"  # 適用軟體版號（docs/VERSIONS.md；Grab 2026.12.02、IP 2026.12.02、代理 2026.12.02）
EDIT_DATE = "2026-12-09"       # 手冊編修日期
BOOKS = {
    "op": dict(file="CF-AOI_Manual.html", template="manual_template.html", title="操作手冊"),
    "mt": dict(file="CF-AOI_Maintenance.html", template="maintenance_template.html", title="維修保養手冊"),
}
BOOK_NAME = "CF-AOI 操作手冊"   # 頁尾書名（use_book() 切換；build_algo.py 會把這段字換成自己的書名）
BOOK_KEY = "op"

CHANGES_1208 = """
<div class="card"><b>2026-12-09</b>：控制網加一台 <b>1G 非管理型交換機</b>（插上就通），Control、上Grab、下Grab、上ip、下ip 的細網路線都插這台（取代 12-08「Grab 直插 Control、ip 不接 RJ45」）；新增 {{CHREF:sub-net-ip}}（資料由 plant.json 產生）；網路圖、3D 接線圖、Control 背面、ip 背面重畫。</div>
<div class="card"><b>2026-12-08</b>
<ul>
<li><b>拆成兩本</b>：本手冊只留操作員日常要用的（開關機、畫面、跑貨、換型號、看結果、燈號、異常卡）；網路、接線、機器背面、裝機設定、系統狀態、監控門檻、更新部署、版號、定期保養、備份、故障排除樹、零件移到《維修保養手冊》，每章開頭標對象。</li>
<li><b>頂端「機台狀況燈列」</b>：上Grab、下Grab、上ip、下ip、交換機、Control 各一個燈（綠／黃／紅／灰），按燈看細項；轉紅開異常卡 H01／H02／H03，恢復自動解除。</li>
<li><b>名稱統一</b>：上Grab、下Grab、上ip、下ip（原 UpGrab、DownGrab、spark-02、spark-03）。</li>
<li><b>結果檔讀不到不會再當成 0 缺陷</b>：該台回報「待確認」並開 P12 卡。</li>
<li><b>配方、設定、cam_config 改為安全寫入</b>：跑貨中不會再消失或被洗掉；設定檔壞了自動用備份（C01 卡）。</li>
<li><b>ip 的粗線直連（RDMA）斷線後</b>會等下一條連線，不再整個程式結束。</li>
<li>軟體版號：各元件首版 2026.12.01，之後各自跳號；目前版號見 {{CHREF:sec-ver}}。</li>
<li><b>審稿修訂（12-08）</b>：操作手冊裡操作員不該做的動作（插拔線、重啟、改設定、降級切換）改寫成「通知維修工程師」，故障排除表兩本各寫各的「你要做的」；
上位機命令的程式名稱（CF_READY、CF_LOAD_RECIPE、CF_GRAB_START、CF_GET_RESULT）移到本書 {{CHREF:sub-names}}；新增「怎麼進到每台電腦」（KVM、RustDesk）與各指令框「在哪台執行」；
用詞統一：上ip／下ip（DGX Spark 只當型號）、代碼顏色「藍」、黃燈「注意」。</li>
<li><b>裝機設定改版（V.Control.2026.12.05 / V.Agent.2026.12.02）</b>：首頁改「機台對照」＝全機接線圖（3D，WebView2）＋「檢查整台機台」差異卡片（自動修好 / 點它裝在哪 / 教我接）；新相機上排寫 M 名稱、Grab 對照（cam_map 名稱條目）自動補；原 ⓪①② 收進「進階設定」；FAB 安裝包改用 Install.cmd。</li>
</ul></div>
"""

# 操作手冊的改版紀錄：只留白話重點（2026-12-08 審稿）；技術細節（程式名稱、設定檔、版號）在維修保養手冊 sec-changes / sub-changes-1206 / sub-changes-1205
CHANGES_1208_OP = """
<div class="card"><b>2026-12-09</b>：控制網加一台交換機，五台電腦的細網路線都插這台；新增「網路與 IP 一覽」（第 3 章）。</div>
<div class="card"><b>2026-12-08</b>
<ul>
<li><b>分成兩本</b>：本手冊只留操作員每天要用的（開關機、畫面、跑貨、換型號、看結果、燈號、異常卡）；網路、接線、裝機、保養、備份等移到《維修保養手冊》。</li>
<li><b>頂端新增「機台狀況燈列」</b>：每台主機、交換機、Control 各一顆燈（綠正常、黃注意、紅異常、灰還沒資料）；紅燈會開異常卡 H01～H03，好了自己消失。</li>
<li><b>名稱統一</b>：上Grab、下Grab、上ip、下ip。</li>
<li><b>結果檔讀不到時回報「待確認」</b>（P12），不會當成沒缺陷。</li>
<li><b>配方、設定不會在跑貨中消失</b>；設定檔壞了自動用備份（C01）。</li>
<li><b>Grab 和 ip 之間的粗線斷了會自己接回</b>，接回後自動重送配方。</li>
<li>新增：KVM 切換器怎麼切、相機名稱對照（M4_6 ＝ CCD20）；名詞小卡改成操作員會碰到的詞。</li>
<li>不該操作員做的事（插拔線、重開主機程式、改設定、降級切換）改寫成「通知維修工程師」；小助手、降級運轉、檢測複判加上注意事項；圖內小字放大。</li>
<li><b>裝機設定改成一條路（V.Control.2026.12.05）</b>：照圖接線 → 按「檢查整台機台」→ 每張卡片按一個按鈕；換相機只要「點它裝在哪」。全機接線圖可以 3D 對照。</li>
</ul></div>
<div class="card small">程式名稱、版號、設定檔等技術細節：{{XREF:mt:sec-changes}}。</div>
"""

CHANGES_OP_OLD = """
<div class="card"><b>2026-12-06</b>
<ul>
<li>新增「導覽」頁：依要做的事、症狀一點就跳；每頁右上「⌂ 回導覽」，Home 鍵也回導覽。</li>
<li>新增章節首頁、頁尾上一頁 / 下一頁、步驟頁、故障表卡片列、名詞小卡。</li>
<li>機器背面、接線、網路改用原廠產品圖重畫（現在在 {{XREF:mt:sec-hw}}）。</li>
<li>小助手只在下ip 一台載入（約 5 分鐘，第一次約 18 分鐘）；上ip 當備援。</li>
</ul></div>
<div class="card"><b>2026-12-05</b>
<ul>
<li><b>不會再把可疑的片回報成 PASS</b>：取不到結果回「結果取得失敗」；缺張、對位失敗、取像中斷線的台回報「待確認」。</li>
<li><b>主控台異常卡</b>：代碼、四段式卡片、按鈕直接處理。</li>
<li><b>主機離線馬上提醒</b>；恢復後先重送配方才回就緒。</li>
<li><b>降級運轉</b>：停用相機、改用一台 Grab、改由一台 ip 算（要經班長或維修工程師同意）。</li>
<li>手冊改成圖解，加入搜尋、代碼查詢、深色、列印。</li>
</ul></div>
<div class="card small">當時的技術細節：{{XREF:mt:sub-changes-1206}}、{{XREF:mt:sub-changes-1205|《維修保養手冊》改版紀錄（2026-12-05）}}。</div>
"""

CHANGES = """
<div class="card"><b>2026-12-06（原廠產品圖・新版型）</b>
<ul>
<li>「認識機器背面」章（現在是本書 {{CHREF:sec-hw}}）每台設備改用<b>原廠官網產品圖</b>（ADLINK、NVIDIA、HPE、Pleora；Basler 用官方手冊圖），圖上加編號圈，右邊逐一說明孔名、接什麼線、接到哪、燈號；新增 SN2201（正式上線用，未到貨）。</li>
<li>每台設備多一頁：插拔注意（拉環朝上、彎曲半徑 ≥ 7.4 cm、先停線、靜電）、看到狀況先查哪個孔 / 燈、線材辨識。</li>
<li>線稿與 3D 依產品圖重畫：ip（DGX Spark）金色、5945 黑色三區、網卡銀色擋板，孔位照官方比例。</li>
<li>套用新版型：每章加章節首頁、頁尾上一頁 / 下一頁、導覽頁搜尋框、步驟頁（你會看到 → 4 步 → 提示）、故障表卡片列。</li>
<li>內容對齊程式：小助手 S01–S03、掃描類改 S11–S13；關機順序（系統狀態沒有關機鈕）；按鈕名「依負載自動平衡」「自動設定好」；自動調整每輪上限 4 分鐘。（爆量門檻當時寫「預設 1000」，現行程式是單張 ≥ 10000 點，見 P06。）</li>
</ul></div>
<div class="card"><b>2026-12-06（看得懂實體孔）</b>
<ul>
<li>新增「導覽」頁（封面後第一頁）：依要做的事 / 症狀一點就跳；每頁右上「⌂ 回導覽」，Home 鍵也回導覽。</li>
<li>新增「認識機器背面」章（當時是操作手冊第 5 章，現在是本書 {{CHREF:sec-hw}}）：DGX Spark、上 / 下Grab、HPE 5945 正面與背面、Control 電腦、上排 / 下排相機，背板依原廠官方文件重畫，圖下註明來源；加「讓網口燈閃」找孔 SOP、現場照片框。</li>
<li>網路圖、接線頁、3D 頁改用實體位置（例：ip 背面左 QSFP、網卡印 1 的孔、交換機右區），系統名稱移到「給工程師」摺疊區。</li>
<li>交換機：左右兩邊小孔都是相機區，哪個孔都可以；換孔不算錯。</li>
<li>小助手改為只在 下ip 一台載入模型（約 5 分鐘，第一次約 18 分鐘）；上ip 放同一份當備援。</li>
<li>新增「名詞小卡」；全手冊逐頁檢查英文縮寫、介面名、位址說明。</li>
</ul></div>
<div class="card"><b>2026-12-06（圖解改版）</b>
<ul>
<li>新增章節：三段網路、維運小助手、網路健檢、接線與換硬體、備援；既有文字 / 表格頁改成圖解。</li>
<li>3D 互動：機台 3D（點元件看 IP 與燈號）、接線 3D（正確 / 對調）。使用 three.js r158（MIT），內嵌、離線可用；不能顯示 3D 時改顯示平面圖。</li>
</ul></div>
<div class="card"><b>2026-12-05（手冊改版）</b>
<ul>
<li>手冊改為設備手冊格式：A4 章節、系統總覽立體圖、流程圖、截圖 ①–⑧ 標註；加入全文搜尋、代碼查詢、返回、深色切換、A4 列印。</li>
</ul></div>
<div class="card"><b>2026-12-05</b>
<ul>
<li><b>不會再把可疑的片回報成 PASS</b>：ip 取不到結果 → 回「結果取得失敗」；缺張 / 對位失敗 / 取像中斷線的台列入「未檢 CCD」；預熱失敗不會再假裝開始取像；相機開不起來時載入配方就回失敗並寫明原因。</li>
<li><b>CF_GET_RESULT 只回這一片</b>（原本會混入所有歷史結果夾）。</li>
<li><b>主控台異常中心</b>：S / T / P 代碼、四段式異常卡、即時紀錄、按鈕直接處理。</li>
<li><b>主機離線即時回報</b>：連續 2 次沒回應判離線、三項自動檢查判斷原因、恢復後先重送配方才回就緒；Control 開機時就連不上的主機也會開卡。</li>
<li><b>裝機設定</b>：⓪ 主機與網路（網口、連線測試、試套用 IP 120 秒自動還原）、① 相機 IP 與綁定（Basler + iPORT 一次掃）、② 運算分配與預估負載、③ 自動調整。</li>
<li><b>降級運轉</b>：停用相機、改由一台 ip 算、改用一台 Grab（先檢查再切、恢復要人按）。</li>
<li><b>兩台 Grab 同時控制</b>（ExtraGrabNodes）；兩台 ip 送配方修正。</li>
<li><b>Grab</b>：預熱失敗不留殘狀態、錯誤附原因（台數不足 / 開啟失敗 / 被佔用 / 連不上ip）、每片取像報告；eBUS 模式停止時卡住的問題修正（實機連跑 5 輪正常）。</li>
<li><b>自動調整</b>：原因改白話、「連續 3 次轉人員確認」正常觸發、單台出錯不影響整輪、缺張不再算轉檔失敗、可選舊的一片。</li>
<li>系統狀態頁加「停止 / 啟動」；相機工作台「去檢查接線」修正；左側選單加「操作手冊」。</li>
<li>Control UI 對比度提升、負載改即時估算、各 Grab 只送自己相機白名單。</li>
</ul></div>
"""

CIRCLED = "⓪①②③④⑤⑥⑦⑧⑨⑩"

# ── 導覽頁（{{NAV}}）：依「我現在要做什麼」分組的大卡片。目標用頁 id（#頁名），build 時檢查一定存在。
#    目標寫 "@mt#頁id" = 連到維修保養手冊（另一本），build 時一樣檢查。
#    章節列（{{CHAPTERS}}）由模板的 data-ch 自動產生 → 新增章節導覽與目錄頁自動帶入。
NAV_TASKS = [
    # (圖示, 一行字, 一句提示, 目標頁 id, 大卡?)  設計稿：最常用兩張大卡在前，其餘小卡
    ("lamp", "看燈號・機台狀況", "綠照跑、黃排時間、紅叫人", "sec-health", True),
    ("alarm", "紅燈・異常卡", "照卡片 1-2-3 做", "sec-issue", True),
    ("power", "開機・關機", "先開交換機與相機", "sec-power", False),
    ("tune", "換型號", "先開存原圖", "sec-autotune", False),
    ("result", "看結果", "待確認不是 PASS", "sub-panel-result", False),
    ("chat", "開小助手", "先停線再按", "sec-assist", False),
    ("degrade", "降級跑貨", "機台停了先看", "sub-degrade", False),
    ("net", "網路不通・接錯線", "通知維修（維修手冊）", "@mt#sec-netcheck", False),
    ("tool", "給維修工程師", "維修保養手冊", "@mt#sec-nav", False),
    ("book", "兩本手冊怎麼分", "系統面在維修手冊", "sub-books", False),
]
# 依症狀找：(症狀, 代碼 or "", 目標頁 id)。代碼會連到故障排除表那一列（#code-Xnn）。
SYMPTOMS = [
    ("頂端燈列有紅燈", "H01", "sub-health-act"),
    ("頂端燈列有黃燈 / 灰燈", "", "sub-health-act"),
    ("主控台紅燈：Grab / ip 離線", "P01", "sec-offline"),
    ("相機開不起來、說被佔用", "P02", "code-P02"),
    ("這片有缺張、回報「待確認」", "P05", "code-P05"),
    ("結果檔讀不到、顯示「待確認」", "P12", "code-P12"),
    ("某台缺陷爆量", "P06", "code-P06"),
    ("上位機問就緒：未就緒", "P09", "code-P09"),
    ("自動調整找不到對位 Mark", "T07", "sub-autotune-state"),
    ("設定檔損毀", "C01", "code-C01"),
    ("交換機附近有焦味", "H02", "sub-health-act"),
    ("下ip 掛了、小助手不能用", "S01", "code-S01"),
]
HOT_CH = {"7", "8"}   # 目錄卡上醒目標示的章（操作手冊：機台狀況燈號、異常卡）

# 導覽卡圖示（64×64 線條圖，顏色跟著字色 currentColor）
NAV_ICONS = {
    "power": '<path d="M32 10v20"/><path d="M20 18a18 18 0 1 0 24 0"/>',
    "tune": '<path d="M12 20h40M12 32h40M12 44h40"/><circle cx="24" cy="20" r="5"/><circle cx="40" cy="32" r="5"/><circle cx="28" cy="44" r="5"/>',
    "alarm": '<path d="M32 10 56 52H8z"/><path d="M32 26v12"/><circle cx="32" cy="45" r="1.5"/>',
    "net": '<rect x="24" y="8" width="16" height="12" rx="2"/><rect x="8" y="44" width="16" height="12" rx="2"/><rect x="40" y="44" width="16" height="12" rx="2"/><path d="M32 20v12M16 44V32h32v12"/>',
    "plug": '<rect x="18" y="8" width="28" height="22" rx="3"/><path d="M26 30v8h12v-8M32 38v18"/><path d="M24 14v8M40 14v8"/>',
    "chat": '<path d="M10 14h44v28H28l-10 10V42h-8z"/><path d="M20 26h24M20 33h14"/>',
    "back": '<rect x="6" y="18" width="52" height="28" rx="4"/><rect x="12" y="26" width="8" height="12" rx="2"/><rect x="24" y="28" width="10" height="8"/><rect x="38" y="26" width="14" height="12" rx="1"/>',
    "degrade": '<path d="M10 16h20l6 10h18"/><path d="M10 48h44"/><path d="M44 20l10 6-10 6"/><circle cx="18" cy="40" r="4"/>',
    "spare": '<rect x="8" y="12" width="22" height="18" rx="3"/><rect x="34" y="34" width="22" height="18" rx="3"/><path d="M30 21h10a6 6 0 0 1 6 6v7M42 30l4 4 4-4"/>',
    "tool": '<path d="M40 8a12 12 0 0 0-12 16L10 42l12 12 18-18A12 12 0 0 0 56 24l-8 4-8-8 4-8z"/>',
    # 2026-12-08 新增（燈列、兩本手冊、維修手冊導覽）
    "lamp": '<rect x="6" y="22" width="52" height="20" rx="10"/><circle cx="17" cy="32" r="4"/><circle cx="32" cy="32" r="4"/><circle cx="47" cy="32" r="4"/>',
    "result": '<rect x="12" y="8" width="40" height="48" rx="4"/><path d="M20 22h24M20 32h24M20 42h12"/><path d="M38 44l5 5 9-11"/>',
    "book": '<path d="M8 12h18a6 6 0 0 1 6 6v36a5 5 0 0 0-5-5H8z"/><path d="M56 12H38a6 6 0 0 0-6 6v36a5 5 0 0 1 5-5h19z"/>',
    "sfp": '<rect x="6" y="22" width="34" height="20" rx="3"/><path d="M40 28h10M40 36h10"/><path d="M50 24v16"/><path d="M14 32h16"/>',
    "update": '<path d="M52 20A22 22 0 0 0 12 26"/><path d="M12 44a22 22 0 0 0 40-6"/><path d="M52 8v12H40M12 56V44h12"/>',
    "ver": '<path d="M8 32 30 10h24v24L32 56z"/><circle cx="44" cy="20" r="4"/><path d="M22 38l8 8"/>',
    "cal": '<rect x="8" y="12" width="48" height="42" rx="4"/><path d="M8 24h48M20 6v12M44 6v12"/><path d="M20 38l6 6 12-12"/>',
    "parts": '<circle cx="32" cy="32" r="10"/><path d="M32 6v8M32 50v8M6 32h8M50 32h8M13 13l6 6M45 45l6 6M13 51l6-6M45 19l6-6"/>',
    "tree": '<rect x="24" y="6" width="16" height="12" rx="2"/><rect x="6" y="46" width="16" height="12" rx="2"/><rect x="42" y="46" width="16" height="12" rx="2"/><path d="M32 18v14M14 46V32h36v14"/>',
}


def nav_icon(name, label):
    return (f'<svg class="nav-ic" viewBox="0 0 64 64" role="img" aria-label="{html.escape(label)}圖示" fill="none" '
            f'stroke="currentColor" stroke-width="4" stroke-linecap="round" stroke-linejoin="round">{NAV_ICONS[name]}</svg>')


def href_of(sid):
    """頁 id → href 值："@mt#x"（另一本手冊，build 時換成檔名）照原樣，其餘加 #。"""
    return sid if sid.startswith("@") else f"#{sid}"


def chapters(body):
    """[(章號, 章名, 第一頁 id)]，依模板順序（封面、導覽不算）。"""
    out, seen = [], set()
    for m in SEC_RE.finditer(body):
        a = m.group(1)
        ch = attr(a, "data-ch")
        if not ch or ch in seen or attr(a, "data-raw") or attr(a, "data-nav"):
            continue
        seen.add(ch)
        out.append((ch, html.unescape(attr(a, "data-title")), attr(a, "id")))
    return out


def ch_target(ch, sid):
    """章節卡要跳的頁：第 2 章起跳到自動產生的章節首頁 ch-N。"""
    return sid if ch in ("1", "⌂") else f"ch-{ch}"


def chapters_html(body, cls="toc-grid"):
    cards = "".join(f'<a href="#{ch_target(ch, sid)}" class="toc-card{" hot" if ch in HOT_CH else ""}"><b>{html.escape(ch)}</b>'
                    f'<span>{html.escape(t)}</span>{aud_tag(ch_aud(body, ch))}</a>' for ch, t, sid in chapters(body) if ch != "1")
    return f'<div class="{cls}">{cards}</div>'


ICON24 = {   # 24×24 線條小圖示（頁首、按鈕；顏色 currentColor）
    "home": '<path d="M3 11l9-8 9 8"/><path d="M5 10v10h14V10"/>',
    "prev": '<path d="M15 6l-6 6 6 6"/>',
    "next": '<path d="M9 6l6 6-6 6"/>',
    "check": '<path d="M20 6L9 17l-5-5"/>',
    "warn": '<path d="M12 9v4M12 17h.01"/><path d="M10.3 3.9L1.8 18a2 2 0 0 0 1.7 3h17a2 2 0 0 0 1.7-3L13.7 3.9a2 2 0 0 0-3.4 0z"/>',
    "bulb": '<path d="M9 18h6M10 22h4M12 2a7 7 0 0 0-4 12.7V17h8v-2.3A7 7 0 0 0 12 2z"/>',
    "undo": '<path d="M3 12a9 9 0 1 0 3-6.7L3 8"/><path d="M3 3v5h5"/>',
    "clock": '<circle cx="12" cy="12" r="9"/><path d="M12 7v5l3 2"/>',
    "info": '<circle cx="12" cy="12" r="9"/><path d="M12 8h.01M11 12h1v5h1"/>',
    "doc": '<rect x="3" y="6" width="18" height="12" rx="2"/><path d="M7 10h4M7 14h10"/>',
    "user": '<circle cx="12" cy="8" r="4"/><path d="M4 21a8 8 0 0 1 16 0"/>',
}


def ic24(name, cls="ic", sw=2.4):
    return (f'<svg class="{cls}" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="{sw}" '
            f'stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">{ICON24[name]}</svg>')


def nav_html(body):
    """導覽頁內容（設計稿 Nav）：左 8 欄任務卡（大卡 2、小卡 8）＋右 4 欄依症狀找；下方全部章節。"""
    kinds = dict((c[0], c[4]) for c in CODES)
    tasks = "".join(
        f'<a class="nav-card{" big" if big else ""}{" hot" if ic == "alarm" else ""}" href="{href_of(sid)}">'
        f'<span class="nav-icbox">{nav_icon(ic, t)}</span><span class="nav-txt"><b>{html.escape(t)}</b><span>{html.escape(h)}</span></span></a>'
        for ic, t, h, sid, big in NAV_TASKS)
    sym = "".join(
        f'<li><a href="{href_of(sid)}"><span>{html.escape(t)}</span>'
        + (f'<span class="nav-code tag {kinds.get(code, "op")}">{code}</span>' if code else ic24("next", "ic chev"))
        + '</a></li>' for t, code, sid in SYMPTOMS)
    chs = "".join(f'<a href="#{ch_target(ch, sid)}"><b>{html.escape(ch)}</b>{html.escape(t)}</a>' for ch, t, sid in chapters(body))
    return (f'<div class="nav-main"><div class="nav-grid">{tasks}</div>'
            f'<div class="nav-sym"><div class="nav-h">依症狀找</div><ol>{sym}</ol></div></div>'
            f'<div class="nav-ch"><span class="nav-h">全部章節</span><div class="nav-chips">{chs}</div></div>')


# ── 章節首頁（設計稿 Chapter）：每章第一頁前自動插入；左深右淺、大章號、右側列出本章各頁
#    一句話與對象：模板每章第一頁的 data-lead / data-aud（沒寫才用 CH_LEAD[章號]；build_algo.py 用 CH_LEAD）。
CH_LEAD = {}


def ch_aud(body, ch):
    """章的對象（模板該章第一頁的 data-aud，例：操作員 / 維修工程師）。"""
    for m in SEC_RE.finditer(body):
        a = m.group(1)
        if attr(a, "data-ch") == ch and not attr(a, "data-raw"):
            return attr(a, "data-aud")
    return ""


def aud_tag(aud, cls="aud"):
    """對象標籤：<span class="aud aud-op">對象：操作員</span>（book.css）。"""
    if not aud:
        return ""
    k = "op" if aud == "操作員" else ("mt" if aud == "維修工程師" else "both")
    return f'<span class="{cls} aud-{k}">{ic24("user", "ic", 2.2)}對象：{html.escape(aud)}</span>'


def chapter_cover(ch, title, pages, lead=None, aud=""):
    """pages = [(id, 小標)]。"""
    items = "".join(
        f'<a class="chc-item" href="#{sid}"><span class="chc-n">{i}</span><b>{html.escape(html.unescape(sub or title))}</b>{ic24("next", "ic chev")}</a>'
        for i, (sid, sub) in enumerate(pages, 1))
    many = " many many3" if len(pages) > 14 else (" many" if len(pages) > 6 else "")
    lead = CH_LEAD.get(ch, "") if lead is None else lead
    return (f'<section class="page" id="ch-{ch}" data-type="chapter" data-raw="chapter" data-ch="{ch}" data-title="{title}" data-sub="章節首頁">'
            f'<div class="chc"><div class="chc-l"><a class="to-nav chc-home" href="#sec-nav">{ic24("home")}回導覽</a>'
            f'<div class="chc-big"><div class="chc-no">{html.escape(ch)}</div><h1>{title}</h1><p>{html.escape(lead)}</p>{aud_tag(aud, "aud chc-aud")}</div>'
            f'<div class="chc-meta">本章 {len(pages)} 頁</div></div>'
            f'<div class="chc-r"><div class="chc-h">這一章有</div><div class="chc-list{many}">{items}</div></div></div></section>\n')


def add_chapter_covers(body):
    by_ch, first = {}, {}
    for m in SEC_RE.finditer(body):
        a = m.group(1)
        ch = attr(a, "data-ch")
        if not ch or ch in ("1", "⌂") or attr(a, "data-raw") or attr(a, "data-nav"):
            continue
        by_ch.setdefault(ch, []).append((attr(a, "id"), attr(a, "data-sub")))
        lead = html.unescape(attr(a, "data-lead")) if re.search(r'\sdata-lead="', a) else None
        first.setdefault(ch, (m.start(), attr(a, "data-title"), lead, attr(a, "data-aud")))
    for ch in sorted(first, key=lambda c: -first[c][0]):     # 從後往前插，位置不會跑掉
        pos, title, lead, aud = first[ch]
        body = body[:pos] + chapter_cover(ch, title, by_ch[ch], lead, aud) + body[pos:]
    return body


# ── SOP 步驟頁（設計稿 Sop）：你會看到 → 4 格步驟卡（建議那步強調、最後一步綠勾）→ 下方提示
SOP_IC = {
    "stop": '<rect x="14" y="14" width="36" height="36" rx="6"/>',
    "panel": '<rect x="6" y="10" width="52" height="40" rx="5"/><path d="M6 20h52M14 30h20M14 38h28"/>',
    "wand": '<path d="M10 54 40 24"/><path d="M44 8v8M40 12h8M54 22v6M51 25h6M30 6v6M27 9h6"/><path d="M36 28l6-6 4 4-6 6z"/>',
    "ok": '<circle cx="32" cy="32" r="22"/><path d="M22 32l7 7 14-14"/>',
    "cam": '<rect x="12" y="20" width="32" height="26" rx="4"/><path d="M44 28l10-6v20l-10-6z"/>',
    "search": '<circle cx="28" cy="28" r="14"/><path d="M38 38l14 14"/>',
    "blink": '<circle cx="32" cy="32" r="10"/><path d="M32 8v8M32 48v8M8 32h8M48 32h8M15 15l6 6M43 43l6 6M15 49l6-6M43 21l6-6"/>',
    "tag": '<path d="M8 32 32 8h22v22L30 54z"/><circle cx="44" cy="20" r="4"/>',
    "plug": '<rect x="18" y="8" width="28" height="22" rx="3"/><path d="M26 30v8h12v-8M32 38v18"/><path d="M24 14v8M40 14v8"/>',
}
SOPS = {
    "swap": dict(time="約 3 分鐘", see="接線檢查出現紅色交叉線：上Grab 接到 下ip、下Grab 接到 上ip",
                 steps=[("stop", "先停線", "兩片之間，請上位機暫停送料"),
                        ("panel", "打開接線檢查", "網路健檢「接線」紅 → 按「看接線」"),
                        ("wand", "按「自動設定好」", "不用動線，系統配合現在的接法 → 確認框按「確定」"),
                        ("ok", "看到「接線都對了」", "請上位機恢復送料"),],
                 hl=3, tips=[("undo", "設定失敗會自動復原，不會更糟"),
                             ("bulb", "想改回原本接法？按「教我把線改回」，一步一張圖，插完自動重查")],
                 svg="wire_swap"),
    "newcam": dict(time="約 3 分鐘", see="換了一台新相機（舊的壞掉、拆下來修）",
                   steps=[("cam", "裝上新相機", "接網路線、電源線"),
                          ("search", "按「檢查整台機台」", "在左側選單「裝機設定」"),
                          ("panel", "按「點它裝在哪」", "在「有一台新相機」卡片"),
                          ("ok", "點它裝的格子", "名字、IP 自動寫好，格子變綠")],
                   hl=4, tips=[("info", "格子下面的小字（例 M4_6）＝相機上的名字"),
                               ("undo", "取像中也可以做：先暫停那台 Grab，寫好自動恢復")]),
    "setup": dict(time="復原約 5 分鐘", see="新機台裝好、換過相機或主機、或想整台檢查",
                  steps=[("plug", "照圖接線", "看裝機設定左邊的接線圖"),
                         ("search", "按「檢查整台機台」", "約 30 秒，右邊列出卡片"),
                         ("wand", "按「全部自動修好」", "IP、名字、對照表系統自己改"),
                         ("ok", "其他卡片照著做", "再檢查到「全部正常」")],
                  hl=2, tips=[("bulb", "按「教我接」：圖上要處理的東西會閃"),
                              ("undo", "取像中要改相機：先暫停那台 Grab，改好自動恢復")]),
    "blink": dict(time="約 2 分鐘", see="不知道背後哪個孔是哪個（例如三個主機板網口哪個是控制網）",
                  steps=[("panel", "讓燈閃", "Control「閃燈」按鈕待實作；先在那台主機下 sudo ethtool -p <介面> 10（Grab：KVM 切到 2 / 3 開終端機；ip：從 Grab 桌面 RustDesk 連進去）"),
                         ("blink", "走到機器背後看", "哪一個孔的燈在閃；ConnectX 網卡是黃燈每秒閃一次"),
                         ("tag", "貼標籤", "線兩頭貼一樣的標籤，例如「上Grab ① ↔ 上ip 左」"),
                         ("ok", "回填對照表", "「認識機器背面」章的「實體孔 ↔ 系統名稱」表，把「待閃燈」改成結果")],
                  hl=2, tips=[("info", "ip（DGX Spark）的 QSFP 孔官方沒寫燈號：看不到燈 → 拔一頭，看 Control 網口清單哪個變「沒接線」"),
                              ("bulb", "閃 10 秒就停；沒看到再閃一次")],
                  svg="hw_blink"),
}


def sop_html(key, svgs):
    d = SOPS[key]
    cards = []
    n = len(d["steps"])
    for i, (ic, ttl, txt) in enumerate(d["steps"], 1):
        last = i == n
        cls = " hl" if i == d.get("hl") else (" done" if last else "")
        num = ic24("check", "ic", 3) if last else str(i)
        cards.append(f'<div class="sop-card{cls}"><span class="sop-n">{num}</span>'
                     f'<div class="sop-pic"><svg viewBox="0 0 64 64" fill="none" stroke="currentColor" stroke-width="3.5" '
                     f'stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">{SOP_IC[ic]}</svg></div>'
                     f'<b>{html.escape(ttl)}</b><span>{html.escape(txt)}</span></div>')
    tips = "".join(f'<div class="sop-tip sop-tip-{j}">{ic24(ic, "ic", 2.2)}<span>{html.escape(tx)}</span></div>'
                   for j, (ic, tx) in enumerate(d["tips"]))
    art = ""
    if d.get("svg") in svgs:
        art = (f'<details class="eng line-art"><summary>原本的圖解</summary><div class="eng-body">{svgs[d["svg"]]}</div></details>')
    return (f'<div class="sop"><div class="sop-see">{ic24("warn", "ic", 2.2)}<span><b>你會看到：</b>{html.escape(d["see"])}</span>'
            f'<span class="sop-time">{ic24("clock", "ic", 2.2)}{html.escape(d["time"])}</span></div>'
            f'<div class="sop-steps">{"".join(cards)}</div><div class="sop-tips">{tips}</div>{art}</div>')


def photo_html(name, label, src):
    """現場照片（可選）：shots/<name>.png 存在就嵌入；不存在就什麼都不放（產品圖已經在頁上）。"""
    if src:
        return f'<figure class="photo"><img src="{src}" alt="{html.escape(label)}" loading="lazy"><figcaption>現場照片：{html.escape(label)}</figcaption></figure>'
    return ""


# ════════════════════════════════════════════════════════════════════
# 原廠產品圖（vendor_img/）＋ 疊在圖上的編號註解（SVG，不改原圖）
# ════════════════════════════════════════════════════════════════════
VENDOR = os.path.join(HERE, "vendor_img")
VENDOR_MAX = 400 * 1024
_vendor_cache = {}


def vendor_data(fn):
    """vendor_img/<fn> → data URI（離線可用）。超過 400 KB 先縮圖（PIL → ImageMagick convert → 原圖）。"""
    if fn in _vendor_cache:
        return _vendor_cache[fn]
    p = os.path.join(VENDOR, fn)
    with open(p, "rb") as f:
        data = f.read()
    mime = "image/png" if fn.lower().endswith(".png") else "image/jpeg"
    if len(data) > VENDOR_MAX:
        try:
            from PIL import Image
            im = Image.open(io.BytesIO(data))
            if im.width > 1100:
                im = im.resize((1100, round(im.height * 1100 / im.width)), Image.LANCZOS)
            buf = io.BytesIO()
            im.convert("RGB").save(buf, "JPEG", quality=85, optimize=True)
            data, mime = buf.getvalue(), "image/jpeg"
        except Exception:
            import shutil
            import subprocess
            import tempfile
            if shutil.which("convert"):
                with tempfile.TemporaryDirectory() as td:
                    out = os.path.join(td, "x.jpg")
                    subprocess.run(["convert", p, "-resize", "1100x>", "-quality", "85", out], check=False)
                    if os.path.isfile(out):
                        data, mime = open(out, "rb").read(), "image/jpeg"
    uri = f"data:{mime};base64," + base64.b64encode(data).decode()
    _vendor_cache[fn] = uri
    return uri


TONE = {"acc": "acc", "main": "main", "warn": "warn"}


def pimg_html(fig, extra_cls=""):
    """一張產品圖：依 crop 裁切顯示（CSS 位移，不改原檔）＋ SVG 疊加編號圈 / 框 / 引線（座標見 parts/devices.py 檔頭）。"""
    iw, ih = fig["size"]
    x0, y0, x1, y1 = fig["crop"]
    W, H = x1 - x0, y1 - y0
    k = W / fig["dw"]                       # 1 個頁面 px = k 個圖片 px → 編號圈在頁面上固定大小
    r, sw, fz = 25 * k, 4 * k, 30 * k
    img_style = (f"width:{iw / W * 100:.4f}%;left:{-x0 / W * 100:.4f}%;top:{-y0 / H * 100:.4f}%")
    parts, circles, seen = [], [], set()
    for n, x, y, lx, ly, tone, box in fig.get("marks", []):
        px, py, cx, cy = x / 100 * W, y / 100 * H, lx / 100 * W, ly / 100 * H
        t = TONE.get(tone, "main")
        if box:
            bw, bh = box[0] / 100 * W, box[1] / 100 * H
            dash = f' stroke-dasharray="{8 * k:.1f} {6 * k:.1f}"' if t == "warn" else ""
            parts.append(f'<rect class="pm-box pm-{t}" x="{px - bw / 2:.1f}" y="{py - bh / 2:.1f}" width="{bw:.1f}" height="{bh:.1f}" '
                         f'rx="{6 * k:.1f}" stroke-width="{sw:.1f}"{dash}/>')
            # 引線接到框邊（不壓住孔）
            ex = min(max(cx, px - bw / 2), px + bw / 2)
            ey = py - bh / 2 if cy < py - bh / 2 else (py + bh / 2 if cy > py + bh / 2 else cy)
        else:
            ex, ey = px, py
            parts.append(f'<circle class="pm-dot pm-{t}" cx="{px:.1f}" cy="{py:.1f}" r="{7 * k:.1f}"/>')
        parts.insert(0, f'<line class="pm-lead pm-{t}" x1="{cx:.1f}" y1="{cy:.1f}" x2="{ex:.1f}" y2="{ey:.1f}" stroke-width="{sw * .8:.1f}"/>')
        key = (n, round(cx), round(cy))
        if key not in seen:
            seen.add(key)
            circles.append(f'<g class="pm-n pm-{t}"><circle cx="{cx:.1f}" cy="{cy:.1f}" r="{r:.1f}" stroke-width="{sw * .75:.1f}"/>'
                           f'<text x="{cx:.1f}" y="{cy + fz * .36:.1f}" font-size="{fz:.1f}" text-anchor="middle">{n}</text></g>')
    svg = (f'<svg class="pimg-ov" viewBox="0 0 {W} {H}" preserveAspectRatio="none" aria-hidden="true">'
           + "".join(parts) + "".join(circles) + '</svg>')
    alt = html.escape(fig.get("cap", ""))
    return (f'<figure class="pimg{extra_cls}" style="--dw:{fig["dw"]}px">'
            f'<div class="pimg-box" style="aspect-ratio:{W}/{H}"><img src="{vendor_data(fig["img"])}" alt="{alt}" style="{img_style}">{svg}</div>'
            f'<figcaption>{alt}</figcaption></figure>')


# 線材辨識小圖（沒有官方圖的線用 icon；線條顏色 = currentColor）
CABLE_ICONS = {
    "rj45": '<rect x="18" y="22" width="44" height="40" rx="4"/><path d="M28 22v-8h24v8"/><path d="M26 44h28M30 52h20"/><path d="M40 62v14"/>',
    "usbc": '<rect x="16" y="30" width="48" height="20" rx="10"/><rect x="26" y="37" width="28" height="6" rx="3"/><path d="M40 50v26"/>',
    "ac": '<path d="M20 24h40l-6 30H26z"/><path d="M32 34v10M48 34v10M40 46v4"/><path d="M40 54v22"/>',
    "cl": '<path d="M14 28h52l-6 22H20z"/><circle cx="8" cy="39" r="4"/><circle cx="72" cy="39" r="4"/><path d="M24 36h32M26 43h28"/><path d="M40 50v26"/>',
    "hirose": '<circle cx="40" cy="36" r="22"/><circle cx="40" cy="36" r="14"/><circle cx="34" cy="31" r="2"/><circle cx="46" cy="31" r="2"/><circle cx="34" cy="41" r="2"/><circle cx="46" cy="41" r="2"/><path d="M40 58v18"/>',
    "console": '<rect x="10" y="26" width="26" height="22" rx="3"/><path d="M16 26v-6h14v6"/><rect x="50" y="30" width="22" height="14" rx="2"/><path d="M36 37h14"/>',
}


def cable_card(key):
    from devices import CABLES   # noqa: E402（parts/ 已在 sys.path）
    c = CABLES[key]
    if c.get("img"):
        fig = dict(img=c["img"], size=c["size"], crop=c["crop"], dw=200, marks=[])
        x0, y0, x1, y1 = c["crop"]
        W, H = x1 - x0, y1 - y0
        pic = (f'<div class="cab-pic"><div class="pimg-box" style="aspect-ratio:{W}/{H}"><img src="{vendor_data(c["img"])}" alt="{html.escape(c["name"])}" '
               f'style="width:{c["size"][0] / W * 100:.3f}%;left:{-x0 / W * 100:.3f}%;top:{-y0 / H * 100:.3f}%"></div></div>')
        del fig
    else:
        pic = (f'<div class="cab-pic cab-ic"><svg viewBox="0 0 80 80" fill="none" stroke="currentColor" stroke-width="4" '
               f'stroke-linecap="round" stroke-linejoin="round" role="img" aria-label="{html.escape(c["name"])}">{CABLE_ICONS[c["icon"]]}</svg></div>')
    lis = "".join(f"<li>{html.escape(t)}</li>" for t in c["lines"])
    return (f'<div class="cab-card">{pic}<div class="cab-txt"><b>{html.escape(c["name"])}</b><ul>{lis}</ul>'
            f'<small class="src">{html.escape(c["src"])}</small></div></div>')


CARE_ICONS = {
    "esd": '<path d="M13 2 4 14h7l-1 8 9-12h-7z"/>',
    "stop": '<rect x="5" y="5" width="14" height="14" rx="2"/>',
    "hand": '<path d="M7 11V5a1.5 1.5 0 0 1 3 0v5M10 10V4a1.5 1.5 0 0 1 3 0v6M13 10V5a1.5 1.5 0 0 1 3 0v6M16 10V8a1.5 1.5 0 0 1 3 0v6c0 4-3 7-7 7s-6-2-7-5l-2-4a1.5 1.5 0 0 1 2.6-1.5L7 13"/>',
    "qsfp": '<rect x="3" y="7" width="12" height="10" rx="1.5"/><path d="M15 12h6M18 9a3 3 0 0 1 0 6"/>',
    "bend": '<path d="M4 20V12a8 8 0 0 1 8-8h8"/><path d="M4 20h4M16 4v4"/>',
    "power": '<path d="M12 3v8"/><path d="M6.5 7.5a7 7 0 1 0 11 0"/>',
    "sfp": '<rect x="3" y="8" width="18" height="8" rx="1"/><path d="M7 12h6"/>',
}
TIP_ICONS = {
    "warn": '<rect x="5" y="11" width="14" height="10" rx="2"/><path d="M8 11V7a4 4 0 0 1 8 0v4"/>',
    "acc": '<path d="M9 18h6M10 22h4M12 2a7 7 0 0 0-4 12.7V17h8v-2.3A7 7 0 0 0 12 2z"/>',
    "info": '<circle cx="12" cy="12" r="9"/><path d="M12 8h.01M11 12h1v5h1"/>',
}


def _ic(path, cls="ic"):
    return (f'<svg class="{cls}" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" '
            f'stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">{path}</svg>')


def device_html(key, shot_src):
    """{{DEVICE:key}}：左 7 欄 = 產品圖＋註解（＋現場照片），右 5 欄 = 每個編號的說明卡＋給工程師。"""
    from devices import DEVICES
    d = DEVICES[key]
    big = [f for f in d["figs"] if not f.get("thumb")]
    thumbs = [f for f in d["figs"] if f.get("thumb")]
    figs = "".join(pimg_html(f) for f in big)
    if thumbs:
        figs += '<div class="pimg-thumbs">' + "".join(pimg_html(f, " thumb") for f in thumbs) + '</div>'
    photo = shot_src(d["photo"]) if d.get("photo") else ""
    if photo:
        figs += f'<figure class="photo site"><img src="{photo}" alt="現場照片" loading="lazy"><figcaption>現場照片</figcaption></figure>'
    tips = "".join(f'<div class="dtip dtip-{k}">{_ic(TIP_ICONS[k])}<span>{html.escape(t)}</span></div>' for k, t in d["tips"])
    cards = []
    for it in d["items"]:
        rows = []
        for lab, f in (("線", "cable"), ("接到", "to"), ("燈", "led")):
            if it.get(f):
                rows.append(f'<span class="di-{f}"><i>{lab}</i>{html.escape(it[f])}</span>')
        cards.append(f'<div class="dcard dcard-{it.get("tone", "main")}"><span class="dnum">{it["n"]}</span>'
                     f'<span class="dbody"><b>{html.escape(it["name"])}</b>{"".join(rows)}</span></div>')
    eng = (f'<details class="eng"><summary>給工程師：系統名稱對照</summary><div class="eng-body">{d["eng"]}</div></details>'
           if d.get("eng") else "")
    return (f'<div class="dev"><div class="dev-left"><div class="dev-figs">{figs}</div>'
            f'<p class="src dev-src">{html.escape(d["src"])}</p><div class="dev-tips">{tips}</div></div>'
            f'<div class="dev-right"><div class="dcards">{"".join(cards)}</div>{eng}</div></div>')


def devcare_html(key, svgs):
    """{{DEVCARE:key}}：插拔注意 ＋ 看到這個狀況 → 先檢查這個孔 / 燈 ＋ 線材辨識（每種線一張小圖）。"""
    from devices import DEVICES, CARE_COMMON
    d = DEVICES[key]
    care = "".join(f'<li>{_ic(CARE_ICONS[k])}<span>{t}</span></li>' for k, t in list(d.get("care", [])) + CARE_COMMON)
    rows = []
    for see, chk, link in d.get("trouble", []):
        go = f'<a class="go" href="{href_any(link)}">看步驟 ›</a>' if link else ""
        rows.append(f'<tr><td><b>{html.escape(see)}</b></td><td>{html.escape(chk)}</td><td>{go}</td></tr>')
    cab = "".join(cable_card(c) for c in d.get("cables", []))
    extra = ""
    if d.get("extra_svg") and d["extra_svg"] in svgs:
        extra = f'<details class="eng line-art"><summary>線稿：PoE 網卡位置（沒有官方照片，示意）</summary><div class="eng-body">{svgs[d["extra_svg"]]}</div></details>'
    return (f'<div class="care"><div class="care-do"><h3>插拔注意</h3><ul class="care-list">{care}</ul></div>'
            f'<div class="care-trb"><h3>看到這個狀況 → 先檢查</h3><table class="tbl trb"><thead><tr><th>你看到</th><th>先檢查這個孔 / 燈</th><th></th></tr></thead>'
            f'<tbody>{"".join(rows)}</tbody></table>{extra}</div>'
            f'<div class="care-cab"><h3>線材辨識</h3><div class="cab-grid">{cab}</div></div></div>')


def check_links(t):
    """所有 href="#id" 都要找得到 id；找不到 → 回傳清單（build 失敗）。"""
    ids = set(re.findall(r'\sid="([^"]+)"', t))
    bad = sorted({h for h in re.findall(r'href="#([^"]+)"', t) if h not in ids and not h.startswith(("co-",))})
    return bad


# ── 兩本手冊互相連結 ─────────────────────────────────────────────
_book_idx = {}


def book_index(key):
    """某本手冊模板的「頁 / 元素 id → (章號, 章名)」：含自動產生的章節首頁 ch-N、代碼列 code-Xnn、頁內 id。"""
    if key in _book_idx:
        return _book_idx[key]
    t = read(os.path.join(HERE, BOOKS[key]["template"]))
    idx = {}
    for m in SEC_RE.finditer(t):
        a, inner = m.group(1), m.group(2)
        ch, title = attr(a, "data-ch"), html.unescape(attr(a, "data-title"))
        if attr(a, "id"):
            idx[attr(a, "id")] = (ch, title)
        if ch and ch not in ("1", "⌂") and not attr(a, "data-raw") and not attr(a, "data-nav"):
            idx.setdefault(f"ch-{ch}", (ch, title))
        for cm in re.finditer(r"\{\{CODES:([A-Z0-9,-]+)\}\}", inner):
            for code in pick_codes(cm.group(1)):
                idx.setdefault(f"code-{code}", (ch, title))
        for im in re.finditer(r'\sid="([^"]+)"', inner):
            idx.setdefault(im.group(1), (ch, title))
    _book_idx[key] = idx
    return idx


def book_href(key, sid):
    """另一本手冊的連結（檔名 URL 編碼，離線開檔也能跳到那一頁）；同一本就是 #id。"""
    from urllib.parse import quote
    return f"#{sid}" if key == BOOK_KEY else f"{quote(BOOKS[key]['file'])}#{sid}"


def href_any(sid):
    """設備頁資料（devices.py）只寫頁 id：本書有 → "#id"；只在另一本有 → "@另一本#id"（build 時換成檔名）。"""
    if sid in book_index(BOOK_KEY):
        return f"#{sid}"
    for key in BOOKS:
        if key != BOOK_KEY and sid in book_index(key):
            return f"@{key}#{sid}"
    return f"#{sid}"          # 都沒有 → check_links 會報錯


def resolve_xrefs(t, bad):
    """{{XREF:mt:頁id}} / {{XREF:mt:頁id|文字}} → 「《維修保養手冊》第 N 章「章名」」連結；{{CHREF:頁id}} → 本書「第 N 章「章名」」；
    href="@mt#頁id" / href="@op#頁id" → 另一本的檔名。找不到的頁 id 放進 bad（build 失敗）。"""
    def xref(m):
        key, sid, txt = m.group(1), m.group(2), m.group(3)
        ch, title = book_index(key).get(sid, (None, None))
        if ch is None:
            bad.append(f"{key}:{sid}")
            return ""
        label = txt or (f"《{BOOKS[key]['title']}》第 {ch} 章「{title}」" if key != BOOK_KEY else f"第 {ch} 章「{title}」")
        cls = "xref" if key != BOOK_KEY else "chref"
        return f'<a class="{cls}" href="{book_href(key, sid)}">{html.escape(label)}</a>'

    t = re.sub(r"\{\{XREF:(op|mt):([A-Za-z0-9_-]+)(?:\|([^}]*))?\}\}", xref, t)
    t = re.sub(r"\{\{CHREF:([A-Za-z0-9_-]+)(?:\|([^}]*))?\}\}", lambda m: xref(re.match(
        r"(op|mt):([^|]*)\|?(.*)", f"{BOOK_KEY}:{m.group(1)}|{m.group(2) or ''}")), t)

    def href(m):
        key, sid = m.group(1), m.group(2)
        if sid not in book_index(key):
            bad.append(f"{key}:{sid}")
        return f'href="{book_href(key, sid)}"'

    return re.sub(r'href="@(op|mt)#([^"]+)"', href, t)


def read(path, default=""):
    try:
        with open(path, encoding="utf-8") as f:
            return f.read()
    except OSError:
        return default


def img_bytes(folder, name, quality=84, max_w=2400):
    """回傳 (mime, bytes)；找不到回 None。PNG 轉 JPEG 縮小檔案（有 PIL 時）。
    沒有 <name>.png 但有 <name>.jpg（已壓好的截圖，例如從舊版手冊取回的）→ 原檔照用，不再重壓。"""
    p = os.path.join(folder, name + ".png")
    if not os.path.isfile(p):
        j = os.path.join(folder, name + ".jpg")
        if os.path.isfile(j):
            with open(j, "rb") as f:
                return "image/jpeg", f.read()
        return None
    try:
        from PIL import Image
        im = Image.open(p).convert("RGB")
        if im.width > max_w:
            im = im.resize((max_w, round(im.height * max_w / im.width)), Image.LANCZOS)
        buf = io.BytesIO()
        im.save(buf, "JPEG", quality=quality, optimize=True, progressive=True)
        return "image/jpeg", buf.getvalue()
    except Exception:
        with open(p, "rb") as f:
            return "image/png", f.read()


def img_data(folder, name):
    r = img_bytes(folder, name)
    return "" if r is None else f"data:{r[0]};base64," + base64.b64encode(r[1]).decode()


def load_svgs():
    d = os.path.join(PARTS, "svg")
    out = {}
    if os.path.isdir(d):
        for fn in os.listdir(d):
            if fn.endswith(".svg"):
                s = read(os.path.join(d, fn))
                s = re.sub(r"<\?xml[^>]*\?>\s*", "", s)
                s = re.sub(r"<!DOCTYPE[^>]*>\s*", "", s)
                out[fn[:-4]] = s.strip()
    return out


def load_callouts():
    try:
        return json.loads(read(os.path.join(PARTS, "callouts.json"), "{}"))
    except json.JSONDecodeError as e:
        print(f"警告：callouts.json 格式錯誤（{e}），截圖不加標註")
        return {}


def circ(n):
    return CIRCLED[n] if 0 <= n < len(CIRCLED) else str(n)


def shot_html(name, src, info):
    """截圖 + ①–⑧ 標註框 + 標註說明 + 操作步驟。src = 圖片 URL（data: 或 /_blob/）。"""
    title = html.escape(info.get("title", name))
    nav = info.get("nav", "")
    cos = info.get("callouts", [])
    boxes = []
    for c in cos:
        style = (f"left:{c['x'] * 100:.2f}%;top:{c['y'] * 100:.2f}%;"
                 f"width:{c['w'] * 100:.2f}%;height:{c['h'] * 100:.2f}%")
        boxes.append(f'<a class="co" style="{style}" href="#co-{name}-{c["n"]}" '
                     f'title="{html.escape(c["label"])}"><b>{c["n"]}</b></a>')
    legend = "".join(
        f'<li id="co-{name}-{c["n"]}" data-n="{c["n"]}"><b>{html.escape(c["label"])}</b>'
        f'<span>{html.escape(c.get("desc", ""))}</span></li>' for c in cos)
    steps = info.get("steps", [])
    steps_html = ""
    if steps:
        lis = []
        for s in steps:
            refs = "".join(f'<a class="ref" href="#co-{name}-{r}">{circ(r)}</a>' for r in s.get("ref", []))
            lis.append(f'<li><div class="step-text">{html.escape(s["text"])} {refs}</div></li>')
        steps_html = f'<div class="shot-steps"><div class="mini-h">操作步驟</div><ol class="steps compact">{"".join(lis)}</ol></div>'
    img = (f'<img src="{src}" alt="{title}畫面" loading="lazy">' if src
           else f'<div class="shot-missing">缺截圖：{html.escape(name)}.png</div>')
    cap = f'<b>{title}</b>' + (f'　<span class="nav-path">{html.escape(nav)}</span>' if nav else "")
    return (f'<div class="shot-grid"><figure class="shot" id="shot-{name}"><div class="shot-wrap">{img}{"".join(boxes)}</div>'
            f'<figcaption>{cap}</figcaption></figure>'
            + (f'<div class="shot-side"><ol class="legend">{legend}</ol>{steps_html}</div>' if cos or steps_html else "")
            + '</div>')


def pick_codes(spec):
    """spec = "S" / "T" / "P01-P05" / 逗號清單 "H,P12,C01"（前綴、範圍、單一代碼可混用）→ 依 CODES 順序的代碼清單。"""
    def one(part):
        if "-" in part:
            lo, hi = part.split("-")
            return lambda c: lo <= c <= hi
        return lambda c: c.startswith(part)
    tests = [one(p) for p in spec.split(",") if p]
    return [c[0] for c in CODES if any(f(c[0]) for f in tests)]


def codes_html(spec):
    """spec = "S" / "T" / "P01-P05" / "H,P12,C01"（前綴、代碼範圍或逗號清單）→ 一張故障排除表。"""
    want = set(pick_codes(spec))
    rows = []
    for code, see, auto, todo, kind, *mt_todo in CODES:
        if code not in want:
            continue
        if BOOK_KEY == "mt" and mt_todo:
            todo = mt_todo[0]
        link = CODE_SEE.get(code)
        tail = (f"（{BOOKS[link[1:3]]['title']}）" if link and link.startswith("@") and not link.startswith(f"@{BOOK_KEY}#")
                else "")
        more = f' <a class="see" href="{href_of(link)}">看步驟{tail} ›</a>' if link else ""
        rows.append(
            f'<tr class="code-row" id="code-{code}"><td><span class="tag {kind}">{code}</span></td>'
            f'<td><b>{html.escape(see)}</b></td><td>{html.escape(auto)}</td>'
            f'<td>{html.escape(todo)}{more}</td></tr>')
    legend = ('<div class="code-legend"><span><i class="tag op"></i>黃：操作員照步驟處理</span>'
              '<span><i class="tag eng"></i>紅：找維修工程師（畫面上是黃代碼＋紅框、寫「需要工程師」）</span><span><i class="tag auto"></i>藍：系統已自動處理，看一下就好</span></div>')
    return (f'<div class="tbl-wrap"><table class="tbl codes"><thead><tr><th>代碼</th><th>你看到</th>'
            f'<th>系統會自動</th><th>先做這個</th></tr></thead><tbody>{"".join(rows)}</tbody></table></div>{legend}')


SEC_RE = re.compile(r'<section class="page(?: [^"]*)?"([^>]*)>(.*?)</section>', re.S)   # build 後 class 會多 page-<類型>


def attr(attrs, name):
    m = re.search(rf'\s{name}="([^"]*)"', attrs)
    return m.group(1) if m else ""


def page_type(attrs, inner=""):
    """頁面類型（給版型套用）：cover / nav / chapter / device / device-care / sop / table / 3d / shot / diagram / text。
    模板可用 data-type 指定；沒指定就依內容推定。"""
    dt = attr(attrs, "data-type")
    if dt:
        return dt
    if attr(attrs, "data-raw") == "cover":
        return "cover"
    if attr(attrs, "data-nav"):
        return "nav"
    if "three-box" in inner:
        return "3d"
    if 'class="tbl codes"' in inner:
        return "table"
    if 'class="shot-grid' in inner:
        return "shot"
    if 'figure class="diagram"' in inner:
        return "diagram"
    return "text"


def wrap_slides(body):
    """每個 section.page 包成 1920×1080 的 .stage。
    頁首 112 px：深色章號塊 ＋ 章名小字 ＋ 頁標題（40 px / 900）＋ 右邊「回導覽」外框鈕；
    頁尾 72 px：書名・章名 ＋ 頁碼 ＋ 上一頁 / 下一頁 52 px 鈕（下一頁深色實心）。封面、章節首頁不加。"""
    secs = list(SEC_RE.finditer(body))
    total = len(secs)
    out, last = [], 0
    for n, m in enumerate(secs, 1):
        attrs, inner = m.group(1), m.group(2)
        out.append(body[last:m.start()])
        last = m.end()
        raw = attr(attrs, "data-raw")
        if raw == "cover":
            stage = f'<div class="stage cover-stage">{inner}</div>'
        elif raw == "chapter":
            stage = f'<div class="stage chapter-stage">{inner}</div>'
        else:
            ch, title, sub = attr(attrs, "data-ch"), attr(attrs, "data-title"), attr(attrs, "data-sub")
            if attr(attrs, "data-nav"):
                head = (f'<header class="page-head nav-head"><span class="page-no">{ic24("home", "ic", 2.4)}</span>'
                        f'<div class="ttl"><h2>{title}</h2><span class="page-ch">{sub}</span></div>'
                        f'<label class="nav-search"><span class="sr">搜尋手冊或輸入代碼</span>'
                        f'<input id="nav-q" type="search" placeholder="搜尋手冊 或 輸入代碼 P05" autocomplete="off"></label></header>')
            else:
                head = (f'<header class="page-head"><span class="page-no">{ch}</span><div class="ttl">'
                        f'<span class="page-ch">{title}</span><h2>{sub or title}</h2></div>'
                        f'<a class="to-nav" href="#sec-nav" title="回導覽（Home 鍵）">{ic24("home")}回導覽</a></header>')
            foot = (f'<footer class="slide-foot"><span>{BOOK_NAME}</span><span>・</span><span>{"導覽" if attr(attrs, "data-nav") else f"{ch}. {title}"}</span>'
                    f'<span class="sp"></span><span class="pg">{n} / {total}</span>'
                    f'<button type="button" class="pg-btn pg-prev" aria-label="上一頁">{ic24("prev")}</button>'
                    f'<button type="button" class="pg-btn pg-next" aria-label="下一頁">{ic24("next")}</button></footer>')
            stage = f'<div class="stage">{head}{inner}{foot}</div>'
        out.append(f'<section class="page page-{page_type(attrs, inner)}"{attrs}>{stage}</section>')
    out.append(body[last:])
    return "".join(out)


def toc_html(body):
    out = ['<nav id="toc" aria-label="目錄"><div class="toc-title">目錄</div>']
    seen = set()
    for m in SEC_RE.finditer(body):
        attrs = m.group(1)
        sid, ch, title, sub = attr(attrs, "id"), attr(attrs, "data-ch"), attr(attrs, "data-title"), attr(attrs, "data-sub")
        if ch not in seen:
            seen.add(ch)
            no = ch or "·"
            out.append(f'<a href="#{sid}" class="toc-l1"><span class="toc-no">{no}</span>{html.escape(html.unescape(title))}</a>')
        elif sub:
            out.append(f'<a href="#{sid}" class="toc-l2">{html.escape(html.unescape(sub))}</a>')
    out.append('</nav>')  # 「⤒ 回頂端」由 manual.js 自動補
    return "\n".join(out)


def render_body(template, svgs, callouts, shot_src, missing, bad=None):
    """把 {{SVG:x}} {{SHOT:x}} {{CODES:x}} {{CHANGES}} {{VERSION}} {{XREF:…}} 換成內容，再把每頁包成 16:9 stage。
    bad：另一本手冊的連結找不到頁時放進來（None = 不收集）。"""
    def svg_sub(m):
        s = svgs.get(m.group(1))
        if s is None:
            missing.append(m.group(1) + ".svg")
            return f'<div class="shot-missing">缺圖：{m.group(1)}.svg</div>'
        return s

    def shot_sub(m):
        name = m.group(1)
        src = shot_src(name)
        if not src:
            missing.append(name + ".png")
        return shot_html(name, src, callouts.get(name, {}))

    def photo_sub(m):
        return photo_html(m.group(1), m.group(2), shot_src(m.group(1)))

    t = template.replace("{{NAV}}", nav_html(template)).replace("{{CHAPTERS}}", chapters_html(template))
    t = add_chapter_covers(t)
    t = re.sub(r"\{\{SOP:([a-z0-9]+)\}\}", lambda m: sop_html(m.group(1), svgs), t)
    t = re.sub(r"\{\{SVG:([A-Za-z0-9_]+)\}\}", svg_sub, t)
    t = re.sub(r"\{\{SHOT:([A-Za-z0-9_]+)\}\}", shot_sub, t)
    t = re.sub(r"\{\{PHOTO:([A-Za-z0-9_]+)\|([^}]*)\}\}", photo_sub, t)
    t = re.sub(r"\{\{DEVICE:([a-z0-9]+)\}\}", lambda m: device_html(m.group(1), shot_src), t)
    t = re.sub(r"\{\{DEVCARE:([a-z0-9]+)\}\}", lambda m: devcare_html(m.group(1), svgs), t)
    if "{{CABLES:all}}" in t:
        from devices import CABLES
        t = t.replace("{{CABLES:all}}", '<div class="cab-grid all">' + "".join(cable_card(k) for k in CABLES) + '</div>')
    t = re.sub(r"\{\{CODES:([A-Z0-9,-]+)\}\}", lambda m: codes_html(m.group(1)), t)
    if "{{CAMTABLE}}" in t:
        t = t.replace("{{CAMTABLE}}", cam_table_html())
    if "{{CAMJSON}}" in t:
        t = t.replace("{{CAMJSON}}", cam_json_attr())
    t = re.sub(r"\{\{NETIP:([A-Za-z0-9_:,-]+)\}\}", lambda m: net_ip_html(m.group(1)), t)
    cut = CHANGES.index('<div class="card"><b>2026-12-05')   # 一頁放不下：12-06 一頁、12-05 一頁
    t = t.replace("{{CHANGES_1208_OP}}", CHANGES_1208_OP).replace("{{CHANGES_OP_OLD}}", CHANGES_OP_OLD)
    t = t.replace("{{CHANGES_1208}}", CHANGES_1208)
    t = t.replace("{{CHANGES}}", CHANGES[:cut]).replace("{{CHANGES_OLD}}", CHANGES[cut:])
    t = t.replace("{{VERSION}}", datetime.date.today().strftime("%Y-%m-%d"))
    t = t.replace("{{SWVER}}", SW_VER).replace("{{EDITDATE}}", EDIT_DATE)
    t = resolve_xrefs(t, [] if bad is None else bad)
    return wrap_slides(t)


def dedupe_svg_ids(t):
    """同一張 SVG 內嵌兩次（封面 + 第 3 章）時 id 會重複 → 第二次起的 id / url(#) / href 加尾碼。"""
    seen = {}

    def fix(m):
        svg = m.group(0)
        ids = re.findall(r'\sid="([^"]+)"', svg)
        key = tuple(ids)
        if not ids:
            return svg
        k = seen.get(key, 0)
        seen[key] = k + 1
        if k == 0:
            return svg
        for i in ids:
            svg = re.sub(rf'(\sid="){re.escape(i)}"', rf'\g<1>{i}-{k}"', svg)
            svg = svg.replace(f"url(#{i})", f"url(#{i}-{k})").replace(f'href="#{i}"', f'href="#{i}-{k}"')
        return svg

    return re.sub(r"<svg\b.*?</svg>", fix, t, flags=re.S)


# 兩本共用的樣式與程式（book.css = 2026-12-08 拆書新增：對象標籤、跨書連結、檢查表）
CSS_FILES = ("manual.css", os.path.join("svg", "svg.css"), "content.css", "deck.css", "device.css", "design.css", "book.css")
JS_FILES = ("manual.js", "deck.js", "three_pages.js")


def use_book(key, **cfg):
    """切換目前要產生的書（build_maintenance.py 用）：BOOK_KEY、頁尾書名、導覽卡、症狀、醒目章。"""
    g = globals()
    g["BOOK_KEY"] = key
    g["BOOK_NAME"] = "CF-AOI " + BOOKS[key]["title"]
    for k, v in cfg.items():
        if k not in ("NAV_TASKS", "SYMPTOMS", "HOT_CH", "CH_LEAD", "CODE_SEE"):
            raise KeyError(k)
        g[k] = v


def build(template_name, out, shots):
    """產生一本手冊（單一 HTML）。shots = 截圖資料夾（<名稱>.png / .jpg）。回傳 0 成功、1 有斷掉的連結（不輸出）。"""
    t = read(os.path.join(HERE, template_name))
    svgs, callouts, missing, xbad = load_svgs(), load_callouts(), [], []
    t = render_body(t, svgs, callouts, lambda n: img_data(shots, n), missing, xbad)
    t = dedupe_svg_ids(t)
    css = "\n".join(read(os.path.join(PARTS, f)) for f in CSS_FILES)
    t = t.replace("{{CSS}}", css)
    t = t.replace("{{TOOLBAR}}", read(os.path.join(PARTS, "toolbar.html")))
    js = "\n".join(read(os.path.join(PARTS, f)) for f in JS_FILES)
    t = t.replace("{{JS}}", js.replace("</script", "<\\/script"))
    t = t.replace("{{TOC}}", toc_html(t))
    t = t.replace("{{PAGECOUNT}}", str(len(SEC_RE.findall(t))))
    # three.js：內嵌 vendor 檔（離線可用、不連 CDN）；找不到檔就留空 → 3D 頁自動改顯示 SVG 平面圖
    if "{{THREE_LIB}}" in t:
        three = read(os.path.join(HERE, "vendor", THREE_FILE))
        if not three:
            missing.append(f"vendor/{THREE_FILE}（3D 頁改顯示平面圖）")
        lic = read(os.path.join(HERE, "vendor", "LICENSE-three.js.txt"))
        lic = lic.split("-" * 20)[-1].strip().lstrip("-").strip()   # 只留 MIT 全文
        t = t.replace("{{THREE_LICENSE}}", lic.replace("</script", "<\\/script"))
        t = t.replace("{{THREE_LIB}}", three.replace("</script", "<\\/script"))
    bad = check_links(t)
    if bad or xbad:
        print("錯誤：這些連結找不到對應的頁 / 元素（導覽、目錄、症狀表、跨書連結要指到存在的頁）："
              + "、".join(bad + sorted(set(xbad))))
        return 1
    left = sorted(set(re.findall(r"\{\{[A-Z_]+(?::[^}]*)?\}\}", t)))
    if left:
        print("錯誤：還有沒換掉的佔位：" + "、".join(left))
        return 1
    with open(out, "w", encoding="utf-8", newline="\n") as f:
        f.write(t)
    print(f"完成 → {out}（{os.path.getsize(out) / 1e6:.2f} MB，{len(SEC_RE.findall(t))} 頁）"
          + (f"；缺：{', '.join(missing)}" if missing else ""))
    return 0


def main():
    if len(sys.argv) < 2:
        print(__doc__)
        return 2
    shots = sys.argv[1]
    out = sys.argv[2] if len(sys.argv) > 2 else os.path.join(HERE, BOOKS["op"]["file"])
    return build(BOOKS["op"]["template"], out, shots)


if __name__ == "__main__":
    sys.exit(main())
