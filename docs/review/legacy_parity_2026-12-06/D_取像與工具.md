# 舊版 vs 新版功能對照 — D 組：取像卡 / 序列埠 / 演算法測試工具 / Log / Ref / 部署

- 舊版根目錄：`/home/user/cf-aoi/Reference/PrjCfAoi/`（以下簡寫 `R/`）
- 新版：`/home/user/Addis/cf-aoi`（main = bbb6355，以下簡寫 `N/`）
- 只讀。新版每一列都打開原始碼核對過，不是只看文件。

## 先講三個大前提（讀表前要知道）

1. **舊版 FrameGrabber 實際上只編兩個後端**：`FrameGrabber.vcxproj:259-261` 只編 `Fg_FileLoad.cpp`、`Fg_Matrox.cpp`、`MilHookProcess.cpp`；而 `PrjCfAoi/Class/FrameGrabberManager.cs:31-39` 只會建立 `Fg_Matrox`（離線模式不建 FileLoad，改走自己的 `_getImageFromFile`）。Dalsa / Silicon(CL/CXP) / MatroxCXP 都是沒編進去的死碼。掃描方向、Flip、CXP 曝光、Bayer、編碼器這些「看起來有」的功能，生產版其實沒有。
2. **LogRecorder 的 `LogMgr`（7 通道）沒有任何專案在用**；PrjCfAoi 只用 `LogRcdr` 開三個檔（`MdlVar.cs:36-42`）。
3. **PrjTestBaslerCom 只是半成品**：「Send Exposure / Gain」兩顆按鈕只把封包印到 Console（`Form1.cs:345-373`，真正送出的呼叫被註解掉），只有「Change Programmable」會真的寫 COM 埠。正式的序列埠功能在 PrjCfAoi 的 `frmBaslerCom.cs`，本組一併核對其中跟相機命令有關的部分。

## 對照表

### A. 取像卡 / 相機介面 / 觸發 / 緩衝

| # | 功能（白話） | 舊版位置（檔:行） | 新版位置（檔:行 或「無」） | 狀態 | 差異說明 / 風險 | 建議 |
|---|---|---|---|---|---|---|
| 1 | 取像卡後端抽象（一個介面接多種取像卡） | `R/FrameGrabber/FrameGrabber.h:8-25`；`FrameGrabber.vcxproj:259-261` | `N/grab/src/camera.h:56-96`（ICamera：pylon / eBUS） | ⚪ | 舊：Matrox Camera Link 取像卡（MIL）。新：raL8192 原生 GigE（pylon）＋ L803K 經 iPORT CL→GigE（eBUS），不再用取像卡 | 無 |
| 2 | 指定每台 IP 用哪個 Digitizer／哪台相機 | `R/FrameGrabber/Fg_Matrox.cpp:8-48`（`MdigAlloc(DigNum)`）；`R/PrjCfAoi/Class/Configuration.cs:19-20`（DigitizerNumber） | `N/grab/src/camera.h:19-36`；`N/grab/src/cam_manager.cpp:180-210,317-331,398`（DeviceUserID `CCDnn` 優先，其次 `cam_map.json` MAC） | ✅ | 新版用相機 flash 裡的名稱綁定，不靠插槽順序；沒身分時會警告 | 無 |
| 3 | 只收 Mono 8-bit，否則報錯不開 | `R/FrameGrabber/Fg_Matrox.cpp:88-92` | `N/grab/src/cam_pylon.cpp:85-91`（`TrySetValue("Mono8")`）；`N/grab/src/cam_ebus.cpp:432` | 🟡 | 新版**設成** Mono8，但 pylon 用 `TrySetValue`，設不進去不會讓 open 失敗，也沒讀回比對（只在 :150 印出來） | open 後讀回 PixelFormat，不是 Mono8 就 fail-fast（跟 ROI 同等級） |
| 4 | 影像尺寸（寬 8160/8192 × 每張 5000 行） | `R/FrameGrabber/Fg_Matrox.cpp:66-86`（從 DCF 讀 SizeX/Y）；`R/PrjCfAoi/Class/FrameGrabberManager.cs:24-25` | `N/grab/src/main.cpp:43-54,254,317`；`N/grab/src/cam_pylon.cpp:100-141`（設不進 → fail-fast；>3573 行自動 2×2500 拼接） | ✅ | pylon 比舊版嚴格。⚠ eBUS 路徑 `cam_ebus.cpp:434-437` Width/Height 設不進只印警告，改讀實際值繼續跑 | eBUS 也改成 fail-fast（行數跟配方 ImageSizeY 不符會造成對位/座標錯） |
| 5 | 取像緩衝（每片 FrameCnt 張，排成一張大圖的子區，開拍前清黑） | `R/FrameGrabber/Fg_Matrox.cpp:124-184` | `N/grab/src/cam_pylon.cpp:270-320`；`N/grab/src/cam_ebus.cpp:466-471`；逐幀經 RDMA 送 IP | ✅ | 架構不同（逐張串流），每張仍帶 slice 編號 | 無 |
| 6 | **觸發方式**：硬體 frame trigger，一次觸發收 FrameCnt 張 | `R/FrameGrabber/Fg_Matrox.cpp:243-249`（`M_TRIGGER_FOR_FIRST_GRAB + M_FRAMES_PER_TRIGGER`）；`R/Ref/L803k_…_FourCCD_0919.dcf` 表頭「Fixed Line Scan with Frame Trigger」 | `N/grab/src/cam_pylon.cpp:87-91`（`TriggerMode=Off` free-run）；`N/grab/src/main.cpp:13-15,677-731`（GRAB_START = 軟體觸發，收滿 N 張自動停）；`N/grab/CLAUDE.md:301` | ❓ | **最大行為差異**。舊版是「玻璃到位 → 外部 TTL → 取像卡開始收」；新版是「收到 GRAB_START 命令就開始收」，起拍位置誤差靠 IP 對位吸收。CLAUDE.md 記的是「free-run 不用 encoder」，跟「有沒有 frame trigger」是兩件事，舊程式明確等第一個觸發才開始 | 現場確認：產線有沒有接進片感測器到取像卡 AUX；確認後在 docs 寫清楚，並量測命令→起拍時間的分布是否在對位搜尋範圍內 |
| 7 | 每片張數 | `R/PrjCfAoi/Class/CamProc.cs:1035-1045`（Configuration.FrameCnt） | `N/grab/src/main.cpp:27,247,711`（`--frames-per-panel` / GRAB_START 參數 / appsettings `Grab.FramesPerPanel`） | ✅ | 無 | 無 |
| 8 | 取像／檢測逾時（上位機 Param1 給逾時，預設 3 分；-5 秒、最少 20 秒；逾時就中斷這片照樣出結果） | `R/PrjCfAoi/Class/MainProc.cs:563-583`；`CamProc.cs:1497-1501`；`Fg_Matrox.cpp:62`（取像卡本身無限等） | `N/grab/src/main.cpp:680-686`（timeout_ms **被忽略**，已知限制 B8）；`N/control/src/Controllers/PanelHealth.cs:157,184-215`（預設 40 s，到時只開 P05 異常卡） | 🟡 | 新版逾時只「通報」不「中斷」；預設值 3 分→40 秒、沒有 -5 秒／最少 20 秒的修正 | 決定逾時後要不要自動 GRAB_STOP；預設值跟上位機確認 |
| 9 | 中斷等待影像（CF_STOP 或逾時時放掉卡住的 GetImage） | `R/FrameGrabber/Fg_Matrox.cpp:290-299,324-327`；`R/PrjCfAoi/Class/MainProc.cs:368,1007` | `N/grab/src/main.cpp:736-763`（GRAB_STOP 有逾時、回報卡在哪一步）；`N/grab/src/camera.h:86-89`（stop_phase） | ✅ | 新版多了「停不下來時說卡在哪」 | 無 |
| 10 | 停止取像／釋放資源 | `R/FrameGrabber/Fg_Matrox.cpp:101-122,187-230,262-283`；`FrameGrabberManager.cs:200-208` | `N/grab/src/cam_pylon.h:40-42`；`N/grab/src/cam_ebus.cpp:510-520` | ✅ | 無 | 無 |
| 11 | 每張到達計數／時間 log | `R/FrameGrabber/MilHookProcess.cpp:16-27`（Console 印時間＋張數） | `N/grab/src/cam_pylon.h:50-51`（grabbed/dropped）；`N/grab/src/main.cpp:484-491,958`（panel_report 每台明細） | ✅ | 新版多了掉幀數 | 無 |
| 12 | 相機斷線／故障處理 | 舊版無（無限等待、例外往上拋） | `N/grab/src/cam_pylon.h:53-62`（faulted 不拖垮其他台） | ✅ | 新版比舊版多 | 無 |
| 13 | **離線模式**：CF_LOAD_RECIPE 的 detectMode≠0 → 改從 `OfflineLoadImageFolder\IPnn\IPnn_Origin000000.tif/.bmp` 讀圖；缺檔填黑並記 ErrorLog | `R/PrjCfAoi/Class/FrameGrabberManager.cs:28-40,66-93,109-155`；`MainProc.cs:384-393`；`CamProc.cs:1127-1130,1401-1417` | `N/control/src/Controllers/UpstreamWiring.cs:30`（`_detectMode` 收了但**沒用**）；替代：IP `cfaoi-ip-offline` 服務、`N/ip/src/image_source/file_source.cpp:75-79`、`N/tools/autotune/replay_glass.py`＋`N/grab/src/image_replay_sender.cpp` | 🟡 | 「讀舊圖跑」的能力有，但**上位機不能再用命令切換**；要人工切 systemd 服務（`scripts/deploy/README.md`）。缺檔填黑繼續跑的行為也沒有 | 跟上位機確認 detectMode=1 是否實際會用；會用就要接；不用就在 UpstreamServer 回 ERR 而不是默默照線上跑 |
| 14 | 未編進生產版的後端：Dalsa（SaveImage 存圖）、Silicon CL/CXP（編碼器補償、`ssd` 掃描方向）、MatroxCXP（曝光、TriggerMode、軟體觸發、Flip X/Y、Bayer 轉換、編碼器方向）、Fg_FileLoad（找最新資料夾讀 `Slice###\IP0_S{n}_Origin`） | `R/FrameGrabber/Fg_Dalsa.cpp`、`Fg_SilconCL.cpp:402-474`、`Fg_SiliconCXP.cpp`、`Fg_MatroxCXP.cpp:389-514`、`Fg_FileLoad.cpp:147-215`；`Fg_Matrox.cpp:319-322`（SetScanDirection 空的） | 無（只有 `N/tools/cam_align/cam_align.py:73,1558-1560` 的顯示旋轉/鏡像） | ⚪ | 舊版生產沒用到（沒編譯／沒建立）。曝光功能另見 #18 | 無 |
| 15 | L803K 取像卡設定檔（DCF：8160 px、2 tap 8-bit、60 MHz、frame trigger TTL、取像卡產生 ExSync 週期） | `R/Ref/L803k_8160_8bit2taps_FlsFt_AbsFrameTrigOpto_Pin15-9_preliminary_v1_FourCCD_0919.dcf`；注意 `Fg_Matrox.cpp:35-39` 用 `"M_DEFAULT"`，**不讀** BootConfig.CamFilePath | `N/grab/src/cam_ebus.cpp:415-500`（tap/位元設定依 iPORT flash；行週期改由相機序列埠設） | ❓ | 舊版現場實際載入哪個 DCF 要看 MIL Config，Ref 這份是「preliminary」。新版 iPORT 的 tap 幾何沒在程式裡設，也沒檢查 | 現場比對 iPORT 的 CL 設定（tap 數、tap 順序）與舊 DCF；把檢查加進 cl_health |
| 16 | 行速率（決定影像比例尺） | 舊：DCF 的 EXP 計時器（取像卡產生） | `N/grab/src/cam_pylon.cpp:118-137`（AcquisitionLineRateAbs＋讀回 Resulting）；`N/grab/src/cam_ebus.cpp:254-265,482-489`（L803K 寫行週期 0x1601，失敗 fail-fast）；`N/grab/src/main.cpp:251-253`（預設 12000 Hz） | ✅ | 新版顯式設定並讀回，比舊版透明 | 無（L803K 需搭配 #20） |
| 17 | 停用某台 IP（CamEnable=false → 直接回完成） | `R/PrjCfAoi/Class/Configuration.cs`（CamEnable）；`CamProc.cs:107,1195-1200` | `N/grab/src/control_server.h:10-17`；`N/grab/src/main.cpp:927-953,1090`（disabled_cams 降級運轉） | ✅ | 新版改成 ARM/GRAB_START 參數 | 無 |
| 18 | 左右不可用內縮量（IndentLeft/Right：對位後 ROI 夾在邊界內並記 WarningLog） | `R/PrjCfAoi/Class/Configuration.cs:22-26`；`CamProc.cs:1332-1360` | 無（grep `indent` 在 control/ip/grab 都 0 筆） | ❌ | 相機兩側暗區/不可用區可能被檢到 → 假 NG。屬 CamProc 範圍，**請負責 CamProc 的組再核一次** | 加進 per-camera 設定，ROI 對位後夾邊 |

### B. 序列埠 / Basler 相機命令

| # | 功能（白話） | 舊版位置（檔:行） | 新版位置（檔:行 或「無」） | 狀態 | 差異說明 / 風險 | 建議 |
|---|---|---|---|---|---|---|
| 19 | 設曝光時間（µs，暫存器 0x1501，float） | `R/PrjTestBaslerCom/Form1.cs:39-89,185-242`；`R/PrjCfAoi/frmBaslerCom.cs:210-222,352-361` | `N/grab/src/cam_ebus.cpp:249-250,653-657`（L803K）；`N/grab/src/cam_pylon.cpp:355-370`（raL8192 ExposureTimeAbs）；`N/grab/src/control_server.cpp:243-287`（SET_CAM_PARAMS，範圍 2–10000 µs） | ✅ | 新版寫入後讀回實際值 | 無 |
| 20 | 設增益 | 舊：0x0E01，float（dB）`Form1.cs:91-141,245-302`；`frmBaslerCom.cs:363-372` | 新：0x0E0D，raw u16（256 = 0 dB）`N/grab/src/cam_ebus.cpp:251-252`；pylon `GainRaw` `cam_pylon.cpp:361` | 🟡 | 單位從 dB 改成 raw。舊 `camera_settings.ini` 的增益數值**不能直接搬**到 `cam_config.json` | 搬舊參數時寫換算表（L800 手冊），或 UI 同時顯示 dB |
| 21 | **切換曝光控制模式為「ExSync Programmable」（寫 0x1401）**，舊版改曝光前一定先切 | `R/PrjTestBaslerCom/Form1.cs:144-182`；`R/PrjCfAoi/frmBaslerCom.cs:109-158`（SwitchToWriteMode） | 無：`N/grab/src/cam_ebus.cpp:153` 只在註解提到 0x1400；`N/tools/cam_align/l800_serial.py:45,282` 只讀不寫 | ❌ | 新版靠相機 flash 剛好在對的模式。模式不對時曝光、行週期可能寫了但不生效（讀回值仍正常 → 看不出來） | ARM 時讀 0x1401，不是預期模式就寫入或 fail-fast；把預期值寫進 grab/CLAUDE.md |
| 22 | 讀回目前曝光／增益 | `R/PrjCfAoi/frmBaslerCom.cs:224-265,374-381,464-490` | `N/grab/src/cam_ebus.cpp:659-664`；`N/grab/src/main.cpp:801-815`（GET_CAM_PARAMS） | ✅ | 無 | 無 |
| 23 | 開機自動把每台參數套到相機（`camera_settings.ini`，COM3–COM6） | `R/PrjCfAoi/frmBaslerCom.cs:267-350,392-428` | `N/grab/src/main.cpp:97-151,583-593`（ARM 時依 `cam_config.json` 每台套用並讀回存檔） | ✅ | 新版可到 37 台，不限 4 個 COM | 無 |
| 24 | 參數修改稽核 log（`Log\Camera\yyyy-MM-dd.txt`，「原值 → 新值」） | `R/PrjCfAoi/frmBaslerCom.cs:41-60` | 只有 `N/grab/src/control_server.cpp:283`、`main.cpp:589` 的 printf（只有新值，進 journal / `~/cfaoi_logs/grab_*.log`）；Control `SystemSettingsViewModel.cs:405-415`、`CameraWorkbenchViewModel.cs:258-268` 都沒寫 LogService | 🟡 | 出問題時查不到「誰在什麼時候把哪台從多少改成多少」 | SET_CAM_PARAMS 成功時 Control 寫一筆 `Log.Info("CCDnn 曝光 a→b")`（舊值從 GET 取） |
| 25 | 序列協定（封包組裝、校驗、ACK/NAK） | `R/PrjTestBaslerCom/Form1.cs:22-36`（CRC16 未使用）、`:75-86`（XOR+1 校驗，實驗中）；`frmBaslerCom.cs:160-208` | `N/grab/src/cam_ebus.cpp:146-310`（L800 手冊 BCC、ACK/NAK 重試 3 次、讀回應掃描） | ✅ | 新版照手冊實作並已在調機工具實機驗證 | 無 |
| 26 | 序列埠連線（COMn，9600 8N1） | `R/PrjTestBaslerCom/Form1.cs:168,228,288`；`frmBaslerCom.cs:114,162,233` | `N/grab/src/cam_ebus.cpp:156-178`（iPORT Bulk0 UART 9600 8N1） | ✅ | 不再需要 COM 埠對應表 | 無 |
| 27 | 測試工具畫面（COM/曝光/增益輸入框、訊息視窗） | `R/PrjTestBaslerCom/Form1.cs:304-378`；`Form1.Designer.cs:47-127` | `N/tools/cam_align/cam_align.py`（⚙ 曝光/增益/行數）；Control 相機 tab `SystemSettingsViewModel.cs:400-430` | ⚪ | 舊工具是開發用、按鈕沒真的送 | 無 |
| 28 | Camera Link 序列命令 `ssd 0/1`（掃描方向） | `R/FrameGrabber/Fg_SilconCL.cpp:402-474` | 無 | ⚪ | 未編譯，生產沒用 | 無 |

### C. 演算法測試工具（PrjAlgorithmTestTools）→ 新版 Control「Step 1」＋ IP offline

| # | 功能（白話） | 舊版位置（檔:行） | 新版位置（檔:行 或「無」） | 狀態 | 差異說明 / 風險 | 建議 |
|---|---|---|---|---|---|---|
| 29 | 只允許開一個視窗（重複開會跳到前景） | `R/PrjAlgorithmTestTools/Program.cs:18-65` | 無 | ⚪ | 工具性質，不影響生產 | 無 |
| 30 | 開啟時自動載入上次測試圖（沒有就用預設圖） | `R/PrjAlgorithmTestTools/frmAlgorithmTestTools.cs:804-916`（TestPath → Img5120x5120.png → Seals.mim） | `N/control/src/ViewModels/Step1ViewModel.cs:42,404-420`（DefaultImagePath） | ✅ | 無 | 無 |
| 31 | 載入單張影像（按鈕、拖放） | `frmAlgorithmTestTools.cs:136-178,1594-1611,1808-1836` | `Step1ViewModel.cs:159-237`；`N/control/src/Views/Step1View.axaml:21-24`（含「從 IP 載入」） | 🟡 | 沒有拖放（Step1View 沒有 DragDrop） | 次要 |
| 32 | **多張影像垂直拼成一整條**再測（存 `@tmpTestFullImage.tif`） | `frmAlgorithmTestTools.cs:180-253,1838-1866` | Control 無；`N/tools/autotune/review_tool.py`（preview 整條縮圖）、IP offline-file 可吃整條 | 🟡 | 在 Control 裡不能直接把多張 slice 拼起來測跨張的缺陷 | 視需要在 Step1 加「多選拼接」 |
| 33 | 從檔名解析 IP 名與張數（`IPnn_Origin000017` → IP01 / 17） | `frmAlgorithmTestTools.cs:109-134` | `N/ip/src/image_source/file_source.cpp:75-79`（只解析 slice 編號） | 🟡 | Control 不解析，缺陷全域 Y 不會自動加 `張數 × 5000` | 次要 |
| 34 | 載入配方（取第一個 DetectRoi 來測） | `frmAlgorithmTestTools.cs:921-955` | `N/control/src/Views/Step1View.axaml:43-60`（配方下拉＋快速調參） | ✅ | 無 | 無 |
| 35 | 存配方 | `frmAlgorithmTestTools.cs:1677-1700` | `Step1ViewModel.cs:372-376` | ✅ | 無 | 無 |
| 36 | 存工具自己的設定（`PrjAlgorithmTestTools.xml`，關閉時詢問） | `frmAlgorithmTestTools.cs:26,1541-1592,1655-1675` | 無（Control 設定在 appsettings） | ⚪ | 工具設定，新版不需要 | 無 |
| 37 | 參數格：HistEq Min/Max、BypassEdge、**Kernel 檔與正規化值×2**、存缺陷圖大小、DetectRoi 全部欄位 | `R/PrjAlgorithmTestTools/Setting.cs:55-111` | `N/control/src/Views/ZoneParamEditorView.axaml`（27 列）＋ Step1 快速調參 | 🟡 | Kernel 檔／正規化值不能選（新版寫死，見 #66）；HistEq Min/Max 新版無對應 | 見 #66 |
| 38 | **多個測試框**（Add/Delete Rect、Ctrl+A/Ctrl+D、滑鼠拖拉；每框各跑一次） | `frmAlgorithmTestTools.cs:474-570,572-803,1613-1653,1761-1772`；`Setting.cs:33-53,103-104` | `N/control/src/Controls/RoiImageView.axaml.cs:114-136`（只框一個 PrimaryZone，寫回配方） | 🟡 | 新版一次只能測一個區域；舊版的框是「測試區」不是配方 ROI | 次要；需要時讓 Step1 可暫時框多區只測不存 |
| 39 | 按 Test：每框 → Remap → **5×5 kernel × SmoothTimes** → 3×3 kernel × SmoothTimes2 → CUDA 偵測 | `frmAlgorithmTestTools.cs:963-1153` | `Step1ViewModel.cs:283-310`（送 IP）；`N/ip/src/config/zone_config_adapter.cpp:188-195`（兩個次數都解析）；`N/ip/src/gpu/gpu_pipeline.cpp:331-345`（**只做 3×3**） | 🟡 | `smooth_times`（5×5）解析了但 GPU 流程沒用 → 配方若 SmoothTimes>0，新版結果會跟舊版不同 | 確認正式配方的 SmoothTimes；>0 就要補 5×5，或載入時拒絕 |
| 40 | Sobel 二次檢測（另一次平滑 → Sobel → 用 Sobel 門檻再檢，跟第一輪去重後合併） | `frmAlgorithmTestTools.cs:1170-1228` | 無（ip/src/gpu 內 0 筆 sobel，只有 `gate_verify.cpp` 測試資料） | ❌ | 同 6 月表 #19，仍缺 | 依正式配方 SobelDetectEnable 決定優先序 |
| 41 | 邊緣略過（BypassEdge）＋框外缺陷過濾 | `frmAlgorithmTestTools.cs:1230-1246` | `N/ip/src/defect_rules.h:12,36` | ✅ | 無 | 無 |
| 42 | 缺陷太多時不畫（超過 nudMaxDrawDefectCnt 略過該框；列表 ≥3000 不全畫） | `frmAlgorithmTestTools.cs:1249-1254,1708` | `Step1ViewModel.cs:37,84,314-320`（上限 10000＋縮圖 200＋密度警告） | ✅ | 新版多了「達上限」警告 | 無 |
| 43 | 每顆缺陷存小圖（`Defect_{IP}_Slice{n}_…`） | `frmAlgorithmTestTools.cs:1296-1330,1400-1440` | `N/control/src/Views/Step1View.axaml:98-99`（Debug 存全圖 → IP 存）；`N/ip/src/result_saver.cpp:312-367` | ✅ | 無 | 無 |
| 44 | 輸出檔：`TestResult.xml`、`{IP}_ResultInfo.xml`（Y 加 張數×ImageSizeY）、`ZoneConfig{n}.xml`、`*_Draw.tif` | `frmAlgorithmTestTools.cs:1145,1478-1521` | `N/ip/src/result_saver.cpp:280-289,367`（`_ResultInfo.json`＋overlay PNG） | 🟡 | 格式 XML→JSON；沒有 ZoneConfig 轉出快照（新版 flight_recorder 只在出事時記） | 只要下游不讀舊 XML 即可；確認 |
| 45 | Debug 中間影像（Src / Proc / Cmp / Cuda / Smooth 各存一張 tif） | `frmAlgorithmTestTools.cs:1155-1168` | 無 | ❌ | 調參時看不到「平滑後」「比較圖」長什麼樣，難判斷誤判原因 | IP offline 加 debug 旗標輸出中間圖 |
| 46 | 缺陷列表＋點選高亮 | `frmAlgorithmTestTools.cs:391-422,1702-1720` | `N/control/src/Views/Step1View.axaml:82-129`（縮圖牆、大圖框、←/→） | ✅ | 無 | 無 |
| 47 | 把配方 ROI 疊畫在圖上 | `frmAlgorithmTestTools.cs:424-436,1868-1898` | `N/control/src/Controls/RoiImageView.axaml.cs:18-21`（AllZones） | ✅ | 無 | 無 |
| 48 | 狀態列（尺寸、座標、灰階值、縮放、選取、配方、區域、缺陷數）＋滾輪縮放 | `frmAlgorithmTestTools.cs:572-803`；`Designer.cs:405-453` | `N/control/src/Views/Step1View.axaml:27-33`；`RoiImageView.axaml.cs:69-89` | ✅ | 新版多了量測（M 鍵） | 無 |
| 49 | 游標處裁圖存 BMP（Ctrl+C，檔名含 IP/時間/座標） | `frmAlgorithmTestTools.cs:1728-1759,1794-1797` | 無（只有 `Step1ViewModel.cs:384-402` 選中缺陷存 OK/NG PNG） | ❌ | 現場截樣本給 AI 或報告要另外找工具 | 次要；可加「裁游標處」 |
| 50 | 批次中心裁切（選資料夾 → `@CutResult_NxN`） | `frmAlgorithmTestTools.cs:1900-2000` | 無 | ❌ | 次要 | 需要再用 Python 補 |
| 51 | 「Remap」「HistEq」「Reload」按鈕（**實際做的是水平 / 垂直 Sobel 檢視**，名稱與行為不符） | `frmAlgorithmTestTools.cs:2002-2090`；`Designer.cs:208-230` | 無 | ⚪ | 只是檢視用的實驗按鈕 | 無 |
| 52 | 清暫存資料夾（Ctrl+E，有確認）／開結果資料夾（Ctrl+F） | `frmAlgorithmTestTools.cs:438-460,1775-1792` | 無 | ⚪ | 新版結果在 IP，Control 不留暫存 | 無 |

### D. Log（LogRecorder）

| # | 功能（白話） | 舊版位置（檔:行） | 新版位置（檔:行 或「無」） | 狀態 | 差異說明 / 風險 | 建議 |
|---|---|---|---|---|---|---|
| 53 | 系統 / 錯誤 / 警告三種日檔（`{Root}\Log\SysLog_yyyyMMdd.dat` 等，每天換檔，開關檔記 START/END） | `R/LogRecorder/LogRcdr.vb:18-88`；`R/PrjCfAoi/Class/MdlVar.cs:36-42`；`frmCfAoi.cs:235-239` | `N/control/src/Services/LogService.cs:23-44,56-116`（`logs/control_yyyyMMdd.log`，每行帶 INFO/WARN/ERROR） | ✅ | 三檔合一用等級標記；沒有 START/END 行（改由啟動訊息代替） | 無 |
| 54 | 畫面上三個 log 視窗（滿 1000 行清掉） | `R/PrjCfAoi/Class/MdlVar.cs:46-140` | `LogService.cs:25-43`（保留最近 1000 筆，紅/藍/黃） | ✅ | 舊版有個怪行為：RTB 為 null 時連檔案都不寫（`MdlVar.cs:52`）；新版先落地再顯示 | 無 |
| 55 | 寫 log 失敗的處理 | `R/LogRecorder/LogRcdr.vb:40-42,58-61,81-86`（跳 MessageBox） | `LogService.cs:111-115,148-162`（只寫 stderr，60 秒同訊息只印一次） | ✅ | 新版不會因磁碟滿一直跳視窗卡住產線 | 無 |
| 56 | 舊 log 清除 | 舊版無 | `LogService.cs:63,118-146`（30 天）；`N/scripts/deploy/install_linux_services.sh:83-129`（cfaoi-cleanup、journald 上限 4G） | ✅ | 新版多 | 無 |
| 57 | LogMgr 7 通道（Sys/Err/NetRec/NetSend/Prc/Msk/GetImg＋各自 RTB） | `R/LogRecorder/LogMgr.vb:27-453` | 不需要 | ⚪ | **沒有任何專案呼叫 LogMgr**（全 repo grep 只命中它自己）；上位機收發 log 新版另有 `cf_yyyyMMdd.log`（`LogService.cs:50,60`） | 更正 6 月表 #20 |
| 58 | 取像端／檢測端 log | 舊版同一個行程寫同一組檔 | `N/scripts/launchers/Grab-Linux.sh:7,35`（`~/cfaoi_logs/grab_YYYYMMDD.log`）＋journald；`N/ip/src/diag/flight_recorder.h:1-25`（出事才寫 `_diag/*.jsonl`、`incident_*.json`） | ✅ | 新版分散在三種機器，但各自有落地 | 無 |

### E. Ref/ 內容與使用狀況

| # | 功能（白話） | 舊版位置（檔:行） | 新版位置（檔:行 或「無」） | 狀態 | 差異說明 / 風險 | 建議 |
|---|---|---|---|---|---|---|
| 59 | `Matrox.MatroxImagingLibrary.dll`（MIL .NET，影像處理／取像／顯示全靠它） | 6 個 csproj HintPath | OpenCV＋CUDA（ip）、ImageSharp（control） | ⚪ | 架構替換 | 無 |
| 60 | `Brandy.dll`（AI 分類推論 CspResnet） | `R/PrjCfAoi/Class/AiProc.cs:1,81-86`；`CamProc.cs:856-862` | `N/ip/src/ai/`、`N/ip/models/gpu_model/` | ⚪ | 換成自家 GPU 模型；**AI 行為對照屬其他組** | 由 AI 組核 |
| 61 | `SubSystemControl.dll`（AUO 上位機連線 CSubSystemDispatcher） | `R/PrjCfAoi/Class/MainProc.cs:43,219-221`；`InnerSubSystem.cs:27` | `N/control/src/Controllers/UpstreamServer.cs` | ⚪ | 協定對照屬通訊組 | 由通訊組核 |
| 62 | `MaterialSkin.dll`、`Microsoft.WindowsAPICodePack(.Shell).dll`（登入畫面外觀、選資料夾對話框） | `R/PrjAoiSettingEditor/frmLogin.cs` 等；`frmAlgorithmTestTools.cs:1954`（CommonOpenFileDialog） | Avalonia 內建 | ⚪ | 無 | 無 |
| 63 | `AI2.0_10.2/`、`AI2.0_11.1/`（onnxruntime、cudnn64_8、YOLO、Emgu/OpenCV 3.4、ZedGraph 執行期 DLL 包） | `R/Ref/AI2.0_*`（沒有任何 csproj 參照，是佈署時手動帶的執行期） | 不需要 | ⚪ | 無 | 無 |
| 64 | 圖示（CfAoi.ico、AlgorithmTest.ico 等）；`DALSA.SaperaLT.SapClassBasic.dll`（csproj 有 HintPath 但檔案不在 Ref） | `R/Ref/Icon/`；FrameGrabber.vcxproj | 不需要 | ⚪ | Dalsa 後端本來就沒編 | 無 |
| 65 | L803K DCF | 見 #15 | 見 #15 | （見 #15） | — | — |

### F. 部署 / 濾波設定

| # | 功能（白話） | 舊版位置（檔:行） | 新版位置（檔:行 或「無」） | 狀態 | 差異說明 / 風險 | 建議 |
|---|---|---|---|---|---|---|
| 66 | **濾波 kernel 檔**：根目錄 `Custom kernel filter.mim`（解出來是 5×5 全 1、8-bit，MIL 10 TIFF）由 `_Filter.bat` 發到各台；程式預設讀的卻是 `Custom kernel filterGau5x5_273.mim`／`Gau3x3_8.mim`（repo 沒有這兩個檔），配方可改 KernalFile/KernalValue | `R/Custom kernel filter.mim`；`R/@CopyToEachProg_Filter.bat:1-6`；`R/ClibCf/RecipeSetting.cs:47-60`；`R/ClibMilNetHelper/MilNetHelper.cs:93-110`；`R/PrjCfAoi/Class/CamProc.cs:1071-1096`（**bug：載 KernalFile2 前檢查的是 KernalFile 是否存在**） | `N/ip/src/gpu/cuda_kernels.cu:1329-1350`（3×3 寫死：中心 4＋上下左右各 1，÷8）；5×5 沒做（見 #39） | ❓ | 新版 3×3 權重是推測的；舊現場真正用的 `Gau3x3_8.mim` 內容沒有拿到，無法確認一樣 | 向現場要 `Custom kernel filterGau5x5_273.mim`、`Gau3x3_8.mim` 兩檔與正式配方的 KernalFile 值，再比對 |
| 67 | 一鍵把新版程式發到 6 台 IP 電腦（UNC `\\192.168.5.101–106\Cf_Aoi\Prog` 或對應磁碟 O:–T:；分 Main / Algorithm / Editor / Filter / 全部 幾個批次檔） | `R/@CopyToEachProg.bat`、`_Main.bat`、`_Algorithm.bat`、`_Editor.bat`、`_Filter.bat` | `N/scripts/deploy/make_update_package.sh`、`apply_update.sh:1-12,83-85`（USB 帶 git bundle，每台 Grab 主機執行一次，可順便 `--spark`）；`install_linux_services.sh` | 🟡 | 新版比較安全（只能往前更新、編譯失敗不留半套），但**沒有一次推到所有主機**的指令；Grab 主機多台時要逐台跑。舊版發的是 Debug 版 | 若 Grab 主機 >2 台，加一個「列主機清單逐台套用」的包裝 |
| 68 | 發 AI 模型（`D:\Cf_Aoi\CF_AOI.onnx` → 各台 `AI_Model\`） | `R/@CopyToEachProg_AIMODEL.bat:1-6` | `N/ip/models/gpu_model/*.bin`（跟著 git 版本走）；`N/ip/src/main.cpp:137,272` | ✅ | 模型與程式同版本，不會版本錯配 | 無 |

## 統計

| 狀態 | 項數 |
|---|---|
| ✅ 已有 | 30 |
| 🟡 部分 | 13 |
| ❌ 缺 | 6 |
| ⚪ 不需要 | 15 |
| ❓ 待確認 | 3 |
| 合計（不含 #65 指向列） | 67（加 #65 共 68 列） |

（#18 IndentLeft/Right、#60 AI、#61 上位機屬跨組，結論請對應組再核。）

## 重要缺漏前 10 名（影響生產 → 品質 → 操作）

1. **#6 觸發方式不同（❓，生產）**：舊版等硬體 frame trigger 才開始收；新版收到 GRAB_START 就開拍。先確認產線有沒有進片感測器接到取像卡；若有，起拍位置會隨上位機命令時間漂移，要量對位能不能吸收。
2. **#21 L803K 沒設曝光控制模式（❌，生產/品質）**：舊版改曝光前必寫 0x1401；新版完全不寫，靠相機 flash。模式不對時曝光、行週期寫了不生效且讀回看不出來。
3. **#13 上位機 detectMode 被忽略（🟡，生產）**：上位機送離線模式時新版照線上跑，不會報錯。
4. **#8 逾時只通報不中斷（🟡，生產）**：GRAB_START 的 timeout_ms 被忽略；Control 40 秒只開異常卡；預設值跟舊版（3 分 -5 秒、最少 20 秒）不同。
5. **#15 iPORT／DCF 設定沒對照（❓，品質）**：tap 數／順序在新版只靠 iPORT flash，沒有程式檢查；舊 DCF 也不是程式實際載入的那份。
6. **#18 IndentLeft/Right 缺（❌，品質）**：相機兩側不可用區沒有夾邊 → 可能假 NG（請 CamProc 組確認）。
7. **#39＋#66 5×5 平滑沒做、kernel 寫死（🟡/❓，品質）**：配方 SmoothTimes>0 時結果會跟舊版不同；3×3 權重沒有拿舊 .mim 比對過。
8. **#40 Sobel 二次檢測缺（❌，品質）**：沿用 6 月 #19，至今仍無。
9. **#20 增益單位改變（🟡，品質）**：舊 ini 是 dB、新版是 raw，搬參數會錯。
10. **#24 相機參數修改沒有稽核 log（🟡，操作）**；其次 #45 沒有 Debug 中間影像、#32 不能多張拼接測試、#49/#50 裁圖工具缺、#3/#4 PixelFormat 與 eBUS 尺寸沒 fail-fast。

## 6 月差距表（docs/STATUS.md）要更正的地方

1. **#20「多通道 log 7→3，缺 NetRec/NetSend/Prc/Msk/GetImg」錯**：7 通道的 `LogMgr` 沒有任何專案在用；舊主程式只開 Sys/Error/Warning 三檔（`MdlVar.cs:36-42`）。新版 `control_*.log` 三等級＋`cf_*.log`（上位機收發）已涵蓋 → 應改 ✅。
2. **#27「file replay 缺（grab）」已過時**：`grab/src/image_replay_sender.cpp` 與 `tools/autotune/replay_glass.py` 已有。
3. **#21「mac_ip_binder L0（雙缺）」已過時**：`grab/src/cam_provision.cpp`、`iport_provision.cpp`、`tools/cam_align/provision.py` 已實作 DeviceUserID＋persistent IP 綁定。
4. **#8「legacy bug：DrawGroupList 沒寫回 DetectRoiList」說法不對**：DrawGroupList 是測試工具自己的「測試區」（`Setting.cs:103-104`），本來就不寫回配方，不是 bug；反而新版少了「多個測試區」（本表 #38）。
5. **表三 `frmBaslerCom`「✅ 完整 = #2」要降為 🟡**：少了曝光模式切換（0x1401，本表 #21）與修改稽核 log（#24），增益單位也變了（#20）。
6. **表三 `frmAlgorithmTestTools`「✅ 核心完整」要降為 🟡**：少了多張拼接、Sobel 二次檢測、Debug 中間影像、游標裁圖、批次裁切、多測試區。另外表中把「Remap / HistEq」當影像變換，實際上這兩顆按鈕做的是水平/垂直 Sobel（`frmAlgorithmTestTools.cs:2002-2077`）。
7. **won't-do 段「FrameGrabber 7 後端」描述不準**：生產版只編 Matrox＋FileLoad（`FrameGrabber.vcxproj:259-261`），而且只建立 Matrox；其他後端的功能（掃描方向、Flip、CXP 曝光、Bayer）舊版生產本來就沒有。
8. **#29「Remap/Smooth 連欄位都無」已部分過時**：Remap、SmoothTimes、SmoothTimes2 現在都會解析，Remap 與 3×3 已執行；只剩 5×5（SmoothTimes）解析了沒執行（`zone_config_adapter.cpp:192` vs `gpu_pipeline.cpp:339`）。
9. **#32 KernalFile/Value**：應註明新版 kernel 是寫死的（`cuda_kernels.cu:1329-1340`），而且舊程式 `CamProc.cs:1086` 檢查 KernalFile2 時寫錯變數。
10. **6 月表漏列**：觸發方式差異（本表 #6）、上位機 detectMode 被忽略（#13）、逾時語意（#8）、曝光模式暫存器（#21）、增益單位（#20）、IndentLeft/Right（#18）、DCF/iPORT 設定對照（#15）、部署無一次推多台（#67）。

## 新版多出、舊版沒有的（參考，不計入統計）

`tools/autotune`（自動調參、平台法、對位 Mark 自動挑選、驗證 IP）、`tools/triage`（一鍵健檢＋根因對照）、`tools/testall`（測試總入口）、`tools/cam_align`（掃描、命名、取像完整度、對焦度、尺規分析）、`grab/src/probe_cam_nodes.cpp`（唯讀節點探測）、`cam_mean_gray_test.cpp`、`ip/src/diag/flight_recorder`（出事黑盒子）、log 30 天自動清除、相機故障隔離、掉幀統計。
