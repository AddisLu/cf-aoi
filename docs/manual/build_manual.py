#!/usr/bin/env python3
"""產生 CF-AOI Control 操作手冊（單一 HTML，離線可看：截圖內嵌、不連外網）。

用法：python3 docs/manual/build_manual.py <截圖資料夾> [輸出檔]
  截圖資料夾 = Control `--snapshot <資料夾>` 產生的 PNG（dash_issues、setup_*、autotune_overview、settings_status）
  輸出預設 docs/manual/CF-AOI_Manual.html；Control 建置時複製到程式目錄 docs/CF-AOI_Manual.html（左側選單「操作手冊」開啟）
"""
import base64
import datetime
import html
import io
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))

CODES = [
    # 代碼, 你看到, 系統會自動, 你要做的, 類別(auto/op/eng)
    ("S01", "掃描時一台 Grab 的相機全部沒有", "列出是哪台 Grab 沒回應", "系統狀態看該 Grab → 重新啟動 → 30 秒後再掃；仍不行查主機電源與網路線", "op"),
    ("S02", "掃描少了幾台相機", "格子標出沒掃到的編號", "電源燈 → 網路線兩端燈號 → 換線 / 換埠 → 再掃；燈都亮仍沒有 → 換一台相機試", "op"),
    ("S03", "新相機在別的網段", "套用時自動搬到正確 IP", "直接綁定、套用", "auto"),
    ("S04", "名稱或 IP 撞到別台", "擋下，指出撞到哪台", "先把那台改到別的編號或暫時 IP（例 .101）", "op"),
    ("S05", "相機取像中不能改", "擋下", "確認沒在跑片 → 「暫停這台 Grab 並設定」（設完自動恢復）", "op"),
    ("S06", "Spark 負載超過 100%", "標紅、算出掃描完要多久才出完", "「依負載平衡」或手動搬幾台；仍超過 → 降級或加 Spark", "op"),
    ("S08", "送圖路由套用了但沒生效", "提醒要重啟哪台 Grab", "系統狀態把該 Grab「重新啟動」", "op"),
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
    ("P05", "這片有缺張", "這台這片回報「待確認」；下一片正常自動解除", "偶爾不用處理；每片都缺 → 查網路線 / 交換機埠", "auto"),
    ("P06", "某台缺陷爆量（達 10000）", "這片判 NG（不會當 PASS）", "剛換型號 → 重新自動調整；否則查鏡頭髒污、光源", "op"),
    ("P07", "配方被拒載", "保留上一個配方，這片不跑，回報原因", "確認配方名 → 重新套用自動調整結果；仍拒 → 收診斷包", "eng"),
    ("P08", "取不到檢測結果", "回報上位機「結果取得失敗」（不會當 0 缺陷）", "看 Spark 是否斷線；恢復後請上位機重送這片", "eng"),
    ("P09", "上位機問「就緒」：未就緒", "主控台顯示原因", "照原因處理（某台未連線 / 診斷模式中 / 剛恢復正在重送配方）", "op"),
    ("P10", "Spark 重新啟動過", "自動重送目前配方", "不用處理；一天多次 → 收診斷包", "auto"),
]

CHANGES = """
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
</ul></div>
"""


def img_data(folder, name):
    p = os.path.join(folder, name + ".png")
    if not os.path.isfile(p):
        return ""
    try:
        from PIL import Image
        im = Image.open(p).convert("RGB")
        buf = io.BytesIO()
        im.save(buf, "JPEG", quality=82, optimize=True)
        return "data:image/jpeg;base64," + base64.b64encode(buf.getvalue()).decode()
    except Exception:
        with open(p, "rb") as f:
            return "data:image/png;base64," + base64.b64encode(f.read()).decode()


def main():
    if len(sys.argv) < 2:
        print(__doc__)
        return 2
    shots = sys.argv[1]
    out = sys.argv[2] if len(sys.argv) > 2 else os.path.join(HERE, "CF-AOI_Manual.html")
    with open(os.path.join(HERE, "manual_template.html"), encoding="utf-8") as f:
        t = f.read()
    rows = []
    for code, see, auto, todo, kind in CODES:
        cls = {"auto": " auto", "eng": " eng"}.get(kind, "")
        rows.append(f'<tr><td><span class="tag{cls}">{code}</span></td><td><b>{html.escape(see)}</b></td>'
                    f'<td>{html.escape(auto)}</td><td>{html.escape(todo)}</td></tr>')
    t = t.replace("{{CODES}}", "\n".join(rows))
    t = t.replace("{{CHANGES}}", CHANGES)
    t = t.replace("{{VERSION}}", datetime.date.today().strftime("%Y-%m-%d"))
    missing = []
    def sub(m):
        d = img_data(shots, m.group(1))
        if not d:
            missing.append(m.group(1))
        return d
    t = re.sub(r"\{\{IMG:([A-Za-z0-9_]+)\}\}", sub, t)
    with open(out, "w", encoding="utf-8") as f:
        f.write(t)
    print(f"完成 → {out}（{os.path.getsize(out) / 1e6:.1f} MB）" + (f"；缺截圖：{', '.join(missing)}" if missing else ""))
    return 0


if __name__ == "__main__":
    sys.exit(main())
