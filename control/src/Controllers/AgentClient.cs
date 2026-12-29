using System;
using System.Collections.Generic;
using System.Linq;
using System.IO;
using System.Net.Sockets;
using System.Text;
using System.Text.Json.Nodes;
using System.Threading;
using System.Threading.Tasks;

namespace CfAoiControl.Controllers;

/// <summary>
/// TCP → 節點代理（tools/node_agent/cfaoi_agent.py，port 8300；商業化階段 2）。
/// 協定同 Grab/IP：一行一個 JSON {cmd, seq, params} → {seq, status, data, error}。
///
/// 與 GrabClient/IpClient 不同：**每個命令開一條新連線**。代理命令很少（狀態每幾秒一次、
/// 重啟/收 log 是人按的），短連線不留殘線，節點重開機後也不必處理半開連線。
/// 讀回應：整行 bytes 收齊後一次 UTF-8 解碼（control 不變式 10；診斷包 base64 可達數十 MB，用 64KB 緩衝讀）。
/// </summary>
public sealed class AgentClient
{
    public string Host { get; }
    public int Port { get; }
    private int _seq;

    public AgentClient(string host, int port) { Host = host; Port = port; }

    /// <summary>送一個命令並回傳 data 節點；status≠OK 時丟 AgentException（訊息 = 代理回的 error）。</summary>
    public async Task<JsonNode?> CallAsync(string cmd, JsonObject? prms, TimeSpan timeout, CancellationToken ct = default)
    {
        using var cts = CancellationTokenSource.CreateLinkedTokenSource(ct);
        cts.CancelAfter(timeout);
        using var tcp = new TcpClient { NoDelay = true };
        try
        {
            await tcp.ConnectAsync(Host, Port, cts.Token);
            var stream = tcp.GetStream();
            var seq = Interlocked.Increment(ref _seq);
            var req = new JsonObject { ["cmd"] = cmd, ["seq"] = seq, ["params"] = prms?.DeepClone() ?? new JsonObject() };   // 複製：呼叫端可重用同一個 params 物件
            await stream.WriteAsync(Encoding.UTF8.GetBytes(req.ToJsonString() + "\n"), cts.Token);
            string? line;
            try { line = await ReadLineAsync(stream, cts.Token); }
            catch (IOException) { line = null; }        // 對方 RST（代理因 ALLOW 拒絕直接關線）
            if (line is null)
                throw new AgentException($"{cmd}：代理未回應即斷線（可能 ALLOW 沒放行本機）", AgentErrorKind.Closed);
            var resp = JsonNode.Parse(line);
            if (resp?["status"]?.GetValue<string>() != "OK")
                throw new AgentException(resp?["error"]?.GetValue<string>() ?? $"{cmd} 失敗", AgentErrorKind.Remote);
            return resp?["data"];
        }
        catch (OperationCanceledException) when (!ct.IsCancellationRequested)
        {
            throw new AgentException($"{cmd} 逾時（{timeout.TotalSeconds:0}s，{Host}:{Port}）", AgentErrorKind.Timeout);
        }
        catch (SocketException ex)
        {
            var kind = ex.SocketErrorCode == SocketError.ConnectionRefused ? AgentErrorKind.Refused : AgentErrorKind.Unreachable;
            throw new AgentException($"連不上代理 {Host}:{Port}（{ex.SocketErrorCode}）", kind);
        }
        catch (IOException)
        {
            throw new AgentException($"{cmd}：代理未回應即斷線（可能 ALLOW 沒放行本機）", AgentErrorKind.Closed);
        }
    }

    private static async Task<string?> ReadLineAsync(NetworkStream s, CancellationToken ct)
    {
        using var ms = new MemoryStream();
        var buf = new byte[64 * 1024];
        while (true)
        {
            int n = await s.ReadAsync(buf, ct);
            if (n == 0) return ms.Length == 0 ? null : Encoding.UTF8.GetString(ms.ToArray());
            int nl = Array.IndexOf(buf, (byte)'\n', 0, n);
            if (nl >= 0)
            {
                ms.Write(buf, 0, nl);
                return Encoding.UTF8.GetString(ms.ToArray());
            }
            ms.Write(buf, 0, n);
        }
    }

    // ── 命令（對應 cfaoi_agent.py COMMANDS）────────────────────────────────
    public Task<JsonNode?> StatusAsync(CancellationToken ct = default)
        => CallAsync("STATUS", null, TimeSpan.FromSeconds(12), ct);   // 舊代理 STATUS 要 5–8 秒（2026-12-09）

    /// <summary>硬體健康（代理背景取樣的快取）：host{at, level, items[]}、switch{configured, last_ok, error, data}（負責交換機的那台）。
    /// prms.thresholds 覆寫分級門檻。舊代理沒有 HEALTH → AgentException（Remote「不支援的命令」）。</summary>
    public Task<JsonNode?> HealthAsync(JsonObject? prms = null, CancellationToken ct = default)
        => CallAsync("HEALTH", prms, TimeSpan.FromSeconds(8), ct);

    public Task<JsonNode?> ServiceAsync(string unit, string action, CancellationToken ct = default)
        => CallAsync("SERVICE", new JsonObject { ["unit"] = unit, ["action"] = action }, TimeSpan.FromSeconds(70), ct);

    public Task<JsonNode?> LogsAsync(string unit, int lines, CancellationToken ct = default)
        => CallAsync("LOGS", new JsonObject { ["unit"] = unit, ["lines"] = lines }, TimeSpan.FromSeconds(25), ct);

    /// <summary>原圖（只在 IP；代理 IMAGES，cfaoi_images.py）：space / unlock / passes / thumbs / full。整張原圖約 35–47 MB → 給 60 s。</summary>
    public Task<JsonNode?> ImagesAsync(string action, JsonObject? prms = null, CancellationToken ct = default)
    {
        var p = prms ?? new JsonObject();
        p["action"] = action;
        return CallAsync("IMAGES", p, TimeSpan.FromSeconds(action == "full" ? 60 : 25), ct);
    }

    public Task<JsonNode?> DiagAsync(CancellationToken ct = default)
        => CallAsync("DIAG", null, TimeSpan.FromSeconds(120), ct);

    /// <summary>機況助手：status / start（啟 Loop + 載入大模型，背景數分鐘）/ stop（停兩台 Spark 的模型 + Loop）。</summary>
    public Task<JsonNode?> LoopAsync(string action, CancellationToken ct = default)
        => CallAsync("LOOP", new JsonObject { ["action"] = action }, Timeouts.For(action == "status" ? "LOOP_STATUS" : "LOOP"), ct);

    /// <summary>
    /// 逾時表（同 IP / Grab 的 CommandTimeouts 作法；可 Timeouts.Set 覆寫）。LOOP chat = 代理端 240 s + 10 s 餘裕，
    /// ocr = 代理端 tesseract 60 s + 15 s。
    /// </summary>
    public CommandTimeouts Timeouts { get; } = CommandTimeouts.ForAgent();

    /// <summary>
    /// 小助手問答（代理 LOOP chat → Loop /api/chat，thinking=false、max_tokens 3000）。
    /// messages：{role: user/assistant/system, content} ≤ 20 則、每則 ≤ 8000 字（代理端驗證）。回 answer、sources[]、elapsed_s。
    /// </summary>
    public Task<JsonNode?> LoopChatAsync(IEnumerable<(string Role, string Content)> messages, bool knowledge = true,
                                         CancellationToken ct = default)
    {
        var arr = new JsonArray();
        foreach (var (r, c) in messages) arr.Add(new JsonObject { ["role"] = r, ["content"] = c });
        return CallAsync("LOOP", new JsonObject { ["action"] = "chat", ["messages"] = arr, ["knowledge"] = knowledge },
                         Timeouts.For("LOOP_CHAT"), ct);
    }

    /// <summary>截圖文字辨識（代理 LOOP ocr，tesseract chi_tra+eng；png / jpg ≤ 5 MB）。回 text。沒裝 tesseract → AgentException。</summary>
    public Task<JsonNode?> LoopOcrAsync(byte[] image, CancellationToken ct = default)
        => CallAsync("LOOP", new JsonObject { ["action"] = "ocr", ["image"] = Convert.ToBase64String(image) },
                     Timeouts.For("LOOP_OCR"), ct);

    /// <summary>一鍵健檢（只在 Grab）：相機/取像/交換機/RDMA/GPU，回 markdown 報告；gpu=true 另跑深度檢查（1–2 分鐘）。</summary>
    public Task<JsonNode?> TriageAsync(bool gpu, CancellationToken ct = default)
        => CallAsync("TRIAGE", new JsonObject { ["gpu"] = gpu }, TimeSpan.FromSeconds(gpu ? 900 : 420), ct);

    /// <summary>備份還原 / 換版（代理 MAINT，cfaoi_maint.py）：info / backup / fetch / put_* / restore_* / update_* / self_restart。</summary>
    public Task<JsonNode?> MaintAsync(string action, JsonObject? prms = null, TimeSpan? timeout = null, CancellationToken ct = default)
    {
        var p = prms ?? new JsonObject();
        p["action"] = action;
        return CallAsync("MAINT", p, timeout ?? TimeSpan.FromSeconds(60), ct);
    }

    public Task<JsonNode?> PowerAsync(string action, CancellationToken ct = default)
        => CallAsync("POWER", new JsonObject { ["action"] = action, ["confirm"] = true }, TimeSpan.FromSeconds(10), ct);

    // ── 自動調參（只在 IP / Spark 節點；tools/node_agent/cfaoi_agent.py cmd_autotune）──────────────
    // 一輪：AutotuneStartAsync 起 run_glass（背景）→ 每幾秒 AutotuneStatusAsync 看進度與摘要 →
    // 要看單台細節（晶片框、門檻、曲線、候選、假點）用 AutotuneDetailAsync。兩台 Spark 各給一半 CCD。

    /// <summary>開始一輪。glassDir：Spark 上的玻璃資料夾（IPnn/IPnn_Origin*.tif）；ccds 空 = 全部。回 run_id。</summary>
    public Task<JsonNode?> AutotuneStartAsync(string glassDir, IEnumerable<string>? ccds, int budgetSec = 240,
                                              int jobs = 6, int t1Target = 8000, CancellationToken ct = default,
                                              double pitchHintUmX = 0, double pitchHintUmY = 0, double umPerPx = 0,
                                              string? scope = null)
    {
        var arr = new JsonArray();
        foreach (var c in ccds ?? Enumerable.Empty<string>()) arr.Add(c);
        var p = new JsonObject
        {
            ["action"] = "start", ["glass_dir"] = glassDir, ["ccds"] = arr,
            ["budget_sec"] = budgetSec, ["jobs"] = jobs, ["t1_target"] = t1Target,
        };
        // scope：「連續 3 次不 OK → 人員確認」的計次範圍（型號 / 配方名）；沒給 = 只依 CCD 計
        if (!string.IsNullOrWhiteSpace(scope)) p["scope"] = scope.Length > 64 ? scope[..64] : scope;
        // pitch 提示（µm + µm/px；代理換成 px 交給 run_glass --pitch-hint-um）；沒設就不帶 → 純自動量測
        if (pitchHintUmX > 0 && pitchHintUmY > 0 && umPerPx > 0)
        {
            p["pitch_hint_um"] = new JsonArray(pitchHintUmX, pitchHintUmY);
            p["um_per_px"] = umPerPx;
        }
        return CallAsync("AUTOTUNE", p, TimeSpan.FromSeconds(15), ct);
    }

    /// <summary>進度：running、elapsed_s、done_ccds、summary（每台 status/why/th_median/candidates/artifacts）、log_tail。</summary>
    public Task<JsonNode?> AutotuneStatusAsync(string? runId = null, CancellationToken ct = default)
        => CallAsync("AUTOTUNE", new JsonObject { ["action"] = "status", ["run_id"] = runId ?? "" }, TimeSpan.FromSeconds(10), ct);

    /// <summary>單台細節（檢查修正頁）：chips、ioi、th、plateau、curve_dark/bright、candidates、artifacts、edge_fix…</summary>
    public Task<JsonNode?> AutotuneDetailAsync(string runId, string ccd, CancellationToken ct = default)
        => CallAsync("AUTOTUNE", new JsonObject { ["action"] = "detail", ["run_id"] = runId, ["ccd"] = ccd }, TimeSpan.FromSeconds(15), ct);

    /// <summary>整條縮圖（JPEG base64 + scale_x/scale_y/width/height）；第一次要幾秒（Spark 端產生後快取）。</summary>
    public Task<JsonNode?> AutotunePreviewAsync(string runId, string ccd, CancellationToken ct = default)
        => CallAsync("AUTOTUNE", new JsonObject { ["action"] = "preview", ["run_id"] = runId, ["ccd"] = ccd }, TimeSpan.FromSeconds(150), ct);

    /// <summary>該台配方 XML；edits（人工修正的門檻 / 晶片框）非 null → Spark 依修正重產並留檔 edits.json。</summary>
    public Task<JsonNode?> AutotuneRecipeAsync(string runId, string ccd, JsonObject? edits, CancellationToken ct = default)
        => CallAsync("AUTOTUNE", new JsonObject
        {
            ["action"] = "recipe", ["run_id"] = runId, ["ccd"] = ccd, ["edits"] = edits,
        }, TimeSpan.FromSeconds(40), ct);

    /// <summary>對位 Mark 候選（mark_pick.py，每台 ≤ 10 s，Spark 端快取）：candidates[rank, x, y(slice 內), panel_y, size, uniq,
    /// subpix_err, passed, kind, why, flags, golden_png_base64]、warnings。</summary>
    public Task<JsonNode?> AutotuneMarksAsync(string runId, string ccd, CancellationToken ct = default)
        => CallAsync("AUTOTUNE", new JsonObject { ["action"] = "marks", ["run_id"] = runId, ["ccd"] = ccd }, TimeSpan.FromSeconds(150), ct);

    /// <summary>存原圖 → 調參輸入：最新一片 .bin 轉成 &lt;OUTPUT_DIR&gt;/ingest/&lt;玻璃&gt;/IPnn/*.tif；回 glass_dir、glass、ccds。</summary>
    public Task<JsonNode?> AutotuneIngestAsync(CancellationToken ct = default)
        => CallAsync("AUTOTUNE", new JsonObject { ["action"] = "ingest" }, TimeSpan.FromSeconds(320), ct);

    // ── 裝機設定（只在 Grab 主機；cfaoi_agent.py CAMNET / ROUTES）──────────────────────
    /// <summary>掃描這台 Grab 每張網卡上的 GigE Vision 相機：ifaces[], devices[mac, ip, subnet, model, manufacturer, serial,
    /// user_id, ccd, kind, iface, reachable, busy]、grab_active、host。約 3–6 秒。</summary>
    public Task<JsonNode?> CamNetDiscoverAsync(CancellationToken ct = default)
        => CallAsync("CAMNET", new JsonObject { ["action"] = "discover" }, TimeSpan.FromSeconds(40), ct);

    /// <summary>名稱 CCDnn + persistent IP（ip 空 = 依型號規則）。回 ok、log[]、ccd、ip。</summary>
    public Task<JsonNode?> CamNetProvisionAsync(string mac, string ccd, string ip, CancellationToken ct = default)
        => CallAsync("CAMNET", new JsonObject { ["action"] = "provision", ["mac"] = mac, ["ccd"] = ccd, ["ip"] = ip },
                     TimeSpan.FromSeconds(60), ct);

    /// <summary>寫送圖路由（rdma_dest_map JSON）；回 file、cams、grab_uses_file（false = Grab 沒帶 --rdma-dest-map，不會生效）。</summary>
    public Task<JsonNode?> RoutesSetAsync(JsonObject map, CancellationToken ct = default)
        => CallAsync("ROUTES", new JsonObject { ["action"] = "set", ["map"] = map }, TimeSpan.FromSeconds(10), ct);

    public Task<JsonNode?> RoutesGetAsync(CancellationToken ct = default)
        => CallAsync("ROUTES", new JsonObject { ["action"] = "get" }, TimeSpan.FromSeconds(10), ct);

    // ── 主機與網路（每台節點；cfaoi_agent.py NETINFO / NETTEST / RESOURCE / NETSET，2026-12-05）──────────
    /// <summary>網口清單：hostname、interfaces[name, mac, operstate, speed_mbps, mtu, ipv4[], is_rdma…]、conflicts（同網段的網口）。</summary>
    public Task<JsonNode?> NetInfoAsync(CancellationToken ct = default)
        => CallAsync("NETINFO", null, TimeSpan.FromSeconds(8), ct);

    /// <summary>從這台主機測連線：targets[{host, port?}] → results[{host, ok, avg_ms, port_ok?}]。</summary>
    public Task<JsonNode?> NetTestAsync(IEnumerable<(string Host, int Port)> targets, CancellationToken ct = default)
    {
        var arr = new JsonArray();
        foreach (var (h, p) in targets)
        {
            var o = new JsonObject { ["host"] = h };
            if (p > 0) o["port"] = p;
            arr.Add(o);
        }
        return CallAsync("NETTEST", new JsonObject { ["targets"] = arr }, TimeSpan.FromSeconds(15), ct);
    }

    /// <summary>資源：cpu_pct、mem_used_pct、load1、uptime_s、gpu（有的話）。</summary>
    public Task<JsonNode?> ResourceAsync(CancellationToken ct = default)
        => CallAsync("RESOURCE", null, TimeSpan.FromSeconds(8), ct);

    /// <summary>設定網口 IP：apply=false 只檢查；apply=true 套用後 rollback 秒內沒 confirm 自動還原。action：confirm / rollback / status。</summary>
    public Task<JsonNode?> NetSetAsync(JsonObject prms, CancellationToken ct = default)
        => CallAsync("NETSET", prms, TimeSpan.FromSeconds(40), ct);

    /// <summary>
    /// 接線檢查（只在 Grab；代理 PLANT → plantctl … --json）。action：check_wiring / plan / apply_dryrun / apply / detect_changes；
    /// fix：wiring / new_camera（＋ ccd）。apply 只在人員按過確認後呼叫（confirm=true）。回 {rc, args, result}。
    /// </summary>
    public Task<JsonNode?> PlantAsync(string action, string fix = "wiring", string? ccd = null, bool confirm = false, CancellationToken ct = default)
    {
        var p = new JsonObject { ["action"] = action, ["fix"] = fix };
        if (ccd is not null) p["ccd"] = ccd;
        if (confirm) p["confirm"] = true;
        return CallAsync("PLANT", p, Timeouts.For(action == "apply" ? "PLANT_APPLY" : "PLANT"), ct);
    }

    public Task<JsonNode?> AutotuneStopAsync(CancellationToken ct = default)
        => CallAsync("AUTOTUNE", new JsonObject { ["action"] = "stop" }, TimeSpan.FromSeconds(30), ct);
}

/// <summary>
/// 代理 STATUS 的版本欄位（2026-12-05）。節點常只更新 tools/，repo HEAD（version）對不上實際跑的代理，
/// 所以畫面優先顯示 agent_version（代理檔案 sha256 前 12 碼，啟動時算 = 正在跑的版本）。
/// 舊版代理的 agent_version 是寫死的協定號 "1"（純數字）→ 視為「舊版代理」，退回顯示 version。
/// </summary>
public sealed record AgentVersionInfo(string AgentVersion, string ToolsRev, string RepoVersion, string Release = "")
{
    /// <summary>agent_version 不是雜湊（缺欄位或舊版的純數字 "1"）→ 代理還沒更新到會回報雜湊的版本。</summary>
    public bool IsLegacy => AgentVersion == "" || AgentVersion.All(char.IsDigit);

    /// <summary>畫面顯示用：有發行版號（STATUS release，2026-12-08 起）→「V.Agent.2026.12.01（雜湊）」；
    /// 否則 agent_version；舊版代理 → 「舊版代理（repo 版本）」。</summary>
    public string Display => IsLegacy ? (RepoVersion == "" ? "舊版代理" : $"舊版代理（repo {RepoVersion}）")
                           : Release != "" ? $"{Release}（{AgentVersion}）" : AgentVersion;

    public static AgentVersionInfo From(JsonNode? status)
    {
        static string Str(JsonNode? n) => n is JsonValue v && v.TryGetValue<string>(out var s) ? s.Trim() : "";
        return new AgentVersionInfo(Str(status?["agent_version"]), Str(status?["tools_rev"]), Str(status?["version"]),
                                    Str(status?["release"]));
    }

    /// <summary>
    /// 在線節點的代理版本是否一致；不一致回警告文字（列出每台），一致或不到兩台回 ""。
    /// 有任何一台是舊版代理、或雜湊不只一種 → 不一致。
    /// </summary>
    public static string MismatchWarning(IEnumerable<(string Name, AgentVersionInfo V)> nodes)
    {
        var list = nodes.ToList();
        if (list.Count < 2) return "";
        bool mismatch = list.Any(n => n.V.IsLegacy) || list.Select(n => n.V.AgentVersion).Distinct().Count() > 1;
        return mismatch ? $"代理版本不一致：{string.Join("、", list.Select(n => $"{n.Name} {n.V.Display}"))}。" : "";
    }

    /// <summary>
    /// 這版 Control 建置時嵌入的最新代理雜湊（CfAoiControl.csproj 的 CfAoiEmbedAgentHash：
    /// sha256(tools/node_agent/cfaoi_agent.py)[:12]，與代理 STATUS 的 agent_version 同算法）。建置時沒有代理檔 → ""。
    /// </summary>
    public static string ExpectedHash { get; } = ReadExpectedHash();

    private static string ReadExpectedHash()
    {
        var v = System.Reflection.CustomAttributeExtensions.GetCustomAttributes<System.Reflection.AssemblyMetadataAttribute>(typeof(AgentVersionInfo).Assembly)
                    .FirstOrDefault(a => a.Key == "CfAoiAgentHash")?.Value ?? "";
        return v.Trim().ToLowerInvariant();
    }

    /// <summary>跟最新版比：true = 最新、false = 落後（含舊版代理）、null = 不知道最新是哪版（expected 空白）。</summary>
    public bool? IsLatest(string expected)
        => expected == "" ? null : !IsLegacy && string.Equals(AgentVersion, expected, StringComparison.OrdinalIgnoreCase);

    /// <summary>節點列的版本狀態字樣：「最新」/「⚠ 落後」/ ""（不知道最新版）。</summary>
    public string LatestTag(string expected) => IsLatest(expected) switch { true => "最新", false => "⚠ 落後", _ => "" };

    /// <summary>
    /// 跟這版 Control 帶的最新代理比，列出落後的在線節點；全部最新回 ""。expected 空白 → 退回 MismatchWarning（只做各台互比）。
    /// </summary>
    public static string BehindWarning(IEnumerable<(string Name, AgentVersionInfo V)> nodes, string expected)
    {
        var list = nodes.ToList();
        if (expected == "") return MismatchWarning(list);
        var behind = list.Where(n => n.V.IsLatest(expected) == false).ToList();
        return behind.Count == 0 ? ""
            : $"代理不是最新版（最新 {expected}）：{string.Join("、", behind.Select(n => $"{n.Name} {n.V.Display}"))}。請更新這幾台的代理（tools/node_agent）並重啟代理服務。";
    }
}

/// <summary>代理命令失敗的種類（網路健檢判讀用）：連線被拒 / 連不到（逾時、無路由）/ 連上後沒回就斷（ALLOW 拒絕）/ 逾時 / 代理回 ERR。</summary>
public enum AgentErrorKind { Remote, Refused, Unreachable, Closed, Timeout }

public sealed class AgentException : Exception
{
    public AgentErrorKind Kind { get; }
    public AgentException(string message, AgentErrorKind kind = AgentErrorKind.Remote) : base(message) { Kind = kind; }
    /// <summary>連線層失敗（不是代理回 ERR）→ 換下一個位址有意義。</summary>
    public bool IsLinkFailure => Kind != AgentErrorKind.Remote;
}
