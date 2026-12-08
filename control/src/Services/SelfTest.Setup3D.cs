using System;
using System.Collections.Generic;
using System.IO;
using System.Linq;
using System.Text.Json.Nodes;
using System.Threading.Tasks;
using CfAoiControl.Controllers;
using CfAoiControl.Models;

namespace CfAoiControl.Services;

public static partial class SelfTest
{
    // ── 裝機設定首頁「機台對照」：3D 訊息協定 + 問位置 + 補對照（2026-12-08）──────────────
    // 用法：--selftest setup3d（不需任何節點；不開 WebView2，只驗 ViewModel 送出 / 接收的 JSON）
    private static async Task<int> Setup3DTest()
    {
        int fail = 0;
        void Check(bool ok, string what, object? detail = null)
        { Console.WriteLine($"  {(ok ? "✓" : "✗ FAIL")} {what}{(ok || detail is null ? "" : "  — " + detail)}"); if (!ok) fail++; }

        var tmp = Path.Combine(Path.GetTempPath(), "cfaoi_setup3d_" + Guid.NewGuid().ToString("N"));
        Directory.CreateDirectory(tmp);
        try
        {
            var svc = AppServices.Build();
            var vm = new ViewModels.SetupViewModel(svc, Array.Empty<(string, AgentClient)>(), Path.Combine(tmp, "setup.json"));
            vm.Model.Grabs.Clear();
            vm.Model.Grabs.Add(new GrabHost { Agent = "UpGrab", Row = "up", Node = "GrabA" });
            vm.Model.Grabs.Add(new GrabHost { Agent = "DownGrab", Row = "down", Node = "GrabB" });
            var sent = new List<JsonNode>();
            vm.Post3D += j => sent.Add(JsonNode.Parse(j)!);
            Check(vm.IsHome, "裝機設定預設開在首頁「機台對照」");

            vm.ShowDemo(ask: false);
            var st = sent.LastOrDefault(m => (string?)m["type"] == "state");
            Check(st is not null && (string?)st["cams"]!["22"] == "off" && (string?)st["cams"]!["21"] == "warn" && (string?)st["cams"]!["1"] == "ok"
                  && (string?)st["hosts"]!["UpGrab"] == "ok", "state：沒看到 = off、IP 不對 = warn、正常 = ok、主機燈", st?.ToJsonString());
            Check(vm.Cards.Select(c => c.Card.Kind).SequenceEqual(new[] { "NewCamera", "CamIp", "CamMissing", "CamMissing" }), "示範卡片：新相機、IP、沒看到 ×2",
                  string.Join(",", vm.Cards.Select(c => c.Card.Kind)));

            sent.Clear();
            vm.On3DMessage("{\"type\":\"ready\"}");
            Check(sent.Any(m => (string?)m["type"] == "state"), "3D 頁重新載入（ready）→ 補送顏色");

            // 問位置：Basler → 只能選上排空位（22），下排 45 不行
            sent.Clear();
            await vm.CardActionCommand.ExecuteAsync(vm.Cards.First(c => c.Card.Kind == "NewCamera"));
            var ask = sent.LastOrDefault(m => (string?)m["type"] == "ask");
            var free = ask?["free"]?.AsArray().Select(n => (int)n!).ToList() ?? new();
            Check(vm.IsAsking && free.SequenceEqual(new[] { 22 }), "Basler 新相機 → 只能點上排空位 22", string.Join(",", free));
            Check(vm.UpperSlots.First(s => s.Camera == 22).State == "ask", "正視圖格子：可以選的位置亮藍");

            vm.On3DMessage("{\"type\":\"pick\",\"kind\":\"cam\",\"id\":\"21\"}");
            await Task.Delay(50);
            Check(vm.IsAsking && vm.AskText.Contains("已經有相機"), "點到有相機的位置 → 不接受、繼續問", vm.AskText);

            // 選 22 → 寫名字 M4_4 + IP .5.22（沒有 Grab 代理 → 寫入失敗，但紀錄要寫出目標）
            vm.On3DMessage("{\"type\":\"pick\",\"kind\":\"cam\",\"id\":\"22\"}");
            for (int i = 0; i < 40 && vm.Busy; i++) await Task.Delay(50);
            Check(!vm.IsAsking && vm.FixLog.Any(l => l.Contains("Camera 22") && l.Contains("M4_4") && l.Contains("192.168.5.22")),
                  "點 22 → 寫名字 M4_4、IP 192.168.5.22", string.Join(" | ", vm.FixLog));

            // 取消：送 clear
            vm.ShowDemo(ask: true);
            sent.Clear();
            vm.CancelAskCommand.Execute(null);
            Check(!vm.IsAsking && sent.Any(m => (string?)m["type"] == "clear"), "取消問位置 → 3D 清掉閃燈");

            // 教我接：送 highlight（要標的物件 + 標題）
            sent.Clear();
            await vm.CardActionCommand.ExecuteAsync(vm.Cards.First(c => c.Card.Kind == "CamMissing"));
            var hl = sent.LastOrDefault(m => (string?)m["type"] == "highlight");
            Check(hl is not null && hl["ids"]!.AsArray().Any(n => (string?)n == "cam:22"), "教我接 → highlight cam:22", hl?.ToJsonString());

            // 補對照：UpGrab 送完整表，M 名稱用 user_id 條目
            List<CamMapEntry>? got = null;
            vm.CamMapSender = (g, e) => { if (g == "UpGrab") got = e; return Task.CompletedTask; };
            await vm.FixOneAsync(new DiffCard("CamMap", "x", "", DiffFix.Auto, Camera: 20, Grab: "UpGrab"));
            Check(got is { Count: > 30 } && got.Any(e => e is { CamId: 20, UserId: "M4_6", Mac: "" }) && got.All(e => (e.Mac.Length > 0) != (e.UserId.Length > 0)),
                  "補對照：UpGrab 完整表、M4_6 用名稱條目、每筆 mac / user_id 二選一", got?.Count);
        }
        finally { try { Directory.Delete(tmp, true); } catch { } }

        Console.WriteLine(fail == 0 ? "✓ 機台對照：3D 訊息與問位置" : $"✗ 機台對照：{fail} 項失敗");
        return fail == 0 ? 0 : 1;
    }
}
