# -*- coding: utf-8 -*-
"""Move / Mirror / Offset for ANY geometry (points, lines, polygons) of any layer, with snapping.

1. Choose the layer and select features (or click *Pick on map*).
2. Move: type east / north distances, or click two points (snapping).  Mirror: click the two points
   of the axis (snapping).  Offset: type a distance and choose the side.
3. The orange preview follows every change; press the green button to apply (one undoable edit).
"""
import logging
import time
import traceback

from qgis.PyQt.QtWidgets import QCheckBox, QComboBox, QHBoxLayout, QLabel, QTabWidget, QVBoxLayout, QWidget
from qgis.core import (QgsGeometry, QgsProject, QgsRectangle, QgsVectorLayer, QgsVectorLayerUtils, QgsWkbTypes)

from . import geom_edit as ge
from . import offsetcalc as oc
from .digitize_tools import FeaturePickTool, TwoPointTool
from .edit_session import CRITICAL, EditSession, SUCCESS, WARNING
from .splitter_core import GEOM_LINE, GEOM_POINT, GEOM_POLYGON, _writable_field_indexes
from .survey_common import BLUE, ORANGE, AdvPanel, SurveyDialog, log
from .ui_kit import SnapBar, primary, fit_dialog

TITLE = "Bhoomi Mitra – move / mirror / offset"
MAX_PREVIEW = 400
KIND_GT = {"point": GEOM_POINT, "line": GEOM_LINE, "polygon": GEOM_POLYGON}
KIND_NAME = {"point": "points", "line": "lines", "polygon": "polygons"}
OPS = ("move", "mirror", "offset")


def layer_kind(layer):
    gt = QgsWkbTypes.geometryType(layer.wkbType())
    return "point" if gt == GEOM_POINT else ("line" if gt == GEOM_LINE else
                                             ("polygon" if gt == GEOM_POLYGON else None))


class GeomEditDialog(SurveyDialog):
    TITLE = TITLE

    def __init__(self, iface, layer=None, parent=None, tab=None):
        super().__init__(iface, parent)
        self._only = tab                                  # 0 Move, 1 Mirror, 2 Offset: a window for ONE tool
        self.layer = None
        self.kind = None
        self.v = {"dx": 0.0, "dy": 0.0, "off": 0.0}      # typed values, canonical metres
        self.axis = None                                  # (QgsPointXY, QgsPointXY) in the map CRS
        self._two_target = "move"
        self._pick = None
        self._two = TwoPointTool(self.canvas)
        self._two.drawn.connect(self._on_two_points)
        self._two.moving.connect(self._two_moving)
        self._two.cancelled.connect(self._two_cancelled)
        self._last_live = 0.0
        self._hover_saved = None                          # values to restore if the 2-point click is cancelled
        self._two.deactivated.connect(self._two_deactivated)
        self._tools = (self._two,)
        self._build()
        self._fill_layers(layer)
        self._unit_changed()

    # ==================================================================
    # UI
    # ==================================================================
    def _build(self):
        root = QVBoxLayout(self)
        root.setSpacing(5)
        root.addWidget(self.note(
            "Works on <b>points, lines and polygons</b> of any layer. <b>1.</b> Choose the layer and select the features "
            "(or <b>Pick on map</b>). &nbsp; <b>2.</b> Move / Mirror / Offset: type values or click points "
            "(snapping: <i>Project ▸ Snapping Options</i>). &nbsp; <b>3.</b> Press the green button; "
            "Ctrl+Z undoes it."))

        self.snapbar = SnapBar()
        root.addWidget(self.snapbar)

        r = QHBoxLayout()
        r.addWidget(QLabel("<b>Layer</b>"))
        self.cb_layer = QComboBox()
        r.addWidget(self.cb_layer, 1)
        self.btn_pick = self.button("✛ Pick on map", "Click features of this layer to select them "
                                                     "(hold Ctrl to add / remove)", True)
        r.addWidget(self.btn_pick)
        root.addLayout(r)
        self.lbl_sel = self.note("")
        root.addWidget(self.lbl_sel)

        r = QHBoxLayout()
        r.addWidget(QLabel("<b>Unit</b>"))
        self.cb_unit = self.unit_combo()
        r.addWidget(self.cb_unit, 1)
        root.addLayout(r)

        self.tabs = QTabWidget()
        self.tabs.addTab(self._tab_move(), "Move")
        self.tabs.addTab(self._tab_mirror(), "Mirror")
        self.tabs.addTab(self._tab_offset(), "Offset")
        root.addWidget(self.tabs)
        if self._only is not None:                        # an individual tool: show only its own page
            self.tabs.setCurrentIndex(self._only)
            self.tabs.tabBar().setVisible(False)
            name = ("Move", "Mirror", "Offset")[self._only]
            self.setWindowTitle("Bhoomi Mitra \u2013 " + name)

        self.chk_copy = QCheckBox("Keep original (make a copy)")
        self.chk_copy.setToolTip("Adds the result as NEW features (same attributes) and leaves the selected "
                                 "features where they are.")
        root.addWidget(self.chk_copy)
        self.lbl_info = self.note("")
        root.addWidget(self.lbl_info)
        r = QHBoxLayout()
        r.addStretch()
        self.btn_close = self.button("Close")
        r.addWidget(self.btn_close)
        root.addLayout(r)

        self.cb_layer.currentIndexChanged.connect(lambda *_: self._layer_changed())
        self.cb_unit.currentIndexChanged.connect(lambda *_: self._unit_changed())
        self.tabs.currentChanged.connect(lambda *_: self._preview())
        self.btn_pick.toggled.connect(self._pick_toggled)
        self.sp_dx.valueChanged.connect(lambda v: self._val("dx", v))
        self.sp_dy.valueChanged.connect(lambda v: self._val("dy", v))
        self.sp_off.valueChanged.connect(lambda v: self._val("off", v))
        self.cb_side.currentIndexChanged.connect(lambda *_: self._preview())
        self.chk_copy.toggled.connect(lambda *_: self._preview())
        self.btn_move2.toggled.connect(lambda on: self._two_toggled("move", on))
        self.btn_axis.toggled.connect(lambda on: self._two_toggled("mirror", on))
        for b in (self.btn_move, self.btn_mirror, self.btn_offset):
            b.clicked.connect(lambda *_: self._apply())
        self.sp_dy.lineEdit().returnPressed.connect(self._apply)
        self.sp_off.lineEdit().returnPressed.connect(self._apply)
        self.btn_close.clicked.connect(lambda *_: self.close())
        fit_dialog(self, 500, 470)

    def _go_button(self, text, tip):
        return primary(self.button(text, tip))

    def _tab_move(self):
        w = QWidget()
        lay = QVBoxLayout(w)
        self.sp_dx = self.spin(-1e9, 1e9, "Distance east (+) or west (−)")
        self.sp_dy = self.spin(-1e9, 1e9, "Distance north (+) or south (−)")
        pn = AdvPanel()
        self._lk_dx = pn.add_row("dx", "x", self.sp_dx, "Move east (+) / west (−)",
                                 "Lock x: keep this value after moving")
        self._lk_dy = pn.add_row("dy", "y", self.sp_dy, "Move north (+) / south (−)",
                                 "Lock y: keep this value after moving")
        lay.addWidget(pn)
        self.lbl_move = self.note("", "#1b5e20")
        lay.addWidget(self.lbl_move)
        r = QHBoxLayout()
        self.btn_move2 = self.button("Pick 2 points (snap)", "Click a base point and a destination point (snapping "
                                                             "is used): the move is the distance between them", True)
        self.btn_move = self._go_button("✔ Move", "Move the selected features")
        r.addWidget(self.btn_move2)
        r.addStretch()
        r.addWidget(self.btn_move)
        lay.addLayout(r)
        lay.addStretch()
        return w

    def _tab_mirror(self):
        w = QWidget()
        lay = QVBoxLayout(w)
        self.lbl_axis = self.note("No mirror axis yet.")
        lay.addWidget(self.lbl_axis)
        r = QHBoxLayout()
        self.btn_axis = self.button("Pick axis: 2 points (snap)", "Click two points that define the mirror line "
                                                                  "(snap them to a boundary edge, for example)", True)
        self.btn_mirror = self._go_button("✔ Mirror", "Mirror the selected features in the axis")
        r.addWidget(self.btn_axis)
        r.addStretch()
        r.addWidget(self.btn_mirror)
        lay.addLayout(r)
        lay.addStretch()
        return w

    def _tab_offset(self):
        w = QWidget()
        lay = QVBoxLayout(w)
        self.sp_off = self.spin(0.0, 1e9, "Distance of the parallel copy")
        self.cb_side = QComboBox()
        pn = AdvPanel()
        self._lk_off = pn.add_row("off", "d", self.sp_off, "Offset distance", "Lock d: keep this distance")
        pn.add_row("side", "↔", self.cb_side, "Side of the offset", lockable=False)
        lay.addWidget(pn)
        self.lbl_off = self.note("", "#1b5e20")
        lay.addWidget(self.lbl_off)
        r = QHBoxLayout()
        r.addStretch()
        self.btn_offset = self._go_button("✔ Offset", "Create / move to the parallel line or polygon outline")
        r.addWidget(self.btn_offset)
        lay.addLayout(r)
        lay.addStretch()
        return w

    # ==================================================================
    # layer + selection
    # ==================================================================
    def _fill_layers(self, preferred):
        self.cb_layer.blockSignals(True)
        self.cb_layer.clear()
        pref = preferred.id() if preferred is not None else (
            self.iface.activeLayer().id() if self.iface.activeLayer() is not None else None)
        for lyr in QgsProject.instance().mapLayers().values():
            if isinstance(lyr, QgsVectorLayer) and lyr.isSpatial() and layer_kind(lyr):
                self.cb_layer.addItem("%s (%s)" % (lyr.name(), KIND_NAME[layer_kind(lyr)]), lyr.id())
        i = self.cb_layer.findData(pref) if pref else -1
        self.cb_layer.setCurrentIndex(max(i, 0))
        self.cb_layer.blockSignals(False)
        self._layer_changed()

    def _layer_changed(self):
        self.btn_pick.setChecked(False)
        if self.layer is not None:
            try:
                self.layer.selectionChanged.disconnect(self._sel_changed)
            except Exception as _exc:
                logging.getLogger(__name__).debug("%s", _exc)
        self.layer = QgsProject.instance().mapLayer(self.cb_layer.currentData() or "")
        self.kind = layer_kind(self.layer) if self.layer is not None else None
        self._pick = None
        self._tools = (self._two,)
        if self.layer is not None:
            self.layer.selectionChanged.connect(self._sel_changed)
            self._pick = FeaturePickTool(self.canvas, self.layer)
            self._pick.picked.connect(self._on_picked)
            self._pick.nothing.connect(lambda: self.status("No feature there – click closer.", WARNING, self.lbl_info))
            self._pick.deactivated.connect(lambda: self.btn_pick.setChecked(False))
            self._tools = (self._two, self._pick)
        self.cb_side.blockSignals(True)
        self.cb_side.clear()
        if self.kind == "polygon":
            self.cb_side.addItem("Outside (polygon grows)", ge.LEFT_OUT)
            self.cb_side.addItem("Inside (polygon shrinks)", ge.RIGHT_IN)
        else:
            self.cb_side.addItem("Left of the line direction", ge.LEFT_OUT)
            self.cb_side.addItem("Right of the line direction", ge.RIGHT_IN)
        self.cb_side.blockSignals(False)
        self.tabs.setTabEnabled(2, self.kind in ("line", "polygon"))
        self.tabs.setTabToolTip(2, "" if self.kind in ("line", "polygon") else "Points have no offset – move or "
                                                                              "mirror them.")
        if not self.tabs.isTabEnabled(self.tabs.currentIndex()):
            self.tabs.setCurrentIndex(0)
        self._preview()

    def _sel_changed(self, *_):
        self._preview()

    def _features(self):
        if self.layer is None:
            return []
        return [f for f in self.layer.getSelectedFeatures() if f.hasGeometry()]

    def _pick_toggled(self, on):
        if self._pick is None:
            return
        if on:
            self.btn_move2.setChecked(False)
            self.btn_axis.setChecked(False)
            self.use_tool(self._pick)
            self.status("Click a feature to select it (Ctrl adds / removes).", label=self.lbl_info)
        else:
            self.release_tool(self._pick)

    def _on_picked(self, fid, ctrl):
        sel = set(self.layer.selectedFeatureIds())
        if ctrl:
            sel ^= {fid}
        else:
            sel = {fid}
        self.layer.selectByIds(list(sel))

    # ==================================================================
    # inputs
    # ==================================================================
    def _op(self):
        return OPS[self.tabs.currentIndex()]

    def _unit_changed(self):
        self.unit = self.cb_unit.currentData()
        self._busy = True
        try:
            self.set_unit_suffix(self.sp_dx, self.sp_dy, self.sp_off)
            self.sp_dx.setValue(oc.from_m(self.v["dx"], self.unit))
            self.sp_dy.setValue(oc.from_m(self.v["dy"], self.unit))
            self.sp_off.setValue(oc.from_m(self.v["off"], self.unit))
        finally:
            self._busy = False
        self._preview()

    def _val(self, key, v):
        if self._busy:
            return
        self.v[key] = oc.to_m(v, self.unit)
        self._preview()

    def _set_move_values(self, dx_m, dy_m):
        self.v["dx"], self.v["dy"] = dx_m, dy_m
        self._busy = True
        try:
            self.sp_dx.setValue(oc.from_m(dx_m, self.unit))
            self.sp_dy.setValue(oc.from_m(dy_m, self.unit))
        finally:
            self._busy = False

    # ---- two-point clicks (snapping) ----------------------------------------------------------
    def _two_toggled(self, target, on):
        other = self.btn_axis if target == "move" else self.btn_move2
        if on:
            self._two_target = target
            self.btn_pick.setChecked(False)
            other.blockSignals(True)
            other.setChecked(False)
            other.blockSignals(False)
            self.use_tool(self._two)
            self.status("Click the %s, then the %s." % (
                ("base point", "destination point") if target == "move" else ("first axis point", "second axis point")),
                label=self.lbl_info)
        elif not other.isChecked():
            self.release_tool(self._two)

    def _two_moving(self, a, b):
        """The mouse moves between the first and the second click: show the result live (move / mirror)."""
        now = time.monotonic()
        if now - self._last_live < 0.06:               # at most ~16 refreshes a second
            return
        self._last_live = now
        if self._hover_saved is None:
            self._hover_saved = (self.axis, self.v["dx"], self.v["dy"])
        if self._two_target == "move":
            try:
                feats = self._features()
                if not feats:
                    return
                maprs = self.canvas.mapSettings().destinationCrs()
                frame = self._frame(feats, a)
                pa, pb = frame.point(a, maprs), frame.point(b, maprs)
                self._set_move_values(frame.metres(pb[0] - pa[0]), frame.metres(pb[1] - pa[1]))
            except Exception:
                return
        else:
            self.axis = (a, b)
        self._preview()

    def _two_cancelled(self):
        if self._hover_saved is not None:
            self.axis = self._hover_saved[0]
            self._set_move_values(self._hover_saved[1], self._hover_saved[2])
        self._hover_saved = None
        self._preview()

    def _two_deactivated(self):
        for b in (self.btn_move2, self.btn_axis):
            b.blockSignals(True)
            b.setChecked(False)
            b.blockSignals(False)

    def _on_two_points(self, a, b):
        maprs = self.canvas.mapSettings().destinationCrs()
        if self._two_target == "move":
            feats = self._features()
            try:
                frame = self._frame(feats, a)
                pa, pb = frame.point(a, maprs), frame.point(b, maprs)
                self._set_move_values(frame.metres(pb[0] - pa[0]), frame.metres(pb[1] - pa[1]))
            except Exception:
                log(TITLE, traceback.format_exc())
                self.status("Could not measure between the two points.", WARNING, self.lbl_info)
            self.btn_move2.setChecked(False)
        else:
            self.axis = (a, b)
            self.btn_axis.setChecked(False)
        self._hover_saved = None
        self._preview()
        self.raise_()
        self.activateWindow()

    # ==================================================================
    # computation + preview
    # ==================================================================
    def _frame(self, feats, hint=None):
        bb = None
        for f in feats:
            r = f.geometry().boundingBox()
            if bb is None:
                bb = QgsRectangle(r)
            else:
                bb.combineExtentWith(r)
        if bb is not None:
            origin = bb.center()
        else:
            from .survey_common import xform
            origin = xform(self.canvas.mapSettings().destinationCrs(), self.layer.crs()).transform(hint)
        return ge.Frame(self.layer.crs(), origin)

    def _compute(self, feats):
        """-> ([(feature, new geometry in the layer CRS)], [notes])."""
        op = self._op()
        frame = self._frame(feats)
        maprs = self.canvas.mapSettings().destinationCrs()
        notes = []
        if op == "move":
            dx, dy = frame.units(self.v["dx"]), frame.units(self.v["dy"])
            if dx == 0 and dy == 0:
                return [], ["Type a distance east / north, or click two points."]

            def fn(g):
                return ge.move(g, dx, dy)
        elif op == "mirror":
            if self.axis is None:
                return [], ["Pick the mirror axis: click two points."]
            a, b = frame.point(self.axis[0], maprs), frame.point(self.axis[1], maprs)
            if a == b:
                return [], ["The two axis points are the same – pick them again."]

            def fn(g):
                return ge.mirror(g, a, b)
        else:
            d = frame.units(self.v["off"])
            if d <= 0:
                return [], ["Type an offset distance greater than zero."]
            side = self.cb_side.currentData()

            def fn(g):
                return ge.offset(g, d, side)
        out, empty, invalid = [], 0, 0
        for f in feats:
            try:
                g = fn(frame.to_frame(f.geometry()))
            except Exception:
                log(TITLE, traceback.format_exc())
                g = None
            if g is None or g.isNull() or g.isEmpty():
                empty += 1
                continue
            if op == "offset" and self.kind == "polygon" and not g.isGeosValid():
                invalid += 1
                continue
            out.append((f, frame.from_frame(g)))
        if empty:
            notes.append("%d feature(s) gave no result (too small for this offset, or a point)." % empty)
        if invalid:
            notes.append("%d polygon(s) would become invalid with this distance – use a smaller one." % invalid)
        return out, notes

    def _clear_preview(self):
        for name, gt in (("prevpt", GEOM_POINT), ("prevln", GEOM_LINE), ("prevpoly", GEOM_POLYGON), ("axis", GEOM_LINE)):
            b = self._bands.get(name)
            if b is not None:
                b.reset(gt)

    def _preview(self, *_):
        if not hasattr(self, "lbl_info") or self._busy:
            return
        self._clear_preview()
        self.lbl_move.setText("x: %s &nbsp; y: %s" % (oc.convert_all(oc.from_m(self.v["dx"], self.unit), self.unit),
                                                       oc.convert_all(oc.from_m(self.v["dy"], self.unit), self.unit)))
        self.lbl_off.setText("Distance: %s" % oc.convert_all(oc.from_m(self.v["off"], self.unit), self.unit))
        if self.axis is not None:
            b = self.band("axis", BLUE, 2, GEOM_LINE, True)
            b.reset(GEOM_LINE)
            b.addPoint(self.axis[0], False)
            b.addPoint(self.axis[1], True)
            self.lbl_axis.setText("Mirror axis set (blue dashed line). Pick again to change it.")
        if self.layer is None:
            self.lbl_sel.setText("No vector layer in the project.")
            return
        feats = self._features()
        n = len(feats)
        self.lbl_sel.setText("<b>%d</b> feature(s) selected in “%s”." % (n, self.layer.name()) if n else
                             "<span style='color:#b36b00'>No feature selected in “%s” – select some, or use "
                             "<b>Pick on map</b>.</span>" % self.layer.name())
        if not n:
            self.lbl_info.setText("")
            return
        res, notes = self._compute(feats[:MAX_PREVIEW])
        if res:
            gt = KIND_GT[ge.geometry_kind(res[0][1])]
            name = {GEOM_POINT: "prevpt", GEOM_LINE: "prevln"}.get(gt, "prevpoly")
            b = self.band(name, ORANGE, 3, gt)
            if gt == GEOM_POINT:
                try:
                    b.setIconSize(10)
                except Exception as _exc:
                    logging.getLogger(__name__).debug("%s", _exc)
            b.reset(gt)
            b.setToGeometry(QgsGeometry.collectGeometry([g for _f, g in res]), self.layer)
        more = " (preview of the first %d)" % MAX_PREVIEW if n > MAX_PREVIEW else ""
        self.lbl_info.setText(" ".join(notes) if notes else
                              "Preview ready%s – press the green button to %s." % (more, self._op()))

    # ==================================================================
    # apply
    # ==================================================================
    def _layer_type(self, g):
        g = QgsGeometry(g)
        if QgsWkbTypes.isMultiType(self.layer.wkbType()) and not g.isMultipart():
            g.convertToMultiType()
        return g

    def _apply(self):
        feats = self._features()
        if not feats:
            self.status("Select the features first.", WARNING, self.lbl_info)
            return
        res, notes = self._compute(feats)
        if not res:
            self.status(notes[0] if notes else "Nothing to do.", WARNING, self.lbl_info)
            return
        op = self._op()
        sess = EditSession(self.layer, "%s – %s" % (TITLE, op))
        if not sess.begin():
            self.status("Could not switch “%s” to edit mode." % self.layer.name(), CRITICAL, self.lbl_info)
            return
        ok, copy = True, self.chk_copy.isChecked()
        writable = _writable_field_indexes(self.layer) if copy else []
        try:
            for f, g in res:
                g = self._layer_type(g)
                if copy:
                    lf = self.layer.getFeature(f.id())
                    src = lf if lf.isValid() else f
                    attrs = {i: src.attribute(i) for i in writable}
                    nf = QgsVectorLayerUtils.createFeature(self.layer, g, attrs)
                    for i, v in attrs.items():
                        nf.setAttribute(i, v)
                    ok = bool(self.layer.addFeature(nf)) and ok
                else:
                    ok = bool(self.layer.changeGeometry(f.id(), g)) and ok
        except Exception:
            log(TITLE, traceback.format_exc())
            ok = False
        sess.end(ok)
        if not ok:
            self.status("The edit failed – nothing was changed.", CRITICAL, self.lbl_info)
            return
        self.status("%s: %d feature(s) %s.%s" % (op.capitalize(), len(res), "copied" if copy else "changed",
                                                  " " + " ".join(notes) if notes else ""), SUCCESS, self.lbl_info)
        self._after_apply(op)

    def _after_apply(self, op):
        """Unlocked values go back to zero, locked ones are kept for the next feature / step."""
        self._busy = True
        try:
            if op == "move":
                for key, sp, lk in (("dx", self.sp_dx, self._lk_dx), ("dy", self.sp_dy, self._lk_dy)):
                    if not lk.isChecked():
                        self.v[key] = 0.0
                        sp.setValue(0.0)
            elif op == "offset" and not self._lk_off.isChecked():
                self.v["off"] = 0.0
                self.sp_off.setValue(0.0)
        finally:
            self._busy = False
        self._preview()

    # ==================================================================
    def cleanup(self):
        if self.layer is not None:
            try:
                self.layer.selectionChanged.disconnect(self._sel_changed)
            except Exception as _exc:
                logging.getLogger(__name__).debug("%s", _exc)
        for b in (self.btn_pick, self.btn_move2, self.btn_axis):
            b.blockSignals(True)
            b.setChecked(False)
            b.blockSignals(False)
        try:
            self._two.cleanup()
        except Exception as _exc:
            logging.getLogger(__name__).debug("%s", _exc)
        super().cleanup()
