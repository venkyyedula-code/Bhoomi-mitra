# -*- coding: utf-8 -*-
"""Make the sum of the individual (3-decimal) polygon extents equal the dissolved extent.

Pure Python (no QGIS).  All arithmetic is done in integer *units of 0.001* (thousandths of
an acre / hectare / m2) so that "equal to three decimals" is an exact integer comparison.

Model
-----
* x      true extent of a polygon in thousandths (e.g. 12.3456 ac -> 12345.6)
* disp   what is displayed today: x rounded half-up (4th decimal 5 or more rounds up)
* adj    the adjusted extent that will be recorded (starts as disp)
* target the dissolved extent in thousandths (rounded half-up)

A polygon may only move to an integer within ``dev`` thousandths of its true extent
(default 1.0 = it may only choose between rounding down and rounding up), so no extent
ever strays from the real area by more than that and the geometry is never involved.
"""
import math

STEP = 1                       # one manual step = 0.001 unit
NEW_POLYGON_PENALTY = 1.5      # touching one more polygon costs more than deepening one already touched
ISOLATED_PENALTY = 0.5         # "prefer" mode: a polygon without a neighbour is a worse choice


def round_half_up(x):
    """4th decimal digit 5 or more rounds the 3rd digit up (positive numbers)."""
    return int(math.floor(x + 0.5))


class Poly(object):
    __slots__ = ("fid", "label", "x", "disp", "adj", "neigh", "lo", "hi")

    def __init__(self, fid, label, area, neigh=(), dev=1.0):
        self.fid = fid
        self.label = label
        self.x = float(area) * 1000.0
        self.disp = round_half_up(self.x)
        self.adj = self.disp
        self.neigh = tuple(neigh)           # fids of polygons sharing a boundary
        self.lo = self.hi = self.disp
        self.set_limits(dev)

    def set_limits(self, dev):
        d = max(float(dev), 1.0)
        lo = int(math.floor(self.x - d)) + 1        # smallest integer strictly closer than d
        hi = int(math.ceil(self.x + d)) - 1         # largest integer strictly closer than d
        self.lo = min(lo, self.disp)
        self.hi = max(hi, self.disp)

    @property
    def delta(self):
        return self.adj - self.disp

    def can_step(self, s):
        return self.lo <= self.adj + s <= self.hi


# ----------------------------------------------------------------------
def total_disp(polys):
    return sum(p.disp for p in polys)


def total_adj(polys):
    return sum(p.adj for p in polys)


def remaining(polys, target):
    """Sum of adjusted extents minus the dissolved extent, in thousandths (0 = match)."""
    return total_adj(polys) - target


def needed_direction(diff):
    """+1 = extents must go up, -1 = down, 0 = nothing to do (diff = sum - target)."""
    return -1 if diff > 0 else (1 if diff < 0 else 0)


def step_cost(p, s, mode="prefer"):
    """How much worse the extent becomes when polygon p moves one step in direction s.

    = increase of its distance to the true value, plus a penalty for touching a polygon
    that is still unchanged (fewer polygons changed), plus a penalty for isolated polygons.
    Moving a polygon that was rounded up downwards costs 1 - 2e (e = how far the 4th digit
    was above the rounding point), so polygons whose 4th digit is 5 come first."""
    a = p.adj + s
    c = abs(a - p.x) - abs(p.adj - p.x)
    if p.adj == p.disp:
        c += NEW_POLYGON_PENALTY
    if mode == "prefer" and not p.neigh:
        c += ISOLATED_PENALTY
    return c


def usable(p, mode):
    return not (mode == "require" and not p.neigh)


def auto_adjust(polys, target, mode="prefer"):
    """Distribute the rounding difference over the most suitable polygons.

    Works from the polygons' current ``adj`` (manual changes are kept).  mode:
    "prefer" (neighbours first), "require" (only polygons that share a boundary) or
    "ignore".  Returns [(fid, old_adj), ...] in the order the steps were made (for undo).
    Stops early when no polygon can move any more (see remaining())."""
    changes = []
    diff = remaining(polys, target)
    s = needed_direction(diff)
    if s == 0:
        return changes
    pool = [p for p in polys if usable(p, mode)]
    for _ in range(abs(diff)):
        best, best_key = None, None
        for p in pool:
            if not p.can_step(s):
                continue
            key = (step_cost(p, s, mode), p.fid)
            if best_key is None or key < best_key:
                best, best_key = p, key
        if best is None:
            break
        changes.append((best.fid, best.adj))
        best.adj += s
    return changes


def undo_changes(polys_by_fid, changes):
    for fid, old in reversed(changes):
        polys_by_fid[fid].adj = old


def reset(polys):
    for p in polys:
        p.adj = p.disp


def suitable(polys, diff, mode="prefer"):
    """Polygons that can correct the *initial* difference, best first, plus the ones already changed.

    Each item: (poly, direction, cost).  direction is the correction (+1 / -1)."""
    s = needed_direction(diff)
    out = []
    for p in polys:
        if p.adj != p.disp:
            out.append((p, 1 if p.adj > p.disp else -1, -1.0))
        elif s != 0 and usable(p, mode) and p.can_step(s):
            out.append((p, s, step_cost(p, s, mode)))
    out.sort(key=lambda t: (t[2], t[0].fid))
    return out


def all_ranked(polys, diff, mode="prefer"):
    """Every polygon, changed ones first, then by suitability for the needed direction."""
    s = needed_direction(diff) or -1
    out = []
    for p in polys:
        if p.adj != p.disp:
            out.append((p, 1 if p.adj > p.disp else -1, -1.0))
        else:
            out.append((p, s, step_cost(p, s, mode) if p.can_step(s) else 9e9))
    out.sort(key=lambda t: (t[2], t[0].fid))
    return out


def diagnose(polys, target, dissolved_exact):
    """Numbers that explain where the difference comes from (all in thousandths).

    rounding_max   largest difference rounding alone can cause (0.5 per polygon)
    geometry_gap   sum of true extents minus the true dissolved extent (overlaps / gaps)
    cap_down/up    how far the extents may still be lowered / raised in total"""
    s_disp = total_disp(polys)
    s_exact = sum(p.x for p in polys)
    return {
        "diff": s_disp - target,
        "s_exact": s_exact,
        "rounding_drift": s_disp - s_exact,
        "rounding_max": 0.5 * len(polys),
        "geometry_gap": s_exact - dissolved_exact,
        "cap_down": sum(p.adj - p.lo for p in polys),
        "cap_up": sum(p.hi - p.adj for p in polys),
    }


# ----------------------------------------------------------------------
# formatting
# ----------------------------------------------------------------------
def fmt3(units):
    """Thousandths -> '40.010' (exact, no float noise)."""
    sign = "-" if units < 0 else ""
    u = abs(int(units))
    return "%s%d.%03d" % (sign, u // 1000, u % 1000)


def fmt_signed3(units):
    if units == 0:
        return "0.000"
    return ("+" if units > 0 else "") + fmt3(units)


def fmt_original(p):
    """True extent with four decimals; five when four would round to a different 3rd digit."""
    a = p.x / 1000.0
    s4 = round(a, 4)
    if round_half_up(s4 * 1000.0) != p.disp:
        return "%.5f" % a
    return "%.4f" % a
