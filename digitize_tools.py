# -*- coding: utf-8 -*-
"""Map tools used by the survey dialogs: pick a point, pick an existing line, click two points."""
import logging
from qgis.PyQt.QtCore import Qt, pyqtSignal
from qgis.PyQt.QtGui import QColor
from qgis.core import (QgsCoordinateTransform, QgsFeatureRequest, QgsGeometry, QgsPointXY, QgsProject,
                       QgsRectangle, QgsVectorLayer, QgsWkbTypes)
from qgis.gui import QgsMapTool, QgsRubberBand
from .safety import guard_tool
from .canvas_items import TrackedBand, TrackedMarker

from .osnap import OSnapper
from .splitter_core import GEOM_LINE, GEOM_POLYGON

try:
    from qgis.gui import QgsSnapIndicator
except Exception:                       # very old QGIS: no indicator, snapping still works
    QgsSnapIndicator = None

PICK_PX = 10


def _show_match(indicator, e):
    """Show the snap marker (a coloured square / cross) under the mouse when snapping is on."""
    if indicator is not None:
        try:
            indicator.setMatch(e.mapPointMatch())
        except Exception as _exc:
            logging.getLogger(__name__).debug("%s", _exc)


def _clear_match(indicator):
    if indicator is not None:
        try:
            from qgis.core import QgsPointLocator
            indicator.setMatch(QgsPointLocator.Match())
        except Exception as _exc:
            logging.getLogger(__name__).debug("%s", _exc)


def _snapped_line(e, canvas):
    """(layer, feature id, snapped point in the layer CRS) when the mouse is snapped to a LINE feature, else None."""
    try:
        m = e.mapPointMatch()
        if not m.isValid() or m.layer() is None or m.featureId() is None:
            return None
        lyr = m.layer()
        if QgsWkbTypes.geometryType(lyr.wkbType()) != GEOM_LINE:
            return None
        xf = QgsCoordinateTransform(canvas.mapSettings().destinationCrs(), lyr.crs(), QgsProject.instance())
        return lyr, int(m.featureId()), xf.transform(QgsPointXY(e.snapPoint()))
    except Exception:
        return None


def forward_key_to_box(box, ev):
    """Digits, Backspace, Enter, Esc go into the on-map typing box while it is open.  True = taken."""
    if box is None or not box.isVisible():
        return False
    k = ev.key()
    txt = ev.text()
    if (txt and (txt.isdigit() or txt in ".,;<@ xX*-")) or k in (
            Qt.Key.Key_Backspace, Qt.Key.Key_Return, Qt.Key.Key_Enter, Qt.Key.Key_Escape, Qt.Key.Key_Delete):
        box.feed(ev)
        ev.accept()
        return True
    return False


@guard_tool
class PointPickTool(QgsMapTool):
    """Click one point (the project's snapping settings are honoured and the snap marker shown):
    emits it in the map CRS."""
    picked = pyqtSignal(object)
    moving = pyqtSignal(object)             # the (snapped) point under the mouse

    def __init__(self, canvas):
        super().__init__(canvas)
        self.setCursor(Qt.CursorShape.CrossCursor)
        self._os = OSnapper(canvas)
        self.ref = None                          # previous point (for the Perpendicular snap), set by the caller

    def _clear_snap(self):
        self._os.hide()

    def canvasMoveEvent(self, e):
        self.moving.emit(self._os.point(e, ref=self.ref))

    def canvasReleaseEvent(self, e):
        if e.button() != Qt.MouseButton.LeftButton:
            return
        self.picked.emit(self._os.point(e, ref=self.ref))

    def deactivate(self):
        self._clear_snap()
        super().deactivate()


@guard_tool
class PickLineTool(QgsMapTool):
    """Click an existing line: emits (layer, feature id, click point in the layer's CRS)."""
    picked = pyqtSignal(object, int, object)
    nothing = pyqtSignal()

    def __init__(self, canvas):
        super().__init__(canvas)
        self.canvas_ = canvas
        self.setCursor(Qt.CursorShape.CrossCursor)
        self._snap = QgsSnapIndicator(canvas) if QgsSnapIndicator is not None else None

    def canvasMoveEvent(self, e):
        _show_match(self._snap, e)

    def deactivate(self):
        _clear_match(self._snap)
        super().deactivate()

    def canvasReleaseEvent(self, e):
        if e.button() != Qt.MouseButton.LeftButton:
            return
        hit = _snapped_line(e, self.canvas_)
        if hit is not None:                      # snapping is on and the click hooked onto a line: use that line
            self.picked.emit(*hit)
            return
        mp = e.mapPoint()
        step = self.canvas_.mapUnitsPerPixel() * PICK_PX
        root = QgsProject.instance().layerTreeRoot()
        dest = self.canvas_.mapSettings().destinationCrs()
        best = None
        for lyr in QgsProject.instance().mapLayers().values():
            if not isinstance(lyr, QgsVectorLayer) or QgsWkbTypes.geometryType(lyr.wkbType()) != GEOM_LINE:
                continue
            node = root.findLayer(lyr.id())
            if node is not None and not node.isVisible():
                continue
            try:
                xf = QgsCoordinateTransform(dest, lyr.crs(), QgsProject.instance())
                p = xf.transform(mp)
                r = max(p.distance(xf.transform(QgsPointXY(mp.x() + step, mp.y()))), 1e-12)
                rect = QgsRectangle(p.x() - r, p.y() - r, p.x() + r, p.y() + r)
                pg = QgsGeometry.fromPointXY(p)
                for f in lyr.getFeatures(QgsFeatureRequest().setFilterRect(rect)):
                    if not f.hasGeometry():
                        continue
                    d = f.geometry().distance(pg)
                    if d <= r and (best is None or d < best[0]):
                        best = (d, lyr, f.id(), p)
            except Exception as _exc:
                logging.getLogger(__name__).debug("%s", _exc)
                continue
        if best is None:
            self.nothing.emit()
            return
        self.picked.emit(best[1], int(best[2]), best[3])


@guard_tool
class TwoPointTool(QgsMapTool):
    """Click two points (snapping honoured): emits both points in the map CRS."""
    drawn = pyqtSignal(object, object)
    moving = pyqtSignal(object, object)     # first point, point under the mouse (while waiting for the second click)
    cancelled = pyqtSignal()

    def __init__(self, canvas):
        super().__init__(canvas)
        self.canvas_ = canvas
        self.setCursor(Qt.CursorShape.CrossCursor)
        self._first = None
        self._os = OSnapper(canvas)
        self._rb = TrackedBand(canvas, GEOM_LINE)
        self._rb.setColor(QColor(255, 140, 0))
        self._rb.setWidth(3)
        self.box = None                          # the on-map typing box of the owner (distances after A and B)

    def _pt(self, e):
        return self._os.point(e, ref=self._first, ortho_from=self._first)

    def canvasReleaseEvent(self, e):
        if e.button() == Qt.MouseButton.RightButton:
            had = self._first is not None
            self._reset()
            if had:
                self.cancelled.emit()
            return
        if e.button() != Qt.MouseButton.LeftButton:
            return
        p = self._pt(e)
        if self._first is None:
            self._first = p
            self._draw(p)
        else:
            a, self._first = self._first, None
            self._reset()
            self.drawn.emit(a, p)

    def canvasMoveEvent(self, e):
        p = self._pt(e)
        if self._first is not None:
            self._draw(p)
            self.moving.emit(self._first, p)

    def _draw(self, p):
        self._rb.reset(GEOM_LINE)
        self._rb.addPoint(self._first, False)
        self._rb.addPoint(p, True)          # the last call must update, or nothing is shown

    def keyPressEvent(self, ev):
        if forward_key_to_box(self.box, ev):
            return
        if ev.key() == Qt.Key.Key_Escape:
            had = self._first is not None
            self._reset()
            if had:
                self.cancelled.emit()
            ev.accept()

    def _reset(self):
        self._first = None
        self._rb.reset(GEOM_LINE)

    def deactivate(self):
        self._reset()
        self._os.hide()
        super().deactivate()

    def cleanup(self):
        self._reset()
        try:
            self.canvas_.scene().removeItem(self._rb)
        except Exception as _exc:
            logging.getLogger(__name__).debug("%s", _exc)


@guard_tool
class FeaturePickTool(QgsMapTool):
    """Click a feature of ANY geometry type (point, line, polygon) of one layer: emits
    (feature id, ctrl held).  Clicking empty ground emits nothing() ."""
    picked = pyqtSignal(int, bool)
    nothing = pyqtSignal()

    def __init__(self, canvas, layer):
        super().__init__(canvas)
        self.canvas_ = canvas
        self.layer = layer
        self.setCursor(Qt.CursorShape.CrossCursor)
        self._snap = QgsSnapIndicator(canvas) if QgsSnapIndicator is not None else None

    def canvasMoveEvent(self, e):
        _show_match(self._snap, e)

    def deactivate(self):
        _clear_match(self._snap)
        super().deactivate()

    def canvasReleaseEvent(self, e):
        if e.button() != Qt.MouseButton.LeftButton:
            return
        mp = e.mapPoint()
        try:                                     # snapped to a feature of this layer: that feature is the one clicked
            m = e.mapPointMatch()
            if m.isValid() and m.layer() is self.layer and m.featureId() is not None:
                ctrl = bool(e.modifiers() & Qt.KeyboardModifier.ControlModifier)
                self.picked.emit(int(m.featureId()), ctrl)
                return
        except Exception as _exc:
            logging.getLogger(__name__).debug("%s", _exc)
        step = self.canvas_.mapUnitsPerPixel() * PICK_PX
        try:
            xf = QgsCoordinateTransform(self.canvas_.mapSettings().destinationCrs(), self.layer.crs(),
                                        QgsProject.instance())
            p = xf.transform(mp)
            r = max(p.distance(xf.transform(QgsPointXY(mp.x() + step, mp.y()))), 1e-12)
            rect = QgsRectangle(p.x() - r, p.y() - r, p.x() + r, p.y() + r)
            pg = QgsGeometry.fromPointXY(p)
            best = None
            for f in self.layer.getFeatures(QgsFeatureRequest().setFilterRect(rect)):
                if not f.hasGeometry():
                    continue
                g = f.geometry()
                d = 0.0 if (QgsWkbTypes.geometryType(g.wkbType()) == GEOM_POLYGON and g.contains(pg)) else g.distance(pg)
                if d <= r and (best is None or d < best[0]):
                    best = (d, f.id())
        except Exception:
            best = None
        if best is None:
            self.nothing.emit()
            return
        try:
            ctrl = bool(e.modifiers() & Qt.KeyboardModifier.ControlModifier)
        except Exception:
            ctrl = False
        self.picked.emit(int(best[1]), ctrl)



@guard_tool
class CadTool(QgsMapTool):
    """AutoCAD-style point entry: click, click, click ...

    Every click is snapped (end / mid / cross / nearest / perpendicular / centre) and Ortho can lock the direction.
      clicked(point)  - a left click (snapped point, map CRS)
      moving(point)   - the mouse moved (snapped point): used for the live preview
      finished()      - right-click or Enter
      undone()        - Backspace (take the last point back)
      cancelled()     - Esc
    The owner keeps `last` (previous clicked point) and `own` (segments already drawn) up to date."""
    clicked = pyqtSignal(object)
    moving = pyqtSignal(object)
    finished = pyqtSignal()
    undone = pyqtSignal()
    cancelled = pyqtSignal()

    def __init__(self, canvas):
        super().__init__(canvas)
        self.setCursor(Qt.CursorShape.CrossCursor)
        self._os = OSnapper(canvas)
        self.last = None                         # previous point: Perpendicular snap + Ortho are measured from it
        self.own = []                            # [((x, y), (x, y)), ...] sides already drawn (snappable too)
        self.box = None                          # the on-map typing box (OnScreenBox) of the owner, if any
        self._press_px = None
        self._press_pt = None

    def _pt(self, e):
        return self._os.point(e, ref=self.last, extra_segments=self.own, ortho_from=self.last)

    def canvasPressEvent(self, e):
        if e.button() == Qt.MouseButton.LeftButton:
            self._press_px = e.pos()
            self._press_pt = self._pt(e)

    def canvasMoveEvent(self, e):
        pt = self._pt(e)
        # If user is dragging from _press_pt before first click, emit _press_pt once so live preview starts
        if self._press_px is not None and self.last is None and (e.pos() - self._press_px).manhattanLength() >= 8:
            p0, self._press_px, self._press_pt = self._press_pt, None, None
            self.clicked.emit(p0)
        self.moving.emit(pt)

    def canvasReleaseEvent(self, e):
        if e.button() == Qt.MouseButton.RightButton:
            self._press_px = self._press_pt = None
            self.finished.emit()
        elif e.button() == Qt.MouseButton.LeftButton:
            dragged = (self._press_px is not None and (e.pos() - self._press_px).manhattanLength() >= 8)
            p0 = self._press_pt
            self._press_px = self._press_pt = None
            if dragged and p0 is not None and self.last is None:
                self.clicked.emit(p0)
            self.clicked.emit(self._pt(e))

    def keyPressEvent(self, ev):
        k = ev.key()
        if forward_key_to_box(self.box, ev):                          # digits, Backspace, Enter, Esc -> the box
            return
        if k == Qt.Key.Key_Escape:
            self.cancelled.emit()
        elif k in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            self.finished.emit()
        elif k == Qt.Key.Key_Backspace:
            self.undone.emit()
        else:
            return
        ev.accept()

    def deactivate(self):
        self._os.hide()
        super().deactivate()
