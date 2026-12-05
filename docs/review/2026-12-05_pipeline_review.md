# 2026-12-05 取像 → 運算 → 結果 管線審查（只讀）

三份子審查 + DownGrab 抽查。標記：【碼】程式碼證實、【文】文件聲稱、【推】推論。行號以 commit 0c89545 / 1c558c9 為準。

## 0. 觸發方式（Addis 說明）
感測器偵測玻璃 → 上位機送 `CF_GRAB_START` → Control `Task.WhenAll` 同時發給兩台 Grab（`control/src/Controllers/UpstreamWiring.cs:86-90`）→ 每台 Grab `start_all` 逐台開執行緒 `StartGrabbing`（`grab/src/cam_manager.cpp:447-452`）→ 相機 free-run（`TriggerMode=Off`，`grab/src/cam_pylon.cpp:87-91`；eBUS `AcquisitionMode=Continuous`，`cam_ebus.cpp:433`），每台收滿 63 張自動停。
- 啟動時間差：只量過 2 台 1.45–1.72 ms【文】`docs/grab_程式完整說明.md:46,484`；37/55 台未量。IP 以玻璃前緣對位吸收；餘裕取決於感測器到相機線的距離。
- 無跨相機 / 跨主機時間戳比對；`ptpTimestampNs=0`（`grab/src/rdma_sender.cpp:92`）。
- 行頻預設 12000 Hz = 96 mm/s ÷ 8 µm（`grab/CLAUDE.md` 不變式 11）；若 102 mm/s 則 8.5 µm/line、每張 42.5 mm（與 L8B 速度待定同一題）。

## 1. Grab 背壓
- pylon `MaxNumBuffer=16`（`cam_pylon.cpp:267`）、eBUS 16 PvBuffer（`cam_ebus.cpp:467`）。
- `frame_cb` 在取像執行緒同步：CRC（鎖外）→ `send_mtx` → memcpy → `poll_one`（`grab/src/main.cpp:500-528`）。37 台共用一條 QP。
- 吞吐：需求 37/0.392 ≈ 94 張/s；8 緒模擬實測 41.5 張/s（`docs/grab_程式完整說明.md:489`）→【推】單一 QP 序列化是瓶頸。
- 下游慢 → `poll_one` 卡 → 取像執行緒卡 → 驅動緩衝滿 → BlockID 缺口計入 `stitch_dropped`。
- **掉一張後 slice 編號全部錯位**：`slice_seq` 依送出順序（`main.cpp:506`），收滿依 `grabbed` 計。
- pylon 收不到圖不判故障（2 s 逾時後繼續等，`cam_pylon.cpp:277-278`）；eBUS 有 10 s 判故障（`cam_ebus.cpp:611`）。Grab 忽略 `timeout_ms`。

## 2. RDMA
- `poll_one` busy-poll 無逾時、RNR 無限重試（`grab/src/rdma_common.h:190-202`，已知 B5）→ Spark 卡住會拖住整台 Grab；GRAB_STOP join 也卡。
- 斷線後每張靜默丟棄、不重連（`rdma_sender.cpp:100-104`，已知 B2 / P0-7「上線前必修」）；計入 `send_failed`。
- armed 狀態下 GRAB_START 不檢查 RDMA 是否還連著；IP 重啟後要 Control 重新 ARM 才連回。
- 斷線瞬間在途最多 4 張已算 sent（`rdma_sender.cpp:145`）。
- 收端任何 WC error → 整個 IP 程式退出由 systemd 重啟（`ip/src/rdma_source.cpp:135-151`，已知 I10）。
- 無自動備援；`AltRdmaDest` 只在手動降級（`control/src/Services/DegradeService.cs`）。

## 3. Spark 緩衝
- RDMA slot 4 格 × 41 MB（`ip/src/main.cpp:182`）；FrameQueue = 2 × slots = 8 格（`main.cpp:2410-2416`）；對位暫存 32 張。合計約 13 張在 IP 端 + Grab 端約 5 張。
- 滿了一路阻塞回推，不覆寫不丟最新，最後在相機端掉張。
- 80%（27–28 台）：不丟張、片尾落後約 0.3 s。163%（單台扛 55 台）：1–2 s 填滿，一片約丟 450 張 → 單 Spark 降級物理上一定掉張。
- 收端 CRC 預設開，ARM 上每張耗時未量。

## 4. 超時與異常鏈
- 單張 > 60 s → 停回報健康 → systemd watchdog 重啟 → Control P10 重送配方。
- **整片超過節拍 30 s：無偵測**（文件說 Control 以 done 逾時判，程式沒有）。
- 對位等待 `align_cv.wait` 無逾時，且不在 BusyGuard 內（`ip/src/main.cpp:3141,3162`）。
- Control 心跳 IsBusy 時視為存活（`ConnectionManager.cs:164-171`，K2）→ 命令卡住時永遠不判離線。
- 缺陷爆量停算寫的是門檻值（預設 1000），P06 只看 ≥10000 → 停算不觸發 P06。
- ✅ 已修（1c558c9）：CF_GET_RESULT 讀到一半 IP 斷線回 null → 原本回 `OK||0`（假 PASS）；狀態查不到原本略過。現在回 ERR + P08、加 15 s 逾時、應出現卻無紀錄的相機列待確認。
- 仍待：PanelHealth 不比對 IP panel_report 的 panel 是否為這一片；IP 依設計在 Grab 斷線（每片結束 / CF_STOP）後退出重啟 → 記憶體裡的結果夾登記與 panel_report 清空【推】。

## 5. 行車紀錄
- IP：`_diag/<日期>.jsonl`、`incident_*.json`、每 200 張統計、LOAD_RECIPE 行含 panel_id；ResultInfo.json 的 panel_id 是 `CCDxx_序號` 不是上位機 panel_id（`main.cpp:2884`）。保留 `_diag` 180 天、結果 30 天。
- Grab：每片 panel_report 只在記憶體 / tmpfs，會被下一片覆蓋，不落地。
- Control：LogService 記憶體 1000 筆、異常卡 300 筆，都不落地；CF 命令成功時不記。
- 三邊串接只能靠 panel_id 字串 + 時間；Control（Windows）未納入對時。

## 建議修正順序（待 Addis 決定）
1. 【上線前必修】RDMA：`poll_one` 加逾時、斷線自動重連 / GRAB_START 前檢查連線（B2/B5）。
2. 【上線前必修】Grab 吞吐：37 台共用一條 QP 41.5 張/s < 94 張/s → 多 QP / 多執行緒送圖，或拆兩台 Spark 路由後重量。
3. slice 編號改用相機 BlockID / 時間推算位置，掉張不錯位。
4. 整片節拍逾時、對位等待逾時、K2 心跳（命令卡住時另計）。
5. 行車紀錄落地：Control log / 異常卡 / CF 命令進出寫檔；Grab 每片報告寫 `_diag`；ResultInfo 帶上位機 panel_id；Control 對時。
6. P06 也涵蓋停算；PanelHealth 比對 panel。
