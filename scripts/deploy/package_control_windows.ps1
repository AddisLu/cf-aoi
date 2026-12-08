# 產出 FAB 用的 Control 安裝包（在 Windows 開發機上跑；與 package_control_windows.sh 內容相同）：
#   control/publish/cfaoi-control-win-x64-<版號>-<git短碼>.zip
#     cf-aoi/Install.cmd + Install.ps1   ← 現場雙擊 Install.cmd（不需系統管理員）
#     cf-aoi/control/  CfAoiControl.exe（自含 .NET 單檔）+ WebView2Loader.dll + appsettings.json + config/ + docs/
#     cf-aoi/recipes/DEFAULT、cf-aoi/output/、安裝說明.txt、Create-Desktop-Shortcut.cmd、Enable-Autostart.cmd
#     cf-aoi/extras/   （選配）WebView2 離線安裝檔：-WebView2Installer <路徑> 帶入（約 170 MB；Windows 11 內建，通常不用）
# 用法：powershell -File scripts\deploy\package_control_windows.ps1 [-WebView2Installer D:\x\MicrosoftEdgeWebView2RuntimeInstallerX64.exe]
param([string]$WebView2Installer = "")
$ErrorActionPreference = "Stop"
$root = (Resolve-Path (Join-Path $PSScriptRoot "..\..")).Path
$git = "C:\Program Files\Git\cmd\git.exe"
$py = "C:\Users\User\AppData\Local\Programs\Python\Python312\python.exe"
if (-not (Test-Path $py)) { $py = "python" }

$short = (& $git -C $root rev-parse --short HEAD).Trim()
& $git -C $root diff --quiet HEAD -- control recipes/DEFAULT docs/manual tools/plant/plant.json shared
if ($LASTEXITCODE -ne 0) { $short += "-dirty" }
$appVer = (Select-String -Path (Join-Path $root "control\src\AppVersion.cs") -Pattern '"(V\.Control\.[0-9.]+)"').Matches[0].Groups[1].Value

# 手冊與 3D 圖先重建（csproj 會把 docs\*.html 帶進程式目錄）
& $py (Join-Path $root "docs\manual\build_setup3d.py")
if ($LASTEXITCODE -ne 0) { throw "build_setup3d.py 失敗" }

$pub = Join-Path $root "control\publish\win-x64"
if (Test-Path $pub) { Remove-Item -Recurse -Force $pub }
Push-Location (Join-Path $root "control\src")
dotnet publish -c Release -r win-x64 --self-contained true -p:PublishSingleFile=true -p:IncludeNativeLibrariesForSelfExtract=true -o $pub
$rc = $LASTEXITCODE
Pop-Location
if ($rc -ne 0) { throw "dotnet publish 失敗" }
if (-not (Test-Path (Join-Path $pub "WebView2Loader.dll"))) { throw "發佈結果沒有 WebView2Loader.dll（csproj CfAoiWebView2LoaderBesideExe）" }

$pkg = Join-Path $root "control\publish\pkg"
if (Test-Path $pkg) { Remove-Item -Recurse -Force $pkg }
$cf = Join-Path $pkg "cf-aoi"
New-Item -ItemType Directory -Force (Join-Path $cf "control"), (Join-Path $cf "recipes"), (Join-Path $cf "output") | Out-Null
Copy-Item (Join-Path $pub "CfAoiControl.exe"), (Join-Path $pub "WebView2Loader.dll"), (Join-Path $pub "appsettings.json") (Join-Path $cf "control")
Copy-Item (Join-Path $pub "config") (Join-Path $cf "control") -Recurse
if (Test-Path (Join-Path $pub "docs")) { Copy-Item (Join-Path $pub "docs") (Join-Path $cf "control") -Recurse }
Copy-Item (Join-Path $root "recipes\DEFAULT") (Join-Path $cf "recipes") -Recurse
New-Item -ItemType File (Join-Path $cf "output\.keep") | Out-Null
Copy-Item (Join-Path $root "scripts\deploy\windows\*.cmd"), (Join-Path $root "scripts\deploy\windows\Install.ps1") $cf
$txt = Get-Content (Join-Path $root "scripts\deploy\windows\安裝說明.txt") -Raw -Encoding UTF8
$txt = $txt.Replace("@VERSION@", "$appVer（git $short，$(Get-Date -Format yyyy-MM-dd)）")
[IO.File]::WriteAllText((Join-Path $cf "安裝說明.txt"), ($txt -replace "`r?`n", "`r`n"), (New-Object Text.UTF8Encoding($true)))
if ($WebView2Installer) {
  New-Item -ItemType Directory -Force (Join-Path $cf "extras") | Out-Null
  Copy-Item $WebView2Installer (Join-Path $cf "extras")
}

$zip = Join-Path $root "control\publish\cfaoi-control-win-x64-$appVer-$short.zip"
if (Test-Path $zip) { Remove-Item $zip }
Compress-Archive -Path $cf -DestinationPath $zip
"完成 → $zip（$([math]::Round((Get-Item $zip).Length / 1MB, 1)) MB）"
