# -*- coding: utf-8 -*-
"""Plans that fix ONE listed error (automatically or by an explicit manual choice) and the
combined "fix everything" pipeline.  Nothing here writes to the layer: a plan holds the new
geometries plus what the preview should draw; the dialog writes it in one undoable edit.
"""
from qgis.core import QgsGeometry, QgsPointXY, QgsWkbTypes

from . import errorscan as es
from . import node_cleaner, topology_fixer
from .node_cleaner import build_geometry, polygons_xy
from .splitter_core import _polygons_only, insert_missing_vertices
from .topology_fixer import _buffer, _parts, _valid_polygonal


class FixError(Exception):
    pass


class FixPlan(object):
    def __init__(self, text=""):
        self.changes = {}        # fid -> QgsGeometry (new geometry)
        self.remove_pts = []     # nodes that will be deleted            (red x)
        self.add_pts = []        # nodes that will be added              (green circle)
        self.snap_moves = []     # (from, to) nodes that will be moved   (orange line)
        self.areas = []          # QgsGeometry strips that change owner  (green fill)
        self.text = text


# ----------------------------------------------------------------------
def _perim(polys):
    return es.perimeter_xy(polys)


def _poly_geom(layer, fid):
    f = layer.getFeature(fid)
    if not f.isValid() or not f.hasGeometry():
        raise FixError("polygon %s no longer exists" % fid)
    return f.geometry()


def _finish(layer, fid, polys, opts, what):
    """New geometry of fid from edited xy polygons, with sanity checks."""
    if polys is None:
        raise FixError("%s would collapse polygon %s" % (what, fid))
    orig = _poly_geom(layer, fid)
    new = build_geometry(polys, orig.isMultipart())
    if new.isNull():
        raise FixError("%s gives an empty polygon %s" % (what, fid))
    if not new.isGeosValid() and orig.isGeosValid():
        raise FixError("%s would make polygon %s invalid" % (what, fid))
    lim = _perim(polygons_xy(orig)) * max(opts.tol_snap, opts.tol_node) * 2.0 + orig.area() * 1e-9
    if abs(new.area() - orig.area()) > lim:
        raise FixError("%s would change the area of polygon %s more than the tolerance allows" % (what, fid))
    return new


def _qpts(pts):
    return [QgsPointXY(x, y) for x, y in pts]


def _vset(g):
    return {(v.x(), v.y()) for v in g.vertices()}


# ----------------------------------------------------------------------
# choices offered in the manual list: [(label, value)] - the first one is the default
# ----------------------------------------------------------------------
def choices_for(err, opts=None):
    k, d = err.kind, err.data
    if k == es.INVALID:
        return [("Repair the shape (keep all resulting parts)", "all"),
                ("Repair the shape, keep only the largest part", "largest")]
    if k == es.DUP:
        return [("Remove node B (keep node A)", "b"), ("Remove node A (keep node B)", "a"),
                ("Merge both into one node at their midpoint", "mid")]
    if k in (es.SPIKE, es.REDUNDANT):
        return [("Delete this node", "del")]
    if k == es.NEAR:
        out = []
        by = {}
        for fid, p in d.get("nodes", []):
            by.setdefault(p, []).append(fid)
        for i, c in enumerate(d.get("coords", [])):
            out.append(("Snap all to the node of polygon %s" % ", ".join(str(f) for f in sorted(by.get(c, []))),
                        ("pt", i)))
        out.append(("Snap all to their average position", "mid"))
        return out
    if k == es.MISSING:
        return [("Add the missing node to polygon %s" % err.fids[0], "ins")]
    if k in (es.OVERLAP, es.SLIVER_OVERLAP):
        a, b = d["a"], d["b"]
        return [("Overlap stays with polygon %s (removed from %s)" % (a, b), a),
                ("Overlap stays with polygon %s (removed from %s)" % (b, a), b)]
    if k in (es.GAP, es.SLIVER_GAP):
        return [("Add the gap to polygon %s" % f, f) for f in err.fids]
    return []


# ----------------------------------------------------------------------
def plan_fix(layer, err, opts, choice=None):
    """FixPlan for one error.  choice None = automatic (default rules and tolerances)."""
    k = err.kind
    if k == es.INVALID:
        return _fix_invalid(layer, err, choice)
    if k == es.DUP:
        return _fix_dup(layer, err, opts, choice)
    if k in (es.SPIKE, es.REDUNDANT):
        return _fix_delete(layer, err, opts)
    if k == es.NEAR:
        return _fix_near(layer, err, opts, choice)
    if k == es.MISSING:
        return _fix_missing(layer, err, opts)
    if k in (es.OVERLAP, es.SLIVER_OVERLAP):
        return _fix_overlap(layer, err, opts, choice)
    if k in (es.GAP, es.SLIVER_GAP):
        return _fix_gap(layer, err, opts, choice)
    raise FixError("unknown error type")


def repaired_geometry(layer, geom, choice=None):
    """(new geometry, text) for an invalid polygon: QGIS 'make valid' (bow-ties become two parts,
    repeated / touching rings are split correctly), polygons only.  A single-part layer cannot hold
    several parts, so there only the largest part is kept (unless `choice` says otherwise)."""
    new = _polygons_only(QgsGeometry(geom).makeValid())
    if new is None or new.isNull() or new.isEmpty():
        raise FixError("the shape could not be repaired")
    parts = _parts(new)
    multi = QgsWkbTypes.isMultiType(layer.wkbType())
    note = ""
    if len(parts) > 1 and (choice == "largest" or (choice is None and not multi)):
        big = max(parts, key=lambda p: p.area())
        lost = new.area() - big.area()
        new = big
        note = " Kept the largest of %d parts (%.4g layer units\u00b2 left out)." % (len(parts), lost)
    elif len(parts) > 1 and not multi:
        raise FixError("the repair gives %d separate parts but this layer holds single parts only \u2013 choose "
                       "\u201ckeep only the largest part\u201d" % len(parts))
    if not new.isGeosValid():
        raise FixError("the shape is still invalid after the repair")
    return new, note


def _fix_invalid(layer, err, choice):
    fid = err.data["fid"]
    orig = _poly_geom(layer, fid)
    if orig.isGeosValid():
        raise FixError("polygon %s is valid now" % fid)
    new, note = repaired_geometry(layer, orig, choice)
    pl = FixPlan("Repaired the invalid shape of polygon %s (area %.6g \u2192 %.6g).%s" % (
        fid, orig.area(), new.area(), note))
    pl.changes[fid] = new
    return pl


def _fix_dup(layer, err, opts, choice):
    d = err.data
    fid = d["fid"]
    polys = polygons_xy(_poly_geom(layer, fid))
    a, b = d["a"], d["b"]
    pl = FixPlan()
    if choice == "mid":
        mid = ((a[0] + b[0]) / 2.0, (a[1] + b[1]) / 2.0)
        new = es.move_vertices(polys, {a: mid, b: mid})
        pl.snap_moves = [(a, mid), (b, mid)]
        pl.text = "Merge the two nodes of polygon %s into one at their midpoint." % fid
    else:
        if choice == "a":
            drop = a
            hint = (d["pr"][0], d["pr"][1], d["ia"])
        elif choice == "b":
            drop = b
            hint = (d["pr"][0], d["pr"][1], d["ib"])
        else:
            drop = d.get("drop")
            if drop is None:
                raise FixError("both nodes are shared with neighbouring polygons \u2013 choose which one to "
                               "remove in the Manual tab")
            hint = (d["pr"][0], d["pr"][1], d["ib"] if drop == b else d["ia"])
        new = es.delete_vertex(polys, drop, hint)
        pl.remove_pts = [drop]
        pl.text = "Remove the duplicate node from polygon %s." % fid
    pl.changes[fid] = _finish(layer, fid, new, opts, "Merging these nodes")
    return pl


def _fix_delete(layer, err, opts):
    d = err.data
    fid = d["fid"]
    polys = polygons_xy(_poly_geom(layer, fid))
    new = es.delete_vertex(polys, d["pt"])
    pl = FixPlan("Delete the %s node of polygon %s." % ("spike" if err.kind == es.SPIKE else "redundant", fid))
    pl.remove_pts = [d["pt"]]
    pl.changes[fid] = _finish(layer, fid, new, opts, "Deleting this node")
    return pl


def _fix_near(layer, err, opts, choice):
    d = err.data
    coords = d["coords"]
    if choice == "mid":
        rep = (sum(c[0] for c in coords) / len(coords), sum(c[1] for c in coords) / len(coords))
    elif isinstance(choice, tuple) and choice[0] == "pt":
        rep = coords[choice[1]]
    else:
        rep = d["rep"]
    pl = FixPlan("Snap %d nodes onto one shared node." % len(coords))
    for fid in sorted(set(f for f, _p in d["nodes"])):
        mapping = {p: rep for f, p in d["nodes"] if f == fid and p != rep}
        if not mapping:
            continue
        polys = polygons_xy(_poly_geom(layer, fid))
        new = es.move_vertices(polys, mapping)
        pl.changes[fid] = _finish(layer, fid, new, opts, "Snapping these nodes")
        pl.snap_moves.extend((p, rep) for p in mapping)
    if not pl.changes:
        raise FixError("the nodes are already identical")
    return pl


def _fix_missing(layer, err, opts):
    d = err.data
    fid = d["missing_in"]
    polys = polygons_xy(_poly_geom(layer, fid))
    new = es.insert_vertex(polys, d["pt"], opts.tol_snap * 1.0001)
    if new is None:
        raise FixError("polygon %s has no edge near that node any more (or already has the node)" % fid)
    pl = FixPlan("Add the missing node to polygon %s so both polygons share it." % fid)
    pl.add_pts = [d["pt"]]
    pl.changes[fid] = _finish(layer, fid, new, opts, "Adding this node")
    return pl


def _harmonise(layer, plan, new_geom, old_geom, others, opts, skip):
    """Give every polygon in `others` the nodes that were created along the edited edge."""
    fresh = _vset(new_geom) - _vset(old_geom)
    if not fresh:
        return
    for n in others:
        if n == skip or n in plan.changes:
            continue
        g = _poly_geom(layer, n)
        ng, changed = insert_missing_vertices(g, _qpts(sorted(fresh)), opts.tol_snap)
        if changed and ng.isGeosValid():
            plan.changes[n] = ng
            plan.add_pts.extend(p for p in fresh if p not in plan.add_pts)


def _fix_overlap(layer, err, opts, choice):
    a, b = err.data["a"], err.data["b"]
    ga = _valid_polygonal(QgsGeometry(_poly_geom(layer, a)))
    gb = _valid_polygonal(QgsGeometry(_poly_geom(layer, b)))
    inter = ga.intersection(gb)
    cut = [p for p in _parts(_polygons_only(inter) if inter is not None and not inter.isNull() else QgsGeometry())
           if err.geom is None or p.intersects(err.geom)]
    if not cut:
        raise FixError("these polygons no longer overlap here \u2013 press Re-check")
    cut = QgsGeometry.unaryUnion(cut) if len(cut) > 1 else cut[0]
    ar = cut.area()
    if choice in (a, b):
        winner = choice
    elif opts.overlap_policy == "larger":
        winner = a if ga.area() >= gb.area() else b
    elif opts.overlap_policy == "smaller":
        winner = b if ga.area() >= gb.area() else a
    else:
        winner = min(a, b)
    loser = b if winner == a else a
    gl = ga if loser == a else gb
    new = _valid_polygonal(gl.difference(cut))
    if new.isNull() or abs((gl.area() - new.area()) - ar) > ar * 1e-3 + 1e-9:
        raise FixError("cutting the overlap out of polygon %s did not give a clean result" % loser)
    pl = FixPlan("Overlap stays with polygon %s; it is removed from polygon %s." % (winner, loser))
    pl.changes[loser] = new
    pl.areas = [cut]
    _harmonise(layer, pl, new, gl, [winner], opts, loser)
    return pl


def _fix_gap(layer, err, opts, choice):
    gap = err.geom
    if gap is None:
        raise FixError("gap geometry missing \u2013 press Re-check")
    cur = {f: _valid_polygonal(QgsGeometry(_poly_geom(layer, f))) for f in err.fids}
    if choice in cur:
        best = choice
    else:
        best, best_c = None, 0.0
        for n, g in cur.items():
            c = _buffer(g, opts.tol_snap).intersection(gap).area()
            if c > best_c:
                best, best_c = n, c
        if best is None:
            best = err.fids[0]
    filled = _valid_polygonal(cur[best].combine(gap))
    if filled.isNull() or len(_parts(filled)) > len(_parts(cur[best])):
        raise FixError("adding the gap to polygon %s would create a detached piece \u2013 choose another polygon" % best)
    pl = FixPlan("Add the gap to polygon %s (it shares the most boundary with it)." % best)
    pl.changes[best] = filled
    pl.areas = [gap]
    _harmonise(layer, pl, filled, cur[best], [n for n in err.fids if n != best], opts, best)
    return pl


# ----------------------------------------------------------------------
# everything at once (automatic, uses the tolerances of the dialog)
# ----------------------------------------------------------------------
def auto_plan(layer, fids, opts):
    """Run the automatic cleaners for every ticked check and return one combined result.

    The topology step runs on top of the node-cleaning result (overrides), so what the
    preview shows is exactly what Fix writes."""
    out = {"repaired": [], "changes": {}, "removed": [], "snapped": [], "inserted": [], "overlaps": [], "gaps": [],
           "skipped": {}, "stats": {}, "nodes": None, "topo": None}
    changes = {}
    repaired = set()
    if opts.check_invalid:
        for fid in fids:
            f = layer.getFeature(fid)
            if not f.isValid() or not f.hasGeometry() or f.geometry().isGeosValid():
                continue
            try:
                g, _note = repaired_geometry(layer, f.geometry())
            except FixError as ex:
                out["skipped"][fid] = str(ex)
                continue
            changes[fid] = g
            repaired.add(fid)
        out["repaired"] = sorted(repaired)
    if opts.nodes_on:
        co = node_cleaner.CleanOptions()
        co.tol = opts.tol_node
        co.snap_shared = False
        co.keep_shared = opts.keep_shared
        co.spikes = opts.check_spikes
        co.collinear = opts.check_collinear
        r = node_cleaner.analyse(layer, [f for f in fids if f not in repaired], co)
        out["nodes"] = r
        changes.update(r["changes"])
        out["removed"].extend(r["removed"])
        out["skipped"].update(r["skipped"])
    topo_on = opts.check_near or opts.check_missing or opts.check_overlaps or opts.check_gaps or opts.check_slivers
    if topo_on:
        to = topology_fixer.TopoOptions()
        to.tol = opts.tol_snap
        to.max_area = opts.max_area
        to.snap = opts.check_near
        to.insert = opts.check_missing or opts.check_overlaps or opts.check_gaps
        to.fix_overlaps = opts.check_overlaps or opts.check_slivers
        to.fix_gaps = opts.check_gaps or opts.check_slivers
        to.overlap_policy = opts.overlap_policy
        to.gap_width = opts.gap_width
        r = topology_fixer.analyse(layer, fids, to, overrides=changes)
        out["topo"] = r
        changes.update(r["changes"])
        out["snapped"].extend(r["snapped"])
        out["inserted"].extend(r["inserted"])
        out["overlaps"].extend(r["overlaps"])
        out["gaps"].extend(r["gaps"])
        for k, v in r["skipped"].items():
            out["skipped"].setdefault(k, v)
    out["changes"] = changes
    return out
