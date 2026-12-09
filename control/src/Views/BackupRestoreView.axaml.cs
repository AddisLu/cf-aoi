using System.Linq;
using Avalonia;
using Avalonia.Controls;
using Avalonia.Platform.Storage;
using CfAoiControl.ViewModels;

namespace CfAoiControl.Views;

public partial class BackupRestoreView : UserControl
{
    public BackupRestoreView() { InitializeComponent(); }

    // 選資料夾 / 選檔需要 TopLevel → 注入 ViewModel（保持 VM 平台無關）
    protected override void OnAttachedToVisualTree(VisualTreeAttachmentEventArgs e)
    {
        base.OnAttachedToVisualTree(e);
        if (DataContext is not BackupRestoreViewModel vm || TopLevel.GetTopLevel(this) is not { } top) return;
        vm.PickFolder = async title =>
        {
            var r = await top.StorageProvider.OpenFolderPickerAsync(new FolderPickerOpenOptions { Title = title, AllowMultiple = false });
            return r.FirstOrDefault()?.TryGetLocalPath();
        };
        vm.PickFile = async (title, patterns) =>
        {
            var r = await top.StorageProvider.OpenFilePickerAsync(new FilePickerOpenOptions
            {
                Title = title, AllowMultiple = false,
                FileTypeFilter = new[] { new FilePickerFileType(title) { Patterns = patterns } },
            });
            return r.FirstOrDefault()?.TryGetLocalPath();
        };
    }
}
