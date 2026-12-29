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

Python document scripts (``Scripts/python``) run through the same
provider with the same guardrails (``document_script_list`` /
``document_script_run``): only ``location=document`` scripts run, every
run requires ``confirm=true``, and args are JSON scalars.

Deliberately not offered, probed on LibreOffice 26.8.4.1:

- JavaScript document scripts: no JavaScript script provider exists on
  this build (``getScript`` raises ``ScriptFrameworkErrorException``).
- Document event hooks: the model has no ``Events`` property; document
  event bindings live in document settings, not a scriptable property.
- Custom functions / add-ins / extensions: application-level deployment
  (add-in registration, extension manager), not document-scoped tools.
"""

from __future__ import annotations

import ast
import logging
import os
import re
import tempfile
import zipfile
from typing import Any

from plugin.framework.errors import make_tool_error, reraise_if_disposed, uno_read
from plugin.framework.i18n import _
from plugin.framework.tool import ToolBase, ToolContext
from plugin.framework.uno_context import create_property_value
from plugin.framework.url_utils import path_to_file_url

log = logging.getLogger(__name__)

_IDENT_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


def _invalid(message: str) -> dict[str, Any]:
    return make_tool_error(message, code="INVALID_PARAM")


def _scalar_args(kwargs: Any) -> tuple[list[Any] | None, dict[str, Any] | None]:
    """JSON-scalar positional args shared by the Basic and Python runners."""
    args = kwargs.get("args") or []
    if not isinstance(args, (list, tuple)):
        return None, _invalid(_("args must be an array of scalars (string, number, boolean, or null)."))
    for arg in args:
        if arg is not None and not isinstance(arg, (str, int, float, bool)):
            return None, _invalid(_("args must be scalars (string, number, boolean, or null); got %s.") % type(arg).__name__)
    return list(args), None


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
    description: str = "List the Basic libraries and their modules stored in this document (document_macro_list). A fresh document may have no libraries yet. Python document scripts are document_script_list."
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
        "Only document Basic macros run (no application/profile macros; Python document scripts are document_script_run)."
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
        args, args_err = _scalar_args(kwargs)
        if args_err is not None:
            return args_err
        assert args is not None
        uri = f"vnd.sun.star.script:{library}.{module}.{macro}?language=Basic&location=document"
        if kwargs.get("confirm") is not True:
            return make_tool_error(_("Refusing to run macro %s.%s.%s without confirmation. Re-call document_macro_run with confirm=true only if the user wants this macro executed.") % (library, module, macro), code="CONFIRMATION_REQUIRED")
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


_SCRIPT_FILE_RE = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9_.-]*\.py$")
_SCRIPT_READ_CAP = 262144


def _python_storage_chain(doc: Any) -> tuple[Any, Any, Any] | None:
    """(root storage, Scripts, Scripts/python) for *doc*, or None when it stores no scripts.

    Callers must keep the whole tuple alive while using the python element: releasing a
    parent storage proxy can dispose the child element (PyUNO reference counting).
    """
    storage = uno_read(lambda: doc.getDocumentStorage(), None)
    if storage is None:
        return None
    scripts = uno_read(lambda: storage.openStorageElement("Scripts", 0), None)
    if scripts is None:
        return None
    pyscripts = uno_read(lambda: scripts.openStorageElement("python", 0), None)
    if pyscripts is None:
        return None
    return storage, scripts, pyscripts


def _python_script_files(doc: Any) -> list[str]:
    chain = _python_storage_chain(doc)
    if chain is None:
        return []
    pyscripts = chain[2]
    return sorted(str(n) for n in uno_read(lambda: list(pyscripts.getElementNames()), []) if str(n).endswith(".py"))


def _script_sources(doc: Any, filenames: list[str]) -> dict[str, str]:
    """Script sources read from a temporary storeToURL copy of the document package.

    Storage stream readback (``readBytes``/``readSomeBytes`` sequence out-params) is not
    usable from this PyUNO build (``CannotConvertException: Type 20``), so the package
    copy is the reliable read path; the live document is not modified or moved.
    """
    if not filenames:
        return {}
    fd, tmp_path = tempfile.mkstemp(prefix="wa-docscripts-", suffix=".zip")
    os.close(fd)
    try:
        doc.storeToURL(path_to_file_url(tmp_path), (create_property_value("Overwrite", True),))
        out: dict[str, str] = {}
        with zipfile.ZipFile(tmp_path) as zf:
            infos = {info.filename: info for info in zf.infolist()}
            for filename in filenames:
                info = infos.get(f"Scripts/python/{filename}")
                if info is not None and info.file_size <= _SCRIPT_READ_CAP:
                    out[filename] = zf.read(info).decode("utf-8", "replace")
        return out
    except Exception as exc:
        reraise_if_disposed(exc)
        log.debug("document_script_list: could not read script sources from a package copy", exc_info=True)
        return {}
    finally:
        try:
            os.unlink(tmp_path)
        except OSError:
            pass


def _python_functions(source: str) -> list[str]:
    """Top-level function names in *source*; [] when it does not parse."""
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return []
    return [node.name for node in tree.body if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))]


class DocumentScriptList(ToolBase):
    """List Python script files stored in the document with their functions."""

    name: str | None = "document_script_list"
    description: str = "List the Python document scripts stored in this document (Scripts/python/*.py) with each file's top-level function names (the functions document_script_run can call). A document without embedded Python scripts returns an empty list. Basic macros are document_macro_list; JavaScript document scripts are not offered (no JavaScript script provider on this build)."
    parameters: dict[str, Any] | None = {"type": "object", "properties": {}, "required": []}
    tier: str = "core"
    is_mutation: bool | None = False

    def execute(self, ctx: ToolContext, **kwargs: Any) -> dict[str, Any]:
        filenames = _python_script_files(ctx.doc)
        sources = _script_sources(ctx.doc, filenames)
        scripts = [{"script": filename, "functions": _python_functions(sources.get(filename, ""))} for filename in filenames]
        return {"status": "ok", "scripts": scripts}


class DocumentScriptRun(ToolBase):
    """Run one document Python script function by file and name."""

    name: str | None = "document_script_run"
    description: str = (
        "Run a Python function stored in this document (Scripts/python/<script>), through the document script provider with location=document hard-coded. "
        "Requires confirm=true on every call: document scripts are arbitrary code execution, so without it nothing runs and the error names the script. "
        "Args are JSON scalars; ByRef results return in the `args` field. Basic macros are document_macro_run."
    )
    parameters: dict[str, Any] | None = {
        "type": "object",
        "properties": {
            "script": {"type": "string", "description": "Python script file name stored in the document, e.g. 'probe.py' (from document_script_list)."},
            "function": {"type": "string", "description": "Top-level function name to run."},
            "args": {"type": "array", "items": {}, "description": "Positional arguments (strings, numbers, booleans, or null)."},
            "confirm": {"type": "boolean", "default": False, "description": "Must be true to run the script; without it the run is refused and nothing executes."},
        },
        "required": ["script", "function"],
    }
    tier: str = "core"
    is_mutation: bool | None = True

    def execute(self, ctx: ToolContext, **kwargs: Any) -> dict[str, Any]:
        script_name = str(kwargs.get("script") or "").strip()
        function = str(kwargs.get("function") or "").strip()
        if not _SCRIPT_FILE_RE.match(script_name) or ".." in script_name:
            return _invalid(_("script %r is not a valid document Python file name (e.g. 'probe.py').") % script_name)
        if not _IDENT_RE.match(function):
            return _invalid(_("function %r is not a valid Python identifier.") % function)
        args, args_err = _scalar_args(kwargs)
        if args_err is not None:
            return args_err
        assert args is not None
        uri = f"vnd.sun.star.script:{script_name}${function}?language=Python&location=document"
        if kwargs.get("confirm") is not True:
            return make_tool_error(_("Refusing to run document script %s.%s without confirmation. Re-call document_script_run with confirm=true only if the user wants this script executed.") % (script_name, function), code="CONFIRMATION_REQUIRED")
        if script_name not in _python_script_files(ctx.doc):
            return make_tool_error(_("No Python script %r stored in this document (document_script_list shows what is stored).") % script_name, code="SCRIPT_NOT_FOUND")
        provider = _provider(ctx.doc)
        if provider is None:
            return make_tool_error(_("This document does not expose a script provider."), code="MACRO_UNAVAILABLE")
        script = uno_read(lambda: provider.getScript(uri), None)
        if script is None:
            return make_tool_error(_("Could not load script %s.") % uri, code="SCRIPT_NOT_FOUND")
        try:
            result, _out_indexes, final_args = script.invoke(tuple(args), [], 0)
        except Exception as exc:
            reraise_if_disposed(exc)
            log.exception("document_script_run failed")
            return make_tool_error(_("Script %s.%s failed: %s") % (script_name, function, exc), code="SCRIPT_EXECUTION_FAILED")
        return {"status": "ok", "script": uri, "result": result, "args": list(final_args)}
