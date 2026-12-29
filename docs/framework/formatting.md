# Formatting — single source of truth

One official formatter per file type. No hand-rolled formatters, no per-editor styles:
if an editor formats on save, it must resolve to these same tools/configs.

| Files                                                                         | Formatter              | Config (SSOT)                                       | Apply         | Check                                                                   |
| ----------------------------------------------------------------------------- | ---------------------- | --------------------------------------------------- | ------------- | ----------------------------------------------------------------------- |
| Python (`plugin/`, `tests/`, `scripts/`, `compute_service/`)                  | `ruff format`          | `[tool.ruff]` in `pyproject.toml` (line-length 300) | `make format` | `make format-check` (in `make test-full`/CI)                            |
| JS/TS/CSS/HTML/JSON/YAML/Markdown (editor assets, docs, workflows, data JSON) | `bun fmt`              | `[fmt]` in `bunfig.toml` (printWidth 80)            | `make format` | `make format-check` (in `make test-full`/CI, Bun pinned in `pr-ci.yml`) |
| Everything else (XML/XCU/XDL/TOML/shell, inline JS in Python strings)         | none — hand-maintained | `.editorconfig` whitespace only                     | —             | —                                                                       |

## Commands

- `make format` — apply both formatters (paths: `RUFF_PATHS` / `FORMAT_BUN_PATHS` in the `Makefile`).
- `make format-check` — verify-only; part of `make test-full`, so PR CI gates on it.
- `make ruff-format-check` — Python-only subset (kept for existing scripts).
- `.editorconfig` mirrors the whitespace rules (LF, final newline, 4-space Python / 2-space web files, tabs only in `Makefile`) for editors without formatter plugins. It never overrides a formatter's own style decisions.

## Generated files

Build/deploy steps must never leave the working tree dirty: a generator that
writes a tracked file emits it already formatted (or stable), so regeneration
is a byte-for-byte no-op when nothing changed. Current tracked outputs:

- `plugin/scripting/writeragent_api.py` — `scripts/generate_tool_proxies.py` pipes output through `ruff format` (repo-root config) before writing/checking.
- `locales/writeragent.pot` — `scripts/extract_strings.py` preserves the previous `POT-Creation-Date` when regeneration changes nothing else.
- `extension/metadata/openrouter_models.json` — written with `json.dump(indent=2)`, which is `bun fmt`-stable.
- `extension/META-INF/manifest.xml` — generator output is stable (verified by a clean `make build`).

Any new generator that writes a tracked file must follow the same rule: emit
formatted/stable bytes, or format in-generator with the owning formatter above.

## Exceptions

- Vendored code (`plugin/lib/`, `plugin/contrib/` third-party bundles) is not re-formatted; `cm6.bundle.js` is a generated bundle and is formatted only by regenerating it.
- `plugin/writer/locale/ai_grammar_proofreader.py` has a dedicated `make ruff-format-grammar` target for iteration speed; the configuration is still the project ruff config.
- Bun is optional locally: without it, `make format`/`format-check` skip the Bun side with a notice (CI always installs the pinned Bun).
