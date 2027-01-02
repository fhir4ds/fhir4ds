# extensions/cql/src — working notes

Architecture page: [docs/architecture/extensions__cql__src.md](../../../docs/architecture/extensions__cql__src.md).

## Where things live

- `extensions/cql/src/cql_extension.cpp` — the ~10.6k-line monolith: all UDF callbacks plus the `LoadInternal` registration block (`cql_extension.cpp:9913`). Almost everything else is called from here.
- `extensions/cql/src/include/cql_extension.hpp` — the DuckDB `Extension` entry class declaration; logic stays in the .cpp.
- `extensions/cql/src/cql/` — the support library, one operator family per header/.cpp pair: `datetime`, `interval`, `boundary`, `age`, `math`, `quantity`, `ratio`, `valueset`, `clinical`, `aggregate`, `logical`, plus `optional.hpp` (the C++11 optional).
- `extensions/cql/src/include/shared/ucum_units.hpp` — UCUM table shared with the FHIRPath extension.

## Rules to keep

- **C++11 only** (DuckDB v1.5.2): use `cql::Optional`/`NullOpt` from `extensions/cql/src/cql/optional.hpp`, never `std::optional` or C++17 features. Note `Optional::value()` does not check emptiness — always guard with `has_value()`.
- **Python parity**: the Python UDF layer (`fhir4ds/cql/duckdb/udf/`) is the semantic authority; changes here must be mirrored there (and vice versa), including byte-level serialization details like `CompactIntegralQuantityValue` and `cqlDateTimeAdd`'s `0001-01-01T` prefix.
- **Support modules are pure**: string/JSON in, `cql::Optional` out. NullOpt means SQL NULL, not an exception. The sanctioned exception paths are: `intervalWidth`/`intervalSize` throw for DateTime/Time intervals, `intervalFromBounds` throws on inverted bounds, `ValidateCqlDateTimeRange` throws `CqlDateTimeRangeError` (a `std::exception`, not a DuckDB exception, thrown at that one site and caught at exactly four) outside years 1..9999 — an internal range signal only: `dateAddQuantity` / `dateSubtractQuantity` / `cqlDateTimeAdd` catch it and answer NULL (CQL §6 arithmetic overflow is null; Python `_shift_within_cql_range` / `_CQL_MAX_YEAR` agree), and the collapse merge window (`extend_high`) catches it and stops at the type maximum (`MaxCqlDateTimeLike`, CQL 1.5 §1.6/§1.7; Python `_extend_bound_by_per` agrees). Never widen those catches to a DuckDB exception class: a real input error must not become a NULL or a merged interval. SingletonFrom throws on multi-element lists.
- **NULL handling**: UDFs are registered via `RegisterSpecialScalar` (SPECIAL_HANDLING), so every callback handles NULL inputs itself. Do not collapse NULL (unknown) into false, and do not unify the deliberately asymmetric NULL defaults (AllTrue/AllFalse NULL→true; AnyTrue/AnyFalse NULL→false).
- **−2 means incomparable**: `BoundValue::compare` returning −2 is uncertainty, not an ordering; every branch must check it.
- **A point beside a temporal bound is the point type's comparison**: `contains_point_nullable` compares an effective Start/End against a DateTime/Time point through `compare_bounds_nullable` and a three-valued AND (a precision one side lacks is NULL, seconds and milliseconds are one precision, definitely-outside is false), never through the determined `compare_interval_points`; mirrors `intervalContains` in `udf/interval.py` (CQL §In; cql-tests cbba01a). Inside `compare_bounds_nullable` a day-precision DateTime (`2024-01-01T`) is NOT a Date (the parser gives both `has_time=false`; `bound_is_date_value` reads the authored `T` in `raw_str`) and is not promoted to midnight, and seconds+milliseconds combine ONLY for that precision pair, Time included (`@T12` beside `@T12:30:00.000` is NULL) (BUGFIX-305).
- **Use `_nullable` variants** (`contains_point_nullable`, `equals_nullable`, ...) when CQL three-valued semantics are needed; the plain predicates collapse unknown to false.
- **Precision-aware comparisons**: use `compare_at_precision`, never the raw operators, for mixed-precision temporal comparisons; `to_epoch_millis` is wall-clock (subtract `tz_offset_minutes` yourself).
- **age/difference vs duration/difference**: complete units vs boundary crossings — never interchange them.
- **Duplicated calendar logic** (leap year, days-in-month, inverse Julian) exists in `extensions/cql/src/cql_extension.cpp`, `extensions/cql/src/cql/age.cpp`, `extensions/cql/src/cql/interval.cpp`, `extensions/cql/src/cql/boundary.cpp`, `extensions/cql/src/cql/datetime.cpp` — mirror fixes in all copies.
- **UCUM temperature** units are sentinel factors (−1/−2 with base `Cel`); special-case F/K in both `to_base` and `from_base` (`degC` is a `Cel` alias).
- **A unit is a dimension plus an exact factor** (`resolve_ucum_unit`, `ucum_ratio`, `ucum_scale` in `quantity.cpp`, one for one with `_resolve_ucum_unit` / `_ucum_scale` in `udf/quantity.py`): never a flat table row per spelling. Commensurable = same dimension; a conversion is `value * num / den * 10^exp10` in that order, so the Python engine answers the same double. `~` converts to the least granular unit and rounds the shortest round-trip text (`round_shortest_text`); add/subtract sum 1e-8 counts in `__int128` (`add_at_cql_decimal_scale`). The atom values are UCUM's (`a` = 365.25 d, `mo` = a/12, `mm[Hg]` = 133.322 Pa); the shared `ucum_units.hpp` (the FHIRPath extension carries its own copy with the SAME values, not byte-identical: mirror every row edit between the two) is now consulted only for unit validity and the affine temperatures. Its rows are read through `resolve_ucum_unit`, which returns BY VALUE: the per-thread cache is cleared at 8192 entries and a reference into it dangled across a second lookup.
- **List vectors**: PushBack all child values before writing `list_entries`, then `SetListSize` (PushBack can reallocate).
- **Exact decimals**: divide quantizes half-up at scale 8; quantity add/subtract uses integer 1e-8 unit counts with overflow checks before each ×10; don't reintroduce binary64 paths where exact-text paths exist.
- **Numeric limits are NULL, never a wrapped or rounded value.** `quantity_modulo` / `quantity_truncated_divide` share `divided_pair`: the LEFT operand in the divisor's unit (a unitless divisor is taken as it is, a unitless left operand against a unit divisor is NullOpt), the authored JSON digits as 1e-8 counts in `__int128` (`decimal_text_to_scale8_units`, `scale_units_times_factor` for the conversion factor text), NullOpt outside the Decimal range and never a binary64 fallback; `math_power` computes an integer power on integer texts in `__int128` (`exact_integer_power`) and answers NullOpt past the Decimal maximum (the translator lowers the Double overload to DuckDB `pow`, never here); `Interval::size_string` and `Interval::width_string` answer NullOpt above the Integer / Long maximum (a bound outside int32 means Long); `ExpandIntegerInterval` expands Integer/Long bounds on `__int128` accumulators; `step_quantity_json` applies `decimal_step_overflows` to the Quantity value. Python `udf/quantity.py`, `udf/math.py` and `udf/interval.py` are the authority for each (`test_cql_tests_cbba01a_limits_parity.py`).
- **A DECIMAL operand never binds to a DOUBLE helper**: `predecessorOf`/`successorOf` and `HighBoundary`/`LowBoundary` take `LogicalTypeId::DECIMAL` overloads (the incomplete type family, no width or scale), read the declared scale from the vector type and step on the unscaled integer (`cql::decimal_units_step`, `DecimalStepFunc`, `DecimalBoundaryFunc`). A DECIMAL(9,8) `1.00000000` read as a double is `1` (step 0.1, high boundary 1.99999999) where the authored scale says 8. The result type is fixed at bind (`resolve_types` on 2.0, `bind` on 1.5.6): one integer digit wider, never narrower than the operand, capped at `DECIMAL(38, scale)` (hugeint storage; a step past it is NULL).
- **An incomplete DECIMAL parameter is completed by OUR callback, on both ABIs.** 2.0.1 resolves `LogicalTypeId::DECIMAL` to the operand's own `DECIMAL(w,s)` itself (`ResolveIncompleteArgumentTypes`, before `resolve_types`); **1.5.6 has no such step** and its `bind` must set `bound_function.arguments[0] = arguments[0]->return_type` (DuckDB's own `NopDecimalBind` pattern), or `CastToFunctionArguments` casts the operand to a type with no width, scale or physical type and every call fails. `ResolveDecimalStep` / `ResolveDecimalBoundary` (2.0) and `BindDecimalStep` / `BindDecimalBoundary` (1.5.6) all do it; any new DECIMAL-typed overload registered from this tree must do the same. No other numeric type reaches these overloads on either bundled tree (cast costs: DECIMAL 0, INTEGER 101 and HUGEINT 104 on the BIGINT/DOUBLE overload vs 105 on DECIMAL).
- **`ConvertsToDate` of a String is `ConvertsValidDateTimeText`**: ToDate accepts a datetime string and ignores the time (CQL 1.5 §3.16/§3.25), so a valid date + `T` + valid time-and-offset is true and an invalid time is false; the Date predicate must never be stricter than ToDate itself.
- **A DateTime/Time string fraction is unbounded and truncated**: `ToDateValidTimePrefix` accepts one-or-more fractional digits (a `.` alone is still invalid) and `ToDateTruncateFraction` cuts the accepted string to three in `ToDateTimeFunc` / `ToTimeFunc` (never rounded: `.9996` is `.999`, CQL 1.5 §1.7/§1.14 millisecond step; Python `_truncated_to_millisecond`). `DateTimeValue::parse` reads the fraction digit by digit on purpose: `strtol` saturates past 18 digits and the old divide loop then did not truncate.
- Keep snake_case aliases alongside CamelCase UDF registrations — callers use both.
- **The §22.21 uncertainty transport is Decimal at scale 8:** `cql::uncertain_number_parse` (`cql/math.cpp`) reads integer text, plain decimal text and `{"start":n,"end":n}` JSON (numbers read as AUTHORED text, `YYJSON_READ_NUMBER_AS_RAW`) into `__int128` counts of 1e-8 units; `uncertain_add` / `uncertain_subtract` / `uncertain_multiply` are the only endpoint arithmetic (false past the Decimal range → NULL, products rounded half away from zero), `uncertain_number_text` writes integer text for a whole number and the shortest scale-≤8 text otherwise. A 20-digit literal like `99999999999999999999ULL` does not fit `unsigned long long` and narrows to `7766279631452241919` (`static_cast<unsigned __int128>(99999999999999999999ULL)` did exactly that and rejected the Decimal maximum): compare against `kUncertainDecimalMax / 100000000`, never against such a literal. Python `_uncertain_operand` in `udf/datetime.py` is the authority. The endpoint arithmetic never narrows to `int64`: `CqlUncertainMultiplyFunc` takes its four products through `cql::uncertain_multiply` on `__int128` (a braced `std::vector<int64_t>` of them compiles under GCC as a silent truncation and is an error under clang, so the WASM build was the first to notice).
- **`collapse` steps an INTEGER high bound by ONE through its own value** (`CollapseSuccessor`): the VARCHAR `successor_of` is decimal-valued and stepped `6` to `6 + 1e-8`, so `[4, 6]` stopped meeting `[7, 8]` (cql-tests `IntegerIntervalCollapse2/3`, the browser-contract Tier A gap; the desktop prefers the Python `collapse_intervals` and hid it). Python `collapse_intervals` / `_collapse_cmp` is the authority.
- **The expand cap is a refusal:** every loop bounded by `MAX_EXPAND_POINTS` calls `ThrowExpandLimit(DescribeExpand(iv, step))` when a further point exists (also for a list of intervals in total); nothing returns a 10,000-point prefix (QA-D07-002, Python `ExpandLimitError`).
- **The evaluation request is explicit state, never the host clock (FHIR4-167).** Read the request offset ONLY through `cql::evaluation_request_offset_minutes()` and the "current" instant ONLY through `fhir4ds::evaluation_now_epoch_ms()` / `evaluation_now_components()` (`extensions/common/evaluation_request.hpp`); do not add `localtime_r`, `tzset`, `getenv("TZ")` or another `system_clock::now()` reader - a source test fails on it. `fhir4ds.set_evaluation_request` sets the state through `cql_set_evaluation_offset` / `cql_set_evaluation_timestamp`, which both bundled extensions register over the ONE shared object.
- Every scalar function that can throw a runtime error calls `SetFallible()` (`RegisterSpecialScalar` does; so do the evaluation-request setters and every fhirpath registration). DuckDB 2.0 rethrows an execution error from a non-fallible scalar as an INTERNAL error and invalidates the database; 1.5.x has the same setter and ignores it.
## Traps

- No sentinel-terminated string array is left in `quantity.cpp`: every `static const char *const …[]` table is sentinel-free and walked with a range-`for` (a sentinel walked by range-`for` compared a `std::string` with `nullptr` and segfaulted, v0.0.33 POST-REBUILD-001; the two index-loop survivors were converted in round 3, REV2A-010). Do not reintroduce a `nullptr` terminator.
- `resolve_ucum_unit` returns `UcumResolved` BY VALUE and every caller holds a copy: the per-thread cache is `clear()`ed at 8192 entries, and a reference into it held across a second lookup (`ucum_pair`, `render_ucum_unit`) was a use-after-clear on a data-reachable path (REV2A-003). Never take a `const &` to its result.
- Renaming a `*PreciseFunc` silently disables its uncertainty guard — `PrecisionIntervalUncertainFor` dispatches on the function NAME string (`cql_extension.cpp:1751-1767`).
- Over-tightening `parse_quantity_json` leniency (>8 fractional digits) regressed CMS832; keep it lenient.
- The shared UCUM table in `extensions/cql/src/include/shared/ucum_units.hpp` is a copy of an upstream table — edits must be mirrored, and quoted (`'ms'`) + bare spellings must stay in sync.
- The valueset cache uses a `std::shared_mutex` on purpose (a plain `std::mutex` serialized 32 threads); `FindValuesetCodes` results are valid only while the chunk-level shared lock is held.
- `QuantityToDays` passes unknown units through as raw day counts — pre-filter with `IsSupportedDateQuantityUnit`.
- `parse` treats `12-30` as year 12 (time-only detection is `T`-first or colon-without-dash).

## Tests

Run the package tests with:

```
python3 -m pytest extensions/cql/test/python -q
```

(Not run while writing these notes.) The native UDFs are also exercised through
the desktop Python fallback path, so parity breaks usually surface in the
Python-layer conformance suites.


## Interval operators: the reference path (AMUX-287)

- For finite temporal bounds of ONE kind (all bounds Date-only, or all with a
  time), `Interval::overlaps_nullable`, `includes_nullable_reference` and the
  `meets_*_nullable_reference` family in `cql/interval.cpp` follow the CQL 1.5
  reference evaluators: Start/End through successor/predecessor at the bound's
  OWN precision, comparisons down to the coarser operand's precision, and a
  three-valued and/or. `reference_applies` is the single gate; a mixed
  Date/DateTime pair deliberately falls back to the older path.
- `accessor_string` (intervalStart/intervalEnd) steps an open bound at its
  authored precision too. The two must stay in step with
  `fhir4ds/cql/duckdb/udf/interval.py` (`_temporal_bounds` and the `_t_*`
  helpers); `fhir4ds/cql/duckdb/tests/probes/interval_native_parity_probe.py`
  exits 1 on any same-type disagreement.
- Still NOT on the reference path, by owner decision: Date-vs-DateTime operands
  and `overlaps after` (end-based here, see CMS646).
- Timezone offsets (AMUX-297): `compare_bounds_nullable` compares two DateTime
  bounds as INSTANTS whenever either carries one (`Z` is an offset, not "no
  offset"; nothing strips it), deciding by the FINER precision and comparing in
  the EVALUATION zone, as `DateTime.compareToPrecision` does. An offset-less
  bound takes the evaluation-request offset and so never moves. Python's
  `_t_compare_with_offsets` in `udf/interval.py` is the same rule; keep them in
  step. `intervalContains` (point in interval, which `during` lowers to) is not
  on this path and still compares written components.
- `IntervalBoundFunc` (intervalStart/intervalEnd) returns an OPEN null boundary as the §Start/§End uncertainty: a closed interval JSON `{"low": <point-type extremum>, "high": <other boundary via the other accessor>, ...}` with every bound serialized as `Interval::to_json` serializes it (Integer/Long/Decimal quoted, a Quantity as the canonical `value`/`unit`/`code`/`system` object through `BoundValue::from_string`), NULL when the other boundary is an open null too. `UncertaintyIntervalJson` serializes it; mirror `_open_null_start_uncertainty` in `udf/interval.py`.
- `meets_before_nullable` routes operands with an open null bound to `meets_before_over_uncertainties` (cql/interval.cpp): FALSE when no possible end/predecessor-of-start pair can be equal, TRUE when every pair must be, else NULL. The `IntervalMeetsFunc`, `IntervalMeetsBeforeFunc` and `IntervalMeetsAfterFunc` callbacks all reach it — none short-circuits those operands to NULL (plain `meets` kept its guard once and answered NULL where its two siblings answered FALSE).
- `properly includes` / `properly included in` at a precision is lowered in the translator (`intervalIncludesPrecise AND NOT (cqlSameAsP(start, point) AND cqlSameAsP(end, point))`, unit interval only), not in a native UDF: a change to it is a Python-tree change that moves both engines, with no rebuild.
- In `compare_bounds_nullable`, a DateTime second-precision bound beside a millisecond one compares at millisecond precision (seconds and milliseconds are one combined decimal precision, CQL 1.4), exactly as Time bounds do; every other mixed-precision Date/DateTime pair stays uncertain.
  `bound_equals_nullable` (so `intervalEquals` / `intervalEquivalent`) applies the same combination: §Interval Equal carries the same sentence.
- The interval engine has no String point type: a non-numeric, non-temporal bound does not parse (`BoundValue::from_string`), so every String interval relation answers NULL, `meets` included. The Python engine orders String bounds but has no String predecessor, so it answers FALSE there; neither evaluates `Interval['a', 'b'] meets Interval['b', 'c']` (true per §Meets).
- `ComputeDurationBetweenValue` reads the written wall clock (`to_epoch_millis`, no offset normalization) for day and week; only hour-or-finer units normalize offsets (`ToEpochMillisForElapsed`).
- `ExpandTimeInterval` stops at a step that would cross midnight (`start + step > MS_PER_DAY`) and emits `[start, start + per - one per-unit]` per contribution; with no `per` its unit is one of the COARSEST written precision of the two bounds (`DefaultTimeExpandUnit`, CQL 1.5 §9.10; never a fixed hour); keep it in step with Python `_expand_time`.
- `ExpandIntervalUnits` answers a mixed Decimal/Integer bound pair on the Decimal branch (the point type promotes), never `[]`; `ExpandTemporalInterval` answers NULL when an evaluation-zone bound leaves years 1..9999 (it emitted year-0000 points). Python `_expand_single_interval` / `_expand_temporal` agree (REV2B-003, REV2A-007). In the LIST form (`ExpandIntervalListJson`) a null-bound element is skipped BEFORE any expansion (CQL 1.5 §9 "If the list of intervals contains nulls, they will be excluded", Python `_expand_impl`), and every other NullOpt from `ExpandIntervalUnits` is a NULL scalar — never a `continue` that answers `[]` or drops the element (REV2A-007 residual); the empty `std::vector` branches are the legitimately empty expansions.
- The request setters (`extensions/common/evaluation_request_setters.hpp`) are registered `SetVolatile(true)`: they change process-wide state, and a constant-folded `SELECT cql_set_evaluation_offset(60) WHERE false` moved the offset although no row was produced.
- Point-in-interval offset semantics are RULED (REV1A-001, 2026-12-31): CQL 1.5 "When comparing
  DateTime values with different timezone offsets, the values are normalized to the timezone offset
  of the evaluation request timestamp, but only when the comparison precision is hours, minutes,
  seconds, or milliseconds", and an offset-less value already sits in that zone. `contains_point_nullable`
  and Python `intervalContains` (`_point_bound_compare`) compare a point as an INSTANT against an
  offset-bearing bound; a precision the point lacks is still null. On that point path a Date keeps
  its day precision (§ToDateTime: "the time components unspecified"), so a Date on the boundary day
  is null (`compare_bounds_nullable(..., allow_date_promotion=false)`; interval-interval bounds keep
  the Date promotion). Pinned by `test_v0033_interval_offset_precision_parity.py`.
- The evaluation ZONE of that rule comes from the explicit request (default
  UTC, FHIR4-167), not the host: the comparison logic is unchanged, only the
  source of the offset (`extensions/common/evaluation_request.hpp`).
