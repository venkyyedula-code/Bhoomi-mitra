# -*- coding: utf-8 -*-
"""ONE length unit for the whole plugin (meters, Gunter's links or metric links) - the user's choice.

* get_unit() / set_unit()   the choice, kept in the QGIS settings (it is the default the next time too)
* cycle_unit()              next unit: meters -> Gunter's links -> metric links -> meters
* bus.changed               signal sent when the choice changes, so open windows follow at once
* install_shortcut()        Ctrl+Alt+U inside a tool window cycles the unit

Every window's "Unit" box listens to this (see ui_kit.remember_choice), so changing the unit in one place
changes it everywhere.
"""
import logging
from qgis.PyQt.QtCore import QObject, QSettings, pyqtSignal
from qgis.PyQt.QtGui import QKeySequence
try:                                      # Qt5 keeps QShortcut in QtWidgets, Qt6 (QGIS 4) in QtGui
    from qgis.PyQt.QtGui import QShortcut
except ImportError:
    from qgis.PyQt.QtWidgets import QShortcut

from . import offsetcalc as oc

KEY = "acre_polygon_splitter/default/length_unit"
SHORTCUT = "Ctrl+Alt+U"
SHORT_LABEL = {oc.METRIC: "Meters", oc.LINKS: "Gunter links", oc.MLINKS: "Metric links", oc.CHAINS: "Chains"}


class _Bus(QObject):
    changed = pyqtSignal(str)


bus = _Bus()


def get_unit():
    try:
        v = QSettings().value(KEY, oc.METRIC)
    except Exception:
        v = oc.METRIC
    return v if v in oc.UNIT_M else oc.METRIC


def set_unit(unit):
    """Save the choice and tell every open window.  Returns True when it really changed."""
    if unit not in oc.UNIT_M or unit == get_unit():
        return False
    try:
        QSettings().setValue(KEY, unit)
    except Exception:
        return False
    bus.changed.emit(unit)
    return True


def cycle_unit():
    u = oc.cycle_unit(get_unit())
    set_unit(u)
    return u


def describe(unit=None):
    unit = unit or get_unit()
    return "%s (%s)" % (SHORT_LABEL.get(unit, unit), oc.UNIT_LABEL[unit])


def install_shortcut(widget, on_change=None):
    """Ctrl+Alt+U in `widget` (a tool window) steps to the next unit; on_change(text) shows the new unit."""
    try:
        sc = QShortcut(QKeySequence(SHORTCUT), widget)

        def go():
            u = cycle_unit()
            if on_change is not None:
                on_change("Length unit: %s" % describe(u))
        sc.activated.connect(go)
        widget._unit_shortcut = sc
    except Exception as _exc:
        logging.getLogger(__name__).debug("%s", _exc)
