# extensions.cql.src — architecture
Part of: [fhir4ds](../../AGENTS.md).

## Purpose

The native C++ DuckDB extension for CQL (`extensions/cql/src`): a loadable DuckDB
extension (`extensions/cql/src/cql_extension.cpp`) that registers a few hundred
scalar SQL UDFs covering CQL 1.5 operators — interval algebra, temporal
comparison, arithmetic on text-encoded decimals, FHIR Quantity/Ratio math,
valueset membership and code extraction, clinical selection, regex, conversion
checks — so CQL translates to SQL that runs without the Python UDF fallback
(notably on the WASM/browser surface, where no Python exists; see the ToDate
"S32 WASM parity" note at `extensions/cql/src/cql_extension.cpp:8710-8719`).

Two constraints shape everything here:

- **C++11 only** (DuckDB v1.5.2 build): the C++17 `std::optional` stand-in
  `cql::Optional` lives in `extensions/cql/src/cql/optional.hpp`.
- **Python parity**: the Python UDF layer (`fhir4ds/cql/duckdb/udf/`) is the
  semantic authority; the C++ must mirror it byte-level for serialization
  details (per `extensions/cql/src/cql/interval.hpp` notes, and the
  `_cql_divide` parity argument at `extensions/cql/src/cql/math.cpp:205-213`).

## Module map

### `extensions/cql/src/`

| file | responsibility | key symbols |
|---|---|---|
| `extensions/cql/src/cql_extension.cpp` | ~10.6k-line monolith: compat shims, regex helpers, ~200 UDF callbacks (interval, temporal, expand/collapse, duration/difference, age, uncertain arithmetic, clinical, statistical, valueset, structural traversal, ratio, quantity, math, boundary, conversion, logical), the shared valueset cache, and the `LoadInternal` registration block (starts `cql_extension.cpp:9913`) | `CqlExtension::Load` (`cql_extension.cpp:10562`), `LoadInternal`, `RegisterSpecialScalar` (`cql_extension.cpp:7857`), `DEFINE_*_UDF` macros |

Callbacks are registered via `RegisterSpecialScalar`, which sets
`FunctionNullHandling::SPECIAL_HANDLING` — every UDF must handle NULL inputs
itself (`extensions/cql/src/cql_extension.cpp:7857-7859`). Data crosses the SQL
boundary as VARCHAR transport text: datetime strings, interval JSON
(`low`/`high`/`lowClosed`/`highClosed`, or FHIR `start`/`end` Periods), Quantity
JSON, and typed-marker JSON (`{"__fhir4ds_cql_type":T,"value":V}`).

### `extensions/cql/src/cql/`

The CQL support library: value types and operator implementations called by the
UDF callbacks in `cql_extension.cpp`. Headers declare; the matching `.cpp`
implements.

| file | responsibility | key symbols |
|---|---|---|
| `extensions/cql/src/cql/optional.hpp` | C++11 `std::optional` replacement (header-only) | `cql::Optional<T>`, `NullOpt<T>()`, `MakeOptional` |
| `extensions/cql/src/cql/datetime.hpp` / `datetime.cpp` | Core temporal value type: ISO 8601/CQL parsing, canonical text, Julian-day/epoch conversion, precision-aware compare | `cql::DateTimeValue`, `parse`, `compare_at_precision`, `normalize_for_temporal_compare` |
| `extensions/cql/src/cql/interval.hpp` / `interval.cpp` | CQL interval algebra: polymorphic bounds, full predicate surface, set operations, precision-aware variants | `cql::BoundValue`, `cql::Interval`, `compare_bounds_nullable`, `parse_interval_array` |
| `extensions/cql/src/cql/boundary.hpp` / `boundary.cpp` | HighBoundary/LowBoundary, Precision, Timezoneoffset, predecessor/successor over string-encoded values | `cql::high_boundary`, `cql::low_boundary`, `cql::predecessor_of`, `successor_of`, `cql_precision`, `evaluation_request_offset_minutes` |
| `extensions/cql/src/cql/age.hpp` / `age.cpp` | FHIR birthDate extraction; complete-unit ages vs boundary-crossing differences | `cql::AgeCalculator`, `age_in_*`, `diff_*` |
| `extensions/cql/src/cql/math.hpp` / `math.cpp` | CQL §16 arithmetic over text-decoded decimals; exact scale-8 division | `cql::math_round` (et al.), `cql_divide_text`, `CqlDivideResult` |
| `extensions/cql/src/cql/quantity.hpp` / `quantity.cpp` | FHIR Quantity parse/format/compare/arith with UCUM + calendar-duration units | `cql::ParsedQuantity`, `parse_quantity_json`, `quantity_compare`, `quantity_add`, `to_quantity`, `to_concept` |
| `extensions/cql/src/cql/ratio.hpp` / `ratio.cpp` | FHIR Ratio extraction, CQL text form, 3-valued comparison | `cql::ratio_value`, `ratio_to_string`, `ratio_compare` |
| `extensions/cql/src/cql/valueset.hpp` / `valueset.cpp` | FHIR code extraction over resource JSON paths, valueset membership keys, system normalization, CQL `~`/`=` coding matchers | `extract_codes`, `in_valueset`, `normalize_system`, `coding_matches`, `coding_matches_exact` |
| `extensions/cql/src/cql/clinical.hpp` / `clinical.cpp` | Latest/earliest resource by date field; Claim principal diagnosis/procedure | `cql::find_latest`, `find_earliest`, `claim_principal_diagnosis`, `claim_principal_procedure` |
| `extensions/cql/src/cql/aggregate.hpp` / `aggregate.cpp` | Statistical median/mode/stddev/variance over `std::vector<double>` | `cql::statistical_median`, `statistical_mode`, `statistical_stddev`, `statistical_variance` |
| `extensions/cql/src/cql/logical.hpp` / `logical.cpp` | Three-valued logical list helpers, Implies, Coalesce over JSON arrays | `logical_all_true`, `logical_any_true`, `logical_implies`, `logical_coalesce` |

The `extensions/cql/src/cql/` modules share a common shape: string/JSON in, `cql::Optional` out
(NullOpt = SQL NULL, never an exception from these functions).

### `extensions/cql/src/include/`

| file | responsibility | key symbols |
|---|---|---|
| `extensions/cql/src/include/cql_extension.hpp` | Declaration of the DuckDB `Extension` entry class (logic all in `cql_extension.cpp`) | `CqlExtension`, `CqlExtension::Load`/`Name`/`Version` |
| `extensions/cql/src/include/shared/ucum_units.hpp` | Header-only UCUM conversion table shared with the FHIRPath extension | `fhir::UnitConversion`, `fhir::GetUcumUnitTable`, `fhir::ConvertToBaseUnit` |

## How it fits together

1. DuckDB loads the extension; `CqlExtension::Load` (`extensions/cql/src/cql_extension.cpp:10562`) calls `LoadInternal` (`cql_extension.cpp:9913`), which registers ~200 scalar functions through `RegisterSpecialScalar` (SPECIAL_HANDLING null processing) with `CQL_FN_IDENTIFIER` shimming function names across DuckDB 1.5.5/1.5.6/2.0.
2. A query's callback parses VARCHAR transport text into value types — `DateTimeValue::parse` for temporals, `Interval::parse` for interval JSON (CQL keys first, FHIR Period fallback), `parse_quantity_json` for Quantities, `to_quantity` for CQL quantity text.
3. Callbacks delegate the operator semantics to the `extensions/cql/src/cql/` support library (`Interval` predicates, `high_boundary`, `math_*`, `quantity_compare`, `ratio_compare`, `coding_matches`, ...); cql/ modules are pure, in-memory, and return `cql::Optional` (NullOpt → SQL NULL).
4. Interval logic layers precision-awareness on top: `compare_bounds_nullable` compares at the less-precise operand's precision using the assumed evaluation-request offset (`evaluation_request_offset_minutes`, the explicit process-wide request, default UTC) for offset-less datetimes; closed null bounds resolve to peer-inferred point-type sentinels, open null bounds stay unknown.
5. Results serialize back to transport text (`Interval::to_json`, `format_quantity_json`, `DateTimeValue::to_string`, typed markers for structural traversal), with byte-parity shims (e.g. `LowercaseUnicodeEscapes`, `CompactIntegralQuantityValue`) keeping output identical to the Python layer.
6. Cross-cutting state is small: the global valueset cache `g_valueset_cache` (shared_mutex-guarded) feeds `in_valueset`/`cql_equivalent_in_valueset`, seeded via `valuesetCacheAdd`/cleared via `valuesetCacheClear` UDFs (`extensions/cql/src/cql_extension.cpp:4953-4959`, `5881-5925`).

## Dependencies

**In:** DuckDB v1.5.2 (vendored submodule API: `Extension`, `ExtensionLoader`,
vector engine), vendored yyjson (`namespace duckdb_yyjson`), the standard
library only in `extensions/cql/src/cql/` modules (no DuckDB headers there). The shared UCUM table
`extensions/cql/src/include/shared/ucum_units.hpp` is also used by the FHIRPath
extension (`extensions/fhirpath/src/fhirpath/evaluator.cpp:2644`).

**Out (within the repo):** the Python layer must stay aligned — UDF name twins
in `fhir4ds/cql/duckdb/udf/` (e.g. `fhir4ds/cql/duckdb/udf/valueset.py:913`,
`fhir4ds/cql/duckdb/udf/quantity.py:1384`), the divide authority in
`fhir4ds/cql/duckdb/macros/math.py`, translator emitters in
`fhir4ds/cql/translator/patterns/quantity.py` and
`fhir4ds/cql/translator/fluent_functions.py`. The WASM surface also calls these
UDFs directly (`web/shared/valuesetBridge.ts` seeds `g_valueset_cache`).

## Resources

- The global valueset cache `g_valueset_cache` + `g_valueset_cache_mutex` (per-chunk shared read lock, unique write lock) and the opt-in profiling map `g_valueset_profile` (env var `FHIR4DS_PROFILE_CPP_VALUESET`) in `extensions/cql/src/cql_extension.cpp:4953-4983`.
- The process-global simple-path cache inside `extensions/cql/src/cql/valueset.cpp:159-180` (mutex-guarded map, never evicted).
- The evaluation request (FHIR4-167): ONE process-wide state, `fhir4ds::evaluation_request_state()` in `extensions/common/evaluation_request.hpp` - an offset in minutes (default 0 = UTC) and an optional fixed evaluation instant (epoch ms; 0 = live clock). `cql::evaluation_request_offset_minutes()` (`extensions/cql/src/cql/boundary.cpp`) reads it for every offset-less DateTime, and `GetToday` / `dateTimeNow` / `dateTimeTimeOfDay` / the age reference render that instant at the request offset. The setter UDFs `cql_set_evaluation_offset` / `cql_set_evaluation_timestamp` (`extensions/common/evaluation_request_setters.hpp`) are registered by BOTH bundled extensions over the same object; `fhir4ds.set_evaluation_request` calls them. NO local-time conversion remains: the only clock read is the live instant in `evaluation_now_epoch_ms()` when no fixed timestamp is set. A source test (`test_fhir4_167_native_evaluation_request.py`) guards both statements. The two setters (`extensions/common/evaluation_request_setters.hpp:81,85`) are `SetVolatile()` (no argument on 1.5.6 and 2.0.1), so a folded `SELECT cql_set_evaluation_offset(...) WHERE false` no longer moves the request.
- No files or network anywhere in the package; everything is VARCHAR in, VARCHAR/bool out.

## Invariants and traps

- C++11 only: `cql::Optional` (`extensions/cql/src/cql/optional.hpp`), no `std::optional`/C++17 features; `optional.hpp`'s `value()` performs **no** emptiness check — reading an empty optional silently yields the default-constructed member (`optional.hpp` notes, lines 25-44).
- `BoundValue::compare` returning −2 means incomparable/uncertain, not "less than"; every ordering branch must check it (`extensions/cql/src/cql/interval.cpp:135`, `144`).
- Plain (non-nullable) interval predicates collapse uncertainty to false; three-valued CQL semantics require the `_nullable` variants (`extensions/cql/src/cql/interval.hpp:57-82`).
- `DateTimeValue` comparison operators always compare at Millisecond precision and ignore the authored `precision` field — use `compare_at_precision` for mixed-precision comparisons (`extensions/cql/src/cql/datetime.cpp:355-377`).
- `to_epoch_millis` returns WALL-CLOCK millis ignoring `tz_offset_minutes`; callers subtract the offset separately (`extensions/cql/src/cql/datetime.cpp:348-353`).
- `age_in_*` (complete units) vs `diff_*` (boundary crossings) are semantically opposite; mixing them changes CQL semantics (`extensions/cql/src/cql/age.cpp:156-160`).
- `duration` (complete elapsed periods) vs `difference` (boundary crossings) likewise differ by design (`extensions/cql/src/cql_extension.cpp:3796-3834`); weeks are Sunday crossings.
- NULL-list defaults for logical aggregates are asymmetric and must not be unified: AllTrue/AllFalse NULL → true, AnyTrue/AnyFalse NULL → false (`extensions/cql/src/cql_extension.cpp:9602-9792` region).
- Some failures are deliberate SQL NULL, a few deliberately throw: `intervalWidth` and `intervalSize` throw for DateTime/Time intervals (`cql_extension.cpp:1055-1056`, `2078-2085`), `intervalFromBounds` throws on inverted bounds (`cql_extension.cpp:2030-2034`), `ValidateCqlDateTimeRange` throws outside years 1..9999 (`cql_extension.cpp:6344-6348`), SingletonFrom throws on multi-element lists (`cql_extension.cpp:7433`). Do not "fix" either direction.
- Leap-year/month-length and inverse-Julian logic are duplicated in several files (`cql_extension.cpp:119`, `cql_extension.cpp:6190-6256`, `extensions/cql/src/cql/age.cpp`, `extensions/cql/src/cql/interval.cpp:677`, `extensions/cql/src/cql/boundary.cpp`, `extensions/cql/src/cql/datetime.cpp`) — fixes must be mirrored in all copies.
- The UCUM temperature entries are sentinels (factor −1/−2 with base `Cel`), not linear factors; callers special-case F/K conversion (`extensions/cql/src/include/shared/ucum_units.hpp:108-110`, mirrored in `extensions/cql/src/cql/quantity.cpp:203-227`).
- Exact-decimal discipline: divide quantizes half-up at scale 8 (`extensions/cql/src/cql/math.cpp:389-403`); quantity add/subtract sums as integer 1e-8 unit counts with overflow checks before each ×10 (`extensions/cql/src/cql/quantity.cpp:813-856`); negate/round keep exact authored decimal text (`extensions/cql/src/cql/quantity.cpp:1124-1348`).
- List-vector bookkeeping: PushBack all child values before writing `list_entries`, then `SetListSize` — PushBack can reallocate and stale pointers (`extensions/cql/src/cql_extension.cpp:4796-4826`, `7571-7613`).
- `FindValuesetCodes` returns a pointer into the cache valid only while the chunk-level shared lock is held (`extensions/cql/src/cql_extension.cpp:5071-5095`).
- Precision-qualified interval containment must compare EFFECTIVE bounds on both sides (FHIR4-147); reverting to raw bounds regressed 101 cases (`extensions/cql/src/cql/interval.cpp:2315-2335`).
- `PrecisionIntervalUncertainFor` dispatches on the macro-expanded function NAME string; renaming a `*PreciseFunc` silently disables its uncertainty guard (`extensions/cql/src/cql_extension.cpp:1751-1767`).
- Python-parity shims are load-bearing: `CompactIntegralQuantityValue` (`cql_extension.cpp:9022-9026`), `python_double_decimal_scale` (`cql_extension.cpp:8128-8134`), the `ExtractDoubleList` malformed-input-skipping rule — over-tightening `parse_quantity_json` leniency regressed CMS832 (`extensions/cql/src/cql/quantity.hpp` notes).

## Open questions

- Whether `extract_birthdate` (`extensions/cql/src/cql/age.cpp:58-73`) has any non-test caller, and whether the other `age_in_*`/`diff_*` methods are invoked via the `cql_extension.cpp:4081` macro — not established from the notes (`age.hpp.md`, `age.cpp.md`).
- `TruncateIntervalFunc` (`extensions/cql/src/cql_extension.cpp:1949-1974`) parses its arguments but appears to emit the interval JSON unchanged; whether truncation happens elsewhere is unresolved (`cql_extension.cpp#L1501-2000.md`).
- Whether the "stub — cache not yet populated" comment at `extensions/cql/src/cql_extension.cpp:10244` still describes `InValuesetFunc`, given the cache-management registrations at `cql_extension.cpp:10263-10269` (`cql_extension.cpp#L10001-10500.md`).
- Whether the loose else-chain precision parsing in `DateTimeSameOrBeforeFunc`/`DateTimeSameOrAfterFunc` (`cql_extension.cpp:3015-3033`, silently defaulting to Millisecond) should match `PrecisionFromName`'s strict NULL mapping (`cql_extension.cpp#L3001-3500.md`).
- The exact semantics of `ParsedQuantity::precision` (digits after the decimal point vs authored precision) and whether `canonicalize_url`/`has_not_done_valueset` (`extensions/cql/src/cql/valueset.hpp`) have production callers — not established (`quantity.hpp.md`, `valueset.cpp#L501-964.md`).
- Whether the drift between the shared UCUM table and its claimed canonical source in duckdb-fhirpath-cpp exists, and whether `fhir::ConvertToBaseUnit` has any non-test caller (`ucum_units.hpp.md`).
- Exact NULL/empty-list semantics deferred to implementations in the notes: empty-vector behavior for `statistical_*` header-only reading, all-null/empty-list results for the logical helpers, and `ratio_compare`'s accepted operator strings (`aggregate.hpp.md`, `logical.hpp.md`, `ratio.hpp.md`) — resolved by the corresponding `.cpp` notes where they exist.

