# -*- coding: utf-8 -*-
"""Polygon labels follow the VISIBLE part of the polygon.

With "whole polygon" centroids a label sits at the centre of the full polygon, so when you zoom into one corner of a
big polygon that centre is off the screen and the label disappears.  With "visible polygon" centroids QGIS puts the
label in the part that is on screen: the same place as before when the whole polygon is visible, and still a label
when only a part of it is.  upgrade_layer() applies this to label setups made by earlier versions (once per layer).
"""
import logging
from qgis.core import QgsPalLayerSettings, QgsRuleBasedLabeling, QgsVectorLayer, QgsVectorLayerSimpleLabeling, QgsWkbTypes

from .splitter_core import GEOM_POLYGON

LABEL_PROP = "bhoomi_mitra/label_cfg"             # same key as labels_search_dialog._PROP
DONE_PROP = "bhoomi_mitra/label_visible_centroid"


def make_visible(pal):
    """Settings of one label: centroid of the visible polygon, kept inside it."""
    for attr, val in (("centroidWhole", False), ("centroidInside", True)):
        try:
            setattr(pal, attr, val)
        except Exception as _exc:
            logging.getLogger(__name__).debug("%s", _exc)


def upgrade_layer(lyr):
    """Switch an existing Bhoomi Mitra label setup of a polygon layer to visible-polygon centroids (once)."""
    try:
        if not isinstance(lyr, QgsVectorLayer) or QgsWkbTypes.geometryType(lyr.wkbType()) != GEOM_POLYGON:
            return False
        if not lyr.customProperty(LABEL_PROP, "") or lyr.customProperty(DONE_PROP, "") == "1":
            return False
        lab = lyr.labeling()
        if lab is None:
            return False
        new = lab.clone()                              # never edit the live labeling: the canvas may be drawing it
        if isinstance(new, QgsRuleBasedLabeling):
            for rule in new.rootRule().descendants():
                st = rule.settings()
                if st is not None:
                    st = QgsPalLayerSettings(st)
                    make_visible(st)
                    rule.setSettings(st)
        elif isinstance(new, QgsVectorLayerSimpleLabeling):
            st = QgsPalLayerSettings(new.settings())
            make_visible(st)
            new.setSettings(st)
        else:
            return False
        lyr.setLabeling(new)                           # the proper way: stops running renders, then repaints
        lyr.setCustomProperty(DONE_PROP, "1")         # the user may change it later in QGIS; do not redo it
        lyr.triggerRepaint()
        return True
    except Exception:
        return False
