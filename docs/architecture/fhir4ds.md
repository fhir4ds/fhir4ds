# fhir4ds — architecture
Part of: [fhir4ds](../../AGENTS.md).

## Purpose

`fhir4ds` is a unified FHIR-for-data-science library built on DuckDB. It provides FHIRPath evaluation, CQL-to-SQL translation, SQL-on-FHIR v2 ViewDefinitions, quality measures, and zero-ETL source adapters (from the package docstring, `fhir4ds/__init__.py:1`).

The top-level files covered here form the package's entry and connection layer: a public facade (`fhir4ds/__init__.py`), a DuckDB connection factory (`fhir4ds/connection.py`), the UDF registration core (`fhir4ds/core.py`), a thin measure-evaluation wrapper (`fhir4ds/measure.py`), and the version-slot authority for bundled native engines (`fhir4ds/native_slots.py`).

## Module map

### `fhir4ds/` (top-level files)

| file | responsibility | key symbols |
|---|---|---|
| `fhir4ds/__init__.py` | Package entry point; eagerly re-exports core helpers and defines thin public wrapper functions. Version 0.0.31 (line 24). | `__version__`, `generate_view_sql`, `run_sql`, `parse_view_definition`, `attach`, `detach`, `register`, `register_fhirpath`, `register_cql`, `evaluate_measure`, `create_connection`, `FHIRDataLoader`, `CQLServerConfig`, `create_cql_http_server`, `handle_cql_operation`, `SourceAdapter`, `SchemaValidationError`, `sources` |
| `fhir4ds/connection.py` | Small DuckDB connection factory: opens a connection, optionally registers all FHIR4DS UDFs, optionally mounts a SourceAdapter as the resources view. | `create_connection` |
| `fhir4ds/core.py` | Central registration module: registers all DuckDB UDFs (FHIRPath plus CQL) on a connection; delegates to the fhirpath and cql subpackages; applies DuckDB 2.x session tuning. | `register`, `register_cql`, `register_fhirpath`, `_register_in_valueset_cache`, `_register_equivalent_valueset_cache`, `_register_valueset_cache`, `_ensure_valueset_membership_surface`, `_apply_engine_2x_planner_tuning`, `_warn_tuning`, `_SafeConnection`, `_PLANNER_TUNING_WARNED` |
| `fhir4ds/measure.py` | Thin public wrapper for CQL measure evaluation against FHIR data in DuckDB (cql-py translator under the hood); validates arguments, normalizes kwargs, delegates to the internal evaluator. | `evaluate_measure` |
| `fhir4ds/native_slots.py` | Single authority deciding which bundled DuckDB native engine binary matches the running DuckDB version, and what happens when none matches (raise / warn-on-override / silent Python fallback). Both the FHIRPath and CQL loaders consult it so they cannot disagree. | `SUPPORTED_SLOTS`, `SUPPORTED_DUCKDB_VERSIONS`, `ALLOW_PYTHON_FALLBACK_ENV`, `FORCED_PYTHON_FALLBACK_VERSION`, `NO_SLOT_ERROR`, `NO_SLOT_OVERRIDE`, `NO_SLOT_SILENT`, `suffix_for`, `no_slot_outcome`, `required_versions_text`, `no_slot_error_message`, `no_slot_override_warning`, `resolve_no_matching_slot`, `require_cpp_message` |
| `fhir4ds/duckdb_version.py` | Parses the DuckDB version string in one place; `running_version()` reads `duckdb.__version__` each call and caches the parse per string. `native_slots` reads exact releases through `parse_release` (same module). | `DuckDBVersion`, `parse_version`, `running_version` |
| `fhir4ds/bulk_insert.py` | Inserts many rows through one dispatch: DuckDB 2.x native appender for batches of `_APPENDER_MIN_ROWS` (3) or more, a prepared statement otherwise. Every plain bulk `INSERT` in the package goes through it; it quotes the table and column names itself. | `insert_rows`, `supports_native_appender`, `_APPENDER_MIN_ROWS` |

How these files cooperate: `fhir4ds/__init__.py` is the facade users import; `create_connection` (defined in `fhir4ds/connection.py`) is the usual way to get a DuckDB connection, and it calls `register` from `fhir4ds/core.py` to attach FHIRPath/CQL UDFs before mounting any SourceAdapter. `evaluate_measure` (in `fhir4ds/measure.py`) runs on such a connection. When the fhirpath/cql subpackage loaders look for a bundled native engine, both ask `fhir4ds/native_slots.py`, which is why the two engines can never disagree about whether the running DuckDB version is supported.

## How it fits together

1. A caller (CLI, MCP server, tests — e.g. `fhir4ds/mcp/server.py:57`, `fhir4ds/cli/verify.py:125`, `fhir4ds/cli/cql.py:137`) calls `create_connection`, re-exported at the package root.
2. `create_connection` opens duckdb.connect with `allow_unsigned_extensions` in the config (`fhir4ds/connection.py:13`), then calls the core register function (`fhir4ds/connection.py:82`), then — if a source adapter was given — validates it is a `SourceAdapter` and mounts it as the resources view (`fhir4ds/connection.py:87`).
3. `register_cql` (called by `register`) first registers FHIRPath UDFs via the fhirpath subpackage extension, then loads the CQL C++ extension or falls back to Python UDFs through a `_SafeConnection` proxy, registers macros, the ValueSet surface, and DuckDB 2.x planner tuning (whole `fhir4ds/core.py`, 442 lines).
4. When the fhirpath or cql extension loader needs a bundled native binary, it consults `suffix_for` / `resolve_no_matching_slot` from `fhir4ds/native_slots.py` (`fhir4ds/fhirpath/duckdb/extension.py:175`, `fhir4ds/cql/duckdb/extension.py:211`), which matches the running DuckDB release exactly and decides raise vs. warn-override vs. silent Python fallback.
5. For analytics, callers go through the facade: `run_sql` forwards to the sqlquery dispatch module (`fhir4ds/__init__.py:92`), and `generate_view_sql` / `parse_view_definition` lazily import the viewdef subpackage (`fhir4ds/__init__.py:60`, `fhir4ds/__init__.py:109`).
6. For measures, `evaluate_measure` validates the connection and parameters, then lazily imports and delegates to the cql subpackage evaluator at call time (`fhir4ds/measure.py:60`).
7. Zero-ETL adapters are attached/detached post-connection via `attach` / `detach`, which register/unregister a `SourceAdapter` and drop the resources view on detach (`fhir4ds/__init__.py:130`, `fhir4ds/__init__.py:150`).

## Dependencies

- Internal (into this package's files): `fhir4ds/core.py` depends on the fhirpath duckdb extension module (its register_fhirpath and C++-loaded probe) and the cql duckdb extension, macros, and udf modules; `fhir4ds/connection.py` lazily imports the core register function and `SourceAdapter` from the sources base module; `fhir4ds/__init__.py` pulls from core, measure, connection, the cql loader and fhir_server modules, the sources package, and lazily the viewdef and sqlquery dispatch modules; `fhir4ds/measure.py` lazily imports the cql subpackage evaluator; `fhir4ds/native_slots.py` has no repo-internal dependencies (stdlib only).
- External: duckdb (lazily imported in `fhir4ds/connection.py:76` and `fhir4ds/core.py`; TYPE_CHECKING-only in `fhir4ds/core.py` and `fhir4ds/measure.py`); stdlib (os, re, logging, inspect, typing, pathlib) elsewhere.
- Outgoing callers (who uses this package's files): `create_connection` is used widely — `fhir4ds/dqm/mongo_materialization.py:157`, `fhir4ds/dqm/hapi_materialization.py:143`, `fhir4ds/dqm/batch.py:431`, `fhir4ds/serve/app.py:340`, `fhir4ds/mcp/server.py:77`, `scripts/mongo/smoke_mongo_source.py:84`, plus tests across the package's tests directories. The register functions are used by web/cql-clinic/scripts/verify_lessons.py, conformance/scripts/run_viewdef.py, and `fhir4ds/cql/duckdb/extension.py`. The native_slots symbols are used by `fhir4ds/fhirpath/duckdb/extension.py:70` and `fhir4ds/cql/duckdb/extension.py:124`. Package re-exports feed `fhir4ds/mcp/server.py`, `fhir4ds/cli/verify.py`, `fhir4ds/cli/cql.py`, and `fhir4ds/tests/test_d11_explorer_api_fuzz.py:45`.

## Resources

- No files are read or written directly by any of these five modules.
- Environment variables: `FHIR4DS_ALLOW_PYTHON_FALLBACK` and `FHIR4DS_REQUIRE_CPP` are read by `fhir4ds/native_slots.py`; `FHIR4DS_ALLOW_PYTHON_FALLBACK=1` (1/true/yes/on) permits Python fallback when no native slot matches.
- Database paths are passed straight through `create_connection` to duckdb.connect.

## Invariants and traps

- Importing `fhir4ds` does NOT pull in the viewdef or sqlquery modules; those imports are lazy inside function bodies (`fhir4ds/__init__.py:60`, `fhir4ds/__init__.py:109`), so failures surface only at call time.
- `generate_view_sql` accepts a ViewDefinition instance and returns it unchanged without validation, but strings/dicts go through the parser; a wrong-typed object raises TypeError (`fhir4ds/__init__.py:71`).
- `source_table` defaults to `"resources"` (`fhir4ds/__init__.py:78`), matching the FHIRDataLoader schema and the attach view name; passing `None` silently switches to per-type pluralized tables (e.g. patients).
- `attach`/`create_connection` use strict isinstance checks on `SourceAdapter` (`fhir4ds/__init__.py:130`, `fhir4ds/connection.py:87`): duck-typed adapters with the right methods but no subclass/registration are rejected despite error messages suggesting only the methods matter.
- `run_sql` defaults lint=True (`fhir4ds/__init__.py:78`), so generated/loaded SQL is linted unless explicitly disabled.
- `create_cql_http_server` is an alias of the cql fhir_server create_http_server (`fhir4ds/__init__.py:33`); the original name is not exported. `__all__` (`fhir4ds/__init__.py:157`) is the authoritative public list.
- `allow_unsigned_extensions` defaults to True in `create_connection` (`fhir4ds/connection.py:13`), so dev unsigned extensions load by default; production callers should pass False — a plain duckdb.connect() does NOT get the dev bundle (`fhir4ds/tests/test_qa_v0029_d10.py:56`).
- In `create_connection`, the explicit `allow_unsigned_extensions` always wins over a user-supplied value in kwargs because it is spread after **kwargs (`fhir4ds/connection.py:78`).
- Ordering matters in `create_connection`: UDFs are registered before the source is mounted (`fhir4ds/connection.py:81`), so adapter register() may rely on UDFs already existing.
- With register_udfs=False, register() is skipped entirely and valueset_cache is silently ignored (`fhir4ds/connection.py:15`).
- Lazy imports in `fhir4ds/connection.py` (`fhir4ds/connection.py:76`, `fhir4ds/connection.py:82`, `fhir4ds/connection.py:86`) mean a missing duckdb or broken core/sources module surfaces at call time, not import time.
- In `fhir4ds/core.py`, remove_function failures are swallowed by a bare except so a caller cache can override placeholder UDFs (`fhir4ds/core.py:29`); `_function_exists` must fully drain results with fetchall — on DuckDB 2.0 an undrained parameterized result blocks later create_function with ResourceInUseException (`fhir4ds/core.py:199`).
- create_function conflicts (Catalog/InvalidInput/NotImplemented) are silently skipped to keep registration idempotent (`fhir4ds/core.py:265`), and macro registration failures are silently ignored because macros may already exist (`fhir4ds/core.py:300`).
- DuckDB 2.x planner tuning is applied only when the duckdb major version >= 2, parsed by regex on the version string (`fhir4ds/core.py:342`); it mutates session state (division-by-zero returns NULL, single-arrow lambda enabled) and users can restore defaults with SET after register.
- The core register function raises TypeError for None/non-connection and re-raises ConnectionException with an actionable message for closed connections (`fhir4ds/core.py:419`).
- Native slot version matching is EXACT on release triple, not semver-compatible: 1.5.5, 2.0.0, 1.5.7 all get no slot and raise (`fhir4ds/native_slots.py:50`, `fhir4ds/native_slots.py:58`).
- The override env var only accepts 1/true/yes/on (`fhir4ds/native_slots.py:42`); "0", "false", "no" leave it off — it is not truthiness-parsed.
- `FORCED_PYTHON_FALLBACK_VERSION` (a fake duckdb version the test suite reports) bypasses both the error and the override requirement and never raises (`fhir4ds/native_slots.py:68`).
- With `FHIR4DS_REQUIRE_CPP=1` set, even an override or the forced-Python switch still raises RuntimeError (`fhir4ds/native_slots.py:106`).
- `resolve_no_matching_slot` returns False (meaning "not registered natively") only on the warn paths (`fhir4ds/native_slots.py:97`); callers must treat False as Python-fallback success, not failure.
- Native slot matching accepts an exact release triple and nothing else: `2.0.1-dev1234`, `2.0.1rc1`, `2.0.1+local` and `01.5.6` get no slot and raise like any other string, through `duckdb_version.parse_release` (`fhir4ds/native_slots.py:50`). The start-anchored `VERSION_PREFIX_RE` remains for planner and feature checks that only need the line.
- The wheel and the sdist carry the committed bundles `fhir4ds/extension_bundles.json` lists and nothing else: `hatch_build.py` reads that manifest, never a compiler output under `extensions/*/build/` or `DUCKDB_*_EXT`, and writes nothing into the tree (`fhir4ds/tests/test_hatch_build_bundles.py`).

## Open questions

- Whether `generate_view_sql` / `run_sql` / `parse_view_definition` / `attach` / `detach` have any non-test callers elsewhere — grep found none outside the package's own docs (raised in the notes file fhir4ds/__init__.py.md).
- What the duckdb fhirpath string-UDF example in the `fhir4ds/__init__.py` docstring requires — whether `create_connection()` auto-registers UDFs (a comment at `fhir4ds/core.py:394` suggests registration is usually automatic) (raised in the notes file fhir4ds/__init__.py.md).
- Whether duckdb.connect(config=...) accepts positional-style kwargs for older DuckDB versions (only config= usage is shown) (raised in the notes file fhir4ds/connection.py.md).
- The exact behavior of `attach` and `FHIRDataLoader` referenced in the `fhir4ds/connection.py` docstring example was not verified from that file (raised in the notes file fhir4ds/connection.py.md).
- What the boolean return of `resolve_no_matching_slot` means for the caller contract (False = Python engine registered?) could not be confirmed from the covered lines (raised in the notes file fhir4ds/native_slots.py.md).
- Whether anything outside the repo (CI, packaging) depends on `SUPPORTED_DUCKDB_VERSIONS` ordering or the exact message wording is not visible from the notes (raised in the notes file fhir4ds/native_slots.py.md).

