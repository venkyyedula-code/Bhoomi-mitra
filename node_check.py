# -*- coding: utf-8 -*-
"""Find and fix polygon nodes that are closer than a minimum distance (Bhunaksha: 0.61 m).

Pure Python (no QGIS imports).  Polygons are ``{fid: [[ring, ...], ...]}`` exactly as
``node_cleaner.polygons_xy`` returns them (parts -> open rings -> (x, y) tuples).
``tol`` is in metres.  Coordinates stay in layer units (so untouched nodes are never
altered by rounding); ``scale=(fx, fy)`` gives the metres per layer unit in x and y
(degrees of latitude / longitude are not equally long) and is used for every distance.

Words used here
  site   one location; all vertices (of any polygon) at the same place form one site.
         A site shared by two polygons is a normal joint, not an error.
  issue  two different sites closer than ``tol`` (or one ring that repeats a node).
"""
import math

from .ringmath import dist

DEFAULT_TOL = 0.61          # metres: Bhunaksha minimum distance between nodes
KEEP_AUTO, KEEP_A, KEEP_B, MIDPOINT, CUSTOM = "auto", "keep_a", "keep_b", "midpoint", "custom"

SAME_RING = "same_ring"      # both nodes belong to the same polygon ring
BETWEEN = "between"          # nodes of different polygons / rings (mismatched joint)
DUPLICATE = "duplicate"      # one ring repeats the same node


class Site(object):
    def __init__(self, key, pt, scale=(1.0, 1.0)):
        self.key, self.pt, self.scale = key, pt, scale     # pt in layer units
        self.mpt = (pt[0] * scale[0], pt[1] * scale[1])    # same place in metres
        self.members = []                  # (fid, part, ring, vertex)

    @property
    def fids(self):
        return sorted({m[0] for m in self.members})


class NodeIssue(object):
    def __init__(self, kind, a, b, d):
        self.kind, self.a, self.b, self.dist = kind, a, b, d
        self.uid = 0
        self.status = "open"

    @property
    def fids(self):
        return sorted(set(self.a.fids) | set(self.b.fids))

    @property
    def center(self):
        return ((self.a.pt[0] + self.b.pt[0]) / 2.0, (self.a.pt[1] + self.b.pt[1]) / 2.0)

    def ident(self, grid=1e-3):
        """Stable identity to recognise the same issue after a re-check."""
        g = grid if grid > 0 else 1e-3
        ka = (round(self.a.pt[0] / g), round(self.a.pt[1] / g))
        kb = (round(self.b.pt[0] / g), round(self.b.pt[1] / g))
        return (self.kind,) + tuple(sorted((ka, kb)))


def _key(p, q, scale=(1.0, 1.0)):
    return (int(round(p[0] * scale[0] / q)), int(round(p[1] * scale[1] / q)))


def mdist(a, b):
    """Distance in metres between two sites."""
    return dist(a.mpt, b.mpt)


def build_sites(polys, q, scale=(1.0, 1.0)):
    """{key: Site}.  q = grid in metres: vertices within q of each other are one site."""
    sites = {}
    for fid, parts in polys.items():
        for pi, rings in enumerate(parts):
            for ri, r in enumerate(rings):
                for vi, p in enumerate(r):
                    k = _key(p, q, scale)
                    s = sites.get(k)
                    if s is None:
                        s = sites[k] = Site(k, (p[0], p[1]), scale)
                    s.members.append((fid, pi, ri, vi))
    return sites


def _quant(tol):
    return max(tol * 1e-6, 1e-12)


def find_issues(polys, tol=DEFAULT_TOL, scope=None, flag_duplicates=True, scale=(1.0, 1.0)):
    """All node pairs closer than tol.  `scope` (set of fids) limits the report to
    issues involving one of those polygons; every polygon still takes part in the search
    so joints shared with neighbours are understood.  Returns (issues, sites)."""
    q = _quant(tol)
    sites = build_sites(polys, q, scale)
    issues = []
    if flag_duplicates:
        for s in sites.values():
            seen = {}
            for fid, pi, ri, vi in s.members:
                seen.setdefault((fid, pi, ri), []).append(vi)
            for (fid, pi, ri), vis in seen.items():
                if len(vis) > 1:
                    issues.append(NodeIssue(DUPLICATE, s, s, 0.0))
                    break
    cell = tol
    grid = {}
    for s in sites.values():
        grid.setdefault((math.floor(s.mpt[0] / cell), math.floor(s.mpt[1] / cell)), []).append(s)
    done = set()
    for (cx, cy), lst in grid.items():
        for dx in (-1, 0, 1):
            for dy in (-1, 0, 1):
                nb = grid.get((cx + dx, cy + dy))
                if nb is None:
                    continue
                for a in lst:
                    for b in nb:
                        if a.key >= b.key:
                            continue
                        pair = (a.key, b.key)
                        if pair in done:
                            continue
                        d = mdist(a, b)
                        if d >= tol:
                            continue
                        done.add(pair)
                        ra = {(m[0], m[1], m[2]) for m in a.members}
                        rb = {(m[0], m[1], m[2]) for m in b.members}
                        issues.append(NodeIssue(SAME_RING if ra & rb else BETWEEN, a, b, d))
    if scope is not None:
        issues = [i for i in issues if set(i.fids) & set(scope)]
    issues.sort(key=lambda i: (i.dist, i.center))
    for n, i in enumerate(issues, start=1):
        i.uid = n
    return issues, sites


def _deflection(polys, site):
    """Turning angle (0..pi) of the boundary at this site (large = a real corner)."""
    best = 0.0
    for fid, pi, ri, vi in site.members:
        r = polys[fid][pi][ri]
        n = len(r)
        if n < 3:
            continue
        a, b, c = r[vi - 1], r[vi], r[(vi + 1) % n]
        fx, fy = site.scale
        u = ((b[0] - a[0]) * fx, (b[1] - a[1]) * fy)
        v = ((c[0] - b[0]) * fx, (c[1] - b[1]) * fy)
        lu, lv = math.hypot(*u), math.hypot(*v)
        if lu == 0 or lv == 0:
            continue
        cosang = max(-1.0, min(1.0, (u[0] * v[0] + u[1] * v[1]) / (lu * lv)))
        best = max(best, math.acos(cosang))
    return best


def _prefer(polys, a, b):
    """Which site to keep: the one shared by more polygons, then the sharper corner."""
    na, nb = len(a.fids), len(b.fids)
    if na != nb:
        return a if na > nb else b
    da, db = _deflection(polys, a), _deflection(polys, b)
    if abs(da - db) > 1e-9:
        return a if da > db else b
    return a if (a.members[0] <= b.members[0]) else b


def plan_auto(polys, sites, issues, tol, strategy=KEEP_AUTO):
    """Moves for all issues: {site_key: new_pt}.  Nodes are merged onto an existing node
    (never onto a new position) unless strategy == MIDPOINT.  Chains of closely spaced
    nodes are resolved one pair at a time, nearest first, so the result keeps nodes
    at least `tol` apart wherever possible."""
    rep = {}                                    # site key -> site it was merged into

    def find(s):
        while s.key in rep:
            s = rep[s.key]
        return s
    moves = {}
    for iss in sorted(issues, key=lambda i: i.dist):
        if iss.kind == DUPLICATE:
            continue
        a, b = find(iss.a), find(iss.b)
        if a is b or mdist(a, b) >= tol:
            continue
        if strategy == MIDPOINT:
            mid = ((a.pt[0] + b.pt[0]) / 2.0, (a.pt[1] + b.pt[1]) / 2.0)
            moves[a.key] = mid
            moves[b.key] = mid
            continue
        keep = _prefer(polys, a, b) if strategy == KEEP_AUTO else (a if a.members[0] <= b.members[0] else b)
        drop = b if keep is a else a
        rep[drop.key] = keep
    for k in list(rep):
        moves[k] = find(sites[k]).pt
    return moves


def plan_issue(issue, choice, custom_pt=None, polys=None):
    """Moves ({site_key: new_pt}) fixing one issue.  choice: KEEP_A, KEEP_B, MIDPOINT,
    CUSTOM (custom_pt), KEEP_AUTO (needs polys)."""
    a, b = issue.a, issue.b
    if issue.kind == DUPLICATE:
        return {}
    if choice == KEEP_AUTO:
        keep = _prefer(polys, a, b)
        choice = KEEP_A if keep is a else KEEP_B
    if choice == KEEP_A:
        return {b.key: a.pt}
    if choice == KEEP_B:
        return {a.key: b.pt}
    if choice == MIDPOINT:
        mid = issue.center
        return {a.key: mid, b.key: mid}
    if choice == CUSTOM and custom_pt is not None:
        return {a.key: tuple(custom_pt), b.key: tuple(custom_pt)}
    raise ValueError("Unknown fix choice %r" % (choice,))


def apply_moves(polys, moves, tol=DEFAULT_TOL, scale=(1.0, 1.0), only_keys=None):
    """Apply {site_key: new_pt} and collapse nodes that became identical (or were
    duplicates).  only_keys (set of site keys): collapse repeated nodes only at those
    sites and at the places the moves lead to; None = everywhere.
    Returns (new_polys_for_changed_fids, collapsed_fids, stats)."""
    q = _quant(tol)
    allowed = None
    if only_keys is not None:
        allowed = set(only_keys) | {_key(v, q, scale) for v in moves.values()}
    out, collapsed = {}, []
    stats = {"moved": 0, "removed": 0}
    for fid, parts in polys.items():
        new_parts, changed = [], False
        for rings in parts:
            new_rings = []
            for ri, r in enumerate(rings):
                ring = []
                for p in r:
                    k = _key(p, q, scale)
                    if k in moves:
                        p = moves[k]
                        stats["moved"] += 1
                        changed = True
                    ring.append(p)
                clean = []
                for p in ring:
                    kk = _key(p, q, scale)
                    if clean and kk == _key(clean[-1], q, scale) and (allowed is None or kk in allowed):
                        stats["removed"] += 1
                        changed = True
                        continue
                    clean.append(p)
                while (len(clean) > 1 and _key(clean[0], q, scale) == _key(clean[-1], q, scale)
                       and (allowed is None or _key(clean[0], q, scale) in allowed)):
                    clean.pop()
                    stats["removed"] += 1
                    changed = True
                if len(clean) < 3:
                    if ri == 0:
                        new_rings = None
                        break
                    changed = True
                    continue                      # a collapsed hole disappears
                new_rings.append(clean)
            if new_rings:
                new_parts.append(new_rings)
        if not changed:
            continue
        if not new_parts:
            collapsed.append(fid)
            continue
        out[fid] = new_parts
    return out, collapsed, stats
