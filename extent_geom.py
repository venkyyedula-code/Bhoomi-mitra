# -*- coding: utf-8 -*-
"""Make the REAL polygon areas follow the adjusted extents of 'Match extents' - pure Python, no QGIS.

Idea: two neighbours exchange a sliver of area through the boundary they share.  A new corner is inserted
in the middle of their longest shared side and pushed sideways by h = 2*dA / L (a triangle of area dA); the
same corner is put in BOTH polygons, so no gap and no overlap can appear, and nothing else moves.

A polygon is   parts -> rings -> [(x, y), ...]   (rings are NOT closed; ring 0 of a part is the outer ring).
"""
import math


# ----------------------------------------------------------------------------------------------
# geometry helpers
# ----------------------------------------------------------------------------------------------
def ring_area(r):
    s = 0.0
    for i in range(len(r)):
        x1, y1 = r[i]
        x2, y2 = r[(i + 1) % len(r)]
        s += x1 * y2 - x2 * y1
    return abs(s) / 2.0


def poly_area(poly):
    return sum(ring_area(rings[0]) - sum(ring_area(h) for h in rings[1:]) for rings in poly)


def copy_poly(poly):
    return [[list(map(tuple, r)) for r in rings] for rings in poly]


def point_in_poly(pt, poly):
    """Even-odd test over every ring of every part."""
    x, y = pt
    inside = False
    for rings in poly:
        for r in rings:
            n = len(r)
            for i in range(n):
                x1, y1 = r[i]
                x2, y2 = r[(i + 1) % n]
                if (y1 > y) != (y2 > y) and x < (x2 - x1) * (y - y1) / (y2 - y1) + x1:
                    inside = not inside
    return inside


def _key(p, eps):
    return (round(p[0] / eps), round(p[1] / eps))


def shared_segments(a, b, eps):
    """Sides that both polygons have (same two corners).  Longest first:
    [(length, p, q, (part, ring, i) in a, (part, ring, j) in b)]"""
    where_b = {}
    for pi, rings in enumerate(b):
        for ri, r in enumerate(rings):
            n = len(r)
            for j in range(n):
                where_b[(_key(r[j], eps), _key(r[(j + 1) % n], eps))] = (pi, ri, j)
    out = []
    for pi, rings in enumerate(a):
        for ri, r in enumerate(rings):
            n = len(r)
            for i in range(n):
                p, q = r[i], r[(i + 1) % n]
                loc = where_b.get((_key(q, eps), _key(p, eps))) or where_b.get((_key(p, eps), _key(q, eps)))
                if loc:
                    out.append((math.hypot(q[0] - p[0], q[1] - p[1]), p, q, (pi, ri, i), loc))
    out.sort(key=lambda s: -s[0])
    return out


def _find_side(poly, p, q, eps):
    """(part, ring, i) of the side p-q (either direction) in `poly`, or None."""
    kp, kq = _key(p, eps), _key(q, eps)
    for pi, rings in enumerate(poly):
        for ri, r in enumerate(rings):
            n = len(r)
            for i in range(n):
                k1, k2 = _key(r[i], eps), _key(r[(i + 1) % n], eps)
                if (k1 == kp and k2 == kq) or (k1 == kq and k2 == kp):
                    return pi, ri, i
    return None


MAX_SIDES = 8          # the exchanged area is spread over at most this many (the longest) shared sides


def transfer(a, b, dA, eps, min_side=0.0):
    """Move area dA (planar units, + = a grows, - = a shrinks) from b to a through their shared boundary.
    Changes a and b in place.  Returns the first pushed corner, or None when they share no side at all.

    The area is spread over the longest shared sides in proportion to their length, so the corner is pushed
    sideways by h = 2*dA / (total length) only - never a spike on one short side.  Sides shorter than
    `min_side` are used only when there is nothing longer."""
    if abs(dA) < 1e-15:
        return a and b and True
    segs = [sg for sg in shared_segments(a, b, eps) if sg[0] > 0]
    if not segs:
        return None
    good = [sg for sg in segs if sg[0] >= min_side]
    use = (good or segs)[:MAX_SIDES]
    total = sum(sg[0] for sg in use)
    first = None
    for L, p, q, _la, _lb in use:
        la, lb = _find_side(a, p, q, eps), _find_side(b, p, q, eps)
        if la is None or lb is None:
            continue
        part = dA * L / total
        mx, my = (p[0] + q[0]) / 2.0, (p[1] + q[1]) / 2.0
        nx, ny = (q[1] - p[1]) / L, -(q[0] - p[0]) / L            # a unit normal
        d = L * 1e-4
        if point_in_poly((mx + nx * d, my + ny * d), a):          # make it point OUT of a
            nx, ny = -nx, -ny
        h = 2.0 * part / L
        m = (mx + nx * h, my + ny * h)
        a[la[0]][la[1]].insert(la[2] + 1, m)
        b[lb[0]][lb[1]].insert(lb[2] + 1, m)
        if first is None:
            first = m
    return first


# ----------------------------------------------------------------------------------------------
# neighbours whose corners do not match (T-junctions): add the missing corners first
# ----------------------------------------------------------------------------------------------
def _perp(pt, p, q, L):
    return abs((q[0] - p[0]) * (p[1] - pt[1]) - (p[0] - pt[0]) * (q[1] - p[1])) / L


def _along(pt, p, q, L):
    return ((pt[0] - p[0]) * (q[0] - p[0]) + (pt[1] - p[1]) * (q[1] - p[1])) / L


def _next_insertion(a, b, tol, eps):
    for pi, ra in enumerate(a):
        for ri, r in enumerate(ra):
            n = len(r)
            for i in range(n):
                p, q = r[i], r[(i + 1) % n]
                L = math.hypot(q[0] - p[0], q[1] - p[1])
                if L <= eps:
                    continue
                for pj, rb in enumerate(b):
                    for rj, w in enumerate(rb):
                        m = len(w)
                        for j in range(m):
                            u, v = w[j], w[(j + 1) % m]
                            Lb = math.hypot(v[0] - u[0], v[1] - u[1])
                            if Lb <= eps:
                                continue
                            if _perp(u, p, q, L) > tol or _perp(v, p, q, L) > tol:
                                continue
                            tu, tv = _along(u, p, q, L), _along(v, p, q, L)
                            if min(L, max(tu, tv)) - max(0.0, min(tu, tv)) <= max(eps, tol):
                                continue                                  # they only touch, they do not run along
                            for pt, t in ((u, tu), (v, tv)):
                                if tol < t < L - tol:
                                    return "a", (pi, ri, i), pt
                            for pt in (p, q):
                                t = _along(pt, u, v, Lb)
                                if tol < t < Lb - tol:
                                    return "b", (pj, rj, j), pt
    return None


def snap_corners(a, b, tol, eps):
    """Corners of `a` and `b` that lie within tol of each other but are not the same point: the corner of `a`
    moves onto the corner of `b`.  Returns how many were moved."""
    n = 0
    for rings in a:
        for r in rings:
            for i, pt in enumerate(r):
                for rb in b:
                    hit = None
                    for w in rb:
                        for v in w:
                            d = math.hypot(pt[0] - v[0], pt[1] - v[1])
                            if eps < d <= tol:
                                hit = v
                                break
                        if hit:
                            break
                    if hit:
                        r[i] = tuple(hit)
                        n += 1
                        break
    return n


def split_at_overlaps(a, b, tol, eps, limit=400):
    """Where a side of `a` and a side of `b` run along each other but do not have the same two corners (a
    T-junction: one polygon has a corner where the other has none), add the missing corner to the polygon that
    lacks it - the very coordinates of the other polygon's corner.  Changes a and b in place.
    Returns (corners added to a, corners added to b)."""
    na = nb = 0
    na += snap_corners(a, b, tol, eps)
    for _ in range(limit):
        hit = _next_insertion(a, b, tol, eps)
        if hit is None:
            break
        which, (pi, ri, i), pt = hit
        if which == "a":
            a[pi][ri].insert(i + 1, tuple(pt))
            na += 1
        else:
            b[pi][ri].insert(i + 1, tuple(pt))
            nb += 1
    return na, nb


# ----------------------------------------------------------------------------------------------
# who gives area to whom
# ----------------------------------------------------------------------------------------------
MARGIN = 0.4           # a polygon that has to move goes to adj +/- 0.4 (thousandths): safely inside its rounding band


def _shows(v, adj):
    return int(math.floor(v + 0.5)) == int(adj)


def goals(x, adj, nb=None, margin=MARGIN):
    """Real-area goal per polygon (thousandths), moving as few polygons as possible.

    * a polygon that already DISPLAYS its adjusted extent keeps its area;
    * a polygon that does not goes to the nearest value that does (adj +/- margin);
    * the area that thereby appears or disappears is handed to / taken from the polygons with room to spare,
      nearest neighbours of the moved polygons first.
    The total real area never changes.  Returns {fid: goal}, or None when there is not enough room."""
    goal, move = {}, []
    for f, v in x.items():
        lo, hi = adj[f] - margin, adj[f] + margin
        if _shows(v, adj[f]):
            goal[f] = v
        else:
            goal[f] = min(max(v, lo), hi)
            move.append(f)
    r = sum(x.values()) - sum(goal.values())                 # real area still to be placed (+ = goals must go up)
    if abs(r) < 1e-9:
        return goal
    room = {}
    for f in x:
        lo, hi = adj[f] - margin, adj[f] + margin
        room[f] = max(0.0, hi - goal[f]) if r > 0 else max(0.0, goal[f] - lo)
    # nearest to the moved polygons first
    dist = {f: 0 for f in move}
    if nb:
        queue = list(move)
        while queue:
            u = queue.pop(0)
            for v in nb.get(u, ()):
                if v in x and v not in dist:
                    dist[v] = dist[u] + 1
                    queue.append(v)
    order = sorted((f for f in x if room[f] > 1e-12), key=lambda f: (dist.get(f, 10 ** 6), -room[f], f))
    left = abs(r)
    for f in order:
        take = min(room[f], left)
        goal[f] += take if r > 0 else -take
        left -= take
        if left <= 1e-12:
            break
    return goal if left <= 1e-9 else None


def components(fids, edges):
    """Connected groups of polygons.  edges: {(a, b): weight}.  Returns [[fid, ...]] and neighbour map."""
    nb = {f: {} for f in fids}
    for (a, b), w in edges.items():
        if a in nb and b in nb and a != b:
            nb[a][b] = w
            nb[b][a] = w
    seen, out = set(), []
    for f in fids:
        if f in seen:
            continue
        comp, stack = [], [f]
        seen.add(f)
        while stack:
            u = stack.pop()
            comp.append(u)
            for v in nb[u]:
                if v not in seen:
                    seen.add(v)
                    stack.append(v)
        out.append(comp)
    return out, nb


def plan(x, adj, edges, max_share=None):
    """Transfers that bring every polygon to its goal.

    x, adj: {fid: thousandths}; edges: {(a, b): weight (shared length)}.
    Returns (transfers, skipped): transfers = [(a, b, amount)] meaning a GAINS `amount` thousandths from b
    (negative = gives); skipped = [fid] of polygons whose group has no room to share the change."""
    comps, nb = components(sorted(x), edges)
    transfers, skipped = [], []
    for comp in comps:
        xs = {f: x[f] for f in comp}
        goal = goals(xs, {f: adj[f] for f in comp}, nb)
        if goal is None:
            skipped += comp
            continue
        need = {f: goal[f] - x[f] for f in comp}                 # + = must gain area
        if all(abs(v) < 1e-9 for v in need.values()):
            continue
        root = max(comp, key=lambda f: (abs(need[f]), sum(nb[f].values())))
        parent, order, seen, queue = {root: None}, [], {root}, [root]
        while queue:                                             # breadth first, strongest shared sides first
            u = queue.pop(0)
            order.append(u)
            for v in sorted(nb[u], key=lambda v: -nb[u][v]):
                if v not in seen:
                    seen.add(v)
                    parent[v] = u
                    queue.append(v)
        flow = dict(need)
        for u in reversed(order):                                # leaves first
            p = parent[u]
            if p is None:
                continue
            t = flow[u]
            if abs(t) > 1e-9:
                transfers.append((u, p, t))                      # u gains t from its parent ...
                flow[p] += t                                     # ... so the parent needs t more from above
            flow[u] = 0.0
    return transfers, skipped


def apply_plan(polys, transfers, planar_per_thousandth, eps, min_side=0.0):
    """Carry out the transfers on `polys` {fid: polygon} (changed in place).
    planar_per_thousandth: {fid: planar area units that equal 0.001 of the extent unit}.
    Returns the fids that could not be matched (no shared side)."""
    failed = []
    for a, b, t in transfers:
        dA = t * planar_per_thousandth[a]
        if transfer(polys[a], polys[b], dA, eps, min_side) is None:
            failed += [a, b]
    return sorted(set(failed))
