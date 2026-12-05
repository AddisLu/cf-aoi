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

    public static SystemConfigModel Load(string? basePath = null)
    {
        var cfg = new ConfigurationBuilder()
            .AddJsonFile(ResolvePath(basePath), optional: true)
            .Build();

        var model = new SystemConfigModel();
        cfg.Bind(model);
        return model;
    }

    /// <summary>略過的 CCD 寫回 appsettings.json 的 Grab.BypassCcds（只改這個鍵；自動調整「套用」用）。</summary>
    public static void SaveBypassCcds(IEnumerable<int> cams, string? basePath = null)
    {
        var path = ResolvePath(basePath);
        var root = ReadRoot(path);
        var grab = root["Grab"] as JsonObject ?? new JsonObject();
        var arr = new JsonArray();
        foreach (var c in cams.Distinct().OrderBy(n => n)) arr.Add(c);
        grab["BypassCcds"] = arr;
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
    private static void WriteRoot(string path, JsonObject root)
    {
        using var ms = new MemoryStream();
        using (var w = new Utf8JsonWriter(ms, new JsonWriterOptions { Indented = true })) root.WriteTo(w);
        File.WriteAllBytes(path, ms.ToArray());
    }

    private static JsonObject ReadRoot(string path)
    {
        try { return (File.Exists(path) ? JsonNode.Parse(File.ReadAllText(path)) as JsonObject : null) ?? new JsonObject(); }
        catch { return new JsonObject(); }
    }

    /// <summary>把 ShareSetting 區塊寫回 appsettings.json（只改該節點，保留其餘設定）。</summary>
    public static void SaveShareSetting(ShareSettingModel share, string? basePath = null)
    {
        var path = ResolvePath(basePath);
        JsonObject root;
        try
        {
            root = (File.Exists(path) ? JsonNode.Parse(File.ReadAllText(path)) as JsonObject : null)
                   ?? new JsonObject();
        }
        catch { root = new JsonObject(); }

        // 以 ShareSettingModel 序列化結果覆寫 "ShareSetting" 節點（屬性名 = 鍵）
        var json = JsonSerializer.Serialize(share);
        root["ShareSetting"] = JsonNode.Parse(json);

        WriteRoot(path, root);
    }
}
