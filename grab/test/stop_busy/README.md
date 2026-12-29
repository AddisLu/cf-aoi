# stop_busy 測試（GRAB_STOP 卡住時 8100 不陪葬）

2026-12-05 eBUS 實機事故的 stub 重現：GRAB_STOP 的相機停止卡住 → 舊接線下 8100 thread 永久卡住、
所有命令（含 CHECK_HEALTH）無回應。這裡用**真的 `ControlServer`**（TCP、測試 port 18100–18899）+ stop() 會卡的假相機，
接線同 main.cpp（`grab_flow::BgTask` 背景停止 + `set_busy_check` + CHECK_HEALTH `try_lock_for` 快照）。

```bash
g++ -std=c++17 -Wall -Wextra -pthread \
    -Igrab/test/b1_fault_containment/pylon_stub -Igrab/src \
    grab/test/stop_busy/stop_busy_test.cpp grab/src/control_server.cpp grab/src/cam_manager.cpp grab/src/cam_pylon.cpp -ldl \
    -o /tmp/stop_busy_test && /tmp/stop_busy_test
```

預期 `全數通過`、exit 0（12 項）：GRAB_STOP 0.3s 逾時回 ERR 並指出「cam53（CCD53） stop()：<步驟>」、
CHECK_HEALTH 照答（上一份快照 + `busy`）、GRAB_ARM 回 `detail.kind=busy`、放行後 GRAB_STOP OK、命令恢復；
另驗 GRAB_ARM 帶 `cam_count` 時回應正確附上 `disabled_cams`/`required_cams`/`opened_cams`
（2026-12-19 UpGrab 實機：`merge_extra` 對已銷毀的暫存 json 迭代 → 8100 空轉不回、看門狗重啟；修正前本項 FAIL）。
**不涵蓋**：main.cpp 本身的接線（此處為同構的精簡版）、真 eBUS SDK 的卡住點（需實機）。
