# 功能對照 A：PrjCfAoi 主程式 / ImageData / ClibMilNetHelper ↔ 新版 control / ip / grab

- 舊版：`/home/user/cf-aoi/Reference/PrjCfAoi/`（下表「舊版位置」省略此前綴；`PrjCfAoi/` = 主程式專案）
- 新版：`/home/user/Addis/cf-aoi`（main = bbb6355；下表省略前綴）
- 方法：舊版逐檔讀完（MainProc / CamProc / FrameGrabberManager / frmCfAoi / frmBaslerCom / frmVariance / MdlVar / AiProc / Configuration / Common / EnumBase / InnerSubSystem / TriggerParams / DateTimeSynchronization / IpDefectData / Program / App.config / ImageData.h·cpp / 兩份 MilNetHelper）；新版每列都打開原始碼核對過。
- 演算法本體（CudaCore、ClibCf/Recipe 欄位、AlgorithmWay 模式）不在本範圍，只在 CamProc 有呼叫到的地方列出流程層的差異。

## 對照表

### A. 上位機通訊（MainProc 網路段、Common 命令常數）

| # | 功能（白話） | 舊版位置（檔:行） | 新版位置（檔:行 或「無」） | 狀態 | 差異說明 / 風險 | 建議 |
|---|---|---|---|---|---|---|
| 1 | 開 TCP 伺服器等上位機連進來（port 8787，IP/Port 可設） | PrjCfAoi/Class/MainProc.cs:211-236；Class/Configuration.cs:52-56 | control/src/Controllers/UpstreamServer.cs:84-110；Services/AppServices.cs:50；appsettings.json `UpstreamServer.ListenPort` | ✅ | 新版監聽 Any，不綁 ServerIp；監聽失敗只記 log、不擋啟動（舊版也是只記 ErrorLog） | — |
| 2 | 線上封裝：AUO SubSystemControl.dll 的 XML `<Request>/<Response>` 框（無結尾字元） | MainProc.cs:219-227（CSubSystemDispatcher） | UpstreamServer.cs:112-211、295-321（第一個位元組 `<` 自動切 XML） | ✅ | 2026-11-04 現場抓包後補上；真上位機實機對測仍待做 | 下次進廠用真上位機跑完整一片 |
| 3 | 上位機連入 / 斷線 / 接收錯誤記 log | MainProc.cs:1018-1052 | UpstreamServer.cs:124-211（OnConnectedChanged → 連線燈） | ✅ | 新版另有連線燈；已知 K10：多條連線任一斷就把燈轉紅 | 修 K10 |
| 4 | 每則命令的收 / 回內容（P1–P9）寫 log | MainProc.cs:522-539、1058-1063 | UpstreamServer.cs:341-358（logs/cf_yyyyMMdd.log，先落地再回） | ✅ | 新版多記耗時與來源 IP | — |
| 5 | 未知命令處理 | MainProc.cs:1091-1092（default：不回應） | UpstreamServer.cs:278-279（回 ERR unknown cmd） | ⚪ | 刻意改善：舊版不回，上位機只能等逾時 | — |
| 6 | 同一命令執行中又收到 → 回「already in CF_xxx」 | MainProc.cs:376-381、555-560、681-685、810-815、908-913 | 無（UpstreamServer.cs:101-108 每條連線各自並行處理） | ❌ | 舊版有重入防呆（注意：舊版擋下時仍回 OK + errMsg）。新版命令可並行進入共用狀態（K10、K5），重送 LOAD_RECIPE/GET_RESULT 時可能互相覆蓋 | 加全域命令鎖；重入時回 ERR busy |
| 7 | CF_READY | Common.cs:36 只是「目前命令」的狀態值；MainProc.cs:1069-1093 沒有這個 case（收到不回應） | UpstreamServer.cs:273-277；Controllers/UpstreamWiring.cs:156-188（檢查 Grab/IP 連線、重送配方中、診斷模式） | ⚪ | 舊版**不是**上位機命令；新版新增就緒查詢。真上位機會不會送，要現場確認 | 現場抓包確認 |
| 8 | CF_LOAD_RECIPE 參數：P1 配方、P2 片號、P3 時間、P9 detectMode | MainProc.cs:277-290 | UpstreamServer.cs:220-226 | ✅ | P3 兩邊都沒用；P4（6 個鏡組旗標，現場抓包）兩邊都沒用 | — |
| 9 | LOAD_RECIPE：配方檔不存在 → 回 ERR 並列出哪台 | MainProc.cs:449-469 | UpstreamWiring.cs:40 → Services/RecipeService.cs:286-304（自動產生全幅 DIV 預設配方，只 Warn，回 OK） | ❌ | **上位機打錯配方名或新產品還沒建配方時，新版會用預設參數照常檢測並回 OK**，舊版會擋下來 | 上位機路徑改成「不存在就回 ERR」；自動產生只留給人員手動開新配方 |
| 10 | LOAD_RECIPE：對位樣板檔不存在 → 回 ERR | MainProc.cs:452-457；CamProc.cs:1145-1159 | RecipeService.cs:101-106（LoadCamGoldens：只 Warn、該台不送樣板 = 對位停用，LOAD_RECIPE 照回 OK） | 🟡 | 樣板缺時新版該台**不對位照檢**，上位機不知道 | 配方要求對位但樣板缺 → 回 ERR 或至少開異常卡 |
| 11 | LOAD_RECIPE：先中斷上一片還在跑的取像 / 檢測 | MainProc.cs:356-373 | UpstreamWiring.cs:351-380（ArmAllAsync 只送 LOAD_RECIPE + GRAB_ARM，未送 GRAB_STOP）；grab/src/control_server.cpp:180-204 | ❓ | 不確定 GRAB_ARM 對「上一片還沒收完」的處理是否等同舊版中斷 | 在 Grab 上驗：取像中送 LOAD_RECIPE 的行為 |
| 12 | LOAD_RECIPE：每片重讀 Config（Indent）、ShareSetting、RecipeSetting | MainProc.cs:293-345、1101-1167 | UpstreamWiring.cs:43（每片重讀 RecipeSetting.xml）；UpstreamWiring.cs:311（ShareSetting 取記憶體設定） | 🟡 | RecipeSetting 位置不同：舊版 `{AiRootPath}\{配方}\RecipeSetting.xml`（MainProc.cs:306），新版 `{RecipeDir}/{配方}/RecipeSetting.xml`（RecipeService.cs:249-250）。搬舊配方時要記得搬這個檔 | 寫進配方搬移步驟 |
| 13 | LOAD_RECIPE：把當片用的 RecipeSetting.xml 與對位樣板複製到 Output 夾 | MainProc.cs:423-432；CamProc.cs:1148-1150 | 無（只有 IP 行車紀錄 `_diag` 的 record_recipe，不在每片結果夾） | 🟡 | 事後追「這片用了哪組參數」要另查 _diag | 結果夾或 /srv/cfaoi 參數快照要能對回片號 |
| 14 | LOAD_RECIPE：detectMode 0=線上取像、1=讀 OfflineLoadImageFolder 的檔案 | MainProc.cs:383-393；FrameGrabberManager.cs:28-40、109-155 | UpstreamWiring.cs:30（`_detectMode` 收到但沒用）；IP 模式由 CLI 決定 | 🟡 | 上位機送 1 時新版仍走即時取像。離線重跑改走 IP offline-file / REVIEW_LOCAL_IMAGE / grab image_replay_sender | 確認上位機是否真的會送 1；會送就要回 ERR 或接到回放 |
| 15 | LOAD_RECIPE：載 AI 模型（ONNX） | MainProc.cs:318-336；Class/AiProc.cs:246-263 | 無（AI 推論停用） | ⚪ | 依 docs/CLAUDE.md 決定：訓練資料不足，暫停用 | — |
| 16 | CF_GRAB_START P1 = 逾時（扣 5 秒緩衝、下限 20 秒），超時就停止後續 ROI 檢測 | MainProc.cs:562-577；CamProc.cs:1209-1210、1497-1502 | UpstreamWiring.cs:84、112（傳給 Grab + PanelHealth.WatchPanel）；grab/src/main.cpp:686（timeout 參數忽略） | 🟡 | 新版逾時只把沒收完的台標「待確認」，不會截斷檢測 | 可接受；寫進操作手冊 |
| 17 | CF_GRAB_START：全部相機開始取像，背景檢測，立即回 OK | MainProc.cs:579-606；CamProc.cs:1191-1211 | UpstreamWiring.cs:80-121 | ✅ | 新版多 Grab 並行，任一台失敗回 ERR 並寫原因（舊版個別失敗只記 log 照回 OK） | — |
| 18 | CF_CHECK_ALIGN：等對位做完，回 P1=狀態名（Cs_AlignSet/Fail/Error）、P2/P3=ShiftX/Y；超過 1 台啟用對位回 ERR；TuningRecipe 直接回 AlignSet；固定延遲 870 ms 再回 | MainProc.cs:667-797 | UpstreamServer.cs:236-246；UpstreamWiring.cs:298（OnCheckAlign 沒接 → 一律回 ERR） | ❌ | 現場 DgxIpSimulator log 證實真上位機流程有這一步（docs/troubleshooting/cases/20261104_other_upstream_xml_frame.md）。**新版每片都回 ERR，上位機很可能判對位失敗停線**。新版對位已改在 IP 內每台自動做（見 #27） | 接上：回 OK\|Cs_AlignSet\|0\|0（或彙總各台結果），失敗台走 P3 待確認 |
| 19 | CF_SET_ALIGN：P1=Cs_AlignSet/Cs_AlignFail + ShiftX/Y → 放行檢測；P1 空白 → 全部判失敗回 ERR | MainProc.cs:800-893；CamProc.cs:1180-1189 | UpstreamServer.cs:247-257；UpstreamWiring.cs:298（OnSetAlign 沒接 → 一律回 ERR） | ❌ | 同 #18；舊版的檢測是卡在等 SET_ALIGN 才開始（CamProc.cs:1282-1314） | 接上：收下並回 OK（新版不需要等它） |
| 20 | CF_GET_RESULT：等全部相機檢測完，回 P1 = 每台 `{IpName}_ResultInfo.xml` 的完整路徑（逗號）、P2 = 每台缺陷數 | MainProc.cs:896-997；CamProc.cs:1639-1640 | UpstreamWiring.cs:194-296；ip/src/control_server.cpp:836-866；ip/src/main.cpp:2962 | 🟡 | ① P1 是**結果夾名稱**不是 xml 路徑，且檔案在 Spark（Linux）上，上位機讀不到；② rdma-process 每張圖一個結果夾（`CCDnn_序號_配方`，main.cpp:2861-2862、3112），一片 37 台 ×30 張 ≈ 1100 筆，舊版是每台一筆；③ 新增 P3 = 未檢 / 待確認 CCD | 跟上位機確認它拿 P1 做什麼；應改成每台彙總一筆（缺陷數加總、路徑指向可存取的彙總 xml） |
| 21 | GET_RESULT 時若有相機被中斷 → 不回應 | MainProc.cs:962-995 | UpstreamWiring.cs:221-227、240-247、281-287（回 ERR + 原因） | ⚪ | 刻意改善：舊版讓上位機乾等到逾時 | — |
| 22 | 停止取像 | MainProc.cs:999-1015（CfStop：全部相機中斷 + 清掉目前配方名，**只由畫面 STOP 鈕呼叫**，frmCfAoi.cs:656-659；上位機沒有 CF_STOP） | UpstreamServer.cs:264-272；UpstreamWiring.cs:124-149（新增上位機 CF_STOP → Grab GRAB_STOP）；畫面 STOP 鈕停用 Views/MainWindow.axaml:301 | 🟡 | 上位機路徑是新增；現場人員的本地「停止」鈕反而沒了 | 主控台補「停止取像」鈕（接 OnStop） |
| 23 | 回應一律 9 參數，OK/ERR + P9 錯誤訊息 | MainProc.cs:517-520 等 | UpstreamServer.cs:283-321、362-366 | ✅ | 新版錯誤訊息附人話原因（不含 `|`） | — |

### B. 整片檢測流程（CamProc、FrameGrabberManager）

| # | 功能（白話） | 舊版位置（檔:行） | 新版位置（檔:行 或「無」） | 狀態 | 差異說明 / 風險 | 建議 |
|---|---|---|---|---|---|---|
| 24 | 每台相機獨立處理（CamEnable、IpName、DigitizerNumber） | Class/Configuration.cs:10-33；MainProc.cs:238-258 | grab cam_map.json + SET_CAM_MAP；appsettings Grab.BypassCcds；每台配方 `{配方}/IPnn/` | ✅ | 停用台：舊版回報 DetectFinish、缺陷 0；新版列入 GET_RESULT P3「未檢」（較安全） | — |
| 25 | CudaCnt：多張 GPU 輪流分配給相機 | MainProc.cs:246、260-271 | 無；改為多台 Spark（ExtraIpNodes） | ⚪ | 新架構一台 Spark 一張 GPU | — |
| 26 | 每片張數 FrameCnt、單張寬高 ImageSizeX/Y | Configuration.cs:41-48 | appsettings Grab.FramesPerPanel（UpstreamWiring.cs:87-89）；FrameHeader width/height | 🟡 | FramesPerPanel 預設 0 = 連續模式（收滿不會自停，只能靠 CF_STOP） | 生產部署檢查表要求設定張數 |
| 27 | 對位：取到 Mark 所在那張就做樣板比對，結果 Cs_Aligned 後**等上位機 SET_ALIGN** 才檢測 | CamProc.cs:1243-1314 | ip/src/main.cpp:2764-2850（每台自動對位，成功直接平移 ROI，不等上位機） | 🟡 | 流程語意不同（新版不經上位機確認），因此 #18/#19 必須接成「不擋流程」 | 與上位機確認是否還需要它決定 shift |
| 28 | 樣板比對參數：MIL 正規化相關、角度 ±180°、接受分數 50 | CamProc.cs:307-342 | ip/src/align_engine.cpp:45-148（OpenCV matchTemplate、±3°、分數門檻 0.55） | 🟡 | 大角度 / 低對比 Mark 的可用範圍不同；新版旋轉只回報不套用（STATUS F3） | 用實際產品 Mark 驗分數分布 |
| 29 | 對位搜尋窗可跨張（整片連續緩衝區） | CamProc.cs:395-412；ImageData/ImageData.cpp:7-120 | main.cpp:2816-2832（只在 Mark 那一張內找，超出部分以邊緣複製補） | 🟡 | Mark 靠近張與張交界時新版可能失敗 | 配方建議 Mark 不放在交界 ±SearchH/2 |
| 30 | 對位失敗 → 該台不檢測，結果空（DefectCnt=0） | CamProc.cs:1323、1627-1631 | main.cpp:2764-2788（不平移照檢 + incident）；UpstreamWiring.cs:231-238（列入 P3 待確認 + P04 卡） | ⚪ | 刻意改善：舊版等於「對位失敗 = 0 缺陷 PASS」 | — |
| 31 | AlignResultSave：存對位搜尋窗圖 CheckAlign.tif | CamProc.cs:467-471 | 無（欄位只在 control/src/Models/RecipeModel.cs:16，IP 不存） | ❌ | 對位異常時少一張現場圖（incident 只有數值） | 失敗時存搜尋窗 PNG 到 _diag |
| 32 | BypassAlignment：強制 shift=0 視為已對位，另外算一次「review」偏移寫到固定檔 `D:\Cf_Aoi\Review_offset.txt`（兩行 X/Y）+ CheckAlign_review.tif | CamProc.cs:1259-1267、1688-1812 | 無（ShareSetting 有旗標，IP 不吃） | ❌ | = STATUS #26。Review_offset.txt 由誰讀不明 | 先問現場這個檔給誰用，再決定做不做 |
| 33 | TuningRecipe：跳過對位等待、**不檢測只存原圖** | MainProc.cs:687-691；CamProc.cs:1229-1236、1452-1454 | ip/src/main.cpp:2191-2193（offline-tcp：照檢測但不寫檔，語意相反）；rdma-process 不讀此旗標 | 🟡 | 線上「只收圖調參」改由「存原圖」（share_flags.save_source_image）承接 | 文件註明舊 TuningRecipe 的對應操作 |
| 34 | ROI 套對位偏移後夾在影像內，左右再扣 IndentLeft / IndentRight（並記 Warning） | CamProc.cs:1327-1382；Configuration.cs:22-26 | ip/src/config/zone_config_adapter.h:139-149（只加偏移，不夾、無 Indent）；Control 無 Indent 設定 | ❌ | 光學左右不可用區無法排除；偏移後 ROI 可能出界 | 加每台 Indent 設定並在 apply_align_shift 夾邊 |
| 35 | 每張找出與它重疊的 ROI，ROI 跨張時切段檢測 | CamProc.cs:1458-1538 | ip/src/main.cpp:1107-1123（panel 座標配方逐張平移，STATUS I8） | ✅ | — | — |
| 36 | MaxDefectCountPass：累計缺陷超過就停檢後續 ROI | CamProc.cs:1505-1510 | main.cpp:1101（單張內停後續 zone）+ 連續 3 張爆點停算（main.cpp:172-174、2878-2900） | 🟡 | 舊版整片累計，新版以單張計 | 可接受 |
| 37 | 前處理：Remap、自訂卷積核檔 KernalFile/KernalValue ×2 依 SmoothTimes 疊加 | CamProc.cs:591-641、1071-1096；ClibMilNetHelper/MilNetHelper.cs:93-110 | ip/src/config/zone_config_adapter.cpp:188-195；ip/src/gpu/cuda_kernels.cu:1328（固定 kernel） | 🟡 | 已有 Remap / 5×5 / 3×3 平滑，但核係數寫死；配方的 KernalFile 換檔不生效 | 取得現場 .mim 核比對係數 |
| 38 | Sobel 二次檢測（DetectReason=vSobel） | CamProc.cs:668-725 | 無 | ❌ | = STATUS #19（演算法範圍） | 依 #19 |
| 39 | BypassEdgeX/Y：丟掉**每個 ROI 切段邊緣**附近的缺陷 | CamProc.cs:732-736 | ip/src/defect_rules.h:51-56（丟掉**整張影像邊緣**附近的缺陷） | 🟡 | 多 ROI 或 ROI 跨張時兩邊結果不同（舊版連 ROI 內側邊、張與張接縫都會濾） | 依舊版改為 zone 相對；或請使用者確認要哪種 |
| 40 | Rule 改判：缺陷周圍均值 < MeanLow 或 H/W > HdivW → 改判 OK；**改判 OK 的缺陷仍寫入結果**（AiType=OK、RuleType=MeanOK/HwRatioOK），小圖存到子夾，計 RuleOkCnt、不計 DefectCnt | CamProc.cs:816-847、958-968、1544 | defect_rules.h:58-70（直接刪除，不留紀錄）；ip/src/result_saver.cpp:379（RuleOkCnt 恆 0） | 🟡 | ① 均值視窗：舊版用 AiDefectWidth/Height，新版用 SaveDefectWidth/Height（defect_rules.h:41）；② 改判 OK 的缺陷新版完全消失，事後無法複查 | 視窗改 AiDefect 尺寸；保留被改判的缺陷記錄與計數 |
| 41 | NgSizeThreshold：只在 **AI 判 OK** 時，大於門檻改回 NG（SizeNG） | CamProc.cs:873-880 | defect_rules.h:62（在 Rule 之前一律套用，AI 關閉也生效） | 🟡 | 語意不同：新版會讓「大但暗」的點不被 MeanLow 改判 | 請使用者確認要哪種語意 |
| 42 | AI 推論 + AiMappingList + OkAiScoreThreshold（AiOK / AiScoreOK） | CamProc.cs:849-911；Class/AiProc.cs | 無（AI 停用） | ⚪ | 暫停用（docs/CLAUDE.md） | — |
| 43 | 缺陷全域座標 GlobalPosX/Y（整片座標） | CamProc.cs:765-766 | result_saver.cpp:56-59（main.cpp:1123：只有 panel 座標配方才加張偏移） | 🟡 | 單張座標配方時 GlobalPosY 是該張內的 Y，不是整片 Y | 一律加 slice×H，或在 XML 加 Slice 欄 |
| 44 | DetectReason：Normal / vSobel | Class/IpDefectData.cs:281；CamProc.cs:720 | result_saver.cpp:67（Bright / Dark） | 🟡 | 小圖檔名 `_Dr` 段也跟著變（DrNormal → DrBright/DrDark），依檔名解析的舊工具會對不上 | 對下游工具確認 |
| 45 | 興趣區（IOI）存圖：`Interest\Interest_{Ip}_Slice_Roi_Run_X_Y_Dr.bmp` + IoiInfoList | CamProc.cs:1546-1614 | result_saver.cpp:395-414、516-517（結果夾同層 `Ioi_{Ip}_{idx}_X_Y.png`） | 🟡 | 子夾 / 檔名 / 格式不同 | 若現場有人看 Interest 夾，補相同子夾名 |
| 46 | DebugAlgorithm：存中間影像 Src/Proc/Cmp（DebugAlgo 子夾） | CamProc.cs:740-752 | control/src/Models/ShareSettingModel.cs:18（意義改成「存全部缺陷小圖」）；IP 無中間影像輸出 | 🟡 | 演算法除錯少了中間圖 | 低優先 |

### C. 結果輸出與存圖

| # | 功能（白話） | 舊版位置（檔:行） | 新版位置（檔:行 或「無」） | 狀態 | 差異說明 / 風險 | 建議 |
|---|---|---|---|---|---|---|
| 47 | 結果檔：`Output\{yyyyMMdd}\{片號}_{配方}\{IpName}\{IpName}_ResultInfo.xml`，**每台每片一份** | MainProc.cs:412-416、443；CamProc.cs:1639-1640 | ip/src/result_saver.cpp:312-375（`{out}/{yyyyMMdd}/{名稱}_{配方}/` 下 .json + .xml，rdma-process **每張一份**） | 🟡 | 粒度從「每台每片」變「每台每張」；舊版第 4 層 IpName 夾省略（docs 已記） | 同 #20：補每台每片彙總 |
| 48 | JudgeResult 內容：DefectCnt、AiOkCnt、RuleOkCnt、SaveDefectW/H、M_AiGroup、RoiInfoList（含完整 M_DetectRoi）、IoiInfoList | CamProc.cs:1221-1226、1484-1488、1542-1544 | result_saver.cpp:374-420 | 🟡 | AiOkCnt/RuleOkCnt 恆 0；無 M_AiGroup、無 RoiInfo 內的 M_DetectRoi | 若上位機解析這些欄位要補 |
| 49 | 每顆缺陷欄位（GC、Size、bbox、CV/GL 統計、AiType、RuleType、MeanValue、ImagePath） | CamProc.cs:762-792 | result_saver.cpp:29-67、149-172 | 🟡 | CV_*、*_Sigma 填 0；AiType 填「待人工複核」 | 可接受（docs 已記） |
| 50 | 缺陷小圖：`Defect_{Ip}_SliceNN_RoiNN_RunNN_X____Y______Dr*.bmp`，SaveDefectWidth/Height、貼邊夾 | CamProc.cs:913-944 | result_saver.cpp:96-102（.png） | 🟡 | BMP → PNG；Dr 段見 #44 | — |
| 51 | 小圖張數上限：MaxSaveDefectCount / MaxSaveAiOkCount / MaxSaveRuleOkCount（每台每片累計） | CamProc.cs:946-979 | ip/src/main.cpp:2945-2949（max_patches = MaxSaveDefectCount，**每張**計） | 🟡 | 一片 30 張時最多可存到上限的 30 倍；AiOk/RuleOk 上限不用 | 改成每台每片累計 |
| 52 | 判定分類子夾 MeanOK / HwRatioOK / AiOK / AiScoreOK | CamProc.cs:827-903 | 無 | ❌ | 啟用 Rule 改判時，被改判的小圖沒地方看 | 與 #40 一起補 |
| 53 | AI 訓練圖匯出 `AiTrain\{IpName}\`（SaveAiTrain、AiDefect 尺寸） | MainProc.cs:444-447；CamProc.cs:795-814、952-976 | 無；DefectSort 人工分類 classification.json 替代 | ⚪ | = STATUS #24 部分替代 | — |
| 54 | 存原圖 SaveSourceImage：`Image\{day}\{片號}_{配方}_Src\{Ip}\{Ip}_Origin000000.tif`，整片檢測完才寫、中斷不寫 | CamProc.cs:250-267、1428-1449、1643-1649；MainProc.cs:415-421 | ip/src/main.cpp:3125-3131；ip/src/image_source/source_image_writer.h:1-38（raw .bin，`P{hash}_CCDnn_S..._Q..._WxH`，非同步 ring，滿了就丟） | 🟡 | 格式、命名、位置不同；ring 滿會丟圖（有 incident） | 現場拿 TIF 的人需轉檔工具 |
| 55 | SaveFullImage：存整片大圖 + ROI 紅框 | CamProc.cs:269-305（呼叫處已註解 1652-1657） | 無 | ⚪ | 舊版本來就停用 | — |
| 56 | 啟動時建立 Config / Image / Output / Log 資料夾 | Common.cs:44-50；frmCfAoi.cs:225-232 | appsettings Paths；/srv/cfaoi（tools/archive） | ✅ | — | — |

### D. 設定、配方、參數

| # | 功能（白話） | 舊版位置（檔:行） | 新版位置（檔:行 或「無」） | 狀態 | 差異說明 / 風險 | 建議 |
|---|---|---|---|---|---|---|
| 57 | 開機設定 BootConfig.xml（先找 D:\Cf_Aoi\Config，再找程式目錄），畫面上可改、Save Config | frmCfAoi.cs:202-223、391-405 | control/src/appsettings.json；Services/ConfigLoader.cs；系統設定頁 | ✅ | 主控台的 Save Config 鈕只寫 log（ViewModels/MainWindowViewModel.cs:296），實際儲存在系統設定頁 | — |
| 58 | ShareSetting.xml 放網路共用夾（多台 IP-PC 共用），讀失敗退本地 | App.config；frmCfAoi.cs:291-329 | appsettings `ShareSetting` 節點；MainWindowViewModel.cs:96-101 | ⚪ | 單一 Control 取代多台 IP-PC，不需共用檔 | — |
| 59 | RecipeSetting 欄位（MaxSave*、SaveDefect*、AiDefect*、Kernal*、BypassEdge、Rule、AiGroup、OfflineLoadImageFolder） | MainProc.cs:1125-1167 | control/src/Models/RecipeSavingModel.cs:13-64 | 🟡 | 只送 IP 10 個鍵（BuildRecipeSavingJson）；AiDefect*、Kernal*、MaxSaveAiOk/RuleOk、SaveAiTrain 有欄位不生效；無 AiGroup、OfflineLoadImageFolder | 不生效的欄位在畫面標示 |
| 60 | 每台（IP0–IP3）配方全欄位編輯 + Save Recipe（檔案不存在自動建） | frmCfAoi.cs:75-115、407-423 | ZoneParamEditor / 相機工作台；Services/RecipeStore.cs | ✅ | = STATUS #6 | — |
| 61 | 配方下拉清單（掃 Recipe 夾）、切換重載、Refresh | frmCfAoi.cs:117-191、623-654、770-780 | MainWindowViewModel.cs:305-311；RecipeStore.cs | ✅ | — | — |
| 62 | 記住上次選的配方（LastRecipe，關程式時存） | frmCfAoi.cs:34、199、374-384；Properties/Settings.settings | 無 | ❌ | 每次開程式都回 DEFAULT | 低優先：存到 appsettings |

### E. 畫面（frmCfAoi、frmBaslerCom、frmVariance）

| # | 功能（白話） | 舊版位置（檔:行） | 新版位置（檔:行 或「無」） | 狀態 | 差異說明 / 風險 | 建議 |
|---|---|---|---|---|---|---|
| 63 | 狀態區每秒更新：目前命令、各台狀態、目前配方、目前片號、檢測模式 | frmCfAoi.cs:735-768；MainProc.cs:1169-1181 | MainWindowViewModel.cs:115-122、226-235 | 🟡 | **上位機命令不會更新「目前命令 / 片號」**（只有本地按鈕會改，MainWindowViewModel.cs:266、287）；模式寫死 OFF-LINE；「狀態」只顯示 Spark 是否連線 | 由 UpstreamWiring 回寫目前命令 / 配方 / 片號 |
| 64 | 狀態列 AI 模型、離線資料夾 | frmCfAoi.cs:759-761 | MainWindowViewModel.cs:121-122、208（固定顯示） | ⚪ | AI 停用、離線改遠端瀏覽 | — |
| 65 | Log 三分頁（系統 / 錯誤 / 警告），帶時間戳，超過 1000 行清空 | Class/MdlVar.cs:14-166 | MainWindowViewModel.cs:161-177、211-217、256-260（保留 500 筆） | ✅ | — | — |
| 66 | Log 落地（SysLog / ErrorLog / WarningLog 日檔） | MdlVar.cs:36-42 | control/src/Services/LogService.cs:53-63（control_yyyyMMdd.log，保留 30 天）+ cf_*.log + issues_*.jsonl | ✅ | 新版單一檔內以等級區分 | — |
| 67 | 手動 CF 命令鈕（Load/Grab/CheckAlign/SetAlign/GetResult/Stop/SaveConfig/SaveRecipe），平時隱藏，Ctrl+F + 密碼「1」才顯示 | frmCfAoi.cs:48-63、425-569、796-814 | Views/MainWindow.axaml:299-301（GRAB/ALIGN/STOP 停用）；ShowAdvanced 沒有鍵盤綁定；GET_RESULT 鈕實際送 GET_STATUS（MainWindowViewModel.cs:281-294，K12） | 🟡 | 工程師無法在 Control 上手動跑一輪完整流程 | 接上 GRAB/STOP；GET_RESULT 鈕改走同一個 OnGetResult |
| 68 | 右鍵選單：開 Recipe / Image / Output 資料夾 | frmCfAoi.cs:661-733 | 配方夾：RecipeService.cs:187-189（#33）；Image/Output 在 Spark → DefectSort、遠端影像瀏覽 | ⚪ | 跨機架構，以遠端瀏覽取代 | — |
| 69 | Ctrl+Q / Ctrl+W 顯示 / 隱藏主控台視窗 | frmCfAoi.cs:66-71、786-795 | 無 | ⚪ | Avalonia 無此需求，log 已在畫面 | — |
| 70 | 只能開一個程式（已開就把舊視窗帶到前面） | Program.cs:15-34 | 無 | ❌ | 開第二個 Control 時 8787 監聽失敗只記一行 log（AppServices.cs:50），兩個實例同時連 Grab/IP | 加單一實例檢查 |
| 71 | 關閉前確認、釋放資源、存 LastRecipe | frmCfAoi.cs:343-388 | 無 | ❌ | 誤關會中斷生產 | 加關閉確認（生產中尤其要） |
| 72 | 視窗標題顯示版本、建置日期、啟動時間、IP 清單 | frmCfAoi.cs:268-279；Common.cs:11-17 | Views/MainWindow.axaml:13（固定「CF-AOI Control」） | 🟡 | 現場回報問題時看不到版本 | 標題加版本 / commit |
| 73 | Test Cuda 測試鈕（寫死 D:\ 路徑） | frmCfAoi.cs:571-621 | 無（Step1 檢測複判取代） | ⚪ | 舊版除錯用 | — |
| 74 | 相機曝光 / 增益（frmBaslerCom）：開窗時依 camera_settings.ini（COM3–6）自動同步，只寫有變的值；顯示 ini 值與相機實際值；每次變更記 `Log\Camera\yyyy-MM-dd.txt` | frmBaslerCom.cs:19-496 | grab/src/main.cpp:97（cam_config.json）、control_server.cpp:243-313（SET/GET_CAM_PARAMS）；相機工作台 | 🟡 | 設定與讀回都有（= #2）；**沒找到「誰在何時把曝光從多少改成多少」的稽核紀錄** | 補參數變更紀錄 |
| 75 | 序列埠送固定曝光 75 µs / ExSync 程式化封包 | frmCfAoi.cs:838-916（沒有呼叫端） | 無 | ⚪ | 死碼 | — |
| 76 | frmVariance：呼叫 Python 3.6 跑 blurring_multi.py 算模糊度，30 秒逾時提示，讀最新 txt 結果 | frmVariance.cs:23-302 | 無 | ⚪ | 已列 won't-do（STATUS） | — |

### F. ImageData、ClibMilNetHelper、其他

| # | 功能（白話） | 舊版位置（檔:行） | 新版位置（檔:行 或「無」） | 狀態 | 差異說明 / 風險 | 建議 |
|---|---|---|---|---|---|---|
| 77 | 整片連續影像緩衝區（Cap/Msk/Prc/Cmp + 機台座標、掃描步數、Slice 資訊） | ImageData/ImageData.h:11-200；ImageData.cpp:7-120 | grab rdma N-slot ring；shared/FrameHeader.h（machineCoordX/Y、sliceIndex、totalSlice） | ⚪ | 改逐張傳輸；跨張的影響見 #29、#43 | — |
| 78 | MIL 資源釋放 / child buffer / 彩色圖轉灰階載入（樣板可為彩色） | ClibMilNetHelper/MilNetHelper.cs:112-330；PrjCfAoi/Class/MilNetHelper.cs:92-334 | ip/src/control_server.cpp:331、644（imdecode IMREAD_GRAYSCALE） | ✅ | — | — |
| 79 | LocatePadPat：pad 樣板 + mask（don't care）比對 | ClibMilNetHelper/MilNetHelper.cs:12-91 | 無 | ⚪ | 主程式從未呼叫（死碼）；mask 概念見 STATUS #22 | — |
| 80 | 離線讀檔：`{Folder}\{Ip}\{Ip}_Origin%06d.tif`（找不到改 .bmp，再找不到補黑並記 log） | FrameGrabberManager.cs:109-155 | ip/src/main.cpp:1572-1592（offline-file，以 `Origin(\d+)` 取張號） | 🟡 | 只能由 IP 啟動參數進入，上位機無法觸發（見 #14）；缺張不會補黑 | — |
| 81 | Matrox 擷取卡取像 / 中斷 | FrameGrabberManager.cs:28-87、95-208 | grab pylon / eBUS（cam_*.cpp） | ⚪ | 硬體換代 | — |
| 82 | 校時 SetLocalTime、TriggerParams | Class/DateTimeSynchronization.cs:1-52；Class/TriggerParams.cs | 無 | ⚪ | 舊版沒有呼叫端（死碼） | — |
| 83 | 每個命令 try/catch → 回 ERR + 錯誤訊息，不讓程式掛掉 | MainProc.cs:507-514、608-615 等 | UpstreamServer.cs:183-185；UpstreamWiring.cs 各回呼 | ✅ | 新版另有逾時（control/CLAUDE.md 不變式 19） | — |
| 84 | 相機狀態機 Idle / Aligning / Aligned / AlignFail / AlignSet / AlignError / DetectFinish | Class/EnumBase.cs:220-237 | IP cam_align_state / panel_report（main.cpp:2486-2496）；Control PanelHealth | ⚪ | 改由每片報告呈現 | — |

## 統計

| 狀態 | 項數 |
|---|---|
| ✅ 已有 | 17 |
| 🟡 部分 | 33 |
| ❌ 缺 | 12 |
| ⚪ 不需要 | 21 |
| ❓ 待確認 | 1 |
| 合計 | 84 |

（❓ 只有 #11；#7、#14、#18、#20、#32 另有需要現場確認的子問題，已寫在建議欄。）

## 重要缺漏前 10 名（影響生產 > 影響品質 > 影響操作）

1. **#18/#19 CF_CHECK_ALIGN / CF_SET_ALIGN 一律回 ERR**（生產）：現場 DgxIpSimulator 證實真上位機流程有這兩步；新版每片都回 ERR，上位機很可能停線。新版已在 IP 內每台自動對位，只要把兩個回呼接成「回 OK（Cs_AlignSet + 0/0 或彙總）、失敗台走 P3」即可。
2. **#20/#47 CF_GET_RESULT 回傳內容與舊版不同**（生產）：P1 是 Spark 上的結果夾名稱，不是上位機讀得到的 xml 路徑；每張一筆（約 1100 筆），不是每台一筆。要先問上位機怎麼用 P1/P2。
3. **#9 上位機指定的配方不存在時，自動產生預設配方並回 OK**（品質）：舊版回 ERR。打錯配方名或新產品沒建配方時會用錯參數照檢。
4. **#6 沒有命令重入防呆，多條連線並行改共用狀態**（生產）：重送或重連時 LOAD_RECIPE / GET_RESULT 可能互相覆蓋（K10/K5 已知未修）。
5. **#51 小圖上限每張計、#47 結果每張一份**（生產／磁碟）：一片可存到上限 30 倍的小圖，爆量時磁碟與存圖時間放大。
6. **#40/#41/#39 Rule 改判、NgSize、BypassEdge 與舊版語意不同**（品質，啟用時）：均值視窗尺寸不同、NgSize 生效條件不同、BypassEdge 以整張邊緣而非 ROI 切段邊緣；被改判 OK 的缺陷沒留紀錄（#52）。STATUS 說「對齊 legacy」不正確。
7. **#10 對位樣板缺檔只警告、該台停用對位、仍回 OK**（品質）：舊版回 ERR。
8. **#34 沒有 IndentLeft/Right，對位後 ROI 不夾邊**（品質）：光學左右不可用區會被檢測，偏移後 ROI 可能出界。
9. **#63/#67/#22 主控台看不到上位機目前命令、片號；手動 GRAB / ALIGN / STOP 停用；本地停止鈕沒了**（操作）。
10. **#70/#71 沒有單一實例保護、沒有關閉確認**（操作／生產）：第二個 Control 開起來時 8787 監聽失敗只記一行 log，誤關也沒有確認。

（次一級：#26 FramesPerPanel 預設 0、#14 detectMode 被忽略、#43 單張座標配方的 GlobalPosY 不是整片座標、#74 曝光 / 增益變更沒有稽核紀錄。）

## 6 月差距表（docs/STATUS.md:1259-1470）要更正的地方

1. **#25 CF_STOP 不是舊版的上位機命令**。舊版 MainProc.cs:1069-1093 只處理 5 個命令，Common.cs:36-41 也沒有 CF_STOP 常數；`CfStop()`（MainProc.cs:999-1015）只由畫面 STOP 鈕呼叫（frmCfAoi.cs:656-659）。新版的上位機 CF_STOP 是**新增功能**；反而舊版有的「本地停止鈕」新版停用了（MainWindow.axaml:301）。docs/CLAUDE.md §5 把 CF_STOP、CF_READY 列為舊版命令，也要一起改。
2. **CF_READY 也不是舊版命令**（只是 M_CurCommand 的狀態值，舊版收到不會回）。新版的 CF_READY 是新增的就緒查詢。
3. **#1 對位「單 CCD L3」對上位機流程是高估**：IP 端對位可用，但 Control 的 CF_CHECK_ALIGN / CF_SET_ALIGN 回呼從沒接上（UpstreamWiring.cs:298），上位機流程一律 ERR。6 月表沒有把這件事列成 gap。
4. **#16 Rule 改判「對齊 legacy」不正確**：均值視窗（舊 AiDefect 尺寸 / 新 SaveDefect 尺寸）、NgSize 生效條件（舊：只在 AI 判 OK 時）、改判 OK 的缺陷處理（舊：保留紀錄並存到子夾、計 RuleOkCnt；新：直接刪除）三點都不同。
5. **#32 BypassEdge「對齊 legacy」不正確**：舊版相對每個 ROI 切段（CamProc.cs:732-736，cudaZone 座標），新版相對整張影像（defect_rules.h:51-56）。
6. **#29 子項 a/b（Remap、Smooth）已不是 L0**：zone_config_adapter.cpp:188-195 已讀 M_ImagePreproc / SmoothTimes / SmoothTimes2（SUB 管線）；剩下的差異是卷積核寫死（cuda_kernels.cu:1328），不能用配方的 KernalFile 換。子項 c 的 BlobAllMergeDistance 也已有（defect_rules.h apply_blob）；Dark/Bright 分開的合併距離仍沒有。
7. **#27 檔案 → RDMA 回放已有**：grab/src/image_replay_sender.cpp（標註 Gap #27）。
8. **#26 描述要補**：BypassAlignment 仍要等上位機 SET_ALIGN；review 偏移寫到固定路徑 `D:\Cf_Aoi\Review_offset.txt`（兩行 X/Y），另存 CheckAlign_review.tif。
9. **表五 frmCfAoi「✅ 完整」不正確**：狀態欄不反映上位機命令 / 片號、檢測模式寫死、手動 CF 鈕停用、沒有單一實例 / 關閉確認 / LastRecipe。應為 🟡。
10. **表五 frmBaslerCom「✅ 完整」不正確**：開窗依 ini 自動同步、只寫有變的值、參數變更日誌這三件新版沒有。應為 🟡。
11. **6 月表完全漏列的項目**：#6 命令重入防呆、#9 配方不存在自動產生仍回 OK、#10 樣板缺檔不回 ERR、#20 CF_GET_RESULT 回傳內容與粒度、#33 TuningRecipe 語意改變、#34 IndentLeft/Right、#31 AlignResultSave、#51 小圖上限改為每張計、#44 DetectReason / 檔名 Dr 段、#54 原圖格式改成 raw .bin、#62 LastRecipe、#70 單一實例、#71 關閉確認、#74 曝光變更日誌。
12. **docs/CLAUDE.md §5「detectMode 差一格」**：troubleshooting 20261104 案例已證實 P9 正確，該段疑慮可以結案（文件範例錯，程式對）。
