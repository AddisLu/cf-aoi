using System;
using System.Collections;
using System.Collections.ObjectModel;
using System.ComponentModel;
using System.Linq;
using System.Reflection;
using System.Threading.Tasks;
using CfAoiControl.Models;
using CfAoiControl.Services;
using CommunityToolkit.Mvvm.ComponentModel;
using CommunityToolkit.Mvvm.Input;

namespace CfAoiControl.ViewModels;

/// <summary>右側 ROI 勾選項（Roi_0/1/2…）。Zone 為共用配方裡的實際 DetectRoi。</summary>
public sealed partial class RoiCheckItem : ObservableObject
{
    public int Index { get; init; }
    public ZoneSettingModel Zone { get; init; } = new();
    public string Label => $"Roi_{Index}";
    [ObservableProperty] private bool isChecked = true;
}

/// <summary>目標 ROI 參照（可切換），ParamRow 透過它讀寫「當前選取 ROI」。
/// 刻意用一個**可變欄位的容器**而非直接持有 ZoneSettingModel：34 個 ParamRow 共用這一個 ZoneRef 實例，
/// 切換選取 ROI 時只要改 `_target.Zone` 一處，全部列自動指向新 zone（不必逐列重建/重綁）。</summary>
public sealed class ZoneRef { public ZoneSettingModel? Zone; }

/// <summary>
/// 中間參數列：CheckBox(批次勾選) + Label + 輸入(text/bool/combo) + Update。
/// 值直接讀寫「當前選取 ROI」(ZoneRef.Zone)，編輯即時生效（單一資料來源）。
///
/// **為何用反射**：34 個欄位型別各異（int/double/float/bool/enum/string），若逐欄手寫綁定就是 34 段
/// 幾乎相同的樣板碼，且每次配方新增欄位都要改 UI。改為「一列 = 一個 PropertyInfo 代理」後，
/// 新增參數只需在 BuildParamRows 加一行 Add(...)，View 完全不用動（資料驅動表單）。
/// **為何能即時同步**：讀寫的是 RecipeStore 裡那個**唯一**的 ZoneSettingModel 實例（不是副本），
/// 所以這裡一改，快速調參欄／主視窗預覽／影像上的 ROI 框全部同步（不變式 8 單一資料來源）；
/// 反向由外部改值時，VM 訂閱 zone 的 PropertyChanged → RaiseChanged() 讓本列輸入框刷新。
/// </summary>
public sealed partial class ParamRow : ObservableObject
{
    private readonly ZoneRef _ref;    // 共用的「目前選取 ROI」參照（見上）
    private readonly PropertyInfo _pi; // 本列代理的 ZoneSettingModel 屬性（建構時以名稱反射取得，之後重複使用不再查表）

    public string Display { get; }
    public bool IpConsumed { get; }
    public string Kind { get; }
    public IEnumerable? Options { get; }
    public string PropName => _pi.Name;
    public string IpTag => IpConsumed ? "" : "IP待接";

    [ObservableProperty] private bool isChecked;

    public ParamRow(ZoneRef target, string prop, string display, bool ip, string kind, IEnumerable? options = null)
    {
        _ref = target; _pi = typeof(ZoneSettingModel).GetProperty(prop)!;
        Display = display; IpConsumed = ip; Kind = kind; Options = options;
    }

    public bool IsText => Kind == "text";
    public bool IsBool => Kind == "bool";
    public bool IsCombo => Kind is "enumPre" or "enumWay" or "compare";

    // 三個 XxxValue 屬性對應三種輸入控制項（IsText/IsBool/IsCombo 決定顯示哪一個），
    // 但底層都是同一支 PropertyInfo：getter 從當前 zone 讀、setter 寫回當前 zone（即時生效，不需按 Update；
    // Update 鈕是另一件事＝把本列的值「批次套用到其他勾選的 ROI」）。
    // 未選 ROI（_ref.Zone == null）時一律讀空/不寫入，避免 NullReference。
    public string TextValue
    {
        get => _ref.Zone is null ? "" : _pi.GetValue(_ref.Zone)?.ToString() ?? "";
        // 吞例外：型別轉換或唯讀屬性導致的 SetValue 失敗不該讓整個輸入框崩潰（末尾仍 OnPropertyChanged 讓 UI 回填實際值）。
        set { if (_ref.Zone != null) { try { _pi.SetValue(_ref.Zone, Convert(value)); } catch { } } OnPropertyChanged(); }
    }
    public bool BoolValue
    {
        get => _ref.Zone != null && _pi.GetValue(_ref.Zone) is true;
        set { if (_ref.Zone != null) _pi.SetValue(_ref.Zone, value); OnPropertyChanged(); }
    }
    public object? EnumValue
    {
        get => _ref.Zone is null ? null : _pi.GetValue(_ref.Zone);
        set
        {
            if (_ref.Zone is null || value is null) return;
            try
            {
                _pi.SetValue(_ref.Zone, value is string s && _pi.PropertyType != typeof(string)
                    ? Enum.Parse(_pi.PropertyType, s) : value);
            }
            catch { }
            OnPropertyChanged();
        }
    }

    /// <summary>把輸入框字串轉成該屬性的實際型別（反射 SetValue 要求型別完全相符，不能塞 string）。
    /// ⚠️ 已知限制（docs/code_review_20260802.md K11）：TryParse 失敗時**默默回退 0**（無提示、不保留原值），
    /// 且未指定 InvariantCulture——輸入「1,4」或誤貼字元會讓閾值/Pitch 變 0 而使用者無感。</summary>
    private object Convert(string v)
    {
        var t = _pi.PropertyType;
        if (t == typeof(int)) return int.TryParse(v, out var i) ? i : 0;
        if (t == typeof(double)) return double.TryParse(v, out var d) ? d : 0.0;
        if (t == typeof(float)) return float.TryParse(v, out var f) ? f : 0f;
        if (t == typeof(bool)) return bool.TryParse(v, out var b) && b;
        return v;   // string 型別（AlgorithmWay/Adjustment…）原樣寫入
    }

    /// <summary>把「本列在當前 ROI 的值」複製到另一個 ROI——批次 Update 的最小單位
    /// （同一支 PropertyInfo 讀來源、寫目標 → 型別天然一致，不經字串轉換）。</summary>
    public void ApplyTo(ZoneSettingModel target)
    { if (_ref.Zone != null) _pi.SetValue(target, _pi.GetValue(_ref.Zone)); }
    public string ValueString => _ref.Zone is null ? "" : _pi.GetValue(_ref.Zone)?.ToString() ?? "";
    /// <summary>強制三個 XxxValue 重新求值——用於「值從外部被改了」的場合（切換選取 ROI、
    /// zone 的 PropertyChanged、批次套用後）。因為值不存在本物件裡（都是即時反射讀 zone），
    /// 沒有 setter 被呼叫，UI 不會自己知道要刷新。</summary>
    public void RaiseChanged()
    {
        OnPropertyChanged(nameof(TextValue));
        OnPropertyChanged(nameof(BoolValue));
        OnPropertyChanged(nameof(EnumValue));
    }
}

/// <summary>
/// 1:1 對應 legacy frmIpParamEditor。配方資料來自共用 RecipeStore（single source of truth）：
/// 切換配方/載入時重建 ROI 清單；編輯選取 ROI 即時改到共用配方，Step1/主視窗同步。
/// </summary>
public partial class ZoneParamEditorViewModel : ViewModelBase
{
    private readonly AppServices _svc;
    private readonly ZoneRef _target = new();
    private ZoneSettingModel? _subscribed;
    private Action? _pendingApply;

    public RecipeStore Store => _svc.RecipeStore;
    public ObservableCollection<RoiCheckItem> Rois { get; } = new();
    public ObservableCollection<ParamRow> ParamRows { get; } = new();

    [ObservableProperty] private RoiCheckItem? selectedRoi;
    [ObservableProperty] private bool updateWithAsk = true;
    [ObservableProperty] private int shiftStep = 10;
    [ObservableProperty] private string statusMessage = "";
    [ObservableProperty] private bool awaitingConfirm;
    [ObservableProperty] private string confirmText = "";

    public ZoneSettingModel? EditZone => SelectedRoi?.Zone;   // Region 綁此（選取 ROI 的實際 Zone）

    // per-IP 對位 Mark（M_AlignRoi）：每台 CCD 自己的對位樣板/參考點，吸收各相機起始點差異。
    // 切 IP 重載 → OnRecipeReloaded 重發此屬性，UI 綁到該 CCD 的 AlignRoi。存配方時一併寫回該 IP 的 RecipeInfo.xml。
    public AlignRoiModel AlignRoi => Store.Recipe.AlignRoi;

    // PatternPath 檔案選擇（由 View 注入 StorageProvider，保持 VM 平台無關）。
    public Func<Task<string?>>? PatternPicker;

    public static ImagePreproc[] ImagePreprocValues => Enum.GetValues<ImagePreproc>();
    public static AlgorithmWayCompare[] AlgorithmWayCompareValues => Enum.GetValues<AlgorithmWayCompare>();
    public static string[] AlgorithmCompareOptions { get; } = { "DIV" };

    public ZoneParamEditorViewModel(AppServices svc)
    {
        _svc = svc;
        BuildParamRows();
        Store.RecipeReloaded += OnRecipeReloaded;
        OnRecipeReloaded();   // 以目前共用配方初始化
    }

    private void BuildParamRows()
    {
        void Add(string prop, string disp, bool ip, string kind, IEnumerable? opt = null)
            => ParamRows.Add(new ParamRow(_target, prop, disp, ip, kind, opt));

        // ip=true 表 IP 偵測實際吃此參數（mode1 SUB / mode2 DIV-voting / Step E Blob 已接）。
        Add("AlgorithmWayCompare", "演算法模式(Way×Compare)", true, "enumWay", AlgorithmWayCompareValues); // ★ mode 選擇器(SUB/DIV/DIV-voting)
        Add("AlgorithmCompare", "AlgorithmCompare", true, "compare", AlgorithmCompareOptions);
        Add("AlgorithmWay", "AlgorithmWay", false, "text");
        Add("ImagePreproc", "ImagePreProc(Remap)", true, "enumPre", ImagePreprocValues);
        Add("SmoothTimes", "SmoothTimes(5×5未實作)", false, "text");
        Add("SmoothTimes2", "SmoothTimes2(3×3)", true, "text");
        Add("DarkThreshold", "DarkThreshold(SUB灰階差/DIV比值)", true, "text");
        Add("BrightThreshold", "BrightThreshold(SUB灰階差/DIV比值)", true, "text");
        Add("PitchTime", "PitchTime(投票pitch倍數)", true, "text");
        Add("ChooseAmount", "ChooseAmount(投票門檻，-1=全部路)", true, "text");
        Add("PitchX", "PitchX", true, "text");
        Add("PitchY", "PitchY", true, "text");
        Add("SearchX", "SearchX", true, "text");
        Add("SearchY", "SearchY", true, "text");
        // ── 融合 DIV-voting(mode2)新參數 ──
        Add("MeanLowThreshold", "MeanLowThreshold(暗區棄權dark_eps)", true, "text");
        Add("EnableMultiscale", "EnableMultiscale(0關/1+2×/2+2×4×大顆補強)", true, "text");
        // ── LSC 鏡頭暗角校正(預設關,現場校正係數後開)──
        Add("LscEnable", "LSC 啟用", true, "bool");
        Add("LscK1", "LSC k1(二次/主暗角)", true, "text");
        Add("LscK2", "LSC k2(四次)", true, "text");
        Add("LscK3", "LSC k3(六次)", true, "text");
        Add("LscMaxGain", "LSC 增益上限", true, "text");
        // ── Blob（Step E，2026-12-06 起 7 欄全進 IP，順序同舊版：形狀排除 → 亮 / 暗合併 → 全部合併 → 大小過濾）──
        Add("BlobMinSize", "BlobMinSize(DIV-voting建議1)", true, "text");
        Add("BlobMaxSize", "BlobMaxSize(0=不限)", true, "text");
        Add("BlobAllMergeDistance", "BlobAllMergeDistance(亮暗一起)", true, "text");
        Add("BlobElongation", "BlobElongation(0=不算)", true, "text");
        Add("BlobFeretElong", "BlobFeretElong(0=不算)", true, "text");
        Add("BlobDarkMergeDistance", "BlobDarkMergeDistance", true, "text");
        Add("BlobBrightMergeDistance", "BlobBrightMergeDistance", true, "text");
        // 其他 legacy 相容欄(IP 未接)
        Add("SobelDetectEnable", "SobelEnable", false, "bool");
        Add("SobelDarkThreshold", "SobelDark", false, "text");
        Add("SobelBrightThreshold", "SobelBright", false, "text");
        Add("Adjustment", "Adjustment", false, "text");
        Add("EdgePassRatio", "EdgePassRatio", false, "text");
        Add("EdgePassThreshold", "EdgePassThreshold", false, "text");
    }

    // 共用配方切換/重載 → 重建 ROI 清單、選第一個
    private void OnRecipeReloaded()
    {
        Rois.Clear();
        int i = 0;
        foreach (var z in Store.Recipe.DetectRoiList) Rois.Add(new RoiCheckItem { Index = i++, Zone = z });
        SelectedRoi = Rois.FirstOrDefault();
        OnPropertyChanged(nameof(AlignRoi));   // 切 IP/配方 → 對位 Mark 綁定刷新到該 CCD
        StatusMessage = $"載入 {Store.SelectedRecipe}：{Rois.Count} 個 ROI";
    }

    /// <summary>切換選取 ROI：改共用 ZoneRef 一處 → 34 列同時指向新 zone（見 ZoneRef 註解），
    /// 再 RaiseChanged 讓輸入框顯示新值；EditZone 同步通知影像控制項換框。</summary>
    partial void OnSelectedRoiChanged(RoiCheckItem? value)
    {
        // 退訂舊 zone、訂新 zone（外部如 Step1 改值時，中間欄位即時刷新）
        if (_subscribed != null) _subscribed.PropertyChanged -= OnZoneChanged;
        _target.Zone = value?.Zone;
        _subscribed = value?.Zone;
        if (_subscribed != null) _subscribed.PropertyChanged += OnZoneChanged;
        foreach (var r in ParamRows) r.RaiseChanged();
        OnPropertyChanged(nameof(EditZone));
    }

    private void OnZoneChanged(object? s, PropertyChangedEventArgs e)
    { foreach (var r in ParamRows) r.RaiseChanged(); }

    [RelayCommand] private void SelectRoi(RoiCheckItem? roi) { if (roi != null) SelectedRoi = roi; }

    private RoiCheckItem[] Checked() => Rois.Where(r => r.IsChecked).ToArray();

    // ===== Region 位移（套用到勾選 ROI；X 夾 [0,8160]）=====
    [RelayCommand]
    private void ShiftRoi(string dir)
    {
        var rois = Checked();
        if (rois.Length == 0) { StatusMessage = "未勾選任何 ROI"; return; }
        int s = ShiftStep;
        foreach (var r in rois)
        {
            var z = r.Zone;
            switch (dir)
            {
                case "x-": z.StartX -= s; z.EndX -= s; break;
                case "x+": z.StartX += s; z.EndX += s; break;
                case "y-": z.StartY -= s; z.EndY -= s; break;
                case "y+": z.StartY += s; z.EndY += s; break;
            }
            z.StartX = Math.Clamp(z.StartX, 0, 8160); z.EndX = Math.Clamp(z.EndX, 0, 8160);
            z.StartY = Math.Max(0, z.StartY); z.EndY = Math.Max(0, z.EndY);
        }
        StatusMessage = $"ROI 位移 {dir} {s}px（{rois.Length} 個）";
    }

    [RelayCommand]
    private void ApplyRoiRange()
    {
        if (EditZone is not { } src) return;
        var rois = Checked();
        if (rois.Length == 0) { StatusMessage = "未勾選任何 ROI"; return; }
        RequestApply($"套用 ROI 範圍 ({src.StartX},{src.StartY})-({src.EndX},{src.EndY}) 到 {rois.Length} 個 ROI", () =>
        {
            foreach (var r in rois)
            { r.Zone.StartX = src.StartX; r.Zone.StartY = src.StartY; r.Zone.EndX = src.EndX; r.Zone.EndY = src.EndY; }
            StatusMessage = "已套用 ROI 範圍";
        });
    }

    [RelayCommand]
    private void UpdateParam(ParamRow? row)
    {
        if (row is null) return;
        var rois = Checked();
        if (rois.Length == 0) { StatusMessage = "未勾選任何 ROI"; return; }
        RequestApply($"套用 {row.PropName} = {row.ValueString} 到 {rois.Length} 個 ROI", () =>
        {
            foreach (var r in rois) row.ApplyTo(r.Zone);
            StatusMessage = $"已套用 {row.PropName}";
        });
    }

    [RelayCommand]
    private void UpdateCheckedParams()
    {
        var rows = ParamRows.Where(r => r.IsChecked).ToArray();
        var rois = Checked();
        if (rows.Length == 0) { StatusMessage = "未勾選任何參數"; return; }
        if (rois.Length == 0) { StatusMessage = "未勾選任何 ROI"; return; }
        RequestApply($"套用 {rows.Length} 個參數到 {rois.Length} 個 ROI：{string.Join(", ", rows.Select(r => r.PropName))}", () =>
        {
            foreach (var row in rows)
                foreach (var r in rois) row.ApplyTo(r.Zone);
            StatusMessage = $"已批次套用 {rows.Length} 參數 × {rois.Length} ROI";
        });
    }

    [RelayCommand] private void ClearAllChk() { foreach (var r in ParamRows) r.IsChecked = false; }
    [RelayCommand] private void SelectAllChk() { foreach (var r in ParamRows) r.IsChecked = true; }

    [RelayCommand] private async Task Save() => await Store.SaveAsync();

    // 選對位 Mark 樣板檔 → 寫回該 IP 的 AlignRoi.PatternPath（存配方時一併存回 RecipeInfo.xml）
    [RelayCommand]
    private async Task BrowsePattern()
    {
        if (PatternPicker is null) return;
        var path = await PatternPicker();
        if (string.IsNullOrEmpty(path)) return;
        AlignRoi.PatternPath = path;
        OnPropertyChanged(nameof(AlignRoi));   // 通知 PatternPath TextBox 刷新
    }

    private void RequestApply(string summary, Action apply)
    {
        if (UpdateWithAsk) { ConfirmText = summary; _pendingApply = apply; AwaitingConfirm = true; }
        else apply();
    }
    [RelayCommand] private void ConfirmApply() { _pendingApply?.Invoke(); _pendingApply = null; AwaitingConfirm = false; }
    [RelayCommand] private void CancelApply() { _pendingApply = null; AwaitingConfirm = false; StatusMessage = "已取消"; }
}
