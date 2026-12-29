using System.Linq;
using Avalonia;
using Avalonia.Controls.ApplicationLifetimes;
using Avalonia.Markup.Xaml;
using CfAoiControl.Services;
using CfAoiControl.ViewModels;
using CfAoiControl.Views;

namespace CfAoiControl;

public partial class App : Application
{
    public override void Initialize()
    {
        AvaloniaXamlLoader.Load(this);
    }

    public override void OnFrameworkInitializationCompleted()
    {
        if (ApplicationLifetime is IClassicDesktopStyleApplicationLifetime desktop)
        {
            bool flowDemo = System.Array.IndexOf(desktop.Args ?? System.Array.Empty<string>(), "--flow-demo") >= 0;
            if (flowDemo || System.Array.IndexOf(desktop.Args ?? System.Array.Empty<string>(), "--assistant-demo") >= 0)
                Controllers.ConnectionManager.DisableForDemo = true;   // 示範錄影：不連 Grab / IP
            var services = AppServices.Build();   // 讀 appsettings.json + 組裝服務
            var args0 = desktop.Args ?? System.Array.Empty<string>();
            var so0 = System.Array.IndexOf(args0, "--snapshot-only");
            bool healthShots = so0 >= 0 && so0 + 1 < args0.Length && args0[so0 + 1] == "health";
            if (healthShots) services.Config.Health.Enabled = false;   // 截圖用示範資料，不去輪詢真主機
            // 截圖模式：RenderTargetBitmap 拍不到原生視窗（WebView2）→ 一律用正視圖格子。要在建立畫面之前設
            if (System.Array.IndexOf(args0, "--snapshot") >= 0 || System.Array.IndexOf(args0, "--assistant-demo") >= 0)
                Views.Controls.WebView2Host.ForceFallback = true;   // --flow-demo 要真的 3D（FlowDemoRecorder 另外截 WebView2）
            if (System.Array.IndexOf(args0, "--assistant-demo") >= 0 || flowDemo) services.Config.Health.Enabled = false;   // 示範錄影：機台狀況用示範資料
            var vm = new MainWindowViewModel(services);
            // --page <畫面>：啟動直接開到指定頁（dashboard/workbench/step1/sort/settings），
            // 例如工程用捷徑直接開「系統設定」（第一個分頁 = 系統狀態）
            var args = desktop.Args ?? System.Array.Empty<string>();
            var i = System.Array.IndexOf(args, "--page");
            if (i >= 0 && i + 1 < args.Length) vm.NavigateCommand.Execute(args[i + 1]);
            // --autotune-demo <host:port> <玻璃資料夾> <IP04,IP16>：工程驗證用——開到「自動調整」、只連這個節點代理、
            // 自動開始一輪，結束後自動打開第一台的檢查修正（遠端無法點選時截圖驗證畫面）
            var d = System.Array.IndexOf(args, "--autotune-demo");
            if (d >= 0 && d + 3 < args.Length)
            {
                var hp = args[d + 1].Split(':');
                var cams = System.Linq.Enumerable.ToList(System.Linq.Enumerable.Select(args[d + 3].Split(','), c => int.Parse(c.Trim().Substring(2))));
                vm.Autotune.UseSingleNode("demo", new Controllers.AgentClient(hp[0], int.Parse(hp[1])), cams);
                vm.Autotune.GlassDir = args[d + 2];
                vm.Autotune.AutoReviewWhenDone = true;
                vm.NavigateCommand.Execute("autotune");
                Avalonia.Threading.Dispatcher.UIThread.Post(() => vm.Autotune.StartCommand.Execute(null),
                                                            Avalonia.Threading.DispatcherPriority.Background);
            }
            desktop.MainWindow = new MainWindow { DataContext = vm };
            // --assistant-demo <資料夾> <題目.txt>：維運小助手實機示範錄影（見 AssistantDemoRecorder）
            var adm = System.Array.IndexOf(args, "--assistant-demo");
            if (adm >= 0 && adm + 2 < args.Length) AssistantDemoRecorder.Attach(desktop, vm, services, args[adm + 1], args[adm + 2]);
            // --flow-demo <資料夾> <answers.jsonl> <ip代理 host:port>：全流程示範錄影（見 FlowDemoRecorder）
            var fdm = System.Array.IndexOf(args, "--flow-demo");
            if (fdm >= 0 && fdm + 3 < args.Length) FlowDemoRecorder.Attach(desktop, vm, services, args[fdm + 1], args[fdm + 2], args[fdm + 3]);
            // --capture3d <png>：驗證內嵌 3D（WebView2）真的有畫出來 —— 開裝機設定首頁、放示範資料、用 WebView2 自己的截圖存檔後結束
            var c3 = System.Array.IndexOf(args, "--capture3d");
            if (c3 >= 0 && c3 + 1 < args.Length)
            {
                var png = args[c3 + 1];
                desktop.MainWindow.Opened += async (_, _) =>
                {
                    vm.NavigateCommand.Execute("setup");
                    vm.Setup.GoCommand.Execute("home");
                    await System.Threading.Tasks.Task.Delay(6000);
                    vm.Setup.ShowDemo(ask: true);
                    await System.Threading.Tasks.Task.Delay(2500);
                    var host = Avalonia.VisualTree.VisualExtensions.GetVisualDescendants(desktop.MainWindow!)
                        .OfType<Views.Controls.WebView2Host>().FirstOrDefault();
                    var ok = host is not null && await host.CaptureAsync(png);
                    services.Log.Info($"[capture3d] {(ok ? "存檔 " + png : "沒有 3D")}：host={(host is null ? "無" : host.State + " visible=" + host.IsVisible + " bounds=" + host.Bounds)} why={Views.Controls.WebView2Host.WhyNot} use3d={vm.Setup.Use3D}");
                    desktop.Shutdown(ok ? 0 : 1);
                };
            }
            // --snapshot <資料夾>：裝機設定三畫面依序截圖成 PNG 後結束（操作手冊 / 遠端驗證版面用；
            // 只用 Avalonia 內建 RenderTargetBitmap，Windows / Linux 相同，不需額外套件）
            var sn = System.Array.IndexOf(args, "--snapshot");
            if (sn >= 0 && sn + 1 < args.Length)
            {
                var dir = args[sn + 1];
                var win = desktop.MainWindow;
                win.WindowState = Avalonia.Controls.WindowState.Normal; win.Width = 1920; win.Height = 1080;   // 產線螢幕大小（含 1.2 倍放大）
                var sc = System.Array.IndexOf(args, "--snapshot-scale");
                double shotScale = sc >= 0 && sc + 1 < args.Length && double.TryParse(args[sc + 1], System.Globalization.NumberStyles.Float, System.Globalization.CultureInfo.InvariantCulture, out var s0) && s0 >= 1 && s0 <= 3 ? s0 : 1;
                win.Opened += async (_, _) =>
                {
                    System.IO.Directory.CreateDirectory(dir);
                    async System.Threading.Tasks.Task Shot(string name)
                    {
                        await System.Threading.Tasks.Task.Delay(900);
                        // --snapshot-scale 2：手冊用高解析度（2x，96→192 dpi），文字邊緣清楚
                        var px = new PixelSize((int)(win.Bounds.Width * shotScale), (int)(win.Bounds.Height * shotScale));
                        using var bmp = new Avalonia.Media.Imaging.RenderTargetBitmap(px, new Vector(96 * shotScale, 96 * shotScale));
                        bmp.Render(win);
                        bmp.Save(System.IO.Path.Combine(dir, name + ".png"));
                    }
                    // 截完就結束：Shutdown 後背景服務（心跳 / 健康輪詢）偶爾讓程序留著不退（2026-12-08 實測 >5 分鐘）→ 5 s 後強制結束（只在截圖模式）
                    void Done()
                    {
                        desktop.Shutdown();
                        _ = System.Threading.Tasks.Task.Run(async () => { await System.Threading.Tasks.Task.Delay(5000); System.Environment.Exit(0); });
                    }
                    // 維運小助手三張（assistant_panel / netcheck / assistant_launch）＋ A/B/D 狀態、接線檢查；示範資料，不連任何主機
                    async System.Threading.Tasks.Task AssistantShots()
                    {
                        var (rep, targets) = await Services.AssistantSnapshotDemo.NetReportAsync();
                        vm.NavigateCommand.Execute("netcheck");
                        vm.Assistant.ShowReport(rep, targets);
                        await Shot("netcheck");
                        vm.NavigateCommand.Execute("dashboard");
                        vm.Assistant.IsOpen = true;
                        await System.Threading.Tasks.Task.Delay(1500);      // 開面板會探一次狀態 → 等它結束再放示範
                        vm.Assistant.LoadDemo(rep, targets);
                        vm.Assistant.SetStateForDemo(Services.LaunchState.Ready);
                        await Shot("assistant_panel");
                        vm.Assistant.Messages.Clear();
                        vm.Assistant.SetStateForDemo(Services.LaunchState.Unreachable);
                        await Shot("assistant_launch");
                        vm.Assistant.SetStateForDemo(Services.LaunchState.Production);
                        await Shot("assistant_launch_A");
                        vm.Assistant.SetStateForDemo(Services.LaunchState.Starting, 55, "約 2 分鐘");
                        await Shot("assistant_launch_B");
                        vm.Assistant.SetStateForDemo(Services.LaunchState.Solved);
                        await Shot("assistant_launch_D");
                        vm.Assistant.IsOpen = false;
                        vm.Assistant.ShowWiring(Services.AssistantSnapshotDemo.Wiring());
                        vm.NavigateCommand.Execute("wiring");
                        await Shot("wiring");
                    }
                    var so = System.Array.IndexOf(args, "--snapshot-only");
                    // 裝機設定 ① 相機格子（上排顯示一鍵取像名稱 M4_6，2026-12-08）：不掃描，只看格子版面
                    if (so >= 0 && so + 1 < args.Length && args[so + 1] == "setupcams")
                    {
                        vm.NavigateCommand.Execute("setup");
                        vm.Setup.GoCommand.Execute("cameras");
                        await Shot("setup_cameras_names");
                        Done();
                        return;
                    }
                    // 裝機設定「取像與看圖」（2026-12-29）：連 appsettings 寫的代理讀圖，不按套用；截首頁 / 縮圖 / 整張原圖 / Log
                    if (so >= 0 && so + 1 < args.Length && args[so + 1] == "setupcapture")
                    {
                        vm.NavigateCommand.Execute("setup");
                        await Shot("setup_home");
                        var cap = vm.Setup.Capture;
                        vm.Setup.GoCommand.Execute("capture");
                        await System.Threading.Tasks.Task.Delay(4000);
                        await Shot("capture_page");
                        cap.SliceNo = cap.Slices.Count > 1 ? cap.Slices[1].No + 1 : 1;
                        await System.Threading.Tasks.Task.Delay(3000);
                        cap.PickCommand.Execute("none"); cap.ToggleModuleCommand.Execute(cap.Modules[0]);
                        cap.SaveOn = true; cap.OnlyPicked = true;
                        await System.Threading.Tasks.Task.Delay(3000);
                        await Shot("capture_only_m1");
                        if (cap.Thumbs.Count > 0)
                        {
                            await cap.OpenFullAsync(cap.Thumbs[0]);
                            await System.Threading.Tasks.Task.Delay(1500);
                            await Shot("capture_full");
                            cap.CloseFullCommand.Execute(null);
                        }
                        cap.Guide = true; cap.GuideNextCommand.Execute(null); cap.GuideNextCommand.Execute(null);
                        await System.Threading.Tasks.Task.Delay(500);
                        await Shot("capture_guide");
                        cap.Guide = false;
                        cap.SetSideCommand.Execute("down");
                        await System.Threading.Tasks.Task.Delay(3000);
                        await Shot("capture_side_down");
                        await cap.OpenLogAsync(cap.Logs[1]);
                        await Shot("capture_log");
                        Done();
                        return;
                    }
                    // 裝機設定首頁「機台對照」（2026-12-08）：示範差異卡 + 問位置（不連任何主機）
                    if (so >= 0 && so + 1 < args.Length && args[so + 1] == "setuphome")
                    {
                        vm.NavigateCommand.Execute("setup");
                        vm.Setup.GoCommand.Execute("home");
                        vm.Setup.ShowDemo(ask: false);
                        await Shot("setup_home_cards");
                        vm.Setup.ShowDemo(ask: true);
                        await Shot("setup_home_ask");
                        Done();
                        return;
                    }
                    if (so >= 0 && so + 1 < args.Length && args[so + 1] == "assistant")
                    {
                        await AssistantShots();
                        Done();
                        return;
                    }
                    // 機台狀況：綠 / 黃 / 紅三種情境 × A / B 主題（燈列在主控台、細項在 health 頁）
                    if (healthShots)
                    {
                        var mw = (MainWindow)win;
                        foreach (var (variant, console) in new[] { ("A", true), ("B", false) })
                        {
                            mw.SetVariant(console);
                            var t0 = new System.DateTime(2026, 12, 8, 9, 0, 0);
                            foreach (var sc in new[] { "green", "yellow", "red" })
                            {
                                HealthSnapshotDemo.Feed(services.Health, services.Config, sc, t0);
                                t0 = t0.AddMinutes(5);
                                await System.Threading.Tasks.Task.Delay(300);
                                vm.NavigateCommand.Execute("dashboard");
                                await Shot($"health_{variant}_{sc}_strip");
                                var target = sc == "red" ? vm.Health.Nodes.FirstOrDefault(n => n.Level == HealthLevel.Bad)
                                           : sc == "yellow" ? vm.Health.Nodes.FirstOrDefault(n => n.Level == HealthLevel.Warn)
                                           : vm.Health.Nodes.FirstOrDefault(n => n.Key == "switch");
                                vm.Health.OpenCommand.Execute(target);
                                await Shot($"health_{variant}_{sc}_detail");
                            }
                        }
                        Done();
                        return;
                    }
                    // 主控台：等心跳判定（測試設定的節點連不上 → 異常卡）
                    vm.NavigateCommand.Execute("dashboard");
                    await System.Threading.Tasks.Task.Delay(24000);   // 啟動寬限 15 s + 巡檢 5 s + 自動檢查
                    await Shot("dash_issues");
                    vm.NavigateCommand.Execute("autotune");
                    await Shot("autotune_overview");
                    vm.NavigateCommand.Execute("settings");
                    await Shot("settings_status");
                    // 系統設定 → 備份還原（2026-12-09）：機台備份 / 軟體更新 / 映像檔 / 換新機台 四個子分頁
                    vm.SysSettings.TabIndex = 1;
                    foreach (var (sub, name) in new[] { (0, "settings_backup"), (2, "settings_backup_update"), (3, "settings_backup_image"), (4, "settings_backup_replace") })
                    {
                        vm.SysSettings.Backup.SubTab = sub;
                        await Shot(name);
                        // 視窗矮時下半部（步驟說明）在捲軸下面 → 捲到底再拍一張
                        var sv = Avalonia.VisualTree.VisualExtensions.GetVisualDescendants(win)
                            .OfType<Views.BackupRestoreView>().FirstOrDefault()?.Content as Avalonia.Controls.ScrollViewer;
                        if (sv is not null) { sv.ScrollToEnd(); await Shot(name + "_end"); sv.ScrollToHome(); }
                    }
                    vm.SysSettings.Backup.SubTab = 0;
                    vm.SysSettings.TabIndex = 0;
                    vm.NavigateCommand.Execute("autotune");
                    vm.Autotune.ShowApplyCommand.Execute(null);
                    await Shot("autotune_apply");
                    vm.Autotune.ShowOverviewCommand.Execute(null);
                    vm.NavigateCommand.Execute("workbench");
                    await Shot("workbench");
                    vm.NavigateCommand.Execute("step1");
                    await Shot("step1_review");
                    vm.NavigateCommand.Execute("sort");
                    await Shot("defect_sort");
                    vm.NavigateCommand.Execute("setup");
                    vm.Setup.GoCommand.Execute("overview");
                    await Shot("setup_0_overview");
                    vm.Setup.GoCommand.Execute("cameras");
                    await vm.Setup.ScanCommand.ExecuteAsync(null);
                    if (vm.Setup.Devices.Count > 0) vm.Setup.SelectedDevice = vm.Setup.Devices[0];
                    await Shot("setup_1_cameras");
                    vm.Setup.GoCommand.Execute("compute");
                    await Shot("setup_2_compute");
                    vm.Setup.GoCommand.Execute("hosts");
                    await vm.Setup.RefreshHostsCommand.ExecuteAsync(null);
                    for (int w = 0; w < 60 && (vm.Setup.HostsBusy || vm.Setup.HostCards.Count == 0); w++)
                        await System.Threading.Tasks.Task.Delay(500);   // 進頁面時已自動開始讀取 → 等它讀完再截
                    await Shot("setup_h_hosts");
                    var nicCard = System.Linq.Enumerable.FirstOrDefault(vm.Setup.HostCards, c => c.Nics.Count > 0);
                    if (nicCard is not null) { nicCard.Nics[0].EditCommand.Execute(null); await Shot("setup_h_nic_edit"); }
                    vm.Setup.GoCommand.Execute("degrade");
                    await vm.Setup.PlanDegradeCommand.ExecuteAsync("spark:IpSpark2");
                    await Shot("setup_d_degrade");
                    await AssistantShots();
                    Done();
                };
            }
        }

        base.OnFrameworkInitializationCompleted();
    }
}
