#!/usr/bin/env bash
# 硬體健康監控（節點代理 HEALTH，2026-12-08）需要的最小權限。四台 Linux 各跑一次（會問 sudo 密碼）；冪等，可重跑。
#
#   bash scripts/deploy/install_health_sudoers.sh
#
# 做兩件事，都是「唯讀」：
#   1. /etc/sudoers.d/cfaoi-health：代理帳號可免密碼執行「nvme smart-log /dev/nvmeN -o json」（讀 NVMe 壽命、媒體錯誤、
#      critical_warning）。只允許這一條固定格式的指令，不能帶其他參數、不能寫入；用 visudo -c 驗證過才放進去。
#      另外允許「smartctl -j -a /dev/sdX」（SATA 碟 SMART：溫度、重映射 / 待映射磁區）。
#   3. 主機板風扇：試載 nct6775 / it87 唯讀感測驅動（載得起來才設開機自動載）。
#   2. 把代理帳號加進 systemd-journal 群組：讀 kernel log 裡的 GPU Xid 錯誤（不加 → 該項顯示「讀不到」，不影響燈號）。
#      群組要代理重啟後才生效：systemctl restart cfaoi-agent（或 --user，看這台怎麼裝的）。
# 沒裝 nvme-cli 會先裝（apt；產線無網路時請先離線裝好 nvme-cli 套件）。
set -euo pipefail

RUN_USER="${1:-$(id -un)}"
NVME="$(command -v nvme || true)"
if [ -z "$NVME" ]; then
    echo "沒有 nvme 指令 → 安裝 nvme-cli"
    sudo apt-get install -y nvme-cli
    NVME="$(command -v nvme)"
fi
NVME="$(readlink -f "$NVME")"
# SATA / SAS 硬碟 SMART（2026-12-08：Grab 兩台是 SATA 碟）
SMARTCTL="$(command -v smartctl || true)"
if [ -z "$SMARTCTL" ]; then
    echo "沒有 smartctl → 安裝 smartmontools"
    sudo apt-get install -y --no-install-recommends smartmontools
fi
[ -e /usr/sbin/smartctl ] || { echo "  ✗ 找不到 /usr/sbin/smartctl"; exit 1; }

TMP="$(mktemp)"
trap 'rm -f "$TMP"' EXIT
CMDS=""
for P in "$NVME" /usr/sbin/nvme; do
    case ",$CMDS," in *",$P smart-log"*) continue ;; esac
    CMDS="${CMDS:+$CMDS, }$P smart-log /dev/nvme[0-9] -o json, $P smart-log /dev/nvme[0-9][0-9] -o json"
done
CMDS="$CMDS, /usr/sbin/smartctl -j -a /dev/sd[a-z], /usr/sbin/smartctl -j -a /dev/sd[a-z][a-z]"
cat >"$TMP" <<EOF
# CF-AOI 硬體健康監控（install_health_sudoers.sh 產生）：$RUN_USER 只可唯讀 NVMe / SATA SMART，固定參數格式。
$RUN_USER ALL=(root) NOPASSWD: $CMDS
EOF
sudo visudo -cf "$TMP" >/dev/null
sudo install -m 0440 -o root -g root "$TMP" /etc/sudoers.d/cfaoi-health
echo "  已安裝 /etc/sudoers.d/cfaoi-health（$RUN_USER 免密碼：$NVME smart-log /dev/nvmeN -o json）"

# 代理呼叫的是 /usr/sbin/nvme；實際路徑不同時建連結，讓規則與代理一致
if [ "$NVME" != "/usr/sbin/nvme" ] && [ ! -e /usr/sbin/nvme ]; then
    sudo ln -s "$NVME" /usr/sbin/nvme
    echo "  已建立 /usr/sbin/nvme → $NVME"
fi

if id -nG "$RUN_USER" | tr ' ' '\n' | grep -qx systemd-journal; then
    echo "  $RUN_USER 已在 systemd-journal 群組"
else
    sudo usermod -aG systemd-journal "$RUN_USER"
    echo "  已把 $RUN_USER 加進 systemd-journal 群組（讀 GPU Xid；代理重啟後生效）"
fi

# 自我檢查：用代理同一條指令讀第一顆 NVMe
DEV="$(ls /dev/nvme[0-9] 2>/dev/null | head -1 || true)"
if [ -n "$DEV" ]; then
    if [ "$(id -un)" = "$RUN_USER" ]; then
        sudo -k   # 丟掉剛輸入密碼的快取，確認是「免密碼規則」生效而不是密碼快取
        sudo -n /usr/sbin/nvme smart-log "$DEV" -o json >/dev/null && echo "  ✓ 免密碼讀取 $DEV SMART 成功" \
            || echo "  ✗ 免密碼讀取 $DEV 失敗（看上面的錯誤）"
    fi
else
    echo "  （這台沒有 NVMe 裝置，SMART 項目會顯示「讀不到」）"
fi

# 主機板風扇 / 溫度（Super I/O 晶片）：kernel 沒自動載驅動時 hwmon 看不到風扇。只試常見的兩個唯讀驅動，
# 載得起來而且多出風扇讀值才寫進 /etc/modules-load.d（開機自動載）；載不起來 = 不是這顆晶片，沒有副作用。
if ! ls /sys/class/hwmon/hwmon*/fan*_input >/dev/null 2>&1; then
    for M in nct6775 it87; do
        if sudo modprobe "$M" 2>/dev/null && ls /sys/class/hwmon/hwmon*/fan*_input >/dev/null 2>&1; then
            echo "$M" | sudo tee /etc/modules-load.d/cfaoi-sensors.conf >/dev/null
            echo "  ✓ 載入 $M：主機板風扇 / 溫度可讀（已設開機自動載入）"
            break
        fi
    done
    ls /sys/class/hwmon/hwmon*/fan*_input >/dev/null 2>&1 || echo "  （這台主機板風扇讀不到：晶片驅動不在 nct6775 / it87，或 BIOS 沒開放）"
else
    echo "  主機板風扇已可讀"
fi
echo "完成。請重啟節點代理，讓群組設定生效。"
