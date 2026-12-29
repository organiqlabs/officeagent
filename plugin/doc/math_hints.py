# WriterAgent - AI Writing Assistant for LibreOffice
# Copyright (c) 2026 KeithCu
#
# SPDX-License-Identifier: GPL-3.0-or-later
"""Per-document math hints stored in document UserDefinedProperties.

This is the TexMathsPreamble idea reduced to model-facing hints (not a LaTeX
preamble engine): a short free-text note such as "use \\bm{} for bold vectors"
that travels with the document file and is included in the chat document
context. Storage is the document's UserDefinedProperties property bag
(``OfficeAgentMathHints``), which persists across save/reload in .odt.
"""

from __future__ import annotations

from typing import Any

from plugin.framework.errors import uno_read

MATH_HINTS_PROPERTY = "OfficeAgentMathHints"
MAX_MATH_HINTS_CHARS = 500


def _user_defined_properties(doc: Any) -> Any | None:
    props = uno_read(lambda: doc.getDocumentProperties(), None)
    if props is None:
        return None
    return uno_read(lambda: props.UserDefinedProperties, None)


def _has_property(udp: Any) -> bool:
    return bool(uno_read(lambda: udp.getPropertySetInfo().hasPropertyByName(MATH_HINTS_PROPERTY), False))


def read_math_hints(doc: Any) -> str | None:
    """Stored math hints for *doc*, stripped, or None when unset/empty."""
    udp = _user_defined_properties(doc)
    if udp is None or not _has_property(udp):
        return None
    value = uno_read(lambda: udp.getPropertyValue(MATH_HINTS_PROPERTY), "")
    text = str(value or "").strip()
    return text or None


def write_math_hints(doc: Any, hints: str | None) -> str | None:
    """Store *hints* (stripped) on *doc*; None/empty removes the property. Returns what is stored."""
    udp = _user_defined_properties(doc)
    if udp is None:
        return None
    clean = (hints or "").strip()
    if not clean:
        if _has_property(udp):
            udp.removeProperty(MATH_HINTS_PROPERTY)
        return None
    if not _has_property(udp):
        udp.addProperty(MATH_HINTS_PROPERTY, 0, "")
    udp.setPropertyValue(MATH_HINTS_PROPERTY, clean)
    return clean
