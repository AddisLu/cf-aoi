#!/usr/bin/env bash
# 在桌面與應用程式選單放「硬體裝置管理」圖示（冪等，不需 sudo）。
set -euo pipefail
DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
DESK="$HOME/桌面"; [ -d "$DESK" ] || DESK="$HOME/Desktop"
[ -d "$DESK" ] || { echo "找不到桌面資料夾（~/桌面 或 ~/Desktop）"; exit 1; }
chmod +x "$DIR/hw-manager.sh" "$DIR/hw_manager.py"
APPS="$HOME/.local/share/applications"; mkdir -p "$APPS"
ICON="$(cd "$DIR/../.." && pwd)/assets/brand/png/icon-hw-256.png"; [ -f "$ICON" ] || ICON=utilities-system-monitor   # CF-AOI 圖示
for d in "$DESK" "$APPS"; do
  cat > "$d/hw-manager.desktop" <<EOT
[Desktop Entry]
Type=Application
Name=硬體裝置管理
Comment=整機硬體總覽、網卡設定（IP / MTU / 啟停）、儲存與周邊、服務狀態
Exec=bash $DIR/hw-manager.sh
Icon=$ICON
Terminal=false
Categories=System;
EOT
  chmod +x "$d/hw-manager.desktop"
  # GNOME：除了可執行還要 trusted，否則桌面圖示打紅叉、雙擊不啟動
  command -v gio >/dev/null && DBUS_SESSION_BUS_ADDRESS="${DBUS_SESSION_BUS_ADDRESS:-unix:path=/run/user/$(id -u)/bus}" \
    gio set "$d/hw-manager.desktop" metadata::trusted true 2>/dev/null || true
  echo "  ✓ $d/hw-manager.desktop"
done
echo "桌面按 F5 重整即可看到圖示。"
