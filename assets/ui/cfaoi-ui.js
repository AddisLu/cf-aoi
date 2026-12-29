// CF-AOI 介面共用小工具：日班／夜班切換（記在這台電腦的瀏覽器裡）。
// 頁面放 <button data-theme-toggle> 就會自動接上；沒有存過就用日班（淺色）。
(function () {
  const KEY = "cfaoi-theme";
  const root = document.documentElement;
  const apply = t => {
    root.dataset.theme = t;
    document.querySelectorAll("[data-theme-toggle]").forEach(b => {
      b.title = t === "night" ? "切到日班（淺色）" : "切到夜班（深色）";
      b.innerHTML = `<svg class="i"><use href="/ui/icons.svg#i-${t === "night" ? "sun" : "moon"}"/></svg>${t === "night" ? "日班" : "夜班"}`;
    });
  };
  let saved = "day";
  try { saved = localStorage.getItem(KEY) || "day"; } catch (e) { /* 無痕或停用儲存 */ }
  root.dataset.theme = saved;
  window.cfaoiTheme = t => { try { localStorage.setItem(KEY, t); } catch (e) {} apply(t); };
  document.addEventListener("DOMContentLoaded", () => {
    apply(root.dataset.theme);
    document.querySelectorAll("[data-theme-toggle]").forEach(b =>
      b.addEventListener("click", () => window.cfaoiTheme(root.dataset.theme === "night" ? "day" : "night")));
  });
})();
