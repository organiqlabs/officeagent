# WriterAgent - AI Writing Assistant for LibreOffice
# Copyright (c) 2026 KeithCu
#
# SPDX-License-Identifier: GPL-3.0-or-later
"""Heading-anchor relabelling for Writer XHTML export and matching helpers.

LibreOffice's XHTML filter recounts heading numbers, while Writer holds the live
``ListLabelString``. This module identifies export heading and list-label anchors,
extracts visible HTML text, and replaces filter-counted heading labels with live
values. No UNO / no model access in this module — string only.
"""

from __future__ import annotations

import html as _html
import re
from typing import TYPE_CHECKING, NamedTuple

from plugin.framework.html_stripper import HTML_TAG_RE

if TYPE_CHECKING:
    from collections.abc import Sequence

# odf2xhtml emits list labels as float/min-width spans (body.xsl:2069-2157).
LIST_LABEL_STYLE_RE = re.compile(r"display:block;float:(?:left|right);min-width:")


class HeadingLabel(NamedTuple):
    """One live outline paragraph: exported heading level, ListLabelString, text, list flag."""

    level: int
    label: str
    text: str
    is_list: bool = False


# LibreOffice's XHTML export (filter/source/xslt/odf2xhtml/export/xhtml/body.xsl,
# template create-heading-anchor2) builds heading ids as "a_" + heading number + "_" +
# title with spaces, punctuation, and non-ASCII characters folded to "_". Building the
# pattern from the heading keeps ASCII letters/digits exact and lets other characters
# match either "_" or themselves, avoiding cross-script collisions (e.g. Cyrillic).
def heading_id_pattern(heading: str) -> str:
    # Per-character re.escape loop over unbounded input
    # crosshair: off
    parts: list[str] = []
    for ch in heading:
        escaped = re.escape(ch)
        # Emit a plain "_" when ch is "_" (or escapes to "_") so runs of underscores
        # never become "(?:_|_)" and trigger exponential regex backtracking on misses.
        if (ch.isascii() and ch.isalnum()) or escaped == "_":
            parts.append(escaped)
        else:
            parts.append(f"(?:_|{escaped})")
    return "".join(parts)


# LibreOffice's XHTML export (filter/source/xslt/odf2xhtml/export/xhtml/body.xsl:1242-1313,
# templates create-heading-anchor and create-heading-anchor2) emits
# <hN><a id="a_<num>_<title>"><span [class="heading_numbering"]>num</span></a>Title</hN>
# (or <span/> when unnumbered) as the first child of each outline heading.
# html_export.shorten_outline_anchor_ids replaces long a__ heading ids with this form, dropping the label.
_SHORT_OUTLINE_ID_RE = re.compile(r"a__[0-9a-f]{8}")
EXPORT_HEADING_ANCHOR_RE = re.compile(
    r'(?P<open><h(?P<level>[1-6])\b[^>]*>)\s*<a id="(?P<id>a_[^"]*)">\s*'
    r"(?P<span><span\b[^>]*?)(?:/>|>(?P<label>[^<]*)</span>)(?P<close>\s*</a>)"
)

# LibreOffice's XHTML export (filter/source/xslt/odf2xhtml/export/xhtml/body.xsl:2069-2157)
# emits list-item labels as <span style="display:block;float:(left|right);min-width:...">label</span>.
# The class is the list level's character style (or omitted), so the float/min-width style
# identifies the exported label regardless of style name. Each comment must end at its first
# '-->'; under DOTALL, '.*?' lets one comment span several, causing 2^k backtracking on an unclosed </span>.
_EXPORT_LIST_LABEL_INNER = (
    rf'(?P<span><span\b(?=[^>]*\bstyle=(?:"[^"]*{LIST_LABEL_STYLE_RE.pattern}[^"]*"'
    rf"|\'[^\']*{LIST_LABEL_STYLE_RE.pattern}[^\']*\'))[^>]*?)"
    r"(?:/>|>(?P<label>(?:[^<]|<!--(?:(?!-->).)*-->)*)</span>)"
)
EXPORT_LIST_LABEL_RE = re.compile(_EXPORT_LIST_LABEL_INNER, re.DOTALL)

# LibreOffice's XHTML export (filter/source/xslt/odf2xhtml/export/xhtml/body.xsl:2636-2685,
# text:h in mode list-item-children) emits list-numbered headings as
# <hN ...><span style="display:block;float:...;min-width:...">label</span>
# <a id="a_<label>_<title>">...title...</a><span class="odfLiEnd"/>&#160;</hN>, where
# N is the 1-based list depth (NumberingLevel + 1, 1..10). The float span is optional
# so write-back unwrapping also matches headings whose label span was edited out;
# relabelling requires m["span"] is not None.
EXPORT_LIST_HEADING_ANCHOR_RE = re.compile(
    r"(?P<prefix>(?P<open><h(?P<level>10|[1-9])\b(?P<attrs>[^>]*)>\s*)"
    r"(?:" + _EXPORT_LIST_LABEL_INNER + r"(?P<between>\s*))?)"
    r'<a id="(?P<id>a_[^"]*)">',
    re.DOTALL,
)
_HTML_COMMENT_RE = re.compile(r"<!--.*?-->", re.DOTALL)


def export_list_label_text(raw_label: str | None) -> str:
    """Return unescaped label text from an ``EXPORT_LIST_LABEL_RE`` ``label`` capture."""
    return _html.unescape(_HTML_COMMENT_RE.sub("", raw_label or ""))


def export_heading_title_start(label: str, anchor_id: str) -> int | None:
    """Return the index in *anchor_id* after ``a_<label>_``, or ``None`` if *label* does not match."""
    # Dynamic regex match over unbounded input
    # crosshair: off
    # A shortened id began "a__", so its label was empty or began with a character the id writes as "_".
    if _SHORT_OUTLINE_ID_RE.fullmatch(anchor_id) and not re.match("[A-Za-z0-9]", label):
        return len("a__")
    normalized = " ".join(label.split())
    m = re.match("a_" + heading_id_pattern(normalized) + "_", anchor_id)
    if m is None and label != normalized:
        # body.xsl:2674 omits normalize-space() on $listLabelElement, preserving leading/trailing spaces.
        m = re.match("a_" + heading_id_pattern(label) + "_", anchor_id)
    return m.end() if m is not None else None


_HEADING_BOUNDARY_RE = re.compile(r"</?h(?:10|[1-9])\b")


def visible_html_text(fragment: str) -> str:
    """Tag-stripped, entity-unescaped text of an HTML fragment."""
    return _html.unescape(HTML_TAG_RE.sub("", fragment))


def _fold(text: str) -> str:
    return "".join(ch for ch in text.casefold() if ch.isalnum())


def _heading_visible_fold(xhtml: str, pos: int) -> str:
    end_m = _HEADING_BOUNDARY_RE.search(xhtml, pos)
    frag = xhtml[pos : end_m.start()] if end_m is not None else xhtml[pos:]
    return _fold(visible_html_text(frag))


class _ExportHeadingAnchor(NamedTuple):
    match: re.Match[str]
    title_start: int
    level: int
    id_fold: str
    text_fold: str
    is_list: bool = False


def _anchor_matches(live_level: int, live_fold: str, live_is_list: bool, anchor: _ExportHeadingAnchor, *, exact: bool = False) -> bool:
    if live_is_list != anchor.is_list or live_level != anchor.level:
        return False
    if exact:
        return live_fold == anchor.id_fold or live_fold == anchor.text_fold
    return live_fold in anchor.id_fold or live_fold in anchor.text_fold


def relabel_export_heading_numbers(xhtml: str, headings: Sequence[HeadingLabel]) -> str:
    """Replace filter-counted heading anchor numbers with live ``ListLabelString`` values.

    ``filter/source/xslt/odf2xhtml/export/xhtml/body.xsl`` computes outline heading numbers
    from ``preceding-sibling::text:h`` (:1343-1460) inside ``create-heading-anchor`` /
    ``create-heading-anchor2`` (:1242-1313), drops headings without text nodes (:1187), and
    emits list-numbered headings with a float label span and ``<a id="a_<label>_<title>">``
    in ``text:h`` mode ``list-item-children`` (:2636-2685). Those labels disagree with
    Writer's live ``ListLabelString`` on unnumbered headings, restarts, sections, tables,
    legal numbering, tracked-deletion copies, and scratch-copy range/selection reads.

    Each matching anchor takes the next live heading of the same kind (outline or
    list-numbered) and ``<hN>`` level whose alphanumeric fold appears in either the anchor's
    id title or its visible heading text (LibreOffice writes non-ASCII id characters as
    ``_``); anchors with no live match (such as headings inside text frames or footnotes)
    show no number. An exact fold match is preferred over containment: a substring-only
    match yields to an unmatched later exact anchor (so an earlier frame heading containing
    a body title does not steal its number), and a stray containment-only live entry yields
    to a later exact live entry. On a miss, any live entry that matches no remaining anchor
    is skipped so a stray live heading does not stall the rest of the document; if an
    unmatched live entry still matches a later anchor's level, kind, and fold, the pointer
    pauses until that anchor is reached. To avoid stalls or mis-pairing, the live walk
    excludes tracked-deleted text, struck tables, and empty-fold headings.
    """
    # Regex scan and html.unescape over unbounded XHTML
    # crosshair: off
    if 'id="a_' not in xhtml:
        return xhtml
    matches: list[_ExportHeadingAnchor] = [
        _ExportHeadingAnchor(m, start, int(m["level"]), _fold(_html.unescape(m["id"][start:])), _heading_visible_fold(xhtml, m.end())) for m in EXPORT_HEADING_ANCHOR_RE.finditer(xhtml) if (start := export_heading_title_start(_html.unescape(m["label"] or ""), m["id"])) is not None
    ]
    # Outline anchors place <span> inside <a>; list anchors place the float <span> before <a>,
    # so the two patterns match disjoint headings and sorting by match.start() gives document order.
    if "display:block;float:" in xhtml:
        for m in EXPORT_LIST_HEADING_ANCHOR_RE.finditer(xhtml):
            if m["span"] is None:
                continue
            raw_label = export_list_label_text(m["label"])
            start = export_heading_title_start(raw_label, m["id"])
            if start is not None:
                matches.append(_ExportHeadingAnchor(m, start, int(m["level"]), _fold(_html.unescape(m["id"][start:])), _heading_visible_fold(xhtml, m.end()), is_list=True))
        matches.sort(key=lambda a: a.match.start())
    if not matches:
        return xhtml
    live = [(h.level if h.is_list else min(h.level, 6), h.label, folded, h.is_list) for h in headings if (folded := _fold(h.text))]

    def _has_unmatched_later_exact(live_idx: int, after_anchor: int) -> bool:
        lvl, _lbl, fld, is_lst = live[live_idx]
        later_exact = sum(1 for j in range(after_anchor + 1, len(matches)) if _anchor_matches(lvl, fld, is_lst, matches[j], exact=True))
        later_live = sum(1 for k in range(live_idx + 1, len(live)) if live[k][0] == lvl and live[k][2] == fld and live[k][3] == is_lst)
        return later_exact > later_live

    out: list[str] = []
    cursor = 0
    idx = 0
    for a_idx, anchor in enumerate(matches):
        # Skip live entries that cannot match this or any remaining anchor (for example a
        # heading without text nodes dropped by body.xsl:1187) so one stray live heading
        # does not blank every later heading; pause when live[idx] still matches a later
        # anchor (this anchor is an extra, e.g. a text frame or footnote heading). Also skip
        # a stray containment-only live entry when a later live entry matches this anchor
        # exactly and has no unmatched later exact anchor waiting for it.
        while idx < len(live):
            live_level, _live_label, live_fold, live_is_list = live[idx]
            if _anchor_matches(live_level, live_fold, live_is_list, anchor, exact=True):
                break
            has_later_match = any(_anchor_matches(live_level, live_fold, live_is_list, matches[j]) for j in range(a_idx + 1, len(matches)))
            if _anchor_matches(live_level, live_fold, live_is_list, anchor):
                if has_later_match:
                    break
                later_exact_live = any(_anchor_matches(live[k][0], live[k][2], live[k][3], anchor, exact=True) and not _has_unmatched_later_exact(k, a_idx) for k in range(idx + 1, len(live)))
                if not later_exact_live:
                    break
            elif has_later_match:
                break
            idx += 1
        label = ""
        if idx < len(live):
            live_level, live_label, live_fold, live_is_list = live[idx]
            if _anchor_matches(live_level, live_fold, live_is_list, anchor):
                # A frame heading exported before the body heading whose title contains the
                # body title must not take its number; defer when unmatched later exact
                # anchors exceed later live entries with the same level, fold, and kind.
                if _anchor_matches(live_level, live_fold, live_is_list, anchor, exact=True) or not _has_unmatched_later_exact(idx, a_idx):
                    label = live_label
                    idx += 1
        m = anchor.match
        title = m["id"][anchor.title_start :]
        # heading_id_pattern accepts "_" for every character that is not an ASCII letter or
        # digit, so strip_export_heading_numbers always recognises the rebuilt id, and the id
        # needs no attribute escaping.
        idl = "".join(ch if (ch.isascii() and ch.isalnum()) else "_" for ch in " ".join(label.split()))
        span_end = ">" + _html.escape(label, quote=False) + "</span>" if label else "/>"
        out.append(xhtml[cursor : m.start()])
        if anchor.is_list:
            out.append(m["open"] + m["span"] + span_end + m["between"] + '<a id="a_' + idl + "_" + title + '">')
        else:
            out.append(m["open"] + '<a id="a_' + idl + "_" + title + '">' + m["span"] + span_end + m["close"])
        cursor = m.end()
    out.append(xhtml[cursor:])
    return "".join(out)
