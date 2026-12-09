/* CF-AOI 全機接線圖（2026-12-08）：Control「裝機設定」內嵌（WebView2）與操作手冊共用同一支。
   資料 window.SETUP3D_DATA = { plant: tools/plant/plant.json 的 hosts / switches, cams: [{n, name, ccd, mod, row}] }
   （build_setup3d.py / build_manual.py 建置時帶入，離線可用）。
   場景：上排 37 台（依模組分組，寫 M 名稱）、下排 18 台 → 相機交換機右區；兩台 Grab → 交換機中間大孔；
        Grab ↔ ip（Spark）100G 直連；兩台 ip 互連；控制網：Control、上ip、下ip、上Grab、下Grab 的 1G 細網路線
        都接控制網交換機（1G 非管理型，plant.json SW-CTRL，Addis 2026-12-09）；KVM HDMI。
   和 Control 對話（window.chrome.webview；手冊裡沒有就不送）：
     收 {type:'state', cams:{'20':'ok|bad|warn|off|new'}, hosts:{UpGrab:'ok|bad'}}       每台顏色
     收 {type:'highlight', ids:['cam:20','host:UpGrab','zone:SW1:right'], text:'…'}      教我接：閃紅
     收 {type:'ask', free:[1,2,…], text:'這台新相機裝在哪？點它的位置'}                 點位置：空位閃綠
     收 {type:'clear'}                                                                   取消閃燈 / 問題
     送 {type:'ready'}、{type:'pick', kind:'cam'|'host'|'zone', id:'20'|'UpGrab'|'SW1:right'}
   網址參數 ?demo=guide|ask|state：沒有 Control 時示範（手冊截圖、headless 驗證用）。 */
(function () {
  'use strict';
  var API = window.CFAOI3D = window.CFAOI3D || { scenes: {} };
  var SITE = { UpGrab: '上Grab', DownGrab: '下Grab', 'spark-02': '上ip', 'spark-03': '下ip', Control: 'Control 電腦' };
  var USE = { rdma: '取像直連 100G（粗線）', camera: '相機網', control: '控制網（1G 細網路線 → 控制網交換機）', p2p: '兩台 ip 互連 100G（粗線）' };
  function site(n) { return SITE[n] || n; }
  function post(o) {
    try { if (window.chrome && window.chrome.webview) window.chrome.webview.postMessage(o); } catch (e) { /* 手冊裡沒有 Control */ }
  }

  function buildPlant(box) {
    var D = window.SETUP3D_DATA;
    if (!D || !D.plant || !D.cams) return false;
    var T = window.THREE, mat = API.mat, tok = API.tok;
    var objs = {};                        // id → mesh（cam:20、host:UpGrab、zone:SW1:right…）
    var askMode = null;
    var V = API.makeView(box, { r: 46, th: 0, ph: Math.PI / 2 - 0.02, target: [0, -1, 0], rMin: 12, rMax: 110, fov: 42, shadow: 36,
      onPick: function (o) {
        var id = o && o.userData.id;
        if (askMode) {
          if (id && id.indexOf('cam:') === 0 && askMode.free.indexOf(+id.slice(4)) >= 0) {
            post({ type: 'pick', kind: 'cam', id: id.slice(4) });
            setStatus('已選 ' + o.userData.info.name + '，設定中…', 'acc');
            clearMarks(); askMode = null;
            return true;
          }
          if (id && id.indexOf('cam:') === 0) { setStatus('這個位置已經有相機了。請點閃綠燈的位置。', 'bad'); return true; }
          return false;
        }
        if (id) post({ type: 'pick', kind: id.split(':')[0], id: id.slice(id.indexOf(':') + 1) });
        return false;
      } });
    var S = V.scene, C = {};
    function colors() {
      C = { bg: tok('--card2', '#1b1f25'), up: tok('--upper', '#8f6ad8'), lo: tok('--lower', '#d0679b'), acc: tok('--acc', '#1cb4c6'),
        info: tok('--info', '#3fa7b0'), ink2: tok('--ink2', '#8a919b'), line: tok('--line', '#3a4049'), ok: tok('--ok', '#42c57e'),
        bad: tok('--bad', '#e85f4d'), warn: tok('--warn', '#e5b045'), off: tok('--off', '#5b616a'), ctl: tok('--ctl', '#7d8794') };
    }
    colors();
    S.background = new T.Color(C.bg);
    var tinted = [];
    function add(m, key) { S.add(m); if (key) tinted.push([m, key]); return m; }
    function reg(id, m, info) { m.userData.id = id; m.userData.info = info; objs[id] = m; V.pick.push(m); return m; }

    // ── 相機：上排依模組分組（模組間空 0.7），下排 18 台 ──
    var up = D.cams.filter(function (c) { return c.row === 'up'; }), lo = D.cams.filter(function (c) { return c.row !== 'up'; });
    var xs = [], x = 0, prev = null;
    up.forEach(function (c) { if (prev && prev !== c.mod) x += 0.7; xs.push(x); x += 1; prev = c.mod; });
    var w = xs[xs.length - 1], Y_UP = 12, Y_LO = 8.2, SW = { x: 0, y: 2.6 }, ZONE = { left: -4.6, mid: 0, right: 4.6 };
    xs = xs.map(function (v) { return v - w / 2; });
    var camKey = {};
    function camMesh(c, px, py, key) {
      var g = add(API.camMesh(T, 0.72, 1.3, 0.8, C[key], c.row === 'up' ? -1 : 1), key);   // 上排鏡頭朝下、下排朝上（都對著玻璃）
      g.position.set(px, py, 0);
      camKey[c.n] = key;
      var ip = c.row === 'up' ? '192.168.5.' + c.n : '192.168.4.' + c.n;
      reg('cam:' + c.n, g, { name: c.name + '（Camera ' + c.n + '）', ip: ip,
        role: (c.row === 'up' ? '上排' : '下排') + '・由左數第 ' + (c.row === 'up' ? c.n : c.n - 37) + ' 台（站在機台正面看）・' + c.ccd,
        lamp: '相機背面網路孔：綠燈亮 = 有接通' });
      return g;
    }
    up.forEach(function (c, i) {
      camMesh(c, xs[i], Y_UP, c.mod === 'C1' ? 'info' : 'up');
      V.label(c.mod === 'C1' ? 'C1' : '_' + c.name.split('_')[1], [xs[i], Y_UP + 1.05, 0.45], 'cam');
      V.label(String(c.n), [xs[i], Y_UP - 1.25, 0.45], 'cam num');
    });
    var mods = {};
    up.forEach(function (c, i) { (mods[c.mod] = mods[c.mod] || []).push(i); });
    Object.keys(mods).forEach(function (m) {
      var ii = mods[m], a = xs[ii[0]], b = xs[ii[ii.length - 1]];
      var fr = add(new T.Mesh(new T.BoxGeometry(b - a + 0.95, 3.0, 0.1), mat(T, C.line, { transparent: true, opacity: 0.35 })), 'line');
      fr.position.set((a + b) / 2, Y_UP, -0.6);
      V.label(m, [(a + b) / 2, Y_UP + 2.0, 0], m === 'C1' ? 'acc' : 'up');
    });
    V.label('上排相機（玻璃上方，站在機台正面看由左到右）', [0, Y_UP + 3.1, 0], 'up');
    var lx = lo.map(function (c, i) { return (i - (lo.length - 1) / 2) * 1.25; });
    lo.forEach(function (c, i) {
      camMesh(c, lx[i], Y_LO, 'lo');
      V.label(String(c.n), [lx[i], Y_LO - 1.05, 0.45], 'cam num');
    });
    V.label('下排相機 Camera 38–55（玻璃下方）・2027/1 底兩台 SN2201 到貨後才接線', [0, Y_LO + 1.3, 0], 'lo');

    // ── 相機交換機（三區：左右小孔接相機、中間大孔接 Grab；用途照 plant.json port_groups）──
    function unmanaged(s) { return s.driver === 'none' || s.driver === 'unmanaged' || s.managed === false; }
    var sw = (D.plant.switches || []).filter(function (s) { return (s.phase === 'interim' || !s.phase) && !unmanaged(s); })[0] || { id: 'SW1', port_groups: [] };
    var swc = (D.plant.switches || []).filter(unmanaged)[0] || null;   // 控制網交換機（1G 非管理型，SW-CTRL）
    var swBody = add(API.realMesh(T, 14.5, 1.0, 3, 'black'));
    swBody.position.set(SW.x, SW.y, 0);
    reg('host:' + sw.id, swBody, { name: '相機交換機（' + (sw.model || sw.id).split('（')[0] + '）', role: '正面三區：' + (sw.port_groups || []).map(function (g) {
        return (g.short || g.label) + (g.use === 'camera' ? ' 接相機' : g.use === 'uplink100g' ? ' 接兩台 Grab（粗線）' : ' 備用');
      }).join('、') + '。相機插相機區任一孔都可以',
      lamp: '中間大孔 25、27 綠燈亮 = 100G 接通；有接相機的小孔燈亮' });
    (sw.port_groups || []).forEach(function (g) {
      var zx = ZONE[g.id]; if (zx === undefined) return;
      var key = g.use === 'camera' ? 'acc' : g.use === 'uplink100g' ? 'info' : 'off';
      // 分區色條：貼在交換機正面下緣（孔位畫在機身貼圖上，色條不擋孔）
      var z = add(new T.Mesh(API.roundBox(T, g.id === 'mid' ? 3.2 : 4.4, 0.22, 0.12, 0.05), mat(T, C[key], { roughness: 0.4 })), key);
      z.position.set(SW.x + zx, SW.y - 0.64, 1.45);
      reg('zone:' + sw.id + ':' + g.id, z, { name: '交換機' + g.label, role: g.use === 'camera' ? '相機的網路線插這一區（任一孔都可以，系統認名字）'
        : g.use === 'uplink100g' ? '大孔：上Grab 插 25、下Grab 插 27（粗線）' : '備用，不用插', ip: (g.ports || []).join('、') });
      V.label(g.short || g.label, [SW.x + zx, SW.y - 1.15, 1.6], 'port');
    });
    V.label('相機交換機', [SW.x - 9.2, SW.y, 0], 'side');

    // ── 主機：畫「接線的那一面」（Grab / Control / ip 看背面、交換機看正面），每條線都插在實際的孔上 ──
    // 孔位依原廠圖：DGX Spark 背面由左到右 電源鍵、USB-C ×4（第一個是電源）、HDMI、RJ45、左 QSFP、右 QSFP
    //   （nvidia_dgx-spark_rear.png：機身寬 16% / 21–31% / 42% / 56% / 71% / 84%）；
    // Grab 背面：主機板 I/O（LAN3 / LAN2 / LAN1、HDMI；ADLINK IMB-M47）＋ ConnectX-5 擋板直立 ① 上 ② 下；
    // 交換機 5945 正面：每欄上下兩孔，單號在上、雙號在下（25 = 中間第 1 欄上、27 = 第 2 欄上）。
    var HOSTPOS = { UpGrab: [-10, -3.5], DownGrab: [10, -3.5], 'spark-02': [-10, -9], 'spark-03': [10, -9], Control: [-22, -13] };
    var hosts = {}, ports = {};
    function P(x, y, z) { return new T.Vector3(x, y, z); }
    var PORT = { qsfp: [0.34, 0.2, 0xa9b0b8], rj45: [0.2, 0.17, 0x3a3f45], hdmi: [0.22, 0.09, 0x8d949c], usbc: [0.07, 0.035, 0x8d949c] };
    function portMesh(key, kind, x, y, z, info) {
      var d = PORT[kind];
      var cage = new T.Mesh(new T.BoxGeometry(d[0], d[1], 0.05), new T.MeshStandardMaterial({ color: d[2], metalness: 0.7, roughness: 0.35, envMapIntensity: 0.9 }));
      cage.position.set(x, y, z + 0.025); S.add(cage);
      var hole = new T.Mesh(new T.PlaneGeometry(d[0] * 0.8, d[1] * 0.62), new T.MeshBasicMaterial({ color: 0x050607 }));
      hole.position.set(x, y, z + 0.051); S.add(hole);
      if (kind === 'qsfp' || kind === 'rj45') [-1, 1].forEach(function (s) {
        var l = new T.Mesh(new T.CircleGeometry(0.022, 10), new T.MeshStandardMaterial({ color: 0x2f9e5b, emissive: 0x2fbf6b, emissiveIntensity: s < 0 ? 0.9 : 0.2 }));
        l.position.set(x + s * d[0] * 0.36, y + d[1] * 0.72, z + 0.052); S.add(l);
      });
      if (key) { ports[key] = P(x, y, z + 0.05); if (info) reg('port:' + key, cage, info); }
      return cage;
    }
    (D.plant.hosts || []).forEach(function (h) {
      var p = HOSTPOS[h.name]; if (!p) return;
      var ip = h.role === 'ip', W = ip ? 3 : 5.5, H = ip ? 1.0 : 1.8, Z = 1.5, X = p[0], Y = p[1], n = h.name;
      var m = add(API.realMesh(T, W, H, 3, ip ? 'gold' : 'grab', { face: ip ? 'sparkRear' : 'grabRear' }));
      m.position.set(X, Y, 0);
      var ctl = (h.nics || []).filter(function (x) { return x.use === 'control'; })[0];
      var nicText = (h.nics || []).filter(function (x) { return x.peer || x.uplink; }).map(function (x) {
        return x.iface + ' ' + (x.addrs || [])[0] + '（' + (USE[x.use] || x.use) + '）';
      }).join('\n');
      reg('host:' + n, m, { name: site(n) + (n !== site(n) ? '（' + n + '）' : '') + '・背面', ip: ctl ? (ctl.addrs || [])[0] : (h.agent || '').split(':')[0], role: nicText || h.role });
      var led = add(new T.Mesh(new T.SphereGeometry(0.14, 14, 14), mat(T, C.off, { emissive: new T.Color(C.off), emissiveIntensity: 0.6 })));
      led.position.set(ip ? X - 1.25 : X + 2.45, Y + (ip ? 0.3 : 0.66), Z + 0.1);
      hosts[n] = { mesh: m, led: led, pos: p };
      V.label(site(n), [X, Y + (ip ? 1.0 : 1.4), 1.6], n === 'UpGrab' || n === 'spark-02' ? 'up' : n === 'Control' ? 'acc' : 'lo');
      function u(f) { return X + f * W; }
      if (ip) {
        var yy = Y - 0.04;
        var btn = new T.Mesh(new T.CylinderGeometry(0.06, 0.06, 0.04, 16), new T.MeshStandardMaterial({ color: 0x8d949c, metalness: 0.8, roughness: 0.3 }));
        btn.rotation.x = Math.PI / 2; btn.position.set(u(-0.34), yy, Z + 0.02); S.add(btn);
        [-0.29, -0.257, -0.223, -0.19].forEach(function (f) { portMesh(null, 'usbc', u(f), yy, Z); });
        portMesh(n + '.hdmi', 'hdmi', u(-0.08), yy, Z);
        portMesh(n + '.rj45', 'rj45', u(0.06), yy, Z, { name: site(n) + ' 背面 RJ45（控制網）',
          ip: ctl ? (ctl.addrs || [])[0] : '', role: '1G 細網路線 → 控制網交換機（任一孔）' });
        portMesh(n + '.qsfpL', 'qsfp', u(0.21), yy, Z, { name: site(n) + ' 背面左 QSFP（靠網路孔那個）', role: '100G 粗線 → ' + (n === 'spark-02' ? '上Grab' : '下Grab') + ' 網卡 ①' });
        portMesh(n + '.qsfpR', 'qsfp', u(0.34), yy, Z, { name: site(n) + ' 背面右 QSFP', role: '100G 粗線 → 另一台 ip 的右 QSFP（兩台互接，小助手用）' });
        V.label('QSFP 左・右', [u(0.275), Y + 0.66, Z + 0.3], 'cam num');
      } else {
        portMesh(n + '.hdmi', 'hdmi', u(-0.41), Y - 0.36, Z);
        [0, 1, 2].forEach(function (i) {
          portMesh(i === 0 ? n + '.lan' : null, 'rj45', u(-0.36 + i * 0.06), Y + 0.32, Z, i !== 0 ? null : n !== 'Control'
            ? { name: site(n) + ' 主機板網口（LAN3 / LAN2 / LAN1 其中一個）', ip: ctl ? (ctl.addrs || [])[0] : '', role: '1G 細網路線 → 控制網交換機（任一孔）。哪一個網口：用「閃燈」找（圖上畫在最左邊只是示意）' }
            : { name: 'Control 電腦網口（示意）', ip: ctl ? (ctl.addrs || [])[0] : '', role: '1G 細網路線 → 控制網交換機（任一孔）。哪一個網口：Windows「網路連線」顯示「已連線」那個' });
        });
        [-0.36, -0.3].forEach(function (f) { portMesh(null, 'usbc', u(f), Y - 0.12, Z); });
        if (h.role === 'grab') {
          var br = add(API.realMesh(T, 0.42, 1.55, 0.04, 'metal', { face: 'none' })); br.position.set(u(0.28), Y, Z + 0.02);
          portMesh(n + '.nic1', 'qsfp', u(0.28), Y + 0.36, Z + 0.04, { name: site(n) + ' 網卡「1」孔（上）', role: '100G 粗線 → ' + (n === 'UpGrab' ? '上ip' : '下ip') + ' 背面左 QSFP' });
          portMesh(n + '.nic2', 'qsfp', u(0.28), Y - 0.36, Z + 0.04, { name: site(n) + ' 網卡「2」孔（下）', role: '100G 粗線 → 交換機中間大孔 ' + (n === 'UpGrab' ? '25' : '27') });
          V.label('1', [u(0.28) + 0.4, Y + 0.36, Z + 0.2], 'cam num');
          V.label('2', [u(0.28) + 0.4, Y - 0.36, Z + 0.2], 'cam num');
        }
      }
    });
    // 交換機孔位（和 three_pages.js 的 switch 貼圖同一套比例）
    var SWPW = 14.5 - 0.144, SWPH = 1.0 - 0.144;
    function swPort(num) {
      var big = num >= 25 && num <= 32, k, cx, bw, nn;
      if (big) { k = num - 25; cx = 0.5; bw = 0.2; nn = 4; } else if (num >= 33) { k = num - 33; cx = 0.817; bw = 0.28; nn = 12; } else { k = num - 1; cx = 0.183; bw = 0.28; nn = 12; }
      var col = Math.floor(k / 2), top = k % 2 === 0, ch = big ? 0.3 : 0.26;
      var uu = cx - bw / 2 + (col + 0.5) * bw / nn, vv = (top ? 0.2 : 0.55) + ch / 2;
      return P(SW.x + (uu - 0.5) * SWPW, SW.y + (0.5 - vv) * SWPH, 1.505);
    }
    V.label('25', [swPort(25).x, SW.y + 0.78, 1.6], 'cam num');
    V.label('27', [swPort(27).x, SW.y + 0.78, 1.6], 'cam num');
    // 控制網交換機（Addis 2026-12-09）：1G 非管理型，插上就通。Control、上ip、下ip、上Grab、下Grab 的細網路線都插這台
    //（任一孔都可以；圖上 1–5 號孔的順序只是示意，照線不交叉排）
    var SWC = { x: 0, y: -13.6, w: 7, h: 0.7 }, CTLPORT = { Control: 1, UpGrab: 2, 'spark-02': 3, DownGrab: 4, 'spark-03': 5 };
    if (swc) {
      var cs = add(API.realMesh(T, SWC.w, SWC.h, 2, 'panel', { face: 'none' })); cs.position.set(SWC.x, SWC.y, 0);
      var members = (D.plant.hosts || []).filter(function (h) {
        return (h.nics || []).some(function (x) { return x.uplink && x.uplink.switch === swc.id; });
      }).map(function (h) {
        var c = (h.nics || []).filter(function (x) { return x.uplink && x.uplink.switch === swc.id; })[0];
        return site(h.name) + ' ' + ((c.addrs || [])[0] || '').split('/')[0];
      });
      reg('host:' + swc.id, cs, { name: '控制網交換機（' + (swc.model || swc.id).split('（')[0] + '）', ip: '192.168.10.0/24（MTU 1500）',
        role: '非管理型：插上就通、不用設定、沒有管理介面。接：' + members.join('、') + '。任一孔都可以',
        lamp: '有接線的孔燈亮 = 接通；全部不亮 → 看交換機電源' });
      for (var q = 1; q <= 8; q++) {
        portMesh(q <= 5 ? 'swc.' + q : null, 'rj45', SWC.x + (-0.5 + (q - 0.5) / 8) * SWC.w * 0.9, SWC.y + 0.05, 1.0);
      }
      V.label('控制網交換機（1G，插上就通）192.168.10.x：Control .1・上ip .11・下ip .12・上Grab .21・下Grab .22', [SWC.x, SWC.y - 0.55, 1.2], 'port');
    }
    var KVM = [-22, -6.5];
    var kvm = add(API.realMesh(T, 4, 0.7, 2, 'black', { face: 'kvmRear' })); kvm.position.set(KVM[0], KVM[1], 0);
    reg('host:kvm', kvm, { name: 'KVM 切換器（ATEN CS784H）・背面', role: '一套螢幕鍵盤切三台：1 = Control、2 = 上Grab、3 = 下Grab（按 Scroll Lock 兩下 + 數字 + Enter）',
      lamp: '正面亮燈的號碼 = 現在畫面是哪一台' });
    V.label('KVM', [KVM[0], KVM[1] + 0.9, 1.2], 'side');
    function kvmPort(k) { return P(KVM[0] + (-0.36 + (k - 1) * 0.16) * 4, KVM[1] - 0.04, 1.0); }
    for (var kk = 1; kk <= 4; kk++) { var kp = kvmPort(kk); portMesh('kvm.' + kk, 'hdmi', kp.x, kp.y, 1.0); }
    portMesh(null, 'hdmi', KVM[0] + 0.36 * 4, KVM[1] - 0.04, 1.0);

    // ── 線：直角走線、圓角轉彎、兩端插頭；不同用途走不同前後層，不會穿過機器 ──
    var links = {};
    function cable(id, pts, key, r, kinds, info) {
      var path = API.route(T, pts, Math.max(0.22, r * 4));
      var len = path.getLength();
      var m = add(new T.Mesh(new T.TubeGeometry(path, Math.max(32, Math.round(len * 14)), r, r > 0.05 ? 12 : 7, false), mat(T, C[key], { roughness: 0.42 })), key);
      if (kinds) [0, 1].forEach(function (e) {
        var k = kinds[e]; if (!k) return;
        var a = e ? pts[pts.length - 1] : pts[0], b = e ? pts[pts.length - 2] : pts[1];
        API.plug(T, k, a, b.clone().sub(a), m, m.material);
      });
      if (id) { reg(id, m, info); links[id] = m; }
      return m;
    }
    // 從孔口往前拉到 L 層 → 經過 mids（[x, y]）→ 到目的孔前面 → 插進去
    function lane(a, b, L, mids) {
      var pts = [a, P(a.x, a.y, L)];
      (mids || []).forEach(function (q) { pts.push(P(q[0], q[1], L)); });
      pts.push(P(b.x, b.y, L), b);
      return pts;
    }
    function peerIp(peer) {
      var h = (D.plant.hosts || []).filter(function (x) { return x.name === peer.host; })[0];
      var n = h && (h.nics || []).filter(function (x) { return x.iface === peer.iface; })[0];
      return n ? (n.addrs || [])[0] : peer.host;
    }

    // 相機網路線：每台相機一條，從相機後端（鏡頭的另一頭）出線 → 線槽 → 交換機相機區（plant.json port_groups use=camera）
    // 現階段（2027/1 底前）只接上排 37 台到這台 5945；下排 18 台等兩台 SN2201 到貨後才接（Addis 2026-12-08）
    function linked(c) { return c.row === 'up'; }
    var TRAY = { y: 5.6, h: 0.5, z: -0.6, d: 1.2 };
    var trayW = xs[xs.length - 1] - xs[0] + 2;
    var tray = add(API.realMesh(T, trayW, TRAY.h, TRAY.d, 'metal', { face: 'tray', metalness: 0.6, roughness: 0.45 }));
    tray.position.set((xs[0] + xs[xs.length - 1]) / 2, TRAY.y, TRAY.z);
    var camZones = (sw.port_groups || []).filter(function (g) { return g.use === 'camera'; });
    var zoneText = camZones.map(function (g) { return g.short || g.label; }).join('、') || '相機區';
    reg('tray', tray, { name: '相機網路線線槽', role: '每台相機一條網路線，經線槽到交換機' + zoneText + '小孔（任一孔都可以，系統認相機名字）' });
    var lineMat = {};
    function drop(c, px, py) {
      var key = c.row === 'up' ? 'up' : 'lo', top = TRAY.y + TRAY.h / 2;
      // 上排：鏡頭朝下 → 網路孔在上端；往上、往後繞，從相機後面下到線槽
      var pts = [P(px, py + 0.66, -0.12), P(px, py + 1.0, -0.12), P(px, py + 1.0, -1.0), P(px, top - 0.05, -1.0)];
      var m = cable(null, pts, key, 0.028, ['rj45', null]);
      lineMat[c.n] = [m.material, key];
    }
    up.forEach(function (c, i) { if (linked(c)) drop(c, xs[i], Y_UP); });
    // 線槽 → 相機區小孔：右邊 33–56 先、再左邊 1–24（任一孔都對；圖上依序排只是示意）
    function portNums(g) {
      var out = [];
      (g.ports || []).forEach(function (r) { var m = String(r).match(/(\d+)(?:-(\d+))?$/); if (!m) return; for (var q = +m[1]; q <= +(m[2] || m[1]); q++) out.push(q); });
      return out;
    }
    var order = camZones.slice().sort(function (a, b) { return (b.id === 'right') - (a.id === 'right'); });
    var free = [];
    order.forEach(function (g) { portNums(g).forEach(function (q) { free.push([q, g]); }); });
    var nLinked = D.cams.filter(linked).length;
    free.slice(0, nLinked).forEach(function (pq) {
      var pn = pq[0], sp = swPort(pn), L = pn % 2 ? 2.0 : 2.25;
      var lead = cable(null, [P(sp.x, TRAY.y - TRAY.h / 2 + 0.05, TRAY.z), P(sp.x, SW.y + 1.0, TRAY.z), P(sp.x, SW.y + 1.0, L), P(sp.x, sp.y, L), sp], 'acc', 0.028, [null, 'sfp']);
      reg('lead:' + pn, lead, { name: '相機網路線 → 交換機' + (pq[1].label || pq[1].id) + ' ' + pn, role: zoneText + '小孔任一孔都可以（系統靠相機名字認，不靠孔號）' });
    });

    // 主機網卡（依 plant.json 的 nics；ip 兩台互接在系統裡有兩個名稱，實際是同一條線）
    // 控制網走線：外側的線（上Grab、下ip）走下層 -12.6、內側（上ip、下Grab）走上層 -12.1，Control 從左邊 -13.05 進來 → 五條不交叉
    var CTLY = { UpGrab: -12.6, 'spark-02': -12.1, DownGrab: -12.1, 'spark-03': -12.6, Control: -13.05 };
    var CTLL = { UpGrab: 1.75, 'spark-02': 1.65, DownGrab: 1.65, 'spark-03': 1.75, Control: 1.55 };
    var p2p = {};
    (D.plant.hosts || []).forEach(function (h) {
      if (!hosts[h.name]) return;
      var n0 = h.name;
      (h.nics || []).forEach(function (n) {
        var id = 'nic:' + n0 + ':' + n.iface, ip = (n.addrs || [])[0] || '';
        if (n.uplink && n.uplink.switch === sw.id && ports[n0 + '.nic2']) {
          var num = +(((n.uplink.port || '').match(/(\d+)$/) || [])[1] || 0);
          if (!num) return;
          cable(id, lane(ports[n0 + '.nic2'], swPort(num), 2.5, [[ports[n0 + '.nic2'].x, -0.7], [swPort(num).x, -0.7]]), 'info', 0.085, ['dac', 'dac'],
            { name: site(n0) + ' 網卡「2」→ 交換機中間大孔 ' + num, ip: ip, role: '100G 粗線（DAC）。相機網（' + n.iface + '）' });
        } else if (n.use === 'rdma' && n.peer && h.role === 'grab' && ports[n0 + '.nic1'] && ports[n.peer.host + '.qsfpL']) {
          var a = ports[n0 + '.nic1'], b = ports[n.peer.host + '.qsfpL'];
          cable(id, lane(a, b, 2.05, [[a.x, -6.3], [b.x, -6.3]]), n0 === 'UpGrab' ? 'up' : 'lo', 0.085, ['dac', 'dac'],
            { name: site(n0) + ' 網卡「1」→ ' + site(n.peer.host) + ' 背面左 QSFP', ip: ip + ' ↔ ' + peerIp(n.peer), role: '100G 粗線（DAC）。取像直連：上Grab 一定接上ip、下Grab 一定接下ip（不能對調）' });
        } else if (n.use === 'p2p' && n.peer && hosts[n.peer.host]) {
          var pk = [n0, n.peer.host].sort().join('|');
          (p2p[pk] = p2p[pk] || { a: [n0, n.peer.host].sort()[0], b: [n0, n.peer.host].sort()[1], addr: [] });
          if (n0 === p2p[pk].a) p2p[pk].addr.push(n.iface + ' ' + ip + ' ↔ ' + peerIp(n.peer));
        } else if (n.use === 'control' && swc && n.uplink && n.uplink.switch === swc.id && CTLPORT[n0]) {
          var src = ports[n0 + '.lan'] || ports[n0 + '.rj45'], dst = ports['swc.' + CTLPORT[n0]];
          if (!src || !dst) return;
          cable(id, lane(src, dst, CTLL[n0], [[src.x, CTLY[n0]], [dst.x, CTLY[n0]]]), 'ctl', 0.045, ['rj45', 'rj45'],
            { name: site(n0) + ' ' + n.iface + ' → 控制網交換機', ip: ip + '（控制網 192.168.10.0/24、MTU ' + (n.mtu || 1500) + '）',
              role: '1G 細網路線。交換機那頭任一孔都可以（非管理型、不用設定）' });
        }
      });
    });
    Object.keys(p2p).forEach(function (k) {
      var q = p2p[k], a = ports[q.a + '.qsfpR'], b = ports[q.b + '.qsfpR'];
      if (!a || !b) return;
      cable('nic:' + q.a + ':p2p', lane(a, b, 1.9, [[a.x, -10.4], [b.x, -10.4]]), 'ink2', 0.085, ['dac', 'dac'],
        { name: site(q.a) + ' 右 QSFP ↔ ' + site(q.b) + ' 右 QSFP（一條線）', ip: q.addr.join('\n'), role: '100G 粗線（DAC）。只給小助手用；系統裡這個孔有兩個名稱、兩組位址' });
    });
    // KVM → 各台 HDMI（實際是一條 HDMI + 一條 USB，圖上畫 HDMI）
    var KVMR = { Control: [1, -11.6], UpGrab: [2, -5.2], DownGrab: [3, -5.6] };
    Object.keys(KVMR).forEach(function (hn) {
      var t = ports[hn + '.hdmi']; if (!t) return;
      var a = ports['kvm.' + KVMR[hn][0]], y = KVMR[hn][1];
      cable('hdmi:' + hn, lane(a, t, 1.6, [[a.x, y], [t.x, y]]), 'off', 0.05, ['hdmi', 'hdmi'],
        { name: 'KVM 背面 ' + KVMR[hn][0] + ' 號 → ' + site(hn) + ' HDMI', role: 'HDMI + USB（螢幕、鍵盤、滑鼠）' });
    });

    // ── 狀態顏色、閃燈 ──
    var state = { cams: {}, hosts: {} }, marks = [], blinkOn = false, timer = 0;
    var STC = { ok: 'ok', bad: 'bad', warn: 'warn', off: 'off', 'new': 'acc' };
    function applyState() {
      Object.keys(objs).forEach(function (id) {
        if (id.indexOf('cam:') !== 0) return;
        var n = id.slice(4), st = state.cams[n], key = STC[st] || camKey[n];
        objs[id].material.color.set(C[key]);
        if (lineMat[n]) { lineMat[n][0].color.set(C[st ? key : lineMat[n][1]]); lineMat[n][0].opacity = st === 'off' ? 0.15 : 0.55; }
      });
      Object.keys(hosts).forEach(function (h) {
        var st = state.hosts[h], key = STC[st] || 'off';
        hosts[h].led.material.color.set(C[key]); hosts[h].led.material.emissive.set(C[key]);
      });
      V.req();
    }
    function clearMarks() {
      marks.forEach(function (m) { if (m.material.emissive) m.material.emissive.setHex(0); });
      marks = []; clearInterval(timer); timer = 0; V.req();
    }
    function mark(ids, color) {
      clearMarks();
      ids.forEach(function (id) { if (objs[id]) marks.push(objs[id]); });
      var c = new T.Color(C[color]);
      timer = setInterval(function () {
        blinkOn = !blinkOn;
        marks.forEach(function (m) { if (m.material.emissive) m.material.emissive.copy(blinkOn ? c : new T.Color(0)); });
        V.req();
      }, 450);
    }
    var st = box.querySelector('.three-status');
    function setStatus(text, cls) { if (st) { st.textContent = text || ''; st.className = 'three-status ' + (cls || ''); st.hidden = !text; } }

    function handle(m) {
      if (!m || typeof m !== 'object') return;
      if (m.type === 'state') { state.cams = m.cams || {}; state.hosts = m.hosts || {}; applyState(); }
      else if (m.type === 'highlight') { askMode = null; mark(m.ids || [], 'bad'); setStatus(m.text || '', 'bad'); }
      else if (m.type === 'ask') {
        askMode = { free: (m.free || []).map(Number) };
        mark(askMode.free.map(function (n) { return 'cam:' + n; }), 'ok');
        setStatus(m.text || '這台新相機裝在哪？點閃綠燈的位置', 'acc');
        setMode('2d');
      } else if (m.type === 'clear') { askMode = null; clearMarks(); setStatus('', ''); }
      else if (m.type === 'mode') setMode(m.mode === '3d' ? '3d' : '2d');
    }
    API.setup3d = { handle: handle };
    if (window.chrome && window.chrome.webview) window.chrome.webview.addEventListener('message', function (e) { handle(e.data); });

    // 整張圖（寬約 53（Control、KVM 在最左）、高約 32）剛好放進畫面：窄的面板（Control 左半邊）要拉遠，不然左右被切掉
    function fitR() {
      var el = V.renderer.domElement, asp = (el.clientWidth || 16) / (el.clientHeight || 9);
      var vf = 42 * Math.PI / 180, hf = 2 * Math.atan(Math.tan(vf / 2) * asp);
      return Math.max(26.5 / Math.tan(hf / 2), 16.5 / Math.tan(vf / 2)) + 2;
    }
    window.addEventListener('resize', function () { if (V.locked) V.setView({ r: fitR(), th: 0, ph: Math.PI / 2 - 0.02 }); });
    function setMode(mode) {
      var two = mode === '2d';
      V.locked = two;
      box.classList.toggle('mode-3d', !two);
      var r = fitR();
      V.setView(two ? { r: r, th: 0, ph: Math.PI / 2 - 0.02 } : { r: r * 1.12, th: 0.5, ph: 1.0 });
      box.querySelectorAll('[data-mode]').forEach(function (b) { b.classList.toggle('on', b.getAttribute('data-mode') === mode); });
      V.show(null);
    }
    box.querySelectorAll('[data-mode]').forEach(function (b) { b.addEventListener('click', function () { setMode(b.getAttribute('data-mode')); }); });
    function retint() {
      colors(); S.background = new T.Color(C.bg);
      tinted.forEach(function (p) { p[0].material.color.set(C[p[1]]); });
      applyState();
    }
    new MutationObserver(retint).observe(document.documentElement, { attributes: true, attributeFilter: ['data-theme'] });
    V.catcher(120, 70, -1.4, 0.26);   // 正視圖後面的影子：看得出前後
    V.shadows();
    setMode('2d');
    V.size(); V.render();

    // 示範（沒有 Control 時；手冊截圖 / headless 驗證）
    var demo = (location.search.match(/[?&]demo=(\w+)/) || [])[1] || box.getAttribute('data-demo');
    if (demo) {
      var cams = {};
      // 現階段下排還沒接（灰）；上排 22 沒看到、21 要注意
      D.cams.forEach(function (c) { cams[c.n] = !linked(c) ? 'off' : c.n === 22 ? 'bad' : c.n === 21 ? 'warn' : 'ok'; });
      handle({ type: 'state', cams: cams, hosts: { UpGrab: 'ok', DownGrab: 'ok', 'spark-02': 'ok', 'spark-03': 'ok', Control: 'ok' } });
      if (demo === 'guide') handle({ type: 'highlight', ids: ['cam:22', 'zone:' + sw.id + ':right'], text: 'Camera 22（M4_4）沒看到：看相機背面燈、交換機那一孔的燈' });
      if (demo === 'ask') handle({ type: 'ask', free: [22], text: '這台新相機裝在哪？點閃綠燈的位置' });
      if (demo === '3d') setMode('3d');
    }
    post({ type: 'ready' });
    return true;
  }
  API.scenes.plant = buildPlant;
})();
