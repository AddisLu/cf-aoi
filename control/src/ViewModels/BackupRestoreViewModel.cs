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
    private void Log(string s) => Dispatcher.UIThread.Post(() =>
    {
        LogText = $"{DateTime.Now:HH:mm:ss}  {s}\n" + (LogText.Length > 20000 ? LogText[..20000] : LogText);
        Status = s;
    });

    private async Task RunAsync(string title, Func<Task> work)
    {
        if (IsBusy) return;
        IsBusy = true; Status = title + "…";
        try { await Task.Run(work); Log("✓ " + title + " 完成"); }
        catch (Exception ex) { Log("✗ " + title + "：" + ex.Message); }
        finally { Dispatcher.UIThread.Post(() => IsBusy = false); }
    }

    private void Ask(string text, Func<Task> action) { ConfirmText = text; _pending = action; AwaitingConfirm = true; }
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
                Dispatcher.UIThread.Post(() => n.Apply(d));
            }
            catch (Exception ex) { Log($"{n.Label}：{ex.Message}（代理是舊版沒有 MAINT 的話，要先更新代理）"); Dispatcher.UIThread.Post(() => n.SetError("連不上")); }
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
        Dispatcher.UIThread.Post(RefreshBackupList);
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
        Dispatcher.UIThread.Post(() =>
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
        Ask($"把 {files.Count} 個檔{(RestoreBinaries ? "＋執行檔" : "")}寫回 {t.Label}，並重啟它的主程式（會中斷取像幾秒）？會先自動備份目前狀態。",
            () => RunAsync($"還原 {t.Label}", async () =>
            {
                using (_m.Hold(t.Config, "還原中"))
                {
                    await Task.Delay(3000);
                    var d = await MaintService.Client(t.Config).MaintAsync("restore_apply", new JsonObject
                    {
                        ["upload_id"] = _restoreUid, ["files"] = new JsonArray(files.Select(f => (JsonNode?)f).ToArray()),
                        ["binaries"] = RestoreBinaries, ["restart"] = true,
                    }, TimeSpan.FromMinutes(6));
                    foreach (var l in d?["log"] as JsonArray ?? new()) Log("  " + l);
                    Log($"還原前的狀態已備份在 {t.Label}：{d?["pre_restore"]}");
                }
                Log(await _m.WaitReconnectAsync(t.Config, TimeSpan.FromSeconds(60)) ? $"✓ Control 已重新連上 {t.Label}" : $"⚠ {t.Label} 60 秒內沒連回來，請看系統狀態");
            }));
    }

    // ── 3. 軟體更新（換版）─────────────────────────────────────────────
    [RelayCommand] private Task PrepareUpdate() => RunAsync("上傳更新包並在各機台編譯", async () =>
    {
        if (!File.Exists(BundlePath)) throw new InvalidOperationException("先選更新包（cf-aoi.bundle）");
        var sel = Nodes.Where(n => n.Selected).ToList();
        if (sel.Count == 0) throw new InvalidOperationException("沒有勾選機台");
        SaveSettings();
        await Task.WhenAll(sel.Select(async n =>
        {
            var c = MaintService.Client(n.Config);
            try
            {
                n.UpdateState = "上傳中";
                var uid = await MaintService.UploadAsync(c, BundlePath, "bundle", s => n.UpdateState = s);
                var st = await c.MaintAsync("update_stage", new JsonObject { ["upload_id"] = uid }, TimeSpan.FromMinutes(5)) as JsonObject;
                var newSha = (string?)st?["new"] ?? "";
                if ((bool?)st?["same"] == true) { n.UpdateState = "已是這個版本"; n.StagedSha = newSha; Log($"{n.Label}：已是 {newSha[..9]}"); return; }
                if ((bool?)st?["forward"] != true) Log($"⚠ {n.Label}：更新包不是目前版本的後續版本（仍可編譯，但原始碼不會快轉）");
                if ((bool?)st?["units_changed"] == true) Log($"⚠ {n.Label}：這版改了服務設定，換版後要在那台跑一次 sudo 安裝腳本");
                Log($"{n.Label}：新版本 {newSha[..9]}\n{st?["log"]}");
                await c.MaintAsync("update_build", new JsonObject { ["sha"] = newSha }, TimeSpan.FromSeconds(30));
                while (true)
                {
                    await Task.Delay(3000);
                    var j = await c.MaintAsync("update_status", null, TimeSpan.FromSeconds(15));
                    var state = (string?)j?["state"] ?? "";
                    var last = ((string?)j?["log"] ?? "").Split('\n').LastOrDefault() ?? "";
                    n.UpdateState = state == "building" ? "編譯中：" + last : state;
                    if (state == "built") { n.StagedSha = newSha; Log($"✓ {n.Label} 編譯完成，可以換版"); break; }
                    if (state == "failed") { Log($"✗ {n.Label} 編譯失敗：{j?["error"]}"); break; }
                }
            }
            catch (Exception ex) { n.UpdateState = "失敗"; Log($"✗ {n.Label}：{ex.Message}"); }
        }));
    });

    [RelayCommand] private void SwitchUpdate()
    {
        var sel = Nodes.Where(n => n.Selected && n.StagedSha != "").ToList();
        if (sel.Count == 0) { Status = "勾選的機台沒有編譯好的新版（先按「上傳並編譯」）"; return; }
        // 順序：先 ip 再 Grab（Grab 換完重連時 ip 已是新版）
        var order = sel.OrderBy(n => n.IsGrab ? 1 : 0).ToList();
        Ask($"依序換版：{string.Join(" → ", order.Select(n => n.Label))}。每台先備份再換新版（中斷幾秒），失敗自動換回。機台要閒置。",
            () => RunAsync("換版", async () =>
            {
                // 先確認全部閒置
                foreach (var n in order)
                {
                    var info = await MaintService.Client(n.Config).MaintAsync("info", null, TimeSpan.FromSeconds(20));
                    if (((string?)info?["busy"] ?? "") != "") throw new InvalidOperationException($"{n.Label} 跑貨中：{info?["busy"]}，等做完再換");
                }
                foreach (var n in order)
                {
                    var c = MaintService.Client(n.Config);
                    Log($"── {n.Label}：換版前備份");
                    try { await _m.BackupNodeAsync(n.Config, BackupFolder, $"換版前（→ {n.StagedSha[..9]}）", Log); }
                    catch (Exception ex) { throw new InvalidOperationException($"{n.Label} 換版前備份失敗，停止換版：{ex.Message}"); }
                    bool ok;
                    using (_m.Hold(n.Config, "換版中"))
                    {
                        await Task.Delay(3000);                               // 讓 Control 先斷開（舊版有連線時 stop 卡 90 秒）
                        var r = await c.MaintAsync("update_switch", null, TimeSpan.FromMinutes(4));
                        foreach (var l in r?["log"] as JsonArray ?? new()) Log("  " + l);
                        ok = (bool?)r?["ok"] == true;
                        if ((bool?)r?["agent_changed"] == true)
                        {
                            Log($"  {n.Label}：代理也有新版 → 重啟代理");
                            await c.MaintAsync("self_restart", null, TimeSpan.FromSeconds(10));
                            await Task.Delay(4000);
                            if (!await MaintService.WaitAgentAsync(n.Config, TimeSpan.FromSeconds(60))) Log($"⚠ {n.Label} 代理 60 秒內沒回來");
                        }
                    }
                    ok = ok && await _m.WaitReconnectAsync(n.Config, TimeSpan.FromSeconds(60));
                    if (!ok)
                    {
                        Log($"✗ {n.Label} 換版後沒有正常連回 → 自動換回舊版");
                        using (_m.Hold(n.Config, "退版中")) { await Task.Delay(2000); await c.MaintAsync("update_rollback", null, TimeSpan.FromMinutes(3)); }
                        Log(await _m.WaitReconnectAsync(n.Config, TimeSpan.FromSeconds(60)) ? $"已換回舊版，{n.Label} 連回來了" : $"⚠ {n.Label} 換回舊版後也沒連回來，請看系統狀態");
                        throw new InvalidOperationException($"{n.Label} 換版失敗，其餘機台沒換");
                    }
                    n.UpdateState = "✓ 已換新版";
                    Log($"✓ {n.Label} 換版完成");
                }
            }));
    }

    [RelayCommand] private void RollbackUpdate()
    {
        var sel = Nodes.Where(n => n.Selected).ToList();
        if (sel.Count == 0) { Status = "沒有勾選機台"; return; }
        Ask($"把 {string.Join("、", sel.Select(n => n.Label))} 換回上一版（.prev）並重啟？",
            () => RunAsync("換回上一版", async () =>
            {
                foreach (var n in sel)
                {
                    using (_m.Hold(n.Config, "退版中"))
                    {
                        await Task.Delay(3000);
                        var r = await MaintService.Client(n.Config).MaintAsync("update_rollback", null, TimeSpan.FromMinutes(3));
                        foreach (var l in r?["log"] as JsonArray ?? new()) Log($"  {n.Label} {l}");
                    }
                    Log(await _m.WaitReconnectAsync(n.Config, TimeSpan.FromSeconds(60)) ? $"✓ {n.Label} 已換回並連上" : $"⚠ {n.Label} 沒連回來");
                }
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
            Dispatcher.UIThread.Post(() => n.Apply(d));
            agent = $"✓ 代理在線（{d?["host"]}，{d?["release"]}；cfaoi-apply {((bool?)d?["apply_installed"] == true ? "已裝" : "還沒裝")}）";
        }
        catch (Exception ex) { agent = $"✗ 代理連不上（{n.Config.Host}:{n.Config.Port}）：{ex.Message}"; }
        Dispatcher.UIThread.Post(() => ReplaceState =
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
        Dispatcher.UIThread.Post(RefreshBackupList);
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
    public int Order => State switch { "diff" => 0, "new" => 1, "need_root" => 2, "same" => 3, _ => 4 };
    public string StateText => State switch
    {
        "diff" => "不同", "new" => "新增", "same" => "相同", "need_root" => "要 cfaoi-apply 才能比對",
        "not_allowed" => "不在可還原清單", _ => State,
    };
    [ObservableProperty] private bool selected;

    public static RestoreRow From(JsonObject o)
    {
        var st = (string?)o["state"] ?? "";
        return new RestoreRow { Path = (string?)o["path"] ?? "", State = st, Diff = (string?)o["diff"] ?? "", Selected = st is "diff" or "new" };
    }
}
