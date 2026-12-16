# 多模組一鍵取像（cam_trigger）

接手前先讀 `交接文件.md`（同資料夾）：使用者偏好、硬體 / 網路現況、程式架構、打包發佈流程、已驗證 / 未驗證、待辦。

速記：
- 一律用繁體中文回覆。
- 用 `.venv/bin/python`（系統 python 沒有 cv2 / pypylon）。
- 2026-12-16 起在 cf-aoi repo 的 `tools/cam_trigger/`（`~/Addis/cam_trigger` 是連到這裡的捷徑）；改完照 cf-aoi 規則 commit / push。
- iPORT 用的 GVCP / GenICam / L800 序列埠模組直接用 `../cam_align/` 那份（不要再複製一份）。
- `.venv/`、`build_dist/`、`build_work/`、`build_backup/` 不進 git。
- 刪檔用 `gio trash`。
- 改完：`./build_app.sh --install`（裝到 `~/桌面/工具與設定/程式與交接/多模組一鍵取像`，桌面捷徑「相機工具」），然後重開桌面版（先告知使用者會關掉程式）。
- 發佈：`./build_release.sh` → `~/桌面/工具與設定/程式與交接/多模組一鍵取像_安裝檔_<日期>/`。
- 動相機、系統網路設定、刪檔前先問。
- 測試腳本在 `dev_tools/`（看 README.md）。
