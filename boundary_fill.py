# -*- coding: utf-8 -*-
"""Click inside a closed line boundary -> polygon.

BoundaryFaces   cuts a LINE layer into every closed area it encloses (noding + polygonize) and finds the area under
                a point.  The result is cached and rebuilt only when the line layer changes.
get_layer / set_layer / pick_layer   the boundary line layer is chosen ONCE and remembered in the project file.
"""
import logging
from qgis.PyQt.QtCore import QSettings
from qgis.PyQt.QtWidgets import QInputDialog
from qgis.core import (Qgis, QgsCoordinateTransform, QgsFeature, QgsGeometry, QgsPointXY, QgsProject, QgsRectangle,
                       QgsSpatialIndex, QgsUnitTypes, QgsVectorLayer, QgsWkbTypes)

from . import gap_snap
from .splitter_core import GEOM_LINE

SCOPE, KEY = "bhoomi_mitra", "boundary_line_layer"
EPS = 1e-7
GAP_KEY = "bhoomi_mitra/boundary_gap_cm"          # (a new key: the old 1 m setting of 0.32.1 is dropped)
GAP_DEFAULT_M = 0.01                                # 1 cm: only snapping errors are closed automatically
MODE_KEY = "bhoomi_mitra/boundary_mode"
MODES = ("single", "box")                           # single = one click, one polygon (default); box = drag a box


_gap_cache = [None]


def gap_metres():
    """Gap tolerance in metres (read from the settings once, then kept: it is asked on every mouse move)."""
    if _gap_cache[0] is None:
        try:
            _gap_cache[0] = max(0.0, float(QSettings().value(GAP_KEY, GAP_DEFAULT_M * 100.0))) / 100.0
        except Exception:
            _gap_cache[0] = GAP_DEFAULT_M
    return _gap_cache[0]


def set_gap_metres(v):
    v = max(0.0, float(v))
    _gap_cache[0] = v
    QSettings().setValue(GAP_KEY, v * 100.0)                        # kept in centimetres


def get_mode():
    m = str(QSettings().value(MODE_KEY, "single"))
    return m if m in MODES else "single"


def set_mode(m):
    QSettings().setValue(MODE_KEY, m if m in MODES else "single")


def gap_in_crs_units(crs):
    """The gap tolerance converted from metres to the units of `crs`."""
    m = gap_metres()
    try:
        try:
            meters = Qgis.DistanceUnit.Meters
        except AttributeError:
            meters = QgsUnitTypes.DistanceMeters
        return m * QgsUnitTypes.fromUnitToUnitFactor(meters, crs.mapUnits())
    except Exception:
        return m / 111320.0 if crs.isGeographic() else m


# ---- the one-time configuration ---------------------------------------------------------------
def line_layers():
    return [lyr for lyr in QgsProject.instance().mapLayers().values()
            if isinstance(lyr, QgsVectorLayer) and QgsWkbTypes.geometryType(lyr.wkbType()) == GEOM_LINE]


def get_layer():
    """The configured boundary line layer, or None (not set / removed from the project)."""
    lid, _ok = QgsProject.instance().readEntry(SCOPE, KEY, "")
    lyr = QgsProject.instance().mapLayer(lid) if lid else None
    if isinstance(lyr, QgsVectorLayer) and QgsWkbTypes.geometryType(lyr.wkbType()) == GEOM_LINE:
        return lyr
    return None


def set_layer(layer):
    QgsProject.instance().writeEntry(SCOPE, KEY, layer.id() if layer is not None else "")


def pick_layer(parent, current=None):
    """Let the user choose the boundary line layer (only one line layer = chosen without asking).
    Returns the layer, or None when there is none / the user cancelled."""
    lines = line_layers()
    if not lines:
        return None
    if len(lines) == 1 and current is None:
        set_layer(lines[0])
        return lines[0]
    names, seen = [], {}
    for lyr in lines:
        n = lyr.name()
        seen[n] = seen.get(n, 0) + 1
        names.append(n if seen[n] == 1 else "%s (%d)" % (n, seen[n]))
    start = lines.index(current) if current in lines else 0
    name, ok = QInputDialog.getItem(parent, "Bhoomi Mitra", "Boundary LINE layer (asked only once):",
                                    names, start, False)
    if not ok:
        return None
    layer = lines[names.index(name)]
    set_layer(layer)
    return layer


# ---- closed areas of a line layer ---------------------------------------------------------------
def _crs_key(crs):
    return crs.authid() or crs.toWkt()


class BoundaryFaces:
    def __init__(self):
        self._src = None
        self._crs_key = None
        self._tol = None
        self._faces = []
        self._index = None
        self._dirty = True

    # -- cache handling
    def _watch(self, layer):
        for name in ("layerModified", "editingStopped", "dataChanged", "subsetStringChanged"):
            sig = getattr(layer, name, None)
            if sig is not None:
                try:
                    sig.connect(self.invalidate)
                except Exception as _exc:
                    logging.getLogger(__name__).debug("%s", _exc)

    def _unwatch(self, layer):
        for name in ("layerModified", "editingStopped", "dataChanged", "subsetStringChanged"):
            sig = getattr(layer, name, None)
            if sig is not None:
                try:
                    sig.disconnect(self.invalidate)
                except Exception as _exc:
                    logging.getLogger(__name__).debug("%s", _exc)

    def invalidate(self, *_):
        self._dirty = True

    def mark_empty(self):
        """After a failed build: no areas, and do not retry on every mouse move."""
        self._faces, self._index, self._dirty = [], QgsSpatialIndex(), False

    def release(self):
        if self._src is not None:
            try:
                self._unwatch(self._src)
            except RuntimeError as _exc:  # layer already deleted
                logging.getLogger(__name__).debug("%s", _exc)
        self._src = None
        self._faces, self._index, self._dirty = [], None, True

    def ready_for(self, line_layer, target_crs):
        return (not self._dirty and self._src is line_layer and self._crs_key == _crs_key(target_crs)
                and self._tol == gap_in_crs_units(target_crs))

    # -- building
    def build(self, line_layer, target_crs):
        """Close small gaps, node every line against every other and polygonize.  Faces are kept in target_crs."""
        if self._src is not line_layer:
            self.release()
            self._src = line_layer
            self._watch(line_layer)
        self._crs_key = _crs_key(target_crs)
        self._dirty = False
        xf = None
        if line_layer.crs() != target_crs:
            xf = QgsCoordinateTransform(line_layer.crs(), target_crs, QgsProject.instance())
        tol = gap_in_crs_units(target_crs)
        self._tol = tol
        parts = []                                     # every line (part) as a plain list of (x, y)
        for f in line_layer.getFeatures():
            g = f.geometry()
            if g is None or g.isNull() or g.isEmpty():
                continue
            g = QgsGeometry(g)
            if xf is not None:
                g.transform(xf)
            try:
                polylines = g.asMultiPolyline() if g.isMultipart() else [g.asPolyline()]
            except Exception as _exc:
                logging.getLogger(__name__).debug("%s", _exc)
                continue
            for pl in polylines:
                parts.append([(p.x(), p.y()) for p in pl])
        parts = gap_snap.clean_parts(parts)
        self._faces, self._index, self._dirty = [], QgsSpatialIndex(), False
        if not parts:
            return 0
        if tol > 0:                                    # small gaps / snapping errors must not stop a polygon
            pidx = QgsSpatialIndex()
            for n, pts in enumerate(parts):
                feat = QgsFeature(n)
                feat.setGeometry(QgsGeometry.fromPolylineXY([QgsPointXY(x, y) for x, y in pts]))
                pidx.addFeature(feat)
            gap_snap.snap_gaps(parts, tol, lambda x0, y0, x1, y1: pidx.intersects(QgsRectangle(x0, y0, x1, y1)))
        lines = [QgsGeometry.fromPolylineXY([QgsPointXY(x, y) for x, y in pts]) for pts in parts]
        noded = QgsGeometry.unaryUnion(lines)          # splits lines at every crossing / T-junction
        if noded is None or noded.isNull():
            return 0
        poly = QgsGeometry.polygonize([noded])         # every closed area; dangling line ends are ignored
        if poly is None or poly.isNull():
            return 0
        for i, part in enumerate(poly.asGeometryCollection()):
            if part.isNull() or part.isEmpty() or part.area() <= 0:
                continue
            self._faces.append(part)
            feat = QgsFeature(len(self._faces) - 1)
            feat.setGeometry(part)
            self._index.addFeature(feat)
        return len(self._faces)

    @property
    def count(self):
        return len(self._faces)

    # -- query
    def faces_in_rect(self, rect):
        """Every closed area whose inside point lies in the QgsRectangle (build CRS), top to bottom, left to right."""
        if self._index is None:
            return []
        out = []
        for i in self._index.intersects(rect):
            g = self._faces[i]
            try:
                pt = g.pointOnSurface().asPoint()
            except Exception as _exc:
                logging.getLogger(__name__).debug("%s", _exc)
                continue
            if rect.contains(pt):
                out.append((-round(pt.y(), 6), pt.x(), QgsGeometry(g)))
        out.sort(key=lambda t: (t[0], t[1]))
        return [t[2] for t in out]

    def face_at(self, pt):
        """The smallest closed area that contains the QgsPointXY pt (in the CRS given to build), or None."""
        if self._index is None or not self._faces:
            return None
        probe = QgsGeometry.fromPointXY(QgsPointXY(pt))
        best = None
        for i in self._index.intersects(QgsRectangle(pt.x() - EPS, pt.y() - EPS, pt.x() + EPS, pt.y() + EPS)):
            g = self._faces[i]
            if g.contains(probe) and (best is None or g.area() < best.area()):
                best = g
        return QgsGeometry(best) if best is not None else None


def flat_polygon(face):
    """A single plain 2-D polygon (Z / M dropped) from a face geometry."""
    try:
        if QgsWkbTypes.hasZ(face.wkbType()) or QgsWkbTypes.hasM(face.wkbType()):
            rings = face.asPolygon()
            if rings:
                return QgsGeometry.fromPolygonXY(rings)
    except Exception as _exc:
        logging.getLogger(__name__).debug("%s", _exc)
    return QgsGeometry(face)
