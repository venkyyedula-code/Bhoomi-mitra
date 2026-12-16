# -*- coding: utf-8 -*-
"""Detection of node and shared-boundary errors, and small vertex edit helpers.

Pure Python (no QGIS imports) so it can be unit-tested outside QGIS.  Polygons
are given as ``{fid: [[ring, ...], ...]}``: a list of parts, each part a list of
*open* rings (no repeated closing point), each ring a list of ``(x, y)`` tuples.
This is exactly what ``node_cleaner.polygons_xy`` returns.

All distances are in layer units.
"""
import logging
import math

from .ringmath import (cluster_points, dedupe_ring, dist, nearest_on_ring, point_segment_distance,
                       remove_spikes, simplify_ring)

# ----------------------------------------------------------------------
# error kinds
# ----------------------------------------------------------------------
INVALID = "invalid_geometry"      # polygon is not a valid geometry (self-intersection, bow-tie, ...)
DUP = "dup_node"                  # two consecutive nodes of one ring closer than the tolerance
SPIKE = "spike"                   # zero-width spike (boundary goes out and comes back)
REDUNDANT = "redundant_node"      # node on the straight line between its neighbours
NEAR = "near_node"                # nodes of different polygons close together but not identical
MISSING = "missing_node"          # node of one polygon lies on another's boundary, no node there
OVERLAP = "overlap"
GAP = "gap"
SLIVER_OVERLAP = "sliver_overlap"
SLIVER_GAP = "sliver_gap"

CAT_NODES, CAT_BOUNDARIES, CAT_AREAS, CAT_GEOMETRY = "nodes", "boundaries", "areas", "geometry"

# kind -> (label, category, colour)
KIND_INFO = {
    INVALID: ("Invalid geometry", CAT_GEOMETRY, "#b71c1c"),
    DUP: ("Duplicate / close nodes", CAT_NODES, "#d32f2f"),
    SPIKE: ("Spike", CAT_NODES, "#8e0000"),
    REDUNDANT: ("Redundant straight-line node", CAT_NODES, "#757575"),
    NEAR: ("Mismatched nodes (not shared)", CAT_BOUNDARIES, "#ef6c00"),
    MISSING: ("Missing node on shared boundary", CAT_BOUNDARIES, "#f9a800"),
    OVERLAP: ("Overlap", CAT_AREAS, "#e53935"),
    GAP: ("Gap", CAT_AREAS, "#1976d2"),
    SLIVER_OVERLAP: ("Sliver overlap", CAT_AREAS, "#c2185b"),
    SLIVER_GAP: ("Sliver gap", CAT_AREAS, "#7b1fa2"),
}
KIND_ORDER = [INVALID, DUP, SPIKE, REDUNDANT, NEAR, MISSING, OVERLAP, SLIVER_OVERLAP, GAP, SLIVER_GAP]
AREA_KINDS = (OVERLAP, GAP, SLIVER_OVERLAP, SLIVER_GAP)
POINT_KINDS = (INVALID, DUP, SPIKE, REDUNDANT, NEAR, MISSING)

OPEN, FIXED, IGNORED = "open", "fixed", "ignored"


def label_of(kind):
    return KIND_INFO[kind][0]


def category_of(kind):
    return KIND_INFO[kind][1]


def colour_of(kind):
    return KIND_INFO[kind][2]


class GeomError(object):
    """One detected error.

    kind     one of the kind constants above
    fids     feature ids involved (first = the polygon the error is "in")
    pt       (x, y) location in layer units (used for the list and for zooming)
    size     distance (node errors) or area (areal errors) in layer units / layer units^2
    data     kind specific details (see the scanners)
    geom     QgsGeometry of the area for gaps / overlaps, else None
    fixable  False when the automatic fix would not touch it (e.g. larger than the limit)
    reason   why it is not fixable automatically
    """

    def __init__(self, kind, fids, pt, size=0.0, data=None, geom=None, fixable=True, reason=""):
        self.kind = kind
        self.fids = tuple(fids)
        self.pt = (float(pt[0]), float(pt[1]))
        self.size = float(size)
        self.data = data or {}
        self.geom = geom
        self.fixable = fixable
        self.reason = reason
        self.status = OPEN
        self.uid = 0
        self.width = None          # estimated mean width of areal errors (layer units)

    @property
    def category(self):
        return category_of(self.kind)

    @property
    def is_area(self):
        return self.kind in AREA_KINDS

    def key(self, grid):
        """Stable identity used to recognise the same error after a re-check."""
        g = grid if grid > 0 else 1e-9
        return (self.kind, tuple(sorted(self.fids)), int(round(self.pt[0] / g)), int(round(self.pt[1] / g)))


# ----------------------------------------------------------------------
# small helpers
# ----------------------------------------------------------------------
def copy_polys(polys):
    return [[list(r) for r in rings] for rings in polys]


def iter_points(polys):
    for rings in polys:
        for r in rings:
            for p in r:
                yield p


def bbox_of(polys):
    xs, ys = [], []
    for p in iter_points(polys):
        xs.append(p[0])
        ys.append(p[1])
    if not xs:
        return None
    return (min(xs), min(ys), max(xs), max(ys))


def perimeter_xy(polys):
    s = 0.0
    for rings in polys:
        for r in rings:
            for i in range(len(r)):
                s += dist(r[i], r[(i + 1) % len(r)])
    return s


def area_xy(polys):
    """Unsigned area of a polygon list (holes subtracted)."""
    total = 0.0
    for rings in polys:
        for k, r in enumerate(rings):
            a = 0.0
            for i in range(len(r)):
                x1, y1 = r[i]
                x2, y2 = r[(i + 1) % len(r)]
                a += x1 * y2 - x2 * y1
            a = abs(a) * 0.5
            total += a if k == 0 else -a
    return total


def mean_width(area, perimeter):
    """Estimated mean width of a thin shape (exact for a long rectangle)."""
    return 2.0 * area / perimeter if perimeter > 0 else 0.0


class BBoxGrid(object):
    """Tiny uniform-grid spatial index over bounding boxes (xmin, ymin, xmax, ymax)."""

    BIG_CELLS = 400

    def __init__(self, boxes):
        self.boxes = boxes
        sizes = [max(b[2] - b[0], b[3] - b[1]) for b in boxes.values()]
        avg = sum(sizes) / len(sizes) if sizes else 1.0
        self.cell = avg if avg > 0 else 1.0
        self.cells = {}
        self.big = []
        c = self.cell
        for k, b in boxes.items():
            x0, x1 = int(math.floor(b[0] / c)), int(math.floor(b[2] / c))
            y0, y1 = int(math.floor(b[1] / c)), int(math.floor(b[3] / c))
            if (x1 - x0 + 1) * (y1 - y0 + 1) > self.BIG_CELLS:
                self.big.append(k)
                continue
            for cx in range(x0, x1 + 1):
                for cy in range(y0, y1 + 1):
                    self.cells.setdefault((cx, cy), []).append(k)

    def query(self, box):
        c = self.cell
        x0, x1 = int(math.floor(box[0] / c)), int(math.floor(box[2] / c))
        y0, y1 = int(math.floor(box[1] / c)), int(math.floor(box[3] / c))
        found = set(self.big)
        if (x1 - x0 + 1) * (y1 - y0 + 1) > self.BIG_CELLS:
            found = set(self.boxes)
        else:
            for cx in range(x0, x1 + 1):
                for cy in range(y0, y1 + 1):
                    found.update(self.cells.get((cx, cy), ()))
        out = set()
        for k in found:
            b = self.boxes[k]
            if b[0] <= box[2] and b[2] >= box[0] and b[1] <= box[3] and b[3] >= box[1]:
                out.add(k)
        return out


def owners_map(polys):
    """{point: set(fid)} over every vertex of every polygon."""
    owners = {}
    for fid, pl in polys.items():
        for p in iter_points(pl):
            owners.setdefault(p, set()).add(fid)
    return owners


# ----------------------------------------------------------------------
# scanners
# ----------------------------------------------------------------------
def scan_nodes(polys, scope, tol, spikes=True, collinear=True, keep_shared=True, owners=None):
    """Duplicate / too-close nodes, spikes and redundant straight-line nodes.

    polys  {fid: polygons} of every polygon that may matter (scope + neighbours)
    scope  set of fids to report on
    The order of the checks (merge close nodes -> spikes -> straight-line nodes)
    follows node_cleaner.analyse so that what is listed is what the automatic
    cleaner would change.
    """
    errors = []
    owners = owners if owners is not None else owners_map(polys)
    shared = {p for p, s in owners.items() if len(s) > 1}

    def prot(p):
        return keep_shared and p in shared

    for fid in sorted(scope):
        if fid not in polys:
            continue
        for pi, rings in enumerate(polys[fid]):
            for ri, ring in enumerate(rings):
                n = len(ring)
                if n < 3:
                    continue
                # 1. consecutive close nodes
                for i in range(n):
                    a, b = ring[i], ring[(i + 1) % n]
                    d = dist(a, b)
                    if d > tol:
                        continue
                    if a == b:
                        drop = b
                    elif prot(a) and prot(b):
                        drop = None
                    elif prot(b) and not prot(a):
                        drop = a
                    else:
                        drop = b
                    ok = drop is not None
                    errors.append(GeomError(
                        DUP, (fid,), a, d,
                        {"a": a, "b": b, "drop": drop, "fid": fid, "pr": (pi, ri), "ia": i, "ib": (i + 1) % n},
                        fixable=ok,
                        reason="" if ok else "both nodes are shared with neighbouring polygons"))
                ring_d, _ = dedupe_ring(ring, tol, prot)
                if spikes:
                    ring_s, tips = remove_spikes(ring_d)
                    for t in tips:
                        m = len(ring_d)
                        idx = ring_d.index(t) if t in ring_d else -1
                        if idx >= 0 and m > 2:
                            sz = max(dist(t, ring_d[idx - 1]), dist(t, ring_d[(idx + 1) % m]))
                        else:
                            sz = 0.0
                        errors.append(GeomError(SPIKE, (fid,), t, sz, {"pt": t, "fid": fid, "pr": (pi, ri)}))
                    ring_d, _ = dedupe_ring(ring_s, tol, prot)
                if collinear and len(ring_d) > 3:
                    _, removed = simplify_ring(ring_d, tol, prot)
                    for p in removed:
                        m = len(ring_d)
                        idx = ring_d.index(p)
                        dev = point_segment_distance(p, ring_d[idx - 1], ring_d[(idx + 1) % m])[0]
                        errors.append(GeomError(REDUNDANT, (fid,), p, dev, {"pt": p, "fid": fid, "pr": (pi, ri)}))
    return errors


def scan_near_nodes(polys, scope, tol, owners=None):
    """Nodes of different polygons that are closer than tol but not identical."""
    errors = []
    owners = owners if owners is not None else owners_map(polys)
    pts, own = [], []
    for fid in sorted(polys):
        for pi, rings in enumerate(polys[fid]):
            for ri, ring in enumerate(rings):
                for vi, p in enumerate(ring):
                    pts.append(p)
                    own.append((fid, pi, ri, vi))
    for cl in cluster_points(pts, tol, lambda i, j: own[i][0] != own[j][0]):
        coords = sorted(set(pts[i] for i in cl))
        if len(coords) < 2:
            continue
        fids = sorted(set(own[i][0] for i in cl))
        if scope.isdisjoint(fids):
            continue
        by_coord = {}
        for i in cl:
            by_coord.setdefault(pts[i], set()).add(own[i][0])
        rep = max(coords, key=lambda c: (len(owners.get(c, by_coord[c])), -min(by_coord[c])))
        size = max(dist(a, b) for a in coords for b in coords)
        cx = sum(c[0] for c in coords) / len(coords)
        cy = sum(c[1] for c in coords) / len(coords)
        nodes = sorted(set((own[i][0], pts[i]) for i in cl))
        lead = [f for f in fids if f in scope] or fids
        order = tuple(lead + [f for f in fids if f not in lead])
        errors.append(GeomError(NEAR, order, (cx, cy), size,
                                {"nodes": nodes, "rep": rep, "coords": coords}))
    return errors


def scan_missing_nodes(polys, scope, tol):
    """A node of polygon B lies on the boundary of polygon A (within tol) but A has no node there."""
    errors = []
    boxes = {}
    for fid, pl in polys.items():
        b = bbox_of(pl)
        if b:
            boxes[fid] = b
    grid = BBoxGrid(boxes)
    verts = {fid: set(iter_points(pl)) for fid, pl in polys.items()}
    for a in sorted(scope):
        if a not in boxes:
            continue
        bx = boxes[a]
        probe = (bx[0] - tol, bx[1] - tol, bx[2] + tol, bx[3] + tol)
        rings_a = [r for rings in polys[a] for r in rings]
        found = {}
        for b in sorted(grid.query(probe)):
            if b == a:
                continue
            for v in verts[b]:
                if not (probe[0] <= v[0] <= probe[2] and probe[1] <= v[1] <= probe[3]):
                    continue
                if v in verts[a]:
                    continue
                best = None
                for r in rings_a:
                    if len(r) < 2:
                        continue
                    nr = nearest_on_ring(v, r)
                    if best is None or nr[0] < best:
                        best = nr[0]
                if best is None or best > tol:
                    continue
                if any(dist(v, p) <= tol for p in iter_points(polys[a])):
                    continue          # that is a "mismatched nodes" case, listed separately
                found.setdefault(v, [best, []])[1].append(b)
        for v, (d, owners_) in found.items():
            errors.append(GeomError(MISSING, (a,) + tuple(sorted(owners_)), v, d,
                                    {"missing_in": a, "pt": v, "owners": sorted(owners_)}))
    return errors


# ----------------------------------------------------------------------
# vertex edits on the xy structure (used by the per-error fixes and by tests)
# ----------------------------------------------------------------------
def _collapse(polys):
    """Remove exactly repeated consecutive points; None when an outer ring collapses."""
    out = []
    for rings in polys:
        new = []
        for k, r in enumerate(rings):
            r2, _ = dedupe_ring(r, 0.0)
            if len(r2) < 3:
                if k == 0:
                    return None
                continue
            new.append(r2)
        out.append(new)
    return out


def delete_vertex(polys, pt, hint=None):
    """Copy of polys without one vertex equal to pt (hint = (part, ring, index) tried first)."""
    new = copy_polys(polys)
    done = False
    if hint is not None:
        pi, ri, vi = hint
        try:
            if new[pi][ri][vi] == pt:
                del new[pi][ri][vi]
                done = True
        except (IndexError, TypeError) as _exc:
            logging.getLogger(__name__).debug("%s", _exc)
    if not done:
        for rings in new:
            for r in rings:
                if pt in r:
                    r.remove(pt)
                    done = True
                    break
            if done:
                break
    if not done:
        return None
    return _collapse(new)


def move_vertices(polys, mapping):
    """Replace every vertex equal to a key of mapping by its value (points must be exact)."""
    new = copy_polys(polys)
    hit = False
    for rings in new:
        for r in rings:
            for i, p in enumerate(r):
                q = mapping.get(p)
                if q is not None:
                    r[i] = q
                    hit = True
    if not hit:
        return None
    return _collapse(new)


def insert_vertex(polys, pt, tol):
    """Insert pt into the nearest edge (within tol).  None if no edge is close enough
    or the polygon already has a node there."""
    best = None
    for pi, rings in enumerate(polys):
        for ri, r in enumerate(rings):
            if len(r) < 2:
                continue
            if pt in r:
                return None
            d, _p, edge, _f = nearest_on_ring(pt, r)
            if best is None or d < best[0]:
                best = (d, pi, ri, edge)
    if best is None or best[0] > tol:
        return None
    new = copy_polys(polys)
    new[best[1]][best[2]].insert(best[3] + 1, pt)
    return new


# ----------------------------------------------------------------------
# text
# ----------------------------------------------------------------------
def fmt_len(value_m):
    """Metres -> short text (mm below 1 cm)."""
    v = abs(value_m)
    if v == 0:
        return "0 m"
    if v < 0.01:
        return "%.2f mm" % (value_m * 1000.0)
    if v < 1:
        return "%.1f cm" % (value_m * 100.0)
    return "%.3f m" % value_m


def size_text(err, scale):
    """Size of an error for the list; scale = metres per layer unit."""
    if err.is_area:
        a = err.size * scale * scale
        w = (err.width or 0.0) * scale
        return "%.4g m\u00b2 (w \u2248 %s)" % (a, fmt_len(w)) if w else "%.4g m\u00b2" % a
    if err.kind == DUP and err.size == 0:
        return "exact duplicate"
    return fmt_len(err.size * scale)


def describe(err, scale):
    """Plain-text description (one or two sentences) of an error."""
    k = err.kind
    d = err.data
    if k == INVALID:
        return ("Polygon %s is not a valid shape: %s. It can be repaired without moving its good parts."
                % (err.fids[0], d.get("msg") or "its outline crosses or touches itself"))
    if k == DUP:
        t = "Two consecutive nodes of polygon %s are %s apart." % (err.fids[0], fmt_len(err.size * scale))
        if d.get("drop") is None:
            t += " Both nodes are shared with neighbours, so they are not merged automatically."
        return t
    if k == SPIKE:
        return "Polygon %s has a zero-width spike %s long (the boundary goes out and comes back)." % (
            err.fids[0], fmt_len(err.size * scale))
    if k == REDUNDANT:
        return "Polygon %s has a node that lies %s from the straight line between its neighbours." % (
            err.fids[0], fmt_len(err.size * scale))
    if k == NEAR:
        return ("Polygons %s have %d nodes within %s of each other that are not the same node."
                % (", ".join(str(f) for f in err.fids), len(d.get("coords", [])), fmt_len(err.size * scale)))
    if k == MISSING:
        return ("Polygon %s has no node where polygon %s has one on the shared boundary (%s off the edge)."
                % (err.fids[0], ", ".join(str(f) for f in err.fids[1:]), fmt_len(err.size * scale)))
    if k in (OVERLAP, SLIVER_OVERLAP):
        return "Polygons %s and %s overlap by %s." % (err.fids[0], err.fids[1], size_text(err, scale))
    if k in (GAP, SLIVER_GAP):
        t = "Gap of %s next to polygon%s %s." % (size_text(err, scale), "s" if len(err.fids) > 1 else "",
                                                ", ".join(str(f) for f in err.fids))
        return t
    return label_of(k)
