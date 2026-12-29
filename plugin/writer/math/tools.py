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

import ast
import math
from typing import TYPE_CHECKING, Any

from plugin.doc.compound_undo import WriterCompoundUndo
from plugin.framework.doc_type import TEXT_DOCUMENT_SERVICE
from plugin.framework.i18n import _
from plugin.writer.specialized_base import ToolWriterMathBase, enum_param

from .legacy_texmaths import convert_legacy_graphic, iter_legacy_tex_graphics
from .math_mml_convert import convert_latex_to_starmath, replace_writer_math_formula
from .math_mml_export import MathExportBatch, MathExportResult, iter_writer_math_objects, lookup_math_embed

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
                # Preserved original TeX wins over reconstructing from StarMath.
                converted = MathExportResult(True, hit.source_tex, None) if hit.source_tex else batch.convert_starmath_to_latex(hit.starmath)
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
            replace_writer_math_formula(embed, converted.starmath, source_tex=latex)
        return {"status": "ok", "index": index, "name": embed_name, "starmath": converted.starmath}


class MathLegacyList(ToolWriterMathBase):
    """List legacy TexMaths/OOoLatex equation graphics with their recovered LaTeX."""

    name: str | None = "math_legacy_list"
    is_mutation: bool | None = False
    description: str = "List every legacy TexMaths/OOoLatex equation graphic in the document, in document order: index (for math_legacy_convert), graphic name, source extension, the recovered LaTeX, and display_block. Read-only; conversion to native editable formulas is math_legacy_convert."
    parameters: dict[str, Any] | None = {"type": "object", "properties": {}, "required": []}
    uno_services: list[str] | None = [TEXT_DOCUMENT_SERVICE]

    def execute(self, ctx: ToolContext, **kwargs: Any) -> dict[str, Any]:
        equations: list[dict[str, Any]] = []
        for index, hit in enumerate(iter_legacy_tex_graphics(ctx.doc)):
            equations.append(
                {
                    "index": index,
                    "name": hit.name,
                    "source": hit.tex.source,
                    "latex": hit.tex.latex,
                    "display_block": hit.tex.display_block,
                    "eq_name": hit.tex.eq_name,
                    "graphic_format": hit.tex.graphic_format,
                }
            )
        return {"status": "ok", "count": len(equations), "equations": equations}


class MathLegacyConvert(ToolWriterMathBase):
    """Convert legacy TexMaths/OOoLatex graphics to native editable Math formulas."""

    name: str | None = "math_legacy_convert"
    is_mutation: bool | None = True
    description: str = "Convert legacy TexMaths/OOoLatex equation graphics to native editable LibreOffice Math formulas in place: the recovered LaTeX becomes a real formula object at the graphic's anchor (its paragraph placement is kept) and the graphic is removed. Pick one equation by index or graphic name (from math_legacy_list), or set all=true to convert every legacy graphic; per-equation failures leave that graphic untouched and are reported in results."
    parameters: dict[str, Any] | None = {
        "type": "object",
        "properties": {
            "index": {"type": "integer", "minimum": 0, "description": "0-based legacy equation index from math_legacy_list."},
            "name": {"type": "string", "description": "Graphic object name from math_legacy_list (alternative to index)."},
            "all": {"type": "boolean", "description": "Convert every legacy equation graphic in the document (alternative to index/name)."},
        },
        "required": [],
    }
    uno_services: list[str] | None = [TEXT_DOCUMENT_SERVICE]

    def execute(self, ctx: ToolContext, **kwargs: Any) -> dict[str, Any]:
        index = kwargs.get("index")
        name = kwargs.get("name")
        convert_all = kwargs.get("all") is True
        if (index is not None) + (name is not None) + convert_all != 1:
            return self._tool_error("Pass exactly one of index, name (from math_legacy_list), or all=true.", code="INVALID_PARAM")
        hits = iter_legacy_tex_graphics(ctx.doc)
        if convert_all:
            results: list[dict[str, Any]] = []
            converted = 0
            for hit_index, hit in enumerate(hits):
                res = convert_legacy_graphic(ctx.doc, _uno_ctx(ctx), hit)
                entry: dict[str, Any] = {"index": hit_index, "name": hit.name, "ok": bool(res.ok and res.starmath)}
                if entry["ok"]:
                    converted += 1
                    entry["starmath"] = res.starmath
                else:
                    entry["error"] = res.error_message or "conversion_failed"
                results.append(entry)
            return {"status": "ok", "converted": converted, "failed": len(results) - converted, "results": results}
        if name is not None:
            hit_index = next((i for i, hit in enumerate(hits) if hit.name == str(name)), None)
            if hit_index is None:
                return self._tool_error("No legacy equation graphic named '%s'. Use math_legacy_list to see names and indexes." % name, code="MATH_NOT_FOUND")
        else:
            if isinstance(index, bool) or not isinstance(index, int):
                return self._tool_error("index must be an integer.", code="INVALID_PARAM", parameter="index")
            if not 0 <= index < len(hits):
                return self._tool_error("index %d out of range: the document holds %d legacy equation(s). Use math_legacy_list." % (index, len(hits)), code="INVALID_PARAM", parameter="index")
            hit_index = index
        hit = hits[hit_index]
        res = convert_legacy_graphic(ctx.doc, _uno_ctx(ctx), hit)
        if not res.ok or not res.starmath:
            return self._tool_error("Could not convert legacy equation to a Writer formula: %s" % (res.error_message or "conversion_failed"), code="MATH_CONVERSION_FAILED")
        return {"status": "ok", "index": hit_index, "name": hit.name, "starmath": res.starmath}


_PLOT_FUNCS: dict[str, Any] = {"sqrt": math.sqrt, "abs": abs, "exp": math.exp, "log": math.log, "sin": math.sin, "cos": math.cos, "tan": math.tan}
_PLOT_NAMES = {"x", "pi", "e"}


def _validate_plot_ast(tree: ast.Expression) -> None:
    """Reject every AST node outside the arithmetic whitelist (no attribute/name escapes)."""
    for node in ast.walk(tree):
        if isinstance(node, (ast.Expression, ast.Load, ast.Add, ast.Sub, ast.Mult, ast.Div, ast.Pow, ast.Mod, ast.UAdd, ast.USub)):
            continue
        if isinstance(node, ast.BinOp) and isinstance(node.op, (ast.Add, ast.Sub, ast.Mult, ast.Div, ast.Pow, ast.Mod)):
            continue
        if isinstance(node, ast.UnaryOp) and isinstance(node.op, (ast.UAdd, ast.USub)):
            continue
        if isinstance(node, ast.Constant) and isinstance(node.value, (int, float)) and not isinstance(node.value, bool):
            continue
        if isinstance(node, ast.Name) and (node.id in _PLOT_NAMES or node.id in _PLOT_FUNCS):
            continue
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id in _PLOT_FUNCS and len(node.args) == 1 and not node.keywords:
            continue
        raise ValueError("unsupported expression element: %s" % type(node).__name__)


def _eval_plot_node(node: ast.AST, x: float) -> float:
    if isinstance(node, ast.Expression):
        return _eval_plot_node(node.body, x)
    if isinstance(node, ast.Constant):
        assert isinstance(node.value, (int, float)) and not isinstance(node.value, bool)
        return float(node.value)
    if isinstance(node, ast.Name):
        if node.id == "x":
            return x
        if node.id == "pi":
            return math.pi
        if node.id == "e":
            return math.e
        raise ValueError("unsupported name: %s" % node.id)
    if isinstance(node, ast.BinOp):
        left, right = _eval_plot_node(node.left, x), _eval_plot_node(node.right, x)
        if isinstance(node.op, ast.Add):
            return left + right
        if isinstance(node.op, ast.Sub):
            return left - right
        if isinstance(node.op, ast.Mult):
            return left * right
        if isinstance(node.op, ast.Div):
            return left / right
        if isinstance(node.op, ast.Pow):
            return left**right
        return left % right
    if isinstance(node, ast.UnaryOp):
        value = _eval_plot_node(node.operand, x)
        return -value if isinstance(node.op, ast.USub) else value
    if isinstance(node, ast.Call):
        # _validate_plot_ast already ensured func is a whitelisted Name with one arg.
        func_name = node.func.id if isinstance(node.func, ast.Name) else ""
        return float(_PLOT_FUNCS[func_name](_eval_plot_node(node.args[0], x)))
    raise ValueError("unsupported expression element: %s" % type(node).__name__)


def _plot_points(expression: str, x_min: float, x_max: float, points: int) -> tuple[list[list[float]], int]:
    """Sample *expression* at *points* evenly spaced x values; return (rows, skipped_undefined)."""
    try:
        tree = ast.parse(expression, mode="eval")
    except SyntaxError as exc:
        raise ValueError("could not parse expression: %s" % exc) from exc
    _validate_plot_ast(tree)
    rows: list[list[float]] = []
    skipped = 0
    for i in range(points):
        x = x_min if points == 1 else x_min + (x_max - x_min) * i / (points - 1)
        try:
            y = _eval_plot_node(tree, x)
        except (ArithmeticError, ValueError, OverflowError):
            skipped += 1
            continue
        if not math.isfinite(y):
            skipped += 1
            continue
        rows.append([x, y])
    return rows, skipped


class MathPlot(ToolWriterMathBase):
    """Plot y = expression(x) as a Writer chart from sampled points."""

    name: str | None = "math_plot"
    is_mutation: bool | None = True
    description: str = "Plot a function as a chart in Writer: samples expression at evenly spaced x points between x_min and x_max and creates a line (default) or scatter chart from the samples. Expression syntax is Python arithmetic over x (+ - * / ** %, parentheses, unary -) with sqrt/abs/exp/log/sin/cos/tan and the constants pi and e; anything else is refused. Points where the expression is undefined (division by zero, sqrt of a negative, overflow) are skipped and counted in the result."
    parameters: dict[str, Any] | None = {
        "type": "object",
        "properties": {
            "expression": {"type": "string", "description": "Function of x, e.g. 'x**2' or 'sin(x) / x'."},
            "x_min": {"type": "number", "description": "Left end of the x range."},
            "x_max": {"type": "number", "description": "Right end of the x range (must exceed x_min)."},
            "points": {"type": "integer", "minimum": 2, "maximum": 200, "default": 25, "description": "Number of evenly spaced sample points."},
            "chart_type": enum_param(["line", "scatter"], "Chart type for the plot.", default="line"),
            "title": {"type": "string", "description": "Chart title (default: 'y = <expression>')."},
            "name": {"type": "string", "description": "Chart name (default: generated)."},
        },
        "required": ["expression", "x_min", "x_max"],
    }
    uno_services: list[str] | None = [TEXT_DOCUMENT_SERVICE]

    def execute(self, ctx: ToolContext, **kwargs: Any) -> dict[str, Any]:
        expression = str(kwargs.get("expression") or "").strip()
        if not expression:
            return self._tool_error("expression is required.", code="INVALID_PARAM", parameter="expression")
        try:
            x_min, x_max = float(kwargs["x_min"]), float(kwargs["x_max"])
        except (KeyError, TypeError, ValueError):
            return self._tool_error("x_min and x_max must be numbers.", code="INVALID_PARAM")
        if not (math.isfinite(x_min) and math.isfinite(x_max)) or x_max <= x_min:
            return self._tool_error("x_max must be finite and greater than x_min.", code="INVALID_PARAM")
        points = kwargs.get("points", 25)
        if isinstance(points, bool) or not isinstance(points, int) or not 2 <= points <= 200:
            return self._tool_error("points must be an integer from 2 to 200.", code="INVALID_PARAM", parameter="points")
        try:
            rows, skipped = _plot_points(expression, x_min, x_max, points)
        except ValueError as exc:
            return self._tool_error(str(exc), code="INVALID_PARAM", parameter="expression")
        if not rows:
            return self._tool_error("Expression is undefined at every sampled point in [%s, %s]." % (x_min, x_max), code="INVALID_PARAM", parameter="expression")
        label = str(kwargs.get("title") or "y = %s" % expression)
        # Lazy: cross-app charts helper; a top-level import cycles through plugin.writer __init__.
        from plugin.calc.charts import upsert_chart

        chart_kwargs: dict[str, Any] = {"chart_type": str(kwargs.get("chart_type") or "line"), "headers": ["x", label], "rows": rows, "title": label}
        if kwargs.get("name"):
            chart_kwargs["name"] = kwargs["name"]
        created = upsert_chart(ctx, **chart_kwargs)
        return {**created, "expression": expression, "points": len(rows), "skipped": skipped}
