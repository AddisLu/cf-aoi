/* CF-AOI 操作手冊：16:9 全螢幕頁面 — 等比縮放、翻頁（← → PageUp PageDown）、頁碼。manual.js 之後載入。 */
(function () {
  var root = document.documentElement, de0 = root;
  root.classList.add('deck');
  function pages() { return Array.prototype.slice.call(document.querySelectorAll('#content section.page')); }
  function fit() {
    var de = document.documentElement;
    var k = Math.min((de.clientWidth || window.innerWidth) / 1920, (de.clientHeight || window.innerHeight) / 1080);
    root.style.setProperty('--k', k.toFixed(5));
  }
  function cur() {
    var ps = pages(), y = window.pageYOffset + window.innerHeight / 2;
    for (var i = ps.length - 1; i >= 0; i--) if (ps[i].offsetTop <= y) return i;
    return 0;
  }
  function go(i) {
    var ps = pages();
    i = Math.max(0, Math.min(ps.length - 1, i));
    window.scrollTo(0, ps[i].offsetTop);
  }
  function isTyping(el) {
    if (!el) return false;
    var t = (el.tagName || '').toLowerCase();
    return t === 'input' || t === 'textarea' || t === 'select' || el.isContentEditable;
  }
  function init() {
    fit();
    var nav = document.createElement('div');
    nav.id = 'deck-nav';
    nav.innerHTML = '<button type="button" id="pg-prev" title="上一頁（← / PageUp）" aria-label="上一頁">&#8249;</button>' +
      '<span class="n" id="pg-n" aria-live="polite"></span>' +
      '<button type="button" id="pg-next" title="下一頁（→ / PageDown）" aria-label="下一頁">&#8250;</button>';
    document.body.appendChild(nav);
    var n = document.getElementById('pg-n');
    function upd() { n.textContent = (cur() + 1) + ' / ' + pages().length; }
    document.getElementById('pg-prev').addEventListener('click', function () { go(cur() - 1); });
    document.getElementById('pg-next').addEventListener('click', function () { go(cur() + 1); });
    window.addEventListener('scroll', upd, { passive: true });
    window.addEventListener('resize', function () { var c = cur(); fit(); go(c); upd(); });
    document.addEventListener('keydown', function (e) {
      if (e.altKey || e.ctrlKey || e.metaKey || isTyping(document.activeElement)) return;
      if (document.body.classList.contains('toc-open')) return;
      var lb = document.getElementById('lightbox'); if (lb && !lb.hidden) return;
      var k = e.key;
      if (k === 'ArrowRight' || k === 'PageDown' || k === 'ArrowDown' || (k === ' ' && !e.shiftKey)) { e.preventDefault(); go(cur() + 1); }
      else if (k === 'ArrowLeft' || k === 'PageUp' || k === 'ArrowUp' || (k === ' ' && e.shiftKey)) { e.preventDefault(); go(cur() - 1); }
      else if (k === 'End') { e.preventDefault(); go(pages().length - 1); }
    });
    var fs = document.getElementById('btn-full');
    if (fs) fs.addEventListener('click', function () {
      try {
        if (document.fullscreenElement) document.exitFullscreen();
        else if (de0.requestFullscreen) de0.requestFullscreen();
      } catch (e) {}
    });
    document.addEventListener('fullscreenchange', function () { var c = cur(); setTimeout(function () { fit(); go(c); upd(); }, 120); });
    upd();
    var mo = /[?&]only=(\d+)/.exec(location.search);   // 只顯示第 N 頁（截圖 / 檢查用）
    if (mo) { var ps0 = pages(), oi = parseInt(mo[1], 10) - 1; ps0.forEach(function (p, i) { if (i !== oi) p.style.display = 'none'; }); upd = function () { n.textContent = (oi + 1) + ' / ' + ps0.length; }; upd(); }
    var mp = /[?&]p=(\d+)/.exec(location.search);
    if (mp) setTimeout(function () { go(parseInt(mp[1], 10) - 1); upd(); }, 30);
  }
  fit();
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', init); else init();
  window.addEventListener('beforeprint', function () { root.style.setProperty('--k', '0.5846'); });
  window.addEventListener('afterprint', fit);
})();
