# plantctl — Switch / Grab / Camera 三層網路設定對帳

IP 會因為驗證、跑貨、損壞、更換一直變。變本身沒問題，**問題是同一組資訊散在四個地方**：
相機裡的 persistent IP、主機的 nmcli 設定、交換器的埠設定、文件裡的表。
改了其中一個，沒人知道其他三個還對不對。

這支工具不取代任何現有工具，它做的是**對帳**：一份宣告檔說「應該長怎樣」，
工具去現場掃「實際長怎樣」，把不一致列出來。

## 它跟現有工具的關係

| 層 | 誰來改 | plantctl 做什麼 |
|---|---|---|
| **Camera** | `tools/cam_align/cam_align.py`、桌面「多模組一鍵取像」 | 讀它們寫的 CSV 當宣告，再 GVCP 掃現場比對 |
| **Grab** | `tools/hw_manager`、`nmcli` | 比對網卡位址 / MTU / link |
| **Switch** | （原本沒有）| 讀埠況與描述比對；驅動可抽換 |

光學人員照常用「多模組一鍵取像」調機，不改工作流程。那支工具每次都會寫出
`~/桌面/多模組一鍵取像/CCD_IP設定紀錄/CCD_IP紀錄_最新.csv`，裡面已經有相機與網口兩層的
完整狀態 —— **相機段從那份 CSV 匯入，不手打**。

## 用法

```bash
python3 tools/plant/plantctl.py lint                    # 只檢查宣告檔，離線
python3 tools/plant/plantctl.py show  --layer camera    # 只看實際狀態
python3 tools/plant/plantctl.py check                   # 三層一起對帳
python3 tools/plant/plantctl.py check --layer switch
python3 tools/plant/plantctl.py plan                    # 列出要怎麼改，只印不做

# 光學人員調完機之後，把結果收進宣告檔
python3 tools/plant/plantctl.py import-csv --host DownGrab --write
```

`check` 有不一致時回傳碼是 1，可以直接塞進驗收腳本。

## 宣告檔

`plant.json` **有版控** —— 它是兩台 Grab 共用的「應該長怎樣」，放在本機就失去意義了
（和不版控的 `cam_config.json` / `cam_map.json` 不同，那兩個是機器本地值）。
`plant.example.json` 只是範本。三段：

- `switches` — 每台交換器的 `driver`（`comware` / `sn2201`）、console、各埠該有的描述與設定
- `hosts` — 每台 Grab 的網卡：`use`（camera / rdma / control）、`addrs`、`mtu`、接到哪個交換器埠。
  不是本機的主機加一行 `"ssh": "user@192.168.4.3"` 就能一起對帳
- `cameras` — **依 profile 分組**。`bench-module` 是光學人員調模組時的暫時編址，
  `production` 是上線後的 CCD 編址。換階段用 `--profile` 切，不是去改每一台

CCDnn 的慣例位址（`docs/CLAUDE.md` §2）內建：raL8192 → `192.168.5.nn`、iPORT → `192.168.4.nn`。
相機 `id` 不是 CCDnn 格式（例 `M6_1`）就不套慣例，照宣告檔寫的 `ip` 走。

宣告檔本身的檢查會擋下這些：同一台主機兩張網卡撞網段、MAC/IP/編號重複、
`link.host` 或 `uplink.switch` 指到不存在的東西、MTU 超出範圍、MAC 格式錯。

## 換交換器

`drivers.py` 一個 class 一個型號。現在實驗室是廠商借用的 HPE 5945（Comware，走 console）；
SN2201 到貨後在 `Sn2201Driver` 補上連線與指令即可，`plantctl` 和宣告檔都不用改
（只要把 `plant.json` 的 `driver` 從 `comware` 改成 `sn2201`）。

## 接線對帳與自動設定（2026-12-06）

目標：人員只接線、確認 Power 燈亮，其餘由系統判斷並設定回生產狀態。
情境、人員動作、判斷依據、驗證方式見 [docs/runbook/接線錯誤與換硬體自動設定.md](../../docs/runbook/接線錯誤與換硬體自動設定.md)。

```bash
python3 tools/plant/plantctl.py check --layer wiring [--json]          # 誰接誰：一句話結論
python3 tools/plant/plantctl.py plan  --fix wiring  [--json]           # 每個情境的 A（改線）/ B（軟體配合）
python3 tools/plant/plantctl.py apply --fix wiring  [--dry-run] [--json]                 # 預設就是 dry-run
python3 tools/plant/plantctl.py apply --fix wiring  --yes [--allow-production] [--finding <id>|--ccd CCDnn] --json
python3 tools/plant/plantctl.py detect-changes [--json] [--learn [--yes]]                # 換硬體
python3 tools/plant/plantctl.py apply --fix new_camera [--ccd CCDnn] --yes --allow-production --json
# 離線 / 預演：觀測可以存檔、重放
python3 tools/plant/plantctl.py check --layer wiring --save-obs /tmp/obs.json
python3 tools/plant/simulate.py rdma_swap > /tmp/obs.json      # 造假觀測（情境見 simulate.py scenario()）
python3 tools/plant/plantctl.py check --layer wiring --obs /tmp/obs.json
```

| 檔案 | 做什麼 |
|---|---|
| `wiring.py` | 蒐集觀測（交換機 MAC 表、各主機 `ip -j addr` + arping / ping6 ff02::1 後的 `ip -j neigh`、CAMNET 相機）+ 純函式分析 |
| `fixplan.py` | 情境 → A / B 修法，每步標動作等級 |
| `applier.py` | 執行 B（只呼叫既有工具），逐步驗證、失敗還原、寫紀錄 |
| `hwchange.py` | 換硬體偵測與復原 plan |
| `simulate.py` | 由宣告檔造假觀測（離線測試 / 下週模擬預演） |

觀測來源（每台主機依序試）：本機 → `ssh` 欄位 → 節點代理 `agent` 欄位（NETINFO，只有網卡、沒有鄰居表）。
直連線（Grab↔Spark、Spark↔Spark、控制網）沒有交換機可問，靠「arping 對端可能的位址 → 讀 neigh 的 MAC →
MAC 是哪台主機哪張網卡」認對端；arping 不受網段限制，線對調時兩端位址不在同網段也認得出來。
任一端看得到就夠（例：DownGrab 連不到時，只靠 UpGrab 這一端也能判 100G 對調）。

宣告檔為此新增的欄位：`nic.peer = {host, iface}`（直連對端，lint 檢查雙向對稱）、`nic.mac`、
`host.agent` / `host.grab`（代理 8300 / Grab 8100）、`host.camera_kinds`（這台取像程式收哪種相機）、
`camera.link.port`（沒寫 = 任一埠都可）、`camera.link.zone`（只宣告區、不宣告孔）、`switch.serial`、`switch.row_host` / `switch.port_groups`（有 `host` = 埠屬哪一排；有 `id` = 分區，見下）。

**交換機分區（`switch.port_groups[]` 有 `id` 的組）**：`{id, label, short?, ports[], use}`，`use` = `camera` / `uplink100g` / `spare`。
5945（SW1）：`left` 左邊小孔 WGE1/0/1–24（spare）、`mid` 中間大孔 HGE1/0/25–32（uplink100g；UpGrab 25、DownGrab 27）、`right` 右邊小孔 WGE1/0/33–56（camera）。
比對規則（Addis 2026-12-06「右邊 1G 隨便插」）：交換機有分區時**以區為準**——相機在宣告的那一區任一孔都對（靠 CCD 名稱 / MAC 認相機）；宣告了孔但換到同區別孔 → `cameras[].moved=true` + `note`「CCD05 在右邊換了孔」，**不算 finding、plan / apply 不產生動作**；插到別區或別台交換機 → `cam_wrong_zone`（只能改線，A：改插正確區任一空孔）。相機宣告區的順序：`link.zone` → `link.port` 所在的區 → 這台交換機唯一的相機區。交換機沒分區 → 照舊逐埠比（`cam_port_moved`）。
lint 檢查：分區 id 重複 / 埠重疊 / 缺 label / use 寫錯；`link.zone` 不存在、不是相機區、沒寫 `link.switch`、`link.port` 不在 `link.zone` 裡；只寫 `link.port` 而那孔在非相機區。
Spark 兩台與 Control 也列進 `hosts`（`role: ip` / `control`；Control `collect: false` 只用來認控制網對端）。

### 接線對帳 JSON（`check --layer wiring --json`）

頂層欄位**以 Control 的 `control/src/Services/WiringReport.cs` 檔頭為準**（代理外層 `{rc, args, result}`，下面是 `result`）：

| 欄位 | 型別 | 說明 |
|---|---|---|
| `ok` | bool | 接線與硬體全部一致 |
| `summary` | string | 一句話（只有一項時就是那一項的結論，例「CCD12 插在 WGE1/0/33，宣告在 /35」） |
| `links[]` | `{grab, grab_label, expected_peer, expected_label, actual_peer, actual_label, ok}` | **只放 Grab↔Spark 100G**；peer = 主機名（`spark-02`）。對調時兩條互為對方的 `expected_peer`（Control 畫紅色交叉）。沒 link → `actual_peer` 空字串 |
| `cameras[]` | `{ccd, switch, expected_port, actual_port, ok, zone_expected, zone_actual, moved, note, actual_switch, fix_a}` | 接交換機的相機；沒宣告埠的 `expected_port` 空字串。`zone_*` = 分區 label（交換機沒分區 → 空字串）；`moved=true` = 同區換了孔（`ok=true`、`note` 一句話、不用處理）；`actual_switch` = 實際所在交換機；`fix_a` = 插錯區時「改插右邊小孔任一空孔」 |
| `switch_ports` | `{switch, ports[]}` | 第一台（目前階段）交換機上出現過的相機埠，照埠號排序 |
| `switch_zones[]` | `{switch, id, label, short, use, ports[], cameras_present[]}` | 目前階段每台有分區的交換機、每一區（Control 畫左 / 中 / 右三區）；`cameras_present` = 現在插在這區的宣告相機 |
| `changes[]` | `{ccd, kind, old_serial, new_serial}` | **只放相機 / iPORT**；`kind` = `serial_changed`（`check` 只會出這個）/ `new` / `missing`（後兩者只有 `detect-changes` 出） |
| `can_auto_fix` | bool | 有結論、而且每一項都有 B 方案 →「自動設定好」可按 |
| `teach_steps[]` | `{text, from_port, to_port}` | A 方案教學，一步一條線（沒有圖，`image_png_base64` 不給） |

另外附完整資料（Control 不用、plan / apply / 人看的摘要用）：

| 欄位 | 說明 |
|---|---|
| `connections[]` | 每條宣告有另一頭的線：`{a:{host,iface}, b_expected:{host,iface}\|{switch,port}, b_actual, status: ok/swapped/moved/down/unknown, use}`，含 Spark↔Spark、控制網、Grab 上行 |
| `port_grid[]` | `{switch, port, expected, actual, status: ok/moved/down/unexpected/unknown}`（expected / actual 是 `CCD12` 或 `UpGrab/enp1s0f1np1`） |
| `findings[]` | `{id, kind, kind_label, summary, subjects, data, fix_a_steps[], teach_steps[], fix_b_available, fix_b_reason, level, level_label}`；`cam_wrong_zone` 另有 `fix_a`（一句話） |
| `notes[]` | 同區換孔的說明（不是 finding）：`["CCD05 在右邊換了孔"]` |
| `hardware[]` | 換過的硬體（含網卡 / 交換機）：`{kind: camera/iport/nic/switch, id, change, old_serial, new_serial, …}`；網卡的「序號」是 MAC |

`findings[].kind`：`rdma_swapped` / `grab_ports_swapped` / `control_wrong_port` / `spark_link_swapped` / `nic_swapped` /
`p2p_wrong_port` / `cam_port_moved`（交換機沒分區才有）/ `cam_wrong_row` / `cam_wrong_zone` / `cam_nic_moved` / `cam_missing` / `link_down` / `host_unreachable` /
`uplink_port_moved` / `uplink_wrong_switch`。`id` = `<kind>:<主體>`（例 `cam_port_moved:CCD12`），可給 `apply --finding`。

`level`（B 方案裡最高的動作等級；B 不可行 = `forbidden`）：`readonly` 唯讀 / `reversible` 可還原 / `production` 影響生產 / `forbidden` 禁止。

`check --layer wiring` 有任何結論或換過的硬體 → 回傳碼 1。

### `plan --fix wiring --json`

`{ok, summary, can_auto_fix, teach_steps, plans[]}`；每個 plan：
`{id, kind, summary, fix_a:{steps[], teach_steps[]}, fix_b:{available, reason, level, level_label, manual_steps, steps[]}}`，
B 的每步：`{desc, level, level_label, action:{type,…}, verify[], undo, manual}`。`manual=true` 的步驟 apply 不執行（沒有既有工具可做）。

### `apply … --json`

Control 格式 `{ok, rolled_back, message, verify:{ok, note}}`，另附 `dry_run`、`plant_written`、`manual_pending[]`、
`items[]`（每個情境的每一步結果與驗證）。

- 預設 dry-run；`--yes` 才執行；B 含「影響生產」步驟另要 `--allow-production`（沒加 → 該項 `blocked`，什麼都不動）。
- 動作只走既有工具：代理 `NETSET`（set apply=true → 驗證 → `confirm`；驗證沒過 → `rollback`）、`ROUTES`、`SERVICE`、`CAMNET`；
  `grab/build/cam_provision` / `iport_provision`、`tools/cam_align/gvcp_setip.py`；Grab 8100 `SET_CAM_PARAMS` / `SET_CAM_MAP`；plant.json。
- 每步驗證：link（carrier）、`ping -I`、MTU（`ping -M do -s <MTU-28>`，9000 → 8972）、RDMA（`rdma link show` 該 netdev `state ACTIVE`）、
  相機列舉（CAMNET）。失敗 → 該步還原，前面完成的步驟照相反順序還原，`rolled_back=true`。
- 宣告檔延到最後一起寫（寫前 lint、留 `plant.json.bak`）。
- 紀錄：每次 `--yes` 都寫一行 JSON 到 `~/cfaoi_output/plant_apply_log.jsonl`（`--log` 或環境變數 `PLANT_APPLY_LOG` 可改）：
  時間、每個情境、修法、每步結果、驗證結果、是否寫了宣告檔。
- `verify.note` 列的是上述網路 / 相機驗證；**沒有取像確認**（Control 的「完成後自動取一張影像確認」要另接）。

### `detect-changes --json`

`{changes[], hardware[], plans[], learn[], learn_written}`；`changes[]` 同上（Control 格式）。
宣告檔沒填 MAC / 序號的偵測不到「換過」→ 一切正常時跑一次 `detect-changes --learn --yes` 補基準。

## 限制

- 三層 `plan`（`--layer` 非 wiring）只印出要做的事，**不會動手**；接線的 B 方案才有 `apply`。
- 交換器走 USB console，**序列埠同時只能一個程式用**；跑之前確認沒有別的工具開著。
- 相機層要在相機接著的那台主機上跑（GVCP 是廣播）。

## 測試

```bash
python3 tools/plant/test_offline.py     # 124 項（原 27 + 接線 / 修法 / 套用 / 換硬體 97），不碰任何硬體
```
