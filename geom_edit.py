# -*- coding: utf-8 -*-
"""Move / mirror / offset of ANY geometry: points, lines, polygons, multi-part and curved ones.

All the work is done in a local metric *frame*, so a typed 12 m is 12 m on the ground in any CRS
(planar grid metres when the project ellipsoid is "None" and the layer CRS is projected, otherwise
a local azimuthal-equidistant frame, the same rule as the rest of the plugin).
"""
import logging
from qgis.core import QgsGeometry, QgsPointXY

from . import line_ops as lo
from .node_cleaner import build_geometry, polygons_xy
from .splitter_core import GEOM_LINE, GEOM_POINT, GEOM_POLYGON, _crs_metres_per_unit, project_ellipsoid
from .survey_common import make_frame, xform

LEFT_OUT, RIGHT_IN = "a", "b"      # offset side: lines = left / right, polygons = outside / inside


class Frame(object):
    """Layer CRS <-> local metric frame (distances in `metres_per_unit` of the frame)."""

    def __init__(self, layer_crs, origin):
        planar = (not layer_crs.isGeographic()) and not project_ellipsoid(layer_crs)
        if planar:
            self.crs, self.mpu = layer_crs, _crs_metres_per_unit(layer_crs)
        else:
            self.crs, self.mpu = make_frame(layer_crs, origin), 1.0
        self.layer_crs = layer_crs
        self._fwd = xform(layer_crs, self.crs)
        self._back = xform(self.crs, layer_crs)

    def units(self, metres):
        """Metres -> frame units."""
        return metres / (self.mpu or 1.0)

    def metres(self, units):
        return units * (self.mpu or 1.0)

    def to_frame(self, geom):
        g = QgsGeometry(geom)
        g.transform(self._fwd)
        return g

    def from_frame(self, geom):
        g = QgsGeometry(geom)
        g.transform(self._back)
        return g

    def point(self, pt, src_crs):
        """A QgsPointXY given in `src_crs` (e.g. the map CRS) -> (x, y) in the frame."""
        q = xform(src_crs, self.crs).transform(QgsPointXY(pt))
        return (q.x(), q.y())


def geometry_kind(geom):
    """'point' | 'line' | 'polygon'"""
    from qgis.core import QgsWkbTypes
    gt = QgsWkbTypes.geometryType(geom.wkbType())
    return "point" if gt == GEOM_POINT else ("line" if gt == GEOM_LINE else "polygon")


# ----------------------------------------------------------------------
def move(geom, dx, dy):
    g = QgsGeometry(geom)
    g.translate(dx, dy)
    return g


def mirror(geom, a, b):
    """Reflect every vertex in the line through a and b (tuples).  Raises ValueError for a == b."""
    g = QgsGeometry(geom)
    pts = [(v.x(), v.y()) for v in g.vertices()]
    for i, p in enumerate(pts):
        x, y = lo.mirror_point(p, a, b)
        g.moveVertex(x, y, i)
    if geometry_kind(g) == "polygon":          # a mirror image runs the other way round: restore the ring direction
        try:
            h = QgsGeometry(g)
            if hasattr(h, "forceRHR"):
                h.forceRHR()
            if h.isGeosValid():
                g = h
        except Exception as _exc:
            logging.getLogger(__name__).debug("%s", _exc)
    return g


def _area2(ring):
    s = 0.0
    for i in range(len(ring)):
        x1, y1 = ring[i]
        x2, y2 = ring[(i + 1) % len(ring)]
        s += x1 * y2 - x2 * y1
    return s


def offset(geom, dist, side=LEFT_OUT):
    """Parallel copy at `dist` (>= 0, frame units).

    Lines: side 'a' = left of the travel direction, 'b' = right.  Polygons: 'a' = outside (grows),
    'b' = inside (shrinks); holes move the other way so the polygon grows / shrinks everywhere.
    Returns None for points (they have no offset) and for shapes that collapse."""
    kind = geometry_kind(geom)
    if kind == "point" or dist <= 0:
        return None
    g = QgsGeometry(geom)
    try:
        g.convertToStraightSegment()
    except Exception as _exc:
        logging.getLogger(__name__).debug("%s", _exc)
    if kind == "line":
        sign = 1.0 if side == LEFT_OUT else -1.0
        lines = g.asMultiPolyline() if g.isMultipart() else [g.asPolyline()]
        out = []
        for ln in lines:
            pts = [(p.x(), p.y()) for p in ln]
            if len(pts) < 2:
                continue
            out.append([QgsPointXY(x, y) for x, y in lo.offset_line(pts, sign * dist)])
        if not out:
            return None
        return (QgsGeometry.fromMultiPolylineXY(out) if (g.isMultipart() or len(out) > 1)
                else QgsGeometry.fromPolylineXY(out[0]))
    grow = dist if side == LEFT_OUT else -dist
    polys = []
    for rings in polygons_xy(g):
        new = []
        for k, r in enumerate(rings):
            if len(r) < 3:
                continue
            ccw = _area2(r) > 0
            toward_enclosed = (k > 0) if grow > 0 else (k == 0)      # holes shrink when the polygon grows
            sign = 1.0 if toward_enclosed == ccw else -1.0           # left of travel = enclosed area for CCW rings
            o = lo.offset_line(r + [r[0]], sign * abs(grow))
            if len(o) > 1 and o[0] == o[-1]:
                o = o[:-1]
            if len(o) >= 3:
                new.append(o)
        if new and len(new[0]) >= 3:
            polys.append(new)
    if not polys:
        return None
    return build_geometry(polys, g.isMultipart())
