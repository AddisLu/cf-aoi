/* CF-AOI 全機接線圖（2026-12-08）：Control「裝機設定」內嵌（WebView2）與操作手冊共用同一支。
   資料 window.SETUP3D_DATA = { plant: tools/plant/plant.json 的 hosts / switches, cams: [{n, name, ccd, mod, row}] }
   （build_setup3d.py / build_manual.py 建置時帶入，離線可用）。
   場景：上排 37 台（依模組分組，寫 M 名稱）、下排 18 台 → 相機交換機右區；兩台 Grab → 交換機中間大孔；
        Grab ↔ ip（Spark）100G 直連；兩台 ip 互連；控制網（Control、Grab、下ip）；KVM HDMI。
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
  var USE = { rdma: '取像直連 100G（粗線）', camera: '相機網', control: '控制網（細網路線）', p2p: '兩台 ip 互連 100G（粗線）' };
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
    var V = API.makeView(box, { r: 46, th: 0, ph: Math.PI / 2 - 0.02, target: [0, -1, 0], rMin: 12, rMax: 110, fov: 42,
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
      var g = add(API.boxMesh(T, 0.72, 1.3, 0.8, C[key]), key);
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
      V.label(String(c.n), [xs[i], Y_UP - 1.05, 0.45], 'cam num');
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
    V.label('下排相機 Camera 38–55（玻璃下方）', [0, Y_LO + 1.3, 0], 'lo');

    // ── 相機交換機（三區：左 小孔備用、中 大孔接 Grab、右 小孔接相機）──
    var sw = (D.plant.switches || []).filter(function (s) { return s.phase === 'interim' || !s.phase; })[0] || { id: 'SW1', port_groups: [] };
    var swBody = add(API.realMesh(T, 14.5, 1.0, 3, 'black'));
    swBody.position.set(SW.x, SW.y, 0);
    reg('host:' + sw.id, swBody, { name: '相機交換機（' + (sw.model || sw.id).split('（')[0] + '）', role: '正面三區：左 小孔 備用、中間 大孔 接兩台 Grab、右 小孔 接相機（任一孔都可以）',
      lamp: '中間大孔 25、27 綠燈亮 = 100G 接通；右區相機孔有亮' });
    (sw.port_groups || []).forEach(function (g) {
      var zx = ZONE[g.id]; if (zx === undefined) return;
      var key = g.use === 'camera' ? 'acc' : g.use === 'uplink100g' ? 'info' : 'off';
      var z = add(new T.Mesh(new T.BoxGeometry(g.id === 'mid' ? 3.2 : 4.4, 0.5, 0.1), mat(T, C[key])), key);
      z.position.set(SW.x + zx, SW.y, 1.56);
      reg('zone:' + sw.id + ':' + g.id, z, { name: '交換機' + g.label, role: g.use === 'camera' ? '相機的網路線插這一區（任一孔都可以，系統認名字）'
        : g.use === 'uplink100g' ? '大孔：上Grab 插 25、下Grab 插 27（粗線）' : '備用，不用插', ip: (g.ports || []).join('、') });
      V.label(g.short || g.label, [SW.x + zx, SW.y - 1.0, 1.6], 'port');
    });
    V.label('相機交換機', [SW.x - 9.2, SW.y, 0], 'side');

    // ── 主機 ──
    var HOSTPOS = { UpGrab: [-10, -3.5], DownGrab: [10, -3.5], 'spark-02': [-10, -9], 'spark-03': [10, -9], Control: [-22, -13] };
    var hosts = {};
    (D.plant.hosts || []).forEach(function (h) {
      var p = HOSTPOS[h.name]; if (!p) return;
      var kind = h.role === 'ip' ? 'gold' : 'grab';
      var m = add(API.realMesh(T, h.role === 'ip' ? 3 : 5.5, h.role === 'ip' ? 1.0 : 1.8, 3, kind));
      m.position.set(p[0], p[1], 0);
      var ctl = (h.nics || []).filter(function (n) { return n.use === 'control'; })[0];
      var nicText = (h.nics || []).filter(function (n) { return n.peer || n.uplink; }).map(function (n) {
        return n.iface + ' ' + (n.addrs || [])[0] + '（' + (USE[n.use] || n.use) + '）';
      }).join('\n');
      reg('host:' + h.name, m, { name: site(h.name) + (h.name !== site(h.name) ? '（' + h.name + '）' : ''),
        ip: ctl ? (ctl.addrs || [])[0] : (h.agent || '').split(':')[0], role: nicText || h.role });
      var led = add(new T.Mesh(new T.SphereGeometry(0.22, 14, 14), mat(T, C.off, { emissive: new T.Color(C.off), emissiveIntensity: 0.6 })));
      led.position.set(p[0] + (h.role === 'ip' ? 1.2 : 2.4), p[1] + 0.3, 1.6);
      hosts[h.name] = { mesh: m, led: led, pos: p };
      V.label(site(h.name), [p[0], p[1] + (h.role === 'ip' ? 1.0 : 1.4), 1.6], h.name === 'UpGrab' || h.name === 'spark-02' ? 'up' : h.name === 'Control' ? 'acc' : 'lo');
    });
    // 控制網交換器（非網管）與 KVM
    var CSW = [0, -14.5];
    var csw = add(API.realMesh(T, 6, 0.6, 2, 'panel')); csw.position.set(CSW[0], CSW[1], 0);
    reg('host:ctlsw', csw, { name: '控制網交換器（一般網路交換器）', role: 'Control、上Grab、下Grab、下ip 的細網路線都插這台（任一孔）' });
    V.label('控制網交換器', [CSW[0], CSW[1] - 0.9, 1.2], 'side');
    var KVM = [-22, -6.5];
    var kvm = add(API.realMesh(T, 4, 0.7, 2, 'black')); kvm.position.set(KVM[0], KVM[1], 0);
    reg('host:kvm', kvm, { name: 'KVM 切換器（ATEN CS784H）', role: '一套螢幕鍵盤切三台：1 = Control、2 = 上Grab、3 = 下Grab（按 Scroll Lock 兩下 + 數字 + Enter）',
      lamp: '前面亮燈的號碼 = 現在畫面是哪一台' });
    V.label('KVM', [KVM[0], KVM[1] + 0.9, 1.2], 'side');

    // ── 線 ──
    var links = {};
    function tube(id, a, b, key, r, lift, info) {
      var p0 = new T.Vector3(a[0], a[1], a[2] || 1), p1 = new T.Vector3(b[0], b[1], b[2] || 1);
      var mid = p0.clone().lerp(p1, 0.5); mid.z += lift || 1.5;
      var cur = new T.CatmullRomCurve3([p0, mid, p1]);
      var m = add(new T.Mesh(new T.TubeGeometry(cur, 32, r, 8, false), mat(T, C[key])), key);
      if (id) { reg(id, m, info); links[id] = m; }
      return m;
    }
    // 相機 → 交換機右區（細線，一台一條）
    var lineMat = {};
    function thin(c, px, py) {
      var key = c.row === 'up' ? 'up' : 'lo';
      var tx = SW.x + ZONE.right + ((c.n % 9) - 4) * 0.42;
      var g = new T.BufferGeometry().setFromPoints([new T.Vector3(px, py - 0.65, 0), new T.Vector3(px, (py + SW.y) / 2 + 1, 0.4), new T.Vector3(tx, SW.y + 0.5, 1.2)]);
      var lm = new T.LineBasicMaterial({ color: new T.Color(C[key]), transparent: true, opacity: 0.45 });
      var L = new T.Line(g, lm); S.add(L); lineMat[c.n] = [lm, key];
    }
    up.forEach(function (c, i) { thin(c, xs[i], Y_UP); });
    lo.forEach(function (c, i) { thin(c, lx[i], Y_LO); });
    // 主機網卡
    (D.plant.hosts || []).forEach(function (h) {
      var a = hosts[h.name]; if (!a) return;
      (h.nics || []).forEach(function (n) {
        var id = 'nic:' + h.name + ':' + n.iface, ip = (n.addrs || [])[0] || '';
        if (n.uplink && n.uplink.switch === sw.id) {
          var port = n.uplink.port || '', num = (port.match(/(\d+)$/) || [])[1] || '';
          tube(id, [a.pos[0] * 0.55, a.pos[1] + 0.9], [SW.x + ZONE.mid + (h.name === 'UpGrab' ? -0.8 : 0.8), SW.y - 0.5], 'info', 0.2, 1.2,
            { name: site(h.name) + ' 網卡 ' + n.iface + ' → 交換機中間大孔 ' + num, ip: ip, role: '粗線（100G）。相機網' });
        } else if (n.use === 'rdma' && n.peer && hosts[n.peer.host] && h.role === 'grab') {
          var b = hosts[n.peer.host].pos;
          tube(id, [a.pos[0], a.pos[1] - 0.9], [b[0], b[1] + 0.5], h.name === 'UpGrab' ? 'up' : 'lo', 0.24, 1.0,
            { name: site(h.name) + ' 網卡 ① → ' + site(n.peer.host) + ' 背面左 QSFP', ip: ip + ' ↔ ' + peerIp(n.peer), role: '粗線（100G）。取像直連：上Grab 一定接上ip、下Grab 一定接下ip（不能對調）' });
        } else if (n.use === 'p2p' && n.peer && h.name < n.peer.host && hosts[n.peer.host]) {
          var b2 = hosts[n.peer.host].pos, k = n.iface.indexOf('P2') >= 0 ? 1 : -1;
          tube(id, [a.pos[0] + 1.5, a.pos[1] + 0.3 * k], [b2[0] - 1.5, b2[1] + 0.3 * k], 'ink2', 0.16, 0.6 + k * 0.4,
            { name: '上ip ↔ 下ip 互連（' + n.iface + '）', ip: ip + ' ↔ ' + peerIp(n.peer), role: '粗線（100G）。只給小助手用' });
        } else if (n.use === 'control') {
          var src = h.name === 'Control' ? [a.pos[0] + 1.6, a.pos[1]] : [a.pos[0] + (h.role === 'ip' ? 0 : -1.5), a.pos[1] - (h.role === 'ip' ? 0.5 : 0.9)];
          tube(id, src, [CSW[0] + (a.pos[0] < 0 ? -2 : 2), CSW[1] + 0.3], 'ctl', 0.1, 0.8,
            { name: site(h.name) + ' ' + n.iface + ' → 控制網交換器', ip: ip, role: '細網路線（控制網）' });
        }
      });
    });
    function peerIp(peer) {
      var h = (D.plant.hosts || []).filter(function (x) { return x.name === peer.host; })[0];
      var n = h && (h.nics || []).filter(function (x) { return x.iface === peer.iface; })[0];
      return n ? (n.addrs || [])[0] : peer.host;
    }
    // KVM HDMI（虛線感：細管）
    [['Control', '1'], ['UpGrab', '2'], ['DownGrab', '3']].forEach(function (p) {
      var h = hosts[p[0]]; if (!h) return;
      tube('hdmi:' + p[0], [KVM[0] + 1.5, KVM[1] - 0.3 * (+p[1] - 2)], [h.pos[0] - (p[0] === 'Control' ? 0 : 2.6), h.pos[1] + (p[0] === 'Control' ? 0.9 : 0)], 'off', 0.07, 0.5,
        { name: 'KVM ' + p[1] + ' 號 → ' + site(p[0]), role: 'HDMI + USB（螢幕、鍵盤、滑鼠）' });
    });

    // ── 狀態顏色、閃燈 ──
    var state = { cams: {}, hosts: {} }, marks = [], blinkOn = false, timer = 0;
    var STC = { ok: 'ok', bad: 'bad', warn: 'warn', off: 'off', 'new': 'acc' };
    function applyState() {
      Object.keys(objs).forEach(function (id) {
        if (id.indexOf('cam:') !== 0) return;
        var n = id.slice(4), st = state.cams[n], key = STC[st] || camKey[n];
        objs[id].material.color.set(C[key]);
        if (lineMat[n]) { lineMat[n][0].color.set(C[st ? key : lineMat[n][1]]); lineMat[n][0].opacity = st === 'off' ? 0.15 : 0.45; }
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
    setMode('2d');
    V.size(); V.render();

    // 示範（沒有 Control 時；手冊截圖 / headless 驗證）
    var demo = (location.search.match(/[?&]demo=(\w+)/) || [])[1] || box.getAttribute('data-demo');
    if (demo) {
      var cams = {};
      D.cams.forEach(function (c) { cams[c.n] = c.n === 22 ? 'bad' : c.n === 45 ? 'off' : c.n === 21 ? 'warn' : 'ok'; });
      handle({ type: 'state', cams: cams, hosts: { UpGrab: 'ok', DownGrab: 'ok', 'spark-02': 'ok', 'spark-03': 'ok', Control: 'ok' } });
      if (demo === 'guide') handle({ type: 'highlight', ids: ['cam:22', 'zone:' + sw.id + ':right'], text: 'Camera 22（M4_4）沒看到：看相機背面燈、交換機右區的燈' });
      if (demo === 'ask') handle({ type: 'ask', free: [22, 45], text: '這台新相機裝在哪？點閃綠燈的位置' });
      if (demo === '3d') setMode('3d');
    }
    post({ type: 'ready' });
    return true;
  }
  API.scenes.plant = buildPlant;
})();
