using System;
using System.Collections.Generic;
using System.Collections.ObjectModel;
using System.IO;
using System.Linq;
using System.Text.Json;
using System.Text.Json.Nodes;
using System.Threading.Tasks;
using Avalonia.Threading;
using CommunityToolkit.Mvvm.ComponentModel;
using CommunityToolkit.Mvvm.Input;
using CfAoiControl.Controllers;
using CfAoiControl.Models;
using CfAoiControl.Services;

namespace CfAoiControl.ViewModels;

/// <summary>
/// 系統設定 →「備份還原」分頁（2026-12-09 Addis：備份、還原、換版、映像檔、換新機、Control 本身全部放這裡；一律手動、可指定位置）。
/// 節點的事都經代理 MAINT（cfaoi_maint.py）。會動到生產的動作（還原、換版、關機）一律先內嵌確認。
/// </summary>
public sealed partial class BackupRestoreViewModel : ObservableObject
{
    private readonly AppServices _svc;
    private readonly MaintService _m;
    private Func<Task>? _pending;

    public ObservableCollection<MaintNode> Nodes { get; } = new();
    public ObservableCollection<MaintService.BackupFile> Backups { get; } = new();
    public ObservableCollection<RestoreRow> RestoreRows { get; } = new();
    public ObservableCollection<MaintService.DiskImage> Images { get; } = new();

    /// <summary>View 注入：選資料夾 / 選檔（需要 TopLevel）。</summary>
    public Func<string, Task<string?>>? PickFolder { get; set; }
    public Func<string, string[], Task<string?>>? PickFile { get; set; }

    [ObservableProperty] private int subTab;
    [ObservableProperty] private bool isBusy;
    [ObservableProperty] private string status = "";
    [ObservableProperty] private string logText = "";
    [ObservableProperty] private bool awaitingConfirm;
    [ObservableProperty] private string confirmText = "";

    // 存放位置（每次手動執行時可改；記在 config\maint_settings.json）
    [ObservableProperty] private string backupFolder = "";
    [ObservableProperty] private string imageFolder = "";
    [ObservableProperty] private string controlFolder = "";
    [ObservableProperty] private string bundlePath = "";
    [ObservableProperty] private string backupNote = "";

    // 還原
    [ObservableProperty] private MaintService.BackupFile? selectedBackup;
    [ObservableProperty] private MaintNode? restoreTarget;
    [ObservableProperty] private bool restoreBinaries;
    [ObservableProperty] private string restoreSummary = "";
    private string _restoreUid = "";
    private MaintNode? _restoreUidNode;

    // Control 本身還原
    [ObservableProperty] private bool restoreControlConfig = true;
    [ObservableProperty] private bool restoreControlRecipes = true;

    // 映像檔
    [ObservableProperty] private MaintNode? imageNode;
    [ObservableProperty] private MaintService.DiskImage? selectedImage;

    // 換新機台
    [ObservableProperty] private MaintNode? replaceNode;
    [ObservableProperty] private string replaceState = "";

    public string ShareCommand =>
        $"New-SmbShare -Name CFAOI-IMAGES -Path \"{(ImageFolder == "" ? @"D:\CFAOI-IMAGES" : ImageFolder)}\" -FullAccess \"{Environment.UserName}\"";

    public BackupRestoreViewModel(AppServices svc)
    {
        _svc = svc;
        _m = new MaintService(svc);
        foreach (var a in svc.Config.Agents) Nodes.Add(new MaintNode(a));
        var docs = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.UserProfile), "cf-aoi");
        backupFolder = Path.Combine(docs, "backups");
        controlFolder = Path.Combine(docs, "backups");
        imageFolder = "";
        LoadSettings();
        RefreshBackupList();
        RestoreTarget = Nodes.FirstOrDefault();
        ImageNode = Nodes.FirstOrDefault();
        ReplaceNode = Nodes.FirstOrDefault();
    }

    partial void OnImageFolderChanged(string value) => OnPropertyChanged(nameof(ShareCommand));
    partial void OnSelectedBackupChanged(MaintService.BackupFile? value)
    {
        RestoreRows.Clear(); RestoreSummary = ""; _restoreUid = "";
        if (value is null || value.IsControl) return;
        RestoreTarget = Nodes.FirstOrDefault(n => n.Label == value.Node) ?? RestoreTarget;
    }

    // ── 設定記憶 ───────────────────────────────────────────────────────
    private string SettingsPath => Path.Combine(_m.ControlConfigDir, "config", "maint_settings.json");
    private void LoadSettings()
    {
        try
        {
            if (!File.Exists(SettingsPath)) return;
            var j = JsonNode.Parse(File.ReadAllText(SettingsPath));
            backupFolder = (string?)j?["backup_folder"] ?? backupFolder;
            imageFolder = (string?)j?["image_folder"] ?? imageFolder;
            controlFolder = (string?)j?["control_folder"] ?? controlFolder;
            bundlePath = (string?)j?["bundle_path"] ?? bundlePath;
        }
        catch { }
    }
    private void SaveSettings()
    {
        try
        {
            Directory.CreateDirectory(Path.GetDirectoryName(SettingsPath)!);
            AtomicFile.WriteAllText(SettingsPath, new JsonObject
            {
                ["backup_folder"] = BackupFolder, ["image_folder"] = ImageFolder,
                ["control_folder"] = ControlFolder, ["bundle_path"] = BundlePath,
            }.ToJsonString(new JsonSerializerOptions { WriteIndented = true }));
        }
        catch { }
    }

    // ── 共用 ───────────────────────────────────────────────────────────
    /// <summary>換版 / 還原流程的等待與逾時（selftest maint 縮短用；正式值 = 預設）。</summary>
    public sealed class Timings
    {
        public TimeSpan Settle = TimeSpan.FromSeconds(3);          // Hold 後讓 Control 先斷開（舊版有連線時 stop 卡 90 秒）
        public TimeSpan Poll = TimeSpan.FromSeconds(3);            // 編譯進度輪詢
        public TimeSpan BuildDeadline = TimeSpan.FromMinutes(90);  // 編譯最長等多久（之後當失敗，不無限等）
        public TimeSpan Switch = TimeSpan.FromMinutes(8);          // update_switch（換檔 + 重啟 + 站穩檢查；起不來時代理還會換回再重啟）
        public TimeSpan Rollback = TimeSpan.FromMinutes(8);        // update_rollback（代理會先等進行中的換版結束，最多 5 分）
        public TimeSpan Reconnect = TimeSpan.FromSeconds(60);
        public TimeSpan AgentBack = TimeSpan.FromSeconds(60);
        public TimeSpan AgentRestartDelay = TimeSpan.FromSeconds(4);
    }
    public Timings T { get; } = new();
    /// <summary>selftest 用：取代「等 Control 重新連上 Grab / IP」。</summary>
    public Func<AgentConfig, TimeSpan, Task<bool>>? WaitReconnectOverride { get; set; }
    private Task<bool> WaitReconnect(AgentConfig a) => WaitReconnectOverride?.Invoke(a, T.Reconnect) ?? _m.WaitReconnectAsync(a, T.Reconnect);

    /// <summary>UI 執行緒上做（selftest 沒有 Avalonia → 直接做；以前一律 Post，沒有 UI 迴圈時 IsBusy 永遠不會清掉）。</summary>
    private static void Ui(Action a)
    {
        if (Avalonia.Application.Current is null || Dispatcher.UIThread.CheckAccess()) a();
        else Dispatcher.UIThread.Post(a);
    }

    private readonly object _logLock = new();
    private void Log(string s) => Ui(() =>
    {
        lock (_logLock)
        {
            LogText = $"{DateTime.Now:HH:mm:ss}  {s}\n" + (LogText.Length > 20000 ? LogText[..20000] : LogText);
            Status = s;
        }
    });

    private async Task RunAsync(string title, Func<Task> work)
    {
        if (IsBusy) { Status = "上一個動作還在進行中，等它結束再按"; return; }
        IsBusy = true; Status = title + "…";
        try { await Task.Run(work); Log("✓ " + title + " 完成"); }
        catch (Exception ex) { Log("✗ " + title + "：" + ex.Message); }
        finally { Ui(() => IsBusy = false); }
    }

    private void Ask(string text, Func<Task> action)
    {
        if (IsBusy) { Status = "上一個動作還在進行中，等它結束再按"; return; }
        ConfirmText = text; _pending = action; AwaitingConfirm = true;
    }
    [RelayCommand] private async Task Confirm() { AwaitingConfirm = false; var p = _pending; _pending = null; if (p is not null) await p(); }
    [RelayCommand] private void CancelConfirm() { AwaitingConfirm = false; _pending = null; Status = "已取消"; }

    [RelayCommand] private async Task ChooseBackupFolder() { if (await Pick("備份存放位置") is { } f) { BackupFolder = f; SaveSettings(); RefreshBackupList(); } }
    [RelayCommand] private async Task ChooseImageFolder() { if (await Pick("映像檔存放位置") is { } f) { ImageFolder = f; SaveSettings(); RefreshImages(); } }
    [RelayCommand] private async Task ChooseControlFolder() { if (await Pick("Control 備份存放位置") is { } f) { ControlFolder = f; SaveSettings(); } }
    [RelayCommand]
    private async Task ChooseBundle()
    {
        if (PickFile is null) return;
        if (await PickFile("選更新包（cf-aoi.bundle）", new[] { "*.bundle" }) is { } f) { BundlePath = f; SaveSettings(); }
    }
    private async Task<string?> Pick(string title) => PickFolder is null ? null : await PickFolder(title);

    // ── 機台狀態 ───────────────────────────────────────────────────────
    /// <summary>自動化（2026-12-09）：第一次打開「備份還原」分頁就自動讀各機台狀態（MAINT info 只讀），不用先按「讀取狀態」。</summary>
    private bool _autoRefreshed;
    public void AutoRefreshOnce()
    {
        if (_autoRefreshed || IsBusy) return;
        _autoRefreshed = true;
        RefreshNodesCommand.Execute(null);
    }

    [RelayCommand] private Task RefreshNodes() => RunAsync("讀取各機台狀態", async () =>
    {
        await Task.WhenAll(Nodes.Select(async n =>
        {
            try
            {
                var d = await MaintService.Client(n.Config).MaintAsync("info", null, TimeSpan.FromSeconds(20)) as JsonObject;
                Ui(() => n.Apply(d));
            }
            catch (Exception ex) { Log($"{n.Label}：{ex.Message}（代理是舊版沒有 MAINT 的話，要先更新代理）"); Ui(() => n.SetError("連不上")); }
        }));
    });

    // ── 1. 機台備份 ────────────────────────────────────────────────────
    [RelayCommand] private Task BackupSelected() => RunAsync("備份勾選的機台", async () =>
    {
        var sel = Nodes.Where(n => n.Selected).ToList();
        if (sel.Count == 0) throw new InvalidOperationException("沒有勾選機台");
        var root = BackupFolder;
        SaveSettings();
        foreach (var n in sel)
        {
            try
            {
                var p = await _m.BackupNodeAsync(n.Config, root, BackupNote, Log);
                Log($"✓ {n.Label} → {p}");
            }
            catch (Exception ex) { Log($"✗ {n.Label}：{ex.Message}"); }
        }
        Ui(RefreshBackupList);
    });

    [RelayCommand] private void RefreshBackupList()
    {
        Backups.Clear();
        foreach (var b in MaintService.ListBackups(BackupFolder)) Backups.Add(b);
        if (!string.Equals(ControlFolder, BackupFolder, StringComparison.OrdinalIgnoreCase))
            foreach (var b in MaintService.ListBackups(ControlFolder).Where(b => b.IsControl)) Backups.Add(b);
    }

    [RelayCommand] private void OpenBackupFolder()
    {
        try { Directory.CreateDirectory(BackupFolder); System.Diagnostics.Process.Start("explorer.exe", BackupFolder); } catch { }
    }

    // ── 2. 還原 ────────────────────────────────────────────────────────
    [RelayCommand] private Task PreviewRestore() => RunAsync("比對差異", async () =>
    {
        if (SelectedBackup is not { IsControl: false } b) throw new InvalidOperationException("先在清單選一份機台備份");
        if (RestoreTarget is not { } t) throw new InvalidOperationException("選要還原到哪一台");
        var c = MaintService.Client(t.Config);
        var uid = await MaintService.UploadAsync(c, b.Path, "backup", Log);
        var d = await c.MaintAsync("restore_preview", new JsonObject { ["upload_id"] = uid }, TimeSpan.FromMinutes(3)) as JsonObject;
        var rows = (d?["files"] as JsonArray ?? new()).OfType<JsonObject>().Select(RestoreRow.From).ToList();
        var man = d?["manifest"];
        Ui(() =>
        {
            _restoreUid = uid; _restoreUidNode = t;
            RestoreRows.Clear();
            foreach (var r in rows.OrderBy(r => r.Order)) RestoreRows.Add(r);
            int diff = rows.Count(r => r.State is "diff" or "new"), root = rows.Count(r => r.State == "need_root");
            RestoreSummary = $"備份：{man?["host"]} {man?["time"]}（{man?["note"]}）→ 還原到 {t.Label}\n"
                           + $"{diff} 個不同 / 新增（已預先勾選），{rows.Count(r => r.State == "same")} 個相同"
                           + (root > 0 ? $"，{root} 個要先在那台裝 cfaoi-apply 才能比對" : "")
                           + ((bool?)d?["same_host"] == false ? "\n⚠ 這份備份不是這台機台的（換新機時才這樣用）" : "");
        });
    });

    [RelayCommand] private void ApplyRestore()
    {
        if (_restoreUid == "" || _restoreUidNode is not { } t) { Status = "先按「比對差異」"; return; }
        var files = RestoreRows.Where(r => r.Selected).Select(r => r.Path).ToList();
        if (files.Count == 0 && !RestoreBinaries) { Status = "沒有勾選要還原的檔"; return; }
        var uid = _restoreUid; var bins = RestoreBinaries;             // 確認當下的選擇（按確認前改了勾選也不混用）
        Ask($"把 {files.Count} 個檔{(bins ? "＋執行檔" : "")}寫回 {t.Label}，並重啟它的主程式（會中斷取像幾秒）？會先自動備份目前狀態。",
            () => RunAsync($"還原 {t.Label}", async () =>
            {
                using (_m.Hold(t.Config, "還原中"))
                {
                    await Task.Delay(T.Settle);
                    var d = await MaintService.Client(t.Config).MaintAsync("restore_apply", new JsonObject
                    {
                        ["upload_id"] = uid, ["files"] = new JsonArray(files.Select(f => (JsonNode?)f).ToArray()),
                        ["binaries"] = bins, ["restart"] = true,
                    }, TimeSpan.FromMinutes(10));
                    foreach (var l in d?["log"] as JsonArray ?? new()) Log("  " + l);
                    var pre = (string?)d?["pre_restore"] ?? "";
                    if (pre == "") throw new InvalidOperationException("沒有可以寫回的檔（勾選的都是只備份或不在可還原清單），什麼都沒動");
                    Log($"還原前的狀態已備份在 {t.Label}：{pre}");
                    if ((bool?)d?["ok"] == false)                       // 以前不看：服務重啟後沒起來也顯示「完成」
                        throw new InvalidOperationException($"{t.Label} 還原後服務沒有正常起來（見上方紀錄；可用 pre-restore 備份 {pre} 再還原回去）");
                }
                Log(await WaitReconnect(t.Config) ? $"✓ Control 已重新連上 {t.Label}" : $"⚠ {t.Label} {T.Reconnect.TotalSeconds:0} 秒內沒連回來，請看系統狀態");
            }));
    }

    // ── 3. 軟體更新（換版）─────────────────────────────────────────────
    private static string Short(string sha) => sha.Length > 9 ? sha[..9] : sha;
    private static void SetState(MaintNode n, string s) => Ui(() => n.UpdateState = s);

    [RelayCommand] private Task PrepareUpdate() => RunAsync("上傳更新包並在各機台編譯", async () =>
    {
        if (!File.Exists(BundlePath)) throw new InvalidOperationException("先選更新包（cf-aoi.bundle）");
        var sel = Nodes.Where(n => n.Selected).ToList();
        if (sel.Count == 0) throw new InvalidOperationException("沒有勾選機台");
        SaveSettings();
        foreach (var n in sel) Ui(() => n.StagedSha = "");      // 上一輪編好的不算數（以前編譯失敗仍留著舊的 StagedSha）
        await Task.WhenAll(sel.Select(async n =>
        {
            var c = MaintService.Client(n.Config);
            try
            {
                SetState(n, "上傳中");
                var uid = await MaintService.UploadAsync(c, BundlePath, "bundle", s => SetState(n, s));
                var st = await c.MaintAsync("update_stage", new JsonObject { ["upload_id"] = uid }, TimeSpan.FromMinutes(5)) as JsonObject;
                var newSha = (string?)st?["new"] ?? "";
                if (newSha.Length != 40) throw new InvalidOperationException("代理沒回新版本的 sha");
                if ((bool?)st?["same"] == true) { SetState(n, "已是這個版本"); Log($"{n.Label}：已是 {Short(newSha)}，不用換"); return; }
                if ((bool?)st?["forward"] != true) Log($"⚠ {n.Label}：更新包不是目前版本的後續版本（仍可編譯，但原始碼不會快轉）");
                if ((bool?)st?["units_changed"] == true) Log($"⚠ {n.Label}：這版改了服務設定，換版後要在那台跑一次 sudo 安裝腳本");
                Log($"{n.Label}：新版本 {Short(newSha)}\n{st?["log"]}");
                await c.MaintAsync("update_build", new JsonObject { ["sha"] = newSha }, TimeSpan.FromSeconds(30));
                var until = DateTime.Now + T.BuildDeadline;
                while (true)
                {
                    await Task.Delay(T.Poll);
                    if (DateTime.Now > until) throw new TimeoutException($"編譯超過 {T.BuildDeadline.TotalMinutes:0} 分鐘沒結束，不等了");
                    var j = await c.MaintAsync("update_status", null, TimeSpan.FromSeconds(15));
                    var state = (string?)j?["state"] ?? "";
                    var jsha = (string?)j?["sha"] ?? "";
                    var last = ((string?)j?["log"] ?? "").Split('\n').LastOrDefault() ?? "";
                    if (jsha != "" && jsha != newSha) throw new InvalidOperationException($"代理上在編的是別的版本（{Short(jsha)}），可能有人同時在操作");
                    if (state == "building") { SetState(n, "編譯中：" + last); continue; }
                    if (state == "built") { Ui(() => { n.StagedSha = newSha; n.UpdateState = "編譯完成，可以換版"; }); Log($"✓ {n.Label} 編譯完成，可以換版"); break; }
                    if (state == "failed") throw new InvalidOperationException($"編譯失敗：{j?["error"]}");
                    // idle 等：代理重啟過，編譯中斷（以前這裡無限迴圈、整頁卡在忙碌中）
                    throw new InvalidOperationException($"代理狀態變成「{state}」（代理重啟過？）→ 編譯中斷，請重新上傳並編譯");
                }
            }
            catch (Exception ex) { SetState(n, "失敗"); Log($"✗ {n.Label}：{ex.Message}"); }
        }));
        var ready = sel.Count(n => n.StagedSha != "");
        if (ready < sel.Count) throw new InvalidOperationException($"{sel.Count - ready} 台沒有編譯好（見上方紀錄），這幾台不能換版");
    });

    [RelayCommand] private void SwitchUpdate()
    {
        var sel = Nodes.Where(n => n.Selected && n.StagedSha != "").ToList();
        if (sel.Count == 0) { Status = "勾選的機台沒有編譯好的新版（先按「上傳並編譯」）"; return; }
        // 順序：先 ip 再 Grab（Grab 換完重連時 ip 已是新版）
        var order = sel.OrderBy(n => n.IsGrab ? 1 : 0).ToList();
        Ask($"依序換版：{string.Join(" → ", order.Select(n => n.Label))}。先全部備份，再逐台換新版（每台中斷幾秒）；任何一台失敗，已換的全部自動換回舊版。機台要閒置。",
            () => RunAsync("換版", () => SwitchFlowAsync(order)));
    }

    /// <summary>
    /// 換版流程（2026-12-09 驗證後改寫）：
    ///   1. 全部確認閒置 → 2. 全部先備份（任何一台備份失敗 → 一台都不換）→ 3. 逐台 update_switch（帶 sha）→ 代理有新版就重啟代理並等它回來
    ///   → 等 Control 連回 → 4. 任何一步失敗 / 逾時 / 斷線：這台換回，之前已換好的也倒序換回（不留 ip 新、Grab 舊的半套）。
    /// </summary>
    private async Task SwitchFlowAsync(List<MaintNode> order)
    {
        foreach (var n in order)
        {
            var info = await MaintService.Client(n.Config).MaintAsync("info", null, TimeSpan.FromSeconds(20));
            if (((string?)info?["busy"] ?? "") != "") throw new InvalidOperationException($"{n.Label} 跑貨中：{info?["busy"]}，等做完再換；一台都沒換");
        }
        foreach (var n in order)
        {
            Log($"── {n.Label}：換版前備份");
            try { await _m.BackupNodeAsync(n.Config, BackupFolder, $"換版前（→ {Short(n.StagedSha)}）", Log); }
            catch (Exception ex) { throw new InvalidOperationException($"{n.Label} 換版前備份失敗，停止換版（一台都沒換）：{ex.Message}"); }
        }
        var done = new List<(MaintNode Node, string Sha)>();
        foreach (var n in order)
        {
            var sha = n.StagedSha;
            var c = MaintService.Client(n.Config);
            string why = "";
            SetState(n, "換版中");
            using (_m.Hold(n.Config, "換版中"))
            {
                try
                {
                    await Task.Delay(T.Settle);
                    var r = await c.MaintAsync("update_switch", new JsonObject { ["sha"] = sha }, T.Switch);
                    foreach (var l in r?["log"] as JsonArray ?? new()) Log("  " + l);
                    if ((bool?)r?["ok"] != true)
                        why = (bool?)r?["auto_rolled_back"] == true ? "新版服務起不來（代理已自動換回舊版）" : "新版服務沒有正常起來";
                    else if ((bool?)r?["agent_changed"] == true && !await RestartAgentAsync(n, c))
                        why = "代理換新版後沒回來";
                }
                catch (Exception ex) { why = "換版命令失敗：" + ex.Message; }   // 以前：逾時 / 斷線 / ERR 直接丟出去，不會換回
            }
            if (why == "" && !await WaitReconnect(n.Config)) why = $"{T.Reconnect.TotalSeconds:0} 秒內 Control 沒連回";
            if (why != "")
            {
                Log($"✗ {n.Label} 換版失敗（{why}）→ 自動換回舊版");
                await RollbackOneAsync(n, sha, auto: true);
                SetState(n, "失敗，已換回舊版");
                for (int i = done.Count - 1; i >= 0; i--)
                {
                    var (pn, psha) = done[i];
                    Log($"── {pn.Label} 已換新版，但 {n.Label} 失敗 → 一起換回舊版（不留半套）");
                    await RollbackOneAsync(pn, psha, auto: true);
                    SetState(pn, "已換回舊版");
                }
                var others = order.Where(x => x != n && !done.Any(d => d.Node == x)).Select(x => x.Label).ToList();
                throw new InvalidOperationException($"{n.Label} 換版失敗：{why}。"
                    + (done.Count > 0 ? $"已換好的 {string.Join("、", done.Select(d => d.Node.Label))} 也換回舊版。" : "")
                    + (others.Count > 0 ? $"{string.Join("、", others)} 沒換。" : ""));
            }
            done.Add((n, sha));
            Ui(() => { n.StagedSha = ""; n.UpdateState = "✓ 已換新版"; });     // 清掉：再按一次換版不會重送（以前會把 .prev 蓋成新版）
            Log($"✓ {n.Label} 換版完成");
        }
    }

    /// <summary>代理也有新版 → 請它重啟，等它回來。</summary>
    private async Task<bool> RestartAgentAsync(MaintNode n, AgentClient c)
    {
        Log($"  {n.Label}：代理也有新版 → 重啟代理");
        try { await c.MaintAsync("self_restart", null, TimeSpan.FromSeconds(10)); }
        catch (Exception ex) { Log($"  ⚠ {n.Label} 重啟代理命令：{ex.Message}"); }
        await Task.Delay(T.AgentRestartDelay);
        if (await MaintService.WaitAgentAsync(n.Config, T.AgentBack)) return true;
        Log($"✗ {n.Label} 代理 {T.AgentBack.TotalSeconds:0} 秒內沒回來");
        return false;
    }

    /// <summary>換回一台。auto = 換版失敗的自動退版：帶 sha（代理只退這一版，沒換上就不動）、不受跑貨中限制。不丟例外，結果寫紀錄。</summary>
    private async Task<bool> RollbackOneAsync(MaintNode n, string sha, bool auto)
    {
        var c = MaintService.Client(n.Config);
        try
        {
            JsonNode? r;
            using (_m.Hold(n.Config, "退版中"))
            {
                await Task.Delay(T.Settle);
                var p = new JsonObject();
                if (auto) { p["sha"] = sha; p["force_idle"] = true; }
                r = await c.MaintAsync("update_rollback", p, T.Rollback);
                foreach (var l in r?["log"] as JsonArray ?? new()) Log($"  {n.Label} {l}");
                if ((bool?)r?["agent_changed"] == true) await RestartAgentAsync(n, c);
            }
            if ((bool?)r?["nothing"] == true) return true;
            var back = await WaitReconnect(n.Config);
            Log(back && (bool?)r?["ok"] != false ? $"✓ {n.Label} 已換回舊版並連上" : $"⚠ {n.Label} 換回舊版後沒有正常連回，請看系統狀態 / 到現場");
            return back;
        }
        catch (Exception ex)
        {
            Log($"✗ {n.Label} 換回舊版失敗：{ex.Message} —— 請到現場確認（舊版在部署目錄的 *.prev）");
            return false;
        }
    }

    [RelayCommand] private void RollbackUpdate()
    {
        var sel = Nodes.Where(n => n.Selected).ToList();
        if (sel.Count == 0) { Status = "沒有勾選機台"; return; }
        Ask($"把 {string.Join("、", sel.Select(n => n.Label))} 換回上一版（.prev）並重啟？",
            () => RunAsync("換回上一版", async () =>
            {
                int bad = 0;
                foreach (var n in sel)                                     // 以前第一台失敗就停，後面的不換
                    if (!await RollbackOneAsync(n, "", auto: false)) bad++;
                if (bad > 0) throw new InvalidOperationException($"{bad} 台沒有換回成功（見上方紀錄）");
            }));
    }

    // ── 4. 映像檔 ──────────────────────────────────────────────────────
    [RelayCommand] private void RefreshImages()
    {
        Images.Clear();
        foreach (var i in MaintService.ListImages(ImageFolder)) Images.Add(i);
        Status = ImageFolder == "" ? "先選映像檔存放位置" : $"找到 {Images.Count} 份映像";
    }

    [RelayCommand] private void TagImage()
    {
        if (SelectedImage is not { } i || ImageNode is not { } n) { Status = "先選映像和機台"; return; }
        MaintService.TagImage(ImageFolder, i.Name, n.Label);
        RefreshImages();
    }

    [RelayCommand] private void ShutdownForImage()
    {
        if (ImageNode is not { } n) return;
        Ask($"關閉 {n.Label} 做映像（整條線會停）？",
            () => RunAsync($"關閉 {n.Label}", async () =>
            {
                using (_m.Hold(n.Config, "關機做映像")) { await Task.Delay(3000); await MaintService.Client(n.Config).PowerAsync("poweroff"); }
                Log($"{n.Label} 關機中。做完映像、開機後按「讀取狀態」確認。");
            }));
    }

    [RelayCommand] private async Task CopyShareCommand()
    {
        if (Avalonia.Application.Current?.ApplicationLifetime is Avalonia.Controls.ApplicationLifetimes.IClassicDesktopStyleApplicationLifetime { MainWindow.Clipboard: { } cb })
            await cb.SetTextAsync(ShareCommand);
        Status = "已複製：請用「以系統管理員身分執行」的 PowerShell 貼上執行";
    }

    // ── 5. 換新機台 ────────────────────────────────────────────────────
    [RelayCommand] private Task ReplaceCheck() => RunAsync("檢查新機台", async () =>
    {
        if (ReplaceNode is not { } n) throw new InvalidOperationException("先選機台");
        var last = MaintService.ListBackups(BackupFolder).FirstOrDefault(b => b.Node == n.Label);
        var img = MaintService.ListImages(ImageFolder).FirstOrDefault(i => i.Node == n.Label);
        string agent;
        try
        {
            var d = await MaintService.Client(n.Config).MaintAsync("info", null, TimeSpan.FromSeconds(15)) as JsonObject;
            Ui(() => n.Apply(d));
            agent = $"✓ 代理在線（{d?["host"]}，{d?["release"]}；cfaoi-apply {((bool?)d?["apply_installed"] == true ? "已裝" : "還沒裝")}）";
        }
        catch (Exception ex) { agent = $"✗ 代理連不上（{n.Config.Host}:{n.Config.Port}）：{ex.Message}"; }
        Ui(() => ReplaceState =
            $"{n.Label}（{n.Config.Host}）\n"
            + $"最近一份設定備份：{(last is null ? "沒有（換新機只能從頭設定）" : $"{last.Time:MM/dd HH:mm}  {last.Versions}")}\n"
            + $"最近一份映像檔：{(img is null ? "沒有" : $"{img.Name}（{img.Time:MM/dd}，{img.Size / 1e9:0.0} GB）")}\n"
            + agent);
    });

    [RelayCommand] private void ReplaceUseLatestBackup()
    {
        if (ReplaceNode is not { } n) return;
        var last = MaintService.ListBackups(BackupFolder).FirstOrDefault(b => b.Node == n.Label);
        if (last is null) { Status = $"{BackupFolder} 裡沒有 {n.Label} 的備份"; return; }
        SelectedBackup = Backups.FirstOrDefault(b => b.Path == last.Path) ?? last;
        RestoreTarget = n;
        SubTab = 1;                        // 跳到「還原」：比對差異 → 全選 → 還原
        Status = $"已選 {n.Label} 最近的備份 → 按「比對差異」，確認後「還原」";
    }

    [RelayCommand] private void ReplaceGoUpdate()
    {
        foreach (var x in Nodes) x.Selected = x == ReplaceNode;
        SubTab = 2;
        Status = "只勾了這台 → 選更新包、上傳並編譯、換版";
    }

    // ── 6. Control 本身 ────────────────────────────────────────────────
    [RelayCommand] private Task BackupControl() => RunAsync("備份 Control", async () =>
    {
        SaveSettings();
        var p = _m.BackupControl(ControlFolder, Log);
        Log("✓ " + p);
        await Task.CompletedTask;
        Ui(RefreshBackupList);
    });

    [RelayCommand] private async Task RestoreControl()
    {
        string? zip = SelectedBackup is { IsControl: true } b ? b.Path : null;
        if (zip is null && PickFile is not null) zip = await PickFile("選 Control 備份（ControlBackup_*.zip）", new[] { "*.zip" });
        if (zip is null) return;
        Ask($"用 {Path.GetFileName(zip)} 還原 Control 的{(RestoreControlConfig ? "設定" : "")}{(RestoreControlConfig && RestoreControlRecipes ? "與" : "")}{(RestoreControlRecipes ? " Recipe" : "")}？會先備份目前的；設定要重開 Control 才生效。",
            () => RunAsync("還原 Control", async () =>
            {
                var (pre, n) = _m.RestoreControl(zip, RestoreControlConfig, RestoreControlRecipes, Log);
                Log($"✓ 寫回 {n} 個檔（還原前的備份：{pre}）。請關閉並重新開啟 Control。");
                await Task.CompletedTask;
            }));
    }
}

/// <summary>備份還原頁的一台機台（代理）。</summary>
public sealed partial class MaintNode : ObservableObject
{
    public AgentConfig Config { get; }
    public string Label => MaintService.LabelOf(Config);
    public bool IsGrab => Config.Name.Contains("Grab", StringComparison.OrdinalIgnoreCase) || Config.Label.Contains("Grab", StringComparison.OrdinalIgnoreCase);
    [ObservableProperty] private bool selected = true;
    [ObservableProperty] private string infoText = "（讀取中…）";
    [ObservableProperty] private bool busy;
    [ObservableProperty] private string updateState = "";
    [ObservableProperty] private string stagedSha = "";

    public MaintNode(AgentConfig a) { Config = a; }
    public override string ToString() => Label;

    public void Apply(JsonObject? d)
    {
        if (d is null) { SetError("沒有回應"); return; }
        var dep = d["deployed"] as JsonObject;
        var vers = dep is null ? "" : string.Join("、", dep.Select(kv => $"{kv.Key} {(string?)kv.Value?["version"]}{((bool?)kv.Value?["prev"] == true ? "（有上一版）" : "")}"));
        var busyText = (string?)d["busy"] ?? "";
        Busy = busyText != "";
        InfoText = $"{d["host"]}  {vers}\n代理 {d["release"]}  原始碼 {((string?)d["head"] ?? "")[..Math.Min(9, ((string?)d["head"] ?? "").Length)]}"
                 + $"{((bool?)d["repo_dirty"] == true ? "（有未提交修改）" : "")}  剩 {d["free_gb"]} GB"
                 + $"\n{(Busy ? "⚠ 跑貨中：" + busyText : "閒置")}  ·  /etc 設定還原：{((bool?)d["apply_installed"] == true ? "可以" : "還沒裝（sudo bash scripts/deploy/install_maint.sh）")}";
    }
    public void SetError(string msg) { InfoText = "✗ " + msg; }   // 詳細原因寫在下方紀錄（2026-12-09 精簡）
}

/// <summary>還原比對的一列。</summary>
public sealed partial class RestoreRow : ObservableObject
{
    public string Path { get; init; } = "";
    public string State { get; init; } = "";
    public string Diff { get; init; } = "";
    public bool HasDiff => Diff.Length > 0;
    public bool Selectable => State is "diff" or "new";
    public int Order => State switch { "diff" => 0, "new" => 1, "need_root" => 2, "backup_only" => 3, "same" => 4, _ => 5 };
    public string StateText => State switch
    {
        "diff" => "不同", "new" => "新增", "same" => "相同", "need_root" => "要 cfaoi-apply 才能比對",
        "backup_only" => "只備份（要在現場用 sudo 還原）",
        "not_allowed" => "不在可還原清單", _ => State,
    };
    [ObservableProperty] private bool selected;

    public static RestoreRow From(JsonObject o)
    {
        var st = (string?)o["state"] ?? "";
        return new RestoreRow { Path = (string?)o["path"] ?? "", State = st, Diff = (string?)o["diff"] ?? "", Selected = st is "diff" or "new" };
    }
}
