# grab_flow 測試（ARM 失敗不留殘狀態 / ERR detail / panel_report）

驗證 `src/grab_flow.h`（grab/CLAUDE.md 不變式 14）：
- ARM 成功 → 重 ARM 失敗（RDMA / 台數不足 / open 失敗）→ `armed=false`、相機全關、RDMA 已斷 →
  GRAB_START **ERR**（舊碼回 OK 且 0 台取像）
- `armed=true` 但 0 台（舊 bug 的殘留狀態）→ GRAB_START 守門 ERR
- detail 的 kind / requested / available / missing（cam_map）/ failed / dest
- panel_report：sent / send_failed / stitch_dropped / faulted / done / complete、freeze 後仍回最後一片、
  新片歸零、多 thread 計數、stub 相機端到端收滿 3 張

用 b1 的 pylon stub（`PylonStub::devices` 腳本列舉、`fail_open` 指定序號 open 失敗）驅動真的
`CamManager::open_all`；RDMA 以 `ArmHooks` 注入。不需相機、不需 RDMA 對端。

```bash
g++ -std=c++17 -Wall -Wextra -pthread \
    -Igrab/test/b1_fault_containment/pylon_stub -Igrab/src \
    grab/test/grab_flow/grab_flow_test.cpp grab/src/cam_manager.cpp grab/src/cam_pylon.cpp -ldl \
    -o /tmp/grab_flow_test && /tmp/grab_flow_test
```

預期 `全數通過`、exit 0（2026-12-05，88 項）。

§4 降級運轉（不變式 15）：參數解析、6 台缺 CCD04（cam_map 知道）+ `disabled=[4]` → ARM OK 5 台、停用的台在線
不被 Open()（`PylonStub::opened`）、`cam_count` 覆蓋、未知 id 不扣台數、無身分不可停用、停到 0 台 ERR。
§5 `BgTask`/`StopTrace`：stop() 卡住時呼叫端有限等待並取得「卡在哪台哪一步」（8100 層級見 `../stop_busy/`）。
反向對照：把 `grab_flow::teardown` 的 `armed = false` 與 `prepare_start` 的 `check_ready` 拿掉 → 11 項 FAIL
（含「接著 GRAB_START → ERR（不可回 OK）」），確認測試抓得到原 bug。
**不涵蓋**：main.cpp 的真 RDMA connect、真相機開機例外字串、8100 實際 ERR 回應（CHECK_HEALTH 的
panel_report 已用 scratch 建置的 cfaoi_grab 實際連線確認）。
