# CQL numeric limits at cql-tests cbba01a (2026-12-30)

Engineer "limits", bug_fix round 9, branch `fix/cql-tests-pin-cbba01a`. Eight corpus cells from
upstream #167 (mixed-unit Quantity `div`/`mod`) and #206 (overflow edge cases) failed on desktop.
Three root causes, each fixed in both engines and pinned on the three surfaces by
`fhir4ds/cql/duckdb/tests/integration/test_cql_tests_cbba01a_limits_parity.py`.

## BUGFIX-301 — Quantity `mod` kept the left unit and refused a number divisor

`1.0 'm' mod 30.0 'cm'` answered `0.10000000000000009 'm'`, `10.0 'g' mod 3` answered null, in both
engines. `quantityModulo` converted the DIVISOR into the left operand's unit and returned the
difference in that unit (CQL §Modulo: "the resulting quantity will have the appropriate unit";
FHIR-59659, cited by the corpus: the operands are converted to the divisor's unit, as division
does, so the remainder carries it). A number divisor reaches the UDF as the Quantity `3 '1'`
(§Modulo: "the Integer or Decimal argument will be implicitly converted to Quantity"; §Types:
"When a quantity has no units specified, it is treated as a quantity with the default unit
('1')"); `'1'` has no dimension, the conversion raised, and the UDF answered null. `div` passed
its cells because its result is the unitless `'1'` either way — only the unit choice differed.

Fix (`udf/quantity.py::quantityModulo`, `cql/quantity.cpp::quantity_modulo`): same unit or a
unitless divisor → the left unit; otherwise the left value is converted to the divisor's unit and
the remainder carries it. The remainder is integer arithmetic on 1e-8 unit counts of the converted
magnitudes (`_cql_scale_units` / `to_cql_scale_units`, the CL178 item 2 "bring it back to the
implementation scale" doctrine), so `0.3 'g' mod 0.1 'g'` is `0.0 'g'`, not
`0.09999999999999998 'g'`. `quantityTruncatedDivide` takes the same unitless-divisor rule
(`10.0 'g' div 3` is `3.0 '1'`; no corpus cell pins it). The incommensurable null is logged at
DEBUG, the `quantityConvert` doctrine. No browser macro exists for these names (the browser runs
the C++ scalars).

## BUGFIX-302 — a Quantity stepped past the Decimal range

`predecessor of System.Quantity { value: minimum Decimal, unit: 'cm' }` answered
`-1e20 'cm'` (native) / `-100000000000000000000.0000000 'cm'` (Python). The Quantity step paths
(`udf/math.py::_step_quantity_json`, `cql/boundary.cpp::step_quantity_json`) had no range check;
the Decimal, Integer and Long analogues already answered null through `_step_value`'s Decimal
check, the native `decimal_step_overflows`, and the translator's result narrowing. CQL §Predecessor
/ §Successor: "If the result of the operation cannot be represented (i.e. would result in an
underflow / overflow), the result is null"; the Quantity value is a Decimal. Fix: the Decimal range
check on the Quantity value in both engines. `minimum Decimal` / `maximum Decimal` themselves
were already exact (`DecimalMinValue`, `DecimalMaxValue` pass).

## BUGFIX-303 — Long arithmetic through binary64

- `2L^62L` → `4611686018427390000`: `mathPower` computed `math.pow` / `std::pow` and the
  translator narrowed the text to BIGINT. CQL 1.5 §Power types `^(Long, Long) Long` (the corpus
  pins `2L^62L` = `4611686018427387904L` up to 1.5.3 and a Decimal result from 2.0; either way
  exact) and "If the result of the operation cannot be represented, the result is null". Fix
  (`_exact_integer_power`, `exact_integer_power`): an integer power on integer operands, exact;
  NULL once the magnitude passes the Decimal maximum (99999999999999999999.99999999 — no result
  type of Power holds more), decided from the operand sizes BEFORE the power is taken, so
  `2L^4294967297L` stays null without materialising 1.3 billion digits. The binary64 path keeps
  its shape and gains the same Decimal-range null (`10.0^20.0` is null: 1e20 is above the maximum).
- `expand { Interval[9223372036854775805L, 9223372036854775807L] } per 3` → `[]` natively (Python
  was right): `ExpandNumericInterval` took the bounds as DOUBLE (`9223372036854775805` reads as
  `…808`), and the `int64_t` conversion was undefined. Fix: `ExpandIntegerInterval`, on `__int128`
  accumulators (the old `max - current` check itself overflowed for a negative current). CQL §Expand
  for Integer and Long "uses the integer range" as the per-unit; an interval that would end past
  the upper boundary is not contributed.
- `Size(Interval[-2147483648, 2147483647])` → `4294967296`: `interval_size` / `Interval::size_string`
  returned the exact integer for every integer interval. §Size returns the point type and the
  §Arithmetic Operators header makes an unrepresentable result null (`SizeOfIntegerRangeOverflow`
  says so; `SizeToLongMaximum` is the representable control). Fix: NULL above the Integer maximum
  when both bounds are within int32, above the Long maximum otherwise — the `_is_long_peer`
  doctrine, since authored Long-ness is erased at translation (native `Interval::size_string` used
  the same int32 test at `cql_extension.cpp:771`). This supersedes the CQL-17 QA-003 pin of
  `Size(Interval[minimum Long, maximum Long])` = `2^64`: that test now expects NULL for Size and
  keeps `2^64 - 1` for Width (no cell pins the Width overflow; flagged below).

## Verification without a build

- `cql/math.cpp`, `cql/quantity.cpp`, `cql/boundary.cpp`, `cql/interval.cpp` and
  `cql_extension.cpp` pass `g++ -fsyntax-only` at `-std=c++11` and `-std=c++17` against the
  vendored header trees. Both vendored trees on this machine carry the 1.5.6 headers
  (`DUCKDB_API_VERSION` 1.5.6 in `extensions/cql/duckdb` and `extensions/fhirpath/duckdb`), so the
  2.0.1 `resolve_types` branch is unverified by compilation; no edit touches a version-specific
  branch.
- `math_power`, `quantity_modulo`, `quantity_truncated_divide`, `predecessor_of` / `successor_of`,
  `Interval::size_string` and `ExpandIntegerInterval` were run standalone (a harness linking the
  five support `.cpp` files and the extracted expand function) against the Python functions: 27
  power, 13 mod/div, 6 step, 8 size and 12 expand cases agree.
- The parity file on the pre-fix bundles: Python-only 91 / 91; desktop and C++-only each fail the
  same 33 native ids (the acceptance list for the rebuild). The CQL gate on desktop: 2583 / 2591
  (the two Quantity step cells pass); the six cells behind a native-won name pass after rebuild.
- Two older pins encoded the superseded behaviour and were corrected to the spec, not weakened:
  `test_arithmetic_part2_parity.py` pinned `10 'mg' mod 3 'g'` = `10 'mg'` ("only mod preserves the
  left operand unit") and `10 'mg' mod 3` = null; they now expect `0.01 'g'` and `1 'mg'`.

## Round 2 (code review 4, REV4-001…010)

- **REV4-004 — Double `^` lost the Double's range.** Round 1 nulled every `mathPower` result
  ≥ 1e20 in the UDF, which also served the translator's DOUBLE branch (operands of unknown static
  type): a dynamically typed `2.0^100` became null. §Power types `Power(Double, Double)` Double
  with the Double's range; only the Decimal overload is bounded by the Decimal range. Fix
  (translator, `_sql_double_power` in `expressions/_operators.py`, used by `_operators.py` and
  `_functions.py`): the DOUBLE branch lowers to DuckDB's own `pow` on `TRY_CAST(... AS DOUBLE)`
  operands, NULL when the result is NaN or infinite (§Power: not representable; `mathPower`
  answers the same for `(-2)^0.5` and `0^-1`). `mathPower` keeps the Decimal-range null for the
  Integer / Long / Decimal branches. No C++ change; `test_v2_expressions.py::test_power` pins the
  new lowering.
- **REV4-003 — `div` widened beyond the citation.** Round 1 let `div` accept a unitless divisor
  whatever the LEFT unit and compute in binary64 (`0.3 'g' div 0.1 'g'` → 2.0). §TruncatedDivide
  and §Modulo convert a NUMBER operand to the Quantity `n '1'` and bring both operands to a common
  unit as for division; a unitless left operand has no dimension to convert to `'mg'`, exactly
  like `3 mod 2.0 'g'`. Decision: `10 div 3 'mg'` is null again; `div` shares `mod`'s operand
  resolution (`_divided_pair` / `divided_pair`) and its exact counts, so
  `x div y * y + x mod y == x` (`0.3 'g' div 0.1 'g'` is `3 '1'`, `10.0 'g' div 3` is `3 '1'`).
- **REV4-001 / REV4-002 — the inputs were binary64, and native had a fallback.** The remainder
  arithmetic was on counts of a float-parsed value and a pint float product
  (`123456789012.12345678 'g' mod 1 'g'` → `0.12346`), and `quantity.cpp` fell back to plain
  `fmod` for magnitudes ≥ 9.22e10 while Python did not. Fix: both engines read the AUTHORED JSON
  value digits as 1e-8 counts rounded half away from zero (Python `_authored_scale8_units` /
  `_cql_scale_units`; C++ `decimal_text_to_scale8_units` on `__int128`, the whole Decimal range),
  a unit conversion multiplies by the conversion factor's shortest decimal text (Python
  `_conversion_factor_text` from pint, C++ `scale_units_times_factor` from `from_base(to_base(1))`),
  both answer null outside the Decimal range (`1E+20 'g' mod 3 'g'`), and the native binary64
  fallback is gone. The result renders the exact value with the scale-8 zeros dropped
  (`format_quantity_json_value_text`, `_exact_decimal_text`). Offset temperatures are null on
  both (a factor cannot carry the affine shift; pint refuses them). Stated limits: pint and the
  C++ UCUM table do not know the same units (`'mi'`, `'ly'`, `'yr'`: native null, Python a value —
  pre-existing, the old code had the same `to_base` / `units_compatible` gates), and the CQL
  literal transport still renders a Quantity value through a float (`parser.py`
  `Quantity(value=float(...))`, `parse_quantity`), so a literal above 15 significant digits reaches
  the UDF rounded; a resource column's JSON does not. Follow-up for the translator owner.
- **REV4-005 — `Width` at the Long range.** §Width returns the point type, so
  `Width(Interval[minimum Long, maximum Long])` = 2^64 - 1 is null by the same §Arithmetic
  Operators header as Size. Fix: `interval_width` / `Interval::width_string` apply the
  `_is_long_peer` limit; the CQL-17 QA-003 pin now expects null for Width too (its docstring said
  "per spec" for the exact value).
- **REV4-006 / 007 / 010 (LOW).** `ExpandIntegerInterval` range-checks the double before the
  `int64_t` cast; the `step_quantity_json` token scan accepts a sign after `e` / `E` (`1e-5`);
  `_is_date` reuses `infos`; the duplicate zero check is gone with the rewrite; the `div`
  docstring and the part1 parity comment state the current rule.
- **REV4-008 — not changed.** A Date point beside DateTime bounds stays on `BETWEEN`: the interval
  UDFs compare mixed kinds as text, so routing them needs a kind-aware comparison there first.
  Reported as a follow-up (pre-existing, low risk: the grammar excludes the spellings that would
  make the string order differ from the day order).

## Verification without a build (round 2)

- `g++ -fsyntax-only -Wall -Wextra` on `cql/quantity.cpp`, `cql/interval.cpp`, `cql/boundary.cpp`,
  `cql/math.cpp` and `cql_extension.cpp` (the latter with the build tree's own include set):
  no error, no new warning. A standalone harness (`quantity.cpp` + the vendored yyjson) against
  the Python functions on 44 mod / div pairs agrees on every pair where both engines know the
  units (the 4 `'mi'` / `'ly'` / `'yr'` pairs are the pre-existing table divergence above).
- `test_cql_tests_cbba01a_limits_parity.py` (126 ids × 3 surfaces): Python-only 126 / 126 on
  Python 3.10 and on 3.11 + DuckDB 2.0.1; desktop and C++-only fail the native ids on the
  pre-round-9 bundles (the rebuild acceptance list).
