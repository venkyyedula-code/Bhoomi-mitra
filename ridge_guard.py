# -*- coding: utf-8 -*-
"""Pure-Python rules that keep Ridge split from making tiny (zero-extent) polygons.  No QGIS imports.

Two things used to go wrong when the ridge line could not be clicked exactly on the boundary:

1. A line end that poked a little into the NEIGHBOUR polygon was treated as an unfinished ridge there:
   it was "closed" back to the boundary and cut a hair-thin polygon out of the neighbour.
   -> a short run of the line (<= tolerance) that enters a polygon and stops there is a *stub* and is ignored.
2. A line end that stopped just short of the boundary was prolonged along its last segment.  When that
   segment ran almost parallel to the boundary the prolongation met the boundary far away and left a long
   thin sliver.  -> prolong only when the line meets the boundary at a reasonable angle, else take the
   shortest way to the boundary.

Whatever still comes out below the sliver limits is merged into the neighbouring part.
"""
import math

from .ringmath import ray_ring_hits

ACRE_M2 = 4046.8564224
SLIVER_ACRE = 0.0005        # below this the extent shows as 0.000 acre
SLIVER_WIDTH_M = 0.05       # a piece thinner than this (mean width 2A/P) is a hairline
SHALLOW_RATIO = 2.5         # ray longer than 2.5 x the shortest way = meets the boundary at < ~24 degrees


def choose_extension(ray_t, near_d, max_extend, shallow=SHALLOW_RATIO):
    """How to close the gap between a free line end and the boundary.

    ray_t   distance along the prolonged last segment to the boundary (None = never meets it)
    near_d  distance to the nearest boundary point (None = no boundary)
    Returns "ray", "near" or None (gap too wide - leave the end alone)."""
    if near_d is None or max_extend <= 0 or near_d > max_extend:
        return None
    if ray_t is not None and ray_t <= max_extend and ray_t <= shallow * max(near_d, 1e-300):
        return "ray"
    return "near"


def is_stub(run_length, crosses_boundary, tol):
    """A free end that only pokes `run_length` (<= tol) into a polygon after crossing its boundary."""
    return bool(crosses_boundary) and tol > 0 and run_length <= tol


def is_sliver(area_m2, perimeter_m, min_area_m2=SLIVER_ACRE * ACRE_M2, min_width_m=SLIVER_WIDTH_M):
    """True for a piece that shows as 0.000 acre or is a hairline."""
    if area_m2 < min_area_m2:
        return True
    return perimeter_m > 0 and 2.0 * area_m2 / perimeter_m < min_width_m


def best_neighbour(shared_lengths):
    """Index of the neighbour sharing the longest edge (None when none shares any)."""
    best, best_len = None, 0.0
    for i, ln in enumerate(shared_lengths):
        if ln > best_len:
            best, best_len = i, ln
    return best


def inner_run(pts, at_start, rings):
    """Walk the line from its free end (start or end) until it first meets the polygon boundary.

    Returns (length_walked, crosses): crosses is False when the line never reaches the boundary
    (the whole line lies inside the polygon)."""
    seq = pts if at_start else pts[::-1]
    total = 0.0
    for a, b in zip(seq, seq[1:]):
        dx, dy = b[0] - a[0], b[1] - a[1]
        ln = math.hypot(dx, dy)
        if ln == 0:
            continue
        d = (dx / ln, dy / ln)
        first = None
        for r in rings:
            hits = ray_ring_hits(a, d, r)
            if hits and hits[0][0] <= ln and (first is None or hits[0][0] < first):
                first = hits[0][0]
        if first is not None:
            return total + first, True
        total += ln
    return total, False
