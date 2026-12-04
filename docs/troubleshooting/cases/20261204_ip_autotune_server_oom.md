# 自動調參跑到一半服務消失 → autotune-server 第一段拼圖沒有上限，整機記憶體用盡被 OOM 砍掉

- 日期：2026-12-04　來源：現場（spark-02 調機）　機台：spark-02（上排 IP，調機用 autotune-server）
- 分類：ip　嚴重度：降級（調機中斷；生產檢測未停）
- 關鍵字：autotune-server、OOM、oom-killer、記憶體、MemoryMax、T320、第一段拼圖、候選爆量、flood

## 線上人員看到的（原話）
這次發生在調機、不在量產，**沒有線上人員原話**。操作面看到的是：`run_glass` 跑 T320 自動調參跑到一半，
autotune-server 不見了、等不到回應，整輪卡住。事後才知道是被核心砍掉，不是程式自己結束。

（往後若在量產發生，操作面會看到「調機頁一直轉、最後整輪 timeout」。）

## 證據
spark-02 核心 log（`journalctl -k`，2026-12-04 10:19:21）：

```
cfaoi_ip invoked oom-killer: gfp_mask=0x140dca(GFP_HIGHUSER_MOVABLE|__GFP_ZERO|__GFP_COMP),
  order=0, oom_score_adj=200
Mem-Info:
Node 0 active_anon:26658368kB inactive_anon:91789736kB ... pagetables:313632kB
Node 0 Normal free:191400kB min:182132kB low:308932kB managed:126899580kB
oom-kill:constraint=CONSTRAINT_NONE, nodemask=(null), cpuset=user.slice, mems_allowed=0,
  global_oom,
  task_memcg=/user.slice/user-1000.slice/user@1000.service/app.slice/cfaoi-autotune-8210.service,
  task=cfaoi_ip, pid=1116350, uid=1000
Out of memory: Killed process 1116350 (cfaoi_ip)
  total-vm:160511320kB  anon-rss:116779328kB  file-rss:22924kB  shmem-rss:654424kB
  pgtables:266452kB  oom_score_adj:200
oom_reaper: reaped process 1116350 (cfaoi_ip), now anon-rss:0kB
```

讀法（數字才是重點）：

- 被殺的是 **`cfaoi-autotune-8210.service` 底下的 `cfaoi_ip`**（調機用，執行檔在 `~/Addis/cf-aoi-at/ip/build/`），
  **不是** `cfaoi-ip-production.service`。
- **anon-rss 116,779,328 kB ≈ 111 GiB**（total-vm ≈ 153 GiB），而這台總記憶體 **121 GiB**
  → 幾乎把整台吃光才被殺，不是「稍微超出」。
- `global_oom` + `constraint=CONSTRAINT_NONE`：**整機記憶體用盡，沒有任何 cgroup 上限在擋**。
  `Node 0 Normal free:191400kB` 對 `min:182132kB`，剩下的可用頁已經掉到水位線上。
- 那個暫時性 unit 事後仍查得到，印證沒有上限：

```
$ systemctl --user show cfaoi-autotune-8210.service -p Result -p MemoryMax -p OOMScoreAdjust
Result=oom-kill
MemoryMax=infinity
OOMScoreAdjust=200
```

- 生產服務狀態：`cfaoi-ip-production.service` **active**、`NRestarts=2`。事後記憶體已回到
  used 6 GiB / free 115 GiB。

## 根因
`autotune-server` 的記憶體額度算錯，而且第一段沒有數量上限：

1. **快取上限（`--autotune-cache-gb`）只算影像的 bytes，沒算第一段拼圖**。`bytes_of()` 原本只累加
   `images` 裡每張 `im.gray.total()`，第一段產出的拼圖完全沒進帳。
2. **第一段改成 CPU 連通之後，每個 zone 的候選數沒有上限**。T320 這個產品（20 zone、pitch 42×30、
   雜訊大）一台的拼圖就能吃到幾十 GB。

兩件疊起來：程式以為自己還在額度內，實際 RSS 一路爬到 ~111 GiB，整機記憶體用盡 → 核心啟動 oom-killer。

**正式服務這次能活下來是靠 `oom_score_adj`，不是設計好的保護。** autotune 那支是使用者層服務、adj=200，
生產那支 adj 較低，所以核心挑中了 autotune。adj 只是「誰比較容易被挑中」的權重，不是隔離；如果當時
生產那支剛好更肥，被砍的就會是它，而那就是停線。

## 處置
1. **程式修正：commit `efe6aac`**（2026-12-04 10:35，已推上 `origin/main`）。IP / autotune-server 四項：
   - 第一段每 zone 候選數 > `CFAOI_STAGE1_MAX`（預設 20000）→ **不建拼圖、標 flood**。
   - **拼圖的 bytes 算進 `--autotune-cache-gb`**；額度在 GPU 鎖內計算（第一段一次只建一台），
     每建一個 zone 的拼圖前先扣額度，不夠就標 flood、這台放棄，回 `err + flood_zones`；
     超過上限時釋放最久沒用的其他資料夾。
   - 建第一段時逐張檢查 client 是否已斷線（`recv MSG_PEEK`），斷線即停，不再替已斷線的請求白算。
   - 第二段每批 8 張（投票 mask 與拼圖同大，整台一次全留會翻倍）。
   `run_glass` 那邊：服務回 `err` / `flood` → 該台判「重調」並註明「第一段候選爆量或拼圖超過記憶體額度」，
   **不中斷整輪**。
2. **啟動方式改掉（主控 2026-12-04 的規定）**：spark 上起 autotune-server 一律用

   ```
   systemd-run --user -p MemoryMax=40G -p OOMScoreAdjust=1000 ...
   ```

   使用者層暫時性 unit，不需要 sudo、不改系統 unit。`MemoryMax` 是硬牆（超過只砍這個服務，不會拖垮整機），
   `OOMScoreAdjust=1000` 則是萬一真的發生整機 OOM，確保被挑中的是這個實驗性服務。
3. **怎麼確認修好（spark-03 實測，MemoryMax 40G 生效）**：
   - TGT_PS IP01、03–12 冷跑 **174 s**（前段 73 s）：可用 8、略過 3、重調 0；`edge_fix` 0；**MemoryPeak 14.8 GB**。
   - T320 IP01–12 冷跑 **113 s**（前段 91 s）：正常結束；可用 1、略過 3、重調 8（全為第一段爆量）；
     **MemoryPeak 12.5 GB**。未修前（v13）同樣條件會頂到 40G 並卡到 timeout。
   - 也就是說：修正後峰值從「吃光 121 GiB」降到 **12.5 ~ 14.8 GB**，而且爆量的台改成「判重調」而不是把服務打死。

## 學到的 / 預防
- **程式內的記憶體額度，必須把所有大配置都算進去。** 這次漏的是第一段拼圖；額度算漏一項，等於沒有額度。
  改演算法（第一段改 CPU 連通）時要同時回頭檢查額度公式還涵不涵蓋新的配置。
- **任何「每個 zone 依缺陷候選數配置記憶體」的路徑都要有數量上限。** 缺陷候選數在雜訊大的產品上
  不是小數字，沒有上限就等於把記憶體用量交給面板品質決定。
- **以後在 spark 上起任何實驗性／調機用的常駐服務，一律 `MemoryMax=` 加 `OOMScoreAdjust=`。**
  程式層的自我節制會有漏算（這次就是），unit 層的硬牆才是最後一道。沒有上限的 `global_oom` 下，
  核心挑誰殺不受我們控制。
- **不要把「生產服務沒事」當成系統有保護。** 這次是 `oom_score_adj` 的相對值救了它，純屬運氣。
  要真的隔離，生產服務也該有自己的 `MemoryMax` 與較低的 `OOMScoreAdjust`
  —— **建議，待 Addis 決定**（2026-12-04 止尚未設定，也尚未動過任何 unit）。
- 判斷手法：服務「無聲消失」先查 `journalctl -k | grep -i oom`，再看 `systemctl show <unit> -p Result`
  （`Result=oom-kill` 就是鐵證），不要只看程式自己的 log——被 SIGKILL 的行程不會留下遺言。

## 相關
- 同日容量案例：`20261204_gpu_capacity_projection_vs_measured.md`（每張時間與節拍餘裕，另一條線）
- 修正 commit：`efe6aac`（基底 `48702af`）
