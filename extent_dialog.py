# -*- coding: utf-8 -*-
"""Reconcile the sum of the individual polygon extents with the dissolved extent.

The recorded 3-decimal extents are adjusted (written to new / chosen attribute fields, with the true extent
kept for auditing) AND - unless switched off - the polygons themselves are adjusted: neighbours exchange a thin
sliver through the boundary they share, so the real area of every polygon equals its adjusted extent while the
dissolved area, and the shared boundaries (no gap, no overlap), stay intact.
"""
import logging
import csv
import math
import os
import traceback

from qgis.PyQt.QtCore import Qt, QTimer
from qgis.PyQt.QtGui import QBrush, QColor, QFont
from qgis.PyQt.QtWidgets import (QAbstractItemView, QApplication, QCheckBox, QComboBox, QDialog,
                                 QDoubleSpinBox, QFileDialog, QGridLayout, QGroupBox, QHBoxLayout, QLabel,
                                 QLineEdit, QMessageBox, QPushButton, QRadioButton, QSpinBox, QTableWidget,
                                 QTableWidgetItem, QVBoxLayout, QWidget)
from qgis.core import QgsField, QgsMessageLog

from . import extent_adjust as ea
from .ui_kit import remember_choice, scroll_wrap
from .edit_session import CRITICAL, EditSession, INFO, SUCCESS, WARNING
from .extent_collect import measure
from . import extent_geom as eg
from .splitter_core import UNITS, ground_scale, make_area_m2, measure_basis
from qgis.core import QgsGeometry

try:                                    # field type: PyQt5 (QVariant) or Qt6 builds (QMetaType)
    from qgis.PyQt.QtCore import QVariant
    _DOUBLE = QVariant.Double
except (ImportError, AttributeError):
    from qgis.PyQt.QtCore import QMetaType
    _DOUBLE = QMetaType.Type.Double

TITLE = "Bhoomi Mitra"
UNIT_KEYS = ["acre", "ha", "sqm"]
UNIT_LABELS = ["acres", "hectares", "m\u00b2"]
GREEN_BG = QColor(232, 245, 233)
GUESS_FIELDS = ("lpm", "label", "plot", "parcel", "survey", "number", "name", "no", "id")


def _log(msg):
    QgsMessageLog.logMessage(msg, TITLE)


class ExtentAdjustDialog(QDialog):
    def __init__(self, iface, layer, parent=None):
        super().__init__(parent)
        self.iface, self.layer = iface, layer
        self.canvas = iface.mapCanvas()
        self.setWindowTitle("Bhoomi Mitra \u2013 match individual extents to the dissolved extent")
        self.setModal(False)
        self._fit_to_screen()
        self.polys, self.by = [], {}
        self.labels = {}
        self.target = 0                  # dissolved extent, thousandths
        self.dissolved_exact = 0.0
        self.diff0 = 0                   # (sum displayed - dissolved) right after analysing
        self.undo = []
        self.ready = False
        self.stale = False
        self._unit = "acre"
        self._scale_cache = None
        self._notes = ""
        self._neigh = {}
        self._writing = False
        self._geom_msg = ""
        self._build_ui()
        try:
            self.layer.geometryChanged.connect(self._geometry_changed)
        except Exception as _exc:
            logging.getLogger(__name__).debug("%s", _exc)
        if self.layer.selectedFeatureCount() or self.layer.featureCount() <= 3000:
            QTimer.singleShot(0, self.analyse)

    # ==================================================================
    def _build_ui(self):
        # everything scrolls inside the window, so it can be small and never hides the map; buttons stay at the bottom
        outer = QVBoxLayout(self)
        outer.setContentsMargins(6, 6, 6, 6)
        body = QWidget()
        root = QVBoxLayout(body)
        root.setContentsMargins(0, 0, 4, 0)
        outer.addWidget(scroll_wrap(body), 1)

        g = QGroupBox("Which polygons?")
        lg = QHBoxLayout(g)
        n = self.layer.selectedFeatureCount()
        self.rb_sel = QRadioButton("Selected polygons (%d)" % n)
        self.rb_all = QRadioButton("Whole layer (%d)" % self.layer.featureCount())
        (self.rb_sel if n else self.rb_all).setChecked(True)
        self.rb_sel.setEnabled(n > 0)
        lg.addWidget(self.rb_sel)
        lg.addWidget(self.rb_all)
        root.addWidget(g)

        s = QGroupBox("Settings (click to show / hide)")
        s.setCheckable(True)
        sv = QVBoxLayout(s)
        sv.setContentsMargins(6, 4, 6, 4)
        sbox = QWidget()
        sv.addWidget(sbox)
        s.toggled.connect(sbox.setVisible)
        gl = QGridLayout(sbox)
        gl.setContentsMargins(0, 0, 0, 0)
        gl.addWidget(QLabel("Extent unit:"), 0, 0)
        self.cb_unit = QComboBox()
        self.cb_unit.addItems(UNIT_LABELS)
        remember_choice(self.cb_unit, "extent_unit")
        gl.addWidget(self.cb_unit, 0, 1)
        gl.addWidget(QLabel("Polygon / LPM number field:"), 0, 2)
        self.cb_field = QComboBox()
        self.cb_field.addItem("<feature id>", None)
        names = [f.name() for f in self.layer.fields()]
        for nm in names:
            self.cb_field.addItem(nm, nm)
        self.cb_field.setCurrentIndex(self._guess_field(names))
        gl.addWidget(self.cb_field, 0, 3)

        self.rb_calc = QRadioButton("Dissolved extent from the geometry")
        self.rb_calc.setChecked(True)
        self.rb_enter = QRadioButton("Use this recorded value:")
        gl.addWidget(self.rb_calc, 1, 0, 1, 2)
        gl.addWidget(self.rb_enter, 1, 2)
        self.sp_diss = QDoubleSpinBox()
        self.sp_diss.setDecimals(3)
        self.sp_diss.setRange(0.0, 1.0e9)
        self.sp_diss.setEnabled(False)
        gl.addWidget(self.sp_diss, 1, 3)
        self.rb_enter.toggled.connect(self.sp_diss.setEnabled)

        gl.addWidget(QLabel("Largest allowed change from the true extent (\u00d7 0.001):"), 2, 0, 1, 2)
        self.sp_dev = QSpinBox()
        self.sp_dev.setRange(1, 10)
        self.sp_dev.setValue(1)
        self.sp_dev.setToolTip("1 = a polygon can only choose between rounding down and rounding up its true "
                               "extent (recommended). Higher values allow bigger, less defensible changes.")
        gl.addWidget(self.sp_dev, 2, 2)
        gl.addWidget(QLabel("Boundary sharing:"), 3, 0)
        self.cb_mode = QComboBox()
        self.cb_mode.addItem("Prefer polygons that share a boundary", "prefer")
        self.cb_mode.addItem("Only polygons that share a boundary", "require")
        self.cb_mode.addItem("Ignore boundaries", "ignore")
        gl.addWidget(self.cb_mode, 3, 1, 1, 2)
        gl.addWidget(QLabel("Boundary tolerance (m):"), 4, 0)
        self.sp_tol = QDoubleSpinBox()
        self.sp_tol.setDecimals(3)
        self.sp_tol.setRange(0.0, 100.0)
        self.sp_tol.setValue(0.05)
        self.sp_tol.setToolTip("Polygons whose edges are closer than this count as sharing a boundary "
                               "(covers hairline gaps).")
        gl.addWidget(self.sp_tol, 4, 1)
        self.chk_pre = QCheckBox("Pre-fill the automatic suggestion")
        self.chk_pre.setChecked(True)
        gl.addWidget(self.chk_pre, 4, 2, 1, 2)
        self.chk_geom = QCheckBox("Also adjust the polygons: neighbours exchange a thin sliver of area so each "
                                  "polygon's real area equals its adjusted extent")
        self.chk_geom.setChecked(True)
        self.chk_geom.setToolTip("Inserts one corner in the middle of a shared side and moves it a few centimetres "
                                 "(the same corner in both neighbours - no gap, no overlap). The total (dissolved) "
                                 "area does not change. Switch off to write only the attribute values.")
        gl.addWidget(self.chk_geom, 5, 0, 1, 4)
        root.addWidget(s)

        row = QHBoxLayout()
        self.btn_analyse = QPushButton("Analyse")
        self.btn_analyse.setDefault(True)
        self.btn_analyse.setStyleSheet("font-weight: bold;")
        row.addWidget(self.btn_analyse)
        row.addStretch()
        root.addLayout(row)

        self.lbl_sum = QLabel("Press \u201cAnalyse\u201d to compare the sum of the individual extents with the "
                              "dissolved extent.")
        self.lbl_sum.setWordWrap(True)
        self.lbl_sum.setTextFormat(Qt.TextFormat.RichText)
        root.addWidget(self.lbl_sum)

        frow = QHBoxLayout()
        self.chk_suit = QCheckBox("Show only the suitable polygons")
        self.chk_suit.setChecked(True)
        self.chk_zoom = QCheckBox("Zoom to the selected polygon")
        self.chk_zoom.setChecked(True)
        frow.addWidget(self.chk_suit)
        frow.addWidget(self.chk_zoom)
        frow.addStretch()
        root.addLayout(frow)

        self.table = QTableWidget(0, 7)
        self.table.setHorizontalHeaderLabels(["Polygon / LPM", "Original extent", "Displayed (3 dp)",
                                              "Proposed extent", "Adjustment", "Direction",
                                              "Shares boundary with"])
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.verticalHeader().setVisible(False)
        self.table.horizontalHeader().setStretchLastSection(True)
        for i, w in enumerate((110, 100, 100, 100, 85, 85)):
            self.table.setColumnWidth(i, w)
        self.table.setMinimumHeight(140)
        root.addWidget(self.table, 1)

        mrow = QHBoxLayout()
        self.btn_auto = QPushButton("Auto Adjust")
        self.btn_auto.setToolTip("Distribute the remaining rounding difference over the most suitable polygons "
                                 "(adjustments you made by hand are kept).")
        self.btn_dec = QPushButton("\u2212 0.001")
        self.btn_inc = QPushButton("+ 0.001")
        self.btn_undo = QPushButton("Undo")
        self.btn_reset = QPushButton("Reset")
        mrow.addWidget(self.btn_auto)
        mrow.addSpacing(12)
        mrow.addWidget(QLabel("Manual, selected polygon:"))
        for b in (self.btn_dec, self.btn_inc, self.btn_undo, self.btn_reset):
            mrow.addWidget(b)
        mrow.addStretch()
        root.addLayout(mrow)

        self.lbl_rem = QLabel("")
        self.lbl_rem.setTextFormat(Qt.TextFormat.RichText)
        f = QFont()
        f.setPointSize(f.pointSize() + 1)
        self.lbl_rem.setFont(f)
        root.addWidget(self.lbl_rem)
        self.lbl_hint = QLabel("")
        self.lbl_hint.setWordWrap(True)
        root.addWidget(self.lbl_hint)

        o = QGroupBox("Recorded in the layer (original data is kept for auditing) \u2013 click to show / hide")
        o.setCheckable(True)
        o.setChecked(False)
        ov = QVBoxLayout(o)
        ov.setContentsMargins(6, 4, 6, 4)
        obox = QWidget()
        obox.setVisible(False)
        ov.addWidget(obox)
        o.toggled.connect(obox.setVisible)
        ol = QGridLayout(obox)
        ol.setContentsMargins(0, 0, 0, 0)
        self.ed_orig = QLineEdit("EXT_ORIG")
        self.ed_adj = QLineEdit("EXT_ADJ")
        self.ed_delta = QLineEdit("EXT_DELTA")
        for i, (t, e) in enumerate((("True (unrounded) extent:", self.ed_orig),
                                    ("Adjusted extent (3 dp):", self.ed_adj),
                                    ("Adjustment applied:", self.ed_delta))):
            ol.addWidget(QLabel(t), 0, i * 2)
            ol.addWidget(e, 0, i * 2 + 1)
        root.addWidget(o)

        self.lbl_val = QLabel("")
        self.lbl_val.setWordWrap(True)
        self.lbl_val.setTextFormat(Qt.TextFormat.RichText)
        root.addWidget(self.lbl_val)

        brow = QHBoxLayout()
        self.btn_csv = QPushButton("Export report (CSV)\u2026")
        self.btn_confirm = QPushButton("Confirm and write to layer")
        self.btn_confirm.setStyleSheet("font-weight: bold;")
        self.btn_close = QPushButton("Close")
        brow.addWidget(self.btn_csv)
        brow.addStretch()
        brow.addWidget(self.btn_confirm)
        brow.addWidget(self.btn_close)
        outer.addLayout(brow)

        self.btn_analyse.clicked.connect(lambda *_: self.analyse())
        self.btn_auto.clicked.connect(lambda *_: self.auto())
        self.btn_inc.clicked.connect(lambda *_: self.manual(1))
        self.btn_dec.clicked.connect(lambda *_: self.manual(-1))
        self.btn_undo.clicked.connect(lambda *_: self.do_undo())
        self.btn_reset.clicked.connect(lambda *_: self.do_reset())
        self.btn_csv.clicked.connect(lambda *_: self.export_csv())
        self.btn_confirm.clicked.connect(lambda *_: self.confirm())
        self.btn_close.clicked.connect(lambda *_: self.close())
        self.chk_suit.toggled.connect(lambda *_: self._fill_table())
        self.table.itemSelectionChanged.connect(self._on_select)
        self._update_buttons()

    def _fit_to_screen(self):
        """Open compact (never taller than the screen) in the top-right corner so the map stays visible."""
        w, h = 600, 520
        try:
            geo = self.iface.mainWindow().screen().availableGeometry()
            w, h = min(w, int(geo.width() * 0.45)), min(h, int(geo.height() * 0.70))
            self.resize(w, h)
            self.move(geo.right() - w - 10, geo.top() + 40)
        except Exception:
            self.resize(w, h)

    def _guess_field(self, names):
        low = [n.lower() for n in names]
        for key in GUESS_FIELDS:
            for i, n in enumerate(low):
                if n == key or (len(key) > 3 and key in n):
                    return i + 1
        return 0

    # ==================================================================
    def _fids(self):
        if self.rb_sel.isChecked():
            return list(self.layer.selectedFeatureIds())
        return [f.id() for f in self.layer.getFeatures()]

    def _metres_per_unit(self):
        if self._scale_cache is None:
            self._scale_cache = 1.0
            for f in self.layer.getFeatures():
                if f.hasGeometry():
                    try:
                        self._scale_cache = math.sqrt(ground_scale(self.layer, f.geometry()))
                    except Exception:
                        self._scale_cache = 1.0
                    break
        return self._scale_cache

    def _msg(self, text, level=SUCCESS, duration=10):
        self.iface.messageBar().pushMessage(TITLE, text, level=level, duration=duration)

    def _geometry_changed(self, *_):
        if self._writing:
            return
        if self.ready and not self.stale:
            self.stale = True
            self.lbl_val.setText("<span style='color:#b00020'>The layer geometry changed after the analysis \u2013 "
                                 "press Analyse again before confirming.</span>")
            self._update_buttons()

    # ==================================================================
    # analyse
    # ==================================================================
    def analyse(self):
        fids = self._fids()
        if not fids:
            self.lbl_sum.setText("No polygons in the chosen scope.")
            return
        self._unit = UNIT_KEYS[self.cb_unit.currentIndex()]
        tol = self.sp_tol.value() / max(self._metres_per_unit(), 1e-12)
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        try:
            data = measure(self.layer, fids, self._unit, self.cb_field.currentData(), tol)
        except Exception as ex:
            QApplication.restoreOverrideCursor()
            _log("analyse failed: %s" % traceback.format_exc())
            self._msg("Analysis failed: %s" % ex, CRITICAL)
            return
        QApplication.restoreOverrideCursor()
        if not data["areas"]:
            self.lbl_sum.setText("None of the chosen features has a polygon geometry.")
            return
        dev = float(self.sp_dev.value())
        self.labels = data["labels"]
        self.polys = [ea.Poly(fid, data["labels"][fid], a, data["neigh"].get(fid, ()), dev)
                      for fid, a in sorted(data["areas"].items())]
        self.by = {p.fid: p for p in self.polys}
        self._neigh = data["neigh"]
        if self.rb_enter.isChecked():
            self.dissolved_exact = self.sp_diss.value() * 1000.0
        else:
            self.dissolved_exact = data["union_area"] * 1000.0
        self.target = ea.round_half_up(self.dissolved_exact)
        self.diff0 = ea.total_disp(self.polys) - self.target
        self.undo = []
        self.ready, self.stale = True, False
        notes = []
        if data["skipped"]:
            notes.append("%d feature(s) without a polygon were skipped." % len(data["skipped"]))
        if data["invalid"]:
            notes.append("%d polygon(s) are invalid (self-intersecting); their extents may be unreliable."
                         % len(data["invalid"]))
        self._notes = " ".join(notes)
        if self.chk_pre.isChecked() and self.diff0 != 0:
            ea.auto_adjust(self.polys, self.target, self.cb_mode.currentData())
        self.lbl_val.setText("")
        self._refresh()

    # ==================================================================
    # adjusting
    # ==================================================================
    def auto(self):
        if not self.ready or self.stale:
            return
        if ea.remaining(self.polys, self.target) == 0:
            self.lbl_hint.setText("The individual extents already add up to the dissolved extent.")
            return
        ch = ea.auto_adjust(self.polys, self.target, self.cb_mode.currentData())
        if ch:
            self.undo.append(ch)
            self.lbl_hint.setText("%d adjustment step(s) made." % len(ch))
        if ea.remaining(self.polys, self.target) != 0:
            self.lbl_hint.setText("No polygon can be adjusted any further within the allowed change from the true "
                                  "extent. Rounding alone cannot close the rest (see the note above).")
        self._refresh()

    def _selected_fid(self):
        rows = self.table.selectionModel().selectedRows() if self.table.selectionModel() else []
        if not rows:
            return None
        it = self.table.item(rows[0].row(), 0)
        return it.data(Qt.ItemDataRole.UserRole) if it is not None else None

    def manual(self, s):
        if not self.ready or self.stale:
            return
        fid = self._selected_fid()
        if fid is None:
            self.lbl_hint.setText("Select a polygon in the list first.")
            return
        p = self.by[fid]
        if not p.can_step(s):
            self.lbl_hint.setText("Polygon %s cannot go further: its extent may differ from the true extent %s by "
                                  "less than %d \u00d7 0.001 (raise the setting and analyse again to allow more)."
                                  % (p.label, ea.fmt_original(p), self.sp_dev.value()))
            return
        self.undo.append([(fid, p.adj)])
        p.adj += s
        self.lbl_hint.setText("")
        self._refresh(keep=fid)

    def do_undo(self):
        if not self.undo:
            return
        ea.undo_changes(self.by, self.undo.pop())
        self._refresh(keep=self._selected_fid())

    def do_reset(self):
        changed = [(p.fid, p.adj) for p in self.polys if p.adj != p.disp]
        if not changed:
            return
        self.undo.append(changed)          # a reset can be undone as well
        ea.reset(self.polys)
        self._refresh(keep=self._selected_fid())

    # ==================================================================
    # display
    # ==================================================================
    def _fmt_unit(self, units, signed=False):
        return (ea.fmt_signed3(units) if signed else ea.fmt3(units))

    def _refresh(self, keep=None):
        self._fill_table(keep)
        self._update_summary()
        self._update_remaining()
        self._update_buttons()

    def _update_summary(self):
        if not self.ready:
            return
        u = UNIT_LABELS[UNIT_KEYS.index(self._unit)]
        d = ea.diagnose(self.polys, self.target, self.dissolved_exact)
        src = "entered" if self.rb_enter.isChecked() else "from the geometry"
        t = ("<b>%d polygons.</b> Sum of the individual extents as displayed: <b>%s</b> %s &nbsp;|&nbsp; "
             "sum of the true extents: %.5f<br>Dissolved extent (%s): <b>%s</b> (true value %.5f)"
             "<br>Difference (individual \u2212 dissolved): <b>%s</b> %s"
             "<br><span style='color:#555'>Measured: %s</span>"
             % (len(self.polys), self._fmt_unit(ea.total_disp(self.polys)), u, d["s_exact"] / 1000.0, src,
                self._fmt_unit(self.target), self.dissolved_exact / 1000.0, ea.fmt_signed3(self.diff0), u, measure_basis(self.layer)))
        warn = []
        if abs(d["geometry_gap"]) > 0.5:
            warn.append("The true extents add up to %s %s %s the dissolved extent: the polygons overlap or leave "
                        "gaps (or the entered value differs from the geometry). Rounding cannot explain that "
                        "\u2013 repair the geometry first (\u201cRemove duplicate nodes / Align shared "
                        "boundaries / Gaps &amp; overlaps\u201d tool), or check the dissolved value."
                        % (ea.fmt3(int(round(abs(d["geometry_gap"])))), u,
                           "more than" if d["geometry_gap"] > 0 else "less than"))
        if abs(self.diff0) > d["rounding_max"] + 1e-9:
            warn.append("Rounding alone can cause at most %.3f %s here (0.0005 per polygon), the difference is %s."
                        % (d["rounding_max"] / 1000.0, u, ea.fmt3(abs(self.diff0))))
        if self._notes:
            warn.append(self._notes)
        for w in warn:
            t += "<br><span style='color:#b36b00'>%s</span>" % w
        self.lbl_sum.setText(t)

    def _update_remaining(self):
        if not self.ready:
            self.lbl_rem.setText("")
            return
        rem = ea.remaining(self.polys, self.target)
        u = UNIT_LABELS[UNIT_KEYS.index(self._unit)]
        col = "#2e7d32" if rem == 0 else "#b00020"
        n = sum(1 for p in self.polys if p.adj != p.disp)
        self.lbl_rem.setText(
            "Sum of adjusted extents <b>%s</b> \u2212 dissolved extent <b>%s</b> = "
            "<b style='color:%s'>remaining difference %s %s%s</b> &nbsp;(%d polygon(s) adjusted)"
            % (ea.fmt3(ea.total_adj(self.polys)), ea.fmt3(self.target), col, ea.fmt_signed3(rem), u,
               " \u2713" if rem == 0 else "", n))

    def _update_buttons(self):
        ok = self.ready and not self.stale
        rem = ea.remaining(self.polys, self.target) if ok else 1
        for b in (self.btn_auto, self.btn_inc, self.btn_dec, self.btn_reset, self.btn_csv):
            b.setEnabled(ok)
        self.btn_undo.setEnabled(ok and bool(self.undo))
        self.btn_confirm.setEnabled(ok and rem == 0)

    def _rows(self):
        mode = self.cb_mode.currentData()
        if self.chk_suit.isChecked():
            return ea.suitable(self.polys, self.diff0, mode)
        return ea.all_ranked(self.polys, self.diff0, mode)

    def _fill_table(self, keep=None):
        self.table.blockSignals(True)
        self.table.setRowCount(0)
        if not self.ready:
            self.table.blockSignals(False)
            return
        bold = QFont()
        bold.setBold(True)
        grey = QBrush(QColor(130, 130, 130))
        sel_row = None
        for p, direction, _cost in self._rows():
            changed = p.adj != p.disp
            names = sorted(self.labels.get(n, str(n)) for n in p.neigh)
            neigh_txt = ", ".join(names)
            if len(neigh_txt) > 70:
                neigh_txt = neigh_txt[:67] + "\u2026"
            texts = [
                p.label, ea.fmt_original(p), ea.fmt3(p.disp), ea.fmt3(p.adj),
                ea.fmt_signed3(p.delta) if changed else "\u2013",
                ("Increase" if direction > 0 else "Decrease") if changed
                else "(%s)" % ("Increase" if direction > 0 else "Decrease"),
                neigh_txt if names else "no common boundary",
            ]
            r = self.table.rowCount()
            self.table.insertRow(r)
            for c, tx in enumerate(texts):
                it = QTableWidgetItem(tx)
                if c == 0:
                    it.setData(Qt.ItemDataRole.UserRole, p.fid)
                if c == 1:
                    it.setToolTip("True extent: %.6f" % (p.x / 1000.0))
                if c == 6:
                    it.setToolTip(", ".join(names) if names else "This polygon touches no other polygon")
                if changed:
                    it.setBackground(QBrush(GREEN_BG))
                    if c in (3, 4, 5):
                        it.setFont(bold)
                elif c in (3, 4, 5):
                    it.setForeground(grey)
                self.table.setItem(r, c, it)
            if keep is not None and p.fid == keep:
                sel_row = r
        self.table.blockSignals(False)
        if sel_row is not None:
            self.table.selectRow(sel_row)

    def _on_select(self):
        fid = self._selected_fid()
        if fid is None or not self.chk_zoom.isChecked():
            return
        try:
            self.canvas.zoomToFeatureIds(self.layer, [fid])
            self.canvas.flashFeatureIds(self.layer, [fid])
        except Exception:
            _log("zoom failed: %s" % traceback.format_exc())

    # ==================================================================
    # report + write
    # ==================================================================
    def export_csv(self):
        if not self.ready:
            return
        path, _f = QFileDialog.getSaveFileName(self, "Export extent report", "extent_adjustment_report.csv",
                                               "CSV (*.csv)")
        if not path:
            return
        u = UNIT_LABELS[UNIT_KEYS.index(self._unit)]
        try:
            with open(path, "w", newline="", encoding="utf-8-sig") as fh:
                w = csv.writer(fh)
                w.writerow(["Extent unit", u])
                w.writerow(["Dissolved extent (3 dp)", ea.fmt3(self.target)])
                w.writerow(["Sum of individual extents as displayed", ea.fmt3(ea.total_disp(self.polys))])
                w.writerow(["Sum of adjusted extents", ea.fmt3(ea.total_adj(self.polys))])
                w.writerow(["Remaining difference", ea.fmt_signed3(ea.remaining(self.polys, self.target))])
                w.writerow([])
                w.writerow(["Polygon / LPM", "Feature id", "Original extent (6 dp)", "Displayed (3 dp)",
                            "Adjusted (3 dp)", "Adjustment", "Direction", "Shares boundary with"])
                for p in self.polys:
                    w.writerow([p.label, p.fid, "%.6f" % (p.x / 1000.0), ea.fmt3(p.disp), ea.fmt3(p.adj),
                                ea.fmt_signed3(p.delta),
                                "Increase" if p.delta > 0 else ("Decrease" if p.delta < 0 else ""),
                                "; ".join(sorted(self.labels.get(n, str(n)) for n in p.neigh))])
            self._msg("Report saved to %s" % os.path.basename(path), INFO, 6)
        except Exception as ex:
            self._msg("Could not save the report: %s" % ex, WARNING)

    def _field_problem(self, name, prec):
        fld = self.layer.fields().field(name)
        if not fld.isNumeric():
            return "Field %s exists but is not numeric." % name
        if prec > 0 and "int" in fld.typeName().lower():
            return "Field %s is an integer field and cannot hold decimals." % name
        return None

    # ==================================================================
    # polygon adjustment
    # ==================================================================
    @staticmethod
    def _to_poly(g):
        parts = g.asMultiPolygon() if g.isMultipart() else [g.asPolygon()]
        out = []
        for rings in parts:
            rr = []
            for r in rings:
                pts = [(q.x(), q.y()) for q in r]
                if len(pts) > 1 and pts[0] == pts[-1]:
                    pts = pts[:-1]
                rr.append(pts)
            if rr:
                out.append(rr)
        return out

    @staticmethod
    def _to_geom(poly, multi):
        from qgis.core import QgsPointXY
        parts = [[[QgsPointXY(x, y) for x, y in r + [r[0]]] for r in rings] for rings in poly]
        if multi or len(parts) > 1:
            return QgsGeometry.fromMultiPolygonXY(parts)
        return QgsGeometry.fromPolygonXY(parts[0])

    def _geometry_plan(self):
        """Work out the new polygon shapes.  Returns (new {fid: QgsGeometry}, message, problems [str]).

        1. neighbours whose corners do not match (a corner on one side only) get the missing corner, so every
           shared stretch is a side of BOTH polygons;
        2. only polygons that do not yet show their adjusted extent move (the rest keep their shape); a thin
           sliver of area is exchanged through the shared boundary, the same new corner in both polygons;
        3. the real areas are measured again and corrected (up to 3 rounds) until every polygon shows its
           adjusted extent."""
        problems = []
        m2 = UNITS[self._unit][1] or 1.0
        area_of = make_area_m2(self.layer.crs())
        old, polys, multi, valid0 = {}, {}, {}, {}
        for p in self.polys:
            f = self.layer.getFeature(p.fid)
            if not f.isValid() or not f.hasGeometry():
                return {}, "", ["polygon %s has no geometry" % p.label]
            old[p.fid] = QgsGeometry(f.geometry())
            valid0[p.fid] = old[p.fid].isGeosValid()
            multi[p.fid] = old[p.fid].isMultipart()
            polys[p.fid] = self._to_poly(old[p.fid])
        lab = {p.fid: p.label for p in self.polys}
        x = {p.fid: p.x for p in self.polys}
        adj = {p.fid: float(p.adj) for p in self.polys}
        per = {}
        for p in self.polys:
            pa = eg.poly_area(polys[p.fid])
            per[p.fid] = pa / p.x if p.x > 0 and pa > 0 else 0.0
        xs = [c for pl in polys.values() for rings in pl for r in rings for c in r]
        span = max(max(c[0] for c in xs) - min(c[0] for c in xs), max(c[1] for c in xs) - min(c[1] for c in xs), 1.0)
        eps = span * 1e-10
        mpu = max(self._metres_per_unit(), 1e-12)
        tol = max(self.sp_tol.value() / mpu, eps * 10.0)
        min_side = 1.5 / mpu
        orig = {fid: eg.copy_poly(pl) for fid, pl in polys.items()}

        # 1. corners missing on one side of a shared boundary
        n_ins = 0
        for a_, ns in self._neigh.items():
            for b_ in ns:
                if a_ < b_ and a_ in polys and b_ in polys:
                    na, nb = eg.split_at_overlaps(polys[a_], polys[b_], tol, eps)
                    n_ins += na + nb

        def edges_of(pl):
            e = {}
            for a_, ns in self._neigh.items():
                for b_ in ns:
                    if a_ < b_ and a_ in pl and b_ in pl:
                        segs = eg.shared_segments(pl[a_], pl[b_], eps)
                        if segs:
                            e[(a_, b_)] = sum(sg[0] for sg in segs)
            return e

        # 2. the first exchange
        transfers, skipped = eg.plan(x, adj, edges_of(polys))
        new = {fid: eg.copy_poly(pl) for fid, pl in polys.items()}
        failed = eg.apply_plan(new, transfers, per, eps, min_side)

        # 3. measure again, correct what is still off
        def measure_now():
            g_ = {fid: self._to_geom(new[fid], multi[fid]) for fid in new}
            return g_, {fid: area_of(g) / m2 * 1000.0 for fid, g in g_.items()}
        geoms_all, now = measure_now()
        for _round in range(3):
            if all(ea.round_half_up(now[f]) == self.by[f].adj for f in now if f not in skipped):
                break
            tr2, sk2 = eg.plan({f: now[f] for f in now}, adj, edges_of(new))
            skipped = sorted(set(skipped) | set(sk2))
            if not tr2:
                break
            failed += eg.apply_plan(new, tr2, per, eps, min_side)
            geoms_all, now = measure_now()

        changed = sorted(f for f in new if new[f] != orig[f])
        if not changed and not skipped:
            return {}, "The real areas already match the adjusted extents - no polygon needed to move.", []
        if skipped:
            problems.append("these polygons only touch their neighbours at a point, or are separated by a gap wider "
                            "than the tolerance, so the change cannot be handed over: %s"
                            % ", ".join(lab[f] for f in skipped[:8]))
        if failed:
            problems.append("no shared boundary line to exchange area through for: %s"
                            % ", ".join(lab[f] for f in sorted(set(failed))[:8]))
        geoms = {fid: geoms_all[fid] for fid in changed}
        # verify: valid, displays the adjusted extent, nothing lost or gained overall, no overlap
        for fid in changed:
            if not geoms[fid].isGeosValid() and valid0[fid]:
                problems.append("polygon %s would become invalid (a corner would cross a boundary)" % lab[fid])
        for fid in now:
            if fid in skipped:
                continue
            shown = ea.round_half_up(now[fid])
            if shown != self.by[fid].adj:
                problems.append("polygon %s would show %s instead of %s" % (
                    lab[fid], ea.fmt3(shown), ea.fmt3(self.by[fid].adj)))
        allg = [geoms.get(fid, old[fid]) for fid in old]
        u_new = QgsGeometry.unaryUnion(allg)
        u_old = QgsGeometry.unaryUnion(list(old.values()))
        tot_new = sum(g.area() for g in allg)
        slack = 1e-9 * max(u_old.area(), 1.0) + n_ins * tol * span
        if u_new.isNull() or abs(u_new.area() - u_old.area()) > slack:
            problems.append("the total outline would change")
        old_excess = abs(sum(g.area() for g in old.values()) - u_old.area())
        if abs(tot_new - u_new.area()) > old_excess + slack:
            problems.append("neighbours would overlap")
        msg = "%d polygon(s) reshaped through shared boundaries" % len(changed)
        if n_ins:
            msg += ", %d missing corner(s) added where neighbours did not share a corner" % n_ins
        return geoms, msg + ".", problems

    def confirm(self):
        if not self.ready or self.stale or ea.remaining(self.polys, self.target) != 0:
            return
        names = [self.ed_orig.text().strip(), self.ed_adj.text().strip(), self.ed_delta.text().strip()]
        precs = (6, 3, 3)
        if not all(names) or len(set(n.lower() for n in names)) != 3:
            self._msg("Give the three fields different, non-empty names.", WARNING)
            return
        try:
            store = (self.layer.dataProvider().storageType() or "").lower()
        except Exception:
            store = ""
        if "shapefile" in store and any(len(n) > 10 for n in names):
            self._msg("Shapefile field names can have at most 10 characters.", WARNING)
            return
        existing = [n for n in names if self.layer.fields().lookupField(n) >= 0]
        for n, pr in zip(names, precs):
            if n in existing:
                prob = self._field_problem(n, pr)
                if prob:
                    self._msg(prob, WARNING)
                    return
        if existing:
            ans = QMessageBox.question(self, TITLE, "The field(s) %s already exist and will be overwritten for %d "
                                       "polygon(s). Continue?" % (", ".join(existing), len(self.polys)))
            if ans != QMessageBox.StandardButton.Yes:
                return
        new_geoms = {}
        if self.chk_geom.isChecked():
            QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
            try:
                new_geoms, gmsg, problems = self._geometry_plan()
            except Exception as ex:
                _log("geometry plan failed: %s" % traceback.format_exc())
                new_geoms, gmsg, problems = {}, "", ["unexpected error: %s" % ex]
            finally:
                QApplication.restoreOverrideCursor()
            if problems:
                ans = QMessageBox.question(
                    self, TITLE, "The polygons could not be adjusted:\n\n\u2022 %s\n\nNo polygon was changed. "
                    "Write only the extent values to the attribute table?" % "\n\u2022 ".join(problems[:6]))
                if ans != QMessageBox.StandardButton.Yes:
                    return
                new_geoms = {}
            self._geom_msg = gmsg if not problems else "Polygons were NOT changed (%s)." % problems[0]
        else:
            self._geom_msg = "Polygons were not changed."
        sess = EditSession(self.layer, "Bhoomi Mitra \u2013 match extents to dissolved extent")
        if not sess.begin():
            self._msg("Could not switch the layer to edit mode.", CRITICAL)
            return
        self._writing = True
        try:
            for fid, g in new_geoms.items():
                if not self.layer.changeGeometry(fid, g):
                    raise RuntimeError("the layer refused the new shape of feature %s" % fid)
            for n, pr in zip(names, precs):
                if self.layer.fields().lookupField(n) < 0:
                    if not self.layer.addAttribute(QgsField(n, _DOUBLE, "double", 20, pr)):
                        raise RuntimeError("the layer cannot add the field %s" % n)
            self.layer.updateFields()
            idx = [self.layer.fields().lookupField(n) for n in names]
            if min(idx) < 0:
                raise RuntimeError("the new fields are not available")
            for p in self.polys:
                self.layer.changeAttributeValue(p.fid, idx[0], round(p.x / 1000.0, 6))
                self.layer.changeAttributeValue(p.fid, idx[1], p.adj / 1000.0)
                self.layer.changeAttributeValue(p.fid, idx[2], (p.adj - p.disp) / 1000.0)
            sess.end(True)
            self._writing = False
            self.stale = bool(new_geoms)
        except Exception as ex:
            sess.end(False)
            self._writing = False
            _log("write failed: %s" % traceback.format_exc())
            self._msg("Could not write the extents: %s" % ex, CRITICAL)
            return
        self._validate(names[1])
        self._update_buttons()

    def _validate(self, adj_name):
        """Read the written values back and compare with the dissolved extent."""
        total = 0
        bad = 0
        for p in self.polys:
            v = self.layer.getFeature(p.fid)[adj_name]
            try:
                total += ea.round_half_up(float(v) * 1000.0)
            except (TypeError, ValueError):
                bad += 1
        u = UNIT_LABELS[UNIT_KEYS.index(self._unit)]
        if bad == 0 and total == self.target:
            self.lbl_val.setText("<span style='color:#2e7d32'><b>\u2713 Validated:</b> the %s values in the layer "
                                 "add up to %s %s = dissolved extent %s %s. %s Review, then "
                                 "save layer edits (Ctrl+Z undoes).</span>"
                                 % (adj_name, ea.fmt3(total), u, ea.fmt3(self.target), u, self._geom_msg))
            self._msg("Extents written and validated (%s = %s %s)." % (ea.fmt3(total), "dissolved extent", u))
        else:
            self.lbl_val.setText("<span style='color:#b00020'><b>Validation failed:</b> the values read back add up "
                                 "to %s, the dissolved extent is %s (%d unreadable value(s)). Press Ctrl+Z to "
                                 "undo.</span>" % (ea.fmt3(total), ea.fmt3(self.target), bad))
            self._msg("Validation failed \u2013 undo the edit (Ctrl+Z) and check the field types.", CRITICAL)

    def closeEvent(self, ev):
        try:
            self.layer.geometryChanged.disconnect(self._geometry_changed)
        except Exception as _exc:
            logging.getLogger(__name__).debug("%s", _exc)
        super().closeEvent(ev)
