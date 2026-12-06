# 維運小助手 故障處理與演練 runbook

對應第二大腦「02 專案/CF-AOI/CF-AOI 維運小助手備援與復原方案.md」第 6 節（故障情境）與第 7 節（演練）。
工具：`tools/assist_dr/assistdr.py`（說明見 [tools/assist_dr/README.md](../../tools/assist_dr/README.md)）；
新 Spark 復原：[tools/assist_dr/restore_spark.md](../../tools/assist_dr/restore_spark.md)。

> RTO 為依本工具與現有網路估算的值，**以方案第 6 節的目標為準**；演練後把實測值填回第 7 節紀錄表，差太多就改這裡。

## 0. 保管位置與資料流

| 主機 | 角色 | 自己產生的項目 | 保管別台的副本 |
|---|---|---|---|
| DownGrab | 主檔 | A1 vault、A3 手冊盤點、A10（DownGrab 端）、A11 Control 安裝包、A12 案例庫、A13 生產狀態 | spark-03、spark-02、UpGrab |
| spark-03 | 主服務 | A2 題庫成績、A4 Loop、A5 Loop 設定、A6 知識庫、A7/A8/A9（reference）、A10、A12（Loop 端） | — |
| spark-02 | 熱備 | A7/A8/A9（reference，與 spark-03 對帳） | spark-03、DownGrab |
| UpGrab | 第三份 | A13（UpGrab 端） | DownGrab、spark-03、spark-02 |
| 上位 PC | 離線網頁手冊 | — | A3 的 html（手動 / 排程複製） |

每天 03:30 各台 `snapshot → push --to all → prune --yes`；05:00 `verify`（sha256 manifest 對帳、> 36 小時算過期）。
保留：最近 14 天每天一份、8 週每週一份、至少留最新 3 份。

共用檢查指令（下文以「verify」簡稱）：

```bash
cd ~/Addis/cf-aoi/tools/assist_dr && ./assistdr.py verify          # 全部一致 ✓ → 回傳 0
journalctl --user -u assist-dr -u assist-dr-verify --since yesterday
```

---

## 6. 故障情境

### 6.1 spark-03 掛了（主服務）

- **怎麼發現**：Control「系統狀態」Spark 節點紅燈；小助手沒回應；DownGrab 05:00 verify 報 `[連不到] spark-03`、隔天報 `[過期] spark-03`。
- **自動處理**：無自動切換（大模型與生產互斥，切換要人決定）。備援 timer 在其他台照常跑，spark-03 最後一份快照仍保存在 DownGrab / spark-02 / UpGrab。
- **人工復原**：
  1. 先讓小助手在 spark-02 上恢復服務（熱備已有相同映像與權重）：
     ```bash
     # 在 spark-02
     cd ~/Addis/cf-aoi/tools/assist_dr
     ./assistdr.py --host spark-02 pull --from DownGrab --all                 # 拿到 spark-03 最新快照
     ./assistdr.py --host spark-02 restore --item A4 --from-host spark-03 --version latest       # dry-run 先看
     ./assistdr.py --host spark-02 restore --item A4 --from-host spark-03 --version latest --yes
     ./assistdr.py --host spark-02 restore --item A5 --from-host spark-03 --version latest --yes
     ./assistdr.py --host spark-02 restore --item A6 --from-host spark-03 --version latest --yes
     ./assistdr.py --host spark-02 restore --item A10 --from-host spark-03 --version latest --yes  # 需金鑰
     ```
     單機 vLLM（不組 TP=2 叢集）載入模型後啟動 Loop；Control 機況助手指向 spark-02。
  2. spark-03 硬體修好或換新後依 restore_spark.md 九步復原，再把服務搬回。
- **驗證**：小助手回答一題已知題；`sqlite3 integrity_check` = ok；spark-02 跑一次回歸考試分數 ≥ 紀錄；DownGrab verify 不再報 spark-03 以外的問題。
- **預估 RTO**：小助手在 spark-02 恢復 1–2 小時；spark-03 本體依 restore_spark.md 4–8 小時（多數時間在權重複製）。

### 6.2 spark-02 掛了（熱備）

- **怎麼發現**：verify 報 `[連不到] spark-02`；大模型 TP=2 叢集起不來（177/178 ping 不到）。
- **自動處理**：無；spark-03 仍是主服務，spark-03 的快照仍推到 DownGrab / UpGrab（spark-02 只是其中一份）。
- **人工復原**：大模型暫改單機模式或較小模型；spark-02 依 restore_spark.md（`--role spark-02 --peer spark-03`）復原。
- **驗證**：`docker image inspect` ID 兩台相同；A7/A8 inventory sha256 兩台相同；verify 全部一致。
- **預估 RTO**：服務不中斷（降級）；spark-02 完整復原 4–8 小時。

### 6.3 兩台 Spark 都掛了

- **怎麼發現**：verify 同時報兩台連不到；Control 兩個 Spark 節點都紅。
- **自動處理**：無。A1–A6、A10–A13 的快照仍在 DownGrab 與 UpGrab；**A7/A8/A9（reference 模式）不在快照裡**。
- **人工復原**：
  1. 先確認大檔來源：任一台 Spark 磁碟還能讀 → 拆下或開機救權重；都不行 → 需從外部重新取得模型權重與 vLLM 映像（FAB 無外網，要帶媒體進廠）。
  2. 新 Spark 依 restore_spark.md 復原，第 4、5 步改從外部媒體載入。
  3. 生產端（IP）不依賴小助手，可先只恢復 IP 程式（restore_spark.md 第 1–3 步）讓產線先跑。
- **驗證**：restore_spark.md 每步驗證；回歸考試分數 ≥ 紀錄。
- **預估 RTO**：產線 IP 4 小時內；小助手 1–2 天（取決於權重來源）。
- **預防**：方案建議在 DownGrab 或外接碟保留一份權重 + `docker save` 映像（離線）；目前未實作，見 TODO。

### 6.4 DownGrab 掛了（主檔）

- **怎麼發現**：Control Grab（下排）紅燈；其他台 verify 報 `[連不到] DownGrab`，隔天報 `[過期] DownGrab`。
- **自動處理**：spark-03 / spark-02 的快照仍互推且推到 UpGrab；DownGrab 自己的項目最後一份在 spark-03、spark-02、UpGrab。
- **人工復原**：
  1. 新 DownGrab 裝好 OS、還原 cf-aoi repo（從 UpGrab 或 GitHub 鏡像）。
  2. 拿回 DownGrab 的項目：
     ```bash
     ./assistdr.py --host DownGrab pull --from UpGrab --all
     for it in A1 A3 A11 A12 A13; do ./assistdr.py --host DownGrab restore --item $it --version latest --yes; done
     ```
  3. A13 的 nmcli / ip 輸出在 `BACKUP_ROOT/restore_staging/*/cmd/`，照著重建網路；再 `plantctl check`。
- **驗證**：`plantctl check` 回傳 0；vault 建置腳本能重跑；verify 全部一致。
- **預估 RTO**：資料還原 1 小時；整機（含 Grab 相機網）4–8 小時。

### 6.5 上位 PC 掛了

- **怎麼發現**：操作員回報；Control 不能開。
- **自動處理**：無。離線網頁手冊與 Control 安裝包（A11）在 DownGrab 快照。
- **人工復原**：新 PC 裝 Control：`./assistdr.py --host DownGrab restore --item A11 --to ~/a11_restore --yes` 取安裝包與 appsettings；複製 docs/html 手冊。
- **驗證**：Control 連上 Grab / IP / 代理全部綠燈；手冊首頁能開。
- **預估 RTO**：1–2 小時。

### 6.6 知識庫被汙染（錯的資料寫進 loop.sqlite）

- **怎麼發現**：小助手回答明顯錯誤 / 引用不存在的案例；回歸考試分數掉；Addis 發現。
- **自動處理**：新知識庫版本必須經 `promote` 回歸考試；分數低於目前版即拒絕上線。
- **人工復原**：
  1. 停 Loop（`setup_loop_mode.sh` 的關閉流程）。
  2. 有版本管理時：`./assistdr.py rollback --kb`。
  3. 直接改到 live 檔時：找汙染前最後一份快照（manifest `created_at`）：
     ```bash
     ./assistdr.py restore --item A6 --version 20261205 --to ~/kb_check --yes   # 先還原到旁邊比對
     ./assistdr.py restore --item A6 --version 20261205 --yes                    # 確認後覆寫（舊檔進 restore_trash）
     ```
  4. 汙染期間新增的正確資料，從 restore_trash 的舊檔挑出來重新匯入（走 promote）。
- **驗證**：回歸考試 ≥ 汙染前分數；抽問汙染相關問題答案正確。
- **預估 RTO**：30 分鐘（不需重新 embedding）。

### 6.7 升級壞掉（知識庫 / Loop / 模型新版）

- **怎麼發現**：`promote` 回傳 2（考試不過，未上線）；或上線後才發現問題。
- **自動處理**：promote 先考試，抽考與保留集分數都 ≥ 目前版才切 `current`；不過就拒絕，紀錄在 `releases_dir/.assistdr_state.json`。
- **人工復原**：`./assistdr.py rollback --kb`（或 `--loop` / `--model`），重啟對應服務。
- **驗證**：`readlink releases_dir/current` 是上一版；回歸考試分數回到紀錄值。
- **預估 RTO**：5 分鐘 + 服務重啟。
- **注意**：`live_link`（服務實際讀的路徑）必須先手動轉成 symlink 才能一鍵切換；目前三個 components 的 live_link 都是 TODO。

### 6.8 小助手做錯動作（改錯設定、刪錯檔）

- **怎麼發現**：操作紀錄（A12）；生產異常；Control 告警。
- **自動處理**：每日快照保留生產狀態（A13：plant.json、cam_config、cam_map、配方、nmcli），可回到任一天。
- **人工復原**：
  1. 先看 A12 操作紀錄確認動了什麼。
  2. 設定檔類：`./assistdr.py --host DownGrab restore --item A13 --version <動作前那天> --to ~/a13_check --yes`，比對後再覆寫。
  3. 交換機 / 網路：照 A13 的 running-config、nmcli 輸出手動改回，再 `plantctl check`。
- **驗證**：`plantctl check` 回傳 0；Control 取像一片正常。
- **預估 RTO**：30 分鐘–2 小時。

### 6.9 磁碟故障

- **怎麼發現**：`verify` 報 `[不一致] 本機 … sha256 與 manifest 不符（檔案損毀？）`；`dmesg` I/O error；`smartctl` 警告。
- **自動處理**：verify 每天重算最新快照的 sha256；`verify --deep` 重算全部。restore 前一定先比 sha256，損毀就拒絕。
- **人工復原**：從其他台拉回好的副本：`./assistdr.py pull --from UpGrab --all`，再 `verify --deep`；整顆壞就換碟後依該主機情境（6.1–6.4）。
- **驗證**：`verify --deep` 全部一致。
- **預估 RTO**：資料面 1 小時；換碟依主機。

### 6.10 token 遺失（A10）

- **怎麼發現**：小助手 / 代理連不上（401）；restore A10 時報「沒有解密金鑰」。
- **自動處理**：A10 只以加密檔備份；沒有金鑰時 snapshot 跳過 A10 並警告，verify 會報 `缺 A10`。
- **人工復原**：
  1. 有加密金鑰：`./assistdr.py restore --item A10 --version latest --yes`。
  2. 金鑰也遺失：A10 所有備份作廢 → 重新發 token（Loop `LOOP_API_TOKEN`、代理 env），寫回 .env；產生新金鑰分發到各台（`chmod 600`），隔天確認 A10 重新進快照。
  3. 懷疑外洩：一律重新發 token 並廢掉舊的。
- **驗證**：代理 / Loop API 帶新 token 回 200；verify 不再報缺 A10。
- **預估 RTO**：有金鑰 10 分鐘；重發 1 小時。

---

## 7. 演練

### 7.1 演練清單（每季至少一輪；每次挑 2–3 項）

| # | 演練 | 做法（不碰生產） | 通過條件 |
|---|---|---|---|
| D1 | 每日備援有在跑 | 看 `systemctl --user list-timers 'assist-dr*'`、昨天 journal | 每台都有 03:30 / 05:00，verify 全部一致 |
| D2 | 單項還原（知識庫） | `restore --item A6 --version <3 天前> --to ~/drill_kb --yes` | sha256 相符、integrity_check = ok |
| D3 | 機密還原 | 在非原主機 `restore --item A10 --to ~/drill_env --yes`，看完即刪 | 解得開；沒有金鑰的主機被拒絕 |
| D4 | 損毀偵測 | 在副本主機複製一份快照到暫存目錄改壞 1 byte，對該目錄跑 verify（用 `--backup-root`） | 報「不一致」 |
| D5 | 過期偵測 | 停一台的 timer 兩天（或 `ASSISTDR_NOW` 模擬） | verify 報「過期」 |
| D6 | 升級把關 | 放一個故意變差的 KB 候選版跑 `promote` | 被拒絕，current 不變 |
| D7 | 一鍵回退 | `promote` 一個好的候選版後 `rollback --kb` | current 回到原版、服務正常 |
| D8 | spark-03 掛 → spark-02 接手 | 非生產時間把 spark-03 Loop 停掉，照 6.1 步驟 1 在 spark-02 恢復 | 小助手可答題、考試分數 ≥ 紀錄 |
| D9 | 新 Spark 復原（紙上） | `restore_spark.sh --role spark-03 --peer spark-02` dry-run 逐步對照實機 | 每步指令與路徑都正確、無 TODO |
| D10 | DownGrab 資料從 UpGrab 回來 | 在 UpGrab `restore --from-host DownGrab --item A13 --to ~/drill_a13 --yes` | plant.json 與 DownGrab 現行版相同 |

### 7.2 演練紀錄表

| 日期 | 演練 # | 執行人 | 實際耗時 | 結果（通過 / 失敗） | 發現的問題 | 後續處理 |
|---|---|---|---|---|---|---|
|  |  |  |  |  |  |  |
|  |  |  |  |  |  |  |
|  |  |  |  |  |  |  |

## 待確認（TODO）

- assist_dr.example.json 裡標 TODO 的路徑（A5、A7–A12 多數、各主機 ssh dest、components 的 releases_dir / live_link、考試 hook）。
- 177/178 直連位址：plant.json（.12↔.13）與 fix_spark_link.sh（.11/.12）不一致。
- A1 vault 目前在 `/tmp` 下的 scratchpad，重開機會被清 → 應搬到 `~/` 下的正式位置。
- 兩台 Spark 都掛時，大檔（A7–A9）沒有第三份 → 建議在 DownGrab 或外接碟留一份離線權重與 `docker save` 映像。
- 上位 PC 離線手冊的同步方式。
