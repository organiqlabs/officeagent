# Errors

## [ERR-20261231-001] make typecheck (basedpyright full walk)

**Logged**: 2026-12-31T13:22:07+01:00
**Priority**: medium
**Status**: resolved
**Area**: config

### Summary

26 pre-existing basedpyright errors in 6 files surfaced when a pyproject.toml change forced the fallback full walk.

### Error

```
plugin/chatbot/debug_hooks/__init__.py:13-15 - Import "_fake_stt/_fake_tts/_fake_vision" is not accessed (reportUnusedImport)
plugin/chatbot/debug_hooks/common.py:23,27,62,78,88 - Function ... is not accessed (reportUnusedFunction)
plugin/embeddings/venv/embeddings_index.py:164,202,227,251 - Type annotation for attribute `name` is required (reportUnannotatedClassAttribute)
plugin/mcp_server/server.py:357 - Type annotation for attribute `_handler` is required (reportUnannotatedClassAttribute)
plugin/testing/harness_state.py:20,23,25,31,37,50,53-57,64 - missing type arguments/parameter types/class attributes
26 errors, 0 warnings, 0 notes
```

### Context

- Command: `make typecheck` after editing pyproject.toml filterwarnings
- `basedpyright-incr-run` treats any pyproject.toml change as config change → `basedpyright-run` full walk
- Errors reproduce on clean HEAD under both default and `pyrightconfig.full.json` configs

### Suggested Fix

Fix annotations/unused-report sites (done); see LRN-20261231-002/003.

### Metadata

- Reproducible: yes
- Related Files: plugin/chatbot/debug_hooks/, plugin/testing/harness_state.py, plugin/embeddings/venv/embeddings_index.py, plugin/mcp_server/server.py
- See Also: LRN-20261231-002, LRN-20261231-003

### Resolution

- **Resolved**: 2026-12-31
- **Commit/PR**: db1076c
- **Notes**: Full basedpyright walk now reports 0 errors; `make typecheck` passes.

---

## [ERR-20261231-002] pytest test_harper cancel timeout

**Logged**: 2026-12-31T13:22:07+01:00
**Priority**: medium
**Status**: resolved
**Area**: tests

### Summary

`test_run_lint_off_caller_thread_closes_client_on_cancel_timeout` failed once under full-suite load with a Harper LSP cancel timeout; passes standalone.

### Error

```
TimeoutError: Harper LSP operation cancelled
  File "plugin/writer/locale/harper.py", line 474, in _read
    raise TimeoutError("Harper LSP operation cancelled")
FAILED tests/writer/locale/test_harper.py::test_run_lint_off_caller_thread_closes_client_on_cancel_timeout
```

### Context

- Command: `make test-bot` (fell back to full pytest because pyproject.toml was dirty)
- Environment: full suite under xdist, 26,983 passed / 1 failed
- Rerun standalone: passed in 1.45s

### Suggested Fix

Reproduce under load; if it recurs, add event-based synchronization instead of timing waits in the cancel-timeout test. Do not raise timeouts blindly.

### Metadata

- Reproducible: unknown
- Related Files: tests/writer/locale/test_harper.py, plugin/writer/locale/harper.py
- See Also: LRN-20261231-005

### Resolution

- **Resolved**: 2026-12-31
- **Commit/PR**: 31f147a
- **Notes**: Root cause was the test cancelling before the worker started (`linting_client` still None, so `abort_lint()` closed nothing). Fixed with entered/returned event gates; sibling cancel tests converted from sleep-polling to `Event.wait`, wall-clock asserts replaced with bracketed deadlines. 10/10 stress runs pass; harper baselines in both ratchet guards removed.

---

## [ERR-20261231-003] soffice abort in Calc sort (SortOrderReverser)

**Logged**: 2026-12-31T13:22:07+01:00
**Priority**: high
**Status**: resolved
**Area**: backend

### Summary

soffice.bin aborted twice during long UNO suite runs (12:52 and 13:51) in `ScCellRangeObj::sort` → `SortOrderReverser::addOrderIndices` → `mergeOrder` vector bounds assert.

### Error

```
#10 std::vector<int>::operator[](unsigned long) const (libsclo.so)
#11 sc::(anonymous namespace)::mergeOrder(vector<int> const&, vector<int> const&)
#12 sc::SortOrderReverser::addOrderIndices(sc::SortOrderInfo const&)
#13 ScTable::Sort(...)
#16 ScCellRangeObj::sort(...)
```

### Context

- Command: full UNO suite (`plugin.testing_runner`, no filter), pooled calc docs
- Root cause (upstream): `std::equal(begin, begin, ...)` in `SortOrderReverser::addOrderIndices` always returns true, so repeat sorts with different key states merge incompatible order arrays (gerrit 200890; fix only on Collabora co-25.04 branch, present in master/Fedora 26.8.4.1). Recording only happens when an AutoFilter DB range covers the sort start (`bAutoFilter` gate in `ScTable::Sort`, sc/source/core/data/table3.cxx).
- Isolated/pair/probe runs pass; abort needs pooled cross-test state with AutoFilter present.

### Suggested Fix

Guard repeat sorts in `plan_sort` (done): refuse different-signature repeat on same data bounds while AutoFilter covers the sort start; track signatures in `WorkbookState.sort_signatures`.

### Metadata

- Reproducible: in full-suite pooled runs only (2 crashes 2026-12-31)
- Related Files: plugin/calc/manipulator.py, plugin/calc/cells.py, plugin/calc/python/workbook_state.py, tests/calc/test_manipulator_uno.py
- See Also: LRN-20261231-005

### Resolution

- **Resolved**: 2026-12-31
- **Commit/PR**: ef8e311
- **Notes**: New UNO test pins refusal; same-key re-sort still allowed. Remove guard when LO fix ships in the bundled/fedora build.

---

## [ERR-20261231-004] writer HTML fallback cluster from missing libreoffice-xsltfilter

**Logged**: 2026-12-31T13:22:07+01:00
**Priority**: high
**Status**: pending
**Area**: backend

### Summary

~185 writer UNO failures (legacy HTML fallback export) on Fedora LO 26.8.4.1: the XHTML Writer File XSLT filter is absent because the libreoffice-xsltfilter package is not installed.

### Error

```
com.sun.star.io.IOException: SfxBaseModel::impl_store <file:///tmp/tmpXXX.xhtml> failed: 0x81a(Error Area:Io Class:Parameter Code:26)
range_to_content_via_temp_doc (XHTML) failed; falling back to StarWriter
```

### Context

- Probe (throwaway UNO test, since removed): storeToURL fails identically for pre-created/fresh paths with/without Overwrite; FilterFactory lists no XHTML filter; /usr/lib64/libreoffice/share/xslt absent; XmlFilterAdaptor unregistered in main.xcd. Master still ships XHTML_Writer_File.xcu (XSLT opendoc2xhtml). Fedora splits it into libreoffice-xsltfilter (available in updates, not installed).
- Same root cause explains doc.test_text_helpers_uno content-control \x01 leak (legacy fallback markup in search text).

### Suggested Fix

Install the package on this machine: `sudo dnf install libreoffice-xsltfilter`, then rerun writer suites. No code change in repo; CI Ubuntu LO includes the filter.

### Metadata

- Reproducible: yes (every semantic export on this build)
- Related Files: plugin/writer/html_export.py
- See Also: ERR-20261231-003
