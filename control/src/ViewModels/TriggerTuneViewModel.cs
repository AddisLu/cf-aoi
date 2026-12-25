using System;
using System.Collections.Generic;
using System.Collections.ObjectModel;
using System.Linq;
using System.Threading.Tasks;
using Avalonia.Threading;
using CfAoiControl.Controllers;
using CfAoiControl.Services;
using CommunityToolkit.Mvvm.ComponentModel;
using CommunityToolkit.Mvvm.Input;

namespace CfAoiControl.ViewModels;

public sealed record TuneCamRow(string Label, string EdgeText, string Note, bool Bad, int[] Strip, double EdgeAt, int Frames);
public sealed record TuneRunRow(string Time, string Found, string Range);

/// <summary>
/// 觸發調機頁：開著時 CF_GRAB_START 每台只取幾張、由 Grab 直接算玻璃前緣（不存圖）→ 這頁顯示每台位置和建議延遲。
/// 開著時不判定（CF_GET_RESULT 回 ERR），30 分鐘沒觸發自動關，不寫進設定檔（重開 Control 一定是關的）。
/// </summary>
public sealed partial class TriggerTuneViewModel : ObservableObject
{
    private static readonly TimeSpan IdleOff = TimeSpan.FromMinutes(30);
    private readonly AppServices _svc;
    private readonly DispatcherTimer? _timer;
    private readonly List<EdgeRun> _runs = new();
    private readonly Dictionary<string, long> _seen = new();
    private DateTime _lastActivity;
    private bool _polling;

    public int[] FrameChoices { get; } = { 5, 10, 20 };
    [ObservableProperty] private bool enabled;
    [ObservableProperty] private int frames = 5;
    [ObservableProperty] private decimal? delayMs = 0;
    [ObservableProperty] private decimal? speedMmS = 96;
    [ObservableProperty] private string headline = "";
    [ObservableProperty] private string detail = "";
    [ObservableProperty] private bool isOk;
    [ObservableProperty] private bool isWarn;
    [ObservableProperty] private bool isBad;
    [ObservableProperty] private string status = "";
    public ObservableCollection<TuneCamRow> Cams { get; } = new();
    public ObservableCollection<TuneRunRow> Runs { get; } = new();

    public TriggerTuneViewModel(AppServices svc, bool poll = true)
    {
        _svc = svc;
        Refresh();
        if (!poll) return;
        _timer = new DispatcherTimer { Interval = TimeSpan.FromSeconds(1) };
        _timer.Tick += async (_, _) => await PollAsync();
    }

    partial void OnEnabledChanged(bool value)
    {
        _svc.TuneFrames = value ? Frames : 0;
        _lastActivity = DateTime.Now;
        if (value) { _seen.Clear(); _firstPoll = true; _timer?.Start(); } else _timer?.Stop();
        Status = value ? "等上位機觸發…" : "";
        _svc.Log.Info(value ? $"觸發調機：開（每台只取 {Frames} 張，不判定）" : "觸發調機：關，恢復正常取像");
        Refresh();
    }
    partial void OnFramesChanged(int value) { if (Enabled) _svc.TuneFrames = value; }
    // 延遲改了 → 之前量的不能和新的一起平均
    partial void OnDelayMsChanged(decimal? value) => Clear();
    partial void OnSpeedMmSChanged(decimal? value) => Refresh();

    [RelayCommand]
    public void Clear() { _runs.Clear(); Refresh(); }

    public async Task PollAsync()
    {
        if (_polling || !Enabled) return;
        if (DateTime.Now - _lastActivity > IdleOff)
        {
            Enabled = false;
            Status = "30 分鐘沒有觸發，已自動關閉";
            return;
        }
        _polling = true;
        try
        {
            var got = new List<(string Node, long T, EdgeRun Run)>();
            var errs = new List<string>();
            bool waiting = false;
            foreach (var (name, grab) in _svc.Connection.AllGrabs())
            {
                if (!_svc.Connection.IsNodeConnected(name)) continue;
                try
                {
                    var r = await grab.SendCommandAsync("GET_EDGE", null);
                    if ((string?)r?["status"] != "OK") { errs.Add($"{UpstreamWiring.GrabLabel(_svc, name)} 的程式版本不支援觸發調機，請更新 Grab"); continue; }
                    if (TriggerTune.Parse(name, r?["data"]) is { } p) got.Add((name, p.StartMs, p.Run)); else waiting = true;
                }
                catch (Exception ex) { errs.Add($"{UpstreamWiring.GrabLabel(_svc, name)}：{ex.Message}"); }
            }
            if (!Enabled) return;
            // 開頁前的舊資料只記下來、不收
            if (_firstPoll) foreach (var g in got) _seen[g.Node] = g.T;
            var fresh = got.Where(g => !_seen.TryGetValue(g.Node, out var s) || s != g.T).ToList();
            if (fresh.Count == 0) _pendingSince = null;
            else
            {
                // 兩台 Grab 同一次觸發要一起到齊才算一片；有一台一直沒資料（沒開始取像）→ 最多等 5 秒就先算到的
                _pendingSince ??= DateTime.Now;
                if (!waiting || DateTime.Now - _pendingSince > TimeSpan.FromSeconds(5))
                {
                    foreach (var g in fresh) _seen[g.Node] = g.T;
                    AddRun(fresh[0].Run with { Cams = fresh.SelectMany(g => g.Run.Cams).ToList() });
                    _pendingSince = null;
                }
            }
            _firstPoll = false;
            Status = errs.Count > 0 ? string.Join("；", errs) : _runs.Count == 0 ? "等上位機觸發…" : $"已量 {_runs.Count} 片";
        }
        finally { _polling = false; }
    }
    private bool _firstPoll = true;
    private DateTime? _pendingSince;

    public void AddRun(EdgeRun r)
    {
        _runs.Add(r);
        if (_runs.Count > 20) _runs.RemoveAt(0);
        _lastActivity = DateTime.Now;
        Refresh();
    }

    private void Refresh()
    {
        double speed = (double)(SpeedMmS ?? 96);
        var a = TriggerTune.Analyze(_runs, (double)(DelayMs ?? 0), speed);
        if (!Enabled && _runs.Count == 0) a = new("info", "調機模式未開", "打開後請上位機照常觸發。", null);
        Headline = a.Headline; Detail = a.Detail;
        IsOk = a.Level == "ok"; IsWarn = a.Level == "warn"; IsBad = a.Level == "bad";
        Cams.Clear(); Runs.Clear();
        foreach (var r in _runs.AsEnumerable().Reverse())
        {
            var g = TriggerTune.Range(r);
            Runs.Add(new(r.At.ToString("HH:mm:ss"), $"{r.Cams.Count(c => c.EdgeLine >= 0)}/{r.Cams.Count}",
                g is { } x ? $"{TriggerTune.Ms(x.Min, r.LineRate):0}–{TriggerTune.Ms(x.Max, r.LineRate):0} ms" : "沒找到"));
        }
        if (_runs.Count == 0) return;
        var last = _runs[^1];
        var odd = TriggerTune.Outliers(last);
        foreach (var c in last.Cams.OrderBy(c => c.Node).ThenBy(c => c.CamId))
        {
            double ms = TriggerTune.Ms(c.EdgeLine, last.LineRate);
            int slice = c.EdgeLine < 0 ? -1 : c.EdgeLine / last.FrameLines;
            Cams.Add(new(c.Label,
                c.EdgeLine < 0 ? "—" : $"{ms:0} ms ・ {ms * speed / 1000:0.0} mm",
                c.EdgeLine < 0 ? $"沒找到（亮度 {c.Before:0}）" : odd.Contains(c) ? "和其他台差太多" : slice == 0 ? "第 1 張" : $"第 {slice + 1} 張",
                c.EdgeLine < 0 || odd.Contains(c) || slice > 0, c.Strip,
                c.EdgeLine < 0 || c.Rows == 0 ? -1 : (double)c.EdgeLine / c.Rows, last.FrameLines > 0 ? c.Rows / last.FrameLines : 0));
        }
    }
}
