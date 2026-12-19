# -*- coding: utf-8 -*-
"""Quick guide: what every button does, in plain words."""
from qgis.PyQt.QtWidgets import QDialog, QHBoxLayout, QPushButton, QTextBrowser, QVBoxLayout

from .ui_kit import show_steps_again, fit_dialog

TITLE = "Bhoomi Mitra – Quick Guide"

# (icon file, button name, what it does, how to use it in a few clicks)
GUIDE = [
    ("icon.svg", "Split", "Cut a polygon into equal or unequal parts (for example 3 equal plots).",
     "Select the polygon ▸ click <b>Split</b> ▸ choose the direction icon ▸ equal parts, <i>or</i> unequal parts: type the size of every part "
     "<b>except the last</b> (e.g. <b>1, 1.5, 2</b> acres) – the <b>remaining area becomes the last part automatically</b> and is shown on screen "
     "(also works with % of the whole) ▸ <b>Split polygon</b>. "
     "<b>Resurvey (3rd way):</b> type the OLD extent of every pattadar (e.g. <b>0.25, 0.25, 0.25, 0.25</b>) – the polygon's present extent "
     "(0.95 or 1.05 ac) is shared in proportion, and a table shows old ▸ new ▸ change for every part. "
     "If you also type the old total of the survey number, any extent nobody listed becomes a last part."),
    ("icon_ridge.svg", "Ridge split", "Cut a polygon along a line you draw yourself (straight or curved).",
     "Click <b>Ridge split</b> (no need to select a polygon – every polygon your line crosses is cut) ▸ click the points of the cut line on the map (<b>Backspace</b> goes back "
     "one point), right-click to finish ▸ press <b>Adjust points</b> and drag the points – the areas change live "
     "(or type the area you want and press <b>Fit this point</b>) ▸ <b>Split along the line</b>. "
     "You do not have to click exactly on the boundary: a line end that stops short of it is joined, and one that "
     "pokes a little into a neighbour leaves that neighbour alone (see <i>Line-end tolerance</i>)."),
    ("icon_attr_input.svg", "Attribute input", "Give LPM / survey numbers to many polygons without reopening anything.",
     "Click <b>Attribute input</b> (Ctrl+Alt+A) <b>once</b> – a panel opens on the right and stays until you close it ▸ "
     "<b>click a polygon</b> on the map, its attributes appear ▸ type (the cursor is already in the LPM box) ▸ "
     "<b>Enter</b> saves ▸ click the next polygon: it is saved automatically and the panel switches at once. "
     "<b>Next ▶</b> jumps to the next polygon that is still empty."),
    ("icon_lpm.svg", "LPM numbering", "Number the polygons automatically, by clicking, or survey number by survey number.",
     "Click <b>LPM numbering</b> ▸ choose the <b>LPM field</b> (or <i>New field LPM_NO</i>) and the <b>start number</b> ▸ "
     "<b>1 Auto</b>: numbers start at the <b>north-west (top-left)</b> polygon and go on to the <b>south-east</b> "
     "(row by row, column by column or diagonal) – <b>Preview</b>, then <b>Apply</b>. "
     "<b>2 Manual</b>: <b>Start clicking</b>, click polygon 1, polygon 2 … (Backspace takes the last one back). "
     "<b>3 Follow a table</b>: choose the survey / chalta field – the 1st survey's polygons get 1-4, the 2nd survey's 5-… "
     "in natural order or in the order of another table or layer. "
     "Already numbered some (say 1-52)? Choose <b>Only polygons without a number</b> + <b>Continue after the last number</b>: "
     "the next polygon gets <b>53</b>, in all three ways. "
     "Tick <b>Colour the polygons</b> to fill numbered and empty polygons with two colours you choose. "
     "Numbers <b>never repeat and never skip</b>. <b>Undo / Redo</b> are in the window (and Ctrl+Z); "
     "<b>Check numbers</b> and <b>Close gaps</b> repair an existing numbering. Save the layer edits at the end."),
    ("icon_labels.svg", "Attribute labels", "Coloured multi-line labels from the attributes (NULL lines skipped).",
     "Click <b>Attribute labels</b> (Ctrl+Alt+L) ▸ tick the attributes – with <b>Live</b> on the labels appear on the map at "
     "once, no Apply needed. With two or more labelled layers keep <i>Keep all visible</i> so every layer's labels show at every zoom."),
    ("icon_search.svg", "Attribute search", "Find any value in any layer and attribute, and zoom to it.",
     "Click <b>Attribute search</b> (Ctrl+Alt+F) ▸ just type (several words, any order; 12/3 = 12-3) – all layers and all "
     "attributes are searched ▸ <b>Enter</b> zooms and flashes the first match, <b>↑ ↓</b> browse the others."),
    ("icon_dig_point.svg", "Digitize – Point", "Add points by clicking or by typing coordinates.",
     "<b>Point</b> ▸ click on the map (snapping on) <i>or</i> choose <i>Type coordinates</i>, pick the CRS, enter X and Y and "
     "<b>Add point</b> (or <b>Paste a list</b>) ▸ <b>Create</b>."),
    ("icon_dig_line.svg", "Digitize – Line", "Click the first point, TYPE the distance on the map (a circle of that radius shows), move the mouse for the direction and click. Or type: distance angle.",
     "<b>Line</b> ▸ click the points (snapping and <b>Ortho</b> help) ▸ <b>right-click</b> or <b>Enter</b> finishes, "
     "<b>Backspace</b> goes back a point. Or choose <i>Type length and direction</i>. Units: meters, Gunter's links, metric links."),
    ("icon_dig_circle.svg", "Digitize – Circle", "Click the centre, then TYPE the radius on the map and press Enter. (2 points / 3 points also possible.)",
     "<b>Circle</b> ▸ choose the method ▸ click the points – the circle is made on the last click ▸ polygon or line."),
    ("icon_dig_shape.svg", "Digitize – Shape", "Rectangle, rotated rectangle, regular polygon or typed sides.",
     "<b>Shape</b> ▸ choose the method ▸ click the corners (live preview) – the shape is made on the last click."),
    ("icon_dig_triangle.svg", "Digitize – Triangle", "Click A and B (or three corners). Type the distance from A, then from B: the triangle shows on both sides, click the side you want.",
     "<b>Triangle</b> ▸ click the 3 corners, <i>or</i> click A and B and type the distance from A and from B, choose top/bottom. "
     "A red message appears if the two sides cannot meet."),
    ("icon_import.svg", "Import WKT (Excel/CSV)", "Make a new polygon layer from WKT text in an Excel or CSV file - no polygon layer needed.",
     "Click <b>Import WKT</b> ▸ <b>Browse</b> and choose the .xlsx / .csv ▸ check the <b>WKT column</b> and pick the <b>CRS</b> of the coordinates ▸ "
     "<b>Read &amp; check</b> (✔ good, ⚠ repaired, ✖ skipped) ▸ <b>Create polygon layer</b>. The other columns become attributes."),
    ("icon_nodes.svg", "Clean nodes", "Remove duplicate or extra corner points of a polygon.",
     "Click <b>Clean nodes</b> ▸ the errors are listed at once ▸ <b>Fix all automatically</b>."),
    ("icon_nodecheck.svg", "Node check", "Find corner points closer than 0.61 m (Bhunaksha does not accept them).",
     "Click <b>Node check</b> ▸ <b>Detect nodes</b> ▸ <b>Fix all automatically</b> (or fix one by one)."),
    ("icon_topology.svg", "Fix errors", "Fix gaps, overlaps, shared-edge mismatches and broken (invalid) shapes "
     "between neighbouring polygons.",
     "Click <b>Fix errors</b> ▸ the errors are listed at once ▸ <b>Fix all automatically</b>. "
     "The tab <i>Fix geometry</i> repairs polygons whose outline crosses itself."),
    ("icon_extent.svg", "Match extents", "Make the rounded (3-decimal) areas add up exactly to the total.",
     "Click <b>Match extents</b> ▸ <b>Analyse</b> ▸ <b>Auto Adjust</b> ▸ <b>Confirm and write to layer</b>. "
     "Keep <b>Also adjust the polygons</b> ticked: only the polygons that need it are reshaped, through their shared "
     "boundaries (missing corners are added where neighbours do not share one)."),
    ("icon_merge.svg", "Merge", "Join the selected neighbouring polygons into one.",
     "Select two or more polygons ▸ click <b>Merge</b> ▸ <b>choose which polygon's attributes to keep</b> "
     "(the largest is pre-selected; you can also take single fields from another polygon) ▸ <b>Merge</b>."),
    ("icon_recover.svg", "Recover from WKT", "Rebuild polygons that went missing but whose WKT text is still in the attribute table.",
     "Click <b>Recover from WKT</b> ▸ the records without a polygon are listed ▸ check the <b>WKT field</b> (found automatically) "
     "▸ read the ✔ / ⚠ / ✖ marks ▸ <b>Restore polygons</b> (confirmation, then undo or save). The polygon goes onto the same "
     "record – attributes stay untouched."),
    ("icon_print.svg", "Print setup", "Make the land parcel sheet (like the Bhunaksha PDF) for one or many LPMs.",
     "Click <b>Print setup</b> ▸ choose the polygon layer and the <b>LPM field</b> ▸ type the LPM numbers (<b>123, 124, 130-133</b>) "
     "or press <b>Use selected polygons</b> ▸ type district, mandal, village code and name (the drop-downs remember what you typed) ▸ "
     "<b>Create layout</b>. All chosen LPMs go on <b>one</b> sheet: one map and one node table each (extra pages when the tables are long). "
     "Tick <i>Separate layout for each LPM</i> for one sheet per parcel. The layout opens in the designer, ready to edit or export."),
    ("icon_transform.svg", "Move / Mirror / Offset", "Move, mirror or offset (parallel copy) selected points, lines or polygons of any layer.",
     "Select the features (or <b>Pick on map</b>) ▸ click <b>Move / Mirror / Offset</b> ▸ choose the tab and type a distance "
     "(meters, Gunter's links, metric links, chains) or click two points with snapping ▸ check the orange preview ▸ press the green button. "
     "Tick <b>Keep original</b> to make a copy. Press <b>Turn snapping on</b> in the window (or use Project ▸ Snapping Options) so clicks hook onto corners and edges; "
     "the preview follows the mouse while you click the second point."),
    ("icon_chainage.svg", "Chainage & Offset", "Chainage = distance along a line, offset = distance sideways from it. "
     "One window for both directions.",
     "<b>1.</b> Click the line (or draw 2 points) ▸ <b>2.</b> say where the chainage starts ▸ <b>3.</b> tab <b>A</b>: click a point "
     "on the map and read its chainage and offset – or tab <b>B</b>: type chainage and offset, choose Left / Right, "
     "<b>Add point</b> ▸ <b>4.</b> <b>Create points</b> (or copy the list to Excel). Meters, Gunter's links, metric links or chains."),
]


class HelpDialog(QDialog):
    def __init__(self, icon_dir, parent=None):
        super().__init__(parent)
        self.setWindowTitle(TITLE)
        fit_dialog(self, 560, 500)
        rows = []
        for icon, name, what, how in GUIDE:
            rows.append(
                "<tr><td width='56' valign='top'><img src='file:///%s/%s' width='44' height='44'></td>"
                "<td valign='top'><b style='font-size:13px'>%s</b><br>%s<br><span style='color:#2e7d32'>%s</span>"
                "<br></td></tr>" % (icon_dir.replace("\\", "/").lstrip("/"), icon, name, what, how))
        brand = (
            "<div style='background:#1b5e20;color:white;padding:10px 12px;border-radius:6px;margin-bottom:8px;'>"
            "<table><tr><td width='56'><img src='file:///%s/icon_bhoomi_mitra.png' width='56' height='56'></td>"
            "<td valign='middle'><b style='font-size:15px;color:#ffd54f;'>Bhoomi Mitra (భూమి మిత్ర)</b><br>"
            "<span style='font-size:11px;color:#e8f5e9;'>SURVEY | REVENUE &bull; QGIS Resurvey &amp; Bhunaksha Suite"
            "<br>Developed by Y. Venkateswara Reddy</span></td></tr></table></div>"
        ) % icon_dir.replace("\\", "/").lstrip("/")
        html = (brand + "<h3>What do the buttons do?</h3><p>Every tool opens with the next step already waiting: "
                "just follow the numbered hints at the top of each window. <b>Ctrl+Z</b> undoes any change; "
                "nothing is saved until you save the layer.</p><table cellspacing='8'>%s</table>" % "".join(rows))
        v = QVBoxLayout(self)
        tb = QTextBrowser()
        tb.setHtml(html)
        v.addWidget(tb)
        h = QHBoxLayout()
        again = QPushButton("Show the blue step strips again")
        again.setToolTip("Every tool window can show a short blue '1 - 2 - 3' strip; use this after hiding them with the X")
        again.setAutoDefault(False)
        again.clicked.connect(lambda *_: show_steps_again())
        h.addWidget(again)
        h.addStretch()
        b = QPushButton("Close")
        b.setAutoDefault(False)
        b.clicked.connect(self.close)
        h.addWidget(b)
        v.addLayout(h)
