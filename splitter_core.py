# -*- coding: utf-8 -*-
"""Geometry engine for Bhoomi Mitra (no GUI code)."""
import logging
import math

from qgis.core import (NULL, QgsDistanceArea, QgsFeatureRequest, QgsFieldConstraints, QgsFields, QgsGeometry,
                       QgsPointXY, QgsProject, QgsUnitTypes, QgsVectorLayerUtils, QgsWkbTypes)

# --- version shims (QGIS 3.16 ... 3.4x, scoped enums from 3.30) ----------
try:
    from qgis.core import Qgis
    GEOM_POLYGON = Qgis.GeometryType.Polygon
    GEOM_LINE = Qgis.GeometryType.Line
    GEOM_POINT = Qgis.GeometryType.Point
    WKB_POLYGON = Qgis.WkbType.Polygon
    WKB_MULTIPOLYGON = Qgis.WkbType.MultiPolygon
except AttributeError:
    GEOM_POLYGON = QgsWkbTypes.PolygonGeometry
    GEOM_LINE = QgsWkbTypes.LineGeometry
    GEOM_POINT = QgsWkbTypes.PointGeometry
    WKB_POLYGON = QgsWkbTypes.Polygon
    WKB_MULTIPOLYGON = QgsWkbTypes.MultiPolygon

# key: (label, square metres per unit); None = layer units squared
UNITS = {
    "acre": ("acres", 4046.8564224),
    "ha": ("ha", 10000.0),
    "sqm": ("m²", 1.0),
    "sqft": ("ft²", 0.09290304),
    "layer": ("layer units²", None),
}
# key: (label, metres per unit); None = layer units
LENGTH_UNITS = {"m": ("m", 1.0), "ft": ("ft", 0.3048), "lk": ("lk (Gunter)", 0.201168),
                "ml": ("ml (metric link)", 0.2), "layer": ("layer units", None)}

REL_TOL = 1e-7          # relative tolerance for area / tiling checks
BISECT_ITER = 100
ALONG_THR = 0.5         # edge is a "side" if within 60 deg of the sweep axis


class SplitError(Exception):
    pass


class _NoChains(Exception):
    pass


class SplitParams:
    def __init__(self):
        self.mode = "equal"            # "equal" | "parts"
        self.n_parts = 2
        self.values = None             # list of floats for "parts"
        self.absolute = False          # True: values are areas/lengths, False: ratios
        self.percent = False           # True: values are % of the whole; what is left over is an extra last part
        self.direction = "parallel"    # "parallel" | "perpendicular" | "horizontal" | "vertical" | "free"
        self.angle = 0.0               # degrees CCW from east (free hand)
        self.angle_is_sweep = False    # free hand: angle = sweep dir instead of cut dir
        self.reverse = False
        self.suffix_field = None       # field name to receive _1, _2 ...
        self.area_unit = "acre"        # unit of absolute areas / reported areas
        self.decimals = 3              # display precision of reported values
        self.divide_by = "area"        # "area" | "length"
        self.length_unit = "m"         # unit of absolute lengths
        self.straight = False          # True: parallel cuts, no side matching


# ----------------------------------------------------------------------
# helpers
# ----------------------------------------------------------------------
def _is_success(res):
    return getattr(res, "name", None) == "Success" or res == 0


def _is_polygon(g):
    return QgsWkbTypes.geometryType(g.wkbType()) == GEOM_POLYGON


def project_ellipsoid(crs):
    """Ellipsoid to measure with, following Project Properties > General > Ellipsoid.

    Returns the ellipsoid acronym, or None when the project is planimetric ("None"), in which
    case areas and lengths are plain grid values, exactly as QGIS' $area / measure tool give.
    A geographic CRS cannot be measured in degrees, so there the CRS ellipsoid is used."""
    ell = QgsProject.instance().ellipsoid()
    if ell and ell != "NONE":
        return ell
    if crs.isGeographic():
        return crs.ellipsoidAcronym() or "WGS84"
    return None


def _crs_metres_per_unit(crs):
    """Metres per map unit of a projected CRS (1.0 for metres, 0.3048 for feet ...)."""
    try:
        try:
            metre = Qgis.DistanceUnit.Meters
        except AttributeError:
            metre = QgsUnitTypes.DistanceMeters
        f = QgsUnitTypes.fromUnitToUnitFactor(crs.mapUnits(), metre)
        return f if f and f > 0 else 1.0
    except Exception:
        return 1.0


def make_distance_area(crs):
    """QgsDistanceArea set up like the project (ellipsoidal or planimetric)."""
    da = QgsDistanceArea()
    da.setSourceCrs(crs, QgsProject.instance().transformContext())
    ell = project_ellipsoid(crs)
    da.setEllipsoid(ell if ell else "NONE")
    return da


def make_area_m2(crs):
    """geometry -> area in square metres, measured the way the project is set up."""
    da = make_distance_area(crs)
    if project_ellipsoid(crs):
        return da.measureArea
    f2 = _crs_metres_per_unit(crs) ** 2
    return lambda g: da.measureArea(g) * f2


def make_length_m(crs):
    """(QgsPointXY, QgsPointXY) -> length in metres, measured the way the project is set up."""
    da = make_distance_area(crs)
    if project_ellipsoid(crs):
        return da.measureLine
    f = _crs_metres_per_unit(crs)
    return lambda a, b: da.measureLine(a, b) * f


def measure_basis(layer_or_crs):
    """Short text saying how extents are measured (shown in the dialogs)."""
    crs = layer_or_crs.crs() if hasattr(layer_or_crs, "crs") else layer_or_crs
    ell = project_ellipsoid(crs)
    if ell:
        return "ellipsoidal (%s, project ellipsoid)" % ell
    return "planar / grid area in %s (project ellipsoid: None)" % (crs.authid() or "layer CRS")


def ground_scale(layer, geom):
    """Square metres per layer-unit² for this geometry (ellipsoidal or planar, as the project)."""
    crs = layer.crs()
    if not project_ellipsoid(crs):
        return _crs_metres_per_unit(crs) ** 2
    m2, planar = make_area_m2(crs)(geom), geom.area()
    return m2 / planar if planar > 0 and m2 > 0 else 1.0


def to_unit(planar_area, k, unit):
    m2 = UNITS[unit][1]
    return planar_area if m2 is None else planar_area * k / m2


def ground_area(layer, geom, unit):
    """Area of geom expressed in `unit` (used by the dialog)."""
    return to_unit(geom.area(), ground_scale(layer, geom), unit)


def _polygons_only(geom):
    if geom is None or geom.isNull():
        return QgsGeometry()
    if QgsWkbTypes.flatType(geom.wkbType()) in (WKB_POLYGON, WKB_MULTIPOLYGON):
        return geom
    polys = [g for g in geom.asGeometryCollection() if _is_polygon(g)]
    if not polys:
        return QgsGeometry()
    return polys[0] if len(polys) == 1 else QgsGeometry.unaryUnion(polys)


def _clean(geom):
    g = QgsGeometry(geom)
    if not g.isGeosValid():
        g = g.makeValid()
    return _polygons_only(g)


def _merge(pieces):
    return pieces[0] if len(pieces) == 1 else QgsGeometry.unaryUnion(pieces)


def vertices_of(geom):
    return [QgsPointXY(v.x(), v.y()) for v in geom.vertices()]


def _dedupe(pts):
    """Drop consecutive duplicate points and a closing duplicate."""
    out = []
    for p in pts:
        if not out or p.sqrDist(out[-1]) > 0:
            out.append(p)
    if len(out) > 1 and out[0].sqrDist(out[-1]) == 0:
        out.pop()
    return out


def _poly(pts):
    """Closed polygon geometry from an open list of points."""
    pts = _dedupe(pts)
    if len(pts) < 3:
        return QgsGeometry()
    return QgsGeometry.fromPolygonXY([pts + [QgsPointXY(pts[0])]])


def longest_edge_angle(geom):
    """Angle (rad) of the longest exterior-ring edge of the largest polygon."""
    polys = geom.asMultiPolygon() if geom.isMultipart() else [geom.asPolygon()]
    polys = [p for p in polys if p and p[0]]
    if not polys:
        raise SplitError("Cannot read polygon rings.")
    poly = max(polys, key=lambda p: QgsGeometry.fromPolygonXY(p).area())
    ring = poly[0]
    best, ang = -1.0, 0.0
    for a, b in zip(ring[:-1], ring[1:]):
        d = math.hypot(b.x() - a.x(), b.y() - a.y())
        if d > best:
            best, ang = d, math.atan2(b.y() - a.y(), b.x() - a.x())
    return ang


def orientation_angle(geom):
    """Direction (rad) of the long axis of the oriented minimum bounding box
    = overall orientation of the polygon, not tied to any single edge."""
    try:
        ring = geom.orientedMinimumBoundingBox()[0].asPolygon()[0]
        a, b, c = ring[0], ring[1], ring[2]
        l1 = math.hypot(b.x() - a.x(), b.y() - a.y())
        l2 = math.hypot(c.x() - b.x(), c.y() - b.y())
        p, q = (a, b) if l1 >= l2 else (b, c)
        return math.atan2(q.y() - p.y(), q.x() - p.x())
    except Exception:
        return longest_edge_angle(geom)


def insert_missing_vertices(geom, points, tol):
    """Insert every point lying on geom's boundary (within tol) that is not
    already a vertex. Returns (new_geom, changed)."""
    g = QgsGeometry(geom)
    bb = g.boundingBox()
    bb.grow(tol)
    tol2 = tol * tol
    changed = False
    for pt in points:
        if not bb.contains(pt):
            continue
        sqr_v, _ = g.closestVertexWithContext(pt)
        if 0 <= sqr_v <= tol2:
            continue
        res = g.closestSegmentWithContext(pt)
        if res[0] < 0 or res[0] > tol2:
            continue
        if g.insertVertex(pt.x(), pt.y(), res[2]):
            changed = True
    return g, changed


def _bisect(fn, lo, hi, target, total):
    mid = 0.5 * (lo + hi)
    for _ in range(BISECT_ITER):
        mid = 0.5 * (lo + hi)
        a = fn(mid)
        if abs(a - target) <= total * 1e-11:
            break
        if a < target:
            lo = mid
        else:
            hi = mid
    return mid


# ----------------------------------------------------------------------
# splitter 1: straight, parallel cuts (fallback / "keep parallel")
# ----------------------------------------------------------------------
class _Sweep:
    """Cut lines are perpendicular to the sweep normal n=(cos nu, sin nu).
    Position t = projection on n."""
    fan = False

    def __init__(self, geom, nu):
        self.geom = geom
        self.c, self.s = math.cos(nu), math.sin(nu)
        bb = geom.boundingBox()
        self.ox, self.oy = bb.center().x(), bb.center().y()
        self.L = 2.0 * max(math.hypot(bb.width(), bb.height()), 1e-12)
        ps = [self.proj(p) for p in vertices_of(geom)]
        self.tmin, self.tmax = min(ps), max(ps)

    def proj(self, p):
        return (p.x() - self.ox) * self.c + (p.y() - self.oy) * self.s

    def _pt(self, t, u):
        return QgsPointXY(self.ox + self.c * t - self.s * u,
                          self.oy + self.s * t + self.c * u)

    def cut_line(self, t):
        return [self._pt(t, -self.L), self._pt(t, self.L)]

    def area_below(self, t):
        ring = [self._pt(t, -self.L), self._pt(t, self.L),
                self._pt(t - 2 * self.L, self.L), self._pt(t - 2 * self.L, -self.L)]
        return self.geom.intersection(_poly(ring)).area()

    def solve_area(self, target, total):
        return _bisect(self.area_below, self.tmin, self.tmax, target, total)

    def length_total(self):
        return self.tmax - self.tmin

    def at_length(self, length):
        return self.tmin + length

    def classify(self, pieces, t):
        flags = [self.proj(q.pointOnSurface().asPoint()) <= t for q in pieces]
        return ([q for q, f in zip(pieces, flags) if f],
                [q for q, f in zip(pieces, flags) if not f])


# ----------------------------------------------------------------------
# splitter 2: cuts join the same fraction of the two opposite sides
# ----------------------------------------------------------------------
def _runs(cls):
    """Cyclic runs of equal edge class -> [(class, first_edge, count)]."""
    m = len(cls)
    if all(c == cls[0] for c in cls):
        return [(cls[0], 0, m)]
    start = next(i for i in range(m) if cls[i] != cls[i - 1])
    out, i = [], 0
    while i < m:
        ci = cls[(start + i) % m]
        j = i
        while j + 1 < m and cls[(start + j + 1) % m] == ci:
            j += 1
        out.append((ci, (start + i) % m, j - i + 1))
        i = j + 1
    return out


def _cum(pts):
    cum = [0.0]
    for a, b in zip(pts[:-1], pts[1:]):
        cum.append(cum[-1] + math.hypot(b.x() - a.x(), b.y() - a.y()))
    return cum, cum[-1]


def _point_at(pts, cum, tot, t):
    d = t * tot
    for i in range(1, len(pts)):
        if d <= cum[i]:
            seg = cum[i] - cum[i - 1]
            f = (d - cum[i - 1]) / seg if seg > 0 else 0.0
            a, b = pts[i - 1], pts[i]
            return QgsPointXY(a.x() + f * (b.x() - a.x()), a.y() + f * (b.y() - a.y()))
    return QgsPointXY(pts[-1])


class _Chains:
    """The two opposite sides of the polygon that run along the sweep axis.
    A cut at parameter t (0..1) joins the points lying at the same fraction t
    of arc length on both sides, so both sides are divided in the same
    proportions (equal lengths wherever the two sides are equally long)."""
    fan = True

    def __init__(self, geom, nu):
        self.geom = geom
        c, s = math.cos(nu), math.sin(nu)
        polys = geom.asMultiPolygon() if geom.isMultipart() else [geom.asPolygon()]
        polys = [pl for pl in polys if pl and pl[0]]
        if not polys:
            raise _NoChains()
        poly = max(polys, key=lambda pl: QgsGeometry.fromPolygonXY(pl).area())
        ring = _dedupe(list(poly[0]))
        m = len(ring)
        if m < 3:
            raise _NoChains()

        lens, cls = [], []
        for i in range(m):
            a, b = ring[i], ring[(i + 1) % m]
            dx, dy = b.x() - a.x(), b.y() - a.y()
            ln = math.hypot(dx, dy)
            dot = dx * c + dy * s
            lens.append(ln)
            cls.append(0 if ln == 0 else (1 if dot >= ALONG_THR * ln
                                          else (-1 if dot <= -ALONG_THR * ln else 0)))
        best = {1: None, -1: None}
        for cl, first, cnt in _runs(cls):
            if cl == 0:
                continue
            tot = sum(lens[(first + j) % m] for j in range(cnt))
            if best[cl] is None or tot > best[cl][0]:
                best[cl] = (tot, first, cnt)
        if best[1] is None or best[-1] is None:
            raise _NoChains()
        _, a0, nA = best[1]
        _, b0, nB = best[-1]

        pts = ring[a0:] + ring[:a0]               # ring now starts at side A
        bi = (b0 - a0) % m
        if bi < nA or bi + nB > m:
            raise _NoChains()
        self.A = pts[0:nA + 1]                                   # going up the axis
        self.B = [pts[k % m] for k in range(bi, bi + nB + 1)][::-1]   # made to go up too
        self.cap = [pts[k] for k in range(bi + nB + 1, m)]       # bottom end of the polygon
        self.cumA, self.totA = _cum(self.A)
        self.cumB, self.totB = _cum(self.B)
        if self.totA <= 0 or self.totB <= 0:
            raise _NoChains()

    def _pts(self, t):
        return (_point_at(self.A, self.cumA, self.totA, t),
                _point_at(self.B, self.cumB, self.totB, t))

    def lower_polygon(self, t):
        pa, pb = self._pts(t)
        ea, eb = 1e-12 * self.totA, 1e-12 * self.totB
        ia = sum(1 for x in self.cumA if x < t * self.totA - ea)
        ib = sum(1 for x in self.cumB if x < t * self.totB - eb)
        ring = self.A[:ia] + [pa, pb] + self.B[:ib][::-1] + self.cap
        return _poly(ring)

    def area_below(self, t):
        lp = self.lower_polygon(t)
        if lp.isNull():
            return 0.0
        if not lp.isGeosValid():
            lp = lp.makeValid()
        return self.geom.intersection(lp).area()

    def solve_area(self, target, total):
        return _bisect(self.area_below, 0.0, 1.0, target, total)

    def length_total(self):
        return 0.5 * (self.totA + self.totB)

    def at_length(self, length):
        return length / self.length_total()

    def cut_line(self, t):
        pa, pb = self._pts(t)
        dx, dy = pb.x() - pa.x(), pb.y() - pa.y()
        ln = math.hypot(dx, dy)
        if ln == 0:
            raise SplitError("The two opposite sides meet at a cut position.")
        e = 1e-3 * ln
        ux, uy = dx / ln, dy / ln
        return [QgsPointXY(pa.x() - ux * e, pa.y() - uy * e),
                QgsPointXY(pb.x() + ux * e, pb.y() + uy * e)]

    def classify(self, pieces, t):
        pa, pb = self._pts(t)
        dx, dy = pb.x() - pa.x(), pb.y() - pa.y()

        def side(p):
            return dx * (p.y() - pa.y()) - dy * (p.x() - pa.x())

        lp = self.lower_polygon(t)
        ref = side(lp.pointOnSurface().asPoint()) if not lp.isNull() else 0.0
        if ref == 0:
            ref = side(self.A[0]) or side(self.B[0])
        flags = [side(q.pointOnSurface().asPoint()) * ref > 0 for q in pieces]
        return ([q for q, f in zip(pieces, flags) if f],
                [q for q, f in zip(pieces, flags) if not f])

    def side_lengths(self, cuts):
        ts = [0.0] + list(cuts) + [1.0]
        return [((b - a) * self.totA, (b - a) * self.totB) for a, b in zip(ts[:-1], ts[1:])]


# ----------------------------------------------------------------------
# cut positions
# ----------------------------------------------------------------------
def target_areas(total, p, k=1.0):
    if p.mode == "equal":
        return [total / p.n_parts] * p.n_parts
    vals = list(p.values or [])
    if not vals:
        raise SplitError("No extents given.")
    if p.percent:
        s = sum(vals)
        if s > 100.0 * (1 + REL_TOL):
            raise SplitError("The percentages add up to %.4g %% - more than 100 %%." % s)
        out = [total * v / 100.0 for v in vals]
        if 100.0 - s > 100.0 * REL_TOL:
            out.append(total * (100.0 - s) / 100.0)
        return out
    if p.absolute:
        m2 = UNITS[p.area_unit][1]
        conv = 1.0 if m2 is None else m2 / k       # chosen unit -> layer units²
        vals = [v * conv for v in vals]
        s = sum(vals)
        if s > total * (1 + REL_TOL):
            raise SplitError("Requested areas (%.*f %s) exceed polygon area (%.*f %s)." % (
                p.decimals, to_unit(s, k, p.area_unit), UNITS[p.area_unit][0],
                p.decimals, to_unit(total, k, p.area_unit), UNITS[p.area_unit][0]))
        rem = total - s
        if rem > total * REL_TOL:
            vals.append(rem)
        return vals
    s = sum(vals)
    return [total * v / s for v in vals]


def exact_area_cuts(sweep, geom, targets):
    """Cut positions found on the REAL split pieces.

    The side-matching sweep estimates "area below the cut" from a model polygon built from the two
    side chains.  On irregular parcels that model can differ from what the straight cut line really
    separates, so a typed 1.000 acre could come out as 0.99.  Here every cut is bisected on the area
    of the piece that splitGeometry() actually returns, one part after the other, so each part has
    exactly the typed extent."""
    total = geom.area()
    tol = total * 1e-10
    remaining = QgsGeometry(geom)
    tprev = 0.0 if sweep.fan else sweep.tmin
    thi = 1.0 if sweep.fan else sweep.tmax
    cuts = []

    def real_split(rem, t):
        g = QgsGeometry(rem)
        out = g.splitGeometry(sweep.cut_line(t), False)
        if not _is_success(out[0]):
            return None
        low, high = sweep.classify([g] + list(out[1]), t)
        return (low, high) if (low and high) else None

    for tgt in targets[:-1]:
        rem_area = remaining.area()
        done_area = total - rem_area
        lo, hi, t = tprev, thi, 0.5 * (tprev + thi)
        for _ in range(BISECT_ITER):
            t = 0.5 * (lo + hi)
            try:
                res = real_split(remaining, t)
            except SplitError:
                res = None
            if res is None:                       # cut line did not split: fall back on the model
                a = sweep.area_below(t) - done_area
            else:
                a = _merge(res[0]).area()
            if abs(a - tgt) <= tol:
                break
            if a < tgt:
                lo = t
            else:
                hi = t
        cuts.append(t)
        tprev = t
        res = real_split(remaining, t)
        if res is None:
            raise SplitError("A cut did not divide the polygon.")
        remaining = _merge(res[1])
    return cuts


def area_cuts(sweep, geom, p, k):
    total = geom.area()
    targets = target_areas(total, p, k)
    if getattr(sweep, "fan", False):
        try:
            return exact_area_cuts(sweep, geom, targets)
        except Exception as _exc:
            logging.getLogger(__name__).debug("%s", _exc)
    cuts, cum = [], 0.0
    for a in targets[:-1]:
        cum += a
        cuts.append(sweep.solve_area(cum, total))
    return cuts


def length_cuts(sweep, p, k):
    """Divide the total length (extent along the sweep direction; for side
    matching: the mean length of the two opposite sides)."""
    total = sweep.length_total()
    if total <= 0:
        raise SplitError("Polygon has no extent along the sweep direction.")
    if p.mode == "equal":
        lens = [total / p.n_parts] * p.n_parts
    else:
        vals = list(p.values or [])
        if not vals:
            raise SplitError("No extents given.")
        if p.percent:
            s = sum(vals)
            if s > 100.0 * (1 + REL_TOL):
                raise SplitError("The percentages add up to %.4g %% - more than 100 %%." % s)
            lens = [total * v / 100.0 for v in vals]
            if 100.0 - s > 100.0 * REL_TOL:
                lens.append(total * (100.0 - s) / 100.0)
        elif p.absolute:
            m = LENGTH_UNITS[p.length_unit][1]
            f = 1.0 if m is None else m / math.sqrt(k)   # unit -> layer units
            vals = [v * f for v in vals]
            s = sum(vals)
            if s > total * (1 + REL_TOL):
                back = 1.0 if m is None else math.sqrt(k) / m
                raise SplitError("Requested lengths (%.*f %s) exceed the polygon length (%.*f %s)." % (
                    p.decimals, s * back, LENGTH_UNITS[p.length_unit][0],
                    p.decimals, total * back, LENGTH_UNITS[p.length_unit][0]))
            if total - s > total * REL_TOL:
                vals.append(total - s)
            lens = vals
        else:
            s = sum(vals)
            lens = [total * v / s for v in vals]
    cuts, acc = [], 0.0
    for ln in lens[:-1]:
        acc += ln
        cuts.append(sweep.at_length(acc))
    return cuts


def split_polygon(geom, sweep, cuts):
    parts, remaining = [], QgsGeometry(geom)
    for t in cuts:
        g = QgsGeometry(remaining)
        out = g.splitGeometry(sweep.cut_line(t), False)
        if not _is_success(out[0]):
            raise SplitError("Cut line failed (result code %s)." % (out[0],))
        low, high = sweep.classify([g] + list(out[1]), t)
        if not low or not high:
            raise SplitError("A cut did not divide the polygon.")
        parts.append(_merge(low))
        remaining = _merge(high)
    parts.append(remaining)
    return parts


def verify_tiling(orig, parts):
    """No gaps, no overlaps: areas add up and the union equals the original."""
    total = orig.area()
    if abs(sum(p.area() for p in parts) - total) > total * REL_TOL:
        return False
    union = QgsGeometry.unaryUnion(parts)
    return union.symDifference(orig).area() <= total * REL_TOL


# ----------------------------------------------------------------------
# one feature, end to end
# ----------------------------------------------------------------------
def _sweep_angle(work, p):
    if p.direction == "horizontal":      # cut lines run west-east, parts numbered south -> north
        nu = math.pi / 2
    elif p.direction == "vertical":      # cut lines run north-south, parts numbered west -> east
        nu = 0.0
    elif p.direction == "free":
        a = math.radians(p.angle)
        nu = a if p.angle_is_sweep else a + math.pi / 2
    else:
        ref = orientation_angle(work)
        nu = ref + math.pi / 2 if p.direction == "parallel" else ref
    return nu + math.pi if p.reverse else nu


def _build_parts(work, p, k):
    """Try side-matching cuts first, fall back to straight parallel cuts."""
    nu = _sweep_angle(work, p)
    sweeps = []
    if not p.straight:
        try:
            sweeps.append(_Chains(work, nu))
        except Exception as _exc:
            logging.getLogger(__name__).debug("%s", _exc)
    sweeps.append(_Sweep(work, nu))
    err = None
    for sw in sweeps:
        try:
            cuts = length_cuts(sw, p, k) if p.divide_by == "length" else area_cuts(sw, work, p, k)
            parts = [_clean(g) for g in split_polygon(work, sw, cuts)]
            if any(g.isNull() or g.area() <= 0 for g in parts):
                raise SplitError("A part came out empty.")
            if not verify_tiling(work, parts):
                raise SplitError("Parts do not tile the polygon exactly (gap/overlap); nothing changed.")
            if sw.fan and p.divide_by == "area":
                # the typed extents must really be what comes out; otherwise use straight (exact) cuts
                want = target_areas(work.area(), p, k)
                if len(want) != len(parts) or any(abs(g.area() - w) > work.area() * 1e-7
                                                  for g, w in zip(parts, want)):
                    raise SplitError("Side-matching cuts could not give the typed extents exactly.")
            return sw, cuts, parts
        except SplitError as e:
            err = e
    raise err


def preview_split(layer, geom, p):
    """Compute (without touching the layer) what split_feature would produce.
    Returns dict(work, parts, nu, areas, fan).  Raises SplitError."""
    if geom is None or geom.isNull() or not _is_polygon(geom):
        raise SplitError("Not a polygon.")
    work = _clean(geom)
    if work.isNull() or work.area() <= 0:
        raise SplitError("Empty or unrepairable geometry.")
    k = ground_scale(layer, work)
    sweep, cuts, parts = _build_parts(work, p, k)
    return {"work": work, "parts": parts, "nu": _sweep_angle(work, p),
            "areas": [to_unit(g.area(), k, p.area_unit) for g in parts],
            "fan": sweep.fan, "k": k}


def split_feature(layer, feat, p):
    """Split one feature and edit the layer (must already be in edit mode).
    All geometry is computed and verified BEFORE the layer is touched."""
    geom = feat.geometry()
    if geom.isNull() or not _is_polygon(geom):
        raise SplitError("Not a polygon.")
    work = _clean(geom)
    if work.isNull() or work.area() <= 0:
        raise SplitError("Empty or unrepairable geometry.")

    k = ground_scale(layer, work)
    sweep, cuts, parts = _build_parts(work, p, k)
    part_areas = [to_unit(g.area(), k, p.area_unit) for g in parts]
    sides = None
    if sweep.fan:
        f = math.sqrt(k)                       # layer units -> metres
        sides = [(a * f, b * f) for a, b in sweep.side_lengths(cuts)]

    info = commit_parts(layer, feat, work, parts, p.suffix_field)
    return {"parts": info["parts"], "neighbours": info["neighbours"], "areas": part_areas,
            "fan": sweep.fan, "sides": sides}


def _writable_field_indexes(layer):
    """Indexes of real, writable attributes (excludes PKs, joins, virtual expressions)."""
    fields = layer.fields()
    pk = set()
    try:
        pk.update(layer.dataProvider().pkAttributeIndexes())
    except Exception as _exc:
        logging.getLogger(__name__).debug("%s", _exc)
    writable = []
    for i in range(fields.count()):
        fd = fields.at(i)
        if i in pk or fd.name().lower() in ("fid", "ogc_fid"):
            continue
        try:
            origin = fields.fieldOrigin(i)
            if origin in (QgsFields.OriginJoin, QgsFields.OriginExpression):
                continue
        except Exception as _exc:
            logging.getLogger(__name__).debug("%s", _exc)
        if fd.isReadOnly():
            continue
        writable.append(i)
    return writable


_GEO_TOKENS = ("$area", "$perimeter", "$length", "$geometry", "$x", "$y", "area(", "perimeter(", "length(",
               "centroid(", "bounds", "geom_to_wkt", "x(", "y(")


def geometry_derived_fields(layer):
    """Indexes of fields whose default-value expression is computed from the geometry ($area, $perimeter ...):
    their stored value must be recalculated for every part, never copied from the original polygon."""
    out = set()
    fields = layer.fields()
    for i in range(fields.count()):
        try:
            ddef = layer.defaultValueDefinition(i)
            expr = (ddef.expression() or "").lower()
            apply_upd = bool(ddef.isValid() and ddef.applyOnUpdate())
        except Exception as _exc:
            logging.getLogger(__name__).debug("%s", _exc)
            continue
        if expr and (apply_upd or any(t in expr for t in _GEO_TOKENS)):
            out.add(i)
    return out


def unique_field_indexes(layer):
    """Indexes of fields with a UNIQUE constraint: a copy onto a new part would be a duplicate (the save fails)."""
    out = set()
    for i in range(layer.fields().count()):
        try:
            if layer.fieldConstraints(i) & QgsFieldConstraints.ConstraintUnique:
                out.add(i)
        except Exception as _exc:
            logging.getLogger(__name__).debug("%s", _exc)
            continue
    return out


def refresh_derived(layer, fid, geom, only=None):
    """Recalculate the geometry-derived fields of feature `fid` for its new geometry (layer in edit mode)."""
    try:
        idxs = geometry_derived_fields(layer) & set(_writable_field_indexes(layer))
        if only is not None:
            idxs &= set(only)
        if not idxs:
            return
        tmp = QgsVectorLayerUtils.createFeature(layer, QgsGeometry(geom))
        for i in idxs:
            layer.changeAttributeValue(fid, i, tmp.attribute(i))
    except Exception as _exc:
        logging.getLogger(__name__).debug("%s", _exc)


def commit_parts(layer, feat, work, parts, suffix_field=None):
    """Write `parts` (which tile `work` exactly) into the layer: part 1 replaces
    the feature, the others are added, shared nodes are inserted into the parts
    and into every neighbour.  Layer must be in edit mode."""
    # ---- shared nodes with neighbours and between parts ---------------
    bb = work.boundingBox()
    ext = max(bb.width(), bb.height())
    scale = max(abs(bb.xMinimum()), abs(bb.xMaximum()), abs(bb.yMinimum()), abs(bb.yMaximum()))
    tol = max(ext * 1e-8, scale * 1e-12, 1e-12)
    search = work.boundingBox()
    search.grow(tol * 10)

    neighbours = {}
    for nf in layer.getFeatures(QgsFeatureRequest().setFilterRect(search)):
        if nf.id() != feat.id() and nf.hasGeometry():
            neighbours[nf.id()] = QgsGeometry(nf.geometry())

    nb_vertices = [v for g in neighbours.values() for v in vertices_of(g)]

    def safe_insert(g, pts):
        new, changed = insert_missing_vertices(g, pts, tol)
        if changed and new.isGeosValid() and abs(new.area() - g.area()) <= max(g.area(), 1e-12) * REL_TOL:
            return new
        return g

    parts = [safe_insert(g, nb_vertices) for g in parts]
    for i in range(len(parts)):
        others = [v for j, g in enumerate(parts) if j != i for v in vertices_of(g)]
        parts[i] = safe_insert(parts[i], others)

    part_vertices = [v for g in parts for v in vertices_of(g)]
    nb_updates = {}
    for nid, ng in neighbours.items():
        new = safe_insert(ng, part_vertices)
        if new is not ng:
            nb_updates[nid] = new

    # ---- match layer geometry type ------------------------------------
    is_multi = QgsWkbTypes.isMultiType(layer.wkbType())
    final = []
    for g in parts:
        if is_multi:
            g = QgsGeometry(g)
            g.convertToMultiType()
            final.append(g)
        elif g.isMultipart():
            final.extend(g.asGeometryCollection())
        else:
            final.append(g)

    if not final or any(g is None or g.isNull() for g in final):
        raise RuntimeError("Split produced no usable geometry.")

    # ---- edit the layer (re-read feature inside active edit session) ---
    fid = feat.id()
    live_feat = layer.getFeature(fid)
    src = live_feat if live_feat.isValid() else feat
    writable = _writable_field_indexes(layer)
    base_attrs = {i: src.attribute(i) for i in writable}
    sfx_idx = layer.fields().lookupField(suffix_field) if suffix_field else -1
    suffix_skipped = bool(suffix_field) and (sfx_idx < 0 or sfx_idx not in base_attrs)

    def label(n):
        if sfx_idx < 0:
            return None
        v = src.attribute(sfx_idx)
        return str(n) if v is None or v == NULL else "%s_%d" % (v, n)

    derived = geometry_derived_fields(layer)
    unique = unique_field_indexes(layer)

    if not layer.changeGeometry(fid, final[0]):
        raise RuntimeError("Could not update geometry of original feature.")
    refresh_derived(layer, fid, final[0])                      # area / perimeter fields of part 1
    if sfx_idx >= 0 and sfx_idx in base_attrs:
        layer.changeAttributeValue(fid, sfx_idx, label(1))

    for n, g in enumerate(final[1:], start=2):
        nf = QgsVectorLayerUtils.createFeature(layer, g)       # defaults (counters, $area ...) for THIS part
        for i, v in base_attrs.items():
            if i in derived or i in unique:
                continue                                       # recalculated / kept unique, never a stale copy
            nf.setAttribute(i, v)
        if sfx_idx >= 0 and sfx_idx in base_attrs:
            nf.setAttribute(sfx_idx, label(n))
        if not layer.addFeature(nf):
            raise RuntimeError("The layer refused a new part.")

    for nid, ng in nb_updates.items():
        if not layer.changeGeometry(nid, ng):
            raise RuntimeError("Could not update a neighbouring polygon (feature %s)." % nid)
        refresh_derived(layer, nid, ng)

    return {"parts": len(final), "neighbours": len(nb_updates), "suffix_skipped": suffix_skipped}
