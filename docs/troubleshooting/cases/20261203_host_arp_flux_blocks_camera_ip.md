# UpGrab 重開後相機網位址 192.168.5.200 套不上去 → DownGrab 的 ARP flux 讓衝突偵測誤判成撞號

- 日期：2026-12-03　來源：兩台 Grab 改名後重開驗收　機台：UpGrab（原 user-IMB-M47）+ DownGrab（ConnectX-6 Dx）+ HPE 5945
- 分類：host / 網路　嚴重度：高（上排 37 台相機要用的位址直接消失；當下相機未接線才沒釀成停機）
- 關鍵字：arp_ignore、arp_announce、ARP flux、ACD、address conflict detection、already in use、NetworkManager、多網卡、192.168.5.200、169.254.0.200

## 線上人員看到的（原話）
> 重開回來了，確認一下兩台的狀況

## 現象

UpGrab 重開後 `enp1s0f1np1` 只剩一個位址，少了兩個：

```
enp1s0f1np1  UP  192.168.4.2/24
                 ↑ 宣告應為 169.254.0.200/16 + 192.168.4.2/24 + 192.168.5.200/24
```

`192.168.5.200` 正是上排 37 台 Basler（CCD01–37）要對話的位址。nmcli 的連線設定
`cfaoi-cam` 三個位址都還在，所以**不是設定掉了，是套用被拒絕**。

## 證據

```
device (enp1s0f1np1): IP address 192.168.5.200 cannot be configured
  because it is already in use in the network by host A4:EF:0C:63:C6:E9
device (enp1s0f1np1): IP address 169.254.0.200 cannot be configured
  because it is already in use in the network by host A4:EF:0C:63:C6:E9
```

每 30 秒重試一次、每次都失敗。`a4:ef:0c:63:c6:e9` = **DownGrab 的 100G 埠 `enp1s0f1np1`**（接 5945 的 `HGE1/0/27`）。

從 UpGrab 確認確實有人應答：

```
192.168.5.200  lladdr a4:ef:0c:63:c6:e9 REACHABLE
169.254.0.200  lladdr a4:ef:0c:63:c6:e9 REACHABLE
```

但 DownGrab 上那兩個位址**不在 100G 埠上**，而在 `enp9s0`（直連模組相機 M6_3 的 1G 口）：

```
enp9s0       UP  169.254.0.200/16 192.168.5.200/24
enp1s0f1np1  UP  192.168.4.3/24
```

## 原因

Linux 預設 `arp_ignore=0`：**只要位址設在本機任何一張網卡上，就會從任何介面回應該位址的 ARP 查詢**
（ARP flux）。DownGrab 同時接 6 條模組相機直連和一條 100G 進交換機，於是它替 `enp9s0` 的位址
在 100G 埠上應答；UpGrab 的位址衝突偵測（ACD）收到應答，判定撞號，拒絕套用。

根因是**網段規劃重疊**：`192.168.5.x` 同時是上排相機網、和 DownGrab 模組測試台的其中一段。
兩台各自獨立時沒事，2026-12-03 把 DownGrab 接上 5945 `port 27` 後兩台進了同一個 L2 就會撞。

**為什麼拖到重開才爆**：UpGrab 的位址是接線之前就設好的，ACD 不會對已設好的位址回頭重驗；
一重開重新套用才跑 ACD。所以「接線當下一切正常」不代表沒問題——這類衝突會潛伏到下次重開。

## 處置

DownGrab 加 `/etc/sysctl.d/91-cfaoi-arp.conf`：

```
net.ipv4.conf.all.arp_ignore = 1      # 只回應目標位址設在收封包那張網卡上的 ARP
net.ipv4.conf.all.arp_announce = 2    # 送 ARP 時挑和目標同網段的來源位址
```

`sudo sysctl --system` 後 UpGrab 的 NetworkManager 下一輪重試就成功，不必重開、不必動相機。

驗證：

| 項目 | 結果 |
|---|---|
| UpGrab `enp1s0f1np1` | `169.254.0.200/16 192.168.4.2/24 192.168.5.200/24` 三個都回來 |
| NM 衝突警告 | 最後一次 11:05:36；之後 60 秒內 0 次（重試週期 30 秒，兩輪都乾淨） |
| DownGrab 7 個網口位址 | 不受影響 |
| DownGrab 6 台模組相機 | `plantctl check --layer camera` 全數相符 |

## 教訓

1. **多網卡主機一律要設 `arp_ignore=1` / `arp_announce=2`**，不只這台。Grab 機天生多網卡
   （相機網 × N、RDMA、控制網、辦公網），預設值遲早會咬人。考慮併進 `90-cfaoi.conf` 或 bootstrap。
2. **「接線當下正常」不等於沒問題**：ACD 只在套用位址時跑，衝突會潛伏到下次重開。改完接線應該
   主動重跑一次 `nmcli con up`，或至少跑 `plantctl check` 比對宣告。
3. 這個問題是 `tools/plant` 的 `check` 第一次實戰抓到的——宣告檔寫了三個位址、實際只有一個，
   一行就看出來。沒有對帳工具的話，要等到相機抓不到圖才會發現。
4. 治標而非治本：根因是 `192.168.5.x` 網段重疊。IP 總表定案時下排模組測試台應該避開上排相機網段。
