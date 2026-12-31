#!/usr/bin/env bash
# 開 CF-AOI 讀圖：背景起 viewer.py（已在跑就不重複開），再開 app 視窗。只讀圖，不碰相機、不影響取像。
cd "$(dirname "$(readlink -f "$0")")" || exit 1
PORT="${CFAOI_VIEWER_PORT:-8320}"
URL="http://127.0.0.1:$PORT/"
up() { curl -s -m 2 "${URL}api/ping" | grep -q cfaoi-viewer; }
if ! up; then
  mkdir -p "$HOME/cfaoi_logs"
  setsid nohup nice python3 viewer.py --port "$PORT" "$@" >>"$HOME/cfaoi_logs/image_viewer.log" 2>&1 &
  for _ in $(seq 1 50); do up && break; sleep 0.1; done
fi
if ! up; then
  zenity --error --title="CF-AOI 讀圖" --text="讀圖程式開不起來。\n紀錄：~/cfaoi_logs/image_viewer.log" 2>/dev/null
  exit 1
fi
[ -n "${CFAOI_VIEWER_NO_BROWSER:-}" ] && exit 0
for b in google-chrome chromium chromium-browser; do
  command -v "$b" >/dev/null && exec "$b" --app="$URL" --user-data-dir="$HOME/.config/cfaoi-viewer-browser" --no-first-run --start-maximized >/dev/null 2>&1
done
exec xdg-open "$URL"
