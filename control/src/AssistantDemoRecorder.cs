using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.IO;
using System.Linq;
using System.Text.Json;
using System.Threading.Tasks;
using Avalonia;
using Avalonia.Controls;
using Avalonia.Controls.ApplicationLifetimes;
using CfAoiControl.Services;
using CfAoiControl.ViewModels;

namespace CfAoiControl;

/// <summary>
/// --assistant-demo &lt;輸出資料夾&gt; &lt;題目.txt&gt;：維運小助手實機示範錄影（技術雙周用，2026-12-09）。
/// 開主控台＋小助手面板 → 等真的小助手「可以問」→ 逐題打字、送出、等真的回答，整段每 ~250 ms 用
/// RenderTargetBitmap 存一張畫面（不需要桌面擷取權限，螢幕鎖定也能錄）；另存 answers.jsonl（每題回答、耗時）。
/// 只用在測試設定（appsettings 只放 ip 代理），不要對著正式機台的設定跑。
/// </summary>
public static class AssistantDemoRecorder
{
    public static void Attach(IClassicDesktopStyleApplicationLifetime desktop, MainWindowViewModel vm, AppServices svc, string outDir, string questionsFile)
    {
        CfAoiControl.ViewModels.AssistantViewModel.DemoSkipNetCard = true;
        var win = desktop.MainWindow!;
        win.Width = 1600; win.Height = 1000;
        win.Opened += async (_, _) =>
        {
            var frames = Path.Combine(outDir, "frames");
            Directory.CreateDirectory(frames);
            var log = new List<string>();
            int n = 0;
            bool recording = true;
            var sw = Stopwatch.StartNew();

            async Task Frame()
            {
                // 示範環境刻意不連 Grab / IP：把「離線」類異常卡收掉，畫面與小助手只看問答
                svc.Issues.ResolvePrefix("P01", "demo");
                var px = new PixelSize((int)win.Bounds.Width, (int)win.Bounds.Height);
                using var bmp = new Avalonia.Media.Imaging.RenderTargetBitmap(px, new Vector(96, 96));
                bmp.Render(win);
                bmp.Save(Path.Combine(frames, $"f{n++:D05}.png"));
            }
            async Task Hold(double seconds)
            {
                var end = sw.Elapsed.TotalSeconds + seconds;
                while (sw.Elapsed.TotalSeconds < end) { await Frame(); await Task.Delay(200); }
            }
            // 背景錄影：每 ~250 ms 一張（UI 執行緒上渲染）
            async Task Recorder()
            {
                while (recording) { await Frame(); await Task.Delay(200); }
            }

            var qs = File.ReadAllLines(questionsFile).Select(l => l.Trim()).Where(l => l != "" && !l.StartsWith("#")).ToList();
            vm.NavigateCommand.Execute("dashboard");
            vm.Assistant.IsOpen = true;
            await Hold(2);
            // 等真的小助手「可以問」（最多 10 分鐘；模型載入中會顯示啟動中）
            for (int w = 0; w < 1200 && !vm.Assistant.CanChat; w++)
            {
                if (w % 10 == 0) await vm.Assistant.RefreshStateAsync();
                await Frame(); await Task.Delay(500);
            }
            log.Add(JsonSerializer.Serialize(new { kind = "state", state = vm.Assistant.State.ToString(), t = sw.Elapsed.TotalSeconds }));
            await Hold(2);

            foreach (var q in qs)
            {
                // 模擬打字：每次 2 個字
                for (int i = 1; i <= q.Length; i += 2)
                {
                    vm.Assistant.Input = q.Substring(0, Math.Min(i + 1, q.Length));
                    await Frame(); await Task.Delay(60);
                }
                await Hold(0.8);
                var before = vm.Assistant.Messages.Count;
                var t0 = sw.Elapsed.TotalSeconds;
                recording = true;
                var rec = Recorder();
                await vm.Assistant.SendCommand.ExecuteAsync(null);
                recording = false;
                await rec;
                var answer = vm.Assistant.Messages.Skip(before).LastOrDefault(m => m.Kind == "answer");
                var notes = vm.Assistant.Messages.Skip(before).Where(m => m.Kind == "note").Select(m => m.Text).ToList();
                log.Add(JsonSerializer.Serialize(new
                {
                    kind = "qa", q, answer = answer?.Text ?? "", sources = answer?.Sources ?? "", notes,
                    total_s = Math.Round(sw.Elapsed.TotalSeconds - t0, 1), t = Math.Round(t0, 1)
                }, new JsonSerializerOptions { Encoder = System.Text.Encodings.Web.JavaScriptEncoder.UnsafeRelaxedJsonEscaping }));
                await Hold(6);
            }
            await Hold(2);
            File.WriteAllLines(Path.Combine(outDir, "answers.jsonl"), log);
            File.WriteAllText(Path.Combine(outDir, "frames.txt"), $"{n} {sw.Elapsed.TotalSeconds:F1}");
            desktop.Shutdown();
            _ = Task.Run(async () => { await Task.Delay(5000); Environment.Exit(0); });
        };
    }
}
