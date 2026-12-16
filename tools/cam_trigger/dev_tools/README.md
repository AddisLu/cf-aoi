# dev_tools：開發測試用腳本（不會打包進程式）

都用專案的 Python 執行：`/home/user/Addis/cam_trigger/.venv/bin/python <腳本> …`（系統 python 沒有 cv2 / pypylon / PySide6）。
模擬相機：環境變數 `CAM_DEVICE_CLASS=BaslerCamEmu PYLON_CAMEMU=<支數>`（不會碰到實機；實機被程式佔用時也能測）。
**注意**：模擬取像會存檔到程式「存檔位置」（預設 ~/cam_captures），測完要清掉（模擬影像檔名是 0815-xxxx）。

| 腳本 | 用途 | 用法 |
|---|---|---|
| `emu37.py` | 37 支模擬相機全流程：取像頁（只存 M4）、全線分析、M4 單模組分析、對焦頁、設定頁，截圖＋計時 | `emu37.py <輸出資料夾> <假37支資料夾>`；假資料夾用實拍 M4 影像做符號連結：M1~M6_1~6 → M4_1~6.png、C1 → M4_4.png，再複製 capture.json |
| `ui_shots.py` | 6 支模擬相機，截各分頁＋分析某個實拍資料夾＋輸出 PDF | `ui_shots.py <輸出資料夾> <取像資料夾>`（會覆寫該資料夾的 analysis.json，先備份） |
| `help_shot.py` | 截「說明」分頁 | `help_shot.py <輸出資料夾>` |
| `pptx_render.py` | 沒有 LibreOffice 時用 Qt 重繪 PPT 投影片（只支援 rect/roundRect/line/arc/ellipse/pic/群組/文字） | `QT_QPA_PLATFORM=offscreen … pptx_render.py deck.pptx <輸出前綴> <每吋像素>` |
| `ruler_focus.py`、`rf_test.py` | 尺刻線對焦分數的原型與測試 | 參考用 |
| `seam_v2.py`、`seam_dbg5.py` | 接縫比對（Y 比例補償）原型與除錯 | 參考用 |
| `emu_setup.py`、`real_setup.py` | 相機設定分頁（參數 / IP）的模擬與實機測試 | 參考用；real_setup 會動實機 |
