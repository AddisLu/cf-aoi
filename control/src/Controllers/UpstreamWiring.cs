using System;
using System.Collections.Generic;
using System.Linq;
using System.Threading.Tasks;
using System.Text.Json.Nodes;
using CfAoiControl.Services;

namespace CfAoiControl.Controllers;

/// <summary>
/// 把 UpstreamServer 的 CF_ 回呼接到既有 IP/Grab 流程（**重用 IpClient/GrabClient/RecipeService，非重做**）。
/// 觸發鏈（37 CCD 軟體觸發設計，2026-07-21）：進片 sensor → 上位機（與 Control 同機）→
///   CF_LOAD_RECIPE → IP 載配方 + Grab LOAD_RECIPE/GRAB_ARM 預熱（冷啟重活提前）
///   CF_GRAB_START  → Grab GRAB_START 觸發本體（僅 ms 級 start_all）
///   CF_STOP        → Grab GRAB_STOP（teardown）
/// Grab 未連線時上述自然回誠實失敗 ERR（決策 A 精神不變）；對位 CHECK_ALIGN/SET_ALIGN 仍不綁（#1/Step4）。
/// 抽成靜態 Bind(server, svc)：MainWindowViewModel 與 selftest 共用同一接線邏輯（selftest 能驗真接線）。
/// </summary>
public static class UpstreamWiring
{
    public static void Bind(UpstreamServer up, AppServices svc)
    {
        // 上位機 client 連上/斷線 → 連線燈（真）
        up.OnConnectedChanged = v => svc.Connection.SetUpstreamConnected(v);

        // CF_LOAD_RECIPE → 載入該配方 + 送 IP（重用 IpClient.LoadRecipeAsync，對齊 MainWindowViewModel.CfLoadRecipe）
        // ＋ Grab 預熱：LOAD_RECIPE（panel_id）+ GRAB_ARM（開陣列/套參數/RDMA connect，冪等）。
        // Grab 預熱失敗不擋 CF_LOAD_RECIPE（配方已載成功）——延遲風險在 CF_GRAB_START 誠實回 ERR，
        // 此處僅 Log.Warn 提前示警。
        up.OnLoadRecipe = async (recipe, panelId, _detectMode) =>
        {
            try
            {
                // ⚠️ 已知限制（docs/code_review_20260802.md K5）：本回呼在 UpstreamServer 的 TCP 執行緒上執行，
                // 而 Select() 會同步改動 UI 綁定的共用集合（RecipeStore/ZoneParamEditor.Rois）——未經 Dispatcher marshal。
                // 生產用的預設配方一律讀「預設分區」（IpNames[0] = IP0），不吃 RecipeStore.SelectedIp：
                // 人員在相機工作台開過某台（例 IP5）後 SelectedIp 會停在那台 → 原本下一片會把 IP5 當預設送給全部相機。
                // 每台各自的 IPnn 配方另由 LoadRecipeAllAsync 經 cam_recipes 送（不受影響）。
                var defPart = svc.RecipeStore.IpNames.Count > 0 ? svc.RecipeStore.IpNames[0] : "IP0";
                var ensure = svc.Recipes.EnsureRecipeExists(recipe, defPart);
                var xml = svc.Recipes.ToXmlString(ensure.Recipe);
                // #16/#32 + 存圖設定：per-recipe RecipeSaving 經 recipe_saving 一併送 IP
                var saving = svc.Recipes.LoadRecipeSetting(recipe).BuildRecipeSavingJson();
                // UI 顯示同步（不影響送出內容）：只有在工作台沒選別台時才跟著切
                if (svc.RecipeStore.SelectedIp == defPart)
                    Avalonia.Threading.Dispatcher.UIThread.Post(() => svc.RecipeStore.Select(recipe));
                var (ipOk0, ipErr) = await LoadRecipeAllAsync(svc, recipe, panelId, xml, saving);
                if (svc.Config.Grab.BypassCcds.Count > 0)
                    svc.Log.Warn($"CF_LOAD_RECIPE：略過的 CCD（不檢，CF_GET_RESULT 第 3 參數回報上位機）：{NotInspected(svc)}");
                if (!ipOk0)
                {
                    svc.Log.Warn($"CF_LOAD_RECIPE：IP 拒絕載入配方 '{recipe}' — {ipErr}");
                    svc.Issues.Raise(Issues.P07(recipe, ipErr));
                    up.LastError = $"IP 拒絕載入配方 {recipe}：{ipErr}";
                    return false;
                }
                svc.Issues.Resolve("P07");
                svc.LastLoad = (recipe, panelId);

                // Grab 預熱（全部 Grab 一起；上下排各一台）：相機開不起來（台數不足 / 開啟失敗 / 被佔用 / RDMA 連不上）
                // = 這片取不了像 → 回失敗並寫明是哪台 Grab、什麼原因（2026-12-05 起）。
                // Grab 連不上（例外）維持舊行為：CF_READY 已會回未就緒，這裡不重複擋。
                var (armOk, armErr) = await ArmAllAsync(svc, recipe, panelId);
                if (!armOk) { up.LastError = armErr; return false; }
                return true;
            }
            catch (Exception ex)
            {
                // 原本是 catch { return false; }：例外被整個吞掉，上位機只看到無資訊的
                // 「load recipe failed」，連「配方檔找不到」還是「IP 連不上」都分不出來。
                svc.Log.Error($"CF_LOAD_RECIPE 失敗（recipe='{recipe}' panel='{panelId}'）：" +
                              $"{ex.GetType().Name}: {ex.Message}");
                return false;
            }
        };

        // CF_GRAB_START → Grab GRAB_START（觸發本體；已 ARM 時僅 ms 級）。
        // frames_per_panel 取 appsettings Grab.FramesPerPanel（0=連續 legacy）。
        // Grab 未連線/失敗 → false → 上位機收 ERR（誠實失敗，不假 OK）。
        up.OnGrabStart = async timeoutMs =>
        {
            try
            {
                var timeout = int.TryParse(timeoutMs, out var t) && t > 0 ? t : 40000;
                // fpp=0（appsettings 無 Grab 區段時的 C# 預設）= 連續模式：收滿不會自動停、
                // 只能靠 CF_STOP 收尾。生產應設每片張數 → 大聲警告，避免 8/M 靜默走錯模式。
                if (svc.Config.Grab.FramesPerPanel <= 0)
                    svc.Log.Warn("CF_GRAB_START：Grab.FramesPerPanel 未設定（=0，連續模式）——" +
                                 "收滿不會自動停，生產請在 appsettings.json 的 Grab 區段設定每片每台張數");
                svc.LastGrabStartAt = DateTime.Now;     // 生產中（60 秒內有取像）→ 主機網路設定鎖住
                // 全部 Grab 一起觸發（並行，各自 ms 級）；任一台失敗 → 整片失敗並寫明哪台
                var disabled = svc.Config.Grab.BypassCcds.ToList();
                var starts = await Task.WhenAll(svc.Connection.AllGrabs().Select(async g =>
                {
                    try { return (g.Name, Resp: await g.Client.GrabStartAsync(timeout, svc.Config.Grab.FramesPerPanel, disabled), Err: ""); }
                    catch (Exception ex) { return (g.Name, Resp: (JsonNode?)null, Err: ex.Message); }
                }));
                var bad = starts.Where(r => r.Err != "" || r.Resp?["status"]?.GetValue<string>() != "OK").ToList();
                foreach (var r in bad)
                {
                    var err = r.Err != "" ? $"連不上（{r.Err}）" : r.Resp?["error"]?.GetValue<string>() ?? "無回應";
                    svc.Log.Warn($"GRAB_START 失敗（{GrabLabel(svc, r.Name)}）：{err}");
                    if (r.Resp is not null) svc.Issues.Raise(Issues.P02($"{GrabLabel(svc, r.Name)}：{ArmReason(r.Resp)}", err, IsBusy(r.Resp)));
                }
                if (bad.Count > 0)
                {
                    up.LastError = "取像失敗：" + string.Join("；", bad.Select(r =>
                        $"{GrabLabel(svc, r.Name)} {(r.Err != "" ? "連不上" : ArmReason(r.Resp))}"));
                    return false;
                }
                // A9 整片節拍逾時：timeout_ms（沒給 40 s）到時 Grab 還沒 done → 開 P05 卡、CF_GET_RESULT 列待確認
                _ = PanelHealth.WatchPanel(svc, timeout);
                return true;
            }
            catch (Exception ex)
            {
                svc.Log.Warn($"GRAB_START 例外：{ex.Message}");
                up.LastError = $"Grab 連不上（{ex.Message}）";
                return false;
            }
        };

        // CF_STOP（#25）→ Grab GRAB_STOP（停取像＋斷 RDMA，teardown 解除 ARM）。
        up.OnStop = async () =>
        {
            try
            {
                // 全部 Grab 一起停；任一台失敗 → 回失敗並寫明（原本 catch { return false; } 無 log）
                var errs = new List<string>();
                await Task.WhenAll(svc.Connection.AllGrabs().Select(async g =>
                {
                    try
                    {
                        var resp = await g.Client.GrabStopAsync();
                        if (resp?["status"]?.GetValue<string>() != "OK")
                            lock (errs) errs.Add($"{GrabLabel(svc, g.Name)}：{resp?["error"]?.GetValue<string>() ?? "無回應"}");
                    }
                    catch (Exception ex) { lock (errs) errs.Add($"{GrabLabel(svc, g.Name)} 連不上（{ex.Message}）"); }
                }));
                if (errs.Count > 0) { up.LastError = string.Join("；", errs); svc.Log.Warn($"CF_STOP 失敗：{up.LastError}"); }
                return errs.Count == 0;
            }
            catch (Exception ex)
            {
                up.LastError = ex.Message;
                svc.Log.Warn($"CF_STOP 例外：{ex.Message}");
                return false;
            }
        };

        // CF_GET_RESULT → 由 IP 列舉缺陷結果夾組「路徑,逗號 + 缺陷數,逗號」(非 JSON，對齊契約)
        // ⚠️ 已知限制（docs/code_review_20260802.md K1）：下方 catch 把例外吞成「空結果」，
        // 且 UpstreamServer 對本命令一律回 OK → IP 離線時上位機會把「查詢失敗」誤讀成「本批 0 筆結果」。
        // CF_READY → 以心跳確認過的連線狀態判定（ConnectionManager 每 2.5s CHECK_HEALTH，連續 2 次失敗才判斷線）。
        // 兩個節點都連上、且不在診斷模式（機況助手關閉）才回 OK；否則 ERR 並寫明原因（現場人員據此查線/查服務）。
        up.OnReady = () =>
        {
            var c = svc.Connection;
            var missing = new List<string>();
            if (!c.IsGrabConnected && !c.Suspended.ContainsKey("GrabA"))
            {
                var g = svc.Config.Nodes.TryGetValue("GrabA", out var gn) ? $"{gn.Host}:{gn.Port}" : "未設定";
                missing.Add($"{GrabLabel(svc, "GrabA")} 未連線（{g}）");
            }
            foreach (var e in c.ExtraGrabs.Where(e => !e.Connected && !c.Suspended.ContainsKey(e.Name)))
            {
                var g = svc.Config.Nodes.TryGetValue(e.Name, out var gn) ? $"{gn.Host}:{gn.Port}" : "未設定";
                missing.Add($"{GrabLabel(svc, e.Name)} 未連線（{g}）");
            }
            // 剛恢復連線的節點：配方重送 / 重新預熱完成前不算就緒（避免用預設配方檢測）
            foreach (var n in svc.PendingReload.Keys) missing.Add($"{n} 剛恢復連線，正在重送配方");
            if (!c.IsIpConnected && !c.Suspended.ContainsKey(svc.Config.ActiveIpNode))
            {
                var ip = svc.Config.ActiveIp is { } n ? $"{n.Host}:{n.Port}" : "未設定";
                missing.Add($"IP 未連線（{ip}）");
            }
            foreach (var e in c.ExtraIps.Where(e => !e.Connected && !c.Suspended.ContainsKey(e.Name)))
            {
                var ip = svc.Config.Nodes.TryGetValue(e.Name, out var n2) ? $"{n2.Host}:{n2.Port}" : "未設定";
                missing.Add($"IP {e.Name} 未連線（{ip}）");
            }
            // 機況助手（Loop + 大模型）開著 = 診斷模式：大模型佔 Spark 大部分記憶體，不可送料生產
            if (svc.DiagMode.Active) missing.Add(svc.DiagMode.Reason);
            // 未就緒原因也上主控台（原本只回給上位機，Control 畫面看不到；盤點 2026-12-05）
            if (missing.Count == 0) svc.Issues.Resolve("P09");
            else svc.Issues.Raise(Issues.P09(string.Join("；", missing)));
            return missing.Count == 0 ? (true, "") : (false, string.Join("；", missing));
        };

        // CF_GET_RESULT（2026-12-05 改）：
        //   ① 主 IP 查不到結果夾 → 回 ERR「result unavailable」（原本回 OK + 缺陷 0 → 上位機當成乾淨 PASS）。
        //   ② 結果可信度檢查（PanelHealth）：缺張 / 收圖遺失 / 對位失敗 / 取像中斷線的台 → 併入第 3 參數（未檢清單 = 待確認）
        //      並開異常卡；額外 IP 查不到 → 它負責的台無法確認 → 同樣回 ERR。
        up.OnGetResult = async () =>
        {
            var folders = new JsonArray();
            bool anyFiltered = false, anyKnown = false;   // IP 回 panel_filtered / panel_known（只取這一片）
            foreach (var (name, client) in svc.Connection.AllIps())
            {
                try
                {
                    // 只取這一片（上位機最近一次 CF_LOAD_RECIPE 的 panel_id）；原本掃全部日期 → 缺陷數混入歷史片
                    // 逾時 15 s（IpClient 預設；A10）：IP 卡住 → 丟「<節點> LIST_DEFECT_FOLDERS 逾時 15 秒」→ 回 ERR
                    var r = svc.LastLoad is { } ll
                        // 片號空 → Grab 用配方名算 hash（grab main.cpp set_load_recipe），兩邊要一致才查得到
                        ? await client.ListPanelFoldersAsync(IpClient.PanelHash(string.IsNullOrEmpty(ll.PanelId) ? ll.Recipe : ll.PanelId))
                        : await client.ListDefectFoldersAsync("");
                    // 讀到一半 IP 斷線 → 回應是 null（不會丟例外）→ 原本會變成「0 缺陷 OK」= 假 PASS
                    if (r is null) throw new InvalidOperationException("連線中斷，沒有回應");
                    if (r?["status"]?.GetValue<string>() is { } st && st != "OK")
                        throw new InvalidOperationException(r?["error"]?.GetValue<string>() ?? st);
                    if (svc.LastLoad is not null && r?["panel_filtered"] is null && !_warnedOldIp.Contains(name))
                    {
                        _warnedOldIp.Add(name);
                        svc.Log.Warn($"CF_GET_RESULT：{name} 是舊版 IP（不支援只取這一片），回傳的是全部歷史結果夾 → 請更新 IP");
                    }
                    if (r?["panel_filtered"] is not null) anyFiltered = true;
                    if ((bool?)r?["panel_known"] == true) anyKnown = true;
                    foreach (var f in r?["folders"]?.AsArray() ?? new JsonArray()) folders.Add(f?.DeepClone());
                }
                catch (Exception ex)
                {
                    var err = $"Spark {name} 沒有回應（{ex.Message}）";
                    svc.Log.Warn($"CF_GET_RESULT：{err}");
                    svc.Issues.Raise(Issues.P08(err));
                    return new UpstreamServer.GetResultPayload("", "", NotInspected(svc), Ok: false, Error: err);
                }
            }
            svc.Issues.Resolve("P08");

            var unreliable = new List<UnreliableCam>();
            try
            {
                var (bad, seen) = await PanelHealth.EvaluateAsync(svc);
                unreliable = bad;
                PanelHealth.Report(svc.Issues, bad, seen, _alignStreak);
                if (bad.Count > 0)
                    svc.Log.Warn($"CF_GET_RESULT：待確認 {string.Join("、", bad.Select(b => $"CCD{b.Cam:00}（{b.Code}）"))}");
            }
            catch (Exception ex)
            {
                // 檢查不了 = 不知道哪幾台缺張 / 斷線 → 不能當全部可信回 OK（假 PASS），回失敗讓上位機處理
                var err = $"結果可信度檢查失敗（{ex.Message}）";
                svc.Log.Warn($"CF_GET_RESULT：{err}");
                svc.Issues.Raise(Issues.P08(err));
                return new UpstreamServer.GetResultPayload("", "", NotInspected(svc), Ok: false, Error: err);
            }

            // P11 候選異常多（只提醒，不影響結果）：過濾前候選 ≥ 配方 CandWarnCount（預設 10000）的台
            try
            {
                // 門檻用配方自己的 CandWarnCount（過濾前候選），不用 MaxDefectCountPass（過濾後缺陷）；0 = 關
                int thr = svc.LastLoad is { } l2 ? svc.Recipes.LoadRecipeSetting(l2.Recipe).CandWarnCount : 10000;
                var noisy = thr <= 0 ? new List<KeyValuePair<int, long>>()
                    : PanelHealth.LastCandMax.Where(kv => kv.Value >= thr).OrderBy(kv => kv.Key).ToList();
                if (noisy.Count > 0)
                {
                    var names = string.Join("、", noisy.Take(6).Select(kv => $"CCD{kv.Key:00}")) + (noisy.Count > 6 ? $" 等 {noisy.Count} 台" : "");
                    svc.Issues.Raise(Issues.P11(names, noisy.Max(kv => kv.Value), thr));
                    svc.Log.Warn($"CF_GET_RESULT：候選點異常多（只提醒）{names}，最多 {noisy.Max(kv => kv.Value)} 顆");
                }
                else svc.Issues.Resolve("P11");
            }
            catch (Exception ex) { svc.Log.Warn($"P11 檢查略過（{ex.Message}）"); }

            // P06 爆量：缺陷數達上限的張（10000 = kDefectCap / 爆點停算代表值）→ 主控台列出是哪幾台
            var flood = folders.Select(f => (Name: f?["folder_name"]?.GetValue<string>() ?? "", Cnt: (int?)f?["defect_count"] ?? 0))
                               .Where(f => f.Cnt >= 10000).ToList();
            if (flood.Count > 0)
            {
                var cams = flood.Select(f => f.Name.Split('_')[0]).Distinct().OrderBy(x => x).ToList();
                svc.Issues.Raise(Issues.P06(string.Join("、", cams.Take(6)) + (cams.Count > 6 ? $" 等 {cams.Count} 台" : ""), flood.Count));
            }
            else svc.Issues.Resolve("P06");

            var notInspected = NotInspected(svc, unreliable.Select(u => u.Cam));
            if (folders.Count == 0)
            {
                // 沒有任何一台 Spark 認得這片（例：IP 重啟過 → 記憶體裡的結果夾索引清空；或片號對不上）
                // → 不知道結果，不能回「0 缺陷 OK」（假 PASS）。舊版 IP 沒有 panel_known 才維持舊行為。
                if (svc.LastLoad is not null && anyFiltered && !anyKnown)
                {
                    var err = "這片在 Spark 找不到任何結果（Spark 可能重啟過，或片號對不上）";
                    svc.Log.Warn($"CF_GET_RESULT：{err}");
                    svc.Issues.Raise(Issues.P08(err));
                    return new UpstreamServer.GetResultPayload("", "", NotInspected(svc), Ok: false, Error: err);
                }
                return new UpstreamServer.GetResultPayload("", "0", notInspected);
            }
            var paths  = string.Join(",", folders.Select(f => f?["folder_name"]?.GetValue<string>() ?? ""));
            var counts = string.Join(",", folders.Select(f =>
            {
                try { return (f?["defect_count"]?.GetValue<int>() ?? 0).ToString(); } catch { return "0"; }
            }));
            return new UpstreamServer.GetResultPayload(paths, counts, notInspected);
        };

        // OnCheckAlign / OnSetAlign：對位仍不綁 → UpstreamServer 回誠實失敗（決策 A，待 #1/Step4）。
        // OnGrabStart / OnStop 已於上方接真 GrabClient（2026-07-21 觸發鏈）；Grab 離線時自然 ERR。
    }

    /// <summary>
    /// LOAD_RECIPE 同時送主 IP 與所有額外 IP（55 台平分到兩台 Spark）。每台拿到同一組參數：
    /// 每台配方 / 樣板 / 偵測參數依 camId 套用，IP 收不到的台自然用不到。全部 OK 才算成功；錯誤訊息寫明哪台 IP。
    /// MainWindowViewModel 手動載入配方也走這裡。
    /// </summary>
    public static async System.Threading.Tasks.Task<(bool Ok, string Error)> LoadRecipeAllAsync(
        AppServices svc, string recipe, string panelId, string xml, System.Text.Json.Nodes.JsonObject? saving,
        string? onlyIp = null)
    {
        var share = svc.Config.ShareSetting.BuildShareFlagsJson();
        var camRecipes = svc.Recipes.LoadCamRecipeXmls(recipe);
        var camGoldens = svc.Recipes.LoadCamGoldens(recipe);
        var camDetect = svc.Recipes.LoadCamDetect(recipe);
        // onlyIp：只送這一台（Spark 重啟後自動重送用，不打擾正在跑的另一台）
        var tasks = svc.Connection.AllIps().Where(ip => onlyIp is null || ip.Name == onlyIp).Select(async ip =>
        {
            try
            {
                var resp = await ip.Client.LoadRecipeAsync(recipe, panelId, xml, recipeSaving: saving, shareFlags: share,
                                                           bypassCams: svc.Config.Grab.BypassCcds, camRecipes: camRecipes,
                                                           camGoldens: camGoldens, camDetect: camDetect);
                return resp?["status"]?.GetValue<string>() == "OK"
                    ? (true, "")
                    : (false, $"{ip.Name}：{resp?["error"]?.GetValue<string>() ?? "無回應"}");
            }
            catch (Exception ex) { return (false, $"{ip.Name}：{ex.Message}"); }
        }).ToList();
        var results = await System.Threading.Tasks.Task.WhenAll(tasks);
        var errs = results.Where(r => !r.Item1).Select(r => r.Item2).ToList();
        return (errs.Count == 0, string.Join("；", errs));
    }

    // 未檢 CCD 清單（CF_GET_RESULT 第 3 參數）：例 "CCD05,CCD12"；沒有略過 = ""。
    private static string NotInspected(AppServices svc) => NotInspected(svc, Enumerable.Empty<int>());

    /// <summary>第 3 參數 = 略過（不檢）∪ 這片結果不可信（待確認）的 CCD。</summary>
    private static string NotInspected(AppServices svc, IEnumerable<int> unreliable) =>
        string.Join(",", svc.Config.Grab.BypassCcds.Concat(unreliable).Distinct().OrderBy(n => n).Select(n => $"CCD{n:00}"));

    private static readonly HashSet<string> _warnedOldIp = new();

    // 每台連續對位失敗片數（P04 卡片顯示「已連續 N 片」；該台恢復即清除）
    private static readonly Dictionary<int, int> _alignStreak = new();

    /// <summary>Grab 節點名 → 人話（上排 Grab / 下排 Grab）；裝機設定沒指定就用節點名。</summary>
    internal static string GrabLabel(AppServices svc, string node) =>
        svc.NodeLabels.TryGetValue(node, out var l) ? l : node == "GrabA" ? "Grab" : node;

    /// <summary>全部 Grab：LOAD_RECIPE（panel_id）+ GRAB_ARM（帶停用相機）。回 (成功, 給上位機的原因)。</summary>
    public static async Task<(bool Ok, string Error)> ArmAllAsync(AppServices svc, string recipe, string panelId)
    {
        var disabled = svc.Config.Grab.BypassCcds.ToList();
        var res = await Task.WhenAll(svc.Connection.AllGrabs().Select(async g =>
        {
            try
            {
                await g.Client.LoadRecipeAsync(recipe, panelId);
                return (g.Name, Arm: await g.Client.GrabArmAsync(disabled, CamCountFor(svc, g.Name, disabled)), Ex: (string?)null);
            }
            catch (Exception ex) { return (g.Name, Arm: (JsonNode?)null, Ex: ex.Message); }
        }));
        var errs = new List<string>();
        foreach (var r in res)
        {
            if (r.Ex is not null)
            {
                svc.Log.Warn($"{GrabLabel(svc, r.Name)} 預熱不可用（{r.Ex}）— CF_GRAB_START 時將誠實回 ERR 或冷啟");
                continue;
            }
            if (r.Arm?["status"]?.GetValue<string>() == "OK") continue;
            var err = r.Arm?["error"]?.GetValue<string>() ?? "無回應";
            svc.Log.Warn($"{GrabLabel(svc, r.Name)} 預熱（GRAB_ARM）失敗：{err}");
            svc.Issues.Raise(Issues.P02($"{GrabLabel(svc, r.Name)}：{ArmReason(r.Arm)}", err, IsBusy(r.Arm), r.Name));
            errs.Add($"{GrabLabel(svc, r.Name)} {ArmReason(r.Arm)}");
        }
        if (errs.Count > 0) return (false, "相機開不起來：" + string.Join("；", errs));
        svc.Issues.Resolve("P02");
        return (true, "");
    }

    /// <summary>有停用相機時，這台 Grab 本次要開幾台（裝機設定綁在它的相機 − 停用的）；沒停用或不知道 → 0（照 Grab 自己的設定）。</summary>
    internal static int CamCountFor(AppServices svc, string grabNode, IReadOnlyCollection<int> disabled)
    {
        if (disabled.Count == 0 || !svc.GrabCams.TryGetValue(grabNode, out var cams) || cams.Length == 0) return 0;
        var n = cams.Count(c => !disabled.Contains(c));
        return n > 0 ? n : 0;
    }

    internal static bool IsBusy(JsonNode? resp) { try { return resp?["detail"]?["kind"]?.GetValue<string>() == "busy"; } catch { return false; } }

    /// <summary>Grab GRAB_ARM / GRAB_START 失敗 → 人話原因（Grab 回 detail 時用它；舊版只有 error 字串）。</summary>
    internal static string ArmReason(JsonNode? resp)
    {
        var d = resp?["detail"];
        var err = resp?["error"]?.GetValue<string>() ?? "無回應";
        if (d is null) return err;
        string Kind() { try { return d["kind"]?.GetValue<string>() ?? ""; } catch { return ""; } }
        switch (Kind())
        {
            case "cam_count":
            {
                var miss = d["missing"] as JsonArray;
                var list = miss is { Count: > 0 } ? "，少了 " + string.Join("、", miss.Select(m => m?.ToString())) : "";
                return $"只找到 {(int?)d["available"] ?? 0} 台相機，需要 {(int?)d["requested"] ?? 0} 台{list}";
            }
            case "cam_open":
            {
                var failed = (d["failed"] as JsonArray ?? new JsonArray()).OfType<JsonObject>()
                    .Select(f => $"{(string?)f["cam"] ?? "?"}（序號 {(string?)f["serial"] ?? "?"}）").ToList();
                return failed.Count > 0 ? $"相機開啟失敗：{string.Join("、", failed)}" : err;
            }
            case "rdma":
                return $"Grab 連不上 Spark（{(string?)d["dest"] ?? "?"}）";
            case "cam_identity":
                return "相機身分不對（有相機沒有設定 CCD 編號，或編號重複）→ 到裝機設定 ① 掃描並設定";
            case "busy":
                return "相機正被其他程式使用（一鍵取像、pylon Viewer、eBUS Player、調機工具）→ 關掉那個程式後再試";
            default:
                return err;
        }
    }
}
