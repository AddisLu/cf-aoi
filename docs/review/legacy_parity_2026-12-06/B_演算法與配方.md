# 舊版 vs 新版 功能對照 — B：演算法（CudaCore）＋ Recipe／判定（ClibCf）

- 舊版根目錄：`/home/user/cf-aoi/Reference/PrjCfAoi/`（下表簡寫 `CudaCore/…`、`ClibCf/…`、`CamProc.cs` = `PrjCfAoi/Class/CamProc.cs`）
- 新版根目錄：`/home/user/Addis/cf-aoi`（main = bbb6355）
- 新版位置都已打開原始碼核對過。`CUDA_Kernel.cu` / `CUDA_KernelFunction.cu` 是 Big5 編碼，行號以原檔為準。
- 補充說明：舊版 Recipe 欄位的實際行為，主要寫在 `CamProc.cs:487-982`（prepareZoneConfig / runAlgorithm），所以表中會一併引用。
- 舊版正式流程：每個 DetectRoi 會依 frame 切成多塊（`CamProc.cs:1458-1535`），每塊**單獨**呼叫一次 CudaCore（ZoneConfig 只有 1 個 zone）。前處理用 MIL（Remap / Convolve），偵測用 CUDA，Blob 用 MIL，Rule 和 AI 在 C#。

## 對照表

### 一、DetectRoi（Recipe.cs）每個欄位

| # | 功能（白話） | 舊版位置（檔:行） | 新版位置（檔:行 或「無」） | 狀態 | 差異說明 / 風險 | 建議 |
|---|---|---|---|---|---|---|
| B1 | ROI 範圍 StartX/StartY/EndX/EndY | `ClibCf/Recipe.cs:39-49`；寬高 `CamProc.cs:1490-1491`（End 包含在內，+1） | `ip/src/config/zone_config_adapter.cpp:234-237`；`ip/src/main.cpp:317-327` zone_rect | 🟡 | 舊版 End **包含在內**（寬 = End−Start+1）；新版 `x2=EndX`、`y2=EndY` **不包含** → 每個 ROI 少最後一欄和一列。新版的 -1 代表全幅；舊版沒有這個用法。 | zone_rect 改成 End+1，或在文件寫明慣例不同 |
| B2 | 前處理 Remap（M_ImagePreproc=Ip_Remap，MimRemap M_FIT_SRC_DATA 對比拉伸） | `Recipe.cs:54`；`CamProc.cs:591-598` | `zone_config_adapter.cpp:190-191,204-206`；`gpu/gpu_pipeline.cpp:335-338`；`gpu/cuda_kernels.cu:1296-1327` | 🟡 | 只有 mode1（SUB）會做；mode2 有解析但不做；mode0 不讀。舊版是**直接改掉擷取 buffer**，所以存的缺陷小圖、AI 小圖、Sobel 那一輪，都是用拉伸後的影像；新版只拉伸 GPU 上的副本。min/max 的取樣範圍：舊版是 ROI∩frame，新版是 zone（可能含補邊）。沒有和 MIL 做過逐像素一致性驗證。 | 拿一張舊版 Remap 的輸出和新版比對 |
| B3 | 平滑 SmoothTimes（KernalFile，預設 Gau5x5/273） | `Recipe.cs:58`（預設 **1**）；`CamProc.cs:621-630` | `zone_config_adapter.cpp:192` 有解析；`gpu_pipeline.cpp:339` **只用 smooth_times2** | ❌ | 新版完全沒有 5×5 平滑（標頭註解自己寫「5×5 待補」）。舊版預設每個 ROI 都會做 1 次 → 沿用預設值的舊配方，到新版雜訊敏感度會不一樣。T550 自動調參配方是 0，不受影響。 | 補 5×5 kernel，或載入配方時遇到 SmoothTimes>0 就警告 |
| B4 | 平滑 SmoothTimes2（KernalFile2，預設 Gau3x3/8） | `Recipe.cs:61`；`CamProc.cs:632-641` | `cuda_kernels.cu:1329-1352`；`gpu_pipeline.cpp:339-342` | 🟡 | mode1 和 mode2 都有做；mode0 不做。係數是用 `[0,1,0;1,4,1;0,1,0]/8` **推回來的**，不是從 .mim 讀的（`cuda_kernels.cu:1328` 自己也註明了）。邊緣處理方式是直接複製邊緣像素，和 MIL 的 overscan 不同。 | 拿到原始 .mim 檔後核對係數 |
| B5 | 亮暗門檻 BrightThreshold / DarkThreshold | `Recipe.cs:65-67`；`CoreProcessor.cpp:185-188`；比較 `CUDA_Kernel.cu:172,180`（`>=ThB`、`<=ThD`） | `zone_config_adapter.cpp:147-148,173-231`；`cuda_kernels.cu:1182-1183` | 🟡 | SUB 的比較方式和舊版相同。新版多了三種值域的檢查，超出範圍就拒收配方（舊版什麼都收）。DIV 的意思變了：mode0 是 center/mean₈ 單次比值，mode2 是逐路比值投票，都和舊版 2-Way-UD-DIV 不一樣。另外新版**沒有**「在邊緣放寬門檻」（見 B14）。 | — |
| B6 | Sobel 第二輪偵測（SobelDetectEnable / SobelSmoothTimes(2) / SobelDark/BrightThreshold） | `Recipe.cs:71-82`（Enable 預設 **true**）；`CamProc.cs:668-725`（M_VERTICAL_EDGE_SOBEL → 用同一套演算法、換 Sobel 門檻 → 跟第一輪結果距離 <10px 的去掉 → DetectReason="vSobel"） | 無（`control/src/Models/ZoneSettingModel.cs:42-46` 只存不送；`ai_kernels.cu` 裡的 sobel 是 AI 特徵，不是這個） | ❌ | 舊版預設每個 ROI 都會再跑一輪「垂直邊緣」偵測，專門補抓垂直線狀缺陷。新版完全沒有。 | 列為品質缺口（June #19）；先確認正式配方有沒有開 |
| B7 | AlgorithmWay / AlgorithmCompare 字串（Awc_None 時用） | `Recipe.cs:86-88`；`CamProc.cs:538-542`；`CoreProcessor.cpp:100-183` | `zone_config_adapter.cpp:129,140`（只認 AlgorithmCompare=="DIV" → mode0）；AlgorithmWay **完全忽略** | ❌ | Awc_None 搭配 "SUB" → 新版拒收配方；搭配 "DIV" → 跑新的 mean₈ 比值演算法（舊版沒有）。2D-Rect、2D-Polygon-Avg/Way、EdgeDetect 這些幾何模式都沒了。 | 見 B72–B79 |
| B8 | M_AlgorithmWayCompare=Awc_8_Way_Star_Sub | `Recipe.cs:31`；`CamProc.cs:533-536` | `zone_config_adapter.cpp:136,173-195` → mode1 `cuda_kernels.cu:1140-1188` | ✅ | 內部像素忠實移植：方向順序、3×3 SAD、比較方式都相同。邊緣處理見 B70。 | — |
| B9 | Awc_4_Way_Arrow_Sub（**舊版 enum 預設值**）／Awc_2_Way_UD_Sub／Awc_2_Way_RL_Sub | `Recipe.cs:19-27,91`；`CamProc.cs:503-526` | `zone_config_adapter.cpp:136`（名稱含 "sub" 一律當 mode1 **8 方向**） | 🟡 | **不會報錯，直接換演算法**：4 路或 2 路的配方被拿去跑 8 路投票。路數不同，ChooseAmount 的意義也跟著變，靈敏度明顯不同。`gate_verify.cpp:243` 還把 4-Way-Arrow-Sub 被收下當成合法情況來測。 | 補 2/4 路 kernel，或遇到非 8-Way 的 SUB 就拒收或明確警告 |
| B10 | Awc_2_Way_UD_Div | `Recipe.cs:25`；kernel `CUDA_Kernel.cu:207-458`（上下兩路逐路比值投票，CV=比值×100） | `zone_config_adapter.cpp:137-140` → mode2 8 路比值投票＋暗區棄權（dark_eps=40）＋多尺度 | 🟡 | 路數、棄權規則、多尺度都和舊版不同，結果不會一樣。 | 同 B9 |
| B11 | Awc_4_Way_Arrow_Div／Awc_2_Way_RL_Div（以及字串模式 8-Way DIV、2D-Diamond、2D-Rect DIV） | `CoreProcessor.cpp:119,130,141,148-152,163`；kernel 分派 `CUDA_Kernel.cu:2983-3023` **沒有** 2100/10100/20100/30000/30100/31100 這幾個 case | 新版 mode2 會正常偵測 | ❓ | **舊版選這些模式時，實際上一顆缺陷都不會出（偵測空跑）**。新版會正常偵測 → 同一份舊配方換到新版，可能突然大量 NG。 | 請現場確認舊正式配方有沒有用到這些 enum |
| B12 | Adjustment（GPU 前置函式 ImageCalibration / Smooth3x3 / Smooth5x5） | `Recipe.cs:94`；`CamProc.cs:565-566`；`CoreProcessor.cpp:65-77`；`CUDA_Inspect.cu:208-280`；kernel `CUDA_Kernel.cu:2508-2612` | 無（autotune 寫 `<Adjustment />`） | ❓ | 新版完全不讀。舊版的 ImageCalibration 要用 `pImgCoe_h`，但 CoreProcessor 從來沒設定它（`CoreProcessor.cpp:81-85`）→ 一旦啟用就會讀到亂資料；Smooth3x3/5x5 則可以正常用。 | 確認正式配方是否填過 Adjustment；有填就補 |
| B13 | PitchTime（每個方向比對幾個 pitch 倍數） | `Recipe.cs:96`；kernel 上限 MAX_PITCHTIME=5（`CUDA_Kernel.cu:2691`、`CUDA_Func.h:261`） | `zone_config_adapter.cpp:176,199`（<1 改成 1）；`cuda_kernels.cu:1365,1274` | 🟡 | 新版沒有上限 5（舊版會被夾到 5）。下限處理不同（舊版 0 會出現怪異行為）。 | 補上限 5 |
| B14 | **ChooseAmount**（至少幾路超標才判缺陷） | `Recipe.cs:98`（預設 **-1**）；`CUDA_Kernel.cu:2761-2764`：≤0 → **所有路都要超標**；大於總路數 → 夾到總路數 | `zone_config_adapter.cpp:177-179,200-203`（<1 改成 **1**）；`cuda_kernels.cu:1366,1185`；Control 預設 -1（`ZoneSettingModel.cs:53`） | 🟡 | **意思相反**：舊版 -1 = 全部路都要超標（最嚴）；新版 -1 會變成 1 = **任一路超標就算**（最鬆）→ 大量誤判 NG。另外大於 8×PitchTime 時，新版**永遠不會觸發** → 一顆都抓不到，而且不報錯（mode1）。 | 改成舊版規則：≤0 → 總路數；大於總路數 → 夾到總路數 |
| B15 | PitchX / PitchY | `Recipe.cs:100-102` | `zone_config_adapter.cpp:151-152` | ✅ | 預設值不同（舊 100/19，Control 26/19），但讀進來的值照用。 | — |
| B16 | SearchX / SearchY（3×3 SAD 局部最佳匹配） | `Recipe.cs:104-106`；`CUDA_KernelFunction.cu:204-242`；上限 5（`CUDA_Kernel.cu:2687-2688`） | mode1/2：`cuda_kernels.cu:1115-1137`（同一套 SAD）；mode0：`zone_config_adapter.cpp:155` 只取 SearchY 夾 0..2，**只搜垂直方向、挑最接近中心的灰階值** | 🟡 | mode1/2 和舊版相同，但沒有上限 5。mode0 的搜尋方式和舊版完全不同，SearchX 被忽略。 | 補上限；在文件寫明 mode0 的語意 |
| B17 | **EdgePassRatio / EdgePassThreshold**（像素在 pattern 邊緣時放寬門檻） | `Recipe.cs:108-110`（預設 0.5 / **32**，也就是預設開著）；`CUDA_Kernel.cu:2694-2706`（`ThB,ThD *= 1+Ratio`）；`CUDA_KernelFunction.cu:3-202`（7px 梯度 ≥ Threshold 就算邊緣） | 無（autotune `tools/autotune/recipe_writer.py:58-59` 有寫值，但 IP 不讀） | ❌ | 舊版預設在 pattern 邊緣把門檻放寬 1.5 倍；新版沒有 → 邊緣誤判變多，或門檻得調更嚴、連帶漏檢。舊版 `Check_isEdge` 本身也有 typo（`:138` 的 idxX>SizeY）。 | 補放寬機制；June #29d 的描述要更正（見文末） |
| B18 | BlobMaxSize | `Recipe.cs:114`；`CoreProcessor.cpp:600-603`（**先合併、再**過濾） | `defect_rules.h:89-97`（**先**過濾）；另外 GPU 有**寫死的 300px 上限**：`cuda_kernels.cu:817-818` + `:1576` 呼叫時帶 `1, 300, 5.0f` | 🟡 | **大於 300px 的缺陷在 GPU 端就被丟掉**（mode1/2 和 mode0 非 cascade 路徑都會），配方設 100000 也沒用；mode2 多尺度專門補大顆缺陷，效果也被這個上限抵銷。0 的意思：舊版 = 全部濾掉，新版 = 不限。 | 把 GPU 的 min/max/aspect 改成可由配方設定（code_review I3） |
| B19 | BlobMinSize | `Recipe.cs:117`；`CoreProcessor.cpp:606-609`（合併**之後**才過濾） | `defect_rules.h:92`（合併**之前**就過濾） | 🟡 | 順序相反：舊版允許「小碎片合併後超過 Min」再保留；新版碎片先被丟掉 → 碎裂型缺陷會漏。 | 順序改回先合併後過濾 |
| B20 | BlobElongation（M_ELONGATION > 門檻就排除） | `Recipe.cs:120`；`CoreProcessor.cpp:379-393,495-509` | 無（GPU 寫死的 aspect/density 規則 `cuda_kernels.cu:823-829` 是另一套） | ❌ | June 差距表**漏列**。預設 100 等於不作用，但配方可以調。 | 補 |
| B21 | BlobFeretElong（M_FERET_ELONGATION > 門檻就排除） | `Recipe.cs:123`；`CoreProcessor.cpp:363-377,479-493` | 無 | ❌ | June 差距表**漏列**。 | 補 |
| B22 | BlobDarkMergeDistance / BlobBrightMergeDistance（亮、暗各自合併） | `Recipe.cs:126-129`；`CoreProcessor.cpp:434-444,550-560` | 無 | ❌ | — | 補（June #29c 寫成全部都缺，現在只缺這兩個） |
| B23 | BlobAllMergeDistance（亮暗一起合併 → PointMergeAll） | `Recipe.cs:132`；`CoreProcessor.cpp:575-592`；`DefectMerge.cpp:8-148` | `zone_config_adapter.cpp:160`；`defect_rules.h:99-135` | 🟡 | 新版**只合併同一種**（亮和亮、暗和暗），舊版的 All 是亮暗**跨類型**合併。距離判斷舊 `<`、新 `<=`；舊版會把 double 截成 int。舊版是單一種子、不連鎖合併，而且依嚴重度排序；新版用 union-find 連鎖合併。合併後的中心點：舊版用 Size×CV_Mean 加權，新版用 bbox 中心。合併後的類型名稱（PointMerge*）也不見了。預設 1：舊版幾乎不會合併，新版會合併相鄰的。 | 依舊版語意重寫，或在文件寫明差異 |
| B24 | 對位位移套用到 ROI（SetAligned / Aligned*）＋超出邊界時夾回 | `Recipe.cs:135-151`；`CamProc.cs:1327-1381`（夾到 IndentLeft/Right 和 frame 範圍，並寫 WarningLog） | `ip/src/config/zone_config_adapter.h:116-149`；`main.cpp:317-327` | 🟡 | 位移套用方式相同。新版夾回邊界時**不寫警告**，也沒有 Indent 的概念。 | 夾回時補一行 log |
| B25 | IsDetected（沒用到的欄位） | `Recipe.cs:135` | — | ⚪ | 舊版也沒用。 | — |
| B26 | DetectRoi.CopyFrom（複製參數） | `Recipe.cs:153-197` | `ZoneSettingModel.cs:85-93` | ✅ | — | — |

### 二、AlignRoi、DetectIoi、AiGroup

| # | 功能（白話） | 舊版位置（檔:行） | 新版位置（檔:行 或「無」） | 狀態 | 差異說明 / 風險 | 建議 |
|---|---|---|---|---|---|---|
| B27 | 對位參數 AlignEnable / PatternPath / ReferX/Y / SearchWidth/Height | `Recipe.cs:227-249`；`CamProc.cs:307-342,388-465`（MpatFind 角度 ±180°、ACCEPTANCE 50）；`:1145-1151` 把 pattern 複製到輸出夾 | `ip/src/control_server.cpp:306-322`；`ip/src/align_engine.h:36-58`（matchTemplate 角度 ±3°、門檻 0.6）；`control/src/Models/RecipeModel.cs:13-21` | 🟡 | 舊版搜尋角度 ±180°，新版只有 ±3°；分數門檻 0.5 → 0.6。pattern 從「檔案路徑」改成 Control 傳 golden_png_base64。不會再把 pattern 複製到結果夾。 | 確認現場面板擺放角度範圍 |
| B28 | AlignResultSave（存 CheckAlign.tif） | `Recipe.cs:233`；`CamProc.cs:467-471,1769` | 無（`RecipeModel.cs:16` 只存不用） | ❌ | 對位失敗時沒有影像可以追查。 | 補存對位搜尋窗影像 |
| B29 | 興趣區 DetectIoiList（固定區域存圖） | `Recipe.cs:206-225`；`CamProc.cs:1547-1614` | `zone_config_adapter.cpp:276-295`；`ip/src/result_saver.cpp:403-416,505-527` | 🟡 | 檔名從 `Interest\Interest_{Ip}_Slice_Roi_Run_X_Y_Dr.bmp` 改成 `Ioi_{ip}_{idx}_X_Y.png`，資料夾也不同。新版只有在 save_patches 開啟時才存。XML 的 IoiInfo 結構不同（新版是平鋪的 StartX…，沒有 M_DetectIoi，DefectInfoList 是空的）。 | 如果上位機或人員會用到，就把檔名改回舊格式 |
| B30 | AiEnable（每份配方可開關 AI） | `Recipe.cs:283-284`、`RecipeSetting.cs:74`；`CamProc.cs:851-853,1113-1124` | 無每配方開關（只有命令列 `--use-ai`，`main.cpp:1931`） | ❌ | AI 預設停用（不變式 13），屬已知決策。 | 依 June #24 |
| B31 | AiModelPath（ONNX 模型，CSP-ResNet） | `Recipe.cs:286-288`；`CamProc.cs:862-865` | 無（`ip/src/ai/tensor_core_classifier.h` 是 24 維特徵 + RF/MLP，模型目錄固定） | ❌ | 模型種類完全不同。 | — |
| B32 | OkAiScoreThreshold（AI 判 NG 但分數 < 門檻就改判 OK） | `Recipe.cs:290-291`；`CamProc.cs:891-904` | 無 | ❌ | June #24 只列了模型管理 UI，**這段判定邏輯沒列**。 | 補登 |
| B33 | AiMappingList（AI 類別編號 → 類型名稱 → 是否判 OK） | `Recipe.cs:257-294`；`CamProc.cs:867-909` | 無 | ❌ | 同上，June 漏列。 | 補登 |

### 三、RecipeSetting（RecipeSetting.cs）每個欄位

| # | 功能（白話） | 舊版位置（檔:行） | 新版位置（檔:行 或「無」） | 狀態 | 差異說明 / 風險 | 建議 |
|---|---|---|---|---|---|---|
| B34 | RecipeName / InitRecipeName | `RecipeSetting.cs:14,99-102` | `control/src/Models/RecipeSavingModel.cs:14`；IP `zone_config_adapter.cpp:109`（從 RecipeInfo 讀 `<RecipeName>`，但舊版 RecipeInfo 沒有這個 tag → 會用預設值） | ✅ | 名稱由 LOAD_RECIPE 參數帶進來。 | — |
| B35 | MaxSaveDefectCount（NG 小圖最多存幾張） | `RecipeSetting.cs:20`；`CamProc.cs:971-978` | `control_server.cpp:604`；`main.cpp:2200,2947`（max_patches） | 🟡 | 「存哪 N 張」不同：舊版缺陷依 Size×CV_Mean **由重到輕**排序（`CompareDefectValue.cpp:8-29`），新版依 label 掃描順序（`gpu_pipeline.cpp:470-480`）→ 超過上限時，留下來的不是最嚴重的。計數範圍：舊版是同一片面板所有 frame 累計，新版是單張。 | 截斷前先依嚴重度排序 |
| B36 | MaxSaveAiOkCount | `RecipeSetting.cs:23`；`CamProc.cs:946-957` | 無（`RecipeSavingModel.cs:16` 只存） | ❌ | 依賴 AI，AI 停用就沒有意義。 | 跟 AI 一起處理 |
| B37 | MaxSaveRuleOkCount（Rule 改判 OK 的小圖最多存幾張） | `RecipeSetting.cs:26`；`CamProc.cs:958-968` | 無 | ❌ | 新版 Rule 改判 OK 的缺陷**直接丟掉**（`defect_rules.h:70-71`），不存圖、不記錄。 | 見 B44 |
| B38 | MaxDefectCountPass（NG 超過就停止檢測） | `RecipeSetting.cs:30`（預設 10000）；`CamProc.cs:1504-1510`（同一片面板、同一 IP，所有 frame 累計 NG 數，在下一個 ROI 開始前檢查） | `main.cpp:1275-1282`（單張影像內累計，跳過剩下的 zone）；`main.cpp:2877-2879`（連續爆點才停算）；Control 預設 1000（`RecipeSavingModel.cs:21`） | 🟡 | 累計範圍不同（整片面板 → 單張影像），預設值不同，判斷用的數字也不同（舊版是扣掉 AI/Rule OK 後的數，新版是過濾後的數）。 | 在文件寫明 |
| B39 | SaveDefectWidth / SaveDefectHeight（小圖尺寸） | `RecipeSetting.cs:33-36`；`CamProc.cs:927-944` | `control_server.cpp:605-606`；`result_saver.h:106` | ✅ | 格式從 bmp 改成 png（存檔面向另案）。 | — |
| B40 | AiDefectWidth / AiDefectHeight（AI 小圖尺寸，**也是 MeanLow 的取樣窗**） | `RecipeSetting.cs:39-42`；`CamProc.cs:795-814,821-822` | 無（`RecipeSavingModel.cs:28-29` 只存） | 🟡 | 新版 Rule 的 MeanLow 改用 SaveDefect 尺寸取樣（`defect_rules.h:41-42,64-69`）→ 兩個尺寸設不一樣時，判定結果就不同。 | MeanLow 改用 AiDefect 尺寸 |
| B41 | SaveAiTrain（自動存 AI 訓練小圖） | `RecipeSetting.cs:45`；`CamProc.cs:923,952-976` | 無（DefectSort 由人工事後分類） | ❌ | 和 June #24 相同（部分替代）。 | — |
| B42 | KernalFile/KernalValue、KernalFile2/KernalValue2（自訂平滑 kernel） | `RecipeSetting.cs:50-60`；`CamProc.cs:1071-1096`（舊版 bug：載入 File2 時檢查的是 File 存不存在 `:1086`） | 無（3×3 係數寫死在 `cuda_kernels.cu:1329-1341`；`RecipeSavingModel.cs:31-34` 只存） | ❌ | 換了 kernel 檔，新版也不會跟著變。 | 支援讀 kernel 係數 |
| B43 | **BypassEdgeX / BypassEdgeY**（邊緣缺陷略過） | `RecipeSetting.cs:65-68`（預設 **50**）；`CamProc.cs:732-736`：以**每塊 ROI∩frame** 的四邊為準，嚴格 `>` | `defect_rules.h:50-55`（以**整張影像**四邊為準，`<=`）；預設 0（`RecipeSavingModel.cs:37-38`） | 🟡 | 舊版在**每個 ROI 邊界、每個 frame 接縫**都會略掉 50px；新版只略掉整張影像的邊。ROI 在影像內部時，略過的範圍完全不同 → 新版在 ROI 邊緣會多報（舊版有略過），或要另外靠 kernel 邊緣死區（B70）。June #32 寫「對齊 legacy」**是錯的**。 | 依舊版語意改成以 ROI 為準 |
| B44 | ImageRuleEnable（Rule 改判開關） | `RecipeSetting.cs:77`；`CamProc.cs:818` | `defect_rules.h:38`；`control_server.cpp:611` | ✅ | 開關本身相同。 | — |
| B45 | MeanLowThreshold（Rule：小圖灰階平均 < 門檻 → 改判 OK） | `RecipeSetting.cs:80`；`CamProc.cs:820-836`（記 RuleType="MeanOK"、MeanValue，存到 MeanOK 子夾，RuleOkCnt+1） | `defect_rules.h:64-71`；`control_server.cpp:612` | 🟡 | ① 取樣窗尺寸不同（B40）。② 靠近影像邊時：舊版把窗**往內移、保持原尺寸**，新版**直接裁掉**、窗變小。③ 改判 OK 的缺陷**直接丟掉**：不記 RuleType/MeanValue、不存圖、RuleOkCnt 永遠 0。④ **同名衝突**：`ZoneSettingModel.cs:71` 的 MeanLowThreshold 在 mode2 是 dark_eps（`zone_config_adapter.cpp:201`），意思完全不同。 | 保留改判紀錄；DetectRoi 那個欄位改名 |
| B46 | HdivWThreshold（高/寬 > 門檻 → 改判 OK） | `RecipeSetting.cs:83`；`CamProc.cs:825,837-846` | `defect_rules.h:59-61,70` | 🟡 | 計算公式相同；但改判 OK 的紀錄一樣被丟掉（同 B45 ③）。 | 同上 |
| B47 | **NgSizeThreshold** | `RecipeSetting.cs:86`；`CamProc.cs:873-880`：**只在 AI 判 OK 類別時**，面積 > 門檻才保留 NG（記 SizeNG） | `defect_rules.h:62-63`：面積 > 門檻 → **連 MeanLow/HdivW 也不適用** | 🟡 | 語意改了：舊版的 NgSize **不會**擋 Rule 改判；新版會擋。`rules_verify.cpp:84-91` 還把新語意寫成測試。June #16 寫「對齊」**是錯的**。 | 請使用者決定要不要沿用舊語意 |
| B48 | OfflineLoadImageFolder（離線讀圖資料夾） | `RecipeSetting.cs:91`；`CamProc.cs:1127-1130` | 無（改由 Control Step1 選資料夾） | ⚪ | 新架構已用別的方式取代（同 June #32）。 | — |

### 四、ShareSetting（ShareSetting.cs）每個欄位

| # | 功能（白話） | 舊版位置（檔:行） | 新版位置（檔:行 或「無」） | 狀態 | 差異說明 / 風險 | 建議 |
|---|---|---|---|---|---|---|
| B49 | TuningRecipe（空跑） | `ShareSetting.cs:14`；`CamProc.cs:1229-1236,1452-1454`：**不對位、不檢測** | `control_server.cpp:631`；`main.cpp:2190-2192`：GPU **照跑**、只是不寫磁碟；Control 標示停用卻照樣送出（`control/src/Models/ShareSettingModel.cs:22,28-32`） | 🟡 | 意思不同：舊版是「什麼都不做、只取像」，新版是「照常檢測但不存檔」。 | 在文件或 UI 寫清楚 |
| B50 | SaveSourceImage（存原圖） | `ShareSetting.cs:17`；`CamProc.cs:1428-1449,1643-1649` | `main.cpp:2174-2175,3125` | ✅ | 存檔細節屬另案。 | — |
| B51 | SaveFullImage（存合圖） | `ShareSetting.cs:20`；`CamProc.cs:1652-1657`（舊版已註解掉） | `ShareSettingModel.cs:23`（停用） | ⚪ | 舊版本來就沒作用。 | — |
| B52 | DebugAlgorithm（存每塊 ROI 的 Src/Proc/Cmp 中間影像） | `ShareSetting.cs:23`；`CamProc.cs:740-752` | 無（Control 拿來當「存全部缺陷小圖」，`ShareSettingModel.cs:18`；IP 雖有 `detect_mask`（`gpu_pipeline.h:79`），但沒有輸出成檔案） | ❌ | 新舊比對、調參時看不到中間的偵測遮罩。 | 補「存 mask 影像」的除錯開關 |
| B53 | BypassAlignment（略過對位，位移設 0） | `ShareSetting.cs:26`；`CamProc.cs:1259-1267` | 無（`ShareSettingModel.cs:24` 停用） | ❌ | 同 June #26。 | — |
| B54 | AiRootPath | `ShareSetting.cs:29` | `ShareSettingModel.cs:19` | ⚪ | AI 停用，用不到。 | — |

### 五、JudgeResult / DefectInfo（判定結果與輸出欄位）

| # | 功能（白話） | 舊版位置（檔:行） | 新版位置（檔:行 或「無」） | 狀態 | 差異說明 / 風險 | 建議 |
|---|---|---|---|---|---|---|
| B55 | DefectCnt / AiOkCnt / RuleOkCnt | `ClibCf/JudgeResult.cs:118-120`；`CamProc.cs:1542-1544` | `ip/src/result_saver.cpp:184-186,377-379` | 🟡 | AiOkCnt 和 RuleOkCnt **寫死 0**。 | 接上 B45 的改判紀錄 |
| B56 | JudgeResult.SaveDefectWidth / SaveDefectHeight | `JudgeResult.cs:122-123` | `result_saver.cpp:380-381` | ✅ | — | — |
| B57 | JudgeResult.M_AiGroup（把 AI 設定一起寫進結果檔） | `JudgeResult.cs:127`；`CamProc.cs:1225` | 無 | ❓ | 不確定下游有沒有讀這個欄位。 | 確認上位機 / 人員是否解析 |
| B58 | RoiInfo（RoiIndex、M_DetectRoi 參數快照、缺陷清單） | `JudgeResult.cs:93-102`；`CamProc.cs:1484-1537` | `result_saver.cpp:383-391` | 🟡 | 新版不寫 M_DetectRoi 參數快照。舊版每塊 ROI×frame 各一筆 RoiInfo（同一個 RoiIndex 會重複出現）；新版每個 zone、每張影像各一筆。 | — |
| B59 | 缺陷位置與大小：GlobalPos、GC、X/Y_Min/Max、Size、Width、Height | `JudgeResult.cs:12-19,47-52`；`CamProc.cs:762-792`；`BlobData.cpp:51-215` | `result_saver.cpp:46-69` | 🟡 | 舊版 X/Y_Min/Max 是「該塊」的區域座標；新版是全域座標。GC：舊版也是該塊的區域座標，新版是 zone 的區域座標。新版多了 _um、CcdIndex 兩個欄位。 | 在文件寫明座標系 |
| B60 | 缺陷類型 Type（DefectType，含 PointMerge*） | `JudgeResult.cs:21-30`；`CudaCore/DefectType.h:4-11` | `result_saver.cpp:66` | 🟡 | 新版只有 PointBright / PointDark。 | 隨 B23 一起處理 |
| B61 | Filter（FilterType） | `JudgeResult.cs:32-46`；`CudaCore/FilterType.h` | `result_saver.cpp:34`（固定 NoFilter） | ✅ | 舊版輸出的也都是 NoFilter（被過濾的已經移除）。 | — |
| B62 | CV_Sigma/Mean/Min/Max（比對差值統計，來自 Compare 影像） | `JudgeResult.cs:54-57`；`CUDA_Kernel.cu:189-204`；`CoreProcessor.cpp:426-429` | 無（固定填 0） | ❌ | 少了缺陷強度的資訊，也影響嚴重度排序（B35）和合併加權（B23）。 | 在 kernel 輸出差值 |
| B63 | GL_Sigma/Mean/Min/Max（缺陷區灰階統計） | `JudgeResult.cs:59-62` | 只有 GL_Mean（avg_brightness），`result_saver.cpp:68` | 🟡 | — | — |
| B64 | AiIndex / AiType / AiScore | `JudgeResult.cs:65-67` | `result_saver.cpp:53`（"待人工複核" / "NoSet"） | 🟡 | AI 停用（已知決策）。 | — |
| B65 | RuleType / MeanValue | `JudgeResult.cs:70-72` | 空字串 / -1 | ❌ | 見 B45。 | — |
| B66 | DetectReason | `JudgeResult.cs:75`（"" 或 "vSobel"） | `result_saver.cpp:67`（"Bright" / "Dark"） | 🟡 | 檔名的 Dr 段跟著不同。 | — |
| B67 | 小圖檔名、ImagePath、依判定分子夾（MeanOK / HwRatioOK / AiOK / AiScoreOK） | `CamProc.cs:830-925` | `result_saver.cpp:96-103` | 🟡 | 新版沒有子夾分類；bmp 改 png。RunIndex 意思不同：舊版固定 0（`CamProc.cs:1512`），新版是 zone 內流水號（`result_saver.cpp:388-390`）→ 檔名的 Run 段不同。 | 確認下游有沒有依檔名解析 |
| B68 | 結果 XML 序列化（TemplateXml、XmlSerializer） | `ClibCf/TemplateXml.cs:13-63`；`CamProc.cs:1639-1640` | `result_saver.cpp:372-416`（手寫 XML）＋ JSON | ❓ | 元素結構大致對齊，但沒有 xmlns，IoiInfo 結構不同，還多了幾個元素 → 舊的 XmlSerializer 反序列化能不能吃要另外驗。 | 用舊版的 JudgeResult 類別試讀一次 |
| B69 | DefectInfo.GetTooltips | `JudgeResult.cs:80-89` | Control UI（另案） | ⚪ | — | — |

### 六、CudaCore 內部流程與 kernel

| # | 功能（白話） | 舊版位置（檔:行） | 新版位置（檔:行 或「無」） | 狀態 | 差異說明 / 風險 | 建議 |
|---|---|---|---|---|---|---|
| B70 | **ROI 邊緣的處理**（舊版在 ROI 邊緣用「單邊、加倍距離」的方向補比，sub-zone 2~9） | `CUDA_Kernel.cu:2766-2980`（區塊劃分）；各模式的 Type 2~9，如 `:744-930` | `cuda_kernels.cu:1153-1160`（離邊 pitch×pt+search+1 內直接輸出 0）；補邊 `main.cpp:1140-1150` **只補碰到影像邊的那幾邊**，補的寬度 = 2×pitch+fast_search | 🟡 | 影像**內部**的 ROI 邊界有一圈死區（例：PitchX 100 × PitchTime 3 → 約 303px）；舊版這裡照樣能偵測。mode1/2 在 pt≥2 時，補邊寬度不夠蓋住 kernel 的 margin。kernel 註解寫「BypassEdge=50 ≥ pitch reach 52」，數字本身就是錯的。 | 依 algo_mode 算補邊寬度；內部邊界補單邊比對 |
| B71 | zone 太小（< 3×pitch×pt）→ 整塊不偵測 | `CUDA_Kernel.cu:2779-2781,2843-2846` | 無此判斷（只有 margin） | ⚪ | 舊版的這個限制在新版消失了。對新版來說是改善，不是缺。 | — |
| B72 | 2-Way-UD SUB kernel | `CUDA_Kernel.cu:28-205` | 無（被導到 8 方向，B9） | ❌ | June #9 | — |
| B73 | 2-Way-UD DIV kernel | `CUDA_Kernel.cu:207-458` | 無（被導到 mode2，B10） | ❌ | June #9 | — |
| B74 | 2-Way-RL SUB kernel | `CUDA_Kernel.cu:460-641` | 無 | ❌ | June #9 | — |
| B75 | 4-Way-Arrow SUB kernel（舊版 enum 預設） | `CUDA_Kernel.cu:643-1042` | 無（被導到 8 方向） | ❌ | June #9；而且不是「沒做」，是**不報錯直接換演算法**。 | 同 B9 |
| B76 | 8-Way-Star SUB kernel | `CUDA_Kernel.cu:1044-1564` | `cuda_kernels.cu:1140-1188` | ✅ | 內部像素等價；邊緣見 B70。 | — |
| B77 | 2D-Rect SUB kernel | `CUDA_Kernel.cu:1566-1863` | 無 | ❌ | June #9 | — |
| B78 | 2D-Polygon-Avg / Polygon-Way SUB kernel（含「遇到 0 灰階就跳過」的比對） | `CUDA_Kernel.cu:1865-2506`；`CUDA_KernelFunction.cu:244-309` | 無 | ❌ | June #9 | — |
| B79 | EdgeDetect 模式（51000，Algo_isEdge） | `CUDA_Kernel.cu:4-26,3017-3019` | 無 | ❌ | June #19 | — |
| B80 | 每次呼叫重新配置記憶體、H2D、前置函式、kernel、D2H、計時、錯誤碼 | `CUDA_Inspect.cu:89-364`；`CUDA_Func.h:269-295`；`CoreProcessor.h:181-195` | `gpu_pipeline.cpp:285-480`（常駐 buffer）；`cuda_kernels.h:27-35` CUDA_CHECK | 🟡 | 錯誤處理不同：舊版回錯誤碼（而且 CamProc 不檢查，`CamProc.cs:654`）；新版遇到 CUDA 錯誤直接 `exit(EXIT_FAILURE)`，**整個程序結束**。 | 確認程序掛掉後的重啟策略 |
| B81 | 一次 kernel 處理多個 zone（MAX_ZONECNT 10） | `CUDA_Kernel.cu:2643-2675`；`CoreProcessor.cpp:89-93` | 改成一個 zone 一張子影像（`main.cpp:1131`） | ⚪ | 舊正式流程本來就一次只送 1 個 zone。 | — |
| B82 | Blob 特徵（MIL：重心、面積、外框、Feret/Elong、灰階 Max/Min/Mean/Sigma） | `CoreProcessor.cpp:316-329`；`BlobData.cpp:51-270` | GPU CCL（8 連通，同類型才相連）＋ 統計：`cuda_kernels.cu:464-645,790-835` | 🟡 | 新版只有面積、外框、重心、平均灰階。 | — |
| B83 | **GPU 寫死的過濾規則**（舊版沒有） | — | `cuda_kernels.cu:817-829`、`:1576`（size 1–300；aspect>8 或 <0.125；aspect>5 且 density<0.3） | 🟡 | 細長刮傷、大顆缺陷在配方規則套用前就被丟掉；舊版會保留（除非 Elongation/MaxSize 設了才濾）。 | 改成可由配方設定（code_review I3） |
| B84 | 缺陷排序（Size×CV_Mean 由大到小） | `CudaCore/CompareDefectValue.cpp:8-29`；`CoreProcessor.cpp:437,553,583,650` | 改成 label 順序（`gpu_pipeline.cpp:470-480`） | 🟡 | 影響「存哪些圖」（B35）和輸出順序。 | 輸出前加嚴重度排序 |
| B85 | 亮暗標記與「亮優先」 | `CUDA_Func.h:239-240`；`CUDA_Kernel.cu:189-204` | `cuda_kernels.cu:1185-1186`（255 / 128） | ✅ | — | — |
| B86 | ZoneSetting.CheckValue、ZoneConfig.CheckValue、BaseConfig 加密讀寫、版本字串 | `ZoneSetting.cpp:41-169`；`ZoneConfig.cpp:40-77`；`BaseConfig.cpp` | 新版改用 zone_config_adapter 的值域檢查 | ⚪ | 舊正式流程不走這段（CamProc 在記憶體裡直接組 ZoneConfig，`CamProc.cs:487-569`）。 | — |
| B87 | ImageDataChar（MIL host buffer） | `ImageDataChar.cpp` | 新版 gpu_mem 用 zero-copy 或 pinned 記憶體 | ⚪ | 架構替換。 | — |
| B88 | 新版才有的功能（mode0 比值、cascade 兩段式、mode2 多尺度、LSC、補邊、row_norm、值域檢查） | — | `gpu_pipeline.cpp:304-379`；`main.cpp:1140-1214` | ⚪ | 舊版沒有。lsc_auto_calibrate 有解析但沒接上（`zone_config_adapter.cpp:79`）。 | — |

### 七、ClibCf 其他

| # | 功能（白話） | 舊版位置（檔:行） | 新版位置（檔:行 或「無」） | 狀態 | 差異說明 / 風險 | 建議 |
|---|---|---|---|---|---|---|
| B89 | 配方 XML 讀寫（TemplateXml） | `ClibCf/TemplateXml.cs:13-63` | Control 用 XmlSerializer（`RecipeModel.cs`）；IP 用字串搜尋 tag（`zone_config_adapter.cpp:21-47`） | 🟡 | IP 的解析方式：只取第一個出現的 tag，不解 XML 實體字元，tag 不能帶屬性。目前 Control 產生的 XML 都沒問題。 | 長期改用正式 XML 解析器 |
| B90 | 屬性編輯器的開檔對話框（OpenEditor）、顯示名稱類別、NameCategory、CommonMethod（Win32 主控台） | `ClibCf/OpenEditor.cs`；`DispRecipeName.cs`；`DispAiModelName.cs`；`NameCategory.cs`；`CommonMethod.cs` | Control Avalonia UI（另案） | ⚪ | WinForms / Win32 專用，新架構不需要。 | — |
| B91 | MilNetHelper（LocatePadPat 給遮罩產生用、buffer 工具、RGB 轉灰階讀檔） | `ClibCf/MilNetHelper.cs:12-330` | OpenCV `IMREAD_GRAYSCALE`；遮罩產生無（June #22） | ⚪ | LocatePadPat 只有 `LibAoiSetting/frmMaskGen.cs:728` 用到，屬 #22 範圍。 | — |

## 統計

| 狀態 | 項數 |
|---|---|
| ✅ 已有（行為相同） | 11 |
| 🟡 部分 | 37 |
| ❌ 缺 | 27 |
| ⚪ 不需要 | 12 |
| ❓ 待確認 | 4 |
| 合計 | 91 |

## 重要缺漏前 10 名（依 影響生產 → 影響品質 → 影響操作 排序）

1. **ChooseAmount 的意思相反**（B14）：舊版 -1 = 全部路都要超標；新版 -1 會變成 1 = 任一路超標就算 → 大量誤判 NG。數值超過總路數時，新版不報錯、直接一顆都抓不到。修法最簡單、影響最大。
2. **GPU 寫死「>300px 或細長的 blob 直接丟」**（B18 / B83）：大顆缺陷、刮傷在配方規則套用前就消失，屬於漏檢；mode2 多尺度補大顆缺陷的效果也被抵銷。
3. **舊版 enum 預設 Awc_4_Way_Arrow_Sub，以及 2-Way 系列，被不報錯地換成 8 方向投票**（B9 / B10 / B75）：舊配方搬過來後靈敏度不同，而且不會有任何提示。
4. **ROI 內部邊界的死區，以及補邊寬度在 PitchTime≥2 時不夠**（B70）：舊版在 ROI 邊緣用單邊比對仍能偵測；新版在影像內部的 ROI 邊界，有約 pitch×pt 寬的帶狀區域完全不檢。
5. **EdgePass 邊緣放寬門檻沒有實作**（B17）：舊版預設開啟（32 / 0.5）；新版沒有 → pattern 邊緣誤判變多，或門檻調嚴後漏檢。
6. **Sobel 第二輪偵測沒有實作**（B6）：舊版預設開啟，專門補抓垂直線狀缺陷。
7. **BypassEdge 的語意不同**（B43）：舊版以每個 ROI∩frame 的邊界為準、預設 50；新版以整張影像的邊界為準、預設 0。
8. **Blob 後處理的順序與合併語意不同**（B19 / B20–B23）：新版先過濾 MinSize 才合併（碎裂型缺陷會漏）；沒有 Elongation、FeretElong；亮、暗各自的合併距離沒實作；亮暗跨類型合併也沒做。
9. **5×5 平滑（SmoothTimes，舊版預設 1）和自訂 kernel 檔都被忽略**（B3 / B42）；Adjustment 也被忽略（B12）。
10. **Rule 判定的語意與紀錄不同**（B45 / B46 / B47 / B37 / B55）：NgSize 的語意改了、MeanLow 取樣窗不同、改判 OK 的缺陷直接丟掉（沒有 MeanOK 子夾和 RuleType，RuleOkCnt 永遠 0）；MeanLowThreshold 在 DetectRoi 裡又被拿來當 dark_eps，同名不同義。

另外有一項要請現場確認：舊版選 4-Way-Arrow-Div、2-Way-RL-Div 等沒有 kernel 的模式時，**實際上完全不偵測**（B11）；同一份配方換到新版，可能突然大量 NG。

## 6 月差距表（docs/STATUS.md:1259-1470）要更正的地方

1. **#9**：舊版能用的 kernel 只有 8 個（2-Way-UD SUB/DIV、2-Way-RL SUB、4-Way SUB、8-Way SUB、2D-Rect SUB、2D-Polygon-Avg/Way SUB）＋ EdgeDetect。2D-Diamond，以及除了 2-Way-UD 以外的所有 DIV，舊版**根本沒有 kernel（選了等於不偵測）**，所以「9 模式」的說法要修正。更重要的是，舊版的 SUB 類 enum 在新版**不是「未做」，而是不報錯地換成 8 方向**，風險比「缺」更高。表中引用的 `zone_config_adapter.cpp:162` 已過時，現在是 `:125-140`。另外新版現在有 mode0 / 1 / 2 三種模式，不再只是單一 8-Way。
2. **#16**：寫「對齊 legacy」不對。NgSize 的語意變了；MeanLow 的取樣窗從 AiDefect 尺寸改成 SaveDefect 尺寸；改判 OK 的缺陷被丟掉，沒留紀錄、沒存圖、計數為 0。
3. **#18**：已過時。多尺度已經在 mode2 接上（`gpu_pipeline.cpp:360-379`），LSC 在 enable_lsc 時也已接上（`:304-313`）；只剩 lsc_auto_calibrate 還沒用到。另外要補註：多尺度的效果被 GPU 寫死的 300px 上限抵銷了一部分。
4. **#29a**：Remap 不是「幾何 remap」，是 MimRemap M_FIT_SRC_DATA **對比拉伸**；目前 mode1 已實作（mode2 和 mode0 沒有）。
5. **#29b**：SmoothTimes 是 5×5（KernalFile），SmoothTimes2 是 3×3（KernalFile2），不是「都是 5×5 疊加」。現況：3×3 已在 mode1/2 實作，5×5 還沒有，自訂 kernel 檔也還不能讀。
6. **#29c**：AllMergeDistance 已部分實作（語意有差，見 B23）；Dark/BrightMergeDistance 還沒有。
7. **#29d**：EdgePass 不是「邊界通過濾除」，是**在 pattern 邊緣把門檻乘上 (1+Ratio)**，而且舊版預設是開著的。
8. **#32**：BypassEdge 寫「對齊 legacy」不對。舊版以 ROI∩frame 的邊界為準、預設 50；新版以整張影像為準、預設 0。
9. **表七「#1–#34 一致，無全新缺口」不成立**。漏列的項目有：BlobElongation / BlobFeretElong（B20 / B21）、ChooseAmount 語意（B14）、GPU 寫死的 300px 與 aspect 過濾（B83）、AI 判定邏輯（AiMappingList / OkAiScoreThreshold，B32 / B33；#24 只涵蓋模型管理 UI）、Adjustment（B12）、DebugAlgorithm 中間影像（B52）、AlignResultSave（B28）、MaxSaveAiOk/RuleOk（B36 / B37）、CV_* 統計（B62）、TuningRecipe 語意（B49）、MaxDefectCountPass 的累計範圍（B38）、ROI End 的包含/不包含差 1（B1）、小圖截斷順序（B35 / B84）、ROI 內部邊界死區（B70）、對位角度 ±180° → ±3°（B27）、CUDA 錯誤直接結束程序（B80）、MeanLowThreshold 同名不同義（B45）。
10. 另外，新版原始碼註解 `zone_config_adapter.h:32-33` 寫「legacy enum 值全為 Awc_*_Way_*_Div」，這也有誤導：舊版 enum 同時有 Sub 和 Div，而且 Awc_8_Way_Star_Div 是新版自己加的（`ZoneSettingModel.cs:16`）。
