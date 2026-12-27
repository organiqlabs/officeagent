# Copyright (c) David Berlioz
# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.

"""Document macro (Basic) listing and execution tools.

Macros stored in the document run through ``XScriptProvider``
(``doc.getScriptProvider()``) with document Basic libraries enumerated
from ``doc.BasicLibraries``. Executing a macro is arbitrary code
execution inside LibreOffice with the document's full privileges, so
the guardrails are deliberately narrow:

- Only *document* Basic scripts run: the URI is built here from
  validated identifiers with ``location=document`` hard-coded, so
  application/profile macros and URI smuggling are out of reach.
- Every run requires ``confirm=true`` (the same re-call pattern as the
  destructive Calc deletes); without it nothing executes and the error
  names the exact script that would run.
- Arguments are JSON scalars only (string/number/boolean/null);
  ByRef results come back in the returned ``args`` list.

Python document scripts (``Scripts/python``) are not enumerated or run
by these tools; the venv ``python_run_script`` path remains the way to
execute Python.
"""

from __future__ import annotations

import logging
import re
from typing import Any

from plugin.framework.errors import make_tool_error, reraise_if_disposed, uno_read
from plugin.framework.i18n import _
from plugin.framework.tool import ToolBase, ToolContext

log = logging.getLogger(__name__)

_IDENT_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


def _invalid(message: str) -> dict[str, Any]:
    return make_tool_error(message, code="INVALID_PARAM")


def _basic_libraries(doc: Any) -> Any | None:
    if not hasattr(doc, "BasicLibraries"):
        return None
    return uno_read(lambda: doc.BasicLibraries, None)


def _provider(doc: Any) -> Any | None:
    """The document script provider; its first call can spuriously fail."""
    if not hasattr(doc, "getScriptProvider"):
        return None
    provider = uno_read(lambda: doc.getScriptProvider(), None)
    if provider is None:
        provider = uno_read(lambda: doc.getScriptProvider(), None)
    return provider


def _library_names(libs: Any) -> list[str]:
    return [str(n) for n in uno_read(lambda: list(libs.getElementNames()), [])]


def _module_names(lib: Any) -> list[str]:
    return [str(n) for n in uno_read(lambda: list(lib.getElementNames()), [])]


class MacroList(ToolBase):
    """List Basic libraries and modules stored in the document."""

    name: str | None = "document_macro_list"
    description: str = "List the Basic libraries and their modules stored in this document (document_macro_list). A fresh document may have no libraries yet. Python document scripts are not listed."
    parameters: dict[str, Any] | None = {"type": "object", "properties": {}, "required": []}
    tier: str = "core"
    is_mutation: bool | None = False

    def execute(self, ctx: ToolContext, **kwargs: Any) -> dict[str, Any]:
        libs = _basic_libraries(ctx.doc)
        if libs is None:
            return make_tool_error(_("This document does not expose Basic libraries."), code="MACRO_UNAVAILABLE")
        libraries = []
        for lib_name in _library_names(libs):
            lib = uno_read(lambda n=lib_name: libs.getByName(n), None)
            modules = _module_names(lib) if lib is not None else []
            libraries.append({"name": lib_name, "modules": modules})
        return {"status": "ok", "libraries": libraries}


class MacroRun(ToolBase):
    """Run one document Basic macro by library/module/name."""

    name: str | None = "document_macro_run"
    description: str = (
        "Run a Basic macro stored in this document (library/module/macro, default library Standard). "
        "Requires confirm=true on every call: macros are arbitrary code execution, so without it nothing runs "
        "and the error names the script. Args are JSON scalars; ByRef results return in the `args` field. "
        "Only document Basic macros run (no application/profile macros, no Python document scripts)."
    )
    parameters: dict[str, Any] | None = {
        "type": "object",
        "properties": {
            "library": {"type": "string", "default": "Standard", "description": "Basic library name (default Standard)."},
            "module": {"type": "string", "description": "Basic module name holding the macro."},
            "macro": {"type": "string", "description": "Sub/Function name to run."},
            "args": {"type": "array", "items": {}, "description": "Positional arguments (strings, numbers, booleans, or null)."},
            "confirm": {"type": "boolean", "default": False, "description": "Must be true to run the macro; without it the run is refused and nothing executes."},
        },
        "required": ["module", "macro"],
    }
    tier: str = "core"
    is_mutation: bool | None = True

    def execute(self, ctx: ToolContext, **kwargs: Any) -> dict[str, Any]:
        library = str(kwargs.get("library") or "Standard").strip()
        module = str(kwargs.get("module") or "").strip()
        macro = str(kwargs.get("macro") or "").strip()
        for label, value in (("library", library), ("module", module), ("macro", macro)):
            if not _IDENT_RE.match(value):
                return _invalid(_("%s %r is not a valid Basic identifier.") % (label, value))
        args = kwargs.get("args") or []
        if not isinstance(args, (list, tuple)):
            return _invalid(_("args must be an array of scalars (string, number, boolean, or null)."))
        for arg in args:
            if arg is not None and not isinstance(arg, (str, int, float, bool)):
                return _invalid(_("args must be scalars (string, number, boolean, or null); got %s.") % type(arg).__name__)
        uri = f"vnd.sun.star.script:{library}.{module}.{macro}?language=Basic&location=document"
        if kwargs.get("confirm") is not True:
            return make_tool_error(
                _("Refusing to run macro %s.%s.%s without confirmation. Re-call document_macro_run with confirm=true only if the user wants this macro executed.") % (library, module, macro),
                code="CONFIRMATION_REQUIRED",
            )
        libs = _basic_libraries(ctx.doc)
        if libs is None:
            return make_tool_error(_("This document does not expose Basic libraries."), code="MACRO_UNAVAILABLE")
        if library not in _library_names(libs):
            return make_tool_error(_("No Basic library %r in this document (document_macro_list shows what is stored).") % library, code="MACRO_NOT_FOUND")
        lib = uno_read(lambda: libs.getByName(library), None)
        if lib is None or module not in _module_names(lib):
            return make_tool_error(_("No Basic module %r in library %r (document_macro_list shows what is stored).") % (module, library), code="MACRO_NOT_FOUND")
        provider = _provider(ctx.doc)
        if provider is None:
            return make_tool_error(_("This document does not expose a script provider."), code="MACRO_UNAVAILABLE")
        script = uno_read(lambda: provider.getScript(uri), None)
        if script is None:
            return make_tool_error(_("Could not load script %s.") % uri, code="MACRO_NOT_FOUND")
        try:
            result, _out_indexes, final_args = script.invoke(tuple(args), [], 0)
        except Exception as exc:
            reraise_if_disposed(exc)
            log.exception("document_macro_run failed")
            return make_tool_error(_("Macro %s.%s.%s failed: %s") % (library, module, macro, exc), code="MACRO_EXECUTION_FAILED")
        return {"status": "ok", "script": uri, "result": result, "args": list(final_args)}
