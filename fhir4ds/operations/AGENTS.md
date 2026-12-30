# fhir4ds.operations — working notes

Where things live, the rules that hold this package together, and how to check your work. Architecture overview: [docs/architecture/fhir4ds__operations.md](../../docs/architecture/fhir4ds__operations.md).

## Where things are

- `fhir4ds/operations/__init__.py` — the public surface (`__all__`) and `__version__`. Adapters import from here; new capabilities must be added to `__all__`.
- `fhir4ds/operations/envelopes.py` — all shared envelope vocabulary: `DiagnosticCode`, `Diagnostics`, `ErrorLocation`, `_EnvelopeFields` mixin, and the strict input models (`LibraryText`, `DatasetSpec`, `TestCase`, `TestsInput`) with their `*_from_dict` parsers.
- `fhir4ds/operations/errors.py` — `diagnostic_from_exception` (engine exception → coded diagnostic) and builders `input_error` / `not_found` / `dataset_error`.
- `fhir4ds/operations/library_sources.py` — `LibraryResolver` three-tier include resolution (inline → bundled → extra loaders).
- `fhir4ds/operations/capabilities/` — one module per capability; `tabular.py` is shared substrate for the row-returning ones.
- `fhir4ds/operations/resources/schemas/datatypes/` — vendored full R4 datatype StructureDefinitions (data, not code).
- `fhir4ds/operations/tests/` — the test suite.

## Rules to keep

- Preserve nullable arbitrary CQL values and interpret null membership as false. Keep desktop and browser envelopes aligned. See [operation invariants](../../docs/reference/invariants-fhir4ds__operations.md#FHIR4-143).
- WASM provenance compares committed compiled sources and build configuration inputs. See [WASM invariants](../../docs/reference/invariants-extensions.md#FHIR4-143-WASM).
- Adapter-only: capabilities orchestrate engine APIs and change no engine code. Heavy engine imports stay deferred inside function bodies.
- Failures become diagnostics on `ok=False` envelopes, never raised exceptions — each capability's `except Exception` boundary is deliberate.
- Every result is a schema-1 envelope built on `_EnvelopeFields` (composition, not inheritance): `ok` = execution succeeded, `passed` = assertions held (set only by test/compare-style results). Keep key order stable in `to_dict`.
- Validate input at the boundary with the strict `*_from_dict` parsers and frozen dataclasses; construction is the validation boundary.
- Keep `__all__` in both `fhir4ds/operations/__init__.py` and `fhir4ds/operations/capabilities/__init__.py` authoritative — public-surface contract tests read them.
- Operations must not import devserver; `dataset_ops._is_expected_measure_report` mirrors devserver logic by hand on purpose — keep the copies in sync.
- Population-role semantics come from exactly one authority: the DQM MeasureParser (`measure_population_map`). Never add a name-based resolver.
- Generate SQL verbatim on the caller's connection; never rewrite or "improve" generated SQL at this layer.
- The reference macro bundle is rendered from the CREATE MACRO statements desktop ran (recorded by ``macro_bundle.desktop_macros``), never from ``duckdb_functions().macro_definition``: DuckDB 2.0 prints the same macro differently from 1.5.x, and the bundle must be one file on both lines. ``macro_bundle --write`` output is engine-independent (verify: generate on 1.5.6 and 2.0.1, diff).
- Two macro bodies are the same macro when they differ only in a spelling an engine adds: boolean constants, and the default-schema qualifier on a call (1.5.x prints `list_value()` as `main.list_value()`). Both are folded by `surfaces.normalize_definition`; a string literal is never rewritten. Tier B compares catalogs only through it, so a new rendering difference goes there, not into `tier_b.ENGINE_MACRO_DIFFS`.
## Traps

- `ok` vs `passed` vs `valid`: a `compare_evidence` diff sets `passed=False` with `ok=True`; a loader `ValueError` in `validate_resource` sets `valid=False` with `ok` still True. Don't conflate them.
- One `DatasetSpec` = one transaction with rollback (`dataset_ops.py:81`, `dataset_ops.py:121`); resources/ndjson/bundle sources are mutually exclusive elif branches — a spec setting two silently loads only the first.
- `translate_cql` has a process-global LRU caching only successful results — an acknowledged exception to the no-state rule; don't add more.
- `diagnostic_from_exception`'s isinstance order is specificity-ordered; reordering changes diagnostic codes.
- `sqlquery_run` reads column metadata from the LAST executed statement's cursor description; its resolver must raise `LookupError` for NOT_FOUND.
- `limit` is a post-evaluation Python cap, not SQL LIMIT.
- Population counts in `measure_report_from_rows` count only exactly-`True` values; `rows_from_measure_reports` treats any truthy count as membership. `_json_safe` stringifies non-JSON values silently.
- `schema_tree._RESOURCE_SD_NAMES` is computed at import — new SD data files are invisible until restart.
- Datatype snapshots here are FULL by policy; the translator's resource snapshots are deliberately trimmed — do not "fix" either to match the other. Refresh datatype JSONs wholesale, never hand-edit one file; regenerate the derived `datatype_cardinality.json` (see `fhir4ds/cql/translator/datatype_cardinality.py`).
- `validate_resource` calls private loader helpers (`_serialize_resource`, `_validate_resource_identity`) on purpose — renames there silently break the validate⇒loads invariant.
- Underscore-private names (`_EnvelopeFields`, `_library_text_from_dict`) are imported across modules; renames are breaking.
- Name collisions repo-wide: `ParseResult` (benchmarks) and `MeasureResult` (dqm runner) — grep by bare symbol name misattributes callers.
- Bundled-library index swallows errors and caches possibly-empty for process lifetime (`library_sources.py:49-53`).

## Testing and procedures

```
python3 -m pytest fhir4ds/operations/tests fhir4ds/cli/tests fhir4ds/mcp/tests -q
PYTHONPATH=$PWD bash scripts/capped.sh 16 8 python3 -m pytest \
  fhir4ds/operations/tests/test_wasm_surface_parity.py \
  fhir4ds/operations/tests/test_wasm_parity_step0.py \
  fhir4ds/operations/tests/test_wasm_parity_tier_a.py \
  fhir4ds/operations/tests/test_wasm_parity_selftest.py -q -p no:cacheprovider
PYTHONPATH=$PWD python3 -m pytest fhir4ds/operations/tests/test_wasm_parity_tier_b.py -q
PYTHONPATH=$PWD python3 -m fhir4ds.operations.tests.wasm_parity.macro_bundle --check
```

- Tier B runs WITHOUT the cap (chromium cannot start under `ulimit -v`); regenerate the macro bundle with `macro_bundle --write` and recapture the browser catalog with `--capture-browser` after a bundle rebuild (OP008, OP009, OP010).
- `FHIR4DS_REQUIRE_WASM_PARITY=1` and `FHIR4DS_REQUIRE_WASM_REAL=1` turn "environment input missing" skips into failures (CI).

## Where to look

The full text of every rule, procedure and record of this package now lives under `docs/`; nothing below is loaded into an agent's context unless it is opened.

| Need | Page |
|---|---|
| Architecture overview | [docs/architecture/fhir4ds__operations.md](../../docs/architecture/fhir4ds__operations.md) |
| Rules a maintainer must keep (4 sections) | [docs/reference/rules-fhir4ds__operations.md](../../docs/reference/rules-fhir4ds__operations.md) |
| Procedures and commands (5 sections) | [docs/reference/procedures-fhir4ds__operations.md](../../docs/reference/procedures-fhir4ds__operations.md) |
| Known fragile areas (2 sections) | [docs/reference/fragile-areas-fhir4ds__operations.md](../../docs/reference/fragile-areas-fhir4ds__operations.md) |

Every `rule` and `procedure` section of the old file, condensed to one line; the link opens the verbatim text at its id.

| id | what it says | full text |
|---|---|---|
| (OP001) | H1 title line only (no content). | [text](../../docs/reference/procedures-fhir4ds__operations.md#OP001) |
| (OP002) | Purpose: every engine capability is defined once in operations with typed versioned envelopes (schema: 1); adapters (verify CLI, MCP server, browser) stay thin. Points at FDD FEATURE_OPERATIONS_LAYER.md v3.2. | [text](../../docs/reference/rules-fhir4ds__operations.md#OP002) |
| (OP003) | Structure: module map of operations, mcp/server.py, the browser adapter and the CLI, each with its contract (strict *_from_dict parsers, library_sources resolution chain, stateless compare, stdout redirected, exact-SQL doctrine, … | [text](../../docs/reference/rules-fhir4ds__operations.md#OP003) |
| (OP004) | Rules: adapter-only, no session/argv/process state in core, codes are the contract (never regex on messages), ok vs passed, TIMEOUT reserved and never emitted in v1. | [text](../../docs/reference/rules-fhir4ds__operations.md#OP004) |
| (OP006) | Validation command: pytest over operations, cli and mcp tests; MCP tests skip cleanly without the optional mcp package. | [text](../../docs/reference/procedures-fhir4ds__operations.md#OP006) |
| (OP007) | WASM parity gates (AMUX-175): browser engine is DuckDB 2.0.1, simulator vs real engine, Step 0 T1-T8, Tier A/B, the known_gaps.json ledger policy (register or fix, expiries, kinds that cannot be registered); also Playwright … | [text](../../docs/reference/rules-fhir4ds__operations.md#OP007) |
| (OP008) | Command fragment of the Running block (code-comment line split off): Step 0 + Tier A + selftest through scripts/capped.sh 16 8. | [text](../../docs/reference/procedures-fhir4ds__operations.md#OP008) |
| (OP009) | Command fragment of the Running block (code-comment line split off): Tier B uncapped and the wasm_parity report. | [text](../../docs/reference/procedures-fhir4ds__operations.md#OP009) |
| (OP010) | Command fragment of the Running block (code-comment line split off): macro_bundle --check / --write / --capture-browser. | [text](../../docs/reference/procedures-fhir4ds__operations.md#OP010) |
