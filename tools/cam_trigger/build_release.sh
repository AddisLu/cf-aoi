#!/usr/bin/env bash
# 做出「可以帶到其他電腦」的單一安裝執行檔：多模組一鍵取像_安裝檔_<日期>/ 資料夾（.run ＋ 雙擊安裝 ＋ 部署說明）
#   產出位置：桌面有「工具與設定」→ 工具與設定/程式與交接/；沒有 → 桌面（2026-12-16 起，配合桌面整理）
# 內容：程式（PyInstaller 打包，不需 Python / pylon）＋ raL8192-12gm設定檔 ＋ 說明圖片 ＋ CCD_IP設定紀錄
#       ＋ 主機網路設定.sh ＋ 部署說明.txt
# 用法：./build_release.sh            （會先重新打包程式）
#       ./build_release.sh --no-build （用現有的 build_dist）
set -euo pipefail
cd "$(dirname "$(readlink -f "$0")")"
[ "${1:-}" = "--no-build" ] || ./build_app.sh
DESK="$(xdg-user-dir DESKTOP 2>/dev/null || echo "$HOME/Desktop")"
STAMP="$(date +%Y%m%d)"
WORK="$(mktemp -d)"
trap 'rm -rf "$WORK"' EXIT
PKG="$WORK/多模組一鍵取像"
mkdir -p "$PKG"
cp -a build_dist/SixCamTrigger/. "$PKG/"
TOOLS="$DESK/工具與設定"
# 1) 設定檔：桌面那份 → 交接包裡的 04_raL8192-12gm設定檔（12-09 桌面整理後放這裡）→ repo 裡的 raL8192-12gm設定檔/ → 都沒有就帶空資料夾
PFS_SRC=""
for c in "$DESK/raL8192-12gm設定檔" \
         $(ls -d "$TOOLS"/程式與交接/多模組一鍵取像_交接包_*/04_raL8192-12gm設定檔 2>/dev/null | sort -r) \
         "$(pwd)/raL8192-12gm設定檔"; do
  [ -d "$c" ] && { PFS_SRC="$c"; break; }
done
if [ -n "$PFS_SRC" ]; then
  cp -a "$PFS_SRC" "$PKG/raL8192-12gm設定檔"; echo "設定檔：$PFS_SRC"
else
  mkdir -p "$PKG/raL8192-12gm設定檔"; echo "⚠ 找不到 raL8192-12gm 設定檔，安裝包裡是空資料夾"
fi
# 圖示（安裝時給捷徑用）
cp "$(pwd)/../../assets/brand/png/icon-grab-256.png" "$PKG/icon.png" 2>/dev/null || true
# 2) 說明圖片（可替換）
mkdir -p "$PKG/說明圖片" && cp -a docs/*.png "$PKG/說明圖片/"
# 3) CCD IP 紀錄：用目前接著的相機產生一份最新的（相機不用開啟，程式開著也可以）
.venv/bin/python - "$PKG" <<'PY'
import sys
sys.path.insert(0, ".")
import app_paths, ip_record
app_paths.app_dir = lambda: sys.argv[1]      # 紀錄寫進安裝包裡的 CCD_IP設定紀錄/
d, stamped, n = ip_record.save(force=True)
print(f"IP 紀錄：{n} 支相機 → {d}")
PY
# 這台已安裝版的紀錄也一起帶走（新位置優先，舊的桌面位置也看）
for c in "$TOOLS/程式與交接/多模組一鍵取像/CCD_IP設定紀錄" "$DESK/多模組一鍵取像/CCD_IP設定紀錄"; do
  [ -d "$c" ] && cp -a --update=none "$c/." "$PKG/CCD_IP設定紀錄/" || true
done
# 4) 腳本與說明
cp -a release/主機網路設定.sh release/部署說明.txt "$PKG/"
chmod +x "$PKG/主機網路設定.sh" "$PKG/SixCamTrigger"

# ---- 自解壓安裝檔：shell 標頭 + tar.gz；另附「雙擊安裝」啟動器，兩個放同一個資料夾發佈
if [ -d "$TOOLS" ]; then OUTDIR="$TOOLS/程式與交接"; mkdir -p "$OUTDIR"; else OUTDIR="$DESK"; fi
REL="$OUTDIR/多模組一鍵取像_安裝檔_${STAMP}"
rm -rf "$REL" && mkdir -p "$REL"
OUT="$REL/多模組一鍵取像_安裝檔_${STAMP}.run"
cat > "$WORK/header.sh" <<'HDR'
#!/usr/bin/env bash
# 多模組一鍵取像 安裝檔（自解壓）。
#   雙擊同資料夾的「雙擊安裝.desktop」→ 圖形介面安裝（確認、進度、完成視窗）
#   或在終端機：bash 本檔案 [安裝到哪個資料夾]
#   預設：桌面有「工具與設定」→ 工具與設定/程式與交接/多模組一鍵取像；沒有 → 桌面/多模組一鍵取像
#   捷徑：有「工具與設定」→ 放裡面；沒有 → 桌面「相機工具」（＋ 應用程式選單）
set -euo pipefail
SELF="$(readlink -f "$0")"
DESK="$(xdg-user-dir DESKTOP 2>/dev/null || echo "$HOME/Desktop")"
TOOLS="$DESK/工具與設定"
if [ -n "${1:-}" ]; then DEST_PARENT="$1"; elif [ -d "$TOOLS" ]; then DEST_PARENT="$TOOLS/程式與交接"; else DEST_PARENT="$DESK"; fi
APP="$DEST_PARENT/多模組一鍵取像"
TITLE="多模組一鍵取像 安裝"
# 沒有終端機（雙擊啟動）且有桌面 → 用 zenity 視窗
GUI=0
if [ ! -t 1 ] && [ -n "${DISPLAY:-}${WAYLAND_DISPLAY:-}" ] && command -v zenity >/dev/null; then GUI=1; fi
say()  { if [ $GUI = 1 ]; then zenity --info --title="$TITLE" --width=460 --text="$1" 2>/dev/null || true; else echo -e "$1"; fi; }
fail() { if [ $GUI = 1 ]; then zenity --error --title="$TITLE" --width=460 --text="安裝失敗：$1" 2>/dev/null || true; else echo "安裝失敗：$1" >&2; fi; exit 1; }
trap 'fail "第 $LINENO 行出錯"' ERR

if [ $GUI = 1 ]; then
  msg="要安裝「多模組一鍵取像」到：\n$APP\n"
  [ -d "$APP" ] && msg+="\n（已經安裝過：會更新程式，保留你的設定檔與 IP 紀錄）"
  zenity --question --title="$TITLE" --width=460 --ok-label="安裝" --cancel-label="取消" --text="$msg" 2>/dev/null || exit 0
fi

TMP="$(mktemp -d)"; trap 'rm -rf "$TMP"' EXIT
LINE=$(awk '/^__PAYLOAD__$/{print NR + 1; exit 0}' "$SELF")
if [ $GUI = 1 ]; then
  ( tail -n +"$LINE" "$SELF" | tar -xz -C "$TMP"; echo $? > "$TMP/.rc" ) |
    zenity --progress --pulsate --auto-close --no-cancel --title="$TITLE" --text="解壓縮中（約 30 秒）…" 2>/dev/null || true
  [ "$(cat "$TMP/.rc" 2>/dev/null)" = 0 ] || fail "解壓縮失敗（檔案不完整？請重新複製安裝檔）"
else
  echo "解壓縮中…"
  tail -n +"$LINE" "$SELF" | tar -xz -C "$TMP"
fi
NEW="$TMP/多模組一鍵取像"
# 舊名稱「六相機一鍵取像」：搬到新名稱（保留設定檔與 IP 紀錄），舊桌面圖示移除
OLD="$DEST_PARENT/六相機一鍵取像"
if [ -d "$OLD" ] && [ ! -d "$APP" ]; then
  echo "發現舊版「六相機一鍵取像」：改名為「多模組一鍵取像」，保留設定檔與 IP 紀錄"
  mv "$OLD" "$APP"
fi
rm -f "$DESK/六相機一鍵取像.desktop"
# 以前裝在桌面最外層、這次裝到「工具與設定」：把舊的搬過來（保留設定檔與 IP 紀錄）
if [ ! -d "$APP" ] && [ -d "$DESK/多模組一鍵取像" ] && [ "$DESK/多模組一鍵取像" != "$APP" ]; then
  mkdir -p "$DEST_PARENT"; mv "$DESK/多模組一鍵取像" "$APP"
fi
if [ -d "$APP" ]; then
  echo "已安裝過：更新程式，保留你自己的設定檔與 IP 紀錄"
  for d in raL8192-12gm設定檔 CCD_IP設定紀錄; do
    if [ -d "$APP/$d" ]; then mkdir -p "$NEW/$d"; cp -a "$APP/$d/." "$NEW/$d/"; fi   # 同檔名以你的版本為準
  done
  rm -rf "$APP.old" && mv "$APP" "$APP.old"
fi
mkdir -p "$DEST_PARENT"
mv "$NEW" "$APP"
rm -rf "$APP.old"
ICON="$APP/icon.png"; [ -f "$ICON" ] || ICON=camera-photo
# 2026-12-20 起：有「工具與設定」→ 捷徑只放裡面（桌面只留「CF-AOI 開啟」＋「工具與設定」）；沒有 → 放桌面
if [ -d "$TOOLS" ]; then LNK="$TOOLS/相機工具（多模組一鍵取像）.desktop"; rm -f "$DESK/相機工具.desktop"; else LNK="$DESK/相機工具.desktop"; fi
cat > "$LNK" <<DESKTOP
[Desktop Entry]
Type=Application
Name=相機工具（多模組一鍵取像）
Comment=相機取像、對焦、尺規分析、相機名稱與 IP 設定（會暫停產線 Grab）
Exec="$APP/SixCamTrigger"
Path=$APP
Icon=$ICON
Terminal=false
Categories=Graphics;
DESKTOP
chmod +x "$LNK"
gio set "$LNK" metadata::trusted true 2>/dev/null || true
rm -f "$DESK/多模組一鍵取像.desktop"            # 舊名稱的桌面圖示
mkdir -p "$HOME/.local/share/applications"
cp "$LNK" "$HOME/.local/share/applications/six-cam-trigger.desktop"
[ -d "$TOOLS" ] && rm -f "$TOOLS/多模組一鍵取像.desktop"

if [ $GUI = 1 ]; then
  # 新電腦第一次要設定相機網口（要管理員密碼，開終端機執行）
  if ! nmcli -t -f NAME con show 2>/dev/null | grep -q '^cfaoi-cam-'; then
    if zenity --question --title="$TITLE" --width=480 --ok-label="現在設定" --cancel-label="稍後" \
        --text="安裝完成：$APP\n\n這台電腦還沒有設定相機網口（固定 IP、MTU 9000）。\n第一次使用前要設定，會開一個終端機視窗、需要輸入管理員密碼。\n要現在設定嗎？" 2>/dev/null; then
      gnome-terminal --title="相機網口設定" -- bash -c "cd \"$APP\" && sudo ./主機網路設定.sh; echo; read -r -p '按 Enter 關閉' _" \
        2>/dev/null || say "無法開啟終端機，請手動執行：\ncd \"$APP\" && sudo ./主機網路設定.sh"
      exit 0
    fi
  fi
  say "安裝完成！\n\n請用桌面上的「相機工具」圖示開啟程式。\n（第一次雙擊圖示若出現提示，按右鍵選「允許啟動」）\n\n詳細說明：$APP/部署說明.txt"
else
  echo "已安裝到：$APP"
  echo "第一次在這台電腦用：請先設定相機網口 →  cd \"$APP\" && sudo ./主機網路設定.sh"
  echo "詳細說明：$APP/部署說明.txt"
fi
exit 0
__PAYLOAD__
HDR
echo "壓縮中（約 1 分鐘）…"
( cd "$WORK" && tar -czf payload.tar.gz "多模組一鍵取像" )
cat "$WORK/header.sh" "$WORK/payload.tar.gz" > "$OUT"
chmod +x "$OUT"
# 雙擊安裝啟動器：找同資料夾最新的 .run，用 bash 執行（Ubuntu 雙擊 .run 只會用文字編輯器打開，不會執行）
cat > "$REL/雙擊安裝.desktop" <<'LAUNCH'
[Desktop Entry]
Type=Application
Name=雙擊安裝 多模組一鍵取像
Comment=安裝或更新「多模組一鍵取像」
Exec=bash -c 'd="$(dirname "$1")"; f="$(ls -t "$d"/多模組一鍵取像_安裝檔_*.run 2>/dev/null | head -1)"; if [ -n "$f" ]; then exec bash "$f"; else zenity --error --text="找不到安裝檔（.run），請和本圖示放在同一個資料夾"; fi' _ %k
Icon=system-software-install
Terminal=false
LAUNCH
chmod +x "$REL/雙擊安裝.desktop"
gio set "$REL/雙擊安裝.desktop" metadata::trusted true 2>/dev/null || true
cp release/部署說明.txt "$REL/"
echo "安裝檔資料夾：$REL"
ls -la "$REL"
