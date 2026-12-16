# -*- coding: utf-8 -*-
"""Fix small gaps / overlaps and mismatched vertices between adjacent polygons.

Works on the selected polygons *and every polygon touching them*, so the
shared boundaries stay identical on both sides.  No GUI code.
"""
import logging
from qgis.core import (Qgis, QgsFeatureRequest, QgsGeometry, QgsSpatialIndex, QgsWkbTypes)

from .node_cleaner import build_geometry, polygons_xy
from .ringmath import cluster_points
from .splitter_core import _is_polygon, _polygons_only, insert_missing_vertices, vertices_of


class TopoOptions:
    def __init__(self):
        self.tol = 0.0001              # layer units: snapping tolerance; gaps narrower than 2*tol are closed
        self.max_area = 1.0          # layer units^2: gaps / overlaps bigger than this are only reported
        self.snap = True             # merge nodes of different polygons closer than tol
        self.insert = True           # add missing nodes along shared boundaries
        self.fix_overlaps = True
        self.fix_gaps = True
        self.overlap_policy = "first"   # which polygon keeps an overlap: first | larger | smaller
        self.gap_width = None        # layer units: gaps narrower than this are closed (None = 2 * tol)
        self.fill_holes = True       # also fill enclosed holes up to max_area (not a polygon's own hole)


def _buffer(g, d):
    """Mitre-join buffer (keeps corners sharp) with fallbacks for older/newer QGIS."""
    try:
        return g.buffer(d, 4, Qgis.EndCapStyle.Flat, Qgis.JoinStyle.Miter, 5.0)
    except Exception as _exc:
        logging.getLogger(__name__).debug("%s", _exc)
    try:
        return g.buffer(d, 4, 2, 2, 5.0)
    except Exception:
        return g.buffer(d, 4)


def _parts(g):
    """Single polygons contained in a (multi)polygon / collection."""
    if g is None or g.isNull():
        return []
    if _is_polygon(g):
        if g.isMultipart():
            return [QgsGeometry.fromPolygonXY(pl) for pl in g.asMultiPolygon()]
        return [g]
    out = []
    for p in g.asGeometryCollection():
        out.extend(_parts(p) if _is_polygon(p) else [])
    return out


def _valid_polygonal(g):
    if g is None or g.isNull():
        return QgsGeometry()
    if not g.isGeosValid():
        g = g.makeValid()
    return _polygons_only(g)


def _perimeter(g):
    try:
        return g.constGet().perimeter()
    except Exception:
        return 0.0


def _vertex_set(g):
    return {(v.x(), v.y()) for v in vertices_of(g)}


def union_holes(union):
    """Enclosed holes of a (multi)polygon as polygon geometries."""
    out = []
    if union is None or union.isNull():
        return out
    for rings in polygons_xy(union):
        for r in rings[1:]:
            if len(r) >= 3:
                out.append(build_geometry([[r]], False))
    return out


def is_own_hole(geoms, gap):
    """True when `gap` is exactly an interior ring (intentional hole) of one of `geoms`."""
    ar = gap.area()
    if ar <= 0:
        return False
    pt = gap.pointOnSurface()
    for g in geoms:
        for rings in polygons_xy(g):
            for r in rings[1:]:
                h = build_geometry([[r]], False)
                if abs(h.area() - ar) <= ar * 1e-6 + 1e-12 and not pt.isNull() and h.contains(pt):
                    return True
    return False


def analyse(layer, fids, opts, overrides=None):
    """Compute the corrected geometries without editing the layer.

    overrides {fid: QgsGeometry} replaces the stored geometry of those features
    (used to run this step on top of an earlier, not yet written step)."""
    tol = opts.tol
    overrides = overrides or {}
    stats = {"snapped": 0, "inserted": 0, "overlaps": 0, "overlap_area": 0.0, "gaps": 0,
             "gap_area": 0.0, "skipped_large": 0, "features": 0, "checked": 0}
    out = {"changes": {}, "overlaps": [], "gaps": [], "inserted": [], "snapped": [], "stats": stats,
           "skipped": {}}
    fids = set(fids)
    if not fids:
        return out

    # ---- working set: selection + everything touching it ------------------
    bb = None
    for fid in fids:
        f = layer.getFeature(fid)
        if f.hasGeometry():
            g = f.geometry().boundingBox()
            if bb is None:
                bb = g
            else:
                bb.combineExtentWith(g)
    if bb is None:
        return out
    bb.grow(tol * 4)
    orig, feats = {}, {}
    for f in layer.getFeatures(QgsFeatureRequest().setFilterRect(bb)):
        src = overrides.get(f.id())
        if src is None and f.hasGeometry():
            src = f.geometry()
        if src is not None and not src.isNull() and _is_polygon(src):
            g = _valid_polygonal(QgsGeometry(src))
            if not g.isNull():
                orig[f.id()] = QgsGeometry(src)
                feats[f.id()] = f
    cur = {fid: _valid_polygonal(QgsGeometry(g)) for fid, g in orig.items()}
    stats["checked"] = len(cur)
    index = QgsSpatialIndex()
    for f in feats.values():
        index.addFeature(f)

    def neighbours(fid, g=None):
        r = (g or cur[fid]).boundingBox()
        r.grow(tol * 2)
        return [n for n in index.intersects(r) if n != fid and n in cur]

    # ---- 1. snap nodes of different polygons together -----------------------
    if opts.snap:
        pts, own = [], []
        polys = {fid: polygons_xy(g) for fid, g in cur.items()}
        for fid in sorted(polys):
            for pi, rings in enumerate(polys[fid]):
                for ri, r in enumerate(rings):
                    for vi, p in enumerate(r):
                        pts.append(p)
                        own.append((fid, pi, ri, vi))
        moved = {}
        for cl in cluster_points(pts, tol, lambda i, j: own[i][0] != own[j][0]):
            rep = pts[min(cl, key=lambda i: own[i])]
            for i in cl:
                if pts[i] != rep:
                    moved[i] = rep
        if moved:
            new_polys = {fid: [[list(r) for r in rings] for rings in pl] for fid, pl in polys.items()}
            touched = set()
            for i, rep in moved.items():
                fid, pi, ri, vi = own[i]
                new_polys[fid][pi][ri][vi] = rep
                touched.add(fid)
            for fid in touched:
                rings_ok = [[r for r in rings if len(set(r)) >= 3] for rings in new_polys[fid]]
                rings_ok = [r for r in rings_ok if r]
                if not rings_ok:
                    continue
                g = _valid_polygonal(build_geometry(rings_ok, cur[fid].isMultipart()))
                if g.isNull() or abs(g.area() - cur[fid].area()) > _perimeter(cur[fid]) * tol * 2 + 1e-9:
                    continue          # snapping would distort this polygon: leave it
                cur[fid] = g
                stats["snapped"] += sum(1 for i in moved if own[i][0] == fid)
                out["snapped"].extend((pts[i], moved[i]) for i in moved if own[i][0] == fid)

    # ---- helper: make shared boundaries carry the same nodes ---------------------
    def harmonise():
        added = 0
        snapshot = {fid: vertices_of(g) for fid, g in cur.items()}
        for fid in sorted(cur):
            g = cur[fid]
            pts = [v for n in neighbours(fid) for v in snapshot[n]]
            if not pts:
                continue
            new, changed = insert_missing_vertices(g, pts, tol)
            if not changed or not new.isGeosValid():
                continue
            if abs(new.area() - g.area()) > _perimeter(g) * tol + 1e-9:
                continue
            before = _vertex_set(g)
            fresh = [p for p in _vertex_set(new) if p not in before]
            out["inserted"].extend(fresh)
            added += len(fresh)
            cur[fid] = new
        return added

    if opts.insert:
        stats["inserted"] += harmonise()

    # ---- 2. overlaps ----------------------------------------------------------------
    min_area = max(tol * tol * 0.01, 1e-12)
    if opts.fix_overlaps:
        for a in sorted(cur):
            for b in sorted(neighbours(a)):
                if b <= a:
                    continue
                ga, gb = cur[a], cur[b]
                if not ga.intersects(gb):
                    continue
                inter = ga.intersection(gb)
                for part in _parts(_polygons_only(inter) if not inter.isNull() else QgsGeometry()):
                    ar = part.area()
                    if ar <= min_area:
                        continue
                    if ar > opts.max_area:
                        stats["skipped_large"] += 1
                        continue
                    if opts.overlap_policy == "larger":
                        loser = b if ga.area() >= gb.area() else a
                    elif opts.overlap_policy == "smaller":
                        loser = a if ga.area() >= gb.area() else b
                    else:
                        loser = b
                    cut = _valid_polygonal(cur[loser].difference(part))
                    if cut.isNull() or abs((cur[loser].area() - cut.area()) - ar) > ar * 1e-3 + 1e-9:
                        continue
                    cur[loser] = cut
                    out["overlaps"].append(part)
                    stats["overlaps"] += 1
                    stats["overlap_area"] += ar
                    ga, gb = cur[a], cur[b]

    # ---- 3. gaps ----------------------------------------------------------------------
    if opts.fix_gaps and len(cur) > 1:
        union = QgsGeometry.unaryUnion(list(cur.values()))
        if union is not None and not union.isNull():
            half = (opts.gap_width / 2.0) if opts.gap_width else tol
            closed = _buffer(_buffer(union, half), -half)
            gap_geom = closed.difference(union) if closed is not None and not closed.isNull() else None
            cand = _parts(_polygons_only(gap_geom) if gap_geom is not None and not gap_geom.isNull()
                          else QgsGeometry())
            if opts.fill_holes:
                cand = cand + union_holes(union)
                if len(cand) > 1:
                    merged = QgsGeometry.unaryUnion(cand)
                    cand = _parts(_polygons_only(merged))
            for gp in cand:
                ar = gp.area()
                if ar <= min_area:
                    continue
                if ar > opts.max_area:
                    stats["skipped_large"] += 1
                    continue
                probe = gp.boundingBox()
                probe.grow(tol * 3)
                best, best_c = None, 0.0
                for n in index.intersects(probe):
                    if n not in cur:
                        continue
                    c = _buffer(cur[n], tol).intersection(gp).area()
                    if c > best_c:
                        best, best_c = n, c
                if best is None:
                    continue
                if is_own_hole([cur[n] for n in index.intersects(probe) if n in cur], gp):
                    continue          # an intentional hole of one polygon, not a gap between polygons
                filled = _valid_polygonal(cur[best].combine(gp))
                if filled.isNull() or len(_parts(filled)) > len(_parts(cur[best])):
                    continue          # would create a detached piece
                cur[best] = filled
                out["gaps"].append(gp)
                stats["gaps"] += 1
                stats["gap_area"] += ar

    # ---- 4. final harmonisation --------------------------------------------------------
    if opts.insert and (stats["overlaps"] or stats["gaps"]):
        stats["inserted"] += harmonise()

    # ---- collect what really changed -------------------------------------------------------
    for fid, g in cur.items():
        if g.isNull() or not g.isGeosValid():
            out["skipped"][fid] = "result would be invalid"
            continue
        if g.asWkb() != _valid_polygonal(QgsGeometry(orig[fid])).asWkb():
            out["changes"][fid] = g
    stats["features"] = len(out["changes"])
    return out


def apply_changes(layer, changes):
    multi = QgsWkbTypes.isMultiType(layer.wkbType())
    n = 0
    for fid, g in changes.items():
        g = QgsGeometry(g)
        if multi and not g.isMultipart():
            g.convertToMultiType()
        elif not multi and g.isMultipart():
            parts = g.asGeometryCollection()
            if len(parts) == 1:
                g = parts[0]
        if layer.changeGeometry(fid, g):
            n += 1
    return n
