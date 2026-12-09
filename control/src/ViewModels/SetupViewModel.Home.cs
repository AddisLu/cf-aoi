using System;
using System.Collections.Generic;
using System.Collections.ObjectModel;
using System.Linq;
using System.Text.Json;
using System.Text.Json.Nodes;
using System.Threading.Tasks;
using Avalonia.Media;
using CommunityToolkit.Mvvm.ComponentModel;
using CommunityToolkit.Mvvm.Input;
using CfAoiControl.Models;
using CfAoiControl.Services;

namespace CfAoiControl.ViewModels;

// ============================================================================
// 裝機設定首頁「機台對照」（2026-12-08，Addis：一個入口、3D 對照接線、接上線就自動、最無腦的復原）
//   左：全機接線圖（WebView2 + docs/setup3d.html；不能用時改顯示正視圖格子）
//   右：「檢查整台機台」→ 差異卡（MachineDiff）。每張卡一個按鈕：自動修好 / 點它裝在哪 / 教我接。
//   原本的 ⓪①② 細節頁收進「進階（維修工程師）」。
// ============================================================================
public sealed partial class SetupViewModel
{
    public bool IsHome => Screen == "home";

    public ObservableCollection<DiffCardItem> Cards { get; } = new();
    public ObservableCollection<string> FixLog { get; } = new();
    [ObservableProperty] [NotifyPropertyChangedFor(nameof(HasChecked), nameof(AllGood))] private string checkSummary = "";
    [ObservableProperty] [NotifyPropertyChangedFor(nameof(HasAuto), nameof(FixAllText))] private int autoCount;
    [ObservableProperty] [NotifyPropertyChangedFor(nameof(IsAsking))] private DiffCard? asking;
    [ObservableProperty] private string askText = "";
    public bool HasChecked => CheckSummary.Length > 0;
    public bool AllGood => HasChecked && Cards.Count == 0;
    public bool HasAuto => AutoCount > 0;
    public string FixAllText => $"全部自動修好（{AutoCount} 件）";
    public bool IsAsking => Asking is not null;

    /// <summary>3D 圖能不能用（View 依此決定顯示 WebView2 還是正視圖格子）。</summary>
    [ObservableProperty] private bool use3D;
    /// <summary>送給 3D 圖的訊息（View 轉給 WebView2Host.Post）。</summary>
    public event Action<string>? Post3D;
    private string _lastState = "";

    private readonly Dictionary<string, bool> _grabUp = new();

    /// <summary>測試用：不連 Grab 8100，直接給每台 Grab 目前的對照（null = 用 LIST_CAMERAS 讀）。</summary>
    public Func<string, Task<IReadOnlyCollection<CamMapEntry>?>>? CamMapOverride { get; set; }

    [RelayCommand]
    private async Task CheckMachineAsync()
    {
        if (Busy) return;
        CancelAsk();
        await ScanAsync();                      // 掃相機（已命名的自動綁定、記下哪台 Grab 有回應）
        Busy = true;
        try
        {
            var maps = new Dictionary<string, IReadOnlyCollection<CamMapEntry>>();
            foreach (var g in Model.Grabs.Where(g => !_grabUp.TryGetValue(g.Agent, out var up) || up))
            {
                var m = await ReadCamMapAsync(g);
                if (m is not null) maps[g.Agent] = m;
            }
            var inp = new DiffInput
            {
                Model = Model,
                Cameras = _allDevices.Select(ToSeen).ToList(),
                GrabUp = new Dictionary<string, bool>(_grabUp),
                CamMaps = maps,
                Labels = AgentLabels(),
            };
            ShowCards(MachineDiff.Compare(inp));
            CheckSummary = $"{DateTime.Now:HH:mm} 檢查完：" + (Cards.Count == 0 ? "全部正常" : $"{Cards.Count} 件要處理");
            _svc.Log.Info($"[裝機設定] 檢查整台機台：{Cards.Count} 件（{string.Join("、", Cards.Select(c => c.Card.Kind).Distinct())}）");
        }
        finally { Busy = false; }
    }

    internal static SeenCamera ToSeen(SetupDevice d) =>
        new(d.Mac, d.Ip, d.UserId, d.Ccd, d.NameKind, d.Kind, d.Grab, d.Reachable, d.Busy, d.Model, d.Serial);

    /// <summary>Grab 目前把哪些相機當成哪個 Camera（LIST_CAMERAS 的綁定結果換回對照條目）；連不上 → null（不出「補對照」卡）。</summary>
    private async Task<IReadOnlyCollection<CamMapEntry>?> ReadCamMapAsync(GrabHost g)
    {
        if (CamMapOverride is not null) return await CamMapOverride(g.Agent);
        if (g.Node.Length == 0 || !_svc.Connection.IsNodeConnected(g.Node)) return null;
        var client = _svc.Connection.AllGrabs().FirstOrDefault(x => x.Name == g.Node).Client;
        if (client is null) return null;
        try
        {
            var cams = await client.ListCamerasAsync();
            if (cams is null) return null;
            return cams.Where(c => c.Bound && c.CamId > 0 && c.BindSource is "name" or "mac")
                       .Select(c => c.BindSource == "name" ? new CamMapEntry("", c.UserId, c.CamId, c.CcdId) : new CamMapEntry(c.Mac, "", c.CamId, c.CcdId))
                       .ToList();
        }
        catch { return null; }
    }

    private void ShowCards(List<DiffCard> cards)
    {
        Cards.Clear();
        foreach (var c in cards) Cards.Add(new DiffCardItem(c));
        AutoCount = cards.Count(c => c.Fix == DiffFix.Auto);
        OnPropertyChanged(nameof(AllGood));
        Send3DState(cards);
    }

    /// <summary>3D 圖每台相機 / 主機的顏色：綠 = 正常、黃 = 可自動修、紅 = 要動手、灰 = 沒看到、藍 = 新相機。</summary>
    private void Send3DState(List<DiffCard> cards)
    {
        var cams = new JsonObject();
        for (int n = 1; n <= Model.Total; n++)
        {
            var mine = cards.Where(c => c.Camera == n || c.Marks.Contains($"cam:{n}")).ToList();
            var seen = _allDevices.Any(d => d.Ccd == n);
            cams[n.ToString()] = mine.Any(c => c.Fix == DiffFix.Guide && c.Kind != "CamMissing") ? "bad"
                               : mine.Any(c => c.Fix == DiffFix.Auto) ? "warn"
                               : seen ? "ok" : _allDevices.Count == 0 && !HasChecked ? "" : "off";
        }
        var hosts = new JsonObject { ["Control"] = "ok" };
        foreach (var g in Model.Grabs) hosts[g.Agent] = _grabUp.TryGetValue(g.Agent, out var up) ? (up ? "ok" : "bad") : "";
        _lastState = new JsonObject { ["type"] = "state", ["cams"] = cams, ["hosts"] = hosts }.ToJsonString();
        Post3D?.Invoke(_lastState);
    }

    /// <summary>3D 圖重新載入（送 ready）→ 補送目前顏色。</summary>
    public void On3DMessage(string json)
    {
        JsonNode? m;
        try { m = JsonNode.Parse(json); } catch { return; }
        var type = (string?)m?["type"];
        if (type == "ready") { if (_lastState.Length > 0) Post3D?.Invoke(_lastState); if (Asking is not null) SendAsk(); return; }
        if (type == "pick" && (string?)m?["kind"] == "cam" && int.TryParse((string?)m?["id"], out var cam) && Asking is not null)
            _ = AssignAskedAsync(cam);
    }

    [RelayCommand]
    private async Task CardActionAsync(DiffCardItem? item)
    {
        if (item is null || Busy) return;
        var c = item.Card;
        switch (c.Fix)
        {
            case DiffFix.Auto:
                FixLog.Clear();
                await FixOneAsync(c);
                await CheckMachineAsync();
                break;
            case DiffFix.Ask:
                Asking = c;
                SendAsk();
                break;
            default:
                Post3D?.Invoke(new JsonObject { ["type"] = "highlight", ["ids"] = new JsonArray(c.Marks.Select(x => (JsonNode)x).ToArray()),
                                                ["text"] = c.Title }.ToJsonString());
                Message = c.Title + "：" + c.Detail;
                break;
        }
    }

    [RelayCommand]
    private async Task FixAllAsync()
    {
        if (Busy) return;
        FixLog.Clear();
        foreach (var c in Cards.Select(x => x.Card).Where(x => x.Fix == DiffFix.Auto).ToList())
            await FixOneAsync(c);
        await CheckMachineAsync();
    }

    /// <summary>可自動修的：改 IP（名字不變）、補 Grab 對照、更新綁定。每件寫一行紀錄。</summary>
    internal async Task<bool> FixOneAsync(DiffCard c)
    {
        var d = _allDevices.FirstOrDefault(x => x.Mac == c.Mac);
        switch (c.Kind)
        {
            case "CamIp" when d is not null:
                FixLog.Add($"Camera {c.Camera}：IP {d.Ip} → {c.TargetIp}");
                return await ProvisionAsync(d, c.Camera, c.TargetIp);
            case "Rebind" when d is not null:
                var s = Model.Slot(c.Camera)!;
                s.Mac = d.Mac; s.Ip = d.Ip; s.Grab = d.Grab; s.Model = d.Model; s.Serial = d.Serial; s.UserId = d.UserId;
                TrySave(); RebuildSlots();
                FixLog.Add($"✓ Camera {c.Camera}：紀錄更新為 {d.Model} {d.Serial}");
                return true;
            case "CamMap":
                return await SendCamMapAsync(c.Grab);
            default:
                FixLog.Add($"✗ {c.Title}：這件要人處理");
                return false;
        }
    }

    /// <summary>把 Camera n 的名字與 IP 寫進相機（沿用 ① 的套用；相機被產線 Grab 開著 → 暫停該台 Grab、設完恢復），成功再送對照。</summary>
    private async Task<bool> ProvisionAsync(SetupDevice d, int cam, string ip)
    {
        ShowUnboundOnly = false;
        SelectedDevice = Devices.FirstOrDefault(x => x.Mac == d.Mac);
        if (SelectedDevice is null) { FixLog.Add("✗ 找不到這台相機（按「檢查整台機台」重新找）"); return false; }
        BindCamera = cam;
        BindIp = ip;
        CheckBind();
        if (CanPauseGrab) await PauseGrabAndApplyAsync();
        else if (BindOk) await ApplyBindAsync();
        else { FixLog.Add("✗ " + BindCheck); return false; }
        foreach (var l in ProvisionLog.Where(l => l.StartsWith("✗") || l.StartsWith("✓"))) FixLog.Add(l);
        var ok = Model.Slot(cam) is { } s && s.Mac == d.Mac && s.Ip == ip;   // 暫停 Grab 的路徑會重新掃描（d 已是舊物件）→ 以槽位為準
        if (ok) await SendCamMapAsync(d.Grab);
        return ok;
    }

    /// <summary>送完整白名單給這台 Grab（M 名稱 → 名稱對照、其他 → MAC）。</summary>
    private async Task<bool> SendCamMapAsync(string agent)
    {
        var gh = Model.Grabs.FirstOrDefault(g => g.Agent == agent);
        if (gh is null || gh.Node.Length == 0) { FixLog.Add($"✗ {agent}：裝機設定沒有它的取像節點"); return false; }
        var entries = SetupPlanner.Active(Model).Where(c => c.Bound && SetupPlanner.GrabOf(Model, c) == agent).Select(c => c.MapEntry).ToList();
        if (CamMapSender is not null) { await CamMapSender(agent, entries); FixLog.Add($"✓ {agent}：對照表更新（{entries.Count} 台）"); return true; }
        var client = _svc.Connection.AllGrabs().FirstOrDefault(x => x.Name == gh.Node).Client;
        if (client is null || !_svc.Connection.IsNodeConnected(gh.Node)) { FixLog.Add($"✗ {agent}：Control 沒連上它的取像程式，對照表沒送"); return false; }
        try
        {
            var r = await client.SetCamMapAsync(entries);
            var ok = r?["status"]?.GetValue<string>() == "OK";
            FixLog.Add(ok ? $"✓ {agent}：對照表更新（{entries.Count} 台）" : $"✗ {agent} 對照表：{r?["error"]?.GetValue<string>() ?? "無回應"}");
            return ok;
        }
        catch (Exception ex) { FixLog.Add($"✗ {agent} 對照表：{ex.Message}"); return false; }
    }
    /// <summary>測試用：攔截送給 Grab 的對照表。</summary>
    public Func<string, List<CamMapEntry>, Task>? CamMapSender { get; set; }

    // ── 新相機：點它裝在哪 ──
    /// <summary>可以選的位置：這排還沒有相機在線的 Camera（Basler → 上排、iPORT → 下排；不知道型號 → 全部）。</summary>
    internal List<int> FreeSlotsFor(DiffCard c)
    {
        var d = _allDevices.FirstOrDefault(x => x.Mac == c.Mac);
        var taken = _allDevices.Where(x => x.Ccd > 0).Select(x => x.Ccd).ToHashSet();
        var range = d?.Kind == "basler" ? Enumerable.Range(1, Model.UpperCount)
                  : d?.Kind == "iport" ? Enumerable.Range(Model.UpperCount + 1, Model.LowerCount)
                  : Enumerable.Range(1, Model.Total);
        return range.Where(n => !taken.Contains(n)).ToList();
    }

    private void SendAsk()
    {
        if (Asking is null) return;
        var free = FreeSlotsFor(Asking);
        var d = _allDevices.FirstOrDefault(x => x.Mac == Asking.Mac);
        AskText = $"這台新相機（{d?.Model} {d?.Serial}）裝在哪？" + (Use3D ? "在左邊的圖點閃綠燈的位置。" : "點下面亮的格子。")
                  + (free.Count == 0 ? "（這排沒有空位：先拔掉換下來的舊相機，再按「檢查整台機台」）" : "");
        RebuildSlots();
        Post3D?.Invoke(new JsonObject { ["type"] = "ask", ["free"] = new JsonArray(free.Select(n => (JsonNode)n).ToArray()), ["text"] = AskText }.ToJsonString());
    }

    [RelayCommand]
    private void CancelAsk()
    {
        if (Asking is null) return;
        Asking = null; AskText = "";
        RebuildSlots();
        Post3D?.Invoke("{\"type\":\"clear\"}");
    }

    /// <summary>人點了位置 → 一次完成：寫名字（上排 M 名稱）+ IP + 對照 + 讀回驗證，再按「檢查整台機台」。</summary>
    internal async Task AssignAskedAsync(int cam)
    {
        var c = Asking;
        if (c is null) return;
        if (!FreeSlotsFor(c).Contains(cam)) { AskText = $"Camera {cam} 已經有相機了，請點空的位置。"; return; }
        Asking = null; AskText = "";
        var d = _allDevices.FirstOrDefault(x => x.Mac == c.Mac);
        FixLog.Clear();
        if (d is null) { FixLog.Add("✗ 找不到這台相機（按「檢查整台機台」重新找）"); return; }
        FixLog.Add($"新相機 {d.Model} {d.Serial} → Camera {cam}（名字 {CameraLayoutModel.NameFor(cam)}、IP {Model.RuleIp(cam)}）");
        var ok = await ProvisionAsync(d, cam, Model.RuleIp(cam));
        Message = ok ? $"✓ Camera {cam}（{CameraLayoutModel.NameFor(cam)}）設定完成" : $"Camera {cam} 沒設成功（看右邊紀錄）";
        await CheckMachineAsync();
    }

    /// <summary>截圖 / 手冊用示範：55 台裡 Camera 22 沒看到、Camera 21 IP 不對、Camera 45 沒看到、一台出廠名新相機。不連任何主機。</summary>
    public void ShowDemo(bool ask)
    {
        _allDevices.Clear();
        foreach (var n in Enumerable.Range(1, Model.Total).Where(n => n != 22 && n != 45))
        {
            var name = CameraLayoutModel.NameFor(n);
            var d = new SetupDevice { Mac = $"00:30:53:00:00:{n:x2}", Ip = n == 21 ? "192.168.5.121" : Model.RuleIp(n), UserId = name, Ccd = n,
                                      NameKind = CameraLayoutModel.Resolve(name).Kind, Kind = n <= Model.UpperCount ? "basler" : "iport",
                                      Grab = n <= Model.UpperCount ? "UpGrab" : "DownGrab", Model = n <= Model.UpperCount ? "raL8192-8gm" : "iPORT NTx", Serial = $"25563{n:000}", Reachable = true };
            _allDevices.Add(d);
            var s = Model.Slot(n);
            if (s is not null) { s.Mac = d.Mac; s.Ip = Model.RuleIp(n); s.Grab = d.Grab; s.UserId = name; s.Model = d.Model; s.Serial = d.Serial; }
        }
        _allDevices.Add(new SetupDevice { Mac = "00:30:53:aa:bb:cc", Ip = "192.168.30.9", UserId = "", Ccd = 0, NameKind = "factory", Kind = "basler",
                                          Grab = "UpGrab", Model = "raL8192-8gm", Serial = "25569999", Reachable = false });
        foreach (var g in Model.Grabs) _grabUp[g.Agent] = true;
        ApplyFilter(); RebuildSlots();
        ShowCards(MachineDiff.Compare(new DiffInput { Model = Model, Cameras = _allDevices.Select(ToSeen).ToList(), GrabUp = new Dictionary<string, bool>(_grabUp), Labels = AgentLabels() }));
        CheckSummary = $"{DateTime.Now:HH:mm} 檢查完：{Cards.Count} 件要處理";
        if (ask) { Asking = Cards.First(c => c.Card.Kind == "NewCamera").Card; SendAsk(); }
        else CancelAsk();
    }

    /// <summary>--flow-demo 示範（不連主機）：0 = 剛接好線檢查出 4 件（Camera 21 IP 不對、Camera 22 換了新相機、Camera 45 線沒接上）；
    /// 1 = 自動修好 IP 後；2 = 新相機點了 Camera 22 後；3 = Camera 45 線接好 → 全部正常。ask = 問新相機裝在哪。</summary>
    public void DemoStage(int stage, bool ask = false)
    {
        CancelAsk();
        _allDevices.Clear();
        foreach (var n in Enumerable.Range(1, Model.Total))
        {
            if (n == 22 && stage < 2) continue;
            if (n == 45 && stage < 3) continue;
            var name = CameraLayoutModel.NameFor(n);
            bool fresh = n == 22;
            var d = new SetupDevice { Mac = fresh ? "00:30:53:aa:bb:cc" : $"00:30:53:00:00:{n:x2}", Ip = n == 21 && stage < 1 ? "192.168.5.121" : Model.RuleIp(n),
                                      UserId = name, Ccd = n, NameKind = CameraLayoutModel.Resolve(name).Kind, Kind = n <= Model.UpperCount ? "basler" : "iport",
                                      Grab = n <= Model.UpperCount ? "UpGrab" : "DownGrab", Model = n <= Model.UpperCount ? "raL8192-8gm" : "iPORT NTx",
                                      Serial = fresh ? "25569999" : $"25563{n:000}", Reachable = true };
            _allDevices.Add(d);
            var s = Model.Slot(n);
            if (s is not null) { s.Mac = d.Mac; s.Ip = Model.RuleIp(n); s.Grab = d.Grab; s.UserId = name; s.Model = d.Model; s.Serial = d.Serial; }
        }
        if (stage < 2)
            _allDevices.Add(new SetupDevice { Mac = "00:30:53:aa:bb:cc", Ip = "192.168.30.9", UserId = "", Ccd = 0, NameKind = "factory", Kind = "basler",
                                              Grab = "UpGrab", Model = "raL8192-8gm", Serial = "25569999", Reachable = false });
        foreach (var g in Model.Grabs) _grabUp[g.Agent] = true;
        ApplyFilter(); RebuildSlots();
        ShowCards(MachineDiff.Compare(new DiffInput { Model = Model, Cameras = _allDevices.Select(ToSeen).ToList(), GrabUp = new Dictionary<string, bool>(_grabUp), Labels = AgentLabels() }));
        CheckSummary = $"{DateTime.Now:HH:mm} 檢查完：" + (Cards.Count == 0 ? "全部正常" : $"{Cards.Count} 件要處理");
        if (ask && Cards.FirstOrDefault(c => c.Card.Kind == "NewCamera") is { } nc) { Asking = nc.Card; SendAsk(); }
    }

    private Dictionary<string, string> AgentLabels() =>
        _svc.Config.Agents.Where(a => a.Name.Length > 0).GroupBy(a => a.Name).ToDictionary(g => g.Key, g => g.First().Label);

    /// <summary>正視圖格子（3D 不能用時）：問位置中 → 點格子 = 選這個位置。</summary>
    private bool PickSlotForAsk(SetupSlotItem s)
    {
        if (Asking is null) return false;
        _ = AssignAskedAsync(s.Camera);
        return true;
    }
}

/// <summary>右側一張卡（DiffCard + 顏色）。</summary>
public sealed class DiffCardItem
{
    public DiffCard Card { get; }
    public DiffCardItem(DiffCard c) => Card = c;
    public string Title => Card.Title;
    public string Detail => Card.Detail;
    public string Button => Card.Button;
    public IBrush Edge => Card.Fix switch
    {
        DiffFix.Auto => AtCcdItem.Res("Warn", "#E5B045"),
        DiffFix.Ask => AtCcdItem.Res("Accent", "#1CB4C6"),
        _ => Card.Kind == "CamMissing" ? AtCcdItem.Res("Txt3", "#797E86") : AtCcdItem.Res("Bad", "#E85F4D"),
    };
    public string Icon => Card.Fix switch { DiffFix.Auto => "🔧", DiffFix.Ask => "❓", _ => Card.Kind == "CamMissing" ? "…" : "✋" };
}
