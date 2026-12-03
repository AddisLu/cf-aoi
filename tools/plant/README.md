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

## 限制

- `plan` 只印出要做的事，**還不會真的動手**。各層原本的工具都能做，先維持手動確認。
- 交換器走 USB console，**序列埠同時只能一個程式用**；跑之前確認沒有別的工具開著。
- 相機層要在相機接著的那台主機上跑（GVCP 是廣播）。

## 測試

```bash
python3 tools/plant/test_offline.py     # 27 項，不碰任何硬體
```
