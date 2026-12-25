using System;
using System.Collections.ObjectModel;
using System.Linq;
using System.Threading.Tasks;
using Avalonia.Threading;
using CfAoiControl.Controllers;
using CfAoiControl.Models;
using CfAoiControl.Services;
using CommunityToolkit.Mvvm.ComponentModel;
using CommunityToolkit.Mvvm.Input;

namespace CfAoiControl.ViewModels;

/// <summary>
/// 主控台，1:1 對應 legacy frmCfAoi：Status 標籤群 / CF 按鈕區 / 系統 log / Error·Warning 分頁 /
/// 右側 Config·Recipe·Share·RecipeSetting。離線(offline-tcp)無對應的 Grab/Align 鈕停用（決策2）。
/// </summary>
public partial class MainWindowViewModel : ViewModelBase
{
    private readonly AppServices _svc;
    private readonly ConnectionManager _conn;
    private readonly LogService _log;

    public AppServices Services => _svc;
    public Step1ViewModel Step1 { get; }
    public ZoneParamEditorViewModel ZoneEditor { get; }
    public DefectSortViewModel DefectSort { get; }
    public SystemSettingsViewModel SysSettings { get; }
    public SingleCcdSetupViewModel SingleCcdSetup { get; }   // 塊3：單 CCD 設定整合頁
    public CameraWorkbenchViewModel Workbench { get; }       // 相機工作台（操作員五步驟動線）
    public AutotuneViewModel Autotune { get; }
    public TriggerTuneViewModel TriggerTune { get; }         // 觸發調機（Edge 位置 → 上位機延遲）
    public AssistantViewModel Assistant { get; }             // 維運小助手（右側面板）＋ 網路健檢 / 接線檢查頁
    public SetupViewModel Setup { get; }                     // 裝機設定（① 相機 IP 與綁定 → ② 運算分配 → ③ 自動調整）
    public HealthViewModel Health { get; }                   // 機台狀況（頂端燈列 + 細項頁；2026-12-08）

    // ===== 異常中心（主控台異常卡；設計稿 Claude Design「CF-AOI 操作流程與異常排除」①）=====
    public ObservableCollection<IssueItem> ActiveIssues { get; } = new();
    [ObservableProperty] [NotifyPropertyChangedFor(nameof(HasSelectedIssue))] private IssueItem? selectedIssue;
    [ObservableProperty] private bool hasIssues;
    [ObservableProperty] private string issueBanner = "";
    public bool HasSelectedIssue => SelectedIssue is not null;
    private ProductionMonitor? _monitor;

    private void RefreshIssues()
    {
        var keep = SelectedIssue?.Key;
        ActiveIssues.Clear();
        foreach (var i in _svc.Issues.Active) ActiveIssues.Add(new IssueItem(i));
        HasIssues = ActiveIssues.Count > 0;
        var pending = ActiveIssues.Where(i => i.Code is "P03" or "P04" or "P05").Select(i => i.Title).ToList();
        IssueBanner = !HasIssues ? "" : $"{ActiveIssues.Count} 項異常需要處理" +
                      (pending.Count > 0 ? $" ・ 已回報「待確認」：{string.Join("、", pending.Take(3))}" : "");
        SelectedIssue = ActiveIssues.FirstOrDefault(i => i.Key == keep) ?? ActiveIssues.FirstOrDefault();
    }

    [RelayCommand]
    private void RunIssueAction(IssueStepItem? st)
    {
        if (st is null || string.IsNullOrEmpty(st.Action)) return;
        if (st.Action.StartsWith("nav:")) { CurrentScreen = st.Action[4..]; return; }
        if (st.Action == "diag") { CurrentScreen = "settings"; SysSettings.Agents.CollectDiagCommand.Execute(null); return; }
        if (st.Action.StartsWith("restart:")) { _ = RestartNodeServiceAsync(st.Action[8..]); return; }
        if (st.Action.StartsWith("degrade:")) { CurrentScreen = "setup"; Setup.OpenDegrade(st.Action[8..]); }
    }

    /// <summary>異常卡「重新啟動服務」：經該主機的節點代理重啟（Grab：cfaoi-grab；IP：cfaoi-ip-production）。</summary>
    private async Task RestartNodeServiceAsync(string node)
    {
        var agentName = _svc.NodeAgents.TryGetValue(node, out var an) ? an : "";
        var nodeHost = _svc.Config.Nodes.TryGetValue(node, out var nc) ? nc.Host : "";
        var a = _svc.Config.Agents.FirstOrDefault(x => x.Name == agentName) ?? _svc.Config.Agents.FirstOrDefault(x => x.Host == nodeHost);
        bool grab = node == "GrabA" || _svc.Config.ExtraGrabNodes.Contains(node);
        var unit = grab ? "cfaoi-grab" : "cfaoi-ip-production";
        if (a is null) { _svc.Issues.Note($"P01:{node}", "找不到這台主機的節點代理（appsettings Agents），無法遠端重啟"); return; }
        _svc.Issues.Note($"P01:{node}", $"人員按下重新啟動 {unit}…");
        try { await new AgentClient(a.Host, a.Port).ServiceAsync(unit, "restart"); _svc.Issues.Note($"P01:{node}", $"已送出重新啟動 {unit}，等它連回來"); }
        catch (Exception ex) { _svc.Issues.Note($"P01:{node}", $"重新啟動失敗：{ex.Message}"); }
    }

    /// <summary>左側選單「操作手冊」：用系統預設瀏覽器開程式目錄的 docs/CF-AOI_Manual.html（離線可看）。</summary>
    [RelayCommand]
    private void OpenManual()
    {
        var path = System.IO.Path.Combine(AppContext.BaseDirectory, "docs", "CF-AOI_Manual.html");
        if (!System.IO.File.Exists(path)) { _log.Warn($"找不到操作手冊：{path}"); return; }
        try { System.Diagnostics.Process.Start(new System.Diagnostics.ProcessStartInfo(path) { UseShellExecute = true }); }
        catch (Exception ex) { _log.Warn($"開啟操作手冊失敗：{ex.Message}（請直接用瀏覽器開 {path}）"); }
    }

    [RelayCommand]
    private void CloseIssue()
    {
        if (SelectedIssue is { } i) _svc.Issues.Resolve(i.Key, "operator");
    }               // 自動調整（線上換型號：存原圖 → 自動調參 → 檢查修正 → 套用）
    public SystemConfigModel Config => _svc.Config;
    public RecipeStore Store => _svc.RecipeStore;   // 配方共用來源（主視窗 Recipe 區預覽）
    public ShareSettingModel ShareSetting => _svc.Config.ShareSetting;   // 全域旗標（ShareSetting 面板）

    // ShareSetting 面板「儲存」→ 寫回 appsettings.json（只改 ShareSetting 節點）
    [RelayCommand]
    private void SaveShareSetting()
    {
        try { ConfigLoader.SaveShareSetting(_svc.Config.ShareSetting); _log.Info("ShareSetting 已存 appsettings.json"); }
        catch (Exception ex) { _log.Error($"存 ShareSetting 失敗：{ex.Message}"); }
    }

    // RecipeSetting 面板「儲存」→ 存 per-recipe RecipeSetting.xml
    [RelayCommand]
    private void SaveRecipeSetting()
    {
        try { Store.SaveRecipeSetting(); }
        catch (Exception ex) { _log.Error($"存 RecipeSetting 失敗：{ex.Message}"); }
    }

    // ===== Status 群（每秒更新；對應 lblCurXxx）=====
    [ObservableProperty] private string curCommand = "CF_READY";
    [ObservableProperty] private string curCamStatus = "Idle";
    [ObservableProperty] private bool camStatusOk;
    [ObservableProperty] private string curRecipe = "";
    [ObservableProperty] private string curPanelId = "";
    [ObservableProperty] private string curDetectMode = "OFF-LINE";
    [ObservableProperty] private string aiModel = "—";
    [ObservableProperty] private string offlineFolder = "";
    [ObservableProperty] private bool isIpConnected;
    [ObservableProperty] private bool isGrabConnected;
    [ObservableProperty] private bool isUpstreamConnected;

    // ===== Reserve 按鈕區 =====
    [ObservableProperty] private bool showAdvanced;   // Ctrl+F 切換（沿用舊版隱藏慣例）

    // ===== 導覽：單一視窗側欄切換 5 畫面（純 UI 狀態；對應設計稿 screen）=====
    [ObservableProperty]
    [NotifyPropertyChangedFor(nameof(IsDashboard))]
    [NotifyPropertyChangedFor(nameof(IsStep1))]
    [NotifyPropertyChangedFor(nameof(IsZone))]
    [NotifyPropertyChangedFor(nameof(IsSort))]
    [NotifyPropertyChangedFor(nameof(IsSettings))]
    [NotifyPropertyChangedFor(nameof(IsSingleCcd))]
    [NotifyPropertyChangedFor(nameof(IsWorkbench))]
    [NotifyPropertyChangedFor(nameof(IsAutotune))]
    [NotifyPropertyChangedFor(nameof(IsTrigger))]
    [NotifyPropertyChangedFor(nameof(IsSetup))]
    [NotifyPropertyChangedFor(nameof(IsNetCheck))]
    [NotifyPropertyChangedFor(nameof(IsWiring))]
    [NotifyPropertyChangedFor(nameof(IsHealth))]
    private string currentScreen = "dashboard";
    public bool IsHealth => CurrentScreen == "health";         // 機台狀況（頂端燈列按下去）
    public bool IsNetCheck => CurrentScreen == "netcheck";     // 網路健檢（小助手 ②）
    public bool IsWiring => CurrentScreen == "wiring";         // 接線檢查（小助手 ④）

    public bool IsDashboard => CurrentScreen == "dashboard";
    public bool IsStep1 => CurrentScreen == "step1";
    public bool IsZone => CurrentScreen == "zone";
    public bool IsSort => CurrentScreen == "sort";
    public bool IsSettings => CurrentScreen == "settings";
    public bool IsSingleCcd => CurrentScreen == "singleccd";   // 塊3：單 CCD 設定整合頁
    public bool IsWorkbench => CurrentScreen == "workbench";   // 相機工作台（五步驟動線）
    public bool IsAutotune => CurrentScreen == "autotune";     // 自動調整
    public bool IsTrigger => CurrentScreen == "trigger";       // 觸發調機
    public bool IsSetup => CurrentScreen == "setup";           // 裝機設定

    [RelayCommand]
    private void Navigate(string? screen)
    {
        if (string.IsNullOrEmpty(screen)) return;
        CurrentScreen = screen!;
        if (screen == "sort") DefectSort.AutoParseIfEmpty();   // 缺陷分類：進頁自動列出當日資料夾（不用先按 Parse）
    }

    // 系統 log 分頁（系統 / 錯誤 / 警告）— 純 UI 狀態
    [ObservableProperty]
    [NotifyPropertyChangedFor(nameof(IsLogSys))]
    [NotifyPropertyChangedFor(nameof(IsLogError))]
    [NotifyPropertyChangedFor(nameof(IsLogWarn))]
    private string logTab = "sys";
    public bool IsLogSys => LogTab == "sys";
    public bool IsLogError => LogTab == "error";
    public bool IsLogWarn => LogTab == "warn";
    [RelayCommand] private void SetLogTab(string? t) { if (!string.IsNullOrEmpty(t)) LogTab = t!; }

    // ===== Recipe 區：用共用 Store（下拉 + PrimaryZone 預覽）=====

    // ===== Log 三區（對應 rtbSys / rtbError / rtbWarning）=====
    public ObservableCollection<LogEntry> SysLog { get; } = new();
    public ObservableCollection<LogEntry> ErrorLog { get; } = new();
    public ObservableCollection<LogEntry> WarningLog { get; } = new();

    public MainWindowViewModel() : this(AppServices.DesignTime()) { }

    public MainWindowViewModel(AppServices svc)
    {
        _svc = svc;
        _conn = svc.Connection;
        _log = svc.Log;
        Step1 = new Step1ViewModel(svc);
        ZoneEditor = new ZoneParamEditorViewModel(svc);
        DefectSort = new DefectSortViewModel(svc);
        SysSettings = new SystemSettingsViewModel(svc);
        SysSettings.Agents.StartPolling();   // 系統狀態：每 5 秒向各節點代理要狀態（只在 GUI；selftest 不輪詢）
        SingleCcdSetup = new SingleCcdSetupViewModel(svc);

        Workbench = new CameraWorkbenchViewModel(svc, SysSettings, SingleCcdSetup);
        Autotune = new AutotuneViewModel(svc);
        TriggerTune = new TriggerTuneViewModel(svc);
        Setup = new SetupViewModel(svc);
        Setup.NavigateRequested += s => CurrentScreen = s;    // ③ → 自動調整頁
        Assistant = new AssistantViewModel(svc)
        {
            Navigate = s => CurrentScreen = s,
            CollectDiag = () => SysSettings.Agents.CollectDiagCommand.Execute(null),
            OpenManual = () => OpenManualCommand.Execute(null),
        };
        Health = new HealthViewModel(svc) { Navigate = s => CurrentScreen = s };
        svc.Issues.Changed += () => Dispatcher.UIThread.Post(RefreshIssues);
        RefreshIssues();
        // （2026-07-31 導覽收斂）舊「設定頁點槽 → 跳單 CCD 頁」master→detail 已移除：
        // 系統設定不再顯示相機陣列，槽位選擇/檢測全部走相機工作台（Step 4 內嵌 SingleCcdSetup）。

        OfflineFolder = svc.Config.Paths.ImageDir;
        Store.RecipeReloaded += () => CurRecipe = Store.SelectedRecipe;

        // log 路由到三區（UI thread）
        _log.Logged += e => Dispatcher.UIThread.Post(() =>
        {
            Append(SysLog, e);
            if (e.Level == LogLevel.Error) Append(ErrorLog, e);
            else if (e.Level == LogLevel.Warning) Append(WarningLog, e);
        });

        _conn.Start(svc.Config, _log);

        // 上位機 CF_/8787：接線回呼（重用 IP 流程）+ 啟動 listener（Optional → 監聽失敗不阻塞）。
        // 連上時 OnConnectedChanged → SetUpstreamConnected(true) → 上位機燈轉綠。
        UpstreamWiring.Bind(svc.Upstream, svc);
        svc.Upstream.Start();

        var timer = new DispatcherTimer { Interval = TimeSpan.FromSeconds(1) };
        timer.Tick += (_, _) =>
        {
            IsIpConnected = _conn.IsIpConnected;
            IsGrabConnected = _conn.IsGrabConnected;
            IsUpstreamConnected = _conn.IsUpstreamConnected;
            CurCamStatus = _conn.IsIpConnected ? "ip 連線中" : "ip 斷線";
            CamStatusOk = _conn.IsIpConnected;
        };
        timer.Start();
        // 機台狀況：Control 本機狀態給 HealthService（連線燈是 ConnectionManager 的值，讀取無副作用）；每 15 秒問各代理 HEALTH
        svc.ControlProbe = () => new HealthService.ControlSnapshot(
            _conn.IsIpConnected, _conn.IsGrabConnected, _conn.IsUpstreamConnected,
            System.IO.Path.Combine(AppContext.BaseDirectory, "logs"),
            svc.Issues.Active.Count(i => !i.Code.StartsWith("H")), svc.InProduction);
        svc.Health.Start();
        // 生產巡檢（斷線 / Spark 重啟自動重送配方 / 取像中斷線）→ 異常卡
        _monitor = new ProductionMonitor(svc);
        _conn.LinkChanged += _monitor.OnLinkChanged;          // 判離線 / 恢復當下就處理（不等輪詢）
        _conn.HeartbeatMissed += _monitor.OnHeartbeatMissed;
        var mon = new DispatcherTimer { Interval = TimeSpan.FromSeconds(5) };
        mon.Tick += async (_, _) => { try { await _monitor.TickAsync(); } catch (Exception ex) { _log.Warn($"巡檢失敗：{ex.Message}"); } };
        mon.Start();
        // 小助手：健康監看每分鐘（可用性 / 知識庫版本 / 備份）；面板開著時每 10 秒更新開啟狀態
        var health = new DispatcherTimer { Interval = TimeSpan.FromSeconds(60) };
        health.Tick += async (_, _) =>
        {
            try { if (await Assistant.Service.TickHealthAsync() is { } info) Assistant.ApplyInfo(info); }
            catch (Exception ex) { _log.Warn($"小助手健康監看失敗：{ex.Message}"); }
        };
        health.Start();
        var st = new DispatcherTimer { Interval = TimeSpan.FromSeconds(10) };
        st.Tick += async (_, _) => { if (Assistant.IsOpen) await Assistant.RefreshStateAsync(); };
        st.Start();
    }

    private static void Append(ObservableCollection<LogEntry> col, LogEntry e)
    {
        col.Add(e);
        if (col.Count > 500) col.RemoveAt(0);
    }

    // ===== CF 命令（offline 有意義者接後端；Grab/Align/Stop 停用，見 XAML IsEnabled）=====
    [RelayCommand]
    private async Task CfLoadRecipe()
    {
        CurCommand = "CF_LOAD_RECIPE";
        CurRecipe = Store.SelectedRecipe;
        try
        {
            var xml = _svc.Recipes.ToXmlString(Store.Recipe);   // 共用配方（含最新值）
            // #16 Rule 改判 / #32 邊界略過 + 存圖設定 → 經 recipe_saving 送 IP（live 編輯值）
            var saving = Store.RecipeSaving.BuildRecipeSavingJson();
            // 送主 IP + 額外 IP（55 台平分到兩台 Spark）；每台配方 / 樣板 / 偵測參數一起帶
            var (ok, err) = await UpstreamWiring.LoadRecipeAllAsync(_svc, Store.SelectedRecipe, CurPanelId, xml, saving);
            if (ok) _log.Info($"LOAD_RECIPE {Store.SelectedRecipe} OK");
            else _log.Error($"LOAD_RECIPE 失敗：{err}");
        }
        catch (Exception ex) { _log.Error($"LOAD_RECIPE: {ex.Message}"); }
    }

    // ===== 手動預熱（進片前先開相機；執行中按鈕自動停用，避免連按）=====
    [ObservableProperty] private string preheatText = "進片前先按，觸發時就不用等相機開啟";
    [ObservableProperty] private bool preheatOk;
    [ObservableProperty] private bool preheatFailed;

    [RelayCommand]
    private async Task Preheat()
    {
        CurCommand = "GRAB_ARM";
        PreheatOk = PreheatFailed = false;
        PreheatText = "預熱中…（37 台約需 20 多秒）";
        var sw = System.Diagnostics.Stopwatch.StartNew();
        bool ok; string msg;
        try { (ok, msg) = await UpstreamWiring.PreheatAsync(_svc); }
        catch (Exception ex) { (ok, msg) = (false, ex.Message); }
        PreheatOk = ok;
        PreheatFailed = !ok;
        PreheatText = ok ? $"{DateTime.Now:HH:mm:ss} 預熱完成：{msg}（{sw.Elapsed.TotalSeconds:F1} 秒）"
                         : $"{DateTime.Now:HH:mm:ss} 預熱失敗：{msg}";
        if (ok) _log.Info($"手動{PreheatText[9..]}"); else _log.Error($"手動{PreheatText[9..]}");
    }

    /// <summary>主控台的 GET_RESULT 鈕（本地手動觸發，非上位機路徑）。
    /// ⚠️ 已知限制（docs/code_review_20260802.md K12）：狀態列顯示 CF_GET_RESULT，實際送的是 GET_STATUS，
    /// 與上位機 CF_GET_RESULT（走 ListDefectFoldersAsync）不是同一件事。</summary>
    [RelayCommand]
    private async Task CfGetResult()
    {
        CurCommand = "CF_GET_RESULT";
        try
        {
            var s = await _conn.Ip.GetStatusAsync();
            _log.Info($"GET_STATUS: {s?.ToJsonString()}");
        }
        catch (Exception ex) { _log.Error($"GET_RESULT: {ex.Message}"); }
    }

    [RelayCommand] private void CfSaveConfig() => _log.Info("Save Config（appsettings 由系統設定頁管理）");

    [RelayCommand]
    private async Task CfSaveRecipe()
    {
        try { await Store.SaveAsync(); _log.Info($"Recipe {Store.SelectedRecipe} 已存"); }
        catch (Exception ex) { _log.Error($"SaveRecipe: {ex.Message}"); }
    }

    [RelayCommand]
    private void Refresh()
    {
        CurCommand = "REFRESH";
        Store.RefreshNames();
        _log.Info("已重整配方清單");
    }

    [RelayCommand] private void ToggleAdvanced() => ShowAdvanced = !ShowAdvanced;
}
