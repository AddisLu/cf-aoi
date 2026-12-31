#!/usr/bin/env python3
"""做「免安裝版」：一個 HTML，Windows / Mac / Linux 用 Edge 或 Chrome 雙擊就能看圖，不需要 Python。
用法：make_standalone.py <輸出資料夾> [--set <影像資料夾> --title "12/31 11:30"]
  --set：影像資料夾（在輸出資料夾底下）裡的 PNG 寫成「影像清單.js」，開檔就直接看，不用自己選資料夾。
         檔名照原圖（P…_CCD..＿S…），縮圖在 <影像資料夾>/縮圖/CCDxx_Syyyy.png，亮度在 縮圖/資訊.json（可省略）。"""
import argparse
import json
import os

import viewer as V


def html():
    page = open(os.path.join(V.HERE, "index.html"), encoding="utf-8").read()
    js = open(os.path.join(V.HERE, "local.js"), encoding="utf-8").read()
    layout = json.dumps({c: [o, m, n] for c, (o, m, n) in V.LAYOUT.items()}, ensure_ascii=False)
    assert page.count("<!--LOCAL-->") == 1
    return page.replace("<!--LOCAL-->", f'<script src="影像清單.js"></script>\n<script>window.CFAOI_LAYOUT={layout};\n{js}</script>')


def image_set(out, folder, title):
    cams, total, panel = {}, 0, ""
    for d, _, fs in os.walk(folder):
        for f in fs:
            m = V.IMG.NAME.match(f.replace(".png", "_source.bin")) if f.startswith("P") and f.endswith(".png") else None
            if m:
                panel, total = m[1], max(total, int(m[4]))
                cams.setdefault(int(m[2]), {})[int(m[3])] = os.path.relpath(os.path.join(d, f), out).replace(os.sep, "/")
    info = os.path.join(folder, "縮圖", "資訊.json")
    p = {"panel": panel, "t": 0, "time": title, "total": total, "map": cams, "thumbs": os.path.relpath(os.path.join(folder, "縮圖"), out).replace(os.sep, "/"),
         "info": json.load(open(info, encoding="utf-8")) if os.path.exists(info) else {}}
    return "window.CFAOI_SET=" + json.dumps({"passes": [p]}, ensure_ascii=False, separators=(",", ":")) + ";\n", sum(map(len, cams.values()))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("out")
    ap.add_argument("--set", default="")
    ap.add_argument("--title", default="")
    a = ap.parse_args()
    os.makedirs(a.out, exist_ok=True)
    with open(os.path.join(a.out, "CF-AOI讀圖.html"), "w", encoding="utf-8") as f:
        f.write(html())
    if a.set:
        js, n = image_set(a.out, a.set, a.title or os.path.basename(a.set))
        with open(os.path.join(a.out, "影像清單.js"), "w", encoding="utf-8") as f:
            f.write(js)
        print(f"影像清單：{n} 張")
    print("✓", os.path.join(a.out, "CF-AOI讀圖.html"))


if __name__ == "__main__":
    main()
