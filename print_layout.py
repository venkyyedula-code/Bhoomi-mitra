# -*- coding: utf-8 -*-
"""Print setup, QGIS side.

collect_parcels()  reads the chosen LPMs from the polygon layer (nodes, lat/lon, neighbours, area ...)
make_sheet()       designs the page with print_spec (pure python)
build_layout()     turns the design into a real QGIS print layout (editable in the layout designer)
export_pdf()       writes the layout to a PDF file
"""
import logging
import datetime
import hashlib
import os
import tempfile
import traceback

from qgis.PyQt.QtCore import QPointF, Qt
from qgis.PyQt.QtGui import QColor, QFont, QPolygonF
from qgis.core import (QgsApplication, QgsCoordinateReferenceSystem, QgsCoordinateTransform, QgsFeatureRequest,
                       QgsFillSymbol, QgsLayoutExporter, QgsLayoutItem, QgsLayoutItemLabel, QgsLayoutItemPage,
                       QgsLayoutItemPicture, QgsLayoutItemPolygon, QgsLayoutItemPolyline, QgsLayoutItemShape,
                       QgsLayoutPoint, QgsLayoutSize, QgsLineSymbol, QgsMessageLog, QgsPointXY, QgsPrintLayout,
                       QgsProject, QgsRectangle, QgsTextFormat, QgsUnitTypes)

from . import print_calc as pc
from . import print_spec as ps
from . import qr_code

TITLE = "Bhoomi Mitra"
STUB_MM = 8.0                       # length of the blue neighbour lines on paper


class PrintError(Exception):
    pass


def _e(cls, enum, member):
    """Enum member on old (flat) and new (scoped) QGIS / PyQt."""
    try:
        return getattr(getattr(cls, enum), member)
    except AttributeError:
        return getattr(cls, member)


def _mm():
    try:
        from qgis.core import Qgis
        return Qgis.LayoutUnit.Millimeters
    except Exception:
        return QgsUnitTypes.LayoutMillimeters


def _points_unit():
    try:
        from qgis.core import Qgis
        return Qgis.RenderUnit.Points
    except Exception:
        return QgsUnitTypes.RenderPoints


def log(msg):
    QgsMessageLog.logMessage(msg, TITLE)


# ===================================================================== reading the layer =======================
def _no_geometry():
    try:
        return QgsFeatureRequest.NoGeometry
    except AttributeError:
        from qgis.core import Qgis
        return Qgis.FeatureRequestFlag.NoGeometry


def lpm_index(layer, field):
    """{normalised lpm text: [feature ids]} for the whole layer (used for 'found / not found').
    Reads ONLY the LPM column - no geometry - so it stays quick on big layers."""
    idx = {}
    req = QgsFeatureRequest().setFlags(_no_geometry())
    fi = layer.fields().indexFromName(field)
    if fi >= 0:
        try:
            req.setSubsetOfAttributes([fi])
        except Exception as _exc:
            logging.getLogger(__name__).debug("%s", _exc)
    for f in layer.getFeatures(req):
        key = pc.norm_lpm(f[field])
        if key:
            idx.setdefault(key, []).append(f.id())
    return idx


def _rings_of(geom):
    """(largest part's outer ring, every ring of every part) of a polygon geometry, as (x, y) tuples."""
    if geom.isMultipart():
        parts = geom.asMultiPolygon()
    else:
        parts = [geom.asPolygon()]
    parts = [p for p in parts if p and p[0]]
    if not parts:
        return None, []
    conv = [[[(pt.x(), pt.y()) for pt in ring] for ring in part] for part in parts]
    best = max(conv, key=lambda part: abs(pc.ring_area_signed(pc.open_ring(part[0]))))
    return best[0], [ring for part in conv for ring in part]


def pick_crs(layer, feature, opts):
    """The CRS of the table (Easting / Northing): the one the user chose, or the WGS 84 UTM zone of the polygon."""
    if not opts.get("auto_utm", True) and opts.get("crs") is not None and opts["crs"].isValid():
        return opts["crs"]
    wgs = QgsCoordinateReferenceSystem("EPSG:4326")
    c = feature.geometry().centroid().asPoint()
    ll = QgsCoordinateTransform(layer.crs(), wgs, QgsProject.instance()).transform(QgsPointXY(c.x(), c.y()))
    return QgsCoordinateReferenceSystem("EPSG:%d" % pc.utm_epsg(ll.x(), ll.y()))


def _crs_texts(crs):
    code = 0
    try:
        auth = crs.authid()
        if auth.upper().startswith("EPSG:"):
            code = int(auth.split(":")[1])
    except Exception:
        code = 0
    proj = pc.utm_label(code) or crs.description() or crs.authid()
    datum = "WGS 84" if (pc.utm_label(code) or code == 4326) else (crs.description() or crs.authid())
    return datum, proj


def collect_parcels(layer, lpm_field, lpms, opts, index=None, tick=None):
    """Read the wanted LPMs.  Returns (parcels, missing, warnings, crs).
    index  the {lpm: [ids]} of lpm_index() when the caller already has it (it is built once per run, not per sheet)
    tick   called after every parcel; it may raise PrintError to stop (the Cancel button)"""
    wanted = [pc.norm_lpm(x) for x in lpms]
    idx = index if index is not None else lpm_index(layer, lpm_field)
    missing = [x for x in wanted if x not in idx]
    found = [x for x in wanted if x in idx]
    if not found:
        raise PrintError("None of the LPM numbers was found in field '%s'." % lpm_field)
    warnings = []
    feats = {}
    for key in found:
        fids = idx[key]
        cand = [layer.getFeature(i) for i in fids]
        cand = [f for f in cand if f.hasGeometry() and not f.geometry().isNull()]
        if not cand:
            missing.append(key)
            continue
        if len(cand) > 1:
            warnings.append("LPM %s is used by %d polygons - the largest one is printed." % (key, len(cand)))
        feats[key] = max(cand, key=lambda f: f.geometry().area())
    if not feats:
        raise PrintError("The chosen LPMs have no geometry.")
    first = feats[found[0]] if found[0] in feats else next(iter(feats.values()))
    crs = pick_crs(layer, first, opts)
    ctx = QgsProject.instance().transformContext()
    to_crs = QgsCoordinateTransform(layer.crs(), crs, ctx)
    back = QgsCoordinateTransform(crs, layer.crs(), ctx)
    to_ll = QgsCoordinateTransform(crs, QgsCoordinateReferenceSystem("EPSG:4326"), ctx)
    if crs.isGeographic():
        raise PrintError("The table CRS must be a projected CRS (metres); pick a UTM zone.")

    parcels = []
    all_stub_inputs = []
    for key in found:
        feat = feats.get(key)
        if feat is None:
            continue
        g = feat.geometry()
        g.transform(to_crs)
        outer, _all = _rings_of(g)
        if not outer or len(pc.open_ring(outer)) < 3:
            warnings.append("LPM %s: the polygon has fewer than 3 corners - skipped." % key)
            continue
        if g.isMultipart() and len(g.asMultiPolygon()) > 1:
            warnings.append("LPM %s has several parts - the table lists the largest part." % key)
        ring = pc.open_ring(outer)
        if len(ring) > 400:
            warnings.append("LPM %s has %d corners - the table will be long and the layout slow to build." % (key, len(ring)))
        numbered = pc.number_ring(ring, opts.get("numbering", "north"))
        nodes = [p for _, p in numbered]
        # neighbours: every other polygon that touches this one
        bb = g.boundingBox()
        bb.grow(max(2.0, opts.get("stub_m", 40.0) * 1.5))
        try:
            rect = back.transformBoundingBox(bb)
        except Exception:
            rect = QgsRectangle(bb)
        others = {}
        for f in layer.getFeatures(QgsFeatureRequest().setFilterRect(rect)):
            if f.id() == feat.id() or not f.hasGeometry() or f.geometry().isNull():
                continue
            og = f.geometry()
            og.transform(to_crs)
            _o, rings = _rings_of(og)
            if not rings:
                continue
            k = pc.norm_lpm(f[lpm_field]) or "?"
            others.setdefault(k, []).extend(rings)
        neigh_edge = pc.side_neighbours(nodes, others)
        ll = [to_ll.transform(QgsPointXY(x, y)) for x, y in nodes]
        uid = ""
        if opts.get("uid_field"):
            v = feat[opts["uid_field"]]
            uid = "" if v is None or str(v) == "NULL" else str(v).strip()
        area = g.area()
        if opts.get("area_field"):
            try:
                area = pc.area_to_m2(float(feat[opts["area_field"]]), opts.get("area_unit", "acre"))
            except (TypeError, ValueError):
                warnings.append("LPM %s: the area field is empty - area calculated from the polygon." % key)
        if tick is not None:
            tick(key)
        parcels.append(dict(lpm=key, nodes=nodes, lat=[p.y() for p in ll], lon=[p.x() for p in ll],
                            sides=pc.side_lengths(nodes), neigh=neigh_edge, stubs=[], area_m2=area, uid=uid,
                            _others=others))
    if not parcels:
        raise PrintError("No printable polygon among the chosen LPMs.")
    if missing:
        warnings.append("Not found: %s" % ", ".join(missing))
    return parcels, missing, warnings, crs


# ===================================================================== design ================================
def make_sheet(parcels, crs, header, opts):
    """Two passes: the first finds the scale, the second adds the neighbour lines (their length is on paper)."""
    datum, proj = _crs_texts(crs)
    header = dict(header, datum=datum, projection=proj)
    o = dict(opts, show_stubs=False)
    sh1 = ps.build_sheet(parcels, header, o)
    if opts.get("show_stubs", True):
        length = STUB_MM * sh1.scale / 1000.0
        for p in parcels:
            p["stubs"] = pc.neighbour_stubs(p["nodes"], p["_others"], length)
        o2 = dict(opts, scale=sh1.scale, show_stubs=True)
        sh = ps.build_sheet(parcels, header, o2)
    else:
        sh = sh1
    sh.warnings = list(sh1.warnings) + [w for w in sh.warnings if w not in sh1.warnings]
    return sh


def qr_text(mode, parcels, header, custom=""):
    if mode == "uid":
        return ";".join(p["uid"] for p in parcels if p["uid"])
    if mode == "village_lpm":
        return ";".join("%s-%s" % (header.get("vcode", ""), p["lpm"]) for p in parcels)
    if mode == "custom":
        return custom
    return ""


def write_qr_svg(text):
    """Save the QR as an SVG file (the layout picture points at it).  Returns the path or ''."""
    if not text:
        return ""
    svg = qr_code.qr_svg(qr_code.make_qr(text))
    base = os.path.join(QgsApplication.qgisSettingsDirPath(), "acre_polygon_splitter", "qr")
    try:
        os.makedirs(base, exist_ok=True)
    except OSError:
        base = tempfile.gettempdir()
    path = os.path.join(base, "qr_%s.svg" % hashlib.sha256(text.encode("utf-8")).hexdigest()[:12])
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(svg)
    return path


def stamp_now():
    d = datetime.datetime.now()
    return "%s %d:%s" % (d.strftime("%d/%m/%y"), d.hour, d.strftime("%M:%S"))


# ===================================================================== QGIS layout ===========================
def _fill_sym(fill, outline, width):
    props = {"outline_color": outline, "outline_width": str(width), "outline_style": "solid"}
    if fill:
        props.update({"color": fill, "style": "solid"})
    else:
        props.update({"color": "255,255,255,0", "style": "no"})
    return QgsFillSymbol.createSimple(props)


def _line_sym(color, width):
    return QgsLineSymbol.createSimple({"color": color, "width": str(width), "capstyle": "flat",
                                       "joinstyle": "miter"})


def _font(prim, base="Arial"):
    f = QFont(prim.get("family") or base)
    f.setPointSizeF(float(prim["size"]))
    f.setBold(bool(prim.get("bold")))
    f.setItalic(bool(prim.get("italic")))
    return f


def _make_label(layout, prim, base="Arial"):
    lab = QgsLayoutItemLabel(layout)
    lab.setText(prim["text"])
    font = _font(prim, base)
    color = QColor(prim["color"])
    try:
        fmt = QgsTextFormat()
        fmt.setFont(font)
        fmt.setSize(float(prim["size"]))
        fmt.setSizeUnit(_points_unit())
        fmt.setColor(color)
        lab.setTextFormat(fmt)
    except AttributeError:                       # QGIS older than 3.16
        lab.setFont(font)
        lab.setFontColor(color)
    ha = {"l": Qt.AlignmentFlag.AlignLeft, "c": Qt.AlignmentFlag.AlignHCenter, "r": Qt.AlignmentFlag.AlignRight}
    va = {"t": Qt.AlignmentFlag.AlignTop, "m": Qt.AlignmentFlag.AlignVCenter, "b": Qt.AlignmentFlag.AlignBottom}
    lab.setHAlign(ha[prim["align"]])
    lab.setVAlign(va[prim["valign"]])
    try:
        lab.setMargin(0)
    except Exception as _exc:
        logging.getLogger(__name__).debug("%s", _exc)
    return lab


def build_layout(project, name, sheet, font="Arial", tick=None):
    """Create the print layout in `project` (added to the layout manager) and return it.
    tick  called every 60 items so the caller can keep its window alive / honour Cancel (it may raise)."""
    mgr = project.layoutManager()
    base, n = name, 1
    while mgr.layoutByName(name) is not None:
        n += 1
        name = "%s (%d)" % (base, n)
    layout = QgsPrintLayout(project)
    layout.initializeDefaults()
    layout.setName(name)
    MM = _mm()
    coll = layout.pageCollection()
    coll.page(0).setPageSize(QgsLayoutSize(sheet.page_w, sheet.page_h, MM))
    for _ in range(1, sheet.pages):
        pg = QgsLayoutItemPage(layout)
        pg.setPageSize(QgsLayoutSize(sheet.page_w, sheet.page_h, MM))
        coll.addPage(pg)
    page_y = [coll.page(i).pos().y() for i in range(sheet.pages)]
    mid = _e(QgsLayoutItem, "ReferencePoint", "Middle")

    def place(item, x, y, w, h, page, rot=0.0):
        if rot:
            item.setReferencePoint(mid)
            item.attemptResize(QgsLayoutSize(w, h, MM))
            item.attemptMove(QgsLayoutPoint(x + w / 2.0, y + h / 2.0 + page_y[page], MM))
            item.setItemRotation(rot)
        else:
            item.attemptMove(QgsLayoutPoint(x, y + page_y[page], MM))
            item.attemptResize(QgsLayoutSize(w, h, MM))

    groups = {}
    rect_t = _e(QgsLayoutItemShape, "Shape", "Rectangle")
    for n_item, pr in enumerate(sheet.prims):
        if tick is not None and n_item % 60 == 0:
            tick()
        kind, page = pr["kind"], pr["page"]
        try:
            if kind == "text":
                it = _make_label(layout, pr, font)
                it.setId(pr.get("name") or pr["text"][:24])
                layout.addLayoutItem(it)
                place(it, pr["x"], pr["y"], pr["w"], pr["h"], page, pr.get("rot", 0.0))
            elif kind == "rect":
                it = QgsLayoutItemShape(layout)
                it.setShapeType(rect_t)
                it.setSymbol(_fill_sym(pr["fill"], pr["color"], pr["width"]))
                it.setId(pr.get("name") or "box")
                layout.addLayoutItem(it)
                place(it, pr["x"], pr["y"], pr["w"], pr["h"], page)
            elif kind == "poly":
                poly = QPolygonF([QPointF(x, y + page_y[page]) for x, y in pr["pts"]])
                if pr["closed"]:
                    it = QgsLayoutItemPolygon(poly, layout)
                    it.setSymbol(_fill_sym(pr["fill"], pr["color"], pr["width"]))
                else:
                    it = QgsLayoutItemPolyline(poly, layout)
                    it.setSymbol(_line_sym(pr["color"], pr["width"]))
                it.setId(pr.get("name") or "line")
                layout.addLayoutItem(it)
            elif kind == "image":
                it = QgsLayoutItemPicture(layout)
                it.setPicturePath(pr["path"])
                it.setId(pr.get("name") or "picture")
                layout.addLayoutItem(it)
                place(it, pr["x"], pr["y"], pr["w"], pr["h"], page)
            else:
                continue
        except Exception:
            log("print item '%s' failed: %s" % (pr.get("name"), traceback.format_exc()))
            continue
        if pr.get("group"):
            groups.setdefault((pr["group"], page), []).append(it)
    for (gname, page), items in groups.items():          # keep the Items panel short: one group per block and page
        if len(items) < 2:
            continue
        try:
            grp = layout.groupItems(items)
            if grp is not None:
                grp.setId("%s%s" % (gname, " (page %d)" % (page + 1) if sheet.pages > 1 else ""))
        except Exception:
            log("grouping '%s' failed: %s" % (gname, traceback.format_exc()))
    mgr.addLayout(layout)
    return layout


def export_pdf(layout, path):
    """Write the layout to `path`.  Returns '' when fine, otherwise a message."""
    exporter = QgsLayoutExporter(layout)
    settings = QgsLayoutExporter.PdfExportSettings()
    try:
        res = exporter.exportToPdf(path, settings)
    except Exception as e:
        return str(e)
    ok = _e(QgsLayoutExporter, "ExportResult", "Success")
    if res == ok:
        return ""
    return "PDF export failed (code %s). Is the file open in another program?" % res
