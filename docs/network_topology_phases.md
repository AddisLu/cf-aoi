# 網路拓樸兩階段（SN2201 到貨前／後）

> 來源：Addis 2026-12-03 口述定案。機器只剩 **UpGrab** 與 **DownGrab**（damac 已退場）。
> 機器可讀版本在 [tools/plant/plant.json](../tools/plant/plant.json) 的 `topology` 段，
> `plantctl check --layer switch` 只檢查 `active_phase` 那幾台交換器。

## 階段一：interim（現在，SN2201 未到貨）

只有一台 **HPE FlexFabric 5945（48 埠，廠商借用機）**，上下排共用：

```
上排相機（為主）──┐
一部分下排相機 ──┴─→ HPE 5945 ─┬─ HGE1/0/25 → UpGrab   ─100G→ spark-02
                                └─ HGE1/0/27 → DownGrab ─100G→ spark-03

                                    spark-02 ──直連── spark-03
```

- 兩台 Grab 的 100G 都接到**同一台** 5945，再各自以 100G 直連自己的 DGX Spark。
- 下排相機只有**一部分**掛得上去（埠數與上排共用）。
- **調機另走一條路**：不經交換器，用 DownGrab 自己的 **9 個 1G 埠**（見下）。

## 階段二：target（SN2201 到貨後）

上下排各自獨立，不再共用交換器：

```
上排相機 → SN2201-UP   → UpGrab   ─100G→ spark-02
下排相機 → SN2201-DOWN → DownGrab ─100G→ spark-03

                spark-02 ──直連── spark-03
```

切換時要做的事：

1. 實作 `tools/plant/drivers.py` 的 `Sn2201Driver`（連線方式從 console 改 ssh、指令改 NVUE `nv set`）
2. `plant.json` 的 `topology.active_phase` 改成 `target`
3. 兩台 SN2201 的 `ports` 段補上實際埠位
4. 5945 退場前把借用機設定還原（見 [troubleshooting_線上異常處理.md](troubleshooting_線上異常處理.md)）

上層程式不用改——`plantctl` 只認驅動介面，不認型號。

## 兩台 Spark 的直連線（兩個階段都在）

**不是跑貨用的。** 非跑貨時間在兩台 Spark 載入 **vLLM**，併成離線 AI agent（FAB 無對外網路，
模型與相依全部本地）。

- 線路：`192.168.177.12 ↔ .13`、`192.168.178.12 ↔ .13`（MTU 9000，各自 port1）
- 大模型佔 Spark 約 80% 統一記憶體，**與生產互斥**；開著時 `CF_READY` 不會就緒
  （運作模式見 [CLAUDE.md](CLAUDE.md) §2、[commercial_deploy_plan.md](commercial_deploy_plan.md) §8）

## 調機站：DownGrab 的 9 個 1G 相機埠

55 台相機（CCD01–55）都在 DownGrab 確認，一次最多同時掛 9 台。**不經交換器，一台相機一個埠、
一個 /24**，所以同一批相機彼此不會撞 IP、也不會和產線網段打架。

| 槽 | 網卡 | 晶片 | 網段 |
|---|---|---|---|
| 1–4 | `enp2s0f0`–`enp2s0f3` | Intel I350（4-port PoE 卡） | 192.168.6 / 7 / 8 / 9 |
| 5–6 | `enp7s0`、`enp9s0` | Intel 82574L（2-port PoE 卡） | 192.168.11 / 5 |
| 7–9 | `enp11s0`–`enp13s0` | Intel I226-LM（內建） | 192.168.12 / 13 / 14 |

主機端一律 `.200`，MTU 9000、RX ring 4096、`coalesce-rx-usecs 84`（數值來自
`PylonGigEConfigurator auto-opt` 建議，6 相機實測 0 失敗，見
[6cam_setup_runbook.md](6cam_setup_runbook.md) §9）。

- **跳過 192.168.10.x**：那是控制網。
- ⚠️ **第 6 槽的 192.168.5.x 和上排相機網重疊**。兩台 Grab 同時掛在 5945 上時會撞，
  2026-12-03 已經咬過一次（[ARP flux 案例](troubleshooting/cases/20261203_host_arp_flux_blocks_camera_ip.md)）。
  目前以 DownGrab 的 `arp_ignore=1` 壓住，**治標**；IP 總表定案時應把這一槽挪開。
- ⚠️ **第 1 槽的 192.168.6.x 和下排 RDMA 的規劃網段重疊**（原訂 Grab `.2` ↔ spark-03 `.1`）。
  同一台主機不能有兩個介面在同網段，兩者必須挑一邊改。

調機時相機的身分以 **DeviceUserID（CCDnn）** 為準，IP 只是當下那個槽的插座——
操作員看的永遠是 CCD 編號，不是 IP。
