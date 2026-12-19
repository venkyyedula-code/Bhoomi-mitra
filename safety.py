# -*- coding: utf-8 -*-
"""Keep QGIS running whatever happens inside a tool.

guard_tool(cls)   class decorator for map tools: every mouse / key / activate / deactivate handler the class defines
                  is wrapped, so an unexpected Python error is logged (Log Messages > Bhoomi Mitra) and shown once
                  as a short notice instead of leaking out of a Qt event handler.
safe_slot(name, fn)  the same for a toolbar / menu action.
"""
import logging
import functools
import time
import traceback

from qgis.core import Qgis, QgsMessageLog

TITLE = "Bhoomi Mitra"
HANDLERS = ("canvasPressEvent", "canvasMoveEvent", "canvasReleaseEvent", "canvasDoubleClickEvent",
            "keyPressEvent", "keyReleaseEvent", "wheelEvent", "activate", "deactivate")
_last = [0.0]


def report(where):
    """Log the current exception and tell the user (at most once every 10 s)."""
    try:
        QgsMessageLog.logMessage("%s: %s" % (where, traceback.format_exc()), TITLE)
    except Exception as _exc:
        logging.getLogger(__name__).debug("%s", _exc)
    now = time.monotonic()
    if now - _last[0] < 10:
        return
    _last[0] = now
    try:
        from qgis.utils import iface
        try:
            level = Qgis.MessageLevel.Warning
        except AttributeError:
            level = Qgis.Warning
        iface.messageBar().pushMessage(
            TITLE, "“%s” met an unexpected problem and stopped that step (details: Log Messages panel, tab "
                   "“%s”). QGIS and your data are not affected - Ctrl+Z undoes the last edit if needed." % (where, TITLE),
            level=level, duration=10)
    except Exception as _exc:
        logging.getLogger(__name__).debug("%s", _exc)


def _wrap(fn, where):
    @functools.wraps(fn)
    def inner(*a, **k):
        try:
            return fn(*a, **k)
        except Exception:
            report(where)
            return None
    inner._bm_guarded = True
    return inner


def guard_tool(cls):
    for name in HANDLERS:
        fn = cls.__dict__.get(name)
        if fn is not None and callable(fn) and not getattr(fn, "_bm_guarded", False):
            setattr(cls, name, _wrap(fn, "%s.%s" % (cls.__name__, name)))
    return cls


def safe_slot(name, fn):
    return _wrap(fn, name)


def guard_method(fn):
    """Decorator for a dialog slot: an unexpected error is logged and reported, the window stays alive."""
    where = getattr(fn, "__qualname__", getattr(fn, "__name__", "slot"))

    @functools.wraps(fn)
    def inner(*a, **k):
        try:
            return fn(*a, **k)
        except Exception:
            report(where)
            return None
    return inner
