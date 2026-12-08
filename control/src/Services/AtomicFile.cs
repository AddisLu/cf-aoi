using System;
using System.IO;
using System.Text;

namespace CfAoiControl.Services;

/// <summary>
/// 設定 / 配方檔的安全寫入與讀取（2026-12-08 盤點 F2/F5：跑貨中配方消失、設定被洗掉）。
///
/// 寫：先寫同資料夾的 .tmp（WriteThrough + Flush(true) 落到磁碟）→ 把目前「讀得懂」的舊檔存成 .bak（上一份好的）
///     → rename 蓋過正式檔。任何一步斷電，正式檔不是舊的就是新的，不會是寫一半的。
/// 讀：正式檔讀不懂（空檔 / 寫一半 / 損毀）→ 改用 .bak，並把 .bak 還原回正式檔（壞檔留成 .corrupt-時間 供查）。
/// </summary>
public static class AtomicFile
{
    public static readonly UTF8Encoding Utf8NoBom = new(false);

    public static void WriteAllText(string path, string text, Func<byte[], bool>? isValid = null)
        => WriteAllBytes(path, Utf8NoBom.GetBytes(text), isValid);

    /// <param name="isValid">判斷舊檔是不是好的（好的才存成 .bak，避免壞檔蓋掉上一份好的備份）；null = 有內容就算好。</param>
    public static void WriteAllBytes(string path, byte[] data, Func<byte[], bool>? isValid = null)
    {
        path = Path.GetFullPath(path);
        Directory.CreateDirectory(Path.GetDirectoryName(path)!);
        var tmp = path + ".tmp";
        WriteDurable(tmp, data);
        if (File.Exists(path))
        {
            try
            {
                var cur = File.ReadAllBytes(path);
                if (cur.Length > 0 && (isValid?.Invoke(cur) ?? true))
                {
                    var bakTmp = path + ".bak.tmp";
                    WriteDurable(bakTmp, cur);
                    File.Move(bakTmp, path + ".bak", overwrite: true);
                }
            }
            catch (IOException) { /* 備份失敗不擋正式寫入 */ }
        }
        File.Move(tmp, path, overwrite: true);
    }

    private static void WriteDurable(string path, byte[] data)
    {
        using var fs = new FileStream(path, FileMode.Create, FileAccess.Write, FileShare.None, 4096, FileOptions.WriteThrough);
        fs.Write(data, 0, data.Length);
        fs.Flush(flushToDisk: true);
    }

    /// <summary>
    /// 讀並解析；正式檔壞了 → 用 .bak（並還原回正式檔）。兩個都壞 / 都沒有 → 丟例外（不可默默回預設值）。
    /// 正式檔不存在而 .bak 在 → 也還原（例：rename 之前被刪）。回傳 (結果, 是否用了備份)。
    /// </summary>
    public static (T Value, bool FromBackup) ReadWithFallback<T>(string path, Func<byte[], T> parse, Action<string>? warn = null)
    {
        path = Path.GetFullPath(path);
        var bak = path + ".bak";
        Exception? mainErr = null;
        if (File.Exists(path))
        {
            try
            {
                var bytes = File.ReadAllBytes(path);
                if (bytes.Length == 0) throw new InvalidDataException("檔案是空的（可能寫到一半斷電）");
                return (parse(bytes), false);
            }
            catch (Exception ex) { mainErr = ex; }
        }
        if (!File.Exists(bak))
        {
            if (mainErr is not null) throw new InvalidDataException($"{Path.GetFileName(path)} 讀不懂（{mainErr.Message}），也沒有備份", mainErr);
            throw new FileNotFoundException($"找不到 {path}", path);
        }
        var bb = File.ReadAllBytes(bak);
        T v;
        try { v = parse(bb); }
        catch (Exception ex)
        {
            throw new InvalidDataException($"{Path.GetFileName(path)} 與備份都讀不懂（{mainErr?.Message ?? "正式檔不存在"}；備份：{ex.Message}）", ex);
        }
        // 還原：壞檔留證據，備份蓋回正式檔
        try
        {
            if (File.Exists(path)) File.Move(path, $"{path}.corrupt-{DateTime.Now:yyyyMMdd-HHmmss}", overwrite: true);
            var tmp = path + ".tmp";
            WriteDurable(tmp, bb);
            File.Move(tmp, path, overwrite: true);
        }
        catch (Exception ex) { warn?.Invoke($"{path} 從備份還原寫回失敗：{ex.Message}（這次先用備份內容）"); }
        warn?.Invoke(mainErr is null
            ? $"{path} 不見了 → 已從備份 .bak 還原"
            : $"{path} 損毀（{mainErr.Message}）→ 已改用上一份好的備份 .bak 並還原");
        return (v, true);
    }

    /// <summary>正式檔或備份其一存在。</summary>
    public static bool ExistsOrBackup(string path) => File.Exists(path) || File.Exists(path + ".bak");
}
