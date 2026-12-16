# -*- coding: utf-8 -*-
"""Pure-Python helpers for Advanced Multi-Attribute Labels & Attribute Search.

No QGIS imports required so all expression generation, NULL-skipping, preview HTML,
and search/suggestion matching can be unit-tested standalone.
"""
import logging
import re
import unicodedata
from html import escape as _esc


def _qident(name):
    """Quote a QGIS field identifier safely."""
    return '"%s"' % str(name).replace('"', '""')


def _qstr(val):
    """Quote a string literal for QGIS expressions."""
    return "'%s'" % str(val).replace("'", "''")


def non_empty_expr(field_name):
    """QGIS expression that is True when `field_name` is not NULL and not blank."""
    f = _qident(field_name)
    return "(%s IS NOT NULL AND trim(to_string(%s)) != '')" % (f, f)


def single_line_expr(item):
    """QGIS expression for one attribute line: `prefix || to_string("field") || suffix`."""
    f = _qident(item["field"])
    core = "trim(to_string(%s))" % f
    parts = []
    if item.get("use_prefix", True) and item.get("prefix"):
        parts.append(_qstr(item["prefix"]))
    parts.append(core)
    if item.get("use_suffix", True) and item.get("suffix"):
        parts.append(_qstr(item["suffix"]))
    return " || ".join(parts)


def packed_y_offset_expr(items, index, line_step_mm=4.2):
    """QGIS expression for vertical offset (mm) of rule `index` so NULL/empty lines leave ZERO gap.

    In QGIS PAL, positive Y offset moves the label UP (or down depending on version), so we use
    negative-to-positive top-to-bottom: top line is `-((N-1)/2)*step` or `+((N-1)/2 - rank)*step`.
    Using `(rank - (total - 1) / 2.0) * (-step)` places rank 0 at the top (`+`) and last rank at bottom (`-`).
    """
    enabled = [it for it in items if it.get("enabled", True)]
    if not enabled:
        return "0"
    flags = ["(CASE WHEN %s THEN 1 ELSE 0 END)" % non_empty_expr(it["field"]) for it in enabled]
    total_expr = " + ".join(flags)
    if index == 0:
        rank_expr = "0"
    else:
        rank_expr = " + ".join(flags[:index])
    return "((%s) - ((%s) - 1) / 2.0) * (%.3f)" % (rank_expr, total_expr, -float(line_step_mm))


def build_rule_specs(items, line_spacing=1.25):
    """Return list of rule dicts for enabled attributes with filter, text expression, y-offset, and style."""
    enabled = [it for it in items if it.get("enabled", True) and it.get("field")]
    if not enabled:
        return []
    avg_pt = sum(float(it.get("size", 10)) for it in enabled) / len(enabled)
    # 1 pt = 0.3528 mm
    line_step_mm = max(2.0, avg_pt * 0.3528 * float(line_spacing))
    specs = []
    for i, it in enumerate(enabled):
        specs.append({
            "field": it["field"],
            "description": it["field"],
            "filter": non_empty_expr(it["field"]),
            "expression": single_line_expr(it),
            "y_offset_expr": packed_y_offset_expr(enabled, i, line_step_mm),
            "color": it.get("color", "#000000"),
            "font": it.get("font", "Arial"),
            "size": float(it.get("size", 10)),
            "bold": bool(it.get("bold", False)),
            "italic": bool(it.get("italic", False)),
        })
    return specs


def format_preview_lines(items, row_values):
    """Format one feature's `row_values` dict using `items`, skipping NULL/empty values.

    Returns list of dicts: `{"text": str, "color": str, "font": str, "size": float, "bold": bool, "italic": bool}`.
    """
    out = []
    for it in items:
        if not it.get("enabled", True):
            continue
        f = it.get("field", "")
        if not f:
            continue
        raw = row_values.get(f)
        if raw is None:
            continue
        s = str(raw).strip()
        if not s or s.upper() == "NULL":
            continue
        pre = it.get("prefix", "") if it.get("use_prefix", True) else ""
        suf = it.get("suffix", "") if it.get("use_suffix", True) else ""
        out.append({
            "text": "%s%s%s" % (pre, s, suf),
            "color": it.get("color", "#000000"),
            "font": it.get("font", "Arial"),
            "size": float(it.get("size", 10)),
            "bold": bool(it.get("bold", False)),
            "italic": bool(it.get("italic", False)),
        })
    return out


def preview_html(items, sample_rows, align="center", line_spacing=1.25):
    """Render an HTML preview card for sample feature rows."""
    if not sample_rows:
        return "<i>No features in the layer to preview.</i>"
    blocks = []
    for idx, (label, row) in enumerate(sample_rows, 1):
        lines = format_preview_lines(items, row)
        if not lines:
            body = "<span style='color:#888;'>(no non-empty values)</span>"
        else:
            spans = []
            for ln in lines:
                style = "color:%s;font-family:'%s',sans-serif;font-size:%dpt;" % (
                    _esc(ln["color"]), _esc(ln["font"]), max(8, min(18, int(round(ln["size"])))))
                if ln["bold"]:
                    style += "font-weight:bold;"
                if ln["italic"]:
                    style += "font-style:italic;"
                spans.append("<div style='%sline-height:%.2f;'>%s</div>" % (style, line_spacing, _esc(ln["text"])))
            body = "".join(spans)
        blocks.append(
            "<div style='border:1px solid #cfd8dc;border-radius:4px;padding:6px 8px;margin-bottom:6px;"
            "background:#fafafa;'>"
            "<div style='font-size:8pt;color:#607d8b;margin-bottom:3px;'>%s</div>"
            "<div align='%s'>%s</div></div>" % (_esc(label), _esc(align), body)
        )
    return "".join(blocks)


# ------------------------------------------------------------------
# Attribute Search helpers
# ------------------------------------------------------------------
def clean_attr_value(val):
    """Normalize QGIS attribute value (handling None / QVariant NULL) to stripped string."""
    if val is None:
        return ""
    # QVariant(NULL) in PyQt may expose isNull() or stringify to 'NULL'
    try:
        if hasattr(val, "isNull") and val.isNull():
            return ""
    except Exception as _exc:
        logging.getLogger(__name__).debug("%s", _exc)
    s = str(val).strip()
    return "" if s.upper() == "NULL" else s


def match_value(val_str, query, mode="contains"):
    """Return True if `val_str` matches `query` under `mode` ('equal' or 'contains'), case-insensitively."""
    if not val_str:
        return False
    q = str(query).strip()
    if not q:
        return False
    v_cf = val_str.casefold()
    q_cf = q.casefold()
    if mode == "equal":
        return v_cf == q_cf
    return q_cf in v_cf


def filter_records(records, query, mode="contains"):
    """Filter `records` = [(fid, val_str), ...] returning matching [(fid, val_str), ...]."""
    q = str(query).strip()
    if not q:
        return []
    return [(fid, val) for fid, val in records if match_value(val, q, mode)]


def unique_suggestions(records, query, mode="contains", limit=50):
    """Return sorted unique matching value strings (prefix matches ranked first) up to `limit`."""
    q = str(query).strip()
    if not q:
        return []
    q_cf = q.casefold()
    seen = set()
    prefix_hits = []
    other_hits = []
    for _fid, val in records:
        if not val or val in seen:
            continue
        if not match_value(val, q, mode):
            continue
        seen.add(val)
        if val.casefold().startswith(q_cf):
            prefix_hits.append(val)
        else:
            other_hits.append(val)
    prefix_hits.sort(key=lambda s: (0, int(s), "") if s.isdigit() else (1, 0, s.casefold()))
    other_hits.sort(key=lambda s: (0, int(s), "") if s.isdigit() else (1, 0, s.casefold()))
    return (prefix_hits + other_hits)[:limit]


def highlight_match_html(text, query):
    """Return HTML with matched substring highlighted in bold orange/dark-red."""
    s = str(text)
    q = str(query).strip()
    if not q:
        return _esc(s)
    idx = s.casefold().find(q.casefold())
    if idx < 0:
        return _esc(s)
    before = _esc(s[:idx])
    mid = _esc(s[idx:idx + len(q)])
    after = _esc(s[idx + len(q):])
    return "%s<b style='background:#ffe082;color:#b71c1c;'>%s</b>%s" % (before, mid, after)


# ------------------------------------------------------------------
# One label per feature (HTML) - NULL / empty lines vanish, no gaps, no separate labels to collide
# ------------------------------------------------------------------
def _esc_expr(expr):
    """QGIS expression that HTML-escapes the text produced by `expr`."""
    return "replace(replace(replace(%s,'&','&amp;'),'<','&lt;'),'>','&gt;')" % expr


def html_label_expression(items, line_spacing=1.25):
    """One QGIS expression giving the whole multi-line label as HTML (coloured, sized, bold / italic per line).

    Lines whose field is NULL or blank are left out together with their <br>, so the label stays packed.
    Needs 'Allow HTML formatting' on the label text format (QGIS 3.28+)."""
    enabled = [it for it in items if it.get("enabled", True) and it.get("field")]
    if not enabled:
        return "''"
    flags = ["(CASE WHEN %s THEN 1 ELSE 0 END)" % non_empty_expr(it["field"]) for it in enabled]
    pieces = []
    for i, it in enumerate(enabled):
        css = "color:%s;font-size:%spt;font-family:'%s';" % (
            it.get("color", "#000000"), ("%g" % float(it.get("size", 10))), str(it.get("font", "Arial")).replace("'", ""))
        if it.get("bold"):
            css += "font-weight:bold;"
        if it.get("italic"):
            css += "font-style:italic;"
        pre = _esc(it.get("prefix", "")) if it.get("use_prefix", True) and it.get("prefix") else ""
        suf = _esc(it.get("suffix", "")) if it.get("use_suffix", True) and it.get("suffix") else ""
        body = "'%s<span style=\"%s\">%s' || %s || '%s</span>'" % (
            "", css.replace("'", "''"), pre.replace("'", "''"),
            _esc_expr("trim(to_string(%s))" % _qident(it["field"])), suf.replace("'", "''"))
        sep = "''" if i == 0 else "(CASE WHEN (%s) > 0 THEN '<br>' ELSE '' END)" % " + ".join(flags[:i])
        pieces.append("(CASE WHEN %s THEN %s || %s ELSE '' END)" % (non_empty_expr(it["field"]), sep, body))
    return " || ".join(pieces)


# ------------------------------------------------------------------
# Search v2: normalising, multi-word, ranked, any layer / any field
# ------------------------------------------------------------------
_ZW = dict.fromkeys(map(ord, "\u200b\u200c\u200d\u2060\ufeff"), None)
_SEP = re.compile(r"[\\/\-_.,;:]+")


def normalize(text):
    """Comparable form: Unicode NFC (Telugu), zero-width characters dropped, case-folded, and / - _ . , treated
    as one separator ('123-4', '123/4' and '123 / 4' all become '123/4')."""
    s = unicodedata.normalize("NFC", str(text)).translate(_ZW).casefold()
    s = _SEP.sub("/", s)
    s = re.sub(r"\s*/\s*", "/", s)
    return " ".join(s.split())


def match_rank(value, query, mode="contains"):
    """None = no match; otherwise 0 exact, 1 starts with, 2 a word / part starts with, 3 contains.

    contains: every word of the query must occur (any order);  starts: value begins with the query;
    equal: the whole value equals the query."""
    v, q = normalize(value), normalize(query)
    if not v or not q:
        return None
    if v == q:
        return 0
    if mode == "equal":
        return None
    if v.startswith(q):
        return 1
    if mode == "starts":
        return None
    words = q.split(" ")
    if not all(w in v for w in words):
        return None
    parts = re.split(r"[ /]", v)
    if all(any(p.startswith(w) for p in parts) for w in words):
        return 2
    return 3


def natural_key(text):
    """Sort key so that '2' < '10' and '12/3' < '12/10'."""
    return [(0, int(t), "") if t.isdigit() else (1, 0, t) for t in re.findall(r"\d+|\D+", normalize(text))]


def search_records(records, query, mode="contains", limit=None):
    """records = [(layer_id, fid, field, value), ...].  Returns the matches, best first
    (exact, starts with, word starts, contains; then natural order of the value)."""
    hits = []
    for rec in records:
        r = match_rank(rec[3], query, mode)
        if r is not None:
            hits.append((r, natural_key(rec[3]), rec))
    hits.sort(key=lambda h: (h[0], h[1]))
    out = [h[2] for h in hits]
    return out[:limit] if limit else out


def highlight_words_html(text, query):
    """Like highlight_match_html but marks every word of the query (case-insensitive)."""
    s = str(text)
    words = [w for w in str(query).split() if w]
    if not words:
        return _esc(s)
    low = s.casefold()
    if len(low) != len(s):                       # casefold changed the length (rare) - plain text is safer
        return _esc(s)
    spans = []
    for w in words:
        i = low.find(w.casefold())
        if i >= 0:
            spans.append((i, i + len(w)))
    if not spans:
        return _esc(s)
    spans.sort()
    merged = [list(spans[0])]
    for a, b in spans[1:]:
        if a <= merged[-1][1]:
            merged[-1][1] = max(merged[-1][1], b)
        else:
            merged.append([a, b])
    out, pos = [], 0
    for a, b in merged:
        out.append(_esc(s[pos:a]))
        out.append("<b style='background:#ffe082;color:#b71c1c;'>%s</b>" % _esc(s[a:b]))
        pos = b
    out.append(_esc(s[pos:]))
    return "".join(out)


def summary_text(row, items=None, skip_field=None, limit=3):
    """Short 'name: value | name: value' line for a result row.  `items` = the label setup of the layer
    (its enabled fields, in order) when there is one, else the first non-empty fields."""
    names = [it["field"] for it in (items or []) if it.get("enabled", True) and it.get("field")] or list(row)
    out = []
    for n in names:
        if n == skip_field:
            continue
        v = clean_attr_value(row.get(n))
        if v:
            out.append("%s: %s" % (n, v))
        if len(out) >= limit:
            break
    return " | ".join(out)
