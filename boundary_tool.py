# -*- coding: utf-8 -*-
"""Map tool 'Click polygon': with a polygon layer active, one click inside a closed line boundary adds that whole
area as a polygon - no need to trace the corners.  The boundary LINE layer is chosen once (kept in the project).

Modes (arrow menu of the button; the first one is the default)
  One click = one polygon      left click adds the highlighted area
  Box = all areas inside       drag a box: every closed area whose inside point is in the box is added at once
                               (a plain click still adds the single area under the cursor)
A new polygon shares vertices with the polygons next to it (no mismatched / missing nodes); the neighbours only get
extra vertices, they are never moved.  One undoable edit per click or box (Ctrl+Z).
  right click / Esc   leave the tool (Esc while dragging a box cancels the box)
"""
import logging
import time

from qgis.PyQt.QtCore import Qt, pyqtSignal
from qgis.PyQt.QtGui import QColor, QCursor
from qgis.PyQt.QtWidgets import QMessageBox
from qgis.core import (QgsCoordinateTransform, QgsFeatureRequest, QgsGeometry, QgsPointXY, QgsProject, QgsRectangle,
                       QgsVectorLayer, QgsVectorLayerUtils, QgsWkbTypes)
from qgis.gui import QgsMapTool

from .safety import guard_tool
from . import boundary_fill as bf
from . import vertex_share
from .canvas_items import TrackedBand
from .edit_session import CRITICAL, INFO, SUCCESS, WARNING, EditSession
from .splitter_core import GEOM_POLYGON
from .ui_kit import busy_cursor

TITLE = "Bhoomi Mitra"
MOVE_GAP = 0.04                                   # seconds between hover look-ups
DRAG_PX = 5                                       # a press-release closer than this is a click, not a box
ASK_ABOVE = 100                                   # ask before adding more polygons than this at once


def _polys_of(g):
    """QgsGeometry polygon -> [polygon [ring [(x, y)]]]"""
    mp = g.asMultiPolygon() if g.isMultipart() else [g.asPolygon()]
    return [[[(p.x(), p.y()) for p in ring] for ring in poly] for poly in mp]


def _geom_of(polys, multi):
    xy = [[[QgsPointXY(x, y) for x, y in ring] for ring in poly] for poly in polys]
    return QgsGeometry.fromMultiPolygonXY(xy) if multi else QgsGeometry.fromPolygonXY(xy[0])


@guard_tool
class BoundaryClickTool(QgsMapTool):
    leave = pyqtSignal()                          # the user finished (right click / Esc)

    def __init__(self, iface):
        super().__init__(iface.mapCanvas())
        self.iface = iface
        self._faces = bf.BoundaryFaces()
        self._band = None                         # preview bands live only while the tool is active
        self._box = None
        self._p0 = None                           # box start (map CRS) while the button is down
        self._px0 = None
        self._dragging = False
        self._last = 0.0
        self.setCursor(QCursor(Qt.CursorShape.CrossCursor))

    # ---- helpers ----------------------------------------------------------------------------
    def _msg(self, text, level=INFO, duration=6):
        self.iface.messageBar().pushMessage(TITLE, text, level=level, duration=duration)

    def _target(self):
        """The active layer, if it is a polygon layer (else None)."""
        lyr = self.iface.activeLayer()
        if isinstance(lyr, QgsVectorLayer) and QgsWkbTypes.geometryType(lyr.wkbType()) == GEOM_POLYGON:
            return lyr
        return None

    def _lines(self):
        lyr = bf.get_layer()
        if lyr is None:
            lyr = bf.pick_layer(self.iface.mainWindow())
            if lyr is None:
                self._msg("No line layer found. Add the boundary LINE layer to the project first.", WARNING)
        return lyr

    def _ensure(self, line_layer, target):
        """Make sure the closed areas are ready for this line layer + polygon layer CRS."""
        if not self._faces.ready_for(line_layer, target.crs()):
            try:
                with busy_cursor():
                    self._faces.build(line_layer, target.crs())
            except Exception as ex:                      # never let a bad line geometry break the map canvas
                self._faces.mark_empty()
                self._msg("Could not find the closed areas of “%s”: %s" % (line_layer.name(), ex), CRITICAL, 10)
        return self._faces.count > 0

    def _xform(self, target):
        canvas_crs = self.canvas().mapSettings().destinationCrs()
        if canvas_crs == target.crs():
            return None
        return QgsCoordinateTransform(canvas_crs, target.crs(), QgsProject.instance())

    def _to_layer_crs(self, map_pt, target):
        xf = self._xform(target)
        return map_pt if xf is None else xf.transform(map_pt)

    def _make_bands(self):
        canvas = self.canvas()
        self._band = TrackedBand(canvas, GEOM_POLYGON)
        self._band.setColor(QColor(239, 108, 0, 220))
        try:
            self._band.setFillColor(QColor(255, 152, 0, 80))
        except Exception as _exc:
            logging.getLogger(__name__).debug("%s", _exc)
        self._band.setWidth(2)
        self._box = TrackedBand(canvas, GEOM_POLYGON)
        self._box.setColor(QColor(21, 101, 192, 230))
        try:
            self._box.setFillColor(QColor(21, 101, 192, 40))
        except Exception as _exc:
            logging.getLogger(__name__).debug("%s", _exc)
        self._box.setWidth(2)

    def _drop_bands(self):
        """Take the preview items off the map for good (a fresh pair is made on the next activation)."""
        for name in ("_band", "_box"):
            b = getattr(self, name, None)
            setattr(self, name, None)
            if b is None:
                continue
            try:
                b.reset(GEOM_POLYGON)
                sc = b.scene()
                if sc is not None:
                    sc.removeItem(b)
            except Exception as _exc:
                logging.getLogger(__name__).debug("%s", _exc)

    def _clear_band(self):
        if self._band is not None:
            self._band.reset(GEOM_POLYGON)

    def _clear_box(self):
        if self._box is not None:
            self._box.reset(GEOM_POLYGON)
        self._p0 = self._px0 = None
        self._dragging = False

    def _show_face(self, face, target):
        if self._band is None:
            return
        try:
            self._band.setToGeometry(face, target)               # drawn in the layer's CRS -> canvas CRS
            return
        except Exception as _exc:
            logging.getLogger(__name__).debug("%s", _exc)
        try:                                                     # fallback: outer ring only, own transform
            g = QgsGeometry(face)
            xf = QgsCoordinateTransform(target.crs(), self.canvas().mapSettings().destinationCrs(),
                                        QgsProject.instance())
            g.transform(xf)
            self._band.reset(GEOM_POLYGON)
            ring = g.asPolygon()[0] if not g.isMultipart() else g.asMultiPolygon()[0][0]
            for n, p in enumerate(ring):
                self._band.addPoint(p, n == len(ring) - 1)
        except Exception:
            self._clear_band()

    def _show_box(self, a, b):
        if self._box is None:
            return
        self._box.reset(GEOM_POLYGON)
        pts = (QgsPointXY(a.x(), a.y()), QgsPointXY(b.x(), a.y()), QgsPointXY(b.x(), b.y()), QgsPointXY(a.x(), b.y()))
        for n, p in enumerate(pts):
            self._box.addPoint(p, n == 3)

    # ---- tool events ------------------------------------------------------------------------
    def activate(self):
        super().activate()
        self._drop_bands()
        self._make_bands()
        try:
            target, lines = self._target(), bf.get_layer()
            if target is not None and lines is not None:
                self._ensure(lines, target)
        except Exception as _exc:
            logging.getLogger(__name__).debug("%s", _exc)

    def deactivate(self):
        self._clear_box()
        self._drop_bands()
        self._faces.release()
        super().deactivate()

    def canvasPressEvent(self, e):
        try:
            self._canvasPressEvent(e)
        except Exception:
            self._clear_box()
            self._report()

    def _canvasPressEvent(self, e):
        if e.button() == Qt.MouseButton.LeftButton and bf.get_mode() == "box":
            self._p0 = e.mapPoint()
            self._px0 = e.pos()
            self._dragging = False

    def canvasMoveEvent(self, e):
        try:
            self._canvasMoveEvent(e)
        except Exception:
            self._clear_box()
            self._report()

    def _canvasMoveEvent(self, e):
        if self._p0 is not None:                                  # box mode, button held down
            if not self._dragging and (e.pos() - self._px0).manhattanLength() >= DRAG_PX:
                self._dragging = True
                self._clear_band()
            if self._dragging:
                self._show_box(self._p0, e.mapPoint())
            return
        now = time.monotonic()
        if now - self._last < MOVE_GAP:
            return
        self._last = now
        target, lines = self._target(), bf.get_layer()
        if target is None or lines is None or not self._ensure(lines, target):
            self._clear_band()
            return
        face = self._faces.face_at(self._to_layer_crs(e.mapPoint(), target))
        if face is None:
            self._clear_band()
        else:
            self._show_face(face, target)

    def canvasReleaseEvent(self, e):
        try:
            self._canvasReleaseEvent(e)
        except Exception:
            self._clear_box()
            self._report()

    def _canvasReleaseEvent(self, e):
        if e.button() == Qt.MouseButton.RightButton:
            self._clear_band()
            self._clear_box()
            self.leave.emit()
            return
        if e.button() != Qt.MouseButton.LeftButton:
            return
        was_box = self._dragging and self._p0 is not None
        p0 = self._p0
        self._clear_box()
        target = self._target()
        if target is None:
            self._msg("Select the POLYGON layer in the Layers panel, then click again.", WARNING)
            return
        lines = self._lines()
        if lines is None:
            return
        if not self._ensure(lines, target):
            self._msg("“%s” has no lines to form areas from." % lines.name(), WARNING)
            return
        if was_box:
            self._add_box(target, p0, e.mapPoint())
            return
        face = self._faces.face_at(self._to_layer_crs(e.mapPoint(), target))
        if face is None:
            self._msg("No closed boundary around this point. Click inside a closed area - if it looks closed, a gap "
                      "bigger than %.1f cm may be leaving it open (menu arrow > Gap to close)." % (bf.gap_metres() * 100.0),
                      WARNING, 8)
            return
        self._add_many(target, [bf.flat_polygon(face)])

    def _report(self):
        """An unexpected error inside a mouse event: log it, tell the user once, keep QGIS running."""
        import traceback
        from qgis.core import QgsMessageLog
        QgsMessageLog.logMessage("Click polygon: %s" % traceback.format_exc(), TITLE)
        now = time.monotonic()
        if now - getattr(self, "_reported", 0.0) > 10:
            self._reported = now
            self._msg("Click polygon met an unexpected problem (details in the Log Messages panel, tab "
                      "“Bhoomi Mitra”). Nothing was damaged; press Ctrl+Z if a polygon looks wrong.", CRITICAL, 8)

    def keyPressEvent(self, e):
        if e.key() == Qt.Key.Key_Escape:
            if self._p0 is not None:
                self._clear_box()                                 # cancels only the box
            else:
                self._clear_band()
                self.leave.emit()
            e.accept()
        else:
            super().keyPressEvent(e)

    # ---- box mode ---------------------------------------------------------------------------
    def _add_box(self, target, a, b):
        rect = QgsRectangle(a, b)
        xf = self._xform(target)
        if xf is not None:
            rect = xf.transformBoundingBox(rect)
        faces = self._faces.faces_in_rect(rect)
        if not faces:
            self._msg("No closed area inside the box.", WARNING)
            return
        if len(faces) > ASK_ABOVE:
            ans = QMessageBox.question(self.iface.mainWindow(), TITLE,
                                       "Add %d polygons to “%s”?" % (len(faces), target.name()))
            if ans != QMessageBox.StandardButton.Yes:
                return
        self._add_many(target, [bf.flat_polygon(f) for f in faces])

    # ---- writing the polygons ---------------------------------------------------------------
    @staticmethod
    def _same_exists(layer, g):
        """True if the layer already holds (almost) exactly this area."""
        area = g.area()
        for f in layer.getFeatures(QgsFeatureRequest().setFilterRect(g.boundingBox())):
            eg = f.geometry()
            if eg is None or eg.isNull():
                continue
            if eg.area() > area * 1.02 or eg.area() < area * 0.98:
                continue
            try:
                inter = eg.intersection(g)
            except Exception as _exc:
                logging.getLogger(__name__).debug("%s", _exc)
                continue
            if inter is not None and not inter.isNull() and inter.area() >= area * 0.98:
                return True
        return False

    @staticmethod
    def _fit_layer(layer, g):
        """Match the layer's geometry type: multi-part, Z."""
        g = QgsGeometry(g)
        wkb = layer.wkbType()
        if QgsWkbTypes.isMultiType(wkb) and not g.isMultipart():
            g.convertToMultiType()
        if QgsWkbTypes.hasZ(wkb):
            try:
                g.get().addZValue(0.0)
            except Exception as _exc:
                logging.getLogger(__name__).debug("%s", _exc)
        return g

    @staticmethod
    def _prepare(layer, g):
        """(final new geometry, {neighbour id: new geometry}) - the new polygon and its neighbours share vertices."""
        tol = max(bf.gap_in_crs_units(layer.crs()), 1e-9)
        new_polys = _polys_of(g)
        box = QgsRectangle(g.boundingBox())
        box.grow(tol * 2)
        nbs, multi = {}, {}
        for f in layer.getFeatures(QgsFeatureRequest().setFilterRect(box)):
            eg = f.geometry()
            if eg is None or eg.isNull() or eg.isEmpty():
                continue
            if eg.distance(g) > tol:
                continue                                          # not adjacent
            try:
                nbs[f.id()] = _polys_of(eg)
                multi[f.id()] = eg.isMultipart()
            except Exception as _exc:
                logging.getLogger(__name__).debug("%s", _exc)
                continue
        changed = vertex_share.share_vertices(new_polys, nbs, tol) if nbs else set()
        final = _geom_of(new_polys, False)
        updates = {fid: _geom_of(nbs[fid], multi[fid]) for fid in changed}
        return final, updates

    def _add_many(self, layer, geoms):
        """Add the polygons (one undoable edit), each sharing vertices with its neighbours."""
        sess = EditSession(layer, "Bhoomi Mitra – click polygon")
        if not sess.begin():
            self._msg("Could not switch “%s” to edit mode." % layer.name(), CRITICAL)
            return
        added, skipped, touched, ids, ok = 0, 0, set(), [], True
        for g in geoms:
            if self._same_exists(layer, g):
                skipped += 1
                continue
            try:
                final, updates = self._prepare(layer, g)
            except Exception:
                final, updates = g, {}
            feat = QgsVectorLayerUtils.createFeature(layer, self._fit_layer(layer, final))   # defaults / counters
            if not layer.addFeature(feat):
                ok = False
                break
            ids.append(feat.id())
            added += 1
            for fid, ng in updates.items():
                if layer.changeGeometry(fid, self._fit_layer(layer, ng)):
                    touched.add(fid)
                else:
                    ok = False
        if not ok or added == 0:
            sess.end(False)
            self._msg("Could not add the polygon(s) to “%s”." % layer.name() if not ok else
                      "This area is already a polygon in “%s” - not added twice." % layer.name(),
                      CRITICAL if not ok else WARNING)
            return
        sess.end(True)
        try:                                                      # the Attribute input panel shows the new one
            layer.selectByIds(ids)
        except Exception as _exc:
            logging.getLogger(__name__).debug("%s", _exc)
        text = "%d polygon%s added to “%s”" % (added, "" if added == 1 else "s", layer.name())
        if skipped:
            text += ", %d already existed" % skipped
        if touched:
            text += "; vertices shared with %d neighbouring polygon%s" % (len(touched), "" if len(touched) == 1 else "s")
        self._msg(text + ". Ctrl+Z undoes; save the layer edits when done.", SUCCESS, 5)
        self.canvas().refresh()
