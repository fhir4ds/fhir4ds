# CQL runtime interval fix for the cql-tests a29e1da pin (2026-12-30)

Two cells of the refreshed corpus (cqframework/cql-tests `a29e1da`, PR #215 for
issue #214) failed at the gate: `TimeProperContainsPrecisionStart` and
`TimeProperInPrecisionStart` (both `version="1.0"`).  Upstream renamed the two
cells `...PrecisionFalse` and flipped the oracle to `true`.

| Cells | Root cause | Rule (CQL reference) | Fix |
|---|---|---|---|
| TimeProperContainsPrecisionStart, TimeProperInPrecisionStart | the precision lowering of the POINT overload of `properly includes` built its "not a unit interval" clause as `NOT (start same as point OR end same as point)`, the Java strict reading (clinical_quality_language#1854) that the corpus had already superseded for the no-precision overload (FHIR4-135) | Properly Includes / Properly Included In: "true if the interval contains (i.e. includes) the point, and the interval is not a unit interval containing only the point" - the excluded case is start AND end equal to the point at the precision | `_point_same_as_interval_boundary_at_precision` (`fhir4ds/cql/translator/expressions/_operators.py`) joins the two `cqlSameAsP` calls with AND |

No UDF changed: the clause is lowered once in the translator, so the Python
fallback and the native engine move together and no rebuild is needed.  With
it, `Interval[@T12:00:00.001, @T21:59:59.999] properly includes second of
@T12:00:00` is true because `includes` at second precision is true (same
second, `TimeSameOrAfterSecondTrue1`) and the interval is not a unit interval;
`Interval[@T12:00:00, @T12:00:00] properly includes second of @T12:00:00` stays
false, and the millisecond-precision cells (`...PrecisionNull`) stay null.
Date and DateTime carry the same clause.

Regression test:
`fhir4ds/cql/duckdb/tests/integration/test_cql_tests_915af70_runtime_parity.py::test_properly_includes_a_point_at_a_precision_excludes_only_the_unit_interval`
(23 expressions on C++ only / desktop / Python only).  On the old lowering the
Python-only surface fails 8 of the 23; with the fix the file and the interval
parity files pass on Python 3.10 / DuckDB 1.5.6 and Python 3.11 / DuckDB 2.0.1
(519 passed, 7 xfailed each), including the native surfaces on the committed
bundles, and the CQL gate is 2502/2502.
