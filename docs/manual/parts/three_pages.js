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
    // 燈光：天空光 + 主光（左上前方，投影子）+ 補光 + 輪廓光；環境貼圖讓金屬、金色機身有反光
    scene.add(new T.HemisphereLight(0xffffff, 0x7d8696, 1.05));
    var dl = new T.DirectionalLight(0xffffff, 1.6); dl.position.set(-14, 26, 30); scene.add(dl);
    var fill = new T.DirectionalLight(0xdfe8ff, 0.55); fill.position.set(22, 6, 18); scene.add(fill);
    var rim = new T.DirectionalLight(0xffffff, 0.45); rim.position.set(0, 12, -30); scene.add(rim);
    try { scene.environment = envMap(T, renderer); } catch (e) { /* 舊顯卡：沒有反光也沒關係 */ }
    if (opt.shadow) {
      renderer.shadowMap.enabled = true; renderer.shadowMap.type = T.PCFSoftShadowMap;
      dl.castShadow = true; dl.shadow.mapSize.set(2048, 2048);
      var sc = dl.shadow.camera, ex = opt.shadow;
      sc.left = -ex; sc.right = ex; sc.top = ex; sc.bottom = -ex; sc.near = 1; sc.far = 140;
      dl.shadow.bias = -0.0006; dl.shadow.normalBias = 0.03; dl.shadow.radius = 3;
    }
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
    // 場景建好後呼叫：不透明的東西投影子、接影子（透明的玻璃 / 框不投）
    function shadows() {
      if (!opt.shadow) return;
      scene.traverse(function (o) {
        if (!o.isMesh) return;
        var m = o.material, clear = m && (m.transparent || m.isShadowMaterial);
        o.castShadow = !clear; o.receiveShadow = !(m && m.transparent);
      });
    }
    // 影子接收面（只畫影子、看不到面）：正視圖放在相機後方，讓東西有立體感
    function catcher(w, h, z, op) {
      var p = new T.Mesh(new T.PlaneGeometry(w, h), new T.ShadowMaterial({ opacity: op || 0.22 }));
      p.position.z = z; p.receiveShadow = true; scene.add(p); return p;
    }
    view = { T: T, scene: scene, pick: pick, label: label, req: req, render: render, size: size, show: show, renderer: renderer,
      setView: setView, shadows: shadows, catcher: catcher, locked: false };
    return view;
  }

  function mat(T, color, extra) {
    var o = { color: new T.Color(color), roughness: 0.5, metalness: 0.1, envMapIntensity: 0.55 };
    if (extra) for (var key in extra) o[key] = extra[key];
    return new T.MeshStandardMaterial(o);
  }

  /* 環境反光：自己畫一個「攝影棚」（灰牆 + 三盞柔光燈箱）轉成 PMREM，不用外部 HDR 檔（離線可用） */
  function envMap(T, renderer) {
    var es = new T.Scene(), room = new T.Mesh(new T.BoxGeometry(40, 20, 40), new T.MeshBasicMaterial({ color: 0x5d636c, side: T.BackSide }));
    es.add(room);
    [[0, 9.8, 0, 24, 0.1, 10, 0xffffff], [-19.8, 3, 0, 0.1, 6, 16, 0xe9eef7], [19.8, 2, -6, 0.1, 5, 10, 0xc9d3e2], [0, 4, -19.8, 14, 5, 0.1, 0x9aa4b2]]
      .forEach(function (b) { var m = new T.Mesh(new T.BoxGeometry(b[3], b[4], b[5]), new T.MeshBasicMaterial({ color: b[6] })); m.position.set(b[0], b[1], b[2]); es.add(m); });
    var floor = new T.Mesh(new T.BoxGeometry(40, 0.1, 40), new T.MeshBasicMaterial({ color: 0x2a2e34 })); floor.position.y = -9.9; es.add(floor);
    var pm = new T.PMREMGenerator(renderer), tex = pm.fromScene(es, 0.035).texture;
    pm.dispose();
    return tex;
  }

  /* 圓角盒（外型尺寸 = w×h×d，邊角倒圓）：Extrude 圓角矩形 + 斜邊；太薄就用一般方盒 */
  var geoCache = {};
  function roundBox(T, w, h, d, r) {
    var b = Math.min(r * 0.6, Math.min(w, h, d) * 0.28);
    if (b < 0.012) return new T.BoxGeometry(w, h, d);
    var key = [w, h, d, r].map(function (v) { return v.toFixed(3); }).join(',');
    if (geoCache[key]) return geoCache[key];
    var a = w / 2 - b, c = h / 2 - b, q = Math.min(r * 0.4, a * 0.9, c * 0.9), s = new T.Shape();
    s.moveTo(-a + q, -c); s.lineTo(a - q, -c); s.quadraticCurveTo(a, -c, a, -c + q); s.lineTo(a, c - q);
    s.quadraticCurveTo(a, c, a - q, c); s.lineTo(-a + q, c); s.quadraticCurveTo(-a, c, -a, c - q); s.lineTo(-a, -c + q);
    s.quadraticCurveTo(-a, -c, -a + q, -c);
    var dep = Math.max(0.001, d - 2 * b);
    var g = new T.ExtrudeGeometry(s, { depth: dep, bevelEnabled: true, bevelThickness: b, bevelSize: b, bevelSegments: 3, curveSegments: 5 });
    g.translate(0, 0, -dep / 2);
    g.computeBoundingBox(); g.computeBoundingSphere();
    return (geoCache[key] = g);
  }
  function boxMesh(T, w, h, d, color, extra) {
    return new T.Mesh(roundBox(T, w, h, d, Math.min(w, h, d) * 0.22), mat(T, color, extra));
  }

  /* 正面面板貼圖（CanvasTexture，依原廠外觀簡化重畫；不放品牌字樣）：
     grab = 工業電腦前面板（通風孔、硬碟抽取盒、電源鍵）；switch = 1U 交換機（左右 SFP 小孔兩排、中間 QSFP 大孔）；
     gold = DGX Spark 正面金屬發泡格柵；panel = 一般網路交換器（RJ45 一排、燈）；kvm = 切換器（1–4 號鍵與燈） */
  function rnd(seed) { var s = seed || 7; return function () { s = (s * 16807) % 2147483647; return (s - 1) / 2147483646; }; }
  function rr(g, x, y, w, h, r) { g.beginPath(); g.moveTo(x + r, y); g.arcTo(x + w, y, x + w, y + h, r); g.arcTo(x + w, y + h, x, y + h, r); g.arcTo(x, y + h, x, y, r); g.arcTo(x, y, x + w, y, r); g.closePath(); }
  function grad(g, W, H, a, b) { var l = g.createLinearGradient(0, 0, 0, H); l.addColorStop(0, a); l.addColorStop(1, b); g.fillStyle = l; g.fillRect(0, 0, W, H); }
  function ears(g, W, H, ew, col) {
    [0, W - ew].forEach(function (x) {
      g.fillStyle = col; g.fillRect(x, 0, ew, H);
      g.fillStyle = 'rgba(0,0,0,.55)';
      [0.25, 0.75].forEach(function (f) { g.beginPath(); g.ellipse(x + ew / 2, H * f, ew * 0.16, Math.min(ew * 0.16, H * 0.08), 0, 0, 7); g.fill(); });
      g.fillStyle = 'rgba(255,255,255,.12)'; g.fillRect(x + (x ? 0 : ew - 2), 0, 2, H);
    });
  }
  function led(g, x, y, r, col) {
    var l = g.createRadialGradient(x, y, 0, x, y, r * 2.6); l.addColorStop(0, col); l.addColorStop(0.35, col); l.addColorStop(1, 'rgba(0,0,0,0)');
    g.fillStyle = l; g.beginPath(); g.arc(x, y, r * 2.6, 0, 7); g.fill();
    g.fillStyle = '#fff'; g.globalAlpha = 0.7; g.beginPath(); g.arc(x - r * 0.3, y - r * 0.3, r * 0.35, 0, 7); g.fill(); g.globalAlpha = 1;
  }
  function cage(g, x, y, w, h, metal) {
    g.fillStyle = metal ? '#aeb4bb' : '#4a5058'; rr(g, x, y, w, h, Math.min(w, h) * 0.12); g.fill();
    g.fillStyle = '#0c0e10'; rr(g, x + w * 0.1, y + h * 0.14, w * 0.8, h * 0.72, Math.min(w, h) * 0.08); g.fill();
    g.fillStyle = 'rgba(255,255,255,.18)'; g.fillRect(x + w * 0.1, y + h * 0.14, w * 0.8, Math.max(1, h * 0.05));
  }
  var FACE = {
    grab: function (g, W, H) {
      grad(g, W, H, '#4a5159', '#2f343a');
      var ew = Math.round(W * 0.045); ears(g, W, H, ew, '#5b636c');
      // 通風孔（左半邊：交錯長條孔）
      var vx = ew + W * 0.03, vw = W * 0.36, rows = Math.max(4, Math.round(H / 26)), sh = H * 0.62 / rows;
      for (var r = 0; r < rows; r++) for (var c = 0; c < 14; c++) {
        var x = vx + c * vw / 14 + (r % 2 ? vw / 28 : 0), y = H * 0.19 + r * sh;
        if (x + vw / 20 > vx + vw) continue;
        g.fillStyle = '#16191c'; rr(g, x, y, vw / 18, sh * 0.62, sh * 0.3); g.fill();
      }
      // 兩個硬碟抽取盒
      for (var i = 0; i < 2; i++) {
        var bx = W * 0.47, by = H * (0.2 + i * 0.34), bw = W * 0.24, bh = H * 0.26;
        g.fillStyle = '#23272c'; rr(g, bx, by, bw, bh, 6); g.fill();
        g.strokeStyle = 'rgba(255,255,255,.14)'; g.lineWidth = 2; g.stroke();
        g.fillStyle = '#7b848e'; rr(g, bx + bw * 0.06, by + bh * 0.3, bw * 0.16, bh * 0.4, 4); g.fill();
        led(g, bx + bw * 0.9, by + bh * 0.5, Math.max(2, H * 0.016), i ? '#ffb547' : '#43d17c');
      }
      // 電源鍵（藍色光圈）、USB、狀態燈
      var px = W * 0.83, py = H * 0.38, pr = Math.min(H * 0.11, W * 0.03);
      g.strokeStyle = '#39a0ff'; g.lineWidth = Math.max(2, pr * 0.22); g.shadowColor = '#39a0ff'; g.shadowBlur = pr;
      g.beginPath(); g.arc(px, py, pr, 0, 7); g.stroke(); g.shadowBlur = 0;
      g.fillStyle = '#1b1e22'; g.beginPath(); g.arc(px, py, pr * 0.8, 0, 7); g.fill();
      [0, 1].forEach(function (k) { g.fillStyle = '#0b0c0e'; rr(g, W * 0.78 + k * W * 0.05, H * 0.66, W * 0.03, H * 0.08, 2); g.fill(); });
      led(g, W * 0.89, H * 0.3, Math.max(2, H * 0.016), '#43d17c');
      led(g, W * 0.89, H * 0.46, Math.max(2, H * 0.016), '#ffb547');
      g.fillStyle = 'rgba(255,255,255,.07)'; g.fillRect(0, 0, W, H * 0.04);
    },
    'switch': function (g, W, H) {
      grad(g, W, H, '#2a2f35', '#16191c');
      var ew = Math.round(W * 0.025); ears(g, W, H, ew, '#30353b');
      function bank(cx, bw, n, big) {          // n 欄 × 2 排
        var cw = bw / n, ch = H * (big ? 0.3 : 0.26);
        for (var r = 0; r < 2; r++) for (var c = 0; c < n; c++) {
          var x = cx - bw / 2 + c * cw + cw * 0.08, y = H * (r ? 0.55 : 0.2);
          cage(g, x, y, cw * 0.84, ch, true);
          led(g, x + cw * 0.42, y + (r ? ch + H * 0.06 : -H * 0.06), Math.max(1.5, H * 0.018), (c * 7 + r * 3) % 5 ? '#43d17c' : '#3a3f45');
        }
      }
      bank(W * 0.183, W * 0.28, 12);       // 左 1–24
      bank(W * 0.5, W * 0.2, 4, true);     // 中間 25–32（QSFP 大孔）
      bank(W * 0.817, W * 0.28, 12);       // 右 33–56
      [0.06, 0.94].forEach(function (f) { g.fillStyle = '#0d0f11'; rr(g, W * f - W * 0.012, H * 0.35, W * 0.024, H * 0.3, 3); g.fill(); });
      led(g, W * 0.055, H * 0.2, Math.max(1.5, H * 0.02), '#43d17c');
    },
    gold: function (g, W, H) {
      grad(g, W, H, '#ead29c', '#b89a5e');
      var R = rnd(11), n = Math.round(W * H / 90);
      for (var i = 0; i < n; i++) {               // 金屬發泡：大小不一的暗孔 + 亮邊
        var x = R() * W, y = R() * H, r = 2 + R() * 5;
        g.fillStyle = 'rgba(70,52,20,' + (0.35 + R() * 0.4) + ')'; g.beginPath(); g.arc(x, y, r, 0, 7); g.fill();
        g.strokeStyle = 'rgba(255,244,214,.55)'; g.lineWidth = 1; g.beginPath(); g.arc(x - 0.6, y - 0.6, r, 3.4, 5.4); g.stroke();
      }
      var v = g.createLinearGradient(0, 0, W, 0); v.addColorStop(0, 'rgba(0,0,0,.18)'); v.addColorStop(0.5, 'rgba(255,255,255,.08)'); v.addColorStop(1, 'rgba(0,0,0,.18)');
      g.fillStyle = v; g.fillRect(0, 0, W, H);
    },
    panel: function (g, W, H) {
      grad(g, W, H, '#3a4048', '#262a30');
      var n = 8, pw = W * 0.08;
      for (var i = 0; i < n; i++) {
        var x = W * 0.2 + i * W * 0.095, y = H * 0.3;
        g.fillStyle = '#0b0c0e'; rr(g, x, y, pw, H * 0.45, 3); g.fill();
        g.fillStyle = '#1d2024'; g.fillRect(x + pw * 0.3, y + H * 0.33, pw * 0.4, H * 0.12);
        led(g, x + pw * 0.2, y - H * 0.1, Math.max(1.5, H * 0.03), i < 4 ? '#43d17c' : '#3a3f45');
        led(g, x + pw * 0.8, y - H * 0.1, Math.max(1.5, H * 0.03), i < 4 ? '#ffb547' : '#3a3f45');
      }
      led(g, W * 0.08, H * 0.5, Math.max(2, H * 0.04), '#43d17c');
    },
    // 主機背面（Grab / Control）：左邊主機板 I/O 擋板（銀）、中間電源風扇、右邊擴充槽擋片；孔本身另外用 3D 畫（setup3d.js）
    grabRear: function (g, W, H) {
      grad(g, W, H, '#454c54', '#2c3137');
      g.fillStyle = '#b9bfc6'; rr(g, W * 0.045, H * 0.08, W * 0.27, H * 0.84, 6); g.fill();
      g.fillStyle = 'rgba(0,0,0,.18)'; for (var i = 0; i < 6; i++) g.fillRect(W * 0.05, H * (0.12 + i * 0.14), W * 0.26, 1.5);
      var fx = W * 0.47, fy = H * 0.5, fr = H * 0.36;                     // 電源風扇
      g.fillStyle = '#1a1d21'; g.beginPath(); g.arc(fx, fy, fr, 0, 7); g.fill();
      g.strokeStyle = '#6b737c'; g.lineWidth = Math.max(1.5, H * 0.012);
      for (var r = 1; r <= 4; r++) { g.beginPath(); g.arc(fx, fy, fr * r / 4.2, 0, 7); g.stroke(); }
      g.beginPath(); g.moveTo(fx - fr, fy); g.lineTo(fx + fr, fy); g.moveTo(fx, fy - fr); g.lineTo(fx, fy + fr); g.stroke();
      g.fillStyle = '#0d0f11'; rr(g, W * 0.56, H * 0.3, W * 0.05, H * 0.4, 4); g.fill();   // 電源插座
      [0.64, 0.7, 0.86, 0.92].forEach(function (f) {                       // 擴充槽擋片（網卡擋板另外畫）
        g.fillStyle = '#9aa1a9'; g.fillRect(W * f, H * 0.06, W * 0.045, H * 0.88);
        g.fillStyle = 'rgba(0,0,0,.35)'; for (var k = 0; k < 7; k++) { rr(g, W * (f + 0.01), H * (0.14 + k * 0.11), W * 0.025, H * 0.06, 2); g.fill(); }
      });
      g.fillStyle = 'rgba(255,255,255,.08)'; g.fillRect(0, 0, W, H * 0.04);
    },
    // DGX Spark 背面：金色機身、下半部黑色 I/O 條（孔另外用 3D 畫）
    sparkRear: function (g, W, H) {
      FACE.gold(g, W, H);
      g.fillStyle = '#16181b'; rr(g, W * 0.07, H * 0.28, W * 0.86, H * 0.46, H * 0.1); g.fill();
      g.strokeStyle = 'rgba(255,240,200,.35)'; g.lineWidth = 2; g.stroke();
    },
    // KVM 背面：電腦 1–4（HDMI + USB）、CONSOLE；號碼印在孔上面
    kvmRear: function (g, W, H) {
      grad(g, W, H, '#2a2f35', '#17191c');
      g.fillStyle = '#d6dbe1'; g.font = 'bold ' + Math.round(H * 0.22) + 'px sans-serif'; g.textAlign = 'center'; g.textBaseline = 'middle';
      for (var i = 0; i < 4; i++) {
        var x = (0.14 + i * 0.16) * W;
        g.fillText(String(i + 1), x, H * 0.18);
        g.fillStyle = '#0b0c0e'; rr(g, x - W * 0.03, H * 0.68, W * 0.06, H * 0.14, 3); g.fill(); g.fillStyle = '#d6dbe1';   // USB-B
      }
      g.font = 'bold ' + Math.round(H * 0.16) + 'px sans-serif'; g.fillText('CONSOLE', 0.86 * W, H * 0.18);
      g.fillStyle = '#3a4048'; g.fillRect(0.76 * W, H * 0.1, 2, H * 0.8);
    },
    // 線槽：沖孔鐵板
    tray: function (g, W, H) {
      grad(g, W, H, '#9aa2ab', '#6f7780');
      g.fillStyle = 'rgba(20,22,26,.55)';
      for (var x = W * 0.01; x < W; x += H * 0.5) for (var r = 0; r < 2; r++) { rr(g, x + (r ? H * 0.25 : 0), H * (0.22 + r * 0.36), H * 0.32, H * 0.18, 3); g.fill(); }
    },
    kvm: function (g, W, H) {
      grad(g, W, H, '#2a2f35', '#17191c');
      for (var i = 0; i < 4; i++) {
        var x = W * 0.36 + i * W * 0.14, y = H * 0.36;
        g.fillStyle = '#4b525a'; rr(g, x, y, W * 0.1, H * 0.34, 5); g.fill();
        g.fillStyle = '#d6dbe1'; g.font = 'bold ' + Math.round(H * 0.2) + 'px sans-serif'; g.textAlign = 'center'; g.textBaseline = 'middle';
        g.fillText(String(i + 1), x + W * 0.05, y + H * 0.17);
        led(g, x + W * 0.05, H * 0.22, Math.max(2, H * 0.03), i === 0 ? '#43d17c' : '#3a3f45');
      }
      g.fillStyle = '#0b0c0e'; rr(g, W * 0.08, H * 0.38, W * 0.12, H * 0.3, 4); g.fill();
    }
  };
  var texCache = {};
  function faceTex(T, kind, w, h) {
    var key = kind + ':' + w.toFixed(2) + 'x' + h.toFixed(2);
    if (texCache[key]) return texCache[key];
    var W = Math.max(64, Math.min(2048, Math.round(w * 180))), H = Math.max(24, Math.round(W * h / w));
    if (H > 1024) { W = Math.round(W * 1024 / H); H = 1024; }
    var cv = document.createElement('canvas'); cv.width = W; cv.height = H;
    FACE[kind](cv.getContext('2d'), W, H);
    var t = new T.CanvasTexture(cv); t.colorSpace = T.SRGBColorSpace; t.anisotropy = 8;
    return (texCache[key] = t);
  }
  /* 正面面板：貼在盒子正面（+z）；和機身共用同一個 emissive，所以閃燈 / 點選反白時整台一起亮 */
  function facePlate(T, body, kind, w, h, d, inset) {
    var pw = w - 2 * inset, ph = h - 2 * inset;
    var m = new T.MeshStandardMaterial({ map: faceTex(T, kind, pw, ph), roughness: kind === 'gold' ? 0.42 : 0.55,
      metalness: kind === 'gold' ? 0.55 : 0.25, envMapIntensity: 0.7 });
    m.emissive = body.material.emissive;
    var p = new T.Mesh(new T.PlaneGeometry(pw, ph), m);
    p.position.z = d / 2 + 0.004; body.add(p);
    return p;
  }

  /* 線掃相機：機身（顏色 = 狀態）+ 鏡頭（黑色陽極、藍色鍍膜玻璃）+ 散熱鰭片 + 背面網路孔；dir = -1 鏡頭朝下、+1 朝上 */
  function camMesh3(T, w, h, d, color, dir) {
    var body = boxMesh(T, w, h, d, color, { roughness: 0.38, metalness: 0.35 });
    var bl = new T.MeshStandardMaterial({ color: 0x15171a, roughness: 0.35, metalness: 0.6, envMapIntensity: 0.8 });
    var lens = new T.Mesh(new T.CylinderGeometry(w * 0.3, w * 0.34, h * 0.26, 24), bl);
    lens.position.y = dir * (h / 2 + h * 0.13); body.add(lens);
    var ring = new T.Mesh(new T.CylinderGeometry(w * 0.36, w * 0.36, h * 0.05, 24), new T.MeshStandardMaterial({ color: 0xb8bec6, roughness: 0.25, metalness: 0.9 }));
    ring.position.y = dir * (h / 2 + h * 0.02); body.add(ring);
    var glass = new T.Mesh(new T.CircleGeometry(w * 0.24, 24), new T.MeshStandardMaterial({ color: 0x1b3550, roughness: 0.05, metalness: 0.9, envMapIntensity: 1.4 }));
    glass.rotation.x = dir * Math.PI / 2; glass.position.y = dir * (h / 2 + h * 0.262); body.add(glass);
    // 背面網路孔（小黑口 + 綠燈），在鏡頭的另一頭
    var rj = new T.Mesh(new T.BoxGeometry(w * 0.34, h * 0.09, 0.02), bl);
    rj.position.set(0, -dir * h * 0.36, d / 2 + 0.005); body.add(rj);
    var gl = new T.Mesh(new T.CircleGeometry(w * 0.045, 12), new T.MeshStandardMaterial({ color: 0x2f9e5b, emissive: 0x2fbf6b, emissiveIntensity: 0.8 }));
    gl.position.set(w * 0.28, -dir * h * 0.36, d / 2 + 0.012); body.add(gl);
    return body;
  }

  /* 走線：直角折線 → 每個轉角換成圓弧（像理過的線），回傳 CurvePath 給 TubeGeometry */
  function route(T, pts, rad) {
    var P = [];
    pts.forEach(function (p) { var v = p.isVector3 ? p.clone() : new T.Vector3(p[0], p[1], p[2]); if (!P.length || P[P.length - 1].distanceTo(v) > 1e-4) P.push(v); });
    var path = new T.CurvePath(), cur = P[0].clone();
    for (var i = 1; i < P.length - 1; i++) {
      var a = P[i - 1], b = P[i], c = P[i + 1], d1 = b.clone().sub(a), d2 = c.clone().sub(b);
      var r = Math.min(rad, d1.length() / 2, d2.length() / 2);
      d1.normalize(); d2.normalize();
      if (Math.abs(d1.dot(d2)) > 0.999) continue;                      // 一直線：不用轉角
      var p1 = b.clone().addScaledVector(d1, -r), p2 = b.clone().addScaledVector(d2, r);
      if (cur.distanceTo(p1) > 1e-4) path.add(new T.LineCurve3(cur.clone(), p1));
      path.add(new T.QuadraticBezierCurve3(p1, b.clone(), p2));
      cur = p2;
    }
    path.add(new T.LineCurve3(cur, P[P.length - 1].clone()));
    return path;
  }

  /* 插頭（插在孔口，順著線的方向 dir 長出來）：
     dac = 100G DAC 黑色金屬殼＋藍拉環（nvidia_mcp1600_dac.jpg）；rj45 = 透明水晶頭＋護套（護套用線的材質，顏色跟線一起變）；
     hdmi = 黑色插頭；sfp = 交換機孔裡的銀色模組＋水晶頭 */
  function plug(T, kind, pos, dir, parent, bootMat) {
    var g = new T.Group();
    function box(w, h, d, m, z, y) { var b = new T.Mesh(new T.BoxGeometry(w, h, d), m); b.position.set(0, y || 0, z); g.add(b); return b; }
    var metal = new T.MeshStandardMaterial({ color: 0x2a2d31, roughness: 0.32, metalness: 0.8, envMapIntensity: 0.9 });
    var silver = new T.MeshStandardMaterial({ color: 0xb4bac1, roughness: 0.28, metalness: 0.9, envMapIntensity: 1 });
    var clear = new T.MeshStandardMaterial({ color: 0xe8f0f6, roughness: 0.15, metalness: 0, transparent: true, opacity: 0.55 });
    if (kind === 'dac') {
      box(0.3, 0.17, 0.5, metal, 0.25);
      box(0.12, 0.03, 0.36, new T.MeshStandardMaterial({ color: 0x2f5bd3, roughness: 0.45 }), 0.6, 0.06);
      box(0.18, 0.12, 0.16, bootMat, 0.56);
    } else if (kind === 'rj45' || kind === 'sfp') {
      var z0 = 0;
      if (kind === 'sfp') { box(0.15, 0.11, 0.2, silver, 0.1); z0 = 0.2; }
      box(0.13, 0.1, 0.13, clear, z0 + 0.065);
      box(0.15, 0.12, 0.18, bootMat, z0 + 0.22);
    } else if (kind === 'hdmi') {
      box(0.21, 0.08, 0.1, silver, 0.05);
      box(0.25, 0.12, 0.26, metal, 0.23);
    }
    g.position.copy(pos);
    g.quaternion.setFromUnitVectors(new T.Vector3(0, 0, 1), dir.clone().normalize());
    parent.add(g);
    return g;
  }

  /* 100G DAC 線頭：黑色金屬殼 + 藍色拉環（nvidia_mcp1600_dac.jpg）；接在曲線兩端，方向跟著線 */
  function cableEnds(T, curve, r, parent) {
    var sh = new T.MeshStandardMaterial({ color: 0x2a2d31, roughness: 0.35, metalness: 0.75, envMapIntensity: 0.9 });
    var tab = new T.MeshStandardMaterial({ color: 0x2f5bd3, roughness: 0.45, metalness: 0.05 });
    [0, 1].forEach(function (t) {
      var p = curve.getPointAt(t), tg = curve.getTangentAt(t).normalize();
      if (t === 1) tg.negate();
      var g = new T.Group();
      var boot = new T.Mesh(new T.BoxGeometry(r * 3.2, r * 2.0, r * 5.5), sh); boot.position.z = r * 2.75; g.add(boot);
      var tb = new T.Mesh(new T.BoxGeometry(r * 1.6, r * 0.4, r * 4), tab); tb.position.set(0, -r * 1.1, r * 5.4); g.add(tb);
      g.position.copy(p); g.quaternion.setFromUnitVectors(new T.Vector3(0, 0, 1), tg);
      g.position.addScaledVector(tg, -r * 0.2);
      parent.add(g);
    });
  }
  /* 實物材質（依 vendor_img/ 原廠產品圖取色；不跟深淺色主題變）：
     DGX Spark 金色機身（nvidia_dgx-spark_front.jpg / _stack.jpg）、HPE 5945 黑色 1U（hpe_5945_front.png）、
     網卡擋板與 QSFP 籠銀色金屬（nvidia_cx5_dual_bracket.png / nvidia_cx6dx_dual_bracket.png）、DAC 黑線藍拉環（nvidia_mcp1600_dac.jpg） */
  var REAL = { gold: 0xc4a468, goldDark: 0x9c8250, black: 0x1f2328, panel: 0x2c3138, metal: 0xc4c9cf, port: 0x15181c,
    grab: 0x3b4148, dac: 0x202326, tab: 0x2f5bd3 };
  var FACEKIND = { grab: 'grab', black: 'switch', gold: 'gold', panel: 'panel' };
  // extra.face：'grab' | 'switch' | 'gold' | 'panel' | 'kvm' | 'none'（沒給就依材質；背面朝前的場景給 'none'）
  function realMesh(T, w, h, d, key, extra) {
    var metal = key === 'gold' || key === 'metal' || key === 'goldDark';
    var o = { metalness: metal ? 0.6 : 0.2, roughness: key === 'gold' ? 0.48 : key === 'metal' ? 0.3 : 0.5, envMapIntensity: key === 'gold' ? 0.6 : metal ? 0.9 : 0.55 };
    var face = FACEKIND[key];
    if (extra) for (var k in extra) { if (k === 'face') face = extra[k]; else o[k] = extra[k]; }
    var r = Math.min(w, h, d) * (key === 'gold' ? 0.3 : 0.12);
    var m = new T.Mesh(roundBox(T, w, h, d, r), mat(T, REAL[key], o));
    if (face && face !== 'none' && FACE[face] && w >= 0.8 && h >= 0.25) facePlate(T, m, face, w, h, d, Math.min(r * 0.6, Math.min(w, h, d) * 0.28));
    return m;
  }

  /* ── 機台 3D：上排 37、下排 18 台相機、玻璃、機櫃 ── */
  function buildMachine(box) {
    var V = makeView(box, { r: 47, th: 0.72, ph: 1.1, target: [5, -0.5, 1], rMin: 12, rMax: 120, shadow: 36 });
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
      var g = camMesh3(T, 0.62, 1.3, 0.7, upper ? C.up : C.lo, down ? -1 : 1);
      g.position.set(x, y, 0);
      var n = upper ? i + 1 : 38 + i, nn = (n < 10 ? '0' : '') + n;
      g.userData.info = upper
        ? { name: 'CCD' + nn + '（上排）', ip: '192.168.5.' + n, role: 'Basler raL8192 線掃相機', lamp: '相機背面網路孔：綠燈亮 = 有接通、黃燈亮 = 在傳影像' }
        : { name: 'CCD' + nn + '（下排）', ip: '192.168.4.' + n, role: 'L803K 經 iPORT', lamp: '相機背面狀態燈：橘燈恆亮 = 正常' };
      add(g, upper ? 'up' : 'lo'); V.pick.push(g);
    }
    for (var i = 0; i < 37; i++) camera(-15 + i * (30 / 36), 3.6, true, i, true);
    for (var j = 0; j < 18; j++) camera(-14 + j * (28 / 17), -3.6, false, j, false);

    // 機櫃（右側）
    var rx = 24, items = [
      ['5945 交換機', 'info', 5.0, 0.6, { name: 'HPE 5945 相機交換機', role: '相機插正面左右兩邊任一小孔；中間大孔 25、27 接兩台 Grab', lamp: '中間大孔 25、27 燈亮（綠 = 100G）；有接相機的小孔燈亮' }],
      ['上Grab', 'up', 3.2, 1.4, { name: '上Grab', ip: '192.168.10.21', role: '上排取像；網卡 ① 粗線接 上ip 左 QSFP、② 接交換機中間大孔', lamp: '網卡 ①② 兩孔綠燈亮' }],
      ['下Grab', 'lo', 1.2, 1.4, { name: '下Grab', ip: '192.168.10.22', role: '下排取像；網卡 ① 粗線接 下ip 左 QSFP、② 接交換機中間大孔', lamp: '網卡 ①② 兩孔綠燈亮' }],
      ['上ip', 'up', -0.8, 1.0, { name: '上ip（上排檢測）', ip: '192.168.10.11（控制網）・192.168.3.1（取像直連）', role: '上排檢測；小助手備援（放同一份模型）', lamp: '背面左 QSFP 接上Grab、右 QSFP 接 下ip（官方文件沒寫燈號）；RJ45 接控制網交換機' }],
      ['下ip', 'lo', -2.8, 1.0, { name: '下ip（下排檢測）', ip: '192.168.10.12（控制網）・192.168.17.1（取像直連）', role: '下排檢測；小助手主力（只在這台跑）', lamp: '背面左 QSFP 接下Grab、右 QSFP 接 上ip；RJ45 接控制網交換機' }],
      ['控制網交換機', 'ctl', -3.7, 0.3, { name: '控制網交換機（1G 非管理型）', ip: '192.168.10.0/24', role: 'Control、上ip、下ip、上Grab、下Grab 的細網路線都插這台（任一孔都可以；插上就通、不用設定）', lamp: '有接線的孔燈亮 = 接通' }]];
    var rack = add(boxMesh(T, 4.4, 10.6, 3.2, C.line), 'line'); rack.position.set(rx, 0.4, -4);
    rack.material.transparent = true; rack.material.opacity = 0.35;
    // 尺寸比例：5945 = 1U 黑色機架式（寬 44 cm、高 4.4 cm）；Grab = 工業主機（深灰）；Spark = 15×15×5 cm 金色小盒，兩台疊放
    var dims = { '5945 交換機': [3.8, 0.38, 2.6, 'black'], '上Grab': [3.8, 1.4, 2.6, 'grab'], '下Grab': [3.8, 1.4, 2.6, 'grab'],
      '上ip': [1.3, 0.44, 1.3, 'gold'], '下ip': [1.3, 0.44, 1.3, 'gold'], '控制網交換機': [2.6, 0.3, 1.6, 'panel'] };
    items.forEach(function (it) {
      var d = dims[it[0]], y = it[0] === '上ip' ? -1.6 : it[0] === '下ip' ? -2.06 : it[2];
      var m = realMesh(T, d[0], d[1], d[2], d[3]); m.position.set(rx, y, -4);
      m.userData.info = it[4]; add(m); V.pick.push(m);
      // 正面細節（交換機三區孔位、Grab 前面板、Spark 金屬格柵）都畫在 realMesh 的正面貼圖上（hpe_5945_front.png 等）
      var led = add(new T.Mesh(new T.SphereGeometry(0.1, 12, 12), mat(T, C.ok, { emissive: new T.Color(C.ok), emissiveIntensity: 0.8 })), 'ok');
      led.position.set(rx - 1.5 + (d[3] === 'gold' ? 0.9 : d[3] === 'panel' ? 0.4 : 0), y, d[3] === 'gold' ? -3.34 : d[3] === 'panel' ? -3.18 : -2.68);
      V.label(it[0], [rx + 2.6, y, -4], 'side');
    });
    // Control
    var desk = add(boxMesh(T, 4, 0.3, 2.4, C.ink2), 'ink2'); desk.position.set(rx, -2.2, 6);
    var stand = add(new T.Mesh(new T.CylinderGeometry(0.12, 0.16, 0.9, 16), mat(T, 0x2a2e33, { metalness: 0.6, roughness: 0.35 })));
    stand.position.set(rx, -1.6, 5.9);
    var bezel = add(boxMesh(T, 3.4, 2.2, 0.16, 0x1d2024, { roughness: 0.4 })); bezel.position.set(rx, -0.6, 5.88);
    var mon = boxMesh(T, 3.2, 2.0, 0.2, C.acc, { roughness: 0.15, metalness: 0.1 }); mon.position.set(rx, -0.6, 6);
    mon.userData.info = { name: 'Control 電腦', ip: '192.168.10.1', role: '唯一操作畫面；上位機（產線主控電腦）送命令進來', lamp: '主控台右上 3 個燈全綠' };
    add(mon, 'acc'); V.pick.push(mon);
    V.label('Control', [rx, 1.2, 6], 'side');
    // 線束（示意）
    function tube(pts, key, r) {
      var cur = new T.CatmullRomCurve3(pts.map(function (p) { return new T.Vector3(p[0], p[1], p[2]); }));
      var m = add(new T.Mesh(new T.TubeGeometry(cur, 60, r || 0.12, 14, false), mat(T, C[key], { roughness: 0.35 })), key);
      if ((r || 0.12) >= 0.16) cableEnds(T, cur, r, S);
      return m;
    }
    tube([[16, 4.6, 0], [19, 5.4, -2], [rx - 2, 5.0, -4]], 'info', 0.2);
    tube([[16, -4.6, 0], [19, -4, -2], [rx - 2, 4.8, -4.6]], 'info', 0.2);
    V.shadows();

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
    var V = makeView(box, { r: 29, th: 0.3, ph: 1.18, target: [0, 0, 1], rMin: 10, rMax: 80, fov: 38, shadow: 24 });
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
      var m = realMesh(T, W, H, spark ? 4.5 : 4, spark ? 'gold' : 'grab', { face: 'none' }); m.position.set(x, y, 0); m.userData.info = info;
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
        // 孔：籠子裡面黑色開口 + 旁邊兩顆燈（綠 = 接通）
        var hw = (p[4] || 0.7), hh = spark ? 0.42 : 0.5;
        var hole = new T.Mesh(new T.BoxGeometry(hw * 0.78, hh * 0.62, 0.02), new T.MeshStandardMaterial({ color: 0x07080a, roughness: 0.9 }));
        hole.position.z = 0.13; pm.add(hole);
        [-1, 1].forEach(function (s) {
          var l = new T.Mesh(new T.CircleGeometry(0.035, 12), new T.MeshStandardMaterial({ color: 0x2f9e5b, emissive: 0x2fbf6b, emissiveIntensity: s < 0 ? 0.9 : 0.15 }));
          l.position.set(s * hw * 0.32, hh * 0.42, 0.131); pm.add(l);
        });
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
    dev('上ip', 'up', 9, 3, { name: '上ip 背面（上排檢測，金色機身）', role: '由左到右：電源與 USB-C、HDMI、RJ45（控制網 192.168.10.11）、左 QSFP（接上Grab ①）、右 QSFP（接 下ip）', lamp: '官方文件沒寫 QSFP 燈號：用閃燈 SOP 確認' },
      [['RJ45', 0.25, '細網路線：接控制網交換機（192.168.10.11）', 0, 0.5, [-0.6, -0.62]], ['左 QSFP', 0.95, '粗線：接上Grab 網卡 ①', 0, 0.5, [0, 0.62]], ['右 QSFP', 1.51, '粗線：接 下ip 右 QSFP（小助手用）', 0, 0.5, [0.7, -0.62]]], 'spark');
    dev('下ip', 'lo', 9, -3, { name: '下ip 背面（下排檢測，金色機身）', role: '由左到右：電源與 USB-C、HDMI、RJ45（控制網 192.168.10.12）、左 QSFP（接下Grab ①）、右 QSFP（接 上ip）', lamp: '官方文件沒寫 QSFP 燈號：用閃燈 SOP 確認' },
      [['RJ45', 0.25, '細網路線：接控制網交換機（192.168.10.12）', 0, 0.5, [-0.6, -0.62]], ['左 QSFP', 0.95, '粗線：接下Grab 網卡 ①', 0, 0.5, [0, 0.62]], ['右 QSFP', 1.51, '粗線：接 上ip 右 QSFP（小助手用）', 0, 0.5, [0.7, -0.62]]], 'spark');

    function cable(a, b, key, info, lift) {
      var p0 = ports[a], p1 = ports[b], mid = p0.clone().lerp(p1, 0.5); mid.z += lift || 3;
      var cur = new T.CatmullRomCurve3([p0, new T.Vector3(p0.x, p0.y, p0.z + 1.5), mid, new T.Vector3(p1.x, p1.y, p1.z + 1.5), p1]);
      var m = new T.Mesh(new T.TubeGeometry(cur, 80, 0.22, 14, false), mat(T, C[key], { roughness: 0.35 }));
      m.userData.info = info; add(m, key); V.pick.push(m);
      cableEnds(T, cur, 0.17, m);    // 線頭跟著線一起換（對調 / 正確）
      m.castShadow = true;
      m.children.forEach(function (g) { g.traverse(function (o) { o.castShadow = true; }); });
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
    V.shadows();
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
    var V = makeView(box, { r: 27, th: 0, ph: Math.PI / 2 - 0.02, target: [0, 1.8, 0], rMin: 10, rMax: 80, fov: 40, shadow: 34 });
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
      var g = add(camMesh3(T, 0.72, 1.4, 0.8, C[key], -1), key);
      g.position.set(xs[i], 2.0, 0);
      var host = c.host ? c.host.replace('UpGrab', '上Grab').replace('DownGrab', '下Grab') : '';
      g.userData.info = { name: c.name + '（' + c.ccd + '）', ip: c.ip || '',
        role: '全線位置 #' + c.n + '・序號 ' + c.ser + (c.mod === 'C1' ? '・中心相機' : ''),
        state: host ? '接在 ' + host + '，已對照' : '尚未接線 / 尚未對照', ok: !!host };
      V.pick.push(g);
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
    V.catcher(90, 40, -1.1, 0.2);
    V.shadows();
    setMode('2d');
    V.size(); V.render();
    return true;
  }

  var BUILD = { machine: buildMachine, wiring: buildWiring, camnames: buildCamNames };
  // 給 setup3d.js（全機接線圖；Control 裝機設定與手冊共用）用的共用工具；它把場景登記在 scenes 裡
  var API = window.CFAOI3D = window.CFAOI3D || { scenes: {} };
  API.makeView = makeView; API.mat = mat; API.boxMesh = boxMesh; API.realMesh = realMesh; API.tok = tok; API.esc = esc; API.REAL = REAL;
  API.camMesh = camMesh3; API.cableEnds = cableEnds; API.roundBox = roundBox; API.route = route; API.plug = plug;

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
