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
    public string NetLockText => _svc.InProduction ? "生產中（60 秒內有取像）：網路設定已鎖住" : "";

    private IEnumerable<(string Role, string Agent, string Node, IBrush Tint)> HostRoles()
    {
        foreach (var g in Model.Grabs)
            yield return (g.Row == "down" ? "下排 Grab" : "上排 Grab", g.Agent, g.Node, Brush.Parse(g.Row == "down" ? "#E39B4A" : "#4FA8E8"));
        for (int i = 0; i < Model.Sparks.Count; i++)
        {
            var s = Model.Sparks[i];
            yield return ($"{(i == 0 ? "上排" : i == 1 ? "下排" : $"第 {i + 1} 台")} IP（{s.Id}）", s.Agent, s.Node,
                          Brush.Parse(i == 0 ? "#4FA8E8" : "#E39B4A"));
        }
    }

    [RelayCommand]
    private async Task RefreshHostsAsync()
    {
        if (HostsBusy) return;
        HostsBusy = true;
        HostsMessage = "讀取各主機網口與狀態…";
        try
        {
            var cards = HostRoles().Select(r => new HostCardItem(this, r.Role, r.Agent, r.Node, r.Tint)).ToList();
            await Task.WhenAll(cards.Select(c => c.LoadAsync(AgentByName(c.Agent))));
            HostCards.Clear();
            foreach (var c in cards) HostCards.Add(c);
            await TestLinksAsync();
            HostsMessage = $"更新於 {DateTime.Now:HH:mm:ss}" + (HostCards.Any(c => !c.Online) ? " ・ 有主機連不上（看紅色卡片）" : "");
        }
        finally { HostsBusy = false; OnPropertyChanged(nameof(NetLocked)); OnPropertyChanged(nameof(NetLockText)); }
    }

    /// <summary>連線拓樸：Control → 每個節點（心跳）、每台 Grab → 它的 Spark RDMA 位址（Grab 代理 NETTEST）。</summary>
    [RelayCommand]
    private async Task TestLinksAsync()
    {
        HostLinks.Clear();
        foreach (var (role, agent, node, _) in HostRoles())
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
                var name = $"{(g.Row == "down" ? "下排" : "上排")} Grab → {s.Id}（RDMA {host}）";
                if (a is null || host.Length == 0) { HostLinks.Add(new HostLinkItem(name, false, "沒有代理或沒設送圖位址")); continue; }
                try
                {
                    var r = await a.NetTestAsync(new[] { (host, 0) });
                    var res = (r?["results"] as JsonArray)?.FirstOrDefault();
                    bool ok = (bool?)res?["ok"] ?? false;
                    HostLinks.Add(new HostLinkItem(name, ok, ok ? $"{(double?)res?["avg_ms"] ?? 0:0.00} ms" : "不通"));
                }
                catch (Exception ex) { HostLinks.Add(new HostLinkItem(name, false, $"測不了（{ex.Message}）")); }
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

    public void BeginNetEdit(HostNicItem nic)
    {
        NetEdit = nic;
        NetEditIp = nic.Ip.Split(',').FirstOrDefault()?.Trim() ?? "";
        NetEditMtu = nic.Mtu > 0 ? nic.Mtu.ToString() : "";
        NetEditCheck = ""; NetEditCanApply = false; NetEditToken = ""; _netEditAllowCut = false;
    }

    /// <summary>這次編輯有沒有改位址（ipv4 是整組取代：跟目前第一個位址比）。</summary>
    private bool NetEditIpChanged => NetEdit is not null &&
        !string.Equals(NetEditIp.Trim(), NetEdit.Ip.Split(',').FirstOrDefault()?.Trim() ?? "", StringComparison.Ordinal);

    private JsonObject NetSetParams(bool apply)
    {
        var p = new JsonObject { ["iface"] = NetEdit!.Name, ["ipv4"] = NetEditIp.Trim(), ["apply"] = apply };
        if (int.TryParse(NetEditMtu, out var mtu)) p["mtu"] = mtu;
        return p;
    }

    [RelayCommand]
    private async Task ValidateNetEditAsync()
    {
        if (NetEdit is null) return;
        NetEditCanApply = false;
        if (_svc.InProduction) { NetEditCheck = "✗ 生產中（60 秒內有取像），網路設定鎖住。先讓上位機暫停送片。"; return; }
        var a = AgentByName(NetEdit.Card.Agent);
        if (a is null) { NetEditCheck = "✗ 找不到這台主機的節點代理"; return; }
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
            if (cut) lines.Add("⚠ 這是 Control 連這台的網口：改錯會失聯（120 秒後自動還原）");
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
            NetEditCheck = $"已試套用：{(int?)r?["rollback_in_s"] ?? 120} 秒內按「確認保留」，否則自動還原。先按「連線測試」看看。";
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
            NetEditCheck = k ? "✓ 已確認保留" : "已還原舊設定";
            _svc.Log.Info($"[主機網路] {NetEdit.Card.Role} {NetEdit.Name} {(k ? "確認保留" : "還原")}");
            NetEditToken = "";
            await RefreshHostsAsync();
        }
        catch (Exception ex) { NetEditCheck = $"✗ {ex.Message}（若連不上，120 秒後會自動還原）"; }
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
            DegradeTitle = p.Kind switch { "cams" => "停用找不到的相機", "spark" => "改由一台 Spark 計算", _ => "改用一台 Grab" };
            foreach (var c in p.Checks) DegradeChecks.Add(new PreCheckItem(c));
            DegradeCanRun = p.CanExecute && (p.Kind != "cams" || p.Cams.Count > 0);
            DegradeMessage = p.Summary + (DegradeCanRun ? "" : (p.Kind == "cams" && p.Cams.Count == 0 ? "" : "。檢查沒全部通過，不能切換"));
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

public sealed record HostLinkItem(string Name, bool Ok, string Note)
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
    public HostCardItem(SetupViewModel vm, string role, string agent, string node, IBrush tint)
    { _vm = vm; Role = role; Agent = agent; Node = node; Tint = tint; }
    public string Role { get; }
    public string Agent { get; }
    public string Node { get; }
    public IBrush Tint { get; }
    [ObservableProperty] private bool online;
    [ObservableProperty] private string hostname = "";
    [ObservableProperty] private string stateText = "讀取中…";
    [ObservableProperty] private string resourceText = "";
    public ObservableCollection<HostNicItem> Nics { get; } = new();
    public ObservableCollection<string> Services { get; } = new();
    public ObservableCollection<string> Warnings { get; } = new();
    public IBrush StateBrush => Online ? AtCcdItem.Res("Ok", "#42C57E") : AtCcdItem.Res("Bad", "#E85F4D");
    partial void OnOnlineChanged(bool value) => OnPropertyChanged(nameof(StateBrush));

    public async Task LoadAsync(AgentClient? a)
    {
        if (a is null) { Online = false; StateText = "沒有設定節點代理（appsettings Agents）"; return; }
        var t0 = DateTime.Now;
        try
        {
            var st = await a.StatusAsync();
            var ms = (DateTime.Now - t0).TotalMilliseconds;
            Online = true;
            Hostname = (string?)st?["hostname"] ?? "";
            StateText = $"線上 ・ {ms:0} ms ・ {DateTime.Now:HH:mm:ss}";
            foreach (var s in st?["services"] as JsonArray ?? new JsonArray())
                Services.Add($"{((string?)s?["active"] == "active" ? "●" : "✕")} {(string?)s?["label"] ?? (string?)s?["unit"]}：{ServiceState((string?)s?["active"])}");
            if (st?["timesync"]?["synced"] is { } sy && !sy.GetValue<bool>()) Warnings.Add("⚠ 未校時（多台時間不同步會讓紀錄對不起來）");
            if ((double?)st?["disk"]?["used_pct"] is > 90 and var du) Warnings.Add($"⚠ 磁碟 {du:0}% 快滿");
        }
        catch (Exception ex) { Online = false; StateText = $"連不上（{ex.Message}）"; return; }
        try
        {
            var r = await a.ResourceAsync();
            ResourceText = $"CPU {(double?)r?["cpu_pct"] ?? 0:0}% ・ 記憶體 {(double?)r?["mem_used_pct"] ?? 0:0}%";
        }
        catch { ResourceText = "資源：讀不到（代理版本較舊？）"; }
        try
        {
            var n = await a.NetInfoAsync();
            foreach (var i in (n?["interfaces"] as JsonArray ?? new JsonArray()).OfType<JsonObject>())
                Nics.Add(new HostNicItem(this, i));
            foreach (var c in (n?["conflicts"] as JsonArray ?? new JsonArray()).OfType<JsonObject>())
                Warnings.Add($"✕ {(string?)c["message"] ?? "同網段衝突"}（同一台主機兩個網口不能同網段）");
        }
        catch { Warnings.Add("網口：讀不到（代理版本較舊？需更新節點代理）"); }
    }

    private static string ServiceState(string? a) => a switch { "active" => "執行中", "failed" => "失敗", "inactive" => "已停止", _ => a ?? "?" };

    [RelayCommand] private void EditNic(HostNicItem? n) { if (n is not null) _vm.BeginNetEdit(n); }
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
        if ((Use.StartsWith("RDMA") || Use.StartsWith("相機") || Use.StartsWith("Spark")) && Mtu > 0 && Mtu < 9000) issues.Add("MTU 應為 9000");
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
