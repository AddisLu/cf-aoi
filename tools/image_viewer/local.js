// 免安裝版的讀圖來源：不經 viewer.py，瀏覽器自己讀檔（Windows 的 Edge / Chrome 雙擊 HTML 就能用）。
//   1. 旁邊有「影像清單.js」（window.CFAOI_SET）→ 開檔就直接看；瀏覽器不准讀這種圖的灰階值，所以不顯示灰階
//   2. 「開資料夾」→ 讀選到的 *_source.bin 或 PNG（檔名照原圖），可以看灰階
// 和 viewer.py 回一樣的格式；相機名稱來自 make_standalone.py 塞進來的 window.CFAOI_LAYOUT。
window.CFAOI_LOCAL=(()=>{
  const NAME=/^P([0-9A-F]{8})_CCD(\d{2})_S(\d{4})-(\d{4})_Q(\d+)_(\d+)x(\d+)(_source\.bin|\.png)$/,p2=n=>String(n).padStart(2,'0');
  const place=c=>{const l=CFAOI_LAYOUT[c];if(!l)return[99,'M7',c,'CCD'+p2(c)];const n=+l[2].split('_').pop();return[l[0],l[1],n||0,l[2]]};
  const rows=items=>{const out=[];for(const t of items.sort((a,b)=>{const x=place(a.ccd),y=place(b.ccd);return x[0]-y[0]||x[2]-y[2]})){const p=place(t.ccd);t.name=p[3];if(!out.length||out.at(-1).module!==p[1])out.push({module:p[1],items:[]});out.at(-1).items.push(t)}return out};
  let passes=[],folder='',small=new Map(),cache=new Map();
  const url=p=>p.split('/').map(encodeURIComponent).join('/');
  // 每趟：{panel,t,time,total,cams,files,expected,map:{ccd:{張:來源}}}；來源 = 相對路徑字串 或 File
  const finish=p=>{const c=Object.values(p.map),f=c.reduce((n,m)=>n+Object.keys(m).length,0);return Object.assign(p,{cams:c.length,files:f,expected:c.length*p.total,ids:{0:''}})};
  function useSet(){const s=window.CFAOI_SET;folder='';passes=s?s.passes.map(p=>finish({...p})):[]}
  async function usePicked(list){
    const fs=[];small=new Map();cache.clear();
    for(const f of list){const m=NAME.exec(f.name);if(m)fs.push({f,panel:m[1],ccd:+m[2],s:+m[3],total:+m[4],q:+m[5],w:+m[6],h:+m[7]})}
    fs.sort((a,b)=>a.q-b.q||a.s-b.s);
    const by=new Map(),last={};              // 同一支相機的張數沒有變大 = 下一趟（片號每趟都一樣）
    for(const x of fs){const k=x.panel+x.ccd,l=last[k]??={i:0,s:-1};if(x.s<=l.s)l.i++;l.s=x.s;const id=x.panel+'-'+l.i;
      if(!by.has(id))by.set(id,{panel:x.panel,t:l.i,time:`${x.panel} 第 ${l.i+1} 趟`,total:x.total,map:{}});((by.get(id).map[x.ccd])??={})[x.s]=x}
    passes=[...by.values()].map(finish);folder=list[0]?.webkitRelativePath.split('/')[0]||'資料夾'}
  const canvas=(w,h)=>Object.assign(document.createElement('canvas'),{width:w,height:h});
  function gray(px,w,h){const c=canvas(w,h),x=c.getContext('2d'),d=x.createImageData(w,h);for(let i=0,j=0;i<px.length;i++,j+=4){d.data[j]=d.data[j+1]=d.data[j+2]=px[i];d.data[j+3]=255}x.putImageData(d,0,0);return c}
  async function thumb(x){                     // 縮圖＝每隔 step 列、每隔 step 點取一點，和 ip 上的做法相同；不把整張讀進來
    if(cache.has(x.f))return cache.get(x.f);
    const step=Math.max(1,x.w>>8),tw=Math.ceil(x.w/step),th=Math.ceil(x.h/step),px=new Uint8Array(tw*th);
    if(x.f.name.endsWith('.bin')){
      if(x.f.size!==x.w*x.h)throw Error('檔案大小不對');
      await Promise.all(Array.from({length:th},async(_,r)=>{const b=new Uint8Array(await x.f.slice(r*step*x.w,r*step*x.w+x.w).arrayBuffer());for(let i=0;i<tw;i++)px[r*tw+i]=b[i*step]}));
    }else{const b=await createImageBitmap(x.f),c=canvas(tw,th),g=c.getContext('2d');g.imageSmoothingEnabled=false;g.drawImage(b,0,0,tw,th);b.close();const d=g.getImageData(0,0,tw,th).data;for(let i=0;i<px.length;i++)px[i]=d[i*4]}
    let sum=0,sat=0;for(const v of px){sum+=v;sat+=v===255}
    const r={img:gray(px,tw,th).toDataURL(),mean:sum/px.length,sat:Math.round(sat*1000/px.length)/10};cache.set(x.f,r);return r}
  async function pool(list,n,fn){const it=list.entries();await Promise.all(Array.from({length:n},async()=>{for(const[,v]of it)await fn(v)}))}
  return{
    ready:()=>useSet(),
    list:()=>({folder,passes,errors:passes.length?[]:['按「📂 開資料夾」選放原圖的資料夾']}),
    pick:()=>new Promise(ok=>{const i=document.createElement('input');i.type='file';i.webkitdirectory=true;i.onchange=async()=>{await usePicked([...i.files]);ok(true)};i.oncancel=()=>ok(false);i.click()}),
    usePicked,useSet,
    async thumbs(p,n){const items=[],P=passes.find(q=>q.panel===p.panel&&q.t===p.t);
      await pool(Object.keys(P.map).map(Number).filter(c=>P.map[c][n]!==undefined),4,async c=>{const x=P.map[c][n],t={ccd:c,src:0,error:''};items.push(t);
        if(typeof x==='string'){const i=(P.info||{})[c+'_'+n];t.file=x.split('/').pop();t.img=url(`${P.thumbs}/CCD${p2(c)}_S${String(n).padStart(4,'0')}.png`);if(i){t.mean=i[0];t.sat=i[1]}}
        else{t.file=x.f.name;try{Object.assign(t,await thumb(x))}catch(e){t.error=e.message}}});
      return{rows:rows(items),errors:[]}},
    async full(p,n,c){const x=passes.find(q=>q.panel===p.panel&&q.t===p.t).map[c]?.[n];if(x===undefined)throw Error('這一張沒有存到');
      if(typeof x==='string')return{url:url(x),file:x.split('/').pop(),gray:false};
      const blob=x.f.name.endsWith('.png')?x.f:await new Promise(async r=>gray(new Uint8Array(await x.f.arrayBuffer()),x.w,x.h).toBlob(r));
      return{url:URL.createObjectURL(blob),file:x.f.name,gray:true}}
  }})();
