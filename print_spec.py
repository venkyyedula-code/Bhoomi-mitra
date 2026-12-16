# -*- coding: utf-8 -*-
"""Page design of the Print setup.  Pure Python (no QGIS): it only decides WHERE everything goes on the sheet and
returns a list of simple "primitives" (text / line / polygon / rectangle / image).  print_layout.py turns those
into real QGIS layout items, and the unit tests can check the design without QGIS.

All distances here are millimetres on paper, (0, 0) = top-left corner of the page.  Every primitive carries
`page` (0 = first page).
"""
import math

from . import offsetcalc as oc
from . import print_calc as pc

RED = "#d32f2f"
BLUE = "#1c39d6"
STUB_BLUE = "#2020e0"
BLACK = "#000000"

LABELS = {
    "te": dict(
        district="\u0c1c\u0c3f\u0c32\u0c4d\u0c32\u0c3e", mandal="\u0c2e\u0c02\u0c21\u0c32\u0c02",
        vcode="\u0c17\u0c4d\u0c30\u0c3e\u0c2e\u0c2e\u0c41 \u0c15\u0c4b\u0c21\u0c4d",
        vname="\u0c17\u0c4d\u0c30\u0c3e\u0c2e\u0c2e\u0c41 \u0c2a\u0c47\u0c30\u0c41",
        dept="\u0c38\u0c30\u0c4d\u0c35\u0c47 \u0c2e\u0c30\u0c3f\u0c2f\u0c41 \u0c2d\u0c42\u0c2e\u0c3f "
             "\u0c30\u0c3f\u0c15\u0c3e\u0c30\u0c4d\u0c21\u0c41\u0c32 \u0c36\u0c3e\u0c16",
        title="\u0c2d\u0c42\u0c15\u0c2e\u0c24 \u0c2a\u0c1f\u0c2e\u0c41",
        uid="\u0c35\u0c3f\u0c36\u0c3f\u0c37\u0c4d\u0c1f \u0c38\u0c02\u0c16\u0c4d\u0c2f",
        area="\u0c35\u0c3f\u0c38\u0c4d\u0c24\u0c40\u0c30\u0c4d\u0c23\u0c2e\u0c41",
        ac="\u0c0e- \u0c38\u0c46\u0c02\u0c1f\u0c4d\u0c32\u0c41", ha="\u0c39\u0c46-\u0c0e\u0c30\u0c4d\u0c38\u0c4d",
        sign="\u0c17\u0c4d\u0c30\u0c3e\u0c2e \u0c38\u0c30\u0c4d\u0c35\u0c47\u0c2f\u0c30\u0c41 "
             "\u0c38\u0c02\u0c24\u0c15\u0c2e\u0c41 & \u0c24\u0c47\u0c26\u0c40:",
        name="\u0c2a\u0c47\u0c30\u0c41:",
        meas="\u0c15\u0c4a\u0c32\u0c24\u0c32\u0c41 \u0c05\u0c28\u0c4d\u0c28\u0c40 "
             "\u0c2e\u0c40\u0c1f\u0c30\u0c41\u0c32\u0c4b \u0c09\u0c28\u0c4d\u0c28\u0c3e\u0c2f\u0c3f",
        total="\u0c2e\u0c4a\u0c24\u0c4d\u0c24\u0c02"),
    "en": dict(
        district="District", mandal="Mandal", vcode="Village code", vname="Village name",
        dept="Survey and Land Records Department", title="Land Parcel Map", uid="Unique ID", area="Area",
        ac="Ac-Cents", ha="Ha-Ares", sign="Village surveyor signature & date:", name="Name:",
        meas="All measurements are in metres", total="Total"),
}

# Fonts of the Bhunaksha PDF: Helvetica for the node table, date and scale; Lohit Telugu for every other word.
FONT_LATIN = "Helvetica"
FONT_TELUGU = "Lohit Telugu"


def meas_text(lang, unit):
    """'All measurements are in metres' in the unit the sheet is printed in."""
    if lang == "te":
        word = {oc.LINKS: "\u0c32\u0c3f\u0c02\u0c15\u0c41\u0c32\u0c32\u0c4b",
                oc.MLINKS: "\u0c2e\u0c46\u0c1f\u0c4d\u0c30\u0c3f\u0c15\u0c4d "
                           "\u0c32\u0c3f\u0c02\u0c15\u0c41\u0c32\u0c32\u0c4b"}.get(unit)
        if word:
            return "\u0c15\u0c4a\u0c32\u0c24\u0c32\u0c41 \u0c05\u0c28\u0c4d\u0c28\u0c40 %s " \
                   "\u0c09\u0c28\u0c4d\u0c28\u0c3e\u0c2f\u0c3f" % word
        return LABELS["te"]["meas"]
    return {oc.LINKS: "All measurements are in Gunter's links", oc.MLINKS: "All measurements are in metric links"
            }.get(unit, LABELS["en"]["meas"])


# column widths of the node table, as on the Bhunaksha sheet (relative)
COLS = ("SNo", "Latitude", "Longitude", "Easting-X", "Northing-Y", "Distance", "Side LPNo")
COL_REL = (44, 72, 87, 83, 103, 69, 89)

PAPERS = {"A4": (210.0, 297.0), "A3": (297.0, 420.0), "A5": (148.0, 210.0), "Legal": (215.9, 355.6),
          "Letter": (215.9, 279.4)}


class SheetError(ValueError):
    pass


class Sheet:
    def __init__(self):
        self.prims = []
        self.pages = 1
        self.scale = 0
        self.warnings = []
        self.page_w = self.page_h = 0.0
        self.qr_box = None            # (page, x, y, size)
        self.group = ""               # name stamped on every primitive made next (the layout groups by it)
        self.fam = ""                 # font family stamped on every text made next
        self.f_lat = FONT_LATIN
        self.f_te = FONT_TELUGU
        self.unit = oc.METRIC         # length unit of the side lengths / Distance column
        self.ufac = 1.0               # metres -> that unit
        self.row_h = 0.0              # row height used by the node tables (mm)
        self.table_one_page = True


# ------------------------------------------------------------------ primitive helpers ---------------------------
def _text(sh, page, x, y, w, h, text, size=7, bold=False, italic=False, color=BLACK, align="l", valign="m",
          rot=0.0, family="", name=""):
    sh.prims.append(dict(kind="text", page=page, x=x, y=y, w=w, h=h, text=text, size=size, bold=bold,
                         italic=italic, color=color, align=align, valign=valign, rot=rot, family=family or sh.fam,
                         name=name, group=sh.group))


def _text_c(sh, page, cx, cy, text, size, rot=0.0, w=None, **kw):
    """Text centred on a point (the box is generous; the text is centred in it)."""
    w = w or max(12.0, len(text) * size * 0.26 + 4)
    h = size * 0.5 + 2.0
    _text(sh, page, cx - w / 2.0, cy - h / 2.0, w, h, text, size=size, align="c", valign="m", rot=rot, **kw)


def _line(sh, page, p, q, color=BLACK, width=0.25, name=""):
    sh.prims.append(dict(kind="poly", page=page, pts=[p, q], closed=False, color=color, width=width, fill=None,
                         name=name, group=sh.group))


def _poly(sh, page, pts, color=BLACK, width=0.3, closed=True, fill=None, name=""):
    sh.prims.append(dict(kind="poly", page=page, pts=list(pts), closed=closed, color=color, width=width,
                         fill=fill, name=name, group=sh.group))


def _rect(sh, page, x, y, w, h, color=BLACK, width=0.3, fill=None, name=""):
    sh.prims.append(dict(kind="rect", page=page, x=x, y=y, w=w, h=h, color=color, width=width, fill=fill,
                         name=name, group=sh.group))


# ------------------------------------------------------------------ geometry helpers ----------------------------
def _point_in_ring(pt, ring):
    x, y = pt
    inside = False
    n = len(ring)
    for i in range(n):
        x1, y1 = ring[i]
        x2, y2 = ring[(i + 1) % n]
        if (y1 > y) != (y2 > y) and x < (x2 - x1) * (y - y1) / (y2 - y1) + x1:
            inside = not inside
    return inside


def label_point(ring, grid=36):
    """A point well inside the polygon (grid search for the spot farthest from the outline)."""
    xs, ys = [p[0] for p in ring], [p[1] for p in ring]
    x0, x1, y0, y1 = min(xs), max(xs), min(ys), max(ys)
    best, best_d = (sum(xs) / len(xs), sum(ys) / len(ys)), -1.0
    n = len(ring)
    for i in range(1, grid):
        for j in range(1, grid):
            p = (x0 + (x1 - x0) * i / grid, y0 + (y1 - y0) * j / grid)
            if not _point_in_ring(p, ring):
                continue
            d = min(pc._seg_dist(p, ring[k], ring[(k + 1) % n]) for k in range(n))
            if d > best_d:
                best, best_d = p, d
    return best


def _bbox(points):
    xs = [p[0] for p in points]
    ys = [p[1] for p in points]
    return min(xs), min(ys), max(xs), max(ys)


# ------------------------------------------------------------------ the sheet -----------------------------------
def build_sheet(parcels, header, opts):
    """Design the sheet.

    parcels  list of dict(lpm, nodes[(E, N)] numbered clockwise, lat[], lon[], sides[], neigh[lpm|None],
                          stubs[((E, N), (E, N))], area_m2, uid)
    header   dict(district, mandal, vcode, vname, surveyor, stamp, note, datum, projection, uid_text)
    opts     dict(paper, landscape, scale (0 = auto), lang, side_village, qr_svg (path or ''), logo (path or ''),
                  show_stubs)
    """
    if not parcels:
        raise SheetError("no parcels to print")
    lang = opts.get("lang", "te")
    L = dict(LABELS.get(lang, LABELS["en"]))
    sh = Sheet()
    unit = opts.get("unit") or oc.METRIC
    if unit not in (oc.METRIC, oc.LINKS, oc.MLINKS):
        unit = oc.METRIC
    sh.unit, sh.ufac = unit, 1.0 / oc.UNIT_M[unit]
    L["meas"] = meas_text(lang, unit)
    sh.f_lat = opts.get("font_latin") or FONT_LATIN
    sh.f_te = (opts.get("font_te") or FONT_TELUGU) if lang == "te" else sh.f_lat
    sh.fam = sh.f_te
    pw, ph = PAPERS.get(opts.get("paper", "A4"), PAPERS["A4"])
    if opts.get("landscape"):
        pw, ph = ph, pw
    sh.page_w, sh.page_h = pw, ph
    multi = len(parcels) > 1

    m = 7.0
    fx, fy = m, 6.0
    fw = pw - 2 * m
    foot_h = 36.0
    fh = min(fw * 1.296, ph - fy - foot_h) if not opts.get("landscape") else ph - fy - foot_h
    hh = 35.0 if fw >= 150 else 30.0
    row_h = 4.6
    qr_w = min(54.0, fw * 0.27)
    tw = fw - qr_w - 5.0
    tx = fx + fw - tw - 2.0
    cw_mm = [tw * c / float(sum(COL_REL)) for c in COL_REL]

    # ---- table block: ALL the tables go on the first page.  When they are many / long the rows (and their
    # letters) get smaller, then the map gets a little less room; only when even that is not enough do the rows
    # continue on a second page (with a warning).
    def table_rows(p):
        return len(p["nodes"]) + 1 + (1 if multi else 0)
    total_rows = sum(table_rows(p) for p in parcels)
    gap = 1.5
    fixed = len(parcels) * gap + 2.0
    ROW0, ROW_COMFY, ROW_MIN = 4.6, 3.6, 3.0
    zone_norm = max(fh - hh - 105.0, 46.0)                           # the map keeps at least ~90 mm
    zone_max = max(zone_norm, fh - hh - 80.0)                        # ... and in the worst case ~65 mm
    row_h = ROW0
    if total_rows * row_h + fixed > zone_norm:
        row_h = (zone_norm - fixed) / total_rows
        if row_h < ROW_COMFY:
            row_h = max(ROW_MIN, min(ROW_COMFY, (zone_max - fixed) / total_rows))
    row_h = max(ROW_MIN, min(ROW0, row_h))
    fs = row_h / ROW0                                                # font factor of the table
    zone_h = max(total_rows * row_h + fixed, 46.0)
    if zone_h > zone_max + 0.01:
        sh.table_one_page = False
        zone_h = zone_max
        sh.warnings.append("The tables are too long for one page even at the smallest size; they continue on "
                           "the next page.")
    sh.row_h = row_h
    zone_top = fy + fh - zone_h
    map_x, map_y = fx + 2.0, fy + hh + 2.0
    map_w, map_h = fw - 4.0, zone_top - map_y - 12.0                # 12 mm for the Datum / Projection lines

    sh.group = "Frame"
    _frame(sh, 0, fx, fy, fw, fh, hh)
    sh.group = "Header"
    _header(sh, L, header, parcels, fx, fy, fw, hh, multi)

    # ---- map: scale and positions --------------------------------------------------------------------------
    pts = []
    for p in parcels:
        pts.extend(p["nodes"])
        if opts.get("show_stubs", True):
            for a, b in p.get("stubs", ()):
                pts.extend((a, b))
    bx0, by0, bx1, by1 = _bbox(pts)
    pad = 16.0                                                         # mm kept free around the drawing
    w_m, h_m = max(bx1 - bx0, 1.0), max(by1 - by0, 1.0)
    need = max(w_m * 1000.0 / max(map_w - 2 * pad, 10.0), h_m * 1000.0 / max(map_h - 2 * pad, 10.0))
    scale = int(opts.get("scale") or 0)
    if scale <= 0:
        scale = pc.nice_scale(need)
    elif scale < need * 0.85:
        sh.warnings.append("1:%d is too small for the polygons to fit the map area (1:%d would fit)."
                           % (scale, pc.nice_scale(need)))
    sh.scale = scale
    sh.group = "Footer"
    _footer(sh, L, header, 0, fx, fy, fw, fh, pw)
    ccx, ccy = (bx0 + bx1) / 2.0, (by0 + by1) / 2.0
    mcx, mcy = map_x + map_w / 2.0, map_y + map_h / 2.0
    k = 1000.0 / scale

    def to_mm(pt):
        return (mcx + (pt[0] - ccx) * k, mcy - (pt[1] - ccy) * k)

    sh.group = "North arrow"
    _north_arrow(sh, 0, map_x + map_w - 9.0, map_y + 1.0)
    sh.fam = sh.f_lat
    for par in parcels:
        sh.group = "LPM %s drawing" % par["lpm"]
        _draw_parcel(sh, par, to_mm, scale, k, opts, multi)
    sh.fam = sh.f_te
    sh.group = "Datum and QR"

    # ---- datum / projection, QR, tables ------------------------------------------------------------------
    _text(sh, 0, fx + 3.0, zone_top - 11.0, 70.0, 4.5, "Datum: %s" % header.get("datum", "WGS 84"), size=7)
    _text(sh, 0, fx + 3.0, zone_top - 6.0, 70.0, 4.5, "Projection: %s" % header.get("projection", ""), size=7)
    if opts.get("qr_svg"):
        qs = min(qr_w - 4.0, zone_h - 4.0, 44.0)
        sh.prims.append(dict(kind="image", page=0, x=fx + 3.0, y=zone_top + 1.0, w=qs, h=qs,
                             path=opts["qr_svg"], name="QR", group=sh.group))
        sh.qr_box = (0, fx + 3.0, zone_top + 1.0, qs)
    sh.group = "Tables"
    sh.fam = sh.f_lat                                                # the node table is Helvetica, as on the PDF
    _tables(sh, L, parcels, multi, cw_mm, tx, tw, row_h, zone_top, fx, fy, fw, fh, hh, header, opts, fs)
    sh.fam = sh.f_te
    return sh


def _frame(sh, page, fx, fy, fw, fh, hh):
    _rect(sh, page, fx, fy, fw, fh, width=0.35, name="Frame")
    if page == 0:
        _line(sh, page, (fx, fy + hh), (fx + fw, fy + hh), width=0.3, name="Header line")


def _header(sh, L, h, parcels, fx, fy, fw, hh, multi):
    # logo (picture chosen by the user), then the four manual entries under it
    sh.header_logo = h.get("logo", "")
    if h.get("logo"):
        sh.prims.append(dict(kind="image", page=0, x=fx + 6.5, y=fy + 1.5, w=14.5, h=14.5, path=h["logo"],
                             name="Logo", group=sh.group))
    ly = fy + hh - 17.5
    rows = (("district", h.get("district", "")), ("mandal", h.get("mandal", "")),
            ("vcode", h.get("vcode", "")), ("vname", h.get("vname", "")))
    for i, (key, val) in enumerate(rows):
        y = ly + i * 3.9
        _text(sh, 0, fx + 3.5, y, 24.0, 3.9, L[key], size=6.5)
        _text(sh, 0, fx + 26.0, y, 45.0, 3.9, ": " + str(val), size=6.5)
    # centre: department, title, unique id
    cx0, cw = fx + 62.0, fw - 62.0 - 52.0
    _text(sh, 0, cx0, fy + 9.0, cw, 5.0, L["dept"], size=pc.fit_size(L["dept"], cw, 8.0), align="c")
    lpms = ", ".join(p["lpm"] for p in parcels)
    ttl = "%s : %s" % (L["title"], lpms)
    _text(sh, 0, cx0, fy + 14.5, cw, 9.0, ttl, size=pc.fit_size(ttl, cw, 15.0, 7.0), bold=True, color=RED,
          align="c", name="Title")
    uids = [p.get("uid") for p in parcels if p.get("uid")]
    if uids:
        utx = "%s : %s" % (L["uid"], ", ".join(uids))
        _text(sh, 0, cx0, fy + 24.0, cw, 6.0, utx, size=pc.fit_size(utx, cw, 9.0, 6.0), bold=True,
              color=BLUE, align="c", name="Unique ID")
    # right: area (total when several parcels)
    tot = sum(p["area_m2"] for p in parcels)
    ax = fx + fw - 52.0
    title = L["area"] + (" (%s)" % L["total"] if len(parcels) > 1 else "")
    _text(sh, 0, ax, fy + 8.0, 50.0, 4.0, "%s :  %s" % (title, L["ac"]), size=6.5)
    _text(sh, 0, ax + 12.0, fy + 11.8, 38.0, 4.5, pc.fmt_acre_cents(tot), size=8)
    _text(sh, 0, ax + 6.0, fy + 16.5, 44.0, 4.0, ": " + L["ha"], size=6.5, color=RED)
    _text(sh, 0, ax + 12.0, fy + 20.3, 38.0, 4.5, pc.fmt_ha_ares(tot), size=8, color=RED)


def _footer(sh, L, h, page, fx, fy, fw, fh, pw):
    yb = fy + fh
    _text(sh, page, fx, yb + 1.5, fw, 4.5, "Scale 1:%d" % sh.scale if sh.scale else "", size=7, align="c",
          name="Scale text", family=sh.f_lat)
    _text(sh, page, fx, yb + 7.5, 62.0, 5.0, L["sign"], size=7.5)
    if h.get("stamp"):
        _text(sh, page, fx + 63.0, yb + 7.5, 50.0, 5.0, h["stamp"], size=7, family=sh.f_lat)
    _text(sh, page, fx, yb + 14.0, 62.0, 5.0, L["name"] + (" " + h["surveyor"] if h.get("surveyor") else ""),
          size=7.5)
    _text(sh, page, fx + fw - 80.0, yb + 7.5, 80.0, 5.0, L["meas"], size=7.5, align="r")
    if h.get("note"):
        _text(sh, page, fx + fw - 80.0, yb + 13.5, 80.0, 4.0, h["note"], size=5.5, align="r")


def _north_arrow(sh, page, x, y):
    _text(sh, page, x - 3.0, y, 6.0, 4.0, "N", size=7, bold=True, align="c", name="North")
    _poly(sh, page, [(x, y + 4.5), (x - 3.0, y + 14.0), (x, y + 11.5), (x + 3.0, y + 14.0)],
          color=BLACK, width=0.1, fill=BLACK, name="North arrow")


def _draw_parcel(sh, par, to_mm, scale, k, opts, multi):
    nodes = par["nodes"]
    n = len(nodes)
    tag = "LPM %s" % par["lpm"]
    mm = [to_mm(p) for p in nodes]
    _poly(sh, 0, mm, color=BLACK, width=0.35, closed=True, name="%s outline" % tag)
    if opts.get("show_stubs", True):
        for a, b in par.get("stubs", ()):
            _line(sh, 0, to_mm(a), to_mm(b), color=STUB_BLUE, width=0.2, name="%s neighbour line" % tag)
    # parcel number inside
    lp = label_point(nodes)
    cx, cy = to_mm(lp)
    _text_c(sh, 0, cx, cy, par["lpm"], 12.0, family="Times New Roman", name="%s number" % tag)

    # outward directions (ring is clockwise: outside is the left-hand side)
    def normal(i):
        return pc.outward_normal(nodes[i], nodes[(i + 1) % n], True)
    # node numbers
    for i in range(n):
        n1, n2 = normal((i - 1) % n), normal(i)
        bx, by = n1[0] + n2[0], n1[1] + n2[1]
        bl = math.hypot(bx, by)
        if bl < 1e-6:
            bx, by, bl = n2[0], n2[1], 1.0
        bx, by = bx / bl, by / bl
        x, y = mm[i]
        _text_c(sh, 0, x + bx * 2.4, y - by * 2.4, str(i + 1), 7.0, w=6.0, bold=True, color=RED,
                name="%s node %d" % (tag, i + 1))
    # side lengths (along the side, outside, small italic)
    for i in range(n):
        j = (i + 1) % n
        (x1, y1), (x2, y2) = mm[i], mm[j]
        nx, ny = normal(i)
        mx, my = (x1 + x2) / 2.0 - 0.0, (y1 + y2) / 2.0
        ang = pc.text_angle(nodes[i], nodes[j])
        d = pc.dist(nodes[i], nodes[j]) * sh.ufac
        _text_c(sh, 0, mx + nx * 1.9, my - ny * 1.9, "%.2f" % d, 5.5, rot=ang, w=14.0, italic=True,
                name="%s side %d-%d" % (tag, i + 1, j + 1))
    # neighbour numbers: one label per run of sides that share a neighbour
    neigh = par["neigh"]
    if n and any(neigh):
        start = 0
        while start < n and neigh[start] == neigh[start - 1]:        # begin at a change
            start += 1
        if start >= n:
            start = 0
        i, seen = 0, 0
        while seen < n:
            idx = (start + seen) % n
            val = neigh[idx]
            run = [idx]
            seen += 1
            while seen < n and neigh[(start + seen) % n] == val:
                run.append((start + seen) % n)
                seen += 1
            if val is None:
                continue
            _neigh_label(sh, nodes, mm, run, val, normal, tag)


def _neigh_label(sh, nodes, mm, run, val, normal, tag):
    n = len(nodes)
    lens = [pc.dist(nodes[i], nodes[(i + 1) % n]) for i in run]
    half = sum(lens) / 2.0
    acc = 0.0
    for i, ln in zip(run, lens):
        if acc + ln >= half or i == run[-1]:
            t = (half - acc) / ln if ln else 0.5
            (x1, y1), (x2, y2) = mm[i], mm[(i + 1) % n]
            nx, ny = normal(i)
            x, y = x1 + (x2 - x1) * t, y1 + (y2 - y1) * t
            _text_c(sh, 0, x + nx * 5.8, y - ny * 5.8, str(val), 11.0, family="Times New Roman",
                    name="%s side LPM %s" % (tag, val))
            return
        acc += ln


def _tables(sh, L, parcels, multi, cw_mm, tx, tw, row_h, zone_top, fx, fy, fw, fh, hh, header, opts, fs=1.0):
    """One table per parcel, stacked; rows flow on to extra pages (header row repeated) when the page is full.
    The grid is drawn with a few lines per table block, not one rectangle per cell (keeps the layout light)."""
    st = dict(page=0, y=zone_top + 1.0, bottom=fy + fh - 1.0)
    side_village = opts.get("side_village", "Side Village")
    dist_head = "Distance" if sh.unit == oc.METRIC else "Dist. (%s)" % oc.UNIT_LABEL[sh.unit]
    seg = {}

    def new_page():
        st["page"] += 1
        sh.pages = st["page"] + 1
        pg = st["page"]
        old = sh.group
        sh.group = "Frame"
        _frame(sh, pg, fx, fy, fw, fh, hh)
        _text(sh, pg, fx + 3.0, fy + 1.5, fw - 6.0, 5.0,
              "%s - %s %s" % (header.get("vname", ""), L["title"], ", ".join(p["lpm"] for p in parcels)),
              size=7, name="Continued")
        sh.group = "Footer"
        _footer(sh, L, header, pg, fx, fy, fw, fh, sh.page_w)
        sh.group = old
        st["y"] = fy + 8.0

    def start_seg(caption):
        seg.clear()
        seg.update(page=st["page"], y0=st["y"], caption=caption, rows=0)
        pg, y0 = st["page"], st["y"]                  # grey fills first, so the text is drawn on top of them
        if caption:
            _rect(sh, pg, tx, y0, tw, row_h, width=0.2, fill="#e8e8e8", name="caption")
            y0 += row_h
        _rect(sh, pg, tx, y0, tw, row_h, width=0.2, fill="#f2f2f2", name="header row")

    def flush():
        """Draw the grid of the block that is open."""
        if not seg:
            return
        pg, y0 = seg["page"], seg["y0"]
        yh = y0 + (row_h if seg["caption"] else 0.0)
        yend = st["y"]
        _rect(sh, pg, tx, y0, tw, yend - y0, width=0.25, name="table box")
        for r in range(1, seg["rows"] + 1):
            yy = yh + row_h * r
            if yy < yend - 0.01:
                _line(sh, pg, (tx, yy), (tx + tw, yy), width=0.2, name="row line")
        x = tx
        for w in cw_mm[:-1]:
            x += w
            _line(sh, pg, (x, yh), (x, yend), width=0.2, name="column line")
        seg.clear()

    def head_row():
        x = tx
        for c, w in zip(COLS, cw_mm):
            _text(sh, st["page"], x, st["y"], w, row_h, dist_head if c == "Distance" else c,
                  size=round(7.5 * fs, 2), bold=True, align="c")
            x += w
        st["y"] += row_h

    for par in parcels:
        nn = len(par["nodes"])
        need = row_h * (2 + (1 if multi else 0) + min(3, nn))
        if st["y"] + need > st["bottom"] and (st["page"] > 0 or st["y"] > zone_top + 2.0):
            flush()
            new_page()
        start_seg(multi)
        if multi:
            cap = "%s : %s    %s %s    %s %s" % (L["title"], par["lpm"], L["ac"], pc.fmt_acre_cents(par["area_m2"]),
                                                  L["ha"], pc.fmt_ha_ares(par["area_m2"]))
            _text(sh, st["page"], tx + 1.0, st["y"], tw - 2.0, row_h, cap, size=round(6.5 * fs, 2), bold=True,
                  family=sh.f_te)
            st["y"] += row_h
        head_row()
        for i, node in enumerate(par["nodes"]):
            if st["y"] + row_h > st["bottom"]:
                flush()
                new_page()
                start_seg(False)
                head_row()
            neigh = par["neigh"][i]
            vals = (str(i + 1), "%.6f" % par["lat"][i], "%.6f" % par["lon"][i], "%.1f" % node[0],
                    "%.1f" % node[1], "%.2f" % (pc.dist(node, par["nodes"][(i + 1) % nn]) * sh.ufac),
                    str(neigh) if neigh is not None else side_village)
            x = tx
            for j, (v, w) in enumerate(zip(vals, cw_mm)):
                _text(sh, st["page"], x, st["y"], w, row_h, v, size=round(6.0 * fs, 2), align="c",
                      color=RED if j == 0 else BLACK,
                      family=sh.f_te if (j == 6 and neigh is None) else "")
                x += w
            st["y"] += row_h
            seg["rows"] += 1
        flush()
        st["y"] += 1.5
    sh.pages = max(sh.pages, st["page"] + 1)
