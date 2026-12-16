# -*- coding: utf-8 -*-
"""Shared pieces of the survey dialogs ("Offset points on a base line").

* a local metric frame (azimuthal equidistant, centred on the first point) so that typed metre /
  link / chain values are true ground distances in any project CRS,
* preview drawing on the map canvas (rubber bands, markers) that is always cleaned up,
* writing the result to a new temporary layer or to an existing layer (one undoable edit).
"""
import logging
import traceback

from qgis.PyQt.QtCore import Qt
from qgis.PyQt.QtGui import QColor
from qgis.PyQt.QtWidgets import (QComboBox, QDialog, QDoubleSpinBox, QFrame, QGridLayout, QLabel, QPushButton,
                                 QToolButton)
from qgis.core import (QgsCoordinateReferenceSystem, QgsCoordinateTransform, QgsFeature, QgsGeometry,
                       QgsMessageLog, QgsPointXY, QgsProject, QgsVectorLayer, QgsWkbTypes)
from qgis.gui import QgsRubberBand, QgsVertexMarker
from .canvas_items import TrackedBand, TrackedMarker

from . import offsetcalc as oc
from .edit_session import CRITICAL, EditSession, INFO, SUCCESS, WARNING
from .splitter_core import GEOM_LINE, GEOM_POINT, GEOM_POLYGON
from .ui_kit import remember_choice

TAG_KEY = "acre_polygon_splitter/survey_layer"
GEOM_OF = {"point": GEOM_POINT, "line": GEOM_LINE, "polygon": GEOM_POLYGON}
URI_OF = {"point": "Point", "line": "LineString", "polygon": "Polygon"}

try:
    MK_CIRCLE, MK_BOX, MK_X, MK_CROSS = (QgsVertexMarker.ICON_CIRCLE, QgsVertexMarker.ICON_BOX,
                                         QgsVertexMarker.ICON_X, QgsVertexMarker.ICON_CROSS)
except AttributeError:
    _I = QgsVertexMarker.IconType
    MK_CIRCLE, MK_BOX, MK_X, MK_CROSS = _I.ICON_CIRCLE, _I.ICON_BOX, _I.ICON_X, _I.ICON_CROSS

GREEN, RED, ORANGE, BLUE, CYAN, YELLOW = (QColor(46, 125, 50), QColor(198, 40, 40), QColor(255, 120, 0),
                                          QColor(30, 90, 200), QColor(0, 150, 200), QColor(255, 215, 0))


def log(title, msg):
    QgsMessageLog.logMessage(msg, title)


def make_frame(src_crs, origin):
    """Local metric CRS centred on `origin` (a QgsPointXY in src_crs).  Raises on failure."""
    wgs = QgsCoordinateReferenceSystem("EPSG:4326")
    ll = QgsCoordinateTransform(src_crs, wgs, QgsProject.instance()).transform(origin)
    proj = ("+proj=aeqd +lat_0=%.9f +lon_0=%.9f +x_0=0 +y_0=0 +datum=WGS84 +units=m +no_defs"
            % (ll.y(), ll.x()))
    crs = QgsCoordinateReferenceSystem()
    for name in ("createFromProj", "createFromProj4"):
        fn = getattr(crs, name, None)
        if fn is not None:
            fn(proj)
            if crs.isValid():
                break
    if not crs.isValid():
        raise RuntimeError("could not create the local metric frame")
    return crs


def xform(src, dst):
    return QgsCoordinateTransform(src, dst, QgsProject.instance())


def fmt_len(m):
    """'20.117 m = 100.00 lk = 1.0000 ch'"""
    return "%.3f m = %.2f lk (Gunter) = %.2f ml (metric) = %.4f ch" % (
        m, oc.m_to_links(m), oc.m_to_metric_links(m), oc.from_m(m, oc.CHAINS))


def fmt_area(m2):
    return "%.3f m² = %.3f acre = %.3f ha" % (m2, m2 / oc.ACRE_M2, m2 / 10000.0)


class LockButton(QToolButton):
    """Padlock beside an input (like QGIS' Advanced Digitizing panel): locked = the value is kept."""

    def __init__(self, tip=""):
        super().__init__()
        self.setCheckable(True)
        self.setAutoRaise(True)
        self.setText("\U0001F513")
        self.setToolTip(tip)
        self.setFixedSize(28, 26)
        self.setStyleSheet("QToolButton:checked { background: #ffd54f; border: 1px solid #c79100; "
                           "border-radius: 3px; }")
        self.toggled.connect(lambda on: self.setText("\U0001F512" if on else "\U0001F513"))


class AdvPanel(QFrame):
    """Compact input panel in the style of QGIS' Advanced Digitizing panel:
    a bold letter, the input and a padlock on every row (d, a, x, y ...)."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFrameShape(QFrame.Shape.StyledPanel)
        self.setStyleSheet("AdvPanel { background: palette(window); }")
        self._grid = QGridLayout(self)
        self._grid.setContentsMargins(6, 4, 6, 4)
        self._grid.setHorizontalSpacing(6)
        self._grid.setVerticalSpacing(3)
        self._grid.setColumnStretch(1, 1)
        self._n = 0
        self.rows = {}

    def add_row(self, key, letter, widget, tip="", lock_tip="", lockable=True):
        """Add `widget` on its own row.  Returns the padlock button (None when lockable is False)."""
        lb = QLabel("<b>%s</b>" % letter)
        lb.setToolTip(tip)
        lb.setMinimumWidth(18)
        lb.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        self._grid.addWidget(lb, self._n, 0)
        self._grid.addWidget(widget, self._n, 1)
        lock = None
        if lockable:
            lock = LockButton(lock_tip or "Lock: keep this value for the next entry")
            self._grid.addWidget(lock, self._n, 2)
        self._n += 1
        self.rows[key] = (lb, widget, lock)
        return lock

    def locked(self, key):
        lk = self.rows[key][2]
        return bool(lk is not None and lk.isChecked())



def no_default(*buttons):
    """Enter in an input field must never trigger a dialog button by accident."""
    for b in buttons:
        b.setAutoDefault(False)
        b.setDefault(False)


def tidy_float(v, decimals=6):
    s = ("%.*f" % (decimals, v)).rstrip("0").rstrip(".")
    return s if s not in ("", "-0") else "0"


class SurveyDialog(QDialog):
    """Common behaviour: unit handling, map-tool hand-over, preview items, output layers."""
    TITLE = "Bhoomi Mitra"
    PAGE_W = 560

    def __init__(self, iface, parent=None):
        super().__init__(parent)
        self.iface = iface
        self.canvas = iface.mapCanvas()
        self.setModal(False)
        self.setWindowTitle(self.TITLE)
        self.unit = oc.METRIC
        self._busy = False
        self._bands = {}
        self._markers = []
        self._closed = False             # a closed window must never draw again (it would leave things on the map)
        self._frame_crs = None
        self._prev_tool = None
        self._tools = ()
        self._mem_ids = {}
        from . import unit_pref
        unit_pref.install_shortcut(self, lambda t: self.iface.messageBar().pushMessage(self.TITLE, t, level=INFO,
                                                                                      duration=3))

    # ---- widgets -------------------------------------------------------------
    @staticmethod
    def unit_combo():
        cb = QComboBox()
        for u in oc.UNIT_ORDER:
            cb.addItem(oc.UNIT_NAME[u], u)
        cb.setToolTip("Type measurements in meters, Gunter's links (1 lk = 0.201168 m), metric links "
                      "(1 ml = 0.2 m; a different unit) or Gunter's chains (1 ch = 100 lk = 20.1168 m). "
                      "Everything is converted to meters for plotting; the equivalent values are shown at once.")
        remember_choice(cb, "length_unit")
        return cb

    @staticmethod
    def spin(lo, hi, tip, decimals=4):
        s = QDoubleSpinBox()
        s.setDecimals(decimals)
        s.setRange(lo, hi)
        s.setSingleStep(1.0)
        s.setToolTip(tip)
        s.setKeyboardTracking(True)            # live: the preview follows every keystroke
        s.setMinimumWidth(110)
        return s

    @staticmethod
    def note(text="", color=None):
        lb = QLabel(text)
        lb.setWordWrap(True)
        lb.setTextFormat(Qt.TextFormat.RichText)
        if color:
            lb.setStyleSheet("color: %s;" % color)
        return lb

    @staticmethod
    def button(text, tip="", checkable=False):
        b = QPushButton(text)
        b.setToolTip(tip)
        b.setCheckable(checkable)
        b.setAutoDefault(False)
        b.setDefault(False)
        if checkable:
            from .ui_kit import TOGGLE_QSS
            b.setStyleSheet(TOGGLE_QSS)
        return b

    def set_unit_suffix(self, *spins):
        for sp in spins:
            sp.setSuffix(" " + oc.UNIT_LABEL[self.unit])

    # ---- messages --------------------------------------------------------------
    def status(self, text, level=INFO, label=None):
        self.iface.messageBar().pushMessage(self.TITLE, text, level=level, duration=6)
        if label is not None:
            label.setText(text)

    # ---- map tools --------------------------------------------------------------
    def use_tool(self, tool):
        if self.canvas.mapTool() not in self._tools:
            self._prev_tool = self.canvas.mapTool()
        self.canvas.setMapTool(tool)

    def release_tool(self, tool):
        try:
            if self.canvas.mapTool() is tool:
                if self._prev_tool is not None and self._prev_tool not in self._tools:
                    self.canvas.setMapTool(self._prev_tool)
                else:
                    self.canvas.unsetMapTool(tool)
        except Exception as _exc:
            logging.getLogger(__name__).debug("%s", _exc)

    # ---- preview ---------------------------------------------------------------
    def band(self, name, color, width, geom_type=GEOM_LINE, dash=False):
        b = self._bands.get(name)
        try:
            detached = b is None or b.scene() is None
        except Exception:
            detached = True
        if detached:
            b = TrackedBand(self.canvas, geom_type)
            b.setColor(color)
            b.setWidth(width)
            if geom_type == GEOM_POLYGON:
                fill = QColor(color)
                fill.setAlpha(60)
                try:
                    b.setFillColor(fill)
                except Exception as _exc:
                    logging.getLogger(__name__).debug("%s", _exc)
            if dash:
                try:
                    b.setLineStyle(Qt.PenStyle.DashLine)
                except Exception as _exc:
                    logging.getLogger(__name__).debug("%s", _exc)
            self._bands[name] = b
        return b

    def _to_canvas_xf(self):
        return xform(self._frame_crs, self.canvas.mapSettings().destinationCrs())

    def draw_lines(self, name, lines, color, width=3, dash=False):
        """lines: list of [(x, y), ...] in frame metres."""
        if self._closed:
            return
        b = self.band(name, color, width, GEOM_LINE, dash)
        b.reset(GEOM_LINE)
        lines = [ln for ln in lines if ln and len(ln) >= 2]
        if lines and self._frame_crs is not None:
            g = QgsGeometry.fromMultiPolylineXY([[QgsPointXY(x, y) for x, y in ln] for ln in lines])
            g.transform(self._to_canvas_xf())
            b.setToGeometry(g, None)

    def draw_ring(self, name, ring, color, width=3):
        """ring: [(x, y), ...] frame metres, not closed."""
        if self._closed:
            return
        b = self.band(name, color, width, GEOM_POLYGON)
        b.reset(GEOM_POLYGON)
        if ring and len(ring) >= 3 and self._frame_crs is not None:
            g = QgsGeometry.fromPolygonXY([[QgsPointXY(x, y) for x, y in ring + [ring[0]]]])
            g.transform(self._to_canvas_xf())
            b.setToGeometry(g, None)

    def add_marker(self, xy, icon, color, size=12, pen=3):
        if self._frame_crs is None or self._closed:
            return
        m = TrackedMarker(self.canvas)
        m.setIconType(icon)
        m.setIconSize(size)
        m.setPenWidth(pen)
        m.setColor(color)
        m.setCenter(self._to_canvas_xf().transform(QgsPointXY(xy[0], xy[1])))
        self._markers.append(m)

    def clear_markers(self):
        for m in self._markers:
            try:
                self.canvas.scene().removeItem(m)
            except Exception as _exc:
                logging.getLogger(__name__).debug("%s", _exc)
        self._markers = []

    def clear_preview(self):
        for name, b in self._bands.items():
            b.reset(GEOM_POLYGON if name.startswith("poly") else GEOM_LINE)
        self.clear_markers()

    def remove_preview_items(self):
        self.clear_markers()
        for b in self._bands.values():
            try:
                self.canvas.scene().removeItem(b)
            except Exception as _exc:
                logging.getLogger(__name__).debug("%s", _exc)
        self._bands = {}

    # ---- output layers -----------------------------------------------------------
    def fill_layer_combo(self, cb, kind, new_text):
        cur = cb.currentData()
        active = self.iface.activeLayer()
        cb.blockSignals(True)
        cb.clear()
        cb.addItem(new_text, None)
        for lyr in QgsProject.instance().mapLayers().values():
            if (isinstance(lyr, QgsVectorLayer) and QgsWkbTypes.geometryType(lyr.wkbType()) == GEOM_OF[kind]
                    and (not lyr.customProperty(TAG_KEY) or lyr is active)):
                cb.addItem(lyr.name(), lyr.id())
        i = cb.findData(cur) if cur is not None else -1
        if i < 0 and isinstance(active, QgsVectorLayer) and QgsWkbTypes.geometryType(active.wkbType()) == GEOM_OF[kind]:
            i = cb.findData(active.id())
        cb.setCurrentIndex(max(i, 0))
        cb.blockSignals(False)

    def output_layer(self, target_id, kind, crs, name, fields):
        """The chosen existing layer, or our own temporary layer for `kind` (created when missing)."""
        if target_id:
            return QgsProject.instance().mapLayer(target_id)
        tag = "%s/%s" % (type(self).__name__, kind)
        lyr = QgsProject.instance().mapLayer(self._mem_ids.get(tag, ""))
        if lyr is None:
            for cand in QgsProject.instance().mapLayers().values():
                if cand.customProperty(TAG_KEY) == tag and isinstance(cand, QgsVectorLayer):
                    lyr = cand
                    break
        if lyr is None:
            lyr = QgsVectorLayer("%s?field=%s" % (URI_OF[kind], fields), name, "memory")
            lyr.setCrs(crs)
            lyr.setCustomProperty(TAG_KEY, tag)
            QgsProject.instance().addMapLayer(lyr)
        self._mem_ids[tag] = lyr.id()
        return lyr

    def write_features(self, layer, target_is_new, geoms_attrs, title):
        """geoms_attrs: [(QgsGeometry in layer CRS, {field: value}), ...].  Returns the count or 0."""
        feats = []
        for g, attrs in geoms_attrs:
            if QgsWkbTypes.isMultiType(layer.wkbType()):
                g.convertToMultiType()
            f = QgsFeature(layer.fields())
            f.setGeometry(g)
            for name, v in attrs.items():
                idx = layer.fields().lookupField(name)
                if idx >= 0:
                    f.setAttribute(idx, v)
            feats.append(f)
        if not feats:
            return 0
        if target_is_new:
            res = layer.dataProvider().addFeatures(feats)
            ok = res[0] if isinstance(res, tuple) else res
            layer.updateExtents()
            layer.triggerRepaint()
        else:
            sess = EditSession(layer, title)
            if not sess.begin():
                self.status("Could not switch %s to edit mode." % layer.name(), CRITICAL)
                return 0
            ok = all(layer.addFeature(f) for f in feats)
            sess.end(ok)
        if not ok:
            self.status("Could not add the features to %s." % layer.name(), CRITICAL)
            return 0
        self.status("Created %d feature(s) in “%s”%s." % (
            len(feats), layer.name(), "" if target_is_new else " (Ctrl+Z undoes; save the layer edits)"), SUCCESS)
        return len(feats)

    # ---- lifecycle -----------------------------------------------------------------
    def cleanup(self):
        """Overridden / extended by the dialogs: release tools, remove preview items."""
        for t in self._tools:
            try:
                if self.canvas.mapTool() is t:
                    self.canvas.unsetMapTool(t)
            except Exception as _exc:
                logging.getLogger(__name__).debug("%s", _exc)
        self.remove_preview_items()

    def done(self, r):                      # close button, Esc and the window's X all end up here
        self._closed = True
        try:
            self.cleanup()
        except Exception:
            log(self.TITLE, traceback.format_exc())
        super().done(r)

    def showEvent(self, ev):
        self._closed = False
        try:
            from .ui_kit import add_brand
            add_brand(self)
        except Exception as _exc:
            logging.getLogger(__name__).debug("%s", _exc)
        super().showEvent(ev)
