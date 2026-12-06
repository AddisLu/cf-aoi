# 下載不到 / 沒有官方圖的項目（2026-12-06）

規則：只用一般 curl 從原廠官網下載，不偽造 User-Agent、不繞過 403 或登入。下面這些拿不到，手冊那一頁改用官方手冊圖或繼續用線稿。

| 項目 | 試過的網址 | 結果 | 手冊怎麼處理 |
|---|---|---|---|
| Basler racer raL8192-12gm 產品頁照片 | https://www.baslerweb.com/en/shop/ral8192-12gm/ 、/de/produkte/…/ral8192-12gm/ 、/cn/products/…/racer/ | **HTTP 403** | 改用 Basler 官方手冊 PDF（assets-ctf.baslerweb.com，AW00118308）Fig. 16 的圖（見 SOURCES.md） |
| Basler L800k / L803k 產品頁照片 | baslerweb.com（同上網域） | **HTTP 403**（同網域） | 改用 Basler 官方手冊 PDF Figure 2-1 的圖 |
| Intel I350-T4（PCIe 四埠卡）照片 | https://www.intel.com/content/www/us/en/products/sku/84805/intel-ethernet-server-adapter-i350t4v2/specifications.html 、…/i350-server-adapters.html | 頁面可下載，但**只有 OCP 3.0 版（i350-t4-for-ocp-3-adapter.png）**，外觀和 PCIe 卡不同；PCIe 版沒有圖 | 不放（放錯外觀會誤導）；下 Grab 的 PoE 網卡也不是 Intel 原廠卡 → 繼續用線稿（hw_grab_down）＋待現場照片 |
| Intel 82574L 實體卡照片 | dl_manuals 只有晶片規格頁；82574L 是晶片，現場 2 孔 PoE 卡不是 Intel 原廠卡 | 沒有對應的官方卡照片 | 略過，繼續用線稿 |
| HPE X120 1G SFP RJ45 T（JD089B）模組照片 | https://buy.hpe.com/us/en/p/jd089b | 頁面顯示 missing_product（沒有產品圖） | 改用 NVIDIA MC3208411-T 1G SFP RJ45 模組產品簡介的官方照片當通用示意 |
| NVIDIA ConnectX-5 / ConnectX-6 Dx 產品照片 | networking-docs.nvidia.com（connectx5enhw / connectx6dxhw） | 文件站只有機構圖（擋板圖），沒有照片 | 用官方擋板機構圖（Dual-port Tall Bracket）加註解 |
| MCP1600 DAC 文件站圖片 | https://docs.nvidia.com/networking/download/attachments/58765169/image2021-9-19_15-22-52.png | **HTTP 404** | 改用 network.nvidia.com 產品簡介 PDF 內嵌的官方照片 |
| HPE 5945 背面官方安裝手冊圖 | （上一版已記錄：安裝手冊網站擋自動下載） | 擋 | 改用 HPE 官網 S3K87A 產品頁的背面產品圖（可下載） |
| Control 電腦 | 機型未盤點 | — | 繼續用示意線稿，等現場照片 |
