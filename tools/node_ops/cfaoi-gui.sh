#!/usr/bin/env bash
# cfaoi-gui.sh <open|close|backup|board-close> — 桌面圖示用的「人員視窗」版（2026-12-20 操作介面改版）。四台相同。
#   board-close：人員按 ✕ 關掉狀態看板後由 Status-Linux.sh 叫起來，問要不要連服務一起關（Addis 12-20）。
#   不再跳出終端機文字：做事時顯示一個轉圈小視窗，做完只講結果（✓ 好了 / ✗ 哪裡不對），明細收在「看明細」。
#   真正做事的還是 cfaoi-open.sh / cfaoi-close.sh / cfaoi-backup.sh（Control 經節點代理呼叫的也是它們，行為不變）。
#   「還原」要輸入 sudo 密碼、要看差異，維持終端機（cfaoi-restore.sh）。
#   沒有 zenity 或沒有桌面 → 直接跑原本的腳本（終端機版）。
set -uo pipefail
BIN="$(dirname "$(readlink -f "$0")")"
ACT="${1:-}"
case "$ACT" in
  open)   SCRIPT=cfaoi-open.sh;   TITLE="CF-AOI 開啟"; DOING="正在開啟 CF-AOI 服務…" ;;
  close)  SCRIPT=cfaoi-close.sh;  TITLE="CF-AOI 關閉"; DOING="正在關閉 CF-AOI 服務…" ;;
  backup) SCRIPT=cfaoi-backup.sh; TITLE="CF-AOI 備份"; DOING="正在備份本機設定…（約 10–30 秒）" ;;
  board-close) SCRIPT=cfaoi-close.sh; TITLE="CF-AOI 關閉"; DOING="正在關閉 CF-AOI 服務…" ;;
  *) echo "用法：$0 open|close|backup|board-close"; exit 2 ;;
esac
if ! command -v zenity >/dev/null 2>&1 || [ -z "${DISPLAY:-}${WAYLAND_DISPLAY:-}" ]; then
  [ "$ACT" = board-close ] && exit 0      # 沒有桌面就沒人可問 → 不關
  exec bash "$BIN/$SCRIPT"
fi
HOST="$(hostname)"
# 中文按鈕字要 UTF-8 語系；從 ssh／排程叫起來時 LANG 可能是空的 → zenity 會直接報「選項不存在」
case "${LC_ALL:-${LANG:-}}" in *UTF-8*|*utf8*) ;; *) export LANG=C.UTF-8; unset LC_ALL ;; esac
Z=(zenity --title="$TITLE（$HOST）" --width=460)

# 關閉會讓本機停止取像／停止影像處理 → 先問一次
if [ "$ACT" = close ]; then
  "${Z[@]}" --question --icon=dialog-warning \
    --text="<big><b>要關閉本機 CF-AOI 服務嗎？</b></big>\n\n關閉後這台不會再取像／處理影像。\n要恢復時按桌面「CF-AOI 開啟」。" \
    --ok-label="關閉服務" --cancel-label="不要關" || exit 0
fi
# 從狀態看板按 ✕ 來的：畫面已經關了，問服務要不要一起關
if [ "$ACT" = board-close ]; then
  "${Z[@]}" --question --icon=dialog-warning \
    --text="<big><b>要把 CF-AOI 全部關閉嗎？</b></big>\n\n<b>關閉服務</b>：這台停止取像／處理影像。\n要恢復時按桌面「CF-AOI 開啟」。\n\n<b>只關畫面</b>：服務繼續跑，按桌面「CF-AOI 開啟」可再叫出畫面。" \
    --ok-label="關閉服務" --cancel-label="只關畫面" || exit 0
  ACT=close
fi

LOG="$(mktemp --tmpdir cfaoi-gui.XXXXXX.log)"; trap 'rm -f "$LOG"' EXIT
( bash "$BIN/$SCRIPT" </dev/null >"$LOG" 2>&1; echo $? >"$LOG.rc" ) &
WORKER=$!
( while kill -0 "$WORKER" 2>/dev/null; do echo "# $DOING"; sleep 1; done; echo 100 ) \
  | "${Z[@]}" --progress --pulsate --auto-close --no-cancel --text="$DOING" 2>/dev/null
wait "$WORKER" 2>/dev/null
RC="$(cat "$LOG.rc" 2>/dev/null || echo 1)"; rm -f "$LOG.rc"
BAD="$(grep -E '✗|失敗' "$LOG" | sed 's/^ *//' | head -5)"
WARN="$(grep -E '⚠' "$LOG" | sed 's/^ *//; s/^⚠ *//' | head -3)"
ESC() { sed 's/&/\&amp;/g; s/</\&lt;/g; s/>/\&gt;/g'; }

# 開啟成功：cfaoi-open.sh 已經叫出狀態畫面，不用再多一個視窗
[ "$ACT" = open ] && [ "$RC" = 0 ] && [ -z "$BAD" ] && exit 0

if [ "$RC" = 0 ] && [ -z "$BAD" ]; then
  case "$ACT" in
    close)  MSG="<big><b>✓ 已關閉</b></big>\n\n本機服務已停止。\n節點代理保持運作，Control 可以遠端再開啟。" ;;
    backup) SUM="$(grep -E '檔案數：' "$LOG" | sed 's/^ *//' | ESC)"
            MSG="<big><b>✓ 備份完成</b></big>\n\n$SUM"
            grep -q '已推到夥伴' "$LOG" && MSG+="\n也已存一份到備份夥伴。" ;;
  esac
  [ -n "$WARN" ] && MSG+="\n\n<b>◆ 注意</b>\n$(echo "$WARN" | ESC)"
  ICON=dialog-information
else
  MSG="<big><b>✗ ${TITLE#CF-AOI }沒有完成</b></big>\n\n$(echo "${BAD:-程式回傳錯誤碼 $RC}" | ESC)"
  case "$ACT" in
    open)   MSG+="\n\n請按「CF-AOI 關閉」再按「CF-AOI 開啟」一次；還是不行請找工程師（附上明細）。" ;;
    close)  MSG+="\n\n請再按一次；還是不行請找工程師（附上明細）。" ;;
    backup) MSG+="\n\n本機快照通常已存好；只是沒推到備份夥伴時，可以晚點再按一次。" ;;
  esac
  ICON=dialog-error
fi
ANS="$("${Z[@]}" --info --icon="$ICON" --text="$MSG" --ok-label="好" --extra-button="看明細" 2>/dev/null)"
if [ "$ANS" = "看明細" ]; then
  zenity --text-info --title="$TITLE 明細（$HOST）" --width=760 --height=520 --font="DejaVu Sans Mono 11" --filename="$LOG" --ok-label="關閉" 2>/dev/null
fi
exit 0
