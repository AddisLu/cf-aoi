using System;
using System.Collections.Generic;
using System.Linq;
using System.Text;
using System.Text.Json.Nodes;
using System.Threading;
using System.Threading.Tasks;
using CfAoiControl.Controllers;
using CfAoiControl.Models;

namespace CfAoiControl.Services;

// ============================================================================
// 維運小助手（2026-12-06；設計稿「CF-AOI 維運小助手」①③）。
// 問答 / 截圖辨識經 Spark 節點代理（LOOP chat / ocr，只走既有 8300 與 ALLOW，不開新 port）。
// 備援：
//   • 多位址切換：先試 spark-03，再試 spark-02（appsettings Assistant.Endpoints 可指定順序）。
//   • 兩台都斷線：問答停用；網路健檢、規則式「幫我修」、看異常卡、自我測試照常。
//   • 一鍵停用：一個開關，立刻停掉小助手的所有自動操作（自動跑工具、自動重測、健康監看、幫我修）。
//   • 健康監看：每分鐘看小助手能不能用、知識庫版本、備份是否新鮮，異常就開異常卡（S01–S03）。
// 「幫我修」只執行網路健檢 / 規則產生的 FixAction，一律要人確認；大模型的回答只顯示，絕不執行。
// ============================================================================

public sealed class AssistantConfig
{
    /// <summary>問答送去的節點代理（Agents 的 Name）順序；空 = 自動（IP 角色，名稱 / 標籤含 03 的先、02 次之）。⚠ List 綁定是附加 → 不預填。</summary>
    public List<string> Endpoints { get; set; } = new();
    /// <summary>知識庫應有的版本（空 = 不比對，只看讀不讀得到）。</summary>
    public string ExpectedKbVersion { get; set; } = "";
    /// <summary>知識庫備份超過幾小時算太舊。</summary>
    public double BackupMaxAgeHours { get; set; } = 48;
    /// <summary>一鍵停用的初始值（true = 啟動時就停用小助手的自動操作）。</summary>
    public bool Disabled { get; set; }
}

public sealed record AssistantEndpoint(string Name, string Host, int Port);

/// <summary>開啟狀態：Off（可開）/ A 生產中 / B 啟動中 / C 連不到 / Ready / D 解決了。</summary>
public enum LaunchState { Off, Production, Starting, Unreachable, Ready, Solved }

public sealed class LaunchInfo
{
    public bool Reachable { get; set; }                 // 至少一台代理有回 STATUS
    public string LoopNode { get; set; } = "";          // LOOP_ENABLED 的那台（端點名）
    public string Service { get; set; } = "";
    public string ModelStatus { get; set; } = "";       // idle / starting / ready / error / unknown
    public string ModelError { get; set; } = "";
    public DateTimeOffset? Since { get; set; }
    public string KbVersion { get; set; } = "";
    public bool KbConfigured { get; set; }
    public DateTimeOffset? BackupAt { get; set; }
    public List<string> Down { get; } = new();          // 連不上的端點
    public bool ModelBusy => ModelStatus is "starting" or "ready" || (ModelStatus == "unknown" && Service == "active");
}

public sealed record ChatAnswer(string Answer, IReadOnlyList<string> Sources, string Endpoint, double ElapsedS);
public sealed record FixResult(bool Ok, string Message, string Token = "", int RollbackS = 0, IReadOnlyList<string>? Steps = null);
public sealed record SelfCheckItem(string Name, bool Ok, string Note);

public sealed class AssistantUnavailableException : Exception
{
    public AssistantUnavailableException(string m) : base(m) { }
}

public sealed class AssistantService
{
    private readonly AppServices _svc;
    private readonly Func<string, int, AgentClient> _agent;
    private CancellationTokenSource _autoCts = new();

    public AssistantService(AppServices svc, Func<string, int, AgentClient>? agentFactory = null)
    {
        _svc = svc;
        _agent = agentFactory ?? ((h, p) => new AgentClient(h, p));
        _disabled = svc.Config.Assistant.Disabled;
    }

    public event Action? Changed;
    public AssistantConfig Opt => _svc.Config.Assistant;

    // ── 一鍵停用 ─────────────────────────────────────────
    private volatile bool _disabled;
    public bool Disabled => _disabled;
    /// <summary>自動操作用的取消權杖；停用時取消（正在跑的自動工具 / 重測 / 問答立刻停）。</summary>
    public CancellationToken AutoToken => _autoCts.Token;

    public void SetDisabled(bool off)
    {
        if (off == _disabled) return;
        _disabled = off;
        if (off)
        {
            _autoCts.Cancel();
            _autoCts = new CancellationTokenSource();
            _svc.Log.Warn("小助手：一鍵停用（停掉所有自動操作）");
        }
        else _svc.Log.Info("小助手：恢復啟用");
        Changed?.Invoke();
    }

    // ── 多位址 ───────────────────────────────────────────
    /// <summary>問答端點順序：設定 Assistant.Endpoints；沒設 → IP 角色代理，含 03 的先、02 次之。</summary>
    public List<AssistantEndpoint> Endpoints()
    {
        var agents = _svc.Config.Agents;
        if (Opt.Endpoints.Count > 0)
            return Opt.Endpoints.Select(n => agents.FirstOrDefault(a => a.Name == n)).Where(a => a is not null)
                                .Select(a => new AssistantEndpoint(a!.Name, a.Host, a.Port)).ToList();
        string Key(AgentConfig a)
        {
            var labels = _svc.NodeAgents.Where(kv => kv.Value == a.Name)
                             .Select(kv => _svc.NodeLabels.TryGetValue(kv.Key, out var l) ? l : "");
            return a.Name + " " + string.Join(" ", labels);
        }
        int Rank(AgentConfig a) { var k = Key(a); return k.Contains("03") ? 0 : k.Contains("02") ? 1 : 2; }
        return agents.Where(a => a.Role == "ip").Select((a, i) => (a, i)).OrderBy(x => Rank(x.a)).ThenBy(x => x.i)
                     .Select(x => new AssistantEndpoint(x.a.Name, x.a.Host, x.a.Port)).ToList();
    }

    public AssistantEndpoint? ActiveEndpoint { get; private set; }
    public bool ChatAvailable { get; private set; }
    public string LastError { get; private set; } = "";

    /// <summary>依序試每個端點；連線層失敗（拒絕 / 連不到 / 斷線 / 逾時）或這台沒設 Loop → 換下一台。全部失敗丟 AssistantUnavailableException。</summary>
    public async Task<(JsonNode? Data, AssistantEndpoint Ep)> CallAnyAsync(Func<AgentClient, Task<JsonNode?>> call, bool anyRemoteError = false)
    {
        var errs = new List<string>();
        foreach (var ep in Endpoints())
        {
            try
            {
                var d = await call(_agent(ep.Host, ep.Port));
                ActiveEndpoint = ep;
                return (d, ep);
            }
            catch (AgentException ex) when (ex.IsLinkFailure || anyRemoteError || ex.Message.Contains("LOOP_ENABLED"))
            {
                errs.Add($"{ep.Name}：{ex.Message}");
            }
        }
        LastError = errs.Count == 0 ? "沒有設定 Spark 節點代理" : string.Join("；", errs);
        throw new AssistantUnavailableException(LastError);
    }

    // ── 問答 / 截圖 ───────────────────────────────────────
    public const string SystemPrompt =
        "你是 CF-AOI 維運小助手，對象是產線人員。用繁體中文、字要少：第一句就是結論，再給最多 3 步。" +
        "只根據下面的機台狀況與知識庫回答，不確定就說不確定、建議找工程師。" +
        "不要叫人輸入任何指令；需要動作時說「按幫我修」「按網路健檢」或「找工程師」。";

    /// <summary>問答上下文：網路健檢結果、最近異常卡、log 摘要、截圖文字（總長 ≤ 7500 字，代理端每則上限 8000）。</summary>
    public static string BuildContext(NetCheckReport? net, IEnumerable<Issue> issues, IEnumerable<LogEntry> log, string? ocr)
    {
        var sb = new StringBuilder();
        if (net is not null) sb.AppendLine(Cut(net.ToContext(), 3000));
        var iss = issues.Take(5).ToList();
        if (iss.Count > 0)
        {
            sb.AppendLine("最近異常卡：");
            foreach (var i in iss) sb.AppendLine($"- {i.Code} {i.Title}：{Cut(i.What, 200)}");
        }
        var lines = log.Where(e => e.Level != LogLevel.Info).TakeLast(20).ToList();
        if (lines.Count > 0)
        {
            sb.AppendLine("log 摘要（警告 / 錯誤）：");
            foreach (var e in lines) sb.AppendLine($"{e.Time:HH:mm:ss} {Cut(e.Message, 160)}");
        }
        if (!string.IsNullOrWhiteSpace(ocr)) sb.AppendLine("截圖文字：\n" + Cut(ocr!, 1500));
        return Cut(sb.ToString(), 7500);
    }

    private static string Cut(string s, int n) => s.Length <= n ? s : s[..(n - 1)] + "…";

    /// <summary>組 messages：system（提示 + 上下文）＋ 最近對話 ＋ 這次問題；最多 20 則、每則 ≤ 8000 字。</summary>
    public static List<(string Role, string Content)> BuildMessages(string context, IEnumerable<(string Role, string Content)> history, string question)
    {
        var msgs = new List<(string, string)> { ("system", Cut(SystemPrompt + "\n\n" + context, 8000)) };
        msgs.AddRange(history.TakeLast(18).Select(h => (h.Role, Cut(h.Content, 8000))));
        msgs.Add(("user", Cut(question, 8000)));
        return msgs;
    }

    public async Task<ChatAnswer> AskAsync(List<(string Role, string Content)> messages, CancellationToken ct = default)
    {
        if (Disabled) throw new AssistantUnavailableException("小助手已停用");
        try
        {
            var (d, ep) = await CallAnyAsync(a => a.LoopChatAsync(messages, true, ct));
            ChatAvailable = true;
            var src = (d?["sources"] as JsonArray ?? new JsonArray()).Select(x => (string?)x ?? "").Where(x => x != "").ToList();
            return new ChatAnswer(((string?)d?["answer"] ?? "").Trim(), src, ep.Name, (double?)d?["elapsed_s"] ?? 0);
        }
        catch (AssistantUnavailableException) { ChatAvailable = false; Changed?.Invoke(); throw; }
    }

    /// <summary>截圖辨識：每台都試（某台沒裝 tesseract 也換下一台）；全部失敗回 (null, 原因)，不丟例外 → 對話不中斷。</summary>
    public async Task<(string? Text, string Error)> OcrAsync(byte[] image, CancellationToken ct = default)
    {
        try
        {
            var (d, _) = await CallAnyAsync(a => a.LoopOcrAsync(image, ct), anyRemoteError: true);
            var t = ((string?)d?["text"] ?? "").Trim();
            return t == "" ? (null, "圖片裡沒有辨識到文字") : (t, "");
        }
        catch (Exception ex) { return (null, ex.Message); }
    }

    // ── 開啟狀態 ─────────────────────────────────────────
    public async Task<LaunchInfo> ProbeAsync(CancellationToken ct = default)
    {
        var info = new LaunchInfo();
        foreach (var ep in Endpoints())
        {
            JsonNode? st;
            try { st = await _agent(ep.Host, ep.Port).StatusAsync(ct); }
            catch (Exception) { info.Down.Add(ep.Name); continue; }
            info.Reachable = true;
            var lp = st?["loop"];
            if ((bool?)lp?["enabled"] != true || info.LoopNode != "") continue;
            info.LoopNode = ep.Name;
            info.Service = (string?)lp?["service"] ?? "";
            info.ModelStatus = (string?)lp?["model"]?["status"] ?? "";
            info.ModelError = (string?)lp?["model"]?["error"] ?? "";
            if (DateTimeOffset.TryParse((string?)lp?["model"]?["since"], out var since)) info.Since = since;
            var kb = lp?["kb"];
            info.KbConfigured = (bool?)kb?["configured"] ?? false;
            info.KbVersion = (string?)kb?["version"] ?? "";
            if ((double?)kb?["backup_at"] is double b) info.BackupAt = DateTimeOffset.FromUnixTimeMilliseconds((long)(b * 1000));
        }
        ChatAvailable = info.Reachable && info.ModelStatus == "ready";
        return info;
    }

    public static LaunchState ComputeState(LaunchInfo info, bool inProduction, bool solved)
    {
        if (solved) return LaunchState.Solved;
        if (inProduction && !info.ModelBusy) return LaunchState.Production;
        if (!info.Reachable) return LaunchState.Unreachable;
        if (info.ModelStatus == "ready") return LaunchState.Ready;
        if (info.ModelBusy) return LaunchState.Starting;
        return LaunchState.Off;
    }

    /// <summary>啟動中：進度 0–1 與剩餘文字（Qwen3.8-27B 單台：熱載入約 5 分鐘；第一次含 FP4 autotune 約 18 分鐘，超過預估就顯示「比平常久」）。</summary>
    public static (double Progress, string Remain) StartProgress(LaunchInfo info, DateTimeOffset now, double estS = 300)
    {
        var el = info.Since is { } s ? (now - s).TotalSeconds : 0;
        var p = Math.Clamp(el / estS, 0.03, 0.95);
        var left = Math.Max(0, estS - el);
        if (el > estS) return (0.95, "比平常久（第一次載入約 18 分鐘）");
        return (p, left < 45 ? "快好了" : $"約 {Math.Ceiling(left / 60)} 分鐘");
    }

    public async Task StartModelAsync(LaunchInfo info)
    {
        if (Disabled) throw new AssistantUnavailableException("小助手已停用");
        if (_svc.InProduction) throw new InvalidOperationException("生產中：先停線才能開小助手");
        var ep = Endpoints().FirstOrDefault(e => e.Name == info.LoopNode) ?? throw new AssistantUnavailableException("找不到有設 Loop 的 Spark");
        await _agent(ep.Host, ep.Port).LoopAsync("start");
        _svc.Log.Warn($"小助手：開啟（{ep.Name} 載入大模型；診斷模式）");
    }

    /// <summary>結束並回生產：停大模型與 Loop，IP 生產服務沒在跑就啟動（同系統狀態「結束並回生產」）。</summary>
    public async Task<string> EndAndBackToProductionAsync(LaunchInfo info)
    {
        var msgs = new List<string>();
        var ep = Endpoints().FirstOrDefault(e => e.Name == info.LoopNode);
        if (ep is not null)
        {
            try { await _agent(ep.Host, ep.Port).LoopAsync("stop"); msgs.Add("已停大模型"); }
            catch (Exception ex) { msgs.Add($"停大模型失敗：{ex.Message}"); }
        }
        foreach (var a in _svc.Config.Agents.Where(a => a.Role == "ip"))
        {
            try
            {
                var c = _agent(a.Host, a.Port);
                var st = await c.StatusAsync();
                var prod = (st?["services"] as JsonArray ?? new JsonArray()).FirstOrDefault(s => (string?)s?["unit"] == "cfaoi-ip-production");
                if (prod is not null && (string?)prod["active"] != "active")
                {
                    await c.ServiceAsync("cfaoi-ip-production", "start");
                    msgs.Add($"{a.Name} 生產已啟動");
                }
            }
            catch (Exception ex) { msgs.Add($"{a.Name}：{ex.Message}"); }
        }
        _svc.Log.Info("小助手：結束並回生產（" + string.Join("、", msgs) + "）");
        return string.Join("、", msgs);
    }

    // ── 健康監看（每分鐘）────────────────────────────────
    /// <summary>
    /// 小助手是否可用（只有在診斷模式 = 模型應該在跑時才算異常；生產中 Loop 本來就關）、知識庫版本、備份新鮮度。
    /// 異常開 S01 / S02 / S03 卡，恢復自動關。停用中不監看。
    /// </summary>
    public async Task<LaunchInfo?> TickHealthAsync(DateTimeOffset? now = null)
    {
        if (Disabled) return null;
        var t = now ?? DateTimeOffset.Now;
        var info = await ProbeAsync(AutoToken);
        bool expected = _svc.DiagMode.Active || info.ModelBusy;
        if (expected && (!info.Reachable || info.ModelStatus == "error"))
            _svc.Issues.Raise(Issues.S01(info.Reachable ? $"大模型載入失敗：{info.ModelError}" : $"兩台 Spark 都連不上（{string.Join("、", info.Down)}）"), countAsNew: false);
        else _svc.Issues.Resolve("S01");

        string kbProblem = "";
        if (info.LoopNode != "" && info.KbConfigured && info.KbVersion == "") kbProblem = "知識庫版本讀不到";
        else if (info.LoopNode != "" && Opt.ExpectedKbVersion != "" && info.KbVersion != "" && info.KbVersion != Opt.ExpectedKbVersion)
            kbProblem = $"知識庫版本 {info.KbVersion}，應為 {Opt.ExpectedKbVersion}";
        if (kbProblem != "") _svc.Issues.Raise(Issues.S02(kbProblem), countAsNew: false);
        else _svc.Issues.Resolve("S02");

        if (info.BackupAt is { } b && (t - b).TotalHours > Opt.BackupMaxAgeHours)
            _svc.Issues.Raise(Issues.S03((t - b).TotalHours, Opt.BackupMaxAgeHours), countAsNew: false);
        else _svc.Issues.Resolve("S03");
        Changed?.Invoke();
        return info;
    }

    // ── 幫我修（只收 FixAction）──────────────────────────
    public async Task<FixResult> ExecuteFixAsync(FixAction fix, CancellationToken ct = default)
    {
        if (Disabled) return new FixResult(false, "小助手已停用：不執行任何修復");
        // 與設定頁一致：生產中不改設定、不重啟服務（UpGrab 審查 12-06）
        if (_svc.InProduction && !fix.IsGuide) return new FixResult(false, "生產中：先停線（兩片之間）再按「幫我修」");
        if (fix.IsGuide) return new FixResult(false, "照下面步驟做，做完按「重新檢查」", Steps: fix.Steps);
        var a = _agent(fix.AgentHost, fix.AgentPort);
        try
        {
            if (fix.Kind == "restart")
            {
                var unit = (string?)fix.Params?["unit"] ?? "";
                await a.ServiceAsync(unit, "restart", ct);
                _svc.Log.Warn($"小助手 幫我修：{fix.Title}（{fix.Agent} {unit} restart）");
                return new FixResult(true, $"已重新啟動（{fix.Agent}）");
            }
            if (fix.Kind == "netset")
            {
                var p = (JsonObject)fix.Params!.DeepClone();
                p["apply"] = false;
                var chk = await a.NetSetAsync(p, ct);
                bool cut = (bool?)chk?["would_cut_control"] == true;
                bool ipChanged = p.ContainsKey("ipv4");
                var (allow, block) = NetSetPolicy.Decide(cut, ipChanged);
                if (block != "") return new FixResult(false, block, Steps: fix.Steps);
                if (allow) { p["allow_control_iface"] = true; chk = await a.NetSetAsync(p, ct); }
                if ((bool?)chk?["ok"] == false)
                {
                    var probs = (chk?["problems"] as JsonArray ?? new JsonArray()).Select(x => (string?)x ?? "").ToList();
                    return new FixResult(false, "檢查沒過：" + string.Join("；", probs), Steps: fix.Steps);
                }
                p["apply"] = true;
                p["rollback_s"] = 120;
                var r = await a.NetSetAsync(p, ct);
                _svc.Log.Warn($"小助手 幫我修：{fix.Title}（{fix.Agent} NETSET 試套用，120 秒內沒保留自動還原）");
                return new FixResult(true, "已試套用", (string?)r?["token"] ?? "", (int?)r?["rollback_in_s"] ?? 120);
            }
            return new FixResult(false, $"不認得的修復種類：{fix.Kind}");
        }
        catch (Exception ex) { return new FixResult(false, $"失敗：{ex.Message}", Steps: fix.Steps); }
    }

    public async Task<bool> KeepAsync(FixAction fix, string token, bool keep)
    {
        try
        {
            await _agent(fix.AgentHost, fix.AgentPort).NetSetAsync(new JsonObject { ["action"] = keep ? "confirm" : "rollback", ["token"] = token });
            _svc.Log.Info($"小助手 幫我修：{fix.Title} {(keep ? "保留" : "還原")}");
            return true;
        }
        catch (Exception ex) { _svc.Log.Warn($"小助手 保留 / 還原失敗：{ex.Message}（120 秒後會自動還原）"); return false; }
    }

    // ── 自我測試（Control 內建，生產中可跑；只讀）──────────────
    public async Task<List<SelfCheckItem>> QuickSelfTestAsync(CancellationToken ct = default)
    {
        var list = new List<SelfCheckItem>();
        var cfg = _svc.Config;
        var nodes = new[] { "GrabA" }.Concat(cfg.ExtraGrabNodes).Concat(new[] { cfg.ActiveIpNode }).Concat(cfg.ExtraIpNodes)
                                     .Where(cfg.Nodes.ContainsKey).Distinct().ToList();
        foreach (var n in nodes)
        {
            if (_svc.Connection.Suspended.ContainsKey(n)) continue;
            bool ok = _svc.Connection.IsNodeConnected(n);
            var label = _svc.NodeLabels.TryGetValue(n, out var l) ? l : n;
            list.Add(new SelfCheckItem($"{label} 連線", ok, ok ? "心跳正常" : "沒有心跳"));
        }
        await Task.WhenAll(cfg.Agents.Select(async a =>
        {
            try
            {
                var st = await _agent(a.Host, a.Port).StatusAsync(ct);
                var bad = (st?["services"] as JsonArray ?? new JsonArray())
                    .Where(s => (string?)s?["active"] == "failed").Select(s => (string?)s?["label"] ?? (string?)s?["unit"]).ToList();
                lock (list) list.Add(new SelfCheckItem($"{a.Name} 代理", bad.Count == 0, bad.Count == 0 ? "正常" : $"服務失敗：{string.Join("、", bad)}"));
            }
            catch (Exception ex) { lock (list) list.Add(new SelfCheckItem($"{a.Name} 代理", false, ex.Message)); }
        }));
        var p01 = _svc.Issues.Active.Where(i => i.Code is "P01" or "P02").ToList();
        list.Add(new SelfCheckItem("離線 / 相機異常卡", p01.Count == 0, p01.Count == 0 ? "沒有" : string.Join("、", p01.Select(i => i.Title))));
        return list;
    }
}
