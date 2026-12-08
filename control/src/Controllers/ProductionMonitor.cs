using System;
using System.Collections.Concurrent;
using System.Collections.Generic;
using System.Linq;
using System.Text.Json.Nodes;
using System.Threading.Tasks;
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
        node == "GrabA" ? "Grab" : node == _svc.Config.ActiveIpNode ? "Spark（IP）" : node;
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
                return arm?["status"]?.GetValue<string>() == "OK" ? (true, "") : (false, UpstreamWiring.ArmReason(arm));
            }
            var store = _svc.RecipeStore;
            if (store.SelectedRecipe != last.Recipe) store.Select(last.Recipe);
            var xml = _svc.Recipes.ToXmlString(store.Recipe);
            return await UpstreamWiring.LoadRecipeAllAsync(_svc, last.Recipe, last.PanelId, xml,
                store.RecipeSaving.BuildRecipeSavingJson(), node);
        }
        catch (Exception ex) { return (false, ex.Message); }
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
            if (DateTime.Now - _started > _grace)
                foreach (var n in AllNodeNames())
                    if (!c.IsNodeConnected(n) && !c.Suspended.ContainsKey(n) && !_svc.Issues.Has($"P01:{n}") && _startupReported.Add(n))
                        await OnDownAsync(n, $"Control 啟動 {_grace.TotalSeconds:0} 秒後仍連不上 → 判離線");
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
