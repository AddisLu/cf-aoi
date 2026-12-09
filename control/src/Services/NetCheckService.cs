using System;
using System.Collections.Generic;
using System.Linq;
using System.Net;
using System.Net.NetworkInformation;
using System.Net.Sockets;
using System.Text.Json.Nodes;
using System.Threading;
using System.Threading.Tasks;
using CfAoiControl.Controllers;

namespace CfAoiControl.Services;

// ============================================================================
// 網路健檢（2026-12-06；設計稿「CF-AOI 維運小助手」② 網路健檢）。
// 純規則、不靠大模型 → 斷網、生產中都能跑。分 6 層，上一層壞了下一層標 skip（不浪費時間、不誤導）：
//   1 本機網卡與控制網位址（169.254 = Windows 自動位址 = 沒設固定 IP）
//   2 設定檔裡的節點位址
//   3 ping 上下 Grab、上下 Spark（Spark 經 Grab 轉送 → Grab 不通時 Spark 標 skip）
//   4 TCP 8100 / 8200 / 8300（refused = 主機在、程式沒跑；逾時 = 防火牆或主機卡住）
//   5 本機 8787（上位機連線埠）有沒有在聽
//   6 經節點代理：ALLOW、相機網段、送圖路由、MTU、RDMA 網段（代理連不到 → skip）
// 每項：ok / warn / err / skip、實際值、應為值、一句怎麼修、（可自動修的）FixAction。最後一句「最可能原因」。
// 網段（docs/CLAUDE.md §2、tools/plant/plant.json）：控制網 192.168.10.0/24（Control = .1、上ip .11、下ip .12、
// 上Grab .21、下Grab .22，全部接控制網 1G 非管理型交換機 SW-CTRL，2026-12-09）；相機網上排 5.x、
// 下排 4.x，相機網卡另有 169.254.0.200/16；RDMA 上排 192.168.3.x、下排 192.168.17.x（6.x 是舊值）；Spark↔Spark 177 / 178。
// ============================================================================

public enum NetState { Ok, Warn, Err, Skip }

/// <summary>
/// 可以「幫我修」的動作（只由網路健檢 / 規則產生，大模型產生的文字一律不執行）。
/// Kind：netset（經代理 NETSET 試套用，2 分鐘內沒按保留自動還原）/ restart（經代理重啟服務）/ guide（只給教學步驟）。
/// </summary>
public sealed record FixAction(string Kind, string Title, string Agent, string AgentHost, int AgentPort,
                               JsonObject? Params, IReadOnlyList<string> Steps)
{
    public bool IsGuide => Kind == "guide";
    public static FixAction Guide(string title, params string[] steps) => new("guide", title, "", "", 0, null, steps);
}

public sealed record NetCheckItem(int Layer, string Key, string Name, NetState State, string Actual = "", string Expected = "",
                                  string Fix = "", string Cause = "", FixAction? Action = null, string Target = "")
{
    public string Mark => State switch { NetState.Ok => "✓", NetState.Warn => "!", NetState.Err => "✕", _ => "—" };
}

public sealed class NetCheckReport
{
    public List<NetCheckItem> Items { get; } = new();
    public string Verdict { get; set; } = "";
    public NetCheckItem? Primary { get; set; }
    public DateTime At { get; set; } = DateTime.Now;
    public string ControlAddr { get; set; } = "";
    public NetState ControlState { get; set; } = NetState.Ok;
    public NetState SwitchState { get; set; } = NetState.Ok;
    /// <summary>目標鍵 → 這台的總狀態（拓樸圖用；全部 skip = Skip）。</summary>
    public Dictionary<string, NetState> TargetStates { get; } = new();
    public bool HasError => Items.Any(i => i.State == NetState.Err);
    /// <summary>接線檢查（④；經 Grab 代理 PLANT）；沒查 / 沒資料 = null。</summary>
    public WiringReport? Wiring { get; set; }
    public bool AllOk => Items.All(i => i.State is NetState.Ok or NetState.Skip) && !Items.Any(i => i.State == NetState.Skip && i.Layer <= 4);
    public int Count(NetState s) => Items.Count(i => i.State == s);
    /// <summary>給問答當上下文的精簡文字（每項一行）。</summary>
    public string ToContext() =>
        $"網路健檢 {At:HH:mm:ss}：{Verdict}\n" + string.Join("\n", Items.Select(i =>
            $"[{i.State.ToString().ToLowerInvariant()}] L{i.Layer} {i.Name}" + (i.Actual != "" ? $" 實際={i.Actual}" : "") +
            (i.Expected != "" ? $" 應為={i.Expected}" : "") + (i.Fix != "" ? $" → {i.Fix}" : "")));
}

public sealed record LocalNic(string Name, bool Up, IReadOnlyList<string> Ipv4);   // Ipv4 = "a.b.c.d/nn"
public enum PortResult { Open, Refused, Timeout, Error }

/// <summary>要檢查的一台：Key = 節點名（GrabA / IpSpark2…）、Row = up / down。</summary>
public sealed record NetTarget(string Key, string Label, string Role, string Host, int Port, string Row,
                               string Agent = "", string AgentHost = "", int AgentPort = 0)
{
    public bool IsGrab => Role == "grab";
}

/// <summary>健檢用到的外部動作（測試換成假網卡 / 假 ping / 假代理）。</summary>
public sealed class NetCheckEnv
{
    public Func<IReadOnlyList<LocalNic>> Nics { get; init; } = RealNics;
    public Func<string, Task<(bool Ok, double Ms)>> Ping { get; init; } = RealPing;
    public Func<string, int, Task<PortResult>> Probe { get; init; } = RealProbe;
    public Func<int, bool> IsListening { get; init; } = RealListening;
    public Func<string, int, AgentClient> Agent { get; init; } = (h, p) => new AgentClient(h, p);
    public Func<bool> InProduction { get; init; } = () => false;

    public static IReadOnlyList<LocalNic> RealNics()
    {
        var list = new List<LocalNic>();
        foreach (var n in NetworkInterface.GetAllNetworkInterfaces())
        {
            if (n.NetworkInterfaceType == NetworkInterfaceType.Loopback) continue;
            var ips = new List<string>();
            try
            {
                foreach (var u in n.GetIPProperties().UnicastAddresses)
                    if (u.Address.AddressFamily == AddressFamily.InterNetwork)
                        ips.Add($"{u.Address}/{u.PrefixLength}");
            }
            catch { /* 某些虛擬網卡讀不到 → 當沒位址 */ }
            list.Add(new LocalNic(n.Name, n.OperationalStatus == OperationalStatus.Up, ips));
        }
        return list;
    }

    public static async Task<(bool, double)> RealPing(string host)
    {
        try
        {
            using var p = new Ping();
            for (int i = 0; i < 2; i++)
            {
                var r = await p.SendPingAsync(host, 1000);
                if (r.Status == IPStatus.Success) return (true, r.RoundtripTime);
            }
        }
        catch { /* 沒權限送 ICMP → 當不通，由埠測試判斷 */ }
        return (false, 0);
    }

    public static async Task<PortResult> RealProbe(string host, int port)
    {
        using var c = new TcpClient();
        using var cts = new CancellationTokenSource(1500);
        try { await c.ConnectAsync(host, port, cts.Token); return PortResult.Open; }
        catch (OperationCanceledException) { return PortResult.Timeout; }
        catch (SocketException ex) when (ex.SocketErrorCode == SocketError.ConnectionRefused) { return PortResult.Refused; }
        catch (SocketException ex) when (ex.SocketErrorCode == SocketError.TimedOut) { return PortResult.Timeout; }
        catch { return PortResult.Error; }
    }

    public static bool RealListening(int port)
    {
        try { return IPGlobalProperties.GetIPGlobalProperties().GetActiveTcpListeners().Any(e => e.Port == port); }
        catch { return false; }
    }
}

/// <summary>網段用途（裝機設定 ⓪ 網口、網路健檢共用）。</summary>
public static class NetPurpose
{
    public const string ControlNet = "192.168.10.";
    public static bool In(string ip, string prefix) => Bare(ip).StartsWith(prefix, StringComparison.Ordinal);
    public static string Bare(string cidr) => cidr.Split('/')[0].Trim();
    public static bool IsLinkLocal(string ip) => In(ip, "169.254.");
    public static bool IsRdmaUp(string ip) => In(ip, "192.168.3.");
    public static bool IsRdmaDown(string ip) => In(ip, "192.168.17.");
    public static bool IsRdmaOld(string ip) => In(ip, "192.168.6.");
    public static bool IsSparkLink(string ip) => In(ip, "192.168.177.") || In(ip, "192.168.178.");

    /// <summary>一張網卡的用途（依它的位址）。順序重要：相機網卡同時有 5.x 與 169.254.0.200 → 算相機。</summary>
    public static string Classify(IReadOnlyCollection<string> ips)
    {
        bool Any(Func<string, bool> f) => ips.Any(i => f(i));
        if (Any(i => In(i, ControlNet))) return "控制網";
        if (Any(IsRdmaUp) || Any(IsRdmaDown)) return "RDMA（Grab ↔ IP）";
        if (Any(IsRdmaOld)) return "RDMA（舊位址 6.x）";
        if (Any(i => In(i, "192.168.5."))) return "相機（上排）";
        if (Any(i => In(i, "192.168.4."))) return "相機（下排）";
        if (Any(IsSparkLink)) return "ip ↔ ip";
        if (ips.Count > 0 && ips.All(IsLinkLocal)) return "自動位址 169.254（沒設 IP）";
        if (ips.Count == 0) return "未設定";
        return "其他";
    }

    public static bool InSubnet(string ip, string cidr)
    {
        try
        {
            var a = IPAddress.Parse(Bare(ip)).GetAddressBytes();
            var parts = cidr.Split('/');
            var n = IPAddress.Parse(parts[0]).GetAddressBytes();
            int len = parts.Length > 1 ? int.Parse(parts[1]) : 32;
            for (int i = 0; i < 4; i++)
            {
                int bits = Math.Clamp(len - i * 8, 0, 8);
                int mask = bits == 0 ? 0 : (0xFF << (8 - bits)) & 0xFF;
                if ((a[i] & mask) != (n[i] & mask)) return false;
            }
            return true;
        }
        catch { return false; }
    }
}

/// <summary>
/// NETSET 試套用的安全規則（裝機設定 ⓪ 與「幫我修」共用）。
/// 改的正是 Control 連這台用的網卡：只改 MTU（位址不變）→ 連線還在，帶 allow_control_iface 試套用；
/// 改位址 → Control 一定連不回去按「保留」，120 秒後必定被還原 → 不送，改給提示 / 教學步驟。
/// </summary>
public static class NetSetPolicy
{
    public const string CutHint = "這張網卡是 Control 連這台用的：改位址後 Control 連不到它、按不到「保留」，120 秒後一定被還原。" +
                                  "請改用教學步驟在這台主機上改，或先換成同網段的位址讓 Control 能連回來。";

    public static (bool AllowControlIface, string BlockHint) Decide(bool wouldCutControl, bool ipChanged)
        => !wouldCutControl ? (false, "") : ipChanged ? (false, CutHint) : (true, "");

    public static IReadOnlyList<string> TeachSteps(string iface, string ipv4) => new[]
    {
        $"到這台主機的螢幕（或接鍵盤），開「設定 → 網路 → {iface}」",
        $"IPv4 改成手動：{ipv4}",
        "套用後回 Control 按「網路健檢」確認",
    };
}

public sealed class NetCheckOptions
{
    public string ControlIp { get; set; } = "192.168.10.1";
    public string ControlCidr { get; set; } = "192.168.10.0/24";
    public int UpstreamPort { get; set; } = 8787;
}

public sealed class NetCheckService
{
    private readonly NetCheckEnv _env;
    private readonly NetCheckOptions _opt;
    public NetCheckEnv Env => _env;
    public NetCheckService(NetCheckEnv? env = null, NetCheckOptions? opt = null)
    {
        _env = env ?? new NetCheckEnv();
        _opt = opt ?? new NetCheckOptions();
    }

    private const string SkipNote = "上一層壞了，先不測";

    /// <summary>設定檔 → 要檢查的節點：Grab（GrabA + ExtraGrabNodes）、IP（ActiveIpNode + ExtraIpNodes）；代理依 NodeAgents / 同主機位址。</summary>
    public static List<NetTarget> TargetsFrom(AppServices svc)
    {
        var cfg = svc.Config;
        var list = new List<NetTarget>();
        var grabs = new[] { "GrabA" }.Concat(cfg.ExtraGrabNodes).Where(cfg.Nodes.ContainsKey).Distinct().ToList();
        var ips = new[] { cfg.ActiveIpNode }.Concat(cfg.ExtraIpNodes).Where(n => n != "" && cfg.Nodes.ContainsKey(n)).Distinct().ToList();
        void Add(string node, string role, int idx)
        {
            var nc = cfg.Nodes[node];
            var row = idx == 0 ? "up" : "down";
            if (role == "ip" && (NetPurpose.IsRdmaDown(nc.Host) || NetPurpose.IsRdmaOld(nc.Host))) row = "down";
            if (role == "ip" && NetPurpose.IsRdmaUp(nc.Host)) row = "up";
            var label = svc.NodeLabels.TryGetValue(node, out var l) && l != "" ? Short(l)
                      : $"{(row == "up" ? "上" : "下")}{(role == "grab" ? "Grab" : "ip")}";
            var ag = svc.NodeAgents.TryGetValue(node, out var an) ? cfg.Agents.FirstOrDefault(a => a.Name == an) : null;
            ag ??= cfg.Agents.FirstOrDefault(a => a.Host == nc.Host);
            list.Add(new NetTarget(node, label, role, nc.Host, nc.Port, row, ag?.Name ?? "", ag?.Host ?? "", ag?.Port ?? 0));
        }
        for (int i = 0; i < grabs.Count; i++) Add(grabs[i], "grab", i);
        for (int i = 0; i < ips.Count; i++) Add(ips[i], "ip", i);
        return list;
    }

    /// <summary>「上排 Grab」→「上 Grab」、「下排 IP（spark-03）」→「下 Spark」（拓樸圖字少）。</summary>
    private static string Short(string label)
    {
        var row = label.StartsWith("下") ? "下" : label.StartsWith("上") ? "上" : "";
        if (row == "") return label;
        return $"{row}{(label.Contains("Grab") ? "Grab" : "ip")}";
    }

    public async Task<NetCheckReport> RunAsync(IReadOnlyList<NetTarget> targets, CancellationToken ct = default)
    {
        var rep = new NetCheckReport();
        // ── 1 本機網卡 ─────────────────────────────
        bool localOk = CheckLocal(rep);
        // ── 2 設定檔 ───────────────────────────────
        var cfgOk = CheckConfig(rep, targets);
        // ── 5 本機 8787（本機項目，不受網路影響）───────
        bool listening = _env.IsListening(_opt.UpstreamPort);
        rep.Items.Add(new NetCheckItem(5, "listen", $"上位機埠 {_opt.UpstreamPort}", listening ? NetState.Ok : NetState.Err,
            listening ? "在聽" : "沒在聽", "在聽",
            listening ? "" : "重開 Control；仍不行 → 8787 被別的程式佔用，關掉那個程式",
            listening ? "" : "上位機連線埠沒在聽 → 上位機連不進來"));

        // ── 3 / 4 / 6 每台 ─────────────────────────
        var reach = new Dictionary<string, bool>();
        var grabsFirst = targets.OrderBy(t => t.IsGrab ? 0 : 1).ToList();
        var perTarget = new Dictionary<string, List<NetCheckItem>>();
        foreach (var t in grabsFirst) perTarget[t.Key] = new List<NetCheckItem>();

        // Grab 先（Spark 經 Grab 轉送，要看 Grab 通不通）
        await Task.WhenAll(grabsFirst.Where(t => t.IsGrab).Select(t => CheckTargetAsync(t, localOk, cfgOk, reach, perTarget[t.Key], targets, ct)));
        await Task.WhenAll(grabsFirst.Where(t => !t.IsGrab).Select(t => CheckTargetAsync(t, localOk, cfgOk, reach, perTarget[t.Key], targets, ct)));
        foreach (var t in grabsFirst) rep.Items.AddRange(perTarget[t.Key]);
        // ── 6 接線（④）：找第一台代理有放行的 Grab，經 PLANT check_wiring ──
        var wg = targets.FirstOrDefault(t => t.IsGrab && t.AgentPort > 0 &&
                                             rep.Items.Any(i => i.Key == $"allow:{t.Key}" && i.State == NetState.Ok));
        if (wg is not null) rep.Items.Add(await CheckWiringAsync(wg, rep, ct));
        else if (targets.Any(t => t.IsGrab))
            rep.Items.Add(new NetCheckItem(6, "wiring", "接線", NetState.Skip, "", "", "Grab 代理連不到，先不測"));
        rep.Items.Sort((a, b) => a.Layer.CompareTo(b.Layer));   // 穩定排序：同層維持 Grab → Spark

        // ── 拓樸狀態 ──────────────────────────────
        foreach (var t in targets)
        {
            var its = rep.Items.Where(i => i.Target == t.Key && i.Layer >= 3).ToList();
            rep.TargetStates[t.Key] = its.Count == 0 || its.All(i => i.State == NetState.Skip) ? NetState.Skip
                : its.Any(i => i.State == NetState.Err) ? NetState.Err
                : its.Any(i => i.State == NetState.Warn) ? NetState.Warn : NetState.Ok;
        }
        bool allDown = localOk && targets.Count > 0 && targets.All(t => reach.TryGetValue(t.Key, out var r) && !r);
        rep.SwitchState = !localOk ? NetState.Skip : allDown ? NetState.Err : NetState.Ok;

        // ── 最可能原因 ────────────────────────────
        if (allDown)
        {
            rep.Verdict = "全部主機都不通 → 控制網交換機沒電，或 Control 到控制網交換機的網路線、Control 網卡";
            rep.Primary = rep.Items.FirstOrDefault(i => i.Layer == 3 && i.State == NetState.Err);
        }
        else
        {
            rep.Primary = rep.Items.FirstOrDefault(i => i.State == NetState.Err) ?? rep.Items.FirstOrDefault(i => i.State == NetState.Warn);
            rep.Verdict = rep.Primary is null ? "網路正常"
                        : rep.Primary.State == NetState.Warn ? $"可以生產，但{rep.Primary.Cause}" : rep.Primary.Cause;
        }
        return rep;
    }

    // ── 1 ──────────────────────────────────────────────
    private bool CheckLocal(NetCheckReport rep)
    {
        IReadOnlyList<LocalNic> nics;
        try { nics = _env.Nics(); }
        catch (Exception ex)
        {
            rep.Items.Add(new NetCheckItem(1, "nic", "本機網卡", NetState.Err, $"讀不到（{ex.Message}）", _opt.ControlIp,
                "重開 Control", "讀不到本機網卡"));
            rep.ControlState = NetState.Err;
            return false;
        }
        var guide = FixAction.Guide("設定 Control 電腦的位址",
            "開「設定 → 網路和網際網路 → 乙太網路 → 編輯 IP」",
            $"IPv4 手動：{_opt.ControlIp}，子網路遮罩 255.255.255.0（閘道留空）",
            "儲存後回小助手按「網路健檢」");
        var ctrl = nics.Where(n => n.Ipv4.Any(i => NetPurpose.InSubnet(i, _opt.ControlCidr))).ToList();
        if (ctrl.Count == 0)
        {
            var apipa = nics.FirstOrDefault(n => n.Up && n.Ipv4.Any(NetPurpose.IsLinkLocal));
            var up = nics.Where(n => n.Up && n.Ipv4.Count > 0).ToList();
            NetCheckItem item;
            if (apipa is not null)
            {
                var ip = NetPurpose.Bare(apipa.Ipv4.First(NetPurpose.IsLinkLocal));
                rep.ControlAddr = ip;
                item = new NetCheckItem(1, "nic", "本機網卡", NetState.Err, ip, _opt.ControlIp,
                    $"169.254 是 Windows 自動位址 = 這張網卡沒設固定 IP → 設成 {_opt.ControlIp}",
                    "Control 電腦網路沒設好", guide);
            }
            else if (up.Count == 0)
            {
                rep.ControlAddr = "沒有連線";
                item = new NetCheckItem(1, "nic", "本機網卡", NetState.Err, "沒有連線", _opt.ControlIp,
                    "網路線沒接好：重插 Control 後面的控制網路線，看網卡燈有沒有亮", "Control 的網路線沒接好",
                    FixAction.Guide("接好網路線", "重插 Control 後面的控制網路線", "看網卡燈有沒有亮", "回小助手按「網路健檢」"));
            }
            else
            {
                var ip = NetPurpose.Bare(up[0].Ipv4[0]);
                rep.ControlAddr = ip;
                item = new NetCheckItem(1, "nic", "本機網卡", NetState.Err, ip, _opt.ControlIp,
                    $"沒有網卡在控制網 {_opt.ControlCidr} → 把接控制網的網卡設成 {_opt.ControlIp}",
                    "Control 電腦網路沒設好", guide);
            }
            rep.Items.Add(item);
            rep.ControlState = NetState.Err;
            return false;
        }
        var nic = ctrl[0];
        var cip = NetPurpose.Bare(nic.Ipv4.First(i => NetPurpose.InSubnet(i, _opt.ControlCidr)));
        rep.ControlAddr = cip;
        if (!nic.Up)
        {
            rep.Items.Add(new NetCheckItem(1, "nic", "本機網卡", NetState.Err, $"{cip}（沒接線）", _opt.ControlIp,
                "網路線沒接好：重插控制網路線", "Control 的網路線沒接好",
                FixAction.Guide("接好網路線", "重插 Control 後面的控制網路線", "看網卡燈有沒有亮", "回小助手按「網路健檢」")));
            rep.ControlState = NetState.Err;
            return false;
        }
        bool exact = cip == _opt.ControlIp;
        rep.Items.Add(new NetCheckItem(1, "nic", "本機網卡", exact ? NetState.Ok : NetState.Warn, cip, _opt.ControlIp,
            exact ? "" : $"能用，但約定 Control = {_opt.ControlIp}（各主機的設定以它為準）",
            exact ? "" : $"Control 位址不是約定的 {_opt.ControlIp}", exact ? null : guide));
        rep.ControlState = exact ? NetState.Ok : NetState.Warn;
        if (ctrl.Count > 1)
        {
            rep.Items.Add(new NetCheckItem(1, "dup", "IP 衝突", NetState.Warn, string.Join("、", ctrl.Select(n => n.Name)), "只有一張",
                "兩張網卡都在控制網 → 拔掉或停用其中一張", "兩張網卡同網段，連線會亂走"));
        }
        else rep.Items.Add(new NetCheckItem(1, "dup", "IP 衝突", NetState.Ok, "無", "無"));
        var stray = nics.Where(n => n != nic && n.Ipv4.Count > 0 && n.Ipv4.All(NetPurpose.IsLinkLocal)).ToList();
        if (stray.Count > 0)
            rep.Items.Add(new NetCheckItem(1, "apipa", "其他網卡 169.254", NetState.Ok,
                string.Join("、", stray.Select(n => $"{n.Name} {NetPurpose.Bare(n.Ipv4[0])}")), "不影響",
                "沒接線 / 不用的網卡拿到 Windows 自動位址，不影響控制網"));
        return true;
    }

    // ── 2 ──────────────────────────────────────────────
    private Dictionary<string, bool> CheckConfig(NetCheckReport rep, IReadOnlyList<NetTarget> targets)
    {
        var ok = new Dictionary<string, bool>();
        if (targets.Count == 0)
        {
            rep.Items.Add(new NetCheckItem(2, "cfg", "設定檔", NetState.Err, "沒有節點", "上下 Grab、上下 ip",
                "appsettings.json 的 Nodes 沒有 Grab / IP → 找工程師補設定", "設定檔沒有任何節點"));
            return ok;
        }
        foreach (var t in targets)
        {
            string actual = $"{t.Host}:{t.Port}";
            NetCheckItem it;
            int expPort = t.IsGrab ? 8100 : 8200;
            if (string.IsNullOrWhiteSpace(t.Host))
                it = new NetCheckItem(2, $"cfg:{t.Key}", $"設定檔：{t.Label}", NetState.Err, "空白", t.IsGrab ? "192.168.10.x" : "192.168.3.x / 17.x",
                    "appsettings.json Nodes 補上位址", $"設定檔沒有 {t.Label} 的位址", Target: t.Key);
            else if (NetPurpose.IsRdmaOld(t.Host))
                it = new NetCheckItem(2, $"cfg:{t.Key}", $"設定檔：{t.Label}", NetState.Err, actual, t.Host.Replace("192.168.6.", "192.168.17.") + $":{t.Port}",
                    "下排 RDMA 已改 192.168.17.x：設定檔還是舊的 6.x → 改 appsettings.json Nodes", $"設定檔 {t.Label} 還是舊位址 6.x", Target: t.Key);
            else if (t.IsGrab && IPAddress.TryParse(t.Host, out _) && !NetPurpose.In(t.Host, NetPurpose.ControlNet))
                it = new NetCheckItem(2, $"cfg:{t.Key}", $"設定檔：{t.Label}", NetState.Warn, actual, "192.168.10.x:8100",
                    "Grab 應走控制網 192.168.10.x", $"設定檔 {t.Label} 不在控制網", Target: t.Key);
            else if (t.Port != expPort)
                it = new NetCheckItem(2, $"cfg:{t.Key}", $"設定檔：{t.Label}", NetState.Warn, actual, $"{t.Host}:{expPort}",
                    $"程式埠應為 {expPort}", $"設定檔 {t.Label} 的埠不是 {expPort}", Target: t.Key);
            else
                it = new NetCheckItem(2, $"cfg:{t.Key}", $"設定檔：{t.Label}", NetState.Ok, actual, actual, Target: t.Key);
            if (it.State == NetState.Ok && t.AgentPort == 0)
                it = it with { State = NetState.Warn, Expected = "有節點代理", Fix = "appsettings.json Agents 補這台的代理（8300）", Cause = $"{t.Label} 沒設節點代理，無法深入檢查" };
            rep.Items.Add(it);
            ok[t.Key] = it.State != NetState.Err;
        }
        return ok;
    }

    // ── 3 / 4 / 6 ──────────────────────────────────────
    private async Task CheckTargetAsync(NetTarget t, bool localOk, Dictionary<string, bool> cfgOk, Dictionary<string, bool> reach,
                                        List<NetCheckItem> outp, IReadOnlyList<NetTarget> all, CancellationToken ct)
    {
        string agentHost = t.AgentHost != "" ? t.AgentHost : t.Host;
        int agentPort = t.AgentPort > 0 ? t.AgentPort : 8300;
        void Skip(int layer, string name, string why) => outp.Add(new NetCheckItem(layer, $"{layer}:{t.Key}:{name}", name, NetState.Skip, "", "", why, Target: t.Key));
        void SkipAll(string why)
        {
            Skip(3, $"ping {t.Label}", why);
            Skip(4, $"{t.Label} {t.Port}", why);
            Skip(4, $"{t.Label} 代理 {agentPort}", why);
            Skip(6, $"{t.Label} 經代理檢查", why);
        }
        if (!localOk) { SkipAll(SkipNote); return; }
        if (!cfgOk.TryGetValue(t.Key, out var c) || !c) { SkipAll("設定檔有錯，先不測"); return; }
        // Spark 經 Grab 轉送：同排 Grab 不通 → 先不測
        if (!t.IsGrab && !NetPurpose.In(t.Host, NetPurpose.ControlNet))
        {
            var g = all.FirstOrDefault(x => x.IsGrab && x.Row == t.Row) ?? all.FirstOrDefault(x => x.IsGrab);
            if (g is not null && reach.TryGetValue(g.Key, out var gr) && !gr) { SkipAll($"經 {g.Label} 轉送，{g.Label} 不通先不測"); lock (reach) reach[t.Key] = false; return; }
        }

        // ── 3 ping ──
        var (pingOk, ms) = await _env.Ping(t.Host);
        PortResult? agentProbe = null;
        if (!pingOk)
        {
            agentProbe = await _env.Probe(agentHost, agentPort);       // 擋 ICMP 的主機：埠連得上就算通
            if (agentProbe == PortResult.Open)
                outp.Add(new NetCheckItem(3, $"ping:{t.Key}", $"ping {t.Label}", NetState.Ok, "ping 不通、埠通", "通", "對方擋 ICMP，視為正常", Target: t.Key));
            else
            {
                var viaGrab = !t.IsGrab && !NetPurpose.In(t.Host, NetPurpose.ControlNet);
                outp.Add(new NetCheckItem(3, $"ping:{t.Key}", $"ping {t.Label}", NetState.Err, $"{t.Host} 不通", "通",
                    viaGrab ? "Control → ip 要經 Grab 轉送：查 Grab 的轉送與 ip 的回程路由（192.168.10.0/24 經 Grab）"
                            : "看這台的電源燈、控制網路線兩端燈號；重插或換線",
                    viaGrab ? $"{t.Label} 不通 → Grab 轉送或 ip 回程路由" : $"{t.Label} 不通 → 主機沒開或網路線鬆了",
                    viaGrab ? FixAction.Guide("檢查 ip 轉送路由", "系統狀態看 Grab 是否綠燈", "請工程師檢查 Grab 的轉送與 ip 回程路由") :
                              FixAction.Guide("檢查主機與網路線", "看主機電源燈；沒亮 → 開機", "看網路線兩端燈號 → 重插或換線", "回小助手按「網路健檢」"),
                    t.Key));
                lock (reach) reach[t.Key] = false;
                Skip(4, $"{t.Label} {t.Port}", SkipNote);
                Skip(4, $"{t.Label} 代理 {agentPort}", SkipNote);
                Skip(6, $"{t.Label} 經代理檢查", SkipNote);
                return;
            }
        }
        else outp.Add(new NetCheckItem(3, $"ping:{t.Key}", $"ping {t.Label}", NetState.Ok, $"{ms:0} ms", "通", Target: t.Key));
        lock (reach) reach[t.Key] = true;

        // ── 4 TCP ──
        var progT = _env.Probe(t.Host, t.Port);
        var agT = agentProbe is { } ap ? Task.FromResult(ap) : _env.Probe(agentHost, agentPort);
        await Task.WhenAll(progT, agT);
        string unit = t.IsGrab ? "cfaoi-grab" : "cfaoi-ip-production";
        bool agentOpen = agT.Result == PortResult.Open;
        FixAction? restart = agentOpen && t.Agent != ""
            ? new FixAction("restart", $"重新啟動 {t.Label} 程式", t.Agent, agentHost, agentPort, new JsonObject { ["unit"] = unit }, Array.Empty<string>())
            : null;
        outp.Add(PortItem(t, t.Port, progT.Result, t.IsGrab ? "取像程式" : "檢測程式", restart ?? FixAction.Guide($"重新啟動 {t.Label} 程式", "到系統狀態按這台的「重新啟動」")));
        outp.Add(PortItem(t, agentPort, agT.Result, "節點代理",
            FixAction.Guide("啟動節點代理", "到這台主機執行 systemctl start cfaoi-agent（或重新開機）", "回小助手按「網路健檢」"), agent: true));
        if (!agentOpen) { Skip(6, $"{t.Label} 經代理檢查", "代理連不到，先不測"); return; }
        if (t.AgentPort == 0) { Skip(6, $"{t.Label} 經代理檢查", "沒設節點代理"); return; }

        // ── 6 經代理 ──
        var a = _env.Agent(agentHost, agentPort);
        try { await a.StatusAsync(ct); }
        catch (AgentException ex) when (ex.Kind == AgentErrorKind.Closed)
        {
            outp.Add(new NetCheckItem(6, $"allow:{t.Key}", $"{t.Label} 代理放行", NetState.Err, "連上就被斷線", $"放行 {_opt.ControlCidr}",
                $"可能 ALLOW 沒放行本機（{_opt.ControlIp}）→ 這台代理的 ALLOW 加上 {_opt.ControlCidr}",
                $"{t.Label} 的代理沒放行本機（ALLOW）",
                FixAction.Guide("放行 Control", $"到這台主機改代理設定 ALLOW，加上 {_opt.ControlCidr}", "重啟代理：systemctl restart cfaoi-agent", "回小助手按「網路健檢」"), t.Key));
            return;
        }
        catch (Exception ex)
        {
            outp.Add(new NetCheckItem(6, $"allow:{t.Key}", $"{t.Label} 代理", NetState.Warn, ex.Message, "有回應", "代理沒正常回應 → 稍後重試", $"{t.Label} 代理沒正常回應", Target: t.Key));
            return;
        }
        outp.Add(new NetCheckItem(6, $"allow:{t.Key}", $"{t.Label} 代理放行", NetState.Ok, "有回應", "有回應", Target: t.Key));

        try
        {
            var ni = await a.NetInfoAsync(ct);
            var ifs = (ni?["interfaces"] as JsonArray ?? new JsonArray()).OfType<JsonObject>()
                .Select(o => (Name: (string?)o["name"] ?? "", Mtu: (int?)o["mtu"] ?? 0,
                              Ips: (o["ipv4"] as JsonArray ?? new JsonArray()).Select(x => (string?)x ?? "").Where(x => x != "").ToList()))
                .ToList();
            CheckRdma(t, ifs, agentHost, agentPort, outp);
            CheckMtu(t, ifs, agentHost, agentPort, outp);
            if (t.IsGrab) CheckCamNic(t, ifs, outp);
        }
        catch (Exception ex)
        {
            outp.Add(new NetCheckItem(6, $"netinfo:{t.Key}", $"{t.Label} 網卡", NetState.Warn, ex.Message, "讀得到", "代理版本較舊？更新節點代理", $"{t.Label} 讀不到網卡資訊", Target: t.Key));
        }
        if (!t.IsGrab) return;
        await CheckRoutesAsync(t, a, outp, ct);
        await CheckCamNetAsync(t, a, outp, ct);
    }

    public static FixAction WiringFix(string agentHost, int agentPort) =>
        new("wiring", "看接線", "", agentHost, agentPort, null, new[] { "開「接線檢查」：自動設定好，或照圖把線改回" });

    private async Task<NetCheckItem> CheckWiringAsync(NetTarget g, NetCheckReport rep, CancellationToken ct)
    {
        string ah = g.AgentHost != "" ? g.AgentHost : g.Host;
        try
        {
            var d = await _env.Agent(ah, g.AgentPort).PlantAsync("check_wiring", ct: ct);
            var w = WiringReport.Parse(d);
            if (w is null) return new NetCheckItem(6, "wiring", "接線", NetState.Skip, "", "", "沒有接線資料（plantctl 版本較舊？）");
            w.AgentHost = ah; w.AgentPort = g.AgentPort;
            rep.Wiring = w;
            if (w.HasMismatch)
            {
                // 相機以區為準（5945 右邊整排「1G 隨便插」）：「CCD12 插在左邊小孔 → 改插右邊小孔任一空孔」
                var what = w.Swapped ? "100G 線對調了" : w.BadCameras.FirstOrDefault() is { } c ? $"{c.WrongText} → {c.FixText}"
                         : w.Summary != "" ? w.Summary : "接線不一致";
                var first = w.BadCameras.FirstOrDefault();
                return new NetCheckItem(6, "wiring", "接線", NetState.Err,
                    w.Swapped ? w.SwapText : first is not null ? first.WrongText : w.Summary,
                    w.Swapped ? "上Grab ↔ 上ip、下Grab ↔ 下ip" : first is not null ? first.FixText : "一致",
                    "開接線檢查：按「自動設定好」，或「教我把線改回」", $"接線不一致：{what}", WiringFix(ah, g.AgentPort), g.Key);
            }
            if (w.Changes.Count > 0)
                return new NetCheckItem(6, "wiring", "接線", NetState.Warn, w.Changes[0].Text, "設定好",
                    "開接線檢查按「設定新相機」", w.Changes[0].Text, WiringFix(ah, g.AgentPort), g.Key);
            // 同區換孔不算錯：照樣綠，只把「CCD05 在右邊換了孔」帶出來
            var moved = string.Join("、", w.MovedCameras.Select(m => m.Note != "" ? m.Note : $"{m.Ccd} 在{m.ZoneExpected}換了孔"));
            return new NetCheckItem(6, "wiring", "接線", NetState.Ok, moved != "" ? $"一致（{moved}，不用處理）" : "一致", "一致", Target: g.Key);
        }
        catch (Exception ex)
        {
            return new NetCheckItem(6, "wiring", "接線", ex.Message.Contains("plantctl") || ex.Message.Contains("PLANT") ? NetState.Skip : NetState.Warn,
                ex.Message, "查得到", "更新 Grab 的 tools/plant 與節點代理", "接線查不到", Target: g.Key);
        }
    }

    private NetCheckItem PortItem(NetTarget t, int port, PortResult r, string what, FixAction fix, bool agent = false)
    {
        string name = agent ? $"{t.Label} 代理 {port}" : $"{t.Label} {port}";
        string key = $"port:{t.Key}:{port}";
        return r switch
        {
            PortResult.Open => new NetCheckItem(4, key, name, NetState.Ok, "連得上", "連得上", Target: t.Key),
            PortResult.Refused => new NetCheckItem(4, key, name, NetState.Err, "被拒絕（refused）", "連得上",
                $"主機在，但{what}沒在跑 → 重新啟動", $"{t.Label} 的{what}沒在跑", fix, t.Key),
            PortResult.Timeout => new NetCheckItem(4, key, name, NetState.Err, "逾時", "連得上",
                "主機有回 ping 但埠沒回應 → 防火牆擋住，或主機卡住（等 1 分鐘再測）", $"{t.Label} {port} 被擋（防火牆）或主機卡住",
                FixAction.Guide("排除埠被擋", "等 1 分鐘再按「網路健檢」", "仍逾時 → 到系統狀態重新開機這台", "還是不行 → 請工程師檢查防火牆"), t.Key),
            _ => new NetCheckItem(4, key, name, NetState.Err, "連不上", "連得上", "看這台的網路線與電源", $"{t.Label} {port} 連不上", Target: t.Key),
        };
    }

    private static string RdmaExpect(NetTarget t) => t.Row == "down" ? "192.168.17.x" : "192.168.3.x";

    private void CheckRdma(NetTarget t, List<(string Name, int Mtu, List<string> Ips)> ifs, string ah, int ap, List<NetCheckItem> outp)
    {
        Func<string, bool> want = t.Row == "down" ? NetPurpose.IsRdmaDown : NetPurpose.IsRdmaUp;
        var good = ifs.FirstOrDefault(i => i.Ips.Any(want));
        var old = ifs.FirstOrDefault(i => i.Ips.Any(NetPurpose.IsRdmaOld));
        if (good.Name is not null)
        {
            outp.Add(new NetCheckItem(6, $"rdma:{t.Key}", $"{t.Label} RDMA 網段", NetState.Ok, $"{good.Name} {NetPurpose.Bare(good.Ips.First(want))}", RdmaExpect(t), Target: t.Key));
            return;
        }
        if (old.Name is not null)
        {
            var cur = old.Ips.First(NetPurpose.IsRdmaOld);
            var neu = cur.Replace("192.168.6.", "192.168.17.");
            var newList = new JsonArray(old.Ips.Select(i => (JsonNode)(i == cur ? neu : i)).ToArray());
            outp.Add(new NetCheckItem(6, $"rdma:{t.Key}", $"{t.Label} RDMA 網段", NetState.Err, $"{old.Name} {cur}", neu,
                "下排 RDMA 已改 192.168.17.x（6.x 撞模組相機）→ 改位址，對端也要一起改", $"{t.Label} RDMA 還是舊位址 6.x",
                new FixAction("netset", $"{t.Label} {old.Name} 改成 {neu}", t.Agent, ah, ap,
                    new JsonObject { ["iface"] = old.Name, ["ipv4"] = newList }, NetSetPolicy.TeachSteps(old.Name, neu)), t.Key));
            return;
        }
        outp.Add(new NetCheckItem(6, $"rdma:{t.Key}", $"{t.Label} RDMA 網段", NetState.Err, "沒有", RdmaExpect(t),
            $"RDMA 網卡沒有 {RdmaExpect(t)} 位址 → 請工程師設定", $"{t.Label} 沒有 RDMA 位址",
            FixAction.Guide("設定 RDMA 位址", $"請工程師在這台設定 RDMA 網卡 {RdmaExpect(t)}"), t.Key));
    }

    private void CheckMtu(NetTarget t, List<(string Name, int Mtu, List<string> Ips)> ifs, string ah, int ap, List<NetCheckItem> outp)
    {
        var need = ifs.Where(i => i.Ips.Any(x => NetPurpose.IsRdmaUp(x) || NetPurpose.IsRdmaDown(x) || NetPurpose.IsRdmaOld(x)
                                                || NetPurpose.In(x, "192.168.5.") || NetPurpose.In(x, "192.168.4.")))
                      .ToList();
        var bad = need.Where(i => i.Mtu > 0 && i.Mtu < 9000).ToList();
        if (need.Count == 0) return;
        if (bad.Count == 0)
        {
            outp.Add(new NetCheckItem(6, $"mtu:{t.Key}", $"{t.Label} MTU", NetState.Ok, string.Join("、", need.Select(i => $"{i.Name} {i.Mtu}")), "9000", Target: t.Key));
            return;
        }
        var b = bad[0];
        outp.Add(new NetCheckItem(6, $"mtu:{t.Key}", $"{t.Label} MTU", NetState.Err, $"{b.Name} {b.Mtu}", "9000",
            "相機 / RDMA 網卡 MTU 要 9000，不然大封包被丟（影像傳不過去）→ 改回 9000", $"{t.Label} {b.Name} MTU {b.Mtu}（應 9000）",
            new FixAction("netset", $"{t.Label} {b.Name} MTU 改回 9000", t.Agent, ah, ap,
                new JsonObject { ["iface"] = b.Name, ["mtu"] = 9000 }, NetSetPolicy.TeachSteps(b.Name, "MTU 9000")), t.Key));
    }

    private static void CheckCamNic(NetTarget t, List<(string Name, int Mtu, List<string> Ips)> ifs, List<NetCheckItem> outp)
    {
        var prefix = t.Row == "down" ? "192.168.4." : "192.168.5.";
        var cam = ifs.FirstOrDefault(i => i.Ips.Any(x => NetPurpose.In(x, prefix)));
        if (cam.Name is null)
        {
            outp.Add(new NetCheckItem(6, $"camnic:{t.Key}", $"{t.Label} 相機網段", NetState.Err, "沒有", prefix + "x",
                $"相機網卡沒有 {prefix}x 位址 → 請工程師設定", $"{t.Label} 相機網卡沒設好",
                FixAction.Guide("設定相機網卡", $"請工程師在這台設定相機網卡 {prefix}x 與 169.254.0.200/16"), t.Key));
            return;
        }
        bool ll = cam.Ips.Any(NetPurpose.IsLinkLocal);
        outp.Add(new NetCheckItem(6, $"camnic:{t.Key}", $"{t.Label} 相機網段", ll ? NetState.Ok : NetState.Warn,
            $"{cam.Name} {string.Join(" ", cam.Ips)}", $"{prefix}x + 169.254.0.200/16",
            ll ? "169.254.0.200 是相機網卡的第二位址（相機斷電後回到自動位址時用），正常"
               : "相機網卡少了 169.254.0.200/16 → 相機掉回自動位址時找不到",
            ll ? "" : $"{t.Label} 相機網卡少了 169.254 第二位址", Target: t.Key));
    }

    private async Task CheckRoutesAsync(NetTarget t, AgentClient a, List<NetCheckItem> outp, CancellationToken ct)
    {
        try
        {
            var r = await a.RoutesGetAsync(ct);
            var map = r?["map"];
            bool uses = (bool?)r?["grab_uses_file"] ?? false;
            if (map is null)
            {
                outp.Add(new NetCheckItem(6, $"routes:{t.Key}", $"{t.Label} 送圖路由", NetState.Warn, "沒有路由檔", "有",
                    "裝機設定 ② 按「套用」寫送圖路由", $"{t.Label} 沒有送圖路由檔", Target: t.Key));
                return;
            }
            var dests = new List<string>();
            void Walk(JsonNode? n)
            {
                switch (n)
                {
                    case JsonValue v when v.TryGetValue<string>(out var s) && s.Contains(':'): dests.Add(s); break;
                    case JsonObject o: foreach (var kv in o) { if (!kv.Key.StartsWith("_")) { if (kv.Key.Contains(':')) dests.Add(kv.Key); Walk(kv.Value); } } break;
                    case JsonArray ar: foreach (var x in ar) Walk(x); break;
                }
            }
            Walk(map);
            var old = dests.FirstOrDefault(d => NetPurpose.IsRdmaOld(d.Split(':')[0]));
            if (old is not null)
                outp.Add(new NetCheckItem(6, $"routes:{t.Key}", $"{t.Label} 送圖路由", NetState.Err, old, old.Replace("192.168.6.", "192.168.17."),
                    "送圖路由還指向舊的 6.x → 裝機設定 ② 重新「套用」", $"{t.Label} 送圖路由還是舊位址 6.x",
                    FixAction.Guide("重寫送圖路由", "開裝機設定 ② 運算分配", "按「套用」", "重啟這台 Grab 後生效"), t.Key));
            else if (!uses)
                outp.Add(new NetCheckItem(6, $"routes:{t.Key}", $"{t.Label} 送圖路由", NetState.Warn, "Grab 沒讀路由檔", "有讀",
                    "Grab 啟動沒帶 --rdma-dest-map → 路由檔不會生效，請工程師補啟動參數", $"{t.Label} 的路由檔不會生效", Target: t.Key));
            else
                outp.Add(new NetCheckItem(6, $"routes:{t.Key}", $"{t.Label} 送圖路由", NetState.Ok, $"{dests.Distinct().Count()} 個目的地", "有", Target: t.Key));
        }
        catch (Exception ex)
        {
            outp.Add(new NetCheckItem(6, $"routes:{t.Key}", $"{t.Label} 送圖路由", NetState.Warn, ex.Message, "讀得到", "更新節點代理", $"{t.Label} 讀不到送圖路由", Target: t.Key));
        }
    }

    private async Task CheckCamNetAsync(NetTarget t, AgentClient a, List<NetCheckItem> outp, CancellationToken ct)
    {
        if (_env.InProduction())
        {
            outp.Add(new NetCheckItem(6, $"camnet:{t.Key}", $"{t.Label} 相機掃描", NetState.Skip, "", "", "生產中不掃描相機（避免干擾取像）", Target: t.Key));
            return;
        }
        try
        {
            var d = await a.CamNetDiscoverAsync(ct);
            var devs = (d?["devices"] as JsonArray ?? new JsonArray()).OfType<JsonObject>().ToList();
            var unreach = devs.Where(x => (bool?)x["reachable"] == false).Select(x => (string?)x["ccd"] ?? (string?)x["ip"] ?? "?").ToList();
            outp.Add(unreach.Count == 0
                ? new NetCheckItem(6, $"camnet:{t.Key}", $"{t.Label} 相機掃描", NetState.Ok, $"{devs.Count} 台", "全部連得到", Target: t.Key)
                : new NetCheckItem(6, $"camnet:{t.Key}", $"{t.Label} 相機掃描", NetState.Warn, $"{unreach.Count} 台位址不對：{string.Join("、", unreach.Take(5))}", "全部連得到",
                    "這幾台相機位址不在相機網段 → 裝機設定 ① 重新設定", $"{t.Label} 有 {unreach.Count} 台相機位址不對",
                    FixAction.Guide("重設相機位址", "開裝機設定 ① 相機 IP 與綁定", "選這幾台按「設定」"), t.Key));
        }
        catch (Exception ex)
        {
            outp.Add(new NetCheckItem(6, $"camnet:{t.Key}", $"{t.Label} 相機掃描", NetState.Warn, ex.Message, "掃得到", "稍後重試", $"{t.Label} 掃描相機失敗", Target: t.Key));
        }
    }
}
