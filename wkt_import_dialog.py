# -*- coding: utf-8 -*-
"""Import WKT polygons from an Excel / CSV table into a NEW polygon layer (no layer needed beforehand).

1. Choose the .xlsx / .csv file (and the sheet).   2. Say which column holds the WKT and which CRS the
coordinates are in.   3. Read & check - every row gets a tick / warning / cross.   4. Create the layer.
All other columns become attributes of the polygons.
"""
import logging
import os
import traceback
from urllib.parse import quote

from qgis.PyQt.QtCore import Qt
from qgis.PyQt.QtGui import QColor
from qgis.PyQt.QtWidgets import (QAbstractItemView, QApplication, QCheckBox, QComboBox, QDialog, QFileDialog,
                                 QGroupBox, QHBoxLayout, QHeaderView, QLabel, QLineEdit, QPushButton, QTableWidget,
                                 QTableWidgetItem, QVBoxLayout)
from qgis.core import (QgsCoordinateTransform, QgsDistanceArea, QgsFeature, QgsGeometry, QgsMessageLog, QgsProject,
                       QgsVectorFileWriter, QgsVectorLayer)
from qgis.gui import QgsProjectionSelectionWidget

from . import recover_core as rc
from . import wkt_table as wt
from .edit_session import CRITICAL, SUCCESS, WARNING
from .ui_kit import add_banner, info_label, primary, fit_dialog

TITLE = "Bhoomi Mitra – import polygons from Excel / CSV (WKT)"
ICON = {rc.LEVEL_OK: "✔", rc.LEVEL_WARN: "⚠", rc.LEVEL_BLOCK: "✖"}
BG = {rc.LEVEL_OK: QColor(220, 240, 220), rc.LEVEL_WARN: QColor(255, 236, 200), rc.LEVEL_BLOCK: QColor(255, 215, 215)}
SHOW_ROWS = 3000
SHOW_ATTRS = 3


def acres(geom, crs):
    """Ground area of geom (in crs) in acres - ellipsoidal for degrees, plain for projected coordinates."""
    try:
        da = QgsDistanceArea()
        da.setSourceCrs(crs, QgsProject.instance().transformContext())
        da.setEllipsoid(QgsProject.instance().ellipsoid() or crs.ellipsoidAcronym() or "")
        m2 = da.measureArea(geom)
        try:
            from qgis.core import QgsUnitTypes
            return da.convertAreaMeasurement(m2, QgsUnitTypes.AreaAcres)
        except Exception:
            from qgis.core import Qgis
            return da.convertAreaMeasurement(m2, Qgis.AreaUnit.Acres)
    except Exception:
        return geom.area() / 4046.8564224


class WktImportDialog(QDialog):
    def __init__(self, iface, parent=None):
        super().__init__(parent)
        self.iface = iface
        self.canvas = iface.mapCanvas()
        self.setWindowTitle(TITLE)
        self.setModal(False)
        self.rows = []                      # raw table rows (header included)
        self.headers, self.data = [], []
        self.results = []                   # one dict per data row after "Read & check"
        self.layer = None
        self._built_for = None

        root = QVBoxLayout(self)
        root.setSpacing(6)

        # --- 1. file ----------------------------------------------------------------------------
        g1 = QGroupBox("1. Choose the Excel or CSV file")
        l1 = QVBoxLayout(g1)
        r = QHBoxLayout()
        self.ed_file = QLineEdit()
        self.ed_file.setReadOnly(True)
        self.ed_file.setPlaceholderText("No file chosen (.xlsx or .csv)")
        self.btn_browse = QPushButton("Browse…")
        self.btn_browse.setAutoDefault(False)
        r.addWidget(self.ed_file, 1)
        r.addWidget(self.btn_browse)
        l1.addLayout(r)
        r = QHBoxLayout()
        r.addWidget(QLabel("Sheet:"))
        self.cb_sheet = QComboBox()
        r.addWidget(self.cb_sheet, 1)
        self.chk_header = QCheckBox("First row has the column names")
        self.chk_header.setChecked(True)
        r.addWidget(self.chk_header)
        l1.addLayout(r)
        self.lbl_file = info_label("")
        l1.addWidget(self.lbl_file)
        root.addWidget(g1)

        # --- 2. columns + CRS -----------------------------------------------------------------------
        g2 = QGroupBox("2. Which column is the WKT, and in which coordinate system?")
        l2 = QVBoxLayout(g2)
        r = QHBoxLayout()
        r.addWidget(QLabel("WKT column:"))
        self.cb_wkt = QComboBox()
        self.cb_wkt.setToolTip("The column with text such as POLYGON((x y, x y, …))")
        r.addWidget(self.cb_wkt, 1)
        l2.addLayout(r)
        r = QHBoxLayout()
        r.addWidget(QLabel("Coordinate system (CRS):"))
        self.crs = QgsProjectionSelectionWidget()
        self.crs.setCrs(self.canvas.mapSettings().destinationCrs())
        r.addWidget(self.crs, 1)
        l2.addLayout(r)
        l2.addWidget(info_label("Choose the CRS the coordinates were written in (for example the UTM zone or EPSG "
                                "code of your survey). A wrong CRS puts the polygons in the wrong place."))
        self.chk_swap = QCheckBox("Coordinates are written Y X (latitude first) – swap them")
        self.chk_repair = QCheckBox("Repair damaged shapes automatically (self-touching rings, bow-ties …)")
        self.chk_repair.setChecked(True)
        self.chk_keep = QCheckBox("Keep the WKT text as an attribute column (makes the layer heavier)")
        for c in (self.chk_swap, self.chk_repair, self.chk_keep):
            l2.addWidget(c)
        r = QHBoxLayout()
        self.btn_check = primary(QPushButton("Read && check the polygons"))
        self.btn_check.setEnabled(False)
        r.addWidget(self.btn_check)
        r.addStretch()
        l2.addLayout(r)
        root.addWidget(g2)

        # --- 3. result ---------------------------------------------------------------------------------
        self.lbl_sum = info_label("")
        root.addWidget(self.lbl_sum)
        self.tbl = QTableWidget(0, 4)
        self.tbl.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.tbl.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.tbl.verticalHeader().setVisible(False)
        self.tbl.setMinimumHeight(100)
        self.tbl.horizontalHeader().setStretchLastSection(True)
        root.addWidget(self.tbl, 1)

        # --- 4. create ---------------------------------------------------------------------------------
        g4 = QGroupBox("3. Create the polygon layer")
        l4 = QHBoxLayout(g4)
        l4.addWidget(QLabel("Layer name:"))
        self.ed_name = QLineEdit("Imported polygons")
        l4.addWidget(self.ed_name, 1)
        self.btn_create = primary(QPushButton("✔ Create polygon layer"))
        self.btn_create.setEnabled(False)
        l4.addWidget(self.btn_create)
        root.addWidget(g4)
        r = QHBoxLayout()
        self.btn_save = QPushButton("Save as GeoPackage…")
        self.btn_save.setToolTip("The new layer is temporary. Save it to a file to keep it.")
        self.btn_save.setEnabled(False)
        self.btn_copy = QPushButton("Copy the problem list")
        self.btn_copy.setToolTip("Copies the rows that were skipped or repaired (to paste into Excel)")
        self.btn_close = QPushButton("Close")
        for b in (self.btn_save, self.btn_copy, self.btn_close):
            b.setAutoDefault(False)
        r.addWidget(self.btn_save)
        r.addWidget(self.btn_copy)
        r.addStretch()
        r.addWidget(self.btn_close)
        root.addLayout(r)
        self.lbl_status = info_label("")
        root.addWidget(self.lbl_status)

        self.btn_browse.clicked.connect(lambda *_: self.browse())
        self.cb_sheet.currentIndexChanged.connect(lambda *_: self._load())
        self.chk_header.toggled.connect(lambda *_: self._load())
        self.btn_check.clicked.connect(lambda *_: self.check())
        self.btn_create.clicked.connect(lambda *_: self.create())
        self.btn_save.clicked.connect(lambda *_: self.save_gpkg())
        self.btn_copy.clicked.connect(lambda *_: self.copy_problems())
        self.btn_close.clicked.connect(lambda *_: self.close())
        fit_dialog(self, 500, 460)
        add_banner(self, "wkt_import", "<b>1.</b> Choose the file. &nbsp; <b>2.</b> Pick the WKT column and the CRS. "
                                       "&nbsp; <b>3.</b> <b>Read &amp; check</b>. &nbsp; <b>4.</b> <b>Create polygon layer</b>.")

    # ------------------------------------------------------------------
    def _say(self, text, kind="info"):
        col = {"info": "#455a64", "ok": "#1b5e20", "warn": "#e65100", "error": "#b71c1c"}[kind]
        self.lbl_status.setStyleSheet("QLabel { color: %s; }" % col)
        self.lbl_status.setText(text)

    def browse(self):
        path, _f = QFileDialog.getOpenFileName(
            self, "Choose the Excel or CSV file", self.ed_file.text() or "",
            "Excel / CSV (*.xlsx *.xlsm *.csv *.txt *.tsv);;All files (*)")
        if not path:
            return
        self.ed_file.setText(path)
        self.ed_name.setText(os.path.splitext(os.path.basename(path))[0])
        self.cb_sheet.blockSignals(True)
        self.cb_sheet.clear()
        try:
            for n in wt.sheet_names(path):
                self.cb_sheet.addItem(n)
        except wt.TableError as e:
            self.cb_sheet.blockSignals(False)
            self._say(str(e), "error")
            return
        self.cb_sheet.setEnabled(self.cb_sheet.count() > 0)
        self.cb_sheet.blockSignals(False)
        self._load()

    def _load(self):
        path = self.ed_file.text()
        self.results = []
        self._fill_table()
        self.btn_create.setEnabled(False)
        self.btn_check.setEnabled(False)
        if not path:
            return
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        try:
            self.rows = wt.read_table(path, self.cb_sheet.currentText() or None)
        except wt.TableError as e:
            self.rows = []
            self.lbl_file.setText("<span style='color:#b71c1c'>%s</span>" % e)
            return
        except Exception as e:
            QgsMessageLog.logMessage(traceback.format_exc(), TITLE)
            self.rows = []
            self.lbl_file.setText("<span style='color:#b71c1c'>Could not read the file: %s</span>" % e)
            return
        finally:
            QApplication.restoreOverrideCursor()
        self.headers, self.data = wt.split_header(self.rows, self.chk_header.isChecked())
        self.cb_wkt.clear()
        for i, h in enumerate(self.headers):
            self.cb_wkt.addItem("%s  (column %d)" % (h, i + 1), i)
        guess = wt.guess_wkt_column(self.headers, self.data)
        if guess >= 0:
            self.cb_wkt.setCurrentIndex(guess)
        n = len(self.data)
        if n == 0:
            self.lbl_file.setText("<span style='color:#b71c1c'>The table has no data rows.</span>")
            return
        self.lbl_file.setText("%d row(s), %d column(s) found.%s" % (
            n, len(self.headers), "" if guess >= 0 else " <span style='color:#e65100'>No column looks like WKT "
                                                        "– choose it yourself.</span>"))
        self.btn_check.setEnabled(True)

    # ------------------------------------------------------------------
    def check(self):
        col = self.cb_wkt.currentData()
        if col is None or not self.data:
            return
        crs = self.crs.crs()
        repair = self.chk_repair.isChecked()
        swap = self.chk_swap.isChecked()
        first = 2 if self.chk_header.isChecked() else 1
        geographic = crs.isGeographic()
        out = []
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        try:
            for i, row in enumerate(self.data):
                res = {"row": first + i, "level": rc.LEVEL_OK, "note": "", "geom": None, "area": 0.0, "src": row}
                text = row[col] if col < len(row) else None
                g, err = rc.parse_wkt(text, None, None)
                if g is None:
                    res.update(level=rc.LEVEL_BLOCK, note=err)
                    out.append(res)
                    continue
                if swap:
                    from qgis.PyQt.QtGui import QTransform
                    g.transform(QTransform(0, 1, 1, 0, 0, 0))
                if not g.isGeosValid():
                    if repair:
                        g2, note = rc.repair(g)
                        if g2 is None:
                            res.update(level=rc.LEVEL_BLOCK, note="invalid shape: " + rc.why_invalid(g))
                            out.append(res)
                            continue
                        g, res["level"], res["note"] = g2, rc.LEVEL_WARN, note
                    else:
                        res.update(level=rc.LEVEL_BLOCK, note="invalid shape: " + rc.why_invalid(g))
                        out.append(res)
                        continue
                bb = g.boundingBox()
                inside_deg = abs(bb.xMinimum()) <= 180 and abs(bb.xMaximum()) <= 180 \
                    and abs(bb.yMinimum()) <= 90 and abs(bb.yMaximum()) <= 90
                if geographic and not inside_deg:
                    res.update(level=rc.LEVEL_BLOCK,
                               note="coordinates are not degrees – choose the projected CRS they belong to "
                                    "(or swap X / Y)")
                    out.append(res)
                    continue
                if not geographic and inside_deg and res["level"] == rc.LEVEL_OK:
                    res.update(level=rc.LEVEL_WARN, note="coordinates look like degrees but the CRS is projected")
                res["geom"] = g
                res["area"] = acres(g, crs)
                if res["area"] <= 0:
                    res.update(level=rc.LEVEL_BLOCK, note="the polygon has no area", geom=None)
                out.append(res)
        finally:
            QApplication.restoreOverrideCursor()
        self.results = out
        self._fill_table()
        ok = sum(1 for r in out if r["level"] == rc.LEVEL_OK)
        warn = sum(1 for r in out if r["level"] == rc.LEVEL_WARN)
        bad = sum(1 for r in out if r["level"] == rc.LEVEL_BLOCK)
        self.lbl_sum.setText("<b>%d</b> row(s): <span style='color:#1b5e20'>✔ %d good</span> &nbsp; "
                             "<span style='color:#e65100'>⚠ %d repaired / to look at</span> &nbsp; "
                             "<span style='color:#b71c1c'>✖ %d cannot be used (skipped)</span>"
                             % (len(out), ok, warn, bad))
        self.btn_create.setEnabled(ok + warn > 0)
        self._say("Check the list, then press <b>Create polygon layer</b>." if ok + warn else
                  "No row could be read as a polygon – check the WKT column, the CRS and the swap option.",
                  "info" if ok + warn else "error")

    def _fill_table(self):
        t = self.tbl
        col = self.cb_wkt.currentData()
        attr_cols = [c for c in range(len(self.headers)) if c != col][:SHOW_ATTRS]
        heads = ["Row", "", "Note", "Area (acres)"] + [self.headers[c] for c in attr_cols]
        t.setColumnCount(len(heads))
        t.setHorizontalHeaderLabels(heads)
        shown = self.results[:SHOW_ROWS]
        t.setRowCount(len(shown))
        for i, r in enumerate(shown):
            vals = [str(r["row"]), ICON[r["level"]], r["note"], "%.4f" % r["area"] if r["geom"] is not None else ""]
            vals += ["" if (c >= len(r["src"]) or r["src"][c] is None) else str(r["src"][c]) for c in attr_cols]
            for c, txt in enumerate(vals):
                it = QTableWidgetItem(txt)
                it.setBackground(BG[r["level"]])
                t.setItem(i, c, it)
        t.resizeColumnsToContents()
        if len(self.results) > SHOW_ROWS:
            self.lbl_sum.setText(self.lbl_sum.text() + "<br>Only the first %d rows are listed here; all are imported."
                                 % SHOW_ROWS)

    # ------------------------------------------------------------------
    def create(self):
        use = [r for r in self.results if r["geom"] is not None and r["level"] != rc.LEVEL_BLOCK]
        if not use:
            return
        crs = self.crs.crs()
        wkt_col = self.cb_wkt.currentData()
        skip = set() if self.chk_keep.isChecked() else {wkt_col}
        cols = [c for c in range(len(self.headers)) if c not in skip]
        types = wt.infer_types([r["src"] for r in use], skip=skip)
        multi = any(r["geom"].isMultipart() for r in use)
        defs = []
        for c in cols:
            kind = types.get(c, "string")
            if kind == "integer":
                big = any(isinstance(r["src"][c], (int, float)) and abs(r["src"][c]) > 2147483647
                          for r in use if c < len(r["src"]) and r["src"][c] not in (None, ""))
                kind = "integer64" if big else "integer"
            defs.append("field=%s:%s" % (quote(self.headers[c], safe=""), kind))
        uri = "%s?%s" % ("MultiPolygon" if multi else "Polygon", "&".join(defs))
        name = self.ed_name.text().strip() or "Imported polygons"
        lyr = QgsVectorLayer(uri, name, "memory")
        if not lyr.isValid():
            self._say("Could not create the layer (check the column names).", "error")
            return
        lyr.setCrs(crs)
        feats = []
        for r in use:
            f = QgsFeature(lyr.fields())
            g = QgsGeometry(r["geom"])
            if multi:
                g.convertToMultiType()
            f.setGeometry(g)
            f.setAttributes([wt.to_typed(r["src"][c] if c < len(r["src"]) else None, types.get(c, "string"))
                             for c in cols])
            feats.append(f)
        res = lyr.dataProvider().addFeatures(feats)
        if not (res[0] if isinstance(res, tuple) else res):
            self._say("The layer refused the polygons.", "error")
            return
        lyr.updateExtents()
        QgsProject.instance().addMapLayer(lyr)
        self.layer = lyr
        try:
            self.iface.setActiveLayer(lyr)
            xf = QgsCoordinateTransform(crs, self.canvas.mapSettings().destinationCrs(), QgsProject.instance())
            self.canvas.setExtent(xf.transformBoundingBox(lyr.extent()).scaled(1.1))
            self.canvas.refresh()
        except Exception as _exc:
            logging.getLogger(__name__).debug("%s", _exc)
        skipped = len(self.results) - len(use)
        self.btn_save.setEnabled(True)
        msg = ("Created “%s” with %d polygon(s)%s. It is a temporary layer – press "
               "<b>Save as GeoPackage</b> to keep it." % (name, len(use),
                                                          "; %d row(s) skipped" % skipped if skipped else ""))
        self._say(msg, "ok")
        self.iface.messageBar().pushMessage(TITLE, "Created “%s” with %d polygon(s)." % (name, len(use)),
                                            level=SUCCESS, duration=8)

    def save_gpkg(self):
        if self.layer is None or QgsProject.instance().mapLayer(self.layer.id()) is None:
            return
        path, _f = QFileDialog.getSaveFileName(self, "Save as GeoPackage", self.layer.name() + ".gpkg",
                                               "GeoPackage (*.gpkg)")
        if not path:
            return
        if not path.lower().endswith(".gpkg"):
            path += ".gpkg"
        try:
            opts = QgsVectorFileWriter.SaveVectorOptions()
            opts.driverName = "GPKG"
            opts.fileEncoding = "UTF-8"
            opts.layerName = self.layer.name()
            write = getattr(QgsVectorFileWriter, "writeAsVectorFormatV3", None)      # QGIS 3.20+
            if write is not None:
                res = write(self.layer, path, QgsProject.instance().transformContext(), opts)
            else:                                                                    # QGIS 3.16 - 3.18
                res = QgsVectorFileWriter.writeAsVectorFormatV2(self.layer, path,
                                                                QgsProject.instance().transformContext(), opts)
            err = res[0]
            msg = res[1] if len(res) > 1 else ""
            ok = err == QgsVectorFileWriter.WriterError.NoError if hasattr(QgsVectorFileWriter, "WriterError") \
                else err == QgsVectorFileWriter.NoError
        except Exception as e:
            ok, msg = False, str(e)
        if not ok:
            self._say("Could not save the file: %s" % msg, "error")
            return
        saved = QgsVectorLayer("%s|layername=%s" % (path, self.layer.name()), self.layer.name(), "ogr")
        if not saved.isValid():
            saved = QgsVectorLayer(path, self.layer.name(), "ogr")
        if saved.isValid():
            QgsProject.instance().addMapLayer(saved)
            QgsProject.instance().removeMapLayer(self.layer.id())
            self.layer = saved
            self.iface.setActiveLayer(saved)
        self._say("Saved to %s and loaded in place of the temporary layer." % path, "ok")

    def copy_problems(self):
        lines = ["Row\tStatus\tNote"]
        for r in self.results:
            if r["level"] != rc.LEVEL_OK:
                lines.append("%d\t%s\t%s" % (r["row"], "skipped" if r["level"] == rc.LEVEL_BLOCK else "repaired",
                                             r["note"]))
        if len(lines) == 1:
            self._say("There are no problem rows.", "ok")
            return
        QApplication.clipboard().setText("\n".join(lines))
        self._say("Copied %d row(s) to the clipboard." % (len(lines) - 1), "ok")
