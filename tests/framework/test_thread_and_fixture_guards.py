# WriterAgent - AI Writing Assistant for LibreOffice
# Copyright (c) 2026 KeithCu
#
# SPDX-License-Identifier: GPL-3.0-or-later
"""Guards: no unused pytest fixtures in tests; test-started threads must be joined.

Both are recurring copy-paste mistakes (declared-but-unused ``caplog``/
``monkeypatch``/``tmp_path`` parameters, and threads a test starts but never
joins, silencing failures on the thread). Enforcement is AST-based so the
patterns cannot creep back in scoped test directories.
"""

from __future__ import annotations

import ast
from pathlib import Path

_ROOTS = ("framework", "compute_service", "writer", "draw", "calc", "scripting", "doc")
_REPO_TESTS = Path(__file__).resolve().parents[1]
_FIXTURES = ("caplog", "monkeypatch", "tmp_path")


def _unused_fixtures(tree: ast.AST) -> list[str]:
    found: list[str] = []
    for fn in ast.walk(tree):
        if not isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        args = [a.arg for a in fn.args.args + fn.args.kwonlyargs]
        used = {n.id for n in ast.walk(fn) if isinstance(n, ast.Name)}
        for fixture in _FIXTURES:
            if fixture in args and fixture not in used:
                found.append(f"{fn.name}: unused {fixture}")
    return found


def _unjoined_thread_starts(tree: ast.AST) -> list[str]:
    """test_* functions that start a Thread but never call .join( anywhere in the body."""
    found: list[str] = []
    for fn in ast.walk(tree):
        if not isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)) or not fn.name.startswith("test_"):
            continue
        thread_vars: set[str] = set()
        starts = 0
        for node in ast.walk(fn):
            if isinstance(node, ast.Assign) and isinstance(node.value, ast.Call) and getattr(node.value.func, "attr", None) == "Thread":
                thread_vars.update(t.id for t in node.targets if isinstance(t, ast.Name))
            elif isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
                if node.func.attr == "start" and ((isinstance(node.func.value, ast.Name) and node.func.value.id in thread_vars) or (isinstance(node.func.value, ast.Call) and getattr(node.func.value.func, "attr", None) == "Thread")):
                    starts += 1
        if starts and not any(isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute) and n.func.attr == "join" for n in ast.walk(fn)):
            found.append(f"{fn.name}: starts {starts} thread(s) but never joins")
    return found


def test_no_unused_fixtures_or_unjoined_test_threads() -> None:
    failures: list[str] = []
    for root_name in _ROOTS:
        for path in sorted((_REPO_TESTS / root_name).rglob("*.py")):
            try:
                tree = ast.parse(path.read_text(encoding="utf-8"))
            except (SyntaxError, UnicodeDecodeError):
                continue
            rel = path.relative_to(_REPO_TESTS.parent).as_posix()
            failures.extend(f"{rel}: {item}" for item in _unused_fixtures(tree))
            failures.extend(f"{rel}: {item}" for item in _unjoined_thread_starts(tree))
    assert not failures, "Unused fixtures / unjoined test threads:\n" + "\n".join(failures)
