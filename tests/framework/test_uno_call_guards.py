# WriterAgent - AI Writing Assistant for LibreOffice
# Copyright (c) 2026 KeithCu
#
# SPDX-License-Identifier: GPL-3.0-or-later
"""UNO call guards: typed sequences, the sanctioned component-context fallback,
no pytest in UNO tests, and plugin modules must ship in a bundle.

Recurring PyUNO mistakes, all silent or late:

- Writing a sequence property (``[]string``, FilterData, …) as a plain Python
  tuple via ``setPropertyValue``: PyUNO either silently drops it (PDF
  FilterData) or raises ``IllegalArgumentException`` (``ListSource``,
  ``MasterFields``). Sequence values must travel as typed ``uno.Any`` through
  ``uno.invoke`` (``plugin.framework.uno_context.uno_any``).
- Calling ``uno.getComponentContext()`` outside the sanctioned fallback: it can
  return a different context than the extension's (see ``uno_context.get_ctx``).
- Importing ``pytest`` in a ``*_uno.py`` test: those run under LibreOffice's
  embedded Python, which has no pytest, so the module fails to load. Use plain
  asserts (``pytest.approx``/``importorskip`` belong in pytest-run tests only).
- Adding a ``plugin/`` module that an allowlist bundle (LibrePy/Harper/
  compute) needs but that is not listed there: the per-bundle import-closure
  guards already catch imported misses, but a file-listed-only module (e.g.
  a new ``plugin/framework/*.py`` helper imported by a listed file) ships in
  the OfficeAgent whole tree while missing from the allowlist bundle. The
  sweep below requires every module to be either shipped by some bundle or
  dev-only, so a new file must be consciously placed.
"""

from __future__ import annotations

import ast
import sys
from pathlib import Path

_REPO = Path(__file__).resolve().parents[2]
_PLUGIN = _REPO / "plugin"
_TESTS = _REPO / "tests"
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


def test_no_pytest_import_in_uno_tests() -> None:
    failures: list[str] = []
    for path in sorted(_TESTS.rglob("*_uno.py")):
        try:
            tree = ast.parse(path.read_text(encoding="utf-8"))
        except (SyntaxError, UnicodeDecodeError):
            continue
        rel = path.relative_to(_REPO).as_posix()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    if alias.name == "pytest" or alias.name.startswith("pytest."):
                        failures.append(f"{rel}:{node.lineno}: `import {alias.name}` in a UNO test; LibreOffice Python has no pytest — use plain asserts")
            elif isinstance(node, ast.ImportFrom) and node.module and (node.module == "pytest" or node.module.startswith("pytest.")):
                failures.append(f"{rel}:{node.lineno}: `from {node.module} import ...` in a UNO test; LibreOffice Python has no pytest — use plain asserts")
    assert not failures, "pytest imports in UNO tests:\n" + "\n".join(failures)


# Dev-only trees that ship in no bundle by design (with_tests=False drops them):
# plugin/testing/ (test harness) and plugin/tests/ (in-tree tests). The
# debug-only modules below ship in dev builds only and are stripped from
# release trees (scripts/strip_code.py DEBUG_ONLY_PLUGIN_MODULES), so they are
# exempt by exact path.
_DEV_ONLY_TREES = frozenset({"plugin/testing", "plugin/tests"})
_DEV_ONLY_MODULES = frozenset(
    {
        "plugin/testing_runner.py",
        "plugin/chatbot/sidebar_test_hooks.py",
        "plugin/chatbot/debug_hooks/__init__.py",
        "plugin/chatbot/debug_hooks/common.py",
        "plugin/chatbot/debug_hooks/fake_stt.py",
        "plugin/chatbot/debug_hooks/fake_tts.py",
        "plugin/chatbot/debug_hooks/fake_vision.py",
        "plugin/chatbot/debug_hooks/registry.py",
        "plugin/framework/eval_config_overrides.py",
    }
)


def test_every_plugin_module_is_shipped_or_dev_only() -> None:
    """Every plugin/*.py must ship in some bundle or be dev-only.

    The OfficeAgent collector ships whole trees, so any new module passes
    there automatically — the allowlist bundles (LibrePy/Harper/compute) are
    where a new file-listed module (``model_lru.py`` class) silently drops
    out. The per-bundle import-closure guards catch modules imported by
    listed files; this sweep additionally forces every module to be
    consciously shipped or consciously dev-only, so a new file cannot drift
    into an allowlist bundle's consumers without being listed.
    """
    if str(_REPO) not in sys.path:
        sys.path.insert(0, str(_REPO))
    from scripts.build_compute_bundle import collect_compute_plugin_paths
    from scripts.build_oxt import collect_files, get_always_include_plugin
    from scripts.libreharper_bundle_paths import collect_libreharper_plugin_paths
    from scripts.librepy_bundle_paths import collect_librepy_plugin_paths

    shipped: set[str] = set()
    for rel in collect_files(str(_REPO), get_always_include_plugin(str(_REPO)), with_tests=False):
        if rel.endswith(".py"):
            shipped.add(rel.removesuffix(".py").replace("/", ".").removesuffix(".__init__"))
    for collector in (collect_compute_plugin_paths, collect_libreharper_plugin_paths, collect_librepy_plugin_paths):
        for rel in collector(str(_REPO)):
            if rel.endswith(".py"):
                shipped.add(rel.removesuffix(".py").replace("/", ".").removesuffix(".__init__"))

    failures: list[str] = []
    for path in sorted(_PLUGIN.rglob("*.py")):
        parts = path.relative_to(_REPO).with_suffix("").parts
        if any(part in _SKIP_DIRS for part in parts):
            continue
        rel = path.relative_to(_REPO).as_posix()
        if rel in _DEV_ONLY_MODULES or any(rel == tree or rel.startswith(f"{tree}/") for tree in _DEV_ONLY_TREES):
            continue
        dotted = ".".join(parts)
        if dotted.endswith(".__init__"):
            dotted = dotted[: -len(".__init__")]
        if dotted not in shipped:
            failures.append(
                f"{rel} ({dotted}): not shipped by any bundle (OfficeAgent tree, LIBREPY_PLUGIN_FILES, LIBREHARPER_PLUGIN_FILES, COMPUTE_PLUGIN_FILES) and not dev-only; add it to the bundle allowlist that ships its package, register it as debug-only in scripts/strip_code.py, or delete it"
            )
    assert not failures, "Unshipped plugin modules:\n" + "\n".join(failures)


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
