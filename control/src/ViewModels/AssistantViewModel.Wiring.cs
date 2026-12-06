using System;
using System.Collections.Generic;
using System.Collections.ObjectModel;
using Avalonia;
using Avalonia.Controls;
using System.IO;
using System.Linq;
using System.Threading.Tasks;
using Avalonia.Media;
using Avalonia.Media.Imaging;
using CommunityToolkit.Mvvm.ComponentModel;
using CommunityToolkit.Mvvm.Input;
using CfAoiControl.Services;

namespace CfAoiControl.ViewModels;

/// <summary>交換機一區裡的一孔：Role = free（相機區的空孔，虛框）/ cam（相機在對的區，淡綠）/ bad（插錯區的相機，紅點）/ none（非相機區的空孔）。</summary>
public sealed record WiringSlot(string Port, string Role, string Ccd)
{
    public IBrush Fill => Role switch
    {
        "bad" => AtCcdItem.Res("Bad", "#E85F4D"),
        "cam" => WiringZoneView.Soft("OkColor", "#42C57E", 0.55),
        "free" => AtCcdItem.Res("Bg2", "#1E2126"),
        _ => AtCcdItem.Res("Bg3", "#282C32"),
    };
    public IBrush Stroke => Role == "free" ? AtCcdItem.Res("Ok", "#42C57E") : Role == "bad" ? AtCcdItem.Res("Bad", "#E85F4D") : Brushes.Transparent;
    public string Tip => Ccd != "" ? $"{Ccd}（{Port}）" : Port;
}

/// <summary>
/// 交換機的一區（設計稿 Wiring ②「相機插到錯的區」）：左邊小孔 / 中間大孔 / 右邊小孔。
/// 相機區 = 綠框（哪一孔都可以）；有插錯的相機在這區 = 紅框 + 紅點；其他區 = 灰。
/// </summary>
public sealed class WiringZoneView
{
    public WiringZoneView(WiringZone z, WiringReport w)
    {
        Zone = z;
        var bad = w.BadCameras.Where(c => (c.ActualSwitch == "" ? c.Switch : c.ActualSwitch) == z.Switch && c.ActualPort != "")
                              .GroupBy(c => c.ActualPort).ToDictionary(g => g.Key, g => g.First().Ccd);
        var ok = w.Cameras.Where(c => c.Ok && (c.ActualSwitch == "" ? c.Switch : c.ActualSwitch) == z.Switch && c.ActualPort != "")
                          .GroupBy(c => c.ActualPort).ToDictionary(g => g.Key, g => g.First().Ccd);
        foreach (var p in z.Ports.OrderBy(WiringReport.PortNo))
            Slots.Add(bad.TryGetValue(p, out var b) ? new WiringSlot(p, "bad", b)
                    : ok.TryGetValue(p, out var c) ? new WiringSlot(p, IsCamera ? "cam" : "bad", c)
                    : new WiringSlot(p, IsCamera ? "free" : "none", ""));
        // cameras_present 有、cameras[] 沒有埠的（舊 plantctl）→ 至少把區框標出來
        HasBad = Slots.Any(s => s.Role == "bad") || !IsCamera && z.CamerasPresent.Count > 0;
    }
    public WiringZone Zone { get; }
    public List<WiringSlot> Slots { get; } = new();
    public bool IsCamera => Zone.Use == "camera";
    public bool IsNarrow => Zone.Use == "uplink100g";
    public bool HasBad { get; }
    public int Columns => IsNarrow ? 2 : 6;
    public double SlotHeight => IsNarrow ? 14 : 16;
    public string Header => IsCamera ? $"{Zone.Label}：相機哪個都可以" : IsNarrow ? Zone.Label.Replace("大孔", "\n大孔") : Zone.Label;
    public IBrush Border => HasBad ? AtCcdItem.Res("Bad", "#E85F4D") : IsCamera ? AtCcdItem.Res("Ok", "#42C57E") : AtCcdItem.Res("Line", "#3A3F46");
    public double BorderWidth => HasBad || IsCamera ? 2 : 1;
    public IBrush Back => HasBad ? Soft("BadColor", "#E85F4D", 0.12) : IsCamera ? Soft("OkColor", "#42C57E", 0.10) : AtCcdItem.Res("Bg3", "#282C32");
    public IBrush Ink => HasBad ? AtCcdItem.Res("Bad", "#E85F4D") : IsCamera ? AtCcdItem.Res("Ok", "#42C57E") : AtCcdItem.Res("Txt2", "#C9CED4");

    internal static IBrush Soft(string colorKey, string fallback, double opacity)
    {
        var c = Application.Current?.TryFindResource(colorKey, out var v) == true && v is Color col ? col : Color.Parse(fallback);
        return new SolidColorBrush(c, opacity);
    }
}

/// <summary>插錯區的一行：「CCD12 插在左邊小孔」→「改插右邊小孔任一空孔」。</summary>
public sealed record WiringBadRow(string Ccd, string Wrong, string Fix);

/// <summary>④ 接線檢查（網路健檢發現接線不一致時開）：自動設定好 / 教我把線改回 / 設定新相機。</summary>
public sealed partial class AssistantViewModel
{
    [ObservableProperty]
    [NotifyPropertyChangedFor(nameof(HasWiring), nameof(WiringSwapped), nameof(WiringSwapText), nameof(WiringHasCams),
                              nameof(WiringHasChange), nameof(WiringChangeText), nameof(WiringMismatch), nameof(WiringCanAuto),
                              nameof(WiringGrabUp), nameof(WiringGrabDown), nameof(WiringSparkUp), nameof(WiringSparkDown))]
    private WiringReport? wiring;
    public bool HasWiring => Wiring is not null;
    public bool WiringMismatch => Wiring?.HasMismatch == true;
    public bool WiringSwapped => Wiring?.BadLinks.Any() == true;
    public string WiringSwapText => Wiring?.SwapText ?? "";
    public bool WiringHasCams => Wiring?.BadCameras.Any() == true;
    /// <summary>第 ② 塊要顯示：有插錯區的相機，或有同區換孔（綠色一行）。</summary>
    public bool WiringShowCams => WiringHasCams || WiringHasMoved;
    public bool WiringHasMoved => WiringMoved.Count > 0;
    public string WiringCamTitle => WiringHasCams ? "相機插到錯的區" : "相機換了孔（不用處理）";
    public IBrush WiringCamBadge => WiringHasCams ? AtCcdItem.Res("Bad", "#E85F4D") : AtCcdItem.Res("Ok", "#42C57E");
    public bool WiringHasZones => WiringZoneLeft is not null;
    /// <summary>三區照埠號排：左 / 中 / 右（5945：左邊小孔 1–24、中間大孔 25–32、右邊小孔 33–56）。</summary>
    public WiringZoneView? WiringZoneLeft => ZoneAt(0);
    public WiringZoneView? WiringZoneMid => ZoneAt(1);
    public WiringZoneView? WiringZoneRight => ZoneAt(2);
    private WiringZoneView? ZoneAt(int i) => i < WiringZones.Count ? WiringZones[i] : null;
    public string WiringZoneSwitch => Wiring?.ZoneSwitch ?? "";
    public bool WiringHasChange => Wiring?.Changes.Count > 0;
    public string WiringChangeText => Wiring?.Changes.FirstOrDefault()?.Text ?? "";
    public bool WiringCanAuto => Wiring?.CanAutoFix == true;
    public string WiringGrabUp => Wiring?.BadLinks.ElementAtOrDefault(0) is { } l ? (l.GrabLabel != "" ? l.GrabLabel : l.Grab) : "上 Grab";
    public string WiringGrabDown => Wiring?.BadLinks.ElementAtOrDefault(1) is { } l ? (l.GrabLabel != "" ? l.GrabLabel : l.Grab) : "下 Grab";
    public string WiringSparkUp => Wiring?.BadLinks.ElementAtOrDefault(0) is { } l ? (l.ExpectedLabel != "" ? l.ExpectedLabel : l.ExpectedPeer) : "上 Spark";
    public string WiringSparkDown => Wiring?.BadLinks.ElementAtOrDefault(1) is { } l ? (l.ExpectedLabel != "" ? l.ExpectedLabel : l.ExpectedPeer) : "下 Spark";
    public List<WiringZoneView> WiringZones { get; } = new();
    public ObservableCollection<WiringBadRow> WiringBadRows { get; } = new();
    public ObservableCollection<string> WiringMoved { get; } = new();
    [ObservableProperty] private string wiringMessage = "";
    [ObservableProperty] private bool wiringBusy;

    // 確認列（自動設定好 / 設定新相機）
    [ObservableProperty] private bool wiringAwaitingConfirm;
    [ObservableProperty] private string wiringConfirmText = "";
    private Func<Task>? _wiringPending;

    // 教學
    [ObservableProperty] [NotifyPropertyChangedFor(nameof(TeachStepText), nameof(TeachFrom), nameof(TeachTo), nameof(TeachImage),
                                                   nameof(TeachHasImage), nameof(TeachCounter), nameof(TeachIsLast))]
    private int teachIndex = -1;
    public bool Teaching => TeachIndex >= 0;
    partial void OnTeachIndexChanged(int value) => OnPropertyChanged(nameof(Teaching));
    private WiringStep? CurStep => Wiring is { } w && TeachIndex >= 0 && TeachIndex < w.Steps.Count ? w.Steps[TeachIndex] : null;
    public string TeachStepText => CurStep?.Text ?? "";
    public string TeachFrom => CurStep?.FromPort ?? "";
    public string TeachTo => CurStep?.ToPort ?? "";
    public Bitmap? TeachImage { get { try { return CurStep?.Image is { } b ? new Bitmap(new MemoryStream(b)) : null; } catch { return null; } } }
    public bool TeachHasImage => CurStep?.Image is not null;
    public string TeachCounter => Wiring is null ? "" : $"第 {TeachIndex + 1} / {Wiring.Steps.Count} 步";
    public bool TeachIsLast => Wiring is not null && TeachIndex == Wiring.Steps.Count - 1;

    public void ShowWiring(WiringReport? w)
    {
        // 先清畫面資料再換報告（Wiring 變更會通知整組屬性重讀）
        WiringZones.Clear(); WiringBadRows.Clear(); WiringMoved.Clear();
        if (w is not null)
        {
            // 以區為準：插錯區 → 紅點標在它現在的區 +「CCDnn 插在 <區> → 改插 <正確區> 任一空孔」；同區換孔 → 綠色一行
            foreach (var z in w.ZonesOf(w.ZoneSwitch)) WiringZones.Add(new WiringZoneView(z, w));
            foreach (var c in w.BadCameras) WiringBadRows.Add(new WiringBadRow(c.Ccd, c.WrongText, c.FixText));
            foreach (var c in w.MovedCameras) WiringMoved.Add(c.MovedText);
        }
        Wiring = w;
        OnPropertyChanged(nameof(WiringShowCams)); OnPropertyChanged(nameof(WiringHasMoved)); OnPropertyChanged(nameof(WiringCamTitle));
        OnPropertyChanged(nameof(WiringCamBadge)); OnPropertyChanged(nameof(WiringHasZones)); OnPropertyChanged(nameof(WiringZoneSwitch));
        OnPropertyChanged(nameof(WiringZoneLeft)); OnPropertyChanged(nameof(WiringZoneMid)); OnPropertyChanged(nameof(WiringZoneRight));
        if (w is null) return;
        if (TeachIndex >= w.Steps.Count) TeachIndex = -1;
    }

    private Controllers.AgentClient? WiringAgent() =>
        Wiring is { AgentPort: > 0 } w ? Net.Env.Agent(w.AgentHost, w.AgentPort) : null;

    /// <summary>重查接線（不重跑整個健檢；查不到代理 → 重跑健檢）。</summary>
    [RelayCommand]
    public async Task CheckWiringAsync()
    {
        var a = WiringAgent();
        if (a is null) { var rep = await RunNetCheckAsync(); Ui(() => ShowWiring(rep.Wiring)); return; }
        WiringBusy = true;
        try
        {
            var w = WiringReport.Parse(await a.PlantAsync("check_wiring"));
            if (w is not null) { w.AgentHost = Wiring!.AgentHost; w.AgentPort = Wiring.AgentPort; }
            ShowWiring(w);
            WiringMessage = w is null ? "查不到接線資料" : w.HasMismatch ? $"還有 {w.BadLinks.Count() + w.BadCameras.Count()} 處不一致" : "接線都對了";
        }
        catch (Exception ex) { WiringMessage = $"查不到：{ex.Message}"; }
        finally { WiringBusy = false; }
    }

    private void AskWiring(string text, Func<Task> act)
    {
        if (Disabled) { WiringMessage = "小助手已停用：不執行設定"; return; }
        // 生產中擋住（與設定頁一致），不是只加字（UpGrab 審查 12-06）
        if (_svc.InProduction) { WiringMessage = "生產中：先停線再自動設定（可先按「教我把線改回」看步驟）"; return; }
        WiringConfirmText = text;
        _wiringPending = act;
        WiringAwaitingConfirm = true;
    }

    [RelayCommand] private void CancelWiring() { WiringAwaitingConfirm = false; _wiringPending = null; }

    [RelayCommand]
    private async Task ConfirmWiringAsync()
    {
        WiringAwaitingConfirm = false;
        var act = _wiringPending; _wiringPending = null;
        if (act is not null) await act();
    }

    /// <summary>自動設定好：不動線，軟體配合現在的接法（PLANT apply --fix wiring，人員確認後才送）。</summary>
    [RelayCommand]
    private void AutoFixWiring() => AskWiring("不動線，讓系統配合現在的接法？失敗會自動復原。", () => ApplyWiringAsync("wiring", null));

    [RelayCommand]
    private void SetupNewCamera()
    {
        var ccd = Wiring?.Changes.FirstOrDefault()?.Ccd;
        if (string.IsNullOrEmpty(ccd)) return;
        AskWiring($"設定新相機 {ccd}？IP、名稱、參數會自動寫回。", () => ApplyWiringAsync("new_camera", ccd));
    }

    private async Task ApplyWiringAsync(string fix, string? ccd)
    {
        var a = WiringAgent();
        if (a is null || Disabled) { WiringMessage = "沒有可用的 Grab 代理"; return; }
        // 送出當下再判斷一次：確認框可能開著很久，期間開始生產（UpGrab 覆核 12-06 A）
        if (_svc.InProduction) { WiringMessage = "生產中：先停線再自動設定（可先按「教我把線改回」看步驟）"; return; }
        WiringBusy = true;
        WiringMessage = "設定中…（最多 5 分鐘）";
        try
        {
            var r = WiringReport.ParseApply(await a.PlantAsync("apply", fix, ccd, confirm: true));
            _svc.Log.Warn($"小助手 接線：apply --fix {fix}{(ccd is null ? "" : " " + ccd)} → {(r.Ok ? "成功" : "失敗")} {r.Message}");
            // 驗證目前是 link / ping / MTU / RDMA / 相機列舉（尚未取像）→ 不宣稱「已取影像」（12-06 審查）
            var needStop = !r.Ok && (r.Message.Contains("allow-production") || r.Message.Contains("影響生產"));
            WiringMessage = r.Ok ? "設定好了" + (r.VerifyNote != "" ? $"：{r.VerifyNote}" : r.VerifyOk ? "，連線驗證通過" : "")
                         : needStop ? "這一步要暫停取像：請停線後，由工程師在 Grab 上執行（plantctl apply --allow-production）"
                         : r.RolledBack ? $"設定失敗，已自動復原（{r.Message}）" : $"設定失敗：{r.Message}";
        }
        catch (Exception ex) { WiringMessage = $"設定失敗：{ex.Message}"; }
        finally { WiringBusy = false; }
        var msg = WiringMessage;
        await CheckWiringAsync();
        WiringMessage = msg + "　・　" + WiringMessage;
    }

    [RelayCommand] private void StartTeach() { if (Wiring?.Steps.Count > 0) TeachIndex = 0; }
    [RelayCommand] private void TeachPrev() { if (TeachIndex > 0) TeachIndex--; }
    [RelayCommand] private void TeachNext() { if (Wiring is not null && TeachIndex < Wiring.Steps.Count - 1) TeachIndex++; }

    /// <summary>插完最後一條 → 自動重查。</summary>
    [RelayCommand]
    private async Task TeachDoneAsync()
    {
        TeachIndex = -1;
        await CheckWiringAsync();
    }
}
