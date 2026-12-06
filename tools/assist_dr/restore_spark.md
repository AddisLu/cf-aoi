# 新 Spark 復原 runbook

情境：spark-03（主服務）或 spark-02（熱備）硬體壞掉、整台換新或重灌，要把它恢復成原本的角色。
另一台 Spark（下稱 **對機**）還活著時，大檔（vLLM 映像、模型權重、bge-m3）從對機經 177/178 直連複製；
小檔（Loop、設定、知識庫、題庫、env）從 assistdr 快照還原，**知識庫直接載入快照，不重新 embedding**。

搭配腳本：`tools/assist_dr/restore_spark.sh`（**預設 dry-run，只印指令與驗證方式**；加 `--yes` 才執行，`--step N` 只做第 N 步）。

```bash
bash tools/assist_dr/restore_spark.sh --role spark-03 --peer spark-02            # 看完整計畫
bash tools/assist_dr/restore_spark.sh --role spark-03 --peer spark-02 --step 4   # 只看第 4 步
bash tools/assist_dr/restore_spark.sh --role spark-03 --peer spark-02 --step 4 --yes   # 真的做第 4 步
```

> 腳本裡標 `TODO` 的變數（映像名、權重路徑、177/178 位址）必須先在腳本開頭或環境變數填好，
> 否則該步會直接停下來，不會猜。

## 角色對照（plant.json / appsettings.json）

| 項目 | spark-03（主服務，下排） | spark-02（熱備，上排） | 來源 |
|---|---|---|---|
| RDMA 對 Grab | 192.168.17.1/24 ↔ DownGrab 192.168.17.2 | 192.168.3.1/24 ↔ UpGrab 192.168.3.2 | plant.json hosts[].nics[use=rdma] |
| Spark↔Spark 177 | TODO | TODO | 見下方「位址不一致」 |
| Spark↔Spark 178 | TODO | TODO | 同上 |
| 控制網 / Control IP 節點 | 控制網 192.168.10.12（RJ45 `enP7s7`）；Control 節點名 TODO | `IpSpark` 192.168.3.1:8200 | control/src/appsettings.json、docs/CLAUDE.md §2 |
| 節點代理 | :8300 | 192.168.3.1:8300 | appsettings.json `Agents` |

**位址不一致（待確認）**：`tools/plant/plant.json` 寫 177/178 為 `.12 ↔ .13`；
`scripts/deploy/fix_spark_link.sh` 寫主 Spark `.11`、第二台 `.12`。復原前先在對機 `ip -br addr | grep 17[78]` 看實際值。

## 開始前

- [ ] 對機活著：`ping -c2 <對機>` 有回應，且 `docker image ls` 看得到 vLLM 映像。
- [ ] DownGrab（或 UpGrab）上有最新快照：在 DownGrab 跑 `tools/assist_dr/assistdr.py verify`，
      `spark-03：最新 <ID>（N 小時前）` N < 36。
- [ ] A10 解密金鑰在手（`~/.config/assist_dr/secret.key`，從密封備份取得）；沒有金鑰 → 第 6 步的 token 要重新發。
- [ ] 生產停線或已切到另一台（復原期間這台不跑貨）。

---

## 1. DGX OS 基本設定

做什麼：主機名、時區、使用者 `user`、ssh 服務、從對機複製 `~/.ssh/authorized_keys`（讓 DownGrab / 對機能免密碼登入）。
FAB 沒有對外網路，不跑 apt upgrade。

```bash
sudo hostnamectl set-hostname spark-03
sudo timedatectl set-timezone Asia/Taipei
sudo systemctl enable --now ssh
scp user@<對機>:.ssh/authorized_keys ~/.ssh/authorized_keys && chmod 600 ~/.ssh/authorized_keys
```

| 驗證指令 | 預期輸出 |
|---|---|
| `hostnamectl --static` | `spark-03` |
| `timedatectl show -p Timezone --value` | `Asia/Taipei` |
| `systemctl is-active ssh` | `active` |
| `nvidia-smi -L` | 一行 `GPU 0: NVIDIA GB10 …` |
| `ssh -o BatchMode=yes user@<DownGrab> true; echo $?`（在本機） | `0` |

## 2. 網路（依 tools/plant/plant.json）

做什麼：RDMA 埠（接 Grab）、Spark↔Spark 177/178 直連、控制網。MTU 9000、無閘道。
177/178 直接用 repo 內現成腳本（先看再套用）。

```bash
# RDMA 埠（spark-03 範例；spark-02 改 192.168.3.1/24）
sudo nmcli con add type ethernet ifname enp1s0f0np0 con-name rdma-grab \
     ipv4.method manual ipv4.addresses 192.168.17.1/24 ipv6.method disabled 802-3-ethernet.mtu 9000
sudo nmcli con up rdma-grab
bash scripts/deploy/fix_spark_link.sh          # 只看
bash scripts/deploy/fix_spark_link.sh --apply  # 確認後套用
```

| 驗證指令 | 預期輸出 |
|---|---|
| `ip -br addr show enp1s0f0np0` | `UP  192.168.17.1/24`（spark-02：`192.168.3.1/24`） |
| `ip link show enp1s0f0np0 \| grep -o 'mtu [0-9]*'` | `mtu 9000` |
| `ping -c3 -M do -s 8972 192.168.17.2` | `3 received`（巨型封包通 = MTU 兩端一致） |
| `ping -c3 <對機 177 位址>` | `3 received` |
| `ping -c3 <對機 178 位址>` | `3 received` |
| 在 DownGrab：`python3 tools/plant/plantctl.py check --layer grab` | 回傳碼 0、無差異 |

## 3. IP 程式與服務

做什麼：取得 cf-aoi repo（從 DownGrab rsync，FAB 無 GitHub）、建置 IP、裝 systemd 服務。

```bash
rsync -a --exclude build/ user@<DownGrab>:Addis/cf-aoi/ ~/Addis/cf-aoi/
cd ~/Addis/cf-aoi && cmake -S ip -B ip/build -DCMAKE_BUILD_TYPE=Release && cmake --build ip/build -j
bash scripts/deploy/install_linux_services.sh ip
```

| 驗證指令 | 預期輸出 |
|---|---|
| `git -C ~/Addis/cf-aoi rev-parse --short HEAD` | 與 DownGrab 上相同 |
| `systemctl is-active cfaoi-ip-offline`（或生產時 `cfaoi-ip-production`） | `active` |
| `systemctl is-active cfaoi-agent` | `active` |
| `ss -ltn \| grep -E ':(8200\|8300)\b'` | 兩行 LISTEN（IP 8200、代理 8300） |

## 4. docker 與 vLLM 映像（從對機 docker save / load）

做什麼：經 177 直連串流 `docker save`，不落地。映像名填在腳本 `VLLM_IMAGE`。

```bash
ssh user@<對機 177> "docker save $VLLM_IMAGE" | docker load
git -C ~/Addis clone user@<DownGrab>:Addis/spark-vllm-docker   # 或 rsync，啟動腳本在這
```

| 驗證指令 | 預期輸出 |
|---|---|
| `docker info --format '{{.ServerVersion}}'` | 版本字串（docker 正常） |
| `docker image inspect --format '{{.Id}}' $VLLM_IMAGE` | **與對機同一指令的輸出完全相同**（sha256:…） |
| `docker run --rm --gpus all $VLLM_IMAGE nvidia-smi -L` | 看到 GPU |

## 5. 模型權重（經 177/178 直連 rsync）

做什麼：權重與 bge-m3 從對機複製（數十 GB，走 200G 直連，不走控制網）。路徑填在腳本 `WEIGHTS_DIR`、`BGE_DIR`。

```bash
rsync -a --info=progress2 user@<對機 177>:$WEIGHTS_DIR/ $WEIGHTS_DIR/
rsync -a --info=progress2 user@<對機 178>:$BGE_DIR/ $BGE_DIR/
```

| 驗證指令 | 預期輸出 |
|---|---|
| `tools/assist_dr/assistdr.py --host spark-03 inventory --json`，看 A7 / A8 的 `sha256` | 與對機同一指令輸出相同 |
| 在 DownGrab：`tools/assist_dr/assistdr.py verify`（新機跑過 snapshot + push 後） | 沒有 A7/A8 的「不一致」 |

## 6. Loop 分支與設定（A4 / A5 / A10）

做什麼：從快照還原 Loop 程式（含 git 分支）、設定 / lookup / router、代理程式 env（需金鑰）。

```bash
cd ~/Addis/cf-aoi/tools/assist_dr
cp <從 DownGrab 拿的> assist_dr.json
./assistdr.py --host spark-03 pull --from DownGrab --all            # 把 DownGrab 保管的 spark-03 快照拉回來
./assistdr.py --host spark-03 restore --item A4 --version latest    # dry-run 看清單
./assistdr.py --host spark-03 restore --item A4 --version latest --yes
./assistdr.py --host spark-03 restore --item A5 --version latest --yes
./assistdr.py --host spark-03 restore --item A10 --version latest --yes   # 沒金鑰會拒絕 → token 重新發
```

| 驗證指令 | 預期輸出 |
|---|---|
| restore 輸出 | 每個路徑 `✓ … sha256 相符` |
| `git -C ~/Addis/LoopEngineering-rag rev-parse HEAD` | 等於 manifest `items.A4.sources[0].git.sha` |
| `git -C ~/Addis/LoopEngineering-rag status --porcelain \| wc -l` | 與快照當時一致（manifest `git.dirty`） |
| `ls -l <A10 的 .env>` | 存在、權限 `-rw-------` |

## 7. 從快照載入知識庫（A6，不重新 embedding）

做什麼：直接還原 `loop.sqlite`（含向量）。快照用 SQLite online backup 產生，可直接用。

```bash
./assistdr.py --host spark-03 restore --item A6 --version latest --yes
./assistdr.py --host spark-03 restore --item A2 --version latest --yes   # 題庫 / 成績 / 知識庫版本目錄
```

| 驗證指令 | 預期輸出 |
|---|---|
| restore 輸出 | `✓ ~/cfaoi_train/le_clean/data/loop.sqlite sha256 相符` |
| `python3 -c "import sqlite3;print(sqlite3.connect('$HOME/cfaoi_train/le_clean/data/loop.sqlite').execute('pragma integrity_check').fetchone()[0])"` | `ok` |
| `ls ~/cfaoi_train/le_clean/releases/kb/current` 指向的版本 | 與對機 / 快照前相同 |

## 8. 回歸考試

做什麼：用設定檔 `hooks.regression_exam.kb` 跑一次（600 題抽 120 + 60 題保留集），分數要與上一次紀錄相同或更高。

```bash
bash scripts/deploy/setup_loop_mode.sh        # 啟用 Loop + vLLM（非生產時間）
<hooks.regression_exam.kb 的指令，{path} 換成 current 版本目錄>
```

| 驗證指令 | 預期輸出 |
|---|---|
| 考試最後一行 | `{"score": S, "holdout": H}`，S、H ≥ `releases/kb/.assistdr_state.json` 裡 current 的分數 |

## 9. 加回 Control 位址清單

做什麼：上位 PC 的 Control `appsettings.json` 確認 `IpSpark`、`Agents` 指到這台（IP 沒變就不用改）；
DownGrab 的 assist_dr.json `hosts.spark-03.dest` 確認可連，並在新機裝每日 timer。

| 驗證指令 | 預期輸出 |
|---|---|
| Control「系統狀態」頁 | Spark 節點綠燈 |
| 新機：`./assistdr.py snapshot && ./assistdr.py push --to all` | `快照完成`、push 無錯 |
| DownGrab：`./assistdr.py verify` | `全部一致 ✓` |
| 新機：`systemctl --user list-timers 'assist-dr*'` | 03:30、05:00 兩個 |

完成後在 docs/runbook/assistant_dr.md 的演練紀錄表記一筆（日期、實際耗時、卡住的地方）。
