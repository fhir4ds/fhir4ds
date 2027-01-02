# CQL runtime date/time fixes for the cql-tests a29e1da pin (2026-12-30)

Eleven cells of the corpus at cqframework/cql-tests `a29e1da` failed at the gate
(2489/2502) on two runtime root causes.  Each fix landed in BOTH engines (the
Python fallback UDFs and `extensions/cql/src/cql_extension.cpp`) with a
three-surface parity test,
`fhir4ds/cql/duckdb/tests/integration/test_cql_tests_a29e1da_datetime_parity.py`
(C++ only / desktop / Python only).

| Cells | Root cause | Rule (CQL 1.5 reference) | Fix |
|---|---|---|---|
| DateTimeAddInvalidYears, DateTimeAddDaysToMaximumOverflow, DateTimeAddMillisecondToMaximumOverflow, DateAddDayToMaximumOverflow, DateTimeSubtractInvalidYears, DateTimeSubtractDayFromMinimumUnderflow, DateTimeSubtractMillisecondFromMinimumUnderflow, DateSubtractDayFromMinimumUnderflow (CqlDateTimeOperatorsTest, PR #219) | `dateAddQuantity` wrapped every `ValueError`/`OverflowError` of the shift in a raised `ValueError`; natively `ValidateCqlDateTimeRange` threw `InvalidInputException` | Date "@0001-01-01 to @9999-12-31" (§1.6), DateTime "@0001-01-01T00:00:00.0 to @9999-12-31T23:59:59.999" (§1.7); Arithmetic Operators header: overflow "will result in null, rather than a run-time error" (§6) | Python: the year is checked before `replace` for years/months; the fixed units go through `_shift_within_cql_range` (`datetime`'s `OverflowError` → None). C++: the three Add/Subtract scalars catch the range signal and set NULL |
| ToTime2, ToTime3, ToTime4 (CqlTypeOperatorsTest, PR #222) | `ToTime` accepted a trailing `Z` / `+hh:mm` and normalized it away (an earlier round ranked the then-fixtures over the spec prose) | §3.26 ToTime: "the string to be formatted using ISO-8601 time representation hh:mm:ss.fff"; "If the input string is not formatted correctly ... the result is null"; §3.16 ConvertsToTime: true if its argument can be converted | `_is_valid_cql_time` rejects a tz group; `ConvertsToTime` follows. C++: `ToDateValidTimePrefix` split out of `ToDateValidTimeAndTz`, `ConvertsValidTimeText` requires the prefix to cover the whole string |

`dateAddQuantity` / `dateSubtractQuantity` are Python-preferred on desktop
(`_PYTHON_PREFERRED_CPP_CONFLICTS`), so the gate itself runs the Python code;
the C++ change matters for the no-Python surface and the WASM build.  The apps'
own CAST-based `ToTime` macros (`web/cql-clinic`, `web/wasm-demo`) are the
already-registered gap `bundle-drift-cql-clinic-wasm-demo`.

## Expectations that changed in existing tests

`test_conversion_check_parity.py` (ConvertsToTime of an offset-bearing string
true → false, ToTime → null), `test_temporal_complex_parity.py`
(`ToTime('T10:00:00Z')` → null; the overflow test keeps only its in-range
controls).  `test_core_forced_backend_parity.py` compares native and Python
on exactly these inputs and is green again once the bundles are rebuilt.

## Verification without a rebuild

Python-only and desktop surfaces green on both interpreters; the native-bound
ids of the new parity file stay red until the orchestrator rebuilds every slot.
`cql_extension.cpp` passes `-fsyntax-only` with the build-tree include flags
(duckdb 2.0.0 submodule headers); the native answers are unverified.
