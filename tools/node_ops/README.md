# node_ops — 四台節點共用的開啟 / 關閉 / 備份 / 還原

DownGrab、UpGrab、spark-02、spark-03 四台用同一套腳本，機台差異只放在 `~/cf-aoi/node.env`。
2026-12-16 從各機的 `~/cf-aoi/bin/` 收進 repo（之前只在機台上、沒有版控）。

| 檔案 | 用途 |
|---|---|
| `cfaoi-open.sh` | 開啟：確保 `cfaoi-agent` 在跑，再啟動本機主服務（`MAIN_UNIT`），顯示狀態與監聽埠 |
| `cfaoi-close.sh` | 關閉：只停本機主服務，`cfaoi-agent` 保持運作（Control 要靠它遠端再開啟） |
| `cfaoi-backup.sh` | 備份設定快照（保留 `KEEP` 份）並經區網 SSH 推一份到備份夥伴；`sudo ... --install` 裝設定變更觸發、唯讀 sudoers；**不裝定時排程**（機台都在 run 貨，定期備份改由 Control 經節點代理 8300 集中觸發，Addis 2026-12-09；舊版裝過的 `cfaoi-backup.timer` 會被停用） |
| `cfaoi-restore.sh` | 從快照還原 |
| `cfaoi-status.inc.sh` | 共用函式（被上面四支 source） |
| `node.env.downgrab.example` | DownGrab 的 `node.env` 範例（`ROLE` / `MAIN_UNIT` / `PORTS` / 備份路徑 / 備份夥伴） |
| `cfaoi-gui.sh` | 人員視窗版（2026-12-20）：開啟／關閉／備份不再跳終端機，轉圈小視窗＋結果視窗，明細收在「看明細」；關閉前先確認。沒有 zenity／桌面時退回原腳本 |
| `desktop/` | 桌面捷徑：開啟 / 關閉 / 備份走 `cfaoi-gui.sh`（`Terminal=false`）；還原要輸入 sudo 密碼、看差異，維持終端機（`Terminal=true`） |

## 部署到一台節點

```bash
mkdir -p ~/cf-aoi/bin
cp tools/node_ops/cfaoi-*.sh ~/cf-aoi/bin/ && chmod +x ~/cf-aoi/bin/cfaoi-*.sh
cp tools/node_ops/node.env.downgrab.example ~/cf-aoi/node.env   # 依機台改 ROLE / MAIN_UNIT / PORTS / PEER_*
cp tools/node_ops/desktop/*.desktop ~/桌面/ && gio set ~/桌面/cfaoi-*.desktop metadata::trusted true
sudo ~/cf-aoi/bin/cfaoi-backup.sh --install                     # 設定變更觸發（不裝每日 timer；舊的會停用）
```

注意：systemd 單元 `cfaoi-backup*.service` 直接執行 `~/cf-aoi/bin/cfaoi-backup.sh`，所以機台上要放在這個位置（不是直接跑 repo 裡的檔）。
改了這裡的腳本，要再複製到各機的 `~/cf-aoi/bin/`。

2026-12-16：repo 原本收的是 DownGrab 的舊版 `cfaoi-backup.sh`（還會裝每日 03:00 timer），改成 UpGrab 已照 12-09 決定更新過的版本，桌面捷徑也換成有 Comment / Categories 的 UpGrab 版。**DownGrab、spark-02、spark-03 要重新複製 `cfaoi-backup.sh` 到 `~/cf-aoi/bin/` 並跑一次 `sudo ~/cf-aoi/bin/cfaoi-backup.sh --install`，才會停掉舊的 03:00 排程。**
