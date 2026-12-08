using System.Collections.Generic;
using System.Text.Json.Nodes;
using System.Threading.Tasks;

namespace CfAoiControl.Services;

/// <summary>--snapshot 用的小助手示範資料（假網卡 169.254.12.7 → 第 1 層壞、其餘 skip；不連任何主機）。</summary>
public static class AssistantSnapshotDemo
{
    public static List<NetTarget> Targets() => new()
    {
        new("GrabA", "上Grab", "grab", "192.168.10.21", 8100, "up", "UpGrab", "192.168.10.21", 8300),
        new("GrabB", "下Grab", "grab", "192.168.10.22", 8100, "down", "DownGrab", "192.168.10.22", 8300),
        new("IpSpark", "上ip", "ip", "192.168.3.1", 8200, "up", "SparkA", "192.168.3.1", 8300),
        new("IpSpark2", "下ip", "ip", "192.168.17.1", 8200, "down", "SparkB", "192.168.17.1", 8300),
    };

    public static async Task<(NetCheckReport, List<NetTarget>)> NetReportAsync()
    {
        var env = new NetCheckEnv
        {
            Nics = () => new List<LocalNic> { new("乙太網路", true, new[] { "169.254.12.7/16" }) },
            Ping = _ => Task.FromResult((false, 0.0)),
            Probe = (_, _) => Task.FromResult(PortResult.Timeout),
            IsListening = _ => true,
        };
        var t = Targets();
        return (await new NetCheckService(env).RunAsync(t), t);
    }

    /// <summary>接線檢查示範（照實際 plant.json：左右兩邊小孔都是相機區）：100G 對調 + CCD12 插到中間大孔（錯區）
    /// + CCD05 從右邊換到左邊（也是相機區，不算錯）+ 新相機 CCD07。</summary>
    public static WiringReport Wiring() => WiringReport.Parse(SelfTest.J(
        "{'rc':1,'result':{'ok':false,'summary':'2 處接線不一致','can_auto_fix':false," +
        "'links':[{'grab':'UpGrab','grab_label':'上Grab','expected_peer':'spark-02','expected_label':'上ip','actual_peer':'spark-03','actual_label':'下ip','ok':false}," +
        "{'grab':'DownGrab','grab_label':'下Grab','expected_peer':'spark-03','expected_label':'下ip','actual_peer':'spark-02','actual_label':'上ip','ok':false}]," +
        "'cameras':[" +
        SelfTest.Cam("CCD12", "", "HGE1/0/30", false, "右邊小孔", zoneActual: "中間大孔", fixA: "改插左邊小孔或右邊小孔任一空孔") + "," +
        SelfTest.Cam("CCD05", "WGE1/0/35", "WGE1/0/3", true, "右邊小孔", zoneActual: "左邊小孔", moved: true, note: "CCD05 插在左邊（也是相機區，不用改）") + "," +
        SelfTest.Cam("CCD01", "", "WGE1/0/33", true, "右邊小孔") + "," + SelfTest.Cam("CCD02", "", "WGE1/0/34", true, "右邊小孔") + "," +
        SelfTest.Cam("CCD03", "", "WGE1/0/40", true, "右邊小孔") + "]," +
        SelfTest.ZonesJson(left: "'CCD05'", mid: "'CCD12'", right: "'CCD01','CCD02','CCD03'", leftUse: "camera") + "," +
        "'changes':[{'ccd':'CCD07','kind':'serial_changed','old_serial':'24A1','new_serial':'24B7'}]}}"))!;
}
