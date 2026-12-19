# -*- coding: utf-8 -*-
"""Attribute input panel: a dock that stays open until it is closed and always shows the attributes of the polygon
that is selected in the active layer. Select the next polygon - the panel switches to it at once (the polygon you
just left is saved first). Type, press Enter, go on. No dialog to open again for every polygon."""
import logging
import re
import traceback

from qgis.PyQt.QtCore import QDate, QDateTime, QSettings, Qt, QTimer, pyqtSignal
from qgis.PyQt.QtGui import QCursor
from qgis.PyQt.QtWidgets import (QCheckBox, QComboBox, QDockWidget, QFormLayout, QFrame, QHBoxLayout, QLabel,
                                 QLineEdit, QMenu, QPushButton, QScrollArea, QToolButton, QVBoxLayout, QWidget)
try:                                    # Qt5 keeps QAction in QtWidgets, Qt6 (QGIS 4) in QtGui
    from qgis.PyQt.QtGui import QAction
except ImportError:
    from qgis.PyQt.QtWidgets import QAction
from qgis.core import (NULL, Qgis, QgsCoordinateTransform, QgsFeatureRequest, QgsFields, QgsGeometry, QgsMessageLog,
                       QgsPointXY, QgsProject, QgsRectangle, QgsVectorLayer)
from qgis.gui import QgsMapTool

from .safety import guard_tool
from .splitter_core import GEOM_POLYGON
from .ui_kit import brand_strip, primary

TITLE = "Bhoomi Mitra \u2013 Attribute input"
_KEY = "BhoomiMitra/attr_input/%s"
_KEY_RX = re.compile(r"lpm|survey|sy\.?no|sno|plot|parcel|khata", re.I)

try:
    _ML = Qgis.MessageLevel
    INFO, WARNING, CRITICAL, SUCCESS = _ML.Info, _ML.Warning, _ML.Critical, _ML.Success
except AttributeError:
    INFO, WARNING, CRITICAL, SUCCESS = Qgis.Info, Qgis.Warning, Qgis.Critical, Qgis.Success

OK_CSS = "color:#1b5e20;font-weight:bold;"
WARN_CSS = "color:#bf360c;font-weight:bold;"
INFO_CSS = "color:#455a64;"


def _kind(field):
    tn = (field.typeName() or "").lower()
    if "bool" in tn:
        return "bool"
    if "date" in tn and "time" in tn:
        return "datetime"
    if "date" in tn:
        return "date"
    if any(k in tn for k in ("real", "double", "float", "numeric", "decimal")):
        return "float"
    if "int" in tn or "serial" in tn:
        return "int"
    return "text"


def _to_text(v):
    try:
        if v is None or v == NULL:
            return ""
    except Exception as _exc:
        logging.getLogger(__name__).debug("%s", _exc)
    try:
        if isinstance(v, QDateTime):
            return v.toString(Qt.DateFormat.ISODate)
        if isinstance(v, QDate):
            return v.toString("yyyy-MM-dd")
    except Exception as _exc:
        logging.getLogger(__name__).debug("%s", _exc)
    if isinstance(v, float) and v.is_integer() and abs(v) < 1e15:
        return str(int(v))                       # 12.0 is shown as 12
    return str(v)


def _from_text(text, kind):
    """Text typed by the user -> value for the field. Empty -> NULL. Raises ValueError when it does not fit."""
    t = (text or "").strip()
    if t == "":
        return NULL
    if kind == "int":
        return int(float(t)) if re.fullmatch(r"[-+]?\d+\.0+", t) else int(t)
    if kind == "float":
        return float(t.replace(",", ""))
    if kind == "bool":
        if t.lower() in ("1", "true", "yes", "y", "t"):
            return True
        if t.lower() in ("0", "false", "no", "n", "f"):
            return False
        raise ValueError("yes / no")
    if kind == "date":
        d = QDate.fromString(t, "yyyy-MM-dd")
        if not d.isValid():
            raise ValueError("yyyy-mm-dd")
        return d
    if kind == "datetime":
        d = QDateTime.fromString(t, Qt.DateFormat.ISODate)
        if not d.isValid():
            raise ValueError("yyyy-mm-dd hh:mm:ss")
        return d
    return t


def _read_only(layer, idx, name, kind):
    try:
        if layer.editFormConfig().readOnly(idx):
            return True
    except Exception as _exc:
        logging.getLogger(__name__).debug("%s", _exc)
    try:
        origin = layer.fields().fieldOrigin(idx)
        for nm in ("OriginJoin", "OriginExpression"):
            if origin == getattr(QgsFields, nm, None):
                return True
    except Exception as _exc:
        logging.getLogger(__name__).debug("%s", _exc)
    return name.lower() in ("fid", "ogc_fid") and kind == "int"


def _value_map(layer, idx):
    """[(description, value)] for a Value Map field, else None."""
    try:
        setup = layer.editorWidgetSetup(idx)
        if setup.type() != "ValueMap":
            return None
        raw = setup.config().get("map")
        pairs = []
        if isinstance(raw, dict):
            pairs = list(raw.items())
        else:
            for d in raw or []:
                pairs.extend(d.items())
        return [(str(k), v) for k, v in pairs]
    except Exception:
        return None


def _hidden(layer, idx):
    try:
        return layer.editorWidgetSetup(idx).type() == "Hidden"
    except Exception:
        return False


@guard_tool
class _PickTool(QgsMapTool):
    """Click a feature of the panel's layer = select it (no need to switch to the Select tool)."""

    def __init__(self, canvas, panel):
        super().__init__(canvas)
        self.panel = panel
        self.setCursor(QCursor(Qt.CursorShape.CrossCursor))

    def canvasReleaseEvent(self, e):
        lyr = self.panel.layer
        if lyr is None or e.button() != Qt.MouseButton.LeftButton:
            return
        try:
            mp = e.mapPoint()
            pt = self.toLayerCoordinates(lyr, mp)
            tol_map = self.canvas().mapUnitsPerPixel() * 5
            tol = pt.distance(self.toLayerCoordinates(lyr, QgsPointXY(mp.x() + tol_map, mp.y())))
            rect = QgsRectangle(pt.x() - tol, pt.y() - tol, pt.x() + tol, pt.y() + tol)
            req = QgsFeatureRequest().setFilterRect(rect)
            pg = QgsGeometry.fromPointXY(pt)
            best = None
            for f in lyr.getFeatures(req):
                g = f.geometry()
                if g is None or g.isNull():
                    continue
                d = g.distance(pg)
                area = g.area() if g.type() == GEOM_POLYGON else 0.0
                key = (round(d, 9), area)
                if best is None or key < best[0]:
                    best = (key, f.id())
            if best is not None:
                lyr.selectByIds([best[1]])
        except Exception:
            QgsMessageLog.logMessage("pick failed: %s" % traceback.format_exc(), "Bhoomi Mitra")


class AttributeInputDock(QDockWidget):
    closed = pyqtSignal()                # the user closed the panel (its X, or the toolbar button)

    def __init__(self, iface):
        super().__init__(TITLE, iface.mainWindow())
        self.iface = iface
        self.canvas = iface.mapCanvas()
        self.setObjectName("BhoomiMitraAttributeInputDock")
        self.layer = None
        self._fid = None                 # feature shown now
        self._rows = []                  # [{idx, name, kind, edit, orig, map}]
        self._loading = False
        self._we_started = False         # edit mode was switched on by this panel
        self._conns = []                 # connections that live as long as the panel
        self._lconns = []                # connections to the layer shown now
        self._busy_refresh = False
        self._saving = False
        self._pick = _PickTool(self.canvas, self)
        self._pick.activated.connect(lambda: self.btn_pick.setChecked(True))
        self._pick.deactivated.connect(lambda: self.btn_pick.setChecked(False))
        self._sel_timer = QTimer(self)
        self._sel_timer.setSingleShot(True)
        self._sel_timer.setInterval(0)
        self._sel_timer.timeout.connect(self._refresh)
        self._build_ui()
        self._connect(iface.currentLayerChanged, self._on_current_layer)
        self._connect(QgsProject.instance().layersWillBeRemoved, self._on_layers_removed)
        lyr = iface.activeLayer()
        if isinstance(lyr, QgsVectorLayer):
            self._bind(lyr)
        else:
            self._show_message("Click a vector layer in the Layers panel.")
        self.activate_pick()

    # ---------------------------------------------------------------- UI
    def _build_ui(self):
        w = QWidget()
        self.setWidget(w)
        v = QVBoxLayout(w)
        v.setContentsMargins(6, 6, 6, 6)
        v.setSpacing(6)
        v.addWidget(brand_strip(TITLE))

        self.lbl_layer = QLabel("")
        self.lbl_layer.setWordWrap(True)
        top = QHBoxLayout()
        top.addWidget(self.lbl_layer, 1)
        self.btn_fields = QToolButton()
        self.btn_fields.setText("\u2699 Fields")
        self.btn_fields.setToolTip("Choose which fields are shown here (remembered for this layer).")
        self.btn_fields.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        self.menu_fields = QMenu(self.btn_fields)
        self.btn_fields.setMenu(self.menu_fields)
        top.addWidget(self.btn_fields)
        v.addLayout(top)

        self.btn_pick = QPushButton("\u271b Click polygons on the map to pick them")
        self.btn_pick.setCheckable(True)
        self.btn_pick.setToolTip("On: a click on the map selects that polygon and its attributes appear here.\n"
                                 "Off: use any other tool (the panel still follows the selection).")
        self.btn_pick.clicked.connect(self._pick_clicked)
        v.addWidget(self.btn_pick)

        self.lbl_state = QLabel("")
        self.lbl_state.setWordWrap(True)
        v.addWidget(self.lbl_state)

        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.form_host = QWidget()
        self.form = QFormLayout(self.form_host)
        self.form.setLabelAlignment(Qt.AlignmentFlag.AlignRight)
        self.form.setContentsMargins(2, 2, 2, 2)
        self.scroll.setWidget(self.form_host)
        v.addWidget(self.scroll, 1)

        row = QHBoxLayout()
        self.btn_save = primary(QPushButton("Save  \u23ce"))
        self.btn_save.setToolTip("Save this polygon's attributes (Enter does the same). Selecting another polygon "
                                 "saves them automatically.")
        self.btn_save.clicked.connect(lambda *_: self._save_clicked())
        self.btn_revert = QPushButton("Revert")
        self.btn_revert.setAutoDefault(False)
        self.btn_revert.setToolTip("Throw away what you typed for this polygon.")
        self.btn_revert.clicked.connect(lambda *_: self._revert())
        row.addWidget(self.btn_save, 1)
        row.addWidget(self.btn_revert)
        v.addLayout(row)

        nxt = QHBoxLayout()
        nxt.addWidget(QLabel("Next empty:"))
        self.cb_key = QComboBox()
        self.cb_key.setToolTip("The field that decides which polygon is 'still to do' (e.g. LPM).")
        self.cb_key.currentIndexChanged.connect(self._key_changed)
        nxt.addWidget(self.cb_key, 1)
        self.btn_next = QPushButton("Next \u25b6")
        self.btn_next.setAutoDefault(False)
        self.btn_next.setToolTip("Select and show the next polygon whose field (left) is still empty.")
        self.btn_next.clicked.connect(lambda *_: self.go_next_empty())
        nxt.addWidget(self.btn_next)
        v.addLayout(nxt)

        self.chk_enter_next = QCheckBox("Enter also jumps to the next empty polygon")
        self.chk_enter_next.setChecked(QSettings().value(_KEY % "enter_next", "false") in (True, "true", "1"))
        self.chk_enter_next.toggled.connect(lambda on: QSettings().setValue(_KEY % "enter_next", bool(on)))
        v.addWidget(self.chk_enter_next)
        self.chk_file = QCheckBox("Write to the layer file at every save")
        self.chk_file.setToolTip("On: every save goes into the file at once (Ctrl+Z can no longer undo it).\n"
                                 "Off: changes stay in the layer's edit buffer until you save the layer edits.\n"
                                 "Only applies when this panel switched editing on; if you were already editing, "
                                 "your own edit session is left alone.")
        self.chk_file.setChecked(QSettings().value(_KEY % "to_file", "true") in (True, "true", "1"))
        self.chk_file.toggled.connect(lambda on: QSettings().setValue(_KEY % "to_file", bool(on)))
        v.addWidget(self.chk_file)

    def _show_message(self, text, css=INFO_CSS):
        self.lbl_state.setStyleSheet(css)
        self.lbl_state.setText(text)

    # ------------------------------------------------------- connections
    def _connect(self, sig, slot):
        try:
            sig.connect(slot)
            self._conns.append((sig, slot))
        except Exception as _exc:
            logging.getLogger(__name__).debug("%s", _exc)

    def _connect_layer(self, sig, slot):
        try:
            sig.connect(slot)
            self._lconns.append((sig, slot))
        except Exception as _exc:
            logging.getLogger(__name__).debug("%s", _exc)

    def _disconnect_layer(self):
        for sig, slot in self._lconns:
            try:
                sig.disconnect(slot)
            except Exception as _exc:
                logging.getLogger(__name__).debug("%s", _exc)
        self._lconns = []

    # ------------------------------------------------------------ layer
    def _on_current_layer(self, lyr):
        if isinstance(lyr, QgsVectorLayer) and lyr is not self.layer:
            self._bind(lyr)

    def _on_layers_removed(self, ids):
        if self.layer is not None and self.layer.id() in ids:
            self._clear_binding()
            self._show_message("The layer was removed. Click a vector layer in the Layers panel.")

    def _clear_binding(self):
        self._disconnect_layer()
        self.layer, self._fid = None, None
        self._rows = []
        self._clear_form()

    def _bind(self, lyr):
        if self.layer is not None:
            self._save_pending(silent=True)          # never lose what was typed for the last polygon
            self._finish_edit_session()
        self._disconnect_layer()
        self.layer, self._fid, self._we_started = lyr, None, False
        self._connect_layer(lyr.selectionChanged, self._selection_changed)
        self._connect_layer(lyr.editingStopped, self._editing_stopped)
        self._connect_layer(lyr.updatedFields, self._fields_changed)
        self._connect_layer(lyr.featureDeleted, self._feature_deleted)
        self._connect_layer(lyr.editCommandEnded, self._edited_elsewhere)
        self._connect_layer(lyr.afterCommitChanges, self._ids_may_change)
        self._connect_layer(lyr.afterRollBack, self._ids_may_change)
        self._build_form()
        self._refresh()

    def _feature_deleted(self, fid):
        if fid == self._fid:
            self._ids_may_change()

    def _edited_elsewhere(self):
        """Split / merge / undo etc. changed the layer: show fresh values unless something is being typed."""
        if not self._saving and not self._dirty_rows():
            self._ids_may_change()

    def _ids_may_change(self):
        """Never write old typed text to a feature id that may now be another polygon."""
        if not self._saving:
            self._fid = None
            for r in self._rows:
                r["orig"] = self._widget_text(r)
            self._sel_timer.start()

    def _editing_stopped(self):
        self._we_started = False

    def _fields_changed(self):
        names = tuple(f.name() for f in self.layer.fields()) if self.layer is not None else ()
        if names == getattr(self, "_field_sig", None):
            return                                   # committing / editing does not change the field list
        self._save_pending(silent=True)
        self._build_form()
        self._fid = None
        self._refresh()

    def _hidden_names(self):
        raw = QSettings().value(_KEY % ("hidden/" + self.layer.id()), "")
        return set(x for x in str(raw or "").split("|") if x)

    def _save_hidden(self, names):
        QSettings().setValue(_KEY % ("hidden/" + self.layer.id()), "|".join(sorted(names)))

    # ------------------------------------------------------------- form
    def _clear_form(self):
        while self.form.rowCount():
            self.form.removeRow(0)
        self._rows = []
        self.menu_fields.clear()
        self.cb_key.blockSignals(True)
        self.cb_key.clear()
        self.cb_key.blockSignals(False)

    def _build_form(self):
        self._clear_form()
        lyr = self.layer
        if lyr is None:
            return
        self._field_sig = tuple(f.name() for f in lyr.fields())
        hidden = self._hidden_names()
        fields = lyr.fields()
        first_edit = None
        for idx in range(fields.count()):
            f = fields.at(idx)
            if _hidden(lyr, idx):
                continue
            name = f.name()
            act = QAction(name, self.menu_fields)
            act.setCheckable(True)
            act.setChecked(name not in hidden)
            act.toggled.connect(lambda on, n=name: self._toggle_field(n, on))
            self.menu_fields.addAction(act)
            if name in hidden:
                continue
            kind = _kind(f)
            vmap = _value_map(lyr, idx)
            ro = _read_only(lyr, idx, name, kind)
            if vmap is not None:
                edit = QComboBox()
                edit.addItem("", "")
                for desc, val in vmap:
                    edit.addItem(desc, val)
                edit.setEnabled(not ro)
                edit.currentIndexChanged.connect(lambda *_: self._edited())
            else:
                edit = QLineEdit()
                edit.setReadOnly(ro)
                edit.setClearButtonEnabled(not ro)
                edit.textEdited.connect(lambda *_: self._edited())
                edit.returnPressed.connect(self._enter_pressed)
                if kind in ("int", "float"):
                    edit.setPlaceholderText("number")
            if ro:
                edit.setStyleSheet("background:#eceff1;color:#546e7a;")
            alias = f.alias() or name
            lab = QLabel(alias + " :")
            lab.setToolTip("%s (%s)" % (name, f.typeName()))
            self.form.addRow(lab, edit)
            self._rows.append({"idx": idx, "name": name, "kind": kind, "edit": edit, "orig": "", "map": vmap, "ro": ro})
            if first_edit is None and not ro:
                first_edit = name
            self.cb_key.addItem(name, name)
        # the "next empty" field: remembered per layer, else the first LPM / survey-like field, else first editable
        want = QSettings().value(_KEY % ("key/" + lyr.id()), "")
        i = self.cb_key.findData(want)
        if i < 0:
            for r in self._rows:
                if not r["ro"] and _KEY_RX.search(r["name"]):
                    i = self.cb_key.findData(r["name"])
                    break
        if i < 0 and first_edit:
            i = self.cb_key.findData(first_edit)
        if i >= 0:
            self.cb_key.blockSignals(True)
            self.cb_key.setCurrentIndex(i)
            self.cb_key.blockSignals(False)

    def _toggle_field(self, name, on):
        if self.layer is None:
            return
        self._save_pending(silent=True)
        names = self._hidden_names()
        (names.discard if on else names.add)(name)
        self._save_hidden(names)
        self._build_form()
        self._fid = None
        self._refresh()

    def _key_changed(self, *_):
        if self.layer is not None and self.cb_key.currentData():
            QSettings().setValue(_KEY % ("key/" + self.layer.id()), self.cb_key.currentData())

    # --------------------------------------------------------- selection
    def _selection_changed(self, *_):
        self._sel_timer.start()                  # one refresh even if QGIS emits several signals

    def _refresh(self):
        """Show the single selected polygon (saving the one we are leaving)."""
        if self._busy_refresh:
            return
        self._busy_refresh = True
        try:
            lyr = self.layer
            if lyr is None:
                return
            ids = list(lyr.selectedFeatureIds())
            if len(ids) == 1 and ids[0] == self._fid:
                return
            self._save_pending(silent=True)      # the polygon we leave is saved first
            self._fid = None
            self._set_form_enabled(False)
            if len(ids) == 0:
                self._fill_empty()
                self.lbl_layer.setText("<b>%s</b>" % lyr.name())
                self._show_message("Select a polygon (click it on the map) \u2013 its attributes appear here.")
            elif len(ids) > 1:
                self._fill_empty()
                self.lbl_layer.setText("<b>%s</b>" % lyr.name())
                self._show_message("%d polygons are selected \u2013 select just one to edit its attributes." % len(ids),
                                   WARN_CSS)
            else:
                self._load_feature(ids[0])
        finally:
            self._busy_refresh = False

    def _set_form_enabled(self, on):
        self.form_host.setEnabled(on)
        for b in (self.btn_save, self.btn_revert):
            b.setEnabled(on)

    def _fill_empty(self):
        self._loading = True
        for r in self._rows:
            self._set_widget(r, "")
            r["orig"] = ""
        self._loading = False

    def _set_widget(self, r, text):
        e = r["edit"]
        if isinstance(e, QComboBox):
            i = -1
            for k in range(e.count()):
                if _to_text(e.itemData(k)) == text:
                    i = k
                    break
            if i < 0 and text:                      # a value the map does not list: keep it visible
                e.addItem(text, text)
                i = e.count() - 1
            e.setCurrentIndex(max(i, 0))
        else:
            e.setText(text)
            e.setStyleSheet(e.styleSheet().replace("border:1px solid #d32f2f;", ""))

    def _widget_text(self, r):
        e = r["edit"]
        if isinstance(e, QComboBox):
            return _to_text(e.currentData())
        return e.text()

    def _load_feature(self, fid):
        lyr = self.layer
        feat = lyr.getFeature(fid)
        if not feat.isValid():
            return
        self._fid = fid
        self._loading = True
        for r in self._rows:
            t = _to_text(feat.attribute(r["idx"]))
            r["orig"] = t
            self._set_widget(r, t)
        self._loading = False
        self._set_form_enabled(True)
        self.lbl_layer.setText("<b>%s</b> &nbsp;\u2022&nbsp; feature id <b>%s</b>" % (lyr.name(), fid))
        self._show_message("Type the attributes. Enter saves; selecting the next polygon saves too.")
        self._focus_key()

    def _focus_key(self):
        """The cursor waits in the key field (LPM) so typing can start at once."""
        name = self.cb_key.currentData()
        for r in self._rows:
            if r["name"] == name and not r["ro"]:
                w = r["edit"]
                w.setFocus(Qt.FocusReason.OtherFocusReason)
                if isinstance(w, QLineEdit):
                    w.selectAll()
                return
        for r in self._rows:
            if not r["ro"]:
                r["edit"].setFocus(Qt.FocusReason.OtherFocusReason)
                return

    # -------------------------------------------------------------- edit
    def _dirty_rows(self):
        return [r for r in self._rows if not r["ro"] and self._widget_text(r) != r["orig"]]

    def _edited(self):
        if self._loading or self._fid is None:
            return
        n = len(self._dirty_rows())
        if n:
            self._show_message("Edited \u2013 press Enter (or select the next polygon) to save.", WARN_CSS)
        else:
            self._show_message("No changes.", INFO_CSS)

    def _enter_pressed(self):
        ok = self._save_pending(silent=False)
        if ok and self.chk_enter_next.isChecked():
            self.go_next_empty()

    def _save_clicked(self):
        self._save_pending(silent=False)

    def _revert(self):
        if self._fid is not None:
            fid = self._fid
            self._fid = None
            self._load_feature(fid)
            self._show_message("Reverted.", INFO_CSS)

    def _save_pending(self, silent=False):
        was, self._saving = self._saving, True
        try:
            return self._write_pending(silent)
        finally:
            self._saving = was

    def _write_pending(self, silent):
        """Write the typed changes of the shown polygon into the layer. Returns False when something did not fit."""
        lyr, fid = self.layer, self._fid
        if lyr is None or fid is None:
            return True
        dirty = self._dirty_rows()
        if not dirty:
            if not silent:
                self._show_message("Nothing to save \u2013 no changes.", INFO_CSS)
            return True
        changes, bad = [], []
        old_feat = lyr.getFeature(fid)
        for r in dirty:
            try:
                val = _from_text(self._widget_text(r), r["kind"])
            except (ValueError, TypeError) as ex:
                bad.append("%s (%s)" % (r["name"], ex))
                r["edit"].setStyleSheet(r["edit"].styleSheet() + "border:1px solid #d32f2f;")
                continue
            changes.append((r, val, old_feat.attribute(r["idx"])))
        if bad:
            msg = "Not saved \u2013 check: " + ", ".join(bad)
            self._show_message(msg, WARN_CSS)
            if silent:
                self.iface.messageBar().pushMessage("Bhoomi Mitra", msg, level=WARNING, duration=6)
            return False
        began_here = False
        if not lyr.isEditable():
            if not lyr.startEditing():
                self._show_message("This layer cannot be edited.", WARN_CSS)
                return False
            self._we_started = True
            began_here = True
        lyr.beginEditCommand("Bhoomi Mitra \u2013 attribute input")
        ok = True
        for r, val, old in changes:
            ok = lyr.changeAttributeValue(fid, r["idx"], val, old) and ok
        if not ok:
            lyr.destroyEditCommand()
            if began_here:
                lyr.rollBack()
                self._we_started = False
            self._show_message("Could not change the attributes of this polygon.", WARN_CSS)
            return False
        lyr.endEditCommand()
        to_file = False
        if self._we_started and self.chk_file.isChecked():
            to_file = self._commit()
            if to_file is None:
                return False
        fresh = lyr.getFeature(fid)
        self._loading = True
        for r, _val, _old in changes:
            r["orig"] = _to_text(fresh.attribute(r["idx"]))
        self._loading = False
        self._show_message("Saved \u2714" + (" (in the file)" if to_file else " (in the layer \u2013 save layer edits "
                                                                                 "to write the file)"), OK_CSS)
        return True

    def _commit(self):
        lyr = self.layer
        try:
            ok = lyr.commitChanges(False)           # write now, stay in edit mode for the next polygon
        except TypeError:
            ok = lyr.commitChanges()
            if ok:
                lyr.startEditing()
        if not ok:
            errs = "; ".join(lyr.commitErrors()[:2]) if hasattr(lyr, "commitErrors") else ""
            self._show_message("The file could not be written: %s" % errs, WARN_CSS)
            return None
        return True

    # -------------------------------------------------------- next empty
    def go_next_empty(self):
        lyr = self.layer
        key = self.cb_key.currentData()
        if lyr is None or not key:
            return
        if not self._save_pending(silent=False):
            return
        kidx = lyr.fields().indexOf(key)
        if kidx < 0:
            return
        req = QgsFeatureRequest().setSubsetOfAttributes([kidx])
        try:
            req.setFlags(QgsFeatureRequest.NoGeometry)
        except Exception as _exc:
            logging.getLogger(__name__).debug("%s", _exc)
        empty = []
        for f in lyr.getFeatures(req):
            v = f.attribute(kidx)
            if _to_text(v).strip() == "":
                empty.append(f.id())
        empty.sort()
        if not empty:
            self._show_message("Every polygon has \u2018%s\u2019 \u2714" % key, OK_CSS)
            return
        cur = self._fid if self._fid is not None else -10 ** 12
        target = next((i for i in empty if i > cur), empty[0])
        lyr.selectByIds([target])
        self._sel_timer.stop()
        self._refresh()
        self._show_on_map(target)
        self._show_message("%d polygon(s) still without \u2018%s\u2019." % (len(empty), key), INFO_CSS)

    def _show_on_map(self, fid):
        lyr = self.layer
        try:
            g = lyr.getFeature(fid).geometry()
            if g is None or g.isNull():
                return
            tr = QgsCoordinateTransform(lyr.crs(), self.canvas.mapSettings().destinationCrs(), QgsProject.instance())
            bb = tr.transformBoundingBox(g.boundingBox())
            if not self.canvas.extent().contains(bb):
                bb.scale(2.5)
                self.canvas.setExtent(bb)
                self.canvas.refresh()
            self.canvas.flashFeatureIds(lyr, [fid])
        except Exception as _exc:
            logging.getLogger(__name__).debug("%s", _exc)

    # ---------------------------------------------------------- pick tool
    def activate_pick(self):
        self.canvas.setMapTool(self._pick)

    def _pick_clicked(self, on):
        if on:
            self.activate_pick()
        else:
            try:
                self.canvas.unsetMapTool(self._pick)
            except Exception as _exc:
                logging.getLogger(__name__).debug("%s", _exc)

    # ------------------------------------------------------------ closing
    def _finish_edit_session(self):
        """Leave the layer as we found it: if this panel switched editing on and nothing is waiting, switch it off."""
        lyr = self.layer
        if lyr is None or not self._we_started:
            return
        try:
            if lyr.isEditable() and not lyr.isModified():
                lyr.commitChanges()
            elif lyr.isEditable():
                self.iface.messageBar().pushMessage(
                    "Bhoomi Mitra", "'%s' still has unsaved attribute edits \u2013 use Save Layer Edits." % lyr.name(),
                    level=WARNING, duration=8)
        except Exception as _exc:
            logging.getLogger(__name__).debug("%s", _exc)
        self._we_started = False

    def shutdown(self):
        try:
            self._sel_timer.stop()
            self._save_pending(silent=True)
            self._finish_edit_session()
            try:
                self.canvas.unsetMapTool(self._pick)
            except Exception as _exc:
                logging.getLogger(__name__).debug("%s", _exc)
            self._disconnect_layer()
            for sig, slot in self._conns:
                try:
                    sig.disconnect(slot)
                except Exception as _exc:
                    logging.getLogger(__name__).debug("%s", _exc)
            self._conns = []
        except Exception:
            QgsMessageLog.logMessage("attribute panel shutdown: %s" % traceback.format_exc(), "Bhoomi Mitra")

    def closeEvent(self, ev):
        self.shutdown()
        super().closeEvent(ev)
        self.closed.emit()
