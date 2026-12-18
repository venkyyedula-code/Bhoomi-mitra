# -*- coding: utf-8 -*-
"""Read an Excel (.xlsx) or text (.csv / .txt / .tsv) table that holds WKT polygons - pure Python, no QGIS.

    names = sheet_names(path)                      # [] for text files
    rows  = read_table(path, sheet)                # list of rows, each a list of str / int / float / None
    headers, data = split_header(rows, True)       # unique column names + the remaining rows
    col   = guess_wkt_column(headers, data)        # index of the column that looks like WKT, or -1
    types = infer_types(data, skip={col})          # {column index: "integer" | "double" | "string"}
"""
import logging
import csv
import io
import os
import re
import sys
import html
import zipfile


def _safe_xml_bytes(data):
    head = data[:4096].upper()
    if b"<!DOCTYPE" in head or b"<!ENTITY" in head:
        raise TableError("Unsafe XML content is not supported.")
    return data


_TAG_RE = re.compile(r"<!\[CDATA\[(.*?)\]\]>|<!--.*?-->|<\?.*?\?>|<([^>]+)>|([^<]+)", re.S)
_ATTR_RE = re.compile(r"""([A-Za-z_][\w:.-]*)\s*=\s*(?:"([^"]*)"|'([^']*)')""")


class _XmlEl:
    __slots__ = ("tag", "attrib", "text", "children")

    def __init__(self, tag, attrib=None):
        self.tag = tag
        self.attrib = attrib or {}
        self.text = ""
        self.children = []

    def get(self, key, default=None):
        return self.attrib.get(key, default)

    def __iter__(self):
        return iter(self.children)

    def clear(self):
        self.children.clear()
        self.attrib.clear()
        self.text = ""

    def iter(self):
        yield self
        for ch in list(self.children):
            yield from ch.iter()


class _MiniET:
    @staticmethod
    def fromstring(data):
        text = data.decode("utf-8", errors="replace") if isinstance(data, (bytes, bytearray)) else data
        root = _XmlEl("__root__")
        stack = [root]
        for m in _TAG_RE.finditer(text):
            cdata, tag_body, plain = m.group(1), m.group(2), m.group(3)
            if cdata is not None:
                stack[-1].text += cdata
            elif plain is not None:
                stack[-1].text += html.unescape(plain)
            elif tag_body is not None:
                body = tag_body.strip()
                if not body or body.startswith("!"):
                    continue
                if body.startswith("/"):
                    if len(stack) > 1:
                        stack.pop()
                    continue
                self_close = body.endswith("/")
                if self_close:
                    body = body[:-1].rstrip()
                parts = body.split(None, 1)
                tag_name = parts[0]
                attrib = {}
                if len(parts) > 1:
                    for am in _ATTR_RE.finditer(parts[1]):
                        val = am.group(2) if am.group(2) is not None else am.group(3)
                        attrib[am.group(1)] = html.unescape(val)
                el = _XmlEl(tag_name, attrib)
                stack[-1].children.append(el)
                if not self_close:
                    stack.append(el)
        return root.children[0] if root.children else root

    @classmethod
    def iterparse(cls, stream, events=("end",)):
        data = stream.read() if hasattr(stream, "read") else stream
        root = cls.fromstring(data)
        for ch in list(root.iter()):
            yield ("end", ch)


ET = _MiniET

WKT_START = re.compile(r"^\s*(SRID=\d+;)?\s*(MULTI)?(POLYGON|CURVEPOLYGON|MULTISURFACE|GEOMETRYCOLLECTION|POLYHEDRAL)",
                       re.I)
_INT = re.compile(r"^-?(0|[1-9]\d{0,17})$")
_NUM = re.compile(r"^-?(0|[1-9]\d*)(\.\d+)?([eE][-+]?\d+)?$")


class TableError(Exception):
    pass


def _local(tag):
    return tag.rsplit("}", 1)[-1].rsplit(":", 1)[-1]


# ----------------------------------------------------------------------------------------------
# xlsx
# ----------------------------------------------------------------------------------------------
def _col_index(ref):
    letters = re.match(r"[A-Za-z]+", ref).group(0).upper()
    n = 0
    for ch in letters:
        n = n * 26 + (ord(ch) - 64)
    return n - 1


def _xlsx_sheets(z):
    """[(sheet name, path inside the zip)] in workbook order."""
    wb = ET.fromstring(_safe_xml_bytes(z.read("xl/workbook.xml")))
    rels = {}
    if "xl/_rels/workbook.xml.rels" in z.namelist():
        for r in ET.fromstring(_safe_xml_bytes(z.read("xl/_rels/workbook.xml.rels"))):
            rels[r.get("Id")] = r.get("Target")
    out = []
    for el in wb.iter():
        if _local(el.tag) == "sheet":
            rid = None
            for k, v in el.attrib.items():
                if _local(k) == "id":
                    rid = v
            target = rels.get(rid, "")
            target = target.lstrip("/")
            if not target.startswith("xl/"):
                target = "xl/" + target
            out.append((el.get("name"), target))
    return out


def _shared_strings(z):
    if "xl/sharedStrings.xml" not in z.namelist():
        return []
    out = []
    for si in ET.fromstring(_safe_xml_bytes(z.read("xl/sharedStrings.xml"))):
        out.append("".join(t.text or "" for t in si.iter() if _local(t.tag) == "t"))
    return out


def _number(text):
    if _INT.match(text):
        return int(text)
    try:
        return float(text)
    except ValueError:
        return text


def _read_xlsx(path, sheet):
    try:
        z = zipfile.ZipFile(path)
    except (zipfile.BadZipFile, OSError) as e:
        raise TableError("This is not a valid .xlsx file (%s). Old .xls files must be saved as .xlsx or CSV first." % e)
    with z:
        sheets = _xlsx_sheets(z)
        if not sheets:
            raise TableError("The workbook has no sheets.")
        target = None
        for name, p in sheets:
            if sheet is None or name == sheet:
                target = p
                break
        if target is None or target not in z.namelist():
            raise TableError("Sheet '%s' not found." % sheet)
        shared = _shared_strings(z)
        rows = {}
        for _ev, row in ET.iterparse(io.BytesIO(_safe_xml_bytes(z.read(target))), events=("end",)):
            if _local(row.tag) != "row":
                continue
            r = int(row.get("r", len(rows) + 1)) - 1
            cells = {}
            for c in row:
                if _local(c.tag) != "c":
                    continue
                t = c.get("t")
                v = None
                if t == "inlineStr":
                    v = "".join(x.text or "" for x in c.iter() if _local(x.tag) == "t")
                else:
                    ve = next((x for x in c if _local(x.tag) == "v"), None)
                    if ve is not None and ve.text is not None:
                        if t == "s":
                            v = shared[int(ve.text)]
                        elif t in ("str", "e"):
                            v = ve.text
                        elif t == "b":
                            v = "TRUE" if ve.text == "1" else "FALSE"
                        else:
                            v = _number(ve.text)
                if v is not None and v != "":
                    cells[_col_index(c.get("r", "A1"))] = v
            rows[r] = cells
            row.clear()
    if not rows:
        return []
    width = max((max(c) + 1 for c in rows.values() if c), default=0)
    out = []
    for r in range(max(rows) + 1):
        c = rows.get(r, {})
        out.append([c.get(i) for i in range(width)])
    return out


# ----------------------------------------------------------------------------------------------
# text files
# ----------------------------------------------------------------------------------------------
def _read_text(path):
    with open(path, "rb") as fh:
        raw = fh.read()
    for enc in ("utf-8-sig", "cp1252", "latin-1"):
        try:
            text = raw.decode(enc)
            break
        except UnicodeDecodeError as _exc:
            logging.getLogger(__name__).debug("%s", _exc)
            continue
    csv.field_size_limit(min(sys.maxsize, 2 ** 31 - 1))
    sample = text[:20000]
    first = sample.split("\n", 1)[0]
    delim = max((",", ";", "\t", "|"), key=lambda d: first.count(d))
    if first.count(delim) == 0:
        delim = ","
    rows = []
    for rec in csv.reader(io.StringIO(text, newline=""), delimiter=delim):
        if any(x.strip() for x in rec):
            rows.append([x if x != "" else None for x in rec])
    width = max((len(r) for r in rows), default=0)
    return [r + [None] * (width - len(r)) for r in rows]


# ----------------------------------------------------------------------------------------------
def sheet_names(path):
    if os.path.splitext(path)[1].lower() in (".xlsx", ".xlsm"):
        try:
            with zipfile.ZipFile(path) as z:
                return [n for n, _p in _xlsx_sheets(z)]
        except Exception as e:
            raise TableError("Cannot open the workbook: %s" % e)
    return []


def read_table(path, sheet=None):
    ext = os.path.splitext(path)[1].lower()
    if ext in (".xlsx", ".xlsm"):
        return _read_xlsx(path, sheet)
    if ext in (".csv", ".txt", ".tsv"):
        return _read_text(path)
    if ext == ".xls":
        raise TableError("Old .xls files cannot be read. In Excel use File › Save As › "
                         "Excel Workbook (.xlsx) or CSV UTF-8, then choose that file.")
    raise TableError("Unsupported file type '%s'. Use .xlsx or .csv." % ext)


def split_header(rows, has_header):
    """(unique column names, data rows).  Blank / repeated names are made unique."""
    if not rows:
        return [], []
    width = max(len(r) for r in rows)
    if has_header:
        raw = [("" if v is None else str(v).strip()) for v in rows[0]] + [""] * (width - len(rows[0]))
        data = rows[1:]
    else:
        raw = [""] * width
        data = rows
    names, seen = [], {}
    for i, n in enumerate(raw):
        n = n or ("Column_%d" % (i + 1))
        key = n.lower()
        if key in seen:
            seen[key] += 1
            n = "%s_%d" % (n, seen[key])
        else:
            seen[key] = 1
        names.append(n)
    return names, [list(r) + [None] * (width - len(r)) for r in data]


def guess_wkt_column(headers, data):
    """Column holding WKT: by values (POLYGON(...)) first, then by a header such as 'wkt' / 'geom'."""
    best, best_n = -1, 0
    for c in range(len(headers)):
        n = sum(1 for r in data[:200] if c < len(r) and isinstance(r[c], str) and WKT_START.match(r[c]))
        if n > best_n:
            best, best_n = c, n
    if best >= 0:
        return best
    for c, h in enumerate(headers):
        if re.search(r"wkt|geom|shape|polygon", h, re.I):
            return c
    return -1


def infer_types(data, skip=()):
    """{column: 'integer' | 'double' | 'string'}.  Text such as 007 or 12/3 stays text (identifiers)."""
    types = {}
    width = max((len(r) for r in data), default=0)
    for c in range(width):
        if c in skip:
            continue
        vals = [r[c] for r in data if c < len(r) and r[c] is not None and r[c] != ""]
        kind = "string"
        if vals:
            if all(isinstance(v, int) and not isinstance(v, bool) or (isinstance(v, str) and _INT.match(v.strip()))
                   for v in vals):
                kind = "integer"
            elif all(isinstance(v, (int, float)) and not isinstance(v, bool)
                     or (isinstance(v, str) and _NUM.match(v.strip())) for v in vals):
                kind = "double"
        types[c] = kind
    return types


def to_typed(value, kind):
    """Convert one cell for its column type; None for an empty cell."""
    if value is None or value == "":
        return None
    try:
        if kind == "integer":
            return int(value) if not isinstance(value, float) else int(round(value))
        if kind == "double":
            return float(value)
    except (TypeError, ValueError):
        return None
    if isinstance(value, float) and value == int(value) and abs(value) < 1e15:
        return str(int(value))             # Excel stores 12 as 12.0: keep identifiers tidy
    return str(value)
