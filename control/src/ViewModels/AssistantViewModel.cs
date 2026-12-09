using System;
using System.Collections.Generic;
using System.Collections.ObjectModel;
using System.IO;
using System.Linq;
using System.Threading;
using System.Threading.Tasks;
using Avalonia.Media;
using Avalonia.Media.Imaging;
using Avalonia.Threading;
using CommunityToolkit.Mvvm.ComponentModel;
using CommunityToolkit.Mvvm.Input;
using CfAoiControl.Services;

namespace CfAoiControl.ViewModels;

/// <summary>對話裡的一則：user（問題 / 截圖）、chips（自動跑的唯讀工具）、card（結論卡）、answer（問答）、note（提示）。</summary>
public sealed partial class ChatItem : ObservableObject
{
    public string Kind { get; init; } = "note";
    public string Text { get; init; } = "";
    public Bitmap? Image { get; init; }
    public bool HasImage => Image is not null || ImageLabel != "";
    public string ImageLabel { get; init; } = "";
    public List<string> Chips { get; } = new();
    public string Sources { get; init; } = "";
    public bool HasSources => Sources != "";
    public string Tone { get; init; } = "info";        // info / ok / warn
    // 結論卡
    public string Title { get; init; } = "";
    public string Wrong { get; init; } = "";
    public string Right { get; init; } = "";
    public bool HasWrongRight => Wrong != "" || Right != "";
    public string Why { get; init; } = "";
    public FixAction? Fix { get; init; }
    public bool HasFix => Fix is not null;
    public string FixHint { get; init; } = "";
    [ObservableProperty] private string steps = "";
    public bool HasSteps => Steps != "";
    partial void OnStepsChanged(string value) => OnPropertyChanged(nameof(HasSteps));

    public bool IsUser => Kind == "user";
    public bool IsChips => Kind == "chips";
    public bool IsCard => Kind == "card";
    public bool IsAnswer => Kind == "answer";
    public bool IsNote => Kind == "note";
    public IBrush ToneBrush => Tone switch
    {
        "ok" => AtCcdItem.Res("Ok", "#42C57E"),
        "warn" => AtCcdItem.Res("Warn", "#E5B045"),
        _ => AtCcdItem.Res("Txt3", "#A3A9B1"),
    };
}

/// <summary>網路健檢拓樸圖的一格（Control / 交換機 / 四台）。</summary>
public sealed record NetNodeCard(string Label, string Sub, NetState State)
{
    public IBrush Ink => State switch
    {
        NetState.Ok => AtCcdItem.Res("Ok", "#42C57E"),
        NetState.Warn => AtCcdItem.Res("Warn", "#E5B045"),
        NetState.Err => AtCcdItem.Res("Bad", "#E85F4D"),
        _ => AtCcdItem.Res("Txt3", "#A3A9B1"),
    };
    public string Mark => State switch { NetState.Ok => "正常", NetState.Warn => "注意", NetState.Err => "這裡壞", _ => "待測" };
}

public sealed record NetDetailRow(NetCheckItem I)
{
    public string Mark => I.Mark;
    public string Name => I.Name;
    public string Value => I.Actual == "" ? "" : I.Expected != "" && I.Expected != I.Actual ? $"{I.Actual} → {I.Expected}" : I.Actual;
    public string Fix => I.Fix;
    public IBrush Ink => new NetNodeCard("", "", I.State).Ink;
}

/// <summary>
/// 維運小助手面板（主視窗右側、可收合）＋ 網路健檢頁。設計原則：一句結論、大圖示、一個主按鈕，明細摺疊，關鍵動作旁一行提示。
/// 自動跑的工具全部唯讀；會改東西的只有「幫我修」（FixAction，來自網路健檢 / 規則），一律先確認。
/// </summary>
public sealed partial class AssistantViewModel : ObservableObject
{
    private readonly AppServices _svc;
    public AssistantService Service { get; }
    public NetCheckService Net { get; }
    /// <summary>健檢目標（測試 / 截圖可換）；null = 依設定檔。</summary>
    public Func<IReadOnlyList<NetTarget>>? TargetsOverride { get; set; }
    /// <summary>幫我修之後等多久再重測（重啟服務要時間）。</summary>
    public TimeSpan RetestDelay { get; set; } = TimeSpan.FromSeconds(5);

    public Action<string>? Navigate { get; set; }
    public Action? CollectDiag { get; set; }
    public Action? OpenManual { get; set; }

    public AssistantViewModel(AppServices svc, AssistantService? service = null, NetCheckEnv? env = null)
    {
        _svc = svc;
        Service = service ?? new AssistantService(svc);
        Net = new NetCheckService(env ?? new NetCheckEnv { InProduction = () => svc.InProduction },
                                  new NetCheckOptions { UpstreamPort = svc.Config.UpstreamServer.ListenPort });
        disabled = Service.Disabled;
        Service.Changed += () => Ui(() => Disabled = Service.Disabled);
    }

    private static void Ui(Action a)
    {
        if (Avalonia.Application.Current is null || Dispatcher.UIThread.CheckAccess()) a();
        else Dispatcher.UIThread.Post(a);
    }

    // ── 面板 ─────────────────────────────────────────────
    [ObservableProperty] private bool isOpen;
    [ObservableProperty] [NotifyPropertyChangedFor(nameof(HasUnread))] private int unread;
    public bool HasUnread => Unread > 0;
    partial void OnIsOpenChanged(bool value) { if (value) { Unread = 0; _ = RefreshStateAsync(); } }
    [RelayCommand] private void Toggle() => IsOpen = !IsOpen;

    public ObservableCollection<ChatItem> Messages { get; } = new();
    private readonly List<(string Role, string Content)> _history = new();
    private void Post(ChatItem c) { Messages.Add(c); if (!IsOpen && c.Kind != "user") Unread++; }
    private void Note(string text, string tone = "info") => Post(new ChatItem { Kind = "note", Text = text, Tone = tone });

    [ObservableProperty] private string input = "";
    [ObservableProperty] private bool busy;
    [ObservableProperty] [NotifyPropertyChangedFor(nameof(HasAttachment))] private Bitmap? attachedPreview;
    public byte[]? AttachedImage { get; private set; }
    public bool HasAttachment => AttachedImage is not null;

    /// <summary>貼上 / 選檔的截圖（png / jpg）。太大或不是圖片 → 提示，不中斷。</summary>
    public void Attach(byte[] bytes)
    {
        if (bytes.Length > 5 * 1024 * 1024) { Note("圖片超過 5 MB，請截小一點", "warn"); return; }
        bool png = bytes.Length > 8 && bytes[0] == 0x89 && bytes[1] == 0x50, jpg = bytes.Length > 3 && bytes[0] == 0xFF && bytes[1] == 0xD8;
        if (!png && !jpg) { Note("只收 png / jpg 截圖", "warn"); return; }
        AttachedImage = bytes;
        try { AttachedPreview = new Bitmap(new MemoryStream(bytes)); } catch { AttachedPreview = null; }
        OnPropertyChanged(nameof(HasAttachment));
    }
    [RelayCommand] private void ClearAttachment() { AttachedImage = null; AttachedPreview = null; OnPropertyChanged(nameof(HasAttachment)); }

    // ── 一鍵停用 ─────────────────────────────────────────
    [ObservableProperty] private bool disabled;
    [RelayCommand]
    private void ToggleDisabled()
    {
        Service.SetDisabled(!Service.Disabled);
        Disabled = Service.Disabled;
        if (Disabled) { AwaitingConfirm = false; PendingFix = null; Note("已停用：自動工具、自動重測、幫我修、問答都停了。上面四個按鈕照常可用。", "warn"); }
        else Note("小助手已恢復", "ok");
    }

    // ── 開啟狀態 A–D ──────────────────────────────────────
    [ObservableProperty]
    [NotifyPropertyChangedFor(nameof(IsOff), nameof(IsProduction), nameof(IsStarting), nameof(IsUnreachable), nameof(IsReady), nameof(IsSolved),
                              nameof(ShowStateCard), nameof(StatusBrush), nameof(StatusText), nameof(CanChat))]
    private LaunchState state = LaunchState.Off;
    public bool IsOff => State == LaunchState.Off;
    public bool IsProduction => State == LaunchState.Production;
    public bool IsStarting => State == LaunchState.Starting;
    public bool IsUnreachable => State == LaunchState.Unreachable;
    public bool IsReady => State == LaunchState.Ready;
    public bool IsSolved => State == LaunchState.Solved;
    public bool ShowStateCard => State != LaunchState.Ready;
    public bool CanChat => State is LaunchState.Ready or LaunchState.Solved;
    public IBrush StatusBrush => State switch
    {
        LaunchState.Ready or LaunchState.Solved => AtCcdItem.Res("Ok", "#42C57E"),
        LaunchState.Starting => AtCcdItem.Res("Warn", "#E5B045"),
        LaunchState.Unreachable => AtCcdItem.Res("Bad", "#E85F4D"),
        _ => AtCcdItem.Res("Txt3", "#A3A9B1"),
    };
    public string StatusText => State switch
    {
        LaunchState.Ready => "可以問", LaunchState.Starting => "啟動中", LaunchState.Unreachable => "連不上",
        LaunchState.Production => "生產中", LaunchState.Solved => "解決了", _ => "沒開",
    };
    [ObservableProperty] private double startProgress;
    [ObservableProperty] private string startRemain = "";
    [ObservableProperty] private bool kbReady;
    [ObservableProperty] private bool awaitingStart;
    private bool _solved;
    private LaunchInfo _info = new();

    public async Task RefreshStateAsync()
    {
        if (DemoFreezeState) return;
        try { _info = await Service.ProbeAsync(); } catch { _info = new LaunchInfo(); }
        ApplyInfo(_info);
    }

    public void ApplyInfo(LaunchInfo info)
    {
        _info = info;
        var s = AssistantService.ComputeState(info, _svc.InProduction, _solved);
        var (p, r) = AssistantService.StartProgress(info, DateTimeOffset.Now);
        Ui(() => { State = s; StartProgress = p * 100; StartRemain = r; KbReady = info.KbVersion != "" || !info.KbConfigured; });
    }

    [RelayCommand] private void AskStart() { if (!IsProduction) AwaitingStart = true; }
    [RelayCommand] private void CancelStart() => AwaitingStart = false;

    [RelayCommand]
    private async Task StartModelAsync()
    {
        AwaitingStart = false;
        try { await Service.StartModelAsync(_info); Note("小助手開始啟動，約 5 分鐘（第一次約 18 分鐘）"); }
        catch (Exception ex) { Note($"開不起來：{ex.Message}", "warn"); }
        await RefreshStateAsync();
    }

    [RelayCommand]
    private async Task EndProductionAsync()
    {
        var msg = await Service.EndAndBackToProductionAsync(_info);
        _solved = false;
        Note($"已回生產：{msg}", "ok");
        await RefreshStateAsync();
    }

    // ── 四個快捷 ─────────────────────────────────────────
    /// <summary>只給 --assistant-demo 錄影用：問答前的網路健檢不貼卡、不進脈絡。</summary>
    public static bool DemoSkipNetCard;

    [RelayCommand] private Task QuickNetCheckAsync() => RunNetCheckAsync(showPage: true);
    [RelayCommand] private void QuickIssues() => Navigate?.Invoke("dashboard");
    [RelayCommand] private void QuickDiag() { CollectDiag?.Invoke(); Note("收診斷包中…完成後在系統狀態看存放位置"); }
    [RelayCommand] private void OpenManualDoc() => OpenManual?.Invoke();

    [RelayCommand]
    private async Task QuickSelfTestAsync()
    {
        var items = await Service.QuickSelfTestAsync();
        var chips = new ChatItem { Kind = "chips" };
        chips.Chips.AddRange(items.Select(i => $"{(i.Ok ? "✓" : "✕")} {i.Name}"));
        Post(chips);
        var bad = items.Where(i => !i.Ok).ToList();
        Note(bad.Count == 0 ? "自我測試全部綠燈" : $"自我測試 {bad.Count} 項沒過：{string.Join("、", bad.Select(b => $"{b.Name}（{b.Note}）"))}",
             bad.Count == 0 ? "ok" : "warn");
    }

    // ── 網路健檢（頁面 + 對話共用）───────────────────────────
    [ObservableProperty] [NotifyPropertyChangedFor(nameof(HasReport), nameof(NetHasFix), nameof(NetPrimaryTitle), nameof(NetPrimarySub), nameof(NetDetailTitle), nameof(NetOk))]
    private NetCheckReport? report;
    [ObservableProperty] private bool netBusy;
    public bool HasReport => Report is not null;
    public bool NetOk => Report is { HasError: false } r && r.Primary is null;
    public bool NetHasFix => Report?.Primary?.Action is not null;
    public string NetPrimaryTitle => Report is null ? "" : Report.Primary is null ? "網路正常" : Report.Verdict;
    public string NetPrimarySub => Report?.Primary is { } p && p.Expected != "" ? $"應為 {p.Expected}" : Report is null ? "" : $"{Report.At:HH:mm:ss} 檢查";
    public string NetDetailTitle => Report is null ? "" : $"{Report.Items.Count} 項明細（給工程師）";
    public ObservableCollection<NetNodeCard> NetNodes { get; } = new();
    public ObservableCollection<NetDetailRow> NetDetails { get; } = new();

    public IReadOnlyList<NetTarget> Targets() => TargetsOverride?.Invoke() ?? NetCheckService.TargetsFrom(_svc);

    public async Task<NetCheckReport> RunNetCheckAsync(bool showPage = false, CancellationToken ct = default)
    {
        if (showPage) Navigate?.Invoke("netcheck");
        NetBusy = true;
        try
        {
            var targets = Targets();
            var rep = await Net.RunAsync(targets, ct);
            Ui(() => ShowReport(rep, targets));
            return rep;
        }
        finally { Ui(() => NetBusy = false); }
    }

    public void ShowReport(NetCheckReport rep, IReadOnlyList<NetTarget> targets)
    {
        Report = rep;
        NetNodes.Clear();
        NetNodes.Add(new NetNodeCard("Control", rep.ControlAddr + (rep.ControlState == NetState.Err ? " ✕" : ""), rep.ControlState));
        NetNodes.Add(new NetNodeCard("控制網交換機", "", rep.SwitchState));
        NetTargetsCards.Clear();
        foreach (var t in targets)
        {
            var c = new NetNodeCard(t.Label, t.Host, rep.TargetStates.TryGetValue(t.Key, out var s) ? s : NetState.Skip);
            NetNodes.Add(c); NetTargetsCards.Add(c);
        }
        ControlCard = NetNodes[0]; SwitchCard = NetNodes[1];
        NetDetails.Clear();
        foreach (var i in rep.Items) NetDetails.Add(new NetDetailRow(i));
        ShowWiring(rep.Wiring);
    }

    public ObservableCollection<NetNodeCard> NetTargetsCards { get; } = new();
    [ObservableProperty] private NetNodeCard controlCard = new("Control", "", NetState.Skip);
    [ObservableProperty] private NetNodeCard switchCard = new("控制網交換機", "", NetState.Skip);

    [RelayCommand] private Task RecheckAsync() => RunNetCheckAsync();
    [RelayCommand] private void FixFromNetPage() { if (Report?.Primary is { } p) BeginFix(CardFrom(p, Report)); IsOpen = true; }

    [RelayCommand]
    private void AskAboutNet()
    {
        IsOpen = true;
        if (Report is null) return;
        Post(CardFrom(Report.Primary, Report));
        Input = "網路健檢的結果怎麼處理？";
    }

    /// <summary>把健檢主因變成結論卡（一句結論、錯值 → 應為值、摺疊的為什麼、幫我修）。</summary>
    public static ChatItem CardFrom(NetCheckItem? p, NetCheckReport rep)
    {
        if (p is null) return new ChatItem { Kind = "card", Title = "網路正常", Why = "6 層檢查都通過", Tone = "ok" };
        int skipped = rep.Count(NetState.Skip);
        var why = p.Fix + (skipped > 0 && p.Layer <= 3 ? $"\n其他 {skipped} 項因為這裡壞了先不測 → 先修這裡。" : "");
        if (rep.Verdict.StartsWith("全部主機都不通")) why = "四台都連不上 → 問題在 Control 或交換機，不是主機壞。";
        return new ChatItem
        {
            Kind = "card", Title = rep.Verdict, Wrong = p.Actual, Right = p.Expected, Why = why, Fix = p.Action, Tone = "warn",
            FixHint = p.Action?.Kind switch
            {
                "netset" => "2 分鐘內沒按「保留」會自動復原",
                "restart" => "這台會中斷約 10 秒",
                "guide" => "會列出步驟，照著做",
                "wiring" => "開接線檢查：自動設定好，或照圖改線",
                _ => "",
            },
        };
    }

    // ── 對話 ─────────────────────────────────────────────
    [RelayCommand]
    private async Task SendAsync()
    {
        var q = Input.Trim();
        var img = AttachedImage;
        if (q == "" && img is null) return;
        Post(new ChatItem { Kind = "user", Text = q == "" ? "（截圖）" : q, Image = AttachedPreview, ImageLabel = img is not null && AttachedPreview is null ? "截圖" : "" });
        Input = "";
        AttachedImage = null; AttachedPreview = null; OnPropertyChanged(nameof(HasAttachment));
        if (Disabled) { Note("小助手已停用：不自動跑工具、不問答。可用上方四個按鈕。", "warn"); return; }
        Busy = true;
        var ct = Service.AutoToken;
        try
        {
            var chips = new ChatItem { Kind = "chips" };
            string? ocr = null;
            if (img is not null)
            {
                var (text, _) = await Service.OcrAsync(img, ct);
                ocr = text;
                if (text is null) Note("無法辨識圖片，請打字描述", "warn");
                else chips.Chips.Add("✓ 讀截圖");
            }
            ct.ThrowIfCancellationRequested();
            var rep = await RunNetCheckAsync(false, ct);
            chips.Chips.Add("✓ 網路健檢");
            var logs = _svc.Log.Entries.ToList();
            chips.Chips.Add("✓ 讀 log");
            var issues = _svc.Issues.Active;
            chips.Chips.Add("✓ 看異常卡");
            await RefreshStateAsync();
            chips.Chips.Add("✓ 查 ip");
            Post(chips);
            ct.ThrowIfCancellationRequested();
            // --assistant-demo：示範設定的 Grab/ip 節點是假位址，網路健檢必紅；不貼卡、不送進問答脈絡
            if (DemoSkipNetCard) rep = null!;
            else if (rep.Primary is not null) Post(CardFrom(rep.Primary, rep));

            if (!CanChat)
            {
                Note(State switch
                {
                    LaunchState.Unreachable => "小助手連不上：問答暫停，上面是規則判讀",
                    LaunchState.Starting => "小助手還在啟動：上面是規則判讀",
                    LaunchState.Production => "生產中不開小助手：上面是規則判讀",
                    _ => "小助手沒開：上面是規則判讀",
                });
                return;
            }
            var ctx = AssistantService.BuildContext(rep, issues, logs, ocr);
            var msgs = AssistantService.BuildMessages(ctx, _history, q == "" ? "這張截圖是什麼問題？" : q);
            try
            {
                var ans = await Service.AskAsync(msgs, ct);
                _history.Add(("user", q)); _history.Add(("assistant", ans.Answer));
                // 回答只顯示；裡面就算寫了指令也不執行（幫我修只收網路健檢 / 規則的 FixAction）
                Post(new ChatItem { Kind = "answer", Text = ans.Answer, Sources = ans.Sources.Count == 0 ? "" : "依據：" + string.Join("、", ans.Sources) });
            }
            catch (AssistantUnavailableException)
            {
                State = LaunchState.Unreachable;
                Note("小助手連不上（兩台 ip 都試過）：問答暫停，上面是規則判讀", "warn");
            }
            catch (Exception ex) when (ex is not OperationCanceledException) { Note($"問答失敗：{ex.Message}", "warn"); }
        }
        catch (OperationCanceledException) { Note("已停止", "warn"); }
        finally { Busy = false; }
    }

    // ── 幫我修 ───────────────────────────────────────────
    [ObservableProperty] private ChatItem? pendingFix;
    [ObservableProperty] private bool awaitingConfirm;
    [ObservableProperty] private string confirmText = "";
    [ObservableProperty] private bool keepVisible;
    [ObservableProperty] private int keepSecondsLeft;
    private string _keepToken = "";
    private FixAction? _keepFix;
    private CancellationTokenSource? _keepCts;

    [RelayCommand] private void FixCard(ChatItem? card) { if (card is not null) BeginFix(card); }

    public void BeginFix(ChatItem card)
    {
        if (card.Fix is null) return;
        if (card.Fix.Kind == "wiring") { Navigate?.Invoke("wiring"); return; }   // ④ 接線檢查畫面（套用在那裡另外確認）
        if (Disabled) { Note("小助手已停用：不執行修復", "warn"); return; }
        if (card.Fix.IsGuide)
        {
            card.Steps = string.Join("\n", card.Fix.Steps.Select((s, i) => $"{i + 1}. {s}"));
            if (!Messages.Contains(card)) Post(card);
            return;
        }
        PendingFix = card;
        ConfirmText = $"要執行「{card.Fix.Title}」？";
        AwaitingConfirm = true;
    }

    [RelayCommand] private void CancelFix() { AwaitingConfirm = false; PendingFix = null; }

    [RelayCommand]
    private async Task ConfirmFixAsync()
    {
        var card = PendingFix;
        AwaitingConfirm = false; PendingFix = null;
        if (card?.Fix is not { } fix) return;
        var r = await Service.ExecuteFixAsync(fix);
        if (!r.Ok)
        {
            if (r.Steps is { Count: > 0 }) card.Steps = string.Join("\n", r.Steps.Select((s, i) => $"{i + 1}. {s}"));
            Note(r.Message, "warn");
            return;
        }
        Note($"✓ {fix.Title}：{r.Message}", "ok");
        if (r.Token != "")
        {
            _keepToken = r.Token; _keepFix = fix;
            KeepSecondsLeft = r.RollbackS > 0 ? r.RollbackS : 120;
            KeepVisible = true;
            StartKeepCountdown();
        }
        await RetestAsync();
    }

    private int _keepLeft;
    private void StartKeepCountdown()
    {
        _keepCts?.Cancel();
        var cts = _keepCts = new CancellationTokenSource();
        _keepLeft = KeepSecondsLeft;
        _ = Task.Run(async () =>
        {
            while (true)
            {
                try { await Task.Delay(1000, cts.Token); } catch { return; }
                int left = Interlocked.Decrement(ref _keepLeft);
                Ui(() => KeepSecondsLeft = Math.Max(0, left));
                if (left > 0) continue;
                Ui(() =>
                {
                    if (!KeepVisible) return;
                    KeepVisible = false; _keepToken = ""; _solved = false;
                    Note("沒按保留，已自動復原", "warn");
                    _ = RefreshStateAsync();
                });
                return;
            }
        });
    }

    [RelayCommand]
    private async Task KeepAsync()
    {
        if (_keepFix is null || _keepToken == "") return;
        _keepCts?.Cancel();
        KeepVisible = false;
        var ok = await Service.KeepAsync(_keepFix, _keepToken, true);
        Note(ok ? "已保留" : "保留失敗（2 分鐘後會自動復原）", ok ? "ok" : "warn");
        _keepToken = "";
    }

    [RelayCommand] private Task RecheckAfterGuideAsync() => RetestAsync();

    /// <summary>修完自動重測：網路健檢 + 自我測試，全綠才顯示「問題解決了」（狀態 D）。</summary>
    public async Task<bool> RetestAsync()
    {
        if (Disabled) return false;
        var ct = Service.AutoToken;
        try
        {
            if (RetestDelay > TimeSpan.Zero) await Task.Delay(RetestDelay, ct);
            var rep = await RunNetCheckAsync(false, ct);
            var st = await Service.QuickSelfTestAsync(ct);
            var chips = new ChatItem { Kind = "chips" };
            chips.Chips.Add(rep.HasError ? "✕ 網路健檢" : "✓ 網路健檢");
            chips.Chips.Add(st.All(i => i.Ok) ? "✓ 自我測試" : "✕ 自我測試");
            Post(chips);
            bool green = !rep.HasError && st.All(i => i.Ok);
            if (green)
            {
                _solved = true;
                State = LaunchState.Solved;
                Note("問題解決了：自動重測全部綠燈", "ok");
            }
            else
            {
                var bad = st.FirstOrDefault(i => !i.Ok);
                Note("還沒好：" + (rep.HasError ? rep.Verdict : $"{bad?.Name}（{bad?.Note}）"), "warn");
                if (rep.Primary is not null && rep.HasError) Post(CardFrom(rep.Primary, rep));
            }
            return green;
        }
        catch (OperationCanceledException) { return false; }
    }

    // ── 截圖用 ───────────────────────────────────────────
    /// <summary>示範對話（--snapshot 截圖用；不連任何主機）。</summary>
    public void LoadDemo(NetCheckReport rep, IReadOnlyList<NetTarget> targets)
    {
        Messages.Clear();
        ShowReport(rep, targets);
        Messages.Add(new ChatItem { Kind = "user", Text = "下排不能跑", ImageLabel = "截圖" });
        var chips = new ChatItem { Kind = "chips" };
        chips.Chips.AddRange(new[] { "✓ 讀截圖", "✓ 網路健檢", "✓ 讀 log", "✓ 查 ip" });
        Messages.Add(chips);
        Messages.Add(CardFrom(rep.Primary, rep));
        Messages.Add(new ChatItem { Kind = "note", Text = "修好後我會自動重測，全部綠燈才算完成。" });
    }

    /// <summary>只給 --flow-demo：狀態固定（不再探下ip），回答用 12-09 實機錄到的內容重播。</summary>
    public static bool DemoFreezeState;

    /// <summary>只給 --flow-demo：重播一題實機問答（問題 / 回答 / 依據照 12-09 錄到的原文），中間 thinking() 期間顯示「查資料中」。</summary>
    public async Task DemoReplayAsync(string q, string answer, string sources, Func<Task> thinking)
    {
        Post(new ChatItem { Kind = "user", Text = q });
        Input = "";
        Busy = true;
        var chips = new ChatItem { Kind = "chips" };
        chips.Chips.AddRange(new[] { "✓ 網路健檢", "✓ 讀 log", "✓ 看異常卡", "✓ 查 ip", "✓ 查手冊" });
        Post(chips);
        await thinking();
        Post(new ChatItem { Kind = "answer", Text = answer, Sources = sources });
        Busy = false;
    }

    public void SetStateForDemo(LaunchState s, double progress = 0, string remain = "")
    {
        _solved = s == LaunchState.Solved;
        State = s; StartProgress = progress; StartRemain = remain; KbReady = true;
    }
}
