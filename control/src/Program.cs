using Avalonia;
using System;
using CfAoiControl.Services;

namespace CfAoiControl;

sealed class Program
{
    // Initialization code. Don't use any Avalonia, third-party APIs or any
    // SynchronizationContext-reliant code before AppMain is called: things aren't initialized
    // yet and stuff might break.
    [STAThread]
    public static int Main(string[] args)
    {
        // 無頭跨程式對齊驗證（Verification 2/3/4）；不啟動 GUI。
        if (Array.IndexOf(args, "--selftest") >= 0)
            return SelfTest.RunAsync(args).GetAwaiter().GetResult();

        // 只能開一個 Control（2026-12-09 事故：開了兩個 → 互搶機台連線 → 自動復原輪流重開四台）。
        // 已經開著 → 把原本的視窗叫到前面，這次不開。截圖 / 示範等工具模式（--snapshot、--demo…、--allow-second）不受限。
        bool tool = System.Linq.Enumerable.Any(args, a => a.StartsWith("--snapshot") || a.StartsWith("--demo") || a == "--allow-second");
        using var single = new System.Threading.Mutex(true, @"Local\CfAoiControl.SingleInstance", out bool first);
        if (!first && !tool)
        {
            ActivateExisting();
            return 2;
        }
        BuildAvaloniaApp().StartWithClassicDesktopLifetime(args);
        return 0;
    }

    private static void ActivateExisting()
    {
        if (!OperatingSystem.IsWindows()) return;
        var me = System.Diagnostics.Process.GetCurrentProcess();
        foreach (var p in System.Diagnostics.Process.GetProcessesByName(me.ProcessName))
        {
            if (p.Id == me.Id || p.MainWindowHandle == IntPtr.Zero) continue;
            ShowWindow(p.MainWindowHandle, 9);           // SW_RESTORE（縮小了也叫回來）
            SetForegroundWindow(p.MainWindowHandle);
            return;
        }
    }
    [System.Runtime.InteropServices.DllImport("user32.dll")] private static extern bool ShowWindow(IntPtr h, int cmd);
    [System.Runtime.InteropServices.DllImport("user32.dll")] private static extern bool SetForegroundWindow(IntPtr h);

    // Avalonia configuration, don't remove; also used by visual designer.
    public static AppBuilder BuildAvaloniaApp()
        => AppBuilder.Configure<App>()
            .UsePlatformDetect()
            .WithInterFont()
            .LogToTrace();
}
