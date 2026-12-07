using System;
using System.Collections.ObjectModel;
using System.Linq;
using System.Threading.Tasks;
using Avalonia.Threading;
using CommunityToolkit.Mvvm.ComponentModel;
using CommunityToolkit.Mvvm.Input;
using CfAoiControl.Services;

namespace CfAoiControl.ViewModels;

/// <summary>
/// 機台狀況（2026-12-08）：頂端燈列（每台一顆紅黃綠燈）+ 細項頁（按燈進來，看是哪一項、目前值、門檻、原因）。
/// ISA-101：燈列平常只是一排小綠點，異常才有顏色；數值與原因只在細項頁。資料來自 HealthService（不碰 TCP）。
/// </summary>
public sealed partial class HealthViewModel : ObservableObject
{
    private readonly AppServices _svc;
    public ObservableCollection<HealthNodeItem> Nodes { get; } = new();
    public Action<string>? Navigate { get; set; }

    [ObservableProperty] [NotifyPropertyChangedFor(nameof(HasSelected))] private HealthNodeItem? selected;
    [ObservableProperty] private string lastUpdateText = "尚未更新";
    [ObservableProperty] private string overallText = "等待第一筆資料…";
    [ObservableProperty] private HealthLevel overall = HealthLevel.Unknown;
    [ObservableProperty] private bool isRefreshing;
    public bool HasSelected => Selected is not null;

    public HealthViewModel(AppServices svc)
    {
        _svc = svc;
        foreach (var n in svc.Health.Nodes) Nodes.Add(new HealthNodeItem(n.Key));
        Selected = Nodes.FirstOrDefault();
        svc.Health.Changed += () => Dispatcher.UIThread.Post(Refresh);
        Refresh();
    }

    /// <summary>從 HealthService 同步（就地更新，避免整列重建閃爍）。</summary>
    public void Refresh()
    {
        foreach (var item in Nodes)
            if (_svc.Health.Find(item.Key) is { } n) item.Apply(n);
        var bad = Nodes.Count(n => n.Level == HealthLevel.Bad);
        var warn = Nodes.Count(n => n.Level == HealthLevel.Warn);
        var unk = Nodes.Count(n => n.Level == HealthLevel.Unknown);
        Overall = bad > 0 ? HealthLevel.Bad : warn > 0 ? HealthLevel.Warn : unk == Nodes.Count ? HealthLevel.Unknown : HealthLevel.Ok;
        OnPropertyChanged(nameof(Overall));
        OverallText = bad > 0 ? $"{bad} 台紅燈" + (warn > 0 ? $"、{warn} 台黃燈" : "")
                    : warn > 0 ? $"{warn} 台黃燈"
                    : unk == Nodes.Count ? "等待第一筆資料…" : "全部正常";
        LastUpdateText = _svc.Health.LastPoll is { } t ? $"更新 {t:HH:mm:ss}" : "尚未更新";
    }

    [RelayCommand]
    private void Open(HealthNodeItem? n)
    {
        if (n is not null) Selected = n;
        Navigate?.Invoke("health");
    }

    [RelayCommand]
    private void SelectNode(HealthNodeItem? n) { if (n is not null) Selected = n; }

    [RelayCommand]
    private async Task RefreshNow()
    {
        if (IsRefreshing) return;
        IsRefreshing = true;
        try { await _svc.Health.PollOnceAsync(); }
        catch (Exception ex) { _svc.Log.Warn($"機台狀況更新失敗：{ex.Message}"); }
        finally { IsRefreshing = false; }
    }

    [RelayCommand]
    private void OpenAgents() => Navigate?.Invoke("settings");
}

public sealed partial class HealthNodeItem : ObservableObject
{
    public string Key { get; }
    public ObservableCollection<HealthItemRow> Items { get; } = new();
    public ObservableCollection<string> History { get; } = new();

    [ObservableProperty] private string name = "";
    [ObservableProperty] private string endpoint = "";
    [ObservableProperty] [NotifyPropertyChangedFor(nameof(IsBad), nameof(LevelText))] private HealthLevel level = HealthLevel.Unknown;
    [ObservableProperty] private string summary = "";
    [ObservableProperty] private string updatedText = "";
    [ObservableProperty] private string kindText = "";
    [ObservableProperty] private bool hasHistory;

    public bool IsBad => Level == HealthLevel.Bad;
    public string LevelText => LevelName(Level);

    public HealthNodeItem(string key) { Key = key; }

    public static string LevelName(HealthLevel l) => l switch
    {
        HealthLevel.Ok => "正常", HealthLevel.Warn => "注意", HealthLevel.Bad => "異常", _ => "無資料",
    };

    internal void Apply(HealthNode n)
    {
        Name = n.Name;
        Endpoint = n.Endpoint;
        Level = n.Level;
        OnPropertyChanged(nameof(Level));   // 同燈號也重發 → A/B 換主題後下一輪更新就換上新主題的顏色
        Summary = n.Level != n.RawLevel && n.RawLevel != HealthLevel.Unknown && n.Level != HealthLevel.Unknown
            ? $"{n.Summary}（確認中：{LevelName(n.RawLevel)}）" : n.Summary;
        UpdatedText = n.UpdatedAt is { } t ? $"{t:HH:mm:ss}" : "—";
        KindText = n.Kind switch { "switch" => "交換機", "control" => "Control 本機", _ => "Linux 節點" };
        Items.Clear();
        foreach (var i in n.Items) Items.Add(new HealthItemRow(i));
        History.Clear();
        foreach (var h in n.History.Take(10))
            History.Add($"{h.At:MM-dd HH:mm:ss}　{LevelName(h.From)} → {LevelName(h.To)}　{h.Why}");
        HasHistory = History.Count > 0;
    }
}

public sealed class HealthItemRow
{
    public HealthItemRow(HealthItem i)
    {
        Level = i.NotAvailable ? HealthLevel.Unknown : i.Level;
        Cat = i.Cat; Label = i.Label; Value = i.Value;
        Threshold = i.Threshold == "" ? "—" : i.Threshold;
        Why = i.NotAvailable ? $"（讀不到，不影響燈號）{i.Why}" : i.Why;
    }
    public HealthLevel Level { get; }
    public string Cat { get; }
    public string Label { get; }
    public string Value { get; }
    public string Threshold { get; }
    public string Why { get; }
}
