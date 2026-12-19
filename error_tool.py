# -*- coding: utf-8 -*-
"""Manual adjustment: drag a node of a polygon; nodes shared with neighbours move together
and can snap to other nodes.  The result is previewed while dragging and handed to the dialog."""
import logging
import math

from qgis.PyQt.QtCore import Qt, pyqtSignal
from qgis.PyQt.QtGui import QColor
from qgis.core import (QgsCoordinateTransform, QgsFeatureRequest, QgsGeometry, QgsPointXY,
                       QgsProject, QgsRectangle)
from qgis.gui import QgsMapTool, QgsRubberBand, QgsVertexMarker
from .safety import guard_tool
from .canvas_items import TrackedBand, TrackedMarker

from . import errorscan as es
from .node_cleaner import build_geometry, polygons_xy
from .splitter_core import GEOM_POLYGON, _is_polygon

try:
    _ICON_CIRCLE = QgsVertexMarker.ICON_CIRCLE
    _ICON_BOX = QgsVertexMarker.ICON_BOX
except AttributeError:
    _ICON_CIRCLE = QgsVertexMarker.IconType.ICON_CIRCLE
    _ICON_BOX = QgsVertexMarker.IconType.ICON_BOX


@guard_tool
class NodeMoveTool(QgsMapTool):
    commitRequested = pyqtSignal(object, str)      # {fid: QgsGeometry}, description
    hint = pyqtSignal(str)

    PICK_PX = 12

    def __init__(self, canvas, layer, scale):
        super().__init__(canvas)
        self.canvas_ = canvas
        self.layer = layer
        self.scale = scale                 # metres per layer unit
        self.snap_on = True
        self.join_shared = True            # nodes at the same place on several polygons move together
        self._group = []                   # [(fid, (x, y))] nodes being dragged
        self._target = None
        self._new = {}
        self._ok = True
        self._xf_in = QgsCoordinateTransform(canvas.mapSettings().destinationCrs(), layer.crs(),
                                             QgsProject.instance())
        self._xf_out = QgsCoordinateTransform(layer.crs(), canvas.mapSettings().destinationCrs(),
                                              QgsProject.instance())
        self._hover = TrackedMarker(canvas)
        self._hover.setIconType(_ICON_CIRCLE)
        self._hover.setIconSize(14)
        self._hover.setPenWidth(2)
        self._hover.setColor(QColor(220, 40, 40))
        self._hover.hide()
        self._snapmk = TrackedMarker(canvas)
        self._snapmk.setIconType(_ICON_BOX)
        self._snapmk.setIconSize(14)
        self._snapmk.setPenWidth(2)
        self._snapmk.setColor(QColor(30, 150, 60))
        self._snapmk.hide()
        self._rb = TrackedBand(canvas, GEOM_POLYGON)
        self._rb.setFillColor(QColor(89, 161, 79, 80))
        self._rb.setStrokeColor(QColor(30, 110, 40))
        self._rb.setWidth(2)

    # ---- helpers -----------------------------------------------------------
    def _layer_pt(self, e):
        return self._xf_in.transform(e.mapPoint())

    def _radius(self, e):
        """Pick radius in layer units."""
        mp = e.mapPoint()
        d = self.canvas_.mapUnitsPerPixel() * self.PICK_PX
        a = self._xf_in.transform(mp)
        b = self._xf_in.transform(QgsPointXY(mp.x() + d, mp.y()))
        return max(a.distance(b), 1e-12)

    def _features_near(self, p, r):
        rect = QgsRectangle(p.x() - r, p.y() - r, p.x() + r, p.y() + r)
        out = {}
        for f in self.layer.getFeatures(QgsFeatureRequest().setFilterRect(rect)):
            if f.hasGeometry() and _is_polygon(f.geometry()):
                out[f.id()] = f.geometry()
        return out

    def _nearest_node(self, p, r, skip=()):
        best = None
        for fid, g in self._features_near(p, r).items():
            for rings in polygons_xy(g):
                for ring in rings:
                    for q in ring:
                        d = math.hypot(q[0] - p.x(), q[1] - p.y())
                        if d <= r and (best is None or d < best[0]) and (fid, q) not in skip:
                            best = (d, fid, q)
        return best

    def _map_pt(self, q):
        return self._xf_out.transform(QgsPointXY(q[0], q[1]))

    # ---- events ----------------------------------------------------------------
    def canvasPressEvent(self, e):
        if e.button() == Qt.MouseButton.RightButton:
            self._cancel()
            return
        if e.button() != Qt.MouseButton.LeftButton:
            return
        p = self._layer_pt(e)
        r = self._radius(e)
        hit = self._nearest_node(p, r)
        if hit is None:
            self.hint.emit("No node here \u2013 press closer to a node of a polygon.")
            return
        _d, fid0, q0 = hit
        group = [(fid0, q0)]
        if self.join_shared:
            eps = 5e-5 / self.scale if self.scale > 0 else 1e-9
            for fid, g in self._features_near(QgsPointXY(q0[0], q0[1]), eps * 2).items():
                for rings in polygons_xy(g):
                    for ring in rings:
                        for q in ring:
                            if math.hypot(q[0] - q0[0], q[1] - q0[1]) <= eps and (fid, q) not in group:
                                group.append((fid, q))
        self._group = group
        self._target = q0
        self._hover.hide()
        self._update_ghost(q0)

    def canvasMoveEvent(self, e):
        p = self._layer_pt(e)
        r = self._radius(e)
        if not self._group:
            hit = self._nearest_node(p, r)
            if hit is None:
                self._hover.hide()
            else:
                self._hover.setCenter(self._map_pt(hit[2]))
                self._hover.show()
            return
        target = (p.x(), p.y())
        self._snapmk.hide()
        alt = bool(e.modifiers() & Qt.KeyboardModifier.AltModifier)
        if self.snap_on and not alt:
            hit = self._nearest_node(p, r, skip=set(self._group))
            if hit is not None:
                target = hit[2]
                self._snapmk.setCenter(self._map_pt(target))
                self._snapmk.show()
        self._target = target
        self._update_ghost(target)

    def canvasReleaseEvent(self, e):
        if e.button() != Qt.MouseButton.LeftButton or not self._group:
            return
        changes, ok, target, group = self._new, self._ok, self._target, self._group
        self._reset_drag()
        if not changes:
            return
        if not ok:
            self.hint.emit("That position would make a polygon invalid \u2013 move was not applied.")
            return
        self.commitRequested.emit(changes, "Moved node to %.4f, %.4f" % (target[0], target[1]))

    def keyPressEvent(self, ev):
        if ev.key() == Qt.Key.Key_Escape:
            self._cancel()
            ev.accept()

    # ---- ghost -----------------------------------------------------------------
    def _update_ghost(self, target):
        by_fid = {}
        for fid, q in self._group:
            by_fid.setdefault(fid, {})[q] = target
        new, geoms, ok = {}, [], True
        for fid, mapping in by_fid.items():
            f = self.layer.getFeature(fid)
            orig = f.geometry()
            polys = es.move_vertices(polygons_xy(orig), mapping)
            if polys is None:
                ok = False
                continue
            g = build_geometry(polys, orig.isMultipart())
            if not g.isGeosValid() and orig.isGeosValid():
                ok = False
            new[fid] = g
            geoms.append(g)
        self._new, self._ok = new, ok
        self._rb.setFillColor(QColor(89, 161, 79, 80) if ok else QColor(220, 40, 40, 90))
        if geoms:
            self._rb.setToGeometry(QgsGeometry.collectGeometry(geoms), self.layer)
        self.hint.emit("Release to place the node (Alt = no snapping, Esc / right-click = cancel)."
                       if ok else "Invalid shape \u2013 move the node somewhere else.")

    def _reset_drag(self):
        self._group = []
        self._target = None
        self._new = {}
        self._rb.reset(GEOM_POLYGON)
        self._snapmk.hide()

    def _cancel(self):
        self._reset_drag()
        self._hover.hide()

    def deactivate(self):
        self._cancel()
        super().deactivate()

    def cleanup(self):
        self._cancel()
        for item in (self._hover, self._snapmk, self._rb):
            try:
                self.canvas_.scene().removeItem(item)
            except Exception as _exc:
                logging.getLogger(__name__).debug("%s", _exc)
