import logging
# -*- coding: utf-8 -*-
import math
import os
import traceback

from qgis.PyQt.QtCore import QSettings, QSize, Qt, QTimer
from qgis.PyQt.QtGui import QIcon
from qgis.PyQt.QtWidgets import QMenu, QMessageBox, QToolButton
try:                                    # Qt5 keeps QAction in QtWidgets, Qt6 (QGIS 4) in QtGui
    from qgis.PyQt.QtGui import QAction, QActionGroup
except ImportError:
    from qgis.PyQt.QtWidgets import QAction, QActionGroup
from qgis.core import (Qgis, QgsCoordinateTransform, QgsMessageLog, QgsProject,
                       QgsVectorLayer, QgsWkbTypes)

from . import canvas_items
from .direction_tool import DirectionTool
from .splitter_core import GEOM_LINE, GEOM_POINT, GEOM_POLYGON, UNITS, SplitError, split_feature
from .splitter_dialog import SplitterDialog
from .safety import safe_slot
from .ui_kit import BASE_QSS, add_banner, busy_cursor, install_theme, remove_theme

TITLE = "Bhoomi Mitra"
ERRORS_STEPS = ("<b>1.</b> The errors are listed automatically. &nbsp; <b>2.</b> Click a row to see it on the map. "
                "&nbsp; <b>3.</b> Press <b>Fix all automatically</b> (or fix one by one). Ctrl+Z undoes.")

try:  # scoped enums on new QGIS, flat ones on old
    _ML = Qgis.MessageLevel
    INFO, WARNING, CRITICAL, SUCCESS = _ML.Info, _ML.Warning, _ML.Critical, _ML.Success
except AttributeError:
    INFO, WARNING, CRITICAL, SUCCESS = Qgis.Info, Qgis.Warning, Qgis.Critical, Qgis.Success


# Which tools make sense for the layer that is active in the Layers panel.
#   "polygon" / "line" / "point" = that kind of vector layer, "none" = no layer or a raster / other layer.
_P, _L, _PT, _N = "polygon", "line", "point", "none"
LAYER_RULES = {
    "Split": ((_P,), "a polygon layer"),
    "Ridge split": ((_P,), "a polygon layer"),
    "Click polygon": ((_P,), "a polygon layer"),
    "Merge": ((_P,), "a polygon layer"),
    "Clean nodes": ((_P,), "a polygon layer"),
    "Node check": ((_P,), "a polygon layer"),
    "Fix errors": ((_P,), "a polygon layer"),
    "Match extents": ((_P,), "a polygon layer"),
    "Recover WKT": ((_P,), "a polygon layer"),
    "Print setup": ((_P,), "a polygon layer"),
    "Attribute input": ((_P, _L, _PT), "a vector layer"),
    "LPM numbering": ((_P,), "a polygon layer"),
    "Attribute labels": ((_P, _L, _N), "a polygon or line layer (or no layer)"),
    "Attribute search": ((_P, _L, _PT, _N), "any vector layer (or no layer)"),
    "Move": ((_P, _L, _PT), "a point, line or polygon layer"),
    "Mirror": ((_P, _L, _PT), "a point, line or polygon layer"),
    "Offset": ((_P, _L, _PT), "a point, line or polygon layer"),
    "Chainage": ((_L, _PT, _N), "a line or point layer (or no layer)"),
    "Super explode": ((_L,), "a line layer"),
    "Point": ((_PT, _N), "a point layer (or no layer)"),
    "Line": ((_L, _N), "a line layer (or no layer)"),
    "Circle": ((_P, _L, _N), "a polygon or line layer (or no layer)"),
    "Shape": ((_P, _L, _N), "a polygon or line layer (or no layer)"),
    "Triangle": ((_P, _L, _N), "a polygon or line layer (or no layer)"),
}


class PolygonSplitterPlugin:
    def __init__(self, iface):
        self.iface = iface
        self.canvas = iface.mapCanvas()
        self.actions = []
        self.toolbar = None
        self.dig_toolbar = None
        self._dig = None
        self._onscreen_dig = None
        self._ruled = []
        self.dialog = None
        self.tool = None
        self.prev_tool = None
        self._tool_dialogs = []
        self._unique_dialogs = {}
        self._menu_actions = []
        self._unit_act = None
        self._unit_items = {}
        self._snap_act = None
        self._snap_items = {}
        self._wait = None
        self._attr_dock = None
        self._attr_act = None
        self._fill_tool = None
        self._fill_act = None
        self._fill_menu = None
        self._proj_slot = None

    # ---- QGIS plugin API ------------------------------------------------
    def _icon(self, name):
        return QIcon(os.path.join(os.path.dirname(__file__), name))

    def _add(self, text, icon, slot, tip, toolbar=None, on_toolbar=True):
        act = QAction(self._icon(icon), text, self.iface.mainWindow())
        act.setToolTip("<b>%s</b><br>%s" % (text, tip))
        act.setStatusTip(tip)
        _safe = safe_slot(text, slot)
        act.triggered.connect(lambda *_: _safe())
        self._ruled.append((act, text, tip))
        if on_toolbar:
            (toolbar or self.toolbar).addAction(act)
        self.iface.addPluginToMenu("&" + TITLE, act)
        self.actions.append(act)
        return act

    def initGui(self):
        self._theme_filter = install_theme()          # same Bhoomi Mitra look + logo header on every window
        self.toolbar = self.iface.addToolBar(TITLE)
        self.toolbar.setObjectName("PolygonSplitterToolbar")
        # compact icon-only toolbar so all tools fit in one narrow row (hover shows full tooltip)
        self.toolbar.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonIconOnly)
        self.toolbar.setIconSize(QSize(26, 26))      # slightly smaller icons (was 32)
        # --- branding: the Bhoomi Mitra logo opens the Quick guide / About ---
        self._add("Bhoomi Mitra", "icon_bhoomi_mitra.png", self.run_help,
                  "Bhoomi Mitra – Revenue Survey tools. Click for the quick guide (what every button does).")
        self.toolbar.addSeparator()
        # --- cut and join ---
        self._add("Split", "icon.svg", self.run,
                  "Cut the selected polygon into equal or unequal parts (3 equal plots, 1 : 2 ...). "
                  "First select the polygon.")
        self._add("Ridge split", "icon_ridge.svg", self.run_ridge,
                  "Cut the selected polygon along a line you draw on the map, straight or curved. Drag the points "
                  "to adjust it and watch the areas change live. No need to select the polygon.")
        self._fill_act = self._add(
            "Click polygon", "icon_clickfill.svg", self.run_boundary_fill,
            "Make a polygon by ONE click inside a closed line boundary - no need to trace the corners. "
            "Keep the POLYGON layer active; the boundary line layer is chosen only once (arrow = change it). "
            "Right-click or Esc to stop.")
        self._fill_act.setCheckable(True)
        self._fill_menu = QMenu(self.iface.mainWindow())
        self._fill_layer_act = self._fill_menu.addAction("Boundary line layer...")
        self._fill_layer_act.triggered.connect(lambda *_: self.choose_boundary_layer())
        self._fill_menu.addSeparator()
        self._fill_mode_acts = {}
        _grp = QActionGroup(self._fill_menu)
        for _m, _t in (("single", "One click = one polygon (default)"),
                       ("box", "Box = all closed areas inside a dragged box")):
            _a = self._fill_menu.addAction(_t)
            _a.setCheckable(True)
            _grp.addAction(_a)
            _a.triggered.connect(lambda *_, m=_m: self.set_boundary_mode(m))
            self._fill_mode_acts[_m] = _a
        self._fill_menu.addSeparator()
        self._fill_gap_act = self._fill_menu.addAction("Gap to close...")
        self._fill_gap_act.triggered.connect(lambda *_: self.choose_boundary_gap())
        self._fill_menu.aboutToShow.connect(self._refresh_fill_menu)
        self._fill_act.setMenu(self._fill_menu)
        try:
            self.toolbar.widgetForAction(self._fill_act).setPopupMode(QToolButton.ToolButtonPopupMode.MenuButtonPopup)
        except Exception as _exc:
            logging.getLogger(__name__).debug("%s", _exc)
        self._add("Merge", "icon_merge.svg", self.run_merge,
                  "Join the selected neighbouring polygons into one. You choose whose attributes are kept. "
                  "First select 2 or more polygons.")
        self.toolbar.addSeparator()
        # --- check and clean (grouped into compact dropdown) ---
        a_clean = self._add("Clean nodes", "icon_nodes.svg", self.run_nodes,
                            "Remove duplicate and unnecessary corner points of polygons.", on_toolbar=False)
        a_nchk = self._add("Node check", "icon_nodecheck.svg", self.run_nodecheck,
                           "Find corner points closer than 0.61 m (Bhunaksha rejects them) and fix them.",
                           on_toolbar=False)
        a_topo = self._add("Fix errors", "icon_topology.svg", self.run_topology,
                           "Fix gaps, overlaps, edges that do not match and broken (invalid) polygon shapes.")
        cmenu = QMenu(self.iface.mainWindow())
        cmenu.addAction(a_nchk)
        cmenu.addAction(a_clean)
        a_topo.setMenu(cmenu)
        try:
            self.toolbar.widgetForAction(a_topo).setPopupMode(QToolButton.ToolButtonPopupMode.MenuButtonPopup)
        except Exception as _exc:
            logging.getLogger(__name__).debug("%s", _exc)
        self._add("Match extents", "icon_extent.svg", self.run_extent,
                  "Make the 3-decimal extents of all polygons add up exactly to the total extent.")
        self.toolbar.addSeparator()
        # --- survey and recovery ---
        self._add("Chainage", "icon_chainage.svg", self.run_chainage,
                  "Measure a clicked point (chainage along a line + offset sideways) or place a point from typed "
                  "distances.")
        self._add("Super explode", "icon_explode.svg", self.run_explode,
                  "Break lines at EVERY vertex and EVERY joint (crossings, T-junctions, line ends) - in the same "
                  "layer or together with other layers - so no line error is left.")
        for _n, _i, _t, _d in (
                ("Move", "icon_move.svg", 0, "Move the selected points, lines or polygons (type distances or click two "
                                              "snapped points)."),
                ("Mirror", "icon_mirror.svg", 1, "Mirror the selected points, lines or polygons about an axis "
                                                 "(click two snapped points)."),
                ("Offset", "icon_offset.svg", 2, "Offset the selected line or polygon sideways by a typed distance.")):
            self._add(_n, _i, lambda t=_t: self.run_transform(t), _d)
        self._add("Import WKT", "icon_import.svg", self.run_import_wkt,
                  "Make a NEW polygon layer from WKT text kept in an Excel (.xlsx) or CSV file - no layer needed.")
        self._add("Recover WKT", "icon_recover.svg", self.run_recover,
                  "Rebuild missing polygons from the WKT text in the attribute table, onto the same records.")
        self._add("Print setup", "icon_print.svg", self.run_print,
                  "Make the Bhunaksha-style land parcel sheet (map, node table, header, QR) for one or many LPMs "
                  "of the polygon layer, as a print layout and PDF.")
        self._attr_dock = None
        self._attr_act = self._add("Attribute input", "icon_attr_input.svg", self.run_attr_input,
                                   "Open the attribute panel once and keep it open: select a polygon (just click it) "
                                   "and its attributes appear - type the LPM, press Enter, click the next polygon. "
                                   "Click again (or close the panel) to finish.")
        self._attr_act.setCheckable(True)
        try:
            self.iface.registerMainWindowAction(self._attr_act, "Ctrl+Alt+A")
        except Exception as _exc:
            logging.getLogger(__name__).debug("%s", _exc)
        self._add("LPM numbering", "icon_lpm.svg", self.run_lpm,
                  "Number the polygons: automatic from the north-west to the south-east corner, by clicking "
                  "1, 2, 3 ..., or survey number by survey number. No gaps, no repeats, with Undo / Redo.")
        a_lbl = self._add("Attribute labels", "icon_labels.svg", self.run_labels,
                          "Multi-line coloured labels from the attributes (NULLs skipped). Tick an attribute - "
                          "the label shows on the map at once. Keyboard: Ctrl+Alt+L")
        a_srch = self._add("Attribute search", "icon_search.svg", self.run_search,
                           "Search every layer and attribute as you type; Enter / arrow keys zoom and flash. "
                           "Keyboard: Ctrl+Alt+F")
        for _a, _k in ((a_lbl, "Ctrl+Alt+L"), (a_srch, "Ctrl+Alt+F")):
            try:                                 # changeable in Settings > Keyboard Shortcuts
                self.iface.registerMainWindowAction(_a, _k)
            except Exception as _exc:
                logging.getLogger(__name__).debug("%s", _exc)
        self._add_unit_button()
        self._add_snap_button()
        self.toolbar.addSeparator()
        # --- Direct on-screen drawing buttons (no dialog box; Enter locks values) ---
        for _mode, _name, _tip in (
            ("point", "Point", "Click on the map to place points (or type distance/angle on screen)."),
            ("line", "Line", "Click points on the map, type distance + Enter to lock, right-click to finish."),
            ("circle", "Circle", "Click centre, type radius + Enter (or click edge) to form a circle in the active layer."),
            ("shape", "Shape", "Click corner, type L W + Enter (or click opposite corner) to form a rectangle in the active layer."),
            ("triangle", "Triangle", "Click A and B, then type distances from A and B + Enter (or click C) directly on the map."),
        ):
            self._add(_name, "icon_dig_%s.svg" % _mode, lambda m=_mode: self.run_onscreen_draw(m), _tip)
        dig_dlg_act = QAction("Digitize window (coordinates / regular polygon)...", self.iface.mainWindow())
        dig_dlg_act.triggered.connect(lambda *_: self.run_digitize())
        self.iface.addPluginToMenu("&" + TITLE, dig_dlg_act)
        self._menu_actions.append(dig_dlg_act)
        clear_act = QAction("Clear leftover drawings from the map", self.iface.mainWindow())
        clear_act.triggered.connect(lambda *_: self.clear_leftovers())
        self.iface.addPluginToMenu("&" + TITLE, clear_act)
        self._menu_actions.append(clear_act)
        try:
            self.iface.mapCanvas().mapToolSet.connect(self._tool_set)
        except Exception as _exc:
            logging.getLogger(__name__).debug("%s", _exc)
        try:                                     # tools follow the active layer: polygon tools for polygons, ...
            self.iface.currentLayerChanged.connect(self._update_actions)
            QgsProject.instance().layersAdded.connect(self._update_actions)
            QgsProject.instance().layersRemoved.connect(self._update_actions)
        except Exception as _exc:
            logging.getLogger(__name__).debug("%s", _exc)
        self._update_actions()
        QTimer.singleShot(1500, self._upgrade_labels)
        def _proj_slot(*_):
            QTimer.singleShot(1500, self._upgrade_labels)
        self._proj_slot = _proj_slot
        try:
            self.iface.projectRead.connect(self._proj_slot)
        except Exception as _exc:
            logging.getLogger(__name__).debug("%s", _exc)

    def _upgrade_labels(self, *_):
        """Labels made by earlier versions: show on the visible part of a polygon when zoomed in."""
        if self.toolbar is None:                 # plugin already unloaded
            return
        try:
            from .label_centroid import upgrade_layer
            for lyr in QgsProject.instance().mapLayers().values():
                upgrade_layer(lyr)
        except Exception as _exc:
            logging.getLogger(__name__).debug("%s", _exc)

    # ---- one length unit for the whole plugin ------------------------------------
    def _add_unit_button(self):
        """Toolbar button 'Units: m': a click steps meters -> Gunter's links -> metric links; the small arrow
        opens a list to pick one directly.  Ctrl+Alt+U does the same click from the keyboard."""
        from . import offsetcalc as oc
        from . import unit_pref
        mw = self.iface.mainWindow()
        act = QAction(self._icon("icon_units.svg"), "Units", mw)
        act.setObjectName("PolygonSplitterUnits")
        menu = QMenu(mw)
        grp = QActionGroup(menu)
        grp.setExclusive(True)
        self._unit_items = {}
        for u in oc.QUICK_UNITS:
            a = QAction(oc.UNIT_NAME[u], menu)
            a.setCheckable(True)
            grp.addAction(a)
            menu.addAction(a)
            a.triggered.connect(lambda _c=False, u=u: self._pick_unit(u))
            self._unit_items[u] = a
        act.setMenu(menu)
        act.triggered.connect(lambda *_: self._cycle_unit())
        self.toolbar.addAction(act)
        try:
            btn = self.toolbar.widgetForAction(act); btn.setPopupMode(QToolButton.ToolButtonPopupMode.MenuButtonPopup); btn.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        except Exception as _exc:
            logging.getLogger(__name__).debug("%s", _exc)
        self.iface.addPluginToMenu("&" + TITLE, act)
        try:                                     # appears in Settings > Keyboard Shortcuts, where it can be changed
            self.iface.registerMainWindowAction(act, unit_pref.SHORTCUT)
        except Exception as _exc:
            logging.getLogger(__name__).debug("%s", _exc)
        self._unit_act = act
        unit_pref.bus.changed.connect(self._refresh_unit_button)
        self._refresh_unit_button()

    def _refresh_unit_button(self, *_):
        from . import offsetcalc as oc
        from . import unit_pref
        act = self._unit_act
        if act is None:
            return
        u = unit_pref.get_unit()
        try:
            act.setText("Units: %s" % oc.UNIT_LABEL[u])
            tip = ("Length unit for every tool: <b>%s</b>.<br>Click = next unit (meters, Gunter's links, metric "
                   "links). Arrow = choose.<br>Keyboard: %s" % (unit_pref.describe(u), unit_pref.SHORTCUT))
            act.setToolTip(tip)
            act.setStatusTip("Length unit: %s" % unit_pref.describe(u))
            for k, a in self._unit_items.items():
                a.setChecked(k == u)
        except RuntimeError as _exc:
            logging.getLogger(__name__).debug("%s", _exc)

    def _cycle_unit(self):
        from . import unit_pref
        self._msg("Length unit: %s" % unit_pref.describe(unit_pref.cycle_unit()), duration=3)

    def _pick_unit(self, u):
        from . import unit_pref
        unit_pref.set_unit(u)
        self._msg("Length unit: %s" % unit_pref.describe(u), duration=3)

    # ---- ONE snapping button for the whole plugin ----------------------------------
    def _add_snap_button(self):
        """Toolbar button 'Snap': a click switches snapping on / off, the arrow opens the list of snap types
        (End, Mid, Cross, Near, Perp, Centre) and Ortho.  Every tool of the plugin uses these settings."""
        from . import osnap
        from .ui_kit import SnapBar
        mw = self.iface.mainWindow()
        act = QAction(self._icon("icon_snap.svg"), "Snap", mw)
        act.setObjectName("PolygonSplitterSnap")
        menu = QMenu(mw)
        self._snap_items = {}
        a = QAction("Snapping on", menu)
        a.setCheckable(True)
        a.toggled.connect(lambda on: osnap.settings.set_enabled(on))
        menu.addAction(a)
        self._snap_items["_on"] = a
        menu.addSeparator()
        for key, text, tip in SnapBar.BUTTONS:
            q = QAction(text.replace("\u25a1 ", "").replace("\u25b3 ", "").replace("\u2715 ", "")
                        .replace("\u29d6 ", "").replace("\u22a5 ", "").replace("\u25cb ", "") + " \u2013 " + tip, menu)
            q.setCheckable(True)
            q.toggled.connect(lambda on, k=key: osnap.settings.set_mode(k, on))
            menu.addAction(q)
            self._snap_items[key] = q
        menu.addSeparator()
        o = QAction("Ortho (0\u00b0 / 90\u00b0 while drawing)", menu)
        o.setCheckable(True)
        o.toggled.connect(lambda on: osnap.settings.set_ortho(on))
        menu.addAction(o)
        self._snap_items["_ortho"] = o
        act.setMenu(menu)
        act.triggered.connect(lambda *_: osnap.settings.set_enabled(not osnap.settings.enabled))
        self.toolbar.addAction(act)
        try:
            btn = self.toolbar.widgetForAction(act); btn.setPopupMode(QToolButton.ToolButtonPopupMode.MenuButtonPopup); btn.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        except Exception as _exc:
            logging.getLogger(__name__).debug("%s", _exc)
        self.iface.addPluginToMenu("&" + TITLE, act)
        try:
            self.iface.registerMainWindowAction(act, "F3")
        except Exception as _exc:
            logging.getLogger(__name__).debug("%s", _exc)
        self._snap_act = act
        osnap.settings.changed.connect(self._refresh_snap_button)
        self._refresh_snap_button()

    def _refresh_snap_button(self, *_):
        try:
            from . import osnap
            s = osnap.settings
            act = self._snap_act
            if act is None:
                return
            for k, q in self._snap_items.items():
                q.blockSignals(True)
                if k == "_on":
                    q.setChecked(s.enabled)
                elif k == "_ortho":
                    q.setChecked(s.ortho)
                else:
                    q.setChecked(k in s.modes)
                    q.setEnabled(s.enabled)
                q.blockSignals(False)
            act.setText("Snap: on" if s.enabled else "Snap: off")
            act.setToolTip("<b>Snapping %s</b><br>Click = switch on / off. Arrow = choose what to snap to "
                           "(end, middle, crossing, nearest, perpendicular, centre) and Ortho.<br>"
                           "Used by every drawing and picking tool. Keyboard: F3" % ("ON" if s.enabled else "OFF"))
        except RuntimeError as _exc:
            logging.getLogger(__name__).debug("%s", _exc)

    # ---- tools that need a selection start by letting the user select on the map ----------
    def _wait_selection(self, layer, retry, text, exactly_one=False, minimum=1):
        self._stop_wait()
        if self._onscreen_dig is not None:
            try:
                self._onscreen_dig.stop()
            except Exception as _exc:
                logging.getLogger(__name__).debug("%s", _exc)
            self._onscreen_dig = None
        try:
            self.iface.actionSelectRectangle().trigger()
        except Exception as _exc:
            logging.getLogger(__name__).debug("%s", _exc)
        self._msg(text, INFO, 12)
        if retry is None:
            return

        sel_tool = self.canvas.mapTool()

        def changed(*_):
            n = layer.selectedFeatureCount()
            if (n == 1) if exactly_one else (n >= minimum):
                self._stop_wait()
                QTimer.singleShot(0, retry)

        def tool_changed(new_tool, *_):
            if sel_tool is not None and new_tool is not sel_tool:
                self._stop_wait()

        try:
            layer.selectionChanged.connect(changed)
            self.canvas.mapToolSet.connect(tool_changed)
            self._wait = (layer, changed, tool_changed)
        except Exception:
            self._wait = None

    def _stop_wait(self):
        w = getattr(self, "_wait", None)
        self._wait = None
        if w:
            try:
                w[0].selectionChanged.disconnect(w[1])
            except Exception as _exc:
                logging.getLogger(__name__).debug("%s", _exc)
            try:
                self.canvas.mapToolSet.disconnect(w[2])
            except Exception as _exc:
                logging.getLogger(__name__).debug("%s", _exc)

    def _single_polygon_layer(self):
        polys = [lyr for lyr in QgsProject.instance().mapLayers().values()
                 if isinstance(lyr, QgsVectorLayer) and QgsWkbTypes.geometryType(lyr.wkbType()) == GEOM_POLYGON]
        return polys[0] if len(polys) == 1 else None

    def _layer_kind(self):
        lyr = self.iface.activeLayer()
        if isinstance(lyr, QgsVectorLayer):
            g = QgsWkbTypes.geometryType(lyr.wkbType())
            if g == GEOM_POLYGON:
                return _P
            if g == GEOM_LINE:
                return _L
            if g == GEOM_POINT:
                return _PT
        return _N

    def _update_actions(self, *_):
        """Grey out the tools that do not apply to the active layer (and say why in their tooltip)."""
        kind = self._layer_kind()
        has_one_poly = self._single_polygon_layer() is not None
        for act, text, tip in self._ruled:
            rule = LAYER_RULES.get(text)
            ok = rule is None or kind in rule[0] or (_P in rule[0] and has_one_poly) \
                or (text == "Attribute input" and self._attr_dock is not None)    # an open panel can always be closed
            try:
                act.setEnabled(ok)
                act.setToolTip("<b>%s</b><br>%s" % (text, tip) if ok else
                               "<b>%s</b><br>%s<br><i>Select %s in the Layers panel to use this tool.</i>"
                               % (text, tip, rule[1]))
            except Exception as _exc:
                logging.getLogger(__name__).debug("%s", _exc)

    def unload(self):
        try:                                              # only OUR slot - never the other listeners of the signal
            self.iface.projectRead.disconnect(self._proj_slot)
        except Exception as _exc:
            logging.getLogger(__name__).debug("%s", _exc)
        remove_theme(getattr(self, "_theme_filter", None))
        for sig in (self.iface.currentLayerChanged, QgsProject.instance().layersAdded,
                    QgsProject.instance().layersRemoved):
            try:
                sig.disconnect(self._update_actions)
            except Exception as _exc:
                logging.getLogger(__name__).debug("%s", _exc)
        try:
            from . import unit_pref
            unit_pref.bus.changed.disconnect(self._refresh_unit_button)
        except Exception as _exc:
            logging.getLogger(__name__).debug("%s", _exc)
        self._stop_wait()
        self._drop_attr_dock()
        if self._fill_tool is not None:
            try:
                if self.canvas.mapTool() is self._fill_tool:
                    self.canvas.unsetMapTool(self._fill_tool)
            except Exception as _exc:
                logging.getLogger(__name__).debug("%s", _exc)
            self._fill_tool = None
        try:
            self.iface.mapCanvas().mapToolSet.disconnect(self._tool_set)
        except Exception as _exc:
            logging.getLogger(__name__).debug("%s", _exc)
        if self._snap_act is not None:
            try:
                from . import osnap
                osnap.settings.changed.disconnect(self._refresh_snap_button)
            except Exception as _exc:
                logging.getLogger(__name__).debug("%s", _exc)
            try:
                self.iface.unregisterMainWindowAction(self._snap_act)
                self.iface.removePluginMenu("&" + TITLE, self._snap_act)
                if self.toolbar:
                    self.toolbar.removeAction(self._snap_act)
            except Exception as _exc:
                logging.getLogger(__name__).debug("%s", _exc)
            self._snap_act = None
        if self._unit_act is not None:
            try:
                self.iface.unregisterMainWindowAction(self._unit_act)
            except Exception as _exc:
                logging.getLogger(__name__).debug("%s", _exc)
            try:
                self.iface.removePluginMenu("&" + TITLE, self._unit_act)
                if self.toolbar:
                    self.toolbar.removeAction(self._unit_act)
            except Exception as _exc:
                logging.getLogger(__name__).debug("%s", _exc)
            self._unit_act = None
        for d in list(self._tool_dialogs) + ([self.dialog] if self.dialog else []):
            try:
                d.close()
            except Exception as _exc:
                logging.getLogger(__name__).debug("%s", _exc)
        for act in self.actions:
            try:
                self.iface.unregisterMainWindowAction(act)
            except Exception as _exc:
                logging.getLogger(__name__).debug("%s", _exc)
            self.iface.removePluginMenu("&" + TITLE, act)
            if self.toolbar:
                self.toolbar.removeAction(act)
        self.actions = []
        for act in self._menu_actions:
            self.iface.removePluginMenu("&" + TITLE, act)
        self._menu_actions = []
        try:
            canvas_items.purge(self.iface.mapCanvas())           # nothing stays on the map after unloading
        except Exception as _exc:
            logging.getLogger(__name__).debug("%s", _exc)
        self._unique_dialogs.clear()
        if self._fill_menu is not None:
            try:
                if self._fill_act is not None:
                    self._fill_act.setMenu(None)
                self._fill_menu.deleteLater()
            except Exception as _exc:
                logging.getLogger(__name__).debug("%s", _exc)
            self._fill_menu = None
        self._fill_act = None
        for tb in (self.toolbar, self.dig_toolbar):
            if tb:
                tb.deleteLater()
        self.toolbar = self.dig_toolbar = None

    # ---- helpers -----------------------------------------------------------
    def _msg(self, text, level=INFO, duration=8):
        self.iface.messageBar().pushMessage(TITLE, text, level=level, duration=duration)

    def _polygon_layer(self, need_selection=False, exactly_one=False, retry=None):
        layer = self.iface.activeLayer()
        if (not isinstance(layer, QgsVectorLayer)
                or QgsWkbTypes.geometryType(layer.wkbType()) != GEOM_POLYGON):
            layer = self._single_polygon_layer()
            if layer is None:
                self._msg("Select a polygon layer in the Layers panel first.", WARNING)
                return None
            try:
                self.iface.setActiveLayer(layer)
            except Exception as _exc:
                logging.getLogger(__name__).debug("%s", _exc)
        n = layer.selectedFeatureCount()
        if (need_selection or exactly_one) and n == 0 and layer.featureCount() == 1:
            only = next(layer.getFeatures(), None)
            if only is not None:
                layer.selectByIds([only.id()])
                n = 1
        if need_selection and n == 0:                  # start the work: let the user pick the polygon on the map
            self._wait_selection(layer, retry, "Click the polygon on the map (drag a box for several). "
                                 "The tool opens by itself.", exactly_one=exactly_one)
            return None
        if exactly_one and n != 1:
            self._wait_selection(layer, retry, "Select exactly ONE polygon (%d selected): click it on the map. "
                                 "The tool opens by itself." % n, exactly_one=True)
            return None
        if layer.crs().isGeographic():
            ans = QMessageBox.question(
                self.iface.mainWindow(), TITLE,
                "The layer uses a geographic CRS (degrees), so areas and distances are approximate.\n"
                "Use a projected CRS for accurate results. Continue anyway?")
            if ans != QMessageBox.StandardButton.Yes:
                return None
        return layer

    def _show(self, dlg, steps_key=None, steps_text=None):
        # one common look for every tool window, plus an optional "1 - 2 - 3" strip at the top
        try:
            dlg.setStyleSheet((dlg.styleSheet() or "") + " " + BASE_QSS)
            if steps_key and steps_text:
                add_banner(dlg, steps_key, steps_text)
        except Exception:
            QgsMessageLog.logMessage("styling failed: %s" % traceback.format_exc(), TITLE)
        # keep a reference (otherwise the dialog is garbage collected) and drop it when closed
        self._tool_dialogs.append(dlg)
        dlg.finished.connect(lambda *_: self._tool_dialogs.remove(dlg) if dlg in self._tool_dialogs else None)
        dlg.finished.connect(lambda *_: QTimer.singleShot(0, self._purge_if_idle))
        dlg.show()
        dlg.raise_()
        dlg.activateWindow()

    def _open_unique(self, key, factory, layer=None, steps_key=None, steps_text=None):
        """Reuse an already-open window for `key` (same layer) instead of piling up duplicates."""
        lid = layer.id() if layer is not None else None
        prev = self._unique_dialogs.get(key)
        if prev is not None:
            old_dlg, old_lid = prev
            try:
                if old_dlg.isVisible() and old_lid == lid:
                    old_dlg.show()
                    old_dlg.raise_()
                    old_dlg.activateWindow()
                    return old_dlg
                old_dlg.close()
            except Exception as _exc:
                logging.getLogger(__name__).debug("%s", _exc)
            self._unique_dialogs.pop(key, None)
        dlg = factory()
        self._unique_dialogs[key] = (dlg, lid)
        dlg.finished.connect(lambda *_: self._unique_dialogs.pop(key, None)
                             if self._unique_dialogs.get(key, (None,))[0] is dlg else None)
        self._show(dlg, steps_key, steps_text)
        return dlg

    # ---- nothing may stay on the map ----------------------------------------------
    def _our_tool(self, tool):
        try:
            return tool is not None and type(tool).__module__.startswith(__package__ or "acre_polygon_splitter")
        except Exception:
            return False

    def _any_dialog_open(self):
        for d in list(self._tool_dialogs) + ([self.dialog] if self.dialog else []):
            try:
                if d.isVisible():
                    return True
            except Exception as _exc:
                logging.getLogger(__name__).debug("%s", _exc)
        return False

    def _purge_if_idle(self, *_):
        """No tool window open and none of our map tools active: take every preview line, circle and marker off."""
        try:
            if not self._any_dialog_open() and not self._our_tool(self.iface.mapCanvas().mapTool()):
                canvas_items.purge(self.iface.mapCanvas())
        except Exception as _exc:
            logging.getLogger(__name__).debug("%s", _exc)

    def _tool_set(self, new, _old=None):
        if self._fill_act is not None:
            try:
                self._fill_act.setChecked(new is not None and new is self._fill_tool)
            except Exception as _exc:
                logging.getLogger(__name__).debug("%s", _exc)
        if not self._our_tool(new):
            QTimer.singleShot(0, self._purge_if_idle)

    def clear_leftovers(self):
        """Menu: Clear leftover drawings - the manual safety net."""
        n = canvas_items.purge(self.iface.mapCanvas())
        self._msg("Cleared %d leftover drawing item(s) from the map." % n if n else
                  "No leftover drawings on the map.", duration=4)

    # ---- the tools ---------------------------------------------------------
    def run(self):
        layer = self._polygon_layer(need_selection=True, retry=self.run)
        if layer is None:
            return

        def make():
            dlg = SplitterDialog(layer, self.iface.mainWindow())
            dlg.pickRequested.connect(lambda: self._pick(dlg, layer))
            dlg.accepted.connect(lambda: self._apply(layer, dlg.params()))
            dlg.finished.connect(lambda *_: setattr(self, "dialog", None) if self.dialog is dlg else None)
            self.dialog = dlg
            return dlg

        dlg = self._open_unique("split", make, layer=layer)
        try:
            dlg.refresh_selection()
        except Exception as _exc:
            logging.getLogger(__name__).debug("%s", _exc)

    # ---- click inside a closed line boundary -> polygon -------------------------------------
    def _refresh_fill_menu(self):
        from . import boundary_fill as bf
        lyr = bf.get_layer()
        self._fill_gap_act.setText("Gap to close: %.1f cm  (change...)" % (bf.gap_metres() * 100.0))
        for _m, _a in self._fill_mode_acts.items():
            _a.setChecked(bf.get_mode() == _m)
        self._fill_layer_act.setText("Boundary line layer: %s  (change...)" % lyr.name() if lyr is not None
                                     else "Boundary line layer: not chosen yet (choose...)")

    def set_boundary_mode(self, mode):
        from . import boundary_fill as bf
        bf.set_mode(mode)
        self._msg("Click polygon: one click = one polygon." if mode == "single" else
                  "Click polygon: drag a box to add every closed area inside it (a click still adds one).", INFO, 5)

    def choose_boundary_gap(self):
        from qgis.PyQt.QtWidgets import QInputDialog
        from . import boundary_fill as bf
        v, ok = QInputDialog.getDouble(
            self.iface.mainWindow(), TITLE,
            "Close gaps between boundary lines up to (centimetres).\nOnly snapping errors need this; keep it small. "
            "0 = off:", bf.gap_metres() * 100.0, 0.0, 500.0, 1)
        if ok:
            bf.set_gap_metres(v / 100.0)
            self._msg("Gaps up to %.1f cm are closed when you click." % v, INFO, 4)

    def choose_boundary_layer(self):
        from . import boundary_fill as bf
        lines = bf.line_layers()
        if not lines:
            self._msg("There is no line layer in the project. Add the boundary LINE layer first.", WARNING)
            return None
        cur = bf.get_layer()
        if len(lines) == 1:                       # nothing to choose
            bf.set_layer(lines[0])
            return lines[0]
        return bf.pick_layer(self.iface.mainWindow(), cur)

    def _leave_fill_tool(self):
        """Switch back to Pan - queued, so the tool is not replaced while it is still handling its own click."""
        try:
            if self._fill_tool is not None and self.canvas.mapTool() is self._fill_tool:
                self.iface.actionPan().trigger()
        except Exception as _exc:
            logging.getLogger(__name__).debug("%s", _exc)

    def run_boundary_fill(self):
        self._stop_wait()
        if self._fill_tool is not None and self.canvas.mapTool() is self._fill_tool:
            self.iface.actionPan().trigger()      # second click on the button = stop
            return
        layer = self._polygon_layer()
        if layer is None:
            self._fill_act.setChecked(False)
            return
        from . import boundary_fill as bf
        if bf.get_layer() is None and self.choose_boundary_layer() is None:
            self._fill_act.setChecked(False)
            return
        from .boundary_tool import BoundaryClickTool
        tool = BoundaryClickTool(self.iface)             # a fresh tool every time: no stale map items
        tool.leave.connect(lambda: QTimer.singleShot(0, self._leave_fill_tool))
        self._fill_tool = tool                           # (the previous one is released once it is inactive)
        self.canvas.setMapTool(tool)
        self._fill_act.setChecked(True)
        from . import boundary_fill as bf2
        self._msg("Click inside a closed line boundary to make a polygon in “%s”%s. Right-click or Esc to stop."
                  % (layer.name(), "; or drag a box for many" if bf2.get_mode() == "box" else ""), INFO, 6)

    def run_ridge(self):
        layer = self._polygon_layer()                  # no selection needed: the polygon is whatever the line crosses
        if layer is None:
            return
        from .ridge_dialog import RidgeDialog
        self._open_unique("ridge", lambda: RidgeDialog(self.iface, layer, self.iface.mainWindow()), layer=layer)

    def run_nodes(self):
        layer = self._polygon_layer()
        if layer is None:
            return
        from .error_dialog import ErrorCorrectionDialog
        self._open_unique("nodes", lambda: ErrorCorrectionDialog(self.iface, layer, "nodes", self.iface.mainWindow()),
                          layer=layer, steps_key="errors_nodes", steps_text=ERRORS_STEPS)

    def run_nodecheck(self):
        layer = self._polygon_layer()
        if layer is None:
            return
        from .node_check_dialog import NodeCheckDialog
        self._open_unique("nodecheck", lambda: NodeCheckDialog(self.iface, layer, self.iface.mainWindow()), layer=layer)

    def run_topology(self):
        layer = self._polygon_layer()
        if layer is None:
            return
        from .error_dialog import ErrorCorrectionDialog
        self._open_unique("topology",
                          lambda: ErrorCorrectionDialog(self.iface, layer, "topology", self.iface.mainWindow()),
                          layer=layer, steps_key="errors_topology", steps_text=ERRORS_STEPS)

    def run_onscreen_draw(self, mode):
        self._stop_wait()
        if self._onscreen_dig is None:
            from .onscreen_digitize import OnScreenDigitizer
            self._onscreen_dig = OnScreenDigitizer(self.iface, self.iface.mainWindow())
        self._onscreen_dig.start(mode)

    def run_digitize(self, tab=None):
        if tab is None:                                  # the Draw button: the tool used last time
            try:
                tab = int(QSettings().value("acre_polygon_splitter/default/dig_tab", 0))
            except Exception:
                tab = 0
        if self._dig is not None:
            try:
                self._dig.set_tab(tab)
                self._dig.show()
                self._dig.raise_()
                return
            except Exception:
                self._dig = None
        from .digitize_dialog import DigitizeDialog
        dlg = DigitizeDialog(self.iface, self.iface.mainWindow(), tab)
        dlg.finished.connect(lambda *_: setattr(self, "_dig", None))
        self._dig = dlg
        self._show(dlg)

    def run_attr_input(self):
        """One click opens the panel, which stays open (following the selection) until it is closed."""
        dock = self._attr_dock
        if dock is not None:
            try:
                if dock.isVisible():
                    dock.close()                 # second click = close it
                else:
                    dock.show()                  # hidden from the Panels menu: bring it back
                    dock.raise_()
                    self._attr_act.setChecked(True)
                return
            except RuntimeError:
                self._attr_dock = None
        from .attribute_panel import AttributeInputDock
        dock = AttributeInputDock(self.iface)
        self._attr_dock = dock
        self.iface.addDockWidget(Qt.DockWidgetArea.RightDockWidgetArea, dock)
        dock.show()
        dock.visibilityChanged.connect(self._attr_visibility)
        dock.closed.connect(self._attr_closed)
        self._attr_act.setChecked(True)

    def _attr_visibility(self, visible):
        try:
            self._attr_act.setChecked(bool(visible))
        except Exception as _exc:
            logging.getLogger(__name__).debug("%s", _exc)
        # NB: nothing is deleted here. Dragging / floating / re-docking the panel makes it hide and show again
        # for a moment; tearing it down at that point crashed QGIS. Only a real close (closed signal) removes it.

    def _attr_closed(self):
        QTimer.singleShot(0, self._drop_attr_dock)

    def _drop_attr_dock(self):
        dock, self._attr_dock = self._attr_dock, None
        if dock is None:
            return
        for sig, slot in ((dock.visibilityChanged, self._attr_visibility), (dock.closed, self._attr_closed)):
            try:
                sig.disconnect(slot)
            except Exception as _exc:
                logging.getLogger(__name__).debug("%s", _exc)
        try:
            self._attr_act.setChecked(False)
        except Exception as _exc:
            logging.getLogger(__name__).debug("%s", _exc)
        try:
            dock.shutdown()
            self.iface.removeDockWidget(dock)
            dock.deleteLater()
        except Exception as _exc:
            logging.getLogger(__name__).debug("%s", _exc)

    def run_lpm(self):
        layer = self._polygon_layer()
        if layer is None:
            return
        from .lpm_numbering_dialog import LpmDialog
        self._open_unique("lpm", lambda: LpmDialog(self.iface, layer, self.iface.mainWindow()), layer=layer,
                          steps_key="lpm",
                          steps_text="<b>1.</b> Choose the LPM field and how to number (Auto / Manual / Follow a table). "
                                     "&nbsp; <b>2.</b> Press <b>Preview</b>. &nbsp; <b>3.</b> Press <b>Apply</b> "
                                     "(Undo / Redo are in the window; save the layer edits at the end).")

    def run_labels(self):
        from .labels_search_dialog import LabelsSearchDialog
        self._open_unique("labels",
                          lambda: LabelsSearchDialog(self.iface, self.iface.activeLayer(), self.iface.mainWindow(),
                                                     mode="labels"))

    def run_search(self):
        from .labels_search_dialog import LabelsSearchDialog
        dlg = self._open_unique("search",
                                lambda: LabelsSearchDialog(self.iface, self.iface.activeLayer(),
                                                           self.iface.mainWindow(), mode="search"))
        try:
            dlg.focus_search()                   # already open: jump straight back into the search box
        except Exception as _exc:
            logging.getLogger(__name__).debug("%s", _exc)

    run_labels_search = run_labels               # old name kept for compatibility

    def run_print(self):
        layer = self._polygon_layer()
        if layer is None:
            return
        from .print_dialog import PrintDialog
        self._open_unique("print", lambda: PrintDialog(self.iface, layer, self.iface.mainWindow()), layer=layer,
                          steps_key="print",
                          steps_text="<b>1.</b> Choose the layer and type the LPM numbers. &nbsp; <b>2.</b> Type the "
                                     "district, mandal and village. &nbsp; <b>3.</b> Press <b>Create layout</b> "
                                     "(or <b>Create + export PDF</b>).")

    def run_import_wkt(self):
        from .wkt_import_dialog import WktImportDialog
        self._open_unique("import_wkt", lambda: WktImportDialog(self.iface, self.iface.mainWindow()))

    def run_recover(self):
        from .recover_dialog import RecoverDialog
        self._open_unique("recover", lambda: RecoverDialog(self.iface, self.iface.activeLayer(), self.iface.mainWindow()),
                          layer=self.iface.activeLayer())

    def run_transform(self, tab=0):
        from .geom_edit_dialog import GeomEditDialog
        self._open_unique("transform%d" % tab,
                          lambda: GeomEditDialog(self.iface, self.iface.activeLayer(), self.iface.mainWindow(), tab),
                          layer=self.iface.activeLayer())

    def run_explode(self):
        from .explode_dialog import ExplodeDialog
        self._open_unique("explode", lambda: ExplodeDialog(self.iface, self.iface.mainWindow()))

    def run_chainage(self):
        from .chainage_offset_dialog import ChainageOffsetDialog
        self._open_unique("chainage", lambda: ChainageOffsetDialog(self.iface, self.iface.mainWindow()))

    def run_help(self):
        from .help_dialog import HelpDialog
        self._open_unique("help", lambda: HelpDialog(os.path.dirname(os.path.abspath(__file__)),
                                                     self.iface.mainWindow()))

    def run_extent(self):
        layer = self._polygon_layer()
        if layer is None:
            return
        from .extent_dialog import ExtentAdjustDialog
        self._open_unique("extent", lambda: ExtentAdjustDialog(self.iface, layer, self.iface.mainWindow()),
                          layer=layer, steps_key="extent",
                          steps_text="<b>1.</b> Press <b>Analyse</b>. &nbsp; <b>2.</b> Press <b>Auto Adjust</b>. "
                                     "&nbsp; <b>3.</b> Press <b>Confirm and write to layer</b>. Geometry is never changed.")

    def run_merge(self):
        """Merge the selected polygons into one; the user chooses whose attributes are kept."""
        layer = self.iface.activeLayer()
        if (not isinstance(layer, QgsVectorLayer)
                or QgsWkbTypes.geometryType(layer.wkbType()) != GEOM_POLYGON):
            self._msg("Select a polygon layer in the Layers panel first.", WARNING)
            return
        if layer.selectedFeatureCount() < 2:
            # start the work: switch to the select tool; Merge opens by itself once 2 polygons are selected
            self._wait_selection(layer, self.run_merge, "Select two or more adjacent polygons (drag a box, or hold "
                                 "Ctrl / Shift and click to add). Merge opens by itself.", minimum=2)
            return
        from .merge_dialog import MergeDialog
        from .merge_polygons import MergeError, merge_features, merged_geometry
        feats = list(layer.getSelectedFeatures())
        try:
            geom, closed = merged_geometry(layer, feats)
        except MergeError as e:
            self._msg(str(e), WARNING)
            return
        warning = ""
        if geom.isMultipart() and len(geom.asGeometryCollection()) > 1:
            n = len(geom.asGeometryCollection())
            if not QgsWkbTypes.isMultiType(layer.wkbType()):
                self._msg("The selected polygons are not all adjacent (they would form %d separate "
                          "pieces) and this layer cannot hold multipart features. Select touching "
                          "polygons only." % n, WARNING, 12)
                return
            warning = ("The selected polygons are not all adjacent: the result will be ONE feature with %d "
                       "separate parts." % n)
        dlg = MergeDialog(self.iface, layer, feats, warning, self.iface.mainWindow())
        dlg.setStyleSheet(BASE_QSS)
        if not dlg.exec():
            return
        keep_id, sources = dlg.keep_id(), dlg.field_sources()
        started = False
        if not layer.isEditable():
            if not layer.startEditing():
                self._msg("Could not switch the layer to edit mode.", CRITICAL)
                return
            started = True
        layer.beginEditCommand("Merge polygons")
        try:
            keep, gone = merge_features(layer, feats, geom, keep_id, sources)
        except Exception as e:
            layer.destroyEditCommand()
            if started:
                layer.rollBack()
            self._msg("Merge failed: %s" % e, CRITICAL)
            return
        layer.endEditCommand()
        layer.removeSelection()
        layer.selectByIds([keep])
        layer.triggerRepaint()
        self._msg("Merged %d polygons into one (kept the attributes of polygon #%d%s). %sReview, then "
                  "save layer edits (Ctrl+Z undoes)." % (
                      gone + 1, keep, " with %d field(s) taken from other polygons" % len(sources) if sources else "",
                      "Hairline gaps were closed. " if closed else ""), SUCCESS, 12)

    # ---- free-hand direction picking ------------------------------------
    def _pick(self, dlg, layer):
        dlg.hide()
        self.prev_tool = self.canvas.mapTool()
        self.tool = DirectionTool(self.canvas)
        self.tool.directionPicked.connect(lambda a, b: self._picked(dlg, layer, a, b))
        self.tool.cancelled.connect(lambda: self._pick_done(dlg))
        self.canvas.setMapTool(self.tool)
        self._msg("Drag on the map (or click two points) to set the direction. "
                  "Right-click / Esc cancels.", INFO, 6)

    def _picked(self, dlg, layer, a, b):
        try:
            xf = QgsCoordinateTransform(self.canvas.mapSettings().destinationCrs(),
                                        layer.crs(), QgsProject.instance())
            a, b = xf.transform(a), xf.transform(b)
            if a.distance(b) > 0:
                ang = math.degrees(math.atan2(b.y() - a.y(), b.x() - a.x())) % 360.0
                dlg.set_angle(ang)
                self._msg("Direction set to %.2f° (CCW from east)." % ang, INFO, 4)
        except Exception as e:
            QgsMessageLog.logMessage("Direction pick failed: %s" % e, TITLE)
            self._msg("Could not read the picked direction: %s" % e, WARNING)
        finally:
            self._pick_done(dlg)

    def _pick_done(self, dlg):
        if self.prev_tool is not None:
            self.canvas.setMapTool(self.prev_tool)
        elif self.tool is not None:
            self.canvas.unsetMapTool(self.tool)
        dlg.show()
        dlg.raise_()
        dlg.activateWindow()

    # ---- do the work --------------------------------------------------------
    def _apply(self, layer, params):
        started = False
        if not layer.isEditable():
            if not layer.startEditing():
                self._msg("Could not switch the layer to edit mode.", CRITICAL)
                return
            started = True

        done = parts = neigh = 0
        last = None
        errors = []
        hard_fail = False
        sfx_skipped = False
        layer.beginEditCommand(TITLE)
        with busy_cursor():
            for fid in list(layer.selectedFeatureIds()):
                try:
                    feat = layer.getFeature(fid)
                    if not feat.isValid() or not feat.hasGeometry():
                        continue
                    info = split_feature(layer, feat, params)
                    done += 1
                    parts += info["parts"]
                    neigh += info["neighbours"]
                    sfx_skipped = sfx_skipped or info.get("suffix_skipped", False)
                    last = info
                except SplitError as e:           # raised before anything is edited: safe to skip
                    errors.append("Feature %s: %s" % (fid, e))
                except Exception as e:
                    # may have half-edited the layer: undo the WHOLE batch rather than leave lost area
                    QgsMessageLog.logMessage("Feature %s: %r" % (fid, e), TITLE)
                    errors.append("Feature %s: %s. Nothing was changed." % (fid, e))
                    hard_fail = True
                    break

        if hard_fail:
            done = 0

        if done:
            layer.endEditCommand()
            layer.triggerRepaint()
            d = params.decimals
            txt = ("Split %d polygon(s) into %d parts; %d neighbour(s) received shared nodes. "
                   % (done, parts, neigh))
            if done == 1 and last:
                txt += "Areas (%s): %s. " % (UNITS[params.area_unit][0],
                                             ", ".join("%.*f" % (d, a) for a in last["areas"][:8]))
                if last["fan"] and last["sides"]:
                    txt += "Opposite sides (m): %s. " % ", ".join(
                        "%.*f/%.*f" % (d, a, d, b) for a, b in last["sides"][:8])
                elif not params.straight:
                    txt += "Straight cuts were used (shape not suited to side matching). "
            if sfx_skipped:
                txt += "The suffix field is read-only or a key, so no suffix was added. "
            self._msg(txt + "Review, then save layer edits (Ctrl+Z undoes).", SUCCESS, 20)
        else:
            layer.destroyEditCommand()
            if started:
                layer.rollBack()
        if errors:
            QMessageBox.warning(self.iface.mainWindow(), TITLE,
                                "Could not split:\n\n" + "\n".join(errors[:8]))
