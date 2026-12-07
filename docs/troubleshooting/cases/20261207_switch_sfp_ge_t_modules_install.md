# 5945 右排插 14 顆 SFP→1G 電口轉接器 → 13 顆認得、WGE1/0/36 那顆「型別與埠設定不符」讀不到

- 日期：2026-12-07　來源：實驗室（上排相機網，接相機前先插轉接器）　機台：交換機 SW1（HPE 5945 借用機），經 UpGrab console `/dev/ttyUSB0`
- 分類：switch　嚴重度：提示（尚未接相機；36 埠那顆若不處理，插在那孔的相機會連不上）→ **已處置：壞模組拔除、36 埠確認正常**
- 關鍵字：SFP-GE-T、1000_BASE_SX_SFP、UNKNOWN_SFP_PLUS、CFG_ERR、Transceiver type and port configuration mismatched、PHONY_MODULE、not a supported transceiver、轉接器、電口模組、燒焦味、模組對調

## 線上人員看到的（原話）
> 我剛剛插了14個轉接器進去(sfg->1g)

> 目前此機台狀況？我有聞到燒焦味（同日稍後；當時已插 16 顆，多了 47、48 埠）

## 證據
指令（唯讀）：`display interface brief`、`display transceiver interface`、`display logbuffer reverse size 60`。

| 埠（右排） | 交換機認成 | 廠牌 / 料號 | 狀態 |
|---|---|---|---|
| WGE1/0/33–35、37–39、41–46（12 顆） | `1000_BASE_SX_SFP`（LC、850nm 光纖） | OEM / `SFP-GE-T` | 認得；跳 `PHONY_MODULE`（非原廠警告） |
| WGE1/0/40 | `1000_BASE_T_AN_SFP`（RJ45） | HPE H3C 原廠 | 認得，無警告 |
| **WGE1/0/36** | **`UNKNOWN_SFP_PLUS`** | 讀不到 | **`OPTMOD/3/CFG_ERR: Transceiver type and port configuration mismatched!`**，`display transceiver` 回 `Reading information from the transceiver failed.` |

- 14 個埠全部 `DOWN`（當下還沒接相機線，屬正常）。左排 1–24、47–56 沒有模組。
- 35 埠那顆插了兩次（MODULE_IN → MODULE_OUT → MODULE_IN），第二次正常。
- 交換機時鐘停在 2001 年（log 時間 `Jan 26 22:13 2001` ≈ 實際 2026-12-07 插模組的時間）。

### 聞到焦味後的追查（2026-12-07 約 16:20–16:35，全部唯讀）
| 查什麼 | 結果 |
|---|---|
| UpGrab `sensors` / kernel log 3 小時 | CPU 33–38°C、ConnectX-5 65°C（crit 105）；無 thermal/MCE/AER |
| SW1 `display environment` | hotspot 1–6 = 31/38/30/40/49/30°C，全低於 Warning（68/75/80/88/125） |
| SW1 `display fan` / `display power` | 5 風扇 Normal（Port-to-power 進風）；2 電源 Normal；14 顆時 131 W → 16 顆 133 W（約 1 W/顆） |
| SW1 `display transceiver diagnosis interface` | OEM `SFP-GE-T` 全回 `does not support this function` → **模組溫度看不到**（交換機也不會因模組過熱告警） |
| 兩台 Spark | 未查（SSH 帳號不對，換帳號被權限擋下） |

### 36 埠模組對調（證明是模組壞、不是埠壞）
1. 拔掉 36 埠那顆 → log `MODULE_OUT: WGE1/0/36: Transceiver absent`（交換機時鐘 22:37:42）。耗電仍 133 W（拔前拔後看不出差，讀數解析度約 1 W）。
2. 把 40 埠的 HPE 原廠 `1000_BASE_T_AN_SFP` 拔到 36 埠（通電熱插拔）→ log `MODULE_IN: WGE1/0/36: The transceiver is 1000_BASE_T_AN_SFP`（22:40:46），`display transceiver interface WGE1/0/36` 讀得到型別、廠牌 HPE H3C，**無 CFG_ERR**。40 埠留空。
3. 溫度前後不變（30–48°C）。

## 根因
- 36 埠：**已確認是那顆 OEM 轉接器壞**（原廠模組插同一埠正常讀到，所以埠沒問題）。壞法是 EEPROM 讀不到，交換機當成 `UNKNOWN_SFP_PLUS`，與 1G 埠設定不符而跳 `CFG_ERR`；是 EEPROM 壞、接觸不良或混到 10G 模組，未拆驗。
- 焦味：**來源未確認**。系統讀得到的部分（UpGrab、交換機溫度／風扇／電源）全正常；壞模組拔掉前後耗電看不出變化，不像嚴重短路。焦味是否來自這顆、之後有沒有散，待現場回報。
- 其他 12 顆 OEM `SFP-GE-T` 本體是 RJ45 電口，但 EEPROM 寫成 1000BASE-SX 光纖——便宜 OEM 模組常見寫法，交換機照 EEPROM 顯示。`PHONY_MODULE` 只是「非原廠」警告，不影響動作；能否真的 link up 要接相機後才知道。

## 處置
1. 2026-12-07 已處置：壞模組拔除、貼標籤隔離（不再使用）；原廠模組現在 36 埠、40 埠空著，等新模組補上。
2. 確認方式：`display transceiver interface Twenty-FiveGigE1/0/36` 讀得到型別 ✓（已確認）；接相機後 `display interface brief` 該埠 `UP 1G`（待接相機）。
3. 未結：焦味來源；兩台 Spark 溫度未查；新模組補進 40 埠後再跑一次 `display transceiver interface`。

## 學到的 / 預防
- 插完轉接器先跑 `display transceiver interface`，找 `absent` 以外的 `Reading ... failed` / `UNKNOWN_SFP_PLUS`，再看 log 的 `CFG_ERR`。
- 交換機把 OEM 電口模組顯示成「SX 光纖」是正常，別誤判成插錯模組；真正要抓的是 `CFG_ERR`。
- 待補：接相機後記錄這批 OEM `SFP-GE-T` 能否穩定 link up 1G（電口 SFP 被當光纖時，自動協商偶爾會有問題）。
- 判斷「模組壞還是埠壞」：拿一顆已知好的模組（最好是原廠）插到可疑埠；讀得到 = 原模組壞，讀不到 = 埠壞。SFP 可通電熱插拔，不用關交換機。
- OEM 電口模組不回報溫度，交換機看不到它們有多熱：插很多顆、接上流量後要靠手摸（中間那幾顆最熱）。聞到焦味時，交換機溫度正常**不代表**模組沒事。
- 這批轉接器只用在實驗室的 5945 借用機；正式機 SN2201 預計直接接相機（原生 RJ45 電口規格待確認）。
