# -*- coding: utf-8 -*-
"""Geometry of the Digitize tools (line, circle, shapes, triangle) - pure Python, no QGIS.

Everything works in a local metric frame: x = east, y = north, metres.  Bearings are degrees clockwise from
north (the survey convention).  Rings are returned WITHOUT repeating the first point.
"""
import math


def polar(p, dist, bearing):
    """Point `dist` metres from p in direction `bearing` (degrees clockwise from north)."""
    b = math.radians(bearing)
    return (p[0] + dist * math.sin(b), p[1] + dist * math.cos(b))


def polyline(start, legs):
    """[(length_m, bearing_deg), ...] -> list of points beginning with `start`."""
    pts = [tuple(start)]
    for length, bearing in legs:
        pts.append(polar(pts[-1], length, bearing))
    return pts


def circle_ring(center, radius, n=1440):
    n = max(int(n), 8)
    return [(center[0] + radius * math.cos(2 * math.pi * i / n), center[1] + radius * math.sin(2 * math.pi * i / n))
            for i in range(n)]


def rectangle(origin, length, width, bearing, turn="right"):
    """First corner `origin`, first side `length` along `bearing`, then `width` turning right / left."""
    sign = 90.0 if turn == "right" else -90.0
    a = polar(origin, length, bearing)
    b = polar(a, width, bearing + sign)
    d = polar(origin, width, bearing + sign)
    return [tuple(origin), a, b, d]


def regular_polygon(origin, side, n, bearing, turn="right"):
    """Regular n-gon with side length `side`; first corner `origin`, first side along `bearing`,
    the polygon lies to the right (clockwise walk) or left of that side."""
    n = max(int(n), 3)
    ext = 360.0 / n
    step = ext if turn == "right" else -ext
    pts, b = [tuple(origin)], bearing
    for _ in range(n - 1):
        pts.append(polar(pts[-1], side, b))
        b += step
    return pts


def ring_area(ring):
    s = 0.0
    for i in range(len(ring)):
        x1, y1 = ring[i]
        x2, y2 = ring[(i + 1) % len(ring)]
        s += x1 * y2 - x2 * y1
    return abs(s) / 2.0


def length_of(pts):
    return sum(math.hypot(b[0] - a[0], b[1] - a[1]) for a, b in zip(pts, pts[1:]))


def triangle_apex(a, b, d_a, d_b, side="top"):
    """Third corner C with |AC| = d_a and |BC| = d_b, on the TOP (north side of the base A-B) or the BOTTOM.

    Returns (C, None) or (None, reason).  For a base that points exactly east / west the top side is north;
    for a base that points exactly north / south the 'top' side is east (and 'bottom' is west)."""
    dx, dy = b[0] - a[0], b[1] - a[1]
    base = math.hypot(dx, dy)
    if base < 1e-9:
        return None, "the base line has no length"
    if d_a <= 0 or d_b <= 0:
        return None, "both distances must be larger than zero"
    if d_a + d_b < base - 1e-9:
        return None, "the two distances (%.3f + %.3f) are shorter than the base (%.3f): the sides cannot meet" % (
            d_a, d_b, base)
    if abs(d_a - d_b) > base + 1e-9:
        return None, "one distance is much longer than the other (difference %.3f > base %.3f)" % (
            abs(d_a - d_b), base)
    ux, uy = dx / base, dy / base
    x = (d_a ** 2 - d_b ** 2 + base ** 2) / (2.0 * base)
    h2 = d_a ** 2 - x ** 2
    if h2 < 0:
        h2 = 0.0
    h = math.sqrt(h2)
    nx, ny = -uy, ux                                # left of A -> B
    top_is_left = ny > 1e-9 or (abs(ny) <= 1e-9 and nx > 0)
    left = (side == "top") == top_is_left
    if not left:
        nx, ny = -nx, -ny
    c = (a[0] + ux * x + nx * h, a[1] + uy * x + ny * h)
    if h < 1e-9:
        return c, None                              # flat triangle: the three points are in line
    return c, None


def triangle_angles(a, b, c):
    """Interior angles (A, B, C) in degrees."""
    def ang(p, q, r):
        v1 = (q[0] - p[0], q[1] - p[1])
        v2 = (r[0] - p[0], r[1] - p[1])
        n = math.hypot(*v1) * math.hypot(*v2)
        if n == 0:
            return 0.0
        return math.degrees(math.acos(max(-1.0, min(1.0, (v1[0] * v2[0] + v1[1] * v2[1]) / n))))
    return ang(a, b, c), ang(b, a, c), ang(c, a, b)


# ----------------------------------------------------------------------------------------------
# click-driven (AutoCAD style) constructions
# ----------------------------------------------------------------------------------------------
def circle_3pt(a, b, c):
    """Circle through three points -> (centre, radius), or None when they are in one line."""
    ax, ay = a
    bx, by = b
    cx, cy = c
    d = 2.0 * (ax * (by - cy) + bx * (cy - ay) + cx * (ay - by))
    if abs(d) < 1e-12:
        return None
    ux = ((ax * ax + ay * ay) * (by - cy) + (bx * bx + by * by) * (cy - ay) + (cx * cx + cy * cy) * (ay - by)) / d
    uy = ((ax * ax + ay * ay) * (cx - bx) + (bx * bx + by * by) * (ax - cx) + (cx * cx + cy * cy) * (bx - ax)) / d
    return (ux, uy), math.hypot(ax - ux, ay - uy)


def circle_2pt(a, b):
    """Circle with the diameter a-b -> (centre, radius)."""
    return ((a[0] + b[0]) / 2.0, (a[1] + b[1]) / 2.0), math.hypot(b[0] - a[0], b[1] - a[1]) / 2.0


def rect_corners(a, c):
    """Axis-aligned rectangle with opposite corners a and c (AutoCAD RECTANG)."""
    return [(a[0], a[1]), (c[0], a[1]), (c[0], c[1]), (a[0], c[1])]


def rect_rotated(a, b, c):
    """Rectangle on the base a-b whose width reaches the point c (signed: c on either side of the base)."""
    dx, dy = b[0] - a[0], b[1] - a[1]
    L = math.hypot(dx, dy)
    if L < 1e-12:
        return None
    nx, ny = -dy / L, dx / L
    w = (c[0] - a[0]) * nx + (c[1] - a[1]) * ny
    return [tuple(a), tuple(b), (b[0] + nx * w, b[1] + ny * w), (a[0] + nx * w, a[1] + ny * w)]


def polygon_from_centre(centre, corner, n):
    """Regular n-gon with the given centre and one corner at `corner` (AutoCAD POLYGON, inscribed)."""
    n = max(int(n), 3)
    r = math.hypot(corner[0] - centre[0], corner[1] - centre[1])
    if r < 1e-12:
        return None
    a0 = math.atan2(corner[1] - centre[1], corner[0] - centre[0])
    return [(centre[0] + r * math.cos(a0 + 2 * math.pi * i / n), centre[1] + r * math.sin(a0 + 2 * math.pi * i / n))
            for i in range(n)]


# ----------------------------------------------------------------------------------------------
# typed on the map
# ----------------------------------------------------------------------------------------------
import re as _re


def parse_values(text):
    """'12.5' -> [12.5];  '12.5 45', '12.5,45', '12.5<45', '30x20' -> two numbers.  Bad text -> []."""
    if text is None:
        return []
    parts = [t for t in _re.split(r"[\s,;<@xX*/]+", str(text).strip()) if t]
    out = []
    for t in parts:
        try:
            out.append(float(t))
        except ValueError:
            return []
    return out


def on_circle(centre, radius, toward):
    """The point at `radius` from `centre` in the direction of `toward` (None when toward = centre)."""
    dx, dy = toward[0] - centre[0], toward[1] - centre[1]
    d = math.hypot(dx, dy)
    if d < 1e-12:
        return None
    return (centre[0] + dx / d * radius, centre[1] + dy / d * radius)


def corner_toward(origin, length, width, toward):
    """Opposite corner of an axis-aligned length x width rectangle that starts at `origin` and extends toward
    the quadrant `toward` lies in (east/west by `length`, north/south by `width`)."""
    sx = -1.0 if toward[0] < origin[0] else 1.0
    sy = -1.0 if toward[1] < origin[1] else 1.0
    return (origin[0] + sx * length, origin[1] + sy * width)


def side_of_base(a, b, c):
    """+1 when c lies to the LEFT of the base a -> b, -1 on the right, 0 on the line."""
    v = (b[0] - a[0]) * (c[1] - a[1]) - (b[1] - a[1]) * (c[0] - a[0])
    return 1 if v > 1e-12 else (-1 if v < -1e-12 else 0)


def triangle_side_name(a, b, c):
    """'top' / 'bottom' (as triangle_apex names them) for the side of the base a -> b that c is on."""
    s = side_of_base(a, b, c)
    if s == 0:
        return None
    dx, dy = b[0] - a[0], b[1] - a[1]
    nx, ny = -dy, dx                                # left normal
    top_is_left = ny > 1e-9 or (abs(ny) <= 1e-9 and nx > 0)
    return "top" if (s > 0) == top_is_left else "bottom"
