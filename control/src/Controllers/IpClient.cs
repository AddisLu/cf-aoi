using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.Linq;
using System.Net.Sockets;
using System.Text;
using System.Text.Json;
using System.Text.Json.Nodes;
using System.Threading;
using System.Threading.Tasks;

namespace CfAoiControl.Controllers;

/// <summary>
/// TCP → IP（預設 port 8200），newline-delimited JSON 命令。協議對齊 ip/src/control_server.cpp：
///   送：{"cmd":..,"seq":..,"params":{..}}\n      收：{"seq":..,"status":"OK"|"ERR",...}\n
///   SEND_IMAGE_FOR_REVIEW：命令行(\n) 後緊接 payload_bytes 個 raw bytes（Mono8）。
/// 注意：IP 收圖後僅回 OK，偵測結果寫到 IP 的 --output（由 OfflineReviewService 讀回 JSON）。
/// </summary>
public sealed class IpClient : IDisposable, IHeartbeatClient, ICommandBusyInfo
{
    private readonly CommandLink _link = new("IP", 8200);

    /// <summary>各命令逾時（預設見 <see cref="CommandTimeouts.ForIp"/>；可逐命令改）。</summary>
    public CommandTimeouts Timeouts { get; } = CommandTimeouts.ForIp();

    public string Host => _link.Host;
    public int Port => _link.Port;
    /// <summary>節點名（例 IpSpark），逾時訊息用；ConnectionManager 啟動時設定。</summary>
    public string Node { get => _link.Node; set => _link.Node = value; }
    public bool IsConnected => _link.IsConnected;
    public bool IsBusy => _link.IsBusy;        // 有命令持有鎖 → 進行中
    public TimeSpan BusyFor => _link.BusyFor;
    public TimeSpan BusyTimeout => _link.BusyTimeout;
    public string BusyCommand => _link.BusyCommand;
    public void Disconnect() => _link.Close();

    public Task ConnectAsync(string host, int port, CancellationToken ct = default)
        => _link.ConnectAsync(host, port, ct);

    public Task<JsonNode?> CheckHealthAsync(CancellationToken ct = default)
        => SendCommandAsync("CHECK_HEALTH", null, ct);

    public Task<JsonNode?> GetStatusAsync(CancellationToken ct = default)
        => SendCommandAsync("GET_STATUS", null, ct);

    /// <summary>GET_STATUS 指定逾時（PanelHealth 結果檢查用，不吃預設 15 s）。</summary>
    public Task<JsonNode?> GetStatusAsync(TimeSpan timeout, CancellationToken ct = default)
        => SendCommandAsync("GET_STATUS", null, ct, timeout);

    // ── 遠端載入影像（影像在 IP 機磁碟、太大不搬到 Control；只取縮小預覽 + 在 IP 端對全解析度檢測）──
    /// <summary>列 IP 機某目錄的「子目錄 + 影像檔」（遠端檔案瀏覽器用）。</summary>
    public Task<JsonNode?> ListDirAsync(string path, CancellationToken ct = default)
        => SendCommandAsync("LIST_DIR", new JsonObject { ["path"] = path }, ct);

    /// <summary>取某影像的「縮小預覽 PNG(base64) + 全解析度寬高」（display-only；ROI 座標用 full_width/height）。</summary>
    public Task<JsonNode?> GetImagePreviewAsync(string path, int maxWidth = 2048, CancellationToken ct = default)
        => SendCommandAsync("GET_IMAGE_PREVIEW", new JsonObject { ["path"] = path, ["max_width"] = maxWidth }, ct);

    /// <summary>對 IP 機磁碟上的「全解析度」影像跑檢測（與 SEND_IMAGE_FOR_REVIEW 同 process_image → bit-exact）。需先 LOAD_RECIPE。</summary>
    public Task<JsonNode?> ReviewLocalImageAsync(string path, string panelId, bool debug = false, CancellationToken ct = default)
        => SendCommandAsync("REVIEW_LOCAL_IMAGE",
            new JsonObject { ["path"] = path, ["panel_id"] = panelId, ["debug"] = debug }, ct);

    // recipeXml 為配方 XML 內容（跨機器免共用檔案系統）；recipePathOrName 為同機路徑/名稱備用。
    // recipeSaving 選填：若非 null，附加 recipe_saving 欄位（MaxSaveDefectCount/SaveDefectWidth/Height/MaxDefectCountPass）。
    // shareFlags   選填：若非 null，附加 share_flags 欄位（tuning_recipe / save_source_image 等）。
    // goldenPngBase64 選填：AlignEnable=true 時，Control 端把 golden PNG 以 base64 附加，IP 在記憶體解碼（network-clean）。
    public Task<JsonNode?> LoadRecipeAsync(string recipePathOrName, string panelId,
                                           string? recipeXml = null,
                                           JsonObject? recipeSaving = null,
                                           JsonObject? shareFlags = null,
                                           string? goldenPngBase64 = null,
                                           CancellationToken ct = default,
                                           IEnumerable<int>? bypassCams = null,
                                           IReadOnlyDictionary<int, string>? camRecipes = null,
                                           IReadOnlyDictionary<int, string>? camGoldens = null,
                                           IReadOnlyDictionary<int, JsonObject>? camDetect = null)
    {
        var prms = new JsonObject
        {
            ["recipe"] = recipePathOrName,
            ["recipe_xml"] = recipeXml ?? "",
            ["panel_id"] = panelId,
        };
        // DeepClone：多台 IP（ExtraIpNodes）共用同一份 recipeSaving / shareFlags 物件，
        // JsonNode 只能有一個 parent → 直接掛會在第二台丟「The node already has a parent」（selftest multiip 抓到）
        if (recipeSaving is not null)
            prms["recipe_saving"] = recipeSaving.DeepClone();
        if (shareFlags is not null)
            prms["share_flags"] = shareFlags.DeepClone();
        if (goldenPngBase64 is not null)
            prms["golden_png_base64"] = goldenPngBase64;
        // 略過的 CCD（照收不檢）。IP 每次 LOAD_RECIPE 以此為準，沒帶 = 全部照常檢測。
        var bp = new JsonArray();
        foreach (var c in bypassCams ?? Enumerable.Empty<int>()) bp.Add(c);
        prms["bypass_cams"] = bp;
        // 每台 CCD 各自配方（自動調整套用的結果）：{"5": "<xml>", …}；沒有就不帶 → IP 全部台用 recipe_xml。
        // IP 每次 LOAD_RECIPE 以此為準（沒帶 = 清空 per-cam 表）；任一台解析失敗整筆 ERR（ip/CLAUDE.md 不變式 25）。
        if (camRecipes is { Count: > 0 })
        {
            var cr = new JsonObject();
            foreach (var kv in camRecipes) cr[kv.Key.ToString()] = kv.Value;
            prms["cam_recipes"] = cr;
        }
        // 每台對位樣板（PNG base64）：{"5": "<b64>", …}；該台配方 <M_AlignRoi> + 這張 = 該台各自對位
        if (camGoldens is { Count: > 0 })
        {
            var cg = new JsonObject();
            foreach (var kv in camGoldens) cg[kv.Key.ToString()] = kv.Value;
            prms["cam_goldens"] = cg;
        }
        // 每台偵測參數（兩段式門檻 / 補邊 / guard；自動調參時的同一組）：{"5": {...}, …}（ip/CLAUDE.md 不變式 26）
        if (camDetect is { Count: > 0 })
        {
            var cd = new JsonObject();
            foreach (var kv in camDetect) cd[kv.Key.ToString()] = kv.Value.DeepClone();
            prms["cam_detect"] = cd;
        }
        return SendCommandAsync("LOAD_RECIPE", prms, ct);
    }

    public Task<JsonNode?> SendImageStreamBeginAsync(string panelId, CancellationToken ct = default)
        => SendCommandAsync("SEND_IMAGE_STREAM_BEGIN", new JsonObject { ["panel_id"] = panelId }, ct);

    /// <summary>列出 IP output 目錄中（指定日期的）缺陷結果資料夾。date 為 "yyyy-MM-dd"（空=全部）。</summary>
    /// <summary>只列這一片的結果夾（CF_GET_RESULT）：panelHash = Grab 以 panel_id 算的 FNV-1a（<see cref="PanelHash"/>）。
    /// 回應有 panel_filtered=true 才代表 IP 支援（舊版 IP 會忽略參數、回全部）。</summary>
    public Task<JsonNode?> ListPanelFoldersAsync(uint panelHash, CancellationToken ct = default)
        => SendCommandAsync("LIST_DEFECT_FOLDERS", new JsonObject { ["date"] = "", ["panel_hash"] = panelHash }, ct);

    /// <summary>panel_id 字串 → FrameHeader.panelId（FNV-1a 32-bit over UTF-8，與 shared/FrameHeader.h、Grab 相同）。</summary>
    public static uint PanelHash(string panelId)
    {
        uint h = 0x811C9DC5u;
        foreach (var b in System.Text.Encoding.UTF8.GetBytes(panelId)) { h ^= b; h *= 0x01000193u; }
        return h;
    }

    public Task<JsonNode?> ListDefectFoldersAsync(string date, CancellationToken ct = default)
        => SendCommandAsync("LIST_DEFECT_FOLDERS", new JsonObject { ["date"] = date }, ct);

    /// <summary>命令 IP 就地把選中 panel 的缺陷檔歸類到 output/{outputSubdir}（by_id → 依前綴建子夾）。</summary>
    public Task<JsonNode?> SortDefectsAsync(string date, string outputSubdir, bool byId,
                                            System.Collections.Generic.IEnumerable<string> folders,
                                            CancellationToken ct = default)
    {
        var arr = new JsonArray();
        foreach (var f in folders) arr.Add(f);
        return SendCommandAsync("SORT_DEFECTS",
            new JsonObject
            {
                ["date"] = date,
                ["output_subdir"] = outputSubdir,
                ["by_id_folder"] = byId,
                ["selected_folders"] = arr,
            }, ct);
    }

    /// <summary>列出一塊 panel 夾的所有缺陷小圖 metadata（座標/型別/Size/目前分類）。</summary>
    public Task<JsonNode?> ListDefectPatchesAsync(string date, string folderName, CancellationToken ct = default)
        => SendCommandAsync("LIST_DEFECT_PATCHES",
            new JsonObject { ["date"] = date, ["folder_name"] = folderName }, ct);

    /// <summary>批次取回多張小圖的 PNG bytes（base64）。一次 ~50 張避免逐張往返。</summary>
    public Task<JsonNode?> GetDefectPatchesBatchAsync(string date, string folderName,
                                                      System.Collections.Generic.IEnumerable<string> patchIds,
                                                      CancellationToken ct = default)
    {
        var arr = new JsonArray();
        foreach (var id in patchIds) arr.Add(id);
        return SendCommandAsync("GET_DEFECT_PATCHES_BATCH",
            new JsonObject { ["date"] = date, ["folder_name"] = folderName, ["patch_ids"] = arr }, ct);
    }

    /// <summary>人工分類結果送 IP：依 TrueDefect/Particle 歸檔到子夾 + 存 classification.json。</summary>
    public Task<JsonNode?> SaveDefectClassificationAsync(string date, string folderName,
            System.Collections.Generic.IEnumerable<(string patchId, string klass)> classifications,
            CancellationToken ct = default)
    {
        var arr = new JsonArray();
        foreach (var (pid, k) in classifications)
            arr.Add(new JsonObject { ["patch_id"] = pid, ["class"] = k });
        return SendCommandAsync("SAVE_DEFECT_CLASSIFICATION",
            new JsonObject { ["date"] = date, ["folder_name"] = folderName, ["classifications"] = arr }, ct);
    }

    /// <summary>送一張 Mono8 影像（命令行 + 緊接 raw payload）。</summary>
    public async Task<JsonNode?> SendImageForReviewAsync(
        string panelId, int camId, int width, int height, int frameSeq,
        byte[] payload, bool last = true, bool debug = false, CancellationToken ct = default)
    {
        if (payload.Length != (long)width * height)
            throw new ArgumentException("payload 長度必須等於 width*height (Mono8)");

        var prms = new JsonObject
        {
            ["panel_id"] = panelId, ["cam_id"] = camId,
            ["width"] = width, ["height"] = height,
            ["frame_seq"] = frameSeq, ["payload_bytes"] = payload.Length,
            ["last"] = last,
            ["debug"] = debug,   // true → IP 存全部缺陷小圖（供 DefectSort）；預設只存結果+overlay
        };
        return await SendCommandAsync("SEND_IMAGE_FOR_REVIEW", prms, ct, payload: payload);
    }

    /// <summary>送搜尋 ROI（Control 端預裁，~250KB），請 IP 跑對位，回 ShiftX/Y。
    /// 釘點 4：只傳搜尋 ROI，非 40MB 整張影像。
    /// 失敗（score &lt; threshold）→ IP 回 ERR（釘點 3：由上位機決策）。</summary>
    public async Task<JsonNode?> CheckAlignAsync(
        string panelId, int roiWidth, int roiHeight, byte[] roiPayload,
        CancellationToken ct = default)
    {
        if (roiPayload.Length != (long)roiWidth * roiHeight)
            throw new ArgumentException("roiPayload 長度必須等於 roiWidth*roiHeight (Mono8)");

        var prms = new JsonObject
        {
            ["panel_id"] = panelId,
            ["width"]    = roiWidth,
            ["height"]   = roiHeight,
            ["payload_bytes"] = roiPayload.Length,
        };
        return await SendCommandAsync("CHECK_ALIGN", prms, ct, payload: roiPayload);
    }

    /// <summary>通知 IP 對所有 zones 套回 ShiftX/Y（每片一次；LOAD_RECIPE 後再次對位時覆蓋）。</summary>
    public Task<JsonNode?> SetAlignAsync(double shiftX, double shiftY, CancellationToken ct = default)
        => SendCommandAsync("SET_ALIGN",
            new JsonObject { ["shift_x"] = shiftX, ["shift_y"] = shiftY }, ct);

    /// <summary>送一個命令並等回應。逾時 = timeout（未給 → <see cref="Timeouts"/> 該命令預設）與 ct 先到者；
    /// 逾時丟 <see cref="CommandTimeoutException"/>（「&lt;節點&gt; &lt;命令&gt; 逾時 N 秒」）並關掉連線（下次心跳重連）。</summary>
    public Task<JsonNode?> SendCommandAsync(string cmd, JsonObject? prms, CancellationToken ct = default,
                                            TimeSpan? timeout = null, byte[]? payload = null)
        => _link.RunAsync(cmd, prms, payload, timeout ?? Timeouts.For(cmd), ct);

    public void Dispose() => _link.Dispose();
}

/// <summary>逐 byte 安全讀「一行（\n 結尾）」，不吃掉後續 binary（本連線伺服器只回 JSON 行）。
/// 累積 raw bytes 到換行後「整行以 UTF-8 解碼」——不可逐 byte 轉 char，否則中文等多位元組 UTF-8 會亂碼。</summary>
internal sealed class StreamReaderLite
{
    private readonly NetworkStream _s;
    public StreamReaderLite(NetworkStream s) => _s = s;

    public async Task<string?> ReadLineAsync(CancellationToken ct)
    {
        // 取消（含心跳 2s timeout）時強制 Dispose 底層 stream → 逼 pending ReadAsync 立刻拋出，
        // 不讓「對端已死的半開 socket」把讀取（連同 IpClient 的命令鎖）卡住不放。
        using var reg = ct.Register(() => { try { _s.Dispose(); } catch { } });
        var buf = new System.Collections.Generic.List<byte>(256);
        var one = new byte[1];
        while (true)
        {
            int n = await _s.ReadAsync(one, 0, 1, ct);
            if (n <= 0) return buf.Count == 0 ? null : Decode(buf);
            byte b = one[0];
            if (b == (byte)'\n') return Decode(buf);
            if (b != (byte)'\r') buf.Add(b);
        }
    }

    private static string Decode(System.Collections.Generic.List<byte> buf)
        => Encoding.UTF8.GetString(buf.ToArray());   // 整行 UTF-8 解碼（支援中文多位元組）
}

/// <summary>命令逾時（訊息固定「&lt;節點&gt; &lt;命令&gt; 逾時 N 秒」；上位機 ERR / 異常卡 / log 直接用）。</summary>
public sealed class CommandTimeoutException : TimeoutException
{
    public string Node { get; }
    public string Command { get; }
    public TimeSpan Timeout { get; }
    public CommandTimeoutException(string node, string cmd, TimeSpan timeout, string extra = "")
        : base($"{node} {cmd} 逾時 {CommandTimeouts.Fmt(timeout)} 秒{extra}")
    { Node = node; Command = cmd; Timeout = timeout; }
}

/// <summary>命令佔用資訊（ConnectionManager 心跳判斷「命令卡住」用，K2）。</summary>
public interface ICommandBusyInfo
{
    string Node { get; set; }
    /// <summary>目前命令已佔用連線多久（沒有命令 = 0）。</summary>
    TimeSpan BusyFor { get; }
    /// <summary>目前命令自己的逾時（Infinite = 呼叫端指定無上限）。</summary>
    TimeSpan BusyTimeout { get; }
    string BusyCommand { get; }
}

/// <summary>
/// 每個命令的逾時表（2026-12-05，問題清單 A10 / K2）。預設值依命令實際耗時決定：
///   心跳 CHECK_HEALTH 5 s（＝ConnectionManager 心跳逾時）；一般查詢 / 設定 15 s；
///   IP LOAD_RECIPE 60 s（55 台 cam_recipes + 對位樣板解碼）、送圖 / 檢測 / 歸檔 60 s、小圖 / 預覽 30 s；
///   Grab GRAB_ARM 60 s（37 台冷啟外推約 23 s）、GRAB_START 60 s（未 ARM 時隱含冷啟 ARM）、
///   GRAB_STOP 40 s（Grab 自己最多等 30 s 再回 ERR）、LIST_CAMERAS / SET_CAM_MAP / TUNE_MEAN 30 s（GigE 列舉 / 開相機抓一幀）、
///   Grab LOAD_RECIPE 15 s（只換 panel_id）。
/// 呼叫端可逐命令改（Set）或單次指定（SendCommandAsync 的 timeout）；ct 先到則以 ct 為準。
/// </summary>
public sealed class CommandTimeouts
{
    public static readonly TimeSpan Heartbeat = TimeSpan.FromSeconds(5);
    public static readonly TimeSpan General = TimeSpan.FromSeconds(15);

    private readonly System.Collections.Concurrent.ConcurrentDictionary<string, TimeSpan> _map = new();
    public TimeSpan Default { get; set; } = General;

    public TimeSpan For(string cmd) => _map.TryGetValue(cmd, out var t) ? t : Default;
    public CommandTimeouts Set(string cmd, TimeSpan t) { _map[cmd] = t; return this; }
    public IReadOnlyDictionary<string, TimeSpan> Overrides => _map;

    public static CommandTimeouts ForIp() => new CommandTimeouts()
        .Set("CHECK_HEALTH", Heartbeat)
        .Set("LOAD_RECIPE", TimeSpan.FromSeconds(60))
        .Set("SEND_IMAGE_FOR_REVIEW", TimeSpan.FromSeconds(60))
        .Set("REVIEW_LOCAL_IMAGE", TimeSpan.FromSeconds(60))
        .Set("SORT_DEFECTS", TimeSpan.FromSeconds(60))
        .Set("GET_DEFECT_PATCHES_BATCH", TimeSpan.FromSeconds(30))
        .Set("SAVE_DEFECT_CLASSIFICATION", TimeSpan.FromSeconds(30))
        .Set("GET_IMAGE_PREVIEW", TimeSpan.FromSeconds(30));

    public static CommandTimeouts ForGrab() => new CommandTimeouts()
        .Set("CHECK_HEALTH", Heartbeat)
        .Set("GRAB_ARM", TimeSpan.FromSeconds(60))
        .Set("GRAB_START", TimeSpan.FromSeconds(60))
        .Set("GRAB_STOP", TimeSpan.FromSeconds(40))
        .Set("LIST_CAMERAS", TimeSpan.FromSeconds(30))
        .Set("SET_CAM_MAP", TimeSpan.FromSeconds(30))
        .Set("TUNE_MEAN", TimeSpan.FromSeconds(30));

    /// <summary>節點代理（AgentClient 每命令一條短連線）：LOOP 啟停 240 s、狀態 10 s、問答 250 s、截圖辨識 75 s、接線檢查 70 s、接線套用 310 s。</summary>
    public static CommandTimeouts ForAgent() => new CommandTimeouts()
        .Set("LOOP_STATUS", TimeSpan.FromSeconds(10))
        .Set("LOOP", TimeSpan.FromSeconds(240))
        .Set("LOOP_CHAT", TimeSpan.FromSeconds(250))
        .Set("LOOP_OCR", TimeSpan.FromSeconds(75))
        .Set("PLANT", TimeSpan.FromSeconds(70))          // 代理端 plantctl check / plan 60 s
        .Set("PLANT_APPLY", TimeSpan.FromSeconds(310));  // 代理端 apply 300 s

    internal static string Fmt(TimeSpan t) => t.TotalSeconds.ToString("0.##", System.Globalization.CultureInfo.InvariantCulture);
}

/// <summary>
/// IP / Grab 共用的「一條持久 TCP 連線 + 命令鎖」：每個命令都有逾時，逾時（或讀寫中出錯）→ 關掉這條連線
/// （晚到的回應不會被下一個命令誤讀）、釋放鎖，下回合心跳重連。等鎖的時間也算在該命令的逾時內。
/// </summary>
internal sealed class CommandLink : IDisposable
{
    private readonly SemaphoreSlim _lock = new(1, 1);
    private TcpClient? _tcp;
    private NetworkStream? _stream;
    private StreamReaderLite? _reader;
    private int _seq;
    private long _busyStart;                 // Stopwatch timestamp；0 = 沒有命令
    private TimeSpan _busyTimeout;
    private string _busyCmd = "";

    public CommandLink(string node, int port) { Node = node; Port = port; }
    public string Node { get; set; }
    public string Host { get; private set; } = "127.0.0.1";
    public int Port { get; private set; }
    public bool IsConnected => _tcp?.Connected == true;
    public bool IsBusy => _lock.CurrentCount == 0;
    public TimeSpan BusyFor => Interlocked.Read(ref _busyStart) is var t && t != 0 ? Stopwatch.GetElapsedTime(t) : TimeSpan.Zero;
    public TimeSpan BusyTimeout => _busyTimeout;
    public string BusyCommand => _busyCmd;

    public async Task ConnectAsync(string host, int port, CancellationToken ct)
    {
        await _lock.WaitAsync(ct);
        MarkBusy("CONNECT", Timeout.InfiniteTimeSpan);
        try
        {
            Close();
            Host = host; Port = port;
            _tcp = new TcpClient { NoDelay = true };
            await _tcp.ConnectAsync(host, port, ct);
            _stream = _tcp.GetStream();
            _reader = new StreamReaderLite(_stream);
        }
        catch { Close(); throw; }
        finally { Interlocked.Exchange(ref _busyStart, 0); _lock.Release(); }
    }

    public async Task<JsonNode?> RunAsync(string cmd, JsonObject? prms, byte[]? payload, TimeSpan timeout, CancellationToken ct)
    {
        using var deadline = timeout == Timeout.InfiniteTimeSpan ? new CancellationTokenSource() : new CancellationTokenSource(timeout);
        using var linked = CancellationTokenSource.CreateLinkedTokenSource(ct, deadline.Token);
        bool held = false;
        try
        {
            await _lock.WaitAsync(linked.Token);
            held = true;
            MarkBusy(cmd, timeout);
            var s = _stream; var r = _reader;
            if (s is null || r is null || _tcp?.Connected != true)
                throw new InvalidOperationException($"{Node} 未連線");
            var seq = Interlocked.Increment(ref _seq);
            var obj = new JsonObject { ["cmd"] = cmd, ["seq"] = seq, ["params"] = prms ?? new JsonObject() };
            await s.WriteAsync(Encoding.UTF8.GetBytes(obj.ToJsonString() + "\n"), linked.Token);
            if (payload is not null) await s.WriteAsync(payload, linked.Token);     // 緊接 binary payload
            await s.FlushAsync(linked.Token);
            var line = await r.ReadLineAsync(linked.Token);
            if (line is null) { Close(); return null; }      // 對端關閉
            return JsonNode.Parse(line);
        }
        catch (Exception) when (deadline.IsCancellationRequested && !ct.IsCancellationRequested)
        {
            // 讀取被取消時 StreamReaderLite 會 Dispose stream → 可能是 OCE / IOException / ObjectDisposed，一律視為逾時
            var extra = held ? "" : $"（前一個命令 {(_busyCmd == "" ? "?" : _busyCmd)} 還沒結束）";
            if (held) Close();
            throw new CommandTimeoutException(Node, cmd, timeout, extra);
        }
        catch (Exception) when (held)
        {
            Close();               // 呼叫端取消 / 讀寫錯 / 回應壞掉：連線狀態不明 → 關掉，下次重連
            throw;
        }
        finally
        {
            if (held) { Interlocked.Exchange(ref _busyStart, 0); _lock.Release(); }
        }
    }

    private void MarkBusy(string cmd, TimeSpan timeout)
    {
        _busyCmd = cmd; _busyTimeout = timeout;
        Interlocked.Exchange(ref _busyStart, Stopwatch.GetTimestamp());
    }

    public void Close()
    {
        try { _stream?.Dispose(); } catch { }
        try { _tcp?.Dispose(); } catch { }
        _stream = null; _reader = null; _tcp = null;
    }

    public void Dispose() { Close(); _lock.Dispose(); }
}
