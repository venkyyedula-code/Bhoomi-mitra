# -*- coding: utf-8 -*-
"""Recover missing polygons from the WKT text (POLYGON((x y, x y, ...))) stored in an attribute field.

The polygon is written onto the EXISTING feature id with changeGeometry(): the attribute record is
never touched and no new feature is created, so no duplicate record can appear.
"""
import traceback

from qgis.PyQt.QtCore import Qt
from qgis.PyQt.QtGui import QBrush, QColor
from qgis.PyQt.QtWidgets import (QAbstractItemView, QCheckBox, QComboBox, QGroupBox, QHBoxLayout, QLabel, QLineEdit,
                                 QMessageBox, QTableWidget, QTableWidgetItem, QTextEdit, QVBoxLayout)
from qgis.core import (QgsCoordinateReferenceSystem, QgsGeometry, QgsProject, QgsVectorLayer, QgsWkbTypes)

from .ui_kit import fit_dialog
from . import recover_core as rc
from .edit_session import CRITICAL, EditSession, SUCCESS, WARNING
from .splitter_core import GEOM_POLYGON, UNITS
from .survey_common import GREEN, RED, YELLOW, SurveyDialog, log

TITLE = "Bhoomi Mitra – recover polygons from WKT"
COLS = 3                                    # status, feature id, area, then the layer's fields
UNIT_KEYS = ("acre", "ha", "sqm")
ICON = {rc.LEVEL_OK: "✔", rc.LEVEL_WARN: "⚠", rc.LEVEL_BLOCK: "✖"}
BG = {rc.LEVEL_OK: QColor(220, 240, 220), rc.LEVEL_WARN: QColor(255, 236, 200), rc.LEVEL_BLOCK: QColor(255, 215, 215)}


def is_polygon_layer(lyr):
    return (isinstance(lyr, QgsVectorLayer) and lyr.isSpatial()
            and QgsWkbTypes.geometryType(lyr.wkbType()) == GEOM_POLYGON)


class RecoverDialog(SurveyDialog):
    TITLE = TITLE
    PAGE_W = 760

    def __init__(self, iface, layer=None, parent=None):
        super().__init__(iface, parent)
        self.layer = None
        self.missing = []                   # features without geometry
        self.rows = {}                      # fid -> table row
        self.feats = {}                     # fid -> feature
        self.pending = {}                   # fid -> polygon read from the WKT field (layer CRS)
        self.final = {}                     # fid -> polygon that will be written (after optional repair)
        self.errors = {}                    # fid -> why the WKT could not be used
        self.results = {}                   # fid -> (level, [messages])
        self.dupkey = {}
        self._undo_index = None
        self._started_edit = False
        self._checker = None
        self._build()
        self._fill_layers(layer)

    # ==================================================================
    # UI
    # ==================================================================
    def _build(self):
        root = QVBoxLayout(self)
        root.setSpacing(5)
        root.addWidget(self.note(
            "Rebuilds the missing polygons from the <b>WKT text</b> kept in an attribute field "
            "(<code>POLYGON((x y, x y, …))</code>) and puts each one back onto the <b>same record</b> – attributes are never "
            "changed and no new record is created. <b>1.</b> Choose the layer and the WKT field. <b>2.</b> Read the ✔ / ⚠ / ✖ "
            "marks. <b>3.</b> <b>Apply</b>."))

        r = QHBoxLayout()
        r.addWidget(QLabel("<b>Layer</b>"))
        self.cb_layer = QComboBox()
        r.addWidget(self.cb_layer, 1)
        self.btn_rescan = self.button("⟳ Rescan", "Find the records without a polygon again")
        self.btn_table = self.button("Open attribute table", "Opens the layer's attribute table showing only the "
                                                             "records without a polygon")
        r.addWidget(self.btn_rescan)
        r.addWidget(self.btn_table)
        root.addLayout(r)

        r = QHBoxLayout()
        r.addWidget(QLabel("<b>WKT field</b>"))
        self.cb_wkt = QComboBox()
        self.cb_wkt.setToolTip("The attribute field that holds POLYGON((x y, x y, ...))")
        r.addWidget(self.cb_wkt, 1)
        r.addWidget(QLabel("WKT coordinates are in CRS"))
        self.ed_crs = QLineEdit()
        self.ed_crs.setMaximumWidth(130)
        self.ed_crs.setToolTip("Leave as the layer CRS when the WKT uses the same coordinates as the layer; "
                               "otherwise type e.g. EPSG:4326")
        r.addWidget(self.ed_crs)
        root.addLayout(r)
        self.lbl_count = self.note("")
        root.addWidget(self.lbl_count)

        self.tbl = QTableWidget()
        self.tbl.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.tbl.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.tbl.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.tbl.setAlternatingRowColors(True)
        self.tbl.setMinimumHeight(120)
        root.addWidget(self.tbl, 1)

        g = QGroupBox("Checks")
        lc = QHBoxLayout(g)
        lc.addWidget(QLabel("Key field:"))
        self.cb_key = QComboBox()
        self.cb_key.setToolTip("e.g. LPM Number – used to warn about duplicate attribute records")
        lc.addWidget(self.cb_key, 1)
        lc.addWidget(QLabel("Extent field:"))
        self.cb_ext = QComboBox()
        self.cb_ext.setToolTip("The recorded extent: the rebuilt polygon's area is compared with it")
        lc.addWidget(self.cb_ext, 1)
        self.cb_unit = QComboBox()
        for k in UNIT_KEYS:
            self.cb_unit.addItem(UNITS[k][0], k)
        lc.addWidget(self.cb_unit)
        self.chk_repair = QCheckBox("Repair invalid polygons")
        self.chk_repair.setChecked(True)
        self.chk_repair.setToolTip("Self-intersections (bow-ties) are fixed automatically with makeValid()")
        lc.addWidget(self.chk_repair)
        root.addWidget(g)

        self.txt = QTextEdit()
        self.txt.setReadOnly(True)
        self.txt.setMaximumHeight(95)
        root.addWidget(self.txt)

        r = QHBoxLayout()
        self.btn_apply = self.button("✔ Restore polygons…", "Ask for confirmation, then put the polygons onto "
                                                            "their records (one undoable edit)")
        self.btn_apply.setStyleSheet("QPushButton { font-weight: bold; background: #2e7d32; color: white; "
                                     "padding: 4px 12px; }")
        self.btn_undo = self.button("↶ Undo last recovery", "Takes back the last recovery (same as Ctrl+Z)")
        self.btn_save = self.button("💾 Save layer edits…", "Writes the layer's edits to its data source")
        self.btn_close = self.button("Close")
        for b in (self.btn_apply, self.btn_undo, self.btn_save):
            r.addWidget(b)
        r.addStretch()
        r.addWidget(self.btn_close)
        root.addLayout(r)

        self.cb_layer.currentIndexChanged.connect(lambda *_: self._layer_changed())
        self.btn_rescan.clicked.connect(lambda *_: self._rescan())
        self.btn_table.clicked.connect(lambda *_: self._open_table())
        self.tbl.itemSelectionChanged.connect(self._show_details)
        self.cb_wkt.currentIndexChanged.connect(lambda *_: self._options_changed(reparse=True))
        self.ed_crs.editingFinished.connect(lambda: self._options_changed(reparse=True))
        for w in (self.cb_key, self.cb_ext, self.cb_unit):
            w.currentIndexChanged.connect(lambda *_: self._options_changed())
        self.chk_repair.toggled.connect(lambda *_: self._options_changed())
        self.btn_apply.clicked.connect(lambda *_: self._apply())
        self.btn_undo.clicked.connect(lambda *_: self._undo())
        self.btn_save.clicked.connect(lambda *_: self._save())
        self.btn_close.clicked.connect(lambda *_: self.close())
        fit_dialog(self, 640, 520)

    # ==================================================================
    # layers + records
    # ==================================================================
    def _fill_layers(self, preferred):
        polys = [lyr for lyr in QgsProject.instance().mapLayers().values() if is_polygon_layer(lyr)]
        pref = preferred.id() if preferred is not None and is_polygon_layer(preferred) else None
        self.cb_layer.blockSignals(True)
        self.cb_layer.clear()
        for lyr in polys:
            self.cb_layer.addItem(lyr.name(), lyr.id())
        self.cb_layer.setCurrentIndex(max(self.cb_layer.findData(pref), 0) if pref else 0)
        self.cb_layer.blockSignals(False)
        self._layer_changed()

    def _layer_changed(self):
        self.layer = QgsProject.instance().mapLayer(self.cb_layer.currentData() or "")
        self._undo_index = None
        for cb, first in ((self.cb_wkt, None), (self.cb_key, "(none)"), (self.cb_ext, "(none)")):
            cb.blockSignals(True)
            cb.clear()
            if first:
                cb.addItem(first, "")
            if self.layer is not None:
                for f in self.layer.fields():
                    cb.addItem(f.name(), f.name())
            cb.blockSignals(False)
        self.ed_crs.setText(self.layer.crs().authid() if self.layer is not None else "")
        self._guess_fields()
        self._rescan()

    def _guess_fields(self):
        """Pick the WKT / key / extent fields (the user can change them)."""
        if self.layer is None:
            return

        def by_name(cb, words):
            for i in range(cb.count()):
                t = (cb.itemData(i) or "").lower()
                if t and any(w in t for w in words):
                    cb.setCurrentIndex(i)
                    return True
            return False
        by_name(self.cb_key, ("lpm", "survey", "khata", "sy_no", "sno"))
        by_name(self.cb_ext, ("extent", "area", "acre"))
        # the WKT field: the first field whose text starts with POLYGON / MULTIPOLYGON
        best = None
        sample = [f for f in rc.find_missing(self.layer)][:25]
        for fld in self.layer.fields():
            hits = sum(1 for f in sample if rc.text_of(f[fld.name()]).strip().upper().replace("SRID=", "")
                       .split(";")[-1].strip().startswith(("POLYGON", "MULTIPOLYGON")))
            if hits and (best is None or hits > best[0]):
                best = (hits, fld.name())
        if best is None:
            by_name(self.cb_wkt, ("wkt", "geom", "coord", "shape"))
        else:
            self.cb_wkt.setCurrentIndex(self.cb_wkt.findData(best[1]))

    def _open_table(self):
        if self.layer is None:
            return
        try:
            self.iface.showAttributeTable(self.layer, "$geometry IS NULL")
        except Exception:
            self.iface.showAttributeTable(self.layer)

    def _options_changed(self, reparse=False):
        if reparse:
            self._parse_all()
        self._rebuild_checker()
        self._validate_all()
        self._refresh_rows()
        self._show_details()

    def _rebuild_checker(self):
        if self.layer is None:
            self._checker = None
            return
        self._checker = rc.Checker(self.layer, self.cb_key.currentData() or None,
                                   self.cb_ext.currentData() or None, self.cb_unit.currentData() or "acre")

    def _wkt_crs(self):
        crs = QgsCoordinateReferenceSystem(self.ed_crs.text().strip())
        return crs if crs.isValid() else self.layer.crs()

    def _parse_all(self):
        """Read the WKT of every record without a polygon."""
        self.pending, self.errors = {}, {}
        fld = self.cb_wkt.currentData()
        if self.layer is None or not fld:
            return
        crs = self._wkt_crs()
        keep_z = QgsWkbTypes.hasZ(self.layer.wkbType())
        for fid, f in self.feats.items():
            g, err = rc.parse_wkt(f[fld], crs, self.layer.crs(), keep_z)
            if g is None:
                self.errors[fid] = err
            else:
                self.pending[fid] = self._layer_type(g)

    def _layer_type(self, g):
        g = QgsGeometry(g)
        if QgsWkbTypes.isMultiType(self.layer.wkbType()) and not g.isMultipart():
            g.convertToMultiType()
        return g

    def _rescan(self):
        self._clear_preview()
        if self.layer is None:
            self.tbl.setRowCount(0)
            self.lbl_count.setText("No polygon layer in the project.")
            self._refresh_buttons()
            return
        self.missing = rc.find_missing(self.layer)
        self.feats = {f.id(): f for f in self.missing}
        total = self.layer.featureCount()
        self.lbl_count.setText(
            "<b>%d</b> of %d record(s) in “%s” have no polygon." % (len(self.missing), total, self.layer.name())
            if self.missing else "<span style='color:#2e7d32'><b>No record is missing its polygon</b> in “%s” "
                                 "(%d records).</span>" % (self.layer.name(), total))
        self._fill_table()
        self._parse_all()
        self._rebuild_checker()
        self._validate_all()
        self._refresh_rows()
        self._show_details()

    def _fill_table(self):
        fields = self.layer.fields()
        t = self.tbl
        t.clear()
        t.setColumnCount(COLS + fields.count())
        t.setHorizontalHeaderLabels(["", "Feature id", "Area"] + [f.name() for f in fields])
        t.setRowCount(len(self.missing))
        self.rows = {}
        for r, f in enumerate(self.missing):
            self.rows[f.id()] = r
            vals = ["", str(f.id()), ""] + [rc.text_of(v) for v in f.attributes()]
            for c, txt in enumerate(vals):
                it = QTableWidgetItem(txt if len(txt) < 80 else txt[:77] + "…")
                it.setFlags(it.flags() & ~Qt.ItemFlag.ItemIsEditable)
                if c == 1:
                    it.setData(Qt.ItemDataRole.UserRole, int(f.id()))
                t.setItem(r, c, it)
        t.resizeColumnsToContents()
        for c in range(t.columnCount()):
            if t.columnWidth(c) > 220:
                t.setColumnWidth(c, 220)
        if self.missing:
            t.selectRow(0)

    def _selected_fids(self):
        rows = sorted({i.row() for i in self.tbl.selectedItems()})
        out = []
        for r in rows:
            it = self.tbl.item(r, 1)
            if it is not None:
                out.append(int(it.data(Qt.ItemDataRole.UserRole)))
        return out

    # ==================================================================
    # validation + display
    # ==================================================================
    def _validate_all(self):
        self.results, self.final, self.dupkey = {}, {}, {}
        if self._checker is None:
            return
        repair = self.chk_repair.isChecked()
        notes = {}
        for fid, raw in self.pending.items():
            g = QgsGeometry(raw)
            note = ""
            if not g.isGeosValid() and repair:
                g2, note = rc.repair(g)
                if g2 is not None:
                    g = self._layer_type(g2)
            self.final[fid] = g
            notes[fid] = note
        for fid, f in self.feats.items():
            d = self._checker.dup_key_note(f)
            if d:
                self.dupkey[fid] = d
        for fid, msg in self.errors.items():
            self.results[fid] = (rc.LEVEL_BLOCK, [msg])
        for fid, g in self.final.items():
            others = {k: v for k, v in self.final.items() if k != fid}
            level, msgs = self._checker.check(self.feats[fid], g, others)
            if notes.get(fid) and level == rc.LEVEL_OK:
                level = rc.LEVEL_WARN
            if notes.get(fid):
                msgs.insert(0, notes[fid])
            if fid in self.dupkey:
                msgs.append("duplicate attribute record: " + self.dupkey[fid])
                level = max(level, rc.LEVEL_WARN)
            self.results[fid] = (level, msgs)

    def _refresh_rows(self):
        t = self.tbl
        for fid, r in self.rows.items():
            res = self.results.get(fid)
            icon, bg = (ICON[res[0]], BG[res[0]]) if res is not None else ("–", None)
            area = ""
            if fid in self.final and self._checker is not None:
                try:
                    area = "%.4f" % self._checker.area_in_unit(self.final[fid])
                except Exception:
                    area = ""
            for c, txt in ((0, icon), (2, area)):
                it = t.item(r, c)
                if it is not None:
                    it.setText(txt)
            for c in range(t.columnCount()):
                it = t.item(r, c)
                if it is not None:
                    it.setBackground(QBrush(bg) if bg is not None else QBrush())
        self._draw_preview()
        self._refresh_buttons()

    def _refresh_buttons(self):
        ok = sum(1 for v in self.results.values() if v[0] < rc.LEVEL_BLOCK)
        self.btn_apply.setEnabled(ok > 0)
        self.btn_undo.setEnabled(self._undo_index is not None)
        self.btn_save.setEnabled(self.layer is not None and self.layer.isEditable() and self.layer.isModified())

    def _show_details(self):
        n_ok = sum(1 for v in self.results.values() if v[0] == rc.LEVEL_OK)
        n_w = sum(1 for v in self.results.values() if v[0] == rc.LEVEL_WARN)
        n_b = sum(1 for v in self.results.values() if v[0] == rc.LEVEL_BLOCK)
        lines = ["<b>%d</b> polygon(s) rebuilt from the WKT field: %d ready, %d with warnings, %d cannot be used." % (
            n_ok + n_w, n_ok, n_w, n_b)]
        if not self.cb_wkt.currentData():
            lines.append("<span style='color:#b36b00'>Choose the field that holds the WKT text.</span>")
        for fid in self._selected_fids()[:3]:
            res = self.results.get(fid)
            head = "<b>Feature %d</b>" % fid
            if res is None:
                lines.append(head + ": no polygon read." + (
                    " ⚠ %s" % self.dupkey[fid] if fid in self.dupkey else ""))
            else:
                lines.append(head + ": " + ICON[res[0]] + " " + ("; ".join(res[1]) if res[1] else "valid, no overlaps."))
        self.txt.setHtml("<br>".join(lines))
        self._draw_preview()
        self._refresh_buttons()

    def _clear_preview(self):
        for name in ("rec_ok", "rec_bad", "rec_sel"):
            b = self._bands.get(name)
            if b is not None:
                b.reset(GEOM_POLYGON)

    def _draw_preview(self):
        self._clear_preview()
        if self.layer is None:
            return
        sel = set(self._selected_fids())
        for name, color, width, cond in (
                ("rec_ok", GREEN, 2, lambda f, lv: lv < rc.LEVEL_BLOCK and f not in sel),
                ("rec_bad", RED, 2, lambda f, lv: lv == rc.LEVEL_BLOCK and f not in sel),
                ("rec_sel", YELLOW, 4, lambda f, lv: f in sel)):
            geoms = [g for f, g in self.final.items() if cond(f, self.results.get(f, (rc.LEVEL_OK,))[0])]
            if geoms:
                b = self.band(name, color, width, GEOM_POLYGON)
                b.reset(GEOM_POLYGON)
                b.setToGeometry(QgsGeometry.collectGeometry(geoms), self.layer)

    # ==================================================================
    # apply / undo / save
    # ==================================================================
    def _apply(self):
        if self.layer is None:
            return
        ready = [fid for fid, (lv, _m) in self.results.items() if lv < rc.LEVEL_BLOCK and fid in self.final]
        blocked = [fid for fid, (lv, _m) in self.results.items() if lv == rc.LEVEL_BLOCK]
        if not ready:
            self.status("Nothing can be restored yet – see the red ✖ rows.", WARNING)
            return
        warn = [fid for fid in ready if self.results[fid][0] == rc.LEVEL_WARN]
        text = ("Restore the polygon of <b>%d</b> existing record(s) in “%s”?<br><br>"
                "• The attribute records are not changed and no new features are created.<br>"
                "• One edit that you can undo (button here or Ctrl+Z); it is saved to the data source only "
                "when you press <i>Save layer edits</i>." % (len(ready), self.layer.name()))
        if warn:
            text += "<br><br><b>%d record(s) have warnings</b> (overlap / extent / duplicate key): %s" % (
                len(warn), ", ".join(str(f) for f in warn[:12]) + (" …" if len(warn) > 12 else ""))
        if blocked:
            text += "<br><br>%d record(s) cannot be used and are skipped: %s" % (
                len(blocked), ", ".join(str(f) for f in blocked[:12]) + (" …" if len(blocked) > 12 else ""))
        box = QMessageBox(self)
        box.setWindowTitle(TITLE)
        box.setTextFormat(Qt.TextFormat.RichText)
        box.setText(text)
        box.setStandardButtons(QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No)
        box.setDefaultButton(QMessageBox.StandardButton.No)
        if box.exec() != QMessageBox.StandardButton.Yes:
            return
        before = {fid: list(self.layer.getFeature(fid).attributes()) for fid in ready}
        sess = EditSession(self.layer, TITLE)
        if not sess.begin():
            self.status("Could not switch “%s” to edit mode." % self.layer.name(), CRITICAL)
            return
        ok = True
        try:
            for fid in ready:
                ok = bool(self.layer.changeGeometry(fid, self._layer_type(self.final[fid]))) and ok
        except Exception:
            log(TITLE, traceback.format_exc())
            ok = False
        sess.end(ok)
        if not ok:
            self.status("The edit failed – nothing was changed.", CRITICAL)
            return
        if sess.started:
            self._started_edit = True
        self._undo_index = self.layer.undoStack().index()
        same = restored = 0
        for fid in ready:
            f = self.layer.getFeature(fid)
            restored += 0 if rc.is_missing(f) else 1
            same += 1 if list(f.attributes()) == before[fid] else 0
        self.status("Restored %d of %d polygon(s) onto their existing records; attributes unchanged for %d. "
                    "Check the map, then press “Save layer edits” (or undo)." % (restored, len(ready), same),
                    SUCCESS if restored == len(ready) and same == len(ready) else WARNING)
        self._rescan()

    def _undo(self):
        if self.layer is None or self._undo_index is None:
            return
        st = self.layer.undoStack()
        if st.index() != self._undo_index:
            self.status("Other edits were made after the recovery – use Edit ▸ Undo in QGIS to step back.", WARNING)
            return
        st.undo()
        self._undo_index = None
        self.layer.triggerRepaint()
        self.status("The last recovery was undone.", SUCCESS)
        self._rescan()

    def _save(self):
        if self.layer is None or not self.layer.isEditable() or not self.layer.isModified():
            self.status("There are no unsaved edits in this layer.", WARNING)
            return
        ans = QMessageBox.question(
            self, TITLE, "Write all edits of “%s” to its data source now?\n\nAfter saving, Undo is no longer "
                         "possible." % self.layer.name())
        if ans != QMessageBox.StandardButton.Yes:
            return
        try:
            try:
                ok = self.layer.commitChanges(self._started_edit)
            except TypeError:
                ok = self.layer.commitChanges()
        except Exception:
            log(TITLE, traceback.format_exc())
            ok = False
        if ok:
            self._undo_index = None
            self._started_edit = False
            self.status("Layer edits saved.", SUCCESS)
        else:
            errs = "; ".join(self.layer.commitErrors()[:3]) if hasattr(self.layer, "commitErrors") else ""
            self.status("Saving failed: %s" % errs, CRITICAL)
        self._rescan()
