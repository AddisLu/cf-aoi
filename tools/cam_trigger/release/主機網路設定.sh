#!/usr/bin/env bash
# 新電腦的相機網口設定（GigE 取像需要；要 sudo）。照「CCD_IP設定紀錄/主機網口設定.csv」設定：
#   1) 每個相機網口：固定 IP、MTU 9000（巨型封包）、RX 收包環 4096、關 IPv6（用 NetworkManager，開機自動套用）
#   2) 系統：UDP 收包緩衝加大（rmem_max 32MB，否則一幀數千包會掉包）、關閉 rp_filter（多網段時相機探索回應不被丟掉）
# 新電腦的網口名稱通常和原電腦不同：腳本會逐一問「這個網段要用哪個網口」。
# 用法：sudo ./主機網路設定.sh            （先列出會做的事，確認後才寫入）
set -euo pipefail
cd "$(dirname "$(readlink -f "$0")")"
CSV="CCD_IP設定紀錄/主機網口設定.csv"
[ "$(id -u)" = 0 ] || { echo "請用 sudo 執行：sudo $0"; exit 1; }
[ -f "$CSV" ] || { echo "找不到 $CSV"; exit 1; }
command -v nmcli >/dev/null || { echo "需要 NetworkManager（nmcli）"; exit 1; }

mapfile -t IFS_LOCAL < <(ls /sys/class/net | grep -Ev '^(lo|docker|veth|br-|virbr|wl)' )
echo "這台電腦的網口：${IFS_LOCAL[*]}"
echo

declare -a PLAN_IF PLAN_IP
# 跳過 BOM 與標題列；同一網口多個 IP 會合併
while IFS=, read -r ifn ipp mtu ring cams; do
  ifn="${ifn#$'\xef\xbb\xbf'}"
  [ "$ifn" = "網口" ] && continue
  [[ "$ipp" == 169.254.* ]] && continue          # 自動 LLA 位址不用設
  def="$ifn"; [ -e "/sys/class/net/$ifn" ] || def=""
  read -r -p "網段 $ipp（原網口 $ifn，接 $cams）→ 用這台的哪個網口？[${def:-請輸入}] " ans </dev/tty
  ans="${ans:-$def}"
  [ -z "$ans" ] && { echo "  略過"; continue; }
  [ -e "/sys/class/net/$ans" ] || { echo "  沒有網口 $ans，略過"; continue; }
  PLAN_IF+=("$ans"); PLAN_IP+=("$ipp")
done < "$CSV"

echo
echo "===== 將會做的設定 ====="
for i in "${!PLAN_IF[@]}"; do
  echo "  ${PLAN_IF[$i]}：IP ${PLAN_IP[$i]}、MTU 9000、RX 收包環 4096、IPv6 關（連線名稱 cfaoi-cam-${PLAN_IF[$i]}）"
done
echo "  /etc/sysctl.d/90-cfaoi-cam.conf：net.core.rmem_max=33554432、rp_filter=0"
read -r -p "確定寫入？(y/N) " ok </dev/tty
[ "$ok" = "y" ] || [ "$ok" = "Y" ] || { echo "已取消，沒有改任何設定"; exit 0; }

cat > /etc/sysctl.d/90-cfaoi-cam.conf <<'EOF'
# 多模組一鍵取像：GigE 取像用（GVSP 是 UDP，一幀數千包瞬間湧入，收包緩衝要夠大）
net.core.rmem_max=33554432
# 多個相機網段：嚴格回路檢查會丟掉從「非預期介面」進來的相機探索回應
net.ipv4.conf.all.rp_filter=0
net.ipv4.conf.default.rp_filter=0
EOF
sysctl --system >/dev/null

# 同一網口的多個 IP 合併成一個連線
declare -A ADDRS
for i in "${!PLAN_IF[@]}"; do
  ADDRS[${PLAN_IF[$i]}]="${ADDRS[${PLAN_IF[$i]}]:+${ADDRS[${PLAN_IF[$i]}]},}${PLAN_IP[$i]}"
done
for ifn in "${!ADDRS[@]}"; do
  con="cfaoi-cam-$ifn"
  nmcli -t -f NAME con show | grep -qx "$con" && nmcli con delete "$con" >/dev/null
  nmcli con add type ethernet ifname "$ifn" con-name "$con" \
    ipv4.method manual ipv4.addresses "${ADDRS[$ifn]}" ipv4.never-default yes ipv6.method disabled \
    802-3-ethernet.mtu 9000 ethtool.ring-rx 4096 connection.autoconnect yes >/dev/null
  nmcli con up "$con" >/dev/null && echo "  $ifn ✓ ${ADDRS[$ifn]}" || echo "  $ifn 啟用失敗（網口沒接線？接上後會自動套用）"
done
echo "完成。相機 IP 要和所接網口同一網段；不同的話，開「多模組一鍵取像」→「相機設定」→「依網口自動配 IP」→「寫入相機」。"
