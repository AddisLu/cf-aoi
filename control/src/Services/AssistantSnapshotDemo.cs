using System.Collections.Generic;
using System.Text.Json.Nodes;
using System.Threading.Tasks;

namespace CfAoiControl.Services;

/// <summary>--snapshot 用的小助手示範資料（假網卡 169.254.12.7 → 第 1 層壞、其餘 skip；不連任何主機）。</summary>
public static class AssistantSnapshotDemo
{
    public static List<NetTarget> Targets() => new()
    {
        new("GrabA", "上 Grab", "grab", "192.168.10.21", 8100, "up", "UpGrab", "192.168.10.21", 8300),
        new("GrabB", "下 Grab", "grab", "192.168.10.22", 8100, "down", "DownGrab", "192.168.10.22", 8300),
        new("IpSpark", "上 Spark", "ip", "192.168.3.1", 8200, "up", "SparkA", "192.168.3.1", 8300),
        new("IpSpark2", "下 Spark", "ip", "192.168.17.1", 8200, "down", "SparkB", "192.168.17.1", 8300),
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

    public static WiringReport Wiring() => WiringReport.Parse(JsonNode.Parse("""
        {"rc":1,"result":{"ok":false,"summary":"2 處接線不一致","can_auto_fix":true,
          "links":[{"grab":"UpGrab","grab_label":"上 Grab","expected_peer":"spark-02","expected_label":"上 Spark","actual_peer":"spark-03","actual_label":"下 Spark","ok":false},
                   {"grab":"DownGrab","grab_label":"下 Grab","expected_peer":"spark-03","expected_label":"下 Spark","actual_peer":"spark-02","actual_label":"上 Spark","ok":false}],
          "cameras":[{"ccd":"CCD12","switch":"SW1","expected_port":"35","actual_port":"41","ok":false}],
          "switch_ports":{"switch":"SW1","ports":["33","34","35","36","37","38","39","40","41","42","43","44"]},
          "changes":[{"ccd":"CCD07","kind":"serial_changed","old_serial":"24A1","new_serial":"24B7"}]}}
        """))!;
}
