# CF-AOI 讀圖（off-line）

看存下的原圖。**不用開 Control、不碰相機、不影響取像**；只讀，不改也不刪檔。

- 桌面圖示「CF-AOI 讀圖」→ 選哪一趟 → 拉第幾張 → 點一支看整張。
- 一排一個模組，由左而右 1→6，C1 自己一排（和 Control「取像與看圖」相同）。
- 「上下 ip」讀兩台 ip 存的圖；「📂 開資料夾」讀任何放 `*_source.bin` 或同檔名 PNG 的資料夾（PNG 含子資料夾）。
- 「左右翻正」只改顯示，存出的 PNG 和座標都是原圖方向。
- 整張：滾輪縮放、拖曳移動、雙擊回整張；↑ ↓ 換上一張 / 下一張，← → 換相鄰相機（保留放大位置），Esc 回縮圖並停在剛看的那張。縮圖頁的左右鍵換上一張 / 下一張。

## 安裝

```bash
tools/image_viewer/install_desktop.sh <上 ip 位址> <下 ip 位址>
```

需要 Python 3（Pillow）、Chrome、zenity。裝到 `~/cf-aoi/image_viewer/`；主機位址只寫在這台的 `~/.config/cf-aoi/image_viewer.json`，不進 repo。
畫面只開在本機 `127.0.0.1:8320`，視窗關掉 10 分鐘後程式自己結束。

## 免安裝版（Windows / Mac 也能開）

```bash
python3 tools/image_viewer/make_standalone.py <輸出資料夾> --set <輸出資料夾>/<PNG 資料夾> --title "12/31 11:30"
```

產生 `CF-AOI讀圖.html`，用 Edge 或 Chrome 雙擊就能看，不需要 Python。不給 `--set` 就由使用者按「開資料夾」自己選。
直接開檔時瀏覽器不讓網頁讀灰階值；要看灰階請按「開資料夾」選同一個資料夾。

## 測試

```bash
python3 tools/image_viewer/test_viewer.py
```

讀檔規則（檔名、分趟、縮圖）直接用 `tools/node_agent/cfaoi_images.py`，相機名稱用 `shared/camera_layout.json`。
