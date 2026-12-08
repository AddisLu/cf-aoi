using System;
using System.Collections.Generic;
using System.IO;
using System.Runtime.InteropServices;
using System.Threading.Tasks;
using Avalonia;
using Avalonia.Controls;
using Avalonia.Platform;
using Avalonia.Threading;

namespace CfAoiControl.Views.Controls;

/// <summary>
/// 內嵌 Edge WebView2（Windows 11 內建執行環境，FAB 離線可用）顯示程式目錄 docs/ 底下的本機網頁（2026-12-08：裝機設定全機接線圖 setup3d.html）。
///   - 只開 https://cfaoi.local/（對應到程式目錄 docs\），其他網址、開新視窗一律擋；關掉開發者工具、右鍵選單、縮放、瀏覽器快捷鍵。
///   - 使用者資料夾 %LOCALAPPDATA%\CfAoiControl\WebView2（程式目錄可能沒有寫入權限）。
///   - 和網頁對話：<see cref="Post"/> 送 JSON；網頁 chrome.webview.postMessage → <see cref="MessageReceived"/>。
///     網頁送 {type:'ready'} 前送的訊息先排隊，ready 後依序補送。
///   - 不能用時（非 Windows、沒有執行環境、截圖模式）<see cref="IsSupported"/> = false → 畫面改顯示 2D 替代內容。
///   - 這是原生視窗：會蓋在 Avalonia 的浮動面板上面（airspace）→ 打開小助手 / 對話框時把 IsVisible 設 false。
/// </summary>
public sealed class WebView2Host : NativeControlHost
{
    public const string HostName = "cfaoi.local";

    public static readonly StyledProperty<string> PageProperty =
        AvaloniaProperty.Register<WebView2Host, string>(nameof(Page), "setup3d.html");
    /// <summary>docs\ 底下的檔名。</summary>
    public string Page { get => GetValue(PageProperty); set => SetValue(PageProperty, value); }

    /// <summary>網頁送來的 JSON 字串。</summary>
    public event Action<string>? MessageReceived;
    /// <summary>初始化失敗（原因給人看）。畫面可改顯示 2D 替代內容。</summary>
    public event Action<string>? Failed;

    /// <summary>截圖模式（--snapshot）設 true：RenderTargetBitmap 拍不到原生視窗 → 直接用替代內容。</summary>
    public static bool ForceFallback { get; set; }

    private static bool? _supported;
    private static string _why = "";
    /// <summary>這台能不能用 WebView2（Windows + 有執行環境 + 沒有強制替代）。第一次呼叫會查執行環境版本。</summary>
    public static bool IsSupported
    {
        get
        {
            if (ForceFallback) { _why = "截圖模式"; return false; }
            if (_supported is bool b) return b;
            if (!OperatingSystem.IsWindows()) { _why = "不是 Windows"; return (_supported = false).Value; }
            try
            {
                var v = Microsoft.Web.WebView2.Core.CoreWebView2Environment.GetAvailableBrowserVersionString();
                _supported = !string.IsNullOrEmpty(v);
                _why = _supported.Value ? "" : "沒有 WebView2 執行環境";
            }
            catch (Exception ex) { _supported = false; _why = "沒有 WebView2 執行環境（" + ex.Message + "）"; }
            return _supported.Value;
        }
    }
    public static string WhyNot => _why;
    public static string DocsDir => Path.Combine(AppContext.BaseDirectory, "docs");
    public static string UserDataDir => Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData), "CfAoiControl", "WebView2");

    /// <summary>目前走到哪一步（除錯 / --capture3d 紀錄用）。</summary>
    public string State { get; private set; } = "未建立";
    private IntPtr _hwnd;
    private Microsoft.Web.WebView2.Core.CoreWebView2Controller? _ctl;
    private bool _ready;
    private readonly List<string> _queue = new();

    /// <summary>送一則 JSON 給網頁（還沒 ready → 排隊）。</summary>
    public void Post(string json)
    {
        if (_ready && _ctl is not null) { try { _ctl.CoreWebView2.PostWebMessageAsJson(json); } catch { /* 頁面重載中 */ } }
        else { _queue.Add(json); if (_queue.Count > 50) _queue.RemoveAt(0); }
    }

    /// <summary>把目前畫面存成 PNG（--snapshot 以外的驗證用；拍不到回 false）。</summary>
    public async Task<bool> CaptureAsync(string path)
    {
        if (_ctl is null) return false;
        await using var fs = File.Create(path);
        await _ctl.CoreWebView2.CapturePreviewAsync(Microsoft.Web.WebView2.Core.CoreWebView2CapturePreviewImageFormat.Png, fs);
        return true;
    }

    protected override IPlatformHandle CreateNativeControlCore(IPlatformHandle parent)
    {
        // 子視窗由 Avalonia 建（它會處理重新掛載 / 換父視窗）；WebView2 掛在它底下
        var h = base.CreateNativeControlCore(parent);
        if (!OperatingSystem.IsWindows() || !IsSupported) return h;
        _hwnd = h.Handle;
        var gen = ++_gen;
        State = "原生視窗已建立";
        Dispatcher.UIThread.Post(async () => await InitAsync(gen), DispatcherPriority.Background);
        return h;
    }

    private int _gen;
    private static Microsoft.Web.WebView2.Core.CoreWebView2Environment? _env;

    private async Task InitAsync(int gen)
    {
        try
        {
            Directory.CreateDirectory(UserDataDir);
            _env ??= await Microsoft.Web.WebView2.Core.CoreWebView2Environment.CreateAsync(null, UserDataDir);
            if (gen != _gen || _hwnd == IntPtr.Zero) return;        // 等的期間原生視窗被換掉 → 交給新的那一輪
            State = "執行環境 " + _env.BrowserVersionString;
            var hwnd = _hwnd;
            var ctl = await _env.CreateCoreWebView2ControllerAsync(hwnd);
            if (gen != _gen) { try { ctl.Close(); } catch { } return; }
            _ctl = ctl;
            State = "控制器已建立";
            var w = _ctl.CoreWebView2;
            var s = w.Settings;
            s.AreDevToolsEnabled = false;
            s.AreDefaultContextMenusEnabled = false;
            s.IsZoomControlEnabled = false;
            s.IsStatusBarEnabled = false;
            s.AreBrowserAcceleratorKeysEnabled = false;
            s.IsPasswordAutosaveEnabled = false;
            s.IsGeneralAutofillEnabled = false;
            w.SetVirtualHostNameToFolderMapping(HostName, DocsDir, Microsoft.Web.WebView2.Core.CoreWebView2HostResourceAccessKind.DenyCors);
            w.NavigationStarting += (_, e) =>
            {
                if (!e.Uri.StartsWith($"https://{HostName}/", StringComparison.OrdinalIgnoreCase)) e.Cancel = true;
            };
            w.NewWindowRequested += (_, e) => e.Handled = true;
            w.WebMessageReceived += (_, e) =>
            {
                string json;
                try { json = e.WebMessageAsJson; } catch { return; }
                if (json.Contains("\"type\":\"ready\""))
                {
                    _ready = true;
                    State = "網頁就緒";
                    foreach (var q in _queue) { try { w.PostWebMessageAsJson(q); } catch { } }
                    _queue.Clear();
                }
                MessageReceived?.Invoke(json);
            };
            w.ProcessFailed += (_, e) => { _ready = false; Failed?.Invoke("網頁程序停止：" + e.ProcessFailedKind); };
            Resize();
            if (!File.Exists(Path.Combine(DocsDir, Page))) { Failed?.Invoke($"找不到 docs\\{Page}"); return; }
            w.Navigate($"https://{HostName}/{Page}");
            State = "載入 " + Page;
        }
        catch (Exception ex)
        {
            if (gen != _gen) return;                                // 舊的一輪（視窗已換）失敗不算
            State = "失敗：" + ex.Message; Failed?.Invoke("WebView2 啟動失敗：" + ex.Message);
        }
    }

    protected override void OnPropertyChanged(AvaloniaPropertyChangedEventArgs change)
    {
        base.OnPropertyChanged(change);
        if (change.Property == BoundsProperty) Dispatcher.UIThread.Post(Resize, DispatcherPriority.Render);
        if (change.Property == IsVisibleProperty && _ctl is not null) _ctl.IsVisible = IsVisible;
    }

    private void Resize()
    {
        if (_ctl is null || _hwnd == IntPtr.Zero || !OperatingSystem.IsWindows()) return;
        // 原生子視窗的大小由 Avalonia 排版；WebView 填滿它（GetClientRect = 實際像素，不用自己乘 DPI）
        if (GetClientRect(_hwnd, out var r))
            _ctl.Bounds = new System.Drawing.Rectangle(0, 0, Math.Max(1, r.Right - r.Left), Math.Max(1, r.Bottom - r.Top));
    }

    protected override void DestroyNativeControlCore(IPlatformHandle control)
    {
        _ready = false;
        _gen++;
        try { _ctl?.Close(); } catch { }
        _ctl = null;
        _hwnd = IntPtr.Zero;
        base.DestroyNativeControlCore(control);
    }

    // ── Win32 ──
    private const int WS_CHILD = 0x40000000, WS_VISIBLE = 0x10000000, WS_CLIPCHILDREN = 0x02000000;
    [StructLayout(LayoutKind.Sequential)] private struct RECT { public int Left, Top, Right, Bottom; }
    [DllImport("user32.dll", CharSet = CharSet.Unicode, SetLastError = true)]
    private static extern IntPtr CreateWindowExW(int exStyle, string cls, string name, int style, int x, int y, int w, int h,
                                                 IntPtr parent, IntPtr menu, IntPtr inst, IntPtr param);
    [DllImport("user32.dll")] private static extern bool DestroyWindow(IntPtr h);
    [DllImport("user32.dll")] private static extern bool GetClientRect(IntPtr h, out RECT r);
}
