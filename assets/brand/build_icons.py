#!/usr/bin/env python3
"""CF-AOI 品牌圖示產生器（logo / 各 app 圖示 SVG → PNG / ICO / 預覽圖）。

造型：深色圓角方塊 + 取景框四角（檢測框）+ 3×3 組 RGB 子像素（彩色濾光片）+ 一條掃描線
（線上方已掃過＝亮、下方未掃＝暗）。各 app 用「框與掃描線的顏色」+ 右下角小角標區分。
≤32 px 改用簡化版（只留取景框與一組 RGB 三條，無角標）、48/64 px 用中尺寸版（簡化版 + 角標），小圖才不會糊。
icon-*.svg = 大圖（≥128）、icon-*-medium.svg、icon-*-small.svg 為對應小尺寸的向量原稿。

用法：python build_icons.py          （需要 resvg-py 與 Pillow：pip install --user resvg-py pillow）
產出都在本資料夾：*.svg、png/*.png、icon-control.ico、icons-preview.png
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
SMALL_MAX = 32          # ≤ 這個尺寸用簡化版

# 主題色（control/src/Styles/ThemeConsole.axaml）
ACCENT = "#1CB4C6"
INK = "#15181E"
SUB_R, SUB_G, SUB_B = "#EF5B4C", "#3FC47C", "#4C9FEA"

# glyph：24×24 座標、線條（stroke）為主，畫在角標圓裡
GLYPHS = {
    "camera": '<path d="M4 8.5h3.2l1.6-2.5h6.4l1.6 2.5H20V19H4z"/><circle cx="12" cy="13.2" r="3.2"/>',
    "magnifier": '<circle cx="10.5" cy="10.5" r="5.6"/><path d="M14.7 14.7 20 20"/>',
    "sliders": '<path d="M4 8h16M4 16h16"/><circle cx="9" cy="8" r="2.4" fill="{c}"/><circle cx="15" cy="16" r="2.4" fill="{c}"/>',
    "pulse": '<path d="M2.5 12.5h4.2l2.3-5.5 4.2 11 2.6-5.5h5.7"/>',
    "monitor": '<rect x="3.5" y="4.5" width="17" height="11.5" rx="1.6"/><path d="M8.5 20h7M12 16v4"/>',
    "crosshair": '<circle cx="12" cy="12" r="6"/><path d="M12 2.5v5M12 16.5v5M2.5 12h5M16.5 12h5"/>',
    "chip": '<rect x="6.5" y="6.5" width="11" height="11" rx="1.4"/><path d="M9.5 3v3.5M14.5 3v3.5M9.5 17.5V21M14.5 17.5V21M3 9.5h3.5M3 14.5h3.5M17.5 9.5H21M17.5 14.5H21"/>',
    "swap": '<path d="M4 8.5h14.5M15 5l3.5 3.5L15 12M20 15.5H5.5M9 12l-3.5 3.5L9 19"/>',
    "folder": '<path d="M3.5 6.5h6l2 2.2h9v10.3h-17z"/>',
}

# 名稱 → (顏色, 角標 glyph, 說明)
APPS = {
    "control":   (ACCENT,    None,        "CF-AOI Control（Windows 中控）"),
    "grab":      ("#4C9FEA", "camera",    "CF-AOI Grab（取像）"),
    "ip":        ("#E0A93E", "magnifier", "CF-AOI IP（檢測／生產）"),
    "ip-tuning": ("#E0A93E", "sliders",   "CF-AOI IP（調參）"),
    "status":    ("#3DBB75", "pulse",     "CF-AOI 狀態畫面"),
    "remote":    ("#E0A93E", "monitor",   "Spark 遠端桌面（RustDesk）"),
    "align":     ("#4C9FEA", "crosshair", "相機工具（設定・取像・調機）"),
    "hw":        ("#9AA4B2", "chip",      "硬體裝置管理"),
    "upstream":  ("#D45A86", "swap",      "上位機對測（CF_ 協議）"),
    "data":      ("#9AA4B2", "folder",    "機台資料夾"),
}


def mix(c1, c2, t):
    a = [int(c1[i:i + 2], 16) for i in (1, 3, 5)]
    b = [int(c2[i:i + 2], 16) for i in (1, 3, 5)]
    return "#%02X%02X%02X" % tuple(round(x + (y - x) * t) for x, y in zip(a, b))


def brackets(x0, y0, x1, y1, ln, sw, color, skip_br=False):
    p = [f"M{x0} {y0 + ln}V{y0}H{x0 + ln}", f"M{x1 - ln} {y0}H{x1}V{y0 + ln}",
         f"M{x0} {y1 - ln}V{y1}H{x0 + ln}"]
    if not skip_br:
        p.append(f"M{x1 - ln} {y1}H{x1}V{y1 - ln}")
    return (f'<path d="{" ".join(p)}" fill="none" stroke="{color}" stroke-width="{sw}" '
            f'stroke-linecap="round" stroke-linejoin="round"/>')


def tile_defs(uid, color):
    top, bot = mix("#2A3038", color, 0.10), mix("#111317", color, 0.04)
    return (f'<linearGradient id="t{uid}" x1="0" y1="0" x2="0" y2="1">'
            f'<stop offset="0" stop-color="{top}"/><stop offset="1" stop-color="{bot}"/></linearGradient>'
            f'<linearGradient id="h{uid}" x1="0" y1="0" x2="0" y2="1">'
            f'<stop offset="0" stop-color="#FFFFFF" stop-opacity="0.14"/>'
            f'<stop offset="0.5" stop-color="#FFFFFF" stop-opacity="0"/></linearGradient>')


def tile(uid):
    return (f'<rect x="16" y="16" width="480" height="480" rx="112" fill="url(#t{uid})"/>'
            f'<rect x="18" y="18" width="476" height="476" rx="110" fill="none" stroke="url(#h{uid})" stroke-width="4"/>'
            f'<rect x="16" y="16" width="480" height="480" rx="112" fill="none" stroke="#000000" stroke-opacity="0.35" stroke-width="2"/>')


def badge(color, glyph, cx=404, cy=404, r=84):
    g = GLYPHS[glyph].replace("{c}", color)
    s = r * 1.22 / 24
    return (f'<circle cx="{cx}" cy="{cy}" r="{r + 14}" fill="#111317"/>'
            f'<circle cx="{cx}" cy="{cy}" r="{r}" fill="{color}"/>'
            f'<g transform="translate({cx - 12 * s:.2f} {cy - 12 * s:.2f}) scale({s:.4f})" fill="none" '
            f'stroke="{INK}" stroke-width="2.3" stroke-linecap="round" stroke-linejoin="round">{g}</g>')


def icon_svg(color, glyph, small=False, uid="a", medium=False):
    """512×512 方形圖示。small：≤32 px 用（無角標）；medium：48/64 px 用（粗線條 + 角標）。"""
    d = [tile_defs(uid, color)]
    body = [tile(uid)]
    if small or medium:
        has_badge = medium and bool(glyph)
        body.append(brackets(92, 92, 420, 420, 104, 44, color, skip_br=has_badge))
        bw, gap, y0, y1 = (62, 22, 150, 362) if not has_badge else (56, 20, 146, 330)
        cx = 256 if not has_badge else 236
        x = cx - (3 * bw + 2 * gap) / 2
        for c in (SUB_R, SUB_G, SUB_B):
            body.append(f'<rect x="{x}" y="{y0}" width="{bw}" height="{y1 - y0}" rx="12" fill="{c}"/>')
            x += bw + gap
        if has_badge:
            body.append(badge(color, glyph, cx=402, cy=402, r=96))
    else:
        d.append(f'<linearGradient id="s{uid}" x1="0" y1="0" x2="0" y2="1">'
                 f'<stop offset="0" stop-color="{color}" stop-opacity="0"/>'
                 f'<stop offset="1" stop-color="{color}" stop-opacity="0.16"/></linearGradient>'
                 f'<filter id="g{uid}" x="-20%" y="-300%" width="140%" height="700%">'
                 f'<feGaussianBlur stdDeviation="9"/></filter>')
        body.append(brackets(96, 96, 416, 416, 76, 26, color, skip_br=bool(glyph)))
        # 3×3 組 RGB 子像素
        bw, bg, pg, rh, rg = 20, 6, 14, 56, 16
        tw = 3 * bw + 2 * bg
        gx = 256 - (3 * tw + 2 * pg) / 2
        gy = 256 - (3 * rh + 2 * rg) / 2
        scan_y = gy + 2 * rh + 1.5 * rg          # 第 2、3 列之間
        body.append(f'<rect x="120" y="{gy - 18}" width="272" height="{scan_y - gy + 18}" fill="url(#s{uid})"/>')
        for row in range(3):
            op = 1 if row < 2 else 0.30
            for col in range(3):
                x = gx + col * (tw + pg)
                y = gy + row * (rh + rg)
                for k, c in enumerate((SUB_R, SUB_G, SUB_B)):
                    body.append(f'<rect x="{x + k * (bw + bg)}" y="{y}" width="{bw}" height="{rh}" rx="4" '
                                f'fill="{c}" fill-opacity="{op}"/>')
        body.append(f'<path d="M112 {scan_y}H400" stroke="{color}" stroke-width="22" stroke-linecap="round" '
                    f'opacity="0.55" filter="url(#g{uid})"/>')
        body.append(f'<path d="M112 {scan_y}H400" stroke="{mix(color, "#FFFFFF", 0.35)}" stroke-width="9" '
                    f'stroke-linecap="round"/>')
        if glyph:
            body.append(badge(color, glyph))
    return ('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 512 512" width="512" height="512">'
            f'<defs>{"".join(d)}</defs>{"".join(body)}</svg>')


def horizontal_svg(light_bg=False):
    """橫式 logo：圖示 + CF-AOI 字樣 + 英文副標。light_bg=True 給白底（手冊）。"""
    inner = icon_svg(ACCENT, None, uid="L")
    inner = inner.replace('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 512 512" width="512" height="512">',
                          '<svg x="24" y="24" width="352" height="352" viewBox="0 0 512 512">')
    txt = "#15181E" if light_bg else "#E9EAEC"
    sub = "#5A616B" if light_bg else "#A3A9B1"
    acc = "#0E97A8" if light_bg else ACCENT
    font = "'Segoe UI', 'Noto Sans', Inter, 'Helvetica Neue', Arial, sans-serif"
    return ('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 1300 400" width="1300" height="400">'
            f'{inner}'
            f'<text x="430" y="228" font-family="{font}" font-size="188" font-weight="800" letter-spacing="-2" fill="{txt}">'
            f'CF<tspan fill="{acc}">-</tspan>AOI</text>'
            f'<rect x="436" y="266" width="36" height="10" rx="3" fill="{SUB_R}"/>'
            f'<rect x="478" y="266" width="36" height="10" rx="3" fill="{SUB_G}"/>'
            f'<rect x="520" y="266" width="36" height="10" rx="3" fill="{SUB_B}"/>'
            f'<text x="436" y="330" font-family="{font}" font-size="27" font-weight="600" letter-spacing="3.2" fill="{sub}">'
            'COLOR FILTER · AUTOMATED OPTICAL INSPECTION</text></svg>')


def render(svg, w, h=None):
    data = resvg_py.svg_to_bytes(svg_string=svg, width=w, height=h or w)
    return Image.open(io.BytesIO(bytes(data))).convert("RGBA")


def write_ico(path, images):
    """多尺寸 ICO：≤64 用 32-bit BMP（相容性最好），128/256 用 PNG。"""
    entries, blobs = [], []
    for im in images:
        w, h = im.size
        if w <= 64:
            px = im.tobytes("raw", "BGRA")
            rows = [px[y * w * 4:(y + 1) * w * 4] for y in range(h)][::-1]
            mask_row = ((w + 31) // 32) * 4
            blob = (struct.pack("<IiiHHIIiiII", 40, w, h * 2, 1, 32, 0, 0, 0, 0, 0, 0)
                    + b"".join(rows) + b"\0" * (mask_row * h))
        else:
            b = io.BytesIO(); im.save(b, "PNG"); blob = b.getvalue()
        entries.append((w, h, blob)); blobs.append(blob)
    off = 6 + 16 * len(entries)
    out = struct.pack("<HHH", 0, 1, len(entries))
    for w, h, blob in entries:
        out += struct.pack("<BBBBHHII", w % 256, h % 256, 0, 0, 1, 32, len(blob), off)
        off += len(blob)
    with open(path, "wb") as f:
        f.write(out + b"".join(blobs))


def main():
    os.makedirs(PNG_DIR, exist_ok=True)
    with open(os.path.join(HERE, "logo.svg"), "w", encoding="utf-8") as f:
        f.write(icon_svg(ACCENT, None))
    for light in (False, True):
        name = "logo-horizontal-light.svg" if light else "logo-horizontal.svg"
        svg = horizontal_svg(light)
        with open(os.path.join(HERE, name), "w", encoding="utf-8") as f:
            f.write(svg)
        render(svg, 1300, 400).save(os.path.join(PNG_DIR, name.replace(".svg", ".png")))

    renders = {}
    for app, (color, glyph, _) in APPS.items():
        big, small = icon_svg(color, glyph), icon_svg(color, glyph, small=True)
        medium = icon_svg(color, glyph, medium=True)
        with open(os.path.join(HERE, f"icon-{app}.svg"), "w", encoding="utf-8") as f:
            f.write(big)
        with open(os.path.join(HERE, f"icon-{app}-small.svg"), "w", encoding="utf-8") as f:
            f.write(small)
        with open(os.path.join(HERE, f"icon-{app}-medium.svg"), "w", encoding="utf-8") as f:
            f.write(medium)
        renders[app] = {}
        for s in SIZES:
            im = render(small if s <= SMALL_MAX else (medium if s <= 64 else big), s)
            im.save(os.path.join(PNG_DIR, f"icon-{app}-{s}.png"))
            renders[app][s] = im

    ico_sizes = [16, 24, 32, 48, 64, 128, 256]
    write_ico(os.path.join(HERE, "icon-control.ico"), [renders["control"][s] for s in ico_sizes])
    write_ico(os.path.join(HERE, "icon-status.ico"), [renders["status"][s] for s in ico_sizes])
    preview(renders)


def preview(renders):
    show = [128, 64, 48, 32, 24, 16]
    left, row_h, top = 24, 178, 250
    apps = list(APPS)
    W = 2 * 580
    H = top + len(apps) * row_h + 10
    img = Image.new("RGBA", (W, H), "#FFFFFF")
    dr = ImageDraw.Draw(img)
    try:
        font = ImageFont.truetype("msjh.ttc", 20)
        hfont = ImageFont.truetype("msjhbd.ttc", 26)
    except OSError:
        font = hfont = ImageFont.load_default()
    for half, (bg, fg) in enumerate((("#14161A", "#C9CDD3"), ("#F3F4F6", "#353A41"))):
        x0 = half * (W // 2)
        dr.rectangle([x0, 0, x0 + W // 2, H], fill=bg)
        dr.text((x0 + left, 24), "深色背景" if half == 0 else "淺色背景", fill=fg, font=hfont)
        logo = render(horizontal_svg(light_bg=(half == 1)), 520, 160)
        img.alpha_composite(logo, (x0 + left, 70))
        y = top
        for app in apps:
            x = x0 + left
            for s in show:
                img.alpha_composite(renders[app][s], (x, y + (128 - s)))
                x += s + 14
            dr.text((x0 + left, y + 134), f"icon-{app}  {APPS[app][2]}", fill=fg, font=font)
            y += row_h
    img.convert("RGB").save(os.path.join(HERE, "icons-preview.png"))


if __name__ == "__main__":
    main()
