/* CF-AOI 演算法說明：3D 頁（three.js r158，由 build_algo.py 內嵌 vendor/three-0.158.0.min.js，離線可用）。
   .three-box[data-scene=height|arch|track|zones|layers]：翻到該頁才建立場景（IntersectionObserver）；
   沒有 THREE、沒有 WebGL 或建立失敗 → 保留 .three-fallback 的靜態圖。
   資料：<script type="application/json" id="algo3d-data">（make_algo_assets.py 從 L8A 測試影像量出來的）。
   操作：拖曳旋轉、滾輪縮放、「重設視角」。只在需要時重畫（沒有持續動畫 → 不受 prefers-reduced-motion 影響）。 */
(function () {
  'use strict';
  var root = document.documentElement;
  var DATA = null;
  function data() {
    if (DATA) return DATA;
    var el = document.getElementById('algo3d-data');
    DATA = el ? JSON.parse(el.textContent) : {};
    return DATA;
  }
  function tok(name, dflt) { var v = getComputedStyle(root).getPropertyValue(name).trim(); return v || dflt; }
  function kk() { var v = parseFloat(getComputedStyle(root).getPropertyValue('--k')); return v > 0 ? v : 1; }
  function bytes(b64) { var s = atob(b64), a = new Uint8Array(s.length); for (var i = 0; i < s.length; i++) a[i] = s.charCodeAt(i); return a; }

  /* ── 共用：渲染器、軌道相機、標籤 ── */
  function makeView(box, opt) {
    var T = window.THREE;
    var host = box.querySelector('.three-stage');
    var renderer = new T.WebGLRenderer({ antialias: true, alpha: false, preserveDrawingBuffer: true });
    if (!renderer.getContext()) throw new Error('沒有 WebGL');
    host.appendChild(renderer.domElement);
    var scene = new T.Scene();
    var camera = new T.PerspectiveCamera(opt.fov || 36, 16 / 9, 0.1, 800);
    var target = new T.Vector3().fromArray(opt.target || [0, 0, 0]);
    var sph = { r: opt.r, th: opt.th, ph: opt.ph }, home = { r: opt.r, th: opt.th, ph: opt.ph };
    scene.add(new T.HemisphereLight(0xffffff, 0x7a8494, 1.5));
    var dl = new T.DirectionalLight(0xffffff, 1.5); dl.position.fromArray(opt.light || [-6, 14, 10]); scene.add(dl);
    var labels = [];
    function place() {
      var s = Math.sin(sph.ph);
      camera.position.set(target.x + sph.r * s * Math.sin(sph.th), target.y + sph.r * Math.cos(sph.ph), target.z + sph.r * s * Math.cos(sph.th));
      camera.lookAt(target);
    }
    function size() {
      var w = host.clientWidth || 1600, h = host.clientHeight || 760;
      renderer.setPixelRatio(Math.min(2, (window.devicePixelRatio || 1) * Math.max(kk(), 0.5)));
      renderer.setSize(w, h, false);
      camera.aspect = w / h; camera.updateProjectionMatrix();
    }
    var v3 = new T.Vector3();
    function render() {
      scene.background = new T.Color(tok('--card2', '#eef1f4'));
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
    function label(text, pos, cls, color) {
      var el = document.createElement('div');
      el.className = 'three-label' + (cls ? ' ' + cls : '');
      el.textContent = text;
      if (color) { el.style.color = color; el.style.borderColor = color; }
      host.appendChild(el);
      labels.push({ el: el, pos: new T.Vector3().fromArray(pos) });
    }
    var cv = renderer.domElement, down = null;
    cv.addEventListener('pointerdown', function (e) { down = { x: e.clientX, y: e.clientY, th: sph.th, ph: sph.ph }; try { cv.setPointerCapture(e.pointerId); } catch (x) { } cv.classList.add('drag'); });
    cv.addEventListener('pointermove', function (e) {
      if (!down) return;
      var s = 0.006 / Math.max(kk(), 0.3);
      sph.th = down.th - (e.clientX - down.x) * s;
      sph.ph = Math.min(1.5, Math.max(0.12, down.ph - (e.clientY - down.y) * s));
      req();
    });
    function up() { down = null; cv.classList.remove('drag'); }
    cv.addEventListener('pointerup', up);
    cv.addEventListener('pointercancel', up);
    cv.addEventListener('wheel', function (e) {
      e.preventDefault();
      sph.r = Math.min(home.r * 2.5, Math.max(home.r * 0.35, sph.r * (e.deltaY > 0 ? 1.1 : 0.9)));
      req();
    }, { passive: false });
    Array.prototype.forEach.call(box.querySelectorAll('[data-act=reset]'), function (b) {
      b.addEventListener('click', function () { sph.r = home.r; sph.th = home.th; sph.ph = home.ph; req(); });
    });
    window.addEventListener('resize', function () { size(); req(); });
    document.addEventListener('fullscreenchange', function () { setTimeout(function () { size(); req(); }, 150); });
    var bt = document.getElementById('btn-theme');
    if (bt) bt.addEventListener('click', function () { setTimeout(req, 60); });
    size();
    return { T: T, scene: scene, label: label, req: req, render: render, size: size };
  }

  /* 灰階高度場：g = Uint8Array(w × h)；回傳 Mesh。tint(x, y) → [r, g, b] 乘在灰階上（可省略）。 */
  function heightMesh(T, g, w, h, sx, sz, sy, tint) {
    var pos = new Float32Array(w * h * 3), col = new Float32Array(w * h * 3), idx = [];
    var lo = 255, hi = 0, i, x, y;
    for (i = 0; i < g.length; i++) { if (g[i] < lo) lo = g[i]; if (g[i] > hi) hi = g[i]; }
    for (y = 0; y < h; y++) for (x = 0; x < w; x++) {
      i = y * w + x;
      pos[i * 3] = (x - w / 2) * sx; pos[i * 3 + 1] = g[i] * sy; pos[i * 3 + 2] = (y - h / 2) * sz;
      var v = 0.12 + 0.88 * (g[i] - lo) / Math.max(1, hi - lo), t = tint ? tint(x, y) : [1, 1, 1];
      col[i * 3] = v * t[0]; col[i * 3 + 1] = v * t[1]; col[i * 3 + 2] = v * t[2];
    }
    for (y = 0; y < h - 1; y++) for (x = 0; x < w - 1; x++) {
      i = y * w + x;
      idx.push(i, i + w, i + 1, i + 1, i + w, i + w + 1);
    }
    var geo = new T.BufferGeometry();
    geo.setAttribute('position', new T.BufferAttribute(pos, 3));
    geo.setAttribute('color', new T.BufferAttribute(col, 3));
    geo.setIndex(idx);
    geo.computeVertexNormals();
    return new T.Mesh(geo, new T.MeshLambertMaterial({ vertexColors: true, side: T.DoubleSide }));
  }
  function ball(T, r, color) { return new T.Mesh(new T.SphereGeometry(r, 20, 14), new T.MeshBasicMaterial({ color: color })); }
  function poly(T, pts, color, w) {
    var g = new T.BufferGeometry().setFromPoints(pts.map(function (p) { return new T.Vector3(p[0], p[1], p[2]); }));
    return new T.Line(g, new T.LineBasicMaterial({ color: color, linewidth: w || 1 }));
  }
  function quad(T, a, b, c, d, color, op) {   // 四個角（順時針）→ 半透明面
    var g = new T.BufferGeometry();
    g.setAttribute('position', new T.BufferAttribute(new Float32Array([].concat(a, b, c, d)), 3));
    g.setIndex([0, 1, 2, 0, 2, 3]);
    return new T.Mesh(g, new T.MeshBasicMaterial({ color: color, transparent: true, opacity: op, side: T.DoubleSide, depthWrite: false }));
  }

  /* ── (a) 真缺陷附近的灰階高度場 ＋ 同列 6 個鄰點 ── */
  function sceneHeight(box) {
    var d = data().defect, g = bytes(d.b64);
    var sx = 0.1, sz = 0.22, sy = 0.035;
    var v = makeView(box, { r: 21, th: -0.42, ph: 0.92, target: [0, 1.8, 0], fov: 34 });
    var T = v.T;
    v.scene.add(heightMesh(T, g, d.w, d.h, sx, sz, sy));
    function at(px, py) { var xi = Math.round(px), yi = Math.round(py); return g[yi * d.w + xi]; }
    function P(px, py, lift) { return [(px - d.w / 2) * sx, at(px, py) * sy + (lift || 0), (py - d.h / 2) * sz]; }
    // 同一列的剖面線
    var row = [];
    for (var x = 0; x < d.w; x++) row.push(P(x, d.cy, 0.06));
    v.scene.add(poly(T, row, 0xffd21f));
    v.scene.add(quad(T, [-d.w / 2 * sx, 0, (d.cy - d.h / 2) * sz], [d.w / 2 * sx, 0, (d.cy - d.h / 2) * sz],
      [d.w / 2 * sx, 4.6, (d.cy - d.h / 2) * sz], [-d.w / 2 * sx, 4.6, (d.cy - d.h / 2) * sz], 0xffd21f, 0.10));
    var ks = [-3, -2, -1, 1, 2, 3];
    ks.forEach(function (k, i) {
      var px = d.cx + k * d.pitch, p = P(px, d.cy, 0.22);
      var b = ball(T, 0.2, 0xffb000); b.position.fromArray(p); v.scene.add(b);
      v.scene.add(poly(T, [p, [p[0], p[1] + 1.5, p[2]]], 0xffb000));
      v.label((k > 0 ? '+' : '') + k + '：' + d.nb[i].toFixed(1), [p[0], p[1] + 1.6, p[2]]);
    });
    var c = P(d.cx, d.cy, 0.24), cb = ball(T, 0.24, 0xe11d1d); cb.position.fromArray(c); v.scene.add(cb);
    v.scene.add(poly(T, [c, [c[0], c[1] + 2.6, c[2]]], 0xe11d1d));
    v.label('缺陷：' + d.c.toFixed(1), [c[0], c[1] + 2.7, c[2]], '', tok('--bad', '#b91c1c'));
    v.label('同一列（同一瞬間拍的）', [-d.w / 2 * sx + 1.6, 4.7, (d.cy - d.h / 2) * sz], 'muted');
    return v;
  }

  /* ── (b) 暗角：欄亮度是一道拱 ── */
  function sceneArch(box) {
    var d = data().vignette, W = 16, D = 9.8, hs = 0.05;
    var v = makeView(box, { r: 27, th: -0.5, ph: 1.0, target: [0, 1.6, -0.6], fov: 34 });
    var T = v.T;
    var floor = new T.Mesh(new T.PlaneGeometry(W, D), new T.MeshBasicMaterial({ color: 0xffffff }));
    floor.rotation.x = -Math.PI / 2; floor.position.set(0, 0, D / 2 - 4.9);
    v.scene.add(floor);
    if (d.thumb) new T.TextureLoader().load(d.thumb, function (tx) { if (T.SRGBColorSpace) tx.colorSpace = T.SRGBColorSpace; floor.material.map = tx; floor.material.needsUpdate = true; v.req(); });
    var cols = [tok('--acc', '#0b7d8c'), tok('--upper', '#6a3cb4'), tok('--warn', '#b45309')];
    d.curves.forEach(function (c, ci) {
      var z = -4.9 - ci * 1.5, n = c.env.length, pos = [], idx = [], top = [];
      for (var i = 0; i < n; i++) {
        var x = (i / (n - 1) - 0.5) * W, y = c.env[i] * hs;
        pos.push(x, 0, z, x, y, z); top.push([x, y, z]);
        if (i < n - 1) idx.push(i * 2, i * 2 + 1, i * 2 + 2, i * 2 + 1, i * 2 + 3, i * 2 + 2);
      }
      var g = new T.BufferGeometry();
      g.setAttribute('position', new T.BufferAttribute(new Float32Array(pos), 3)); g.setIndex(idx);
      v.scene.add(new T.Mesh(g, new T.MeshBasicMaterial({ color: cols[ci], transparent: true, opacity: 0.55, side: T.DoubleSide, depthWrite: false })));
      v.scene.add(poly(T, top, cols[ci]));
      v.label(c.ccd + '：中間 ' + Math.round(c.mid), [0, c.mid * hs + 0.5, z], '', cols[ci]);
      v.label('左 ' + c.lp + '%', [-W / 2, c.left * hs + 0.2, z], 'muted');
      v.label('右 ' + c.rp + '%', [W / 2, c.right * hs + 0.2, z], 'muted');
    });
    v.label('IP03 的整張影像（縮圖）', [0, 0.1, D - 4.6], 'muted');
    return v;
  }

  /* ── (c) 28 張疊起來：晶片邊的軌跡（歪斜 ＋ 蛇行） ── */
  function sceneTrack(box) {
    var d = data().track, X0 = d.xmin, sx = 0.085, dz = 0.62;
    var n = d.nslice, Wx = (d.xmax - d.xmin) * sx, Dz = n * dz;
    var v = makeView(box, { r: 31, th: 0.62, ph: 0.74, target: [0, -1.2, 0], fov: 34, light: [4, 16, 8] });
    var T = v.T;
    function PX(x) { return (x - X0) * sx - Wx / 2; }
    function PZ(s, f) { return (s - 1 + f) * dz - Dz / 2; }
    for (var s = 1; s <= n; s++) {
      var m = new T.Mesh(new T.BoxGeometry(Wx, 0.12, dz * 0.94), new T.MeshLambertMaterial({ color: d.slices[String(s)] ? (s % 2 ? 0xdfe6ec : 0xcbd5de) : 0x9aa6b2 }));
      m.position.set(0, -0.06, PZ(s, 0.5)); v.scene.add(m);
    }
    Object.keys(d.slices).forEach(function (key) {
      var s = +key, e = d.slices[key], nb = e.length, in1 = [], out1 = [];
      for (var b = 0; b < nb; b++) { in1.push([PX(e[b][1]), 0.05, PZ(s, (b + 0.5) / nb)]); out1.push([PX(e[b][1] - d.dw), 0.05, PZ(s, (b + 0.5) / nb)]); }   // dummy 寬度用實測的中位數（外緣的逐段量測較吵）
      var pos = [], idx = [];
      for (b = 0; b < nb; b++) { pos.push(out1[b][0], 0.03, out1[b][2], in1[b][0], 0.03, in1[b][2]); if (b < nb - 1) idx.push(b * 2, b * 2 + 1, b * 2 + 2, b * 2 + 1, b * 2 + 3, b * 2 + 2); }
      var g = new T.BufferGeometry(); g.setAttribute('position', new T.BufferAttribute(new Float32Array(pos), 3)); g.setIndex(idx);
      v.scene.add(new T.Mesh(g, new T.MeshBasicMaterial({ color: 0xff7ad9, transparent: true, opacity: 0.75, side: T.DoubleSide })));
      v.scene.add(poly(T, in1, 0x0b7d8c));
      // 圖樣（邊的右側）淡淡鋪一層
      v.scene.add(quad(T, [in1[0][0], 0.015, PZ(s, 0)], [Wx / 2, 0.015, PZ(s, 0)], [Wx / 2, 0.015, PZ(s, 1)], [in1[nb - 1][0], 0.015, PZ(s, 1)], 0x14b8cc, 0.22));
    });
    d.roi.forEach(function (r) {
      var x = PX(r.x), z0 = PZ(r.s0, 0), z1 = PZ(r.s1, 1);
      v.scene.add(quad(T, [x, 0, z0], [x, 0, z1], [x, 1.6, z1], [x, 1.6, z0], 0xe11d1d, 0.28));
      v.scene.add(poly(T, [[x, 1.6, z0], [x, 1.6, z1]], 0xe11d1d));
      v.label('配方 ROI 左邊界 ' + r.x + '（固定）', [x, 1.7, (z0 + z1) / 2], '', tok('--bad', '#b91c1c'));
    });
    v.label('第 1 張', [-Wx / 2 - 0.4, 0.1, PZ(1, 0.5)], 'muted');
    v.label('第 ' + n + ' 張', [-Wx / 2 - 0.4, 0.1, PZ(n, 0.5)], 'muted');
    v.label('晶片邊（每 64 列實測）', [PX(d.last) + 2.2, 0.9, PZ(23, 0.5)], '', tok('--acc', '#0b7d8c'));
    v.label('兩顆晶片之間', [0, 0.2, PZ(14.5, 0.5)], 'muted');
    v.label('空白', [PX(d.xmin + 14), 0.2, PZ(6, 0.5)], 'muted');
    v.label('圖樣', [PX(d.xmax - 14), 0.2, PZ(6, 0.5)], 'muted');
    return v;
  }

  /* ── (d) 晶片邊的三區：空白 / dummy / 圖樣 ── */
  function sceneZones(box) {
    var d = data().zones, g = bytes(d.b64);
    var sx = 0.085, sz = 0.085, sy = 0.022;
    var v = makeView(box, { r: 24, th: -0.34, ph: 0.8, target: [0, 1.2, 0], fov: 34 });
    var T = v.T;
    function band(y) { var a = d.y0 + y, B = d.bands[0]; d.bands.forEach(function (b) { if (a >= b.y0) B = b; }); return B; }
    v.scene.add(heightMesh(T, g, d.w, d.h, sx, sz, sy, function (x, y) {
      var b = band(y), ax = d.x0 + x;
      return ax < b.t0 ? [1, 1, 1] : (ax <= b.t1 ? [1, 0.62, 0.9] : [0.72, 0.95, 1]);
    }));
    function PX(ax) { return (ax - d.x0 - d.w / 2) * sx; }
    function PZ(y) { return (y - d.h / 2) * sz; }
    function H(ax, y) { return g[Math.round(y) * d.w + Math.round(ax - d.x0)] * sy; }
    d.bands.forEach(function (b) {
      var z0 = PZ(b.y0 - d.y0), z1 = PZ(Math.min(d.h, b.y0 - d.y0 + 64));
      [b.t0, b.t1 + 1].forEach(function (ax) {
        var x = PX(ax);
        v.scene.add(quad(T, [x, 0, z0], [x, 0, z1], [x, 3.4, z1], [x, 3.4, z0], 0xff4fc8, 0.22));
        v.scene.add(poly(T, [[x, 3.4, z0], [x, 3.4, z1]], 0xff4fc8));
      });
    });
    var xr = PX(d.roi_x);
    v.scene.add(poly(T, [[xr, 3.9, PZ(0)], [xr, 3.9, PZ(d.h)]], 0xe11d1d));
    v.scene.add(quad(T, [xr, 0, PZ(0)], [xr, 0, PZ(d.h)], [xr, 3.9, PZ(d.h)], [xr, 3.9, PZ(0)], 0xe11d1d, 0.10));
    var b0 = d.bands[0], yc = 40;
    // 圖樣裡靠邊的像素：同列往內 1–6 個週期
    var px0 = b0.t1 + 1 + 0.55 * d.pitch_x;
    var c = ball(T, 0.3, 0xe11d1d); c.position.set(PX(px0), H(px0, yc) + 0.2, PZ(yc)); v.scene.add(c);
    for (var k = 1; k <= 6; k++) {
      var ax = px0 + k * d.pitch_x; if (ax > d.x0 + d.w - 2) break;
      var s = ball(T, 0.26, k <= 3 ? 0xffb000 : 0x22c55e); s.position.set(PX(ax), H(ax, yc) + 0.18, PZ(yc)); v.scene.add(s);
    }
    // dummy 欄的像素：同欄上下 1–3 個 Y 週期
    var dxm = (b0.t0 + b0.t1) / 2, yd = 64;
    var c2 = ball(T, 0.3, 0xe11d1d); c2.position.set(PX(dxm), H(dxm, yd) + 0.2, PZ(yd)); v.scene.add(c2);
    [-3, -2, -1, 1, 2, 3].forEach(function (k) {
      var y = yd + k * d.pitch_y; if (y < 1 || y > d.h - 2) return;
      var s = ball(T, 0.26, 0x06b6d4); s.position.set(PX(dxm), H(dxm, y) + 0.18, PZ(y)); v.scene.add(s);
    });
    v.label('① 空白', [PX(b0.t0 - 28), 4.0, PZ(0)]);
    v.label('② dummy 欄：上下比', [PX(dxm), 4.4, PZ(0)], '', tok('--lower', '#a1306a'));
    v.label('③ 圖樣：同列往內比', [PX(b0.t1 + 70), 4.0, PZ(0)], '', tok('--acc', '#0b7d8c'));
    v.label('配方 ROI 左邊界（固定）', [xr, 4.0, PZ(d.h)], '', tok('--bad', '#b91c1c'));
    return v;
  }

  /* ── (e) 晶片邊分層：空白 / 暗帶 / 細紋帶 / 亮線 / dummy 欄 / 圖樣（TGT_PS IP09 第 5 張） ── */
  function sceneLayers(box) {
    var d = data().layers, g = bytes(d.b64);
    var sx = 0.06, sz = 0.12, sy = 0.03;
    var v = makeView(box, { r: 30, th: -0.3, ph: 0.86, target: [0, 1.0, 0], fov: 34 });
    var T = v.T;
    function hex(c) { var n = parseInt(c.slice(1), 16); return [((n >> 16) & 255) / 255, ((n >> 8) & 255) / 255, (n & 255) / 255]; }
    var tint = d.layers.map(function (L) { var c = hex(L.color); return [0.45 + 0.55 * c[0], 0.45 + 0.55 * c[1], 0.45 + 0.55 * c[2]]; });
    function layerOf(x) { var ax = d.x0 + x; for (var i = 0; i < d.layers.length; i++) if (ax < d.layers[i].x1) return i; return d.layers.length - 1; }
    v.scene.add(heightMesh(T, g, d.w, d.h, sx, sz, sy, function (x) { return tint[layerOf(x)]; }));
    function PX(ax) { return (ax - d.x0 - d.w / 2) * sx; }
    var z0 = -d.h / 2 * sz, z1 = d.h / 2 * sz;
    d.layers.forEach(function (L, i) {
      var c = parseInt(L.color.slice(1), 16);
      if (i) {
        var x = PX(L.x0);
        v.scene.add(quad(T, [x, 0, z0], [x, 0, z1], [x, 4.4, z1], [x, 4.4, z0], c, 0.16));
        v.scene.add(poly(T, [[x, 4.4, z0], [x, 4.4, z1]], c));
      }
      var narrow = L.x1 - L.x0 < 40;
      v.label(L.name + '｜' + L.dist, [PX((L.x0 + L.x1) / 2), [5.0, 5.6, 6.3, 8.0, 7.1, 5.4][i] || 5.0, z0], '', L.color === '#ffd21f' ? tok('--warn', '#b45309') : L.color);
    });
    return v;
  }

  var SCENES = { height: sceneHeight, arch: sceneArch, track: sceneTrack, zones: sceneZones, layers: sceneLayers };

  function setup(box) {
    var kind = box.getAttribute('data-scene'), done = false;
    if (!SCENES[kind]) return;
    function fail(why) { box.classList.remove('three-ok'); box.classList.add('three-failed'); box.setAttribute('data-why', why || ''); }
    function start() {
      if (done) return; done = true;
      if (!window.THREE) return fail('no-three');
      try {
        box.classList.add('three-ok');           // 先顯示 .three-stage 才量得到尺寸
        var v = SCENES[kind](box);
        v.size(); v.render();
        box.setAttribute('data-ready', '1');
      } catch (e) {
        fail(String(e && e.message || e));
        var st = box.querySelector('.three-stage'); if (st) st.innerHTML = '';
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
