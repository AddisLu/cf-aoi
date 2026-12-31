#!/usr/bin/env bash
# 裝到這台：~/cf-aoi/image_viewer/ ＋ 桌面圖示「CF-AOI 讀圖」。可重跑；不需 sudo，不動任何服務。
# 用法：install_desktop.sh [上 ip 位址] [下 ip 位址]     （不給 = 保留原本的設定；都沒有就只能開資料夾）
set -euo pipefail
SRC="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
pick() { for f in "$@"; do [ -f "$f" ] && { echo "$f"; return; }; done; echo "找不到 $1" >&2; return 1; }
DEST="$HOME/cf-aoi/image_viewer"; CONF="$HOME/.config/cf-aoi/image_viewer.json"
mkdir -p "$DEST" "$(dirname "$CONF")"
cp "$SRC"/{viewer.py,index.html,run.sh} "$DEST/"
cp "$(pick "$SRC/cfaoi_images.py" "$SRC/../node_agent/cfaoi_images.py")" "$DEST/cfaoi_images.py"
cp "$(pick "$SRC/camera_layout.json" "$SRC/../../shared/camera_layout.json")" "$DEST/camera_layout.json"
cp "$(pick "$SRC/icon.png" "$SRC/../../assets/brand/png/icon-data-256.png")" "$DEST/icon.png"
chmod +x "$DEST/run.sh"
if [ $# -ge 1 ]; then
  python3 - "$CONF" "$@" <<'P'
import json, sys
labels = ["上 ip", "下 ip"]
json.dump({"ips": [{"label": l, "host": h, "port": 8300} for l, h in zip(labels, sys.argv[2:])]}, open(sys.argv[1], "w"), ensure_ascii=False, indent=1)
P
fi
DESK="$HOME/桌面"; [ -d "$DESK" ] || DESK="$HOME/Desktop"
F="$DESK/CF-AOI讀圖.desktop"
cat > "$F" <<D
[Desktop Entry]
Type=Application
Name=CF-AOI 讀圖
Comment=看存下的原圖（不用開 Control、不碰相機）
Exec=bash $DEST/run.sh
Icon=$DEST/icon.png
Terminal=false
Categories=Science;
D
chmod +x "$F"
DBUS_SESSION_BUS_ADDRESS="${DBUS_SESSION_BUS_ADDRESS:-unix:path=/run/user/$(id -u)/bus}" gio set "$F" metadata::trusted true 2>/dev/null \
  || echo "  ⚠ 桌面右鍵圖示選「允許啟動」"
echo "✓ 已安裝：$F"
