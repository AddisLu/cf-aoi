using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.IO;
using System.Linq;
using System.Text.Json;
using System.Text.Json.Nodes;
using System.Threading.Tasks;
using System.Windows.Input;
using Avalonia;
using Avalonia.Controls;
using Avalonia.Controls.ApplicationLifetimes;
using Avalonia.VisualTree;
using CfAoiControl.Services;
using CfAoiControl.ViewModels;

namespace CfAoiControl;

/// <summary>
/// --flow-demo &lt;輸出資料夾&gt; &lt;answers.jsonl&gt; [ip代理 host:port]：全流程示範錄影（技術雙周，2026-12-09）。
/// 機台狀況 → 裝機設定 → 自動調參 → 維運小助手。每 ~200 ms 存一張畫面（RenderTargetBitmap），另存 timeline.jsonl
/// （字幕、標題卡、點擊位置、快轉區段），由 tools 後製成影片。
///   機台狀況 / 裝機設定：示範資料（不連主機）；自動調參：真的叫 ip 代理跑一輪；小助手：重播 12-09 實機錄到的回答。
/// 只用在測試設定，不要對著正式機台的設定跑。
/// </summary>
public static class FlowDemoRecorder
{
    public static void Attach(IClassicDesktopStyleApplicationLifetime desktop, MainWindowViewModel vm, AppServices svc,
                              string outDir, string answersFile, string ipAgent)
    {
        AssistantViewModel.DemoSkipNetCard = true;
        AssistantViewModel.DemoFreezeState = true;
        var win = desktop.MainWindow!;
        win.Width = 1600; win.Height = 1000;
        win.Opened += async (_, _) =>
        {
            var frames = Path.Combine(outDir, "frames");
            Directory.CreateDirectory(frames);
            var tl = new List<string>();
            var times = new List<string>();
            int n = 0;
            bool rec = true;
            var sw = Stopwatch.StartNew();
            var jo = new JsonSerializerOptions { Encoder = System.Text.Encodings.Web.JavaScriptEncoder.UnsafeRelaxedJsonEscaping };

            void Ev(object o)
            {
                var j = JsonSerializer.SerializeToNode(o, jo)!.AsObject();
                j["f"] = n; j["t"] = Math.Round(sw.Elapsed.TotalSeconds, 2);
                tl.Add(j.ToJsonString(jo));
            }
            var webRects = new List<string>();
            Views.Controls.WebView2Host? Web() => win.GetVisualDescendants().OfType<Views.Controls.WebView2Host>()
                                                     .FirstOrDefault(h => h.IsEffectivelyVisible && h.Bounds.Width > 10);
            async Task Frame()
            {
                svc.Issues.ResolvePrefix("P01", "demo");
                // 螢幕縮放會把視窗壓成 ~1100 寬 → 以 1.5 倍解析度渲染，影片字才清楚
                const double k = 1.5;
                var px = new PixelSize((int)(win.Bounds.Width * k), (int)(win.Bounds.Height * k));
                using var bmp = new Avalonia.Media.Imaging.RenderTargetBitmap(px, new Vector(96 * k, 96 * k));
                bmp.Render(win);
                var idx = n;
                bmp.Save(Path.Combine(frames, $"f{idx:D05}.png"));
                times.Add(sw.Elapsed.TotalSeconds.ToString("F2"));
                n++;
                // 3D 接線圖是原生 WebView2，RenderTargetBitmap 拍不到 → 另外用 WebView2 自己的截圖，後製貼回同位置
                if (Web() is { } h && h.TranslatePoint(new Point(0, 0), win) is { } p)
                {
                    try
                    {
                        if (await h.CaptureAsync(Path.Combine(frames, $"w{idx:D05}.png")))
                            webRects.Add($"{idx} {p.X * k:F0} {p.Y * k:F0} {h.Bounds.Width * k:F0} {h.Bounds.Height * k:F0}");
                    }
                    catch { /* 頁面重載中 */ }
                }
            }
            async Task Loop() { while (rec) { await Frame(); await Task.Delay(100); } }
            async Task Wait(double s) => await Task.Delay(TimeSpan.FromSeconds(s));
            void Cap(string text) => Ev(new { ev = "cap", text });
            void Title(string title, string sub, string stat, string tag) => Ev(new { ev = "title", title, sub, stat, tag });

            // 依指令 / 資料內容找畫面上的按鈕位置（後製畫游標點擊）
            Control? Find(Func<Control, bool> pred) =>
                win.GetVisualDescendants().OfType<Control>().Where(c => c.IsEffectivelyVisible && c.Bounds.Width > 4).FirstOrDefault(pred);
            Control? ByCmd(ICommand cmd, object? param = null) =>
                Find(c => c is Button b && ReferenceEquals(b.Command, cmd) && (param is null || Equals(b.CommandParameter, param)));
            Control? ByCtx(object ctx) => Find(c => (c is Button || c is Border) && ReferenceEquals(c.DataContext, ctx) && !ReferenceEquals(c.Parent?.DataContext, ctx));
            Control? ByText(string text) => Find(c => c is Button b && (b.Content as string ?? "").Contains(text)
                                                     || c is Button b2 && b2.GetVisualDescendants().OfType<TextBlock>().Any(t => (t.Text ?? "").Contains(text)));
            async Task Click(Control? c, Action act, double before = 0.7, double after = 0.6)
            {
                if (c?.TranslatePoint(new Point(0, 0), win) is { } p)
                    Ev(new { ev = "click", rect = new[] { Math.Round(p.X * 1.5), Math.Round(p.Y * 1.5), Math.Round(c.Bounds.Width * 1.5), Math.Round(c.Bounds.Height * 1.5) } });
                else Ev(new { ev = "click", rect = (double[]?)null });
                await Wait(before);
                act();
                await Wait(after);
            }
            async Task Type(string q)
            {
                for (int i = 1; i <= q.Length; i += 2) { vm.Assistant.Input = q[..Math.Min(i + 1, q.Length)]; await Task.Delay(70); }
            }

            var loop = Loop();
            try
            {
                // ═══ ① 機台狀況（示範資料） ═══
                var t0 = new DateTime(2026, 12, 9, 9, 0, 0);
                HealthSnapshotDemo.Feed(svc.Health, svc.Config, "green", t0);
                vm.NavigateCommand.Execute("dashboard");
                await Wait(0.8);
                Title("機台狀況", "壞掉之前，燈就先亮", "6 台設備 · 7 類硬體 · 每 15 秒巡一次", "模擬情境");
                Cap("主控台頂端 6 盞燈：上下 Grab、上下 ip、交換機、Control。全綠＝安心生產");
                await Wait(3.5);
                HealthSnapshotDemo.Feed(svc.Health, svc.Config, "sfp_warn", t0.AddMinutes(5));
                Cap("交換機光模組升到 71°C → 燈轉黃，提早排檢查");
                await Wait(3.0);
                HealthSnapshotDemo.Feed(svc.Health, svc.Config, "sfp_red", t0.AddMinutes(10));
                Cap("升到 83°C → 燈轉紅：這時候還沒冒煙");
                await Wait(2.5);
                var sw0 = vm.Health.Nodes.FirstOrDefault(x => x.Key == "switch") ?? vm.Health.Nodes.FirstOrDefault();
                await Click(sw0 is null ? null : ByCmd(vm.Health.OpenCommand, sw0), () => vm.Health.OpenCommand.Execute(sw0));
                Cap("點一下：哪一顆模組、幾度、該做什麼，直接寫給你");
                await Wait(4.5);
                Cap("12-07 副廠模組燒毀是聞到焦味才發現 —— 現在冒煙前就亮燈");
                await Wait(3.5);

                // ═══ ② 裝機設定（示範資料） ═══
                // ═══ ② 裝機設定（示範資料）。3D 接線圖：這台 WebView2 開不起來時，後製依 s3d 事件貼上同一支 setup3d.html 的實際畫面 ═══
                Ev(new { ev = "skip", on = true });
                vm.NavigateCommand.Execute("setup");
                vm.Setup.GoCommand.Execute("home");
                await Wait(2.0);
                vm.Setup.Use3D = true;                         // 卡片文字照 3D 版（「在左邊的圖點閃綠燈的位置」）
                await Wait(1.0);
                if (Web() is { } wh && wh.TranslatePoint(new Point(0, 0), win) is { } wp)
                    Ev(new { ev = "webrect", rect = new[] { Math.Round(wp.X * 1.5), Math.Round(wp.Y * 1.5), Math.Round(wh.Bounds.Width * 1.5), Math.Round(wh.Bounds.Height * 1.5) } });
                void S3(string key) => Ev(new { ev = "s3d", key });
                S3("intro3d");
                Ev(new { ev = "skip", on = false });
                Title("裝機設定", "接上線，按一個鈕", "55 台相機 · IP／名稱／對照表 全自動", "模擬情境");
                Cap("左邊是 3D 全機接線圖：相機、交換機、Grab、ip 怎麼接，一目了然");
                await Wait(4.5);
                S3("front");
                await Wait(0.8);
                Cap("接好線，按「檢查整台機台」");
                await Click(ByCmd(vm.Setup.CheckMachineCommand), () => { vm.Setup.DemoStage(0); S3("c0"); });
                Cap("自動掃 55 台相機，和設計圖比對 → 差異直接變成卡片，圖上同步亮燈");
                await Wait(4.0);
                Cap("IP 設錯？按「全部自動修好」：改好、讀回確認");
                await Click(ByCmd(vm.Setup.FixAllCommand), () =>
                {
                    vm.Setup.FixLog.Clear();
                    vm.Setup.FixLog.Add("Camera 21：IP 192.168.5.121 → 192.168.5.21");
                    vm.Setup.FixLog.Add("✓ 寫入相機、讀回確認");
                    vm.Setup.FixLog.Add("✓ UpGrab：對照表更新");
                    vm.Setup.DemoStage(1); S3("c1");
                });
                await Wait(3.0);
                var nc = vm.Setup.Cards.FirstOrDefault(c => c.Card.Kind == "NewCamera");
                Cap("換上一台新相機：系統自己發現，問你「裝在哪？」");
                await Click(nc is null ? null : ByCmd(vm.Setup.CardActionCommand, nc), () => { vm.Setup.DemoStage(1, ask: true); S3("ask"); });
                await Wait(3.0);
                Cap("在圖上點閃綠燈的位置 → 名字、IP、Grab 對照一次寫好");
                Ev(new { ev = "click3d", key = "ask" });
                await Wait(0.7);
                vm.Setup.FixLog.Clear();
                vm.Setup.FixLog.Add($"新相機 raL8192-8gm 25569999 → Camera 22（名字 {Models.CameraLayoutModel.NameFor(22)}、IP {vm.Setup.Model.RuleIp(22)}）");
                vm.Setup.FixLog.Add("✓ 名字、IP 寫入相機，讀回確認");
                vm.Setup.FixLog.Add("✓ UpGrab：對照表更新");
                vm.Setup.DemoStage(2); S3("c2");
                await Wait(3.5);
                var miss = vm.Setup.Cards.FirstOrDefault(c => c.Card.Kind == "CamMissing");
                Cap("線沒接上的：圖上直接閃燈，告訴你是哪一台、該看哪裡");
                await Click(miss is null ? null : ByCmd(vm.Setup.CardActionCommand, miss), () => { vm.Setup.CardActionCommand.Execute(miss); S3("guide45"); });
                await Wait(3.5);
                Cap("接好後再檢查一次 → 全部正常");
                await Click(ByCmd(vm.Setup.CheckMachineCommand), () => { vm.Setup.DemoStage(3); S3("c3"); });
                await Wait(3.0);
                S3("none");
                vm.Setup.GoCommand.Execute("compute");
                await Wait(0.8);
                Cap("運算分配：一鍵把 55 台相機平衡到兩台 ip，即時看每張耗時");
                await Click(ByCmd(vm.Setup.PresetBalanceCommand), () => vm.Setup.PresetBalanceCommand.Execute(null));
                await Wait(3.5);

                // ═══ ③ 自動調參（實機：ip 代理真的跑一輪） ═══
                Title("自動調參", "換型號，不用一台一台調", "每輪 ≤ 4 分鐘 · 自動找晶片框與明暗門檻", "實機");
                var hp = ipAgent.Split(':');
                vm.Autotune.UseSingleNode("spark-03", new Controllers.AgentClient(hp[0], int.Parse(hp[1])), new[] { 4, 8, 12, 16, 20, 24 });
                vm.NavigateCommand.Execute("autotune");
                await Wait(1.5);
                Cap("下ip 用真實玻璃影像跑一輪（示範挑 6 台 CCD）");
                await Click(ByCmd(vm.Autotune.StartCommand), () => vm.Autotune.StartCommand.Execute(null));
                await Wait(2.0);
                var at0 = sw.Elapsed.TotalSeconds;
                Ev(new { ev = "ff", on = true });
                Cap("每台自動找晶片位置、檢測框、明暗門檻");
                for (int w = 0; w < 400 && (vm.Autotune.Running || sw.Elapsed.TotalSeconds - at0 < 4); w++) await Wait(1);
                Ev(new { ev = "ff", on = false, real = Math.Round(sw.Elapsed.TotalSeconds - at0) });
                Cap(vm.Autotune.HasResult ? "跑完：可用／要人看／略過，一眼看清" : "（" + vm.Autotune.StatusMessage + "）");
                await Wait(4.0);
                if (vm.Autotune.HasResult)
                {
                    await Click(ByCmd(vm.Autotune.GoReviewCommand), () => vm.Autotune.GoReviewCommand.Execute(null));
                    var r0 = sw.Elapsed.TotalSeconds;
                    Ev(new { ev = "ff", on = true });
                    Cap("讀取這台的影像與調參結果");
                    await Wait(1);
                    for (int w = 0; w < 200 && (vm.Autotune.ReviewBusy || vm.Autotune.Preview is null) && vm.Autotune.ReviewMessage.StartsWith("讀取") && !vm.Autotune.ReviewMessage.StartsWith("讀取失敗"); w++) await Wait(1);
                    await Wait(2);
                    Ev(new { ev = "ff", on = false, real = Math.Round(sw.Elapsed.TotalSeconds - r0) });
                    Cap("影像上直接看晶片框、候選點；不對就拖一下框、調一下門檻");
                    await Wait(5.0);
                    await Click(ByCmd(vm.Autotune.ShowApplyCommand), () => vm.Autotune.ShowApplyCommand.Execute(null));
                    Cap("確認後一鍵套用：舊配方自動備份，隨時一鍵還原");
                    await Wait(4.0);
                }

                // ═══ ④ 維運小助手（重播 12-09 實機回答） ═══
                Title("維運小助手", "看不懂？直接問", "廠內離線 · 26 題測驗 81% 答對 · 每題約 20 秒", "實機回答");
                vm.NavigateCommand.Execute("dashboard");
                HealthSnapshotDemo.Feed(svc.Health, svc.Config, "sfp_red", t0.AddMinutes(20));
                vm.Assistant.Messages.Clear();
                vm.Assistant.IsOpen = true;
                vm.Assistant.SetStateForDemo(LaunchState.Ready);
                await Wait(1.5);
                Cap("模型和三本手冊都在下ip 上，不連外網");
                await Wait(2.0);
                var qa = File.ReadAllLines(answersFile).Select(l => JsonNode.Parse(l)!).Where(j => (string?)j["kind"] == "qa").ToList();
                foreach (var idx in new[] { 0, 2 })
                {
                    if (idx >= qa.Count) continue;
                    var j = qa[idx];
                    var q = (string)j["q"]!;
                    var ans = ((string)j["answer"]!).Replace("**", "");
                    var srcs = ((string)j["sources"]!).Replace("依據：", "").Split('、').Take(3);
                    Cap(idx == 0 ? "現場看到紅燈、聞到焦味：直接打字問" : "裝機時相機沒看到：也直接問");
                    await Type(q);
                    await Wait(0.6);
                    var real = (double)j["total_s"]!;
                    await vm.Assistant.DemoReplayAsync(q, ans, "依據：" + string.Join("、", srcs), async () =>
                    {
                        Cap("先自動跑網路健檢、讀 log、看異常卡，再查手冊");
                        Ev(new { ev = "ff", on = true });
                        await Wait(3.0);
                        Ev(new { ev = "ff", on = false, real });
                    });
                    Cap(idx == 0 ? "給結論、給步驟，附上依據的手冊段落" : "M4_6 是哪一台、先查什麼、再查什麼，一步一步帶");
                    await Wait(7.0);
                }
                Ev(new { ev = "end" });
                await Wait(1.0);
            }
            catch (Exception ex) { Ev(new { ev = "error", text = ex.ToString() }); }
            rec = false;
            await loop;
            File.WriteAllLines(Path.Combine(outDir, "timeline.jsonl"), tl);
            File.WriteAllLines(Path.Combine(outDir, "frame_times.txt"), times);
            File.WriteAllLines(Path.Combine(outDir, "web_rects.txt"), webRects);
            desktop.Shutdown();
            _ = Task.Run(async () => { await Task.Delay(5000); Environment.Exit(0); });
        };
    }
}
