# fhir4ds — working notes

Architecture overview: [docs/architecture/fhir4ds.md](../docs/architecture/fhir4ds.md).

## Where things live

- `fhir4ds/__init__.py` — package entry point and public API (`run_sql`, `generate_view_sql`, `attach`/`detach`, re-exports). `__all__` here is the authoritative public list.
- `fhir4ds/connection.py` — the DuckDB connection factory (`create_connection`): open connection, register UDFs, optionally mount a SourceAdapter as the `resources` view.
- `fhir4ds/core.py` — UDF registration (`register`, `register_cql`, `register_fhirpath`): FHIRPath + CQL, C++ extension first with Python fallback, valueset macros, DuckDB 2.x planner tuning.
- `fhir4ds/measure.py` — thin wrapper around the cql subpackage evaluator (`evaluate_measure`).
- The real machinery is in subpackages (fhirpath, cql, viewdef, sqlquery, sources, dqm, serve, mcp, cli); root files only re-export and delegate.

## Rules to keep

- Keep viewdef, sqlquery, and the cql evaluator imports lazy inside function bodies (`fhir4ds/__init__.py` lines 60-62, `fhir4ds/measure.py` lines 60, `fhir4ds/connection.py` lines 76,82,86) — this keeps `import fhir4ds` cheap and avoids import cycles.
- In `create_connection`, register UDFs before mounting the source (`fhir4ds/connection.py` lines 81-92); adapters may rely on UDFs existing.
- Keep `__all__` in `fhir4ds/__init__.py` lines 157-184 in sync with any public API change.
- Preserve the strict `SourceAdapter` isinstance check in `attach`/`detach`/`create_connection` (`fhir4ds/__init__.py` lines 130,150, `fhir4ds/connection.py` lines 87).
- In `evaluate_measure`, keep `output_columns=None` omitted from the delegated call rather than passed through (`fhir4ds/measure.py` lines 87-89).

## Traps

- Passing `source_table=None` silently switches to per-type pluralized tables (`patients`, …) instead of the default `resources` view (`fhir4ds/__init__.py` lines 48-51, `fhir4ds/__init__.py` lines 78).
- `create_connection` defaults `allow_unsigned_extensions=True` for the dev bundle; a plain `duckdb.connect()` does not get it (`fhir4ds/connection.py` lines 13).
- A duck-typed adapter with `register()`/`unregister()` methods is still rejected if it is not a `SourceAdapter` (`fhir4ds/connection.py` lines 87).
- `fhir4ds/core.py` swallows many registration failures on purpose (idempotency) — `remove_function` (`fhir4ds/core.py` lines 29-31), `create_function` conflicts (`fhir4ds/core.py` lines 265-275), macro failures (`fhir4ds/core.py` lines 300-305). Don't "fix" these into hard errors without understanding the C++/Python fallback dance.
- `_function_exists` must fully drain results with `fetchall`; on DuckDB 2.0 an undrained result blocks later `create_function` with ResourceInUseException (`fhir4ds/core.py` lines 199-212).
- Planner tuning mutates session state (division-by-zero → NULL, single-arrow lambdas) on DuckDB >= 2.0; users can SET back (`fhir4ds/core.py` lines 347-364).
- `register_udfs=False` silently ignores `valueset_cache` (`fhir4ds/connection.py` lines 15, `fhir4ds/connection.py` lines 81-83).
- Extra kwargs in `evaluate_measure` are forwarded verbatim to the evaluator — typos surface only as evaluator errors (`fhir4ds/measure.py` lines 90).

## Tests

Run the package tests with:

    python3 -m pytest fhir4ds/tests -q

(Subpackages carry their own test suites, e.g. `fhir4ds/dqm/tests`, `fhir4ds/sources/tests`, `fhir4ds/viewdef/tests`, `fhir4ds/sqlquery/tests`, `fhir4ds/serve/tests`.)

