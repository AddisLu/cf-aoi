#!/usr/bin/env python3
"""把操作手冊同一份內容排成 Claude Design 畫布（每頁一張 1920×1080 artboard）。

用法：python3 docs/manual/build_canvas.py <輸出資料夾>
  輸出 <輸出資料夾>/project/canvas.json + project/*.dc.html，再用 Artifact publish（root = 輸出資料夾）。
  截圖用 parts/canvas_assets.json 的 /_blob/ 網址（畫布素材）。
內容與 build_manual.py 共用：manual_template.html、parts/svg、parts/callouts.json、CODES、CHANGES。
"""
import datetime
import html
import json
import os
import re
import sys

import build_manual as bm

W, H = 1920, 1080                # 16:9 全螢幕頁面（與離線 HTML 的 .stage 同尺寸）
PER_ROW, GAP_X, GAP_Y = 4, 80, 160

BOARD_NAMES = {"sec-cover": "Main"}


def board_file(sid, idx):
    return BOARD_NAMES.get(sid, f"p{idx:02d}_{sid[4:]}") + ".dc.html"


def to_xhtml(s):
    """.dc.html 要求每個非 void 元素都關閉、屬性加引號；補上 <img>/<br> 的自我關閉不是必要，但清掉 loading 等無用屬性。"""
    s = s.replace(' loading="lazy"', "")
    return s


def main():
    if len(sys.argv) < 2:
        print(__doc__)
        return 2
    root = sys.argv[1]
    proj = os.path.join(root, "project")
    os.makedirs(proj, exist_ok=True)
    assets = json.loads(bm.read(os.path.join(bm.PARTS, "canvas_assets.json"), "{}"))
    t = bm.read(os.path.join(bm.HERE, "manual_template.html"))
    missing = []
    body = bm.render_body(t, bm.load_svgs(), bm.load_callouts(), lambda n: assets.get(n, ""), missing)
    css = "\n".join(bm.read(os.path.join(bm.PARTS, f)) for f in
                    ("manual.css", os.path.join("svg", "svg.css"), "content.css", "deck.css"))
    css = css.replace("html.deck ", "")   # 畫布沒有 html.deck，規則直接套到 .stage
    css += """
body{margin:0;padding:0 !important;background:var(--card)}
.stage{transform:none !important}
"""
    css = css.replace("{{", "{ {").replace("}}", "} }")

    sections = list(re.finditer(r'(<section class="page"([^>]*)>(.*?)</section>)', body, re.S))
    boards, order = {}, []
    for i, m in enumerate(sections):
        attrs, inner = m.group(2), m.group(3)
        sid, title, sub = bm.attr(attrs, "id"), bm.attr(attrs, "data-title"), bm.attr(attrs, "data-sub")
        fn = board_file(sid, i)
        x, y = (i % PER_ROW) * (W + GAP_X), (i // PER_ROW) * (H + GAP_Y)
        label = "封面" if i == 0 else f"{i + 1:02d} {title}" + (f"｜{sub}" if sub else "")
        boards[fn] = {"x": x, "y": y, "w": W, "h": H, "title": label}
        order.append(fn)
        doc = f"""<!doctype html>
<html lang="zh-Hant">
<head>
<meta charset="utf-8">
<title>{html.escape(label)}</title>
<script src="./support.js"></script>
</head>
<body>
<x-dc>
<helmet>
<style>
{css}
</style>
</helmet>
{to_xhtml(inner)}
</x-dc>
<script type="text/x-dc" data-dc-script data-props='{{"$preview":{{"width":{W},"height":{H}}}}}'>
class Component extends DCLogic {{
renderVals() {{
return {{}};
}}
}}
</script>
</body>
</html>
"""
        with open(os.path.join(proj, fn), "w", encoding="utf-8") as f:
            f.write(doc)
    index = {"v": 3, "createdOnFiles": {"v": 1, "at": datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")},
             "title": "CF-AOI Control 操作手冊（16:9 頁面）", "launch": {"view": "canvas"}, "pages": [],
             "boards": boards, "order": order,
             "notes": {"title": {"x": 0, "y": -300, "text": "CF-AOI Control 操作手冊 — 16:9 全螢幕頁面（與離線 HTML 同一份內容）",
                                 "kind": "title1", "maxW": PER_ROW * W + (PER_ROW - 1) * GAP_X}},
             "designSystems": []}
    with open(os.path.join(proj, "canvas.json"), "w", encoding="utf-8") as f:
        json.dump(index, f, ensure_ascii=False, indent=1)
    print(f"完成 → {proj}（{len(order)} 張 artboard）" + (f"；缺：{', '.join(missing)}" if missing else ""))
    print(" ".join(order))
    return 0


if __name__ == "__main__":
    sys.exit(main())
