#!/usr/bin/env bash
# 新 Spark 復原（搭配 tools/assist_dr/restore_spark.md）。
#
# 預設 dry-run：只印每一步要跑的指令、驗證指令與預期輸出，不改任何東西。
#   bash restore_spark.sh --role spark-03 --peer spark-02                 # 看完整計畫
#   bash restore_spark.sh --role spark-03 --peer spark-02 --step 4        # 只看第 4 步
#   bash restore_spark.sh --role spark-03 --peer spark-02 --step 4 --yes  # 真的執行第 4 步（一步一步做，別一次全跑）
#
# 必填（環境變數或改下面預設）；值含 TODO 時，用到它的那一步會停下來不執行：
#   PEER_177 / PEER_178   對機的 Spark↔Spark 直連位址
#   DOWNGRAB              DownGrab ssh（預設取自 plant.json：user@192.168.4.3）
#   VLLM_IMAGE            vLLM 映像名:tag
#   WEIGHTS_DIR / BGE_DIR 模型權重、bge-m3 目錄（兩台相同路徑）
set -euo pipefail

ROLE=""; PEER=""; STEP=""; YES=0
while [ $# -gt 0 ]; do
  case "$1" in
    --role) ROLE="$2"; shift 2;;
    --peer) PEER="$2"; shift 2;;
    --step) STEP="$2"; shift 2;;
    --yes) YES=1; shift;;
    -h|--help) sed -n '2,15p' "$0"; exit 0;;
    *) echo "用法：$0 --role spark-03|spark-02 --peer spark-02|spark-03 [--step N] [--yes]"; exit 2;;
  esac
done
case "$ROLE" in spark-03|spark-02) ;; *) echo "✗ --role 要是 spark-03 或 spark-02"; exit 2;; esac
[ -n "$PEER" ] || { echo "✗ 要指定 --peer（還活著的那台 Spark）"; exit 2; }

REPO="${REPO:-$HOME/Addis/cf-aoi}"
DR="$REPO/tools/assist_dr"
DOWNGRAB="${DOWNGRAB:-user@192.168.4.3}"
PEER_177="${PEER_177:-TODO_177}"   # plant.json 寫 .12↔.13、fix_spark_link.sh 寫 .11/.12，先到對機確認
PEER_178="${PEER_178:-TODO_178}"
VLLM_IMAGE="${VLLM_IMAGE:-TODO_VLLM_IMAGE}"
WEIGHTS_DIR="${WEIGHTS_DIR:-TODO_WEIGHTS_DIR}"
BGE_DIR="${BGE_DIR:-TODO_BGE_DIR}"
KB="${KB:-$HOME/cfaoi_train/le_clean/data/loop.sqlite}"
LOOP_DIR="${LOOP_DIR:-$HOME/Addis/LoopEngineering-rag}"
if [ "$ROLE" = spark-03 ]; then RDMA_ADDR=192.168.17.1/24; GRAB_RDMA=192.168.17.2
else RDMA_ADDR=192.168.3.1/24; GRAB_RDMA=192.168.3.2; fi
RDMA_IF="${RDMA_IF:-enp1s0f0np0}"

FAILED=0
need() {  # need 變數名...：值含 TODO 就不能執行
  local v bad=0
  for v in "$@"; do
    if [[ "${!v}" == *TODO* ]]; then echo "  ✗ $v 尚未設定（${!v}）"; bad=1; fi
  done
  if [ $bad = 1 ] && [ $YES = 1 ]; then echo "  → 先設定上述變數再執行這一步"; return 1; fi
  return 0
}
run() {   # run "說明" "指令"
  echo "  ▶ $1"
  echo "    \$ $2"
  if [ $YES = 1 ]; then bash -c "$2" || { echo "    ✗ 指令失敗"; FAILED=1; return 1; }; fi
}
check() { # check "驗證指令" "預期（grep -E 樣式）" "預期說明"
  echo "  ✔ 驗證：$1"
  echo "    預期：$3"
  if [ $YES = 1 ]; then
    local out; out=$(bash -c "$1" 2>&1 || true)
    echo "$out" | sed 's/^/      | /' | head -8
    if echo "$out" | grep -Eq -- "$2"; then echo "    ✓ 符合"; else echo "    ✗ 不符合預期"; FAILED=1; fi
  fi
}
want() { [ -z "$STEP" ] || [ "$STEP" = "$1" ]; }
hdr() { echo; echo "═══ $1 ═══"; }

if want 1; then hdr "1. DGX OS 基本設定"
  run "主機名" "sudo hostnamectl set-hostname $ROLE"
  run "時區" "sudo timedatectl set-timezone Asia/Taipei"
  run "ssh 服務" "sudo systemctl enable --now ssh"
  run "免密碼登入（從對機複製 authorized_keys）" "mkdir -p ~/.ssh && scp user@$PEER:.ssh/authorized_keys ~/.ssh/authorized_keys && chmod 600 ~/.ssh/authorized_keys"
  check "hostnamectl --static" "^$ROLE\$" "$ROLE"
  check "timedatectl show -p Timezone --value" "Asia/Taipei" "Asia/Taipei"
  check "systemctl is-active ssh" "^active" "active"
  check "nvidia-smi -L" "GPU 0" "GPU 0: NVIDIA …"
  check "ssh -o BatchMode=yes -o ConnectTimeout=5 $DOWNGRAB true && echo ssh-ok" "ssh-ok" "ssh-ok（能免密碼連 DownGrab）"
fi

if want 2; then hdr "2. 網路（依 tools/plant/plant.json）"
  if need PEER_177 PEER_178; then
    run "RDMA 埠 $RDMA_IF = $RDMA_ADDR（MTU 9000、無閘道）" \
      "sudo nmcli con add type ethernet ifname $RDMA_IF con-name rdma-grab ipv4.method manual ipv4.addresses $RDMA_ADDR ipv6.method disabled 802-3-ethernet.mtu 9000 && sudo nmcli con up rdma-grab"
    run "Spark↔Spark 177/178 直連（先看現況）" "bash $REPO/scripts/deploy/fix_spark_link.sh"
    echo "    （確認計畫正確後另外手動跑：bash $REPO/scripts/deploy/fix_spark_link.sh --apply）"
    check "ip -br addr show $RDMA_IF" "${RDMA_ADDR%/*}" "UP $RDMA_ADDR"
    check "ip link show $RDMA_IF | grep -o 'mtu [0-9]*'" "mtu 9000" "mtu 9000"
    check "ping -c3 -W2 -M do -s 8972 $GRAB_RDMA" " 0% packet loss" "3 received, 0% packet loss（巨型封包通）"
    check "ping -c3 -W2 $PEER_177" " 0% packet loss" "0% packet loss"
    check "ping -c3 -W2 $PEER_178" " 0% packet loss" "0% packet loss"
  fi
fi

if want 3; then hdr "3. IP 程式與服務"
  run "從 DownGrab 取 repo（FAB 無 GitHub）" "mkdir -p $REPO && rsync -a --exclude build/ $DOWNGRAB:Addis/cf-aoi/ $REPO/"
  run "建置 IP" "cmake -S $REPO/ip -B $REPO/ip/build -DCMAKE_BUILD_TYPE=Release && cmake --build $REPO/ip/build -j"
  run "安裝服務（會要 sudo 密碼）" "bash $REPO/scripts/deploy/install_linux_services.sh ip"
  check "test -x $REPO/ip/build/cfaoi_ip && echo built" "built" "built"
  check "systemctl is-active cfaoi-agent" "^active" "active"
  check "systemctl is-active cfaoi-ip-offline cfaoi-ip-production" "^active" "其中一個 active"
  check "ss -ltn | grep -E ':(8200|8300)\\b'" ":8300" "LISTEN :8300（生產時另有 :8200）"
fi

if want 4; then hdr "4. docker 與 vLLM 映像（docker save/load 從 $PEER 複製）"
  if need PEER_177 VLLM_IMAGE; then
    run "經 177 直連串流映像（不落地）" "ssh user@$PEER_177 'docker save $VLLM_IMAGE' | docker load"
    run "vLLM 啟動腳本" "rsync -a $DOWNGRAB:Addis/spark-vllm-docker/ $HOME/Addis/spark-vllm-docker/"
    check "docker info --format '{{.ServerVersion}}'" "[0-9]" "docker 版本字串"
    check "[ \"\$(docker image inspect --format '{{.Id}}' $VLLM_IMAGE)\" = \"\$(ssh user@$PEER_177 docker image inspect --format '{{.Id}}' $VLLM_IMAGE)\" ] && echo same-id" "same-id" "same-id（與對機映像 ID 相同）"
  fi
fi

if want 5; then hdr "5. 模型權重 / bge-m3（經 177/178 直連 rsync）"
  if need PEER_177 PEER_178 WEIGHTS_DIR BGE_DIR; then
    run "模型權重（走 177）" "mkdir -p $WEIGHTS_DIR && rsync -a --info=progress2 user@$PEER_177:$WEIGHTS_DIR/ $WEIGHTS_DIR/"
    run "bge-m3（走 178）" "mkdir -p $BGE_DIR && rsync -a --info=progress2 user@$PEER_178:$BGE_DIR/ $BGE_DIR/"
    check "rsync -a -n -c -i user@$PEER_177:$WEIGHTS_DIR/ $WEIGHTS_DIR/ | wc -l" "^0\$" "0（逐檔 checksum 與對機一致）"
    check "rsync -a -n -c -i user@$PEER_178:$BGE_DIR/ $BGE_DIR/ | wc -l" "^0\$" "0"
  fi
fi

if want 6; then hdr "6. Loop 分支與設定（A4 / A5 / A10）"
  run "assist_dr.json 從 DownGrab 拿" "scp $DOWNGRAB:Addis/cf-aoi/tools/assist_dr/assist_dr.json $DR/assist_dr.json"
  run "拉回 DownGrab 保管的快照" "python3 $DR/assistdr.py --host $ROLE pull --from DownGrab --all"
  for it in A4 A5 A10; do
    run "還原 $it" "python3 $DR/assistdr.py --host $ROLE restore --item $it --version latest --yes"
  done
  echo "    （A10 沒有金鑰會被拒絕 → 依 docs/runbook/assistant_dr.md「token 遺失」重新發）"
  check "git -C $LOOP_DIR rev-parse --abbrev-ref HEAD" "." "與 manifest items.A4.sources[0].git.branch 相同"
  check "git -C $LOOP_DIR rev-parse HEAD" "^[0-9a-f]{40}" "與 manifest items.A4.sources[0].git.sha 相同"
fi

if want 7; then hdr "7. 從快照載入知識庫（A6，不重新 embedding）"
  run "還原 loop.sqlite" "python3 $DR/assistdr.py --host $ROLE restore --item A6 --version latest --yes"
  run "還原題庫 / 成績 / 版本目錄（A2）" "python3 $DR/assistdr.py --host $ROLE restore --item A2 --version latest --yes"
  check "python3 -c \"import sqlite3;print(sqlite3.connect('$KB').execute('pragma integrity_check').fetchone()[0])\"" "^ok\$" "ok"
fi

if want 8; then hdr "8. 回歸考試"
  echo "  ▶ 非生產時間啟動 Loop + vLLM：bash $REPO/scripts/deploy/setup_loop_mode.sh"
  echo "  ▶ 執行 assist_dr.json 的 hooks.regression_exam.kb（{path} = releases/kb/current）"
  echo "  ✔ 預期：最後一行 {\"score\": S, \"holdout\": H}，S、H ≥ releases/kb/.assistdr_state.json 中 current 的分數"
  echo "    （考試要載入大模型，與生產互斥，所以這步只印不自動執行）"
fi

if want 9; then hdr "9. 加回 Control 位址清單 + 每日備援"
  echo "  ▶ 上位 PC Control appsettings.json：IpSpark / Agents 指到這台（IP 沒變就不用改）"
  run "第一次快照並推送" "python3 $DR/assistdr.py --host $ROLE snapshot && python3 $DR/assistdr.py --host $ROLE push --to all"
  echo "  ▶ 依 tools/assist_dr/README.md 安裝 systemd user timer（人工確認後做）"
  check "ssh $DOWNGRAB 'python3 Addis/cf-aoi/tools/assist_dr/assistdr.py --host DownGrab verify'" "全部一致" "全部一致 ✓"
  check "systemctl --user list-timers 'assist-dr*' --no-legend | wc -l" "^2\$" "2"
  echo "  ✔ Control「系統狀態」頁 Spark 節點綠燈"
fi

echo
if [ $YES = 0 ]; then echo "（dry-run：以上都沒有執行。逐步加 --step N --yes 執行）"
elif [ $FAILED = 1 ]; then echo "✗ 有步驟或驗證失敗，修好再往下"; exit 1
else echo "✓ 完成"; fi
