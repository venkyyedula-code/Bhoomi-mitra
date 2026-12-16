# -*- coding: utf-8 -*-
"""Ridge split: draw a line across a polygon, adjust its points with LIVE areas, then split.

Steps shown to the user:  1 draw  ->  2 adjust / check the areas  ->  3 split.
"""
import logging
import math

from qgis.PyQt.QtCore import Qt, QTimer
from qgis.PyQt.QtGui import QColor
from qgis.PyQt.QtWidgets import (QAbstractItemView, QApplication, QCheckBox, QComboBox, QDialog, QDoubleSpinBox,
                                 QHBoxLayout, QHeaderView, QLabel, QPushButton, QRadioButton, QTableWidget,
                                 QTableWidgetItem, QTabWidget, QVBoxLayout, QWidget)
from qgis.core import QgsCoordinateTransform, QgsGeometry, QgsPointXY, QgsProject, QgsSpatialIndex
from qgis.gui import QgsRubberBand
from .canvas_items import TrackedBand, TrackedMarker

from . import ridge_fit as rf
from .area_labels import AreaLabels
from .diagrams import ExampleWidget, PartsPreview, part_color
from .edit_session import CRITICAL, EditSession, SUCCESS, WARNING
from .ridge_split import _rings_of, polygon_needs_cut, ridge_preview
from .ridge_tool import RidgeTool
from .splitter_core import GEOM_POLYGON, SplitError, commit_parts, ground_area, make_length_m
from .ui_kit import SnapBar, StepBanner, info_label, mode_button, primary, remember_choice, steps_enabled, fit_dialog

TITLE = "Bhoomi Mitra – Ridge Split"

# (label, key used by ground_area, short text on the map)
AREA_UNITS = [("Acres", "acre", "ac"), ("Hectares", "ha", "ha"), ("Square metres", "sqm", "m²"),
              ("Square feet", "sqft", "ft²")]
LIVE_MS = 40                    # how often the areas are recalculated while a point is being dragged


class RidgeDialog(QDialog):
    def __init__(self, iface, layer, parent=None):
        super().__init__(parent)
        self.iface, self.layer = iface, layer
        self.canvas = iface.mapCanvas()
        self.setWindowTitle(TITLE)
        self.setModal(False)
        self._rbs = []
        self._sidx = None                  # spatial index of the layer (built when first needed)
        self._pieces = []                  # parts of the first polygon the line cuts (layer CRS)
        self._areas = []                   # their areas in the chosen unit
        self._cut_fid = None
        self._prev_tool = self.canvas.mapTool()
        self.tool = RidgeTool(self.canvas)
        self.tool.set_guard_windows([self, iface.mainWindow()])
        self.tool.linesChanged.connect(self._schedule)
        self.tool.finished.connect(self._schedule)
        self.tool.cancelled.connect(self._tool_cancelled)
        self.tool.dragging.connect(self._live)
        self.tool.vertexSelected.connect(self._sel_changed)
        self.tool.modeChanged.connect(self._mode_from_tool)
        try:
            self._labels = AreaLabels(self.canvas)
        except Exception:
            self._labels = None
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.setInterval(250)
        self._timer.timeout.connect(self._update_preview)
        self._live_timer = QTimer(self)
        self._live_timer.setSingleShot(True)
        self._live_timer.setInterval(LIVE_MS)
        self._live_timer.timeout.connect(self._update_preview)

        root = QVBoxLayout(self)
        root.setContentsMargins(6, 6, 6, 6)
        root.setSpacing(4)

        # --- the three steps -------------------------------------------------------------------
        if steps_enabled():
            root.addWidget(StepBanner(
                "ridge", "<b>1.</b> <b>Draw</b> a line across the polygon (no need to select it). &nbsp; <b>2.</b> <b>Adjust</b> its points "
                         "and watch the areas. &nbsp; <b>3.</b> Press <b>Split</b>."))

        # --- tools (one row) ---------------------------------------------------------------------
        row = QHBoxLayout()
        row.setSpacing(3)
        self.mode_btns = {}
        self.mode_btns["draw"] = mode_button("✎ Draw", "Draw the ridge line: click = bend, drag = freehand, "
                                             "right-click = finish the line", True)
        self.mode_btns["adjust"] = mode_button("✛ Adjust points", "Drag the points of the line to change the "
                                               "areas. Click on a line to add a point, right-click a point to remove it")
        self.btn_undo = QPushButton("↶ Back one point")
        self.btn_undo.setToolTip("Go back one point (keyboard: Backspace)")
        self.btn_del = QPushButton("Delete line")
        self.btn_del.setToolTip("Delete the last ridge line (keyboard: Delete)")
        self.btn_clear = QPushButton("Clear all")
        self.btn_help = QPushButton("?")
        self.btn_help.setCheckable(True)
        self.btn_help.setFixedWidth(28)
        self.btn_help.setToolTip("Show / hide the full how-to")
        for b in (self.mode_btns["draw"], self.mode_btns["adjust"], self.btn_undo, self.btn_del, self.btn_clear,
                  self.btn_help):
            b.setAutoDefault(False)
            row.addWidget(b)
        root.addLayout(row)
        self.lbl_hint = info_label("")
        root.addWidget(self.lbl_hint)
        root.addWidget(SnapBar())

        self.help_box = QWidget()
        lh = QVBoxLayout(self.help_box)
        lh.setContentsMargins(0, 0, 0, 0)
        lh.addWidget(ExampleWidget("ridge"))
        how = QLabel(
            "<b>How to draw</b><br>"
            "• <b>Click</b> to add a bend; <b>hold and drag</b> to draw freehand along the ridge.<br>"
            "• <b>Right-click</b> (or double-click) finishes a line – then draw the next ridge.<br>"
            "• <b>Backspace</b> goes back one point, <b>Delete</b> removes the last line, <b>Enter</b> finishes.<br>"
            "• Start and end on / beyond the boundary, or just near it – short gaps are closed automatically.<br>"
            "• <b>Inner polygon</b>: draw a shape completely inside the polygon and click its first point "
            "again (or tick <i>Auto-close</i> on the Options tab) – it becomes its own part, the rest keeps a hole.<br>"
            "• Turn on QGIS snapping (Project › Snapping Options) to hook onto vertices and edges.<br><br>"
            "<b>How to adjust</b><br>"
            "• Press <b>Adjust points</b>, drag a blue point: the areas under the map and on the polygon change while you drag.<br>"
            "• Click on a line to <b>add</b> a point, right-click a point to <b>remove</b> it, <b>Backspace</b> undoes.<br>"
            "• Need an exact area? Click a point (it turns yellow), choose the part, type the area and press "
            "<b>Fit this point</b>.")
        how.setWordWrap(True)
        lh.addWidget(how)
        self.help_box.setVisible(False)
        root.addWidget(self.help_box)

        tabs = QTabWidget()
        root.addWidget(tabs)

        # --- tab 1: exact area -------------------------------------------------------------------
        ta = QWidget()
        la = QVBoxLayout(ta)
        la.setContentsMargins(4, 4, 4, 4)
        la.setSpacing(3)
        la.addWidget(info_label("Want an exact area? Press <b>Adjust points</b>, click the ridge point to move "
                                "(it turns <span style='color:#b58900'><b>yellow</b></span>), then:"))
        r = QHBoxLayout()
        r.addWidget(QLabel("Make part"))
        self.cb_part = QComboBox()
        self.cb_part.setMinimumWidth(60)
        r.addWidget(self.cb_part)
        r.addWidget(QLabel("exactly"))
        self.sp_target = QDoubleSpinBox()
        self.sp_target.setRange(0, 1e12)
        self.sp_target.setDecimals(3)
        self.sp_target.setSingleStep(0.1)
        self.sp_target.setMinimumWidth(100)
        r.addWidget(self.sp_target)
        self.lbl_unit = QLabel("ac")
        r.addWidget(self.lbl_unit)
        self.btn_fit = QPushButton("Fit this point")
        self.btn_fit.setToolTip("Slides the selected point (along the boundary for an end point, sideways for a bend) "
                                "until the part has this area")
        self.btn_fit.setEnabled(False)
        self.btn_fit.setAutoDefault(False)
        r.addWidget(self.btn_fit)
        r.addStretch()
        la.addLayout(r)
        self.lbl_fit = info_label("")
        la.addWidget(self.lbl_fit)
        la.addStretch()
        tabs.addTab(ta, "Exact area")

        # --- tab 2: edit the ridge lines ---------------------------------------------------------
        te = QWidget()
        le = QVBoxLayout(te)
        le.setContentsMargins(4, 4, 4, 4)
        le.setSpacing(3)
        r = QHBoxLayout()
        for key, text, tip in (("pick", "Pick line", "Click a line to make it the active (blue) line"),
                               ("move", "Move", "Click a base point, then the destination"),
                               ("mirror", "Mirror", "Click two points = the mirror axis"),
                               ("offset", "Parallel copy", "Move the mouse to a side, click to place a parallel line")):
            b = mode_button(text, tip)
            self.mode_btns[key] = b
            r.addWidget(b)
        le.addLayout(r)
        self.rb_active = QRadioButton("Active line (blue)")
        self.rb_all = QRadioButton("All lines")
        self.rb_active.setChecked(True)
        self.chk_copy = QCheckBox("Keep original")
        self.chk_copy.setToolTip("Make a copy instead of changing the line")
        r = QHBoxLayout()
        for w in (self.rb_active, self.rb_all, self.chk_copy):
            r.addWidget(w)
        r.addStretch()
        le.addLayout(r)
        r = QHBoxLayout()
        r.addWidget(QLabel("Move by (m): east"))
        self.sp_dx = self._num(-1e6, 1e6)
        r.addWidget(self.sp_dx)
        r.addWidget(QLabel("north"))
        self.sp_dy = self._num(-1e6, 1e6)
        r.addWidget(self.sp_dy)
        self.btn_move = QPushButton("Move")
        r.addWidget(self.btn_move)
        le.addLayout(r)
        r = QHBoxLayout()
        r.addWidget(QLabel("Parallel copy at (m):"))
        self.sp_off = self._num(0, 1e6)
        self.btn_off_l = QPushButton("Left")
        self.btn_off_r = QPushButton("Right")
        for w in (self.sp_off, self.btn_off_l, self.btn_off_r):
            r.addWidget(w)
        r.addStretch()
        le.addLayout(r)
        self.btn_mir_x = QPushButton("Mirror in a boundary edge…")
        self.btn_mir_x.setToolTip("Then click two points (snap to the polygon's edge) to define the axis.")
        le.addWidget(self.btn_mir_x)
        le.addWidget(info_label("<i>These only change the ridge lines drawn here. Distances are in meters.</i>"))
        le.addStretch()
        tabs.addTab(te, "Edit lines")

        # --- tab 3: options ----------------------------------------------------------------------
        to = QWidget()
        lg = QVBoxLayout(to)
        lg.setContentsMargins(4, 4, 4, 4)
        lg.setSpacing(3)
        self.chk_close = QCheckBox("Auto-close (inner polygon)")
        self.chk_close.setToolTip("Finishing a line joins its end to its start, so the shape cuts out an "
                                  "inner polygon even when it does not touch the boundary.")
        lg.addWidget(self.chk_close)
        r = QHBoxLayout()
        r.addWidget(QLabel("Line-end tolerance (m) \u2013 close gaps / ignore stubs up to:"))
        self.sp_ext = QDoubleSpinBox()
        self.sp_ext.setRange(0, 100000)
        self.sp_ext.setDecimals(2)
        self.sp_ext.setValue(5.0)
        self.sp_ext.setToolTip("When you cannot click exactly on the boundary:\n"
                               "\u2022 a line end that stops short of the boundary by less than this is joined to it;\n"
                               "\u2022 a line end that pokes into a NEIGHBOUR polygon by less than this is ignored there "
                               "(no tiny polygon is cut from the neighbour).\n"
                               "0 = never extend. Tiny leftovers (under 0.0005 acre) are joined to the next part.")
        r.addWidget(self.sp_ext)
        lg.addLayout(r)
        r = QHBoxLayout()
        self.chk_suffix = QCheckBox("Append _1, _2… to field:")
        self.cb_field = QComboBox()
        for f in self.layer.fields():
            if f.typeName().lower().startswith(("string", "text", "varchar", "char")):
                self.cb_field.addItem(f.name())
        if self.cb_field.count() == 0:
            self.chk_suffix.setEnabled(False)
        r.addWidget(self.chk_suffix)
        r.addWidget(self.cb_field)
        lg.addLayout(r)
        self.chk_only_sel = QCheckBox("Only split polygons that are selected in the layer")
        self.chk_only_sel.setToolTip("Normally every polygon the ridge line crosses is split - nothing needs to be "
                                     "selected. Tick this to split only the selected ones.")
        self.chk_only_sel.toggled.connect(self._schedule)
        lg.addWidget(self.chk_only_sel)
        try:
            for sig in (self.layer.geometryChanged, self.layer.featureAdded, self.layer.featureDeleted):
                sig.connect(self._drop_index)
        except Exception as _exc:
            logging.getLogger(__name__).debug("%s", _exc)
        lg.addStretch()
        tabs.addTab(to, "Options")

        # --- tab 4: the numbered preview picture -------------------------------------------------
        tp = QWidget()
        lp = QVBoxLayout(tp)
        lp.setContentsMargins(4, 4, 4, 4)
        self.preview = PartsPreview()
        self.preview.setMinimumSize(240, 140)
        lp.addWidget(self.preview)
        tabs.addTab(tp, "Picture")

        # --- the live areas, always visible ------------------------------------------------------
        r = QHBoxLayout()
        r.addWidget(QLabel("<b>Parts and areas</b> (live)"))
        r.addStretch()
        r.addWidget(QLabel("Show in"))
        self.cb_unit = QComboBox()
        for text, key, _short in AREA_UNITS:
            self.cb_unit.addItem(text, key)
        remember_choice(self.cb_unit, "area_unit")
        r.addWidget(self.cb_unit)
        root.addLayout(r)
        self.tbl = QTableWidget(0, 3)
        self.tbl.setHorizontalHeaderLabels(["Part", "Area", "% of polygon"])
        self.tbl.verticalHeader().setVisible(False)
        self.tbl.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.tbl.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
        self.tbl.setMaximumHeight(112)
        self.tbl.setMinimumHeight(70)
        self.tbl.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        root.addWidget(self.tbl)
        self.lbl = info_label("Draw a ridge line across the polygon you want to split \u2013 no need to select it.")
        root.addWidget(self.lbl)

        row = QHBoxLayout()
        self.btn_split = primary(QPushButton("Split along the line"))
        self.btn_split.setEnabled(False)
        self.btn_close = QPushButton("Close")
        self.btn_close.setAutoDefault(False)
        row.addStretch()
        row.addWidget(self.btn_split)
        row.addWidget(self.btn_close)
        root.addLayout(row)

        self.btn_help.toggled.connect(self._toggle_help)
        self._placed = False
        self.setSizeGripEnabled(True)
        fit_dialog(self, 450, 440, corner=True)

        self.btn_undo.clicked.connect(lambda *_: self.tool.undo_point())
        self.btn_del.clicked.connect(lambda *_: self.tool.delete_last_line())
        self.btn_clear.clicked.connect(lambda *_: self.tool.clear())
        for key, b in self.mode_btns.items():
            b.clicked.connect(lambda *_, k=key: self._set_mode(k))
        for w in (self.rb_active, self.rb_all, self.chk_copy, self.chk_close):
            w.toggled.connect(self._sync_flags)
        self.btn_move.clicked.connect(lambda *_: self._do_move())
        self.btn_off_l.clicked.connect(lambda *_: self._do_offset(1))
        self.btn_off_r.clicked.connect(lambda *_: self._do_offset(-1))
        self.btn_mir_x.clicked.connect(lambda *_: self._set_mode("mirror"))
        self.tool.hint.connect(self.lbl_hint.setText)
        self.cb_unit.currentIndexChanged.connect(self._unit_changed)
        self.cb_part.currentIndexChanged.connect(self._part_changed)
        self.btn_fit.clicked.connect(lambda *_: self._fit())
        self._sync_flags()
        self._unit_changed()
        self.sp_ext.valueChanged.connect(self._schedule)
        self.btn_split.clicked.connect(lambda *_: self._apply())
        self.btn_close.clicked.connect(lambda *_: self.close())
        self.activate_tool()
        self.tool.set_mode("draw")

    # ------------------------------------------------------------------
    def _toggle_help(self, on):
        self.help_box.setVisible(on)
        self.resize(self.width(), self.sizeHint().height())

    def showEvent(self, e):
        """Open in the top-right corner of QGIS so the map (and its lower part) stays reachable."""
        super().showEvent(e)
        if not self._placed:
            self._placed = True
            try:
                pg = self.parent().geometry() if self.parent() is not None else None
                if pg is not None:
                    self.move(max(pg.left(), pg.right() - self.width() - 24), pg.top() + 110)
            except Exception as _exc:
                logging.getLogger(__name__).debug("%s", _exc)

    @staticmethod
    def _num(lo, hi):
        sp = QDoubleSpinBox()
        sp.setRange(lo, hi)
        sp.setDecimals(3)
        sp.setSingleStep(0.5)
        return sp

    def _m_per_unit(self):
        """Metres per map unit near the centre of the canvas (follows the project ellipsoid)."""
        try:
            crs = self.canvas.mapSettings().destinationCrs()
            length_m = make_length_m(crs)
            c = self.canvas.extent().center()
            step = 1.0 if not crs.isGeographic() else 1e-5
            m = length_m(c, QgsPointXY(c.x() + step, c.y()))
            return m / step if m > 0 else 1.0
        except Exception:
            return 1.0

    def _unit_key(self):
        return self.cb_unit.currentData() or "acre"

    def _unit_short(self):
        for _t, k, short in AREA_UNITS:
            if k == self._unit_key():
                return short
        return ""

    def _unit_changed(self, *_):
        self.lbl_unit.setText(self._unit_short())
        self._update_preview()

    def _set_mode(self, mode):
        self.tool.set_mode(mode)
        self._mode_from_tool(mode)
        self.activate_tool()

    def _mode_from_tool(self, mode):
        for k, b in self.mode_btns.items():
            b.setChecked(k == mode)

    def _sync_flags(self, *_):
        self.tool.auto_close = self.chk_close.isChecked()
        self.tool.keep_original = self.chk_copy.isChecked()
        self.tool.target_all = self.rb_all.isChecked()
        self.tool.m_per_unit = self._m_per_unit()

    def _do_move(self):
        self._sync_flags()
        k = 1.0 / max(self.tool.m_per_unit, 1e-12)
        self.tool.apply_move(self.sp_dx.value() * k, self.sp_dy.value() * k)

    def _do_offset(self, sign):
        self._sync_flags()
        d = self.sp_off.value() / max(self.tool.m_per_unit, 1e-12)
        if d > 0:
            self.tool.apply_offset(sign * d)

    def activate_tool(self):
        self.canvas.setMapTool(self.tool)

    def _tool_cancelled(self):
        self.tool.clear()

    def closeEvent(self, e):
        self._clear_rbs()
        if self._labels is not None:
            self._labels.remove()
        self.tool.cleanup()
        try:
            if self._prev_tool is not None and self._prev_tool is not self.tool:
                self.canvas.setMapTool(self._prev_tool)
            else:
                self.canvas.unsetMapTool(self.tool)
        except Exception as _exc:
            logging.getLogger(__name__).debug("%s", _exc)
        super().closeEvent(e)

    # ------------------------------------------------------------------
    def _lines_in_layer_crs(self):
        xf = QgsCoordinateTransform(self.canvas.mapSettings().destinationCrs(),
                                    self.layer.crs(), QgsProject.instance())
        out = []
        for line in self.tool.all_lines():
            pts = [xf.transform(p) for p in line]
            out.append([(p.x(), p.y()) for p in pts])
        return out

    def _clear_rbs(self):
        for rb in self._rbs:
            rb.reset(GEOM_POLYGON)
            try:
                self.canvas.scene().removeItem(rb)
            except Exception as _exc:
                logging.getLogger(__name__).debug("%s", _exc)
        self._rbs = []

    def _schedule(self, *_):
        self._timer.start()

    def _live(self):
        """A point is being dragged: refresh the areas about 25 times a second."""
        if not self._live_timer.isActive():
            self._live_timer.start()

    def _drop_index(self, *_):
        self._sidx = None

    def _index(self):
        if self._sidx is None:
            self._sidx = QgsSpatialIndex(self.layer.getFeatures())
        return self._sidx

    def _selected(self):
        """The polygons to split = every polygon of the layer that the drawn ridge line(s) cross.
        Nothing has to be selected first (unless 'Only the selected polygons' is ticked in Options)."""
        if self.chk_only_sel.isChecked():
            return [f for f in self.layer.getSelectedFeatures() if f.hasGeometry()]
        segs = [line for line in self._lines_in_layer_crs() if len(line) >= 2]
        if not segs:
            return []
        try:
            lg = QgsGeometry.fromMultiPolylineXY([[QgsPointXY(x, y) for x, y in line] for line in segs])
            out = []
            tol_m = self.sp_ext.value()
            for fid in sorted(self._index().intersects(lg.boundingBox())):
                f = self.layer.getFeature(fid)
                if not f.hasGeometry() or not f.geometry().intersects(lg):
                    continue
                # a neighbour that the line only touches, or pokes into by a short stub because the line
                # end could not be clicked exactly on the boundary, must be left alone (no hairline polygon)
                try:
                    if not polygon_needs_cut(self.layer, f.geometry(), segs, tol_m):
                        continue
                except Exception as _exc:
                    logging.getLogger(__name__).debug("%s", _exc)
                out.append(f)
            return out
        except Exception:
            self._sidx = None
            return []

    def _set_table(self, areas):
        """Fill the Parts / Area / % table (areas in the chosen unit)."""
        total = sum(areas)
        self.tbl.setRowCount(len(areas) + (1 if len(areas) > 1 else 0))
        short = self._unit_short()
        for i, a in enumerate(areas):
            vals = ("%d" % (i + 1), "%.3f %s" % (a, short), "%.2f %%" % (100.0 * a / total if total else 0.0))
            for c, txt in enumerate(vals):
                it = QTableWidgetItem(txt)
                it.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                self.tbl.setItem(i, c, it)
        if len(areas) > 1:
            for c, txt in enumerate(("Total", "%.3f %s" % (total, short), "100 %")):
                it = QTableWidgetItem(txt)
                it.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                f = it.font()
                f.setBold(True)
                it.setFont(f)
                self.tbl.setItem(len(areas), c, it)

    def _set_labels(self, items):
        if self._labels is not None:
            self._labels.set_items(items)

    def _refresh_part_combo(self, n, keep=-1):
        cur = keep
        self.cb_part.blockSignals(True)
        self.cb_part.clear()
        for i in range(n):
            self.cb_part.addItem(str(i + 1))
        if 0 <= cur < n:
            self.cb_part.setCurrentIndex(cur)
        self.cb_part.blockSignals(False)
        if self.cb_part.count() and self.sp_target.value() == 0 and self._areas:
            self.sp_target.setValue(self._areas[max(self.cb_part.currentIndex(), 0)])

    def _part_changed(self, idx):
        if 0 <= idx < len(self._areas):
            self.sp_target.setValue(self._areas[idx])

    def _sel_changed(self, on):
        self.btn_fit.setEnabled(bool(on) and len(self._pieces) >= 2)
        self.lbl_fit.setText("Point selected. Choose the part, type its area and press <b>Fit this point</b>."
                             if on else "")

    def _update_preview(self):
        self._clear_rbs()
        feats = self._selected()
        lines = self._lines_in_layer_crs()
        self.btn_split.setEnabled(False)
        self._pieces, self._areas, self._cut_fid = [], [], None
        self._set_labels([])
        self._set_table([])
        keep_part = self.cb_part.currentIndex()
        self._refresh_part_combo(0)
        self.btn_fit.setEnabled(False)
        if not lines:
            self.preview.clear("Draw a line across a polygon.")
            self.lbl.setText("Draw a ridge line across the polygon you want to split \u2013 no need to select it.")
            return
        if not feats:
            self.preview.clear("The line does not cross a polygon yet.")
            self.lbl.setText("The line does not cross any polygon of <b>%s</b> yet. Draw it across the polygon you "
                             "want to split (it may also end just inside the boundary)." % self.layer.name()
                             if not self.chk_only_sel.isChecked() else "No polygon is selected in the layer.")
            return
        unit = self._unit_key()
        short = self._unit_short()
        xf = QgsCoordinateTransform(self.layer.crs(), self.canvas.mapSettings().destinationCrs(),
                                    QgsProject.instance())
        total_parts, msgs, shown, labels = 0, [], False, []
        for fi, feat in enumerate(feats):
            try:
                res = ridge_preview(self.layer, feat.geometry(), lines, self.sp_ext.value(), self.chk_close.isChecked())
            except SplitError as e:
                msgs.append("Polygon %s: %s" % (feat.id(), e))
                continue
            except Exception as e:
                msgs.append("Polygon %s: %s" % (feat.id(), e))
                continue
            pieces = res["pieces"]
            msgs.extend(res["warnings"] if fi == 0 else [])
            if len(pieces) < 2:
                continue
            total_parts += len(pieces)
            self.btn_split.setEnabled(True)
            areas = [ground_area(self.layer, g, unit) for g in pieces]
            for i, g in enumerate(pieces):
                rb = TrackedBand(self.canvas, GEOM_POLYGON)
                rb.setFillColor(part_color(i, 110))
                rb.setStrokeColor(QColor(30, 30, 30))
                rb.setWidth(2)
                rb.setToGeometry(g, self.layer)
                self._rbs.append(rb)
                try:
                    pos = xf.transform(g.pointOnSurface().asPoint())
                    labels.append((pos, "%d: %.3f %s" % (i + 1, areas[i], short)))
                except Exception as _exc:
                    logging.getLogger(__name__).debug("%s", _exc)
            if not shown:
                shown = True
                self._pieces, self._areas, self._cut_fid = pieces, areas, feat.id()
                self.preview.set_result(pieces, outline=feat.geometry(), lines=self._to_xy(lines))
        self._set_labels(labels)
        if shown:
            self._set_table(self._areas)
            self._refresh_part_combo(len(self._areas), keep_part)
            self.btn_fit.setEnabled(self.tool.selected_vertex() is not None)
            head = "%d parts" % len(self._areas)
            if len(feats) > 1:
                head += " (table: first of %d polygons; all are split)" % len(feats)
            msgs.insert(0, head)
        else:
            self.preview.set_result([], outline=feats[0].geometry(), lines=self._to_xy(lines))
        self.lbl.setText("<br>".join(msgs) if msgs else "The line does not cut the polygon yet – "
                                                          "it must cross the boundary or end close to it.")

    @staticmethod
    def _to_xy(lines):
        return [list(line) for line in lines]

    # ------------------------------------------------------------------
    # exact area: slide the selected point until the chosen part has the typed area
    # ------------------------------------------------------------------
    def _fit(self):
        sel = self.tool.selected_vertex()
        feats = self._selected()
        if sel is None:
            self.lbl_fit.setText("Press <b>Adjust points</b>, then click the ridge point you want to move.")
            return
        part = self.cb_part.currentIndex()
        if not feats or len(self._pieces) < 2 or not (0 <= part < len(self._pieces)):
            self.lbl_fit.setText("The line must cut the polygon into parts first.")
            return
        if self._cut_fid is None:
            self._cut_fid = feats[0].id()
        feat = self.layer.getFeature(self._cut_fid)
        if not feat.isValid() or not feat.hasGeometry():
            return
        li, vi = sel
        lines = self._lines_in_layer_crs()
        if li >= len(lines):
            return

        geom = feat.geometry()
        unit, short = self._unit_key(), self._unit_short()
        target = self.sp_target.value()
        total_area = ground_area(self.layer, geom, unit)
        if target <= 0 or target >= total_area:
            self.lbl_fit.setText("<span style='color:#b71c1c'>Target area must be between 0 and %.3f %s.</span>"
                                 % (total_area, short))
            return

        ref_pt = self._pieces[part].pointOnSurface().asPoint()
        base = lines[li]
        v0 = base[vi]
        rings = _rings_of(geom)
        d = rf.slide_direction(base, vi, rings)
        bb = geom.boundingBox()
        span = math.hypot(bb.width(), bb.height())
        ext = self.sp_ext.value()

        along = None
        if vi in (0, len(base) - 1) and not rf._is_closed(base):
            along = rf.boundary_slider(base, vi, rings, max(span * 1e-4, 1e-6))
        if along is not None:
            move, span = along
        else:
            def move(t):
                return (v0[0] + t * d[0], v0[1] + t * d[1])

        def _side_sign(line_pts, pt):
            best_s, best_d = 0.0, float("inf")
            for a, b in zip(line_pts[:-1], line_pts[1:]):
                dx, dy = b[0] - a[0], b[1] - a[1]
                ln2 = dx * dx + dy * dy
                if ln2 == 0:
                    continue
                u = max(0.0, min(1.0, ((pt.x() - a[0]) * dx + (pt.y() - a[1]) * dy) / ln2))
                px, py = a[0] + u * dx, a[1] + u * dy
                dist = math.hypot(pt.x() - px, pt.y() - py)
                if dist < best_d:
                    best_d = dist
                    best_s = dx * (pt.y() - a[1]) - dy * (pt.x() - a[0])
            return 1.0 if best_s >= 0 else -1.0

        want_sign = _side_sign(base, ref_pt)

        def area_at(t):
            trial = [list(line) for line in lines]
            trial[li] = rf.set_vertex(base, vi, move(t))
            try:
                pcs = ridge_preview(self.layer, geom, trial, ext, False)["pieces"]
            except Exception:
                return None
            if len(pcs) < 2:
                return None
            same_side = [g for g in pcs if _side_sign(trial[li], g.pointOnSurface().asPoint()) == want_sign]
            if not same_side:
                return None
            return sum(ground_area(self.layer, g, unit) for g in same_side)

        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        try:
            res = rf.solve_shift(area_at, target, span, samples=160, iters=45)
        finally:
            QApplication.restoreOverrideCursor()
        if res is None:
            self.lbl_fit.setText("<span style='color:#b71c1c'>Moving this point does not cut the polygon any more "
                                 "– pick another point.</span>")
            return
        t, area, exact = res
        back = QgsCoordinateTransform(self.layer.crs(), self.canvas.mapSettings().destinationCrs(),
                                      QgsProject.instance())
        newp = back.transform(QgsPointXY(*move(t)))
        self.tool.push_undo_point()
        self.tool.set_vertex(li, vi, newp)
        self.tool.commit_vertex_move()
        self._update_preview()
        if exact:
            self.lbl_fit.setText("<span style='color:#1b5e20'>Part %d is now %.3f %s. (Backspace undoes.)</span>"
                                 % (part + 1, area, short))
        else:
            self.lbl_fit.setText("<span style='color:#e65100'>This point cannot make part %d exactly %.3f %s. "
                                 "The closest it can get is %.3f %s – applied. Try another point, or add a "
                                 "point on the line.</span>" % (part + 1, target, short, area, short))

    # ------------------------------------------------------------------
    def _apply(self):
        lines = self._lines_in_layer_crs()
        feats = self._selected()
        if not lines or not feats:
            return
        suffix = self.cb_field.currentText() if (self.chk_suffix.isChecked() and self.cb_field.count()) else None
        sess = EditSession(self.layer, TITLE)
        if not sess.begin():
            self.iface.messageBar().pushMessage(TITLE, "Could not switch the layer to edit mode.", level=CRITICAL)
            return
        done = parts = neigh = 0
        sfx_skipped = False
        errors = []
        try:
            for f in feats:
                fresh = self.layer.getFeature(f.id())      # earlier splits may have changed neighbours
                try:
                    res = ridge_preview(self.layer, fresh.geometry(), lines, self.sp_ext.value(), self.chk_close.isChecked())
                    if len(res["pieces"]) < 2:
                        continue
                    info = commit_parts(self.layer, fresh, res["work"], res["pieces"], suffix)
                    done += 1
                    parts += info["parts"]
                    neigh += info["neighbours"]
                    sfx_skipped = sfx_skipped or info.get("suffix_skipped", False)
                except SplitError as e:
                    errors.append("Polygon %s: %s" % (f.id(), e))
            ok = done > 0
        except Exception as e:
            errors.append("Unexpected error: %s" % e)
            ok = False
        sess.end(ok)
        if ok:
            self.iface.messageBar().pushMessage(
                TITLE, "Split %d polygon(s) into %d parts; %d neighbour(s) received shared nodes. "
                       "Review, then save layer edits (Ctrl+Z undoes)." % (done, parts, neigh)
                + (" The suffix field is read-only or a key, so no suffix was added." if sfx_skipped else ""),
                level=SUCCESS, duration=15)
            self.tool.clear()
        elif errors:
            self.iface.messageBar().pushMessage(TITLE, "; ".join(errors[:3]), level=WARNING, duration=15)
        else:
            self.iface.messageBar().pushMessage(TITLE, "The ridge lines did not cut any polygon.",
                                                level=WARNING, duration=10)
        self._update_preview()
