# -*- coding: utf-8 -*-
"""AutoCAD-style object snap for every map tool of the plugin.

Endpoint, Midpoint, Intersection, Nearest, Perpendicular, Centre - each can be switched on / off in the
snapping bar (the same bar is in every tool window).  It works on every visible vector layer, independent of
QGIS' own snapping settings (those are only used when this snap is switched off).

    snapper = OSnapper(canvas)            # inside a QgsMapTool
    pt = snapper.point(event, ref=last)   # QgsPointXY - snapped when possible, marker + tip shown
    snapper.hide()                        # in deactivate()
"""
import logging
from qgis.PyQt.QtCore import QEvent, QObject, QSettings, Qt, pyqtSignal
from qgis.PyQt.QtGui import QColor, QCursor
from qgis.PyQt.QtWidgets import QToolTip
from qgis.core import QgsCoordinateTransform, QgsFeatureRequest, QgsGeometry, QgsPointXY, QgsProject, QgsRectangle, \
    QgsVectorLayer, QgsWkbTypes
from qgis.gui import QgsVertexMarker
from .canvas_items import TrackedBand, TrackedMarker

from . import osnap_calc as oc
from .splitter_core import GEOM_LINE, GEOM_POINT, GEOM_POLYGON

_KEY = "acre_polygon_splitter/osnap/%s"
DEFAULT_MODES = ("end", "mid", "int", "near")
MAX_FEATURES = 250


class _Settings(QObject):
    changed = pyqtSignal()

    def __init__(self):
        super().__init__()
        self._enabled = None
        self._modes = None
        self._ortho = False

    # -- persistence -----------------------------------------------------------------------
    def _load(self):
        if self._enabled is not None:
            return
        try:
            s = QSettings()
            self._enabled = bool(s.value(_KEY % "enabled", True, type=bool))
            raw = s.value(_KEY % "modes", None)
            self._modes = set(str(raw).split(",")) & set(oc.MODES) if raw is not None else set(DEFAULT_MODES)
        except Exception:
            self._enabled, self._modes = True, set(DEFAULT_MODES)

    def _save(self):
        try:
            s = QSettings()
            s.setValue(_KEY % "enabled", self._enabled)
            s.setValue(_KEY % "modes", ",".join(sorted(self._modes)))
        except Exception as _exc:
            logging.getLogger(__name__).debug("%s", _exc)

    @property
    def enabled(self):
        self._load()
        return self._enabled

    def set_enabled(self, on):
        self._load()
        self._enabled = bool(on)
        self._save()
        self.changed.emit()

    @property
    def modes(self):
        self._load()
        return set(self._modes)

    def set_mode(self, mode, on):
        self._load()
        (self._modes.add if on else self._modes.discard)(mode)
        self._save()
        self.changed.emit()

    @property
    def ortho(self):
        return self._ortho

    def set_ortho(self, on):
        self._ortho = bool(on)
        self.changed.emit()


settings = _Settings()

TOL_PX = 12


# ----------------------------------------------------------------------------------------------
def _parts(g):
    """[(kind, [[(x, y), ...] rings/lines])] of a geometry already in map CRS."""
    try:
        g.convertToStraightSegment()
    except Exception as _exc:
        logging.getLogger(__name__).debug("%s", _exc)
    t = QgsWkbTypes.geometryType(g.wkbType())
    out = []
    try:
        if t == GEOM_POLYGON:
            polys = g.asMultiPolygon() if g.isMultipart() else [g.asPolygon()]
            for rings in polys:
                out.append(("poly", [[(p.x(), p.y()) for p in r] for r in rings]))
        elif t == GEOM_LINE:
            lines = g.asMultiPolyline() if g.isMultipart() else [g.asPolyline()]
            out.append(("line", [[(p.x(), p.y()) for p in ln] for ln in lines]))
        elif t == GEOM_POINT:
            pts = g.asMultiPoint() if g.isMultipart() else [g.asPoint()]
            out.append(("point", [[(p.x(), p.y())] for p in pts]))
    except Exception as _exc:
        logging.getLogger(__name__).debug("%s", _exc)
    return out


_cache = {"key": None, "centre": None, "reach": 0.0, "segs": [], "cents": [], "t": 0.0, "no_end": frozenset()}
_version = [0]                      # bumped whenever any layer's data changes
_watched = set()
CACHE_SECONDS = 8.0
WINDOW_TOL = 8.0                    # the cached neighbourhood reaches this many snap tolerances around the cursor


def _bump(*_):
    _version[0] += 1


def _watch(lyr):
    """Any edit of a layer makes the cached neighbourhood stale."""
    try:
        lid = lyr.id()
        if lid in _watched:
            return
        _watched.add(lid)
        for name in ("geometryChanged", "featureAdded", "featureDeleted", "editingStopped", "afterRollBack",
                     "afterCommitChanges", "dataChanged", "editCommandEnded", "attributeValueChanged"):
            sig = getattr(lyr, name, None)
            if sig is not None:
                try:
                    sig.connect(_bump)
                except Exception as _exc:
                    logging.getLogger(__name__).debug("%s", _exc)
        try:
            lyr.destroyed.connect(lambda *_a, i=lid: _watched.discard(i))
        except Exception as _exc:
            logging.getLogger(__name__).debug("%s", _exc)
    except Exception as _exc:
        logging.getLogger(__name__).debug("%s", _exc)


_no_end = set()


def _gather_raw(canvas, map_pt, reach, want_centres):
    segs, cents = [], []
    _no_end.clear()
    dest = canvas.mapSettings().destinationCrs()
    rect_map = QgsRectangle(map_pt.x() - reach, map_pt.y() - reach, map_pt.x() + reach, map_pt.y() + reach)
    for lyr in canvas.layers():
        if not isinstance(lyr, QgsVectorLayer) or not lyr.isValid():
            continue
        _watch(lyr)
        try:
            xf = None
            rect = rect_map
            if lyr.crs() != dest:
                xf = QgsCoordinateTransform(lyr.crs(), dest, QgsProject.instance())
                rect = QgsCoordinateTransform(dest, lyr.crs(), QgsProject.instance()).transformBoundingBox(rect_map)
            req = QgsFeatureRequest().setFilterRect(rect).setLimit(MAX_FEATURES)
            req.setSubsetOfAttributes([])
            for f in lyr.getFeatures(req):
                g = QgsGeometry(f.geometry())
                if g.isNull():
                    continue
                if xf is not None:
                    g.transform(xf)
                for kind, rings in _parts(g):
                    for r in rings:
                        if kind != "point" and len(r) >= 5:
                            _no_end.update(oc.curve_vertices(r))     # circle / arc vertices are not end points
                        if len(r) == 1:
                            segs.append((r[0], r[0]))
                        for a, b in zip(r, r[1:]):
                            segs.append((a, b))
                if want_centres and QgsWkbTypes.geometryType(g.wkbType()) == GEOM_POLYGON:
                    c = g.centroid()
                    if not c.isNull():
                        p = c.asPoint()
                        cents.append((p.x(), p.y()))
        except Exception as _exc:
            logging.getLogger(__name__).debug("%s", _exc)
            continue
    return segs, cents


def clear_cache():
    _cache["key"] = None


def gather(canvas, map_pt, tol_map, want_centres=True):
    """(segments, centres) of every visible vector feature near map_pt (all in map CRS).

    The neighbourhood is read ONCE for a window of WINDOW_TOL tolerances around the cursor and re-used while the
    mouse stays inside it (and nothing was edited / zoomed / switched) - reading the layers on every mouse move
    was what made QGIS slow."""
    import time
    try:
        key = (round(canvas.mapUnitsPerPixel(), 9), canvas.mapSettings().destinationCrs().authid(),
               tuple(lyr.id() for lyr in canvas.layers()), _version[0], bool(want_centres))
    except Exception:
        key = None
    c = _cache
    now = time.monotonic()
    if (key is not None and c["key"] == key and c["centre"] is not None and now - c["t"] < CACHE_SECONDS
            and max(abs(map_pt.x() - c["centre"][0]), abs(map_pt.y() - c["centre"][1])) <= c["reach"] - tol_map):
        return c["segs"], c["cents"]
    reach = tol_map * WINDOW_TOL
    segs, cents = _gather_raw(canvas, map_pt, reach, want_centres)
    c.update(key=key, centre=(map_pt.x(), map_pt.y()), reach=reach, segs=segs, cents=cents, t=now,
             no_end=frozenset(_no_end))
    return segs, cents


def snap(canvas, map_pt, ref=None, extra_segments=(), tol_px=TOL_PX):
    """(kind, QgsPointXY) of the best snap near map_pt, or None.  Uses the user's switched-on modes."""
    modes = settings.modes
    if not settings.enabled or not modes:
        return None
    tol = canvas.mapUnitsPerPixel() * tol_px
    segs, cents = gather(canvas, map_pt, tol, "cen" in modes)
    segs = list(segs) + list(extra_segments)
    r = oc.snap_point(segs, (map_pt.x(), map_pt.y()), tol, modes,
                      ref=(ref.x(), ref.y()) if ref is not None else None, centres=cents,
                      no_end=_cache["no_end"])
    if r is None:
        return None
    return r[0], QgsPointXY(r[1][0], r[1][1])


# ----------------------------------------------------------------------------------------------
def _icon(name):
    try:
        return getattr(QgsVertexMarker.IconType, name)          # QGIS 4 / scoped enums
    except AttributeError:
        return getattr(QgsVertexMarker, name)


_ICON = {"end": _icon("ICON_BOX"), "mid": _icon("ICON_TRIANGLE"), "int": _icon("ICON_X"),
         "near": _icon("ICON_DOUBLE_TRIANGLE"), "perp": _icon("ICON_RHOMBUS"), "cen": _icon("ICON_CIRCLE")}
_COLOR = {"end": "#00c853", "mid": "#00b8d4", "int": "#ff6d00", "near": "#aa00ff", "perp": "#2962ff",
          "cen": "#d50000"}


class OSnapper:
    """Put one in every map tool: it snaps the mouse and draws the AutoCAD-style marker."""

    def __init__(self, canvas):
        self.canvas = canvas
        self._mk = None
        self.last_kind = None
        self._memo = None                  # (key, pixel, time, result) of the last mouse-move computation

    def _marker(self):
        try:
            detached = self._mk is None or self._mk.scene() is None
        except Exception:
            detached = True
        if detached:
            self._mk = TrackedMarker(self.canvas)
            self._mk.setIconSize(13)
            self._mk.setPenWidth(3)
        return self._mk

    def point(self, e, ref=None, extra_segments=(), ortho_from=None):
        """The (snapped) map point for mouse event e.  ortho_from = previous point for ORTHO mode.

        Mouse MOVES closer than 30 ms / 4 px to the previous one are answered from the last result (the screen
        cannot show more anyway); clicks are always computed exactly."""
        import time
        is_move = False
        try:
            is_move = e.type() == QEvent.Type.MouseMove
        except Exception as _exc:
            logging.getLogger(__name__).debug("%s", _exc)
        key = None
        if is_move:
            try:
                px = e.pos()
                key = ((ref.x(), ref.y()) if ref is not None else None,
                       (ortho_from.x(), ortho_from.y()) if ortho_from is not None else None,
                       settings.ortho, settings.enabled, tuple(sorted(settings.modes)), len(extra_segments))
                m = self._memo
                if m is not None and m[0] == key and time.monotonic() - m[2] < 0.03 \
                        and abs(px.x() - m[1][0]) < 4 and abs(px.y() - m[1][1]) < 4:
                    return m[3]
            except Exception:
                key = None
        res = self._compute(e, ref, extra_segments, ortho_from)
        if key is not None:
            try:
                self._memo = (key, (e.pos().x(), e.pos().y()), time.monotonic(), res)
            except Exception:
                self._memo = None
        else:
            self._memo = None
        return res

    def _compute(self, e, ref, extra_segments, ortho_from):
        raw = QgsPointXY(e.mapPoint())
        if ortho_from is not None and settings.ortho:
            x, y = oc.ortho((ortho_from.x(), ortho_from.y()), (raw.x(), raw.y()))
            raw = QgsPointXY(x, y)
        if not settings.enabled:
            self.hide()
            try:
                p = QgsPointXY(e.snapPoint())          # QGIS' own snapping when ours is switched off
                return p if ortho_from is None or not settings.ortho else raw
            except Exception:
                return raw
        try:
            hit = snap(self.canvas, raw, ref=ref if ref is not None else ortho_from, extra_segments=extra_segments)
        except Exception:
            hit = None
        if hit is None:
            self.hide()
            return raw
        kind, p = hit
        m = self._marker()
        m.setIconType(_ICON[kind])
        m.setColor(QColor(_COLOR[kind]))
        m.setCenter(p)
        m.show()
        if kind != self.last_kind or not QToolTip.isVisible():       # the tip only when the snap kind changes
            try:
                QToolTip.showText(QCursor.pos(), oc.LABEL[kind], self.canvas)
            except Exception as _exc:
                logging.getLogger(__name__).debug("%s", _exc)
        self.last_kind = kind
        return p

    def hide(self):
        had_tip = self.last_kind is not None
        self.last_kind = None
        if self._mk is not None:
            self._mk.hide()
        if had_tip:
            try:
                QToolTip.hideText()
            except Exception as _exc:
                logging.getLogger(__name__).debug("%s", _exc)
