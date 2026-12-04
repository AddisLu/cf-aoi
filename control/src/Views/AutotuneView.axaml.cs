using System;
using Avalonia.Controls;
using Avalonia.Threading;
using CfAoiControl.Controls;
using CfAoiControl.ViewModels;

namespace CfAoiControl.Views;

/// <summary>自動調整頁：把 ViewModel 的檢查修正資料推給自繪的整條影像 / 曲線控制項（它們不走 binding）。</summary>
public partial class AutotuneView : UserControl
{
    private AutotuneViewModel? _vm;

    public AutotuneView()
    {
        InitializeComponent();
        var strip = this.FindControl<AutotuneStripView>("Strip")!;
        strip.ChipSelected += i => _vm?.SelectChip(i);
        strip.ChipEdited += (i, box) => _vm?.EditChipBox(i, box);
        DataContextChanged += (_, _) =>
        {
            if (_vm is not null) _vm.ReviewDataChanged -= OnReviewData;
            _vm = DataContext as AutotuneViewModel;
            if (_vm is not null) _vm.ReviewDataChanged += OnReviewData;
            OnReviewData();
        };
    }

    private Avalonia.Media.Imaging.Bitmap? _shownBmp;

    private void OnReviewData()
    {
        if (!Dispatcher.UIThread.CheckAccess()) { Dispatcher.UIThread.Post(OnReviewData); return; }
        var strip = this.FindControl<AutotuneStripView>("Strip");
        if (strip is null || _vm is null) return;
        if (!ReferenceEquals(_shownBmp, _vm.Preview))
        {
            _shownBmp = _vm.Preview;
            strip.SetImage(_vm.Preview, _vm.PreviewScaleX, _vm.PreviewScaleY);
        }
        strip.ShowChips = _vm.ShowChips;
        strip.ShowIoi = _vm.ShowIoi;
        strip.ShowCandidates = _vm.ShowCandidates;
        strip.ShowArtifacts = _vm.ShowArtifacts;
        strip.SetData(_vm.Detail, _vm.EditChips, _vm.EditTh, _vm.EditedChipIdx, _vm.SelectedChip);

        var dark = AtCcdItem.Res("OvDark", "#4FA8E8");
        var bright = AtCcdItem.Res("OvBright", "#F25540");
        this.FindControl<AutotuneCurveView>("CurveDark")?.SetCurve(_vm.CurveDarkPts, _vm.HasChip ? _vm.DarkTh : double.NaN, dark);
        this.FindControl<AutotuneCurveView>("CurveBright")?.SetCurve(_vm.CurveBrightPts, _vm.HasChip ? _vm.BrightTh : double.NaN, bright);
    }
}
