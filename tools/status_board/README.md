# CF-AOI 本機狀態畫面（Grab / IP 共用）

Grab 與 IP 是背景程式，機台前的人看不出「有沒有開、有沒有在動、出了什麼錯」。
這個畫面每秒更新一次，只顯示、不操作。

```
cfaoi_grab ──每秒──▶ /dev/shm/cfaoi/grab_status.json ─┐
cfaoi_ip   ──每秒──▶ /dev/shm/cfaoi/ip_status.json   ─┼─▶ cfaoi_status.py（:8310）─▶ 瀏覽器
pgrep / systemctl / shared/error_codes.json ──────────┘
```

**為什麼不直接問 8100 / 8200**：那兩個埠一次只服務一條連線，Control 連著時畫面問不到。
所以改成程式自己寫狀態檔（tmpfs，先寫暫存檔再 rename）。

## 使用
- 桌面圖示「CF-AOI 狀態」或 `scripts/launchers/Status-Linux.sh`（視窗最大化）。
- **Grab 登入後自動全螢幕常駐**（2026-12-09）：把 `tools/status_board/cfaoi-status-autostart.desktop`
  複製到 `~/.config/autostart/cfaoi-status.desktop`（取代舊的）。它用 `CFAOI_STATUS_KIOSK=1` 開全螢幕；Alt+F4 關閉，
  桌面圖示可再開。
- 畫面內容：程式狀態、**Control 連線**、**IP 主機**（問 IP 那台的節點代理 8300，看 IP 程式在不在跑）、
  RDMA → IP、相機、異常，以及**機台狀況**（本機節點代理 HEALTH：溫度、記憶體、硬碟、網卡、RDMA、時間同步…，
  全部正常只顯示一行綠，有注意 / 異常逐項列出）。
- Control 那台也能看：瀏覽器開 `http://<Grab 或 Spark 的位址>:8310/`。
- 除錯：`python3 tools/status_board/cfaoi_status.py --once`（印一次 JSON）。

## 顏色
| 顏色 | 意思 |
|---|---|
| 綠 | 取像中／收圖運算中 |
| 藍 | 已預熱等觸發、本片收滿 |
| 灰 | 待命（相機未開） |
| 黃 | 有警告（例：Control 沒連線、有掉幀） |
| 紅（閃） | 故障：程式沒開、沒回應、命令卡住、相機中斷、RDMA 斷線 |

錯誤代碼與處置見 `shared/error_codes.json`（G = Grab、I = IP）。

## 狀態檔欄位
Grab（`grab/src/main.cpp` 的 status_thread）：`state`（IDLE/ARMED/GRABBING/DONE/FAULT/STOPPED）、
`control_client`、`rdma_connected`、`panel_id`、`cams`/`running`/`grabbed`/`dropped`/`sent_frames`/`sent_bytes`/`faulted`、
`cams_detail[]`（每台 cam_id/ccd_id/running/grabbed/dropped/faulted/fault）、`active[]`（目前成立的異常：code/level/msg）、
`last_cmd`、`last_error`、`busy_ms`（命令佔住狀態鎖的時間；> 15 秒畫面判「命令卡住」）、`pid`、`ts_ms`、`started_ms`。

IP（**尚未實作**，畫面目前只顯示程式是否在執行 + I003）：請寫 `ip_status.json`，欄位比照：
`role:"ip"`、`pid`、`ts_ms`、`started_ms`、`state`（LISTENING/RECEIVING/FAULT/STOPPED）、`mode`、`recipe`、`panel_id`、
`control_client`、`grab_connected`、`recv_ok`、`recv_err`、`proc_avg_ms`、`proc_max_ms`、`queue`、`queue_cap`、
`backpressure`、`defects`、`active[]`、`last_cmd`、`last_error`。有哪個欄位畫面就顯示哪個。

## 已驗證 / 未驗證（2026-12-03）
- 已驗證：新版 cfaoi_grab 待命狀態的狀態檔、LOAD_RECIPE 後 panel_id / last_cmd 更新、正常結束寫 STOPPED、
  畫面判讀（待命 + G310）、程式不在時 G001、無狀態檔時 G002。
- 未驗證：取像中／故障／命令卡住時的實際畫面、37 台相機格的排版、IP 端。
