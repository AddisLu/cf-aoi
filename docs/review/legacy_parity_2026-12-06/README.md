# 舊版 PrjCfAoi vs 新版 cf-aoi 功能對照總表（2026-12-06）

舊版原始碼：Addis 提供的 `20260511_PatternMatch.7z`（Google 雲端硬碟「CF AOI軟體」）→ DownGrab `~/cf-aoi/Reference/PrjCfAoi/`。
新版：main `bbb6355`。四組平行唯讀比對；每列附舊版檔:行，新版位置均開原始碼核對。

| 組 | 範圍 | 項數 | ✅ 已有 | 🟡 部分 | ❌ 缺 | ⚪ 不需要 | ❓ 待確認 |
|---|---|---|---|---|---|---|---|
| A | 主程式流程、上位機 CF_、對位、結果輸出（[A](A_主程式與通訊.md)） | 84 | 17 | 33 | 12 | 21 | 1 |
| B | CUDA 演算法、Recipe 每個欄位（[B](B_演算法與配方.md)） | 91 | 11 | 37 | 27 | 12 | 4 |
| C | 設定、設定編輯器（[C](C_設定與編輯器.md)） | 165 | 23 | 33 | 18 | 91 | 0 |
| D | 取像卡、序列埠、測試工具、log、部署（[D](D_取像與工具.md)） | 67 | 30 | 13 | 6 | 15 | 3 |
| **合計** | | **407** | **81** | **116** | **63** | **139** | **8** |

⚪ 中有大量死碼：`LibAoiSetting/`（Transfer AOI 舊碼，不在 sln）、`Config/`（VB uLedInspAOI）、FrameGrabber 除 Matrox 外的後端、LogMgr。

## 最重要的缺漏（依生產 → 品質 → 操作排序，合併四組）

### A. 會影響生產（上線前必修）
1. **CF_CHECK_ALIGN / CF_SET_ALIGN 每片回 ERR**（A#1，`UpstreamWiring.cs:298`）：真上位機流程有這兩步 → 可能停線。新版已有 IP 內每台自動對位，只需接回呼。
2. **CF_GET_RESULT 回傳內容 / 粒度與舊版不同**（A#2）：第 1 參數是 Spark 路徑、一片約 1100 筆結果夾 vs 舊版每台 1 筆。需問上位機怎麼用。
3. **配方不存在時自動生成並回 OK**（A#3，`RecipeService.cs:286-304`）；舊版回 ERR。
4. **對位樣板缺檔只警告仍回 OK**（A#7）；舊版回 ERR。
5. **命令重入無防呆**（A#4，K10/K5）。
6. **觸發方式**：舊版硬體 frame trigger（`Fg_Matrox.cpp:243-249`），新版 free-run 收到 GRAB_START 即拍（D#6，❓ 現場確認有無進片感測器）。
7. **上位機 detectMode 被忽略**（D#13）；**逾時只通報不中斷**（D#8，舊版到時中斷）。
8. **小圖上限從每台每片變每張**（A#5）→ 一片可多存 30 倍。

### B. 會影響品質（檢出 / 誤判）
9. **ChooseAmount 語意相反**（B14）：舊 -1 = 所有路都超標（最嚴）→ 新版變任一路（最鬆）→ 大量誤判。
10. **GPU 寫死 300 px / 長寬比 8 過濾**（B18、B83）→ 大缺陷、刮傷漏檢，BlobMaxSize 失效（已知 I3）。
11. **舊預設 4-Way-Arrow-Sub、2-Way 被默默換成 8 方向投票**（B9/B10/B75）；舊版部分 DIV 模式其實沒 kernel = 不偵測（B11，❓ 現場確認舊配方是否用到）。
12. **ROI 內部邊界約 pitch×PitchTime 寬的帶狀盲區**（B70）。
13. **EdgePass 邊緣放寬門檻沒做**（B17，舊預設開）；**Sobel 第二輪沒做**（B6 / D#40，舊預設開）。
14. **IndentLeft/Right（相機左右不可用區）沒有**（A#8 / C / D#18）→ 可能假 NG；對位平移後 ROI 也不夾在影像內。
15. **BypassEdge 基準不同**（舊 ROI∩frame、預設 50；新 整張影像、預設 0）；**Blob 後處理順序 / Elongation / 亮暗分別合併**不同（B19–B23）。
16. **Rule 改判語意不同、改判 OK 直接刪除不留紀錄**（A#6 / B45–B47）。
17. **SmoothTimes 5×5 平滑、自訂 kernel 檔、Adjustment 不讀**（B3/B42/B12）。
18. **L803K 曝光控制模式暫存器 0x1401 沒寫**（D#21）→ 曝光可能寫了不生效；增益單位改變（D#20）。

### C. 會影響操作
19. **appsettings.json 解析失敗會被整份清空**（C，`ConfigLoader.cs:73-94`）→ 節點位址全丟。
20. **相機工作台「套用到其他相機」會覆蓋 ROI、曝光增益只送 GrabA**（C）。
21. **每片張數兩個來源**（appsettings FramesPerPanel=0 vs 裝機頁算出 63）（C）。
22. **缺陷分類只問一台 IP**（C）；**沒有權限 / 登入**（C）；**單一實例、關閉確認**（A/C）。
23. **配方管理只剩選 / 存**（新增、另存、刪除、跨配方複製沒按鈕；舊版刪除先移到 Delete 夾）；**RecipeSetting / ShareSetting 沒編輯畫面**；**ROI 不能手動新增 / 刪除、IOI 無設定入口**；**各 CCD 參數總表、跨台批次改**沒有（C）。
24. 主控台看不到上位機目前命令 / 片號、手動 GRAB/ALIGN/STOP 鈕停用、SAVE_CONFIG 沒作用（A/C）。
25. 大玻璃基板座標：**舊版 CF 本身也沒有**（只輸出每台像素 + `Review_offset.txt`）；新版缺 Review_offset 輸出（A，Gap #26）。

## 6 月差距表（docs/STATUS.md #1–#34）要更正
詳見各組檔案最後一節。重點：#5/#34 引用的 CcdPitch/CcdOverlap/CamToStageAngle 屬死碼 LibAoiSetting（CF 無此參數）；#22 MaskGen、#28 AutoFlash 為死碼；#25 CF_STOP / CF_READY 不是舊版上位機命令（舊版只處理 5 個 CF_ 命令）；#9/#16/#18/#29/#32 描述過時或「對齊 legacy」不成立；表五多項「✅ 完整」應降 🟡；另有約 30 項漏列（見各組）。
