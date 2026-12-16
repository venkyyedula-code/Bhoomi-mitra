# -*- coding: utf-8 -*-
"""Super explode - break lines at every vertex and at every joint, so no line error is left.

* Break at every VERTEX   - each straight piece becomes its own line (like Explode in AutoCAD).
* Break at every JOINT    - lines are cut where they cross, touch or end on another line (of the same layer or of
                            the other layers you tick), all with exactly the same coordinate on both sides.
* Super explode           - both of the above.
"""
import logging
import traceback

from qgis.PyQt.QtCore import Qt
from qgis.PyQt.QtWidgets import (QAbstractItemView, QButtonGroup, QComboBox, QDoubleSpinBox, QHBoxLayout, QLabel,
                                 QListWidget, QListWidgetItem, QVBoxLayout)
from qgis.core import QgsFeature, QgsGeometry, QgsPointXY, QgsProject, QgsVectorLayer, QgsVectorLayerUtils, QgsWkbTypes

from . import explode_calc as ec
from .edit_session import CRITICAL, EditSession, SUCCESS, WARNING
from .splitter_core import GEOM_LINE, GEOM_POLYGON, _writable_field_indexes
from .survey_common import SurveyDialog, log, make_frame, xform
from .ui_kit import TOGGLE_QSS, fit_dialog, info_label, primary, toggle_button

TITLE = "Bhoomi Mitra – Super Explode"


def _lines_of(geom):
    """[[(x, y), ...], ...] of a line or polygon geometry (rings count as closed lines)."""
    try:
        geom.convertToStraightSegment()
    except Exception as _exc:
        logging.getLogger(__name__).debug("%s", _exc)
    t = QgsWkbTypes.geometryType(geom.wkbType())
    out = []
    if t == GEOM_LINE:
        parts = geom.asMultiPolyline() if geom.isMultipart() else [geom.asPolyline()]
        out = [[(p.x(), p.y()) for p in ln] for ln in parts]
    elif t == GEOM_POLYGON:
        polys = geom.asMultiPolygon() if geom.isMultipart() else [geom.asPolygon()]
        out = [[(p.x(), p.y()) for p in r] for rings in polys for r in rings]
    return [ln for ln in out if len(ln) >= 2]


class ExplodeDialog(SurveyDialog):
    TITLE = TITLE

    def __init__(self, iface, parent=None):
        super().__init__(iface, parent)
        self._build()
        self._fill()

    def _build(self):
        root = QVBoxLayout(self)
        root.setSpacing(6)
        root.addWidget(info_label(
            "Breaks lines <b>at every joint</b> so no line error (undershoot, overshoot, missing node) is left. "
            "Every joint gets the same coordinate on both lines."))
        root.addWidget(QLabel("<b>1. Lines to break</b>"))
        self.cb_src = QComboBox()
        root.addWidget(self.cb_src)
        self.btn_sel = toggle_button("Only the selected lines", "Break only the selected features of the layer")
        root.addWidget(self.btn_sel)

        root.addWidget(QLabel("<b>2. Where to break</b>"))
        r = QHBoxLayout()
        self.btn_super = toggle_button("Super explode", "Every vertex AND every joint", checked=True)
        self.btn_joint = toggle_button("Every joint", "Only where lines cross, touch or end on another line")
        self.btn_vert = toggle_button("Every vertex", "Every straight piece becomes its own line")
        grp = QButtonGroup(self)
        grp.setExclusive(True)
        for b in (self.btn_super, self.btn_joint, self.btn_vert):
            grp.addButton(b)
            b.setMinimumHeight(30)
            r.addWidget(b)
        self._grp = grp
        root.addLayout(r)

        root.addWidget(QLabel("<b>3. Break with (joints)</b>"))
        self.btn_same = toggle_button("Same layer (always)", "Lines of the same layer break at each other", checked=True)
        self.btn_same.setEnabled(False)
        root.addWidget(self.btn_same)
        root.addWidget(info_label("Also tick other line / polygon layers whose lines should break these lines:"))
        self.lst = QListWidget()
        self.lst.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
        self.lst.setMaximumHeight(90)
        root.addWidget(self.lst)
        self.btn_both = toggle_button("Also break the ticked line layers at these joints",
                                      "The ticked LINE layers are cut at the same joints (edited in place)")
        root.addWidget(self.btn_both)

        r = QHBoxLayout()
        r.addWidget(QLabel("Joint tolerance:"))
        self.sp_tol = QDoubleSpinBox()
        self.sp_tol.setDecimals(4)
        self.sp_tol.setRange(0.0, 100.0)
        self.sp_tol.setValue(0.001)
        self.sp_tol.setSuffix(" m")
        self.sp_tol.setToolTip("Lines that stop or pass this close to another line count as touching")
        r.addWidget(self.sp_tol)
        r.addStretch()
        root.addLayout(r)

        root.addWidget(QLabel("<b>4. Save to</b>"))
        self.btn_in = toggle_button("Same layer (replace)", "Replace each line by its pieces, attributes are kept",
                                    checked=True)
        self.btn_out = toggle_button("Another line layer", "Write the pieces to the layer chosen below")
        r = QHBoxLayout()
        g2 = QButtonGroup(self)
        g2.setExclusive(True)
        for b in (self.btn_in, self.btn_out):
            g2.addButton(b)
            b.setMinimumHeight(28)
            r.addWidget(b)
        self._g2 = g2
        root.addLayout(r)
        self.cb_out = QComboBox()
        self.cb_out.setEnabled(False)
        root.addWidget(self.cb_out)
        self.btn_out.toggled.connect(self.cb_out.setEnabled)

        self.btn_run = primary(self.button("✔ Explode"))
        root.addWidget(self.btn_run)
        self.lbl = info_label("")
        root.addWidget(self.lbl)
        self.btn_close = self.button("Close")
        self.btn_close.setStyleSheet(TOGGLE_QSS)
        root.addWidget(self.btn_close)
        self.btn_run.setDefault(True)             # Enter runs it
        self.btn_run.setAutoDefault(True)
        self.btn_run.clicked.connect(lambda *_: self.run())
        self.btn_close.clicked.connect(lambda *_: self.close())
        fit_dialog(self, 420, 640)

    def _fill(self):
        active = self.iface.activeLayer()
        self.cb_src.clear()
        self.lst.clear()
        for lyr in QgsProject.instance().mapLayers().values():
            if not isinstance(lyr, QgsVectorLayer) or not lyr.isValid():
                continue
            gt = QgsWkbTypes.geometryType(lyr.wkbType())
            if gt == GEOM_LINE:
                self.cb_src.addItem(lyr.name(), lyr.id())
            if gt in (GEOM_LINE, GEOM_POLYGON):
                it = QListWidgetItem(lyr.name())
                it.setData(Qt.ItemDataRole.UserRole, lyr.id())
                it.setFlags(it.flags() | Qt.ItemFlag.ItemIsUserCheckable)
                it.setCheckState(Qt.CheckState.Unchecked)
                self.lst.addItem(it)
        if active is not None:
            i = self.cb_src.findData(active.id())
            if i >= 0:
                self.cb_src.setCurrentIndex(i)
        lyr = QgsProject.instance().mapLayer(self.cb_src.currentData() or "")
        if lyr is not None and lyr.selectedFeatureCount() > 0:
            self.btn_sel.setChecked(True)          # lines are already selected: use them, no extra click
        self.fill_layer_combo(self.cb_out, "line", "New temporary layer “Exploded lines”")

    # ---------------------------------------------------------------------------------------------
    def _ticked(self, src_id):
        out = []
        for i in range(self.lst.count()):
            it = self.lst.item(i)
            if it.checkState() == Qt.CheckState.Checked and it.data(Qt.ItemDataRole.UserRole) != src_id:
                lyr = QgsProject.instance().mapLayer(it.data(Qt.ItemDataRole.UserRole))
                if lyr is not None:
                    out.append(lyr)
        return out

    def run(self):
        try:
            self._run()
        except Exception:
            log(TITLE, traceback.format_exc())
            self.status("Super explode stopped: see the Log Messages panel.", CRITICAL, self.lbl)

    def _run(self):
        src = QgsProject.instance().mapLayer(self.cb_src.currentData() or "")
        if src is None:
            self.status("Choose a line layer first.", WARNING, self.lbl)
            return
        feats = list(src.selectedFeatures()) if self.btn_sel.isChecked() else list(src.getFeatures())
        if not feats:
            self.status("No lines to break (select some lines or untick “Only the selected lines”).", WARNING,
                        self.lbl)
            return
        at_vertices = self.btn_super.isChecked() or self.btn_vert.isChecked()
        at_joints = self.btn_super.isChecked() or self.btn_joint.isChecked()
        others = self._ticked(src.id())
        # work in the layer's own CRS when it is projected; in a local metric frame when it is geographic
        crs = src.crs()
        to_work = from_work = None
        if crs.isGeographic():
            c = feats[0].geometry().boundingBox().center()
            frame = make_frame(crs, QgsPointXY(c.x(), c.y()))
            to_work, from_work = xform(crs, frame), xform(frame, crs)
        tol = self.sp_tol.value()

        def fwd(geom):
            g = QgsGeometry(geom)
            if to_work is not None:
                g.transform(to_work)
            return g

        def back(pts):
            if from_work is None:
                return [QgsPointXY(x, y) for x, y in pts]
            return [from_work.transform(QgsPointXY(x, y)) for x, y in pts]

        refs = []
        for lyr in others:
            xf = None if lyr.crs() == crs else xform(lyr.crs(), crs)
            for f in lyr.getFeatures():
                g = QgsGeometry(f.geometry())
                if g.isNull():
                    continue
                if xf is not None:
                    g.transform(xf)
                refs.extend(_lines_of(fwd(g)))

        lines, owner = [], []                              # every part of every feature
        for k, f in enumerate(feats):
            for ln in _lines_of(fwd(f.geometry())):
                lines.append(ln)
                owner.append(k)
        # the other features of the layer are met too, even if only some are selected
        sel_ids = {f.id() for f in feats}
        if self.btn_sel.isChecked():
            for f in src.getFeatures():
                if f.id() not in sel_ids:
                    refs.extend(_lines_of(fwd(f.geometry())))
        self.status("Breaking %d line(s)…" % len(lines), WARNING, self.lbl)
        pieces = ec.break_lines(lines, refs, tol, at_vertices, at_joints)
        per_feat = {}
        for k, pcs in zip(owner, pieces):
            per_feat.setdefault(k, []).extend(pcs)
        n_before, n_after = len(lines), sum(len(p) for p in pieces)

        # ---- write ---------------------------------------------------------------------------
        if self.btn_out.isChecked():
            tid = self.cb_out.currentData()
            target = self.output_layer(tid, "line", crs, "Exploded lines", "name:string(40)")
            new = []
            for k, f in enumerate(feats):
                for pc in per_feat.get(k, []):
                    new.append((QgsGeometry.fromPolylineXY(back(pc)),
                                {fld.name(): f[fld.name()] for fld in src.fields()}
                                if target is src or tid else {}))
            if target is None or not self.write_features(target, tid is None, new, "Super explode"):
                return
        else:
            if not self._replace(src, feats, per_feat, back):
                return
        done_other = 0
        if self.btn_both.isChecked() and at_joints:
            done_other = self._break_others(others, crs, fwd, back, lines, tol)
        msg = "%d line(s) → %d piece(s)" % (n_before, n_after)
        if done_other:
            msg += "; %d other layer(s) broken at the same joints" % done_other
        self.status(msg + ". Ctrl+Z undoes it.", SUCCESS, self.lbl)

    def _replace(self, layer, feats, per_feat, back):
        sess = EditSession(layer, "Super explode")
        if not sess.begin():
            self.status("Could not switch %s to edit mode." % layer.name(), CRITICAL, self.lbl)
            return False
        ok = True
        try:
            multi = QgsWkbTypes.isMultiType(layer.wkbType())
            for k, f in enumerate(feats):
                pcs = per_feat.get(k, [])
                if not pcs:
                    continue
                geoms = [QgsGeometry.fromPolylineXY(back(p)) for p in pcs]
                if len(geoms) == 1:
                    g = geoms[0]
                    if multi:
                        g.convertToMultiType()
                    ok = layer.changeGeometry(f.id(), g) and ok
                    continue
                first = geoms[0]
                if multi:
                    first.convertToMultiType()
                live_f = layer.getFeature(f.id())
                src = live_f if live_f.isValid() else f
                writable = _writable_field_indexes(layer)
                base_attrs = {i: src.attribute(i) for i in writable}
                ok = layer.changeGeometry(f.id(), first) and ok
                for g in geoms[1:]:
                    if multi:
                        g.convertToMultiType()
                    nf = QgsVectorLayerUtils.createFeature(layer, g, dict(base_attrs))
                    for i, v in base_attrs.items():
                        nf.setAttribute(i, v)
                    ok = layer.addFeature(nf) and ok
        except Exception:
            log(TITLE, traceback.format_exc())
            ok = False
        sess.end(ok)
        if not ok:
            self.status("Could not change the layer – nothing was changed.", CRITICAL, self.lbl)
        return ok

    def _break_others(self, others, crs, fwd, back, src_lines, tol):
        """Cut the ticked LINE layers at their joints with the source lines (edited in place)."""
        n = 0
        for lyr in others:
            if QgsWkbTypes.geometryType(lyr.wkbType()) != GEOM_LINE:
                continue
            xf = None if lyr.crs() == crs else xform(lyr.crs(), crs)
            xb = None if lyr.crs() == crs else xform(crs, lyr.crs())
            feats = list(lyr.getFeatures())
            lines, owner = [], []
            for k, f in enumerate(feats):
                g = QgsGeometry(f.geometry())
                if xf is not None:
                    g.transform(xf)
                for ln in _lines_of(fwd(g)):
                    lines.append(ln)
                    owner.append(k)
            res = ec.break_lines(lines, src_lines, tol, False, True)
            per = {}
            for k, pcs in zip(owner, res):
                per.setdefault(k, []).extend(pcs)
            if sum(len(p) for p in res) == len(lines):
                continue

            def back2(pts, _b=back, _xb=xb):
                q = _b(pts)
                return q if _xb is None else [_xb.transform(p) for p in q]
            if self._replace(lyr, feats, per, back2):
                n += 1
        return n

    def cleanup(self):
        super().cleanup()
