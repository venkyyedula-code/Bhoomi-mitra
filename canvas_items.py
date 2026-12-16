# -*- coding: utf-8 -*-
"""Every rubber band / marker the plugin puts on the map canvas is registered here, so that NONE can stay behind
after its window or tool is gone (a drawn line, circle or marker that cannot be deleted any more).

  TrackedBand / TrackedMarker   drop-in replacements of QgsRubberBand / QgsVertexMarker
  purge(canvas)                 take every registered item off the canvas (the owner windows draw again on demand)
"""
import logging
import weakref

from qgis.gui import QgsRubberBand, QgsVertexMarker

_items = []                                   # weak references


def _register(item):
    _items.append(weakref.ref(item))
    if len(_items) > 400:                     # forget the ones that are gone
        _items[:] = [r for r in _items if r() is not None]


class TrackedBand(QgsRubberBand):
    def __init__(self, *args):
        super().__init__(*args)
        _register(self)


class TrackedMarker(QgsVertexMarker):
    def __init__(self, *args):
        super().__init__(*args)
        _register(self)


def live_count():
    return sum(1 for r in _items if r() is not None)


def purge(canvas=None):
    """Remove every registered band and marker from the canvas scene.  Returns how many were taken off."""
    n = 0
    for r in list(_items):
        it = r()
        if it is None:
            continue
        try:
            try:
                it.reset()                    # rubber bands: empty the geometry
            except Exception as _exc:
                logging.getLogger(__name__).debug("%s", _exc)
            sc = it.scene()
            if sc is None and canvas is not None:
                sc = canvas.scene()
            if sc is not None:
                sc.removeItem(it)
                n += 1
            else:
                it.hide()
        except Exception:
            try:
                it.hide()
            except Exception as _exc:
                logging.getLogger(__name__).debug("%s", _exc)
    _items[:] = [r for r in _items if r() is not None]
    if canvas is not None:
        try:
            canvas.refresh()
        except Exception as _exc:
            logging.getLogger(__name__).debug("%s", _exc)
    return n
