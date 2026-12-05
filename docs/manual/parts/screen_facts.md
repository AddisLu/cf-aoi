# CF-AOI Control 操作手冊：各畫面操作要點（從程式碼確認）

> 配合 `callouts.json`（截圖標註）使用。路徑相對於 `control/src/`。行號以 2026-12-05 程式碼為準。

## dash_issues：主控台 + 異常中心

1. 異常是「同一件事只算一張卡」：同 Key 再發生只累加次數、更新內容。（Services/IssueService.cs:21）
2. P01 離線的觸發條件是**連續 2 次心跳沒回應**，卡片先寫「正在自動檢查原因」，檢查完自動換成判斷結果（主機關機／主機卡住／程式停了）。（Services/IssueService.cs:167-174）
3. 「你要做的」步驟依判斷種類不同：程式停了 → 先等 30 秒自動重啟，沒恢復才按「重新啟動」；一天停兩次以上 → 收診斷包。（Services/IssueService.cs:149-155）
4. 步驟右邊的按鈕會直接跳畫面：nav → 換頁、diag → 系統設定並收診斷包、restart → 重啟該服務、degrade → 開降級運轉。（ViewModels/MainWindowViewModel.cs:54-62）
5. 黃框標題「N 項異常需要處理」；有 P03/P04/P05 時會加註「最近一片已回報上位機『待確認』」。（ViewModels/MainWindowViewModel.cs:49-50）
6. 離線時的影響：上位機問「就緒」會回未就緒，不送新片；正在跑的片該台結果標「待確認」或取不到。（Services/IssueService.cs:175）
7. 異常恢復會自動解除（ResolvedBy=auto）；人員也可按卡片底部「我已處理，關閉這張」。（Services/IssueService.cs:95-110；Views/MainWindow.axaml:267）
8. 狀態磚「相機狀態」其實顯示 Spark（IP）連線：連上綠字「Spark 連線中」，斷線紅字「Spark 斷線」。（ViewModels/MainWindowViewModel.cs:221-222）
9. CF 命令區的 GRAB / ALIGN / STOP 是灰的：MIL 專屬，新版未啟用；取像由上位機 CF_GRAB_START 觸發。（Views/MainWindow.axaml:287-289）

## autotune_overview：自動調整（總覽）

1. 線上換型號只有兩步：① 開存原圖 ② 自動調整；存原圖寫回 appsettings，**下一次 CF_LOAD_RECIPE 才生效**。（ViewModels/AutotuneViewModel.cs:23, 71-79）
2. 「使用最新原圖」讓每台 Spark 把最新一片轉成調參輸入；缺張的台這輪不參加、下一片再補，不算失敗。（ViewModels/AutotuneViewModel.cs:85-100）
3. 每輪上限 4 分鐘，點位過多的台先跳出、下一輪再調；同一台連續 3 次不 OK 轉人員確認；影像偏暗或異常直接略過（不檢、回報上位）。（Views/AutotuneView.axaml:181；ViewModels/AutotuneViewModel.cs:237）
4. 「重調未完成的 N 台」只重跑 重調／人員確認／失敗 的台，執行中不能按。（ViewModels/AutotuneViewModel.cs:115, 218-221）
5. 某台 Spark 連續 3 次（約 6 秒）查不到狀態 → 判斷線，它負責的台標「沒結果」，本輪照常收尾。（ViewModels/AutotuneViewModel.cs:281-289）
6. 「下一步：檢查修正」先開要人看的台，沒有就開第一台可用的。（ViewModels/AutotuneViewModel.cs:358-361）
7. 套用前會先備份目前配方；略過的台寫進 Grab.BypassCcds，下一次 CF_LOAD_RECIPE 生效。（ViewModels/AutotuneViewModel.cs:26, 583-612）
8. 套用需要主控台有選作用中配方，否則提示「先在主控台選作用中配方」。（ViewModels/AutotuneViewModel.cs:579-580）

## settings_status：系統設定 › 系統狀態

1. 狀態每 5 秒自動更新。（ViewModels/NodeAgentsViewModel.cs:70）
2. 版本不一致會出黃色警示「請用同一版更新三台」；時間差 >1 秒也會警示（結果日期 / log 對不上）。（ViewModels/NodeAgentsViewModel.cs:122, 128）
3. 會中斷生產的動作（重新啟動、停止、切模式、重新開機、全部重新啟動）都會先跳內嵌確認列，按確認才做。（ViewModels/NodeAgentsViewModel.cs:23, 239, 274-312）
4. 重新開機：約 1–3 分鐘無法使用，開機後服務自動啟動。（ViewModels/NodeAgentsViewModel.cs:311-312）
5. 全部重新啟動：先 Spark IP 再 Grab，約 10–30 秒恢復。（ViewModels/NodeAgentsViewModel.cs:346）
6. 停止服務後這台不取像 / 不檢測，設定完要記得按「啟動」。（ViewModels/NodeAgentsViewModel.cs:284-285）
7. 一鍵健檢在 Grab 上跑 cfaoi_triage.py；約 1 分鐘，勾「含 GPU」約 2–3 分鐘。（ViewModels/NodeAgentsViewModel.cs:363-370）
8. 收集診斷包：各節點 tar.gz + Control log 存到 OutputDir/diag/<時間>/，給工程師帶出 fab。（ViewModels/NodeAgentsViewModel.cs:381-407）
9. 「看 log」顯示該服務最近 300 行。（ViewModels/NodeAgentsViewModel.cs:321）

## setup_0_overview：裝機設定總覽

1. 設定存在 Control 的 config/machine_setup.json，套用時推到 Grab 與 Spark。（Views/SetupView.axaml:51）
2. 順序：⓪ 主機與網路 → ① 相機 IP 與綁定 → ② 運算分配 → ③ 自動調整。（Views/MainWindow.axaml:125）
3. 「前往自動調整」直接切到左側「自動調整」頁。（ViewModels/MainWindowViewModel.cs:191）
4. 機台參數（速度、解析度、每張列數、玻璃長、節拍）只用來估負載；改完按「儲存」才寫入。（ViewModels/SetupViewModel.cs:125；Views/SetupView.axaml:161）
5. 負載 = 每批處理時間 ÷ 每張週期；每批 = 該 Spark 每台相機每張 ms 的總和。（Services/SetupPlanner.cs:25-26）

## setup_1_cameras：① 相機 IP 與綁定

1. 套用前即時檢查：Camera 編號要在 1–55；iPORT 綁上排、Basler 綁下排會警告。（ViewModels/SetupViewModel.cs:181-184）
2. 名稱（CCDnn）或 IP 已被別台使用 → 擋下，要先把那台改到別的編號 / 暫時位址（例 .101）。（ViewModels/SetupViewModel.cs:186-190）
3. 相機正被產線 Grab 使用（取像中）不能直接改；會出現「暫停這台 Grab 並設定」，設完自動恢復 Grab。（ViewModels/SetupViewModel.cs:191-197, 343-367）
4. 套用 = 寫名稱 + Persistent IP 並讀回驗證，斷電重開後保留；同一台原本綁別的槽會自動解除。（ViewModels/SetupViewModel.cs:299-323）
5. 掃描後會依相機內名稱自動綁定；兩台撞同一個名稱不自動綁，標衝突（紅格）。（ViewModels/SetupViewModel.cs:250, 269）
6. 點格子：有相機 → 選它；空格 → 把編號帶進去。（ViewModels/SetupViewModel.cs:329-341）
7. 「解除這個 Camera 的綁定」只清 Control 端的綁定，相機本身的名稱 / IP 不變。（ViewModels/SetupViewModel.cs:371-379）

## setup_2_compute：② 運算分配

1. 負載顏色：<85% 綠、85–100% 黃、>100% 紅（掃描結束後還要追）。（Services/SetupPlanner.cs:15-16）
2. >100% 會提示「掃描結束後還要 N s 才出完資料 → 搬幾台到別的 Spark」；≥85% 提示之後加外圍檢查會再增加負載。（ViewModels/SetupViewModel.cs:447-449）
3. 快速分配三鍵（上排/下排、平分、依負載平衡）只改畫面，**尚未套用**。（ViewModels/SetupViewModel.cs:418-420）
4. 點相機格子在 Spark 之間循環切換。（ViewModels/SetupViewModel.cs:421）
5. 套用前有未完成項目會擋下「有項目未完成，無法套用」。（ViewModels/SetupViewModel.cs:484）
6. 套用 = 寫每台 Grab 的送圖路由 + 相機白名單 + Control 的運算節點；Grab 重啟後才生效（系統設定 › 系統狀態重啟）。（ViewModels/SetupViewModel.cs:478-530）
7. Control 沒連上某台的取像程式時，白名單沒送，連上後要再按一次套用。（ViewModels/SetupViewModel.cs:515）

## setup_h_hosts：⓪ 主機與網路

1. 「重新讀取」會重抓各主機網口並自動跑一次連線測試。（ViewModels/SetupViewModel.Hosts.cs:71-83）
2. 生產中（60 秒內有取像）網路設定鎖住，要先讓上位機暫停送片。（Services/AppServices.cs:30；ViewModels/SetupViewModel.Hosts.cs:56-57, 151）
3. 改網口 IP 要先按「先檢查」，通過才能「試套用」。（ViewModels/SetupViewModel.Hosts.cs:146-165；Views/SetupView.axaml:572-573）
4. 試套用後 120 秒內要按「確認保留」，否則自動還原；也可按「立刻還原」。（ViewModels/SetupViewModel.Hosts.cs:180, 185-200；Views/SetupView.axaml:573-575）
5. 改的是 Control 連這台的網口會特別警告：改錯會失聯，120 秒後自動還原。（ViewModels/SetupViewModel.Hosts.cs:161, 201）
6. 拓樸每條線：綠點 ● 通、紅叉 ✕ 斷。（ViewModels/SetupViewModel.Hosts.cs:290-294）

## setup_d_degrade：降級運轉

1. 三種：A 停用找不到的相機；B 一台 Grab 離線改用另一台接替取像；C 一台 Spark 離線全部改送活著的 Spark。（Services/DegradeService.cs:28-30）
2. 先檢查再做：檢查全部通過才能按「確認切換」，只在兩片之間切。（Services/DegradeService.cs:31；ViewModels/SetupViewModel.Hosts.cs:249）
3. 停用的相機每片在「未檢 CCD」回報上位機；停用超過 3 台會提醒漏檢範圍變大。（Services/DegradeService.cs:91-92）
4. C 需要：另一台 Spark 線上、第二個接收埠、送圖位址（在 ② 填）、記憶體 < 85%。（Services/DegradeService.cs:135-175）
5. B 需要：接替用的取像程式、看得到另一排全部相機、相機網卡頻寬 < 90 Gb/s（>70 提醒）。（Services/DegradeService.cs:242-268）
6. 已停用的相機在 A 卡片列出，按一下即恢復該台。（ViewModels/SetupViewModel.Hosts.cs:271-277）
7. 恢復要人按「恢復正常配置（下一片起）」，原設備回來不會自動切回。（Services/DegradeService.cs:291；Views/SetupView.axaml:599）
8. 異常卡上的「降級運轉」會直接帶入該台並先跑檢查。（ViewModels/SetupViewModel.Hosts.cs:216-220）

---

## 截圖涵蓋狀況（2026-12-05 第二輪，共 13 張）

已補（DownGrab 補拍，已放進手冊並加標註）：autotune_apply（第 8 章 套用）、workbench、step1_review、defect_sort（第 13 章 工程師工具）、setup_h_nic_edit（第 9 章 ⓪）。
⚠ setup_h_nic_edit 畫面上看不到網口設定面板（上排 Grab 離線、面板可能在畫面外），目前只標註網口表與「設定」按鈕；120 秒試套用流程仍靠文字說明。

### 仍缺（手冊已標「實機畫面待補」）

| 畫面 | 手冊位置 | 為何沒拍 |
|---|---|---|
| 自動調整 › 檢查修正（單台 review） | 第 8 章「檢查修正」 | 測試環境拍不出來（AutotuneView.axaml:193-300） |
| 降級運轉「已降級」狀態（恢復正常配置） | 第 11 章 降級運轉 | 測試環境拍不出來 |
| 主控台「全綠、無異常」 | 第 5 章「開好了沒？」 | 測試環境拍不出來 |

### 可再補（手冊未標待補，有更好）

| 優先 | 畫面 | 進入方式 | 原因 |
|---|---|---|---|
| 中 | ⓪ 網口設定面板展開（先檢查 / 試套用 / 確認保留） | 主機與網路 → 線上主機的網口「設定」，面板捲到畫面內 | 120 秒自動還原流程 |
| 中 | 系統狀態內嵌確認列 + log 檢視 | 按任一重啟 /「看 log」 | 確認後才執行 |
| 中 | 主控台下半（配方卡、儲存配方） | 主控台往下捲 | 目前截圖被切掉 |
| 中 | 異常卡底部「我已處理，關閉這張」 | 主控台異常詳情捲到底 | 截圖沒拍到 |
| 低 | 系統設定 › 連線設定 | 系統設定第二分頁 | IP Host/Port、目錄設定、測試連線 |
| 低 | 機況助手（診斷模式） | 系統狀態 | 開著時 CF_READY 回未就緒 |
