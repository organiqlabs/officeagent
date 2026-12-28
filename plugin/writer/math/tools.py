# WriterAgent - AI Writing Assistant for LibreOffice
# Copyright (c) 2026 KeithCu
#
# SPDX-License-Identifier: GPL-3.0-or-later
"""Math tools: list Writer formula objects and replace one in place (math domain).

Listing reuses the export walker (``iter_writer_math_objects``) so indexes here
match ``document_to_content`` order; replacement sets ``Formula`` on the existing
embedded object via ``replace_writer_math_formula`` — never a second embed.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from plugin.doc.compound_undo import WriterCompoundUndo
from plugin.framework.doc_type import TEXT_DOCUMENT_SERVICE
from plugin.framework.i18n import _
from plugin.writer.specialized_base import ToolWriterMathBase

from .math_mml_convert import convert_latex_to_starmath, replace_writer_math_formula
from .math_mml_export import MathExportBatch, iter_writer_math_objects, lookup_math_embed

if TYPE_CHECKING:
    from plugin.framework.tool import ToolContext


def _uno_ctx(ctx: Any) -> Any:
    """Component context for the conversion helpers (they take the raw UNO ctx, not ToolContext)."""
    return getattr(ctx, "ctx", ctx)


class MathList(ToolWriterMathBase):
    """List Writer Math formula objects with their StarMath and TeX forms."""

    name: str | None = "math_list"
    is_mutation: bool | None = False
    description: str = "List every LibreOffice Math formula object in the document, in document order: index (for math_replace), embed name, display_block, the authoritative StarMath command string, and its LaTeX form (latex_error when conversion failed). Read-only."
    parameters: dict[str, Any] | None = {"type": "object", "properties": {}, "required": []}
    uno_services: list[str] | None = [TEXT_DOCUMENT_SERVICE]

    def execute(self, ctx: ToolContext, **kwargs: Any) -> dict[str, Any]:
        hits = iter_writer_math_objects(ctx.doc)
        formulas: list[dict[str, Any]] = []
        with MathExportBatch(_uno_ctx(ctx)) as batch:
            for index, hit in enumerate(hits):
                converted = batch.convert_starmath_to_latex(hit.starmath)
                entry: dict[str, Any] = {"index": index, "name": hit.embed_name, "display_block": hit.display_block, "starmath": hit.starmath, "latex": converted.latex if converted.ok else None}
                if not converted.ok:
                    entry["latex_error"] = converted.error_message
                formulas.append(entry)
        return {"status": "ok", "count": len(formulas), "formulas": formulas}


class MathReplace(ToolWriterMathBase):
    """Replace one Writer formula object's content in place from new LaTeX."""

    name: str | None = "math_replace"
    is_mutation: bool | None = True
    description: str = "Replace the content of ONE existing Math formula object in place. Identify it by index (from math_list) or by embed name — exactly one. latex is the new TeX (delimiters optional; mhchem \\ce{...} expands automatically). The object, its paragraph and inline/display placement stay; only its Formula changes."
    parameters: dict[str, Any] | None = {
        "type": "object",
        "properties": {
            "index": {"type": "integer", "minimum": 0, "description": "0-based formula index from math_list."},
            "name": {"type": "string", "description": "Embedded-object name from math_list (alternative to index)."},
            "latex": {"type": "string", "description": "New formula as LaTeX, e.g. 'x^2 + y^2' or '\\ce{H2O}'. No $ delimiters needed."},
        },
        "required": ["latex"],
    }
    uno_services: list[str] | None = [TEXT_DOCUMENT_SERVICE]

    def execute(self, ctx: ToolContext, **kwargs: Any) -> dict[str, Any]:
        latex = str(kwargs.get("latex") or "").strip()
        if not latex:
            return self._tool_error("latex is required.", code="INVALID_PARAM", parameter="latex")
        index = kwargs.get("index")
        name = kwargs.get("name")
        if (index is None) == (name is None):
            return self._tool_error("Pass exactly one of index or name (from math_list).", code="INVALID_PARAM")
        hits = iter_writer_math_objects(ctx.doc)
        display_block = False
        embed_name: str | None = None
        if name is not None:
            embed = lookup_math_embed(ctx.doc, str(name))
            if embed is None:
                return self._tool_error("No Math formula named '%s'. Use math_list to see names and indexes." % name, code="MATH_NOT_FOUND")
            index = next((i for i, hit in enumerate(hits) if hit.embed_name == str(name)), None)
            if index is not None:
                display_block = hits[index].display_block
            embed_name = str(name)
        else:
            if isinstance(index, bool) or not isinstance(index, int):
                return self._tool_error("index must be an integer.", code="INVALID_PARAM", parameter="index")
            if not 0 <= index < len(hits):
                return self._tool_error("index %d out of range: the document holds %d formula(s). Use math_list." % (index, len(hits)), code="INVALID_PARAM", parameter="index")
            embed = hits[index].embed
            display_block = hits[index].display_block
            embed_name = hits[index].embed_name
            if embed is None:
                return self._tool_error("Formula %d has no embedded object to replace." % index, code="MATH_NOT_FOUND")
        converted = convert_latex_to_starmath(_uno_ctx(ctx), latex, display_block=display_block)
        if not converted.ok or not converted.starmath:
            return self._tool_error("Could not convert LaTeX to a Writer formula: %s" % (converted.error_message or "conversion_failed"), code="MATH_CONVERSION_FAILED")
        with WriterCompoundUndo(ctx.doc, _("OfficeAgent: Replace formula")):
            replace_writer_math_formula(embed, converted.starmath)
        return {"status": "ok", "index": index, "name": embed_name, "starmath": converted.starmath}
