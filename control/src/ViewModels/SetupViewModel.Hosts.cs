using System;
using System.Collections.Generic;
using System.Collections.ObjectModel;
using System.Linq;
using System.Text.Json.Nodes;
using System.Threading.Tasks;
using Avalonia.Media;
using Avalonia.Threading;
using CommunityToolkit.Mvvm.ComponentModel;
using CommunityToolkit.Mvvm.Input;
using CfAoiControl.Controllers;
using CfAoiControl.Models;
using CfAoiControl.Services;

namespace CfAoiControl.ViewModels;

// ============================================================================
// 裝機設定 ⓪ 主機與網路（上下排 Grab、上下排 IP）＋ 降級運轉（2026-12-05；設計稿「主機與網路設定」「降級運轉」）。
// 主機資訊全部經各主機的節點代理（NETINFO / RESOURCE / NETTEST / NETSET / STATUS），Control 不直接碰 Linux。
// ============================================================================
public sealed partial class SetupViewModel
{
    public bool IsHosts => Screen == "hosts";
    public bool IsDegrade => Screen == "degrade";
    partial void OnScreenChanged(string value)
    {
        Capture.Active = value == "capture";
        OnPropertyChanged(nameof(IsHosts));
        OnPropertyChanged(nameof(IsDegrade));
        if (value == "hosts" && HostCards.Count == 0) _ = RefreshHostsAsync();
        if (value == "degrade") RefreshDegradeState();
    }

    private DegradeService? _degrade;
    public DegradeService Degrade => _degrade ??= new DegradeService(_svc, AgentByName, () => Model) { ConfigBasePath = ConfigBasePath };
    private readonly Dictionary<string, AgentClient> _agentCache = new();
    /// <summary>測試用：指定代理（名稱 → client）；null = 依 appsettings Agents。</summary>
    public Func<string, AgentClient?>? AgentOverride { get; set; }
    private AgentClient? AgentByName(string name)
    {
        if (AgentOverride is not null) return AgentOverride(name);
        if (_agentCache.TryGetValue(name, out var c)) return c;
        var g = _grabs.FirstOrDefault(x => x.Name == name);
        if (g.Client is not null) return _agentCache[name] = g.Client;
        var a = _svc.Config.Agents.FirstOrDefault(x => x.Name == name);
        return a is null ? null : _agentCache[name] = new AgentClient(a.Host, a.Port);
    }

    /// <summary>節點名 ↔ 人話 / 代理名（異常卡、離線診斷用）。裝機設定載入與每次存檔後呼叫。</summary>
    public void PublishNodeMaps() => Model.FillNodeMaps(_svc.NodeLabels, _svc.NodeAgents, _svc.GrabCams,
        _svc.Config.Agents.Where(a => a.Label.Length > 0).GroupBy(a => a.Name).ToDictionary(g => g.Key, g => g.First().Label));

    // ══ ⓪ 主機與網路 ════════════════════════════════════════
    public ObservableCollection<HostCardItem> HostCards { get; } = new();
    public ObservableCollection<HostLinkItem> HostLinks { get; } = new();
    [ObservableProperty] private string hostsMessage = "";
    [ObservableProperty] private bool hostsBusy;
    public bool NetLocked => _svc.InProduction;
    public string NetLockText => _svc.InProduction ? "生產中：網路設定鎖住" : "";
    /// <summary>網路設定檔（plant.json）從哪裡讀的（工程師看；ToolTip）。</summary>
    public string PlantSource => PlantNetModel.Default.Source;

    private IEnumerable<(string Role, string Agent, string Node, IBrush Tint, PlantHost? Plan)> HostRoles()
    {
        var plant = PlantNetModel.Default.Hosts;
        string AgentHost(string agent) => _svc.Config.Agents.FirstOrDefault(a => a.Name == agent)?.Host ?? "";
        for (int i = 0; i < Model.Grabs.Count; i++)
        {
            var g = Model.Grabs[i];
            yield return (g.Row == "down" ? "下Grab" : "上Grab", g.Agent, g.Node, Brush.Parse(g.Row == "down" ? "#E39B4A" : "#4FA8E8"),
                          PlantNetModel.Find(plant, "grab", new[] { g.Agent }, AgentHost(g.Agent), i, g.Row));
        }
        for (int i = 0; i < Model.Sparks.Count; i++)
        {
            var s = Model.Sparks[i];
            yield return (i == 0 ? "上ip" : i == 1 ? "下ip" : $"第 {i + 1} 台 ip（{s.Id}）", s.Agent, s.Node,
                          Brush.Parse(i == 0 ? "#4FA8E8" : "#E39B4A"),
                          PlantNetModel.Find(plant, "ip", new[] { s.Agent, s.Id }, AgentHost(s.Agent), i));
        }
    }

    /// <summary>卡片先依設定檔列出「應該」（連不上也看得到），讀完 NETINFO 再填「現在」。</summary>
    private void EnsureHostCards()
    {
        if (HostCards.Count > 0) return;
        foreach (var r in HostRoles()) HostCards.Add(new HostCardItem(this, r.Role, r.Agent, r.Node, r.Tint, r.Plan));
    }

    [RelayCommand]
    private async Task RefreshHostsAsync()
    {
        if (HostsBusy) return;
        HostsBusy = true;
        HostsMessage = "讀取中…";
        try
        {
            EnsureHostCards();
            var cards = HostRoles().Select(r => new HostCardItem(this, r.Role, r.Agent, r.Node, r.Tint, r.Plan)).ToList();
            await Task.WhenAll(cards.Select(c => c.LoadAsync(AgentByName(c.Agent))));
            HostCards.Clear();
            foreach (var c in cards) HostCards.Add(c);
            await TestLinksAsync();
            int bad = HostCards.Sum(c => c.PlanRows.Count(r => r.NeedsFix));
            HostsMessage = $"{DateTime.Now:HH:mm:ss} 更新"
                           + (HostCards.Any(c => !c.Online) ? " ・ 有主機連不上" : "")
                           + (bad > 0 ? $" ・ {bad} 張網卡要設定" : HostCards.All(c => c.Online) ? " ・ 網路設定都對" : "");
        }
        finally { HostsBusy = false; OnPropertyChanged(nameof(NetLocked)); OnPropertyChanged(nameof(NetLockText)); }
    }

    /// <summary>「自動設定」：把這張網卡改成設定檔的位址 / MTU → 先檢查 → 試套用（120 秒內按「保留」，否則主機自動還原）。</summary>
    internal async Task AutoFixNicAsync(HostPlanRow row)
    {
        var card = row.Card;
        var nic = card.Nics.FirstOrDefault(n => n.Name == row.Iface);
        if (nic is null) { HostsMessage = $"{card.Role} 找不到網卡 {row.Iface}"; return; }
        BeginNetEdit(nic);
        NetEditIp = string.Join(", ", row.Plan.Addrs);
        NetEditMtu = row.Plan.Mtu > 0 ? row.Plan.Mtu.ToString() : NetEditMtu;
        NetEditManual = false;
        await ValidateNetEditAsync();
        if (NetEditCanApply) await ApplyNetEditAsync();
    }

    /// <summary>連線拓樸：Control → 每個節點（心跳）、每台 Grab → 它的 Spark RDMA 位址（Grab 代理 NETTEST）。</summary>
    [RelayCommand]
    private async Task TestLinksAsync()
    {
        HostLinks.Clear();
        foreach (var (role, agent, node, _, _) in HostRoles())
            if (node.Length > 0)
                HostLinks.Add(new HostLinkItem($"Control → {role}", _svc.Connection.IsNodeConnected(node),
                    _svc.Connection.IsNodeConnected(node) ? "連線中" : "斷線"));
        foreach (var g in Model.Grabs)
        {
            var dests = SetupPlanner.Active(Model).Where(c => SetupPlanner.GrabOf(Model, c) == g.Agent)
                .Select(c => Model.Sparks.FirstOrDefault(s => s.Id == c.Spark)).Where(s => s is not null).Distinct().ToList();
            var a = AgentByName(g.Agent);
            foreach (var s in dests)
            {
                var host = s!.RdmaDest.Split(':')[0];
                var name = $"{(g.Row == "down" ? "下Grab" : "上Grab")} → {s.Id}（RDMA {host}）";
                if (a is null || host.Length == 0) { HostLinks.Add(new HostLinkItem(name, false, "沒有代理或送圖位址")); continue; }
                try
                {
                    var r = await a.NetTestAsync(new[] { (host, 0) });
                    var res = (r?["results"] as JsonArray)?.FirstOrDefault();
                    bool ok = (bool?)res?["ok"] ?? false;
                    HostLinks.Add(new HostLinkItem(name, ok, ok ? $"{(double?)res?["avg_ms"] ?? 0:0.00} ms" : "不通"));
                }
                catch (Exception ex) { HostLinks.Add(new HostLinkItem(name, false, "測不了", ex.Message)); }
            }
        }
    }

    // ── 設定網口 IP（試套用 + 自動還原）──────────────────────
    [ObservableProperty] [NotifyPropertyChangedFor(nameof(HasNetEdit))] private HostNicItem? netEdit;
    public bool HasNetEdit => NetEdit is not null;
    [ObservableProperty] private string netEditIp = "";
    [ObservableProperty] private string netEditMtu = "";
    [ObservableProperty] private string netEditCheck = "";
    [ObservableProperty] private bool netEditCanApply;
    [ObservableProperty] private string netEditToken = "";
    /// <summary>檢查結果：改的是 Control 連這台的網卡、且只改 MTU（位址不變）→ 套用時帶 allow_control_iface。</summary>
    private bool _netEditAllowCut;
    public bool NetEditPending => NetEditToken.Length > 0;
    partial void OnNetEditTokenChanged(string value) => OnPropertyChanged(nameof(NetEditPending));
    /// <summary>手動修改（進階）：顯示 IP / MTU 欄位與「先檢查」「試套用」。自動設定時收起來。</summary>
    [ObservableProperty] private bool netEditManual;

    public void BeginNetEdit(HostNicItem nic)
    {
        NetEdit = nic;
        NetEditIp = nic.Ip == "—" ? "" : nic.Ip;   // 全部位址（ipv4 是整組取代，只帶第一個會把其他的刪掉）
        NetEditMtu = nic.Mtu > 0 ? nic.Mtu.ToString() : "";
        NetEditCheck = ""; NetEditCanApply = false; NetEditToken = ""; _netEditAllowCut = false;
        NetEditManual = true;
    }

    private static List<string> SplitAddrs(string s) =>
        s.Split(new[] { ',', ' ', ';' }, StringSplitOptions.RemoveEmptyEntries).Select(x => x.Trim()).Where(x => x.Length > 0 && x != "—").ToList();

    /// <summary>這次編輯有沒有改位址（ipv4 是整組取代：跟目前整組比，不分順序）。</summary>
    private bool NetEditIpChanged => NetEdit is not null && !PlantNetModel.AddrsMatch(SplitAddrs(NetEditIp), SplitAddrs(NetEdit.Ip));

    private JsonObject NetSetParams(bool apply)
    {
        var addrs = SplitAddrs(NetEditIp);
        var p = new JsonObject { ["iface"] = NetEdit!.Name, ["apply"] = apply };
        if (addrs.Count == 1) p["ipv4"] = addrs[0];
        else if (addrs.Count > 1) p["ipv4"] = new JsonArray(addrs.Select(a => (JsonNode)a).ToArray());   // 代理收 1–4 個
        if (int.TryParse(NetEditMtu, out var mtu)) p["mtu"] = mtu;
        return p;
    }

    [RelayCommand]
    private async Task ValidateNetEditAsync()
    {
        if (NetEdit is null) return;
        NetEditCanApply = false;
        if (_svc.InProduction) { NetEditCheck = "✗ 生產中不能改網路，先暫停送片"; return; }
        var a = AgentByName(NetEdit.Card.Agent);
        if (a is null) { NetEditCheck = "✗ 這台沒有代理，不能設定"; return; }
        try
        {
            _netEditAllowCut = false;
            var r = await a.NetSetAsync(NetSetParams(false));
            // Control 連這台用的網卡（would_cut_control）：只改 MTU → 帶 allow_control_iface 重新檢查；改位址 → 不能試套用（必定被還原）
            if ((bool?)r?["would_cut_control"] == true)
            {
                var (allow, block) = NetSetPolicy.Decide(true, NetEditIpChanged);
                if (block != "")
                {
                    NetEditCheck = "✗ " + block + "\n" + string.Join("\n", NetSetPolicy.TeachSteps(NetEdit.Name, NetEditIp.Trim()).Select((x, i) => $"{i + 1}. {x}"));
                    return;
                }
                if (allow)
                {
                    var p2 = NetSetParams(false);
                    p2["allow_control_iface"] = true;
                    r = await a.NetSetAsync(p2);
                    _netEditAllowCut = true;
                }
            }
            var lines = (r?["problems"] as JsonArray ?? new JsonArray()).Select(x => "✕ " + ((string?)x ?? "")).ToList();
            lines.AddRange((r?["warnings"] as JsonArray ?? new JsonArray()).Select(x => "⚠ " + ((string?)x ?? "")));
            bool cut = (bool?)r?["would_cut_control"] ?? false;
            bool ok = (bool?)r?["ok"] ?? true;
            if (cut) lines.Add("⚠ Control 連這台的網卡：改錯 120 秒後自動還原");
            NetEditCheck = (ok ? "✓ 檢查通過" : "✗ 檢查沒過") + (lines.Count > 0 ? "\n" + string.Join("\n", lines) : "");
            NetEditCanApply = ok;
        }
        catch (Exception ex) { NetEditCheck = $"✗ {ex.Message}"; }
    }

    [RelayCommand]
    private async Task ApplyNetEditAsync()
    {
        if (NetEdit is null || !NetEditCanApply) return;
        var a = AgentByName(NetEdit.Card.Agent);
        if (a is null) return;
        try
        {
            var p = NetSetParams(true);
            if (_netEditAllowCut) p["allow_control_iface"] = true;   // 只在「Control 的網卡、位址不變」時帶（改位址必定被還原 → 檢查時已擋下）
            var r = await a.NetSetAsync(p);
            NetEditToken = (string?)r?["token"] ?? "";
            NetEditCheck = $"已試套用：{(int?)r?["rollback_in_s"] ?? 120} 秒內按「保留」，否則自動還原";
            _svc.Log.Warn($"[主機網路] {NetEdit.Card.Role} {NetEdit.Name} 試套用 {NetEditIp}（MTU {NetEditMtu}）");
        }
        catch (Exception ex) { NetEditCheck = $"✗ 套用失敗：{ex.Message}"; }
    }

    [RelayCommand]
    private async Task ConfirmNetEditAsync(string? keep)
    {
        if (NetEdit is null || NetEditToken.Length == 0) return;
        var a = AgentByName(NetEdit.Card.Agent);
        if (a is null) return;
        bool k = keep == "keep";
        try
        {
            await a.NetSetAsync(new JsonObject { ["action"] = k ? "confirm" : "rollback", ["token"] = NetEditToken });
            NetEditCheck = k ? "✓ 已保留" : "已還原";
            _svc.Log.Info($"[主機網路] {NetEdit.Card.Role} {NetEdit.Name} {(k ? "確認保留" : "還原")}");
            NetEditToken = "";
            await RefreshHostsAsync();
        }
        catch (Exception ex) { NetEditCheck = $"✗ {ex.Message}（連不上會在 120 秒後自動還原）"; }
    }

    [RelayCommand] private void CloseNetEdit() { NetEdit = null; NetEditToken = ""; }

    // ══ 降級運轉 ═════════════════════════════════════════════
    [ObservableProperty] private string degradeState = "";
    [ObservableProperty] private bool degradeActive;
    [ObservableProperty] private string degradeMessage = "";
    [ObservableProperty] private DegradePlan? degradePlan;
    public ObservableCollection<PreCheckItem> DegradeChecks { get; } = new();
    public ObservableCollection<int> DisabledCams { get; } = new();
    [ObservableProperty] private string degradeTitle = "";
    [ObservableProperty] private bool degradeCanRun;

    /// <summary>異常卡「降級運轉」：cams / spark:{node} / grab:{node}。</summary>
    public void OpenDegrade(string what)
    {
        Screen = "degrade";
        _ = PlanDegradeAsync(what);
    }

    private void RefreshDegradeState()
    {
        DegradeActive = Degrade.Active;
        DegradeState = Degrade.Active ? Degrade.StateText() : "正常配置";
        DisabledCams.Clear();
        foreach (var c in _svc.Config.Grab.BypassCcds.OrderBy(c => c)) DisabledCams.Add(c);
    }

    [RelayCommand]
    private async Task PlanDegradeAsync(string? what)
    {
        DegradeChecks.Clear(); DegradeMessage = "檢查中…"; DegradeCanRun = false; DegradePlan = null;
        try
        {
            var p = what switch
            {
                "cams" => await Degrade.PlanDisableCamsAsync(),
                { } w when w.StartsWith("spark:") => await Degrade.PlanSingleSparkAsync(w[6..]),
                { } w when w.StartsWith("grab:") => await Degrade.PlanSingleGrabAsync(w[5..]),
                _ => null,
            };
            if (p is null) { DegradeMessage = ""; return; }
            DegradePlan = p;
            DegradeTitle = p.Kind switch { "cams" => "停用找不到的相機", "spark" => "改由一台 ip 計算", _ => "改用一台 Grab" };
            foreach (var c in p.Checks) DegradeChecks.Add(new PreCheckItem(c));
            DegradeCanRun = p.CanExecute && (p.Kind != "cams" || p.Cams.Count > 0);
            DegradeMessage = p.Summary + (DegradeCanRun || (p.Kind == "cams" && p.Cams.Count == 0) ? ""
                             : (p.Summary.Length > 0 ? "。" : "") + "檢查沒全部通過，不能切換");
        }
        catch (Exception ex) { DegradeMessage = $"檢查失敗：{ex.Message}"; }
    }

    [RelayCommand]
    private async Task RunDegradeAsync()
    {
        var p = DegradePlan;
        if (p is null || !DegradeCanRun) return;
        DegradeMessage = "切換中…";
        var (ok, msg) = p.Kind switch
        {
            "cams" => await Degrade.DisableCamsAsync(p.Cams),
            "spark" => await Degrade.ExecuteSingleSparkAsync(p),
            _ => await Degrade.ExecuteSingleGrabAsync(p),
        };
        DegradeMessage = (ok ? "✓ " : "✗ ") + msg;
        DegradeCanRun = false;
        RefreshDegradeState();
    }

    [RelayCommand]
    private async Task EnableCamAsync(int cam)
    {
        var (ok, msg) = await Degrade.EnableCamAsync(cam);
        DegradeMessage = (ok ? "✓ " : "✗ ") + msg;
        RefreshDegradeState();
    }

    [RelayCommand]
    private async Task RestoreNormalAsync()
    {
        var (ok, msg) = await Degrade.RestoreAsync();
        DegradeMessage = (ok ? "✓ " : "✗ ") + msg;
        RefreshDegradeState();
    }
}

// ── 列表項目 ──────────────────────────────────────────────

public sealed record HostLinkItem(string Name, bool Ok, string Note, string? Tip = null)
{
    public IBrush Ink => Ok ? AtCcdItem.Res("Ok", "#42C57E") : AtCcdItem.Res("Bad", "#E85F4D");
    public string Mark => Ok ? "●" : "✕";
}

public sealed record PreCheckItem(PreCheck C)
{
    public string Mark => !C.Ok ? "✕" : C.Warn ? "!" : "✓";
    public IBrush Ink => !C.Ok ? AtCcdItem.Res("Bad", "#E85F4D") : C.Warn ? AtCcdItem.Res("Warn", "#E5B045") : AtCcdItem.Res("Ok", "#42C57E");
    public string Name => C.Name;
    public string Note => C.Note;
}

/// <summary>⓪ 一台主機的卡片：網口、服務、資源。</summary>
public sealed partial class HostCardItem : ObservableObject
{
    private readonly SetupViewModel _vm;
    public HostCardItem(SetupViewModel vm, string role, string agent, string node, IBrush tint, PlantHost? plan = null)
    {
        _vm = vm; Role = role; Agent = agent; Node = node; Tint = tint; Plan = plan;
        if (plan is not null)
            foreach (var p in plan.Nics) PlanRows.Add(new HostPlanRow(this, p));
    }
    public string Role { get; }
    public string Agent { get; }
    public string Node { get; }
    public IBrush Tint { get; }
    /// <summary>設定檔（plant.json）裡的這台；null = 設定檔沒有它 → 只能手動（進階）。</summary>
    public PlantHost? Plan { get; }
    public bool HasPlan => PlanRows.Count > 0;
    public string PlanName => Plan is null ? "設定檔沒有這台，請用「進階」手動設定" : Plan.Name;
    [ObservableProperty] private bool online;
    [ObservableProperty] private string hostname = "";
    [ObservableProperty] private string stateText = "讀取中…";
    [ObservableProperty] private string stateTip = "";
    [ObservableProperty] private string resourceText = "";
    public ObservableCollection<HostNicItem> Nics { get; } = new();
    public ObservableCollection<HostPlanRow> PlanRows { get; } = new();
    public ObservableCollection<string> Services { get; } = new();
    public ObservableCollection<string> Warnings { get; } = new();
    public IBrush StateBrush => Online ? AtCcdItem.Res("Ok", "#42C57E") : AtCcdItem.Res("Bad", "#E85F4D");
    partial void OnOnlineChanged(bool value) => OnPropertyChanged(nameof(StateBrush));

    public async Task LoadAsync(AgentClient? a)
    {
        if (a is null) { Online = false; StateText = "沒有代理"; StateTip = "appsettings.json 的 Agents 沒有這台"; RefreshPlan(); return; }
        var t0 = DateTime.Now;
        try
        {
            var st = await a.StatusAsync();
            var ms = (DateTime.Now - t0).TotalMilliseconds;
            Online = true;
            Hostname = (string?)st?["hostname"] ?? "";
            StateText = $"線上 ・ {ms:0} ms";
            foreach (var s in st?["services"] as JsonArray ?? new JsonArray())
                Services.Add($"{((string?)s?["active"] == "active" ? "●" : "✕")} {(string?)s?["label"] ?? (string?)s?["unit"]}：{ServiceState((string?)s?["active"])}");
            if (st?["timesync"]?["synced"] is { } sy && !sy.GetValue<bool>()) Warnings.Add("⚠ 時間沒校正");
            if ((double?)st?["disk"]?["used_pct"] is > 90 and var du) Warnings.Add($"⚠ 磁碟 {du:0}% 快滿");
        }
        catch (Exception ex) { Online = false; StateText = "連不上"; StateTip = ex.Message; RefreshPlan(); return; }
        try
        {
            var r = await a.ResourceAsync();
            ResourceText = $"CPU {(double?)r?["cpu_pct"] ?? 0:0}% ・ 記憶體 {(double?)r?["mem_used_pct"] ?? 0:0}%";
        }
        catch { ResourceText = "資源讀不到（代理太舊）"; }
        try
        {
            var n = await a.NetInfoAsync();
            foreach (var i in (n?["interfaces"] as JsonArray ?? new JsonArray()).OfType<JsonObject>())
                Nics.Add(new HostNicItem(this, i));
            foreach (var c in (n?["conflicts"] as JsonArray ?? new JsonArray()).OfType<JsonObject>())
                Warnings.Add($"✕ 兩張網卡同網段：{(string?)c["message"] ?? ""}");
        }
        catch { Warnings.Add("網卡讀不到（代理太舊，請更新）"); }
        RefreshPlan();
    }

    /// <summary>把讀到的網卡填進「現在」欄。</summary>
    private void RefreshPlan()
    {
        foreach (var r in PlanRows) r.Update(Online ? Nics.FirstOrDefault(n => n.Name == r.Iface) : null, Online);
    }

    private static string ServiceState(string? a) => a switch { "active" => "執行中", "failed" => "失敗", "inactive" => "已停止", _ => a ?? "?" };

    [RelayCommand] private void EditNic(HostNicItem? n) { if (n is not null) _vm.BeginNetEdit(n); }
    [RelayCommand] private Task AutoFix(HostPlanRow? r) => r is null ? Task.CompletedTask : _vm.AutoFixNicAsync(r);
}

/// <summary>一張網卡的「應該（plant.json）vs 現在（NETINFO）」＋「自動設定」。</summary>
public sealed partial class HostPlanRow : ObservableObject
{
    public HostPlanRow(HostCardItem card, PlantNic plan)
    {
        Card = card; Plan = plan;
        AutoCommand = new CommunityToolkit.Mvvm.Input.AsyncRelayCommand(() => card.AutoFixCommand.ExecuteAsync(this));
    }
    public HostCardItem Card { get; }
    public PlantNic Plan { get; }
    public CommunityToolkit.Mvvm.Input.IAsyncRelayCommand AutoCommand { get; }
    public string Iface => Plan.Iface;
    public string UseText => Plan.UseText;
    public string Want => string.Join("\n", Plan.Addrs);
    public string WantMtu => Plan.Mtu > 0 ? Plan.Mtu.ToString() : "—";
    [ObservableProperty] private string have = "—";
    [ObservableProperty] [NotifyPropertyChangedFor(nameof(MtuText))] private string haveMtu = "—";
    /// <summary>MTU：一樣 → 9000；不一樣 → 現在→應該（1500→9000）；讀不到 → 應該值。</summary>
    public string MtuText => HaveMtu == "—" || HaveMtu == WantMtu || WantMtu == "—" ? WantMtu : $"{HaveMtu}→{WantMtu}";
    [ObservableProperty] private string state = "…";
    [ObservableProperty] private bool needsFix;
    [ObservableProperty] private bool canAuto;
    [ObservableProperty] private IBrush stateBrush = AtCcdItem.Res("Txt3", "#797E86");
    public string Tip => $"{Card.PlanName} {Plan.Iface}" + (Plan.Note.Length > 0 ? $"\n{Plan.Note}" : "");

    public void Update(HostNicItem? nic, bool online)
    {
        if (!online) { Have = "—"; HaveMtu = "—"; State = "連不上"; NeedsFix = false; CanAuto = false; StateBrush = AtCcdItem.Res("Txt3", "#797E86"); return; }
        if (nic is null)
        {
            Have = "—"; HaveMtu = "—"; State = "✗ 沒有這張網卡"; NeedsFix = true; CanAuto = false;
            StateBrush = AtCcdItem.Res("Bad", "#E85F4D"); return;
        }
        var have = nic.Ip == "—" ? new List<string>() : nic.Ip.Split(',').Select(x => x.Trim()).ToList();
        Have = have.Count == 0 ? "—" : string.Join("\n", have);
        HaveMtu = nic.Mtu > 0 ? nic.Mtu.ToString() : "?";
        bool addrOk = PlantNetModel.AddrsMatch(Plan.Addrs, have);
        bool mtuOk = Plan.Mtu <= 0 || nic.Mtu == Plan.Mtu;
        NeedsFix = !addrOk || !mtuOk;
        CanAuto = NeedsFix;
        bool down = nic.Check.Contains("沒接線");
        State = !addrOk && !mtuOk ? "✗ 位址、MTU 不同" : !addrOk ? "✗ 位址不同" : !mtuOk ? "✗ MTU 不同" : down ? "⚠ 沒接線" : "✓";
        StateBrush = NeedsFix ? AtCcdItem.Res("Bad", "#E85F4D") : down ? AtCcdItem.Res("Warn", "#E5B045") : AtCcdItem.Res("Ok", "#42C57E");
    }
}

/// <summary>一個網口：用途依網段判斷，檢查 MTU / 連線 / 速度。</summary>
public sealed class HostNicItem
{
    public HostNicItem(HostCardItem card, JsonObject o)
    {
        Card = card;
        Name = (string?)o["name"] ?? "";
        var ips = (o["ipv4"] as JsonArray ?? new JsonArray()).Select(x => (string?)x ?? "").Where(x => x.Length > 0).ToList();
        Ip = ips.Count == 0 ? "—" : string.Join(", ", ips);
        Mtu = (int?)o["mtu"] ?? 0;
        int speed = (int?)o["speed_mbps"] ?? -1;
        bool up = ((string?)o["operstate"] ?? "") == "up";
        Use = Purpose(ips);
        SpeedMtu = $"{(speed > 0 ? speed >= 1000 ? $"{speed / 1000}G" : $"{speed}M" : "?")} / {(Mtu > 0 ? Mtu.ToString() : "?")}";
        var issues = new List<string>();
        Unused = ips.Count == 0 && !up;                 // 沒 IP 又沒接線 = 這台沒用到的網口，不算異常
        if (!up && !Unused) issues.Add("沒接線 / 未啟用");
        if ((Use.StartsWith("RDMA") || Use.StartsWith("相機") || Use.StartsWith("ip ↔")) && Mtu > 0 && Mtu < 9000) issues.Add("MTU 應為 9000");
        Check = Unused ? "未使用" : issues.Count == 0 ? "✓" : "⚠ " + string.Join("、", issues);
        Ok = issues.Count == 0 || Unused;
        EditCommand = new CommunityToolkit.Mvvm.Input.RelayCommand(() => card.EditNicCommand.Execute(this));
    }
    /// <summary>「設定」鈕：開這個網口的設定 IP 面板（直接綁項目上的命令；避免 XAML 反射轉型在執行期解析失敗）。</summary>
    public CommunityToolkit.Mvvm.Input.IRelayCommand EditCommand { get; }
    public HostCardItem Card { get; }
    public string Name { get; }
    public string Use { get; }
    public string Ip { get; }
    public int Mtu { get; }
    public string SpeedMtu { get; }
    public string Check { get; }
    public bool Ok { get; }
    public bool Unused { get; }
    public IBrush CheckBrush => Unused ? AtCcdItem.Res("Txt3", "#797E86") : Ok ? AtCcdItem.Res("Ok", "#42C57E") : AtCcdItem.Res("Warn", "#E5B045");

    /// <summary>用途依網段（NetPurpose.Classify；2026-12-06 修：舊版 P("177.") 永遠比對不到 192.168.177.x）。</summary>
    internal static string Purpose(List<string> ips) => NetPurpose.Classify(ips);
}
