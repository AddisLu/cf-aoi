using System.Collections.Generic;
using System.Linq;
using System;
using System.Net.Sockets;
using System.Text;
using System.Text.Json.Nodes;
using System.Threading;
using System.Threading.Tasks;
using CfAoiControl.Models;

namespace CfAoiControl.Controllers;

/// <summary>
/// TCP → Grab（預設 port 8100），newline-delimited JSON。每個命令都有逾時（<see cref="CommandTimeouts"/>），
/// 逾時丟 <see cref="CommandTimeoutException"/> 並關掉連線（不會讓命令鎖一直被占住；不變式 18）。
/// </summary>
public sealed class GrabClient : IDisposable, IHeartbeatClient, ICommandBusyInfo
{
    private readonly CommandLink _link = new("Grab", 8100);

    /// <summary>各命令逾時（預設見 <see cref="CommandTimeouts.ForGrab"/>：心跳 5 s、一般 15 s、GRAB_ARM / GRAB_START 60 s、GRAB_STOP 40 s…）。</summary>
    public CommandTimeouts Timeouts { get; } = CommandTimeouts.ForGrab();

    public string Host => _link.Host;
    public int Port => _link.Port;
    /// <summary>節點名（例 GrabA），逾時訊息用；ConnectionManager 啟動時設定。</summary>
    public string Node { get => _link.Node; set => _link.Node = value; }
    public bool IsConnected => _link.IsConnected;
    public bool IsBusy => _link.IsBusy;
    public TimeSpan BusyFor => _link.BusyFor;
    public TimeSpan BusyTimeout => _link.BusyTimeout;
    public string BusyCommand => _link.BusyCommand;
    public void Disconnect() => _link.Close();

    public Task ConnectAsync(string host, int port, CancellationToken ct = default)
        => _link.ConnectAsync(host, port, ct);

    public Task<JsonNode?> CheckHealthAsync(CancellationToken ct = default)
        => SendCommandAsync("CHECK_HEALTH", null, ct);

    /// <summary>CHECK_HEALTH 指定逾時（PanelHealth / 節拍逾時檢查用）。</summary>
    public Task<JsonNode?> CheckHealthAsync(TimeSpan timeout, CancellationToken ct = default)
        => SendCommandAsync("CHECK_HEALTH", null, ct, timeout);

    // ---- 取像觸發鏈（37 CCD 軟體觸發設計：CF_LOAD_RECIPE→ARM 預熱、CF_GRAB_START→觸發本體）----

    // LOAD_RECIPE：更新 Grab 端 panel_id（FrameHeader.panelId hash 來源）。
    public Task<JsonNode?> LoadRecipeAsync(string recipe, string panelId, CancellationToken ct = default)
        => SendCommandAsync("LOAD_RECIPE",
               new JsonObject { ["recipe"] = recipe, ["panel_id"] = panelId }, ct);

    // GRAB_ARM：預熱（開相機陣列+套曝光增益+RDMA connect），冪等。重活在此，觸發時零冷啟。
    public Task<JsonNode?> GrabArmAsync(CancellationToken ct = default)
        => SendCommandAsync("GRAB_ARM", null, ct);

    /// <summary>GRAB_ARM 帶停用的相機（降級運轉：缺的相機先停用，其他照常；2026-12-05）。空 = 同舊版。</summary>
    public Task<JsonNode?> GrabArmAsync(IReadOnlyCollection<int> disabled, CancellationToken ct = default)
        => GrabArmAsync(disabled, 0, ct);

    /// <summary>camCount &gt; 0：本次 ARM 要求的台數（停用後剩下的；沒 cam_map 的純 UserID 陣列必須給，Grab 才知道少一台是預期的）。</summary>
    public Task<JsonNode?> GrabArmAsync(IReadOnlyCollection<int> disabled, int camCount, CancellationToken ct = default)
    {
        if (disabled.Count == 0 && camCount <= 0) return GrabArmAsync(ct);
        var p = new JsonObject();
        if (disabled.Count > 0) p["disabled"] = new JsonArray(disabled.Select(d => (JsonNode)d).ToArray());
        if (camCount > 0) p["cam_count"] = camCount;
        return SendCommandAsync("GRAB_ARM", p, ct);
    }

    // GRAB_START：觸發本體（已 ARM 時僅 ms 級 start_all）。framesPerPanel=0 → 連續（legacy）。
    public Task<JsonNode?> GrabStartAsync(int timeoutMs, int framesPerPanel, CancellationToken ct = default)
        => GrabStartAsync(timeoutMs, framesPerPanel, Array.Empty<int>(), ct);

    /// <param name="edgeProbe">&gt; 0：觸發調機，Grab 量每台前 N 張的玻璃前緣（GET_EDGE 讀）；舊版 Grab 忽略這個參數。</param>
    public Task<JsonNode?> GrabStartAsync(int timeoutMs, int framesPerPanel, IReadOnlyCollection<int> disabled, CancellationToken ct = default, int edgeProbe = 0)
    {
        var p = new JsonObject { ["timeout_ms"] = timeoutMs, ["frames_per_panel"] = framesPerPanel };
        if (disabled.Count > 0) p["disabled"] = new JsonArray(disabled.Select(d => (JsonNode)d).ToArray());
        if (edgeProbe > 0) p["edge_probe"] = edgeProbe;
        return SendCommandAsync("GRAB_START", p, ct);
    }

    // GRAB_STOP：停止取像＋斷 RDMA（完全 teardown，解除 ARM）。
    public Task<JsonNode?> GrabStopAsync(CancellationToken ct = default)
        => SendCommandAsync("GRAB_STOP", null, ct);

    // Gap #2：設定相機曝光/增益；回傳 read-back actual 值。
    public async Task<CamParamsResult?> SetCamParamsAsync(
        int camId, double exposureUs, int gainRaw, CancellationToken ct = default)
    {
        var prms = new JsonObject
        {
            ["cam_id"]      = camId,
            ["exposure_us"] = exposureUs,
            ["gain_raw"]    = gainRaw,
        };
        var resp = await SendCommandAsync("SET_CAM_PARAMS", prms, ct);
        if (resp?["status"]?.GetValue<string>() != "OK") return null;
        return new CamParamsResult
        {
            ExposureUs       = resp["exposure_us"]?.GetValue<double>()        ?? exposureUs,
            GainRaw          = resp["gain_raw"]?.GetValue<int>()              ?? gainRaw,
            ExposureUsActual = resp["exposure_us_actual"]?.GetValue<double>() ?? exposureUs,
            GainRawActual    = resp["gain_raw_actual"]?.GetValue<int>()       ?? gainRaw,
        };
    }

    // Gap #2：讀取相機目前曝光/增益（相機未開時回傳 cam_config.json 值）。
    public async Task<CamParamsResult?> GetCamParamsAsync(
        int camId = 0, CancellationToken ct = default)
    {
        var prms = new JsonObject { ["cam_id"] = camId };
        var resp = await SendCommandAsync("GET_CAM_PARAMS", prms, ct);
        if (resp?["status"]?.GetValue<string>() != "OK") return null;
        var exp  = resp["exposure_us"]?.GetValue<double>() ?? 0;
        var gain = resp["gain_raw"]?.GetValue<int>()       ?? 256;
        return new CamParamsResult
        {
            ExposureUs       = exp,
            GainRaw          = gain,
            ExposureUsActual = exp,
            GainRawActual    = gain,
        };
    }

    // 調參效果確認：TUNE_MEAN（開相機免 RDMA → 設曝光/增益 → 抓 1 幀回 mean gray）。
    public async Task<CamParamsResult?> TuneMeanAsync(
        int camId, double exposureUs, int gainRaw, CancellationToken ct = default)
    {
        var prms = new JsonObject
        {
            ["cam_id"]      = camId,
            ["exposure_us"] = exposureUs,
            ["gain_raw"]    = gainRaw,
        };
        var resp = await SendCommandAsync("TUNE_MEAN", prms, ct);
        if (resp?["status"]?.GetValue<string>() != "OK") return null;
        return new CamParamsResult
        {
            ExposureUs       = exposureUs,
            GainRaw          = gainRaw,
            ExposureUsActual = resp["exposure_us_actual"]?.GetValue<double>() ?? exposureUs,
            GainRawActual    = resp["gain_raw_actual"]?.GetValue<int>()       ?? gainRaw,
            MeanGray         = resp["mean_gray"]?.GetValue<double>()          ?? -1,
        };
    }

    // GET_CAM_NODES：讀回 GigE 機器層參數（PixelFormat/Auto/Trigger/ROI/封包/行速率），供 UI 顯示。
    // camId 必帶：grab 端依 cam_id 路由（未帶=預設 0），多相機時才能逐台查行速率確認 8-way 速度。
    public async Task<CamNodesModel?> GetCamNodesAsync(int camId = 0, CancellationToken ct = default)
    {
        var resp = await SendCommandAsync("GET_CAM_NODES", new JsonObject { ["cam_id"] = camId }, ct);
        if (resp?["status"]?.GetValue<string>() != "OK") return null;
        var n = resp["nodes"];
        if (n is null) return null;
        return new CamNodesModel
        {
            PixelFormat     = n["pixel_format"]?.GetValue<string>()     ?? "",
            ExposureAuto    = n["exposure_auto"]?.GetValue<string>()    ?? "",
            GainAuto        = n["gain_auto"]?.GetValue<string>()        ?? "",
            TriggerMode     = n["trigger_mode"]?.GetValue<string>()     ?? "",
            TriggerSelector = n["trigger_selector"]?.GetValue<string>() ?? "",
            TriggerSource   = n["trigger_source"]?.GetValue<string>()   ?? "",
            Width           = n["width"]?.GetValue<long>()      ?? 0,
            Height          = n["height"]?.GetValue<long>()     ?? 0,
            PacketSize      = n["packet_size"]?.GetValue<long>() ?? 0,
            Scpd            = n["scpd"]?.GetValue<long>()        ?? 0,
            LineRateSet       = n["line_rate_set"]?.GetValue<double>()       ?? 0,
            LineRateResulting = n["line_rate_resulting"]?.GetValue<double>() ?? 0,
        };
    }

    /// <summary>8-way 速度確認：讀回指定相機的行速率並對照產線預期值（見 CamNodesModel.IsLineRateOk）。
    /// 回傳 null = 相機查詢失敗（未連線/cam_id 不存在），而非「速度異常」——呼叫端須分開處理。</summary>
    public async Task<bool?> CheckLineRateAsync(
        int camId, double expectedHz, double toleranceRatio = 0.02, CancellationToken ct = default)
    {
        var nodes = await GetCamNodesAsync(camId, ct);
        return nodes?.IsLineRateOk(expectedHz, toleranceRatio);
    }

    // 相機陣列總覽：LIST_CAMERAS（唯讀列舉）。回傳每台 {cam_id,mac,model,ip,online,persistent,...}。
    public async Task<System.Collections.Generic.List<CameraInfoModel>?> ListCamerasAsync(CancellationToken ct = default)
    {
        var resp = await SendCommandAsync("LIST_CAMERAS", null, ct);
        if (resp?["status"]?.GetValue<string>() != "OK") return null;
        var list = new System.Collections.Generic.List<CameraInfoModel>();
        if (resp["cameras"] is JsonArray arr)
        {
            foreach (var n in arr)
            {
                if (n is null) continue;
                list.Add(new CameraInfoModel
                {
                    CamId       = n["cam_id"]?.GetValue<int>()        ?? 0,
                    Mac         = n["mac"]?.GetValue<string>()        ?? "",
                    Model       = n["model"]?.GetValue<string>()      ?? "",
                    Serial      = n["serial"]?.GetValue<string>()     ?? "",
                    Ip          = n["ip"]?.GetValue<string>()         ?? "",
                    Online      = n["online"]?.GetValue<bool>()       ?? true,
                    Persistent  = n["persistent"]?.GetValue<bool>()   ?? false,
                    IpConfig    = n["ip_config"]?.GetValue<string>()  ?? "",
                    DeviceClass = n["device_class"]?.GetValue<string>() ?? "",
                    // Gap #21（grab cam_map.json 綁定）。舊版 grab 不回這兩欄 →
                    // 預設 ""/false，行為自動退回「全部未綁」的舊樣子，不可拋例外。
                    CcdId       = n["ccd_id"]?.GetValue<string>()     ?? "",
                    Bound       = n["bound"]?.GetValue<bool>()        ?? false,
                    UserId      = n["user_id"]?.GetValue<string>()    ?? "",
                    BindSource  = n["bind_source"]?.GetValue<string>() ?? "",
                });
            }
        }
        return list;
    }

    /// <summary>
    /// Gap #21 綁定動作：送**完整**映射表給 Grab 寫入 cam_map.json 並重載。
    /// 刻意送完整表而非增量——增量語意在兩端各自維護狀態時極易分歧；
    /// 一次覆蓋全表，Control 畫面上看到什麼就是檔案裡的什麼。
    /// entries 每筆 {mac, cam_id, ccd_id}。取像中 Grab 會回 ERR（改映射=改相機身分）。
    /// </summary>
    public async Task<JsonNode?> SetCamMapAsync(
        System.Collections.Generic.IEnumerable<(string Mac, int CamId, string CcdId)> entries,
        CancellationToken ct = default)
    {
        var arr = new JsonArray();
        foreach (var e in entries)
            arr.Add(new JsonObject
            {
                ["mac"]    = e.Mac,
                ["cam_id"] = e.CamId,
                ["ccd_id"] = e.CcdId,
            });
        return await SendCommandAsync("SET_CAM_MAP", new JsonObject { ["entries"] = arr }, ct);
    }

    /// <summary>同上，但條目可以是名稱對照（user_id = 相機名字 M4_6；V.Grab.2026.12.02 起）。
    /// 每筆 mac / user_id 二選一。只要有一筆 user_id，Grab 就以這份為準（不保留舊檔的名稱對照）。</summary>
    public async Task<JsonNode?> SetCamMapAsync(
        System.Collections.Generic.IEnumerable<Models.CamMapEntry> entries, CancellationToken ct = default)
        => await SendCommandAsync("SET_CAM_MAP", new JsonObject { ["entries"] = CamMapJson(entries) }, ct);

    internal static JsonArray CamMapJson(System.Collections.Generic.IEnumerable<Models.CamMapEntry> entries)
    {
        var arr = new JsonArray();
        foreach (var e in entries)
        {
            var o = new JsonObject();
            if (e.UserId.Length > 0) o["user_id"] = e.UserId; else o["mac"] = e.Mac;
            o["cam_id"] = e.CamId;
            o["ccd_id"] = e.CcdId;
            arr.Add(o);
        }
        return arr;
    }

    /// <summary>送一個命令並等回應。逾時 = timeout（未給 → <see cref="Timeouts"/> 該命令預設）與 ct 先到者；
    /// 逾時丟 <see cref="CommandTimeoutException"/>（「&lt;節點&gt; &lt;命令&gt; 逾時 N 秒」）並關掉連線（下次心跳重連）。</summary>
    public Task<JsonNode?> SendCommandAsync(string cmd, JsonObject? prms, CancellationToken ct = default, TimeSpan? timeout = null)
        => _link.RunAsync(cmd, prms, null, timeout ?? Timeouts.For(cmd), ct);

    public void Dispose() => _link.Dispose();
}
