# -*- coding: utf-8 -*-
"""LPM numbering - three ways to give every polygon its LPM number.

  1  Auto      north-west (top-left) corner first, then on to the south-east (bottom-right) corner
  2  Manual    click polygon 1, click polygon 2 ... the next free number is given at every click
  3  Follow a table   survey / chalta number by survey number: the polygons of survey 1 first (say 1-4), then those of
                      survey 2 (5-...), in the order of this layer's table or of another table / layer

Rules: numbers are whole numbers, never repeat and never leave a gap.  Every change is ONE edit command of the layer
(Ctrl+Z, or the Undo / Redo buttons of this window), so nothing is final until the layer edits are saved.
"""
import logging
from qgis.PyQt.QtCore import QPointF, QRectF, QSettings, QSize, Qt, QTimer, pyqtSignal
from qgis.PyQt.QtGui import QColor, QCursor, QFont, QFontMetrics, QPen
from qgis.PyQt.QtWidgets import (QAbstractItemView, QComboBox, QDialog, QFrame, QGroupBox, QHBoxLayout,
                                 QHeaderView, QLabel, QMessageBox, QPushButton, QScrollArea, QSpinBox, QTableWidget,
                                 QTableWidgetItem, QTabWidget, QVBoxLayout, QWidget)
from qgis.PyQt.QtXml import QDomDocument
from qgis.core import (NULL, Qgis, QgsCoordinateTransform, QgsExpression, QgsFeatureRenderer, QgsFeatureRequest, QgsField, QgsFillSymbol,
                       QgsGeometry, QgsPointXY, QgsProject, QgsReadWriteContext, QgsRectangle,
                       QgsRuleBasedRenderer, QgsSingleSymbolRenderer, QgsSymbol, QgsVectorLayer)
from qgis.gui import QgsColorButton, QgsMapCanvasItem, QgsMapTool

from . import lpm_calc as lc
from . import lpm_icons as li
from .edit_session import CRITICAL, EditSession, INFO, SUCCESS, WARNING
from .safety import guard_method, guard_tool
from .splitter_core import GEOM_POLYGON, _writable_field_indexes
from .ui_kit import fit_dialog, info_label, primary, toggle_button, exclusive

TITLE = "Bhoomi Mitra – LPM numbering"
UNDO_PREFIX = "Bhoomi Mitra – LPM numbering"
PREVIEW_ROWS = 2000
STYLE_ON = "bhoomi_mitra/lpm_status_style"          # layer property: our two-colour renderer is on
STYLE_ORIG = "bhoomi_mitra/lpm_orig_renderer"       # layer property: the user's own renderer (XML), to restore it
_SET = "BhoomiMitra/lpm/%s"
DEFAULT_GIVEN = (67, 160, 71, 110)                  # green, see-through: "has an LPM"
DEFAULT_EMPTY = (229, 57, 53, 110)                  # red, see-through: "still empty"
DIRECTIONS = (("rows", "Row by row  (left → right, then the next row down)"),
              ("cols", "Column by column  (top → bottom, then the next column right)"),
              ("diag", "Diagonal sweep  (NW corner → SE corner)"))


def _no_geometry():
    try:
        return QgsFeatureRequest.NoGeometry
    except AttributeError:
        return Qgis.FeatureRequestFlag.NoGeometry


def _empty(v):
    try:
        if v is None or v == NULL:
            return True
    except Exception as _exc:
        logging.getLogger(__name__).debug("%s", _exc)
    return str(v).strip() == ""


def _converter(field):
    tn = (field.typeName() or "").lower()
    if any(k in tn for k in ("real", "double", "float", "numeric", "decimal")):
        return float
    if "int" in tn or "serial" in tn:
        return int
    return str


@guard_tool
class LiveNumberItem(QgsMapCanvasItem):
    """The LPM number drawn on the map, on its polygon, the moment it is given (manual numbering)."""

    def __init__(self, canvas, pt, text):
        super().__init__(canvas)
        self._pt = pt
        self._text = text
        self._font = QFont()
        self._font.setBold(True)
        self._font.setPointSize(11)
        self.setZValue(1000)
        self.updatePosition()

    def set_text(self, text):
        self._text = text
        self.update()

    def updatePosition(self):
        self.setPos(self.toCanvasCoordinates(self._pt))
        self.update()

    def _box(self):
        w = QFontMetrics(self._font).horizontalAdvance(self._text) + 14
        return QRectF(-w / 2.0, -12, w, 24)

    def boundingRect(self):
        return self._box().adjusted(-2, -2, 2, 2)

    def paint(self, painter, option=None, widget=None):
        painter.setRenderHint(painter.RenderHint.Antialiasing, True)
        box = self._box()
        painter.setPen(QPen(QColor("#b71c1c"), 2))
        painter.setBrush(QColor(255, 255, 255, 235))
        painter.drawRoundedRect(box, 6, 6)
        painter.setFont(self._font)
        painter.setPen(QColor("#b71c1c"))
        painter.drawText(box, int(Qt.AlignmentFlag.AlignCenter), self._text)


class LpmClickTool(QgsMapTool):
    """Manual numbering: every left click on a polygon hands it to the dialog.  Right click / Esc = finish,
    Backspace = undo the last number."""
    leave = pyqtSignal()

    def __init__(self, canvas, dialog):
        super().__init__(canvas)
        self.dlg = dialog
        self.setCursor(QCursor(Qt.CursorShape.CrossCursor))

    def canvasReleaseEvent(self, e):
        if e.button() == Qt.MouseButton.RightButton:
            self.leave.emit()
            return
        if e.button() != Qt.MouseButton.LeftButton:
            return
        lyr = self.dlg.layer
        mp = e.mapPoint()
        pt = self.toLayerCoordinates(lyr, mp)
        tol_map = self.canvas().mapUnitsPerPixel() * 5
        tol = pt.distance(self.toLayerCoordinates(lyr, QgsPointXY(mp.x() + tol_map, mp.y())))
        self.dlg.manual_click(pt, tol)

    def keyPressEvent(self, e):
        if e.key() == Qt.Key.Key_Escape:
            self.leave.emit()
            e.accept()
        elif e.key() == Qt.Key.Key_Backspace:
            self.dlg.do_undo()
            e.accept()
        else:
            super().keyPressEvent(e)


class LpmDialog(QDialog):
    def __init__(self, iface, layer, parent=None):
        super().__init__(parent)
        self.iface, self.layer = iface, layer
        self.canvas = iface.mapCanvas()
        self.setModal(False)
        self.setWindowTitle(TITLE)
        self._tool = None
        self._plan = None
        self._groups = []
        self._sidx = None
        self._cache, self._cache_idx, self._dirty = None, None, True
        self._live = {}                                 # manual numbering: {fid: number item on the map}
        self._live_order = []
        self._build()
        self._load_fields()
        self._load_layers()
        self._auto_defaults()
        self._refresh_undo()
        self._watch_layer()
        self._timer = QTimer(self)                      # keeps Undo / Redo and "next number" up to date
        self._timer.timeout.connect(self._tick)
        self._timer.start(800)
        fit_dialog(self, 560, 700)
        self.setMinimumSize(360, 300)

    # ------------------------------------------------------------------ layout ---------------------------------
    def _build(self):
        # everything sits in a scroll area, so the window can be made small (scroll bars appear instead of clipping)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        sa = QScrollArea()
        sa.setWidgetResizable(True)
        sa.setFrameShape(QFrame.Shape.NoFrame)
        content = QWidget()
        sa.setWidget(content)
        outer.addWidget(sa)
        root = QVBoxLayout(content)
        root.setContentsMargins(8, 6, 8, 6)
        root.setSpacing(4)
        root.addWidget(info_label(
            "Gives every polygon of <b>%s</b> its <b>LPM number</b>: whole numbers that <b>never repeat</b> and "
            "<b>never skip</b>. Pick how, check the preview, press Apply. Everything is undoable." % self.layer.name()))

        g = QGroupBox("①  Where to write the numbers")
        gl = QHBoxLayout(g)
        gl.addWidget(QLabel("LPM field:"))
        self.cb_field = QComboBox()
        self.cb_field.setMinimumWidth(140)
        gl.addWidget(self.cb_field, 1)
        self.btn_newfield = QPushButton("New field LPM_NO")
        self.btn_newfield.setToolTip("Add a whole-number field called LPM_NO to this layer")
        self.btn_newfield.clicked.connect(self._new_field)
        gl.addWidget(self.btn_newfield)
        root.addWidget(g)

        g = QGroupBox("②  Which polygons?  From which number?")
        gv = QVBoxLayout(g)
        r = QHBoxLayout()
        self.btn_all = toggle_button("All polygons", "Number every polygon again (existing numbers are replaced)", checked=True)
        self.btn_empty = toggle_button("Only empty ones",
                                       "Leave the numbered polygons alone and number only the empty ones")
        self.btn_sel = toggle_button("Only the selected", "Number only the polygons selected on the map")
        exclusive(self.btn_all, self.btn_empty, self.btn_sel)
        for b_ in (self.btn_all, self.btn_empty, self.btn_sel):
            r.addWidget(b_)
        gv.addLayout(r)
        r = QHBoxLayout()
        self.btn_start_at = toggle_button("Start at number", "Begin with the number you type", checked=True)
        self.btn_continue = toggle_button("Continue after last",
                                          "Begin with the next number after the highest one already given to the "
                                          "polygons that are NOT being numbered now (e.g. 52 done: start with 53)")
        exclusive(self.btn_start_at, self.btn_continue)
        self.sp_start = QSpinBox()
        self.sp_start.setRange(0, 9999999)
        self.sp_start.setValue(1)
        r.addWidget(self.btn_start_at)
        r.addWidget(self.sp_start)
        r.addWidget(self.btn_continue, 1)
        gv.addLayout(r)
        self.lb_last = info_label("")
        gv.addWidget(self.lb_last)
        root.addWidget(g)

        r = QHBoxLayout()
        r.addWidget(QLabel("<b>③  Direction:</b>"))
        self.cb_dir = QComboBox()
        for k, t in DIRECTIONS:
            self.cb_dir.addItem(t, k)
        r.addWidget(self.cb_dir, 1)
        root.addLayout(r)

        self.tabs = QTabWidget()
        # --- 1 auto
        w = QWidget()
        v = QVBoxLayout(w)
        v.addWidget(info_label(
            "<b>1  Auto.</b> Starts at the <b>north-west (top-left)</b> polygon and moves toward the "
            "<b>south-east (bottom-right)</b>, using the direction above. Press <b>Preview</b> to see the order, "
            "then <b>Apply</b>."))
        v.addStretch(1)
        self.tabs.addTab(w, "1  Auto")
        # --- 2 manual
        w = QWidget()
        v = QVBoxLayout(w)
        v.addWidget(info_label(
            "<b>2  Manual.</b> Press <b>Start clicking</b>, then click polygon 1, polygon 2 ... Each click gives the "
            "next free number (a gap is always filled first). A polygon that already has a number is left alone. "
            "<b>Backspace</b> / Undo takes the last number back. Right-click or Esc stops."))
        self.btn_manual = toggle_button("Start clicking", "Click the polygons on the map one after another")
        self.btn_manual.setMinimumHeight(30)
        self.btn_manual.toggled.connect(self._manual_toggled)
        v.addWidget(self.btn_manual)
        self.lb_next = info_label("")
        v.addWidget(self.lb_next)
        v.addStretch(1)
        self.tabs.addTab(w, "2  Manual")
        # --- 3 follow a table
        w = QWidget()
        v = QVBoxLayout(w)
        v.addWidget(info_label(
            "<b>3  Follow a table.</b> Polygons are numbered survey number by survey number: all polygons of the "
            "1st survey first (say 1-4), then those of the 2nd (5-…) and so on. Inside a survey the direction above "
            "is used."))
        r = QHBoxLayout()
        r.addWidget(QLabel("Survey / chalta no. in THIS layer:"))
        self.cb_key = QComboBox()
        r.addWidget(self.cb_key, 1)
        v.addLayout(r)
        self.btn_src_same = toggle_button("Order of this layer's table", "Survey numbers in natural order, or as they appear in this table", checked=True)
        self.btn_src_other = toggle_button("Order of another table / layer", "Follow the order of the survey numbers of another table or layer")
        exclusive(self.btn_src_same, self.btn_src_other)
        r = QHBoxLayout()
        r.addWidget(self.btn_src_same)
        r.addWidget(self.btn_src_other)
        v.addLayout(r)
        r = QHBoxLayout()
        r.addWidget(QLabel("Table / layer:"))
        self.cb_src = QComboBox()
        r.addWidget(self.cb_src, 1)
        r.addWidget(QLabel("its survey / chalta field:"))
        self.cb_srcfield = QComboBox()
        r.addWidget(self.cb_srcfield, 1)
        v.addLayout(r)
        r = QHBoxLayout()
        r.addWidget(QLabel("Survey numbers go in:"))
        self.cb_order = QComboBox()
        self.cb_order.addItem("Natural order  (1, 2, 2/A, 10 ...)", "natural")
        self.cb_order.addItem("The order the table lists them (by feature id)", "table")
        r.addWidget(self.cb_order, 1)
        v.addLayout(r)
        v.addStretch(1)
        self.tabs.addTab(w, "3  Follow a table")
        root.addWidget(QLabel("<b>④  How to number?  Pick one picture:</b>"))
        root.addWidget(self.tabs)
        self.tabs.setIconSize(QSize(36, 36))
        for i, kind in enumerate(("auto", "manual", "table")):
            self.tabs.setTabIcon(i, li.icon(kind))
            pic = QLabel()
            pix = li.picture(kind)
            pix.setDevicePixelRatio(2.0)
            pic.setPixmap(pix)
            pic.setAlignment(Qt.AlignmentFlag.AlignCenter)
            pic.setStyleSheet("QLabel { background: white; border: 1px solid #b0bec5; border-radius: 6px; }")
            self.tabs.widget(i).layout().insertWidget(0, pic)

        r = QHBoxLayout()
        self.btn_preview = QPushButton("Preview")
        self.btn_apply = primary(QPushButton("Apply numbering"))
        self.btn_undo = QPushButton("↶ Undo")
        self.btn_redo = QPushButton("Redo ↷")
        for b in (self.btn_preview, self.btn_apply, self.btn_undo, self.btn_redo):
            b.setAutoDefault(False)
            r.addWidget(b)
        root.addLayout(r)

        self.lb_sum = info_label("")
        root.addWidget(self.lb_sum)
        self.tbl = QTableWidget(0, 4)
        self.tbl.setHorizontalHeaderLabels(["LPM no.", "Survey / key", "Now in layer", "Feature id"])
        self.tbl.verticalHeader().setVisible(False)
        self.tbl.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.tbl.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.tbl.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        self.tbl.horizontalHeader().setStretchLastSection(True)
        self.tbl.itemSelectionChanged.connect(self._row_clicked)
        self.tbl.setMinimumHeight(80)
        root.addWidget(self.tbl, 1)

        r = QHBoxLayout()
        self.btn_check = QPushButton("Check numbers")
        self.btn_check.setToolTip("Look for repeated numbers, gaps and empty polygons in the LPM field")
        self.btn_close = QPushButton("Close gaps")
        self.btn_close.setToolTip("Renumber the existing numbers so they are continuous and without repeats (same order)")
        for b in (self.btn_check, self.btn_close):
            b.setAutoDefault(False)
            r.addWidget(b)
        r.addStretch(1)
        root.addLayout(r)
        self.lb_check = info_label("")
        root.addWidget(self.lb_check)

        g = QGroupBox("Colours - see at a glance which polygons still need a number")
        gc = QVBoxLayout(g)
        r = QHBoxLayout()
        self.btn_colour = toggle_button("Colour the polygons", "Fill the polygons with the two colours below. They "
                                        "change by themselves as numbers are given. Switch off to get your own colours back.")
        r.addWidget(self.btn_colour)
        r.addWidget(QLabel("Has an LPM:"))
        self.col_given = self._color_button("given", DEFAULT_GIVEN)
        r.addWidget(self.col_given)
        r.addWidget(QLabel("Still empty:"))
        self.col_empty = self._color_button("empty", DEFAULT_EMPTY)
        r.addWidget(self.col_empty)
        gc.addLayout(r)
        self.lb_colour = info_label("")
        gc.addWidget(self.lb_colour)
        root.addWidget(g)

        self.cb_dir.setIconSize(QSize(40, 40))
        for i in range(self.cb_dir.count()):
            self.cb_dir.setItemIcon(i, li.icon(self.cb_dir.itemData(i)))
        for btn, name in ((self.btn_all, "all"), (self.btn_empty, "empty"), (self.btn_sel, "sel"),
                          (self.btn_start_at, "start"), (self.btn_continue, "continue"),
                          (self.btn_manual, "manual"), (self.btn_preview, "preview"), (self.btn_apply, "apply"),
                          (self.btn_check, "check"), (self.btn_close, "gaps")):
            btn.setIcon(li.icon(name))
            btn.setIconSize(QSize(34, 34))
            btn.setMinimumHeight(44)

        self.btn_preview.clicked.connect(self._on_preview)
        self.btn_apply.clicked.connect(self._on_apply)
        self.btn_undo.clicked.connect(lambda *_: self.do_undo())
        self.btn_redo.clicked.connect(lambda *_: self.do_redo())
        self.btn_check.clicked.connect(lambda *_: self._on_check())
        self.btn_close.clicked.connect(lambda *_: self._on_close_gaps())
        self.tabs.currentChanged.connect(self._tab_changed)
        self.btn_colour.setChecked(self.layer.customProperty(STYLE_ON, "") == "1")
        self.btn_colour.toggled.connect(self._colour_toggled)
        for cb in (self.col_given, self.col_empty):
            try:
                cb.colorChanged.connect(self._colours_changed)
            except Exception as _exc:
                logging.getLogger(__name__).debug("%s", _exc)
        self.cb_field.currentIndexChanged.connect(lambda *_: (self._invalidate(), self._colours_changed()))
        self.cb_src.currentIndexChanged.connect(lambda *_: self._load_src_fields())
        self.btn_src_other.toggled.connect(lambda *_: self._src_enable())
        for b_ in (self.btn_all, self.btn_empty, self.btn_sel, self.btn_start_at, self.btn_continue):
            b_.toggled.connect(lambda *_: self._start_changed())
        self.sp_start.valueChanged.connect(lambda *_: self._invalidate())
        self._tab_changed()
        self._src_enable()
        try:
            self.canvas.mapToolSet.connect(self._on_tool_set)
        except Exception as _exc:
            logging.getLogger(__name__).debug("%s", _exc)

    @guard_method
    def _on_tool_set(self, new, _old=None):
        """The user picked another map tool: the Start clicking button must not stay pressed."""
        if self.btn_manual.isChecked() and (self._tool is None or new is not self._tool):
            self.btn_manual.blockSignals(True)
            self.btn_manual.setChecked(False)
            self.btn_manual.blockSignals(False)
            self.btn_manual.setText("Start clicking")
            self._tool = None

    # ------------------------------------------------------------------ small helpers --------------------------
    def _msg(self, text, level=INFO, duration=6):
        self.iface.messageBar().pushMessage(TITLE, text, level=level, duration=duration)

    def _alive(self):
        try:
            self.layer.id()
            return True
        except RuntimeError:
            return False

    def _field_index(self):
        d = self.cb_field.currentData()
        return int(d) if d is not None else -1

    def _selected_only(self):
        return self.btn_sel.isChecked()

    def _empty_only(self):
        return self.btn_empty.isChecked()

    def _lower(self):
        """Smallest number manual clicking may give: the typed start, or 1 when continuing (gaps fill first)."""
        return self.sp_start.value() if self.btn_start_at.isChecked() else 1

    @guard_method
    def _start_changed(self, *_):
        self.sp_start.setEnabled(self.btn_start_at.isChecked())
        self._invalidate()

    def _stats(self):
        """(polygons with a number, polygons without, highest number)"""
        idx = self._field_index()
        if idx < 0 or not self._alive():
            return 0, 0, None
        have, empty, top = 0, 0, None
        for v in self._values(idx, fresh=False).values():
            n = lc.to_int(v) if not _empty(v) else None
            if _empty(v):
                empty += 1
            else:
                have += 1
                if n is not None and (top is None or n > top):
                    top = n
        return have, empty, top

    def _update_last(self):
        have, empty, top = self._stats()
        if self._field_index() < 0:
            self.lb_last.setText("")
        elif top is None:
            self.lb_last.setText("No numbers in this field yet - the first number will be %d." % self.sp_start.value())
        else:
            self.lb_last.setText("Highest number now: <b>%d</b> &nbsp;·&nbsp; %d polygon%s numbered, %d without a "
                                 "number &nbsp;→ continuing starts at <b>%d</b>"
                                 % (top, have, "" if have == 1 else "s", empty, top + 1))

    def _auto_defaults(self):
        """A layer that is already partly numbered opens on 'only empty polygons, continue after the last number'."""
        if self._style_on():
            self.lb_colour.setText("Colours are on: numbered and empty polygons are filled differently.")
        have, _empty_n, top = self._stats()
        if have and top is not None:
            self.btn_empty.setChecked(True)
            self.btn_continue.setChecked(True)
        self._start_changed()

    def _invalidate(self, *_):
        self._plan = None
        self.tbl.setRowCount(0)
        self.lb_sum.setText("")
        self._update_last()
        self._update_next()

    def _load_fields(self):
        self.cb_field.blockSignals(True)
        self.cb_field.clear()
        self.cb_key.clear()
        writable = set(_writable_field_indexes(self.layer))
        pick = -1
        for i, f in enumerate(self.layer.fields()):
            self.cb_key.addItem(f.name(), i)
            if i in writable:
                self.cb_field.addItem(f.name(), i)
                if pick < 0 and "lpm" in f.name().lower():
                    pick = self.cb_field.count() - 1
        if pick >= 0:
            self.cb_field.setCurrentIndex(pick)
        for n in range(self.cb_key.count()):               # the survey / chalta field, when its name tells
            t = self.cb_key.itemText(n).lower()
            if any(k in t for k in ("survey", "chalta", "sy", "sno", "khata")):
                self.cb_key.setCurrentIndex(n)
                break
        self.cb_field.blockSignals(False)
        self.btn_newfield.setVisible(self.cb_field.count() == 0 or pick < 0)

    def _load_layers(self):
        self.cb_src.blockSignals(True)
        self.cb_src.clear()
        for lyr in QgsProject.instance().mapLayers().values():
            if isinstance(lyr, QgsVectorLayer):
                self.cb_src.addItem(lyr.name() + ("   (this layer)" if lyr.id() == self.layer.id() else ""), lyr.id())
        self.cb_src.blockSignals(False)
        self._load_src_fields()

    def _src_layer(self):
        lid = self.cb_src.currentData()
        lyr = QgsProject.instance().mapLayer(lid) if lid else None
        return lyr if isinstance(lyr, QgsVectorLayer) else None

    def _load_src_fields(self):
        self.cb_srcfield.clear()
        lyr = self._src_layer()
        if lyr is None:
            return
        for f in lyr.fields():
            self.cb_srcfield.addItem(f.name())
        for n in range(self.cb_srcfield.count()):
            t = self.cb_srcfield.itemText(n).lower()
            if any(k in t for k in ("survey", "chalta", "sy", "sno", "khata")):
                self.cb_srcfield.setCurrentIndex(n)
                break

    def _src_enable(self):
        other = self.btn_src_other.isChecked()
        self.cb_src.setEnabled(other)
        self.cb_srcfield.setEnabled(other)
        self._invalidate()

    def _tab_changed(self, *_):
        t = self.tabs.currentIndex()
        self.btn_apply.setEnabled(t != 1)
        self.btn_preview.setEnabled(t != 1)
        self.cb_dir.setEnabled(t != 1)
        if t != 1 and self.btn_manual.isChecked():
            self.btn_manual.setChecked(False)
        self._invalidate()

    # ------------------------------------------------------------------ the polygons ---------------------------
    def _items(self, feats):
        items, skipped = [], 0
        for f in feats:
            g = f.geometry()
            if g is None or g.isNull() or g.isEmpty():
                skipped += 1
                continue
            try:
                c = g.centroid().asPoint()
            except Exception:
                c = g.boundingBox().center()
            bb = g.boundingBox()
            items.append((f.id(), c.x(), c.y(), bb.width(), bb.height(), f))
        return items, skipped

    def _scope_feats(self, idx):
        if self._selected_only():
            return list(self.layer.selectedFeatures())
        if self._empty_only():
            return [f for f in self.layer.getFeatures() if _empty(f.attribute(idx))]
        return list(self.layer.getFeatures())

    def _values(self, idx, fresh=True):
        """{fid: raw value} of the LPM field for the whole layer (no geometry read).
        fresh=False may return a copy read a moment ago - ONLY for what the window displays, never for writing."""
        if not fresh and not self._dirty and self._cache_idx == idx and self._cache is not None:
            return self._cache
        req = QgsFeatureRequest().setFlags(_no_geometry())
        try:
            req.setSubsetOfAttributes([idx])
        except Exception as _exc:
            logging.getLogger(__name__).debug("%s", _exc)
        vals = {f.id(): f.attribute(idx) for f in self.layer.getFeatures(req)}
        self._cache, self._cache_idx, self._dirty = vals, idx, False
        return vals

    def _touch(self, *_):
        """The layer changed (value edit, undo, save ...): the displayed copy is out of date."""
        self._dirty = True

    def _watch_layer(self):
        for name in ("layerModified", "attributeValueChanged", "featureAdded", "featureDeleted", "editingStopped",
                     "afterCommitChanges", "afterRollBack"):
            sig = getattr(self.layer, name, None)
            if sig is not None:
                try:
                    sig.connect(self._touch)
                except Exception as _exc:
                    logging.getLogger(__name__).debug("%s", _exc)

    def _unwatch_layer(self):
        for name in ("layerModified", "attributeValueChanged", "featureAdded", "featureDeleted", "editingStopped",
                     "afterCommitChanges", "afterRollBack"):
            try:
                getattr(self.layer, name).disconnect(self._touch)
            except Exception as _exc:
                logging.getLogger(__name__).debug("%s", _exc)

    # ------------------------------------------------------------------ computing the numbers ------------------
    def _compute(self):
        """-> plan dict {numbers, keys, notes, skipped, scope_ids} or None (a message was shown)."""
        idx = self._field_index()
        if idx < 0:
            self._msg("Choose the LPM field first (or press “New field LPM_NO”).", WARNING)
            return None
        feats = self._scope_feats(idx)
        if not feats:
            self._msg("No polygons to number%s." % (" - select some on the map first" if self._selected_only() else
                      (" - every polygon already has a number" if self._empty_only() else "")), WARNING)
            return None
        items, skipped = self._items(feats)
        if not items:
            self._msg("The polygons have no geometry.", WARNING)
            return None
        scope_ids = {i[0] for i in items}
        vals = self._values(idx)
        outside = {lc.to_int(v) for fid, v in vals.items() if fid not in scope_ids}
        outside.discard(None)
        start = self.sp_start.value()
        notes_pre = []
        if self.btn_continue.isChecked() and outside:
            start = max(outside) + 1                       # e.g. 52 done -> 53
            _e, _d, og = lc.check(sorted(outside))
            if og:
                notes_pre.append("The numbers already given have gaps (e.g. %d) - use “Close gaps” if that is not "
                                 "intended." % og[0])
        mode = self.cb_dir.currentData()
        tab = self.tabs.currentIndex()
        keys, notes = {}, list(notes_pre)
        plain = [i[:5] for i in items]
        if tab == 0:
            numbers = lc.number_in_order(lc.order_nw_se(plain, mode), start)
        elif tab == 1:
            return None                                    # manual numbering has no plan: it works click by click
        else:
            kidx = self.cb_key.currentData()
            if kidx is None:
                self._msg("Choose the survey / chalta field of this layer.", WARNING)
                return None
            records = {}
            for t in items:
                k = t[5].attribute(int(kidx))
                keys[t[0]] = "" if _empty(k) else str(k)
                records[t[0]] = (k, t[1], t[2], t[3], t[4])
            key_order = self._key_order(int(kidx))
            if key_order is False:
                return None
            numbers, summary, unlisted, nokey = lc.follow_table(
                records, key_order, mode, False, start)
            if unlisted:
                notes.append("Not found in the table (numbered last): %s" % ", ".join(unlisted[:12]))
            if nokey:
                notes.append("%d polygon(s) have no survey number (numbered last)." % nokey)
            self._groups = summary
        clash = sorted(set(numbers.values()) & outside)
        if clash:
            self._msg("Number %s is already used by a polygon that is not being numbered. Tick “Start after the "
                      "highest number…” or change the start." % clash[0], WARNING, 9)
            return None
        return {"numbers": numbers, "keys": keys, "notes": notes, "skipped": skipped, "values": vals,
                "start": start, "tab": tab}

    def _key_order(self, kidx):
        """Survey numbers in the order to follow: None = natural, list = table order, False = problem."""
        if self.cb_order.currentData() == "natural":
            return None
        if self.btn_src_other.isChecked():
            src, fname = self._src_layer(), self.cb_srcfield.currentText()
            if src is None or not fname:
                self._msg("Choose the table / layer and its survey / chalta field.", WARNING)
                return False
            fi = src.fields().lookupField(fname)
            if fi < 0:
                self._msg("The field “%s” was not found in “%s”." % (fname, src.name()), WARNING)
                return False
            rows = sorted((f.id(), f.attribute(fi)) for f in src.getFeatures())
            return [v for _fid, v in rows]
        rows = sorted((f.id(), f.attribute(kidx)) for f in self.layer.getFeatures())
        return [v for _fid, v in rows]

    # ------------------------------------------------------------------ preview / apply ------------------------
    @guard_method
    def _on_preview(self, *_):
        plan = self._compute()
        self._plan = plan
        self._fill_table(plan)

    def _fill_table(self, plan):
        self.tbl.setRowCount(0)
        if plan is None:
            self.lb_sum.setText("")
            return
        nums = plan["numbers"]
        rows = sorted(nums.items(), key=lambda kv: kv[1])
        self.tbl.setRowCount(min(len(rows), PREVIEW_ROWS))
        for r, (fid, n) in enumerate(rows[:PREVIEW_ROWS]):
            now = plan["values"].get(fid)
            for c, t in enumerate((str(n), plan["keys"].get(fid, ""), "" if _empty(now) else str(now), str(fid))):
                it = QTableWidgetItem(t)
                if c == 3:
                    it.setData(Qt.ItemDataRole.UserRole, fid)
                self.tbl.setItem(r, c, it)
        lo, hi = min(nums.values()), max(nums.values())
        txt = "<b>%d polygons → LPM %d to %d</b> &nbsp; no gaps, no repeats ✔" % (len(nums), lo, hi)
        if plan["tab"] == 2 and getattr(self, "_groups", None):
            txt += "<br>" + "; ".join("survey %s: %d-%d" % (k or "(none)", a, b) for k, n, a, b in self._groups[:8])
            if len(self._groups) > 8:
                txt += " …"
        for n in plan["notes"]:
            txt += "<br>⚠ " + n
        if plan["skipped"]:
            txt += "<br>⚠ %d polygon(s) without geometry were skipped." % plan["skipped"]
        if len(rows) > PREVIEW_ROWS:
            txt += "<br>(the table shows the first %d rows)" % PREVIEW_ROWS
        self.lb_sum.setText(txt)

    @guard_method
    def _row_clicked(self, *_):
        rows = self.tbl.selectionModel().selectedRows()
        if not rows:
            return
        it = self.tbl.item(rows[0].row(), 3)
        fid = it.data(Qt.ItemDataRole.UserRole) if it is not None else None
        if fid is not None:
            try:
                self.canvas.flashFeatureIds(self.layer, [int(fid)])
            except Exception as _exc:
                logging.getLogger(__name__).debug("%s", _exc)

    def _write(self, numbers, title):
        """Write {fid: number} as ONE undoable edit.  Returns the number of polygons changed, or -1."""
        idx = self._field_index()
        conv = _converter(self.layer.fields().at(idx))
        cur = self._values(idx)
        changes = [(fid, n) for fid, n in numbers.items() if lc.to_int(cur.get(fid)) != n or _empty(cur.get(fid))]
        if not changes:
            return 0
        sess = EditSession(self.layer, "%s (%s, %d polygons)" % (UNDO_PREFIX, title, len(changes)))
        if not sess.begin():
            self._msg("Could not switch “%s” to edit mode." % self.layer.name(), CRITICAL)
            return -1
        ok = True
        for fid, n in changes:
            if not self.layer.changeAttributeValue(fid, idx, conv(n)):
                ok = False
                break
        sess.end(ok)
        if not ok:
            self._msg("The layer refused a value (field type or length?). Nothing was changed.", CRITICAL)
            return -1
        self.layer.triggerRepaint()                        # repaint now, so the fill colour changes at once
        return len(changes)

    @guard_method
    def _on_apply(self, *_):
        plan = self._compute()
        self._plan = plan
        self._fill_table(plan)
        if plan is None:
            return
        existing = sum(1 for fid in plan["numbers"]
                       if not _empty(plan["values"].get(fid)) and lc.to_int(plan["values"].get(fid)) != plan["numbers"][fid])
        if existing:
            ans = QMessageBox.question(
                self, TITLE, "%d polygon(s) already have a different LPM number in “%s” and will be renumbered.\n"
                             "(You can undo this.) Continue?" % (existing, self.cb_field.currentText()))
            if ans != QMessageBox.StandardButton.Yes:
                return
        title = "auto" if plan["tab"] == 0 else "follow table"
        n = self._write(plan["numbers"], title)
        if n < 0:
            return
        nums = plan["numbers"]
        self._msg("LPM %d-%d written to %d polygon(s) in “%s”. Undo: the Undo button or Ctrl+Z. Save the layer "
                  "edits when you are happy." % (min(nums.values()), max(nums.values()), n, self.layer.name()),
                  SUCCESS, 8)
        self.canvas.refresh()
        self._refresh_undo()
        self._on_check()

    # ------------------------------------------------------------------ manual mode ----------------------------
    @guard_method
    def _manual_toggled(self, on):
        if on:
            if self._field_index() < 0:
                self.btn_manual.setChecked(False)
                self._msg("Choose the LPM field first (or press “New field LPM_NO”).", WARNING)
                return
            if self.btn_colour.isChecked():                # colours come on by themselves and follow each click
                self._apply_colours()
            else:
                self.btn_colour.setChecked(True)
            tool = LpmClickTool(self.canvas, self)
            tool.leave.connect(lambda: QTimer.singleShot(0, lambda: self.btn_manual.setChecked(False)))
            self._tool = tool
            self.canvas.setMapTool(tool)
            self._update_next()
        else:
            self._stop_tool()

    def _live_clear(self):
        """Take the on-map numbers off the canvas (the table of this session stays until settings change)."""
        sc = self.canvas.scene()
        for it in self._live.values():
            try:
                if sc is not None:
                    sc.removeItem(it)
            except Exception as _exc:
                logging.getLogger(__name__).debug("%s", _exc)
        self._live = {}

    def _live_add(self, feat, n):
        try:
            g = feat.geometry()
            c = g.pointOnSurface()
            if c is None or c.isNull():
                c = g.centroid()
            xf = QgsCoordinateTransform(self.layer.crs(), self.canvas.mapSettings().destinationCrs(),
                                        QgsProject.instance())
            self._live[feat.id()] = LiveNumberItem(self.canvas, xf.transform(c.asPoint()), str(n))
        except Exception as _exc:
            logging.getLogger(__name__).debug("%s", _exc)
        if feat.id() in self._live_order:
            self._live_order.remove(feat.id())
        self._live_order.append(feat.id())
        self._live_sync()

    def _live_sync(self):
        """Numbers on the map + the list follow the layer at once (also after Undo / Redo)."""
        idx = self._field_index()
        if idx < 0 or not self._alive():
            return
        rows = []
        for fid in self._live_order:
            try:
                v = self.layer.getFeature(fid).attribute(idx)
            except Exception:
                v = None
            it = self._live.get(fid)
            if _empty(v):
                if it is not None:
                    it.setVisible(False)
                continue
            if it is not None:
                it.set_text(str(v))
                it.setVisible(True)
            rows.append((fid, v))
        rows.reverse()                                        # newest first
        self.tbl.blockSignals(True)
        self.tbl.setRowCount(len(rows))
        for r, (fid, v) in enumerate(rows):
            for c, t in enumerate((str(v), "", str(v), str(fid))):
                cell = QTableWidgetItem(t)
                if c == 3:
                    cell.setData(Qt.ItemDataRole.UserRole, fid)
                self.tbl.setItem(r, c, cell)
        self.tbl.blockSignals(False)
        if rows:
            nums = [lc.to_int(v) for _f, v in rows if lc.to_int(v) is not None]
            rng = (" &nbsp; LPM %d to %d" % (min(nums), max(nums))) if nums else ""
            self.lb_sum.setText("<b>Live: %d polygon%s numbered in this session</b>%s &nbsp; (newest first)"
                                % (len(rows), "" if len(rows) == 1 else "s", rng))
        else:
            self.lb_sum.setText("")

    def _stop_tool(self):
        self._live_clear()
        tool, self._tool = self._tool, None
        if tool is None:
            return
        try:
            if self.canvas.mapTool() is tool:
                self.iface.actionPan().trigger()
        except Exception as _exc:
            logging.getLogger(__name__).debug("%s", _exc)

    def _update_next(self):
        idx = self._field_index()
        if idx < 0 or not self._alive():
            self.lb_next.setText("")
            return
        used = {lc.to_int(v) for v in self._values(idx, fresh=False).values()}
        used.discard(None)
        self.lb_next.setText("<b>Next number: %d</b> &nbsp; (%d polygon%s numbered so far)"
                             % (lc.next_free(used, self._lower()), len(used), "" if len(used) == 1 else "s"))

    def manual_click(self, pt, tol):
        """Called by the tool: give the polygon under `pt` (layer CRS) the next free number."""
        idx = self._field_index()
        if idx < 0:
            return
        rect = QgsRectangle(pt.x() - tol, pt.y() - tol, pt.x() + tol, pt.y() + tol)
        probe = QgsGeometry.fromPointXY(pt)
        best = None
        for f in self.layer.getFeatures(QgsFeatureRequest().setFilterRect(rect)):
            g = f.geometry()
            if g is None or g.isNull():
                continue
            d = g.distance(probe)
            key = (round(d, 9), g.area())
            if best is None or key < best[0]:
                best = (key, f)
        if best is None:
            self._msg("No polygon here.", WARNING, 3)
            return
        feat = best[1]
        if self._selected_only() and feat.id() not in set(self.layer.selectedFeatureIds()):
            self._msg("“Only the selected polygons” is on and this polygon is not selected.", WARNING, 4)
            return
        if not _empty(feat.attribute(idx)):
            self._msg("This polygon already has LPM %s. (Undo a number first to change it.)" % feat.attribute(idx),
                      WARNING, 4)
            return
        used = {lc.to_int(v) for v in self._values(idx).values()}
        used.discard(None)
        n = lc.next_free(used, self._lower())
        if self._write({feat.id(): n}, "manual %d" % n) < 0:
            return
        try:
            self.canvas.flashFeatureIds(self.layer, [feat.id()])
        except Exception as _exc:
            logging.getLogger(__name__).debug("%s", _exc)
        self._live_add(feat, n)                  # live: the number appears on the polygon and in the list at once
        self.canvas.refresh()
        self._msg("LPM %d" % n, SUCCESS, 2)
        self._refresh_undo()
        self._update_next()

    # ------------------------------------------------------------------ new field / check / close gaps ---------
    @guard_method
    def _new_field(self, *_):
        name = "LPM_NO"
        if self.layer.fields().lookupField(name) >= 0:
            self._msg("The layer already has a field called LPM_NO - choose it in the list.", INFO)
            self._load_fields()
            return
        if not self.layer.isEditable() and not self.layer.startEditing():
            self._msg("Could not switch the layer to edit mode.", CRITICAL)
            return
        try:
            from qgis.PyQt.QtCore import QVariant
            ftype = QVariant.Int
        except Exception:
            ftype = None
        if ftype is None or not hasattr(QVariant, "Int"):
            from qgis.PyQt.QtCore import QMetaType
            ftype = QMetaType.Type.Int
        if not self.layer.addAttribute(QgsField(name, ftype)):
            self._msg("The layer does not allow a new field.", CRITICAL)
            return
        self.layer.updateFields()
        self._load_fields()
        i = self.cb_field.findText(name)
        if i >= 0:
            self.cb_field.setCurrentIndex(i)
        self._msg("Field LPM_NO added (it is saved with the layer edits).", SUCCESS)

    @guard_method
    def _on_check(self, *_):
        idx = self._field_index()
        if idx < 0:
            self.lb_check.setText("")
            return
        raw = list(self._values(idx).values())
        vals = [lc.to_int(v) if not _empty(v) else None for v in raw]
        text_bad = sum(1 for v, r in zip(vals, raw) if v is None and not _empty(r))
        empty, dups, gaps = lc.check(vals)
        parts, ok = [], True
        parts.append("%d polygons" % len(vals))
        if empty:
            parts.append("%d without a number" % empty)
            ok = False
        if text_bad:
            parts.append("%d with a value that is not a whole number" % text_bad)
            ok = False
        if dups:
            ok = False
            parts.append("repeated: " + ", ".join("%d (×%d)" % (k, v) for k, v in sorted(dups.items())[:10])
                         + (" …" if len(dups) > 10 else ""))
        if gaps:
            ok = False
            parts.append("missing: " + ", ".join(str(g) for g in gaps[:15]) + (" …" if len(gaps) > 15 else ""))
        if ok and vals:
            parts.append("numbers %d-%d, no gaps, no repeats ✔" % (min(v for v in vals if v is not None),
                                                                     max(v for v in vals if v is not None)))
        self.lb_check.setText(("✔ " if ok else "⚠ ") + " · ".join(parts))
        self.lb_check.setStyleSheet("QLabel { color: %s; }" % ("#1b5e20" if ok else "#e65100"))

    @guard_method
    def _on_close_gaps(self, *_):
        idx = self._field_index()
        if idx < 0:
            return
        nums = {fid: lc.to_int(v) for fid, v in self._values(idx).items() if not _empty(v)}
        nums = {k: v for k, v in nums.items() if v is not None}
        if not nums:
            self._msg("No numbers to close gaps in.", INFO)
            return
        new = lc.close_gaps(nums)
        changed = sum(1 for k in new if new[k] != nums[k])
        if not changed:
            self._msg("Already continuous and without repeats - nothing to do.", SUCCESS, 4)
            self._on_check()
            return
        n = self._write(new, "close gaps")
        if n >= 0:
            self._msg("%d number(s) changed so the numbering is continuous. Undo is available." % n, SUCCESS, 6)
            self.canvas.refresh()
            self._refresh_undo()
            self._on_check()

    # ------------------------------------------------------------------ colours ------------------------------
    @staticmethod
    def _saved_color(which, default):
        raw = QSettings().value(_SET % ("col_" + which), "")
        try:
            r, g, b, a = [int(x) for x in str(raw).split(",")]
            return QColor(r, g, b, a)
        except Exception:
            return QColor(*default)

    def _color_button(self, which, default):
        cb = QgsColorButton()
        try:
            cb.setAllowOpacity(True)
        except Exception as _exc:
            logging.getLogger(__name__).debug("%s", _exc)
        cb.setColor(self._saved_color(which, default))
        cb.setMinimumWidth(60)
        cb.setToolTip("Click to choose the colour (the slider sets how see-through it is)")
        return cb

    def _symbol(self, color):
        return QgsFillSymbol.createSimple({
            "color": "%d,%d,%d,%d" % (color.red(), color.green(), color.blue(), color.alpha()),
            "outline_color": "35,35,35,255", "outline_width": "0.3"})

    def _style_on(self):
        return self.layer.customProperty(STYLE_ON, "") == "1"

    @guard_method
    def _colours_changed(self, *_):
        for which, cb in (("given", self.col_given), ("empty", self.col_empty)):
            c = cb.color()
            QSettings().setValue(_SET % ("col_" + which), "%d,%d,%d,%d" % (c.red(), c.green(), c.blue(), c.alpha()))
        if self._style_on():
            self._apply_colours()                      # live: the new colour shows at once

    @guard_method
    def _colour_toggled(self, on):
        if on:
            if self._field_index() < 0:
                self.btn_colour.blockSignals(True)
                self.btn_colour.setChecked(False)
                self.btn_colour.blockSignals(False)
                self.btn_colour.setText("Colour the polygons")
                self._msg("Choose the LPM field first.", WARNING)
                return
            self._apply_colours()
        else:
            self._restore_colours()

    def _apply_colours(self):
        """Two rules on the LPM field: has a number = one colour, empty = the other.  The user's own renderer is kept
        (as XML on the layer) so 'colour off' gives it back."""
        idx = self._field_index()
        if idx < 0:
            return
        if not self._style_on():
            try:
                doc = QDomDocument()
                el = self.layer.renderer().save(doc, QgsReadWriteContext())
                doc.appendChild(el)
                self.layer.setCustomProperty(STYLE_ORIG, doc.toString())
            except Exception:
                self.layer.setCustomProperty(STYLE_ORIG, "")
        col = QgsExpression.quotedColumnRef(self.layer.fields().at(idx).name())
        root = QgsRuleBasedRenderer.Rule(None)
        root.appendChild(QgsRuleBasedRenderer.Rule(
            self._symbol(self.col_given.color()), 0, 0,
            "%s IS NOT NULL AND trim(to_string(%s)) <> ''" % (col, col), "Has an LPM number"))
        root.appendChild(QgsRuleBasedRenderer.Rule(
            self._symbol(self.col_empty.color()), 0, 0,
            "%s IS NULL OR trim(to_string(%s)) = ''" % (col, col), "Still empty"))
        self.layer.setRenderer(QgsRuleBasedRenderer(root))
        self.layer.setCustomProperty(STYLE_ON, "1")
        self._repaint_layer()
        self.lb_colour.setText("Colours are on: numbered polygons and empty polygons are filled differently. They "
                               "update as you number. (Layer symbology is changed - switch off to restore yours.)")

    def _restore_colours(self):
        xml = self.layer.customProperty(STYLE_ORIG, "")
        renderer = None
        if xml:
            try:
                doc = QDomDocument()
                if doc.setContent(xml):
                    renderer = QgsFeatureRenderer.load(doc.documentElement(), QgsReadWriteContext())
            except Exception:
                renderer = None
        if renderer is None:
            renderer = QgsSingleSymbolRenderer(QgsSymbol.defaultSymbol(GEOM_POLYGON))
        self.layer.setRenderer(renderer)
        self.layer.removeCustomProperty(STYLE_ON)
        self.layer.removeCustomProperty(STYLE_ORIG)
        self._repaint_layer()
        self.lb_colour.setText("Colours are off - your own symbology is back.")

    def _repaint_layer(self):
        self.layer.triggerRepaint()
        try:
            self.iface.layerTreeView().refreshLayerSymbology(self.layer.id())
        except Exception as _exc:
            logging.getLogger(__name__).debug("%s", _exc)

    # ------------------------------------------------------------------ undo / redo ----------------------------
    def _stack(self):
        try:
            return self.layer.undoStack()
        except Exception:
            return None

    def _refresh_undo(self):
        st = self._stack()
        ut = rt = ""
        try:
            if st is not None:
                ut = st.undoText() if st.canUndo() else ""
                rt = st.redoText() if st.canRedo() else ""
        except Exception as _exc:
            logging.getLogger(__name__).debug("%s", _exc)
        self.btn_undo.setEnabled(ut.startswith(UNDO_PREFIX))
        self.btn_redo.setEnabled(rt.startswith(UNDO_PREFIX))
        self.btn_undo.setToolTip(("Undo: " + ut) if ut else "Nothing to undo (the history is cleared when the layer "
                                                           "edits are saved)")
        self.btn_redo.setToolTip(("Redo: " + rt) if rt else "Nothing to redo")

    @guard_method
    def do_undo(self, *_):
        st = self._stack()
        if st is not None and st.canUndo() and st.undoText().startswith(UNDO_PREFIX):
            st.undo()
            self.layer.triggerRepaint()
            self._refresh_undo()
            self._update_next()
            self._on_check()

    @guard_method
    def do_redo(self, *_):
        st = self._stack()
        if st is not None and st.canRedo() and st.redoText().startswith(UNDO_PREFIX):
            st.redo()
            self.layer.triggerRepaint()
            self._refresh_undo()
            self._update_next()
            self._on_check()

    @guard_method
    def _tick(self):
        if not self._alive():
            self._timer.stop()
            self.close()
            return
        self._refresh_undo()
        st = self._stack()
        try:
            cur = st.index() if st is not None else None
        except Exception:
            cur = None
        if cur != self._sidx:                               # something was edited (here, undo, another tool)
            self._sidx = cur
            if self.btn_manual.isChecked():
                self._update_next()
                self._live_sync()

    # ------------------------------------------------------------------ closing --------------------------------
    def done(self, r):
        try:
            self._timer.stop()
            self._stop_tool()
            self.canvas.mapToolSet.disconnect(self._on_tool_set)
        except Exception as _exc:
            logging.getLogger(__name__).debug("%s", _exc)
        try:
            self._unwatch_layer()
        except Exception as _exc:
            logging.getLogger(__name__).debug("%s", _exc)
        super().done(r)
