# -*- coding: utf-8 -*-
"""Move / mirror / offset of ridge lines (pure Python, no QGIS imports).

A line is a list of (x, y) tuples.  A *closed* line repeats its first point at
the end.  All functions return new lists; the input is never changed.
"""
import math

CLOSE_EPS = 1e-9


def is_closed(pts, tol=CLOSE_EPS):
    return (len(pts) >= 4 and math.hypot(pts[0][0] - pts[-1][0], pts[0][1] - pts[-1][1]) <= tol)


def close_line(pts):
    """Repeat the first point at the end (needs 3+ distinct points)."""
    pts = [tuple(p) for p in pts]
    if len(pts) >= 3 and not is_closed(pts):
        pts.append(pts[0])
    return pts


def move_line(pts, dx, dy):
    return [(x + dx, y + dy) for x, y in pts]


def mirror_point(p, a, b):
    """Reflect p in the line through a and b."""
    dx, dy = b[0] - a[0], b[1] - a[1]
    l2 = dx * dx + dy * dy
    if l2 == 0:
        raise ValueError("The mirror axis needs two different points.")
    t = ((p[0] - a[0]) * dx + (p[1] - a[1]) * dy) / l2
    fx, fy = a[0] + t * dx, a[1] + t * dy
    return (2 * fx - p[0], 2 * fy - p[1])


def mirror_line(pts, a, b):
    return [mirror_point(p, a, b) for p in pts]


def _dedupe(pts):
    out = []
    for p in pts:
        if not out or math.hypot(p[0] - out[-1][0], p[1] - out[-1][1]) > 0:
            out.append((p[0], p[1]))
    return out


def signed_side(p, a, b):
    """> 0 when p is left of the directed line a->b."""
    return (b[0] - a[0]) * (p[1] - a[1]) - (b[1] - a[1]) * (p[0] - a[0])


def distance_to_line(p, pts):
    """(distance, signed distance: + left of travel direction) from p to a polyline."""
    best = None
    for a, b in zip(pts[:-1], pts[1:]):
        dx, dy = b[0] - a[0], b[1] - a[1]
        l2 = dx * dx + dy * dy
        if l2 == 0:
            continue
        t = max(0.0, min(1.0, ((p[0] - a[0]) * dx + (p[1] - a[1]) * dy) / l2))
        d = math.hypot(p[0] - (a[0] + t * dx), p[1] - (a[1] + t * dy))
        if best is None or d < best[0]:
            s = signed_side(p, a, b)
            best = (d, d if s >= 0 else -d)
    return best if best else (0.0, 0.0)


def offset_line(pts, distance, miter_limit=4.0):
    """Parallel copy at `distance` (positive = left of the travel direction,
    negative = right).  Corners are mitred (cut off at miter_limit * |distance|).
    Closed lines give a closed line."""
    pts = _dedupe(pts)
    closed = len(pts) > 3 and pts[0] == pts[-1]
    if closed:
        pts = pts[:-1]
    n = len(pts)
    if n < 2 or distance == 0:
        return close_line(pts) if closed else list(pts)
    segs = []                                   # offset segments (p, q, unit direction)
    rng = range(n) if closed else range(n - 1)
    for i in rng:
        a, b = pts[i], pts[(i + 1) % n]
        dx, dy = b[0] - a[0], b[1] - a[1]
        ln = math.hypot(dx, dy)
        ux, uy = dx / ln, dy / ln
        nx, ny = -uy * distance, ux * distance           # left normal * distance
        segs.append(((a[0] + nx, a[1] + ny), (b[0] + nx, b[1] + ny), (ux, uy)))
    out = []
    if not closed:
        out.append(segs[0][0])
    m = len(segs)
    joints = range(m) if closed else range(1, m)
    for i in joints:
        s0, s1 = segs[i - 1], segs[i]
        p, u = s0[0], s0[2]
        q, v = s1[0], s1[2]
        cr = u[0] * v[1] - u[1] * v[0]
        corner = pts[i % n]
        if abs(cr) < 1e-12:                               # straight on (or a U-turn)
            out.append(s1[0])
            continue
        wx, wy = q[0] - p[0], q[1] - p[1]
        s = (wx * v[1] - wy * v[0]) / cr
        x, y = p[0] + s * u[0], p[1] + s * u[1]
        if math.hypot(x - corner[0], y - corner[1]) > miter_limit * abs(distance):
            out.append(s0[1])                              # bevel instead of a long spike
            out.append(s1[0])
        else:
            out.append((x, y))
    if closed:
        out.append(out[0])
    else:
        out.append(segs[-1][1])
    return out


def offset_through_point(pts, p):
    """Offset line that passes through p (side and distance taken from p)."""
    d, sd = distance_to_line(p, pts)
    return offset_line(pts, sd) if d > 0 else list(pts), sd


def nearest_line(lines, p, max_dist=None):
    """Index of the line closest to p (None when nothing within max_dist)."""
    best = None
    for i, ln in enumerate(lines):
        if len(ln) < 2:
            continue
        d = distance_to_line(p, ln)[0]
        if best is None or d < best[0]:
            best = (d, i)
    if best is None or (max_dist is not None and best[0] > max_dist):
        return None
    return best[1]
