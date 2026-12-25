using System;
using Avalonia;
using Avalonia.Controls;
using Avalonia.Media;

namespace CfAoiControl.Controls;

/// <summary>觸發調機的亮度帶：左 = 觸發當下，往右 = 時間；灰階 = 每 1 mm 的平均亮度，藍線 = 每張交界，紅線 = Edge。</summary>
public sealed class EdgeStrip : Control
{
    public static readonly StyledProperty<int[]?> ValuesProperty = AvaloniaProperty.Register<EdgeStrip, int[]?>(nameof(Values));
    public static readonly StyledProperty<double> EdgeAtProperty = AvaloniaProperty.Register<EdgeStrip, double>(nameof(EdgeAt), -1);
    public static readonly StyledProperty<int> FramesProperty = AvaloniaProperty.Register<EdgeStrip, int>(nameof(Frames));
    public int[]? Values { get => GetValue(ValuesProperty); set => SetValue(ValuesProperty, value); }
    /// <summary>Edge 位置（0–1；&lt;0 = 沒找到）。</summary>
    public double EdgeAt { get => GetValue(EdgeAtProperty); set => SetValue(EdgeAtProperty, value); }
    public int Frames { get => GetValue(FramesProperty); set => SetValue(FramesProperty, value); }

    static EdgeStrip() => AffectsRender<EdgeStrip>(ValuesProperty, EdgeAtProperty, FramesProperty);

    public override void Render(DrawingContext ctx)
    {
        double w = Bounds.Width, h = Bounds.Height;
        if (Values is not { Length: > 0 } v || w <= 0) return;
        for (int i = 0; i < v.Length; i++)
        {
            var g = (byte)Math.Clamp(v[i], 0, 255);
            double x0 = Math.Floor(w * i / v.Length), x1 = Math.Floor(w * (i + 1) / v.Length);
            if (x1 > x0) ctx.FillRectangle(new SolidColorBrush(Color.FromRgb(g, g, g)), new Rect(x0, 0, x1 - x0, h));
        }
        for (int f = 1; f < Frames; f++)
            ctx.FillRectangle(Brushes.DodgerBlue, new Rect(w * f / Frames, 0, 1, h));
        if (EdgeAt >= 0) ctx.FillRectangle(Brushes.Red, new Rect(Math.Min(w - 3, w * EdgeAt), 0, 3, h));
    }
}
