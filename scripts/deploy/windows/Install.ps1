# CF-AOI Control 安裝 / 更新（雙擊 Install.cmd；不需要系統管理員）
#   1. 複製到 %USERPROFILE%\cf-aoi（可用 -Target 改）。已經有 → 先備份到 cf-aoi\backup\，
#      保留現場設定：appsettings.json、config\（只補新檔，不蓋舊檔）、logs\、recipes\、output\
#   2. 檢查 WebView2（裝機設定的 3D 圖要用；Windows 11 內建）。沒有 → 用 extras\ 的離線安裝檔裝；
#      也沒有安裝檔 → 提示（3D 圖改顯示平面圖，其他功能正常）
#   3. 桌面圖示；問要不要開機自動啟動
param([string]$Target = (Join-Path $env:USERPROFILE "cf-aoi"), [switch]$Quiet, [switch]$NoShortcut)   # -Quiet -NoShortcut：測試用（不問、不動桌面）
$ErrorActionPreference = "Stop"
$src = Split-Path -Parent $MyInvocation.MyCommand.Path
function Say($t, $c = "Gray") { Write-Host $t -ForegroundColor $c }
function Ask($q) { if ($Quiet) { return $false }; $a = Read-Host "$q（Y/N）"; return $a -match '^[Yy]' }

Say "================ CF-AOI Control 安裝 / 更新 ================" "Cyan"
Say "來源：$src"
Say "安裝到：$Target"
if (-not (Test-Path (Join-Path $src "control\CfAoiControl.exe"))) { Say "✗ 這個資料夾裡沒有 control\CfAoiControl.exe：請把整個 zip 解壓縮後，再雙擊裡面的 Install.cmd" "Red"; exit 1 }

# ── 0. Control 開著 → 先關 ──
$exeT = Join-Path $Target "control\CfAoiControl.exe"
$run = Get-Process CfAoiControl -ErrorAction SilentlyContinue | Where-Object { $_.Path -and ($_.Path -ieq $exeT) }
if ($run) {
  Say "Control 正在執行。更新前要先關閉（產線沒有在跑片時再做）。" "Yellow"
  if (-not (Ask "現在幫你關閉 Control？")) { Say "已取消：請先關閉 Control 再執行一次。" "Yellow"; exit 1 }
  $run | ForEach-Object { $_.CloseMainWindow() | Out-Null }
  Start-Sleep 5
  Get-Process CfAoiControl -ErrorAction SilentlyContinue | Where-Object { $_.Path -ieq $exeT } | Stop-Process -Force
}

# ── 1. 備份 + 複製 ──
$ctlT = Join-Path $Target "control"
if (Test-Path $exeT) {
  $bk = Join-Path $Target ("backup\control_" + (Get-Date -Format "yyyyMMdd_HHmmss"))
  New-Item -ItemType Directory -Force $bk | Out-Null
  Get-ChildItem $ctlT -Force | Where-Object { $_.Name -ne "logs" } | Copy-Item -Destination $bk -Recurse -Force
  Say "✓ 舊版已備份到 $bk（要退回：把裡面的檔案複製回 control\）" "Green"
}
New-Item -ItemType Directory -Force $ctlT | Out-Null
$ctlS = Join-Path $src "control"
foreach ($f in Get-ChildItem $ctlS -Force) {
  $dst = Join-Path $ctlT $f.Name
  if ($f.Name -ieq "appsettings.json" -and (Test-Path $dst)) { Say "  保留現場的 appsettings.json（連線設定不變）"; continue }
  if ($f.PSIsContainer -and $f.Name -ieq "config") {
    New-Item -ItemType Directory -Force $dst | Out-Null
    foreach ($c in Get-ChildItem $f.FullName -Recurse -File) {
      $rel = $c.FullName.Substring($f.FullName.Length).TrimStart('\')
      $to = Join-Path $dst $rel
      if (-not (Test-Path $to)) { New-Item -ItemType Directory -Force (Split-Path $to) | Out-Null; Copy-Item $c.FullName $to }
    }
    Say "  config\：只補新檔，現場設定（machine_setup.json 等）不變"
    continue
  }
  Copy-Item $f.FullName $dst -Recurse -Force
}
foreach ($d in "recipes", "output") {
  $s = Join-Path $src $d; $t = Join-Path $Target $d
  if ((Test-Path $s) -and -not (Test-Path $t)) { Copy-Item $s $t -Recurse }
}
foreach ($f in Get-ChildItem $src -Filter *.cmd) { Copy-Item $f.FullName (Join-Path $Target $f.Name) -Force }
foreach ($f in Get-ChildItem $src -Filter *.txt) { Copy-Item $f.FullName (Join-Path $Target $f.Name) -Force }
Say "✓ 程式已複製到 $ctlT" "Green"

# ── 2. WebView2 ──
function Get-WebView2Version {
  $id = "{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}"
  foreach ($k in "HKLM:\SOFTWARE\WOW6432Node\Microsoft\EdgeUpdate\Clients\$id", "HKLM:\SOFTWARE\Microsoft\EdgeUpdate\Clients\$id",
                 "HKCU:\Software\Microsoft\EdgeUpdate\Clients\$id") {
    try { $v = (Get-ItemProperty $k -ErrorAction Stop).pv; if ($v -and $v -ne "0.0.0.0") { return $v } } catch {}
  }
  return $null
}
$wv = Get-WebView2Version
if ($wv) { Say "✓ WebView2 已安裝（$wv）：裝機設定的 3D 接線圖可以用" "Green" }
else {
  $inst = Get-ChildItem (Join-Path $src "extras") -Filter "MicrosoftEdgeWebView2*.exe" -ErrorAction SilentlyContinue | Select-Object -First 1
  if ($inst) {
    Say "安裝 WebView2（離線安裝檔 $($inst.Name)，約 1 分鐘）…"
    $p = Start-Process $inst.FullName -ArgumentList "/silent", "/install" -PassThru -Wait
    $wv = Get-WebView2Version
    if ($wv) { Say "✓ WebView2 安裝完成（$wv）" "Green" } else { Say "⚠ WebView2 沒裝成功（代碼 $($p.ExitCode)）：3D 圖會改顯示平面圖，其他功能正常。請 IT 協助安裝。" "Yellow" }
  } else {
    Say "⚠ 這台沒有 WebView2：裝機設定的 3D 圖會改顯示平面圖（其他功能正常）。" "Yellow"
    Say "  要 3D：向 IT 要「Microsoft Edge WebView2 Runtime 離線安裝檔（x64）」放到 extras\ 後再執行一次 Install.cmd。" "Yellow"
  }
}

# ── 3. 捷徑 ──
if ($NoShortcut) { Say "（測試：不建捷徑）"; exit 0 }
$w = New-Object -ComObject WScript.Shell
$lnk = Join-Path ([Environment]::GetFolderPath("Desktop")) "CF-AOI Control.lnk"
# 圖示 = exe 內嵌的 CF-AOI 圖示（csproj ApplicationIcon = Assets\cfaoi.ico）；每次重建捷徑，換版後桌面圖示才會跟著換
if (Test-Path $lnk) { Remove-Item $lnk -Force }
$s = $w.CreateShortcut($lnk); $s.TargetPath = $exeT; $s.WorkingDirectory = $ctlT; $s.IconLocation = "$exeT,0"; $s.Save()
try { & "$env:SystemRoot\System32\ie4uinit.exe" -show 2>$null } catch {}   # 叫 Explorer 重新整理圖示快取（失敗不影響）
Say "✓ 桌面圖示：CF-AOI Control" "Green"
$auto = Join-Path ([Environment]::GetFolderPath("Startup")) "CF-AOI Control.lnk"
if (Test-Path $auto) { $s = $w.CreateShortcut($auto); $s.TargetPath = $exeT; $s.WorkingDirectory = $ctlT; $s.Save(); Say "✓ 開機自動啟動：已更新" "Green" }
elseif (Ask "要不要 Windows 登入後自動開 Control？") { $s = $w.CreateShortcut($auto); $s.TargetPath = $exeT; $s.WorkingDirectory = $ctlT; $s.Save(); Say "✓ 開機自動啟動：已設定" "Green" }

Say ""
Say "完成。雙擊桌面「CF-AOI Control」開啟。第一次開 Windows 防火牆問 → 按「允許」。" "Cyan"
if (Ask "現在開啟 Control？") { Start-Process $exeT -WorkingDirectory $ctlT }
