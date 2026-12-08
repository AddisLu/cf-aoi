# cam_config_io 測試（cam_config.json 安全讀寫，2026-12-08 盤點 F6）

驗證 `src/cam_config_io.h`：
- 寫：tmp → fsync → rename，沒有殘留 `.tmp`；目前的檔讀得懂才存成 `.bak`（壞檔不會蓋掉好備份）
- 讀：寫到一半（截斷）/ 正式檔不見 → 用 `.bak` 並還原，壞檔留 `.corrupt-時間`；兩者都壞 → `Corrupt`
- `set_cam` 同值回 false（ARM 不再每台每次寫檔）；`find_cam` 欄位型別錯不丟例外

```bash
g++ -std=c++17 -Wall -Wextra -Igrab/src grab/test/cam_config_io/cam_config_io_test.cpp -o /tmp/cam_config_io_test && /tmp/cam_config_io_test
```

（需要 nlohmann/json 在系統 include 路徑，與 cfaoi_grab 相同。）預期 `全數通過`、exit 0。

**main.cpp 串接**（ARM 讀一次、損毀且無備份 → 不套用曝光 / 增益、不覆寫；有變才寫一次）只經編譯確認，
未用實機跑過 —— 部署前在 Grab 上 `cmake --build` 並跑一次 ARM 看 log。
