# Learnings

## [LRN-20261231-001] correction

**Logged**: 2026-12-31T13:22:07+01:00
**Priority**: high
**Status**: resolved
**Area**: tests

### Summary

`make test-bot` on `main` must only select uncommitted changes, never diff against a stale `origin/main`.

### Details

Local `main` was 212 commits ahead of `origin/main`, so `scripts/test_incremental.py` treated every historical commit as a branch change and selected 154 test files / 6,859 tests instead of the 2 changed files. On the default branch there is no branch diff; only staged, unstaged, and untracked changes should count.

### Suggested Action

Keep the branch check (`current_branch()` in `_DEFAULT_BRANCHES` → `get_changed_files()` only) in `get_branch_changed_files`. Feature branches still diff against the merge-base with `origin/main`.

### Metadata

- Source: user_feedback
- Related Files: scripts/test_incremental.py, scripts/test_bot_uno.py, tests/scripts/test_test_incremental.py, tests/scripts/test_test_bot_uno_script.py
- Tags: test-bot, incremental, git
- Recurrence-Count: 1
- First-Seen: 2026-12-31
- Last-Seen: 2026-12-31

### Context Maintenance

- Decay-Type: decision
- Decay-Rate: slow (branch workflow is stable)
- Authority: repo code; Owner: maintainers
- Revalidation: re-check when branch defaults change; invalidating trigger: rename of default branch
- Validation: verified; Last-Validated: 2026-12-31; Evidence: commit 36deaa2 + regression tests
- Disposition: retain; Application: applied

### Resolution

- **Resolved**: 2026-12-31
- **Commit/PR**: 36deaa2
- **Notes**: `make test-bot` on clean `main` now selects only dirty files (2 files, 32 tests).

---

## [LRN-20261231-002] best_practice

**Logged**: 2026-12-31T13:22:07+01:00
**Priority**: medium
**Status**: resolved
**Area**: config

### Summary

Any `pyproject.toml` edit makes incremental basedpyright fall back to a full-repo walk, surfacing latent errors in untouched files.

### Details

`basedpyright-incr-run` passes `--config-path pyproject.toml`; changing it returns `EXIT_FALLBACK_FULL` (10) and runs `basedpyright-run` over all of `plugin/` + `compute_service/`. Adding pytest `filterwarnings` entries surfaced 26 pre-existing basedpyright errors in 6 unrelated files. Expect a full typecheck after any `pyproject.toml` change; do not assume incremental scope.

### Suggested Action

After touching `pyproject.toml`, run `make typecheck` and be ready for the ~70s full walk; fix errors it surfaces rather than narrowing scope back.

### Metadata

- Source: error
- Related Files: Makefile, scripts/typecheck_incremental.py, pyproject.toml
- Tags: basedpyright, typecheck, incremental
- See Also: ERR-20261231-001
- Recurrence-Count: 1
- First-Seen: 2026-12-31
- Last-Seen: 2026-12-31

### Context Maintenance

- Decay-Type: dependency
- Decay-Rate: medium (depends on Makefile wiring)
- Authority: repo code; Owner: maintainers
- Revalidation: re-check `basedpyright-incr-run` config-path list; invalidating trigger: Makefile target change
- Validation: verified; Last-Validated: 2026-12-31; Evidence: typecheck full walk 0 errors after db1076c
- Disposition: retain; Application: applied

### Resolution

- **Resolved**: 2026-12-31
- **Commit/PR**: db1076c
- **Notes**: Fixed all 26 surfaced errors; `make typecheck` now passes including the full walk.

---

## [LRN-20261231-003] best_practice

**Logged**: 2026-12-31T13:22:07+01:00
**Priority**: medium
**Status**: resolved
**Area**: backend

### Summary

Helpers shared across modules must not be underscore-private; basedpyright flags them `reportUnusedFunction` despite cross-module use.

### Details

`plugin/chatbot/debug_hooks/common.py` helpers (`_tmp_state_path`, `_read_json_dict`, `_remove_quiet`, `_fresh_or_update_fake_state`, `_restore_saved_config`) are imported by `fake_stt`, `fake_tts`, `fake_vision`, and `sidebar_test_hooks`, yet basedpyright reported them unused. Renaming to public names fixed it and matches AGENTS.md "Public API, not private reach-ins" plus the earlier private→public refactor (154d68e). Side-effect-only imports in `debug_hooks/__init__.py` use the existing `# pyright: ignore[reportUnusedImport]` precedent from `sidebar_test_hooks.py`.

### Suggested Action

Name cross-module helpers public; reserve underscore for module-internal use. For intentional side-effect imports, add `# noqa: F401  # pyright: ignore[reportUnusedImport]  # registers ...`.

### Metadata

- Source: error
- Related Files: plugin/chatbot/debug_hooks/common.py, plugin/chatbot/debug_hooks/__init__.py, plugin/chatbot/sidebar_test_hooks.py
- Tags: basedpyright, naming, debug_hooks
- Recurrence-Count: 1
- First-Seen: 2026-12-31
- Last-Seen: 2026-12-31

### Context Maintenance

- Decay-Type: dependency
- Decay-Rate: medium (basedpyright version dependent)
- Authority: tool output; Owner: maintainers
- Revalidation: re-run basedpyright on touched packages; invalidating trigger: basedpyright upgrade
- Validation: verified; Last-Validated: 2026-12-31; Evidence: commit db1076c, basedpyright 0 errors
- Disposition: retain; Application: applied

### Resolution

- **Resolved**: 2026-12-31
- **Commit/PR**: db1076c
- **Notes**: Renamed 6 helpers public across 6 files; sidebar hook tests pass.

---

## [LRN-20261231-004] knowledge_gap

**Logged**: 2026-12-31T13:22:07+01:00
**Priority**: low
**Status**: resolved
**Area**: backend

### Summary

pandas 3.1 `infer_freq` returns `str` but warns; opt into the pandas 4 `BaseOffset` return and use `.freqstr` for the label.

### Details

`pd.infer_freq` in pandas 3.1.1 emits `Pandas4Warning` because a future version returns a `BaseOffset`. Calling it at all warns, so `getattr(result, "freqstr", result)` alone is not enough. `pd.option_context("future.infer_freq_returns_offset", True)` returns the offset with no warning; `getattr(inferred, "freqstr", inferred)` handles both `str` and `BaseOffset` for type checkers (`ty` rejects `.freqstr` on the union).

### Suggested Action

Wrap `infer_freq` in the option context and read the label via `getattr(..., "freqstr", ...)`; do the same in tests that assert on the label.

### Metadata

- Source: error
- Related Files: plugin/scripting/venv/forecast.py, tests/scripting/test_forecast.py
- Tags: pandas, forecast, deprecation
- Recurrence-Count: 1
- First-Seen: 2026-12-31
- Last-Seen: 2026-12-31

### Context Maintenance

- Decay-Type: dependency
- Decay-Rate: fast (pandas major release changes the default)
- Authority: pandas 3.1.1 in .venv; Owner: library
- Revalidation: upgrade pandas and re-check; invalidating trigger: pandas 4 release (option may become default/removed)
- Validation: verified; Last-Validated: 2026-12-31; Evidence: commit 0d8880f, forecast tests pass with -W error on the label test
- Disposition: retain; Application: applied

### Resolution

- **Resolved**: 2026-12-31
- **Commit/PR**: 0d8880f
- **Notes**: Forecast label produced via freqstr under the future option; no warning.

---

## [LRN-20261231-005] best_practice

**Logged**: 2026-12-31T13:22:07+01:00
**Priority**: medium
**Status**: resolved
**Area**: tests

### Summary

Cancel/timeout tests must gate on entered-events and bracket deadlines; never cancel on a timer and hope the worker started.

### Details

`test_run_lint_off_caller_thread_closes_client_on_cancel_timeout` cancelled after a fixed 50ms join; under load the worker had not run yet, `linting_client` was still None, and `abort_lint()` closed nothing. Deterministic pattern: fake-wait blocks on an `entered` event set inside the blocked call, the test waits a `returned` event before asserting lock state, and deadline assertions use `before + budget <= deadline <= after + budget` brackets instead of elapsed windows. The wall-clock guard now exempts bracketed compares (`before <= x <= after`) for the same reason. Production `abort_lint` was already safe: a late-starting worker sees the pre-set cancel event and raises before any pipe I/O.

### Suggested Action

In threaded tests, signal entry with `threading.Event` and wait on it before cancelling/aborting; assert deadlines with brackets, never `elapsed < bound`.

### Metadata

- Source: error
- Related Files: tests/writer/locale/test_harper.py, plugin/writer/locale/harper.py, tests/framework/test_wall_clock_assert_guard.py
- Tags: threading, cancellation, flaky-tests, events
- See Also: ERR-20261231-002
- Recurrence-Count: 1
- First-Seen: 2026-12-31
- Last-Seen: 2026-12-31

### Context Maintenance

- Decay-Type: decision
- Decay-Rate: durable (threading semantics do not change)
- Authority: repo code + test evidence; Owner: maintainers
- Revalidation: re-check when harper cancel path changes; invalidating trigger: lint_now/abort_lint contract change
- Validation: verified; Last-Validated: 2026-12-31; Evidence: commit 31f147a, 10/10 stress runs, test-bot 101 passed
- Disposition: retain; Application: applied

### Resolution

- **Resolved**: 2026-12-31
- **Commit/PR**: 31f147a
- **Notes**: Four harper cancel tests converted to event gates; both ratchet baselines for the file removed.
