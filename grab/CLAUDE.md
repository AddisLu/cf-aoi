# Grab 程式 — CLAUDE.md

> 先讀 `../CLAUDE.md` 了解遷移策略，再讀本文件。
> **核心原則：從 `Reference/cfaoi_phase1/` 的已驗證測試工具升級為生產等級。**

---

## 1. 從 Reference 遷移的檔案對照表

| Reference 來源 | grab/src/ 目標 | 處理方式 |
|---------------|--------------|---------|
| `cfaoi_phase1/shared/FrameHeader.h` | `../shared/FrameHeader.h` | ✅ 直接複製（唯一真相）|
| `cfaoi_phase1/src/t31_pylon_grab/` | `cam_pylon.cpp` | 🔧 升級：多相機陣列、MAC 綁定、cam_count 控制 |
| `cfaoi_phase1/src/t31_ebus_grab/` | `cam_ebus.cpp` | 🔧 升級：多 iPORT 管理 |
| `cfaoi_phase1/src/t30_pylon_probe/` | `cam_pylon.cpp` init 部分 | 🔧 整合 |
| `cfaoi_phase1/src/t30_ebus_probe/` | `cam_ebus.cpp` init 部分 | 🔧 整合 |
| `cfaoi_phase1/src/t40_e2e_client_pylon/` | `rdma_sender.cpp` | 🔧 升級：async、多幀、生產等級 |
| `cfaoi_phase1/src/t01_pylon_mac_setup/` | `mac_ip_binder.cpp` | 🔧 整合 |
| — | `cam_manager.cpp` | 🆕 全新（統一管理 pylon/eBUS）|
| — | `control_client.cpp` | 🆕 全新（TCP client to Control）|
| — | `frame_assembler.cpp` | 🔧 從 t40_e2e_client 抽出 |

> ⚠️ **實作現況（2026-08-02 更新，取代 2026-06-17 考古註記）**：本表為**原始遷移規劃**，與現況已分岔。
> grab/src 現有（14 檔 ~2748 行）：`main.cpp`、**`cam_manager.{h,cpp}`（✅ 已建，2026-07-18 起：多相機陣列 +
> Gap #21 cam_map MAC 綁定，2 台實機 L3）**、`cam_pylon.{h,cpp}`、`rdma_sender.{h,cpp}`、
> `control_server.{h,cpp}`（非 client）、`rdma_common.h`、`rdma_nslot_test.cpp`，
> 另有工具三檔 `image_replay_sender.cpp`／`probe_cam_nodes.cpp`／`cam_mean_gray_test.cpp`。
> **規劃未建**：`cam_ebus`（eBUS 整路徑，L0）；`frame_assembler`（組幀邏輯已內聯於 main.cpp `frame_cb` +
> rdma_sender，不另建檔）；`control_client`（實作方向相反：Grab 是 TCP **server**，Control 連入 8100）。
> **`t01_pylon_mac_setup` 是懸空引用**——`Reference/cfaoi_phase1/` 與整個 Reference 樹下**無此原始檔**，
> MAC Persistent IP 綁定能力從未存在於程式碼；**該需求已由 `cam_map.json`（MAC↔cam_id 映射，見不變式 8）
> 以另一機制取代**（persistent IP 設定現用 runbook 手動流程 + GVCP 廣播工具）。
> phase1 來源實為**扁平單檔**（`t31_pylon_grab.cpp`，非 `t31_pylon_grab/` 子目錄）。詳見 [docs/grab_程式完整說明.md](../docs/grab_程式完整說明.md) §10。

---

## 2. 第一步：複製 FrameHeader

```bash
cp ../Reference/cfaoi_phase1/shared/FrameHeader.h ../shared/FrameHeader.h
```

這份 FrameHeader.h 已在 Phase-1 測試中驗證，Grab 和 IP 兩端必須使用同一份。

---

## 3. 第二步：從測試工具升級到生產相機管理

### 升級要點（t31_pylon_grab → cam_pylon.cpp）

```
t31_pylon_grab（測試工具）的功能：
  ✅ 保留：Pylon 初始化、GigE 傳輸最佳化、回呼機制、FPS/drop 統計
  🔧 改進：從單相機 → 多相機陣列（CInstantCameraArray 或獨立執行緒陣列）
  🔧 改進：從 main() 腳本 → 類別封裝（PylonCamPath）
  ~~🔧 加入：MAC-based Persistent IP 綁定（來自 t01_pylon_mac_setup）~~ → 來源懸空（見 §1 註）；
     改由 cam_map.json MAC↔cam_id 映射落地（不變式 8）
  ✅ 加入：--cam-count 控制（實作讀 cam_map.json/列舉，非 CSV）
  ✅ 加入：每幀回呼 → main.cpp frame_cb → RdmaSender（規劃中的 FrameAssembler 未另建檔，內聯處理）
  ❌ 移除：.raw 檔案儲存、單次 500 幀測試邏輯

t31_ebus_grab（測試工具）的功能：（⚠️ 整段為規劃，cam_ebus 未建檔＝L0，eBUS SDK 未裝）
  ✅ 保留：PvDevice/PvStream 初始化、buffer queue、grab loop
  🔧 改進：從單 iPORT → 多 iPORT 並行執行緒
  🔧 加入：cam_count 控制
  🔧 加入：每幀回呼 → RdmaSender
  ❌ 移除：.raw 儲存
```

---

## 4. cam_manager.cpp（✅ 已建 2026-07-18；實作與原規劃不同，此節以現況為準）

實作：`grab/src/cam_manager.{h,cpp}`（94+335 行；2 台實機 L3，見 STATUS「Switch 到貨日」章節）。
與原始規劃的差異：**設定來源是 `cam_map.json`（MAC↔cam_id 穩定映射，Gap #21），不是 CSV**（`CsvLoader` 未建）；
無 `FrameAssembler`／`EbusCam`（僅 pylon，組幀內聯於 main.cpp frame_cb）；持有 `RdmaSender` 的是 main，不是 CamManager。

核心 API（詳見 cam_manager.h 檔頭註解）：

| API | 行為 |
|---|---|
| `load_map(path, err, warn)` | 載 cam_map.json。檔案不存在=合法舊行為（warn）；格式錯/MAC 重複/cam_id 重複=**回 false 啟動中止**（不變式 8）|
| `write_map(path, entries_json, err)` | SET_CAM_MAP 落地：寫暫存檔→**用 load_map 同一套規則驗**→過了才 rename（原子），驗證單一標準 |
| `annotate(infos)` | LIST_CAMERAS 用：依映射填 cam_id/ccd_id/bound；未綁定誠實標 bound=false |
| `open_all(want, serial, pkt_size, err)` | want<=0=ALL；**有映射=嚴格模式**（未列於映射的相機拒開）；任一台失敗全關（fail-fast 不半開）；冪等重用（台數符合直接重用；`primary_only_` 旗標防 idle 單台被當整陣列＝★7 修法）|
| `start_all(max_frames, cb)` | 逐台平行 arm（skew 由 IP 端玻璃前緣對位吸收）；cb 被 N 個 thread 併發呼叫，呼叫端負責序列化 |
| `stop_all()` / `get(cam_id)` / `get_or_open_primary(...)` | 停+清列表／依 cam_id 路由／idle 調參路徑開單台（設 `primary_only_`）|

<details><summary>原始規劃碼（2026-06-17 前；保留考古——CsvLoader / FrameAssembler / EbusCam / ICam 均未建）</summary>

```cpp
// grab/src/cam_manager.cpp
// 無直接前身，全新撰寫，但邏輯從 t31_* 測試工具的 main() 提取

class CamManager {
public:
    bool init(const Config& cfg) {
        auto layout = CsvLoader::load(cfg.layout_csv);

        for (auto& row : layout) {
            if (!is_cam_enabled(row.cam_id, cfg)) continue;

            if (row.sdk == "pylon") {
                auto cam = std::make_unique<PylonCam>(row, frame_assembler_, rdma_sender_);
                cameras_.push_back(std::move(cam));
            } else if (row.sdk == "ebus") {
                auto cam = std::make_unique<EbusCam>(row, frame_assembler_, rdma_sender_);
                cameras_.push_back(std::move(cam));
            }
        }
        LOG_INFO("啟用 {}/{} 台相機 (cam_count={})",
                 cameras_.size(), layout.size(), cfg.cam_count);
        return !cameras_.empty();
    }

private:
    bool is_cam_enabled(int id, const Config& cfg) {
        if (!cfg.cam_ids.empty())   return std::count(cfg.cam_ids.begin(), cfg.cam_ids.end(), id);
        if (cfg.cam_count > 0)      return id < cfg.cam_count;
        return true;
    }
    std::vector<std::unique_ptr<ICam>> cameras_;
    FrameAssembler frame_assembler_;
    RdmaSender     rdma_sender_;
};
```
</details>

---

## 5. rdma_sender.cpp（升級自 t40_e2e_client）

```
t40_e2e_client_pylon（測試工具）的功能：
  ✅ 保留：RDMA CM 連線建立、ibv_post_send、completion queue 輪詢
  ✅ 保留：MrInfoEx 握手（addr/rkey 仍在 wire 上交換；SEND 資料路徑已不用遠端位址，見不變式 7）
  ✅ 改進：單幀同步 → N-buffer 非同步串流（≤ n_slots 筆 in-flight、lazy FIFO poll）
  ✅ 改進：發送統計 sent_frames/sent_bytes；app-CRC 由呼叫端在 send_mtx 之外先算（crc_of，37 台不佔鎖）
  ❌ 未實作：重連機制（原規劃「IP 端重啟後自動重連」）——現況 send/poll 失敗後 connected_=false，
     之後所有幀靜默丟棄、且 disconnect() 因 connected_==false 早退不清 QP/MR；
     恢復唯一路徑 = GRAB_STOP → 重 GRAB_ARM。已列審計 P0-7「上線前必修」（rdma_sender.cpp 檔頭註記）。
  ❌ 移除：CRC 對比驗證（移到 IP 端做）
```

---

## 6. 程式碼結構（2026-08-02 對齊實際檔案）

```
grab/
├── CLAUDE.md
├── CMakeLists.txt                6 個目標：cfaoi_grab / rdma_nslot_test / image_replay_sender /
│                                 probe_cam_nodes / cam_mean_gray_test / cam_provision
├── cam_config.example.json       每台曝光/增益模板（本機副本 cam_config.json 不版控）
├── cam_map.example.json          MAC↔cam_id 綁定模板（Gap #21；本機副本 cam_map.json 不版控）
└── src/
    ├── main.cpp                  ← ✅ 進入點/狀態機（IDLE⇄ARMED⇄GRABBING）、frame_cb、11 個 8100 回呼接線
    ├── camera.h                  ← ✅ 相機抽象層 ICamera + 共用型別（2026-10-05；--camera pylon|ebus）
    ├── cam_manager.h/.cpp        ← ✅ 多相機陣列 + CCD 身分綁定；依後端建相機，eBUS 以 dlopen 載外掛
    ├── cam_pylon.h/.cpp          ← ✅ 升級自 t31_pylon_grab（grab thread、曝光/增益、enumerate、grab_one_mean）
    ├── cam_ebus.h/.cpp           ← ✅ L803K 經 Pleora iPORT（eBUS）；建成外掛 libcfaoi_cam_ebus.so（見不變式 12）
    ├── rdma_sender.h/.cpp        ← ✅ 升級自 t40_e2e_client（N-buffer SEND pipeline，見 §5）
    ├── rdma_common.h             ← ✅ 沿用 phase1 RcConn + MrInfoEx（⚠️ 與 ip/src/image_source/ 有同源副本，
    │                                 post_recv 等 wire 相關改動必須兩份同步，見不變式 7 配套註記）
    ├── control_server.h/.cpp     ← ✅ TCP JSON server @8100（規劃中的 control_client 方向反轉：Grab 為 server）
    ├── rdma_nslot_test.cpp       ← 合成幀送器（免相機；threads>1 模擬 N 相機共用單 QP）
    ├── image_replay_sender.cpp   ← 檔案回放送器（Gap #27；stdin 餵 Mono8 raw）
    ├── probe_cam_nodes.cpp       ← GenICam 節點探測（Gap #2 Stage 0）
    ├── cam_provision.cpp         ← 相機身分配置：DeviceUserID=CCDnn + persistent IP（換相機 CLI 路徑）
    ├── iport_provision.cpp       ← 下方 iPORT（L803K）身分配置：名稱 CCDnn + persistent IP 192.168.4.nn（經 eBUS 外掛）
    ├── ebus_plugin.h             ← eBUS 外掛載入器（先補 GenICam 環境變數再 dlopen；cfaoi_grab / iport_provision 共用）
    └── cam_mean_gray_test.cpp    ← 曝光/增益→mean gray 單調性驗證（Gap #2 Stage 2+3）
```

> **規劃未建（保留考古脈絡）**：~~`cam_ebus.h/.cpp`~~（2026-10-05 已建）；`mac_ip_binder.h/.cpp`（來源 t01 懸空，
> 能力由 cam_map.json 取代）；`frame_assembler.h/.cpp`（內聯於 main.cpp frame_cb）；
> `control_client.h/.cpp`（反轉為 control_server）。

---

## 7. 啟動命令（實際 CLI；未知參數直接 exit 1）

```bash
# Step 2：單台 pylon（legacy 語意：--cam-id 自訂 FrameHeader.camId、--serial 指定序號）
./build/cfaoi_grab --rdma-dest 192.168.3.1:18515 --cam-count 1 [--cam-id 0] [--serial auto]

# Step 3+：多台 / 全陣列（ALL = 列舉到的全部；有 cam_map.json 即嚴格模式，未列於映射拒開）
./build/cfaoi_grab --rdma-dest 192.168.3.1:18515 --cam-count ALL [--frames-per-panel N]
```

全部旗標（main.cpp 檔頭同步維護）：

| 旗標 | 預設 | 說明 |
|------|------|------|
| `--rdma-dest IP:PORT` | （必填）| Spark IP 端 RDMA server（如 192.168.3.1:18515）；`--rdma-dest-map` 有 `default` 時可省略（兩者都給須相同）|
| `--rdma-dest-map PATH` | （無）| 每台相機各自的 RDMA 目的地（見不變式 13）。不給 = 全部走 `--rdma-dest`（舊行為）|
| `--print-rdma-routes` | — | 印出 cam_id→目的地路由表後結束（不開相機、不連 RDMA）|
| `--cam-count N\|ALL` | 1 | 啟用台數；ALL = 列舉到的全部 |
| `--frames-per-panel N` | 0 | 每片每台張數（0=連續；GRAB_START params 可覆蓋）|
| `--cam-id N` | 0 | 單台模式的 FrameHeader.camId（legacy）|
| `--serial STR` | auto | pylon 序號；auto = 第一台（單台模式）|
| `--pkt-size N` | **9000** | GevSCPSPacketSize。相機出廠值就是 9000；2026-09-21 前預設 8192，等於每次 open 把相機降級、白白多 10% 封包數。需主機 NIC MTU 9000、交換機 jumbo（已 9416）|
| `--line-rate max\|keep\|N` | **12000** | 相機行速率 Hz。**預設 12000 = 產線 96mm/s ÷ 8µm/line** —— free-run 下這個值決定影像比例尺而非快慢，故取產線值而非相機上限 12195（餘裕僅 1.6%）。max = 節點上限（bench 用）；keep = 不動相機現值。見不變式 11 |
| `--width N` | 8192 | 相機 ROI 寬；0 = 不動相機現值。設不進 → 開相機失敗 |
| `--height N` | 5000 | **送出**的每幀行數。超過相機單幀上限（raL8192@寬 8192 = 3573）→ 相機 Height 設 N/k、每 k 張拼成一張（5000 = 2×2500）；0 = 不動、不拼接 |
| `--ctrl-port N` | 8100 | 等 Control 連入的 TCP port |
| `--camera pylon\|ebus` | pylon | 相機後端：pylon = raL8192-12gm；ebus = L803K 經 iPORT（`--width` 預設改 8160；參數走 CL 序列埠）|
| `--cpus pcore\|all\|LIST` | pcore | 行程 CPU 親和性（Intel 混合架構只用大核）|
| `--cam-config PATH` | exe 上一層/cam_config.json | 曝光/增益 JSON（路徑錨定 grab/，不隨 CWD 漂移）|
| `--cam-map PATH` | exe 上一層/cam_map.json | MAC↔cam_id **備援**映射（CCD 身分以相機 DeviceUserID 為準；同上錨定）|

> 舊版此節的 `--cam-ids`／`--sdk ebus`／`--config config/system_config.json` 均**不存在於程式**
> （eBUS 路徑 L0 未建；設定檔僅 cam_config.json / cam_map.json 兩份，無 system_config.json）。

---

## 8. 不變式

1. `cam_pylon.cpp` 和 `cam_ebus.cpp` 禁止互相 include
2. FrameHeader.h 必須與 IP 端使用相同版本（從 shared/ 引用）
3. Grab 無 UI，所有設定從 Control 命令或 system_config.json 來
4. RDMA NIC link_layer 必須是 `Ethernet`（RoCE v2）
5. 相機 NIC MTU 必須 9000；RDMA NIC 不需要 jumbo
6. **GB10（DGX Spark）不可用 `nvidia_peermem`，改 `cudaHostAlloc`（2026-06-11 實機驗證）**：
   DGX Spark 是 GB10 NVLink-C2C SoC，GPU Bus ID 非標準 PCIe 空間（`0000000F:01:00.0`），
   `modprobe nvidia_peermem` 回 **EINVAL**（其 PCIe P2P 拓樸檢查正確拒絕）。
   **正式 IP 端 RDMA 接收（RdmaReceiver）必須**：用
   `cudaHostAlloc(cudaHostAllocPortable | cudaHostAllocMapped)` 配 pinned host memory →
   `ibv_reg_mr` 註冊給 RDMA NIC 直接 DMA → GPU 經 `cudaHostGetDevicePointer` 透過
   NVLink-C2C(~900GB/s) 讀寫（等效甚至優於 PCIe P2P）。
   ⚠️ `Reference/cfaoi_phase1/rdma_common.h::RcConn::reg()` 的註解「GPU 記憶體失敗多半是
   nvidia_peermem 未載入」在 GB10 上**不適用**；移植到 IP 時該註解要改成上述 cudaHostAlloc 方案。
   證據：`docs/verification/verification_report_20260611.md` §五問題1 + `t40_e2e_server.cpp`。
   （此即 `t40_e2e_server` 已採用的作法：`cudaHostAlloc(...Portable|Mapped)` 配 `gpu_buf`。）
7. **N-slot ring + MrInfoEx 握手；資料路徑必須是 `SEND`，不可用 `RDMA_WRITE_WITH_IMM`**
   （2026-07-30 實機抓到資料損毀後改正）：
   - `connect()` 收 256B `MrInfoEx`，驗 `n_slots != 0 && slot_size >= frame_cap`
   - `send_frame()` 用 **`post_send`**（不指定遠端位址）；資料落點由 IP 端的 recv WQE 決定
   - `poll_one()` 完成等待 = 背壓點：IP 端 WQE 用完 → SEND 收 RNR（`rnr_retry_count=7=∞`）→ 此處阻塞
   IP 端（`rdma_source.cpp`）N 個 `post_recv` **各指向一個 slot**（`wr_id`=slot 編號），
   處理完該 slot 才重掛它的 WQE。
   **⚠️ 為何不能用 WRITE_WITH_IMM**：RNR credit 只擋 immediate 遞送，**擋不住 payload 落地**——
   送端一拿到前一筆 send completion 就 post 下一筆 write，payload 照樣寫進 slot，且 RNR 期間
   持續重試、每次重寫該 slot ⇒ IP 端正在讀的 slot 被覆寫。實測（2 台相機+背壓）
   slots=2/4/16 → err=11/10/0（純由 ring 深度決定）。改 SEND 後三種深度全 err=0，
   ring 深度只影響吞吐不影響正確性。**縮短收端讀取窗口治不了此問題**（試過，err 只從 10 降到 7）。
   **實測數據**：2026-06-17 `rdma_nslot_test` 120 幀 CRC=OK（WRITE 版）；
   2026-07-30 SEND 版 4 片×3 張×2 台=24 幀 CRC/seq 錯誤 0、背壓下 slots=2 亦 ok=20 err=0。

8. **cam_id 必須來自相機身分，不可用列舉順序（Gap #21 2026-07-30；2026-09-17 改以 DeviceUserID 為準）**：
   優先序 = 相機 **DeviceUserID `CCDnn`**（存在相機 flash、pylon Viewer 可見可改；換相機只需設名稱）
   **編號 1 開頭（CCD01–CCD37），persistent IP 尾碼 = 編號**（CCD01→192.168.5.1；2026-09-18 定案）

   > `cam_map.json` 的 MAC 綁定（備援，`{mac, cam_id, ccd_id}`）> 未綁定。邏輯集中在 `CamManager::resolve()`。
   - 任一台有 UserID 或有映射 → **嚴格模式**：沒有身分、UserID 非 `CCDnn`、cam_id 重複 → **ARM 報錯拒開**，
     不默默佔用槽位（docs/CLAUDE.md 約束②：宣告狀態與偵測狀態不可假 merge）
   - UserID 與映射衝突 → 以 UserID 為準 + WARN
   - 迴歸測試：`grab/test/ccd_identity/`
   - 映射檔格式錯 / `cam_id` 重複 / MAC 重複 → **啟動即中止（exit 1）**，
     不可默默退回列舉順序（那會在無人察覺下把槽位對錯台）
   - 無映射檔且相機皆無 UserID → 退回舊行為 + 明確 WARN（僅限開發；正式陣列必須設 UserID）
   **為何**：cam_id 決定 `cam_config.json` 的曝光/增益、`FrameHeader.camId`、
   IP 端輸出夾 `CCD{camId}`。2026-07-30 實測：接上第二台後 raL8192 由 cam_id 0 變成 1。

9. **任何 thread 進入點都必須包 try/catch，例外不得逸出（B1，2026-08-02）**：
   `std::thread` 的進入函式若讓例外逸出 → `std::terminate` → **整個行程死亡**。
   多相機架構下這代表「一台拔線 = 6 台陪葬 + 8100/RDMA 全斷」。
   - `CamPylon::grab_loop()` 已改為 try/catch 薄殼（攔 `GenericException`/`std::exception`/`...`），
     實際迴圈在 `grab_loop_body()`；收尾的 `StopGrabbing()` 另包 try/catch（斷線後它自己會擲）。
   - **失敗要標記，不要吞掉**：攔到後豎 `faulted_` + 存訊息，經 `CamManager::faults()` 上到 8100
     `faulted`/`faulted_cams`。靜默 catch 等於把硬體故障變成「莫名少幀」。
   - **不自動重連**：重連要重跑 open→參數→RDMA 全鏈；靜默重連會讓「線鬆了」變成無人察覺的
     間歇掉幀，違反本專案「不靜默假成功」原則。恢復＝人為 GRAB_STOP → 排除 → GRAB_ARM。
   - ⚠️ 連帶紀律：故障台 `is_running()==false`，與「收滿 N 張正常停」外觀相同 →
     **任何「是否收完」的判斷都必須先看 `faulted_count()==0`**。
   **改動 `grab_loop` 後請重跑迴歸測試**：`grab/test/b1_fault_containment/` 與 `grab/test/stitch/`（pylon stub 注入例外，
   任何機器可跑、不需相機）。該測試失效時的表現是**整支被 terminate 殺掉**而非回報 FAIL——
   跟產線失效模式一致，所以「有跑完」本身就是證據。

10. **GigE 單幀行數有上限 → grab 端拼接（2026-09-17）**：raL8192 機上緩衝固定（寬 8192 ≤3573 行、8160 ≤3587 行），
   拍不出舊 L803K（Camera Link，擷取卡組幀）的 8192×5000。`CamPylon::open()` 依 `--height` 推 k，
   相機 Height=N/k，`grab_loop_body` 每 k 張 memcpy 進預配置的 `stitch_buf_` 再送出。
   - **拼到一半掉幀（BlockID 缺口 / skipped / GrabFailed）→ 半張作廢、以下一張重新對齊**，
     不可照拼（中間少一段行 = 影像斷層且下游無從察覺）；作廢的相機幀計入 `dropped`（相機幀單位）。
   - 相機幀大小 ≠ 預期 → 視為故障（B1 路徑），不送錯位影像。
   - `grabbed` / `frames_per_panel` 以**送出幀**計；`GET_CAM_NODES` 的 Height 是**相機**值（2500）。
   - 迴歸測試：`grab/test/stitch/`（stub 腳本幀）；實機：2026-09-17 SN25564093 3 張 8192×5000 dropped=0、~410ms/張。

11. **行速率必須由 grab 顯式設定，不可繼承相機 flash（2026-09-21）**：
   raL8192 有 `AcquisitionLineRateAbs`（RW）與 `ResultingLineRateAbs`（RO，相機依 ROI+曝光+頻寬
   算出的實際上限）。**grab 原本完全不設此節點**，結果四台到貨相機設定不一致：
   CCD01/CCD02 被 `UserSet1` 鎖在 **11,001 Hz**、CCD03/CCD04 出廠不設限跑 **12,195 Hz**
   → 同一批相機吞吐差 11%，而且任何 log 都看不出來（只會表現成「有兩台比較慢」）。
   - `CamPylon::open()` 在**設完 ROI 之後**設定（上限隨 Width/Height 變），並印出
     `設定 X Hz → 實際上限 Y Hz（行週期 Zµs）`；`GET_CAM_NODES` 亦回 `line_rate_set`/`line_rate_resulting`。
   - **與 8160/8192 幀幾何是同一類問題**：關鍵參數沒人設、靜默繼承自別處，換一台相機就換一個行為。
   - ⚠️ **曝光會壓行速率**：實測 `行週期 = max(82.0µs, 曝光 + 5.4µs)`（8192 寬）→ 曝光 **≤76.6µs 免費**
     （與讀出重疊），超過即 **1:1 線性變慢**。`set_params()` 偵測到被壓低會印警告，因為這極易被
     誤判成「傳輸變慢」。曝光上限 10,000µs → 99.9 行/s（一張 5000 行要 50 秒）。
   - **線掃跑速由產線決定、曝光無可用空間** → 亮度只能靠光圈 / gain / 光源，不能靠拉曝光。
   - ⚠️ **生產是 free-run + 軟體觸發，不是 encoder 行觸發**（2026-09-21 Addis 確認產線做法：
     Sheet Panel 進片碰 sensor → 上位機下 CF_GRAB_START → Control → Grab `GRAB_START` →
     所有相機軟體觸發開始取像 → 收滿 `frames_per_panel` 張自動停）。
   - **因此行速率決定的是「影像比例尺」，不是快慢**：無 encoder ⇒
     `Y 解析度(µm/line) = 產線速度(µm/s) ÷ 行速率(Hz)`，
     `每張涵蓋長度 = 5000 × Y 解析度`。
     **`--line-rate max` 只適合 bench／不讓設定靜默繼承 flash，生產必須顯式指定**：
     `--line-rate = 產線速度(µm/s) ÷ 目標 Y 解析度(µm/line)`
     （例：96mm/s、8µm/line → **12,000 Hz**，此時每張 = 40.0mm，與 `ip/src/edge_check.h` 的
     40mm 窗口、`expected_panel_lines = 玻璃長/行解析度` 一致）。
   - **同批相機行速率不一致 = 影像幾何錯誤，不只是吞吐差**：本次 11,001 vs 12,195（96mm/s 下
     8.73 vs 7.87 µm/line）會讓同一缺陷在掃描方向的量測值差 **11%**，且各台每張涵蓋 43.6 vs
     39.4mm → 固定張數下掃到的面板範圍不同。單看 fps 永遠看不出來。
   - **產線速度上限**：行速率天花板 12,195 Hz ⇒ 8µm/line 時最快支援 **97.6 mm/s**；
     要更快只能放寬 Y 解析度。
   - 實機（2026-09-21，damac 4 台）：四台齊一 12,195.1 Hz，80 幀 dropped=0、IP 端 recv ok=80 err=0，
     合計 8.87 fps / 347 MB/s（修正前 8.0 fps / 328 MB/s，**+11%**）。

12. **eBUS 後端是 dlopen 外掛，不可直接連進 cfaoi_grab（2026-10-05）**：eBUS 函式庫**載入當下**就檢查
   `GENICAM_ROOT_V3_4`，沒設直接 `exit` —— 直接連結時 pylon 模式也起不來（實測 systemd 重啟迴圈）。
   `cam_ebus.cpp` 建成 `libcfaoi_cam_ebus.so`（與 cfaoi_grab 同目錄、舊式 RPATH 指向 eBUS 與 GenICam 函式庫），
   `CamManager` 只在 `--camera ebus` 時先 `setenv` GenICam 變數再 `dlopen`；pylon 模式完全不載 eBUS
   （也避免兩套 GenICam 同行程）。外掛載不進來 → `make_camera()` 回 nullptr 報錯，**不可退回 pylon 物件**（會開錯相機）。
   - **L803K 參數走 iPORT Bulk0 UART 的 Basler L800 二進位協定**（9600 8N1；曝光 0x1501 f32 µs、行週期 0x1601、
     增益 raw 0x0E0D u16）：移植自 `tools/cam_align/l800_serial.py`（調機工具實機驗過）。
     指定行速率但序列埠打不開 → **open 失敗**（行速率 = 影像比例尺，不可默默沿用相機值；
     `CFAOI_EBUS_NO_SERIAL=1` 僅供軟體模擬裝置測試）。
   - **不完整幀（封包缺失）整張作廢計 dropped**：Camera Link 資料腳接觸不良的症狀就是隨機缺行，不可照送。
   - 只列舉 Pleora 裝置（eBUS 也看得到 Basler 原生相機）並依 MAC 去重；**`FindDevice` 會重新探索使先前
     `PvDeviceInfo*` 失效**（實測 segfault）→ 找到即轉 CamInfo。`--serial` 可給序號/MAC/IP；
     `CFAOI_EBUS_DEVICES=ip,…` 列舉時單播補找。
   - **iPORT 的名稱以暫存器為準，不信探索回應（2026-12-03）**：iPORT CL-GigE PT01（韌體 1.03.03.109）的
     DISCOVERY_ACK 把名稱每 4 bytes 反過來放（暫存器 `CCD53` → eBUS `GetUserDefinedName()` 回 `5DCC`），
     實機 `LIST_CAMERAS` 因此回 `bound=false`、多台時 cam_id 退回列舉順序。`enumerate_cameras()` 與
     `discover_all()` 改用 GVCP READREG 讀 0x00E8–0x00F7（`true_user_name()`；不佔控制權，相機開著也讀得到；
     讀不到 → 同行程上次讀到的值 → 探索值並警告）。實機 CCD53：未開／ARM 後 `LIST_CAMERAS` 皆
     `user_id=CCD53 bound=true cam_id=53 bind_source=user_id`。**未驗**：多台 iPORT、`ebus_sim` 路徑（要 sudo）。
   - 測試（無實體 iPORT）：`grab/test/ebus_sim/`（`PvSoftDeviceGEV` 假扮 L803K；`Start()` 要網卡 **MAC**）、
     `ebus_frame_check` 逐張驗內容。**未驗**：實體 iPORT + L803K 的取像與序列埠控制。
   - **iPORT CCD 命名 `iport_provision list | set <SN|MAC|IP> CCDnn [ip] [--no-force-ip]`**（2026-10-05）：
     規則同 cam_provision（CCDnn、1 開頭、IP 尾碼 = 編號，下方預設 **192.168.4.nn**）；名稱/IP 撞到任何
     GigE 裝置（含 Basler）→ 拒絕。**一律寫 GigE Vision 標準暫存器 + WRITEREG**（0x00E8 名稱、0x0014=0x05、
     0x064C/65C/66C IP/mask/gw）並讀回比對——iPORT 韌體 WRITEMEM 寫 GenICam 區會回 SUCCESS 卻寫 0。
     模擬裝置實測：三種防呆擋下、寫入讀回正確、grab LIST_CAMERAS 綁定 CCD38/cam_id 38（bind_source=user_id）。
     **ForceIP 未在實體驗**（模擬裝置綁主機網卡，不能改它的 IP）。

13. **多 Spark 分流：`--rdma-dest-map`（2026-12-04）**：JSON
   `{"default":"IP:PORT", "cams":{"5":"IP:PORT"}, "dests":{"IP:PORT":[6,7,8]}}`（cams/dests 擇一或並用，
   `_` 開頭鍵為註解；解析在 `src/rdma_dest_map.h`）。格式錯／同台兩個目的地／未知鍵 → **啟動中止**（不默默全送 default）。
   - 每個不同目的地一個 `RdmaSender` + 自己的 send 鎖 + **自己的 frame seq**（每目的地從 1 連續遞增）。
     **seq 不可跨目的地共用全域計數**：送端緩衝 `buf_idx=seq%n_buf` 與計數式流控要求同一 QP 上 seq 連續；
     IP 端 rdma-process 又把 seq 跳號當掉幀、把進行中的片全標不完整。沒給 map 時只有一個目的地 = 原全域 seq。
   - GRAB_ARM：本次開啟的相機路由到的目的地**全部**連上才成功；任一失敗 → 全斷 + 停相機，
     err=`RDMA connect failed: IP:PORT`（G201）。沒給 map 時 err 字串與舊版相同。
   - 狀態：`sent_frames`/`sent_bytes` = 加總；`rdma_connected` = 本次 ARM 的目的地全部連著；
     `rdma_dests:[{dest,default,in_use,connected,sent_frames,sent_bytes,cams,cams_cfg}]`
     （狀態檔一律有；8100 狀態只在有 map 時附加，沒 map 時回應與舊版逐字相同）。
   - 一個 IP 端 RDMA server（IP:PORT）只能接一個 grab 行程：上排 pylon grab 與下排 ebus grab 若要送同一台 Spark，須用不同 port。
   - 測試：`grab/test/rdma_dest_map/`。

14. **ARM 失敗不留殘狀態 + ERR detail + panel_report（2026-12-05；邏輯在 `src/grab_flow.h`）**：
   - **任何 ARM 失敗（開相機／身分／RDMA）→ 停相機 + 斷 RDMA + `armed=false`**（舊碼殘留上次的 true →
     下一發 GRAB_START 對 0 台 start_all 回 OK）。GRAB_START 觸發前再守門：已開 0 台或 < `--cam-count`
     → ERR（`沒有任何已開啟的相機（0 台）…` / `已開啟相機 N 台 < 要求 M 台…`），**絕不回 OK**。
   - GRAB_ARM / GRAB_START 的 ERR 除舊 `error` 字串（文字不變）外附
     `detail:{kind,requested,available,missing[],failed[{cam,cam_id,ccd_id,serial,error}],dest}`；
     kind = `cam_count`|`cam_open`|`cam_identity`|`rdma`|`busy`；requested 0=ALL；available -1=未列舉；
     missing 只列得出 cam_map 有綁定者（純 UserID 陣列無從得知誰該在）；dest 僅 rdma 有值。
     來源 `CamManager::last_open_failure()`；相機層的詳細例外字串（如被佔用）仍只在 stderr。
   - CHECK_HEALTH `data.panel_report`（附在最後，舊欄位逐字不變；狀態檔亦有）=「目前/最後一片」：
     `{panel_id,started,frames_per_panel,done,complete,cams:[{cam_id,ccd_id,sent,grabbed,stitch_dropped,send_failed,faulted,error}]}`。
     GRAB_START 歸零；GRAB_STOP／重 ARM 前 `freeze()`，相機關掉後仍回最後一片。`sent` = RDMA 真的送出
     （send 前後 sent_frames 有增加）；`stitch_dropped` = 本片作廢的**相機幀**（= 該台 `dropped()`，start 時歸零）；
     **`complete=false` 即這片不可信**（未收滿／故障／拼接掉幀／RDMA 漏送；連續模式永遠 false）。
   - GRAB_START 的 `timeout_ms` 仍忽略（B8）：Control 以 `panel_report.done` 逾時自行判定再 GRAB_STOP。
   - 測試：`grab/test/grab_flow/`（pylon stub 已加 `devices`/`fail_open` 腳本，舊測試不受影響）。
   - **GRAB_STOP 有限等待（2026-12-05 eBUS 實機事故：GRAB_STOP 後 8100 thread 永久卡 futex、listen 佇列滿）**：
     停止本體（freeze → 逐台 stop → 解構 → 斷 RDMA，持 state_mtx）改在 `grab_flow::BgTask` 背景跑，8100 最多等
     `CFAOI_GRAB_STOP_TIMEOUT_MS`（預設 30000）。完成 → OK（同舊版）；逾時 → ERR「卡在『camN（CCDnn） stop()：<步驟>』」，
     本體繼續在背景跑：期間其他命令回 ERR `detail.kind=busy`、CHECK_HEALTH 不等 state_mtx（`try_lock_for` 300ms）→
     回上一份快照 + `busy:{cmd,ms,where,stale:true}`；狀態檔附 `stopping:{ms,where}`；背景卡 >120s → systemd watchdog
     照樣重啟；SIGTERM 時仍卡 → `_Exit(3)`（不碰相機/RDMA）。步驟名來自 `ICamera::stop_phase()`（eBUS 已實作）。
     **卡住的停止不可中途放棄**（相機物件正被 SDK 用）——只保證 8100 不陪葬。測試：`grab/test/stop_busy/`。

15. **降級運轉：停用缺席相機繼續生產（2026-12-05）**：GRAB_ARM（及 GRAB_START 的隱含 ARM）選填
   `params.disabled:[cam_id,…]`、`params.cam_count:N|"ALL"`（覆蓋 CLI `--cam-count`）。解析在 `grab_flow::parse_arm_request`，
   開陣列在 `CamManager::open_all(..., OpenOpts)`。
   - disabled 的台**不開、不要求**；在線也保持關閉。要求台數 = cam_count（明給時）否則 CLI − |disabled ∩ 已知 cam_id|，
     已知 = 本次列舉到且有身分者 ∪ cam_map。**列舉/cam_map 都找不到的 id 不扣台數**（防打錯 id 默默少開一台）→
     純 UserID 陣列缺席的台要停用時須同時給 cam_count（ERR 訊息會提示）。無任何 CCD 身分 → 不可停用（kind=cam_identity）。
     停到 0 台 → ERR。格式錯 → ERR `detail.kind=params`（中文訊息）。
   - 有帶參數：GRAB_ARM/GRAB_START OK 附 `disabled_cams`/`required_cams`/`opened_cams`；CHECK_HEALTH（目前陣列是降級時）
     附 `disabled_cams`/`required_cams`；狀態檔一律有這兩欄。**沒帶參數 → 回應與舊版逐字相同**；
     降級設定活到 GRAB_STOP / 下一次不帶參數的 ARM（= 回舊行為）。GRAB_START 不帶參數 → 沿用已 ARM 的降級設定；
     帶了且與目前不同 → 重 ARM。降級時不做 B7 的 `--cam-id` 覆寫。ERR detail 的 `missing[]` 不列已停用者。
   - 測試：`grab/test/grab_flow/` §4（stub 加 `PylonStub::opened` 驗「停用的台沒被 Open()」）。

16. **eBUS 序列埠物件的生命週期（2026-12-05；GRAB_STOP 卡死的頭號嫌疑）**：順序必須是
   `PvDeviceSerialPort::Close` → 刪 `PvDeviceAdapter` → `PvDevice::Disconnect/Free`（Pleora DeviceSerialPort 範例同）。
   `~PvDeviceAdapter` 會呼叫 `PvDevice::UnregisterEventSink`（objdump 確認）；舊碼 adapter 活到 ~Impl（PvDevice 已 Free）
   且 port_ 比 adapter 晚解構 → use-after-free，只在**真的開了序列埠**時發生（ebus_sim 用 `CFAOI_EBUS_NO_SERIAL` 從未踩到）。
   現 `L800Serial::close()` 一併 reset adapter、成員順序 adapter 在前；串流收尾改「GetQueuedBufferCount>0 就取回」
   （每次 ≤200ms、總 ≤3s）；各停止步驟記 `phase_`、>1s 印 `停止步驟「…」花了 X 秒`。**未實機驗證**。

17. **每片取像報告落地（問題清單 C1，2026-12-05）**：每片結束 append 一行 JSON 到
   `<--diag-dir>/_diag/grab_panels_<yyyyMMdd>.jsonl`（CLI `--diag-dir`，預設 `~/cfaoi_logs`；`~` 展開成 $HOME、目錄自動建）。
   - 內容 = 不變式 14 的 panel_report（panel_id、frames_per_panel、done、complete、每台 sent / grabbed / stitch_dropped /
     send_failed / faulted / error）＋ `panel_hash`（"0x%08x"，= FrameHeader `frame_panel_hash`）、`start`/`end`/`last_frame`
     （本機 `yyyy-MM-dd HH:mm:ss.fff`）與對應 `*_ms`（epoch ms）、`end_reason`。
   - 結束時機（每片只記一次）：`done`（狀態 thread 每秒看到全部停，end 誤差 ≤1s；確切收尾看 last_frame）、`grab_stop`
     （freeze 在停相機前 → done=false）、`load_recipe`（換 panel 前還沒記）、`grab_start`、`rearm`、`shutdown`。
   - **I/O 不可在 frame_cb、不可持 state_mtx**：持鎖時 `PanelReport::take_record` 只把字串排進 `panel_log_q`（自己的 mutex），
     由狀態 thread 在放開 state_mtx 後 `flush_panel_log()` 寫檔；frame_cb 只多一次 relaxed atomic store（last_frame）。
   - 寫失敗只印 stderr，不影響取像。測試：`grab/test/panel_log/`。
18. **cam_config.json 安全讀寫（2026-12-08 盤點 F6；取代 B12）**：只能經 `src/cam_config_io.h`。
   - 寫：tmp → fsync → rename，目前的檔讀得懂才先存 `.bak`；ARM 整份讀一次、全部台套完、**有變才寫一次**（原本每台各覆寫一次）。
   - 讀：壞 / 空 / 不見 → 用 `.bak` 並還原（壞檔留 `.corrupt-時間`）。**兩者都壞 → ARM 不套曝光 / 增益（相機維持目前值）、不覆寫檔案**
     ——原本靜默回出廠值 70µs/256 並設進相機，再以空 JSON 重寫洗掉其他台設定。
   - 測試：`grab/test/cam_config_io/`（main.cpp 串接只經編譯確認）。
