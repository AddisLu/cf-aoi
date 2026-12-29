using CfAoiControl.Controllers;
using CfAoiControl.Models;

namespace CfAoiControl.Services;

/// <summary>手動 DI 容器：集中組裝服務，傳給 ViewModel。</summary>
public sealed class AppServices
{
    public SystemConfigModel Config { get; }
    public LogService Log { get; }
    public ConnectionManager Connection { get; }
    public RecipeService Recipes { get; }
    public RecipeStore RecipeStore { get; }            // 配方單一資料來源（共用）
    public OfflineReviewService Review { get; }
    public UpstreamServer Upstream { get; }            // 上位機 CF_/8787 server（接線見 UpstreamWiring）
    public DiagModeState DiagMode { get; } = new();    // 機況助手（Loop + 大模型）在跑 → CF_READY 未就緒
    public IssueService Issues { get; }                // 異常中心（主控台異常卡；S/T/P/H 代碼）
    public HealthService Health { get; }               // 機台健康總覽（頂端燈列；H01–H03）
    /// <summary>Control 本機狀態來源（MainWindowViewModel 啟動時設定；沒設 = 不更新 Control 燈）。</summary>
    public System.Func<HealthService.ControlSnapshot>? ControlProbe { get; set; }
    /// <summary>上位機最近一次成功的 CF_LOAD_RECIPE（Spark 重啟後自動重送用）。</summary>
    public (string Recipe, string PanelId)? LastLoad { get; set; }
    /// <summary>剛恢復連線、還沒重送配方的節點（節點名 → 恢復時間）；非空 = CF_READY 未就緒。</summary>
    public System.Collections.Concurrent.ConcurrentDictionary<string, System.DateTime> PendingReload { get; } = new();
    /// <summary>節點名 → 人話（GrabA → 上排 Grab、IpSpark2 → 下排 IP…；裝機設定載入時填）。</summary>
    public System.Collections.Concurrent.ConcurrentDictionary<string, string> NodeLabels { get; } = new();
    /// <summary>節點名 → 該主機的節點代理名（appsettings Agents 的 Name；離線診斷 / 重啟服務用）。</summary>
    public System.Collections.Concurrent.ConcurrentDictionary<string, string> NodeAgents { get; } = new();
    /// <summary>Grab 節點名 → 裝機設定綁在它的相機（停用相機時算 cam_count：純 UserID 陣列光給 disabled 不夠）。</summary>
    public System.Collections.Concurrent.ConcurrentDictionary<string, int[]> GrabCams { get; } = new();
    /// <summary>上位機最近一次 CF_GRAB_START（60 秒內 = 生產中：主機網路設定、降級切換要人確認）。</summary>
    public System.DateTime LastGrabStartAt { get; set; } = System.DateTime.MinValue;
    /// <summary>觸發調機模式：每台只取這麼多張、Grab 量 Edge、不判定（0 = 關；不存檔，重開一定是關）。</summary>
    public int TuneFrames { get; set; }
    /// <summary>這片每台要取幾張（調機模式優先，其次 appsettings Grab.FramesPerPanel）。</summary>
    public int FramesThisPanel => TuneFrames > 0 ? TuneFrames : Config.Grab.FramesPerPanel;
    /// <summary>已預熱但影像連線（RDMA）斷掉、正在自動重連的 Grab；非空 = CF_READY 未就緒。</summary>
    public System.Collections.Concurrent.ConcurrentDictionary<string, System.DateTime> GrabLinkDown { get; } = new();
    /// <summary>這次設定下相機全部停用的 Grab（只看另一台的相機時）→ 不預熱、不取像，也不算失敗。</summary>
    public System.Collections.Concurrent.ConcurrentDictionary<string, bool> IdleGrabs { get; } = new();
    /// <summary>切換這台 Control 用哪一組 Grab・ip（馬上生效、存檔）。</summary>
    public void SetSide(string side, System.Collections.Generic.IEnumerable<int> otherCams, string? configBase = null)
    {
        Config.Grab.Side = side;
        Config.Grab.OtherCcds = side.Length == 0 ? new() : System.Linq.Enumerable.ToList(otherCams);
        ConfigLoader.SaveSide(side, Config.Grab.OtherCcds, configBase);
        Connection.ApplySide(Config);
        foreach (var n in ConnectionManager.OffNodes(Config))
        {
            GrabLinkDown.TryRemove(n, out _); PendingReload.TryRemove(n, out _); IdleGrabs.TryRemove(n, out _);
            Issues.Resolve($"P01:{n}");
        }
    }
    public bool InProduction => (System.DateTime.Now - LastGrabStartAt).TotalSeconds < 60;

    public AppServices(SystemConfigModel cfg, LogService log, ConnectionManager conn,
                       RecipeService recipes, RecipeStore store, OfflineReviewService review,
                       UpstreamServer upstream)
    {
        Config = cfg; Log = log; Connection = conn; Recipes = recipes; RecipeStore = store; Review = review;
        Upstream = upstream;
        Issues = new IssueService(log);
        Health = new HealthService(cfg, Issues, () => ControlProbe?.Invoke());
    }

    /// <summary>正式組裝（讀 appsettings.json）。</summary>
    public static AppServices Build()
    {
        var cfg = ConfigLoader.Load();
        var log = new LogService();
        var conn = new ConnectionManager();
        var recipes = new RecipeService(cfg, log);
        var store = new RecipeStore(recipes, log, cfg.RecipeIps);
        var review = new OfflineReviewService(conn.Ip, recipes, cfg, log);
        var upstream = new UpstreamServer(cfg.UpstreamServer.ListenPort, log.Info);   // Optional → 監聽失敗不阻塞
        var svc = new AppServices(cfg, log, conn, recipes, store, review, upstream);
        // 重開時先顯示上次燈號（標「重新讀取中」），不從一排灰燈開始（Addis 12-08）
        svc.Health.StatePath = System.IO.Path.Combine(System.AppContext.BaseDirectory, "health_last.json");
        svc.Health.RestoreState(System.DateTime.Now);
        // 設定檔損毀（已用備份還原 / 無法還原）→ log + 異常卡（盤點 F5）
        if (ConfigLoader.LastLoadWarning is { } w)
        {
            if (ConfigLoader.LastLoadFailed) log.Error(w); else log.Warn(w);
            svc.Issues.Raise(CfAoiControl.Services.Issues.C01(w, ConfigLoader.LastLoadFailed));
        }
        return svc;
    }

    /// <summary>設計階段/預覽用（最小可運作，不連線）。</summary>
    public static AppServices DesignTime()
    {
        var cfg = new SystemConfigModel();
        var log = new LogService();
        var conn = new ConnectionManager();
        var recipes = new RecipeService(cfg, log);
        var store = new RecipeStore(recipes, log, cfg.RecipeIps);
        var review = new OfflineReviewService(conn.Ip, recipes, cfg, log);
        var upstream = new UpstreamServer(cfg.UpstreamServer.ListenPort, log.Info);
        return new AppServices(cfg, log, conn, recipes, store, review, upstream);
    }
}
