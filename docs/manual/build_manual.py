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

CODES = [
    # 代碼, 你看到, 系統會自動, 你要做的, 類別(auto/op/eng)
    ("S01", "小助手不能用（異常卡）", "不影響生產；問答暫停，網路健檢 / 幫我修照常", "先跑網路健檢 → 系統狀態看兩台 Spark 綠燈 → 仍不行收診斷包", "op"),
    ("S02", "小助手知識庫版本不對（異常卡）", "不影響生產；回答可能是舊資料", "請工程師更新 Spark 上的知識庫", "eng"),
    ("S03", "小助手知識庫備份太舊（異常卡）", "不影響生產", "請工程師檢查知識庫自動備份", "eng"),
    ("S11", "掃描時一台 Grab 的相機全部沒有", "列出是哪台 Grab 沒回應", "系統狀態看該 Grab → 重新啟動 → 30 秒後再掃；仍不行查主機電源與網路線", "op"),
    ("S12", "掃描少了幾台相機", "格子標出沒掃到的編號", "電源燈 → 網路線兩端燈號 → 換線 / 換交換機右區另一個孔 → 再掃；燈都亮仍沒有 → 換一台相機試", "op"),
    ("S13", "新相機的位址不在本機網段", "套用時自動改成正確位址（IP）", "直接綁定、套用", "auto"),
    ("S04", "名稱或位址（IP）撞到別台", "擋下，指出撞到哪台", "先把那台改到別的編號或暫時位址（例 .101）", "op"),
    ("S05", "相機取像中不能改", "擋下", "確認沒在跑片 → 「暫停這台 Grab 並設定」（設完自動恢復）", "op"),
    ("S06", "Spark 負載超過 100%", "標紅、算出掃描完要多久才出完", "「依負載自動平衡」或手動搬幾台；仍超過 → 降級或加 Spark", "op"),
    ("S08", "送圖設定套用了但沒生效", "提醒要重啟哪台 Grab", "系統狀態把該 Grab「重新啟動」", "op"),
    ("T01", "沒有原圖 / 有缺張", "列出缺哪幾台；中間缺張的台這輪不參與", "開存原圖 → 再跑一片", "op"),
    ("T02", "自動調整：影像太暗", "這台略過", "查光源、曝光 → 重調這台", "op"),
    ("T03", "自動調整：找不到晶片", "這台略過", "查對焦、視野、鏡頭蓋", "op"),
    ("T04", "自動調整：雜訊太多", "下一片自動重調", "擦鏡頭、查光源閃爍、玻璃表面", "op"),
    ("T05", "某顆晶片點數收斂不了", "轉「要人看」", "檢查修正：手動門檻拉到 20 顆以下，或縮框避開邊緣", "op"),
    ("T06", "連續 3 次不 OK", "轉「要人看」", "先排除硬體 → 手動門檻，或略過這台並回報", "op"),
    ("T07", "找不到可用的對位 Mark", "列出候選與不能用的原因", "先調亮度 → 換一段找 / 手動框選 → 或這台不對位", "op"),
    ("T08", "自動調整中 Spark 斷線", "它負責的台標「沒結果」，本輪照常結束", "Spark 恢復後按「重調未完成的台」", "auto"),
    ("P01", "Grab / Spark 離線", "連續 2 次沒回應才判離線；自動三項檢查；恢復後重送配方才回就緒", "照卡片步驟（依離線種類不同）；等不及 → 降級運轉", "op"),
    ("P02", "相機開不起來 / 被其他程式佔用", "這片不取像，回報上位機原因（少哪台 / 被佔用）", "掃描找少的台查線；被佔用 → 關掉一鍵取像 / pylon Viewer；急 → 降級停用缺的相機", "op"),
    ("P03", "取像中某台相機斷線", "其他台照常，這台這片回報「待確認」", "查那台電源與網路線；反覆斷 → 收診斷包", "op"),
    ("P04", "某台對位找不到 Mark", "這台用原位置檢測，這片回報「待確認」", "看現場圖 → 重新定位 / 清潔；連續失敗 → 重選 Mark", "op"),
    ("P05", "這片有缺張", "這台這片回報「待確認」；下一片正常自動解除", "偶爾不用處理；每片都缺 → 查網路線 / 換交換機右區另一個孔", "auto"),
    ("P06", "某台缺陷爆量（單張達配方爆點門檻，預設 1000）", "這片判 NG（不會當 PASS）", "剛換型號 → 重新自動調整；否則查鏡頭髒污、光源", "op"),
    ("P07", "配方載入被拒", "保留上一個配方，這片不跑，回報原因", "確認配方名 → 重新套用自動調整結果；仍拒 → 收診斷包", "eng"),
    ("P08", "取不到檢測結果", "回報上位機「結果取得失敗」（不會當 0 缺陷）", "看 Spark 是否斷線；恢復後請上位機重送這片", "eng"),
    ("P09", "上位機問「就緒」：未就緒", "主控台顯示原因", "照原因處理（某台未連線 / 診斷模式中 / 剛恢復正在重送配方）", "op"),
    ("P10", "Spark 重新啟動過", "自動重送目前配方", "不用處理；一天多次 → 收診斷包", "auto"),
    ("P11", "候選點異常多（提醒）", "只提醒，這片結果照常回報上位機（不改判）", "剛換型號 → 確認晶片間距（Pitch）/ 對位；沒換 → 查鏡頭、光源、玻璃放置；連續多片 → 收診斷包", "op"),
]

# 代碼 → 相關章節（故障排除表「詳見」欄）
CODE_SEE = {"S01": "sec-assist", "P01": "sec-offline", "P02": "sec-safety", "S06": "sub-setup-2", "S08": "sub-setup-2",
            "S11": "sub-setup-1", "S12": "sub-setup-1", "S13": "sub-setup-1", "S04": "sub-setup-1", "S05": "sub-setup-1",
            "T07": "sec-autotune", "T08": "sec-autotune", "T05": "sub-autotune-state", "T06": "sub-autotune-state",
            "P09": "sec-power"}
GROUPS = [("S", "S　裝機設定・小助手", "S01–S03 小助手異常卡；S04–S13 掃描、綁定、分配時"),
          ("T", "T　換型號（自動調整）", "存原圖、自動調整、檢查修正時"),
          ("P", "P　生產", "上位機送料、取像、檢測時")]

CHANGES = """
<div class="card"><b>2026-12-06（看得懂實體孔）</b>
<ul>
<li>新增「導覽」頁（封面後第一頁）：依要做的事 / 症狀一點就跳；每頁右上「⌂ 回導覽」，Home 鍵也回導覽。</li>
<li>新增第 5 章「認識機器背面」：DGX Spark、上 / 下 Grab、HPE 5945 正面與背面、Control 電腦、上排 / 下排相機，背板依原廠官方文件重畫，圖下註明來源；加「讓網口燈閃」找孔 SOP、現場照片框。</li>
<li>網路圖、接線頁、3D 頁改用實體位置（例：Spark 背面左 QSFP、網卡印 1 的孔、交換機右區），系統名稱移到「給工程師」摺疊區。</li>
<li>交換機：右區小孔相機哪個孔都可以；在右區裡換孔不算錯。</li>
<li>小助手改為只在 spark-03 一台載入模型（約 5 分鐘，第一次約 18 分鐘）；spark-02 放同一份當備援。</li>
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
<li><b>不會再把可疑的片回報成 PASS</b>：Spark 取不到結果 → 回「結果取得失敗」；缺張 / 對位失敗 / 取像中斷線的台列入「未檢 CCD」；預熱失敗不會再假裝開始取像；相機開不起來時載入配方就回失敗並寫明原因。</li>
<li><b>CF_GET_RESULT 只回這一片</b>（原本會混入所有歷史結果夾）。</li>
<li><b>主控台異常中心</b>：S / T / P 代碼、四段式異常卡、即時紀錄、按鈕直接處理。</li>
<li><b>主機離線即時回報</b>：連續 2 次沒回應判離線、三項自動檢查判斷原因、恢復後先重送配方才回就緒；Control 開機時就連不上的主機也會開卡。</li>
<li><b>裝機設定</b>：⓪ 主機與網路（網口、連線測試、試套用 IP 120 秒自動還原）、① 相機 IP 與綁定（Basler + iPORT 一次掃）、② 運算分配與預估負載、③ 自動調整。</li>
<li><b>降級運轉</b>：停用相機、改由一台 Spark 算、改用一台 Grab（先檢查再切、恢復要人按）。</li>
<li><b>兩台 Grab 同時控制</b>（ExtraGrabNodes）；兩台 Spark 送配方修正。</li>
<li><b>Grab</b>：預熱失敗不留殘狀態、錯誤附原因（台數不足 / 開啟失敗 / 被佔用 / 連不上 Spark）、每片取像報告；eBUS 模式停止時卡住的問題修正（實機連跑 5 輪正常）。</li>
<li><b>自動調整</b>：原因改白話、「連續 3 次轉人員確認」正常觸發、單台出錯不影響整輪、缺張不再算轉檔失敗、可選舊的一片。</li>
<li>系統狀態頁加「停止 / 啟動」；相機工作台「去檢查接線」修正；左側選單加「操作手冊」。</li>
<li>Control UI 對比度提升、負載改即時估算、各 Grab 只送自己相機白名單。</li>
</ul></div>
"""

CIRCLED = "⓪①②③④⑤⑥⑦⑧⑨⑩"

# ── 導覽頁（{{NAV}}）：依「我現在要做什麼」分組的大卡片。目標用頁 id（#頁名），build 時檢查一定存在。
#    章節列（{{CHAPTERS}}）由 manual_template.html 的 data-ch 自動產生 → 新增章節導覽與目錄頁自動帶入。
NAV_TASKS = [
    # (圖示, 一行字, 一句提示, 目標頁 id)
    ("power", "開機・關機", "先開交換機與相機", "sec-power"),
    ("tune", "換型號・自動調整", "先開存原圖", "sec-autotune"),
    ("alarm", "紅燈・異常卡", "照卡片 1-2-3 做", "sec-issue"),
    ("net", "網路不通", "先按「網路健檢」", "sec-netcheck"),
    ("plug", "接錯線・換新硬體", "接線 → 看燈 → 自動設定好", "sec-wiring"),
    ("chat", "開小助手", "先停線再按", "sec-assist"),
    ("back", "認識機器背面", "哪個孔接什麼", "sec-hw"),
    ("degrade", "機台停了・降級跑貨", "先按「檢查」", "sub-degrade"),
    ("spare", "備援", "Spark 掛了看這裡", "sec-dr"),
    ("tool", "給工程師", "工具・狀態・規格", "sec-tools"),
]
# 依症狀找：(症狀, 代碼 or "", 目標頁 id)。代碼會連到故障排除表那一列（#code-Xnn）。
SYMPTOMS = [
    ("主控台紅燈：Grab / Spark 離線", "P01", "sec-offline"),
    ("相機開不起來、說被佔用", "P02", "code-P02"),
    ("掃描相機少了幾台", "S12", "code-S12"),
    ("這片有缺張、回報「待確認」", "P05", "code-P05"),
    ("某台缺陷爆量", "P06", "code-P06"),
    ("上位機問就緒：未就緒", "P09", "code-P09"),
    ("Spark 負載超過 100%", "S06", "sub-setup-colors"),
    ("自動調整找不到對位 Mark", "T07", "sub-autotune-state"),
    ("100G 粗線插反、上下對調", "", "sub-wiring-swap"),
    ("相機插到別的孔", "", "sub-wiring-port"),
    ("不知道線該插哪個孔", "", "sub-hw-blink"),
    ("spark-03 掛了", "", "sub-dr-spark03"),
]
HOT_CH = {"9", "10", "11", "12"}   # 目錄卡上醒目標示的章（異常卡、小助手、網路健檢、接線）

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
}


def nav_icon(name, label):
    return (f'<svg class="nav-ic" viewBox="0 0 64 64" role="img" aria-label="{html.escape(label)}圖示" fill="none" '
            f'stroke="currentColor" stroke-width="4" stroke-linecap="round" stroke-linejoin="round">{NAV_ICONS[name]}</svg>')


def chapters(body):
    """[(章號, 章名, 第一頁 id)]，依 manual_template.html 順序（封面、導覽不算）。"""
    out, seen = [], set()
    for m in SEC_RE.finditer(body):
        a = m.group(1)
        ch = attr(a, "data-ch")
        if not ch or ch in seen or attr(a, "data-raw") or attr(a, "data-nav"):
            continue
        seen.add(ch)
        out.append((ch, html.unescape(attr(a, "data-title")), attr(a, "id")))
    return out


def chapters_html(body, cls="toc-grid"):
    cards = "".join(f'<a href="#{sid}" class="toc-card{" hot" if ch in HOT_CH else ""}"><b>{html.escape(ch)}</b>'
                    f'<span>{html.escape(t)}</span></a>' for ch, t, sid in chapters(body) if ch != "1")
    return f'<div class="{cls}">{cards}</div>'


def nav_html(body):
    tasks = "".join(
        f'<a class="nav-card" href="#{sid}">{nav_icon(ic, t)}<b>{html.escape(t)}</b><span>{html.escape(h)}</span></a>'
        for ic, t, h, sid in NAV_TASKS)
    sym = "".join(
        f'<li><a href="#{sid}">{html.escape(t)}</a>'
        + (f'<a class="nav-code tag {dict((c[0], c[4]) for c in CODES).get(code, "op")}" href="#code-{code}" title="故障排除表 {code}">{code}</a>' if code else "")
        + '</li>' for t, code, sid in SYMPTOMS)
    chs = "".join(f'<a href="#{sid}"><b>{html.escape(ch)}</b>{html.escape(t)}</a>' for ch, t, sid in chapters(body))
    return (f'<div class="nav-grid">{tasks}</div>'
            f'<div class="nav-low"><div class="nav-sym"><div class="nav-h">依症狀找</div><ol>{sym}</ol></div>'
            f'<div class="nav-ch"><div class="nav-h">全部章節</div><div class="nav-chips">{chs}</div></div></div>')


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
        go = f'<a class="go" href="#{link}">看步驟 ›</a>' if link else ""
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


def read(path, default=""):
    try:
        with open(path, encoding="utf-8") as f:
            return f.read()
    except OSError:
        return default


def img_bytes(folder, name, quality=80, max_w=1600):
    """回傳 (mime, bytes)；找不到回 None。PNG 轉 JPEG 縮小檔案（有 PIL 時）。"""
    p = os.path.join(folder, name + ".png")
    if not os.path.isfile(p):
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


def codes_html(spec):
    """spec = "S" / "T" / "P01-P05"（前綴或代碼範圍）→ 一張故障排除表。"""
    if "-" in spec:
        lo, hi = spec.split("-")
        pick = lambda c: lo <= c <= hi
    else:
        pick = lambda c: c.startswith(spec)
    rows = []
    for code, see, auto, todo, kind in CODES:
        if not pick(code):
            continue
        link = CODE_SEE.get(code)
        more = f' <a class="see" href="#{link}">詳見 →</a>' if link else ""
        rows.append(
            f'<tr class="code-row" id="code-{code}"><td><span class="tag {kind}">{code}</span></td>'
            f'<td><b>{html.escape(see)}</b></td><td>{html.escape(auto)}</td>'
            f'<td>{html.escape(todo)}{more}</td></tr>')
    return (f'<div class="tbl-wrap"><table class="tbl codes"><thead><tr><th>代碼</th><th>你看到</th>'
            f'<th>系統會自動</th><th>你要做的</th></tr></thead><tbody>{"".join(rows)}</tbody></table></div>')


SEC_RE = re.compile(r'<section class="page"([^>]*)>(.*?)</section>', re.S)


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
    if "three-box" in inner:
        return "3d"
    if 'class="shot-grid' in inner:
        return "shot"
    if 'figure class="diagram"' in inner:
        return "diagram"
    return "text"


def wrap_slides(body):
    """每個 section.page 包成 1920×1080 的 .stage：頁首（章號 / 章名 / 小標）+ 內容 + 頁尾（頁碼）。"""
    secs = list(SEC_RE.finditer(body))
    total = len(secs)
    out, last = [], 0
    for n, m in enumerate(secs, 1):
        attrs, inner = m.group(1), m.group(2)
        out.append(body[last:m.start()])
        last = m.end()
        if attr(attrs, "data-raw") == "cover":
            stage = f'<div class="stage cover-stage">{inner}</div>'
        else:
            ch, title, sub = attr(attrs, "data-ch"), attr(attrs, "data-title"), attr(attrs, "data-sub")
            to_nav = "" if attr(attrs, "data-nav") else '<a class="to-nav" href="#sec-nav" title="回導覽（Home 鍵）">⌂ 回導覽</a>'
            head = (f'<header class="page-head"><span class="page-no">{ch}</span><div class="ttl"><h2>{title}</h2>'
                    + (f'<span class="page-sub">{sub}</span>' if sub else "") + f'</div>{to_nav}</header>')
            foot = (f'<footer class="slide-foot"><span>CF-AOI Control 操作手冊 ・ {ch}. {title}</span>'
                    f'<span class="pg">{n} / {total}</span></footer>')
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


def render_body(template, svgs, callouts, shot_src, missing):
    """把 {{SVG:x}} {{SHOT:x}} {{CODES:x}} {{CHANGES}} {{VERSION}} 換成內容，再把每頁包成 16:9 stage。"""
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
    t = re.sub(r"\{\{SVG:([A-Za-z0-9_]+)\}\}", svg_sub, t)
    t = re.sub(r"\{\{SHOT:([A-Za-z0-9_]+)\}\}", shot_sub, t)
    t = re.sub(r"\{\{PHOTO:([A-Za-z0-9_]+)\|([^}]*)\}\}", photo_sub, t)
    t = re.sub(r"\{\{DEVICE:([a-z0-9]+)\}\}", lambda m: device_html(m.group(1), shot_src), t)
    t = re.sub(r"\{\{DEVCARE:([a-z0-9]+)\}\}", lambda m: devcare_html(m.group(1), svgs), t)
    if "{{CABLES:all}}" in t:
        from devices import CABLES
        t = t.replace("{{CABLES:all}}", '<div class="cab-grid all">' + "".join(cable_card(k) for k in CABLES) + '</div>')
    t = re.sub(r"\{\{CODES:([A-Z0-9-]+)\}\}", lambda m: codes_html(m.group(1)), t)
    t = t.replace("{{CHANGES}}", CHANGES)
    t = t.replace("{{VERSION}}", datetime.date.today().strftime("%Y-%m-%d"))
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


def main():
    if len(sys.argv) < 2:
        print(__doc__)
        return 2
    shots = sys.argv[1]
    out = sys.argv[2] if len(sys.argv) > 2 else os.path.join(HERE, "CF-AOI_Manual.html")
    t = read(os.path.join(HERE, "manual_template.html"))
    svgs, callouts, missing = load_svgs(), load_callouts(), []
    t = render_body(t, svgs, callouts, lambda n: img_data(shots, n), missing)
    t = dedupe_svg_ids(t)
    css = "\n".join(read(os.path.join(PARTS, f)) for f in ("manual.css", os.path.join("svg", "svg.css"), "content.css", "deck.css", "device.css"))
    t = t.replace("{{CSS}}", css)
    t = t.replace("{{TOOLBAR}}", read(os.path.join(PARTS, "toolbar.html")))
    js = "\n".join(read(os.path.join(PARTS, f)) for f in ("manual.js", "deck.js", "three_pages.js"))
    t = t.replace("{{JS}}", js.replace("</script", "<\\/script"))
    t = t.replace("{{TOC}}", toc_html(t))
    # three.js：內嵌 vendor 檔（離線可用、不連 CDN）；找不到檔就留空 → 3D 頁自動改顯示 SVG 平面圖
    three = read(os.path.join(HERE, "vendor", THREE_FILE))
    if not three:
        missing.append(f"vendor/{THREE_FILE}（3D 頁改顯示平面圖）")
    lic = read(os.path.join(HERE, "vendor", "LICENSE-three.js.txt"))
    lic = lic.split("-" * 20)[-1].strip().lstrip("-").strip()   # 只留 MIT 全文
    t = t.replace("{{THREE_LICENSE}}", lic.replace("</script", "<\\/script"))
    t = t.replace("{{THREE_LIB}}", three.replace("</script", "<\\/script"))
    bad = check_links(t)
    if bad:
        print("錯誤：這些 #連結找不到對應的頁 / 元素（導覽、目錄、症狀表要指到存在的頁）：" + "、".join(bad))
        return 1
    with open(out, "w", encoding="utf-8") as f:
        f.write(t)
    print(f"完成 → {out}（{os.path.getsize(out) / 1e6:.2f} MB）" + (f"；缺：{', '.join(missing)}" if missing else ""))
    return 0


if __name__ == "__main__":
    sys.exit(main())
