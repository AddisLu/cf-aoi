#!/usr/bin/env bash
# CF-AOI 關閉：只停本機主服務。不停 cfaoi-agent（Control 要靠它遠端再開啟）。四台相同。
. "$(dirname "$(readlink -f "$0")")/cfaoi-status.inc.sh"
echo "==== CF-AOI 關閉（$HOST）===="
if unit_ctl stop "$MAIN_UNIT"; then echo "  ✓ 已停止 $MAIN_UNIT"; else echo "  ✗ 停止 $MAIN_UNIT 失敗"; fi
echo; show_status; echo "（cfaoi-agent 保持運作，Control 可遠端再開啟）"; echo; pause
