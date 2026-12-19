# -*- coding: utf-8 -*-
"""Small helper: one undoable edit command on a vector layer."""
from qgis.core import Qgis

try:  # scoped enums on new QGIS, flat ones on old
    _ML = Qgis.MessageLevel
    INFO, WARNING, CRITICAL, SUCCESS = _ML.Info, _ML.Warning, _ML.Critical, _ML.Success
except AttributeError:
    INFO, WARNING, CRITICAL, SUCCESS = Qgis.Info, Qgis.Warning, Qgis.Critical, Qgis.Success


class EditSession:
    """begin() switches the layer to edit mode if needed and opens an edit
    command; end(True) commits it to the undo stack (Ctrl+Z undoes it),
    end(False) discards it (and leaves edit mode again if we entered it)."""

    def __init__(self, layer, title):
        self.layer, self.title = layer, title
        self.started = False
        self.open = False

    def begin(self):
        if not self.layer.isEditable():
            if not self.layer.startEditing():
                return False
            self.started = True
        self.layer.beginEditCommand(self.title)
        self.open = True
        return True

    def end(self, ok):
        if not self.open:
            return
        self.open = False
        if ok:
            self.layer.endEditCommand()
            self.layer.updateExtents()
            self.layer.triggerRepaint()
        else:
            self.layer.destroyEditCommand()
            if self.started:
                self.layer.rollBack()
