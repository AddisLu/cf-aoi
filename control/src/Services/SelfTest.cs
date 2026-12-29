using System;
using System.Threading;
using System.Collections.Generic;
using System.IO;
using System.Linq;
using System.Text.Json.Nodes;
using System.Threading.Tasks;
using System.Xml.Serialization;
using CfAoiControl.Controllers;
using CfAoiControl.Models;

namespace CfAoiControl.Services;

/// <summary>
/// 無頭（headless）跨程式對齊驗證，對應計畫 Verification 2/3/4。CI smoke test 用。
/// 用法：
///   --selftest parse  &lt;ipJson&gt; &lt;ipXml&gt;        驗證 IP 的 JSON/XML 都能解析且值一致（step 3）
///   --selftest recipe &lt;recipeName&gt;             產生 RecipeInfo.xml 供 IP 載入（step 2 前半）
///   --selftest send   &lt;image&gt; &lt;recipeName&gt;     offline-tcp：連 IP 送圖讀回結果（step 4）
/// </summary>
public static partial class SelfTest
{
    public static async Task<int> RunAsync(string[] args)
    {
        var log = new LogService();
        log.Logged += e => Console.WriteLine($"  [{e.Level}] {e.Message}");
        var cfg = ConfigLoader.Load();

        var sub = args.SkipWhile(a => a != "--selftest").Skip(1).FirstOrDefault();
        var rest = args.SkipWhile(a => a != "--selftest").Skip(2).ToArray();

        try
        {
            switch (sub)
            {
                case "parse":  return ParseTest(rest);
                case "recipe": return await RecipeTest(rest, cfg, log);
                case "send":   return await SendTest(rest, cfg, log);
                case "fft":    return FftTest(rest);
                case "store":  return await StoreTest(rest);
                case "heartbeat": return rest.Length > 0 && rest[0] == "auto"
                                         ? await HeartbeatAutoTest()
                                         : await HeartbeatTest(rest);
                case "sort":   return await SortTest();
                case "patches": return await PatchClassifyTest();
                case "settings": return SettingsTest();
                case "camera": return await CameraTest();
                case "topology": return await TopologyTest();
                case "singleccd": return SingleCcdTest();
                case "upstream": return await UpstreamTest();
                case "grabtrigger": return await GrabTriggerTest();
                case "triggertune": return await TriggerTuneTest();   // 觸發調機 / RDMA 自動重連（SelfTest.TriggerTune.cs）
                case "remoteimg": return await RemoteImgTest();
                case "recipemgmt": return RecipeMgmtTest();
                case "recipesaving": return await RecipeSavingTest(rest);
                case "workbench": return await WorkbenchTest();
                case "speed":     return await SpeedTest();
                case "agents":    return await AgentsTest(cfg);
                case "autotune":  return await AutotuneTest();
                case "autotune-live": return await AutotuneLiveTest(rest);
                case "multiip":   return await MultiIpTest();
                case "setup":     return await SetupTest();
                case "issues":    return await IssuesTest();
                case "issues-live": return await IssuesLiveTest(rest);
                case "hosts":     return await HostsTest();
                case "agentver":  return await AgentVersionTest();
                case "logging":   return await LoggingTest();      // W3 紀錄落地（SelfTest.Logging.cs）
                case "storage":   return await StorageTest();      // 配方 / 設定安全寫入（SelfTest.Storage.cs，盤點 F2/F5）
                case "timeouts":  return await TimeoutsTest();     // W4 逾時（SelfTest.Timeouts.cs）
                case "netcheck":  return await NetCheckTest();     // 網路健檢（SelfTest.NetCheck.cs）
                case "assistant": return await AssistantTest();    // 維運小助手（SelfTest.Assistant.cs）
                case "health":    return await HealthTest();       // 機台健康總覽（SelfTest.Health.cs）
                case "camlayout": return await CamLayoutTest();    // 相機安裝對照（SelfTest.CamLayout.cs）
                case "machinediff": return await MachineDiffTest(); // 檢查整台機台差異卡（SelfTest.MachineDiff.cs）
                case "setup3d":   return await Setup3DTest();      // 機台對照首頁 3D 訊息與問位置（SelfTest.Setup3D.cs）
                case "capture":   return await CaptureTest();      // 取像與看圖（SelfTest.Capture.cs，假代理 / 假節點，不連機台）
                case "maint":     return await MaintTest();        // 備份還原 → 軟體更新流程（SelfTest.Maint.cs，假代理，不連機台）
                default:
                    Console.WriteLine("用法: --selftest parse|recipe|send|fft|store ...");
                    return 2;
            }
        }
        catch (Exception ex)
        {
            Console.WriteLine($"✗ SelfTest 例外: {ex.Message}");
            return 1;
        }
    }

    // ---- ShareSetting / RecipeSetting 存讀 round-trip ----
    // ShareSetting → appsettings.json（JSON，全域）；RecipeSetting → per-recipe XML。皆用暫存目錄隔離。
    private static int SettingsTest()
    {
        bool ok = true;

        // (1) ShareSetting：寫暫存 appsettings.json → 重讀值一致 + AiRootPath 預設空
        var cfgDir = Path.Combine(Path.GetTempPath(), "cfaoi_settings_cfg");
        Directory.CreateDirectory(cfgDir);
        File.WriteAllText(Path.Combine(cfgDir, "appsettings.json"), "{ \"ActiveIpNode\": \"IpOffline\" }");
        var share = new ShareSettingModel
        {
            SaveSourceImage = true, DebugAlgorithm = true, AiRootPath = "/data/ai",
            TuningRecipe = false, SaveFullImage = true, BypassAlignment = false,
        };
        ConfigLoader.SaveShareSetting(share, cfgDir);
        var reloaded = ConfigLoader.Load(cfgDir);
        var rs = reloaded.ShareSetting;
        bool shareOk = rs.SaveSourceImage && rs.DebugAlgorithm && rs.AiRootPath == "/data/ai"
                       && rs.SaveFullImage && !rs.TuningRecipe && !rs.BypassAlignment
                       && reloaded.ActiveIpNode == "IpOffline";   // 其餘節點保留未被覆蓋
        bool defaultEmpty = new ShareSettingModel().AiRootPath == "";   // 跨平台預設留空（非 O:\Recipe）
        Console.WriteLine($"  ShareSetting round-trip={shareOk}, AiRootPath 預設空={defaultEmpty}");
        ok &= shareOk && defaultEmpty;

        // (2) RecipeSetting：暫存 RecipeDir，存 per-recipe XML → 重讀值一致
        var rcpRoot = Path.Combine(Path.GetTempPath(), "cfaoi_settings_rcp");
        if (Directory.Exists(rcpRoot)) Directory.Delete(rcpRoot, true);
        Directory.CreateDirectory(rcpRoot);
        var cfg = new SystemConfigModel();
        cfg.Paths.RecipeDir = rcpRoot;
        var svc = new RecipeService(cfg, new LogService());
        var model = new RecipeSavingModel
        {
            MaxSaveDefectCount = 123, MaxSaveAiOkCount = 45, SaveDefectWidth = 80, SaveAiTrain = true,
        };
        svc.SaveRecipeSetting("RCP1", model);
        var path = svc.RecipeSettingXmlPath("RCP1");
        var back = svc.LoadRecipeSetting("RCP1");
        bool rcpOk = File.Exists(path)
                     && back.MaxSaveDefectCount == 123 && back.MaxSaveAiOkCount == 45
                     && back.SaveDefectWidth == 80 && back.SaveAiTrain
                     && back.RecipeName == "RCP1"
                     && back.MaxDefectCountPass == 1000;    // 預設＝爆點門檻（2026-10-05 由 10000 調降）
        bool missingDefault = svc.LoadRecipeSetting("NOPE").MaxSaveDefectCount == 250;  // 不存在→預設
        Console.WriteLine($"  RecipeSetting round-trip={rcpOk}（{path}）, 不存在回預設={missingDefault}");
        ok &= rcpOk && missingDefault;

        // (3) Step1 Debug 初值＝ShareSetting.DebugAlgorithm（全域預設→Step1 初值）
        var svc2 = AppServices.Build();
        svc2.Config.ShareSetting.DebugAlgorithm = true;
        var step1 = new ViewModels.Step1ViewModel(svc2);
        bool initOk = step1.DebugSaveDefectPatches;
        Console.WriteLine($"  Step1 Debug 初值＝ShareSetting.DebugAlgorithm={initOk}");
        ok &= initOk;

        Console.WriteLine(ok ? "✓ ShareSetting/RecipeSetting 存讀 + Step1 初值 正確" : "✗ 不符");
        return ok ? 0 : 1;
    }

    // ---- 缺陷整理 Parse + Sort 複製 ----
    // 遠端 DefectSort：用 in-process 假 IP server 模擬 LIST_DEFECT_FOLDERS / SORT_DEFECTS，
    // 驗證 Control 端送命令 + 解析回應 + 填 DataGrid + log（不需 GPU/真 IP）。
    // 相機陣列總覽：假 Grab server 回 LIST_CAMERAS 多台（bound + unbound）→ 驗 VM 填表/分群/KPI。
    // 真硬體只有 1 台驗不到分群，正好用假 payload 補。離線群維持空（無 config 映射，不假造離線台 = #21）。
    private static async Task<int> CameraTest()
    {
        var listener = new System.Net.Sockets.TcpListener(System.Net.IPAddress.Loopback, 0);
        listener.Start();
        int port = ((System.Net.IPEndPoint)listener.LocalEndpoint).Port;
        var serverTask = Task.Run(async () =>
        {
            using var cli = await listener.AcceptTcpClientAsync();
            using var ns = cli.GetStream();
            var rd = new System.IO.StreamReader(ns, System.Text.Encoding.UTF8);
            while (await rd.ReadLineAsync() is { } line && line.Length > 0)
            {
                var req = System.Text.Json.Nodes.JsonNode.Parse(line)!;
                var cmd = req["cmd"]!.GetValue<string>();
                var seq = (int?)req["seq"] ?? 0;
                string resp;
                if (cmd == "LIST_CAMERAS")
                    // cam0：bound=true → 綁到 CCD00（example 拓樸有此槽）
                    // cam1：**persistent=true 但 bound=false** —— 這是語意衝突的關鍵回歸守門：
                    //       舊版用 persistent 推斷「已綁定」會誤判成已綁；正確答案是「待綁定」。
                    resp = $"{{\"seq\":{seq},\"status\":\"OK\",\"cameras\":[" +
                           "{\"cam_id\":0,\"mac\":\"00:30:53:2A:0B:03\",\"model\":\"raL8192-12gm\",\"serial\":\"25445953\",\"ip\":\"192.168.5.10\",\"online\":true,\"persistent\":true,\"ip_config\":\"Persistent\",\"device_class\":\"BaslerGigE\",\"ccd_id\":\"CCD00\",\"bound\":true}," +
                           "{\"cam_id\":1,\"mac\":\"00:30:53:2B:12:10\",\"model\":\"raL8192-12gm\",\"serial\":\"25445999\",\"ip\":\"192.168.5.11\",\"online\":true,\"persistent\":true,\"ip_config\":\"Persistent\",\"device_class\":\"BaslerGigE\",\"ccd_id\":\"\",\"bound\":false}]}";
                else resp = $"{{\"seq\":{seq},\"status\":\"OK\"}}";
                await ns.WriteAsync(System.Text.Encoding.UTF8.GetBytes(resp + "\n"));
                await ns.FlushAsync();
            }
        });

        var svc = AppServices.Build();
        await svc.Connection.Grab.ConnectAsync("127.0.0.1", port);

        var vm = new ViewModels.SystemSettingsViewModel(svc);
        await vm.LoadCamerasCommand.ExecuteAsync(null);

        bool count   = vm.Cameras.Count == 2;
        // 配置 KPI 已改為宣告數(DeclaredSlotCount)，不再 = 偵測數 → 此處只驗偵測類 KPI（runtime）
        bool kpi      = vm.OnlineCount == 2
                        && vm.BoundCount == 1 && vm.UnboundCount == 1 && vm.OfflineCount == 0;
        bool grouping = vm.BoundCameras.Count == 1 && vm.BoundCameras[0].CamId == 0
                        && vm.UnboundCameras.Count == 1 && vm.UnboundCameras[0].CamId == 1
                        && vm.OfflineCameras.Count == 0;
        bool selected = vm.SelectedCamera is { CamId: 0 } && vm.HasSelection;
        bool fields   = vm.Cameras[1].Mac == "00:30:53:2B:12:10" && vm.Cameras[1].StatusLabel == "待綁定";
        // 新欄位解析（舊版 grab 不回時預設 ""/false，見 GrabClient）
        bool newFields = vm.Cameras[0].Bound && vm.Cameras[0].CcdId == "CCD00"
                         && !vm.Cameras[1].Bound && vm.Cameras[1].CcdId == "";
        // ★ 語意衝突回歸守門：cam1 persistent=true 但 bound=false → 必須是「待綁定」。
        //   舊版（用 persistent 推斷）會答「已綁定」，此斷言即防止回退。
        bool semantics = vm.Cameras[1].Persistent && !vm.Cameras[1].Bound
                         && vm.Cameras[1].Status == Models.CamStatusKind.Unbound;

        Console.WriteLine($"  列舉 2 台: {(count ? "PASS" : "FAIL")}");
        Console.WriteLine($"  KPI(偵測) 上線=2 已綁定=1 待綁定=1 離線=0: {(kpi ? "PASS" : "FAIL")} " +
            $"(實得 on={vm.OnlineCount} b={vm.BoundCount} u={vm.UnboundCount} off={vm.OfflineCount})");
        Console.WriteLine($"  分群 bound[CCD00]/unbound[CCD01]/offline[空]: {(grouping ? "PASS" : "FAIL")}");
        Console.WriteLine($"  預選第一台 + HasSelection: {(selected ? "PASS" : "FAIL")}");
        Console.WriteLine($"  欄位解析 (MAC/狀態標籤): {(fields ? "PASS" : "FAIL")}");
        Console.WriteLine($"  新欄位 ccd_id/bound 解析: {(newFields ? "PASS" : "FAIL")} (cam0 bound={vm.Cameras[0].Bound} ccd={vm.Cameras[0].CcdId})");
        Console.WriteLine($"  ★語意守門 persistent=true 但 bound=false → 待綁定: {(semantics ? "PASS" : "FAIL")} (實得 {vm.Cameras[1].StatusLabel})");

        svc.Connection.Grab.Disconnect();
        listener.Stop();
        bool ok = count && kpi && grouping && selected && fields && newFields && semantics;
        Console.WriteLine(ok ? "✓ 相機總覽：LIST_CAMERAS 解析(含 ccd_id/bound) + 分群 + KPI + 綁定語意不回退"
                             : "✗ 不符");
        return ok ? 0 : 1;
    }

    // ---- 8-way 速度確認：GET_CAM_NODES 帶 cam_id 路由 + line_rate_set/resulting 解析 + 門檻判定 ----
    // 假 grab server 回兩台「真實發生過」的分歧：cam0=12,000Hz（符合 96mm/s÷8µm/line 產線預期）、
    // cam1=11,001.1Hz（UserSet 鎖死的歷史值）。驗：① 依 cam_id 查到各自的值（非靜默回第一台）；
    // ② IsLineRateOk 能分辨兩者（cam0 OK、cam1 超出 2% 容許誤差 → 非 OK）。
    private static async Task<int> SpeedTest()
    {
        var listener = new System.Net.Sockets.TcpListener(System.Net.IPAddress.Loopback, 0);
        listener.Start();
        int port = ((System.Net.IPEndPoint)listener.LocalEndpoint).Port;
        _ = Task.Run(async () =>
        {
            using var cli = await listener.AcceptTcpClientAsync();
            using var ns = cli.GetStream();
            var rd = new System.IO.StreamReader(ns, System.Text.Encoding.UTF8);
            while (await rd.ReadLineAsync() is { } line && line.Length > 0)
            {
                var req = System.Text.Json.Nodes.JsonNode.Parse(line)!;
                var seq = (int?)req["seq"] ?? 0;
                string resp;
                if (req["cmd"]!.GetValue<string>() == "GET_CAM_NODES")
                {
                    int camId = req["params"]?["cam_id"]?.GetValue<int>() ?? 0;
                    double lineRate = camId == 1 ? 11001.1 : 12000.0;
                    resp = $"{{\"seq\":{seq},\"status\":\"OK\",\"cam_id\":{camId},\"nodes\":{{" +
                           "\"pixel_format\":\"Mono8\",\"exposure_auto\":\"Off\",\"gain_auto\":\"Off\"," +
                           "\"trigger_mode\":\"Off\",\"trigger_selector\":\"LineStart\",\"trigger_source\":\"Line3\"," +
                           "\"width\":8192,\"height\":2500,\"packet_size\":9000,\"scpd\":0," +
                           $"\"line_rate_set\":{lineRate},\"line_rate_resulting\":12195.122}}}}";
                }
                else resp = $"{{\"seq\":{seq},\"status\":\"OK\"}}";
                await ns.WriteAsync(System.Text.Encoding.UTF8.GetBytes(resp + "\n"));
                await ns.FlushAsync();
            }
        });

        var svc = AppServices.Build();
        await svc.Connection.Grab.ConnectAsync("127.0.0.1", port);

        var n0 = await svc.Connection.Grab.GetCamNodesAsync(0);
        var n1 = await svc.Connection.Grab.GetCamNodesAsync(1);
        bool routed = n0 is { LineRateSet: 12000.0 } && n1 is { LineRateSet: 11001.1 }
                      && n0.LineRateResulting == 12195.122 && n1.LineRateResulting == 12195.122;

        bool ok0 = await svc.Connection.Grab.CheckLineRateAsync(0, expectedHz: 12000) == true;
        bool ok1 = await svc.Connection.Grab.CheckLineRateAsync(1, expectedHz: 12000) == false;

        Console.WriteLine($"  依 cam_id 查到各自行速率（非靜默回第一台）: {(routed ? "PASS" : "FAIL")} " +
            $"(cam0={n0?.LineRateSet} cam1={n1?.LineRateSet})");
        Console.WriteLine($"  cam0=12,000Hz 符合產線預期 → OK: {(ok0 ? "PASS" : "FAIL")}");
        Console.WriteLine($"  cam1=11,001.1Hz 偏離 11% → 非 OK（抓到歷史分歧）: {(ok1 ? "PASS" : "FAIL")}");

        svc.Connection.Grab.Disconnect();
        listener.Stop();
        bool okAll = routed && ok0 && ok1;
        Console.WriteLine(okAll ? "✓ 8-way 速度確認：逐台查行速率 + 門檻判定"
                                 : "✗ 不符");
        return okAll ? 0 : 1;
    }

    // ---- 塊1：多 CCD 陣列「宣告」拓樸 + 與「偵測相機」分開（約束②不假 merge）----
    // 餵 fixture topology（部分 expected_mac null/部分有值）+ 假 LIST_CAMERAS（1 台）→ 驗：
    //  ① 槽載入 + 依 compute_unit 分群；② 全部「已宣告·未綁」無人線上；③ 列舉相機獨立、未 merge 進槽。
    private static async Task<int> TopologyTest()
    {
        var json = """
        { "ccd_total_count": 3,
          "compute_units": [ {"id":"Spark1","node":"IpOffline","role":"aoi"}, {"id":"Spark2","node":"IpOnline","role":"ai"} ],
          "slots": [
            {"ccd_id":"CCD00","compute_unit":"Spark1","expected_mac":null,"recipe_partition":"IP0"},
            {"ccd_id":"CCD01","compute_unit":"Spark1","expected_mac":"00:30:53:2A:0B:03","recipe_partition":"IP1"},
            {"ccd_id":"CCD02","compute_unit":"Spark2","expected_mac":null,"recipe_partition":"IP2"} ] }
        """;
        var topo = Models.ArrayTopologyModel.Parse(json);
        bool load = topo.CcdTotalCount == 3 && topo.Slots.Count == 3 && topo.ComputeUnits.Count == 2;
        // 約束①：ccd_id(UI) 與 recipe_partition(儲存鍵) 並存解耦；expected_mac 可 null=TBD
        bool keys = topo.Slots[0].CcdId == "CCD00" && topo.Slots[0].RecipePartition == "IP0"
                    && topo.Slots[0].ExpectedMac is null && topo.Slots[0].ExpectedMacDisplay == "TBD"
                    && topo.Slots[1].ExpectedMac == "00:30:53:2A:0B:03";

        var svc = AppServices.Build();
        var vm = new ViewModels.SystemSettingsViewModel(svc);
        // 案①：建構即載入機台 array_topology.example.json(37 槽) + 尚未列舉相機
        //      → 配置(=DeclaredSlotCount)=37；偵測類 KPI 連線/已綁/待綁/離線 全 0。
        int declaredAtBoot = vm.DeclaredSlotCount;   // 建構載入 example.json 的宣告數（期望 37）
        bool kpiCase1 = declaredAtBoot == 37
                        && vm.OnlineCount == 0 && vm.BoundCount == 0 && vm.UnboundCount == 0 && vm.OfflineCount == 0;
        vm.ApplyTopology(topo);
        var g1 = vm.ComputeUnits.FirstOrDefault(g => g.Unit.Id == "Spark1");
        var g2 = vm.ComputeUnits.FirstOrDefault(g => g.Unit.Id == "Spark2");
        bool group = vm.ComputeUnits.Count == 2 && vm.DeclaredSlotCount == 3
                     && g1 is { } && g1.Slots.Count == 2 && g2 is { } && g2.Slots.Count == 1;
        // 約束②：尚未列舉相機 → 不得有任何槽被標成「就位」。
        // 注意 fixture 的 CCD01 有 expected_mac 卻沒相機 → 正確判為「離線(該就位卻沒出現)」，
        // 這**不是**線上，仍符合「未綁不標線上」；CCD00/CCD02 無 expected_mac → 「已宣告·未綁」。
        bool noOnline = vm.ComputeUnits.SelectMany(g => g.Slots)
                          .All(s => s.Kind is ViewModels.SlotBindKind.Declared or ViewModels.SlotBindKind.Offline)
                        && vm.ComputeUnits.SelectMany(g => g.Slots).Count(s => s.Kind == ViewModels.SlotBindKind.Offline) == 1;

        // 假 LIST_CAMERAS：**舊版 grab 格式（不含 ccd_id/bound）** → 向後相容案例：
        // 應退回今日行為（全部未綁、不崩），不可因缺欄位拋例外。
        var listener = new System.Net.Sockets.TcpListener(System.Net.IPAddress.Loopback, 0);
        listener.Start();
        int port = ((System.Net.IPEndPoint)listener.LocalEndpoint).Port;
        var serverTask = Task.Run(async () =>
        {
            using var cli = await listener.AcceptTcpClientAsync();
            using var ns = cli.GetStream();
            var rd = new System.IO.StreamReader(ns, System.Text.Encoding.UTF8);
            while (await rd.ReadLineAsync() is { } line && line.Length > 0)
            {
                var req = System.Text.Json.Nodes.JsonNode.Parse(line)!;
                var seq = (int?)req["seq"] ?? 0;
                string resp = req["cmd"]!.GetValue<string>() == "LIST_CAMERAS"
                    ? $"{{\"seq\":{seq},\"status\":\"OK\",\"cameras\":[{{\"cam_id\":0,\"mac\":\"00:30:53:2B:12:10\",\"model\":\"raL8192-12gm\",\"serial\":\"X\",\"ip\":\"169.254.20.5\",\"online\":true,\"persistent\":false,\"ip_config\":\"AutoIP\",\"device_class\":\"BaslerGigE\"}}]}}"
                    : $"{{\"seq\":{seq},\"status\":\"OK\"}}";
                await ns.WriteAsync(System.Text.Encoding.UTF8.GetBytes(resp + "\n"));
                await ns.FlushAsync();
            }
        });
        await svc.Connection.Grab.ConnectAsync("127.0.0.1", port);
        await vm.LoadCamerasCommand.ExecuteAsync(null);

        bool detectedSeparate = vm.Cameras.Count == 1                                  // 偵測側有 1 台
            && vm.ComputeUnits.SelectMany(g => g.Slots).Count() == 3                    // 宣告槽數不因列舉而變
            && vm.ComputeUnits.SelectMany(g => g.Slots).All(s => s.Camera is null)      // 舊格式無 bound → 沒有任何槽被填
            && vm.Cameras[0].Bound == false && vm.Cameras[0].CcdId == "";               // 缺欄位 → 預設未綁（不崩）
        // 案②：fixture 3 槽 + 假列舉 1 台(unbound) → 配置=宣告數3；偵測類 KPI 反映該 1 台(連線1/待綁1/已綁0/離線0)。
        bool kpiCase2 = vm.DeclaredSlotCount == 3
                        && vm.OnlineCount == 1 && vm.UnboundCount == 1 && vm.BoundCount == 0
                        && vm.OfflineCount == 1;   // CCD01 有 expected_mac 卻沒相機 = 該就位沒出現
        // 快照 phase A/B 的實得值（後面還會換拓樸+換相機，直接印 vm.* 會是 phase C 的值）
        var snapA = $"配置={vm.DeclaredSlotCount} on={vm.OnlineCount} b={vm.BoundCount} u={vm.UnboundCount} off={vm.OfflineCount}";
        var snapGroup = $"units={vm.ComputeUnits.Count} declared={vm.DeclaredSlotCount}";
        int snapCams = vm.Cameras.Count;

        // ── 塊2：運算單元卡三項 ──
        var sp1 = vm.ComputeUnits.First(g => g.Unit.Id == "Spark1");
        var sp2 = vm.ComputeUnits.First(g => g.Unit.Id == "Spark2");
        // (a) 處理 N(真) = 槽數
        bool procN = sp1.SlotCount == 2 && sp2.SlotCount == 1;
        // (b) 負載%(估算) = 公式算出值（非寫死；用同公式獨立重算比對）+ LoadText 標「估算」+ tooltip 寫投影
        // 2026-12-05：即時負載 = N × 11.6 ms ÷ 每張週期（40 mm ÷ 102 mm/s = 392.16 ms）；舊公式 N×30×7.4/30000 低報 ~4 倍
        double periodMs = 40.0 / 102.0 * 1000;
        int expect1 = (int)System.Math.Round(sp1.SlotCount * 11.6 / periodMs * 100);
        int expect2 = (int)System.Math.Round(sp2.SlotCount * 11.6 / periodMs * 100);
        bool loadCalc = sp1.EstLoadPct == expect1 && sp2.EstLoadPct == expect2
                        && sp1.EstMarginPct == 100 - expect1
                        && sp1.LoadText.Contains("估算") && sp1.LoadDetail.Contains("非即時量測");
        // (b2) 逐台實測優先（與裝機設定 ② SetupPlanner 同源）：第一台填 20 ms → 每批 = 20 + 其餘×預設
        {
            // 拓樸槽可能是 CCD00（無對應 Camera n，走預設）→ 挑第一個對得到裝機槽的
            string first = ""; CameraSlot? cam = null;
            foreach (var sb in sp1.Slots)
            {
                var d = new string(sb.CcdId.Where(char.IsDigit).ToArray());
                if (int.TryParse(d, out var n) && sp1.Setup.Slot(n) is { } c) { first = sb.CcdId; cam = c; break; }
            }
            if (cam is not null)
            {
                double old = cam.MsPerFrame; cam.MsPerFrame = 20;
                double want = 20 + (sp1.SlotCount - 1) * sp1.Setup.DefaultMsPerFrame;
                loadCalc &= System.Math.Abs(sp1.EstBatchMs - want) < 1e-6;
                Console.WriteLine($"  塊2-b2 逐台實測優先: batch={sp1.EstBatchMs} 期望={want} ({first})");
                cam.MsPerFrame = old;
            }
            else { loadCalc = false; Console.WriteLine($"  塊2-b2 找不到 {first} 的裝機槽"); }
        }
        // (c) 連線(真)：ApplyTopology 後（home IP 未連）兩單元皆 false（不假綠）
        bool connDefault = !sp1.IsConnected && !sp2.IsConnected;
        // 連線規則（純函式，deterministic，不依賴 heartbeat）：active node 連上才綠、非 active 仍灰、未連皆灰
        bool connRule = ViewModels.ComputeUnitGroup.UnitConnected("IpOffline", "IpOffline", true)
                        && !ViewModels.ComputeUnitGroup.UnitConnected("IpOnline", "IpOffline", true)
                        && !ViewModels.ComputeUnitGroup.UnitConnected("IpOffline", "IpOffline", false);

        svc.Connection.Grab.Disconnect();
        listener.Stop();

        // ══ Gap #21：宣告槽 × 偵測相機的真實 join（grab 回 bound/ccd_id 後才可能）══
        // 新拓樸涵蓋四種槽狀態，一次驗完：
        //   CCD10 expected_mac=null  + 有相機綁到        → 已綁定·就位
        //   CCD11 expected_mac 相符   + 有相機綁到        → 已綁定·就位（且 MAC 以**非正規化格式**填，驗正規化）
        //   CCD12 expected_mac 不符   + 有相機綁到        → ⚠ MAC 不符（插錯槽位）
        //   CCD13 expected_mac 有值   + 沒有相機          → 離線（該就位卻沒出現）
        //   CCD14 expected_mac=null  + 沒有相機          → 已宣告·未綁（**不算離線**，開發期不吵）
        // 另有一台 bound=false 的相機 → 絕不可被指派到任何槽（約束②底線）。
        var json2 = """
        { "ccd_total_count": 5,
          "compute_units": [ {"id":"Spark1","node":"IpOffline","role":"aoi"} ],
          "slots": [
            {"ccd_id":"CCD10","compute_unit":"Spark1","expected_mac":null,"recipe_partition":"IP10"},
            {"ccd_id":"CCD11","compute_unit":"Spark1","expected_mac":"003053 2a-0b11","recipe_partition":"IP11"},
            {"ccd_id":"CCD12","compute_unit":"Spark1","expected_mac":"00:30:53:AA:AA:AA","recipe_partition":"IP12"},
            {"ccd_id":"CCD13","compute_unit":"Spark1","expected_mac":"00:30:53:BB:BB:BB","recipe_partition":"IP13"},
            {"ccd_id":"CCD14","compute_unit":"Spark1","expected_mac":null,"recipe_partition":"IP14"} ] }
        """;
        vm.ApplyTopology(Models.ArrayTopologyModel.Parse(json2));

        var l2 = new System.Net.Sockets.TcpListener(System.Net.IPAddress.Loopback, 0);
        l2.Start();
        int port2 = ((System.Net.IPEndPoint)l2.LocalEndpoint).Port;
        _ = Task.Run(async () =>
        {
            using var cli = await l2.AcceptTcpClientAsync();
            using var ns = cli.GetStream();
            var rd = new System.IO.StreamReader(ns, System.Text.Encoding.UTF8);
            // CCD11 的相機 MAC 用標準冒號格式，拓樸用 "003053 2a-0b11" → 必須被正規化視為同一台
            const string cams =
                "[{\"cam_id\":0,\"mac\":\"00:30:53:2A:0B:10\",\"model\":\"raL8192-12gm\",\"serial\":\"S10\",\"ip\":\"192.168.5.10\",\"online\":true,\"persistent\":true,\"ip_config\":\"Persistent\",\"device_class\":\"BaslerGigE\",\"ccd_id\":\"CCD10\",\"bound\":true}," +
                "{\"cam_id\":1,\"mac\":\"00:30:53:2A:0B:11\",\"model\":\"raL8192-12gm\",\"serial\":\"S11\",\"ip\":\"192.168.5.11\",\"online\":true,\"persistent\":true,\"ip_config\":\"Persistent\",\"device_class\":\"BaslerGigE\",\"ccd_id\":\"CCD11\",\"bound\":true}," +
                "{\"cam_id\":2,\"mac\":\"00:30:53:CC:CC:CC\",\"model\":\"raL4096-24gm\",\"serial\":\"S12\",\"ip\":\"192.168.5.12\",\"online\":true,\"persistent\":true,\"ip_config\":\"Persistent\",\"device_class\":\"BaslerGigE\",\"ccd_id\":\"CCD12\",\"bound\":true}," +
                "{\"cam_id\":9,\"mac\":\"00:30:53:FF:FF:FF\",\"model\":\"raL4096-24gm\",\"serial\":\"S99\",\"ip\":\"169.254.9.9\",\"online\":true,\"persistent\":false,\"ip_config\":\"AutoIP\",\"device_class\":\"BaslerGigE\",\"ccd_id\":\"\",\"bound\":false}]";
            while (await rd.ReadLineAsync() is { } line && line.Length > 0)
            {
                var req = System.Text.Json.Nodes.JsonNode.Parse(line)!;
                var seq = (int?)req["seq"] ?? 0;
                string resp = req["cmd"]!.GetValue<string>() == "LIST_CAMERAS"
                    ? $"{{\"seq\":{seq},\"status\":\"OK\",\"cameras\":{cams}}}"
                    : $"{{\"seq\":{seq},\"status\":\"OK\"}}";
                await ns.WriteAsync(System.Text.Encoding.UTF8.GetBytes(resp + "\n"));
                await ns.FlushAsync();
            }
        });
        await svc.Connection.Grab.ConnectAsync("127.0.0.1", port2);
        await vm.LoadCamerasCommand.ExecuteAsync(null);

        var slots2 = vm.ComputeUnits.SelectMany(g => g.Slots).ToDictionary(s => s.CcdId);
        bool bindJoin     = slots2["CCD10"].Kind == ViewModels.SlotBindKind.Bound
                            && slots2["CCD10"].Camera?.Serial == "S10";
        bool bindMacNorm  = slots2["CCD11"].Kind == ViewModels.SlotBindKind.Bound;   // 格式不同但同一台
        bool bindMismatch = slots2["CCD12"].Kind == ViewModels.SlotBindKind.MacMismatch;
        bool bindOffline  = slots2["CCD13"].Kind == ViewModels.SlotBindKind.Offline;
        bool bindDeclared = slots2["CCD14"].Kind == ViewModels.SlotBindKind.Declared;  // null mac 無相機 ≠ 離線
        // 約束②底線：bound=false 的相機不得出現在任何槽
        bool unboundNotAssigned = slots2.Values.All(s => s.Camera?.Serial != "S99");
        // KPI：已綁定=有相機的槽數(3，含 MAC 不符仍算就位) / 待綁定=未綁相機數(1) / 離線=該就位沒出現(1)
        bool kpiJoin = vm.BoundCount == 3 && vm.UnboundCount == 1 && vm.OfflineCount == 1
                       && vm.DeclaredSlotCount == 5 && vm.OnlineCount == 4;
        bool warnText = vm.BindingWarning.Contains("CCD12");   // 告警要指出是哪個槽

        svc.Connection.Grab.Disconnect();
        l2.Stop();

        bool join = bindJoin && bindMacNorm && bindMismatch && bindOffline && bindDeclared
                    && unboundNotAssigned && kpiJoin && warnText;
        // 快照 phase C 實得值（下面的綁定動作測試會再換相機清單，直接印 vm.* 會是之後的狀態）
        var snapWarn = vm.BindingWarning;
        var snapKpiC = $"b={vm.BoundCount} u={vm.UnboundCount} off={vm.OfflineCount} d={vm.DeclaredSlotCount} on={vm.OnlineCount}";

        // ══ Gap #21 綁定動作（SET_CAM_MAP）：Control 送**完整**映射表 ══
        // 假 Grab 記下收到的 entries；先驗「拒絕搶槽」，再驗正常綁定送出的內容正確。
        var l3 = new System.Net.Sockets.TcpListener(System.Net.IPAddress.Loopback, 0);
        l3.Start();
        int port3 = ((System.Net.IPEndPoint)l3.LocalEndpoint).Port;
        System.Text.Json.Nodes.JsonNode? lastMap = null;
        _ = Task.Run(async () =>
        {
            using var cli = await l3.AcceptTcpClientAsync();
            using var ns = cli.GetStream();
            var rd = new System.IO.StreamReader(ns, System.Text.Encoding.UTF8);
            const string cams =
                "[{\"cam_id\":0,\"mac\":\"00:30:53:2A:0B:10\",\"model\":\"raL8192-12gm\",\"serial\":\"S10\",\"ip\":\"192.168.5.10\",\"online\":true,\"persistent\":true,\"ip_config\":\"Persistent\",\"device_class\":\"BaslerGigE\",\"ccd_id\":\"CCD10\",\"bound\":true}," +
                "{\"cam_id\":9,\"mac\":\"00:30:53:FF:FF:FF\",\"model\":\"raL4096-24gm\",\"serial\":\"S99\",\"ip\":\"169.254.9.9\",\"online\":true,\"persistent\":false,\"ip_config\":\"AutoIP\",\"device_class\":\"BaslerGigE\",\"ccd_id\":\"\",\"bound\":false}]";
            while (await rd.ReadLineAsync() is { } line && line.Length > 0)
            {
                var req = System.Text.Json.Nodes.JsonNode.Parse(line)!;
                var seq = (int?)req["seq"] ?? 0;
                var c = req["cmd"]!.GetValue<string>();
                string resp;
                if (c == "LIST_CAMERAS") resp = $"{{\"seq\":{seq},\"status\":\"OK\",\"cameras\":{cams}}}";
                else if (c == "SET_CAM_MAP")
                {
                    lastMap = req["params"]?["entries"];
                    resp = $"{{\"seq\":{seq},\"status\":\"OK\",\"written\":{lastMap?.AsArray().Count ?? 0},\"path\":\"/tmp/cam_map.json\"}}";
                }
                else resp = $"{{\"seq\":{seq},\"status\":\"OK\"}}";
                await ns.WriteAsync(System.Text.Encoding.UTF8.GetBytes(resp + "\n"));
                await ns.FlushAsync();
            }
        });
        await svc.Connection.Grab.ConnectAsync("127.0.0.1", port3);
        await vm.LoadCamerasCommand.ExecuteAsync(null);

        // ① 拒絕搶槽：把「未綁的 S99」綁到已被 S10 佔用的 CCD10 → 必須擋下且不送出命令
        vm.SelectCameraCommand.Execute(vm.Cameras.First(c => c.Serial == "S99"));
        vm.SelectSlotCommand.Execute(vm.ComputeUnits.SelectMany(g => g.Slots).First(x => x.CcdId == "CCD10"));
        lastMap = null;
        await vm.BindSelectedCommand.ExecuteAsync(null);
        bool refuseSteal = lastMap is null && vm.BindActionStatus.Contains("已綁");

        // ② 正常綁定：S99 → CCD14（空槽）。送出的完整表須含「原本的 S10」+「新的 S99」
        vm.SelectSlotCommand.Execute(vm.ComputeUnits.SelectMany(g => g.Slots).First(x => x.CcdId == "CCD14"));
        lastMap = null;
        await vm.BindSelectedCommand.ExecuteAsync(null);
        var sent = lastMap?.AsArray();
        bool bindSent = sent is { Count: 2 }
            && sent.Any(e => e!["mac"]!.GetValue<string>() == "00:30:53:2A:0B:10"
                             && e["ccd_id"]!.GetValue<string>() == "CCD10")
            && sent.Any(e => e!["mac"]!.GetValue<string>() == "00:30:53:FF:FF:FF"
                             && e["ccd_id"]!.GetValue<string>() == "CCD14"
                             && e["cam_id"]!.GetValue<int>() == 4);   // CCD14 在 5 槽 fixture 的索引 = 4

        svc.Connection.Grab.Disconnect();
        l3.Stop();
        bool bindAct = refuseSteal && bindSent;

        Console.WriteLine($"  ① 載入 3 槽/2 運算單元 + 欄位(ccd_id/recipe_partition/expected_mac): {(load && keys ? "PASS" : "FAIL")}");
        Console.WriteLine($"  ② 依 compute_unit 分群 Spark1[2]/Spark2[1] + DeclaredSlotCount=3: {(group ? "PASS" : "FAIL")} (實得 {snapGroup})");
        Console.WriteLine($"  ③ 未列舉前無槽標「就位」(CCD01 有 expected_mac→離線, 其餘未綁): {(noOnline ? "PASS" : "FAIL")}");
        Console.WriteLine($"  ④ 舊版 grab 格式(無 ccd_id/bound)相容：{snapCams} 台皆未綁、不填任何槽: {(detectedSeparate ? "PASS" : "FAIL")}");
        Console.WriteLine($"  KPI案① 37槽+0列舉 → 配置=37 偵測KPI全0: {(kpiCase1 ? "PASS" : "FAIL")} (實得 配置={declaredAtBoot} 偵測 on/b/u/off=0)");
        Console.WriteLine($"  KPI案② 3宣告槽+舊格式1台 → 配置=3 連線=1 待綁=1 已綁=0 離線=1(CCD01該在沒在): {(kpiCase2 ? "PASS" : "FAIL")} " +
            $"(實得 {snapA})");
        Console.WriteLine($"  塊2-a 處理 N(真)=槽數 Spark1=2/Spark2=1: {(procN ? "PASS" : "FAIL")} (實得 {sp1.SlotCount}/{sp2.SlotCount})");
        Console.WriteLine($"  塊2-b 負載%(估算,公式非寫死)+標旗標: {(loadCalc ? "PASS" : "FAIL")} (Spark1 EstLoadPct={sp1.EstLoadPct} 期望={expect1}; LoadText=\"{sp1.LoadText}\")");
        Console.WriteLine($"  塊2-c 連線(真): 預設未連不假綠={connDefault} + 規則(active才綠/非active灰/未連灰)={connRule}: {(connDefault && connRule ? "PASS" : "FAIL")}");
        Console.WriteLine($"  #21-a join：CCD10 綁到 S10={bindJoin} · CCD11 MAC 正規化視為同台={bindMacNorm}: {(bindJoin && bindMacNorm ? "PASS" : "FAIL")}");
        Console.WriteLine($"  #21-b MAC 不符(插錯槽位) CCD12 標告警: {(bindMismatch && warnText ? "PASS" : "FAIL")} (警語=\"{snapWarn}\")");
        Console.WriteLine($"  #21-c 離線=該就位卻沒出現 CCD13={bindOffline} · null-mac 無相機 CCD14 不算離線={bindDeclared}: {(bindOffline && bindDeclared ? "PASS" : "FAIL")}");
        Console.WriteLine($"  #21-d 未綁相機(S99)不得指派任何槽: {(unboundNotAssigned ? "PASS" : "FAIL")}");
        Console.WriteLine($"  #21-e KPI 已綁3(槽)/待綁1(相機)/離線1(槽)/宣告5/連線4: {(kpiJoin ? "PASS" : "FAIL")} " +
            $"(實得 {snapKpiC})");
        bool block2 = procN && loadCalc && connDefault && connRule;
        Console.WriteLine($"  #21-f 綁定動作：拒絕搶已佔用的槽={refuseSteal} · 送出完整表(舊綁+新綁,cam_id=槽索引)={bindSent}: {(bindAct ? "PASS" : "FAIL")}");
        bool ok = load && keys && group && noOnline && detectedSeparate && kpiCase1 && kpiCase2 && block2 && join && bindAct;
        Console.WriteLine(ok ? "✓ 塊1+2 + Gap#21 綁定：拓樸/分群/舊格式相容不假merge + 處理N真/負載估算/連線真 + join四態/MAC正規化/插錯槽告警/未綁不指派"
                             : "✗ 不符");
        return ok ? 0 : 1;
    }

    // ---- 塊3-子塊1：單 CCD 設定整合頁（A 版薄殼）----
    // 驗：① VM 組合既有 Step1ViewModel + ZoneParamEditorViewModel 實例（非重做）
    //     ② 進頁前 HasSlot=false ③ LoadSlot 設對 RecipeStore.SelectedIp=recipe_partition(IP0 儲存鍵,約束①)
    //     ④ header 顯 ccd_id(CCD05)+運算單元。不動偵測 section（不在此測 SystemSettings）。
    private static int SingleCcdTest()
    {
        var svc = AppServices.Build();
        var vm = new ViewModels.SingleCcdSetupViewModel(svc);

        bool composed   = !ReferenceEquals(vm.Step1, null) && !ReferenceEquals(vm.ZoneEditor, null);  // 組合既有 VM 實例（ReferenceEquals 不污染 null 流分析）
        bool beforeSlot = !vm.HasSlot;

        var slot = new Models.CcdSlotModel { CcdId = "CCD05", ComputeUnit = "Spark1", RecipePartition = "IP5" };
        vm.LoadSlot(slot);
        bool ipSet     = svc.RecipeStore.SelectedIp == "IP5";                         // 儲存鍵走 recipe_partition
        bool headerCcd = vm.HeaderText.Contains("CCD05") && vm.HeaderText.Contains("Spark1") && vm.HasSlot;

        // ⑤ 3c：影像「編選中 ROI」的連動基礎 — RoiImageView.EditZone 綁 ZoneEditor.EditZone(=選中 ROI 的 Zone)；
        //    AllZones 綁 Store.Recipe.DetectRoiList(畫全部 ROI)。選不同 ROI → EditZone 跟著換(SelectRoi 機制)。
        var ze = vm.ZoneEditor!;
        bool roiLink = ze.Rois.Count >= 1
                       && ReferenceEquals(ze.EditZone, ze.Rois[0].Zone)
                       && ReferenceEquals(svc.RecipeStore.Recipe.DetectRoiList, ze.Store.Recipe.DetectRoiList);

        Console.WriteLine($"  ① 組合既有 Step1/ZoneEditor 實例(非重做): {(composed ? "PASS" : "FAIL")}");
        Console.WriteLine($"  ② 進頁前 HasSlot=false: {(beforeSlot ? "PASS" : "FAIL")}");
        Console.WriteLine($"  ③ LoadSlot → SelectedIp=IP5(儲存鍵,不改名): {(ipSet ? "PASS" : "FAIL")} (實得 {svc.RecipeStore.SelectedIp})");
        Console.WriteLine($"  ④ header 顯 ccd_id+運算單元(CCD05/Spark1): {(headerCcd ? "PASS" : "FAIL")} (\"{vm.HeaderText}\")");
        Console.WriteLine($"  ⑤ EditZone=選中 ROI + AllZones=DetectRoiList(影像編選中 ROI): {(roiLink ? "PASS" : "FAIL")} (Rois={ze.Rois.Count})");
        bool ok = composed && beforeSlot && ipSet && headerCcd && roiLink;
        Console.WriteLine(ok ? "✓ 子塊1：整合頁 VM 組合既有實例 + LoadSlot 設對儲存鍵(IP) + header 顯 CCD 名(約束①不改名)"
                             : "✗ 不符");
        return ok ? 0 : 1;
    }

    // ---- 上位機 CF_/8787 接線 + 回呼 + 交握（in-process，L2 護欄）----
    // 假上位機 client 連自起的 UpstreamServer（接線 UpstreamWiring）；OnLoadRecipe/OnGetResult 接到「假 IP server」；
    // align/grab 刻意不綁 → 驗：LoadRecipe 接通(OK)、GetResult 回 path+count、CHECK/SET_ALIGN 回誠實失敗(ERR 非假 OK)、連線燈轉綠。
    // ---- 節點代理（商業化階段 2）：對 appsettings Agents 的**真實**代理做唯讀檢查（L3）----
    // STATUS（含服務清單/版本/校時）、LOGS、DIAG（tar.gz base64 可解）、白名單擋非法服務。不重啟任何東西。
    // ── 自動調整頁（2026-12-04）：假節點代理 ×2 + 假 IP，走 開始 → 進度 → 結果 → 檢查修正 → 套用 → LOAD_RECIPE 帶 cam_recipes → 還原
    private static async Task<int> AutotuneTest()
    {
        int fail = 0;
        void Check(bool ok, string what) { Console.WriteLine($"  {(ok ? "✓" : "✗")} {what}"); if (!ok) fail++; }
        const string xml = "<?xml version=\"1.0\" encoding=\"utf-8\"?>\n<Recipe>\n  <DetectRoiList>\n    <DetectRoi>\n      <StartX>10</StartX>\n" +
                           "      <StartY>20</StartY>\n      <EndX>300</EndX>\n      <EndY>400</EndY>\n      <DarkThreshold>0.9</DarkThreshold>\n" +
                           "      <BrightThreshold>1.1</BrightThreshold>\n    </DetectRoi>\n  </DetectRoiList>\n  <DetectIoiList />\n</Recipe>\n";

        // 重新套用沒重選 Mark：舊配方對位開著 → 沿用舊 M_AlignRoi；新 Mark / 舊的本來就關 → 用新的
        {
            const string oldX = "<Recipe><M_AlignRoi><AlignEnable>true</AlignEnable><ReferX>100</ReferX></M_AlignRoi><DetectRoiList/></Recipe>";
            const string newX = "<Recipe><M_AlignRoi><AlignEnable>false</AlignEnable><ReferX>-1</ReferX></M_AlignRoi><DetectRoiList><DetectRoi/></DetectRoiList></Recipe>";
            var (k1, kept1) = RecipeService.KeepAlignIfDisabled(oldX, newX);
            Check(kept1 && k1.Contains("<AlignEnable>true</AlignEnable>") && k1.Contains("<ReferX>100</ReferX>") && k1.Contains("<DetectRoi/>"),
                  "重新套用沒重選 Mark → 沿用舊對位（晶片設定用新的）");
            var (k2, kept2) = RecipeService.KeepAlignIfDisabled(null, newX);
            Check(!kept2 && k2 == newX, "沒有舊配方 → 用新的");
            var (k3, kept3) = RecipeService.KeepAlignIfDisabled(newX, newX.Replace("false", "true"));
            Check(!kept3 && k3.Contains("<AlignEnable>true</AlignEnable>"), "這輪選了新 Mark（新的開）→ 用新的");
        }

        // 假代理：記錄收到的命令；status 第一次 running、之後完成（附 summary）
        var seen = new System.Collections.Concurrent.ConcurrentQueue<JsonNode>();
        (System.Net.Sockets.TcpListener l, int port) FakeAgent(string name, string[] mine, Dictionary<string, string> st)
        {
            var l = new System.Net.Sockets.TcpListener(System.Net.IPAddress.Loopback, 0);
            l.Start();
            int polls = 0;
            _ = Task.Run(async () =>
            {
                while (true)
                {
                    System.Net.Sockets.TcpClient c;
                    try { c = await l.AcceptTcpClientAsync(); } catch { return; }
                    using var cli = c;
                    using var ns = cli.GetStream();
                    var rd = new System.IO.StreamReader(ns, System.Text.Encoding.UTF8);
                    var line = await rd.ReadLineAsync();
                    if (line is null) continue;
                    var req = JsonNode.Parse(line)!;
                    var p = req["params"]!;
                    p["_node"] = name;
                    seen.Enqueue(p.DeepClone());
                    var act = (string?)p["action"];
                    JsonNode data = act switch
                    {
                        "start" => new JsonObject { ["run_id"] = "20261204_120000", ["running"] = true },
                        "status" when Interlocked.Increment(ref polls) == 1 => new JsonObject
                            { ["run_id"] = "20261204_120000", ["running"] = true, ["elapsed_s"] = 30.0, ["done_ccds"] = new JsonArray() },
                        "status" => new JsonObject
                        {
                            ["run_id"] = "20261204_120000", ["running"] = false, ["elapsed_s"] = 150.0,
                            ["done_ccds"] = new JsonArray(mine.Select(x => (JsonNode)x).ToArray()),
                            ["summary"] = new JsonArray(mine.Select(x => (JsonNode)new JsonObject
                            {
                                ["ccd"] = x, ["status"] = st[x], ["why"] = st[x] == "BYPASS" ? "影像偏暗" : st[x] == "RETRY" ? "點數過多" : "",
                                ["n_chips"] = st[x] == "BYPASS" ? 0 : 2, ["th_median"] = new JsonArray(0.92, 1.11), ["candidates"] = 3, ["fails"] = 1,
                            }).ToArray()),
                        },
                        "detail" => JsonNode.Parse("""
                            {"ccd":"IP02","width":8160,"height":155000,"slice_h":5000,
                             "chips":[{"x0":100,"y0":200,"x1":4000,"y1":70000,"flags":[]},{"x0":4100,"y0":200,"x1":8000,"y1":70000,"flags":["鬆"]}],
                             "ioi":[{"x0":0,"y0":0,"x1":8160,"y1":190}],
                             "th":[{"dark":0.92,"bright":1.10},{"dark":0.69,"bright":1.13}],
                             "curve_dark":[[0.92,[40,500]],[0.80,[10,60]],[0.75,[3,4]],[0.70,[3,3]]],
                             "curve_bright":[[1.10,[5,9]],[1.20,[1,1]]],
                             "candidates":[{"slice":3,"x":500,"y":100,"type":"PointDark"}],
                             "artifacts":[{"slice":0,"x":10,"y":10,"type":"PointBright","why":"seam"}],
                             "artifact_counts":{"seam":1}}
                            """)!,
                        "preview" => new JsonObject { ["scale_x"] = 18.0, ["scale_y"] = 18.0, ["width"] = 4, ["height"] = 4, ["jpg_base64"] = "AAAA" },
                        "recipe" => new JsonObject
                        {
                            ["ccd"] = (string?)p["ccd"], ["edited"] = p["edits"] is not null,
                            ["detect"] = new JsonObject { ["cascade_dark"] = 0.7, ["cascade_bright"] = 1.33, ["edge_fill"] = 1, ["edge_fill_guard"] = 16 },
                            ["xml"] = p["edits"]?["mark"] is { } mk
                                ? xml.Replace("<Recipe>\n", $"<Recipe>\n  <M_AlignRoi>\n    <AlignEnable>true</AlignEnable>\n    <PatternPath>{(string?)mk["pattern"]}</PatternPath>\n" +
                                              $"    <ReferX>{(int?)mk["x"]}</ReferX>\n    <ReferY>{(int?)mk["y"]}</ReferY>\n  </M_AlignRoi>\n")
                                : xml,
                        },
                        "marks" => JsonNode.Parse("""
                            {"ccd":"IP02","warnings":[],"candidates":[
                              {"rank":1,"slice":11,"x":6358,"y":1334,"panel_y":56334,"size":192,"uniq":0.74,"subpix_err":0.36,"passed":true,
                               "kind":"非週期結構","why":"次峰在 (-180, -202)","flags":[],
                               "golden_png_base64":"iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAAAAAA6fptVAAAACklEQVR4nGNgAAAAAgABSK+kcQAAAABJRU5ErkJggg=="},
                              {"rank":2,"slice":11,"x":7470,"y":4222,"panel_y":59222,"size":256,"uniq":0.68,"subpix_err":0.17,"passed":true,
                               "kind":"非週期結構","why":"","flags":[],"golden_png_base64":""}]}
                            """)!,
                        "stop" => new JsonObject { ["running"] = false },
                        "ingest" => new JsonObject { ["glass_dir"] = "/home/x/cfaoi_output/ingest/P00A0B002", ["glass"] = "P00A0B002",
                                                     ["ccds"] = new JsonArray("IP01", "IP02") },
                        _ => new JsonObject(),
                    };
                    var resp = new JsonObject { ["seq"] = (int?)req["seq"] ?? 0, ["status"] = "OK", ["data"] = data };
                    await ns.WriteAsync(System.Text.Encoding.UTF8.GetBytes(resp.ToJsonString() + "\n"));
                }
            });
            return (l, ((System.Net.IPEndPoint)l.LocalEndpoint).Port);
        }
        var st = new Dictionary<string, string> { ["IP01"] = "OK", ["IP02"] = "RETRY", ["IP03"] = "BYPASS", ["IP04"] = "OK" };
        var (la, pa) = FakeAgent("A", new[] { "IP01", "IP02" }, st);
        var (lb, pb) = FakeAgent("B", new[] { "IP03", "IP04" }, st);

        var tmp = System.IO.Path.Combine(System.IO.Path.GetTempPath(), "cfaoi_at_" + Guid.NewGuid().ToString("N")[..8]);
        System.IO.Directory.CreateDirectory(tmp);
        System.IO.File.WriteAllText(System.IO.Path.Combine(tmp, "appsettings.json"), "{}");   // 不改正式 appsettings
        var svc = AppServices.Build();
        svc.Config.Paths.RecipeDir = System.IO.Path.Combine(tmp, "recipes");
        svc.Config.Grab.BypassCcds = new List<int>();
        svc.Config.ShareSetting.SaveSourceImage = true;
        svc.RecipeStore.SelectedRecipe = "AT_TEST";
        var vm = new ViewModels.AutotuneViewModel(svc, new[] { ("A", new Controllers.AgentClient("127.0.0.1", pa)),
                                                             ("B", new Controllers.AgentClient("127.0.0.1", pb)) }, 4)
        { GlassDir = "~/Addis/test image/T550QVN10_TGT_G", ConfigBasePath = tmp };

        Console.WriteLine("autotune：存原圖 / 使用最新原圖");
        vm.ToggleSaveSourceCommand.Execute(null);
        var ss = JsonNode.Parse(System.IO.File.ReadAllText(System.IO.Path.Combine(tmp, "appsettings.json")));
        Check(!svc.Config.ShareSetting.SaveSourceImage && ss?["ShareSetting"]?["SaveSourceImage"]?.GetValue<bool>() == false,
              "存原圖開關：開 → 關，寫回 appsettings");
        vm.ToggleSaveSourceCommand.Execute(null);
        Check(svc.Config.ShareSetting.SaveSourceImage, "存原圖開關：再按一次 → 開");
        await vm.UseLatestSourceAsync();
        Check(vm.GlassDir == "/home/x/cfaoi_output/ingest/P00A0B002", $"使用最新原圖 → 玻璃資料夾自動填好（{vm.StatusMessage}）");
        vm.GlassDir = "~/Addis/test image/T550QVN10_TGT_G";

        Console.WriteLine("autotune：開始一輪");
        svc.Config.Autotune.PitchHintUmX = 310.4; svc.Config.Autotune.PitchHintUmY = 221.6; svc.Config.Autotune.UmPerPx = 8;
        await vm.StartRoundAsync(null);
        Check(seen.Any(p => (string?)p["action"] == "start" && p["pitch_hint_um"]?.ToJsonString() == "[310.4,221.6]"
                            && p["um_per_px"]?.GetValue<double>() == 8), "start 帶 pitch 提示（310.4 × 221.6 µm、8 µm/px）");
        var starts = seen.Where(p => (string?)p["action"] == "start").ToList();
        Check(starts.Count == 2, "兩台節點都收到 start");
        Check(starts.Any(p => (string?)p["_node"] == "A" && string.Join(",", p["ccds"]!.AsArray().Select(x => (string?)x)) == "IP01,IP02")
              && starts.Any(p => (string?)p["_node"] == "B" && string.Join(",", p["ccds"]!.AsArray().Select(x => (string?)x)) == "IP03,IP04"),
              "CCD 平分：A=IP01,IP02、B=IP03,IP04");
        Check(vm.Running, "Running = true");
        await vm.PollAsync();
        Check(vm.Running && vm.Ccds.All(c => c.State == AtState.Running), "第一次查詢：全部調整中");
        await vm.PollAsync();
        Check(!vm.Running, "第二次查詢：本輪結束");
        Check(vm.CountOk == 2 && vm.CountAttention == 1 && vm.CountBypass == 1, $"可用 2 / 要人看 1 / 略過 1（實得 {vm.CountOk}/{vm.CountAttention}/{vm.CountBypass}）");
        Check(vm.Notes.Any(n => n.Text.Contains("IP03") && n.IsBad), "需要注意：IP03 略過（紅）");

        Console.WriteLine("autotune：檢查修正 IP02");
        var ip02 = vm.Ccds[1];
        vm.Selected = ip02;
        await vm.LoadReviewAsync(ip02);
        Check(vm.Detail is { Chips.Count: 2 }, "detail：2 顆晶片");
        Check(vm.Detail?.Candidates.FirstOrDefault()?.Y == 3 * 5000 + 100, "候選整條 y = slice×slice_h + y");
        vm.SelectChip(1);
        Check(Math.Abs(vm.DarkTh - 0.69) < 1e-6, "選晶片 1：帶出自動暗門檻 0.69");
        vm.DarkTh = 0.75;
        Check(vm.LiveCount.StartsWith("暗 4"), $"拉到 0.75 → 即時檢出數（{vm.LiveCount}）");
        vm.UseThresholdsCommand.Execute(null);
        vm.EditChipBox(0, new AtChip { X0 = 120, Y0 = 200, X1 = 3980, Y1 = 69000 });
        Check(ip02.HasEdits && ip02.WillApply, "IP02 重調但已人工修正 → 會套用");
        await vm.LoadMarksAsync(ip02);
        Check(vm.Marks.Count == 2 && vm.Marks[0].Mark.PanelY == 56334 && vm.Marks[0].Mark.GoldenPng.Length > 0,
              $"對位 Mark 候選 2 個（#1 中心 6358, 56334）；{vm.MarksMessage}");
        vm.SelectMarkCommand.Execute(vm.Marks[0]);
        Check(vm.Marks[0].IsChosen && ip02.Edits.Mark?.X == 6358, "選用 Mark #1");
        Check(vm.Ccds[2].WillBypass && !vm.Ccds[2].WillApply, "IP03 略過 → 不套用、不檢");

        Console.WriteLine("autotune：套用");
        await vm.ApplyOnlineAsync();
        var recs = seen.Where(p => (string?)p["action"] == "recipe").ToList();
        Check(recs.Count == 3, $"要 3 台配方（IP01、IP02、IP04；實得 {recs.Count}）");
        var r02 = recs.FirstOrDefault(p => (string?)p["ccd"] == "IP02");
        Check(r02?["edits"]?["th"]?[1]?["dark"]?.GetValue<double>() == 0.75 && r02?["edits"]?["th"]?[0] is null,
              "IP02 edits：晶片 1 暗 0.75、晶片 0 門檻沿用（null）");
        Check(r02?["edits"]?["chips"]?[0]?["x0"]?.GetValue<int>() == 120, "IP02 edits：晶片 0 框 x0=120");
        Check(r02?["edits"]?["mark"]?["x"]?.GetValue<int>() == 6358 && r02?["edits"]?["mark"]?["y"]?.GetValue<int>() == 56334
              && (string?)r02?["edits"]?["mark"]?["pattern"] == "mark_IP02.png", "IP02 edits：Mark 中心 (6358, 56334)、樣板 mark_IP02.png");
        var markFile = System.IO.Path.Combine(svc.Recipes.RecipeFolder("AT_TEST"), "IP02", "mark_IP02.png");
        Check(System.IO.File.Exists(markFile), "樣板圖寫進 IP02 配方資料夾");
        var cams = svc.Recipes.LoadCamRecipeXmls("AT_TEST");
        Check(cams.Keys.OrderBy(x => x).SequenceEqual(new[] { 1, 2, 4 }), $"每台配方檔：IP01/IP02/IP04（實得 {string.Join(",", cams.Keys)}）");
        Check(svc.Config.Grab.BypassCcds.SequenceEqual(new[] { 3 }), "略過清單 = [3]");
        var saved = JsonNode.Parse(System.IO.File.ReadAllText(System.IO.Path.Combine(tmp, "appsettings.json")));
        Check(saved?["Grab"]?["BypassCcds"]?.ToJsonString() == "[3]", "appsettings Grab.BypassCcds = [3]");
        Check(!svc.Config.ShareSetting.SaveSourceImage, "存原圖：套用後關閉");
        Check(vm.Versions.Count == 1, "版本：備份 1 份");

        // LOAD_RECIPE 帶 cam_recipes（假 IP 收參數）
        var ipL = new System.Net.Sockets.TcpListener(System.Net.IPAddress.Loopback, 0);
        ipL.Start();
        JsonNode? got = null;
        _ = Task.Run(async () =>
        {
            using var cli = await ipL.AcceptTcpClientAsync();
            using var ns = cli.GetStream();
            var rd = new System.IO.StreamReader(ns, System.Text.Encoding.UTF8);
            while (await rd.ReadLineAsync() is { } line && line.Length > 0)
            {
                var req = JsonNode.Parse(line)!;
                if ((string?)req["cmd"] == "LOAD_RECIPE") got = req["params"];
                await ns.WriteAsync(System.Text.Encoding.UTF8.GetBytes($"{{\"seq\":{(int?)req["seq"] ?? 0},\"status\":\"OK\"}}\n"));
            }
        });
        await svc.Connection.Ip.ConnectAsync("127.0.0.1", ((System.Net.IPEndPoint)ipL.LocalEndpoint).Port);
        await svc.Connection.Ip.LoadRecipeAsync("AT_TEST", "P1", xml, bypassCams: svc.Config.Grab.BypassCcds,
                                                camRecipes: svc.Recipes.LoadCamRecipeXmls("AT_TEST"),
                                                camGoldens: svc.Recipes.LoadCamGoldens("AT_TEST"),
                                                camDetect: svc.Recipes.LoadCamDetect("AT_TEST"));
        Check(got?["cam_recipes"] is JsonObject cr && cr.Count == 3 && ((string?)cr["2"])!.Contains("<DetectRoiList>"),
              "LOAD_RECIPE cam_recipes 3 台（key = camId）");
        Check(got?["bypass_cams"]?.ToJsonString() == "[3]", "LOAD_RECIPE bypass_cams [3]");
        Check(got?["cam_detect"] is JsonObject cdt && cdt.Count == 3 && cdt["4"]?["cascade_bright"]?.GetValue<double>() == 1.33
              && cdt["4"]?["edge_fill_guard"]?.GetValue<int>() == 16, "LOAD_RECIPE cam_detect 3 台（兩段式 0.70/1.33、補邊、guard 16）");
        Check(got?["cam_goldens"] is JsonObject cg && cg.Count == 1 && ((string?)cg["2"])?.StartsWith("iVBOR") == true,
              "LOAD_RECIPE cam_goldens：只有 IP02（選了 Mark）帶樣板 PNG");

        Console.WriteLine("autotune：還原");
        vm.RestoreCommand.Execute(vm.Versions.Last());
        Check(svc.Recipes.LoadCamRecipeXmls("AT_TEST").Count == 0, "還原到套用前：每台配方檔清空");
        Check(svc.Config.Grab.BypassCcds.Count == 0, "還原到套用前：略過清單清空");
        Check(!System.IO.File.Exists(markFile), "還原到套用前：樣板圖移除");

        la.Stop(); lb.Stop(); ipL.Stop();
        try { System.IO.Directory.Delete(tmp, true); } catch { }
        Console.WriteLine(fail == 0 ? "autotune ✓ 全部通過" : $"autotune ✗ {fail} 項失敗");
        return fail == 0 ? 0 : 1;
    }

    // ── 55 台平分到兩台 Spark（2026-12-04）：假 IP ×2，LOAD_RECIPE 兩台都收到、CF_GET_RESULT 合併、一台拒絕 → 整筆失敗
    // ── 裝機設定（① 相機 IP 與綁定 / ② 運算分配）：負載估算、快速分配、路由產生、存讀檔、假 Grab 代理走完整流程 ──
    private static async Task<int> SetupTest()
    {
        int fail = 0;
        void Check(bool ok, string what) { Console.WriteLine($"  {(ok ? "PASS" : "FAIL")} {what}"); if (!ok) fail++; }
        bool Near(double a, double b, double tol) => Math.Abs(a - b) <= tol;

        var cfg = new SystemConfigModel { ActiveIpNode = "IpSpark" };
        cfg.Nodes["IpSpark"] = new NodeConfig { Host = "192.168.3.1", Port = 8200 };
        cfg.Nodes["IpSpark2"] = new NodeConfig { Host = "192.168.177.12", Port = 8200 };
        cfg.ExtraIpNodes.Add("IpSpark2");
        cfg.Agents.Add(new AgentConfig { Name = "UpGrab", Role = "grab" });
        cfg.Agents.Add(new AgentConfig { Name = "DownGrab", Role = "grab" });

        Console.WriteLine("setup：機台參數與負載估算（L8B：102 mm/s、8 µm、5000 列）");
        var m = MachineSetupModel.Default(cfg);
        var mp = m.Machine;
        Check(m.Total == 55 && m.Cameras.Count == 55, $"預設 55 槽（上 {m.UpperCount} / 下 {m.LowerCount}）");
        Check(Near(mp.FrameMm, 40, 1e-9) && Near(mp.FramePeriodS, 0.392, 0.001) && mp.FramesPerPanel == 63,
              $"每張 {mp.FrameMm} mm、{mp.FramePeriodS:0.0000} s、每片 {mp.FramesPerPanel} 張");
        Check(m.Sparks.Count == 2 && m.Sparks[1].RdmaDest == "192.168.177.12:18515" && m.Grabs[0].Row == "up" && m.Grabs[1].Row == "down",
              "Spark 依 ActiveIpNode + ExtraIpNodes、Grab 依 Agents（第一台上排）");
        Check(m.RuleIp(5) == "192.168.5.5" && m.RuleIp(38) == "192.168.4.38", "IP 規則：上排 .5.nn、下排 .4.nn");

        SetupPlanner.AssignHalf(m);
        var ld = SetupPlanner.Estimate(m);
        Check(ld[0].Cams == 27 && ld[1].Cams == 28, $"平分：{ld[0].Cams} / {ld[1].Cams}");
        Check(Near(ld[0].BatchMs, 27 * 11.6, 0.01) && Near(ld[0].LoadPct, 79.9, 0.2) && ld[0].Level == "ok",
              $"spark-01 每批 {ld[0].BatchMs:0.0} ms、負載 {ld[0].LoadPct:0.0}%");
        Check(Near(ld[1].LoadPct, 82.8, 0.2) && Near(ld[1].LagS, 0.325, 0.002), $"spark-02 負載 {ld[1].LoadPct:0.0}%、掃描完 +{ld[1].LagS:0.000} s");
        Check(Near(ld[0].BandwidthGbps, 22.57, 0.05) && ld[1].FramesPerPanel == 28 * 63, $"頻寬 {ld[0].BandwidthGbps:0.00} Gb/s、每片 {ld[1].FramesPerPanel} 張");

        SetupPlanner.AssignByRow(m);
        ld = SetupPlanner.Estimate(m);
        Check(ld[0].Cams == 37 && ld[0].Level == "over" && Near(ld[0].LagS, 0.4292 + 62 * (0.4292 - 0.39216), 0.01),
              $"上下排：上排 37 台 {ld[0].LoadPct:0}% 超載、掃描完 +{ld[0].LagS:0.00} s");

        foreach (var (cam, ms) in new[] { (12, 16.1), (14, 13.7), (18, 17.6), (20, 13.9), (22, 14.3) }) m.Slot(cam)!.MsPerFrame = ms;
        SetupPlanner.AssignHalf(m);
        double halfMax = SetupPlanner.Estimate(m).Max(l => l.BatchMs);
        SetupPlanner.AssignBalanced(m);
        var bl = SetupPlanner.Estimate(m);
        Check(bl.Max(l => l.BatchMs) <= halfMax && Math.Abs(bl[0].BatchMs - bl[1].BatchMs) <= 17.6 && bl.Sum(l => l.Cams) == 55,
              $"依負載平衡：{bl[0].BatchMs:0} / {bl[1].BatchMs:0} ms（平分時最高 {halfMax:0}）、{bl[0].SlowCams + bl[1].SlowCams} 台較慢");
        SetupPlanner.Cycle(m, 1);
        var c1 = m.Slot(1)!.Spark;
        SetupPlanner.Cycle(m, 1);
        Check(c1 != m.Slot(1)!.Spark, "點格子切換 Spark");

        Console.WriteLine("setup：路由 / ExtraIpNodes / 檢查");
        SetupPlanner.AssignHalf(m);
        var routes = SetupPlanner.BuildRoutes(m);
        var up = routes["UpGrab"]["dests"]!.AsObject();
        var down = routes["DownGrab"]["dests"]!.AsObject();
        Check(up.Count == 2 && up["192.168.3.1:18515"]!.AsArray().Count == 27 && up["192.168.177.12:18515"]!.AsArray().Count == 10,
              "UpGrab：Camera 1–27 → spark-01、28–37 → spark-02");
        Check(down.Count == 1 && down["192.168.177.12:18515"]!.AsArray().Count == 18 && (int)down["192.168.177.12:18515"]![0]! == 38,
              "DownGrab：Camera 38–55 → spark-02");
        Check(SetupPlanner.ExtraIpNodes(m, "IpSpark").SequenceEqual(new[] { "IpSpark2" }), "ExtraIpNodes = IpSpark2");
        Check(SetupPlanner.Validate(m).Count == 0, "完整設定通過檢查");
        m.Sparks[1].RdmaDest = "192.168.177.12";
        Check(SetupPlanner.Validate(m).Any(e => e.Contains("IP:PORT")), "送圖位址缺 port → 擋下");
        m.Sparks[1].RdmaDest = "192.168.177.12:18515";
        Check(SetupPlanner.Ranges(new[] { 1, 2, 3, 5, 7, 8 }) == "1–3, 5, 7–8", "編號區間文字");

        var tmp = System.IO.Path.Combine(System.IO.Path.GetTempPath(), "cfaoi_setup_" + Guid.NewGuid().ToString("N")[..8]);
        System.IO.Directory.CreateDirectory(tmp);
        var setupPath = System.IO.Path.Combine(tmp, "config", "machine_setup.json");
        m.Slot(3)!.Mac = "aa:00:00:00:00:03";
        m.Save(setupPath);
        var back = MachineSetupModel.Load(cfg, setupPath);
        Check(back.Slot(3)!.Mac == "aa:00:00:00:00:03" && back.Slot(12)!.MsPerFrame == 16.1 && back.Slot(40)!.Spark == m.Slot(40)!.Spark
              && back.Sparks.Count == 2 && back.Grabs.Count == 2, "machine_setup.json 存讀一致");

        Console.WriteLine("setup：假 Grab 代理（CAMNET 掃描 / 設定 IP、ROUTES 寫入）");
        var got = new System.Collections.Concurrent.ConcurrentQueue<JsonNode>();
        (System.Net.Sockets.TcpListener, int) FakeGrab(string name, JsonArray devices)
        {
            var l = new System.Net.Sockets.TcpListener(System.Net.IPAddress.Loopback, 0);
            l.Start();
            _ = Task.Run(async () =>
            {
                while (true)
                {
                    System.Net.Sockets.TcpClient c;
                    try { c = await l.AcceptTcpClientAsync(); } catch { return; }
                    using var cli = c;
                    using var ns = cli.GetStream();
                    var line = await new System.IO.StreamReader(ns, System.Text.Encoding.UTF8).ReadLineAsync();
                    if (line is null) continue;
                    var req = JsonNode.Parse(line)!;
                    var p = req["params"]!;
                    var cmd = (string?)req["cmd"];
                    got.Enqueue(new JsonObject { ["node"] = name, ["cmd"] = cmd, ["params"] = p.DeepClone() });
                    var act = (string?)p["action"];
                    JsonNode data = (cmd, act) switch
                    {
                        ("CAMNET", "discover") => new JsonObject
                        {
                            ["host"] = name, ["grab_active"] = false,
                            ["ifaces"] = new JsonArray(new JsonObject { ["name"] = "enp1s0f1", ["addrs"] = new JsonArray("192.168.5.200/24") }),
                            ["devices"] = devices.DeepClone(),
                        },
                        ("CAMNET", "provision") when (string?)p["mac"] == "aa:00:00:00:00:99" =>
                            new JsonObject { ["ok"] = false, ["log"] = new JsonArray("✗ 取得控制權失敗") },
                        ("CAMNET", "provision") => new JsonObject
                            { ["ok"] = true, ["ccd"] = (string?)p["ccd"], ["ip"] = (string?)p["ip"], ["log"] = new JsonArray("ForceIP OK", "✓ 完成") },
                        ("ROUTES", "set") => new JsonObject { ["file"] = "/home/x/cfaoi_config/rdma_dest_map.json", ["cams"] = 1, ["grab_uses_file"] = name == "UpGrab" },
                        _ => new JsonObject(),
                    };
                    var resp = new JsonObject { ["seq"] = (int?)req["seq"] ?? 0, ["status"] = "OK", ["data"] = data };
                    await ns.WriteAsync(System.Text.Encoding.UTF8.GetBytes(resp.ToJsonString() + "\n"));
                }
            });
            return (l, ((System.Net.IPEndPoint)l.LocalEndpoint).Port);
        }
        JsonObject Dev(string mac, string ip, string model, string kind, string uid, int ccd, bool busy = false) => new()
        {
            ["mac"] = mac, ["ip"] = ip, ["subnet"] = "255.255.255.0", ["model"] = model, ["manufacturer"] = kind == "iport" ? "Pleora" : "Basler",
            ["serial"] = "S" + mac[^2..], ["user_id"] = uid, ["ccd"] = ccd, ["kind"] = kind, ["iface"] = "enp1s0f1", ["reachable"] = true, ["busy"] = busy,
        };
        var upDevs = new JsonArray(Dev("aa:00:00:00:00:01", "192.168.5.1", "raL8192-12gm", "basler", "CCD01", 1),
                                   Dev("aa:00:00:00:00:02", "192.168.5.2", "raL8192-12gm", "basler", "CCD02", 2, busy: true),
                                   Dev("aa:00:00:00:00:77", "169.254.3.7", "raL8192-12gm", "basler", "", 0),
                                   Dev("aa:00:00:00:00:41", "192.168.4.41", "iPORT CL-GigE", "iport", "CCD41", 41));   // 下排相機但 UpGrab 先回
        var downDevs = new JsonArray(Dev("aa:00:00:00:00:38", "192.168.4.38", "iPORT CL-GigE", "iport", "CCD38", 38),
                                     Dev("aa:00:00:00:00:01", "192.168.5.1", "raL8192-12gm", "basler", "CCD01", 1),   // 同交換機：兩台都看得到
                                     Dev("aa:00:00:00:00:99", "192.168.30.9", "iPORT CL-GigE", "iport", "", 0),
                                     Dev("aa:00:00:00:00:41", "192.168.4.41", "iPORT CL-GigE", "iport", "CCD41", 41));
        var (lu, pu) = FakeGrab("UpGrab", upDevs);
        var (ld2, pd) = FakeGrab("DownGrab", downDevs);
        System.IO.File.WriteAllText(System.IO.Path.Combine(tmp, "appsettings.json"), "{}");
        var svc = AppServices.Build();
        svc.Config.ActiveIpNode = "IpSpark";
        svc.Config.Nodes["IpSpark"] = cfg.Nodes["IpSpark"];
        svc.Config.Nodes["IpSpark2"] = cfg.Nodes["IpSpark2"];
        svc.Config.ExtraIpNodes.Clear();
        svc.Config.ExtraIpNodes.Add("IpSpark2");
        var vmPath = System.IO.Path.Combine(tmp, "config", "vm_setup.json");
        var vm = new ViewModels.SetupViewModel(svc, new[] { ("UpGrab", new Controllers.AgentClient("127.0.0.1", pu)),
                                                             ("DownGrab", new Controllers.AgentClient("127.0.0.1", pd)) }, vmPath)
        { ConfigBasePath = tmp };
        Check(vm.Model.Grabs.Count == 2 && vm.SparkCards.Count == 2 && vm.SparkCards[0].Cams == 27, "新機：預設平分 27 / 28");

        await vm.ScanCommand.ExecuteAsync(null);
        Check(vm.Devices.Count == 6, $"掃描兩台 Grab → {vm.Devices.Count} 台（同 MAC 合併）");
        Check(vm.ScanNotes.Any(n => n.Contains("DownGrab 沒有 192.168.4.x")) && !vm.ScanNotes.Any(n => n.Contains("UpGrab 沒有")),
              "Grab 缺自己那排網段位址 → 掃描提示去 ⓪ 加（假 DownGrab 只有 192.168.5.200）");
        var c40 = vm.Devices.First(d => d.Mac == "aa:00:00:00:00:41");
        Check(c40.Grab == "DownGrab" && c40.AlsoSeenAt == "UpGrab" && vm.Model.Slot(41)!.Grab == "DownGrab",
              $"兩台都看得到的下排相機 → 歸 DownGrab（不是先回的 UpGrab；實得 {c40.Grab}）");
        var dup = vm.Devices.First(d => d.Mac == "aa:00:00:00:00:01");
        Check(dup.Grab == "UpGrab" && dup.AlsoSeenAt == "DownGrab", "兩台 Grab 都看得到的相機標示「也看得到」");
        Check(vm.Model.Slot(1)!.Mac == "aa:00:00:00:00:01" && vm.Model.Slot(38)!.Grab == "DownGrab" && vm.BoundCount == 4,
              $"已命名 CCDnn 自動綁定（{vm.BoundCount} 台）");
        Check(vm.UpperSlots.First(s => s.Camera == 1).State == "ok" && vm.UpperSlots.First(s => s.Camera == 4).State == "empty", "槽位格子狀態");

        vm.SelectedDevice = vm.Devices.First(d => d.Mac == "aa:00:00:00:00:77");
        Check(vm.BindCamera == 3 && vm.BindIp == "192.168.5.3" && vm.BindOk, $"新 Basler：建議 Camera {vm.BindCamera}、IP {vm.BindIp}");
        vm.BindCamera = 2;
        Check(!vm.BindOk && vm.BindCheck.Contains("CCD02"), "撞名 → 擋下");
        vm.BindCamera = 40;
        Check(vm.BindOk && vm.BindCheck.Contains("下排"), "Basler 綁到下排 → 警告但可套用");
        vm.BindCamera = 4;
        await vm.ApplyBindCommand.ExecuteAsync(null);
        Check(vm.Model.Slot(4)!.Mac == "aa:00:00:00:00:77" && vm.Model.Slot(4)!.Ip == "192.168.5.4" && vm.Model.Slot(4)!.Grab == "UpGrab",
              "套用 → Camera 4 綁定並存檔");
        Check(got.Any(g => (string?)g["cmd"] == "CAMNET" && (string?)g["node"] == "UpGrab" && (string?)g["params"]!["ccd"] == "M1_3"
                           && (string?)g["params"]!["ip"] == "192.168.5.4"), "provision 送到看到它的那台 Grab（上排寫 M 名稱：Camera 4 = M1_3 / 192.168.5.4）");
        Check(vm.Model.Slot(4)!.UserId == "M1_3" && vm.Model.Slot(4)!.MapEntry.UserId == "M1_3", "槽位記下相機名字 M1_3（白名單用名稱對照）");
        Check(MachineSetupModel.Load(cfg, vmPath).Slot(4)!.Mac == "aa:00:00:00:00:77", "綁定寫入 machine_setup.json");

        vm.SelectedDevice = vm.Devices.First(d => d.Mac == "aa:00:00:00:00:02");
        Check(!vm.BindOk && vm.BindCheck.Contains("產線 Grab"), "取像中的相機 → 擋下");
        vm.SelectedDevice = vm.Devices.First(d => d.Mac == "aa:00:00:00:00:99");
        Check(vm.BindCamera == 39 && vm.BindIp == "192.168.4.39", $"新 iPORT：建議 Camera {vm.BindCamera}（下排）");
        await vm.ApplyBindCommand.ExecuteAsync(null);
        Check(vm.Model.Slot(39)!.Mac == "" && vm.ProvisionLog.Any(l => l.Contains("控制權")), "代理回失敗 → 不綁定、顯示原因");

        vm.GoCommand.Execute("compute");
        await vm.ApplyComputeCommand.ExecuteAsync(null);
        var rs = got.Where(g => (string?)g["cmd"] == "ROUTES").ToList();
        var upMap = rs.First(g => (string?)g["node"] == "UpGrab")["params"]!["map"]!["dests"]!.AsObject();
        Check(rs.Count == 2 && upMap["192.168.3.1:18515"]!.AsArray().Count == 27, "套用分配 → 兩台 Grab 各收到自己的路由");
        Check(vm.ApplyLog.Any(l => l.Contains("DownGrab") && l.Contains("--rdma-dest-map")), "Grab 沒帶 --rdma-dest-map → 提醒");
        var appj = JsonNode.Parse(System.IO.File.ReadAllText(System.IO.Path.Combine(tmp, "appsettings.json")))!;
        Check(appj["ExtraIpNodes"]!.AsArray().Count == 1 && (string?)appj["ExtraIpNodes"]![0] == "IpSpark2", "appsettings ExtraIpNodes 寫回");
        Check(vm.Step2Done && !string.IsNullOrEmpty(MachineSetupModel.Load(cfg, vmPath).RoutesAppliedAt), "② 標記已套用");
        string? nav = null;
        vm.NavigateRequested += s => nav = s;
        vm.GoCommand.Execute("autotune");
        Check(nav == "autotune", "③ → 自動調整頁");

        Console.WriteLine("setup：主機網路「應該 vs 現在」（內嵌 plant.json，2026-12-09）");
        var (plant, plantSrc) = PlantNetModel.Load(System.IO.Path.Combine(tmp, "no_such_plant.json"));
        var upPlan = PlantNetModel.Find(plant, "grab", new[] { "Grab" }, "", 0, "up");
        var downIp = PlantNetModel.Find(plant, "ip", new[] { "Spark2" }, "", 1);
        Check(plant.Count >= 4 && upPlan?.Name == "UpGrab" && downIp?.Name == "spark-03", $"內嵌設定檔 {plant.Count} 台（{plantSrc}）：上Grab → {upPlan?.Name}、下ip → {downIp?.Name}");
        var camNic = upPlan?.Nics.FirstOrDefault(n => n.Use == "camera");
        Check(camNic is not null && camNic.Addrs.Contains("192.168.5.200/24") && camNic.Mtu == 9000, "UpGrab 相機網：192.168.5.200/24、MTU 9000");
        Check(PlantNetModel.AddrsMatch(new[] { "192.168.4.2/24", "192.168.5.200/24" }, new[] { "192.168.5.200/24", "192.168.4.2/24" })
              && !PlantNetModel.AddrsMatch(new[] { "192.168.5.200/24" }, new[] { "192.168.5.201/24" }), "位址比對不分順序");
        if (upPlan is not null && camNic is not null)
        {
            var hc = new ViewModels.HostCardItem(vm, "上Grab", "UpGrab", "GrabA", Avalonia.Media.Brushes.Blue, upPlan);
            var row = hc.PlanRows.First(r => r.Iface == camNic.Iface);
            row.Update(new ViewModels.HostNicItem(hc, (JsonObject)JsonNode.Parse(
                $"{{\"name\":\"{camNic.Iface}\",\"ipv4\":[\"192.168.5.200/24\"],\"mtu\":1500,\"operstate\":\"up\"}}")!), true);
            Check(row.NeedsFix && row.CanAuto && row.State.Contains("位址") && row.State.Contains("MTU"), $"少位址 + MTU 1500 → 要設定（{row.State}）");
            var full = new JsonArray(camNic.Addrs.Select(a => (JsonNode)a).ToArray());
            row.Update(new ViewModels.HostNicItem(hc, new JsonObject { ["name"] = camNic.Iface, ["ipv4"] = full, ["mtu"] = 9000, ["operstate"] = "up" }), true);
            Check(!row.NeedsFix && row.State == "✓", "跟設定檔一樣 → ✓");
            row.Update(null, false);
            Check(!row.CanAuto && row.State == "連不上", "主機連不上 → 不給自動設定");
        }

        lu.Stop(); ld2.Stop();
        try { System.IO.Directory.Delete(tmp, true); } catch { }
        Console.WriteLine(fail == 0 ? "✓ setup 全部通過" : $"✗ setup {fail} 項失敗");
        return fail == 0 ? 0 : 1;
    }

    // ── 異常處理（2026-12-05）：不可假 PASS + 異常卡。假 IP / 假 Grab 走上位機 CF_ 回呼 ──
    private static async Task<int> IssuesTest()
    {
        int fail = 0;
        void Check(bool ok, string what) { Console.WriteLine($"  {(ok ? "PASS" : "FAIL")} {what}"); if (!ok) fail++; }

        // 可切換行為的假節點（持久連線，一行一個 JSON）
        (System.Net.Sockets.TcpListener l, int port) Fake(Func<string, JsonNode, JsonObject> handle)
        {
            var l = new System.Net.Sockets.TcpListener(System.Net.IPAddress.Loopback, 0);
            l.Start();
            _ = Task.Run(async () =>
            {
                while (true)
                {
                    System.Net.Sockets.TcpClient cli;
                    try { cli = await l.AcceptTcpClientAsync(); } catch { return; }
                    _ = Task.Run(async () =>
                    {
                        using var c = cli;
                        using var ns = c.GetStream();
                        var rd = new System.IO.StreamReader(ns, System.Text.Encoding.UTF8);
                        while (await rd.ReadLineAsync() is { } line && line.Length > 0)
                        {
                            var req = JsonNode.Parse(line)!;
                            var resp = handle((string?)req["cmd"] ?? "", req["params"] ?? new JsonObject());
                            resp["seq"] = (int?)req["seq"] ?? 0;
                            await ns.WriteAsync(System.Text.Encoding.UTF8.GetBytes(resp.ToJsonString() + "\n"));
                        }
                    });
                }
            });
            return (l, ((System.Net.IPEndPoint)l.LocalEndpoint).Port);
        }
        bool armFail = true, ipDown = false, ccd1Unreadable = false;
        var (li, pi) = Fake((cmd, p) => cmd switch
        {
            "LIST_DEFECT_FOLDERS" when ipDown => new JsonObject { ["status"] = "ERR", ["error"] = "disk gone" },
            "LIST_DEFECT_FOLDERS" when p["panel_hash"] is null => new JsonObject { ["status"] = "OK", ["folders"] = new JsonArray(
                new JsonObject { ["folder_name"] = "OLD_000000_DEFAULT", ["defect_count"] = 9 },
                new JsonObject { ["folder_name"] = "CCD01_000001_DEFAULT", ["defect_count"] = 0 },
                new JsonObject { ["folder_name"] = "CCD02_000002_DEFAULT", ["defect_count"] = 0 }) },
            "LIST_DEFECT_FOLDERS" => new JsonObject { ["status"] = "OK", ["panel_filtered"] = true,
                ["panel_known"] = (uint?)p["panel_hash"] == Controllers.IpClient.PanelHash("P1"),
                ["folders"] = (uint?)p["panel_hash"] == Controllers.IpClient.PanelHash("P1") ? new JsonArray(
                new JsonObject { ["folder_name"] = "CCD01_000001_DEFAULT", ["defect_count"] = ccd1Unreadable ? -1 : 0 },
                new JsonObject { ["folder_name"] = "CCD02_000002_DEFAULT", ["defect_count"] = 0 }) : new JsonArray() },
            "GET_STATUS" => new JsonObject { ["status"] = "OK", ["data"] = JsonNode.Parse("""
                {"started_at":1796462024,"recipe_loaded":true,"recipe":"DEFAULT","panel_id":"P1",
                 "panel_report":{"1":{"panel":7,"total_slice":6,"received":6,"lost_frames":0,"cand_max":14200},
                                 "6":{"panel":7,"total_slice":6,"received":6,"lost_frames":0,"cand_max":4200},
                                 "2":{"panel":7,"total_slice":6,"received":4,"lost_frames":0},
                                 "3":{"panel":7,"total_slice":6,"received":6,"lost_frames":0},
                                 "4":{"panel":7,"total_slice":6,"received":6,"lost_frames":0},
                                 "7":{"panel":6,"total_slice":6,"received":3,"lost_frames":0}},
                 "cam_align":{"1":{"panel":7,"attempted":true,"ok":true,"score":0.86},
                              "3":{"panel":7,"attempted":true,"ok":false,"score":0.41,"error":"score 0.41 < 0.60"},
                              "4":{"panel":6,"attempted":true,"ok":true,"score":0.9}}}
                """.Replace("\"panel\":7", $"\"panel\":{Controllers.IpClient.PanelHash("P1")}")) },   // 7 = 這片（P1 的 hash）、6 = 上一片
            _ => new JsonObject { ["status"] = "OK" },
        });
        var (lg, pg) = Fake((cmd, p) => cmd switch
        {
            "GRAB_ARM" when armFail => JsonNode.Parse("""
                {"status":"ERR","error":"可用相機 1 台 < 要求 6 台",
                 "detail":{"kind":"cam_count","requested":6,"available":1,"missing":["CCD02","CCD03"]}}
                """)!.AsObject(),
            "CHECK_HEALTH" => JsonNode.Parse("""
                {"status":"OK","data":{"faulted_cams":[],"panel_report":{"panel_id":"P1","frames_per_panel":6,"done":true,
                 "cams":[{"cam_id":1,"sent":6,"stitch_dropped":0,"faulted":false},
                         {"cam_id":5,"sent":3,"stitch_dropped":0,"faulted":true,"error":"相機斷線（GrabFailed）"}]}}}
                """)!.AsObject(),
            _ => new JsonObject { ["status"] = "OK" },
        });

        var tmp = System.IO.Path.Combine(System.IO.Path.GetTempPath(), "cfaoi_iss_" + Guid.NewGuid().ToString("N")[..8]);
        System.IO.Directory.CreateDirectory(tmp);
        var svc = AppServices.Build();
        svc.Config.Grab.BypassCcds = new List<int> { 9 };
        svc.Config.Paths.RecipeDir = System.IO.Path.Combine(tmp, "recipes");
        svc.Recipes.EnsureRecipeExists("DEFAULT", "IP0");   // 上位機路徑不再自動生成配方 → 先建好（= 人員已建配方）
        await svc.Connection.Ip.ConnectAsync("127.0.0.1", pi);
        await svc.Connection.Grab.ConnectAsync("127.0.0.1", pg);
        var up = new Controllers.UpstreamServer(0);
        Controllers.UpstreamWiring.Bind(up, svc);

        Console.WriteLine("issues：CF_LOAD_RECIPE 時相機開不起來（P02）");
        up.LastError = "";
        bool lr = await up.OnLoadRecipe!("DEFAULT", "P1", "");
        Check(!lr && up.LastError.Contains("只找到 1 台相機") && up.LastError.Contains("CCD02"), $"回失敗並寫明原因（{up.LastError}）");
        Check(svc.Issues.Has("P02"), "開 P02 異常卡");
        armFail = false;
        lr = await up.OnLoadRecipe!("DEFAULT", "P1", "");
        Check(lr && !svc.Issues.Has("P02") && svc.LastLoad?.Recipe == "DEFAULT", "相機恢復 → OK、P02 自動解除、記住最近配方");

        Console.WriteLine("issues：CF_GET_RESULT 結果可信度（P03 / P04 / P05）");
        var r = await up.OnGetResult!();
        Check(r.Ok && r.FilePaths == "CCD01,CCD02", $"只回這一片、每台一筆（不含舊片；{r.FilePaths}）");
        Check(Controllers.IpClient.PanelHash("LIVE172045") == 0x62bd4bfaU, "片號雜湊與 Grab 相同（實機 LIVE172045 → 0x62bd4bfa）");
        Check(r.NotInspected == "CCD02,CCD03,CCD04,CCD05,CCD09",
              $"第 3 參數 = 略過 + 待確認（{r.NotInspected}）");
        Check(svc.Issues.Has("P05:2") && svc.Issues.Active.First(i => i.Key == "P05:2").What.Contains("4 / 6"), "CCD02 缺張 → P05（只收到 4 / 6 張）");
        Check(svc.Issues.Has("P04:3") && svc.Issues.Active.First(i => i.Key == "P04:3").What.Contains("0.41"), "CCD03 對位失敗 → P04（相似度 0.41）");
        Check(svc.Issues.Has("P04:4"), "CCD04 這片沒做對位（上一片的結果）→ P04");
        Check(svc.Issues.Has("P03:5"), "CCD05 取像中斷線 → P03");
        Check(!svc.Issues.Has("P05:7"), "CCD07 的 panel_report 是上一片留下的（3 / 6）→ 不算到這片（2026-12-08 實驗室）");
        Check(!svc.Issues.Has("P04:1") && !svc.Issues.Has("P05:1"), "CCD01 正常 → 沒有異常");
        Check(svc.Issues.Has("P11") && svc.Issues.Active.First(i => i.Key == "P11").Title.Contains("CCD01")
              && !svc.Issues.Active.First(i => i.Key == "P11").Title.Contains("CCD06")
              && !r.NotInspected.Contains("CCD01"),
              "CCD01 過濾前 14200 ≥ CandWarnCount 10000 → P11 只提醒；CCD06 4200 不響；結果不變、不列待確認");
        {
            var ipsPath = LogFiles.PathFor(LogFiles.IpStatusPrefix, DateTime.Now);
            var last = System.IO.File.Exists(ipsPath) ? System.IO.File.ReadAllLines(ipsPath).LastOrDefault() ?? "" : "";
            Check(last.Contains("\"cand_max\":14200") && last.Contains("\"panel_id\":\"P1\""),
                  "每片 IP 狀態快照落地 ip_status_<日>.jsonl（含 cand_max，給每日摘要校準 P11）");
        }
        var wire = $"OK|{r.FilePaths}|{r.DefectCounts}|{r.NotInspected}";
        Check(wire.Split('|').Length == 4, "回應欄位數不變（| 分隔）");

        {   // 應該有圖的台只剩上一片的紀錄（這片 0 張）→ 不可當完整（上一片若是滿張 = 假 PASS）
            svc.GrabCams["SelfTestStale"] = new[] { 7 };
            var rs = await up.OnGetResult!();
            Check(rs.NotInspected.Split(',').Contains("CCD07") && svc.Issues.Has("P05:7")
                  && svc.Issues.Active.First(i => i.Key == "P05:7").What.Contains("沒有任何收圖"),
                  $"CCD07 應有圖、IP 只有上一片紀錄 → 待確認 P05「沒有任何收圖」（{rs.NotInspected}）");
            svc.GrabCams.TryRemove("SelfTestStale", out _);
            svc.Issues.Resolve("P05:7");
        }

        {   // 張數交叉比對（2026-12-08）：幀標頭總張數寫錯（實驗室 R3a：標頭 15、實際該 31）時，IP 自己會判完整
            svc.Config.Grab.FramesPerPanel = 8;
            var rx = await up.OnGetResult!();
            var w1 = svc.Issues.Active.FirstOrDefault(i => i.Key == "P05:1")?.What ?? "";
            Check(rx.NotInspected.Split(',').Contains("CCD01") && w1.Contains("設定每片 8 張") && w1.Contains("幀標頭寫 6"),
                  $"設定每片 8 張、CCD01 標頭寫 6 且收 6 → 待確認 P05（{w1}）");
            svc.Config.Grab.FramesPerPanel = 4;
            rx = await up.OnGetResult!();
            Check(!rx.NotInspected.Split(',').Contains("CCD01") && !svc.Issues.Has("P05:1")
                  && rx.NotInspected.Split(',').Contains("CCD02"),
                  $"設定 4 張、實收 6 張 → 只記 log 不判；CCD02 照標頭 4 / 6 仍待確認（{rx.NotInspected}）");
            svc.Config.Grab.FramesPerPanel = 0;
            svc.Issues.Resolve("P05:6");
        }

        Console.WriteLine("issues：結果檔讀不到（P12，盤點 F1）不可當 0 缺陷");
        Check(!svc.Issues.Has("P12:1"), "結果檔讀得到 → 沒有 P12");
        ccd1Unreadable = true;
        r = await up.OnGetResult!();
        Check(r.Ok && r.NotInspected.Split(',').Contains("CCD01"),
              $"CCD01 結果檔讀不到（defect_count = -1）→ 列入第 3 參數待確認（{r.NotInspected}）");
        Check(svc.Issues.Has("P12:1") && svc.Issues.Active.First(i => i.Key == "P12:1").Owner == IssueOwner.Engineer,
              "開 P12:1 異常卡（工程師）");
        Check(!svc.Issues.Has("P12:2"), "CCD02 讀得到 → 沒有 P12");
        ccd1Unreadable = false;
        r = await up.OnGetResult!();
        Check(!r.NotInspected.Split(',').Contains("CCD01") && !svc.Issues.Has("P12:1"),
              $"下一次讀得到 → CCD01 不再待確認、P12 自動解除（{r.NotInspected}）");

        Console.WriteLine("issues：主 Spark 取不到結果（P08）不可回 0 缺陷");
        ipDown = true;
        var r2 = await up.OnGetResult!();
        Check(!r2.Ok && r2.Error.Contains("沒有回應"), $"回 ERR（{r2.Error}）");
        Check(svc.Issues.Has("P08"), "開 P08 異常卡");
        ipDown = false;
        var r3 = await up.OnGetResult!();
        Check(r3.Ok && !svc.Issues.Has("P08"), "恢復 → P08 自動解除");

        Console.WriteLine("issues：Spark 不認得這片（重啟過索引清空）不可回 0 缺陷");
        bool lr2 = await up.OnLoadRecipe!("DEFAULT", "P2", "");
        var r4 = await up.OnGetResult!();
        Check(lr2 && !r4.Ok && r4.Error.Contains("找不到任何結果") && svc.Issues.Has("P08"),
              $"panel_known=false 且沒有結果夾 → ERR + P08（{r4.Error}）");
        lr2 = await up.OnLoadRecipe!("DEFAULT", "P1", "");
        var r5 = await up.OnGetResult!();
        Check(r5.Ok && !svc.Issues.Has("P08"), "換回認得的片 → OK、P08 解除");

        Console.WriteLine("issues：CF_READY 未就緒原因上主控台（P09）");
        var (rok, rerr) = up.OnReady!();
        Check(!rok && svc.Issues.Has("P09"), $"未就緒 → P09（{rerr}）");

        Console.WriteLine("issues：異常中心");
        var n = svc.Issues.Active.Count;
        svc.Issues.Resolve("P09", "operator");
        Check(svc.Issues.Active.Count == n - 1 && svc.Issues.History.Any(h => h.Key == "P09" && h.ResolvedBy == "operator"), "人員關閉 → 移到紀錄");
        Check(Issues.P04(12, "x", 3).Impact.Contains("已連續 3 片"), "P04 卡片顯示連續片數");
        Check(Controllers.UpstreamWiring.ArmReason(JsonNode.Parse("{\"status\":\"ERR\",\"error\":\"RDMA connect failed\",\"detail\":{\"kind\":\"rdma\",\"dest\":\"192.168.17.1:18515\"}}")) == "Grab 連不上 ip（192.168.17.1:18515）",
              "Grab RDMA 失敗翻成人話");

        li.Stop(); lg.Stop();
        try { System.IO.Directory.Delete(tmp, true); } catch { }
        Console.WriteLine(fail == 0 ? "✓ issues 全部通過" : $"✗ issues {fail} 項失敗");
        return fail == 0 ? 0 : 1;
    }

    // 實機驗證（2026-12-05）：真 Grab + 真 IP，經 UpstreamWiring 走 CF_LOAD_RECIPE → CF_GRAB_START → CF_GET_RESULT，印出異常卡。
    //   --selftest issues-live <grab host:port> <ip host:port> <recipe 目錄> [每片張數]
    private static async Task<int> IssuesLiveTest(string[] a)
    {
        if (a.Length < 3) { Console.WriteLine("用法: --selftest issues-live <grab host:port> <ip host:port> <recipe 目錄> [每片張數]"); return 2; }
        (string, int) HP(string x) { var i = x.LastIndexOf(':'); return (x[..i], int.Parse(x[(i + 1)..])); }
        var (gh, gp) = HP(a[0]); var (ih, ip) = HP(a[1]);
        int fpp = a.Length > 3 ? int.Parse(a[3]) : 3;
        var tmp = System.IO.Path.Combine(System.IO.Path.GetTempPath(), "cfaoi_live_" + Guid.NewGuid().ToString("N")[..8]);
        System.IO.Directory.CreateDirectory(tmp);
        System.IO.File.WriteAllText(System.IO.Path.Combine(tmp, "appsettings.json"), "{}");
        var svc = AppServices.Build();
        svc.Config.Paths.RecipeDir = a[2];
        svc.Config.Grab.FramesPerPanel = fpp;
        svc.Config.Grab.BypassCcds = new List<int>();
        svc.RecipeStore.RefreshNames();
        await svc.Connection.Grab.ConnectAsync(gh, gp);
        await svc.Connection.Ip.ConnectAsync(ih, ip);
        var up = new Controllers.UpstreamServer(0);
        Controllers.UpstreamWiring.Bind(up, svc);
        void Cards(string when)
        {
            Console.WriteLine($"  ── 異常卡（{when}）：{svc.Issues.Active.Count} 張");
            foreach (var i in svc.Issues.Active)
            {
                Console.WriteLine($"    [{i.Code}] {i.Title}");
                Console.WriteLine($"         發生什麼：{i.What}");
                Console.WriteLine($"         這片會怎樣：{i.Impact}");
                foreach (var (st, n) in i.Steps.Select((st, n) => (st, n + 1)))
                    Console.WriteLine($"         {n}. {st.Text}{(st.ActionLabel.Length > 0 ? $"  [{st.ActionLabel}]" : "")}");
            }
        }
        var panel = "LIVE" + DateTime.Now.ToString("HHmmss");
        Console.WriteLine($"CF_LOAD_RECIPE DEFAULT {panel}");
        up.LastError = "";
        bool lr = await up.OnLoadRecipe!("DEFAULT", panel, "");
        Console.WriteLine($"  → {(lr ? "OK" : "ERR: load recipe failed: " + up.LastError)}");
        if (!lr) { Cards("載入配方後"); return 0; }
        Console.WriteLine($"CF_GRAB_START（每片 {fpp} 張）");
        up.LastError = "";
        bool gs = await up.OnGrabStart!("40000");
        Console.WriteLine($"  → {(gs ? "OK" : "ERR: grab failed: " + up.LastError)}");
        if (!gs) { Cards("取像後"); return 0; }
        for (int t = 0; t < 40; t++)
        {
            await Task.Delay(500);
            var pr = (await svc.Connection.Grab.CheckHealthAsync())?["data"]?["panel_report"];
            if ((bool?)pr?["done"] == true) { Console.WriteLine($"  Grab panel_report：{pr?.ToJsonString()}"); break; }
        }
        Console.WriteLine("CF_GET_RESULT");
        var r = await up.OnGetResult!();
        Console.WriteLine(r.Ok ? $"  → OK|{(r.FilePaths.Length > 80 ? r.FilePaths[..80] + "…" : r.FilePaths)}|{r.DefectCounts}|{r.NotInspected}"
                               : $"  → ERR: result unavailable: {r.Error}");
        var s = (await svc.Connection.Ip.GetStatusAsync())?["data"];
        Console.WriteLine($"  IP panel_report：{s?["panel_report"]?.ToJsonString()}");
        Cards("取結果後");
        await svc.Connection.Grab.GrabStopAsync();
        return 0;
    }

    // ── 主機與網路 / 離線即時處理 / 降級運轉（2026-12-05）──
    // ---- 代理版本（STATUS agent_version / tools_rev；2026-12-05）----
    // 純解析 + 假代理 TCP round-trip；不連任何真機。
    private static async Task<int> AgentVersionTest()
    {
        int fail = 0;
        void Check(bool ok, string what) { Console.WriteLine($"  {(ok ? "PASS" : "FAIL")} {what}"); if (!ok) fail++; }
        JsonNode J(string q) => JsonNode.Parse(q.Replace('\'', '"'))!;

        var nw = AgentVersionInfo.From(J("{'agent_version':'e1122a620320','agent_protocol':'1','tools_rev':'4ccd51b','version':'9f00aa1'}"));
        Check(!nw.IsLegacy && nw.Display == "e1122a620320" && nw.ToolsRev == "4ccd51b" && nw.RepoVersion == "9f00aa1",
              $"新版代理：優先顯示 agent_version（{nw.Display}）");
        var old = AgentVersionInfo.From(J("{'agent_version':'1','version':'9f00aa1'}"));
        Check(old.IsLegacy && old.Display.Contains("舊版代理") && old.Display.Contains("9f00aa1") && old.ToolsRev == "",
              $"舊版代理（agent_version=\"1\"）→ 標舊版、退回 repo 版本（{old.Display}）");
        var bare = AgentVersionInfo.From(J("{'version':''}"));
        Check(bare.IsLegacy && bare.Display == "舊版代理", "沒有任何版本欄位 → 舊版代理");
        var nul = AgentVersionInfo.From(J("{'agent_version':'abc123def456','tools_rev':null,'version':123}"));
        Check(nul.ToolsRev == "" && nul.RepoVersion == "" && nul.Display == "abc123def456", "tools_rev=null、version 型別不對 → 不丟例外、視為空");
        Check(AgentVersionInfo.From(null).Display == "舊版代理", "STATUS 空白 → 不丟例外");

        Check(AgentVersionInfo.MismatchWarning(new[] { ("UpGrab", nw), ("DownGrab", nw) }) == "", "兩台同雜湊 → 無警告");
        var w1 = AgentVersionInfo.MismatchWarning(new[] { ("UpGrab", nw), ("DownGrab", old) });
        Check(w1.Contains("代理版本不一致") && w1.Contains("UpGrab e1122a620320") && w1.Contains("DownGrab 舊版代理"),
              $"一台新一台舊 → 警告點名（{w1}）");
        var other = AgentVersionInfo.From(J("{'agent_version':'0123456789ab'}"));
        Check(AgentVersionInfo.MismatchWarning(new[] { ("A", nw), ("B", other) }) != "", "雜湊不同 → 警告");
        Check(AgentVersionInfo.MismatchWarning(new[] { ("A", old) }) == "", "只有一台 → 不比");

        // 最新 / 落後：跟建置時嵌入的最新代理雜湊比（2026-12-05）
        const string latest = "e1122a620320";
        Check(nw.IsLatest(latest) == true && nw.LatestTag(latest) == "最新", "雜湊 = 最新 → 最新");
        Check(other.IsLatest(latest) == false && other.LatestTag(latest) == "⚠ 落後", "雜湊不同 → 落後");
        Check(old.IsLatest(latest) == false, "舊版代理（\"1\"）→ 落後");
        Check(nw.IsLatest("") is null && nw.LatestTag("") == "", "不知道最新版 → 不標");
        Check(AgentVersionInfo.From(J("{'agent_version':'E1122A620320'}")).IsLatest(latest) == true, "大小寫不同 → 仍算最新");
        Check(AgentVersionInfo.BehindWarning(new[] { ("UpGrab", nw), ("DownGrab", nw) }, latest) == "", "全部最新 → 無警告");
        var bw = AgentVersionInfo.BehindWarning(new[] { ("UpGrab", nw), ("DownGrab", other), ("spark-03", old) }, latest);
        Check(bw.Contains("代理不是最新版") && bw.Contains("DownGrab 0123456789ab") && bw.Contains("spark-03 舊版代理") && !bw.Contains("UpGrab"),
              $"落後的才點名（{bw}）");
        Check(AgentVersionInfo.BehindWarning(new[] { ("A", other) }, latest) != "", "只有一台也比（跟最新版比，不是互比）");
        Check(AgentVersionInfo.BehindWarning(new[] { ("A", nw), ("B", other) }, "") == AgentVersionInfo.MismatchWarning(new[] { ("A", nw), ("B", other) }),
              "沒嵌入最新雜湊 → 退回各台互比");
        // 嵌入的雜湊 = repo 裡 tools/node_agent/cfaoi_agent.py 的 sha256 前 12 碼（找得到 repo 才比）
        var exp = AgentVersionInfo.ExpectedHash;
        Check(exp.Length == 12 && exp.All(Uri.IsHexDigit), $"建置時已嵌入最新代理雜湊（{(exp == "" ? "空" : exp)}）");
        string? agentPy = null;
        for (var d = new DirectoryInfo(AppContext.BaseDirectory); d is not null && agentPy is null; d = d.Parent)
        {
            var f = Path.Combine(d.FullName, "tools", "node_agent", "cfaoi_agent.py");
            if (File.Exists(f)) agentPy = f;
        }
        if (agentPy is null) Console.WriteLine("  SKIP 找不到 repo 的 cfaoi_agent.py（發佈包），不比對檔案雜湊");
        else
        {
            var sha = Convert.ToHexString(System.Security.Cryptography.SHA256.HashData(File.ReadAllBytes(agentPy))).ToLowerInvariant()[..12];
            Check(sha == exp, $"嵌入雜湊 = 目前 cfaoi_agent.py 的 sha256[:12]（{sha}）");
        }

        // 系統狀態頁服務列（2026-12-05 實機預演：spark-03 只有使用者層 cfaoi-ip-manual，production/offline 沒裝）
        {
            var vm = new CfAoiControl.ViewModels.NodeAgentsViewModel(AppServices.Build());
            var sp3 = new CfAoiControl.ViewModels.AgentNodeItem(vm, new AgentConfig { Name = "spark-03", Role = "ip", Host = "127.0.0.1", Port = 1 });
            double now = DateTimeOffset.UtcNow.ToUnixTimeMilliseconds() / 1000.0;
            JsonNode St(string services) => J("{'hostname':'spark-03','agent_version':'e1122a620320','time_epoch':" +
                now.ToString(System.Globalization.CultureInfo.InvariantCulture) + ",'services':" + services + "}");
            const string notProd = "{'unit':'cfaoi-ip-production','scope':'system','label':'IP 生產（rdma-process）','installed':false,'active':'inactive','enabled':''}";
            const string notOff  = "{'unit':'cfaoi-ip-offline','scope':'system','label':'IP 調參（offline-tcp）','installed':false,'active':'inactive','enabled':''}";
            const string manual  = "{'unit':'cfaoi-ip-manual','scope':'user','label':'IP 手動 / 實驗','installed':true,'active':'active','enabled':'disabled','restarts':0}";
            sp3.Apply(St($"[{notProd},{notOff},{manual}]"), now);
            Check(sp3.Services.Count == 1 && sp3.Services[0].Unit == "cfaoi-ip-manual",
                  $"installed=false 的服務不列，只剩 cfaoi-ip-manual（{string.Join(",", sp3.Services.Select(x => x.Unit))}）");
            var m = sp3.Services.FirstOrDefault();
            Check(m is not null && m.Label == "IP 手動 / 實驗" && m.IsActive && m.StateText.StartsWith("運作中"),
                  $"cfaoi-ip-manual 正常列出、運作中（{m?.StateText}）");
            Check(m is not null && !m.CanSwitch && m.RestartCommand.CanExecute(null) && m.ShowLogsCommand.CanExecute(null)
                  && m.StartCommand.CanExecute(null) && m.StopCommand.CanExecute(null),
                  "manual：有啟動 / 停止 / 重啟 / 看 log，沒有「切到此模式」");
            Check(sp3.ServicesHealthy, "只有 manual 在跑 → IP 節點仍算健康（有一個服務在跑）");

            // 舊代理沒有 installed 欄位 → 照舊列出；production / offline 有「切到此模式」
            var sp2 = new CfAoiControl.ViewModels.AgentNodeItem(vm, new AgentConfig { Name = "spark-02", Role = "ip", Host = "127.0.0.1", Port = 1 });
            sp2.Apply(St("[{'unit':'cfaoi-ip-production','label':'IP 生產','active':'active','enabled':'enabled'}," +
                         "{'unit':'cfaoi-ip-offline','label':'IP 調參','active':'inactive','enabled':'disabled'}]"), now);
            Check(sp2.Services.Count == 2 && sp2.Services.All(x => x.CanSwitch),
                  "舊代理（無 installed 欄位）→ 照舊列出，生產 / 調參有「切到此模式」");

            // 之後裝上 production → 出現；manual 被移除安裝 → 從列上拿掉
            sp3.Apply(St($"[{notProd.Replace("'installed':false", "'installed':true")},{notOff},{manual.Replace("'installed':true", "'installed':false")}]"), now);
            Check(sp3.Services.Count == 1 && sp3.Services[0].Unit == "cfaoi-ip-production" && sp3.Services[0].CanSwitch,
                  $"安裝狀態改變 → 列表跟著變（{string.Join(",", sp3.Services.Select(x => x.Unit))}）");
            Check(!CfAoiControl.ViewModels.AgentServiceItem.IsInstalled(J("{'installed':false}")) && CfAoiControl.ViewModels.AgentServiceItem.IsInstalled(J("{}"))
                  && CfAoiControl.ViewModels.AgentServiceItem.IsInstalled(J("{'installed':'?'}")), "IsInstalled：false 才算沒裝；缺欄位 / 型別不對 → 當作已安裝");
        }

        // 假代理 TCP round-trip：AgentClient.StatusAsync → AgentVersionInfo
        var l = new System.Net.Sockets.TcpListener(System.Net.IPAddress.Loopback, 0);
        l.Start();
        var port = ((System.Net.IPEndPoint)l.LocalEndpoint).Port;
        var srv = Task.Run(async () =>
        {
            using var c = await l.AcceptTcpClientAsync();
            using var ns = c.GetStream();
            var rd = new StreamReader(ns, System.Text.Encoding.UTF8);
            var req = JsonNode.Parse((await rd.ReadLineAsync())!)!;
            var resp = new JsonObject { ["seq"] = (int?)req["seq"] ?? 0, ["status"] = "OK",
                ["data"] = J("{'hostname':'UpGrab','agent_version':'e1122a620320','agent_protocol':'1','tools_rev':'4ccd51b','version':'9f00aa1'}") };
            await ns.WriteAsync(System.Text.Encoding.UTF8.GetBytes(resp.ToJsonString() + "\n"));
        });
        try
        {
            var st = await new AgentClient("127.0.0.1", port).StatusAsync();
            var v = AgentVersionInfo.From(st);
            Check(v.Display == "e1122a620320" && v.ToolsRev == "4ccd51b" && v.RepoVersion == "9f00aa1",
                  "假代理 STATUS（TCP）→ agent_version / tools_rev / version 正確");
            await srv;
        }
        finally { l.Stop(); }

        Console.WriteLine(fail == 0 ? "✓ agentver 全數通過" : $"✗ agentver 失敗 {fail} 項");
        return fail == 0 ? 0 : 1;
    }

    private static async Task<int> HostsTest()
    {
        int fail = 0;
        void Check(bool ok, string what) { Console.WriteLine($"  {(ok ? "PASS" : "FAIL")} {what}"); if (!ok) fail++; }
        var calls = new System.Collections.Concurrent.ConcurrentQueue<string>();
        // 持久連線假節點（Grab / IP 用）與短連線假代理共用同一個伺服器寫法
        (System.Net.Sockets.TcpListener l, int port) Fake(string tag, Func<string, JsonNode, JsonObject> handle)
        {
            var l = new System.Net.Sockets.TcpListener(System.Net.IPAddress.Loopback, 0);
            l.Start();
            _ = Task.Run(async () =>
            {
                while (true)
                {
                    System.Net.Sockets.TcpClient cli;
                    try { cli = await l.AcceptTcpClientAsync(); } catch { return; }
                    _ = Task.Run(async () =>
                    {
                        using var c = cli;
                        using var ns = c.GetStream();
                        var rd = new System.IO.StreamReader(ns, System.Text.Encoding.UTF8);
                        while (await rd.ReadLineAsync() is { } line && line.Length > 0)
                        {
                            var req = JsonNode.Parse(line)!;
                            var cmd = (string?)req["cmd"] ?? "";
                            var prm = req["params"] ?? new JsonObject();
                            calls.Enqueue($"{tag}:{cmd}:{prm.ToJsonString()}");
                            var resp = handle(cmd, prm);
                            resp["seq"] = (int?)req["seq"] ?? 0;
                            await ns.WriteAsync(System.Text.Encoding.UTF8.GetBytes(resp.ToJsonString() + "\n"));
                        }
                    });
                }
            });
            return (l, ((System.Net.IPEndPoint)l.LocalEndpoint).Port);
        }
        JsonNode J(string q) => JsonNode.Parse(q.Replace('\'', '"'))!;
        JsonObject Ok(JsonNode? data = null) => new() { ["status"] = "OK", ["data"] = data ?? new JsonObject() };
        // 上排 Grab：CCD01–03 綁在它，但只列舉到 01、03（02 缺）
        var (lg, pg) = Fake("grabA", (cmd, p) => cmd switch
        {
            "LIST_CAMERAS" => new JsonObject { ["status"] = "OK", ["cameras"] = new JsonArray(
                new JsonObject { ["cam_id"] = 1, ["bound"] = true, ["ccd_id"] = "CCD01" },
                new JsonObject { ["cam_id"] = 3, ["bound"] = true, ["ccd_id"] = "CCD03" }) },
            _ => new JsonObject { ["status"] = "OK" },
        });
        var (lgb, pgb) = Fake("grabB", (cmd, p) => new JsonObject { ["status"] = "OK", ["cameras"] = new JsonArray() });
        var (li, pi) = Fake("ipA", (cmd, p) => new JsonObject { ["status"] = "OK" });
        var agentJson = new Dictionary<string, Func<string, JsonNode, JsonObject>>
        {
            ["UpGrab"] = (cmd, p) => cmd switch
            {
                "STATUS" => Ok(J("{'hostname':'UpGrab','services':[{'unit':'cfaoi-grab','label':'Grab 取像','active':'active'}],'timesync':{'synced':true},'disk':{'used_pct':40}}")),
                "RESOURCE" => Ok(new JsonObject { ["cpu_pct"] = 12.0, ["mem_used_pct"] = 30.0 }),
                "NETINFO" => Ok(J("{'interfaces':[{'name':'enp3s0','ipv4':['192.168.10.21/24'],'mtu':1500,'speed_mbps':2500,'operstate':'up'}, {'name':'enp1s0f0np0','ipv4':['192.168.3.2/24'],'mtu':1500,'speed_mbps':100000,'operstate':'up'}],'conflicts':[]}")),
                "NETTEST" => Ok(J("{'results':[{'host':'x','ok':true,'avg_ms':0.4}]}")),
                _ => Ok(new JsonObject { ["cams"] = 3 }),
            },
            ["DownGrab"] = (cmd, p) => cmd == "NETTEST" ? Ok(J("{'results':[{'host':'x','ok':true,'avg_ms':0.5}]}")) : Ok(new JsonObject { ["cams"] = 1 }),
            ["SparkA"] = (cmd, p) => cmd == "RESOURCE" ? Ok(new JsonObject { ["mem_used_pct"] = 40.0, ["cpu_pct"] = 20.0 }) : Ok(),
            ["SparkB"] = (cmd, p) => Ok(),
        };
        var agentPorts = new Dictionary<string, int>();
        var listeners = new List<System.Net.Sockets.TcpListener> { lg, lgb, li };
        foreach (var (name, h) in agentJson) { var (l, port) = Fake(name, h); agentPorts[name] = port; listeners.Add(l); }

        var tmp = System.IO.Path.Combine(System.IO.Path.GetTempPath(), "cfaoi_hosts_" + Guid.NewGuid().ToString("N")[..8]);
        System.IO.Directory.CreateDirectory(tmp);
        System.IO.File.WriteAllText(System.IO.Path.Combine(tmp, "appsettings.json"), "{}");
        var svc = AppServices.Build();
        svc.Config.ActiveIpNode = "IpSpark";
        svc.Config.Nodes["IpSpark"] = new NodeConfig { Host = "127.0.0.1", Port = pi };
        svc.Config.Nodes["IpSpark2"] = new NodeConfig { Host = "127.0.0.2", Port = 1 };
        svc.Config.Nodes["GrabA"] = new NodeConfig { Host = "127.0.0.1", Port = pg };
        svc.Config.Nodes["GrabB"] = new NodeConfig { Host = "127.0.0.1", Port = pgb };
        svc.Config.ExtraIpNodes.Clear(); svc.Config.ExtraIpNodes.Add("IpSpark2");
        svc.Config.ExtraGrabNodes.Clear(); svc.Config.ExtraGrabNodes.Add("GrabB");
        svc.Config.Agents.Clear();
        svc.Config.Agents.Add(new AgentConfig { Name = "UpGrab", Role = "grab", Host = "127.0.0.1", Port = agentPorts["UpGrab"] });
        svc.Config.Agents.Add(new AgentConfig { Name = "DownGrab", Role = "grab", Host = "127.0.0.3", Port = agentPorts["DownGrab"] });
        svc.Config.Agents.Add(new AgentConfig { Name = "SparkA", Role = "ip", Host = "127.0.0.1", Port = agentPorts["SparkA"] });
        svc.Config.Agents.Add(new AgentConfig { Name = "SparkB", Role = "ip", Host = "127.0.0.2", Port = agentPorts["SparkB"] });
        svc.Config.Grab.BypassCcds = new List<int>();
        svc.Connection.ConfigureForTest(TimeSpan.FromMilliseconds(400), TimeSpan.FromMilliseconds(400), 2, 150);
        svc.Connection.Start(svc.Config);
        var vm = new ViewModels.SetupViewModel(svc, new[] { ("UpGrab", new Controllers.AgentClient("127.0.0.1", agentPorts["UpGrab"])),
                                                             ("DownGrab", new Controllers.AgentClient("127.0.0.1", agentPorts["DownGrab"])) },
                                               System.IO.Path.Combine(tmp, "config", "setup.json"))
        { ConfigBasePath = tmp };
        vm.AgentOverride = n => agentPorts.TryGetValue(n, out var port) ? new Controllers.AgentClient("127.0.0.1", port) : null;
        vm.Model.Sparks[1].AltRdmaDest = "";
        vm.Model.Sparks[0].AltRdmaDest = "127.0.0.1:18516";
        vm.Model.Slot(1)!.Mac = "aa"; vm.Model.Slot(2)!.Mac = "bb"; vm.Model.Slot(3)!.Mac = "cc";
        foreach (var c in new[] { 1, 2, 3 }) vm.Model.Slot(c)!.Grab = "UpGrab";
        vm.PublishNodeMaps();
        Check(svc.NodeLabels["GrabB"] == "下Grab" && svc.NodeLabels["IpSpark2"] == "下ip" && svc.NodeAgents["IpSpark"] == "SparkA",
              $"節點名 → 人話 / 代理（{svc.NodeLabels["IpSpark2"]}）");
        await Task.Delay(1200);
        Check(svc.Connection.IsNodeConnected("GrabA") && svc.Connection.IsNodeConnected("GrabB") && svc.Connection.AllGrabs().Count() == 2,
              "兩台 Grab 都連上（GrabA + ExtraGrabNodes）");

        Console.WriteLine("hosts：⓪ 主機卡片");
        var card = new ViewModels.HostCardItem(vm, "上排 Grab", "UpGrab", "GrabA", Avalonia.Media.Brushes.Blue);
        await card.LoadAsync(new Controllers.AgentClient("127.0.0.1", agentPorts["UpGrab"]));
        Check(card.Online && card.Nics.Count == 2 && card.ResourceText.Contains("CPU 12%"), $"網口 {card.Nics.Count}、{card.ResourceText}");
        Check(card.Nics[1].Use.StartsWith("RDMA") && card.Nics[1].Check.Contains("MTU 應為 9000") && card.Nics[0].Check == "✓",
              $"RDMA 網口 MTU 1500 → 提醒（{card.Nics[1].Check}）");

        Console.WriteLine("hosts：離線即時處理（P01）");
        var mon = new Controllers.ProductionMonitor(svc);
        mon.OnHeartbeatMissed("IpSpark2", 1);
        mon.OnLinkChanged("IpSpark2", false);
        await Task.Delay(4000);
        var p01 = svc.Issues.Active.FirstOrDefault(i => i.Key == "P01:IpSpark2");
        Check(p01 is not null && p01.Title.StartsWith("下ip"), $"開 P01 卡（{p01?.Title}）");
        Check(p01 is not null && p01.Timeline.Any(t => t.Contains("第 1 次")) && p01.Timeline.Any(t => t.Contains("判離線")), "即時紀錄：第 1 次沒回應 → 判離線");
        Check(p01 is not null && p01.What.Contains("①") && p01.Steps.Any(s => s.Action.StartsWith("degrade:spark:")), $"自動三項檢查 + 降級選項（{p01?.What}）");
        svc.Issues.Resolve("P01:IpSpark2");
        var mon2 = new Controllers.ProductionMonitor(svc, TimeSpan.Zero);
        await mon2.TickAsync();
        Check(svc.Issues.Active.FirstOrDefault(i => i.Key == "P01:IpSpark2")?.Timeline.Any(t => t.Contains("啟動")) == true,
              "Control 啟動時就連不上的節點 → 寬限期後也開離線卡");
        var up = new Controllers.UpstreamServer(0);
        Controllers.UpstreamWiring.Bind(up, svc);
        svc.PendingReload["IpSpark"] = DateTime.Now;
        var (rok, rerr) = up.OnReady!();
        Check(!rok && rerr.Contains("剛恢復連線"), $"恢復後配方還沒重送 → 未就緒（{rerr}）");
        svc.PendingReload.Clear();

        Console.WriteLine("hosts：降級 A 停用相機");
        var planA = await vm.Degrade.PlanDisableCamsAsync();
        Check(planA.Cams.SequenceEqual(new[] { 2 }), $"找出缺的相機：{string.Join(",", planA.Cams)}");
        svc.LastLoad = ("DEFAULT", "P1");
        var (okA, msgA) = await vm.Degrade.DisableCamsAsync(planA.Cams);
        Check(okA && svc.Config.Grab.BypassCcds.SequenceEqual(new[] { 2 }), $"停用 CCD02（{msgA}）");
        Check(calls.Any(c => c.StartsWith("grabA:GRAB_ARM:") && c.Contains("\"disabled\":[2]")), "重新預熱帶 disabled=[2]");
        var appj = JsonNode.Parse(System.IO.File.ReadAllText(System.IO.Path.Combine(tmp, "appsettings.json")))!;
        Check(appj["Grab"]?["BypassCcds"]?.AsArray().Count == 1, "停用清單寫回 appsettings");
        await vm.Degrade.EnableCamAsync(2);
        Check(svc.Config.Grab.BypassCcds.Count == 0, "恢復 CCD02");

        Console.WriteLine("hosts：降級 C 單 Spark");
        var planC = await vm.Degrade.PlanSingleSparkAsync("IpSpark2");
        Check(planC.AliveNode == "IpSpark" && planC.Checks.Any(c => c.Name.Contains("第二個接收埠") && c.Ok), "活著的 Spark 有第二個接收埠");
        Check(planC.LoadText.Contains("55 台") && planC.LoadText.Contains("%"), $"負載預估（{planC.LoadText}）");
        Check(planC.CanExecute, $"檢查全部通過（{string.Join("；", planC.Checks.Select(c => $"{c.Name}:{c.Ok}"))}）");
        var (okC, msgC) = await vm.Degrade.ExecuteSingleSparkAsync(planC);
        Check(okC && svc.Connection.Suspended.ContainsKey("IpSpark2") && svc.Connection.AllIps().All(x => x.Name != "IpSpark2"), $"切換：暫停 IpSpark2（{msgC}）");
        Check(calls.Any(c => c.StartsWith("DownGrab:ROUTES:") && c.Contains("127.0.0.1:18516")) && calls.Any(c => c.StartsWith("DownGrab:SERVICE:") && c.Contains("restart")),
              "下排 Grab 路由改到第二個接收埠並重啟");
        var (_, rerr2) = up.OnReady!();
        Check(!rerr2.Contains("IpSpark2"), $"暫停的節點不擋就緒（{rerr2}）");
        var (okR, msgR) = await vm.Degrade.RestoreAsync();
        Check(okR && !svc.Connection.Suspended.ContainsKey("IpSpark2") && !vm.Degrade.Active, $"恢復正常配置（{msgR}）");

        Console.WriteLine("hosts：降級 B 單 Grab（沒設接替程式 → 擋下）");
        var planB = await vm.Degrade.PlanSingleGrabAsync("GrabB");
        Check(!planB.CanExecute && planB.Checks.Any(c => c.Name == "接替用的取像程式" && !c.Ok), "沒設定接替程式 → 不能切換");

        foreach (var l in listeners) l.Stop();
        try { System.IO.Directory.Delete(tmp, true); } catch { }
        Console.WriteLine(fail == 0 ? "✓ hosts 全部通過" : $"✗ hosts {fail} 項失敗");
        return fail == 0 ? 0 : 1;
    }

    private static async Task<int> MultiIpTest()
    {
        int fail = 0;
        void Check(bool ok, string what) { Console.WriteLine($"  {(ok ? "PASS" : "FAIL")} {what}"); if (!ok) fail++; }
        (System.Net.Sockets.TcpListener l, System.Collections.Concurrent.ConcurrentQueue<string> got) FakeIp(string tag, string[] folders, bool reject)
        {
            var l = new System.Net.Sockets.TcpListener(System.Net.IPAddress.Loopback, 0);
            l.Start();
            var got = new System.Collections.Concurrent.ConcurrentQueue<string>();
            _ = Task.Run(async () =>
            {
                using var cli = await l.AcceptTcpClientAsync();
                using var ns = cli.GetStream();
                var rd = new System.IO.StreamReader(ns, System.Text.Encoding.UTF8);
                while (await rd.ReadLineAsync() is { } line && line.Length > 0)
                {
                    var req = JsonNode.Parse(line)!;
                    var cmd = (string?)req["cmd"] ?? "";
                    got.Enqueue(cmd);
                    var seq = (int?)req["seq"] ?? 0;
                    JsonObject resp = cmd switch
                    {
                        "LOAD_RECIPE" when reject => new JsonObject { ["seq"] = seq, ["status"] = "ERR", ["error"] = $"{tag} 拒絕" },
                        "LIST_DEFECT_FOLDERS" => new JsonObject
                        {
                            ["seq"] = seq, ["status"] = "OK",
                            ["folders"] = new JsonArray(folders.Select(f => (JsonNode)new JsonObject { ["folder_name"] = f, ["defect_count"] = 2 }).ToArray()),
                        },
                        _ => new JsonObject { ["seq"] = seq, ["status"] = "OK" },
                    };
                    await ns.WriteAsync(System.Text.Encoding.UTF8.GetBytes(resp.ToJsonString() + "\n"));
                }
            });
            return (l, got);
        }
        async Task<(AppServices svc, System.Net.Sockets.TcpListener a, System.Net.Sockets.TcpListener b,
                    System.Collections.Concurrent.ConcurrentQueue<string> ga, System.Collections.Concurrent.ConcurrentQueue<string> gb)> Setup(bool rejectB)
        {
            var (la, ga) = FakeIp("A", new[] { "CCD01_000000_DEFAULT", "CCD02_000001_DEFAULT" }, false);
            var (lb, gb) = FakeIp("B", new[] { "CCD30_000000_DEFAULT" }, rejectB);
            var svc = AppServices.Build();
            await svc.Connection.Ip.ConnectAsync("127.0.0.1", ((System.Net.IPEndPoint)la.LocalEndpoint).Port);
            var link = new Controllers.ConnectionManager.IpNodeLink { Name = "IpSpark2", Connected = true };
            svc.Connection.ExtraIps.Add(link);
            await link.Client.ConnectAsync("127.0.0.1", ((System.Net.IPEndPoint)lb.LocalEndpoint).Port);
            svc.Config.Grab.BypassCcds = new List<int> { 5 };
            return (svc, la, lb, ga, gb);
        }

        Console.WriteLine("multiip：兩台 IP 都收 LOAD_RECIPE、結果合併");
        var (s1, a1, b1, ga1, gb1) = await Setup(false);
        var (ok, err) = await Controllers.UpstreamWiring.LoadRecipeAllAsync(s1, "DEFAULT", "P1", "<Recipe/>", null);
        Check(ok && ga1.Contains("LOAD_RECIPE") && gb1.Contains("LOAD_RECIPE"), $"LOAD_RECIPE 送到兩台（{err}）");
        var up = new Controllers.UpstreamServer(0);
        Controllers.UpstreamWiring.Bind(up, s1);
        var res = await up.OnGetResult!();
        Check(res.FilePaths == "CCD01,CCD02,CCD30" && res.DefectCounts == "2,2,2",
              $"CF_GET_RESULT 合併兩台結果夾（{res.FilePaths} | {res.DefectCounts}）");
        Check(res.NotInspected == "CCD05", "第 3 參數仍回略過清單");
        a1.Stop(); b1.Stop();

        Console.WriteLine("multiip：第二台拒絕 → 整筆失敗、寫明哪台");
        var (s2, a2, b2, _, _) = await Setup(true);
        var (ok2, err2) = await Controllers.UpstreamWiring.LoadRecipeAllAsync(s2, "DEFAULT", "P2", "<Recipe/>", null);
        Check(!ok2 && err2.Contains("IpSpark2") && err2.Contains("B 拒絕"), $"一台拒絕 → 失敗（{err2}）");
        a2.Stop(); b2.Stop();

        Console.WriteLine(fail == 0 ? "multiip 全部通過" : $"multiip {fail} 項失敗");
        return fail == 0 ? 0 : 1;
    }

    // ── 自動調整實機：連真的 Spark 節點代理跑一輪（不改正式配方 / appsettings：配方與設定寫到暫存目錄）
    //    --selftest autotune-live <host> <port> <Spark 上的玻璃資料夾> <IP04,IP16> [budget_sec]
    private static async Task<int> AutotuneLiveTest(string[] rest)
    {
        if (rest.Length < 4) { Console.WriteLine("用法：--selftest autotune-live <host> <port> <glass_dir> <IP04,IP16> [budget_sec]"); return 2; }
        int fail = 0;
        void Check(bool ok, string what) { Console.WriteLine($"  {(ok ? "PASS" : "FAIL")} {what}"); if (!ok) fail++; }
        var tmp = System.IO.Path.Combine(System.IO.Path.GetTempPath(), "cfaoi_atlive_" + DateTime.Now.ToString("HHmmss"));
        System.IO.Directory.CreateDirectory(tmp);
        System.IO.File.WriteAllText(System.IO.Path.Combine(tmp, "appsettings.json"), "{}");
        var svc = AppServices.Build();
        svc.Config.Paths.RecipeDir = System.IO.Path.Combine(tmp, "recipes");
        svc.Config.Grab.BypassCcds = new List<int>();
        if (rest.Length > 4 && int.TryParse(rest[4], out var bud)) svc.Config.Autotune.BudgetSec = bud;
        svc.RecipeStore.SelectedRecipe = "AT_LIVE";
        var cams = rest[3].Split(',').Select(c => int.Parse(c.Trim()[2..])).ToList();
        var vm = new ViewModels.AutotuneViewModel(svc, false) { GlassDir = rest[2], ConfigBasePath = tmp };
        vm.UseSingleNode("live", new Controllers.AgentClient(rest[0], int.Parse(rest[1])), cams);
        var sw = System.Diagnostics.Stopwatch.StartNew();
        await vm.StartRoundAsync(null);
        Check(vm.Running, $"開始一輪（{vm.StatusMessage}）");
        while (vm.Running && sw.Elapsed.TotalSeconds < svc.Config.Autotune.BudgetSec + 120)
        {
            await Task.Delay(2000);
            await vm.PollAsync();
            Console.WriteLine($"  … {vm.ElapsedText}  " + string.Join(" ", vm.Ccds.Select(c => $"{c.Id}:{c.Label}")));
        }
        Check(!vm.Running, $"本輪結束（{sw.Elapsed.TotalSeconds:0} s）");
        foreach (var c in vm.Ccds) Console.WriteLine($"  {c.Id} {c.StateText} 門檻 {c.ThText} 晶片 {c.RoiText} {c.Why}");
        var first = vm.Ccds.FirstOrDefault(c => c.NChips > 0);
        Check(first is not null, "至少一台有結果");
        if (first is not null)
        {
            vm.Selected = first;
            await vm.LoadReviewAsync(first);
            Check(vm.Detail is { Chips.Count: > 0 }, $"{first.Id} detail：{vm.Detail?.Chips.Count} 顆晶片、候選 {vm.Detail?.Candidates.Count}、曲線 {vm.Detail?.CurveDark.Count} 點");
            var p = await first.Node!.Client.AutotunePreviewAsync(first.RunId, first.Id);
            var jpg = Convert.FromBase64String(AtJson.S(p?["jpg_base64"]));
            Check(jpg.Length > 1000 && jpg[0] == 0xFF && jpg[1] == 0xD8, $"{first.Id} 縮圖 JPEG {jpg.Length} bytes、{AtJson.I(p?["width"])}×{AtJson.I(p?["height"])}");
            System.IO.File.WriteAllBytes(System.IO.Path.Combine(tmp, $"{first.Id}_preview.jpg"), jpg);
            vm.SelectChip(0);
            Check(vm.LiveCount.Length > 0, $"晶片 0 門檻 {vm.DarkTh:0.00}/{vm.BrightTh:0.00} → {vm.LiveCount}");
            vm.DarkTh = Math.Round(Math.Max(0.30, vm.DarkTh - 0.05), 2);
            vm.UseThresholdsCommand.Execute(null);
            var msw = System.Diagnostics.Stopwatch.StartNew();
            await vm.LoadMarksAsync(first);
            Check(vm.Marks.Count > 0, $"{first.Id} 對位 Mark 候選 {vm.Marks.Count} 個（{msw.Elapsed.TotalSeconds:0.0} s）：" +
                  string.Join("、", vm.Marks.Select(m => $"#{m.Mark.Rank} ({m.Mark.X},{m.Mark.PanelY}) 唯一性 {m.Mark.Uniq:0.00}{(m.Mark.Passed ? "✓" : "✗")}")));
            foreach (var m in vm.Marks)
                System.IO.File.WriteAllBytes(System.IO.Path.Combine(tmp, $"{first.Id}_mark{m.Mark.Rank}.png"), m.Mark.GoldenPng);
            if (vm.Marks.Count > 0) vm.SelectMarkCommand.Execute(vm.Marks[0]);
        }
        await vm.ApplyOnlineAsync();
        Console.WriteLine($"  {vm.ApplyMessage}");
        var camXml = svc.Recipes.LoadCamRecipeXmls("AT_LIVE");
        Check(camXml.Count == vm.Ccds.Count(c => c.Applied), $"每台配方檔 {camXml.Count} 台：{string.Join(",", camXml.Keys.Select(k => $"IP{k:00}"))}");
        if (first is not null && camXml.TryGetValue(first.CamId, out var x))
        {
            var r = new System.Xml.Serialization.XmlSerializer(typeof(RecipeModel)).Deserialize(new System.IO.StringReader(x)) as RecipeModel;
            Check(r?.DetectRoiList.Count == vm.Detail?.Chips.Count, $"{first.Id} 配方 DetectRoi {r?.DetectRoiList.Count} 個");
            Check(r?.AlignRoi.AlignEnable == true && r.AlignRoi.ReferX == first.Edits.Mark?.X &&
                  System.IO.File.Exists(System.IO.Path.Combine(svc.Recipes.RecipeFolder("AT_LIVE"), $"IP{first.CamId:00}", r.AlignRoi.PatternPath)),
                  $"{first.Id} 配方對位：AlignEnable、ReferX {r?.AlignRoi.ReferX} / ReferY {r?.AlignRoi.ReferY}、樣板 {r?.AlignRoi.PatternPath} 存在");
        }
        Console.WriteLine($"  暫存目錄（含縮圖與配方）：{tmp}");
        Console.WriteLine(fail == 0 ? "autotune-live 全部通過" : $"autotune-live {fail} 項失敗");
        return fail == 0 ? 0 : 1;
    }

    private static async Task<int> AgentsTest(SystemConfigModel cfg)
    {
        if (cfg.Agents.Count == 0) { Console.WriteLine("  appsettings 沒有 Agents"); return 1; }
        bool all = true;
        foreach (var a in cfg.Agents)
        {
            var c = new Controllers.AgentClient(a.Host, a.Port);
            Console.WriteLine($"  ── {a.Name}（{a.Role}，{a.Host}:{a.Port}）");
            try
            {
                var st = await c.StatusAsync();
                var svcs = st?["services"]?.AsArray().Select(x => $"{x?["unit"]}={x?["active"]}/{x?["enabled"]}").ToList() ?? new();
                bool okStatus = st?["role"]?.GetValue<string>() == a.Role && svcs.Count > 0;
                Console.WriteLine($"  STATUS: {(okStatus ? "PASS" : "FAIL")} host={st?["hostname"]} 代理={AgentVersionInfo.From(st).Display} tools={st?["tools_rev"]} repo={st?["version"]} " +
                                  $"校時={st?["timesync"]?["source"]} 服務=[{string.Join(", ", svcs)}]");
                var unit = st!["services"]![0]!["unit"]!.GetValue<string>();
                var logs = await c.LogsAsync(unit, 5);
                bool okLogs = (logs?["text"]?.GetValue<string>()?.Length ?? 0) > 0;
                Console.WriteLine($"  LOGS {unit}: {(okLogs ? "PASS" : "FAIL")}");
                var diag = await c.DiagAsync();
                var bytes = Convert.FromBase64String(diag?["base64"]?.GetValue<string>() ?? "");
                bool okDiag = bytes.Length > 100 && bytes[0] == 0x1f && bytes[1] == 0x8b;   // gzip magic
                Console.WriteLine($"  DIAG: {(okDiag ? "PASS" : "FAIL")} {diag?["filename"]} {bytes.Length / 1024}KB");
                bool okDeny;
                try { await c.ServiceAsync("ssh", "restart"); okDeny = false; }
                catch (Controllers.AgentException ex) { okDeny = ex.Message.Contains("不允許"); }
                Console.WriteLine($"  白名單擋非 cfaoi 服務: {(okDeny ? "PASS" : "FAIL")}");
                all &= okStatus && okLogs && okDiag && okDeny;
            }
            catch (Exception ex) { Console.WriteLine($"  ❌ {ex.Message}"); all = false; }
        }
        Console.WriteLine(all ? "✓ 節點代理：狀態/log/診斷包/白名單（L3 真代理）" : "✗ 不符");
        return all ? 0 : 1;
    }

    // 舊版對照 2026-12-06（A#6 命令重入 / A#10 缺對位樣板 / A#20 每台一筆）：不連任何節點
    private static async Task<bool> UpstreamParityChecks()
    {
        bool all = true;
        void Check(bool ok, string what) { Console.WriteLine($"  {(ok ? "✓" : "✗")} {what}"); if (!ok) all = false; }

        // A#20：結果夾依台合併
        var folders = System.Text.Json.Nodes.JsonNode.Parse(
            "[{\"folder_name\":\"CCD02_000001_R\",\"defect_count\":3},{\"folder_name\":\"CCD01_000001_R\",\"defect_count\":1}," +
            "{\"folder_name\":\"CCD02_000002_R\",\"defect_count\":4},{\"folder_name\":\"CCD10_000001_R\",\"defect_count\":0}]")!.AsArray();
        var (pp, cc) = Controllers.UpstreamWiring.PerCamSummary(folders);
        Check(pp == "CCD01,CCD02,CCD10" && cc == "1,7,0", $"CF_GET_RESULT 每台一筆、缺陷數加總（{pp} | {cc}）");
        {
            var withBad = System.Text.Json.Nodes.JsonNode.Parse(
                "[{\"folder_name\":\"CCD02_000001_R\",\"defect_count\":3},{\"folder_name\":\"CCD02_000002_R\",\"defect_count\":-1}," +
                "{\"folder_name\":\"CCD07_000001_R\",\"defect_count\":-1},{\"folder_name\":\"CCD07_000002_R\",\"defect_count\":-1}," +
                "{\"folder_name\":\"CCD10_000001_R\",\"defect_count\":0}]")!.AsArray();
            var ur = Controllers.UpstreamWiring.UnreadableCams(withBad);
            Check(ur.Count == 2 && ur[2] == 1 && ur[7] == 2 && !ur.ContainsKey(10),
                  $"結果檔讀不到（-1）的台與張數（{string.Join(",", ur.Select(kv => $"CCD{kv.Key:00}×{kv.Value}"))}）");
        }

        // A#10：配方要對位、樣板缺 → CF_LOAD_RECIPE 回失敗並列出哪台；樣板補上 → 不再擋（之後才會送 IP）
        var tmp = System.IO.Path.Combine(System.IO.Path.GetTempPath(), $"cfaoi_parity_{Environment.ProcessId}");
        try
        {
            var svc = AppServices.Build();
            svc.Config.Paths.RecipeDir = System.IO.Path.Combine(tmp, "recipes");
            svc.Config.ShareSetting.BypassAlignment = false;
            svc.Config.Grab.BypassCcds = new List<int>();
            svc.Recipes.EnsureRecipeExists("R1", "IP0");
            var cam = new Models.RecipeModel();
            cam.AlignRoi.AlignEnable = true; cam.AlignRoi.PatternPath = "golden.png";
            svc.Recipes.Save("R1", cam, "IP05");
            var up = new Controllers.UpstreamServer(0);
            Controllers.UpstreamWiring.Bind(up, svc);
            up.LastError = "";
            bool lr = await up.OnLoadRecipe!("R1", "P1", "");
            Check(!lr && up.LastError.Contains("align pattern not found: CCD05") && svc.Issues.Has("P07"),
                  $"配方要對位但 CCD05 樣板缺 → 回失敗 + P07（{up.LastError}）");
            svc.Config.Grab.BypassCcds = new List<int> { 5 };
            Check(svc.Recipes.MissingCamGoldens("R1", svc.Config.Grab.BypassCcds).Count == 0, "停用的台不檢查樣板");
            svc.Config.Grab.BypassCcds = new List<int>();
            System.IO.File.WriteAllBytes(System.IO.Path.Combine(RecipeService.ExpandPath(svc.Config.Paths.RecipeDir), "R1", "IP05", "golden.png"), new byte[] { 1 });
            Check(svc.Recipes.MissingCamGoldens("R1").Count == 0, "樣板補上 → 不再擋");
            up.LastError = "";
            lr = await up.OnLoadRecipe!("NOPE", "P1", "");
            Check(!lr && up.LastError == "recipe not found: NOPE" && !System.IO.Directory.Exists(System.IO.Path.Combine(svc.Config.Paths.RecipeDir, "NOPE")),
                  $"配方不存在 → 回失敗、不自動生成（{up.LastError}）");
        }
        finally { try { System.IO.Directory.Delete(tmp, true); } catch { } }

        // A#6：命令重入 → 第二則立刻 ERR busy；CF_READY 照回
        {
            var fp = new System.Net.Sockets.TcpListener(System.Net.IPAddress.Loopback, 0);
            fp.Start(); int port = ((System.Net.IPEndPoint)fp.LocalEndpoint).Port; fp.Stop();
            var server = new Controllers.UpstreamServer(port);
            var gate = new TaskCompletionSource();
            server.OnLoadRecipe = async (_, _, _) => { await gate.Task; return true; };
            server.Start();
            async Task<(System.IO.StreamReader R, System.IO.StreamWriter W, System.Net.Sockets.TcpClient C)> Open()
            {
                var c = new System.Net.Sockets.TcpClient();
                for (int i = 0; i < 40 && !c.Connected; i++) { try { await c.ConnectAsync("127.0.0.1", port); } catch { await Task.Delay(50); } }
                var st = c.GetStream();
                return (new System.IO.StreamReader(st, System.Text.Encoding.UTF8),
                        new System.IO.StreamWriter(st, new System.Text.UTF8Encoding(false)) { AutoFlush = true, NewLine = "\r\n" }, c);
            }
            var a = await Open(); var b = await Open();
            await a.W.WriteLineAsync("CF_LOAD_RECIPE|R|P|||||||0");
            await Task.Delay(200);
            await b.W.WriteLineAsync("CF_GET_RESULT");
            var busy = await b.R.ReadLineAsync() ?? "";
            await b.W.WriteLineAsync("CF_READY");
            var ready = await b.R.ReadLineAsync() ?? "";
            gate.SetResult();
            var first = await a.R.ReadLineAsync() ?? "";
            await b.W.WriteLineAsync("CF_GET_RESULT");
            var after = await b.R.ReadLineAsync() ?? "";
            a.C.Dispose(); b.C.Dispose(); server.Dispose();
            Check(busy.StartsWith("ERR") && busy.Contains("busy: already in CF_LOAD_RECIPE"), $"LOAD_RECIPE 執行中送 GET_RESULT → ERR busy（{busy}）");
            Check(ready.StartsWith("OK"), "執行中 CF_READY 不擋");
            Check(first.StartsWith("OK") && after.StartsWith("OK"), "第一則完成後下一則正常");
        }
        return all;
    }

    private static async Task<int> UpstreamTest()
    {
        // 假 IP server（loopback）：回 CHECK_HEALTH/LOAD_RECIPE OK、LIST_DEFECT_FOLDERS 兩夾
        var ipL = new System.Net.Sockets.TcpListener(System.Net.IPAddress.Loopback, 0);
        ipL.Start();
        int ipPort = ((System.Net.IPEndPoint)ipL.LocalEndpoint).Port;
        _ = Task.Run(async () =>
        {
            using var cli = await ipL.AcceptTcpClientAsync();
            using var ns = cli.GetStream();
            var rd = new System.IO.StreamReader(ns, System.Text.Encoding.UTF8);
            while (await rd.ReadLineAsync() is { } line && line.Length > 0)
            {
                var req = System.Text.Json.Nodes.JsonNode.Parse(line)!;
                var cmd = req["cmd"]!.GetValue<string>();
                var seq = (int?)req["seq"] ?? 0;
                string resp = cmd == "LIST_DEFECT_FOLDERS"
                    ? $"{{\"seq\":{seq},\"status\":\"OK\",\"folders\":[{{\"folder_name\":\"IP0_panelA_DEFAULT\",\"defect_count\":3}},{{\"folder_name\":\"IP1_panelB_DEFAULT\",\"defect_count\":5}}]}}"
                    : $"{{\"seq\":{seq},\"status\":\"OK\"}}";
                await ns.WriteAsync(System.Text.Encoding.UTF8.GetBytes(resp + "\n"));
                await ns.FlushAsync();
            }
        });

        var svc = AppServices.Build();
        await svc.Connection.Ip.ConnectAsync("127.0.0.1", ipPort);

        // 自起 UpstreamServer（取空閒 port，避免撞 8787）+ 真接線
        var fp = new System.Net.Sockets.TcpListener(System.Net.IPAddress.Loopback, 0);
        fp.Start(); int upPort = ((System.Net.IPEndPoint)fp.LocalEndpoint).Port; fp.Stop();
        var server = new Controllers.UpstreamServer(upPort);
        Controllers.UpstreamWiring.Bind(server, svc);
        server.Start();

        // 假上位機 client：送 CF_ 讀 9 參數回應
        System.Net.Sockets.TcpClient up = new();
        for (int i = 0; i < 20 && !up.Connected; i++)
        { try { await up.ConnectAsync("127.0.0.1", upPort); } catch { await Task.Delay(50); } }
        using var us = up.GetStream();
        var ur = new System.IO.StreamReader(us, System.Text.Encoding.UTF8);
        var uw = new System.IO.StreamWriter(us, new System.Text.UTF8Encoding(false)) { AutoFlush = true, NewLine = "\r\n" };
        async Task<string> Cmd(string l) { await uw.WriteLineAsync(l); return await ur.ReadLineAsync() ?? ""; }

        // CF_READY：節點未連線 → ERR（含原因）；心跳確認兩節點皆連上 → OK
        svc.Connection.IsGrabConnected = false; svc.Connection.IsIpConnected = false;
        var rNotReady = await Cmd("CF_READY");
        svc.Connection.IsGrabConnected = true;  svc.Connection.IsIpConnected = true;
        var rReady  = await Cmd("CF_READY");
        // 機況助手開著（診斷模式：大模型佔 Spark 記憶體）→ 節點都連上也要回未就緒；關掉 → 回 OK
        svc.DiagMode.Set(true, "診斷模式中（機況助手）");
        var rDiag   = await Cmd("CF_READY");
        svc.DiagMode.Set(false, "");
        var rBack   = await Cmd("CF_READY");
        var rCheck0 = await Cmd("CF_CHECK_ALIGN");   // 還沒 LOAD_RECIPE → ERR
        var rLoad   = await Cmd("CF_LOAD_RECIPE|DEFAULT|panelA|2026-06-19-00-00-00|||||||0");
        var rNoRcp  = await Cmd("CF_LOAD_RECIPE|NO_SUCH_RECIPE_X|panelA|2026-06-19-00-00-00|||||||0");
        var rGet    = await Cmd("CF_GET_RESULT");
        var rCheck  = await Cmd("CF_CHECK_ALIGN");
        var rSet    = await Cmd("CF_SET_ALIGN|Cs_AlignSet|1|2");
        var rSetBad = await Cmd("CF_SET_ALIGN|Cs_Aligning|1|2");
        var rSetEmpty = await Cmd("CF_SET_ALIGN||1|2");
        var rStop   = await Cmd("CF_STOP");
        await Task.Delay(50);
        bool lampGreen = svc.Connection.IsUpstreamConnected;   // 連上時 OnConnectedChanged→燈轉綠

        // XML 框（真上位機 / TcpIpClientSide 的實際格式，**無結尾字元**；2026-11-04 現場抓包、2026-12-03 補進 Control）：
        // 另開一條連線，兩則命令黏在同一段 TCP 送出，讀到兩個 </Response> 為止（3 秒沒回就是沒支援）。
        string rXml = "";
        using (var xc = new System.Net.Sockets.TcpClient())
        {
            await xc.ConnectAsync("127.0.0.1", upPort);
            var xs = xc.GetStream();
            var xreq = "<Request><Command>CF_LOAD_RECIPE</Command><Param1>DEFAULT</Param1><Param2>panelX</Param2>"
                     + "<Param3>2026-12-03-00-00-00</Param3><Param4></Param4><Param5></Param5><Param6></Param6>"
                     + "<Param7></Param7><Param8></Param8><Param9>0</Param9></Request>"
                     + "<Request><Command>CF_NOPE</Command></Request>";
            await xs.WriteAsync(System.Text.Encoding.UTF8.GetBytes(xreq));
            var xb = new byte[4096];
            var xsb = new System.Text.StringBuilder();
            using var xcts = new System.Threading.CancellationTokenSource(3000);
            try
            {
                while (xsb.ToString().Split("</Response>").Length - 1 < 2)
                {
                    int xn = await xs.ReadAsync(xb.AsMemory(0, xb.Length), xcts.Token);
                    if (xn <= 0) break;
                    xsb.Append(System.Text.Encoding.UTF8.GetString(xb, 0, xn));
                }
            }
            catch { /* 逾時 = 沒回 → 下面判 FAIL */ }
            rXml = xsb.ToString();
        }

        up.Dispose(); server.Dispose(); svc.Connection.Ip.Disconnect(); ipL.Stop();

        bool notReady = rNotReady.StartsWith("ERR") && rNotReady.Contains("Grab 未連線") && rNotReady.Contains("IP 未連線");
        bool ready = rReady.StartsWith("OK");
        bool diag  = rDiag.StartsWith("ERR") && rDiag.Contains("診斷模式") && rBack.StartsWith("OK");
        bool load  = rLoad.StartsWith("OK") && rNoRcp.StartsWith("ERR") && rNoRcp.Contains("recipe not found"); // A#9 不存在 → ERR
        bool get   = rGet.StartsWith("OK|IP0,IP1|3,5|"); // 每台一筆：台名 + 缺陷數（非 JSON）
        bool checkFail = rCheck.StartsWith("OK|Cs_AlignSet|0|0|");                      // 舊版對照 A#18：各台已自行對位
        bool setFail   = rSet.StartsWith("OK") && rSetBad.StartsWith("ERR") && rSetEmpty.StartsWith("ERR") && rCheck0.StartsWith("ERR"); // A#19 參數驗證同舊版
        bool stopFail  = rStop.StartsWith("ERR");                                     // #25 ★A 誠實失敗(offline 無取像可停)

        Console.WriteLine($"  CF_READY 節點未連線 → ERR+原因: {(notReady ? "PASS" : "FAIL")} (\"{rNotReady}\")");
        Console.WriteLine($"  CF_READY 兩節點連線 → OK: {(ready ? "PASS" : "FAIL")} (\"{rReady}\")");
        Console.WriteLine($"  CF_READY 診斷模式(機況助手開著) → ERR、關掉 → OK: {(diag ? "PASS" : "FAIL")} (\"{rDiag}\" / \"{rBack}\")");
        Console.WriteLine($"  CF_LOAD_RECIPE → OK(接 IP)、配方不存在 → ERR: {(load ? "PASS" : "FAIL")} (\"{rLoad}\" / \"{rNoRcp}\")");
        Console.WriteLine($"  CF_GET_RESULT → OK|path|count 非JSON: {(get ? "PASS" : "FAIL")} (\"{rGet}\")");
        Console.WriteLine($"  CF_CHECK_ALIGN 未載配方 → ERR、載後 → OK|Cs_AlignSet|0|0: {(checkFail ? "PASS" : "FAIL")} (\"{rCheck0}\" / \"{rCheck}\")");
        Console.WriteLine($"  CF_SET_ALIGN 合法 → OK、狀態錯 / P1 空 → ERR: {(setFail ? "PASS" : "FAIL")} (\"{rSet}\" / \"{rSetBad}\" / \"{rSetEmpty}\")");
        Console.WriteLine($"  CF_STOP → ERR 誠實失敗(offline 無取像可停): {(stopFail ? "PASS" : "FAIL")} (\"{rStop}\")");
        Console.WriteLine($"  上位機連線燈轉綠(OnConnectedChanged): {(lampGreen ? "PASS" : "FAIL")}");
        // 第一則 OK、九個 Param 都在且空值不自閉合；第二則未知命令 → ERR + 原因在 Param9；整段沒有任何換行
        bool xml = rXml.StartsWith("<Response><Result>OK</Result><Param1></Param1>")
                && rXml.Contains("<Param9></Param9></Response><Response><Result>ERR</Result>")
                && rXml.Contains("<Param9>unknown cmd: CF_NOPE</Param9></Response>")
                && !rXml.Contains('\n') && !rXml.Contains('\r');
        Console.WriteLine($"  XML 框（無結尾字元、兩則黏包）→ 兩個 <Response>: {(xml ? "PASS" : "FAIL")} (\"{rXml}\")");
        bool parity = await UpstreamParityChecks();
        bool ok = notReady && ready && diag && load && get && checkFail && setFail && stopFail && lampGreen && xml && parity;
        Console.WriteLine(ok ? "✓ 上位機 CF_：接線啟動+回呼接 IP+9參數交握；對位接上、缺配方 / 缺樣板 ERR、命令重入 busy、每台一筆；燈轉綠 (L2 in-process)"
                             : "✗ 不符");
        return ok ? 0 : 1;
    }

    // ---- 觸發鏈（37 CCD 軟體觸發設計）：CF_LOAD_RECIPE→Grab ARM 預熱、CF_GRAB_START→觸發、CF_STOP→teardown ----
    // 假 IP + 假 Grab server（loopback）驗 UpstreamWiring 真接線：命令轉送、參數傳遞（timeout_ms/
    // frames_per_panel）、Grab 離線時 CF_GRAB_START 誠實 ERR（決策 A 精神）。L2 in-process。
    private static async Task<int> GrabTriggerTest()
    {
        // 假 IP server：一律回 OK（LOAD_RECIPE 用）
        var ipL = new System.Net.Sockets.TcpListener(System.Net.IPAddress.Loopback, 0);
        ipL.Start();
        int ipPort = ((System.Net.IPEndPoint)ipL.LocalEndpoint).Port;
        _ = Task.Run(async () =>
        {
            using var cli = await ipL.AcceptTcpClientAsync();
            using var ns = cli.GetStream();
            var rd = new System.IO.StreamReader(ns, System.Text.Encoding.UTF8);
            while (await rd.ReadLineAsync() is { } line && line.Length > 0)
            {
                var req = System.Text.Json.Nodes.JsonNode.Parse(line)!;
                var seq = (int?)req["seq"] ?? 0;
                await ns.WriteAsync(System.Text.Encoding.UTF8.GetBytes($"{{\"seq\":{seq},\"status\":\"OK\"}}\n"));
                await ns.FlushAsync();
            }
        });

        // 假 Grab server：一律回 OK，並記錄收到的 (cmd, params)
        var received = new System.Collections.Concurrent.ConcurrentQueue<System.Text.Json.Nodes.JsonNode>();
        var grabL = new System.Net.Sockets.TcpListener(System.Net.IPAddress.Loopback, 0);
        grabL.Start();
        int grabPort = ((System.Net.IPEndPoint)grabL.LocalEndpoint).Port;
        _ = Task.Run(async () =>
        {
            using var cli = await grabL.AcceptTcpClientAsync();
            using var ns = cli.GetStream();
            var rd = new System.IO.StreamReader(ns, System.Text.Encoding.UTF8);
            while (await rd.ReadLineAsync() is { } line && line.Length > 0)
            {
                var req = System.Text.Json.Nodes.JsonNode.Parse(line)!;
                received.Enqueue(req);
                var seq = (int?)req["seq"] ?? 0;
                await ns.WriteAsync(System.Text.Encoding.UTF8.GetBytes($"{{\"seq\":{seq},\"status\":\"OK\"}}\n"));
                await ns.FlushAsync();
            }
        });

        var svc = AppServices.Build();
        svc.Config.Grab.FramesPerPanel = 27;   // 驗 frames_per_panel 由 config 傳遞
        await svc.Connection.Ip.ConnectAsync("127.0.0.1", ipPort);
        await svc.Connection.Grab.ConnectAsync("127.0.0.1", grabPort);

        var fp = new System.Net.Sockets.TcpListener(System.Net.IPAddress.Loopback, 0);
        fp.Start(); int upPort = ((System.Net.IPEndPoint)fp.LocalEndpoint).Port; fp.Stop();
        var server = new Controllers.UpstreamServer(upPort);
        Controllers.UpstreamWiring.Bind(server, svc);
        server.Start();

        System.Net.Sockets.TcpClient up = new();
        for (int i = 0; i < 20 && !up.Connected; i++)
        { try { await up.ConnectAsync("127.0.0.1", upPort); } catch { await Task.Delay(50); } }
        using var us = up.GetStream();
        var ur = new System.IO.StreamReader(us, System.Text.Encoding.UTF8);
        var uw = new System.IO.StreamWriter(us, new System.Text.UTF8Encoding(false)) { AutoFlush = true, NewLine = "\r\n" };
        async Task<string> Cmd(string l) { await uw.WriteLineAsync(l); return await ur.ReadLineAsync() ?? ""; }

        var rLoad  = await Cmd("CF_LOAD_RECIPE|DEFAULT|panelX|2026-07-21-00-00-00|||||||0");
        var rStart = await Cmd("CF_GRAB_START|12345");
        var rStop  = await Cmd("CF_STOP");
        await Task.Delay(50);
        // 手動預熱：只送 GRAB_ARM（不送 LOAD_RECIPE，panel_id 不變）
        int before = received.Count;
        var (preOk, preMsg) = await Controllers.UpstreamWiring.PreheatAsync(svc);
        var preCmds = string.Join(",", System.Linq.Enumerable.Select(System.Linq.Enumerable.Skip(received.ToArray(), before), c => c?["cmd"]?.GetValue<string>()));
        bool preheatOk = preOk && preCmds == "GRAB_ARM,CHECK_HEALTH";
        Console.WriteLine($"  手動預熱 → 只送 GRAB_ARM: {(preheatOk ? "PASS" : "FAIL")} ({preCmds}；{preMsg})");
        up.Dispose(); server.Dispose();
        svc.Connection.Ip.Disconnect(); svc.Connection.Grab.Disconnect();
        ipL.Stop(); grabL.Stop();
        var (preOff, preOffMsg) = await Controllers.UpstreamWiring.PreheatAsync(svc);
        Console.WriteLine($"  Grab 離線 → 手動預熱回失敗: {(!preOff ? "PASS" : "FAIL")} ({preOffMsg})");
        preheatOk &= !preOff;

        // 收到的 Grab 命令序列與參數
        var cmds = received.ToArray();
        string CmdAt(int i) => i < cmds.Length ? cmds[i]?["cmd"]?.GetValue<string>() ?? "" : "";
        var startNode = System.Linq.Enumerable.FirstOrDefault(cmds, c => c?["cmd"]?.GetValue<string>() == "GRAB_START");
        int? tMs = startNode?["params"]?["timeout_ms"]?.GetValue<int>();
        int? fpp = startNode?["params"]?["frames_per_panel"]?.GetValue<int>();
        var loadNode = System.Linq.Enumerable.FirstOrDefault(cmds, c => c?["cmd"]?.GetValue<string>() == "LOAD_RECIPE");
        string panel = loadNode?["params"]?["panel_id"]?.GetValue<string>() ?? "";

        bool seqOk   = CmdAt(0) == "LOAD_RECIPE" && CmdAt(1) == "GRAB_ARM" && CmdAt(2) == "GRAB_START" && CmdAt(3) == "GRAB_STOP";
        bool loadOk  = rLoad.StartsWith("OK") && panel == "panelX";
        bool startOk = rStart.StartsWith("OK") && tMs == 12345 && fpp == 27;
        bool stopOk  = rStop.StartsWith("OK");

        Console.WriteLine($"  Grab 收到命令序列 LOAD_RECIPE→GRAB_ARM→GRAB_START→GRAB_STOP: {(seqOk ? "PASS" : "FAIL")} ({string.Join(",", System.Linq.Enumerable.Select(cmds, c => c?["cmd"]?.GetValue<string>()))})");
        Console.WriteLine($"  CF_LOAD_RECIPE → OK + Grab panel_id=panelX: {(loadOk ? "PASS" : "FAIL")} (\"{rLoad}\")");
        Console.WriteLine($"  CF_GRAB_START|12345 → OK + timeout_ms=12345 + frames_per_panel=27: {(startOk ? "PASS" : "FAIL")} (\"{rStart}\", t={tMs}, fpp={fpp})");
        Console.WriteLine($"  CF_STOP → OK（GRAB_STOP teardown）: {(stopOk ? "PASS" : "FAIL")} (\"{rStop}\")");

        // 負案例：Grab 離線 → CF_GRAB_START 誠實 ERR（不假 OK）
        var svc2 = AppServices.Build();
        var fp2 = new System.Net.Sockets.TcpListener(System.Net.IPAddress.Loopback, 0);
        fp2.Start(); int upPort2 = ((System.Net.IPEndPoint)fp2.LocalEndpoint).Port; fp2.Stop();
        var server2 = new Controllers.UpstreamServer(upPort2);
        Controllers.UpstreamWiring.Bind(server2, svc2);
        server2.Start();
        System.Net.Sockets.TcpClient up2 = new();
        for (int i = 0; i < 20 && !up2.Connected; i++)
        { try { await up2.ConnectAsync("127.0.0.1", upPort2); } catch { await Task.Delay(50); } }
        using var us2 = up2.GetStream();
        var ur2 = new System.IO.StreamReader(us2, System.Text.Encoding.UTF8);
        var uw2 = new System.IO.StreamWriter(us2, new System.Text.UTF8Encoding(false)) { AutoFlush = true, NewLine = "\r\n" };
        await uw2.WriteLineAsync("CF_GRAB_START|40000");
        var rOffline = await ur2.ReadLineAsync() ?? "";
        up2.Dispose(); server2.Dispose();
        bool offlineOk = rOffline.StartsWith("ERR");
        Console.WriteLine($"  Grab 離線 → CF_GRAB_START 誠實 ERR: {(offlineOk ? "PASS" : "FAIL")} (\"{rOffline}\")");

        bool ok = seqOk && loadOk && startOk && stopOk && offlineOk && preheatOk;
        Console.WriteLine(ok ? "✓ 觸發鏈：CF_LOAD_RECIPE→ARM 預熱 + CF_GRAB_START→觸發(參數正確) + CF_STOP→teardown + 離線誠實 ERR (L2 in-process)"
                             : "✗ 不符");
        return ok ? 0 : 1;
    }

    // ---- #33 配方管理（Delete/SaveAll/開資料夾）+ #7 跨配方批次複製（暫存 RecipeDir 隔離，不碰真實配方）----
    private static int RecipeMgmtTest()
    {
        bool ok = true;
        var root = Path.Combine(Path.GetTempPath(), "cfaoi_recipemgmt");
        if (Directory.Exists(root)) Directory.Delete(root, true);
        Directory.CreateDirectory(root);
        var cfg = new SystemConfigModel();
        cfg.Paths.RecipeDir = root;
        var svc = new RecipeService(cfg, new LogService());
        var store = new RecipeStore(svc, new LogService(), new[] { "IP0", "IP1" });

        // RowStat 配方（M_AlgorithmWayCompare = Awc_RowStat）：讀得進來、送給 IP 的 XML 不掉欄、其他演算法的配方不多欄
        {
            const string rsXml = "<Recipe><M_AlignRoi><AlignEnable>false</AlignEnable></M_AlignRoi><DetectRoiList><DetectRoi>" +
                "<StartX>100</StartX><StartY>0</StartY><EndX>4000</EndX><EndY>5000</EndY>" +
                "<BrightThreshold>0.1</BrightThreshold><DarkThreshold>0.1</DarkThreshold><AlgorithmCompare>ROWSTAT</AlgorithmCompare>" +
                "<M_AlgorithmWayCompare>Awc_RowStat</M_AlgorithmWayCompare><PitchX>26</PitchX><PitchY>18</PitchY>" +
                "<PitchTableX>26.0112,26.0034,25.9987</PitchTableX><PitchTableW>8160</PitchTableW><RowStatFloor>3</RowStatFloor>" +
                "</DetectRoi></DetectRoiList><DetectIoiList /></Recipe>";
            var ser = new System.Xml.Serialization.XmlSerializer(typeof(RecipeModel));
            RecipeModel? rs = null;
            try { rs = ser.Deserialize(new StringReader(rsXml)) as RecipeModel; } catch (Exception ex) { Console.WriteLine("  RowStat 配方解析例外：" + ex.GetBaseException().Message); }
            var z = rs?.DetectRoiList.FirstOrDefault();
            bool rd = z is not null && z.AlgorithmWayCompare == AlgorithmWayCompare.Awc_RowStat && z.PitchTableX == "26.0112,26.0034,25.9987" &&
                      z.PitchTableW == 8160 && z.RowStatFloor == 3 && z.RowStatK is null && z.RowStatSigmaK is null;
            Console.WriteLine($"{(rd ? "✓" : "✗")} RowStat 配方讀得進來（Awc_RowStat、週期表、RowStatFloor 3；沒寫的欄 = 空）"); ok &= rd;
            var back = rs is null ? "" : svc.ToXmlString(rs);
            bool wr = back.Contains("<M_AlgorithmWayCompare>Awc_RowStat</M_AlgorithmWayCompare>") && back.Contains("<PitchTableX>26.0112,26.0034,25.9987</PitchTableX>") &&
                      back.Contains("<PitchTableW>8160</PitchTableW>") && back.Contains("<RowStatFloor>3</RowStatFloor>") &&
                      !back.Contains("RowStatK") && !back.Contains("RowStatSigmaK") && !back.Contains("nil");
            Console.WriteLine($"{(wr ? "✓" : "✗")} RowStat 配方送給 IP 的 XML 不掉欄、沒寫的欄不多寫"); ok &= wr;
            File.WriteAllText(Path.Combine(root, "rs_roundtrip.xml"), back);   // 給 IP 的 gate_verify 當參數：確認 Control 送出的 XML IP 載得進去
            svc.SaveCamRecipeXml("RS_T", 5, rsXml);
            bool cam = svc.LoadCamRecipeXmls("RS_T").Count == 1 && svc.MissingCamGoldens("RS_T").Count == 0;
            Console.WriteLine($"{(cam ? "✓" : "✗")} RowStat 每台配方可存、CF_LOAD_RECIPE 的樣板檢查不誤擋"); ok &= cam;
            var div = svc.ToXmlString(new RecipeModel { DetectRoiList = { new ZoneSettingModel { RowStatFloor = 3, PitchTableX = "1,2" } } });
            bool clean = !div.Contains("RowStat") && !div.Contains("PitchTable");
            Console.WriteLine($"{(clean ? "✓" : "✗")} 其他演算法的配方不會多出 RowStat 欄"); ok &= clean;
        }

        // 來源配方 SRC：PitchX=77 存到 IP0
        store.Select("SRC");
        store.PrimaryZone!.PitchX = 77;
        store.Save();

        // (#7) 批次複製 SRC → DST1/DST2（IP0）
        int copied = store.CopyParamsToMany(new[] { "DST1", "DST2" });
        var d1 = svc.Load(svc.RecipeXmlPath("DST1", "IP0")).DetectRoiList[0].PitchX;
        var d2 = svc.Load(svc.RecipeXmlPath("DST2", "IP0")).DetectRoiList[0].PitchX;
        bool copyOk = copied == 2 && d1 == 77 && d2 == 77;
        Console.WriteLine($"  #7 批次複製 SRC→DST1/DST2: copied={copied} DST1.PitchX={d1} DST2.PitchX={d2} → {(copyOk ? "PASS" : "FAIL")}");
        ok &= copyOk;

        // (#33 SaveAll) 目前 SRC（PitchX=88）存到所有 IP（IP0+IP1）
        store.Select("SRC");
        store.PrimaryZone!.PitchX = 88;
        store.SaveToAllIps();
        var ip1Pitch = svc.Load(svc.RecipeXmlPath("SRC", "IP1")).DetectRoiList[0].PitchX;
        bool allOk = File.Exists(svc.RecipeXmlPath("SRC", "IP0")) && File.Exists(svc.RecipeXmlPath("SRC", "IP1")) && ip1Pitch == 88;
        Console.WriteLine($"  #33 SaveAll→所有 IP: IP0存在={File.Exists(svc.RecipeXmlPath("SRC", "IP0"))} IP1.PitchX={ip1Pitch} → {(allOk ? "PASS" : "FAIL")}");
        ok &= allOk;

        // (#33 開資料夾) 路徑正確
        bool folderOk = store.RecipeFolder("SRC") == Path.Combine(root, "SRC") && Directory.Exists(store.RecipeFolder("SRC"));
        Console.WriteLine($"  #33 配方資料夾: {store.RecipeFolder("SRC")} 存在={Directory.Exists(store.RecipeFolder("SRC"))} → {(folderOk ? "PASS" : "FAIL")}");
        ok &= folderOk;

        // (#33 Delete) 刪 DST1 → 資料夾消失 + 清單移除
        store.DeleteRecipe("DST1");
        bool delOk = !Directory.Exists(Path.Combine(root, "DST1")) && !store.RecipeNames.Contains("DST1");
        Console.WriteLine($"  #33 Delete DST1: 資料夾消失={!Directory.Exists(Path.Combine(root, "DST1"))} 清單移除={!store.RecipeNames.Contains("DST1")} → {(delOk ? "PASS" : "FAIL")}");
        ok &= delOk;

        // 刪目前配方 → 退回 DEFAULT
        store.Select("DST2");
        store.DeleteRecipe("DST2");
        bool fallbackOk = store.SelectedRecipe == "DEFAULT";
        Console.WriteLine($"  #33 刪目前配方→退回 DEFAULT: SelectedRecipe={store.SelectedRecipe} → {(fallbackOk ? "PASS" : "FAIL")}");
        ok &= fallbackOk;

        Console.WriteLine(ok ? "✓ #33 配方管理(Delete/SaveAll/資料夾) + #7 批次複製 正確" : "✗ 不符");
        return ok ? 0 : 1;
    }

    // #16 Rule 改判 / #32 邊界略過 的「Control→IP recipe_saving 送出端」。
    //   (1) unit：RecipeSavingModel.BuildRecipeSavingJson 鍵名/值/型別/鍵數逐一對齊 IP control_server.cpp 解析端。
    //   (2) e2e（選填 <host> [port]）：用 *真* IpClient.LoadRecipeAsync(recipeSaving:..) 連真 IP，
    //       bypass_edge_x=100 使近左邊界缺陷被丟 → 缺陷數下降（證送出端到 IP 套用端整條打通）。
    private static async Task<int> RecipeSavingTest(string[] rest)
    {
        bool ok = true;

        // ---- (1) unit：JSON 契約 ----
        var m = new RecipeSavingModel
        {
            MaxSaveDefectCount = 123, SaveDefectWidth = 80, SaveDefectHeight = 90, MaxDefectCountPass = 555,
            BypassEdgeX = 100, BypassEdgeY = 60,
            ImageRuleEnable = true, MeanLowThreshold = 40.5, HdivWThreshold = 4.25, NgSizeThreshold = 4096.0,
        };
        var j = m.BuildRecipeSavingJson();
        var expect = new (string key, string val)[]
        {
            ("max_save_defect_count", "123"), ("save_defect_width", "80"), ("save_defect_height", "90"),
            ("max_defect_count_pass", "555"), ("bypass_edge_x", "100"), ("bypass_edge_y", "60"),
            ("image_rule_enable", "true"), ("mean_low_threshold", "40.5"), ("hdivw_threshold", "4.25"),
            ("ng_size_threshold", "4096"),
        };
        foreach (var (key, val) in expect)
        {
            bool match = j.ContainsKey(key) && j[key]!.ToJsonString() == val;
            ok &= match;
            Console.WriteLine($"  recipe_saving[{key}]={(j.ContainsKey(key) ? j[key]!.ToJsonString() : "<缺>")}" +
                              $"（期望 {val}）→ {(match ? "PASS" : "FAIL")}");
        }
        bool count10 = j.Count == 10;
        Console.WriteLine($"  recipe_saving 鍵數={j.Count}（期望 10，無漏無多）→ {(count10 ? "PASS" : "FAIL")}");
        ok &= count10;

        // ---- (2) e2e（選填）：連真 IP 驗 bypass 端到端 ----
        if (rest.Length >= 1)
        {
            string host = rest[0];
            int port = rest.Length >= 2 && int.TryParse(rest[1], out var p) ? p : 8200;
            Console.WriteLine($"\n  ── e2e：連真 IP {host}:{port}（bypass_edge_x=100 → 近左邊界缺陷被丟）──");
            const int W = 8192, H = 5000, PX = 26, PY = 19;
            var img = MakeEdgeDefectImage(W, H, PX, PY);
            string xml = EdgeRecipeXml(PX, PY);
            using var ip = new IpClient();
            await ip.ConnectAsync(host, port);
            int nNo = await CountWithSaving(ip, img, W, H, xml, "rs_nobypass",  new RecipeSavingModel());
            int nBy = await CountWithSaving(ip, img, W, H, xml, "rs_bypass100", new RecipeSavingModel { BypassEdgeX = 100 });
            bool e2eOk = nNo > 0 && nBy < nNo;
            Console.WriteLine($"  e2e: N(bypass=0)={nNo}  N(bypass_edge_x=100)={nBy}  → 丟 {nNo - nBy} 顆近邊界 → {(e2eOk ? "PASS" : "FAIL")}");
            ok &= e2eOk;
        }
        else
        {
            Console.WriteLine("  （未給 <host> → 略過 e2e；僅跑 JSON 契約 unit 測）");
        }

        Console.WriteLine(ok ? "✓ recipe_saving 送出端（#16/#32）JSON 契約 + e2e 正確" : "✗ 不符");
        return ok ? 0 : 1;
    }

    private static async Task<int> CountWithSaving(IpClient ip, byte[] img, int w, int h,
                                                   string xml, string panel, RecipeSavingModel saving)
    {
        var lr = await ip.LoadRecipeAsync("RS", panel, xml, recipeSaving: saving.BuildRecipeSavingJson());
        if (lr?["status"]?.GetValue<string>() != "OK")
            throw new InvalidOperationException($"LOAD_RECIPE 失敗：{lr?.ToJsonString()}");
        var resp = await ip.SendImageForReviewAsync(panel, 0, w, h, 0, img, last: true);
        if (resp?["status"]?.GetValue<string>() != "OK")
            throw new InvalidOperationException($"SEND_IMAGE 失敗：{resp?.ToJsonString()}");
        int n = 0;
        var rois = resp?["result"]?["RoiInfoList"]?.AsArray();
        if (rois != null)
            foreach (var r in rois) n += r?["DefectInfoList"]?.AsArray()?.Count ?? 0;
        return n;
    }

    // 與 scripts/verify_rules_edge.py 同一張合成圖：grid(140/128) + 3 中間 + 2 近左邊界(x=70,85) 缺陷。
    private static byte[] MakeEdgeDefectImage(int w, int h, int px, int py)
    {
        var img = new byte[(long)w * h];
        Array.Fill(img, (byte)128);
        for (int r = 0; r < h; r += py)
            for (int rr = r; rr < Math.Min(r + 2, h); rr++)
                for (int c = 0; c < w; c++) img[(long)rr * w + c] = 140;
        for (int c = 0; c < w; c += px)
            for (int cc = c; cc < Math.Min(c + 2, w); cc++)
                for (int r = 0; r < h; r++) img[(long)r * w + cc] = 140;
        (int x, int y, int v, int dw, int dh)[] defs =
            { (2000, 2500, 220, 5, 5), (3000, 3000, 215, 4, 4), (4000, 2000, 40, 5, 5),
              (70, 2500, 220, 5, 5), (85, 3000, 220, 4, 4) };
        foreach (var (x, y, v, dw, dh) in defs)
            for (int yy = y; yy < y + dh; yy++)
                for (int xx = x; xx < x + dw; xx++) img[(long)yy * w + xx] = (byte)v;
        return img;
    }

    private static string EdgeRecipeXml(int px, int py) =>
        "<?xml version=\"1.0\" encoding=\"utf-8\"?>\n" +
        "<Recipe><M_AlignRoi><AlignEnable>false</AlignEnable></M_AlignRoi>\n" +
        "<DetectRoiList><DetectRoi>\n" +
        "<StartX>-1</StartX><StartY>-1</StartY><EndX>-1</EndX><EndY>-1</EndY>\n" +
        "<AlgorithmWay>8-Way-Star</AlgorithmWay><AlgorithmCompare>DIV</AlgorithmCompare>\n" +
        "<BrightThreshold>1.4</BrightThreshold><DarkThreshold>0.6</DarkThreshold>\n" +
        $"<PitchX>{px}</PitchX><PitchY>{py}</PitchY><SearchX>1</SearchX><SearchY>1</SearchY>\n" +
        "<BlobMinSize>2</BlobMinSize><BlobMaxSize>500</BlobMaxSize>\n" +
        "</DetectRoi></DetectRoiList><DetectIoiList/></Recipe>";

    private static async Task<int> SortTest()
    {
        // ---- 假 IP server：回 newline-delimited JSON ----
        var listener = new System.Net.Sockets.TcpListener(System.Net.IPAddress.Loopback, 0);
        listener.Start();
        int port = ((System.Net.IPEndPoint)listener.LocalEndpoint).Port;
        string? lastSort = null;
        var serverTask = Task.Run(async () =>
        {
            using var cli = await listener.AcceptTcpClientAsync();
            using var ns = cli.GetStream();
            var rd = new System.IO.StreamReader(ns, System.Text.Encoding.UTF8);
            while (await rd.ReadLineAsync() is { } line && line.Length > 0)
            {
                var req = System.Text.Json.Nodes.JsonNode.Parse(line)!;
                var cmd = req["cmd"]!.GetValue<string>();
                var seq = (int?)req["seq"] ?? 0;
                string resp;
                if (cmd == "LIST_DEFECT_FOLDERS")
                    resp = $"{{\"seq\":{seq},\"status\":\"OK\",\"folders\":[" +
                           "{\"folder_name\":\"IP01_panelA\",\"panel_id\":\"IP01_panelA\",\"defect_count\":3}," +
                           "{\"folder_name\":\"IP01_panelB\",\"panel_id\":\"IP01_panelB\",\"defect_count\":5}]}";
                else if (cmd == "SORT_DEFECTS")
                {
                    lastSort = line;
                    var sel = req["params"]!["selected_folders"]!.AsArray();
                    var byId = (bool?)req["params"]!["by_id_folder"] ?? false;
                    var sub = req["params"]!["output_subdir"]!.GetValue<string>();
                    var items = string.Join(",", sel.Select(s => $"{{\"folder\":\"{s!.GetValue<string>()}\",\"copied\":2}}"));
                    resp = $"{{\"seq\":{seq},\"status\":\"OK\",\"results\":[{items}],\"total\":{sel.Count * 2}," +
                           $"\"output_dir\":\"output/{sub}{(byId ? "/IP01" : "")}\"}}";
                }
                else resp = $"{{\"seq\":{seq},\"status\":\"OK\"}}";
                var bytes = System.Text.Encoding.UTF8.GetBytes(resp + "\n");
                await ns.WriteAsync(bytes);
                await ns.FlushAsync();
            }
        });

        var svc = AppServices.Build();
        await svc.Connection.Ip.ConnectAsync("127.0.0.1", port);

        var vm = new ViewModels.DefectSortViewModel(svc) { OutputFolder = "sorted" };
        await vm.ParseCommand.ExecuteAsync(null);
        Console.WriteLine($"  Parse → {vm.Folders.Count} 資料夾: " +
            string.Join(", ", vm.Folders.Select(f => $"{f.FolderName}({f.DefectCount})")));

        vm.SortAll = true;
        await vm.SortCommand.ExecuteAsync(null);
        bool sentList = vm.Folders.Count == 2 && vm.Folders[0].DefectCount == 3;
        bool sentSort = lastSort != null && lastSort.Contains("\"IP01_panelA\"") && lastSort.Contains("\"IP01_panelB\"");
        bool loggedTotal = vm.LogLines.Any(l => l.Contains("共 4 檔"));
        Console.WriteLine($"  Sort(全選) → IP 收到 selected_folders={sentSort}, log 共4檔={loggedTotal}");

        // By ID：命令帶 by_id_folder=true
        var vm2 = new ViewModels.DefectSortViewModel(svc) { OutputFolder = "sorted", ByIdFolder = true, SortAll = true };
        await vm2.ParseCommand.ExecuteAsync(null);
        await vm2.SortCommand.ExecuteAsync(null);
        bool byIdOk = lastSort != null && lastSort.Contains("\"by_id_folder\":true");
        Console.WriteLine($"  By ID → 命令帶 by_id_folder=true: {byIdOk}");

        svc.Connection.Ip.Disconnect();
        listener.Stop();

        bool ok = sentList && sentSort && loggedTotal && byIdOk;
        Console.WriteLine(ok ? "✓ 遠端 LIST/SORT 命令送出 + 回應解析 + log 正確" : "✗ 不符");
        return ok ? 0 : 1;
    }

    // 小圖人工分類：假 IP server 模擬 LIST_DEFECT_PATCHES / GET_DEFECT_PATCHES_BATCH /
    // SAVE_DEFECT_CLASSIFICATION，驗證進資料夾→載 metadata→T/P 分類→存回 IP 的完整鏈。
    private static async Task<int> PatchClassifyTest()
    {
        var listener = new System.Net.Sockets.TcpListener(System.Net.IPAddress.Loopback, 0);
        listener.Start();
        int port = ((System.Net.IPEndPoint)listener.LocalEndpoint).Port;
        var saves = new System.Collections.Concurrent.ConcurrentQueue<string>();   // 收到的 SAVE 命令
        // 1x1 PNG base64（headless 無 render backend 時 decode 會回 null，不影響 metadata 測試）
        const string PNG1x1 = "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+M8AAAMBAQAY3Y2wAAAAAElFTkSuQmCC";
        var server = Task.Run(async () =>
        {
            using var cli = await listener.AcceptTcpClientAsync();
            using var ns = cli.GetStream();
            var rd = new System.IO.StreamReader(ns, System.Text.Encoding.UTF8);
            while (await rd.ReadLineAsync() is { } line && line.Length > 0)
            {
                var req = System.Text.Json.Nodes.JsonNode.Parse(line)!;
                var cmd = req["cmd"]!.GetValue<string>();
                var seq = (int?)req["seq"] ?? 0;
                string resp;
                if (cmd == "LIST_DEFECT_PATCHES")
                    resp = $"{{\"seq\":{seq},\"status\":\"OK\",\"folder_name\":\"IP02_panelA_DEFAULT\",\"patches\":[" +
                        "{\"patch_id\":\"Defect_IP02_Slice00_Roi00_Run00_X0010_Y0020_DrBright.png\",\"run_index\":0,\"roi_index\":0,\"GC_X\":10,\"GC_Y\":20,\"Size\":5,\"Type\":\"Bright\",\"current_class\":\"未分類\"}," +
                        "{\"patch_id\":\"Defect_IP02_Slice00_Roi00_Run01_X0030_Y0040_DrDark.png\",\"run_index\":1,\"roi_index\":0,\"GC_X\":30,\"GC_Y\":40,\"Size\":7,\"Type\":\"Dark\",\"current_class\":\"未分類\"}," +
                        "{\"patch_id\":\"Defect_IP02_Slice00_Roi00_Run02_X0050_Y0060_DrBright.png\",\"run_index\":2,\"roi_index\":0,\"GC_X\":50,\"GC_Y\":60,\"Size\":3,\"Type\":\"Bright\",\"current_class\":\"TrueDefect\"}]}";
                else if (cmd == "GET_DEFECT_PATCHES_BATCH")
                {
                    var ids = req["params"]!["patch_ids"]!.AsArray();
                    var items = string.Join(",", ids.Select(id =>
                        $"{{\"patch_id\":\"{id!.GetValue<string>()}\",\"png_base64\":\"{PNG1x1}\"}}"));
                    resp = $"{{\"seq\":{seq},\"status\":\"OK\",\"patches\":[{items}]}}";
                }
                else if (cmd == "SAVE_DEFECT_CLASSIFICATION")
                {
                    saves.Enqueue(line);
                    var cs = req["params"]!["classifications"]!.AsArray();
                    int t = cs.Count(c => c!["class"]!.GetValue<string>() == "TrueDefect");
                    int p = cs.Count(c => c!["class"]!.GetValue<string>() == "Particle");
                    resp = $"{{\"seq\":{seq},\"status\":\"OK\",\"TrueDefect\":{t},\"Particle\":{p},\"total\":{t + p},\"output_dir\":\"/out/IP02_panelA_DEFAULT\"}}";
                }
                else resp = $"{{\"seq\":{seq},\"status\":\"OK\"}}";
                await ns.WriteAsync(System.Text.Encoding.UTF8.GetBytes(resp + "\n"));
                await ns.FlushAsync();
            }
        });

        var svc = AppServices.Build();
        await svc.Connection.Ip.ConnectAsync("127.0.0.1", port);
        var vm = new ViewModels.DefectSortViewModel(svc);

        // 預設 filter「只顯示未分類」：_all=3、其中 1 張(patch2)已是 TrueDefect → 可見只 2 張未分類。
        await vm.OpenFolderAsync("IP02_panelA_DEFAULT");
        // current_class 含中文「未分類」→ 驗證 TCP 讀取 UTF-8 解碼正確（非逐 byte Latin-1 亂碼）
        bool utf8Ok = vm.Patches.Count == 2 && vm.Patches[0].CurrentClass == "未分類";
        bool listed = vm.InPatchView && vm.TotalCount == 3 && vm.ClassifiedCount == 1
                      && vm.Patches.Count == 2
                      && vm.Patches[0].GcX == 10 && vm.Patches[0].Type == "Bright"
                      && vm.Patches[1].Size == 7;
        Console.WriteLine($"  OpenFolder（預設只顯示未分類）→ 全集 {vm.TotalCount}、可見 {vm.Patches.Count}、" +
            $"已分類 {vm.ClassifiedCount}, metadata 正確={listed}, 中文UTF-8正常={utf8Ok}（CurrentClass=\"{vm.Patches[0].CurrentClass}\"）");

        // 標選中第 0 張為 TrueDefect → 即時存 + 從未分類視圖消失（剩 1 張）
        vm.SelectedPatch = vm.Patches[0];
        vm.ClassifySelected("TrueDefect");
        bool hiddenAfterClassify = vm.Patches.Count == 1;
        // 對剩下那張按 Particle 鈕 → 也消失（剩 0 張）
        vm.MarkParticleCommand.Execute(vm.Patches[0]);
        Console.WriteLine($"  標 T/P 後 → 未分類視圖剩 {vm.Patches.Count} 張, " +
            $"統計(已分類 {vm.ClassifiedCount}/{vm.TotalCount} T{vm.TrueDefectCount} P{vm.ParticleCount})");

        // 等即時持久化（fire-and-forget）抵達假 server：應有 2 筆 SAVE（T、P 各一）
        for (int i = 0; i < 40 && saves.Count < 2; i++) await Task.Delay(50);
        var saveLines = saves.ToArray();
        bool persistedImmediately = saveLines.Length >= 2
            && saveLines.Any(l => l.Contains("\"class\":\"TrueDefect\""))
            && saveLines.Any(l => l.Contains("\"class\":\"Particle\""));
        Console.WriteLine($"  即時持久化 → 收到 {saveLines.Length} 筆 SAVE（不需按 Sort）={persistedImmediately}");

        // 切換「顯示全部」→ 應看回全部 3 張（含已分類）
        vm.SelectedFilter = "顯示全部";
        bool showAll = vm.Patches.Count == 3;
        vm.SelectedFilter = "只顯示 TrueDefect";
        bool onlyTrue = vm.Patches.Count == 2 && vm.Patches.All(p => p.CurrentClass == "TrueDefect");
        Console.WriteLine($"  filter → 顯示全部={showAll}（3 張）, 只顯示TrueDefect={onlyTrue}（2 張）");

        svc.Connection.Ip.Disconnect();
        listener.Stop();

        bool ok = listed && utf8Ok && hiddenAfterClassify && persistedImmediately && showAll && onlyTrue
                  && vm.ClassifiedCount == 3 && vm.TrueDefectCount == 2 && vm.ParticleCount == 1;
        Console.WriteLine(ok ? "✓ filter + 即時持久化 + 統計 + 切換檢視 + 中文 UTF-8 正確" : "✗ 不符");
        return ok ? 0 : 1;
    }

    // ---- 連線心跳偵測（綠↔紅 + 自動重連）----
    // ── 相機工作台（操作員五步驟動線）：假 Grab server 驗 綁定→取像→對位→(調參)→套用 ──
    private static async Task<int> WorkbenchTest()
    {
        int pass = 0, fail = 0;
        void Check(bool ok, string name)
        {
            if (ok) { pass++; Console.WriteLine($"  ✓ {name}"); }
            else    { fail++; Console.WriteLine($"  ✗ {name}"); }
        }

        var svc = AppServices.Build();
        var engine = new ViewModels.SystemSettingsViewModel(svc);
        var single = new ViewModels.SingleCcdSetupViewModel(svc);
        var wb = new ViewModels.CameraWorkbenchViewModel(svc, engine, single);

        // 拓樸：3 槽（CCD90 綁 MAC AA / CCD91、92 未宣告 MAC）；分區用 IPT9x 不汙染真配方
        engine.ApplyTopology(Models.ArrayTopologyModel.Parse("""
            { "ccd_total_count": 3,
              "compute_units": [ { "id":"SparkT","node":"IpOffline","role":"aoi" } ],
              "slots": [
                {"ccd_id":"CCD90","compute_unit":"SparkT","expected_mac":"00:30:53:00:00:AA","recipe_partition":"IPT90"},
                {"ccd_id":"CCD91","compute_unit":"SparkT","expected_mac":null,"recipe_partition":"IPT91"},
                {"ccd_id":"CCD92","compute_unit":"SparkT","expected_mac":null,"recipe_partition":"IPT92"} ] }
            """));

        // ── 假 Grab server：可變 cams 表 + 記錄 SET_CAM_MAP / SET_CAM_PARAMS ──
        var camsLock = new object();
        var cams = new System.Collections.Generic.List<(string Mac, string Model, string Serial, string Ccd, bool Bound, int CamId)>
        {
            ("00:30:53:00:00:AA", "raL8192-12gm", "SA", "CCD90", true, 0),
            ("00:30:53:00:00:BB", "raL8192-12gm", "SB", "",      false, 9),
        };
        string CamsJson()
        {
            lock (camsLock)
                return "[" + string.Join(",", cams.Select(c =>
                    $"{{\"cam_id\":{c.CamId},\"mac\":\"{c.Mac}\",\"model\":\"{c.Model}\",\"serial\":\"{c.Serial}\"," +
                    $"\"ip\":\"192.168.5.{c.CamId + 1}\",\"online\":true,\"persistent\":true,\"ip_config\":\"Persistent\"," +
                    $"\"device_class\":\"BaslerGigE\",\"ccd_id\":\"{c.Ccd}\",\"bound\":{(c.Bound ? "true" : "false")}}}")) + "]";
        }
        System.Text.Json.Nodes.JsonNode? lastMapReq = null;
        var setParamCalls = new System.Collections.Generic.List<(int CamId, double Exp, int Gain)>();

        var listener = new System.Net.Sockets.TcpListener(System.Net.IPAddress.Loopback, 0);
        listener.Start();
        int port = ((System.Net.IPEndPoint)listener.LocalEndpoint).Port;
        _ = Task.Run(async () =>
        {
            using var cli = await listener.AcceptTcpClientAsync();
            using var ns = cli.GetStream();
            var rd = new System.IO.StreamReader(ns, System.Text.Encoding.UTF8);
            while (await rd.ReadLineAsync() is { } line && line.Length > 0)
            {
                var req = System.Text.Json.Nodes.JsonNode.Parse(line)!;
                var seq = (int?)req["seq"] ?? 0;
                string cmd = req["cmd"]!.GetValue<string>();
                string resp;
                switch (cmd)
                {
                    case "LIST_CAMERAS":
                        resp = $"{{\"seq\":{seq},\"status\":\"OK\",\"cameras\":{CamsJson()}}}";
                        break;
                    case "SET_CAM_MAP":
                        lastMapReq = req;
                        lock (camsLock)
                        {
                            var entries = req["params"]!["entries"]!.AsArray();
                            for (int i = 0; i < cams.Count; i++)
                            {
                                var hit = entries.FirstOrDefault(e =>
                                    e!["mac"]!.GetValue<string>() == cams[i].Mac);
                                cams[i] = hit is null
                                    ? (cams[i].Mac, cams[i].Model, cams[i].Serial, "", false, cams[i].CamId)
                                    : (cams[i].Mac, cams[i].Model, cams[i].Serial,
                                       hit["ccd_id"]!.GetValue<string>(), true, hit["cam_id"]!.GetValue<int>());
                            }
                        }
                        resp = $"{{\"seq\":{seq},\"status\":\"OK\",\"written\":{req["params"]!["entries"]!.AsArray().Count}}}";
                        break;
                    case "TUNE_MEAN":
                    {
                        double exp = req["params"]!["exposure_us"]!.GetValue<double>();
                        double mean = exp >= 1000 ? 90.4 : 2.5;   // 高曝光=打光工作點 / 低曝光=暗場
                        resp = $"{{\"seq\":{seq},\"status\":\"OK\",\"mean_gray\":{mean}," +
                               $"\"exposure_us_actual\":{exp},\"gain_raw_actual\":{req["params"]!["gain_raw"]!.GetValue<int>()}}}";
                        break;
                    }
                    case "SET_CAM_PARAMS":
                    {
                        var p = req["params"]!;
                        setParamCalls.Add((p["cam_id"]!.GetValue<int>(),
                                           p["exposure_us"]!.GetValue<double>(), p["gain_raw"]!.GetValue<int>()));
                        resp = $"{{\"seq\":{seq},\"status\":\"OK\",\"exposure_us_actual\":{p["exposure_us"]!.GetValue<double>()}," +
                               $"\"gain_raw_actual\":{p["gain_raw"]!.GetValue<int>()}}}";
                        break;
                    }
                    default:
                        resp = $"{{\"seq\":{seq},\"status\":\"OK\"}}";
                        break;
                }
                await ns.WriteAsync(System.Text.Encoding.UTF8.GetBytes(resp + "\n"));
                await ns.FlushAsync();
            }
        });
        await svc.Connection.Grab.ConnectAsync("127.0.0.1", port);

        // 配方環境：WB_TEST；預先給 IPT90 一個「自己的 Mark」驗 Step5 不覆蓋
        svc.RecipeStore.Select("WB_TEST");
        var pre = new Models.RecipeModel();
        pre.AlignRoi.PatternPath = "keep_ccd90_mark.tif";
        svc.Recipes.Save("WB_TEST", pre, "IPT90");

        // ── ① 列舉 + 左欄 join ──
        await engine.LoadCamerasCommand.ExecuteAsync(null);
        Check(wb.Rail.Count == 3, $"左欄 3 槽（實得 {wb.Rail.Count}）");
        var r90 = wb.Rail.First(r => r.CcdId == "CCD90");
        var r91 = wb.Rail.First(r => r.CcdId == "CCD91");
        Check(r90.Kind == ViewModels.SlotBindKind.Bound && r90.Done1, "CCD90 已綁定 → 進度點①亮");
        Check(r91.Kind == ViewModels.SlotBindKind.Declared && !r91.Done1, "CCD91 未綁定");
        Check(wb.Unassigned.Count == 1, "未指派清單 1 台（MAC BB）");

        // ── Step 1：把 BB 綁到 CCD91（候選→綁定，完整表語意）──
        wb.SelectedSlot = r91;
        Check(wb.BindModeIsBind, "未綁定槽 → 綁定面板模式 bind");
        wb.SelectedCandidate = engine.UnboundCameras.First();
        await wb.BindCandidateCommand.ExecuteAsync(null);
        var entriesSent = lastMapReq?["params"]?["entries"]?.AsArray();
        bool fullTable = entriesSent is { Count: 2 }
            && entriesSent.Any(e => e!["mac"]!.GetValue<string>().EndsWith("AA") && e["ccd_id"]!.GetValue<string>() == "CCD90")
            && entriesSent.Any(e => e!["mac"]!.GetValue<string>().EndsWith("BB") && e["ccd_id"]!.GetValue<string>() == "CCD91"
                                    && e["cam_id"]!.GetValue<int>() == 1);
        Check(fullTable, "SET_CAM_MAP 送完整表（AA 保留 + BB→CCD91 cam_id=槽索引 1）");
        var r91b = wb.Rail.First(r => r.CcdId == "CCD91");
        Check(r91b.Kind == ViewModels.SlotBindKind.Bound && wb.BindModeIsBound, "綁定後 CCD91 轉綠 + 面板轉 bound 模式");
        Check(wb.Unassigned.Count == 0, "未指派清單清空");

        // ── Step 2：取像驗證（暗場判讀 → 調高曝光 → 正常）──
        wb.SelectedSlot = wb.Rail.First(r => r.CcdId == "CCD91");
        wb.ExposureUs = 70; wb.GainRaw = 256;
        await wb.GrabOneCommand.ExecuteAsync(null);
        Check(wb.MeanText == "2.5" && wb.MeanJudgment.Contains("暗場"), $"暗場判讀（mean {wb.MeanText}）");
        wb.ExposureUs = 2000; wb.GainRaw = 2047;
        await wb.ApplyAndGrabCommand.ExecuteAsync(null);
        Check(wb.MeanText == "90.4" && wb.MeanJudgment.Contains("正常"), $"工作點判讀（mean {wb.MeanText}）");
        Check(wb.Rail.First(r => r.CcdId == "CCD91").Done2, "進度點②亮");
        Check(setParamCalls.Any(c => c.CamId == 1 && Math.Abs(c.Exp - 2000) < 0.1), "套用寫入 cam1 曝光 2000");

        // ── Step 3：對位 Mark 存入該槽分區 ──
        wb.AlignEnable = true; wb.AlignReferX = 197; wb.AlignReferY = 168;
        wb.AlignSearchW = 640; wb.AlignSearchH = 480; wb.AlignPatternPath = "mark_ccd91.tif";
        wb.SaveAlignCommand.Execute(null);
        var p91 = System.IO.File.ReadAllText(svc.Recipes.RecipeXmlPath("WB_TEST", "IPT91"));
        Check(p91.Contains("<ReferX>197</ReferX>") && p91.Contains("<PatternPath>mark_ccd91.tif</PatternPath>")
              && p91.Contains("<AlignEnable>true</AlignEnable>"), "Mark 寫入 WB_TEST/IPT91");
        Check(wb.Rail.First(r => r.CcdId == "CCD91").Done3, "進度點③亮");

        // ── Step 5：套用到其他相機（保留目標 Mark；曝光/增益跟送）──
        svc.RecipeStore.PrimaryZone!.PitchX = 77;
        svc.RecipeStore.Save();
        wb.GoStepCommand.Execute("5");
        Check(wb.CopyTargets.Count == 2, $"目標清單 2 槽（實得 {wb.CopyTargets.Count}）");
        Check(wb.CopyTargets.First(t => t.CcdId == "CCD90").Selected
              && !wb.CopyTargets.First(t => t.CcdId == "CCD92").CanSelect, "已綁定預選、未綁定不可選");
        setParamCalls.Clear();
        await wb.ApplyToTargetsCommand.ExecuteAsync(null);
        var p90 = System.IO.File.ReadAllText(svc.Recipes.RecipeXmlPath("WB_TEST", "IPT90"));
        Check(p90.Contains("<PitchX>77</PitchX>"), "檢測參數複製到 IPT90（PitchX 77）");
        Check(p90.Contains("keep_ccd90_mark.tif"), "IPT90 自己的 Mark 未被覆蓋（各教各的）");
        Check(setParamCalls.Any(c => c.CamId == 0), "CCD90 的相機收到曝光/增益");
        Check(wb.CopyStatus.StartsWith("✓"), $"套用回饋（{wb.CopyStatus}）");
        Check(wb.Rail.First(r => r.CcdId == "CCD91").Done5, "進度點⑤亮");

        svc.Connection.Grab.Disconnect();
        listener.Stop();
        Console.WriteLine($"結果: {pass} pass, {fail} fail");
        return fail == 0 ? 0 : 1;
    }

    // ★8 自動化驗證（--selftest heartbeat auto）：假 IP server 可控「回應/停擺」，
    // 驗「單次逾時不翻線、連續 2 次才斷、恢復後自動重連」門檻邏輯。
    // 時間常數經 ConfigureForTest 縮到毫秒級（400ms 逾時 × 150ms 間隔），全程約 6 秒。
    private static async Task<int> HeartbeatAutoTest()
    {
        int pass = 0, fail = 0;
        void Check(bool ok, string name)
        {
            if (ok) { pass++; Console.WriteLine($"  ✓ {name}"); }
            else    { fail++; Console.WriteLine($"  ✗ {name}"); }
        }
        async Task<bool> WaitUntil(Func<bool> cond, int timeoutMs)
        {
            var t0 = Environment.TickCount64;
            while (Environment.TickCount64 - t0 < timeoutMs)
            {
                if (cond()) return true;
                await Task.Delay(30);
            }
            return cond();
        }

        // ---- 假 IP server：stall==0 正常回 OK；>0 吃掉 N 次不回；-1 全部停擺 ----
        int stall = 0;
        var listener = new System.Net.Sockets.TcpListener(System.Net.IPAddress.Loopback, 0);
        listener.Start();
        int port = ((System.Net.IPEndPoint)listener.LocalEndpoint).Port;
        var serverCts = new System.Threading.CancellationTokenSource();
        _ = Task.Run(async () =>
        {
            while (!serverCts.IsCancellationRequested)
            {
                System.Net.Sockets.TcpClient? c;
                try { c = await listener.AcceptTcpClientAsync(serverCts.Token); } catch { break; }
                _ = Task.Run(async () =>
                {
                    try
                    {
                        using var cl = c;
                        var st = cl.GetStream();
                        var rd = new System.IO.StreamReader(st);
                        var wr = new System.IO.StreamWriter(st) { AutoFlush = true };
                        while (true)
                        {
                            var line = await rd.ReadLineAsync();
                            if (line is null) break;
                            var mode = System.Threading.Volatile.Read(ref stall);
                            if (mode == -1) continue;                                   // 停擺：收下不回
                            if (mode > 0) { System.Threading.Interlocked.Decrement(ref stall); continue; }
                            await wr.WriteLineAsync("{\"status\":\"OK\"}");
                        }
                    }
                    catch { }
                });
            }
        });

        var cfg = new Models.SystemConfigModel();
        cfg.Nodes["IpOffline"] = new Models.NodeConfig { Host = "127.0.0.1", Port = port };
        cfg.ActiveIpNode = "IpOffline";
        var log = new LogService();
        var errors = new System.Collections.Concurrent.ConcurrentQueue<string>();
        var infos  = new System.Collections.Concurrent.ConcurrentQueue<string>();
        log.Logged += e =>
        {
            if (e.Message.Contains("連線中斷")) errors.Enqueue(e.Message);
            if (e.Message.Contains("已重新連線") || e.Message.Contains("已連線")) infos.Enqueue(e.Message);
        };
        using var conn = new Controllers.ConnectionManager();
        conn.ConfigureForTest(TimeSpan.FromMilliseconds(400), TimeSpan.FromMilliseconds(400),
                              maxConsecutiveFails: 2, beatIntervalMs: 150);
        conn.Start(cfg, log);

        // Phase 1：健康 server → 綠
        Check(await WaitUntil(() => conn.IsIpConnected, 5000), "Phase1 假 IP 健康 → IsIpConnected=true");

        // Phase 2：單次逾時 → 不翻線、不記斷線 log（★8 的核心語意）
        int errBefore = errors.Count;
        System.Threading.Volatile.Write(ref stall, 1);
        bool stayedGreen = true;
        var t1 = Environment.TickCount64;
        while (Environment.TickCount64 - t1 < 1500)                 // 涵蓋失敗那拍 + 恢復拍
        {
            if (!conn.IsIpConnected) { stayedGreen = false; break; }
            await Task.Delay(20);
        }
        Check(stayedGreen, "Phase2 單次逾時 → 全程維持綠燈（未達 2 次門檻不翻線）");
        Check(errors.Count == errBefore, "Phase2 單次逾時 → 無「連線中斷」log（不洗版）");

        // Phase 3：全面停擺 → 連續 2 次失敗 → 翻紅 + 記 log
        System.Threading.Volatile.Write(ref stall, -1);
        Check(await WaitUntil(() => !conn.IsIpConnected, 5000), "Phase3 連續失敗 ≥2 → IsIpConnected=false");
        Check(await WaitUntil(() => errors.Count > errBefore, 2000), "Phase3 有「連線中斷」log");

        // Phase 4：恢復 → 自動重連 → 綠 + 記重連 log
        int infoBefore = infos.Count;
        System.Threading.Volatile.Write(ref stall, 0);
        Check(await WaitUntil(() => conn.IsIpConnected, 8000), "Phase4 server 恢復 → 自動重連 IsIpConnected=true");
        Check(await WaitUntil(() => infos.Count > infoBefore, 2000), "Phase4 有「已重新連線」log");

        serverCts.Cancel();
        listener.Stop();
        Console.WriteLine($"結果: {pass} pass, {fail} fail");
        return fail == 0 ? 0 : 1;
    }

    private static async Task<int> HeartbeatTest(string[] a)
    {
        int secs = a.Length > 0 && int.TryParse(a[0], out var s) ? s : 30;
        string host = a.Length > 1 ? a[1] : "127.0.0.1";
        var svc = AppServices.Build();
        if (svc.Config.Nodes.TryGetValue("IpOffline", out var n)) n.Host = host;   // 本機測試用
        svc.Log.Logged += e => Console.WriteLine($"   LOG[{e.Level}] {e.Message}");
        svc.Connection.Start(svc.Config, svc.Log);
        for (int i = 0; i < secs; i++)
        {
            Console.WriteLine($"  t={i,2}s IsIpConnected={svc.Connection.IsIpConnected}");
            await Task.Delay(1000);
        }
        return 0;
    }

    // ---- 配方單一資料來源（共用實例 + 存檔）----
    private static async Task<int> StoreTest(string[] a)
    {
        var name = a.Length > 0 ? a[0] : "SYNC_TEST";
        var svc = AppServices.Build();
        await svc.RecipeStore.SelectAsync(name);

        var step1 = new ViewModels.Step1ViewModel(svc);
        var zone = new ViewModels.ZoneParamEditorViewModel(svc);
        var z = svc.RecipeStore.PrimaryZone!;
        z.PitchX = 33; z.PitchY = 17; z.BrightThreshold = 1.55; z.DarkThreshold = 0.55;

        bool shared = ReferenceEquals(step1.Store.PrimaryZone, z)
                      && ReferenceEquals(zone.Store.PrimaryZone, z)
                      && zone.Rois.Count > 0 && ReferenceEquals(zone.Rois[0].Zone, z);
        Console.WriteLine($"  改 Store.PrimaryZone.PitchX=33 → step1={step1.Store.PrimaryZone?.PitchX}, zoneRoi0={zone.Rois.FirstOrDefault()?.Zone.PitchX}");

        await svc.RecipeStore.SaveAsync();
        var path = svc.Recipes.RecipeXmlPath(name);
        var xml = System.IO.File.ReadAllText(path);
        bool xmlOk = xml.Contains("<PitchX>33</PitchX>") && xml.Contains("<PitchY>17</PitchY>")
                     && xml.Contains("<BrightThreshold>1.55</BrightThreshold>");
        Console.WriteLine($"  XML: {path}");
        Console.WriteLine(shared ? "✓ 三處共用同一 ZoneSettingModel 實例" : "✗ 非同一實例");
        Console.WriteLine(xmlOk ? "✓ 存檔 XML 含 PitchX=33/PitchY=17/BrightThreshold=1.55" : "✗ XML 值不符");

        // #6 多 IP 配方單一入口：切 IP → 編該台的 {recipe}/{IP}/RecipeInfo.xml，per-IP 隔離
        var mstore = new RecipeStore(svc.Recipes, svc.Log, new[] { "IP0", "IP1" });
        mstore.Select("MULTIIP_TEST");
        mstore.SelectedIp = "IP0"; mstore.PrimaryZone!.PitchX = 11; mstore.Save();
        mstore.SelectedIp = "IP1"; mstore.PrimaryZone!.PitchX = 22; mstore.Save();
        var p0 = svc.Recipes.RecipeXmlPath("MULTIIP_TEST", "IP0");
        var p1 = svc.Recipes.RecipeXmlPath("MULTIIP_TEST", "IP1");
        bool ipIso = System.IO.File.Exists(p0) && System.IO.File.Exists(p1)
                     && System.IO.File.ReadAllText(p0).Contains("<PitchX>11</PitchX>")
                     && System.IO.File.ReadAllText(p1).Contains("<PitchX>22</PitchX>");
        mstore.SelectedIp = "IP0";   // 切回應載到 11
        bool ipReload = mstore.PrimaryZone!.PitchX == 11;
        Console.WriteLine($"  多 IP: IpNames=[{string.Join(",", mstore.IpNames)}] IP0.PitchX=11 / IP1.PitchX=22 隔離={ipIso} 切回載={ipReload}");
        Console.WriteLine(ipIso && ipReload ? "✓ 多 IP 單一入口:per-IP 配方隔離 + 切 IP 重載" : "✗ 多 IP 不符");

        // #34 per-IP 對位 Mark（M_AlignRoi）：每台 CCD 自己的對位樣板/參考點 → 隔離 + 存回各 IP RecipeInfo.xml + 切回重載
        mstore.SelectedIp = "IP0";
        mstore.Recipe.AlignRoi.AlignEnable = true;
        mstore.Recipe.AlignRoi.ReferX = 100; mstore.Recipe.AlignRoi.ReferY = 200;
        mstore.Recipe.AlignRoi.SearchWidth = 640; mstore.Recipe.AlignRoi.SearchHeight = 480;
        mstore.Recipe.AlignRoi.PatternPath = "mark_ip0.tif";
        mstore.Save();
        mstore.SelectedIp = "IP1";
        mstore.Recipe.AlignRoi.AlignEnable = false;
        mstore.Recipe.AlignRoi.ReferX = 300; mstore.Recipe.AlignRoi.ReferY = 400;
        mstore.Recipe.AlignRoi.PatternPath = "mark_ip1.tif";
        mstore.Save();
        var a0 = System.IO.File.ReadAllText(p0);
        var a1 = System.IO.File.ReadAllText(p1);
        bool alignIso = a0.Contains("<ReferX>100</ReferX>") && a0.Contains("<PatternPath>mark_ip0.tif</PatternPath>")
                        && a0.Contains("<AlignEnable>true</AlignEnable>")
                        && a1.Contains("<ReferX>300</ReferX>") && a1.Contains("<PatternPath>mark_ip1.tif</PatternPath>");
        mstore.SelectedIp = "IP0";   // 切回應載到 IP0 的對位 Mark
        bool alignReload = mstore.Recipe.AlignRoi.ReferX == 100
                           && mstore.Recipe.AlignRoi.PatternPath == "mark_ip0.tif"
                           && mstore.Recipe.AlignRoi.AlignEnable;
        Console.WriteLine($"  對位 Mark: IP0 ReferX=100/mark_ip0 / IP1 ReferX=300/mark_ip1 隔離={alignIso} 切回載={alignReload}");
        Console.WriteLine(alignIso && alignReload ? "✓ per-IP M_AlignRoi 隔離 + 存回各 IP RecipeInfo.xml + 切回重載" : "✗ 對位 Mark 不符");

        return shared && xmlOk && ipIso && ipReload && alignIso && alignReload ? 0 : 1;
    }

    // ---- FFT Pitch 估算（驗證純 managed FFT 邏輯）----
    private static int FftTest(string[] a)
    {
        if (a.Length < 1) { Console.WriteLine("fft 需要 <image>"); return 2; }
        using var img = SixLabors.ImageSharp.Image.Load<SixLabors.ImageSharp.PixelFormats.L8>(a[0]);
        int w = img.Width, h = img.Height;
        var px = new byte[w * h];
        img.CopyPixelDataTo(px);
        var r = PitchEstimator.Estimate(px, w, h);
        Console.WriteLine($"  影像 {w}x{h}");
        Console.WriteLine($"  PitchX≈{r.PitchX}（{r.ConfX}, SNR={r.SnrX:F1}, ok={r.OkX}）");
        Console.WriteLine($"  PitchY≈{r.PitchY}（{r.ConfY}, SNR={r.SnrY:F1}, ok={r.OkY}）");
        bool sane = r.PitchX is > 4 and < 150 && r.PitchY is > 4 and < 150;
        Console.WriteLine(sane ? "✓ FFT 估算落在合理範圍" : "✗ FFT 估算超出合理範圍");
        return sane ? 0 : 1;
    }

    // ---- step 3：IP JSON 與 XML 都能解析且值一致 ----
    private static int ParseTest(string[] a)
    {
        if (a.Length < 2) { Console.WriteLine("parse 需要 <json> <xml>"); return 2; }
        var json = OfflineReviewService.ParseJson(File.ReadAllText(a[0]));
        Console.WriteLine($"  JSON: DefectCnt={json.DefectCnt} rois={json.RoiInfoList.Count} allDefects={json.AllDefects.Count()}");
        var d0j = json.AllDefects.FirstOrDefault();
        if (d0j != null) Console.WriteLine($"  JSON defect[0]: Type={d0j.Type} GC=({d0j.GcX},{d0j.GcY}) Size={d0j.Size} {d0j.Width}x{d0j.Height} Global=({d0j.GlobalPosX},{d0j.GlobalPosY}) GL_Mean={d0j.GlMean}");

        var ser = new XmlSerializer(typeof(DefectResultModel));
        using var fs = File.OpenRead(a[1]);
        var xml = (DefectResultModel)ser.Deserialize(fs)!;
        Console.WriteLine($"  XML : DefectCnt={xml.DefectCnt} rois={xml.RoiInfoList.Count} allDefects={xml.AllDefects.Count()}");
        var d0x = xml.AllDefects.FirstOrDefault();
        if (d0x != null) Console.WriteLine($"  XML  defect[0]: Type={d0x.Type} GC=({d0x.GcX},{d0x.GcY}) Size={d0x.Size} {d0x.Width}x{d0x.Height}");

        bool ok = json.DefectCnt == xml.DefectCnt
                  && json.AllDefects.Count() == xml.AllDefects.Count()
                  && d0j != null && d0x != null
                  && d0j.GcX == d0x.GcX && d0j.GcY == d0x.GcY
                  && d0j.Size == d0x.Size && d0j.Type == d0x.Type;
        Console.WriteLine(ok ? "✓ step3 JSON/XML 解析一致" : "✗ step3 JSON 與 XML 不一致");
        return ok ? 0 : 1;
    }

    // ---- step 2 前半：產生 Control 配方 XML 供 IP 載入 ----
    private static async Task<int> RecipeTest(string[] a, SystemConfigModel cfg, LogService log)
    {
        if (a.Length < 1) { Console.WriteLine("recipe 需要 <recipeName>"); return 2; }
        var svc = new RecipeService(cfg, log);
        var r = await svc.EnsureRecipeExistsAsync(a[0]);
        Console.WriteLine($"✓ 配方寫出: {r.RecipeXmlPath} (autoGen={r.IsAutoGenerated})");
        Console.WriteLine($"  → 用此指令確認 IP 可載入(且為 DIV)：");
        Console.WriteLine($"    cfaoi_ip --mode offline-file --recipe '{r.RecipeXmlPath}' --input <img>");
        return 0;
    }

    // ---- step 4：offline-tcp 串接 ----
    private static async Task<int> SendTest(string[] a, SystemConfigModel cfg, LogService log)
    {
        if (a.Length < 2) { Console.WriteLine("send 需要 <image> <recipeName>"); return 2; }
        var node = cfg.ActiveIp ?? new NodeConfig { Host = "127.0.0.1", Port = 8200 };
        using var ip = new IpClient();
        await ip.ConnectAsync(node.Host, node.Port);
        Console.WriteLine($"  已連線 IP {node.Host}:{node.Port}");
        var health = await ip.CheckHealthAsync();
        Console.WriteLine($"  CHECK_HEALTH: {health?.ToJsonString()}");

        var recipes = new RecipeService(cfg, log);
        var review = new OfflineReviewService(ip, recipes, cfg, log);
        var outcome = await review.AnalyzeImageAsync(a[0], a[1]);
        var res = outcome.Result;
        Console.WriteLine($"✓ step4 收回結果: DefectCnt={res.DefectCnt} pass={res.IsPass} rois={res.RoiInfoList.Count}");
        var d0 = res.AllDefects.FirstOrDefault();
        if (d0 != null) Console.WriteLine($"  defect[0]: Type={d0.Type} GC=({d0.GcX},{d0.GcY}) Size={d0.Size}");
        return res.RoiInfoList.Count > 0 ? 0 : 1;
    }

    // ---- 「從 IP 載入影像」遠端瀏覽 + 預覽 + 全解析度檢測（L2，假 IP server，不需真 GPU/Linux）----
    // 假 IP server 回 LIST_DIR(目錄+影像) / GET_IMAGE_PREVIEW(小 PNG base64 + full 8192×5000) /
    //   LOAD_RECIPE(OK) / REVIEW_LOCAL_IMAGE(result 2 缺陷)。驗：
    //  ① RemoteImageBrowserViewModel 列舉/導航；② Step1 遠端載入：預覽 decode + ImageWidth/Height=全解析度 +
    //     PixelData=null（像素值遠端關閉）+ IsRemoteImage；③ Test 路由 REVIEW_LOCAL_IMAGE → 缺陷疊上去。
    private static async Task<int> RemoteImgTest()
    {
        // 縮小灰階 PNG（模擬 IP 的 GET_IMAGE_PREVIEW 回傳）：用 ImageSharp 即時產生有效 PNG bytes，
        // 確保 wire 契約「IP 回得了可 decode 的 PNG」可被驗（避免硬編 base64 CRC 失效）。
        string previewB64;
        using (var pv = new SixLabors.ImageSharp.Image<SixLabors.ImageSharp.PixelFormats.L8>(8, 8))
        using (var pms = new System.IO.MemoryStream())
        { pv.Save(pms, new SixLabors.ImageSharp.Formats.Png.PngEncoder()); previewB64 = Convert.ToBase64String(pms.ToArray()); }
        const string imgPath = "/home/auo/T550QVN10_TGT_G/img001.tif";

        var listener = new System.Net.Sockets.TcpListener(System.Net.IPAddress.Loopback, 0);
        listener.Start();
        int port = ((System.Net.IPEndPoint)listener.LocalEndpoint).Port;
        var serverTask = Task.Run(async () =>
        {
            using var cli = await listener.AcceptTcpClientAsync();
            using var ns = cli.GetStream();
            var rd = new System.IO.StreamReader(ns, System.Text.Encoding.UTF8);
            while (await rd.ReadLineAsync() is { } line && line.Length > 0)
            {
                var req = System.Text.Json.Nodes.JsonNode.Parse(line)!;
                var cmd = req["cmd"]!.GetValue<string>();
                var seq = (int?)req["seq"] ?? 0;
                string resp = cmd switch
                {
                    "LIST_DIR" =>
                        $"{{\"seq\":{seq},\"status\":\"OK\",\"dir\":\"/home/auo/T550QVN10_TGT_G\",\"entries\":[" +
                        "{\"name\":\"..\",\"is_dir\":true,\"size\":0,\"path\":\"/home/auo\"}," +
                        "{\"name\":\"sub\",\"is_dir\":true,\"size\":0,\"path\":\"/home/auo/T550QVN10_TGT_G/sub\"}," +
                        $"{{\"name\":\"img001.tif\",\"is_dir\":false,\"size\":41943040,\"path\":\"{imgPath}\"}}]}}",
                    "GET_IMAGE_PREVIEW" =>
                        $"{{\"seq\":{seq},\"status\":\"OK\",\"png_base64\":\"{previewB64}\"," +
                        "\"full_width\":8192,\"full_height\":5000,\"preview_width\":2048,\"preview_height\":1250}",
                    "REVIEW_LOCAL_IMAGE" =>
                        $"{{\"seq\":{seq},\"status\":\"OK\",\"result\":{{\"panel_id\":\"img001\",\"DefectCnt\":2," +
                        "\"RoiInfoList\":[{\"RoiIndex\":0,\"DefectInfoList\":[" +
                        "{\"GC_X\":100,\"GC_Y\":200,\"Size\":5,\"Type\":\"PointBright\"}," +
                        "{\"GC_X\":300,\"GC_Y\":400,\"Size\":7,\"Type\":\"PointDark\"}]}]}}",
                    _ => $"{{\"seq\":{seq},\"status\":\"OK\"}}",   // LOAD_RECIPE 等
                };
                await ns.WriteAsync(System.Text.Encoding.UTF8.GetBytes(resp + "\n"));
                await ns.FlushAsync();
            }
        });

        var svc = AppServices.Build();
        await svc.Connection.Ip.ConnectAsync("127.0.0.1", port);

        // ① 遠端瀏覽器列舉/導航
        var browser = new ViewModels.RemoteImageBrowserViewModel(svc, "/home/auo/T550QVN10_TGT_G");
        await browser.NavigateAsync("/home/auo/T550QVN10_TGT_G");
        bool listed = browser.Entries.Count == 3
                      && browser.Entries[0].IsDir && browser.Entries[0].Name == ".."   // 上層在前
                      && browser.Entries.Any(e => !e.IsDir && e.Name == "img001.tif");
        var imgEntry = browser.Entries.First(e => !e.IsDir);
        bool openImg = await browser.OpenAsync(imgEntry);                 // 影像 → true（回傳 Path）
        bool openDir = !await browser.OpenAsync(browser.Entries[1]);      // 目錄 → false（進入）

        // 預覽 PNG bytes 合法性：headless 無 Avalonia render backend → 改用 ImageSharp 驗 base64 解得出有效影像
        // （production 用 Avalonia Bitmap 顯示；wire 契約=回得了可 decode 的 PNG 由此確認；實機顯示 L3 驗）。
        bool pngValid;
        try { using var p = SixLabors.ImageSharp.Image.Load(Convert.FromBase64String(previewB64)); pngValid = p.Width >= 1 && p.Height >= 1; }
        catch (Exception ex) { pngValid = false; Console.WriteLine($"  [pngValid 失敗] {ex.Message}"); }

        // ② Step1 遠端載入：注入 picker 回影像路徑 → 取預覽 + 全解析度寬高
        var step1 = new ViewModels.Step1ViewModel(svc) { RemoteImagePicker = () => Task.FromResult<string?>(imgPath) };
        await step1.BrowseRemoteImageCommand.ExecuteAsync(null);
        bool preview = pngValid
                       && step1.ImageWidth == 8192 && step1.ImageHeight == 5000   // ★ ROI 走全解析度（非預覽 1×1）
                       && step1.PixelData is null                                  // 像素值遠端關閉
                       && step1.IsRemoteImage && step1.ImageLoaded;

        // ③ Test 路由 REVIEW_LOCAL_IMAGE → 缺陷疊在預覽上（縮圖牆遠端略過）
        await step1.RunAnalysisCommand.ExecuteAsync(null);
        bool detect = step1.NavDefects.Count == 2 && step1.Thumbs.Count == 0       // 縮圖牆遠端略過（全圖不在 Mac）
                      && step1.IsRemoteImage;                                        // 仍遠端模式（未被本機重建覆蓋）

        svc.Connection.Ip.Disconnect();
        listener.Stop();

        Console.WriteLine($"  ① 遠端瀏覽列舉 3 項(.. 在前)+雙擊影像回 true/目錄進入: {(listed && openImg && openDir ? "PASS" : "FAIL")} (實得 {browser.Entries.Count} 項)");
        Console.WriteLine($"  ② 遠端載入：預覽 decode + ImageSize=全解析度 8192×5000 + PixelData=null(像素值關) + IsRemoteImage: {(preview ? "PASS" : "FAIL")} (實得 {step1.ImageWidth}×{step1.ImageHeight} px={(step1.PixelData is null ? "null" : "set")})");
        Console.WriteLine($"  ③ Test 路由 REVIEW_LOCAL_IMAGE → 2 缺陷疊預覽 + 縮圖牆略過: {(detect ? "PASS" : "FAIL")} (實得 NavDefects={step1.NavDefects.Count} Thumbs={step1.Thumbs.Count})");
        bool ok = listed && openImg && openDir && preview && detect;
        Console.WriteLine(ok ? "✓ 從 IP 載入：遠端瀏覽 + 縮小預覽顯示(全解析度寬高/像素值關) + Test 走全解析度檢測(bit-exact 路徑)"
                             : "✗ 不符");
        return ok ? 0 : 1;
    }
}
