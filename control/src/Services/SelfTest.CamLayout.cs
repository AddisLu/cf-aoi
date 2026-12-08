using System;
using System.Linq;
using System.Threading.Tasks;
using CfAoiControl.Models;

namespace CfAoiControl.Services;

public static partial class SelfTest
{
    // ── 相機名稱對照（裝機設定 ① 上排格子顯示 M4_6，2026-12-08）──────────────────────────
    //   1) 內嵌 camera_layout.json 讀得到：37 台、M4_6 = #20 = CCD20、C1 = #19、M4 現場序號與表格不符有標示
    //   2) LIST_CAMERAS 新欄位 user_id / bind_source 的綁定說明文字
    // 用法：--selftest camlayout（不需任何節點）
    private static Task<int> CamLayoutTest()
    {
        int fail = 0;
        void Check(bool ok, string what) { Console.WriteLine($"  {(ok ? "✓" : "✗ FAIL")} {what}"); if (!ok) fail++; }

        var (cams, src) = CameraLayoutModel.Load("__no_such_override__.json");
        Check(cams.Count == 37, $"內嵌對照表 37 台（{cams.Count}，{src}）");
        var m46 = cams.FirstOrDefault(c => c.Name == "M4_6");
        Check(m46 is { Pos: 20, CcdId: "CCD20", Short: "_6" }, "M4_6 = #20 = CCD20，標籤 _6");
        Check(cams.FirstOrDefault(c => c.Name == "C1") is { Pos: 19, Short: "C1" }, "C1 = #19");
        Check(m46?.SiteHost == "UpGrab" && m46.Serial == 25563167 && m46.SerialMismatch, "M4_6 現場序號 25563167（和表格不同 → 標示）");
        Check(cams.Select(c => c.Pos).SequenceEqual(Enumerable.Range(1, 37)), "位置 1–37 連續不重複");

        CameraInfoModel Cam(string user, string ccd, string bs) => new() { UserId = user, CcdId = ccd, Bound = true, BindSource = bs };
        Check(Cam("M4_6", "CCD20", "name").BindSourceText == "名稱對照 M4_6 → CCD20", "綁定說明：名稱對照");
        Check(Cam("CCD07", "CCD07", "user_id").BindSourceText == "相機名字就是 CCD07", "綁定說明：名字本身是 CCDnn");
        Check(Cam("x", "CCD03", "mac").BindSourceText == "MAC 綁定 → CCD03", "綁定說明：MAC");

        Console.WriteLine(fail == 0 ? "✓ 相機名稱對照：對照表與綁定說明" : $"✗ 相機名稱對照：{fail} 項失敗");
        return Task.FromResult(fail == 0 ? 0 : 1);
    }
}
