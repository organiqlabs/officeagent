# WriterAgent - AI Writing Assistant for LibreOffice
# Copyright (c) 2026 KeithCu
#
# SPDX-License-Identifier: GPL-3.0-or-later
"""Detect and read legacy TexMaths / OOoLatex equation graphics in Writer.

TexMaths (and its predecessor OOoLatex) renders equations as PNG/SVG graphics
and stores the LaTeX source on the graphic so the macro can re-edit it. The
storage layout lives in ``TexMathsTools.xba`` (``ReadAttributes`` /
``SetAttributes``, TexMaths 0.52): older graphics carry a ``TexMathsArgs`` or
``OOoLatexArgs`` entry in the shape's ``UserDefinedAttributes``; current ones
set ``Title = "TexMaths"`` and pack the arguments into ``Description`` as
``size§type§code§format§dpi§transparency§name`` (6 fields before the name
existed, 3 fields before v0.39). This module mirrors that reader exactly, so
documents authored with either extension expose their original LaTeX here.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from plugin.framework.errors import uno_read

_ARG_SEP = "§"
_TEXMATHS_TITLE = "TexMaths"
_UDA_KEYS = (("TexMathsArgs", "texmaths"), ("OOoLatexArgs", "ooolatex"))


@dataclass(frozen=True)
class LegacyTexMath:
    """LaTeX source recovered from one legacy equation graphic."""

    latex: str
    display_block: bool
    source: str  # "texmaths" (Title/UDA) or "ooolatex" (UDA)
    eq_name: str | None = None
    graphic_format: str | None = None


@dataclass(frozen=True)
class LegacyGraphicHit:
    """One legacy equation graphic in a Writer document."""

    name: str | None
    graphic: Any
    tex: LegacyTexMath


def parse_texmaths_args(args: str) -> tuple[str, bool, str | None, str | None] | None:
    """Parse a TexMaths argument string into ``(latex, display_block, name, format)``.

    Mirrors the macro's field-count dispatch: 3 fields (pre-v0.39:
    size/type/code), 6 fields (+ name absent), or 7 fields (+ name). Any
    other field count, or an empty code field, is not a TexMaths payload.
    """
    fields = args.split(_ARG_SEP)
    if len(fields) not in (3, 6, 7):
        return None
    latex = fields[2].strip()
    if not latex:
        return None
    graphic_format = fields[3].strip() or None if len(fields) >= 6 else None
    eq_name = fields[6].strip() or None if len(fields) == 7 else None
    return latex, fields[1].strip().lower() == "display", eq_name, graphic_format


def _uda_value(uda: Any, key: str) -> str | None:
    """String value of one UserDefinedAttributes entry (PropertyValue or raw), or None."""
    if uda is None or not uno_read(lambda: uda.hasByName(key), False):
        return None
    entry = uno_read(lambda: uda.getByName(key), None)
    value = getattr(entry, "Value", entry)
    return str(value) if isinstance(value, str) and value else None


def read_legacy_tex(shape: Any) -> LegacyTexMath | None:
    """Recover the LaTeX source stored on *shape* by TexMaths/OOoLatex, or None.

    Lookup order mirrors ``ReadAttributes``: ``TexMathsArgs``, then
    ``OOoLatexArgs``, then Title/Description.
    """
    uda = uno_read(lambda: shape.getPropertyValue("UserDefinedAttributes"), None)
    for key, source in _UDA_KEYS:
        raw = _uda_value(uda, key)
        if raw:
            parsed = parse_texmaths_args(raw)
            if parsed is not None:
                latex, display_block, eq_name, graphic_format = parsed
                return LegacyTexMath(latex=latex, display_block=display_block, source=source, eq_name=eq_name, graphic_format=graphic_format)
    if uno_read(lambda: shape.getPropertyValue("Title"), "") == _TEXMATHS_TITLE:
        raw = uno_read(lambda: shape.getPropertyValue("Description"), "")
        if isinstance(raw, str) and raw:
            parsed = parse_texmaths_args(raw)
            if parsed is not None:
                latex, display_block, eq_name, graphic_format = parsed
                return LegacyTexMath(latex=latex, display_block=display_block, source="texmaths", eq_name=eq_name, graphic_format=graphic_format)
    return None


def iter_legacy_tex_graphics(doc: Any) -> list[LegacyGraphicHit]:
    """Every graphic in *doc* carrying TexMaths/OOoLatex metadata, in name order."""
    container = uno_read(lambda: doc.getGraphicObjects(), None)
    if container is None:
        return []
    names: list[Any] = uno_read(lambda: list(container.getElementNames()), [])
    hits: list[LegacyGraphicHit] = []
    for name in names:
        graphic = uno_read(lambda n=name: container.getByName(n), None)
        if graphic is None:
            continue
        tex = read_legacy_tex(graphic)
        if tex is not None:
            hits.append(LegacyGraphicHit(name=str(name), graphic=graphic, tex=tex))
    return hits


__all__ = ["LegacyGraphicHit", "LegacyTexMath", "iter_legacy_tex_graphics", "parse_texmaths_args", "read_legacy_tex"]
