# -*- coding: utf-8 -*-
"""One dialog for 'Remove duplicate / close nodes', 'Align shared boundaries' and
'Fix gaps / overlaps (and slivers)'.

Workflow: Detect errors -> pick one in the list (the map zooms to it and highlights it) ->
Preview the proposed change -> fix it Automatically (tolerances) or Manually (choose how, or
drag nodes) -> the list updates and shows what has been corrected.
"""
import logging
import math
import traceback

from qgis.PyQt.QtCore import Qt, QTimer
from qgis.PyQt.QtGui import QBrush, QColor
from qgis.PyQt.QtWidgets import (QAbstractItemView, QApplication, QButtonGroup, QCheckBox, QComboBox,
                                 QDialog, QDoubleSpinBox, QGroupBox, QHBoxLayout, QHeaderView, QLabel,
                                 QMessageBox, QPushButton, QRadioButton, QStackedWidget, QTableWidget,
                                 QTableWidgetItem, QTabWidget, QVBoxLayout, QWidget)
from qgis.core import QgsCoordinateTransform, QgsGeometry, QgsMessageLog, QgsPointXY, QgsProject, QgsRectangle
from qgis.gui import QgsRubberBand, QgsVertexMarker
from .canvas_items import TrackedBand, TrackedMarker

from .ui_kit import fit_dialog, scroll_wrap
from . import errorscan as es
from . import geometry_errors, node_cleaner
from .diagrams import ExampleWidget
from .edit_session import CRITICAL, EditSession, SUCCESS, WARNING
from .error_fixes import FixError, auto_plan, choices_for, plan_fix
from .error_tool import NodeMoveTool
from .splitter_core import GEOM_LINE, GEOM_POINT, GEOM_POLYGON, ground_scale

TITLE = "Bhoomi Mitra"

try:
    _RB_CIRCLE, _RB_X, _RB_CROSS, _RB_BOX = (QgsRubberBand.ICON_CIRCLE, QgsRubberBand.ICON_X,
                                             QgsRubberBand.ICON_CROSS, QgsRubberBand.ICON_BOX)
except AttributeError:      # scoped enums
    _RB_CIRCLE, _RB_X, _RB_CROSS, _RB_BOX = (QgsRubberBand.IconType.ICON_CIRCLE, QgsRubberBand.IconType.ICON_X,
                                             QgsRubberBand.IconType.ICON_CROSS, QgsRubberBand.IconType.ICON_BOX)
try:
    _MK_CIRCLE, _MK_CROSS = QgsVertexMarker.ICON_CIRCLE, QgsVertexMarker.ICON_CROSS
except AttributeError:
    _MK_CIRCLE, _MK_CROSS = QgsVertexMarker.IconType.ICON_CIRCLE, QgsVertexMarker.IconType.ICON_CROSS

SELECT_COL = QColor(255, 193, 7)           # selected error (yellow)
PROPOSED_COL = QColor(46, 125, 50)         # proposed change (green)
FIXED_COL = QColor(46, 125, 50)            # corrected (green tick)
MAX_MAP_ITEMS = 5000


def _log(msg):
    QgsMessageLog.logMessage(msg, TITLE)


class _SortItem(QTableWidgetItem):
    """Table item that sorts by a number stored in UserRole + 1."""

    def __lt__(self, other):
        a = self.data(Qt.ItemDataRole.UserRole + 1)
        b = other.data(Qt.ItemDataRole.UserRole + 1)
        if a is not None and b is not None:
            return a < b
        return super().__lt__(other)


class ErrorCorrectionDialog(QDialog):
    PRESETS = {
        "nodes": ("Bhoomi Mitra \u2013 remove duplicate / close nodes", "nodes", 0),
        "topology": ("Bhoomi Mitra \u2013 align shared boundaries, fix gaps and overlaps", "topology", 1),
    }

    def __init__(self, iface, layer, preset="topology", parent=None):
        super().__init__(parent)
        self.iface, self.layer = iface, layer
        self.canvas = iface.mapCanvas()
        title, kind, tab = self.PRESETS.get(preset, self.PRESETS["topology"])
        self.setWindowTitle(title)
        self.setModal(False)
        fit_dialog(self, 440, 500, corner=True)       # compact, in the top-right corner: the map stays free
        self._errors = []            # open errors of the last check
        self._fixed = []             # errors corrected in this session
        self._ignored = set()        # keys of errors the user chose to ignore
        self._lookup = {}
        self._next_uid = 1
        self._grid = 1e-9
        self._scale_cache = None
        self._busy = False
        self._bands = {}
        self._markers = []
        self._cur = None             # selected error
        self._plan = None            # proposed plan currently drawn
        self._tool = None
        self._prev_tool = self.canvas.mapTool()
        self._xf = None
        self._flash_n = 0
        self._notes = []
        self._no_zoom = False

        self._flash_timer = QTimer(self)
        self._flash_timer.timeout.connect(self._flash_step)
        self._recheck_timer = QTimer(self)
        self._recheck_timer.setSingleShot(True)
        self._recheck_timer.timeout.connect(lambda: self.detect(fresh=False))

        self._build_ui(kind, tab, preset)
        try:
            self.layer.layerModified.connect(self._layer_modified)
        except Exception as _exc:
            logging.getLogger(__name__).debug("%s", _exc)
        # one click less: the first check starts by itself (selection, or a layer of moderate size)
        if self.layer.selectedFeatureCount() or self.layer.featureCount() <= 3000:
            QTimer.singleShot(0, self.detect)

    # ==================================================================
    # UI
    # ==================================================================
    def _build_ui(self, kind, tab, preset):
        # everything scrolls inside the window, so the window can be small (it never grows taller than the screen
        # and does not hide the map); the action buttons stay pinned at the bottom
        outer = QVBoxLayout(self)
        outer.setContentsMargins(6, 6, 6, 6)
        body = QWidget()
        root = QVBoxLayout(body)
        root.setContentsMargins(0, 0, 4, 0)
        outer.addWidget(scroll_wrap(body), 1)

        # ---- scope --------------------------------------------------------
        g = QGroupBox("Which polygons?")
        lg = QHBoxLayout(g)
        n = self.layer.selectedFeatureCount()
        self.rb_sel = QRadioButton("Selected polygons + touching ones (%d)" % n)
        self.rb_all = QRadioButton("Whole layer (%d)" % self.layer.featureCount())
        (self.rb_sel if n else self.rb_all).setChecked(True)
        self.rb_sel.setEnabled(n > 0)
        lg.addWidget(self.rb_sel)
        lg.addWidget(self.rb_all)
        root.addWidget(g)

        # ---- settings -------------------------------------------------------
        urow = QHBoxLayout()
        urow.addWidget(QLabel("Distances / areas in:"))
        self.cb_unit = QComboBox()
        self.cb_unit.addItems(["metres / m\u00b2", "layer units"])
        urow.addWidget(self.cb_unit)
        urow.addStretch()
        self.btn_example = QPushButton("Example \u25be")
        self.btn_example.setCheckable(True)
        urow.addWidget(self.btn_example)
        root.addLayout(urow)
        self.example = ExampleWidget(kind)
        self.example.setVisible(False)
        self.btn_example.toggled.connect(self.example.setVisible)
        root.addWidget(self.example)

        self.tabs = QTabWidget()
        self.tabs.addTab(self._tab_nodes(preset), "Duplicate nodes")
        self.tabs.addTab(self._tab_boundaries(preset), "Shared boundaries")
        self.tabs.addTab(self._tab_areas(preset), "Gaps && overlaps")
        self.tabs.addTab(self._tab_geometry(preset), "Fix geometry")
        self.tabs.setCurrentIndex(tab)
        self.tabs.setMaximumHeight(185)
        root.addWidget(self.tabs)

        # ---- detect + filters --------------------------------------------------
        row = QHBoxLayout()
        self.btn_detect = QPushButton("Detect errors")
        self.btn_detect.setDefault(True)
        self.btn_detect.setStyleSheet("font-weight: bold;")
        self.chk_map = QCheckBox("Show all on map")
        self.chk_map.setChecked(True)
        self.chk_auto = QCheckBox("Re-check after edits")
        self.chk_auto.setChecked(True)
        row.addWidget(self.btn_detect)
        row.addWidget(self.chk_map)
        row.addWidget(self.chk_auto)
        row.addStretch()
        root.addLayout(row)
        self.lbl_sum = QLabel("Press \u201cDetect errors\u201d to list every error with its location.")
        self.lbl_sum.setWordWrap(True)
        root.addWidget(self.lbl_sum)

        frow = QHBoxLayout()
        frow.addWidget(QLabel("Show:"))
        self.cb_filter = QComboBox()
        self.cb_filter.addItem("All error types", None)
        for k in es.KIND_ORDER:
            self.cb_filter.addItem(es.label_of(k), k)
        frow.addWidget(self.cb_filter, 1)
        self.chk_fixed = QCheckBox("corrected")
        self.chk_fixed.setChecked(True)
        self.chk_ignored = QCheckBox("ignored")
        frow.addWidget(self.chk_fixed)
        frow.addWidget(self.chk_ignored)
        root.addLayout(frow)

        # ---- the list ---------------------------------------------------------------
        self.table = QTableWidget(0, 6)
        self.table.setHorizontalHeaderLabels(["#", "Type", "Polygon(s)", "Size", "Location (x, y)", "Status"])
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.verticalHeader().setVisible(False)
        self.table.setSortingEnabled(True)
        self.table.setMinimumHeight(120)
        hh = self.table.horizontalHeader()
        hh.setStretchLastSection(True)
        for i, w in enumerate((40, 170, 80, 110, 150)):
            self.table.setColumnWidth(i, w)
        root.addWidget(self.table, 1)

        # ---- selected error ------------------------------------------------------------
        nav = QHBoxLayout()
        self.btn_prev = QPushButton("\u25c0 Previous")
        self.btn_next = QPushButton("Next \u25b6")
        self.btn_zoom = QPushButton("Zoom to error")
        self.btn_zoom_all = QPushButton("Zoom to all")
        self.chk_zoom = QCheckBox("auto-zoom")
        self.chk_zoom.setChecked(True)
        for w in (self.btn_prev, self.btn_next, self.btn_zoom, self.btn_zoom_all, self.chk_zoom):
            nav.addWidget(w)
        root.addLayout(nav)

        self.lbl_detail = QLabel("")
        self.lbl_detail.setWordWrap(True)
        self.lbl_detail.setTextFormat(Qt.TextFormat.RichText)
        self.lbl_detail.setMinimumHeight(50)
        self.lbl_detail.setAlignment(Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignLeft)
        root.addWidget(self.lbl_detail)

        # ---- fix method: automatic / manual (switch at any time) ---------------------------
        mrow = QHBoxLayout()
        mrow.addWidget(QLabel("Fix method:"))
        self.btn_auto = QPushButton("Automatic (tolerance)")
        self.btn_manual = QPushButton("Manual adjustment")
        for b in (self.btn_auto, self.btn_manual):
            b.setCheckable(True)
        self.btn_auto.setChecked(True)
        grp = QButtonGroup(self)
        grp.setExclusive(True)
        grp.addButton(self.btn_auto)
        grp.addButton(self.btn_manual)
        self._mode_group = grp
        mrow.addWidget(self.btn_auto)
        mrow.addWidget(self.btn_manual)
        mrow.addStretch()
        root.addLayout(mrow)

        self.stack = QStackedWidget()
        # automatic page
        pa = QWidget()
        la = QVBoxLayout(pa)
        la.setContentsMargins(0, 0, 0, 0)
        la.addWidget(QLabel("Uses the tolerances and rules from the settings above."))
        ra = QHBoxLayout()
        self.btn_prev_one = QPushButton("Preview fix")
        self.btn_fix_one = QPushButton("Fix this error")
        ra.addWidget(self.btn_prev_one)
        ra.addWidget(self.btn_fix_one)
        ra.addStretch()
        la.addLayout(ra)
        self.stack.addWidget(pa)
        # manual page
        pm = QWidget()
        lm = QVBoxLayout(pm)
        lm.setContentsMargins(0, 0, 0, 0)
        rm = QHBoxLayout()
        rm.addWidget(QLabel("Decide:"))
        self.cb_manual = QComboBox()
        rm.addWidget(self.cb_manual, 1)
        self.btn_prev_man = QPushButton("Preview")
        self.btn_fix_man = QPushButton("Apply")
        rm.addWidget(self.btn_prev_man)
        rm.addWidget(self.btn_fix_man)
        lm.addLayout(rm)
        rt = QHBoxLayout()
        self.btn_move = QPushButton("Drag nodes on the map")
        self.btn_move.setCheckable(True)
        self.chk_snap = QCheckBox("snap to nodes")
        self.chk_snap.setChecked(True)
        self.chk_join = QCheckBox("shared nodes move together")
        self.chk_join.setChecked(True)
        self.btn_vertex = QPushButton("QGIS vertex tool")
        rt.addWidget(self.btn_move)
        rt.addWidget(self.chk_snap)
        rt.addWidget(self.chk_join)
        rt.addWidget(self.btn_vertex)
        lm.addLayout(rt)
        self.lbl_hint = QLabel("")
        self.lbl_hint.setWordWrap(True)
        lm.addWidget(self.lbl_hint)
        self.stack.addWidget(pm)
        root.addWidget(self.stack)

        orow = QHBoxLayout()
        self.btn_ignore = QPushButton("Ignore this error")
        self.btn_recheck = QPushButton("Re-check")
        orow.addWidget(self.btn_ignore)
        orow.addWidget(self.btn_recheck)
        orow.addStretch()
        root.addLayout(orow)

        # ---- everything at once -----------------------------------------------------------
        brow = QHBoxLayout()
        self.btn_prev_all = QPushButton("Preview all fixes")
        self.btn_fix_all = QPushButton("Fix all automatically")
        self.btn_close = QPushButton("Close")
        brow.addWidget(self.btn_prev_all)
        brow.addWidget(self.btn_fix_all)
        brow.addStretch()
        brow.addWidget(self.btn_close)
        outer.addLayout(brow)

        legend = QLabel(
            "<span style='color:#d32f2f'>\u25cf</span> duplicate node &nbsp;"
            "<span style='color:#ef6c00'>\u25cf</span> shared-boundary node &nbsp;"
            "<span style='color:#e53935'>\u25a0</span> overlap &nbsp;"
            "<span style='color:#1976d2'>\u25a0</span> gap &nbsp;"
            "<span style='color:#c2185b'>\u25a0</span>/<span style='color:#7b1fa2'>\u25a0</span> sliver "
            "&nbsp;|&nbsp; <span style='color:#ffb300'>\u25ef</span> selected &nbsp;"
            "<span style='color:#2e7d32'>\u25cf</span> proposed change &nbsp;"
            "<span style='color:#2e7d32'>\u2713</span> corrected")
        legend.setWordWrap(True)
        root.addWidget(legend)

        # ---- signals -----------------------------------------------------------------------
        self.btn_detect.clicked.connect(lambda *_: self.detect(fresh=True))
        self.btn_recheck.clicked.connect(lambda *_: self.detect(fresh=False))
        self.chk_map.toggled.connect(lambda *_: self._draw_errors())
        self.cb_filter.currentIndexChanged.connect(lambda *_: self._refill())
        self.chk_fixed.toggled.connect(lambda *_: self._refill())
        self.chk_ignored.toggled.connect(lambda *_: self._refill())
        self.table.itemSelectionChanged.connect(self._on_select)
        self.btn_prev.clicked.connect(lambda *_: self._step(-1))
        self.btn_next.clicked.connect(lambda *_: self._step(1))
        self.btn_zoom.clicked.connect(lambda *_: self._zoom_current())
        self.btn_zoom_all.clicked.connect(lambda *_: self._zoom_all())
        self.btn_auto.toggled.connect(lambda *_: self._mode_changed())
        self.btn_manual.toggled.connect(lambda *_: self._mode_changed())
        self.btn_prev_one.clicked.connect(lambda *_: self._preview_current(False))
        self.btn_fix_one.clicked.connect(lambda *_: self._fix_current(False))
        self.btn_prev_man.clicked.connect(lambda *_: self._preview_current(True))
        self.btn_fix_man.clicked.connect(lambda *_: self._fix_current(True))
        self.cb_manual.currentIndexChanged.connect(lambda *_: self._manual_choice_changed())
        self.btn_move.toggled.connect(self._toggle_move)
        self.chk_snap.toggled.connect(self._tool_flags)
        self.chk_join.toggled.connect(self._tool_flags)
        self.btn_vertex.clicked.connect(lambda *_: self._open_vertex_tool())
        self.btn_ignore.clicked.connect(lambda *_: self._ignore_current())
        self.btn_prev_all.clicked.connect(lambda *_: self._preview_all())
        self.btn_fix_all.clicked.connect(lambda *_: self._fix_all())
        self.btn_close.clicked.connect(lambda *_: self.close())
        self._update_buttons()

    def _spin(self, value, lo, hi, dec, tip=""):
        s = QDoubleSpinBox()
        s.setDecimals(dec)
        s.setRange(lo, hi)
        s.setValue(value)
        if tip:
            s.setToolTip(tip)
        return s

    def _tab_nodes(self, preset):
        self.gb_nodes = QGroupBox("Check duplicate / close nodes")
        self.gb_nodes.setCheckable(True)
        self.gb_nodes.setChecked(preset == "nodes")
        lay = QVBoxLayout(self.gb_nodes)
        r = QHBoxLayout()
        r.addWidget(QLabel("Nodes closer than:"))
        self.sp_node = self._spin(0.001, 0.0, 1000000.0, 6, "Default 0.001 m = 1 mm. Nodes closer than this "
                                                           "are duplicates; the shape never moves more than this.")
        r.addWidget(self.sp_node)
        r.addStretch()
        lay.addLayout(r)
        self.chk_spike = QCheckBox("Also list zero-width spikes (boundary goes out and comes back)")
        self.chk_col = QCheckBox("Also list redundant nodes on a straight line")
        self.chk_spike.setChecked(True)
        self.chk_col.setChecked(True)
        lay.addWidget(self.chk_spike)
        lay.addWidget(self.chk_col)
        return self.gb_nodes

    def _tab_boundaries(self, preset):
        self.gb_bnd = QGroupBox("Check shared boundaries between neighbouring polygons")
        self.gb_bnd.setCheckable(True)
        self.gb_bnd.setChecked(preset != "nodes")
        lay = QVBoxLayout(self.gb_bnd)
        r = QHBoxLayout()
        r.addWidget(QLabel("Snapping tolerance:"))
        self.sp_snap = self._spin(0.0001, 0.0001, 100000.0, 4, "Default 0.0001. Nodes of neighbours closer than this should be the "
                                                            "same node; gaps narrower than twice this are closed.")
        r.addWidget(self.sp_snap)
        r.addStretch()
        lay.addLayout(r)
        self.chk_near = QCheckBox("Mismatched nodes (close together on two polygons but not the same node)")
        self.chk_miss = QCheckBox("Missing nodes (a neighbour has a node on the boundary, this polygon has none)")
        self.chk_near.setChecked(True)
        self.chk_miss.setChecked(True)
        lay.addWidget(self.chk_near)
        lay.addWidget(self.chk_miss)
        return self.gb_bnd

    def _tab_geometry(self, preset):
        self.gb_geom = QGroupBox("Find and repair invalid polygons")
        self.gb_geom.setCheckable(True)
        self.gb_geom.setChecked(preset != "nodes")
        lay = QVBoxLayout(self.gb_geom)
        t = QLabel("An invalid polygon has an outline that crosses or touches itself (a \u201cbow-tie\u201d, a "
                   "loop, a repeated ring). Such shapes break area calculations, merging and gap / overlap "
                   "checks. <b>Detect errors</b> lists them; <b>Fix this error</b> (or <b>Fix all</b>) repairs "
                   "them with QGIS\u2019s \u201cmake valid\u201d without moving the good parts of the outline. "
                   "A bow-tie becomes two parts; a layer that holds single parts only keeps the larger part "
                   "(you can choose in Manual mode).")
        t.setWordWrap(True)
        lay.addWidget(t)
        return self.gb_geom

    def _tab_areas(self, preset):
        self.gb_area = QGroupBox("Check gaps, overlaps and slivers")
        self.gb_area.setCheckable(True)
        self.gb_area.setChecked(preset != "nodes")
        lay = QVBoxLayout(self.gb_area)
        r = QHBoxLayout()
        self.chk_ov = QCheckBox("Overlaps")
        self.chk_gap = QCheckBox("Gaps")
        self.chk_sliv = QCheckBox("Slivers (thin gaps / overlaps)")
        for c in (self.chk_ov, self.chk_gap, self.chk_sliv):
            c.setChecked(True)
            r.addWidget(c)
        lay.addLayout(r)
        r2 = QHBoxLayout()
        r2.addWidget(QLabel("Sliver = mean width up to:"))
        self.sp_sliver = self._spin(0.10, 0.0, 1000.0, 4, "A gap or overlap this thin on average is called a sliver.")
        r2.addWidget(self.sp_sliver)
        r2.addWidget(QLabel("Fix automatically up to:"))
        self.sp_area = self._spin(1.0, 0.0001, 1000000.0, 3, "Bigger gaps / overlaps are listed but only fixed "
                                                             "when you choose to (they may be real land).")
        r2.addWidget(self.sp_area)
        lay.addLayout(r2)
        r3 = QHBoxLayout()
        r3.addWidget(QLabel("Overlap stays with:"))
        self.cb_pol = QComboBox()
        self.cb_pol.addItems(["the polygon with the lower feature id", "the larger polygon", "the smaller polygon"])
        r3.addWidget(self.cb_pol, 1)
        lay.addLayout(r3)
        return self.gb_area

    # ==================================================================
    # options / scope / units
    # ==================================================================
    def _fids(self):
        if self.rb_sel.isChecked():
            return list(self.layer.selectedFeatureIds())
        return [f.id() for f in self.layer.getFeatures()]

    def _scale(self):
        """Metres per layer unit."""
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

    def _k(self):
        """Metres per layer unit if distances are entered in metres, else 1."""
        return self._scale() if self.cb_unit.currentIndex() == 0 else 1.0

    def _opts(self):
        k = self._k()
        o = geometry_errors.DetectOptions()
        o.tol_node = self.sp_node.value() / k
        o.tol_snap = self.sp_snap.value() / k
        o.sliver_w = self.sp_sliver.value() / k
        o.max_area = self.sp_area.value() / (k * k)
        nd, bd, ar = self.gb_nodes.isChecked(), self.gb_bnd.isChecked(), self.gb_area.isChecked()
        o.check_invalid = self.gb_geom.isChecked()
        o.check_dups = nd
        o.check_spikes = nd and self.chk_spike.isChecked()
        o.check_collinear = nd and self.chk_col.isChecked()
        o.check_near = bd and self.chk_near.isChecked()
        o.check_missing = bd and self.chk_miss.isChecked()
        o.check_overlaps = ar and self.chk_ov.isChecked()
        o.check_gaps = ar and self.chk_gap.isChecked()
        o.check_slivers = ar and self.chk_sliv.isChecked()
        o.overlap_policy = ("first", "larger", "smaller")[self.cb_pol.currentIndex()]
        return o

    def _msg(self, text, level=SUCCESS, duration=12):
        self.iface.messageBar().pushMessage(TITLE, text, level=level, duration=duration)

    def _xform(self):
        return QgsCoordinateTransform(self.layer.crs(), self.canvas.mapSettings().destinationCrs(),
                                      QgsProject.instance())

    # ==================================================================
    # detect
    # ==================================================================
    def detect(self, fresh=True):
        opts = self._opts()
        if not (opts.check_invalid or opts.nodes_on or opts.boundaries_on or opts.areas_on):
            self.lbl_sum.setText("Tick at least one check in the settings tabs.")
            return
        sel_key = self._cur.key(self._grid) if self._cur is not None else None
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        try:
            res = geometry_errors.detect(self.layer, self._fids(), opts)
        except Exception as ex:
            _log("detect failed: %s" % traceback.format_exc())
            QApplication.restoreOverrideCursor()
            self._msg("Detection failed: %s" % ex, CRITICAL)
            return
        QApplication.restoreOverrideCursor()
        self._grid = res.grid if hasattr(res, "grid") else self._grid
        new_keys = {e.key(self._grid) for e in res.errors}
        if fresh:
            self._fixed = []
        else:       # what was open before and is gone now has been corrected
            for e in self._errors:
                if e.status == es.OPEN and e.key(self._grid) not in new_keys:
                    e.status = es.FIXED
                    self._fixed.append(e)
        ignored = 0
        errs = []
        for i, e in enumerate(res.errors, 1):
            e.num = i
            e.uid = self._next_uid
            self._next_uid += 1
            if e.key(self._grid) in self._ignored:
                e.status = es.IGNORED
                ignored += 1
            errs.append(e)
        self._errors = errs
        self._notes = res.notes
        self._cur = None
        self._clear_band("sel_poly")
        self._clear_markers()
        self._clear_plan()
        self._no_zoom = (not fresh) and sel_key is not None
        try:
            self._refill(select_key=sel_key)
        finally:
            self._no_zoom = False
        self._draw_errors()
        self._summary(res, ignored)
        self._update_buttons()

    def _summary(self, res, ignored):
        openn = [e for e in self._errors if e.status == es.OPEN]
        cats = {es.CAT_NODES: 0, es.CAT_BOUNDARIES: 0, es.CAT_AREAS: 0, es.CAT_GEOMETRY: 0}
        sl = 0
        for e in openn:
            cats[e.category] += 1
            if e.kind in (es.SLIVER_GAP, es.SLIVER_OVERLAP):
                sl += 1
        t = ("<b>%d error(s)</b>: %d invalid shape, %d node, %d shared-boundary, %d gap/overlap/sliver "
             "(of which %d slivers). "
             % (len(openn), cats[es.CAT_GEOMETRY], cats[es.CAT_NODES], cats[es.CAT_BOUNDARIES],
                cats[es.CAT_AREAS], sl))
        if self._fixed:
            t += "<span style='color:#2e7d32'>%d corrected.</span> " % len(self._fixed)
        if ignored:
            t += "%d ignored. " % ignored
        t += "(%d polygons examined)" % res.checked
        for n in self._notes:
            t += "<br><span style='color:#b00020'>%s</span>" % n
        if not openn:
            t += "<br><span style='color:#2e7d32'>No errors found with these settings.</span>"
        self.lbl_sum.setText(t)

    # ==================================================================
    # list
    # ==================================================================
    def _visible_errors(self):
        kind = self.cb_filter.currentData()
        out = []
        for e in self._fixed:
            if self.chk_fixed.isChecked() and (kind is None or e.kind == kind):
                out.append(e)
        for e in self._errors:
            if e.status == es.IGNORED and not self.chk_ignored.isChecked():
                continue
            if kind is None or e.kind == kind:
                out.append(e)
        return out

    def _refill(self, select_key=None):
        self.table.blockSignals(True)
        self.table.setSortingEnabled(False)
        self.table.setRowCount(0)
        self._lookup = {}
        sc = self._scale()
        for e in self._visible_errors():
            self._lookup[e.uid] = e
            r = self.table.rowCount()
            self.table.insertRow(r)
            col = QColor(es.colour_of(e.kind))
            fixed, ign = e.status == es.FIXED, e.status == es.IGNORED
            texts = [
                str(getattr(e, "num", e.uid)),
                ("\u2713 " if fixed else "\u25cf ") + es.label_of(e.kind),
                ", ".join(str(f) for f in e.fids),
                es.size_text(e, sc),
                "%.3f, %.3f" % e.pt,
                "\u2713 Corrected" if fixed else ("Ignored" if ign else "Open"),
            ]
            size_m = e.size * (sc * sc if e.is_area else sc)
            for c, t in enumerate(texts):
                it = _SortItem(t)
                if c == 0:
                    it.setData(Qt.ItemDataRole.UserRole + 1, int(getattr(e, "num", e.uid)))
                    it.setData(Qt.ItemDataRole.UserRole, e.uid)
                elif c == 3:
                    it.setData(Qt.ItemDataRole.UserRole + 1, size_m)
                if fixed:
                    it.setForeground(QBrush(FIXED_COL))
                    it.setBackground(QBrush(QColor(232, 245, 233)))
                elif ign:
                    it.setForeground(QBrush(QColor(150, 150, 150)))
                elif c == 1:
                    it.setForeground(QBrush(col))
                self.table.setItem(r, c, it)
        self.table.setSortingEnabled(True)
        self.table.blockSignals(False)
        if select_key is not None:
            for e in self._errors:
                if e.key(self._grid) == select_key and e.uid in self._lookup:
                    self._select_uid(e.uid)
                    return
        self._on_select()

    def _row_uid(self, row):
        it = self.table.item(row, 0)
        return it.data(Qt.ItemDataRole.UserRole) if it is not None else None

    def _select_uid(self, uid):
        for r in range(self.table.rowCount()):
            if self._row_uid(r) == uid:
                self.table.selectRow(r)
                self.table.scrollToItem(self.table.item(r, 0))
                return

    def _step(self, d):
        n = self.table.rowCount()
        if not n:
            return
        cur = self.table.currentRow()
        r = cur
        for _ in range(n):
            r = (r + d) % n
            e = self._lookup.get(self._row_uid(r))
            if e is not None and e.status == es.OPEN:
                self.table.selectRow(r)
                self.table.scrollToItem(self.table.item(r, 0))
                return

    # ==================================================================
    # selection: zoom + highlight + details
    # ==================================================================
    def _on_select(self):
        rows = self.table.selectionModel().selectedRows() if self.table.selectionModel() else []
        e = self._lookup.get(self._row_uid(rows[0].row())) if rows else None
        self._cur = e
        self._clear_plan()
        self._fill_manual()
        self._update_detail()
        self._update_buttons()
        self._highlight(e)
        if e is not None and self.chk_zoom.isChecked() and not self._no_zoom:
            self._zoom_current()

    def _fill_manual(self):
        self.cb_manual.blockSignals(True)
        self.cb_manual.clear()
        if self._cur is not None and self._cur.status == es.OPEN:
            for label, val in choices_for(self._cur):
                self.cb_manual.addItem(label, val)
        self.cb_manual.blockSignals(False)

    def _update_detail(self, plan_text=None, problem=None):
        e = self._cur
        if e is None:
            self.lbl_detail.setText("<i>Select an error in the list: the map zooms to it and highlights it.</i>")
            return
        sc = self._scale()
        col = es.colour_of(e.kind)
        t = "<b style='color:%s'>\u25cf %s</b> &nbsp; #%s &nbsp; at %.4f, %.4f<br>%s" % (
            col, es.label_of(e.kind), getattr(e, "num", e.uid), e.pt[0], e.pt[1], es.describe(e, sc))
        if e.status == es.FIXED:
            t += "<br><span style='color:#2e7d32'>\u2713 Corrected.</span>"
        elif not e.fixable and e.reason:
            t += "<br><span style='color:#b36b00'>Not fixed automatically: %s.</span>" % e.reason
        if plan_text:
            t += "<br><span style='color:#2e7d32'><b>Proposed:</b> %s</span>" % plan_text
        if problem:
            t += "<br><span style='color:#b00020'><b>Cannot fix this way:</b> %s.</span>" % problem
        self.lbl_detail.setText(t)

    def _update_buttons(self):
        e = self._cur
        is_open = e is not None and e.status == es.OPEN
        for b in (self.btn_prev_one, self.btn_fix_one, self.btn_prev_man, self.btn_fix_man, self.btn_ignore,
                  self.cb_manual):
            b.setEnabled(is_open)
        self.btn_zoom.setEnabled(e is not None)
        self.btn_zoom_all.setEnabled(bool(self._errors))
        self.btn_prev_all.setEnabled(True)
        self.btn_fix_all.setEnabled(True)
        self.btn_prev.setEnabled(bool(self._errors))
        self.btn_next.setEnabled(bool(self._errors))

    def _mode_changed(self):
        self.stack.setCurrentIndex(1 if self.btn_manual.isChecked() else 0)
        self._clear_plan()
        self._update_detail()
        if not self.btn_manual.isChecked() and self.btn_move.isChecked():
            self.btn_move.setChecked(False)

    def _manual_choice_changed(self):
        if self._plan is not None:
            self._preview_current(True)

    # ---- zoom -------------------------------------------------------------------
    def _zoom_rect(self, err):
        sc = max(self._scale(), 1e-12)
        if err.geom is not None:
            bb = QgsRectangle(err.geom.boundingBox())
        else:
            bb = QgsRectangle(err.pt[0], err.pt[1], err.pt[0], err.pt[1])
        pad = max(max(bb.width(), bb.height()) * 0.75, 1.5 / sc)
        bb.grow(pad)
        return bb

    def _zoom_current(self):
        e = self._cur
        if e is None:
            return
        try:
            self._set_extent(self._zoom_rect(e))
        except Exception:
            _log("zoom failed: %s" % traceback.format_exc())

    def _zoom_all(self):
        pts = [e for e in self._errors if e.status == es.OPEN]
        if not pts:
            return
        bb = None
        for e in pts:
            r = self._zoom_rect(e)
            if bb is None:
                bb = QgsRectangle(r)
            else:
                bb.combineExtentWith(r)
        try:
            self._set_extent(bb)
        except Exception:
            _log("zoom failed: %s" % traceback.format_exc())

    def _set_extent(self, rect):
        r = self._xform().transformBoundingBox(rect)
        self.canvas.setExtent(r)
        self.canvas.refresh()

    # ==================================================================
    # map drawing
    # ==================================================================
    def _band(self, name, gtype, fill=None, stroke=None, width=2, icon=None, size=8):
        b = self._bands.get(name)
        if b is not None:
            try:
                if b[0].scene() is not None:
                    return b[0]
            except Exception as _exc:
                logging.getLogger(__name__).debug("%s", _exc)
        rb = TrackedBand(self.canvas, gtype)
        if gtype == GEOM_POINT:
            rb.setColor(stroke or fill)
            rb.setIconSize(size)
            if icon is not None:
                rb.setIcon(icon)
            rb.setWidth(width)
        else:
            if fill is not None:
                rb.setFillColor(fill)
            if stroke is not None:
                rb.setStrokeColor(stroke)
            rb.setWidth(width)
        self._bands[name] = (rb, gtype)
        return rb

    def _clear_band(self, name):
        b = self._bands.get(name)
        if b is not None:
            try:
                b[0].reset(b[1])
            except Exception as _exc:
                logging.getLogger(__name__).debug("%s", _exc)

    def _remove_bands(self):
        for rb, gtype in self._bands.values():
            try:
                rb.reset(gtype)
                self.canvas.scene().removeItem(rb)
            except Exception as _exc:
                logging.getLogger(__name__).debug("%s", _exc)
        self._bands = {}

    def _put(self, name, gtype, geom, **style):
        rb = self._band(name, gtype, **style)
        try:
            rb.setToGeometry(geom, self.layer)
        except Exception:
            _log("draw %s failed: %s" % (name, traceback.format_exc()))

    @staticmethod
    def _multipoint(pts):
        return QgsGeometry.fromMultiPointXY([QgsPointXY(x, y) for x, y in pts])

    def _draw_errors(self):
        for k in es.KIND_ORDER:
            self._clear_band("e_pt_" + k)
            self._clear_band("e_poly_" + k)
        if not self.chk_map.isChecked():
            return
        shown = 0
        for k in es.KIND_ORDER:
            errs = [e for e in self._errors if e.kind == k and e.status == es.OPEN][:max(0, MAX_MAP_ITEMS - shown)]
            if not errs:
                continue
            shown += len(errs)
            col = QColor(es.colour_of(k))
            if k in es.AREA_KINDS:
                fill = QColor(col)
                fill.setAlpha(110)
                geoms = [e.geom for e in errs if e.geom is not None]
                if geoms:
                    self._put("e_poly_" + k, GEOM_POLYGON, QgsGeometry.collectGeometry(geoms),
                              fill=fill, stroke=col, width=3 if "sliver" in k else 2)
                icon = _RB_BOX if "sliver" in k else _RB_CIRCLE
                self._put("e_pt_" + k, GEOM_POINT, self._multipoint([e.pt for e in errs]),
                          fill=col, stroke=col, icon=icon, size=11, width=2)
            else:
                icon = {es.INVALID: _RB_X, es.DUP: _RB_CIRCLE, es.SPIKE: _RB_X, es.REDUNDANT: _RB_CROSS,
                        es.NEAR: _RB_BOX, es.MISSING: _RB_X}[k]
                self._put("e_pt_" + k, GEOM_POINT, self._multipoint([e.pt for e in errs]),
                          fill=col, stroke=col, icon=icon, size=9, width=2)

    def _clear_markers(self):
        self._flash_timer.stop()
        for m in self._markers:
            try:
                self.canvas.scene().removeItem(m)
            except Exception as _exc:
                logging.getLogger(__name__).debug("%s", _exc)
        self._markers = []

    def _highlight(self, e):
        self._clear_band("sel_poly")
        self._clear_band("sel_ctx")
        self._clear_markers()
        if e is None:
            return
        try:
            ctx = []
            for fid in e.fids[:8]:
                f = self.layer.getFeature(fid)
                if f.isValid() and f.hasGeometry():
                    ctx.append(f.geometry())
            if ctx:
                self._put("sel_ctx", GEOM_POLYGON, QgsGeometry.collectGeometry(ctx),
                          fill=QColor(0, 0, 0, 0), stroke=QColor(0, 150, 200), width=2)
            if e.geom is not None:
                self._put("sel_poly", GEOM_POLYGON, e.geom, fill=QColor(255, 193, 7, 120),
                          stroke=QColor(255, 120, 0), width=4)
            xf = self._xform()
            c = xf.transform(QgsPointXY(e.pt[0], e.pt[1]))
            for icon, size, w in ((_MK_CIRCLE, 26, 3), (_MK_CROSS, 40, 2)):
                m = TrackedMarker(self.canvas)
                m.setIconType(icon)
                m.setIconSize(size)
                m.setPenWidth(w)
                m.setColor(SELECT_COL)
                m.setCenter(c)
                self._markers.append(m)
            self._flash_n = 0
            self._flash_timer.start(220)
        except Exception:
            _log("highlight failed: %s" % traceback.format_exc())

    def _flash_step(self):
        self._flash_n += 1
        vis = self._flash_n % 2 == 0
        for m in self._markers:
            m.setVisible(vis or self._flash_n >= 7)
        if self._flash_n >= 7:
            self._flash_timer.stop()

    # ---- proposed changes ----------------------------------------------------------------
    def _clear_plan(self):
        self._plan = None
        for n in ("prop_poly", "prop_area", "prop_del", "prop_add", "prop_snap", "prop_ov", "prop_gap"):
            self._clear_band(n)

    def _draw_plan(self, changes, areas=(), remove=(), add=(), snaps=(), overlaps=(), gaps=()):
        """Everything the preview can show; green = result, red x = removed, orange = moved."""
        try:
            if changes:
                self._put("prop_poly", GEOM_POLYGON, QgsGeometry.collectGeometry(list(changes.values())),
                          fill=QColor(46, 125, 50, 35), stroke=PROPOSED_COL, width=2)
            if areas:
                self._put("prop_area", GEOM_POLYGON, QgsGeometry.collectGeometry(list(areas)),
                          fill=QColor(46, 125, 50, 130), stroke=QColor(27, 94, 32), width=3)
            if overlaps:
                self._put("prop_ov", GEOM_POLYGON, QgsGeometry.collectGeometry(list(overlaps)),
                          fill=QColor(229, 57, 53, 130), stroke=QColor(229, 57, 53), width=3)
            if gaps:
                self._put("prop_gap", GEOM_POLYGON, QgsGeometry.collectGeometry(list(gaps)),
                          fill=QColor(25, 118, 210, 130), stroke=QColor(25, 118, 210), width=3)
            if remove:
                self._put("prop_del", GEOM_POINT, self._multipoint(list(remove)[:MAX_MAP_ITEMS]),
                          fill=QColor(211, 47, 47), stroke=QColor(211, 47, 47), icon=_RB_X, size=13, width=3)
            if add:
                self._put("prop_add", GEOM_POINT, self._multipoint(list(add)[:MAX_MAP_ITEMS]),
                          fill=PROPOSED_COL, stroke=PROPOSED_COL, icon=_RB_CIRCLE, size=11, width=3)
            lines = [[QgsPointXY(a[0], a[1]), QgsPointXY(b[0], b[1])] for a, b in list(snaps)[:MAX_MAP_ITEMS]
                     if a != b]
            if lines:
                self._put("prop_snap", GEOM_LINE, QgsGeometry.fromMultiPolylineXY(lines),
                          fill=QColor(239, 108, 0), stroke=QColor(239, 108, 0), width=3)
        except Exception:
            _log("draw plan failed: %s" % traceback.format_exc())

    # ==================================================================
    # fixing ONE error
    # ==================================================================
    def _make_plan(self, manual):
        e = self._cur
        choice = self.cb_manual.currentData() if manual else None
        return plan_fix(self.layer, e, self._opts(), choice)

    def _preview_current(self, manual):
        e = self._cur
        if e is None or e.status != es.OPEN:
            return
        self._clear_plan()
        try:
            plan = self._make_plan(manual)
        except FixError as ex:
            self._update_detail(problem=str(ex))
            return
        except Exception as ex:
            _log("plan failed: %s" % traceback.format_exc())
            self._update_detail(problem="unexpected error: %s" % ex)
            return
        self._plan = plan
        self._draw_plan(plan.changes, plan.areas, plan.remove_pts, plan.add_pts, plan.snap_moves)
        self._update_detail(plan_text=plan.text)

    def _fix_current(self, manual):
        e = self._cur
        if e is None or e.status != es.OPEN:
            return
        if not manual and not e.fixable and e.reason and e.kind in es.AREA_KINDS:
            ans = QMessageBox.question(
                self, TITLE, "This %s is %s.\n\nFix it anyway?" % (es.label_of(e.kind).lower(), e.reason))
            if ans != QMessageBox.StandardButton.Yes:
                return
        try:
            plan = self._make_plan(manual)
        except FixError as ex:
            self._update_detail(problem=str(ex))
            return
        except Exception as ex:
            _log("plan failed: %s" % traceback.format_exc())
            self._update_detail(problem="unexpected error: %s" % ex)
            return
        old_row = max(self.table.currentRow(), 0)
        if not self._write(plan.changes, "Bhoomi Mitra \u2013 fix " + es.label_of(e.kind).lower()):
            return
        self._flash_ok(e.pt)
        self._msg("Corrected: %s Review, then save layer edits (Ctrl+Z undoes)." % plan.text, SUCCESS, 8)
        self._after_change(old_row)

    def _after_change(self, old_row):
        self.detect(fresh=False)
        n = self.table.rowCount()
        if not n:
            return
        for off in range(n):
            r = (old_row + off) % n
            e = self._lookup.get(self._row_uid(r))
            if e is not None and e.status == es.OPEN:
                self.table.selectRow(r)
                self.table.scrollToItem(self.table.item(r, 0))
                return

    def _flash_ok(self, pt):
        try:
            self._put("ok_flash", GEOM_POINT, self._multipoint([pt]), fill=FIXED_COL, stroke=FIXED_COL,
                      icon=_RB_CIRCLE, size=22, width=4)
            QTimer.singleShot(1800, lambda: self._clear_band("ok_flash"))
        except Exception as _exc:
            logging.getLogger(__name__).debug("%s", _exc)

    def _ignore_current(self):
        e = self._cur
        if e is None or e.status != es.OPEN:
            return
        self._ignored.add(e.key(self._grid))
        e.status = es.IGNORED
        row = max(self.table.currentRow(), 0)
        self._refill()
        self._draw_errors()
        self._after_ignore(row)

    def _after_ignore(self, row):
        n = self.table.rowCount()
        for off in range(n):
            r = (row + off) % n
            e = self._lookup.get(self._row_uid(r))
            if e is not None and e.status == es.OPEN:
                self.table.selectRow(r)
                return

    # ==================================================================
    # writing
    # ==================================================================
    def _write(self, changes, title):
        if not changes:
            return False
        sess = EditSession(self.layer, title)
        if not sess.begin():
            self._msg("Could not switch the layer to edit mode.", CRITICAL)
            return False
        self._busy = True
        try:
            node_cleaner.apply_changes(self.layer, changes)
            sess.end(True)
            return True
        except Exception as ex:
            sess.end(False)
            self._msg("Failed: %s" % ex, CRITICAL)
            return False
        finally:
            self._busy = False

    def _layer_modified(self):
        if self._busy or not self.chk_auto.isChecked() or not self._errors and not self._fixed:
            return
        self._recheck_timer.start(600)

    # ==================================================================
    # manual tools
    # ==================================================================
    def _toggle_move(self, on):
        if on:
            if self._tool is None:
                self._tool = NodeMoveTool(self.canvas, self.layer, self._scale())
                self._tool.commitRequested.connect(self._on_moved)
                self._tool.hint.connect(self.lbl_hint.setText)
                try:
                    self._tool.deactivated.connect(lambda: self.btn_move.setChecked(False))
                except Exception as _exc:
                    logging.getLogger(__name__).debug("%s", _exc)
            self._tool_flags()
            self.canvas.setMapTool(self._tool)
            self.lbl_hint.setText("Drag a node of a polygon to its new place. Nodes shared with a neighbour "
                                  "move together; Alt = no snapping; Esc / right-click = cancel.")
        else:
            self.lbl_hint.setText("")
            try:
                if self._tool is not None and self.canvas.mapTool() is self._tool:
                    if self._prev_tool is not None and self._prev_tool is not self._tool:
                        self.canvas.setMapTool(self._prev_tool)
                    else:
                        self.canvas.unsetMapTool(self._tool)
            except Exception as _exc:
                logging.getLogger(__name__).debug("%s", _exc)

    def _tool_flags(self, *_):
        if self._tool is not None:
            self._tool.snap_on = self.chk_snap.isChecked()
            self._tool.join_shared = self.chk_join.isChecked()

    def _on_moved(self, changes, desc):
        old_row = max(self.table.currentRow(), 0)
        if self._write(changes, "Bhoomi Mitra \u2013 " + desc.lower()):
            self._msg("%s. Review, then save layer edits (Ctrl+Z undoes)." % desc, SUCCESS, 6)
            self._after_change(old_row)

    def _open_vertex_tool(self):
        try:
            if not self.layer.isEditable():
                self.layer.startEditing()
            self.iface.setActiveLayer(self.layer)
            self.iface.actionVertexTool().trigger()
            self.lbl_hint.setText("QGIS vertex tool is active \u2013 edit the highlighted spot; the list "
                                  "re-checks by itself after each edit.")
        except Exception as ex:
            self._msg("Could not start the vertex tool: %s" % ex, WARNING)

    # ==================================================================
    # everything at once
    # ==================================================================
    def _auto(self):
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        try:
            return auto_plan(self.layer, self._fids(), self._opts())
        finally:
            QApplication.restoreOverrideCursor()

    def _auto_text(self, res):
        sc = self._scale()
        t = "%d polygon(s) would change" % len(res["changes"])
        if res.get("repaired"):
            t += " (%d invalid shape(s) repaired)" % len(res["repaired"])
        if res["nodes"]:
            s = res["nodes"]["stats"]
            t += ": %d duplicate node(s), %d spike(s), %d straight-line node(s) removed" % (
                s["close"], s["spikes"], s["collinear"])
        if res["topo"]:
            s = res["topo"]["stats"]
            t += "; %d node(s) snapped, %d added, %d overlap(s) (%.4g m\u00b2), %d gap(s) (%.4g m\u00b2) fixed" % (
                s["snapped"], s["inserted"], s["overlaps"], s["overlap_area"] * sc * sc, s["gaps"],
                s["gap_area"] * sc * sc)
            if s["skipped_large"]:
                t += "; %d bigger than the limit left alone" % s["skipped_large"]
        t += "."
        if res["skipped"]:
            t += " %d polygon(s) left untouched (result would be invalid)." % len(res["skipped"])
        return t

    def _preview_all(self):
        self._clear_plan()
        try:
            res = self._auto()
        except Exception as ex:
            _log("preview failed: %s" % traceback.format_exc())
            self._msg("Preview failed: %s" % ex, CRITICAL)
            return
        self._draw_plan(res["changes"], remove=res["removed"], add=res["inserted"], snaps=res["snapped"],
                        overlaps=res["overlaps"], gaps=res["gaps"])
        left = len([e for e in self._errors if e.status == es.OPEN])
        txt = self._auto_text(res)
        if not res["changes"]:
            txt = "Nothing to fix automatically with these settings. " + txt
        self.lbl_sum.setText("<b>Preview</b> (green outline = polygons that change, red x = nodes removed, "
                             "orange line = node moved, green dot = node added, red / blue = overlap / gap):"
                             "<br>%s<br>%d error(s) listed; the rest need a manual decision." % (txt, left))

    def _fix_all(self):
        try:
            res = self._auto()
        except Exception as ex:
            _log("fix all failed: %s" % traceback.format_exc())
            self._msg("Failed: %s" % ex, CRITICAL)
            return
        if not res["changes"]:
            self.lbl_sum.setText("Nothing to fix automatically with these settings.<br>" + self._auto_text(res))
            return
        ans = QMessageBox.question(self, TITLE, "Apply the automatic corrections?\n\n" + self._auto_text(res) +
                                   "\n\n(Use \u201cPreview all fixes\u201d first to see them on the map. "
                                   "Ctrl+Z undoes the whole fix.)")
        if ans != QMessageBox.StandardButton.Yes:
            return
        if self._write(res["changes"], "Bhoomi Mitra \u2013 fix all geometry errors"):
            self._clear_plan()
            self._msg("Fixed %d polygon(s). Review, then save layer edits (Ctrl+Z undoes)." % len(res["changes"]))
            self.detect(fresh=False)

    # ==================================================================
    def closeEvent(self, ev):
        self._recheck_timer.stop()
        self._flash_timer.stop()
        try:
            self.layer.layerModified.disconnect(self._layer_modified)
        except Exception as _exc:
            logging.getLogger(__name__).debug("%s", _exc)
        self._clear_markers()
        self._remove_bands()
        if self._tool is not None:
            try:
                self._tool.cleanup()
                if self._prev_tool is not None and self._prev_tool is not self._tool:
                    self.canvas.setMapTool(self._prev_tool)
                else:
                    self.canvas.unsetMapTool(self._tool)
            except Exception as _exc:
                logging.getLogger(__name__).debug("%s", _exc)
        self.canvas.refresh()
        super().closeEvent(ev)
