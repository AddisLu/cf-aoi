#!/usr/bin/env bash
# 打包「多模組一鍵取像」成獨立資料夾（不需要 venv / 系統 pylon），並安裝到桌面。
# 用法：./build_app.sh            → 打包到 build_dist/SixCamTrigger
#       ./build_app.sh --install  → 打包後安裝到「桌面/工具與設定/程式與交接/多模組一鍵取像」，捷徑放「工具與設定」
set -euo pipefail
cd "$(dirname "$(readlink -f "$0")")"
.venv/bin/python -m PyInstaller --noconfirm --clean --windowed --name SixCamTrigger \
  --distpath build_dist --workpath build_work --specpath build_work \
  --exclude-module tkinter --exclude-module PySide6.QtWebEngineCore \
  --exclude-module PySide6.QtWebEngineWidgets --exclude-module PySide6.Qt3DCore \
  --add-data "$(pwd)/docs:docs" \
  --paths "$(pwd)/../cam_align" \
  six_cam_trigger.py
# pylon 會在 libpylonbase 所在的資料夾找傳輸層（libpylon_TL_*.so）。PyInstaller 把 libpylonbase 以連結放在
# _internal/ 最外層，所以傳輸層也要在外層放連結，否則列舉不到任何相機（「globbing failed」）。
INT=build_dist/SixCamTrigger/_internal
for f in "$INT"/pypylon/libpylon_TL_*.so "$INT"/pypylon/libpylon_GSG_RDMA.so; do
  [ -e "$f" ] && ln -sf "pypylon/$(basename "$f")" "$INT/$(basename "$f")"
done
echo "打包完成：$(pwd)/build_dist/SixCamTrigger"
if [ "${1:-}" = "--install" ]; then
  DESK="$(xdg-user-dir DESKTOP 2>/dev/null || echo "$HOME/Desktop")"
  # 2026-12-16 起：程式放「工具與設定/程式與交接」，捷徑放「工具與設定」（桌面已整理，不放回最外層）
  TOOLS="$DESK/工具與設定"
  APP="$TOOLS/程式與交接/多模組一鍵取像"
  mkdir -p "$TOOLS/程式與交接"
  # 舊名稱「六相機一鍵取像」的桌面圖示移除
  rm -f "$DESK/六相機一鍵取像.desktop"
  rm -rf "$APP.new" && cp -a build_dist/SixCamTrigger "$APP.new"
  # 程式旁可替換的資料夾：說明圖片（以專案 docs/ 為準）；CCD IP 紀錄保留舊的
  mkdir -p "$APP.new/說明圖片" && cp -a docs/*.png "$APP.new/說明圖片/"
  [ -d "$APP/CCD_IP設定紀錄" ] && cp -a "$APP/CCD_IP設定紀錄" "$APP.new/" || true
  rm -rf "$APP" && mv "$APP.new" "$APP"
  LNK="$TOOLS/相機工具（多模組一鍵取像）.desktop"
  rm -f "$TOOLS/多模組一鍵取像.desktop"
  cat > "$LNK" <<DESKTOP
[Desktop Entry]
Type=Application
Name=相機工具（多模組一鍵取像）
Comment=多模組相機（Basler + iPORT）一鍵取像、對焦、尺規分析、相機設定
Exec="$APP/SixCamTrigger"
Path=$APP
Icon=$(readlink -f ../../assets/brand/png/icon-grab-256.png)
Terminal=false
Categories=Graphics;
DESKTOP
  chmod +x "$LNK"
  gio set "$LNK" metadata::trusted true 2>/dev/null || true
  # 「相機工具」預設就是這支（2026-12-16）：應用程式選單一份、桌面一份
  cp "$LNK" "$HOME/.local/share/applications/six-cam-trigger.desktop"
  cp "$LNK" "$DESK/相機工具.desktop" && gio set "$DESK/相機工具.desktop" metadata::trusted true 2>/dev/null || true
  echo "已安裝：$APP，捷徑：$LNK、$DESK/相機工具.desktop"
fi
