# panel_log 測試（每片取像報告落地，問題清單 C1）

驗證 `src/grab_flow.h` 的 `PanelReport::take_record` + `append_panel_line`（grab/CLAUDE.md 不變式 17）：
- 沒開始過的片不記；同一片只記一次（done 之後的 GRAB_STOP 不重複）
- 收滿 done / GRAB_STOP 中途停 / 下一片 LOAD_RECIPE 換 panel 三種結束各寫一行
- 每行 JSON 含 panel_id、panel_hash（= FrameHeader `frame_panel_hash`）、start/end（ms + 本機時間字串）、
  last_frame、end_reason、done/complete，及每台 sent / grabbed / stitch_dropped / send_failed / faulted / error
- 相機故障字串含非法 UTF-8 也不丟例外；多層目錄自動建；`~` 展開成 `$HOME`
- 寫不進去（目錄位置是檔案 / 沒設目錄）→ 回 false + 原因，不丟例外

用假相機（直接塞進 `mgr.entries()`）；借 b1 的 pylon stub 讓 cam_manager.cpp 能編。不需相機、不需 RDMA。

```bash
g++ -std=c++17 -Wall -Wextra -pthread \
    -Igrab/test/b1_fault_containment/pylon_stub -Igrab/src \
    grab/test/panel_log/panel_log_test.cpp grab/src/cam_manager.cpp grab/src/cam_pylon.cpp -ldl \
    -o /tmp/panel_log_test && /tmp/panel_log_test
```

預期 `全數通過`、exit 0（2026-12-05，26 項）。

**不涵蓋**：main.cpp 的串接（持 state_mtx 時排佇列、狀態 thread 每秒在鎖外 flush、結束時補寫）只經編譯確認，
未用實機或 8100 端到端跑過。
