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

## Round 2 (code review 2, 2026-12-30)

**REV2-001 (CRITICAL, 1.5.6 slot).** The Round 1 DECIMAL overloads were declared with the
incomplete `LogicalTypeId::DECIMAL` and relied on DuckDB to complete it. DuckDB 2.0.1 does
(`ResolveIncompleteArgumentTypes`, `function_binder.cpp:1522-1534`, before `resolve_types`);
DuckDB 1.5.6 does not (0 hits in its `function_binder.cpp`): after `bind` (`:641-646`),
`CastToFunctionArguments` (`:282-309`) would cast the `DECIMAL(9,8)` operand to the incomplete
type (cast cost 0, `cast_rules.cpp:543-546`), a type with no width, scale or physical type
(`types.cpp:1491-1496`). Every DECIMAL `predecessor of` / `successor of` / `HighBoundary` /
`LowBoundary` on the default slot would have failed at run time. Fix: both bind shims write the
operand's own type into `arguments[0]` (`ResolveDecimalStep` / `ResolveDecimalBoundary` on 2.0,
`BindDecimalStep` / `BindDecimalBoundary` on 1.5.6, the `NopDecimalBind` pattern of DuckDB's own
`arithmetic.cpp:303`); the boundary overloads, which had no callback at all, are registered by
`RegisterDecimalBoundaryScalar`. A non-DECIMAL operand of the boundary overloads throws
`InternalException` at bind (unreachable by cast cost on both trees).

**REV2-002 / REV2-004.** The collapse merge window (`extend_high`, `cql_extension.cpp`) called
`ApplyQuantityAtInputPrecision` uncaught, so `collapse(... per 2 days)` over a high bound at
`@9999-12-31` raised natively while Python kept the unextended bound. Decision (CQL 1.5 §9.1
Collapse: intervals whose boundaries overlap or meet within `per` merge; §1.6/§1.7: the type
ends at `@9999-12-31` / `@9999-12-31T23:59:59.999`): an extension that leaves the range reaches
every point of the type, so the window stops at the type maximum in BOTH engines
(`MaxCqlDateTimeLike`; Python `_extend_bound_by_per`, which tells a range stop from an
unsupported operand by a zero-quantity probe of `dateAddQuantity`). The range signal is now a
dedicated `CqlDateTimeRangeError` (a `std::exception`), caught at exactly four sites.

**REV2-003 / REV2-005.** `test_cql_temporal_arithmetic_boundary_overflow_remains_invalid_per_official_conformance`
is `test_cql_temporal_arithmetic_in_range_regression`; `_point_same_as_interval_boundary_at_precision`
is `_point_is_unit_interval_at_precision`.

**Not changed.** REV2-008 (`int32_t int_value = static_cast<int32_t>(effective_value)`): every
caller of `ApplyQuantityAtInputPrecision` first applies `IsSupportedDateQuantityValue` (year
10000, month 120000, week 600000, day 4e6, hour 1e8, minute 6e9, second 3.456e11, millisecond
3.456e14), and the largest of those is 3.6e14 after conversion to milliseconds, inside int64; the
int32 paths (year, month, week x 7) stay below 2^31. The wrap is unreachable; no guard added.

## Round 2 verification without a build

- `cql_extension.cpp` passes `g++ -std=c++17 -fsyntax-only` against BOTH vendored header trees:
  `extensions/fhirpath/duckdb/src/include` (v1.5.6; 0 errors, 0 warnings) and
  `extensions/cql/duckdb/src/include` (v2.0.1; 0 errors, the pre-existing deprecation notes only).
  The 1.5.6 branch is the one the round-1 handoff could not compile.
- New `fhir4ds/cql/duckdb/tests/integration/test_collapse_per_range_parity.py` (three surfaces,
  27 ids): desktop 9 and Python-only 9 pass; C++-only 4 pass and 5 fail BY DESIGN on the pre-fix
  bundle: `cpp_only-days-overflow`, `cpp_only-datetime-overflow`, `cpp_only-seconds-overflow`,
  `cpp_only-years-overflow`, `cpp_only-months-overflow`. Together with the 18 Round 1 ids they are
  the native acceptance list for the rebuild, to be run on BOTH slots.
