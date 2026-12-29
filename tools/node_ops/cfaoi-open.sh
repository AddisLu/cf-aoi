#!/usr/bin/env bash
# CF-AOI 開啟：確保 cfaoi-agent 在跑，再啟動本機主服務（MAIN_UNIT），顯示狀態與監聽埠。四台相同。
# 2026-12-20（Addis：「開啟」和「狀態」合成一個按鈕）：服務都起來後，直接叫出本機狀態畫面（黃色那頁），
#   終端機自動關掉；有服務沒起來就留著終端機給人看錯誤。本機沒有狀態畫面程式（或沒有桌面）時照舊等 Enter。
. "$(dirname "$(readlink -f "$0")")/cfaoi-status.inc.sh"
STATUS_LAUNCHER="${STATUS_LAUNCHER:-$HOME/Addis/cf-aoi/scripts/launchers/Status-Linux.sh}"
echo "==== CF-AOI 開啟（$HOST）===="
for u in cfaoi-agent "$MAIN_UNIT"; do
  if unit_ctl start "$u"; then echo "  ✓ 已啟動 $u"; else echo "  ✗ 啟動 $u 失敗"; fi
done
sleep 3; echo; show_status; echo

all_ok=1
for u in cfaoi-agent "$MAIN_UNIT"; do [ "$(unit_state "$u")" = active ] || all_ok=0; done

if [ "$all_ok" = 1 ] && [ -n "${DISPLAY:-}${WAYLAND_DISPLAY:-}" ] && [ -r "$STATUS_LAUNCHER" ]; then
  echo "  ✓ 服務正常，開啟狀態畫面…"
  setsid bash "$STATUS_LAUNCHER" >/dev/null 2>&1 < /dev/null &
  sleep 2
  exit 0
fi
[ "$all_ok" = 1 ] || echo "  ✗ 有服務沒有起來，請看上面的狀態，或按「CF-AOI 關閉」再「CF-AOI 開啟」一次。"
pause
