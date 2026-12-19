# -*- coding: utf-8 -*-
"""Merge the selected polygons of a layer into one polygon (one click, undoable)."""
import logging
from qgis.core import QgsGeometry, QgsWkbTypes

from .node_cleaner import tol_to_layer
from .splitter_core import _writable_field_indexes, refresh_derived


class MergeError(Exception):
    pass


def _polygons_only(g):
    """Drop any non-polygon pieces a GEOS operation may have returned."""
    if g is None or g.isNull():
        return QgsGeometry()
    parts = [p for p in g.asGeometryCollection()
             if QgsWkbTypes.geometryType(p.wkbType()) == QgsWkbTypes.PolygonGeometry and not p.isEmpty()]
    if not parts:
        return QgsGeometry()
    return QgsGeometry.collectGeometry(parts) if len(parts) > 1 else parts[0]


def _part_count(g):
    return len(g.asGeometryCollection())


def merged_geometry(layer, feats, gap_tol_m=0.001):
    """Union of the features' polygons -> (geometry, joined_gaps).

    Polygons that are separated by a hairline gap (<= gap_tol_m) are still
    joined.  The result may have several parts if the polygons are not adjacent.
    """
    geoms = [f.geometry() for f in feats if f.hasGeometry() and not f.geometry().isEmpty()]
    if len(geoms) < 2:
        raise MergeError("Need at least two polygons with geometry.")
    union = _polygons_only(QgsGeometry.unaryUnion(geoms))
    if union.isNull():
        raise MergeError("The union of the selected polygons is empty.")
    closed = False
    if _part_count(union) > 1:
        tol = tol_to_layer(layer, geoms[0], gap_tol_m)
        try:
            grown = union.buffer(tol, 4).buffer(-tol, 4)
            grown = _polygons_only(grown)
            if not grown.isNull() and _part_count(grown) < _part_count(union):
                union, closed = grown, True
        except Exception as _exc:
            logging.getLogger(__name__).debug("%s", _exc)
    if not union.isGeosValid():
        fixed = _polygons_only(union.makeValid())
        if fixed.isNull():
            raise MergeError("The merged shape is invalid and could not be repaired.")
        union = fixed
    return union, closed


def _as_layer_type(layer, g):
    g = QgsGeometry(g)
    multi = QgsWkbTypes.isMultiType(layer.wkbType())
    if multi and not g.isMultipart():
        g.convertToMultiType()
    elif not multi and g.isMultipart():
        parts = g.asGeometryCollection()
        if len(parts) == 1:
            g = parts[0]
    return g


def largest_feature(feats):
    """The polygon with the biggest area (the default one whose attributes are kept)."""
    return max(feats, key=lambda f: f.geometry().area() if f.hasGeometry() else 0.0)


def resolve_field_values(feats, keep_id, field_sources):
    """Which values the merged polygon gets, as {field name: value}.

    field_sources = {field name: id of the polygon the value is taken from}.  Fields that are not listed, or
    whose source is the kept polygon itself, are left alone (so they are not in the result)."""
    by_id = {f.id(): f for f in feats}
    out = {}
    for name, src in (field_sources or {}).items():
        if src == keep_id or src not in by_id:
            continue
        out[name] = by_id[src][name]
    return out


def merge_features(layer, feats, geom, keep_id=None, field_sources=None):
    """Write the merge into the layer (caller owns the edit command).

    The polygon `keep_id` (default: the largest) keeps its feature id and attributes; the others are deleted.
    `field_sources` ({field name: polygon id}) lets single attribute values come from another polygon.
    Returns (kept_fid, deleted_count)."""
    live_feats = []
    for f in feats:
        lf = layer.getFeature(f.id())
        live_feats.append(lf if lf.isValid() else f)

    by_id = {f.id(): f for f in live_feats}
    keep = by_id.get(keep_id) if keep_id is not None else None
    if keep is None:
        keep = largest_feature(live_feats)

    if not layer.changeGeometry(keep.id(), _as_layer_type(layer, geom)):
        raise MergeError("The layer refused the new geometry.")

    refresh_derived(layer, keep.id(), geom)          # area / perimeter fields follow the merged shape ...
    writable = set(_writable_field_indexes(layer))
    overrides = resolve_field_values(live_feats, keep.id(), field_sources)
    for name, value in overrides.items():            # ... unless the user chose a value for that field
        idx = layer.fields().lookupField(name)
        if idx >= 0 and idx in writable:
            if not layer.changeAttributeValue(keep.id(), idx, value):
                raise MergeError("Could not copy the value of field '%s'." % name)

    gone = [f.id() for f in live_feats if f.id() != keep.id()]
    if gone and not layer.deleteFeatures(gone):
        raise MergeError("Could not delete the merged polygons.")
    return keep.id(), len(gone)
