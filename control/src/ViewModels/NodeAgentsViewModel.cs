using System;
using System.Collections.ObjectModel;
using System.Diagnostics;
using System.IO;
using System.Linq;
using System.Reflection;
using System.Text;
using System.Text.Json.Nodes;
using System.Threading;
using System.Threading.Tasks;
using Avalonia.Threading;
using CommunityToolkit.Mvvm.ComponentModel;
using CommunityToolkit.Mvvm.Input;
using CfAoiControl.Controllers;
using CfAoiControl.Models;
using CfAoiControl.Services;

namespace CfAoiControl.ViewModels;

/// <summary>
/// 系統狀態（商業化階段 2）：經各 Linux 節點的代理（cfaoi_agent.py，port 8300）遠端管理 Grab / Spark。
/// 線上人員唯一的螢幕是 Windows 上的 Control → 這裡要能看懂狀態、一鍵重啟、收診斷包，不必碰 Linux。
/// 會中斷生產的動作（重啟/切模式/重開機/全部重啟）一律先內嵌確認（同工作台「解除綁定」作法）。
/// </summary>
public sealed partial class NodeAgentsViewModel : ObservableObject
{
    private readonly AppServices _svc;
    private CancellationTokenSource? _pollCts;
    private Func<Task>? _pending;

    public ObservableCollection<AgentNodeItem> Nodes { get; } = new();

    /// <summary>本 Control 的 git 短碼（建置時 SDK 寫入 InformationalVersion "x.y.z+&lt;sha&gt;"）。</summary>
    public string ControlVersion { get; } = ReadControlVersion();
    /// <summary>畫面顯示：發行版號＋git 短碼，例「V.Control.2026.12.01（5f94fbf）」。</summary>
    public string ControlVersionDisplay => ControlVersion == "" ? AppVersion.Release : $"{AppVersion.Release}（{ControlVersion}）";

    [ObservableProperty] private string summary = "尚未取得狀態";
    [ObservableProperty] private bool allHealthy;
    [ObservableProperty] private string warning = "";
    [ObservableProperty] private string shortWarning = "";
    [ObservableProperty] private string actionStatus = "";
    [ObservableProperty] private bool isBusy;

    // 內嵌確認列
    [ObservableProperty] private bool awaitingConfirm;
    [ObservableProperty] private string confirmText = "";

    // 機況助手（Loop + 本地大模型；只在設了 LOOP_ENABLED 的 Spark 上）
    [ObservableProperty] private bool loopAvailable;
    [ObservableProperty] private bool loopActive;
    [ObservableProperty] private bool loopReady;
    [ObservableProperty] private string loopStateText = "";
    [ObservableProperty] private string loopDetail = "";
    private string _loopUrl = "";
    private AgentNodeItem? _loopNode;

    // 一鍵健檢（Grab 代理 TRIAGE）
    [ObservableProperty] private bool triageGpu;

    // log 檢視
    [ObservableProperty] private string logTitle = "";
    [ObservableProperty] private string logText = "";
    [ObservableProperty] private bool hasLog;

    public NodeAgentsViewModel(AppServices svc)
    {
        _svc = svc;
        foreach (var a in svc.Config.Agents)
            Nodes.Add(new AgentNodeItem(this, a));
    }

    /// <summary>GUI 啟動後呼叫（selftest/設計時不輪詢）。每 5 秒更新一次。</summary>
    public void StartPolling()
    {
        if (_pollCts is not null || Nodes.Count == 0) return;
        _pollCts = new CancellationTokenSource();
        var ct = _pollCts.Token;
        _ = Task.Run(async () =>
        {
            while (!ct.IsCancellationRequested)
            {
                await RefreshAllAsync(ct);
                try { await Task.Delay(5000, ct); } catch (OperationCanceledException) { }
            }
        }, ct);
    }

    public void StopPolling() { _pollCts?.Cancel(); _pollCts = null; }

    private async Task RefreshAllAsync(CancellationToken ct = default)
    {
        await Task.WhenAll(Nodes.Select(n => RefreshNodeAsync(n, ct)));
        Dispatcher.UIThread.Post(UpdateSummary);
    }

    private static async Task RefreshNodeAsync(AgentNodeItem n, CancellationToken ct)
    {
        try
        {
            var d = await n.Client.StatusAsync(ct);
            var recvEpoch = DateTimeOffset.UtcNow.ToUnixTimeMilliseconds() / 1000.0;
            Dispatcher.UIThread.Post(() => n.Apply(d, recvEpoch));
        }
        catch (Exception ex) when (ex is AgentException or OperationCanceledException)
        {
            if (ct.IsCancellationRequested) return;
            Dispatcher.UIThread.Post(() => n.Fail(ex.Message));
        }
    }

    private void UpdateSummary()
    {
        int online = Nodes.Count(n => n.Online);
        int bad = Nodes.Count(n => n.Online && !n.ServicesHealthy);
        AllHealthy = online == Nodes.Count && bad == 0;
        // 2026-12-09 改版：直接講是哪台，不講「N 個節點」
        var off = Nodes.Where(n => !n.Online).Select(n => n.Title).ToList();
        var sick = Nodes.Where(n => n.Online && !n.ServicesHealthy).Select(n => n.Title).ToList();
        Summary = AllHealthy ? "全部正常"
                : off.Count > 0 ? $"{string.Join("、", off)} 連不上"
                : $"{string.Join("、", sick)} 有程式沒在跑";
        // 版本一致性：Control 與各節點的 git 短碼（-dirty = 有未提交修改）
        var vers = Nodes.Where(n => n.Online && n.Version != "").Select(n => $"{n.Title} {n.Version}").ToList();
        bool mismatch = Nodes.Any(n => n.Online && n.Version != "" && !SameVersion(n.Version, ControlVersion));
        var warn = new StringBuilder();
        if (mismatch)
            warn.Append($"版本不一致：Control {ControlVersion}、{string.Join("、", vers)}。請用同一版更新三台。");
        // 代理本身的版本（agent_version 雜湊）：只更新 tools/ 的節點 repo HEAD 不準，這個才看得出哪台代理是舊的。
        // 跟這版 Control 建置時嵌入的最新雜湊比（最新 / 落後）；沒嵌入 → 只做各台互比。
        var agentWarn = AgentVersionInfo.BehindWarning(Nodes.Where(n => n.Online).Select(n => (n.Name, n.VersionInfo)),
                                                      AgentVersionInfo.ExpectedHash);
        if (agentWarn != "")
            warn.Append((warn.Length > 0 ? "　" : "") + agentWarn);
        foreach (var n in Nodes.Where(n => n.Online && n.TimeWarn))
            warn.Append((warn.Length > 0 ? "　" : "") + $"{n.Title} 時間差 {n.TimeOffsetText}（>1 秒，結果日期/log 會對不上）。");
        Warning = warn.ToString();
        // 一句話版本（詳細的收在「詳細」裡）
        var shortW = new System.Collections.Generic.List<string>();
        var behind = Nodes.Where(n => n.Online && n.NeedsUpdate).Select(n => n.Title).ToList();
        if (behind.Count > 0) shortW.Add($"{string.Join("、", behind)} 要更新 → 到「備份還原」按軟體更新");
        else if (mismatch) shortW.Add("各台版本不一樣 → 到「備份還原」按軟體更新");
        var tw = Nodes.Where(n => n.Online && n.TimeWarn).Select(n => n.Title).ToList();
        if (tw.Count > 0) shortW.Add($"{string.Join("、", tw)} 時間不準");
        ShortWarning = string.Join("　", shortW);
        UpdateLoop();
    }

    // ── 機況助手 ─────────────────────────────────────────────────────────
    // 運作模式：生產只跑 Control/Grab/IP；機台有問題或調機 → 這裡開 Loop + 載入大模型（主力 Qwen3.8-27B，單台 spark-03；2026-12-06 起），
    // 用完「結束並回生產」釋放記憶體。開著時 CF_READY 回未就緒（AppServices.DiagMode）。
    private void UpdateLoop()
    {
        _loopNode = Nodes.FirstOrDefault(n => n.Online && n.LoopEnabled);
        LoopAvailable = _loopNode is not null || Nodes.Any(n => n.LoopEnabled);
        if (_loopNode is null)
        {
            LoopActive = LoopReady = false;
            LoopStateText = LoopAvailable ? "⚠ 主 ip 連不上，無法得知機況助手狀態" : "";
            LoopDetail = "";
            _svc.DiagMode.Set(false, "");
            return;
        }
        var n = _loopNode;
        LoopActive = n.LoopActive;
        LoopReady = n.LoopModelStatus == "ready";
        _loopUrl = n.LoopUrl;
        LoopStateText = n.LoopModelStatus switch
        {
            "ready" => "● 就緒：大模型已載入，可開啟畫面",
            "starting" => $"◐ 載入大模型中…{Elapsed(n.LoopSince)}（約 5 分鐘，第一次約 18 分鐘）",
            "error" => $"⚠ 大模型載入失敗：{n.LoopError}",
            "unknown" => "◐ Loop 忙碌中（例如知識庫收錄），狀態暫時讀不到",
            _ when n.LoopService == "active" => "◐ Loop 已啟動，大模型未載入",
            _ => "○ 關閉（生產模式）",
        };
        LoopDetail = $"{n.Title} 可用記憶體 {n.MemAvailGb:0.0} GB · 模型 {n.LoopModelId}";
        _svc.DiagMode.Set(LoopActive, "診斷模式中（機況助手／大模型佔用 ip 記憶體）→ 系統狀態按「結束並回生產」");
    }

    private static string Elapsed(string since)
    {
        if (!DateTimeOffset.TryParse(since, out var t)) return "";
        var m = (int)(DateTimeOffset.Now - t).TotalMinutes;
        return m >= 1 ? $"（已 {m} 分）" : "";
    }

    [RelayCommand]
    private void StartLoop()
    {
        if (_loopNode is not { } n) { ActionStatus = "❌ 主 ip 連不上"; return; }
        Ask("開啟機況助手？會在下ip 載入大模型（只用一台，約 5 分鐘，第一次約 18 分鐘），佔用該台約 70% 記憶體 —— " +
            "只在機台有問題或調機（停線）時使用；開著期間上位機 CF_READY 會回未就緒。", async () =>
        {
            ActionStatus = "啟動 Loop 並載入大模型…";
            await n.Client.LoopAsync("start");
            ActionStatus = "✓ 已開始載入大模型；就緒後按「開啟畫面」（狀態每 5 秒更新）";
            _svc.Log.Warn("系統狀態：開啟機況助手（診斷模式）");
        });
    }

    [RelayCommand]
    private void OpenLoop()
    {
        if (string.IsNullOrEmpty(_loopUrl)) { ActionStatus = "❌ 主 ip 未設定 LOOP_PUBLIC_URL"; return; }
        try
        {
            Process.Start(new ProcessStartInfo(_loopUrl) { UseShellExecute = true });
            ActionStatus = "已在瀏覽器開啟機況助手";
        }
        catch (Exception ex) { ActionStatus = $"❌ 開不了瀏覽器：{ex.Message}"; }
    }

    [RelayCommand]
    private void StopLoop()
    {
        if (_loopNode is not { } n) { ActionStatus = "❌ 主 ip 連不上"; return; }
        Ask("結束機況助手並回生產？會停止 ip 上的大模型與 Loop（正在進行的對話會中斷），" +
            "並確認 IP 生產模式在跑。", async () =>
        {
            ActionStatus = "停止大模型與 Loop…";
            await n.Client.LoopAsync("stop");
            // 回生產：IP 若停在調參模式或沒在跑 → 啟動生產服務（與調參互斥，啟動即自動停調參）
            foreach (var ip in Nodes.Where(x => x.Role == "ip" && x.Online))
            {
                var prod = ip.Services.FirstOrDefault(sv => sv.Unit == "cfaoi-ip-production");
                if (prod is { IsActive: false })
                {
                    ActionStatus = $"啟動 {ip.Title} IP 生產…";
                    await ip.Client.ServiceAsync(prod.Unit, "start");
                }
            }
            ActionStatus = "✓ 已結束機況助手，回到生產模式（Control / Grab / IP）";
            _svc.Log.Info("系統狀態：結束機況助手，回生產模式");
        });
    }

    private static bool SameVersion(string node, string control)
    {
        if (control.Length < 7) return true;                 // Control 沒有版本資訊（非 git 建置）→ 不比
        var nv = node.Split('-')[0];
        return nv.Length >= 7 && control.StartsWith(nv, StringComparison.OrdinalIgnoreCase)
               && !node.EndsWith("-dirty");
    }

    private static string ReadControlVersion()
    {
        var iv = typeof(NodeAgentsViewModel).Assembly
                     .GetCustomAttribute<AssemblyInformationalVersionAttribute>()?.InformationalVersion ?? "";
        var plus = iv.IndexOf('+');
        return plus >= 0 && iv.Length > plus + 7 ? iv.Substring(plus + 1, 7) : "";
    }

    // ── 確認列 ───────────────────────────────────────────────────────────
    internal void Ask(string text, Func<Task> action)
    {
        ConfirmText = text;
        _pending = action;
        AwaitingConfirm = true;
    }

    [RelayCommand]
    private async Task Confirm()
    {
        AwaitingConfirm = false;
        var act = _pending; _pending = null;
        if (act is not null) await RunAsync(act);
    }

    [RelayCommand]
    private void CancelConfirm() { AwaitingConfirm = false; _pending = null; }

    private async Task RunAsync(Func<Task> act)
    {
        IsBusy = true;
        try { await act(); }
        catch (Exception ex)
        {
            ActionStatus = $"❌ {ex.Message}";
            _svc.Log.Error($"系統狀態：{ex.Message}");
        }
        finally
        {
            IsBusy = false;
            await RefreshAllAsync();
        }
    }

    // ── 單一服務 / 節點動作（由 item 的命令呼叫）─────────────────────────
    internal void AskRestart(AgentNodeItem n, AgentServiceItem s) =>
        Ask($"重新啟動 {n.Title} 的「{s.Label}」？進行中的取像/檢測會中斷。", async () =>
        {
            ActionStatus = $"重新啟動 {n.Title} {s.Label}…";
            await n.Client.ServiceAsync(s.Unit, "restart");
            ActionStatus = $"✓ 已重新啟動 {n.Title} {s.Label}";
            _svc.Log.Info($"系統狀態：重新啟動 {n.Title} {s.Unit}");
        });

    // 停止 / 啟動（2026-12-05：裝機設定改相機 IP 前要先停該台 Grab，原本頁面上沒有停止鈕）
    internal void AskStop(AgentNodeItem n, AgentServiceItem s) =>
        Ask($"停止 {n.Title} 的「{s.Label}」？停止期間這台不會取像 / 檢測，設定完請記得按「啟動」。", async () =>
        {
            ActionStatus = $"停止 {n.Title} {s.Label}…";
            await n.Client.ServiceAsync(s.Unit, "stop");
            ActionStatus = $"✓ 已停止 {n.Title} {s.Label}（完成後按「啟動」）";
            _svc.Log.Warn($"系統狀態：停止 {n.Title} {s.Unit}");
        });

    internal void AskStart(AgentNodeItem n, AgentServiceItem s) =>
        Ask($"啟動 {n.Title} 的「{s.Label}」？", async () =>
        {
            ActionStatus = $"啟動 {n.Title} {s.Label}…";
            await n.Client.ServiceAsync(s.Unit, "start");
            ActionStatus = $"✓ 已啟動 {n.Title} {s.Label}";
            _svc.Log.Info($"系統狀態：啟動 {n.Title} {s.Unit}");
        });

    internal void AskSwitchTo(AgentNodeItem n, AgentServiceItem s) =>
        Ask($"把 {n.Title} 切到「{s.Label}」？另一個模式會自動停止（生產↔調參互斥）。", async () =>
        {
            ActionStatus = $"切換 {n.Title} → {s.Label}…";
            await n.Client.ServiceAsync(s.Unit, "start");
            ActionStatus = $"✓ {n.Title} 已切到 {s.Label}（開機預設仍是生產模式）";
            _svc.Log.Info($"系統狀態：{n.Title} 切到 {s.Unit}");
        });

    internal void AskReboot(AgentNodeItem n) =>
        Ask($"重新開機 {n.Title}（{n.Hostname}）？約 1–3 分鐘無法使用，開機後服務會自動啟動。", async () =>
        {
            await n.Client.PowerAsync("reboot");
            ActionStatus = $"✓ 已送出 {n.Title} 重新開機";
            _svc.Log.Warn($"系統狀態：{n.Title} 重新開機");
        });

    internal async Task ShowLogsAsync(AgentNodeItem n, AgentServiceItem s)
    {
        LogTitle = $"{n.Title} · {s.Label}（{s.Unit}）最近 300 行";
        LogText = "讀取中…";
        HasLog = true;
        try
        {
            var d = await n.Client.LogsAsync(s.Unit, 300);
            LogText = d?["text"]?.GetValue<string>() is { Length: > 0 } t ? t : "（沒有 log）";
        }
        catch (Exception ex) { LogText = $"❌ {ex.Message}"; }
    }

    [RelayCommand]
    private void CloseLog() { HasLog = false; LogText = ""; }

    [RelayCommand]
    private async Task Refresh()
    {
        ActionStatus = "更新中…";
        await RefreshAllAsync();
        ActionStatus = $"已更新 {DateTime.Now:HH:mm:ss}";
    }

    /// <summary>全部重新啟動：先 IP（收端要先聽著）再 Grab；只重啟目前在跑的服務（調參中就重啟調參）。</summary>
    [RelayCommand]
    private void RestartAll() =>
        Ask("全部重新啟動（先 ip、再 Grab）？進行中的取像/檢測會中斷，約 10–30 秒後恢復。", async () =>
        {
            // 一台失敗（逾時 / 代理沒回）不要讓後面的機台都沒做：每台各自 try，最後一起報（2026-12-09）
            var failed = new System.Collections.Generic.List<string>();
            var skipped = Nodes.Where(x => !x.Online).Select(x => x.Title).ToList();
            foreach (var role in new[] { "ip", "grab" })
            foreach (var n in Nodes.Where(x => x.Role == role && x.Online))
            {
                var targets = n.Services.Where(s => s.IsActive).ToList();
                if (targets.Count == 0) targets = n.Services.Where(s => s.Enabled == "enabled").ToList();
                foreach (var s in targets)
                {
                    ActionStatus = $"重新啟動 {n.Title} {s.Label}…";
                    try { await n.Client.ServiceAsync(s.Unit, "restart"); }
                    catch (Exception ex) { failed.Add($"{n.Title} {s.Label}（{ex.Message}）"); }
                }
            }
            var tail = skipped.Count > 0 ? $"；連不上沒做：{string.Join("、", skipped)}" : "";
            ActionStatus = failed.Count == 0
                ? $"✓ 全部重新啟動完成；Control 會在幾秒內自動重連（看上方燈號）{tail}"
                : $"⚠ 有 {failed.Count} 項沒確認成功：{string.Join("、", failed)}（服務可能仍在重啟，看上方燈號）{tail}";
            _svc.Log.Info($"系統狀態：全部重新啟動（失敗 {failed.Count}、略過 {skipped.Count}）");
        });

    /// <summary>一鍵健檢：在 Grab 上跑 cfaoi_triage.py（相機/取像/交換機/RDMA/GPU），結論顯示在下方檢視區；
    /// 報告也存進機台資料夾，機況助手讀得到。產線取像中會自動略過取像測試（不打擾生產）。</summary>
    [RelayCommand]
    private async Task RunTriage() => await RunAsync(async () =>
    {
        var grab = Nodes.FirstOrDefault(n => n.Role == "grab" && n.Online)
                   ?? throw new AgentException("Grab 節點代理連不上，無法健檢");
        ActionStatus = TriageGpu ? "一鍵健檢中（含 GPU 深度檢查，約 2–3 分鐘）…" : "一鍵健檢中（約 1 分鐘）…";
        var d = await grab.Client.TriageAsync(TriageGpu);
        int fail = d?["fail"]?.GetValue<int>() ?? 0, warn = d?["warn"]?.GetValue<int>() ?? 0;
        LogTitle = $"一鍵健檢結果　{DateTime.Now:HH:mm}　（報告：{d?["report"]?.GetValue<string>()}）";
        LogText = d?["markdown"]?.GetValue<string>() ?? "";
        HasLog = true;
        ActionStatus = fail > 0 ? $"❌ 健檢發現 {fail} 項異常、{warn} 項注意 —— 看下方結論；不懂可開機況助手問"
                     : warn > 0 ? $"⚠ 健檢 {warn} 項注意（可生產）—— 看下方結論" : "✓ 健檢全部正常";
        _svc.Log.Info($"系統狀態：一鍵健檢 異常 {fail}、注意 {warn}");
    });

    /// <summary>收集診斷包：各節點 tar.gz + Control 自己的 log → OutputDir/diag/&lt;時間&gt;/（給工程師帶出 fab）。</summary>
    [RelayCommand]
    private async Task CollectDiag() => await RunAsync(async () =>
    {
        var dir = Path.Combine(RecipeService.ExpandPath(_svc.Config.Paths.OutputDir), "diag",
                               DateTime.Now.ToString("yyyyMMdd_HHmmss"));
        Directory.CreateDirectory(dir);
        var sb = new StringBuilder();
        foreach (var e in _svc.Log.Entries.ToList())
            sb.AppendLine($"{e.Time:yyyy-MM-dd HH:mm:ss} [{e.Level}] {e.Message}");
        await File.WriteAllTextAsync(Path.Combine(dir, "control_log.txt"), sb.ToString());
        var done = new StringBuilder("control_log.txt");
        foreach (var n in Nodes)
        {
            ActionStatus = $"收集 {n.Title} 診斷包…";
            try
            {
                var d = await n.Client.DiagAsync();
                var name = d?["filename"]?.GetValue<string>() ?? $"{n.Title}.tar.gz";
                await File.WriteAllBytesAsync(Path.Combine(dir, name),
                    Convert.FromBase64String(d?["base64"]?.GetValue<string>() ?? ""));
                done.Append($"、{name}");
            }
            catch (Exception ex) { done.Append($"、{n.Title} 失敗（{ex.Message}）"); }
        }
        ActionStatus = $"✓ 診斷包已存到 {dir}：{done}";
        _svc.Log.Info($"系統狀態：診斷包 → {dir}");
    });
}

/// <summary>一個 Linux 節點（Grab 主機 / Spark）。</summary>
public sealed partial class AgentNodeItem : ObservableObject
{
    private readonly NodeAgentsViewModel _owner;
    public AgentClient Client { get; }
    public string Name { get; }
    /// <summary>畫面顯示名（appsettings Agents[].Label，例 上Grab；沒填 = Name）。</summary>
    public string Title { get; }
    public string Role { get; }
    public string Endpoint => $"{Client.Host}:{Client.Port}";
    public bool IsIp => Role == "ip";
    public ObservableCollection<AgentServiceItem> Services { get; } = new();

    [ObservableProperty] private bool online;
    [ObservableProperty] private string hostname = "—";
    [ObservableProperty] private string version = "";                // repo HEAD（STATUS version；舊欄位）
    [ObservableProperty] private string agentVersion = "";           // 畫面顯示的代理版本（優先 agent_version）
    [ObservableProperty] private string toolsRev = "";               // tools/ 最後 commit（非 git repo → 空）
    public AgentVersionInfo VersionInfo { get; private set; } = new("", "", "");
    [ObservableProperty] private string infoText = "連線中…";
    [ObservableProperty] private string timeOffsetText = "";
    [ObservableProperty] private bool timeWarn;
    [ObservableProperty] private string error = "";
    [ObservableProperty] private bool servicesHealthy;
    /// <summary>卡片上的一句話：正常 / 連不上 / 哪個程式停了。</summary>
    [ObservableProperty] private string statusLine = "連線中…";
    [ObservableProperty] private bool needsUpdate;
    private int _fails;

    // 機況助手（代理 STATUS 的 loop 區塊；只有主 Spark 的 enabled=true）
    public bool LoopEnabled { get; private set; }
    public bool LoopActive { get; private set; }
    public string LoopService { get; private set; } = "";
    public string LoopModelStatus { get; private set; } = "";
    public string LoopModelId { get; private set; } = "";
    public string LoopSince { get; private set; } = "";
    public string LoopError { get; private set; } = "";
    public string LoopUrl { get; private set; } = "";
    public double MemAvailGb { get; private set; }

    public AgentNodeItem(NodeAgentsViewModel owner, AgentConfig cfg)
    {
        _owner = owner;
        Name = cfg.Name;
        Title = string.IsNullOrWhiteSpace(cfg.Label) ? cfg.Name : cfg.Label;
        Role = cfg.Role;
        Client = new AgentClient(cfg.Host, cfg.Port);
    }

    internal void Apply(JsonNode? d, double recvEpoch)
    {
        if (d is null) { SetOffline("代理回應空白"); return; }
        _fails = 0;
        Online = true;
        Error = "";
        Hostname = d["hostname"]?.GetValue<string>() ?? "—";
        VersionInfo = AgentVersionInfo.From(d);
        Version = VersionInfo.RepoVersion;
        AgentVersion = VersionInfo.Display;
        ToolsRev = VersionInfo.ToolsRev;
        var offset = (d["time_epoch"]?.GetValue<double>() ?? recvEpoch) - recvEpoch;
        TimeOffsetText = $"{offset:+0.00;-0.00}s";
        TimeWarn = Math.Abs(offset) > 1.0;
        var ts = d["timesync"];
        var tsText = ts is null ? "" : (ts["synced"]?.GetValue<bool>() == true ? "已校時" : "⚠ 未校時")
                                       + $"（{ts["source"]?.GetValue<string>()}）";
        var disk = d["disk"];
        var up = TimeSpan.FromSeconds(d["uptime_s"]?.GetValue<double>() ?? 0);
        var latest = VersionInfo.LatestTag(AgentVersionInfo.ExpectedHash);
        InfoText = $"{Hostname} · 代理 {(AgentVersion == "" ? "?" : AgentVersion)}" + (latest != "" ? $" {latest}" : "") +
                   (ToolsRev != "" ? $"（tools {ToolsRev}）" : "") +
                   $" · repo {(Version == "" ? "?" : Version)} · 時間差 {TimeOffsetText} {tsText} · " +
                   $"磁碟 {disk?["used_pct"]?.GetValue<double>():0}%（{disk?["total_gb"]?.GetValue<double>():0}GB）· " +
                   $"開機 {(int)up.TotalDays}天{up.Hours}時";

        // 服務列：首次建立，之後就地更新（避免整列重建造成畫面閃爍、按鈕失焦）。
        // 這台沒安裝的服務（installed=false，例 spark-03 只有使用者層 cfaoi-ip-manual）不列：
        // 列出來只會顯示「已停止」再配一排按下去必定失敗的按鈕。舊代理沒有 installed 欄位 → 視為已安裝。
        if (d["services"] is JsonArray arr)
        {
            foreach (var s in arr)
            {
                var unit = s?["unit"]?.GetValue<string>() ?? "";
                var item = Services.FirstOrDefault(x => x.Unit == unit);
                if (!AgentServiceItem.IsInstalled(s))
                {
                    if (item is not null) Services.Remove(item);   // 原本有、後來被移除安裝
                    continue;
                }
                if (item is null)
                {
                    item = new AgentServiceItem(this, unit, s?["label"]?.GetValue<string>() ?? unit);
                    Services.Add(item);
                }
                item.Apply(s!);
            }
        }
        MemAvailGb = (d["mem_avail_mb"]?.GetValue<double>() ?? 0) / 1024.0;
        var lp = d["loop"];
        LoopEnabled = lp?["enabled"]?.GetValue<bool>() == true;
        LoopActive = LoopEnabled && lp?["active"]?.GetValue<bool>() == true;
        LoopService = lp?["service"]?.GetValue<string>() ?? "";
        LoopModelStatus = lp?["model"]?["status"]?.GetValue<string>() ?? "";
        LoopSince = lp?["model"]?["since"]?.GetValue<string>() ?? "";
        LoopError = lp?["model"]?["error"]?.GetValue<string>() ?? "";
        LoopModelId = lp?["model_id"]?.GetValue<string>() ?? "";
        LoopUrl = lp?["url"]?.GetValue<string>() ?? "";

        // 健康：Grab 角色 = cfaoi-grab 在跑；IP 角色 = 生產或調參其一在跑
        ServicesHealthy = Services.Count > 0 && Services.Any(x => x.IsActive)
                          && (Role != "grab" || Services.All(x => x.IsActive));
        NeedsUpdate = latest.Contains("落後");
        var stopped = Services.Where(x => !x.IsActive).Select(x => x.Label).ToList();
        StatusLine = ServicesHealthy
            ? (Role == "grab" ? "取像中" : "檢測程式運作中")
            : Services.Count == 0 ? "沒有程式資訊" : $"{string.Join("、", stopped)} 已停止";
    }

    /// <summary>讀狀態失敗：連續 2 次才算連不上（舊代理 STATUS 偶爾要 5–8 秒，一次逾時不代表斷線；2026-12-09）。</summary>
    internal void Fail(string message)
    {
        if (++_fails >= 2 || !Online) SetOffline(message);
    }

    internal void SetOffline(string message)
    {
        Online = false;
        ServicesHealthy = false;
        Error = message;
        InfoText = "連不上節點代理（節點關機、網路線、或代理服務未啟動）";
        StatusLine = "連不上";
    }

    internal void RequestRestart(AgentServiceItem s) => _owner.AskRestart(this, s);
    internal void RequestSwitch(AgentServiceItem s) => _owner.AskSwitchTo(this, s);
    internal void RequestStop(AgentServiceItem s) => _owner.AskStop(this, s);
    internal void RequestStart(AgentServiceItem s) => _owner.AskStart(this, s);
    internal Task RequestLogs(AgentServiceItem s) => _owner.ShowLogsAsync(this, s);

    [RelayCommand]
    private void Reboot() => _owner.AskReboot(this);
}

/// <summary>節點上的一個 cfaoi-* 服務。</summary>
public sealed partial class AgentServiceItem : ObservableObject
{
    private readonly AgentNodeItem _node;
    public string Unit { get; }
    public string Label { get; }
    /// <summary>「切到此模式」只在 IP 的生產 ↔ 調參之間（兩者互斥）；手動 / 實驗服務（cfaoi-ip-manual）不參與切換。</summary>
    public bool CanSwitch => _node.IsIp && SwitchUnits.Contains(Unit);
    public static readonly string[] SwitchUnits = { "cfaoi-ip-production", "cfaoi-ip-offline" };

    /// <summary>STATUS 的服務是否已安裝在這台（installed=false → 不列）；舊代理沒這欄 → 當作已安裝。</summary>
    public static bool IsInstalled(JsonNode? s)
        => s?["installed"] is not JsonValue v || !v.TryGetValue<bool>(out var b) || b;

    [ObservableProperty][NotifyPropertyChangedFor(nameof(IsActive))] private string active = "";
    [ObservableProperty] private string enabled = "";
    [ObservableProperty] private string stateText = "";

    public bool IsActive => Active == "active";

    public AgentServiceItem(AgentNodeItem node, string unit, string label)
    {
        _node = node; Unit = unit; Label = label;
    }

    internal void Apply(JsonNode s)
    {
        Active = s["active"]?.GetValue<string>() ?? "unknown";
        Enabled = s["enabled"]?.GetValue<string>() ?? "";
        var restarts = s["restarts"]?.GetValue<int>() ?? 0;
        var state = Active switch
        {
            "active" => "運作中",
            "inactive" => "已停止",
            "failed" => "⚠ 失敗",
            "activating" => "啟動中…",
            "deactivating" => "停止中…",
            _ => Active,
        };
        StateText = $"{state} · {(Enabled == "enabled" ? "開機自啟" : "手動")}" +
                    // IP 生產模式每片結束（Grab 斷 RDMA）本來就會重生一次 → 次數無意義，只顯示 Grab 的
                    (restarts > 0 && !_node.IsIp ? $" · 異常重生 {restarts} 次" : "");
    }

    [RelayCommand] private void Restart() => _node.RequestRestart(this);
    [RelayCommand] private void SwitchTo() => _node.RequestSwitch(this);
    [RelayCommand] private void Stop() => _node.RequestStop(this);
    [RelayCommand] private void Start() => _node.RequestStart(this);
    [RelayCommand] private Task ShowLogs() => _node.RequestLogs(this);
}
