using System;
using System.Collections.Generic;
using System.IO;
using System.IO.Compression;
using System.Linq;
using System.Security.Cryptography;
using System.Text.Json;
using System.Text.Json.Nodes;
using System.Threading;
using System.Threading.Tasks;
using CfAoiControl.Controllers;
using CfAoiControl.Models;

namespace CfAoiControl.Services;

/// <summary>
/// 備份還原 / 換版（2026-12-09 Addis：全部集中在 Control、一律手動、可指定存放位置）。
/// 經各節點代理的 MAINT 命令（tools/node_agent/cfaoi_maint.py）：備份在節點打包 → 分段抓回存到指定資料夾；
/// 還原 / 換版：分段上傳 → 節點比對 / 編譯 → 確認後才寫回 / 換上。
/// </summary>
public sealed class MaintService
{
    private readonly AppServices _svc;
    public const int Chunk = 4 * 1024 * 1024;
    public MaintService(AppServices svc) { _svc = svc; }

    public static AgentClient Client(AgentConfig a) => new(a.Host, a.Port);
    public static string LabelOf(AgentConfig a) => string.IsNullOrWhiteSpace(a.Label) ? a.Name : a.Label;
    public static string SafeName(string s) => string.Concat(s.Select(c => Path.GetInvalidFileNameChars().Contains(c) ? '_' : c));

    /// <summary>這台代理對應的 Grab / IP 連線名（Nodes 鍵）：換版重啟時先暫停 Control 的連線。</summary>
    public IEnumerable<string> NodeKeysOf(AgentConfig a)
    {
        foreach (var (k, n) in _svc.Config.Nodes)
            if ((_svc.NodeAgents.TryGetValue(k, out var an) && an == a.Name) ||
                string.Equals(n.Host, a.Host, StringComparison.OrdinalIgnoreCase))
                yield return k;
    }

    // ── 備份 ────────────────────────────────────────────────────────────
    public sealed record BackupFile(string Node, string Id, string Path, DateTime Time, long Size, string Host,
                                    string Note, string Versions, bool IsControl);

    /// <summary>節點備份 → 抓回 &lt;root&gt;\&lt;機台&gt;\&lt;id&gt;.tgz（+ .json 清單）。回傳存檔路徑。</summary>
    public async Task<string> BackupNodeAsync(AgentConfig a, string root, string note, Action<string> progress, CancellationToken ct = default)
    {
        var c = Client(a);
        progress($"{LabelOf(a)}：在機台上打包設定…");
        var d = await c.MaintAsync("backup", new JsonObject { ["note"] = note, ["include_binaries"] = true },
                                   TimeSpan.FromMinutes(10), ct) as JsonObject ?? throw new InvalidOperationException("代理沒回資料");
        var id = (string?)d["id"] ?? "";
        long size = d["size"]?.GetValue<long>() ?? 0;
        var sha = (string?)d["sha256"] ?? "";
        var dir = Path.Combine(root, SafeName(LabelOf(a)));
        Directory.CreateDirectory(dir);
        var path = Path.Combine(dir, id + ".tgz");
        var tmp = path + ".part";
        try
        {
            using var fs = new FileStream(tmp, FileMode.Create, FileAccess.Write);
            long off = 0;
            while (off < size)
            {
                var r = await c.MaintAsync("fetch", new JsonObject { ["id"] = id, ["offset"] = off, ["length"] = Chunk },
                                           TimeSpan.FromSeconds(90), ct);
                if ((long?)r?["offset"] is { } ro && ro != off) throw new IOException($"抓回位置不對（要 {off}，回 {ro}）");
                var bytes = Convert.FromBase64String((string?)r?["base64"] ?? "");
                if (bytes.Length == 0) throw new IOException("抓回中斷（0 bytes）");
                await fs.WriteAsync(bytes, ct);
                off += bytes.Length;
                progress($"{LabelOf(a)}：抓回 {off * 100 / Math.Max(1, size)}%（{off / 1048576.0:0.0} / {size / 1048576.0:0.0} MB）");
            }
        }
        catch
        {
            try { File.Delete(tmp); } catch { }              // 斷線 / 逾時：不留半個 .part（以前留著，下次列表看不到但佔空間）
            throw;
        }
        if (!string.Equals(Sha256(tmp), sha, StringComparison.OrdinalIgnoreCase))
        {
            File.Delete(tmp);
            throw new IOException("抓回的檔案 sha256 不符，已刪除，請重新備份");
        }
        File.Move(tmp, path, true);
        var man = d["manifest"]?.DeepClone() as JsonObject ?? new JsonObject();
        man["sha256"] = sha; man["size"] = size; man["agent"] = a.Name; man["label"] = LabelOf(a);
        File.WriteAllText(Path.ChangeExtension(path, ".json"), man.ToJsonString(new JsonSerializerOptions { WriteIndented = true }));
        try { await c.MaintAsync("delete_out", new JsonObject { ["id"] = id }, null, ct); } catch { /* 留在節點也沒關係 */ }
        return path;
    }

    public static IReadOnlyList<BackupFile> ListBackups(string root)
    {
        var list = new List<BackupFile>();
        if (!Directory.Exists(root)) return list;
        foreach (var f in Directory.EnumerateFiles(root, "*.tgz", SearchOption.AllDirectories))
        {
            var j = TryJson(Path.ChangeExtension(f, ".json"));
            var dep = j?["deployed"] as JsonObject;
            var vers = dep is null ? "" : string.Join("、", dep.Select(kv => (string?)kv.Value?["version"] ?? "").Where(v => v != ""));
            list.Add(new BackupFile((string?)j?["label"] ?? Path.GetFileName(Path.GetDirectoryName(f)) ?? "",
                Path.GetFileNameWithoutExtension(f), f, File.GetLastWriteTime(f), new FileInfo(f).Length,
                (string?)j?["host"] ?? "", (string?)j?["note"] ?? "", vers, false));
        }
        foreach (var f in Directory.EnumerateFiles(root, "ControlBackup_*.zip", SearchOption.AllDirectories))
            list.Add(new BackupFile("Control", Path.GetFileNameWithoutExtension(f), f, File.GetLastWriteTime(f),
                new FileInfo(f).Length, Environment.MachineName, "", AppVersion.Release, true));
        return list.OrderByDescending(b => b.Time).ToList();
    }

    private static JsonNode? TryJson(string p) { try { return File.Exists(p) ? JsonNode.Parse(File.ReadAllText(p)) : null; } catch { return null; } }

    public static string Sha256(string path)
    {
        using var fs = File.OpenRead(path);
        return Convert.ToHexString(SHA256.HashData(fs)).ToLowerInvariant();
    }

    // ── 上傳 ────────────────────────────────────────────────────────────
    public static async Task<string> UploadAsync(AgentClient c, string path, string kind, Action<string> progress, CancellationToken ct = default)
    {
        var size = new FileInfo(path).Length;
        var r = await c.MaintAsync("put_begin", new JsonObject
        {
            ["size"] = size, ["sha256"] = Sha256(path), ["kind"] = kind, ["name"] = Path.GetFileName(path),
        }, null, ct);
        var uid = (string?)r?["upload_id"] ?? throw new InvalidOperationException("代理沒回 upload_id");
        var buf = new byte[Chunk];
        using (var fs = File.OpenRead(path))
        {
            long off = 0;
            int n;
            while ((n = await fs.ReadAsync(buf, ct)) > 0)
            {
                await c.MaintAsync("put_chunk", new JsonObject
                {
                    ["upload_id"] = uid, ["offset"] = off, ["base64"] = Convert.ToBase64String(buf, 0, n),
                }, TimeSpan.FromSeconds(120), ct);
                off += n;
                progress($"上傳 {off * 100 / Math.Max(1, size)}%（{off / 1048576.0:0.0} / {size / 1048576.0:0.0} MB）");
            }
        }
        await c.MaintAsync("put_end", new JsonObject { ["upload_id"] = uid }, TimeSpan.FromMinutes(3), ct);
        return uid;
    }

    // ── 維護中：暫停 Control 對這台的 Grab / IP 連線（舊版有連線時 stop 卡 90 秒）────────────
    public IDisposable Hold(AgentConfig a, string why)
    {
        var keys = NodeKeysOf(a).ToList();
        foreach (var k in keys) _svc.Connection.Maintenance[k] = why;
        return new Release(() => { foreach (var k in keys) _svc.Connection.Maintenance.TryRemove(k, out _); });
    }
    private sealed class Release(Action a) : IDisposable { public void Dispose() => a(); }

    /// <summary>等 Control 重新連上這台的 Grab / IP（換版、還原後驗證）。</summary>
    public async Task<bool> WaitReconnectAsync(AgentConfig a, TimeSpan timeout, CancellationToken ct = default)
    {
        var keys = NodeKeysOf(a).Where(k => _svc.Config.ActiveIpNode == k || k == "GrabA" ||
                                            _svc.Config.ExtraGrabNodes.Contains(k) || _svc.Config.ExtraIpNodes.Contains(k)).ToList();
        if (keys.Count == 0) return true;
        var until = DateTime.Now + timeout;
        while (DateTime.Now < until)
        {
            if (keys.All(_svc.Connection.IsNodeConnected)) return true;
            await Task.Delay(1000, ct);
        }
        return false;
    }

    /// <summary>等代理回來（代理自己重啟後）。</summary>
    public static async Task<bool> WaitAgentAsync(AgentConfig a, TimeSpan timeout, CancellationToken ct = default)
    {
        var until = DateTime.Now + timeout;
        while (DateTime.Now < until)
        {
            try { await Client(a).StatusAsync(ct); return true; } catch { }
            await Task.Delay(1500, ct);
        }
        return false;
    }

    // ── Control 本身 ────────────────────────────────────────────────────
    public string ControlConfigDir => Path.GetDirectoryName(ConfigLoader.ResolvePath()) ?? AppContext.BaseDirectory;
    public string RecipeDir => RecipeService.ExpandPath(_svc.Config.Paths.RecipeDir);

    /// <summary>Control 自己的設定（appsettings.json、config\）＋ Recipe 資料夾 → ControlBackup_&lt;電腦&gt;_&lt;時間&gt;.zip。</summary>
    public string BackupControl(string folder, Action<string> progress)
    {
        Directory.CreateDirectory(folder);
        var path = Path.Combine(folder, $"ControlBackup_{SafeName(Environment.MachineName)}_{DateTime.Now:yyyyMMdd_HHmmss}.zip");
        using var zip = ZipFile.Open(path + ".part", ZipArchiveMode.Create);
        int n = 0;
        void Add(string file, string entry) { zip.CreateEntryFromFile(file, entry.Replace('\\', '/')); n++; }
        var cfg = ConfigLoader.ResolvePath();
        if (File.Exists(cfg)) Add(cfg, "control/appsettings.json");
        var cdir = Path.Combine(ControlConfigDir, "config");
        if (Directory.Exists(cdir))
            foreach (var f in Directory.EnumerateFiles(cdir, "*", SearchOption.AllDirectories))
                Add(f, "control/config/" + Path.GetRelativePath(cdir, f));
        progress($"Control 設定 {n} 個檔，打包 Recipe…");
        if (Directory.Exists(RecipeDir))
            foreach (var f in Directory.EnumerateFiles(RecipeDir, "*", SearchOption.AllDirectories))
                Add(f, "recipes/" + Path.GetRelativePath(RecipeDir, f));
        var info = new JsonObject
        {
            ["machine"] = Environment.MachineName, ["time"] = DateTime.Now.ToString("s"), ["release"] = AppVersion.Release,
            ["config_dir"] = ControlConfigDir, ["recipe_dir"] = RecipeDir, ["files"] = n,
        };
        using (var w = new StreamWriter(zip.CreateEntry("MANIFEST.json").Open())) w.Write(info.ToJsonString());
        zip.Dispose();
        File.Move(path + ".part", path, true);
        return path;
    }

    /// <summary>還原 Control 備份：先自動備份目前的（同一個資料夾），再寫回。設定要重開 Control 才生效。</summary>
    public (string PreBackup, int Files) RestoreControl(string zipPath, bool config, bool recipes, Action<string> progress)
    {
        var pre = BackupControl(Path.GetDirectoryName(zipPath) ?? ".", progress);
        int n = 0;
        using var zip = ZipFile.OpenRead(zipPath);
        foreach (var e in zip.Entries)
        {
            if (e.FullName.EndsWith("/")) continue;
            string? dst = null;
            if (config && e.FullName == "control/appsettings.json") dst = ConfigLoader.ResolvePath();
            else if (config && e.FullName.StartsWith("control/config/")) dst = Path.Combine(ControlConfigDir, "config", e.FullName["control/config/".Length..]);
            else if (recipes && e.FullName.StartsWith("recipes/")) dst = Path.Combine(RecipeDir, e.FullName["recipes/".Length..]);
            if (dst is null) continue;
            var full = Path.GetFullPath(dst);
            var baseDir = Path.GetFullPath(e.FullName.StartsWith("recipes/") ? RecipeDir : ControlConfigDir);
            if (!full.StartsWith(baseDir, StringComparison.OrdinalIgnoreCase)) continue;      // zip slip
            Directory.CreateDirectory(Path.GetDirectoryName(full)!);
            e.ExtractToFile(full, true);
            n++;
        }
        return (pre, n);
    }

    // ── 映像檔（Clonezilla）─────────────────────────────────────────────
    public sealed record DiskImage(string Name, string Path, DateTime Time, long Size, string Node);

    /// <summary>資料夾裡的 Clonezilla 映像（子資料夾內有 clonezilla-img 或 disk + parts 檔）。對應的機台記在 cfaoi-images.json。</summary>
    public static IReadOnlyList<DiskImage> ListImages(string folder)
    {
        var list = new List<DiskImage>();
        if (!Directory.Exists(folder)) return list;
        var map = TryJson(Path.Combine(folder, "cfaoi-images.json")) as JsonObject;
        foreach (var d in Directory.EnumerateDirectories(folder))
        {
            if (!File.Exists(Path.Combine(d, "clonezilla-img")) && !(File.Exists(Path.Combine(d, "disk")) && File.Exists(Path.Combine(d, "parts"))))
                continue;
            long size = 0;
            try { size = Directory.EnumerateFiles(d, "*", SearchOption.AllDirectories).Sum(f => new FileInfo(f).Length); } catch { }
            var name = Path.GetFileName(d);
            list.Add(new DiskImage(name, d, Directory.GetLastWriteTime(d), size, (string?)map?[name] ?? ""));
        }
        return list.OrderByDescending(i => i.Time).ToList();
    }

    public static void TagImage(string folder, string imageName, string node)
    {
        var p = Path.Combine(folder, "cfaoi-images.json");
        var map = TryJson(p) as JsonObject ?? new JsonObject();
        map[imageName] = node;
        File.WriteAllText(p, map.ToJsonString(new JsonSerializerOptions { WriteIndented = true }));
    }
}
