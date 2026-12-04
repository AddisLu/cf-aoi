#!/usr/bin/env python3
"""
label_sheet — 把 run_glass 各輪的候選彙整成一頁「標註頁」（單一 HTML，小圖內嵌），給人標 真缺陷 / 誤判（灰塵、雜訊）。

  python3 label_sheet.py --out labels_T550_TGT_PS.html ~/autotune_runs/r_TGT_PS_a ~/autotune_runs/r_TGT_PS_b
  （可給多個 run_glass --out 資料夾；同型號的兩半片一起給）

頁面：每顆候選一張卡（缺陷 ×6 放大 ｜ 隔一個 pitch 的正常格子），按鈕 真缺陷 / 誤判 / 不確定，
選擇存在瀏覽器（localStorage，換頁不掉），最後按「匯出標註」得到 JSON（下載檔案，也顯示在文字框可複製）。
匯出的 JSON 用 label_import.py 併進 truth/<型號>.json（label: true / false），之後每次改程式都拿它做回歸。
只送「候選」（AA 區、有對比）；假點（artifacts）不在這頁。已在真值檔裡的點標「已標」，預設不顯示。
"""
import argparse
import base64
import glob
import html
import json
import os


def load_candidates(run_dirs):
    out = []
    for rd in run_dirs:
        for f in sorted(glob.glob(os.path.join(os.path.expanduser(rd), 'IP*', 'result.json'))):
            r = json.load(open(f))
            glass = os.path.basename(os.path.normpath(r.get('glass_dir', '')))
            cdir = os.path.join(os.path.dirname(f), 'candidates')
            for i, d in enumerate(r.get('candidates') or []):
                x, y = int(d['x']), int(d['y'])
                png = os.path.join(cdir, f"cand_{i:02d}_s{d['slice']}_x{x}_y{y}.png")
                out.append({'glass': glass, 'ccd': r['ccd'], 'slice': d['slice'], 'x': x, 'y': y,
                            'type': (d.get('type') or '')[5:], 'size': d.get('size'), 'gl': d.get('gl'),
                            'contrast': d.get('contrast'), 'nb': d.get('nb'),
                            'png': png if os.path.exists(png) else None})
    return out


def known(truth_dir, glass):
    p = os.path.join(truth_dir, f'{glass}.json')
    if not os.path.exists(p):
        return []
    return json.load(open(p)).get('defects', [])


PAGE = """<!doctype html><html lang="zh-Hant"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>候選標註</title>
<style>
:root{--bg:#f6f7f9;--fg:#1d2330;--card:#fff;--mut:#667;--ok:#1a7f37;--ng:#b42318;--un:#8a6d00;--bd:#dde1e7}
@media (prefers-color-scheme:dark){:root{--bg:#14171c;--fg:#e6e8eb;--card:#1e232b;--mut:#9aa3ad;--bd:#2c333d}}
body{margin:0;background:var(--bg);color:var(--fg);font:15px/1.5 system-ui,sans-serif}
header{position:sticky;top:0;background:var(--bg);padding:10px 16px;border-bottom:1px solid var(--bd);z-index:2}
h1{font-size:18px;margin:0 0 6px}.bar{display:flex;gap:8px;flex-wrap:wrap;align-items:center}
button{font:inherit;padding:6px 12px;border-radius:8px;border:1px solid var(--bd);background:var(--card);color:var(--fg);cursor:pointer}
main{display:grid;grid-template-columns:repeat(auto-fill,minmax(320px,1fr));gap:12px;padding:16px}
.c{background:var(--card);border:1px solid var(--bd);border-radius:10px;padding:10px}
.c img{width:100%;image-rendering:pixelated;border-radius:6px}
.m{color:var(--mut);font-size:13px}.btns{display:flex;gap:6px;margin-top:8px}
.btns button.on.t{background:var(--ok);color:#fff}.btns button.on.f{background:var(--ng);color:#fff}
.btns button.on.u{background:var(--un);color:#fff}.done{opacity:.55}
textarea{width:100%;height:120px;margin-top:8px;font:12px monospace}
</style></head><body>
<header><h1>候選標註（__N__ 顆）</h1>
<div class="bar"><span id="cnt"></span>
<label><input type="checkbox" id="hide"> 隱藏已標</label>
<button id="exp">匯出標註</button></div>
<textarea id="out" readonly hidden></textarea></header>
<main id="g"></main>
<script>
const C=__DATA__, KEY='cfaoi_label_'+__KEYSFX__;
let L={};try{L=JSON.parse(localStorage.getItem(KEY)||'{}')}catch(e){}
const id=c=>`${c.glass}/${c.ccd}/${c.slice}/${c.x}/${c.y}`;
function save(){try{localStorage.setItem(KEY,JSON.stringify(L))}catch(e){}}
function cnt(){const n=Object.keys(L).length;document.getElementById('cnt').textContent=`已標 ${n} / ${C.length}`}
function render(){const g=document.getElementById('g');g.innerHTML='';const hide=document.getElementById('hide').checked;
 C.forEach(c=>{const k=id(c),v=L[k]??c.known;if(hide&&v!==undefined)return;
  const d=document.createElement('div');d.className='c'+(v!==undefined?' done':'');
  d.innerHTML=(c.img?`<img src="data:image/png;base64,${c.img}" alt="">`:'<div class=m>（沒有小圖）</div>')+
  `<div><b>${c.glass} ${c.ccd}</b> #${c.slice} (${c.x}, ${c.y})</div>`+
  `<div class=m>${c.type} 大小 ${c.size}　對比 ${c.contrast??'-'}　鄰居亮度 ${c.nb??'-'}${c.known!==undefined?'　（真值檔已有）':''}</div>`+
  `<div class=btns><button class="t">真缺陷</button><button class="f">誤判</button><button class="u">不確定</button></div>`;
  const bs=d.querySelectorAll('button');const map={t:true,f:false,u:null};
  bs.forEach(b=>{const key=b.className;if(v===map[key])b.classList.add('on');
   b.onclick=()=>{L[k]=map[key];save();cnt();render()}});
  g.appendChild(d)});cnt()}
document.getElementById('hide').onchange=render;
document.getElementById('exp').onclick=()=>{const rows=C.filter(c=>L[id(c)]!==undefined).map(c=>({glass:c.glass,ccd:c.ccd,
 slice:c.slice,x:c.x,y:c.y,label:L[id(c)],src:'標註頁'}));const s=JSON.stringify(rows,null,1);
 const t=document.getElementById('out');t.hidden=false;t.value=s;
 try{const a=document.createElement('a');a.href=URL.createObjectURL(new Blob([s],{type:'application/json'}));
  a.download='labels.json';a.click()}catch(e){}};
render();
</script></body></html>"""


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('runs', nargs='+', help='run_glass 的 --out 資料夾（可多個）')
    ap.add_argument('--out', required=True)
    ap.add_argument('--truth-dir', default=os.path.join(os.path.dirname(os.path.abspath(__file__)), 'truth'))
    a = ap.parse_args()
    cands = load_candidates(a.runs)
    kn = {}
    for c in cands:
        if c['glass'] not in kn:
            kn[c['glass']] = known(a.truth_dir, c['glass'])
        hit = [t for t in kn[c['glass']] if t['ccd'] == c['ccd'] and t['slice'] == c['slice']
               and abs(t['x'] - c['x']) <= 4 and abs(t['y'] - c['y']) <= 4]
        if hit:
            c['known'] = hit[0]['label']
        c['img'] = base64.b64encode(open(c['png'], 'rb').read()).decode() if c['png'] else None
        del c['png']
    sfx = json.dumps('_'.join(sorted({c['glass'] for c in cands})) or 'x')
    page = PAGE.replace('__DATA__', json.dumps(cands, ensure_ascii=False)).replace('__N__', str(len(cands))) \
               .replace('__KEYSFX__', sfx)
    open(a.out, 'w', encoding='utf-8').write(page)
    print(f'{len(cands)} 顆候選 → {a.out}（{os.path.getsize(a.out) / 1e6:.1f} MB）；'
          f'真值檔已有 {sum("known" in c for c in cands)} 顆')


if __name__ == '__main__':
    main()
