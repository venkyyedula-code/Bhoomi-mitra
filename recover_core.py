# -*- coding: utf-8 -*-
"""Recover missing polygon geometries from the WKT text kept in an attribute field.

Nothing here writes to a layer.  The dialog restores a geometry onto the EXISTING feature id with
changeGeometry(), so the attribute record (LPM / Survey / Khata number, extent ...) is never touched
and no feature is ever added.
"""
import logging
from qgis.core import (NULL, QgsCoordinateTransform, QgsGeometry, QgsProject, QgsSpatialIndex, QgsWkbTypes)

from .splitter_core import GEOM_POLYGON, _polygons_only, ground_area

LEVEL_OK, LEVEL_WARN, LEVEL_BLOCK = 0, 1, 2
DUP_SHARE = 0.95           # two polygons sharing >= 95 % of the smaller area and of similar size = duplicate
EXTENT_TOL = 0.05          # warn when the drawn area differs by more than 5 % from the recorded extent


def is_missing(feat):
    """True when the record has a NULL / empty geometry."""
    return (not feat.hasGeometry()) or feat.geometry().isNull() or feat.geometry().isEmpty()


def find_missing(layer):
    return [f for f in layer.getFeatures() if is_missing(f)]


def text_of(v):
    return "" if (v is None or v == NULL) else str(v)


def norm(v):
    """Normalised key text for comparing attribute values."""
    return text_of(v).strip().lower()


def to_float(v):
    try:
        return float(text_of(v).replace(",", "").strip())
    except ValueError:
        return None


def parse_wkt(text, src_crs, dst_crs, keep_z=False):
    """(polygon geometry in dst_crs or None, error text).  Reads WKT such as POLYGON((x y, x y, ...))."""
    t = text_of(text).strip()
    if not t:
        return None, "the WKT field is empty"
    if t.upper().startswith("SRID="):               # EWKT: SRID=4326;POLYGON(...)
        t = t.split(";", 1)[-1].strip()
    g = QgsGeometry.fromWkt(t)
    if g is None or g.isNull() or g.isEmpty():
        return None, "cannot read the WKT text (incomplete or damaged - a short text field may have cut it off)"
    if QgsWkbTypes.geometryType(g.wkbType()) != GEOM_POLYGON:
        return None, "the WKT is not a polygon (%s)" % QgsWkbTypes.displayString(g.wkbType())
    if not keep_z:
        try:
            g.get().dropZValue()
            g.get().dropMValue()
        except Exception as _exc:
            logging.getLogger(__name__).debug("%s", _exc)
    if src_crs is not None and dst_crs is not None and src_crs != dst_crs:
        try:
            g.transform(QgsCoordinateTransform(src_crs, dst_crs, QgsProject.instance()))
        except Exception:
            return None, "could not convert the WKT to the layer CRS"
    return g, ""


def repair(geom):
    """(valid polygon geometry or None, note).  Uses makeValid() and keeps only the polygon parts."""
    try:
        g = geom.makeValid()
    except Exception:
        return None, "could not be repaired"
    g = _polygons_only(g)
    if g is None or g.isNull() or g.isEmpty() or g.area() <= 0:
        return None, "could not be repaired"
    return g, "repaired (made valid)"


def why_invalid(geom):
    try:
        errs = geom.validateGeometry()
        if errs:
            return "; ".join(sorted({e.what() for e in errs}))[:160]
    except Exception as _exc:
        logging.getLogger(__name__).debug("%s", _exc)
    return "invalid geometry"


class Checker(object):
    """Validation + topology checks of recovered polygons against the layer and against each other."""

    def __init__(self, layer, key_field=None, extent_field=None, extent_unit="acre"):
        self.layer = layer
        self.key_field = key_field
        self.extent_field = extent_field
        self.extent_unit = extent_unit
        self.index = QgsSpatialIndex()
        self.geoms = {}                     # fid -> geometry of records that HAVE one
        self.key_ids = {}                   # normalised key -> [fids]
        for f in layer.getFeatures():
            if self.key_field:
                k = norm(f[self.key_field])
                if k:
                    self.key_ids.setdefault(k, []).append(f.id())
            if not is_missing(f):
                self.index.addFeature(f)
                self.geoms[f.id()] = f.geometry()

    def dup_key_note(self, feat):
        """Warning text when another record carries the same key value (duplicate attribute record)."""
        if not self.key_field:
            return ""
        k = norm(feat[self.key_field])
        ids = [i for i in self.key_ids.get(k, []) if i != feat.id()] if k else []
        if not ids:
            return ""
        return "%s “%s” is also used by feature id %s" % (
            self.key_field, text_of(feat[self.key_field]), ", ".join(str(i) for i in ids[:5]))

    def area_in_unit(self, geom):
        return ground_area(self.layer, geom, self.extent_unit)

    def check(self, feat, geom, other_pending):
        """-> (level, [messages]).  `other_pending` = {fid: geometry} of the other recovered polygons."""
        msgs, level = [], LEVEL_OK
        if geom is None or geom.isNull() or geom.isEmpty() or geom.area() <= 0:
            return LEVEL_BLOCK, ["empty or zero-area polygon"]
        if not geom.isGeosValid():
            return LEVEL_BLOCK, ["invalid geometry: " + why_invalid(geom)]
        a1 = geom.area()
        tol = a1 * 1e-6
        shown = 0
        pools = [(oid, self.geoms[oid], "feature %d" % oid) for oid in self.index.intersects(geom.boundingBox())
                 if oid != feat.id() and oid in self.geoms]
        pools += [(oid, og, "recovered feature %d" % oid) for oid, og in other_pending.items()
                  if oid != feat.id() and og.boundingBox().intersects(geom.boundingBox())]
        for oid, og, label in pools:
            if not geom.intersects(og):
                continue
            inter = geom.intersection(og)
            ia = 0.0 if inter.isNull() or inter.isEmpty() else inter.area()
            if ia <= tol:
                continue                                    # touching edges only: fine
            a2 = og.area()
            if ia >= DUP_SHARE * min(a1, a2) and abs(a1 - a2) <= (1 - DUP_SHARE) * max(a1, a2):
                return LEVEL_BLOCK, ["duplicates the polygon of %s" % label]
            level = max(level, LEVEL_WARN)
            if shown < 4:
                msgs.append("overlaps %s by %.4f %s (%.1f %% of this polygon)" % (
                    label, ground_area(self.layer, inter, self.extent_unit), self.extent_unit, 100.0 * ia / a1))
                shown += 1
        if self.extent_field:
            rec = to_float(feat[self.extent_field])
            if rec and rec > 0:
                drawn = self.area_in_unit(geom)
                diff = (drawn - rec) / rec
                if abs(diff) > EXTENT_TOL:
                    level = max(level, LEVEL_WARN)
                    msgs.append("area %.4f %s differs %+.1f %% from the recorded extent %.4f" % (
                        drawn, self.extent_unit, 100 * diff, rec))
                else:
                    msgs.append("area %.4f %s matches the recorded extent (%+.1f %%)" % (drawn, self.extent_unit,
                                                                                         100 * diff))
        return level, msgs
