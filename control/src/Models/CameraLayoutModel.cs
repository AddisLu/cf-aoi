using System;
using System.Collections.Generic;
using System.IO;
using System.Text.Json.Nodes;

namespace CfAoiControl.Models;

/// <summary>
/// 上排 37 台相機的「安裝對照」：一鍵取像名稱（DeviceUserID，例 M4_6）↔ 全線位置 #1–37 ↔ CCDnn。（2026-12-08）
/// 資料 = shared/camera_layout.json（tools/cam_names/gen_layout.py 產生），建置時嵌進 exe（EmbeddedResource camera_layout.json），
/// 所以 FAB 內離線的 Windows 11 不用另外帶檔。程式目錄 config/camera_layout.json 存在時優先用它（現場改表不用重編）。
/// </summary>
public sealed record CameraLayoutEntry(string Name, string Module, int Pos, string CcdId, long SerialXlsx,
                                       long? SiteSerial, string SiteHost, string SiteIp)
{
    /// <summary>模組內序號標籤：「_6」；中心相機「C1」。</summary>
    public string Short => Module == "C1" ? "C1" : "_" + (Name.Split('_') is { Length: 2 } p ? p[1] : Name);
    public long Serial => SiteSerial ?? SerialXlsx;
    public bool SerialMismatch => SiteSerial is long s && s != SerialXlsx;
}

public static class CameraLayoutModel
{
    public const string ResourceName = "camera_layout.json";

    /// <summary>讀對照表。來源優先序：config/camera_layout.json → 內嵌資源。都沒有 → 空清單（畫面顯示原因，不拋例外）。</summary>
    public static (List<CameraLayoutEntry> Cams, string Source) Load(string? overridePath = null)
    {
        var path = overridePath ?? Path.Combine(AppContext.BaseDirectory, "config", ResourceName);
        try
        {
            if (File.Exists(path)) return (Parse(File.ReadAllText(path)), path);
            using var s = typeof(CameraLayoutModel).Assembly.GetManifestResourceStream(ResourceName);
            if (s is null) return (new(), "（程式沒有內嵌對照表）");
            using var r = new StreamReader(s);
            return (Parse(r.ReadToEnd()), "內建對照表");
        }
        catch (Exception ex) { return (new(), "對照表讀取失敗：" + ex.Message); }
    }

    public static List<CameraLayoutEntry> Parse(string json)
    {
        var list = new List<CameraLayoutEntry>();
        if (JsonNode.Parse(json)?["cameras"] is not JsonArray arr) return list;
        foreach (var n in arr)
        {
            if (n is null) continue;
            var site = n["site"];
            list.Add(new CameraLayoutEntry(
                n["name"]?.GetValue<string>() ?? "",
                n["module"]?.GetValue<string>() ?? "",
                n["pos"]?.GetValue<int>() ?? 0,
                n["ccd_id"]?.GetValue<string>() ?? "",
                n["serial_xlsx"]?.GetValue<long>() ?? 0,
                site?["serial"]?.GetValue<long>(),
                site?["host"]?.GetValue<string>() ?? "",
                site?["ip"]?.GetValue<string>() ?? ""));
        }
        list.Sort((a, b) => a.Pos.CompareTo(b.Pos));
        return list;
    }
}
