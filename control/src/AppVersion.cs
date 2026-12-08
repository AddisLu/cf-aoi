namespace CfAoiControl;

/// <summary>
/// Control 發行版號（2026-12-08 起，規則見 docs/VERSIONS.md）。
/// 格式 V.&lt;元件&gt;.&lt;年&gt;.&lt;月&gt;.&lt;當月第幾版&gt;：V.Control.2026.12.01 = Control 2026 年 12 月第一版。
/// 改到 Control 並要交付現場時跳號（同月第二版 → .02；跨月 → 新月份 .01），同步改 docs/VERSIONS.md。
/// git 短碼（InformationalVersion）照舊保留，用來對到確切 commit。
/// </summary>
public static class AppVersion
{
    public const string Release = "V.Control.2026.12.04";
}
