# -*- coding: utf-8 -*-
"""Length units (meters, Gunter's links, metric links, Gunter's chains) and small angle helpers.

Pure Python (no QGIS).  Everything the survey dialogs plot is converted to metres first; the
dialogs keep the canonical value in metres so switching unit never adds round-off.
"""
import math

LINK_M = 0.201168          # 1 Gunter's link = 0.66 ft (international foot) = 0.201168 m
LINKS_PER_CHAIN = 100.0    # 1 chain = 100 links = 66 ft = 20.1168 m
CHAIN_M = LINK_M * LINKS_PER_CHAIN
METRIC_LINK_M = 0.2        # 1 metric link = 0.2 m (100 metric links = one 20 m metric chain).
                           # NOT the same as a Gunter's link (0.201168 m) and not the same as a metre.
ACRE_M2 = 4046.8564224     # 10 square chains

METRIC, LINKS, CHAINS, MLINKS = "m", "lk", "ch", "ml"
UNIT_LABEL = {METRIC: "m", LINKS: "lk", CHAINS: "ch", MLINKS: "ml"}
UNIT_NAME = {METRIC: "Meters (m)", LINKS: "Gunter’s links (lk)", MLINKS: "Metric links (ml, 0.2 m)",
             CHAINS: "Gunter’s chains (ch)"}
UNIT_ORDER = (METRIC, LINKS, MLINKS, CHAINS)
UNIT_M = {METRIC: 1.0, LINKS: LINK_M, CHAINS: CHAIN_M, MLINKS: METRIC_LINK_M}
LEFT, RIGHT = "left", "right"


def links_to_m(links):
    return links * LINK_M


def m_to_links(m):
    return m / LINK_M


def to_m(value, unit):
    """Value typed in `unit` ('m', 'lk' or 'ch') -> metres."""
    return float(value) * UNIT_M[unit]


def from_m(m, unit):
    return float(m) / UNIT_M[unit]


def m_to_metric_links(m):
    return m / METRIC_LINK_M


def convert_all(value, unit, decimals=3):
    """'100.000 lk = 20.117 m = 100.584 ml' - the value in the other length units (not chains)."""
    m = to_m(value, unit)
    parts = ["%.*f %s" % (decimals, value, UNIT_LABEL[unit])]
    for u in (METRIC, LINKS, MLINKS):
        if u != unit:
            parts.append("%.*f %s" % (decimals, from_m(m, u), UNIT_LABEL[u]))
    return " = ".join(parts)


QUICK_UNITS = (METRIC, LINKS, MLINKS)      # what the one-key / one-click switch steps through


def cycle_unit(unit, order=QUICK_UNITS):
    """The next unit after `unit` in `order` (meters -> Gunter's links -> metric links -> meters ...)."""
    order = tuple(order)
    if unit not in order:
        return order[0]
    return order[(order.index(unit) + 1) % len(order)]


def other_unit(unit):
    """The unit shown beside an input: metres for links / chains, links for metres."""
    return LINKS if unit == METRIC else METRIC


def convert_text(value, unit, decimals=3):
    """'12.000 lk = 2.414 m' (the conversion shown next to every input)."""
    o = other_unit(unit)
    return "%.*f %s = %.*f %s" % (decimals, value, UNIT_LABEL[unit], decimals,
                                  from_m(to_m(value, unit), o), UNIT_LABEL[o])


def bearing_deg(u):
    """Azimuth of a direction vector, degrees clockwise from north (grid y axis), 0 <= a < 360."""
    return math.degrees(math.atan2(u[0], u[1])) % 360.0


def dms(deg):
    d = int(deg)
    m = int((deg - d) * 60)
    s = (deg - d - m / 60.0) * 3600
    if round(s, 1) >= 60:
        s, m = 0.0, m + 1
    if m >= 60:
        m, d = 0, d + 1
    return "%d°%02d′%04.1f″" % (d, m, s)


def normal(u, side):
    """Left (counter-clockwise) or right unit normal of direction u."""
    return (-u[1], u[0]) if side == LEFT else (u[1], -u[0])
