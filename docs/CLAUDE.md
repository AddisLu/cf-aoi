# CF-AOI 分散式架構 — 全域 CLAUDE.md

> Claude Code 根目錄 context。各程式子目錄（ip/grab/control）有各自的 CLAUDE.md。
> **核心策略：從 Reference/ 遷移現有程式碼，不從空白重寫。**
> **新 session 工作流程：先讀本文件（總綱）→ 再讀目標模組 CLAUDE.md（見 §9 索引）。**
> 最後全面對齊：**2026-08-02**（三域守門 SUB/DIV/融合、#21 已落地、CF_STOP 已接線、IP 實際模式清單、輸出契約勘誤）。

---

## 1. 目錄結構

```
~/cf-aoi/
├── docs/                   ← CLAUDE.md（本總綱）+ STATUS.md + 6cam_setup_runbook.md
│                             + {ip,grab,control,tools}_程式完整說明.md + verification/ + design/ + html/（教材）
├── ip/                     ← IP 程式（C++ CUDA）
├── grab/                   ← Grab 程式（C++ pylon/eBUS）
├── control/                ← Control 程式（C# Avalonia）
├── tools/                  ← 小工具（現僅 golden_maker；見 tools/README.md）
├── shared/FrameHeader.h    ← RDMA wire format（兩端共用，shared/ 唯一檔）
├── scripts/                ← 驗證腳本（verify_*.py、upstream_simulator.py、estimate_pitch.py 等）
├── recipes/                ← 配方（執行期產物；.gitignore 只放行 recipes/DEFAULT/**）
└── reference/              ← 唯讀，舊版程式碼遷移來源（1.4G **未進 git**、每機自備；
    │                          文件慣用 `Reference/` 大寫，Mac 磁碟實名小寫）
    ├── Demo/               ← 全 GPU 演算法
    ├── PrjCfAoi/           ← 舊版 Windows（PrjCfAoi）
    └── cfaoi_phase1/       ← Phase-1 測試套件
```
> `test_images/` 已不存在（舊規劃殘留；離線影像走 `Paths.ImageDir`/遠端 `LIST_DIR` 瀏覽）。

---

## 2. 系統架構

```
上位機（Master Controller PC，另一台 PC，不是 PLC）
    ↕ TCP port 8787（CF_ 前綴文字命令，| 分隔，\r\n，9 參數回應；見 §5）
CONTROL（C# Avalonia，Linux/Windows/macOS）
    ↓ TCP JSON 8100        ↓ TCP JSON 8200
GRAB（Linux x86）         IP（Linux RTX2080 開發 / DGX Spark 生產）
    → RDMA libibverbs →
```

### 實機網路與 IP 配置（2026-10-05 定案、**2026-10-13 換 Spark**；fab 內無網路）

> **2026-10-13 Addis**：機台用 **spark-02（Tailscale `spark-3961`）= 上排 37 CCD 的 IP**、**spark-03（`spark-010f`）= 下排 18 CCD 的 IP**，
> 兩台以 port1 互連（Loop 雙機大模型）。**spark-c16f 移往公司內網，不再是機台一部分**（舊驗證/模型都在它上面，部署到 spark-02/03 前勿刪）。
> ⚠️ spark-02 與 spark-03 的 SSH 主機金鑰相同（同一映像複製）→ 進 fab 前各自重新產生。

> **Tailscale 只是開發期遠端用**（`*.tailffdb68.ts.net`），fab 內不存在 → 產線設定一律用下表的 IP。
> 細節與實測：STATUS「截取中心移機 + 6 相機全鏈」、[grab_machine_migration.md](grab_machine_migration.md)。

| 機台 | 網口 | IP | 接到 | 線位是否固定 |
|---|---|---|---|---|
| **Control**（Windows，= 上位機同機，線上人員唯一螢幕）| 任一網口 | 192.168.10.1/24 + `route -p add 192.168.3.0/24 via 192.168.10.21` | Grab `enp3s0` 直連 | Grab 端**固定** `enp3s0` |
| **Grab**（`user-IMB-M47`，i9-14900K）| 板載 `enp3s0`（I226 2.5G）| 192.168.10.21/24（控制網，**兼路由** ip_forward=1）| Control | **固定** |
| | ConnectX-5 f0 `enp1s0f0np0`（MAC …:CC:18）| 192.168.3.2/24，MTU 9000 | Spark port0 DAC 直連（RDMA）| **固定**（bootstrap 以 MAC 認卡）|
| | ConnectX-5 f1 `enp1s0f1np1`（MAC …:CC:19）| 192.168.5.200/24、169.254.0.200/16、192.168.4.2/24，MTU 9000 | 交換機 100G 埠（現 5945 `HGE1/0/25`）| 交換機端任一 100G 埠皆可 |
| | 板載 `enp4s0`/`enp5s0` | 未用 | — | — |
| **Spark 上排**（spark-02，`spark-3961`）| port0 `enp1s0f0np0`（`cf-rdma`）| 192.168.3.1/24 + 回程路由 192.168.10.0/24 via 192.168.3.2 | Grab f0 | **固定** |
| | port1 `enp1s0f1np1` / `enP2p1s0f1np1` | 177.x / 178.x | spark-03（Spark↔Spark，Loop 雙機）| **固定** |
| **Spark 下排**（spark-03，`spark-010f`）| RJ45 `enP7s7`（NM `cf-ctrl`）| **192.168.10.12/24**，不設閘道（2026-10-13 已設定；**fab 接線：經控制網交換器**接 Control/Grab，目前未接）| 控制網交換器 | 交換器任一埠 |
| | port0 | **192.168.17.1/24**，MTU 9000（下排 RDMA，**2026-12-03 改**：11-13 原訂 192.168.6.0/24，但該段和 DownGrab 第 1 槽模組相機 `enp2s0f0` 撞；同一台主機不能兩個介面同網段）| 下排 Grab `192.168.17.2` | **固定** |
| | port1 | 177.x / 178.x | spark-02 | **固定** |
| **相機** CCD01–CCD37（raL8192）| — | 192.168.5.**nn**（nn = CCD 編號，存在相機內）| 交換機任一 1G 埠 | **不固定**（身分存在相機本身）|
| 交換機 console | USB `/dev/ttyUSB0` | 9600 8N1 | 5945 aux | — |

- **服務埠**：Control ← 上位機 **8787**；Control → Grab **8100**、→ IP **8200**；Grab → IP RDMA **18515**。
  Control `appsettings.json`：`GrabA` = 192.168.10.21:8100、`IpSpark` = 192.168.3.1:8200（ActiveIpNode）。
- **為何相機可亂插、主機線不行**：相機的 CCD 編號與 IP 寫在相機 flash（DeviceUserID + persistent IP），
  grab 以此綁定、與交換機埠無關（交換機 48 個 25G 埠已全部預設 1G）。主機端則是設定綁在**特定網口**
  （ConnectX-5 以 MAC、Spark 以介面名、控制網以 `enp3s0`），插錯埠 = 網段對調/連不上。
- **進 fab 前準備**：[fab_move_checklist.md](fab_move_checklist.md)；**商業化（線上人員只碰 Control）**：[commercial_deploy_plan.md](commercial_deploy_plan.md)。
- **下方陣列（18 × L803K 經 Pleora iPORT，另一組 交換機/Grab/Spark）**：CCD38–CCD55，iPORT persistent IP
  **192.168.4.nn**（尾碼 = 編號；`grab/build/iport_provision set <SN> CCDnn` 寫入），Grab 相機網卡需有 192.168.4.x
  （現行 192.168.4.2）；Grab 以 `GRAB_EXTRA=--camera ebus` 啟動。控制網 .12（Spark）/.22（Grab）。
  **RDMA 直連 `192.168.17.0/24`**（Grab `.2` ↔ spark-03 `.1`，MTU 9000，**2026-12-03 改**，原訂 192.168.6.0/24 與模組相機撞段）→
  下排 `/etc/default/cfaoi-grab` 的 `RDMA_DEST=192.168.17.1:18515`。spark-03 自己有控制網 RJ45（`.12`），
  **不需要**像上排那樣設「控制網經 Grab 轉送」的回程路由。架設步驟見 [lower_grab_setup.md](lower_grab_setup.md)。
- **機台資料夾 `/srv/cfaoi`（Grab，2026-10-05）**：相關軟體、機台 log、參考資料、測試說明、defect 小圖、原始圖、
  參數快照、每日摘要的**唯一固定位置**；`cfaoi-archive.timer` 每 10 分鐘從本機與 Spark（經 192.168.3.1）歸檔。
  夾別與命名規則：[tools/archive/README_CFAOI_HOME.md](../tools/archive/README_CFAOI_HOME.md)（安裝後即 `/srv/cfaoi/README.md`）。
  安裝：`bash tools/archive/install_archive.sh <機台編號>`。驗證用參考圖放 `50_raw/reference/`（永不自動清）。
  LoopEngineering（Spark :4711，本地模型 + RAG）以**遠端路徑** `grab:/srv/cfaoi` 經 SSH 直接讀（不複製）：`tools/archive/loop_register.sh`。
- **運作模式（2026-10-05 定案）**：生產只跑 Control / Grab / IP；機台有問題或調機時由 Windows Control「機況助手」開
  Loop + 大模型（兩台 Spark 叢集，佔 Spark ~80% 記憶體 → 開著時 CF_READY 未就緒）。詳見
  [commercial_deploy_plan.md §8](commercial_deploy_plan.md)；Spark 端設定 `scripts/deploy/setup_loop_mode.sh`。
  兩台 Spark 直連線 = 各自 port1（`enp1s0f1np1` 177.x / `enP2p1s0f1np1` 178.x，MTU 9000）；port0 = Grab RDMA。

### 多 CCD 陣列：三層模型（運算單元 / CCD / per-CCD 配方）— 基礎概念，所有 session 繼承

「IP」一詞在本專案有三義，易混。固定用下列三層詞彙，**勿再混用「IP」一詞**：

1. **運算單元（Compute Unit）** — 實體運算機（DGX Spark / RTX）。跑 IP 程式、對 Control 走 8200 JSON。
   現 **1 台即可算全 37 CCD**：**7.4ms/張為實測**；全 37 CCD 約 8.2s/面板、餘裕 ~73% **係據此投影**
   （假設 ~1110 張/面板、單運算單元序列處理；**未實機跑滿 37 CCD**）。見 verification/verification_report_arm_20260615。
   可水平擴充（預留 GPU 給外圍 AI 區）。Control 現只連單一 `ActiveIpNode`。
2. **CCD / 相機** — 37 個實體插槽 **CCD00–CCD36**。每槽一台相機，有 MAC、綁到某運算單元、狀態 線上/離線 × 已綁/未綁。
   由 Grab `LIST_CAMERAS` 列舉（MAC keying）。
3. **per-CCD 配方分區** — `{recipe}/{分區}/RecipeInfo.xml` = 該 CCD 的本地像素 ROI + 參數 + 對位 Mark(M_AlignRoi)。
   每台 CCD 各自一份（legacy 模型 A：本地 ROI + 各自對位 Mark 吸收起始點差異，見 STATUS #34）。

> 關係：N 顆 CCD : M 台運算單元（現 M=1，1 台算全 37）；每顆 CCD 一份 per-CCD 配方分區。

**約束①（命名 vs 儲存鍵，勿糊改名）**：UI/docs 一律用 **CCD** 詞；但**目前儲存鍵仍是 `IP0`(IpName)**
（`RecipeStore.SelectedIp`、`RecipeService` 寫 `{recipe}/{IpName}/RecipeInfo.xml`）。
**「IP0→CCD 路徑改名」是另一塊、尚未做的 migration，本階段不做**；改名要做時必須：保留 IP 別名讀相容、
驗 IP 端仍載得到配方 + 配方 round-trip + 全引用更新無 drift。→ follow-up，待 Addis 決定時機。
（資料上：`ccd_id`=CCD 概念/UI 名、`recipe_partition`=現行 IpName(如 "IP0")，兩者並存解耦。）

**約束②（拓樸宣告 ≠ live 綁定，勿假 merge）**：`array_topology.json`（機台層）**宣告** 37 槽結構
（ccd_id + 運算單元 + recipe 分區，MAC 多為 TBD）是**真 config**。「哪台 `LIST_CAMERAS` 列舉到的真相機 = 哪個槽」
的 **live 綁定 = #21，已於 2026-07-30 落地**：Grab 端 `cam_map.json`（每機本地，`{mac, cam_id, ccd_id}`，
嚴格模式未列映射拒開）+ 8100 `SET_CAM_MAP` 寫入（Grab L3 / Control 送出端 L2，見 STATUS Gap #21 專節）。
原則不變：**不可**把「宣告的 37 槽」與「列舉到的相機」假裝 merge 成 live 狀態——
宣告狀態(config) 與 偵測狀態(runtime) 分開呈現，`bound==false` 的相機**永不指派任何槽**、不得標「線上」。

---

## 3. 5 步驟驗證流程

| 步驟 | Control | Grab | IP 模式 | 目的 |
|------|---------|------|--------|------|
| 1 | offline 連線 | ❌ | `offline-tcp`（批次 `offline-file`）| 演算法驗證（離線影像）|
| 2 | validate | `--cam-count 1` | `rdma-validate` | 單 CCD 傳輸 |
| 3 | validate | `--cam-count ALL` | `rdma-validate` | 全陣列 + Switch |
| 4 | full + 上位機 | `--cam-count ALL` | `rdma-process` | 存圖調 Recipe |
| 5 | full + 上位機 | `--cam-count ALL` | `rdma-process` | 完整生產 |

> ⚠️ **模式名對齊現況（2026-08 勘誤）**：IP 實際模式 = `offline-file` / `offline-tcp` / `bench` /
> `rdma-validate` / `rdma-process`（`ip/src/main.cpp` 分派；未知模式報錯）。原規劃的
> `image-capture` / `online` **模式名從未實作**——其能力由 **`rdma-process`**（收圖+檢測+結果落地一條龍，
> 2026-07-31 完整生產迴圈 L3）+ 存圖控制（`share_flags.save_source_image` 原圖 ring / TuningRecipe /
> `overlay_on_defect_only`）承接。兩模式皆開 8200（心跳/LOAD_RECIPE/DefectSort 查詢可通；影像注入命令誠實 ERR）。

**Step 4 → Step 1 閉環**：Step 4 存的原圖（`SaveSourceImage` .bin）與結果可經 Step 1 / `REVIEW_LOCAL_IMAGE`
（IP 讀自己磁碟，network-clean）重跑調 Recipe，保證 offline = inline（同一 `process_image` 入隊，bit-exact 已驗）。

---

## 4. 遷移決策

| Reference 來源 | 目標 | 方式 |
|---------------|------|------|
| `Demo/src/cuda_kernels_fast.cu` | `ip/src/gpu/cuda_kernels.cu` | ✅ Demo kernel 區不改（⚠️ SUB 移植後檔內**另新增** 5 個非 Demo kernel：Sub8WayStarVoting/DivVoting8WayStar/Histogram256/RemapStretch/Smooth3x3Gau8）|
| `Demo/src/tensor_core_classifier.cu` | `ip/src/ai/ai_kernels.cu` | ✅ 直接複製不改 |
| `Demo/src/batch_detector.cpp` | `ip/src/gpu/gpu_pipeline.cpp` | 🔧 換 I/O 外殼 |
| `Demo/config.ini` | `ip/config/default_zone.ini` | ✅ 參數對應 ZoneConfig（非「ZoneSetting」）|
| `cfaoi_phase1/shared/FrameHeader.h` | `shared/FrameHeader.h` | ✅ 直接複製 |
| `cfaoi_phase1/src/t31_*` | `grab/src/cam_*.cpp` | 🔧 升級多相機 |
| `PrjCfAoi/PrjCfAoi/Class/MainProc.cs` | `control/src/Controllers/UpstreamServer.cs` | 🔧 移除 MIL |
| MIL / FrameGrabber / CamProc | — | ❌ 完全移除 |

---

## 5. 通訊協議

### 上位機 → Control（文字命令）
> ⚠️ **考古確認（取代舊敘述）**：舊版 `Reference/PrjCfAoi/PrjCfAoi`（`Common.cs` / `MainProc.cs` /
> `Configuration.cs`）實際使用 **port 8787**、命令前綴 **`CF_`**、`|` 分隔、`\r\n` 結尾，回應走
> 9 參數 `ReturnResponse`（`OK|p1|…|p9` / `ERR`）。命令常數（實作於 `UpstreamServer.cs`）：
> `CF_READY` / `CF_LOAD_RECIPE` / `CF_GRAB_START` / `CF_STOP` / `CF_CHECK_ALIGN` / `CF_SET_ALIGN` / `CF_GET_RESULT`。
> legacy `CF_GET_RESULT` 期望回各 IP 的 **ResultInfo.xml 路徑 + 缺陷數**（逗號分隔），**不是** JSON；
> ⚠️ 新版實回「**panel 資料夾名**+缺陷數」（`UpstreamWiring.cs` 組 `folder_name`，非完整 .xml 路徑）——
> 是否滿足真上位機屬 L4 對表項。
> 具體格式：`CF_LOAD_RECIPE|{recipe}|{panelId}|{yyyy-MM-dd-HH-mm-ss}|||||||{detectMode 0/1}`（panel 範例 "gg4mida"）、
> `CF_GRAB_START|{timeoutMs}`（範例 40000）、`CF_SET_ALIGN|{result}|{shiftX}|{shiftY}`；
> 回應一律 9 參數 `OK|p1|…|p8|{p9=errMsg}` 或 `ERR|…`。Control 監聽 port 由 appsettings `UpstreamServer.ListenPort`（**= 8787**）。
> ⚠️ **detectMode 欄位差一格（2026-08-02 複查發現，待真上位機對表定案）**：上行範例（7 根管線）令 detectMode
> 落在 token 10，但 `UpstreamServer.cs` 讀 `P(9)`（= token 9）；legacy 9 參數制推算應為 **6 根管線**。全 repo
> （docs 範例 / upstream_simulator.py / SelfTest）**一致地錯一格**、且 `_detectMode` 目前未被使用故測試假性通過。
>
> ✅ **已接線（2026-06-19）+ L2(selftest)/L3(端到端)**：`UpstreamServer.cs` 照考古以 CF_/`|`/9 參數寫好解析；
> `AppServices.Build()` 建 `UpstreamServer(8787)`（Optional 失敗不阻塞），`MainWindowViewModel` ctor 呼叫
> `UpstreamWiring.Bind(svc.Upstream, svc)` + `Start()`。回呼**重用既有 IP 流程**（`Controllers/UpstreamWiring.cs`）：
> `OnLoadRecipe`→`IpClient.LoadRecipeAsync`、`OnGetResult`→`ListDefectFoldersAsync`(組「路徑,逗號+缺陷數,逗號」非 JSON)、
> `OnConnectedChanged`→`SetUpstreamConnected`(上位機燈轉綠)。**決策 A（2026-07-21 後範圍縮小）**：現只剩**對位
> （CHECK_ALIGN/SET_ALIGN）不綁 → 回誠實失敗 ERR**（不回假 `OK|0|0`，避免上位機誤判已對位；接線待 #1/Step4）；
> **2026-12-06 更新**：對位兩命令已接上（CHECK 回 `OK|Cs_AlignSet|0|0`、SET 驗參數回 OK）；缺配方 / 缺對位樣板 → ERR；命令重入 → ERR busy；
> CF_GET_RESULT 改每台一筆（P1 = CCDnn、P2 = 缺陷加總）。見 docs/review/legacy_parity_2026-12-06/。
> **取像已接真 Grab**——`CF_LOAD_RECIPE`→IP LOAD_RECIPE + Grab 預熱(GRAB_ARM)、`CF_GRAB_START`→GRAB_START
> （timeout+`Grab.FramesPerPanel`）、`CF_STOP`→GRAB_STOP（2026-07-21 觸發鏈，L2 selftest + 7/31 生產迴圈 L3）。
> 驗證：`--selftest upstream` = **L2**；`scripts/upstream_simulator.py` ↔ 真 Control ↔ 真 IP 端到端 = **L3 ✓**
> （2026-07-31 總演練含 2 真相機經 5945 → rdma-process）。
> ⚠️ **真上位機協議認帳（欄位/序列/μm 是否如實機預期）= L4 做不了；μm 契約(#5)= IP 片面提議 = L4**（不混、不過度宣稱）。
> **IP 程式不直接實作 8787**，只對 Control 走 8200 JSON。#26 BypassAlignment 未做。

### Control ↔ Grab/IP（JSON，8100/8200）
格式：newline-delimited JSON `{"cmd":..,"seq":..,"params":{..}}\n` ⇄ `{"seq":..,"status":"OK"|"ERR",...}\n`。
```json
{"cmd":"LOAD_RECIPE","seq":1,"params":{"recipe":"DEFAULT","panel_id":"T001",
   "recipe_xml":"<Recipe>…</Recipe>","recipe_saving":{"max_save_defect_count":-1,"…":"共 10 鍵"},
   "share_flags":{"tuning_recipe":false,"save_source_image":false},"golden_png_base64":"…(選填)"}}
{"cmd":"CHECK_HEALTH","seq":2,"params":{}}
{"cmd":"GRAB_ARM","seq":3,"params":{}}
```
> ⚠️ **無 `SET_MODE` 命令**（舊敘述作廢，全 repo 不存在）：IP 模式由 CLI `--mode` 決定。
> 現行命令集——**8100（Grab）11 個**：CHECK_HEALTH / LOAD_RECIPE / GRAB_ARM / GRAB_START / GRAB_STOP /
> SET_CAM_PARAMS / GET_CAM_PARAMS / LIST_CAMERAS / GET_CAM_NODES / SET_CAM_MAP / TUNE_MEAN。
> **8200（IP）15 個**：LOAD_RECIPE / GET_STATUS / CHECK_HEALTH / SEND_IMAGE_STREAM_BEGIN /
> SEND_IMAGE_FOR_REVIEW / DefectSort 五命令（見下）/ SET_ALIGN / CHECK_ALIGN / LIST_DIR /
> GET_IMAGE_PREVIEW / REVIEW_LOCAL_IMAGE。完整參數表見 `docs/{grab,ip}_程式完整說明.md`。

#### IP output 資料夾結構（考古對齊 legacy，result_saver 產生）
> 來源：`Reference/PrjCfAoi/PrjCfAoi/Class/MainProc.cs`(L412) + `CamProc.cs`(L915) + `PrjAoiSettingEditor/frmSortDefect.cs`。
```
<--output>/<yyyyMMdd>/<panelId>_<recipeName>/      ← ① 日期夾（無分隔線）② 一塊 panel/批一夾
   Defect_<IpName>_Slice<ff>_Roi<rr>_Run<nn>_X<xxxx>_Y<yyyyyy>_Dr<Bright|Dark>.png   缺陷小圖（全域座標）
   <panelId>_<recipeName>_ResultInfo.json / .xml   結果（DefectCnt 來源）
   <panelId>_<recipeName>_result.png               overlay（PNG 低壓縮）
<--output>/_diag/<yyyyMMdd>.jsonl + incident_<ts>.json   ← 行車紀錄（flight recorder，出事才落地；見下）
```
- 簡化為 **3 層**（省略 legacy 第 4 層 `<IpName>/`，新架構每台 IP 自有 output；IpName 進檔名）。
- **缺陷檔名的 `IpName` 段 = `panelId` 第一個 `_` 前 token**（`IP02_Origin000001`→`IP02`；rdma-process 的
  panel 名 = `CCD%02u_%06llu` → 夾/檔名為 `CCD00_*`）；`--ip-name`（預設 IP01）**僅 panelId 為空時的 fallback**。
- 另有 IOI 興趣區小圖 `Ioi_<IpName>_<idx>_X<>_Y<>.png`（#23；⚠️ 不在清舊/SORT 複製範圍，跨次殘留為已知項）。
- 日期格式 **`yyyyMMdd`**（與 legacy 一致；遠端命令的 `date` 參數同此格式，**非** `yyyy-MM-dd`）。
- **AI 分類預設停用**（訓練資料不足）：模型仍載入（保留架構），但不推論、不過濾，缺陷 `AiType="待人工複核"`；
  log 顯示「N 缺陷(待人工複核)」。`--use-ai` 重新啟用。
- **存圖效能**：overlay 用 PNG（非 BMP）、缺陷小圖多緒平行寫；調參可用 `--no-save-images`/`--no-overlay`/
  `--max-patches N` 加速；**rdma-process 預設只在有缺陷時存 overlay**（`--overlay-always` 還原）。
- **收圖遺失標記（2026-07-30）**：CRC/magic/尺寸驗證失敗的幀丟棄後記入 `ResultInfo.json` 的 **`frame_loss`**
  欄位（`panel_incomplete/lost_frames/lost_slices/unattributed`；無遺失時整欄省略、**XML 刻意不動**保
  CF_GET_RESULT 鏈）。**「DefectCnt=0 不等於乾淨」**——⚠️ Control/上位機**尚未消費此欄位**（2026-08-02 複查
  G1：`IsPass => DefectCnt==0` 仍會把不完整片當 PASS，待接）。
- **行車紀錄（flight recorder，純觀測診斷）**：IP `diag/flight_recorder` 平時零磁碟 I/O（最近 64 張現場進記憶體
  環形緩衝），**出事＋低頻結構化留痕**落地 `_diag/<yyyyMMdd>.jsonl`（每事件一行 compact 索引）+
  `incident_<ts>.json`（完整現場 pretty-print）。incident kind 全清單（cuda_fatal/frame_validation/recipe_load/
  bad_json/uncaught_exception/queue_*/source_ring_full/rdma_validate/defect_flood/align_fail/transport_anomaly/
  frame_loss…）與 v2 能力（record_recipe/tick_stats/節流）見 **ip/CLAUDE.md 不變式 16**。
  **不擾動運算**（計時區外、bench 模式 no-op、不破 bit-exact 決定性）。

#### 缺陷遠端歸檔（DefectSort）— 缺陷影像存在運算端 IP/Linux/Spark，不在 Control 本地
Control 下命令、IP 就地處理、結果回傳（跨機免共用檔案系統；Control 端不假設能看到 IP 的硬碟）：
```json
// 列出 <output>/<yyyyMMdd>/ 下的 panel 夾。date="" = 掃所有日期夾彙整。每筆對應一塊 panel。
{"cmd":"LIST_DEFECT_FOLDERS","seq":4,"params":{"date":"20260614"}}
  → {"status":"OK","folders":[{"folder_name":"IP01_panelA_DEFAULT","panel_id":"IP01_panelA_DEFAULT",
                               "date":"20260614","defect_count":3}, ...]}
// IP 就地把選中 panel 夾的 Defect* 檔複製到 output/{output_subdir}，檔名加前綴 {folder}_。
//（by_id_folder=true → 依資料夾名前兩段 '_' token 建子夾，對應 legacy "By ID Folder"）。
{"cmd":"SORT_DEFECTS","seq":5,"params":{"date":"20260614","output_subdir":"sorted","by_id_folder":true,
                                        "selected_folders":["IP01_panelA_DEFAULT","IP01_panelB_DEFAULT"]}}
  → {"status":"OK","total":8,"output_dir":"/.../output/sorted",
     "results":[{"folder":"IP01_panelA_DEFAULT","copied":3},{"folder":"IP01_panelB_DEFAULT","copied":5}]}
```
> date="" 時 SORT 跨日期夾搜尋第一個同名 panel 夾。Step1View 的 OK/NG 即時手動分（少量即時缺陷在 Control 端操作）是另一用途，不走此遠端命令。

##### 小圖人工分類（DefectSort 第二層：看小圖標 TrueDefect/Particle，未來 AI 訓練標註）
雙擊資料夾進入；缺陷小圖在運算端，透過 network-clean 傳 PNG bytes 給 Control 顯示：
```json
// 1) 列出一塊 panel 夾所有缺陷小圖 metadata（patch_id=檔名；座標/型別解析自檔名、Size 讀 ResultInfo.json、
//    current_class 讀 classification.json）。
{"cmd":"LIST_DEFECT_PATCHES","seq":6,"params":{"date":"20260614","folder_name":"IP02_panelA_DEFAULT"}}
  → {"status":"OK","patches":[{"patch_id":"Defect_IP02_..._.png","run_index":0,"roi_index":0,
       "GC_X":10,"GC_Y":20,"Size":5,"Type":"Bright","current_class":"未分類"}, ...]}
// 2) 批次取小圖 PNG bytes（base64），一次 ~50 張避免逐張往返。
{"cmd":"GET_DEFECT_PATCHES_BATCH","seq":7,"params":{"date":"20260614","folder_name":"...","patch_ids":["...","..."]}}
  → {"status":"OK","patches":[{"patch_id":"...","png_base64":"iVBORw0K..."}, ...]}
// 3) 人工分類存回：IP 依分類複製到 {folder}/TrueDefect|Particle/ + 寫 classification.json（供 re-training 重用）。
{"cmd":"SAVE_DEFECT_CLASSIFICATION","seq":8,"params":{"date":"20260614","folder_name":"...",
       "classifications":[{"patch_id":"...","class":"TrueDefect"},{"patch_id":"...","class":"Particle"}]}}
  → {"status":"OK","TrueDefect":2,"Particle":1,"total":3,"output_dir":"/.../IP02_panelA_DEFAULT"}
```
> AI 暫停用 → 純人工分類；分類結果（classification.json + 子夾）即未來 AI 重訓的標註資料。
> Control 端 UI：縮圖牆 + 鍵盤 T/P 快速標 + ←→ 切換 + 點圖放大 + 頂部統計，小圖用 Avalonia Bitmap(PNG) 顯示。
> **分類即時持久化**：每標一張即送 SAVE（不必按 Sort）→ 中途離開回來、預設 filter「只顯示未分類」續標未標的；
> filter 另可切「顯示全部 / 只 TrueDefect / 只 Particle」複查。**存圖避免累積**：result_saver 每次存 patch 前
> 先清本層舊 `Defect_*`（換 IpName/換參數的舊檔），確保 DefectSort 張數 = 當次缺陷數（非倍數）。
> **調參加速**：SEND_IMAGE_FOR_REVIEW `debug=true` 才存全部 patch；預設只存結果+overlay。
> IP log `[T.T]`：GPU運算 / crop / patch存圖 / overlay存圖 / 收圖傳輸 各階段 ms。

### 配方（RecipeInfo.xml）與結果（ResultInfo.xml）格式 — 考古確認（取代舊「ZoneSetting/ThB/ThD」敘述）
> 來源已逐檔驗證：`Reference/PrjCfAoi/ClibCf/Recipe.cs`、`JudgeResult.cs`、`CudaCore/CUDA_Func.h`。

- **配方 `RecipeInfo.xml` = 序列化 `Recipe`，每台 IP 一份**：
  `Recipe → M_AlignRoi + DetectRoiList(List<DetectRoi>) + DetectIoiList`。
  `DetectRoi`（~32 欄位）關鍵：ROI `StartX/StartY/EndX/EndY`；閾值 **`BrightThreshold`/`DarkThreshold`**
  （**不是** `ThB`/`ThD`）；幾何 `PitchX/PitchY/SearchX/SearchY`；演算法域 **`M_AlgorithmWayCompare`**（權威，見下）。
  - 裝置端 `CUDAZone` 結構內部欄位才叫 `float ThB/ThD`，由 `ThB=(float)BrightThreshold` 直接賦值。
- **三域守門（2026-06-23 SUB 管線移植後，取代舊「DIV-only」）**：權威欄位是 **`<M_AlgorithmWayCompare>`**
  （legacy `CamProc.cs:501-543` 以 enum 為準覆蓋字串；`<AlgorithmCompare>` 是 **stale 欄位**——舊守門只比
  `AlgorithmCompare="DIV"` 曾被「掛 DIV 字串、實為 SUB」的 recipe 騙過 → 靜默假 PASS，血淚教訓）。
  `zone_config_adapter.cpp:120-216` 判定：
  - 含 `Sub` → **`algo_mode=1` SUB**（灰階差 8-Way-Star 投票；BTH/DTH 為灰階差如 +17/−16；
    另讀 `PitchTime`/`ChooseAmount`；前處理 `M_ImagePreproc(Ip_Remap)` → 5×5×`SmoothTimes` → 3×3×`SmoothTimes2`）
  - 含 `div` 且帶投票結構（`star`/`way`，如 `Awc_8_Way_Star_Div`）→ **`algo_mode=2` DIV-voting 融合**
    （比值域 BTH>1>DTH>0；`MeanLowThreshold`=暗區棄權；多尺度 `EnableMultiscale`、LSC `Lsc*` 欄位）
    ⚠️ **路由語意待裁示（2026-08-02 複查）**：legacy enum 值全為 `Awc_*_Way_*_Div`（**皆含 "Way"、無
    `Awc_8_Way_Star_Div`**）→ 任何帶 awc 的 legacy DIV recipe 都命中此分支進 mode2（非已驗 mode0），
    且 mode2 連帶吃 `EnableMultiscale` ini 預設 1。純 mode0 幾乎只剩「無 awc + `AlgorithmCompare="DIV"`」可達。
  - 含 `div` 或 `AlgorithmCompare="DIV"` → **`algo_mode=0` DIV**（比例式；**防呆：標 DIV 但 `DarkThreshold<0`
    = SUB 域值誤標 → 拒載**）
  - 兩域都判不出 → **拒載報錯**（不靜默預設）。CLI `--algo-mode 0/1/2` 可覆寫。
  `BlobMinSize/BlobMaxSize/BlobAllMergeDistance`（Step E 過濾，所有模式適用，缺省 0=關）也已由 recipe 讀入。
- **幾何欄位對應**（`DetectRoi`→ZoneConfig，見 ip/CLAUDE.md §5）：`PitchX→pitch_x`、`PitchY→pitch_y`、
  `SearchX→search_range_x`、`SearchY→search_range_y`，**`fast_search_range = clamp(SearchY,0,2)`**（DIV kernel 實吃的垂直局部搜尋）；
  ROI `StartX/StartY/EndX/EndY`（-1=全幅，每個 DetectRoi 一個 zone）。
  **座標系（2026-10-05，I8）**：任一 zone 的 EndY > 單張高 → 整份配方視為 **panel 座標**（Y = sliceIndex × 張高 + 列），
  IP 逐張平移、不相交 zone 略過（IOI 同）；否則為單張座標（舊行為不變）。offline-file 由檔名 `Origin(\d+)` 取 sliceIndex。
- **結果雙寫**（IP `result_saver.cpp`，兩者欄位一致）：
  `{panelId}_{recipeName}_ResultInfo.json`（Control 反序列化用）+ `{panelId}_{recipeName}_ResultInfo.xml`
  （= 序列化 `JudgeResult`，給上位機 `CF_GET_RESULT` 鏈相容）。
  `JudgeResult → RoiInfoList → RoiInfo → DefectInfoList → DefectInfo`（OK/NG 判定：`DefectCnt==0` 即 PASS）。
- **缺陷欄位一律用 legacy 名稱**（IP 輸出 JSON 與 XML 皆然）：
  `GC_X/GC_Y`、`Size`、`Width/Height`、`X_Min/X_Max/Y_Min/Y_Max`、`Type`(PointBright/PointDark)、
  `GL_Mean`、`GlobalPosX/GlobalPosY`、`Filter`(GPU 端已過濾 → `NoFilter`)。GPU 無的欄位（`CV_*`、`*_Sigma`）填 0。
- **多 ROI**：Demo kernel 一次只吃單一參數組（無 zone 邊界），故 IP 對 `DetectRoiList` 每個
  `DetectRoi` 各裁切子影像跑一次，再合併（一個 zone = 一個 `RoiInfo`）。

### shared/FrameHeader.h（256 bytes）— = Phase-1 實機驗證版（magic 0xA01CF00D）
> 2026-06-11 於 damac↔spark-c16f 用 t21/t40 RDMA→GPU 全幀 CRC 驗證通過；`shared/FrameHeader.h` 已對齊此版。
> ⚠️ 舊 repo 版（magic 0xCFA0A001 + panel_id_hash/system_id/flags）**作廢**（從未經 RDMA）。
```cpp
#pragma pack(push,1)
struct FrameHeader {        // 固定欄位 64 + reserved 192 = 256
    uint32_t magic;         // FRAME_MAGIC = 0xA01CF00D
    uint16_t version;       // = 2
    uint16_t headerBytes;   // = 256
    uint64_t frameSeq;      // 也塞進 RDMA imm
    uint32_t panelId;       // 面板編號（IP make_frame_header 暫填 panel 字串 FNV hash）
    uint16_t camId; uint16_t sliceIndex; uint16_t totalSlice; uint16_t scanStep;
    uint32_t width;         // 8192
    uint32_t height;        // 5000
    uint16_t bitDepth;      // 8
    uint16_t pixelFormat;   // 0=Mono8
    uint64_t ptpTimestampNs;
    int32_t  machineCoordX; int32_t machineCoordY;   // 缺陷全域座標用
    uint32_t payloadBytes;
    uint32_t crc32;         // payload CRC32（IEEE 0xEDB88320）
    uint8_t  reserved[256 - 64];
};
#pragma pack(pop)
static_assert(sizeof(FrameHeader)==256,"");
// 相容層（附加，非 wire）：make_frame_header() / frame_panel_hash()；phase1 無 system_id/flags，日後用 reserved 擴充
```

---

## 6. 平台

| 平台 | GPU | sm | CUDA | 記憶體策略 |
|------|-----|----|----|----------|
| Linux RTX2080 Super（開發）| RTX 2080S | 75 | 12.x | cudaMalloc + async |
| DGX Spark（生產，NVLink-C2C SoC）| GB10 | 121 | 13.0 | **`cudaHostAlloc(Portable\|Mapped)` + `cudaHostGetDevicePointer`**（⚠️ 不可用 nvidia_peermem，見不變式 11）|

---

## 7. 不變式

1. `cuda_kernels.cu` / `ai_kernels.cu` 禁止修改任何**既有** `__global__` kernel 邏輯（host wrapper 編排可改，
   見 ip/CLAUDE.md 不變式 7；SUB 移植新增的 5 個 kernel 屬新碼，修改依一般規則＋自帶驗證）
2. `shared/FrameHeader.h` 兩端版本一致，`sizeof==256`
3. FrameHeader = Phase-1 實機驗證版，magic `0xA01CF00D`（舊 `0xCFA0A001` 版作廢，從未經 RDMA）；`shared/FrameHeader.h` 已對齊
4. 上位機命令名稱固定為 **`CF_` 前綴**（`CF_LOAD_RECIPE`/`CF_GRAB_START`/`CF_GET_RESULT` 等，port 8787，9 參數）不可改；
   舊文件的 `LoadRecipe/GrabStart/GetResult|RECIPE|PANEL` 假設已作廢
5. RecipeInfo.xml 格式與舊系統相容（= legacy `Recipe`；閾值 `BrightThreshold`/`DarkThreshold`，非 ThB/ThD）；
   演算法域走**三域守門**（`M_AlgorithmWayCompare` 權威：SUB/DIV-voting/DIV，見 §5；無法判定或域值錯配一律
   **拒載報錯，不靜默預設**——「掛 DIV 字串實為 SUB 靜默假 PASS」教訓不可回退）
6. pylon/eBUS 路徑嚴格分離
7. 影像載入用 cv::IMREAD_UNCHANGED，禁止任何後處理
8. **network-clean**：Control↔IP 跨機（Mac↔Linux）不共用檔案系統 → 配方傳 **XML 內容**（非路徑）、
   結果 JSON 與缺陷小圖 PNG bytes 皆 **over TCP** 回傳；IP 不依賴對方硬碟，反之亦然
9. **output 同 panel 重測前先清空該 panel 夾的舊 `Defect_*`**（IP `result_saver` 已無條件清），
   避免 DefectSort 讀到換 IpName/換參數的歷史殘留疊加成倍數
10. 同一影像跑兩次結果 bit-exact（見 ip/CLAUDE.md 不變式 7/8）
11. **GB10（DGX Spark）RDMA 收圖不可用 `nvidia_peermem`，改 `cudaHostAlloc(Portable|Mapped)`**
    （2026-06-11 實機驗證，見 `docs/verification/verification_report_20260611.md`）：GB10 NVLink-C2C SoC
    的 GPU Bus ID 非標準 PCIe 空間 → `nvidia_peermem` 載入 EINVAL。正式 IP RDMA 接收用 pinned host memory
    （`cudaHostAlloc` Portable|Mapped）註冊 MR，GPU 經 `cudaHostGetDevicePointer` 透過 NVLink-C2C(~900GB/s)
    讀寫；`t40_e2e_server` 已採此法。詳見 grab/CLAUDE.md 不變式 6。
12. **跨架構一致性（x86 sm_75 ↔ ARM GB10 sm_121）**（2026-06-15 GB10 實機驗證，見
    `docs/verification/verification_report_arm_20260615.md`）：x86(off-line 調參)與 ARM(on-line 生產)跑**同一份 `ip/`**，
    **整數/幾何欄位完全一致**；唯**浮點閾值邊界像素可能 ULP 翻面**（單像素級、方向偏保守＝寧抓勿漏），
    缺陷預設 `待人工複核` 進 DefectSort 人工確認 → 可接受。**結論：off-line(x86)調的參數對 on-line(ARM)有效。**
    一致性/決定性只用未觸頂負載比對（觸頂 cap=10000 截斷為 race-dependent，非 bit-exact，僅供 perf）。

---

## 8. 工作流程紀律（完成的定義）

### 完成 = 驗證過（L1 → L3）

| 狀態 | 定義 |
|------|------|
| **L1** | 程式碼實作完成，尚未驗證。功能接線可能正確，但未在實機或合成測試中確認。STATUS.md 標 L1 的項目**不得合入 production 路徑**。|
| **L3** | 在目標平台（RTX 2080S 或 DGX Spark GB10）上跑過針對性驗證，貼出數據，結果符合規格。|

**規則：沒有驗證就不算完成。** 每次說「做完了」之前必須貼數據。

### 驗證最低要求

1. **Stage 1（合成影像）**：合成數據驗算法正確性，不依賴相機或真實面板。
2. **Stage 2（端對端）**：offline-tcp 或 rdma-validate 模式下跑 TCP 測試，貼數據（缺陷數、幀數、CRC、ShiftX/Y 誤差等）。
3. **Stage 3（失敗路徑）**：確認錯誤輸入 → 正確的 ERR 回傳，不 crash、不 silent fail。

每階段貼數據再繼續下一階段。「缺陷數 n0 vs n_aligned」、「幀數/CRC」、「ShiftX/Y 誤差」等關鍵數據必須顯示在 STATUS.md 或 commit message 裡。

---

## 9. 各模組 CLAUDE.md 索引

### 新 session onboarding 順序（依任務分層讀，勿一次全塞）

**① 每次必讀（最低開機門檻）：**
1. **`docs/CLAUDE.md`（本總綱）** — 架構全貌、5 步驟、協議契約、§7 跨模組不變式
2. **目標模組 `CLAUDE.md`**（見下表）— 該模組不變式、遷移表、禁改項
3. **`docs/STATUS.md`** — L0–L4 誠實分級，看清每個功能的**真實完成度**（避免把「寫好」當「驗證過」）

**② 依任務加讀（不需全讀，按需取用）：**

| 任務 | 加讀 |
|------|------|
| 改某模組程式 | `docs/<模組>_程式完整說明.md`（逐檔/函式級地圖，省去亂 grep）|
| 碰 legacy 相容行為（協議 / 配方格式 / 缺陷欄位）| `Reference/` 對應檔考古（唯讀） |
| 質疑或更新某個 L3/L4 結論 | `docs/verification/*.md` 實機數據報告 |
| 實際編輯 code | 對應的 `ip/grab/control/tools/src` 真實源碼 |
| 6 相機到貨架設 / 到貨日檢查單 | `docs/6cam_setup_runbook.md`（實機踩坑固化）|
| **架設下 Grab（複製上 Grab）** | `docs/lower_grab_setup.md`（安裝檔 / 本地檔 / bootstrap 要改的 MAC 與 IP）+ `docs/verification/machine_state_upper_grab_20261113.txt`（上 Grab 快照）|
| SUB/融合管線背景與驗收 | `docs/SUB_pipeline_port_plan.md` + `docs/SUB_pipeline_verification_20260623.html` |
| 架構層審計 / 產能決策 | `docs/architecture_audit_20260712.md` + `docs/verification/capacity_2spark_checklist.md` |
| **想知道「現在做到哪、下一步做什麼」** | **`docs/DASHBOARD.md`**（`scripts/gen_dashboard.py` 生成的一頁表：未修缺陷數／P0 清單／最近變動／規模。**不要手改，重跑腳本**）|
| 新人教學 / 互動教材 | `docs/html/cf-aoi-training.html`（`build_manual.py` 重建；**2026-08-02 起只內嵌索引不內嵌源碼**，看碼一律開 VS Code → 不會再顯示過時的程式碼）|

> **判準**：理解現況 / 回答問題 → 讀①即可；實際改 code → 加讀對應源碼；碰 legacy 相容 → 加讀 `Reference/`。
> 不必要求「全讀」——給定任務後按上述優先序取最小必要集合即可。

### 模組 CLAUDE.md 索引

| 模組 | 路徑 | 各自涵蓋（不重複總綱）|
|------|------|----------------------|
| IP（CUDA/GPU）| `ip/CLAUDE.md` | Reference 遷移表、CUDA kernel 不變式（禁改 kernel 本體）、ZoneConfig 參數對應、各平台支援模式、24 條 IP 不變式（含決定性/爆量陷阱/對位 pipeline/RDMA 背壓）|
| Grab（相機）| `grab/CLAUDE.md` | Reference 遷移表、pylon/eBUS SDK 嚴格分離、cam_manager、rdma_sender N-slot ring、8 條 Grab 不變式（含 GB10 cudaHostAlloc / RoCE MTU / 背壓握手）|
| Control（UI）| `control/CLAUDE.md` | C# Avalonia 架構、MVVM 模式、Zone 參數編輯表單（手寫 32 欄資料驅動）、連線設定、13 條 Control 不變式（含 CF_ 協議實作狀態 / AI 停用 / DefectSort）|
| tools（小工具）| `tools/README.md` | golden_maker 用途/用法（GUI 框選 Mark + CLI headless `--mark-rect`，輸出 AlignRoi XML）；未來其他小工具也記在這裡 |

**本文件（docs/CLAUDE.md）涵蓋（跨模組共識）：** 系統架構全貌、5 步驟驗證流程、跨模組通訊協議（CF_/JSON/RDMA）、RecipeInfo.xml/ResultInfo.xml 格式契約、FrameHeader wire format（§5）、平台說明（§6）、12 條跨模組不變式（§7）、完成定義（§8）、各模組索引（§9）、多機開發工作流程（§10）。

---

## 10. 多機開發工作流程（Mac × Spark × damac × RTX2080）— 同步紀律

> 開發者用 **MacBook Air 主要編輯**，SSH 到三台 Linux remote（公司 Spark/damac、家中 RTX2080）。四機都 clone 同一個 GitHub repo
> （`git@github.com:AddisLu/cf-aoi.git`）。**GitHub = 唯一真相（hub-and-spoke）。**

### 四台機器

| 機器 | 角色 | SSH host（Tailscale）| repo 路徑 |
|------|------|----------------------|-----------|
| **MacBook Air** | 唯一作者（edit/commit/push）| —（本機）| `/Users/yourulyu/coding/cf-aoi` |
| **Spark 上排**（spark-02，DGX Spark GB10）| 上排 37 CCD IP 生產 / Loop | `spark-3961.tailffdb68.ts.net`；Grab 直連 `192.168.3.1` | 待部署（2026-10-13）|
| **Spark 下排**（spark-03，DGX Spark GB10）| 下排 18 CCD IP 生產 / Loop 第二台 | `spark-010f.tailffdb68.ts.net` | 待部署 |
| ~~spark-c16f~~ | 2026-10-13 起移往公司內網（不再是機台）；舊驗證/模型來源 | `spark-c16f.tailffdb68.ts.net` | `/home/auo001/Addis/cf-aoi` |
| **damac**（截取中心 Ryzen+ConnectX-5）| Grab 取像 / 相機 | `damac.tailffdb68.ts.net` | `/home/damac/Addis/cf-aoi` |
| **RTX2080**（家中開發機 · RTX 2080 SUPER · x86）| IP off-line 演算法驗證（無相機/RDMA/陣列）| `addis-b850m-ds3h.tailffdb68.ts.net`（user `addis`）| `/home/addis/cf-aoi` |

> 三台 remote 經 Tailscale 可 SSH（BatchMode 金鑰登入可用）。damac 另有不相關的 `~/下載/Grab`（別的 repo），勿混。
> **RTX2080（2026-06-21 入列）**：已設 GitHub SSH 金鑰、remote 為 SSH，可直接 `git pull --ff-only`；環境 nvcc 12.6 + OpenCV 4.6 + cmake，`ip/build/` 有 cfaoi_ip + align_verify + rules_verify。**但尚未裝護欄**（pull.ff only / cfsync），同步請手動快轉或日後補裝。

### 角色分工（鐵則）
- **Mac**：改 → `git commit` → `git push`（小步頻繁）。
- **Spark / damac**：編譯/執行前先 `git sync`；若在 remote 改了 code → **立刻 commit+push**，否則視為拋棄。
- **絕不 `scp`/`cp` 原始碼在機器間搬 —— 一律走 git**（過去的 `grab/` 根目錄散檔就是手動複製造成）。

### 已裝的護欄（三機皆有，2026-06-18）
- `git config --global pull.ff only`：`git pull` 只允許快轉；落後+本地有改 → 直接拒絕（防默默分岔）。
- `git sync` 別名（= `~/bin/cfsync`）：安全同步。三道防線——① 工作區髒 → 拒絕；② 本機領先未 push → 拒絕並提醒 push；③ 落後 → `git pull --ff-only` 快轉。
- 修護欄/重裝：`bash /tmp/setup_guardrails.sh`（或重建 `~/bin/cfsync` + 上述 config）。

### 機器/相機相關設定檔
- **`grab/cam_config.json`（曝光/增益）= 每機本地檔，不版控**（在 `.gitignore`）。版控的是模板 `grab/cam_config.example.json`。
- 新機或檔案遺失：`cp grab/cam_config.example.json grab/cam_config.json` 後依該機相機調整；此後 `git sync` 不會覆蓋它。

### 出問題時（落後/drift/散檔）的安全救法
1. **先別** `reset --hard` / 「捨棄變更」/ 強制 pull —— 可能弄丟 remote 上的真實工作。
2. 把現場整包存進備份分支：`git switch -c <host>-backup-<date> && git add -A && git commit -m "同步前快照"`。
3. 回 main 快轉：`git switch main && git pull --ff-only`。
4. 比對 `git diff main..<備份分支> -- <相關路徑>` 確認 remote 有無獨特工作；確認無誤再刪備份分支。
