using System;
using System.Collections.Generic;
using System.Linq;
using System.Threading;
using System.Threading.Tasks;
using CfAoiControl.Models;
using CfAoiControl.Services;
using CommunityToolkit.Mvvm.ComponentModel;

namespace CfAoiControl.Controllers;

/// <summary>
/// 連線狀態 + 主動心跳偵測 + 自動重連（不變式 3：連線失敗不阻塞啟動）。
/// 每 ~2.5s 對 IP/Grab 送 CHECK_HEALTH（5s timeout）：成功 → 綠燈。命令進行中跳過心跳視為存活，
/// 但命令佔用超過「它自己的逾時 + 5 s」（無上限的 30 s）→ 算失敗（K2：對端卡住不可假綠燈）。
/// **連續 2 次失敗**才判定斷線（單次抖動不翻燈、不記 log、不關 socket）→ 紅燈 + log「連線中斷」
/// 並關閉 socket 讓下一回合重連；連回來 → 綠燈 + log「已重新連線」。
/// 心跳/重連全在背景 Task，不阻塞 UI。上位機為 inbound（Control 為 server），狀態由 UpstreamServer 設定。
/// </summary>
public sealed partial class ConnectionManager : ObservableObject, IDisposable
{
    public IpClient Ip { get; } = new();

    /// <summary>額外 IP 節點（appsettings ExtraIpNodes；55 台平分到兩台 Spark）。名稱 → client / 連線狀態。</summary>
    public sealed class IpNodeLink
    {
        public string Name { get; init; } = "";
        public IpClient Client { get; } = new();
        public bool Connected { get; set; }
    }
    public System.Collections.Generic.List<IpNodeLink> ExtraIps { get; } = new();

    /// <summary>所有 IP（主 + 額外），送配方 / 取結果用。</summary>
    public System.Collections.Generic.IEnumerable<(string Name, IpClient Client)> AllIps()
    {
        if (!Suspended.ContainsKey(_cfg.ActiveIpNode)) yield return (_cfg.ActiveIpNode, Ip);
        foreach (var e in ExtraIps) if (!Suspended.ContainsKey(e.Name)) yield return (e.Name, e.Client);
    }
    /// <summary>主 IP 與所有額外 IP 都連上。</summary>
    public bool AllIpsConnected => (IsIpConnected || Suspended.ContainsKey(_cfg.ActiveIpNode)) &&
                                   ExtraIps.TrueForAll(e => e.Connected || Suspended.ContainsKey(e.Name));
    public GrabClient Grab { get; } = new();

    /// <summary>額外 Grab 節點（appsettings ExtraGrabNodes；上下排各一台 Grab）。</summary>
    public sealed class GrabNodeLink
    {
        public string Name { get; init; } = "";
        public GrabClient Client { get; } = new();
        public bool Connected { get; set; }
    }
    public System.Collections.Generic.List<GrabNodeLink> ExtraGrabs { get; } = new();

    /// <summary>降級運轉中暫停使用的節點（不送命令、不算就緒；心跳照跑以便偵測恢復）。</summary>
    public System.Collections.Concurrent.ConcurrentDictionary<string, bool> Suspended { get; } = new();

    /// <summary>維護中（備份還原 / 換版；節點名 → 原因）：主動斷開、不重連、不觸發離線卡與自動啟動。移除後自動重連。</summary>
    public System.Collections.Concurrent.ConcurrentDictionary<string, string> Maintenance { get; } = new();

    /// <summary>
    /// 只用一組 Grab・ip（Config.Grab.Side；兩個人各開一台 Control，2026-12-29）：另一組斷開、不重連、不送命令、不自動啟動。
    /// 節點程式一次只接一個 Control，所以不能只是「不用」，要把連線讓出來。
    /// </summary>
    public const string SideReason = "由另一台 Control 操作";
    public static List<string> OffNodes(SystemConfigModel cfg) => cfg.Grab.Side switch
    {
        "up" => cfg.ExtraIpNodes.Concat(cfg.ExtraGrabNodes).ToList(),
        "down" => new() { cfg.ActiveIpNode, "GrabA" },
        _ => new(),
    };
    public void ApplySide(SystemConfigModel cfg)
    {
        var off = OffNodes(cfg);
        foreach (var n in off) { Suspended[n] = true; Maintenance[n] = SideReason; }
        foreach (var n in Maintenance.Where(m => m.Value == SideReason && !off.Contains(m.Key)).Select(m => m.Key).ToList())
        { Maintenance.TryRemove(n, out _); Suspended.TryRemove(n, out _); }
    }
    /// <summary>畫面連線燈：只用下組時看下組，其他情況照舊看主節點。</summary>
    public bool ShownIp => _cfg.Grab.Side == "down" ? ExtraIps.Count > 0 && ExtraIps.TrueForAll(e => e.Connected) : IsIpConnected;
    public bool ShownGrab => _cfg.Grab.Side == "down" ? ExtraGrabs.Count > 0 && ExtraGrabs.TrueForAll(e => e.Connected) : IsGrabConnected;

    /// <summary>所有 Grab（主 GrabA + 額外；略過暫停的），CF 取像命令用。</summary>
    public System.Collections.Generic.IEnumerable<(string Name, GrabClient Client)> AllGrabs()
    {
        if (!Suspended.ContainsKey("GrabA")) yield return ("GrabA", Grab);
        foreach (var e in ExtraGrabs) if (!Suspended.ContainsKey(e.Name)) yield return (e.Name, e.Client);
    }

    /// <summary>執行中加一個 Grab 節點（降級：改用一台 Grab 時，接上它另開的取像程式）。已存在 → 只取消暫停。</summary>
    public void AddGrabNode(string name)
    {
        Suspended.TryRemove(name, out _);
        if (name == "GrabA" || ExtraGrabs.Exists(e => e.Name == name) || _cts is null) return;
        var link = new GrabNodeLink { Name = name };
        ExtraGrabs.Add(link);
        var ct = _cts.Token;
        _ = Task.Run(() => HeartbeatLoop($"Grab({name})", link.Client,
            () => _cfg.Nodes.TryGetValue(name, out var n) ? n : null, v => link.Connected = v, ct, name));
    }

    /// <summary>執行中加一個 IP 節點（恢復雙 Spark 時用）。已存在 → 只取消暫停。</summary>
    public void AddIpNode(string name)
    {
        Suspended.TryRemove(name, out _);
        if (name == _cfg.ActiveIpNode || ExtraIps.Exists(e => e.Name == name) || _cts is null) return;
        var link = new IpNodeLink { Name = name };
        ExtraIps.Add(link);
        var ct = _cts.Token;
        _ = Task.Run(() => HeartbeatLoop($"IP({name})", link.Client,
            () => _cfg.Nodes.TryGetValue(name, out var n) ? n : null, v => link.Connected = v, ct, name));
    }
    public bool AllGrabsConnected => IsGrabConnected && ExtraGrabs.TrueForAll(e => e.Connected);

    /// <summary>節點是否連著（名稱 = Nodes 鍵；主 IP 用 ActiveIpNode、主 Grab 用 "GrabA"）。</summary>
    public bool IsNodeConnected(string name) =>
        name == _cfg.ActiveIpNode ? IsIpConnected :
        name == "GrabA" ? IsGrabConnected :
        ExtraIps.Find(e => e.Name == name)?.Connected ?? ExtraGrabs.Find(e => e.Name == name)?.Connected ?? false;

    /// <summary>即時事件（心跳執行緒觸發）：(節點名, 連上?)——只在狀態翻轉時。異常中心靠它在判定當下就通知，不等輪詢。</summary>
    public event Action<string, bool>? LinkChanged;
    /// <summary>單次心跳沒回應（還不判離線）：(節點名, 連續第幾次)。給即時紀錄用。</summary>
    public event Action<string, int>? HeartbeatMissed;

    [ObservableProperty] private bool isIpConnected;
    [ObservableProperty] private bool isGrabConnected;
    [ObservableProperty] private bool isUpstreamConnected;

    private CancellationTokenSource? _cts;
    private SystemConfigModel _cfg = new();
    private LogService? _log;

    public void SetUpstreamConnected(bool v) => IsUpstreamConnected = v;

    /// <summary>啟動背景心跳/重連迴圈（不 await；啟動不被連線狀態阻塞）。</summary>
    /// <summary>--assistant-demo（小助手示範錄影）設 true：不連 Grab / IP（不送心跳、不自動重送配方）。</summary>
    public static bool DisableForDemo;

    public void Start(SystemConfigModel cfg, LogService? log = null)
    {
        _cfg = cfg; _log = log;
        ApplySide(cfg);                       // 要在第一次連線之前：不然會先搶到另一台 Control 正在用的節點
        if (DisableForDemo) return;
        _cts = new CancellationTokenSource();
        var ct = _cts.Token;
        // IP（必接）
        _ = Task.Run(() => HeartbeatLoop("IP", Ip, () => _cfg.ActiveIp, v => IsIpConnected = v, ct, cfg.ActiveIpNode));
        foreach (var name in cfg.ExtraIpNodes)
        {
            if (string.IsNullOrWhiteSpace(name) || name == cfg.ActiveIpNode || ExtraIps.Exists(e => e.Name == name)) continue;
            var link = new IpNodeLink { Name = name };
            ExtraIps.Add(link);
            _ = Task.Run(() => HeartbeatLoop($"IP({name})", link.Client,
                () => _cfg.Nodes.TryGetValue(name, out var n) ? n : null, v => link.Connected = v, ct, name));
        }
        // Grab（Step 1 可能無 → 靜默重試；架構一致）
        _ = Task.Run(() => HeartbeatLoop("Grab", Grab,
            () => _cfg.Nodes.TryGetValue("GrabA", out var g) ? g : null, v => IsGrabConnected = v, ct, "GrabA"));
        foreach (var name in cfg.ExtraGrabNodes)
        {
            if (string.IsNullOrWhiteSpace(name) || name == "GrabA" || ExtraGrabs.Exists(e => e.Name == name)) continue;
            var link = new GrabNodeLink { Name = name };
            ExtraGrabs.Add(link);
            _ = Task.Run(() => HeartbeatLoop($"Grab({name})", link.Client,
                () => _cfg.Nodes.TryGetValue(name, out var n) ? n : null, v => link.Connected = v, ct, name));
        }
    }

    // 心跳容忍度（2026-07-30 依實測調整）。取捨：
    //   逾時太短/單次即斷 → 網路抖動就假斷線、log 洗版、連線反覆重建（實測手機熱點下每 4 秒一次）。
    //   逾時太長/門檻太高 → 真的斷線時偵測變慢。
    // 現值：5s 逾時 × 連續 2 次失敗 → 最慢約 12.5s 判定斷線，對狀態燈而言可接受。
    private TimeSpan _heartbeatTimeout   = TimeSpan.FromSeconds(5);
    private TimeSpan _connectTimeout     = TimeSpan.FromSeconds(4);
    private int      _maxConsecutiveFails = 2;
    private int      _beatIntervalMs      = 2500;
    // K2：命令佔用上限 = 該命令逾時 + BusyGrace；呼叫端指定無上限（Timeout.InfiniteTimeSpan，例如連線中）→ BusyCap。
    private TimeSpan _busyGrace           = TimeSpan.FromSeconds(5);
    private TimeSpan _busyCap             = TimeSpan.FromSeconds(30);

    /// <summary>命令佔用多久之後心跳算失敗（K2）。</summary>
    internal TimeSpan BusyLimit(TimeSpan cmdTimeout) =>
        cmdTimeout == Timeout.InfiniteTimeSpan || cmdTimeout <= TimeSpan.Zero ? _busyCap : cmdTimeout + _busyGrace;

    /// <summary>selftest 專用：把時間常數縮到毫秒級，讓門檻邏輯可在秒級自動化驗證。須在 Start() 前呼叫；生產路徑不用。</summary>
    internal void ConfigureForTest(TimeSpan heartbeatTimeout, TimeSpan connectTimeout,
                                   int maxConsecutiveFails, int beatIntervalMs,
                                   TimeSpan? busyGrace = null, TimeSpan? busyCap = null)
    {
        _heartbeatTimeout = heartbeatTimeout; _connectTimeout = connectTimeout;
        _maxConsecutiveFails = maxConsecutiveFails; _beatIntervalMs = beatIntervalMs;
        if (busyGrace is { } g) _busyGrace = g;
        if (busyCap is { } c) _busyCap = c;
    }

    /// <summary>探一下埠：連線被拒（主機在、程式沒在聽）→ true。逾時 / 連得上 → false（不確定，交給連續失敗門檻）。</summary>
    internal static async Task<bool> PortRefusedAsync(string host, int port)
    {
        try
        {
            using var tcp = new System.Net.Sockets.TcpClient();
            using var cts = new CancellationTokenSource(TimeSpan.FromMilliseconds(1500));
            await tcp.ConnectAsync(host, port, cts.Token);
            return false;
        }
        catch (System.Net.Sockets.SocketException ex) { return ex.SocketErrorCode == System.Net.Sockets.SocketError.ConnectionRefused; }
        catch { return false; }
    }

    private async Task HeartbeatLoop(string name, IHeartbeatClient client,
                                     Func<NodeConfig?> nodeOf, Action<bool> setStatus, CancellationToken ct,
                                     string nodeKey = "")
    {
        bool prev = false, everUp = false;
        int consecutiveFails = 0;
        // 逾時訊息用節點名（「IpSpark LIST_DEFECT_FOLDERS 逾時 15 秒」）
        if (client is ICommandBusyInfo named && !string.IsNullOrEmpty(nodeKey)) named.Node = nodeKey;
        while (!ct.IsCancellationRequested)
        {
            // 維護中（換版重啟 / 還原）：主動斷開，不重連、不翻離線卡（舊版 Grab / IP 有 Control 連著時 stop 會卡 90 秒）
            if (!string.IsNullOrEmpty(nodeKey) && Maintenance.TryGetValue(nodeKey, out var why))
            {
                if (client.IsConnected) client.Disconnect();
                if (prev) { _log?.Info($"{name} 維護中，暫停連線（{why}）"); prev = false; setStatus(false); }
                consecutiveFails = 0;
                try { await Task.Delay(_beatIntervalMs, ct); } catch { break; }
                continue;
            }
            bool ok = false;
            var node = nodeOf();
            if (node is not null)
            {
                // K2（2026-12-05）：命令進行中（送大圖 / 等 GPU / ARM）本來就不該再插一支 CHECK_HEALTH 排隊，故視為存活——
                // 但**佔用太久 = 對端卡住**：超過「該命令自己的逾時 + BusyGrace」（無上限的命令用 BusyCap）→ 本回合算失敗，
                // 照「連續 2 次才斷線」走；斷線時 Disconnect() 會關掉 socket，卡住的命令立刻丟例外、釋放命令鎖。
                bool stuck = false;
                string stuckWhat = "";
                if (client.IsBusy && client is ICommandBusyInfo bi)
                {
                    var limit = BusyLimit(bi.BusyTimeout);
                    var busyFor = bi.BusyFor;
                    if (busyFor > limit)
                    {
                        stuck = true;
                        stuckWhat = $"{bi.BusyCommand} 已佔用 {busyFor.TotalSeconds:0.#} 秒（上限 {limit.TotalSeconds:0.#} 秒）";
                    }
                }
                if (client.IsBusy && !stuck)
                {
                    ok = true;
                    consecutiveFails = 0;
                }
                else if (stuck)
                {
                    ++consecutiveFails;
                    if (prev) try { HeartbeatMissed?.Invoke(nodeKey, consecutiveFails); } catch { }
                    if (consecutiveFails == 1) _log?.Warn($"{name} 命令卡住：{stuckWhat}");
                    if (consecutiveFails >= _maxConsecutiveFails)
                    {
                        client.Disconnect();            // 關 socket → 卡住的命令丟例外、釋放鎖 → 下回合重連
                        ok = false;
                    }
                    else ok = prev;
                }
                else
                {
                    bool healthy = false;
                    try
                    {
                        if (!client.IsConnected)
                        {
                            using var cc = new CancellationTokenSource(_connectTimeout);
                            await client.ConnectAsync(node.Host, node.Port, cc.Token);
                        }
                        using var hb = new CancellationTokenSource(_heartbeatTimeout);
                        var resp = await client.CheckHealthAsync(hb.Token);
                        healthy = resp?["status"]?.GetValue<string>() == "OK";
                    }
                    catch { healthy = false; }

                    // ⚠️ 單次逾時**不可**直接斷線（2026-07-30 實測教訓）：
                    // 當時全系統跑在手機熱點上，到 Spark 有 12.5% 封包遺失、RTT 尖峰 987ms，
                    // 舊版 2s 逾時 + 單次失敗即 Disconnect() → 每 4 秒斷一次、log 洗版，
                    // 但 IP 程式其實一直好好的。網路抖動或 GC 停頓不該扯斷連線。
                    if (healthy) { consecutiveFails = 0; ok = true; }
                    else
                    {
                        ++consecutiveFails;
                        // 對方「明確」不在（程式關了 → 連線被拒）：不必等第 2 次，立刻判斷線。逾時（網路抖 / 主機沒回）照舊等第 2 次。
                        if (consecutiveFails < _maxConsecutiveFails && await PortRefusedAsync(node.Host, node.Port))
                            consecutiveFails = _maxConsecutiveFails;
                        if (prev) try { HeartbeatMissed?.Invoke(nodeKey, consecutiveFails); } catch { }
                        if (consecutiveFails >= _maxConsecutiveFails)
                        {
                            client.Disconnect();            // 關閉壞掉的 socket → 下回合重連
                            ok = false;
                        }
                        else
                        {
                            ok = prev;                      // 未達門檻 → 維持原狀態，不翻燈、不記 log
                        }
                    }
                }
            }

            // 只在狀態變化時記 log，避免洗版
            if (ok && !prev) { _log?.Info($"{name} {(everUp ? "已重新連線" : "已連線")} ({client.Host}:{client.Port})"); everUp = true; }
            else if (!ok && prev) { _log?.Error($"{name} 連線中斷（{client.Host}:{client.Port}）"); }

            bool changed = ok != prev;
            prev = ok;
            setStatus(ok);
            if (changed) try { LinkChanged?.Invoke(nodeKey, ok); } catch { }

            try { await Task.Delay(_beatIntervalMs, ct); } catch { break; }
        }
    }

    public void Dispose()
    {
        _cts?.Cancel();
        Ip.Dispose();
        foreach (var e in ExtraIps) e.Client.Dispose();
        Grab.Dispose();
        foreach (var e in ExtraGrabs) e.Client.Dispose();
    }
}
