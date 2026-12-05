using System;
using System.Collections.ObjectModel;
using System.Globalization;
using System.IO;
using System.Text;
using System.Text.RegularExpressions;
using System.Threading;

namespace CfAoiControl.Services;

public enum LogLevel { Info, Warning, Error }

public sealed record LogEntry(DateTime Time, LogLevel Level, string Message)
{
    public string Display => $"{Time:HH:mm:ss} {Message}";
}

/// <summary>
/// 系統 log（A5 慣例：紅=錯誤、藍=警告、黃底系統訊息）。UI 綁 Entries。
/// 2026-12-05（問題清單 C1 紀錄落地）：每筆同時 append 到 &lt;程式目錄&gt;/logs/control_&lt;yyyyMMdd&gt;.log
/// （格式見 <see cref="LogFiles.FormatControlLine"/>）；記憶體仍只留最近 1000 筆給畫面。
/// </summary>
public sealed class LogService
{
    public ObservableCollection<LogEntry> Entries { get; } = new();
    public event Action<LogEntry>? Logged;

    public LogService() { LogFiles.CleanupOnce(); }   // 每個行程第一次建 LogService 時清 30 天前的落地檔

    public void Info(string m) => Add(LogLevel.Info, m);
    public void Warn(string m) => Add(LogLevel.Warning, m);
    public void Error(string m) => Add(LogLevel.Error, m);

    private void Add(LogLevel level, string m)
    {
        var e = new LogEntry(DateTime.Now, level, m);
        // 先落地再通知：寫檔失敗只吞掉（LogFiles 內部處理），**不可**再呼叫本服務記錄失敗（會遞迴）
        LogFiles.Append(LogFiles.ControlPrefix, e.Time, LogFiles.FormatControlLine(e));
        // UI thread marshaling 交給呼叫端/Dispatcher；此處僅儲存 + 通知
        Entries.Add(e);
        if (Entries.Count > 1000) Entries.RemoveAt(0);
        Logged?.Invoke(e);
    }
}

/// <summary>
/// 紀錄落地（問題清單 C1，2026-12-05）：Control 三種日檔都在 <see cref="Dir"/>（預設 &lt;程式目錄&gt;/logs）：
///   control_&lt;yyyyMMdd&gt;.log  系統 log，一行一筆：`yyyy-MM-dd HH:mm:ss.fff [INFO|WARN|ERROR] 訊息`
///   issues_&lt;yyyyMMdd&gt;.jsonl 異常卡 Raise/Update/Note/Resolve，一行一個 JSON（IssueService）
///   cf_&lt;yyyyMMdd&gt;.log       上位機 CF 命令進出，一行一則（UpstreamServer）
/// 規則：
///   - 寫檔失敗**不影響程式**（例外全吞），也**不可**經 LogService 記錄失敗（會遞迴）→ 只寫 stderr，且同一原因 60 秒內只印一次。
///   - 保留最近 <see cref="KeepDays"/> 天（以檔名日期判斷，不看修改時間）；行程啟動第一次建 LogService 時清更舊的。
///   - 多執行緒共用一把鎖；每筆開檔 append 後即關（量不大，換日 / 檔案被搬走都不會寫到舊 handle）。
/// </summary>
public static class LogFiles
{
    public const string ControlPrefix = "control_";
    public const string IssuesPrefix  = "issues_";
    public const string CfPrefix      = "cf_";
    /// <summary>每片結果檢查時的 IP GET_STATUS 快照（含 panel_report.cand_max / started_at），每日摘要讀來校準 P11、算 IP 重啟。</summary>
    public const string IpStatusPrefix = "ip_status_";
    public const int KeepDays = 30;

    /// <summary>落地目錄。selftest 可改到暫存目錄；設 null/空 = 回預設。</summary>
    public static string Dir
    {
        get => _dir;
        set => _dir = string.IsNullOrWhiteSpace(value) ? DefaultDir : value;
    }
    public static string DefaultDir => Path.Combine(AppContext.BaseDirectory, "logs");
    private static string _dir = DefaultDir;

    private static readonly object _lock = new();
    private static readonly UTF8Encoding Utf8NoBom = new(false);
    private static int _cleaned;                  // 0 = 本行程還沒清過
    private static DateTime _lastErrPrint = DateTime.MinValue;
    private static string _lastErr = "";

    public static string PathFor(string prefix, DateTime t)
        => Path.Combine(Dir, prefix + t.ToString("yyyyMMdd", CultureInfo.InvariantCulture) + (prefix == IssuesPrefix || prefix == IpStatusPrefix ? ".jsonl" : ".log"));

    /// <summary>`2026-12-05 14:03:22.123`（本機時間，毫秒）。三種檔共用。</summary>
    public static string Stamp(DateTime t) => t.ToString("yyyy-MM-dd HH:mm:ss.fff", CultureInfo.InvariantCulture);

    /// <summary>單行化：換行 → `\n` 字面、tab → 空白（一行一筆，grep / 匯入試算表不會斷）。</summary>
    public static string OneLine(string? s)
        => (s ?? "").Replace("\r\n", "\n").Replace("\r", "\n").Replace("\n", "\\n").Replace('\t', ' ');

    public static string LevelTag(LogLevel l) => l switch
    {
        LogLevel.Warning => "WARN",
        LogLevel.Error   => "ERROR",
        _                => "INFO",
    };

    public static string FormatControlLine(LogEntry e) => $"{Stamp(e.Time)} [{LevelTag(e.Level)}] {OneLine(e.Message)}";

    /// <summary>append 一行到 &lt;prefix&gt;&lt;yyyyMMdd&gt;（日期取 time）。回傳是否寫成功；永不丟例外。</summary>
    public static bool Append(string prefix, DateTime time, string line)
    {
        try
        {
            lock (_lock)
            {
                Directory.CreateDirectory(Dir);
                File.AppendAllText(PathFor(prefix, time), line + "\n", Utf8NoBom);
            }
            return true;
        }
        catch (Exception ex)
        {
            ReportFailure($"寫 {prefix}*.log 失敗：{ex.Message}");
            return false;
        }
    }

    /// <summary>刪掉檔名日期早於「今天 − KeepDays」的落地檔（只認本服務的三種前綴 + 8 碼日期，其他檔不動）。回傳刪除數。</summary>
    public static int Cleanup(DateTime now)
    {
        int n = 0;
        try
        {
            if (!Directory.Exists(Dir)) return 0;
            var cutoff = now.Date.AddDays(-KeepDays);
            var rx = new Regex(@"^(control_|issues_|cf_|ip_status_)(\d{8})\.(log|jsonl)$");
            foreach (var f in Directory.GetFiles(Dir))
            {
                var m = rx.Match(Path.GetFileName(f));
                if (!m.Success) continue;
                if (!DateTime.TryParseExact(m.Groups[2].Value, "yyyyMMdd", CultureInfo.InvariantCulture,
                                            DateTimeStyles.None, out var d)) continue;
                if (d >= cutoff) continue;
                try { File.Delete(f); n++; } catch (Exception ex) { ReportFailure($"刪舊 log {f} 失敗：{ex.Message}"); }
            }
        }
        catch (Exception ex) { ReportFailure($"清舊 log 失敗：{ex.Message}"); }
        return n;
    }

    /// <summary>每個行程只清一次（LogService 建構時呼叫）。</summary>
    public static void CleanupOnce()
    {
        if (Interlocked.Exchange(ref _cleaned, 1) != 0) return;
        Cleanup(DateTime.Now);
    }

    // 只寫 stderr（不經 LogService → 不遞迴）；同一訊息 60 秒內只印一次，避免磁碟滿時洗版
    private static void ReportFailure(string msg)
    {
        try
        {
            lock (_lock)
            {
                var now = DateTime.Now;
                if (msg == _lastErr && (now - _lastErrPrint).TotalSeconds < 60) return;
                _lastErr = msg; _lastErrPrint = now;
            }
            Console.Error.WriteLine($"[LogFiles] {msg}");
        }
        catch { /* stderr 也壞了就算了 */ }
    }
}
