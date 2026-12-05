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
            var services = AppServices.Build();   // 讀 appsettings.json + 組裝服務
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
            // --snapshot <資料夾>：裝機設定三畫面依序截圖成 PNG 後結束（操作手冊 / 遠端驗證版面用；
            // 只用 Avalonia 內建 RenderTargetBitmap，Windows / Linux 相同，不需額外套件）
            var sn = System.Array.IndexOf(args, "--snapshot");
            if (sn >= 0 && sn + 1 < args.Length)
            {
                var dir = args[sn + 1];
                var win = desktop.MainWindow;
                win.Width = 1600; win.Height = 1000;
                win.Opened += async (_, _) =>
                {
                    System.IO.Directory.CreateDirectory(dir);
                    async System.Threading.Tasks.Task Shot(string name)
                    {
                        await System.Threading.Tasks.Task.Delay(900);
                        var px = new PixelSize((int)win.Bounds.Width, (int)win.Bounds.Height);
                        using var bmp = new Avalonia.Media.Imaging.RenderTargetBitmap(px);
                        bmp.Render(win);
                        bmp.Save(System.IO.Path.Combine(dir, name + ".png"));
                    }
                    // 主控台：等心跳判定（測試設定的節點連不上 → 異常卡）
                    vm.NavigateCommand.Execute("dashboard");
                    await System.Threading.Tasks.Task.Delay(24000);   // 啟動寬限 15 s + 巡檢 5 s + 自動檢查
                    await Shot("dash_issues");
                    vm.NavigateCommand.Execute("autotune");
                    await Shot("autotune_overview");
                    vm.NavigateCommand.Execute("settings");
                    await Shot("settings_status");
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
                    desktop.Shutdown();
                };
            }
        }

        base.OnFrameworkInitializationCompleted();
    }
}
