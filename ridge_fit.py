# -*- coding: utf-8 -*-
"""Pure-Python helpers for "make this part exactly N acres" in the ridge split (no QGIS imports).

A ridge point is slid along a straight direction until the chosen part has the wanted area:
  * a bend (a point with a neighbour on both sides) slides at right angles to the chord of its neighbours,
  * an end point slides ALONG the polygon boundary (this swings the whole cut like a door).
"""
import math

from .ringmath import nearest_on_ring


def _unit(dx, dy):
    ln = math.hypot(dx, dy)
    if ln == 0:
        return None
    return (dx / ln, dy / ln)


def _is_closed(line):
    return len(line) >= 4 and math.hypot(line[0][0] - line[-1][0], line[0][1] - line[-1][1]) <= 1e-9


def slide_direction(line, vi, rings=None):
    """Unit vector (x, y) along which vertex `vi` of `line` is moved to change the areas.

    `rings` = the polygon's rings as lists of (x, y); used for the end points of an open line."""
    n = len(line)
    p = line[vi]
    closed = _is_closed(line)
    prev_i = next_i = None
    if closed:
        core = n - 1
        k = vi % core
        prev_i, next_i = (k - 1) % core, (k + 1) % core
    elif 0 < vi < n - 1:
        prev_i, next_i = vi - 1, vi + 1
    if prev_i is not None:
        a, b = line[prev_i], line[next_i]
        u = _unit(b[0] - a[0], b[1] - a[1])
        if u is not None:
            return (-u[1], u[0])
    # an end point of an open line: along the nearest boundary edge
    if rings:
        best = None
        for r in rings:
            c = nearest_on_ring(p, r)
            if best is None or c[0] < best[0][0]:
                best = (c, r)
        c, r = best
        a, b = r[c[2]], r[(c[2] + 1) % len(r)]
        u = _unit(b[0] - a[0], b[1] - a[1])
        if u is not None:
            return u
    q = line[1] if vi == 0 else line[n - 2]
    u = _unit(p[0] - q[0], p[1] - q[1])
    return (-u[1], u[0]) if u is not None else (1.0, 0.0)


def boundary_slider(line, vi, rings, overshoot):
    """For an end point: (move(t) -> (x, y), span) where t is a distance along the nearest ring."""
    if not rings:
        return None
    p = line[vi]
    other = line[1] if vi == 0 else line[len(line) - 2]
    c, ring = min(((nearest_on_ring(p, r), r) for r in rings), key=lambda cr: cr[0][0])
    pts = list(ring) + [ring[0]]
    cum = [0.0]
    for a, b in zip(pts[:-1], pts[1:]):
        cum.append(cum[-1] + math.hypot(b[0] - a[0], b[1] - a[1]))
    total = cum[-1]
    if total <= 0:
        return None
    k, q = c[2], c[1]
    s0 = cum[k] + math.hypot(q[0] - pts[k][0], q[1] - pts[k][1])

    def move(t):
        s = (s0 + t) % total
        i = next(j for j in range(1, len(cum)) if cum[j] >= s)
        a, b = pts[i - 1], pts[i]
        seg = cum[i] - cum[i - 1]
        f = (s - cum[i - 1]) / seg if seg > 0 else 0.0
        x, y = a[0] + f * (b[0] - a[0]), a[1] + f * (b[1] - a[1])
        u = _unit(x - other[0], y - other[1]) or (0.0, 0.0)
        return (x + u[0] * overshoot, y + u[1] * overshoot)     # just past the boundary, so it cuts

    return move, total / 2.0


def set_vertex(line, vi, pt):
    """Copy of `line` with vertex vi at pt (a closed line keeps its first = last point)."""
    out = [tuple(q) for q in line]
    out[vi] = (pt[0], pt[1])
    if _is_closed(line) and vi in (0, len(line) - 1):
        out[0] = out[-1] = (pt[0], pt[1])
    return out


def solve_shift(area_at, target, span, samples=24, iters=45):
    """Find the shift t in [-span, span] for which area_at(t) == target.

    area_at(t) returns the area or None (undefined / the line no longer cuts).  Of all the places where
    the area crosses the target the one nearest to t = 0 (the smallest move) is chosen.
    Returns (t, area, exact).  exact is False when the target cannot be reached: t is then the shift that
    gets closest.  Returns None when nothing could be evaluated at all."""
    if span <= 0:
        return None
    ts = [-span + 2.0 * span * i / samples for i in range(samples + 1)]
    vals = [area_at(t) for t in ts]
    good = [(t, v) for t, v in zip(ts, vals) if v is not None]
    if not good:
        return None
    brackets = []
    for i in range(samples):
        a, b = vals[i], vals[i + 1]
        if a is None or b is None:
            continue
        fa, fb = a - target, b - target
        if fa == 0 or fa * fb < 0:
            brackets.append((abs((ts[i] + ts[i + 1]) / 2.0), ts[i], ts[i + 1], fa))
    if brackets:
        _d, lo, hi, flo = min(brackets)
        for _ in range(iters):
            mid = (lo + hi) / 2.0
            fm = area_at(mid)
            if fm is None:
                break
            fm -= target
            if fm == 0:
                lo = hi = mid
                break
            if (fm < 0) == (flo < 0):
                lo, flo = mid, fm
            else:
                hi = mid
        t = (lo + hi) / 2.0
        a = area_at(t)
        if a is not None:
            return t, a, True
    t, v = min(good, key=lambda tv: abs(tv[1] - target))
    return t, v, False
