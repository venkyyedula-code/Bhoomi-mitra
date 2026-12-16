# -*- coding: utf-8 -*-
"""AutoCAD-style object snap maths - pure Python, no QGIS.

    best = snap_point(segments, cursor, tol, modes, ref=None, centres=())
    -> (kind, (x, y)) or None

segments: [((x1, y1), (x2, y2)), ...]  (every side of every line / polygon ring near the cursor;
          a point feature is a zero-length segment)
modes:    subset of MODES
ref:      the previous point of the tool - needed for "perp"
centres:  [(x, y)] polygon centres / circle centres - used by "cen"
kind:     one of MODES;  priority when several are in reach:  end > int > mid > cen > perp > near
"""
import math

MODES = ("end", "mid", "int", "near", "perp", "cen")
LABEL = {"end": "Endpoint", "mid": "Midpoint", "int": "Intersection", "near": "Nearest (on the line)",
         "perp": "Perpendicular", "cen": "Centre"}
_RANK = {"end": 0, "int": 1, "mid": 2, "cen": 3, "perp": 4, "near": 5}


def _d(a, b):
    return math.hypot(a[0] - b[0], a[1] - b[1])


def closest_on_segment(p, a, b):
    """(point, t) closest to p on segment ab, t in [0, 1]."""
    dx, dy = b[0] - a[0], b[1] - a[1]
    L2 = dx * dx + dy * dy
    if L2 == 0:
        return a, 0.0
    t = ((p[0] - a[0]) * dx + (p[1] - a[1]) * dy) / L2
    t = max(0.0, min(1.0, t))
    return (a[0] + t * dx, a[1] + t * dy), t


def foot_on_segment(p, a, b):
    """Perpendicular foot of p on the segment ab, or None when it falls outside the segment."""
    dx, dy = b[0] - a[0], b[1] - a[1]
    L2 = dx * dx + dy * dy
    if L2 == 0:
        return None
    t = ((p[0] - a[0]) * dx + (p[1] - a[1]) * dy) / L2
    if t < -1e-12 or t > 1 + 1e-12:
        return None
    return (a[0] + t * dx, a[1] + t * dy)


def intersect(a, b, c, d):
    """Crossing point of segments ab and cd, or None (parallel / not touching)."""
    r = (b[0] - a[0], b[1] - a[1])
    s = (d[0] - c[0], d[1] - c[1])
    den = r[0] * s[1] - r[1] * s[0]
    if abs(den) < 1e-18:
        return None
    qp = (c[0] - a[0], c[1] - a[1])
    t = (qp[0] * s[1] - qp[1] * s[0]) / den
    u = (qp[0] * r[1] - qp[1] * r[0]) / den
    if -1e-12 <= t <= 1 + 1e-12 and -1e-12 <= u <= 1 + 1e-12:
        return (a[0] + t * r[0], a[1] + t * r[1])
    return None


def curve_vertices(pts, max_turn=15.0, ratio=1.5):
    """Set of (x, y) vertices that only *sample a smooth curve* (a circle, an arc) and are therefore NOT end points.

    A vertex counts as a curve vertex when the line turns by less than `max_turn` degrees there, and the same is
    true for BOTH of its neighbours, and the two sides next to it are about equally long (within `ratio`) - the
    way a drawn circle or arc is made of many short equal pieces.  The two ends of an open line, real corners
    and survey nodes (unequal sides) are never curve vertices."""
    pts = [(float(p[0]), float(p[1])) for p in pts]
    closed = len(pts) > 3 and pts[0] == pts[-1]
    ring = pts[:-1] if closed else pts
    n = len(ring)
    if n < 5:
        return set()

    def seg(i):                                    # length of the side from vertex i to the next one
        a, b = ring[i % n], ring[(i + 1) % n]
        return math.hypot(b[0] - a[0], b[1] - a[1])

    def turn(i):
        if not closed and (i <= 0 or i >= n - 1):
            return None                            # the ends of an open line
        a, b, c = ring[(i - 1) % n], ring[i % n], ring[(i + 1) % n]
        v1 = (b[0] - a[0], b[1] - a[1])
        v2 = (c[0] - b[0], c[1] - b[1])
        l1, l2 = math.hypot(*v1), math.hypot(*v2)
        if l1 == 0 or l2 == 0:
            return None
        cs = max(-1.0, min(1.0, (v1[0] * v2[0] + v1[1] * v2[1]) / (l1 * l2)))
        return math.degrees(math.acos(cs))

    small = []
    for i in range(n):
        t = turn(i)
        ok = t is not None and t < max_turn
        if ok:
            l1, l2 = seg(i - 1), seg(i)
            ok = l1 > 0 and l2 > 0 and max(l1, l2) / min(l1, l2) <= ratio
        small.append(ok)
    out = set()
    for i in range(n):
        if not small[i]:
            continue
        if closed:
            neigh = small[(i - 1) % n] and small[(i + 1) % n]
        else:
            neigh = i - 1 >= 0 and i + 1 < n and small[i - 1] and small[i + 1]
        if neigh:
            out.add(ring[i])
    return out


def snap_point(segments, cursor, tol, modes, ref=None, centres=(), no_end=frozenset()):
    """`no_end`: vertices that must not act as End points (the many vertices of a circle - see curve_vertices)."""
    modes = set(modes)
    cands = []                                     # (rank, distance, kind, point)

    def add(kind, pt):
        dist = _d(pt, cursor)
        if dist <= tol:
            cands.append((_RANK[kind], dist, kind, pt))

    near_segs = []
    cx, cy = cursor
    reach = tol * 3.0
    for a, b in segments:
        if (a[0] < cx - reach and b[0] < cx - reach) or (a[0] > cx + reach and b[0] > cx + reach) or \
                (a[1] < cy - reach and b[1] < cy - reach) or (a[1] > cy + reach and b[1] > cy + reach):
            continue                                   # far from the cursor: cannot matter (cheap box test)
        pt, _t = closest_on_segment(cursor, a, b)
        if _d(pt, cursor) <= tol * 3.0:
            near_segs.append((a, b))
        if "end" in modes:
            if a not in no_end:
                add("end", a)
            if b not in no_end:
                add("end", b)
        if "mid" in modes and a != b:
            add("mid", ((a[0] + b[0]) / 2.0, (a[1] + b[1]) / 2.0))
        if "near" in modes and a != b:
            add("near", pt)
        if "perp" in modes and ref is not None and a != b:
            f = foot_on_segment(ref, a, b)
            if f is not None:
                add("perp", f)
    if "int" in modes:
        near_segs = near_segs[:40]                 # at most 780 pairs
        for i in range(len(near_segs)):
            for j in range(i + 1, len(near_segs)):
                x = intersect(*near_segs[i], *near_segs[j])
                if x is None:
                    continue
                if no_end and any(v in no_end and _d(x, v) < 1e-9
                                  for v in (*near_segs[i], *near_segs[j])):
                    continue                           # two neighbouring pieces of a circle meet at a vertex - not a crossing
                add("int", x)
    if "cen" in modes:
        for c in centres:
            add("cen", c)
    if not cands:
        return None
    cands.sort(key=lambda c: (c[0], c[1]))
    _r, _dist, kind, pt = cands[0]
    return kind, pt


def ortho(ref, pt, step_deg=90.0):
    """AutoCAD ORTHO / polar lock: pt moved onto the nearest multiple of step_deg direction from ref."""
    dx, dy = pt[0] - ref[0], pt[1] - ref[1]
    L = math.hypot(dx, dy)
    if L == 0:
        return pt
    a = math.degrees(math.atan2(dy, dx))
    a = round(a / step_deg) * step_deg
    return (ref[0] + L * math.cos(math.radians(a)), ref[1] + L * math.sin(math.radians(a)))
