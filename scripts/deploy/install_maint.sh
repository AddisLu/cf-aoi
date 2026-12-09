#!/usr/bin/env bash
# 備份還原 / 換版（Control「系統設定 → 備份還原」）的一次性安裝 —— 每台 Linux 節點跑一次：
#   sudo bash scripts/deploy/install_maint.sh            （帳號 = 執行 sudo 的人，也就是跑 cfaoi-agent 的帳號）
#   sudo bash scripts/deploy/install_maint.sh <帳號>
# 做的事：
#   1. 安裝 root 小程式 /usr/local/sbin/cfaoi-apply（只讀 / 寫白名單內的 /etc 檔，見該檔說明）
#   2. sudoers /etc/sudoers.d/cfaoi-maint：只放行該帳號免密碼執行 cfaoi-apply（visudo 檢查過才放進去）
#   3. 停用節點本機的自動備份（cfaoi-backup.timer、cfaoi-backup-onchange.path）：
#      2026-12-09 Addis：備份一律從 Control 手動執行，機台都在 run 貨，不排程
# 可重複執行。
set -euo pipefail
[ "$(id -u)" = 0 ] || { echo "要用 sudo 執行"; exit 1; }
U="${1:-${SUDO_USER:-}}"
[ -n "$U" ] && [ "$U" != root ] && getent passwd "$U" >/dev/null || { echo "請指定帳號：sudo $0 <帳號>"; exit 1; }
HERE="$(cd "$(dirname "$0")" && pwd)"
H="$(getent passwd "$U" | cut -d: -f6)"

install -m 755 -o root -g root "$HERE/cfaoi-apply" /usr/local/sbin/cfaoi-apply
echo "✓ /usr/local/sbin/cfaoi-apply"

tmp="$(mktemp)"
echo "$U ALL=(root) NOPASSWD: /usr/local/sbin/cfaoi-apply" > "$tmp"
visudo -cf "$tmp" >/dev/null || { echo "✗ sudoers 語法錯誤，沒有安裝"; rm -f "$tmp"; exit 1; }
install -m 440 -o root -g root "$tmp" /etc/sudoers.d/cfaoi-maint
rm -f "$tmp"
echo "✓ /etc/sudoers.d/cfaoi-maint（$U 免密碼執行 cfaoi-apply）"

for u in cfaoi-backup.timer cfaoi-backup-onchange.path; do
  if systemctl list-unit-files "$u" --no-legend 2>/dev/null | grep -q .; then
    systemctl disable --now "$u" >/dev/null 2>&1 && echo "✓ 已停用 $u（備份改由 Control 手動）"
  fi
done

install -d -m 700 -o "$U" -g "$(id -gn "$U")" "$H/cf-aoi" "$H/cf-aoi/maint"
sudo -u "$U" sudo -n /usr/local/sbin/cfaoi-apply check >/dev/null && echo "✓ 測試：$U 可以免密碼執行 cfaoi-apply"
echo "完成。Control「系統設定 → 備份還原」現在可以備份 / 還原這台的 /etc 設定（含 netplan）。"
