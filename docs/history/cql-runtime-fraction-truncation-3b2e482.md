# Fractional seconds past milliseconds in DateTime/Time strings (cql-tests 3b2e482, 2026-12-30)

Sixteen cells of the corpus at cqframework/cql-tests `3b2e482` failed at the gate
(2511/2527), all in `CqlTypeOperatorsTest` (PR #224, issue #199 / FHIR-60573).
One runtime root cause, fixed in BOTH engines, pinned by a three-surface parity
test, `fhir4ds/cql/duckdb/tests/integration/test_cql_tests_3b2e482_fraction_truncation_parity.py`
(C++ only / desktop / Python only).

| Cells | Root cause | Rule | Fix |
|---|---|---|---|
| StringToDateTimeFractionTruncated, StringToTimeFractionTruncated, ToDateTimeFraction{NotNull,TruncatedNotRounded,TruncatedMillisecond,TruncatedKeepsSecond,TruncatedKeepsYear,TruncatedAtMaximum}, ConvertsToDateTimeFraction{,AtMaximum}, ToTimeFraction{NotNull,TruncatedNotRounded,TruncatedMillisecond,TruncatedKeepsSecond}, ConvertsToTimeFraction{,AtEndOfDay} | The string gates of `ToDateTime` / `ToTime` / `ConvertsToDateTime` / `ConvertsToTime` (also `convert ... to DateTime / Time`) capped the fractional seconds at three digits: Python `_DATETIME_RE` / `_TIME_RE` (`\d{1,3}`), C++ `ToDateValidTimePrefix` (`digits > 3` → invalid). A longer fraction made the string "not formatted correctly" → null / false | ToDateTime "expects the string to be formatted using the ISO-8601 datetime representation YYYY-MM-DDThh:mm:ss.fff(Z|((+\|-)hh:mm))" and, "as with Date and Time literals, DateTime values may be specified to any precision" (CQL 1.5 §3 ToDateTime); the DateTime range ends `@9999-12-31T23:59:59.999` "with a 1 millisecond step size" (§1.7), the Time range `@T23:59:59.999` (§1.14); a value is "quantized to the millisecond by truncating any additional digits, not by rounding" (cql-tests `33587d2`, issue #199): `.9996` is `999`, never a carry into the next second / day / year | Python: the fraction group is `\d+`; `ToDateTime` / `ToTime` emit the text cut to three digits (`_truncated_to_millisecond`). C++: `ToDateValidTimePrefix` accepts one-or-more digits; `ToDateTruncateFraction` in `ToDateTimeFunc` / `ToTimeFunc`. `cql/datetime.cpp` reads the fraction digit by digit (`strtol` saturates past 18 digits) |

The `@` literal path already truncated (translator `_translate_time_literal`, C++
`DateTimeValue::parse`), so the corpus' literal cells (`CqlTypesTest`) were green.
FHIRPath has no shared parser and was not touched. The `ToString` macro's
`[0-9]{1,3}` shape needs no change: the `To*` scalars now write the value at
millisecond precision. `ToDate` / `ConvertsToDate` accept the longer fraction
through the same gate and still drop the time.

## Verification without a rebuild

Python only: all 16 cells and every control green on both interpreters; desktop
green except the native-bound `ConvertsToDateTime` / `ConvertsToTime` cells and
the value-shape controls. `cql_extension.cpp` and `cql/datetime.cpp` pass
`-fsyntax-only` against the 2.0.1 submodule headers (the build-tree
`compile_commands.json` flags); no 1.5.6 header tree was available on this
machine. The native answers are unverified until the orchestrator rebuilds every
slot (native and WASM).
