# CCD 編號起點不一致（0 起算 vs 1 起算）— 調查與建議修法

> 2026-12-05 調查，**只調查、未改 code**。對象：Control / grab / ip / tools 所有用到 CCD 編號的地方。

## 結論（先看這段）

- **線上實際用的是 1 起算**：Camera n = DeviceUserID `CCDnn` = Grab `cam_id` n = IP `camId` n = 配方資料夾 `IPnn`（兩位數）= 輸出夾 `CCDnn_*`。
  2026-09-18 起的規則（`docs/6cam_setup_runbook.md`：CCD01→192.168.5.1 … CCD37→.37），`tools/cam_align/provision.py`、
  裝機設定（`MachineSetupModel` / `SetupPlanner`，不變式 15）、自動調整（`AutotuneViewModel` 1..N、`autotune_engine.py` 的 `IPnn_Origin`）都照這套。
- **還停在 0 起算的是「相機工作台 / 系統設定」這條舊路徑**：`array_topology.example.json`（CCD00–CCD36、`recipe_partition` IP0–IP36）、
  `SystemSettingsViewModel.CamIdForSlot`（cam_id = 拓樸索引）、`docs/CLAUDE.md` §2 文字（37 槽 CCD00–CCD36）。
- 另外有一個**跟起點無關、但更嚴重的格式不一致**：工作台存配方用 `recipe_partition` 的 `IP5`（不補 0），生產 LOAD_RECIPE 只認 `IP05`（`^IP(\d{2})$`）。
  而 `IP0` 是全部相機共用的預設配方。

## 1. 兩套編號各在哪裡

### 1 起算（線上規則）

| 位置 | 內容 |
|---|---|
| `tools/cam_align/provision.py` | 名稱 `CCDnn`「1 開頭；grab 以此決定 cam_id = nn」，IP 尾碼 = nn |
| `grab/src/cam_manager.cpp` `parse_ccd_name` | DeviceUserID `CCDnn` → `cam_id = nn`（兩位數字，**00 也接受**，本身不限起點）|
| `grab/cam_map.example.json` | `cam_id 1 / CCD01`、`cam_id 2 / CCD02` |
| `control/src/Models/MachineSetupModel.cs` | `CameraSlot.Camera` 1..55、`CcdName = CCD{Camera:00}`、`IsUpper(cam) => 1..UpperCount` |
| `control/src/Services/SetupPlanner.cs` | 快速分配 / rdma_dest_map / 負載，全用 Camera 1..55 |
| `control/src/ViewModels/SetupViewModel.cs` | 綁定寫 `CCD{BindCamera:00}`、IP `192.168.5.nn` |
| `control/src/ViewModels/AutotuneViewModel.cs` | `for i = 1..CcdCount`、`AtCcdItem.Id = IP{cam:00}` |
| `control/src/Services/RecipeService.cs` | 每台配方 `<配方>/IPnn/`（nn = camId 兩位數）→ LOAD_RECIPE `cam_recipes`（不變式 14）|
| `control/src/Models/AutotuneModels.cs` | `mark_IP{camId:00}.png` |
| `ip/src/control_server.cpp` | `cam_recipes` / `cam_goldens` key = camId，log 用 `IP%02d` |
| IP 輸出 | panel 名 `CCD%02u_%06llu`（camId 直接帶入）|
| `tools/autotune/autotune_engine.py` | `IP(\d{2})_Origin\d{6}`，舊機資料 IP01 起 |
| `control/src/Controllers/UpstreamWiring.cs`、`PanelHealth.cs`、`IssueService.cs`、`DegradeService.cs` | 一律 `CCD{cam:00}`，cam = Grab/IP 回報的 camId（跟著實際相機走，**本身不假設起點**）|

### 0 起算（舊路徑，與線上不一致）

| 位置 | 內容 |
|---|---|
| `control/src/config/array_topology.example.json` | 37 槽 CCD00–CCD36，`recipe_partition` IP0–IP36（不補 0）|
| `control/src/ViewModels/SystemSettingsViewModel.cs:270` `CamIdForSlot` | cam_id = 該槽在拓樸的**索引**（註解寫明依賴「CCD00..CCD36 / IP0..IP36 剛好等於 CCD 編號」）|
| `control/src/ViewModels/CameraWorkbenchViewModel.cs`、`SingleCcdSetupViewModel.cs` | `RecipeStore.SelectedIp = slot.RecipePartition` → 存到 `<配方>/IP5/…` |
| `grab/cam_config.json`、`cam_config.example.json` | 曝光 / 增益以 cam_id 0..6 列（2026-09-17 以前的 4 台 = CCD00–03 留下來的）|
| `grab/src/cam_manager.cpp` 無身分時的退回 | 列舉順序 0..N-1（只在沒有 cam_map 且相機都沒 UserID 時）|
| `docs/CLAUDE.md` §2、`docs/STATUS.md`、`docs/grab_程式完整說明.md` | 文字仍寫 CCD00–CCD36 / CCD00–03（歷史紀錄）|
| `control/src/Services/OfflineReviewService.cs` | 檢測複判預設 `camId = 0`（沒有 IP00 → 用預設配方，目前無害）|

## 2. 不一致會造成的具體錯誤

以線上 37 台 = CCD01–CCD37 為例：

1. **工作台改的每台配方，生產不會用（最嚴重）**：工作台選 CCD05 槽 → 存到 `<配方>/IP5/RecipeInfo.xml`；
   生產 `LoadCamRecipeXmls` 只認 `IP\d{2}` → 讀 `IP05`。人員在工作台調好的閾值 / 對位 Mark **完全沒送到 IP**，畫面也不會報錯。
2. **工作台選 CCD00 槽會改到全部相機的預設配方**：CCD00 的 `recipe_partition = IP0` = 共用預設。以為只改一台，實際 37 台一起變。
3. **CCD37 在工作台 / 系統設定看不到**：拓樸只到 CCD36。CCD37 綁不了、沒有槽位卡，系統設定的「已就位」少一台。
4. **CCD00 永遠是「離線」**：拓樸宣告了 CCD00，實機沒有這台 → 系統設定 KPI 永遠多 1 台離線，負載估算 `EstBatchMs` 少算 CCD37、多算一個不存在的 CCD00（用預設 ms）。
5. **若有人把 array_topology 改成 CCD01–CCD37（但沒改 `CamIdForSlot`）**：CCD01 的索引是 0 → `SET_CAM_MAP` 寫 `cam_id 0 / CCD01`。
   Grab 以 DeviceUserID 為準會印「與 cam_map 不一致」警告，但只靠 cam_map（相機沒 UserID）的那幾台會變成 **cam_id 差 1**：
   曝光 / 增益、`IPnn` 配方、輸出夾、未檢清單、自動調整每台實測 ms 全部對到隔壁台。
6. **cam_config.json 的 cam_id 0 是死資料**：CCD01–CCD06 用 cam_id 1–6 的值、0 那筆沒人用；新增 CCD07 以後沒有列 → 走預設曝光。目前不會錯，但看檔案的人會以為 0 是第一台。
7. **自動調整 → 裝機設定的每台 ms**：目前沒有程式把自動調整實測寫回 `CameraSlot.MsPerFrame`（只有 selftest 在寫），兩邊都是 1 起算、照名稱對，**現在不會對錯台**。
   等寫回功能做出來時，要用 camId（= Camera n）對，不能用拓樸索引或清單位置。
   （旁註：`AutotuneViewModel` 把 CCD 平分給 Spark 用 `(i-1)*節點數/N`，不是讀 `machine_setup.json` 的 Spark 分配；裝機 ② 改成平衡分配後，自動調整跑的台可能不在它的 Spark 上。這不是起點問題，另案。）

## 3. 建議修法

原則：**全系統統一 1 起算，編號以「名稱 CCDnn 的數字」為準，不再用清單索引推 cam_id。** `recipe_partition` 統一為 `IPnn` 兩位數，`IP0` 保留給共用預設。

| # | 檔案 | 改法 | 風險 |
|---|---|---|---|
| 1 | `control/src/config/array_topology.example.json` | 改成 CCD01–CCD37，`recipe_partition` 改 `IP01`–`IP37` | 低（模板）|
| 2 | `control/src/ViewModels/SystemSettingsViewModel.cs` `CamIdForSlot` | 改成解析 `slot.CcdId` 的數字（同 `MsForSlot` 的作法，或抽成共用 `CcdName.TryParse`）；解析不到就拒絕綁定，不要回 0 | 中：影響 SET_CAM_MAP，要補 selftest（`camera` / `binding`）|
| 3 | `control/src/Models/ArrayTopologyModel.cs` | 載入時檢查：`ccd_id` 必須 `CCDnn`、`recipe_partition` 必須 `IPnn` 且數字相同；不合就在畫面報錯（呼應 code review C4/C5）。可加「舊格式自動換算」：`IPn` → `IP0n` | 中 |
| 4 | `CameraWorkbenchViewModel` / `SingleCcdSetupViewModel` | 存配方時改走 `RecipeService.SaveCamRecipeXml(camId)`（跟自動調整同一條），不要直接拿 `recipe_partition` 當資料夾名；工作台不能選到 `IP0` | 中：工作台存檔路徑改了，要驗證 Step 3 對位存 Mark、Step 5 複製參數 |
| 5 | `grab/cam_config.example.json` | 改 cam_id 1 起；實機的 `cam_config.json` 看下方遷移 | 低 |
| 6 | `docs/CLAUDE.md` §2、`control/CLAUDE.md` 不變式 15 | 寫清楚「1 起算、IPnn 兩位數、IP0 = 共用預設」，並列進不變式 | 無 |

不用改：grab `parse_ccd_name`、IP 端 camId 處理、`RecipeService` 的 `IPnn`、裝機設定、自動調整、上位機回報——這些本來就照實際 camId。

### 要不要遷移既有設定檔

| 檔案 | 在哪 | 要不要遷移 |
|---|---|---|
| `control/src/config/array_topology.json`（本機檔，不版控）| Control 機器（Windows 上位 PC）| **要**：若存在且是 CCD00–36，改成 CCD01–37。建議做 #3 的自動換算 + 一次性提示，而不是靜默改檔 |
| `<RecipeDir>/<配方>/IP1`…`IP36`（工作台存出來的）| Control 配方資料夾 | **要先盤點**：有的話內容是人員調過的參數，搬到 `IP01`…（若 `IP0n` 已有自動調整的結果，先比對再決定誰為準，不可直接覆蓋）。`IP0` 不動 |
| `grab/cam_config.json` | 各 Grab 主機 | 可選：刪掉 cam_id 0 那筆、補 7..37；不改也不會錯 |
| `grab/cam_map.json` | 各 Grab 主機 | 檢查 cam_id 與 ccd_id 數字一致即可（現行相機都有 DeviceUserID，以 UserID 為準）|
| `config/machine_setup.json` | Control | 不用（本來 1 起算）|

### 週一實機前的最低限度

週一（2026-12-07）驗證若不碰相機工作台：**不需要先改**，生產路徑（裝機設定 → 自動調整 → CF_LOAD_RECIPE → IP）全是 1 起算。
但要提醒人員：**每台配方只用「自動調整 → 套用」寫；先不要用相機工作台存單台配方**（存了不生效，選到 CCD00 會改到共用預設）。
