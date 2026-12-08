using System;
using System.ComponentModel;
using Avalonia;
using Avalonia.Controls;
using Avalonia.Threading;
using CfAoiControl.ViewModels;
using CfAoiControl.Views.Controls;

namespace CfAoiControl.Views;

/// <summary>裝機設定。首頁「機台對照」的 3D 圖（WebView2）在這裡和 ViewModel 接起來：
/// ViewModel.Post3D → WebView2Host.Post；網頁訊息 → ViewModel.On3DMessage。
/// 3D 是原生視窗、會蓋住 Avalonia 浮動面板 → 小助手打開時先藏起來。</summary>
public partial class SetupView : UserControl
{
    private SetupViewModel? _vm;
    private INotifyPropertyChanged? _assistant;

    public SetupView()
    {
        InitializeComponent();
        View3D.MessageReceived += json => Dispatcher.UIThread.Post(() => _vm?.On3DMessage(json));
        View3D.Failed += why => Dispatcher.UIThread.Post(() =>
        {
            if (_vm is not null) _vm.Use3D = false;
            Why2D.Text = "（3D 圖無法顯示：" + why + "）";
        });
    }

    protected override void OnDataContextChanged(EventArgs e)
    {
        base.OnDataContextChanged(e);
        if (_vm is not null) _vm.Post3D -= OnPost3D;
        _vm = DataContext as SetupViewModel;
        if (_vm is null) return;
        _vm.Post3D += OnPost3D;
        _vm.PropertyChanged += (_, pe) => { if (pe.PropertyName is nameof(SetupViewModel.Use3D) or nameof(SetupViewModel.Screen)) Sync3DVisible(); };
        _vm.Use3D = WebView2Host.IsSupported;
        if (!_vm.Use3D) Why2D.Text = "（3D 圖無法顯示：" + WebView2Host.WhyNot + "）";
        Sync3DVisible();
    }

    private void OnPost3D(string json) => Dispatcher.UIThread.Post(() => View3D.Post(json));

    protected override void OnAttachedToVisualTree(VisualTreeAttachmentEventArgs e)
    {
        base.OnAttachedToVisualTree(e);
        // 小助手（MainWindowViewModel.Assistant.IsOpen）打開 → 3D 暫時隱藏（airspace）
        if (TopLevel.GetTopLevel(this)?.DataContext is MainWindowViewModel mw)
        {
            _assistant = mw.Assistant;
            _assistant.PropertyChanged += OnAssistantChanged;
            Sync3DVisible();
        }
    }

    protected override void OnDetachedFromVisualTree(VisualTreeAttachmentEventArgs e)
    {
        if (_assistant is not null) _assistant.PropertyChanged -= OnAssistantChanged;
        _assistant = null;
        base.OnDetachedFromVisualTree(e);
    }

    private void OnAssistantChanged(object? s, PropertyChangedEventArgs e)
    {
        if (e.PropertyName == "IsOpen") Sync3DVisible();
    }

    private void Sync3DVisible()
    {
        var open = TopLevel.GetTopLevel(this)?.DataContext is MainWindowViewModel mw && mw.Assistant.IsOpen;
        // 不在首頁時也藏起來（原生視窗不會跟著父層 IsVisible 立刻消失）
        View3D.IsVisible = (_vm?.Use3D ?? false) && (_vm?.IsHome ?? false) && !open;
    }
}
