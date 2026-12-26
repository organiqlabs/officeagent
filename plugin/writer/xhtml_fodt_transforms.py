# WriterAgent - AI Writing Assistant for LibreOffice
# Copyright (c) 2026 KeithCu
#
# SPDX-License-Identifier: GPL-3.0-or-later
"""Flat-ODF (``.fodt``) string transforms for the Writer HTML export/read path.

Expands tracked deletions and marks wholly struck blocks for the semantic pass,
reveals hidden sections, drops tracked-change records, and rewrites bare drawing
shapes as text-box frames. No UNO / no model access in this module — string only.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

# Unicode noncharacter carried as text through the scratch copy, outside the math placeholder range (U+E000+).
DELETED_MARK = "\ufdd0"

ODF_TAG_RE = re.compile(r"<(/?)([\w.-]+:[\w.-]+)((?:\s[^<>]*?)?)(/?)>")
TRACKED_CHANGES_RE = re.compile(r"<text:tracked-changes\b.*?</text:tracked-changes>", re.DOTALL)
_CHANGED_REGION_RE = re.compile(r'<text:changed-region\b[^<>]*?\btext:id="([^"]+)"[^<>]*>(.*?)</text:changed-region>', re.DOTALL)
_DELETION_BODY_RE = re.compile(r"<text:deletion>(.*?)</text:deletion>", re.DOTALL)
# A redline comment is a text:p inside office:change-info (XMLRedlineExport::WriteComment,
# xmloff/source/text/XMLRedlineExport.cxx), so it would count as one more deleted block.
_CHANGE_INFO_RE = re.compile(r"<office:change-info\b.*?</office:change-info>", re.DOTALL)
_CHANGE_ID_RE = re.compile(r'text:change-id="([^"]+)"')
_XML_ID_ATTR_RE = re.compile(r'\s+xml:id="[^"]*"')
_START_VALUE_ATTR_RE = re.compile(r'\s+text:start-value="[^"]*"')


@dataclass
class _DeletedBlock:
    name: str
    attrs: str
    has_content: bool = False


@dataclass
class _OpenTag:
    name: str
    attrs: str
    live: bool = False
    struck: bool = False
    slot: int | None = None


def _deleted_blocks(deletion: str) -> list[_DeletedBlock]:
    """Return top-level ``text:p`` / ``text:h`` blocks in *deletion*.

    Tracks nesting depth across ``table:table``, ``text:p``, and ``text:h`` so
    paragraphs inside tables, annotations, notes, or text boxes are not counted.
    """
    blocks: list[_DeletedBlock] = []
    current: _DeletedBlock | None = None
    depth = 0
    prev_end = 0
    for m in ODF_TAG_RE.finditer(deletion):
        if current is not None and deletion[prev_end : m.start()].strip():
            current.has_content = True
        prev_end = m.end()
        close, name, attrs, empty = m.groups()
        if current is not None and not close and name.startswith("draw:"):
            current.has_content = True
        if name not in ("table:table", "text:p", "text:h"):
            continue
        if close:
            depth = max(0, depth - 1)
            if not depth:
                current = None
            continue
        if name in ("text:p", "text:h") and not depth:
            block = _DeletedBlock(name, attrs)
            blocks.append(block)
            if not empty:
                current = block
        if not empty:
            depth += 1
    return blocks


def expand_tracked_deletions(fodt: str) -> str | None:
    """Mark wholly struck paragraphs and split leading deleted blocks in flat ODF, or return None.

    ``SwXMLExport::exportDoc`` sets ``RedlineFlags::ShowInsert``
    (``sw/source/filter/xml/xmlexp.cxx``), which hides deletions via
    ``SwRangeRedline::Hide`` / ``MoveToSection`` (``sw/source/core/doc/docredln.cxx``),
    whose ``MoveAndJoin`` joins paragraphs across a multi-paragraph deletion the same
    way Accept All (``SwDoc::DeleteAndJoin``) does. When live content already precedes
    ``<text:change/>`` in the paragraph, the deleted break stays joined so a
    subsequent write-back does not restore it. When no live content precedes
    ``<text:change/>``, leading wholly struck blocks are split out and marked
    with ``DELETED_MARK`` so the transformer omits only struck paragraphs while
    preserving real blank paragraphs and pre-Accept list numbers.
    """
    # crosshair: off
    regions: dict[str, list[_DeletedBlock]] = {}
    for cid, region in _CHANGED_REGION_RE.findall(fodt):
        del_match = _DELETION_BODY_RE.search(region)
        if del_match:
            blocks = _deleted_blocks(_CHANGE_INFO_RE.sub("", del_match.group(1)))
            if blocks:
                regions[cid] = blocks
    if not regions:
        return None
    skip = iter([m.span() for m in TRACKED_CHANGES_RE.finditer(fodt)])
    span = next(skip, None)
    out: list[str] = []
    pos = 0
    scan = 0
    changed = False
    stack: list[_OpenTag] = []

    def finish(tag: _OpenTag) -> None:
        nonlocal changed
        if tag.struck and tag.slot is not None and not tag.live:
            out[tag.slot] = DELETED_MARK
            changed = True

    for m in ODF_TAG_RE.finditer(fodt):
        while span and m.start() >= span[1]:
            span = next(skip, None)
        if span and m.start() >= span[0]:
            scan = m.end()
            continue
        if fodt[scan : m.start()].strip():
            for t in stack:
                t.live = True
        scan = m.end()
        close, name, attrs, empty = m.groups()
        if not close and name.startswith("draw:"):
            for t in stack:
                t.live = True
        if close:
            closed = stack.pop()
            finish(closed)
            # When a deletion crosses between text:h and text:p, the split block's tag name differs;
            # otherwise the copy is malformed, fails to load, and the fallback shows struck text.
            if closed.name != name:
                out.append(fodt[pos : m.start()] + "</%s>" % closed.name)
                pos = m.end()
            continue
        if not empty:
            if name in ("text:p", "text:h"):
                # Mark before any text:a: odf2xhtml builds an outline href from link text,
                # and a marked link would be counted by _put_outline_urls.
                out.append(fodt[pos : m.end()])
                pos = m.end()
                slot = len(out)
                out.append("")
                stack.append(_OpenTag(name, attrs, slot=slot))
            else:
                stack.append(_OpenTag(name, attrs))
            continue
        if name != "text:change":
            continue
        para = next((i for i in reversed(range(len(stack))) if stack[i].name in ("text:p", "text:h")), None)
        cid_match = _CHANGE_ID_RE.search(attrs)
        cid_blocks = regions.get(cid_match.group(1)) if cid_match else None
        if para is None or not cid_blocks:
            continue
        if stack[para].live:
            continue
        # A paragraph in a list item becomes a new item, so it keeps its number.
        top = para - 1 if para > 0 and stack[para - 1].name == "text:list-item" else para
        out.append(fodt[pos : m.start()] if len(cid_blocks) > 1 else fodt[pos : m.end()])
        pos = m.end()
        stack[para].struck = True
        for i, block in enumerate(cid_blocks[1:], start=1):
            changed = True
            out.extend("</%s>" % t.name for t in reversed(stack[top:]))
            finish(stack[para])
            stack[para] = _OpenTag(block.name, block.attrs)
            for idx, t in enumerate(stack[top:], start=top):
                cleaned = _XML_ID_ATTR_RE.sub("", t.attrs)
                if idx != para:
                    cleaned = _START_VALUE_ATTR_RE.sub("", cleaned)
                out.append("<%s%s>" % (t.name, cleaned))
                if idx == para:
                    stack[para].slot = len(out)
                    out.append("")
            if i < len(cid_blocks) - 1 or block.has_content:
                stack[para].struck = True
    return "".join(out) + fodt[pos:] if changed else None


# filter/source/xslt/odf2xhtml/export/xhtml/body.xsl skips <text:section text:display="none">;
# XMLSectionExport::ExportRegularSectionStart (xmloff/source/text/XMLSectionExport.cxx) writes
# text:display="condition" when IsVisible is false, which odf2xhtml leaks into HTML as literal
# "display:condition; ".
_HIDDEN_SECTION_DISPLAY_RE = re.compile(r'(<text:section\b[^<>]*?)\s+text:display="(?:none|condition)"([^<>]*>)')


def show_hidden_sections(fodt: str) -> str:
    """Strip ``text:display="none|condition"`` from ``<text:section>`` open tags in flat ODF."""
    return _HIDDEN_SECTION_DISPLAY_RE.sub(r"\1\2", fodt)


def drop_tracked_changes(fodt: str) -> str:
    """Remove every ``<text:tracked-changes>`` block from flat ODF.

    ODF keeps deleted text only inside these blocks
    (``xmloff/source/text/XMLRedlineExport.cxx`` ``ExportChangedRegion``), so a
    document loaded from the result has none of it. Body change markers stay
    and load as plain text.
    """
    return TRACKED_CHANGES_RE.sub("", fodt)


# filter/source/xslt/odf2xhtml/export/xhtml/body.xsl has no template for these elements, so their
# svg:title and text come out without a wrapper. draw:custom-shape and draw:g are dropped whole
# (common/body.xsl), and draw:frame gets a wrapper (createDrawFrame).
_BARE_SHAPES = frozenset("draw:" + n for n in ("rect", "line", "polyline", "polygon", "regular-polygon", "path", "circle", "ellipse", "connector", "caption", "measure", "control"))
_EMPTY_DRAW_LINK_RE = re.compile(r"<draw:a\b[^<>]*>\s*</draw:a>")
_MATH_OBJECT_RE = re.compile(r"\s*<math\b")


def _exportable_drawing(name: str, attrs: str, body: str) -> str:
    # shapeexport.cxx writes title, events and glue points before the text.
    text_at = body.find("<text:")
    if name == "draw:object" or text_at < 0 or not re.sub(r"<[^<>]*>", "", body[text_at:]).strip():
        return ""
    return "<draw:frame%s><draw:text-box>%s</draw:text-box></draw:frame>" % (attrs, body[text_at:])


def simplify_drawings(fodt: str) -> str:
    """Rewrite bare shapes with text as text-box frames and drop empty shapes and non-math OLE objects.

    Non-math ``draw:object`` elements are dropped whole (keeping any sibling ``draw:image``
    preview) because the reloaded copy holds a real OLE object and LibreOffice writes its
    metadata again on export, so trimming only metadata cannot work. Nesting depth is
    counted because an embedded Writer document can hold its own ``draw:object``.
    """
    # crosshair: off
    out: list[str] = []
    pos = 0
    name = ""
    attrs = ""
    start = 0
    end = 0
    depth = 0
    for m in ODF_TAG_RE.finditer(fodt):
        close, tag, tag_attrs, empty = m.groups()
        if depth:
            if tag == name and not empty:
                depth += -1 if close else 1
            if depth:
                continue
            out.extend((fodt[pos:start], _exportable_drawing(name, attrs, fodt[end : m.start()])))
            pos = m.end()
        elif close:
            continue
        elif tag in _BARE_SHAPES or (tag == "draw:object" and not empty and not _MATH_OBJECT_RE.match(fodt, m.end())):
            name, attrs, start, end = tag, tag_attrs, m.start(), m.end()
            if empty:
                out.append(fodt[pos:start])
                pos = end
            else:
                depth = 1
    if not out:
        return fodt
    return _EMPTY_DRAW_LINK_RE.sub("", "".join(out) + fodt[pos:])
