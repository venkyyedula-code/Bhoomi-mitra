# -*- coding: utf-8 -*-
"""Survey geometry for the "Offset points" tool.  Pure Python, metres.

Directions are azimuths: degrees clockwise from north (the grid y axis), the way a compass /
whole-circle bearing is read.  All coordinates are in a local metric frame (x east, y north).
"""
import math
import re

from . import offsetcalc as oc

AZIMUTH, DEFLECTION = "azimuth", "deflection"

_SEP = re.compile("[°º′″'\"`:_\\-\\s]+")
_NUM = r"[-+]?\d+(?:\.\d+)?"


# ----------------------------------------------------------------------
# parsing
# ----------------------------------------------------------------------
def parse_number(text):
    """'12,5' / '12.5' -> 12.5"""
    s = str(text).strip().replace(",", ".")
    try:
        return float(s)
    except ValueError:
        raise ValueError("'%s' is not a number" % str(text).strip())


def _dms_value(body):
    """'45', '45.5', '-12.25', '45 30 15', '45-30-15', '45°30′15″' -> decimal degrees."""
    body = body.strip()
    if not body:
        raise ValueError("no angle")
    sign = 1.0
    if body[0] in "+-":
        sign = -1.0 if body[0] == "-" else 1.0
        body = body[1:]
    parts = [p for p in _SEP.split(body) if p]
    if not parts or len(parts) > 3:
        raise ValueError("use degrees, or degrees minutes seconds")
    try:
        nums = [float(p.replace(",", ".")) for p in parts]
    except ValueError:
        raise ValueError("'%s' is not an angle" % body)
    if len(nums) > 1 and (nums[1] >= 60 or (len(nums) == 3 and nums[2] >= 60)):
        raise ValueError("minutes and seconds must be below 60")
    deg = nums[0] + (nums[1] / 60.0 if len(nums) > 1 else 0.0) + (nums[2] / 3600.0 if len(nums) > 2 else 0.0)
    return sign * deg


def parse_angle(text, quadrant=True, turn=False):
    """Read an angle typed by the user, in degrees.

    * decimal degrees ``45.5`` or degrees-minutes-seconds ``45 30 15`` / ``45-30-15`` / ``45°30'15"``
    * quadrant bearings ``N 45 30 E``, ``S30W`` (quadrant=True) -> returned as an azimuth 0..360
    * with turn=True a trailing ``R`` / ``L`` gives a signed turn: ``30 R`` = +30, ``30 L`` = -30
    """
    s = str(text).strip().upper()
    if not s:
        raise ValueError("enter an angle")
    if quadrant:
        m = re.fullmatch(r"([NS])\s*(.*?)\s*([EW])", s)
        if m:
            theta = _dms_value(m.group(2))
            if not 0 <= theta <= 90:
                raise ValueError("a quadrant bearing is between 0 and 90 degrees")
            ns, ew = m.group(1), m.group(3)
            if ns == "N":
                return theta if ew == "E" else (360.0 - theta) % 360.0
            return 180.0 - theta if ew == "E" else 180.0 + theta
    if turn:
        m = re.fullmatch(r"(.*?)\s*([RL])", s)
        if m:
            v = abs(_dms_value(m.group(1)))
            return v if m.group(2) == "R" else -v
    return _dms_value(s.replace(",", "."))


def parse_point_list(text, default_side=oc.LEFT):
    """Lines of ``chainage offset [L|R]`` -> ([(chainage, offset, side), ...], [error texts]).

    Separators: spaces, tabs, ``;`` or ``,`` (use a dot for decimals).  Blank lines and lines
    starting with ``#`` are ignored.  The side letter may touch the offset (``30L``).  A negative
    offset puts the point on the opposite side.  Values are plain numbers in whatever unit the
    caller is using."""
    rows, errors = [], []
    for n, raw in enumerate(str(text).splitlines(), 1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        toks = [t for t in re.split(r"[\s,;]+", line) if t]
        side = default_side
        if toks and re.fullmatch(r"(?i)[LR]|left|right", toks[-1]):
            side = oc.LEFT if toks[-1][0].upper() == "L" else oc.RIGHT
            toks = toks[:-1]
        elif len(toks) == 2:
            m = re.fullmatch(r"(%s)([LRlr])" % _NUM, toks[-1])
            if m:
                toks[-1] = m.group(1)
                side = oc.LEFT if m.group(2).upper() == "L" else oc.RIGHT
        try:
            if len(toks) != 2:
                raise ValueError("need 'chainage offset' (and optionally L or R)")
            ch, off = float(toks[0]), float(toks[1])
        except ValueError as ex:
            errors.append("line %d: %s" % (n, ex))
            continue
        if off < 0:
            off, side = -off, (oc.RIGHT if side == oc.LEFT else oc.LEFT)
        rows.append((ch, off, side))
    return rows, errors


# ----------------------------------------------------------------------
# drawing shapes
# ----------------------------------------------------------------------
def direction(az_deg):
    r = math.radians(az_deg)
    return math.sin(r), math.cos(r)


def legs_to_points(start, legs, mode=AZIMUTH):
    """legs = [(distance_m, angle_deg), ...] -> [start, p1, p2, ...].

    AZIMUTH: every angle is an azimuth.  DEFLECTION: the first angle is the azimuth of the first leg,
    every later angle is the turn from the previous leg (positive = to the right / clockwise)."""
    pts = [(float(start[0]), float(start[1]))]
    az = 0.0
    for i, (dist, ang) in enumerate(legs):
        az = (az + ang) % 360.0 if (mode == DEFLECTION and i > 0) else ang % 360.0
        u = direction(az)
        pts.append((pts[-1][0] + dist * u[0], pts[-1][1] + dist * u[1]))
    return pts


def _wrap180(a):
    return (a + 180.0) % 360.0 - 180.0


def azimuths_to_deflections(angles):
    """Azimuth of every leg -> [first azimuth, turn, turn, ...] (turn in -180..180, + = right)."""
    out = []
    for i, a in enumerate(angles):
        out.append(a % 360.0 if i == 0 else _wrap180(a - angles[i - 1]))
    return out


def deflections_to_azimuths(angles):
    out, az = [], 0.0
    for i, a in enumerate(angles):
        az = a % 360.0 if i == 0 else (az + a) % 360.0
        out.append(az)
    return out


def closing_leg(points):
    """(distance, azimuth) from the last point back to the first one."""
    dx, dy = points[0][0] - points[-1][0], points[0][1] - points[-1][1]
    return math.hypot(dx, dy), oc.bearing_deg((dx, dy)) if (dx or dy) else 0.0


def path_length(points, closed=False):
    pts = list(points) + ([points[0]] if closed and points else [])
    return sum(math.hypot(b[0] - a[0], b[1] - a[1]) for a, b in zip(pts, pts[1:]))


def ring_area(points):
    s = 0.0
    for a, b in zip(points, list(points[1:]) + list(points[:1])):
        s += a[0] * b[1] - b[0] * a[1]
    return abs(s) / 2.0


def rectangle(start, az_deg, length, width, side=oc.RIGHT):
    """Corner ring (4 points, not closed): `start`, then `length` along the azimuth, then `width`
    towards `side` of that direction."""
    u = direction(az_deg)
    n = oc.normal(u, side)
    a = (start[0], start[1])
    b = (a[0] + u[0] * length, a[1] + u[1] * length)
    c = (b[0] + n[0] * width, b[1] + n[1] * width)
    d = (a[0] + n[0] * width, a[1] + n[1] * width)
    return [a, b, c, d]


def circle(center, radius, segments=180):
    """Ring of `segments` vertices on the circle, starting at north and running clockwise."""
    segments = max(8, int(segments))
    return [(center[0] + radius * math.sin(2 * math.pi * k / segments),
             center[1] + radius * math.cos(2 * math.pi * k / segments)) for k in range(segments)]


# ----------------------------------------------------------------------
# chainage / offset points on a base line
# ----------------------------------------------------------------------
def _dedupe(points):
    out = []
    for p in points:
        p = (float(p[0]), float(p[1]))
        if not out or math.hypot(p[0] - out[-1][0], p[1] - out[-1][1]) > 1e-12:
            out.append(p)
    return out


def polyline_point(points, chainage, offset, side):
    """Point at `chainage` along a polyline and `offset` at right angles to it.

    Returns (foot, point): the foot on the base line and the offset point.  The chainage is the
    distance along the line from its first vertex (so bends are followed).  Before the start /
    beyond the end the first / last segment is extended, so the chainage is not limited to the
    line length; negative chainages run backwards from the start.  At a bend the offset is square
    to the segment the chainage falls on."""
    pts = _dedupe(points)
    if len(pts) < 2:
        raise ValueError("the base line needs two different points")
    cum = [0.0]
    for a, b in zip(pts, pts[1:]):
        cum.append(cum[-1] + math.hypot(b[0] - a[0], b[1] - a[1]))
    total = cum[-1]
    if chainage <= 0:
        i = 0
    elif chainage >= total:
        i = len(pts) - 2
    else:
        i = max(k for k in range(len(pts) - 1) if cum[k] <= chainage)
    a, b = pts[i], pts[i + 1]
    seg = cum[i + 1] - cum[i]
    u = ((b[0] - a[0]) / seg, (b[1] - a[1]) / seg)
    t = chainage - cum[i]
    foot = (a[0] + u[0] * t, a[1] + u[1] * t)
    n = oc.normal(u, side)
    return foot, (foot[0] + n[0] * offset, foot[1] + n[1] * offset)


def locate_point(points, p):
    """Inverse of polyline_point: where is point `p` relative to a polyline?

    Returns (chainage, offset, side, foot, note):
      chainage - distance ALONG the line from its first vertex to the perpendicular foot of p
                 (bends are followed; before the start it is negative, beyond the end it is larger than
                 the line length, because the first / last segment is extended - exactly like polyline_point),
      offset   - perpendicular distance from p to the line (>= 0),
      side     - oc.LEFT / oc.RIGHT of the travel direction ("on" when p lies on the line),
      foot     - (x, y) of the foot on the line,
      note     - "", "before the start" or "beyond the end".
    At the outside of a bend the foot is the bend vertex."""
    pts = _dedupe(points)
    if len(pts) < 2:
        raise ValueError("the base line needs two different points")
    cum = [0.0]
    for a, b in zip(pts, pts[1:]):
        cum.append(cum[-1] + math.hypot(b[0] - a[0], b[1] - a[1]))
    total, n = cum[-1], len(pts) - 1
    best = None
    for i in range(n):
        a, b = pts[i], pts[i + 1]
        seg = cum[i + 1] - cum[i]
        ux, uy = (b[0] - a[0]) / seg, (b[1] - a[1]) / seg
        t = (p[0] - a[0]) * ux + (p[1] - a[1]) * uy
        tc = min(max(t, 0.0), seg)
        te = t if ((i == 0 and t < 0) or (i == n - 1 and t > seg)) else tc      # extend the open ends
        fx, fy = a[0] + ux * te, a[1] + uy * te
        d = math.hypot(p[0] - fx, p[1] - fy)
        if best is None or d < best[0] - 1e-12:
            best = (d, i, te, ux, uy, fx, fy)
    d, i, te, ux, uy, fx, fy = best
    chain = cum[i] + te
    cross = ux * (p[1] - fy) - uy * (p[0] - fx)
    side = "on" if d < 1e-9 else (oc.LEFT if cross > 0 else oc.RIGHT)
    note = "before the start" if chain < -1e-9 else ("beyond the end" if chain > total + 1e-9 else "")
    return chain, d, side, (fx, fy), note
