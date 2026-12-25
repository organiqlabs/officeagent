# WriterAgent - AI Writing Assistant for LibreOffice
# Copyright (c) 2026 KeithCu
#
# SPDX-License-Identifier: GPL-3.0-or-later
"""Runner CLI parsing and suite/filter selector logic (pure; options passed in)."""

from __future__ import annotations

import argparse
import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Dict, List

from plugin.testing.shards import UNO_SHARD_COUNT

if TYPE_CHECKING:
    from collections.abc import Sequence


@dataclass
class RunOptions:
    """CLI flags and filters for one harness invocation."""

    # Suite/function substring or packet/case CLI filter tokens.
    filters: list[str] = field(default_factory=list)
    exact_function_names: list[str] = field(default_factory=list)
    soak_repeat: int = 1
    show_window: bool = False
    use_user_profile: bool = False
    # 1-based ``--shard`` from ``UNO_SHARD_COUNT``; 0 runs every suite file.
    shard: int = 0


# Named Draw pairs for ``--pair`` / ``make test-uno-soak PAIR=…`` (same office).
_SOAK_PAIRS: Dict[str, List[str]] = {
    "tree-math": ["test_get_draw_tree", "test_insert_math_draw"],
    "dup-move": [
        "test_duplicate_slide_copies_shapes",
        "test_duplicate_rename_move_slide",
    ],
}


def expand_soak_pair(name: str) -> List[str]:
    """Return ``test_*`` names for a Draw soak pair alias, or empty if unknown."""
    return list(_SOAK_PAIRS.get(str(name).strip().lower(), ()))


def _is_case_id(token: str) -> bool:
    """True for packet case ids like ``f3a``, ``b1a``, ``e9`` (not a lone packet letter)."""
    if len(token) < 2 or not token[0].isalpha():
        return False
    i = 1
    if not token[1].isdigit():
        return False
    while i < len(token) and token[i].isdigit():
        i += 1
    if i == len(token):
        return True
    return i == len(token) - 1 and token[i].isalpha()


def _parse_dotted_selector(token: str) -> tuple[str, list[str]] | None:
    """Parse tests/dir/test_foo.func1,func2 or tests/dir/test_foo.py.func1,func2.

    Returns (file path with .py, function names), or None for a whole-file
    ``*.py`` path or an older packet/name filter.
    """
    tok = token.replace("\\", "/")
    if ".py." in tok:
        left, right = tok.split(".py.", 1)
        funcs = [part for part in right.split(",") if part]
        if not left or not funcs:
            return None
        return f"{left}.py", funcs
    if tok.endswith(".py"):
        return None
    if "/" in tok:
        dir_part, base = tok.rsplit("/", 1)
    else:
        dir_part, base = "", tok
    if "." not in base:
        return None
    stem, rest = base.split(".", 1)
    funcs = [part for part in rest.split(",") if part]
    if not stem or not funcs:
        return None
    path = f"{dir_part}/{stem}.py" if dir_part else f"{stem}.py"
    return path, funcs


def _paths_refer_to_same_uno_file(full_path: str, file_token: str) -> bool:
    """True if file_token (a *.py path or basename) names full_path."""
    norm = os.path.normpath(full_path.replace("\\", "/")).replace("\\", "/")
    tok = os.path.normpath(file_token.replace("\\", "/")).replace("\\", "/")
    if not tok.endswith(".py"):
        return False
    if os.path.basename(norm) != os.path.basename(tok):
        return False
    if os.path.isabs(tok):
        return os.path.normcase(norm) == os.path.normcase(tok)
    if "/" not in tok:
        return True
    return norm.endswith("/" + tok) or norm.endswith(tok)


def _dotted_functions_for(full_path: str, filters: Sequence[str]) -> list[str] | None:
    """Function names from dotted selectors that target full_path, else None."""
    if not full_path:
        return None
    names: list[str] = []
    found = False
    for token in filters:
        parsed = _parse_dotted_selector(token)
        if parsed is None:
            continue
        file_tok, funcs = parsed
        if _paths_refer_to_same_uno_file(full_path, file_tok):
            found = True
            names.extend(funcs)
    if not found:
        return None
    return names


def _tests_named(basename: str, candidates: Sequence[str]) -> list[str]:
    """Return candidate paths whose basename equals *basename*."""
    return [path for path in candidates if os.path.basename(path) == basename]


def _bare_name_error(basename: str, hits: Sequence[str], repo_root: str) -> str:
    """Error for a bare test_foo.py / test_foo.func selector under tests/."""
    if not hits:
        return f"no test file named {basename} under tests/"
    listed = "\n".join(
        f"  {os.path.relpath(path, repo_root)}" for path in sorted(hits)
    )
    return f"{basename} matches more than one file; pass a path:\n{listed}"


def _expand_bare_test_filters(
    filters: Sequence[str],
    candidates: Sequence[str],
    repo_root: str,
) -> tuple[list[str], str | None]:
    """Resolve bare test_foo, test_foo.py, and test_foo.func1,func2 under tests/.

    Path selectors are left unchanged. A bare stem with no matching file is
    left unchanged so older function-name filters still work. 2+ file hits
    always return an error asking for a path.
    """
    expanded: list[str] = []
    for token in filters:
        parsed = _parse_dotted_selector(token)
        if parsed is not None:
            file_tok, funcs = parsed
            norm_tok = file_tok.replace("\\", "/")
            if "/" in norm_tok or os.path.isabs(file_tok):
                expanded.append(token)
                continue
            hits = _tests_named(os.path.basename(file_tok), candidates)
            if len(hits) != 1:
                return [], _bare_name_error(os.path.basename(file_tok), hits, repo_root)
            hit = hits[0]
            stem = hit[:-3] if hit.endswith(".py") else hit
            expanded.append(f"{stem}.{','.join(funcs)}")
            continue
        tok = token.replace("\\", "/")
        if tok.endswith(".py") and "/" not in tok and not os.path.isabs(token):
            hits = _tests_named(os.path.basename(tok), candidates)
            if len(hits) != 1:
                return [], _bare_name_error(os.path.basename(tok), hits, repo_root)
            expanded.append(hits[0])
            continue
        if "/" not in tok and "." not in tok:
            hits = _tests_named(f"{tok}.py", candidates)
            if len(hits) > 1:
                return [], _bare_name_error(f"{tok}.py", hits, repo_root)
            if len(hits) == 1:
                expanded.append(hits[0])
                continue
        expanded.append(token)
    return expanded, None


def _test_function_filters(filters: Sequence[str]) -> list[str]:
    """Return CLI tokens that select tests (packet letter, case id, or ``test_*``).

    Skips path / ``*_uno`` module tokens. Packet letters are single A–Z;
    case ids are ``f3a`` / ``e9`` / ``r1``-style; full names start with ``test_``.
    """
    names: list[str] = []
    for token in filters:
        if _parse_dotted_selector(token) is not None:
            continue
        if "/" in token or "\\" in token or token.endswith(".py"):
            continue
        if token.endswith("_uno"):
            continue
        if token.startswith("test_"):
            names.append(token)
        elif len(token) == 1 and token.isalpha():
            names.append(token)
        elif _is_case_id(token.lower()):
            names.append(token)
    return names


def _function_name_matches(name: str, filters: Sequence[str]) -> bool:
    """True if ``name`` matches any packet letter, case id, or ``test_*`` filter.

    Packet ``F`` matches ``test_f18_…`` / ``test_f3a_…`` but not ``test_foo``.
    Case ``f1`` matches ``test_f1_…`` but not ``test_f10_…``.
    Full ``test_*`` tokens match exact name or a prefix ending at ``_``.
    """
    for token in filters:
        t = token.strip()
        if not t:
            continue
        if len(t) == 1 and t.isalpha():
            prefix = f"test_{t.lower()}"
            if name.startswith(prefix) and len(name) > len(prefix) and name[len(prefix)].isdigit():
                return True
            continue
        if t.startswith("test_"):
            if name == t:
                return True
            if name.startswith(t) and len(name) > len(t) and name[len(t)] == "_":
                return True
            continue
        low = t.lower()
        if _is_case_id(low):
            if name == f"test_{low}" or name.startswith(f"test_{low}_"):
                return True
    return False


def _module_matches_filters(full_path: str, filters: Sequence[str]) -> bool:
    """True if this UNO file should load given CLI filters (path or test selector)."""
    if not filters:
        return True
    if any(
        (parsed := _parse_dotted_selector(token)) is not None
        and _paths_refer_to_same_uno_file(full_path, parsed[0])
        for token in filters
    ):
        return True
    func_filters = _test_function_filters(filters)
    path_filters = [f for f in filters if f not in func_filters]
    norm_full_path = full_path.replace("\\", "/")
    if any(token.replace("\\", "/") in norm_full_path for token in path_filters):
        return True
    if not func_filters:
        return False
    try:
        source = Path(full_path).read_text(encoding="utf-8")
    except OSError:
        return False
    for def_name in re.findall(r"(?m)^\s*def (test_\w*)", source):
        if _function_name_matches(def_name, func_filters):
            return True
    return False

# Only these modules run under ``--user-profile`` (and they are skipped otherwise).
_USER_PROFILE_ONLY_UNO = frozenset(
    {
        "test_mock_llm_sidebar_uno.py",
        "test_mock_llm_peer_sidebar_uno.py",
    }
)

# Product-video scenes (make demo-video). Never load under make test / test-uno /
# test-mock-sidebar: setup raises SkipTest without WRITERAGENT_DEMO=1, and the
# Demo UNO modules skip without WRITERAGENT_DEMO=1—that skip must not count as failure.
_DEMO_ONLY_UNO = frozenset({"test_demo_video_uno.py"})

# uno-probe.sh copies throwaway probes into tests/_wa_probe_<tag>/ during a run
# and refuses to run them directly (uno-probe.sh:71-72). Shared with
# scripts/test_incremental.py so neither test-bot nor full-suite discovery sweeps
# up a sibling probe's temporary copy unless a CLI filter explicitly names it.
PROBE_DIR_PREFIX = "_wa_probe_"


def _parse_cli_args(argv: Sequence[str], options: RunOptions) -> list[str]:
    """Split runner flags from suite filters.

    Mirror ``--user-profile`` into ``WRITERAGENT_UNO_USER_PROFILE`` as well.

    ``--repeat N`` (or ``WRITERAGENT_UNO_SOAK``) re-runs selected suites in the
    same soffice process to stress native-doc open/close. ``--pair tree-math``
    / ``dup-move`` expands to the two Draw tests that historically sandwich a
    URP death. See ``docs/framework/uno-test-lifecycle.md``.
    """
    options.soak_repeat = 1
    options.exact_function_names = []
    options.show_window = False
    options.use_user_profile = False

    parser = argparse.ArgumentParser(prog="plugin.testing_runner", allow_abbrev=False)
    parser.add_argument("--visible", "--show-window", action="store_true", dest="show_window")
    parser.add_argument("--user-profile", action="store_true")
    parser.add_argument("--repeat", type=int, default=None)
    parser.add_argument("--pair", default=None)
    parser.add_argument("--shard", type=int, choices=range(1, UNO_SHARD_COUNT + 1), default=0)
    known, filters = parser.parse_known_args(list(argv))
    options.shard = known.shard

    if known.show_window:
        options.show_window = True
    if known.user_profile:
        options.use_user_profile = True
        options.show_window = True
        os.environ["WRITERAGENT_UNO_USER_PROFILE"] = "1"
    if known.repeat is not None:
        options.soak_repeat = max(1, known.repeat)
    else:
        raw = os.environ.get("WRITERAGENT_UNO_SOAK")
        if raw:
            try:
                options.soak_repeat = max(1, int(raw))
            except ValueError:
                pass
    if known.pair is not None:
        names = expand_soak_pair(known.pair)
        if names:
            filters.extend(names)
            options.exact_function_names = list(names)
        else:
            filters.append(str(known.pair))
    if os.environ.get("WRITERAGENT_UNO_USER_PROFILE") == "1":
        options.use_user_profile = True
        options.show_window = True
    # UNO runs use a throwaway profile but inherit the real D-Bus session; disable
    # the OS keystore so tests do not write keys into the developer's login keyring.
    if not options.use_user_profile:
        os.environ.setdefault("WRITERAGENT_KEYSTORE", "0")
    return filters
