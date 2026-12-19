# -*- coding: utf-8 -*-
"""Small drawings for the LPM numbering window (inline SVG, so no extra files)."""
from qgis.PyQt.QtCore import QByteArray
from qgis.PyQt.QtGui import QIcon, QPixmap

G, R, ORG, Y, W = "#66bb6a", "#ef9a9a", "#ffcc80", "#fff176", "#ffffff"


def _t(x, y, s, size=11, col="#212121"):
    return ('<text x="%s" y="%s" font-family="Arial" font-size="%s" font-weight="bold" text-anchor="middle" '
            'fill="%s">%s</text>' % (x, y, size, col, s))


def _box(x, y, w, h, fill, label="", size=11):
    return ('<rect x="%s" y="%s" width="%s" height="%s" fill="%s" stroke="#37474f" stroke-width="1.5"/>'
            % (x, y, w, h, fill)) + (_t(x + w / 2.0, y + h / 2.0 + size * 0.36, label, size) if label else "")


def _grid(labels, fills, n):
    s = 44.0 / n
    return "".join(_box(2 + (i % n) * s, 2 + (i // n) * s, s, s, fills[i], labels[i], 11 if n == 3 else 14)
                   for i in range(n * n))


def _hand(x, y):
    return ('<path transform="translate(%s,%s)" d="M0 0 L0 20 L5 15 L9 23 L13 21 L9 13 L16 13 Z" '
            'fill="#1565c0" stroke="#ffffff" stroke-width="1.5"/>' % (x, y))


def _arrow(x, y):
    return '<path d="M%s %s h14 v-5 l10 8 l-10 8 v-5 h-14 z" fill="#ef6c00"/>' % (x, y - 3)


_ICONS = {
    "all": _grid("1234", [ORG] * 4, 2),
    "empty": _grid(["1", "2", "?", "?"], [G, G, R, R], 2),
    "sel": _grid([""] * 4, [Y, W, Y, W], 2) + '<rect x="2" y="2" width="22" height="44" fill="none" '
           'stroke="#1565c0" stroke-width="3" stroke-dasharray="5,3"/>',
    "start": _box(2, 2, 44, 44, W) + '<path d="M10 40 V8 H30 L25 15 L30 22 H12" fill="#ef6c00"/>' + _t(31, 40, "1", 17),
    "continue": _box(2, 2, 44, 44, W) + _t(15, 19, "52", 15, "#2e7d32") + _arrow(8, 31) + _t(36, 40, "53", 15),
    "rows": _grid("123456789", [ORG] * 3 + [W] * 6, 3),
    "cols": _grid("147258369", [ORG, W, W] * 3, 3),
    "diag": _grid("124357689", [ORG, W, W, W, ORG, W, W, W, ORG], 3),
    "auto": _grid("1234", [ORG] * 4, 2) + '<path d="M36 24 l3 8 8 3 -8 3 -3 8 -3 -8 -8 -3 8 -3 z" fill="#1565c0"/>',
    "manual": _grid(["1", "2", "", ""], [G, G, W, W], 2) + _hand(27, 24),
    "table": "".join(_box(2, 4 + i * 13, 20, 13, W, str(10 + i), 9) for i in range(3))
             + _arrow(23, 24) + _box(38, 12, 9, 24, ORG),
    "preview": '<path d="M2 24 Q24 4 46 24 Q24 44 2 24 Z" fill="#ffffff" stroke="#1565c0" stroke-width="3"/>'
               '<circle cx="24" cy="24" r="8" fill="#1565c0"/>',
    "apply": '<circle cx="24" cy="24" r="22" fill="#2e7d32"/><path d="M13 25 L21 33 L36 16" fill="none" '
             'stroke="#ffffff" stroke-width="6"/>',
    "check": '<circle cx="20" cy="20" r="14" fill="#ffffff" stroke="#1565c0" stroke-width="5"/>'
             '<path d="M30 30 L44 44" stroke="#1565c0" stroke-width="7"/>' + _t(20, 25, "?", 16),
    "gaps": _box(2, 2, 44, 44, W) + _t(24, 19, "1 2 4", 12, "#c62828") + _t(24, 39, "1 2 3", 12, "#2e7d32"),
}


def _pix(body, w, h):
    svg = ('<svg xmlns="http://www.w3.org/2000/svg" width="%d" height="%d" viewBox="0 0 %d %d">%s</svg>'
           % (w * 2, h * 2, w, h, body))
    p = QPixmap()
    p.loadFromData(QByteArray(svg.encode("utf-8")), "SVG")
    return p


def icon(name):
    return QIcon(_pix(_ICONS[name], 48, 48))


def picture(kind):
    """Wide 'what will happen' drawing shown inside each of the three ways."""
    if kind == "auto":
        b = _t(22, 14, "NW", 10) + "".join(_box(40 + i * 34, 8, 34, 30, ORG, str(i + 1)) for i in range(4)) \
            + _arrow(184, 23) + _t(232, 27, "SE", 10) + _t(130, 56, "Computer numbers all by itself", 11)
    elif kind == "manual":
        b = _box(30, 6, 50, 34, G, "1") + _box(80, 6, 50, 34, G, "2") + _box(130, 6, 50, 34, W) \
            + _hand(155, 18) + _t(215, 28, "= 3", 16) + _t(130, 56, "You click, it gets the next number", 11)
    else:
        b = _box(20, 8, 40, 30, G, "1") + _box(60, 8, 40, 30, G, "2") + _box(140, 8, 40, 30, ORG, "3") \
            + _box(180, 8, 40, 30, ORG, "4") + _arrow(108, 23) + _t(60, 54, "Survey 10", 11) \
            + _t(180, 54, "Survey 11", 11)
    return _pix(b, 260, 62)
