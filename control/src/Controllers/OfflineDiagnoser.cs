using System;
using System.Linq;
using System.Net.NetworkInformation;
using System.Net.Sockets;
using System.Threading.Tasks;
using CfAoiControl.Models;
using CfAoiControl.Services;

namespace CfAoiControl.Controllers;

/// <summary>離線的種類（三項自動檢查的組合）。</summary>
public enum OfflineKind { HostDown, HostHung, ServiceDown, Unknown }

public sealed record OfflineDiagnosis(OfflineKind Kind, bool PingOk, double PingMs, bool AgentOk, bool PortOk, string Summary);

/// <summary>
/// 主機離線時的三項自動檢查（設計稿「主機離線：即時回報與處理」，2026-12-05）：
///   ① 主機 ping（控制網）② 節點代理（8300 STATUS）③ 程式埠（Grab 8100 / IP 8200 能否 TCP 連上）
/// 組合 → 主機關機或斷線 / 主機卡住 / 程式停了。每項都有逾時（全部 &lt; 8 秒），不會卡住異常中心。
/// Windows 與 Linux 都用 .NET 內建 Ping / TcpClient，不需額外套件。
/// </summary>
public static class OfflineDiagnoser
{
    public static async Task<OfflineDiagnosis> RunAsync(AppServices svc, string node)
    {
        if (!svc.Config.Nodes.TryGetValue(node, out var nc))
            return new OfflineDiagnosis(OfflineKind.Unknown, false, 0, false, false, "沒有這個節點的位址設定");
        var agentCfg = svc.Config.Agents.FirstOrDefault(a => a.Host == nc.Host)
                       ?? svc.Config.Agents.FirstOrDefault(a => svc.NodeAgents.TryGetValue(node, out var an) && a.Name == an);

        var pingT = PingAsync(nc.Host);
        var agentT = AgentAsync(agentCfg);
        var portT = PortAsync(nc.Host, nc.Port);
        await Task.WhenAll(pingT, agentT, portT);
        var (pingOk, ms) = pingT.Result;
        bool agentOk = agentT.Result, portOk = portT.Result;

        var kind = (pingOk, agentOk, portOk) switch
        {
            (false, false, _) => OfflineKind.HostDown,
            (true, false, false) => OfflineKind.HostHung,
            (_, true, false) => OfflineKind.ServiceDown,
            _ => OfflineKind.Unknown,
        };
        var summary = $"① 主機 ping {(pingOk ? $"通（{ms:0} ms）" : "不通")} ・ ② 節點代理 {(agentCfg is null ? "未設定" : agentOk ? "有回應" : "沒回應")}" +
                      $" ・ ③ 程式埠 {nc.Port} {(portOk ? "連得上" : "連不上")}";
        return new OfflineDiagnosis(kind, pingOk, ms, agentOk, portOk, summary);
    }

    private static async Task<(bool, double)> PingAsync(string host)
    {
        try
        {
            using var p = new Ping();
            for (int i = 0; i < 2; i++)
            {
                var r = await p.SendPingAsync(host, 1000);
                if (r.Status == IPStatus.Success) return (true, r.RoundtripTime);
            }
        }
        catch { /* 無權限送 ICMP（少數環境）→ 當不通，由其他兩項判斷 */ }
        return (false, 0);
    }

    private static async Task<bool> AgentAsync(AgentConfig? a)
    {
        if (a is null) return false;
        try { await new AgentClient(a.Host, a.Port).StatusAsync(); return true; }
        catch { return false; }
    }

    private static async Task<bool> PortAsync(string host, int port)
    {
        try
        {
            using var c = new TcpClient();
            var t = c.ConnectAsync(host, port);
            return await Task.WhenAny(t, Task.Delay(1500)) == t && c.Connected;
        }
        catch { return false; }
    }
}
