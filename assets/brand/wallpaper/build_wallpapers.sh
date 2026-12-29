#!/usr/bin/env bash
# 產生四台桌布 PNG（1920×1080）：wallpaper-{upgrab,downgrab,upip,downip}.png
# 需要 google-chrome 與 Noto Sans CJK TC。地點字可用 SITE 環境變數改（預設「FAB 現場」）。
cd "$(dirname "$0")" || exit 1
SITE="${SITE:-FAB 現場}"
PROF="$(mktemp -d)"; trap 'rm -rf "$PROF"' EXIT
for m in upgrab downgrab upip downip; do
  google-chrome --headless=new --disable-gpu --no-sandbox --hide-scrollbars --user-data-dir="$PROF" \
    --allow-file-access-from-files --force-device-scale-factor=1 --window-size=1920,1080 --virtual-time-budget=3000 \
    --screenshot="$PWD/wallpaper-$m.png" "file://$PWD/wallpaper.html?m=$m&site=$(python3 -c 'import sys,urllib.parse;print(urllib.parse.quote(sys.argv[1]))' "$SITE")" >/dev/null 2>&1
  echo "  wallpaper-$m.png $(python3 -c "from PIL import Image;print(Image.open('wallpaper-$m.png').size)")"
done
