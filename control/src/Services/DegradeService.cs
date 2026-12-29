using System;
using System.Collections.Generic;
using System.Linq;
using System.Text.Json.Nodes;
using System.Threading.Tasks;
using CfAoiControl.Controllers;
using CfAoiControl.Models;

namespace CfAoiControl.Services;

/// <summary>降級前檢查的一項。Warn = 可以做但要知道（例：節拍變慢）。</summary>
public sealed record PreCheck(string Name, bool Ok, string Note, bool Warn = false);

public sealed class DegradePlan
{
    public string Kind { get; init; } = "";            // cams | spark | grab
    public string DeadNode { get; init; } = "";
    public string AliveNode { get; init; } = "";
    public List<PreCheck> Checks { get; } = new();
    public List<int> Cams { get; init; } = new();       // cams：要停用的相機
    public string Summary { get; set; } = "";
    public string LoadText { get; set; } = "";
    public bool CanExecute => Checks.Count > 0 && Checks.All(c => c.Ok);
}

/// <summary>
/// 降級運轉（2026-12-05，設計稿「降級運轉：缺相機 / 缺 Grab / 缺 Spark 時快速回復」）：
///   A 停用相機：缺的相機加進略過清單（Grab.BypassCcds）→ 全部 Grab 重新預熱（帶 disabled）→ 每片在「未檢 CCD」回報上位機。
///   C 單 Spark：死掉那台負責的相機改送活著那台（第二個接收埠 AltRdmaDest）→ 改寫送圖路由、重啟受影響的 Grab → 暫停死掉的節點。
///   B 單 Grab：活著那台主機另開接替程式（AltUnit / AltNode），先確認它看得到另一排的相機。
/// 規則：先檢查再做（CanExecute = 全部通過）；只在兩片之間切；恢復要人按（RestoreAsync）；每一步寫 log。
/// 代理呼叫可注入（selftest 用假代理）。
/// </summary>
public sealed class DegradeService
{
    private readonly AppServices _svc;
    private readonly Func<string, AgentClient?> _agent;      // 代理名 → client
    private readonly Func<MachineSetupModel> _model;
    public string? ConfigBasePath { get; set; }

    /// <summary>降級狀態（記憶體；Control 重開 = 回正常配置，停用相機例外：寫在 appsettings）。</summary>
    public string SparkDown { get; private set; } = "";
    public string SparkTakeover { get; private set; } = "";
    public string GrabDown { get; private set; } = "";
    public string GrabTakeover { get; private set; } = "";
    private string _origActiveIp = "";
    public DateTime? Since { get; private set; }

    public DegradeService(AppServices svc, Func<string, AgentClient?> agentOf, Func<MachineSetupModel> model)
    { _svc = svc; _agent = agentOf; _model = model; }

    public bool Active => SparkDown.Length > 0 || GrabDown.Length > 0 || _svc.Config.Grab.BypassCcds.Count > 0;

    public string StateText()
    {
        var parts = new List<string>();
        if (_svc.Config.Grab.BypassCcds.Count > 0)
            parts.Add($"停用 {string.Join("、", _svc.Config.Grab.BypassCcds.OrderBy(x => x).Select(c => $"CCD{c:00}"))}");
        if (SparkDown.Length > 0) parts.Add($"{Label(SparkDown)} 的相機改由 {Label(SparkTakeover)} 計算");
        if (GrabDown.Length > 0) parts.Add($"{Label(GrabDown)} 的相機改由 {Label(GrabTakeover)} 取像");
        return string.Join(" ・ ", parts) + (Since is { } t ? $" ・ 自 {t:HH:mm}" : "");
    }

    private string Label(string node) => _svc.NodeLabels.TryGetValue(node, out var l) ? l : node;

    // ══ A 停用相機 ══════════════════════════════════════════
    /// <summary>找出缺的相機：裝機設定裡綁在這台 Grab 的相機 − Grab LIST_CAMERAS 看到的。</summary>
    public async Task<DegradePlan> PlanDisableCamsAsync()
    {
        var m = _model();
        var missing = new List<int>();
        var plan = new DegradePlan { Kind = "cams" };
        foreach (var (name, grab) in _svc.Connection.AllGrabs())
        {
            var host = m.Grabs.FirstOrDefault(g => g.Node == name);
            var expected = m.Cameras.Where(c => c.Bound && c.Camera <= m.Total &&
                                                (host is null || SetupPlanner.GrabOf(m, c) == host.Agent)).Select(c => c.Camera).ToHashSet();
            try
            {
                var seen = (await grab.ListCamerasAsync() ?? new()).Where(c => c.Bound).Select(c => c.CamId).ToHashSet();
                var miss = expected.Where(c => !seen.Contains(c) && !_svc.Config.Grab.BypassCcds.Contains(c)).OrderBy(c => c).ToList();
                missing.AddRange(miss);
                plan.Checks.Add(new PreCheck($"{Label(name)} 列舉相機", true,
                    miss.Count == 0 ? $"{seen.Count} 台都在" : $"看到 {seen.Count} 台，少了 {string.Join("、", miss.Select(c => $"CCD{c:00}"))}"));
            }
            catch (Exception ex) { plan.Checks.Add(new PreCheck($"{Label(name)} 列舉相機", false, $"連不上（{ex.Message}）")); }
        }
        var p = new DegradePlan { Kind = "cams", Cams = missing.Distinct().OrderBy(c => c).ToList() };
        p.Checks.AddRange(plan.Checks);
        int total = _svc.Config.Grab.BypassCcds.Count + p.Cams.Count;
        if (total > 3) p.Checks.Add(new PreCheck("停用台數", true, $"停用後共 {total} 台不檢（超過 3 台，漏檢範圍變大）", Warn: true));
        p.Summary = p.Cams.Count == 0 ? "沒有找到缺的相機" : $"停用 {string.Join("、", p.Cams.Select(c => $"CCD{c:00}"))}：其他相機照常，這幾台每片在「未檢 CCD」回報上位機";
        return p;
    }

    public async Task<(bool Ok, string Message)> DisableCamsAsync(IEnumerable<int> cams)
    {
        var list = _svc.Config.Grab.BypassCcds.Concat(cams).Distinct().OrderBy(c => c).ToList();
        _svc.Config.Grab.BypassCcds.Clear();
        _svc.Config.Grab.BypassCcds.AddRange(list);
        ConfigLoader.SaveBypassCcds(list, ConfigBasePath);
        Since ??= DateTime.Now;
        _svc.Log.Warn($"[降級] 停用相機：{string.Join("、", cams.Select(c => $"CCD{c:00}"))}（目前停用 {list.Count} 台）");
        return await RearmAsync("停用相機");
    }

    public async Task<(bool Ok, string Message)> EnableCamAsync(int cam)
    {
        var list = _svc.Config.Grab.BypassCcds.Where(c => c != cam).ToList();
        _svc.Config.Grab.BypassCcds.Clear();
        _svc.Config.Grab.BypassCcds.AddRange(list);
        ConfigLoader.SaveBypassCcds(list, ConfigBasePath);
        if (!Active) Since = null;
        _svc.Log.Info($"[降級] 恢復 CCD{cam:00}");
        return await RearmAsync($"恢復 CCD{cam:00}");
    }

    /// <summary>上位機載過配方 → 立刻重新預熱（下一片生效）；沒載過 → 下次 CF_LOAD_RECIPE 自然帶上。</summary>
    private async Task<(bool, string)> RearmAsync(string what)
    {
        if (_svc.LastLoad is not { } last) return (true, $"{what}：已設定，下一片起生效");
        var (ok, err) = await UpstreamWiring.ArmAllAsync(_svc, last.Recipe, last.PanelId);
        return ok ? (true, $"{what}：已重新預熱，下一片起生效") : (false, $"{what}：已設定，但重新預熱失敗：{err}");
    }

    // ══ C 單 Spark ═════════════════════════════════════════
    public async Task<DegradePlan> PlanSingleSparkAsync(string deadNode)
    {
        var m = _model();
        var dead = m.Sparks.FirstOrDefault(s => s.Node == deadNode);
        var alive = m.Sparks.FirstOrDefault(s => s.Node != deadNode);
        var plan = new DegradePlan { Kind = "spark", DeadNode = deadNode, AliveNode = alive?.Node ?? "" };
        if (dead is null || alive is null)
        {
            plan.Checks.Add(new PreCheck("另一台 ip", false, "裝機設定 ② 只有一台 ip，沒有可以接手的"));
            return plan;
        }
        plan.Checks.Add(new PreCheck($"{Label(alive.Node)} 線上", _svc.Connection.IsNodeConnected(alive.Node),
                                     _svc.Connection.IsNodeConnected(alive.Node) ? "連線中" : "也離線了"));
        // 哪些 Grab 原本送 dead → 要改送 alive 的第二個接收埠
        var movingGrabs = SetupPlanner.Active(m).Where(c => c.Spark == dead.Id).Select(c => SetupPlanner.GrabOf(m, c)).Distinct().ToList();
        var aliveGrabs = SetupPlanner.Active(m).Where(c => c.Spark == alive.Id).Select(c => SetupPlanner.GrabOf(m, c)).Distinct().ToList();
        bool needAlt = movingGrabs.Any(g => !aliveGrabs.Contains(g));
        if (needAlt)
            plan.Checks.Add(new PreCheck($"{Label(alive.Node)} 第二個接收埠", SetupPlanner.DestOk(alive.AltRdmaDest),
                SetupPlanner.DestOk(alive.AltRdmaDest) ? alive.AltRdmaDest : "沒設定（一個接收端只能接一台 Grab）→ 裝機設定 ② 填「備援接收埠」"));
        var altHost = (needAlt ? alive.AltRdmaDest : alive.RdmaDest).Split(':')[0];
        if (!System.Net.IPAddress.TryParse(altHost, out _))
        {
            plan.Checks.Add(new PreCheck($"{Label(alive.Node)} 送圖位址", false, "沒設定 → 裝機設定 ② 填這台 ip 的送圖位址"));
            movingGrabs.Clear();
        }
        foreach (var g in movingGrabs)
        {
            var a = _agent(g);
            if (a is null) { plan.Checks.Add(new PreCheck($"{g} → {Label(alive.Node)}", false, "找不到這台 Grab 的節點代理")); continue; }
            try
            {
                var r = await a.NetTestAsync(new[] { (altHost, 0) });
                var res = (r?["results"] as JsonArray)?.FirstOrDefault();
                bool ok = (bool?)res?["ok"] ?? false;
                plan.Checks.Add(new PreCheck($"{g} → {Label(alive.Node)} 網路", ok,
                    ok ? $"{altHost} 通（{(double?)res?["avg_ms"] ?? 0:0.0} ms）" : $"{altHost} 不通 → 這兩台之間要先接好 RDMA 線"));
            }
            catch (Exception ex) { plan.Checks.Add(new PreCheck($"{g} → {Label(alive.Node)} 網路", false, $"測不了（{ex.Message}）")); }
        }
        if (alive.AltUnit.Length > 0 && needAlt)
            plan.Checks.Add(new PreCheck("第二個接收服務", true, $"切換時啟動 {alive.AltUnit}"));
        if (_agent(alive.Agent) is { } sa)
        {
            try
            {
                var r = await sa.ResourceAsync();
                double mem = (double?)r?["mem_used_pct"] ?? 0;
                plan.Checks.Add(new PreCheck($"{Label(alive.Node)} 記憶體", mem < 85, $"目前 {mem:0}%（需 < 85%）"));
            }
            catch { plan.Checks.Add(new PreCheck($"{Label(alive.Node)} 記憶體", true, "讀不到（略過）", Warn: true)); }
        }
        // 負載：全部相機都給 alive
        var sim = MachineSetupModel.FromJson(m.ToJson());
        foreach (var c in SetupPlanner.Active(sim)) c.Spark = alive.Id;
        var ld = SetupPlanner.Estimate(sim).First(l => l.Id == alive.Id);
        plan.LoadText = $"{ld.Cams} 台、預估負載 {ld.LoadPct:0}%、每片 {ld.PanelS:0.0} / 節拍 {ld.TaktS:0} s" +
                        (ld.Level == "over" ? $"（掃描完約 {ld.LagS:0} s 才出完，會變慢但不漏檢）" : "");
        plan.Checks.Add(new PreCheck("負載", true, plan.LoadText, Warn: ld.Level != "ok"));
        plan.Summary = $"{Label(deadNode)} 負責的相機改由 {Label(alive.Node)} 計算";
        return plan;
    }

    public async Task<(bool Ok, string Message)> ExecuteSingleSparkAsync(DegradePlan plan)
    {
        if (_svc.Config.Grab.Side.Length > 0) return (false, "另一組正由另一台 Control 操作，不能接手");
        if (!plan.CanExecute) return (false, "檢查沒全部通過，不能切換");
        var m = _model();
        var dead = m.Sparks.First(s => s.Node == plan.DeadNode);
        var alive = m.Sparks.First(s => s.Node == plan.AliveNode);
        var log = new List<string>();
        // 1) 第二個接收服務
        if (alive.AltUnit.Length > 0 && _agent(alive.Agent) is { } sa)
        {
            try { await sa.ServiceAsync(alive.AltUnit, "start"); log.Add($"✓ 啟動 {alive.AltUnit}"); }
            catch (Exception ex) { return (false, $"啟動 {alive.AltUnit} 失敗：{ex.Message}"); }
        }
        // 2) 路由：原本送 dead 的相機 → alive（不同 Grab 用第二個接收埠）
        var sim = MachineSetupModel.FromJson(m.ToJson());
        var aliveGrabs = SetupPlanner.Active(m).Where(c => c.Spark == alive.Id).Select(c => SetupPlanner.GrabOf(m, c)).Distinct().ToHashSet();
        var altSpark = new SparkUnit { Id = alive.Id + "-alt", Node = alive.Node, RdmaDest = alive.AltRdmaDest };
        sim.Sparks.Add(altSpark);
        foreach (var c in SetupPlanner.Active(sim).Where(c => c.Spark == dead.Id))
            c.Spark = aliveGrabs.Contains(SetupPlanner.GrabOf(sim, c)) ? alive.Id : altSpark.Id;
        var routes = SetupPlanner.BuildRoutes(sim);
        var movedGrabs = SetupPlanner.Active(m).Where(c => c.Spark == dead.Id).Select(c => SetupPlanner.GrabOf(m, c)).Distinct().ToList();
        foreach (var g in movedGrabs)
        {
            var a = _agent(g);
            if (a is null || !routes.TryGetValue(g, out var map)) { log.Add($"✗ {g}：沒有代理或路由"); continue; }
            try
            {
                await a.RoutesSetAsync(map);
                await a.ServiceAsync("cfaoi-grab", "restart");
                log.Add($"✓ {g}：送圖改到 {Label(alive.Node)}，已重啟取像服務");
            }
            catch (Exception ex) { return (false, string.Join("；", log.Append($"✗ {g}：{ex.Message}"))); }
        }
        // 3) Control：暫停 dead、主 IP 改 alive
        _origActiveIp = _svc.Config.ActiveIpNode;
        _svc.Connection.Suspended[plan.DeadNode] = true;
        SparkDown = plan.DeadNode; SparkTakeover = plan.AliveNode; Since ??= DateTime.Now;
        _svc.Issues.Note($"P01:{plan.DeadNode}", $"已降級：改由 {Label(plan.AliveNode)} 計算");
        _svc.Log.Warn($"[降級] {Label(plan.DeadNode)} 停用，相機改由 {Label(plan.AliveNode)} 計算：{string.Join("；", log)}");
        return (true, string.Join("；", log) + "。Grab 重啟後下一片生效（約 10 秒）");
    }

    // ══ B 單 Grab ═════════════════════════════════════════
    public async Task<DegradePlan> PlanSingleGrabAsync(string deadNode)
    {
        var m = _model();
        var dead = m.Grabs.FirstOrDefault(g => g.Node == deadNode);
        var alive = m.Grabs.FirstOrDefault(g => g.Node != deadNode);
        var plan = new DegradePlan { Kind = "grab", DeadNode = deadNode, AliveNode = alive?.Node ?? "" };
        if (dead is null || alive is null)
        {
            plan.Checks.Add(new PreCheck("另一台 Grab", false, "裝機設定只有一台 Grab，沒有可以接手的"));
            return plan;
        }
        plan.Checks.Add(new PreCheck($"{Label(alive.Node)} 線上", _svc.Connection.IsNodeConnected(alive.Node),
                                     _svc.Connection.IsNodeConnected(alive.Node) ? "連線中" : "也離線了"));
        plan.Checks.Add(new PreCheck("接替用的取像程式", alive.AltNode.Length > 0 && alive.AltUnit.Length > 0,
            alive.AltNode.Length > 0 ? $"{alive.AltUnit}（{alive.AltNode}）" : "沒設定 → 這台主機要先裝好接替程式（工程師，裝機時一次）"));
        var expected = m.Cameras.Where(c => c.Bound && c.Camera <= m.Total && SetupPlanner.GrabOf(m, c) == dead.Agent)
                                .Select(c => c.Mac).ToHashSet();
        if (_agent(alive.Agent) is { } a)
        {
            try
            {
                var r = await a.CamNetDiscoverAsync();
                var seen = (r?["devices"] as JsonArray ?? new JsonArray()).OfType<JsonObject>()
                            .Select(d => ((string?)d["mac"] ?? "").ToLowerInvariant()).ToHashSet();
                int n = expected.Count(seen.Contains);
                plan.Checks.Add(new PreCheck($"看得到{(dead.Row == "down" ? "下排" : "上排")}相機", expected.Count > 0 && n == expected.Count,
                    $"掃到 {n} / {expected.Count} 台" + (n < expected.Count ? "（那一排的交換機要接到這台 Grab）" : "")));
            }
            catch (Exception ex) { plan.Checks.Add(new PreCheck("看得到另一排相機", false, $"掃描失敗（{ex.Message}）")); }
        }
        else plan.Checks.Add(new PreCheck("看得到另一排相機", false, "找不到這台 Grab 的節點代理"));
        // 頻寬：兩排相機都進這台主機的相機網卡
        var mp = m.Machine;
        double gbps = m.Total * mp.FrameMB * 8 / 1000.0 / Math.Max(0.001, mp.FramePeriodS);
        plan.Checks.Add(new PreCheck("相機網卡頻寬", gbps < 90, $"{m.Total} 台約 {gbps:0} Gb/s（100 Gb/s 網卡）", Warn: gbps > 70));
        plan.Summary = $"{Label(deadNode)} 的相機改由 {Label(alive.Node)} 上的接替程式取像";
        return plan;
    }

    public async Task<(bool Ok, string Message)> ExecuteSingleGrabAsync(DegradePlan plan)
    {
        if (_svc.Config.Grab.Side.Length > 0) return (false, "另一組正由另一台 Control 操作，不能接手");
        if (!plan.CanExecute) return (false, "檢查沒全部通過，不能切換");
        var m = _model();
        var alive = m.Grabs.First(g => g.Node == plan.AliveNode);
        var a = _agent(alive.Agent);
        if (a is null) return (false, "找不到接手 Grab 的節點代理");
        try { await a.ServiceAsync(alive.AltUnit, "start"); }
        catch (Exception ex) { return (false, $"啟動 {alive.AltUnit} 失敗：{ex.Message}"); }
        _svc.Connection.Suspended[plan.DeadNode] = true;
        _svc.Connection.AddGrabNode(alive.AltNode);
        GrabDown = plan.DeadNode; GrabTakeover = alive.AltNode; Since ??= DateTime.Now;
        _svc.Log.Warn($"[降級] {Label(plan.DeadNode)} 停用，改由 {alive.AltNode}（{alive.AltUnit}）取像");
        return (true, $"已啟動 {alive.AltUnit}，等它連上後下一片生效");
    }

    // ══ 恢復 ═══════════════════════════════════════════════
    /// <summary>恢復正常配置（停用的相機另外個別恢復）：路由回正常、重啟受影響 Grab、取消暫停。</summary>
    public async Task<(bool Ok, string Message)> RestoreAsync()
    {
        var log = new List<string>();
        var m = _model();
        if (SparkDown.Length > 0)
        {
            var routes = SetupPlanner.BuildRoutes(m);
            foreach (var (g, map) in routes)
            {
                var a = _agent(g);
                if (a is null) continue;
                try { await a.RoutesSetAsync(map); await a.ServiceAsync("cfaoi-grab", "restart"); log.Add($"✓ {g} 路由恢復"); }
                catch (Exception ex) { log.Add($"✗ {g}：{ex.Message}"); }
            }
            var alive = m.Sparks.FirstOrDefault(s => s.Node == SparkTakeover);
            if (alive is { AltUnit.Length: > 0 } && _agent(alive.Agent) is { } sa)
                try { await sa.ServiceAsync(alive.AltUnit, "stop"); log.Add($"✓ 停止 {alive.AltUnit}"); } catch { }
            _svc.Connection.Suspended.TryRemove(SparkDown, out _);
            SparkDown = SparkTakeover = "";
        }
        if (GrabDown.Length > 0)
        {
            var alive = m.Grabs.FirstOrDefault(g => g.AltNode == GrabTakeover);
            if (alive is not null && _agent(alive.Agent) is { } ga)
                try { await ga.ServiceAsync(alive.AltUnit, "stop"); log.Add($"✓ 停止 {alive.AltUnit}"); } catch { }
            _svc.Connection.Suspended[GrabTakeover] = true;
            _svc.Connection.Suspended.TryRemove(GrabDown, out _);
            GrabDown = GrabTakeover = "";
        }
        if (!Active) Since = null;
        _svc.Log.Info($"[降級] 恢復正常配置：{string.Join("；", log)}");
        return (log.All(l => !l.StartsWith("✗")), log.Count == 0 ? "已是正常配置" : string.Join("；", log));
    }
}
