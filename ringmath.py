# -*- coding: utf-8 -*-
"""Pure-Python geometry helpers (no QGIS imports).

Points are plain (x, y) tuples, rings are *open* lists of points (the closing
point is not repeated).  Keeping this module free of QGIS makes it unit-testable
outside QGIS.
"""
import math

PARALLEL_SIN = 0.02      # sides closer to parallel than this are not intersected


# ----------------------------------------------------------------------
# basics
# ----------------------------------------------------------------------
def dist(a, b):
    return math.hypot(b[0] - a[0], b[1] - a[1])


def signed_area(pts):
    """Shoelace area, positive for counter-clockwise rings."""
    s = 0.0
    n = len(pts)
    for i in range(n):
        x1, y1 = pts[i]
        x2, y2 = pts[(i + 1) % n]
        s += x1 * y2 - x2 * y1
    return 0.5 * s


def line_intersection(p, u, q, v):
    """Intersection of the lines p + s*u and q + t*v, or None if parallel."""
    cr = u[0] * v[1] - u[1] * v[0]
    if abs(cr) < 1e-15:
        return None
    wx, wy = q[0] - p[0], q[1] - p[1]
    s = (wx * v[1] - wy * v[0]) / cr
    return (p[0] + s * u[0], p[1] + s * u[1])


def point_segment_distance(p, a, b):
    """Distance from p to the segment ab, and the parameter f in [0, 1]."""
    dx, dy = b[0] - a[0], b[1] - a[1]
    l2 = dx * dx + dy * dy
    if l2 == 0:
        return dist(p, a), 0.0
    f = ((p[0] - a[0]) * dx + (p[1] - a[1]) * dy) / l2
    f = max(0.0, min(1.0, f))
    return dist(p, (a[0] + f * dx, a[1] + f * dy)), f


def nearest_on_ring(p, ring):
    """(distance, point, edge_index, fraction) of the ring point nearest to p."""
    best = None
    n = len(ring)
    for i in range(n):
        a, b = ring[i], ring[(i + 1) % n]
        d, f = point_segment_distance(p, a, b)
        if best is None or d < best[0]:
            best = (d, (a[0] + f * (b[0] - a[0]), a[1] + f * (b[1] - a[1])), i, f)
    return best


def ray_ring_hits(origin, direction, ring, eps=1e-12):
    """All (t, point) where the ray origin + t*direction (t > eps) meets the ring."""
    hits = []
    n = len(ring)
    for i in range(n):
        a, b = ring[i], ring[(i + 1) % n]
        e = (b[0] - a[0], b[1] - a[1])
        cr = direction[0] * e[1] - direction[1] * e[0]
        if abs(cr) < 1e-15:
            continue
        wx, wy = a[0] - origin[0], a[1] - origin[1]
        t = (wx * e[1] - wy * e[0]) / cr
        s = (wx * direction[1] - wy * direction[0]) / cr
        if t > eps and -1e-12 <= s <= 1 + 1e-12:
            hits.append((t, (origin[0] + t * direction[0], origin[1] + t * direction[1])))
    hits.sort(key=lambda h: h[0])
    return hits


# ----------------------------------------------------------------------
# clustering / node cleaning
# ----------------------------------------------------------------------
def cluster_points(pts, tol, joinable=None):
    """Single-linkage clusters of points closer than tol.

    joinable(i, j) may veto a pair.  Returns a list of index lists (only the
    clusters with more than one member).
    """
    n = len(pts)
    if n < 2 or tol <= 0:
        return []
    cell = tol
    grid = {}
    for i, (x, y) in enumerate(pts):
        grid.setdefault((math.floor(x / cell), math.floor(y / cell)), []).append(i)
    parent = list(range(n))

    def find(a):
        while parent[a] != a:
            parent[a] = parent[parent[a]]
            a = parent[a]
        return a

    for (cx, cy), idxs in grid.items():
        for dx in (-1, 0, 1):
            for dy in (-1, 0, 1):
                nb = grid.get((cx + dx, cy + dy))
                if nb is None:
                    continue
                for i in idxs:
                    for j in nb:
                        if j <= i or dist(pts[i], pts[j]) > tol:
                            continue
                        if joinable is not None and not joinable(i, j):
                            continue
                        ri, rj = find(i), find(j)
                        if ri != rj:
                            parent[rj] = ri
    groups = {}
    for i in range(n):
        groups.setdefault(find(i), []).append(i)
    return [g for g in groups.values() if len(g) > 1]


def dedupe_ring(ring, tol, protected=None):
    """Remove consecutive (cyclic) points closer than tol.

    A protected point (shared node) is preferred over an unprotected one.
    Returns (new_ring, removed_points).
    """
    prot = protected or (lambda p: False)
    out, removed = [], []
    for p in ring:
        if out and dist(p, out[-1]) <= tol:
            if prot(p) and not prot(out[-1]):
                removed.append(out[-1])
                out[-1] = p
            else:
                removed.append(p)
            continue
        out.append(p)
    while len(out) > 1 and dist(out[0], out[-1]) <= tol:
        if prot(out[0]) and not prot(out[-1]):
            removed.append(out.pop())
        else:
            removed.append(out.pop(0))
    return out, removed


def remove_spikes(ring, sin_tol=1e-9):
    """Remove the tip of zero-width spikes (the path goes out and back on the
    same line).  Returns (new_ring, removed_points)."""
    out = list(ring)
    removed = []
    changed = True
    while changed and len(out) > 3:
        changed = False
        n = len(out)
        for i in range(n):
            a, b, c = out[i - 1], out[i], out[(i + 1) % n]
            ba = (a[0] - b[0], a[1] - b[1])
            bc = (c[0] - b[0], c[1] - b[1])
            la, lc = math.hypot(*ba), math.hypot(*bc)
            if la == 0 or lc == 0:
                continue
            cr = abs(ba[0] * bc[1] - ba[1] * bc[0]) / (la * lc)
            dot = ba[0] * bc[0] + ba[1] * bc[1]
            if cr <= sin_tol and dot > 0:
                removed.append(b)
                out.pop(i)
                changed = True
                break
    return out, removed


def _dp_chain(chain, tol):
    """Douglas-Peucker on an open chain; the end points are always kept."""
    n = len(chain)
    if n < 3:
        return list(chain)
    keep = [False] * n
    keep[0] = keep[-1] = True
    stack = [(0, n - 1)]
    while stack:
        i, j = stack.pop()
        if j <= i + 1:
            continue
        a, b = chain[i], chain[j]
        dmax, idx = -1.0, -1
        for k in range(i + 1, j):
            d, _f = point_segment_distance(chain[k], a, b)
            if d > dmax:
                dmax, idx = d, k
        if dmax > tol:
            keep[idx] = True
            stack.append((i, idx))
            stack.append((idx, j))
    return [p for p, k in zip(chain, keep) if k]


def simplify_ring(ring, tol, protected=None):
    """Remove vertices that deviate less than tol from the line through their
    neighbours (Douglas-Peucker on a closed ring).  Protected points are kept.
    The result never deviates more than tol from the input.
    Returns (new_ring, removed_points)."""
    n = len(ring)
    if n <= 3 or tol <= 0:
        return list(ring), []
    prot = protected or (lambda p: False)
    anchors = [i for i, p in enumerate(ring) if prot(p)]
    a0 = anchors[0] if anchors else 0
    if len(anchors) < 2:
        far = max(range(n), key=lambda i: dist(ring[i], ring[a0]))
        anchors = sorted(set(anchors + [a0, far]))
    kept_idx = set()
    for k in range(len(anchors)):
        s, e = anchors[k], anchors[(k + 1) % len(anchors)]
        chain = []
        i = s
        while True:
            chain.append(i)
            if i == e and len(chain) > 1:
                break
            i = (i + 1) % n
            if len(chain) > n + 1:
                break
        pts = [ring[j] for j in chain]
        keep = _dp_keep_mask(pts, tol)
        for j, kp in zip(chain, keep):
            if kp:
                kept_idx.add(j)
    new = [ring[i] for i in range(n) if i in kept_idx]
    if len(new) < 3:
        return list(ring), []
    removed = [ring[i] for i in range(n) if i not in kept_idx]
    return new, removed


def _dp_keep_mask(chain, tol):
    n = len(chain)
    keep = [False] * n
    keep[0] = keep[-1] = True
    stack = [(0, n - 1)]
    while stack:
        i, j = stack.pop()
        if j <= i + 1:
            continue
        a, b = chain[i], chain[j]
        dmax, idx = -1.0, -1
        for k in range(i + 1, j):
            d, _f = point_segment_distance(chain[k], a, b)
            if d > dmax:
                dmax, idx = d, k
        if dmax > tol:
            keep[idx] = True
            stack.append((i, idx))
            stack.append((idx, j))
    return keep


# ----------------------------------------------------------------------
# fixed-area resizing
# ----------------------------------------------------------------------
class RingModel:
    """A polygon ring described by its straight *sides* (runs of collinear
    edges).  Moving a side parallel to itself keeps the directions of all
    other sides: the corners slide along the neighbouring sides.

    Offsets are signed distances along the OUTWARD normal of a side.
    """

    def __init__(self, pts):
        pts = [tuple(p) for p in pts]
        if len(pts) > 1 and pts[0] == pts[-1]:
            pts.pop()
        # drop exact duplicates
        clean = []
        for p in pts:
            if not clean or dist(p, clean[-1]) > 0:
                clean.append(p)
        if len(clean) > 1 and dist(clean[0], clean[-1]) == 0:
            clean.pop()
        self.pts = clean
        n = len(clean)
        self.ok = False
        self.sides = []
        if n < 3:
            return
        self.ccw = signed_area(clean) > 0
        dirs = []
        for i in range(n):
            a, b = clean[i], clean[(i + 1) % n]
            ln = dist(a, b)
            dirs.append(((b[0] - a[0]) / ln, (b[1] - a[1]) / ln))

        def collinear(i, j):
            cr = dirs[i][0] * dirs[j][1] - dirs[i][1] * dirs[j][0]
            dt = dirs[i][0] * dirs[j][0] + dirs[i][1] * dirs[j][1]
            return abs(cr) < 1e-7 and dt > 0

        start = None
        for i in range(n):
            if not collinear(i - 1, i):
                start = i
                break
        if start is None:
            return
        i = 0
        while i < n:
            first = (start + i) % n
            j = i
            while j + 1 < n and collinear((start + j) % n, (start + j + 1) % n):
                j += 1
            edges = [(start + e) % n for e in range(i, j + 1)]
            a = first
            b = (edges[-1] + 1) % n
            interior = [(e + 1) % n for e in edges[:-1]]
            pa, pb = clean[a], clean[b]
            ln = dist(pa, pb)
            u = ((pb[0] - pa[0]) / ln, (pb[1] - pa[1]) / ln)
            nrm = (u[1], -u[0]) if self.ccw else (-u[1], u[0])
            fr = [dist(pa, clean[v]) / ln for v in interior]
            self.sides.append({"a": a, "b": b, "interior": interior, "frac": fr,
                               "u": u, "n": nrm, "len": ln})
            i = j + 1
        self.ok = len(self.sides) >= 3

    # -- geometry -------------------------------------------------------
    def area(self, pts=None):
        pts = self.pts if pts is None else pts
        a = signed_area(pts)
        return a if self.ccw else -a

    def side_midpoint(self, k):
        s = self.sides[k]
        a, b = self.pts[s["a"]], self.pts[s["b"]]
        return (0.5 * (a[0] + b[0]), 0.5 * (a[1] + b[1]))

    def nearest_side(self, p):
        """(distance, side index) of the side closest to point p."""
        best = (float("inf"), -1)
        for k, s in enumerate(self.sides):
            d, _f = point_segment_distance(p, self.pts[s["a"]], self.pts[s["b"]])
            if d < best[0]:
                best = (d, k)
        return best

    def positions(self, offsets):
        """New ring points after moving sides {side_index: offset}."""
        sides = self.sides
        ns = len(sides)
        new = list(self.pts)
        junction = {}
        for k in range(ns):
            s = sides[k]
            pr = sides[k - 1]
            o_pr = offsets.get((k - 1) % ns, 0.0)
            o_k = offsets.get(k, 0.0)
            p0 = self.pts[s["a"]]
            if o_pr == 0.0 and o_k == 0.0:
                junction[s["a"]] = p0
                continue
            lp = (p0[0] + pr["n"][0] * o_pr, p0[1] + pr["n"][1] * o_pr)
            lk = (p0[0] + s["n"][0] * o_k, p0[1] + s["n"][1] * o_k)
            sin = abs(pr["u"][0] * s["u"][1] - pr["u"][1] * s["u"][0])
            x = None
            if sin >= PARALLEL_SIN:
                x = line_intersection(lp, pr["u"], lk, s["u"])
            if x is None:
                f = 0.5 if (o_pr != 0.0 and o_k != 0.0) else 1.0
                x = (p0[0] + f * (pr["n"][0] * o_pr + s["n"][0] * o_k),
                     p0[1] + f * (pr["n"][1] * o_pr + s["n"][1] * o_k))
            junction[s["a"]] = x
        for k in range(ns):
            s = sides[k]
            pa, pb = junction[s["a"]], junction[s["b"]]
            new[s["a"]] = pa
            for v, f in zip(s["interior"], s["frac"]):
                new[v] = (pa[0] + f * (pb[0] - pa[0]), pa[1] + f * (pb[1] - pa[1]))
        return new

    # -- compensation -----------------------------------------------------
    def compensators(self, drag, mode):
        """{side: weight} of the sides that absorb the area change."""
        ns = len(self.sides)
        if mode == "next":
            return {(drag + 1) % ns: 1.0}
        if mode == "previous":
            return {(drag - 1) % ns: 1.0}
        if mode == "adjacent":
            return {(drag + 1) % ns: 1.0, (drag - 1) % ns: 1.0}
        if mode == "all":
            return {k: 1.0 for k in range(ns) if k != drag}
        # "opposite" (default)
        nd = self.sides[drag]["n"]
        best, bk = None, None
        for k, s in enumerate(self.sides):
            if k == drag:
                continue
            score = -(nd[0] * s["n"][0] + nd[1] * s["n"][1])
            key = (round(score, 6), s["len"])
            if best is None or key > best:
                best, bk = key, k
        return {bk: 1.0}

    def solve(self, drag, drag_offset, comp, target):
        """Offset the dragged side and rescale the compensating sides so that
        the ring area equals target.  Returns the new ring or None."""
        base = {drag: drag_offset} if drag is not None else {}
        scale = math.sqrt(max(abs(target), 1e-12))
        tol_a = max(abs(target), 1e-12) * 1e-12

        def make(t):
            offs = dict(base)
            for s, w in comp.items():
                offs[s] = offs.get(s, 0.0) + w * t
            return self.positions(offs)

        def f(t):
            pts = make(t)
            return self.area(pts) - target, pts

        t = 0.0
        h = scale * 1e-6
        fv, pts = f(t)
        for _ in range(60):
            if abs(fv) <= tol_a:
                return pts
            fv2, _p = f(t + h)
            d = (fv2 - fv) / h
            if abs(d) < 1e-14 * scale:
                return None
            step = -fv / d
            lim = 10.0 * scale
            step = max(-lim, min(lim, step))
            t += step
            fv, pts = f(t)
        return pts if abs(fv) <= max(abs(target), 1e-12) * 1e-9 else None

    # -- individual corner moves ----------------------------------------------
    # A "corner" k is the junction at the start of side k (pts[sides[k]["a"]]).
    # Points lying on a straight side between two corners follow their side.
    def corner_point(self, k):
        return self.pts[self.sides[k]["a"]]

    def corner_positions(self, moves):
        """New ring points after moving corners {corner_index: (x, y)}.  Points
        in the middle of a straight side keep their fraction along the side."""
        sides = self.sides
        junction = {}
        for k, s in enumerate(sides):
            junction[s["a"]] = moves.get(k, self.pts[s["a"]])
        new = list(self.pts)
        for k, s in enumerate(sides):
            pa, pb = junction[s["a"]], junction[s["b"]]
            new[s["a"]] = pa
            for v, f in zip(s["interior"], s["frac"]):
                new[v] = (pa[0] + f * (pb[0] - pa[0]), pa[1] + f * (pb[1] - pa[1]))
        return new

    def _slide_dir(self, c, drag, base_moves):
        """Unit direction in which corner c slides along one of its own sides
        (so that side keeps its line), signed so a positive step increases the
        area.  Sides not touching the dragged corner are preferred."""
        ns = len(self.sides)
        cands = []
        for side in ((c - 1) % ns, c):          # side ending at c, side starting at c
            touches = drag in (side, (side + 1) % ns)
            cands.append((touches, side))
        cands.sort(key=lambda t: t[0])           # False (not touching) first
        base = self.area(self.corner_positions(base_moves))
        eps = max(math.sqrt(abs(base)), 1e-12) * 1e-3
        best = None
        for touches, side in cands:
            u = self.sides[side]["u"]
            p = base_moves.get(c, self.corner_point(c))
            mv = dict(base_moves)
            mv[c] = (p[0] + eps * u[0], p[1] + eps * u[1])
            lever = (self.area(self.corner_positions(mv)) - base) / eps
            if best is None:
                best = (u, lever)
                if abs(lever) > 1e-3 * math.sqrt(abs(base)):
                    break
            elif abs(lever) > 2.0 * abs(best[1]):
                best = (u, lever)
        u, lever = best
        if abs(lever) < 1e-12:
            return None
        return u if lever > 0 else (-u[0], -u[1])

    def corner_candidates(self, drag, mode):
        ns = len(self.sides)
        if mode == "previous":
            return [[(drag - 1) % ns]]
        if mode == "next":
            return [[(drag + 1) % ns]]
        if mode == "opposite":
            return [[(drag + ns // 2) % ns]]
        if mode == "both":
            return [sorted({(drag - 1) % ns, (drag + 1) % ns})]
        return [[(drag - 1) % ns], [(drag + 1) % ns]]       # auto

    def solve_corner(self, drag, pos, mode, target, lock=True):
        """Move corner `drag` to pos.  With lock, other corner(s) slide along
        their own sides so the area equals target.

        Returns (ring, {corner: displacement_distance}) or None.  In "auto"
        mode the adjacent corner that needs the smaller correction wins.
        """
        base = {drag: pos}
        if not lock:
            return self.corner_positions(base), {}
        best = None
        for group in self.corner_candidates(drag, mode):
            dirs = {}
            for c in group:
                if c == drag:
                    continue
                u = self._slide_dir(c, drag, base)
                if u is not None:
                    dirs[c] = u
            if not dirs:
                continue
            res = self._solve_slide(base, dirs, target)
            if res is None:
                continue
            ring, t = res
            if best is None or abs(t) < best[2]:
                best = (ring, {c: abs(t) for c in dirs}, abs(t), list(dirs))
        if best is None:
            return None
        return best[0], best[1]

    def _solve_slide(self, base, dirs, target):
        scale = math.sqrt(max(abs(target), 1e-12))
        tol_a = max(abs(target), 1e-12) * 1e-12

        def make(t):
            mv = dict(base)
            for c, u in dirs.items():
                p = self.corner_point(c)
                mv[c] = (p[0] + t * u[0], p[1] + t * u[1])
            return self.corner_positions(mv)

        def f(t):
            pts = make(t)
            return self.area(pts) - target, pts

        t = 0.0
        h = scale * 1e-6
        fv, pts = f(t)
        for _ in range(60):
            if abs(fv) <= tol_a:
                return pts, t
            fv2, _p = f(t + h)
            d = (fv2 - fv) / h
            if abs(d) < 1e-14 * scale:
                return None
            t += max(-10.0 * scale, min(10.0 * scale, -fv / d))
            fv, pts = f(t)
        return (pts, t) if abs(fv) <= max(abs(target), 1e-12) * 1e-9 else None


def map_point_between_rings(p, old_ring, new_ring, tol):
    """Where a point lying on old_ring ends up when the ring is deformed to
    new_ring (same vertex count).  Points not on the ring, or on unmoved
    edges, are returned unchanged."""
    d, _q, i, f = nearest_on_ring(p, old_ring)
    if d > tol:
        return p
    n = len(old_ring)
    j = (i + 1) % n
    if old_ring[i] == new_ring[i] and old_ring[j] == new_ring[j]:
        return p
    a, b = new_ring[i], new_ring[j]
    return (a[0] + f * (b[0] - a[0]), a[1] + f * (b[1] - a[1]))


# ----------------------------------------------------------------------
# helpers for the schematic diagrams
# ----------------------------------------------------------------------
def clip_halfplane(poly, n, c, keep_ge=True):
    """Sutherland-Hodgman clip of a (convex) polygon to n.p >= c (or <= c)."""
    def val(p):
        v = n[0] * p[0] + n[1] * p[1] - c
        return v if keep_ge else -v
    out = []
    m = len(poly)
    for i in range(m):
        a, b = poly[i], poly[(i + 1) % m]
        va, vb = val(a), val(b)
        if va >= 0:
            out.append(a)
        if (va >= 0) != (vb >= 0):
            t = va / (va - vb)
            out.append((a[0] + t * (b[0] - a[0]), a[1] + t * (b[1] - a[1])))
    return out


def split_bands(poly, n, weights):
    """Cut a convex polygon into bands along direction n.  The band widths
    along n are proportional to `weights`.  Returns [polygon, ...] in order."""
    ps = [n[0] * p[0] + n[1] * p[1] for p in poly]
    lo, hi = min(ps), max(ps)
    tot = float(sum(weights))
    edges = [lo]
    for w in weights:
        edges.append(edges[-1] + (hi - lo) * w / tot)
    bands = []
    for k in range(len(weights)):
        g = clip_halfplane(poly, n, edges[k], True)
        if g:
            g = clip_halfplane(g, n, edges[k + 1], False)
        bands.append(g)
    return bands


def centroid(poly):
    if not poly:
        return (0.0, 0.0)
    return (sum(p[0] for p in poly) / len(poly), sum(p[1] for p in poly) / len(poly))
