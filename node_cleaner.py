# -*- coding: utf-8 -*-
"""Remove duplicate / very close / redundant nodes from polygon layers.  No GUI code.

Z and M values are not preserved (the tool works on the XY outline).
"""
import math

from qgis.core import QgsFeatureRequest, QgsGeometry, QgsPointXY, QgsWkbTypes

from .ringmath import cluster_points, dedupe_ring, remove_spikes, simplify_ring
from .splitter_core import _is_polygon, ground_scale


class CleanOptions:
    def __init__(self):
        self.tol = 0.001            # layer units (convert metres first, see tol_to_layer)
        self.snap_shared = True     # merge close nodes of different polygons onto one node
        self.keep_shared = True     # never delete a node that two polygons share
        self.spikes = True          # remove zero-width spikes
        self.collinear = True       # remove nodes lying on the line between their neighbours


def tol_to_layer(layer, geom, tol_m):
    """Metres -> layer units (using the ellipsoidal scale of this geometry)."""
    try:
        k = ground_scale(layer, geom)
    except Exception:
        k = 1.0
    return tol_m / math.sqrt(k) if k > 0 else tol_m


def polygons_xy(geom):
    """[[ring, ...], ...] with open rings of (x, y) tuples."""
    polys = geom.asMultiPolygon() if geom.isMultipart() else [geom.asPolygon()]
    out = []
    for pl in polys:
        rings = []
        for ring in pl:
            r = [(q.x(), q.y()) for q in ring]
            if len(r) > 1 and r[0] == r[-1]:
                r.pop()
            rings.append(r)
        if rings:
            out.append(rings)
    return out


def build_geometry(polys, as_multi):
    xy = []
    for rings in polys:
        xy.append([[QgsPointXY(x, y) for x, y in r] + [QgsPointXY(r[0][0], r[0][1])] for r in rings])
    if not xy:
        return QgsGeometry()
    if as_multi or len(xy) > 1:
        return QgsGeometry.fromMultiPolygonXY(xy)
    return QgsGeometry.fromPolygonXY(xy[0])


def _perimeter(polys):
    s = 0.0
    for rings in polys:
        for r in rings:
            for i in range(len(r)):
                a, b = r[i], r[(i + 1) % len(r)]
                s += math.hypot(b[0] - a[0], b[1] - a[1])
    return s


def analyse(layer, fids, opts, scope_all=False):
    """Compute the cleaned geometry of each feature in fids without editing.

    Returns dict(changes={fid: QgsGeometry}, removed=[(x, y)], stats={...},
    skipped={fid: reason})."""
    stats = {"snapped": 0, "close": 0, "spikes": 0, "collinear": 0, "features": 0, "nodes_before": 0}
    mod = {}
    for fid in fids:
        f = layer.getFeature(fid)
        if f.hasGeometry() and _is_polygon(f.geometry()):
            mod[fid] = polygons_xy(f.geometry())
    if not mod:
        return {"changes": {}, "removed": [], "snapped": [], "stats": stats, "skipped": {}}

    tol = opts.tol
    # reference (not edited) neighbours: they only take part in snapping / shared-node detection
    ref = {}
    if opts.snap_shared or opts.keep_shared:
        bb = None
        for fid in mod:
            g = layer.getFeature(fid).geometry().boundingBox()
            if bb is None:
                bb = g
            else:
                bb.combineExtentWith(g)
        bb.grow(tol * 4)
        for nf in layer.getFeatures(QgsFeatureRequest().setFilterRect(bb)):
            if nf.id() not in mod and nf.hasGeometry() and _is_polygon(nf.geometry()):
                ref[nf.id()] = polygons_xy(nf.geometry())

    # ---- flat list of all vertices ---------------------------------
    pts, own = [], []          # own: (fid, polygon index, ring index, vertex index, ring length)
    for fid, polys in list(mod.items()) + list(ref.items()):
        for pi, rings in enumerate(polys):
            for ri, r in enumerate(rings):
                for vi, p in enumerate(r):
                    pts.append(p)
                    own.append((fid, pi, ri, vi, len(r)))
    stats["nodes_before"] = sum(len(r) for polys in mod.values() for rings in polys for r in rings)

    snapped = {}                              # vertex index -> representative point
    if opts.snap_shared:
        # nodes of DIFFERENT polygons closer than tol become one node; polygons of the
        # reference set win, otherwise the lowest feature id (so results are repeatable)
        for cl in cluster_points(pts, tol, lambda i, j: own[i][0] != own[j][0]):
            refs = [i for i in cl if own[i][0] in ref]
            rep_i = min(refs) if refs else min(cl, key=lambda i: (own[i][0], own[i][1], own[i][2], own[i][3]))
            rep = pts[rep_i]
            for i in cl:
                if own[i][0] in mod and pts[i] != rep:
                    snapped[i] = rep

    # ---- shared nodes (after snapping) -----------------------------
    owners = {}
    final_pts = [snapped.get(i, p) for i, p in enumerate(pts)]
    for i, p in enumerate(final_pts):
        owners.setdefault(p, set()).add(own[i][0])
    shared = {p for p, s in owners.items() if len(s) > 1} if opts.keep_shared else set()
    def prot(p):
        return p in shared

    # ---- clean ring by ring ---------------------------------------------
    removed = []
    snapped_pts = []                          # (from, to) of every node moved onto a neighbour's node
    changes, skipped = {}, {}
    index_of = {}
    for i, o in enumerate(own):
        index_of[(o[0], o[1], o[2], o[3])] = i
    for fid, polys in mod.items():
        new_polys = []
        n_close = n_spk = n_col = n_snap = 0
        for pi, rings in enumerate(polys):
            new_rings = []
            for ri, r in enumerate(rings):
                ring = []
                for vi, p in enumerate(r):
                    i = index_of[(fid, pi, ri, vi)]
                    q = snapped.get(i, p)
                    if q != p:
                        n_snap += 1
                        snapped_pts.append((p, q))
                    ring.append(q)
                ring, rem = dedupe_ring(ring, tol, prot)
                removed.extend(rem)
                n_close += len(rem)
                if opts.spikes:
                    ring, rem = remove_spikes(ring)
                    removed.extend(rem)
                    n_spk += len(rem)
                    ring, rem2 = dedupe_ring(ring, tol, prot)
                    removed.extend(rem2)
                    n_close += len(rem2)
                if opts.collinear:
                    ring, rem = simplify_ring(ring, tol, prot)
                    removed.extend(rem)
                    n_col += len(rem)
                if len(ring) < 3:
                    if ri == 0:
                        new_rings = None
                        break
                    continue                      # a collapsed hole disappears
                new_rings.append(ring)
            if new_rings:
                new_polys.append(new_rings)
        orig = layer.getFeature(fid).geometry()
        if not new_polys:
            skipped[fid] = "geometry collapses to nothing at this tolerance"
            continue
        if n_close + n_spk + n_col + n_snap == 0:
            continue
        new = build_geometry(new_polys, orig.isMultipart())
        if not new.isGeosValid():
            fixed = new.makeValid()
            polys_only = []
            if fixed is not None and not fixed.isNull():
                polys_only = [fixed] if _is_polygon(fixed) else [
                    g for g in fixed.asGeometryCollection() if _is_polygon(g)]
            if not polys_only:
                skipped[fid] = "result would be invalid"
                continue
            new = polys_only[0] if len(polys_only) == 1 else QgsGeometry.unaryUnion(polys_only)
        max_shift = _perimeter(polys) * tol * 2 + orig.area() * 1e-9
        if abs(new.area() - orig.area()) > max_shift:
            skipped[fid] = "area would change more than the tolerance allows"
            continue
        changes[fid] = new
        stats["close"] += n_close
        stats["spikes"] += n_spk
        stats["collinear"] += n_col
        stats["snapped"] += n_snap
        stats["features"] += 1
    return {"changes": changes, "removed": removed, "snapped": snapped_pts, "stats": stats, "skipped": skipped}


def apply_changes(layer, changes):
    """Write the geometries (layer must be editable)."""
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
