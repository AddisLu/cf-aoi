using System.Collections.Generic;
using System.Linq;
using Avalonia.Media;
using CfAoiControl.Services;

namespace CfAoiControl.ViewModels;

/// <summary>主控台異常卡的一筆（Issue 的顯示版）。</summary>
public sealed class IssueItem
{
    public IssueItem(Issue i)
    {
        Key = i.Key; Code = i.Code; Title = i.Title; What = i.What; Impact = i.Impact;
        Steps = i.Steps.Select((s, n) => new IssueStepItem(n + 1, s.Text, s.Action, s.ActionLabel)).ToList();
        Sub = $"{i.LastAt:HH:mm:ss}" + (i.Count > 1 ? $" ・ 發生 {i.Count} 次" : "") + i.Owner switch
        {
            IssueOwner.Auto => " ・ 系統已自動處理",
            IssueOwner.Engineer => " ・ 需要工程師",
            _ => "",
        };
        CodeBrush = i.Owner == IssueOwner.Auto ? AtCcdItem.Res("OvDark", "#4FA8E8") : AtCcdItem.Res("Warn", "#E5B045");
        Timeline = i.Timeline.ToList();
        RingBrush = i.Owner == IssueOwner.Engineer ? AtCcdItem.Res("Bad", "#E85F4D") : AtCcdItem.Res("Line", "#353A41");
    }
    public string Key { get; }
    public string Code { get; }
    public string Title { get; }
    public string What { get; }
    public string Impact { get; }
    public string Sub { get; }
    public List<IssueStepItem> Steps { get; }
    public List<string> Timeline { get; }
    public bool HasTimeline => Timeline.Count > 0;
    /// <summary>每張卡固定的「還是不行 → 收診斷包」（2026-12-09：不再佔「你要做的」步驟）。</summary>
    public IssueStepItem DiagStep { get; } = new(0, "", "diag", "收診斷包");
    public IBrush CodeBrush { get; }
    public IBrush RingBrush { get; }
}

public sealed record IssueStepItem(int No, string Text, string Action, string ActionLabel)
{
    public bool HasAction => !string.IsNullOrEmpty(Action);
}
