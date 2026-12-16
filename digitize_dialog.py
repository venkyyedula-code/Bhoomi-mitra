# -*- coding: utf-8 -*-
"""Digitize - draw POINTS, LINES, CIRCLES, SHAPES and TRIANGLES the AutoCAD way.

Two ways for every object (pick the METHOD at the top of each tab):
  * Click on the map - click the points one after the other; every click is snapped (endpoint, midpoint,
    intersection, nearest, perpendicular, centre) and Ortho can lock 0 / 90 degrees.  The object is made on the last
    click (a line: right-click or Enter).  Backspace takes the last point back, Esc cancels.
  * Type values - lengths / directions / radius / coordinates in meters, Gunter's links or metric links.
"""
import logging
import math
import traceback

from qgis.PyQt.QtCore import QTimer

from qgis.PyQt.QtWidgets import (QComboBox, QDoubleSpinBox, QFormLayout, QGroupBox, QHBoxLayout, QInputDialog, QLabel,
                                 QListWidget, QMessageBox, QPushButton, QSpinBox, QTabWidget, QVBoxLayout, QWidget)
from qgis.core import QgsGeometry, QgsPointXY
from qgis.gui import QgsProjectionSelectionWidget, QgsRubberBand
from .canvas_items import TrackedBand, TrackedMarker

from . import digitize_calc as dc
from . import offsetcalc as oc
from .digitize_tools import CadTool, PointPickTool, TwoPointTool
from .onscreen_input import OnScreenBox
from .edit_session import CRITICAL, WARNING
from qgis.core import QgsVectorLayer, QgsWkbTypes
from .splitter_core import GEOM_LINE, GEOM_POINT, GEOM_POLYGON
from .survey_common import (BLUE, GREEN, MK_BOX, MK_CIRCLE, MK_X, ORANGE, RED, SurveyDialog, fmt_area, fmt_len, log,
                            make_frame, xform)
from .ui_kit import SnapBar, add_banner, fit_dialog, info_label, mode_button, primary, restore_choice

FIELDS = "kind:string(20)&field=detail:string(120)"
TABS = ("point", "line", "circle", "shape", "triangle")
METHODS = {
    "point": [("click", "Click on the map (then type distance and angle)"), ("type", "Type coordinates X, Y")],
    "line": [("click", "Click on the map, type the distances on screen"),
             ("type", "Type length and direction")],
    "circle": [("c_r", "Click the centre, then type the radius on screen"), ("2pt", "Click: two ends of a diameter"),
               ("3pt", "Click: three points on the circle"), ("type", "Type the radius (centre picked on the map)")],
    "shape": [("rect", "Click: rectangle – a corner, then type length and width"),
              ("rrect", "Click: rotated rectangle – base (2 points), then the width"),
              ("poly", "Click: regular polygon – centre, then type the radius"),
              ("type", "Type the sides (first corner picked on the map)")],
    "triangle": [("3pt", "Click: the three corners"), ("base", "Click A and B, then type the two distances on screen"),
                 ("type", "Type the base and the two sides (A picked on the map)")],
}
NEED = {("line", "click"): None, ("circle", "c_r"): 2, ("circle", "2pt"): 2, ("circle", "3pt"): 3,
        ("shape", "rect"): 2, ("shape", "rrect"): 3, ("shape", "poly"): 2, ("triangle", "3pt"): 3}
HINT = {("point", "click"): "Click a point. Then <b>type a distance</b> (and an angle, e.g. <b>20 90</b>) next to it "
                            "to add the next point, or click the next one. Press <b>Create</b> when done.",
        ("line", "click"): "Click the first point, then <b>type the distance</b> on the map and press <b>Enter</b>: a "
                           "circle of that radius shows &ndash; move the mouse to choose the direction and click. "
                           "Or type <b>distance angle</b> (e.g. 25 90). <b>Right-click</b> / Enter on an empty box "
                           "finishes, <b>Backspace</b> goes back.",
        ("circle", "c_r"): "Click the centre, then <b>type the radius</b> on the map and press <b>Enter</b> "
                           "(or just click a point on the circle).",
        ("circle", "2pt"): "Click the two ends of a diameter.",
        ("circle", "3pt"): "Click three points that lie on the circle.",
        ("shape", "rect"): "Click one corner, <b>type length and width</b> (e.g. 30 20), then click on the side the "
                           "rectangle should go (or click the opposite corner).",
        ("shape", "rrect"): "Click the two ends of the base, then a point at the width you want (either side).",
        ("shape", "poly"): "Click the centre, <b>type the radius</b>, then click the direction of the first corner. "
                           "Set the number of sides below.",
        ("triangle", "3pt"): "Click the three corners of the triangle.",
        ("triangle", "base"): "Click A and B (the base). Then <b>type the distance from A</b>, Enter, "
                              "<b>the distance from B</b>, Enter: the triangle shows on <b>both</b> sides &ndash; "
                              "click the side you want."}


class DigitizeDialog(SurveyDialog):
    TITLE = "Bhoomi Mitra – Digitize"

    def __init__(self, iface, parent=None, tab=0):
        super().__init__(iface, parent)
        self.origin = None                  # QgsPointXY (map CRS): first point / centre / corner A
        self.base_b = None                  # QgsPointXY (map CRS): clicked end B of the triangle base
        self.cpts = []                      # clicked points of the object being drawn (map CRS)
        self.hover = None                   # snapped point under the mouse
        self.plist = []                     # points of the Point tab (map CRS)
        self.legs = []                      # [(metres, bearing)] of a typed line
        self._spins = []                    # every distance field (kept in sync with the unit)
        self._ready = False
        self._frame_crs = None
        self._rb_pts = None
        self._pick = PointPickTool(self.canvas)
        self._base2 = TwoPointTool(self.canvas)
        self._cad = CadTool(self.canvas)
        self._tools = (self._pick, self._base2, self._cad)
        self._pick.picked.connect(self._on_origin)
        self._base2.drawn.connect(self._on_base_clicked)
        self._cad.clicked.connect(self._cad_clicked)
        self._cad.moving.connect(self._cad_moving)
        self._cad.finished.connect(self._cad_finished)
        self._cad.undone.connect(self._cad_undo)
        self._cad.cancelled.connect(self._cad_cancel)
        self._mv_timer = QTimer(self)       # mouse moves redraw the preview at most every 30 ms
        self._mv_timer.setSingleShot(True)
        self._mv_timer.setInterval(30)
        self._mv_timer.timeout.connect(self._refresh)
        self.guide = None                   # {"r": metres} (circle to aim on) or {"lw": (L, W)} while the mouse chooses
        self.tri_stage = None               # triangle by base: None / "da" / "db" / "side"
        self.box_mode = None
        self.box = OnScreenBox(self.canvas)             # values are typed ON the map, next to the last point
        self._cad.box = self.box
        self._base2.box = self.box
        self.box.finished.connect(self._cad_finished)
        self.box.entered.connect(self._box_entered)
        self.box.cancelled.connect(self._cad_cancel)
        self.box.backed.connect(self._cad_undo)
        self.destroyed.connect(self.box.deleteLater)
        self._build()
        self._ready = True
        self.tabs.setCurrentIndex(tab)
        self._sync_to_active_layer()
        self._unit_changed()
        self._method_changed()
        try:
            self.iface.currentLayerChanged.connect(self._on_active_layer_changed)
        except Exception as _exc:
            logging.getLogger(__name__).debug("%s", _exc)

    # ==================================================================
    # helpers to build the inputs
    # ==================================================================
    def _dist(self, tip, value=0.0):
        s = self.spin(0.0, 1e8, tip, 4)
        s.setValue(value)
        s.valueChanged.connect(lambda *_: self._refresh())
        self._spins.append(s)
        return s

    def _bearing(self, tip="Direction clockwise from north: 0 = north, 90 = east, 180 = south, 270 = west"):
        s = self.spin(0.0, 360.0, tip, 3)
        s.setSuffix(" °")
        s.setWrapping(True)
        s.valueChanged.connect(lambda *_: self._refresh())
        return s

    def _method_row(self, tab):
        """Two big buttons - 'Click on the map' / 'Type values' - and, under them, the exact method."""
        cb = QComboBox()
        for key, text in METHODS[tab]:
            cb.addItem(text, key)
        restore_choice(cb, "dig_method_" + tab)
        cb.currentIndexChanged.connect(lambda *_: self._method_changed(save=tab))
        self.cb_method[tab] = cb
        b_click = mode_button("\U0001f5b1  Click on the map", "Draw by clicking points on the map (snapping on)")
        b_type = mode_button("\u2328  Type values", "Type the lengths / radius / coordinates - the preview follows")
        b_click.clicked.connect(lambda *_: self._set_input_mode(tab, False))
        b_type.clicked.connect(lambda *_: self._set_input_mode(tab, True))
        self.mode_btns[tab] = (b_click, b_type)
        w = QWidget()
        v = QVBoxLayout(w)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(3)
        r = QHBoxLayout()
        r.addWidget(b_click)
        r.addWidget(b_type)
        v.addLayout(r)
        v.addWidget(cb)
        return w

    def _set_input_mode(self, tab, typed):
        cb = self.cb_method[tab]
        keys = [cb.itemData(i) for i in range(cb.count())]
        if typed:
            want = keys.index("type")
        else:
            click = [i for i, k in enumerate(keys) if k != "type"]
            last = self._last_click.get(tab)
            want = keys.index(last) if last in keys and last != "type" else click[0]
        if cb.currentIndex() != want:
            cb.setCurrentIndex(want)
        self._sync_mode_buttons()

    def _sync_mode_buttons(self):
        for tab, (bc, bt) in self.mode_btns.items():
            cb = self.cb_method[tab]
            typed = cb.currentData() == "type"
            if not typed and cb.currentData():
                self._last_click[tab] = cb.currentData()
            for b, on in ((bc, not typed), (bt, typed)):
                b.blockSignals(True)
                b.setChecked(on)
                b.blockSignals(False)

    def _build(self):
        self.cb_method = {}
        self.mode_btns = {}
        self._last_click = {}
        root = QVBoxLayout(self)
        root.setSpacing(5)
        root.addWidget(SnapBar(ortho=True))

        r = QHBoxLayout()
        r.addWidget(QLabel("Unit:"))
        self.cb_unit = self.unit_combo()
        self.cb_unit.blockSignals(True)                       # meters, Gunter's links, metric links (no chains)
        i = self.cb_unit.findData(oc.CHAINS)
        if i >= 0:
            self.cb_unit.removeItem(i)
        self.cb_unit.blockSignals(False)
        r.addWidget(self.cb_unit)
        r.addStretch()
        root.addLayout(r)

        self.tabs = QTabWidget()
        for name, builder in (("Point", self._tab_point), ("Line", self._tab_line), ("Circle", self._tab_circle),
                              ("Shape", self._tab_shape), ("Triangle", self._tab_triangle)):
            self.tabs.addTab(builder(), name)
        root.addWidget(self.tabs)

        self.g_origin = QGroupBox("Start point")
        r = QHBoxLayout(self.g_origin)
        self.btn_origin = mode_button("✛ Pick on the map", "Click the start point (snapping is used): the first "
                                      "point of the line, the centre of the circle, the first corner of the shape or "
                                      "corner A of the triangle.")
        r.addWidget(self.btn_origin)
        self.lbl_origin = info_label("not picked yet")
        r.addWidget(self.lbl_origin, 1)
        root.addWidget(self.g_origin)

        self.lbl_info = info_label("")
        self.lbl_info.setStyleSheet("QLabel { background: #e8f5e9; border: 1px solid #a5d6a7; padding: 4px; }")
        root.addWidget(self.lbl_info)

        g = QGroupBox("Create")
        r = QHBoxLayout(g)
        r.addWidget(QLabel("Put it in:"))
        self.cb_layer = QComboBox()
        self.cb_layer.setToolTip("A new temporary layer, or an existing layer of the same geometry type")
        r.addWidget(self.cb_layer, 1)
        self.btn_create = primary(QPushButton("✔ Create"))
        r.addWidget(self.btn_create)
        root.addWidget(g)
        r = QHBoxLayout()
        self.btn_clear = self.button("Clear / start again")
        self.btn_close = self.button("Close")
        r.addWidget(self.btn_clear)
        r.addStretch()
        r.addWidget(self.btn_close)
        root.addLayout(r)
        self.lbl_status = info_label("")
        root.addWidget(self.lbl_status)

        self.btn_origin.toggled.connect(self._origin_toggled)
        self.cb_unit.currentIndexChanged.connect(lambda *_: self._unit_changed())
        self.tabs.currentChanged.connect(lambda *_: self._tab_changed())
        self.btn_create.clicked.connect(lambda *_: self.create())
        self.btn_clear.clicked.connect(lambda *_: self.reset())
        self.btn_close.clicked.connect(lambda *_: self.close())
        fit_dialog(self, 480, 600)
        add_banner(self, "digitize2", "<b>1.</b> Choose the method. &nbsp; <b>2.</b> Click on the map (snapping on) or "
                   "type values &ndash; the preview follows. &nbsp; <b>3.</b> The object is made on the last click "
                   "(or press <b>Create</b>).")

    # ---- the five tabs --------------------------------------------------------------
    def _tab_point(self):
        w = QWidget()
        v = QVBoxLayout(w)
        v.addWidget(self._method_row("point"))
        self.hint_point = info_label(HINT[("point", "click")])
        v.addWidget(self.hint_point)
        self.w_point_type = QWidget()
        f = QFormLayout(self.w_point_type)
        self.crs_pt = QgsProjectionSelectionWidget()
        self.crs_pt.setCrs(self.canvas.mapSettings().destinationCrs())
        self.crs_pt.setToolTip("The coordinate system of the X and Y you type")
        self.sp_x = QDoubleSpinBox()
        self.sp_y = QDoubleSpinBox()
        for s, tip in ((self.sp_x, "X / Easting / Longitude"), (self.sp_y, "Y / Northing / Latitude")):
            s.setDecimals(6)
            s.setRange(-1e12, 1e12)
            s.setToolTip(tip)
            s.valueChanged.connect(lambda *_: self._refresh())
        f.addRow("Coordinate system:", self.crs_pt)
        f.addRow("X (East / Lon):", self.sp_x)
        f.addRow("Y (North / Lat):", self.sp_y)
        r = QHBoxLayout()
        self.btn_padd = primary(self.button("Add point"))
        self.btn_ppaste = self.button("Paste a list…", "Many points at once: one per line, 'X Y' or 'X,Y'")
        r.addWidget(self.btn_padd)
        r.addWidget(self.btn_ppaste)
        f.addRow(r)
        v.addWidget(self.w_point_type)
        self.lst_pts = QListWidget()
        self.lst_pts.setMaximumHeight(80)
        v.addWidget(self.lst_pts)
        r = QHBoxLayout()
        self.btn_pundo = self.button("↶ Remove last point")
        r.addWidget(self.btn_pundo)
        r.addStretch()
        v.addLayout(r)
        self.btn_padd.clicked.connect(lambda *_: self._add_typed_point())
        self.btn_ppaste.clicked.connect(lambda *_: self._paste_points())
        self.btn_pundo.clicked.connect(lambda *_: self._cad_undo())
        self.crs_pt.crsChanged.connect(lambda *_: self._refresh_plist())
        return w

    def _tab_line(self):
        w = QWidget()
        v = QVBoxLayout(w)
        v.addWidget(self._method_row("line"))
        self.hint_line = info_label(HINT[("line", "click")])
        v.addWidget(self.hint_line)
        self.w_line_type = QWidget()
        f = QFormLayout(self.w_line_type)
        self.sp_leg = self._dist("Length of the next leg")
        self.sp_leg_b = self._bearing()
        f.addRow("Length:", self.sp_leg)
        f.addRow("Direction:", self.sp_leg_b)
        r = QHBoxLayout()
        self.btn_leg = self.button("+ Add this leg", "Keep this leg and start the next one from its end")
        self.btn_leg_undo = self.button("↶ Remove last leg")
        r.addWidget(self.btn_leg)
        r.addWidget(self.btn_leg_undo)
        f.addRow(r)
        self.lst_legs = QListWidget()
        self.lst_legs.setMaximumHeight(70)
        f.addRow(self.lst_legs)
        v.addWidget(self.w_line_type)
        v.addStretch()
        self.btn_leg.clicked.connect(lambda *_: self._add_leg())
        self.btn_leg_undo.clicked.connect(lambda *_: self._undo_leg())
        return w

    def _tab_circle(self):
        w = QWidget()
        v = QVBoxLayout(w)
        v.addWidget(self._method_row("circle"))
        self.hint_circle = info_label("")
        v.addWidget(self.hint_circle)
        self.w_circle_type = QWidget()
        f = QFormLayout(self.w_circle_type)
        self.sp_rad = self._dist("Radius of the circle")
        f.addRow("Radius:", self.sp_rad)
        v.addWidget(self.w_circle_type)
        f = QFormLayout()
        self.sp_seg = QSpinBox()
        self.sp_seg.setRange(8, 3600)
        self.sp_seg.setValue(1440)
        self.sp_seg.setToolTip("Number of straight pieces the circle is made of (more = rounder)")
        self.sp_seg.valueChanged.connect(lambda *_: self._refresh())
        self.cb_circ = QComboBox()
        self.cb_circ.addItem("Polygon (filled)", "polygon")
        self.cb_circ.addItem("Line (outline only)", "line")
        self.cb_circ.currentIndexChanged.connect(lambda *_: self._tab_changed())
        f.addRow("Smoothness (pieces):", self.sp_seg)
        f.addRow("Create as:", self.cb_circ)
        v.addLayout(f)
        v.addStretch()
        return w

    def _tab_shape(self):
        w = QWidget()
        v = QVBoxLayout(w)
        v.addWidget(self._method_row("shape"))
        self.hint_shape = info_label("")
        v.addWidget(self.hint_shape)
        self.w_shape_type = QWidget()
        f = QFormLayout(self.w_shape_type)
        self.cb_shape = QComboBox()
        self.cb_shape.addItem("Rectangle", "rect")
        self.cb_shape.addItem("Square", "square")
        self.cb_shape.addItem("Regular polygon (equal sides)", "regular")
        self.sp_len = self._dist("Length of the first side")
        self.sp_wid = self._dist("Width (second side)")
        self.sp_side = self._dist("Length of one side")
        self.sp_sb = self._bearing("Direction of the FIRST side, clockwise from north")
        self.cb_turn = QComboBox()
        self.cb_turn.addItem("Right of the first side (clockwise)", "right")
        self.cb_turn.addItem("Left of the first side (anticlockwise)", "left")
        self.lbl_len, self.lbl_wid, self.lbl_side = QLabel("Length:"), QLabel("Width:"), QLabel("Side:")
        f.addRow("Shape:", self.cb_shape)
        for lab, wd in ((self.lbl_len, self.sp_len), (self.lbl_wid, self.sp_wid), (self.lbl_side, self.sp_side)):
            f.addRow(lab, wd)
        f.addRow("First side direction:", self.sp_sb)
        f.addRow("Shape lies:", self.cb_turn)
        v.addWidget(self.w_shape_type)
        self.w_shape_n = QWidget()
        f = QFormLayout(self.w_shape_n)
        f.setContentsMargins(0, 0, 0, 0)
        self.sp_n = QSpinBox()
        self.sp_n.setRange(3, 60)
        self.sp_n.setValue(5)
        self.sp_n.valueChanged.connect(lambda *_: self._refresh())
        f.addRow("Number of sides:", self.sp_n)
        v.addWidget(self.w_shape_n)
        f = QFormLayout()
        self.cb_shape_kind = QComboBox()
        self.cb_shape_kind.addItem("Polygon (filled)", "polygon")
        self.cb_shape_kind.addItem("Lines (outline only)", "line")
        self.cb_shape_kind.currentIndexChanged.connect(lambda *_: self._tab_changed())
        f.addRow("Create as:", self.cb_shape_kind)
        v.addLayout(f)
        v.addStretch()
        self.cb_shape.currentIndexChanged.connect(lambda *_: self._method_changed())
        self.cb_turn.currentIndexChanged.connect(lambda *_: self._refresh())
        return w

    def _tab_triangle(self):
        w = QWidget()
        v = QVBoxLayout(w)
        v.addWidget(self._method_row("triangle"))
        self.hint_triangle = info_label("")
        v.addWidget(self.hint_triangle)
        self.w_tri_base = QWidget()
        f = QFormLayout(self.w_tri_base)
        f.setContentsMargins(0, 0, 0, 0)
        self.sp_base = self._dist("Length of the base line A-B")
        self.sp_base_b = self._bearing("Direction of the base line from A to B, clockwise from north")
        f.addRow("Base length A→B:", self.sp_base)
        f.addRow("Base direction:", self.sp_base_b)
        v.addWidget(self.w_tri_base)
        self.lbl_base = info_label("")
        v.addWidget(self.lbl_base)
        self.w_tri_sides = QGroupBox("Third corner C  (sides measured from A and from B)")
        f = QFormLayout(self.w_tri_sides)
        self.sp_da = self._dist("Distance from A to C")
        self.sp_db = self._dist("Distance from B to C")
        self.cb_side = QComboBox()
        self.cb_side.addItem("Top side of the base (north)", "top")
        self.cb_side.addItem("Bottom side of the base (south)", "bottom")
        self.cb_side.setToolTip("Which side of the base line the triangle is drawn on. For a base running exactly "
                                "north-south, top = east and bottom = west.")
        f.addRow("A → C:", self.sp_da)
        f.addRow("B → C:", self.sp_db)
        f.addRow("Draw on the:", self.cb_side)
        v.addWidget(self.w_tri_sides)
        f = QFormLayout()
        self.cb_tri = QComboBox()
        self.cb_tri.addItem("Polygon (filled)", "polygon")
        self.cb_tri.addItem("Lines (outline only)", "line")
        self.cb_tri.currentIndexChanged.connect(lambda *_: self._tab_changed())
        f.addRow("Create as:", self.cb_tri)
        v.addLayout(f)
        v.addStretch()
        self.cb_side.currentIndexChanged.connect(lambda *_: self._refresh())
        return w

    # ==================================================================
    # state helpers
    # ==================================================================
    def _tab(self):
        return TABS[self.tabs.currentIndex()]

    def _method(self):
        return self.cb_method[self._tab()].currentData()

    def _is_click(self):
        t, m = self._tab(), self._method()
        return (t, m) in NEED or (t, m) in (("point", "click"),)

    def _m(self, spin):
        return oc.to_m(spin.value(), self.unit)

    def _fp(self, p):
        q = xform(self.canvas.mapSettings().destinationCrs(), self._frame_crs).transform(QgsPointXY(p))
        return (q.x(), q.y())

    def _kind(self):
        t = self._tab()
        if t == "point":
            return "point"
        if t == "line":
            return "line"
        if t == "circle":
            return self.cb_circ.currentData()
        if t == "shape":
            return self.cb_shape_kind.currentData()
        return self.cb_tri.currentData()

    def _active_layer_kind(self):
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

    def _sync_to_active_layer(self):
        ak = self._active_layer_kind()
        if ak in ("line", "polygon"):
            for cb in (self.cb_circ, self.cb_shape_kind, self.cb_tri):
                idx = cb.findData(ak)
                if idx >= 0 and cb.currentIndex() != idx:
                    cb.blockSignals(True)
                    cb.setCurrentIndex(idx)
                    cb.blockSignals(False)
        self._fill_layers()

    def _on_active_layer_changed(self, *_):
        if self._closed:
            return
        self._sync_to_active_layer()
        self._refresh()

    def _fill_layers(self):
        self.fill_layer_combo(self.cb_layer, self._kind(), "<New temporary layer>")

    def _unit_changed(self):
        new = self.cb_unit.currentData()
        old = self.unit
        self._busy = True
        try:
            for s in self._spins:
                s.blockSignals(True)
                s.setValue(oc.from_m(oc.to_m(s.value(), old), new))
                s.blockSignals(False)
            self.unit = new
            self.set_unit_suffix(*self._spins)
        finally:
            self._busy = False
        self._refresh_legs()
        self._refresh()

    def _tab_changed(self):
        if not self._ready:
            return
        try:                                              # the Draw button reopens on this tool next time
            from qgis.PyQt.QtCore import QSettings
            QSettings().setValue("acre_polygon_splitter/default/dig_tab", self.tabs.currentIndex())
        except Exception as _exc:
            logging.getLogger(__name__).debug("%s", _exc)
        self._fill_layers()
        self._method_changed()

    def _method_changed(self, save=None):
        if not self._ready:
            return
        if save:
            try:
                from qgis.PyQt.QtCore import QSettings
                QSettings().setValue("acre_polygon_splitter/default/dig_method_" + save,
                                     self.cb_method[save].currentData())
            except Exception as _exc:
                logging.getLogger(__name__).debug("%s", _exc)
        self._sync_mode_buttons()
        self.guide, self.tri_stage, self.box_mode = None, None, None
        self.box.stop()
        t, m = self._tab(), self._method()
        typed = (m == "type")
        self.w_point_type.setVisible(t == "point" and typed)
        self.hint_point.setVisible(t == "point" and not typed)
        self.w_line_type.setVisible(t == "line" and typed)
        self.hint_line.setVisible(t == "line" and not typed)
        self.w_circle_type.setVisible(t == "circle" and typed)
        self.hint_circle.setText(HINT.get(("circle", m), ""))
        self.hint_circle.setVisible(t == "circle" and not typed)
        k = self.cb_shape.currentData()
        self.w_shape_type.setVisible(t == "shape" and typed)
        for lab, wd, on in ((self.lbl_len, self.sp_len, k == "rect"), (self.lbl_wid, self.sp_wid, k == "rect"),
                            (self.lbl_side, self.sp_side, k in ("square", "regular"))):
            lab.setVisible(on)
            wd.setVisible(on)
        self.w_shape_n.setVisible(t == "shape" and (m == "poly" or (typed and k == "regular")))
        self.hint_shape.setText(HINT.get(("shape", m), ""))
        self.hint_shape.setVisible(t == "shape" and not typed)
        self.w_tri_base.setVisible(t == "triangle" and typed)
        self.w_tri_sides.setVisible(t == "triangle" and m in ("base", "type"))
        self.hint_triangle.setText(HINT.get(("triangle", m), ""))
        self.hint_triangle.setVisible(t == "triangle" and m in ("3pt", "base"))
        self.lbl_base.setVisible(t == "triangle" and m == "base")
        # a start point has to be picked only when the values are typed (clicking sets it by itself)
        self.g_origin.setVisible(typed and t != "point")
        self.reset(keep_tool=True)
        self._set_tool()

    def _set_tool(self):
        t, m = self._tab(), self._method()
        want = None
        if (t, m) in NEED or (t, m) == ("point", "click") or (t, m) == ("line", "click"):
            want = self._cad
        elif (t, m) == ("triangle", "base"):
            want = self._base2
        for tool in self._tools:
            if tool is not want and tool is not self._pick:
                self.release_tool(tool)
        if want is not None:
            self.btn_origin.blockSignals(True)
            self.btn_origin.setChecked(False)
            self.btn_origin.blockSignals(False)
            self.release_tool(self._pick)
            self.use_tool(want)
            self.lbl_status.setText("Click on the map.  Backspace = back one point, Esc = cancel.")
        else:
            self.release_tool(self._cad)
            self.release_tool(self._base2)
            if t != "point":
                self.btn_origin.setChecked(self.origin is None)
                if self.origin is not None:
                    self.release_tool(self._pick)

    def _origin_toggled(self, on):
        if on:
            self.use_tool(self._pick)
            self.lbl_status.setText("Click the start point on the map.")
        else:
            self.release_tool(self._pick)

    # ==================================================================
    # map tools
    # ==================================================================
    def _set_origin(self, p):
        self.origin = QgsPointXY(p)
        try:
            self._frame_crs = make_frame(self.canvas.mapSettings().destinationCrs(), self.origin)
        except Exception as ex:
            log(self.TITLE, traceback.format_exc())
            self._frame_crs = None
            self.status("Could not prepare the measuring frame: %s" % ex, CRITICAL, self.lbl_status)
            return False
        self.lbl_origin.setText("<b>%.3f, %.3f</b>" % (self.origin.x(), self.origin.y()))
        return True

    def _on_origin(self, p):
        self.base_b = None
        if self._set_origin(p):
            self.btn_origin.setChecked(False)         # one click is enough; press again to move it
            self.lbl_status.setText("Start point set. Type the measurements.")
        self._refresh()

    def _on_base_clicked(self, a, b):
        if self._set_origin(a):
            self.base_b = QgsPointXY(b)
            self.sp_da.setValue(0.0)
            self.sp_db.setValue(0.0)
            self.tri_stage = "da"
        self._refresh()
        if self.tri_stage == "da":
            self._ask("tri_a", "Distance from A (%s)" % oc.UNIT_LABEL[self.unit], self.origin,
                      "A = first base point. Type, then Enter.")

    def _cad_refs(self):
        self._cad.last = self.cpts[-1] if self.cpts else None
        self._cad.own = [((a.x(), a.y()), (b.x(), b.y())) for a, b in zip(self.cpts, self.cpts[1:])]

    def _cad_moving(self, p):
        self.hover = QgsPointXY(p)
        if (self._tab() != "point" or self.guide) and not self._mv_timer.isActive():
            self._mv_timer.start()

    def _cad_clicked(self, p):
        t, m = self._tab(), self._method()
        if self.tri_stage == "side":
            self._tri_side_clicked(p)
            return
        p = self._apply_guide(p)                       # a click that only gives the DIRECTION of a typed distance
        if p is None:
            return
        self.guide = None
        if t == "point":
            self.plist.append(QgsPointXY(p))
            self._set_origin(p)                        # the measuring frame follows the last point
            self._refresh_plist()
            self._refresh()
            self._ask_next()
            return
        if not self.cpts and not self._set_origin(p):
            return
        self.cpts.append(QgsPointXY(p))
        self._cad_refs()
        need = NEED.get((t, m))
        if need is not None and len(self.cpts) >= need:
            self.box.stop()
            self.create()                              # the last click makes the object
        else:
            self._refresh()
            self._ask_next()

    # ---- typing on the map ---------------------------------------------------------
    def _last_map_point(self):
        if self._tab() == "point":
            return self.plist[-1] if self.plist else None
        return self.cpts[-1] if self.cpts else None

    def _ask(self, mode, prompt, near, hint=""):
        self.box_mode = mode
        self.box.ask(prompt, near, hint)

    def _ask_next(self):
        """Open the typing box that fits what comes next (it sits next to the last point)."""
        self.guide = None
        t, m = self._tab(), self._method()
        last = self._last_map_point()
        u = oc.UNIT_LABEL[self.unit]
        if last is None or not self._is_click():
            self.box_mode = None
            self.box.stop()
            return
        if (t, m) in (("line", "click"), ("point", "click")):
            self._ask("dist", "Distance (%s)" % u, last, "Enter, then click the direction  -  or type: distance angle")
        elif (t, m) == ("circle", "c_r") and len(self.cpts) == 1:
            self._ask("radius", "Radius (%s)" % u, last, "Enter = make the circle")
        elif (t, m) == ("shape", "poly") and len(self.cpts) == 1:
            self._ask("pradius", "Radius to a corner (%s)" % u, last, "Enter, then click the first corner's direction")
        elif (t, m) == ("shape", "rect") and len(self.cpts) == 1:
            self._ask("lw", "Length  Width (%s)" % u, last, "e.g. 30 20 (one number = square), then click")
        else:
            self.box_mode = None
            self.box.stop()

    def _polar_map(self, last, dist_m, bearing):
        crs = self.canvas.mapSettings().destinationCrs()
        fr = make_frame(crs, QgsPointXY(last))
        x, y = dc.polar((0.0, 0.0), dist_m, bearing)
        return xform(fr, crs).transform(QgsPointXY(x, y))

    def _box_entered(self, text):
        mode = self.box_mode
        vals = dc.parse_values(text)
        if mode is None or not vals or vals[0] <= 0:
            self.lbl_status.setText("Type a number larger than zero (for example 25).")
            return
        d = oc.to_m(vals[0], self.unit)
        last = self._last_map_point()
        if mode in ("dist", "radius", "pradius"):
            if len(vals) >= 2 or mode == "radius":             # a radius needs no direction: east of the centre
                bearing = vals[1] if len(vals) >= 2 else 90.0
                try:
                    pt = self._polar_map(last, d, bearing)
                except Exception as ex:
                    log(self.TITLE, traceback.format_exc())
                    self.status("Could not place the point: %s" % ex, CRITICAL, self.lbl_status)
                    return
                self.guide = None
                self.box.stop()
                self._cad_clicked(pt)
                return
            self.guide = {"r": d}
            self.box.stop()
            self.lbl_status.setText("Move the mouse to choose the direction, then click.  Esc = cancel.")
            self._refresh()
        elif mode == "lw":
            w = oc.to_m(vals[1], self.unit) if len(vals) >= 2 and vals[1] > 0 else d
            self.guide = {"lw": (d, w)}
            self.box.stop()
            self.lbl_status.setText("Move the mouse to the side you want and click.  Esc = cancel.")
            self._refresh()
        elif mode == "tri_a":
            self.sp_da.setValue(vals[0])
            self.tri_stage = "db"
            b = self.base_b
            self._ask("tri_b", "Distance from B (%s)" % oc.UNIT_LABEL[self.unit], b, "B = second base point.")
            self._refresh()
        elif mode == "tri_b":
            self.sp_db.setValue(vals[0])
            self.box.stop()
            top, _e = self._tri_apex("top")
            if top is None:
                self.lbl_status.setText("<span style='color:#b71c1c'>%s</span>" % (_e or "").capitalize())
                self.tri_stage = "da"
                self._ask("tri_a", "Distance from A (%s)" % oc.UNIT_LABEL[self.unit], self.origin,
                          (_e or "Those distances do not make a triangle.") + " Type again.")
                return
            self.tri_stage = "side"
            self.use_tool(self._cad)
            self._cad.last = None
            self.lbl_status.setText("The triangle shows on both sides: click the side you want.  Esc = cancel.")
            self._refresh()

    def _guided_frame(self, h, last):
        """The hover point (frame metres) the typed distance / size turns it into, or None."""
        g = self.guide
        if not g:
            return None
        if "r" in g:
            return dc.on_circle(last, g["r"], h)
        if "lw" in g:
            return dc.corner_toward(last, g["lw"][0], g["lw"][1], h)
        return None

    def _apply_guide(self, p):
        g = self.guide
        if not g:
            return p
        last = self._last_map_point()
        if last is None or self._frame_crs is None:
            return p
        q = self._guided_frame(self._fp(p), self._fp(last))
        if q is None:
            return None
        return xform(self._frame_crs, self.canvas.mapSettings().destinationCrs()).transform(QgsPointXY(q[0], q[1]))

    def _tri_apex(self, side):
        p = xform(self.canvas.mapSettings().destinationCrs(), self._frame_crs).transform(self.base_b)
        return dc.triangle_apex((0.0, 0.0), (p.x(), p.y()), self._m(self.sp_da), self._m(self.sp_db), side)

    def _tri_side_clicked(self, p):
        try:
            bp = xform(self.canvas.mapSettings().destinationCrs(), self._frame_crs).transform(self.base_b)
            side = dc.triangle_side_name((0.0, 0.0), (bp.x(), bp.y()), self._fp(p))
        except Exception:
            side = None
        if side is None:
            return
        i = self.cb_side.findData(side)
        if i >= 0:
            self.cb_side.setCurrentIndex(i)
        self.create()

    def _draw_guide(self):
        """The temporary circle of a typed distance (and nothing else when there is none)."""
        self.draw_lines("guide", [], BLUE)
        g = self.guide
        last = self._last_map_point()
        if g and "r" in g and last is not None and self._frame_crs is not None:
            try:
                ring = dc.circle_ring(self._fp(last), g["r"], 96)
                self.draw_lines("guide", [ring + [ring[0]]], BLUE, 2, True)
            except Exception as _exc:
                logging.getLogger(__name__).debug("%s", _exc)

    def _cad_finished(self):
        t, m = self._tab(), self._method()
        if (t, m) == ("line", "click") and len(self.cpts) >= 2:
            self.create()
        elif t == "point":
            self.status("Press Create to save the %d point(s)." % len(self.plist), label=self.lbl_status)

    def _cad_undo(self):
        self.guide = None
        if self.tri_stage:
            self.reset(keep_tool=True)
            return
        if self._tab() == "point":
            if self.plist:
                self.plist.pop()
            self._refresh_plist()
        elif self.cpts:
            self.cpts.pop()
            if not self.cpts:
                self.origin, self._frame_crs = None, None
            self._cad_refs()
        self._refresh()
        self._ask_next()

    def _cad_cancel(self):
        self.reset(keep_tool=True)

    # ==================================================================
    # points tab
    # ==================================================================
    def _xf_pt(self):
        return xform(self.crs_pt.crs(), self.canvas.mapSettings().destinationCrs())

    def _add_typed_point(self):
        try:
            p = self._xf_pt().transform(QgsPointXY(self.sp_x.value(), self.sp_y.value()))
        except Exception as ex:
            self.status("Could not use these coordinates: %s" % ex, WARNING, self.lbl_status)
            return
        self.plist.append(QgsPointXY(p))
        self._refresh_plist()
        self._refresh()

    def _paste_points(self):
        text, ok = QInputDialog.getMultiLineText(
            self, self.TITLE, "One point per line:   X Y   (or  X,Y  or  X;Y)\nIn the coordinate system chosen "
                              "above.", "")
        if not ok or not text.strip():
            return
        bad = []
        xf = self._xf_pt()
        for i, line in enumerate(text.splitlines(), 1):
            parts = [q for q in line.replace(";", " ").replace(",", " ").replace("\t", " ").split() if q]
            if not parts:
                continue
            try:
                self.plist.append(QgsPointXY(xf.transform(QgsPointXY(float(parts[0]), float(parts[1])))))
            except Exception:
                bad.append("line %d: %s" % (i, line.strip()[:40]))
        self._refresh_plist()
        self._refresh()
        if bad:
            QMessageBox.warning(self, self.TITLE, "%d line(s) were skipped:\n\n%s" % (len(bad), "\n".join(bad[:10])))

    def _refresh_plist(self):
        self.lst_pts.clear()
        try:
            back = xform(self.canvas.mapSettings().destinationCrs(), self.crs_pt.crs())
            for i, p in enumerate(self.plist, 1):
                q = back.transform(p)
                self.lst_pts.addItem("%d.  %.6f,  %.6f" % (i, q.x(), q.y()))
        except Exception as _exc:
            logging.getLogger(__name__).debug("%s", _exc)

    # ==================================================================
    # typed line legs
    # ==================================================================
    def _add_leg(self):
        m = self._m(self.sp_leg)
        if m <= 0:
            self.status("Type a length larger than zero first.", WARNING, self.lbl_status)
            return
        self.legs.append((m, self.sp_leg_b.value()))
        self.sp_leg.setValue(0.0)
        self._refresh_legs()
        self._refresh()

    def _undo_leg(self):
        if self.legs:
            m, b = self.legs.pop()
            self.sp_leg.setValue(oc.from_m(m, self.unit))
            self.sp_leg_b.setValue(b)
        self._refresh_legs()
        self._refresh()

    def _refresh_legs(self):
        self.lst_legs.clear()
        for i, (m, b) in enumerate(self.legs, 1):
            self.lst_legs.addItem("%d.  %.3f %s  at  %.2f°" % (i, oc.from_m(m, self.unit),
                                                                  oc.UNIT_LABEL[self.unit], b))

    # ==================================================================
    # the geometry
    # ==================================================================
    def _compute(self, hover=False):
        """(kind, points [(x, y)] in frame metres, closed?, detail, info html); kind None = nothing to draw yet."""
        if self._is_click():
            return self._compute_click(hover)
        return self._compute_typed()

    def _compute_click(self, hover):
        t, m = self._tab(), self._method()
        if self._frame_crs is None or not self.cpts:
            return None, None, False, "", "Click the first point on the map."
        pts = [self._fp(p) for p in self.cpts]
        if hover and self.hover is not None and len(pts) < (NEED.get((t, m)) or 10 ** 6):
            h = self._fp(self.hover)
            g = self._guided_frame(h, pts[-1])
            pts.append(g if g is not None else h)
        n = len(pts)
        if t == "line":
            if n < 2:
                return None, None, False, "", "Click the next point (right-click or Enter = finish)."
            return "line", pts, False, "line, %d point(s)" % n, "Length <b>%s</b>" % fmt_len(dc.length_of(pts))
        if t == "circle":
            if n < 2:
                return None, None, False, "", "Click the second point."
            if m == "c_r":
                c, r = pts[0], math.hypot(pts[1][0] - pts[0][0], pts[1][1] - pts[0][1])
            elif m == "2pt":
                c, r = dc.circle_2pt(pts[0], pts[1])
            else:
                res = dc.circle_3pt(*pts[:3]) if n >= 3 else dc.circle_2pt(pts[0], pts[1])
                if res is None:
                    return None, None, False, "", "<span style='color:#b71c1c'>The three points are in one line.</span>"
                c, r = res
            if r <= 0:
                return None, None, False, "", "The radius is zero."
            ring = dc.circle_ring(c, r, self.sp_seg.value())
            return (self.cb_circ.currentData(), ring, True, "circle, radius %.3f m" % r,
                    "Radius <b>%s</b><br>Circumference %s<br>Area %s" % (
                        fmt_len(r), fmt_len(2 * math.pi * r), fmt_area(math.pi * r * r)))
        if t == "shape":
            if n < 2:
                return None, None, False, "", "Click the second point."
            if m == "rect":
                ring, d = dc.rect_corners(pts[0], pts[1]), "rectangle"
            elif m == "rrect":
                if n < 3:
                    return "line", pts, False, "base", "Click a third point to set the width."
                ring, d = dc.rect_rotated(*pts[:3]), "rotated rectangle"
            else:
                ring, d = dc.polygon_from_centre(pts[0], pts[1], self.sp_n.value()), \
                    "regular %d-gon" % self.sp_n.value()
            if not ring or dc.ring_area(ring) <= 0:
                return None, None, False, "", "The shape has no area yet."
            return self.cb_shape_kind.currentData(), ring, True, d, "Area <b>%s</b><br>Perimeter %s" % (
                fmt_area(dc.ring_area(ring)), fmt_len(dc.length_of(ring + [ring[0]])))
        # triangle, three clicks
        if n < 3:
            return "line", pts, False, "base", "Click the next corner."
        return self._triangle_info(pts[:3])

    def _triangle_info(self, ring, detail="triangle"):
        a, b, c = ring
        ang = dc.triangle_angles(a, b, c)
        sides = (math.hypot(b[0] - a[0], b[1] - a[1]), math.hypot(c[0] - a[0], c[1] - a[1]),
                 math.hypot(c[0] - b[0], c[1] - b[1]))
        area = dc.ring_area(ring)
        info = ("Sides: A–B <b>%s</b> &nbsp; A–C %s &nbsp; B–C %s<br>Angles: A %s &nbsp; B %s &nbsp; "
                "C %s<br>Area <b>%s</b>" % (fmt_len(sides[0]), fmt_len(sides[1]), fmt_len(sides[2]), oc.dms(ang[0]),
                                           oc.dms(ang[1]), oc.dms(ang[2]), fmt_area(area)))
        return self.cb_tri.currentData(), ring, True, "%s, base %.3f m" % (detail, sides[0]), info

    def _compute_typed(self):
        t = self._tab()
        o = (0.0, 0.0)
        if t == "point":
            return None, None, False, "", ""
        if t == "line":
            legs = list(self.legs)
            if self._m(self.sp_leg) > 0:
                legs.append((self._m(self.sp_leg), self.sp_leg_b.value()))
            if not legs:
                return None, None, False, "", "Type a length and a direction (then <b>Add this leg</b> for more legs)."
            pts = dc.polyline(o, legs)
            return "line", pts, False, "line, %d leg(s)" % len(legs), "Total length: <b>%s</b>" % fmt_len(
                dc.length_of(pts))
        if t == "circle":
            r = self._m(self.sp_rad)
            if r <= 0:
                return None, None, False, "", "Type the radius."
            ring = dc.circle_ring(o, r, self.sp_seg.value())
            return (self.cb_circ.currentData(), ring, True, "circle, radius %.3f m" % r,
                    "Radius <b>%s</b><br>Circumference %s<br>Area %s" % (
                        fmt_len(r), fmt_len(2 * math.pi * r), fmt_area(math.pi * r * r)))
        if t == "shape":
            k = self.cb_shape.currentData()
            b, turn = self.sp_sb.value(), self.cb_turn.currentData()
            if k == "rect":
                L, W = self._m(self.sp_len), self._m(self.sp_wid)
                if L <= 0 or W <= 0:
                    return None, None, False, "", "Type the length and the width."
                ring, d = dc.rectangle(o, L, W, b, turn), "rectangle %.3f x %.3f m" % (L, W)
            else:
                s = self._m(self.sp_side)
                if s <= 0:
                    return None, None, False, "", "Type the side."
                if k == "square":
                    ring, d = dc.rectangle(o, s, s, b, turn), "square, side %.3f m" % s
                else:
                    ring, d = (dc.regular_polygon(o, s, self.sp_n.value(), b, turn),
                               "regular %d-gon, side %.3f m" % (self.sp_n.value(), s))
            return self.cb_shape_kind.currentData(), ring, True, d, "Area <b>%s</b><br>Perimeter %s" % (
                fmt_area(dc.ring_area(ring)), fmt_len(dc.length_of(ring + [ring[0]])))
        # triangle with typed sides: the base typed or clicked
        a = o
        if self._method() == "type":
            base = self._m(self.sp_base)
            if base <= 0:
                return None, None, False, "", "Type the length of the base line."
            bpt = dc.polar(a, base, self.sp_base_b.value())
        else:
            if self.base_b is None or self._frame_crs is None:
                return None, None, False, "", "Click A and then B on the map."
            p = xform(self.canvas.mapSettings().destinationCrs(), self._frame_crs).transform(self.base_b)
            bpt = (p.x(), p.y())
        da, db = self._m(self.sp_da), self._m(self.sp_db)
        c, err = dc.triangle_apex(a, bpt, da, db, self.cb_side.currentData())
        if c is None:
            return None, None, False, "", "<span style='color:#b71c1c'>%s</span>" % err.capitalize()
        return self._triangle_info([a, bpt, c])

    # ==================================================================
    # preview
    # ==================================================================
    def _points_band(self):
        if self._rb_pts is None and not self._closed:
            self._rb_pts = TrackedBand(self.canvas, GEOM_POINT)
            self._rb_pts.setColor(ORANGE)
            self._rb_pts.setWidth(4)
            try:
                self._rb_pts.setIcon(QgsRubberBand.ICON_CIRCLE)
            except Exception as _exc:
                logging.getLogger(__name__).debug("%s", _exc)
            try:
                self._rb_pts.setIconSize(11)
            except Exception as _exc:
                logging.getLogger(__name__).debug("%s", _exc)
        return self._rb_pts

    def _refresh(self, *_):
        if self._busy or not self._ready or self._closed:
            return
        self.clear_markers()
        self.draw_lines("line", [], ORANGE)
        self.draw_ring("poly", [], ORANGE)
        self.draw_ring("poly2", [], BLUE)
        self._draw_guide()
        rb = self._points_band()
        rb.reset(GEOM_POINT)
        t = self._tab()
        if t == "point":
            pts = list(self.plist)
            if self._method() == "type":
                try:
                    pts.append(self._xf_pt().transform(QgsPointXY(self.sp_x.value(), self.sp_y.value())))
                except Exception as _exc:
                    logging.getLogger(__name__).debug("%s", _exc)
            if pts:
                rb.setToGeometry(QgsGeometry.fromMultiPointXY([QgsPointXY(p) for p in pts]), None)
            self.lbl_info.setText("%d point(s) ready." % len(self.plist) if self.plist else
                                  ("Click a point on the map." if self._method() == "click" else
                                   "Type X and Y, then press <b>Add point</b>."))
            return
        if self._frame_crs is None or self.origin is None:
            self.lbl_info.setText("Click the first point on the map." if self._is_click() else
                                  "Pick the start point on the map.")
            return
        self.add_marker((0.0, 0.0), MK_BOX, GREEN, 12)
        if t == "triangle" and self._method() == "base" and self.base_b is not None:
            try:
                p = xform(self.canvas.mapSettings().destinationCrs(), self._frame_crs).transform(self.base_b)
                self.lbl_base.setText("Base A–B: <b>%s</b>" % fmt_len(math.hypot(p.x(), p.y())))
            except Exception as _exc:
                logging.getLogger(__name__).debug("%s", _exc)
        if t == "triangle" and self._method() == "base" and self.tri_stage:
            self._refresh_tri_stage()
            return
        kind, pts, closed, _d, info = self._compute(hover=True)
        self.lbl_info.setText(info)
        if kind is None:
            return
        if kind == "polygon":
            self.draw_ring("poly", pts, ORANGE)
        else:
            self.draw_lines("line", [pts + [pts[0]] if closed else pts], ORANGE)
        if t == "triangle" and len(pts) >= 3:
            self.add_marker(pts[1], MK_CIRCLE, RED, 12)
            self.add_marker(pts[2], MK_X, BLUE, 12)

    def _refresh_tri_stage(self):
        """Triangle by base, while the distances are typed on the map: the base, then BOTH possible triangles."""
        try:
            bp = xform(self.canvas.mapSettings().destinationCrs(), self._frame_crs).transform(self.base_b)
        except Exception:
            return
        a, b = (0.0, 0.0), (bp.x(), bp.y())
        self.draw_lines("line", [[a, b]], ORANGE)
        self.add_marker(b, MK_CIRCLE, RED, 12)
        if self.tri_stage == "side":
            top, _e1 = self._tri_apex("top")
            bot, _e2 = self._tri_apex("bottom")
            if top is not None:
                self.draw_ring("poly", [a, b, top], ORANGE)
                self.add_marker(top, MK_X, BLUE, 12)
            if bot is not None:
                self.draw_ring("poly2", [a, b, bot], BLUE)
                self.add_marker(bot, MK_X, BLUE, 12)
            self.lbl_info.setText("Base <b>%s</b> &nbsp; A&rarr;C <b>%s</b> &nbsp; B&rarr;C <b>%s</b><br>"
                                  "<b>Click the side</b> where the triangle should be made (orange or blue)." % (
                                      fmt_len(math.hypot(*b)), fmt_len(self._m(self.sp_da)),
                                      fmt_len(self._m(self.sp_db))))
        else:
            self.lbl_info.setText("Base A&ndash;B: <b>%s</b>. Type the distances on the map." % fmt_len(math.hypot(*b)))

    # ==================================================================
    def create(self):
        t = self._tab()
        target = self.cb_layer.currentData()
        try:
            if t == "point":
                pts = list(self.plist)
                if not pts and self._method() == "type":
                    self._add_typed_point()
                    pts = list(self.plist)
                if not pts:
                    self.status("Click or type at least one point first.", WARNING, self.lbl_status)
                    return
                layer = self.output_layer(target, "point", self.canvas.mapSettings().destinationCrs(),
                                          "Digitized points", FIELDS)
                if layer is None:
                    self.status("The chosen layer no longer exists.", CRITICAL, self.lbl_status)
                    return
                xf = xform(self.canvas.mapSettings().destinationCrs(), layer.crs())
                items = []
                for p in pts:
                    g = QgsGeometry.fromPointXY(QgsPointXY(p))
                    g.transform(xf)
                    items.append((g, {"kind": "point", "detail": "%.3f, %.3f" % (p.x(), p.y())}))
                n = self.write_features(layer, target is None, items, "Bhoomi Mitra – digitize points")
                if n:
                    self.plist = []
                    self._refresh_plist()
                    self._fill_layers()
                    self._refresh()
                return
            if self._frame_crs is None or self.origin is None:
                self.status("Pick or click the start point on the map first.", WARNING, self.lbl_status)
                return
            need = NEED.get((t, self._method()))
            if need is not None and len(self.cpts) < need:
                self.status("Finish clicking the points first (%d of %d)." % (len(self.cpts), need), WARNING,
                            self.lbl_status)
                return
            kind, pts, closed, detail, _info = self._compute(hover=False)
            if kind is None:
                self.status("Nothing to create yet – complete the measurements.", WARNING, self.lbl_status)
                return
            layer = self.output_layer(target, kind, self.canvas.mapSettings().destinationCrs(),
                                      "Digitized %s" % ("polygons" if kind == "polygon" else "lines"), FIELDS)
            if layer is None:
                self.status("The chosen layer no longer exists.", CRITICAL, self.lbl_status)
                return
            if kind == "polygon":
                g = QgsGeometry.fromPolygonXY([[QgsPointXY(x, y) for x, y in pts + [pts[0]]]])
            else:
                g = QgsGeometry.fromPolylineXY([QgsPointXY(x, y) for x, y in (pts + [pts[0]] if closed else pts)])
            g.transform(xform(self._frame_crs, layer.crs()))
            n = self.write_features(layer, target is None, [(g, {"kind": t, "detail": detail})],
                                    "Bhoomi Mitra – digitize")
        except Exception as ex:
            log(self.TITLE, traceback.format_exc())
            self.status("Could not create it: %s" % ex, CRITICAL, self.lbl_status)
            return
        if n:
            self._fill_layers()
            self.legs = []
            self._refresh_legs()
            if self._is_click() or self._method() == "base":
                self.reset(keep_tool=True, keep_status=True)       # ready for the next object
                self._set_tool()
            else:
                self._refresh()

    def reset(self, keep_tool=False, keep_status=False):
        self.guide = None
        self.tri_stage = None
        self.box_mode = None
        self.box.stop()
        self.cpts = []
        self.hover = None
        self.legs = []
        self._refresh_legs()
        self.origin = None
        self.base_b = None
        self._frame_crs = None
        self._cad_refs()
        self.lbl_origin.setText("not picked yet")
        if hasattr(self, "lbl_base"):
            self.lbl_base.setText("")
        self.clear_preview()
        if self._rb_pts is not None:
            self._rb_pts.reset(GEOM_POINT)
        if not keep_tool:
            self.plist = []
            self._refresh_plist()
        if self._ready:
            self.lbl_info.setText("Click the first point on the map." if self._is_click() else
                                  "Pick the start point on the map.")
        if not keep_tool or (self._ready and self._tab() == "triangle" and self._method() == "base"):
            self._set_tool()                 # (also brings back the base tool after the side click / Esc)

    def set_tab(self, i):
        self.tabs.setCurrentIndex(i)

    def cleanup(self):
        try:
            self.iface.currentLayerChanged.disconnect(self._on_active_layer_changed)
        except Exception as _exc:
            logging.getLogger(__name__).debug("%s", _exc)
        try:
            self._mv_timer.stop()
        except Exception as _exc:
            logging.getLogger(__name__).debug("%s", _exc)
        self.guide, self.tri_stage, self.box_mode = None, None, None
        try:
            self.box.stop()
        except Exception as _exc:
            logging.getLogger(__name__).debug("%s", _exc)
        for b in (self.btn_origin,):
            b.blockSignals(True)
            b.setChecked(False)
            b.blockSignals(False)
        try:
            self._base2.cleanup()
        except Exception as _exc:
            logging.getLogger(__name__).debug("%s", _exc)
        if self._rb_pts is not None:
            try:
                self._rb_pts.reset(GEOM_POINT)
                self.canvas.scene().removeItem(self._rb_pts)
            except Exception as _exc:
                logging.getLogger(__name__).debug("%s", _exc)
            self._rb_pts = None
        super().cleanup()
