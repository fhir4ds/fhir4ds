# 0014. Bulk row writes go through one dispatch, and the appender is used only where it is faster

**Status:** accepted (2026-12-22, AMUX-50)

## Context

fhir4ds wrote rows one prepared statement at a time with `executemany` in seven
places: the dedup audit, the match audit, the matching field index and patient
membership, the cleanroom `flatten_view` staging table, the PIQI resources
table, and the target-patient table the HAPI and Mongo materialization paths
fill before each execution. On DuckDB 2.0.1 that costs about 0.5 ms for the
first row and 0.2 ms for each further one, whatever the table.

DuckDB 2.0 adds a native appender to its Python client (`connection.appender`,
`append_rows`, `flush`). DuckDB 1.x has none, and the project supports both
lines (DuckDB 2.0.x on Python 3.11+, 1.5.x below that). The version string was
already being parsed in four places by hand (`core.py`, `sources/filesystem.py`,
and `startswith("2.")` in the two engine loaders).

Measured on DuckDB 2.0.1, Python 3.11, per call:

| rows | `executemany` | appender |
|---|---|---|
| 1 | 523 µs | 798 µs |
| 2 | 744 µs | 804 µs |
| 3 | 960 µs | 806 µs |
| 8 | 1,948 µs | 816 µs |
| 1,000 | 203,133 µs | 1,806 µs |

The appender has a fixed cost per write (about 0.6 ms to open and flush, plus
0.2 ms to finish any result the caller left open) and almost none per row.

## Decision

- One detection helper: `fhir4ds/duckdb_version.py` (`running_version`,
  `parse_version`, and the one release-string pattern, which `native_slots`
  shares). It reads the module version on every call and caches the parse per
  string, so the test suite's runtime switch of `duckdb.__version__` is
  honoured. Nothing else in non-test code parses or compares the version
  string. Four lines in total still read it: the engine loaders hand it to
  `native_slots` and into messages, and the devserver shows it to a user.
- One write helper: `fhir4ds/bulk_insert.py` (`insert_rows`). Every plain bulk
  `INSERT` in the package goes through it. It takes a raw table name and raw
  column names and quotes them itself, so no call site builds an identifier. On DuckDB 2.x a batch of
  `_APPENDER_MIN_ROWS` (3) or more rows uses the appender; anything smaller,
  and everything on DuckDB 1.x, uses the prepared statement with the same SQL
  the call sites used to write by hand.
- The version decides whether the appender exists; the batch size decides
  whether it is used.
- Only plain `INSERT` goes through it. `INSERT OR IGNORE`, `INSERT OR REPLACE`
  and `ON CONFLICT DO UPDATE` keep their own statements: the appender's
  `upsert` action replaces a whole row on a key and is not the same operation.
- The helper finishes an unread `SELECT` result on the connection before using
  the appender. An appender refuses to write while such a result is open
  (`ResourceInUseException`); `executemany` did not care, and any statement the
  caller ran next would have discarded that result anyway.

## Consequences

- Same data on both paths for every successful write, pinned by tests that
  write the same rows through each and compare a content hash: loose value
  conversion, `DEFAULT` for omitted columns and constraint failures behave the
  same.
- The two paths differ only when a row cannot be written. The prepared
  statement keeps the rows before the failing one, as `executemany` always has.
  The appender converts a whole call before inserting any of it, so a failed
  call leaves the table unchanged (measured to two million rows). No caller
  relies on the rows a failed call leaves behind.
- Throughput on the public paths, DuckDB 2.0.1, same corpus before and after:
  target-table execution of 20,000 patients 3.38 s to 0.017 s (197×);
  `record_dedup_audit_many` 1,543 to 12,772 rows/s (8.3×); `flatten_view`
  2,114 to 12,369 rows/s (5.9×). Writes of one or two rows are unchanged
  (1.00 and 1.00; 0.998 and 0.993 over four interleaved rounds).
- DuckDB 1.x is unchanged in behaviour and in speed: the same statement with
  quoted identifiers times the same as the bare one (−9 to +4 µs per call).
- A one- or two-row write costs about 2 % more on DuckDB 2.0.1, because the
  quoted statement is longer (median ≈16 µs on a ≈900 µs call). Accepted:
  small writes are not a bulk path, and quoting is what keeps an identifier
  from being SQL.
- Two tripwires in `fhir4ds/tests/test_bulk_insert.py` list exactly what is
  allowed: every `executemany` outside tests by file and line (with a reason),
  and every line that reads the version string. A new one fails with its line
  shown. Both were checked to fail on a planted violation.
- `_APPENDER_MIN_ROWS` is a measurement on one release. Re-measure it if the
  appender's fixed cost changes, and change the constant, not the call sites.
- Not done here, by the card's boundary: the Arrow `register` + `INSERT SELECT`
  paths in `FHIRDataLoader` are untouched (they do not build Python rows), and
  read-side NDJSON streaming is out of scope (AMUX-39).
- Pinned by `fhir4ds/tests/test_bulk_insert.py` and
  `fhir4ds/tests/test_duckdb_version.py`. Evidence:
  `fhir4ds-private/docs/prompts/.ai_loop/20261222-amux-50/evidence/`.
