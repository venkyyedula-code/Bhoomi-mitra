# -*- coding: utf-8 -*-
"""Direct, dialog-free on-screen CAD digitizing for Point, Line, Circle, Shape, and Triangle.

Every tool activates directly on the map canvas with `OnScreenBox` next to the cursor:
  * `Enter` locks typed distances / radius / dimensions.
  * Clicking on the map snaps via OSnap + Ortho.
  * Features are written straight into the active layer (line -> line, polygon -> polygon, point -> point),
    falling back to a temporary layer only when no matching layer is active.
"""
import logging
import math
import traceback

from qgis.PyQt.QtCore import QObject, Qt, QTimer
from qgis.PyQt.QtWidgets import QLabel
from qgis.PyQt.QtGui import QColor
from qgis.core import (Qgis, QgsCoordinateReferenceSystem, QgsCoordinateTransform, QgsFeature, QgsGeometry, QgsMessageLog,
                       QgsPointXY, QgsProject, QgsVectorLayer, QgsWkbTypes)
from qgis.gui import QgsRubberBand

from . import digitize_calc as dc
from . import offsetcalc as oc
from . import unit_pref
from .canvas_items import TrackedBand, TrackedMarker
from .digitize_tools import CadTool
from .edit_session import CRITICAL, EditSession, INFO, SUCCESS, WARNING
from .onscreen_input import OnScreenBox
from .splitter_core import GEOM_LINE, GEOM_POINT, GEOM_POLYGON
from .survey_common import BLUE, MK_CIRCLE, MK_X, ORANGE, RED, TAG_KEY, fmt_area, fmt_len, make_frame, xform

TITLE = "Bhoomi Mitra"
FIELDS = "kind:string(20)&field=detail:string(120)"
GEOM_OF = {"point": GEOM_POINT, "line": GEOM_LINE, "polygon": GEOM_POLYGON}
URI_OF = {"point": "Point", "line": "LineString", "polygon": "Polygon"}


class OnScreenDigitizer(QObject):
    """Controller for direct on-map Point / Line / Circle / Shape / Triangle drawing (no dialog)."""

    def __init__(self, iface, parent=None):
        super().__init__(parent)
        self.iface = iface
        self.canvas = iface.mapCanvas()
        self.mode = None            # "point" | "line" | "circle" | "shape" | "triangle"
        self.tool = None
        self.box = None
        self._hud = None
        self._bands = {}
        self._markers = []
        self._frame_crs = None
        self._origin = None         # QgsPointXY in map CRS
        self._pts = []              # QgsPointXY in map CRS
        self._hover = None          # QgsPointXY in map CRS
        self._guide = None          # {"r": m} or {"lw": (L_m, W_m)}
        self._tri_da = None         # metres
        self._tri_db = None         # metres
        self._mem_ids = {}
        self._mv_timer = QTimer(self)
        self._mv_timer.setSingleShot(True)
        self._mv_timer.setInterval(25)
        self._mv_timer.timeout.connect(self._refresh)

    # ------------------------------------------------------------------ lifecycle
    def start(self, mode):
        self.stop()
        self.mode = mode
        self.tool = CadTool(self.canvas)
        self.box = OnScreenBox(self.canvas)
        self._hud = QLabel(self.canvas)
        self._hud.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self._hud.setTextFormat(Qt.TextFormat.RichText)
        self._hud.setStyleSheet("background:#fffde7;color:#1b5e20;border:1px solid #ef6c00;"
                                "border-radius:4px;padding:3px 8px;font-weight:600;")
        self._hud.hide()
        self.tool.box = self.box
        self.tool.clicked.connect(self._clicked)
        self.tool.moving.connect(self._moving)
        self.tool.finished.connect(self._finished)
        self.tool.undone.connect(self._undo)
        self.tool.cancelled.connect(self._cancel)
        self.box.entered.connect(self._box_entered)
        self.box.finished.connect(self._finished)
        self.box.backed.connect(self._undo)
        self.box.cancelled.connect(self._cancel)
        try:
            self.canvas.mapToolSet.connect(self._on_map_tool_set)
            unit_pref.bus.changed.connect(self._on_env_changed)
            self.iface.currentLayerChanged.connect(self._on_env_changed)
        except Exception as _exc:
            logging.getLogger(__name__).debug("%s", _exc)
        self.canvas.setMapTool(self.tool)
        self._prompt_start()

    def stop(self):
        self._mv_timer.stop()
        for sig, fn in ((self.canvas.mapToolSet, self._on_map_tool_set),
                        (unit_pref.bus.changed, self._on_env_changed),
                        (self.iface.currentLayerChanged, self._on_env_changed)):
            try:
                sig.disconnect(fn)
            except Exception as _exc:
                logging.getLogger(__name__).debug("%s", _exc)
        if self._hud is not None:
            try:
                self._hud.hide()
                self._hud.deleteLater()
            except Exception as _exc:
                logging.getLogger(__name__).debug("%s", _exc)
            self._hud = None
        if self.box is not None:
            try:
                self.box.stop()
                self.box.deleteLater()
            except Exception as _exc:
                logging.getLogger(__name__).debug("%s", _exc)
            self.box = None
        if self.tool is not None:
            t, self.tool = self.tool, None
            try:
                if self.canvas.mapTool() is t:
                    self.canvas.unsetMapTool(t)
            except Exception as _exc:
                logging.getLogger(__name__).debug("%s", _exc)
            try:
                t.deleteLater()
            except Exception as _exc:
                logging.getLogger(__name__).debug("%s", _exc)
        self._reset_state()
        for b in self._bands.values():
            try:
                self.canvas.scene().removeItem(b)
            except Exception as _exc:
                logging.getLogger(__name__).debug("%s", _exc)
        self._bands = {}

    def _on_env_changed(self, *_):
        if self.tool is None:
            return
        if self.box is not None and self.box.isVisible() and self._pts:
            self._ask_box()
        self._refresh()

    def _on_map_tool_set(self, new_tool, *_):
        if self.tool is not None and new_tool is not self.tool:
            self.stop()

    def _reset_state(self):
        self._pts = []
        self._origin = None
        self._frame_crs = None
        self._hover = None
        self._guide = None
        self._tri_da = None
        self._tri_db = None
        if self.box is not None:
            self.box.stop()
        if self.tool is not None:
            self.tool.last = None
            self.tool.own = []
        self._clear_preview()

    # ------------------------------------------------------------------ unit & target layer
    def _unit(self):
        return unit_pref.get_unit()

    def _ulab(self):
        return oc.UNIT_LABEL[self._unit()]

    def _to_m(self, v):
        return oc.to_m(v, self._unit())

    def _active_kind(self):
        lyr = self.iface.activeLayer()
        if isinstance(lyr, QgsVectorLayer):
            g = QgsWkbTypes.geometryType(lyr.wkbType())
            if g == GEOM_POLYGON:
                return "polygon"
            if g == GEOM_LINE:
                return "line"
            if g == GEOM_POINT:
                return "point"
        return None

    def _target_kind(self):
        if self.mode == "point":
            return "point"
        if self.mode == "line":
            return "line"
        ak = self._active_kind()
        return ak if ak in ("line", "polygon") else "polygon"

    def _target_layer(self, kind):
        active = self.iface.activeLayer()
        if isinstance(active, QgsVectorLayer) and QgsWkbTypes.geometryType(active.wkbType()) == GEOM_OF[kind]:
            return active, False
        tag = "OnScreenDigitizer/%s" % kind
        lyr = QgsProject.instance().mapLayer(self._mem_ids.get(tag, ""))
        if lyr is None:
            for cand in QgsProject.instance().mapLayers().values():
                if isinstance(cand, QgsVectorLayer) and cand.customProperty(TAG_KEY) == tag:
                    lyr = cand
                    break
        if lyr is None:
            name = "Digitized %s" % ({"point": "points", "line": "lines", "polygon": "polygons"}[kind])
            lyr = QgsVectorLayer("%s?field=%s" % (URI_OF[kind], FIELDS), name, "memory")
            lyr.setCrs(self.canvas.mapSettings().destinationCrs())
            lyr.setCustomProperty(TAG_KEY, tag)
            QgsProject.instance().addMapLayer(lyr)
        self._mem_ids[tag] = lyr.id()
        return lyr, True

    def _msg(self, text, level=INFO, dur=6):
        try:
            self.iface.messageBar().pushMessage(TITLE, text, level=level, duration=dur)
        except Exception as _exc:
            logging.getLogger(__name__).debug("%s", _exc)

    # ------------------------------------------------------------------ coordinate frame & preview
    def _ensure_frame(self, pt):
        if self._frame_crs is None:
            self._origin = QgsPointXY(pt)
            self._frame_crs = make_frame(self.canvas.mapSettings().destinationCrs(), self._origin)

    def _fp(self, pt):
        q = xform(self.canvas.mapSettings().destinationCrs(), self._frame_crs).transform(QgsPointXY(pt))
        return (q.x(), q.y())

    def _mp(self, xy):
        return xform(self._frame_crs, self.canvas.mapSettings().destinationCrs()).transform(
            QgsPointXY(xy[0], xy[1]))

    def _band(self, name, color, width=2, geom_type=GEOM_LINE, dash=False):
        b = self._bands.get(name)
        try:
            detached = b is None or b.scene() is None
        except Exception:
            detached = True
        if detached:
            b = TrackedBand(self.canvas, geom_type)
            self._bands[name] = b
        b.setColor(color)
        b.setWidth(width)
        if geom_type == GEOM_POLYGON:
            c = QColor(color)
            c.setAlpha(45)
            b.setFillColor(c)
        try:
            b.setLineStyle(Qt.PenStyle.DashLine if dash else Qt.PenStyle.SolidLine)
        except Exception as _exc:
            logging.getLogger(__name__).debug("%s", _exc)
        b.show()
        return b

    def _draw_lines(self, name, lines, color, width=2, dash=False):
        b = self._band(name, color, width, GEOM_LINE, dash)
        b.reset(GEOM_LINE)
        lines = [ln for ln in lines if ln and len(ln) >= 2]
        if lines and self._frame_crs is not None:
            g = QgsGeometry.fromMultiPolylineXY([[QgsPointXY(x, y) for x, y in ln] for ln in lines])
            g.transform(xform(self._frame_crs, self.canvas.mapSettings().destinationCrs()))
            b.setToGeometry(g, None)

    def _draw_ring(self, name, ring, color, width=3):
        b = self._band(name, color, width, GEOM_POLYGON)
        b.reset(GEOM_POLYGON)
        if ring and len(ring) >= 3 and self._frame_crs is not None:
            g = QgsGeometry.fromPolygonXY([[QgsPointXY(x, y) for x, y in ring + [ring[0]]]])
            g.transform(xform(self._frame_crs, self.canvas.mapSettings().destinationCrs()))
            b.setToGeometry(g, None)

    def _add_marker(self, xy, icon, color, size=12):
        if self._frame_crs is None:
            return
        m = TrackedMarker(self.canvas)
        m.setIconType(icon)
        m.setIconSize(size)
        m.setPenWidth(3)
        m.setColor(color)
        m.setCenter(self._mp(xy))
        self._markers.append(m)

    def _set_live_readout(self, html):
        if self.box is not None and self.box.isVisible():
            self.box.set_live(html)
            if self._hud is not None:
                self._hud.hide()
        elif self._hud is not None:
            if html:
                self._hud.setText(html)
                self._hud.adjustSize()
                self._hud.move(max(8, (self.canvas.width() - self._hud.width()) // 2), 10)
                self._hud.show()
                self._hud.raise_()
            else:
                self._hud.hide()

    def _fmt_d(self, m):
        u = self._unit()
        v = oc.from_m(m, u)
        if u == oc.METRIC:
            return "%.2f m" % v
        return "%.2f %s (%.2f m)" % (v, oc.UNIT_LABEL[u], m)

    def _clear_preview(self):
        if self._hud is not None:
            self._hud.hide()
        for m in self._markers:
            try:
                self.canvas.scene().removeItem(m)
            except Exception as _exc:
                logging.getLogger(__name__).debug("%s", _exc)
        self._markers = []
        for name, b in self._bands.items():
            try:
                b.reset(GEOM_POLYGON if name.startswith("poly") else GEOM_LINE)
            except Exception as _exc:
                logging.getLogger(__name__).debug("%s", _exc)

    def _update_own(self):
        if self.tool is None or self._frame_crs is None:
            return
        fpts = [self._fp(p) for p in self._pts]
        self.tool.last = self._pts[-1] if self._pts else None
        self.tool.own = [(self._mp(a), self._mp(b)) for a, b in zip(fpts, fpts[1:])]

    # ------------------------------------------------------------------ prompts
    def _prompt_start(self):
        prompts = {
            "point": "Click on the map or type X, Y coordinates + Enter (Esc exits).",
            "line": "Click or drag the 1st point of the line (Esc exits).",
            "circle": "Click or drag from the centre of the circle (Esc exits).",
            "shape": "Click the 1st corner of the rectangle (Esc exits).",
            "triangle": "Click Corner A of the triangle (Esc exits).",
        }
        self._msg(prompts[self.mode], INFO, 8)
        if self.mode == "point" and self.box is not None:
            self.box.ask("X, Y coordinates", None, "Type X, Y + Enter, or click on the map")

    def _ask_box(self):
        if self.box is None or not self._pts:
            return
        u = self._ulab()
        anchor = self._pts[-1]
        n = len(self._pts)
        if self.mode == "point":
            self.box.ask("X, Y", None, "Type X, Y + Enter, or click on map")
        elif self.mode == "line":
            self.box.ask("Dist [Angle] (%s)" % u, anchor,
                         "Click/drag freely, or Dist + Enter to lock, or Dist Angle")
        elif self.mode == "circle":
            self.box.ask("Radius [Angle] (%s)" % u, anchor,
                         "Drag/click edge, or Radius + Enter (angle optional)")
        elif self.mode == "shape":
            self.box.ask("Length Width (%s)" % u, anchor, "e.g. 30 20 + Enter, or click corner")
        elif self.mode == "triangle":
            if n == 1:
                self.box.ask("Base A\u2192B (%s)" % u, anchor, "Enter locks base length, or click B")
            elif n == 2:
                if self._tri_da is None:
                    self.box.ask("From A (%s)" % u, anchor, "Enter locks distance from A, or click C")
                elif self._tri_db is None:
                    self.box.ask("From B (%s)" % u, anchor, "Enter locks distance from B")
                else:
                    self.box.stop()

    # ------------------------------------------------------------------ events
    def _guided_frame(self, h, ref):
        if self._guide is None:
            return None
        if "r" in self._guide:
            return dc.on_circle(ref, self._guide["r"], h)
        if "lw" in self._guide:
            return dc.corner_toward(ref, self._guide["lw"][0], self._guide["lw"][1], h)
        return None

    def _clicked(self, pt):
        pt = QgsPointXY(pt)
        self._ensure_frame(pt)

        # Triangle with both distances locked: click chooses top or bottom side
        if self.mode == "triangle" and len(self._pts) == 2 and self._tri_da is not None and self._tri_db is not None:
            a, b = self._fp(self._pts[0]), self._fp(self._pts[1])
            side = dc.triangle_side_name(a, b, self._fp(pt))
            if side is None:
                self._msg("Click clearly on one side of the base line A\u2013B.", WARNING, 4)
                return
            c, err = dc.triangle_apex(a, b, self._tri_da, self._tri_db, side)
            if c is None:
                self._msg(err.capitalize(), WARNING, 5)
                return
            self._commit_ring([a, b, c], "triangle (%.3f, %.3f, %.3f m)" % (
                math.hypot(b[0] - a[0], b[1] - a[1]), self._tri_da, self._tri_db))
            self._reset_state()
            self._prompt_start()
            return

        # Apply active distance / LxW lock if present
        if self._guide is not None and self._pts:
            g = self._guided_frame(self._fp(pt), self._fp(self._pts[-1]))
            if g is None:
                self._msg("Move the mouse away from the start point to pick the direction.", WARNING, 4)
                return
            pt = self._mp(g)
            self._guide = None

        self._pts.append(pt)
        self._update_own()

        if self.mode == "point":
            self._commit_point(pt)
            self._ask_box()
            self._refresh()
            return

        if self.mode == "circle" and len(self._pts) >= 2:
            a, b = self._fp(self._pts[0]), self._fp(self._pts[1])
            r = math.hypot(b[0] - a[0], b[1] - a[1])
            if r <= 0:
                self._pts.pop()
                self._msg("Radius cannot be zero.", WARNING, 4)
                return
            ring = dc.circle_ring(a, r, 1440)
            self._commit_ring(ring, "circle, radius %.3f m" % r)
            self._reset_state()
            self._prompt_start()
            return

        if self.mode == "shape" and len(self._pts) >= 2:
            a, b = self._fp(self._pts[0]), self._fp(self._pts[1])
            ring = dc.rect_corners(a, b)
            if dc.ring_area(ring) <= 0:
                self._pts.pop()
                self._msg("Rectangle has zero area.", WARNING, 4)
                return
            self._commit_ring(ring, "rectangle")
            self._reset_state()
            self._prompt_start()
            return

        if self.mode == "triangle" and len(self._pts) >= 3:
            a, b, c = self._fp(self._pts[0]), self._fp(self._pts[1]), self._fp(self._pts[2])
            if dc.ring_area([a, b, c]) <= 0:
                self._pts.pop()
                self._msg("The three corners are in one line.", WARNING, 4)
                return
            self._commit_ring([a, b, c], "triangle")
            self._reset_state()
            self._prompt_start()
            return

        self._ask_box()
        self._refresh()

    def _moving(self, pt):
        self._hover = QgsPointXY(pt)
        if self.box is not None and self.box.isVisible():
            self.box.avoid_cursor()
        if self._pts and not self._mv_timer.isActive():
            self._mv_timer.start()

    def _box_entered(self, text):
        vals = dc.parse_values(text)
        if not vals:
            self._msg("Type a number (e.g. 25) or two numbers (e.g. X, Y or 25 90).", WARNING, 4)
            return

        if self.mode == "point":
            if len(vals) < 2:
                self._msg("Type both X and Y coordinates (e.g. 425120, 1742350).", WARNING, 4)
                return
            raw_p = QgsPointXY(vals[0], vals[1])
            dest_crs = self.canvas.mapSettings().destinationCrs()
            lyr, _is_new = self._target_layer("point")
            src_crs = lyr.crs() if lyr is not None else dest_crs
            if not dest_crs.isGeographic() and abs(vals[0]) <= 180.0 and abs(vals[1]) <= 90.0:
                src_crs = QgsCoordinateReferenceSystem("EPSG:4326")
            p = xform(src_crs, dest_crs).transform(raw_p) if src_crs != dest_crs else raw_p
            self._ensure_frame(p)
            self._pts.append(p)
            self._update_own()
            self._commit_point(p)
            self._ask_box()
            self._refresh()
            return

        if not self._pts:
            return

        if self.mode == "line":
            d = self._to_m(vals[0])
            if d <= 0:
                self._msg("Distance must be positive.", WARNING, 4)
                return
            if len(vals) >= 2:
                p = self._mp(dc.polar(self._fp(self._pts[-1]), d, vals[1]))
                self._pts.append(p)
                self._guide = None
                self._update_own()
                self._ask_box()
                self._refresh()
            else:
                self._guide = {"r": d}
                self.box.stop()
                self._msg("Distance locked (%s). Move mouse for direction and click." % fmt_len(d), INFO, 5)
                self._refresh()
            return

        if self.mode == "circle":
            r = self._to_m(vals[0])
            if r <= 0:
                self._msg("Radius must be positive.", WARNING, 4)
                return
            c = self._fp(self._pts[0])
            ring = dc.circle_ring(c, r, 1440)
            self._commit_ring(ring, "circle, radius %.3f m" % r)
            self._reset_state()
            self._prompt_start()
            return

        if self.mode == "shape":
            L = self._to_m(vals[0])
            W = self._to_m(vals[1] if len(vals) >= 2 else vals[0])
            if L <= 0 or W <= 0:
                self._msg("Length and width must be positive.", WARNING, 4)
                return
            self._guide = {"lw": (L, W)}
            self.box.stop()
            self._msg("Size locked (%s \u00d7 %s). Click on the side where the rectangle should lie."
                      % (fmt_len(L), fmt_len(W)), INFO, 5)
            self._refresh()
            return

        if self.mode == "triangle":
            if len(self._pts) == 1:
                d = self._to_m(vals[0])
                if d <= 0:
                    self._msg("Base length must be positive.", WARNING, 4)
                    return
                self._guide = {"r": d}
                self.box.stop()
                self._msg("Base locked (%s). Click direction for Corner B." % fmt_len(d), INFO, 5)
                self._refresh()
                return
            if len(self._pts) == 2:
                d = self._to_m(vals[0])
                if d <= 0:
                    self._msg("Distance must be positive.", WARNING, 4)
                    return
                if self._tri_da is None:
                    self._tri_da = d
                    self._ask_box()
                    self._refresh()
                    return
                if self._tri_db is None:
                    a, b = self._fp(self._pts[0]), self._fp(self._pts[1])
                    top, err = dc.triangle_apex(a, b, self._tri_da, d, "top")
                    if top is None:
                        self._msg(err.capitalize() + " Retype distance from B (or Backspace).", WARNING, 6)
                        self._ask_box()
                        return
                    self._tri_db = d
                    self.box.stop()
                    self._msg("Both distances locked. Click the orange or blue side to place the triangle.", INFO, 6)
                    self._refresh()
                    return

    def _finished(self):
        if self.mode == "line" and len(self._pts) >= 2:
            fpts = [self._fp(p) for p in self._pts]
            self._commit_line(fpts, "line, %d point(s)" % len(fpts))
            self._reset_state()
            self._prompt_start()
        elif self.mode == "point":
            self._reset_state()
            self._prompt_start()
        else:
            self._cancel()

    def _undo(self):
        if self._guide is not None:
            self._guide = None
            self._ask_box()
            self._refresh()
            return
        if self.mode == "triangle" and len(self._pts) == 2:
            if self._tri_db is not None:
                self._tri_db = None
                self._ask_box()
                self._refresh()
                return
            if self._tri_da is not None:
                self._tri_da = None
                self._ask_box()
                self._refresh()
                return
        if self._pts:
            self._pts.pop()
            if not self._pts:
                self._reset_state()
                self._prompt_start()
            else:
                self._update_own()
                self._ask_box()
                self._refresh()

    def _cancel(self):
        if self._pts or self._guide is not None or self._tri_da is not None:
            self._reset_state()
            self._prompt_start()
        else:
            self.stop()

    # ------------------------------------------------------------------ live preview
    def _refresh(self):
        self._clear_preview()
        if not self._pts or self._frame_crs is None:
            return
        fpts = [self._fp(p) for p in self._pts]
        for p in fpts:
            self._add_marker(p, MK_CIRCLE, RED, 10)

        # Guide circle / rectangle
        if self._guide is not None and "r" in self._guide:
            self._draw_lines("guide", [dc.circle_ring(fpts[-1], self._guide["r"], 180) + [
                dc.circle_ring(fpts[-1], self._guide["r"], 180)[0]]], BLUE, width=1, dash=True)

        # Triangle with da (or da+db) locked
        if self.mode == "triangle" and len(fpts) == 2 and self._tri_da is not None:
            a, b = fpts[0], fpts[1]
            self._draw_lines("line", [[a, b]], ORANGE, width=3)
            ca = dc.circle_ring(a, self._tri_da, 180)
            self._draw_lines("guide_a", [ca + [ca[0]]], ORANGE, width=1, dash=True)
            if self._tri_db is not None:
                cb = dc.circle_ring(b, self._tri_db, 180)
                self._draw_lines("guide_b", [cb + [cb[0]]], BLUE, width=1, dash=True)
                top, _ = dc.triangle_apex(a, b, self._tri_da, self._tri_db, "top")
                bot, _ = dc.triangle_apex(a, b, self._tri_da, self._tri_db, "bottom")
                if self._target_kind() == "polygon":
                    if top is not None:
                        self._draw_ring("poly_top", [a, b, top], ORANGE, width=3)
                        self._add_marker(top, MK_X, ORANGE, 12)
                    if bot is not None:
                        self._draw_ring("poly_bot", [a, b, bot], BLUE, width=3)
                        self._add_marker(bot, MK_X, BLUE, 12)
                else:
                    self._draw_lines("line", [[a, b]], ORANGE, width=1, dash=True)
                    if top is not None:
                        self._draw_lines("line_top", [[a, top], [b, top]], ORANGE, width=3)
                        self._add_marker(top, MK_X, ORANGE, 12)
                    if bot is not None:
                        self._draw_lines("line_bot", [[a, bot], [b, bot]], BLUE, width=3)
                        self._add_marker(bot, MK_X, BLUE, 12)
            return

        pts = list(fpts)
        if self._hover is not None:
            h = self._fp(self._hover)
            g = self._guided_frame(h, pts[-1])
            pts.append(g if g is not None else h)

        live = ""
        if self.mode == "line":
            if len(pts) >= 2:
                self._draw_lines("line", [pts], ORANGE, width=3)
                a, b = pts[-2], pts[-1]
                seg = math.hypot(b[0] - a[0], b[1] - a[1])
                ang = oc.bearing_deg((b[0] - a[0], b[1] - a[1])) if seg > 0 else 0.0
                tot = dc.length_of(pts)
                live = "Dist: <b>%s</b> &bull; %.1f°" % (self._fmt_d(seg), ang)
                if self._guide is not None and "r" in self._guide:
                    live += " (locked)"
                if len(pts) > 2:
                    live += " &nbsp;|&nbsp; Total: <b>%s</b>" % self._fmt_d(tot)
        elif self.mode == "circle":
            if len(pts) >= 2:
                r = math.hypot(pts[1][0] - pts[0][0], pts[1][1] - pts[0][1])
                if r > 0:
                    ring = dc.circle_ring(pts[0], r, 180)
                    if self._target_kind() == "polygon":
                        self._draw_ring("poly", ring, ORANGE, width=3)
                    else:
                        self._draw_lines("line", [ring + [ring[0]]], ORANGE, width=3)
                    ang = oc.bearing_deg((pts[1][0] - pts[0][0], pts[1][1] - pts[0][1]))
                    live = "Radius: <b>%s</b> &bull; %.1f°" % (self._fmt_d(r), ang)
        elif self.mode == "shape":
            if len(pts) >= 2:
                ring = dc.rect_corners(pts[0], pts[1])
                if self._target_kind() == "polygon":
                    self._draw_ring("poly", ring, ORANGE, width=3)
                else:
                    self._draw_lines("line", [ring + [ring[0]]], ORANGE, width=3)
                dx = abs(pts[1][0] - pts[0][0])
                dy = abs(pts[1][1] - pts[0][1])
                live = "Size: <b>%s × %s</b>" % (self._fmt_d(dx), self._fmt_d(dy))
        elif self.mode == "triangle":
            if len(pts) == 2:
                self._draw_lines("line", [pts], ORANGE, width=3)
                d = math.hypot(pts[1][0] - pts[0][0], pts[1][1] - pts[0][1])
                live = "Base A→B: <b>%s</b>" % self._fmt_d(d)
            elif len(pts) >= 3:
                if self._target_kind() == "polygon":
                    self._draw_ring("poly", pts[:3], ORANGE, width=3)
                else:
                    self._draw_lines("line_ref", [[pts[0], pts[1]]], ORANGE, width=1, dash=True)
                    self._draw_lines("line", [[pts[0], pts[2]], [pts[1], pts[2]]], ORANGE, width=3)
                da = math.hypot(pts[2][0] - pts[0][0], pts[2][1] - pts[0][1])
                db = math.hypot(pts[2][0] - pts[1][0], pts[2][1] - pts[1][1])
                live = "A→C: <b>%s</b> &nbsp;|&nbsp; B→C: <b>%s</b>" % (
                    self._fmt_d(da), self._fmt_d(db))
        self._set_live_readout(live)

    # ------------------------------------------------------------------ commit to layer
    def _write(self, kind, g_frame, detail):
        return self._write_many(kind, [(g_frame, detail)])

    def _write_many(self, kind, items):
        layer, is_new = self._target_layer(kind)
        if layer is None:
            self._msg("Could not find or create target layer.", CRITICAL)
            return False
        xf = xform(self._frame_crs, layer.crs())
        multi = QgsWkbTypes.isMultiType(layer.wkbType())
        feats = []
        for g_frame, detail in items:
            g = QgsGeometry(g_frame)
            g.transform(xf)
            if multi:
                g.convertToMultiType()
            feat = QgsFeature(layer.fields())
            feat.setGeometry(g)
            for col, val in (("kind", self.mode), ("detail", detail)):
                idx = layer.fields().lookupField(col)
                if idx >= 0:
                    feat.setAttribute(idx, val)
            feats.append(feat)
        if is_new:
            res = layer.dataProvider().addFeatures(feats)
            ok = res[0] if isinstance(res, tuple) else bool(res)
            layer.updateExtents()
            layer.triggerRepaint()
        else:
            sess = EditSession(layer, "Bhoomi Mitra – %s" % self.mode)
            if not sess.begin():
                self._msg("Could not switch %s to edit mode." % layer.name(), CRITICAL)
                return False
            ok = all(layer.addFeature(f) for f in feats)
            sess.end(ok)
        if not ok:
            self._msg("Could not add feature to %s." % layer.name(), CRITICAL)
            return False
        self._msg("Added %d %s feature(s) to “%s”%s." % (
            len(feats), self.mode, layer.name(), "" if is_new else " (Ctrl+Z undoes; save layer edits)"), SUCCESS, 6)
        return True

    def _commit_point(self, pt_map):
        self._ensure_frame(pt_map)
        xy = self._fp(pt_map)
        g = QgsGeometry.fromPointXY(QgsPointXY(xy[0], xy[1]))
        self._write("point", g, "%.3f, %.3f" % (pt_map.x(), pt_map.y()))

    def _commit_line(self, pts, detail):
        g = QgsGeometry.fromPolylineXY([QgsPointXY(x, y) for x, y in pts])
        self._write("line", g, detail)

    def _commit_ring(self, ring, detail):
        kind = self._target_kind()
        if kind == "polygon":
            g = QgsGeometry.fromPolygonXY([[QgsPointXY(x, y) for x, y in ring + [ring[0]]]])
            self._write(kind, g, detail)
        elif self.mode == "triangle" and len(ring) == 3:
            a, b, c = ring
            ga = QgsGeometry.fromPolylineXY([QgsPointXY(a[0], a[1]), QgsPointXY(c[0], c[1])])
            gb = QgsGeometry.fromPolylineXY([QgsPointXY(b[0], b[1]), QgsPointXY(c[0], c[1])])
            self._write_many("line", [(ga, detail + " (A-C)"), (gb, detail + " (B-C)")])
        else:
            g = QgsGeometry.fromPolylineXY([QgsPointXY(x, y) for x, y in ring + [ring[0]]])
            self._write(kind, g, detail)
