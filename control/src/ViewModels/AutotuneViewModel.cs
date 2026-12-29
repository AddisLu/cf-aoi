using System;
using System.Collections.Generic;
using System.Collections.ObjectModel;
using System.IO;
using System.Linq;
using System.Text.Json.Nodes;
using System.Threading.Tasks;
using Avalonia;
using Avalonia.Controls;
using Avalonia.Media;
using Avalonia.Media.Imaging;
using Avalonia.Threading;
using CommunityToolkit.Mvvm.ComponentModel;
using CommunityToolkit.Mvvm.Input;
using CfAoiControl.Controllers;
using CfAoiControl.Models;
using CfAoiControl.Services;

namespace CfAoiControl.ViewModels;

/// <summary>
/// 自動調整頁（設計稿：Claude Design「自動調整」— 總覽 / 單台檢查修正 / 定位座標轉換 / 套用與回報）。
/// 線上操作只有兩步：①開存原圖（ShareSetting.SaveSourceImage）②自動調整（本頁）。
/// 一輪：每台 Spark 節點代理 AUTOTUNE start（CCD 平分）→ 每 2 秒 status → 結束後總覽（可用 / 重調 / 人員確認 / 略過）
///   → 單台檢查修正（拖 ROI、調門檻看檢出數、改略過）→ 套用：每台配方寫 <RecipeDir>/<配方>/IPnn/RecipeInfo.xml、
///   略過清單寫 Grab.BypassCcds → 下一次 CF_LOAD_RECIPE 帶 cam_recipes + bypass_cams 生效。
/// 舊版每次套用前自動備份（<RecipeDir>/_autotune_backup/<配方>/<時間>/），可一鍵還原。
/// </summary>
public sealed partial class AutotuneViewModel : ObservableObject
{
    private readonly AppServices _svc;
    /// <summary>代理名 → 現場顯示名（Agents[].Label，例 spark-02 → 上ip）。</summary>
    private string Lbl(string n) => _svc.Config.Agents.FirstOrDefault(a => a.Name == n)?.Label is { Length: > 0 } l ? l : n;
    private readonly List<AtNode> _nodes = new();
    private readonly DispatcherTimer? _timer;
    private DateTime _startedAt;
    /// <summary>appsettings.json 所在目錄（null = 程式目錄；selftest 指到暫存目錄，不改正式設定）。</summary>
    public string? ConfigBasePath { get; set; }

    public ObservableCollection<AtCcdItem> Ccds { get; } = new();
    public ObservableCollection<AtNote> Notes { get; } = new();
    public ObservableCollection<AtVersion> Versions { get; } = new();
    public ObservableCollection<AtMarkItem> Marks { get; } = new();
    [ObservableProperty] private string marksMessage = "";

    // ── 畫面切換：overview / review / apply ─────────────────
    [ObservableProperty]
    [NotifyPropertyChangedFor(nameof(IsOverview), nameof(IsReview), nameof(IsApply))]
    private string screen = "overview";
    public bool IsOverview => Screen == "overview";
    public bool IsReview => Screen == "review";
    public bool IsApply => Screen == "apply";

    // ── 總覽 ────────────────────────────────────────────────
    [ObservableProperty] private string glassDir = "";
    [ObservableProperty] [NotifyCanExecuteChangedFor(nameof(StartCommand), nameof(RetryUnfinishedCommand))]
    private bool running;
    [ObservableProperty] private string elapsedText = "0:00";
    [ObservableProperty] private double progress;
    [ObservableProperty] private int countOk;
    [ObservableProperty] private int countAttention;
    [ObservableProperty] private int countBypass;
    [ObservableProperty] private string statusMessage = "開存原圖、跑一片玻璃後，按「開始自動調整」。";
    [ObservableProperty] private bool hasResult;
    public string BudgetText => $"/ {_svc.Config.Autotune.BudgetSec / 60}:{_svc.Config.Autotune.BudgetSec % 60:00}";
    public string Subtitle =>
        $"配方 {(_svc.RecipeStore.SelectedRecipe is { Length: > 0 } r ? r : "（未選）")} ・ {Ccds.Count} 台 CCD ・ {_nodes.Count} 台 ip";
    public bool SaveSourceOn => _svc.Config.ShareSetting.SaveSourceImage;
    public string SaveSourceText => SaveSourceOn ? "1 存原圖 ✓" : "1 存原圖（未開）";
    public string SaveSourceButtonText => SaveSourceOn ? "存原圖：開" : "存原圖：關";

    /// <summary>步驟 1：開 / 關存原圖（ShareSetting.SaveSourceImage，寫回 appsettings；下一次 CF_LOAD_RECIPE 生效）。</summary>
    [RelayCommand]
    private void ToggleSaveSource()
    {
        _svc.Config.ShareSetting.SaveSourceImage = !_svc.Config.ShareSetting.SaveSourceImage;
        if (SaveSourceOn) _svc.Config.ShareSetting.NewSaveToken();   // 重新計數（存滿趟數會自動停）
        try { ConfigLoader.SaveShareSetting(_svc.Config.ShareSetting, ConfigBasePath); }
        catch (Exception ex) { StatusMessage = $"存原圖設定寫檔失敗：{ex.Message}"; }
        StatusMessage = SaveSourceOn ? "存原圖已開：跑一片玻璃後按「開始自動調整」。"
                                     : "存原圖已關。";
        if (SaveSourceOn) _ingestedSinceSaveOn = false;   // 開存原圖 → 下次開始前要先抓新原圖
        _svc.Log.Info($"自動調整：存原圖 {(SaveSourceOn ? "開" : "關")}");
        RefreshCounts();
    }

    /// <summary>步驟 1→2：叫每台 Spark 把最新一片原圖轉檔，玻璃資料夾自動填好。</summary>
    [RelayCommand]
    public async Task UseLatestSourceAsync() => await IngestLatestAsync();

    /// <summary>開存原圖後還沒轉檔過最新原圖（開始時要自動先轉檔）。</summary>
    private bool _ingestedSinceSaveOn = true;

    private async Task<bool> IngestLatestAsync()
    {
        StatusMessage = "抓最新原圖中…";
        var dirs = new List<string>(); var errs = new List<string>(); var info = new List<string>();
        foreach (var n in _nodes)
        {
            try
            {
                var r = await n.Client.AutotuneIngestAsync();
                dirs.Add(AtJson.S(r?["glass_dir"]));
                info.Add($"{n.Name} {AtJson.S(r?["glass"])}（{(r?["ccds"] as JsonArray)?.Count ?? 0} 台）");
                // 缺張（ingest 結束碼 2）不再當失敗：列出哪幾台缺張（中間缺張的台不參與這輪，下一片補調）
                if (r?["complete"] is { } cpl && !cpl.GetValue<bool>())
                {
                    var inc = (r?["incomplete"] as JsonArray ?? new JsonArray()).OfType<JsonObject>()
                        .Select(o => $"{AtJson.S(o["ccd"])}{(o["used"]?.GetValue<bool>() == false ? "（不參與）" : "")}").ToList();
                    info.Add($"⚠ {n.Name} 有缺張：{string.Join("、", inc)}" +
                             (AtJson.S(r?["note"]) is { Length: > 0 } note ? $"（{note}）" : ""));
                }
            }
            catch (Exception ex) { errs.Add($"{n.Name}：{ex.Message}"); }
        }
        if (dirs.Count == 0) { StatusMessage = "抓不到原圖：" + string.Join("；", errs); return false; }
        GlassDir = dirs[0];
        StatusMessage = $"已轉檔：{string.Join("、", info)}" +
                        (dirs.Distinct().Count() > 1 ? $"。⚠ 各台 ip 的玻璃資料夾不同（{string.Join(" / ", dirs.Distinct())}），請確認是同一片" : "") +
                        (errs.Count > 0 ? $"。失敗：{string.Join("；", errs)}" : "。按「開始自動調整」。");
        _svc.Log.Info("自動調整：" + StatusMessage);
        _ingestedSinceSaveOn = true;
        return true;
    }
    public string RetryText => $"重調未完成的 {Ccds.Count(c => c.State is AtState.Retry or AtState.Review or AtState.Failed)} 台";

    // ── 單台檢查修正 ────────────────────────────────────────
    [ObservableProperty] private AtCcdItem? selected;
    [ObservableProperty] private bool reviewBusy;
    [ObservableProperty] private string reviewMessage = "";
    public AtDetail? Detail { get; private set; }
    public Bitmap? Preview { get; private set; }
    public double PreviewScaleX { get; private set; } = 1;
    public double PreviewScaleY { get; private set; } = 1;
    /// <summary>目前顯示的晶片框（自動值 + 人工修改）。</summary>
    public List<AtChip> EditChips { get; private set; } = new();
    public List<(double Dark, double Bright)> EditTh { get; private set; } = new();
    public HashSet<int> EditedChipIdx { get; } = new();
    /// <summary>影像 / 晶片 / 門檻要重畫（View 訂閱）。</summary>
    public event Action? ReviewDataChanged;

    [ObservableProperty]
    [NotifyPropertyChangedFor(nameof(HasChip), nameof(ChipTitle))]
    private int selectedChip = -1;
    public bool HasChip => SelectedChip >= 0 && Detail is not null && SelectedChip < EditChips.Count;
    public string ChipTitle => HasChip ? $"晶片 {SelectedChip} 門檻" : "點選影像中的晶片";
    [ObservableProperty] private double darkTh = 0.9;
    [ObservableProperty] private double brightTh = 1.1;
    [ObservableProperty] private string liveCount = "";
    [ObservableProperty] private int chipX0;
    [ObservableProperty] private int chipY0;
    [ObservableProperty] private int chipX1;
    [ObservableProperty] private int chipY1;
    [ObservableProperty] private string pointsText = "";
    [ObservableProperty] private string artifactText = "";
    [ObservableProperty] private string reviewNote = "";
    [ObservableProperty] private bool showChips = true;
    [ObservableProperty] private bool showIoi = true;
    [ObservableProperty] private bool showCandidates = true;
    [ObservableProperty] private bool showArtifacts;
    public List<(double T, int N)> CurveDarkPts { get; private set; } = new();
    public List<(double T, int N)> CurveBrightPts { get; private set; } = new();
    private bool _loadingChip;

    // ── 套用 ────────────────────────────────────────────────
    [ObservableProperty] private bool keepOldForRetry = true;
    [ObservableProperty] private bool closeSaveSourceAfterApply = true;
    [ObservableProperty] private string applyMessage = "";
    [ObservableProperty] [NotifyCanExecuteChangedFor(nameof(ApplyOnlineCommand))] private bool applying;
    public string BypassListText =>
        Ccds.Where(c => c.WillBypass).Select(c => $"CCD{c.CamId:00}") is var l && l.Any() ? string.Join(", ", l) : "（無）";
    public string ApplyCountText => $"套用 {Ccds.Count(c => c.WillApply)} 台的新配方";

    public AutotuneViewModel(AppServices svc, bool startTimer = true)
    {
        _svc = svc;
        var at = svc.Config.Autotune;
        GlassDir = at.GlassDir;
        var ipAgents = svc.Config.Agents.Where(a => a.Role == "ip").ToList();
        if (at.Nodes.Count > 0) ipAgents = ipAgents.Where(a => at.Nodes.Contains(a.Name)).ToList();
        foreach (var a in ipAgents) _nodes.Add(new AtNode(a.Name, new AgentClient(a.Host, a.Port)));
        // CCD 平分給各節點（前半 → 第一台 Spark …）
        int n = Math.Max(1, at.CcdCount);
        for (int i = 1; i <= n; i++)
        {
            var node = _nodes.Count == 0 ? null : _nodes[Math.Min(_nodes.Count - 1, (i - 1) * _nodes.Count / n)];
            Ccds.Add(new AtCcdItem(i, node));
        }
        if (startTimer)
        {
            _timer = new DispatcherTimer { Interval = TimeSpan.FromSeconds(2) };
            _timer.Tick += async (_, _) => await PollAsync();
        }
        LoadVersions();
    }

    // 測試用：指定節點（selftest 的假代理）
    public AutotuneViewModel(AppServices svc, IEnumerable<(string Name, AgentClient Client)> nodes, int ccdCount) : this(svc, false)
    {
        _nodes.Clear(); Ccds.Clear();
        foreach (var (name, c) in nodes) _nodes.Add(new AtNode(name, c));
        for (int i = 1; i <= ccdCount; i++)
            Ccds.Add(new AtCcdItem(i, _nodes[Math.Min(_nodes.Count - 1, (i - 1) * _nodes.Count / ccdCount)]));
    }

    /// <summary>工程測試：只用一個節點代理、只調指定的 CCD（--autotune-demo / selftest autotune-live）。</summary>
    public void UseSingleNode(string name, AgentClient client, IEnumerable<int> cams)
    {
        _nodes.Clear(); Ccds.Clear();
        var node = new AtNode(name, client);
        _nodes.Add(node);
        foreach (var c in cams.Distinct().OrderBy(x => x)) Ccds.Add(new AtCcdItem(c, node));
        RefreshCounts();
    }

    /// <summary>展示模式：本輪結束自動打開第一台的檢查修正（給無法點選的遠端截圖驗證）。</summary>
    public bool AutoReviewWhenDone { get; set; }

    [RelayCommand] private void ShowOverview() { Screen = "overview"; RefreshCounts(); }
    [RelayCommand] private void ShowApply() { Screen = "apply"; RefreshCounts(); LoadVersions(); }

    // ══════════════════════════════ 一輪 ══════════════════════════════
    private bool CanStart() => !Running && _nodes.Count > 0;

    [RelayCommand(CanExecute = nameof(CanStart))]
    private async Task StartAsync()
    {
        // 自動化（2026-12-09）：原本要先按「使用最新原圖」再按「開始」→ 玻璃資料夾沒填、或開存原圖後還沒抓過，
        // 開始前自動先抓（送出順序與手動相同：AUTOTUNE ingest → start）
        if (string.IsNullOrWhiteSpace(GlassDir) || (SaveSourceOn && !_ingestedSinceSaveOn))
        {
            if (!await IngestLatestAsync()) return;
        }
        await StartRoundAsync(null);
    }

    private bool CanRetry() => !Running && Ccds.Any(c => c.State is AtState.Retry or AtState.Review or AtState.Failed);
    [RelayCommand(CanExecute = nameof(CanRetry))]
    private Task RetryUnfinishedAsync() =>
        StartRoundAsync(Ccds.Where(c => c.State is AtState.Retry or AtState.Review or AtState.Failed).Select(c => c.Id).ToHashSet());

    /// <summary>開始一輪；only = null → 全部台。</summary>
    public async Task StartRoundAsync(HashSet<string>? only)
    {
        var at = _svc.Config.Autotune;
        StatusMessage = "啟動中…";
        var errs = new List<string>();
        foreach (var node in _nodes)
        {
            var mine = Ccds.Where(c => c.Node == node && (only is null || only.Contains(c.Id))).ToList();
            if (mine.Count == 0) { node.RunId = ""; continue; }
            try
            {
                var r = await node.Client.AutotuneStartAsync(GlassDir, mine.Select(c => c.Id), at.BudgetSec, at.Jobs, at.T1Target,
                                                              default, at.PitchHintUmX, at.PitchHintUmY, at.UmPerPx,
                                                              scope: _svc.RecipeStore.SelectedRecipe);   // 「連續 3 次不 OK」依型號 + CCD 計次
                node.RunId = AtJson.S(r?["run_id"]);
                node.Running = true;
                foreach (var c in mine) { c.Reset(); c.RunId = node.RunId; c.Set(AtState.Running, "排隊中"); }
            }
            catch (Exception ex) { errs.Add($"{Lbl(node.Name)}：{ex.Message}"); node.RunId = ""; }
        }
        if (_nodes.All(n => string.IsNullOrEmpty(n.RunId)))
        {
            StatusMessage = "無法開始：" + string.Join("；", errs);
            _svc.Log.Error("自動調整 " + StatusMessage);
            return;
        }
        _startedAt = DateTime.Now;
        Running = true;
        HasResult = false;
        StatusMessage = errs.Count == 0 ? "調整中…" : "部分節點無法開始：" + string.Join("；", errs);
        _svc.Log.Info($"自動調整開始：{GlassDir}（{string.Join("、", _nodes.Where(n => n.RunId != "").Select(n => $"{n.Name} {n.RunId}"))}）");
        _timer?.Start();
        RefreshCounts();
    }

    [RelayCommand]
    private async Task StopAsync()
    {
        foreach (var n in _nodes.Where(n => n.Running))
        {
            try { await n.Client.AutotuneStopAsync(); } catch (Exception ex) { _svc.Log.Warn($"停止 {n.Name}：{ex.Message}"); }
        }
        StatusMessage = "已停止。已完成的台保留結果。";
        await PollAsync();
    }

    /// <summary>向各節點要進度並更新磚塊（timer 每 2 秒；selftest 直接呼叫）。</summary>
    public async Task PollAsync()
    {
        double maxElapsed = 0;
        foreach (var node in _nodes.Where(n => !string.IsNullOrEmpty(n.RunId)))
        {
            JsonNode? s;
            try { s = await node.Client.AutotuneStatusAsync(node.RunId); node.Fails = 0; }
            catch (Exception ex)
            {
                // 原本 continue → node.Running 永遠不清，本輪永遠不結束、畫面卡在 100%（盤點 2026-12-05 T08）。
                // 連續 3 次（約 6 秒）沒回應 → 判斷線：它負責的台標「沒結果」、本輪照常收尾，可「重調未完成的台」。
                if (++node.Fails < 3) { StatusMessage = $"{Lbl(node.Name)} 暫時沒回應，重試中…"; continue; }
                if (node.Running)
                {
                    node.Running = false;
                    foreach (var c in Ccds.Where(c => c.Node == node && c.RunId == node.RunId && c.State is (AtState.Running or AtState.Pending)))
                        c.Set(AtState.Failed, $"{Lbl(node.Name)} 中途斷線（沒結果）");
                    _svc.Issues.Raise(Issues.T08(node.Name));
                    _svc.Log.Warn($"自動調整：{node.Name} 連續 3 次查詢失敗（{ex.Message}）→ 它負責的台標沒結果");
                }
                continue;
            }
            _svc.Issues.Resolve($"T08:{node.Name}");
            node.Running = s?["running"]?.GetValue<bool>() ?? false;
            maxElapsed = Math.Max(maxElapsed, AtJson.D(s?["elapsed_s"]));
            var done = (s?["done_ccds"]?.AsArray() ?? new JsonArray()).Select(x => AtJson.S(x)).ToHashSet();
            var rows = s?["summary"] as JsonArray;
            var byCcd = rows?.ToDictionary(r => AtJson.S(r?["ccd"]), r => r) ?? new Dictionary<string, JsonNode?>();
            foreach (var c in Ccds.Where(c => c.Node == node && c.RunId == node.RunId))
            {
                if (byCcd.TryGetValue(c.Id, out var row)) c.ApplySummary(row);
                else if (done.Contains(c.Id)) c.Set(AtState.Running, "已算完，整理中");
                else if (node.Running) c.Set(AtState.Running, "調整中");
                else if (c.State == AtState.Running) c.Set(AtState.Failed, rows is null ? "沒有結果（中途停止）" : "這輪沒跑到");
            }
        }
        if (Running)
        {
            var el = maxElapsed > 0 ? maxElapsed : (DateTime.Now - _startedAt).TotalSeconds;
            ElapsedText = $"{(int)el / 60}:{(int)el % 60:00}";
            Progress = Math.Min(1, el / Math.Max(1, _svc.Config.Autotune.BudgetSec));
        }
        if (Running && _nodes.All(n => !n.Running))
        {
            Running = false;
            _timer?.Stop();
            HasResult = true;
            StatusMessage = "完成。可直接「下一步：套用」。";
            // 展示模式（截圖用）：總覽完成留 8 s → 檢查修正（Mark 載入）留 30 s → 套用頁（只顯示，不按套用）
            if (AutoReviewWhenDone)
                _ = Task.Delay(8000).ContinueWith(_ => Dispatcher.UIThread.Post(() => _ = GoReviewAsync()))
                        .ContinueWith(_ => Task.Delay(38000).ContinueWith(__ => Dispatcher.UIThread.Post(() => ShowApply())));
            _svc.Log.Info($"自動調整完成：可用 {Ccds.Count(c => c.State == AtState.Ok)}、" +
                          $"要人看 {Ccds.Count(c => c.State is AtState.Retry or AtState.Review)}、略過 {Ccds.Count(c => c.State == AtState.Bypass)}");
        }
        RefreshCounts();
    }

    private void RefreshCounts()
    {
        CountOk = Ccds.Count(c => c.State == AtState.Ok);
        CountAttention = Ccds.Count(c => c.State is AtState.Retry or AtState.Review or AtState.Failed);
        CountBypass = Ccds.Count(c => c.WillBypass);
        Notes.Clear();
        foreach (var c in Ccds.Where(c => c.State is not (AtState.Running or AtState.Pending) && c.Why.Length > 0))
            Notes.Add(new AtNote($"{c.Id} {c.Label}：{c.Why}", c.State == AtState.Bypass));
        OnPropertyChanged(nameof(RetryText));
        OnPropertyChanged(nameof(BypassListText));
        OnPropertyChanged(nameof(ApplyCountText));
        OnPropertyChanged(nameof(Subtitle));
        OnPropertyChanged(nameof(SaveSourceOn));
        OnPropertyChanged(nameof(SaveSourceText));
        OnPropertyChanged(nameof(SaveSourceButtonText));
        RetryUnfinishedCommand.NotifyCanExecuteChanged();
    }

    // ══════════════════════════════ 單台檢查修正 ══════════════════════════════
    [RelayCommand]
    private async Task OpenCcdAsync(AtCcdItem? item)
    {
        if (item is null) return;
        Selected = item;
        Screen = "review";
        await LoadReviewAsync(item);
    }

    /// <summary>下一步：檢查修正 → 先開要人看的台，沒有就開第一台可用的。</summary>
    [RelayCommand]
    private Task GoReviewAsync() =>
        OpenCcdAsync(Ccds.FirstOrDefault(c => c.State is AtState.Retry or AtState.Review)
                     ?? Ccds.FirstOrDefault(c => c.State == AtState.Ok) ?? Ccds.FirstOrDefault());

    [RelayCommand] private Task PrevCcdAsync() => StepCcd(-1);
    [RelayCommand] private Task NextCcdAsync() => StepCcd(+1);
    private async Task StepCcd(int d)
    {
        if (Selected is null) return;
        var i = Ccds.IndexOf(Selected) + d;
        if (i < 0 || i >= Ccds.Count) return;
        await OpenCcdAsync(Ccds[i]);
    }
    public string PrevText => Selected is null || Ccds.IndexOf(Selected) <= 0 ? "‹" : $"‹ {Ccds[Ccds.IndexOf(Selected) - 1].Id}";
    public string NextText => Selected is null || Ccds.IndexOf(Selected) >= Ccds.Count - 1 ? "›" : $"{Ccds[Ccds.IndexOf(Selected) + 1].Id} ›";
    partial void OnSelectedChanged(AtCcdItem? value) { OnPropertyChanged(nameof(PrevText)); OnPropertyChanged(nameof(NextText)); }

    public async Task LoadReviewAsync(AtCcdItem item)
    {
        Detail = null; Preview = null; EditChips = new(); EditTh = new(); EditedChipIdx.Clear(); SelectedChip = -1;
        PointsText = ArtifactText = ReviewNote = "";
        Marks.Clear(); MarksMessage = "";
        ReviewDataChanged?.Invoke();
        if (item.Node is null || string.IsNullOrEmpty(item.RunId))
        {
            ReviewMessage = "這台還沒有調整結果。";
            return;
        }
        ReviewBusy = true;
        ReviewMessage = "讀取結果…";
        try
        {
            var d = AtDetail.Parse(await item.Node.Client.AutotuneDetailAsync(item.RunId, item.Id));
            if (Selected != item) return;
            Detail = d;
            EditChips = (item.Edits.Chips ?? d.Chips).Select(c => c.Clone()).ToList();
            EditTh = d.Th.Select((t, i) => item.Edits.Th.TryGetValue(i, out var e) ? e : t).ToList();
            foreach (var k in item.Edits.Th.Keys) EditedChipIdx.Add(k);
            if (item.Edits.Chips is not null)
                for (int i = 0; i < EditChips.Count && i < d.Chips.Count; i++)
                    if (!EditChips[i].SameBox(d.Chips[i])) EditedChipIdx.Add(i);
            PointsText = $"{d.Candidates.Count}";
            ArtifactText = d.ArtifactCounts.Count == 0 ? "0"
                : string.Join(" ・ ", d.ArtifactCounts.Select(kv => $"{WhyText(kv.Key)} {kv.Value}"));
            ReviewNote = string.Join("；", new[] { item.Why, d.Warning, d.NoteLoose }.Where(s => !string.IsNullOrEmpty(s)).Distinct());
            ReviewDataChanged?.Invoke();
            ReviewMessage = "讀取影像…（第一次要幾秒）";
            var p = await item.Node.Client.AutotunePreviewAsync(item.RunId, item.Id);
            if (Selected != item) return;
            var bytes = Convert.FromBase64String(AtJson.S(p?["jpg_base64"]));
            using var ms = new MemoryStream(bytes);
            Preview = new Bitmap(ms);
            PreviewScaleX = AtJson.D(p?["scale_x"], 1);
            PreviewScaleY = AtJson.D(p?["scale_y"], 1);
            ReviewMessage = "";
            ReviewDataChanged?.Invoke();
            if (EditChips.Count > 0) SelectChip(Math.Max(0, d.Chips.FindIndex(c => c.Flags.Count > 0)));
            _ = LoadMarksAsync(item);
        }
        catch (Exception ex) { ReviewMessage = $"讀取失敗：{ex.Message}"; }
        finally { ReviewBusy = false; }
    }

    private static string WhyText(string k) => k switch
    {
        "seam" => "接縫", "imgedge" => "影像邊", "edge" => "晶片邊", "cluster" => "成串", "line" => "直線",
        "out" => "ROI 外", "dark" => "暗區", "flat" => "沒對比", _ => k,
    };

    /// <summary>選晶片（影像點選 / 程式）：帶出門檻、框座標、曲線。</summary>
    public void SelectChip(int i)
    {
        if (Detail is null) return;
        _loadingChip = true;
        SelectedChip = i >= 0 && i < EditChips.Count ? i : -1;
        if (HasChip)
        {
            DarkTh = Math.Round(EditTh[i].Dark, 2);
            BrightTh = Math.Round(EditTh[i].Bright, 2);
            var c = EditChips[i];
            ChipX0 = c.X0; ChipY0 = c.Y0; ChipX1 = c.X1; ChipY1 = c.Y1;
            CurveDarkPts = Detail.CurveDark.Select(p => (p.T, i < p.Counts.Length ? p.Counts[i] : 0)).ToList();
            CurveBrightPts = Detail.CurveBright.Select(p => (p.T, i < p.Counts.Length ? p.Counts[i] : 0)).ToList();
        }
        _loadingChip = false;
        UpdateLiveCount();
        ReviewDataChanged?.Invoke();
    }

    partial void OnDarkThChanged(double value) { if (!_loadingChip) UpdateLiveCount(); }
    partial void OnBrightThChanged(double value) { if (!_loadingChip) UpdateLiveCount(); }

    private void UpdateLiveCount()
    {
        if (!HasChip || Detail is null) { LiveCount = ""; return; }
        int d = AtDetail.CountAt(Detail.CurveDark, SelectedChip, DarkTh);
        int b = AtDetail.CountAt(Detail.CurveBright, SelectedChip, BrightTh);
        LiveCount = $"暗 {(d < 0 ? "—" : d.ToString())} ・ 亮 {(b < 0 ? "—" : b.ToString())} 顆";
        ReviewDataChanged?.Invoke();
    }

    [RelayCommand]
    private void UseThresholds()
    {
        if (!HasChip || Selected is null) return;
        if (!(DarkTh is > 0.05 and < 1.0 && BrightTh is > 1.0 and <= 5.0)) { ReviewMessage = "門檻不合理：暗要小於 1、亮要大於 1"; return; }
        Selected.Edits.Th[SelectedChip] = (DarkTh, BrightTh);
        EditTh[SelectedChip] = (DarkTh, BrightTh);
        EditedChipIdx.Add(SelectedChip);
        Selected.MarkEdited();
        ReviewMessage = $"晶片 {SelectedChip} 門檻改為 {AtJson.F2(DarkTh)} / {AtJson.F2(BrightTh)}（套用時生效）";
        ReviewDataChanged?.Invoke();
        RefreshCounts();
    }

    [RelayCommand]
    private void ResetChip()
    {
        if (!HasChip || Selected is null || Detail is null) return;
        int i = SelectedChip;
        Selected.Edits.Th.Remove(i);
        EditTh[i] = Detail.Th[i];
        if (Selected.Edits.Chips is not null && i < Detail.Chips.Count)
        {
            Selected.Edits.Chips[i] = Detail.Chips[i].Clone();
            EditChips[i] = Detail.Chips[i].Clone();
            if (Selected.Edits.Chips.Zip(Detail.Chips).All(z => z.First.SameBox(z.Second))) Selected.Edits.Chips = null;
        }
        EditedChipIdx.Remove(i);
        Selected.MarkEdited();
        SelectChip(i);
        ReviewMessage = $"晶片 {i} 回到自動值";
        RefreshCounts();
    }

    /// <summary>影像上拖完晶片框，或右側數字改完。</summary>
    public void EditChipBox(int i, AtChip box)
    {
        if (Selected is null || Detail is null || i < 0 || i >= EditChips.Count) return;
        if (box.X1 - box.X0 < 16 || box.Y1 - box.Y0 < 16) { ReviewMessage = "晶片框太小"; return; }
        Selected.Edits.Chips ??= EditChips.Select(c => c.Clone()).ToList();
        var nb = EditChips[i].Clone();
        nb.X0 = box.X0; nb.Y0 = box.Y0; nb.X1 = box.X1; nb.Y1 = box.Y1;
        EditChips[i] = nb;
        Selected.Edits.Chips[i] = nb.Clone();
        EditedChipIdx.Add(i);
        Selected.MarkEdited();
        SelectChip(i);
        ReviewMessage = $"晶片 {i} 框改為 ({nb.X0}, {nb.Y0}) – ({nb.X1}, {nb.Y1})（套用時生效）";
        RefreshCounts();
    }

    [RelayCommand]
    private void ApplyChipNumbers()
    {
        if (!HasChip) return;
        EditChipBox(SelectedChip, new AtChip { X0 = ChipX0, Y0 = ChipY0, X1 = ChipX1, Y1 = ChipY1 });
    }

    // ── 對位 Mark（AUTOTUNE marks → mark_pick.py）──────────────
    public async Task LoadMarksAsync(AtCcdItem item)
    {
        if (item.Node is null) return;
        MarksMessage = "挑選對位 Mark…（約 5–10 秒）";
        try
        {
            var r = await item.Node.Client.AutotuneMarksAsync(item.RunId, item.Id);
            if (Selected != item) return;
            Marks.Clear();
            foreach (var c in r?["candidates"]?.AsArray() ?? new JsonArray())
            {
                var m = AtMark.Parse(c);
                Marks.Add(new AtMarkItem(m, item.Edits.Mark is { } cur && cur.X == m.X && cur.PanelY == m.PanelY));
            }
            var warn = string.Join("；", (r?["warnings"]?.AsArray() ?? new JsonArray()).Select(x => AtJson.S(x)));
            MarksMessage = Marks.Count == 0 ? "沒有找到可用的 Mark" + (warn.Length > 0 ? $"（{warn}）" : "")
                : (item.Edits.Mark is null ? "點一個選用（✓ = 位移 / 旋轉找回自測通過）" : "已選定；再點一次取消") +
                  (warn.Length > 0 ? $"。注意：{warn}" : "");
        }
        catch (Exception ex) { if (Selected == item) MarksMessage = $"挑 Mark 失敗：{ex.Message}"; }
    }

    [RelayCommand]
    private void SelectMark(AtMarkItem? m)
    {
        if (Selected is null || m is null) return;
        bool off = m.IsChosen;
        foreach (var x in Marks) x.IsChosen = false;
        m.IsChosen = !off;
        Selected.Edits.Mark = off ? null : m.Mark;
        Selected.MarkEdited();
        MarksMessage = off ? "已取消對位 Mark" :
            $"選用 #{m.Mark.Rank}：中心 ({m.Mark.X}, {m.Mark.PanelY})、{m.Mark.Size} px，唯一性 {m.Mark.Uniq:0.00}（套用時寫進這台配方）";
        RefreshCounts();
    }

    [RelayCommand]
    private void ToggleBypass()
    {
        if (Selected is null) return;
        Selected.Edits.ForceBypass = !Selected.Edits.ForceBypass;
        Selected.MarkEdited();
        ReviewMessage = Selected.Edits.ForceBypass ? $"{Selected.Id} 設為略過（不檢、回報上位）" : $"{Selected.Id} 取消略過";
        RefreshCounts();
    }

    partial void OnShowChipsChanged(bool value) => ReviewDataChanged?.Invoke();
    partial void OnShowIoiChanged(bool value) => ReviewDataChanged?.Invoke();
    partial void OnShowCandidatesChanged(bool value) => ReviewDataChanged?.Invoke();
    partial void OnShowArtifactsChanged(bool value) => ReviewDataChanged?.Invoke();

    // ══════════════════════════════ 套用 ══════════════════════════════
    private string BackupRoot(string recipe) =>
        Path.Combine(RecipeService.ExpandPath(_svc.Config.Paths.RecipeDir), "_autotune_backup", recipe);

    private bool CanApply() => !Applying;

    [RelayCommand(CanExecute = nameof(CanApply))]
    public async Task ApplyOnlineAsync()
    {
        var recipe = _svc.RecipeStore.SelectedRecipe;
        if (string.IsNullOrEmpty(recipe)) { ApplyMessage = "先在主控台選作用中配方"; return; }
        Applying = true;
        ApplyMessage = "備份目前配方…";
        try
        {
            var stamp = DateTime.Now.ToString("yyyyMMdd_HHmmss");
            stamp = Path.GetFileName(Backup(recipe, stamp));
            var errs = new List<string>();
            int ok = 0;
            foreach (var c in Ccds.Where(c => c.WillApply))
            {
                ApplyMessage = $"寫入 {c.Id} 配方…";
                try
                {
                    var n = c.Edits.Chips?.Count ?? Math.Max(c.NChips, c.Edits.Th.Keys.DefaultIfEmpty(-1).Max() + 1);
                    var r = await c.Node!.Client.AutotuneRecipeAsync(c.RunId, c.Id, c.Edits.ToJson(n, c.CamId));
                    // 這輪沒重選 Mark → 新配方對位是關的；舊配方有開就沿用舊對位（不默默關掉這台對位）
                    var (xmlOut, keptAlign) = RecipeService.KeepAlignIfDisabled(
                        c.Edits.Mark is { GoldenPng.Length: > 0 } ? null : _svc.Recipes.ReadCamRecipeXml(recipe, c.CamId),
                        AtJson.S(r?["xml"]));
                    if (keptAlign) _svc.Log.Info($"{c.Id}：這輪沒重選 Mark → 沿用原本的對位設定與樣板");
                    _svc.Recipes.SaveCamRecipeXml(recipe, c.CamId, xmlOut);
                    // 這台調參時的偵測參數（兩段式門檻 / 補邊）→ DetectOptions.json → LOAD_RECIPE cam_detect
                    if (r?["detect"] is JsonObject det)
                        _svc.Recipes.SaveCamFile(recipe, c.CamId, RecipeService.DetectFile, System.Text.Encoding.UTF8.GetBytes(det.ToJsonString()));
                    if (c.Edits.Mark is { GoldenPng.Length: > 0 } mk)
                        _svc.Recipes.SaveCamFile(recipe, c.CamId, AtEdits.MarkFile(c.CamId), mk.GoldenPng);
                    c.Applied = true;
                    ok++;
                }
                catch (Exception ex) { errs.Add($"{c.Id}：{ex.Message}"); }
            }
            // 略過清單：本輪判定略過 + 人員設略過；（不勾「沿用舊配方」時）重調 / 人員確認沒修正的也不檢
            var bypass = Ccds.Where(c => c.WillBypass || (!KeepOldForRetry && c.IsUnresolved)).Select(c => c.CamId).ToList();
            _svc.Config.Grab.BypassCcds = bypass;
            ConfigLoader.SaveBypassCcds(bypass, ConfigBasePath);
            if (CloseSaveSourceAfterApply && _svc.Config.ShareSetting.SaveSourceImage)
            {
                _svc.Config.ShareSetting.SaveSourceImage = false;
                ConfigLoader.SaveShareSetting(_svc.Config.ShareSetting, ConfigBasePath);
            }
            var bypassText = bypass.Count == 0 ? "無" : string.Join(",", bypass.OrderBy(x => x).Select(x => $"CCD{x:00}"));
            ApplyMessage = $"已套用 {ok} 台（備份 {stamp}）；略過：{bypassText}。下一次 CF_LOAD_RECIPE（或主控台載入配方）生效。" +
                           (errs.Count > 0 ? $"\n失敗：{string.Join("；", errs)}" : "");
            _svc.Log.Info($"自動調整套用：配方 {recipe}，{ok} 台每台配方，略過 {bypassText}，備份 {stamp}" +
                          (errs.Count > 0 ? $"；失敗 {string.Join("；", errs)}" : ""));
            LoadVersions();
        }
        catch (Exception ex)
        {
            ApplyMessage = $"套用失敗：{ex.Message}";
            _svc.Log.Error($"自動調整套用失敗：{ex.Message}");
        }
        finally { Applying = false; RefreshCounts(); }
    }

    // 備份：該配方底下所有 IPnn 資料夾 + 當時的略過清單
    // 同一秒內第二次備份（例：套用後馬上還原）→ 加 _2、_3，絕不覆寫既有版本（上位PC selftest 抓到）
    private string Backup(string recipe, string stamp)
    {
        var dst = Path.Combine(BackupRoot(recipe), stamp);
        for (int k = 2; Directory.Exists(dst); k++) dst = Path.Combine(BackupRoot(recipe), $"{stamp}_{k}");
        Directory.CreateDirectory(dst);
        var src = _svc.Recipes.RecipeFolder(recipe);
        if (Directory.Exists(src))
            foreach (var d in Directory.GetDirectories(src))
            {
                if (!RecipeService.IsCamDir(Path.GetFileName(d), out _)) continue;
                // RecipeInfo.xml + 對位樣板等；不含寫入暫存 .tmp、安全寫入的 .bak / 損毀留證 .corrupt-*（AtomicFile）
                var files = Directory.GetFiles(d).Where(f => !f.EndsWith(".tmp") && !f.EndsWith(".bak") && !f.Contains(".corrupt-")).ToList();
                if (files.Count == 0) continue;
                Directory.CreateDirectory(Path.Combine(dst, Path.GetFileName(d)));
                foreach (var f in files) File.Copy(f, Path.Combine(dst, Path.GetFileName(d), Path.GetFileName(f)), true);
            }
        File.WriteAllText(Path.Combine(dst, "bypass.json"),
            new JsonArray(_svc.Config.Grab.BypassCcds.Select(x => (JsonNode)x).ToArray()).ToJsonString());
        return dst;
    }

    private void LoadVersions()
    {
        Versions.Clear();
        var recipe = _svc.RecipeStore.SelectedRecipe;
        if (string.IsNullOrEmpty(recipe)) return;
        var root = BackupRoot(recipe);
        if (!Directory.Exists(root)) return;
        foreach (var d in Directory.GetDirectories(root).OrderByDescending(x => x).Take(10))
        {
            var name = Path.GetFileName(d);
            int n = Directory.GetDirectories(d).Count(x => RecipeService.IsCamDir(Path.GetFileName(x), out _));
            var when = name.Length >= 15 ? $"{name[4..6]}/{name[6..8]} {name[9..11]}:{name[11..13]}:{name[13..15]}" : name;
            Versions.Add(new AtVersion(name, $"{when} 前的版本 ・ 每台配方 {n} 台", d));
        }
    }

    [RelayCommand]
    private void Restore(AtVersion? v)
    {
        var recipe = _svc.RecipeStore.SelectedRecipe;
        if (v is null || string.IsNullOrEmpty(recipe)) return;
        try
        {
            // 先把要還原的版本整份讀進記憶體，再做「還原前備份」（可以再還原回來）
            var camFiles = new Dictionary<int, List<(string Name, byte[] Bytes)>>();
            foreach (var d in Directory.GetDirectories(v.Path))
                if (RecipeService.IsCamDir(Path.GetFileName(d), out var cam))
                    camFiles[cam] = Directory.GetFiles(d).Select(f => (Path.GetFileName(f), File.ReadAllBytes(f))).ToList();
            var bp = Path.Combine(v.Path, "bypass.json");
            var list = File.Exists(bp) ? (JsonNode.Parse(File.ReadAllText(bp)) as JsonArray ?? new()).Select(x => AtJson.I(x)).ToList() : new List<int>();
            Backup(recipe, DateTime.Now.ToString("yyyyMMdd_HHmmss"));
            var cur = _svc.Recipes.RecipeFolder(recipe);
            if (Directory.Exists(cur))
                foreach (var d in Directory.GetDirectories(cur).Where(d => RecipeService.IsCamDir(Path.GetFileName(d), out _)))
                {
                    // 只拿掉自動調整寫的檔（RecipeInfo.xml、對位樣板 mark_IPnn.png），資料夾內其他東西不動。
                    // 連同它們的 .bak 一起刪：刻意拿掉的配方不可被「讀不到 → 用備份還原」救回來（AtomicFile）
                    static string Base(string f) { var n = Path.GetFileName(f); return n.EndsWith(".bak") ? n[..^4] : n; }
                    foreach (var f in Directory.GetFiles(d).Where(f => Base(f) == "RecipeInfo.xml" ||
                                                                       Base(f) == RecipeService.DetectFile ||
                                                                       Base(f).StartsWith("mark_IP")))
                        File.Delete(f);
                }
            foreach (var (cam, files) in camFiles)
                foreach (var (name, bytes) in files)
                {
                    if (name == "RecipeInfo.xml") _svc.Recipes.SaveCamRecipeXml(recipe, cam, System.Text.Encoding.UTF8.GetString(bytes));
                    else _svc.Recipes.SaveCamFile(recipe, cam, name, bytes);
                }
            _svc.Config.Grab.BypassCcds = list;
            ConfigLoader.SaveBypassCcds(list, ConfigBasePath);
            ApplyMessage = $"已還原到 {v.Label}。下一次 CF_LOAD_RECIPE 生效。";
            _svc.Log.Info($"自動調整：配方 {recipe} 還原到 {v.Name}");
            LoadVersions();
        }
        catch (Exception ex) { ApplyMessage = $"還原失敗：{ex.Message}"; }
    }
}

// ════════════════════════════════ 項目 ════════════════════════════════

public sealed class AtNode
{
    public string Name { get; }
    public AgentClient Client { get; }
    public string RunId { get; set; } = "";
    public bool Running { get; set; }
    public int Fails { get; set; }          // 連續查詢失敗次數（3 次 = 判斷線）
    public AtNode(string name, AgentClient client) { Name = name; Client = client; }
}

public sealed partial class AtCcdItem : ObservableObject
{
    public string Id { get; }
    public int CamId { get; }
    public AtNode? Node { get; }
    public string RunId { get; set; } = "";
    public AtEdits Edits { get; private set; } = new();
    public int NChips { get; private set; }
    public bool Applied { get; set; }

    [ObservableProperty] [NotifyPropertyChangedFor(nameof(Label), nameof(Color), nameof(WillApply), nameof(WillBypass), nameof(ApplyText), nameof(StateText))]
    private AtState state = AtState.Pending;
    [ObservableProperty] private string sub = "";
    [ObservableProperty] private string why = "";
    [ObservableProperty] private string thText = "—";
    [ObservableProperty] private string roiText = "—";
    [ObservableProperty] [NotifyPropertyChangedFor(nameof(Label), nameof(Color), nameof(WillApply), nameof(WillBypass), nameof(ApplyText), nameof(StateText))]
    private bool hasEdits;

    public AtCcdItem(int cam, AtNode? node) { CamId = cam; Id = $"IP{cam:00}"; Node = node; }

    public bool IsUnresolved => State is AtState.Retry or AtState.Review or AtState.Failed && !HasEdits;
    /// <summary>套用時寫這台的新配方：可用、或人工修正過（且沒設略過、有結果）。</summary>
    public bool WillApply => !WillBypass && NChips > 0 && (State == AtState.Ok || (HasEdits && State is AtState.Retry or AtState.Review));
    public bool WillBypass => Edits.ForceBypass || (State == AtState.Bypass && !HasEdits);
    public string ApplyText => WillBypass ? "不檢" : WillApply ? "✓" : "用舊的";
    public string StateText => Edits.ForceBypass ? "略過（人員）" : HasEdits && State != AtState.Bypass ? $"{Label}・已修正" : Label;

    public string Label => State switch
    {
        AtState.Pending => "待調", AtState.Running => "調整中", AtState.Ok => "可用", AtState.Retry => "重調",
        AtState.Review => "要人看", AtState.Bypass => "略過", AtState.Failed => "沒結果", _ => "",
    };

    public IBrush Color => Edits.ForceBypass ? Res("Bad", "#E85F4D") : State switch
    {
        AtState.Ok => Res("Ok", "#42C57E"),
        AtState.Running => Res("Accent", "#1CB4C6"),
        AtState.Retry or AtState.Review or AtState.Failed => Res("Warn", "#E5B045"),
        AtState.Bypass => Res("Bad", "#E85F4D"),
        _ => Res("Txt3", "#797E86"),
    };

    internal static IBrush Res(string key, string fallback)
    {
        if (Application.Current?.TryFindResource(key, out var v) == true && v is IBrush b) return b;
        return Brush.Parse(fallback);
    }

    public void Reset()
    {
        Edits = new AtEdits(); HasEdits = false; Applied = false; NChips = 0; Why = ""; ThText = "—"; RoiText = "—";
    }

    public void Set(AtState s, string sub) { State = s; Sub = sub; }

    public void MarkEdited()
    {
        HasEdits = !Edits.IsEmpty;
        OnPropertyChanged(nameof(Color)); OnPropertyChanged(nameof(WillBypass)); OnPropertyChanged(nameof(WillApply));
        OnPropertyChanged(nameof(ApplyText)); OnPropertyChanged(nameof(StateText));
        if (HasEdits && !Edits.ForceBypass) Sub = "已人工修正";
    }

    /// <summary>glass_summary 一列（節點代理 _at_summary）→ 狀態。</summary>
    public void ApplySummary(JsonNode? r)
    {
        var st = AtJson.S(r?["status"]);
        Why = AtJson.S(r?["why"]);
        // pitch 偏離提示 > 5%（白話）→ 併入說明，操作員在總覽「需要注意」看得到
        if (AtJson.S(r?["pitch_warning"]) is { Length: > 0 } pw) Why = Why.Length > 0 ? $"{Why}；{pw}" : pw;
        NChips = AtJson.I(r?["n_chips"]);
        var fails = AtJson.I(r?["fails"]);
        var thm = r?["th_median"] as JsonArray;
        ThText = thm is { Count: 2 } ? $"{AtJson.F2(AtJson.D(thm[0]))} / {AtJson.F2(AtJson.D(thm[1]))}" : "—";
        RoiText = NChips > 0 ? $"{NChips} 顆" : "—";
        var s = st switch
        {
            "OK" => AtState.Ok, "BYPASS" => AtState.Bypass, "RETRY" => AtState.Retry, "REVIEW" => AtState.Review, _ => AtState.Failed,
        };
        var cand = AtJson.I(r?["candidates"]);
        var sub = s switch
        {
            AtState.Ok => Why.Length > 0 ? "告警" : $"門檻 {ThText}",
            AtState.Retry => fails > 0 ? $"第 {fails}/3 次" : "重調",
            AtState.Review => "連續不 OK",
            AtState.Bypass => Why.Length > 12 ? Why[..12] + "…" : Why,
            _ => st == "ERROR" ? "出錯（可重調）" : "沒有結果",
        };
        if (s == AtState.Ok && cand > 0) sub += $" ・ 候選 {cand}";
        if (!HasEdits) Sub = sub;
        State = s;
    }
}

public sealed record AtNote(string Text, bool IsBad)
{
    public IBrush Bg => AtCcdItem.Res(IsBad ? "BadBg" : "WarnBg", IsBad ? "#3a1f1c" : "#33291A");
    public IBrush Fg => AtCcdItem.Res(IsBad ? "BadTx" : "WarnTx", IsBad ? "#f3a99d" : "#E8C77E");
}

public sealed record AtVersion(string Name, string Label, string Path);

/// <summary>檢查修正頁的對位 Mark 候選格。</summary>
public sealed partial class AtMarkItem : ObservableObject
{
    public AtMark Mark { get; }
    public Bitmap? Thumb { get; }
    // ✓/✗ 放最前面（格子窄、後面會被截掉）；沒通過自測的格子變暗 = 不建議（實測 IP01：載台反光環弧邊自測 2.23 px）
    public string Label => $"{(Mark.Passed ? "✓" : "✗")} #{Mark.Rank}  {Mark.Uniq:0.00}";
    public string Sub => $"自測 {Mark.SubpixErr:0.00} px";
    public double Dim => Mark.Passed ? 1.0 : 0.45;
    public string Tip => $"{(Mark.Passed ? "建議：位移 / 旋轉找回自測通過" : "不建議：找回自測沒過（誤差大或不穩）")}\n唯一性 {Mark.Uniq:0.00}、自測 {Mark.SubpixErr:0.00} px、{Mark.Size} px\n{Mark.Kind}\n{Mark.Why}\n中心 ({Mark.X}, {Mark.PanelY})，slice {Mark.Slice}" +
                         (Mark.Flags.Count > 0 ? "\n" + string.Join("、", Mark.Flags) : "");
    [ObservableProperty] [NotifyPropertyChangedFor(nameof(Border), nameof(BorderWidth))] private bool isChosen;
    public IBrush Border => IsChosen ? AtCcdItem.Res("Accent", "#1CB4C6") : AtCcdItem.Res("Line", "#353A41");
    public double BorderWidth => IsChosen ? 3 : 1;

    public AtMarkItem(AtMark m, bool chosen)
    {
        Mark = m; isChosen = chosen;
        try { if (m.GoldenPng.Length > 0) { using var ms = new MemoryStream(m.GoldenPng); Thumb = new Bitmap(ms); } }
        catch { Thumb = null; }   // 無頭 selftest（沒有 Avalonia 平台）→ 只是沒有縮圖
    }
}
