# fhir4ds.mcp — architecture
Part of: [fhir4ds](../../AGENTS.md).

## Purpose

The `fhir4ds/mcp` package exposes the fhir4ds operations capabilities as MCP tools over stdio, via FastMCP. It is the MCP surface of the project: an installed `fhir4ds-mcp` entry point builds the server, registers one tool closure per capability, and runs the stdio transport. State is per-process: one DuckDB connection, created lazily, and a single active dataset handle. The `mcp` dependency is an optional extra, imported only when the server is actually built.

The package is deliberately thin: it wraps and adapts `fhir4ds/operations` rather than implementing domain logic.

## Module map

### `fhir4ds/mcp/`

| file | responsibility | key symbols |
|---|---|---|
| `fhir4ds/mcp/__init__.py` | Marks the package. | — |
| `fhir4ds/mcp/server.py` | The whole MCP stdio server (375 lines): builds the FastMCP server, registers all tool closures, manages per-process state (DuckDB connection, active dataset handle, session include cache), enforces the 5 MB inline-payload cap, and runs the stdio transport. | `main`, `build_server`, `_require_mcp`, `_MAX_INLINE_BYTES`, `_check_inline_payload`, `_ToolError`, `parse_cql_tool`, `translate_cql_tool`, `evaluate_library_tool`, `run_tests_tool`, `fhirpath_eval_tool`, `load_dataset_tool`, `explain_patient_tool`, `compare_evidence_tool`, `measure_from_definitions_tool`, `measure_population_map_tool`, `measure_report_from_rows_tool`, `rows_from_measure_reports_tool`, `measure_roundtrip_tool`, `validate_resource_tool`, `resource_schema_tool`, `resource_schema_tree_tool` |

The file is organized as: lazy import guard (`_require_mcp`), payload-size gate (`_check_inline_payload`), the tool registrations, and `main`/`build_server` at the edges. `build_server` constructs the FastMCP server and registers every `*_tool` closure so tests can drive it in-process; `main` builds the same server and runs it via the stdio transport (`run_stdio_async`). The closures share a `state` dict holding the lazily created DuckDB connection, the active dataset handle, the session include-cache of libraries, and a handle counter; tool helpers route dataset access through `_dataset` (which also applies the inline payload cap), and error helpers raise `_ToolError` carrying a pre-built diagnostics dict.

### `fhir4ds/mcp/tests/`

| file | responsibility | key symbols |
|---|---|---|
| `fhir4ds/mcp/tests/__init__.py` | Marks the test package. | — |
| `fhir4ds/mcp/tests/test_mcp_server.py` | In-process tests for the MCP server; the only caller of `main`, and one of the callers of `build_server`. | — |

Tests exercise `build_server` directly (as do `fhir4ds/operations/tests/test_capability_matrix.py` and `fhir4ds/operations/tests/test_compare_evidence.py`) instead of spawning a subprocess.

## How it fits together

1. `main` (the installed `fhir4ds-mcp` console entry point) calls `build_server` to construct the FastMCP server with all `*_tool` closures registered, then runs the stdio transport (`run_stdio_async`). On startup the engine's output must go through logging/stderr only — FastMCP wraps `sys.stdout` as the JSON-RPC channel (`fhir4ds/mcp/server.py:366-373`).
2. An MCP client calls a tool such as `parse_cql_tool` or `translate_cql_tool`; the closure validates input and delegates to the matching `fhir4ds/operations` function (`parse_cql`, `translate_cql`, …).
3. Tools that need a dataset go through `_dataset`, which lazily creates the single DuckDB connection, applies `_check_inline_payload` (5 MB cap, `_MAX_INLINE_BYTES`) to inline `resources[]`, and resolves the active handle — there is only ONE active handle; anything else raises not_found (`fhir4ds/mcp/server.py:99-108`).
4. CQL tools resolve a `main` library and its includes: `_resolve_main` falls back to the LAST library in `libraries[]` when `main` is empty (`fhir4ds/mcp/server.py:94`); the include cache (populated per call at `fhir4ds/mcp/server.py:83`) merges cached libraries under explicit ones so a library loaded once keeps satisfying include references later (`fhir4ds/mcp/server.py:116-121`).
5. Failures surface as diagnostics: helpers raise `_ToolError` carrying a pre-built diagnostics dict, and the `_tool` registration wrapper returns it to the client as `{schema: 1, ok: false, diagnostics: [payload]}` (FastMCP would reduce a raised exception to text); `_forbid_unknown_keys`, run at the end of `build_server`, re-derives every argument model with `extra="forbid"` so a typo in an optional key is a validation error; some tools build error envelopes by hand (`measure_population_map_tool`, schema 1 + diagnostics list, `fhir4ds/mcp/server.py:262`).
6. Measure tools compose the pipeline: `measure_from_definitions_tool` builds a FHIR Measure from a define→population-code mapping, `measure_report_from_rows_tool` / `rows_from_measure_reports_tool` convert between evaluation rows and per-patient MeasureReports, and `measure_roundtrip_tool` chains build → evaluate → materialize → invert.

## Dependencies

**In (repo):**
- The package-level `create_connection` factory (DuckDB connection).
- `fhir4ds/operations`: `DatasetSpec`, `LibraryText`, `evaluate_library`, `explain_patient`, `fhirpath_eval`, `load_dataset`, `parse_cql`, `run_tests`, `tests_input_from_dict`, `translate_cql`, `dataset_spec_from_dict`, `compare_evidence`, `measure_from_definitions`, `measure_population_map`, `measure_report_from_rows`, `rows_from_measure_reports`, `validate_resource`, `resource_schema`, `resource_schema_tree`, `errors.input_error`.
- Private helper `_library_text_from_dict` from the operations envelopes module; `output_columns_from_measure` from `fhir4ds/operations/capabilities/measure.py`.

**Out (consumers of this package):**
- `fhir4ds/mcp/tests/test_mcp_server.py` (calls `main` and `build_server`).
- `fhir4ds/operations/tests/test_capability_matrix.py` and `fhir4ds/operations/tests/test_compare_evidence.py` (call `build_server`).
- The `fhir4ds-mcp` console entry point declared in packaging config.

**External:** the `FastMCP` class from the `mcp` package's `server.fastmcp` module (optional extra, imported lazily via `_require_mcp`); stdlib `sys`, `typing`, `json`, `asyncio`.

## Resources

None on disk. State is in-memory: the closure `state` dict holds the lazily created DuckDB connection, the active dataset handle, a session include-cache of libraries, and a handle counter. Communication is MCP stdio — stdout is the JSON-RPC channel, so nothing else may write to it.

## Invariants and traps

- `main` must not rebind `sys.stdout`: FastMCP wraps it when `run_stdio_async` starts; an older swap sent protocol responses to stderr (QA-D10H-001). Engine output goes through logging/stderr — `fhir4ds/mcp/server.py:366-373`.
- Dataset handles are single-slot: only ONE active handle exists; any other handle raises not_found — `fhir4ds/mcp/server.py:99-108`. Note `_dataset` returns `None` for the current handle, meaning "already loaded".
- `_resolve_main` falls back to the LAST library in `libraries[]` when `main` is empty — `fhir4ds/mcp/server.py:94`; ordering matters.
- The include cache merges cached libraries under explicit ones (explicit entries win), so a library loaded once in a session keeps satisfying include references in later calls — `fhir4ds/mcp/server.py:116-121`, populated at `fhir4ds/mcp/server.py:83`.
- The inline payload cap is enforced only via `_dataset` for evaluate/run_tests/explain/roundtrip/load paths; `measure_roundtrip_tool` passes the raw spec through the same gate — `fhir4ds/mcp/server.py:110-111`.
- `measure_roundtrip_tool` does NOT route through `_maybe_cached` and does not return envelopes uniformly via `.to_dict()` — failure envelopes short-circuit with `return env.to_dict()`; population codes are taken verbatim from the caller's mapping order — `fhir4ds/mcp/server.py:319-335`.
- `measure_population_map_tool` builds its error envelope manually (schema 1, diagnostics list) instead of calling a `to_dict` — `fhir4ds/mcp/server.py:262`.
- `load_dataset_tool` rejects a handle-only dict: loading requires a real spec — `fhir4ds/mcp/server.py:187-190`.
- `_require_mcp` defers the FastMCP import so the package works without the `mcp` extra installed — `fhir4ds/mcp/server.py:17-25`.
- Every tool registers through `_tool(mcp)` (`fhir4ds/mcp/server.py`): a `_ToolError` returns the envelope `{"schema": 1, "ok": false, "diagnostics": [payload]}` instead of raising, so the diagnostic `code` and `severity` reach the client. `_forbid_unknown_keys` re-derives each argument model with `extra="forbid"` and regenerates the published input schema (`additionalProperties: false`); `libraries: []`, a `load_dataset` that names no dataset and an explain with nothing loaded are errors, not silent successes.

## Open questions

- `_ToolError` raised inside a closure is caught by the `_tool` wrapper and returned as an `ok: false` envelope, so the payload dict does reach the client; raised 2026-12-31 (QA-D20-014) in `fhir4ds/mcp/server.py` notes (notes file fhir4ds__mcp/server.py.md).
- The `fhir4ds-mcp` entry point wiring lives in packaging config, not in `fhir4ds/mcp/server.py`; not verified — raised in `fhir4ds/mcp/server.py` notes (notes file fhir4ds__mcp/server.py.md).

