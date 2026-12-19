# -*- coding: utf-8 -*-
"""Make a new polygon and the polygons next to it share the SAME vertices (pure Python, no QGIS imports).

Along a common boundary every corner of one polygon must also be a vertex of the other, otherwise Bhunaksha / topology
checks report mismatched or missing nodes.  share_vertices()
  1. moves a vertex of the NEW polygon that is within `tol` of a neighbour's vertex onto that vertex, and adds every
     neighbour vertex that lies on an edge of the new polygon to the new polygon;
  2. adds every vertex of the new polygon that lies on an edge of a neighbour to that neighbour.
Existing neighbours are never moved, only given extra vertices.

Polygons are  [polygon, ...]   polygon = [ring, ...]   ring = closed list of (x, y)   (first point == last point).
"""
import math

SAME = 1e-12


def _closest(p, a, b):
    dx, dy = b[0] - a[0], b[1] - a[1]
    L2 = dx * dx + dy * dy
    if L2 <= 0:
        return math.hypot(p[0] - a[0], p[1] - a[1])
    t = ((p[0] - a[0]) * dx + (p[1] - a[1]) * dy) / L2
    t = 0.0 if t < 0 else (1.0 if t > 1 else t)
    return math.hypot(p[0] - (a[0] + t * dx), p[1] - (a[1] + t * dy))


def _vertices(polys):
    seen, out = set(), []
    for poly in polys:
        for ring in poly:
            for p in ring[:-1]:
                if p not in seen:
                    seen.add(p)
                    out.append(p)
    return out


def _bbox(pts):
    xs = [p[0] for p in pts]
    ys = [p[1] for p in pts]
    return min(xs), min(ys), max(xs), max(ys)


def _near_box(pts, box, tol):
    x0, y0, x1, y1 = box
    return [p for p in pts if x0 - tol <= p[0] <= x1 + tol and y0 - tol <= p[1] <= y1 + tol]


def _add_points(ring, points, tol, move_existing):
    """Insert each point that lies within tol of a ring edge as a vertex of the ring.  A point that is within tol of an
    existing vertex moves that vertex onto it (move_existing) or is ignored.  Returns True if the ring changed."""
    changed = False
    for p in points:
        best = None
        for k in range(len(ring) - 1):
            a, b = ring[k], ring[k + 1]
            if (min(a[0], b[0]) - tol > p[0] or max(a[0], b[0]) + tol < p[0]
                    or min(a[1], b[1]) - tol > p[1] or max(a[1], b[1]) + tol < p[1]):
                continue
            d = _closest(p, a, b)
            if d <= tol and (best is None or d < best[0]):
                best = (d, k)
        if best is None:
            continue
        k = best[1]
        a, b = ring[k], ring[k + 1]
        da, db = math.hypot(p[0] - a[0], p[1] - a[1]), math.hypot(p[0] - b[0], p[1] - b[1])
        near = min(da, db)
        if near <= SAME:
            continue                                      # already a vertex
        if near <= tol:
            if move_existing:
                idx = k if da <= db else k + 1
                ring[idx] = p
                if idx == 0 or idx == len(ring) - 1:      # keep the ring closed
                    ring[0] = ring[-1] = p
                changed = True
            continue
        ring.insert(k + 1, p)
        changed = True
    return changed


def share_vertices(new_polys, neighbours, tol):
    """new_polys: polygons of the new feature (changed in place).  neighbours: {key: polygons} (changed in place).
    Returns the set of neighbour keys that received extra vertices."""
    tol = max(tol, 1e-9)
    new_box = _bbox(_vertices(new_polys))
    for polys in neighbours.values():                                   # 1. new polygon takes the neighbours' vertices
        pts = _near_box(_vertices(polys), new_box, tol)
        for poly in new_polys:
            for ring in poly:
                _add_points(ring, pts, tol, True)
    changed = set()
    new_pts = _vertices(new_polys)
    for key, polys in neighbours.items():                               # 2. neighbours take the new polygon's vertices
        v = _vertices(polys)
        if not v:
            continue
        pts = _near_box(new_pts, _bbox(v), tol)
        for poly in polys:
            for ring in poly:
                if _add_points(ring, pts, tol, False):
                    changed.add(key)
    return changed
