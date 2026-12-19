# -*- coding: utf-8 -*-
"""Map tool: define a free-hand direction by dragging, or by two clicks."""
from qgis.PyQt.QtCore import Qt, pyqtSignal
from qgis.PyQt.QtGui import QColor, QCursor
from qgis.gui import QgsMapTool, QgsRubberBand
from .safety import guard_tool
from .canvas_items import TrackedBand, TrackedMarker

from .splitter_core import GEOM_LINE


@guard_tool
class DirectionTool(QgsMapTool):
    directionPicked = pyqtSignal(object, object)  # start, end (map CRS)
    cancelled = pyqtSignal()

    def __init__(self, canvas):
        super().__init__(canvas)
        self._start = None
        self._press_px = None
        self._first = False          # between first press and its release
        self._rb = TrackedBand(canvas, GEOM_LINE)
        self._rb.setColor(QColor(220, 30, 30))
        self._rb.setWidth(2)
        self.setCursor(QCursor(Qt.CursorShape.CrossCursor))

    def _reset(self):
        self._start = None
        self._first = False
        self._rb.reset(GEOM_LINE)

    def _finish(self, end):
        start = self._start
        self._reset()
        if start is not None:
            self.directionPicked.emit(start, end)

    def canvasPressEvent(self, e):
        if e.button() == Qt.MouseButton.RightButton:
            self._reset()
            self.cancelled.emit()
            return
        pt = e.mapPoint()
        if self._start is None:
            self._start = pt
            self._press_px = e.pos()
            self._first = True
            self._rb.reset(GEOM_LINE)
            self._rb.addPoint(pt, False)
            self._rb.addPoint(pt, True)
        else:
            self._finish(pt)

    def canvasMoveEvent(self, e):
        if self._start is not None:
            self._rb.movePoint(e.mapPoint())

    def canvasReleaseEvent(self, e):
        # drag mode: press ... drag ... release finishes the direction
        if self._start is not None and self._first:
            self._first = False
            if (e.pos() - self._press_px).manhattanLength() > 6:
                self._finish(e.mapPoint())

    def keyPressEvent(self, e):
        if e.key() == Qt.Key.Key_Escape:
            self._reset()
            self.cancelled.emit()

    def deactivate(self):
        self._reset()
        super().deactivate()
