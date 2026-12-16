# -*- coding: utf-8 -*-
"""Super explode - break lines at every vertex and / or at every joint (pure Python, no QGIS).

    pieces = break_lines(lines, refs=(), tol=0.001, at_vertices=False, at_joints=True)

lines : [[(x, y), ...], ...]  the lines to break
refs  : [[(x, y), ...], ...]  other lines / polygon rings that are only *met* (never broken here)
tol   : distance (map units) inside which two things count as touching
returns one list per input line, each a list of pieces [(x, y), ...] (a piece has 2+ points)

A *joint* is a place where a line crosses another line (or itself), or where a line end / vertex touches the
body of another line (T-junction).  Every joint gets the SAME coordinate on both lines, so the pieces meet exactly
and no line error (undershoot, overshoot, missing node) is left behind.
"""
import math

from .osnap_calc import intersect

EPS = 1e-12


def _d(a, b):
    return math.hypot(a[0] - b[0], a[1] - b[1])


def _foot_t(p, a, b):
    dx, dy = b[0] - a[0], b[1] - a[1]
    l2 = dx * dx + dy * dy
    if l2 == 0:
        return 0.0
    return max(0.0, min(1.0, ((p[0] - a[0]) * dx + (p[1] - a[1]) * dy) / l2))


class _Grid:
    def __init__(self, segs, cell):
        self.cell = cell
        self.cells = {}
        for sid, (a, b) in enumerate(segs):
            for key in self._keys(min(a[0], b[0]), min(a[1], b[1]), max(a[0], b[0]), max(a[1], b[1])):
                self.cells.setdefault(key, []).append(sid)

    def _keys(self, x0, y0, x1, y1):
        c = self.cell
        for i in range(int(math.floor(x0 / c)), int(math.floor(x1 / c)) + 1):
            for j in range(int(math.floor(y0 / c)), int(math.floor(y1 / c)) + 1):
                yield (i, j)

    def query(self, x0, y0, x1, y1):
        out = set()
        for k in self._keys(x0, y0, x1, y1):
            out.update(self.cells.get(k, ()))
        return out


def _clean(line):
    out = []
    for p in line:
        p = (float(p[0]), float(p[1]))
        if not out or p != out[-1]:
            out.append(p)
    return out


def break_lines(lines, refs=(), tol=0.001, at_vertices=False, at_joints=True):
    lines = [_clean(ln) for ln in lines]
    refs = [_clean(r) for r in refs]
    segs, owner, pos = [], [], []            # every segment: its points, which line, index inside that line
    nlines = len(lines)
    for li, ln in enumerate(lines + refs):
        for i in range(len(ln) - 1):
            segs.append((ln[i], ln[i + 1]))
            owner.append(li)
            pos.append(i)
    closed = [len(ln) > 3 and ln[0] == ln[-1] for ln in lines + refs]
    nseg_of = [max(len(ln) - 1, 0) for ln in lines + refs]
    grid = None
    if at_joints and segs:
        tot = sum(_d(a, b) for a, b in segs)
        cell = max(2.0 * tot / len(segs), tol * 20.0, 1e-9)
        grid = _Grid(segs, cell)

    def adjacent(s1, s2):
        if owner[s1] != owner[s2]:
            return False
        d = abs(pos[s1] - pos[s2])
        n = nseg_of[owner[s1]]
        return d <= 1 or (closed[owner[s1]] and d == n - 1)

    result = []
    sid0 = 0
    for li, ln in enumerate(lines):
        n = len(ln)
        if n < 2:
            result.append([])
            continue
        vcut = set()                         # vertex indexes to break at
        scut = {}                            # segment index -> [(t, point)] interior cuts
        if at_vertices:
            vcut.update(range(1, n - 1))
        if at_joints and grid is not None:
            for i in range(n - 1):
                s1 = sid0 + i
                a, b = segs[s1]
                L = _d(a, b)
                if L < EPS:
                    continue
                cand = grid.query(min(a[0], b[0]) - tol, min(a[1], b[1]) - tol,
                                  max(a[0], b[0]) + tol, max(a[1], b[1]) + tol)
                for s2 in cand:
                    if s2 == s1 or adjacent(s1, s2):
                        continue
                    c, d = segs[s2]
                    hits = []                # (point) where s2 meets s1
                    lo, hi = (s1, s2) if s1 < s2 else (s2, s1)
                    x = intersect(*segs[lo], *segs[hi])
                    if x is not None:
                        hits.append(x)
                    for e in (c, d):         # an end / vertex of the other line touching the body of this one
                        t = _foot_t(e, a, b)
                        f = (a[0] + t * (b[0] - a[0]), a[1] + t * (b[1] - a[1]))
                        if _d(e, f) <= tol:
                            hits.append(e)
                    for h in hits:
                        t = _foot_t(h, a, b)
                        if t * L <= tol:
                            vcut.add(i)
                        elif (1.0 - t) * L <= tol:
                            vcut.add(i + 1)
                        else:
                            scut.setdefault(i, []).append((t, h))
        start_cut = 0 in vcut or (n - 1) in vcut     # a joint exactly on the start / end point of the line
        vcut.discard(0)
        vcut.discard(n - 1)
        pieces, cur = [], [ln[0]]
        for i in range(n - 1):
            cuts = sorted(scut.get(i, ()), key=lambda tp: tp[0])
            last = None
            for t, h in cuts:
                if last is not None and _d(h, last) <= tol:
                    continue                 # two hits on the same spot are one joint
                cur.append(h)
                pieces.append(cur)
                cur = [h]
                last = h
            nxt = ln[i + 1]
            if last is not None and _d(nxt, last) <= tol:
                cur = [last]                 # the joint sits on the next vertex: keep that vertex's own position
                cur[0] = last
                pieces[-1][-1] = last
                cur = [last]
                if i + 1 in vcut or i + 1 == n - 1:
                    cur.append(nxt) if nxt != last else None
            else:
                cur.append(nxt)
            if i + 1 in vcut and len(cur) >= 2:
                pieces.append(cur)
                cur = [nxt]
        if len(cur) >= 2:
            pieces.append(cur)
        pieces = [_clean(p) for p in pieces]
        pieces = [p for p in pieces if len(p) >= 2 and sum(_d(p[k], p[k + 1]) for k in range(len(p) - 1)) > EPS]
        # a closed ring broken at only one place: its first and last piece are one piece
        if closed[li] and len(pieces) > 1 and not start_cut and pieces[0][0] == pieces[-1][-1]:
            pieces = [pieces[-1] + pieces[0][1:]] + pieces[1:-1]
        result.append(pieces)
        sid0 += n - 1
    return result
