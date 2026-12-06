// ═══ 📖 手冊對照（docs/html/cf-aoi-training.html，開啟後 ⌘K 搜章節）═══
// [手冊 ch2] 協議三層動畫（CF_ 文字↔JSON）/ 誠實失敗（決策 A）
// [手冊 r3] R3.2 類別地圖（⚠ detectMode P(9) 與模擬器管線數差異=審計 P3-7）
// ═══════════════════════════════════════════════════════════════
using System;
using System.Collections.Generic;
using System.IO;
using System.Net;
using System.Net.Sockets;
using System.Text;
using System.Threading;
using System.Threading.Tasks;
using System.Xml.Linq;
using CfAoiControl.Services;

namespace CfAoiControl.Controllers;

/// <summary>
/// TCP server ← 上位機（Master Controller）。遷移自 legacy PrjCfAoi/Class/MainProc.cs，移除 MIL/Camera。
///
/// ★ 真實協議（考古自 frmCfAoi/Common.cs/MainProc.cs，取代先前錯誤的 LoadRecipe|RECIPE|PANEL 假設）：
///   - port **8787**、命令前綴 **CF_**、'|' 分隔、'\r\n' 結尾（規格書／模擬器）；
///     **真上位機實際送 XML 框** `<Request><Command>…</Command><Param1..9>…</Request>`、無結尾字元，
///     2026-12-03 起兩種都收（每條連線看第一個位元組自動判斷，見 HandleClientAsync）。
///   - 回應走 9 參數：`OK|p1|p2|…|p9` 或 `ERR|…|{errMsg在p9}`。
///   命令：
///   - CF_LOAD_RECIPE|{recipe}|{panelId}|{yyyy-MM-dd-HH-mm-ss}|||||||{detectMode 0=inline/1=offline}
///   - CF_GRAB_START|{timeoutMs}                （範例 40000）
///   - CF_CHECK_ALIGN                            → OK|{camStatus}|{shiftX}|{shiftY}
///   - CF_SET_ALIGN|{result}|{shiftX}|{shiftY}
///   - CF_GET_RESULT                             → OK|{IP0_ResultInfo.xml,IP1_...}|{900,50,...}|{未檢 CCD，例 CCD05,CCD12}
///     （回各 IP 的 ResultInfo.xml 路徑 + 缺陷數，逗號分隔，**非 JSON**）
/// 內部把命令轉成對 IP 的 JSON 呼叫（透過 callbacks，ViewModel 不直接碰 TCP）。
/// 不變式：上位機命令名稱/格式不可更改；連線失敗不阻塞啟動。
/// </summary>
public sealed class UpstreamServer : IDisposable
{
    public const string CF_READY        = "CF_READY";
    public const string CF_LOAD_RECIPE  = "CF_LOAD_RECIPE";
    public const string CF_GRAB_START   = "CF_GRAB_START";
    public const string CF_CHECK_ALIGN  = "CF_CHECK_ALIGN";
    public const string CF_SET_ALIGN    = "CF_SET_ALIGN";
    public const string CF_GET_RESULT   = "CF_GET_RESULT";
    public const string CF_STOP         = "CF_STOP";

    // NotInspected：略過（不檢）的 CCD，逗號分隔（例 "CCD05,CCD12"）→ 回應第 3 參數；上位機據此決定放行 / 停線。
    // Ok=false：結果取不到（例 Spark 離線）→ 回 ERR + Error，**不可**回 OK|空|0（上位機會當成 0 缺陷 PASS；2026-12-05 修）。
    public sealed record GetResultPayload(string FilePaths, string DefectCounts, string NotInspected = "",
                                          bool Ok = true, string Error = "");

    /// <summary>回呼失敗時的原因（人話，附在 ERR 訊息後；每次命令前清空）。上位機命令依序處理，無並行。</summary>
    public string LastError { get; set; } = "";

    // CHECK_ALIGN 回應：ok=false 代表對位失敗（score 過低），由上位機決策（釘點 3）
    // Status = 回應第 1 參數（舊版 CamStatus 名：Cs_AlignSet / Cs_AlignFail / Cs_AlignError）
    public sealed record CheckAlignPayload(bool Ok, double ShiftX, double ShiftY, string Error = "", string Status = "Cs_AlignSet");

    // (recipe, panelId, detectMode) → 成功與否
    public Func<string, string, string, Task<bool>>? OnLoadRecipe { get; set; }
    public Func<string, Task<bool>>? OnGrabStart { get; set; }   // (timeoutMs)
    public Func<Task<GetResultPayload>>? OnGetResult { get; set; }
    // CHECK_ALIGN：裁搜尋 ROI → IP → 回 ShiftX/Y（失敗 ok=false，由上位機決策，釘點 3）
    public Func<Task<CheckAlignPayload>>? OnCheckAlign { get; set; }
    // SET_ALIGN：(狀態 Cs_AlignSet/Cs_AlignFail, shiftX, shiftY)；參數格式由 UpstreamServer 先驗（同舊版 MainProc.cs:800-893）
    public Func<string, double, double, Task>? OnSetAlign { get; set; }
    // STOP（#25）：中斷目前取像/檢測。offline 無取像對象 → 不綁 → 誠實失敗 ERR（決策 A，待 Step4+/相機）
    public Func<Task<bool>>? OnStop { get; set; }
    // READY：系統是否可生產（Grab + IP 皆連線）。null → 一律 OK（舊行為，僅供無接線的測試）。
    // 原本 CF_READY 一律回 OK —— Grab/IP 沒起來上位機也以為就緒，送料後才在 GRAB_START 失敗。
    public Func<(bool Ok, string Error)>? OnReady { get; set; }
    // 上位機 client 連上(true)/斷線(false) → 連線燈（真狀態）
    public Action<bool>? OnConnectedChanged { get; set; }

    // 原因不可含 '|'（回應以 '|' 分隔欄位）
    private string WithReason(string head) => string.IsNullOrEmpty(LastError) ? head : $"{head}: {LastError.Replace('|', '/')}";

    private TcpListener? _listener;
    private CancellationTokenSource? _cts;
    private readonly int _port;
    private readonly Action<string>? _log;
    public bool IsListening { get; private set; }

    public UpstreamServer(int port, Action<string>? log = null) { _port = port; _log = log; }

    public void Start()
    {
        _cts = new CancellationTokenSource();
        _ = Task.Run(() => AcceptLoopAsync(_cts.Token));
    }

    private async Task AcceptLoopAsync(CancellationToken ct)
    {
        try
        {
            _listener = new TcpListener(IPAddress.Any, _port);   // 真實上位機 port = 8787
            _listener.Start();
            IsListening = true;
            _log?.Invoke($"[Upstream] 監聽 port {_port}（CF_ 協議）");
        }
        catch (Exception ex) { _log?.Invoke($"[Upstream] 無法監聽 {_port}: {ex.Message}"); return; }

        // ⚠️ 已知限制（docs/code_review_20260802.md K10）：接受多條上位機連線且各自獨立處理——
        // 任一條斷開就會 OnConnectedChanged(false) 把燈轉紅（即使真上位機仍連著），且命令會併發進入共用狀態。
        while (!ct.IsCancellationRequested)
        {
            TcpClient client;
            try { client = await _listener.AcceptTcpClientAsync(ct); }
            catch { break; }
            _ = Task.Run(() => HandleClientAsync(client, ct), ct);
        }
    }

    // ── 框格式（2026-12-03）──────────────────────────────────────────────────────────
    // 真上位機（AUO SubSystemControl.dll；現場 2026-11-04 抓包、Addis 的 TcpIpClientSide 同一格式）送的是
    //   <Request><Command>CF_LOAD_RECIPE</Command><Param1>…</Param1>…<Param9>…</Param9></Request>
    // **沒有任何結尾字元**，回覆也要同一種框：<Response><Result>OK</Result><Param1>…<Param9>…</Response>。
    // 原本這裡只 ReadLine + Split('|')：XML 沒有換行 → 永遠湊不成一行 → 不回覆 → 上位機逾時。
    // 現在每條連線看**第一個非空白位元組**決定格式：'<' = XML 框（以 </Request> 為邊界），其餘 = 文字行
    // （CF_X|p1|…|p9\r\n，upstream_simulator / selftest 走這條，行為不變）。做法同 tools/upstream_tester。
    private const int MaxFrameBytes = 64 * 1024;          // 一則命令遠小於此；超過視為對方格式錯亂 → 斷線
    private static readonly byte[] XmlReqEnd = Encoding.ASCII.GetBytes("</Request>");

    private sealed record Reply(bool Ok, string P1 = "", string P2 = "", string P3 = "", string ErrMsg = "");

    private async Task HandleClientAsync(TcpClient client, CancellationToken ct)
    {
        OnConnectedChanged?.Invoke(true);
        // 來源（cf_*.log 每行都記；多條上位機連線時分得出是哪一條）
        string src;
        try { src = client.Client.RemoteEndPoint?.ToString() ?? "?"; } catch { src = "?"; }
        try
        {
        using (client)
        await using (var stream = client.GetStream())
        {
            var buf = new List<byte>(1024);
            var tmp = new byte[4096];
            bool? xmlMode = null;                          // null = 還沒看出來
            var utf8 = new UTF8Encoding(false);
            var sw = new System.Diagnostics.Stopwatch();
            while (!ct.IsCancellationRequested)
            {
                // 1) 把緩衝區裡已經完整的命令逐一處理（兩則黏在同一段 TCP 也要拆得開）
                while (true)
                {
                    if (xmlMode is null)
                    {
                        int first = FirstNonWhitespace(buf);
                        if (first < 0) break;              // 只有空白，還看不出格式
                        xmlMode = buf[first] == (byte)'<';
                        if (xmlMode == true) _log?.Invoke("[Upstream] 對方走 XML 框格式（<Request>…</Request>，無結尾字元）");
                    }
                    string[]? p;
                    string raw;
                    if (xmlMode == true)
                    {
                        int end = IndexOf(buf, XmlReqEnd);
                        if (end < 0) break;
                        var frame = utf8.GetString(buf.GetRange(0, end + XmlReqEnd.Length).ToArray());
                        buf.RemoveRange(0, end + XmlReqEnd.Length);
                        raw = frame;
                        sw.Restart();
                        p = ParseXmlRequest(frame);
                        if (p is null)
                        {
                            _log?.Invoke($"[Upstream] 看不懂的 XML 框：{Clip(frame)}");
                            var badText = ReplyText(true, new Reply(false, ErrMsg: "bad xml request"));
                            LogCf(src, raw, badText, sw.ElapsedMilliseconds);
                            await SendTextAsync(stream, utf8, badText, ct);
                            continue;
                        }
                    }
                    else
                    {
                        int nl = buf.IndexOf((byte)'\n');
                        if (nl < 0) break;
                        var line = utf8.GetString(buf.GetRange(0, nl).ToArray()).TrimEnd('\r');
                        buf.RemoveRange(0, nl + 1);
                        if (line.Trim().Length == 0) continue;
                        raw = line;
                        sw.Restart();
                        p = line.Split('|');
                    }
                    Reply reply;
                    try { reply = await DispatchAsync(p); }
                    catch (Exception ex) { reply = new Reply(false, ErrMsg: ex.Message); }
                    var text = ReplyText(xmlMode == true, reply);
                    // 先落地再回：上位機收到回應時這一行一定已在 cf_*.log（耗時 = 收齊命令 → 回應備妥）
                    LogCf(src, raw, text, sw.ElapsedMilliseconds);
                    await SendTextAsync(stream, utf8, text, ct);
                }

                // 2) 再讀
                if (buf.Count > MaxFrameBytes)
                {
                    _log?.Invoke($"[Upstream] 收到 {buf.Count} bytes 仍湊不成一則命令 → 斷線。開頭：{Clip(utf8.GetString(buf.GetRange(0, 200).ToArray()))}");
                    break;
                }
                int n;
                try { n = await stream.ReadAsync(tmp.AsMemory(0, tmp.Length), ct); }
                catch { break; }
                if (n <= 0) break;
                for (int i = 0; i < n; i++) buf.Add(tmp[i]);
            }
            // 對方斷線時還留著湊不成命令的資料 → 印出來（「連得上但沒反應」要先看原始位元組，2026-11-04 教訓）
            if (FirstNonWhitespace(buf) >= 0)
                _log?.Invoke($"[Upstream] 斷線時仍有 {buf.Count} bytes 湊不成一則命令：{Clip(utf8.GetString(buf.ToArray()))}");
        }
        }
        catch (Exception ex) { _log?.Invoke($"[Upstream] 連線處理中斷：{ex.Message}"); }
        finally { OnConnectedChanged?.Invoke(false); }
    }

    // 命令重入防呆（舊版對照 A#6，2026-12-06；舊版 MainProc.cs:376-381 等「already in CF_xxx」）：
    // 每條上位機連線各自並行處理，原本同時進來的 LOAD_RECIPE / GET_RESULT 會互相覆蓋共用狀態（LastError、LastLoad、配方）。
    // 現在同一時間只執行一則；執行中又收到 → 立刻回 ERR busy（舊版擋下時回 OK + 訊息，上位機會誤以為成功，故改 ERR）。
    // CF_READY（唯讀查詢）與 CF_STOP（要能中斷進行中的取像）不排隊、不擋。
    private readonly SemaphoreSlim _cmdLock = new(1, 1);
    private volatile string _curCmd = "";
    internal string CurrentCommand => _curCmd;

    /// <summary>執行一則命令。p[0]=命令、p[1..9]=Param1..9（兩種框格式共用）。</summary>
    private async Task<Reply> DispatchAsync(string[] p)
    {
        var cmd = p[0].Trim().ToUpperInvariant();
        if (cmd is CF_READY or CF_STOP) return await DispatchCoreAsync(p);
        if (!_cmdLock.Wait(0))
        {
            var cur = _curCmd;
            _log?.Invoke($"[Upstream] {cmd} 被擋：{cur} 還在執行");
            return new Reply(false, ErrMsg: $"busy: already in {(cur.Length > 0 ? cur : "another command")}");
        }
        try
        {
            _curCmd = cmd;
            return await DispatchCoreAsync(p);
        }
        finally
        {
            _curCmd = "";
            _cmdLock.Release();
        }
    }

    private async Task<Reply> DispatchCoreAsync(string[] p)
    {
        var cmd = p[0].Trim().ToUpperInvariant();
        string P(int i) => i < p.Length ? p[i] : "";
        switch (cmd)
        {
            case CF_LOAD_RECIPE:
            {
                // p1=recipe, p2=panelId, p3=datetime, p9=detectMode
                LastError = "";
                var ok = OnLoadRecipe is null || await OnLoadRecipe(P(1), P(2), P(9));
                return new Reply(ok, ErrMsg: ok ? "" : WithReason("load recipe failed"));
            }
            case CF_GRAB_START:
            {
                // ★A 誠實失敗：offline 無取像對象，不假 OK（待 Step4+/相機）
                if (OnGrabStart is null)
                    return new Reply(false, ErrMsg: "GRAB_START 未支援：offline 無取像對象（待 Step4+/相機）");
                LastError = "";
                var ok = await OnGrabStart(P(1));
                return new Reply(ok, ErrMsg: ok ? "" : WithReason("grab failed"));
            }
            case CF_CHECK_ALIGN:
            {
                // ★A 誠實失敗：未接對位（offline）不再回假 OK|0|0（會讓上位機誤判已對位）；待 #1/Step4
                if (OnCheckAlign is null)
                    return new Reply(false, ErrMsg: "CHECK_ALIGN 未支援：offline 未執行對位（待 #1/Step4）");
                var ar = await OnCheckAlign();
                // 失敗回 ERR，讓上位機決策；成功 p1=CamStatus 名, p2=shiftX, p3=shiftY（對齊 legacy MainProc.cs:766-769）
                var ic = System.Globalization.CultureInfo.InvariantCulture;
                return new Reply(ar.Ok, ar.Status, ar.ShiftX.ToString(ic), ar.ShiftY.ToString(ic),
                                 ErrMsg: ar.Ok ? "" : ar.Error.Replace('|', '/'));
            }
            case CF_SET_ALIGN:
            {
                // ★A 誠實失敗：未接對位（offline）不再永遠回 OK（假成功）
                if (OnSetAlign is null)
                    return new Reply(false, ErrMsg: "SET_ALIGN 未支援：offline 不套用對位");
                // 舊版 MainProc.cs:820-857：P1 空 → ERR；P1 = Cs_AlignSet / Cs_AlignFail 且 P2/P3 是數字 → OK；其餘 → ERR
                var st = P(1).Trim();
                if (st.Length == 0) return new Reply(false, ErrMsg: "Set Align : CamStatus=Cs_AlignFail");
                var ic = System.Globalization.CultureInfo.InvariantCulture;
                const System.Globalization.NumberStyles ns = System.Globalization.NumberStyles.Float;
                if (!double.TryParse(P(2), ns, ic, out double sx) || !double.TryParse(P(3), ns, ic, out double sy))
                    return new Reply(false, ErrMsg: $"Convert fail : AlignResult={st}, ShiftX={P(2)}, ShiftY={P(3)}".Replace('|', '/'));
                string? status = st.Equals("Cs_AlignSet", StringComparison.OrdinalIgnoreCase) ? "Cs_AlignSet"
                               : st.Equals("Cs_AlignFail", StringComparison.OrdinalIgnoreCase) ? "Cs_AlignFail" : null;
                if (status is null) return new Reply(false, ErrMsg: $"Status error : CamStatus={st}".Replace('|', '/'));
                await OnSetAlign(status, sx, sy);
                return new Reply(true);
            }
            case CF_GET_RESULT:
            {
                var r = OnGetResult is null ? new GetResultPayload("", "0") : await OnGetResult();
                return r.Ok ? new Reply(true, r.FilePaths, r.DefectCounts, r.NotInspected)
                            : new Reply(false, ErrMsg: "result unavailable: " + r.Error.Replace('|', '/'));
            }
            case CF_STOP:
            {
                // #25：中斷取像/檢測。★A 誠實失敗：offline 無取像對象可停 → ERR（待 Step4+/相機）
                if (OnStop is null)
                    return new Reply(false, ErrMsg: "STOP 未支援：offline 無取像對象可停（待 Step4+/相機）");
                LastError = "";
                var ok = await OnStop();
                return new Reply(ok, ErrMsg: ok ? "" : WithReason("stop failed"));
            }
            case CF_READY:
            {
                var (ok, err) = OnReady?.Invoke() ?? (true, "");
                return new Reply(ok, ErrMsg: ok ? "" : err);
            }
            default:
                return new Reply(false, ErrMsg: $"unknown cmd: {cmd}");
        }
    }

    // 文字行：照舊 9 參數 + \r\n。XML：同樣 9 個 Param，**不加結尾字元**（對方以 </Response> 為邊界）。
    private static string ReplyText(bool xml, Reply r)
        => xml ? XmlResp(r) : Resp(r.Ok, p1: r.P1, p2: r.P2, p3: r.P3, errMsg: r.ErrMsg) + "\r\n";

    private static async Task SendTextAsync(NetworkStream stream, Encoding enc, string text, CancellationToken ct)
    {
        var bytes = enc.GetBytes(text);
        await stream.WriteAsync(bytes.AsMemory(0, bytes.Length), ct);
        await stream.FlushAsync(ct);
    }

    /// <summary>一個完整的 &lt;Request&gt;…&lt;/Request&gt; → [cmd, p1..p9]；看不懂回 null。</summary>
    internal static string[]? ParseXmlRequest(string frame)
    {
        try
        {
            var start = frame.IndexOf('<');
            if (start < 0) return null;
            var root = XElement.Parse(frame.Substring(start));   // 若前面帶 <?xml …?> 宣告，XElement.Parse 也吃
            if (root.Name.LocalName != "Request") return null;
            var p = new string[10];
            p[0] = (root.Element("Command")?.Value ?? "").Trim();
            if (p[0].Length == 0) return null;
            for (int i = 1; i <= 9; i++) p[i] = root.Element("Param" + i)?.Value ?? "";
            return p;
        }
        catch { return null; }
    }

    // <Response><Result>OK|ERR</Result><Param1>…</Param1>…<Param9>{errMsg}</Param9></Response>
    // 內容經 XElement 跳脫（& < >）；空值寫成 <ParamN></ParamN>（不寫自閉合，舊 DLL 的解析器不一定吃）。
    internal static string XmlResp(bool ok, string p1 = "", string p2 = "", string p3 = "", string errMsg = "")
    {
        var vals = new[] { p1, p2, p3, "", "", "", "", "", errMsg };
        var resp = new XElement("Response", new XElement("Result", ok ? "OK" : "ERR"));
        for (int i = 0; i < 9; i++) resp.Add(new XElement("Param" + (i + 1), vals[i] ?? ""));
        return resp.ToString(SaveOptions.DisableFormatting);
    }
    private static string XmlResp(Reply r) => XmlResp(r.Ok, r.P1, r.P2, r.P3, r.ErrMsg);

    private static int FirstNonWhitespace(List<byte> b)
    {
        for (int i = 0; i < b.Count; i++)
            if (b[i] != (byte)' ' && b[i] != (byte)'\r' && b[i] != (byte)'\n' && b[i] != (byte)'\t') return i;
        return -1;
    }

    private static int IndexOf(List<byte> hay, byte[] needle)
    {
        for (int i = 0; i + needle.Length <= hay.Count; i++)
        {
            int j = 0;
            while (j < needle.Length && hay[i + j] == needle[j]) j++;
            if (j == needle.Length) return i;
        }
        return -1;
    }

    /// <summary>
    /// CF 命令進出落地（問題清單 C1，2026-12-05）：&lt;程式目錄&gt;/logs/cf_&lt;yyyyMMdd&gt;.log，成功 / 失敗都記，一行一則：
    ///   `yyyy-MM-dd HH:mm:ss.fff\tfrom=IP:port\tms=耗時\treq=原始命令\tresp=原始回應`
    /// 以 tab 分欄（命令本身用 '|' 分隔、XML 框也不含 tab）；原始內容的換行 → `\n` 字面、tab → 空白、結尾 \r\n 去掉。
    /// 寫失敗由 LogFiles 吞掉（只印 stderr），不影響回覆上位機。
    /// </summary>
    internal static string FormatCfLine(DateTime t, string src, string req, string resp, long ms)
        => $"{LogFiles.Stamp(t)}\tfrom={src}\tms={ms}\treq={LogFiles.OneLine(req)}\tresp={LogFiles.OneLine(resp.TrimEnd('\r', '\n'))}";

    private static void LogCf(string src, string req, string resp, long ms)
    {
        try
        {
            var now = DateTime.Now;
            LogFiles.Append(LogFiles.CfPrefix, now, FormatCfLine(now, src, req, resp, ms));
        }
        catch { /* 落地失敗不可影響回覆 */ }
    }

    private static string Clip(string s) => s.Length <= 200 ? s : s.Substring(0, 200) + "…";

    // 9 參數回應：OK|p1|…|p8|{p9=errMsg} 或 ERR|…
    private static string Resp(bool ok, string p1 = "", string p2 = "", string p3 = "",
                               string p4 = "", string p5 = "", string p6 = "", string p7 = "",
                               string p8 = "", string errMsg = "")
        => $"{(ok ? "OK" : "ERR")}|{p1}|{p2}|{p3}|{p4}|{p5}|{p6}|{p7}|{p8}|{errMsg}";

    public void Dispose()
    {
        _cts?.Cancel();
        try { _listener?.Stop(); } catch { }
        IsListening = false;
    }
}
