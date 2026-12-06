# 對照 C：設定類（LibAoiSetting / PrjAoiSettingEditor / Config）舊版 vs 新版

- 舊版：`/home/user/cf-aoi/Reference/PrjCfAoi/`（以下簡寫 `REF/`）
- 新版：`/home/user/Addis/cf-aoi`（main = bbb6355，以下簡寫 `NEW/`；`ctl/` = `NEW/control/src/`）
- 方法：逐檔讀舊版原始碼，再到新版原始碼核對（不只看文件）。只讀，沒有執行任何程式。

---

## 0. 先講最重要的發現：指定的三塊有兩塊是「死碼」

| 舊版專案 | 有沒有進 CF 建置鏈 | 證據 |
|---|---|---|
| `LibAoiSetting/` | **沒有**。不在 `PrjCfAoi.sln`，PrjCfAoi 和 PrjAoiSettingEditor 的 csproj 都沒引用它，也沒有任何 .cs 檔 `using LibAoiSetting`。內容是 Transfer AOI（uLED 巨量轉移）的舊程式：`Common.cs:31` `APP_NAME = "Transfer AOI"`、命令 `INIT_TSF/ALIGN_TSF…`（`Common.cs:70-103`）、`Recipe.cs` 全是 LED Pitch/RGB 排列 | `REF/PrjCfAoi.sln:6-32`（列出的專案沒有 LibAoiSetting）；`REF/PrjAoiSettingEditor/PrjAoiSettingEditor.csproj:208-223`（只引用 ClibCf / ClibMilNetHelper / LogRecorder / PrjCfAoi） |
| `Config/`（VB.NET，BootConfig / ParameterConfig） | **有編進去但沒被呼叫**。`PrjCfAoi.csproj:158` 有 ProjectReference，但全部 C# 程式找不到 `CONFIG.` 命名空間的任何使用。內容是 uLedInspAOI 的設定（預設路徑 `D:\uLedInspAOI\...`） | `REF/PrjCfAoi/PrjCfAoi.csproj:158`；`REF/Config/BootConfig/BootConfig.vb:10-87` |
| `PrjAoiSettingEditor/` | **有**，是 CF 真正用的設定編輯器。它編輯的是 `PrjCfAoi.Configuration`（`PrjCfAoi/Class/Configuration.cs`）、`ClibCf.ShareSetting`、`ClibCf.RecipeSetting`、`ClibCf.Recipe` | `REF/PrjAoiSettingEditor/frmAoiSettingEditor.cs:709-760,775-841` |

所以：

- CF 真正的「Configuration」是 **`REF/PrjCfAoi/Class/Configuration.cs`**（10 個欄位，加上 CamSetting 的 5 個欄位），不是 `LibAoiSetting/Configuration.cs`。兩份都逐欄列在下面：真的那份在表 1，死碼那份在表 6。
- `Config/` 底下**沒有任何 .ini**。只有 VB 類別（BootConfig、ParameterConfig）會序列化成 XML。舊版整個樹裡唯一的 ini 是 `x64/Debug/camera_settings.ini`，屬於 PrjCfAoi 的 frmBaslerCom，列在表 8。
- 6 月差距表有好幾項把 LibAoiSetting 當成 CF 舊功能來引用（#5、#22、#28、#34），需要更正，見第 11 節。

---

## 1. CF 真正的 Configuration（`REF/PrjCfAoi/Class/Configuration.cs`，存成 `D:\Cf_Aoi\Config\BootConfig.xml`，每台 IP-PC 各一份）

| # | 功能（白話） | 舊版位置 | 新版位置 | 狀態 | 差異說明 / 風險 | 建議 |
|---|---|---|---|---|---|---|
| C1 | RootFolderPath：根目錄 `D:\Cf_Aoi` | Configuration.cs:38-39 | `ctl/appsettings.json:37-42` Paths.RecipeDir/OutputDir/ImageDir；`ctl/Models/SystemConfigModel.cs:48-55` | ✅ | 新版拆成三個路徑。另外支援 `~` 展開（RecipeService.cs:29） | — |
| C2 | ImageSizeX：單張寬 8160 | Configuration.cs:41-42 | `ctl/Models/MachineSetupModel.cs:25` WidthPx=8192（只用來估頻寬）；`NEW/ip/config/default_zone.ini:4-` [Image] width=8192；IP 實際依收到的影像決定 | 🟡 | 沒有一個統一的「影像寬」設定：Control 的 ROI 位移夾在 0..8160（`ctl/ViewModels/ZoneParamEditorViewModel.cs:262`，照抄舊版寫死的 8160），但新相機是 8192 寬 → 右邊 32 px 框不到 | ROI 夾值改成讀實際影像寬或機台寬度 |
| C3 | ImageSizeY：單張高 5000 | Configuration.cs:44-45 | `MachineSetupModel.cs:24` RowsPerFrame=5000（裝機設定頁可改，SetupViewModel.cs:95-125）；`default_zone.ini` [Image] height | ✅ | 裝機設定頁可編，存在 machine_setup.json | — |
| C4 | FrameCnt：每片取幾張（40） | Configuration.cs:47-48 | `ctl/appsettings.json:33-35` Grab.FramesPerPanel=**0**；`SystemConfigModel.cs:30`；裝機設定頁算出 FramesPerPanel（MachineSetupModel.cs:31，例：63）但**只顯示，不寫回** Grab.FramesPerPanel | 🟡 | 生產用的是 appsettings 的 0（連續取像）。UpstreamWiring.cs:87-88 只發警告。裝機頁算出的張數和實際下發的張數是兩個來源 | 裝機設定「套用」時，把算出的 FramesPerPanel 寫進 appsettings Grab.FramesPerPanel，或者至少在主控台醒目提示「0 = 連續」 |
| C5 | ServerIp：IP 檢測程式位址 | Configuration.cs:52-53 | `appsettings.json:6-28` Nodes + ActiveIpNode；`SystemConfigModel.cs:60-61,84-85`；多台用 ExtraIpNodes（:78） | ✅ | 系統設定頁「連線設定」可以改 IP Host，但**不會存檔**（SystemSettingsViewModel.cs:162-164 已註明 K7），而且會把共用的 IpClient 改連到新位址 | 連線設定頁加「儲存」，或改成唯讀 |
| C6 | ServerPort：8787 | Configuration.cs:55-56 | 同 C5（IP 8200）；8787 改成 Control 對上位機的 UpstreamServer.ListenPort（appsettings.json:2-5） | ✅ | 角色倒過來了：舊版 IP-PC 自己聽 8787；新版由 Control 聽 8787。`SystemConfigModel.cs:21` 的預設值是 8000，沒有 appsettings 時會靜默聽 8000（K16） | 預設值改成 8787 |
| C7 | CamSettingList：每台相機一筆 | Configuration.cs:60-61 | `ctl/config/array_topology.example.json` + `ctl/Models/ArrayTopologyModel.cs:29-45`（CcdSlot）；`MachineSetupModel.cs:61-74`（CameraSlot）；`NEW/grab/cam_map.example.json`（MAC→CCD 綁定） | ✅ | 新版拆成三份檔（拓樸、裝機、Grab 綁定），由「裝機設定」和「相機工作台 ① 綁定」編輯 | — |
| C8 | CamSetting.CamEnable：停用某台相機 | Configuration.cs:13-14 | `SystemConfigModel.cs:35` Grab.BypassCcds（自動調整的「略過」寫入，AutotuneViewModel.cs:556-575）→ LOAD_RECIPE 帶 bypass_cams（IpClient.cs:97） | ✅ | 新版語意是「照收、不檢、回報上位」，比舊版「不開相機」清楚。UI 入口只在自動調整頁 | — |
| C9 | CamSetting.IpName：相機對應的配方分區（IP0…） | Configuration.cs:16-17 | `ArrayTopologyModel.cs:34` RecipePartition；`appsettings.json:36` RecipeIps | ✅ | — | — |
| C10 | CamSetting.DigitizerNumber：相機對應的擷取卡編號 | Configuration.cs:19-20 | `MachineSetupModel.cs:63` Camera(=cam_id)＋MAC 綁定（cam_map.json） | ⚪ | GigE 沒有擷取卡，改用 MAC 綁 cam_id | — |
| C11 | CamSetting.IndentLeft：影像左邊不可用的寬度（px） | Configuration.cs:22-23 | 無逐台設定。只有每個配方共用的 `RecipeSavingModel.BypassEdgeX`（ctl/Models/RecipeSavingModel.cs:37，左右對稱，而且沒有 UI）；IP 有 edge_fill（RecipeService.cs:111-125 DetectOptions.json，由自動調整寫） | 🟡 | 舊版每台相機可以分別設定左右內縮，新版不行。鏡頭暗角或機構遮擋的位置每台都不一樣時，只能靠縮 ROI | 確認現場是否還需要逐台內縮；需要的話放進 per-CCD 的 DetectOptions |
| C12 | CamSetting.IndentRight：影像右邊不可用的寬度 | Configuration.cs:25-26 | 同 C11 | 🟡 | 同 C11 | 同 C11 |
| C13 | CudaCnt：GPU 數（2） | Configuration.cs:63-64 | 無（每台 Spark 只有一顆 GB10；`default_zone.ini` [GPU] 只設 block 大小） | ⚪ | 硬體架構不同，不需要設定 | — |
| C14 | Config 的讀取與預設值：先讀 `D:\Cf_Aoi\Config\BootConfig.xml`，讀不到就讀程式目錄，再讀不到就用預設值並寫回 | frmCfAoi.cs:202-223 | `ctl/Services/ConfigLoader.cs:27-34`（appsettings.json，缺檔就用預設值，`optional:true`） | 🟡 | **風險**：ConfigLoader.ReadRoot 和 SaveShareSetting 解析 JSON 失敗時，會把 root 當成空物件，再整檔寫回（ConfigLoader.cs:73-76, 82-94）。只要有人在 appsettings.json 加了 `//` 註解（.NET Configuration 讀得進來，但 JsonNode.Parse 不接受），之後按一下「存原圖」開關或自動調整「套用」，**整個 appsettings.json 就只剩一個鍵**。舊版遇到壞檔會先備份成 .bak（frmAoiSettingEditor.cs:1093-1100） | 解析失敗時拒絕寫入並報錯，或先備份；寫入改成「寫暫存檔再改名」 |
| C15 | 設定編輯器一次編多台 IP-PC 的 Config（每個 ConfigFile 一頁），可單存或 Save All | frmAoiSettingEditor.cs:709-772, 995-1035 | 無對應。新版只有一份 appsettings.json（Control 端） | ⚪ | 新架構由 Control 集中管理，IP 端的參數經 LOAD_RECIPE 下發，不需要逐台編 Config | — |

## 2. ShareSetting（`REF/ClibCf/ShareSetting.cs`，網路共用的 `\\192.168.5.101\Cf_Aoi\ShareSetting.xml`，所有 IP-PC 共用）

| # | 功能 | 舊版位置 | 新版位置 | 狀態 | 差異 / 風險 | 建議 |
|---|---|---|---|---|---|---|
| S1 | TuningRecipe：空跑，不檢測 | ShareSetting.cs:177-178 | `ctl/Models/ShareSettingModel.cs:108`；`appsettings.json:47`；經 LOAD_RECIPE share_flags.tuning_recipe 送出（ShareSettingModel.cs:114-118，UpstreamWiring.cs:311） | 🟡 | 有送給 IP，但**沒有任何 UI 可以切換**，只能手改 appsettings | 確認新流程是否還需要；需要就加開關，不需要就標成 ⚪ 並移除 |
| S2 | SaveSourceImage：存原圖 | ShareSetting.cs:180-181 | `ShareSettingModel.cs:103`；自動調整頁「步驟 1 存原圖」開關（AutotuneView.axaml:166、AutotuneViewModel.cs:71-80），套用後可自動關（:616-619）；送 IP share_flags.save_source_image | ✅ | 唯一有 UI 的 ShareSetting 欄位 | — |
| S3 | SaveFullImage：存合圖 | ShareSetting.cs:183-184 | `ShareSettingModel.cs:109`（保留欄位，不送 IP，沒有 UI） | ⚪ | 新版沒有多張拼成整張的流程 | — |
| S4 | DebugAlgorithm：演算法除錯 | ShareSetting.cs:186-187 | `ShareSettingModel.cs:104`；只當作「檢測複判」頁「存全部缺陷小圖」的初值（Step1ViewModel.cs:43-44） | 🟡 | 舊版是全線的除錯開關，新版只影響離線複判，**沒有 UI 可改全域值**，也不送 IP | 視需要接到 IP 的 debug 輸出，或標 ⚪ |
| S5 | BypassAlignment：略過對位 | ShareSetting.cs:189-190 | `ShareSettingModel.cs:110`（保留，不送，沒有 UI）；改用每台配方的 AlignEnable | ⚪ | 對位改成每台各自開關（M_AlignRoi.AlignEnable） | — |
| S6 | AiRootPath：AI 設定根目錄 | ShareSetting.cs:192-193 | `ShareSettingModel.cs:105`（只有欄位，沒有任何程式讀它） | ⚪ | AI 後處理目前停用 | AI 啟用時再處理 |
| S7 | 編輯並存回 ShareSetting（編輯器的 ShareSetting 頁籤） | frmAoiSettingEditor.cs:775-797, 1036-1074 | `ctl/ViewModels/MainWindowViewModel.cs:96-104` 有 SaveShareSettingCommand，但**沒有任何 axaml 綁定它**（`grep ShareSetting` 在 Views 底下只找到 Autotune 的開關） | ❌ | 6 月表說「MainWindow ShareSetting 區 6 欄全在」，現在已不存在（導覽收斂改版時移除） | 系統設定頁加一個「共用旗標」小卡，或確認不需要後刪掉死指令 |

## 3. RecipeSetting（`REF/ClibCf/RecipeSetting.cs`，每個配方一份，放在第一台 PC 的配方資料夾根）

新版模型：`ctl/Models/RecipeSavingModel.cs`（XML 根 `RecipeSetting`，相容舊檔），讀寫在 `ctl/Services/RecipeService.cs:249-280`。
**重要**：新版現在**沒有任何 UI 可以編 RecipeSetting**（MainWindowViewModel.cs:106-112 的 SaveRecipeSettingCommand 沒有綁定，Views 底下找不到 RecipeSaving）。下表的「狀態」是指功能；每一項都另外缺 UI。

| # | 功能 | 舊版位置 | 新版位置 | 狀態 | 差異 / 風險 | 建議 |
|---|---|---|---|---|---|---|
| R1 | RecipeName | RecipeSetting.cs:13-14, 99 | RecipeSavingModel.cs:14；RecipeService.cs:271 自動帶入 | ✅ | — | — |
| R2 | MaxSaveDefectCount：NG 小圖最多存幾張（250） | :19-20 | :15；送 IP recipe_saving.max_save_defect_count（:52） | 🟡 | 功能有，UI 沒有 | 補 RecipeSetting 編輯卡 |
| R3 | MaxSaveAiOkCount：AI 改判 OK 小圖上限 | :22-23 | :16（只存檔，不送 IP） | ⚪ | AI 停用 | — |
| R4 | MaxSaveRuleOkCount：Rule 改判 OK 小圖上限 | :25-26 | :17（只存檔，不送） | 🟡 | 有 Rule 改判（R13），但「被改判 OK 的小圖」不存，也沒有上限 | 確認是否要保留改判 OK 的證據圖 |
| R5 | MaxDefectCountPass：NG 超過此數就不再檢 | :29-30 | :21（預設由 10000 改成 1000）；送 max_defect_count_pass | ✅ | 新版是「同台連續 3 張爆量 → 剩下的停算」，語意更嚴格 | — |
| R6 | SaveDefectWidth/Height：存小圖尺寸 64×64 | :32-36 | :26-27；送 save_defect_width/height | 🟡 | 只缺 UI | 同 R2 |
| R7 | AiDefectWidth/Height：AI 輸入尺寸 | :38-42 | :28-29（不送） | ⚪ | AI 停用 | — |
| R8 | SaveAiTrain：存 AI 訓練小圖 | :44-45 | :30（不送）；改由「缺陷分類」頁 T/P 標註（DefectSortViewModel.cs:286-287, 344） | 🟡 | 舊版是線上自動存，新版改成人工分類後匯出 | — |
| R9 | KernalFile / KernalValue：前處理 5×5 濾波核檔與正規化值 | :49-53 | :31-32（不送；IP 的 SmoothTimes 5×5 也還沒實作，ZoneParamEditorViewModel.cs:176） | ❌ | 演算法前處理缺，屬 6 月 #29 | 交給演算法對照組確認 |
| R10 | KernalFile2 / KernalValue2：3×3 濾波核 | :56-60 | :33-34（不送；IP 用內建 3×3） | 🟡 | 核心寫死，不能換核檔 | 同 R9 |
| R11 | BypassEdgeX/Y：影像邊緣 N px 內的缺陷丟掉 | :64-68 | :37-38；送 bypass_edge_x/y（:57-58） | 🟡 | 只缺 UI | 同 R2 |
| R12 | M_AiGroup（AiEnable / AiModelPath / OkAiScoreThreshold / AiMappingList） | :73-74；Recipe.cs:257-299 | 無 | ⚪ | AI 停用（6 月 #24） | AI 啟用時再做 |
| R13 | ImageRuleEnable / MeanLowThreshold / HdivWThreshold / NgSizeThreshold：Rule 改判 | :76-86 | :41-44；送 image_rule_*（:60-63） | 🟡 | 只缺 UI | 同 R2 |
| R14 | OfflineLoadImageFolder：離線讀圖資料夾 | :90-91 | 不在模型裡；「檢測複判」頁用「載入影像 / 從 IP 載入」（Step1ViewModel.cs:159-180）＋ appsettings Paths.ImageDir / RemoteImageDir | ⚪ | 改成每次手選 | — |
| R15 | （新增）CandWarnCount：候選點異常多的提醒門檻 | — | RecipeSavingModel.cs:25；UpstreamWiring.cs:253 | ✅（新功能） | — | — |
| R16 | 第一次列配方時自動補 RecipeSetting.xml（預設 AI 對照 OK/NG） | frmAoiSettingEditor.cs:226-260 | RecipeService.cs:253-267（缺檔回傳預設值，但不寫檔） | ✅ | — | — |

## 4. 設定編輯器主畫面（`REF/PrjAoiSettingEditor/frmAoiSettingEditor.cs`）

新版沒有獨立的設定編輯器。功能分散在：主控台的配方卡、相機工作台（含嵌入的 SingleCcdSetup → ZoneParamEditor 進階表）、自動調整、檢測複判、缺陷分類、系統設定、裝機設定。

| # | 功能 | 舊版位置 | 新版位置 | 狀態 | 差異 / 風險 | 建議 |
|---|---|---|---|---|---|---|
| E1 | 配方清單（所有 PC × 所有 IP 都有 RecipeInfo.xml 才列出，編號 001…） | :202-286 | `ctl/Services/RecipeStore.cs:113-`（RefreshNames）；主控台、檢測複判的配方下拉（MainWindow.axaml:311-312、Step1View.axaml:76） | ✅ | 新版不檢查「每個分區都齊」，缺的分區在 CF_LOAD_RECIPE 時才自動補預設（RecipeService.cs:286-305，UI 會顯示黃色警告） | — |
| E2 | 選配方 → 每台 IP 一頁 PropertyGrid 顯示整份 Recipe（ROI、IOI、對位） | :288-356, 938-969 | ZoneParamEditor 的 IP/CCD 下拉 + 參數表（`ctl/Views/ZoneParamEditorView.axaml:16-20`，但這個 View **沒有放進任何頁面**）；實際可用的入口是相機工作台 ④ 嵌入的 SingleCcdSetup（`ctl/Views/SingleCcdSetupView.axaml:127-170`，依選到的槽位切分區） | 🟡 | 一次只看一台，沒有「整份 XML 全欄位」的檢視 | — |
| E3 | Save：存目前這台 IP 的配方（先問確認） | :358-381, 1275-1312 | ZoneParamEditorViewModel.cs:312、SingleCcdSetupView.axaml:25「儲存配方」、主控台「儲存配方」 | ✅ | 新版存檔不先問確認 | — |
| E4 | Save All：所有 IP 一起存 | :440-470, 1382-1417 | `RecipeStore.cs:85` SaveToAllIps（**沒有 UI 按鈕**，只有 selftest 呼叫） | ❌ | 6 月 #33 寫「UI 鈕待 Mac 目視」，實際上沒有按鈕 | 跨相機的複製改用相機工作台 ⑤；SaveToAllIps 若不需要就刪掉 |
| E5 | SaveAs：整個配方資料夾複製成新名字 | :383-438 | 無 | ❌ | 6 月 #30。新配方只能靠上位機 LOAD_RECIPE 一個不存在的名字自動生成 | 加「另存新配方」（複製整個資料夾） |
| E6 | New Recipe：每台 IP 建預設 RecipeInfo.xml | :628-690 | RecipeService.cs:286-305 EnsureRecipeExists（只在 LOAD 時被動觸發） | 🟡 | 沒有主動「新增配方」的操作 | 同 E5 |
| E7 | Rename | :472-530（**沒有任何按鈕呼叫**） | 無 | ⚪ | 舊版本來就是死碼 | — |
| E8 | Delete：刪配方 → 搬到 `Delete\[名稱]_時間` 資料夾（軟刪除） | :582-626, 1370-1380 | `RecipeService.cs:192-199` DeleteRecipe 是**直接遞迴刪除**；而且**沒有 UI 按鈕** | ❌ | 若之後補按鈕，要沿用舊版的「搬到 Delete 夾」，不然誤刪無法救 | 補按鈕時改成軟刪除 |
| E9 | Align Recipe：以某台 IP 的配方覆蓋其他台（舊的先搬到 Delete 夾，寫 ReviseLog） | :532-580（**沒有任何按鈕呼叫**） | 相機工作台 ⑤ 套用（CameraWorkbenchViewModel.cs:344-380 → RecipeService.cs:228-246） | ⚪ | 舊版是死碼；新版有對應功能但不備份 | — |
| E10 | Open Folder：用檔案總管開配方 / Config 資料夾 | :692-707, 1454-1486 | `RecipeStore.cs:101` 只回傳路徑，**沒有 UI** | ❌ | 6 月 #33 寫有，其實沒有 | 低優先 |
| E11 | Reload：重讀配方 / Config / ShareSetting | :1314-1344 | 主控台 REFRESH（MainWindowViewModel.cs:305-311，只重掃清單）；切換配方會重載 | 🟡 | 沒有「放棄未存修改、重讀磁碟」 | 低優先 |
| E12 | 開啟 IP 參數編輯器（各別 ROI） | :1680-1715 | 見表 5 | 🟡 | — | — |
| E13 | 開啟全局參數表（Full View） | :1419-1452, 1717-1750 | 見表 5 F1 | ❌ | — | — |
| E14 | 複製產品參數到另一支產品 | :1752-1774 | 見表 5 P1 | ❌ | — | — |
| E15 | 缺陷導出（Sort Defect） | :1804-1825 | 缺陷分類頁 | 🟡 | 見表 5 D1 | — |
| E16 | 檢視缺陷（View Defect） | :1827-1847 | 見表 5 V1 | 🟡 | — | — |
| E17 | AI 模型管理 | :1865-1883 | 無 | ⚪ | AI 停用（#24） | — |
| E18 | CopyAiModel：把 .mod 複製到所有 AiFolder | :843-878 | 無 | ⚪ | AI 停用 | — |
| E19 | CopyProgFiles：把 exe/dll/xml 複製到所有 PC 的程式資料夾（佈版） | :880-921 | 無 UI。部署改用 git + build_release.sh；節點代理只能重啟或看狀態（`NEW/tools/node_agent/cfaoi_agent.py:2379-2397` 沒有佈版命令） | ⚪ | 新架構用版控部署 | — |
| E20 | 開啟編輯器設定（frmSetting：PropertyGrid 編 Setting.xml，關閉時問要不要存） | :1621-1678；frmSetting.cs:49-88 | 系統設定 → 連線設定（SystemSettingsView.axaml:23-50），**不能存檔** | 🟡 | 見 C5 | 同 C5 |
| E21 | 登入 / 登出：未登入時藏起 Save/SaveAs/New/Delete/SaveAll/參數編輯與整個右鍵選單 | :1488-1577；frmLogin.cs:51-71（密碼寫死 "1"/"1111"/"2"，等級沒有用到） | 無。新版只有 Ctrl+F 切換進階區（MainWindowViewModel.cs:126 ShowAdvanced） | ❌ | 現在任何操作員都能改配方、套用自動調整、重開節點、改網路設定。舊版的保護也很弱（寫死密碼），但至少擋住誤觸 | 至少加「工程模式」密碼，保護配方存檔、套用、網路變更、刪除等操作 |
| E22 | 登入失敗寫 ErrorLog | :1566-1569 | 無 | ❌ | 跟 E21 一起處理 | 同 E21 |
| E23 | 三個 log 通道（ReviseLog / ErrorLog / SysLog），寫到 `Log\Editor`，畫面兩個 RichTextBox 超過 1000 行就清掉 | Recording.cs:11-170；:1110-1116 | `ctl/Services/LogService.cs:20,48-50,71`（control_yyyyMMdd.log + cf_*.log + issues jsonl） | 🟡 | 沒有「配方修改紀錄」通道：舊版的 Align 會寫 ReviseLog；新版存配方只記路徑，不記改了哪些值 | 存配方時記錄改了哪些欄位（舊值 → 新值），方便追查 |
| E24 | 隱藏 console：Ctrl+Q 顯示（要登入）、Ctrl+W 隱藏 | :1776-1802 | 無（log 直接顯示在主控台 / 小助手） | ⚪ | — | — |
| E25 | 視窗大小記憶 | :1080-1082, 1849-1863；App.config AoiSettingEditorWidth/Height | 無 | ⚪ | 外觀偏好 | — |
| E26 | 只允許開一個實例，重複開時把舊視窗叫到前面 | Program.cs:21-83 | 無（`ctl/Program.cs`、`App.axaml.cs` 都沒有 mutex） | ❌ | 開兩個 Control 會搶 8787 埠，而且兩邊同時改同一份 appsettings / 配方 | 加單一實例鎖 |
| E27 | 以系統管理員身分執行時寫登錄 EnableLinkedConnections（讓提權程式也看得到網路磁碟 O:~T:） | Program.cs:27-40 | 無 | ⚪ | 新版不用對應網路磁碟 | — |
| E28 | 右鍵選單 9 項，未登入時全部停用 | :123-132, 1579-1595；Designer.cs:486-557 | 分散到各頁 | ⚪ | — | — |
| E29 | 主控台的 SAVE_CONFIG 按鈕 | （舊版 frmCfAoi，對應 Config 存檔） | `MainWindowViewModel.cs:296` **只寫一行 log「由系統設定頁管理」，什麼都不做**；但系統設定頁也不能存（C5） | ❌ | 按了看起來成功，其實什麼都沒存 | 改成真的存，或拿掉這個按鈕 |

## 5. 編輯器的子畫面

| # | 功能 | 舊版位置 | 新版位置 | 狀態 | 差異 / 風險 | 建議 |
|---|---|---|---|---|---|---|
| P0 | **IP 參數編輯器版面**：每台 IP 一個 GroupBox，裡面是 Roi_0..n 的勾選框；可「全選 / 全清本台」、「全選 / 全清所有 IP」 | frmIpParamEditor.cs:493-588, 232-266, 1029-1085 | ZoneParamEditorViewModel.cs:136-139（ROI 勾選只限**目前這台**）；SingleCcdSetupView.axaml:78-90 | 🟡 | **新版只能批次改「同一台 CCD 的多個 ROI」，不能一次勾多台 IP 的 ROI**。舊版的核心用法是「同一個參數一次改 4 台 IP」 | 跨台批次靠相機工作台 ⑤（但那是整份覆蓋，見 P5）；建議補「選參數 → 勾多台 → 只寫這幾個參數」 |
| P1 | 每個參數一個 Update 按鈕：把這個值寫到所有勾選的 ROI（每台 IP 讀檔、改、寫回）；勾「Update with Ask」時先列出參數和 ROI 讓人確認 | frmIpParamEditor.cs:45-136 | ZoneParamEditorViewModel.cs:281-292 UpdateParam + RequestApply 確認（:140 UpdateWithAsk、:330-331） | 🟡 | 只限本台；改的是記憶體，要另外按「儲存配方」才寫檔（舊版是直接寫檔） | — |
| P2 | 參數左邊的勾選框 + 「Update Chk Params」批次寫；沒勾就提示 | :678-787 | ZoneParamEditorViewModel.cs:294-310 | 🟡 | 同 P1 | — |
| P3 | 參數清單：SmoothTimes / SmoothTimes2 / Dark/Bright / Sobel 5 欄 / AlgorithmWay / Compare / WayCompare / Adjustment / PitchTime / ChooseAmount / PitchX/Y / SearchX/Y / EdgePass 2 欄 / Blob 7 欄 / ImagePreProc | Designer.cs:341-1675；Setting.cs:12-101 | ZoneParamEditorViewModel.cs:168-210（34 列，每列標明 IP 有沒有吃；另外新增 MeanLow / Multiscale / LSC 5 欄） | ✅ | 欄位全部都在。IP 沒有吃的欄位（Sobel、EdgePass、Blob 合併距離等）屬演算法缺口 #19/#29 | — |
| P4 | 右鍵點某台的某個 ROI → 把這個 ROI 的值載入編輯區（Region 顯示座標） | :268-315, 317-359 | SelectRoi（ZoneParamEditorViewModel.cs:224-240），同時在影像上框出 | ✅ | 新版另外可以直接在影像上拖框（RoiImageView） | — |
| P5 | Region：StartX/StartY/EndX/EndY **各自**加減 N（nud 步距），套用到所有勾選的 ROI（跨 IP）；X 夾在 0..8160 | :789-1027 | ShiftRoi：**整個框**上下左右平移（ZoneParamEditorViewModel.cs:245-264）；ApplyRoiRange 把框座標整個複製到勾選的 ROI（:267-279） | 🟡 | 新版不能只動單一邊（例如只把 EndY 加 10），而且只限本台；8160 寫死（見 C2） | 補「單邊調整」；夾值改用實際寬度 |
| P6 | 新增 / 刪除 DetectRoi、編 DetectIoiList（PropertyGrid 的集合編輯器） | frmAoiSettingEditor.cs:338-344（PropertyGrid 綁整份 Recipe） | **無**。全程式找不到 DetectRoiList.Add/Remove（只有缺 ROI 時補一個預設，RecipeStore.cs:66）；DetectIoi 沒有 UI | ❌ | 手動只能改既有 ROI 的框。多 ROI 只能由自動調整產生；IOI（興趣區存圖，#23 的 IP 端已 L3）沒有任何設定入口 | 補「新增 / 刪除 ROI」與 IOI 清單編輯 |
| P7 | 對位 Mark：AlignEnable / ReferX/Y / SearchW/H / PatternPath | Recipe.cs:227-255（PropertyGrid） | 相機工作台 ③（CameraWorkbenchView.axaml:208-224，CameraWorkbenchViewModel.cs:294-307）；SingleCcdSetupView.axaml:153-170 | ✅ | AlignResultSave 沒有 UI（RecipeModel.cs:135 有欄位） | — |
| F1 | **全局參數表**（frmIpParamFullView）：一列一台 IP（取該台的 ROI[0] 顯示），可直接在表格上改；有 BypassWrite 欄（勾了就不寫這台）；有輸入檢查（非數字擋掉、空白還原、DataError 還原）；「批次寫入」把某欄的值套到所有沒勾 Bypass 的列；Save 時寫回每台的**所有** ROI | frmIpParamFullView.cs:47-182, 184-290, 405-700 | 無。最接近的是相機工作台 ⑤（整份複製）和自動調整的總覽 | ❌ | 舊版工程師用這張表一眼比對 37 台的門檻是否一致，並且一次改。新版要逐台打開才看得到 | 做一張「各 CCD 參數總表」（唯讀比對 + 選欄批次寫） |
| F2 | Full View 視窗大小記憶 | App.config ParamFullViewWidth/Height | 無 | ⚪ | — | — |
| P8 | 複製產品參數到另一支產品（frmCopyRecipeParamToRecipe）：左選來源、右選目的，逐 PC 逐 IP 把來源 ROI[0] 的演算法參數套到目的**所有 ROI**；**刻意不複製** ROI 座標、PitchX/Y、三個 Merge 距離；檔案缺就列錯誤 | frmCopyRecipeParamToRecipe.cs:40-246 | `RecipeService.cs:202-221` CopyRecipeParams / ToMany（**整份 RecipeModel 覆蓋**，含 ROI 座標與對位）；**沒有 UI**（只有 selftest） | ❌ | 6 月 #7 寫 L2，但沒有 UI；而且語意不同：舊版保留目的配方的 ROI 和 Pitch，新版會整份蓋掉 | 補 UI 時要照舊版只複製演算法參數 |
| P9 | （新版）相機工作台 ⑤：同一配方內，把來源 CCD 的參數複製到其他 CCD，可選是否含曝光/增益、對位 Mark | — | CameraWorkbenchViewModel.cs:344-380；RecipeService.cs:228-246 | 🟡 | **風險 1**：CopyParamsToIps 會把 ROI 座標一起蓋過去。舊版的模型是「每台相機自己的本地 ROI」（6 月 #34），複製後每台的框都變成來源那台的位置。**風險 2**：曝光/增益只送給 `Connection.Grab`（GrabA），下排經 GrabB 的相機收不到。**風險 3**：讀的是磁碟上的檔案，畫面上沒存的修改不會被複製（K4） | 預設不複製 ROI 座標（另外加勾選）；曝光/增益依相機所屬的 Grab 送 |
| D1 | **缺陷導出**（frmSortDefect）：選日期 → Parse 列出資料夾 → 勾選或 SortAll → 把**所有 PC × 所有 IP** 的 `Defect*` 檔複製到 `輸出夾\時間_from日期\`（可依 ID 分子資料夾），在背景執行並寫 log；輸出夾記憶在 App.config | frmSortDefect.cs:97-282, 284-354 | DefectSortViewModel.cs:77-130：改成送 LIST_DEFECT_FOLDERS / SORT_DEFECTS 給 IP，在 IP 端就地歸檔 | 🟡 | **只問 ActiveIp 一台**（`_svc.Connection.Ip`）。55 台分到兩台 Spark 後（ExtraIpNodes），第二台的缺陷不會被列出也不會被歸檔。輸出夾只能是 IP 的 output 子目錄，不能指定本機路徑 | 對 ActiveIp + ExtraIpNodes 全部送 |
| V1 | **檢視缺陷**（frmViewDefect）：選資料夾載入 bmp/png/tif，可依「;」分隔的字串過濾檔名 → 清單 + 預覽 → 按 OK / NG 把圖**搬移或複製**到 OK / NG 資料夾（重名加時間戳）；可先依中心裁成 CutW×CutH；雙擊標籤改資料夾；所有選項記憶在 App.config | frmViewDefect.cs:56-470 | ① 缺陷分類頁 T/P 標註（DefectSortViewModel.cs:265-344，標註送 IP 存）；② 檢測複判頁 ClassifyOk/Ng（Step1ViewModel.cs:376-401，固定裁 100×100 存到本機 OutputDir/ok 或 ng） | 🟡 | 沒有「整夾圖片逐張看、過濾、搬移」的流程；裁切尺寸固定；遠端影像時 OK/NG 按鈕直接沒反應（K17） | 6 月 #31 判「替代」可以接受；建議修 K17 |
| L1 | 登入畫面：密碼框、Enter = OK、Esc = 取消、關窗視為取消 | frmLogin.cs:42-112 | 無 | ❌ | 見 E21 | 見 E21 |
| N1 | 新增 / 另存 / 更名配方的名稱輸入框（Enter / Esc） | frmNewRecipe.cs:21-87 | 無 | ❌ | 見 E5 | 見 E5 |
| M1 | AI 模型管理：列出 AiFolder[0] 的 *.onnx，刪除時刪掉所有 AiFolder 裡的同名檔 | frmAiModelManager.cs:30-131 | 無 | ⚪ | AI 停用 | — |

## 6. 編輯器自身的設定檔

### 6a. `Setting.xml`（`REF/PrjAoiSettingEditor/Setting.cs:291-308`，實例：`REF/x64/Debug/PrjAoiSettingEditor.xml`）

| # | 鍵 | 舊版位置 | 新版位置 | 狀態 | 差異 / 風險 | 建議 |
|---|---|---|---|---|---|---|
| T1 | RootFolder（D:\Cf_Aoi，log 在 Log\Editor） | Setting.cs:293 | LogService.cs:71（程式目錄\logs） | ✅ | — | — |
| T2 | ShareSettingFile（網路路徑） | :295-296 | appsettings.json ShareSetting 節點 | ✅ | 改成集中在 Control | — |
| T3 | ConfigFileList（6 台 PC 的 BootConfig.xml：O:~T:） | :298；實例 xml | 無（見 C15） | ⚪ | — | — |
| T4 | RecipeFolderList + IpGroupList（每台 PC 的配方根 + 該 PC 負責的 IP01~IP24） | :300, 161-193 | appsettings RecipeIps + array_topology 的 RecipePartition + MachineSetup 的 Cameras→Spark | ✅ | 新版配方只放 Control 一處，LOAD_RECIPE 帶 cam_recipes 下發（RecipeService.cs:76-89） | — |
| T5 | OutputFolderList + IpGroupList（缺陷導出用） | :302, 195-227 | IP 端 output（DefectSort 透過命令存取） | 🟡 | 見 D1（只有一台 IP） | 見 D1 |
| T6 | AiFolderList | :304 | 無 | ⚪ | AI 停用 | — |
| T7 | ProgFolderList | :306 | 無 | ⚪ | 見 E19 | — |
| T8 | 讀 Setting 失敗 → 問要不要用預設 → 先備份成 _時間.bak | frmAoiSettingEditor.cs:1084-1124 | 無對應（見 C14 的風險） | ❌ | — | 見 C14 |

### 6b. `App.config` 使用者設定（`REF/PrjAoiSettingEditor/App.config:12-60`）

| # | 鍵 | 新版 | 狀態 | 說明 |
|---|---|---|---|---|
| U1 | SortDefectOutputFolder | DefectSortViewModel.cs:52（固定 "sorted"，不記憶） | 🟡 | 不記憶上次的值 |
| U2 | ViewDefectOkFolder / ViewDefectNgFolder | Step1ViewModel.cs:388（OutputDir/ok、ng，固定） | 🟡 | 不能改位置 |
| U3 | ViewDefectCutWidth / CutHeight / CutEnable | Step1 固定 PatchSize（100） | 🟡 | 不能調 |
| U4 | ViewDefectSortString / SortEnable / Move | 無 | ⚪ | 搬移流程換成標註 |
| U5 | ParamFullViewWidth/Height、AoiSettingEditorWidth/Height、ViewDefectFormWidth/Height | 無 | ⚪ | 視窗大小 |

## 7. LibAoiSetting（**不在 CF 建置鏈**，Transfer AOI 舊程式）

> 依指示，Configuration 每個欄位都列一列。全部判 ⚪，理由一樣：這個函式庫沒有被 PrjCfAoi 或編輯器編譯或引用（見第 0 節）。不過有幾個欄位的「概念」新版也有，我在說明欄註明。

### 7a. `LibAoiSetting/Configuration.cs`

| # | 欄位 | 舊版位置 | 新版位置（概念對應） | 狀態 | 說明 |
|---|---|---|---|---|---|
| L01 | RootFolderPath `D:\Transfer_Aoi` | Configuration.cs:16-19 | appsettings Paths | ⚪ | 死碼；概念同 C1 |
| L02 | RecipeFolderPath | :21-23 | Paths.RecipeDir | ⚪ | 死碼 |
| L03 | OutputFolderPath | :25-27 | Paths.OutputDir | ⚪ | 死碼 |
| L04 | CcdTotalCount（G4.5=5） | :29-30 | ArrayTopologyModel.cs:43 CcdTotalCount；MachineSetupModel.cs:79-80 Upper/LowerCount | ⚪ | 死碼；新版有同名欄位 |
| L05 | PcTotalCount（每組光學幾台 PC） | :33-34 | MachineSetup.Sparks | ⚪ | 死碼 |
| L06 | PcHandleIndex（組內編號） | :37-38 | 無（Spark 分配由裝機設定 ② 做） | ⚪ | 死碼 |
| L07 | PcCcdIndex（屬於哪支 CCD） | :41-42 | CameraSlot.Spark | ⚪ | 死碼 |
| L08 | PcDeviceName（0~14） | :45-46 | SparkUnit.Id | ⚪ | 死碼 |
| L09 | FlowTimeOut 60000 ms | :48-49 | 新版的命令逾時散在各 Client（另一組的範圍） | ⚪ | 死碼 |
| L10 | FlowDelay 10 ms | :51-52 | 無 | ⚪ | 死碼 |
| L11 | M_AutoFlash（待機閃頻） | :54-57 | 無 | ⚪ | 死碼（6 月 #28 誤列成缺口） |
| L12 | SaveSlicesIndexList（調機模式只存哪些 Slice） | :59-60 | 無（新版存原圖是全存） | ⚪ | 死碼。若現場需要「只存部分張」可以另外開需求 |
| L13 | SaveFramesIndexList | :62-63 | 同上 | ⚪ | 死碼 |
| L14 | OptRes_X | :68-69 | `NEW/ip/config/default_zone.ini` [Optical] opt_res_x；MachineSetup.UmPerPx | ⚪ | 死碼；新版有 |
| L15 | OptRes_Y | :71-72 | [Optical] opt_res_y | ⚪ | 死碼 |
| L16 | ImageSizeX 5120 | :74-75 | 見 C2 | ⚪ | 死碼 |
| L17 | ImageSizeY 5120 | :77-78 | 見 C3 | ⚪ | 死碼 |
| L18 | CamToStageAngle | :80-81 | 無 | ⚪ | 死碼。**6 月 #5 把它當成 CF 舊版的多 CCD 拼接參數引用，不正確** |
| L19 | CcdPitch_X | :84-85 | 無 | ⚪ | 同 L18（#5、#34 引用） |
| L20 | CcdOverlap_X | :87-88 | 無 | ⚪ | 同 L18 |
| L21 | FineTuneImage_X | :90-91 | 無 | ⚪ | 死碼 |
| L22 | FineTuneImage_Y | :93-94 | 無 | ⚪ | 死碼 |
| L23 | ServerIp | :99-100 | 見 C5 | ⚪ | 死碼 |
| L24 | ServerPort 8787 | :102-103 | 見 C6 | ⚪ | 死碼 |
| L25 | ServerIpAssist / ServerPortAssist（IP 小助手 8888） | :105-109 | 節點代理 Agents（appsettings.json:29-32，port 8300） | ⚪ | 死碼；概念上就是新版的節點代理 |
| L26 | ClientToCtrlIp / ClientToCtrlPort 8788 | :111-115 | 無（新版是上位機連 Control 8787） | ⚪ | 死碼 |
| L27 | ClientCmdRetryTimes 5 | :117-118 | 無 | ⚪ | 死碼 |
| L28 | TransferAoiName / TransferAoiPath（助手啟動檢測程式） | :122-128 | 節點代理 SERVICE start/restart（cfaoi_agent.py:2388） | ⚪ | 死碼 |
| L29 | ClientToAoiIp / Port、ServerFromEditorIp / Port | :130-140 | 無 | ⚪ | 死碼 |
| L30 | DstFolderPath / BackFolderPath（遠端更新程式與備份） | :142-148 | 無（見 E19） | ⚪ | 死碼 |
| L31 | UpdateParameters()（反射複製所有欄位） | :151-193 | — | ⚪ | 死碼 |
| L32 | AutoFlash.Enable / Interval / FlashDcfPath | AutoFlash.cs:12-21 | 無 | ⚪ | 死碼，MIL DCF |

### 7b. LibAoiSetting 其他檔

| # | 項目 | 舊版位置 | 狀態 | 說明 |
|---|---|---|---|---|
| L40 | EnumBase：LedType、uLedPositionArrangeType、uLedColorArrangeType、uLedSwapType、uLedDataGateType、ScanType、ScanDirection、CommandStatus（*_TSF）、ProcStatus、AlignCalType、DetectMode（含 review 100/101）、MemoryStatus；MyTypeConverter（列舉顯示 Description） | EnumBase.cs:12-203 | ⚪ | 全部是 LED 轉移 AOI 的列舉。CF 自己的列舉在 `REF/PrjCfAoi/Class/EnumBase.cs:10-34`（CamStatus、DetectMode inline/offline），屬於主程式組的範圍 |
| L41 | Recipe（LED 配方約 70 欄：Mark/Pad 對位、LED Pitch/Group/Combine、DCF、AI 模型、Trigger 座標、R/G/B ReferShift、Spec Shift/Rotate、GPU/記憶體排程、存圖、調機模式 SourceChildImage、SaveDataGate…）；CheckChanged 逐欄比對產生修改紀錄 | Recipe.cs:18-544 | ⚪ | 死碼。值得參考的只有 `CheckChanged`（:453-512，存檔時產生「X 從 A 改成 B」的紀錄），新版沒有，見 E23 |
| L42 | ChipRoiInfo / GroupRoiInfo / DefectInfo / SourceChildImage / ObjDetResult / InnerSubSystem | 各檔 | ⚪ | 死碼 |
| L43 | frmMaskGen：在 Pad pattern 上畫矩形 → 產生遮罩 bmp → 拿測試圖跑 MIL pattern match 驗證 | frmMaskGen.cs:55-1164 | ⚪ | 死碼（而且是 Pad 對位用的遮罩）。**6 月 #22 列成缺口、標 blocked，應改成「不需要」** |
| L44 | frmLogin（與編輯器那份相同） | frmLogin.cs | ⚪ | 死碼；真正在用的是編輯器那份，見 E21 |
| L45 | frmNewRecipe（多一個 RecipeNo 數字輸入） | frmNewRecipe.cs:23-103 | ⚪ | 死碼 |
| L46 | Common：常數、MaterialSkin 配色、CopyFilesRecursively / MoveFilesRecursively / NormalizePath / CreateDefaultFolder | Common.cs:12-168 | ⚪ | 死碼 |
| L47 | SysHelper（釋放 Thread/Queue/StreamWriter/StringBuilder） | SysHelper.cs:14-116 | ⚪ | 死碼 |
| L48 | MilNetHelper、TemplateXml、ForeachClass（反射取 DisplayName/Description） | 各檔 | ⚪ | 死碼；CF 用的是 ClibCf 的同名類別 |
| L49 | OpenFolderEditor / OpenImageFileEditor / OpenXmlFileEditor / OpenModFileEditor / OpenExeFileEditor / OpenDcfFileEditor（PropertyGrid 的「…」選檔器） | Recipe.cs:582-780 | ⚪ | 死碼；新版只有對位樣板有「…」選檔（ZoneParamEditorViewModel.cs:315） |

## 8. `Config/`（VB.NET，**有引用但沒有被呼叫**，uLedInspAOI 舊程式）與其他 ini

### 8a. BootConfig（`REF/Config/BootConfig/BootConfig.vb`）— 每個鍵

| # | 鍵 | 舊版位置 | 新版概念對應 | 狀態 |
|---|---|---|---|---|
| B01 | RecipePath | BootConfig.vb:10-12 | Paths.RecipeDir | ⚪ |
| B02 | LogPath | :14-16 | LogService.DefaultDir | ⚪ |
| B03 | ImagePath | :18-20 | Paths.ImageDir | ⚪ |
| B04 | OutputPath | :22-24 | Paths.OutputDir | ⚪ |
| B05 | LocalHostIP | :26-27 | UpstreamServer | ⚪ |
| B06 | LocalHostPort 7878 | :29-30 | UpstreamServer.ListenPort | ⚪ |
| B07 | FrameGrabberType（FILELOAD…） | :32-33 | Nodes.*.Mode（offline-tcp / rdma-process） | ⚪ |
| B08 | FrameGrabberRole（MASTER） | :35-36 | 無 | ⚪ |
| B09 | ImageFromPath | :38-40 | Paths.ImageDir | ⚪ |
| B10 | FrameGrabberIdx | :42-43 | cam_id | ⚪ |
| B11 | CamFilePath（.mcf） | :45-47 | 無（GigE） | ⚪ |
| B12 | ComPort | :50-51 | 無（曝光改走 GenICam，SET_CAM_PARAMS） | ⚪ |
| B13 | BaudRate | :53-54 | 無 | ⚪ |
| B14 | OptResX | :56-57 | [Optical] opt_res_x | ⚪ |
| B15 | OptResY | :59-60 | [Optical] opt_res_y | ⚪ |
| B16 | AxisExchange | :62-63 | 無 | ⚪ |

> 注意：`REF/x64/Debug/BootConfig.xml` 存的是這個 VB BootConfig 的欄位，但檔名跟 CF 真正的 Config（frmCfAoi.cs:205 也叫 BootConfig.xml）一樣。若有人拿那份 xml 當成 CF 的範本會讀錯。只影響考古，不影響新版。

### 8b. ParameterConfig（`REF/Config/ParameterConfig/ParameterConfig.vb`）— 依分類列出全部鍵

| # | 分類與鍵 | 舊版位置 | 新版概念對應 | 狀態 |
|---|---|---|---|---|
| Q1 | ModeleSetting：ModelName、ScanCount、ImageCount、ImageScanPitchX、ImageSizeX/Y、EdgeSizeH/V、EdgeOverlapRatio、AiYoloModelFilePath、AiCspModelFilePath、LongSideIsGlassX、ModelDefectCode（DefectName/DefectCode 清單）、GpuCount、ThreadCount、TilingSizeX/Y、TilingOverlapRatio | ParameterConfig.vb:10-81 | 配方名稱、FramesPerPanel、MachineParams；AI / Tiling 無 | ⚪ |
| Q2 | AlignMarkSetting：GlassXIsMoreAndMoreLarge、GlassYIsMoreAndMoreLarge、AlignMarkFilePath、AlignMarkGlassX/Y、AlignMarkSearchStX/StY/EdX/EdY、AlignMarkToUpperLeft/LowerLeft/UpperRight/LowerRightCorner | :83-121 | 每台 M_AlignRoi（PatternPath / ReferX/Y / Search W/H） | ⚪ |
| Q3 | SheetMapSetting：SheetMapFilePath、SheetMapByPassBoundary、SheetSizeWidth/Height、SheetGlassReferenceX/Y、ScanImageOverlap、ImageGlassReferenceX/Y | :123-150 | 無（新版沒有 Layout 轉 BMP 的 Sheet Map） | ⚪ |
| Q4 | SaveImageSetting：SaveDefectImageCount、SaveDefectImageSizeX/Y、SaveSourceImage、SaveTilingImage；SaveScanIndexSetting：SaveScanIndex | :152-168 | RecipeSetting 的 MaxSaveDefectCount / SaveDefectWidth/Height；ShareSetting.SaveSourceImage | ⚪ |
| Q5 | AoiProcessSetting：DarkThreshold、BrightThreshold、AlgorithmWay、AlgorithmCompare、PitchTime、ChooseAmount、PitchX/Y、SearchX/Y、EdgePassRatio、EdgePassThreshold、BlobMaxSize/MinSize/Elongation/FeretElong/DarkMergeDistance/BrightMergeDistance/AllMergeDistance、FilterNoisePara、ResizeProcFactor | :170-231 | DetectRoi 同名欄位（ZoneSettingModel.cs:95-133）；FilterNoisePara / ResizeProcFactor 無 | ⚪ |
| Q6 | DefectNameInquire / DefectCodeInquire、Read/WriteConfig（缺檔自動產生） | :316-357 | 無 | ⚪ |
| Q7 | DegbugConfig / DegbugConfigControl（空類別）、My Project/Settings.settings（空） | DegbugConfig.vb:1-3；Settings.settings:1-7 | — | ⚪ |

### 8c. 舊版唯一的 ini：`camera_settings.ini`

| # | 功能 | 舊版位置 | 新版位置 | 狀態 | 差異 / 風險 | 建議 |
|---|---|---|---|---|---|---|
| I1 | 每個 COM 埠一段，存 Exposure（µs）/ Gain（dB）/ Offset；frmBaslerCom 讀這份檔後，透過串口寫到相機 | `REF/x64/Debug/camera_settings.ini`；PrjCfAoi/frmBaslerCom.cs:28, 275, 389 | `NEW/grab/cam_config.json`（cam_id → exposure_us / gain_raw，SET_CAM_PARAMS 回寫，grab/src/control_server.cpp:243-283、main.cpp:155）；UI 在相機工作台 ②（CameraWorkbenchView.axaml:183-193） | ✅ | 新版的 Gain 是 raw 值（256~2047），不是 dB；沒有 Offset（黑階）。frmBaslerCom 本身屬主程式組的範圍 | 若產線仍需要調 Offset，補欄位 |

### 8d. 新版 ip/config 的 ini（反向檢查：新版有、但舊版設定類沒有的鍵）

| # | 段落 | 新版位置 | 對應舊版 | 說明 |
|---|---|---|---|---|
| X1 | [Image] width/height/bits | default_zone.ini:4- | Configuration ImageSizeX/Y | 新版預設 8192，config_real / optimized 仍是 8160，三份不一致（只影響單機測試） |
| X2 | [Pattern] pitch / search / fast_search_range / enable_multiscale | :12- | DetectRoi PitchX/Y、SearchX/Y | 生產時由 RecipeInfo.xml 覆寫 |
| X3 | [LensShading] | :34- | 無（新功能） | ZoneParamEditor 有 LSC 5 欄 |
| X4 | [Threshold] BTH/DTH | :60- | DetectRoi Bright/DarkThreshold | 同 X2 |
| X5 | [Debug]、[Output]、[GPU] | :67-85 | ShareSetting.DebugAlgorithm（概念） | 測試用 |
| X6 | [Optical] opt_res_x/y、ccd_index | :86- | LibAoiSetting OptRes（死碼）／ParameterConfig | 預設 0（不換算 µm） |
| X7 | [EdgeCheck] | :94- | 無（新功能，玻璃邊緣檢查） | — |

## 9. tools/autotune（新版取代「人工調參」的部分）

| # | 功能 | 舊版對應 | 新版位置 | 狀態 | 說明 |
|---|---|---|---|---|---|
| A1 | 自動決定 ROI、門檻、Pitch、對位 Mark，寫成每台 RecipeInfo.xml | 舊版是人工在 frmIpParamEditor / FullView 逐台調 | `NEW/tools/autotune/autotune_engine.py`、`recipe_writer.py`；Control 自動調整頁（AutotuneViewModel.cs:577-674） | ✅（新功能，取代人工） | — |
| A2 | 套用前自動備份整個配方，可以還原（最多列 10 版） | 舊版的 Delete / Align 會搬到 Delete 夾 | AutotuneViewModel.cs:640-720 | ✅ | 只有自動調整的「套用」才會備份；手動存配方、相機工作台 ⑤ 都不備份 |

---

## 10. 重要缺漏前 10 名（依「影響生產 → 影響品質 → 影響操作」排序）

1. **C14：appsettings.json 可能被整檔清空**（影響生產）— ConfigLoader 解析失敗時，會把空物件寫回去（ConfigLoader.cs:73-76, 82-94）。只要 appsettings 裡有註解或格式小錯，按一下「存原圖」開關，所有節點位址就沒了，下一次開機連不到任何機台。修法很小：解析失敗就拒寫並報錯，寫入改成暫存檔再改名。
2. **P9：相機工作台 ⑤ 會把來源相機的 ROI 座標蓋到其他相機上，曝光/增益也只送 GrabA**（影響品質）— 舊版的模型是每台相機自己的 ROI；整份覆蓋後，下排或位置不同的相機會檢錯區域。CameraWorkbenchViewModel.cs:344-380、RecipeService.cs:228-246。
3. **C4：每片取像張數有兩個來源**（影響生產）— appsettings Grab.FramesPerPanel=0（連續取像）才是實際下發的值；裝機頁算出的 63 張不會寫回。
4. **D1：缺陷導出只問一台 IP**（影響品質追溯）— 拆成兩台 Spark 後，第二台的缺陷列不出來也歸不了檔。DefectSortViewModel.cs:77-130。
5. **E21 / E22：沒有任何權限控管**（影響生產）— 操作員可以改配方、套用自動調整、重開節點、改網路。舊版至少要密碼才會出現存檔與刪除按鈕。
6. **F1 / P0：沒有「各 CCD 參數總表」，也不能跨台批次改單一參數**（影響操作與品質）— 37 到 55 台時，無法一眼比對各台門檻是否一致；只能逐台開，或整份覆蓋（見 2）。
7. **P6：無法手動新增或刪除 ROI，IOI 沒有設定入口**（影響品質）— IOI（#23）IP 端已完成，但使用者沒辦法設定。
8. **第 3 節：RecipeSetting 完全沒有 UI**（影響操作）— 存圖上限、邊界略過、Rule 改判（IP 都已支援）只能手改 XML。S7 的 ShareSetting 面板也一樣消失了。
9. **E5 / E6 / E8 / P8：配方管理只剩「選」和「存」**（影響操作）— 沒有新增、另存、刪除、跨配方複製的按鈕（服務層都寫好了，只差 UI）；刪除還是硬刪。
10. **E26 / E29 / C5：小坑**（影響操作）— 沒有單一實例鎖（開兩個會搶 8787）；主控台 SAVE_CONFIG 按了什麼都沒做；系統設定頁改了 IP 不會存，卻會改到目前的連線。

## 11. 6 月差距表（docs/STATUS.md 約 1255–1470 行）要更正的地方

1. **#5、#34 引用 `LibAoiSetting/Configuration.cs:29-95`（CamToStageAngle / CcdPitch / CcdOverlap）當成 CF 舊版的多 CCD 拼接參數** → LibAoiSetting 不在 PrjCfAoi.sln，也沒有被引用，是 Transfer AOI 的舊程式。CF 真正的 Configuration（PrjCfAoi/Class/Configuration.cs）沒有這些欄位。#5 的「多 CCD 拼接」在 CF 舊版沒有原型。
2. **#22 MaskGen（`LibAoiSetting/frmMaskGen.cs`）** → 死碼，CF 從來沒有這個功能。應改成 ⚪「不需要」，不是 blocked。
3. **#28「AutoFlash 待機閃頻 / 登入權限」** → AutoFlash 是死碼（LibAoiSetting），應移除。登入在編輯器是真的（frmAoiSettingEditor.cs:1488-1577），應保留，而且建議提高優先度（第 10 節第 5 名）。
4. **表五 `frmSetting（ShareSetting）` / `frmSetting（RecipeSetting）`** → 名稱對錯了：frmSetting 編的是編輯器自己的 Setting.xml（多 PC 路徑清單）。ShareSetting 和 RecipeSetting 是 frmAoiSettingEditor 的兩個頁籤。另外表五寫「MainWindow ShareSetting 區 ✅ 6 欄全在」、「RecipeSetting 區 11 欄有」，**現在兩個面板都已不存在**（只剩沒有綁定的 SaveShareSettingCommand / SaveRecipeSettingCommand）。
5. **#33 Delete / SaveAll / 開資料夾「L2，UI 鈕待 Mac 目視」** → 程式裡沒有任何按鈕，只有服務層和 selftest。應改回 ❌（UI 缺）。另外 Delete 是硬刪，舊版是搬到 Delete 夾。
6. **#7 配方批次複製 L2** → 沒有 UI。而且語意跟舊版不同：舊版只複製演算法參數，保留目的配方的 ROI、PitchX/Y、Merge 距離；新版整份覆蓋。
7. **表五 `frmIpParamEditor` ✅「UI 完整」** → ZoneParamEditorView 已不是獨立頁（只嵌在相機工作台 ④ 的摺疊區）；批次範圍從「多台 IP × 多 ROI」縮成「單台的多 ROI」；Region 從「單邊加減」變成「整框平移」。應改 🟡。
8. **表五 `frmIpParamFullView`「⚠️ 功能可替代」** → 沒有可以替代的功能（跨台總表、BypassWrite、欄位批次寫）。應改 ❌。
9. **表五 `frmSortDefect` ✅ 完整** → 只對 ActiveIp，ExtraIpNodes 沒有涵蓋。應改 🟡。
10. **表五 `frmBaslerCom` → 「SystemSettingsView 相機 tab」** → 系統設定頁現在只剩「系統狀態」和「連線設定」兩個頁籤（SystemSettingsView.axaml:18-23），曝光/增益在相機工作台 ②。SystemSettingsViewModel.cs:347-433 的相機指令已沒有畫面使用。
11. **漏列**：E26 單一實例、E29 SAVE_CONFIG 沒有作用、C14 appsettings 寫回清空風險、P6 新增/刪除 ROI 與 IOI 編輯、P9 跨相機複製覆蓋 ROI、C4 FramesPerPanel 兩個來源、C11/C12 每台相機左右內縮（IndentLeft/Right）、E23 配方修改紀錄。
12. **E7 Rename、E9 Align Recipe** 在舊版就沒有按鈕呼叫（死碼）。若之後有人據此補「重新命名」，要知道舊版其實沒有這個功能。

---

## 12. 統計

| 狀態 | 數量 |
|---|---|
| ✅ 已有 | 23 |
| 🟡 部分 | 33 |
| ❌ 缺 | 18 |
| ⚪ 不需要（其中 65 項是 LibAoiSetting / Config 死碼） | 91 |
| ❓ 待確認 | 0（C11/C12 的逐台內縮是否還需要，要問現場，暫列 🟡） |
| **合計** | **165**（另有 8d 的 X1–X7 是新版 ini 反向參考，不計） |
