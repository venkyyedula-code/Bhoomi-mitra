# -*- coding: utf-8 -*-
"""Bhunaksha node check: find polygon nodes closer than 0.61 m, preview, fix manually or automatically."""
import logging
import csv
import traceback

from qgis.PyQt.QtCore import Qt, QTimer
from qgis.PyQt.QtGui import QColor
from qgis.PyQt.QtWidgets import (QAbstractItemView, QCheckBox, QComboBox, QDialog, QDoubleSpinBox,
                                 QFileDialog, QGroupBox, QHBoxLayout, QHeaderView, QLabel,
                                 QPushButton, QRadioButton, QTableWidget, QTableWidgetItem,
                                 QVBoxLayout)
from qgis.core import (QgsCoordinateTransform, QgsDistanceArea, QgsGeometry, QgsMessageLog,
                       QgsPointXY, QgsProject, QgsRectangle)
from qgis.gui import QgsMapTool, QgsRubberBand
from .safety import guard_tool
from .canvas_items import TrackedBand, TrackedMarker

from .osnap import OSnapper
from .ui_kit import fit_dialog
from . import node_check as nc
from . import node_cleaner
from .edit_session import CRITICAL, EditSession, INFO, SUCCESS, WARNING
from .splitter_core import GEOM_LINE, GEOM_POINT, _is_polygon, make_length_m

try:
    from qgis.gui import QgsSnapIndicator
except Exception:
    QgsSnapIndicator = None

TITLE = "Bhoomi Mitra \u2013 Bhunaksha Node Check"
MAX_MARKERS = 5000

try:
    _CIRCLE, _X, _CROSS, _BOX = (QgsRubberBand.ICON_CIRCLE, QgsRubberBand.ICON_X,
                                 QgsRubberBand.ICON_CROSS, QgsRubberBand.ICON_BOX)
except AttributeError:
    _CIRCLE, _X, _CROSS, _BOX = (QgsRubberBand.IconType.ICON_CIRCLE, QgsRubberBand.IconType.ICON_X,
                                 QgsRubberBand.IconType.ICON_CROSS, QgsRubberBand.IconType.ICON_BOX)

TYPE_TEXT = {nc.SAME_RING: "Close nodes (same polygon)",
             nc.BETWEEN: "Mismatched joint (different polygons)",
             nc.DUPLICATE: "Repeated node"}


def _log(msg):
    QgsMessageLog.logMessage(msg, "Bhoomi Mitra")


@guard_tool
class PickPointTool(QgsMapTool):
    """Click a position on the map (snapping honoured)."""

    def __init__(self, canvas, on_pick, on_cancel):
        super().__init__(canvas)
        self._on_pick, self._on_cancel = on_pick, on_cancel
        self._os = OSnapper(canvas)
        self.setCursor(Qt.CursorShape.CrossCursor)

    def canvasMoveEvent(self, e):
        self._os.point(e)

    def canvasReleaseEvent(self, e):
        if e.button() == Qt.MouseButton.RightButton:
            self._on_cancel()
            return
        self._on_pick(QgsPointXY(self._os.point(e)))

    def keyPressEvent(self, e):
        if e.key() == Qt.Key.Key_Escape:
            self._on_cancel()
            e.accept()

    def deactivate(self):
        self._os.hide()
        super().deactivate()


class NodeCheckDialog(QDialog):
    def __init__(self, iface, layer, parent=None):
        super().__init__(parent)
        self.iface, self.layer = iface, layer
        self.canvas = iface.mapCanvas()
        self.setWindowTitle(TITLE)
        self.setModal(False)
        fit_dialog(self, 460, 460)
        self.polys, self.sites, self.issues = {}, {}, []
        self.scale = (1.0, 1.0)
        self._bands = {}
        self._cur = None
        self._custom = None             # (x, y) layer units chosen on the map
        self._fixed = 0
        self._prev_tool = self.canvas.mapTool()
        self._pick_tool = None
        self._build()
        self._set_scale()
        if self.layer.selectedFeatureCount() or self.layer.featureCount() <= 3000:
            QTimer.singleShot(0, self.detect)

    # ------------------------------------------------------------------ UI
    def _build(self):
        root = QVBoxLayout(self)
        intro = QLabel("Bhunaksha rejects shapefiles whose polygon nodes (joints) are closer than the minimum "
                       "distance. <b>Detect</b> lists every pair of nodes below it, <b>preview</b> shows what a fix "
                       "would do, then fix them one by one (manual) or all at once (automatic). "
                       "Nodes shared exactly by neighbouring polygons are normal joints and are not listed.")
        intro.setWordWrap(True)
        root.addWidget(intro)

        g = QGroupBox("1. Detect")
        lg = QVBoxLayout(g)
        r = QHBoxLayout()
        r.addWidget(QLabel("Minimum distance between nodes (m):"))
        self.sp_tol = QDoubleSpinBox()
        self.sp_tol.setRange(0.001, 1000)
        self.sp_tol.setDecimals(3)
        self.sp_tol.setValue(nc.DEFAULT_TOL)
        r.addWidget(self.sp_tol)
        r.addStretch()
        lg.addLayout(r)
        r = QHBoxLayout()
        self.rb_all = QRadioButton("All polygons in the layer")
        self.rb_sel = QRadioButton("Selected polygons only")
        (self.rb_sel if self.layer.selectedFeatureCount() else self.rb_all).setChecked(True)
        self.chk_dup = QCheckBox("Also list repeated (identical) nodes")
        self.chk_dup.setChecked(True)
        for w in (self.rb_all, self.rb_sel, self.chk_dup):
            r.addWidget(w)
        lg.addLayout(r)
        r = QHBoxLayout()
        self.btn_detect = QPushButton("Detect nodes")
        self.btn_zoom_all = QPushButton("Zoom to all")
        self.btn_csv = QPushButton("Export list (CSV)\u2026")
        for w in (self.btn_detect, self.btn_zoom_all, self.btn_csv):
            r.addWidget(w)
        lg.addLayout(r)
        self.lbl_sum = QLabel("Press Detect.")
        self.lbl_sum.setWordWrap(True)
        lg.addWidget(self.lbl_sum)
        root.addWidget(g)

        self.table = QTableWidget(0, 6)
        self.table.setHorizontalHeaderLabels(["#", "Type", "Polygons", "Distance (m)", "X", "Y"])
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setSortingEnabled(False)
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        self.table.horizontalHeader().setStretchLastSection(True)
        self.table.setMinimumHeight(120)
        root.addWidget(self.table, 1)

        nav = QHBoxLayout()
        self.btn_prev = QPushButton("\u25c0 Previous")
        self.btn_next = QPushButton("Next \u25b6")
        self.btn_zoom = QPushButton("Zoom to selected")
        for w in (self.btn_prev, self.btn_next, self.btn_zoom):
            nav.addWidget(w)
        root.addLayout(nav)

        g2 = QGroupBox("2. Fix")
        l2 = QVBoxLayout(g2)
        r = QHBoxLayout()
        self.rb_auto = QRadioButton("Automatic")
        self.rb_man = QRadioButton("Manual")
        self.rb_auto.setChecked(True)
        r.addWidget(self.rb_auto)
        r.addWidget(self.rb_man)
        r.addStretch()
        l2.addLayout(r)
        r = QHBoxLayout()
        r.addWidget(QLabel("Automatic rule:"))
        self.cb_auto = QComboBox()
        self.cb_auto.addItem("Merge onto the shared node / sharper corner (recommended)", nc.KEEP_AUTO)
        self.cb_auto.addItem("Merge onto the first node", "first")
        self.cb_auto.addItem("Move both to their midpoint", nc.MIDPOINT)
        r.addWidget(self.cb_auto, 1)
        l2.addLayout(r)
        r = QHBoxLayout()
        r.addWidget(QLabel("Manual choice:"))
        self.cb_man = QComboBox()
        self.cb_man.addItem("Keep node A (red \u00d7), remove B", nc.KEEP_A)
        self.cb_man.addItem("Keep node B (blue \u25a1), remove A", nc.KEEP_B)
        self.cb_man.addItem("Move both to their midpoint", nc.MIDPOINT)
        self.cb_man.addItem("Move both to a point I click on the map", nc.CUSTOM)
        r.addWidget(self.cb_man, 1)
        self.btn_pick = QPushButton("Pick point\u2026")
        r.addWidget(self.btn_pick)
        l2.addLayout(r)
        r = QHBoxLayout()
        self.btn_prev_fix = QPushButton("Preview fix")
        self.btn_fix = QPushButton("Fix this one")
        r.addWidget(self.btn_prev_fix)
        r.addWidget(self.btn_fix)
        l2.addLayout(r)
        r = QHBoxLayout()
        self.btn_prev_all = QPushButton("Preview all (automatic)")
        self.btn_fix_all = QPushButton("Fix all automatically")
        r.addWidget(self.btn_prev_all)
        r.addWidget(self.btn_fix_all)
        l2.addLayout(r)
        self.lbl_plan = QLabel("Map: red = nodes too close \u2022 yellow ring = selected \u2022 green = proposed result.")
        self.lbl_plan.setWordWrap(True)
        l2.addWidget(self.lbl_plan)
        root.addWidget(g2)

        row = QHBoxLayout()
        row.addStretch()
        self.btn_close = QPushButton("Close")
        row.addWidget(self.btn_close)
        root.addLayout(row)

        self.btn_detect.clicked.connect(lambda *_: self.detect())
        self.btn_zoom_all.clicked.connect(lambda *_: self._zoom_all())
        self.btn_csv.clicked.connect(lambda *_: self._export())
        self.table.itemSelectionChanged.connect(self._on_select)
        self.btn_prev.clicked.connect(lambda *_: self._step(-1))
        self.btn_next.clicked.connect(lambda *_: self._step(1))
        self.btn_zoom.clicked.connect(lambda *_: self._zoom_current())
        self.btn_pick.clicked.connect(lambda *_: self._start_pick())
        self.btn_prev_fix.clicked.connect(lambda *_: self._preview_current())
        self.btn_fix.clicked.connect(lambda *_: self._fix_current())
        self.btn_prev_all.clicked.connect(lambda *_: self._preview_all())
        self.btn_fix_all.clicked.connect(lambda *_: self._fix_all())
        self.btn_close.clicked.connect(lambda *_: self.close())
        self.rb_auto.toggled.connect(self._mode_changed)
        self._mode_changed()
        self._update_buttons()

    def _mode_changed(self, *_):
        auto = self.rb_auto.isChecked()
        self.cb_auto.setEnabled(auto)
        self.cb_man.setEnabled(not auto)
        self.btn_pick.setEnabled(not auto)

    def _update_buttons(self):
        has = bool(self.issues)
        for b in (self.btn_zoom_all, self.btn_csv, self.btn_prev_all, self.btn_fix_all):
            b.setEnabled(has)
        sel = self._cur is not None
        for b in (self.btn_prev, self.btn_next, self.btn_zoom, self.btn_prev_fix, self.btn_fix):
            b.setEnabled(sel or (has and b in (self.btn_prev, self.btn_next)))

    # --------------------------------------------------------------- helpers
    def _msg(self, text, level=SUCCESS, duration=12):
        self.iface.messageBar().pushMessage(TITLE, text, level=level, duration=duration)

    def _set_scale(self):
        """Metres per layer unit in x and y at the centre of the layer (follows the project ellipsoid)."""
        try:
            length_m = make_length_m(self.layer.crs())
            c = self.layer.extent().center()
            h = 1e-4 if self.layer.crs().isGeographic() else 1.0
            fx = length_m(c, QgsPointXY(c.x() + h, c.y())) / h
            fy = length_m(c, QgsPointXY(c.x(), c.y() + h)) / h
            if fx > 0 and fy > 0:
                self.scale = (fx, fy)
        except Exception:
            _log("scale failed: %s" % traceback.format_exc())

    def _xform(self):
        return QgsCoordinateTransform(self.layer.crs(), self.canvas.mapSettings().destinationCrs(),
                                      QgsProject.instance())

    def _load(self):
        self.polys = {}
        for f in self.layer.getFeatures():
            g = f.geometry() if f.hasGeometry() else None
            if g is not None and not g.isNull() and _is_polygon(g):
                self.polys[f.id()] = node_cleaner.polygons_xy(g)

    def _scope(self):
        return set(self.layer.selectedFeatureIds()) if self.rb_sel.isChecked() else None

    # ---------------------------------------------------------------- detect
    def detect(self, keep_row=None):
        self._clear_plan()
        self._cur = None
        try:
            self._load()
            self.issues, self.sites = nc.find_issues(
                self.polys, self.sp_tol.value(), self._scope(), self.chk_dup.isChecked(), self.scale)
        except Exception:
            _log("detect failed: %s" % traceback.format_exc())
            self._msg("Detection failed - see the QGIS log.", CRITICAL)
            return
        self._fill()
        n = len(self.issues)
        nf = len({f for i in self.issues for f in i.fids})
        if n == 0:
            self.lbl_sum.setText("<b>No nodes closer than %.3f m.</b> The layer passes this check.%s" % (
                self.sp_tol.value(), (" (%d fixed in this session)" % self._fixed) if self._fixed else ""))
        else:
            kinds = {}
            for i in self.issues:
                kinds[i.kind] = kinds.get(i.kind, 0) + 1
            self.lbl_sum.setText("<b>%d problem(s)</b> in %d polygon(s): %s.%s" % (
                n, nf, ", ".join("%d %s" % (v, TYPE_TEXT[k].lower()) for k, v in kinds.items()),
                (" %d fixed in this session." % self._fixed) if self._fixed else ""))
        self._draw_all()
        if keep_row is not None and self.issues:
            self.table.selectRow(min(keep_row, len(self.issues) - 1))
        self._update_buttons()

    def _fill(self):
        self.table.blockSignals(True)
        self.table.setRowCount(len(self.issues))
        for r, i in enumerate(self.issues):
            c = i.a.pt if i.kind == nc.DUPLICATE else i.center
            vals = [str(i.uid), TYPE_TEXT[i.kind], ", ".join(str(f) for f in i.fids[:6]) + (" \u2026" if len(i.fids) > 6 else ""),
                    "%.3f" % i.dist, "%.6f" % c[0], "%.6f" % c[1]]
            for col, v in enumerate(vals):
                it = QTableWidgetItem(v)
                if col == 0:
                    it.setData(Qt.ItemDataRole.UserRole, r)
                self.table.setItem(r, col, it)
        self.table.blockSignals(False)

    def _on_select(self):
        rows = self.table.selectionModel().selectedRows()
        if not rows:
            self._cur = None
            self._update_buttons()
            return
        self._cur = self.issues[rows[0].row()]
        self._highlight()
        self._zoom_current()
        self._update_buttons()
        self._preview_current(quiet=True)

    def _step(self, d):
        n = len(self.issues)
        if not n:
            return
        rows = self.table.selectionModel().selectedRows()
        r = (rows[0].row() + d) % n if rows else (0 if d > 0 else n - 1)
        self.table.selectRow(r)

    # ----------------------------------------------------------------- zoom
    def _pad(self):
        return max(3.0 / max(self.scale[0], 1e-12), 3.0 / max(self.scale[1], 1e-12)) / 2

    def _issue_rect(self, i):
        xs = [i.a.pt[0], i.b.pt[0]]
        ys = [i.a.pt[1], i.b.pt[1]]
        r = QgsRectangle(min(xs), min(ys), max(xs), max(ys))
        r.grow(max(r.width(), r.height()) * 3 + self._pad())
        return r

    def _set_extent(self, rect):
        self.canvas.setExtent(self._xform().transformBoundingBox(rect))
        self.canvas.refresh()

    def _zoom_current(self):
        if self._cur is not None:
            try:
                self._set_extent(self._issue_rect(self._cur))
            except Exception:
                _log("zoom failed: %s" % traceback.format_exc())

    def _zoom_all(self):
        if not self.issues:
            return
        bb = None
        for i in self.issues:
            r = self._issue_rect(i)
            bb = QgsRectangle(r) if bb is None else (bb.combineExtentWith(r) or bb)
        try:
            self._set_extent(bb)
        except Exception:
            _log("zoom failed: %s" % traceback.format_exc())

    # ------------------------------------------------------------ map drawing
    def _band(self, name, gtype, color, size=8, width=2, icon=None):
        b = self._bands.get(name)
        if b is not None:
            try:
                if b[0].scene() is not None:
                    return b[0]
            except Exception as _exc:
                logging.getLogger(__name__).debug("%s", _exc)
        rb = TrackedBand(self.canvas, gtype)
        rb.setColor(color)
        rb.setWidth(width)
        if gtype == GEOM_POINT:
            rb.setIconSize(size)
            if icon is not None:
                rb.setIcon(icon)
        self._bands[name] = (rb, gtype)
        return rb

    def _clear_band(self, name):
        b = self._bands.get(name)
        if b is not None:
            try:
                b[0].reset(b[1])
            except Exception as _exc:
                logging.getLogger(__name__).debug("%s", _exc)

    def _put_points(self, name, pts, color, icon, size=8, width=2):
        rb = self._band(name, GEOM_POINT, color, size, width, icon)
        if not pts:
            self._clear_band(name)
            return
        rb.setToGeometry(QgsGeometry.fromMultiPointXY([QgsPointXY(x, y) for x, y in pts]), self.layer)

    def _draw_all(self):
        pts = [(i.a.pt if i.kind == nc.DUPLICATE else i.center) for i in self.issues[:MAX_MARKERS]]
        self._put_points("all", pts, QColor(220, 40, 40), _CIRCLE, 9, 2)

    def _highlight(self):
        i = self._cur
        if i is None:
            for n in ("sel", "a", "b"):
                self._clear_band(n)
            return
        c = i.a.pt if i.kind == nc.DUPLICATE else i.center
        self._put_points("sel", [c], QColor(255, 193, 7), _CIRCLE, 22, 3)
        self._put_points("a", [i.a.pt], QColor(200, 0, 0), _X, 12, 3)
        self._put_points("b", [] if i.kind == nc.DUPLICATE else [i.b.pt], QColor(0, 90, 220), _BOX, 12, 3)

    def _clear_plan(self):
        for n in ("plan_line", "plan_pt", "sel", "a", "b"):
            self._clear_band(n)

    def _draw_plan(self, moves):
        lines, pts = [], []
        for k, new in moves.items():
            s = self.sites.get(k)
            if s is None:
                continue
            lines.append([QgsPointXY(*s.pt), QgsPointXY(*new)])
            pts.append(new)
        rb = self._band("plan_line", GEOM_LINE, QColor(46, 125, 50), width=3)
        if lines:
            rb.setToGeometry(QgsGeometry.fromMultiPolylineXY(lines), self.layer)
        else:
            self._clear_band("plan_line")
        self._put_points("plan_pt", pts[:MAX_MARKERS], QColor(46, 125, 50), _CROSS, 12, 3)

    # ------------------------------------------------------------ planning
    def _moves_for(self, issue):
        if self.rb_auto.isChecked():
            rule = self.cb_auto.currentData()
            if rule == "first":
                keep = issue.a if issue.a.members[0] <= issue.b.members[0] else issue.b
                return nc.plan_issue(issue, nc.KEEP_A if keep is issue.a else nc.KEEP_B)
            return nc.plan_issue(issue, rule, polys=self.polys)
        choice = self.cb_man.currentData()
        if choice == nc.CUSTOM:
            if self._custom is None:
                raise ValueError("Click 'Pick point\u2026' and choose the new position on the map first.")
            return nc.plan_issue(issue, nc.CUSTOM, self._custom)
        return nc.plan_issue(issue, choice)

    def _compute(self, moves, only_keys=None):
        """Apply the moves in memory -> (changes {fid: QgsGeometry}, skipped {fid: why}, area_change_m2)."""
        new, collapsed, _st = nc.apply_moves(self.polys, moves, self.sp_tol.value(), self.scale, only_keys)
        changes, skipped, darea = {}, {}, 0.0
        for fid, parts in new.items():
            orig = self.layer.getFeature(fid).geometry()
            g = node_cleaner.build_geometry(parts, orig.isMultipart())
            if g.isNull():
                skipped[fid] = "empty result"
            elif not g.isGeosValid():
                skipped[fid] = "would become invalid (its outline would touch itself)"
            else:
                changes[fid] = g
                darea += abs(g.area() - orig.area()) * self.scale[0] * self.scale[1]
        for fid in collapsed:
            skipped[fid] = "polygon would collapse to nothing"
        return changes, skipped, darea

    def _report(self, changes, skipped, darea, what):
        txt = "%s: %d polygon(s) change, area change %.3f m\u00b2 in total." % (what, len(changes), darea)
        if skipped:
            txt += " <b>Not changed:</b> " + "; ".join("%s %s" % (f, w) for f, w in list(skipped.items())[:4])
        return txt

    # ------------------------------------------------------------- preview
    def _preview_current(self, quiet=False):
        i = self._cur
        if i is None:
            return
        if i.kind == nc.DUPLICATE:
            self.lbl_plan.setText("Repeated node: the extra copy will be removed.")
            return
        try:
            moves = self._moves_for(i)
        except ValueError as e:
            if not quiet:
                self._msg(str(e), WARNING)
            self.lbl_plan.setText(str(e))
            return
        self._draw_plan(moves)
        keys = {i.a.key, i.b.key}
        changes, skipped, darea = self._compute(moves, keys)
        self.lbl_plan.setText(self._report(changes, skipped, darea, "Preview"))

    def _all_moves(self):
        rule = self.cb_auto.currentData() if self.rb_auto.isChecked() else nc.KEEP_AUTO
        strategy = nc.KEEP_AUTO if rule == nc.KEEP_AUTO else ("first" if rule == "first" else nc.MIDPOINT)
        return nc.plan_auto(self.polys, self.sites, self.issues, self.sp_tol.value(), strategy)

    def _preview_all(self):
        if not self.issues:
            return
        moves = self._all_moves()
        self._draw_plan(moves)
        changes, skipped, darea = self._compute(moves)
        self.lbl_plan.setText(self._report(changes, skipped, darea, "Preview of all fixes"))

    # ----------------------------------------------------------------- fix
    def _write(self, changes, title):
        sess = EditSession(self.layer, title)
        if not sess.begin():
            self._msg("Could not switch the layer to edit mode.", CRITICAL)
            return False
        try:
            node_cleaner.apply_changes(self.layer, changes)
            sess.end(True)
            return True
        except Exception as ex:
            sess.end(False)
            self._msg("Failed: %s" % ex, CRITICAL)
            return False

    def _fix_current(self):
        i = self._cur
        if i is None:
            return
        try:
            moves = self._moves_for(i)
        except ValueError as e:
            self._msg(str(e), WARNING)
            return
        keys = {i.a.key, i.b.key}
        changes, skipped, darea = self._compute(moves, keys)
        if not changes:
            self._msg("Nothing could be changed. " + "; ".join("%s %s" % kv for kv in skipped.items()), WARNING)
            return
        row = self.table.currentRow()
        if self._write(changes, TITLE):
            self._fixed += 1
            self._msg(self._report(changes, skipped, darea, "Fixed") + " Review, then save layer edits "
                      "(Ctrl+Z undoes).", SUCCESS if not skipped else WARNING)
            self.detect(keep_row=row)

    def _fix_all(self):
        if not self.issues:
            return
        tol = self.sp_tol.value()
        total, skipped_all, darea_all = {}, {}, 0.0
        cur = {fid: parts for fid, parts in self.polys.items()}
        scope = self._scope()
        rule = self.cb_auto.currentData() if self.rb_auto.isChecked() else nc.KEEP_AUTO
        strategy = nc.KEEP_AUTO if rule == nc.KEEP_AUTO else ("first" if rule == "first" else nc.MIDPOINT)
        issues, sites = self.issues, self.sites
        for _ in range(5):                       # chains of close nodes need more than one pass
            if not issues:
                break
            moves = nc.plan_auto(cur, sites, issues, tol, strategy)
            new, collapsed, _st = nc.apply_moves(cur, moves, tol, self.scale)
            if not new and not collapsed:
                break
            for fid in collapsed:
                skipped_all[fid] = "polygon would collapse to nothing"
            cur.update(new)
            total.update(new)
            issues, sites = nc.find_issues(cur, tol, scope, self.chk_dup.isChecked(), self.scale)
        changes = {}
        for fid, parts in total.items():
            orig = self.layer.getFeature(fid).geometry()
            g = node_cleaner.build_geometry(parts, orig.isMultipart())
            if g.isNull() or not g.isGeosValid():
                skipped_all[fid] = "would become invalid"
                continue
            changes[fid] = g
            darea_all += abs(g.area() - orig.area()) * self.scale[0] * self.scale[1]
        if not changes:
            self._msg("Nothing could be changed. " + "; ".join("%s %s" % kv for kv in list(skipped_all.items())[:4]),
                      WARNING)
            return
        n_before = len(self.issues)
        if self._write(changes, TITLE + " (all)"):
            self._fixed += n_before
            self.detect()
            left = len(self.issues)
            self._msg("%s %d problem(s) remain. Review, then save layer edits (Ctrl+Z undoes)." % (
                self._report(changes, skipped_all, darea_all, "Fixed all"), left),
                SUCCESS if left == 0 and not skipped_all else WARNING, 20)

    # ------------------------------------------------------ pick a point
    def _start_pick(self):
        self._pick_tool = PickPointTool(self.canvas, self._picked, self._pick_done)
        self.canvas.setMapTool(self._pick_tool)
        self._msg("Click the new position of the node(s) (snapping honoured). Right-click / Esc cancels.", INFO, 6)

    def _picked(self, pt):
        try:
            xf = QgsCoordinateTransform(self.canvas.mapSettings().destinationCrs(), self.layer.crs(),
                                        QgsProject.instance())
            p = xf.transform(pt)
            self._custom = (p.x(), p.y())
            idx = self.cb_man.findData(nc.CUSTOM)
            if idx >= 0:
                self.cb_man.setCurrentIndex(idx)
        except Exception:
            _log("pick failed: %s" % traceback.format_exc())
        self._pick_done()
        self._preview_current()

    def _pick_done(self):
        try:
            if self._prev_tool is not None:
                self.canvas.setMapTool(self._prev_tool)
            elif self._pick_tool is not None:
                self.canvas.unsetMapTool(self._pick_tool)
        except Exception as _exc:
            logging.getLogger(__name__).debug("%s", _exc)
        self.raise_()
        self.activateWindow()

    # ------------------------------------------------------------- export
    def _export(self):
        if not self.issues:
            return
        path, _ = QFileDialog.getSaveFileName(self, "Export node check list", "node_check.csv", "CSV (*.csv)")
        if not path:
            return
        try:
            with open(path, "w", newline="", encoding="utf-8") as fh:
                w = csv.writer(fh)
                w.writerow(["no", "type", "polygon_ids", "distance_m", "ax", "ay", "bx", "by"])
                for i in self.issues:
                    w.writerow([i.uid, TYPE_TEXT[i.kind], " ".join(str(f) for f in i.fids), "%.4f" % i.dist,
                                i.a.pt[0], i.a.pt[1], i.b.pt[0], i.b.pt[1]])
            self._msg("Saved %d rows to %s" % (len(self.issues), path), SUCCESS, 8)
        except Exception as ex:
            self._msg("Could not write the file: %s" % ex, CRITICAL)

    # -------------------------------------------------------------- close
    def closeEvent(self, ev):
        for rb, gtype in self._bands.values():
            try:
                rb.reset(gtype)
                self.canvas.scene().removeItem(rb)
            except Exception as _exc:
                logging.getLogger(__name__).debug("%s", _exc)
        self._bands = {}
        try:
            if self._prev_tool is not None and self.canvas.mapTool() is self._pick_tool:
                self.canvas.setMapTool(self._prev_tool)
        except Exception as _exc:
            logging.getLogger(__name__).debug("%s", _exc)
        super().closeEvent(ev)
