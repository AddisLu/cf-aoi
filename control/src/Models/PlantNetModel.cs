using System;
using System.Collections.Generic;
using System.IO;
using System.Linq;
using System.Text.Json.Nodes;

namespace CfAoiControl.Models;

/// <summary>
/// 每台主機每張網卡「應該」的位址 / MTU / 用途（2026-12-09，Addis：網域與參數由軟體設定完成，使用者只管接線）。
/// 資料 = tools/plant/plant.json 的 hosts[].nics[]（整廠網路宣告檔），建置時嵌進 exe（EmbeddedResource plant.json）；
/// 程式目錄 config/plant.json 存在時優先用它（現場改不用重編）。只讀，不改任何主機。
/// </summary>
public sealed record PlantNic(string Iface, string Use, IReadOnlyList<string> Addrs, int Mtu, string Note)
{
    /// <summary>給操作員看的用途。</summary>
    public string UseText => Use switch
    {
        "control" => "控制網",
        "camera" => "相機網",
        "rdma" => "送圖 100G",
        "p2p" => "ip 互連",
        _ => Use,
    };
    public string AddrText => Addrs.Count == 0 ? "（不設位址）" : string.Join(", ", Addrs);
}

public sealed record PlantHost(string Name, string Role, string Agent, IReadOnlyList<PlantNic> Nics);

public static class PlantNetModel
{
    public const string ResourceName = "plant.json";

    private static (List<PlantHost> Hosts, string Source)? _default;
    public static (List<PlantHost> Hosts, string Source) Default => _default ??= Load();
    /// <summary>selftest 用：換掉共用的一份。</summary>
    public static void UseForTest(List<PlantHost> hosts) => _default = (hosts, "selftest");

    public static (List<PlantHost> Hosts, string Source) Load(string? overridePath = null)
    {
        var path = overridePath ?? Path.Combine(AppContext.BaseDirectory, "config", ResourceName);
        try
        {
            if (File.Exists(path)) return (Parse(File.ReadAllText(path)), path);
            using var s = typeof(PlantNetModel).Assembly.GetManifestResourceStream(ResourceName);
            if (s is null) return (new(), "程式沒有內建網路設定檔");
            using var r = new StreamReader(s);
            return (Parse(r.ReadToEnd()), "內建網路設定檔");
        }
        catch (Exception ex) { return (new(), "網路設定檔讀取失敗：" + ex.Message); }
    }

    public static List<PlantHost> Parse(string json)
    {
        var list = new List<PlantHost>();
        if (JsonNode.Parse(json)?["hosts"] is not JsonArray arr) return list;
        foreach (var h in arr.OfType<JsonObject>())
        {
            var nics = new List<PlantNic>();
            foreach (var n in (h["nics"] as JsonArray ?? new JsonArray()).OfType<JsonObject>())
            {
                var addrs = (n["addrs"] as JsonArray ?? new JsonArray()).Select(a => (string?)a ?? "").Where(a => a.Length > 0).ToList();
                nics.Add(new PlantNic(S(n["iface"]), S(n["use"]), addrs, (int?)n["mtu"] ?? 0, S(n["_todo"])));
            }
            list.Add(new PlantHost(S(h["name"]), S(h["role"]), S(h["agent"]), nics));
        }
        return list;
    }

    private static string S(JsonNode? n) { try { return (string?)n ?? ""; } catch { return ""; } }

    /// <summary>
    /// 找裝機設定的一台主機在 plant.json 裡是哪一台：
    /// ① 名稱相同（代理名 / Spark Id = plant 名稱）② 代理位址相同 ③ 同角色依順序（Grab：上排 = 名稱含 Up 或第一台、下排 = 含 Down 或第二台；ip：第 n 台）。
    /// </summary>
    public static PlantHost? Find(IReadOnlyList<PlantHost> hosts, string role, IEnumerable<string> names, string agentHost, int index, string row = "")
    {
        foreach (var n in names.Where(n => n.Length > 0))
            if (hosts.FirstOrDefault(h => string.Equals(h.Name, n, StringComparison.OrdinalIgnoreCase)) is { } byName) return byName;
        if (agentHost.Length > 0 && agentHost != "127.0.0.1" &&
            hosts.FirstOrDefault(h => h.Agent.Split(':')[0] == agentHost) is { } byAgent) return byAgent;
        var same = hosts.Where(h => h.Role == role).ToList();
        if (role == "grab" && row.Length > 0)
        {
            var key = row == "down" ? "down" : "up";
            if (same.FirstOrDefault(h => h.Name.Contains(key, StringComparison.OrdinalIgnoreCase)) is { } byRow) return byRow;
        }
        return index >= 0 && index < same.Count ? same[index] : null;
    }

    /// <summary>應該 vs 現在：位址（整組、不分順序）與 MTU 都相同 = 對。</summary>
    public static bool AddrsMatch(IEnumerable<string> want, IEnumerable<string> have) =>
        want.Select(Norm).OrderBy(x => x).SequenceEqual(have.Select(Norm).Where(x => x.Length > 0).OrderBy(x => x));

    private static string Norm(string a) => a.Trim();
}
