# CF-AOI 軟體版號

2026-12-08 起，每個軟體都有自己的發行版號。

## 格式

`V.<元件>.<年>.<月>.<當月第幾版>`

- `V.Control.2026.12.01` 表示 Control 2026 年 12 月第一版。
- 同月第二次交付現場是 `.02`。
- 跨月從 `.01` 重新算，例如 `V.Control.2027.01.01`。
- 每個元件各自跳號。只改 Grab，就只跳 Grab 的版號。
- git 短碼保留，用來對到確切的 commit。畫面上兩個一起顯示，例如「V.Control.2026.12.01（5f94fbf）」。

## 目前版本

| 元件 | 版號 | 版號寫在哪 | 在哪裡看得到 |
|---|---|---|---|
| Control（上位機 Windows） | V.Control.2026.12.04 | `control/src/AppVersion.cs` | 視窗標題；系統狀態頁「Control 版本」 |
| Grab（上下Grab） | V.Grab.2026.12.02 | `shared/cfaoi_version.h` | 啟動第一行；8100 `CHECK_HEALTH` 的 `version` |
| IP（上下ip） | V.IP.2026.12.02 | `shared/cfaoi_version.h` | 啟動第一行；8200 `GET_STATUS` / `CHECK_HEALTH` 的 `version` |
| 節點代理（四台 Linux） | V.Agent.2026.12.01 | `tools/node_agent/cfaoi_agent.py` 的 `RELEASE` | 8300 `STATUS` 的 `release`；Control 系統狀態頁每台代理版本 |
| 溫度感測（上位機） | V.Sensors.2026.12.01 | `control/sensors/Program.cs` | `host_sensors.json` 的 `version` |

代理 STATUS 另外有 `repo_releases`：節點 repo 原始碼裡的 Grab / IP 版號。這是原始碼的版號；實際在跑的執行檔版號，要看 8100 / 8200 回的 `version`。兩個不一樣，代表原始碼更新了但執行檔還沒重編。

## 跳號流程

1. 改版號常數。
2. 改這張表。
3. commit 訊息開頭寫版號，例如 `V.Control.2026.12.02: …`。
4. 部署後到 Control 系統狀態頁確認每台版號。

## 版本紀錄

### V.Grab.2026.12.02（2026-12-08）

- cam_map.json 加「相機名稱對照」：每筆可以用 `user_id`（相機 DeviceUserID 原字串）取代 `mac`，把多模組一鍵取像寫的名稱（模組_序號，例 M4_6）對到 CCD 槽位（cam_id / ccd_id）。
- 身分優先序：相機名稱本身是 CCDnn > 名稱對照 > MAC 綁定 > 未綁定。名稱與 MAC 綁定衝突時以名稱為準並印 WARN。LIST_CAMERAS 的 `bind_source` 新增 `name`。
- 格式檢查：mac / user_id 二選一、名稱不可重複、已是 CCDnn 的名稱不可再列、cam_id 不可重複。
- Control 綁定畫面（SET_CAM_MAP）只送 MAC 條目時，原檔的名稱對照會保留，不會被整包覆蓋。
- 範本見 `grab/cam_map.example.json` 的 `_names`、`_example_names`。

### V.Control.2026.12.04（2026-12-08）

- 張數交叉比對：結果檢查時，除了 IP 幀標頭的總張數（total_slice），再拿 Control 設定的每片張數 `Grab.FramesPerPanel`（＝CF_GRAB_START 傳給 Grab 的 frames_per_panel）比一次。收到的比設定少 → 列待確認 P05，說明寫出標頭張數和設定張數。收到的比設定多只記 log（提醒設定可能沒跟著片型更新），不判不可信。設定為 0（連續模式）時不比。
- 原因：送端把標頭總張數寫錯時（12-08 實驗室 R3a：標頭寫 15，實際該 31），IP 會自己判完整，Control 原本抓不到。
- 配方（RecipeInfo.xml）裡沒有每片張數欄位，所以用 Control 設定的張數當基準。

### V.Control.2026.12.03（2026-12-08）

- 結果可信度檢查（PanelHealth）只採用這一片的 IP panel_report（比對 panel hash）。IP 每台只留最後一片的紀錄：這片沒送圖的台，原本會拿上一片的數字來判——上一片缺張 → 這片誤列待確認；上一片滿張 → 這片 0 張被當完整（假 PASS 風險）。現在上一片的紀錄不算，應有圖卻沒有這片紀錄的台列待確認「沒有任何收圖」。12-08 實驗室全流程測試發現。

### V.Control.2026.12.02（2026-12-08）

- 異常卡（P10 等）的機台名稱改用現場顯示名（appsettings Agents[].Label）：下ip 不再被標成「上排 IP（Spark）」。
- P10 自動重送配方：Control 啟動後還沒收過 CF_LOAD_RECIPE 時，註記改成「沒有配方可重送」，不再寫「已自動重送配方」。

### V.IP.2026.12.02（2026-12-08）

- 常駐收圖（rdma-process，斷線後等下一條連線）閒置時被 systemctl stop，結束碼從 4 改為 0。之前 systemd 會把正常停止記成 failed（上ip 換版時發現，起因 11ede23）。

### 2026.12.01（2026-12-08）

第一次訂版號。內容含 12 月第一週的全部修正：

- 24 小時健康燈號。
- 交換機光模組偵測。
- RDMA 修正。
- recipe / 設定原子寫入。
- 主機溫度、風扇、SATA SMART。
