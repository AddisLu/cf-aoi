using System;
using System.Collections.Concurrent;
using System.Collections.Generic;
using System.Linq;
using System.Text.Json.Nodes;
using System.Threading.Tasks;
using CfAoiControl.Models;
using CfAoiControl.Services;

namespace CfAoiControl.Controllers;

/// <summary>
/// 生產中的即時監看（2026-12-05；設計稿「主機離線：即時回報與處理」）：
///   心跳事件（ConnectionManager，2.5 s 一次）→ 第 1 次沒回應只記錄、連續 2 次 → P01 離線卡 + 三項自動診斷 → 依原因給步驟；
///   恢復 → 先重送配方（IP）/ 重新預熱（Grab），完成才解除 PendingReload（CF_READY 才回就緒）。
///   每 5 秒巡檢：P10 Spark 重啟過（started_at 變了）→ 自動重送配方；P03 取像中斷線（faulted_cams）。
/// </summary>
public sealed class ProductionMonitor
{
    private readonly AppServices _svc;
    private readonly Dictionary<string, long> _startedAt = new();
    private readonly ConcurrentDictionary<string, List<string>> _pending = new();   // 判離線前的紀錄
    private bool _busy;
    private readonly DateTime _started = DateTime.Now;
    private readonly TimeSpan _grace;
    private readonly HashSet<string> _startupReported = new();

    /// <summary>grace：Control 啟動後多久還連不上就開離線卡（啟動時就關著的主機不會有「連上 → 斷線」的翻轉事件）。</summary>
    public ProductionMonitor(AppServices svc, TimeSpan? grace = null) { _svc = svc; _grace = grace ?? TimeSpan.FromSeconds(15); }

    /// <summary>所有該連的節點名（主 / 額外 IP、主 / 額外 Grab；有設定位址的）。</summary>
    private IEnumerable<string> AllNodeNames()
    {
        var cfg = _svc.Config;
        var names = new List<string> { cfg.ActiveIpNode, "GrabA" };
        names.AddRange(cfg.ExtraIpNodes);
        names.AddRange(cfg.ExtraGrabNodes);
        return names.Where(n => !string.IsNullOrEmpty(n) && cfg.Nodes.ContainsKey(n)).Distinct();
    }

    private string Label(string node) =>
        _svc.NodeLabels.TryGetValue(node, out var l) ? l :
        node == "GrabA" ? "Grab" : node == _svc.Config.ActiveIpNode ? "ip" : node;
    private bool IsGrab(string node) => node == "GrabA" || _svc.Config.ExtraGrabNodes.Contains(node);
    private string Addr(string node) => _svc.Config.Nodes.TryGetValue(node, out var n) ? $"{n.Host}:{n.Port}" : "未設定";
    private static string Now => DateTime.Now.ToString("HH:mm:ss.f");

    /// <summary>心跳單次沒回應（還不判離線）。</summary>
    public void OnHeartbeatMissed(string node, int n)
    {
        if (string.IsNullOrEmpty(node)) return;
        var list = _pending.GetOrAdd(node, _ => new List<string>());
        lock (list) list.Add($"{Now}  沒回應（第 {n} 次）— 只記錄，還不判離線");
    }

    /// <summary>連線狀態翻轉（心跳執行緒呼叫；這裡只排工作，不阻塞心跳）。</summary>
    public void OnLinkChanged(string node, bool up) => _ = Task.Run(() => up ? OnUpAsync(node) : OnDownAsync(node));

    private async Task OnDownAsync(string node, string why = "")
    {
        if (string.IsNullOrEmpty(node)) return;
        var issue = Issues.P01(node, Label(node), Addr(node), IsGrab(node));
        if (_pending.TryRemove(node, out var early)) lock (early) issue.Timeline.AddRange(early);
        issue.Timeline.Add(why.Length > 0 ? $"{Now}  {why}" : $"{Now}  連續 2 次沒回應 → 判離線：主控台通知、上位機問就緒改回未就緒");
        _svc.Issues.Raise(issue);
        _svc.PendingReload.TryRemove(node, out _);
        try { await AutoRecoverAsync(node); }
        catch (Exception ex) { _svc.Issues.Note($"P01:{node}", $"自動啟動失敗：{ex.Message}"); }
        try
        {
            var d = await OfflineDiagnoser.RunAsync(_svc, node);
            if (_svc.Connection.IsNodeConnected(node)) return;           // 檢查期間已恢復
            var full = Issues.P01(node, Label(node), Addr(node), IsGrab(node), d);
            full.Timeline.Add($"{Now}  自動檢查：{d.Summary}");
            _svc.Issues.Update(full);
            _svc.Log.Warn($"[離線] {Label(node)}：{d.Summary}（{d.Kind}）");
        }
        catch (Exception ex) { _svc.Issues.Note($"P01:{node}", $"自動檢查失敗：{ex.Message}"); }
    }

    private async Task OnUpAsync(string node)
    {
        if (string.IsNullOrEmpty(node)) return;
        _pending.TryRemove(node, out _);
        bool wasDown = _svc.Issues.Has($"P01:{node}");
        if (!wasDown) return;                                            // 啟動時第一次連上：不是恢復
        _svc.Issues.Note($"P01:{node}", "已重新連上 → 重送配方 / 重新預熱，完成才回就緒");
        _svc.PendingReload[node] = DateTime.Now;
        var (ok, err) = await ReloadAsync(node);
        _svc.PendingReload.TryRemove(node, out _);
        if (ok)
        {
            _svc.Issues.Note($"P01:{node}", "恢復完成");
            _svc.Issues.Resolve($"P01:{node}");
            _svc.Log.Info($"[恢復] {Label(node)} 已恢復{(_svc.LastLoad is { } l ? $"，配方 {l.Recipe} 已重送" : "")}");
        }
        else
        {
            _svc.Issues.Note($"P01:{node}", $"恢復後重送失敗：{err}");
            _svc.Log.Error($"[恢復] {Label(node)} 連上了但重送失敗：{err}");
        }
    }

    // ── 自動啟動 / 重開（2026-12-09）────────────────────────────────────────
    private readonly ConcurrentDictionary<string, DateTime> _autoTried = new();
    public static TimeSpan AutoCooldown { get; set; } = TimeSpan.FromMinutes(5);
    public static TimeSpan AutoRestartWindow { get; set; } = TimeSpan.FromMinutes(5);   // Control 剛開的這段時間才會自動重開「在跑但連不上」的服務
    private const int AutoStartWaitS = 45;                                               // 送出啟動後多久內不開離線卡（等服務起來）

    private AgentConfig? AgentFor(string node)
    {
        var cfg = _svc.Config;
        var agentName = _svc.NodeAgents.TryGetValue(node, out var an) ? an : "";
        var host = cfg.Nodes.TryGetValue(node, out var nc) ? nc.Host : "";
        return cfg.Agents.FirstOrDefault(x => x.Name == agentName && agentName.Length > 0) ?? cfg.Agents.FirstOrDefault(x => x.Host == host);
    }

    /// <summary>
    /// 連不上的節點：問該台節點代理 → 主程式沒在跑 → 啟動；在跑但連不上（且代理和程式同一個位址 = 網路是通的）→
    /// Control 剛開 5 分鐘內重開一次。代理也連不上 / 代理走別條網路才連得到 → 不動程式（是網路或沒開機），交給離線卡。
    /// 每台 5 分鐘最多試一次，不會一直重開。回傳是否有送出動作。
    /// </summary>
    public async Task<bool> AutoRecoverAsync(string node)
    {
        if (AgentFor(node) is not { } a || !a.AutoStart) return false;
        if (_svc.Connection.Maintenance.ContainsKey(node)) return false;          // 備份還原 / 換版中：不插手
        if (_autoTried.TryGetValue(node, out var last) && DateTime.Now - last < AutoCooldown) return false;
        _autoTried[node] = DateTime.Now;
        var key = $"P01:{node}";
        void Note(string t) { _svc.Issues.Note(key, t); _svc.Log.Info($"[自動啟動] {Label(node)}：{t}"); }
        var client = new AgentClient(a.Host, a.Port);
        JsonNode? st;
        try { st = await client.StatusAsync(); }   // CallAsync 已經取出 data
        catch (Exception ex) { Note($"連不上 {a.Name} 的節點代理（{a.Host}:{a.Port}，{ex.Message}）→ 主機可能沒開機或網路不通，不自動處理"); return false; }
        if (st?["services"] is not JsonArray svcArr)
        { Note($"{a.Name} 的節點代理沒回服務清單 → 不自動處理"); return false; }
        var svcs = svcArr.OfType<JsonObject>()
            .Select(o => (Unit: (string?)o["unit"] ?? "", Active: (string?)o["active"] ?? "")).ToList();
        bool grab = IsGrab(node);
        var unit = a.MainUnit.Length > 0 ? a.MainUnit : grab ? "cfaoi-grab" : "cfaoi-ip-production";
        // ip：生產 / 手動 / 調參三個服務互斥，任一個在跑就算主程式有開（不另起一個）
        var running = svcs.Where(s => s.Active == "active" && (grab ? s.Unit == unit : s.Unit.StartsWith("cfaoi-ip-"))).Select(s => s.Unit).ToList();
        if (running.Count == 0)
        {
            // 2026-12-09 Addis：在機台上按「CF-AOI 關閉」後 10 秒又被 Control 開回來 → 有人正常關掉的（inactive）不自動開；
            // 只有當掉（failed）或 Control 剛開的這段時間（開機後帶起全部）才自動啟動
            var mainActive = svcs.FirstOrDefault(s => s.Unit == unit).Active ?? "";
            bool crashed = mainActive == "failed";
            if (!crashed && DateTime.Now - _started > AutoRestartWindow)
            {
                Note($"{a.Name} 的 {unit} 已正常關閉（可能是有人在機台上按了關閉）→ 不自動開；要開請到「系統設定 → 系統狀態」按啟動");
                return false;
            }
            Note($"{a.Name} 的 {unit} {(crashed ? "異常結束" : "沒在跑（Control 剛開）")} → 經節點代理自動啟動");
            await client.ServiceAsync(unit, "start");
            Note($"已啟動 {unit}，等它連回來");
            return true;
        }
        var nodeHost = _svc.Config.Nodes.TryGetValue(node, out var nc) ? nc.Host : "";
        if (!string.Equals(nodeHost, a.Host, StringComparison.OrdinalIgnoreCase))
        { Note($"{running[0]} 在跑，但 {Addr(node)} 連不上（代理走 {a.Host} 才連得到）→ 是網路 / 網路線問題，不重開程式"); return false; }
        if (DateTime.Now - _started > AutoRestartWindow)
        { Note($"{running[0]} 在跑但 {Addr(node)} 沒回應 → 生產中不自動重開，請按「重新啟動服務」"); return false; }
        // 2026-12-09 事故：同時開了兩個 Control，互相搶連線 → 雙方都以為「在跑但沒回應」→ 輪流把四台重開好幾次。
        // 程式埠還收得到連線（沒被拒絕）= 程式活著，多半是另一個 Control 佔著 → 不重開，只提示
        if (!await ConnectionManager.PortRefusedAsync(nodeHost, _svc.Config.Nodes[node].Port))
        { Note($"{running[0]} 在跑、{Addr(node)} 也連得上，只是不回這台 Control → 可能另一台電腦 / 另一個 Control 正連著它；不自動重開，請確認只開了一個 Control"); return false; }
        Note($"{running[0]} 在跑但 {Addr(node)} 沒回應 → Control 剛開，自動重開一次");
        await client.ServiceAsync(running[0], "restart");
        return true;
    }

    /// <summary>恢復後重送：IP → 配方（只送這台）；Grab → LOAD_RECIPE + 重新預熱（帶停用相機）。沒載過配方 → 不用重送。</summary>
    public async Task<(bool Ok, string Error)> ReloadAsync(string node)
    {
        if (_svc.LastLoad is not { } last) return (true, "");
        try
        {
            if (IsGrab(node))
            {
                var g = _svc.Connection.AllGrabs().FirstOrDefault(x => x.Name == node);
                if (g.Client is null) return (false, "找不到這台 Grab");
                await g.Client.LoadRecipeAsync(last.Recipe, last.PanelId);
                var dis = _svc.Config.Grab.BypassCcds.ToList();
                var arm = await g.Client.GrabArmAsync(dis, UpstreamWiring.CamCountFor(_svc, node, dis));
                return arm?["status"]?.GetValue<string>() == "OK" || UpstreamWiring.IsAllDisabled(arm) ? (true, "") : (false, UpstreamWiring.ArmReason(arm));
            }
            var store = _svc.RecipeStore;
            if (store.SelectedRecipe != last.Recipe) store.Select(last.Recipe);
            var xml = _svc.Recipes.ToXmlString(store.Recipe);
            return await UpstreamWiring.LoadRecipeAllAsync(_svc, last.Recipe, last.PanelId, xml,
                store.RecipeSaving.BuildRecipeSavingJson(), node);
        }
        catch (Exception ex) { return (false, ex.Message); }
    }

    /// <summary>
    /// Grab 已預熱但和 ip 的影像連線（RDMA）斷了（例：ip 重啟）→ 自動送 GRAB_ARM 重連，相機不重開（2026-12-25）。
    /// 原本要等下一次 CF_LOAD_RECIPE 才會重連；配方只送一次時，之後每片影像都會丟掉。
    /// 沒預熱（人員停掉 / CF_STOP）或取像中不動；舊版 Grab 沒有 rdma_ok 欄位 → 不判。
    /// </summary>
    public async Task RelinkAsync(string node, GrabClient grab, JsonNode? health)
    {
        if ((bool?)health?["armed"] != true || (bool?)health?["rdma_ok"] is not { } linked) { _svc.GrabLinkDown.TryRemove(node, out _); return; }
        if (linked) { _svc.GrabLinkDown.TryRemove(node, out _); return; }
        if (((int?)health["running"] ?? 0) > 0) return;
        if (_svc.GrabLinkDown.TryAdd(node, DateTime.Now))
            _svc.Log.Warn($"[重連] {Label(node)} 和 ip 的影像連線斷了 → 自動重連");
        if (!_svc.Connection.AllIps().Any(i => _svc.Connection.IsNodeConnected(i.Name))) return;   // ip 還沒回來，下次巡檢再試
        var dis = _svc.Config.Grab.BypassCcds.ToList();
        var arm = await grab.GrabArmAsync(dis, UpstreamWiring.CamCountFor(_svc, node, dis));
        if ((string?)arm?["status"] == "OK")
        {
            _svc.GrabLinkDown.TryRemove(node, out _);
            _svc.Issues.Resolve("P02");
            _svc.Log.Info($"[重連] {Label(node)} 影像連線已恢復");
        }
        else _svc.Log.Warn($"[重連] {Label(node)} 還連不上（{UpstreamWiring.ArmReason(arm)}），5 秒後再試");
    }

    /// <summary>每 5 秒巡檢（GUI timer）。</summary>
    public async Task TickAsync()
    {
        if (_busy) return;
        _busy = true;
        try
        {
            var c = _svc.Connection;
            // ── 啟動時就連不上的節點（沒有翻轉事件）→ 寬限期過後開離線卡 ──
            // ── 開 Control 後連不上的節點：先自動把那台的程式帶起來（不先亮紅燈），等 45 秒還是連不上才開離線卡 ──
            if (DateTime.Now - _started > TimeSpan.FromSeconds(4))
                foreach (var n in AllNodeNames())
                    if (!c.IsNodeConnected(n) && !c.Suspended.ContainsKey(n) && !_autoTried.ContainsKey(n))
                        try { await AutoRecoverAsync(n); } catch (Exception ex) { _svc.Log.Warn($"[自動啟動] {Label(n)}：{ex.Message}"); }
            if (DateTime.Now - _started > _grace)
                foreach (var n in AllNodeNames())
                    if (!c.IsNodeConnected(n) && !c.Suspended.ContainsKey(n) && !_svc.Issues.Has($"P01:{n}")
                        && !(_autoTried.TryGetValue(n, out var t0) && DateTime.Now - t0 < TimeSpan.FromSeconds(AutoStartWaitS))
                        && _startupReported.Add(n))
                        await OnDownAsync(n, $"Control 啟動後仍連不上（已先試過自動啟動）→ 判離線");
            // ── P10 Spark 重啟過 ──
            foreach (var (name, ip) in c.AllIps())
            {
                if (!c.IsNodeConnected(name)) continue;
                JsonNode? d;
                try { d = (await ip.GetStatusAsync())?["data"]; } catch { continue; }
                var started = (long?)d?["started_at"];
                if (started is null) continue;                       // 舊版 IP 沒這欄 → 不判
                if (_startedAt.TryGetValue(name, out var prev) && prev != started.Value)
                {
                    _svc.Issues.Raise(Issues.P10(Label(name)));
                    _svc.PendingReload[name] = DateTime.Now;
                    var (ok, err) = await ReloadAsync(name);
                    _svc.PendingReload.TryRemove(name, out _);
                    _svc.Issues.Note($"P10:{Label(name)}",
                        !ok ? $"自動重送配方失敗：{err}"
                        : _svc.LastLoad is null ? "Control 這次啟動後還沒載過配方（上位機未送 CF_LOAD_RECIPE），沒有配方可重送"
                        : "已自動重送配方");
                }
                _startedAt[name] = started.Value;
            }
            // ── P03 取像中斷線（每台 Grab）──
            foreach (var (gname, grab) in c.AllGrabs())
            {
                if (!c.IsNodeConnected(gname)) continue;
                try
                {
                    var g = (await grab.CheckHealthAsync())?["data"];
                    await RelinkAsync(gname, grab, g);
                    foreach (var f in g?["faulted_cams"] as JsonArray ?? new JsonArray())
                    {
                        int cam; string err = "";
                        if (f is JsonObject o) { cam = (int?)o["cam_id"] ?? -1; err = (string?)o["error"] ?? (string?)o["reason"] ?? ""; }
                        else { try { cam = f?.GetValue<int>() ?? -1; } catch { cam = -1; } }
                        if (cam >= 0) _svc.Issues.Raise(Issues.P03(cam, err));
                    }
                }
                catch { /* 心跳另外判斷線 */ }
            }
        }
        finally { _busy = false; }
    }
}
