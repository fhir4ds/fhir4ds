# A DateTime point on the boundary of a millisecond interval (cql-tests `cbba01a`, 2026-12-30)

Three cells of `CqlIntervalOperatorsTest.xml` (upstream PR #225, commit `627d1f7`) test a
DateTime point LESS precise than the millisecond interval it is tested against, on the
interval's first and last day. Gate 2580/2591 before the fix.

| cell | expression | fixture | engine before |
|---|---|---|---|
| `DateTimeInSecondPrecisionAtMillisecondStart` | `@2024-01-01T00:00:00 in Interval[@2024-01-01T00:00:00.000, @2024-12-31T23:59:59.999]` | `true` | `false` |
| `DateTimeInDayPrecisionAtMillisecondStart` | `@2024-01-01T in Interval[…]` | `null` | `false` |
| `DateTimeInDayPrecisionAtMillisecondEnd` | `@2024-12-31T in Interval[…]` | `null` | `true` |

## Rule

CQL reference, **In**: "Comparisons of values are performed with the same semantics as
specified for comparison of the point type." **Greater Or Equal / Less Or Equal**: "the
comparison is performed by considering each precision in order … if one input has a value
for the precision and the other does not, the comparison stops and the result is null …
for the purposes of comparison, seconds and milliseconds are combined as a single
precision using a decimal". So a second-precision point reads as `.000` against a
millisecond boundary (determined), and a day-precision point on a boundary that has an
hour is null; in the middle of the interval the day alone decides. Three-valued AND: a
point definitely outside one boundary is not in, whatever the other boundary knows.

## Root causes (three layers, each with its own comparison)

1. **Translator.** The literal-`Interval` branch of `in` lowered a closed Date/DateTime
   membership to a raw SQL `BETWEEN` over the VARCHAR spellings (lexicographic; open
   brackets to `<` / `>`), so `'2024-01-01T00:00:00'` sorted below its own closed `.000`
   start and `'2024-01-01T'` was sorted instead of answered null. Only Time operands at
   second-or-finer precision were routed to the interval engine (FHIR4-35).
2. **Python `intervalContains` (point path).** `_compare_interval_values` read the bound
   and the point as full datetimes (precision lost) and answered null as soon as either
   side was unknown, instead of three-valued AND.
3. **C++ `Interval::contains_point_nullable`.** `compare_interval_points` decided every
   precision.

`contains` / `includes` / `during` / `properly includes` already reached the engines, so
they carried causes 2 and 3 only (`Interval[…] contains @2024-01-01T` answered `true`
where the rule says null).

## Fix

- `translator/expressions/_operators.py::_is_engine_routed_mixed_precision_interval_membership`:
  the point and both bounds statically Date (or all DateTime, or all Time) and not all
  one precision rank → `intervalContains(intervalFromBounds(l, h, lc, hc), point)`, for
  either bracket. Same-precision operands, mixed kinds, numeric/String/dynamic operands
  and Age/Duration uncertainties keep their lowering.
- `duckdb/udf/interval.py::intervalContains`: a temporal point beside a bound compares
  through `_precision_aware_compare` on the bound's authored raw text (a bound stepped
  from an open bracket included: it is the effective Start/End at the authored
  precision), combined with `_and3`.
- `extensions/cql/src/cql/interval.cpp::Interval::contains_point_nullable`: the same
  through `compare_bounds_nullable`, three-valued.
- Parity test `fhir4ds/cql/duckdb/tests/integration/test_cql_tests_cbba01a_interval_in_parity.py`
  (C++ only / desktop / Python only): 22 `in` cases, 18 `contains` cases, 10 UDF cases
  over both boundaries, each neighbouring precision pair, open brackets, Date and Time.

## Verification

- Python-only surface: the parity file is 50/50; the whole corpus run on a
  Python-fallback connection reads 2581/2591 with the 10 failures all outside this area
  (4 superseded version-gated cells, 6 `Predecessor/Successor` cells of the decimal-step
  work in flight) — no `in` / `includes` / `contains` cell regressed.
- Native: the native-bound ids (C++ only, desktop) stay red until the orchestrator
  rebuilds; `interval.cpp` and `cql_extension.cpp` pass `-fsyntax-only` against the
  duckdb 1.5.6 headers. The native answers are unverified until the rebuild.
