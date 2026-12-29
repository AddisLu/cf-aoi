#!/usr/bin/env bash
# CF-AOI 本機狀態畫面（Grab / IP 共用；桌面圖示「CF-AOI 狀態」與登入自動啟動都呼叫本檔）。
#   - 背景啟動 tools/status_board/cfaoi_status.py（已在跑就不重複開；關瀏覽器視窗不會停它）
#   - 開一個瀏覽器視窗顯示 http://127.0.0.1:8310（有 Chrome/Chromium 用 app 視窗，沒有就用預設瀏覽器）
#   - 只顯示、不操作；不會動到 Grab / IP 本身
#   - 2026-12-20（Addis：「打 ✕ 就是把軟體全數關閉」）：人員按 ✕ 關掉看板視窗時，跳出確認視窗
#     問要不要連本機服務一起關（cfaoi-gui.sh board-close）。程式自己關視窗（換版重開）、Chrome 當掉、登出 → 不問。
#   - Status-Linux.sh --quit：安靜關掉看板視窗（不跳確認），給換版 / 重開用
# 環境變數：CFAOI_STATUS_PORT（預設 8310）、CFAOI_STATUS_ROLE（auto / grab / ip）、CFAOI_STATUS_NO_BROWSER=1（只起服務）
cd "$(dirname "$0")/../.." || exit 1
PORT="${CFAOI_STATUS_PORT:-8310}"
ROLE="${CFAOI_STATUS_ROLE:-auto}"
LOG_DIR="$HOME/cfaoi_logs"; mkdir -p "$LOG_DIR"
PROFILE="$HOME/.config/cfaoi-status-browser"
QUIET="$HOME/.cache/cfaoi-board-quiet"     # 存在且 2 分鐘內 → 這次視窗關閉是程式關的，不問人員
board_pids() { pgrep -u "$USER" -x chrome 2>/dev/null | while read -r p; do grep -q "user-data-dir=$PROFILE" "/proc/$p/cmdline" 2>/dev/null && echo "$p"; done; }
if [ "${1:-}" = "--quit" ]; then
  mkdir -p "$(dirname "$QUIET")"; touch "$QUIET"
  P=$(board_pids); [ -n "$P" ] && kill $P 2>/dev/null
  for _ in $(seq 1 50); do [ -z "$(board_pids)" ] && break; sleep 0.2; done
  exit 0
fi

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
# 從遠端（ssh / 開機自動啟動）開的視窗，GNOME 有時不理會「最大化」→ 再明確給一次螢幕大小（主螢幕解析度）
GEOM=""
if command -v xrandr >/dev/null 2>&1; then
  GEOM=$(xrandr 2>/dev/null | sed -n 's/.* connected primary \([0-9]*\)x\([0-9]*\)+\([0-9]*\)+\([0-9]*\).*/--window-size=\1,\2 --window-position=\3,\4/p' | head -1)
  [ -n "$GEOM" ] || GEOM=$(xrandr 2>/dev/null | sed -n 's/.* connected \([0-9]*\)x\([0-9]*\)+\([0-9]*\)+\([0-9]*\).*/--window-size=\1,\2 --window-position=\3,\4/p' | head -1)
fi
# 確保標題列有「縮小」鈕（Ubuntu 預設就有；有人改過就補回來）
command -v gsettings >/dev/null 2>&1 && case "$(gsettings get org.gnome.desktop.wm.preferences button-layout 2>/dev/null)" in
  *minimize*) ;; *) gsettings set org.gnome.desktop.wm.preferences button-layout 'appmenu:minimize,maximize,close' 2>/dev/null ;;
esac
# Chrome 會記住 app 視窗上次的位置（含「沒最大化」），之後 --start-maximized 就沒效（2026-12-20 實測 UpGrab 開成半個螢幕）
# → 這個設定檔的 Chrome 沒在跑時，先把記住的 app 視窗位置清掉，每次都是最大化。
if ! pgrep -u "$USER" -f "user-data-dir=$PROFILE" >/dev/null 2>&1 && [ -f "$PROFILE/Default/Preferences" ]; then
  python3 - "$PROFILE/Default/Preferences" <<'PY' 2>/dev/null
import json, sys
p = sys.argv[1]
try:
    d = json.load(open(p, encoding="utf-8"))
except Exception:
    sys.exit()
if d.get("browser", {}).pop("app_window_placement", None) is not None:
    json.dump(d, open(p, "w", encoding="utf-8"))
PY
fi
GUI="$HOME/cf-aoi/bin/cfaoi-gui.sh"
for b in google-chrome chromium chromium-browser; do
  if command -v "$b" >/dev/null 2>&1; then
    # 獨立設定檔：不跟使用者平常的瀏覽器混在一起，也不會跳「還原分頁」；中文畫面不要跳「翻譯」提示
    ARGS=(--app="$URL" --user-data-dir="$PROFILE" --no-first-run --no-default-browser-check --disable-features=Translate "$WIN" $GEOM)
    # 看板已經開著（Chrome 只是把視窗叫到前面就結束）或沒有人員視窗工具 → 跟以前一樣，不監看
    if [ -n "$(board_pids)" ] || [ ! -r "$GUI" ] || ! command -v zenity >/dev/null 2>&1; then
      exec "$b" "${ARGS[@]}" >/dev/null 2>&1
    fi
    rm -f "$QUIET"
    T0=$(date +%s)
    "$b" "${ARGS[@]}" >/dev/null 2>&1
    RC=$?
    # 只有「人員自己按 ✕」才問：Chrome 正常結束、開了 5 秒以上、不是程式關的、桌面還在
    if [ -e "$QUIET" ] && [ $(( $(date +%s) - $(stat -c %Y "$QUIET") )) -lt 120 ]; then rm -f "$QUIET"; exit 0; fi
    [ "$RC" = 0 ] || exit 0
    [ $(( $(date +%s) - T0 )) -ge 5 ] || exit 0
    [ -n "${DISPLAY:-}${WAYLAND_DISPLAY:-}" ] || exit 0
    exec bash "$GUI" board-close
  fi
done
exec xdg-open "$URL"
