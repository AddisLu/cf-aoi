using System;
using System.Collections.Generic;
using System.Linq;
using System.Text.Json.Nodes;

namespace CfAoiControl.Services;

// ============================================================================
// 接線檢查（設計稿「維運小助手」④，2026-12-06）：Grab 代理 PLANT → tools/plant/plantctl.py … --json。
// plantctl 的 JSON 欄位（Control 端定義，plantctl 照這個對齊）：
//   check --layer wiring --json → result：
//     ok             bool    全部一致
//     summary        string  一句話（例「2 處接線不一致」）
//     links[]        100G Grab ↔ Spark：grab, grab_label, expected_peer, expected_label, actual_peer, actual_label, ok
//     cameras[]      相機在交換機哪一埠：ccd, switch, expected_port, actual_port, ok
//     switch_ports   埠格子：{ switch, ports: [埠名…] }（照面板順序；沒有 → 用 cameras 裡出現的埠）
//     changes[]      新硬體：ccd, kind（serial_changed / new / missing）, old_serial, new_serial
//     can_auto_fix   bool    「自動設定好」可不可以用（不動線、軟體配合現況）
//     teach_steps[]  教學：text, from_port, to_port, image_png_base64（選填；一步一張圖）
//   detect-changes --json → result：{ changes[] }（同上）
//   apply --fix wiring|new_camera [--ccd CCDnn] --yes --json → result：
//     ok, rolled_back（失敗已自動復原）, message, verify: { ok, note }（目前驗 link / ping / MTU / RDMA / 相機列舉；取像確認待補）
// 代理外層：{ rc, args, result }。
// ============================================================================

public sealed record WiringLink(string Grab, string GrabLabel, string ExpectedPeer, string ExpectedLabel,
                                string ActualPeer, string ActualLabel, bool Ok);
public sealed record WiringCamera(string Ccd, string Switch, string ExpectedPort, string ActualPort, bool Ok);
public sealed record WiringChange(string Ccd, string Kind, string OldSerial, string NewSerial)
{
    public string Text => Kind switch
    {
        "new" => $"偵測到新相機（{Ccd}）",
        "missing" => $"{Ccd} 不見了",
        _ => $"偵測到新相機（{Ccd} 序號變了）",
    };
}
public sealed record WiringStep(string Text, string FromPort, string ToPort, byte[]? Image);
public sealed record WiringApplyResult(bool Ok, bool RolledBack, string Message, bool VerifyOk, string VerifyNote);

public sealed class WiringReport
{
    public bool Ok { get; set; } = true;
    public string Summary { get; set; } = "";
    public List<WiringLink> Links { get; } = new();
    public List<WiringCamera> Cameras { get; } = new();
    public string SwitchName { get; set; } = "";
    public List<string> Ports { get; } = new();
    public List<WiringChange> Changes { get; } = new();
    public bool CanAutoFix { get; set; }
    public List<WiringStep> Steps { get; } = new();
    public int Rc { get; set; }
    /// <summary>由哪台 Grab 代理查的（之後套用 / 重查也送這台）。</summary>
    public string AgentHost { get; set; } = "";
    public int AgentPort { get; set; }

    public IEnumerable<WiringLink> BadLinks => Links.Where(l => !l.Ok);
    public IEnumerable<WiringCamera> BadCameras => Cameras.Where(c => !c.Ok);
    public bool HasMismatch => BadLinks.Any() || BadCameras.Any() || !Ok && Links.Count + Cameras.Count == 0 && Summary != "";
    /// <summary>100G 對調：兩條錯的線，彼此接到對方應接的 Spark。</summary>
    public bool Swapped
    {
        get
        {
            var b = BadLinks.ToList();
            return b.Count >= 2 && b.Any(x => b.Any(y => y != x && x.ActualPeer == y.ExpectedPeer && y.ActualPeer == x.ExpectedPeer));
        }
    }
    public string SwapText => string.Join("、", BadLinks.Select(l => $"{L(l.GrabLabel, l.Grab)} 接到 {L(l.ActualLabel, l.ActualPeer)}"));
    private static string L(string label, string id) => label != "" ? label : id;

    /// <summary>
    /// 解析代理回應（{rc, args, result} 或直接 result）。沒有任何接線資料（舊版 plantctl / 空回應）→ null。
    /// </summary>
    public static WiringReport? Parse(JsonNode? data)
    {
        var r = data?["result"] ?? data;
        if (r is not JsonObject o) return null;
        if (!o.ContainsKey("ok") && !o.ContainsKey("links") && !o.ContainsKey("cameras") && !o.ContainsKey("changes")) return null;
        static string S(JsonNode? n) => n is JsonValue v && v.TryGetValue<string>(out var s) ? s : n is JsonValue v2 ? v2.ToString() : "";
        static bool B(JsonNode? n, bool d) => n is JsonValue v && v.TryGetValue<bool>(out var b) ? b : d;
        var w = new WiringReport { Rc = (int?)data?["rc"] ?? 0, Summary = S(o["summary"]), CanAutoFix = B(o["can_auto_fix"], false) };
        foreach (var l in (o["links"] as JsonArray ?? new JsonArray()).OfType<JsonObject>())
            w.Links.Add(new WiringLink(S(l["grab"]), S(l["grab_label"]), S(l["expected_peer"]), S(l["expected_label"]),
                                       S(l["actual_peer"]), S(l["actual_label"]), B(l["ok"], S(l["expected_peer"]) == S(l["actual_peer"]))));
        foreach (var c in (o["cameras"] as JsonArray ?? new JsonArray()).OfType<JsonObject>())
            w.Cameras.Add(new WiringCamera(S(c["ccd"]), S(c["switch"]), S(c["expected_port"]), S(c["actual_port"]),
                                           B(c["ok"], S(c["expected_port"]) == S(c["actual_port"]))));
        foreach (var c in (o["changes"] as JsonArray ?? new JsonArray()).OfType<JsonObject>())
            w.Changes.Add(new WiringChange(S(c["ccd"]), S(c["kind"]) is { Length: > 0 } k ? k : "serial_changed", S(c["old_serial"]), S(c["new_serial"])));
        foreach (var s in (o["teach_steps"] as JsonArray ?? new JsonArray()).OfType<JsonObject>())
        {
            byte[]? img = null;
            try { if (S(s["image_png_base64"]) is { Length: > 0 } b64) img = Convert.FromBase64String(b64); } catch { img = null; }
            w.Steps.Add(new WiringStep(S(s["text"]), S(s["from_port"]), S(s["to_port"]), img));
        }
        var sp = o["switch_ports"];
        w.SwitchName = S(sp?["switch"]);
        foreach (var p in (sp?["ports"] as JsonArray ?? new JsonArray())) w.Ports.Add(S(p));
        if (w.Ports.Count == 0)
            foreach (var p in w.Cameras.SelectMany(c => new[] { c.ExpectedPort, c.ActualPort }).Where(p => p != "").Distinct()
                                       .OrderBy(p => int.TryParse(p, out var n) ? n : int.MaxValue).ThenBy(p => p))
                w.Ports.Add(p);
        w.Ok = B(o["ok"], !w.BadLinks.Any() && !w.BadCameras.Any());
        // 沒給教學步驟 → 依差異自動產生（一步一條線）
        if (w.Steps.Count == 0)
        {
            foreach (var l in w.BadLinks)
                w.Steps.Add(new WiringStep($"{L(l.GrabLabel, l.Grab)} 的 100G 線改插到 {L(l.ExpectedLabel, l.ExpectedPeer)}", l.ActualPeer, l.ExpectedPeer, null));
            foreach (var c in w.BadCameras)
                w.Steps.Add(new WiringStep($"{c.Ccd} 的線從 {c.ActualPort} 拔出，插到 {c.ExpectedPort}", c.ActualPort, c.ExpectedPort, null));
        }
        return w;
    }

    public static WiringApplyResult ParseApply(JsonNode? data)
    {
        var r = data?["result"] ?? data;
        return new WiringApplyResult((bool?)r?["ok"] ?? false, (bool?)r?["rolled_back"] ?? false, (string?)r?["message"] ?? "",
                                     (bool?)r?["verify"]?["ok"] ?? false, (string?)r?["verify"]?["note"] ?? "");
    }
}
