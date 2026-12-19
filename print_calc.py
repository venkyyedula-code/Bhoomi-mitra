# -*- coding: utf-8 -*-
"""Maths of the Print setup (Bhunaksha-style land parcel map).  No QGIS imports: everything here is plain
Python so it can be unit-tested.

* parse_lpm_list()      "123, 124, 130-133"  ->  ['123', '124', '130', '131', '132', '133']
* utm_epsg()            UTM zone of a lon / lat
* number_ring()         clockwise, node 1 = north-most corner (as on the Bhunaksha sheet)
* side_neighbours()     which LPM lies on the other side of every edge ("Side Village" when none)
* acre_cents() / ha_ares()   2.57 (acres.cents) and 1.04 (hectares.ares)
* nice_scale()          the next standard map scale that fits
"""
import math

SQM_PER_ACRE = 4046.8564224
SCALES = (100, 200, 250, 500, 1000, 2000, 2500, 4000, 5000, 8000, 10000, 12500, 15000, 20000, 25000, 40000,
          50000, 75000, 100000, 150000, 200000, 250000, 500000)


# ---------------------------------------------------------------- LPM list ----------------------------------
def parse_lpm_list(text, max_range=500):
    """'123, 124 130-133; 140' -> list of unique LPM strings in the order typed.  A range (a-b) only expands
    when both ends are whole numbers; anything else (e.g. '12/1', '15A') is kept as typed."""
    out, seen = [], set()
    if not text:
        return out
    for tok in str(text).replace(";", ",").replace("\n", ",").replace("\t", ",").replace(" ", ",").split(","):
        tok = tok.strip()
        if not tok:
            continue
        items = [tok]
        for dash in ("-", "\u2013", "\u2014"):
            if dash in tok:
                a, _, b = tok.partition(dash)
                if a.strip().isdigit() and b.strip().isdigit():
                    lo, hi = int(a), int(b)
                    if lo > hi:
                        lo, hi = hi, lo
                    items = [str(n) for n in range(lo, min(hi, lo + max_range) + 1)]
                break
        for it in items:
            if it not in seen:
                seen.add(it)
                out.append(it)
    return out


def norm_lpm(v):
    """Compare LPM values as text, so 123, 123.0 and '123' are the same."""
    if v is None:
        return ""
    if isinstance(v, float) and v == int(v):
        return str(int(v))
    s = str(v).strip()
    if s.endswith(".0") and s[:-2].isdigit():
        s = s[:-2]
    return s


# ---------------------------------------------------------------- CRS ---------------------------------------
def utm_zone(lon):
    return max(1, min(60, int((lon + 180.0) // 6) + 1))


def utm_epsg(lon, lat):
    """WGS 84 / UTM EPSG code of a point: 326zz north, 327zz south."""
    return (32600 if lat >= 0 else 32700) + utm_zone(lon)


def utm_label(epsg):
    """'UTM zone 44N' for 32644 (None when it is not a WGS 84 UTM code)."""
    if 32601 <= epsg <= 32660:
        return "UTM zone %dN" % (epsg - 32600)
    if 32701 <= epsg <= 32760:
        return "UTM zone %dS" % (epsg - 32700)
    return None


# ---------------------------------------------------------------- areas -------------------------------------
def acre_cents(area_m2):
    """(acres, cents) rounded to the cent: 10400 m2 -> (2, 57)."""
    cents_total = int(round(area_m2 / SQM_PER_ACRE * 100.0))
    return cents_total // 100, cents_total % 100


def ha_ares(area_m2):
    """(hectares, ares) rounded to the are: 10400 m2 -> (1, 4)."""
    ares_total = int(round(area_m2 / 100.0))
    return ares_total // 100, ares_total % 100


def fmt_acre_cents(area_m2):
    a, c = acre_cents(area_m2)
    return "%d.%02d" % (a, c)


def fmt_ha_ares(area_m2):
    h, a = ha_ares(area_m2)
    return "%d.%02d" % (h, a)


def area_to_m2(value, unit):
    """unit: 'acre', 'ha', 'm2'."""
    return {"acre": value * SQM_PER_ACRE, "ha": value * 10000.0}.get(unit, value)


# ---------------------------------------------------------------- rings -------------------------------------
def ring_area_signed(pts):
    """Shoelace, positive when the ring runs counter-clockwise (y up)."""
    s = 0.0
    n = len(pts)
    for i in range(n):
        x1, y1 = pts[i]
        x2, y2 = pts[(i + 1) % n]
        s += x1 * y2 - x2 * y1
    return s / 2.0


def open_ring(pts, tol=1e-9):
    """Drop the repeated closing point."""
    pts = [tuple(p) for p in pts]
    if len(pts) > 1 and abs(pts[0][0] - pts[-1][0]) <= tol and abs(pts[0][1] - pts[-1][1]) <= tol:
        pts = pts[:-1]
    return pts


def number_ring(pts, start="north"):
    """Return the ring as a list of (original_index, (x, y)) in print order.

    start='north': clockwise, node 1 = the north-most corner (largest y; the western one when tied) - the way the
    Bhunaksha sheet numbers its nodes.  start='first': keep the order and first vertex stored in the layer."""
    pts = open_ring(pts)
    idx = list(range(len(pts)))
    if start != "north" or len(pts) < 3:
        return [(i, pts[i]) for i in idx]
    if ring_area_signed(pts) > 0:                  # counter-clockwise -> reverse to clockwise
        idx.reverse()
    k = max(range(len(idx)), key=lambda j: (round(pts[idx[j]][1], 6), -pts[idx[j]][0]))
    idx = idx[k:] + idx[:k]
    return [(i, pts[i]) for i in idx]


def dist(a, b):
    return math.hypot(b[0] - a[0], b[1] - a[1])


def side_lengths(nodes):
    """Length of edge i = node i -> node i+1 (the last one closes back to node 1)."""
    n = len(nodes)
    return [dist(nodes[i], nodes[(i + 1) % n]) for i in range(n)]


# ---------------------------------------------------------------- neighbours --------------------------------
def _overlap(p, q, a, b, tol):
    """Length of segment p-q that lies along segment a-b (collinear within `tol`)."""
    dx, dy = q[0] - p[0], q[1] - p[1]
    L = math.hypot(dx, dy)
    if L < 1e-12:
        return 0.0
    ux, uy = dx / L, dy / L

    def off(r):                                   # distance of r from the line p-q
        return abs((r[0] - p[0]) * uy - (r[1] - p[1]) * ux)
    if off(a) > tol or off(b) > tol:
        return 0.0
    ta = (a[0] - p[0]) * ux + (a[1] - p[1]) * uy
    tb = (b[0] - p[0]) * ux + (b[1] - p[1]) * uy
    lo, hi = max(0.0, min(ta, tb)), min(L, max(ta, tb))
    return max(0.0, hi - lo)


def prepare_rings(others):
    """{lpm: [rings]} -> {lpm: [(open ring, (xmin, ymin, xmax, ymax)), ...]}  (computed ONCE, not for every edge)."""
    prepared = {}
    for lpm, rings in others.items():
        lst = []
        for ring in rings:
            r = open_ring(ring)
            if len(r) < 2:
                continue
            xs = [pt[0] for pt in r]
            ys = [pt[1] for pt in r]
            lst.append((r, (min(xs), min(ys), max(xs), max(ys))))
        prepared[lpm] = lst
    return prepared


def side_neighbours(nodes, others, tol=0.15, min_share=0.25):
    """For every edge of `nodes` find the neighbour that shares most of it.

    nodes   list of (x, y), numbered ring (open)
    others  {lpm: [ring, ring, ...]}  rings of the other polygons (open or closed lists of (x, y))
    Returns a list (one entry per edge) of lpm or None (nobody shares at least `min_share` of the edge)."""
    n = len(nodes)
    res = []
    prepared = prepare_rings(others)                  # once per call: the old code re-opened every ring per edge
    for i in range(n):
        p, q = nodes[i], nodes[(i + 1) % n]
        L = dist(p, q)
        best, best_len = None, 0.0
        xmin, xmax = min(p[0], q[0]) - tol, max(p[0], q[0]) + tol
        ymin, ymax = min(p[1], q[1]) - tol, max(p[1], q[1]) + tol
        for lpm, rings in prepared.items():
            tot = 0.0
            for r, bb in rings:
                if bb[2] < xmin or bb[0] > xmax or bb[3] < ymin or bb[1] > ymax:
                    continue                           # this ring is nowhere near the edge
                m = len(r)
                for j in range(m):
                    a, b = r[j], r[(j + 1) % m]
                    if max(a[0], b[0]) < xmin or min(a[0], b[0]) > xmax or max(a[1], b[1]) < ymin \
                            or min(a[1], b[1]) > ymax:
                        continue
                    tot += _overlap(p, q, a, b, tol)
            if tot > best_len:
                best, best_len = lpm, tot
        res.append(best if L > 0 and best_len >= min_share * L else None)
    return res


def neighbour_stubs(nodes, others, length, tol=0.15):
    """Short pieces of the neighbours' own boundary lines that leave each node of the parcel to the outside
    (the blue ticks of the Bhunaksha sheet).  Returns [((x1, y1), (x2, y2)), ...] starting at the node."""
    stubs, seen = [], set()
    n = len(nodes)
    prepared = prepare_rings(others)

    def on_boundary(pt):                          # pt lies on the parcel's own outline
        for i in range(n):
            a, b = nodes[i], nodes[(i + 1) % n]
            if _seg_dist(pt, a, b) <= tol:
                return True
        return False

    for node in nodes:
        for rings in prepared.values():
            for r, bb in rings:
                if bb[2] < node[0] - tol or bb[0] > node[0] + tol or bb[3] < node[1] - tol or bb[1] > node[1] + tol:
                    continue                      # the node is not near this ring
                m = len(r)
                for j in range(m):
                    if dist(r[j], node) > tol:
                        continue
                    for k in ((j + 1) % m, (j - 1) % m):
                        far = r[k]
                        d = dist(node, far)
                        if d < 1e-9:
                            continue
                        mid = ((node[0] + far[0]) / 2.0, (node[1] + far[1]) / 2.0)
                        if on_boundary(mid):          # this neighbour edge runs along our own outline
                            continue
                        f = min(1.0, length / d)
                        end = (node[0] + (far[0] - node[0]) * f, node[1] + (far[1] - node[1]) * f)
                        key = (round(node[0], 2), round(node[1], 2), round(end[0], 1), round(end[1], 1))
                        if key in seen:
                            continue
                        seen.add(key)
                        stubs.append((tuple(node), end))
    return stubs


def _seg_dist(pt, a, b):
    dx, dy = b[0] - a[0], b[1] - a[1]
    L2 = dx * dx + dy * dy
    if L2 < 1e-18:
        return dist(pt, a)
    t = max(0.0, min(1.0, ((pt[0] - a[0]) * dx + (pt[1] - a[1]) * dy) / L2))
    return dist(pt, (a[0] + t * dx, a[1] + t * dy))


# ---------------------------------------------------------------- scale -------------------------------------
def nice_scale(needed):
    """Smallest standard scale (1:N) that is not smaller than `needed`."""
    for s in SCALES:
        if s >= needed:
            return s
    return int(math.ceil(needed / 1000.0) * 1000)


def text_angle(p, q):
    """Rotation (degrees, clockwise, as layout items use it) that makes text run along p -> q while staying
    readable (never upside down).  y is north-up."""
    ang = math.degrees(math.atan2(-(q[1] - p[1]), q[0] - p[0]))      # layout y points down
    if ang > 90:
        ang -= 180
    elif ang <= -90:
        ang += 180
    return ang


def outward_normal(p, q, clockwise=True):
    """Unit vector pointing out of the polygon for edge p->q (y up).  For a clockwise ring the outside is the
    left-hand side of the direction of travel."""
    dx, dy = q[0] - p[0], q[1] - p[1]
    L = math.hypot(dx, dy) or 1.0
    nx, ny = -dy / L, dx / L                       # left normal
    return (nx, ny) if clockwise else (-nx, -ny)


def fit_size(text, width_mm, max_pt, min_pt=6.0, em=0.55):
    """Largest font size (pt) <= max_pt for which `text` should fit `width_mm` (rough: average glyph = 0.55 em)."""
    n = max(len(text), 1)
    pt = width_mm / (n * em * 0.3528)
    return max(min_pt, min(max_pt, pt))
