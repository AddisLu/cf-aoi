using System;
using System.Linq;
using System.Text.Json.Nodes;
using CfAoiControl.Models;

namespace CfAoiControl.Services;

/// <summary>
/// 機台狀況截圖用示範資料（--snapshot <dir> --snapshot-only health）：直接餵 HealthService，不連任何主機。
/// 三種情境：green（全部正常）、yellow（有注意）、red（有異常）。資料格式與 cfaoi_health.py 回傳一致。
/// </summary>
public static class HealthSnapshotDemo
{
    static JsonObject It(string id, string cat, string label, object? value, string unit, string level, string why = "",
                         double? warn = null, double? crit = null)
        => new() { ["id"] = id, ["cat"] = cat, ["label"] = label, ["value"] = JsonValue.Create(value), ["unit"] = unit,
                   ["level"] = level, ["why"] = why, ["warn"] = warn, ["crit"] = crit };

    static JsonArray HostItems(AgentConfig a, string scenario)
    {
        bool ip = a.Role == "ip";
        var arr = new JsonArray
        {
            It("temp:coretemp:cpu", "主機", "CPU 溫度（coretemp Package id 0）", ip ? 58.0 : 52.0, "°C", "ok", "", 85, 95),
            It("temp:nct6798:mb", "主機", "主機板溫度（nct6798 SYSTIN）", 41.0, "°C", "ok", "", 90, 105),
            It("fan:nct6798:1", "主機", "風扇（nct6798 fan1）", 1180.0, "rpm", "ok", "", 300, 0),
            It("mem", "主機", "可用記憶體", ip ? 71.0 : 83.0, "%", "ok", "", 15, 5),
            It("uptime", "主機", "開機時間", 6.4 * 86400, "s", "ok"),
            It("time", "主機", "時間同步", 0.004, "s", "ok", "chrony"),
            It("disk:/", "儲存", "系統碟（/，1000 GB）", 41.0, "%", "ok", "", 85, 95),
            It("nvme:nvme0", "儲存", "硬碟健康 nvme0", 3.0, "%", "ok", "溫度 44°C、媒體錯誤 0", 80, 95),
            It("nic:enp1s0f0", "網路", "網卡 enp1s0f0", "100000 Mb/s", "", "ok"),
            It("rdma:mlx5_0/1", "網路", "RDMA mlx5_0/1", "ACTIVE", "", "ok"),
            ip ? It("svc:ip", "服務", "IP 檢測服務", 1.0, "", "ok", "IP01 運作中")
               : It("svc:cfaoi-grab", "服務", "Grab 取像服務", "active", "", "ok", ""),
        };
        if (ip)
        {
            arr.Add(It("gpu:0", "GPU", "GPU 0 溫度（NVIDIA GB10）", 61.0, "°C", "ok", "", 83, 90));
            arr.Add(It("xid", "GPU", "GPU 錯誤（Xid，24 小時）", 0.0, "次", "ok"));
        }
        // 情境：黃 = DownGrab 硬碟 82%；紅 = spark-03 GPU 過熱 + 網卡 CRC 增加
        if (scenario is "yellow" or "red" && a.Label == "DownGrab")
            Replace(arr, It("disk:/", "儲存", "系統碟（/，1000 GB）", 87.0, "%", "warn", "磁碟快滿（≥ 85%）→ 排時間清影像", 85, 95));
        if (scenario == "red" && a.Label == "spark-03")
        {
            Replace(arr, It("gpu:0", "GPU", "GPU 0 溫度（NVIDIA GB10）", 92.0, "°C", "bad", "GPU 過熱（≥ 90°C）且 thermal 降頻 → 檢測可能變慢", 83, 90));
            Replace(arr, It("nic:enp1s0f0", "網路", "網卡 enp1s0f0", "100000 Mb/s", "", "warn", "rx_crc 每分鐘 +6 → 檢查光纖 / 模組"));
        }
        return arr;
    }

    static void Replace(JsonArray arr, JsonObject it)
    {
        var id = it["id"]!.GetValue<string>();
        var i = arr.Select((x, k) => (x, k)).First(p => p.x!["id"]!.GetValue<string>() == id).k;
        arr[i] = it;
    }

    static JsonObject Switch(string scenario, double now)
    {
        var items = new JsonArray
        {
            It("sw_temp", "交換機", "機內溫度（6 點，最高 hotspot 1）", 49.0, "°C", "ok", "", 72, 85),
            It("sw_fan", "交換機", "風扇（2 顆）", "Normal", "", "ok"),
            It("sw_power", "交換機", "電源（2 顆）", "Normal", "", "ok"),
            It("sw_ports", "交換機", "埠連線", "24 個 UP", "", "ok"),
            It("sw_dom:HGE1/0/25", "交換機", "光模組 HGE1/0/25", 38.0, "°C", "ok"),
            It("sw_dom_nodiag", "交換機", "不回報溫度的模組（11 顆）", "XGE1/0/30, XGE1/0/31, …", "", "na",
               "副廠電口模組沒有溫度回報 → 需人工巡檢（12-07 燒毀的就是這種）"),
        };
        // --flow-demo：光模組溫度一路升高（12-07 副廠模組燒毀的情境，這次在冒煙前就亮燈）
        if (scenario == "sfp_warn")
            Replace(items, It("sw_dom:HGE1/0/25", "交換機", "光模組 HGE1/0/25（往下ip）", 71.0, "°C", "warn", "光模組溫度偏高（≥ 70°C）→ 排時間檢查", 70, 80));
        if (scenario == "sfp_red")
            Replace(items, It("sw_dom:HGE1/0/25", "交換機", "光模組 HGE1/0/25（往下ip）", 83.0, "°C", "bad", "光模組過熱（≥ 80°C）→ 停線換模組，不要等冒煙", 70, 80));
        if (scenario is "yellow" or "red")
            items.Insert(0, It("sw_port:XGE1/0/36", "交換機", "埠 XGE1/0/36 CCD07", "DOWN", "", "warn", "有接相機的埠斷線（原本是 UP）"));
        return new JsonObject
        {
            ["configured"] = true, ["name"] = "HPE 5945", ["last_ok"] = now - 20, ["error"] = "",
            ["data"] = new JsonObject { ["name"] = "HPE 5945", ["items"] = items },
        };
    }

    /// <summary>餵一種情境；每台套用 3 次（過防抖），時間往後推。</summary>
    public static void Feed(HealthService hs, SystemConfigModel cfg, string scenario, DateTime t0)
    {
        for (int k = 0; k < 3; k++)
        {
            var now = t0.AddSeconds(k * 15);
            double epoch = 1_800_000_000 + k * 15;
            foreach (var a in cfg.Agents)
            {
                var data = new JsonObject
                {
                    ["now"] = epoch,
                    ["host"] = new JsonObject { ["at"] = epoch, ["items"] = HostItems(a, scenario) },
                };
                if (a.Name == cfg.Health.SwitchAgent) data["switch"] = Switch(scenario, epoch);
                hs.ApplyAgent(a.Name, data, null, now);
            }
            hs.HostProbe = null;
            hs.ApplyControl(new HealthService.ControlSnapshot(true, true, true, AppContext.BaseDirectory,
                                                              0, true), now);
        }
        hs.MarkPolled(t0.AddSeconds(30));
    }
}
