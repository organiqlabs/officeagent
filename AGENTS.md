# AGENTS.md — Context for AI Assistants

**Assume the reader knows nothing about this project.** This file lists global **invariants** and **easy mistakes**. Everything else lives in [`docs/repo-map.md`](docs/repo-map.md) and the linked docs—open those when changing behavior. (Hermes truncates context files at 20,000 characters; keep invariants here and catalogs in `docs/repo-map.md`.)

**Translations:** OfficeAgent extracts and translates strings itself (`make extract-strings`; `locales/*.pot` is generated at build). Wrap new user-facing strings in `_()` (`from plugin.framework.i18n import _`), and never use `_` as a variable name (use `_idx`). Agents and subprocesses **must not translate UI strings**, fill `msgstr` values, or edit `.po`/`.pot` catalogs.

**Docs:** After any nontrivial change, **update documentation**. Prefer the **topic doc** under `docs/`; touch `AGENTS.md` only when the change affects many areas or global rules.

**Complexity:** This codebase is complicated for its size. When asked to build a feature, always find the approach using the **least amount of code** and complexity, reusing or refactoring existing functions. Include technical-debt reductions in your plan when you spot them.

---

## Tests

New features and bugfixes **must include tests**.

- **No change-detector tests:** Do not assert on prompt or tool-description prose, log text, static config or catalog constants, removed-feature lists, signatures/exports already enforced by type checkers, or exact mock call order/choreography, unless the test cites a real bug. Keep structural guards (section order, uniqueness, routing) and bug-regression tests.
- **Tests must pin the change:** A test must fail if the production line it pins is reverted (a test that passes on origin/main is not a test). No wall-clock asserts (`elapsed <`). Join every thread a test starts.
- **Unit:** `tests/`, pytest, when logic can be mocked. Match the source module name (e.g. `foo.py` -> `test_foo.py`) and add new cases to the matching `test_` file.
- **UNO / LibreOffice:** Collocated `*_uno.py` files run by `testing_runner.py` (not pytest; GitHub CI runs them on every PR)—use `@native_test`, `@setup`, `@teardown`; test functions take `ctx`. Follow the same module-matching rule (`foo.py` -> `test_foo_uno.py`).
- **Enumerations:** All `XEnumeration` walks (portions, paragraphs, annotations, desktop components) must use `enum_has_more` (`plugin/framework/uno_context.py`) because `not enum.hasMoreElements()` does not terminate on mock objects.
- **Execution Policy (the one testing rule):** **Do not run tests or `make typecheck` before starting work** unless you need failure output to understand a bug; assume the tree is already green. After edits, run `make typecheck`, then run `make test-bot` once (it runs only the changed tests and filename-matched modules), in the foreground. If anything fails, fix it and rerun only the failing tests until they pass (see **Running single tests** below); never rerun `make test-bot` or the whole suite after that, not even as a final check before committing. CI runs the full suite. uno-probe.sh also runs throwaway probes at any time, including before you write code.
- **Long-running commands:** This dev machine runs Arch Linux. For commands whose duration is unknown (`make test-bot`, `~/Desktop/Python/wa-pipeline-scripts/uno-probe.sh`, `make test`, `make release`, and other UNO round trips), run them in the foreground with stdout and stderr teed or redirected to a log file, and wait for the process to exit (or `wait` on its PID). Never use `sleep` loops or a long fixed sleep to wait for completion.
- **Running single tests** (from the worktree root):
  - Unit test: `.venv/bin/python -m pytest tests/test_foo.py::test_bar` (a test in a class: `tests/test_foo.py::TestFoo::test_bar`). Several at once: list each `file::test`, or add `-k "bar or baz"` to a file.
  - UNO test, same syntax: `~/Desktop/Python/wa-pipeline-scripts/uno-probe.sh test_foo_uno.py::test_bar` runs only that test; `uno-probe.sh test_foo_uno.py::test_bar,test_baz` runs several in one LibreOffice start; `uno-probe.sh test_foo_uno.py` runs the whole file. The file name alone is enough (the unique `tests/**/test_foo_uno.py` is found); pass a path like `tests/writer/test_foo_uno.py::test_bar` only when the name is not unique. Never use `make test-uno` for this.
- **No second tree for main:** Don't make a second worktree or copy of origin/main to re-run tests on it. If origin/main must come in, merge it on this branch and let CI test the merged result; don't re-run tests just because main moved.
- **Inspect UNO directly:** When unsure of UNO API behavior, do not guess or add speculative fallbacks—write a throwaway `@native_test` probe (see `tests/chatbot/test_hamburger_menu_uno.py` as an example) and run only that file against an isolated LibreOffice (`~/Desktop/Python/wa-pipeline-scripts/uno-probe.sh <file>`; if the probe is absent, `.venv/bin/python plugin/testing_runner.py <file>`). Probes check LibreOffice behaviour; they are not a substitute for CI's UNO run. Never run `lo-kill`, `pkill`/`killall` soffice, or start soffice directly.

---

## Comments

Explain the code that is here **now** for a reader who does not know this project (two or three short sentences where needed; avoid cryptic one-liners).

- **No “what went wrong” boilerplate:** No “this used to…”, “previously…”, “Bugfix:”, or postmortems. Stating in present tense what would break if the code were absent is fine.
- **Rewrite comments whole.** When changing a comment, replace the full sentence; never leave half of the old one beside the new one.
- **Upstream quirks:** When matching LibreOffice / UNO / upstream behavior, **cite the exact source** (file + line or function).

---

## Project overview

**OfficeAgent** is a LibreOffice extension (Python + UNO) for Writer, Calc, and Draw (Impress paths where registered).

**Python:** Dev/tooling **3.11+** (`pyproject.toml` `requires-python`), with `.venv` pinned to **3.14** (`.python-version`). Extension runtime is whatever LibreOffice bundles (often older)—**shipped code under `plugin/` must not rely on stdlib newer than that runtime.**

**Environment:** Use `.venv/bin/python` or the make targets for tests and checks. Use `~/Desktop/Python/venv` only to run NumPy-based code. Don't create venvs or install packages; if something's missing, say so.

**LibreOffice source:** `~/Desktop/libreoffice` (sw/ Writer, sc/ Calc, sd/ and svx/ Draw and Impress, offapi/ UNO IDL). A slightly older checkout is fine. Cite file:function for claims about LibreOffice or UNO behaviour; verify with `uno-probe.sh` (see Tests).

---

## Essential commands

| Command                                | When to use                                                                                                                                                                                           |
| -------------------------------------- | ----------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `make typecheck`                       | Run after edits, with targeted tests, before each commit (incremental; `CI=true` or `TYPECHECK_FULL=1` for full). Details: [docs/framework/type-checking.md](docs/framework/type-checking.md)         |
| `make format` / `make format-check`    | Apply/verify the formatting SSOT (ruff format for Python, bun fmt for JS/TS/CSS/HTML/JSON/YAML/MD). Details: [docs/framework/formatting.md](docs/framework/formatting.md)                             |
| `make test`                            | Incremental typecheck + pytest + UNO tests, for a human run before release work; agents use `make typecheck` plus `make test-bot`.                                                                    |
| `make build`                           | Produce `build/OfficeAgent.oxt` only (no install).                                                                                                                                                    |
| `make deploy`                          | Build + install OfficeAgent OXT + launch LibreOffice (all apps available in that process; add `writer/calc/draw/impress/math` to launch a specific app). **Restart LibreOffice** to load a new build. |
| `make build-core` / `make deploy-core` | LibrePy OXT only (`build/LibrePy.oxt`); `deploy-core` **removes OfficeAgent**.                                                                                                                        |
| `make eval-ab SUITE=...`               | Test a prompt change (`calc`, `writer`, `draw`, `all`, `string`, `lo`).                                                                                                                               |

---

## Cross-cutting invariants

- **Use the extension’s `self.ctx`, not `uno.getComponentContext()`.** Package info, dialogs, and Calc chat context lookups must use the component context the extension/panel was given.
- **Never block the UI thread or hold SolarMutex across I/O.** Stream on a worker and drain on the UI thread; see [docs/framework/streaming-and-threading.md](docs/framework/streaming-and-threading.md).
- **Do not start raw threads for background work.** Use `run_in_background` (pass `dedicated=True` for servers, infinite loops, and jobs another thread will `join()`) and `AsyncProcess` for long subprocesses ([docs/framework/threading.md](docs/framework/threading.md)). Wrap document-model access at boundaries with `guard_uno`, and use `ToolContext.get_ctx()` rather than raw `self.ctx` ([docs/framework/uno-thread-safety.md](docs/framework/uno-thread-safety.md)).
- **Surface errors through the shared helpers.** Prefer `WriterAgentException`, `format_error_payload` (`errors`), and `_tool_error` for tools. UI lifecycle uses `suppress_disposed`; document tools re-raise disposal via `is_disposal` / `DocumentDisposedError`—do not catch `uno.Exception` to hide disposal ([docs/framework/exception-policy.md](docs/framework/exception-policy.md)).
- **Two products, one OXT at a time.** OfficeAgent (`plugin/main.py`) vs. LibrePy (`plugin/main_core.py`, `extension-core/`). Dual-install overlay is **not shipped** ([docs/scripting/librepy-split.md](docs/scripting/librepy-split.md)).
- **Vendored code:** Bug fixes only in `plugin/contrib` and `plugin/lib`; no cleanup or refactoring. Exception: `plugin/contrib/compiled_python_executor` is OfficeAgent's own live code and is edited normally; its `_gates.py` and `_modules.py` carry the Hugging Face notice, which must stay.
- **Default path:** Real users edit redlined Word-origin contracts. Do not change behaviour with Track Changes off, or add a refusal, unless the task names and justifies it.
- **No compatibility shims:** No shims, aliases, fallbacks, or re-exports for renamed or removed names; update every caller and test (`git grep -nw OLD`, comments included).

---

## Habits reviews keep removing

These are the most common findings in recent reviews (details and examples: [docs/framework/excess-complexity-archaeology.md](docs/framework/excess-complexity-archaeology.md)). Avoid them in new code.

- **No defensive code for states that can't occur.** No `getattr`/`hasattr`/`isinstance`/`try` guards around values whose type or presence is already guaranteed (a method every document has, a dict a function always returns, a generated module's attribute).
- **Decide a fact once.** Validate, default, clamp or look something up at one owner and pass the result along; don't re-check it at every layer or inside a loop.
- **Imports at the top.** Use an in-function import only at a host/child/bundle boundary, for real weight, or for a named cycle, and say which in a short comment. Never repeat a guarded import of the same module in several functions; use one helper. `from com.sun.star` imports never go inside a function: PyUNO's `_uno_import` keeps the `ImportError`, so each call leaves a cycle holding the caller's UNO proxies until GC.
- **One owner, no copies.** Before writing a helper, search for an existing one (e.g. doc-type detection); call it instead of adding a near-copy.
- **Dead code.** After a change, `git grep -nw` every function and constant you touched, and drop helpers whose only callers are tests.
- **No investigation residue.** Remove timers, extra logging and debug dumps added while chasing a bug before committing.
- **Public API, not private reach-ins.** Don't read another module's `_private` names; expose a property or function.

## Correction rules (enforced)

Recurring agent mistakes and what mechanically stops each from repeating. When a rule here
is broken again, fix the enforcement at the highest level that works, then update this table.

| Rule                                                                                                                   | Enforcement                                                                                                 |
| ---------------------------------------------------------------------------------------------------------------------- | ----------------------------------------------------------------------------------------------------------- |
| No sleep-polling loops or `except ImportError: pytest.skip` in tests (use Events/Conditions and `pytest.importorskip`) | Ratchet guard `tests/framework/test_no_sleep_polling.py` (whole `tests/` tree; per-file baselines; only shrink them) |
| No wall-clock upper-bound asserts (`elapsed <`) in tests; use a fake monotonic clock or an event                     | Ratchet guard `tests/framework/test_wall_clock_assert_guard.py` (whole `tests/` tree; per-file baselines; only shrink them) |
| UNO service/enum string constants must match this LibreOffice build                                                    | Live-factory pin `test_factory_documents_match_document_services_uno` + probe-first (see Tests)             |
| Generated `docs/OPEN.md` must stay current and formatter-stable                                                         | `bun fmt --check` via `make format-check`; `tests/scripts/test_generate_open_index.py::test_repo_open_md_is_current` runs `generate_open_index.py --check` |
| Exposing a tool to a new document type needs a guard Action or `LEFT_OUT` entry                                        | `tests/edit_checks/test_guard.py`                                                                           |
| Tool schema/description changes must regenerate scripting proxies                                                      | `make proxy-stubs-check`; enforced in pytest by `tests/scripting/test_generate_tool_proxies.py::test_generator_script_runs_without_libreoffice` |
| No silent exception swallowing in runtime code: log unexpected errors (disposal still raises)                         | Ratchet guard `tests/framework/test_silent_exception_guard.py` (per-file baselines; only shrink them); opengrep `broad-except-swallows-disposal` + `reraise_if_disposed` |
| Join every thread a test starts; no unused `caplog`/`monkeypatch`/`tmp_path` parameters                                | `tests/framework/test_thread_and_fixture_guards.py` (whole `tests/` tree, zero-baseline AST guard)          |
| No raw `threading.Thread` in production code (use `run_in_background`/`AsyncProcess`)                                  | Semgrep rule `raw-uno-thread-ban` in `tests/semgrep/uno_thread_safety.yml` (`# nosemgrep` only with reason) |
| Sequence UNO properties must be typed (`uno_any` via `uno.invoke`), never plain tuples to `setPropertyValue`           | `tests/framework/test_uno_call_guards.py` (zero-baseline AST guard)                                         |
| `uno.getComponentContext()` only in the sanctioned `get_ctx` fallback (use the caller's ctx elsewhere)                 | `tests/framework/test_uno_call_guards.py` (allowlist: `uno_context.get_ctx`, test harness resolver)         |
| No `import pytest` in `*_uno.py` tests (LibreOffice Python has none); use plain asserts                                 | `tests/framework/test_uno_call_guards.py::test_no_pytest_import_in_uno_tests` (zero-baseline AST guard)       |
| Every `plugin/*.py` ships in some bundle or is dev-only (new modules must be consciously placed)                      | `tests/framework/test_uno_call_guards.py::test_every_plugin_module_is_shipped_or_dev_only`; per-bundle closure in `tests/scripts/test_librepy_import_graph.py` / `test_librepy_compute_bundle.py` / `test_build_libreharper_oxt.py` |
| Guard helpers must not mutate `sys.path`/`sys.modules` (load scripts by file path; `conftest.py` owns the path insert) | `tests/framework/test_uno_call_guards.py::test_guard_helpers_do_not_mutate_global_state` (zero-baseline AST guard over the five guard files)                                                    |
| Chatbot legal-import matrix and `spawn_scope` capture (no `chat_session`/`chat_sidebar_mode`→panel imports; no direct `_send_cancellation` reads outside `panel.py`/`send_state.py`) | `tests/chatbot/test_panel_factory.py::test_module_import_boundaries` (parametrized AST guard) and `::test_send_paths_read_cancellation_via_spawn_scope` |
| Scripting invariants: host values only via `context_store`, single `DANGEROUS_MODULES` owner, explicit `DEFAULT_MAX_PAYLOAD_BYTES` on pickle reads | `tests/scripting/test_scripting_invariants.py` (zero-baseline AST guards)                                                                 |

---

## Area guides & coding rules

Area-specific rules and “do not redo” lists live next to the code (read before editing):

- **When editing `plugin/chatbot/`:** [`plugin/chatbot/AGENTS.md`](plugin/chatbot/AGENTS.md)
- **When editing `plugin/writer/`:** [`plugin/writer/AGENTS.md`](plugin/writer/AGENTS.md)
- **When editing `plugin/calc/`:** [`plugin/calc/AGENTS.md`](plugin/calc/AGENTS.md)
- **When editing `plugin/scripting/` or LibrePy:** [`plugin/scripting/AGENTS.md`](plugin/scripting/AGENTS.md)

**Logging & safety:** In unexpected `except` blocks, use **`log.exception("Context")`**. Do not read API keys from the environment in production; do not use **`tempfile.mktemp()`**.

**Packaging:** Register new extension components in `extension/META-INF/manifest.xml`. If you add a new module, add it to the bundle lists that ship its package (`scripts/build_compute_bundle.py` `COMPUTE_PLUGIN_FILES`, `scripts/librepy_bundle_paths.py`, `scripts/libreharper_bundle_paths.py` as relevant).

**Renames and moves:** Move files with `git mv`, then run [`scripts/rename_identifier.py`](scripts/rename_identifier.py) (`--dry-run` first; pass dotted paths like `plugin.mcp`, not bare words like `mcp`, or use `--import-from`/`--import-to`). Fix non-Python references (Makefile, docs, lint configs) using `rg`, and run `scripts/generate_manifest.py` if module folders moved.

**Global Python naming:** Do not reuse **`logging`** or module **`log`** for unrelated variables.
