using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.Globalization;
using System.Runtime.InteropServices;
using System.Threading.Tasks;

namespace CfAoiControl.Services;

// ============================================================================
// Control 本機（Windows）硬體健康：CPU 使用率、可用記憶體、GPU（nvidia-smi）、實體硬碟健康（Get-PhysicalDisk）。
// 2026-12-08 新增：原本 Control 燈只看連線 / 磁碟用量 / 異常卡，沒有任何硬體資料。
//   - 一般權限（Control 不以管理員執行）讀不到 CPU 溫度（MSAcpi_ThermalZone 拒絕存取）與硬碟溫度 / 磨耗
//     （Get-StorageReliabilityCounter 拒絕存取）→ 明列為 na，不假裝有。
//   - 慢的來源（nvidia-smi、powershell）在背景 Task 讀，Items() 只回快取，不卡 HealthService 輪詢。
// ============================================================================
public sealed class WindowsHostProbe
{
    private readonly object _lock = new();
    private List<HealthItem> _gpu = new(), _disks = new();
    private DateTime _gpuAt = DateTime.MinValue, _diskAt = DateTime.MinValue;
    private bool _gpuBusy, _diskBusy;
    private ulong _lastIdle, _lastTotal;

    public List<HealthItem> Items(DateTime now)
    {
        var items = new List<HealthItem>();
        if (!OperatingSystem.IsWindows()) return items;
        items.Add(Cpu());
        items.Add(Mem());
        Refresh(now);
        lock (_lock) { items.AddRange(_gpu); items.AddRange(_disks); }
        items.Add(new("ctl_temp", "主機", "CPU / 硬碟溫度", "—", HealthLevel.Unknown, true,
            "Windows 一般權限讀不到主機板 / 硬碟溫度感測器（需管理員權限的感測服務）；GPU 溫度有讀", ""));
        return items;
    }

    // ── CPU：GetSystemTimes 兩次取樣的差 ─────────────────────────────────
    [StructLayout(LayoutKind.Sequential)] private struct FILETIME { public uint Lo, Hi; }
    [DllImport("kernel32.dll")] private static extern bool GetSystemTimes(out FILETIME idle, out FILETIME kernel, out FILETIME user);
    private static ulong U(FILETIME f) => ((ulong)f.Hi << 32) | f.Lo;

    private HealthItem Cpu()
    {
        if (!GetSystemTimes(out var i, out var k, out var u))
            return new("ctl_cpu", "主機", "CPU 使用率", "—", HealthLevel.Unknown, true, "讀不到", "");
        ulong idle = U(i), total = U(k) + U(u);         // kernel 含 idle
        ulong di = idle - _lastIdle, dt = total - _lastTotal;
        bool first = _lastTotal == 0;
        _lastIdle = idle; _lastTotal = total;
        if (first || dt == 0)
            return new("ctl_cpu", "主機", "CPU 使用率", "取樣中", HealthLevel.Ok, false, "", "95%");
        var pct = Math.Round(100.0 * (dt - di) / dt, 0);
        var lv = pct >= 95 ? HealthLevel.Warn : HealthLevel.Ok;
        return new("ctl_cpu", "主機", "CPU 使用率", $"{pct}%", lv, false,
            lv == HealthLevel.Ok ? "" : "CPU 長時間滿載 → 畫面 / 通訊可能變慢", "95%");
    }

    // ── 記憶體：GlobalMemoryStatusEx ─────────────────────────────────────
    [StructLayout(LayoutKind.Sequential)]
    private struct MEMSTAT { public uint Len, Load; public ulong TotalPhys, AvailPhys, TotalPage, AvailPage, TotalVirt, AvailVirt, AvailExt; }
    [DllImport("kernel32.dll")] private static extern bool GlobalMemoryStatusEx(ref MEMSTAT m);

    private static HealthItem Mem()
    {
        var m = new MEMSTAT { Len = (uint)Marshal.SizeOf<MEMSTAT>() };
        if (!GlobalMemoryStatusEx(ref m) || m.TotalPhys == 0)
            return new("ctl_mem", "主機", "可用記憶體", "—", HealthLevel.Unknown, true, "讀不到", "");
        var pct = Math.Round(m.AvailPhys * 100.0 / m.TotalPhys, 1);
        var lv = pct < 5 ? HealthLevel.Bad : pct < 15 ? HealthLevel.Warn : HealthLevel.Ok;
        return new("ctl_mem", "主機", $"可用記憶體（共 {m.TotalPhys / (1024.0 * 1024 * 1024):0} GB）", $"{pct}%", lv, false,
            lv == HealthLevel.Ok ? "" : "記憶體快用完 → Control 可能卡頓 / 被系統關掉", "15 / 5%");
    }

    // ── 背景刷新：GPU 每 30 秒、硬碟每 5 分鐘 ────────────────────────────
    private void Refresh(DateTime now)
    {
        lock (_lock)
        {
            if (!_gpuBusy && now - _gpuAt >= TimeSpan.FromSeconds(30)) { _gpuBusy = true; _gpuAt = now; Task.Run(ReadGpu); }
            if (!_diskBusy && now - _diskAt >= TimeSpan.FromMinutes(5)) { _diskBusy = true; _diskAt = now; Task.Run(ReadDisks); }
        }
    }

    private void ReadGpu()
    {
        var items = new List<HealthItem>();
        try
        {
            var o = Run("nvidia-smi", "--query-gpu=name,temperature.gpu,power.draw,utilization.gpu --format=csv,noheader,nounits", 8000);
            int n = 0;
            foreach (var line in o.Split('\n', StringSplitOptions.RemoveEmptyEntries | StringSplitOptions.TrimEntries))
            {
                var f = line.Split(',', StringSplitOptions.TrimEntries);
                if (f.Length < 4) continue;
                var ok = double.TryParse(f[1], NumberStyles.Float, CultureInfo.InvariantCulture, out var t);
                var lv = !ok ? HealthLevel.Unknown : t >= 90 ? HealthLevel.Bad : t >= 83 ? HealthLevel.Warn : HealthLevel.Ok;
                items.Add(new($"ctl_gpu:{n}", "GPU", $"GPU 溫度（{f[0]}）", ok ? $"{t:0}°C" : "—", lv, !ok,
                    lv is HealthLevel.Warn or HealthLevel.Bad ? "GPU 過熱 → 檢查機箱風扇 / 進風口灰塵" : "", "83 / 90°C"));
                items.Add(new($"ctl_gpu_use:{n}", "GPU", "GPU 使用率 / 功耗", $"{f[3]}% / {f[2]} W", HealthLevel.Ok, false, "", ""));
                n++;
            }
        }
        catch (Exception ex)
        {
            items.Add(new("ctl_gpu", "GPU", "GPU", "—", HealthLevel.Unknown, true, $"nvidia-smi 讀不到：{ex.Message}", ""));
        }
        lock (_lock) { _gpu = items; _gpuBusy = false; }
    }

    private void ReadDisks()
    {
        var items = new List<HealthItem>();
        try
        {
            var o = Run("powershell.exe",
                "-NoProfile -NonInteractive -Command \"Get-PhysicalDisk | ForEach-Object { $_.FriendlyName + '|' + $_.MediaType + '|' + $_.HealthStatus + '|' + $_.OperationalStatus + '|' + [math]::Round($_.Size/1GB) }\"",
                20000);
            int n = 0;
            foreach (var line in o.Split('\n', StringSplitOptions.RemoveEmptyEntries | StringSplitOptions.TrimEntries))
            {
                var f = line.Split('|');
                if (f.Length < 5) continue;
                var lv = f[2] switch { "Healthy" => HealthLevel.Ok, "Warning" => HealthLevel.Warn, "Unhealthy" => HealthLevel.Bad, _ => HealthLevel.Unknown };
                if (lv == HealthLevel.Ok && f[3] != "OK") lv = HealthLevel.Warn;
                items.Add(new($"ctl_pdisk:{n++}", "儲存", $"硬碟健康 {f[0]}（{f[1]}，{f[4]} GB）", $"{f[2]} / {f[3]}", lv, lv == HealthLevel.Unknown,
                    lv switch
                    {
                        HealthLevel.Bad => "Windows 判定硬碟故障 → 立刻備份配方 / log，排程換碟",
                        HealthLevel.Warn => "Windows 回報硬碟有警告（SMART 預測故障 / 狀態不正常）→ 排程換碟",
                        _ => ""
                    }, ""));
            }
            if (n == 0) items.Add(new("ctl_pdisk", "儲存", "硬碟健康", "—", HealthLevel.Unknown, true, "Get-PhysicalDisk 沒有回資料", ""));
        }
        catch (Exception ex)
        {
            items.Add(new("ctl_pdisk", "儲存", "硬碟健康", "—", HealthLevel.Unknown, true, $"讀不到：{ex.Message}", ""));
        }
        lock (_lock) { _disks = items; _diskBusy = false; }
    }

    private static string Run(string exe, string args, int timeoutMs)
    {
        var psi = new ProcessStartInfo(exe, args)
        {
            RedirectStandardOutput = true, RedirectStandardError = true, UseShellExecute = false, CreateNoWindow = true,
            StandardOutputEncoding = System.Text.Encoding.UTF8,
        };
        using var p = Process.Start(psi) ?? throw new InvalidOperationException("無法啟動 " + exe);
        var outTask = p.StandardOutput.ReadToEndAsync();
        if (!p.WaitForExit(timeoutMs)) { try { p.Kill(true); } catch { } throw new TimeoutException($"{exe} 逾時"); }
        return outTask.Result;
    }
}
