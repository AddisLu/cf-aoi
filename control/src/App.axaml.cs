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
        }

        base.OnFrameworkInitializationCompleted();
    }
}
