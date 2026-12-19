# -*- coding: utf-8 -*-
"""Map tool: draw ridge lines / inner shapes and move, mirror or offset them (with snapping).

Modes
  draw    click = bend, drag = freehand, right-click / double-click finishes a line,
          clicking the first point again closes an inner shape
  pick    click a line to make it the active line
  move    click base point, click destination
  mirror  click two points = mirror axis
  offset  move the mouse: the copy follows the cursor, click to place it
  adjust  drag a ridge point (areas update live), click a line to add a point, right-click a point to remove it
Every click honours the project's snapping settings and shows the snap marker.

Keys (while this tool is active the keys are NOT passed on to QGIS, so they can never delete a polygon):
  Backspace  go back one point (draw) / undo the last adjustment (adjust)
  Delete     remove the last line (draw) / the selected point (adjust)
  Enter      finish, Esc cancel
"""
import logging
import math

from qgis.PyQt.QtCore import QEvent, QObject, Qt, pyqtSignal
from qgis.PyQt.QtGui import QColor, QCursor
from qgis.PyQt.QtWidgets import QAbstractSpinBox, QApplication, QComboBox, QLineEdit, QPlainTextEdit, QTextEdit
from qgis.core import QgsGeometry, QgsPointXY
from qgis.gui import QgsMapTool, QgsRubberBand
from .safety import guard_tool
from .canvas_items import TrackedBand, TrackedMarker

from . import line_ops as lo
from .osnap import OSnapper
from .ringmath import point_segment_distance
from .splitter_core import GEOM_LINE, GEOM_POINT

try:
    from qgis.gui import QgsSnapIndicator
except Exception:                       # very old QGIS: no indicator, snapping still works
    QgsSnapIndicator = None

FREEHAND_PX = 5          # minimum mouse travel (pixels) between freehand points
CLOSE_PX = 10            # clicking this close to the first point closes a shape
PICK_PX = 12             # pick radius for the "pick line" mode
VERTEX_PX = 12           # grab radius for a ridge point in "adjust" mode
SEGMENT_PX = 8           # click this close to a line (adjust mode) to add a point there
HISTORY_MAX = 60

MODES = ("draw", "adjust", "pick", "move", "mirror", "offset")

try:
    _ICON_CIRCLE = QgsRubberBand.ICON_CIRCLE
    _ICON_BOX = QgsRubberBand.ICON_FULL_BOX
except AttributeError:                  # scoped enums (QGIS 3.3x+ / Qt6)
    _ICON_CIRCLE = QgsRubberBand.IconType.ICON_CIRCLE
    _ICON_BOX = QgsRubberBand.IconType.ICON_FULL_BOX

_TEXT_WIDGETS = (QLineEdit, QTextEdit, QPlainTextEdit, QAbstractSpinBox)


class _KeyGuard(QObject):
    """Application-wide filter, active only while the ridge tool is the current map tool.

    QGIS binds Backspace / Delete to "delete selected features".  That shortcut is processed BEFORE the map
    tool sees the key, so Backspace used to delete the polygon instead of going back one point.  Here the
    shortcut is switched off for these two keys (ShortcutOverride) and the key is handed to the tool."""

    def __init__(self, tool):
        super().__init__(tool.canvas_)
        self.tool = tool
        self.windows = []                   # windows whose keys belong to the tool (QGIS main window, ridge dialog)

    def eventFilter(self, obj, ev):
        try:
            t = ev.type()
            if t not in (QEvent.Type.KeyPress, QEvent.Type.ShortcutOverride):
                return False
            k = ev.key()
            if k not in (Qt.Key.Key_Backspace, Qt.Key.Key_Delete):
                return False
            if ev.modifiers() & (Qt.KeyboardModifier.ControlModifier | Qt.KeyboardModifier.AltModifier):
                return False
            tool = self.tool
            if tool.canvas_.mapTool() is not tool:
                return False
            if not tool._has_key_target(k):
                return False                # nothing to undo/delete here: let QGIS handle Delete/Backspace
            win = QApplication.activeWindow()
            if self.windows and win not in self.windows:
                return False
            fw = QApplication.focusWidget()
            if isinstance(fw, _TEXT_WIDGETS) or (isinstance(fw, QComboBox) and fw.isEditable()):
                return False                # typing in a box: leave the key alone
            if t == QEvent.Type.ShortcutOverride:
                ev.accept()                 # no QGIS shortcut for this key now
                return False
            if k == Qt.Key.Key_Backspace:
                tool.undo_point()
            else:
                tool.delete_key()
            ev.accept()
            return True
        except Exception:
            return False


def _xy(p):
    return (p.x(), p.y())


def _pt(t):
    return QgsPointXY(t[0], t[1])


@guard_tool
class RidgeTool(QgsMapTool):
    linesChanged = pyqtSignal()     # finished lines changed or a freehand stroke ended
    finished = pyqtSignal()         # Enter / right-click on an empty line
    cancelled = pyqtSignal()
    activeChanged = pyqtSignal(int)  # index of the active line (-1 = none)
    transformed = pyqtSignal(str)   # a move / mirror / offset was applied (its name)
    hint = pyqtSignal(str)          # short instruction for the dialog's status line
    dragging = pyqtSignal()         # a ridge point is being dragged (adjust mode): update the areas live
    vertexSelected = pyqtSignal(bool)   # a ridge point was (de)selected in adjust mode
    modeChanged = pyqtSignal(str)   # the tool switched mode by itself (e.g. Backspace in "move" mode)

    def __init__(self, canvas):
        super().__init__(canvas)
        self.canvas_ = canvas
        self.lines = []             # finished lines, map CRS (closed ones repeat their first point)
        self.cur = []               # line being drawn
        self.mode = "draw"
        self.auto_close = False     # finishing a line joins its end to its start (inner shape)
        self.target_all = False     # move / mirror / offset act on all lines, not only the active one
        self.keep_original = False  # mirror / move / offset add a copy instead of replacing
        self.active = -1            # active line (default: the last one)
        self.m_per_unit = 1.0       # metres per map unit (set by the dialog)
        self._down = False
        self._last_px = None
        self._p1 = None             # first click of move / mirror
        self.sel = None             # selected ridge point (line index, point index) in adjust mode
        self._drag = None           # (line index, point index, lines before the drag)
        self._hist = []             # copies of `lines` for Backspace in adjust mode
        self._guard = _KeyGuard(self)
        self._rb_done = TrackedBand(canvas, GEOM_LINE)
        self._rb_done.setColor(QColor(192, 57, 43))
        self._rb_done.setWidth(3)
        self._rb_act = TrackedBand(canvas, GEOM_LINE)
        self._rb_act.setColor(QColor(0, 120, 215))
        self._rb_act.setWidth(4)
        self._rb_cur = TrackedBand(canvas, GEOM_LINE)
        self._rb_cur.setColor(QColor(230, 120, 20))
        self._rb_cur.setWidth(2)
        self._rb_prev = TrackedBand(canvas, GEOM_LINE)
        self._rb_prev.setColor(QColor(46, 160, 67))
        self._rb_prev.setWidth(2)
        self._rb_axis = TrackedBand(canvas, GEOM_LINE)
        self._rb_axis.setColor(QColor(120, 120, 120))
        self._rb_axis.setWidth(1)
        self._rb_pts = self._point_band(canvas, QColor(230, 120, 20), 8, _ICON_CIRCLE)     # points of the line being drawn
        self._rb_vtx = self._point_band(canvas, QColor(0, 120, 215), 10, _ICON_BOX)         # ridge points (adjust mode)
        self._rb_sel = self._point_band(canvas, QColor(255, 200, 0), 15, _ICON_CIRCLE)      # the selected ridge point
        self._snap = QgsSnapIndicator(canvas) if QgsSnapIndicator is not None else None
        self._os = OSnapper(canvas)
        self.setCursor(QCursor(Qt.CursorShape.CrossCursor))

    @staticmethod
    def _point_band(canvas, color, size, icon):
        rb = TrackedBand(canvas, GEOM_POINT)
        rb.setColor(color)
        rb.setIconSize(size)
        rb.setIcon(icon)
        return rb

    def set_guard_windows(self, windows):
        self._guard.windows = list(windows)

    # ---- map tool life cycle --------------------------------------------
    def activate(self):
        super().activate()
        app = QApplication.instance()
        if app is not None:
            app.installEventFilter(self._guard)

    def _remove_guard(self):
        app = QApplication.instance()
        if app is not None:
            try:
                app.removeEventFilter(self._guard)
            except Exception as _exc:
                logging.getLogger(__name__).debug("%s", _exc)

    # ---- public API -----------------------------------------------------
    def all_lines(self):
        """Finished lines plus the line being drawn (if it has 2+ points)."""
        out = [list(line) for line in self.lines]
        if len(self.cur) >= 2:
            out.append(list(self.cur))
        return out

    def set_mode(self, mode):
        if mode not in MODES:
            return
        self.mode = mode
        self._p1 = None
        self._drag = None
        self._rb_prev.reset(GEOM_LINE)
        self._rb_axis.reset(GEOM_LINE)
        if mode != "draw" and self.cur:
            self.finish_line()
        if mode != "adjust":
            self._select(None)
        self.hint.emit({
            "draw": "Click = bend, drag = freehand, right-click finishes a line. Backspace = back one point. "
                    "Click the first point again to close an inner shape.",
            "adjust": "Drag a blue point to move it (the areas update live). Click on a line to add a point, "
                      "right-click a point to remove it. Backspace undoes.",
            "pick": "Click a line to make it the active line (blue).",
            "move": "Click the base point, then the destination (snaps to vertices / edges).",
            "mirror": "Click two points to set the mirror axis (snaps to vertices / edges).",
            "offset": "Move the mouse to the side you want the parallel copy; click to place it.",
        }[mode])
        self._redraw()

    def clear(self):
        self.lines, self.cur, self.active, self._p1 = [], [], -1, None
        self._hist = []
        self._select(None)
        self._redraw()
        self.linesChanged.emit()

    def finish_line(self):
        if (self.auto_close and len(self.cur) >= 3
                and not lo.is_closed([_xy(p) for p in self.cur], 0.0)):
            self.cur.append(QgsPointXY(self.cur[0]))
        if len(self.cur) >= 2:
            self.lines.append(self.cur)
            self.active = len(self.lines) - 1
        self.cur = []
        self._redraw()
        self.linesChanged.emit()

    def close_current(self):
        """Close the line being drawn into an inner shape and finish it."""
        if len(self.cur) >= 3:
            self.cur.append(QgsPointXY(self.cur[0]))
            self.finish_line()

    def _has_key_target(self, key):
        """Return True only when the ridge tool actually has something for Backspace / Delete to act on."""
        if key == Qt.Key.Key_Backspace:
            if self.mode == "adjust":
                return bool(self._hist)
            return bool(self.cur or self.lines)
        if key == Qt.Key.Key_Delete:
            if self.mode == "adjust" and self.sel is not None:
                return True
            return bool(self.cur or self.lines)
        return False

    def undo_point(self):
        """Backspace: go back ONE point (draw) or undo the last adjustment (adjust).  Never deletes a polygon."""
        if self.mode == "adjust":
            self.undo_edit()
            return
        if self.mode != "draw":                # a point-by-point undo only makes sense while drawing
            self.set_mode("draw")
            self.modeChanged.emit("draw")
        if self.cur:
            self.cur.pop()
            self.hint.emit("Went back one point." if self.cur else "Back at the start - click to begin a new line.")
        elif self.lines:                       # the last line is finished: reopen it and drop its last point
            last = self.lines.pop()
            self.cur = list(last[:-1])         # a closed shape loses its closing point, an open line its end point
            self.hint.emit("Line reopened - went back one point. Click to carry on, right-click to finish.")
        else:
            self.hint.emit("Nothing to undo.")
        self.active = len(self.lines) - 1
        self._redraw()
        self.linesChanged.emit()

    def delete_last_line(self):
        if self.cur:
            self.cur = []
        elif self.lines:
            idx = self.active if 0 <= self.active < len(self.lines) else len(self.lines) - 1
            self.lines.pop(idx)
        self.active = len(self.lines) - 1
        self._redraw()
        self.linesChanged.emit()

    def delete_key(self):
        """Delete key: remove the selected point (adjust) or the last line."""
        if self.mode == "adjust" and self.sel is not None:
            li, vi = self.sel
            self._push_history()
            if self._remove_vertex(li, vi):
                self._select(None)
                self._redraw()
                self.linesChanged.emit()
            else:
                self._hist.pop()
            return
        self.delete_last_line()

    def cleanup(self):
        self._remove_guard()
        self.lines, self.cur = [], []
        for rb in (self._rb_done, self._rb_act, self._rb_cur, self._rb_prev, self._rb_axis,
                   self._rb_pts, self._rb_vtx, self._rb_sel):
            rb.reset(GEOM_POINT if rb in (self._rb_pts, self._rb_vtx, self._rb_sel) else GEOM_LINE)
            try:
                self.canvas_.scene().removeItem(rb)
            except Exception as _exc:
                logging.getLogger(__name__).debug("%s", _exc)
        if self._snap is not None:
            try:
                self._snap.setMatch(self._snap_match())
            except Exception as _exc:
                logging.getLogger(__name__).debug("%s", _exc)

    @staticmethod
    def _snap_match():
        from qgis.core import QgsPointLocator
        return QgsPointLocator.Match()

    # ---- transformations (also called by the dialog's numeric fields) ---------
    def target_indices(self):
        if not self.lines:
            return []
        if self.target_all:
            return list(range(len(self.lines)))
        i = self.active if 0 <= self.active < len(self.lines) else len(self.lines) - 1
        return [i]

    def _apply(self, fn, name):
        idx = self.target_indices()
        if not idx:
            self.hint.emit("Draw (or pick) a line first.")
            return False
        new = []
        for i in idx:
            pts = fn([_xy(p) for p in self.lines[i]])
            new.append([_pt(t) for t in pts])
        self._push_history()
        if self.keep_original:
            self.lines.extend(new)
            self.active = len(self.lines) - 1
        else:
            for i, ln in zip(idx, new):
                self.lines[i] = ln
        self._p1 = None
        self._redraw()
        self.linesChanged.emit()
        self.transformed.emit(name)
        return True

    def apply_move(self, dx, dy):
        return self._apply(lambda pts: lo.move_line(pts, dx, dy), "move")

    def apply_mirror(self, a, b):
        try:
            return self._apply(lambda pts: lo.mirror_line(pts, a, b), "mirror")
        except ValueError as e:
            self.hint.emit(str(e))
            return False

    def apply_offset(self, signed_dist_map_units):
        return self._apply(lambda pts: lo.offset_line(pts, signed_dist_map_units), "offset")

    # ---- adjust mode: ridge points ---------------------------------------
    def selected_vertex(self):
        """(line index, point index) of the selected ridge point, or None."""
        return self.sel if (self.sel is not None and self._valid_sel()) else None

    def _valid_sel(self):
        li, vi = self.sel
        return 0 <= li < len(self.lines) and 0 <= vi < len(self.lines[li])

    def _select(self, sel):
        had = self.sel is not None
        self.sel = sel
        if had or sel is not None:
            self.vertexSelected.emit(sel is not None)

    def _push_history(self):
        self._hist.append([list(ln) for ln in self.lines])
        if len(self._hist) > HISTORY_MAX:
            self._hist.pop(0)

    def undo_edit(self):
        """Backspace in adjust mode: put the lines back as they were before the last adjustment."""
        if self._hist:
            self.lines = self._hist.pop()
            self.active = min(self.active, len(self.lines) - 1)
            if self.sel is not None and not self._valid_sel():
                self._select(None)
            self._redraw()
            self.linesChanged.emit()
            self.hint.emit("Undone. (%d more step(s) can be undone)" % len(self._hist))
        else:
            self.hint.emit("Nothing to undo.")

    def set_vertex(self, li, vi, pt):
        """Move ridge point (li, vi) to pt (map CRS); a closed shape keeps its first = last point."""
        if not (0 <= li < len(self.lines) and 0 <= vi < len(self.lines[li])):
            return False
        ln = self.lines[li]
        closed = lo.is_closed([_xy(p) for p in ln], 0.0)
        ln[vi] = QgsPointXY(pt)
        if closed and vi in (0, len(ln) - 1):
            ln[0] = QgsPointXY(pt)
            ln[-1] = QgsPointXY(pt)
        self._redraw()
        return True

    def commit_vertex_move(self):
        """Called by the dialog after it moved a point itself (the exact-area fit): makes it one undo step."""
        self.linesChanged.emit()

    def push_undo_point(self):
        self._push_history()

    def _remove_vertex(self, li, vi):
        ln = self.lines[li]
        closed = lo.is_closed([_xy(p) for p in ln], 0.0)
        if closed:
            core = list(ln[:-1])
            if len(core) <= 3:
                self.hint.emit("A closed shape needs at least 3 points.")
                return False
            del core[vi % len(core)]
            self.lines[li] = core + [QgsPointXY(core[0])]
        else:
            if len(ln) <= 2:
                self.hint.emit("A line needs at least 2 points.")
                return False
            del ln[vi]
        return True

    def _vertex_at(self, e_pos):
        """Nearest ridge point within VERTEX_PX of the mouse: (line index, point index) or None."""
        mtp = self.canvas_.mapSettings().mapToPixel()
        best = None
        for li, ln in enumerate(self.lines):
            for vi, p in enumerate(ln):
                q = mtp.transform(p)
                d = math.hypot(q.x() - e_pos.x(), q.y() - e_pos.y())
                if d <= VERTEX_PX and (best is None or d < best[0]):
                    best = (d, li, vi)
        return None if best is None else (best[1], best[2])

    def _segment_at(self, e_pos):
        """Nearest ridge segment within SEGMENT_PX: (line index, index of its first point, point on it) or None."""
        mtp = self.canvas_.mapSettings().mapToPixel()
        best = None
        for li, ln in enumerate(self.lines):
            px = [mtp.transform(p) for p in ln]
            for i in range(len(ln) - 1):
                a, b = (px[i].x(), px[i].y()), (px[i + 1].x(), px[i + 1].y())
                d, f = point_segment_distance((e_pos.x(), e_pos.y()), a, b)
                if d <= SEGMENT_PX and (best is None or d < best[0]):
                    pa, pb = ln[i], ln[i + 1]
                    best = (d, li, i, QgsPointXY(pa.x() + f * (pb.x() - pa.x()), pa.y() + f * (pb.y() - pa.y())))
        return None if best is None else (best[1], best[2], best[3])

    def _adjust_press(self, e, pt):
        hit = self._vertex_at(e.pos())
        if hit is None:
            seg = self._segment_at(e.pos())
            if seg is not None:                      # click on a line: add a point there and drag it
                li, i, p = seg
                before = [list(ln) for ln in self.lines]
                self.lines[li].insert(i + 1, p)
                hit = (li, i + 1)
                self._drag = (hit[0], hit[1], before)
        else:
            self._drag = (hit[0], hit[1], [list(ln) for ln in self.lines])
        if hit is None:
            self._select(None)
            self._redraw()
            return
        self.active = hit[0]
        self._select(hit)
        self._redraw()

    def _adjust_move(self, e, pt):
        if self._drag is not None:
            li, vi, _before = self._drag
            self.set_vertex(li, vi, pt)
            self.dragging.emit()
            return
        self.setCursor(QCursor(Qt.CursorShape.PointingHandCursor if (
            self._vertex_at(e.pos()) is not None or self._segment_at(e.pos()) is not None)
            else Qt.CursorShape.CrossCursor))

    def _adjust_release(self, e):
        if self._drag is None:
            return
        li, vi, before = self._drag
        self._drag = None
        if before != [list(ln) for ln in self.lines]:
            self._hist.append(before)
            if len(self._hist) > HISTORY_MAX:
                self._hist.pop(0)
        self._redraw()
        self.linesChanged.emit()

    def _adjust_cancel_drag(self):
        if self._drag is not None:
            _li, _vi, before = self._drag
            self.lines = before
            self._drag = None
            self._redraw()
            self.linesChanged.emit()
            return True
        return False

    # ---- drawing ---------------------------------------------------------
    def _redraw(self, cursor=None):
        done = [list(line) for i, line in enumerate(self.lines) if i != self.active]
        if done:
            self._rb_done.setToGeometry(QgsGeometry.fromMultiPolylineXY(done), None)
        else:
            self._rb_done.reset(GEOM_LINE)
        if 0 <= self.active < len(self.lines):
            self._rb_act.setToGeometry(QgsGeometry.fromPolylineXY(list(self.lines[self.active])), None)
        else:
            self._rb_act.reset(GEOM_LINE)
        pts = list(self.cur) + ([cursor] if (cursor is not None and self.cur and self.mode == "draw") else [])
        if len(pts) >= 2:
            self._rb_cur.setToGeometry(QgsGeometry.fromPolylineXY(pts), None)
        else:
            self._rb_cur.reset(GEOM_LINE)
        if self.cur and self.mode == "draw":          # show every point of the line being drawn (Backspace goes back one)
            self._rb_pts.setToGeometry(QgsGeometry.fromMultiPointXY(list(self.cur)), None)
        else:
            self._rb_pts.reset(GEOM_POINT)
        self._redraw_vertices()

    def _redraw_cursor(self, cursor):
        """Mouse move while drawing: only the line to the cursor changes (the other bands stay as they are)."""
        pts = list(self.cur) + ([cursor] if (cursor is not None and self.cur) else [])
        if len(pts) >= 2:
            self._rb_cur.setToGeometry(QgsGeometry.fromPolylineXY(pts), None)
        else:
            self._rb_cur.reset(GEOM_LINE)

    def _redraw_vertices(self):
        if self.mode == "adjust" and self.lines:
            allv = [QgsPointXY(p) for ln in self.lines for p in ln]
            self._rb_vtx.setToGeometry(QgsGeometry.fromMultiPointXY(allv), None)
        else:
            self._rb_vtx.reset(GEOM_POINT)
        if self.mode == "adjust" and self.sel is not None and self._valid_sel():
            li, vi = self.sel
            self._rb_sel.setToGeometry(QgsGeometry.fromPointXY(QgsPointXY(self.lines[li][vi])), None)
        else:
            self._rb_sel.reset(GEOM_POINT)

    def _show_preview(self, lines):
        lines = [line for line in lines if len(line) >= 2]
        if lines:
            self._rb_prev.setToGeometry(QgsGeometry.fromMultiPolylineXY(
                [[_pt(t) for t in line] for line in lines]), None)
        else:
            self._rb_prev.reset(GEOM_LINE)

    def _targets_xy(self):
        return [[_xy(p) for p in self.lines[i]] for i in self.target_indices()]

    def _own_segments(self):
        """Sides of the ridge lines drawn so far - so a new ridge can snap to them (end / mid / cross)."""
        def t(p):
            return (p[0], p[1]) if isinstance(p, (tuple, list)) else (p.x(), p.y())
        segs = []
        for ln in list(self.lines) + [self.cur]:
            pts = [t(p) for p in ln]
            segs += list(zip(pts, pts[1:]))
        return segs

    def _snapped(self, e):
        ref = _pt(self.cur[-1]) if self.cur else None
        return self._os.point(e, ref=ref, extra_segments=self._own_segments(), ortho_from=ref)

    def _px_dist(self, a, b):
        mtp = self.canvas_.mapSettings().mapToPixel()
        pa, pb = mtp.transform(a), mtp.transform(b)
        return math.hypot(pa.x() - pb.x(), pa.y() - pb.y())

    # ---- events ----------------------------------------------------------
    def canvasPressEvent(self, e):
        if e.button() == Qt.MouseButton.RightButton:
            if self.mode == "adjust":                  # right-click a ridge point = remove it
                if self._adjust_cancel_drag():
                    return
                hit = self._vertex_at(e.pos())
                if hit is not None:
                    self._push_history()
                    if self._remove_vertex(*hit):
                        self._select(None)
                        self._redraw()
                        self.linesChanged.emit()
                    else:
                        self._hist.pop()
                return
            if self.mode != "draw":
                self._p1 = None
                self._rb_prev.reset(GEOM_LINE)
                self._rb_axis.reset(GEOM_LINE)
                return
            if self.cur:
                self.finish_line()
            else:
                self.finished.emit()
            return
        if e.button() != Qt.MouseButton.LeftButton:
            return
        pt = self._snapped(e)
        if self.mode == "adjust":
            self._adjust_press(e, pt)
            return
        if self.mode == "draw":
            self._down = True
            self._last_px = e.pos()
            if len(self.cur) >= 3 and self._px_dist(pt, self.cur[0]) <= CLOSE_PX:
                self._down = False
                self.cur.append(QgsPointXY(self.cur[0]))        # close the shape
                self.finish_line()
                return
            self._add(pt)
            self._redraw()
        elif self.mode == "pick":
            self._pick(pt)
        elif self.mode == "move":
            if self._p1 is None:
                if self.target_indices():
                    self._p1 = QgsPointXY(pt)
                else:
                    self.hint.emit("Draw (or pick) a line first.")
            else:
                dx, dy = pt.x() - self._p1.x(), pt.y() - self._p1.y()
                self.apply_move(dx, dy)
                self._rb_prev.reset(GEOM_LINE)
        elif self.mode == "mirror":
            if self._p1 is None:
                if self.target_indices():
                    self._p1 = QgsPointXY(pt)
                else:
                    self.hint.emit("Draw (or pick) a line first.")
            elif self._p1.distance(pt) > 0:
                a = _xy(self._p1)
                self.apply_mirror(a, _xy(pt))
                self._rb_prev.reset(GEOM_LINE)
                self._rb_axis.reset(GEOM_LINE)
        elif self.mode == "offset":
            d = self._offset_for(pt)
            if d:
                self.apply_offset(d)
                self._rb_prev.reset(GEOM_LINE)

    def _pick(self, pt):
        tol = PICK_PX * self.canvas_.mapUnitsPerPixel()
        i = lo.nearest_line([[_xy(p) for p in line] for line in self.lines], _xy(pt), tol)
        if i is None:
            return
        self.active = i
        self._redraw()
        self.activeChanged.emit(i)

    def _offset_for(self, pt):
        idx = self.target_indices()
        if not idx:
            return 0.0
        base = [_xy(p) for p in self.lines[idx[0]]]
        d, sd = lo.distance_to_line(_xy(pt), base)
        return sd if d > 0 else 0.0

    def canvasMoveEvent(self, e):
        if self.mode == "adjust":
            self._adjust_move(e, self._snapped(e) if self._drag is not None else e.mapPoint())
            return
        if self.mode == "draw":
            if self._down and self._last_px is not None:
                if (e.pos() - self._last_px).manhattanLength() >= FREEHAND_PX:
                    self._add(e.mapPoint())
                    self._last_px = e.pos()
                    self._redraw()
                    return
            self._redraw_cursor(self._snapped(e))
            return
        pt = self._snapped(e)
        if self.mode == "move" and self._p1 is not None:
            dx, dy = pt.x() - self._p1.x(), pt.y() - self._p1.y()
            self._show_preview([lo.move_line(line, dx, dy) for line in self._targets_xy()])
        elif self.mode == "mirror" and self._p1 is not None and self._p1.distance(pt) > 0:
            a, b = _xy(self._p1), _xy(pt)
            self._show_preview([lo.mirror_line(line, a, b) for line in self._targets_xy()])
            self._rb_axis.setToGeometry(QgsGeometry.fromPolylineXY([self._p1, pt]), None)
        elif self.mode == "offset":
            d = self._offset_for(pt)
            if d:
                self._show_preview([lo.offset_line(line, d) for line in self._targets_xy()])
                self.hint.emit("Offset: %.3f m (%s)" % (abs(d) * self.m_per_unit,
                                                      "left" if d > 0 else "right"))

    def canvasReleaseEvent(self, e):
        if self.mode == "adjust":
            if e.button() == Qt.MouseButton.LeftButton:
                self._adjust_release(e)
            return
        if e.button() == Qt.MouseButton.LeftButton and self._down:
            self._down = False
            if len(self.cur) >= 2:
                self.linesChanged.emit()

    def canvasDoubleClickEvent(self, e):
        if e.button() == Qt.MouseButton.LeftButton and self.mode == "draw":
            self.finish_line()

    def keyPressEvent(self, e):
        k = e.key()
        if k in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            self.finish_line()
            self.finished.emit()
        elif k == Qt.Key.Key_Backspace and self._has_key_target(k):
            self.undo_point()
        elif k == Qt.Key.Key_Delete and self._has_key_target(k):
            self.delete_key()
        elif k == Qt.Key.Key_Escape:
            if self.mode == "adjust" and self._adjust_cancel_drag():
                pass
            elif self.mode != "draw" and self._p1 is not None:
                self._p1 = None
                self._rb_prev.reset(GEOM_LINE)
                self._rb_axis.reset(GEOM_LINE)
            else:
                self.cancelled.emit()
        else:
            return
        e.accept()

    def _add(self, pt):
        if self.cur and self.cur[-1].distance(pt) == 0:
            return
        self.cur.append(QgsPointXY(pt))

    def deactivate(self):
        self._down = False
        self._drag = None
        self._remove_guard()
        self._os.hide()
        super().deactivate()
