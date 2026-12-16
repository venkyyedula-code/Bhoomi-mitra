# -*- coding: utf-8 -*-
"""Painted diagrams, icons and small preview widgets (no external images).

Everything is drawn with QPainter so it scales, follows the palette and needs
no resource files.  Part numbers always use the same colours everywhere
(dialog legend, preview, map canvas).
"""
import math

from qgis.PyQt.QtCore import Qt, QPointF, QRectF, QSize
from qgis.PyQt.QtGui import (QBrush, QColor, QFont, QIcon, QPainter, QPainterPath,
                             QPen, QPixmap, QPolygonF)
from qgis.PyQt.QtWidgets import QSizePolicy, QWidget

from .ringmath import centroid, split_bands

PALETTE = ["#4e79a7", "#f28e2b", "#59a14f", "#e15759", "#b07aa1",
           "#76b7b2", "#edc948", "#9c755f", "#ff9da7", "#86bcb6"]
INK = QColor("#222222")
SOFT = QColor("#9a9a9a")


def part_color(i, alpha=255):
    c = QColor(PALETTE[i % len(PALETTE)])
    c.setAlpha(alpha)
    return c


def ordinal(n):
    return {1: "1st", 2: "2nd", 3: "3rd"}.get(n, "%dth" % n)


# ----------------------------------------------------------------------
# drawing primitives
# ----------------------------------------------------------------------
def _iv(flag):
    """int value of a Qt flag/enum on both PyQt5 and PyQt6."""
    try:
        return int(flag)
    except TypeError:
        return flag.value


def _setup(p):
    p.setRenderHint(QPainter.RenderHint.Antialiasing, True)


def _polyf(pts):
    return QPolygonF([QPointF(x, y) for x, y in pts])


def draw_arrow(p, x1, y1, x2, y2, color=INK, width=2.0, head=9.0):
    p.setPen(QPen(QColor(color), width, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
    p.drawLine(QPointF(x1, y1), QPointF(x2, y2))
    ang = math.atan2(y2 - y1, x2 - x1)
    for s in (-1, 1):
        a = ang + math.pi - s * 0.45
        p.drawLine(QPointF(x2, y2), QPointF(x2 + head * math.cos(a), y2 + head * math.sin(a)))


def draw_badge(p, x, y, text, color, r=9.0):
    p.setPen(QPen(QColor("white"), 1.5))
    p.setBrush(QBrush(QColor(color)))
    p.drawEllipse(QPointF(x, y), r, r)
    f = QFont(p.font())
    f.setBold(True)
    f.setPixelSize(max(8, int(r * 1.15)))
    p.setFont(f)
    p.setPen(QPen(QColor("white")))
    p.drawText(QRectF(x - r, y - r, 2 * r, 2 * r), _iv(Qt.AlignmentFlag.AlignCenter), str(text))


def draw_text(p, x, y, w, h, text, size=10, bold=False, color=INK, align=Qt.AlignmentFlag.AlignCenter):
    f = QFont(p.font())
    f.setPixelSize(size)
    f.setBold(bold)
    p.setFont(f)
    p.setPen(QPen(QColor(color)))
    p.drawText(QRectF(x, y, w, h), _iv(align) | _iv(Qt.TextFlag.TextWordWrap), text)


class _Map:
    """Maps maths coordinates (y up) into a QRectF (y down), keeping aspect."""

    def __init__(self, pts, rect, margin=0.1):
        xs = [q[0] for q in pts]
        ys = [q[1] for q in pts]
        self.x0, self.y0 = (min(xs) + max(xs)) / 2, (min(ys) + max(ys)) / 2
        w, h = max(max(xs) - min(xs), 1e-9), max(max(ys) - min(ys), 1e-9)
        self.s = min(rect.width() * (1 - 2 * margin) / w, rect.height() * (1 - 2 * margin) / h)
        self.cx, self.cy = rect.center().x(), rect.center().y()

    def __call__(self, pt):
        return (self.cx + (pt[0] - self.x0) * self.s, self.cy - (pt[1] - self.y0) * self.s)

    def poly(self, pts):
        return [self(q) for q in pts]


def _rot_rect(w, h, deg):
    a = math.radians(deg)
    c, s = math.cos(a), math.sin(a)
    pts = [(-w / 2, -h / 2), (w / 2, -h / 2), (w / 2, h / 2), (-w / 2, h / 2)]
    return [(x * c - y * s, x * s + y * c) for x, y in pts]


# ----------------------------------------------------------------------
# generic "how does this method work" diagram
# ----------------------------------------------------------------------
METHODS = {
    "parallel": ("Parallel", "Cut lines run parallel to the long side of the field. "
                 "Parts are stacked across the field, 1 \u2192 N along the arrow."),
    "perpendicular": ("Perpendicular", "Cut lines run across the long side of the field. "
                      "Parts follow one another along the field, 1 \u2192 N along the arrow."),
    "horizontal": ("Horizontal", "Cut lines run West\u2013East whatever the field shape. "
                   "Part 1 is at the south, the arrow points north."),
    "vertical": ("Vertical", "Cut lines run North\u2013South whatever the field shape. "
                 "Part 1 is at the west, the arrow points east."),
    "free": ("Free angle", "You choose the angle of the cut lines (0\u00b0 = East, counter-clockwise). "
             "Type it or pick it on the map."),
    "reverse": ("Reverse order", "Same cuts, but numbering starts from the opposite side: "
                "Part 1 swaps with Part N."),
    "unequal": ("Unequal parts", "Enter several values, e.g. 1, 1.5, 2: first value = Part 1, "
                "second = Part 2, third = Part 3. Bigger value = bigger part."),
    "fan": ("Matched sides", "Both opposite sides are divided in the same proportions "
            "(default), so cuts may fan out on a trapezoid."),
    "straight": ("Keep parallel", "All cut lines stay parallel to each other, "
                 "so the opposite sides are not matched."),
}


def _method_geometry(method, reverse):
    """(field polygon, sweep angle in degrees, cut-angle for compass or None)."""
    if method == "perpendicular":
        return _rot_rect(2.2, 1.0, 0), 0.0
    if method == "horizontal":
        return _rot_rect(2.2, 1.0, 28), 90.0
    if method == "vertical":
        return _rot_rect(2.2, 1.0, 28), 0.0
    if method == "free":
        return _rot_rect(2.2, 1.0, 0), 145.0     # cuts at 55 deg => sweep direction 145 deg
    return _rot_rect(2.2, 1.0, 0), 90.0                              # parallel


def draw_method_diagram(p, rect, method, n=3, reverse=False, weights=None, show_caption=True,
                        icon=False):
    """Draw a schematic of one splitting method into rect."""
    _setup(p)
    cap_h = 0 if (icon or not show_caption) else 38
    area = QRectF(rect.x(), rect.y(), rect.width(), rect.height() - cap_h)
    if method == "reverse":
        _draw_reverse(p, area, icon)
    elif method == "unequal":
        _draw_unequal(p, area, weights or [1, 1.5, 2], icon)
    elif method in ("fan", "straight"):
        _draw_fan(p, area, method == "fan", icon)
    else:
        field, nu = _method_geometry(method, reverse)
        if reverse:
            nu += 180.0
        a = math.radians(nu)
        nvec = (math.cos(a), math.sin(a))
        weights = weights or [1] * n
        bands = split_bands(field, nvec, weights)
        tr = _Map(field, area, 0.12)
        for k, b in enumerate(bands):
            if len(b) < 3:
                continue
            p.setPen(QPen(QColor("white"), 1.5))
            p.setBrush(QBrush(part_color(k, 190)))
            p.drawPolygon(_polyf(tr.poly(b)))
        p.setPen(QPen(INK, 1.6))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawPolygon(_polyf(tr.poly(field)))
        if not icon:
            for k, b in enumerate(bands):
                if len(b) >= 3:
                    x, y = tr(centroid(b))
                    draw_badge(p, x, y, k + 1, part_color(k))
        # sweep arrow beside the field
        cx, cy = tr((0, 0))
        far = _far(field, nvec)
        half = abs(far[0] * nvec[0] + far[1] * nvec[1]) * tr.s * 0.95
        perp = (-nvec[1], nvec[0])
        fp = max(abs(q[0] * perp[0] + q[1] * perp[1]) for q in field)
        off = fp * tr.s * 0.55               # keep the arrow beside the numbers
        ox, oy = perp[0] * off, -perp[1] * off
        ax = (-nvec[0]) * half
        ay = (nvec[1]) * half                # screen y is flipped
        draw_arrow(p, cx + ax + ox, cy + ay + oy, cx - ax + ox, cy - ay + oy,
                   QColor("#c0392b"), 2.2 if not icon else 1.6, 9 if not icon else 5)
        if method in ("horizontal", "vertical", "free") and not icon:
            draw_arrow(p, area.left() + 10, area.top() + 24, area.left() + 10, area.top() + 8, SOFT, 1.4, 5)
            draw_text(p, area.left() + 14, area.top() + 2, 14, 12, "N", 9, True, SOFT)
            draw_arrow(p, area.left() + 10, area.top() + 24, area.left() + 28, area.top() + 24, SOFT, 1.4, 5)
            draw_text(p, area.left() + 30, area.top() + 17, 14, 12, "E", 9, True, SOFT)
    if not icon and show_caption:
        title, text = METHODS.get(method, ("", ""))
        draw_text(p, rect.x() + 2, rect.bottom() - cap_h + 2, rect.width() - 4, cap_h - 2,
                  title + " \u2013 " + text, 9, False, INK,
                  Qt.AlignmentFlag.AlignLeft)


def _far(poly, n):
    return max(((q[0], q[1]) for q in poly), key=lambda q: abs(q[0] * n[0] + q[1] * n[1]))


def _draw_reverse(p, area, icon):
    half = area.height() / 2
    for row, rev in enumerate((False, True)):
        r = QRectF(area.x(), area.y() + row * half, area.width(), half)
        field = _rot_rect(2.2, 0.8, 0)
        bands = split_bands(field, (1.0, 0.0), [1, 1, 1])
        tr = _Map(field, r, 0.14)
        for k, b in enumerate(bands):
            p.setPen(QPen(QColor("white"), 1.2))
            p.setBrush(QBrush(part_color(k, 190)))
            p.drawPolygon(_polyf(tr.poly(b)))
            if not icon:
                x, y = tr(centroid(b))
                draw_badge(p, x, y, (3 - k) if rev else (k + 1), part_color(2 - k if rev else k), 7.5)
        p.setPen(QPen(INK, 1.4))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawPolygon(_polyf(tr.poly(field)))
        y = r.bottom() - 3
        if rev:
            draw_arrow(p, r.right() - 8, y, r.left() + 8, y, QColor("#c0392b"), 2, 6)
        else:
            draw_arrow(p, r.left() + 8, y, r.right() - 8, y, QColor("#c0392b"), 2, 6)


def _draw_unequal(p, area, weights, icon):
    tot = float(sum(weights))
    x = area.left() + 6
    w_all = area.width() - 12
    top, h = area.top() + area.height() * 0.18, area.height() * 0.42
    for k, w in enumerate(weights):
        ww = w_all * w / tot
        r = QRectF(x, top, ww, h)
        p.setPen(QPen(QColor("white"), 1.5))
        p.setBrush(QBrush(part_color(k, 200)))
        p.drawRect(r)
        if not icon:
            draw_badge(p, r.center().x(), r.center().y(), k + 1, part_color(k))
            draw_text(p, r.x(), r.bottom() + 2, ww, 14, "%s = %g" % (ordinal(k + 1), w), 10, True, INK)
        x += ww
    if not icon:
        draw_text(p, area.left(), area.top() + 2, area.width(), 14,
                  "values: " + ", ".join("%g" % w for w in weights), 10, False, SOFT)
    draw_arrow(p, area.left() + 8, top + h + (22 if not icon else 6), area.right() - 8,
               top + h + (22 if not icon else 6), QColor("#c0392b"), 2, 6)


def _draw_fan(p, area, matched, icon):
    quad = [(-1.0, -0.6), (1.0, -0.6), (1.0, 0.2), (-1.0, 0.6)]   # left side longer than right side
    tr = _Map(quad, area, 0.14)
    p.setBrush(QBrush(QColor(78, 121, 167, 70)))
    p.setPen(QPen(INK, 1.6))
    p.drawPolygon(_polyf(tr.poly(quad)))
    for k, f in enumerate((1 / 3.0, 2 / 3.0)):
        ya, yb = -0.6 + 1.2 * f, -0.6 + 0.8 * f          # same fraction of each side
        if matched:
            a, b = (-1.0, ya), (1.0, yb)                  # cut joins equal fractions -> fans out
        else:
            ym = -0.6 + 1.0 * f
            a, b = (-1.0, ym), (1.0, ym)                  # cuts stay parallel
        p.setPen(QPen(QColor("#c0392b"), 1.8, Qt.PenStyle.DashLine))
        (x1, y1), (x2, y2) = tr(a), tr(b)
        p.drawLine(QPointF(x1, y1), QPointF(x2, y2))
        if not icon:
            p.setPen(QPen(INK, 1.2))
            p.setBrush(QBrush(QColor("white")))
            p.drawEllipse(QPointF(x1, y1), 3, 3)
            p.drawEllipse(QPointF(x2, y2), 3, 3)
            p.setBrush(Qt.BrushStyle.NoBrush)
    if not icon:
        draw_text(p, area.x(), area.bottom() - 13, area.width(), 13,
                  "equal fractions on both sides" if matched else "cuts parallel, sides not matched",
                  9, False, SOFT)


# ----------------------------------------------------------------------
# examples for the other four tools
# ----------------------------------------------------------------------
def draw_example(p, rect, kind):
    """Before -> after schematic for the four geometry tools."""
    _setup(p)
    half = rect.width() / 2
    left = QRectF(rect.x(), rect.y() + 14, half - 10, rect.height() - 18)
    right = QRectF(rect.x() + half + 10, rect.y() + 14, half - 10, rect.height() - 18)
    draw_text(p, left.x(), rect.y(), left.width(), 13, "BEFORE", 9, True, SOFT)
    draw_text(p, right.x(), rect.y(), right.width(), 13, "AFTER", 9, True, SOFT)
    draw_arrow(p, rect.center().x() - 9, rect.center().y() + 6, rect.center().x() + 9, rect.center().y() + 6, INK, 2, 6)
    fn = {"ridge": _ex_ridge, "nodes": _ex_nodes, "topology": _ex_topology}[kind]
    fn(p, left, False)
    fn(p, right, True)


def _field():
    return [(0.0, 0.0), (1.0, 0.0), (1.05, 0.62), (0.55, 0.7), (0.0, 0.58)]


def _ex_ridge(p, r, after):
    poly = _field()
    tr = _Map(poly, r, 0.1)
    ridge1 = [(0.33, 0.0), (0.4, 0.2), (0.28, 0.38), (0.42, 0.55), (0.5, 0.689)]
    ridge2 = [(0.75, 0.0), (0.68, 0.25), (0.9, 0.45), (1.0, 0.628)]
    p.setPen(QPen(INK, 1.6))
    p.setBrush(QBrush(QColor(78, 121, 167, 70)))
    p.drawPolygon(_polyf(tr.poly(poly)))
    if after:
        left = [(0.0, 0.0)] + ridge1 + [(0.0, 0.58)]
        mid = [(0.33, 0.0)] + ridge2 + [(0.55, 0.7)] + ridge1[::-1][:-1]
        right = ridge2[:1] + [(1.0, 0.0), (1.05, 0.62)] + ridge2[::-1][:-1]
        for k, g in enumerate((left, mid, right)):
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QBrush(part_color(k, 150)))
            p.drawPolygon(_polyf(tr.poly(g)))
        p.setPen(QPen(INK, 1.6))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawPolygon(_polyf(tr.poly(poly)))
        for k, c in enumerate(((0.12, 0.3), (0.6, 0.3), (0.92, 0.3))):
            x, y = tr(c)
            draw_badge(p, x, y, k + 1, part_color(k), 8)
    p.setPen(QPen(QColor("#c0392b"), 2.2))
    p.setBrush(Qt.BrushStyle.NoBrush)
    for line in (ridge1, ridge2):
        pts = tr.poly(line)
        for a, b in zip(pts[:-1], pts[1:]):
            p.drawLine(QPointF(*a), QPointF(*b))
    if not after:
        draw_text(p, r.x(), r.bottom() - 12, r.width(), 12, "draw along the ridges", 8, False, QColor("#c0392b"))


def _ex_nodes(p, r, after):
    pts = [(0.0, 0.0), (0.5, 0.0), (1.0, 0.0), (1.0, 0.6), (0.0, 0.6)]
    tr = _Map(pts, r, 0.15)
    p.setPen(QPen(INK, 1.6))
    p.setBrush(QBrush(QColor(78, 121, 167, 70)))
    p.drawPolygon(_polyf(tr.poly(pts)))
    p.setPen(QPen(INK, 1))
    p.setBrush(QBrush(QColor("white")))
    for q in pts:
        x, y = tr(q)
        p.drawEllipse(QPointF(x, y), 3, 3)
    if not after:
        p.setPen(QPen(QColor("#c0392b"), 1.5))
        p.setBrush(QBrush(QColor("#c0392b")))
        for q in ((0.5, 0.0), (0.515, 0.0), (0.53, 0.004), (1.0, 0.0), (1.0, 0.0)):
            x, y = tr(q)
            p.drawEllipse(QPointF(x, y), 2.2, 2.2)
        draw_text(p, r.x(), r.bottom() - 12, r.width(), 12, "duplicate / too-close nodes", 8, False, QColor("#c0392b"))
    else:
        draw_text(p, r.x(), r.bottom() - 12, r.width(), 12, "one clean node each", 8, False, QColor("#2e7d32"))


def _ex_topology(p, r, after):
    A = [(0.0, 0.0), (0.5, 0.0), (0.5, 0.5), (0.5, 1.0), (0.0, 1.0)]
    B = [(0.5, 0.0), (1.0, 0.0), (1.0, 1.0), (0.5, 1.0)]
    if not after:
        A = [(0.0, 0.0), (0.5, 0.0), (0.53, 0.5), (0.5, 1.0), (0.0, 1.0)]   # vertex out of line
        B = [(0.52, 0.0), (1.0, 0.0), (1.0, 1.0), (0.5, 1.0)]
    tr = _Map([(0, 0), (1, 0), (1, 1), (0, 1)], r, 0.12)
    for k, g in enumerate((A, B)):
        p.setPen(QPen(INK, 1.4))
        p.setBrush(QBrush(part_color(k, 110)))
        p.drawPolygon(_polyf(tr.poly(g)))
    p.setPen(QPen(INK, 1))
    p.setBrush(QBrush(QColor("white")))
    for q in A + B:
        x, y = tr(q)
        p.drawEllipse(QPointF(x, y), 2.6, 2.6)
    if not after:
        x, y = tr((0.53, 0.5))
        p.setPen(QPen(QColor("#c0392b"), 2))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawEllipse(QPointF(x, y), 8, 8)
        draw_text(p, r.x(), r.bottom() - 12, r.width(), 12, "gap / overlap at a mismatched node", 8, False, QColor("#c0392b"))
    else:
        draw_text(p, r.x(), r.bottom() - 12, r.width(), 12, "same node on both polygons", 8, False, QColor("#2e7d32"))


class ExampleWidget(QWidget):
    """Before / after schematic used at the top of the tool dialogs."""

    def __init__(self, kind, parent=None):
        super().__init__(parent)
        self.kind = kind
        self.setMinimumSize(300, 120)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.setFixedHeight(130)

    def paintEvent(self, _e):
        p = QPainter(self)
        p.fillRect(self.rect(), QColor("#fbfbf6"))
        draw_example(p, QRectF(self.rect()).adjusted(6, 4, -6, -4), self.kind)
        p.end()


class MethodGuide(QWidget):
    """Large schematic that explains the currently chosen splitting method."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.method = "parallel"
        self.reverse = False
        self.weights = None
        self.setMinimumSize(260, 210)

    def set_method(self, method, reverse=False, weights=None):
        self.method, self.reverse, self.weights = method, reverse, weights
        self.update()

    def paintEvent(self, _e):
        p = QPainter(self)
        p.fillRect(self.rect(), QColor("#fbfbf6"))
        draw_method_diagram(p, QRectF(self.rect()).adjusted(4, 4, -4, -2), self.method,
                            n=3, reverse=self.reverse, weights=self.weights)
        p.end()


def method_icon(method, size=44, reverse=False):
    pm = QPixmap(size, size)
    pm.fill(Qt.GlobalColor.transparent)
    p = QPainter(pm)
    draw_method_diagram(p, QRectF(0, 0, size, size), method, n=3, reverse=reverse,
                        show_caption=False, icon=True)
    p.end()
    return QIcon(pm)


# ----------------------------------------------------------------------
# preview of the real result
# ----------------------------------------------------------------------
def geometry_rings(geom):
    """[[ring, ring, ...], ...] (list of polygons, each a list of point lists)."""
    if geom is None or geom.isNull():
        return []
    polys = geom.asMultiPolygon() if geom.isMultipart() else [geom.asPolygon()]
    return [[[(q.x(), q.y()) for q in ring] for ring in pl] for pl in polys if pl]


class PartsPreview(QWidget):
    """Mini map: the real polygon cut into numbered, coloured parts with an
    arrow showing the numbering direction."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setMinimumSize(300, 230)
        self.parts = []          # list of QgsGeometry
        self.outline = None
        self.nu = None           # sweep direction (rad) or None
        self.cuts = []           # optional list of lines [(x,y),...] (ridge preview)
        self.message = "Select a polygon to see the preview."

    def set_result(self, parts, nu=None, outline=None, lines=None, message=""):
        self.parts, self.nu, self.outline = list(parts or []), nu, outline
        self.cuts = lines or []
        self.message = message
        self.update()

    def clear(self, message=""):
        self.set_result([], message=message)

    def paintEvent(self, _e):
        p = QPainter(self)
        _setup(p)
        p.fillRect(self.rect(), QColor("#fbfbf6"))
        rect = QRectF(self.rect()).adjusted(8, 8, -8, -8)
        shapes = [geometry_rings(g) for g in self.parts]
        base = geometry_rings(self.outline) if self.outline is not None else []
        allpts = [q for sh in (shapes or [base]) for pl in sh for ring in pl[:1] for q in ring]
        allpts += [q for line in self.cuts for q in line]
        if not allpts:
            draw_text(p, rect.x(), rect.y(), rect.width(), rect.height(), self.message, 11, False, SOFT)
            p.end()
            return
        tr = _Map(allpts, rect, 0.06)

        def path_of(polys):
            path = QPainterPath()
            path.setFillRule(Qt.FillRule.OddEvenFill)
            for pl in polys:
                for ring in pl:
                    if len(ring) > 2:
                        path.addPolygon(_polyf(tr.poly(ring)))
            return path

        for k, sh in enumerate(shapes):
            p.setPen(QPen(QColor("white"), 1.2))
            p.setBrush(QBrush(part_color(k, 190)))
            p.drawPath(path_of(sh))
        if not shapes and base:
            p.setPen(QPen(INK, 1.5))
            p.setBrush(QBrush(QColor(78, 121, 167, 60)))
            p.drawPath(path_of(base))
        p.setPen(QPen(INK, 1.4))
        p.setBrush(Qt.BrushStyle.NoBrush)
        for sh in shapes or [base]:
            p.drawPath(path_of(sh))
        if self.cuts:
            p.setPen(QPen(QColor("#c0392b"), 2.0))
            for line in self.cuts:
                pts = tr.poly(line)
                for a, b in zip(pts[:-1], pts[1:]):
                    p.drawLine(QPointF(*a), QPointF(*b))
        for k, g in enumerate(self.parts):
            c = g.pointOnSurface()
            if not c.isNull():
                pt = c.asPoint()
                x, y = tr((pt.x(), pt.y()))
                draw_badge(p, x, y, k + 1, part_color(k), 10)
        if self.nu is not None and len(self.parts) > 1:
            cx, cy = tr((tr.x0, tr.y0))
            ln = min(rect.width(), rect.height()) * 0.42
            dx, dy = math.cos(self.nu), -math.sin(self.nu)
            draw_arrow(p, cx - dx * ln, cy - dy * ln, cx + dx * ln, cy + dy * ln, QColor("#c0392b"), 2.4, 10)
            draw_text(p, rect.x(), rect.bottom() - 12, rect.width(), 12,
                      "numbering follows the red arrow: 1 \u2192 %d" % len(self.parts), 9, False, SOFT)
        p.end()
