using System;
using System.Collections.Generic;
using System.Collections.ObjectModel;
using System.Linq;
using System.Text.Json.Nodes;
using System.Threading.Tasks;
using Avalonia.Media;
using CommunityToolkit.Mvvm.ComponentModel;
using CommunityToolkit.Mvvm.Input;
using CfAoiControl.Controllers;
using CfAoiControl.Models;
using CfAoiControl.Services;

namespace CfAoiControl.ViewModels;

/// <summary>
/// 裝機設定（2026-12-05；設計稿 Claude Design「CF-AOI 裝機三步驟」）：總覽 → ① 相機 IP 與綁定 → ② 運算分配 → ③ 自動調整。
///   ① 經每台 Grab 主機的節點代理 CAMNET 掃所有網卡的 GigE Vision 相機（Basler + iPORT 一起；交換機或直插都抓得到），
///      選一台 → 綁到 Camera n → 代理寫名稱 CCDnn + persistent IP（規則：上排 192.168.5.nn、下排 192.168.4.nn）。
///      已命名 CCDnn 的相機掃到即自動綁定（不用重設）。
///   ② 每台相機由哪台 Spark 算（快速分配 / 點格子切換），即時顯示預估負載（SetupPlanner）；
///      套用 → 每台 Grab 代理 ROUTES set（rdma_dest_map，Grab 重啟後生效）+ appsettings ExtraIpNodes + config/machine_setup.json。
///   ③ 導到既有自動調整頁。
/// </summary>
public sealed partial class SetupViewModel : ObservableObject
{
    private readonly AppServices _svc;
    private readonly List<(string Name, AgentClient Client)> _grabs = new();
    private readonly string _setupPath;
    public MachineSetupModel Model { get; private set; }
    /// <summary>appsettings.json 所在目錄（null = 程式目錄；selftest 用暫存目錄）。</summary>
    public string? ConfigBasePath { get; set; }
    /// <summary>要求主視窗切頁（③ → "autotune"）。</summary>
    public event Action<string>? NavigateRequested;

    // ── 畫面 ──────────────────────────────────────────────
    [ObservableProperty]
    [NotifyPropertyChangedFor(nameof(IsOverview), nameof(IsCameras), nameof(IsCompute), nameof(IsHome))]
    private string screen = "home";      // 首頁 = 機台對照（2026-12-08）；"overview" = 進階（維修工程師）
    public bool IsOverview => Screen == "overview";
    public bool IsCameras => Screen == "cameras";
    public bool IsCompute => Screen == "compute";
    [RelayCommand] private void Go(string? s)
    {
        if (s == "autotune") { NavigateRequested?.Invoke("autotune"); return; }
        if (!string.IsNullOrEmpty(s)) Screen = s!;
        if (IsCompute) Recompute();
    }

    [ObservableProperty] private string message = "";
    [ObservableProperty] private bool busy;

    public SetupViewModel(AppServices svc) : this(svc, svc.Config.Agents.Where(a => a.Role == "grab")
        .Select(a => (a.Name, new AgentClient(a.Host, a.Port))), null) { }

    /// <summary>測試用：指定 Grab 代理與設定檔路徑。</summary>
    public SetupViewModel(AppServices svc, IEnumerable<(string Name, AgentClient Client)> grabs, string? setupPath)
    {
        _svc = svc;
        _grabs.AddRange(grabs);
        _setupPath = setupPath ?? MachineSetupModel.DefaultPath();
        Model = MachineSetupModel.Load(svc.Config, _setupPath);
        // Grab 清單以實際的節點代理為準：已不存在的移除、新增的補進（排別：還沒有上排的先給上排）
        if (_grabs.Count > 0) Model.Grabs.RemoveAll(g => _grabs.All(x => x.Name != g.Agent));
        foreach (var (name, _) in _grabs)
            if (Model.Grabs.All(g => g.Agent != name))
                Model.Grabs.Add(new GrabHost { Agent = name, Row = Model.Grabs.Any(g => g.Row == "up") ? "down" : "up" });
        LoadMachineFields();
        RebuildSlots();
        Recompute();
        PublishNodeMaps();
    }

    // ══════════════════ 總覽 ═════════════════════════════════
    [ObservableProperty] private double speedMmS;
    [ObservableProperty] private double umPerPx;
    [ObservableProperty] private int rowsPerFrame;
    [ObservableProperty] private double glassLengthMm;
    [ObservableProperty] private double taktS;
    [ObservableProperty] private string machineDerived = "";
    [ObservableProperty] private string step1State = "";
    [ObservableProperty] private string step2State = "";
    [ObservableProperty] private double step1Progress;
    [ObservableProperty] private bool step1Done;
    [ObservableProperty] private bool step2Done;
    [ObservableProperty] private string maxLoadText = "—";
    [ObservableProperty] private string maxLoadDetail = "";
    [ObservableProperty] private IBrush maxLoadBrush = Brushes.Gray;
    public int GrabCount => Model.Grabs.Count;
    public int SparkCount => Model.Sparks.Count;
    public string GrabNames => string.Join("・", Model.Grabs.Select(g => g.Agent));
    public string SparkNames => string.Join("・", Model.Sparks.Select(s => s.Id));

    private bool _loadingFields;
    private void LoadMachineFields()
    {
        _loadingFields = true;
        var m = Model.Machine;
        SpeedMmS = m.SpeedMmS; UmPerPx = m.UmPerPx; RowsPerFrame = m.RowsPerFrame; GlassLengthMm = m.GlassLengthMm; TaktS = m.TaktS;
        _loadingFields = false;
        UpdateDerived();
    }
    partial void OnSpeedMmSChanged(double value) => MachineEdited();
    partial void OnUmPerPxChanged(double value) => MachineEdited();
    partial void OnRowsPerFrameChanged(int value) => MachineEdited();
    partial void OnGlassLengthMmChanged(double value) => MachineEdited();
    partial void OnTaktSChanged(double value) => MachineEdited();
    private void MachineEdited()
    {
        if (_loadingFields) return;
        var m = Model.Machine;
        if (SpeedMmS > 0) m.SpeedMmS = SpeedMmS;
        if (UmPerPx > 0) m.UmPerPx = UmPerPx;
        if (RowsPerFrame > 0) m.RowsPerFrame = RowsPerFrame;
        if (GlassLengthMm > 0) m.GlassLengthMm = GlassLengthMm;
        if (TaktS > 0) m.TaktS = TaktS;
        UpdateDerived();
        Recompute();
    }
    private void UpdateDerived()
    {
        var m = Model.Machine;
        MachineDerived = $"每張 {m.FrameMm:0.#} mm ・ {m.FramePeriodS:0.000} s 一張 ・ 每台每片 {m.FramesPerPanel} 張 ・ 掃描 {m.ScanS:0.0} s";
    }
    [RelayCommand] private void SaveMachine() { TrySave(); Message = "機台參數已儲存"; }

    // ══════════════════ ① 相機 IP 與綁定 ═════════════════════════
    public ObservableCollection<SetupDevice> Devices { get; } = new();
    public ObservableCollection<SetupSlotItem> UpperSlots { get; } = new();
    public ObservableCollection<SetupSlotItem> LowerSlots { get; } = new();
    public ObservableCollection<string> ScanNotes { get; } = new();
    public ObservableCollection<string> ProvisionLog { get; } = new();
    [ObservableProperty] private string scanSummary = "尚未掃描";
    [ObservableProperty] [NotifyPropertyChangedFor(nameof(HasScanHelp))] private string scanHelp = "";
    public bool HasScanHelp => ScanHelp.Length > 0;
    [ObservableProperty] private int boundCount;
    [ObservableProperty] private int onlineCount;
    [ObservableProperty] private bool showUnboundOnly;

    [ObservableProperty]
    [NotifyPropertyChangedFor(nameof(HasSelection))]
    private SetupDevice? selectedDevice;
    public bool HasSelection => SelectedDevice is not null;
    [ObservableProperty] private int bindCamera;
    [ObservableProperty] private string bindIp = "";
    [ObservableProperty] private string bindCheck = "";
    [ObservableProperty] private bool bindOk;
    [ObservableProperty] private bool canPauseGrab;

    partial void OnSelectedDeviceChanged(SetupDevice? value)
    {
        ProvisionLog.Clear();
        if (value is null) return;
        BindCamera = value.Ccd > 0 ? value.Ccd : NextFreeCamera(value.Kind == "iport");
        BindIp = BindCamera > 0 ? Model.RuleIp(BindCamera) : "";
        CheckBind();
    }
    partial void OnBindCameraChanged(int value)
    {
        if (value >= 1 && value <= Model.Total) BindIp = Model.RuleIp(value);
        CheckBind();
    }
    partial void OnBindIpChanged(string value) => CheckBind();
    partial void OnShowUnboundOnlyChanged(bool value) => ApplyFilter();

    private int NextFreeCamera(bool lower)
    {
        var range = lower ? Enumerable.Range(Model.UpperCount + 1, Model.LowerCount) : Enumerable.Range(1, Model.UpperCount);
        foreach (var n in range)
            if (Model.Slot(n) is { Bound: false } && _allDevices.All(d => d.Ccd != n)) return n;
        return 0;
    }

    /// <summary>套用前的即時檢查（與代理端 provision 同規則；代理還會再擋一次）。</summary>
    private void CheckBind()
    {
        var d = SelectedDevice;
        BindOk = false;
        CanPauseGrab = false;
        if (d is null) { BindCheck = ""; return; }
        if (BindCamera < 1 || BindCamera > Model.Total) { BindCheck = $"Camera 編號須為 1–{Model.Total}"; return; }
        bool lower = !Model.IsUpper(BindCamera);
        if (d.Kind == "iport" && !lower) { BindCheck = $"⚠ 這台是 iPORT（下排 L803K），Camera {BindCamera} 在上排"; }
        else if (d.Kind == "basler" && lower) { BindCheck = $"⚠ 這台是 Basler（上排 raL8192），Camera {BindCamera} 在下排"; }
        else BindCheck = "";
        // 寫進相機的名字：上排 M 名稱（M4_6）、下排 CCDnn（2026-12-08 定案；camera_layout.json）
        var name = CameraLayoutModel.NameFor(BindCamera);
        var dupName = _allDevices.FirstOrDefault(x => x.Mac != d.Mac && (x.UserId == name || x.Ccd == BindCamera));
        if (dupName is not null) { BindCheck = $"✗ Camera {BindCamera}（{name}）已被 {dupName.Model} {dupName.Serial}（{dupName.Ip}，名字 {dupName.UserId}）使用 → 先把那台改到別的編號"; return; }
        var dupIp = _allDevices.FirstOrDefault(x => x.Mac != d.Mac && x.Ip == BindIp);
        if (dupIp is not null) { BindCheck = $"✗ IP {BindIp} 已被 {dupIp.Model} {dupIp.Serial} 使用 → 先把那台改到暫時位址（例 .101）"; return; }
        if (d.Busy == true)
        {
            // S05：取像中不能改 → 提供一鍵「暫停這台 Grab 並設定」（設完自動恢復）
            BindCheck = $"這台正被 {d.Grab} 的產線 Grab 使用中。確認現在沒有在跑片，再按「暫停 {d.Grab} 的 Grab 並設定」（設完自動恢復）。";
            CanPauseGrab = true;
            return;
        }
        if (string.IsNullOrEmpty(BindCheck))
            BindCheck = d.UserId == name && d.Ip == BindIp ? "✓ 已是這個設定（套用會重寫並讀回驗證）" : $"✓ 可套用：名稱 {name}、IP {BindIp}/24（Persistent）";
        BindOk = true;
    }

    private readonly List<SetupDevice> _allDevices = new();

    [RelayCommand]
    private async Task ScanAsync()
    {
        if (Busy) return;
        Busy = true;
        ScanNotes.Clear();
        ScanSummary = $"掃描中…（{_grabs.Count} 台 Grab 的所有網卡）";
        try
        {
            var tasks = _grabs.Select(async g =>
            {
                try { return (g.Name, Data: await g.Client.CamNetDiscoverAsync(), Err: (string?)null); }
                catch (Exception ex) { return (g.Name, Data: (JsonNode?)null, Err: ex.Message); }
            }).ToList();
            var results = await Task.WhenAll(tasks);
            var seen = new Dictionary<string, SetupDevice>();
            foreach (var (name, data, err) in results)
            {
                _grabUp[name] = err is null;
                if (err is not null)
                {
                    // S01：整台 Grab 沒回應（不是相機的問題）
                    ScanNotes.Add($"✗ {name} 沒有回應：這台 Grab 上的相機都掃不到。" +
                                  "→ 到「系統設定 › 系統狀態」看它是否綠燈、按「重新啟動」，30 秒後再掃；仍不行查主機電源與網路線。");
                    _svc.Log.Warn($"裝機掃描：{name} 代理無回應（{err}）");
                    continue;
                }
                var devs = data?["devices"] as JsonArray ?? new JsonArray();
                var ifs = string.Join("、", (data?["ifaces"] as JsonArray ?? new JsonArray()).OfType<JsonObject>()
                                              .Select(i => (string?)i["name"]));
                ScanNotes.Add($"{name}：{devs.Count} 台（網卡 {ifs}）" + ((bool?)data?["grab_active"] == true ? " ・ 產線 Grab 執行中" : ""));
                // 插上去就掃得到（GVCP 廣播不分網段），但取像要這台 Grab 有「自己那排」的網段位址 → 缺就提示去 ⓪ 加
                var row = RowOfGrab(name);
                var netPre = row == "up" ? "192.168.5." : row == "down" ? "192.168.4." : null;
                var hasNet = (data?["ifaces"] as JsonArray ?? new JsonArray()).OfType<JsonObject>()
                    .SelectMany(i => (i["addrs"] as JsonArray ?? new JsonArray()).Select(a => (string?)a ?? ""))
                    .Any(a => netPre is not null && a.StartsWith(netPre));
                if (netPre is not null && !hasNet)
                    ScanNotes.Add($"⚠ {name} 沒有 {netPre}x 位址：{(row == "up" ? "上排" : "下排")}相機看得到、可以改名和 IP，但不能取像。" +
                                  $"→「⓪ 主機與網路」在接交換機的相機網口按「設定」，加 {netPre}200/24、MTU 9000 →「試套用」→「確認保留」。");
                foreach (var o in devs.OfType<JsonObject>())
                {
                    var d = SetupDevice.From(o, name);
                    if (seen.TryGetValue(d.Mac, out var first))
                    {
                        // 兩台 Grab 都看得到（同交換機單一 VLAN）：歸給「排別相符」的那台，不是誰先回就給誰
                        // （否則 ② 的白名單會叫 UpGrab 去開下排相機）
                        var want = PreferredRow(d);
                        if (want is not null && RowOfGrab(name) == want && RowOfGrab(first.Grab) != want)
                        { d.AlsoSeenAt = first.Grab; seen[d.Mac] = d; }
                        else first.AlsoSeenAt = name;
                        continue;
                    }
                    seen[d.Mac] = d;
                }
            }
            _allDevices.Clear();
            _allDevices.AddRange(seen.Values.OrderBy(d => d.Ccd == 0 ? 999 : d.Ccd).ThenBy(d => d.Ip));
            int auto = SyncBindingsFromDevices();
            if (auto > 0) TrySave();
            MarkConflicts();
            ApplyFilter();
            RebuildSlots();
            ScanSummary = $"找到 {_allDevices.Count} 台 ・ 已綁定 {BoundCount}/{Model.Total} ・ 未綁定 {_allDevices.Count(d => d.Ccd == 0)}"
                          + (auto > 0 ? $" ・ 依名稱自動綁定 {auto} 台" : "");
            // S02：已綁定但這次沒掃到的台 → 列出編號與檢查步驟
            var missing = UpperSlots.Concat(LowerSlots).Where(x => x.State == "offline").Select(x => x.Camera).ToList();
            ScanHelp = missing.Count == 0 ? "" :
                $"少了 Camera {SetupPlanner.Ranges(missing)}：① 看相機背面電源燈 ② 看網路線兩端燈號（相機端、交換機或 Grab 端）" +
                "③ 燈不亮就重插或換線、換 port ④ 按「掃描相機」再掃一次。燈都亮仍沒有 → 換一台相機試。";
            if (_allDevices.Count == 0 && results.All(r => r.Err is null))
                ScanHelp = "一台相機都沒掃到：確認相機有上電、網路線有接到 Grab 或交換機；兩台 Grab 的相機網卡要有 192.168.5.x / 192.168.4.x 位址。";
        }
        finally { Busy = false; }
    }

    /// <summary>相機該歸哪一排：已命名 CCDnn → 依編號（上排 1–37）；未命名 → 依 IP 網段（.5 上排 / .4 下排）；判斷不了 = null。</summary>
    internal string? PreferredRow(SetupDevice d)
    {
        if (d.Ccd >= 1 && d.Ccd <= Model.Total) return Model.IsUpper(d.Ccd) ? "up" : "down";
        if (d.Ip.StartsWith("192.168.5.")) return "up";
        if (d.Ip.StartsWith("192.168.4.")) return "down";
        return null;
    }
    internal string? RowOfGrab(string agent) => Model.Grabs.FirstOrDefault(g => g.Agent == agent)?.Row;

    /// <summary>已命名 CCDnn 的相機 → 對應槽位記下 MAC/IP/在哪台 Grab。回更新了幾槽。</summary>
    private int SyncBindingsFromDevices()
    {
        int n = 0;
        foreach (var d in _allDevices.Where(d => d.Ccd >= 1 && d.Ccd <= Model.Total))
        {
            var s = Model.Slot(d.Ccd)!;
            if (_allDevices.Count(x => x.Ccd == d.Ccd) > 1) continue;    // 撞名：不自動綁，標衝突
            if (s.Mac == d.Mac && s.Ip == d.Ip && s.Grab == d.Grab && s.UserId == d.UserId) continue;
            s.Mac = d.Mac; s.Ip = d.Ip; s.Grab = d.Grab; s.Model = d.Model; s.Serial = d.Serial; s.UserId = d.UserId;
            n++;
        }
        return n;
    }

    private void MarkConflicts()
    {
        foreach (var d in _allDevices)
        {
            var notes = new List<string>();
            if (d.Ccd > 0 && _allDevices.Count(x => x.Ccd == d.Ccd) > 1) notes.Add($"名稱 {d.UserId} 重複");
            if (_allDevices.Count(x => x.Ip == d.Ip) > 1) notes.Add($"IP {d.Ip} 重複");
            if (!d.Reachable) notes.Add("主機沒有這個網段（只能改 IP）");
            if (d.Ccd > Model.Total) notes.Add($"編號超過 {Model.Total}");
            d.Conflict = string.Join("、", notes);
        }
    }

    private void ApplyFilter()
    {
        var keep = SelectedDevice?.Mac;
        Devices.Clear();
        foreach (var d in _allDevices.Where(d => !ShowUnboundOnly || d.Ccd == 0)) Devices.Add(d);
        SelectedDevice = Devices.FirstOrDefault(d => d.Mac == keep);
    }

    [RelayCommand]
    private async Task ApplyBindAsync()
    {
        var d = SelectedDevice;
        CheckBind();
        if (d is null || !BindOk || Busy) return;
        var g = _grabs.FirstOrDefault(x => x.Name == d.Grab);
        if (g.Client is null) { ProvisionLog.Add($"✗ 找不到 Grab 代理 {d.Grab}"); return; }
        Busy = true;
        ProvisionLog.Clear();
        var wname = CameraLayoutModel.NameFor(BindCamera);
        ProvisionLog.Add($"{d.Grab}：{d.Model} {d.Serial}（{d.Mac}）→ Camera {BindCamera}，名字 {wname} @ {BindIp}");
        try
        {
            var r = await g.Client.CamNetProvisionAsync(d.Mac, wname, BindIp);
            foreach (var l in (r?["log"] as JsonArray ?? new JsonArray())) ProvisionLog.Add((string?)l ?? "");
            if ((bool?)r?["ok"] != true) { Message = $"Camera {BindCamera} 設定失敗（看右側紀錄）"; return; }
            foreach (var s in Model.Cameras.Where(s => s.Mac == d.Mac && s.Camera != BindCamera))   // 同一台原本綁別的槽 → 解除
            { s.Mac = ""; s.Ip = ""; s.Serial = ""; s.Model = ""; s.UserId = ""; }
            var slot = Model.Slot(BindCamera)!;
            slot.Mac = d.Mac; slot.Ip = (string?)r?["ip"] ?? BindIp; slot.Grab = d.Grab; slot.Model = d.Model; slot.Serial = d.Serial;
            slot.UserId = wname;
            d.Ip = slot.Ip; d.UserId = wname; d.Ccd = BindCamera; d.NameKind = CameraLayoutModel.Resolve(wname).Kind;
            TrySave();
            MarkConflicts();
            RebuildSlots();
            Message = $"✓ Camera {BindCamera} = {d.Model} {d.Serial}，IP {slot.Ip}（斷電重開後保留）";
        }
        catch (Exception ex) { ProvisionLog.Add("✗ " + ex.Message); Message = ex.Message; }
        finally { Busy = false; }
    }

    /// <summary>點槽位格子：有相機在線 → 選它；空槽 → 若已選相機就把編號帶進去。</summary>
    [RelayCommand]
    private void PickSlot(SetupSlotItem? s)
    {
        if (s is null) return;
        if (PickSlotForAsk(s)) return;          // 首頁「這台新相機裝在哪？」：點格子 = 選位置
        var d = _allDevices.FirstOrDefault(x => x.Ccd == s.Camera);
        if (d is not null)
        {
            if (!Devices.Contains(d)) { ShowUnboundOnly = false; }
            SelectedDevice = Devices.FirstOrDefault(x => x.Mac == d.Mac);
        }
        else if (SelectedDevice is not null) BindCamera = s.Camera;
    }

    /// <summary>S05：停該台 Grab 服務 → 設名稱 / IP → 重新掃描 → 啟動 Grab（失敗也一定嘗試啟動回去）。</summary>
    [RelayCommand]
    private async Task PauseGrabAndApplyAsync()
    {
        var d = SelectedDevice;
        if (d is null || Busy) return;
        var g = _grabs.FirstOrDefault(x => x.Name == d.Grab);
        if (g.Client is null) return;
        ProvisionLog.Clear();
        ProvisionLog.Add($"暫停 {d.Grab} 的產線 Grab…");
        try
        {
            await g.Client.ServiceAsync("cfaoi-grab", "stop");
            await Task.Delay(1500);                       // 等相機釋放控制權
            await ScanAsync();
            SelectedDevice = Devices.FirstOrDefault(x => x.Mac == d.Mac);
            CheckBind();
            if (BindOk) await ApplyBindAsync();
            else ProvisionLog.Add("✗ " + BindCheck);
        }
        catch (Exception ex) { ProvisionLog.Add("✗ " + ex.Message); }
        finally
        {
            try { await g.Client.ServiceAsync("cfaoi-grab", "start"); ProvisionLog.Add($"✓ 已恢復 {d.Grab} 的產線 Grab"); }
            catch (Exception ex) { ProvisionLog.Add($"✗ 恢復 {d.Grab} 的 Grab 失敗：{ex.Message} → 到系統狀態按「啟動」"); }
        }
    }

    [RelayCommand]
    private void UnbindSlot()
    {
        if (BindCamera < 1) return;
        var s = Model.Slot(BindCamera);
        if (s is null) return;
        s.Mac = ""; s.Ip = ""; s.Serial = ""; s.Model = ""; s.Grab = ""; s.UserId = "";
        TrySave();
        RebuildSlots();
        Message = $"Camera {BindCamera} 已解除綁定（相機本身的名稱/IP 不變）";
    }

    /// <summary>上排 37 台名稱對照（內嵌 camera_layout.json；讀不到 → 空，格子只顯示編號）。</summary>
    private static readonly System.Collections.Generic.List<CameraLayoutEntry> CamLayout = CameraLayoutModel.Load().Cams;

    private void RebuildSlots()
    {
        UpperSlots.Clear(); LowerSlots.Clear();
        var online = _allDevices.GroupBy(d => d.Mac).ToDictionary(g => g.Key, g => g.First());
        var askFree = Asking is null ? null : FreeSlotsFor(Asking).ToHashSet();
        foreach (var s in SetupPlanner.Active(Model))
        {
            string state;
            if (!s.Bound) state = _allDevices.Count(x => x.Ccd == s.Camera) > 1 ? "conflict" : "empty";
            else if (_allDevices.Count == 0) state = "bound";                    // 尚未掃描：只知道有綁
            else if (online.TryGetValue(s.Mac, out var d)) state = d.Ccd == s.Camera && d.Ip == s.Ip ? "ok" : "conflict";
            else state = "offline";
            if (askFree is not null && askFree.Contains(s.Camera)) state = "ask";   // 首頁問「新相機裝在哪」：可以選的位置亮藍
            // 上排加一鍵取像名稱（M4_6；shared/camera_layout.json，2026-12-08）：格子第二行顯示，提示寫全線位置
            var lay = Model.IsUpper(s.Camera) ? CamLayout.FirstOrDefault(c => c.Pos == s.Camera) : null;
            var head = lay is null ? "" : $"{lay.Name}・{lay.CcdId}・由左數第 {lay.Pos} 台（站在機台正面看）\n";
            var item = new SetupSlotItem(s.Camera, state, head + (s.Bound ? $"{s.Model} {s.Serial}\n{s.Ip}\n{s.Grab}" : "未綁定"), lay?.Name ?? "");
            (Model.IsUpper(s.Camera) ? UpperSlots : LowerSlots).Add(item);
        }
        BoundCount = SetupPlanner.Active(Model).Count(s => s.Bound);
        OnlineCount = UpperSlots.Concat(LowerSlots).Count(x => x.State == "ok");
        Step1Done = BoundCount == Model.Total;
        Step1Progress = Model.Total == 0 ? 0 : 100.0 * BoundCount / Model.Total;
        Step1State = Step1Done ? $"{BoundCount} / {Model.Total} 完成" : $"{BoundCount} / {Model.Total} 已綁定";
    }

    // ══════════════════ ② 運算分配 ═════════════════════════════
    public ObservableCollection<SparkCardItem> SparkCards { get; } = new();
    public ObservableCollection<SetupChipItem> UpperChips { get; } = new();
    public ObservableCollection<SetupChipItem> LowerChips { get; } = new();
    public ObservableCollection<string> ComputeWarnings { get; } = new();
    public ObservableCollection<string> ApplyLog { get; } = new();
    public string MachineLine => $"{Model.Machine.SpeedMmS:0.#} mm/s ・ {Model.Machine.UmPerPx:0.#} µm/px ・ 每 {Model.Machine.FramePeriodS:0.000} s 每台一張 ・ 每片 {Model.Machine.FramesPerPanel} 張";

    internal static readonly string[] SparkColors = { "#4FA8E8", "#E39B4A", "#9B7FE0", "#5DBB7A" };
    private IBrush SparkBrush(string id)
    {
        int i = Model.Sparks.FindIndex(s => s.Id == id);
        return Brush.Parse(i < 0 ? "#4D535B" : SparkColors[i % SparkColors.Length]);
    }

    [RelayCommand] private void PresetRow() { SetupPlanner.AssignByRow(Model); Recompute(); Message = "已分配：上排 → 第一台、下排 → 第二台（尚未套用）"; }
    [RelayCommand] private void PresetHalf() { SetupPlanner.AssignHalf(Model); Recompute(); Message = "已分配：依編號平分（尚未套用）"; }
    [RelayCommand] private void PresetBalance() { SetupPlanner.AssignBalanced(Model); Recompute(); Message = "已依每台每張 ms 平衡（尚未套用）"; }
    [RelayCommand] private void CycleChip(SetupChipItem? c) { if (c is null) return; SetupPlanner.Cycle(Model, c.Camera); Recompute(); }

    public void Recompute()
    {
        // 從未分配過（新機）→ 預設平分
        if (Model.Sparks.Count > 0 && SetupPlanner.Active(Model).All(c => string.IsNullOrEmpty(c.Spark)))
            SetupPlanner.AssignHalf(Model);
        var loads = SetupPlanner.Estimate(Model);
        SparkCards.Clear();
        foreach (var s in Model.Sparks)
        {
            var l = loads.First(x => x.Id == s.Id);
            var cams = SetupPlanner.Active(Model).Where(c => c.Spark == s.Id).ToList();
            var src = string.Join(" ・ ", cams.GroupBy(c => SetupPlanner.GrabOf(Model, c))
                                             .Select(g => $"{(string.IsNullOrEmpty(g.Key) ? "?" : g.Key)}：Camera {SetupPlanner.Ranges(g.Select(c => c.Camera))}"));
            SparkCards.Add(new SparkCardItem(this, s, l, SparkBrush(s.Id), src));
        }
        UpperChips.Clear(); LowerChips.Clear();
        foreach (var c in SetupPlanner.Active(Model))
        {
            double ms = SetupPlanner.MsOf(Model, c);
            var chip = new SetupChipItem(c.Camera, c.Spark, SparkBrush(c.Spark), ms, ms > SetupPlanner.SlowMs, c.MsPerFrame > 0);
            (Model.IsUpper(c.Camera) ? UpperChips : LowerChips).Add(chip);
        }
        ComputeWarnings.Clear();
        foreach (var l in loads.Where(l => l.Level != "ok"))
            ComputeWarnings.Add(l.Level == "over"
                ? $"{l.Id} 預估 {l.LoadPct:0}% > 100%：掃描結束後還要 {l.LagS:0.0} s 才出完資料 → 搬幾台到別的 Spark"
                : $"{l.Id} 預估 {l.LoadPct:0}%（≥ 85%）：之後加外圍線路區檢查會再增加負載");
        var multi = SetupPlanner.Active(Model).GroupBy(c => c.Spark)
            .Where(g => g.Select(c => SetupPlanner.GrabOf(Model, c)).Distinct().Count() > 1).Select(g => g.Key).ToList();
        foreach (var id in multi)
            ComputeWarnings.Add($"{id} 同時收兩台 Grab 的圖：Spark 端要能接收多來源，且兩台 Grab → {id} 的網路路徑要先通");
        foreach (var e in SetupPlanner.Validate(Model)) ComputeWarnings.Add("✗ " + e);

        var max = loads.OrderByDescending(l => l.Load).FirstOrDefault();
        if (max is null || max.Cams == 0) { MaxLoadText = "—"; MaxLoadDetail = "尚未分配"; MaxLoadBrush = Brushes.Gray; }
        else
        {
            MaxLoadText = $"{max.LoadPct:0}%";
            MaxLoadDetail = $"{max.Id}・每 {max.PeriodMs / 1000:0.000} s 一批 {max.Cams} 張";
            MaxLoadBrush = LevelBrush(max.Level);
        }
        Step2Done = !string.IsNullOrEmpty(Model.RoutesAppliedAt);
        Step2State = Step2Done ? $"已套用 {Model.RoutesAppliedAt}" : "尚未套用";
        OnPropertyChanged(nameof(MachineLine));
    }

    internal static IBrush LevelBrush(string level) => level switch
    {
        "over" => AtCcdItem.Res("Bad", "#E85F4D"),
        "warn" => AtCcdItem.Res("Warn", "#E5B045"),
        _ => AtCcdItem.Res("Ok", "#42C57E"),
    };

    internal void SparkDestEdited() { TrySave(); Recompute(); }

    [RelayCommand]
    private async Task ApplyComputeAsync()
    {
        if (Busy) return;
        ApplyLog.Clear();
        var errs = SetupPlanner.Validate(Model);
        if (errs.Count > 0) { foreach (var e in errs) ApplyLog.Add("✗ " + e); Message = "有項目未完成，無法套用"; return; }
        Busy = true;
        try
        {
            var routes = SetupPlanner.BuildRoutes(Model);
            bool allOk = true;
            foreach (var (grab, map) in routes)
            {
                var g = _grabs.FirstOrDefault(x => x.Name == grab);
                if (g.Client is null) { ApplyLog.Add($"✗ {grab}：找不到這台 Grab 的節點代理（appsettings Agents）"); allOk = false; continue; }
                try
                {
                    var r = await g.Client.RoutesSetAsync(map);
                    var uses = r?["grab_uses_file"];
                    ApplyLog.Add($"✓ {grab}：{(int?)r?["cams"]} 台路由寫入 {(string?)r?["file"]}");
                    if (uses is not null && (bool?)uses == false)
                        ApplyLog.Add($"  ⚠ {grab} 的產線 Grab 沒有帶 --rdma-dest-map → /etc/default/cfaoi-grab 的 GRAB_EXTRA 加上後重啟才生效");
                    else ApplyLog.Add($"  {grab} 重啟 Grab（系統設定 › 系統狀態）後生效");
                }
                catch (Exception ex) { ApplyLog.Add($"✗ {grab}：{ex.Message}"); allOk = false; }
            }
            // 每台 Grab 只開自己那一排的相機（SET_CAM_MAP = 嚴格模式：沒列在映射裡的相機拒開）。
            // 交換機是同一個廣播域時兩台 Grab 都看得到全部相機；沒有這份白名單，Grab 設 ALL 就可能開到另一排的相機且不報錯
            //（2026-12-05 交換機盤點：HPE 5945 全部埠 VLAN 1）。
            foreach (var gh in Model.Grabs.Where(g => g.Node.Length > 0))
            {
                var entries = SetupPlanner.Active(Model).Where(c => c.Bound && SetupPlanner.GrabOf(Model, c) == gh.Agent)
                    .Select(c => c.MapEntry).ToList();
                if (entries.Count == 0) continue;
                var client = _svc.Connection.AllGrabs().FirstOrDefault(x => x.Name == gh.Node).Client;
                if (client is null || !_svc.Connection.IsNodeConnected(gh.Node))
                { ApplyLog.Add($"⚠ {gh.Agent}：Control 沒連上它的取像程式，相機白名單（{entries.Count} 台）沒送 → 連上後再按一次套用"); continue; }
                try
                {
                    var r = await client.SetCamMapAsync(entries);
                    ApplyLog.Add(r?["status"]?.GetValue<string>() == "OK"
                        ? $"✓ {gh.Agent}：只開自己的 {entries.Count} 台相機（Camera {SetupPlanner.Ranges(entries.Select(e => e.CamId))}）"
                        : $"✗ {gh.Agent} 相機白名單：{r?["error"]?.GetValue<string>() ?? "無回應"}");
                }
                catch (Exception ex) { ApplyLog.Add($"✗ {gh.Agent} 相機白名單：{ex.Message}"); }
            }
            var extra = SetupPlanner.ExtraIpNodes(Model, _svc.Config.ActiveIpNode);
            ConfigLoader.SaveExtraIpNodes(extra, ConfigBasePath);
            _svc.Config.ExtraIpNodes.Clear();
            _svc.Config.ExtraIpNodes.AddRange(extra);
            ApplyLog.Add($"✓ Control 運算節點：{_svc.Config.ActiveIpNode}" + (extra.Count > 0 ? " + " + string.Join(", ", extra) : "")
                         + "（下次 CF_LOAD_RECIPE 生效；新增節點的連線需重開 Control）");
            if (allOk) Model.RoutesAppliedAt = DateTime.Now.ToString("yyyy-MM-dd HH:mm");
            TrySave();
            Recompute();
            Message = allOk ? "✓ 運算分配已套用" : "部分 Grab 未套用成功（看下方紀錄）";
            _svc.Log.Info($"[裝機設定] 運算分配套用：{string.Join("；", SparkCards.Select(s => $"{s.Id} {s.Cams} 台 {s.LoadText}"))}");
        }
        finally { Busy = false; }
    }

    private void TrySave()
    {
        PublishNodeMaps();
        try { Model.Save(_setupPath); }
        catch (Exception ex) { Message = $"✗ 儲存 {_setupPath} 失敗：{ex.Message}"; }
    }
}

// ── 列表項目 ───────────────────────────────────────────────────────────

/// <summary>掃描到的一台相機（① 表格一列）。</summary>
public sealed partial class SetupDevice : ObservableObject
{
    public string Mac { get; init; } = "";
    [ObservableProperty] private string ip = "";
    public string Subnet { get; init; } = "";
    public string Model { get; init; } = "";
    public string Manufacturer { get; init; } = "";
    public string Serial { get; init; } = "";
    [ObservableProperty] [NotifyPropertyChangedFor(nameof(BindText))] private string userId = "";
    [ObservableProperty] [NotifyPropertyChangedFor(nameof(BindText), nameof(StatusText), nameof(StatusBrush))] private int ccd;
    public string Kind { get; init; } = "";
    /// <summary>名字種類：ccd（CCDnn）/ module（M4_6 等對照表名字）/ factory（出廠名、空白 = 新相機）。</summary>
    public string NameKind { get; set; } = "factory";
    public string Grab { get; init; } = "";
    public string Iface { get; init; } = "";
    public bool Reachable { get; init; }
    public bool? Busy { get; init; }
    [ObservableProperty] private string alsoSeenAt = "";
    [ObservableProperty] [NotifyPropertyChangedFor(nameof(StatusText), nameof(StatusBrush), nameof(HasConflict))] private string conflict = "";

    public string KindText => Kind == "iport" ? "iPORT（L803K）" : Kind == "basler" ? "Basler" : "未知";
    public string BindText => Ccd > 0 ? $"Camera {Ccd}" : string.IsNullOrEmpty(UserId) ? "未綁定" : $"未綁定（{UserId}）";
    public string WhereText => $"{Grab} › {Iface}" + (string.IsNullOrEmpty(AlsoSeenAt) ? "" : $"（{AlsoSeenAt} 也看得到）");
    public string IpModeText => "Persistent";
    public bool HasConflict => !string.IsNullOrEmpty(Conflict);
    public string StatusText => HasConflict ? Conflict : Busy == true ? "取像中" : Ccd > 0 ? "已綁定" : "新相機";
    public IBrush StatusBrush => HasConflict ? AtCcdItem.Res("Bad", "#E85F4D")
                               : Ccd > 0 ? AtCcdItem.Res("Ok", "#42C57E") : AtCcdItem.Res("Warn", "#E5B045");

    public static SetupDevice From(JsonObject o, string grab)
    {
        static string S(JsonNode? n) { try { return n?.GetValue<string>() ?? ""; } catch { return ""; } }
        bool? busy = null;
        try { busy = o["busy"]?.GetValue<bool>(); } catch { }
        int ccd = 0;
        try { ccd = o["ccd"]?.GetValue<int>() ?? 0; } catch { }
        if (ccd == 0) ccd = CameraLayoutModel.Resolve(S(o["user_id"])).Cam;   // 舊版代理不認 M4_6 → Control 自己換算
        bool reach = false;
        try { reach = o["reachable"]?.GetValue<bool>() ?? false; } catch { }
        return new SetupDevice
        {
            Mac = S(o["mac"]).ToLowerInvariant(), Ip = S(o["ip"]), Subnet = S(o["subnet"]), Model = S(o["model"]),
            Manufacturer = S(o["manufacturer"]), Serial = S(o["serial"]), UserId = S(o["user_id"]), Ccd = ccd,
            Kind = S(o["kind"]), Grab = grab,
            NameKind = S(o["name_kind"]) is { Length: > 0 } nk ? nk : CameraLayoutModel.Resolve(S(o["user_id"])).Kind, Iface = S(o["iface"]), Reachable = reach, Busy = busy,
        };
    }
}

/// <summary>Camera 1–55 槽位格子（① 下方）。State：ok / offline / conflict / empty / bound。</summary>
public sealed record SetupSlotItem(int Camera, string State, string Tip, string Name = "")
{
    public bool HasName => Name.Length > 0;
    public IBrush Fill => State switch
    {
        "ok" => AtCcdItem.Res("Ok", "#42C57E"),
        "bound" => AtCcdItem.Res("Accent", "#1CB4C6"),
        "ask" => AtCcdItem.Res("Accent", "#1CB4C6"),
        "offline" => AtCcdItem.Res("Txt3", "#797E86"),
        "conflict" => AtCcdItem.Res("Bad", "#E85F4D"),
        _ => AtCcdItem.Res("Bg3", "#282C32"),
    };
    public IBrush Ink => State is "empty" ? AtCcdItem.Res("Txt2", "#A6AAB0") : AtCcdItem.Res("AccentInk", "#15181E");
}

/// <summary>② 每台相機的格子：邊框色 = 由哪台 Spark 算；數字 = 每張 ms。</summary>
public sealed record SetupChipItem(int Camera, string Spark, IBrush Tint, double Ms, bool Slow, bool Measured)
{
    public string MsText => Ms.ToString("0.0");
    public IBrush MsBrush => Slow ? AtCcdItem.Res("Warn", "#E5B045") : AtCcdItem.Res("Txt2", "#A6AAB0");
    public string Tip => $"Camera {Camera} → {Spark}，每張 {Ms:0.0} ms（{(Measured ? "自動調整實測" : "預設估計")}）；點一下換到下一台 Spark";
}

/// <summary>② 一台 Spark 的負載卡。</summary>
public sealed partial class SparkCardItem : ObservableObject
{
    private readonly SetupViewModel _vm;
    private readonly SparkUnit _s;
    public SparkCardItem(SetupViewModel vm, SparkUnit s, SparkLoad l, IBrush tint, string src)
    {
        _vm = vm; _s = s; Tint = tint; Source = string.IsNullOrEmpty(src) ? "（沒有分到相機）" : src;
        Id = s.Id; Node = s.Node; Cams = l.Cams;
        LoadText = l.Cams == 0 ? "—" : $"{l.LoadPct:0}%";
        LoadWidth = Math.Min(1.0, l.Load);
        LoadBrush = SetupViewModel.LevelBrush(l.Level);
        BatchText = $"{l.BatchMs:0} ms";
        LagText = l.Cams == 0 ? "—" : $"+{l.LagS:0.00} s";
        BandwidthText = $"{l.BandwidthGbps:0.0} Gb/s";
        FramesText = $"{l.FramesPerPanel}";
        PanelText = $"{l.PanelS:0.0} / {l.TaktS:0} s";
        SlowText = l.SlowCams > 0 ? $"{l.SlowCams} 台較慢" : "";
        rdmaDest = s.RdmaDest;
    }
    public string Id { get; }
    public string Node { get; }
    public int Cams { get; }
    public IBrush Tint { get; }
    public string Source { get; }
    public string LoadText { get; }
    public double LoadWidth { get; }
    public IBrush LoadBrush { get; }
    public string BatchText { get; }
    public string LagText { get; }
    public string BandwidthText { get; }
    public string FramesText { get; }
    public string PanelText { get; }
    public string SlowText { get; }
    public string CamsText => $"{Cams} 台";
    [ObservableProperty] private string rdmaDest;
    [RelayCommand]
    private void SaveDest()
    {
        if (!SetupPlanner.DestOk(RdmaDest)) return;
        _s.RdmaDest = RdmaDest.Trim();
        _vm.SparkDestEdited();
    }
}
