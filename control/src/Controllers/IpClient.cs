using System;
using System.Collections.Generic;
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
public sealed class IpClient : IDisposable, IHeartbeatClient
{
    private readonly SemaphoreSlim _lock = new(1, 1);
    private TcpClient? _tcp;
    private NetworkStream? _stream;
    private StreamReaderLite? _reader;
    private int _seq;

    public string Host { get; private set; } = "127.0.0.1";
    public int Port { get; private set; } = 8200;
    public bool IsConnected => _tcp?.Connected == true;
    public bool IsBusy => _lock.CurrentCount == 0;        // 有命令持有鎖 → 進行中
    public void Disconnect() => CloseInternal();

    public async Task ConnectAsync(string host, int port, CancellationToken ct = default)
    {
        await _lock.WaitAsync(ct);
        try
        {
            CloseInternal();
            Host = host; Port = port;
            _tcp = new TcpClient { NoDelay = true };
            await _tcp.ConnectAsync(host, port, ct);
            _stream = _tcp.GetStream();
            _reader = new StreamReaderLite(_stream);
        }
        finally { _lock.Release(); }
    }

    public Task<JsonNode?> CheckHealthAsync(CancellationToken ct = default)
        => SendCommandAsync("CHECK_HEALTH", null, ct);

    public Task<JsonNode?> GetStatusAsync(CancellationToken ct = default)
        => SendCommandAsync("GET_STATUS", null, ct);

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

        await _lock.WaitAsync(ct);
        try
        {
            EnsureOpen();
            var seq = Interlocked.Increment(ref _seq);
            var cmd = new JsonObject
            {
                ["cmd"] = "SEND_IMAGE_FOR_REVIEW",
                ["seq"] = seq,
                ["params"] = new JsonObject
                {
                    ["panel_id"] = panelId, ["cam_id"] = camId,
                    ["width"] = width, ["height"] = height,
                    ["frame_seq"] = frameSeq, ["payload_bytes"] = payload.Length,
                    ["last"] = last,
                    ["debug"] = debug,   // true → IP 存全部缺陷小圖（供 DefectSort）；預設只存結果+overlay
                },
            };
            var line = cmd.ToJsonString() + "\n";
            await _stream!.WriteAsync(Encoding.UTF8.GetBytes(line), ct);
            await _stream.WriteAsync(payload, ct);          // 緊接 binary payload
            await _stream.FlushAsync(ct);
            var resp = await _reader!.ReadLineAsync(ct);
            return resp is null ? null : JsonNode.Parse(resp);
        }
        finally { _lock.Release(); }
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

        await _lock.WaitAsync(ct);
        try
        {
            EnsureOpen();
            var seq = Interlocked.Increment(ref _seq);
            var cmd = new JsonObject
            {
                ["cmd"] = "CHECK_ALIGN",
                ["seq"] = seq,
                ["params"] = new JsonObject
                {
                    ["panel_id"] = panelId,
                    ["width"]    = roiWidth,
                    ["height"]   = roiHeight,
                    ["payload_bytes"] = roiPayload.Length,
                },
            };
            var line = cmd.ToJsonString() + "\n";
            await _stream!.WriteAsync(Encoding.UTF8.GetBytes(line), ct);
            await _stream.WriteAsync(roiPayload, ct);
            await _stream.FlushAsync(ct);
            var resp = await _reader!.ReadLineAsync(ct);
            return resp is null ? null : JsonNode.Parse(resp);
        }
        finally { _lock.Release(); }
    }

    /// <summary>通知 IP 對所有 zones 套回 ShiftX/Y（每片一次；LOAD_RECIPE 後再次對位時覆蓋）。</summary>
    public Task<JsonNode?> SetAlignAsync(double shiftX, double shiftY, CancellationToken ct = default)
        => SendCommandAsync("SET_ALIGN",
            new JsonObject { ["shift_x"] = shiftX, ["shift_y"] = shiftY }, ct);

    private async Task<JsonNode?> SendCommandAsync(string cmd, JsonObject? prms, CancellationToken ct)
    {
        await _lock.WaitAsync(ct);
        try
        {
            EnsureOpen();
            var seq = Interlocked.Increment(ref _seq);
            var obj = new JsonObject { ["cmd"] = cmd, ["seq"] = seq, ["params"] = prms ?? new JsonObject() };
            var line = obj.ToJsonString() + "\n";
            await _stream!.WriteAsync(Encoding.UTF8.GetBytes(line), ct);
            await _stream.FlushAsync(ct);
            var resp = await _reader!.ReadLineAsync(ct);
            return resp is null ? null : JsonNode.Parse(resp);
        }
        finally { _lock.Release(); }
    }

    private void EnsureOpen()
    {
        if (_stream is null || _reader is null || _tcp?.Connected != true)
            throw new InvalidOperationException("IpClient 未連線");
    }

    private void CloseInternal()
    {
        try { _stream?.Dispose(); } catch { }
        try { _tcp?.Dispose(); } catch { }
        _stream = null; _reader = null; _tcp = null;
    }

    public void Dispose() { CloseInternal(); _lock.Dispose(); }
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
