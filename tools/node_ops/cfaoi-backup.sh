#!/usr/bin/env bash
# cfaoi-backup.sh — 備份本機 CF-AOI 設定，保留最近 KEEP 份，再用區網 SSH 推一份到備份夥伴。四台相同。
#   cfaoi-backup.sh                 取一份快照並推到夥伴（桌面「CF-AOI 備份」）
#   cfaoi-backup.sh --no-push       只存本機
#   cfaoi-backup.sh --tag <名稱>    快照資料夾名稱加後綴（例 pre-restore）
#   cfaoi-backup.sh --delay <秒>    先等幾秒再做（設定變更觸發時合併連續修改）
#   sudo cfaoi-backup.sh --install  安裝：設定變更觸發、sudoers（唯讀收 root 檔）。不裝定時排程：
#                                   機台都在 run 貨，定期備份改由 Control 經節點代理（8300）集中觸發（Addis 2026-12-09）
# 快照：~/cf-aoi/backup/<hostname>/<YYYYmmdd_HHMMSS>/{files/<絕對路徑>, info/, MANIFEST.txt}
set -uo pipefail
SELF="$(readlink -f "$0")"; BIN="$(dirname "$SELF")"

# ---------- 安裝（root 執行一次）----------
if [ "${1:-}" = "--install" ]; then
  [ "$(id -u)" = 0 ] || { echo "請用 sudo 執行：sudo $SELF --install"; exit 1; }
  U="${SUDO_USER:?請用 sudo（不要用 root 直接登入）}"; UH="$(getent passwd "$U" | cut -d: -f6)"
  TAR_CMD="/usr/bin/tar -C / -cf - etc/polkit-1/rules.d etc/NetworkManager/system-connections etc/sudoers.d etc/netplan"
  echo "$U ALL=(root) NOPASSWD: $TAR_CMD" > /tmp/cfaoi-backup.sudoers
  visudo -cf /tmp/cfaoi-backup.sudoers >/dev/null || { echo "sudoers 檢查失敗"; exit 1; }
  install -m 440 -o root -g root /tmp/cfaoi-backup.sudoers /etc/sudoers.d/cfaoi-backup; rm -f /tmp/cfaoi-backup.sudoers
  cat > /etc/systemd/system/cfaoi-backup.service <<EOF
[Unit]
Description=CF-AOI 設定備份（本機快照＋推到備份夥伴）
After=network-online.target
[Service]
Type=oneshot
User=$U
ExecStart=$UH/cf-aoi/bin/cfaoi-backup.sh
EOF
  cat > /etc/systemd/system/cfaoi-backup-onchange.service <<EOF
[Unit]
Description=CF-AOI 設定備份（設定變更觸發，等 120 秒合併連續修改）
[Service]
Type=oneshot
User=$U
ExecStart=$UH/cf-aoi/bin/cfaoi-backup.sh --delay 120 --tag change
EOF
  W=""
  for p in /etc/default /etc/systemd/system /etc/sysctl.d /etc/NetworkManager/system-connections /etc/netplan "$UH/cf-aoi/node.env" "$UH/.config/systemd/user"; do
    [ -e "$p" ] && W+="PathChanged=$p"$'\n'
  done
  # node.env 裡的設定檔路徑也監看（只看存在的檔案/資料夾本身）
  CP="$(sudo -u "$U" bash -c ". $UH/cf-aoi/node.env; echo \$CONFIG_PATHS")"
  for p in $CP; do [ -e "$p" ] && W+="PathChanged=$p"$'\n'; done
  cat > /etc/systemd/system/cfaoi-backup-onchange.path <<EOF
[Unit]
Description=CF-AOI 設定變更 → 自動備份
[Path]
${W}Unit=cfaoi-backup-onchange.service
[Install]
WantedBy=multi-user.target
EOF
  # 舊版（v3.1 以前）裝過每日 timer → 停用（只 disable，不刪檔）
  if [ -e /etc/systemd/system/cfaoi-backup.timer ]; then
    systemctl disable --now cfaoi-backup.timer 2>/dev/null && echo "  已停用舊的每日排程 cfaoi-backup.timer"
  fi
  systemctl daemon-reload
  systemctl enable --now cfaoi-backup-onchange.path
  echo "✓ 已安裝：/etc/sudoers.d/cfaoi-backup、cfaoi-backup.service（供 Control 觸發）、cfaoi-backup-onchange.{service,path}"
  systemctl is-active cfaoi-backup-onchange.path
  exit 0
fi

. "$BIN/cfaoi-status.inc.sh"
PUSH=1; TAG=""; DELAY=0
while [ $# -gt 0 ]; do case "$1" in
  --no-push) PUSH=0 ;; --tag) TAG="_$2"; shift ;; --delay) DELAY="$2"; shift ;;
  *) echo "未知參數 $1"; exit 2 ;; esac; shift; done
[ "$DELAY" -gt 0 ] && sleep "$DELAY"

TS="$(date +%Y%m%d_%H%M%S)"; SNAP="$BACKUP_ROOT/$HOST/$TS$TAG"
umask 077; mkdir -p "$SNAP/files" "$SNAP/info"; chmod 700 "$BACKUP_ROOT" "$BACKUP_ROOT/$HOST" 2>/dev/null
NOTES=()
grab() {  # 複製一個檔案/資料夾到 files/<絕對路徑>
  local p="$1"; [ -e "$p" ] || return 0
  mkdir -p "$SNAP/files$(dirname "$p")"; cp -a "$p" "$SNAP/files$p" 2>/dev/null || NOTES+=("讀不到：$p")
}
echo "==== CF-AOI 備份（$HOST → $SNAP）===="

# 1. 一般使用者讀得到的系統設定
for f in /etc/default/cfaoi-* /etc/systemd/system/cfaoi-* /etc/sysctl.d/*cfaoi* "$HOME"/.config/systemd/user/cfaoi-*; do grab "$f"; done
for f in /etc/netplan/*.yaml; do [ -r "$f" ] && grab "$f"; done   # 600 的 90-NM-*.yaml 由下面 root 段收
# 2. 需要 root 才讀得到的（sudoers 只允許這一條固定的 tar 指令）
RT="$(mktemp -d)"
if sudo -n /usr/bin/tar -C / -cf - etc/polkit-1/rules.d etc/NetworkManager/system-connections etc/sudoers.d etc/netplan 2>/dev/null | tar -C "$RT" -xf - 2>/dev/null \
   && [ -d "$RT/etc" ]; then
  # Ubuntu 24.04：NM 連線實際存在 /etc/netplan/90-NM-*.yaml（netplan 開機時產生 /run 下的 nmconnection）
  for f in "$RT"/etc/polkit-1/rules.d/*cfaoi* "$RT"/etc/sudoers.d/cfaoi-* "$RT"/etc/NetworkManager/system-connections/* "$RT"/etc/netplan/*.yaml; do
    [ -e "$f" ] || continue; r="${f#"$RT"}"; mkdir -p "$SNAP/files$(dirname "$r")"; cp -p "$f" "$SNAP/files$r"
  done
else
  NOTES+=("root 檔（polkit 規則、NetworkManager／netplan 連線檔、sudoers.d）沒收到：尚未執行 sudo $SELF --install")
fi
rm -rf "$RT"
# 3. 程式設定
for p in ${CONFIG_PATHS:-}; do grab "$p"; done
# 4. 部署中的程式：記版本；合計 < 500MB 才一併備份
: > "$SNAP/info/versions.txt"; TOTAL=0
for p in ${DEPLOY_PATHS:-}; do
  [ -e "$p" ] || { echo "MISSING  $p" >> "$SNAP/info/versions.txt"; continue; }
  find "$p" -type f -print0 | xargs -0 -r sha256sum >> "$SNAP/info/versions.txt"
  TOTAL=$((TOTAL + $(du -sb "$p" | cut -f1)))
done
[ -n "${REPO:-}" ] && [ -d "$REPO/.git" ] && echo "git $(git -C "$REPO" describe --always --dirty 2>/dev/null) $(git -C "$REPO" rev-parse HEAD 2>/dev/null)" >> "$SNAP/info/versions.txt"
if [ "$TOTAL" -lt $((500*1024*1024)) ]; then for p in ${DEPLOY_PATHS:-}; do grab "$p"; done; DEP="已備份（$((TOTAL/1024/1024)) MB）"
else DEP="太大（$((TOTAL/1024/1024)) MB），只記版本與路徑"; fi
# 5. 狀態資訊（唯讀）
ip route > "$SNAP/info/ip-route.txt" 2>&1
ip -br addr > "$SNAP/info/ip-addr.txt" 2>&1
nmcli -g all connection show > "$SNAP/info/nmcli-connections.txt" 2>&1
for c in $(nmcli -g NAME,TYPE connection show 2>/dev/null | awk -F: '$2 ~ /ethernet/ {print $1}' | tr ' ' '\001'); do
  c="${c//$'\001'/ }"; nmcli connection show "$c" > "$SNAP/info/nmcli-$(echo "$c" | tr ' /' '__').txt" 2>&1
done
sysctl net.ipv4.conf.all.rp_filter net.ipv4.conf.default.rp_filter > "$SNAP/info/sysctl.txt" 2>&1
{ systemctl list-unit-files 'cfaoi*' --no-pager; systemctl --user list-unit-files 'cfaoi*' --no-pager; } > "$SNAP/info/units.txt" 2>&1
show_status > "$SNAP/info/status.txt" 2>&1

# 6. MANIFEST
{
  echo "CF-AOI 設定快照"; echo "主機：$HOST  角色：$ROLE  主服務：$MAIN_UNIT（$UNIT_SCOPE）"
  echo "時間：$(date '+%F %T')  建立者：$(id -un)  觸發：${TAG:-手動/排程}"
  echo "部署程式：$DEP"
  for n in "${NOTES[@]}"; do echo "注意：$n"; done
  echo; echo "== files/（還原時寫回同一路徑）=="
  (cd "$SNAP/files" && find . -type f -printf '/%P\n' | sort | while read -r f; do echo "$(sha256sum "./$f" | cut -c1-16)  $f"; done)
} > "$SNAP/MANIFEST.txt"
echo "  檔案數：$(find "$SNAP/files" -type f | wc -l)，大小：$(du -sh "$SNAP" | cut -f1)，部署程式：$DEP"
for n in "${NOTES[@]}"; do echo "  ⚠ $n"; done

# 7. 只留最近 KEEP 份
ls -1d "$BACKUP_ROOT/$HOST"/*/ 2>/dev/null | sort | head -n -"$KEEP" | while read -r d; do rm -rf -- "$d"; echo "  已清除舊快照 $(basename "$d")"; done

# 8. 推到備份夥伴（區網 SSH；夥伴上放在 ~/cf-aoi/backup/<本機名>/）
RC=0
if [ "$PUSH" = 1 ] && [ -n "${PEER_HOST:-}" ]; then
  SSH="ssh -o BatchMode=yes -o ConnectTimeout=5"
  if $SSH "${PEER_USER:+$PEER_USER@}$PEER_HOST" "mkdir -p ~/cf-aoi/backup/$HOST && chmod 700 ~/cf-aoi/backup" 2>/dev/null \
     && rsync -a --delete -e "$SSH" "$BACKUP_ROOT/$HOST/" "${PEER_USER:+$PEER_USER@}$PEER_HOST:cf-aoi/backup/$HOST/"; then
    echo "  ✓ 已推到夥伴 ${PEER_USER:+$PEER_USER@}$PEER_HOST:~/cf-aoi/backup/$HOST/"
  else
    echo "  ✗ 推到夥伴 $PEER_HOST 失敗（SSH 金鑰未設定或連不到）；本機快照已保存"; RC=3
  fi
fi
pause
exit $RC
