using System;
using System.Collections.ObjectModel;
using System.IO;
using System.Linq;
using System.Threading.Tasks;
using Avalonia.Media;
using Avalonia.Media.Imaging;
using CommunityToolkit.Mvvm.ComponentModel;
using CommunityToolkit.Mvvm.Input;
using CfAoiControl.Services;

namespace CfAoiControl.ViewModels;

/// <summary>交換機埠格子的一格：Role = none / expected（應插這裡，綠）/ actual（現在插這裡，紅）。</summary>
public sealed record WiringPortCell(string Label, string Role)
{
    public IBrush Fill => Role switch
    {
        "expected" => AtCcdItem.Res("Ok", "#42C57E"),
        "actual" => AtCcdItem.Res("Bad", "#E85F4D"),
        _ => AtCcdItem.Res("Bg3", "#282C32"),
    };
    public IBrush Ink => Role == "none" ? AtCcdItem.Res("Txt3", "#A3A9B1") : AtCcdItem.Res("AccentInk", "#111111");
}

public sealed record WiringCamRow(string Ccd, string Actual, string Expected);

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
    public bool WiringHasChange => Wiring?.Changes.Count > 0;
    public string WiringChangeText => Wiring?.Changes.FirstOrDefault()?.Text ?? "";
    public bool WiringCanAuto => Wiring?.CanAutoFix == true;
    public string WiringGrabUp => Wiring?.BadLinks.ElementAtOrDefault(0) is { } l ? (l.GrabLabel != "" ? l.GrabLabel : l.Grab) : "上 Grab";
    public string WiringGrabDown => Wiring?.BadLinks.ElementAtOrDefault(1) is { } l ? (l.GrabLabel != "" ? l.GrabLabel : l.Grab) : "下 Grab";
    public string WiringSparkUp => Wiring?.BadLinks.ElementAtOrDefault(0) is { } l ? (l.ExpectedLabel != "" ? l.ExpectedLabel : l.ExpectedPeer) : "上 Spark";
    public string WiringSparkDown => Wiring?.BadLinks.ElementAtOrDefault(1) is { } l ? (l.ExpectedLabel != "" ? l.ExpectedLabel : l.ExpectedPeer) : "下 Spark";
    public ObservableCollection<WiringPortCell> WiringPorts { get; } = new();
    public ObservableCollection<WiringCamRow> WiringCams { get; } = new();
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
        Wiring = w;
        WiringPorts.Clear(); WiringCams.Clear();
        if (w is null) return;
        var exp = w.BadCameras.Select(c => c.ExpectedPort).ToHashSet();
        var act = w.BadCameras.Select(c => c.ActualPort).ToHashSet();
        foreach (var p in w.Ports)
            WiringPorts.Add(new WiringPortCell(exp.Contains(p) || act.Contains(p) ? p : "", act.Contains(p) ? "actual" : exp.Contains(p) ? "expected" : "none"));
        foreach (var c in w.BadCameras) WiringCams.Add(new WiringCamRow(c.Ccd, $"在 {c.ActualPort}", $"應在 {c.ExpectedPort}"));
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
