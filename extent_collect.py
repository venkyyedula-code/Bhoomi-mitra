# -*- coding: utf-8 -*-
"""Measure polygon extents, the dissolved extent and which polygons share a boundary.
Read-only (never changes geometry).  No GUI code."""
from qgis.core import NULL, QgsGeometry, QgsSpatialIndex, QgsWkbTypes

from .splitter_core import GEOM_LINE, GEOM_POLYGON, UNITS, _clean, _is_polygon, make_area_m2


def make_measurer(layer):
    """geometry -> area in square metres, following the project ellipsoid (None = planar grid area)."""
    return make_area_m2(layer.crs())


def _label(feature, field):
    if not field:
        return str(feature.id())
    v = feature[field]
    if v is None or v == NULL or str(v).strip() == "":
        return str(feature.id())
    return str(v).strip()


def shares_boundary(ga, gb, tol):
    """True when the polygons touch along a line (or overlap), or lie within tol of each other."""
    if ga.intersects(gb):
        inter = ga.intersection(gb)
        if inter is not None and not inter.isNull() and not inter.isEmpty():
            for part in inter.asGeometryCollection():       # a single geometry gives a one-item list
                gt = QgsWkbTypes.geometryType(part.wkbType())
                if gt == GEOM_POLYGON and part.area() > 0:
                    return True
                if gt == GEOM_LINE and part.length() > 0:
                    return True
    return tol > 0 and ga.distance(gb) <= tol


def measure(layer, fids, unit="acre", label_field=None, tol=0.0):
    """Collect everything the extent reconciliation needs.

    Returns dict(areas={fid: extent in `unit`}, labels={fid: text}, neigh={fid: set(fid)},
    union_area=extent of the dissolved polygons in `unit`, invalid=[fid], skipped=[fid])."""
    m2 = UNITS[unit][1] or 1.0
    area_of = make_measurer(layer)
    areas, labels, geoms = {}, {}, {}
    invalid, skipped = [], []
    for fid in sorted(fids):
        f = layer.getFeature(fid)
        if not f.isValid() or not f.hasGeometry() or not _is_polygon(f.geometry()):
            skipped.append(fid)
            continue
        g = QgsGeometry(f.geometry())
        if not g.isGeosValid():
            invalid.append(fid)
        areas[fid] = area_of(g) / m2
        labels[fid] = _label(f, label_field)
        geoms[fid] = g

    union_area = 0.0
    if geoms:
        parts = [g if g.isGeosValid() else _clean(g) for g in geoms.values()]
        parts = [g for g in parts if g is not None and not g.isNull()]
        u = QgsGeometry.unaryUnion(parts) if len(parts) > 1 else (parts[0] if parts else None)
        if u is not None and not u.isNull():
            union_area = area_of(u) / m2

    index = QgsSpatialIndex()
    boxes = {}
    for fid, g in geoms.items():
        f = layer.getFeature(fid)
        index.addFeature(f)
        boxes[fid] = g.boundingBox()
    neigh = {fid: set() for fid in geoms}
    for fid, g in geoms.items():
        r = boxes[fid]
        r.grow(tol if tol > 0 else 1e-9)
        for n in index.intersects(r):
            if n == fid or n not in geoms or n in neigh[fid]:
                continue
            if shares_boundary(g, geoms[n], tol):
                neigh[fid].add(n)
                neigh[n].add(fid)
    return {"areas": areas, "labels": labels, "neigh": neigh, "union_area": union_area,
            "invalid": invalid, "skipped": skipped}
