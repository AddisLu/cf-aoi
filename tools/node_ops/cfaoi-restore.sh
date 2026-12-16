#!/usr/bin/env bash
# cfaoi-restore.sh [快照名稱] [--from-peer] — 從快照還原本機 CF-AOI 設定。四台相同。
#   不給快照名稱：列出可用快照讓你選（預設最新一份）。
#   --from-peer：先從備份夥伴把「本機的備份」拉回來（換機、重灌時用）。
# 流程：列快照 → 用一般權限顯示差異（不用密碼就能預覽）→ 按 Enter 確認 → sudo（問一次密碼）
#       → 補比對一般權限讀不到的檔 → 先備份目前狀態（pre-restore）→ 寫回檔案
#       → daemon-reload、nmcli connection reload、sysctl --system（netplan 有改則 netplan generate，不自動 apply）
#       → 重啟主服務 → 顯示狀態。
# 寫 /etc 需要 sudo（還原是人工操作，故意不做免密碼）。
set -uo pipefail
BIN="$(dirname "$(readlink -f "$0")")"
. "$BIN/cfaoi-status.inc.sh"
SNAPNAME=""; FROM_PEER=0
for a in "$@"; do case "$a" in --from-peer) FROM_PEER=1 ;; -*) echo "未知參數 $a"; exit 2 ;; *) SNAPNAME="$a" ;; esac; done
DIR="$BACKUP_ROOT/$HOST"
echo "==== CF-AOI 還原（$HOST）===="

if [ "$FROM_PEER" = 1 ]; then
  echo "從夥伴 ${PEER_USER:+$PEER_USER@}$PEER_HOST 拉回 $HOST 的備份…"
  mkdir -p "$DIR"; chmod 700 "$BACKUP_ROOT"
  rsync -a -e "ssh -o ConnectTimeout=5" "${PEER_USER:+$PEER_USER@}$PEER_HOST:cf-aoi/backup/$HOST/" "$DIR/" \
    || { echo "✗ 從夥伴拉回失敗"; pause; exit 1; }
fi

mapfile -t SNAPS < <(ls -1 "$DIR" 2>/dev/null | sort)
[ ${#SNAPS[@]} -gt 0 ] || { echo "沒有可用快照（$DIR）"; pause; exit 1; }
if [ -z "$SNAPNAME" ]; then
  echo "可用快照："
  for i in "${!SNAPS[@]}"; do printf '  %2d) %s\n' "$((i+1))" "${SNAPS[$i]}"; done
  read -rp "選擇編號（直接 Enter = 最新 ${SNAPS[-1]}）：" n || { echo "取消（沒有輸入）"; exit 1; }
  if [ -z "$n" ]; then SNAPNAME="${SNAPS[-1]}"
  elif [[ "$n" =~ ^[0-9]+$ ]] && [ "$n" -ge 1 ] && [ "$n" -le ${#SNAPS[@]} ]; then SNAPNAME="${SNAPS[$((n-1))]}"
  else echo "編號不對"; pause; exit 1; fi
fi
SNAP="$DIR/$SNAPNAME"; [ -d "$SNAP/files" ] || { echo "找不到快照 $SNAP"; pause; exit 1; }
sed -n '1,5p' "$SNAP/MANIFEST.txt"

mapfile -t FILES < <(cd "$SNAP/files" && find . -type f -printf '/%P\n' | sort)
CHANGED=(); NEEDSUDO=(); echo; echo "---- 與目前的差異（一般權限）----"
show_diff() {  # show_diff <檔> <前綴指令…>：文字檔顯示前幾行 diff
  local f="$1"; shift
  if grep -Iq . "$SNAP/files$f" 2>/dev/null; then "$@" diff -u "$f" "$SNAP/files$f" | sed -n '3,40p' | sed 's/^/        /'; fi
}
for f in "${FILES[@]}"; do
  if [ -e "$f" ] && [ ! -r "$f" ]; then echo "  [需要 sudo 才能比對] $f"; NEEDSUDO+=("$f")
  elif [ ! -e "$f" ] && [ ! -x "$(dirname "$f")" ]; then echo "  [需要 sudo 才能比對] $f"; NEEDSUDO+=("$f")
  elif [ ! -e "$f" ]; then echo "  [新增] $f"; CHANGED+=("$f")
  elif ! cmp -s "$SNAP/files$f" "$f"; then echo "  [不同] $f"; CHANGED+=("$f"); show_diff "$f"
  fi
done
if [ ${#CHANGED[@]} -eq 0 ] && [ ${#NEEDSUDO[@]} -eq 0 ]; then echo "  （全部相同，不需要還原）"; echo; show_status; pause; exit 0; fi
echo; echo "可比對的檔案中有 ${#CHANGED[@]} 個不同；另有 ${#NEEDSUDO[@]} 個要 sudo 才能比對（確認後才比，相同的不會寫）。"
echo "只寫回不同的檔案，不會刪任何檔。"
read -rp "按 Enter 開始還原（接著會問 sudo 密碼），Ctrl+C 取消…" _ || { echo "取消（沒有輸入）"; exit 1; }
sudo -v || { echo "沒有 sudo，取消"; pause; exit 1; }
if [ ${#NEEDSUDO[@]} -gt 0 ]; then
  echo "---- 補比對（sudo）----"
  SUDOCHG=()
  for f in "${NEEDSUDO[@]}"; do
    if ! sudo test -e "$f"; then echo "  [新增] $f"; SUDOCHG+=("$f")
    elif ! sudo cmp -s "$SNAP/files$f" "$f"; then echo "  [不同] $f"; SUDOCHG+=("$f"); show_diff "$f" sudo
    else echo "  [相同] $f"; fi
  done
  # 這些檔（網路設定、polkit、sudoers）在第一次確認時看不到差異 → 有要寫的就再確認一次
  if [ ${#SUDOCHG[@]} -gt 0 ]; then
    echo; echo "以上 ${#SUDOCHG[@]} 個要 sudo 才能看的檔案也會寫回："
    for f in "${SUDOCHG[@]}"; do echo "    $f"; done
    read -rp "以上要 sudo 才能看的檔案也會寫回，按 Enter 繼續，Ctrl+C 取消…" _ || { echo "取消（沒有輸入）"; exit 1; }
    CHANGED+=("${SUDOCHG[@]}")
  fi
fi
if [ ${#CHANGED[@]} -eq 0 ]; then echo "  （全部相同，不需要還原）"; echo; show_status; pause; exit 0; fi

echo "先備份目前狀態…"
# 先把要還原的快照複製出來：pre-restore 快照加進來後，最舊的一份可能被「保留 KEEP 份」清掉
WORK="$(mktemp -d)"; cp -a "$SNAP/files" "$WORK/"; SNAP="$WORK"; trap 'rm -rf "$WORK"' EXIT
"$BIN/cfaoi-backup.sh" --no-push --tag pre-restore </dev/null | sed 's/^/  /'

FAIL=0; NETPLAN=0
for f in "${CHANGED[@]}"; do
  src="$SNAP/files$f"
  case "$f" in
    "$HOME"/*|/home/*)
      mkdir -p "$(dirname "$f")" && cp -a --remove-destination "$src" "$f" ;;
    /etc/sudoers.d/*)
      sudo visudo -cf "$src" >/dev/null && sudo install -m 440 -o root -g root "$src" "$f" ;;
    /etc/NetworkManager/system-connections/*)
      sudo install -m 600 -o root -g root "$src" "$f" ;;
    /etc/netplan/*)
      NETPLAN=1; sudo install -m 600 -o root -g root "$src" "$f" ;;
    /etc/*)
      sudo mkdir -p "$(dirname "$f")" && sudo install -m 644 -o root -g root "$src" "$f" ;;
    *)  # 其他位置（例 /srv）：以目前帳號寫回，保留原擁有者
      mkdir -p "$(dirname "$f")" && cp -a --remove-destination "$src" "$f" ;;
  esac
  if [ $? -eq 0 ]; then echo "  ✓ $f"; else echo "  ✗ $f"; FAIL=1; fi
done

echo "重新載入設定…"
sudo systemctl daemon-reload; systemctl --user daemon-reload 2>/dev/null
if [ "$NETPLAN" = 1 ]; then
  # 只產生設定，不 apply：apply 會立刻重設網卡，控制網可能斷線
  if sudo netplan generate; then echo "  ✓ netplan generate 完成"; else echo "  ✗ netplan generate 失敗"; FAIL=1; fi
fi
sudo nmcli connection reload
sudo sysctl --system >/dev/null
echo "重啟主服務 $MAIN_UNIT…"
if unit_ctl restart "$MAIN_UNIT"; then echo "  ✓ 已重啟"; else echo "  ✗ 重啟失敗"; FAIL=1; fi
echo "（NetworkManager 連線檔已重新載入；連線本身沒有重新連，要套用請重開機或 nmcli connection up <名稱>）"
[ "$NETPLAN" = 1 ] && echo "⚠ 網路設定（/etc/netplan）已寫回但尚未生效：重開機或執行 sudo netplan apply 才生效（apply 時控制網可能短暫斷線）"
sleep 3; echo; show_status
[ "$FAIL" = 0 ] && echo "✓ 還原完成（還原前狀態已存成 *_pre-restore 快照）" || echo "⚠ 有項目失敗，請看上面 ✗"
pause
