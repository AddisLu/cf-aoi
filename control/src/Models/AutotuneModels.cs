using System;
using System.Collections.Generic;
using System.Globalization;
using System.Linq;
using System.Text.Json.Nodes;

namespace CfAoiControl.Models;

// ============================================================================
// 自動調整頁（2026-12-04；設計稿 Claude Design「自動調整」4 張）的設定與資料。
// 後端：Spark 節點代理 AUTOTUNE（tools/node_agent/cfaoi_agent.py）→ tools/autotune/run_glass.py。
// CCD 名稱 IPnn：nn = camId（與 rdma-process hdr.camId、CF_GET_RESULT 未檢清單 CCDnn 同號）。
// ============================================================================

/// <summary>appsettings.json "Autotune" 區（缺省 = 預設值）。</summary>
public sealed class AutotuneConfig
{
    // Spark 上的玻璃資料夾（IPnn/IPnn_Origin*.tif；線上 = ingest_source.py 的輸出）。兩台 Spark 路徑相同。
    public string GlassDir { get; set; } = "~/Addis/test image/T550QVN10_TGT_G";
    public int CcdCount { get; set; } = 24;          // 本排 CCD 數（IP01..IPnn）
    public int BudgetSec { get; set; } = 240;        // 每輪上限（Addis：3–5 分鐘）
    public int Jobs { get; set; } = 6;
    public int T1Target { get; set; } = 8000;
    // pitch 提示（選用，2026-12-05）：機種的晶片週期（µm）＋ 解析度（µm/px）→ 自動調參只在提示 ±15% 內找 pitch，
    // 結果離提示 > 5% 記警告。L8B = 8 µm/px、L8A = 12。0 = 不給提示（純自動量測）。
    public double PitchHintUmX { get; set; } = 0;
    public double PitchHintUmY { get; set; } = 0;
    public double UmPerPx { get; set; } = 0;
    // ⚠️ List 綁定是「附加」→ 不預填。空 = 用 Agents 裡 Role=ip 的全部節點，CCD 平分。
    public List<string> Nodes { get; set; } = new();
}

/// <summary>每台 CCD 在本輪的狀態（總覽頁磚塊）。</summary>
public enum AtState { Pending, Running, Ok, Retry, Review, Bypass, Failed }

public static class AtJson
{
    public static double D(JsonNode? n, double def = 0)
    {
        try
        {
            if (n is null) return def;
            var v = n.AsValue();
            if (v.TryGetValue<double>(out var d)) return d;
            if (v.TryGetValue<int>(out var i)) return i;
            if (v.TryGetValue<long>(out var l)) return l;
            if (v.TryGetValue<string>(out var s) && double.TryParse(s, NumberStyles.Float, CultureInfo.InvariantCulture, out d)) return d;
        }
        catch { }
        return def;
    }
    public static int I(JsonNode? n, int def = 0) => (int)Math.Round(D(n, def));
    public static string S(JsonNode? n, string def = "")
    {
        try { return n?.GetValue<string>() ?? def; } catch { return n?.ToJsonString() ?? def; }
    }
    public static string F2(double v) => v.ToString("0.00", CultureInfo.InvariantCulture);
}

/// <summary>晶片框（整條拼接座標，與 result.json / RecipeInfo.xml 同一套）。</summary>
public sealed class AtChip
{
    public int X0, Y0, X1, Y1;
    public string Band = "";
    public List<string> Flags = new();
    public AtChip Clone() => new() { X0 = X0, Y0 = Y0, X1 = X1, Y1 = Y1, Band = Band, Flags = new(Flags) };
    public bool SameBox(AtChip o) => X0 == o.X0 && Y0 == o.Y0 && X1 == o.X1 && Y1 == o.Y1;
}

public sealed class AtRect { public int X0, Y0, X1, Y1; }

public sealed class AtPoint
{
    public double X, Y;          // 整條座標
    public bool Bright;
    public string Why = "";      // 假點原因（seam/edge/cluster…）；候選 = ""
}

/// <summary>門檻曲線一點：門檻值 → 每顆晶片的 AA 區檢出數。</summary>
public sealed class AtCurvePoint
{
    public double T;
    public int[] Counts = Array.Empty<int>();
}

/// <summary>AUTOTUNE detail 解析結果（單台檢查修正頁）。</summary>
public sealed class AtDetail
{
    public string Ccd = "";
    public int Width, Height, SliceH;
    public List<AtChip> Chips = new();
    public List<AtRect> Ioi = new();
    public List<(double Dark, double Bright)> Th = new();
    public List<AtCurvePoint> CurveDark = new(), CurveBright = new();
    public List<AtPoint> Candidates = new(), Artifacts = new();
    public Dictionary<string, int> ArtifactCounts = new();
    public string Warning = "", NoteLoose = "";

    public static AtDetail Parse(JsonNode? d)
    {
        var r = new AtDetail { Ccd = AtJson.S(d?["ccd"]) };
        r.Width = AtJson.I(d?["width"]);
        r.Height = AtJson.I(d?["height"]);
        r.SliceH = AtJson.I(d?["slice_h"], 5000);
        foreach (var c in d?["chips"]?.AsArray() ?? new JsonArray())
        {
            var chip = new AtChip
            {
                // ex0/ex1 = 實際檢測的左右界（邊緣修正後）；人工修改以它為起點
                X0 = AtJson.I(c?["ex0"] ?? c?["x0"]), Y0 = AtJson.I(c?["y0"]),
                X1 = AtJson.I(c?["ex1"] ?? c?["x1"]), Y1 = AtJson.I(c?["y1"]),
                Band = AtJson.S(c?["band"]),
            };
            foreach (var f in c?["flags"]?.AsArray() ?? new JsonArray()) chip.Flags.Add(AtJson.S(f));
            r.Chips.Add(chip);
        }
        foreach (var c in d?["ioi"]?.AsArray() ?? new JsonArray())
            r.Ioi.Add(new AtRect { X0 = AtJson.I(c?["x0"]), Y0 = AtJson.I(c?["y0"]), X1 = AtJson.I(c?["x1"]), Y1 = AtJson.I(c?["y1"]) });
        foreach (var t in d?["th"]?.AsArray() ?? new JsonArray())
            r.Th.Add((AtJson.D(t?["dark"]), AtJson.D(t?["bright"])));
        r.CurveDark = ParseCurve(d?["curve_dark"]);
        r.CurveBright = ParseCurve(d?["curve_bright"]);
        foreach (var p in d?["candidates"]?.AsArray() ?? new JsonArray()) r.Candidates.Add(ParsePoint(p, r.SliceH));
        foreach (var p in d?["artifacts"]?.AsArray() ?? new JsonArray()) r.Artifacts.Add(ParsePoint(p, r.SliceH));
        if (d?["artifact_counts"] is JsonObject ac)
            foreach (var kv in ac) r.ArtifactCounts[kv.Key] = AtJson.I(kv.Value);
        r.Warning = AtJson.S(d?["warning"]);
        r.NoteLoose = d?["note_loose"] is JsonArray nl ? string.Join("；", nl.Select(x => AtJson.S(x))) : AtJson.S(d?["note_loose"]);
        return r;
    }

    // [[t, [n0, n1, …]], …]（run_glass curve_dark / curve_bright）
    private static List<AtCurvePoint> ParseCurve(JsonNode? n)
    {
        var list = new List<AtCurvePoint>();
        foreach (var e in n?.AsArray() ?? new JsonArray())
        {
            if (e is not JsonArray a || a.Count < 2) continue;
            var counts = a[1] is JsonArray ca ? ca.Select(x => AtJson.I(x)).ToArray() : new[] { AtJson.I(a[1]) };
            list.Add(new AtCurvePoint { T = AtJson.D(a[0]), Counts = counts });
        }
        return list.OrderBy(p => p.T).ToList();
    }

    // 候選：slice + 該張內 x/y；有 'Y'（整條 y）就直接用
    private static AtPoint ParsePoint(JsonNode? p, int sliceH)
    {
        double y = p?["Y"] is not null ? AtJson.D(p["Y"]) : AtJson.I(p?["slice"]) * (double)sliceH + AtJson.D(p?["y"]);
        var type = AtJson.S(p?["type"]).ToLowerInvariant();
        return new AtPoint
        {
            X = AtJson.D(p?["x"]), Y = y,
            Bright = type.Contains("bright") || type == "b" || type == "1",
            Why = AtJson.S(p?["why"]),
        };
    }

    /// <summary>某顆晶片在門檻 t 時的檢出數（曲線上最接近的點；沒曲線 = -1）。</summary>
    public static int CountAt(List<AtCurvePoint> curve, int chip, double t)
    {
        if (curve.Count == 0) return -1;
        var best = curve.OrderBy(p => Math.Abs(p.T - t)).First();
        return chip < best.Counts.Length ? best.Counts[chip] : -1;
    }
}

/// <summary>對位 Mark 候選（AUTOTUNE marks；tools/autotune/mark_pick.py）。X / PanelY = Mark 中心（整條座標）。</summary>
public sealed class AtMark
{
    public int Rank, Slice, X, Y, PanelY, Size;
    public double Uniq, SubpixErr;
    public bool Passed;
    public string Kind = "", Why = "";
    public List<string> Flags = new();
    public byte[] GoldenPng = Array.Empty<byte>();

    public static AtMark Parse(JsonNode? c)
    {
        var m = new AtMark
        {
            Rank = AtJson.I(c?["rank"]), Slice = AtJson.I(c?["slice"]), X = AtJson.I(c?["x"]), Y = AtJson.I(c?["y"]),
            PanelY = AtJson.I(c?["panel_y"]), Size = AtJson.I(c?["size"]), Uniq = AtJson.D(c?["uniq"]),
            SubpixErr = AtJson.D(c?["subpix_err"]), Passed = c?["passed"]?.GetValue<bool>() ?? false,
            Kind = AtJson.S(c?["kind"]), Why = AtJson.S(c?["why"]),
        };
        foreach (var f in c?["flags"]?.AsArray() ?? new JsonArray()) m.Flags.Add(AtJson.S(f));
        try { m.GoldenPng = Convert.FromBase64String(AtJson.S(c?["golden_png_base64"])); } catch { }
        return m;
    }
}

/// <summary>人工修正（每台）：送 AUTOTUNE recipe edits 重產配方。</summary>
public sealed class AtEdits
{
    public Dictionary<int, (double Dark, double Bright)> Th = new();   // 晶片 index → 門檻
    public List<AtChip>? Chips;                                         // 非 null = 晶片框有改
    public bool ForceBypass;                                            // 人員判定這台不檢
    public AtMark? Mark;                                                // 人員選定的對位 Mark（null = 不對位）
    public bool IsEmpty => Th.Count == 0 && Chips is null && !ForceBypass && Mark is null;

    /// <summary>樣板檔名（存在該台配方資料夾，RecipeInfo.xml 的 PatternPath）。</summary>
    public static string MarkFile(int camId) => $"mark_IP{camId:00}.png";

    public JsonObject? ToJson(int nChips, int camId = 0)
    {
        if (Th.Count == 0 && Chips is null && Mark is null) return null;
        var o = new JsonObject();
        if (Mark is not null)
            o["mark"] = new JsonObject { ["x"] = Mark.X, ["y"] = Mark.PanelY, ["search"] = 600, ["pattern"] = MarkFile(camId) };
        if (Th.Count > 0)
        {
            var arr = new JsonArray();
            for (int i = 0; i < nChips; i++)
                arr.Add(Th.TryGetValue(i, out var t)
                    ? new JsonObject { ["dark"] = Math.Round(t.Dark, 3), ["bright"] = Math.Round(t.Bright, 3) }
                    : null);
            o["th"] = arr;
        }
        if (Chips is not null)
        {
            var arr = new JsonArray();
            foreach (var c in Chips)
                arr.Add(new JsonObject { ["x0"] = c.X0, ["y0"] = c.Y0, ["x1"] = c.X1, ["y1"] = c.Y1 });
            o["chips"] = arr;
        }
        return o;
    }
}
