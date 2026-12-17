# fhir4ds — architecture
Part of: [fhir4ds](../../../AGENTS.md).

## Purpose

fhir4ds is a unified FHIR-for-data-science library built on DuckDB. It provides FHIRPath evaluation, CQL-to-SQL translation, SQL-on-FHIR v2 ViewDefinitions, quality measure evaluation, and zero-ETL source adapters. The package root documented here holds the entry point (`fhir4ds/__init__.py`), the DuckDB connection factory (`fhir4ds/connection.py`), the UDF registration core (`fhir4ds/core.py`), and the public measure wrapper (`fhir4ds/measure.py`). Subpackages (fhirpath, cql, viewdef, sqlquery, sources, dqm, serve, mcp, cli) implement the actual machinery; the root files re-export and delegate to them.

## Module map

### `fhir4ds/` (package root)

| file | responsibility | key symbols |
|---|---|---|
| `fhir4ds/__init__.py` | Package entry point; eagerly re-exports core helpers, defines thin public wrappers; version 0.0.30 | `__version__`, `generate_view_sql`, `run_sql`, `parse_view_definition`, `attach`, `detach`, `register`, `register_fhirpath`, `register_cql`, `evaluate_measure`, `create_connection`, `FHIRDataLoader`, `create_cql_http_server`, `SourceAdapter`, `SchemaValidationError`, `sources` |
| `fhir4ds/connection.py` | DuckDB connection factory: opens a connection, optionally registers all UDFs, optionally mounts a SourceAdapter as the resources view | `create_connection` |
| `fhir4ds/core.py` | Central UDF registration on a connection: FHIRPath + CQL, C++ extension first with Python fallback, DuckDB 2.x planner tuning | `register`, `register_cql`, `register_fhirpath`, `_register_valueset_cache`, `_ensure_valueset_membership_surface`, `_apply_engine_2x_planner_tuning`, `_SafeConnection` |
| `fhir4ds/measure.py` | Thin public wrapper for CQL measure evaluation against FHIR data in DuckDB | `evaluate_measure` |

The root files cooperate as a thin facade: `fhir4ds/__init__.py` is what users import; `fhir4ds/connection.py` builds the DuckDB connection and calls `register` in `fhir4ds/core.py` to attach UDFs before mounting a source; `fhir4ds/measure.py` and the lazy viewdef/sqlquery wrappers in `fhir4ds/__init__.py` delegate at call time into the cql and viewdef/sqlquery subpackages, keeping import cheap.

## How it fits together

1. The user imports `fhir4ds`; eager imports pull in fhir4ds.core, fhir4ds.measure, fhir4ds.connection, fhir4ds.cql.loader, fhir4ds.cql.fhir_server, and fhir4ds.sources, while the viewdef and sqlquery wrappers import lazily inside their function bodies (`fhir4ds/__init__.py` lines 60-62, `fhir4ds/__init__.py` lines 92, `fhir4ds/__init__.py` lines 109).
2. The user calls `create_connection` (`fhir4ds/connection.py`), which opens a `duckdb.connect` connection with `allow_unsigned_extensions` in the config, then registers UDFs via fhir4ds.core.register, then mounts a SourceAdapter as the `resources` view.
3. `register` (`fhir4ds/core.py`) calls `register_cql`, which registers FHIRPath first, then the CQL C++ extension or Python UDFs through a `_SafeConnection` proxy, cache-backed valueset macros, and DuckDB 2.x planner tuning; it returns whether the CQL C++ extension loaded.
4. With the connection ready, the user runs analytics through `run_sql` (forwarded to fhir4ds.sqlquery.dispatch.run_sql) or `generate_view_sql`/`parse_view_definition` (lazy imports of the viewdef subpackage), or evaluates a measure with `evaluate_measure` (`fhir4ds/measure.py`), which validates arguments and delegates at call time to the evaluator inside the cql subpackage.
5. Zero-ETL access is set up with `attach`/`detach` (`fhir4ds/__init__.py`), which require a real `SourceAdapter` instance and mount/drop the `resources` view on the connection.

## Dependencies

- In (repo-internal): fhir4ds.fhirpath.duckdb.extension, fhir4ds.cql.duckdb.extension, fhir4ds.cql.duckdb.macros, fhir4ds.cql.duckdb.udf, fhir4ds.sqlquery.dispatch, fhir4ds.viewdef.generator, fhir4ds.viewdef.parser, fhir4ds.viewdef.types, fhir4ds.sources.base, fhir4ds.cql.terminology.endpoint (type-checking only in `fhir4ds/measure.py`).
- In (external): `duckdb` (imported lazily or under TYPE_CHECKING), plus logging, re, inspect, pathlib, typing.
- Out: `create_connection` is used widely across the package (`fhir4ds/dqm/mongo_materialization.py` lines 157, `fhir4ds/dqm/hapi_materialization.py` lines 143, `fhir4ds/dqm/batch.py` lines 431, `fhir4ds/serve/app.py` lines 340, `fhir4ds/mcp/server.py` lines 77, `fhir4ds/cli/verify.py` lines 125, `fhir4ds/cli/cql.py` lines 137, scripts, and many test suites); `register`/`register_fhirpath`/`register_cql` are used by `fhir4ds/mcp/server.py`, `fhir4ds/cli/verify.py`, `fhir4ds/cli/cql.py`, `fhir4ds/cql/duckdb/extension.py`, and conformance/web scripts.

## Resources

None of the root files read or write files directly. They mutate only DuckDB session state: UDFs, macros, session settings (DuckDB >= 2.0 tuning), and the mounted `resources` view. The database path is passed through to `duckdb.connect`.

## Invariants and traps

- Importing `fhir4ds` does NOT pull in the viewdef or sqlquery modules; those import lazily and their failures surface only at call time (`fhir4ds/__init__.py` lines 60-62, `fhir4ds/__init__.py` lines 92, `fhir4ds/__init__.py` lines 109; also `fhir4ds/measure.py` lines 60 and `fhir4ds/connection.py` lines 76,82,86).
- The `source_table` default is `"resources"`, matching the FHIRDataLoader schema and the `attach()` view name; passing None switches to per-type pluralized tables (e.g. `patients`) — a silent behavioural switch (`fhir4ds/__init__.py` lines 48-51, `fhir4ds/__init__.py` lines 78).
- `attach`/`detach` and `create_connection` enforce a strict `SourceAdapter` isinstance check: duck-typed adapters with the right methods but not the class are rejected despite the error message suggesting only the methods matter (`fhir4ds/__init__.py` lines 130,150; `fhir4ds/connection.py` lines 87).
- `allow_unsigned_extensions` defaults to True in `create_connection`; production callers should pass False. A plain `duckdb.connect()` does not get the dev bundle (`fhir4ds/connection.py` lines 13, per `fhir4ds/tests/test_qa_v0029_d10.py` lines 56).
- The explicit `allow_unsigned_extensions` always wins over the same key in user kwargs because it is spread after `**kwargs` (`fhir4ds/connection.py` lines 78).
- Ordering in `create_connection` matters: UDFs are registered before the source is mounted, so adapter `register()` may rely on UDFs existing (`fhir4ds/connection.py` lines 81-92). With `register_udfs=False`, `valueset_cache` is silently ignored (`fhir4ds/connection.py` lines 15, `fhir4ds/connection.py` lines 81-83).
- In `fhir4ds/core.py`, many failures are deliberately swallowed to keep registration idempotent: `remove_function` errors (`fhir4ds/core.py` lines 29-31), `create_function` conflicts (`fhir4ds/core.py` lines 265-275), macro registration failures (`fhir4ds/core.py` lines 300-305).
- `_function_exists` must fully drain results with `fetchall` — on DuckDB 2.0 an undrained parameterized result blocks later `create_function` with ResourceInUseException (`fhir4ds/core.py` lines 199-212).
- Planner tuning applies only on DuckDB >= 2.0 (version parsed by regex) and mutates session state (division-by-zero returns NULL, single-arrow lambda enabled); users can restore defaults with SET (`fhir4ds/core.py` lines 342-344, `fhir4ds/core.py` lines 347-364).
- `register` raises TypeError for None/non-connection and re-raises ConnectionException with an actionable message for closed connections (`fhir4ds/core.py` lines 419-433).
- In `evaluate_measure`, `output_columns=None` is deliberately omitted from the delegated call (None means "return all CQL definitions"); extra kwargs are forwarded verbatim, so typos surface only as evaluator errors; `closure_loaded=True` requires the caller to have loaded the terminology_closure table (`fhir4ds/measure.py` lines 87-89, `fhir4ds/measure.py` lines 90, `fhir4ds/measure.py` lines 48-51).
- `run_sql` defaults `lint=True`, so generated/loaded SQL is linted unless explicitly disabled (`fhir4ds/__init__.py` lines 78).
- `__all__` in `fhir4ds/__init__.py` lines 157-184 is the authoritative public list; the docstring mentions dqm but exports no dqm symbols, and `create_cql_http_server` is an alias of `cql.fhir_server.create_http_server` with the original name not exported (`fhir4ds/__init__.py` lines 33, `fhir4ds/__init__.py` lines 168).

## Open questions

- Do `generate_view_sql`/`run_sql`/`parse_view_definition`/`attach`/`detach` have any non-test callers? None were found outside the package docs (`fhir4ds/__init__.py` notes).
- Does `create_connection()` auto-register UDFs for the docstring's duckdb fhirpath string-UDF example? `fhir4ds/core.py` lines 394 suggests registration is usually automatic, but the example's requirements are unverified (`fhir4ds/__init__.py` notes).
- Does `duckdb.connect(config=...)` accept positional-style kwargs on older DuckDB versions? Only `config=` usage is shown (`fhir4ds/connection.py` notes).
- The exact behavior of fhir4ds.attach and `FHIRDataLoader` for separate loading was not verified from the connection notes (`fhir4ds/connection.py` notes, docstring lines 42-43).

