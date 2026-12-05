using System;
using System.Collections.Generic;
using System.IO;
using System.Linq;
using System.Text;
using System.Text.Json.Nodes;
using System.Text.RegularExpressions;
using System.Threading.Tasks;

namespace CfAoiControl.Services;

public static partial class SelfTest
{
    // ── W3 紀錄落地（問題清單 C1，2026-12-05）──────────────────────────────────────
    // 在暫存目錄驗證 Control 三種落地檔（control_*.log / issues_*.jsonl / cf_*.log）的格式與內容：
    //   1) LogService：每筆一行、完整日期時間 + 等級 + 訊息；換行單行化；記憶體仍只留 1000 筆
    //   2) 寫檔失敗：不丟例外、Entries / Logged 照常、Logged 只觸發一次（不遞迴）
    //   3) 30 天保留：清檔名日期 > 30 天的三種檔，其他檔不動
    //   4) IssueService：Raise / 再 Raise / Update / Note / Resolve 各一行 JSON，欄位齊
    //   5) UpstreamServer：文字行 + XML 框、成功與失敗的命令都有記（含「成功的 CF 命令也有記」）
    // 用法：--selftest logging（不需任何節點）
    private static async Task<int> LoggingTest()
    {
        int fail = 0;
        void Check(bool ok, string what) { Console.WriteLine($"  {(ok ? "✓" : "✗")} {what}"); if (!ok) fail++; }

        var origDir = LogFiles.Dir;
        var tmp = Path.Combine(Path.GetTempPath(), "cfaoi_logging_" + Environment.ProcessId);
        if (Directory.Exists(tmp)) Directory.Delete(tmp, true);
        LogFiles.Dir = tmp;
        try
        {
            var today = DateTime.Now;
            var stampRx = @"\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}\.\d{3}";

            // ── 1) control_<yyyyMMdd>.log ───────────────────────────────────
            Console.WriteLine("[1] control log 落地");
            var log = new LogService();
            int fired = 0; log.Logged += _ => fired++;
            log.Info("啟動 logging 測試");
            log.Warn("警告：CCD05 第二行\n接續");
            log.Error("錯誤 E1");
            var cpath = LogFiles.PathFor(LogFiles.ControlPrefix, today);
            Check(Path.GetFileName(cpath) == $"control_{today:yyyyMMdd}.log" && File.Exists(cpath), $"檔名 {Path.GetFileName(cpath)} 存在");
            var clines = File.Exists(cpath) ? File.ReadAllLines(cpath, Encoding.UTF8) : Array.Empty<string>();
            Check(clines.Length == 3, $"3 筆 = 3 行（實得 {clines.Length}；多行訊息也只佔一行）");
            var lineRx = new Regex($@"^{stampRx} \[(INFO|WARN|ERROR)\] .+$");
            Check(clines.All(l => lineRx.IsMatch(l)), "每行 = yyyy-MM-dd HH:mm:ss.fff [等級] 訊息");
            Check(clines.Length == 3 && clines[0].EndsWith("[INFO] 啟動 logging 測試"), $"INFO 行內容（{clines.FirstOrDefault()}）");
            Check(clines.Length == 3 && clines[1].Contains("[WARN] 警告：CCD05 第二行\\n接續"), "WARN 行：換行寫成 \\n 字面（不斷行）");
            Check(clines.Length == 3 && clines[2].Contains("[ERROR] 錯誤 E1"), "ERROR 行");
            for (int i = 0; i < 1005; i++) log.Info($"量 {i}");
            Check(log.Entries.Count == 1000, $"記憶體只留 1000 筆（實得 {log.Entries.Count}）");
            Check(File.ReadAllLines(cpath).Length == 1008, "檔案不截斷：1008 行全在");
            Check(fired == 1008, $"Logged 事件照常（{fired}）");

            // ── 2) 寫檔失敗不影響程式、不遞迴 ─────────────────────────────────
            Console.WriteLine("[2] 寫檔失敗");
            var blocker = Path.Combine(tmp, "not_a_dir");
            File.WriteAllText(blocker, "x");                       // 目錄位置是個檔案 → CreateDirectory 必失敗
            LogFiles.Dir = Path.Combine(blocker, "logs");
            var log2 = new LogService();
            int fired2 = 0; log2.Logged += _ => { fired2++; if (fired2 > 5) throw new Exception("遞迴"); };
            bool threw = false;
            try { log2.Error("寫不進去也要照常"); } catch { threw = true; }
            Check(!threw, "寫檔失敗不丟例外");
            Check(log2.Entries.Count == 1 && fired2 == 1, $"Entries 照常加 1 筆、Logged 只觸發 1 次（不遞迴；實得 {log2.Entries.Count}/{fired2}）");
            Check(!LogFiles.Append(LogFiles.CfPrefix, today, "x"), "Append 回 false（不丟例外）");
            LogFiles.Dir = tmp;

            // ── 3) 保留 30 天 ────────────────────────────────────────────────
            Console.WriteLine("[3] 30 天保留");
            string Mk(string name) { var f = Path.Combine(tmp, name); File.WriteAllText(f, "old\n"); return f; }
            var old1 = Mk($"control_{today.AddDays(-31):yyyyMMdd}.log");
            var old2 = Mk($"issues_{today.AddDays(-60):yyyyMMdd}.jsonl");
            var old3 = Mk($"cf_{today.AddDays(-400):yyyyMMdd}.log");
            var keep1 = Mk($"control_{today.AddDays(-30):yyyyMMdd}.log");
            var keep2 = Mk($"cf_{today.AddDays(-1):yyyyMMdd}.log");
            var other = Mk("control_20000101.txt");                 // 不是本服務格式 → 不動
            var other2 = Mk("notes_20000101.log");
            int del = LogFiles.Cleanup(today);
            Check(del == 3 && !File.Exists(old1) && !File.Exists(old2) && !File.Exists(old3), $"刪掉 >30 天的三種檔（刪 {del}）");
            Check(File.Exists(keep1) && File.Exists(keep2) && File.Exists(cpath), "30 天內（含第 30 天）與今天的保留");
            Check(File.Exists(other) && File.Exists(other2), "其他檔名不動");

            // ── 4) issues_<yyyyMMdd>.jsonl ──────────────────────────────────
            Console.WriteLine("[4] 異常卡落地");
            var issues = new IssueService(log);
            issues.Raise(Issues.P04(12, "CCD12 這片找不到 Mark", 1));
            issues.Raise(Issues.P04(12, "CCD12 又找不到", 2));
            issues.Update(Issues.P04(12, "CCD12 自動診斷：Mark 區髒污", 2));
            issues.Note("P04:12", "人員已清潔鏡頭");
            issues.Note("P99:none", "不存在的卡 → 不記");
            issues.Resolve("P04:12", "operator");
            issues.Resolve("P04:12", "operator");                  // 已解除 → 不記
            var ipath = LogFiles.PathFor(LogFiles.IssuesPrefix, today);
            Check(Path.GetFileName(ipath) == $"issues_{today:yyyyMMdd}.jsonl" && File.Exists(ipath), $"檔名 {Path.GetFileName(ipath)} 存在");
            var ilines = File.Exists(ipath) ? File.ReadAllLines(ipath, Encoding.UTF8) : Array.Empty<string>();
            Check(ilines.Length == 5, $"5 個有效動作 = 5 行（實得 {ilines.Length}）");
            var objs = new List<JsonObject>();
            bool allJson = true;
            foreach (var l in ilines) { try { objs.Add(JsonNode.Parse(l)!.AsObject()); } catch { allJson = false; } }
            Check(allJson && objs.Count == ilines.Length, "每行都是獨立 JSON");
            Check(objs.Select(o => (string?)o["action"]).SequenceEqual(new[] { "raise", "raise", "update", "note", "resolve" }),
                  $"動作序列 raise/raise/update/note/resolve（{string.Join("/", objs.Select(o => (string?)o["action"]))}）");
            Check(objs.All(o => o["time"] is not null && Regex.IsMatch((string)o["time"]!, $"^{stampRx}$")
                             && (string?)o["key"] == "P04:12" && (string?)o["code"] == "P04"
                             && ((string?)o["title"])?.Contains("CCD12") == true && o["what"] is not null),
                  "每行都有 time / key / code / title / what");
            Check(objs.Count == 5 && (bool?)objs[0]["is_new"] == true && (bool?)objs[1]["is_new"] == false
                  && (int?)objs[1]["count"] == 2 && (string?)objs[1]["what"] == "CCD12 又找不到", "第二次 Raise：is_new=false、count=2、what 更新");
            Check(objs.Count == 5 && (string?)objs[2]["what"] == "CCD12 自動診斷：Mark 區髒污" && (int?)objs[2]["count"] == 2, "Update：不加次數、帶新內容");
            Check(objs.Count == 5 && (string?)objs[3]["note"] == "人員已清潔鏡頭", "Note：note 欄位");
            Check(objs.Count == 5 && (string?)objs[4]["resolved_by"] == "operator" && objs.Take(4).All(o => o["resolved_by"] is null),
                  "Resolve：resolved_by=operator（其他動作沒有此欄）");
            Check(ilines.Length > 0 && ilines[0].Contains("找不到 Mark") && !ilines[0].Contains("\\u"), "中文直接寫（不轉 \\uXXXX）");

            // ── 5) cf_<yyyyMMdd>.log ─────────────────────────────────────────
            Console.WriteLine("[5] CF 命令進出落地");
            var fp = new System.Net.Sockets.TcpListener(System.Net.IPAddress.Loopback, 0);
            fp.Start(); int port = ((System.Net.IPEndPoint)fp.LocalEndpoint).Port; fp.Stop();
            using var server = new Controllers.UpstreamServer(port)
            {
                OnReady = () => (true, ""),
                OnLoadRecipe = async (r, pid, mode) => { await Task.Delay(30); return r == "DEFAULT"; },
                // OnGrabStart 不綁 → 誠實 ERR（失敗命令）
            };
            server.Start();
            var up = new System.Net.Sockets.TcpClient();
            for (int i = 0; i < 40 && !up.Connected; i++)
            { try { await up.ConnectAsync("127.0.0.1", port); } catch { await Task.Delay(50); } }
            string rReady, rLoad, rBadLoad, rGrab, rUnknown, rXml = "";
            using (var us = up.GetStream())
            {
                var ur = new StreamReader(us, Encoding.UTF8);
                var uw = new StreamWriter(us, new UTF8Encoding(false)) { AutoFlush = true, NewLine = "\r\n" };
                async Task<string> Cmd(string l) { await uw.WriteLineAsync(l); return await ur.ReadLineAsync() ?? ""; }
                rReady   = await Cmd("CF_READY");
                rLoad    = await Cmd("CF_LOAD_RECIPE|DEFAULT|panelLOG|2026-12-05-10-00-00|||||||0");
                rBadLoad = await Cmd("CF_LOAD_RECIPE|NOPE|panelLOG2|2026-12-05-10-00-01|||||||0");
                rGrab    = await Cmd("CF_GRAB_START|40000");
                rUnknown = await Cmd("CF_WHAT");
            }
            up.Dispose();
            using (var xc = new System.Net.Sockets.TcpClient())
            {
                await xc.ConnectAsync("127.0.0.1", port);
                var xs = xc.GetStream();
                await xs.WriteAsync(Encoding.UTF8.GetBytes("<Request><Command>CF_READY</Command></Request>"));
                var xb = new byte[4096]; var xsb = new StringBuilder();
                using var cts = new System.Threading.CancellationTokenSource(3000);
                try
                {
                    while (!xsb.ToString().Contains("</Response>"))
                    {
                        int n = await xs.ReadAsync(xb.AsMemory(0, xb.Length), cts.Token);
                        if (n <= 0) break;
                        xsb.Append(Encoding.UTF8.GetString(xb, 0, n));
                    }
                }
                catch (OperationCanceledException) { }
                rXml = xsb.ToString();
            }
            Check(rReady.StartsWith("OK") && rLoad.StartsWith("OK") && rBadLoad.StartsWith("ERR") && rGrab.StartsWith("ERR")
                  && rUnknown.StartsWith("ERR") && rXml.Contains("<Result>OK</Result>"), "回應照舊（成功 / 失敗 / XML）");

            var fpath = LogFiles.PathFor(LogFiles.CfPrefix, today);
            Check(Path.GetFileName(fpath) == $"cf_{today:yyyyMMdd}.log" && File.Exists(fpath), $"檔名 {Path.GetFileName(fpath)} 存在");
            var flines = File.Exists(fpath) ? File.ReadAllLines(fpath, Encoding.UTF8) : Array.Empty<string>();
            Check(flines.Length == 6, $"6 則命令 = 6 行（實得 {flines.Length}）");
            var cfRx = new Regex($@"^{stampRx}\tfrom=127\.0\.0\.1:\d+\tms=\d+\treq=[^\t]+\tresp=[^\t]+$");
            Check(flines.All(l => cfRx.IsMatch(l)), "每行 = 時間 \\t from=來源 \\t ms=耗時 \\t req=原始命令 \\t resp=回應");
            string? Find(string req) => flines.FirstOrDefault(l => l.Contains("\treq=" + req + "\t"));
            var lReady = Find("CF_READY");
            Check(lReady is not null && lReady.EndsWith("\tresp=OK|||||||||"), $"成功的 CF_READY 有記（{lReady}）");
            var lLoad = Find("CF_LOAD_RECIPE|DEFAULT|panelLOG|2026-12-05-10-00-00|||||||0");
            Check(lLoad is not null && lLoad.Contains("\tresp=OK|"), "成功的 CF_LOAD_RECIPE 有記（原始命令逐字）");
            var ms = lLoad is null ? -1 : long.Parse(Regex.Match(lLoad, @"\tms=(\d+)\t").Groups[1].Value);
            Check(ms >= 25, $"耗時 ms 有量到（LOAD_RECIPE 回呼延遲 30ms → {ms} ms）");
            Check(Find("CF_LOAD_RECIPE|NOPE|panelLOG2|2026-12-05-10-00-01|||||||0")?.Contains("\tresp=ERR|") == true, "失敗的 CF_LOAD_RECIPE 有記（resp=ERR）");
            Check(Find("CF_GRAB_START|40000")?.Contains("GRAB_START 未支援") == true, "失敗的 CF_GRAB_START 有記（含原因）");
            Check(Find("CF_WHAT")?.Contains("unknown cmd") == true, "未知命令有記");
            var lXml = flines.FirstOrDefault(l => l.Contains("\treq=<Request><Command>CF_READY</Command></Request>\t"));
            Check(lXml is not null && lXml.Contains("\tresp=<Response><Result>OK</Result>"), "XML 框：原始請求 / 回應逐字記");
            Check(UpstreamFormatOneLine(), "原始內容含換行 / tab → 仍只佔一行");
        }
        catch (Exception ex) { Check(false, $"例外：{ex}"); }
        finally
        {
            LogFiles.Dir = origDir;
            try { Directory.Delete(tmp, true); } catch { }
        }

        Console.WriteLine(fail == 0 ? "✓ logging 全數通過" : $"✗ logging {fail} 項失敗");
        return fail == 0 ? 0 : 1;
    }

    private static bool UpstreamFormatOneLine()
    {
        var l = Controllers.UpstreamServer.FormatCfLine(new DateTime(2026, 12, 5, 9, 8, 7, 6), "1.2.3.4:5",
                                                         "<Request>\r\n\t<Command>CF_READY</Command>\n</Request>", "OK|||||||||\r\n", 3);
        return l == "2026-12-05 09:08:07.006\tfrom=1.2.3.4:5\tms=3\treq=<Request>\\n <Command>CF_READY</Command>\\n</Request>\tresp=OK|||||||||";
    }
}
