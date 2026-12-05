#!/usr/bin/env python3
"""讀 callouts.json，把標註框與 ①… 編號畫到截圖上，輸出預覽圖檢查框位。

用法：python3 callout_preview.py [輸出資料夾]   （預設 ./_preview）
"""
import json
import sys
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

HERE = Path(__file__).resolve().parent
SHOTS = HERE.parent / "shots"
OUT = Path(sys.argv[1]) if len(sys.argv) > 1 else HERE / "_preview"
COLOR = (255, 64, 160)

FONT_CANDIDATES = [
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc",
    "/usr/share/fonts/noto-cjk/NotoSansCJK-Bold.ttc",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
]


def font(size):
    for p in FONT_CANDIDATES:
        if Path(p).exists():
            return ImageFont.truetype(p, size)
    return ImageFont.load_default()


def main():
    data = json.loads((HERE / "callouts.json").read_text(encoding="utf-8"))
    OUT.mkdir(parents=True, exist_ok=True)
    f = font(18)
    for key, scr in data.items():
        img = Image.open(SHOTS / f"{key}.png").convert("RGB")
        W, H = img.size
        d = ImageDraw.Draw(img)
        for c in scr["callouts"]:
            x0, y0 = c["x"] * W, c["y"] * H
            x1, y1 = x0 + c["w"] * W, y0 + c["h"] * H
            d.rectangle([x0, y0, x1, y1], outline=COLOR, width=3)
            r = 13
            cx, cy = max(x0, r), max(y0, r)
            d.ellipse([cx - r, cy - r, cx + r, cy + r], fill=COLOR)
            d.text((cx, cy), str(c["n"]), fill="white", font=f, anchor="mm")
        p = OUT / f"{key}_preview.png"
        img.save(p)
        print(p)


if __name__ == "__main__":
    main()
