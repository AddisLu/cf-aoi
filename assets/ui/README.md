# CF-AOI 共用介面設計檔（v1，2026-12-20）

Addis 2026-12-20 確認方向：**淺色灰階為底、顏色只給狀態**；夜班可切深色。

| 檔案 | 內容 |
|---|---|
| `cfaoi-ui.css` | 色票、字級、狀態記號（● ◆ ■ ○）、按鈕、卡片、摺疊、通知 |
| `cfaoi-ui.js` | 日班／夜班切換（`<button data-theme-toggle>`） |
| `icons.svg` | 55 個線條圖示（24 格、2px），`<svg class="i"><use href="/ui/icons.svg#i-camera"/></svg>` |
| `fonts/` | Barlow Semi Condensed（數字、代碼；SIL OFL 1.1，見 OFL.txt）。中文用系統的 Noto Sans CJK TC／微軟正黑體 |

## 原則
1. 正常是安靜的灰，有顏色＝有事。綠色只給「運轉中／正常」。
2. 狀態永遠是形狀＋顏色＋字三重編碼（黃光區、色弱也分得出）。
3. 一個畫面一個主按鈕（`.btn.primary`），明細收摺疊（`details.fold`）。
4. 用機台的實體語言：相機排一格一台、資料流 上位機 → Control → Grab → IP；接口寫「哪台背面哪個孔」。
5. 數字用 `.num`（窄體、等寬數字）。

## 網頁工具怎麼接
伺服器把本資料夾掛在 `/ui/`（只給這幾個檔名，不列目錄），頁面：
```html
<link rel="stylesheet" href="/ui/cfaoi-ui.css">
<script src="/ui/cfaoi-ui.js"></script>
```
目前接上的：`tools/status_board`。Avalonia（Control）與 PySide6（cam_trigger）用同一組色票，各自轉成自己的格式。
