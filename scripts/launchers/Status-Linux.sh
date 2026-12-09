#!/usr/bin/env bash
# CF-AOI 本機狀態畫面（Grab / IP 共用；桌面圖示「CF-AOI 狀態」與登入自動啟動都呼叫本檔）。
#   - 背景啟動 tools/status_board/cfaoi_status.py（已在跑就不重複開；關瀏覽器視窗不會停它）
#   - 開一個瀏覽器視窗顯示 http://127.0.0.1:8310（有 Chrome/Chromium 用 app 視窗，沒有就用預設瀏覽器）
#   - 只顯示、不操作；不會動到 Grab / IP 本身
# 環境變數：CFAOI_STATUS_PORT（預設 8310）、CFAOI_STATUS_ROLE（auto / grab / ip）、CFAOI_STATUS_NO_BROWSER=1（只起服務）
cd "$(dirname "$0")/../.." || exit 1
PORT="${CFAOI_STATUS_PORT:-8310}"
ROLE="${CFAOI_STATUS_ROLE:-auto}"
LOG_DIR="$HOME/cfaoi_logs"; mkdir -p "$LOG_DIR"

if ! (exec 3<>"/dev/tcp/127.0.0.1/$PORT") 2>/dev/null; then
  setsid nohup python3 tools/status_board/cfaoi_status.py --role "$ROLE" --port "$PORT" \
      >>"$LOG_DIR/status_board.log" 2>&1 &
  for _ in $(seq 1 30); do (exec 3<>"/dev/tcp/127.0.0.1/$PORT") 2>/dev/null && break; sleep 0.2; done
fi
[ -n "$CFAOI_STATUS_NO_BROWSER" ] && exit 0

URL="http://127.0.0.1:$PORT/"
# 一律「最大化的 app 視窗」：佔滿螢幕、沒有網址列，右上角有跟 Windows 一樣的 縮小 / 還原 / 關閉 鈕
# （Addis 12-09：人員不用按 F11 就能縮小）。縮小後點左側工作列圖示叫回；關掉了按桌面「CF-AOI 狀態」再開。
# CFAOI_STATUS_KIOSK=1（登入自動啟動）沿用同一種視窗。
WIN="--start-maximized"
# 確保標題列有「縮小」鈕（Ubuntu 預設就有；有人改過就補回來）
command -v gsettings >/dev/null 2>&1 && case "$(gsettings get org.gnome.desktop.wm.preferences button-layout 2>/dev/null)" in
  *minimize*) ;; *) gsettings set org.gnome.desktop.wm.preferences button-layout 'appmenu:minimize,maximize,close' 2>/dev/null ;;
esac
for b in google-chrome chromium chromium-browser; do
  if command -v "$b" >/dev/null 2>&1; then
    # 獨立設定檔：不跟使用者平常的瀏覽器混在一起，也不會跳「還原分頁」
    exec "$b" --app="$URL" --user-data-dir="$HOME/.config/cfaoi-status-browser" \
         --no-first-run --no-default-browser-check "$WIN" >/dev/null 2>&1
  fi
done
exec xdg-open "$URL"
