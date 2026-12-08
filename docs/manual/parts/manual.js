/* CF-AOI Control 操作手冊 — 便利工具（純原生 JS，ES2017，離線）
 * 功能：主題 / 字級、全文搜尋、異常代碼查詢與快查面板、跳轉歷史（返回）、
 *       目錄 scroll-spy 與抽屜、回頂端浮動鈕、截圖 lightbox、標題錨點複製、快捷鍵。
 * DOM 契約見 tools_demo.html 與 manual.css。
 */
(function () {
  'use strict';

  var KEY_THEME = 'cfaoi-manual-theme';
  var KEY_FONT = 'cfaoi-manual-font';
  var root = document.documentElement;

  function store(k, v) {
    try {
      if (v === undefined) return window.localStorage.getItem(k);
      if (v === null) window.localStorage.removeItem(k); else window.localStorage.setItem(k, v);
    } catch (e) { /* 無痕或停用儲存：忽略 */ }
    return null;
  }

  /* ---------- 主題（盡早套用，避免閃爍） ---------- */
  var mq = null;
  try { mq = window.matchMedia ? window.matchMedia('(prefers-color-scheme: dark)') : null; } catch (e) { mq = null; }
  function systemTheme() { return mq && mq.matches ? 'dark' : 'light'; }
  function applyTheme(t) {
    root.setAttribute('data-theme', t);
    var b = document.getElementById('btn-theme');
    if (b) b.innerHTML = t === 'dark' ? '&#9681; 淺色' : '&#9681; 深色';
  }
  var savedTheme = store(KEY_THEME);
  applyTheme(savedTheme === 'dark' || savedTheme === 'light' ? savedTheme : systemTheme());
  var savedFont = store(KEY_FONT);
  if (savedFont === '1' || savedFont === '2') root.setAttribute('data-font', savedFont);

  function ready(fn) {
    if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', fn);
    else fn();
  }

  ready(function () {
    var $ = function (id) { return document.getElementById(id); };
    var content = $('content');
    var toc = $('toc');
    if (!content) return;

    function barH() { var b = $('bar'); return b ? b.offsetHeight : 52; }
    function isTyping(el) {
      if (!el) return false;
      var t = el.tagName;
      return t === 'INPUT' || t === 'TEXTAREA' || t === 'SELECT' || el.isContentEditable;
    }
    function esc(s) {
      return String(s).replace(/[&<>"]/g, function (c) {
        return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c];
      });
    }

    /* 主題 / 字級 / 列印按鈕 */
    applyTheme(root.getAttribute('data-theme'));
    on($('btn-theme'), 'click', function () {
      var t = root.getAttribute('data-theme') === 'dark' ? 'light' : 'dark';
      applyTheme(t); store(KEY_THEME, t);
    });
    if (mq) {
      var mqHandler = function () { if (!store(KEY_THEME)) applyTheme(systemTheme()); };
      if (mq.addEventListener) mq.addEventListener('change', mqHandler);
      else if (mq.addListener) mq.addListener(mqHandler);
    }
    var FONT_NAMES = ['標準', '大', '特大'];
    function fontTitle() {
      var b = $('btn-font');
      if (b) b.title = '字級：目前「' + FONT_NAMES[+(root.getAttribute('data-font') || 0)] + '」，點一下切換（標準 → 大 → 特大）';
    }
    fontTitle();
    on($('btn-font'), 'click', function () {
      var f = (+(root.getAttribute('data-font') || 0) + 1) % 3;
      if (f) root.setAttribute('data-font', String(f)); else root.removeAttribute('data-font');
      store(KEY_FONT, f ? String(f) : null);
      fontTitle();
    });
    on($('btn-print'), 'click', function () { closeAllPops(); window.print(); });

    function on(el, ev, fn, opt) { if (el) el.addEventListener(ev, fn, opt || false); }

    /* ================= 跳轉歷史 ================= */
    var stack = [];           // [{y, label}]
    var useHistory = true;    // pushState 是否可用
    var MAX = 50;

    function updateBack() {
      var b = $('btn-back'), n = $('back-n');
      if (b) {
        b.disabled = stack.length === 0;
        var last = stack[stack.length - 1];
        b.title = '返回上一次跳轉前的位置（Alt+←）' + (last && last.label ? '\n上一處：' + last.label : '');
      }
      if (n) n.textContent = stack.length ? String(stack.length) : '';
    }
    function currentLabel() {
      var s = currentSection();
      return s ? (s.getAttribute('data-title') || '') : '';
    }
    function pushJump(hash) {
      stack.push({ y: window.pageYOffset, label: currentLabel() });
      if (stack.length > MAX) stack.shift();
      if (useHistory) {
        try {
          var url = hash ? '#' + hash : location.href;
          history.pushState({ mj: stack.length }, '', url);
        } catch (e) { useHistory = false; }
      }
      updateBack();
    }
    function popTo(n) {
      var rec = null;
      while (stack.length > n) rec = stack.pop();
      if (rec) window.scrollTo(0, rec.y);
      updateBack();
    }
    window.addEventListener('popstate', function (e) {
      // 狀態 mj = 該歷史點對應的堆疊長度；退回到 mj 就把堆疊彈到 mj 並捲回最後彈出的位置
      var n = e.state && typeof e.state.mj === 'number' ? e.state.mj : 0;
      if (n < 0) n = 0;
      if (stack.length > n) popTo(n);
    });
    function goBack() {
      if (!stack.length) return;
      if (useHistory) {
        var before = stack.length;
        try { history.back(); } catch (e) { useHistory = false; }
        // 內嵌瀏覽器若沒觸發 popstate，就自行退
        setTimeout(function () { if (stack.length === before) popTo(before - 1); }, 250);
      } else {
        popTo(stack.length - 1);
      }
    }
    on($('btn-back'), 'click', goBack);
    updateBack();

    function scrollToEl(el, center) {
      // 16:9 投影片模式：一律捲到所在那一頁的頂端（每頁剛好一屏，對齊 scroll-snap）
      var pg = document.documentElement.classList.contains('deck') && el.closest ? el.closest('section.page') : null;
      if (pg) { window.scrollTo(0, pg.offsetTop); return; }
      var r = el.getBoundingClientRect();
      var y = r.top + window.pageYOffset - barH() - 12;
      if (center) y = r.top + window.pageYOffset - Math.max(barH() + 12, (window.innerHeight - r.height) / 3);
      window.scrollTo(0, Math.max(0, y));
    }
    function flash(el) {
      if (!el) return;
      el.classList.remove('flash');
      void el.offsetWidth; // 重新觸發動畫
      el.classList.add('flash');
      setTimeout(function () { el.classList.remove('flash'); }, 2600);
    }
    function jumpToId(id, opts) {
      var el = document.getElementById(id);
      if (!el) return false;
      pushJump(id);
      scrollToEl(el);
      if (/^code-/.test(id) || (opts && opts.flash)) flash(el);
      closeToc();
      return true;
    }

    /* ================= 目錄 scroll-spy / 抽屜 ================= */
    var sections = Array.prototype.slice.call(content.querySelectorAll('section.page'));
    var tocLinks = {};
    if (toc) {
      Array.prototype.forEach.call(toc.querySelectorAll('a[href^="#"]'), function (a) {
        var id = decodeURIComponent(a.getAttribute('href').slice(1));
        if (id) tocLinks[id] = a;
      });
      if (!toc.querySelector('.toc-top')) {
        var tt = document.createElement('a');
        tt.href = '#'; tt.className = 'toc-top'; tt.textContent = '⤒ 回頂端';
        tt.addEventListener('click', function (e) { e.preventDefault(); goTop(); closeToc(); });
        toc.appendChild(tt);
      }
    }
    function currentSection() {
      var line = barH() + 90, cur = sections[0] || null;
      for (var i = 0; i < sections.length; i++) {
        if (sections[i].getBoundingClientRect().top <= line) cur = sections[i]; else break;
      }
      return cur;
    }
    var activeL1 = null, activeL2 = null;
    function spy() {
      if (!toc) return;
      var sec = currentSection();
      var a1 = sec ? tocLinks[sec.id] : null;
      var a2 = null;
      if (sec) {
        var line = barH() + 90;
        var hs = sec.querySelectorAll('[id]');
        for (var i = 0; i < hs.length; i++) {
          if (!tocLinks[hs[i].id]) continue;
          if (hs[i].getBoundingClientRect().top <= line) a2 = tocLinks[hs[i].id]; else break;
        }
      }
      if (a1 !== activeL1) {
        if (activeL1) activeL1.classList.remove('active');
        if (a1) { a1.classList.add('active'); keepVisible(a1); }
        activeL1 = a1;
      }
      if (a2 !== activeL2) {
        if (activeL2) activeL2.classList.remove('active-sub');
        if (a2) a2.classList.add('active-sub');
        activeL2 = a2;
      }
    }
    function keepVisible(a) {
      var top = a.offsetTop, h = toc.clientHeight;
      if (top < toc.scrollTop + 40 || top > toc.scrollTop + h - 60) toc.scrollTop = Math.max(0, top - h / 3);
    }
    function openToc(open) {
      document.body.classList.toggle('toc-open', open);
      var m = $('btn-menu'); if (m) m.setAttribute('aria-expanded', open ? 'true' : 'false');
    }
    function closeToc() { openToc(false); }
    on($('btn-menu'), 'click', function () { openToc(!document.body.classList.contains('toc-open')); });
    on($('toc-mask'), 'click', closeToc);

    /* ================= 回頂端 ================= */
    function goTop() {   // Home 鍵 / 工具列「導覽」：回導覽頁（沒有導覽頁才回最上面）
      if (document.getElementById('sec-nav')) { jumpToId('sec-nav'); return; }
      if (window.pageYOffset > 0) pushJump('');
      window.scrollTo(0, 0);
    }
    on($('btn-top'), 'click', goTop);
    on($('fab-top'), 'click', goTop);
    var fab = $('fab-top');
    var ticking = false;
    function onScroll() {
      if (ticking) return;
      ticking = true;
      window.requestAnimationFrame(function () {
        ticking = false;
        if (fab) fab.classList.toggle('show', window.pageYOffset > 600);
        spy();
      });
    }
    window.addEventListener('scroll', onScroll, { passive: true });
    window.addEventListener('resize', onScroll);
    onScroll();

    /* ================= 連結攔截（content / toc 內的 #錨點） ================= */
    document.addEventListener('click', function (e) {
      if (e.defaultPrevented || e.button !== 0 || e.ctrlKey || e.metaKey || e.shiftKey) return;
      var a = e.target.closest ? e.target.closest('a[href^="#"]') : null;
      if (!a || !(content.contains(a) || (toc && toc.contains(a)))) return;
      var id = decodeURIComponent(a.getAttribute('href').slice(1));
      if (!id) return;
      if (document.getElementById(id)) { e.preventDefault(); jumpToId(id); }
    });

    /* ================= 全文搜尋 ================= */
    var q = $('q'), qCount = $('q-count'), qPop = $('q-pop');
    var hits = [], cur = -1, lastTerm = '', jumpedThisTerm = false, timer = 0;
    var MAX_HITS = 3000;

    function clearHits() {
      var parents = [];
      for (var i = 0; i < hits.length; i++) {
        var m = hits[i], p = m.parentNode;
        if (!p) continue;
        p.replaceChild(document.createTextNode(m.textContent), m);
        if (parents.indexOf(p) < 0) parents.push(p);
      }
      for (var j = 0; j < parents.length; j++) parents[j].normalize();
      hits = []; cur = -1;
    }
    function textNodes() {
      var out = [];
      var w = document.createTreeWalker(content, NodeFilter.SHOW_TEXT, {
        acceptNode: function (n) {
          if (!n.data || !n.data.trim()) return NodeFilter.FILTER_REJECT;
          var p = n.parentNode;
          if (!p || !p.closest) return NodeFilter.FILTER_REJECT;
          if (p.closest('svg,script,style,.anchor,.co')) return NodeFilter.FILTER_REJECT;
          return NodeFilter.FILTER_ACCEPT;
        }
      });
      var n;
      while ((n = w.nextNode())) out.push(n);
      return out;
    }
    function runSearch(term) {
      clearHits();
      lastTerm = term; jumpedThisTerm = false;
      if (!term) { renderCount(); hidePop(); return; }
      var needle = term.toLowerCase(), L = needle.length;
      var nodes = textNodes();
      for (var i = 0; i < nodes.length && hits.length < MAX_HITS; i++) {
        var node = nodes[i], low = node.data.toLowerCase();
        if (low.length !== node.data.length) continue; // 避免大小寫轉換改變長度的罕見字
        var idx = low.indexOf(needle), pos = [];
        while (idx >= 0) { pos.push(idx); idx = low.indexOf(needle, idx + L); }
        if (!pos.length) continue;
        var created = [];
        for (var k = pos.length - 1; k >= 0; k--) {
          var after = node.splitText(pos[k]);
          after.splitText(L);
          var mark = document.createElement('mark');
          mark.className = 'hit';
          after.parentNode.replaceChild(mark, after);
          mark.appendChild(after);
          created.unshift(mark);
        }
        hits.push.apply(hits, created);
      }
      if (hits.length) setCur(0, false);
      renderCount();
      renderPop();
    }
    function renderCount() {
      if (!qCount) return;
      if (!lastTerm) qCount.textContent = '';
      else if (!hits.length) qCount.textContent = '0 筆';
      else qCount.textContent = (cur + 1) + ' / ' + hits.length + (hits.length >= MAX_HITS ? '+' : '');
    }
    function setCur(i, scroll) {
      if (!hits.length) return;
      if (cur >= 0 && hits[cur]) hits[cur].classList.remove('cur');
      cur = (i + hits.length) % hits.length;
      var m = hits[cur];
      m.classList.add('cur');
      if (scroll) {
        if (!jumpedThisTerm) { pushJump(''); jumpedThisTerm = true; }
        scrollToEl(m, true);
      }
      renderCount();
      if (qPop) {
        var items = qPop.querySelectorAll('a');
        for (var j = 0; j < items.length; j++) items[j].classList.toggle('sel', +items[j].getAttribute('data-i') === cur);
      }
    }
    function blockOf(m) {
      return m.closest('p,li,td,th,h2,h3,h4,figcaption,dd,dt,pre,.lead,.step-text') || m.parentNode;
    }
    function excerpt(m) {
      var blk = blockOf(m), full = blk.textContent.replace(/\s+/g, ' ');
      var r = document.createRange();
      r.setStart(blk, 0); r.setEndBefore(m);
      var before = r.toString().replace(/\s+/g, ' ');
      var off = before.length, len = m.textContent.length;
      var s = Math.max(0, off - 20), e2 = Math.min(full.length, off + len + 20);
      return (s > 0 ? '…' : '') + esc(full.slice(s, off)) + '<em>' + esc(full.slice(off, off + len)) + '</em>' +
        esc(full.slice(off + len, e2)) + (e2 < full.length ? '…' : '');
    }
    function where(m) {
      var sec = m.closest('section.page');
      var t = sec ? (sec.getAttribute('data-title') || '') : '';
      var no = sec ? sec.querySelector('.page-no') : null;
      var h3 = null;
      if (sec) {
        var hs = sec.querySelectorAll('h3');
        for (var i = 0; i < hs.length; i++) {
          if (hs[i].compareDocumentPosition(m) & Node.DOCUMENT_POSITION_FOLLOWING) h3 = hs[i]; else break;
        }
      }
      return (no ? no.textContent + ' ' : '') + t + (h3 ? ' › ' + h3.textContent.replace(/#$/, '').trim() : '');
    }
    function renderPop() {
      if (!qPop) return;
      if (!lastTerm) { hidePop(); return; }
      if (!hits.length) { qPop.innerHTML = '<div class="r-more">找不到「' + esc(lastTerm) + '」</div>'; qPop.hidden = false; return; }
      var html = '', n = Math.min(8, hits.length);
      for (var i = 0; i < n; i++) {
        html += '<a href="javascript:void(0)" role="option" data-i="' + i + '"' + (i === cur ? ' class="sel"' : '') + '>' +
          '<span class="r-sec">' + esc(where(hits[i])) + '</span><span class="r-txt">' + excerpt(hits[i]) + '</span></a>';
      }
      if (hits.length > n) html += '<div class="r-more">另有 ' + (hits.length - n) + ' 筆，按 Enter / ↓ 逐筆檢視</div>';
      qPop.innerHTML = html;
      qPop.hidden = false;
    }
    function hidePop() { if (qPop) qPop.hidden = true; }
    on(qPop, 'mousedown', function (e) { e.preventDefault(); }); // 保持 input 焦點
    on(qPop, 'click', function (e) {
      var a = e.target.closest('a[data-i]');
      if (!a) return;
      e.preventDefault();
      setCur(+a.getAttribute('data-i'), true);
      hidePop();
    });
    on(q, 'input', function () {
      clearTimeout(timer);
      var v = q.value.trim();
      timer = setTimeout(function () { if (v !== lastTerm) runSearch(v); }, 200);
    });
    on(q, 'focus', function () { if (lastTerm) renderPop(); });
    on(q, 'blur', function () { setTimeout(hidePop, 150); });
    on(q, 'keydown', function (e) {
      if (e.key === 'Escape') {
        e.preventDefault();
        q.value = ''; clearTimeout(timer); runSearch(''); q.blur();
        return;
      }
      var v = q.value.trim();
      if (e.key === 'Enter' || e.key === 'ArrowDown' || e.key === 'ArrowUp') {
        e.preventDefault();
        if (v !== lastTerm) { clearTimeout(timer); runSearch(v); if (hits.length) setCur(0, true); return; }
        if (!hits.length) return;
        var back = e.key === 'ArrowUp' || (e.key === 'Enter' && e.shiftKey);
        if (!jumpedThisTerm) setCur(back ? hits.length - 1 : cur, true);
        else setCur(cur + (back ? -1 : 1), true);
      }
    });

    /* ================= 異常代碼 ================= */
    var codeIn = $('code'), codeMsg = $('code-msg'), codePanel = $('code-panel');
    var GROUPS = { S: 'S 裝機', T: 'T 自動調整', P: 'P 生產', H: 'H 機台狀況', C: 'C 設定檔' };   // H / C：2026-12-08 新增
    function codeRows() {
      return Array.prototype.slice.call(content.querySelectorAll('tr.code-row')).map(function (tr) {
        var c = tr.cells;
        var code = (c[0] ? c[0].textContent : '').trim();
        var m = /^([A-Za-z]+\d+)/.exec(code);
        return {
          tr: tr,
          id: tr.id || '',
          code: m ? m[1].toUpperCase() : code,
          title: (c[1] ? c[1].textContent : '').replace(/\s+/g, ' ').trim()
        };
      });
    }
    function normCode(s) {
      s = String(s || '').replace(/\s+/g, '').toUpperCase();
      var m = /^([A-Z]+)-?0*(\d{1,3})$/.exec(s);
      if (!m) return s;
      var n = m[2];
      while (n.length < 2) n = '0' + n;
      return m[1] + n;
    }
    function findCode(raw) {
      var c = normCode(raw);
      var cands = ['code-' + c, 'code-' + raw.trim().toUpperCase()];
      for (var i = 0; i < cands.length; i++) if (document.getElementById(cands[i])) return cands[i];
      var rows = codeRows();
      for (var j = 0; j < rows.length; j++) if (rows[j].code === c && rows[j].id) return rows[j].id;
      return null;
    }
    function prefixHelp() {
      var rows = codeRows(), cnt = {};
      rows.forEach(function (r) { var p = r.code.charAt(0); cnt[p] = (cnt[p] || 0) + 1; });
      var parts = Object.keys(GROUPS).map(function (p) { return GROUPS[p] + (cnt[p] ? '（' + cnt[p] + ' 個）' : ''); });
      Object.keys(cnt).forEach(function (p) { if (!GROUPS[p]) parts.push(p + '（' + cnt[p] + ' 個）'); });
      return parts.join('、');
    }
    function codeMsgShow(html) {
      if (!codeMsg) return;
      codeMsg.innerHTML = html; codeMsg.hidden = false;
      clearTimeout(codeMsgShow.t);
      codeMsgShow.t = setTimeout(function () { codeMsg.hidden = true; }, 6000);
    }
    function lookupCode() {
      var raw = codeIn.value;
      if (!raw.trim()) return;
      var id = findCode(raw);
      if (id) {
        if (codeMsg) codeMsg.hidden = true;
        codeIn.value = normCode(raw);
        jumpToId(id, { flash: true });
      } else {
        codeMsgShow('<strong>沒有這個代碼：' + esc(normCode(raw)) + '</strong><br>可用前綴：' + esc(prefixHelp()) +
          '<br>例：S01、T05、P02（可只打 p2）。<br>點「代碼表」看全部。');
      }
    }
    on(codeIn, 'keydown', function (e) {
      if (e.key === 'Enter') { e.preventDefault(); lookupCode(); }
      else if (e.key === 'Escape') { codeIn.value = ''; if (codeMsg) codeMsg.hidden = true; codeIn.blur(); }
    });
    on(codeIn, 'input', function () { if (codeMsg) codeMsg.hidden = true; });

    function buildPanel() {
      var rows = codeRows(), groups = {}, order = [];
      rows.forEach(function (r) {
        var p = r.code.charAt(0);
        if (!groups[p]) { groups[p] = []; order.push(p); }
        groups[p].push(r);
      });
      order.sort(function (a, b) {
        var k = 'STP';
        var ia = k.indexOf(a), ib = k.indexOf(b);
        return (ia < 0 ? 9 : ia) - (ib < 0 ? 9 : ib);
      });
      var html = '<h4>代碼快查（共 ' + rows.length + ' 個）<button type="button" data-close="1" title="關閉（Esc）">✕</button></h4>';
      if (!rows.length) html += '<p>本手冊沒有代碼表。</p>';
      order.forEach(function (p) {
        html += '<div class="cp-grp">' + esc(GROUPS[p] || p) + '</div><div class="cp-grid">';
        groups[p].forEach(function (r) {
          html += '<button type="button" data-id="' + esc(r.id) + '"><b>' + esc(r.code) + '</b><span>' + esc(r.title) + '</span></button>';
        });
        html += '</div>';
      });
      codePanel.innerHTML = html;
    }
    on($('btn-codes'), 'click', function (e) {
      e.stopPropagation();
      if (!codePanel) return;
      if (!codePanel.hidden) { codePanel.hidden = true; return; }
      buildPanel();
      codePanel.hidden = false;
    });
    on(codePanel, 'click', function (e) {
      if (e.target.closest('[data-close]')) { codePanel.hidden = true; return; }
      var b = e.target.closest('button[data-id]');
      if (b && b.getAttribute('data-id')) { codePanel.hidden = true; jumpToId(b.getAttribute('data-id'), { flash: true }); }
    });
    document.addEventListener('mousedown', function (e) {
      if (codePanel && !codePanel.hidden && !codePanel.contains(e.target) && e.target !== $('btn-codes')) codePanel.hidden = true;
      if (codeMsg && !codeMsg.hidden && !codeMsg.contains(e.target) && e.target !== codeIn) codeMsg.hidden = true;
    });
    function closeAllPops() {
      hidePop();
      if (codePanel) codePanel.hidden = true;
      if (codeMsg) codeMsg.hidden = true;
    }

    /* ================= Lightbox ================= */
    var lb = $('lightbox');
    var lbInner = lb ? lb.querySelector('.lb-inner') : null;
    var lbCap = lb ? lb.querySelector('.lb-cap') : null;
    function openLb(wrap) {
      if (!lb || !lbInner) return;
      var clone = wrap.cloneNode(true);
      Array.prototype.forEach.call(clone.querySelectorAll('[id]'), function (n) { n.removeAttribute('id'); });
      lbInner.innerHTML = '';
      while (clone.firstChild) lbInner.appendChild(clone.firstChild);
      var fig = wrap.closest('figure');
      var cap = fig ? fig.querySelector('figcaption') : null;
      if (lbCap) lbCap.textContent = (cap ? cap.textContent.trim() + '　' : '') + '（Esc 或點背景關閉）';
      lb.hidden = false;
      document.body.classList.add('lb-open');
      var c = lb.querySelector('.lb-close'); if (c) c.focus();
    }
    function closeLb() {
      if (!lb || lb.hidden) return false;
      lb.hidden = true; lbInner.innerHTML = '';
      document.body.classList.remove('lb-open');
      return true;
    }
    content.addEventListener('click', function (e) {
      var w = e.target.closest('figure.shot .shot-wrap');
      if (!w) return;
      var a = e.target.closest('a.co');
      if (a && a.getAttribute('href') && a.getAttribute('href') !== '#') return; // 標註本身有連結：照常跳轉
      e.preventDefault();
      openLb(w);
    });
    on(lb, 'click', function (e) {
      if (e.target === lb || e.target.closest('.lb-close') || e.target === lbCap) closeLb();
    });

    /* 標註 ↔ 圖例 互相高亮 */
    function legendFor(co) {
      var fig = co.closest('figure.shot');
      if (!fig) return null;
      var n = (co.textContent || '').trim();
      var ol = fig.querySelector('ol.legend');
      var sib = fig.nextElementSibling;
      if (!ol && sib && sib.matches('ol.legend')) ol = sib;
      if (!ol) return null;
      var lis = ol.children;
      for (var i = 0; i < lis.length; i++) {
        var dn = lis[i].getAttribute('data-n');
        if ((dn && dn === n) || (!dn && String(i + 1) === n)) return lis[i];
      }
      return null;
    }
    content.addEventListener('mouseover', function (e) {
      var co = e.target.closest && e.target.closest('a.co');
      if (!co) return;
      var li = legendFor(co);
      if (li) li.classList.add('hl');
      co.addEventListener('mouseleave', function out() {
        if (li) li.classList.remove('hl');
        co.removeEventListener('mouseleave', out);
      });
    });

    /* ================= 標題錨點複製 ================= */
    function copyText(t, btn) {
      function done() { btn.classList.add('copied'); setTimeout(function () { btn.classList.remove('copied'); }, 1500); }
      function fallback() {
        var ta = document.createElement('textarea');
        ta.value = t; ta.style.position = 'fixed'; ta.style.opacity = '0';
        document.body.appendChild(ta); ta.select();
        try { document.execCommand('copy'); done(); } catch (e) { window.prompt('複製此連結：', t); }
        document.body.removeChild(ta);
      }
      try {
        if (navigator.clipboard && window.isSecureContext) navigator.clipboard.writeText(t).then(done, fallback);
        else fallback();
      } catch (e) { fallback(); }
    }
    Array.prototype.forEach.call(content.querySelectorAll('.page-head h2, h3[id]'), function (h) {
      var id = h.id || (h.closest('section.page') || {}).id;
      if (!id || h.querySelector('.anchor')) return;
      var b = document.createElement('button');
      b.type = 'button'; b.className = 'anchor'; b.textContent = '#';
      b.title = '複製本段連結';
      b.addEventListener('click', function (e) {
        e.stopPropagation();
        copyText(location.href.split('#')[0] + '#' + id, b);
      });
      h.appendChild(b);
    });

    /* ================= 快捷鍵 ================= */
    document.addEventListener('keydown', function (e) {
      if (e.key === 'Escape') {
        if (closeLb()) { e.preventDefault(); return; }
        if (codePanel && !codePanel.hidden) { codePanel.hidden = true; return; }
        if (document.body.classList.contains('toc-open')) { closeToc(); return; }
      }
      if (lb && !lb.hidden) return;
      if ((e.ctrlKey || e.metaKey) && (e.key === 'k' || e.key === 'K')) {
        e.preventDefault(); if (q) { q.focus(); q.select(); } return;
      }
      if (isTyping(document.activeElement)) return;
      if (e.key === '/' && !e.ctrlKey && !e.altKey && !e.metaKey) {
        e.preventDefault(); if (q) { q.focus(); q.select(); }
      } else if (e.altKey && e.key === 'ArrowLeft') {
        e.preventDefault(); goBack();
      } else if (e.key === 'Home' && !e.altKey && !e.ctrlKey) {
        e.preventDefault(); goTop();
      }
    });

    /* 開啟時帶 #code-xxx：閃一下 */
    if (location.hash) {
      var h0 = decodeURIComponent(location.hash.slice(1));
      var el0 = document.getElementById(h0);
      if (el0) setTimeout(function () { scrollToEl(el0); if (/^code-/.test(h0)) flash(el0); }, 60);
    }
    try {
      if ('scrollRestoration' in history) history.scrollRestoration = 'manual';
      history.replaceState({ mj: 0 }, '', location.href);
    } catch (e) { useHistory = false; }
  });
})();
