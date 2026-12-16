# -*- coding: utf-8 -*-
"""Text labels drawn on the map canvas ("1: 0.5123 ac" on every part) - the live 'dynamic extent'."""
import logging
from qgis.PyQt.QtCore import QRectF
from qgis.PyQt.QtGui import QBrush, QColor, QFont, QPainter, QPainterPath, QPen
from qgis.gui import QgsMapCanvasItem


class AreaLabels(QgsMapCanvasItem):
    """items = [(QgsPointXY in the map CRS, text), ...]; call set_items() whenever they change."""

    def __init__(self, canvas):
        super().__init__(canvas)
        self._canvas = canvas
        self._items = []
        self._font = QFont()
        self._font.setBold(True)
        self._font.setPointSize(11)

    def set_items(self, items):
        self._items = list(items)
        self.update()

    def boundingRect(self):
        return QRectF(0, 0, max(self._canvas.width(), 1), max(self._canvas.height(), 1))

    def updatePosition(self):                      # the map was panned / zoomed
        self.update()

    def paint(self, painter, option=None, widget=None):
        try:
            tr = self._canvas.getCoordinateTransform()
            painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
            for pt, text in self._items:
                p = tr.transform(pt)
                path = QPainterPath()
                fm_w = len(text) * self._font.pointSize() * 0.55
                path.addText(p.x() - fm_w / 2.0, p.y() + 4, self._font, text)
                painter.setPen(QPen(QColor(255, 255, 255), 4))
                painter.drawPath(path)
                painter.fillPath(path, QBrush(QColor(20, 20, 20)))
        except Exception as _exc:
            logging.getLogger(__name__).debug("%s", _exc)

    def remove(self):
        try:
            self._canvas.scene().removeItem(self)
        except Exception as _exc:
            logging.getLogger(__name__).debug("%s", _exc)
