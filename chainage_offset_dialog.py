# -*- coding: utf-8 -*-
"""Chainage & offset - ONE window for both directions of the field-book method.

  Chainage = how far ALONG the reference line (from its start).
  Offset   = how far SIDEWAYS from the line (left or right, at right angles).

  A. Measure: click a point on the map  -> you get its chainage and offset.
  B. Place:   type chainage and offset  -> you get the point.

Both fill the same list, which can be copied to Excel or saved as a points layer.
"""
import logging
import traceback

from qgis.PyQt.QtCore import Qt
from qgis.PyQt.QtWidgets import (QAbstractItemView, QApplication, QButtonGroup, QCheckBox, QComboBox, QGroupBox,
                                 QHBoxLayout, QInputDialog, QLabel, QMessageBox, QPushButton, QRadioButton,
                                 QTableWidget, QTableWidgetItem, QTabWidget, QVBoxLayout, QWidget)
from qgis.core import QgsGeometry, QgsPointXY, QgsVectorLayer, QgsWkbTypes

from . import offsetcalc as oc
from . import survey_calc as sc
from .digitize_tools import PickLineTool, PointPickTool, TwoPointTool
from .edit_session import CRITICAL, WARNING
from .ringmath import point_segment_distance
from .splitter_core import GEOM_LINE
from .survey_common import (BLUE, CYAN, GREEN, MK_BOX, MK_CIRCLE, MK_X, ORANGE, RED, YELLOW, SurveyDialog, fmt_len,
                            log, make_frame, xform)
from .ui_kit import (TOGGLE_QSS, ButtonTabs, SnapBar, add_banner, fit_dialog, info_label, mode_button, primary,
                     scroll_wrap, toggle_button)

TITLE = "Bhoomi Mitra – Chainage & Offset"
FIELDS = ("name:string(20)&field=chainage_m:double&field=offset_m:double&field=side:string(8)"
          "&field=chainage_lk:double&field=offset_lk:double&field=kind:string(8)"
          "&field=chainage_ml:double&field=offset_ml:double&field=note:string(24)")
SIDE_TXT = {"on": "on the line", oc.LEFT: "Left", oc.RIGHT: "Right"}


class ChainageOffsetDialog(SurveyDialog):
    TITLE = TITLE

    def __init__(self, iface, parent=None, tab=1):
        super().__init__(iface, parent)
        self.base = None                     # {"pts": [QgsPointXY], "crs": crs, "label": str}
        self._pts_m = []                     # the line in the local metric frame
        self.flip = False
        self.start = None                    # QgsPointXY (map CRS): where the chainage starts; None = the line's first end
        self.rows = []                       # {"kind": "clicked", "pt": QgsPointXY} or {"kind": "typed", "c", "o", "side"}
        self.res = []                        # one computed result per row
        self.c_m = 0.0                       # the values being typed (tab B), in metres
        self.o_m = 0.0
        self._pick = PickLineTool(self.canvas)
        self._draw = TwoPointTool(self.canvas)
        self._startpick = PointPickTool(self.canvas)
        self._measure = PointPickTool(self.canvas)
        self._tools = (self._pick, self._draw, self._startpick, self._measure)
        self._pick.picked.connect(self._on_picked)
        self._pick.nothing.connect(lambda: self.status("No line found there – click closer to a line.", WARNING,
                                                       self.lbl_base))
        self._draw.drawn.connect(self._on_drawn)
        self._startpick.picked.connect(self._on_start)
        self._measure.picked.connect(self._on_measure)
        self._measure.moving.connect(self._on_hover)
        self._build()
        self.tabs.setCurrentIndex(tab)
        self._unit_changed()
        try:
            self.canvas.destinationCrsChanged.connect(self._refresh)
        except Exception as _exc:
            logging.getLogger(__name__).debug("%s", _exc)
        self.btn_draw.setChecked(True)           # ready at once: click the START and END points of the line
        # (the second tab, 'Give distances', is the default as well)

    # ==================================================================
    # UI
    # ==================================================================
    def _build(self):
        # compact window: the content scrolls inside it, the next-step line and the Start again / Close row stay put
        outer = QVBoxLayout(self)
        outer.setContentsMargins(6, 6, 6, 6)
        body = QWidget()
        root = QVBoxLayout(body)
        root.setContentsMargins(0, 0, 4, 0)
        outer.addWidget(scroll_wrap(body), 1)
        root.setSpacing(6)
        root.addWidget(info_label(
            "<b>Chainage</b> = distance <i>along</i> the line from its start. &nbsp; <b>Offset</b> = distance "
            "<i>sideways</i> from the line, at right angles (left or right). &nbsp; Show the line, then click "
            "points - the two distances appear at once."))

        root.addWidget(SnapBar())

        # --- step 1: the line ---------------------------------------------------------------------
        g1 = QGroupBox("Step 1 – Show the reference line (start and end)")
        l1 = QVBoxLayout(g1)
        r = QHBoxLayout()
        self.btn_pick = mode_button("Click an existing line", "Click a line that is already on the map")
        self.btn_draw = mode_button("Click START and END points", "Click the start point, then the end point "
                                    "(snapping is used - end points, corners, intersections ...)")
        self.btn_sel = self.button("Use the selected line", "Use the selected line of the active layer")
        self.btn_sel.setStyleSheet(TOGGLE_QSS)
        for b in (self.btn_draw, self.btn_pick, self.btn_sel):
            b.setMinimumHeight(30)
            r.addWidget(b)
        l1.addLayout(r)
        self.lbl_base = info_label("")
        l1.addWidget(self.lbl_base)
        root.addWidget(g1)

        # --- step 2: direction + unit (the start somewhere else is tucked away) ---------------------------
        g2 = QGroupBox("Step 2 – Direction and unit")
        l2 = QHBoxLayout(g2)
        self.btn_flip = mode_button("⇄ Swap start and end", "Measure the other way round (chainage 0 at the other end)")
        self.btn_first = self.button("At the line's first end", "Chainage 0 is the first end of the line (green ●)")
        self.btn_first.setStyleSheet(TOGGLE_QSS)
        self.btn_startpick = mode_button("Pick the start on the map", "Click the starting point of the line "
                                         "(snapping is used). Chainage is measured from it, running away from it.")
        l2.addWidget(self.btn_flip)
        l2.addStretch()
        l2.addWidget(QLabel("Unit:"))
        self.cb_unit = self.unit_combo()
        l2.addWidget(self.cb_unit)
        root.addWidget(g2)
        self.btn_more = toggle_button("Start the chainage somewhere else (optional)",
                                      "Open / close the extra start-point buttons")
        root.addWidget(self.btn_more)
        g2b = QWidget()
        l2b = QHBoxLayout(g2b)
        l2b.setContentsMargins(0, 0, 0, 0)
        l2b.addWidget(self.btn_first)
        l2b.addWidget(self.btn_startpick)
        l2b.addStretch()
        g2b.setVisible(False)
        self.btn_more.toggled.connect(g2b.setVisible)
        root.addWidget(g2b)

        # --- step 3: measure OR place ---------------------------------------------------------------
        self.tabs = ButtonTabs()
        root.addWidget(self.tabs)

        ta = QWidget()
        la = QVBoxLayout(ta)
        la.setContentsMargins(6, 6, 6, 6)
        la.addWidget(info_label("Click any <b>point, corner or end point</b> (snapping is on). While you move the mouse "
                                "the distances are shown live; each click adds the point to the list."))
        self.btn_measure = mode_button("✛ Click points to measure", "Each click adds a point to the list")
        self.btn_measure.setStyleSheet(TOGGLE_QSS + " QPushButton:checked { background: #e65100; border: 1px solid #bf360c; }")
        la.addWidget(self.btn_measure)
        self.lbl_last = info_label("")
        self.lbl_last.setStyleSheet("QLabel { background: #e8f5e9; border: 1px solid #a5d6a7; padding: 5px; }")
        la.addWidget(self.lbl_last)
        self.tabs.addTab(ta, "Click points on the map", "Measure: click points and read their chainage and offset")

        tb = QWidget()
        lb = QVBoxLayout(tb)
        lb.setContentsMargins(6, 6, 6, 6)
        lb.addWidget(info_label("Type the two distances and press <b>Add point</b>. The orange ✖ on the map "
                                "shows where the point will be."))
        r = QHBoxLayout()
        r.addWidget(QLabel("Chainage (along):"))
        self.sp_c = self.spin(-1e8, 1e8, "Distance along the line from the start. Negative = before the start; "
                                         "more than the line length = beyond its end.")
        r.addWidget(self.sp_c)
        r.addWidget(QLabel("Offset (sideways):"))
        self.sp_o = self.spin(0.0, 1e8, "Distance sideways from the line, at right angles")
        r.addWidget(self.sp_o)
        lb.addLayout(r)
        r = QHBoxLayout()
        self.rb_left = toggle_button("◀ Left of the line", tick=False)
        self.rb_right = toggle_button("Right of the line ▶", tick=False)
        self.rb_left.setToolTip("Left / right as seen when walking from the green start towards the red end")
        self.rb_left.setChecked(True)
        grp = QButtonGroup(self)
        grp.addButton(self.rb_left)
        grp.addButton(self.rb_right)
        r.addWidget(self.rb_left)
        r.addWidget(self.rb_right)
        r.addStretch()
        self.btn_add = primary(self.button("Add point"))
        self.btn_paste = self.button("Paste a list…", "Add many points at once: one line each, e.g.  120 30 L")
        r.addWidget(self.btn_add)
        r.addWidget(self.btn_paste)
        lb.addLayout(r)
        self.lbl_conv = info_label("", "ok")
        lb.addWidget(self.lbl_conv)
        self.tabs.addTab(tb, "Give distances", "Place: type the chainage and offset and get the point")

        # --- the list (shared) -------------------------------------------------------------------------
        self.table = QTableWidget(0, 5)
        self.table.setHorizontalHeaderLabels(["#", "Chainage", "Offset", "Side", "How"])
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setMinimumHeight(90)
        for i, wd in enumerate((34, 120, 110, 70, 80)):
            self.table.setColumnWidth(i, wd)
        root.addWidget(QLabel("<b>Points</b>"))
        root.addWidget(self.table, 1)
        r = QHBoxLayout()
        self.btn_del = self.button("Delete selected", "Remove the selected rows from the list")
        self.btn_copy = self.button("Copy for Excel", "Copy the list (tab separated) to paste into Excel")
        self.btn_clear = self.button("Empty the list")
        for b in (self.btn_del, self.btn_copy, self.btn_clear):
            r.addWidget(b)
        r.addStretch()
        root.addLayout(r)

        pr = QHBoxLayout()
        self.chk_preview = toggle_button("Show preview on map", checked=True)
        self.chk_preview.setToolTip("Show or hide the reference line, tie lines, and point markers on the map")
        self.chk_zoom_sel = toggle_button("Zoom to selected")
        self.chk_zoom_sel.setToolTip("Center the map on the point selected in the table")
        self.btn_zoom_all = self.button("Zoom to preview", "Zoom the map to show the reference line and all points")
        pr.addWidget(self.chk_preview)
        pr.addWidget(self.chk_zoom_sel)
        pr.addStretch()
        pr.addWidget(self.btn_zoom_all)
        root.addLayout(pr)

        # --- save --------------------------------------------------------------------------------------
        r = QHBoxLayout()
        r.addWidget(QLabel("<b>Save the points to</b>"))
        self.cb_out = QComboBox()
        r.addWidget(self.cb_out, 1)
        self.btn_create = primary(self.button("✔ Create points", "Save the points with their chainage and offset "
                                              "as attributes"))
        r.addWidget(self.btn_create)
        root.addLayout(r)
        self.chk_foot = toggle_button("Also create the point on the line (where the sideways line meets it)")
        root.addWidget(self.chk_foot)
        self.lbl_status = info_label("Click the START point of the line on the map, then the END point.")
        self.lbl_status.setStyleSheet("QLabel { background: #fff8e1; border: 1px solid #ffb300; border-radius: 5px; "
                                      "padding: 6px; font-weight: bold; color: #4e342e; }")
        outer.insertWidget(0, self.lbl_status)            # the NEXT STEP always stays at the top, outside the scroll
        r = QHBoxLayout()
        self.btn_reset = self.button("Start again", "Forget the line, the list and the start point")
        self.btn_close = self.button("Close")
        r.addWidget(self.btn_reset)
        r.addStretch()
        r.addWidget(self.btn_close)
        outer.addLayout(r)

        self.fill_layer_combo(self.cb_out, "point", "New temporary layer “Chainage & offset points”")
        self._btn_tool = ((self.btn_pick, self._pick), (self.btn_draw, self._draw),
                          (self.btn_startpick, self._startpick), (self.btn_measure, self._measure))
        for btn, tool in self._btn_tool:
            btn.toggled.connect(lambda on, b=btn, t=tool: self._tool_toggled(t, b, on))
            tool.deactivated.connect(lambda b=btn: b.setChecked(False))
        self.cb_unit.currentIndexChanged.connect(lambda *_: self._unit_changed())
        self.sp_c.valueChanged.connect(self._c_edited)
        self.sp_o.valueChanged.connect(self._o_edited)
        self.sp_c.lineEdit().returnPressed.connect(self.sp_o.setFocus)
        self.sp_o.lineEdit().returnPressed.connect(lambda: self.add_row())
        self.rb_left.toggled.connect(lambda *_: self._refresh())
        self.btn_add.clicked.connect(lambda *_: self.add_row())
        self.btn_paste.clicked.connect(lambda *_: self.paste_list())
        self.btn_sel.clicked.connect(lambda *_: self.use_selected())
        self.btn_first.clicked.connect(lambda *_: self._first_end())
        self.btn_flip.toggled.connect(self._flip_toggled)
        self.btn_del.clicked.connect(lambda *_: self._delete_selected())
        self.btn_copy.clicked.connect(lambda *_: self._copy())
        self.btn_clear.clicked.connect(lambda *_: self._clear_rows())
        self.btn_create.clicked.connect(lambda *_: self.create())
        self.btn_reset.clicked.connect(lambda *_: self.reset())
        self.btn_close.clicked.connect(lambda *_: self.close())
        self.table.itemSelectionChanged.connect(self._on_table_sel)
        self.chk_preview.toggled.connect(lambda *_: self._refresh())
        self.btn_zoom_all.clicked.connect(lambda *_: self._zoom_preview())
        self.tabs.currentChanged.connect(self._tab_changed)
        fit_dialog(self, 400, 440, corner=True)           # compact, top-right: the map stays free
        add_banner(self, "chainage_offset", "<b>1.</b> Choose the line. &nbsp; <b>2.</b> Say where the chainage starts. "
                   "&nbsp; <b>3.</b> <b>Measure</b> a clicked point <i>or</i> <b>place</b> a point from typed distances. "
                   "&nbsp; <b>4.</b> Create the points.")

    def _tool_toggled(self, tool, btn, on):
        if on:
            for b, _t in self._btn_tool:
                if b is not btn:
                    b.blockSignals(True)
                    b.setChecked(False)
                    b.blockSignals(False)
            self.use_tool(tool)
            hint = {id(self._pick): "Click the reference line on the map.",
                    id(self._draw): "Click the start point, then the end point of the line.",
                    id(self._startpick): "Click the starting point of the line.",
                    id(self._measure): "Click the points to measure – each click adds one to the list."}
            self.lbl_status.setText(hint[id(tool)])
        else:
            self.release_tool(tool)

    def _tab_changed(self, i):
        if i != 0 and self.btn_measure.isChecked():
            self.btn_measure.setChecked(False)
        self._refresh()

    # ==================================================================
    # units / typed inputs
    # ==================================================================
    def _unit_changed(self):
        self.unit = self.cb_unit.currentData()
        self._busy = True
        try:
            self.set_unit_suffix(self.sp_c, self.sp_o)
            self.sp_c.setValue(oc.from_m(self.c_m, self.unit))
            self.sp_o.setValue(oc.from_m(self.o_m, self.unit))
        finally:
            self._busy = False
        self._refresh()

    def _c_edited(self, v):
        if not self._busy:
            self.c_m = oc.to_m(v, self.unit)
            self._refresh()

    def _o_edited(self, v):
        if not self._busy:
            self.o_m = oc.to_m(v, self.unit)
            self._refresh()

    def _side(self):
        return oc.LEFT if self.rb_left.isChecked() else oc.RIGHT

    # ==================================================================
    # the reference line and its start
    # ==================================================================
    def _on_picked(self, layer, fid, click):
        self._set_base_from_feature(layer, layer.getFeature(fid), click)

    def use_selected(self):
        layer = self.iface.activeLayer()
        if not isinstance(layer, QgsVectorLayer) or QgsWkbTypes.geometryType(layer.wkbType()) != GEOM_LINE:
            self.status("Click a line layer in the Layers panel first.", WARNING, self.lbl_base)
            return
        if layer.selectedFeatureCount() != 1:
            self.status("Select exactly one line (%d selected)." % layer.selectedFeatureCount(), WARNING, self.lbl_base)
            return
        self._set_base_from_feature(layer, layer.selectedFeatures()[0], None)

    def _set_base_from_feature(self, layer, feat, click):
        g = feat.geometry()
        parts = g.asMultiPolyline() if g.isMultipart() else [g.asPolyline()]
        parts = [p for p in parts if len(p) >= 2]
        if not parts:
            self.status("That feature has no usable line.", WARNING, self.lbl_base)
            return
        if click is not None:
            def near(part):
                return min(point_segment_distance((click.x(), click.y()), (a.x(), a.y()), (b.x(), b.y()))[0]
                           for a, b in zip(part, part[1:]))
            part = min(parts, key=near)
        else:
            part = max(parts, key=lambda p: sum(a.distance(b) for a, b in zip(p, p[1:])))
        self._set_base(list(part), layer.crs(), "%s #%d" % (layer.name(), feat.id()))

    def _on_drawn(self, a, b):
        self._set_base([a, b], self.canvas.mapSettings().destinationCrs(), "drawn line")

    def _set_base(self, pts, crs, label):
        self.btn_pick.setChecked(False)
        self.btn_draw.setChecked(False)
        self.base = {"pts": pts, "crs": crs, "label": label}
        self.start = None
        self.flip = False
        self.btn_flip.blockSignals(True)
        self.btn_flip.setChecked(False)
        self.btn_flip.blockSignals(False)
        if not self._make_frame():
            self.base = None
        self._refresh()
        if self.base is not None and self.tabs.currentIndex() == 0:
            self.btn_measure.setChecked(True)            # ready for the next click: no extra button press
        self.raise_()
        self.activateWindow()
        if self.tabs.currentIndex() == 1:
            self.sp_c.setFocus()
            self.sp_c.selectAll()

    def _make_frame(self):
        b = self.base
        try:
            self._frame_crs = make_frame(b["crs"], b["pts"][0])
            xf = xform(b["crs"], self._frame_crs)
            self._pts_m = [(q.x(), q.y()) for q in (xf.transform(p) for p in b["pts"])]
            return True
        except Exception as ex:
            log(TITLE, "frame failed: %s" % traceback.format_exc())
            self.status("Could not set up a metric frame for this line: %s" % ex, CRITICAL, self.lbl_base)
            self._frame_crs, self._pts_m = None, []
            return False

    def _line(self):
        pts = list(self._pts_m)
        if self.flip:
            pts.reverse()
        return pts

    def _frame_pt(self, map_pt):
        q = xform(self.canvas.mapSettings().destinationCrs(), self._frame_crs).transform(QgsPointXY(map_pt))
        return (q.x(), q.y())

    def _start_chainage(self):
        """Chainage (along the current direction) of the starting point; 0 when the line's first end is used."""
        if self.start is None:
            return 0.0
        return sc.locate_point(self._line(), self._frame_pt(self.start))[0]

    def _on_start(self, p):
        self.btn_startpick.setChecked(False)
        if self.base is None or self._frame_crs is None:
            self.status("Step 1 first: choose the reference line.", WARNING, self.lbl_base)
            return
        self.start = QgsPointXY(p)
        try:                                     # the line runs AWAY from the start: use the nearer end as the origin
            line = self._pts_m
            c = sc.locate_point(line, self._frame_pt(self.start))[0]
            auto = c > sc.path_length(line) / 2.0
            self.flip = auto
            self.btn_flip.blockSignals(True)
            self.btn_flip.setChecked(auto)
            self.btn_flip.blockSignals(False)
        except Exception:
            log(TITLE, traceback.format_exc())
        self._refresh()

    def _first_end(self):
        self.start = None
        self._refresh()

    def _flip_toggled(self, on):
        self.flip = bool(on)
        self._refresh()

    # ==================================================================
    # the list
    # ==================================================================
    def _on_measure(self, p):
        if self.base is None or self._frame_crs is None:
            self.status("Step 1 first: choose the reference line.", WARNING, self.lbl_base)
            return
        self.rows.append({"kind": "clicked", "pt": QgsPointXY(p)})
        self._refresh()
        self.table.selectRow(len(self.rows) - 1)

    def _on_table_sel(self):
        self._refresh()
        if not self.chk_zoom_sel.isChecked() or self._frame_crs is None:
            return
        sel = sorted({i.row() for i in self.table.selectedIndexes()})
        if sel and sel[0] < len(self.res):
            r = self.res[sel[0]]
            g = QgsGeometry.fromPolylineXY([QgsPointXY(*r["foot"]), QgsPointXY(*r["fp"])])
            g.transform(self._to_canvas_xf())
            ext = g.boundingBox()
            ext.grow(max(ext.width(), ext.height(), 10.0) * 0.5)
            self.canvas.setExtent(ext)
            self.canvas.refresh()

    def _zoom_preview(self):
        if self.base is None or self._frame_crs is None:
            return
        pts = list(self._line()) + [r["fp"] for r in self.res] + [r["foot"] for r in self.res]
        if self.tabs.currentIndex() == 1:
            try:
                foot, p = sc.polyline_point(self._line(), self._start_chainage() + self.c_m, self.o_m, self._side())
                pts.extend([foot, p])
            except Exception as _exc:
                logging.getLogger(__name__).debug("%s", _exc)
        g = QgsGeometry.fromMultiPointXY([QgsPointXY(x, y) for x, y in pts])
        g.transform(self._to_canvas_xf())
        ext = g.boundingBox()
        ext.grow(max(ext.width(), ext.height(), 10.0) * 0.15)
        self.canvas.setExtent(ext)
        self.canvas.refresh()

    def _on_hover(self, p):
        """Live preview under the mouse: the sideways line and both distances, before the click."""
        if self.base is None or self._frame_crs is None or self.tabs.currentIndex() != 0 or not self.chk_preview.isChecked():
            return
        try:
            line = self._line()
            fp = self._frame_pt(p)
            chain, off, side, foot, _note = sc.locate_point(line, fp)
            self.draw_lines("draft", [[foot, fp]], ORANGE, 2, True)
            self.lbl_last.setText("<b>Under the mouse</b> (click to add)<br>%s" % self._show_values(
                chain - self._start_chainage(), off, side))
        except Exception as _exc:
            logging.getLogger(__name__).debug("%s", _exc)

    def add_row(self, side=None):
        if self.base is None or self._frame_crs is None:
            self.status("Step 1 first: choose the reference line.", WARNING, self.lbl_base)
            return
        self.rows.append({"kind": "typed", "c": self.c_m, "o": self.o_m, "side": side or self._side()})
        self._refresh()
        self.table.selectRow(len(self.rows) - 1)
        self.sp_c.setFocus()
        self.sp_c.selectAll()

    def paste_list(self):
        if self.base is None:
            self.status("Step 1 first: choose the reference line.", WARNING, self.lbl_base)
            return
        text, ok = QInputDialog.getMultiLineText(
            self, TITLE, "One point per line:   chainage   offset   L or R\n"
                         "Example:   120   30   L      (units: %s; a negative offset flips the side)"
                         % oc.UNIT_NAME[self.unit], "")
        if not ok or not text.strip():
            return
        rows, errors = sc.parse_point_list(text, self._side())
        for c, o, side in rows:
            self.rows.append({"kind": "typed", "c": oc.to_m(c, self.unit), "o": oc.to_m(o, self.unit), "side": side})
        self._refresh()
        if errors:
            QMessageBox.warning(self, TITLE, "%d line(s) were skipped:\n\n%s" % (len(errors), "\n".join(errors[:10])))

    def _compute(self):
        self.res = []
        if self.base is None or self._frame_crs is None:
            return
        line = self._line()
        c0 = self._start_chainage()
        total = sc.path_length(line)
        for r in self.rows:
            if r["kind"] == "clicked":
                fp = self._frame_pt(r["pt"])
                chain, off, side, foot, note = sc.locate_point(line, fp)
                self.res.append({"kind": r["kind"], "c": chain - c0, "o": off, "side": side, "foot": foot, "fp": fp,
                                 "note": note})
            else:
                foot, pt = sc.polyline_point(line, c0 + r["c"], r["o"], r["side"])
                at = c0 + r["c"]
                note = "before the start" if at < 0 else ("beyond the end" if at > total else "")
                self.res.append({"kind": r["kind"], "c": r["c"], "o": r["o"], "side": r["side"], "foot": foot,
                                 "fp": pt, "note": note})

    def _fmt(self, m):
        return "%.3f" % oc.from_m(m, self.unit)

    def _show_values(self, c, o, side):
        side_txt = {"on": "on the line", oc.LEFT: "left of the line", oc.RIGHT: "right of the line"}.get(side, side)
        return ("<b>Chainage (along):</b> %s<br><b>Offset (sideways):</b> %s &nbsp; (%s)" % (
            oc.convert_all(oc.from_m(c, self.unit), self.unit), oc.convert_all(oc.from_m(o, self.unit), self.unit),
            side_txt))

    def _refresh(self, *_):
        if not hasattr(self, "lbl_status"):
            return
        self.lbl_conv.setText("Chainage: %s &nbsp; Offset: %s" % (
            oc.convert_all(oc.from_m(self.c_m, self.unit), self.unit),
            oc.convert_all(oc.from_m(self.o_m, self.unit), self.unit)))
        self.clear_preview()
        if self.base is None or self._frame_crs is None:
            self.lbl_base.setText("No line yet – press <b>Click a line on the map</b> and click it "
                                  "(or <b>Draw a line</b>).")
            self.lbl_last.setText("")
            self.res = []
            self._fill_table()
            return
        try:
            line = self._line()
            total = sc.path_length(line)
            self.lbl_base.setText("<b>Line:</b> %s – %s<br>Chainage starts at: <b>%s</b>. It runs from the "
                                  "<span style='color:#2e7d32'><b>green ●</b></span> towards the "
                                  "<span style='color:#c62828'><b>red ■</b></span>." % (
                                      self.base["label"], fmt_len(total),
                                      "the point you picked" if self.start is not None else "the line's first end"))
            self._compute()
            sel = sorted({i.row() for i in self.table.selectedIndexes()})
            if self.chk_preview.isChecked():
                self.draw_lines("base", [line], CYAN, 4)
                self.add_marker(self._frame_pt(self.start) if self.start is not None else line[0],
                                MK_CIRCLE, GREEN, 14)
                self.add_marker(line[-1], MK_BOX, RED, 14)
                self.draw_lines("ties", [[r["foot"], r["fp"]] for r in self.res], BLUE, 2)
                for r in self.res:
                    self.add_marker(r["fp"], MK_CIRCLE, BLUE, 9, 3)
                for i in sel:
                    if i < len(self.res):
                        self.draw_lines("sel_tie", [[self.res[i]["foot"], self.res[i]["fp"]]], ORANGE, 3)
                        self.add_marker(self.res[i]["fp"], MK_CIRCLE, YELLOW, 18, 4)
                if self.tabs.currentIndex() == 1:                    # the point being typed
                    foot, p = sc.polyline_point(line, self._start_chainage() + self.c_m, self.o_m, self._side())
                    self.draw_lines("draft", [[foot, p]], ORANGE, 2, True)
                    self.add_marker(p, MK_X, ORANGE, 12, 3)
            if self.res:
                k = sel[0] if sel and sel[0] < len(self.res) else len(self.res) - 1
                last = self.res[k]
                self.lbl_last.setText("<b>Point %d</b><br>%s%s" % (
                    k + 1, self._show_values(last["c"], last["o"], last["side"]),
                    "<br><i>%s</i>" % last["note"] if last["note"] else ""))
            else:
                self.lbl_last.setText("Press <b>Click points on the map</b>, then click a point – its chainage "
                                      "and offset appear here.")
            self.lbl_status.setText("%d point(s) in the list." % len(self.res) if self.res else "")
        except ValueError as ex:
            self.lbl_base.setText("<span style='color:#b00020'>%s</span>" % ex)
        except Exception:
            log(TITLE, "preview failed: %s" % traceback.format_exc())
        self._fill_table()

    def _fill_table(self):
        t = self.table
        t.blockSignals(True)
        keep = {i.row() for i in t.selectedIndexes()}
        t.setRowCount(len(self.res))
        for i, r in enumerate(self.res):
            how = "clicked" if r["kind"] == "clicked" else "typed"
            for c, txt in enumerate((str(i + 1), self._fmt(r["c"]), self._fmt(r["o"]),
                                     SIDE_TXT.get(r["side"], r["side"]), how)):
                it = QTableWidgetItem(txt)
                if r["note"]:
                    it.setToolTip(r["note"])
                t.setItem(i, c, it)
        for i in keep:
            if i < t.rowCount():
                t.selectRow(i)
        t.blockSignals(False)
        u = oc.UNIT_LABEL[self.unit]
        t.setHorizontalHeaderLabels(["#", "Chainage (%s)" % u, "Offset (%s)" % u, "Side", "How"])

    def _delete_selected(self):
        rows = sorted({i.row() for i in self.table.selectedIndexes()}, reverse=True)
        for r in rows:
            if r < len(self.rows):
                del self.rows[r]
        self._refresh()

    def _clear_rows(self):
        self.rows = []
        self._refresh()

    def _copy(self):
        if not self.res:
            self.status("The list is empty.", WARNING, self.lbl_status)
            return
        u = oc.UNIT_LABEL[self.unit]
        lines = ["No\tChainage (%s)\tOffset (%s)\tSide\tChainage (m)\tOffset (m)\tNote" % (u, u)]
        for i, r in enumerate(self.res, 1):
            lines.append("%d\t%s\t%s\t%s\t%.3f\t%.3f\t%s" % (
                i, self._fmt(r["c"]), self._fmt(r["o"]), r["side"], r["c"], r["o"], r["note"]))
        QApplication.clipboard().setText("\n".join(lines))
        self.status("Copied %d row(s) to the clipboard." % len(self.res), label=self.lbl_status)

    # ==================================================================
    # output
    # ==================================================================
    def create(self):
        if self.base is None or self._frame_crs is None:
            self.status("Step 1 first: choose the reference line.", WARNING, self.lbl_status)
            return
        if not self.res:
            self.status("The list is empty – click a point on the map, or type distances and press Add point.",
                        WARNING, self.lbl_status)
            return
        target_id = self.cb_out.currentData()
        crs = self.canvas.mapSettings().destinationCrs()
        layer = self.output_layer(target_id, "point", crs, "Chainage & offset points", FIELDS)
        if layer is None:
            self.status("The chosen layer no longer exists.", CRITICAL, self.lbl_status)
            return
        if target_id is None:
            self.fill_layer_combo(self.cb_out, "point", self.cb_out.itemText(0))
        xf = xform(self._frame_crs, layer.crs())
        out = []
        for i, r in enumerate(self.res, 1):
            attrs = {"chainage_m": round(r["c"], 6), "offset_m": round(r["o"], 6), "side": r["side"],
                     "chainage_lk": round(oc.m_to_links(r["c"]), 6), "offset_lk": round(oc.m_to_links(r["o"]), 6),
                     "chainage_ml": round(oc.m_to_metric_links(r["c"]), 6),
                     "offset_ml": round(oc.m_to_metric_links(r["o"]), 6), "note": r["note"]}
            for xy, kind, name in ((r["fp"], "measured" if r["kind"] == "clicked" else "placed", "P%d" % i),
                                   (r["foot"], "foot", "F%d" % i)):
                if kind == "foot" and not self.chk_foot.isChecked():
                    continue
                g = QgsGeometry.fromPointXY(QgsPointXY(*xy))
                g.transform(xf)
                a = dict(attrs)
                a.update({"name": name, "kind": kind})
                out.append((g, a))
        self.write_features(layer, target_id is None, out, "Chainage & offset points")

    def reset(self):
        self.rows = []
        self.base = None
        self.start = None
        self._frame_crs = None
        self._pts_m = []
        self.btn_flip.setChecked(False)
        self._refresh()

    def cleanup(self):
        try:
            self.canvas.destinationCrsChanged.disconnect(self._refresh)
        except Exception as _exc:
            logging.getLogger(__name__).debug("%s", _exc)
        for btn, _t in self._btn_tool:
            btn.blockSignals(True)
            btn.setChecked(False)
            btn.blockSignals(False)
        try:
            self._draw.cleanup()
        except Exception as _exc:
            logging.getLogger(__name__).debug("%s", _exc)
        super().cleanup()
