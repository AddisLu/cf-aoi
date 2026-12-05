using Avalonia.Controls;

namespace CfAoiControl.Views;

/// <summary>裝機設定頁（⓪ 總覽 / ① 相機 IP 與綁定 / ② 運算分配）；全部走 binding，無 code-behind 邏輯。</summary>
public partial class SetupView : UserControl
{
    public SetupView() => InitializeComponent();
}
