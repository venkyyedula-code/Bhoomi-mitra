# -*- coding: utf-8 -*-
"""Print setup window: pick the polygon layer and the LPM numbers, fill the header, press Create layout."""
import logging
import os
import traceback

from qgis.PyQt.QtCore import QSettings, Qt, QTimer
from qgis.PyQt.QtGui import QFont, QFontDatabase
from qgis.PyQt.QtWidgets import (QApplication, QCheckBox, QComboBox, QDialog, QFileDialog, QFontComboBox, QGridLayout,
                                 QGroupBox, QHBoxLayout, QLabel, QLineEdit, QProgressDialog, QPushButton,
                                 QVBoxLayout, QWidget)
from qgis.core import QgsCoordinateReferenceSystem, QgsMessageLog, QgsProject, QgsVectorLayer, QgsWkbTypes
from qgis.gui import QgsProjectionSelectionWidget

from . import offsetcalc as oc
from . import print_calc as pc
from . import print_layout as pl
from . import print_spec as ps
from .splitter_core import GEOM_POLYGON
from . import unit_pref
from .ui_kit import busy_cursor, fit_dialog, info_label, primary, remember_choice, scroll_wrap

TITLE = "Bhoomi Mitra \u2013 Print setup"
_KEY = "acre_polygon_splitter/print/%s"
HISTORY_MAX = 20
# the fonts of the Bhunaksha PDF: Helvetica (node table, date, scale) and Lohit Telugu (all other words).
# The first one installed is the default; others take over when it is missing.
LATIN_FONTS = ("Helvetica", "Arial", "Liberation Sans", "Nimbus Sans", "DejaVu Sans")
TELUGU_FONTS = ("Lohit Telugu", "Lohit-Telugu", "Noto Sans Telugu", "Gautami", "Nirmala UI", "Pothana2000")


def _installed_fonts():
    try:
        return set(QFontDatabase.families())          # Qt6
    except TypeError:
        return set(QFontDatabase().families())        # Qt5
    except Exception:
        return set()


def _default_font(names):
    have = _installed_fonts()
    low = {f.lower(): f for f in have}
    for n in names:
        if n.lower() in low:
            return low[n.lower()]
    return names[0]


class HistoryCombo(QComboBox):
    """A drop-down you can also TYPE in.  Values typed before are listed next time (kept in the QGIS settings)."""

    def __init__(self, key, default="", placeholder="", parent=None):
        super().__init__(parent)
        self.key = key
        self.setEditable(True)
        self.setInsertPolicy(QComboBox.InsertPolicy.NoInsert)
        self.setMinimumContentsLength(14)
        try:
            self.lineEdit().setPlaceholderText(placeholder)
        except Exception as _exc:
            logging.getLogger(__name__).debug("%s", _exc)
        hist = self._history()
        self.addItems(hist)
        last = QSettings().value(_KEY % (key + "_last"), default)
        self.setCurrentText(str(last) if last is not None else default)

    def _history(self):
        v = QSettings().value(_KEY % (self.key + "_hist"), [])
        if isinstance(v, str):
            v = [v] if v else []
        return [str(x) for x in (v or [])]

    def value(self):
        return self.currentText().strip()

    def remember(self):
        val = self.value()
        s = QSettings()
        s.setValue(_KEY % (self.key + "_last"), val)
        if val:
            hist = [h for h in self._history() if h != val]
            hist.insert(0, val)
            s.setValue(_KEY % (self.key + "_hist"), hist[:HISTORY_MAX])
            cur = self.currentText()
            self.blockSignals(True)
            self.clear()
            self.addItems(hist[:HISTORY_MAX])
            self.setCurrentText(cur)
            self.blockSignals(False)


def _polygon_layers():
    out = []
    for lyr in QgsProject.instance().mapLayers().values():
        if isinstance(lyr, QgsVectorLayer) and QgsWkbTypes.geometryType(lyr.wkbType()) == GEOM_POLYGON:
            out.append(lyr)
    return sorted(out, key=lambda x: x.name().lower())


def _guess_field(names, hints):
    low = [n.lower() for n in names]
    for h in hints:
        for i, n in enumerate(low):
            if n == h:
                return i
    for h in hints:
        for i, n in enumerate(low):
            if h in n:
                return i
    return 0


class PrintDialog(QDialog):
    def __init__(self, iface, layer, parent=None):
        super().__init__(parent)
        self.iface = iface
        self.setWindowTitle(TITLE)
        fit_dialog(self, 500, 540)
        self._idx = {}
        self._idx_key = None
        self._idx_dirty = True
        self._watched = None
        self._running = False
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.setInterval(350)
        self._timer.timeout.connect(self._refresh_found)
        outer = QVBoxLayout(self)
        outer.setSpacing(6)
        inner = QWidget()
        root = QVBoxLayout(inner)
        root.setContentsMargins(0, 0, 6, 0)
        root.setSpacing(6)

        # ---- 1. layer and LPM numbers ------------------------------------------------------------------
        g1 = QGroupBox("1  Polygon layer and LPM numbers")
        l1 = QGridLayout(g1)
        l1.setVerticalSpacing(3)
        self.layer_cb = QComboBox()
        for lyr in _polygon_layers():
            self.layer_cb.addItem(lyr.name(), lyr.id())
        if layer is not None:
            i = self.layer_cb.findData(layer.id())
            if i >= 0:
                self.layer_cb.setCurrentIndex(i)
        self.lpm_field = QComboBox()
        self.lpm_field.setToolTip("The attribute that holds the LPM (parcel) number")
        self.lpm_edit = QLineEdit()
        self.lpm_edit.setPlaceholderText("e.g.  123   or   123, 124, 130-133   (one LPM = one parcel sheet)")
        self.lpm_edit.setText(QSettings().value(_KEY % "lpms", "") or "")
        self.sel_btn = QPushButton("Use selected polygons")
        self.sel_btn.setToolTip("Fill the LPM numbers from the polygons selected on the map")
        self.sel_btn.setAutoDefault(False)
        self.found_lbl = info_label("")
        l1.addWidget(QLabel("Layer"), 0, 0)
        l1.addWidget(self.layer_cb, 0, 1)
        l1.addWidget(QLabel("LPM field"), 0, 2)
        l1.addWidget(self.lpm_field, 0, 3)
        l1.addWidget(QLabel("LPM numbers"), 1, 0)
        l1.addWidget(self.lpm_edit, 1, 1, 1, 3)
        l1.addWidget(self.sel_btn, 2, 0, 1, 2)
        l1.addWidget(self.found_lbl, 2, 2, 1, 2)
        l1.setColumnStretch(1, 1)
        root.addWidget(g1)

        # ---- 2. header: typed or picked -------------------------------------------------------------------
        g2 = QGroupBox("2  Top of the sheet (type, or pick an earlier entry)")
        l2 = QGridLayout(g2)
        l2.setVerticalSpacing(3)
        self.district = HistoryCombo("district", placeholder="District")
        self.mandal = HistoryCombo("mandal", placeholder="Mandal")
        self.vcode = HistoryCombo("vcode", placeholder="Village code")
        self.vname = HistoryCombo("vname", placeholder="Village name")
        self.surveyor = HistoryCombo("surveyor", placeholder="Village surveyor (optional)")
        self.note = HistoryCombo("note", placeholder="small note bottom right (optional)")
        self.uid_field = QComboBox()
        self.uid_edit = QLineEdit()
        self.uid_edit.setPlaceholderText("or type it (single LPM only)")
        rows = (("District", self.district, "Mandal", self.mandal), ("Village code", self.vcode, "Village name", self.vname),
                ("Surveyor name", self.surveyor, "Note", self.note))
        for r, (a, wa, b, wb) in enumerate(rows):
            l2.addWidget(QLabel(a), r, 0)
            l2.addWidget(wa, r, 1)
            l2.addWidget(QLabel(b), r, 2)
            l2.addWidget(wb, r, 3)
        l2.addWidget(QLabel("Unique ID field"), 3, 0)
        l2.addWidget(self.uid_field, 3, 1)
        l2.addWidget(self.uid_edit, 3, 2, 1, 2)
        self.logo_edit = QLineEdit(QSettings().value(_KEY % "logo", "") or "")
        self.logo_edit.setPlaceholderText("logo picture (png / svg), optional")
        logo_btn = QPushButton("Browse...")
        logo_btn.setAutoDefault(False)
        logo_btn.clicked.connect(self._browse_logo)
        l2.addWidget(QLabel("Logo"), 4, 0)
        l2.addWidget(self.logo_edit, 4, 1, 1, 2)
        l2.addWidget(logo_btn, 4, 3)
        l2.setColumnStretch(1, 1)
        l2.setColumnStretch(3, 1)
        root.addWidget(g2)

        # ---- 3. sheet options ---------------------------------------------------------------------------------
        g3 = QGroupBox("3  Sheet")
        l3 = QGridLayout(g3)
        l3.setVerticalSpacing(3)
        self.paper = QComboBox()
        self.paper.addItems(list(ps.PAPERS))
        remember_choice(self.paper, "print_paper")
        self.orient = QComboBox()
        self.orient.addItem("Portrait", False)
        self.orient.addItem("Landscape", True)
        remember_choice(self.orient, "print_orient")
        self.scale = QComboBox()
        self.scale.setEditable(True)
        self.scale.addItems(["Auto (best fit)", "500", "1000", "2000", "2500", "4000", "5000", "10000"])
        self.scale.setToolTip("Auto picks the first standard scale at which every chosen polygon fits. "
                              "Or type your own (1:N).")
        self.lang = QComboBox()
        self.lang.addItem("Telugu", "te")
        self.lang.addItem("English", "en")
        remember_choice(self.lang, "print_lang")
        self.font_cb = QFontComboBox()
        self.font_cb.setCurrentFont(QFont(QSettings().value(_KEY % "font_latin", "") or _default_font(LATIN_FONTS)))
        self.font_cb.setToolTip("Font of the node table, date and scale. The Bhunaksha PDF uses Helvetica "
                                "(Arial on Windows).")
        self.font_te = QFontComboBox()
        self.font_te.setCurrentFont(QFont(QSettings().value(_KEY % "font_te", "") or _default_font(TELUGU_FONTS)))
        self.font_te.setToolTip("Font of the Telugu words and the header. The Bhunaksha PDF uses Lohit Telugu; "
                                "any font with Telugu letters works (Noto Sans Telugu, Gautami, Nirmala UI).")
        self.unit_cb = QComboBox()
        for u in oc.QUICK_UNITS:
            self.unit_cb.addItem(oc.UNIT_NAME[u], u)
        self.unit_cb.setToolTip("Unit of the side lengths on the map and of the Distance column. The same unit "
                                "box as in every tool: change it anywhere, or press %s." % unit_pref.SHORTCUT)
        remember_choice(self.unit_cb, "length_unit")
        self.numbering = QComboBox()
        self.numbering.addItem("Node 1 = north-most corner, clockwise", "north")
        self.numbering.addItem("As stored in the layer", "first")
        remember_choice(self.numbering, "print_numbering")
        self.area_src = QComboBox()
        self.area_src.addItem("Calculate from polygon", "calc")
        self.area_src.addItem("From attribute field", "field")
        remember_choice(self.area_src, "print_area_src")
        self.area_field = QComboBox()
        self.area_unit = QComboBox()
        for lab, key in (("acres", "acre"), ("hectares", "ha"), ("sq. metres", "m2")):
            self.area_unit.addItem(lab, key)
        remember_choice(self.area_unit, "print_area_unit")
        self.auto_utm = QCheckBox("Auto UTM zone (WGS 84)")
        self.auto_utm.setChecked(True)
        self.crs_w = QgsProjectionSelectionWidget()
        self.crs_w.setCrs(QgsCoordinateReferenceSystem("EPSG:32644"))
        self.crs_w.setEnabled(False)
        self.qr_mode = QComboBox()
        self.qr_mode.addItem("QR: Unique ID", "uid")
        self.qr_mode.addItem("QR: Village code-LPM", "village_lpm")
        self.qr_mode.addItem("QR: custom text", "custom")
        self.qr_mode.addItem("No QR code", "none")
        remember_choice(self.qr_mode, "print_qr")
        self.qr_text = QLineEdit()
        self.qr_text.setPlaceholderText("text or link for the QR")
        self.side_village = HistoryCombo("side_village", "Side Village", "text for sides with no neighbour LPM")
        self.stubs = QCheckBox("Neighbour lines (blue)")
        self.stubs.setChecked(QSettings().value(_KEY % "stubs", True, type=bool))
        self.separate = QCheckBox("Separate layout for each LPM")
        self.separate.setToolTip("Off: all chosen LPMs go on ONE layout (one map, one table each).\n"
                                 "On: one layout per LPM.")
        l3.addWidget(QLabel("Paper"), 0, 0)
        l3.addWidget(self.paper, 0, 1)
        l3.addWidget(self.orient, 0, 2)
        l3.addWidget(QLabel("Scale 1:"), 0, 3)
        l3.addWidget(self.scale, 0, 4)
        l3.addWidget(QLabel("Language"), 1, 0)
        l3.addWidget(self.lang, 1, 1)
        l3.addWidget(QLabel("Table font"), 1, 2)
        l3.addWidget(self.font_cb, 1, 3, 1, 2)
        l3.addWidget(QLabel("Nodes"), 2, 0)
        l3.addWidget(self.numbering, 2, 1, 1, 4)
        l3.addWidget(QLabel("Area"), 3, 0)
        l3.addWidget(self.area_src, 3, 1)
        l3.addWidget(self.area_field, 3, 2, 1, 2)
        l3.addWidget(self.area_unit, 3, 4)
        l3.addWidget(self.auto_utm, 4, 0, 1, 2)
        l3.addWidget(self.crs_w, 4, 2, 1, 3)
        l3.addWidget(self.qr_mode, 5, 0, 1, 2)
        l3.addWidget(self.qr_text, 5, 2, 1, 3)
        l3.addWidget(QLabel("No-neighbour text"), 6, 0, 1, 2)
        l3.addWidget(self.side_village, 6, 2, 1, 3)
        l3.addWidget(self.stubs, 7, 0, 1, 2)
        l3.addWidget(self.separate, 7, 2, 1, 3)
        l3.addWidget(QLabel("Length unit"), 8, 0)
        l3.addWidget(self.unit_cb, 8, 1)
        l3.addWidget(QLabel("Telugu font"), 8, 2)
        l3.addWidget(self.font_te, 8, 3, 1, 2)
        l3.setColumnStretch(4, 1)
        root.addWidget(g3)

        outer.addWidget(scroll_wrap(inner), 1)
        self.status = info_label("")
        outer.addWidget(self.status)
        row = QHBoxLayout()
        self.create_btn = primary(QPushButton("Create layout"))
        self.create_btn.setToolTip("Make the print layout and open it in the layout designer (you can still edit it)")
        self.pdf_btn = QPushButton("Create + export PDF...")
        self.pdf_btn.setAutoDefault(False)
        close = QPushButton("Close")
        close.setAutoDefault(False)
        row.addWidget(self.create_btn)
        row.addWidget(self.pdf_btn)
        row.addStretch()
        row.addWidget(close)
        outer.addLayout(row)

        self.layer_cb.currentIndexChanged.connect(self._layer_changed)
        self.lpm_field.currentIndexChanged.connect(self._schedule)
        self.lpm_edit.textChanged.connect(self._schedule)
        self.sel_btn.clicked.connect(self._use_selected)
        self.auto_utm.toggled.connect(lambda on: self.crs_w.setEnabled(not on))
        self.area_src.currentIndexChanged.connect(self._area_state)
        self.qr_mode.currentIndexChanged.connect(self._qr_state)
        self.create_btn.clicked.connect(lambda *_: self._run(False))
        self.pdf_btn.clicked.connect(lambda *_: self._run(True))
        close.clicked.connect(self.close)
        self._layer_changed()
        if layer is not None and layer.selectedFeatureCount() > 0:
            self._use_selected()
        self._qr_state()
        self._area_state()
        unit_pref.install_shortcut(self, lambda t: self._set_status(t, "ok"))

    # ---------------------------------------------------------------- helpers -----------------------------
    def layer(self):
        return QgsProject.instance().mapLayer(self.layer_cb.currentData()) if self.layer_cb.count() else None

    def _set_status(self, text, kind="info"):
        self.status.setText(text)
        self.status.setStyleSheet("QLabel { color: %s; }" % {"info": "#455a64", "ok": "#1b5e20", "warn": "#e65100",
                                                             "error": "#b71c1c"}[kind])

    def _layer_changed(self, *_):
        lyr = self.layer()
        names = [f.name() for f in lyr.fields()] if lyr is not None else []
        for cb in (self.lpm_field, self.area_field):
            cb.blockSignals(True)
            cb.clear()
            cb.addItems(names)
            cb.blockSignals(False)
        self.uid_field.clear()
        self.uid_field.addItem("(none)", "")
        for n in names:
            self.uid_field.addItem(n, n)
        if names:
            self.lpm_field.setCurrentIndex(_guess_field(names, ("lpm", "lpno", "lp_no", "lpm_no", "parcel", "plot")))
            self.area_field.setCurrentIndex(_guess_field(names, ("ext_adj", "extent", "area", "acres")))
            u = _guess_field(names, ("uid", "unique", "vishista", "bhucode"))
            if names[u].lower() in ("uid", "unique_id", "uniqueid") or "uid" in names[u].lower() \
                    or "unique" in names[u].lower():
                self.uid_field.setCurrentIndex(u + 1)
        self._schedule()

    def _schedule(self, *_):
        self._timer.start()

    _SIGNALS = ("layerModified", "attributeValueChanged", "featureAdded", "featureDeleted", "editingStopped",
                "afterCommitChanges", "afterRollBack")

    def _touch(self, *_):
        self._idx_dirty = True

    def _watch(self, lyr):
        """Mark the LPM index out of date whenever the layer changes (it used to go stale: same feature count)."""
        if lyr is self._watched:
            return
        old, self._watched = self._watched, lyr
        for layer, connect in ((old, False), (lyr, True)):
            if layer is None:
                continue
            for name in self._SIGNALS:
                try:
                    sig = getattr(layer, name)
                    (sig.connect if connect else sig.disconnect)(self._touch)
                except Exception as _exc:
                    logging.getLogger(__name__).debug("%s", _exc)
        self._idx_dirty = True

    def _index(self, fresh=False):
        lyr, fld = self.layer(), self.lpm_field.currentText()
        if lyr is None or not fld or lyr.fields().indexFromName(fld) < 0:
            return {}
        self._watch(lyr)
        key = (lyr.id(), fld)
        if fresh or self._idx_dirty or key != self._idx_key:
            try:
                self._idx = pl.lpm_index(lyr, fld)
            except Exception:
                self._idx = {}
            self._idx_key, self._idx_dirty = key, False
        return self._idx

    def _refresh_found(self):
        want = [pc.norm_lpm(x) for x in pc.parse_lpm_list(self.lpm_edit.text())]
        if not want:
            self.found_lbl.setText("Type the LPM numbers to print.")
            return
        idx = self._index()
        miss = [x for x in want if x not in idx]
        if miss:
            shown = ", ".join(miss[:8]) + (" ..." if len(miss) > 8 else "")
            self.found_lbl.setText("<span style='color:#e65100'>%d of %d found. Not in the layer: %s</span>"
                                   % (len(want) - len(miss), len(want), shown))
        else:
            self.found_lbl.setText("<span style='color:#1b5e20'>All %d LPM(s) found.</span>" % len(want))

    def _use_selected(self):
        lyr, fld = self.layer(), self.lpm_field.currentText()
        if lyr is None or not fld:
            return
        vals = []
        for f in lyr.getSelectedFeatures():
            v = pc.norm_lpm(f[fld])
            if v and v not in vals:
                vals.append(v)
        if not vals:
            self._set_status("Nothing is selected on this layer.", "warn")
            return
        vals.sort(key=lambda s: (0, int(s), "") if s.isdigit() else (1, 0, s))
        self.lpm_edit.setText(", ".join(vals))

    def _browse_logo(self):
        p, _f = QFileDialog.getOpenFileName(self, "Logo picture", self.logo_edit.text(),
                                            "Pictures (*.png *.jpg *.jpeg *.svg)")
        if p:
            self.logo_edit.setText(p)

    def _qr_state(self, *_):
        self.qr_text.setEnabled(self.qr_mode.currentData() == "custom")

    def _area_state(self, *_):
        on = self.area_src.currentData() == "field"
        self.area_field.setEnabled(on)
        self.area_unit.setEnabled(on)

    # ---------------------------------------------------------------- the work -----------------------------
    def _scale_value(self):
        t = self.scale.currentText().strip().lower().replace("1:", "").replace(",", "").replace(" ", "")
        return int(t) if t.isdigit() else 0

    def _remember_all(self):
        for w in (self.district, self.mandal, self.vcode, self.vname, self.surveyor, self.note, self.side_village):
            w.remember()
        s = QSettings()
        s.setValue(_KEY % "lpms", self.lpm_edit.text())
        s.setValue(_KEY % "logo", self.logo_edit.text())
        s.setValue(_KEY % "font_latin", self.font_cb.currentFont().family())
        s.setValue(_KEY % "font_te", self.font_te.currentFont().family())
        s.setValue(_KEY % "stubs", self.stubs.isChecked())

    def _run(self, export):
        if self._running:                           # a click while a run is still going must not start a second one
            return
        lyr = self.layer()
        if lyr is None:
            self._set_status("There is no polygon layer in the project.", "error")
            return
        lpms = pc.parse_lpm_list(self.lpm_edit.text())
        if not lpms:
            self._set_status("Type at least one LPM number.", "error")
            return
        pdf_base = ""
        if export:
            pdf_base, _f = QFileDialog.getSaveFileName(self, "Save PDF", "", "PDF (*.pdf)")
            if not pdf_base:
                return
            if not pdf_base.lower().endswith(".pdf"):
                pdf_base += ".pdf"
        header = dict(district=self.district.value(), mandal=self.mandal.value(), vcode=self.vcode.value(),
                      vname=self.vname.value(), surveyor=self.surveyor.value(), note=self.note.value(),
                      logo=self.logo_edit.text().strip(), stamp=pl.stamp_now())
        opts = dict(paper=self.paper.currentText(), landscape=self.orient.currentData(), scale=self._scale_value(),
                    lang=self.lang.currentData(), numbering=self.numbering.currentData(),
                    side_village=self.side_village.value() or "Side Village", show_stubs=self.stubs.isChecked(),
                    auto_utm=self.auto_utm.isChecked(), crs=self.crs_w.crs(),
                    uid_field=self.uid_field.currentData() or "",
                    area_field=self.area_field.currentText() if self.area_src.currentData() == "field" else "",
                    area_unit=self.area_unit.currentData(), unit=self.unit_cb.currentData() or oc.METRIC,
                    font_latin=self.font_cb.currentFont().family(), font_te=self.font_te.currentFont().family())
        groups = [[x] for x in lpms] if self.separate.isChecked() else [lpms]
        made, notes, last = 0, [], None
        total = max(1, sum(len(g) for g in groups) + len(groups) * (2 if export else 1))
        prog = QProgressDialog("Reading the polygons ...", "Cancel", 0, total, self)
        prog.setWindowTitle(TITLE)
        prog.setWindowModality(Qt.WindowModality.ApplicationModal)  # QGIS is blocked while it works: no edits, no 2nd click
        prog.setMinimumDuration(300)
        prog.setAutoClose(False)
        prog.setAutoReset(False)
        state = {"n": 0}

        def step(text=None):
            """Move the progress bar, keep the window alive, stop when Cancel was pressed."""
            state["n"] += 1
            prog.setValue(min(state["n"], total - 1))
            if text:
                prog.setLabelText(text)
            QApplication.processEvents()
            if prog.wasCanceled():
                raise pl.PrintError("Stopped - you pressed Cancel.")

        def pulse():
            """Keep the window alive during a long step and honour Cancel (does not move the bar)."""
            QApplication.processEvents()
            if prog.wasCanceled():
                raise pl.PrintError("Stopped - you pressed Cancel.")

        self._running = True
        try:
            index = self._index(fresh=True)                      # ONE read of the LPM column for the whole run
            for grp in groups:
                label = ", ".join(grp[:4]) + (" ..." if len(grp) > 4 else "")
                try:
                    step("LPM %s: reading the polygons ..." % label)
                    parcels, missing, warns, crs = pl.collect_parcels(
                        lyr, self.lpm_field.currentText(), grp, opts, index=index, tick=lambda k: step())
                    if len(parcels) == 1 and not parcels[0]["uid"] and self.uid_edit.text().strip():
                        parcels[0]["uid"] = self.uid_edit.text().strip()
                    qtxt = pl.qr_text(self.qr_mode.currentData(), parcels, header, self.qr_text.text().strip())
                    try:
                        opts["qr_svg"] = pl.write_qr_svg(qtxt)
                    except Exception as e:
                        opts["qr_svg"] = ""
                        notes.append("QR code skipped: %s" % e)
                    prog.setLabelText("LPM %s: designing the sheet ..." % label)
                    QApplication.processEvents()
                    sheet = pl.make_sheet(parcels, crs, header, opts)
                    name = "LPM %s" % ", ".join(p["lpm"] for p in parcels)
                    step("LPM %s: building the layout ..." % label)
                    layout = pl.build_layout(QgsProject.instance(), name[:60], sheet, self.font_cb.currentFont().family(),
                                             tick=pulse)
                    notes.extend(warns + sheet.warnings)
                    made += 1
                    last = layout
                    if export:
                        step("LPM %s: writing the PDF ..." % label)
                        path = pdf_base if len(groups) == 1 else pdf_base[:-4] + "_%s.pdf" % "-".join(
                            p["lpm"] for p in parcels)
                        err = pl.export_pdf(layout, path)
                        if err:
                            notes.append(err)
                except pl.PrintError as e:
                    notes.append(str(e))
                    if "Cancel" in str(e):
                        break
                except Exception:
                    QgsMessageLog.logMessage(traceback.format_exc(), "Bhoomi Mitra")
                    notes.append("Unexpected error - see the log (View > Panels > Log Messages).")
        finally:
            self._running = False
            try:
                prog.close()
            except Exception as _exc:
                logging.getLogger(__name__).debug("%s", _exc)
        self._remember_all()
        if made:
            msg = "%d layout(s) created%s." % (made, " and exported" if export else "")
            if notes:
                msg += "<br>" + "<br>".join(dict.fromkeys(notes))
            self._set_status(msg, "warn" if notes else "ok")
            if last is not None:
                try:
                    self.iface.openLayoutDesigner(last)
                except Exception as _exc:
                    logging.getLogger(__name__).debug("%s", _exc)
        else:
            self._set_status("<br>".join(dict.fromkeys(notes)) or "Nothing was created.", "error")

    def done(self, r):
        if self._running:                          # never close in the middle of a run
            return
        try:
            self._timer.stop()
            self._watch(None)
        except Exception as _exc:
            logging.getLogger(__name__).debug("%s", _exc)
        super().done(r)
