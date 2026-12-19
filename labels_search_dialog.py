# -*- coding: utf-8 -*-
"""Advanced Multi-Attribute Labels & Attribute Search dialog.

Labels: ONE label per feature (HTML, coloured lines, NULL lines vanish) and settings that make the labels of
several layers show together (priority, overlap handling, no obstacle effect, visible-polygon centroid).
Search: any layer / any attribute, several words in any order, ranked results, arrow-key browsing with
auto zoom, select matches, open the attribute table.
"""
import logging
import json
import traceback

from qgis.PyQt.QtCore import QEvent, QSettings, Qt, QTimer
from qgis.PyQt.QtGui import QColor, QFont
from qgis.PyQt.QtWidgets import (
    QAbstractItemView, QButtonGroup, QCheckBox, QColorDialog, QComboBox, QDialog,
    QDoubleSpinBox, QFontComboBox, QGroupBox, QHBoxLayout, QHeaderView, QInputDialog,
    QLabel, QLineEdit, QListWidget, QListWidgetItem, QMessageBox, QPushButton,
    QRadioButton, QSpinBox, QTableWidget, QTableWidgetItem, QTabWidget, QTextBrowser,
    QToolButton, QVBoxLayout, QWidget,
)
from qgis.core import (
    Qgis, QgsCoordinateTransform, QgsFeatureRequest, QgsGeometry, QgsMessageLog, QgsPalLayerSettings,
    QgsPointXY, QgsProject, QgsProperty, QgsRuleBasedLabeling, QgsTextBufferSettings, QgsTextFormat,
    QgsVectorLayer, QgsVectorLayerSimpleLabeling, QgsWkbTypes,
)

from .label_centroid import DONE_PROP, make_visible
from . import labels_search_calc as lsc
from .canvas_items import TrackedBand
from .splitter_core import GEOM_LINE, GEOM_POLYGON
from .ui_kit import busy_cursor, fit_dialog, info_label, primary, scroll_wrap

TITLE = "Bhoomi Mitra \u2013 Attribute Labels"
TITLE_SEARCH = "Bhoomi Mitra \u2013 Attribute Search"
_KEY = "acre_polygon_splitter/labels_search/%s"
_PROP = "bhoomi_mitra/label_cfg"          # the label setup is kept inside the project, per layer
DEFAULT_COLORS = ("#c62828", "#1565c0", "#2e7d32", "#212121", "#6a1b9a", "#e65100")
MAX_ROWS = 300
ALL = "*"


def _enum(*paths):
    """First enum value that exists on this QGIS (names moved between 3.x and 4.x)."""
    ns = {"Qgis": Qgis, "QgsPalLayerSettings": QgsPalLayerSettings}
    for path in paths:
        try:
            parts = path.split(".")
            o = ns[parts[0]]
            for p in parts[1:]:
                o = getattr(o, p)
            return o
        except (AttributeError, KeyError) as _exc:
            logging.getLogger(__name__).debug("%s", _exc)
            continue
    return None


def _vector_layers(points=False):
    """Polygon and line layers (labels) - or every map layer with geometry (search)."""
    out = []
    for lyr in QgsProject.instance().mapLayers().values():
        if not isinstance(lyr, QgsVectorLayer):
            continue
        gt = QgsWkbTypes.geometryType(lyr.wkbType())
        if gt in (GEOM_POLYGON, GEOM_LINE) or (points and lyr.isSpatial()):
            out.append(lyr)
    return sorted(out, key=lambda x: x.name().lower())


def layer_label_items(lyr):
    """The attribute list applied as labels on `lyr` (empty when none)."""
    try:
        raw = lyr.customProperty(_PROP, "")
        return json.loads(raw).get("items", []) if raw else []
    except Exception:
        return []


class LabelsSearchDialog(QDialog):
    def __init__(self, iface, layer=None, parent=None, mode="labels"):
        """mode "labels" = Attribute Labels window, "search" = Attribute Search window (two toolbar buttons)."""
        super().__init__(parent)
        self.iface = iface
        self.canvas = iface.mapCanvas()
        self.mode = "search" if mode == "search" else "labels"
        self._loading = True                       # no live label apply while the window is being filled
        self.setWindowTitle(TITLE_SEARCH if self.mode == "search" else TITLE)
        self.setModal(False)
        if self.mode == "search":
            fit_dialog(self, 560, 560, corner=True)
        else:
            fit_dialog(self, 640, 700)
        self._live_timer = QTimer(self)
        self._live_timer.setSingleShot(True)
        self._live_timer.setInterval(350)
        self._live_timer.timeout.connect(self._live_apply)
        self._flash_bands = []
        self._flash_timer = QTimer(self)
        self._flash_timer.setSingleShot(True)
        self._flash_timer.timeout.connect(self._clear_flash)
        self._ver = {}              # layer id -> change counter (the search table is rebuilt when it moves)
        self._tcache = {}           # layer id -> (version, {field: [(fid, text)]})
        self._conns = []
        self._hits = []
        self._busy = False
        self._search_timer = QTimer(self)
        self._search_timer.setSingleShot(True)
        self._search_timer.setInterval(120)
        self._search_timer.timeout.connect(self._run_search)
        self._build_ui(layer)
        self._loading = False

    # ==================================================================
    # UI
    # ==================================================================
    def _build_ui(self, init_layer):
        root = QVBoxLayout(self)
        root.setContentsMargins(6, 6, 6, 6)
        root.setSpacing(4)

        # Labels and Search are two separate windows now; only the page of this window is shown (the other
        # page is built but kept hidden, so the shared layer handling stays in one place).
        lbl_page = self._build_labels_tab()
        srch_page = self._build_search_tab()
        show, hide = (srch_page, lbl_page) if self.mode == "search" else (lbl_page, srch_page)
        root.addWidget(show, 1)
        hide.setParent(self)
        hide.hide()

        bot = QHBoxLayout()
        self.lbl_status = info_label("")
        bot.addWidget(self.lbl_status, 1)
        btn_close = QPushButton("Close")
        btn_close.setAutoDefault(False)
        btn_close.clicked.connect(self.close)
        bot.addWidget(btn_close)
        root.addLayout(bot)

        self._reload_layers(init_layer)
        self._load_presets_combo()

    def _build_labels_tab(self):
        inner = QWidget()
        v = QVBoxLayout(inner)
        v.setContentsMargins(4, 4, 4, 4)
        v.setSpacing(4)

        # 1. Layer + Presets
        r = QHBoxLayout()
        r.addWidget(QLabel("Layer:"))
        self.cb_lbl_layer = QComboBox()
        r.addWidget(self.cb_lbl_layer, 1)
        r.addWidget(QLabel("Preset:"))
        self.cb_preset = QComboBox()
        r.addWidget(self.cb_preset)
        self.btn_save_preset = QPushButton("Save...")
        self.btn_del_preset = QPushButton("Delete")
        for b in (self.btn_save_preset, self.btn_del_preset):
            b.setAutoDefault(False)
            r.addWidget(b)
        v.addLayout(r)

        # 2. Attribute table
        g_attr = QGroupBox("Attributes, Prefix/Suffix & Style (ordered top to bottom)")
        la = QVBoxLayout(g_attr)
        la.setSpacing(3)
        self.tbl_attr = QTableWidget(0, 9)
        self.tbl_attr.setHorizontalHeaderLabels(
            ["On", "Field", "Pre", "Prefix", "Suf", "Suffix", "Colour", "Size", "B / I"]
        )
        self.tbl_attr.verticalHeader().setVisible(False)
        self.tbl_attr.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.tbl_attr.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        hdr = self.tbl_attr.horizontalHeader()
        hdr.setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        for col, w in ((0, 30), (1, 105), (2, 30), (3, 78), (4, 30), (5, 68), (6, 54), (7, 54), (8, 62)):
            self.tbl_attr.setColumnWidth(col, w)
        self.tbl_attr.setMinimumHeight(140)
        la.addWidget(self.tbl_attr)

        arow = QHBoxLayout()
        self.btn_up = QPushButton("\u2191 Up")
        self.btn_down = QPushButton("\u2193 Down")
        self.btn_all_on = QPushButton("All On")
        self.btn_all_off = QPushButton("All Off")
        arow.addWidget(self.btn_up)
        arow.addWidget(self.btn_down)
        arow.addStretch()
        arow.addWidget(QLabel("Font:"))
        self.cb_font = QFontComboBox()
        self.cb_font.setCurrentFont(QFont("Lohit Telugu"))
        arow.addWidget(self.cb_font)
        arow.addWidget(self.btn_all_on)
        arow.addWidget(self.btn_all_off)
        for b in (self.btn_up, self.btn_down, self.btn_all_on, self.btn_all_off):
            b.setAutoDefault(False)
        la.addLayout(arow)
        v.addWidget(g_attr)

        # 3. Look & placement
        g_lay = QGroupBox("Look & placement")
        ll = QVBoxLayout(g_lay)
        l1 = QHBoxLayout()
        l1.addWidget(QLabel("Line spacing:"))
        self.sp_spacing = QDoubleSpinBox()
        self.sp_spacing.setRange(0.9, 2.5)
        self.sp_spacing.setSingleStep(0.1)
        self.sp_spacing.setValue(1.25)
        l1.addWidget(self.sp_spacing)
        l1.addWidget(QLabel("Align:"))
        self.cb_align = QComboBox()
        self.cb_align.addItem("Center", "center")
        self.cb_align.addItem("Left", "left")
        self.cb_align.addItem("Right", "right")
        l1.addWidget(self.cb_align)
        l1.addWidget(QLabel("Placement:"))
        self.cb_place = QComboBox()
        self.cb_place.addItem("Over centroid", "over")
        self.cb_place.addItem("Around centroid", "around")
        self.cb_place.addItem("Free (inside)", "free")
        l1.addWidget(self.cb_place)
        self.chk_halo = QCheckBox("White halo")
        self.chk_halo.setChecked(True)
        l1.addWidget(self.chk_halo)
        ll.addLayout(l1)
        l2 = QHBoxLayout()
        l2.addWidget(QLabel("Position:"))
        self.cb_pos = QComboBox()
        self.cb_pos.addItem("Auto \u2013 spread when other layers have labels", "auto")
        self.cb_pos.addItem("Centre", "over")
        self.cb_pos.addItem("Above centre", "above")
        self.cb_pos.addItem("Below centre", "below")
        self.cb_pos.addItem("Right of centre", "right")
        self.cb_pos.addItem("Left of centre", "left")
        self.cb_pos.setToolTip("Give each layer its own place (e.g. one Above, one Below) so both layers' labels "
                               "show together at every zoom. Auto picks a free place for you.")
        l2.addWidget(self.cb_pos, 1)
        l2.addWidget(QLabel("Label type:"))
        self.cb_engine = QComboBox()
        self.cb_engine.addItem("Separate lines (old QGIS) \u2013 default", "rules")
        self.cb_engine.addItem("One label per feature (HTML, colours in one label)", "html")
        self.cb_engine.setCurrentIndex(0)                 # the old QGIS way is the default
        if not hasattr(QgsTextFormat, "setAllowHtmlFormatting"):
            self.cb_engine.setEnabled(False)
            self.cb_engine.setToolTip("This QGIS cannot draw HTML labels, so each line is a separate label.")
        else:
            self.cb_engine.setToolTip("Separate lines: every attribute is its own label, like the old QGIS (default).\n"
                                      "One label per feature: all lines kept together in one place.")
        l2.addWidget(self.cb_engine, 1)
        ll.addLayout(l2)
        v.addWidget(g_lay)

        g_vis = QGroupBox("Several layers \u2013 show every layer's labels at every zoom")
        lv = QVBoxLayout(g_vis)
        v1 = QHBoxLayout()
        v1.addWidget(QLabel("When labels collide:"))
        self.cb_overlap = QComboBox()
        self.cb_overlap.addItem("Keep all visible (overlap only if needed)", "if_required")
        self.cb_overlap.addItem("Show every label, ignore collisions", "allow")
        self.cb_overlap.addItem("Hide colliding labels (QGIS default)", "prevent")
        self.cb_overlap.setToolTip("QGIS hides a label that collides with another layer's label or shape - the reason "
                                   "one layer's labels showed only zoomed in and the other's only zoomed out.")
        v1.addWidget(self.cb_overlap, 1)
        v1.addWidget(QLabel("Priority (0\u201310):"))
        self.sp_priority = QSpinBox()
        self.sp_priority.setRange(0, 10)
        self.sp_priority.setValue(7)
        self.sp_priority.setToolTip("Higher wins when two layers' labels want the same place.")
        v1.addWidget(self.sp_priority)
        lv.addLayout(v1)
        v2 = QHBoxLayout()
        self.chk_noobs = QCheckBox("This layer's shapes do not push other layers' labels away")
        self.chk_noobs.setChecked(True)
        v2.addWidget(self.chk_noobs, 1)
        self.chk_fit = QCheckBox("Only if the label fits inside the polygon")
        v2.addWidget(self.chk_fit)
        lv.addLayout(v2)
        v3 = QHBoxLayout()
        v3.addWidget(QLabel("Show labels only when zoomed in closer than 1 :"))
        self.sp_scale = QSpinBox()
        self.sp_scale.setRange(0, 10000000)
        self.sp_scale.setSingleStep(500)
        self.sp_scale.setSpecialValueText("always")
        self.sp_scale.setToolTip("always = no limit. e.g. 5000 hides the labels when the map is smaller than 1:5000.")
        v3.addWidget(self.sp_scale)
        v3.addStretch()
        lv.addLayout(v3)
        v.addWidget(g_vis)

        # 4. Preview
        g_prev = QGroupBox("Preview (NULL / empty values are skipped automatically)")
        lp = QVBoxLayout(g_prev)
        self.tb_preview = QTextBrowser()
        self.tb_preview.setMaximumHeight(110)
        lp.addWidget(self.tb_preview)
        v.addWidget(g_prev)

        # Actions
        act = QHBoxLayout()
        self.btn_apply_lbl = primary(QPushButton("Apply Labels"))
        self.btn_clear_lbl = QPushButton("Turn Off Labels")
        self.btn_clear_lbl.setAutoDefault(False)
        self.chk_live = QCheckBox("Live \u2013 labels change on the map as you tick")
        self.chk_live.setToolTip("On: every tick, colour, size or setting is shown on the map at once (no Apply "
                                 "needed). Off: press Apply Labels.")
        self.chk_live.setChecked(QSettings().value(_KEY % "live_labels", "true") in (True, "true", "1"))
        self.chk_live.toggled.connect(lambda on: QSettings().setValue(_KEY % "live_labels", bool(on)))
        act.addWidget(self.chk_live)
        act.addStretch()
        act.addWidget(self.btn_apply_lbl)
        act.addWidget(self.btn_clear_lbl)
        v.addLayout(act)

        # Signals
        self.cb_lbl_layer.currentIndexChanged.connect(self._on_lbl_layer_changed)
        self.cb_preset.currentIndexChanged.connect(self._on_preset_selected)
        self.btn_save_preset.clicked.connect(self._save_preset)
        self.btn_del_preset.clicked.connect(self._delete_preset)
        self.btn_up.clicked.connect(lambda: self._move_row(-1))
        self.btn_down.clicked.connect(lambda: self._move_row(1))
        self.btn_all_on.clicked.connect(lambda: self._toggle_all(True))
        self.btn_all_off.clicked.connect(lambda: self._toggle_all(False))
        self.cb_font.currentFontChanged.connect(lambda *_: self._refresh_preview())
        self.sp_spacing.valueChanged.connect(lambda *_: self._refresh_preview())
        self.cb_align.currentIndexChanged.connect(lambda *_: self._refresh_preview())
        self.btn_apply_lbl.clicked.connect(self._apply_labels)
        self.btn_clear_lbl.clicked.connect(self._clear_labels)
        for w in (self.cb_place, self.cb_pos, self.cb_engine, self.cb_overlap):     # settings without a preview
            w.currentIndexChanged.connect(lambda *_: self._auto_apply())
        for w in (self.chk_halo, self.chk_noobs, self.chk_fit):
            w.toggled.connect(lambda *_: self._auto_apply())
        for w in (self.sp_priority, self.sp_scale):
            w.valueChanged.connect(lambda *_: self._auto_apply())

        return scroll_wrap(inner)

    def _build_search_tab(self):
        w = QWidget()
        v = QVBoxLayout(w)
        v.setContentsMargins(4, 4, 4, 4)
        v.setSpacing(5)

        # Layer & Field
        r1 = QHBoxLayout()
        r1.addWidget(QLabel("Layer:"))
        self.cb_srch_layer = QComboBox()
        r1.addWidget(self.cb_srch_layer, 1)
        r1.addWidget(QLabel("Attribute:"))
        self.cb_srch_field = QComboBox()
        r1.addWidget(self.cb_srch_field, 1)
        v.addLayout(r1)

        # Search type
        r2 = QHBoxLayout()
        r2.addWidget(QLabel("Mode:"))
        self.rb_contains = QRadioButton("Contains")
        self.rb_starts = QRadioButton("Starts with")
        self.rb_equal = QRadioButton("Exact")
        self.rb_contains.setToolTip("Every word you type must occur, in any order. 12/3, 12-3 and 12 / 3 count as the same.")
        saved_mode = QSettings().value(_KEY % "search_mode", "contains")
        {"equal": self.rb_equal, "starts": self.rb_starts}.get(saved_mode, self.rb_contains).setChecked(True)
        grp = QButtonGroup(self)
        for rb in (self.rb_contains, self.rb_starts, self.rb_equal):
            grp.addButton(rb)
            r2.addWidget(rb)
        self.btn_set_def = QPushButton("Set as Default")      # not needed any more: the mode is remembered
        self.btn_set_def.setAutoDefault(False)
        self.btn_set_def.hide()
        r2.addStretch()
        v.addLayout(r2)

        # Search input
        r3 = QHBoxLayout()
        r3.addWidget(QLabel("Search:"))
        self.ed_search = QLineEdit()
        self.ed_search.setClearButtonEnabled(True)
        self.ed_search.setPlaceholderText("Type LPM / survey no. / name (Telugu / English).  \u2191 \u2193 browse, Enter zooms")
        self.ed_search.installEventFilter(self)
        self.btn_clear_srch = QPushButton("Clear")
        self.btn_clear_srch.setAutoDefault(False)
        r3.addWidget(self.ed_search, 1)
        self.btn_clear_srch.hide()                 # the (x) inside the search box clears it
        v.addLayout(r3)

        self.chk_auto = QCheckBox("Zoom and flash while I browse the results (\u2191 \u2193 keys or click)")
        self.chk_auto.setChecked(QSettings().value(_KEY % "auto_zoom", "true") in (True, "true", "1"))
        v.addWidget(self.chk_auto)

        # Live suggestions
        v.addWidget(QLabel("Live Suggestions (click to filter / select):"))
        self.lst_suggest = QListWidget()
        self.lst_suggest.setMaximumHeight(90)
        v.addWidget(self.lst_suggest)

        # Matching results
        self.lbl_count = info_label("Type a value to search.")
        v.addWidget(self.lbl_count)
        self.tbl_results = QTableWidget(0, 5)
        self.tbl_results.setHorizontalHeaderLabels(["Layer", "FID", "Attribute", "Matched value", "Details"])
        self.tbl_results.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.tbl_results.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)   # Ctrl / Shift: several rows
        self.tbl_results.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.tbl_results.verticalHeader().setVisible(False)
        self.tbl_results.horizontalHeader().setStretchLastSection(True)
        for col, wd in ((0, 90), (1, 50), (2, 90), (3, 140)):
            self.tbl_results.setColumnWidth(col, wd)
        v.addWidget(self.tbl_results, 1)

        # Action buttons
        r4 = QHBoxLayout()
        self.btn_zoom = QPushButton("Zoom")
        self.btn_flash = QPushButton("Flash")
        self.btn_flash_all = QPushButton("Flash all")
        self.btn_flash.setToolTip("Flash only (no zoom) every row you selected in the list. "
                                  "Ctrl+click or Shift+click to select several rows.")
        self.btn_flash_all.setToolTip("Flash only (no zoom) every matching feature at once.")
        self.btn_zoom_flash = primary(QPushButton("Zoom + Flash"))
        self.btn_zoom_all = QPushButton("Zoom to All")
        self.btn_select = QPushButton("Select matches")
        self.btn_table = QPushButton("Table")
        self.btn_select.setToolTip("Select every matching feature in its layer.")
        self.btn_table.setToolTip("Open the attribute table showing only these matches (layer of the chosen row).")
        for b in (self.btn_zoom, self.btn_flash, self.btn_flash_all, self.btn_zoom_all, self.btn_select, self.btn_table):
            b.setAutoDefault(False)
        self.btn_zoom.hide()                       # Zoom + Flash (or Enter, or the arrow keys) does both
        r4.addWidget(self.btn_zoom_flash)
        r4.addWidget(self.btn_flash)
        r4.addWidget(self.btn_flash_all)
        r4.addStretch()
        for b in (self.btn_zoom_all, self.btn_select, self.btn_table):
            r4.addWidget(b)
        v.addLayout(r4)

        # Signals
        self.cb_srch_layer.currentIndexChanged.connect(self._on_srch_layer_changed)
        self.cb_srch_field.currentIndexChanged.connect(lambda *_: self._schedule_search())
        # saved only when the USER picks a column (not when the list is refilled), so it stays until changed
        self.cb_srch_field.activated.connect(
            lambda *_: QSettings().setValue(_KEY % "srch_field", self.cb_srch_field.currentData()))
        for rb in (self.rb_contains, self.rb_starts, self.rb_equal):
            rb.toggled.connect(lambda *_: self._schedule_search())
            rb.toggled.connect(lambda on: QSettings().setValue(_KEY % "search_mode", self._mode()) if on else None)
        self.btn_set_def.clicked.connect(self._save_default_search_mode)
        self.ed_search.textChanged.connect(lambda *_: self._schedule_search())
        self.ed_search.returnPressed.connect(self._zoom_flash_selected)
        self.btn_clear_srch.clicked.connect(self._clear_search)
        self.lst_suggest.itemClicked.connect(self._on_suggestion_clicked)
        self.tbl_results.itemDoubleClicked.connect(lambda *_: self._zoom_flash_selected())
        self.tbl_results.currentCellChanged.connect(self._row_changed)
        self.chk_auto.toggled.connect(lambda on: QSettings().setValue(_KEY % "auto_zoom", bool(on)))
        self.btn_zoom.clicked.connect(lambda: self._act_selected(zoom=True, flash=False))
        self.btn_flash.clicked.connect(self._flash_selected_rows)
        self.btn_flash_all.clicked.connect(self._flash_all_matches)
        self.btn_zoom_flash.clicked.connect(self._zoom_flash_selected)
        self.btn_zoom_all.clicked.connect(self._zoom_all_matches)
        self.btn_select.clicked.connect(self._select_matches)
        self.btn_table.clicked.connect(self._open_table)

        return w

    def eventFilter(self, obj, ev):
        """Up / Down in the search box move through the results, Esc clears the flash."""
        try:
            if obj is self.ed_search and ev.type() == QEvent.Type.KeyPress:
                k = ev.key()
                if k in (Qt.Key.Key_Down, Qt.Key.Key_Up) and self.tbl_results.rowCount():
                    r = self.tbl_results.currentRow()
                    r = 0 if r < 0 else r + (1 if k == Qt.Key.Key_Down else -1)
                    r = max(0, min(self.tbl_results.rowCount() - 1, r))
                    self.tbl_results.selectRow(r)
                    return True
                if k == Qt.Key.Key_Escape:
                    self._clear_flash()
        except Exception as _exc:
            logging.getLogger(__name__).debug("%s", _exc)
        return super().eventFilter(obj, ev)

    # ==================================================================
    # Layer loading
    # ==================================================================
    def _watch_layers(self, layers):
        """Rebuild the search table of a layer when its attributes change (it used to go stale after edits)."""
        for sig, slot in self._conns:
            try:
                sig.disconnect(slot)
            except Exception as _exc:
                logging.getLogger(__name__).debug("%s", _exc)
        self._conns = []
        for lyr in layers:
            def slot(*_a, lid=lyr.id()):
                self._bump(lid)
            for name in ("attributeValueChanged", "featureAdded", "featureDeleted", "editingStopped", "afterRollBack"):
                sig = getattr(lyr, name, None)
                if sig is None:
                    continue
                try:
                    sig.connect(slot)
                    self._conns.append((sig, slot))
                except Exception as _exc:
                    logging.getLogger(__name__).debug("%s", _exc)

    def _bump(self, lid):
        self._ver[lid] = self._ver.get(lid, 0) + 1
        if self.isVisible() and self.ed_search.text().strip():
            self._schedule_search()

    def _layer_caption(self, lyr):
        return "%s  (labels on)" % lyr.name() if lyr.labelsEnabled() else lyr.name()

    def _reload_layers(self, prefer=None):
        lbl_layers = _vector_layers()
        all_layers = _vector_layers(points=True)
        self._watch_layers(all_layers)
        if prefer is None:
            prefer = self.iface.activeLayer()
        s = QSettings()

        self.cb_lbl_layer.blockSignals(True)
        self.cb_lbl_layer.clear()
        for lyr in lbl_layers:
            self.cb_lbl_layer.addItem(self._layer_caption(lyr), lyr.id())
        if prefer is not None:
            i = self.cb_lbl_layer.findData(prefer.id())
            if i >= 0:
                self.cb_lbl_layer.setCurrentIndex(i)
        self.cb_lbl_layer.blockSignals(False)

        self.cb_srch_layer.blockSignals(True)
        self.cb_srch_layer.clear()
        if len(all_layers) > 1:
            self.cb_srch_layer.addItem("\u2605 All layers", ALL)
        for lyr in all_layers:
            self.cb_srch_layer.addItem(lyr.name(), lyr.id())
        # the layer chosen last time, otherwise All layers - the user can type straight away
        i = self.cb_srch_layer.findData(s.value(_KEY % "srch_layer", ""))
        if i < 0:
            i = self.cb_srch_layer.findData(ALL)
        if i < 0 and prefer is not None:
            i = self.cb_srch_layer.findData(prefer.id())
        if i >= 0:
            self.cb_srch_layer.setCurrentIndex(i)
        self.cb_srch_layer.blockSignals(False)
        self._on_lbl_layer_changed()
        self._on_srch_layer_changed()

    def _refresh_layer_captions(self):
        self.cb_lbl_layer.blockSignals(True)
        for i in range(self.cb_lbl_layer.count()):
            lyr = QgsProject.instance().mapLayer(self.cb_lbl_layer.itemData(i))
            if lyr is not None:
                self.cb_lbl_layer.setItemText(i, self._layer_caption(lyr))
        self.cb_lbl_layer.blockSignals(False)

    def _lbl_layer(self):
        return QgsProject.instance().mapLayer(self.cb_lbl_layer.currentData()) if self.cb_lbl_layer.count() else None

    def _srch_layers(self):
        data = self.cb_srch_layer.currentData()
        if data == ALL:
            return _vector_layers(points=True)
        lyr = QgsProject.instance().mapLayer(data) if data else None
        return [lyr] if lyr is not None else []

    # ==================================================================
    # Tab 1: Advanced Labels Logic
    # ==================================================================
    def _on_lbl_layer_changed(self, *_):
        was = self._loading
        self._loading = True                       # filling the table is not a user change
        try:
            self._fill_lbl_layer()
        finally:
            self._loading = was

    def _fill_lbl_layer(self):
        lyr = self._lbl_layer()
        self.tbl_attr.setRowCount(0)
        if lyr is None:
            self._refresh_preview()
            return
        fields = [f.name() for f in lyr.fields()]
        self.tbl_attr.setRowCount(len(fields))
        for r, name in enumerate(fields):
            self._populate_attr_row(r, {          # nothing is pre-ticked and no prefix is pre-filled
                "enabled": False,
                "field": name,
                "use_prefix": False,
                "prefix": "",
                "use_suffix": False,
                "suffix": "",
                "color": DEFAULT_COLORS[r % len(DEFAULT_COLORS)],
                "size": 10,
                "bold": False,
                "italic": False,
            })
        try:                                    # what was applied last time on this layer comes back
            raw = lyr.customProperty(_PROP, "")
            if raw:
                self._load_cfg(json.loads(raw))
        except Exception as _exc:
            logging.getLogger(__name__).debug("%s", _exc)
        self._refresh_preview()

    def _populate_attr_row(self, r, cfg):
        chk_on = QCheckBox()
        chk_on.setChecked(bool(cfg.get("enabled", True)))
        chk_on.toggled.connect(lambda *_: self._refresh_preview())
        self.tbl_attr.setCellWidget(r, 0, self._centered(chk_on))

        it_fld = QTableWidgetItem(cfg["field"])
        it_fld.setFlags(it_fld.flags() & ~Qt.ItemFlag.ItemIsEditable)
        self.tbl_attr.setItem(r, 1, it_fld)

        chk_pre = QCheckBox()
        chk_pre.setChecked(bool(cfg.get("use_prefix", True)))
        chk_pre.toggled.connect(lambda *_: self._refresh_preview())
        self.tbl_attr.setCellWidget(r, 2, self._centered(chk_pre))

        ed_pre = QLineEdit(cfg.get("prefix", ""))
        ed_pre.textChanged.connect(lambda *_: self._refresh_preview())
        self.tbl_attr.setCellWidget(r, 3, ed_pre)

        chk_suf = QCheckBox()
        chk_suf.setChecked(bool(cfg.get("use_suffix", False)))
        chk_suf.toggled.connect(lambda *_: self._refresh_preview())
        self.tbl_attr.setCellWidget(r, 4, self._centered(chk_suf))

        ed_suf = QLineEdit(cfg.get("suffix", ""))
        ed_suf.textChanged.connect(lambda *_: self._refresh_preview())
        self.tbl_attr.setCellWidget(r, 5, ed_suf)

        col_hex = cfg.get("color", "#000000")
        btn_col = QPushButton()
        btn_col.setProperty("hex_color", col_hex)
        btn_col.setStyleSheet("background:%s; border:1px solid #555; min-width:36px;" % col_hex)
        btn_col.setAutoDefault(False)
        btn_col.clicked.connect(lambda _c=False, b=btn_col: self._pick_color(b))
        self.tbl_attr.setCellWidget(r, 6, btn_col)

        sp_sz = QSpinBox()
        sp_sz.setRange(6, 36)
        sp_sz.setValue(int(cfg.get("size", 10)))
        sp_sz.valueChanged.connect(lambda *_: self._refresh_preview())
        self.tbl_attr.setCellWidget(r, 7, sp_sz)

        bi = QWidget()
        lbi = QHBoxLayout(bi)
        lbi.setContentsMargins(2, 0, 2, 0)
        lbi.setSpacing(2)
        tb_b = QToolButton()
        tb_b.setText("B")
        tb_b.setCheckable(True)
        tb_b.setChecked(bool(cfg.get("bold", False)))
        tb_b.setStyleSheet("font-weight:bold;")
        tb_i = QToolButton()
        tb_i.setText("I")
        tb_i.setCheckable(True)
        tb_i.setChecked(bool(cfg.get("italic", False)))
        tb_i.setStyleSheet("font-style:italic;")
        tb_b.toggled.connect(lambda *_: self._refresh_preview())
        tb_i.toggled.connect(lambda *_: self._refresh_preview())
        lbi.addWidget(tb_b)
        lbi.addWidget(tb_i)
        self.tbl_attr.setCellWidget(r, 8, bi)

    @staticmethod
    def _centered(w):
        box = QWidget()
        lay = QHBoxLayout(box)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setAlignment(Qt.AlignmentFlag.AlignCenter)
        lay.addWidget(w)
        return box

    def _pick_color(self, btn):
        cur = QColor(btn.property("hex_color") or "#000000")
        c = QColorDialog.getColor(cur, self, "Choose Label Colour")
        if c.isValid():
            hx = c.name()
            btn.setProperty("hex_color", hx)
            btn.setStyleSheet("background:%s; border:1px solid #555; min-width:36px;" % hx)
            self._refresh_preview()

    def _row_cfg(self, r):
        chk_on = self.tbl_attr.cellWidget(r, 0).findChild(QCheckBox)
        fld = self.tbl_attr.item(r, 1).text()
        chk_pre = self.tbl_attr.cellWidget(r, 2).findChild(QCheckBox)
        ed_pre = self.tbl_attr.cellWidget(r, 3)
        chk_suf = self.tbl_attr.cellWidget(r, 4).findChild(QCheckBox)
        ed_suf = self.tbl_attr.cellWidget(r, 5)
        btn_col = self.tbl_attr.cellWidget(r, 6)
        sp_sz = self.tbl_attr.cellWidget(r, 7)
        tbs = self.tbl_attr.cellWidget(r, 8).findChildren(QToolButton)
        return {
            "enabled": chk_on.isChecked(),
            "field": fld,
            "use_prefix": chk_pre.isChecked(),
            "prefix": ed_pre.text(),
            "use_suffix": chk_suf.isChecked(),
            "suffix": ed_suf.text(),
            "color": btn_col.property("hex_color") or "#000000",
            "font": self.cb_font.currentFont().family(),
            "size": sp_sz.value(),
            "bold": tbs[0].isChecked(),
            "italic": tbs[1].isChecked(),
        }

    def _all_configs(self):
        return [self._row_cfg(r) for r in range(self.tbl_attr.rowCount())]

    def _move_row(self, delta):
        r = self.tbl_attr.currentRow()
        nr = r + delta
        if r < 0 or nr < 0 or nr >= self.tbl_attr.rowCount():
            return
        cfgs = self._all_configs()
        cfgs[r], cfgs[nr] = cfgs[nr], cfgs[r]
        for idx in (r, nr):
            self._populate_attr_row(idx, cfgs[idx])
        self.tbl_attr.selectRow(nr)
        self._refresh_preview()

    def _toggle_all(self, on):
        for r in range(self.tbl_attr.rowCount()):
            chk = self.tbl_attr.cellWidget(r, 0).findChild(QCheckBox)
            chk.blockSignals(True)
            chk.setChecked(on)
            chk.blockSignals(False)
        self._refresh_preview()

    def _refresh_preview(self):
        lyr = self._lbl_layer()
        if lyr is None:
            self.tb_preview.setHtml("<i>Select a layer to preview labels.</i>")
            return
        cfgs = self._all_configs()
        samples = []
        for f in lyr.getFeatures(QgsFeatureRequest().setLimit(3)):
            row = {fld.name(): (None if lsc.clean_attr_value(f[fld.name()]) == "" else f[fld.name()])
                   for fld in lyr.fields()}
            samples.append(("Feature #%d" % f.id(), row))
        self.tb_preview.setHtml(
            lsc.preview_html(cfgs, samples, align=self.cb_align.currentData(), line_spacing=self.sp_spacing.value())
        )
        self._auto_apply()

    def _auto_apply(self):
        """Live mode: a user change is shown on the map shortly after (no Apply click)."""
        if self._loading or self.mode != "labels" or not hasattr(self, "chk_live") or not self.chk_live.isChecked():
            return
        self._live_timer.start()

    def _live_apply(self):
        lyr = self._lbl_layer()
        if lyr is None:
            return
        if any(c.get("enabled") for c in self._all_configs()):
            self._apply_labels()
        elif lyr.labelsEnabled() and lyr.customProperty(_PROP, ""):
            self._clear_labels()                   # everything unticked: labels of this tool go off

    def _options(self):
        return {
            "font": self.cb_font.currentFont().family(),
            "spacing": self.sp_spacing.value(),
            "align": self.cb_align.currentData(),
            "place": self.cb_place.currentData(),
            "pos": self.cb_pos.currentData(),
            "halo": self.chk_halo.isChecked(),
            "engine": self.cb_engine.currentData(),
            "overlap": self.cb_overlap.currentData(),
            "priority": self.sp_priority.value(),
            "no_obstacle": self.chk_noobs.isChecked(),
            "fit": self.chk_fit.isChecked(),
            "scale": self.sp_scale.value(),
        }

    def _load_cfg(self, data):
        """Put a saved setup (a preset, or what was applied on the layer) into the dialog."""
        if data.get("font"):
            self.cb_font.setCurrentFont(QFont(data["font"]))
        self.sp_spacing.setValue(float(data.get("spacing", 1.25)))
        self.chk_halo.setChecked(bool(data.get("halo", True)))
        for combo, key in ((self.cb_align, "align"), (self.cb_place, "place"), (self.cb_pos, "pos"), (self.cb_overlap, "overlap"),
                           (self.cb_engine, "engine")):
            if data.get(key) is not None and (combo is not self.cb_engine or self.cb_engine.isEnabled()):
                i = combo.findData(data[key])
                if i >= 0:
                    combo.setCurrentIndex(i)
        self.sp_priority.setValue(int(data.get("priority", 7)))
        self.chk_noobs.setChecked(bool(data.get("no_obstacle", True)))
        self.chk_fit.setChecked(bool(data.get("fit", False)))
        self.sp_scale.setValue(int(data.get("scale", 0)))
        saved = data.get("items", [])
        by_field = {it["field"]: it for it in saved}
        cur = self._all_configs()
        ordered = [it for it in saved if any(c["field"] == it["field"] for c in cur)]
        for c in cur:
            if c["field"] not in by_field:
                c["enabled"] = False
                ordered.append(c)
        for r, cfg in enumerate(ordered):
            if r < self.tbl_attr.rowCount():
                self._populate_attr_row(r, cfg)

    def _setup_pal(self, pal, o, is_line):
        """Settings shared by every label of the layer: placement, collisions, scale range, alignment."""
        pos = o.get("pos_resolved", "over")
        name = "Line" if is_line else ("OverPoint" if pos != "over" else
                                       {"over": "OverPoint", "around": "AroundPoint", "free": "Free"}[o["place"]])
        val = _enum("Qgis.LabelPlacement.%s" % name, "QgsPalLayerSettings.Placement.%s" % name)
        if val is not None:
            try:
                pal.placement = val
            except Exception as _exc:
                logging.getLogger(__name__).debug("%s", _exc)
        if not is_line and pos != "over":
            q = {"above": "Above", "below": "Below", "right": "Right", "left": "Left"}[pos]
            qv = _enum("Qgis.LabelQuadrantPosition.%s" % q, "QgsPalLayerSettings.QuadrantPosition.Quadrant%s" % q)
            if qv is not None:
                try:
                    pal.quadOffset = qv
                except Exception as _exc:
                    logging.getLogger(__name__).debug("%s", _exc)
        try:
            pal.priority = int(o["priority"])
        except Exception as _exc:
            logging.getLogger(__name__).debug("%s", _exc)
        if not is_line:
            make_visible(pal)               # centre of the part you can SEE: zoomed in, the label is still there
            try:
                pal.fitInPolygonOnly = bool(o["fit"])
            except Exception as _exc:
                logging.getLogger(__name__).debug("%s", _exc)
        if o["no_obstacle"]:
            try:
                ob = pal.obstacleSettings()
                ob.setIsObstacle(False)
                pal.setObstacleSettings(ob)
            except Exception:
                try:
                    pal.obstacle = False
                except Exception as _exc:
                    logging.getLogger(__name__).debug("%s", _exc)
        mode = o["overlap"]
        done = False
        handling = {"prevent": "PreventOverlap", "if_required": "AllowOverlapIfRequired",
                    "allow": "AllowOverlapAtNoCost"}[mode]
        hv = _enum("Qgis.LabelOverlapHandling.%s" % handling)
        if hv is not None:
            try:
                ps = pal.placementSettings()
                ps.setOverlapHandling(hv)
                pal.setPlacementSettings(ps)
                done = True
            except Exception as _exc:
                logging.getLogger(__name__).debug("%s", _exc)
        if not done and mode != "prevent":                     # older QGIS: "show all labels"
            try:
                pal.displayAll = True
            except Exception as _exc:
                logging.getLogger(__name__).debug("%s", _exc)
        try:
            if o["scale"] > 0:
                pal.scaleVisibility = True
                pal.minimumScale = float(o["scale"])
                pal.maximumScale = 0.0
            else:
                pal.scaleVisibility = False
        except Exception as _exc:
            logging.getLogger(__name__).debug("%s", _exc)
        a = {"center": ("Center", "MultiCenter"), "left": ("Left", "MultiLeft"), "right": ("Right", "MultiRight")}[o["align"]]
        av = _enum("Qgis.LabelMultiLineAlignment.%s" % a[0], "QgsPalLayerSettings.MultiLineAlign.%s" % a[1])
        if av is not None:
            try:
                pal.multilineAlign = av
            except Exception as _exc:
                logging.getLogger(__name__).debug("%s", _exc)

    @staticmethod
    def _text_format(o, font, size, color, bold, italic):
        fmt = QgsTextFormat()
        fnt = QFont(font)
        fnt.setBold(bold)
        fnt.setItalic(italic)
        fmt.setFont(fnt)
        fmt.setSize(size)
        fmt.setColor(QColor(color))
        try:
            fmt.setLineHeight(float(o["spacing"]))
        except Exception as _exc:
            logging.getLogger(__name__).debug("%s", _exc)
        if o["halo"]:
            buf = QgsTextBufferSettings()
            buf.setEnabled(True)
            buf.setSize(1.0)
            buf.setColor(QColor("#ffffff"))
            fmt.setBuffer(buf)
        return fmt

    def _other_positions(self, lyr):
        """{layer: position} of the OTHER layers that have labels on."""
        out = {}
        for other in _vector_layers():
            if other.id() == lyr.id() or not other.labelsEnabled():
                continue
            try:
                raw = other.customProperty(_PROP, "")
                out[other] = json.loads(raw).get("pos_resolved", "over") if raw else "over"
            except Exception:
                out[other] = "over"
        return out

    def _resolve_position(self, lyr, pos):
        """Auto: alone = centre; with other labelled layers each gets its own place (a centred one moves up)."""
        if pos != "auto":
            return pos
        others = self._other_positions(lyr)
        if not others:
            return "over"
        for ol, op in others.items():
            if op == "over":
                self._move_layer_labels(ol, "above")
        used = {("above" if p == "over" else p) for p in others.values()}
        for cand in ("below", "above", "right", "left"):
            if cand not in used:
                return cand
        return "below"

    def _move_layer_labels(self, lyr, pos):
        """Shift an already-labelled layer to `pos` (single-label layers only) and remember it."""
        try:
            lab = lyr.labeling()
            if not isinstance(lab, QgsVectorLayerSimpleLabeling):
                return
            st = lab.settings()
            q = {"above": "Above", "below": "Below", "right": "Right", "left": "Left"}[pos]
            qv = _enum("Qgis.LabelQuadrantPosition.%s" % q, "QgsPalLayerSettings.QuadrantPosition.Quadrant%s" % q)
            pv = _enum("Qgis.LabelPlacement.OverPoint", "QgsPalLayerSettings.Placement.OverPoint")
            if qv is None:
                return
            if pv is not None:
                st.placement = pv
            st.quadOffset = qv
            lab.setSettings(st)
            raw = lyr.customProperty(_PROP, "")
            cfg = json.loads(raw) if raw else {}
            cfg["pos_resolved"] = pos
            lyr.setCustomProperty(_PROP, json.dumps(cfg))
            lyr.triggerRepaint()
        except Exception as _exc:
            logging.getLogger(__name__).debug("%s", _exc)

    def _apply_labels(self):
        lyr = self._lbl_layer()
        if lyr is None:
            self.lbl_status.setText("No layer selected.")
            return
        cfgs = self._all_configs()
        specs = lsc.build_rule_specs(cfgs, self.sp_spacing.value())
        if not specs:
            self.lbl_status.setText("Enable at least one attribute to label.")
            return
        o = self._options()
        is_line = QgsWkbTypes.geometryType(lyr.wkbType()) == GEOM_LINE
        o["pos_resolved"] = self._resolve_position(lyr, o["pos"])
        use_html = o["engine"] == "html" and hasattr(QgsTextFormat, "setAllowHtmlFormatting")
        if use_html:
            first = specs[0]
            pal = QgsPalLayerSettings()
            pal.fieldName = lsc.html_label_expression(cfgs, o["spacing"])
            pal.isExpression = True
            pal.enabled = True
            fmt = self._text_format(o, first["font"], first["size"], first["color"], first["bold"], first["italic"])
            fmt.setAllowHtmlFormatting(True)
            pal.setFormat(fmt)
            self._setup_pal(pal, o, is_line)
            lyr.setLabeling(QgsVectorLayerSimpleLabeling(pal))
            what = "one label per feature"
        else:
            root_rule = QgsRuleBasedLabeling.Rule(QgsPalLayerSettings())
            for sp in specs:
                pal = QgsPalLayerSettings()
                pal.fieldName = sp["expression"]
                pal.isExpression = True
                pal.enabled = True
                pal.setFormat(self._text_format(o, sp["font"], sp["size"], sp["color"], sp["bold"], sp["italic"]))
                self._setup_pal(pal, o, is_line)
                try:                      # vertical packing so NULL lines leave no blank space
                    props = pal.dataDefinedProperties()
                    props.setProperty(QgsPalLayerSettings.Property.OffsetXY,
                                      QgsProperty.fromExpression("array(0, %s)" % sp["y_offset_expr"]))
                    pal.setDataDefinedProperties(props)
                except Exception as _exc:
                    logging.getLogger(__name__).debug("%s", _exc)
                rule = QgsRuleBasedLabeling.Rule(pal)
                rule.setDescription(sp["description"])
                rule.setFilterExpression(sp["filter"])
                root_rule.appendChild(rule)
            lyr.setLabeling(QgsRuleBasedLabeling(root_rule))
            what = "%d separate line label(s)" % len(specs)
        lyr.setLabelsEnabled(True)
        try:
            cfg = dict(o)
            cfg["items"] = cfgs
            cfg["pos_resolved"] = o["pos_resolved"]
            lyr.setCustomProperty(_PROP, json.dumps(cfg))
            lyr.setCustomProperty(DONE_PROP, "1")
        except Exception as _exc:
            logging.getLogger(__name__).debug("%s", _exc)
        lyr.triggerRepaint()
        self.canvas.refresh()
        self._refresh_layer_captions()
        where = {"over": "centre", "above": "above centre", "below": "below centre",
                 "right": "right of centre", "left": "left of centre"}[o["pos_resolved"]]
        self.lbl_status.setText("Applied %s to \u201c%s\u201d (%s)." % (what, lyr.name(), where))

    def _clear_labels(self):
        lyr = self._lbl_layer()
        if lyr is None:
            return
        lyr.setLabelsEnabled(False)
        lyr.triggerRepaint()
        self._refresh_layer_captions()
        self.lbl_status.setText("Labels turned off for \u201c%s\u201d." % lyr.name())

    # ---- Presets ------------------------------------------------------
    def _presets_dict(self):
        raw = QSettings().value(_KEY % "presets", "{}")
        try:
            return json.loads(raw) if raw else {}
        except Exception:
            return {}

    def _load_presets_combo(self):
        self.cb_preset.blockSignals(True)
        self.cb_preset.clear()
        self.cb_preset.addItem("(none)", "")
        for name in sorted(self._presets_dict()):
            self.cb_preset.addItem(name, name)
        self.cb_preset.blockSignals(False)

    def _save_preset(self):
        name, ok = QInputDialog.getText(self, TITLE, "Preset name:")
        if not ok or not name.strip():
            return
        name = name.strip()
        d = self._presets_dict()
        cfg = self._options()
        cfg["items"] = self._all_configs()
        d[name] = cfg
        QSettings().setValue(_KEY % "presets", json.dumps(d))
        self._load_presets_combo()
        idx = self.cb_preset.findData(name)
        if idx >= 0:
            self.cb_preset.setCurrentIndex(idx)
        self.lbl_status.setText("Saved label preset \u201c%s\u201d." % name)

    def _delete_preset(self):
        name = self.cb_preset.currentData()
        if not name:
            return
        d = self._presets_dict()
        d.pop(name, None)
        QSettings().setValue(_KEY % "presets", json.dumps(d))
        self._load_presets_combo()

    def _on_preset_selected(self, *_):
        name = self.cb_preset.currentData()
        if not name:
            return
        data = self._presets_dict().get(name)
        if not data:
            return
        self._load_cfg(data)
        self._refresh_preview()

    # ==================================================================
    # Tab 2: Attribute Search Logic
    # ==================================================================
    def _on_srch_layer_changed(self, *_):
        layers = self._srch_layers()
        s = QSettings()
        keep = s.value(_KEY % "srch_field", ALL)      # the column the user chose last
        self.cb_srch_field.blockSignals(True)
        self.cb_srch_field.clear()
        self.cb_srch_field.addItem("\u2605 Any attribute", ALL)
        if len(layers) == 1:
            for f in layers[0].fields():
                self.cb_srch_field.addItem(f.name(), f.name())
        i = self.cb_srch_field.findData(keep)
        self.cb_srch_field.setCurrentIndex(i if i >= 0 else 0)
        self.cb_srch_field.blockSignals(False)
        if self.cb_srch_layer.currentData():
            s.setValue(_KEY % "srch_layer", self.cb_srch_layer.currentData())
        self._schedule_search()

    def _mode(self):
        return "equal" if self.rb_equal.isChecked() else "starts" if self.rb_starts.isChecked() else "contains"

    def _save_default_search_mode(self):
        mode = self._mode()
        QSettings().setValue(_KEY % "search_mode", mode)
        self.lbl_status.setText("Default search mode set to: %s." % {
            "equal": "Exact", "starts": "Starts with", "contains": "Contains"}[mode])

    def _layer_table(self, lyr):
        """{field: [(fid, text)]} for the whole layer, read once and again only after the layer changed."""
        ver = self._ver.get(lyr.id(), 0)
        ent = self._tcache.get(lyr.id())
        if ent and ent[0] == ver:
            return ent[1]
        names = [f.name() for f in lyr.fields()]
        cols = {n: [] for n in names}
        req = QgsFeatureRequest().setFlags(QgsFeatureRequest.Flag.NoGeometry)
        for f in lyr.getFeatures(req):
            attrs = f.attributes()
            fid = f.id()
            for i, n in enumerate(names):
                v = lsc.clean_attr_value(attrs[i])
                if v:
                    cols[n].append((fid, v))
        self._tcache[lyr.id()] = (ver, cols)
        return cols

    def _records(self):
        """[(layer_id, fid, field, text)] of the chosen layer(s) and attribute."""
        fld = self.cb_srch_field.currentData()
        out = []
        for lyr in self._srch_layers():
            table = self._layer_table(lyr)
            for name, rows in table.items():
                if fld not in (ALL, None) and name != fld:
                    continue
                out.extend((lyr.id(), fid, name, val) for fid, val in rows)
        return out

    def _schedule_search(self):
        self._search_timer.start()

    def _details(self, hits):
        """{(layer_id, fid): 'name: value | ...'} for the rows shown - the layer's label fields come first."""
        out = {}
        by_layer = {}
        for lid, fid, fld, _v in hits:
            by_layer.setdefault(lid, {})[fid] = fld
        for lid, fids in by_layer.items():
            lyr = QgsProject.instance().mapLayer(lid)
            if lyr is None:
                continue
            items = layer_label_items(lyr)
            names = [f.name() for f in lyr.fields()]
            req = QgsFeatureRequest().setFilterFids(list(fids)).setFlags(QgsFeatureRequest.Flag.NoGeometry)
            for f in lyr.getFeatures(req):
                row = dict(zip(names, f.attributes()))
                out[(lid, f.id())] = lsc.summary_text(row, items, skip_field=fids.get(f.id()))
        return out

    def _run_search(self):
        q = self.ed_search.text().strip()
        self._busy = True
        try:
            self.lst_suggest.clear()
            self.tbl_results.setRowCount(0)
            self._hits = []
            if not q or not self._srch_layers():
                self.lbl_count.setText("Type a value to search.")
                return
            mode = self._mode()
            with busy_cursor():
                hits = lsc.search_records(self._records(), q, mode)
            self._hits = hits
            seen = set()
            for _lid, _fid, fld, val in hits:
                if val in seen:
                    continue
                seen.add(val)
                it = QListWidgetItem()
                it.setData(Qt.ItemDataRole.UserRole, val)
                self.lst_suggest.addItem(it)
                lb = QLabel(lsc.highlight_words_html(val, q))
                lb.setTextFormat(Qt.TextFormat.RichText)
                lb.setMargin(2)
                self.lst_suggest.setItemWidget(it, lb)
                it.setSizeHint(lb.sizeHint())
                if len(seen) >= 40:
                    break
            shown = hits[:MAX_ROWS]
            n_layers = len({h[0] for h in hits})
            msg = "<b>%d</b> matching record(s)" % len(hits)
            if n_layers > 1:
                msg += " in %d layers" % n_layers
            if len(hits) > len(shown):
                msg += " \u2013 the best %d are listed (type more to narrow)" % len(shown)
            self.lbl_count.setText(msg + ".")
            multi_layer = len(self._srch_layers()) > 1
            any_field = self.cb_srch_field.currentData() == ALL
            self.tbl_results.setColumnHidden(0, not multi_layer)
            self.tbl_results.setColumnHidden(2, not any_field)
            details = self._details(shown)
            self.tbl_results.setRowCount(len(shown))
            proj = QgsProject.instance()
            for r, (lid, fid, fld, val) in enumerate(shown):
                lyr = proj.mapLayer(lid)
                it_l = QTableWidgetItem(lyr.name() if lyr is not None else "")
                it_id = QTableWidgetItem(str(fid))
                it_id.setData(Qt.ItemDataRole.UserRole, (lid, fid))
                self.tbl_results.setItem(r, 0, it_l)
                self.tbl_results.setItem(r, 1, it_id)
                self.tbl_results.setItem(r, 2, QTableWidgetItem(fld))
                self.tbl_results.setItem(r, 3, QTableWidgetItem(val))
                self.tbl_results.setItem(r, 4, QTableWidgetItem(details.get((lid, fid), "")))
            if shown:
                self.tbl_results.selectRow(0)
        except Exception:
            QgsMessageLog.logMessage(traceback.format_exc(), TITLE)
            self.lbl_count.setText("Search failed - see the QGIS log (Bhoomi Mitra tab).")
        finally:
            self._busy = False

    def _on_suggestion_clicked(self, item):
        val = item.data(Qt.ItemDataRole.UserRole)
        if val:
            self.ed_search.blockSignals(True)
            self.ed_search.setText(val)
            self.ed_search.blockSignals(False)
            self._run_search()
            self._zoom_flash_selected()

    def _clear_search(self):
        self.ed_search.clear()
        self.lst_suggest.clear()
        self.tbl_results.setRowCount(0)
        self._hits = []
        self.lbl_count.setText("Type a value to search.")
        self._clear_flash()

    def _row_changed(self, row, _c, _pr, _pc):
        """Selecting a row (arrow keys or click) zooms and flashes when 'while I browse' is on."""
        if self._busy or row < 0 or not self.chk_auto.isChecked():
            return
        try:                                    # Ctrl / Shift = picking several rows: do not zoom on each click
            from qgis.PyQt.QtWidgets import QApplication
            mods = QApplication.keyboardModifiers()
            if mods & (Qt.KeyboardModifier.ControlModifier | Qt.KeyboardModifier.ShiftModifier):
                return
        except Exception as _exc:
            logging.getLogger(__name__).debug("%s", _exc)
        self._act_selected(zoom=True, flash=True)

    def _current(self):
        """(layer, fid) of the chosen result row."""
        r = self.tbl_results.currentRow()
        it = self.tbl_results.item(r, 1) if r >= 0 else None
        if it is None:
            return None, None
        lid, fid = it.data(Qt.ItemDataRole.UserRole)
        return QgsProject.instance().mapLayer(lid), fid

    def _zoom_flash_selected(self):
        self._act_selected(zoom=True, flash=True)

    def _to_canvas(self, lyr, geom):
        g = QgsGeometry(geom)
        g.transform(QgsCoordinateTransform(lyr.crs(), self.canvas.mapSettings().destinationCrs(), QgsProject.instance()))
        return g

    def _zoom_rect(self, rect, margin):
        if rect is None or rect.isNull():
            return
        if rect.width() <= 0 and rect.height() <= 0:                 # a single point
            self.canvas.setCenter(rect.center())
            self.canvas.zoomScale(1000)
        else:
            rect.grow(max(rect.width(), rect.height()) * margin)
            self.canvas.setExtent(rect)
        self.canvas.refresh()

    def _act_selected(self, zoom=True, flash=True):
        lyr, fid = self._current()
        if lyr is None or fid is None:
            return
        f = lyr.getFeature(fid)
        if not f.hasGeometry():
            self.lbl_status.setText("This record has no geometry to show.")
            return
        g = self._to_canvas(lyr, f.geometry())
        if zoom:
            self._zoom_rect(g.boundingBox(), 0.35)
        if flash:
            self._show_flash(g, lyr)

    def _match_fids(self):
        """{layer_id: [fid, ...]} of all matches (not only the rows listed)."""
        out = {}
        for lid, fid, _f, _v in self._hits:
            lst = out.setdefault(lid, [])
            if not lst or lst[-1] != fid:
                lst.append(fid)
        return {k: list(dict.fromkeys(v)) for k, v in out.items()}

    def _zoom_all_matches(self):
        groups = self._match_fids()
        if not groups:
            return
        bbox = None
        proj = QgsProject.instance()
        for lid, fids in groups.items():
            lyr = proj.mapLayer(lid)
            if lyr is None:
                continue
            xf = QgsCoordinateTransform(lyr.crs(), self.canvas.mapSettings().destinationCrs(), proj)
            for f in lyr.getFeatures(QgsFeatureRequest().setFilterFids(fids)):
                if not f.hasGeometry():
                    continue
                g = QgsGeometry(f.geometry())
                g.transform(xf)
                b = g.boundingBox()
                if bbox is None:
                    bbox = b
                else:
                    bbox.combineExtentWith(b)
        self._zoom_rect(bbox, 0.15)

    def _select_matches(self):
        groups = self._match_fids()
        if not groups:
            self.lbl_status.setText("Nothing to select.")
            return
        proj = QgsProject.instance()
        total = 0
        for lid, fids in groups.items():
            lyr = proj.mapLayer(lid)
            if lyr is not None:
                lyr.selectByIds(fids)
                total += len(fids)
        self.lbl_status.setText("Selected %d feature(s) in %d layer(s)." % (total, len(groups)))

    def _open_table(self):
        lyr, _fid = self._current()
        if lyr is None:
            return
        fids = self._match_fids().get(lyr.id(), [])
        if not fids:
            return
        try:
            self.iface.showAttributeTable(lyr, "$id IN (%s)" % ",".join(str(i) for i in fids))
        except Exception:
            lyr.selectByIds(fids)
            self.iface.showAttributeTable(lyr)

    def _flash_selected_rows(self):
        """Flash only (no zoom): every selected row of the list, or the current row when none is selected."""
        pairs = []
        sm = self.tbl_results.selectionModel()
        rows = sorted({ix.row() for ix in sm.selectedRows()}) if sm is not None else []
        if not rows and self.tbl_results.currentRow() >= 0:
            rows = [self.tbl_results.currentRow()]
        for r in rows:
            it = self.tbl_results.item(r, 1)
            if it is not None:
                pairs.append(it.data(Qt.ItemDataRole.UserRole))
        groups = {}
        for lid, fid in pairs:
            groups.setdefault(lid, []).append(fid)
        self._flash_groups(groups)

    def _flash_all_matches(self):
        """Flash only (no zoom): every matching feature (not only the rows listed) at once."""
        self._flash_groups(self._match_fids())

    def _flash_groups(self, groups):
        if not groups:
            self.lbl_status.setText("Nothing to flash - search first and select rows.")
            return
        proj = QgsProject.instance()
        out, n = [], 0
        for lid, fids in groups.items():
            lyr = proj.mapLayer(lid)
            if lyr is None:
                continue
            xf = QgsCoordinateTransform(lyr.crs(), self.canvas.mapSettings().destinationCrs(), proj)
            geoms = []
            for f in lyr.getFeatures(QgsFeatureRequest().setFilterFids(list(dict.fromkeys(fids)))):
                if not f.hasGeometry():
                    continue
                g = QgsGeometry(f.geometry())
                g.transform(xf)
                geoms.append(g)
            if geoms:
                n += len(geoms)
                out.append((lyr, geoms))
        if not out:
            self.lbl_status.setText("The chosen records have no geometry to show.")
            return
        self._show_flash_many(out)
        self.lbl_status.setText("Flashing %d feature(s) - the map is not moved." % n)

    def _show_flash(self, geom_canvas, lyr):
        self._show_flash_many([(lyr, [geom_canvas])])

    def _show_flash_many(self, items):
        """items = [(layer, [geometries in canvas CRS])]; one rubber band per layer, all shown together."""
        self._clear_flash()
        total = 0
        for lyr, geoms in items:
            gtype = QgsWkbTypes.geometryType(lyr.wkbType())
            band = TrackedBand(self.canvas, gtype)
            band.reset(gtype)
            band.setColor(QColor("#ff1744"))
            band.setWidth(4)
            if gtype == GEOM_POLYGON:
                fill = QColor("#ffea00")
                fill.setAlpha(90)
                band.setFillColor(fill)
            geom = geoms[0] if len(geoms) == 1 else QgsGeometry.collectGeometry(geoms)
            band.setToGeometry(geom, None)
            band.show()
            self._flash_bands.append(band)
            total += len(geoms)
        self._flash_timer.start(2200 if total <= 1 else 4000)

    def _remove_bands(self):
        for band in self._flash_bands:
            try:
                band.reset(GEOM_POLYGON)
                band.hide()
                sc = band.scene() or self.canvas.scene()
                if sc is not None:
                    sc.removeItem(band)
            except Exception as _exc:
                logging.getLogger(__name__).debug("%s", _exc)
        self._flash_bands = []

    def _clear_flash(self):
        self._remove_bands()

    def showEvent(self, ev):
        super().showEvent(ev)
        if self.mode == "search":
            QTimer.singleShot(0, self.focus_search)

    def focus_search(self):
        """Search window: the cursor waits in the search box (text selected), so typing starts at once."""
        try:
            if self.mode == "search" and self.isVisible():
                self.activateWindow()
                self.ed_search.setFocus()
                self.ed_search.selectAll()
        except RuntimeError as _exc:
            logging.getLogger(__name__).debug("%s", _exc)

    def done(self, r):
        self._flash_timer.stop()
        self._live_timer.stop()
        self._search_timer.stop()
        for sig, slot in self._conns:
            try:
                sig.disconnect(slot)
            except Exception as _exc:
                logging.getLogger(__name__).debug("%s", _exc)
        self._conns = []
        self._remove_bands()
        super().done(r)
