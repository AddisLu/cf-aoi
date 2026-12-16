"""極簡 PPTX 投影片繪製（只支援本簡報用到的 rect/roundRect/line/arc/ellipse/pic/群組/文字）。"""
import sys, zipfile, re, math
from xml.dom import minidom
from PySide6 import QtGui, QtCore, QtWidgets

app = QtWidgets.QApplication.instance() or QtWidgets.QApplication(["x"])
EMU = 914400
deck, out_prefix, scale = sys.argv[1], sys.argv[2], float(sys.argv[3]) if len(sys.argv) > 3 else 120
z = zipfile.ZipFile(deck)
theme = z.read("ppt/theme/theme1.xml").decode()
SCHEME = {}
for k in ("dk1", "lt1", "dk2", "lt2", "accent1", "accent2", "accent3", "accent4", "accent5", "accent6"):
    m = re.search(rf"<a:{k}>.*?(?:val|lastClr)=\"([0-9A-Fa-f]{{6}})\"", theme, re.S)
    SCHEME[k] = m.group(1) if m else "000000"
SCHEME.update(tx1=SCHEME["dk1"], bg1=SCHEME["lt1"], tx2=SCHEME["dk2"], bg2=SCHEME["lt2"])


def kids(e, tag):
    return [c for c in e.childNodes if c.nodeType == 1 and c.tagName == tag]


def first(e, tag):
    r = e.getElementsByTagName(tag)
    return r[0] if r else None


def color(e):
    if e is None:
        return None
    s = first(e, "a:srgbClr")
    if s is not None:
        c = QtGui.QColor("#" + s.getAttribute("val"))
        node = s
    else:
        s = first(e, "a:schemeClr")
        if s is None:
            return None
        c = QtGui.QColor("#" + SCHEME.get(s.getAttribute("val"), "000000"))
        node = s
    a = first(node, "a:alpha")
    if a is not None:
        c.setAlphaF(int(a.getAttribute("val")) / 100000)
    lm = first(node, "a:lumMod"); lo = first(node, "a:lumOff")
    if lm is not None or lo is not None:
        h, s_, l, al = c.getHslF()
        l = l * (int(lm.getAttribute("val")) / 1e5 if lm is not None else 1) + (int(lo.getAttribute("val")) / 1e5 if lo is not None else 0)
        c.setHslF(h, s_, min(1, max(0, l)), al)
    return c


def xfrm_of(e):
    x = first(e, "a:xfrm")
    if x is None:
        return None
    off, ext = first(x, "a:off"), first(x, "a:ext")
    d = dict(x=int(off.getAttribute("x")), y=int(off.getAttribute("y")), w=int(ext.getAttribute("cx")), h=int(ext.getAttribute("cy")),
             rot=int(x.getAttribute("rot") or 0) / 60000, fh=x.getAttribute("flipH") == "1", fv=x.getAttribute("flipV") == "1")
    co, ce = first(x, "a:chOff"), first(x, "a:chExt")
    if co is not None:
        d.update(cx=int(co.getAttribute("x")), cy=int(co.getAttribute("y")), cw=int(ce.getAttribute("cx")), ch=int(ce.getAttribute("cy")))
    return d


def render(slide_no):
    x = minidom.parseString(z.read(f"ppt/slides/slide{slide_no}.xml"))
    rels = z.read(f"ppt/slides/_rels/slide{slide_no}.xml.rels").decode()
    rmap = dict(re.findall(r'Id="(rId\d+)"[^>]*Target="([^"]+)"', rels))
    W, H = 12192000, 6858000
    img = QtGui.QImage(int(W / EMU * scale), int(H / EMU * scale), QtGui.QImage.Format_RGB32)
    img.fill(QtGui.QColor("white"))
    p = QtGui.QPainter(img)
    p.setRenderHint(QtGui.QPainter.Antialiasing)
    p.scale(scale / EMU, scale / EMU)

    def draw_tree(node):
        for c in node.childNodes:
            if c.nodeType != 1:
                continue
            t = c.tagName
            if t == "p:grpSp":
                gx = xfrm_of(first(c, "p:grpSpPr"))
                p.save()
                if gx:
                    cx, cy = gx["x"] + gx["w"] / 2, gx["y"] + gx["h"] / 2
                    p.translate(cx, cy); p.rotate(gx["rot"])
                    p.scale(-1 if gx["fh"] else 1, -1 if gx["fv"] else 1)
                    p.translate(-cx, -cy)
                    sx = gx["w"] / gx["cw"] if gx.get("cw") else 1
                    sy = gx["h"] / gx["ch"] if gx.get("ch") else 1
                    p.translate(gx["x"], gx["y"]); p.scale(sx, sy); p.translate(-gx.get("cx", 0), -gx.get("cy", 0))
                draw_tree(c)
                p.restore()
            elif t in ("p:sp", "p:cxnSp", "p:pic"):
                shape(c, t)

    def shape(c, t):
        sppr = first(c, "p:spPr")
        xf = xfrm_of(sppr)
        if xf is None:
            return
        p.save()
        cx, cy = xf["x"] + xf["w"] / 2, xf["y"] + xf["h"] / 2
        p.translate(cx, cy); p.rotate(xf["rot"]); p.scale(-1 if xf["fh"] else 1, -1 if xf["fv"] else 1)
        r = QtCore.QRectF(-xf["w"] / 2, -xf["h"] / 2, xf["w"], xf["h"])
        if t == "p:pic":
            b = first(c, "a:blip")
            path = "ppt/" + rmap[b.getAttribute("r:embed")].replace("../", "")
            im = QtGui.QImage.fromData(z.read(path))
            p.drawImage(r, im)
            p.restore(); return
        geo = first(sppr, "a:prstGeom"); g = geo.getAttribute("prst") if geo is not None else "rect"
        # 填色 / 線條（樣式參照 style 時用 lnRef/fillRef）
        nf = first(sppr, "a:noFill")
        fill = None
        sf = [k for k in sppr.childNodes if k.nodeType == 1 and k.tagName == "a:solidFill"]
        if sf:
            fill = color(sf[0])
        ln = first(sppr, "a:ln")
        pen_c, pen_w = None, 9525
        st = first(c, "p:style")
        if st is not None and first(st, "a:lnRef") is not None:
            pen_c = color(first(st, "a:lnRef")); pen_w = 12700
        if st is not None and not sf and nf is None and first(st, "a:fillRef") is not None and g not in ("line", "arc"):
            fill = color(first(st, "a:fillRef"))
        if nf is not None and (not sf or nf.parentNode is sppr):
            if nf.parentNode is sppr:
                fill = None
        if ln is not None:
            if ln.getAttribute("w"):
                pen_w = int(ln.getAttribute("w"))
            if first(ln, "a:noFill") is not None and first(ln, "a:solidFill") is None:
                pen_c = None
            elif first(ln, "a:solidFill") is not None:
                pen_c = color(first(ln, "a:solidFill"))
        pen = QtGui.QPen(pen_c, max(pen_w, 9525)) if pen_c is not None else QtGui.QPen(QtCore.Qt.NoPen)
        if ln is not None and first(ln, "a:prstDash") is not None and first(ln, "a:prstDash").getAttribute("val") != "solid":
            pen.setStyle(QtCore.Qt.DashLine)
        p.setPen(pen)
        p.setBrush(fill if fill is not None else QtCore.Qt.NoBrush)
        if g == "line" or t == "p:cxnSp" and g in ("line", "straightConnector1"):
            p.drawLine(r.topLeft(), r.bottomRight())
            arrows(ln, r.topLeft(), r.bottomRight(), pen_c, pen_w)
        elif g == "rect":
            p.drawRect(r)
        elif g == "roundRect":
            rad = min(r.width(), r.height()) * 0.1667
            p.drawRoundedRect(r, rad, rad)
        elif g == "ellipse":
            p.drawEllipse(r)
        elif g == "arc":
            av = dict(adj1=16200000, adj2=0)
            for gd in (geo.getElementsByTagName("a:gd")):
                v = re.search(r"val (\d+)", gd.getAttribute("fmla"))
                if v: av[gd.getAttribute("name")] = int(v.group(1))
            a1, a2 = av["adj1"] / 60000, av["adj2"] / 60000
            sweep = (a2 - a1) % 360
            p.setBrush(QtCore.Qt.NoBrush)
            p.drawArc(r, int(-a1 * 16), int(-sweep * 16))
            # 端點箭頭
            def pt(a):
                return QtCore.QPointF(r.center().x() + r.width() / 2 * math.cos(math.radians(a)),
                                      r.center().y() + r.height() / 2 * math.sin(math.radians(a)))
            arrows(ln, pt(a1 + 3), pt(a1), pen_c, pen_w, head_only=True, start_pts=(pt(a1 + 3), pt(a1)),
                   end_pts=(pt(a2 - 3), pt(a2)))
        else:
            p.drawRect(r)
        p.restore()
        # 文字（不跟著鏡射，只套旋轉）
        tx = first(c, "p:txBody")
        if tx is not None:
            lines = []
            for para in tx.getElementsByTagName("a:p"):
                runs = para.getElementsByTagName("a:r")
                s = "".join(rn.getElementsByTagName("a:t")[0].firstChild.data if rn.getElementsByTagName("a:t")[0].firstChild else "" for rn in runs)
                sz, col, b = 1800, QtGui.QColor("black"), False
                for rn in runs:
                    rp = first(rn, "a:rPr")
                    if rp is not None:
                        if rp.getAttribute("sz"): sz = int(rp.getAttribute("sz"))
                        b = rp.getAttribute("b") == "1"
                        cc = color(first(rp, "a:solidFill")) if first(rp, "a:solidFill") is not None else None
                        if cc is not None: col = cc
                if s.strip():
                    lines.append((s, sz, col, b))
            if lines:
                p.save()
                p.translate(cx, cy); p.rotate(xf["rot"]); p.scale(12700, 12700)   # 以 pt 為單位畫字
                w_, h_ = xf["w"] / 12700, xf["h"] / 12700
                yy = -h_ / 2 + 3.6
                for s, sz, col, b in lines:
                    f = QtGui.QFont("Noto Sans CJK TC"); f.setPixelSize(max(1, int(sz / 100))); f.setBold(b)
                    p.setFont(f); p.setPen(col)
                    hh = sz / 100 * 1.3
                    p.drawText(QtCore.QRectF(-w_ / 2 - 16, yy, w_ + 32, hh), QtCore.Qt.AlignHCenter | QtCore.Qt.AlignTop, s)
                    yy += hh
                p.restore()

    def arrows(ln, a, b, col, w, head_only=False, start_pts=None, end_pts=None):
        if ln is None or col is None:
            return
        for tag, (p0, p1) in (("a:headEnd", start_pts or (b, a)), ("a:tailEnd", end_pts or (a, b))):
            e = first(ln, tag)
            if e is None or e.getAttribute("type") in ("", "none"):
                continue
            ang = math.atan2(p1.y() - p0.y(), p1.x() - p0.x())
            L = max(w, 12700) * 4
            pts = [p1, QtCore.QPointF(p1.x() - L * math.cos(ang - 0.45), p1.y() - L * math.sin(ang - 0.45)),
                   QtCore.QPointF(p1.x() - L * math.cos(ang + 0.45), p1.y() - L * math.sin(ang + 0.45))]
            p.setBrush(col); p.drawPolygon(QtGui.QPolygonF(pts))

    draw_tree(first(x, "p:spTree"))
    p.end()
    img.save(f"{out_prefix}{slide_no}.png")


for n in (1, 2):
    render(n)
print("ok")
