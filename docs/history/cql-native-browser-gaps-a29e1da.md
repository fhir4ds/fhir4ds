# Native CQL browser gaps at cql-tests a29e1da (2026-12-30)

Engineer "native", bug_fix round 6, branch `fix/cql-tests-pin-refresh`. Both issues are
deficits of the native scalars (the browser runs only those): desktop answers through the
Python UDFs for the same names and was already right.

## BUGFIX-206 — `ConvertsToDate` of a DateTime string was false natively

`ConvertsToDate('2014-01-01T12:30:00')` (and the `.000` text the translator emits for a
DateTime argument) answered FALSE natively while native `ToDate` of the same string answered
`2014-01-01`. CQL 1.5 §3.16: ConvertsToDate(String) is true when ToDate(String) is not null;
§3.25 ToDate(String) accepts a datetime formatted string and ignores the time (cql-tests a29e1da
`CqlTypeOperatorsTest.xml` ConvertsToDateFromDateTime / ConvertsToDateIgnoresTime /
ConvertsToDateInvalidTime, upstream PR #207). Root cause: the string branch for the DATE target
was `ConvertsValidDateText`, which requires the date prefix to cover the whole string
(`extensions/cql/src/cql_extension.cpp:9146`). Fix: the DATE target uses the DateTime predicate
`ConvertsValidDateTimeText` (date prefix at position 10, `T`, `ToDateValidTimeAndTz`),
`cql_extension.cpp:9530`. Nothing else moved: `ConvertsToDateTime` (same predicate),
`ConvertsToTime` (time-only grammar, §3.26) and the other `ConvertsTo*` targets were checked and
are consistent with their `To*` twins.

## BUGFIX-207 — `predecessor of 1.00000000` lost the authored scale natively

The translator emits `predecessorOf(1.00000000)`; DuckDB types that literal DECIMAL(9,8). The
native registration had only VARCHAR / BIGINT / DOUBLE overloads, so the DECIMAL bound to
DOUBLE: `1.00000000` read as `1`, the step fell back to 0.1 and the engine answered `0.9` /
`1.1` where CQL 2.0 §22.25/§22.26 ("1 * the precision of the argument") and cql-tests a29e1da
`CqlArithmeticFunctionsTest.xml` DecimalMostPrecisePredecessor / Successor say `0.99999999` /
`1.00000001`. Fix: `LogicalTypeId::DECIMAL` overloads of `predecessorOf` / `successorOf`
(`cql_extension.cpp:10703-10704`). DuckDB resolves the incomplete DECIMAL parameter to the
operand's own DECIMAL type and gives it a cast cost of 0, below DOUBLE (104), so Integer still
binds BIGINT (101) and a real DOUBLE column keeps its overload. The exec reads the declared
scale from the vector type and steps the unscaled integer (`cql::decimal_units_step`,
`cql/boundary.cpp:993`): NULL outside the CQL Decimal range +/-99999999999999999999.99999999
(§6 Arithmetic Operators header), scale 0 stepping by 10^-8 (what `udf/math.py::_decimal_step`
does), result type one integer digit wider at bind time (`resolve_types` on DuckDB 2.0,
`bind` on 1.5.6, `cql_extension.cpp:8434` / `:8447`). A step no DECIMAL(38, scale) can hold is
NULL (only reachable past scale 17).

Same class, found while checking the other operands and fixed with DECIMAL overloads returning
VARCHAR: `HighBoundary(1.00000000, 8)` answered 1.99999999 and `LowBoundary(1.00000000)` 1.0
natively (`cql_extension.cpp:10705-10712`, `DecimalBoundaryFunc`). Integer, Date, DateTime, Time
and Quantity operands never met the DOUBLE capture: Integer binds BIGINT, the rest are VARCHAR
text or JSON. Not changed, out of area: the Python `predecessorOf` UDF receives a DECIMAL as
VARCHAR text, so a hand-written SQL `predecessorOf(2.5::DECIMAL(3,2))` steps by 0.1 on desktop
and by 0.01 natively; CQL literals carry their authored digits, so no corpus cell reaches it.

## Verification without a build

- `cql_extension.cpp` and `cql/boundary.cpp` pass `g++ -fsyntax-only` against the duckdb 2.0.1
  source headers in `extensions/cql/duckdb` (`-std=c++17`); `cql/boundary.cpp` also compiles at
  `-std=c++11`. No 1.5.6 header tree is on this machine, so the 1.5.6 `bind` branch is unverified.
- `cql::decimal_units_step` + `decimal_units_text` were run standalone against
  `udf/math.py::_step_value` on 52 Decimal cases (scales 0 to 17, both directions, the range
  extremes): 50 agree; the 2 others are Python's 28-digit context rounding a 37-digit operand.
- `fhir4ds/cql/duckdb/tests/integration/test_cql_tests_a29e1da_native_gaps_parity.py`
  (new, three surfaces): desktop 56 and Python-only 56 pass plus the translator test; on the
  C++-only surface 38 pass and 18 fail by design on the pre-fix bundles: `ordinal-0`,
  `ordinal-1`, `boundary-0`, `boundary-2`, `boundary-4`, `boundary-5`, `converts-0`,
  `converts-1`, `converts-4`, `converts-5`, `converts-6`, `converts-7`, `udf-1`, `udf-11`,
  `udf-12`, `udf-13`, `udf-14`, `udf-15`. They are the native acceptance list for the rebuild,
  with the four corpus cells above and the Tier A/C runs that let the orchestrator delete the
  ledger entries `parity-gap-cql-convertstodate-datetime-string` and
  `parity-gap-cql-ordinal-decimal-authored-scale`.
