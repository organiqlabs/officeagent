# WriterAgent - AI Writing Assistant for LibreOffice
# Copyright (c) 2026 KeithCu
#
# SPDX-License-Identifier: GPL-3.0-or-later
"""Convert MathML fragments to LibreOffice StarMath using the Office MathML importer."""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from html import unescape
from typing import Any

import uno

from com.sun.star.text.ControlCharacter import PARAGRAPH_BREAK  # type: ignore
from com.sun.star.text.TextContentAnchorType import AS_CHARACTER

from plugin.doc.compound_undo import WriterCompoundUndo
from plugin.doc.temp_files import with_temp_buffer
from plugin.framework.errors import best_effort, is_disposal, reraise_if_disposed, uno_read
from plugin.framework.i18n import _
from plugin.framework.scratch_writer import close_scratch_document, load_scratch_document
from plugin.framework.uno_context import get_desktop
from plugin.writer.record_changes import insert_recorded_content

log = logging.getLogger("writeragent.writer")


# SO3_SM_CLASSID_60 (include/comphelper/classids.hxx).
MATH_CLSID = "078B7ABA-54FC-457F-8551-6147e776a997"

# com.sun.star.style.ParagraphAdjust (CENTER=3)
PARA_CENTER = 3

MATH_SHAPE_MIN_W_HMM, MATH_SHAPE_MIN_H_HMM = 500, 400
MATH_SHAPE_MAX_W_HMM, MATH_SHAPE_MAX_H_HMM = 120_000, 80_000

_DISPLAY_BLOCK_RE = re.compile(r"\\(?:displaystyle|int|iint|iiint|oint)(?![A-Za-z])")


def latex_display_block(formula: str) -> bool:
    """True when *formula* asks for display style (\\displaystyle or integral operators)."""
    return _DISPLAY_BLOCK_RE.search(formula) is not None


# com.sun.star.embed.EmbedMapUnits (offapi/.../embed/EmbedMapUnits.idl).
# StarMath stores its vis-area in twips (SmMapUnit). Shape units are 1/100 mm.
MAP_ONE_100TH_MM = 0
MAP_ONE_10TH_MM = 1
MAP_ONE_MM = 2
MAP_ONE_CM = 3
MAP_ONE_10TH_INCH = 4
MAP_ONE_100TH_INCH = 5
MAP_ONE_1000TH_INCH = 6
MAP_ONE_PICA = 7
MAP_POINT = 8
MAP_TWIP = 9
# com.sun.star.embed.Aspects.MSOLE_CONTENT
_ASPECT_CONTENT = 1

_HMM_SCALE = {MAP_ONE_100TH_MM: (1, 1), MAP_ONE_10TH_MM: (10, 1), MAP_ONE_MM: (100, 1), MAP_ONE_CM: (1000, 1), MAP_ONE_10TH_INCH: (254, 1), MAP_ONE_100TH_INCH: (254, 10), MAP_ONE_1000TH_INCH: (127, 50), MAP_ONE_PICA: (1270, 3), MAP_POINT: (2540, 72), MAP_TWIP: (2540, 1440)}


def content_size_hmm(sz: Any, map_unit: int = MAP_ONE_100TH_MM) -> tuple[int, int] | None:
    if sz is None:
        return None
    w, h = int(sz.Width), int(sz.Height)
    if w <= 0 or h <= 0:
        return None
    spec = _HMM_SCALE.get(int(map_unit))
    if spec is None:
        return None
    num, den = spec
    return round(w * num / den), round(h * num / den)


def _read_shape_property(shape: Any, name: str) -> Any:
    # Property reads on a closed document raise disposal; re-raise instead of returning None.
    try:
        return getattr(shape, name)
    except Exception as exc:
        if is_disposal(exc):
            raise
        log.debug("read shape property %s via getattr failed", name, exc_info=True)
    getter = getattr(shape, "getPropertyValue", None)
    if callable(getter):
        try:
            return getter(name)
        except Exception as exc:
            if is_disposal(exc):
                raise
            return None
    return None


def try_ole_shape_content_size_hmm(shape: Any) -> tuple[int, int] | None:
    """Formula box in 1/100 mm, or None when UNO has no positive size.

    Reads ``VisibleArea`` (already 1/100 mm, ``svx/source/unodraw/unoshap4.cxx``,
    ``OWN_ATTR_OLE_VISAREA`` / ``Map100thMM``) or the ``EmbeddedObject`` property
    (``svx/source/unodraw/unoprov.cxx``, ``OWN_ATTR_OLE_EMBEDDED_OBJECT``); Draw
    ``OLE2Shape`` has no ``getEmbeddedObject()`` method (unlike Writer
    ``TextEmbeddedObject``). Setting ``Formula`` stores ``SmDocShell::GetSize()``
    as that vis-area (``SmModel::_setPropertyValues``).
    """
    wh = content_size_hmm(_read_shape_property(shape, "VisibleArea"))
    if wh is not None:
        return wh
    try:
        emb = _read_shape_property(shape, "EmbeddedObject")
        if emb is None:
            return None
        if not hasattr(emb, "getVisualAreaSize"):
            emb = emb.queryInterface(uno.getTypeByName("com.sun.star.embed.XVisualObject"))
            if emb is None or not hasattr(emb, "getVisualAreaSize"):
                return None
        sz = emb.getVisualAreaSize(_ASPECT_CONTENT)
        map_unit = emb.getMapUnit(_ASPECT_CONTENT)
        return content_size_hmm(sz, map_unit)
    except Exception as exc:
        if is_disposal(exc):
            raise
        log.debug("math_insert: getVisualAreaSize path failed", exc_info=True)
    return None


def heuristic_size_hmm(formula: str) -> tuple[int, int]:
    """Rough box from formula length when UNO sizing is unavailable."""
    n = max(8, len(formula.strip()))
    # ~550 hmm per 10 chars width, height grows slowly with line breaks
    lines = max(1, formula.count("newline") + formula.count("\n") + 1)
    return n * 55, 800 + lines * 450


def fit_math_shape_size(shape: Any, starmath: str, formula: str) -> tuple[int, int]:
    """Clamped (width, height) in 1/100 mm for a Math shape after its Formula was set."""
    # A real formula can be narrower than the minimum box (a stacked fraction is about
    # 499 x 2069 hmm), so keep the measured pair and clamp each side.
    w, h = try_ole_shape_content_size_hmm(shape) or heuristic_size_hmm(starmath or formula)
    return max(MATH_SHAPE_MIN_W_HMM, min(MATH_SHAPE_MAX_W_HMM, w)), max(MATH_SHAPE_MIN_H_HMM, min(MATH_SHAPE_MAX_H_HMM, h))


def is_math_shape(shape: Any) -> bool:
    """True when *shape* is a Math OLE2Shape (its model carries a ``Formula``)."""
    try:
        model = getattr(shape, "Model", None)
    except Exception as exc:
        reraise_if_disposed(exc)
        return False
    return model is not None and hasattr(model, "Formula")


@dataclass(frozen=True)
class MathConversionResult:
    ok: bool
    starmath: str | None
    error_message: str | None


MATH_ROOT_RE = re.compile(r"(?is)<math[\s>][\s\S]*?</math>")

_MATHML_NS = "http://www.w3.org/1998/Math/MathML"
# Quoted attribute values may hold ">".
_MATH_OPEN_TAG_RE = re.compile(r"<math((?:\"[^\"]*\"|'[^']*'|[^'\">])*)>")
_DEFAULT_XMLNS_RE = re.compile(r"\sxmlns\s*=\s*(?:\"[^\"]*\"|'[^']*')")


def _with_mathml_namespace(root: str) -> str:
    """Set the MathML default namespace on the <math> root.

    HTML treats <math> as MathML whatever xmlns says, but LibreOffice's importer skips children
    outside that namespace (XML_ELEMENT(MATH, ...) in starmath/source/mathml/mathmlimport.cxx)
    and returns an empty formula. Prefixed declarations such as xmlns:xlink stay.
    """
    return _MATH_OPEN_TAG_RE.sub(lambda m: '<math xmlns="%s"%s>' % (_MATHML_NS, _DEFAULT_XMLNS_RE.sub("", m.group(1))), root, count=1)


_STACK_TAG_RE = re.compile(r"<(/?)ms(tack|row)\b([^>]*)>", re.IGNORECASE)


def _mstack_tags_as_mtable(fragment: str) -> str:
    """Rename ``<mstack>``/``<msrow>`` tags to ``<mtable>``/``<mtr>``.

    The MathML importer has no mstack handling and serializes its cells as
    ``newline`` tokens; as a table the same rows arrive as ``matrix{ ... }``,
    which embedded formulas paint true to the stacked layout.
    """
    return _STACK_TAG_RE.sub(lambda m: "<%s%s%s>" % (m.group(1), "mtable" if m.group(2).lower() == "tack" else "mtr", m.group(3)), fragment)


def math_root(fragment: str) -> str | None:
    """Extract a <math>...</math> root element from MathML markup."""
    m = MATH_ROOT_RE.search(fragment)
    return m.group(0) if m else None


# KaTeX and MathJax embed the TeX source in an annotation element; the encoding
# value distinguishes it from other annotations (e.g. presentation MathML).
_TEX_ANNOTATION_RE = re.compile(r"<annotation\b[^>]*?\bencoding\s*=\s*(['\"])application/x-tex\s*\1[^>]*>(.*?)</annotation\s*>", re.IGNORECASE | re.DOTALL)


def extract_tex_annotation(fragment: str) -> str | None:
    """Return the TeX source carried by an ``application/x-tex`` annotation, or None.

    The annotation text is entity-decoded (``&gt;``, ``&#92;`` …) and stripped;
    an empty annotation yields None so callers do not retry with nothing.
    """
    m = _TEX_ANNOTATION_RE.search(fragment)
    if m is None:
        return None
    return unescape(m.group(2)).strip() or None


def exception_message(exc: Exception) -> str:
    """Non-empty diagnostic for UNO / latex2mathml failures (some bridges return ``str(exc)==''``).

    Kept distinct from plugin.framework.errors.resolve_exception_message because
    exception_message always carries the exception type, which names the failing
    layer (latex2mathml, mathml-to-latex, UNO filter).
    """
    name = type(exc).__name__
    raw = getattr(exc, "Message", None) or str(exc)
    text = raw.strip() if isinstance(raw, str) else ""
    return f"{name}: {text}" if text else name


_NEWLINE_WORD_RE = re.compile(r"\bnewline\b")


def _is_single_braced_group(row: str) -> bool:
    """True when *row* is exactly one balanced ``{ ... }`` group."""
    if not row.startswith("{"):
        return False
    depth = 0
    for i, char in enumerate(row):
        if char == "{":
            depth += 1
        elif char == "}":
            depth -= 1
            if depth == 0:
                return i == len(row) - 1
    return False


def _adapt_newline_rows(s: str) -> str:
    """Adapt one brace level's ``newline`` row separators for embedded painting.

    Braced groups are adapted recursively first, so a ``newline`` inside a
    sub-expression (a fraction numerator, say) is handled within its own
    braces instead of breaking out of them. Rows that are each a single
    braced group are real lines and become a StarMath ``stack``; bare-token
    rows are fragments of one flat expression that LO split per direct
    ``<math>`` child, so they rejoin on one line. Empty rows are dropped.
    """
    # Walk atoms: plain text runs (split on newline) and whole braced groups.
    rows: list[list[str]] = [[]]
    i = 0
    text_start = 0
    while i < len(s):
        if s[i] == "{":
            depth = 0
            j = i
            while j < len(s):
                if s[j] == "{":
                    depth += 1
                elif s[j] == "}":
                    depth -= 1
                    if depth == 0:
                        break
                j += 1
            if j >= len(s):
                break  # unbalanced "{": the rest stays one text run
            for k, part in enumerate(_NEWLINE_WORD_RE.split(s[text_start:i])):
                if k:
                    rows.append([])
                rows[-1].append(part)
            rows[-1].append("{" + _adapt_newline_rows(s[i + 1 : j]) + "}")
            i = j + 1
            text_start = i
        else:
            i += 1
    for k, part in enumerate(_NEWLINE_WORD_RE.split(s[text_start:])):
        if k:
            rows.append([])
        rows[-1].append(part)
    row_texts = [r for r in ("".join(parts).strip() for parts in rows) if r]
    if len(row_texts) <= 1:
        return "".join("".join(parts) for parts in rows)
    if all(_is_single_braced_group(row) for row in row_texts):
        return "stack { " + " # ".join(row_texts) + " }"
    return " ".join(row_texts)


def adapt_starmath_for_writer_embed(starmath: str) -> str:
    """Adapt LibreOffice StarMath so Writer/Draw embedded formulas paint multi-line.

    LibreOffice's MathML importer builds a root ``SmTableNode`` (lines as rows;
    see ``starmath/source/mathml/mathmlimport.cxx`` → ``SmXMLDocContext_Impl``)
    for fragments whose ``<math>`` root holds several direct children, and for
    ``<mstack>``. ``SmNodeToTextVisitor`` (``visitors.cxx``) serializes those
    rows with the StarMath **operator** spelled ``newline`` between them.

    That token is legitimate in standalone LibreOffice Math, but **embedded**
    formulas paint each ``newline`` node as a missing-glyph placeholder on the
    page (the rows collapse onto one line around red ``?`` glyphs), while the
    Math editor still shows the word ``newline`` in the command text. Users
    never authored those rows; they come from LO's internal representation.

    Policy, per brace level: rows that are each one braced group are real
    lines (LO emits one ``{ ... }`` group per direct ``<mrow>`` child of the
    ``<math>`` root) and become a StarMath ``stack { row # row }``, which
    embedded formulas paint as true multi-line centered rows. Bare-token
    rows are fragments of a single flat expression (LO also splits those per
    direct child) and rejoin on one line. An ``<mtable>`` needs no
    adaptation — the importer already emits ``matrix{ ... }`` — and passes
    through untouched, as does any formula without ``newline`` tokens.
    """
    return re.sub(r" {2,}", " ", _adapt_newline_rows(starmath)).strip()


_CHEM_ARROWS = (("<->", r"\leftrightarrow"), ("->", r"\rightarrow"), ("=>", r"\Rightarrow"))
_CHEM_CHARGE_RE = re.compile(r"\^\{(?P<braced>[^{}]*)\}|\^(?P<plain>[0-9]*[+-]|[+-]+|[0-9]+)")


def _chem_inner_to_latex(inner: str) -> str:
    """mhchem ``\\ce{...}`` body → plain TeX scripts latex2mathml renders as msub/msup.

    Covers the common mhchem subset: element symbols, digit subscripts after an element or
    closing paren, charges (``^{2-}``, ``^-``, ``^3+``) attached to the preceding element or
    subscript group, and the ``->`` / ``=>`` / ``<->`` arrows. State symbols like ``(aq)``
    pass through as ordinary parenthesized letters.
    """
    res: str = ""
    i = 0
    while i < len(inner):
        arrow = next((tex for plain, tex in _CHEM_ARROWS if inner.startswith(plain, i)), None)
        if arrow is not None:
            res += arrow
            i += len(next(plain for plain, tex in _CHEM_ARROWS if tex == arrow))
            continue
        char = inner[i]
        if char.isdigit():
            j = i
            while j < len(inner) and inner[j].isdigit():
                j += 1
            digits = inner[i:j]
            res += "_{%s}" % digits if res and (res[-1].isalpha() or res[-1] == ")") else digits
            i = j
            continue
        if char == "^":
            match = _CHEM_CHARGE_RE.match(inner, i)
            if match is None:
                res += char
                i += 1
                continue
            spec = match.group("braced") if match.group("braced") is not None else match.group("plain")
            element = re.search(r"([A-Z][a-z]|[A-Za-z])$", res)
            if element is not None and not res.endswith("}"):
                # Wrap the element so the charge sits over both letters (Fe^{3+}), like mhchem.
                res = res[: element.start()] + r"\mathrm{" + element.group(1) + "}" + "^{%s}" % spec
            else:
                res += "^{%s}" % spec
            i = match.end()
            continue
        res += char
        i += 1
    return res


def expand_chemistry_notation(latex: str) -> str:
    """Replace every mhchem ``\\ce{...}`` group in *latex* with its plain-TeX expansion.

    Text outside ``\\ce{...}`` is untouched; an unbalanced ``\\ce{`` passes through for the
    converter to reject visibly rather than guessing.
    """
    out: list[str] = []
    i = 0
    while i < len(latex):
        start = latex.find(r"\ce{", i)
        if start == -1:
            out.append(latex[i:])
            break
        out.append(latex[i:start])
        depth = 0
        j = start + 3
        while j < len(latex):
            if latex[j] == "{":
                depth += 1
            elif latex[j] == "}":
                depth -= 1
                if depth == 0:
                    break
            j += 1
        if j >= len(latex) or depth != 0:
            out.append(latex[start:])
            break
        out.append(_chem_inner_to_latex(latex[start + 4 : j]))
        i = j + 1
    return "".join(out)


_ALIGNED_ENV_RE = re.compile(r"\\(begin|end)\{(?:aligned|align|gather|gathered)\*?\}")
_ROW_GAP_RE = re.compile(r"\\\\\s*\[[^\]]*\]")


def _tex_aligned_envs_to_matrix(latex: str) -> str:
    """Rewrite aligned-family environments to ``matrix`` for ``latex2mathml``.

    The vendor converter has no ``aligned``/``align``/``gather`` handling: it
    renders the environment name as literal letters and misparses the rows, so
    aligned equations fail conversion or come back garbled. ``matrix`` is the
    same rows-and-cells structure and converts cleanly, at the cost of the
    align-point column alignment (cells arrive centered). The optional row
    gap (``\\\\[4pt]``) is dropped so it does not become cell content.
    """
    if "\\begin{" not in latex:
        return latex
    latex = _ROW_GAP_RE.sub(r"\\\\", latex)
    return _ALIGNED_ENV_RE.sub(lambda m: "\\begin{matrix}" if m.group(1) == "begin" else "\\end{matrix}", latex)


def convert_latex_to_starmath(ctx: Any, latex: str, *, display_block: bool = False) -> MathConversionResult:
    """Convert LaTeX to StarMath via ``latex2mathml`` then :func:`convert_mathml_to_starmath`."""
    trimmed = _tex_aligned_envs_to_matrix(expand_chemistry_notation(latex.strip()))
    if not trimmed:
        return MathConversionResult(False, None, "empty_latex")
    # latex2mathml is a vendor package copied into plugin/lib at build time; a missing
    # copy is reported as latex2mathml_import instead of failing this module's import.
    try:
        from latex2mathml.converter import convert as latex2mathml_convert
    except ImportError as exc:
        return MathConversionResult(False, None, f"latex2mathml_import:{exc}")
    display_mode = "block" if display_block else "inline"
    try:
        mathml = latex2mathml_convert(trimmed, display=display_mode)
    except Exception as exc:
        log.debug("latex2mathml convert failed: %s", exc, exc_info=True)
        return MathConversionResult(False, None, exception_message(exc))
    mathml_stripped = mathml.strip()
    if not mathml_stripped:
        return MathConversionResult(False, None, "latex2mathml_empty_output")
    return convert_mathml_to_starmath(ctx, mathml_stripped, _allow_tex_annotation_retry=False)


def _is_display_mathml(fragment: str) -> bool:
    """True when the ``<math>`` root carries ``display="block"`` (KaTeX/MathJax display mode)."""
    m = _MATH_OPEN_TAG_RE.search(fragment)
    return m is not None and re.search(r"\bdisplay\s*=\s*(['\"])block\1", m.group(1), re.IGNORECASE) is not None


def convert_mathml_to_starmath(ctx: Any, mathml_fragment: str, *, _allow_tex_annotation_retry: bool = True) -> MathConversionResult:
    """Convert a MathML fragment to StarMath, falling back to its TeX annotation.

    KaTeX/MathJax output carries the TeX source in an ``application/x-tex``
    annotation. When LibreOffice cannot import the presentation MathML, that
    TeX is converted through the LaTeX path instead of failing; a fragment
    without such an annotation keeps the original MathML error. The
    ``_allow_tex_annotation_retry=False`` form is for the LaTeX path itself,
    whose generated MathML must not recurse into another annotation retry.
    """
    res = _convert_mathml_via_libreoffice(ctx, mathml_fragment)
    if res.ok or not _allow_tex_annotation_retry:
        return res
    root = math_root(mathml_fragment)
    tex = extract_tex_annotation(root) if root is not None else None
    if tex is None:
        return res
    retry = convert_latex_to_starmath(ctx, tex, display_block=_is_display_mathml(root or ""))
    if retry.ok:
        log.debug("MathML import failed (%s); converted the application/x-tex annotation %r instead", res.error_message, tex[:80])
        return retry
    original = res.error_message or "mathml_failed"
    retry_error = retry.error_message or "annotation_retry_failed"
    return MathConversionResult(False, None, f"{original}; annotation_x_tex_retry_failed: {retry_error}")


def _convert_mathml_via_libreoffice(ctx: Any, mathml_fragment: str) -> MathConversionResult:
    """Load a MathML document in LibreOffice Math and read the ``Formula`` string.

    *mathml_fragment* should be a well-formed ``<math>...</math>`` subtree (may
    include an XML declaration — not required).
    """
    if not mathml_fragment:
        return MathConversionResult(False, None, "empty_mathml")
    root = math_root(mathml_fragment)
    if not root:
        return MathConversionResult(False, None, "not_math_root")

    payload = '<?xml version="1.0" encoding="UTF-8"?>\n' + _with_mathml_namespace(_mstack_tags_as_mtable(root))
    try:
        with with_temp_buffer(content=payload, ext=".mml") as (_path, url):
            desktop = get_desktop(ctx)
            doc = load_scratch_document(desktop, url)
            if doc is None:
                return MathConversionResult(False, None, "load_returned_none")
            try:
                adapted = adapt_starmath_for_writer_embed(doc.getPropertyValue("Formula").strip())
                # A <semantics> wrapper holding only an annotation (no presentation
                # content) yields "{ }" rather than an empty string, so that exact
                # result counts as empty here instead of inserting an empty formula.
                if not adapted or adapted == "{ }":
                    return MathConversionResult(False, None, "empty_formula_property: LibreOffice Math opened the file but returned no formula text (unsupported or invalid MathML for this build).")
                return MathConversionResult(True, adapted, None)
            finally:
                best_effort(lambda: close_scratch_document(doc), "math doc close")
    except Exception as exc:
        log.debug("convert_mathml_to_starmath failed: %s", exc, exc_info=True)
        return MathConversionResult(False, None, exception_message(exc))


SOURCE_TEX_TITLE_PREFIX = "WA-TeX:"


def read_math_source_tex(embed: Any) -> str | None:
    """Original TeX preserved on *embed* at insert/replace time, or None.

    The embed's ``Title`` property carries the provenance (the storage
    TexMaths uses for its LaTeX source, and the one shape property that
    round-trips through .odt save/reload). Only a ``WA-TeX:``-prefixed Title
    counts as provenance; a user-set title is not ours to read as TeX.
    """
    title = uno_read(lambda: embed.getPropertyValue("Title"), "")
    if isinstance(title, str) and title.startswith(SOURCE_TEX_TITLE_PREFIX):
        return title[len(SOURCE_TEX_TITLE_PREFIX) :].strip() or None
    return None


def set_math_source_tex(embed: Any, tex: str | None) -> None:
    """Store *tex* as the embed's preserved source TeX; None/empty clears it.

    A non-prefixed (user-set) Title is never overwritten or cleared. Storage
    is best-effort: provenance must not fail the insert it annotates.
    """
    current = uno_read(lambda: embed.getPropertyValue("Title"), "")
    if isinstance(current, str) and current and not current.startswith(SOURCE_TEX_TITLE_PREFIX):
        return
    clean = (tex or "").strip()
    value = SOURCE_TEX_TITLE_PREFIX + clean if clean else ""
    best_effort(lambda: embed.setPropertyValue("Title", value), "math source tex store")


def insert_writer_math_formula(model: Any, cursor: Any, starmath: str, *, display_block: bool, source_tex: str | None = None) -> None:
    """Insert a Writer formula object at *cursor* and leave the cursor after it.

    *display_block*: surround the object with paragraph breaks so it occupies
    its own paragraph (display-style math); the formula paragraph is centered
    and the following paragraph keeps its previous alignment. *source_tex*
    is the original TeX/MathML annotation preserved on the embed for later
    export and edit rounds (see :func:`read_math_source_tex`).
    """
    # The cursor's own text: a formula in a frame, cell or header goes into that text, not the body.
    text = cursor.getText()
    # The break below copies this value into the new paragraph; restore it after
    # the second break so the text after the formula keeps its own alignment.
    para_adjust = cursor.getPropertyValue("ParaAdjust") if display_block else None
    # The breaks, alignment writes, object insert and formula write are separate undo actions;
    # group them so one Ctrl+Z removes the formula in every review mode.
    with WriterCompoundUndo(model, _("OfficeAgent: Insert formula")):
        # insertControlCharacter already advances past the display-block paragraph break;
        # an extra goRight(1) mid-paragraph consumes the next character and splits the
        # following run ("AAA|BBB" → "AAA" / "B[F]" / "BB" instead of "AAA" / "[F]" / "BBB").
        if display_block:
            text.insertControlCharacter(cursor, PARAGRAPH_BREAK, False)
            cursor.setPropertyValue("ParaAdjust", PARA_CENTER)

        embed = model.createInstance("com.sun.star.text.TextEmbeddedObject")
        embed.CLSID = MATH_CLSID
        embed.AnchorType = AS_CHARACTER
        insert_recorded_content(model, text, cursor, embed)

        inner = embed.getEmbeddedObject()
        inner.Formula = starmath
        set_math_source_tex(embed, source_tex)

        if display_block:
            text.insertControlCharacter(cursor, PARAGRAPH_BREAK, False)
            cursor.setPropertyValue("ParaAdjust", para_adjust)


def _math_inner(embed: Any) -> Any:
    return embed.getEmbeddedObject()


def replace_writer_math_formula(embed: Any, starmath: str, *, source_tex: str | None = None) -> None:
    """Set StarMath on an existing Writer formula object.

    Must not insert a second embed or paragraph breaks: doing that while the
    OLE is selected is a native LibreOffice crash (no Python traceback).
    *source_tex* replaces the preserved original TeX (None clears it, so a
    content change never leaves stale provenance behind).
    """
    clean = starmath.strip()
    if not clean:
        raise ValueError("empty_starmath")
    inner = _math_inner(embed)
    if inner is None or not hasattr(inner, "Formula"):
        raise ValueError("not_a_formula_object")
    inner.Formula = clean
    set_math_source_tex(embed, source_tex)
