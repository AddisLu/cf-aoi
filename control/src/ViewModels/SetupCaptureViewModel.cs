using System;
using System.Collections.Generic;
using System.Collections.ObjectModel;
using System.IO;
using System.IO.Compression;
using System.Linq;
using System.Runtime.InteropServices;
using System.Text.Json.Nodes;
using System.Threading.Tasks;
using Avalonia.Media.Imaging;
using Avalonia.Threading;
using CommunityToolkit.Mvvm.ComponentModel;
using CommunityToolkit.Mvvm.Input;
using CfAoiControl.Controllers;
using CfAoiControl.Models;
using CfAoiControl.Services;

namespace CfAoiControl.ViewModels;

/// <summary>
/// 裝機設定「取像與看圖」（2026-12-29，依 12/28 FAB 調機實況）：
///   ① 存圖＋存幾趟（ip 存滿自動停、硬碟留 15%）　② 選相機（不看的 = Grab 不取像、ip 不檢不存）＋每片張數
///   → 一顆「套用」= 停止 → 存設定 → 解除唯讀 → LOAD_RECIPE → 預熱　③ 縮圖 → 點開整張原圖　④ Log
/// 12/28 卡住的四件事都收在「套用」裡：存原圖要 LOAD_RECIPE 才生效、沒預熱會掉開頭、
/// 收不到圖的相機會讓整片失敗、存圖要手動停。
/// </summary>
public sealed partial class SetupCaptureViewModel : ObservableObject
{
    public const double KeepFreePct = 15;              // 與 ip source_save_guard.h 的 kMinFreePct 相同
    public const double PassSeconds = 53.5;            // 12/28 實測：上位每 53–54 秒送一次 CF_GRAB_START

    private readonly AppServices _svc;
    private readonly MachineSetupModel _model;
    private readonly MachineSetupModel _hosts;         // 主機（Grab / ip / 代理）以這份為準
    /// <summary>上排裡接在下 Grab 的相機：C1、M5_3–M5_1、M6 全部（2026-12-28 FAB 實際接線）。沒存過圖、裝機檔也沒綁時用。</summary>
    private static readonly HashSet<int> WiredDown = new(new[] { 19 }.Concat(Enumerable.Range(29, 9)));
    private readonly DispatcherTimer? _timer;
    public string? ConfigBasePath { get; set; }

    public ObservableCollection<CapModule> Modules { get; } = new();
    public ObservableCollection<CapIp> Ips { get; } = new();
    public ObservableCollection<CapPass> Passes { get; } = new();
    public ObservableCollection<CapSlice> Slices { get; } = new();
    public ObservableCollection<CapThumb> Thumbs { get; } = new();
    public ObservableCollection<CapLog> Logs { get; } = new();
    private IEnumerable<CapCam> Cams => Modules.SelectMany(m => m.Cams);
    private IEnumerable<CapCam> Picked => Cams.Where(c => c.On && c.Mine);
    private readonly HashSet<int> _offAtOpen;          // 開頁時就停用的（多半是還沒裝的 M4 / M7）

    public SetupCaptureViewModel(AppServices svc, MachineSetupModel model)
    {
        _svc = svc;
        _model = model;
        var off = svc.Config.Grab.BypassCcds.ToHashSet();
        _offAtOpen = off;
        _side = svc.Config.Grab.Side;
        var layout = CameraLayoutModel.Default;
        void AddModule(string name, IEnumerable<(int Cam, string Text)> cams)
            => Modules.Add(new CapModule(name, cams.Select(c => new CapCam(c.Cam, c.Text, !off.Contains(c.Cam))).ToList()));
        foreach (var g in layout.Where(c => c.Pos <= model.UpperCount).GroupBy(c => c.Module))
            AddModule(g.Key, g.Select(c => (c.Pos, c.Short.TrimStart('_'))));
        var low = Enumerable.Range(model.UpperCount + 1, Math.Max(0, model.Total - model.UpperCount)).ToList();
        if (low.Count > 0) AddModule("M7", low.Select(c => (c, $"{c}")));

        // 裝機檔的主機對不到連線設定（舊檔 / 只設了一台）→ 用連線設定推出來的，不然會少一台 ip
        bool HasAgent(string n) => svc.Config.Agents.Any(a => a.Name == n);
        if (model.Sparks.Count < 1 + svc.Config.ExtraIpNodes.Count || model.Grabs.Count < 1 + svc.Config.ExtraGrabNodes.Count
            || !model.Sparks.All(x => HasAgent(x.Agent)) || !model.Grabs.All(x => HasAgent(x.Agent)))
            model = MachineSetupModel.Default(svc.Config);
        _hosts = model;
        for (int i = 0; i < model.Sparks.Count; i++)
        {
            var s = model.Sparks[i];
            var a = svc.Config.Agents.FirstOrDefault(x => x.Name == s.Agent);
            Ips.Add(new CapIp(i == 0 ? "上 ip" : i == 1 ? "下 ip" : s.Id, s.Node, a is null ? null : new AgentClient(a.Host, a.Port)));
        }
        Logs.Add(new CapLog("Control", null, ""));
        foreach (var g in model.Grabs)
            if (svc.Config.Agents.FirstOrDefault(x => x.Name == g.Agent) is { } ga)
                Logs.Add(new CapLog(g.Row == "down" ? "下 Grab" : "上 Grab", new AgentClient(ga.Host, ga.Port), "cfaoi-grab"));
        foreach (var ip in Ips) if (ip.Agent is not null) Logs.Add(new CapLog(ip.Label, ip.Agent, "cfaoi-ip-production"));

        _frames = svc.Config.Grab.FramesPerPanel > 0 ? svc.Config.Grab.FramesPerPanel : model.Machine.FramesPerPanel;
        _saveOn = svc.Config.ShareSetting.SaveSourceImage;
        _savePasses = Math.Clamp(svc.Config.ShareSetting.SaveSourcePasses, 1, 50);
        Recount();
        if (Avalonia.Application.Current is not null)
        {
            _timer = new DispatcherTimer { Interval = TimeSpan.FromSeconds(5) };
            _timer.Tick += async (_, _) => { if (!Busy) await RefreshStatusAsync(); };
        }
    }

    /// <summary>開著這頁才輪詢（切走就停）。</summary>
    private bool _active;
    public bool Active
    {
        get => _active;
        set
        {
            if (_active == value) return;
            _active = value;
            if (value) { _timer?.Start(); _ = RefreshAsync(); } else _timer?.Stop();
        }
    }

    // ── 引導（Step 1 → 5：只亮這一步，其他變灰；2026-12-29）───────────
    [ObservableProperty] private bool guide;
    [ObservableProperty] private int guideStep = 1;
    private static readonly (string Title, string Do)[] Steps =
    {
        ("選這台操作哪一組", "一個人操作選「上＋下」；兩個人各開一台 Control，就一台選上、一台選下。"),
        ("要不要存圖", "要留圖就打開，設定存幾趟就停。紅線是硬碟上限，到了會自動停。"),
        ("看哪幾支相機", "藍色＝要看，點一下切換。還沒裝的不要選。確認每片張數。"),
        ("套用並預熱", "按下面藍色大按鈕，等到出現綠色「準備好了」（約 20 秒）。"),
        ("看圖", "上位取像完按 ⟳，選時間、選第幾張，點縮圖看整張原圖。"),
    };
    public bool G1 => Lit(1); public bool G2 => Lit(2); public bool G3 => Lit(3); public bool G4 => Lit(4); public bool G5 => Lit(5);
    private bool Lit(int n) => !Guide || GuideStep == n;
    public string GuideTitle => $"Step {GuideStep}／{Steps.Length}　{Steps[GuideStep - 1].Title}";
    public string GuideDo => Steps[GuideStep - 1].Do;
    public string GuideNextText => GuideStep == Steps.Length ? "✓ 完成" : "下一步 →";
    /// <summary>這一步還差什麼（空 = 可以往下）。</summary>
    public string GuideNeed => GuideStep switch
    {
        3 when !Picked.Any() => "至少選一支相機",
        4 when !ApplyOk || Dirty => "先按「套用並預熱」，等綠色字",
        _ => "",
    };
    public bool GuideCanNext => Guide && !Busy && GuideNeed == "";
    public bool GuideCanBack => Guide && !Busy && GuideStep > 1;
    partial void OnGuideChanged(bool value) { GuideStep = 1; if (value && !Dirty) Say(""); GuideNotify(); }
    partial void OnGuideStepChanged(int value) => GuideNotify();
    partial void OnBusyChanged(bool value) => GuideNotify();
    partial void OnApplyOkChanged(bool value) => GuideNotify();
    partial void OnDirtyChanged(bool value) => GuideNotify();
    private void GuideNotify()
    {
        foreach (var n in new[] { nameof(G1), nameof(G2), nameof(G3), nameof(G4), nameof(G5), nameof(GuideTitle), nameof(GuideDo),
                                  nameof(GuideNextText), nameof(GuideNeed), nameof(GuideCanNext), nameof(GuideCanBack) }) OnPropertyChanged(n);
    }
    [RelayCommand] private void GuideNext()
    {
        if (!GuideCanNext) return;
        if (GuideStep == Steps.Length) { Guide = false; return; }
        if (GuideStep == 3) Say("");                   // 第 4 步一定要真的按一次套用，不吃之前留下的綠字
        GuideStep++;
        if (GuideStep == 5) _ = RefreshAsync();
    }
    [RelayCommand] private void GuideBack() { if (GuideCanBack) GuideStep--; }

    // ── 這台 Control 用哪一組（兩個人各開一台 Control 時）───────────────
    [ObservableProperty] private string _side;
    public bool SideAll => Side == ""; public bool SideUp => Side == "up"; public bool SideDown => Side == "down";
    private bool UseIp(int i) => Side switch { "up" => i == 0, "down" => i != 0, _ => true };
    /// <summary>馬上生效：放掉另一組的連線，讓另一台 Control 接手。不停止那一組正在取的像。</summary>
    [RelayCommand] private void SetSide(string? s)
    {
        s = s is "up" or "down" ? s : "";
        if (Busy || s == Side) return;
        Side = s;
        SaveSide();
        Say(s == "" ? "上下兩組都由這台操作" : $"這台只用{(s == "up" ? "上" : "下")} Grab・ip，另一組已放開", ok: true);
        _svc.Log.Info($"取像與看圖：{ApplyText}");
        _ = RefreshAsync();
    }
    private void SaveSide() => _svc.SetSide(Side, Cams.Where(c => !UseIp(HostOf(c.Cam))).Select(c => c.Cam).ToList(), ConfigBasePath);
    partial void OnSideChanged(string value)
    {
        OnPropertyChanged(nameof(SideAll)); OnPropertyChanged(nameof(SideUp)); OnPropertyChanged(nameof(SideDown));
        Recount();
    }

    // ── ② 相機與張數 ───────────────────────────────────────
    [ObservableProperty] private int _frames;
    [ObservableProperty] private string camText = "";
    /// <summary>畫面上的選擇還沒套用到機台。</summary>
    [ObservableProperty] private bool dirty;
    partial void OnFramesChanged(int value) => Recount();

    [RelayCommand] private void ToggleCam(CapCam? c) { if (c is null) return; c.On = !c.On; Recount(); }
    /// <summary>整組：全開著 → 全關；否則全開。</summary>
    [RelayCommand] private void ToggleModule(CapModule? m)
    {
        if (m is null) return;
        var mine = m.Cams.Where(c => c.Mine).ToList();
        var on = !mine.All(c => c.On);
        foreach (var c in mine) c.On = on;
        Recount();
    }
    [RelayCommand] private void Pick(string? what)
    {
        if (what is "up" or "down")
        {
            // 只留那一組；原本就停用的（還沒裝的 M4 / M7）不跟著打開，否則預熱會失敗。整組都停用才全開
            var g = Cams.Where(c => c.Mine && HostOf(c.Cam) == (what == "up" ? 0 : 1)).ToList();
            var use = g.Where(c => !_offAtOpen.Contains(c.Cam)).ToList();
            if (use.Count == 0) use = g;
            foreach (var c in Cams.Where(c => c.Mine)) c.On = use.Contains(c);
        }
        else foreach (var c in Cams.Where(c => c.Mine)) c.On = what == "all" || (what != "none" && c.On);
        Recount();
    }

    /// <summary>這支相機走哪一組 Grab・ip（0 = 上、1 = 下）：以 ip 最近實際存到的圖為準，其次裝機設定，最後看上下排。</summary>
    internal int HostOf(int cam)
    {
        for (int i = 0; i < Ips.Count; i++) if (Ips[i].LastCcds.Contains(cam)) return i;
        var g = _model.Slot(cam)?.Grab;
        if (!string.IsNullOrEmpty(g) && _hosts.Grabs.FirstOrDefault(x => x.Agent == g) is { } gh) return gh.Row == "down" ? 1 : 0;
        return cam > _model.UpperCount || WiredDown.Contains(cam) ? 1 : 0;
    }

    private HashSet<int> OffCams() => Cams.Where(c => !c.On).Select(c => c.Cam).ToHashSet();

    private void Recount()
    {
        foreach (var c in Cams) c.Mine = UseIp(HostOf(c.Cam));
        foreach (var m in Modules) m.Refresh();
        var on = Picked.ToList();
        for (int i = 0; i < Ips.Count; i++)
        {
            Ips[i].Other = !UseIp(i);
            Ips[i].Plan(on.Count(c => HostOf(c.Cam) == i), Frames, SaveOn, SavePasses);
        }
        CamText = $"看 {on.Count} 支　不看 {Cams.Count(c => c.Mine) - on.Count} 支";
        var g = _svc.Config.Grab; var s = _svc.Config.ShareSetting;
        Dirty = !OffCams().SetEquals(g.BypassCcds) || Frames != g.FramesPerPanel || SaveOn != s.SaveSourceImage
                || (SaveOn && SavePasses != s.SaveSourcePasses);
        var gb = Ips.Sum(i => i.PassGb);
        GuideNotify();
        SaveText = !SaveOn ? "存圖關" : $"{SavePasses} 趟 ≈ {gb * SavePasses:0} GB・約 {SavePasses * PassSeconds / 60:0.#} 分鐘";
    }

    // ── ① 存圖 ───────────────────────────────────────────
    [ObservableProperty] private bool _saveOn;
    [ObservableProperty] private int _savePasses;
    [ObservableProperty] private string saveText = "";
    partial void OnSaveOnChanged(bool value) => Recount();
    partial void OnSavePassesChanged(int value) => Recount();

    // ── 套用 ─────────────────────────────────────────────
    [ObservableProperty][NotifyPropertyChangedFor(nameof(CanApply))] private bool busy;
    [ObservableProperty][NotifyPropertyChangedFor(nameof(CanApply))] private bool askStop;
    [ObservableProperty] private string applyText = "";
    [ObservableProperty] private bool applyOk;
    [ObservableProperty] private bool applyBad;
    public bool CanApply => !Busy && !AskStop;

    [RelayCommand] private Task Apply() => ApplyAsync(false);
    [RelayCommand] private Task ApplyNow() => ApplyAsync(true);
    [RelayCommand] private void CancelApply() => AskStop = false;

    private void Say(string t, bool ok = false, bool bad = false) { ApplyText = t; ApplyOk = ok; ApplyBad = bad; }

    /// <summary>套用。上位正在輪詢取像時（60 秒內有 CF_GRAB_START）先問過人員：會中斷正在取的那一趟。</summary>
    public async Task ApplyAsync(bool stopConfirmed)
    {
        if (Busy) return;
        AskStop = false;
        if (!Picked.Any()) { Say("至少要看一支相機", bad: true); return; }
        if (Frames is < 1 or > 500) { Say("每片張數要 1–500", bad: true); return; }
        if (_svc.InProduction && !stopConfirmed) { AskStop = true; return; }
        Busy = true;
        try
        {
            await RefreshStatusAsync();
            if (SaveOn && Ips.FirstOrDefault(i => i.CamCount > 0 && i.HasSpace && i.PassesLeft < 1) is { } full)
            { Say($"{full.Label} 硬碟不夠存一趟，先清舊圖或關掉存圖", bad: true); return; }

            // 1. 先停：12/28 有相機收不到圖時，Grab 會一直停在「取像中」，之後每次都失敗；停止才會清掉
            if (Side != "") SaveSide();                // 剛問到兩台 ip 實際收哪些相機 → 更新「另一組的相機」
            Say("停止取像…");
            var stop = await Task.WhenAll(_svc.Connection.AllGrabs().Select(async g =>
            {
                try { return (string?)(await g.Client.GrabStopAsync())?["status"] == "OK" ? "" : UpstreamWiring.GrabLabel(_svc, g.Name) + " 停不下來"; }
                catch (Exception ex) { return $"{UpstreamWiring.GrabLabel(_svc, g.Name)} 連不上（{ex.Message}）"; }
            }));
            if (stop.FirstOrDefault(s => s != "") is { } se) { Say(se, bad: true); return; }

            // 2. 存設定（重開 Control 也還在）
            var share = _svc.Config.ShareSetting;
            share.SaveSourceImage = SaveOn; share.SaveSourcePasses = SavePasses;
            if (SaveOn) share.NewSaveToken();
            _svc.Config.Grab.BypassCcds = OffCams().OrderBy(c => c).ToList();
            _svc.Config.Grab.FramesPerPanel = Frames;
            ConfigLoader.SaveGrab(_svc.Config.Grab.BypassCcds, Frames, ConfigBasePath);
            ConfigLoader.SaveShareSetting(share, ConfigBasePath);
            Recount();

            // 3. 原圖資料夾若被設成唯讀（12/28 手動停存圖的做法）→ 解除，不然會存不進去
            if (SaveOn)
                foreach (var ip in Ips.Where(i => i.Locked && !i.Other && i.Agent is not null))
                    ip.Apply(await ip.Agent!.ImagesAsync("unlock"));

            // 4. LOAD_RECIPE（存圖與停用清單要送到 ip 才生效）
            Say("載入配方…");
            var store = _svc.RecipeStore;
            var recipe = store.SelectedRecipe;
            if (string.IsNullOrWhiteSpace(recipe)) { Say("還沒選配方，先到主畫面選", bad: true); return; }
            var panel = "TUNE" + DateTime.Now.ToString("MMddHHmmss");
            var (ok, err) = await UpstreamWiring.LoadRecipeAllAsync(_svc, recipe, panel, _svc.Recipes.ToXmlString(store.Recipe),
                                                                   store.RecipeSaving.BuildRecipeSavingJson());
            if (!ok) { Say($"載入配方失敗：{err}", bad: true); return; }
            _svc.LastLoad = (recipe, panel);
            foreach (var g in _svc.Connection.AllGrabs()) await g.Client.LoadRecipeAsync(recipe, panel);

            // 5. 預熱（沒預熱 → 第一趟的開頭會掉）
            Say("預熱中…（約 20 秒）");
            var (armOk, msg) = await UpstreamWiring.PreheatAsync(_svc);
            _svc.Log.Info($"取像與看圖：套用（{(Side == "" ? "" : Side == "up" ? "只用上組、" : "只用下組、")}看 {Picked.Count()} 支、每片 {Frames} 張、存圖 {(SaveOn ? $"{SavePasses} 趟" : "關")}）→ {msg}");
            Say(armOk ? $"✓ 準備好了，等上位取像（{msg}）" : $"預熱失敗：{msg}", ok: armOk, bad: !armOk);
        }
        catch (Exception ex) { Say(ex.Message, bad: true); _svc.Log.Error($"取像與看圖：套用失敗 {ex}"); }
        finally { Busy = false; }
        await RefreshStatusAsync();
    }

    // ── 狀態 ─────────────────────────────────────────────
    private bool _polling;
    public async Task RefreshStatusAsync()
    {
        if (_polling) return;
        _polling = true;
        try
        {
            await Task.WhenAll(Ips.Select(async ip =>
            {
                try { if (ip.Agent is not null) ip.Apply(await ip.Agent.ImagesAsync("space")); }
                catch (AgentException ex) { ip.SpaceFail(ex.Message.Contains("不支援") ? "ip 代理是舊版，看不到容量和圖片" : "連不上"); }
                catch { ip.SpaceFail("連不上"); }
                try
                {
                    var c = _svc.Connection.AllIps().FirstOrDefault(x => x.Name == ip.Node).Client;
                    var h = c is null ? null : await c.CheckHealthAsync();
                    ip.ApplySave(h?["source_save"] ?? h?["data"]?["source_save"], h is not null);
                }
                catch { ip.ApplySave(null, false); }
            }));
            Recount();
        }
        finally { _polling = false; }
    }

    [RelayCommand] public async Task RefreshAsync()
    {
        await RefreshStatusAsync();
        await LoadPassesAsync();
    }

    // ── ③ 縮圖 ────────────────────────────────────────────
    [ObservableProperty] private CapPass? pass;
    [ObservableProperty] private string viewText = "";
    [ObservableProperty] private bool viewBusy;
    [ObservableProperty] private bool onlyPicked;
    private int _slice;
    private int _viewGen;
    partial void OnPassChanged(CapPass? value) { BuildSlices(); _ = LoadThumbsAsync(); }
    partial void OnOnlyPickedChanged(bool value) => _ = LoadThumbsAsync();

    /// <summary>兩台 ip 的趟次依時間合併（同一趟兩邊開始時間差幾秒內；趟與趟差 50 多秒）。</summary>
    internal static List<CapPass> Merge(IEnumerable<(int Ip, JsonNode Pass)> all)
    {
        var res = new List<CapPass>();
        foreach (var x in all.Select(a => (a.Ip, a.Pass, T: long.Parse(((string)a.Pass["id"]!).Split('-')[1]) / 1_000_000_000.0)).OrderBy(a => a.T))
        {
            var p = res.LastOrDefault(r => Math.Abs(r.T - x.T) < 25 && !r.Ids.ContainsKey(x.Ip));
            if (p is null) res.Add(p = new CapPass { T = x.T, Time = (string)x.Pass["time"]!, Total = (int)x.Pass["total"]! });
            p.Ids[x.Ip] = (string)x.Pass["id"]!;
            p.Files += (int)x.Pass["files"]!; p.Expected += (int)x.Pass["expected"]!;
            p.Cams += ((JsonArray)x.Pass["ccds"]!).Count;
        }
        res.Reverse();
        return res;
    }

    private async Task LoadPassesAsync()
    {
        var got = await Task.WhenAll(Ips.Select(async (ip, i) =>
        {
            if (ip.Other) return new List<(int, JsonNode)>();        // 另一組是別人在取，時間對不起來，不混在一起
            try { return ((await ip.Agent!.ImagesAsync("passes"))?["passes"] as JsonArray ?? new()).Select(p => (i, p!)).ToList(); }
            catch { return new List<(int, JsonNode)>(); }
        }));
        var keep = Pass?.Time;
        Passes.Clear();
        foreach (var p in Merge(got.SelectMany(x => x))) Passes.Add(p);
        Pass = Passes.FirstOrDefault(p => p.Time == keep) ?? Passes.FirstOrDefault();
        if (Passes.Count == 0) { Thumbs.Clear(); ViewText = "還沒有存下的圖"; }
    }

    private void BuildSlices()
    {
        Slices.Clear();
        if (Pass is not { } p) return;
        // 預設看開頭 / 中段 / 結尾（12/28 就是用這三張看頭尾和同一排）；其他張數用旁邊的數字框
        foreach (var (t, n) in new[] { ("開頭", 0), ("中段", p.Total / 2 - (p.Total > 2 ? 1 : 0)), ("結尾", p.Total - 1) }) Slices.Add(new CapSlice(t, n));
        _slice = 0;
        OnPropertyChanged(nameof(SliceNo)); OnPropertyChanged(nameof(MaxSlice));
        MarkSlice();
    }
    public int MaxSlice => Math.Max(1, Pass?.Total ?? 1);
    /// <summary>第幾張（1 起算，給人看的）。</summary>
    public int SliceNo { get => _slice + 1; set { if (value - 1 == _slice) return; GoSlice(value - 1); } }
    [RelayCommand] private void PickSlice(CapSlice? s) { if (s is not null) GoSlice(s.No); }
    private void GoSlice(int n)
    {
        _slice = Math.Clamp(n, 0, MaxSlice - 1);
        OnPropertyChanged(nameof(SliceNo));
        MarkSlice();
        _ = LoadThumbsAsync();
    }
    private void MarkSlice() { foreach (var s in Slices) s.Active = s.No == _slice; }

    public async Task LoadThumbsAsync()
    {
        if (Pass is not { } p) return;
        var gen = ++_viewGen;
        ViewBusy = true;
        var errs = new List<string>();
        var got = await Task.WhenAll(p.Ids.Select(async kv =>
        {
            try
            {
                var prm = new JsonObject { ["id"] = kv.Value, ["slice"] = _slice, ["width"] = 256 };
                if (OnlyPicked) prm["ccds"] = new JsonArray(Picked.Select(c => (JsonNode)c.Cam).ToArray());
                var d = await Ips[kv.Key].Agent!.ImagesAsync("thumbs", prm);
                return await Task.Run(() => (d?["items"] as JsonArray ?? new()).Select(i => new CapThumb(kv.Key, kv.Value, _slice, i!)).ToList());
            }
            catch (Exception ex) { lock (errs) errs.Add($"{Ips[kv.Key].Label}：{ex.Message}"); return new List<CapThumb>(); }
        }));
        if (gen != _viewGen) return;                    // 已經換到別張
        Thumbs.Clear();
        foreach (var t in got.SelectMany(x => x).OrderBy(t => t.Cam)) Thumbs.Add(t);
        ViewBusy = false;
        ViewText = errs.Count > 0 ? string.Join("；", errs)
                 : Thumbs.Count == 0 ? "這一趟沒有存到這一張" : $"{Thumbs.Count} 支";
    }

    // ── 整張原圖 ──────────────────────────────────────────
    [ObservableProperty][NotifyPropertyChangedFor(nameof(HasFull))] private WriteableBitmap? fullImage;
    [ObservableProperty] private byte[]? fullPixels;
    [ObservableProperty] private int fullW;
    [ObservableProperty] private int fullH;
    [ObservableProperty] private string fullTitle = "";
    [ObservableProperty] private string fullMsg = "";
    private string _fullName = "";
    public bool HasFull => FullImage is not null;

    [RelayCommand] public async Task OpenFullAsync(CapThumb? t)
    {
        if (t is null || ViewBusy) return;
        ViewBusy = true;
        ViewText = $"讀取 {t.Name} 原圖…";
        try
        {
            var d = await Ips[t.Ip].Agent!.ImagesAsync("full", new JsonObject { ["id"] = t.PassId, ["slice"] = t.Slice, ["ccd"] = t.Cam });
            int w = (int)d!["w"]!, h = (int)d["h"]!;
            var px = await Task.Run(() => Unpack((string)d["gray_z"]!, w * h));
            var bmp = ToBitmap(px, w, h);
            FullW = w; FullH = h; FullPixels = px; FullTitle = $"{t.Name}（CCD{t.Cam:00}）第 {t.Slice + 1} 張";
            _fullName = $"{t.Name}_S{t.Slice:00}_{Pass?.Time.Replace("/", "").Replace(":", "").Replace(" ", "_")}.png";
            FullMsg = (string?)d["file"] ?? "";
            FullImage = bmp;
            ViewText = $"{Thumbs.Count} 支";
        }
        catch (Exception ex) { ViewText = $"{t.Name} 原圖讀不到：{ex.Message}"; }
        finally { ViewBusy = false; }
    }

    [RelayCommand] private void CloseFull()
    {
        var old = FullImage;
        FullImage = null; FullPixels = null;
        old?.Dispose();                                  // 一張 163 MB，不等 GC
    }

    /// <summary>存成 PNG 到桌面的日期資料夾（12/28 使用者就是要這樣拿圖）。</summary>
    [RelayCommand] public async Task SavePngAsync()
    {
        if (FullPixels is not { } px) return;
        int w = FullW, h = FullH;
        var dir = Path.Combine(PngDir ?? Environment.GetFolderPath(Environment.SpecialFolder.DesktopDirectory), DateTime.Now.ToString("yyyyMMdd"));
        FullMsg = "存檔中…";
        try
        {
            var path = Path.Combine(dir, _fullName);
            await Task.Run(() =>
            {
                Directory.CreateDirectory(dir);
                using var img = SixLabors.ImageSharp.Image.LoadPixelData<SixLabors.ImageSharp.PixelFormats.L8>(px, w, h);
                using var fs = File.Create(path);
                img.Save(fs, new SixLabors.ImageSharp.Formats.Png.PngEncoder { ColorType = SixLabors.ImageSharp.Formats.Png.PngColorType.Grayscale });
            });
            FullMsg = $"✓ 已存到 {path}";
        }
        catch (Exception ex) { FullMsg = $"存檔失敗：{ex.Message}"; }
    }
    public string? PngDir { get; set; }

    internal static byte[] Unpack(string b64z, int size)
    {
        var px = new byte[size];
        using var z = new ZLibStream(new MemoryStream(Convert.FromBase64String(b64z)), CompressionMode.Decompress);
        z.ReadExactly(px);
        return px;
    }

    internal static WriteableBitmap ToBitmap(byte[] px, int w, int h)
    {
        var wb = new WriteableBitmap(new Avalonia.PixelSize(w, h), new Avalonia.Vector(96, 96),
                                     Avalonia.Platform.PixelFormat.Bgra8888, Avalonia.Platform.AlphaFormat.Opaque);
        using var fb = wb.Lock();
        var row = new int[w];
        for (int y = 0; y < h; y++)
        {
            for (int x = 0; x < w; x++) row[x] = unchecked((int)0xFF000000) | px[y * w + x] * 0x010101;
            Marshal.Copy(row, 0, IntPtr.Add(fb.Address, y * fb.RowBytes), w);
        }
        return wb;
    }

    // ── ④ Log ────────────────────────────────────────────
    [ObservableProperty] private bool hasLog;
    [ObservableProperty] private string logTitle = "";
    [ObservableProperty] private string logText = "";
    private CapLog? _log;

    [RelayCommand] public async Task OpenLogAsync(CapLog? l)
    {
        l ??= _log;
        if (l is null) return;
        _log = l;
        HasLog = true; LogTitle = $"{l.Label} Log（最近 300 行）"; LogText = "讀取中…";
        try
        {
            LogText = l.Agent is null
                ? await Task.Run(() => Tail(LogFiles.PathFor(LogFiles.ControlPrefix, DateTime.Now), 300))
                : (string?)(await l.Agent.LogsAsync(await UnitAsync(l), 300))?["text"] is { Length: > 0 } t ? t : "（沒有 log）";
        }
        catch (Exception ex) { LogText = $"讀不到：{ex.Message}"; }
    }
    /// <summary>ip 有三種服務（生產 / 手動 / 調參）只會開一個：下 ip 平常跑的是「手動」→ 問代理現在是哪個，問不到用預設。</summary>
    private static async Task<string> UnitAsync(CapLog l)
    {
        if (!l.Unit.StartsWith("cfaoi-ip-")) return l.Unit;
        var svcs = (await l.Agent!.StatusAsync())?["services"] as JsonArray;
        return svcs?.OfType<JsonObject>().Where(o => (string?)o["active"] == "active").Select(o => (string?)o["unit"])
                    .FirstOrDefault(u => u?.StartsWith("cfaoi-ip-") == true) ?? l.Unit;
    }
    [RelayCommand] private void CloseLog() { HasLog = false; LogText = ""; }

    private static string Tail(string path, int n)
    {
        if (!File.Exists(path)) return "（今天還沒有 log）";
        using var fs = new FileStream(path, FileMode.Open, FileAccess.Read, FileShare.ReadWrite);
        using var r = new StreamReader(fs);
        return string.Join("\n", r.ReadToEnd().Split('\n').TakeLast(n));
    }
}

public sealed partial class CapCam : ObservableObject
{
    public int Cam { get; }
    public string Text { get; }
    public string Tip => $"{CameraLayoutModel.NameFor(Cam)}（CCD{Cam:00}）";
    [ObservableProperty] private bool on;
    /// <summary>這台 Control 操作的（false = 另一組，由另一台 Control 操作）。</summary>
    [ObservableProperty][NotifyPropertyChangedFor(nameof(Lit))] private bool mine = true;
    public bool Lit => On && Mine;
    partial void OnOnChanged(bool value) => OnPropertyChanged(nameof(Lit));
    public CapCam(int cam, string text, bool on) { Cam = cam; Text = text; this.on = on; }
}

public sealed partial class CapModule : ObservableObject
{
    public string Name { get; }
    public List<CapCam> Cams { get; }
    [ObservableProperty] private bool allOn;
    public CapModule(string name, List<CapCam> cams) { Name = name; Cams = cams; Refresh(); }
    [ObservableProperty] private bool mine = true;
    public void Refresh() { Mine = Cams.Any(c => c.Mine); AllOn = Mine && Cams.Where(c => c.Mine).All(c => c.On); }
}

/// <summary>一台 ip：硬碟、每趟容量、存圖進度。</summary>
public sealed partial class CapIp : ObservableObject
{
    public string Label { get; }
    public string Node { get; }
    public AgentClient? Agent { get; }
    public HashSet<int> LastCcds { get; private set; } = new();
    public bool HasSpace { get; private set; }
    public bool Locked { get; private set; }
    public bool Other { get; set; }                     // 另一組：由另一台 Control 操作
    public int CamCount { get; private set; }
    public double PassGb { get; private set; }
    private double _total, _free;
    public int PassesLeft => PassGb > 0 ? (int)Math.Max(0, (_free - _total * SetupCaptureViewModel.KeepFreePct / 100) / 1e9 / PassGb) : 0;

    [ObservableProperty] private double usedPct;
    [ObservableProperty] private string spaceText = "讀取中…";
    [ObservableProperty] private string stateText = "";
    [ObservableProperty] private bool warn;
    private string _note = "";
    private bool _old, _on;

    public CapIp(string label, string node, AgentClient? agent) { Label = label; Node = node; Agent = agent; if (agent is null) SpaceFail("沒有設定代理"); }

    public void SpaceFail(string why) { HasSpace = false; SpaceText = why; }

    public void Apply(JsonNode? d)
    {
        if (d is null) return;
        _total = (double)d["total"]!; _free = (double)d["free"]!;
        HasSpace = _total > 0; Locked = (bool?)d["writable"] == false;
        UsedPct = HasSpace ? 100 - _free * 100 / _total : 0;
        LastCcds = (d["last_ccds"] as JsonArray ?? new()).Select(x => (int)x!).ToHashSet();
    }

    /// <summary>CHECK_HEALTH 的 source_save；沒有這欄 = 舊版 ip（不會自動停）。</summary>
    public void ApplySave(JsonNode? s, bool online)
    {
        _old = online && s is null;
        _on = (bool?)s?["on"] == true;
        int n = (int?)s?["passes"] ?? 0, max = (int?)s?["limit"] ?? 0;
        _note = !online ? "ip 沒連線" : !_on ? "" : (string?)s!["stopped"] switch
        {
            "limit" => $"✓ 存滿 {n} 趟，已自動停",
            "disk" => $"硬碟剩 15%，已自動停（存了 {n} 趟）",
            _ => $"● 存圖中 {n}{(max > 0 ? $" / {max}" : "")} 趟",
        };
    }

    public void Plan(int cams, int frames, bool saveOn, int passes)
    {
        CamCount = cams;
        PassGb = cams * (double)frames * 8192 * 5000 / 1e9;
        if (HasSpace)
            SpaceText = $"剩 {_free / 1e9:0} GB" + (Other ? "" : cams == 0 ? "・這台不取像" : $"・一趟 {PassGb:0.#} GB・還能存 {PassesLeft} 趟");
        Warn = saveOn && cams > 0 && (_old || (HasSpace && PassesLeft < passes));
        StateText = Other ? "另一台 Control 操作" : saveOn && _old && cams > 0 ? "⚠ 舊版 ip 不會自動停，存完要自己關"
                  : saveOn && HasSpace && cams > 0 && PassesLeft < passes ? $"⚠ 只夠存 {PassesLeft} 趟" : _note;
    }
}

public sealed class CapPass
{
    public double T;
    public string Time { get; init; } = "";
    public int Total { get; init; }
    public Dictionary<int, string> Ids { get; } = new();
    public int Files, Expected, Cams;
    public string Text => $"{Time}　{Cams} 支" + (Files < Expected ? $"　缺 {Expected - Files} 張" : "　完整");
}

public sealed partial class CapSlice : ObservableObject
{
    public string Text { get; }
    public int No { get; }
    [ObservableProperty] private bool active;
    public CapSlice(string text, int no) { Text = text; No = no; }
}

public sealed class CapThumb
{
    public int Ip { get; }
    public string PassId { get; }
    public int Slice { get; }
    public int Cam { get; }
    public string Name { get; }
    public string Info { get; }
    public bool Warn { get; }
    public string File { get; }
    public WriteableBitmap? Image { get; }

    public CapThumb(int ip, string passId, int slice, JsonNode d)
    {
        Ip = ip; PassId = passId; Slice = slice;
        Cam = (int)d["ccd"]!; Name = CameraLayoutModel.NameFor(Cam); File = (string?)d["file"] ?? "";
        if ((string?)d["error"] is { } e) { Info = e; Warn = true; return; }
        int w = (int)d["tw"]!, h = (int)d["th"]!;
        Image = SetupCaptureViewModel.ToBitmap(SetupCaptureViewModel.Unpack((string)d["gray_z"]!, w * h), w, h);
        double mean = (double)d["mean"]!, sat = (double)d["sat_pct"]!;
        Warn = sat >= 50;                                // 只提示過曝；偏暗不標（下排穿透本來就暗、開頭結尾可能在玻璃外）
        Info = $"亮度 {mean:0}" + (sat >= 0.1 ? $"・過曝 {sat:0.#}%" : "");
    }
}

public sealed record CapLog(string Label, AgentClient? Agent, string Unit);
