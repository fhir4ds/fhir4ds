# fhir4ds — working notes

Working rules for editing the top-level files of the `fhir4ds` package (`fhir4ds/__init__.py`, `fhir4ds/connection.py`, `fhir4ds/core.py`, `fhir4ds/measure.py`, `fhir4ds/native_slots.py`, `fhir4ds/duckdb_version.py`, `fhir4ds/bulk_insert.py`). Architecture overview: [docs/architecture/fhir4ds.md](../docs/architecture/fhir4ds.md).

## Where things live

- `fhir4ds/__init__.py` — the public facade: re-exports (`register`, `register_fhirpath`, `register_cql`, `create_connection`, `evaluate_measure`, ...) and thin wrappers (`generate_view_sql`, `run_sql`, `parse_view_definition`, `attach`, `detach`). `__all__` (`fhir4ds/__init__.py:157`) is the authoritative public list.
- `fhir4ds/connection.py` — `create_connection`, the DuckDB connection factory (open, register UDFs, optionally mount a SourceAdapter as the resources view).
- `fhir4ds/core.py` — UDF registration core (`register`, `register_cql`, `register_fhirpath`, ValueSet-cache helpers, DuckDB 2.x tuning).
- `fhir4ds/measure.py` — `evaluate_measure`, a thin validated wrapper delegating to the cql subpackage evaluator.
- `fhir4ds/native_slots.py` — the single authority for bundled native-engine version slots (`SUPPORTED_SLOTS`, `resolve_no_matching_slot`, ...).
- `fhir4ds/duckdb_version.py` — the one place the DuckDB version string is parsed (`running_version`, `parse_version`).
- `fhir4ds/bulk_insert.py` — the one way to insert many rows (`insert_rows`): DuckDB 2.x native appender for a batch of 3 or more rows, otherwise a prepared statement.

## Rules to keep

- Keep viewdef and sqlquery imports lazy inside function bodies in `fhir4ds/__init__.py` (`fhir4ds/__init__.py:60`, `fhir4ds/__init__.py:109`); importing `fhir4ds` must stay cheap and must not pull those modules in.
- Keep `fhir4ds/connection.py` imports lazy too (`fhir4ds/connection.py:76`, `fhir4ds/connection.py:86`) — missing duckdb or broken core/sources must surface at call time, not import time.
- In `create_connection`, keep the order: UDFs registered before the source is mounted (`fhir4ds/connection.py:81`); adapters may rely on UDFs existing.
- Keep the explicit `allow_unsigned_extensions` spread after **kwargs so it always wins (`fhir4ds/connection.py:78`).
- Keep the broad-but-deliberate exception tolerance in `fhir4ds/core.py` registration paths (remove_function `fhir4ds/core.py:29`, create_function conflicts `fhir4ds/core.py:265`, macros `fhir4ds/core.py:300`) — they make registration idempotent.
- `_function_exists` must fully drain results with fetchall; on DuckDB 2.0 an undrained parameterized result blocks later create_function (`fhir4ds/core.py:199`).
- Keep native-slot version matching EXACT on the release triple, not semver-compatible (`fhir4ds/native_slots.py:50`, `fhir4ds/native_slots.py:58`); both engine loaders consult this file so they cannot disagree.
- Add new bundled DuckDB versions to `SUPPORTED_SLOTS` (`fhir4ds/native_slots.py:19`); a dropped or future patch release is an error, not a silent neighbour-binary fallback.
- Treat `False` from `resolve_no_matching_slot` as Python-fallback success, not failure (`fhir4ds/native_slots.py:97`).
- Any code that behaves differently per DuckDB version asks `fhir4ds.duckdb_version.running_version()`; code that needs the text itself (a message, a recorded fact, a hand-off to `native_slots.suffix_for`) asks `fhir4ds.duckdb_version.version_text()`. Never read or write `duckdb.__version__` elsewhere: `fhir4ds/tests/test_bulk_insert.py::ALLOWED_VERSION_LINES` lists the exact lines allowed, and the guard fails both on a new line and on a listed line that no longer exists. The one write is the profiler's fallback spoof (`fhir4ds/profile/capture.py::_Capture._register`), restored in its `finally`. Lesson (FHIR4-184): two PRs that each pass CI can fail together when one adds a guard and the other adds what it guards; the guard runs on the combined tree only after both merge. Decision: [ADR 0014](../docs/adr/0014-bulk-row-writes-go-through-one-dispatch-and-the-appender-only-where-it-is-faster.md).
- A plain bulk `INSERT` goes through `fhir4ds.bulk_insert.insert_rows`, never a hand-written `executemany` (`fhir4ds/tests/test_bulk_insert.py` fails on a new one). Pass raw table and column names; the helper quotes them. Conflict-shaped statements (`OR IGNORE`, `OR REPLACE`, `ON CONFLICT DO UPDATE`) keep their own SQL.
- In `fhir4ds/measure.py`, keep `output_columns=None` omitted from the delegated call — None means "return all CQL definitions" (`fhir4ds/measure.py:87`); and keep closure_loaded=False as the default to preserve byte-identical SQL output (`fhir4ds/measure.py:48`).
- Export changes go through `__all__` in `fhir4ds/__init__.py`.

## Traps

- `source_table=None` silently switches to per-type pluralized tables (e.g. patients) instead of the default `"resources"` (`fhir4ds/__init__.py:78`).
- `attach`/`create_connection` reject duck-typed adapters with strict isinstance on `SourceAdapter` (`fhir4ds/__init__.py:130`, `fhir4ds/connection.py:87`), even though the error message suggests only the methods matter.
- `allow_unsigned_extensions` defaults to True (`fhir4ds/connection.py:13`) — pass False in production; a plain duckdb.connect() does not get the dev bundle (`fhir4ds/tests/test_qa_v0029_d10.py:56`).
- register_udfs=False silently ignores valueset_cache (`fhir4ds/connection.py:15`).
- `fhir4ds/core.py` tuning mutates session state on DuckDB >= 2 (division-by-zero returns NULL, single-arrow lambda enabled); users can restore with SET.
- `FHIR4DS_ALLOW_PYTHON_FALLBACK` is not truthiness-parsed: only 1/true/yes/on enable it (`fhir4ds/native_slots.py:42`); `FHIR4DS_REQUIRE_CPP=1` still raises even with an override or the forced-Python switch (`fhir4ds/native_slots.py:106`).
- Only an exact supported release matches a slot: `1.5.6-dev123`, `1.5.6rc1` and `1.5.7` get no suffix and raise the no-slot error (`fhir4ds/native_slots.py` `suffix_for`).
- `insert_rows` is slower than `executemany` for one or two rows on DuckDB 2.x if forced onto the appender (about 0.8 ms against 0.5 ms); the size threshold exists for that reason. Do not lower `_APPENDER_MIN_ROWS` without measuring.
- The appender writes nothing when any row of a call fails; the prepared statement keeps the rows before the failing one. Do not rely on what a failed call leaves behind (`fhir4ds/bulk_insert.py`).
- Extra kwargs in `evaluate_measure` are forwarded verbatim to the evaluator, so typos surface only as evaluator errors (`fhir4ds/measure.py:90`).
- Wrong-typed input to `generate_view_sql` raises TypeError (`fhir4ds/__init__.py:71`); ViewDefinition instances pass through unvalidated.

## Tests

Run the package tests with:

```
python3 -m pytest fhir4ds/tests -q
```

