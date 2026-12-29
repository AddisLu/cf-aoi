using System;
using System.Globalization;
using Avalonia.Controls;
using Avalonia.Data.Converters;
using Avalonia.Media;
using CfAoiControl.Services;

namespace CfAoiControl.Converters;

/// <summary>bool → 綠/紅（連線狀態燈）。</summary>
public sealed class BoolToGreenRedConverter : IValueConverter
{
    public static readonly BoolToGreenRedConverter Instance = new();
    public object Convert(object? v, Type t, object? p, CultureInfo c)
        => v is true ? ThemeBrush.Get("Ok", "#1E8A5A") : ThemeBrush.Get("Bad", "#D0202E");
    public object ConvertBack(object? v, Type t, object? p, CultureInfo c) => throw new NotSupportedException();
}

/// <summary>LogLevel → 文字顏色。改用主題色（2026-12-05）：原本固定 紅 / 藍 / 黑（白底用），
/// 深色主題下藍字與黑字幾乎看不見。錯誤 = Bad、警告 = Warn、一般 = Txt2；A/B 主題切換自動跟著變。</summary>
public sealed class LogLevelToBrushConverter : IValueConverter
{
    public static readonly LogLevelToBrushConverter Instance = new();
    private static IBrush Res(string key, Color fallback)
        => Avalonia.Application.Current?.TryFindResource(key, out var r) == true && r is IBrush b ? b : new SolidColorBrush(fallback);
    public object Convert(object? v, Type t, object? p, CultureInfo c) => v switch
    {
        LogLevel.Error   => Res("Bad", Color.Parse("#E85F4D")),
        LogLevel.Warning => Res("Warn", Color.Parse("#E5B045")),
        _                => Res("Txt2", Color.Parse("#C9CDD3")),
    };
    public object ConvertBack(object? v, Type t, object? p, CultureInfo c) => throw new NotSupportedException();
}

/// <summary>Sort 可執行 → Orange #FFA500，否則 DarkGray #A9A9A9（對應 legacy btnRun 狀態色）。</summary>
public sealed class CanSortToBrushConverter : IValueConverter
{
    public static readonly CanSortToBrushConverter Instance = new();
    public object Convert(object? v, Type t, object? p, CultureInfo c)
        => new SolidColorBrush(Color.Parse(v is true ? "#FFA500" : "#A9A9A9"));
    public object ConvertBack(object? v, Type t, object? p, CultureInfo c) => throw new NotSupportedException();
}

/// <summary>機台狀況燈號（HealthLevel）→ 主題色：正常 Ok、注意 Warn、異常 Bad、無資料 Txt3（灰）。</summary>
public sealed class HealthLevelToBrushConverter : IValueConverter
{
    public static readonly HealthLevelToBrushConverter Instance = new();
    public object Convert(object? v, Type t, object? p, CultureInfo c) => v switch
    {
        HealthLevel.Ok   => ThemeBrush.Get("Ok", "#42C57E"),
        HealthLevel.Warn => ThemeBrush.Get("Warn", "#E5B045"),
        HealthLevel.Bad  => ThemeBrush.Get("Bad", "#E85F4D"),
        _                => ThemeBrush.Get("Txt3", "#7A8089"),
    };
    public object ConvertBack(object? v, Type t, object? p, CultureInfo c) => throw new NotSupportedException();
}

/// <summary>燈號形狀（2026-12-20 操作介面改版）：狀態用「形狀＋顏色＋文字」三重表示，色弱或遠看也分得出來。
/// 正常 ● 圓、注意 ◆ 菱形、異常 ■ 方形、無資料 ○（外框圓，搭配 Stroke）。Path.Data 用；圖形固定 10×10。</summary>
public sealed class HealthLevelToShapeConverter : IValueConverter
{
    public static readonly HealthLevelToShapeConverter Instance = new();
    internal static readonly Geometry Circle  = Geometry.Parse("M 5,0 A 5,5 0 1 1 4.99,0 Z");
    internal static readonly Geometry Diamond = Geometry.Parse("M 5,0 L 10,5 L 5,10 L 0,5 Z");
    internal static readonly Geometry Square  = Geometry.Parse("M 0.5,0.5 L 9.5,0.5 L 9.5,9.5 L 0.5,9.5 Z");
    internal static readonly Geometry Ring    = Geometry.Parse("M 5,1 A 4,4 0 1 1 4.99,1 Z");
    public object Convert(object? v, Type t, object? p, CultureInfo c) => v switch
    {
        HealthLevel.Ok   => Circle,
        HealthLevel.Warn => Diamond,
        HealthLevel.Bad  => Square,
        _                => Ring,
    };
    public object ConvertBack(object? v, Type t, object? p, CultureInfo c) => throw new NotSupportedException();
}

/// <summary>連線燈形狀：true ● 圓（已連線）、false ■ 方形（斷線）。配 BoolToGreenRed 上色。</summary>
public sealed class BoolToShapeConverter : IValueConverter
{
    public static readonly BoolToShapeConverter Instance = new();
    public object Convert(object? v, Type t, object? p, CultureInfo c)
        => v is true ? HealthLevelToShapeConverter.Circle : HealthLevelToShapeConverter.Square;
    public object ConvertBack(object? v, Type t, object? p, CultureInfo c) => throw new NotSupportedException();
}

/// <summary>主題色（A/B 主題切換跟著變；找不到資源用後備色）。深色主題下不可用固定的黑 / 藍字（2026-12-05 對比修正）。</summary>
internal static class ThemeBrush
{
    public static IBrush Get(string key, string fallback)
        => Avalonia.Application.Current?.TryFindResource(key, out var r) == true && r is IBrush b ? b : new SolidColorBrush(Color.Parse(fallback));
}

/// <summary>達檢測上限 → 紅字，否則主文字色（DefectCnt 警示）。</summary>
public sealed class AtCapToBrushConverter : IValueConverter
{
    public static readonly AtCapToBrushConverter Instance = new();
    public object Convert(object? v, Type t, object? p, CultureInfo c)
        => v is true ? ThemeBrush.Get("Bad", "#E85F4D") : ThemeBrush.Get("Txt", "#E9EAEC");
    public object ConvertBack(object? v, Type t, object? p, CultureInfo c) => throw new NotSupportedException();
}

/// <summary>缺陷 Type → 顏色（亮=紅、暗=藍）。</summary>
public sealed class DefectTypeToBrushConverter : IValueConverter
{
    public static readonly DefectTypeToBrushConverter Instance = new();
    public object Convert(object? v, Type t, object? p, CultureInfo c)
        => (v as string)?.Contains("Bright") == true ? ThemeBrush.Get("OvBright", "#F25540") : ThemeBrush.Get("OvDark", "#4FA8E8");
    public object ConvertBack(object? v, Type t, object? p, CultureInfo c) => throw new NotSupportedException();
}

/// <summary>分類 → 邊框色（TrueDefect 紅 / Particle 綠 / 未分類 灰）。</summary>
public sealed class ClassToBorderBrushConverter : IValueConverter
{
    public static readonly ClassToBorderBrushConverter Instance = new();
    public object Convert(object? v, Type t, object? p, CultureInfo c) => (v as string) switch
    {
        "TrueDefect" => new SolidColorBrush(Color.Parse("#FF0000")),
        "Particle"   => new SolidColorBrush(Color.Parse("#00C000")),
        _            => new SolidColorBrush(Color.Parse("#A0A0A0")),
    };
    public object ConvertBack(object? v, Type t, object? p, CultureInfo c) => throw new NotSupportedException();
}

/// <summary>相機狀態 → 色碼（已綁定綠 / 待綁定琥珀 / 離線灰，對齊 mockup 語意）。接受 CamStatusKind 或其字串。</summary>
public sealed class CamStatusToBrushConverter : IValueConverter
{
    public static readonly CamStatusToBrushConverter Instance = new();
    public object Convert(object? v, Type t, object? p, CultureInfo c)
    {
        var s = v switch
        {
            Models.CamStatusKind.Bound   => "bound",
            Models.CamStatusKind.Unbound => "unbound",
            Models.CamStatusKind.Offline => "offline",
            string str                   => str,
            _                            => "",
        };
        return new SolidColorBrush(s switch
        {
            "bound" or "已綁定"   => Color.Parse("#2ecc71"),
            "unbound" or "待綁定" => Color.Parse("#E2A03B"),
            _                     => Color.Parse("#9AA6B3"),
        });
    }
    public object ConvertBack(object? v, Type t, object? p, CultureInfo c) => throw new NotSupportedException();
}

/// <summary>
/// 宣告槽的 live 狀態 → 色碼（Gap #21 join 結果）。沿用相機那組色系再加一個紅色告警：
///   已綁定·就位 綠 / MAC 不符 紅（插錯槽位）/ 離線 灰 / 已宣告·未綁 琥珀。
/// </summary>
public sealed class SlotBindToBrushConverter : IValueConverter
{
    public static readonly SlotBindToBrushConverter Instance = new();
    public object Convert(object? v, Type t, object? p, CultureInfo c) =>
        new SolidColorBrush(v switch
        {
            ViewModels.SlotBindKind.Bound       => Color.Parse("#2ecc71"),   // 綠：就位
            ViewModels.SlotBindKind.MacMismatch => Color.Parse("#d1342f"),   // 紅：插錯槽位
            ViewModels.SlotBindKind.Offline     => Color.Parse("#9AA6B3"),   // 灰：該在卻不在
            _                                   => Color.Parse("#E2A03B"),   // 琥珀：已宣告·未綁
        });
    public object ConvertBack(object? v, Type t, object? p, CultureInfo c) => throw new NotSupportedException();
}

/// <summary>字串非空 → true。用於「有告警才顯示該列」的 IsVisible。</summary>
public sealed class NotEmptyToBoolConverter : IValueConverter
{
    public static readonly NotEmptyToBoolConverter Instance = new();
    public object Convert(object? v, Type t, object? p, CultureInfo c)
        => !string.IsNullOrWhiteSpace(v as string);
    public object ConvertBack(object? v, Type t, object? p, CultureInfo c) => throw new NotSupportedException();
}

/// <summary>bool 反相（true→false）。用於 IsVisible 切換。</summary>
public sealed class InverseBoolConverter : IValueConverter
{
    public static readonly InverseBoolConverter Instance = new();
    public object Convert(object? v, Type t, object? p, CultureInfo c) => v is not true;
    public object ConvertBack(object? v, Type t, object? p, CultureInfo c) => v is not true;
}

/// <summary>工作台：槽位狀態 → 左框色（綠=已綁 琥珀=未綁 紅=MAC不符 灰=離線/空）。</summary>
public sealed class SlotKindToBrushConverter : IValueConverter
{
    public static readonly SlotKindToBrushConverter Instance = new();
    public object Convert(object? v, Type t, object? p, CultureInfo c) => v switch
    {
        ViewModels.SlotBindKind.Bound       => new SolidColorBrush(Color.Parse("#16a34a")),
        ViewModels.SlotBindKind.MacMismatch => new SolidColorBrush(Color.Parse("#dc2626")),
        ViewModels.SlotBindKind.Declared    => new SolidColorBrush(Color.Parse("#d97706")),
        _                                   => new SolidColorBrush(Color.Parse("#9ca3af")),
    };
    public object ConvertBack(object? v, Type t, object? p, CultureInfo c) => throw new NotSupportedException();
}

/// <summary>工作台：步驟完成點（true=綠、false=淡灰）。</summary>
public sealed class StepDotBrushConverter : IValueConverter
{
    public static readonly StepDotBrushConverter Instance = new();
    public object Convert(object? v, Type t, object? p, CultureInfo c)
        => new SolidColorBrush(v is true ? Color.Parse("#16a34a") : Color.Parse("#e5e7eb"));
    public object ConvertBack(object? v, Type t, object? p, CultureInfo c) => throw new NotSupportedException();
}
