# WriterAgent - AI Writing Assistant for LibreOffice
# Copyright (c) 2026 KeithCu
#
# SPDX-License-Identifier: GPL-3.0-or-later
"""UNO call guards: typed sequences and the sanctioned component-context fallback.

Two recurring PyUNO mistakes, both silent or late:

- Writing a sequence property (``[]string``, FilterData, …) as a plain Python
  tuple via ``setPropertyValue``: PyUNO either silently drops it (PDF
  FilterData) or raises ``IllegalArgumentException`` (``ListSource``,
  ``MasterFields``). Sequence values must travel as typed ``uno.Any`` through
  ``uno.invoke`` (``plugin.framework.uno_context.uno_any``).
- Calling ``uno.getComponentContext()`` outside the sanctioned fallback: it can
  return a different context than the extension's (see ``uno_context.get_ctx``).
"""

from __future__ import annotations

import ast
from pathlib import Path

_PLUGIN = Path(__file__).resolve().parents[2] / "plugin"
_SKIP_DIRS = {"lib", "contrib"}

# The only sanctioned getComponentContext() call sites: the get_ctx fallback itself
# and the UNO test harness. Everything else must use get_ctx()/ctx from the caller.
_GETCOMPONENTCTX_ALLOWLIST: dict[str, set[str]] = {"plugin/framework/uno_context.py": {"get_ctx"}, "plugin/testing_runner.py": {"_uno_resolver_for_local_ctx"}}


def _call_name(node: ast.Call) -> str:
    func = node.func
    if isinstance(func, ast.Attribute):
        return func.attr
    return ""


def _enclosing_function(parents: dict[ast.AST, ast.AST], node: ast.AST) -> str:
    cur: ast.AST = node
    while cur in parents:
        cur = parents[cur]
        if isinstance(cur, (ast.FunctionDef, ast.AsyncFunctionDef)):
            return cur.name
    return "<module>"


def test_no_plain_tuple_sequence_property_writes() -> None:
    failures: list[str] = []
    for path in sorted(_PLUGIN.rglob("*.py")):
        if any(part in _SKIP_DIRS for part in path.relative_to(_PLUGIN).parts):
            continue
        try:
            tree = ast.parse(path.read_text(encoding="utf-8"))
        except (SyntaxError, UnicodeDecodeError):
            continue
        rel = path.relative_to(_PLUGIN.parent).as_posix()
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call) or _call_name(node) != "setPropertyValue":
                continue
            if len(node.args) == 2 and isinstance(node.args[1], ast.Tuple):
                failures.append(f"{rel}:{node.lineno}: setPropertyValue with a plain tuple value; sequence properties need a typed uno.Any via uno.invoke (uno_any)")
    assert not failures, "Plain-tuple sequence writes:\n" + "\n".join(failures)


def test_get_component_context_only_in_sanctioned_fallback() -> None:
    failures: list[str] = []
    for path in sorted(_PLUGIN.rglob("*.py")):
        if any(part in _SKIP_DIRS for part in path.relative_to(_PLUGIN).parts):
            continue
        try:
            tree = ast.parse(path.read_text(encoding="utf-8"))
        except (SyntaxError, UnicodeDecodeError):
            continue
        rel = path.relative_to(_PLUGIN.parent).as_posix()
        parents = {child: parent for parent in ast.walk(tree) for child in ast.iter_child_nodes(parent)}
        for node in ast.walk(tree):
            if isinstance(node, ast.Call) and _call_name(node) == "getComponentContext":
                fn = _enclosing_function(parents, node)
                if fn not in _GETCOMPONENTCTX_ALLOWLIST.get(rel, set()):
                    failures.append(f"{rel}:{node.lineno}: uno.getComponentContext() in {fn}(); use get_ctx() or the caller's ctx")
    assert not failures, "Unsanctioned getComponentContext() calls:\n" + "\n".join(failures)
