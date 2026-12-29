using Avalonia;
using Avalonia.Controls;
using Avalonia.Interactivity;
using Avalonia.Threading;
using Avalonia.VisualTree;
using CfAoiControl.ViewModels;

namespace CfAoiControl.Views;

/// <summary>裝機設定「取像與看圖」。</summary>
public partial class SetupCaptureView : UserControl
{
    public SetupCaptureView()
    {
        InitializeComponent();
        // Log 看最新的：文字一換就捲到最後
        LogBox.PropertyChanged += (_, e) => { if (e.Property == TextBox.TextProperty) Dispatcher.UIThread.Post(() => LogBox.CaretIndex = LogBox.Text?.Length ?? 0, DispatcherPriority.Background); };
    }

    private void OnFit(object? s, RoutedEventArgs e) => FullView.Fit();

    private void OnBack(object? s, RoutedEventArgs e)
    {
        if (this.FindAncestorOfType<SetupView>()?.DataContext is SetupViewModel vm) vm.GoCommand.Execute("home");
    }
}
