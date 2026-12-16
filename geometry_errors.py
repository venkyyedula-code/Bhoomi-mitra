# -*- coding: utf-8 -*-
"""Find *every* node / shared-boundary / gap / overlap / sliver error of a polygon layer.

Unlike node_cleaner.analyse and topology_fixer.analyse (which compute a correction and
only count what they changed), this module lists each error with its location so the
dialog can show, zoom to and fix them one by one.  No GUI code.
"""
import logging
from qgis.core import QgsFeatureRequest, QgsGeometry, QgsRectangle, QgsSpatialIndex

from . import errorscan as es
from .node_cleaner import polygons_xy
from .splitter_core import _is_polygon, _polygons_only
from .topology_fixer import _buffer, _parts, _valid_polygonal, is_own_hole, union_holes


class DetectOptions(object):
    """All distances in layer units, areas in layer units squared (the dialog converts)."""

    def __init__(self):
        self.tol_node = 0.001        # duplicate / close nodes
        self.tol_snap = 0.0001         # mismatched / missing nodes on shared boundaries
        self.sliver_w = 0.10         # gaps / overlaps with a mean width up to this are slivers
        self.max_area = 1.0          # gaps / overlaps up to this area are fixed automatically
        self.check_invalid = False   # invalid polygons (self-intersections ...) 
        self.check_dups = True
        self.check_spikes = True
        self.check_collinear = True
        self.check_near = True
        self.check_missing = True
        self.check_overlaps = True
        self.check_gaps = True
        self.check_slivers = True
        self.keep_shared = True
        self.overlap_policy = "first"        # first | larger | smaller

    @property
    def nodes_on(self):
        return self.check_dups or self.check_spikes or self.check_collinear

    @property
    def boundaries_on(self):
        return self.check_near or self.check_missing

    @property
    def areas_on(self):
        return self.check_overlaps or self.check_gaps or self.check_slivers

    @property
    def gap_width(self):
        return max(2.0 * self.tol_snap, self.sliver_w)


class DetectResult(object):
    def __init__(self):
        self.errors = []
        self.notes = []
        self.grid = 1e-9
        self.checked = 0           # polygons examined (scope + neighbours)
        self.in_scope = 0


def _load(layer, scope, grow):
    """({fid: geometry} of scope + touching neighbours, set of scope fids that have a polygon)."""
    geoms, feats = {}, {}
    scope_ok = set()
    boxes = {}
    for fid in scope:
        f = layer.getFeature(fid)
        if f.isValid() and f.hasGeometry() and _is_polygon(f.geometry()):
            geoms[fid] = QgsGeometry(f.geometry())
            feats[fid] = f
            scope_ok.add(fid)
            boxes[fid] = f.geometry().boundingBox()
    if len(scope_ok) < layer.featureCount():
        for fid, bb in boxes.items():
            r = QgsRectangle(bb)
            r.grow(grow)
            for nf in layer.getFeatures(QgsFeatureRequest().setFilterRect(r)):
                if nf.id() in geoms or not nf.hasGeometry() or not _is_polygon(nf.geometry()):
                    continue
                geoms[nf.id()] = QgsGeometry(nf.geometry())
                feats[nf.id()] = nf
    return geoms, feats, scope_ok


def detect(layer, scope_fids, opts):
    """Return a DetectResult listing every error that involves a polygon of scope_fids."""
    res = DetectResult()
    scope = set(scope_fids)
    grow = max(opts.tol_node, opts.tol_snap, opts.gap_width) * 2.0
    geoms, feats, scope_ok = _load(layer, scope, grow)
    res.checked, res.in_scope = len(geoms), len(scope_ok)
    if not scope_ok:
        res.notes.append("No polygons with geometry in the chosen scope.")
        return res

    polys = {fid: polygons_xy(g) for fid, g in geoms.items()}
    polys = {fid: pl for fid, pl in polys.items() if pl}
    owners = es.owners_map(polys)
    errors = []

    # ---- invalid geometry ---------------------------------------------------
    if opts.check_invalid:
        errors.extend(_invalid_errors(geoms, scope_ok))

    # ---- nodes ---------------------------------------------------------
    if opts.nodes_on:
        for e in es.scan_nodes(polys, scope_ok, opts.tol_node, spikes=opts.check_spikes,
                               collinear=opts.check_collinear, keep_shared=opts.keep_shared, owners=owners):
            if e.kind == es.DUP and not opts.check_dups:
                continue
            errors.append(e)

    # ---- shared boundaries ----------------------------------------------
    if opts.check_near:
        errors.extend(es.scan_near_nodes(polys, scope_ok, opts.tol_snap, owners=owners))
    if opts.check_missing:
        errors.extend(es.scan_missing_nodes(polys, scope_ok, opts.tol_snap))

    # ---- gaps, overlaps, slivers ------------------------------------------
    if opts.areas_on:
        bad = [fid for fid, g in geoms.items() if not g.isGeosValid()]
        if bad:
            res.notes.append("%d polygon(s) are invalid (e.g. self-intersecting; first ids: %s). Gaps and "
                             "overlaps next to them may be missed \u2013 tick \u201cInvalid geometry\u201d "
                             "and repair them first."
                             % (len(bad), ", ".join(str(b) for b in sorted(bad)[:5])))
        errors.extend(_area_errors(geoms, feats, scope_ok, opts))

    # ---- finish ----------------------------------------------------------------
    order = {k: i for i, k in enumerate(es.KIND_ORDER)}
    errors.sort(key=lambda e: (order[e.kind], e.fids, e.pt[1], e.pt[0]))
    grid = max(min(opts.tol_node, opts.tol_snap) * 0.1, 1e-9)
    seen = set()
    for i, e in enumerate(errors, 1):
        e.uid = i
        while e.key(grid) in seen:       # identical key (rare): nudge so every error stays distinct
            e.pt = (e.pt[0] + grid, e.pt[1])
        seen.add(e.key(grid))
    res.errors = errors
    res.grid = grid
    return res


# ----------------------------------------------------------------------
def _invalid_errors(geoms, scope):
    out = []
    for fid in sorted(scope):
        g = geoms.get(fid)
        if g is None or g.isGeosValid():
            continue
        pt, msg = None, ""
        try:
            errs = g.validateGeometry()
            if errs:
                w = errs[0].where()
                pt, msg = (w.x(), w.y()), errs[0].what()
        except Exception as _exc:
            logging.getLogger(__name__).debug("%s", _exc)
        if pt is None:
            pt = _pt_of(g)
        out.append(es.GeomError(es.INVALID, (fid,), pt, 0.0, {"fid": fid, "msg": msg}))
    return out


def _pt_of(g):
    p = g.pointOnSurface()
    if p is None or p.isNull():
        p = g.centroid()
    q = p.asPoint()
    return (q.x(), q.y())


def _area_errors(geoms, feats, scope, opts):
    out = []
    tol = opts.tol_snap
    cur = {}
    for fid, g in geoms.items():
        v = _valid_polygonal(QgsGeometry(g))
        if not v.isNull():
            cur[fid] = v
    index = QgsSpatialIndex()
    for fid in cur:
        index.addFeature(feats[fid])
    grow = max(tol, opts.gap_width) * 2.0

    def neighbours(fid):
        r = cur[fid].boundingBox()
        r.grow(grow)
        return [n for n in index.intersects(r) if n != fid and n in cur]

    min_area = max(tol * tol * 0.01, 1e-12)

    def classify(part, normal, sliver):
        """-> (kind, area, width) or None when this class of error is not wanted."""
        ar = part.area()
        pl = polygons_xy(part)
        w = es.mean_width(ar, es.perimeter_xy(pl))
        thin = opts.sliver_w > 0 and w <= opts.sliver_w
        if thin:
            return (sliver, ar, w) if opts.check_slivers else None
        return (normal, ar, w)

    def wanted(kind):
        if kind in (es.OVERLAP,):
            return opts.check_overlaps
        if kind in (es.GAP,):
            return opts.check_gaps
        return opts.check_slivers

    # ---- overlaps ---------------------------------------------------------------
    for a in sorted(cur):
        for b in sorted(neighbours(a)):
            if b <= a or (a not in scope and b not in scope):
                continue
            ga, gb = cur[a], cur[b]
            if not ga.intersects(gb):
                continue
            inter = ga.intersection(gb)
            if inter is None or inter.isNull():
                continue
            for part in _parts(_polygons_only(inter)):
                if part.area() <= min_area:
                    continue
                c = classify(part, es.OVERLAP, es.SLIVER_OVERLAP)
                if c is None or not wanted(c[0]):
                    continue
                kind, ar, w = c
                big = ar > opts.max_area
                e = es.GeomError(kind, (a, b), _pt_of(part), ar, {"a": a, "b": b}, geom=part,
                                 fixable=not big,
                                 reason="larger than the automatic limit \u2013 fix it manually or raise the limit"
                                 if big else "")
                e.width = w
                out.append(e)

    # ---- gaps ---------------------------------------------------------------------
    if len(cur) >= 1:
        union = QgsGeometry.unaryUnion(list(cur.values()))
        if union is not None and not union.isNull():
            half = opts.gap_width / 2.0
            closed = _buffer(_buffer(union, half), -half)
            cand = []
            if closed is not None and not closed.isNull():
                diff = closed.difference(union)
                if diff is not None and not diff.isNull():
                    cand = _parts(_polygons_only(diff))
            cand = cand + union_holes(union)
            if len(cand) > 1:
                merged = QgsGeometry.unaryUnion(cand)
                cand = _parts(_polygons_only(merged)) if merged is not None and not merged.isNull() else []
            for gp in cand:
                if gp.area() <= min_area:
                    continue
                probe = gp.boundingBox()
                probe.grow(tol * 3)
                buf = _buffer(gp, max(tol * 0.01, 1e-9))
                touching = sorted(n for n in index.intersects(probe) if n in cur and cur[n].intersects(buf))
                if not touching or scope.isdisjoint(touching):
                    continue
                if is_own_hole([cur[n] for n in touching], gp):
                    continue          # an intentional hole of a single polygon
                c = classify(gp, es.GAP, es.SLIVER_GAP)
                if c is None or not wanted(c[0]):
                    continue
                kind, ar, w = c
                big = ar > opts.max_area
                lead = [n for n in touching if n in scope] + [n for n in touching if n not in scope]
                e = es.GeomError(kind, tuple(lead), _pt_of(gp), ar, {}, geom=gp, fixable=not big,
                                 reason="larger than the automatic limit \u2013 fix it manually or raise the limit"
                                 if big else "")
                e.width = w
                out.append(e)
    return out
