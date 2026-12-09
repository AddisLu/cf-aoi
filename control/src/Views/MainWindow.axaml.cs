using System;
using Avalonia;
using Avalonia.Controls;
using Avalonia.Markup.Xaml.Styling;

namespace CfAoiControl.Views;

public partial class MainWindow : Window
{
    public MainWindow()
    {
        InitializeComponent();
        Title = $"CF-AOI Control {AppVersion.Release}";
        if (this.FindControl<LayoutTransformControl>("UiScaleHost") is { } host)
            host.LayoutTransform = new Avalonia.Media.ScaleTransform(UiScale, UiScale);

        // A/B 外觀切換：抽換 Application.Resources 第一個 MergedDictionary（ThemeConsole/ThemeLab）。
        // 所有 View 以 DynamicResource 取 token → 即時換膚。
        if (this.FindControl<Button>("BtnVariantA") is { } a) a.Click += (_, _) => SetVariant(console: true);
        if (this.FindControl<Button>("BtnVariantB") is { } b) b.Click += (_, _) => SetVariant(console: false);
        if (this.FindControl<TextBlock>("VersionText") is { } v) v.Text = $"CF-AOI Control {AppVersion.Release}";
    }

    /// <summary>整體放大倍率（2026-12-09 Addis：字太小）。CFAOI_UI_SCALE=1.0~1.6 可改。</summary>
    public static double UiScale { get; } =
        double.TryParse(Environment.GetEnvironmentVariable("CFAOI_UI_SCALE"), System.Globalization.NumberStyles.Float,
                        System.Globalization.CultureInfo.InvariantCulture, out var s) && s >= 1.0 && s <= 1.6 ? s : 1.2;

    public void SetVariant(bool console)
    {
        var app = Application.Current;
        if (app is null) return;

        var uri = new Uri(console
            ? "avares://CfAoiControl/Styles/ThemeConsole.axaml"
            : "avares://CfAoiControl/Styles/ThemeLab.axaml");
        var theme = new ResourceInclude(uri) { Source = uri };

        app.RequestedThemeVariant = console ? Avalonia.Styling.ThemeVariant.Dark : Avalonia.Styling.ThemeVariant.Light;
        var md = app.Resources.MergedDictionaries;
        if (md.Count > 0) md[0] = theme; else md.Add(theme);

        // 視窗背景非 token 控制項 → 直接更新；分段鈕 active 狀態
        if (this.FindControl<Button>("BtnVariantA") is { } a) a.Classes.Set("active", console);
        if (this.FindControl<Button>("BtnVariantB") is { } b) b.Classes.Set("active", !console);
    }
}
