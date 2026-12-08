# Control 程式 — CLAUDE.md（Avalonia 跨平台版）

> 先讀 `../CLAUDE.md`，再讀本文件。
> **UI 框架：Avalonia（跨平台，可在 Linux/Windows/macOS 執行）**
> **初始化：執行 `../scripts/setup_control.sh`**

---

## 1. 技術棧

| 項目 | 選擇 | 說明 |
|------|------|------|
| 語言 | C# 12 / .NET 8 | 跨平台 |
| UI | **Avalonia** | Linux / Windows / macOS |
| MVVM | **CommunityToolkit.Mvvm** | `[ObservableProperty]` `[RelayCommand]` |
| UI 主題 | Avalonia.Themes.Fluent | Windows 11 風格 |
| Zone 參數編輯 | **手寫資料驅動表單**（ZoneParamEditor，**34 列**；SUB/融合/LSC 參數加入後 27→34）| 對齊 legacy `DetectRoi`（32 欄）＋融合新欄；**非** AvaloniaPropertyGrid、**非** 54 參數 |
| 影像顯示 | **SixLabors.ImageSharp + Avalonia Bitmap** | 缺陷 patch / 大圖；**不用 OpenCV**（跨平台） |
| 設定 | `appsettings.json` | Microsoft.Extensions.Configuration |
| DI | Microsoft.Extensions.Hosting | 服務注入 |

---

## 2. 程式碼結構

```
control/
├── CLAUDE.md
├── scripts/
│   └── setup_control.sh    ← 執行此 script 初始化
└── src/
    ├── CfAoiControl.csproj  ← Avalonia 11.2 專案（AvaloniaUseCompiledBindingsByDefault=true）
    ├── Program.cs            ← 進入點（--selftest 走無頭 SelfTest，不啟動 GUI）
    ├── App.axaml(.cs)        ← Avalonia Application（AppServices.Build + MainWindow）
    ├── ViewLocator.cs / ViewModels/ViewModelBase.cs ← MVVM 樣板
    ├── appsettings.json      ← 連線/路徑/Grab/RecipeIps/ShareSetting 設定
    ├── config/array_topology.example.json ← 37 槽宣告模板（本機 array_topology.json 不版控）
    │
    ├── Views/                ← 單一主視窗 + 側欄 5 頁（2026-07-31 導覽收斂；非多視窗）
    │   ├── MainWindow.axaml(.cs)         ← dashboard（狀態磚/CF 命令卡/log 三分頁）+ 側欄導覽 + A/B 主題切換
    │   ├── CameraWorkbenchView.axaml(.cs)← 相機工作台：左欄槽位卡 + 五步驟（綁定/取像/對位/調參/套用）
    │   ├── Step1View.axaml(.cs)          ← 檢測複判（原離線分析；寬幅版面：影像全寬橫幅）
    │   ├── DefectSortView.axaml(.cs)     ← 缺陷遠端歸檔 + 小圖人工分類（frmSortDefect）
    │   ├── SystemSettingsView.axaml(.cs) ← 系統設定（分頁：**系統狀態**〔NodeAgentsView〕/ 連線設定）
    │   ├── SetupView.axaml(.cs)          ← 裝機設定（2026-12-05；⓪ 總覽 / ① 相機 IP 與綁定 / ② 運算分配與預估負載；③ 導到自動調整；設計稿 Claude Design「CF-AOI 裝機三步驟」）
    │   ├── AutotuneView.axaml(.cs)       ← 自動調整（2026-12-04；總覽 / 單台檢查修正 / 套用與回報；設計稿 Claude Design「自動調整」）
    │   ├── NodeAgentsView.axaml(.cs)     ← 系統狀態：經節點代理（8300）管理 Grab/Spark（重啟/切模式/log/診斷包/重開機）＋機況助手卡片（開/關 Loop + 大模型）
    │   ├── SingleCcdSetupView.axaml(.cs) ← 單 CCD 檢測工作台（內嵌於工作台 Step 4；寬幅：上全寬影像+下三欄）
    │   ├── ZoneParamEditorView.axaml(.cs)← 34 列表單獨立頁（**現無導覽入口**；表單邏輯由 SingleCcdSetupView 進階摺疊直接綁 ParamRows）
    │   ├── RemoteImageBrowserView.axaml(.cs) ← 「從 IP 載入」遠端影像瀏覽對話框
    │   └── RemoteImagePickerHelper.cs    ← 開啟遠端瀏覽對話框（Step1/單 CCD 共用）
    │
    ├── ViewModels/           ← ViewModel 層（MVVM）
    │   ├── MainWindowViewModel.cs        ← 導覽/狀態磚/log 路由/上位機接線與心跳啟動
    │   ├── CameraWorkbenchViewModel.cs   ← 工作台五步驟（重用 SystemSettings 綁定引擎 + SingleCcdSetup）
    │   ├── Step1ViewModel.cs
    │   ├── ZoneParamEditorViewModel.cs   ← 34 列 ParamRow（反射代理選中 ROI）+ 對位 Mark
    │   ├── DefectSortViewModel.cs
    │   ├── SystemSettingsViewModel.cs    ← 連線設定 + **綁定/相機引擎**（topology join 四態、SET_CAM_MAP、曝光增益；UI 大多由工作台呈現）
    │   ├── SetupViewModel.cs             ← 裝機設定：各 Grab 代理 CAMNET discover/provision（名稱 CCDnn + persistent IP）、ROUTES set（送圖路由）、ExtraIpNodes 寫回
    │   ├── AutotuneViewModel.cs          ← 自動調整：各 Spark 代理 AUTOTUNE start/status/detail/preview/recipe；套用寫 IPnn 每台配方＋Grab.BypassCcds，舊版備份可還原
    │   ├── SingleCcdSetupViewModel.cs    ← 組合 Step1ViewModel + ZoneParamEditorViewModel 兩實例
    │   └── RemoteImageBrowserViewModel.cs
    │
    ├── Controls/             ← 自繪控制項
    │   ├── DefectOverlayControl.cs    ← 大圖缺陷圓圈 overlay（隨縮放，線寬固定）
    │   ├── AutotuneStripView.cs       ← 自動調整：整條縮圖＋晶片框/IOI/候選/假點，拖框改 ROI；AutotuneCurveView 門檻曲線
    │   └── RoiImageView.axaml(.cs)    ← 影像/ROI 共用控制項（縮放/平移/框 ROI 把手/量測/缺陷導航）
    │
    ├── Converters/AppConverters.cs   ← 12 個 IValueConverter（燈色/log 色/槽位四態色/步驟點…）
    │
    ├── Controllers/          ← 業務邏輯（平台無關）
    │   ├── UpstreamServer.cs          ← TCP ← 上位機（CF_ / 8787 / 9 參數，已 Start + 已接線）
    │   ├── UpstreamWiring.cs          ← CF_ 回呼接既有流程（LoadRecipe→IP+Grab 預熱、GRAB_START/STOP→Grab、GetResult→IP）
    │   ├── IpClient.cs                ← TCP → IP（含 UTF-8 整行解碼，見不變式）
    │   ├── AgentClient.cs             ← TCP → 節點代理 8300（每命令一條短連線；STATUS/SERVICE/LOGS/DIAG/POWER/LOOP）
    │   ├── GrabClient.cs              ← TCP → Grab（LIST_CAMERAS/SET_CAM_MAP/GRAB_ARM·START·STOP/曝光增益/TUNE_MEAN/GET_CAM_NODES）
    │   ├── IHeartbeatClient.cs        ← 心跳介面（IpClient/GrabClient 實作）
    │   └── ConnectionManager.cs       ← 定期 CHECK_HEALTH（5s 逾時×連續 2 次才斷）+ 自動重連 + SetUpstreamConnected
    │
    ├── Models/               ← 資料結構（C# 慣用名 + [XmlElement]/[JsonPropertyName] 映射 legacy）
    │   ├── RecipeModel.cs             ← Recipe → AlignRoi + DetectRoiList + DetectIoiList
    │   ├── ZoneSettingModel.cs        ← 對齊 legacy DetectRoi（32 欄）+ 融合/LSC 新欄（ObservableObject）
    │   ├── DefectResultModel.cs       ← JudgeResult → RoiInfoList → DefectInfoList（JSON+XML 雙解析）
    │   ├── MachineSetupModel.cs       ← 裝機設定：機台參數 / Grab / Spark / Camera 1–55 綁定（config/machine_setup.json，本機檔）
    │   ├── ArrayTopologyModel.cs      ← 機台層拓樸宣告（37 槽 / 運算單元；config/array_topology.json）
    │   ├── CameraInfoModel.cs         ← LIST_CAMERAS 列舉結果（bound/ccd_id = 綁定憑據）
    │   ├── MacUtil.cs                 ← MAC 正規化（行為對齊 grab CamManager::normalize_mac）
    │   ├── CamNodesModel.cs / CamParamsModel.cs ← GigE 機器層參數 / 曝光增益 read-back
    │   ├── RecipeSavingModel.cs       ← per-recipe RecipeSetting.xml（#16 Rule/#32 邊界 → recipe_saving JSON）
    │   ├── ShareSettingModel.cs       ← 全域旗標（appsettings ShareSetting）
    │   ├── SystemConfigModel.cs
    │   └── FrameHolder.cs             ← ⚠ 目前無任何引用（死碼；CHECK_ALIGN 裁搜尋 ROI 備用）
    │
    └── Services/
        ├── AppServices.cs             ← 手動 DI 容器（Build/DesignTime）
        ├── DiagModeState.cs           ← 機況助手開著 = 診斷模式 → CF_READY 未就緒（大模型佔 Spark 記憶體）
        ├── ConfigLoader.cs            ← appsettings.json 讀寫（SaveShareSetting 只改該節點）
        ├── RecipeService.cs           ← 配方讀寫 + XML 序列化 + ~ 展開 + CopyParamsToIps（工作台 Step5）
        ├── RecipeStore.cs             ← 配方單一資料來源（single source of truth）
        ├── OfflineReviewService.cs    ← Step1 送 IP（network-clean；含遠端 REVIEW_LOCAL_IMAGE）
        ├── SetupPlanner.cs            ← 裝機設定純邏輯：負載估算、快速分配（上下排/平分/平衡）、rdma_dest_map 產生、ExtraIpNodes
        ├── PitchEstimator.cs          ← 純 managed FFT 估 Pitch
        ├── LogService.cs
        └── SelfTest.cs                ← --selftest 無頭驗證（20 個子命令，見 docs/control_程式完整說明.md §15）
```

---

## 3. MVVM 基本模式（CommunityToolkit.Mvvm）

所有 ViewModel 繼承 `ObservableObject`，用 attribute 自動生成屬性和命令：

```csharp
// Step1ViewModel.cs
public partial class Step1ViewModel : ObservableObject
{
    // 自動生成 public float Bth { get; set; } + PropertyChanged
    [ObservableProperty]
    [NotifyPropertyChangedFor(nameof(HasOverrideParams))]
    private float bth = 1.30f;

    [ObservableProperty] private float dth = 0.75f;
    [ObservableProperty] private int   pitchX = 26;
    [ObservableProperty] private int   pitchY = 20;
    [ObservableProperty] private string selectedImagePath = "";
    [ObservableProperty] private string selectedRecipe = "DEFAULT";
    [ObservableProperty] private bool   isAnalyzing = false;
    [ObservableProperty] private string statusMessage = "就緒";
    [ObservableProperty] private DefectResultModel? lastResult;
    [ObservableProperty] private bool   showAutoGenWarning = false;

    // 自動生成 public ICommand RunAnalysisCommand { get; }
    [RelayCommand(CanExecute = nameof(CanRunAnalysis))]
    private async Task RunAnalysisAsync()
    {
        IsAnalyzing = true;
        StatusMessage = "傳送影像中...";
        try {
            // 閾值欄位為 BrightThreshold/DarkThreshold（非 ThB/ThD）。實作上快速調參直接綁
            // RecipeStore.PrimaryZone（單一資料來源），不再各自 new override；此處僅示意映射。
            var overrideZone = new ZoneSettingModel {
                BrightThreshold = Bth, DarkThreshold = Dth, PitchX = PitchX, PitchY = PitchY
            };
            var recipeResult = await _recipeService.EnsureRecipeExistsAsync(SelectedRecipe);
            ShowAutoGenWarning = recipeResult.IsAutoGenerated;

            LastResult = await _offlineReviewService.AnalyzeImageAsync(
                SelectedImagePath, SelectedRecipe, camId: 0, overrideZone);
            StatusMessage = $"完成：{LastResult.Summary.TotalDefects} 個缺陷，{LastResult.ProcessingMs:F1}ms";
        }
        catch (Exception ex) { StatusMessage = $"❌ {ex.Message}"; }
        finally { IsAnalyzing = false; }
    }
    private bool CanRunAnalysis() => !IsAnalyzing && !string.IsNullOrEmpty(SelectedImagePath);
}
```

---

## 4. Avalonia XAML 模式

> ⚠️ 本節原有 MainWindow / Step1View 的逐行 XAML 範例已移除——**示意用途，實際版面一律以對應 `.axaml` 為準**
> （範例曾與現況嚴重脫節：主視窗已改為 dashboard + 側欄 5 頁導覽，非舊步驟按鈕版）。

現行 XAML 慣例（讀 `Views/*.axaml` 時的背景知識）：

- **單一主視窗**：`MainWindow.axaml` 內以 `IsVisible="{Binding IsXxx}"` 切換 5 個內容 Panel
  （主控台 dashboard / 相機工作台 / 檢測複判 Step1View / 缺陷分類 DefectSort / 系統設定），各 View 以
  `<views:XxxView DataContext="{Binding Xxx}"/>` 內嵌，**不另開視窗**（例外：RemoteImageBrowserView 為 modal 對話框）。
- **主題 token**：顏色/圓角/字體全走 `{DynamicResource ...}`（`Styles/ThemeConsole.axaml` / `ThemeLab.axaml`），
  頂列 A/B 鈕即時換膚（`MainWindow.axaml.cs` 抽換 MergedDictionaries[0]）。
- **Compiled bindings 預設開**（csproj `AvaloniaUseCompiledBindingsByDefault=true` + 各檔 `x:DataType`）；
  少數複雜路徑檔案（RoiImageView / SingleCcdSetupView）標 `x:CompileBindings="False"` 用反射綁定。
- 版面用等比 `Grid`/`DockPanel`（非 Canvas 絕對座標，因 Mac Retina/縮放）。

---

## 5. Zone 參數編輯（手寫資料驅動表單，對齊 DetectRoi 32 欄）

> ⚠️ **無 AvaloniaPropertyGrid、非 54 參數**。表單源自 legacy `frmIpParamEditor`：
> 左 ROI 位移(+/-)、中 **34 列參數**（27 列 legacy ＋ SUB/融合/LSC 新欄 7 列；每列 CheckBox + Label +
> 輸入(TextBox/ComboBox) + Update）、右多 ROI 勾選，底部 Clear(粉)/Select(綠)/Update Chk(金) 批次鈕。
> 資料來源綁 `RecipeStore`（單一資料來源）。**獨立頁現無導覽入口**——同一份 `ParamRows` 由工作台 Step 4
> 內嵌的 `SingleCcdSetupView`「進階參數」摺疊面板直接呈現。

```
ParamRow（資料驅動）：以反射代理選中 ROI 的欄位，訂閱 PropertyChanged 即時同步回 ZoneSettingModel。
IP 端未消費的參數（AlgorithmWay/Blob* 等）標「IP待接」。閾值列為 BrightThreshold/DarkThreshold。
```

---

## 6. 從 Reference 遷移的對照

| Reference 來源 | control/src/ 目標 | 方式 |
|---------------|-----------------|------|
| `PrjCfAoi/Class/MainProc.cs`（TCP server 部分）| `Controllers/UpstreamServer.cs` | 🔧 移除 MIL/Camera |
| `PrjCfAoi/Class/MainProc.cs`（流程協調）| （**未建此檔**：職責由 `Controllers/UpstreamWiring.cs` + 各 ViewModel 分擔）| 🔧 改為 TCP 呼叫 |
| `ClibCf/Recipe.cs` | `Models/RecipeModel.cs` | 🔧 保留 XML 格式 |
| `ClibCf/JudgeResult.cs` | `Models/DefectResultModel.cs` | 🔧 加 JSON 反序列化 |
| `PrjAoiSettingEditor/frmIpParamEditor.cs` | `Views/ZoneParamEditorView.axaml` | 🔧 WinForms → Avalonia 手寫 34 列資料驅動表單（非 PropertyGrid）|
| `PrjAoiSettingEditor/frmSortDefect.cs` | `Views/DefectSortView.axaml` | 🔧 改遠端命令 + 小圖人工分類 |
| `PrjCfAoi/frmCfAoi.cs` | `Views/MainWindow.axaml` | 🔧 重新設計，移除 MIL Display |
| MilNetHelper, CamProc, AiProc | — | ❌ 完全移除 |

---

## 7. 連線設定（appsettings.json）

```json
{
  "UpstreamServer": { "ListenPort": 8787, "Optional": true },
  "Nodes": {
    "IpOffline": { "Host": "addis-b850m-ds3h.tailffdb68.ts.net", "Port": 8200, "Mode": "offline-tcp" },  // 開發用
    "IpOnline":  { "Host": "192.168.10.11", "Port": 8200, "Mode": "online" },        // 舊規劃，未用
    "IpSpark":   { "Host": "192.168.3.1",   "Port": 8200, "Mode": "rdma-process" },  // 產線 IP（經 Grab 轉送）
    "GrabA":     { "Host": "192.168.10.21", "Port": 8100 }                           // 控制網直連 Grab
  },
  "ActiveIpNode": "IpSpark",
  "ExtraIpNodes": [],
  "Autotune": { "PitchHintUmX": 0, "PitchHintUmY": 0, "UmPerPx": 0 },   // pitch 提示（L8B UmPerPx = 8）；0 = 純自動量測                       // 55 台平分到兩台 Spark 時列第二台（例 "IpSpark2"）：LOAD_RECIPE 全送、GET_RESULT 合併、CF_READY 全連上                // 網路拓樸見 docs/CLAUDE.md §2「實機網路與 IP 配置」
  "Grab": { "FramesPerPanel": 0 },          // CF_GRAB_START 帶給 Grab 的每片張數；0=連續（生產應設 N）
  "RecipeIps": [ "IP0" ],                   // 配方可編輯的 IP/CCD 分區清單（多分區加 "IP1"…；預設留空防 config 疊加重複）
  "Paths": {
    "RecipeDir": "~/cf-aoi/recipes",
    "OutputDir": "~/cf-aoi/output",
    "ImageDir":  "~/cf-aoi/test_images",
    "RemoteImageDir": ""                    // 「從 IP 載入」遠端瀏覽起始目錄（IP 機路徑；空=IP 工作目錄）
  },
  "ShareSetting": {                         // 全域旗標（=legacy ShareSetting.xml；SaveShareSetting 只覆寫此節點）
    "SaveSourceImage": false, "DebugAlgorithm": false, "AiRootPath": "",
    "TuningRecipe": false, "SaveFullImage": false, "BypassAlignment": false
  }
}
```

---

## 8. 建置與執行

```bash
# Linux / macOS
cd ~/cf-aoi/control/src
dotnet run                    # 開發模式
dotnet build -c Release       # 建置

# Windows（同一份程式碼）
dotnet publish -r win-x64 --self-contained -o publish/

# 打包成單一執行檔（Linux）
dotnet publish -r linux-x64 --self-contained \
    -p:PublishSingleFile=true -o publish/
```

---

## 9. 不變式

1. **上位機協議 = `CF_` 前綴 / port 8787 / `|` 分隔 / 9 參數回應**。舊文件的 `LoadRecipe|RECIPE|PANEL`
   （port 8000 簡化介面）**已作廢**。
   ✅ **狀態：已接線啟動**——2026-06-19 `UpstreamWiring.Bind` + `Start()`（`MainWindowViewModel` ctor）；
   2026-07-21 觸發鏈 CF_LOAD_RECIPE→IP+Grab 預熱、CF_GRAB_START/CF_STOP→真 Grab；2026-07-31 生產迴圈端到端 **L3**。
   驗證：`--selftest upstream`/`grabtrigger` = L2、`scripts/upstream_simulator.py` 端到端 = L3。
   ⚠️ **真上位機協議認帳（欄位/序列/μm 是否如實機預期）= L4 仍做不了**；#26 BypassAlignment 未做。
   **2026-12-06 舊版對照修正**（docs/review/legacy_parity_2026-12-06/）：CF_CHECK_ALIGN 回 `OK|Cs_AlignSet|0|0`（各台在 Spark 內自行對位，
   對位失敗的台由 CF_GET_RESULT 第 3 參數回報）、CF_SET_ALIGN 驗參數同舊版；CF_LOAD_RECIPE 配方不存在 / 要對位但樣板缺 → ERR（不再自動生成）；
   命令重入 → `ERR busy: already in CF_xxx`（CF_READY / CF_STOP 不擋）；CF_GET_RESULT 每台一筆（P1 = CCDnn、P2 = 該台缺陷加總）。驗證 `--selftest upstream`。
2. **RecipeInfo.xml 格式凍結**，不可改 Schema（= legacy `Recipe`，閾值欄位 `BrightThreshold`/`DarkThreshold`，
   非 ThB/ThD）。演算法域走**三域守門**（`<M_AlgorithmWayCompare>` 權威：SUB / DIV-voting 融合 / DIV；
   `<AlgorithmCompare>` 為 stale 欄位，無法判定或域值錯配一律拒載）——完整規則見 `docs/CLAUDE.md` §5。
3. 連線失敗不阻塞啟動（UpstreamServer, IpClient, GrabClient 都靜默重試）。
4. 自動生成的配方顯示黃色 ⚠ 警告，直到使用者確認 PitchX/PitchY。
5. `appsettings.json` 無任何 hardcode 位址。
6. ViewModel 不直接存取 TCP，透過 Controllers 層呼叫。
7. **Model 線上名稱（XML element / JSON key）須與 IP 實際輸出 byte 對齊**：
   - `DefectResultModel`/`RoiResultModel`/`DefectModel` ↔ IP `result_saver.cpp` 的 JSON key 與
     legacy `JudgeResult` XML element（`GC_X/GlobalPosX/Size/Type/GL_Mean/...`，GPU 無的填 0/-1、`Filter="NoFilter"`）。
   - `ZoneSettingModel` ↔ legacy `DetectRoi`（**32 欄**，`BrightThreshold→BTH`、`DarkThreshold→DTH`）。
   - 用 `[XmlElement]`/`[JsonPropertyName]` 映射，C# 屬性可用**慣用名**。
8. **配方單一資料來源（single source of truth）**：主視窗 Recipe 區 / Step1 快速調參 / ZoneParamEditor
   共用同一份 `RecipeStore`（`PrimaryZone` = `Recipe.DetectRoiList[0]`）；任一處修改其他即時反映，
   切換配方一起重載。**不可**各 View 各自載入獨立副本（會不同步）。
9. **跨平台（Mac/Windows/Linux 同一份程式碼）**：影像用 **SixLabors.ImageSharp + Avalonia Bitmap**，
   **不用 OpenCV**；路徑一律 `Path.Combine` + `~` 展開（`RecipeService.ExpandPath`），不寫死分隔線。
10. **network-clean**：跨機（Mac↔Linux）不共用檔案系統。`LOAD_RECIPE` 送配方 **XML 內容**（非路徑）；
    Step1 結果走 TCP 回傳；DefectSort 缺陷小圖以 **PNG bytes(base64)** 經 TCP 取回。
    `IpClient` 的 TCP 讀取**整行累積 bytes 後一次 UTF-8 解碼**（不可逐 byte→char，否則中文亂碼）。
11. **連線心跳偵測**：`ConnectionManager` 每 2.5s `CHECK_HEALTH`（5s 逾時、**連續 2 次失敗才判斷線**＝★8
    實測門檻；IsBusy 時跳過視為存活），失敗→紅燈 + 自動重連（避免「假綠燈」靜默失效）。Grab / 上位機同此架構。
12. **UI 佈局**：2026-07-31 起為 **dashboard + 側欄 5 頁 + 相機工作台五步驟動線**（已非早期「1:1 複製舊版」；
    版面見 docs/control_程式完整說明.md §6）。保留的原則：等比 `Grid`（**非 Canvas 絕對座標**，因 Mac
    Retina/縮放）；尚無對應功能的按鈕一律 `IsEnabled=False` + tooltip 說明緣由。
13. **AI 現況**：IP 端 RF 模型已載入但**暫不使用**（TrueDefect 樣本不足）。缺陷分類靠 **DefectSort 人工標
    TrueDefect/Particle**（即時持久化 + classification.json），結果即未來 AI 重訓的標註資料。
14. **每台 CCD 各自配方（自動調整，2026-12-04）**：`<RecipeDir>/<配方>/IPnn/RecipeInfo.xml`（nn = camId，兩位數）與 `IP0`
    預設並存；CF_LOAD_RECIPE / 手動載入時 `RecipeService.LoadCamRecipeXmls` → LOAD_RECIPE `cam_recipes`（IP 端 ip/CLAUDE.md 不變式 25）。
    沒有 IPnn 資料夾 = 行為同舊版。略過清單 `Grab.BypassCcds` 由自動調整「套用」寫回 appsettings（`ConfigLoader.SaveBypassCcds`）。
15. **裝機設定三步驟（2026-12-05）**：① 相機 IP 與綁定 → ② 運算分配 → ③ 自動調整。Camera n = 名稱 `CCDnn`（GigE DeviceUserID）
    = Grab cam_id；IP 規則上排 `192.168.5.nn`、下排 `192.168.4.nn`（與 tools/cam_align/provision.py 一致）。相機掃描 / 設定一律經
    **Grab 主機的節點代理**（`CAMNET`，GVCP 廣播，不靠 pylon/eBUS，Basler + iPORT 一次掃到）——Control（原生 Windows 11）不裝任何
    相機 SDK 或額外套件。② 套用寫每台 Grab 的 `~/cfaoi_config/rdma_dest_map.json`（代理 `ROUTES`；Grab 需帶 `--rdma-dest-map`、重啟生效）
    與 appsettings `ExtraIpNodes`。負載模型：每批處理 = Σ 該 Spark 各相機每張 ms；負載 = 每批 ÷ 每張週期（0.392 s @ 102 mm/s、40 mm/張）。
    驗證：`--selftest setup`。
16. **異常中心與不可假 PASS（2026-12-05；設計稿 Claude Design「CF-AOI 操作流程與異常排除」）**：`Services/IssueService.cs`
    （S/T/P 代碼、每張卡 = 發生什麼 / 這片會怎樣 / 你要做的 1-2-3（可帶按鈕）/ 即時紀錄）、主控台橫幅 + 清單 + 卡片。
    - CF_GET_RESULT：主 / 額外 IP 查不到 → **回 ERR `result unavailable: …`**（不可回 OK|空|0）；`PanelHealth` 讀 IP `panel_report` + `cam_align`、
      Grab `panel_report` → 缺張 / 遺失 / 對位失敗 / 取像中斷線的台**併入第 3 參數（未檢 = 待確認）**並開 P03/P04/P05 卡；缺陷達上限 → P06。
    - 結果檔讀不到（IP `defect_count = -1`：ResultInfo.json 缺 / 損毀 / 還沒寫完）→ **該台併入第 3 參數 + P12 卡，不可當 0 缺陷**
      （2026-12-08 盤點 F1；`UpstreamWiring.UnreadableCams`），下一片讀得到自動解除。
    - CF_LOAD_RECIPE / GRAB_START / STOP 失敗：ERR 訊息附人話原因（`UpstreamServer.LastError`，不含 `|`）；Grab ARM 失敗 = 回失敗（不再照回 OK）。
    - 驗證：`--selftest issues`（假節點）、`--selftest issues-live <grab> <ip> <recipes> [張數]`（實機）。
17. **多 Grab / 離線即時處理 / 降級運轉（2026-12-05；設計稿「主機與網路設定」「主機離線」「降級運轉」）**：
    - `ExtraGrabNodes`（Nodes 鍵，例 GrabB）：CF 取像命令送全部 Grab；`ConnectionManager.LinkChanged / HeartbeatMissed` 事件 →
      `ProductionMonitor`：第 1 次沒回應只記錄、連續 2 次判離線（P01 卡 + `OfflineDiagnoser` 三項檢查：ping / 節點代理 / 程式埠 → 依原因給步驟）；
      恢復 → 先重送配方（IP）/ 重新預熱（Grab），完成前 `PendingReload` 讓 CF_READY 回未就緒。
    - 降級（`Services/DegradeService.cs`）：A 停用相機（BypassCcds + GRAB_ARM `disabled`）、C 單 Spark（活著那台的 `AltRdmaDest` 第二接收埠 +
      改路由 + 重啟受影響 Grab + `Connection.Suspended`）、B 單 Grab（活著主機的 `AltUnit`/`AltNode` 接替程式，先確認看得到另一排相機）。
      先檢查（`PreCheck`）全過才能按；只在兩片之間切；恢復要人按。
    - 裝機設定 ⓪ 主機與網路：各主機代理 NETINFO / RESOURCE / NETTEST / NETSET（試套用 120 秒內沒確認自動還原；生產中鎖住）。
    - 驗證：`--selftest hosts`；`--snapshot <資料夾>` 含 ⓪ 主機與降級畫面截圖。

18. **紀錄落地（問題清單 C1，2026-12-05）**：三種日檔都在 `<程式目錄>/logs/`（`LogFiles.Dir`，`Services/LogService.cs`），
    UTF-8、一行一筆、保留 30 天（以**檔名日期**判斷；行程第一次建 LogService 時清，只刪這三種前綴 + 8 碼日期的檔）：
    - `control_<yyyyMMdd>.log`：LogService 每筆，`yyyy-MM-dd HH:mm:ss.fff [INFO|WARN|ERROR] 訊息`（訊息內換行寫成 `\n` 字面）；記憶體仍只留 1000 筆。
    - `issues_<yyyyMMdd>.jsonl`：IssueService 每個動作一行 JSON
      `{time,action:raise|update|note|resolve,key,code,title,what,count?,is_new?(raise/update),note?(note),resolved_by?(resolve)}`，中文不跳脫。
    - `cf_<yyyyMMdd>.log`：UpstreamServer 每則命令（成功 / 失敗 / 看不懂的 XML 都記），tab 分欄
      `時間\tfrom=IP:port\tms=耗時\treq=原始命令\tresp=原始回應`（**先落地再回覆**；ms = 收齊命令 → 回應備妥）。
    - 寫檔失敗**不影響程式**、**不可經 LogService 記錄失敗**（會遞迴）→ 只印 stderr（同訊息 60 秒一次）。驗證：`--selftest logging`。
19. **每個送 IP / Grab 的命令都有逾時（問題清單 A9/A10、K2，2026-12-05）**：`IpClient` / `GrabClient` 共用 `CommandLink`（IpClient.cs），
    逾時表 `CommandTimeouts`：心跳 CHECK_HEALTH 5 s、一般 15 s；IP LOAD_RECIPE / 送圖 / REVIEW_LOCAL_IMAGE / SORT_DEFECTS 60 s、小圖 / 預覽 30 s；
    Grab GRAB_ARM / GRAB_START 60 s、GRAB_STOP 40 s（Grab 自己 30 s）、LIST_CAMERAS / SET_CAM_MAP / TUNE_MEAN 30 s、LOAD_RECIPE 15 s。
    - 逾時 = 表值（可 `Timeouts.Set` 或 `SendCommandAsync(timeout:)` 覆寫）與呼叫端 ct 先到者；**等命令鎖的時間也算**。
      逾時丟 `CommandTimeoutException`，訊息固定「`<節點> <命令> 逾時 N 秒`」（節點 = Nodes 鍵，ConnectionManager 設定）。
    - 逾時 / 取消 / 讀寫錯 → **關掉這條連線**（晚到的回應不可被下一個命令讀到）、釋放鎖，由心跳重連。**不可**再寫無逾時的送命令路徑。
    - 心跳（K2）：命令佔用超過「該命令逾時 + 5 s」（無上限的命令 30 s）→ 該回合算失敗，照連續 2 次才斷線；斷線關 socket 放掉卡住的命令。
    - CF_GET_RESULT：IP 結果夾 15 s、`PanelHealth` 的 IP GET_STATUS 5 s 逾時 → 回 ERR；Grab CHECK_HEALTH 5 s 逾時只記錄。
    - 整片節拍（A9）：CF_GRAB_START 成功後 `PanelHealth.WatchPanel`，超過上位機 timeout_ms（沒給 40 s）Grab `panel_report.done` 仍 false →
      沒送滿的台開 P05（說明「取像逾時」），之後 CF_GET_RESULT 列待確認；連續模式（每片張數 0）不監看。不自動送 GRAB_STOP。
    - 驗證：`--selftest timeouts`（約 40 s）。
20. **維運小助手 / 網路健檢 / 接線檢查（2026-12-06；設計稿 Claude Design「CF-AOI 維運小助手」①–④）**：
    - 網路健檢 `Services/NetCheckService.cs`：純規則、不靠大模型、生產中可跑；6 層（本機網卡 / 設定檔 / ping / TCP 8100·8200·8300 / 8787 / 經代理），
      上一層壞下一層 skip；每項 ok·warn·err·skip＋實際值＋應為值＋一句怎麼修＋最可能原因；可修的附 `FixAction`（netset / restart / guide / wiring）。
      `NetPurpose.Classify` 是網段用途的唯一來源（裝機設定 ⓪ 共用）；`NetSetPolicy`：Control 自己連線的網卡改位址不試套用（必定被還原）。
    - 接線（④）：Grab 代理 `PLANT`（plantctl … --json）；JSON 欄位定義在 `Services/WiringReport.cs` 檔頭。apply 只在人員按確認後送 confirm=true。
    - 小助手 `Services/AssistantService.cs` + `ViewModels/AssistantViewModel*.cs` + `Views/AssistantPanel.axaml`（主視窗右側）：
      問答 / OCR 經代理 `LOOP chat/ocr`（先 spark-03 再 spark-02）；兩台都斷 → 問答停用，其餘照常；**幫我修只執行 FixAction、一律先確認，
      大模型回答只顯示不執行**；修完自動重跑健檢＋自我測試，全綠才「問題解決了」；一鍵停用；健康監看每分鐘（S01–S03 卡）。
    - 驗證：`--selftest netcheck`、`--selftest assistant`；截圖 `--snapshot <資料夾> --snapshot-only assistant`（示範資料，不連主機）。
21. **機台狀況（紅黃綠燈，2026-12-08；設計稿 Claude Design「CF-AOI 機台狀況監控」）**：`Services/HealthService.cs` 每 `Health.PollSeconds`（15 s）
    向每台代理要 `HEALTH`（代理端 `tools/node_agent/cfaoi_health.py` 背景取樣、分級；交換機由 `Health.SwitchAgent`（UpGrab）的代理經 console 唯讀讀）。
    - 燈號：整台 = 最差一項；`na`（讀不到）不影響燈號；變差連 2 次、變好連 3 次才換燈；代理連不上 2 次直接紅；舊版代理（不支援 HEALTH）= 黃。
    - 轉紅開 H01（`H01:<代理名>`）/ H02（交換機）/ H03（Control），離開紅自動解除。門檻覆寫 `Health.Thresholds` 隨 HEALTH params 送代理。
    - 介面：頂列下方燈列（每畫面都有）→ 按燈開 `health` 頁（`Views/HealthView.axaml`）。ISA-101：顏色只表狀態，數值與原因只在細項。
    - 驗證：`--selftest health`；Python `tools/node_agent/test_agent_health.py`；截圖 `--snapshot <資料夾> --snapshot-only health`（示範資料，綠黃紅 × A/B）。
22. **配方 / 設定一律安全寫入（2026-12-08 盤點 F2/F5：跑貨中配方消失、設定被洗掉）**：寫 RecipeInfo.xml、RecipeSetting.xml、
    DetectOptions.json、對位樣板、appsettings.json、machine_setup.json **只能經 `Services/AtomicFile`**（tmp → 落盤 → rename，舊的好檔留 `.bak`），
    不可 `File.Create` / `File.WriteAllText` 直接覆寫正式檔。
    - 讀到壞檔 / 正式檔不見 → 用 `.bak` 並還原（壞檔留 `.corrupt-時間`、log 警告）；**都壞 → 丟例外**，不可默默回預設參數
      （上位機路徑 = CF_LOAD_RECIPE 回 ERR；`LoadRecipeSetting(strict:true)`）。正式檔不見但有 `.bak` 時**不可走自動生成配方**。
    - appsettings 壞：啟動改用 `.bak` + C01 卡；都壞 → 以預設啟動 + C01（不能生產）；只改一個鍵的寫入在壞檔且無備份時**拒絕寫回**（原本會洗掉其他設定）。
    - 刻意刪除配方檔（自動調整還原版本）要連 `.bak` 一起刪，否則會被還原回來。
    - 驗證：`--selftest storage`。
