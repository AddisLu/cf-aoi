import os,re
D=os.path.dirname(os.path.abspath(__file__))
names=["overview_iso","power_on","power_off","panel_flow","issue_card","autotune_flow","setup_flow","offline_tree","degrade","symbols","safety"]
css=open(f"{D}/svg.css",encoding="utf-8").read()
figs=[]
for n in names:
    svg=open(f"{D}/{n}.svg",encoding="utf-8").read()
    figs.append(f'<figure id="fig-{n}"><figcaption>{n}.svg</figcaption>{svg}</figure>')
html=f'''<!doctype html>
<html lang="zh-Hant"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>手冊 SVG 預覽</title>
<style>
:root{{--bg:#f6f7f9;--card:#ffffff;--card2:#eef1f4;--ink:#1c2128;--ink2:#4a525d;--line:#cfd5dc;--acc:#0e7f8c;--acc-soft:#e3f4f6;
--ok:#1d7f4a;--ok-soft:#e5f5ec;--warn:#9a6200;--warn-soft:#fff3dc;--bad:#b3261e;--bad-soft:#fdecea;--info:#2d6fb0;--info-soft:#e6f0fa;
--upper:#2f6fc4;--upper-soft:#e4eefb;--lower:#8a4fc0;--lower-soft:#f1e8fa}}
:root[data-theme="dark"]{{--bg:#14161a;--card:#1e2126;--card2:#272b31;--ink:#e9eaec;--ink2:#b9bdc3;--line:#3d434b;--acc:#3cc7d6;--acc-soft:#1e3a41;
--ok:#6fd49a;--ok-soft:#1b3326;--warn:#f2c88a;--warn-soft:#3a2d18;--bad:#f7b2a6;--bad-soft:#3a1f1c;--info:#8cc0f2;--info-soft:#1c2c3d;
--upper:#8ab4f2;--upper-soft:#1d2b40;--lower:#c9a3ee;--lower-soft:#2d2240}}
body{{margin:0;background:var(--bg);color:var(--ink);font-family:"Microsoft JhengHei","微軟正黑體","Noto Sans TC","PingFang TC",system-ui,sans-serif}}
main{{max-width:960px;margin:0 auto;padding:16px}}
figure{{margin:18px 0;background:var(--card);border:1px solid var(--line);border-radius:12px;padding:12px}}
figcaption{{color:var(--ink2);font-size:13px;margin-bottom:6px;font-family:monospace}}
button{{font:inherit;padding:6px 14px;border-radius:8px;border:1px solid var(--line);background:var(--card);color:var(--ink);cursor:pointer}}
@media print{{button{{display:none}}figure{{break-inside:avoid}}}}
{css}
</style></head><body><main>
<h1 style="font-size:22px">CF-AOI 手冊 SVG 預覽</h1>
<p><button onclick="var r=document.documentElement;r.dataset.theme=r.dataset.theme==='dark'?'light':'dark'">切換淺色 / 深色</button>
　token 只是示範值，正式值由主頁定義。</p>
{''.join(figs)}
</main></body></html>'''
open(f"{D}/preview.html","w",encoding="utf-8").write(html)
