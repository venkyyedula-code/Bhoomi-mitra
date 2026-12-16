# -*- coding: utf-8 -*-
"""Resurvey split: share the NEW (present) extent of a survey number among the old pattadars in proportion to
their OLD extents.  Pure Python (no QGIS).

    old extents  0.25 + 0.25 + 0.25 + 0.25 = 1.00 ac,  present extent 0.95 ac
    -> every pattadar gets 0.2375 ac  (x 0.95 / 1.00)        [less: -5 %]

    parse_extents("0.25, 0.25 0.25")   -> [0.25, 0.25, 0.25]
    plan(old_parts, old_total, present) -> dict(ratios, rows, factor, ...)
"""
import re

TOL_REL = 0.005          # a difference of up to 0.5 % between the parts and the old total is typing / rounding


def parse_extents(text):
    """'0.25, 0.25; 0.5' -> [0.25, 0.25, 0.5].  None when empty or not a list of positive numbers."""
    txt = (text or "").strip()
    if not txt:
        return None
    try:
        vals = [float(v) for v in re.split(r"[,;\s]+", txt) if v]
    except ValueError:
        return None
    if not vals or any(v <= 0 for v in vals):
        return None
    return vals


def parse_number(text):
    """One positive number, or None (also for an empty box)."""
    try:
        v = float((text or "").strip())
    except ValueError:
        return None
    return v if v > 0 else None


def plan(old_parts, old_total, present):
    """old_parts   old extents of the pattadars, in order
    old_total   old extent of the whole survey number (None / 0 = the sum of the parts)
    present     present extent (the area of the polygon), same unit

    Returns dict:
      ratios   one number per output part (feed them to the splitter as a ratio)
      rows     [(label, old, new, change, percent)] - label is the part number, or 'Not listed' for the
               part that fills the gap between the old total and the listed extents
      factor   present / old basis  (0.95 = 5 % less)
      basis    the old extent that is shared (old_total, or the sum of the parts)
      note     what was done about a small / big difference between the parts and the old total ('' if none)
      error    text when the input cannot be used ('' if fine)
    """
    out = dict(ratios=[], rows=[], factor=1.0, basis=0.0, note="", error="")
    if not old_parts:
        out["error"] = "Type the old extent of every pattadar."
        return out
    if not present or present <= 0:
        out["error"] = "The present extent is not known."
        return out
    s = float(sum(old_parts))
    parts = list(old_parts)
    labels = [str(i + 1) for i in range(len(parts))]
    basis = s
    if old_total:
        gap = old_total - s
        if gap < -TOL_REL * old_total:
            out["error"] = ("The pattadar extents add up to %.4f, which is MORE than the old total %.4f."
                            % (s, old_total))
            return out
        if gap > TOL_REL * old_total:                 # a real part nobody listed: it gets its share too
            parts.append(gap)
            labels.append("Not listed")
            basis = old_total
            out["note"] = ("The listed extents add up to %.4f, %.4f less than the old total %.4f. The difference "
                           "is made a last part ('Not listed')." % (s, gap, old_total))
        elif abs(gap) > 1e-12:
            out["note"] = ("The listed extents differ from the old total by %.4f - treated as rounding." % gap)
    f = present / basis
    out["factor"], out["basis"], out["ratios"] = f, basis, [float(p) for p in parts]
    for lab, p in zip(labels, parts):
        new = p * f
        out["rows"].append((lab, p, new, new - p, (f - 1.0) * 100.0))
    return out
