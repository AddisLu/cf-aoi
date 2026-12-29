using System;
using System.Collections.Generic;
using System.IO;
using System.Linq;
using System.Text.Json;
using System.Text.Json.Nodes;
using CfAoiControl.Models;
using Microsoft.Extensions.Configuration;

namespace CfAoiControl.Services;

/// <summary>讀/寫 appsettings.json ↔ SystemConfigModel（不變式 5：無 hardcode 位址）。</summary>
public static class ConfigLoader
{
    /// <summary>解析 appsettings.json 路徑：優先 BaseDirectory，退回 CWD（dotnet run）。</summary>
    public static string ResolvePath(string? basePath = null)
    {
        basePath ??= AppContext.BaseDirectory;
        var path = Path.Combine(basePath, "appsettings.json");
        if (!File.Exists(path))
        {
            var alt = Path.Combine(Directory.GetCurrentDirectory(), "appsettings.json");
            if (File.Exists(alt)) path = alt;
        }
        return path;
    }

    /// <summary>上次 Load 的狀況（null = 正常）：用了備份 / 檔案損毀用預設。AppServices 啟動時寫 log + 開異常卡。</summary>
    public static string? LastLoadWarning { get; private set; }
    public static bool LastLoadFailed { get; private set; }

    public static SystemConfigModel Load(string? basePath = null)
    {
        LastLoadWarning = null; LastLoadFailed = false;
        var path = ResolvePath(basePath);
        // 先驗證（壞了 → 用 .bak 並還原，盤點 F5）；原本壞檔會讓 ConfigurationBuilder 丟例外 → Control 開不起來
        if (AtomicFile.ExistsOrBackup(path))
        {
            try { AtomicFile.ReadWithFallback(path, ParseRoot, w => LastLoadWarning = w); }
            catch (Exception ex)
            {
                LastLoadFailed = true;
                LastLoadWarning = $"appsettings.json 損毀且沒有可用備份（{ex.Message}）→ 以預設設定啟動，所有位址未設定";
                return new SystemConfigModel();
            }
        }
        var cfg = new ConfigurationBuilder()
            .AddJsonFile(path, optional: true)
            .Build();

        var model = new SystemConfigModel();
        cfg.Bind(model);
        return model;
    }

    private static JsonObject ParseRoot(byte[] b)
    {
        using var sr = new StreamReader(new MemoryStream(b), System.Text.Encoding.UTF8, detectEncodingFromByteOrderMarks: true);
        return JsonNode.Parse(sr.ReadToEnd(), documentOptions: new JsonDocumentOptions { CommentHandling = JsonCommentHandling.Skip, AllowTrailingCommas = true }) as JsonObject
               ?? throw new InvalidDataException("最外層不是 JSON 物件");
    }

    private static bool IsValidRoot(byte[] b) { try { ParseRoot(b); return true; } catch { return false; } }

    /// <summary>略過的 CCD 寫回 appsettings.json 的 Grab.BypassCcds（只改這個鍵；自動調整「套用」用）。</summary>
    public static void SaveBypassCcds(IEnumerable<int> cams, string? basePath = null) => SaveGrab(cams, null, basePath);

    /// <summary>停用清單 + 每片張數一起寫回 Grab 區段（framesPerPanel null = 不改）。</summary>
    public static void SaveGrab(IEnumerable<int> cams, int? framesPerPanel, string? basePath = null)
    {
        var path = ResolvePath(basePath);
        var root = ReadRoot(path);
        var grab = root["Grab"] as JsonObject ?? new JsonObject();
        var arr = new JsonArray();
        foreach (var c in cams.Distinct().OrderBy(n => n)) arr.Add(c);
        grab["BypassCcds"] = arr;
        if (framesPerPanel is { } f) grab["FramesPerPanel"] = f;
        root["Grab"] = grab;
        WriteRoot(path, root);
    }

    /// <summary>這台 Control 用哪一組（"" / up / down）＋另一組的相機。</summary>
    public static void SaveSide(string side, IEnumerable<int> otherCams, string? basePath = null)
    {
        var path = ResolvePath(basePath);
        var root = ReadRoot(path);
        var grab = root["Grab"] as JsonObject ?? new JsonObject();
        var arr = new JsonArray();
        foreach (var c in otherCams.Distinct().OrderBy(n => n)) arr.Add(c);
        grab["Side"] = side; grab["OtherCcds"] = arr;
        root["Grab"] = grab;
        WriteRoot(path, root);
    }

    /// <summary>裝機設定 ② 套用：寫回 ExtraIpNodes（只改這個鍵）。</summary>
    public static void SaveExtraIpNodes(IEnumerable<string> nodes, string? basePath = null)
    {
        var path = ResolvePath(basePath);
        var root = ReadRoot(path);
        var arr = new JsonArray();
        foreach (var n in nodes.Distinct()) arr.Add(n);
        root["ExtraIpNodes"] = arr;
        WriteRoot(path, root);
    }

    // 縮排寫回（不經 JsonSerializerOptions：.NET 8 若此 process 還沒用過反射序列化，
    // ToJsonString(new JsonSerializerOptions{...}) 會丟「must specify a TypeInfoResolver」——上位PC selftest 實測）
    // 安全寫入（盤點 F5）：tmp → 落盤 → rename，舊的好檔留 appsettings.json.bak
    private static void WriteRoot(string path, JsonObject root)
    {
        using var ms = new MemoryStream();
        using (var w = new Utf8JsonWriter(ms, new JsonWriterOptions { Indented = true })) root.WriteTo(w);
        AtomicFile.WriteAllBytes(path, ms.ToArray(), IsValidRoot);
    }

    /// <summary>讀現有設定（只改一個鍵用）。檔案不存在 → 空物件；損毀 → .bak；都壞 → 丟例外。
    /// 原本損毀時回空物件再整份寫回 = 只剩一個鍵、其他設定全部洗掉。</summary>
    private static JsonObject ReadRoot(string path)
    {
        if (!AtomicFile.ExistsOrBackup(path)) return new JsonObject();
        try { return AtomicFile.ReadWithFallback(path, ParseRoot).Value; }
        catch (Exception ex)
        {
            throw new InvalidDataException($"appsettings.json 損毀且沒有可用備份，不寫回以免洗掉其他設定（{ex.Message}）", ex);
        }
    }

    /// <summary>把 ShareSetting 區塊寫回 appsettings.json（只改該節點，保留其餘設定）。</summary>
    public static void SaveShareSetting(ShareSettingModel share, string? basePath = null)
    {
        var path = ResolvePath(basePath);
        var root = ReadRoot(path);

        // 以 ShareSettingModel 序列化結果覆寫 "ShareSetting" 節點（屬性名 = 鍵）
        var json = JsonSerializer.Serialize(share);
        root["ShareSetting"] = JsonNode.Parse(json);

        WriteRoot(path, root);
    }
}
