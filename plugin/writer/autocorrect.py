# WriterAgent - AI Writing Assistant for LibreOffice
# Copyright (c) 2026 KeithCu
#
# This program is free software: you can redistribute it and/or modify
# it under the terms of the GNU General Public License as published by
# the Free Software Foundation, either version 3 of the License, or
# (at your option) any later version.
#
# This program is distributed in the hope that it will be useful,
# but WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
# GNU General Public License for more details.
#
# You should have received a copy of the GNU General Public License
# along with this program.  If not, see <http://www.gnu.org/licenses/>.
"""Apply LibreOffice AutoCorrect to the current Writer selection.

Programmatic inserts bypass the autocorrect that typing gets, so agent
text can keep typos LibreOffice would have fixed. The UNO
``com.sun.star.text.AutoCorrect`` service no longer exists in current
LibreOffice (creating it returns nothing), so applying autocorrect goes
through the same command the Tools > AutoCorrect > Apply menu item
dispatches (``.uno:AutoCorrectApply``) on the selected range.

That dispatch needs a live edit view and silently does nothing without
one (headless documents), so word replacements from LibreOffice's own
autocorrect tables are applied afterwards as a fallback: the ``.dat``
files listed by ``com.sun.star.util.PathSettings`` property
``AutoCorrect`` (shared table first, user table overriding it), written
run-by-run through the format-preserving replace so bold/links stay on
their characters. Only matches inside the selected span are touched; a
collapsed caret means the whole paragraph.
"""

from __future__ import annotations

import io
import logging
import os
import re
import zipfile
from typing import Any
from urllib.parse import unquote, urlparse
from xml.etree import ElementTree

from plugin.doc.text_helpers import KeepViewSelection, TrackedDeletions, get_string_without_tracked_deletions, iter_xtext_paragraphs, selection_cursor_snapshot
from plugin.framework.doc_type import TEXT_DOCUMENT_SERVICE
from plugin.framework.errors import reraise_if_disposed, uno_read
from plugin.framework.i18n import _
from plugin.framework.tool import ToolBase, ToolContext
from plugin.framework.uno_context import execute_dispatch
from plugin.writer.format_preserving_replace import replace_preserving_format

log = logging.getLogger(__name__)

_REGEX_CHARS = frozenset(".*+()[]{}^$|\\")


def parse_autocorrect_dat(raw: bytes) -> dict[str, str]:
    """Replacement pairs from one ``acor_*.dat`` zip (DocumentList.xml).

    Keys are lowercased abbreviations. Entries whose abbreviation is a
    regular expression (``(C)``, ``.*->.*``) or contains whitespace are
    skipped: the fallback matcher is whole-word only.
    """
    try:
        with zipfile.ZipFile(io.BytesIO(raw)) as archive:
            name = next((n for n in archive.namelist() if n.endswith("DocumentList.xml")), None)
            if name is None:
                return {}
            xml_bytes = archive.read(name)
    except Exception:
        log.debug("autocorrect: unreadable .dat archive", exc_info=True)
        return {}
    pairs: dict[str, str] = {}
    try:
        root = ElementTree.fromstring(xml_bytes)
    except ElementTree.ParseError:
        log.debug("autocorrect: unparseable DocumentList.xml", exc_info=True)
        return {}
    for block in root.iter():
        if not block.tag.endswith("}block") and block.tag != "block":
            continue
        abbr = ""
        replacement = ""
        for attr, value in block.attrib.items():
            local = attr.rsplit("}", 1)[-1]
            if local == "abbreviated-name":
                abbr = value
            elif local == "name":
                replacement = value
        if not abbr or not replacement or abbr == replacement:
            continue
        if any(ch in _REGEX_CHARS or ch.isspace() for ch in abbr):
            continue
        pairs[abbr.lower()] = replacement
    return pairs


def _preserve_case(matched: str, replacement: str) -> str:
    if matched.isupper():
        return replacement.upper()
    if matched[:1].isupper():
        return replacement[:1].upper() + replacement[1:]
    return replacement


def _pair_pattern(pairs: dict[str, str]) -> re.Pattern[str] | None:
    if not pairs:
        return None
    alternation = "|".join(re.escape(key) for key in sorted(pairs, key=len, reverse=True))
    return re.compile(r"(?<!\w)(?:" + alternation + r")(?!\w)", re.IGNORECASE)


def correct_word_span(text: str, pairs: dict[str, str], start: int, end: int) -> tuple[str, int]:
    """Apply whole-word replacements whose match lies within ``text[start:end]``."""
    pattern = _pair_pattern(pairs)
    if pattern is None:
        return text, 0
    out: list[str] = []
    last = 0
    count = 0
    for match in pattern.finditer(text):
        if match.start() < start or match.end() > end:
            continue
        replacement = pairs.get(match.group().lower())
        if replacement is None:
            continue
        out.append(text[last : match.start()])
        out.append(_preserve_case(match.group(), replacement))
        last = match.end()
        count += 1
    if not count:
        return text, 0
    out.append(text[last:])
    return "".join(out), count


def _choose_dat(names: list[str], locale_hint: str) -> str | None:
    if not names:
        return None
    candidates = [f"acor_{locale_hint}.dat"] if locale_hint else []
    if locale_hint:
        language = locale_hint.split("-", 1)[0]
        candidates.append(f"acor_{language}.dat")
        candidates.extend(sorted(n for n in names if n.startswith(f"acor_{language}-")))
    candidates.append("acor_en-US.dat")
    for candidate in candidates:
        if candidate in names:
            return candidate
    return names[0]


def load_autocorrect_replacements(directories: list[str], locale_hint: str = "") -> dict[str, str]:
    """Merged replacement pairs from every autocorrect directory, in order."""
    pairs: dict[str, str] = {}
    for directory in directories:
        try:
            names = sorted(n for n in os.listdir(directory) if n.startswith("acor_") and n.endswith(".dat"))
        except OSError:
            continue
        chosen = _choose_dat(names, locale_hint)
        if chosen is None:
            continue
        try:
            with open(os.path.join(directory, chosen), "rb") as handle:
                pairs.update(parse_autocorrect_dat(handle.read()))
        except OSError:
            log.debug("autocorrect: cannot read %s", chosen, exc_info=True)
    return pairs


def _file_url_to_path(url: str) -> str:
    parsed = urlparse(url)
    if parsed.scheme == "file":
        return unquote(parsed.path)
    return url


def autocorrect_directories(component_ctx: Any) -> list[str]:
    """Directories holding ``acor_*.dat`` per ``PathSettings.AutoCorrect``."""
    ps = uno_read(lambda: component_ctx.getServiceManager().createInstanceWithContext("com.sun.star.util.PathSettings", component_ctx), None)
    if ps is None:
        return []
    raw = uno_read(lambda: str(ps.getPropertyValue("AutoCorrect") or ""), "")
    return [_file_url_to_path(part) for part in raw.split(";") if part.strip()]


def _locale_hint(text_range: Any) -> str:
    locale = uno_read(lambda: text_range.getPropertyValue("CharLocale"), None)
    if locale is None:
        return ""
    language = str(getattr(locale, "Language", "") or "")
    country = str(getattr(locale, "Country", "") or "")
    return f"{language}-{country}" if language and country else language


def _overlaps(text_obj: Any, para: Any, range_start: Any, range_end: Any) -> bool:
    # compareRegionStarts lives on the XText object (SwXText::ComparePositions,
    # sw/source/core/unocore/unotext.cxx): 1 when the first range starts
    # before the second, 0 when equal, -1 when after. The paragraph overlaps
    # when it starts at/before the range end and ends at/after the range start.
    def _check() -> bool:
        return int(text_obj.compareRegionStarts(para.getStart(), range_end)) >= 0 and int(text_obj.compareRegionStarts(para.getEnd(), range_start)) <= 0

    return uno_read(_check, False, object_type="TextRange")


def _contains_point(text_obj: Any, para: Any, point: Any) -> bool:
    def _check() -> bool:
        return int(text_obj.compareRegionStarts(point, para.getStart())) <= 0 and int(text_obj.compareRegionStarts(point, para.getEnd())) >= 0

    return uno_read(_check, False, object_type="TextRange")


def _offset_in_paragraph(para: Any, state: Any, point: Any) -> int:
    # gotoRange's result is not usable here (some bindings return None on
    # success); callers only pass points _contains_point verified inside
    # this paragraph, and gotoRange moves the cursor onto the point.
    cursor = uno_read(lambda: para.getText().createTextCursorByRange(para.getStart()), None)
    if cursor is None:
        return 0
    uno_read(lambda: cursor.gotoRange(point, True), None)
    return len(get_string_without_tracked_deletions(cursor, state))


def _paragraph_spans(doc: Any, text_range: Any) -> list[tuple[Any, str, int, int]]:
    """(paragraph, visible text, span start, span end) overlapping *text_range*."""
    text_obj = uno_read(lambda: doc.getText(), None)
    if text_obj is None:
        return []
    deletions = TrackedDeletions(doc)
    collapsed = uno_read(lambda: not text_range.getString(), True)
    spans: list[tuple[Any, str, int, int]] = []
    for para, state in iter_xtext_paragraphs(text_obj, deletions.state_at(text_obj)):
        if not _overlaps(text_obj, para, text_range.getStart(), text_range.getEnd()):
            continue
        ptext = get_string_without_tracked_deletions(para, state)
        if collapsed:
            spans.append((para, ptext, 0, len(ptext)))
            continue
        start_off = _offset_in_paragraph(para, state, text_range.getStart()) if _contains_point(text_obj, para, text_range.getStart()) else 0
        end_off = _offset_in_paragraph(para, state, text_range.getEnd()) if _contains_point(text_obj, para, text_range.getEnd()) else len(ptext)
        spans.append((para, ptext, start_off, end_off))
    return spans


def apply_autocorrect(component_ctx: Any, doc: Any, controller: Any, text_range: Any) -> dict[str, Any]:
    """Run ``.uno:AutoCorrectApply`` on *text_range*, then the word-table fallback."""
    before_spans = _paragraph_spans(doc, text_range)
    before = "\n".join(text for _para, text, _s, _e in before_spans)

    dispatch_changed = False
    if controller is not None:
        with KeepViewSelection(controller):
            uno_read(lambda: controller.select(text_range), None)
            try:
                execute_dispatch(component_ctx, controller, ".uno:AutoCorrectApply")
            except Exception as exc:
                reraise_if_disposed(exc)
                log.debug("autocorrect dispatch failed", exc_info=True)
        after_dispatch = "\n".join(text for _para, text, _s, _e in _paragraph_spans(doc, text_range))
        dispatch_changed = after_dispatch != before

    pairs = load_autocorrect_replacements(autocorrect_directories(component_ctx), _locale_hint(text_range))
    replacements = 0
    if pairs:
        for para, ptext, start_off, end_off in _paragraph_spans(doc, text_range):
            corrected, count = correct_word_span(ptext, pairs, start_off, end_off)
            if count and corrected != ptext:
                replace_preserving_format(doc, para, corrected)
                replacements += count

    after = "\n".join(text for _para, text, _s, _e in _paragraph_spans(doc, text_range))
    return {"before": before, "after": after, "replacements": replacements, "dispatch_changed": dispatch_changed}


class AutocorrectApply(ToolBase):
    """Apply LibreOffice AutoCorrect (word replacements, capitalization) to the selection."""

    name: str | None = "autocorrect_apply"
    description: str = (
        "Apply LibreOffice AutoCorrect to the current Writer selection (the Send-time pinned "
        "selection when the sidebar sent the turn): known typo replacements from LibreOffice's "
        "autocorrect tables plus AutoCorrectApply for capitalization and symbols. Only text "
        "inside the selection changes; with just a caret it applies to the caret's paragraph. "
        "Returns the text before/after and how many word replacements the table made."
    )
    parameters: dict[str, Any] | None = {"type": "object", "properties": {}, "required": []}
    uno_services: list[str] | None = [TEXT_DOCUMENT_SERVICE]
    tier: str = "core"
    is_mutation: bool | None = True

    def execute(self, ctx: ToolContext, **kwargs: Any) -> dict[str, Any]:
        doc = ctx.doc
        pin = ctx.selection_pin
        text_range = pin.range if pin is not None and pin.applies_to(doc) else selection_cursor_snapshot(doc)
        if text_range is None:
            return self._tool_error(_("No Writer text selection to autocorrect. Select text (or place the caret in a paragraph) first."), code="NO_SELECTION")
        controller = uno_read(lambda: doc.getCurrentController(), None)
        try:
            result = apply_autocorrect(ctx.ctx, doc, controller, text_range)
        except Exception as exc:
            reraise_if_disposed(exc)
            log.exception("autocorrect_apply failed")
            return self._tool_error(_("Autocorrect failed: %s") % exc, code="AUTOCORRECT_FAILED")
        return {"status": "ok", **result}
