#!/usr/bin/env python3
"""CF-AOI 品牌圖示產生器 v2（2026-12-09 改版，Claude Design「圖示」看板）。

舊版問題：每個 app 都是同一個深色取景框 + 小角標，桌面上一眼分不出來，小尺寸更糊。
新版原則（跟淺色 Control 一致）：
  - 每個 app 一個「實心角色色」圓角方塊 + 一個置中的白色大圖形，不用小角標。
  - 顏色就是身分：Control 青綠、Grab 藍、ip 琥珀、狀態 綠、開 綠、關 紅……
  - Control 保留品牌記號（取景框四角 + RGB 三條）。
  - ≤32 px 用加粗線條版，小圖不糊。
產出（本資料夾）：icon-*.svg（大）、icon-*-medium.svg、icon-*-small.svg、png/icon-*-{16..512}.png、
  icon-control.ico、icon-status.ico、icons-preview.png、icons-preview-dark.png、logo*.svg/png。

用法：python build_icons.py   （需要 resvg-py、Pillow：pip install --user resvg-py pillow）
"""
import io
import os
import site
import struct
import sys

sys.path.append(site.getusersitepackages())  # python -I 時也找得到 --user 套件
import resvg_py  # noqa: E402
from PIL import Image, ImageDraw, ImageFont  # noqa: E402

HERE = os.path.dirname(os.path.abspath(__file__))
PNG_DIR = os.path.join(HERE, "png")
SIZES = [16, 24, 32, 48, 64, 128, 256, 512]

C_CONTROL = "#0B6F8F"
SUB_R, SUB_G, SUB_B = "#FF6B5E", "#4ED38A", "#5AAEFF"

# glyph：24×24 座標，白色線條，置中大圖
GLYPHS = {
    "camera": '<path d="M3.5 8h3.6l1.7-2.6h6.4L16.9 8h3.6v11h-17z"/><circle cx="12" cy="13.3" r="3.4"/>',
    "magnifier": '<circle cx="10.4" cy="10.4" r="6"/><path d="M14.8 14.8 20.5 20.5"/>',
    "sliders": '<path d="M4 7.5h16M4 16.5h16"/><circle cx="9" cy="7.5" r="2.6" fill="#FFF"/><circle cx="15" cy="16.5" r="2.6" fill="#FFF"/>',
    "pulse": '<path d="M2.5 12.5h4.4l2.4-6 4.4 11.5 2.6-5.5h5.2"/>',
    "monitor": '<rect x="3.5" y="4.5" width="17" height="11.5" rx="1.8"/><path d="M8.5 20h7M12 16v4"/>',
    "crosshair": '<circle cx="12" cy="12" r="6.5"/><path d="M12 2.5v5M12 16.5v5M2.5 12h5M16.5 12h5"/>',
    "chip": '<rect x="6.5" y="6.5" width="11" height="11" rx="1.6"/><path d="M9.5 3v3.5M14.5 3v3.5M9.5 17.5V21M14.5 17.5V21M3 9.5h3.5M3 14.5h3.5M17.5 9.5H21M17.5 14.5H21"/>',
    "swap": '<path d="M4 8h14.5M15 4.5 18.5 8 15 11.5M20 16H5.5M9 12.5 5.5 16 9 19.5"/>',
    "folder": '<path d="M3.5 6h6.2l2 2.4h8.8V19h-17z"/>',
    "play": '<path d="M8 5.2v13.6L19 12z" fill="#FFF"/>',
    "stop": '<rect x="6.5" y="6.5" width="11" height="11" rx="1.6" fill="#FFF"/>',
    "archive": '<rect x="3.5" y="4.5" width="17" height="4.5" rx="1.2"/><path d="M5 9v10.5h14V9M12 11.5v5.5M9.2 14.4 12 17.2l2.8-2.8"/>',
    "undo": '<path d="M8.5 5 4.5 9l4 4"/><path d="M4.5 9h10a5 5 0 0 1 0 10h-6"/>',
}

# 名稱 → (底色, glyph, 說明)；"brand" = Control 品牌記號
APPS = {
    "control":   (C_CONTROL, "brand",     "Control"),
    "grab":      ("#2763C9", "camera",    "Grab 取像"),
    "ip":        ("#B86E0B", "magnifier", "ip 檢測"),
    "ip-tuning": ("#B86E0B", "sliders",   "ip 調參"),
    "status":    ("#1B7F47", "pulse",     "狀態畫面"),
    "open":      ("#1B7F47", "play",      "開機台"),
    "close":     ("#C0303A", "stop",      "關機台"),
    "backup":    ("#0B6F8F", "archive",   "備份"),
    "restore":   ("#8A5A12", "undo",      "還原"),
    "align":     ("#6A45C2", "crosshair", "相機工具"),
    "remote":    ("#46596B", "monitor",   "遠端桌面"),
    "hw":        ("#46596B", "chip",      "硬體管理"),
    "upstream":  ("#B23A69", "swap",      "上位機對測"),
    "data":      ("#7A5C2E", "folder",    "機台資料夾"),
}


def mix(c1, c2, t):
    a = [int(c1[i:i + 2], 16) for i in (1, 3, 5)]
    b = [int(c2[i:i + 2], 16) for i in (1, 3, 5)]
    return "#" + "".join(f"{round(x + (y - x) * t):02X}" for x, y in zip(a, b))


def tile(color, small=False):
    """圓角方塊：上亮下深的同色漸層 + 細內框。"""
    top, bot = mix(color, "#FFFFFF", 0.14), mix(color, "#000000", 0.12)
    inset = 4 if small else 16
    rx = 96 if small else 104
    w = 512 - inset * 2
    s = (f'<defs><linearGradient id="g" x1="0" y1="0" x2="0" y2="1"><stop offset="0" stop-color="{top}"/>'
         f'<stop offset="1" stop-color="{bot}"/></linearGradient></defs>'
         f'<rect x="{inset}" y="{inset}" width="{w}" height="{w}" rx="{rx}" fill="url(#g)"/>')
    if not small:
        s += (f'<rect x="{inset + 2}" y="{inset + 2}" width="{w - 4}" height="{w - 4}" rx="{rx - 2}" fill="none" '
              f'stroke="#FFFFFF" stroke-opacity="0.18" stroke-width="4"/>')
    return s


def brand_mark(small=False):
    if small:
        frame = ('<path d="M100 200V100H200M312 100H412V200M100 312V412H200M412 312V412H312" fill="none" '
                 'stroke="#FFFFFF" stroke-width="58" stroke-linecap="round" stroke-linejoin="round"/>')
        bars = "".join(f'<rect x="{x}" y="176" width="44" height="160" rx="10" fill="{c}"/>'
                       for x, c in ((168, SUB_R), (234, SUB_G), (300, SUB_B)))
        return frame + bars
    frame = ('<path d="M104 196V104H196M316 104H408V196M104 316V408H196M408 316V408H316" fill="none" '
             'stroke="#FFFFFF" stroke-width="46" stroke-linecap="round" stroke-linejoin="round"/>')
    bars = "".join(f'<rect x="{x}" y="168" width="48" height="176" rx="11" fill="{c}"/>'
                   for x, c in ((172, SUB_R), (232, SUB_G), (292, SUB_B)))
    return frame + bars


def glyph_svg(name, small=False):
    if name == "brand":
        return brand_mark(small)
    box = 372 if small else 300
    k = box / 24
    off = (512 - box) / 2
    sw = 2.9 if small else 2.1
    return (f'<g transform="translate({off:.2f} {off:.2f}) scale({k:.4f})" fill="none" stroke="#FFFFFF" '
            f'stroke-width="{sw}" stroke-linecap="round" stroke-linejoin="round">{GLYPHS[name]}</g>')


SVG_HEAD = '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 512 512" width="512" height="512">'


def icon_svg(name, size_class):
    color, g, _ = APPS[name]
    small = size_class == "small"
    return SVG_HEAD + tile(color, small) + glyph_svg(g, small) + "</svg>"


def render(svg, w, h=None):
    data = resvg_py.svg_to_bytes(svg_string=svg, width=w, height=h or w)
    return Image.open(io.BytesIO(bytes(data))).convert("RGBA")


def write_ico(path, images):
    """多尺寸 ICO（PNG 內嵌，Vista 以後都吃）。"""
    blobs = []
    for im in images:
        b = io.BytesIO()
        im.save(b, "PNG")
        blobs.append((im.size[0], b.getvalue()))
    head = struct.pack("<HHH", 0, 1, len(blobs))
    off = 6 + 16 * len(blobs)
    dirs, body = b"", b""
    for sz, data in blobs:
        dirs += struct.pack("<BBBBHHII", sz % 256, sz % 256, 0, 0, 1, 32, len(data), off)
        off += len(data)
        body += data
    with open(path, "wb") as f:
        f.write(head + dirs + body)


def logo_horizontal(light):
    ink = "#1B2730" if light else "#FFFFFF"
    sub = "#5B6B76" if light else "#AEB8C2"
    mark = icon_svg("control", "large")[len(SVG_HEAD):-len("</svg>")]
    return ('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 1400 400" width="1400" height="400">'
            f'<g transform="translate(40 44) scale(0.609)">{mark}</g>'
            f'<text x="400" y="230" font-family="Segoe UI, Microsoft JhengHei UI, sans-serif" font-size="170" '
            f'font-weight="700" fill="{ink}">CF<tspan fill="{C_CONTROL}">-</tspan>AOI</text>'
            f'<text x="406" y="310" font-family="Segoe UI, sans-serif" font-size="34" letter-spacing="6" '
            f'fill="{sub}">COLOR FILTER · AUTOMATED OPTICAL INSPECTION</text></svg>')


def preview():
    names = list(APPS)
    cols, cw, ch = 7, 200, 250
    rows = (len(names) + cols - 1) // cols
    for bg, fn, fg in (("#EEF1F4", "icons-preview.png", "#1B2730"),
                       ("#1E2A33", "icons-preview-dark.png", "#E8EDF1")):
        im = Image.new("RGB", (cols * cw + 40, rows * ch + 100), bg)
        d = ImageDraw.Draw(im)
        try:
            font = ImageFont.truetype("msjh.ttc", 18)
            big = ImageFont.truetype("msjhbd.ttc", 26)
        except OSError:
            font = big = ImageFont.load_default()
        d.text((24, 22), "CF-AOI 桌面圖示（2026-12-09 改版）", fill=fg, font=big)
        for i, n in enumerate(names):
            x, y = 20 + (i % cols) * cw, 76 + (i // cols) * ch
            icon = Image.open(os.path.join(PNG_DIR, f"icon-{n}-128.png"))
            im.paste(icon, (x + 36, y), icon)
            sx = x + 36
            for px in (48, 32, 16):
                s = Image.open(os.path.join(PNG_DIR, f"icon-{n}-{px}.png"))
                im.paste(s, (sx, y + 140 + (48 - px) // 2), s)
                sx += px + 12
            d.text((x + 36, y + 200), APPS[n][2], fill=fg, font=font)
        im.save(os.path.join(HERE, fn))


def main():
    os.makedirs(PNG_DIR, exist_ok=True)
    for name in APPS:
        big, med, sm = icon_svg(name, "large"), icon_svg(name, "medium"), icon_svg(name, "small")
        for suffix, svg in (("", big), ("-medium", med), ("-small", sm)):
            with open(os.path.join(HERE, f"icon-{name}{suffix}.svg"), "w", encoding="utf-8") as f:
                f.write(svg)
        imgs = {}
        for px in SIZES:
            svg = sm if px <= 32 else (med if px <= 64 else big)
            imgs[px] = render(svg, px)
            imgs[px].save(os.path.join(PNG_DIR, f"icon-{name}-{px}.png"))
        if name in ("control", "status"):
            write_ico(os.path.join(HERE, f"icon-{name}.ico"), [imgs[p] for p in (16, 24, 32, 48, 64, 128, 256)])
    with open(os.path.join(HERE, "logo.svg"), "w", encoding="utf-8") as f:
        f.write(icon_svg("control", "large"))
    for light, fn in ((False, "logo-horizontal"), (True, "logo-horizontal-light")):
        svg = logo_horizontal(light)
        with open(os.path.join(HERE, fn + ".svg"), "w", encoding="utf-8") as f:
            f.write(svg)
        render(svg, 1400, 400).save(os.path.join(PNG_DIR, fn + ".png"))
    preview()
    print("完成：", len(APPS), "個圖示")


if __name__ == "__main__":
    main()
