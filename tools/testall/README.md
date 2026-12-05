# testall — CF-AOI 測試總入口

一台機器上「跑得起來的測試」一次跑完，輸出 **斷點 × 結果** 矩陣（Markdown + JSON）。

```bash
python3 tools/testall/cfaoi_test_all.py            # 全量
python3 tools/testall/cfaoi_test_all.py --quick    # 只跑預估 1 分鐘內的
python3 tools/testall/cfaoi_test_all.py --list     # 列出全部項目、這台能不能跑、原因（不執行）
python3 tools/testall/cfaoi_test_all.py --only RDMA,control:upstream   # 斷點名或項目名片段，逗號分隔
python3 tools/testall/cfaoi_test_all.py --out /tmp/r.md --jobs 2 --timeout 180
```

## 跑什麼

| 類別 | 來源 | 怎麼跑 |
|---|---|---|
| `control:<名稱>` | `control/src/Services/SelfTest*.cs` 的 `case "xxx":`（自動列出） | `dotnet CfAoiControl.dll --selftest <名稱>`（用 `control/src/bin/*/net8.0/` 最新的 build）。`heartbeat` 以 `auto` 跑；`fft` 用自產的週期影像 |
| `grab:<目錄>` | `grab/test/<目錄>/README.md` 的 g++ 一行編譯 | 編到 `~/.cache/cfaoi_testall/bin/` 再執行（pylon stub，不需相機） |
| `grab:print_routes` | `grab/build/cfaoi_grab` | `--rdma-dest-map` 好檔要印路由、壞檔要拒絕 |
| `ip:<x>_verify` | `ip/build*/` | 沒有 build 時：純 CPU 的 crc / coord 現編；要 OpenCV 的 align / edge / rules 有 OpenCV 開發檔才現編，否則 SKIP |
| `py:<路徑>` | `tools/**/test_*.py`（不含 `tools/archive`） | `python3 <檔>`；缺第三方套件 → SKIP（原因寫套件名） |

**排除**（列在報告、不影響結束碼）：要連正式機或實機的 `agents` / `autotune-live` / `issues-live`、要參數的 `parse` / `send` /
`recipe`、要相機的 `cam_align/test_live.py` / `test_multiframe.py`、要 sudo 的 `ebus_sim`、要 RDMA 對端的 `rdma_nslot_test`、
沒有 GPU 時的 `cfaoi_ip` 主程式。新的硬體測試在檔案裡單獨一行寫 `# testall: hardware` 就會被排除。

## 斷點

上位機協議、相機與交換機、Grab 取像、RDMA、IP 演算法、結果可信度、逾時、紀錄、降級、自動調整、node agent。
一項可以屬多個斷點（矩陣每個斷點各算一次）。分類表在 `cfaoi_test_all.py` 開頭（`CONTROL_BP` / `GRAB_BP` / `IP_VERIFY` / `PY_BP`）；
新測試沒列到 → 依目錄猜，猜不到標「未分類」，報告會提醒補表。

## 規則

- 每項上限 `--timeout`（預設 180 s）；逾時整個 process group 一起砍，算 **FAIL（逾時）**。
- 平行：同時數依機器（`HOST_JOBS`：DownGrab / UpGrab 4、Spark 2，其他 = 核心數 ÷ 4，1–4），Control 另限同時 3；
  會寫同一配方目錄的 Control 測試（store / recipemgmt）互斥。
- `--quick`：只跑預估 ≤ 60 s 的；預估值第一次用內建表，跑過後用 `~/.cache/cfaoi_testall/durations.json` 的實測值。
  被 `--quick` / `--only` 篩掉的列為「這次未跑」，不算 SKIP。
- 輸出：`--out`（檔名或目錄）；預設 `/srv/cfaoi/10_logs/<yyyyMMdd>/testall_<HHMMSS>.md` + 同名 `.json`，
  目錄不可寫退回 `~/cfaoi_logs/testall/`。FAIL 附最後 30 行輸出。
- 結束碼：**0** 全過、**1** 有 SKIP（沒有 FAIL）、**2** 有 FAIL。
- Control build 比 `SelfTest*.cs` 舊時，報告開頭會提醒（新加的 selftest 可能不認得 → 先 `dotnet build`）。

自身測試：`python3 tools/testall/test_cfaoi_test_all.py`（假測試命令驗分類、逾時、平行、矩陣輸出；< 15 s）。
