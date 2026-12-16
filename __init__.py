# -*- coding: utf-8 -*-


def classFactory(iface):
    from .polygon_splitter import PolygonSplitterPlugin
    return PolygonSplitterPlugin(iface)
