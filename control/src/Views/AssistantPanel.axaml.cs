using System;
using System.IO;
using System.Linq;
using System.Threading.Tasks;
using Avalonia.Controls;
using Avalonia.Input;
using Avalonia.Interactivity;
using Avalonia.Markup.Xaml;
using Avalonia.Platform.Storage;
using CfAoiControl.ViewModels;

namespace CfAoiControl.Views;

public partial class AssistantPanel : UserControl
{
    public AssistantPanel()
    {
        InitializeComponent();
        if (this.FindControl<Button>("BtnAttach") is { } b) b.Click += async (_, _) => await PickFileAsync();
        // Ctrl+V：剪貼簿有圖片 → 當截圖附上；沒有 → 讓輸入框照常貼文字
        AddHandler(KeyDownEvent, OnKeyDown, RoutingStrategies.Tunnel);
        if (this.FindControl<TextBox>("AskBox") is { } box)
            box.KeyDown += (_, e) => { if (e.Key == Key.Enter && Vm is { } vm) { vm.SendCommand.Execute(null); e.Handled = true; } };
        DataContextChanged += (_, _) =>
        {
            if (Vm is { } vm)
                vm.Messages.CollectionChanged += (_, _) =>
                    Avalonia.Threading.Dispatcher.UIThread.Post(() => this.FindControl<ScrollViewer>("ChatScroll")?.ScrollToEnd(),
                                                                Avalonia.Threading.DispatcherPriority.Background);
        };
    }

    private void InitializeComponent() => AvaloniaXamlLoader.Load(this);
    private AssistantViewModel? Vm => DataContext as AssistantViewModel;

    private async void OnKeyDown(object? sender, KeyEventArgs e)
    {
        if (e.Key != Key.V || !e.KeyModifiers.HasFlag(KeyModifiers.Control) || Vm is null) return;
        var clip = TopLevel.GetTopLevel(this)?.Clipboard;
        if (clip is null) return;
        string[] formats;
        try { formats = await clip.GetFormatsAsync(); } catch { return; }
        foreach (var f in new[] { "PNG", "image/png", "public.png", "image/jpeg" })
        {
            if (!formats.Contains(f)) continue;
            e.Handled = true;
            try
            {
                if (await clip.GetDataAsync(f) is byte[] bytes) { Vm.Attach(bytes); return; }
            }
            catch { /* 讀不到 → 走檔案 */ }
        }
        if (formats.Contains(DataFormats.Files))
        {
            try
            {
                if (await clip.GetDataAsync(DataFormats.Files) is System.Collections.Generic.IEnumerable<IStorageItem> items
                    && items.OfType<IStorageFile>().FirstOrDefault() is { } file && IsImage(file.Name))
                {
                    e.Handled = true;
                    await using var s = await file.OpenReadAsync();
                    using var ms = new MemoryStream();
                    await s.CopyToAsync(ms);
                    Vm.Attach(ms.ToArray());
                }
            }
            catch { /* 忽略 */ }
        }
    }

    private static bool IsImage(string name) =>
        name.EndsWith(".png", StringComparison.OrdinalIgnoreCase) || name.EndsWith(".jpg", StringComparison.OrdinalIgnoreCase)
        || name.EndsWith(".jpeg", StringComparison.OrdinalIgnoreCase);

    private async Task PickFileAsync()
    {
        var top = TopLevel.GetTopLevel(this);
        if (top is null || Vm is null) return;
        var files = await top.StorageProvider.OpenFilePickerAsync(new FilePickerOpenOptions
        {
            Title = "選截圖",
            AllowMultiple = false,
            FileTypeFilter = new[] { new FilePickerFileType("截圖") { Patterns = new[] { "*.png", "*.jpg", "*.jpeg" } } },
        });
        if (files.FirstOrDefault() is not { } f) return;
        await using var s = await f.OpenReadAsync();
        using var ms = new MemoryStream();
        await s.CopyToAsync(ms);
        Vm.Attach(ms.ToArray());
    }
}
