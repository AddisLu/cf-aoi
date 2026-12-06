# assist_dr — 維運小助手備援與復原

目標：任何一台（spark-03 / spark-02 / DownGrab / UpGrab / 上位 PC）掛掉，小助手的資料（A1–A13）都還在、能還原；
壞掉的更新（知識庫 / Loop / 模型）先被回歸考試擋下，上線後出事也能一鍵退回。

- 故障情境處理與演練：[docs/runbook/assistant_dr.md](../../docs/runbook/assistant_dr.md)
- 新 Spark 復原：[restore_spark.md](restore_spark.md)（腳本 `restore_spark.sh`，預設 dry-run）
- 完整方案：第二大腦「02 專案/CF-AOI/CF-AOI 維運小助手備援與復原方案.md」

## 檔案

| 檔案 | 用途 |
|---|---|
| `assistdr.py` | 主程式（Python 3 標準庫 + rsync/ssh/openssl 或 age） |
| `assist_dr.example.json` | 設定範本；複製成 `assist_dr.json`（已 gitignore）後改 |
| `systemd/` | user timer 範本：03:30 snapshot + push + prune、05:00 verify |
| `test_assistdr.py` | 離線測試（暫存目錄模擬兩台主機，不連 ssh） |

## 常用指令

```bash
cd ~/Addis/cf-aoi/tools/assist_dr
cp assist_dr.example.json assist_dr.json        # 第一次；把 TODO 填掉

./assistdr.py inventory                         # 本機 A1–A13 路徑、大小、sha256（--no-hash 較快）
./assistdr.py snapshot                          # 打包成 BACKUP_ROOT/<本機>/snapshots/<日期-時間>_<gitsha>/
./assistdr.py push --to all                     # 推到 push_to 清單（rsync over ssh，不帶 --delete）
./assistdr.py pull --from spark-03              # 把 spark-03 的快照拉回本機
./assistdr.py verify                            # 缺的 / 不一致的 / 超過 36 小時的
./assistdr.py prune                             # 預設 dry-run；確認後 prune --yes
./assistdr.py promote --kb 20261206             # 回歸考試通過才切 current
./assistdr.py rollback --kb                     # current 退回上一版
./assistdr.py restore --item A6 --version 20261205       # dry-run，列出會覆寫什麼
./assistdr.py restore --item A6 --version 20261205 --yes # 真的還原（舊內容先移到 BACKUP_ROOT/restore_trash）
```

本機名稱預設依 hostname 對 `hosts.<名稱>.hostnames`；對不上時加 `--host DownGrab`。

## 快照格式

```
BACKUP_ROOT/
  <主機>/snapshots/<YYYYMMDD-HHMMSS>_<gitsha>/
     manifest.json          每項的來源路徑、tree sha256、封存檔 sha256、git 分支/SHA
     items/A6/A6.tar.gz
     items/A10/A10.tar.gz.enc   機密只有加密檔
  restore_trash/            restore --yes 覆寫前的舊內容（人工確認後再清）
  restore_staging/          還原時的暫存；A13 指令輸出（nmcli 等）放這裡供人工參考
```

- `mode: archive`（預設）：打包成 tar.gz。`sqlite: true` 的檔用 SQLite online backup 取一致副本，服務不用停。
- `mode: reference`：A7/A8/A9 這種幾十 GB 的大檔只記 sha256，內容靠兩台 Spark 互相保有、177/178 直連複製；
  `verify` 會比 spark-02 / spark-03 是否一致，`restore` 會拒絕並指向 restore_spark.md。
- 路徑含 `TODO` 一律跳過並警告；跳過的項目寫在 manifest 的 `skipped`，`verify` 會回報「缺」。

## 機密（A10）

- token / .env 只以加密檔離開本機；明文只在 `/tmp` 下權限 700 的暫存目錄存在數秒，結束即刪。
- 預設 `openssl enc -aes-256-cbc -pbkdf2`，金鑰檔 `~/.config/assist_dr/secret.key`（`chmod 600`，**不進 git**）。
  改用 age：`encryption.method=age`，加密端放 `recipients_file`，解密端放 `identity_file`。
- 沒有金鑰 → 跳過 A10 並警告，不會退回明文。
- `push` 前會掃描快照：機密項目未加密、或出現 `.env`/`*.key`/`*token*` 之類檔名 → 整個拒絕推送。
- 金鑰本身要另外保管（例如印出密封、或放 Addis 的密碼管理器）；**金鑰遺失 = A10 備份全部作廢**，見 runbook「token 遺失」。

## 版本把關（promote / rollback）

`components.<kb|loop|model>.releases_dir/<版本>/` 放候選版，`current` 是指向版本的 symlink。

1. `promote --kb <版本>` 執行 `hooks.regression_exam.kb`（600 題抽 120 題 + 60 題保留集），
   最後一行輸出 `{"score": 0.91, "holdout": 0.88}`。
2. 抽考分數 **且** 保留集分數都不低於目前版才切換；否則拒絕（exit 2），結果記在 `releases_dir/.assistdr_state.json`。
3. `live_link` 有設時，同時把服務實際讀的路徑（必須已是 symlink）指過去；它若是實體檔會拒絕，不會覆寫。
4. `rollback --kb` 指回上一版；可連續退。

## 安裝每日排程（systemd user timer）

> 只是範本與說明；**這個 repo 不會自動安裝或啟用**。每台機器由人確認後手動做。

前置：
1. `assist_dr.json` 已填好，`./assistdr.py inventory` 看起來正確。
2. 本機到 `push_to` 每台都能免密碼 ssh（`ssh -o BatchMode=yes <dest 主機> true` 成功）；
   對方 `BACKUP_ROOT` 目錄已建立。
3. 有 A10 的主機放好加密金鑰並 `chmod 600`。
4. 手動跑一次：`./assistdr.py snapshot && ./assistdr.py push --to all && ./assistdr.py verify`。

安裝（每台各做一次，不需要 sudo）：

```bash
mkdir -p ~/.config/systemd/user
cp ~/Addis/cf-aoi/tools/assist_dr/systemd/assist-dr*.{service,timer} ~/.config/systemd/user/
# repo 不在 ~/Addis/cf-aoi 的話，先改 .service 裡的路徑
systemctl --user daemon-reload
systemctl --user enable --now assist-dr.timer assist-dr-verify.timer
systemctl --user list-timers 'assist-dr*'      # 預期看到 03:30 與 05:00 兩個 NEXT
```

沒登入也要跑（Spark / Grab 通常沒人登入）：需要 linger。
`loginctl show-user $USER -p Linger` 為 `Linger=no` 時，請 Addis 手動執行 `sudo loginctl enable-linger $USER`。

驗證與日常查看：

```bash
systemctl --user start assist-dr.service            # 立刻跑一次
journalctl --user -u assist-dr -u assist-dr-verify --since today
systemctl --user --failed                           # verify 有問題會出現在這
```

停用：`systemctl --user disable --now assist-dr.timer assist-dr-verify.timer`。

上位 PC（Windows）不跑 assistdr：由 DownGrab 把 `docs/html` 離線手冊複製過去（方式待定，見設定檔 `hosts.上位PC.dest`）。

## 測試

```bash
python3 tools/assist_dr/test_assistdr.py -v
```
