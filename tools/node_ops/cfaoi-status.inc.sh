# cfaoi-status.inc.sh — 共用函式（被其他 cfaoi-*.sh source，四台相同）。機台差異只在 ~/cf-aoi/node.env。
CFAOI_HOME="${CFAOI_HOME:-$HOME/cf-aoi}"
NODE_ENV="$CFAOI_HOME/node.env"
if [ ! -r "$NODE_ENV" ]; then echo "找不到 $NODE_ENV（請依範例建立）"; read -rp "按 Enter 關閉…" _; exit 1; fi
# shellcheck disable=SC1090
. "$NODE_ENV"
: "${ROLE:?node.env 缺 ROLE}" "${MAIN_UNIT:?node.env 缺 MAIN_UNIT}"
UNIT_SCOPE="${UNIT_SCOPE:-system}"; KEEP="${KEEP:-14}"
HOST="$(hostname)"
BACKUP_ROOT="$CFAOI_HOME/backup"

# 免密碼啟停：system 服務靠 polkit 50-cfaoi.rules；--no-ask-password 沒權限時直接失敗、不卡密碼
# UNIT_SCOPE=user 的機台（例 spark-03）：主服務和 cfaoi-agent 都可能是 user unit → 逐一判斷該 unit 是否存在於 --user。
# UNIT_SCOPE=system 時一律走系統層（行為與 v1 相同）。
is_user_unit() { [ "$UNIT_SCOPE" = user ] && systemctl --user cat "$1" >/dev/null 2>&1; }
unit_ctl() {  # unit_ctl <動作> <unit>
  if is_user_unit "$2"; then systemctl --user "$1" "$2"
  else systemctl --no-ask-password "$1" "$2"; fi
}
unit_state() {
  if is_user_unit "$1"; then systemctl --user is-active "$1"
  else systemctl is-active "$1"; fi
}
show_status() {
  echo "---- 服務狀態（$HOST，角色 $ROLE）----"
  for u in "$MAIN_UNIT" cfaoi-agent; do printf '  %-24s %s\n' "$u" "$(unit_state "$u")"; done
  echo "---- 監聽埠 ----"
  for p in ${PORTS:-}; do
    a="$(ss -ltnH "sport = :$p" 2>/dev/null | awk '{print $4}' | paste -sd' ')"
    if [ -n "$a" ]; then echo "  $p  LISTEN  $a"; else echo "  $p  （未監聽）"; fi
  done
}
pause() { [ -t 0 ] && read -rp "按 Enter 關閉視窗…" _; return 0; }
