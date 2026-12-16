#!/usr/bin/env bash
# CF-AOI 開啟：確保 cfaoi-agent 在跑，再啟動本機主服務（MAIN_UNIT），顯示狀態與監聽埠。四台相同。
. "$(dirname "$(readlink -f "$0")")/cfaoi-status.inc.sh"
echo "==== CF-AOI 開啟（$HOST）===="
for u in cfaoi-agent "$MAIN_UNIT"; do
  if unit_ctl start "$u"; then echo "  ✓ 已啟動 $u"; else echo "  ✗ 啟動 $u 失敗"; fi
done
sleep 3; echo; show_status; echo; pause
