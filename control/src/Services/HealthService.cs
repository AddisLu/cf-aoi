using System;
using System.Collections.Generic;
using System.IO;
using System.Linq;
using System.Text.Json.Nodes;
using System.Threading;
using System.Threading.Tasks;
using CfAoiControl.Controllers;
using CfAoiControl.Models;

namespace CfAoiControl.Services;

// ============================================================================
// 機台健康總覽（2026-12-08）：24 小時跑貨，Control 頂端一排燈看全部機台（四台 Linux 節點 + 交換機 + Control 本機）。
// 燈號只有紅黃綠（剛啟動、還沒資料 = 灰）；按下去看細項。
//   - 各節點代理 HEALTH（tools/node_agent/cfaoi_health.py）回每一項 {id, cat, label, value, unit, level, why, warn, crit}；
//     分級門檻在代理端（預設值可由 appsettings Health.Thresholds 覆寫，隨 HEALTH params 帶過去）。
//   - 交換機：由 Health.SwitchAgent（預設 UpGrab）那台代理經 console 每 60 秒唯讀讀一次，放在 HEALTH.switch。
//   - 防抖（ISA-18.2：避免燈號反覆跳動造成告警疲勞）：變差要連續 EscalateSamples 次（預設 2）、
//     變好要連續 RecoverSamples 次（預設 3，≈ 45 秒）才換燈；代理連續 2 次連不上 → 紅（同 Control 不變式 11）。
//   - 轉紅 → 異常卡 H01（主機）/ H02（交換機）/ H03（Control 本機），轉回非紅自動解除；全部寫 issues_*.jsonl。
// 本類別不碰 UI（Avalonia），可在 --selftest health 直接測；TCP 只經 AgentClient（不變式 6）。
// ============================================================================

public enum HealthLevel { Unknown = 0, Ok = 1, Warn = 2, Bad = 3 }

public sealed record HealthItem(string Id, string Cat, string Label, string Value, HealthLevel Level, bool NotAvailable,
                                string Why, string Threshold);

public sealed record HealthTransition(DateTime At, HealthLevel From, HealthLevel To, string Why);

public sealed class HealthNode
{
    public string Key { get; init; } = "";            // agent:<Name> / switch / control
    public string Name { get; set; } = "";            // 燈列上的名稱
    public string Kind { get; init; } = "agent";      // agent / switch / control
    public string Endpoint { get; set; } = "";
    public HealthLevel Level { get; internal set; } = HealthLevel.Unknown;   // 防抖後（燈號）
    public HealthLevel RawLevel { get; internal set; } = HealthLevel.Unknown; // 這一次的判定
    public string Summary { get; internal set; } = "等待第一筆資料…";
    public List<HealthItem> Items { get; internal set; } = new();
    public DateTime? UpdatedAt { get; internal set; }
    public List<HealthTransition> History { get; } = new();                   // 最近 30 次換燈
    internal HealthLevel Pending = HealthLevel.Unknown;
    internal int PendingCount;
    internal int Misses;
    internal DateTime? NeverReadSince;     // 交換機：代理回「還沒讀到第一筆」開始的時間（代理剛重啟不算紅）
}

public sealed class HealthService
{
    private readonly SystemConfigModel _cfg;
    private readonly IssueService _issues;
    private readonly Func<ControlSnapshot?>? _controlProbe;
    private readonly object _lock = new();
    private CancellationTokenSource? _cts;
    public List<HealthNode> Nodes { get; } = new();
    public DateTime? LastPoll { get; private set; }
    public event Action? Changed;

    public int EscalateSamples { get; set; } = 2;
    public int RecoverSamples { get; set; } = 3;
    public int OfflineMisses { get; set; } = 2;
    /// <summary>Control 本機硬體（CPU / 記憶體 / GPU / 硬碟健康）；selftest / 截圖示範關掉，結果才固定。</summary>
    public WindowsHostProbe? HostProbe { get; set; } = new();

    /// <summary>Control 本機狀態（由 UI 層提供，避免本類別依賴 ConnectionManager 的執行緒模型）。</summary>
    public sealed record ControlSnapshot(bool IpConnected, bool GrabConnected, bool UpstreamConnected,
                                         string LogDir, int OpenIssues, bool InProduction);

    public HealthService(SystemConfigModel cfg, IssueService issues, Func<ControlSnapshot?>? controlProbe = null)
    {
        _cfg = cfg;
        _issues = issues;
        _controlProbe = controlProbe;
        foreach (var a in cfg.Agents)
            Nodes.Add(new HealthNode { Key = "agent:" + a.Name, Name = string.IsNullOrEmpty(a.Label) ? a.Name : a.Label,
                                       Kind = "agent", Endpoint = $"{a.Host}:{a.Port}" });
        if (SwitchAgent() is { } sa)
            Nodes.Add(new HealthNode { Key = "switch", Name = cfg.Health.SwitchLabel, Kind = "switch",
                                       Endpoint = $"經 {sa.Name} console" });
        Nodes.Add(new HealthNode { Key = "control", Name = "Control", Kind = "control", Endpoint = Environment.MachineName });
    }

    private AgentConfig? SwitchAgent()
        => string.IsNullOrEmpty(_cfg.Health.SwitchAgent) ? null
           : _cfg.Agents.FirstOrDefault(a => a.Name == _cfg.Health.SwitchAgent);

    public HealthNode? Find(string key) { lock (_lock) return Nodes.FirstOrDefault(n => n.Key == key); }

    // ── 輪詢 ───────────────────────────────────────────────────────────
    public void Start()
    {
        if (_cts is not null || !_cfg.Health.Enabled) return;
        _cts = new CancellationTokenSource();
        var ct = _cts.Token;
        _ = Task.Run(async () =>
        {
            while (!ct.IsCancellationRequested)
            {
                try { await PollOnceAsync(ct); } catch (OperationCanceledException) { }
                try { await Task.Delay(TimeSpan.FromSeconds(Math.Max(5, _cfg.Health.PollSeconds)), ct); }
                catch (OperationCanceledException) { }
            }
        }, ct);
    }

    public void Stop() { _cts?.Cancel(); _cts = null; }

    /// <summary>示範 / 測試直接 Apply 後通知畫面更新。</summary>
    public void MarkPolled(DateTime now) { LastPoll = now; Changed?.Invoke(); }

    public async Task PollOnceAsync(CancellationToken ct = default)
    {
        var prms = new JsonObject();
        if (_cfg.Health.Thresholds.Count > 0)
        {
            var th = new JsonObject();
            foreach (var (k, v) in _cfg.Health.Thresholds) th[k] = v;
            prms["thresholds"] = th;
        }
        var tasks = _cfg.Agents.Select(async a =>
        {
            try { return (a, await new AgentClient(a.Host, a.Port).HealthAsync(prms, ct), (Exception?)null); }
            catch (Exception ex) when (ex is AgentException or System.Text.Json.JsonException) { return (a, (JsonNode?)null, ex); }
        }).ToList();
        var results = await Task.WhenAll(tasks);
        var now = DateTime.Now;
        foreach (var (a, data, err) in results)
            ApplyAgent(a.Name, data, err?.Message, now);
        try { if (_controlProbe?.Invoke() is { } snap) ApplyControl(snap, now); }
        catch (Exception) { /* UI 關閉中 */ }
        LastPoll = now;
        SaveState(now);
        Changed?.Invoke();
    }

    // ── 上次燈號存檔：Control 重開時先顯示上次狀態（標「重新讀取中」），新資料照防抖規則接手 ──────────
    /// <summary>存檔路徑（null = 不存不讀；selftest / 截圖示範不設）。</summary>
    public string? StatePath { get; set; }
    public int RestoreMaxAgeMinutes { get; set; } = 60;

    private void SaveState(DateTime now)
    {
        if (StatePath is null) return;
        try
        {
            var arr = new JsonArray();
            lock (_lock)
                foreach (var n in Nodes)
                {
                    if (n.Level == HealthLevel.Unknown) continue;
                    var its = new JsonArray();
                    foreach (var i in n.Items)
                        its.Add(new JsonObject
                        {
                            ["id"] = i.Id, ["cat"] = i.Cat, ["label"] = i.Label, ["value"] = i.Value,
                            ["level"] = (int)i.Level, ["na"] = i.NotAvailable, ["why"] = i.Why, ["th"] = i.Threshold,
                        });
                    arr.Add(new JsonObject { ["key"] = n.Key, ["level"] = (int)n.Level, ["summary"] = n.Summary, ["items"] = its });
                }
            var root = new JsonObject { ["saved"] = now.ToString("o"), ["nodes"] = arr };
            AtomicFile.WriteAllText(StatePath, root.ToJsonString());
        }
        catch (Exception) { /* 存不了只是下次重開少了上次燈號，不影響監控 */ }
    }

    /// <summary>啟動時讀回上次燈號（超過 RestoreMaxAgeMinutes 就不用，免得顯示過時狀態）。</summary>
    public void RestoreState(DateTime now)
    {
        if (StatePath is null || !File.Exists(StatePath)) return;
        try
        {
            var root = JsonNode.Parse(File.ReadAllText(StatePath));
            if (root?["saved"]?.GetValue<string>() is not { } s || !DateTime.TryParse(s, null, System.Globalization.DateTimeStyles.RoundtripKind, out var saved)
                || (now - saved).TotalMinutes > RestoreMaxAgeMinutes || saved > now.AddMinutes(1)) return;
            lock (_lock)
                foreach (var x in root["nodes"]!.AsArray())
                {
                    var n = Nodes.FirstOrDefault(k => k.Key == x!["key"]!.GetValue<string>());
                    if (n is null) continue;
                    n.Level = (HealthLevel)x!["level"]!.GetValue<int>();
                    n.RawLevel = n.Level;
                    n.Summary = $"{x["summary"]!.GetValue<string>()}（上次狀態 {saved:HH:mm}，重新讀取中）";
                    n.UpdatedAt = saved;
                    n.Items = x["items"]!.AsArray().Select(i => new HealthItem(
                        i!["id"]!.GetValue<string>(), i["cat"]!.GetValue<string>(), i["label"]!.GetValue<string>(),
                        i["value"]!.GetValue<string>(), (HealthLevel)i["level"]!.GetValue<int>(), i["na"]!.GetValue<bool>(),
                        i["why"]!.GetValue<string>(), i["th"]!.GetValue<string>())).ToList();
                    if (n.Level == HealthLevel.Bad) _issues.Raise(BuildIssue(n, n.Summary));   // 紅燈的異常卡跟著回來
                }
        }
        catch (Exception) { /* 檔案壞了就當沒有 */ }
    }

    // ── 套用一台代理的 HEALTH（也供 selftest 直接餵假資料）───────────────────────
    public void ApplyAgent(string agentName, JsonNode? data, string? error, DateTime now)
    {
        var node = Find("agent:" + agentName);
        if (node is null) return;
        bool isSwitchOwner = SwitchAgent()?.Name == agentName;
        lock (_lock)
        {
            if (data is null && error is not null && error.Contains("不支援的命令"))
            {
                // 代理有回應、只是舊版沒有 HEALTH → 黃（主機活著，但看不到硬體狀況）
                node.Misses = 0;
                node.Items = new() { new HealthItem("agent", "主機", "節點代理版本", "舊版", HealthLevel.Warn, false,
                    "這台代理還沒更新到有 HEALTH 的版本 → 看不到溫度、硬碟、網卡等硬體狀況", "") };
                Commit(node, HealthLevel.Warn, "代理舊版，沒有硬體健康資料", now);
                if (isSwitchOwner && Find("switch") is { } sw0)
                {
                    sw0.Items = new() { new HealthItem("sw_reader", "交換機", "讀取交換機", "—", HealthLevel.Warn, false,
                        $"{agentName} 代理是舊版，沒有交換機監控", "") };
                    Commit(sw0, HealthLevel.Warn, "交換機監控未啟用", now);
                }
                return;
            }
            if (data is null)
            {
                node.Misses++;
                if (node.Misses >= OfflineMisses)
                {
                    node.Items = new() { new HealthItem("agent", "主機", "節點代理", "連不上", HealthLevel.Bad, false,
                        $"{error}（主機關機、網路線、或代理服務沒啟動）", "") };
                    // 已確定離線（連續 N 次）→ 直接轉紅，不再等防抖
                    Commit(node, HealthLevel.Bad, $"連不上節點代理（{error}）", now, force: true);
                }
                if (isSwitchOwner && Find("switch") is { } swn && node.Misses >= OfflineMisses)
                {
                    swn.Items = new() { new HealthItem("sw_reader", "交換機", "讀取交換機", "—", HealthLevel.Bad, false,
                        $"負責讀 console 的 {agentName} 連不上 → 看不到交換機狀況", "") };
                    Commit(swn, HealthLevel.Bad, $"無法讀取（{agentName} 離線）", now, force: true);
                }
                return;
            }
            node.Misses = 0;
            var host = data["host"];
            var items = ParseItems(host?["items"]);
            if (items.Count == 0 && node.Level != HealthLevel.Unknown)
            {
                // 代理剛重啟、第一次取樣還沒好（host.items 空）→ 維持原燈號與上次細項（Addis 12-08：等待 / 重新掃描時維持原燈號）
                Commit(node, node.Level, node.Summary, now);
                if (isSwitchOwner && Find("switch") is { } swk)
                    ApplySwitch(swk, data["switch"], data["now"]?.GetValue<double>() ?? 0, now);
                return;
            }
            var (lv, sum) = Summarize(items, "全部正常");
            node.Items = items;
            Commit(node, lv, sum, now);

            if (isSwitchOwner && Find("switch") is { } sw)
                ApplySwitch(sw, data["switch"], data["now"]?.GetValue<double>() ?? 0, now);
        }
    }

    private void ApplySwitch(HealthNode sw, JsonNode? info, double agentNow, DateTime now)
    {
        if (info is null || info["configured"]?.GetValue<bool>() != true)
        {
            sw.Items = new() { new HealthItem("sw_reader", "交換機", "讀取交換機", "未設定", HealthLevel.Warn, false,
                $"{_cfg.Health.SwitchAgent} 的代理沒有設 SWITCH_CONSOLE（或是舊版代理）", "") };
            Commit(sw, HealthLevel.Warn, "交換機監控未啟用", now);
            return;
        }
        var data = info["data"];
        var lastOk = info["last_ok"]?.GetValue<double?>() ?? 0;
        var age = lastOk > 0 && agentNow > 0 ? agentNow - lastOk : double.PositiveInfinity;
        var err = info["error"]?.GetValue<string>() ?? "";
        // 代理剛重啟：還沒讀到第一筆（last_ok=0、沒錯誤）→ 等待中（灰），不是 console 壞了；
        // 2026-12-08 上Grab 重啟 agent 時交換機誤報紅 + H02。等滿 SwitchStaleBadSeconds 仍沒讀到才照舊判紅。
        if (lastOk <= 0 && string.IsNullOrEmpty(err))
        {
            sw.NeverReadSince ??= now;
            if ((now - sw.NeverReadSince.Value).TotalSeconds < _cfg.Health.SwitchStaleBadSeconds)
            {
                // 維持上一次的燈號與細項（不閃灰），只在最前面註明正在等
                var keep = sw.Items.FindAll(i => i.Id != "sw_reader");
                keep.Insert(0, new HealthItem("sw_reader", "交換機", "讀取交換機", "等待第一次讀取", HealthLevel.Unknown, true,
                    $"{_cfg.Health.SwitchAgent} 代理剛啟動，交換機每 60 秒讀一次（以下為上一次的資料）", ""));
                sw.Items = keep;
                Commit(sw, sw.Level, sw.Level == HealthLevel.Unknown ? "等待第一次讀取" : sw.Summary, now);
                return;
            }
        }
        else sw.NeverReadSince = null;
        var items = data is null ? new List<HealthItem>() : ParseItems(data["items"]);
        if (!string.IsNullOrEmpty(info["data"]?["name"]?.GetValue<string>()))
            sw.Endpoint = $"{info["data"]!["name"]!.GetValue<string>()}（經 {_cfg.Health.SwitchAgent} console）";
        // 資料多舊：3 分鐘 → 黃、10 分鐘 → 紅（console 被健檢 / plantctl 佔用太久，或線鬆了）
        HealthLevel ageLv = age >= _cfg.Health.SwitchStaleBadSeconds ? HealthLevel.Bad
                          : age >= _cfg.Health.SwitchStaleWarnSeconds ? HealthLevel.Warn : HealthLevel.Ok;
        if (ageLv != HealthLevel.Ok)
        {
            var ageText = double.IsInfinity(age) ? "從沒讀到" : $"{age / 60:0} 分鐘沒更新";
            items.Insert(0, new HealthItem("sw_reader", "交換機", "讀取交換機", ageText, ageLv, false,
                $"console 讀不到：{(err == "" ? "原因不明" : err)}", $"{_cfg.Health.SwitchStaleWarnSeconds / 60:0} / {_cfg.Health.SwitchStaleBadSeconds / 60:0} 分"));
        }
        var (lv, sum) = Summarize(items, "全部正常");
        sw.Items = items;
        Commit(sw, lv, sum, now);
    }

    public void ApplyControl(ControlSnapshot s, DateTime now)
    {
        var node = Find("control");
        if (node is null) return;
        var items = new List<HealthItem>
        {
            new("ctl_ip", "連線", "IP（Spark）心跳", s.IpConnected ? "連線中" : "斷線",
                s.IpConnected ? HealthLevel.Ok : HealthLevel.Bad, false, s.IpConnected ? "" : "Control 連不上 IP → 無法檢測", ""),
            new("ctl_grab", "連線", "Grab 心跳", s.GrabConnected ? "連線中" : "斷線",
                s.GrabConnected ? HealthLevel.Ok : HealthLevel.Bad, false, s.GrabConnected ? "" : "Control 連不上 Grab → 無法取像", ""),
            new("ctl_up", "連線", "上位機", s.UpstreamConnected ? "連線中" : "未連線",
                s.UpstreamConnected ? HealthLevel.Ok : (s.InProduction ? HealthLevel.Bad : HealthLevel.Warn), false,
                s.UpstreamConnected ? "" : "上位機沒有連到 8787（生產中斷線 = 紅）", ""),
        };
        try
        {
            var root = Path.GetPathRoot(Path.GetFullPath(string.IsNullOrEmpty(s.LogDir) ? "." : s.LogDir));
            var di = new DriveInfo(root!);
            var freePct = di.TotalSize > 0 ? di.AvailableFreeSpace * 100.0 / di.TotalSize : 100;
            var usedPct = Math.Round(100 - freePct, 1);
            var lv = usedPct >= _cfg.Health.ControlDiskBadPct ? HealthLevel.Bad
                   : usedPct >= _cfg.Health.ControlDiskWarnPct ? HealthLevel.Warn : HealthLevel.Ok;
            items.Add(new("ctl_disk", "儲存", $"磁碟 {di.Name}（log / 配方）", $"{usedPct}%", lv, false,
                lv == HealthLevel.Ok ? "" : "磁碟快滿 → log / 配方可能寫不進去",
                $"{_cfg.Health.ControlDiskWarnPct:0} / {_cfg.Health.ControlDiskBadPct:0}%"));
        }
        catch (Exception ex)
        {
            items.Add(new("ctl_disk", "儲存", "磁碟（log / 配方）", "—", HealthLevel.Unknown, true, $"讀不到：{ex.Message}", ""));
        }
        items.Add(new("ctl_issues", "異常卡", "待處理異常卡", s.OpenIssues.ToString(),
            s.OpenIssues > 0 ? HealthLevel.Warn : HealthLevel.Ok, false,
            s.OpenIssues > 0 ? "主控台有異常卡還沒處理" : "", ""));
        try { if (HostProbe is { } hp) items.AddRange(hp.Items(now)); }
        catch (Exception ex) { items.Add(new("ctl_host", "主機", "本機硬體", "—", HealthLevel.Unknown, true, $"讀不到：{ex.Message}", "")); }
        var (l, sum) = Summarize(items, "全部正常");
        lock (_lock)
        {
            node.Items = items;
            Commit(node, l, sum, now);
        }
    }

    // ── 分級工具 ──────────────────────────────────────────────────────────
    internal static List<HealthItem> ParseItems(JsonNode? arr)
    {
        var list = new List<HealthItem>();
        if (arr is not JsonArray a) return list;
        foreach (var x in a)
        {
            if (x is null) continue;
            var lvText = x["level"]?.GetValue<string>() ?? "na";
            var lv = lvText switch { "ok" => HealthLevel.Ok, "warn" => HealthLevel.Warn, "bad" => HealthLevel.Bad, _ => HealthLevel.Unknown };
            var unit = x["unit"]?.GetValue<string>() ?? "";
            var v = x["value"];
            string val = v is null ? "—"
                       : v is JsonValue jv && jv.TryGetValue<double>(out var d) ? $"{d:0.##}{unit}"
                       : v is JsonValue js && js.TryGetValue<string>(out var s) ? $"{s}{unit}"   // 字串不要帶 JSON 引號
                       : $"{v.ToJsonString()}{unit}";
            if (unit == "s" && v is JsonValue sv && sv.TryGetValue<double>(out var secs) && x["id"]?.GetValue<string>() == "uptime")
                val = secs >= 86400 ? $"{secs / 86400:0.#} 天" : $"{secs / 3600:0.#} 小時";
            string th = "";
            double? w = x["warn"] is JsonValue wv && wv.TryGetValue<double>(out var wd) ? wd : null;
            double? c = x["crit"] is JsonValue cv && cv.TryGetValue<double>(out var cd) ? cd : null;
            if (w is not null || c is not null) th = $"{(w is null ? "—" : $"{w:0.##}")} / {(c is null ? "—" : $"{c:0.##}")}{unit}";
            list.Add(new HealthItem(x["id"]?.GetValue<string>() ?? "", x["cat"]?.GetValue<string>() ?? "",
                                    x["label"]?.GetValue<string>() ?? "", val, lv, lvText == "na",
                                    x["why"]?.GetValue<string>() ?? "", th));
        }
        return list.OrderByDescending(i => i.Level).ThenBy(i => i.Cat).ToList();
    }

    internal static (HealthLevel, string) Summarize(List<HealthItem> items, string okText)
    {
        var real = items.Where(i => !i.NotAvailable).ToList();
        if (real.Count == 0) return (HealthLevel.Unknown, "沒有可判斷的項目");
        var worst = real.Max(i => i.Level);
        if (worst <= HealthLevel.Ok) return (HealthLevel.Ok, okText);
        var bad = real.Where(i => i.Level == worst).ToList();
        var head = string.Join("；", bad.Take(2).Select(i => string.IsNullOrEmpty(i.Why) ? i.Label : $"{i.Label}：{i.Why}"));
        return (worst, bad.Count > 2 ? $"{head}（另 {bad.Count - 2} 項）" : head);
    }

    /// <summary>防抖後換燈；force = 直接換（已確認離線）。換燈寫歷史、轉紅開異常卡、離開紅自動解除。</summary>
    private void Commit(HealthNode n, HealthLevel raw, string summary, DateTime now, bool force = false)
    {
        n.RawLevel = raw;
        n.UpdatedAt = now;
        n.Summary = summary;
        var target = n.Level;
        if (force || n.Level == HealthLevel.Unknown)
            target = raw;
        else if (raw != n.Level)
        {
            if (n.Pending != raw) { n.Pending = raw; n.PendingCount = 0; }
            n.PendingCount++;
            var need = raw > n.Level ? EscalateSamples : RecoverSamples;
            if (n.PendingCount >= need) target = raw;
        }
        else { n.Pending = HealthLevel.Unknown; n.PendingCount = 0; }

        if (target == n.Level) return;
        var from = n.Level;
        n.Level = target;
        n.Pending = HealthLevel.Unknown; n.PendingCount = 0;
        n.History.Insert(0, new HealthTransition(now, from, target, summary));
        if (n.History.Count > 30) n.History.RemoveAt(n.History.Count - 1);

        var key = IssueKey(n);
        if (target == HealthLevel.Bad)
            _issues.Raise(BuildIssue(n, summary));
        else if (from == HealthLevel.Bad && _issues.Has(key))
            _issues.Resolve(key, "auto");
    }

    private static string IssueKey(HealthNode n) => n.Kind switch
    {
        "switch" => "H02:switch", "control" => "H03:control", _ => $"H01:{n.Key[6..]}",
    };

    private static Issue BuildIssue(HealthNode n, string why)
    {
        var steps = new List<IssueStep>
        {
            new("按頂端燈列的這台，看是哪一項紅、原因與門檻", "nav:health", "看機台狀況"),
        };
        if (n.Kind == "agent")
            steps.Add(new("服務沒在跑或代理連不上 → 到系統狀態重啟 / 看 log", "nav:settings", "開系統狀態"));
        if (n.Kind == "switch")
            steps.Add(new("到交換機現場：看風扇 / 電源燈、摸模組溫度、聞有沒有焦味（副廠電口模組不回報溫度）"));
        steps.Add(new("硬體類（溫度、硬碟、風扇、電源）→ 排停機更換；收診斷包交給工程師", "diag", "收診斷包"));
        return new Issue
        {
            Key = IssueKey(n),
            Code = n.Kind switch { "switch" => "H02", "control" => "H03", _ => "H01" },
            Owner = IssueOwner.Engineer,
            Node = n.Key,
            Title = $"{n.Name} 機台狀況紅燈",
            What = why,
            Impact = n.Kind == "control" ? "Control 本身有問題，可能無法回應上位機或寫入 log / 配方。"
                   : "這台硬體或服務有立即風險；繼續跑貨可能中斷或結果不可信。",
            Steps = steps,
        };
    }
}
