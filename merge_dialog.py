# -*- coding: utf-8 -*-
"""Merge: the user chooses which polygon's attributes live on in the merged polygon."""
import logging
from qgis.PyQt.QtCore import Qt
from qgis.PyQt.QtGui import QColor
from qgis.PyQt.QtWidgets import (QAbstractItemView, QButtonGroup, QComboBox, QDialog, QGroupBox, QHBoxLayout,
                                 QHeaderView, QLabel, QPushButton, QRadioButton, QTableWidget, QTableWidgetItem,
                                 QVBoxLayout, QWidget)
from qgis.gui import QgsRubberBand
from .canvas_items import TrackedBand, TrackedMarker

from .merge_polygons import largest_feature
from .splitter_core import GEOM_POLYGON, _writable_field_indexes, ground_area
from .ui_kit import info_label, primary, fit_dialog

TITLE = "Bhoomi Mitra – merge polygons"
MAX_COLS = 6                    # attribute columns shown in the polygon list


def _txt(v):
    if v is None or str(v) == "NULL":
        return "(empty)"
    return str(v)


class MergeDialog(QDialog):
    """Modal. After exec(): keep_id() and field_sources() tell which attributes survive."""

    def __init__(self, iface, layer, feats, warning="", parent=None):
        super().__init__(parent)
        self.iface, self.layer, self.feats = iface, layer, list(feats)
        self.canvas = iface.mapCanvas()
        self.setWindowTitle(TITLE)
        self._rb = None
        writable = set(_writable_field_indexes(layer))
        self.fields = [f.name() for i, f in enumerate(layer.fields()) if i in writable]
        self._default = largest_feature(self.feats).id()
        self._loading = False

        root = QVBoxLayout(self)
        root.setSpacing(6)
        root.addWidget(info_label(
            "<b>%d polygons will become one.</b> The merged polygon can keep the attributes (number, label, owner …) "
            "of only one of them. <b>Choose which polygon's attributes to keep</b> – the others are removed. "
            "Click a row to see that polygon on the map." % len(self.feats)))
        if warning:
            root.addWidget(info_label("⚠ " + warning, "warn"))

        # --- 1. which polygon --------------------------------------------------------------------
        cols = ["Keep", "Area (acres)"] + self.fields[:MAX_COLS]
        self.tbl = QTableWidget(len(self.feats), len(cols))
        self.tbl.setHorizontalHeaderLabels(cols)
        self.tbl.verticalHeader().setVisible(False)
        self.tbl.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.tbl.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.tbl.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.tbl.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        self.tbl.horizontalHeader().setStretchLastSection(True)
        self.grp = QButtonGroup(self)
        for r, f in enumerate(self.feats):
            rb = QRadioButton()
            self.grp.addButton(rb, r)
            holder = QWidget()
            hl = QHBoxLayout(holder)
            hl.setContentsMargins(0, 0, 0, 0)
            hl.setAlignment(Qt.AlignmentFlag.AlignCenter)
            hl.addWidget(rb)
            self.tbl.setCellWidget(r, 0, holder)
            try:
                area = ground_area(layer, f.geometry(), "acre")
                a_txt = "%.3f%s" % (area, "  (largest)" if f.id() == self._default else "")
            except Exception:
                a_txt = ""
            self.tbl.setItem(r, 1, QTableWidgetItem(a_txt))
            for c, name in enumerate(self.fields[:MAX_COLS]):
                self.tbl.setItem(r, 2 + c, QTableWidgetItem(_txt(f[name])))
            tip = "\n".join("%s = %s" % (n, _txt(f[n])) for n in self.fields)
            for c in range(1, len(cols)):
                it = self.tbl.item(r, c)
                if it is not None:
                    it.setToolTip("Polygon #%d\n%s" % (f.id(), tip))
            if f.id() == self._default:
                rb.setChecked(True)
        self.tbl.setMinimumHeight(min(60 + 28 * len(self.feats), 220))
        root.addWidget(self.tbl, 1)
        if len(self.fields) > MAX_COLS:
            root.addWidget(info_label("Only the first %d attribute columns are shown; hover a row for all of them."
                                      % MAX_COLS))

        # --- 2. optional: field by field -------------------------------------------------------
        self.box = QGroupBox("Advanced: take some values from another polygon (field by field)")
        self.box.setCheckable(True)
        self.box.setChecked(False)
        bl = QVBoxLayout(self.box)
        bl.addWidget(info_label("Every field starts with the value of the polygon chosen above. "
                                "Change a field here to take its value from a different polygon."))
        self.ftbl = QTableWidget(len(self.fields), 2)
        self.ftbl.setHorizontalHeaderLabels(["Field", "Take the value from"])
        self.ftbl.verticalHeader().setVisible(False)
        self.ftbl.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.ftbl.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        self.ftbl.horizontalHeader().setStretchLastSection(True)
        self.combos = {}
        for r, name in enumerate(self.fields):
            self.ftbl.setItem(r, 0, QTableWidgetItem(name))
            cb = QComboBox()
            for f in self.feats:
                cb.addItem("%s   (polygon #%d)" % (_txt(f[name]), f.id()), f.id())
            self.ftbl.setCellWidget(r, 1, cb)
            self.combos[name] = cb
        self.ftbl.setMinimumHeight(min(60 + 28 * max(len(self.fields), 1), 200))
        bl.addWidget(self.ftbl)
        self.box.toggled.connect(self._box_toggled)
        root.addWidget(self.box)
        self.box.setVisible(bool(self.fields))
        self._box_toggled(False)

        self.lbl = info_label("")
        root.addWidget(self.lbl)
        row = QHBoxLayout()
        row.addStretch()
        self.btn_ok = primary(QPushButton("Merge"))
        self.btn_cancel = QPushButton("Cancel")
        self.btn_cancel.setAutoDefault(False)
        row.addWidget(self.btn_ok)
        row.addWidget(self.btn_cancel)
        root.addLayout(row)

        self.grp.idClicked.connect(self._keeper_changed) if hasattr(self.grp, "idClicked") \
            else self.grp.buttonClicked[int].connect(self._keeper_changed)
        self.tbl.currentCellChanged.connect(lambda r, *_: self._row_clicked(r))
        self.btn_ok.clicked.connect(self.accept)
        self.btn_cancel.clicked.connect(self.reject)
        self._keeper_changed(self.grp.checkedId())
        fit_dialog(self, 560, 400)

    # ------------------------------------------------------------------
    def keep_id(self):
        r = self.grp.checkedId()
        return self.feats[r].id() if 0 <= r < len(self.feats) else self._default

    def field_sources(self):
        """{field: polygon id} - empty unless the advanced box is ticked."""
        if not self.box.isChecked():
            return {}
        return {name: cb.currentData() for name, cb in self.combos.items()}

    # ------------------------------------------------------------------
    def _box_toggled(self, on):
        self.ftbl.setEnabled(on)

    def _row_clicked(self, row):
        """Clicking a row chooses that polygon (not only highlights it)."""
        b = self.grp.button(row)
        if b is not None:
            b.setChecked(True)
            self._keeper_changed(row)

    def _keeper_changed(self, row):
        """The chosen polygon changed: every field follows it again, and it is shown on the map."""
        keep = self.keep_id()
        for cb in self.combos.values():
            i = cb.findData(keep)
            if i >= 0:
                cb.setCurrentIndex(i)
        self._show_row(row)
        self.lbl.setText("The merged polygon keeps the attributes of <b>polygon #%d</b>." % keep)

    def _show_row(self, row):
        self._clear_rb()
        if not (0 <= row < len(self.feats)):
            return
        try:
            self._rb = TrackedBand(self.canvas, GEOM_POLYGON)
            self._rb.setColor(QColor(255, 140, 0))
            self._rb.setFillColor(QColor(255, 140, 0, 70))
            self._rb.setWidth(3)
            self._rb.setToGeometry(self.feats[row].geometry(), self.layer)
        except Exception:
            self._rb = None

    def _clear_rb(self):
        if self._rb is not None:
            try:
                self._rb.reset(GEOM_POLYGON)
                self.canvas.scene().removeItem(self._rb)
            except Exception as _exc:
                logging.getLogger(__name__).debug("%s", _exc)
            self._rb = None

    def done(self, r):
        self._clear_rb()
        super().done(r)
