#!/usr/bin/env bash
# 啟動硬體裝置管理：本機服務沒在跑就先啟動，然後用瀏覽器開頁面。
set -u
DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PORT="${HWM_PORT:-8766}"
URL="http://127.0.0.1:$PORT/"
LOG="${XDG_CACHE_HOME:-$HOME/.cache}/hw_manager.log"
mkdir -p "$(dirname "$LOG")"

alive() { curl -fs -m 2 "${URL}api/ping" 2>/dev/null | grep -q '"hw_manager"'; }

if ! alive; then
  setsid nohup python3 "$DIR/hw_manager.py" --port "$PORT" --no-browser >>"$LOG" 2>&1 &
  for _ in $(seq 1 30); do alive && break; sleep 0.2; done
  alive || { echo "HW Manager 啟動失敗，見 $LOG" >&2; command -v notify-send >/dev/null && notify-send "硬體裝置管理" "啟動失敗，見 $LOG"; exit 1; }
fi
exec xdg-open "$URL"
