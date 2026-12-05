#!/usr/bin/env python3
"""把操作手冊同一份內容排成 Claude Design 畫布（每章一張 A4 artboard）。

用法：python3 docs/manual/build_canvas.py <輸出資料夾> [高度.json]
  輸出 <輸出資料夾>/project/canvas.json + project/*.dc.html，再用 Artifact publish（root = 輸出資料夾）。
  截圖用 parts/canvas_assets.json 的 /_blob/ 網址（畫布素材）；高度.json = {section_id: px}（瀏覽器量的 A4 寬度實際高度，可省略）。
內容與 build_manual.py 共用：manual_template.html、parts/svg、parts/callouts.json、CODES、CHANGES。
"""
import datetime
import json
import os
import re
import sys

import build_manual as bm

A4_W, A4_H = 794, 1123          # 96 dpi 的 A4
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
    heights = {}
    if len(sys.argv) > 2:
        with open(sys.argv[2], encoding="utf-8") as f:
            heights = json.load(f)
    proj = os.path.join(root, "project")
    os.makedirs(proj, exist_ok=True)
    assets = json.loads(bm.read(os.path.join(bm.PARTS, "canvas_assets.json"), "{}"))
    t = bm.read(os.path.join(bm.HERE, "manual_template.html"))
    missing = []
    body = bm.render_body(t, bm.load_svgs(), bm.load_callouts(), lambda n: assets.get(n, ""), missing)
    css = "\n".join(bm.read(os.path.join(bm.PARTS, f)) for f in
                    ("manual.css", os.path.join("svg", "svg.css"), "content.css"))
    # 畫布上沒有工具列 / 目錄：紙張本身就是 artboard
    css += """
body{margin:0;padding:0 !important;background:var(--card)}
.dc-page{width:%dpx;box-sizing:border-box;background:var(--card);color:var(--ink);
  font-family:"Microsoft JhengHei","微軟正黑體","Noto Sans TC","PingFang TC",system-ui,sans-serif}
.dc-page section.page{max-width:none;margin:0;box-shadow:none;border:0;border-radius:0}
.dc-foot{display:flex;justify-content:space-between;padding:10px 44px 18px;font-size:12px;color:var(--ink2);border-top:1px solid var(--line)}
""" % A4_W
    css = css.replace("{{", "{ {").replace("}}", "} }")

    sections = list(re.finditer(r'(<section class="page[^"]*" id="([^"]+)" data-title="([^"]+)".*?</section>)', body, re.S))
    boards, order = {}, []
    x = y = row_h = 0
    for i, m in enumerate(sections):
        html_sec, sid, title = m.group(1), m.group(2), m.group(3)
        fn = board_file(sid, i)
        h = max(A4_H, int(heights.get(sid, A4_H)) + 60)
        if i and i % PER_ROW == 0:
            x, y, row_h = 0, y + row_h + GAP_Y, 0
        boards[fn] = {"x": x, "y": y, "w": A4_W, "h": h, "title": f"{i:02d} {title}" if i else "封面",
                      "paper": "a4", "print": "flow"}
        order.append(fn)
        x += A4_W + GAP_X
        row_h = max(row_h, h)
        page_no = "" if i == 0 else f"{i}"
        doc = f"""<!doctype html>
<html lang="zh-Hant">
<head>
<meta charset="utf-8">
<title>{title}</title>
<script src="./support.js"></script>
</head>
<body>
<x-dc>
<helmet>
<style>
{css}
</style>
</helmet>
<div class="dc-page" style="width: {A4_W}px; min-height: {h}px">
{to_xhtml(html_sec)}
<div class="dc-foot"><span>CF-AOI Control 操作手冊</span><span>{page_no}</span></div>
</div>
</x-dc>
<script type="text/x-dc" data-dc-script data-props='{{"$preview":{{"width":{A4_W},"height":{h}}}}}'>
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
             "title": "CF-AOI Control 操作手冊（A4 排版）", "launch": {"view": "canvas"}, "pages": [],
             "boards": boards, "order": order,
             "notes": {"title": {"x": 0, "y": -300, "text": "CF-AOI Control 操作手冊 — A4 版面（與離線 HTML 同一份內容）",
                                 "kind": "title1", "maxW": PER_ROW * A4_W + (PER_ROW - 1) * GAP_X}},
             "designSystems": []}
    with open(os.path.join(proj, "canvas.json"), "w", encoding="utf-8") as f:
        json.dump(index, f, ensure_ascii=False, indent=1)
    print(f"完成 → {proj}（{len(order)} 張 artboard）" + (f"；缺：{', '.join(missing)}" if missing else ""))
    print(" ".join(order))
    return 0


if __name__ == "__main__":
    sys.exit(main())
