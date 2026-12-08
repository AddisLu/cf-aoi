using System;
using System.IO;
using System.Linq;
using System.Net;
using System.Net.Sockets;
using System.Text;
using System.Text.Json.Nodes;
using System.Threading;
using System.Threading.Tasks;
using CfAoiControl.Models;

namespace CfAoiControl.Services;

public static partial class SelfTest
{
    // ── 機台健康總覽（頂端燈列 / HealthService，2026-12-08）──────────────────────────
    //   1) HEALTH 項目解析：level / 數值 + 單位 / 門檻 / na 不影響燈號 / 排序
    //   2) 防抖：變差連 2 次、變好連 3 次才換燈；第一次資料直接上燈
    //   3) 代理離線：連 2 次連不上 → 紅（強制）＋ H01；恢復後自動解除
    //   4) 舊版代理（不支援 HEALTH）→ 黃，不是紅
    //   5) 交換機：資料由 SwitchAgent 的 HEALTH.switch 帶；太舊（3 / 10 分）→ 黃 / 紅；負責的代理離線 → 交換機紅 + H02
    //   6) Control 本機：IP / Grab 斷線 → 紅（H03）；上位機未連（非生產）→ 黃
    //   7) 真 TCP：假代理回 HEALTH，PollOnceAsync 走 AgentClient.HealthAsync，門檻覆寫有帶過去
    // 用法：--selftest health（不需任何節點）
    private static async Task<int> HealthTest()
    {
        int fail = 0;
        void Check(bool ok, string what) { Console.WriteLine($"  {(ok ? "✓" : "✗ FAIL")} {what}"); if (!ok) fail++; }

        var origDir = LogFiles.Dir;
        var tmp = Path.Combine(Path.GetTempPath(), "cfaoi_health_" + Environment.ProcessId);
        LogFiles.Dir = tmp;
        try
        {
            static JsonObject It(string id, string level, object? value = null, string unit = "", string why = "",
                                 double? warn = null, double? crit = null, string cat = "主機")
                => new() { ["id"] = id, ["cat"] = cat, ["label"] = id, ["value"] = JsonValue.Create(value), ["unit"] = unit,
                           ["level"] = level, ["why"] = why, ["warn"] = warn, ["crit"] = crit };
            static JsonObject Data(params JsonObject[] items) => new()
            {
                ["now"] = 1000.0, ["host"] = new JsonObject { ["at"] = 1000.0, ["level"] = "ok", ["items"] = new JsonArray(items) },
            };

            var cfg = new SystemConfigModel();
            cfg.Agents.Add(new AgentConfig { Name = "UpGrab", Role = "grab", Host = "127.0.0.1", Port = 1 });
            cfg.Agents.Add(new AgentConfig { Name = "Grab", Label = "DownGrab", Role = "grab", Host = "127.0.0.1", Port = 1 });
            var issues = new IssueService();
            var hs = new HealthService(cfg, issues);
            var t0 = DateTime.Now;

            Console.WriteLine("[1] 項目解析");
            Check(hs.Nodes.Select(n => n.Name).SequenceEqual(new[] { "UpGrab", "DownGrab", "交換機", "Control" }),
                  "燈列順序：各代理（Label 優先）→ 交換機 → Control");
            var parsed = HealthService.ParseItems(new JsonArray(
                It("a", "ok", 52.0, "°C", warn: 85, crit: 95), It("b", "warn", 87.0, "°C", "CPU 溫度 87"),
                It("c", "na", null, "", "讀不到 SMART")));
            Check(parsed[0].Id == "b" && parsed[0].Level == HealthLevel.Warn, "異常的排最前面");
            Check(parsed.First(p => p.Id == "a").Value == "52°C" && parsed.First(p => p.Id == "a").Threshold == "85 / 95°C",
                  "數值帶單位、門檻「注意 / 異常」");
            var na = parsed.First(p => p.Id == "c");
            Check(na.NotAvailable && na.Value == "—", "na 項目標記為讀不到");
            Check(HealthService.ParseItems(new JsonArray(It("s", "ok", "100000 Mb/s")))[0].Value == "100000 Mb/s",
                  "字串值不帶 JSON 引號");
            var (lv, sum) = HealthService.Summarize(parsed, "全部正常");
            Check(lv == HealthLevel.Warn && sum.Contains("CPU 溫度 87"), $"整台 = 最差一項，摘要帶原因（{sum}）");
            Check(HealthService.Summarize(HealthService.ParseItems(new JsonArray(It("c", "na"))), "x").Item1 == HealthLevel.Unknown,
                  "只有 na → 無資料（灰），不是紅也不是綠");

            Console.WriteLine("[2] 防抖");
            var up = hs.Find("agent:UpGrab")!;
            hs.ApplyAgent("UpGrab", Data(It("a", "ok", 50.0)), null, t0);
            Check(up.Level == HealthLevel.Ok, "第一筆資料直接上燈（綠）");
            hs.ApplyAgent("UpGrab", Data(It("a", "bad", 99.0, "°C", "CPU 99")), null, t0.AddSeconds(15));
            Check(up.Level == HealthLevel.Ok && up.RawLevel == HealthLevel.Bad, "變差第 1 次：燈不變（確認中）");
            hs.ApplyAgent("UpGrab", Data(It("a", "bad", 99.0, "°C", "CPU 99")), null, t0.AddSeconds(30));
            Check(up.Level == HealthLevel.Bad, "變差第 2 次：轉紅");
            Check(issues.Has("H01:UpGrab"), "轉紅 → 異常卡 H01:UpGrab");
            hs.ApplyAgent("UpGrab", Data(It("a", "ok", 50.0)), null, t0.AddSeconds(45));
            hs.ApplyAgent("UpGrab", Data(It("a", "ok", 50.0)), null, t0.AddSeconds(60));
            Check(up.Level == HealthLevel.Bad, "變好 2 次：還是紅（要 3 次）");
            hs.ApplyAgent("UpGrab", Data(It("a", "ok", 50.0)), null, t0.AddSeconds(75));
            Check(up.Level == HealthLevel.Ok && !issues.Has("H01:UpGrab"), "變好第 3 次：轉綠、H01 自動解除");
            hs.ApplyAgent("UpGrab", Data(It("a", "bad", 99.0)), null, t0.AddSeconds(90));
            hs.ApplyAgent("UpGrab", Data(It("a", "ok", 50.0)), null, t0.AddSeconds(105));
            hs.ApplyAgent("UpGrab", Data(It("a", "bad", 99.0)), null, t0.AddSeconds(120));
            Check(up.Level == HealthLevel.Ok, "紅綠交錯（抖動）不換燈");
            Check(up.History.Count == 3 && up.History[0].To == HealthLevel.Ok, "換燈紀錄：綠 → 紅 → 綠（最新在前）");

            Console.WriteLine("[3] 代理離線");
            var dg = hs.Find("agent:Grab")!;
            hs.ApplyAgent("Grab", Data(It("a", "ok")), null, t0);
            hs.ApplyAgent("Grab", null, "連不上代理 127.0.0.1:1（ConnectionRefused）", t0.AddSeconds(15));
            Check(dg.Level == HealthLevel.Ok, "連不上 1 次：不換燈");
            hs.ApplyAgent("Grab", null, "連不上代理 127.0.0.1:1（ConnectionRefused）", t0.AddSeconds(30));
            Check(dg.Level == HealthLevel.Bad && dg.Items[0].Label == "節點代理", "連不上 2 次：直接轉紅");
            var h01 = issues.Active.FirstOrDefault(i => i.Key == "H01:Grab");
            Check(h01 is { Code: "H01", Owner: IssueOwner.Engineer } && h01.Steps.Any(s => s.Action == "nav:health"),
                  "H01 異常卡：工程師、有「看機台狀況」按鈕");

            Console.WriteLine("[4] 舊版代理");
            var cfg2 = new SystemConfigModel();
            cfg2.Agents.Add(new AgentConfig { Name = "UpGrab", Role = "grab", Host = "127.0.0.1", Port = 1 });
            var hs2 = new HealthService(cfg2, new IssueService());
            hs2.ApplyAgent("UpGrab", null, "不支援的命令：HEALTH", t0);
            Check(hs2.Find("agent:UpGrab")!.Level == HealthLevel.Warn, "代理舊版 → 黃（主機活著）");
            Check(hs2.Find("switch")!.Level == HealthLevel.Warn, "負責交換機的代理舊版 → 交換機黃");
            {
                var cfgNr = new SystemConfigModel();
                cfgNr.Agents.Add(new AgentConfig { Name = "UpGrab", Role = "grab", Host = "127.0.0.1", Port = 1 });
                var hsNr = new HealthService(cfgNr, new IssueService()) { HostProbe = null };
                JsonObject Never()
                {
                    var d = Data(It("a", "ok", 50.0));
                    d["switch"] = new JsonObject { ["configured"] = true, ["last_ok"] = 0.0, ["error"] = "" };
                    return d;
                }
                hsNr.ApplyAgent("UpGrab", Never(), null, t0);
                hsNr.ApplyAgent("UpGrab", Never(), null, t0.AddSeconds(15));
                Check(hsNr.Find("switch")!.Level != HealthLevel.Bad, "從沒讀到但才剛啟動 → 不紅");
                hsNr.ApplyAgent("UpGrab", Never(), null, t0.AddSeconds(700));
                hsNr.ApplyAgent("UpGrab", Never(), null, t0.AddSeconds(715));
                Check(hsNr.Find("switch")!.Level == HealthLevel.Bad, "等超過 10 分鐘仍沒讀到 → 紅");

                // 代理剛重啟、host.items 空 → 維持原燈號與細項
                var upN = hsNr.Find("agent:UpGrab")!;
                for (int k = 0; k < 3; k++) hsNr.ApplyAgent("UpGrab", Data(It("cpu", "warn", 88.0)), null, t0.AddSeconds(720 + k));
                var empty = Data();
                hsNr.ApplyAgent("UpGrab", empty, null, t0.AddSeconds(730));
                hsNr.ApplyAgent("UpGrab", empty, null, t0.AddSeconds(745));
                hsNr.ApplyAgent("UpGrab", empty, null, t0.AddSeconds(760));
                hsNr.ApplyAgent("UpGrab", empty, null, t0.AddSeconds(775));
                Check(upN.Level == HealthLevel.Warn && upN.Items.Exists(i => i.Id == "cpu"), "代理剛重啟（還沒取樣）→ 維持原燈號與細項");

                // Control 重開：存檔 → 新的 HealthService 讀回上次燈號
                var stp = Path.Combine(Path.GetTempPath(), $"health_last_{Guid.NewGuid():N}.json");
                hsNr.StatePath = stp;
                await hsNr.PollOnceAsync();      // 連不到 127.0.0.1:1 → 只累計 1 次 miss，燈號不變；順便存檔
                var hsR = new HealthService(cfgNr, new IssueService()) { HostProbe = null, StatePath = stp };
                hsR.RestoreState(DateTime.Now);
                var upR = hsR.Find("agent:UpGrab")!;
                Check(upR.Level == HealthLevel.Warn && upR.Summary.Contains("重新讀取中") && upR.Items.Exists(i => i.Id == "cpu"),
                      "Control 重開 → 先顯示上次燈號（標重新讀取中）");
                var hsOld = new HealthService(cfgNr, new IssueService()) { StatePath = stp, RestoreMaxAgeMinutes = 60 };
                hsOld.RestoreState(DateTime.Now.AddHours(2));
                Check(hsOld.Find("agent:UpGrab")!.Level == HealthLevel.Unknown, "存檔超過 1 小時 → 不用（避免顯示過時狀態）");
                try { File.Delete(stp); } catch { }
            }

            Console.WriteLine("[5] 交換機");
            var sw = hs.Find("switch")!;
            JsonObject WithSwitch(double lastOk, string err, params JsonObject[] swItems)
            {
                var d = Data(It("a", "ok", 50.0));
                d["switch"] = new JsonObject
                {
                    ["configured"] = true, ["last_ok"] = lastOk, ["error"] = err,
                    ["data"] = new JsonObject { ["name"] = "HPE", ["items"] = new JsonArray(swItems) },
                };
                return d;
            }
            Check(sw.Level == HealthLevel.Warn && sw.Summary.Contains("未啟用"), "代理沒帶 switch 區塊 → 交換機黃「監控未啟用」");
            for (int k = 0; k < 3; k++)    // 從黃恢復要連 3 次
                hs.ApplyAgent("UpGrab", WithSwitch(990, "", It("sw_temp", "ok", 49.0, "°C", cat: "交換機")), null, t0.AddSeconds(200 + k));
            Check(sw.Level == HealthLevel.Ok && sw.Endpoint.Contains("HPE"), "交換機資料新 → 綠、顯示交換機名稱");
            hs.ApplyAgent("UpGrab", WithSwitch(0, ""), null, t0.AddSeconds(205));
            hs.ApplyAgent("UpGrab", WithSwitch(0, ""), null, t0.AddSeconds(210));
            Check(sw.Level == HealthLevel.Ok && !issues.Has("H02:switch") && sw.Items[0].Value == "等待第一次讀取"
                  && sw.Items.Exists(i => i.Id == "sw_temp"),
                  "代理剛重啟、還沒讀到第一筆 → 維持原燈號與上次細項，不誤報紅（12-08 實機）");
            hs.ApplyAgent("UpGrab", WithSwitch(1000 - 240, "console 正被其他程式使用", It("sw_temp", "ok", 49.0)), null, t0.AddSeconds(215));
            hs.ApplyAgent("UpGrab", WithSwitch(1000 - 240, "console 正被其他程式使用", It("sw_temp", "ok", 49.0)), null, t0.AddSeconds(230));
            Check(sw.Level == HealthLevel.Warn && sw.Items[0].Why.Contains("其他程式"), "4 分鐘沒更新 → 黃，附原因");
            hs.ApplyAgent("UpGrab", WithSwitch(1000 - 700, "x"), null, t0.AddSeconds(245));
            hs.ApplyAgent("UpGrab", WithSwitch(1000 - 700, "x"), null, t0.AddSeconds(260));
            Check(sw.Level == HealthLevel.Bad && issues.Has("H02:switch"), "12 分鐘沒更新 → 紅 + H02");
            hs.ApplyAgent("UpGrab", null, "逾時", t0.AddSeconds(275));
            hs.ApplyAgent("UpGrab", null, "逾時", t0.AddSeconds(290));
            Check(sw.Level == HealthLevel.Bad && sw.Summary.Contains("UpGrab 離線"), "負責的代理離線 → 交換機紅（看不到）");

            Console.WriteLine("[6] Control 本機");
            var ctl = hs.Find("control")!;
            hs.HostProbe = null;     // 本機實際硬體不納入判定（結果要固定）；下面另外測 WindowsHostProbe
            if (OperatingSystem.IsWindows())
            {
                var probe = new WindowsHostProbe { SensorsPath = Path.Combine(Path.GetTempPath(), $"nosensor_{Guid.NewGuid():N}.json") };
                var hp = probe.Items(t0);
                Check(hp.Exists(i => i.Id == "ctl_mem" && i.Value.EndsWith("%")) && hp.Exists(i => i.Id == "ctl_cpu")
                      && hp.Exists(i => i.Id == "ctl_temp" && i.NotAvailable),
                      "本機硬體：記憶體有值、CPU 有項、感測檔不在 → 溫度明列 na");
                var spf = Path.Combine(Path.GetTempPath(), $"sensor_{Guid.NewGuid():N}.json");
                File.WriteAllText(spf, $$"""
                    {"at": {{DateTimeOffset.UtcNow.ToUnixTimeSeconds()}}, "cpu":[{"name":"Intel Core Ultra 7 265K","package":88,"core_max":91}],
                     "disks":[{"name":"KINGSTON SKC3000S1024G","temp":45,"life_left":100},{"name":"WDC WD40EZAX","temp":61}],
                     "board":[{"name":"T1","temp":38.5},{"name":"T3","temp":3}], "fans":[{"name":"Fan #2","rpm":720},{"name":"Fan #1","rpm":0}]}
                    """);
                probe.SensorsPath = spf;
                var hs2i = probe.Items(t0);
                HealthLevel L(string id) => hs2i.Find(i => i.Id == id)?.Level ?? HealthLevel.Unknown;
                Check(L("ctl_cpu_temp") == HealthLevel.Warn && L("ctl_disk_temp:0") == HealthLevel.Ok && L("ctl_disk_temp:1") == HealthLevel.Bad
                      && hs2i.Find(i => i.Id == "ctl_board_temp")?.Value == "39°C" && hs2i.Find(i => i.Id == "ctl_fans")!.Value == "Fan #2 720 rpm",
                      "感測檔：CPU 88°C 黃、SSD 45 綠、HDD 61 紅、主機板略過 3°C 假值、只列有轉的風扇");
                try { File.Delete(spf); } catch { }
            }
            hs.ApplyControl(new HealthService.ControlSnapshot(true, true, false, tmp, 0, false), t0);
            Check(ctl.Level == HealthLevel.Warn, "上位機未連、非生產中 → 黃");
            hs.ApplyControl(new HealthService.ControlSnapshot(false, true, true, tmp, 0, true), t0.AddSeconds(15));
            hs.ApplyControl(new HealthService.ControlSnapshot(false, true, true, tmp, 0, true), t0.AddSeconds(30));
            Check(ctl.Level == HealthLevel.Bad && issues.Has("H03:control"), "IP 心跳斷 → 紅 + H03");
            Check(ctl.Items.Any(i => i.Id == "ctl_disk" && i.Value.EndsWith("%")), "Control 磁碟使用率有值");

            Console.WriteLine("[7] 真 TCP（假代理）");
            using var listener = new TcpListener(IPAddress.Loopback, 0);
            listener.Start();
            int port = ((IPEndPoint)listener.LocalEndpoint).Port;
            string? gotParams = null;
            var serve = Task.Run(async () =>
            {
                using var c = await listener.AcceptTcpClientAsync();
                var s = c.GetStream();
                var line = await new StreamReader(s, Encoding.UTF8).ReadLineAsync();
                var req = JsonNode.Parse(line!)!;
                gotParams = req["params"]?.ToJsonString();
                var resp = new JsonObject { ["seq"] = req["seq"]!.GetValue<int>(), ["status"] = "OK",
                                            ["data"] = Data(It("temp:coretemp", "warn", 88.0, "°C", "CPU 溫度 88")) };
                var b = Encoding.UTF8.GetBytes(resp.ToJsonString() + "\n");
                await s.WriteAsync(b);
            });
            var cfg3 = new SystemConfigModel();
            cfg3.Agents.Add(new AgentConfig { Name = "Spark", Role = "ip", Host = "127.0.0.1", Port = port });
            cfg3.Health.SwitchAgent = "";
            cfg3.Health.Thresholds["cpu_temp_warn"] = 80;
            var hs3 = new HealthService(cfg3, new IssueService());
            int changed = 0; hs3.Changed += () => changed++;
            await hs3.PollOnceAsync();
            await serve.WaitAsync(TimeSpan.FromSeconds(5));
            var sp = hs3.Find("agent:Spark")!;
            Check(sp.Level == HealthLevel.Warn && sp.Items[0].Value == "88°C", "PollOnce → HEALTH → 黃（CPU 88°C）");
            Check(gotParams?.Contains("\"cpu_temp_warn\":80") == true, "門檻覆寫隨 HEALTH params 帶給代理");
            Check(hs3.Find("switch") is null, "SwitchAgent 空 → 不顯示交換機燈");
            Check(changed == 1 && hs3.LastPoll is not null, "Changed 事件 + LastPoll");
        }
        finally
        {
            LogFiles.Dir = origDir;
            try { Directory.Delete(tmp, true); } catch { }
        }
        Console.WriteLine(fail == 0 ? "health selftest: 全部通過" : $"health selftest: {fail} 項失敗");
        return fail == 0 ? 0 : 1;
    }
}
