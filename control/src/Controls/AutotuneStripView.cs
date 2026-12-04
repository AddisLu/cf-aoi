using System;
using System.Collections.Generic;
using System.Globalization;
using System.Linq;
using Avalonia;
using Avalonia.Controls;
using Avalonia.Input;
using Avalonia.Media;
using Avalonia.Media.Imaging;
using CfAoiControl.Models;

namespace CfAoiControl.Controls;

/// <summary>
/// 自動調整「檢查修正」頁：一台 CCD 整條（全部 slice 拼接）縮圖 + 晶片框 / IOI / 候選 / 假點。
/// 操作：滾輪 = 上下捲；Ctrl+滾輪 = 縮放（以游標為中心）；拖空白處 = 平移；
/// 點晶片 = 選取；拖選取晶片的邊或角 = 改 ROI（放開時 ChipEdited）。
/// 座標：資料都是「整條原圖座標」；縮圖像素 = 原圖 / (ScaleX, ScaleY)；螢幕 = 縮圖 × _zoom + _off。
/// 線寬、字、把手大小固定螢幕像素（不隨縮放）。
/// </summary>
public sealed class AutotuneStripView : Control
{
    private Bitmap? _bmp;
    private double _sx = 1, _sy = 1;                 // 原圖 / 縮圖
    private AtDetail? _d;
    private List<AtChip> _chips = new();
    private List<(double Dark, double Bright)> _th = new();
    private HashSet<int> _editedChips = new();
    private int _sel = -1;
    private double _zoom = 1;
    private Vector _off;
    private bool _fitted;

    public bool ShowChips { get => _showChips; set { _showChips = value; InvalidateVisual(); } }
    public bool ShowIoi { get => _showIoi; set { _showIoi = value; InvalidateVisual(); } }
    public bool ShowCandidates { get => _showCand; set { _showCand = value; InvalidateVisual(); } }
    public bool ShowArtifacts { get => _showArt; set { _showArt = value; InvalidateVisual(); } }
    private bool _showChips = true, _showIoi = true, _showCand = true, _showArt;

    /// <summary>選了哪顆晶片（-1 = 沒選）。</summary>
    public event Action<int>? ChipSelected;
    /// <summary>晶片框拖完：index、新框（原圖座標）。</summary>
    public event Action<int, AtChip>? ChipEdited;

    public AutotuneStripView()
    {
        ClipToBounds = true;
        Focusable = true;
    }

    public void SetImage(Bitmap? bmp, double scaleX, double scaleY)
    {
        _bmp = bmp; _sx = scaleX > 0 ? scaleX : 1; _sy = scaleY > 0 ? scaleY : 1;
        _fitted = false;
        InvalidateVisual();
    }

    public void SetData(AtDetail? d, List<AtChip> chips, List<(double, double)> th, HashSet<int> edited, int selected)
    {
        _d = d; _chips = chips; _th = th; _editedChips = edited; _sel = selected;
        InvalidateVisual();
    }

    public void SetSelected(int i) { _sel = i; InvalidateVisual(); }

    /// <summary>把某顆晶片捲到畫面中間。</summary>
    public void ScrollToChip(int i)
    {
        if (i < 0 || i >= _chips.Count || Bounds.Height <= 0) return;
        var c = _chips[i];
        double cy = (c.Y0 + c.Y1) / 2.0 / _sy * _zoom;
        _off = new Vector(_off.X, Bounds.Height / 2 - cy);
        Clamp();
        InvalidateVisual();
    }

    // ── 座標換算 ─────────────────────────────────────────
    private Point ToScreen(double x, double y) => new(x / _sx * _zoom + _off.X, y / _sy * _zoom + _off.Y);
    private Point ToSrc(Point s) => new((s.X - _off.X) / _zoom * _sx, (s.Y - _off.Y) / _zoom * _sy);
    private Rect ScreenRect(double x0, double y0, double x1, double y1)
    {
        var a = ToScreen(x0, y0); var b = ToScreen(x1, y1);
        return new Rect(a, b);
    }

    private void FitWidth()
    {
        if (_bmp is null || Bounds.Width <= 0) return;
        _zoom = Bounds.Width / _bmp.PixelSize.Width;
        _off = new Vector(0, 0);
        _fitted = true;
    }

    private void Clamp()
    {
        if (_bmp is null) return;
        double w = _bmp.PixelSize.Width * _zoom, h = _bmp.PixelSize.Height * _zoom;
        double minX = Math.Min(0, Bounds.Width - w), minY = Math.Min(0, Bounds.Height - h);
        _off = new Vector(Math.Clamp(_off.X, minX - 40, 40), Math.Clamp(_off.Y, minY - 40, 40));
    }

    // ── 畫 ────────────────────────────────────────────────
    private static IBrush Res(string key, string fallback)
    {
        if (Application.Current?.TryFindResource(key, out var v) == true && v is IBrush b) return b;
        return Brush.Parse(fallback);
    }

    public override void Render(DrawingContext ctx)
    {
        ctx.FillRectangle(Res("ImageBackdrop", "#0A0B0D"), new Rect(Bounds.Size));
        if (_bmp is null)
        {
            Text(ctx, "載入影像中…", new Point(16, 16), Res("Txt3", "#797E86"), 14);
            return;
        }
        if (!_fitted) FitWidth();

        var dst = new Rect(_off.X, _off.Y, _bmp.PixelSize.Width * _zoom, _bmp.PixelSize.Height * _zoom);
        using (ctx.PushRenderOptions(new RenderOptions { BitmapInterpolationMode = BitmapInterpolationMode.MediumQuality }))
            ctx.DrawImage(_bmp, new Rect(0, 0, _bmp.PixelSize.Width, _bmp.PixelSize.Height), dst);

        var view = new Rect(Bounds.Size);
        if (_showIoi && _d is not null)
        {
            var ioiFill = new SolidColorBrush(Color.FromArgb(90, 120, 128, 140));
            foreach (var r in _d.Ioi)
            {
                var s = ScreenRect(r.X0, r.Y0, r.X1, r.Y1);
                if (s.Intersects(view)) ctx.FillRectangle(ioiFill, s);
            }
        }

        if (_showChips)
        {
            var ok = Res("Ok", "#42C57E"); var warn = Res("Warn", "#E5B045"); var sel = Res("Pink", "#D45A86");
            for (int i = 0; i < _chips.Count; i++)
            {
                var c = _chips[i];
                var s = ScreenRect(c.X0, c.Y0, c.X1, c.Y1);
                if (!s.Intersects(view)) continue;
                bool flagged = c.Flags.Count > 0;
                bool edited = _editedChips.Contains(i);
                var brush = i == _sel ? sel : (flagged || edited ? warn : ok);
                var pen = new Pen(brush, i == _sel ? 3 : 2, flagged && i != _sel ? new DashStyle(new double[] { 4, 3 }, 0) : null);
                ctx.DrawRectangle(new SolidColorBrush(((ISolidColorBrush)brush).Color, 0.06), pen, s);
                var th = i < _th.Count ? $" ・ {AtJson.F2(_th[i].Dark)} / {AtJson.F2(_th[i].Bright)}" : "";
                var label = $"晶片 {i}{th}{(edited ? " ・ 已修改" : "")}{(flagged ? " ・ " + string.Join("、", c.Flags) : "")}";
                // 窄晶片：標籤寬度超過框寬就只標編號（避免蓋到隔壁晶片的標籤）
                var ft = new FormattedText(label, CultureInfo.CurrentUICulture, FlowDirection.LeftToRight, Typeface.Default, 12, brush);
                if (ft.Width + 12 > s.Width) label = $"{i}{(edited ? "*" : "")}";
                Text(ctx, label, new Point(Math.Max(s.X, 0) + 6, Math.Max(s.Y, 0) + 4), brush, 12);
                if (i == _sel)
                    foreach (var h in Handles(s)) ctx.FillRectangle(sel, h);
            }
        }

        if (_d is not null)
        {
            if (_showArt) DrawPoints(ctx, _d.Artifacts, Res("Txt3", "#797E86"), Res("Txt3", "#797E86"), square: true, view);
            if (_showCand) DrawPoints(ctx, _d.Candidates, Res("OvDark", "#4FA8E8"), Res("OvBright", "#F25540"), square: false, view);
        }
    }

    private void DrawPoints(DrawingContext ctx, List<AtPoint> pts, IBrush dark, IBrush bright, bool square, Rect view)
    {
        var pd = new Pen(dark, 2); var pb = new Pen(bright, 2);
        foreach (var p in pts)
        {
            var s = ToScreen(p.X, p.Y);
            if (!view.Inflate(10).Contains(s)) continue;
            if (square) ctx.DrawRectangle(null, p.Bright ? pb : pd, new Rect(s.X - 6, s.Y - 6, 12, 12));
            else ctx.DrawEllipse(null, p.Bright ? pb : pd, s, 8, 8);
        }
    }

    private static void Text(DrawingContext ctx, string s, Point at, IBrush b, double size)
    {
        var ft = new FormattedText(s, CultureInfo.CurrentUICulture, FlowDirection.LeftToRight, Typeface.Default, size, b);
        ctx.FillRectangle(new SolidColorBrush(Color.FromArgb(150, 10, 11, 13)), new Rect(at.X - 2, at.Y - 1, ft.Width + 4, ft.Height + 2));
        ctx.DrawText(ft, at);
    }

    // 把手：四角 + 四邊中點（順序對應 Edge 旗標）
    private static readonly (bool L, bool T, bool R, bool B)[] HandleEdges =
    {
        (true, true, false, false), (false, true, true, false), (false, false, true, true), (true, false, false, true),
        (true, false, false, false), (false, true, false, false), (false, false, true, false), (false, false, false, true),
    };
    private static IEnumerable<Rect> Handles(Rect s)
    {
        const double h = 10;
        var pts = new[]
        {
            s.TopLeft, s.TopRight, s.BottomRight, s.BottomLeft,
            new Point(s.Left, s.Center.Y), new Point(s.Center.X, s.Top), new Point(s.Right, s.Center.Y), new Point(s.Center.X, s.Bottom),
        };
        foreach (var p in pts) yield return new Rect(p.X - h / 2, p.Y - h / 2, h, h);
    }

    // ── 操作 ──────────────────────────────────────────────
    private enum Drag { None, Pan, Edge }
    private Drag _drag;
    private Point _down;
    private Vector _offAtDown;
    private (bool L, bool T, bool R, bool B) _edge;
    private AtChip? _editing;

    protected override void OnPointerPressed(PointerPressedEventArgs e)
    {
        base.OnPointerPressed(e);
        Focus();
        var p = e.GetPosition(this);
        _down = p; _offAtDown = _off;
        if (_showChips && _sel >= 0 && _sel < _chips.Count)
        {
            var s = ScreenRect(_chips[_sel].X0, _chips[_sel].Y0, _chips[_sel].X1, _chips[_sel].Y1);
            var edge = HitEdge(s, p);
            if (edge != default)
            {
                _drag = Drag.Edge; _edge = edge; _editing = _chips[_sel].Clone();
                e.Pointer.Capture(this);
                return;
            }
        }
        _drag = Drag.Pan;
        e.Pointer.Capture(this);
    }

    // 在選取晶片的邊上（±8 螢幕 px）→ 哪幾條邊
    private static (bool L, bool T, bool R, bool B) HitEdge(Rect s, Point p)
    {
        const double tol = 8;
        bool inX = p.X > s.Left - tol && p.X < s.Right + tol, inY = p.Y > s.Top - tol && p.Y < s.Bottom + tol;
        if (!inX || !inY) return default;
        bool l = Math.Abs(p.X - s.Left) < tol, r = Math.Abs(p.X - s.Right) < tol;
        bool t = Math.Abs(p.Y - s.Top) < tol, b = Math.Abs(p.Y - s.Bottom) < tol;
        return (l, t, r, b);
    }

    protected override void OnPointerMoved(PointerEventArgs e)
    {
        base.OnPointerMoved(e);
        var p = e.GetPosition(this);
        if (_drag == Drag.Pan)
        {
            _off = _offAtDown + (p - _down);
            Clamp();
            InvalidateVisual();
        }
        else if (_drag == Drag.Edge && _editing is not null && _sel >= 0)
        {
            var src = ToSrc(p);
            var c = _editing;
            int x = (int)Math.Round(src.X), y = (int)Math.Round(src.Y);
            var orig = _chips[_sel];
            if (_edge.L) c.X0 = Math.Min(x, orig.X1 - 16);
            if (_edge.R) c.X1 = Math.Max(x, orig.X0 + 16);
            if (_edge.T) c.Y0 = Math.Min(y, orig.Y1 - 16);
            if (_edge.B) c.Y1 = Math.Max(y, orig.Y0 + 16);
            c.X0 = Math.Max(0, c.X0); c.Y0 = Math.Max(0, c.Y0);
            if (_d is not null && _d.Width > 0) c.X1 = Math.Min(_d.Width, c.X1);
            // 拖拉中直接畫新框（放開才回報）
            var keep = _chips[_sel];
            _chips[_sel] = c;
            InvalidateVisual();
            _chips[_sel] = keep;
            _pendingDraw = c;
        }
        else
        {
            // 游標提示：在選取晶片邊上 → 改尺寸游標
            if (_showChips && _sel >= 0 && _sel < _chips.Count)
            {
                var s = ScreenRect(_chips[_sel].X0, _chips[_sel].Y0, _chips[_sel].X1, _chips[_sel].Y1);
                var ed = HitEdge(s, p);
                Cursor = ed == default ? Cursor.Default
                    : new Cursor((ed.L || ed.R) && (ed.T || ed.B) ? StandardCursorType.SizeAll
                                 : (ed.L || ed.R) ? StandardCursorType.SizeWestEast : StandardCursorType.SizeNorthSouth);
            }
        }
    }
    private AtChip? _pendingDraw;

    protected override void OnPointerReleased(PointerReleasedEventArgs e)
    {
        base.OnPointerReleased(e);
        var p = e.GetPosition(this);
        var moved = Math.Abs(p.X - _down.X) + Math.Abs(p.Y - _down.Y) > 4;
        if (_drag == Drag.Edge && _pendingDraw is not null && moved)
        {
            var c = _pendingDraw;
            _pendingDraw = null;
            ChipEdited?.Invoke(_sel, c);
        }
        else if (!moved)
        {
            // 點一下：選晶片（點在框內；多個重疊取最小的）
            var src = ToSrc(p);
            int hit = -1; double best = double.MaxValue;
            for (int i = 0; i < _chips.Count; i++)
            {
                var c = _chips[i];
                if (src.X >= c.X0 && src.X <= c.X1 && src.Y >= c.Y0 && src.Y <= c.Y1)
                {
                    double a = (double)(c.X1 - c.X0) * (c.Y1 - c.Y0);
                    if (a < best) { best = a; hit = i; }
                }
            }
            if (hit != _sel) { _sel = hit; ChipSelected?.Invoke(hit); InvalidateVisual(); }
        }
        _drag = Drag.None; _editing = null; _pendingDraw = null;
        e.Pointer.Capture(null);
    }

    protected override void OnPointerWheelChanged(PointerWheelEventArgs e)
    {
        base.OnPointerWheelChanged(e);
        if (_bmp is null) return;
        if ((e.KeyModifiers & KeyModifiers.Control) != 0)
        {
            var p = e.GetPosition(this);
            double f = e.Delta.Y > 0 ? 1.25 : 0.8;
            double nz = Math.Clamp(_zoom * f, 0.02, 40);
            // 以游標為中心縮放
            _off = new Vector(p.X - (p.X - _off.X) * nz / _zoom, p.Y - (p.Y - _off.Y) * nz / _zoom);
            _zoom = nz;
        }
        else
        {
            _off = new Vector(_off.X, _off.Y + e.Delta.Y * 120);
        }
        Clamp();
        InvalidateVisual();
        e.Handled = true;
    }

    protected override void OnSizeChanged(SizeChangedEventArgs e)
    {
        base.OnSizeChanged(e);
        if (!_fitted) InvalidateVisual();
    }
}

/// <summary>小曲線：檢出數 vs 門檻（目前門檻畫黃色虛線）。</summary>
public sealed class AutotuneCurveView : Control
{
    private List<(double T, int N)> _pts = new();
    private double _cur = double.NaN;
    private IBrush _line = Brushes.SteelBlue;

    public void SetCurve(List<(double T, int N)> pts, double current, IBrush line)
    {
        _pts = pts; _cur = current; _line = line;
        InvalidateVisual();
    }

    public override void Render(DrawingContext ctx)
    {
        var bg = Application.Current?.TryFindResource("Bg3", out var v) == true && v is IBrush b ? b : Brush.Parse("#282C32");
        ctx.FillRectangle(bg, new Rect(Bounds.Size));
        if (_pts.Count < 2) return;
        double w = Bounds.Width, h = Bounds.Height, pad = 6;
        double tMin = _pts[0].T, tMax = _pts[^1].T;
        if (!double.IsNaN(_cur)) { tMin = Math.Min(tMin, _cur); tMax = Math.Max(tMax, _cur); }
        if (tMax - tMin < 1e-6) tMax = tMin + 0.01;
        // 檢出數用 log 軸（從幾萬到個位數）
        double nMax = Math.Log10(Math.Max(10, _pts.ConvertAll(p => p.N).Max() + 1));
        Point P(double t, int n) => new(pad + (t - tMin) / (tMax - tMin) * (w - 2 * pad),
                                        h - pad - Math.Log10(Math.Max(0, n) + 1) / nMax * (h - 2 * pad));
        var geo = new StreamGeometry();
        using (var g = geo.Open())
        {
            g.BeginFigure(P(_pts[0].T, _pts[0].N), false);
            for (int i = 1; i < _pts.Count; i++) g.LineTo(P(_pts[i].T, _pts[i].N));
            g.EndFigure(false);
        }
        ctx.DrawGeometry(null, new Pen(_line, 2), geo);
        if (!double.IsNaN(_cur))
        {
            var warn = Application.Current?.TryFindResource("Warn", out var wv) == true && wv is IBrush wb ? wb : Brushes.Goldenrod;
            double x = P(_cur, 0).X;
            ctx.DrawLine(new Pen(warn, 1.5, new DashStyle(new double[] { 3, 3 }, 0)), new Point(x, 0), new Point(x, h));
        }
    }
}
