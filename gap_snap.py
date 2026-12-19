# -*- coding: utf-8 -*-
"""Close small gaps between boundary lines (pure Python, no QGIS imports).

A line END that stops a little short of another line (a snapping / digitising error) is moved onto that line:
onto its nearest vertex when one is close, otherwise onto the nearest point of its nearest segment (the point is
also inserted as a vertex of that line, so the two lines share a real node).  Lines that already touch are left alone,
and a line whose two ends almost meet is closed.  Dangling bits and overshoots need no work (polygonize ignores them).

snap_gaps(parts, tol, candidates)
    parts       list of vertex lists [(x, y), ...]; changed IN PLACE
    tol         largest gap to close, in the units of the coordinates
    candidates  callable(xmin, ymin, xmax, ymax) -> indexes of the parts whose box may touch that box
Returns how many line ends were joined.
"""
import math

TOUCH = 1e-9


def _closest_on_segment(p, a, b):
    dx, dy = b[0] - a[0], b[1] - a[1]
    L2 = dx * dx + dy * dy
    if L2 <= 0:
        return a, math.hypot(p[0] - a[0], p[1] - a[1])
    t = ((p[0] - a[0]) * dx + (p[1] - a[1]) * dy) / L2
    t = 0.0 if t < 0 else (1.0 if t > 1 else t)
    q = (a[0] + t * dx, a[1] + t * dy)
    return q, math.hypot(p[0] - q[0], p[1] - q[1])


def clean_parts(parts):
    """Drop repeated points and parts with fewer than 2 distinct points."""
    out = []
    for pts in parts:
        c = []
        for p in pts:
            if not c or abs(p[0] - c[-1][0]) > 0 or abs(p[1] - c[-1][1]) > 0:
                c.append((p[0], p[1]))
        if len(c) >= 2:
            out.append(c)
    return out


def snap_gaps(parts, tol, candidates=None):
    if tol <= 0:
        return 0
    if candidates is None:
        def candidates(*_):
            return range(len(parts))
    joined = 0
    for i in range(len(parts)):
        pts = parts[i]
        if len(pts) < 2:
            continue
        if math.hypot(pts[0][0] - pts[-1][0], pts[0][1] - pts[-1][1]) <= TOUCH:
            continue                                        # already a closed ring
        for end in (0, -1):
            pts = parts[i]
            P = pts[end]
            other_end = pts[-1] if end == 0 else pts[0]
            best = None                                     # (distance, j, kind, data)
            touching = False
            for j in candidates(P[0] - 2 * tol, P[1] - 2 * tol, P[0] + 2 * tol, P[1] + 2 * tol):
                q_pts = parts[j]
                if j == i:
                    d = math.hypot(P[0] - other_end[0], P[1] - other_end[1])
                    if 0 < d <= tol and len(pts) >= 3 and (best is None or d < best[0]):
                        best = (d, j, "self", other_end)
                    continue
                for k in range(len(q_pts) - 1):
                    a, b = q_pts[k], q_pts[k + 1]
                    if (min(a[0], b[0]) - tol > P[0] or max(a[0], b[0]) + tol < P[0]
                            or min(a[1], b[1]) - tol > P[1] or max(a[1], b[1]) + tol < P[1]):
                        continue
                    q, d = _closest_on_segment(P, a, b)
                    if d <= TOUCH:
                        touching = True
                        break
                    if d <= tol and (best is None or d < best[0]):
                        dv, v = min(((math.hypot(P[0] - a[0], P[1] - a[1]), (j, k)),
                                     (math.hypot(P[0] - b[0], P[1] - b[1]), (j, k + 1))))
                        best = (d, j, "seg", (q, k, dv, a if v[1] == k else b))
                if touching:
                    break
            if touching or best is None:
                continue
            d, j, kind, data = best
            if kind == "self":
                parts[i][end] = data                         # the two ends of one line meet
                joined += 1
                continue
            q, k, dv, vtx = data
            if dv <= d + 0.25 * tol:                         # a vertex is (nearly) as close: use it
                target = vtx
            else:
                target = q
                parts[j].insert(k + 1, q)                    # make the touch point a real node of that line
            parts[i][end] = target
            joined += 1
    return joined
