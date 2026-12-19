# -*- coding: utf-8 -*-
"""LPM numbering - the arithmetic (pure Python, no QGIS imports).

Rules every function here keeps:
  * numbers are whole numbers that never repeat inside one run
  * numbers are continuous - start, start+1, start+2 ... with no gap

Polygons are described by  (id, x, y, w, h)  =  id, a point inside / at the centre of the polygon, and the width and
height of its bounding box.  "North-west" = top-left = small x, large y.
"""
import logging
import re

MODES = ("rows", "cols", "diag")


# ---------------------------------------------------------------- values --------------------------------------
def to_int(v):
    """A field value as a whole number, or None (empty, text, 12.5 ...).  '7', 7.0 and 7 are all 7."""
    if v is None:
        return None
    if isinstance(v, bool):
        return None
    if isinstance(v, int):
        return v
    try:
        if isinstance(v, float):
            return int(v) if v == int(v) else None
        s = str(v).strip()
        if not s or s.upper() == "NULL":
            return None
        f = float(s)
        return int(f) if f == int(f) else None
    except (ValueError, OverflowError):             # text, NaN, infinity
        return None


def norm_key(v):
    """Survey / chalta number as comparable text: ' 12 ', 12, 12.0 -> '12';  '12/A' -> '12/a'.  '' = empty."""
    if v is None:
        return ""
    try:
        if isinstance(v, float) and v == int(v):
            return str(int(v))
    except (ValueError, OverflowError):
        return ""                                   # NaN / infinity = no key
    s = str(v).strip()
    if s.upper() == "NULL":
        return ""
    try:
        f = float(s)
        if f == int(f) and re.fullmatch(r"[+-]?\d+(\.0+)?", s):
            return str(int(f))
    except (ValueError, OverflowError) as _exc:
        logging.getLogger(__name__).debug("%s", _exc)
    return re.sub(r"\s+", " ", s).casefold()


def natural_key(s):
    """Sort key so that 2 < 10, 12 < 12/A < 12/B < 13:  'a10b2' -> ('a', 10, 'b', 2)."""
    parts = re.split(r"(\d+)", str(s))
    return tuple((0, int(p), "") if p.isdigit() else (1, 0, p) for p in parts if p != "")


# ---------------------------------------------------------------- spatial order -------------------------------
def _median(vals):
    vals = sorted(v for v in vals if v > 0)
    if not vals:
        return 0.0
    n = len(vals)
    return vals[n // 2] if n % 2 else 0.5 * (vals[n // 2 - 1] + vals[n // 2])


def order_nw_se(items, mode="rows", tol=None):
    """Ids ordered from the north-west (top-left) corner to the south-east (bottom-right) corner.

    rows  row after row: the top row from left to right, then the next row down ... (default)
    cols  column after column: the left column from top to bottom, then the next column to the right ...
    diag  a diagonal sweep from the NW corner to the SE corner
    tol   how far apart (map units) two polygons may be in y (rows) / x (cols) and still count as one row / column.
          None = half the typical polygon height (rows) / width (cols).
    """
    items = list(items)
    if len(items) <= 1:
        return [i[0] for i in items]
    if mode == "diag":
        return [i[0] for i in sorted(items, key=lambda t: ((t[1] - t[2]), -t[2], t[1], str(t[0])))]
    rows = mode != "cols"
    if tol is None:
        tol = 0.5 * _median([t[4] if rows else t[3] for t in items])
    if rows:
        seq = sorted(items, key=lambda t: (-t[2], t[1], str(t[0])))           # top to bottom
        lines, anchor = [], None
        for t in seq:
            if anchor is None or anchor - t[2] > tol:
                lines.append([])
                anchor = t[2]
            lines[-1].append(t)
        return [t[0] for ln in lines for t in sorted(ln, key=lambda t: (t[1], -t[2], str(t[0])))]
    seq = sorted(items, key=lambda t: (t[1], -t[2], str(t[0])))                # left to right
    lines, anchor = [], None
    for t in seq:
        if anchor is None or t[1] - anchor > tol:
            lines.append([])
            anchor = t[1]
        lines[-1].append(t)
    return [t[0] for ln in lines for t in sorted(ln, key=lambda t: (-t[2], t[1], str(t[0])))]


def number_in_order(ids, start=1):
    """{id: number} for ids in the given order: start, start+1, ... no gap, no repeat."""
    return {i: start + n for n, i in enumerate(ids)}


# ---------------------------------------------------------------- numbering by survey / chalta number -------
def follow_table(records, key_order=None, mode="rows", restart=False, start=1, tol=None):
    """Number the polygons survey number by survey number.

    records    {id: (key, x, y, w, h)}   key = the polygon's survey / chalta number (any text or number)
    key_order  keys in the order of the table to follow (None = natural order 1, 2, 2/A, 10 ...)
    restart    False: one continuous run  (1st survey: 1-4, 2nd survey: 5-7 ...)   True: every survey starts at `start`
    Returns (numbers {id: n}, groups [(key, count, first, last)], unlisted [keys not in the table], n_without_key)
    """
    groups = {}
    for pid, (key, x, y, w, h) in records.items():
        groups.setdefault(norm_key(key), []).append((pid, x, y, w, h))
    listed = []
    if key_order:
        seen = set()
        for k in key_order:
            k = norm_key(k)
            if k and k not in seen:
                seen.add(k)
                listed.append(k)
    pos = {k: n for n, k in enumerate(listed)}
    present = [k for k in groups if k]
    known = sorted([k for k in present if k in pos], key=lambda k: pos[k])
    unlisted = sorted([k for k in present if k not in pos], key=natural_key) if listed else []
    if not listed:
        known = sorted(present, key=natural_key)
    order = known + unlisted + ([""] if "" in groups else [])
    numbers, summary, nxt = {}, [], start
    for k in order:
        ids = order_nw_se(groups[k], mode, tol)
        first = start if restart else nxt
        for n, pid in enumerate(ids):
            numbers[pid] = first + n
        nxt = first + len(ids)
        summary.append((k, len(ids), first, first + len(ids) - 1))
    return numbers, summary, unlisted, len(groups.get("", []))


# ---------------------------------------------------------------- checks / repair -----------------------------
def next_free(used, start=1):
    """The smallest whole number >= start that is not in `used`  (so a gap is always filled first)."""
    used = set(used)
    n = start
    while n in used:
        n += 1
    return n


def check(values):
    """values: iterable of numbers (None = empty).  -> (empty_count, duplicates {n: count}, gaps [n ...])
    Gaps are the missing numbers between the smallest and the largest number."""
    nums, empty = [], 0
    for v in values:
        if v is None:
            empty += 1
        else:
            nums.append(v)
    seen, dups = set(), {}
    for n in nums:
        if n in seen:
            dups[n] = dups.get(n, 1) + 1
        seen.add(n)
    gaps = []
    if seen:
        gaps = [n for n in range(min(seen), max(seen) + 1) if n not in seen]
    return empty, dups, gaps


def close_gaps(numbers, start=None):
    """{id: number} -> {id: new number}: the same order, but continuous from `start` (default: the smallest number
    present).  Two polygons with the same number keep their order by id, so repeats are removed as well."""
    vals = [n for n in numbers.values() if n is not None]
    if not vals:
        return {}
    first = min(vals) if start is None else start
    order = sorted((i for i in numbers if numbers[i] is not None), key=lambda i: (numbers[i], str(i)))
    return {i: first + n for n, i in enumerate(order)}
