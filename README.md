# Acre Polygon Splitter 0.21.0

Toolbar "Polygon Splitter" (also Plugins menu) with ten tools (see 8 at the end for the Bhunaksha node check):

1. **Split polygon by area / parts** – icons for Parallel, Perpendicular, Horizontal, Vertical, Free angle;
   Reverse and "keep parallel" options; a live preview of YOUR polygon with numbered, coloured parts and a
   red numbering arrow; a "How this method works" diagram; unequal values (e.g. `1, 1.5, 2`) are listed
   as 1st / 2nd / 3rd with the resulting areas.
2. **Freehand ridge split** – click for bends, hold and drag for freehand, right-click ends a line, many lines
   per polygon, ends close to the boundary are extended automatically, live numbered preview, then Split.
   - **Inner polygons** (0.10): a shape that is completely inside the polygon cuts out its own part - click its first
     point again to close it (or tick *Auto-close*). The surrounding polygon keeps a hole; a loop crossing the boundary
     simply cuts the overlapping area off. Works together with ordinary ridge lines.
   - **Edit drawn lines** (0.10), all with snapping (Project > Snapping Options; the snap marker is shown):
     *Pick line* chooses the active (blue) line; *Move* = click base point then destination, or type dx / dy in metres;
     *Mirror* = click two points for the axis (snap to a boundary edge or vertex); *Offset* = move the mouse to a side,
     click to place the parallel copy, or type a distance and press Left / Right. Apply to the active line or all lines;
     *Keep original* makes a copy instead of replacing. Offsetting a closed shape grows / shrinks the inner polygon.
3. **Remove duplicate / close nodes** and 4. **Fix gaps, overlaps and mismatched nodes** – both toolbar buttons open the
   same *geometry error correction* dialog (the first starts on the "Duplicate nodes" tab, the second on "Shared
   boundaries"; all checks can be ticked in either):
   - **Detect errors** lists *every* error with type, polygon ids, size and x/y location: duplicate/close nodes, spikes,
     redundant straight-line nodes, mismatched nodes (close but not shared), missing nodes on a shared boundary,
     overlaps, gaps and **slivers** (thin gaps/overlaps, mean width up to the sliver width). Gaps/overlaps bigger than the
     automatic limit are listed too (marked "not fixed automatically"). Filter by type; sort by any column.
   - Selecting a row zooms the map to the error and highlights it (flashing marker, error area, involved polygons).
     Previous / Next buttons walk through the open errors.
   - **Fix method – Automatic** (tolerances from the settings) or **Manual** (switch any time): Preview fix / Fix this
     error; in Manual choose how (e.g. which node to keep, which polygon gets an overlap or gap), drag nodes on the map
     (shared nodes move together, snapping, live preview), or open QGIS's own vertex tool. The list re-checks after edits.
   - Map colours: errors by type, selected = yellow, proposed change = green (red x = node removed, orange line = node
     moved), corrected = green tick in the list. "Ignore this error" hides intentional cases.
   - **Preview all fixes / Fix all automatically** use the existing cleaners; the preview is exactly what is written
     (one undoable edit).
5. **Merge selected polygons** – single-click icon. Select 2+ adjacent polygons, click; they become one
   polygon (the largest keeps its attributes, the others are deleted). With fewer than 2 selected the
   click switches to the Select tool. Non-adjacent selections ask before creating a multipart feature.

6. **Match individual extents to dissolved extent** – rounding reconciliation, geometry is never changed:
   - *Analyse* measures every polygon (area as set in Project Properties > General > Ellipsoid: ellipsoidal, or planar grid area when the ellipsoid is "None"; acres / ha / m2), the dissolved extent (from the geometry, or a
     recorded value you type) and which polygons share a boundary. It shows the sum of the displayed 3-decimal extents,
     the difference to the dissolved extent and whether rounding can explain it (at most 0.0005 per polygon; a bigger
     difference means overlaps/gaps - repair the geometry first).
   - The list of **suitable polygons** shows Polygon / LPM number, original extent (4 dp, 5 when needed), displayed extent,
     proposed extent, adjustment (+/-0.001), direction and the polygons it shares a boundary with. Polygons whose 4th
     decimal is 5 or more (rounded up, when the sum is too high) or below 5 (rounded down, when too low) come first.
   - **Auto Adjust** moves the fewest polygons by 0.001, each only to the other neighbour of its true extent (round down
     instead of up or vice versa, never further unless you raise the setting), preferring polygons that share a boundary.
     **Manual**: select a row, - 0.001 / + 0.001, Undo, Reset; the remaining difference updates live.
   - **Confirm** is only enabled when the sum of adjusted extents equals the dissolved extent exactly (integer thousandths).
     It writes three fields (default `EXT_ORIG` true extent, `EXT_ADJ` adjusted extent, `EXT_DELTA` adjustment), re-reads
     them and validates the total. **Export report (CSV)** keeps an audit record.

**Fix errors – Fix geometry tab** (0.11): the topology dialog has a fourth tab, *Fix geometry*. *Detect errors* now lists
**invalid polygons** (outline crossing or touching itself, bow-ties, loops) with the location of the problem;
*Fix this error* / *Fix all automatically* repair them with QGIS "make valid" without moving the good parts of the outline.
A bow-tie becomes two parts; a single-part layer keeps the larger part (in Manual mode you can choose "keep all parts" or
"keep only the largest part"). In *Fix all*, invalid shapes are repaired first, then the other checks run on the result.
The first check starts by itself when the dialog opens.

9. **Offset points** (0.11) – mark points beside a base line (chainage + offset, the field-book method).
   1. *Click a line* on the map is already active when the window opens (or *Draw 2 points* / *Use selected*; *Flip* swaps
      start and end).
   2. Type **Along the line** (distance from the green start, measured along the line, follows bends, may be negative or longer
      than the line) and **Sideways** (distance at right angles), then **Add Left** / **Add Right**; **Enter** in the
      Sideways box adds another point on the same side.
   3. **Create points** writes a point layer (name, chainage, offset, side, in metres and links), optionally also the foot
      points on the base line. *Paste a list...* adds many points: one line each, `120 30 L`.
   - The list is editable (values, side, delete); the preview shows base line, tie lines, points and the point being typed.

The old second "Digitalization" toolbar (large input bar) was removed; its link / meter conversion is now part of the Offset points tool.

**Easier to use** (0.11): new picture icons with words under them on the toolbar, plain-language tooltips and a
*Plugins > Polygon Splitter > Quick guide* window. Tools open ready to use (base line / start point pick already
active, first error check already running) to save clicks.

All edits go through one undoable edit command per action; the layer is put in edit mode if needed but never saved
automatically. Z/M values are not preserved by tools 3-5. Tests of the QGIS-free logic: `python -m unittest acre_polygon_splitter.tests.test_errorscan acre_polygon_splitter.tests.test_node_check acre_polygon_splitter.tests.test_line_ops acre_polygon_splitter.tests.test_offsetcalc acre_polygon_splitter.tests.test_survey_calc acre_polygon_splitter.tests.test_ridge_fit` (run from the parent folder).

## Test checklist (not yet run inside QGIS)
- Split: selected polygon, equal parts and `1, 1.5, 2` in each direction; compare preview with result.
- Ridge (new): a closed shape fully inside -> 2 parts, outer one has a hole; shape crossing the boundary; Auto-close on an open line; Move/Mirror/Offset by mouse and by number with snapping, Keep original, Pick line.
- Node check (new): two neighbours with joints 0.3 m apart, a ring with nodes 0.4 m apart, a lat/long layer; Detect, Preview, Fix this one (each manual choice), Fix all, Ctrl+Z, re-Detect shows none.
- Ridge: zigzag line, two lines in one polygon, a T-junction, a line that ends 2 m short of the boundary.
- Error dialog: layer with 1 mm duplicates, a vertex on one side only, a 5 cm sliver gap, a 2 cm sliver overlap and a 3 m2 gap:
  every one is listed, selecting each zooms/highlights it, Preview shows the proposed change, Fix (auto and manual) removes it
  from the open list and shows it as corrected, Ctrl+Z undoes. Try Drag nodes, Ignore, Preview all / Fix all.
- Extents: layer of ~30 touching parcels; Analyse -> difference explained by rounding, Auto Adjust makes remaining 0.000,
  Confirm writes the 3 fields, geometry unchanged; Manual +/-0.001, Undo, Reset; layer with a real overlap shows the warning.
- Merge: two touching parcels; two parcels with a hairline gap; two distant parcels (prompt); Ctrl+Z.

8. **Bhunaksha node check (0.61 m)** (0.10) - Bhunaksha refuses shapefiles with polygon nodes closer than 0.61 m.
   - *Detect*: lists every pair of nodes below the distance (editable, default 0.61 m; measured on the ellipsoid in
     metres, so lat/long layers work too) - close nodes of one polygon, mismatched joints between neighbours and repeated
     nodes. Nodes shared exactly by neighbouring polygons are normal joints and not listed. All polygons or selected only.
   - Selecting a row zooms to the pair (red x = node A, blue square = node B, yellow ring) and previews the fix in green.
   - *Automatic*: merge onto the shared node / sharper corner (recommended), onto the first node, or move both to their
     midpoint. *Fix this one* or *Fix all automatically* (chains of closely spaced nodes are resolved over several passes);
     neighbours that share the node move with it. *Manual*: keep A, keep B, midpoint, or *Pick point* on the map (snapping).
   - Polygons that would become invalid or collapse are left unchanged and named in the message. The area change is shown
     in m2 before you apply. One undoable edit per action; the list is re-checked after every fix. *Export list (CSV)*.
   - Run it again after fixing: the layer passes when the summary says no nodes closer than the distance.
   - Only node-to-node distance is checked (not node-to-edge).
- Offset points (new): pick a bent line, chainage beyond both ends, Add Left / Add Right / Enter, paste a list, foot points, Flip.
- Fix geometry (new): a bow-tie polygon is listed as "Invalid geometry", repaired on single-part and multipart layers; Fix all repairs it before the other checks.


## 0.12.0 notes
- **Offset points:** inputs are laid out like QGIS' Advanced Digitizing panel (bold letter, field, padlock). A locked row keeps its value for the next entry (d, a, w ... ); locked x / y keep their value when you click the start point on the map.
- **Units (Offset points):** Meters (m), Gunter's links (lk = 0.201168 m), metric links (ml = 0.2 m, a different unit) and Gunter's chains (ch = 20.1168 m). Every value is shown in the other units at once.

## 0.12.1
- The **Draw by values** tool was removed.

## 0.13.0
- **Move / Mirror / Offset** (new, separate tool): works on selected features of ANY layer and geometry type (points, lines, polygons, multi-part). Move by typed east / north distances or by two snapped clicks; Mirror in an axis picked with two snapped clicks; Offset lines left / right and polygons outside / inside. Distances in meters, Gunter's links, metric links or chains; orange live preview; *Keep original* adds a copy; one undoable edit. The move / mirror / offset buttons inside Ridge split only edit the ridge lines you drew there.

## 0.14.1 - Recover from WKT
For polygon layers where records lost their polygon (NULL / empty geometry) but still hold the polygon as WKT text, `POLYGON((x y, x y, ...))`, in an attribute field.
- Lists every record without a polygon with all its attributes; **Open attribute table** shows the layer's own attribute table filtered to those records.
- The WKT field is found automatically (the field whose text starts with POLYGON / MULTIPOLYGON); the WKT CRS defaults to the layer CRS and can be changed (e.g. EPSG:4326).
- All polygons are rebuilt at once. The polygon is written onto the **existing feature id** with changeGeometry(): attributes are never touched and **no feature is created**; afterwards the tool confirms the attributes are unchanged.
- Checks (green ✔ / orange ⚠ / red ✖): WKT readable and a polygon, valid geometry (optional repair with makeValid), **duplicate** polygon (blocked), **overlaps** (warning), area vs the recorded **extent** field (warning above 5 %), duplicate key (LPM / Survey number) warning.
- Confirmation before restoring; one edit with **Undo last recovery** (or Ctrl+Z); **Save layer edits** after a second confirmation.

## 0.16.0 - Chainage & offset of a point
Inverse of *Offset points*: you give the reference line and its starting point, then click points on the map (snapping honoured).
- **Line distance:** distance along the line (bends followed) from the starting point to the perpendicular foot of the point.
- **Offset:** perpendicular distance from the point to the line, with the side (left / right of the direction from the start).
- Before the start the line distance is negative and beyond the end it is larger than the line length (the first / last segment is extended); a note says so. At the outside of a bend the foot is the bend vertex.
- The line runs away from the starting point (the nearer end is used as the origin; **Other direction** reverses it). Values in meters, Gunter's links, metric links or chains; copy the table, or create a points layer with chainage / offset attributes.
- Uses the same metric frame as *Offset points*, so a point made there is measured back with the same values.

## 0.16.1
- The licence option was removed (it will be added later).


## 0.16.2
- **Ridge split window is compact:** the window used to be so tall that it covered the lower part of the map. Now the draw buttons sit in one row, *Edit lines*, *Options* and *Preview* are tabs, the long how-to (with its picture) is behind the **?** button, and the window opens in the top-right corner of QGIS (resizable). The result text stays visible under the tabs and the numbered parts are still drawn on the map.


## 0.17.0 - easier to use

### Ridge split
- **Backspace = back one point.** QGIS binds Backspace / Delete to "delete selected features" and handles that shortcut *before* a map tool sees the key, so Backspace used to delete the polygon. While the ridge window is open the two keys are now taken over by the tool: **Backspace** goes back one point (it also reopens a finished line or closed shape and removes its last point), **Delete** removes the last line. Typing in a box (e.g. a distance) is never affected, and the keys work normally again as soon as the ridge window is closed.
- **Adjust points** (new button): blue squares mark every point of the ridge lines. Drag one to move it (snapping works), click on a line to add a point, right-click a point to remove it, **Backspace** undoes the last adjustment, **Esc** cancels a drag.
- **Live areas** ("dynamic extent"): the *Parts and areas* table under the tabs (part, area, % of the polygon, total) and a label on every part of the map (e.g. `2: 0.5123 ac`) update about 25 times a second while you drag. Show them in acres, hectares, m² or ft².
- **Exact area**: click a ridge point (it turns yellow), choose the part, type the area, press **Fit this point**. A bend slides sideways, an end point slides along the polygon boundary (the cut swings like a door); the smallest move that reaches the area is used. If the area cannot be reached with that point you are told the closest value and which to try next.
- The adjustment happens *before* the split (the Split button is right below the areas); after **Split along the line** Ctrl+Z undoes the whole split as before.

### Merge
- After you click **Merge** a window asks **which polygon's attributes to keep**: a list of the selected polygons (area + first attributes; the largest is pre-selected). Clicking a row highlights that polygon on the map.
- **Advanced**: tick the box to take single fields from other polygons (e.g. the LPM number from polygon A, the owner from polygon B). Primary-key fields are never touched.
- A selection that is not all adjacent shows its warning inside this window.

### Chainage & Offset (one window)
- The old *Chainage & offset* and *Offset points* tools had different layouts. They are now **one** window: Step 1 line, Step 2 where the chainage starts (+ unit), Step 3 either tab **A. Measure** (click a point) or **B. Place** (type chainage and offset, Left / Right, Add point). Both fill the same list, which can be copied for Excel or saved as points (attribute `kind` = measured / placed / foot).

### Whole plug-in
- Toolbar grouped in three blocks (cut & join / check & clean / survey & recovery) with a **Help** button; every tooltip says what to select first.
- Common look for all tool windows (button size, one green main button), blue "1 - 2 - 3" step strips (can be hidden with the X; *Quick guide* brings them back), plain wording.


### 0.17.1
- **Split – remaining part is automatic.** With Unequal parts, type every part except the last; the leftover area (or length) becomes the last part and a green line shows it ("Part 4 = the remaining area: 1.2345 acres"). Works for Acres, Hectares, m², ft² and the new **Percentage of whole (%)**. In Ratio mode every part still needs a number (a ratio has no "rest"); the window says so. The Split button is greyed out while the values are invalid or exceed the polygon.
- **Snapping bar** in Move / Mirror / Offset, Chainage & Offset and Ridge split: says whether QGIS snapping is on and switches it on (vertices + edges, all layers) with one click. All click-tools (2-point move, mirror axis, base line, ridge points, start point, measured points) use the project's snapping; the feature picker deliberately does not snap.
- **Live preview for Move and Mirror**: between the first and the second click the orange result follows the mouse; Esc / right-click restores the previous values.
- Mirroring a polygon keeps its ring direction.

## 0.18.0 - Import WKT (Excel / CSV)
New toolbar button **Import WKT (Excel/CSV)**: builds a NEW polygon layer from a WKT column in an .xlsx / .csv file (no layer needed first). Choose sheet, WKT column (auto-guessed) and the CRS of the coordinates; optional X/Y swap and automatic repair. **Read & check** marks every row good / repaired / skipped with the reason; other columns become typed attributes (leading-zero IDs stay text). Result is a temporary layer, with a "Save as GeoPackage" button. Old .xls must be saved as .xlsx first. Not yet run inside real QGIS.

## 0.18.2 - Match extents adjusts the polygons too
After the extents are matched, **Confirm** also reshapes the polygons: a corner is inserted in the middle of a shared side (longest side first, at least 1.5 m) and pushed sideways in BOTH neighbours, so one polygon gains the area the other loses. Every polygon then really measures its adjusted 3-decimal extent, the dissolved area is unchanged and nothing opens up between neighbours. Everything is checked (valid shapes, displayed extents, total outline, no overlap) before the layer is touched; if a check fails, nothing is moved and you may write only the table values. Switch the option off in Settings to keep the old table-only behaviour. Not yet run inside real QGIS.

## 0.19.0 - Digitize toolbar, snapping everywhere, compact windows
* **Digitize** (second toolbar): Line (several legs, length + direction), Circle (polygon or line), Shape (rectangle, square, regular polygon), Triangle (base line by typing or by clicking A and B; distances from A and from B; top / bottom side; the window says when the two sides cannot meet). Units: meters, Gunter's links (0.201168 m), metric links (0.2 m). Output to a new temporary layer or an existing layer (one undoable edit).
* **Snapping:** clicking a reference line / feature now hooks onto the snapped one and shows the snap marker; the snapping bar offers *corners + edges / corners only / edges only*.
* **Compact windows:** every tool window opens medium / small (never larger than 60 % x 80 % of the screen); you can still drag them bigger. Not yet run inside real QGIS.

## 0.20.0 - AutoCAD-style drawing
* **Digitize Point** (new): click points with snapping, or type X, Y in any CRS, paste a list.
* **Line / Circle / Shape / Triangle**: choose a method and click on the map with a live preview; the object is made on the last click. Methods: line by clicks; circle by centre+point, 2 points, 3 points; rectangle, rotated rectangle, regular polygon; triangle by 3 corners or base A-B + typed sides. Typed values still work.
* **Snapping** (AutoCAD-like, own engine, toolbar in every drawing window): endpoint, midpoint, intersection, nearest, perpendicular, centre; **Ortho** locks 0/90 degrees.
* **Chainage & Offset**: pick the base point or line, then any point or corner - distance along the line and offset shown live.
* **Ridge split**: no polygon selection needed; polygons crossed by the line are cut.

## 0.19.1 - remembered units, toolbar follows the active layer
* The length unit (meters / Gunter's links / metric links), the area units of Split, Ridge split and Match extents are saved when you change them and used again next time (a QGIS setting, kept across sessions).
* Toolbar buttons that do not apply to the active layer are greyed out; the tooltip says what to select. Polygon layer: polygon tools, Move / Mirror / Offset, Digitize Circle / Shape / Triangle. Line layer: Move / Mirror / Offset, Chainage & Offset, Digitize Line / Circle / Triangle. Point layer: Move / Mirror / Offset, Chainage & Offset. No layer (or a raster): Chainage & Offset, all Digitize tools, Import WKT, Attribute labels, Attribute search and the Bhoomi Mitra logo (quick guide).


## 0.21.0 - Print setup (land parcel sheet)

Toolbar button **Print setup** makes the Bhunaksha-style sheet from the polygon layer, as a normal QGIS print layout
(opens in the layout designer, so everything stays editable) and optionally a PDF.

1. Choose the polygon layer and the **LPM field**, type the LPM numbers: `123`, `123, 124`, `130-133` or mix them.
   **Use selected polygons** fills the box from the map selection. The window says which numbers are not in the layer.
2. Type the **district, mandal, village code and village name**. They are drop-downs you can type in; every value you
   used is listed next time. Optional: surveyor name, logo picture, unique-ID field (or type it for a single LPM), note.
3. **Create layout** (or **Create + export PDF**).

All chosen LPMs go on **one** layout: one map with every parcel (node numbers in red, side lengths along the sides,
neighbour LPM numbers outside, blue neighbour lines) and, under it, one node table per LPM (SNo, latitude, longitude,
Easting-X, Northing-Y, distance, side LPNo). When the tables are long they continue on extra pages with the header row
repeated. Tick *Separate layout for each LPM* for one sheet per parcel.

* Node 1 is the north-most corner and the numbering runs clockwise (as on the Bhunaksha sheet); *As stored in the layer*
  keeps the layer's own order.
* Easting / Northing use the WGS 84 UTM zone of the polygon (zone 44N in the sample) or any projected CRS you pick;
  the sheet prints *Datum* and *Projection* accordingly. Latitude / longitude are WGS 84.
* Side LPNo is the neighbouring polygon that shares the side (found in the same layer, using the same LPM field);
  a side with no neighbour shows *Side Village* (the text can be changed).
* Area is printed as acres.cents and hectares.ares (10400 m2 = 2.57 and 1.04). It is calculated from the polygon, or
  taken from a field (acres, hectares or m2) such as `EXT_ADJ`. With several LPMs the header shows the total and every
  table has its own caption with the area.
* Scale is chosen automatically (first standard scale at which everything fits) or typed (1:N).
* The QR code is made inside the plugin (unique ID, village code-LPM, or your own text).
* Telugu or English labels; for Telugu pick a font that has Telugu letters (Gautami, Noto Sans Telugu, Nirmala UI).


## 0.27.0
- Bigger toolbar icons; Bhoomi Mitra logo on the toolbar, Plugin Manager and every tool window.
- Chainage: START/END points + Give distances are the defaults; all choices are real buttons.
- Super explode: break lines at every vertex and every joint (same or other layers).
- Snapping: circle / arc vertices are not End points or crossings.

## 0.28.0
- One look for the whole plugin: Bhoomi Mitra header on top of every tool window, logo colours, all options drawn as buttons.
