using System;
using System.Collections.Generic;
using System.Linq;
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
                svc.RecipeStore.Select(recipe);
                var xml = svc.Recipes.ToXmlString(svc.RecipeStore.Recipe);
                // #16/#32 + 存圖設定：per-recipe RecipeSaving 經 recipe_saving 一併送 IP
                var saving = svc.RecipeStore.RecipeSaving.BuildRecipeSavingJson();
                var (ipOk0, ipErr) = await LoadRecipeAllAsync(svc, recipe, panelId, xml, saving);
                if (svc.Config.Grab.BypassCcds.Count > 0)
                    svc.Log.Warn($"CF_LOAD_RECIPE：略過的 CCD（不檢，CF_GET_RESULT 第 3 參數回報上位機）：{NotInspected(svc)}");
                if (!ipOk0)
                {
                    svc.Log.Warn($"CF_LOAD_RECIPE：IP 拒絕載入配方 '{recipe}' — {ipErr}");
                    return false;
                }

                try
                {
                    await svc.Connection.Grab.LoadRecipeAsync(recipe, panelId);
                    var arm = await svc.Connection.Grab.GrabArmAsync();
                    if (arm?["status"]?.GetValue<string>() != "OK")
                        svc.Log.Warn($"Grab 預熱（GRAB_ARM）失敗：{arm?["error"]?.GetValue<string>() ?? "無回應"} — GRAB_START 將冷啟或失敗");
                }
                catch (Exception ex)
                {
                    svc.Log.Warn($"Grab 預熱不可用（{ex.Message}）— CF_GRAB_START 時將誠實回 ERR 或冷啟");
                }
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
                var resp = await svc.Connection.Grab.GrabStartAsync(timeout, svc.Config.Grab.FramesPerPanel);
                var ok = resp?["status"]?.GetValue<string>() == "OK";
                if (!ok) svc.Log.Warn($"GRAB_START 失敗：{resp?["error"]?.GetValue<string>() ?? "無回應"}");
                return ok;
            }
            catch (Exception ex) { svc.Log.Warn($"GRAB_START 例外：{ex.Message}"); return false; }
        };

        // CF_STOP（#25）→ Grab GRAB_STOP（停取像＋斷 RDMA，teardown 解除 ARM）。
        up.OnStop = async () =>
        {
            try
            {
                var resp = await svc.Connection.Grab.GrabStopAsync();
                return resp?["status"]?.GetValue<string>() == "OK";
            }
            catch { return false; }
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
            if (!c.IsGrabConnected)
            {
                var g = svc.Config.Nodes.TryGetValue("GrabA", out var gn) ? $"{gn.Host}:{gn.Port}" : "未設定";
                missing.Add($"Grab 未連線（{g}）");
            }
            if (!c.IsIpConnected)
            {
                var ip = svc.Config.ActiveIp is { } n ? $"{n.Host}:{n.Port}" : "未設定";
                missing.Add($"IP 未連線（{ip}）");
            }
            foreach (var e in c.ExtraIps.Where(e => !e.Connected))
            {
                var ip = svc.Config.Nodes.TryGetValue(e.Name, out var n2) ? $"{n2.Host}:{n2.Port}" : "未設定";
                missing.Add($"IP {e.Name} 未連線（{ip}）");
            }
            // 機況助手（Loop + 大模型）開著 = 診斷模式：大模型佔 Spark 大部分記憶體，不可送料生產
            if (svc.DiagMode.Active) missing.Add(svc.DiagMode.Reason);
            return missing.Count == 0 ? (true, "") : (false, string.Join("；", missing));
        };

        up.OnGetResult = async () =>
        {
            try
            {
                // 55 台平分到兩台 Spark：各台 IP 的結果夾合併（主 IP 在前；額外 IP 失敗 → 記警告、照回主 IP 的）
                var folders = new JsonArray();
                foreach (var (name, client) in svc.Connection.AllIps())
                {
                    try
                    {
                        var r = await client.ListDefectFoldersAsync("");
                        foreach (var f in r?["folders"]?.AsArray() ?? new JsonArray()) folders.Add(f?.DeepClone());
                    }
                    catch (Exception ex) when (client != svc.Connection.Ip) { svc.Log.Warn($"CF_GET_RESULT：IP {name} 查詢失敗：{ex.Message}"); }
                }
                if (folders.Count == 0)
                    return new UpstreamServer.GetResultPayload("", "0", NotInspected(svc));
                var paths  = string.Join(",", folders.Select(f => f?["folder_name"]?.GetValue<string>() ?? ""));
                var counts = string.Join(",", folders.Select(f =>
                {
                    try { return (f?["defect_count"]?.GetValue<int>() ?? 0).ToString(); } catch { return "0"; }
                }));
                return new UpstreamServer.GetResultPayload(paths, counts, NotInspected(svc));
            }
            catch { return new UpstreamServer.GetResultPayload("", "0", NotInspected(svc)); }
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
        AppServices svc, string recipe, string panelId, string xml, System.Text.Json.Nodes.JsonObject? saving)
    {
        var share = svc.Config.ShareSetting.BuildShareFlagsJson();
        var camRecipes = svc.Recipes.LoadCamRecipeXmls(recipe);
        var camGoldens = svc.Recipes.LoadCamGoldens(recipe);
        var camDetect = svc.Recipes.LoadCamDetect(recipe);
        var tasks = svc.Connection.AllIps().Select(async ip =>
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
    private static string NotInspected(AppServices svc) =>
        string.Join(",", svc.Config.Grab.BypassCcds.Distinct().OrderBy(n => n).Select(n => $"CCD{n:00}"));
}
