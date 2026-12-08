/* CF-AOI 操作手冊：3D 互動頁（three.js r158，由 build_manual.py 內嵌 vendor/three-0.158.0.min.js，離線可用）。
   .three-box[data-scene=machine|wiring]：翻到該頁才建立場景（IntersectionObserver）；
   沒有 THREE、沒有 WebGL 或建立失敗 → 保留 .three-fallback 的 SVG 平面圖。
   操作：拖曳旋轉、滾輪縮放、點元件看名稱 / IP / 要看的燈號。顏色取頁面 token，切深色會跟著換。 */
(function () {
  'use strict';
  var root = document.documentElement;

  function tok(name, dflt) {
    var v = getComputedStyle(root).getPropertyValue(name).trim();
    return v || dflt;
  }
  function k() { var v = parseFloat(getComputedStyle(root).getPropertyValue('--k')); return v > 0 ? v : 1; }
  function esc(s) { return String(s).replace(/[&<>"]/g, function (c) { return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c]; }); }

  /* ── 共用：渲染器、軌道相機、點選、標籤、資訊框 ── */
  function makeView(box, opt) {
    var T = window.THREE;
    var host = box.querySelector('.three-stage');
    var renderer = new T.WebGLRenderer({ antialias: true, alpha: false, preserveDrawingBuffer: true });
    var gl = renderer.getContext();
    if (!gl) throw new Error('沒有 WebGL');
    host.appendChild(renderer.domElement);
    var scene = new T.Scene();
    var camera = new T.PerspectiveCamera(opt.fov || 40, 16 / 9, 0.1, 500);
    var target = new T.Vector3().fromArray(opt.target || [0, 0, 0]);
    var sph = { r: opt.r, th: opt.th, ph: opt.ph };
    var home = { r: opt.r, th: opt.th, ph: opt.ph };
    scene.add(new T.HemisphereLight(0xffffff, 0x8a93a3, 1.6));
    var dl = new T.DirectionalLight(0xffffff, 1.6); dl.position.set(8, 20, 12); scene.add(dl);
    var pick = [], labels = [], info = box.querySelector('.three-info'), sel = null, view;

    function place() {
      var s = Math.sin(sph.ph);
      camera.position.set(target.x + sph.r * s * Math.sin(sph.th), target.y + sph.r * Math.cos(sph.ph), target.z + sph.r * s * Math.cos(sph.th));
      camera.lookAt(target);
    }
    function size() {
      var w = host.clientWidth || 1600, h = host.clientHeight || 800;
      renderer.setPixelRatio(Math.min(2, (window.devicePixelRatio || 1) * Math.max(k(), 0.5)));
      renderer.setSize(w, h, false);
      camera.aspect = w / h; camera.updateProjectionMatrix();
    }
    var v3 = new T.Vector3();
    function render() {
      place();
      renderer.render(scene, camera);
      var w = host.clientWidth, h = host.clientHeight;
      labels.forEach(function (L) {
        v3.copy(L.pos).project(camera);
        var vis = v3.z < 1 && Math.abs(v3.x) < 1.05 && Math.abs(v3.y) < 1.05;
        L.el.style.display = vis ? '' : 'none';
        L.el.style.left = ((v3.x + 1) / 2 * w).toFixed(1) + 'px';
        L.el.style.top = ((1 - v3.y) / 2 * h).toFixed(1) + 'px';
      });
    }
    var raf = 0;
    function req() { if (!raf) raf = requestAnimationFrame(function () { raf = 0; render(); }); }

    function label(text, pos, cls) {
      var el = document.createElement('div');
      el.className = 'three-label' + (cls ? ' ' + cls : '');
      el.textContent = text;
      host.appendChild(el);
      labels.push({ el: el, pos: new T.Vector3().fromArray(pos) });
    }
    function show(o) {
      if (sel && sel.userData.restore) sel.userData.restore();
      sel = o;
      if (!o) { info.hidden = true; req(); return; }
      var d = o.userData.info;
      if (o.material && o.material.emissive) {
        var m = o.material, e0 = m.emissive.getHex();
        m.emissive.setHex(0x555555);
        o.userData.restore = function () { m.emissive.setHex(e0); };
      }
      var html = '<div class="ti-name">' + esc(d.name) + '</div>';
      if (d.ip) html += '<div class="ti-row"><span>IP</span><b class="mono">' + esc(d.ip) + '</b></div>';
      if (d.role) html += '<div class="ti-row"><span>用途</span><b>' + esc(d.role) + '</b></div>';
      if (d.lamp) html += '<div class="ti-lamp"><i></i>' + esc(d.lamp) + '</div>';
      if (d.state) html += '<div class="ti-state ' + (d.ok ? 'ok' : 'bad') + '">' + esc(d.state) + '</div>';
      info.innerHTML = html + '<button type="button" class="ti-close" aria-label="關閉">×</button>';
      info.hidden = false;
      info.querySelector('.ti-close').onclick = function () { show(null); };
      req();
    }

    // 拖曳旋轉、滾輪縮放、點選
    var cv = renderer.domElement, down = null, moved = 0, ray = new T.Raycaster(), nd = new T.Vector2();
    cv.addEventListener('pointerdown', function (e) { down = { x: e.clientX, y: e.clientY, th: sph.th, ph: sph.ph }; moved = 0; try { cv.setPointerCapture(e.pointerId); } catch (x) { /* 觸控筆 / 合成事件 */ } cv.classList.add('drag'); });
    cv.addEventListener('pointermove', function (e) {
      if (!down) return;
      var dx = e.clientX - down.x, dy = e.clientY - down.y; moved = Math.max(moved, Math.abs(dx) + Math.abs(dy));
      if (view && view.locked) return;          // 2D 正視圖：不旋轉
      var r = cv.getBoundingClientRect();
      sph.th = down.th - dx / r.width * 4.2;
      sph.ph = Math.min(Math.PI / 2 - 0.02, Math.max(0.15, down.ph - dy / r.height * 3));
      req();
    });
    function up(e) {
      if (!down) return;
      cv.classList.remove('drag');
      if (moved < 6) {
        var r = cv.getBoundingClientRect();
        nd.set((e.clientX - r.left) / r.width * 2 - 1, -((e.clientY - r.top) / r.height) * 2 + 1);
        ray.setFromCamera(nd, camera);
        var hit = ray.intersectObjects(pick, false)[0];
        // opt.onPick(物件)：回 true = 呼叫端自己處理（裝機設定「點它裝在哪」），不開資訊框
        if (!(opt.onPick && opt.onPick(hit ? hit.object : null))) show(hit ? hit.object : null);
      }
      down = null;
    }
    cv.addEventListener('pointerup', up);
    cv.addEventListener('pointercancel', function () { down = null; cv.classList.remove('drag'); });
    cv.addEventListener('wheel', function (e) {
      e.preventDefault(); e.stopPropagation();
      sph.r = Math.min(opt.rMax || 90, Math.max(opt.rMin || 8, sph.r * (e.deltaY > 0 ? 1.1 : 0.9)));
      req();
    }, { passive: false });
    box.querySelectorAll('[data-act=reset]').forEach(function (b) {
      b.addEventListener('click', function () { sph.r = home.r; sph.th = home.th; sph.ph = home.ph; show(null); req(); });
    });
    window.addEventListener('resize', function () { size(); req(); });
    document.addEventListener('fullscreenchange', function () { setTimeout(function () { size(); req(); }, 150); });

    // 切預設視角（2D / 3D 切換用）：同時當作「重設視角」的目標
    function setView(o) { home.r = sph.r = o.r; home.th = sph.th = o.th; home.ph = sph.ph = o.ph; req(); }
    view = { T: T, scene: scene, pick: pick, label: label, req: req, render: render, size: size, show: show, renderer: renderer,
      setView: setView, locked: false };
    return view;
  }

  function mat(T, color, extra) {
    var o = { color: new T.Color(color), roughness: 0.55, metalness: 0.1 };
    if (extra) for (var key in extra) o[key] = extra[key];
    return new T.MeshStandardMaterial(o);
  }
  function boxMesh(T, w, h, d, color) { return new T.Mesh(new T.BoxGeometry(w, h, d), mat(T, color)); }
  /* 實物材質（依 vendor_img/ 原廠產品圖取色；不跟深淺色主題變）：
     DGX Spark 金色機身（nvidia_dgx-spark_front.jpg / _stack.jpg）、HPE 5945 黑色 1U（hpe_5945_front.png）、
     網卡擋板與 QSFP 籠銀色金屬（nvidia_cx5_dual_bracket.png / nvidia_cx6dx_dual_bracket.png）、DAC 黑線藍拉環（nvidia_mcp1600_dac.jpg） */
  var REAL = { gold: 0xe0c48a, goldDark: 0x9c8250, black: 0x1f2328, panel: 0x2c3138, metal: 0xc4c9cf, port: 0x15181c,
    grab: 0x3b4148, dac: 0x202326, tab: 0x2f5bd3 };
  function realMesh(T, w, h, d, key, extra) {
    var o = { metalness: key === 'gold' || key === 'metal' ? 0.25 : 0.1, roughness: key === 'gold' ? 0.5 : 0.6 };
    if (extra) for (var k in extra) o[k] = extra[k];
    return new T.Mesh(new T.BoxGeometry(w, h, d), mat(T, REAL[key], o));
  }

  /* ── 機台 3D：上排 37、下排 18 台相機、玻璃、機櫃 ── */
  function buildMachine(box) {
    var V = makeView(box, { r: 47, th: 0.72, ph: 1.1, target: [5, -0.5, 1], rMin: 12, rMax: 120 });
    var T = V.T, S = V.scene, C = {};
    function colors() {
      C = { bg: tok('--card2', '#f4f6f9'), up: tok('--upper', '#6a3cb4'), lo: tok('--lower', '#a1306a'), acc: tok('--acc', '#0a58a8'),
        info: tok('--info', '#086a74'), ink2: tok('--ink2', '#4a5465'), line: tok('--line', '#c3cbd6'), ok: tok('--ok', '#1b7436'), card: tok('--card', '#fff') };
    }
    colors();
    S.background = new T.Color(C.bg);
    var tinted = [];   // [mesh, token key]
    function add(m, key) { S.add(m); if (key) tinted.push([m, key]); return m; }

    // 地板與機架
    var floor = add(new T.Mesh(new T.PlaneGeometry(70, 40), mat(T, C.line, { roughness: 1 })), 'line');
    floor.rotation.x = -Math.PI / 2; floor.position.y = -6;
    var glass = add(new T.Mesh(new T.BoxGeometry(30, 0.08, 18), mat(T, C.acc, { transparent: true, opacity: 0.18 })), 'acc');
    glass.position.y = 0;
    [[-16, -1], [16, -1], [-16, 1], [16, 1]].forEach(function (p) {
      var post = add(boxMesh(T, 0.6, 12, 0.6, C.ink2), 'ink2'); post.position.set(p[0], 0, p[1] * 1.2);
    });
    var beamU = add(boxMesh(T, 33, 0.5, 0.8, C.ink2), 'ink2'); beamU.position.set(0, 4.6, 0);
    var beamL = add(boxMesh(T, 33, 0.5, 0.8, C.ink2), 'ink2'); beamL.position.set(0, -4.6, 0);
    V.label('上排 37 台（玻璃上方）', [0, 6.6, 0], 'up');
    V.label('下排 18 台（玻璃下方）', [0, -6.4, 0], 'lo');
    V.label('玻璃', [-12, 0.6, 7], 'muted');

    function camera(x, y, down, i, upper) {
      var g = boxMesh(T, 0.62, 1.3, 0.7, upper ? C.up : C.lo);
      g.position.set(x, y, 0);
      var n = upper ? i + 1 : 38 + i, nn = (n < 10 ? '0' : '') + n;
      g.userData.info = upper
        ? { name: 'CCD' + nn + '（上排）', ip: '192.168.5.' + n, role: 'Basler raL8192 線掃相機', lamp: '相機背面網路孔：綠燈亮 = 有接通、黃燈亮 = 在傳影像' }
        : { name: 'CCD' + nn + '（下排）', ip: '192.168.4.' + n, role: 'L803K 經 iPORT', lamp: '相機背面狀態燈：橘燈恆亮 = 正常' };
      add(g, upper ? 'up' : 'lo'); V.pick.push(g);
      var lens = add(new T.Mesh(new T.CylinderGeometry(0.18, 0.22, 0.5, 16), mat(T, C.ink2)), 'ink2');
      lens.position.set(x, y + (down ? -0.9 : 0.9), 0);
    }
    for (var i = 0; i < 37; i++) camera(-15 + i * (30 / 36), 3.6, true, i, true);
    for (var j = 0; j < 18; j++) camera(-14 + j * (28 / 17), -3.6, false, j, false);

    // 機櫃（右側）
    var rx = 24, items = [
      ['5945 交換機', 'info', 5.0, 0.6, { name: 'HPE 5945 相機交換機', role: '相機插正面右區任一小孔；中間大孔 25、27 接兩台 Grab', lamp: '中間大孔 25、27 燈亮（綠 = 100G）；右區相機孔有亮' }],
      ['上Grab', 'up', 3.2, 1.4, { name: '上Grab', ip: '192.168.10.21', role: '上排取像；網卡 ① 粗線接 上ip 左 QSFP、② 接交換機中間大孔', lamp: '網卡 ①② 兩孔綠燈亮' }],
      ['下Grab', 'lo', 1.2, 1.4, { name: '下Grab', ip: '192.168.10.22', role: '下排取像；網卡 ① 粗線接 下ip 左 QSFP、② 接交換機中間大孔', lamp: '網卡 ①② 兩孔綠燈亮' }],
      ['上ip', 'up', -0.8, 1.0, { name: '上ip（上排檢測）', ip: '192.168.3.1', role: '上排檢測；小助手備援（放同一份模型）', lamp: '背面左 QSFP 接上Grab、右 QSFP 接 下ip（官方文件沒寫燈號）' }],
      ['下ip', 'lo', -2.8, 1.0, { name: '下ip（下排檢測）', ip: '192.168.10.12', role: '下排檢測；小助手主力（只在這台跑）', lamp: '背面左 QSFP 接下Grab、右 QSFP 接 上ip、RJ45 接控制網' }]];
    var rack = add(boxMesh(T, 4.4, 10.6, 3.2, C.line), 'line'); rack.position.set(rx, 0.4, -4);
    rack.material.transparent = true; rack.material.opacity = 0.35;
    // 尺寸比例：5945 = 1U 黑色機架式（寬 44 cm、高 4.4 cm）；Grab = 工業主機（深灰）；Spark = 15×15×5 cm 金色小盒，兩台疊放
    var dims = { '5945 交換機': [3.8, 0.38, 2.6, 'black'], '上Grab': [3.8, 1.4, 2.6, 'grab'], '下Grab': [3.8, 1.4, 2.6, 'grab'],
      '上ip': [1.3, 0.44, 1.3, 'gold'], '下ip': [1.3, 0.44, 1.3, 'gold'] };
    items.forEach(function (it) {
      var d = dims[it[0]], y = it[0] === '上ip' ? -1.6 : it[0] === '下ip' ? -2.06 : it[2];
      var m = realMesh(T, d[0], d[1], d[2], d[3]); m.position.set(rx, y, -4);
      m.userData.info = it[4]; add(m); V.pick.push(m);
      if (it[0] === '5945 交換機') {          // 正面三區：左 1–24、中間大孔 25–32、右 33–56（hpe_5945_front.png）
        [[-1.05, 1.55, 'panel'], [0.05, 0.6, 'metal'], [1.15, 1.45, 'panel']].forEach(function (z) {
          var f = add(realMesh(T, z[1], 0.24, 0.04, z[2])); f.position.set(rx + z[0] - 0.08, y, -2.68);
        });
      }
      if (d[3] === 'gold') {                   // 金色機身正面的 NVIDIA 標誌板（示意）
        var lg = add(realMesh(T, 0.18, 0.3, 0.02, 'goldDark')); lg.position.set(rx - 0.45, y, -3.34);
      }
      var led = add(new T.Mesh(new T.SphereGeometry(0.1, 12, 12), mat(T, C.ok, { emissive: new T.Color(C.ok), emissiveIntensity: 0.8 })), 'ok');
      led.position.set(rx - 1.5 + (d[3] === 'gold' ? 0.9 : 0), y, d[3] === 'gold' ? -3.34 : -2.68);
      V.label(it[0], [rx + 2.6, y, -4], 'side');
    });
    // Control
    var desk = add(boxMesh(T, 4, 0.3, 2.4, C.ink2), 'ink2'); desk.position.set(rx, -2.2, 6);
    var mon = boxMesh(T, 3.2, 2.0, 0.2, C.acc); mon.position.set(rx, -0.6, 6);
    mon.userData.info = { name: 'Control 電腦', ip: '192.168.10.1', role: '唯一操作畫面；上位機（產線主控電腦）送命令進來', lamp: '主控台右上 3 個燈全綠' };
    add(mon, 'acc'); V.pick.push(mon);
    V.label('Control', [rx, 1.2, 6], 'side');
    // 線束（示意）
    function tube(pts, key, r) {
      var cur = new T.CatmullRomCurve3(pts.map(function (p) { return new T.Vector3(p[0], p[1], p[2]); }));
      return add(new T.Mesh(new T.TubeGeometry(cur, 40, r || 0.12, 8, false), mat(T, C[key])), key);
    }
    tube([[16, 4.6, 0], [19, 5.4, -2], [rx - 2, 5.0, -4]], 'info', 0.2);
    tube([[16, -4.6, 0], [19, -4, -2], [rx - 2, 4.8, -4.6]], 'info', 0.2);

    function retint() {
      colors(); S.background = new T.Color(C.bg);
      tinted.forEach(function (p) {
        p[0].material.color.set(C[p[1]]);
        if (p[1] === 'ok' && p[0].material.emissive) p[0].material.emissive.set(C.ok);
      });
      V.req();
    }
    new MutationObserver(retint).observe(root, { attributes: true, attributeFilter: ['data-theme'] });
    V.size(); V.render();
    return true;
  }

  /* ── 接線 3D：Grab 網卡 ① 孔 ↔ Spark 背面左 QSFP，可切「正確 / 對調」。
     孔的排列照官方圖：Spark 背面由左到右 RJ45、左 QSFP、右 QSFP（DGX Spark User Guide p.13–14、p.25）；
     Grab 網卡擋板直立時 ① 在上、② 在下（ConnectX 擋板圖印 1 / 2）。 ── */
  function buildWiring(box) {
    var V = makeView(box, { r: 29, th: 0.3, ph: 1.18, target: [0, 0, 1], rMin: 10, rMax: 80, fov: 38 });
    var T = V.T, S = V.scene, C = {};
    function colors() {
      C = { bg: tok('--card2', '#f4f6f9'), up: tok('--upper', '#6a3cb4'), lo: tok('--lower', '#a1306a'), info: tok('--info', '#086a74'),
        ink2: tok('--ink2', '#4a5465'), line: tok('--line', '#c3cbd6'), ok: tok('--ok', '#1b7436'), bad: tok('--bad', '#b3261e'), card: tok('--card', '#fff') };
    }
    colors();
    S.background = new T.Color(C.bg);
    var tinted = [];
    function add(m, key) { S.add(m); if (key) tinted.push([m, key]); return m; }
    var floor = add(new T.Mesh(new T.PlaneGeometry(60, 40), mat(T, C.line, { roughness: 1 })), 'line');
    floor.rotation.x = -Math.PI / 2; floor.position.y = -5;

    var ports = {};
    // 外觀依原廠產品圖：Spark 金色 15×15×5 cm，背面由左到右 ON/OFF、電源 USB-C、USB-C ×3、HDMI、RJ45、左 QSFP、右 QSFP
    // （nvidia_dgx-spark_rear.png：孔位比例 = 機身寬的 16% / 21–31% / 42% / 56% / 71% / 84%）；
    // Grab 背面的網卡擋板銀色直立、印 1 在上 2 在下（nvidia_cx5_dual_bracket.png）
    function dev(name, key, x, y, info, portDefs, kind) {
      var spark = kind === 'spark', W = spark ? 4.5 : 6, H = spark ? 1.5 : 1.6;
      var m = realMesh(T, W, H, spark ? 4.5 : 4, spark ? 'gold' : 'grab'); m.position.set(x, y, 0); m.userData.info = info;
      add(m); V.pick.push(m);
      V.label(name, [x, y + 1.1, -1.6], key === 'up' ? 'up' : 'lo');
      var face = spark ? 2.25 : 2.0;
      if (spark) {   // 不用接的孔（灰色小塊）：電源 USB-C、USB-C ×3、HDMI
        [[-1.53, 0.16, 0.42], [-1.08, 0.16, 0.42], [-0.86, 0.16, 0.42], [-0.64, 0.16, 0.42], [-0.37, 0.5, 0.22]].forEach(function (q) {
          var d0 = add(realMesh(T, q[1], q[2], 0.06, 'port')); d0.position.set(x + q[0], y - 0.15, face + 0.03);
        });
      } else {       // 網卡擋板（銀色直立）
        var br = add(realMesh(T, 0.5, 1.5, 0.05, 'metal')); br.position.set(x + 2.2, y, face + 0.03);
      }
      portDefs.forEach(function (p) {
        var pm = add(realMesh(T, p[4] || 0.7, spark ? 0.42 : 0.5, 0.25, p[0].indexOf('QSFP') >= 0 || p[0].indexOf('網卡') === 0 ? 'metal' : 'port'));
        var px = x + p[1], py = y + (p[3] || (spark ? -0.15 : 0)), pz = face + 0.1;
        pm.position.set(px, py, pz);
        pm.userData.info = { name: name + '：' + p[0], role: p[2] };
        V.pick.push(pm);
        ports[name + '.' + p[0]] = new T.Vector3(px, py, pz + 0.2);
        var lo = p[5] || [0, -0.62];   // 標籤位置偏移（網卡上下兩孔的標籤放左邊，避免疊字）
        V.label(p[0], [px + lo[0], py + lo[1], pz + 0.3], 'port');
      });
    }
    dev('上Grab', 'up', -9, 3, { name: '上Grab 網卡（擋板直立：印 1、印 2）', role: '① 粗線接 上ip 背面左 QSFP；② 粗線接交換機中間大孔（印 25）', lamp: '綠燈亮 = 有接通、黃燈快閃 = 錯誤' },
      [['網卡①', 2.2, '粗線：接 上ip 背面左 QSFP', 0.4, 0.4, [-1.3, 0.15]], ['網卡②', 2.2, '粗線：接交換機中間大孔（印 25）', -0.4, 0.4, [-1.3, -0.25]]]);
    dev('下Grab', 'lo', -9, -3, { name: '下Grab 網卡（擋板直立：印 1、印 2）', role: '① 粗線接 下ip 背面左 QSFP；② 粗線接交換機中間大孔（印 27）', lamp: '綠燈亮 = 有接通、黃燈快閃 = 錯誤' },
      [['網卡①', 2.2, '粗線：接 下ip 背面左 QSFP', 0.4, 0.4, [-1.3, 0.15]], ['網卡②', 2.2, '粗線：接交換機中間大孔（印 27）', -0.4, 0.4, [-1.3, -0.25]]]);
    dev('上ip', 'up', 9, 3, { name: '上ip 背面（上排檢測，金色機身）', role: '由左到右：電源與 USB-C、HDMI、RJ45（沒接）、左 QSFP（接上Grab ①）、右 QSFP（接 下ip）', lamp: '官方文件沒寫 QSFP 燈號：用閃燈 SOP 確認' },
      [['RJ45', 0.25, '沒接（控制網經上Grab 轉送）', 0, 0.5, [-0.6, -0.62]], ['左 QSFP', 0.95, '粗線：接上Grab 網卡 ①', 0, 0.5, [0, 0.62]], ['右 QSFP', 1.51, '粗線：接 下ip 右 QSFP（小助手用）', 0, 0.5, [0.7, -0.62]]], 'spark');
    dev('下ip', 'lo', 9, -3, { name: '下ip 背面（下排檢測，金色機身）', role: '由左到右：電源與 USB-C、HDMI、RJ45（控制網）、左 QSFP（接下Grab ①）、右 QSFP（接 上ip）', lamp: '官方文件沒寫 QSFP 燈號：用閃燈 SOP 確認' },
      [['RJ45', 0.25, '細網路線：接控制網', 0, 0.5, [-0.6, -0.62]], ['左 QSFP', 0.95, '粗線：接下Grab 網卡 ①', 0, 0.5, [0, 0.62]], ['右 QSFP', 1.51, '粗線：接 上ip 右 QSFP（小助手用）', 0, 0.5, [0.7, -0.62]]], 'spark');

    function cable(a, b, key, info, lift) {
      var p0 = ports[a], p1 = ports[b], mid = p0.clone().lerp(p1, 0.5); mid.z += lift || 3;
      var cur = new T.CatmullRomCurve3([p0, new T.Vector3(p0.x, p0.y, p0.z + 1.5), mid, new T.Vector3(p1.x, p1.y, p1.z + 1.5), p1]);
      var m = new T.Mesh(new T.TubeGeometry(cur, 60, 0.22, 10, false), mat(T, C[key]));
      m.userData.info = info; add(m, key); V.pick.push(m);
      return m;
    }
    var fixed = [cable('上ip.右 QSFP', '下ip.右 QSFP', 'ink2', { name: '上ip 右 QSFP ↔ 下ip 右 QSFP', role: '只給小助手用，不跑貨', state: '正確', ok: true }, 2)];
    var live = [];
    function setMode(mode) {
      live.forEach(function (m) { S.remove(m); var i = V.pick.indexOf(m); if (i >= 0) V.pick.splice(i, 1); tinted = tinted.filter(function (p) { return p[0] !== m; }); });
      live = [];
      if (mode === 'swap') {
        live.push(cable('上Grab.網卡①', '下ip.左 QSFP', 'bad', { name: '上Grab 網卡 ① → 下ip 左 QSFP', role: '應接 上ip 左 QSFP', state: '錯誤：100G 粗線對調了', ok: false }, 4));
        live.push(cable('下Grab.網卡①', '上ip.左 QSFP', 'bad', { name: '下Grab 網卡 ① → 上ip 左 QSFP', role: '應接 下ip 左 QSFP', state: '錯誤：100G 粗線對調了', ok: false }, 5.5));
      } else {
        live.push(cable('上Grab.網卡①', '上ip.左 QSFP', 'ok', { name: '上Grab 網卡 ① → 上ip 左 QSFP', role: '取像直連（位址 192.168.3.2 ↔ 3.1）', state: '正確', ok: true }, 3));
        live.push(cable('下Grab.網卡①', '下ip.左 QSFP', 'ok', { name: '下Grab 網卡 ① → 下ip 左 QSFP', role: '取像直連（位址 192.168.17.2 ↔ 17.1）', state: '正確', ok: true }, 3));
      }
      box.querySelectorAll('[data-mode]').forEach(function (b) { b.classList.toggle('on', b.getAttribute('data-mode') === mode); });
      var st = box.querySelector('.three-status');
      if (st) { st.className = 'three-status ' + (mode === 'swap' ? 'bad' : 'ok'); st.textContent = mode === 'swap' ? '✕ 對調了：上Grab 接到 下ip' : '✓ 正確接法'; }
      V.show(null);
    }
    box.querySelectorAll('[data-mode]').forEach(function (b) { b.addEventListener('click', function () { setMode(b.getAttribute('data-mode')); }); });
    void fixed;
    function retint() {
      colors(); S.background = new T.Color(C.bg);
      tinted.forEach(function (p) { p[0].material.color.set(C[p[1]]); });
      V.req();
    }
    new MutationObserver(retint).observe(root, { attributes: true, attributeFilter: ['data-theme'] });
    setMode('ok');
    V.size(); V.render();
    return true;
  }

  /* ── 相機名稱對照 2D / 3D：上排 37 台依模組分組（資料 = data-cams，由 build_manual.py 從 shared/camera_layout.json 帶入）。
     2D = 正視圖（站在機台正面看，鎖定不旋轉）；3D = 斜上方看，可拖曳。點相機看名稱、CCD、序號、接在哪台 Grab。 ── */
  function buildCamNames(box) {
    var cams = JSON.parse(box.getAttribute('data-cams') || '[]');
    if (!cams.length) return false;
    var V = makeView(box, { r: 27, th: 0, ph: Math.PI / 2 - 0.02, target: [0, 1.8, 0], rMin: 10, rMax: 80, fov: 40 });
    var T = V.T, S = V.scene, C = {};
    function colors() {
      C = { bg: tok('--card2', '#f4f6f9'), up: tok('--upper', '#6a3cb4'), acc: tok('--acc', '#0a58a8'), info: tok('--info', '#086a74'),
        ink2: tok('--ink2', '#4a5465'), line: tok('--line', '#c3cbd6'), ok: tok('--ok', '#1b7436') };
    }
    colors();
    S.background = new T.Color(C.bg);
    var tinted = [];
    function add(m, key) { S.add(m); if (key) tinted.push([m, key]); return m; }
    // 位置：模組之間空 0.6
    var xs = [], x = 0, prev = null;
    cams.forEach(function (c) { if (prev && prev !== c.mod) x += 0.6; xs.push(x); x += 1; prev = c.mod; });
    var mid = (xs[0] + xs[xs.length - 1]) / 2;
    xs = xs.map(function (v) { return v - mid; });
    // 玻璃（相機往下拍）
    var glass = add(new T.Mesh(new T.BoxGeometry(xs[xs.length - 1] - xs[0] + 3, 0.08, 6), mat(T, C.acc, { transparent: true, opacity: 0.16 })), 'acc');
    glass.position.set(0, -0.6, 0);
    V.label('玻璃', [xs[0] - 0.5, -0.2, 2.6], 'muted');
    // 模組框
    var mods = {};
    cams.forEach(function (c, i) { (mods[c.mod] = mods[c.mod] || []).push(i); });
    Object.keys(mods).forEach(function (m) {
      var ii = mods[m], a = xs[ii[0]], b = xs[ii[ii.length - 1]];
      var on = ii.some(function (i) { return cams[i].host; });
      var key = on ? 'ok' : (m === 'C1' ? 'acc' : 'line');
      var fr = add(new T.Mesh(new T.BoxGeometry(b - a + 0.9, 3.4, 0.1), mat(T, C[key], { transparent: true, opacity: on ? 0.35 : 0.22 })), key);
      fr.position.set((a + b) / 2, 1.6, -0.6);
      V.label(m + (on ? '（已接 ' + cams[ii[0]].host.replace('UpGrab', '上Grab').replace('DownGrab', '下Grab') + '）' : ''), [(a + b) / 2, 4.5, 0], on ? 'ok' : (m === 'C1' ? 'acc' : 'up'));
    });
    // 相機
    cams.forEach(function (c, i) {
      var key = c.mod === 'C1' ? 'info' : 'up';
      var g = add(boxMesh(T, 0.72, 1.4, 0.8, C[key]), key);
      g.position.set(xs[i], 2.0, 0);
      var host = c.host ? c.host.replace('UpGrab', '上Grab').replace('DownGrab', '下Grab') : '';
      g.userData.info = { name: c.name + '（' + c.ccd + '）', ip: c.ip || '',
        role: '全線位置 #' + c.n + '・序號 ' + c.ser + (c.mod === 'C1' ? '・中心相機' : ''),
        state: host ? '接在 ' + host + '，已對照' : '尚未接線 / 尚未對照', ok: !!host };
      V.pick.push(g);
      var lens = add(new T.Mesh(new T.CylinderGeometry(0.2, 0.24, 0.5, 16), mat(T, C.ink2)), 'ink2');
      lens.position.set(xs[i], 1.05, 0);
      V.label(c.mod === 'C1' ? 'C1' : '_' + c.name.split('_')[1], [xs[i], 3.05, 0.45], 'cam');
      V.label(String(c.n), [xs[i], 0.55, 0.45], 'cam num');
    });
    function setMode(mode) {
      var two = mode === '2d';
      V.locked = two;
      box.classList.toggle('mode-3d', !two);
      V.setView(two ? { r: 27, th: 0, ph: Math.PI / 2 - 0.02 } : { r: 40, th: 0.55, ph: 1.05 });
      box.querySelectorAll('[data-mode]').forEach(function (b) { b.classList.toggle('on', b.getAttribute('data-mode') === mode); });
      V.show(null);
    }
    box.querySelectorAll('[data-mode]').forEach(function (b) { b.addEventListener('click', function () { setMode(b.getAttribute('data-mode')); }); });
    function retint() {
      colors(); S.background = new T.Color(C.bg);
      tinted.forEach(function (p) { p[0].material.color.set(C[p[1]]); });
      V.req();
    }
    new MutationObserver(retint).observe(root, { attributes: true, attributeFilter: ['data-theme'] });
    setMode('2d');
    V.size(); V.render();
    return true;
  }

  var BUILD = { machine: buildMachine, wiring: buildWiring, camnames: buildCamNames };
  // 給 setup3d.js（全機接線圖；Control 裝機設定與手冊共用）用的共用工具；它把場景登記在 scenes 裡
  var API = window.CFAOI3D = window.CFAOI3D || { scenes: {} };
  API.makeView = makeView; API.mat = mat; API.boxMesh = boxMesh; API.realMesh = realMesh; API.tok = tok; API.esc = esc; API.REAL = REAL;

  function setup(box) {
    var started = false;
    function fail(why) { box.classList.remove('three-ok'); box.classList.add('three-failed'); box.setAttribute('data-why', why || ''); }
    function start() {
      if (started) return; started = true;
      if (!window.THREE) { fail('three.js 沒載入'); return; }
      try {
        var t = document.createElement('canvas');
        if (!(t.getContext('webgl2') || t.getContext('webgl'))) { fail('這台電腦不支援 WebGL'); return; }
        box.classList.add('three-ok');
        var b = BUILD[box.getAttribute('data-scene')] || API.scenes[box.getAttribute('data-scene')];
        if (!b) { fail('沒有這個 3D 場景'); return; }
        if (!b(box)) fail('建立失敗');
      } catch (e) {
        if (window.console) console.warn('3D 頁改用平面圖：', e);
        fail(String(e && e.message || e));
      }
    }
    if ('IntersectionObserver' in window) {
      var io = new IntersectionObserver(function (es) { es.forEach(function (e) { if (e.isIntersecting) { io.disconnect(); start(); } }); }, { threshold: 0.2 });
      io.observe(box);
    } else start();
  }

  function init() { Array.prototype.forEach.call(document.querySelectorAll('.three-box[data-scene]'), setup); }
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', init); else init();
})();
