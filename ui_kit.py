# -*- coding: utf-8 -*-
"""Small shared building blocks so every tool window looks and reads the same way.

* primary()    - the one green "do it" button of a window
* StepBanner   - a short "1 -> 2 -> 3" strip at the top of a window (can be hidden, remembered)
* info_label() - grey helper text / warning text
* BASE_QSS     - the common look (button height / padding / clean group boxes) applied to every tool window
* busy_cursor()- safe wait-cursor context manager for longer scans / exports
* scroll_wrap() - wraps a widget in a frameless vertical scroll area for small screens
"""
import logging
from contextlib import contextmanager

from qgis.PyQt.QtCore import QEvent, QObject, QSettings, Qt, pyqtSignal
from qgis.PyQt.QtWidgets import (QApplication, QButtonGroup, QComboBox, QDialog, QFrame, QHBoxLayout, QLabel, QPushButton,
                                 QScrollArea, QStackedWidget, QToolButton, QVBoxLayout, QWidget)

BASE_QSS = ""     # the look now comes from theme_qss() (Bhoomi Mitra colours), applied to every window
GREEN, DARK_GREEN, ORANGE, DARK_ORANGE, PALE_GREEN = "#2e7d32", "#1b5e20", "#ef6c00", "#bf360c", "#e8f5e9"
PRIMARY_QSS_OLD = ("QPushButton { background: #2e7d32; color: white; font-weight: bold; padding: 5px 16px; "
               "border-radius: 4px; border: 1px solid #1b5e20; min-height: 26px; } "
               "QPushButton:hover { background: #388e3c; } "
               "QPushButton:disabled { background: #c8c8c8; color: #f5f5f5; border: 1px solid #b0b0b0; }")
PRIMARY_QSS = ("QPushButton { background: qlineargradient(x1:0,y1:0,x2:0,y2:1, stop:0 #ff9800, stop:1 #ef6c00); "
               "color: white; font-weight: bold; font-size: 10pt; padding: 6px 18px; border-radius: 6px; "
               "border: 1px solid #bf360c; min-height: 30px; } "
               "QPushButton:hover { background: #f57c00; } QPushButton:pressed { background: #e65100; } "
               "QPushButton:disabled { background: #c8c8c8; color: #f5f5f5; border: 1px solid #b0b0b0; }")
MODE_QSS = ("QPushButton:checked { background: #1565c0; color: white; font-weight: bold; }")
# Every choice in the plugin looks like a real, raised BUTTON (border, shade, hover) - never like plain text.
# Switched on = solid green with a tick; switched off = light grey with a clear border.
TOGGLE_QSS = ("QPushButton { background: qlineargradient(x1:0,y1:0,x2:0,y2:1, stop:0 #ffffff, stop:1 #e3e8ec); "
              "color: #263238; border: 1px solid #78909c; border-radius: 5px; padding: 4px 12px; "
              "min-height: 24px; font-weight: 600; } "
              "QPushButton:hover { background: #fff8e1; border: 1px solid #ef6c00; } "
              "QPushButton:pressed { background: #cfd8dc; } "
              "QPushButton:checked { background: #2e7d32; color: white; border: 1px solid #1b5e20; } "
              "QPushButton:checked:hover { background: #388e3c; } "
              "QPushButton:disabled { color: #9e9e9e; background: #eceff1; border: 1px solid #cfd8dc; }")


def toggle_button(text, tip="", checked=False, tick=True):
    """A switch that looks like a button.  Drop-in for QCheckBox / QRadioButton (toggled, isChecked, setChecked).
    When it is on, a tick is shown in front of the text."""
    b = QPushButton()
    b.setCheckable(True)
    b.setAutoDefault(False)
    b.setDefault(False)
    b.setCursor(Qt.CursorShape.PointingHandCursor)
    b.setStyleSheet(TOGGLE_QSS)
    b.setToolTip(tip)
    if tick:
        b.setText(("\u2714 " if checked else "") + text)
        b.toggled.connect(lambda on, t=text: b.setText(("\u2714 " if on else "") + t))
    else:
        b.setText(text)
    b.setChecked(checked)
    return b


def exclusive(*buttons):
    """Make toggle buttons behave like radio buttons (exactly one is on)."""
    g = QButtonGroup(buttons[0].parent() if buttons and buttons[0].parent() is not None else None)
    g.setExclusive(True)
    for b in buttons:
        g.addButton(b)
    buttons[0]._exclusive_group = g
    return g


class ButtonTabs(QWidget):
    """Tabs made of big buttons (instead of the flat text tabs).  Same small API as QTabWidget:
    addTab(widget, text), setCurrentIndex(i), currentIndex(), currentChanged(int)."""
    currentChanged = pyqtSignal(int)

    def __init__(self, parent=None):
        super().__init__(parent)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(4)
        self._row = QHBoxLayout()
        self._row.setSpacing(6)
        lay.addLayout(self._row)
        self._stack = QStackedWidget()
        self._stack.setFrameShape(QFrame.Shape.StyledPanel) if hasattr(self._stack, "setFrameShape") else None
        lay.addWidget(self._stack, 1)
        self._btns = []
        self._group = QButtonGroup(self)
        self._group.setExclusive(True)

    def addTab(self, widget, text, tip=""):
        i = len(self._btns)
        b = toggle_button(text, tip, tick=False)
        b.setStyleSheet(TOGGLE_QSS + " QPushButton { font-size: 10pt; padding: 6px 14px; }")
        self._group.addButton(b)
        self._row.addWidget(b, 1)
        self._btns.append(b)
        self._stack.addWidget(widget)
        b.clicked.connect(lambda *_, k=i: self.setCurrentIndex(k))
        if i == 0:
            b.setChecked(True)
        return i

    def setCurrentIndex(self, i):
        if not 0 <= i < len(self._btns):
            return
        changed = self._stack.currentIndex() != i
        self._btns[i].setChecked(True)
        self._stack.setCurrentIndex(i)
        if changed:
            self.currentChanged.emit(i)

    def currentIndex(self):
        return self._stack.currentIndex()
_KEY = "acre_polygon_splitter/hide_steps/%s"


@contextmanager
def busy_cursor():
    """Show a wait cursor while a longer scan/export runs, always restoring it on exit."""
    app = QApplication.instance()
    if app is not None:
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
    try:
        yield
    finally:
        if app is not None:
            QApplication.restoreOverrideCursor()


def scroll_wrap(widget):
    """Wrap `widget` in a frameless vertical scroll area so tall forms never clip on small screens."""
    sa = QScrollArea()
    sa.setWidgetResizable(True)
    sa.setFrameShape(QFrame.Shape.NoFrame)
    sa.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
    sa.setWidget(widget)
    return sa


def primary(btn):
    """Style `btn` as the main action of its window (green, bold)."""
    btn.setStyleSheet(PRIMARY_QSS)
    btn.setAutoDefault(False)
    return btn


def mode_button(text, tip="", checked=False):
    """A checkable 'tool' button: blue while it is the active tool."""
    b = QPushButton(text)
    b.setCheckable(True)
    b.setChecked(checked)
    b.setToolTip(tip)
    b.setAutoDefault(False)
    b.setStyleSheet(TOGGLE_QSS)
    return b


def info_label(text="", kind="info"):
    """kind: info (grey), ok (green), warn (orange), error (red)."""
    lb = QLabel(text)
    lb.setWordWrap(True)
    lb.setTextFormat(Qt.TextFormat.RichText)
    col = {"info": "#455a64", "ok": "#1b5e20", "warn": "#e65100", "error": "#b71c1c"}.get(kind, "#455a64")
    lb.setStyleSheet("QLabel { color: %s; }" % col)
    return lb


def steps_enabled():
    """Compact UI: step banners are off by default (Quick guide can turn them back on)."""
    try:
        return not QSettings().value("acre_polygon_splitter/hide_all_steps", True, type=bool)
    except Exception:
        return False


def show_steps_again():
    try:
        s = QSettings()
        s.setValue("acre_polygon_splitter/hide_all_steps", False)
        for k in [k for k in s.allKeys() if k.startswith("acre_polygon_splitter/hide_steps/")]:
            s.remove(k)
    except Exception as _exc:
        logging.getLogger(__name__).debug("%s", _exc)


class StepBanner(QFrame):
    """Blue strip with the steps of a tool. The X hides it for that tool (Quick guide brings it back)."""

    def __init__(self, key, text, parent=None):
        super().__init__(parent)
        self.key = key
        self.setObjectName("stepBanner")
        self.setStyleSheet("#stepBanner { background: #fff3e0; border: 1px solid #ffb74d; border-radius: 4px; } "
                           "#stepBanner QLabel { color: #0d2f57; }")
        lay = QHBoxLayout(self)
        lay.setContentsMargins(8, 4, 4, 4)
        lay.setSpacing(4)
        self.lbl = QLabel(text)
        self.lbl.setWordWrap(True)
        self.lbl.setTextFormat(Qt.TextFormat.RichText)
        lay.addWidget(self.lbl, 1)
        self.btn = QToolButton()
        self.btn.setText("✕")
        self.btn.setAutoRaise(True)
        self.btn.setToolTip("Hide these steps (the Bhoomi Mitra logo on the toolbar shows them again)")
        self.btn.clicked.connect(self._hide)
        lay.addWidget(self.btn, 0, Qt.AlignmentFlag.AlignTop)
        if self._hidden():
            self.setVisible(False)

    def _hidden(self):
        try:
            return bool(QSettings().value(_KEY % self.key, False, type=bool))
        except Exception:
            return False

    def _hide(self, *_):
        self.setVisible(False)
        try:
            QSettings().setValue(_KEY % self.key, True)
        except Exception as _exc:
            logging.getLogger(__name__).debug("%s", _exc)


def add_banner(dialog, key, text):
    """Insert a StepBanner at the top of `dialog` (only if its main layout is a vertical box)."""
    if not steps_enabled():
        return None
    lay = dialog.layout()
    if lay is None or not isinstance(lay, QVBoxLayout):
        return None
    b = StepBanner(key, text, dialog)
    lay.insertWidget(0, b)
    return b


class SnapBar(QFrame):
    """AutoCAD-style object-snap bar: a master switch and one button per snap type.

        Endpoint  Midpoint  Intersection  Nearest  Perpendicular  Centre   (+ Ortho for drawing tools)

    The same settings are used by every map tool of the plugin (they are remembered between sessions)."""

    BUTTONS = (("end", "\u25a1 End", "Endpoint: corners / ends of lines and polygons"),
               ("mid", "\u25b3 Mid", "Midpoint of a side"),
               ("int", "\u2715 Cross", "Intersection of two lines / sides"),
               ("near", "\u29d6 Near", "Nearest point ON a line or side (hooks onto the edge)"),
               ("perp", "\u22a5 Perp", "Perpendicular: the point on a line that makes a right angle with the "
                                       "previous point"),
               ("cen", "\u25cb Centre", "Centre of a polygon"))

    def __init__(self, parent=None, ortho=False):
        super().__init__(parent)
        from . import osnap
        self._os = osnap
        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(2)
        self.master = QToolButton()
        self.master.setText("\U0001f9f2 Snap")
        self.master.setCheckable(True)
        self.master.setToolTip("Object snap on / off (F3). When on, the mouse jumps to the points ticked on the right "
                               "and a coloured marker shows what it found.")
        lay.addWidget(self.master)
        self.btns = {}
        for key, text, tip in self.BUTTONS:
            b = QToolButton()
            b.setText(text)
            b.setCheckable(True)
            b.setToolTip(tip)
            b.setAutoRaise(False)
            b.toggled.connect(lambda on, k=key: self._os.settings.set_mode(k, on))
            lay.addWidget(b)
            self.btns[key] = b
        self.ortho_btn = None
        if ortho:
            self.ortho_btn = QToolButton()
            self.ortho_btn.setText("\u27c2 Ortho")
            self.ortho_btn.setCheckable(True)
            self.ortho_btn.setToolTip("Ortho: while drawing, the next point is forced to 0\u00b0 / 90\u00b0 "
                                      "(horizontal / vertical) from the previous point")
            self.ortho_btn.toggled.connect(self._os.settings.set_ortho)
            lay.addWidget(self.ortho_btn)
        lay.addStretch()
        self.setStyleSheet("QToolButton { padding: 2px 5px; } QToolButton:checked { background: #c8e6c9; "
                           "border: 1px solid #2e7d32; font-weight: bold; }")
        self.master.toggled.connect(self._os.settings.set_enabled)
        self._os.settings.changed.connect(self.refresh)
        self.refresh()

    def refresh(self, *_):
        s = self._os.settings
        widgets = [self.master] + list(self.btns.values()) + ([self.ortho_btn] if self.ortho_btn else [])
        for w in widgets:
            w.blockSignals(True)
        self.master.setChecked(s.enabled)
        for k, b in self.btns.items():
            b.setChecked(k in s.modes)
            b.setEnabled(s.enabled)
        if self.ortho_btn:
            self.ortho_btn.setChecked(s.ortho)
        for w in widgets:
            w.blockSignals(False)

    @staticmethod
    def enabled():
        try:
            from . import osnap
            return osnap.settings.enabled
        except Exception:
            return False


_DEF = "acre_polygon_splitter/default/%s"


def restore_choice(combo, key):
    """Select the entry the user chose last time (saved under `key`); keeps the current one when unknown."""
    try:
        saved = QSettings().value(_DEF % key, None)
    except Exception:
        saved = None
    if saved in (None, ""):
        return
    for i in range(combo.count()):
        d = combo.itemData(i)
        if str(d if d is not None else combo.itemText(i)) == str(saved):
            combo.blockSignals(True)
            combo.setCurrentIndex(i)
            combo.blockSignals(False)
            return


def remember_choice(combo, key):
    """The combo starts on the user's last choice and every change is saved - nobody has to pick the unit again.
    The length-unit box is shared by the whole plugin: changing it anywhere (or pressing the unit shortcut /
    toolbar button) changes every open window."""
    restore_choice(combo, key)
    shared = key == "length_unit"

    def save(*_):
        try:
            if combo.currentIndex() < 0:             # the box is being refilled
                return
            d = combo.currentData()
            if shared and d is not None:
                from . import unit_pref
                unit_pref.set_unit(str(d))
            else:
                QSettings().setValue(_DEF % key, str(d if d is not None else combo.currentText()))
        except Exception as _exc:
            logging.getLogger(__name__).debug("%s", _exc)
    combo.currentIndexChanged.connect(save)
    if shared:
        _follow_shared_unit(combo)
    try:
        combo.setToolTip((combo.toolTip() + "\n" if combo.toolTip() else "") + "Your choice is remembered for next time.")
    except Exception as _exc:
        logging.getLogger(__name__).debug("%s", _exc)


def _follow_shared_unit(combo):
    from . import unit_pref

    def on_change(u):
        try:
            for i in range(combo.count()):
                if combo.itemData(i) == u:
                    if combo.currentIndex() != i:
                        combo.setCurrentIndex(i)
                    return
        except RuntimeError as _exc:  # the window is gone
            logging.getLogger(__name__).debug("%s", _exc)

    def gone(*_):
        try:
            unit_pref.bus.changed.disconnect(on_change)
        except Exception as _exc:
            logging.getLogger(__name__).debug("%s", _exc)
    unit_pref.bus.changed.connect(on_change)
    combo.destroyed.connect(gone)


def fit_dialog(dlg, w, h, corner=False):
    """Open `dlg` at about w x h pixels but never bigger than 45 % x 70 % of the screen (so small laptop screens
    keep the map visible).  corner=True puts it in the top-right corner."""
    try:
        geo = dlg.screen().availableGeometry() if hasattr(dlg, "screen") else None
    except Exception:
        geo = None
    try:
        if geo is not None:
            w, h = min(w, int(geo.width() * 0.45)), min(h, int(geo.height() * 0.70))
        dlg.resize(w, h)
        if corner and geo is not None:
            dlg.move(geo.right() - w - 10, geo.top() + 40)
    except Exception:
        try:
            dlg.resize(w, h)
        except Exception as _exc:
            logging.getLogger(__name__).debug("%s", _exc)


def brand_strip(title=""):
    """The Bhoomi Mitra header strip (logo + name + tool name) as a widget - used by windows and by the docked panel."""
    import os
    from qgis.PyQt.QtGui import QPixmap
    base = os.path.dirname(os.path.abspath(__file__))
    pm = QPixmap(os.path.join(base, "logo_small.png"))
    box = QFrame()
    box.setObjectName("brandStrip")
    box.setStyleSheet("#brandStrip { background: qlineargradient(x1:0,y1:0,x2:1,y2:0, stop:0 #1b5e20, "
                      "stop:0.75 #2e7d32, stop:1 #ef6c00); border: none; border-radius: 8px; } "
                      "#brandStrip QLabel { background: transparent; border: none; }")
    h = QHBoxLayout(box)
    h.setContentsMargins(6, 1, 8, 1)
    pic = QLabel()
    if not pm.isNull():
        pic.setPixmap(pm.scaled(20, 20, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation))
    h.addWidget(pic)
    for pre in ("Bhoomi Mitra \u2013 ", "Bhoomi Mitra - ", "Bhoomi Mitra: "):
        if title.startswith(pre):
            title = title[len(pre):]
    txt = QLabel("<span style='font-size:9pt;font-weight:bold;color:#ffffff'>Bhoomi </span>"
                 "<span style='font-size:9pt;font-weight:bold;color:#ffe0b2'>Mitra</span>"
                 + ("<span style='font-size:9pt;color:#ffffff'> &nbsp;|&nbsp; %s</span>" % title if title else ""))
    h.addWidget(txt, 1)
    return box


def add_brand(dialog):
    """Bhoomi Mitra header (logo + name + tool name) at the top of a window - added once."""
    if getattr(dialog, "_brand_done", False):
        return
    lay = dialog.layout()
    if lay is None or not isinstance(lay, QVBoxLayout):
        return
    dialog._brand_done = True
    lay.insertWidget(0, brand_strip(dialog.windowTitle() or ""))


def _theme_qss():
    import os
    base = os.path.dirname(os.path.abspath(__file__)).replace("\\", "/")
    chk, dot = base + "/icon_check.svg", base + "/icon_dot.svg"
    return (
        "QDialog { background: #f7faf7; } "
        "QPushButton { background: qlineargradient(x1:0,y1:0,x2:0,y2:1, stop:0 #ffffff, stop:1 #e3e8ec); "
        "color: #263238; border: 1px solid #78909c; border-radius: 5px; padding: 4px 12px; min-height: 24px; "
        "font-weight: 600; } "
        "QPushButton:hover { background: #fff3e0; border: 1px solid #ef6c00; } "
        "QPushButton:pressed { background: #cfd8dc; } "
        "QPushButton:checked { background: #2e7d32; color: white; border: 1px solid #1b5e20; } "
        "QPushButton:disabled { color: #9e9e9e; background: #eceff1; border: 1px solid #cfd8dc; } "
        # check boxes and radio buttons are drawn as buttons too
        "QCheckBox, QRadioButton { background: qlineargradient(x1:0,y1:0,x2:0,y2:1, stop:0 #ffffff, stop:1 #e3e8ec); "
        "border: 1px solid #78909c; border-radius: 5px; padding: 4px 8px; min-height: 22px; font-weight: 600; "
        "spacing: 7px; color: #263238; } "
        "QCheckBox:hover, QRadioButton:hover { background: #fff3e0; border: 1px solid #ef6c00; } "
        "QCheckBox:checked, QRadioButton:checked { background: #2e7d32; color: white; border: 1px solid #1b5e20; } "
        "QCheckBox:disabled, QRadioButton:disabled { color: #9e9e9e; background: #eceff1; border: 1px solid #cfd8dc; } "
        "QCheckBox::indicator, QRadioButton::indicator { width: 15px; height: 15px; background: white; "
        "border: 1px solid #546e7a; border-radius: 3px; } "
        "QRadioButton::indicator { border-radius: 8px; } "
        "QCheckBox::indicator:checked { image: url(%s); border: 1px solid #1b5e20; } "
        "QRadioButton::indicator:checked { image: url(%s); border: 1px solid #1b5e20; } "
        # tabs are buttons
        "QTabWidget::pane { border: 1px solid #a5d6a7; border-radius: 5px; padding: 4px; background: white; } "
        "QTabBar::tab { background: qlineargradient(x1:0,y1:0,x2:0,y2:1, stop:0 #ffffff, stop:1 #e3e8ec); "
        "color: #263238; border: 1px solid #78909c; border-radius: 5px; padding: 6px 14px; margin: 2px 3px 4px 0; "
        "font-weight: 600; } "
        "QTabBar::tab:hover { background: #fff3e0; border: 1px solid #ef6c00; } "
        "QTabBar::tab:selected { background: #2e7d32; color: white; border: 1px solid #1b5e20; } "
        # group boxes with the logo green
        "QGroupBox { font-weight: bold; color: #1b5e20; border: 1px solid #a5d6a7; border-radius: 6px; "
        "margin-top: 10px; padding-top: 8px; background: rgba(232,245,233,90); } "
        "QGroupBox::title { subcontrol-origin: margin; subcontrol-position: top left; left: 8px; padding: 0 5px; "
        "color: #1b5e20; } "
        # inputs
        "QLineEdit, QComboBox, QSpinBox, QDoubleSpinBox, QPlainTextEdit, QTextEdit { background: white; "
        "border: 1px solid #90a4ae; border-radius: 4px; padding: 2px 4px; min-height: 22px; "
        "selection-background-color: #ef6c00; } "
        "QLineEdit:focus, QComboBox:focus, QSpinBox:focus, QDoubleSpinBox:focus, QPlainTextEdit:focus, "
        "QTextEdit:focus { border: 2px solid #ef6c00; } "
        "QHeaderView::section { background: #2e7d32; color: white; font-weight: bold; padding: 4px; "
        "border: 1px solid #1b5e20; } "
        "QTableWidget, QListWidget, QTreeWidget { border: 1px solid #a5d6a7; border-radius: 4px; "
        "alternate-background-color: #f1f8f1; selection-background-color: #ffcc80; selection-color: #263238; } "
        "QProgressBar { border: 1px solid #a5d6a7; border-radius: 4px; text-align: center; } "
        "QProgressBar::chunk { background: #ef6c00; border-radius: 3px; } "
        "QToolTip { background: #fff8e1; color: #263238; border: 1px solid #ef6c00; } "
    ) % (chk, dot)


_THEME = {"qss": None}


def theme_qss():
    if _THEME["qss"] is None:
        _THEME["qss"] = _theme_qss()
    return _THEME["qss"]


_LOGO = {"icon": None}


def logo_icon():
    """The Bhoomi Mitra logo as a window icon (title bar / task bar)."""
    if _LOGO["icon"] is None:
        import os
        from qgis.PyQt.QtGui import QIcon
        _LOGO["icon"] = QIcon(os.path.join(os.path.dirname(os.path.abspath(__file__)), "icon_bhoomi_mitra.png"))
    return _LOGO["icon"]


def _ours(widget):
    """True for a window of this plugin, or a message / input / colour box opened from one."""
    pkg = __package__ or "acre_polygon_splitter"
    w = widget
    while w is not None:
        try:
            if w.__class__.__module__.startswith(pkg):
                return True
            if (w.windowTitle() or "").startswith("Bhoomi Mitra"):
                return True
            w = w.parentWidget()
        except Exception:
            return False
    return False


def apply_theme(dialog):
    """Bhoomi Mitra colours + button look + logo header on a tool window (once per window)."""
    if getattr(dialog, "_theme_done", False):
        return
    dialog._theme_done = True
    try:
        dialog.setWindowIcon(logo_icon())
    except Exception as _exc:
        logging.getLogger(__name__).debug("%s", _exc)
    try:
        dialog.setStyleSheet(theme_qss() + " " + (dialog.styleSheet() or ""))
    except Exception as _exc:
        logging.getLogger(__name__).debug("%s", _exc)
    try:
        add_brand(dialog)
    except Exception as _exc:
        logging.getLogger(__name__).debug("%s", _exc)


class _ThemeFilter(QObject):
    """Gives EVERY window of this plugin the same look and the logo header, the moment it is shown."""

    def eventFilter(self, obj, ev):
        try:
            if ev.type() == QEvent.Type.Show and isinstance(obj, QDialog):
                if obj.__class__.__module__.startswith(__package__ or "acre_polygon_splitter"):
                    apply_theme(obj)                       # tool window: logo header + logo icon
                elif not getattr(obj, "_bm_icon", False) and _ours(obj):
                    obj._bm_icon = True                    # message / input / colour box of a tool: logo icon
                    obj.setWindowIcon(logo_icon())
                    if not (obj.windowTitle() or "").startswith("Bhoomi Mitra"):
                        t = obj.windowTitle() or ""
                        obj.setWindowTitle("Bhoomi Mitra \u2013 " + t if t else "Bhoomi Mitra")
        except Exception as _exc:
            logging.getLogger(__name__).debug("%s", _exc)
        return False


def install_theme():
    f = _ThemeFilter()
    app = QApplication.instance()
    if app is not None:
        app.installEventFilter(f)
    return f


def remove_theme(f):
    app = QApplication.instance()
    if app is not None and f is not None:
        try:
            app.removeEventFilter(f)
        except Exception as _exc:
            logging.getLogger(__name__).debug("%s", _exc)
