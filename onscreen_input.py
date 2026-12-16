# -*- coding: utf-8 -*-
"""A small typing box that floats ON the map next to the point you just clicked (AutoCAD-style dynamic input).

  box.ask("Distance (m)", map_point, hint)   show it, ready for typing
  entered(text)                              Enter pressed
  cancelled()                                Esc pressed
  backed()                                   Backspace on an empty box (= take the last point back)
Typing a digit while the map has the focus also goes straight into the box (see CadTool.keyPressEvent).
"""
import logging
from qgis.PyQt.QtCore import QEvent, QObject, Qt, QTimer, pyqtSignal
import os

from qgis.PyQt.QtGui import QCursor, QPixmap
from qgis.PyQt.QtWidgets import QFrame, QHBoxLayout, QLabel, QLineEdit, QVBoxLayout
from qgis.core import QgsPointXY


class OnScreenBox(QFrame):
    entered = pyqtSignal(str)
    cancelled = pyqtSignal()
    backed = pyqtSignal()
    finished = pyqtSignal()                  # Enter on an empty box

    def __init__(self, canvas):
        super().__init__(canvas)
        self.canvas = canvas
        self._pt = None
        self.setObjectName("OnScreenBox")
        self.setStyleSheet("#OnScreenBox{background:#fffde7;border:2px solid #ef6c00;border-radius:5px;}"
                           "QLabel{color:#4e342e;font-weight:600;font-size:9pt;} "
                           "QLineEdit{background:white;border:1px solid #bbb;padding:1px 4px;min-width:140px;max-width:240px;}")
        v = QVBoxLayout(self)
        v.setContentsMargins(5, 3, 5, 3)
        v.setSpacing(2)
        self.lbl = QLabel("")
        self.lbl_live = QLabel("")
        self.lbl_live.setTextFormat(Qt.TextFormat.RichText)
        self.lbl_live.setStyleSheet("color:#1b5e20;font-weight:600;font-size:9pt;")
        self.lbl_live.setVisible(False)
        self.lbl_hint = QLabel("")
        self.lbl_hint.setVisible(False)
        row = QHBoxLayout()
        row.setSpacing(4)
        self.edit = QLineEdit()
        logo = QLabel()                        # small Bhoomi Mitra logo on the typing box too
        pm = QPixmap(os.path.join(os.path.dirname(os.path.abspath(__file__)), "logo_small.png"))
        if not pm.isNull():
            logo.setPixmap(pm.scaled(20, 20, Qt.AspectRatioMode.KeepAspectRatio,
                                     Qt.TransformationMode.SmoothTransformation))
            logo.setToolTip("Bhoomi Mitra")
            row.addWidget(logo)
        row.addWidget(self.lbl)
        row.addWidget(self.edit)
        v.addWidget(self.lbl_live)
        v.addLayout(row)
        self.edit.installEventFilter(self)
        self.hide()
        try:
            canvas.extentsChanged.connect(self._place)
            self.destroyed.connect(lambda *_: self._drop_extents_link())
        except Exception as _exc:
            logging.getLogger(__name__).debug("%s", _exc)

    # ------------------------------------------------------------------
    def ask(self, prompt, map_pt=None, hint="", text=""):
        self.lbl.setText(prompt)
        self.edit.setPlaceholderText(hint[:42] if hint else "")
        self.setToolTip(hint)
        self._pt = QgsPointXY(map_pt) if map_pt is not None else None
        self.edit.setText(text)
        self.adjustSize()
        self.show()
        self.raise_()
        self._place()
        self.edit.setFocus()
        self.edit.selectAll()
        QTimer.singleShot(0, lambda: self.edit.setFocus() if self.isVisible() else None)

    def set_live(self, html):
        self.lbl_live.setText(html)
        self.lbl_live.setVisible(bool(html))
        if self.isVisible():
            self.adjustSize()
            self._place()

    def stop(self):
        self._pt = None
        self.lbl_live.setText("")
        self.lbl_live.setVisible(False)
        self.hide()

    def active(self):
        return self.isVisible()

    def avoid_cursor(self):
        if self.isVisible():
            self._place()

    def _place(self, *_):
        if not self.isVisible() and self._pt is None:
            return
        try:
            cw, ch = self.canvas.width(), self.canvas.height()
            w, h = max(self.width(), 120), max(self.height(), 40)
            if self._pt is not None:
                px = self.canvas.getCoordinateTransform().transform(self._pt)
                ax, ay = int(px.x()), int(px.y())
            else:
                ax, ay = 12, 12
            cur = self.canvas.mapFromGlobal(QCursor.pos())
            cx, cy = cur.x(), cur.y()
            pad = 24
            candidates = [
                (ax + pad, ay + pad),
                (ax + pad, ay - h - pad),
                (ax - w - pad, ay + pad),
                (ax - w - pad, ay - h - pad),
            ]
            best = None
            best_score = -1.0
            for x, y in candidates:
                x = max(4, min(x, cw - w - 4))
                y = max(4, min(y, ch - h - 4))
                # distance from cursor to this candidate box (0 if cursor is inside/within 24px)
                dx = max(x - cx, 0, cx - (x + w))
                dy = max(y - cy, 0, cy - (y + h))
                dist = (dx * dx + dy * dy) ** 0.5
                if dist > best_score:
                    best_score = dist
                    best = (x, y)
            if best is not None:
                self.move(best[0], best[1])
        except Exception as _exc:
            logging.getLogger(__name__).debug("%s", _exc)

    def feed(self, ev):
        """Pass a key press of the map canvas into the box."""
        self.edit.setFocus()
        try:
            from qgis.PyQt.QtWidgets import QApplication
            QApplication.sendEvent(self.edit, ev)
        except Exception as _exc:
            logging.getLogger(__name__).debug("%s", _exc)

    def eventFilter(self, obj, ev):
        if obj is self.edit and ev.type() == QEvent.Type.KeyPress:
            k = ev.key()
            if k in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
                t = self.edit.text().strip()
                if t:
                    self.entered.emit(t)
                else:
                    self.finished.emit()
                return True
            if k == Qt.Key.Key_Escape:
                self.cancelled.emit()
                return True
            if k == Qt.Key.Key_Backspace and not self.edit.text():
                self.backed.emit()
                return True
        return QObject.eventFilter(self, obj, ev)

    def _drop_extents_link(self):
        try:
            self.canvas.extentsChanged.disconnect(self._place)
        except Exception as _exc:
            logging.getLogger(__name__).debug("%s", _exc)
