# -*- coding: utf-8 -*-
"""Split polygons along freehand / multi-bend lines (field ridges).  No GUI code."""
import math

from qgis.core import QgsGeometry, QgsPointXY

from . import ridge_guard as rg
from .ringmath import nearest_on_ring, ray_ring_hits
from .splitter_core import (SplitError, _clean, _is_polygon, _is_success, orientation_angle,
                            verify_tiling, ground_scale)


def _dedupe_line(pts, tol=0.0):
    out = []
    for p in pts:
        if not out or math.hypot(p[0] - out[-1][0], p[1] - out[-1][1]) > tol:
            out.append((p[0], p[1]))
    return out


def _rings_of(geom):
    polys = geom.asMultiPolygon() if geom.isMultipart() else [geom.asPolygon()]
    rings = []
    for pl in polys:
        for ring in pl:
            r = [(q.x(), q.y()) for q in ring]
            if len(r) > 1 and r[0] == r[-1]:
                r.pop()
            if len(r) >= 3:
                rings.append(r)
    return rings


def _inside(geom, pt):
    return geom.contains(QgsGeometry.fromPointXY(QgsPointXY(pt[0], pt[1])))


def prepare_line(line, piece, max_extend, overshoot, stub_tol=None):
    """Extend free line ends that lie inside `piece` up to its boundary.

    * A free end that only pokes a short way (<= stub_tol, default max_extend) into `piece` after crossing
      its boundary is a stub - the line was meant for the neighbour - and is left alone, so no hairline
      polygon is cut from `piece`.
    * Otherwise the end is prolonged along its last segment when that meets the boundary at a fair angle,
      else joined to the nearest boundary point (this avoids long thin slivers).
    Returns (points, notes)."""
    pts = _dedupe_line(line)
    notes = []
    if len(pts) < 2:
        return pts, notes
    if stub_tol is None:
        stub_tol = max_extend
    rings = None
    for at_start in (True, False):
        end = pts[0] if at_start else pts[-1]
        prev = pts[1] if at_start else pts[-2]
        if not _inside(piece, end):
            continue
        if rings is None:
            rings = _rings_of(piece)
        run, crosses = rg.inner_run(pts, at_start, rings)
        if rg.is_stub(run, crosses, stub_tol):
            continue                                  # only pokes into this polygon - not meant for it
        dx, dy = end[0] - prev[0], end[1] - prev[1]
        ln = math.hypot(dx, dy)
        if ln == 0:
            continue
        d = (dx / ln, dy / ln)
        ray_t, ray_q = None, None
        for r in rings:
            hits = ray_ring_hits(end, d, r)
            if hits and (ray_t is None or hits[0][0] < ray_t):
                ray_t, ray_q = hits[0]
        near = None
        for r in rings:
            c = nearest_on_ring(end, r)
            if near is None or c[0] < near[0]:
                near = c
        how = rg.choose_extension(ray_t, near[0] if near is not None else None, max_extend)
        if how == "ray":
            target = ray_q
        elif how == "near":
            target = near[1]
            nd = max(near[0], 1e-300)
            d = ((target[0] - end[0]) / nd, (target[1] - end[1]) / nd)
        else:
            notes.append("a line end inside the polygon is farther than %.3g from the boundary "
                         "and was left as it is" % max_extend)
            continue
        ext = (target[0] + d[0] * overshoot, target[1] + d[1] * overshoot)
        if at_start:
            pts.insert(0, ext)
        else:
            pts.append(ext)
    return pts, notes


def polygon_needs_cut(layer, geom, lines, max_extend_m):
    """False when the ridge line(s) only touch `geom` or poke a short stub into it (so this polygon is a
    neighbour that must be left alone); True when at least one line really meets it."""
    if geom is None or geom.isNull():
        return False
    k = ground_scale(layer, geom)
    tol = max_extend_m / math.sqrt(k) if max_extend_m > 0 else 0.0
    bb = geom.boundingBox()
    eps = max(bb.width(), bb.height()) * 1e-9
    rings = None
    for line in lines:
        pts = _dedupe_line(line)
        if len(pts) < 2:
            continue
        lg = QgsGeometry.fromPolylineXY([QgsPointXY(x, y) for x, y in pts])
        if not lg.intersects(geom):
            continue
        inter = lg.intersection(geom)
        length = 0.0 if inter is None or inter.isNull() else inter.length()
        if length <= eps:
            continue                                   # touches the boundary only
        if rings is None:
            rings = _rings_of(geom)
        stubby = False
        for at_start in (True, False):
            end = pts[0] if at_start else pts[-1]
            if _inside(geom, end):
                run, crosses = rg.inner_run(pts, at_start, rings)
                if rg.is_stub(run, crosses, tol) and length <= tol + eps:
                    stubby = True
        if not stubby:
            return True
    return False


def _touches_boundary(work, pts):
    """True when the open line reaches the polygon boundary (so it cuts by itself)."""
    line = QgsGeometry.fromPolylineXY([QgsPointXY(x, y) for x, y in pts])
    for r in _rings_of(work):
        ring = QgsGeometry.fromPolylineXY([QgsPointXY(x, y) for x, y in r + [r[0]]])
        if line.intersects(ring):
            return True
    return False


def order_pieces(work, pieces):
    """Number the pieces in reading order along the long axis of the polygon."""
    ang = orientation_angle(work)
    c, s = math.cos(ang), math.sin(ang)

    def key(g):
        pt = g.pointOnSurface().asPoint()
        return (round(pt.x() * c + pt.y() * s, 9), -(-pt.x() * s + pt.y() * c))
    return sorted(pieces, key=key)


def _loop_polygon(pts):
    """Polygon geometry of a closed line (None when it is degenerate)."""
    ring = [QgsPointXY(x, y) for x, y in pts]
    if len(ring) < 4:
        return None
    g = QgsGeometry.fromPolygonXY([ring])
    if not g.isGeosValid():
        g = _clean(g)
    return None if g.isNull() or g.area() <= 0 else g


def _as_parts(g):
    """Single-part polygons of g (a multipart result becomes several pieces)."""
    if g is None or g.isNull():
        return []
    if g.isMultipart():
        return [p for p in g.asGeometryCollection() if not p.isNull() and p.area() > 0]
    return [g] if g.area() > 0 else []


def cut_with_loop(pieces, loop):
    """Cut a closed loop out of every piece it overlaps: the part inside the
    loop becomes its own piece, the rest stays (with a hole when the loop lies
    completely inside).  Returns (new_pieces, cut_any)."""
    new, cut_any = [], False
    for piece in pieces:
        if not piece.intersects(loop):
            new.append(piece)
            continue
        inner = _clean(piece.intersection(loop))
        outer = _clean(piece.difference(loop))
        if (inner.isNull() or inner.area() <= 0 or outer.isNull()
                or outer.area() <= piece.area() * 1e-12):
            new.append(piece)                 # loop covers the whole piece / touches only
            continue
        cut_any = True
        new.extend(_as_parts(outer))
        new.extend(_as_parts(inner))
    return new, cut_any


def ridge_preview(layer, geom, lines, max_extend, auto_close=False, close_tol=0.0, merge_tiny=True):
    """Cut `geom` with every line (list of (x, y) in layer CRS) and return
    dict(work, pieces, warnings).  Nothing is edited.  Raises SplitError.

    A line whose last point equals its first (or lies within close_tol of it)
    is a closed loop and cuts out an inner polygon - it does not have to touch
    the boundary.  With auto_close an open line that has no other way to cut
    the polygon is joined end to start and treated the same way."""
    if geom is None or geom.isNull() or not _is_polygon(geom):
        raise SplitError("Not a polygon.")
    work = _clean(geom)
    if work.isNull() or work.area() <= 0:
        raise SplitError("Empty or unrepairable geometry.")
    bb = work.boundingBox()
    diag = math.hypot(bb.width(), bb.height())
    overshoot = max(diag * 1e-5, 1e-9)
    k = ground_scale(layer, work)
    max_ext = max_extend / math.sqrt(k) if max_extend > 0 else 0.0

    pieces = [QgsGeometry(work)]
    warnings = []
    for li, line in enumerate(lines, start=1):
        pts = _dedupe_line(line)
        if len(pts) < 2:
            continue
        ends = math.hypot(pts[0][0] - pts[-1][0], pts[0][1] - pts[-1][1])
        loop_like = len(pts) >= 4 and ends <= max(close_tol, 1e-12)
        if loop_like or (auto_close and len(pts) >= 3 and not _touches_boundary(work, pts)):
            ring = list(pts) if loop_like else list(pts) + [pts[0]]
            ring[-1] = ring[0]
            loop = _loop_polygon(ring)
            if loop is None:
                warnings.append("Line %d is a closed shape without an area and was skipped." % li)
                continue
            pieces, cut_any = cut_with_loop(pieces, loop)
            if not cut_any:
                warnings.append("Line %d (closed shape) is not inside the polygon." % li)
            continue
        if not QgsGeometry.fromPolylineXY([QgsPointXY(x, y) for x, y in pts]).isSimple():
            warnings.append("Line %d crosses itself and was skipped (redraw it without a loop)." % li)
            continue
        new, cut_any = [], False
        for piece in pieces:
            seg, notes = prepare_line(pts, piece, max_ext, overshoot, max_ext)
            for n in notes:
                if n not in warnings:
                    warnings.append("Line %d: %s." % (li, n))
            g = QgsGeometry(piece)
            res = g.splitGeometry([QgsPointXY(x, y) for x, y in seg], False)
            if _is_success(res[0]) and res[1]:
                new.append(g)
                new.extend(res[1])
                cut_any = True
            else:
                new.append(piece)
        pieces = new
        if not cut_any:
            warnings.append("Line %d did not cut the polygon: it must cross it or end close to "
                            "its boundary (or another ridge)." % li)

    pieces = [_clean(g) for g in pieces]
    pieces = [g for g in pieces if not g.isNull() and g.area() > 0]
    if len(pieces) > 1 and merge_tiny:
        pieces, merged = merge_slivers(pieces, k)
        if merged:
            warnings.append("%d tiny piece(s) (under %.4f acre or hair-thin) were joined to the neighbouring "
                            "part - the ridge line ended almost on the boundary." % (merged, rg.SLIVER_ACRE))
    if len(pieces) > 1:
        if not verify_tiling(work, pieces):
            raise SplitError("The pieces do not tile the polygon exactly (gap/overlap); nothing changed.")
        pieces = order_pieces(work, pieces)
    return {"work": work, "pieces": pieces, "warnings": warnings}


def merge_slivers(pieces, k):
    """Join every sliver (0.000-acre or hair-thin piece) to the part it shares the longest edge with.
    k = square metres per layer-unit squared.  Returns (pieces, number_merged)."""
    pieces = list(pieces)
    f = math.sqrt(k)
    merged = 0
    again = True
    while again and len(pieces) > 1:
        again = False
        for i, g in enumerate(pieces):
            if not rg.is_sliver(g.area() * k, g.length() * f):
                continue
            shared = []
            for j, h in enumerate(pieces):
                ln = 0.0
                if j != i and g.intersects(h):
                    try:
                        ln = g.intersection(h).length()
                    except Exception:
                        ln = 0.0
                shared.append(ln)
            j = rg.best_neighbour(shared)
            if j is None:
                continue
            union = _clean(QgsGeometry.unaryUnion([pieces[j], g]))
            if union.isNull() or union.area() <= 0 or len(_as_parts(union)) != 1:
                continue
            pieces[j] = _as_parts(union)[0]
            del pieces[i]
            merged += 1
            again = True
            break
    return pieces, merged
