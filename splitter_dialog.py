import logging
# -*- coding: utf-8 -*-
import re

from qgis.PyQt.QtCore import QSize, Qt, QTimer, pyqtSignal
from qgis.PyQt.QtWidgets import (
    QDialog, QVBoxLayout, QHBoxLayout, QGroupBox, QRadioButton, QSpinBox,
    QDoubleSpinBox, QLineEdit, QComboBox, QCheckBox, QPushButton, QLabel,
    QDialogButtonBox, QMessageBox, QGridLayout, QToolButton, QButtonGroup, QWidget, QScrollArea, QFrame)

from . import resurvey_calc as rc
from .diagrams import (MethodGuide, PartsPreview, method_icon, ordinal, PALETTE)
from .splitter_core import SplitError, SplitParams, UNITS, ground_area, preview_split
from .ui_kit import primary, restore_choice

# (combo text, unit key); key None = ratio, "pct" = percentage of the whole (the rest is added automatically)
AREA_CHOICES = [("Ratio (all parts: 1 : 2 : 1)", None), ("Acres", "acre"), ("Hectares", "ha"),
                ("Square metres", "sqm"), ("Square feet", "sqft"), ("Layer units\u00b2", "layer"),
                ("Percentage of whole (%)", "pct")]
LENGTH_CHOICES = [("Ratio (all parts: 1 : 2 : 1)", None), ("Metres", "m"), ("Feet", "ft"),
                  ("Gunter's links", "lk"), ("Metric links", "ml"),
                  ("Layer units", "layer"), ("Percentage of whole (%)", "pct")]

DIRECTIONS = [  # key, button text, tooltip
    ("parallel", "Parallel", "Cut lines run parallel to the long side of the polygon."),
    ("perpendicular", "Perpendicular", "Cut lines run across the long side of the polygon."),
    ("horizontal", "Horizontal", "Cut lines run West\u2013East (parts numbered South \u2192 North)."),
    ("vertical", "Vertical", "Cut lines run North\u2013South (parts numbered West \u2192 East)."),
    ("free", "Free angle", "Cut lines at an angle you type or pick on the map."),
]

MAX_LIVE_VERTICES = 3000        # bigger polygons: preview only on demand


class SplitterDialog(QDialog):
    pickRequested = pyqtSignal()

    def __init__(self, layer, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Bhoomi Mitra \u2013 Split")
        self.setModal(False)
        self._layer = layer
        self._choices = AREA_CHOICES
        # The window may never be taller than the screen: the options on the left scroll, and the "Split polygon"
        # button stays pinned at the bottom - however many parts are typed.
        outer = QVBoxLayout(self)
        body = QHBoxLayout()
        left_w = QWidget()
        left = QVBoxLayout(left_w)
        left.setContentsMargins(0, 0, 6, 0)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        scroll.setWidget(left_w)
        self._left_w, self._sized = left_w, False
        right = QVBoxLayout()
        body.addWidget(scroll, 3)
        body.addLayout(right, 2)
        outer.addLayout(body, 1)
        try:
            geo = self.screen().availableGeometry()
            self.resize(min(760, int(geo.width() * 0.65)), min(540, int(geo.height() * 0.72)))
        except Exception:
            self.resize(740, 520)

        # ---- 1. extent -------------------------------------------------
        g1 = QGroupBox("1. How big should the parts be?")
        l1 = QVBoxLayout(g1)
        row = QHBoxLayout()
        row.addWidget(QLabel("Divide by:"))
        self.cb_by = QComboBox()
        self.cb_by.addItems(["Area", "Length (along the numbering arrow)"])
        row.addWidget(self.cb_by, 1)
        l1.addLayout(row)

        self.rb_equal = QRadioButton("Equal parts")
        self.rb_equal.setChecked(True)
        l1.addWidget(self.rb_equal)
        self.w_eq = QWidget()
        leq = QHBoxLayout(self.w_eq)
        leq.setContentsMargins(18, 0, 0, 0)
        leq.setSpacing(4)
        leq.addWidget(QLabel("Number of parts:"))
        self.sp_n = QSpinBox()
        self.sp_n.setRange(2, 1000)
        self.sp_n.setValue(2)
        leq.addWidget(self.sp_n)
        for _qn in (2, 3, 4, 5):
            _qb = QToolButton()
            _qb.setText(str(_qn))
            _qb.setToolTip("Set %d equal parts" % _qn)
            _qb.setAutoRaise(True)
            _qb.clicked.connect(lambda _c=False, n=_qn: self.sp_n.setValue(n))
            leq.addWidget(_qb)
        leq.addStretch()
        l1.addWidget(self.w_eq)

        self.rb_parts = QRadioButton("Unequal parts \u2013 type each part; the LAST part is calculated automatically")
        self.ed_values = QLineEdit()
        self.ed_values.setPlaceholderText("e.g.  1, 1.5, 2    \u2192  Part 1 = 1,  Part 2 = 1.5,  Part 3 = 2,  "
                                          "Part 4 = what is left")
        self.cb_units = QComboBox()
        self.sp_dec = QSpinBox()
        self.sp_dec.setRange(0, 10)
        self.sp_dec.setValue(3)
        l1.addWidget(self.rb_parts)
        self.w_parts = QWidget()
        lp_in = QVBoxLayout(self.w_parts)
        lp_in.setContentsMargins(18, 0, 0, 0)
        lp_in.setSpacing(3)
        lp_in.addWidget(self.ed_values)
        row = QHBoxLayout()
        row.addWidget(QLabel("Unit:"))
        row.addWidget(self.cb_units, 1)
        lp_in.addLayout(row)
        l1.addWidget(self.w_parts)

        # ---- third way: RESURVEY - the present extent shared in proportion to the OLD extents -------------
        self.rb_resurvey = QRadioButton("Resurvey \u2013 share the PRESENT extent in proportion to the OLD extents")
        self.rb_resurvey.setToolTip("The survey number was 1.00 ac, the resurvey gives 0.95 ac (or 1.05 ac). Type the old "
                                    "extent of each pattadar: every part gets its old extent x (present / old), so the "
                                    "shortage or excess is shared in proportion.")
        self.ed_old = QLineEdit()
        self.ed_old.setPlaceholderText("Old extent of each pattadar, e.g.  0.25, 0.25, 0.25, 0.25")
        self.ed_old_total = QLineEdit()
        self.ed_old_total.setPlaceholderText("Old extent of the whole survey number (empty = the sum of the above)")
        self.cb_rs_unit = QComboBox()
        for lab, key in (("acres", "acre"), ("hectares", "ha"), ("sq. metres", "sqm"), ("sq. feet", "sqft")):
            self.cb_rs_unit.addItem(lab, key)
        restore_choice(self.cb_rs_unit, "split_rs_unit")
        self.cb_rs_unit.currentIndexChanged.connect(self._save_rs_unit)
        self.w_rs = QWidget()
        lrs = QVBoxLayout(self.w_rs)
        lrs.setContentsMargins(18, 0, 0, 0)
        lrs.setSpacing(3)
        lrs.addWidget(self.ed_old)
        lrs.addWidget(self.ed_old_total)
        r2 = QHBoxLayout()
        r2.addWidget(QLabel("Extents are in:"))
        r2.addWidget(self.cb_rs_unit)
        r2.addStretch()
        lrs.addLayout(r2)
        self.lbl_rs = QLabel()
        self.lbl_rs.setWordWrap(True)
        self.lbl_rs.setTextFormat(Qt.TextFormat.RichText)
        self.lbl_rs.setAlignment(Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignLeft)
        rs_scroll = QScrollArea()                       # many parts: the old / new table scrolls inside its own box
        rs_scroll.setWidgetResizable(True)
        rs_scroll.setFrameShape(QFrame.Shape.NoFrame)
        rs_scroll.setMaximumHeight(190)
        rs_scroll.setWidget(self.lbl_rs)
        lrs.addWidget(rs_scroll)
        l1.addWidget(self.rb_resurvey)
        l1.addWidget(self.w_rs)
        self.mode_group = QButtonGroup(self)
        for _rb in (self.rb_equal, self.rb_parts, self.rb_resurvey):
            self.mode_group.addButton(_rb)
        row = QHBoxLayout()
        self.lbl_area = QLabel()
        row.addWidget(self.lbl_area, 1)
        row.addWidget(QLabel("Decimals:"))
        row.addWidget(self.sp_dec)
        l1.addLayout(row)
        self.lbl_rest = QLabel()
        self.lbl_rest.setWordWrap(True)
        self.lbl_rest.setTextFormat(Qt.TextFormat.RichText)
        self._update_rest_live()
        lp_in.addWidget(self.lbl_rest)
        self.lbl_hint = QLabel()
        self.lbl_hint.setWordWrap(True)
        l1.addWidget(self.lbl_hint)
        self.lbl_legend = QLabel()
        self.lbl_legend.setWordWrap(True)
        self.lbl_legend.setTextFormat(Qt.TextFormat.RichText)
        l1.addWidget(self.lbl_legend)
        left.addWidget(g1)

        # ---- 2. direction ---------------------------------------------
        g2 = QGroupBox("2. Which way should the cut lines run?")
        l2 = QVBoxLayout(g2)
        grid = QGridLayout()
        self.dir_group = QButtonGroup(self)
        self.dir_buttons = {}
        for i, (key, text, tip) in enumerate(DIRECTIONS):
            b = QToolButton()
            b.setCheckable(True)
            b.setText(text)
            b.setToolTip(tip)
            b.setIcon(method_icon(key, 44))
            b.setIconSize(QSize(44, 44))
            b.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextUnderIcon)
            b.setMinimumWidth(78)
            self.dir_group.addButton(b)
            self.dir_buttons[key] = b
            grid.addWidget(b, 0, i)
        self.dir_buttons["parallel"].setChecked(True)
        l2.addLayout(grid)

        self.w_free = QWidget()
        lfree = QVBoxLayout(self.w_free)
        lfree.setContentsMargins(0, 2, 0, 2)
        lfree.setSpacing(3)
        row = QHBoxLayout()
        row.addWidget(QLabel("Angle (\u00b0 CCW from east):"))
        self.sp_angle = QDoubleSpinBox()
        self.sp_angle.setRange(0, 360)
        self.sp_angle.setDecimals(3)
        self.btn_pick = QPushButton("Pick on map\u2026")
        row.addWidget(self.sp_angle)
        row.addWidget(self.btn_pick)
        lfree.addLayout(row)
        self.cb_apply = QComboBox()
        self.cb_apply.addItems(["Angle is the direction of the cut lines",
                                "Angle is the numbering direction (order of parts)"])
        lfree.addWidget(self.cb_apply)
        l2.addWidget(self.w_free)

        self.chk_rev = QCheckBox("Reverse numbering (Part 1 starts on the other side)")
        self.chk_rev.setIcon(method_icon("reverse", 28))
        l2.addWidget(self.chk_rev)
        self.chk_straight = QCheckBox("Keep all cut lines parallel (don't match opposite side lengths)")
        self.chk_straight.setIcon(method_icon("straight", 28))
        l2.addWidget(self.chk_straight)
        note = QLabel("By default both opposite sides are divided in the same proportions "
                      "(equal lengths where the sides are equally long).")
        note.setWordWrap(True)
        l2.addWidget(note)
        left.addWidget(g2)

        # ---- 3. attributes --------------------------------------------
        g3 = QGroupBox("3. Attributes")
        l3 = QVBoxLayout(g3)
        l3.addWidget(QLabel("All parts keep the original attributes (same label).\n"
                            "Part 1 overwrites the original feature."))
        row = QHBoxLayout()
        self.chk_suffix = QCheckBox("Append _1, _2\u2026 to field:")
        self.cb_field = QComboBox()
        for f in layer.fields():
            if f.typeName().lower().startswith(("string", "text", "varchar", "char")):
                self.cb_field.addItem(f.name())
        row.addWidget(self.chk_suffix)
        row.addWidget(self.cb_field)
        l3.addLayout(row)
        if self.cb_field.count() == 0:
            self.chk_suffix.setEnabled(False)
        left.addWidget(g3)

        self.buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        self._ok = self.buttons.button(QDialogButtonBox.StandardButton.Ok)
        self._ok.setText("Split polygon")
        primary(self._ok)
        outer.addWidget(self.buttons)                   # always visible, outside the scrolling options

        # ---- right column: live preview + method guide -----------------
        gp = QGroupBox("Live preview on your polygon")
        lp = QVBoxLayout(gp)
        self.preview = PartsPreview()
        lp.addWidget(self.preview)
        self.lbl_prev = QLabel()
        self.lbl_prev.setWordWrap(True)
        lp.addWidget(self.lbl_prev)
        row = QHBoxLayout()
        self.btn_refresh = QPushButton("Refresh preview")
        row.addStretch()
        row.addWidget(self.btn_refresh)
        lp.addLayout(row)
        right.addWidget(gp, 3)

        gg = QGroupBox("How this method works")
        lg = QVBoxLayout(gg)
        self.guide = MethodGuide()
        lg.addWidget(self.guide)
        right.addWidget(gg, 3)

        # ---- wiring ----------------------------------------------------
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.setInterval(350)
        self._timer.timeout.connect(self._refresh_preview)

        for w in (self.rb_equal, self.rb_parts, self.chk_suffix, self.chk_rev):
            w.toggled.connect(self._sync)
        for b in self.dir_buttons.values():
            b.toggled.connect(self._sync)
        self.ed_values.textChanged.connect(self._sync)
        self.cb_by.currentIndexChanged.connect(self._by_changed)
        self.cb_units.currentIndexChanged.connect(self._save_unit)
        from . import unit_pref
        unit_pref.bus.changed.connect(self._global_unit_changed)
        self.destroyed.connect(lambda *_: self._drop_unit_link())
        unit_pref.install_shortcut(self)
        self.cb_units.currentIndexChanged.connect(self._update_area)
        self.cb_units.currentIndexChanged.connect(self._update_hint)
        self.sp_dec.valueChanged.connect(self._update_area)
        self.sp_dec.valueChanged.connect(self._update_rest_live)
        self.cb_units.currentIndexChanged.connect(self._update_rest_live)
        # anything that changes the result -> debounced preview
        for w in (self.rb_equal, self.rb_parts, self.rb_resurvey, self.chk_rev, self.chk_straight):
            w.toggled.connect(self._schedule)
        for w in (self.rb_resurvey,):
            w.toggled.connect(self._sync)
            w.toggled.connect(self._update_area)
        self.ed_old.textChanged.connect(self._schedule)
        self.ed_old_total.textChanged.connect(self._schedule)
        self.cb_rs_unit.currentIndexChanged.connect(self._schedule)
        self.cb_rs_unit.currentIndexChanged.connect(self._update_area)
        for b in self.dir_buttons.values():
            b.toggled.connect(self._schedule)
        self.sp_n.valueChanged.connect(self._schedule)
        self.sp_angle.valueChanged.connect(self._schedule)
        self.sp_dec.valueChanged.connect(self._schedule)
        self.ed_values.textChanged.connect(self._schedule)
        self.cb_units.currentIndexChanged.connect(self._schedule)
        self.cb_by.currentIndexChanged.connect(self._schedule)
        self.cb_apply.currentIndexChanged.connect(self._schedule)
        self.btn_refresh.clicked.connect(lambda *_: self._refresh_preview(force=True))
        # NOTE: clicked sends a bool; wrap it so emit() gets no argument
        self.btn_pick.clicked.connect(lambda *_: self.pickRequested.emit())
        for _ed in (self.ed_values, self.ed_old, self.ed_old_total):
            _ed.returnPressed.connect(self._try_accept)
        self.buttons.accepted.connect(self._try_accept)
        self.buttons.rejected.connect(self.reject)
        self._by_changed()
        self._refresh_preview()

    # ------------------------------------------------------------------
    def showEvent(self, e):
        """Size the window from the real font size (large Windows text scaling), within the screen."""
        super().showEvent(e)
        if self._sized:
            return
        self._sized = True
        try:
            geo = self.screen().availableGeometry()
            em = self.fontMetrics().height()
            need = self._left_w.sizeHint().width() + 320 + 3 * em
            w = min(max(need, 48 * em), int(geo.width() * 0.95))
            h = min(36 * em, int(geo.height() * 0.88))
            self.resize(w, h)
            self.setSizeGripEnabled(True)
            self.move(geo.left() + (geo.width() - w) // 2, geo.top() + (geo.height() - h) // 3)
        except Exception as _exc:
            logging.getLogger(__name__).debug("%s", _exc)

    def _direction(self):
        for k, b in self.dir_buttons.items():
            if b.isChecked():
                return k
        return "parallel"

    def _save_unit(self, *_):
        try:
            from qgis.PyQt.QtCore import QSettings
            key = "split_len_unit" if self.cb_by.currentIndex() == 1 else "split_area_unit"
            QSettings().setValue("acre_polygon_splitter/default/" + key, self.cb_units.currentText())
            if self.cb_by.currentIndex() == 1 and self._unit_key() in ("m", "lk", "ml"):
                from . import unit_pref                 # the plugin-wide unit follows this choice
                unit_pref.set_unit(self._unit_key())
        except Exception as _exc:
            logging.getLogger(__name__).debug("%s", _exc)

    def _pick_global_unit(self, unit=None):
        from . import unit_pref
        unit = unit or unit_pref.get_unit()
        for i, (_t, k) in enumerate(self._choices):
            if k == unit:
                self.cb_units.setCurrentIndex(i)
                return True
        return False

    def _drop_unit_link(self):
        try:
            from . import unit_pref
            unit_pref.bus.changed.disconnect(self._global_unit_changed)
        except Exception as _exc:
            logging.getLogger(__name__).debug("%s", _exc)

    def _global_unit_changed(self, unit):
        try:
            if self.cb_by.currentIndex() == 1 and self._unit_key() != unit:
                self._pick_global_unit(unit)
        except RuntimeError as _exc:  # window already closed
            logging.getLogger(__name__).debug("%s", _exc)

    def _by_changed(self, *_):
        self._choices = LENGTH_CHOICES if self.cb_by.currentIndex() == 1 else AREA_CHOICES
        by_len = self.cb_by.currentIndex() == 1
        self.rb_resurvey.setEnabled(not by_len)            # extents are areas
        if by_len and self.rb_resurvey.isChecked():
            self.rb_equal.setChecked(True)
        self.cb_units.blockSignals(True)
        self.cb_units.clear()
        self.cb_units.addItems([t for t, _k in self._choices])
        self.cb_units.setCurrentIndex(1)      # acres / metres by default
        restore_choice(self.cb_units, "split_len_unit" if self.cb_by.currentIndex() == 1 else "split_area_unit")
        if self.cb_by.currentIndex() == 1:             # lengths: the plugin-wide unit (meters / links / metric links)
            self._pick_global_unit()
        self.cb_units.blockSignals(False)
        self._update_hint()
        self._sync()
        self._update_area()

    def _update_hint(self, *_):
        by_len = self.cb_by.currentIndex() == 1
        what = "length" if by_len else "area"
        if self._unit_key() is None:
            txt = ("Ratio: type a number for EVERY part (1, 2, 1 = parts in the proportion 1 : 2 : 1). "
                   "Choose %s or %% in the Unit box if you want the last part calculated automatically."
                   % ("Metres / Feet" if by_len else "Acres / Hectares"))
        else:
            txt = ("Type every part EXCEPT the last one. Whatever %s is left over is added "
                   "automatically as the last part%s." % (what, " (measured along the numbering arrow)" if by_len else ""))
        self.lbl_hint.setText(txt)

    def _sync(self, *_):
        eq = self.rb_equal.isChecked()
        parts = self.rb_parts.isChecked()
        rs = self.rb_resurvey.isChecked()
        self.w_eq.setVisible(eq)
        self.w_parts.setVisible(parts)
        self.lbl_hint.setVisible(parts)
        self.lbl_legend.setVisible(not eq)
        self.w_rs.setVisible(rs)
        free = self._direction() == "free"
        self.w_free.setVisible(free)
        self.cb_field.setEnabled(self.chk_suffix.isChecked())
        self._update_rest_live()
        vals = None if eq else self._values_now()
        if vals:
            self.guide.set_method("unequal", self.chk_rev.isChecked(), vals[:5])
        else:
            self.guide.set_method(self._direction(), self.chk_rev.isChecked(), None)

    def refresh_selection(self):
        self._update_area()
        self._update_rest_live()
        self._refresh_preview()

    def _update_rest_live(self):
        """Immediately show the remaining area/length while typing in Unequal parts mode."""
        if not self.rb_parts.isChecked():
            self.lbl_rest.setVisible(False)
            return
        vals = self._parse_values()
        if not vals:
            self.lbl_rest.setVisible(False)
            return
        key = self._unit_key()
        d = self.sp_dec.value()
        n = len(vals)
        if key is None:
            self._show_rest("Ratio: all %d parts come from your %d numbers. Choose Acres, Hectares or %% in the "
                            "Unit box to let the last part be calculated for you." % (n, n), "info")
            return
        feat = self._first_feature()
        if feat is None:
            return
        geom = feat.geometry()
        if key == "pct":
            rem = 100.0 - sum(vals)
            if rem > 1e-9:
                au = UNITS[self._area_key()][0]
                extra = ""
                if self.cb_by.currentIndex() == 0:
                    try:
                        tot = ground_area(self._layer, geom, self._area_key())
                        extra = " (%.*f %s)" % (d, tot * rem / 100.0, au)
                    except Exception as _exc:
                        logging.getLogger(__name__).debug("%s", _exc)
                self._show_rest("You entered %.4g %% of 100 %%. <b>Part %d = remaining %.4g %%%s</b>"
                                % (sum(vals), n + 1, rem, extra))
            elif abs(rem) <= 1e-6:
                self._show_rest("Your values add up to 100 %% – no remaining part (%d parts)." % n, "info")
            else:
                self._show_rest("<b>Total exceeds 100 %% (%.4g %%).</b>" % sum(vals), "error")
            return
        if self.cb_by.currentIndex() == 0 and key in UNITS:
            try:
                tot = ground_area(self._layer, geom, key)
                rem = tot - sum(vals)
                u = UNITS[key][0]
                if rem > 1e-9:
                    self._show_rest("You entered %.*f of %.*f %s. <b>Part %d = remaining area</b>: <b>%.*f %s</b>"
                                    % (d, sum(vals), d, tot, u, n + 1, d, rem, u))
                elif abs(rem) <= 10 ** (-d):
                    self._show_rest("Your values use up the whole polygon – no remaining part (%d parts)." % n,
                                    "info")
                else:
                    self._show_rest("<b>Entered sum (%.*f %s) exceeds polygon area (%.*f %s).</b>"
                                    % (d, sum(vals), u, d, tot, u), "error")
            except Exception as _exc:
                logging.getLogger(__name__).debug("%s", _exc)

    def _unit_key(self):
        return self._choices[self.cb_units.currentIndex()][1]

    def _rs_key(self):
        return self.cb_rs_unit.currentData() or "acre"

    def _save_rs_unit(self, *_):
        try:
            from qgis.PyQt.QtCore import QSettings
            QSettings().setValue("acre_polygon_splitter/default/split_rs_unit", str(self.cb_rs_unit.currentData()))
        except Exception as _exc:
            logging.getLogger(__name__).debug("%s", _exc)

    def _values_now(self):
        """The numbers that drive the split in the 'parts' and 'resurvey' ways (None when not usable)."""
        if self.rb_resurvey.isChecked():
            old = rc.parse_extents(self.ed_old.text())
            if old is None:
                return None
            pl = rc.plan(old, rc.parse_number(self.ed_old_total.text()), 1.0)
            return None if pl["error"] else pl["ratios"]
        return self._parse_values()

    def _rs_plan(self, geom):
        """The resurvey plan for `geom` (present extent = its area), or None when the old extents are missing."""
        old = rc.parse_extents(self.ed_old.text())
        if old is None:
            return None
        present = ground_area(self._layer, geom, self._rs_key())
        return rc.plan(old, rc.parse_number(self.ed_old_total.text()), present)

    def _rs_table(self, pl, d):
        unit = UNITS[self._rs_key()][0]
        head = "style='background:#e3f2fd;'"
        rows = ["<tr %s><th>Part</th><th>Old (%s)</th><th>New (%s)</th><th>Change</th></tr>" % (head, unit, unit)]
        for lab, old, new, ch, _pct in pl["rows"]:
            rows.append("<tr><td align='center'>%s</td><td align='right'>%.*f</td><td align='right'><b>%.*f</b></td>"
                        "<td align='right' style='color:%s'>%+.*f</td></tr>"
                        % (lab, d, old, d, new, "#2e7d32" if ch >= 0 else "#c62828", d, ch))
        tot_old = sum(r[1] for r in pl["rows"])
        tot_new = sum(r[2] for r in pl["rows"])
        rows.append("<tr %s><td align='center'><b>Total</b></td><td align='right'>%.*f</td><td align='right'>"
                    "<b>%.*f</b></td><td align='right'>%+.*f</td></tr>" % (head, d, tot_old, d, tot_new, d,
                                                                         tot_new - tot_old))
        pct = (pl["factor"] - 1.0) * 100.0
        word = "more" if pct > 0 else "less" if pct < 0 else "same"
        head_txt = ("Present extent <b>%.*f %s</b> against old <b>%.*f %s</b>: <b>%.2f %% %s</b> "
                    "(every part x %.6f)." % (d, tot_new, unit, d, pl["basis"], unit, abs(pct), word, pl["factor"]))
        note = ("<br><i>%s</i>" % pl["note"]) if pl["note"] else ""
        return head_txt + note + "<table border='1' cellspacing='0' cellpadding='3'>%s</table>" % "".join(rows)

    def _area_key(self):
        """Unit used for reporting areas."""
        if self.rb_resurvey.isChecked():
            return self._rs_key()
        if self.cb_by.currentIndex() == 0 and self._unit_key() in UNITS:
            return self._unit_key()
        return "acre"

    def _update_area(self, *_):
        key = self._area_key()
        try:
            total = sum(ground_area(self._layer, f.geometry(), key)
                        for f in self._layer.getSelectedFeatures() if f.hasGeometry())
            self.lbl_area.setText("Selected polygon area: %.*f %s"
                                  % (self.sp_dec.value(), total, UNITS[key][0]))
        except Exception:
            self.lbl_area.setText("")

    def set_angle(self, deg):
        self.dir_buttons["free"].setChecked(True)
        self.sp_angle.setValue(deg % 360.0)

    def _parse_values(self):
        txt = self.ed_values.text().strip()
        if not txt:
            return None
        try:
            vals = [float(v) for v in re.split(r"[,;\s]+", txt) if v]
        except ValueError:
            return None
        if not vals or any(v <= 0 for v in vals):
            return None
        return vals

    def _try_accept(self):
        if self.rb_resurvey.isChecked():
            if self._values_now() is None:
                QMessageBox.warning(self, "Bhoomi Mitra",
                                    "Type the old extent of every pattadar (positive numbers separated by commas). "
                                    "If you typed the old total, the pattadar extents must not add up to more.")
                return
            if len(self._values_now()) < 2:
                QMessageBox.warning(self, "Bhoomi Mitra", "A resurvey split needs at least two pattadars.")
                return
        if self.rb_parts.isChecked():
            vals = self._parse_values()
            has_rest = self._unit_key() is not None
            if vals is None or (len(vals) < 2 and not has_rest):
                QMessageBox.warning(self, "Bhoomi Mitra",
                                    "Enter positive numbers separated by commas "
                                    "(at least two for ratios).")
                return
        self.accept()

    # ------------------------------------------------------------------
    # live preview of the real result
    # ------------------------------------------------------------------
    def _schedule(self, *_):
        self._timer.start()

    def _first_feature(self):
        for f in self._layer.getSelectedFeatures():
            if f.hasGeometry():
                return f
        return None

    def _refresh_preview(self, force=False):
        if isinstance(force, bool) is False:
            force = False
        feat = self._first_feature()
        if feat is None:
            self.preview.clear("No selected polygon.")
            return
        geom = feat.geometry()
        nverts = sum(1 for _ in geom.vertices())
        if nverts > MAX_LIVE_VERTICES and not force:
            self.preview.set_result([], outline=geom,
                                    message="Large polygon \u2013 press \u201cRefresh preview\u201d.")
            return
        self._ok.setEnabled(True)
        self.lbl_rest.setVisible(False)
        self.lbl_rs.setText("")
        if self.rb_resurvey.isChecked():
            pl = self._rs_plan(geom)
            if pl is None or pl["error"] or len(pl["ratios"]) < 2:
                self.preview.set_result([], outline=geom)
                self.lbl_prev.setText("Type the old extent of every pattadar (at least two) to see the parts.")
                self.lbl_legend.setText("")
                if pl is not None and pl["error"]:
                    self.lbl_rs.setText("<span style='color:#b71c1c'><b>%s</b></span>" % pl["error"])
                self._ok.setEnabled(False)
                return
            self.lbl_rs.setText(self._rs_table(pl, self.sp_dec.value()))
        if self.rb_parts.isChecked() and self._parse_values() is None:
            self.preview.set_result([], outline=geom)
            self.lbl_prev.setText("Type the values (e.g. 1, 1.5, 2) to see the numbered parts.")
            self.lbl_legend.setText("")
            self._ok.setEnabled(False)
            return
        try:
            res = preview_split(self._layer, geom, self.params())
        except SplitError as e:
            self.preview.set_result([], outline=geom)
            self.lbl_prev.setText("<span style='color:#b00020'>%s</span>" % e)
            self.lbl_legend.setText("")
            self._show_rest("<b>%s</b>" % e, "error")
            self._ok.setEnabled(False)
            return
        except Exception as e:      # never let a preview kill the dialog
            self.preview.set_result([], outline=geom)
            self.lbl_prev.setText("Preview not available: %s" % e)
            return
        self.preview.set_result(res["parts"], nu=res["nu"], outline=geom)
        key = self._area_key()
        d = self.sp_dec.value()
        unit = UNITS[key][0]
        areas = res["areas"]
        self.lbl_prev.setText("Part 1 starts at the tail of the red arrow, Part %d is at its head. "
                              "(Preview shows the first selected polygon.)" % len(areas))
        vals = self._parse_values() if self.rb_parts.isChecked() else None
        if self.rb_resurvey.isChecked():
            vals = None
        has_rest = bool(vals) and self._unit_key() is not None and len(areas) == len(vals) + 1
        self._update_rest(areas, vals, has_rest, geom)
        chips = []
        for i, a in enumerate(areas):
            name = "Remaining (calculated)" if (has_rest and i == len(areas) - 1) else ordinal(i + 1)
            chips.append("<span style='background-color:%s;color:white;'>&nbsp;%d&nbsp;</span> "
                         "%s: %.*f %s" % (PALETTE[i % len(PALETTE)], i + 1, name, d, a, unit))
        self.lbl_legend.setText("<br>".join(chips[:12]) + ("<br>\u2026" if len(chips) > 12 else ""))
        self.lbl_legend.setVisible(not self.rb_equal.isChecked())

    def _show_rest(self, html, kind="ok"):
        col = {"ok": ("#1b5e20", "#e8f5e9", "#a5d6a7"), "info": ("#455a64", "#eceff1", "#cfd8dc"),
               "error": ("#b71c1c", "#ffebee", "#ef9a9a")}[kind]
        self.lbl_rest.setStyleSheet("QLabel { color: %s; background: %s; border: 1px solid %s; padding: 5px; }" % col)
        self.lbl_rest.setText(html)
        self.lbl_rest.setVisible(True)

    def _update_rest(self, areas, vals, has_rest, geom):
        """The line that tells the user what the LAST part is (so only n-1 values have to be typed)."""
        if not vals:
            self.lbl_rest.setVisible(False)
            return
        key, d, n = self._unit_key(), self.sp_dec.value(), len(vals)
        au = UNITS[self._area_key()][0]
        if key is None:
            self._show_rest("Ratio: all %d parts come from your %d numbers. Choose Acres, Hectares or %% in the "
                            "Unit box to let the last part be calculated for you." % (len(areas), n), "info")
            return
        if not has_rest:
            self._show_rest("Your values use up the whole polygon \u2013 no remaining part (%d parts)." % len(areas),
                            "info")
            return
        entered = ""
        try:
            if key == "pct":
                entered = "You entered %.4g %% of 100 %%. " % sum(vals)
            elif self.cb_by.currentIndex() == 0:
                entered = "You entered %.*f of %.*f %s. " % (d, sum(vals), d, ground_area(self._layer, geom, key),
                                                              UNITS[key][0])
        except Exception:
            entered = ""
        self._show_rest("%s<b>Part %d = the remaining %s</b> (calculated automatically): <b>%.*f %s</b>"
                        % (entered, n + 1, "length" if self.cb_by.currentIndex() == 1 else "area", d, areas[-1], au))

    # ------------------------------------------------------------------
    def params(self):
        p = SplitParams()
        by_len = self.cb_by.currentIndex() == 1
        p.divide_by = "length" if by_len else "area"
        if self.rb_equal.isChecked():
            p.mode, p.n_parts = "equal", self.sp_n.value()
        elif self.rb_resurvey.isChecked():                 # proportionate: a plain ratio of the OLD extents
            p.mode = "parts"
            p.values = self._values_now()
            p.percent, p.absolute = False, False
            p.area_unit = self._rs_key()
        else:
            p.mode = "parts"
            p.values = self._parse_values()
            key = self._unit_key()
            p.percent = key == "pct"
            p.absolute = key not in (None, "pct")
            if by_len:
                p.length_unit = key if p.absolute else "m"
            else:
                p.area_unit = key if p.absolute else "acre"
        if by_len or p.mode == "equal" or self.rb_resurvey.isChecked():
            p.area_unit = self._area_key()      # only used for reporting
        p.direction = self._direction()
        if p.direction == "free":
            p.angle = self.sp_angle.value()
            p.angle_is_sweep = self.cb_apply.currentIndex() == 1
        p.reverse = self.chk_rev.isChecked()
        p.straight = self.chk_straight.isChecked()
        p.decimals = self.sp_dec.value()
        if self.chk_suffix.isChecked() and self.cb_field.count():
            p.suffix_field = self.cb_field.currentText()
        return p

    def done(self, r):
        try:
            self._timer.stop()
        except Exception as _exc:
            logging.getLogger(__name__).debug("%s", _exc)
        super().done(r)
