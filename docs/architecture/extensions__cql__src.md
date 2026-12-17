# extensions.cql.src — architecture
Part of: [fhir4ds](../../../AGENTS.md).

## Purpose

The native C++ source of the CQL DuckDB extension. It implements the CQL 1.5
(and parts of CQL 2.0) operator library as DuckDB scalar UDFs so queries can
run with no Python available — in DuckDB-WASM in the browser and on
no-Python desktop installs — while staying behaviorally aligned with the
Python fallback UDFs, which are the desktop semantic authority. The notes
establish a consistent shape across the package: values travel as
VARCHAR-encoded JSON or text (CQL datetimes, Quantity JSON, Ratio JSON,
interval JSON, uncertain-range JSON), helpers return `cql::Optional<T>`
(NULL-equivalent) from `extensions/cql/src/cql/optional.hpp`, and failures
surface as SQL NULL rather than exceptions except where CQL specifies a row
error (e.g. `intervalWidth` for DateTime/Time, `cql_extension.cpp:1056`).

## Module map

### extensions/cql/src/cql

The support library: value types and CQL operator implementations. Each
module is a header/implementation pair; `cql_extension.cpp` calls these
helpers and wraps them as UDFs. `extensions/cql/src/cql/datetime.hpp` /
`datetime.cpp` define `cql::DateTimeValue`, the foundational temporal type
that age, boundary, clinical, and interval all build on
(`extensions/cql/src/cql/datetime.cpp:1`); `extensions/cql/src/cql/optional.hpp`
is the header-only C++11 `Optional<T>` used everywhere for null
(`extensions/cql/src/cql/optional.hpp:1`). Parsing/formatting helpers
(`parse_quantity_json`, `format_quantity_json`, `parse_interval_array`)
feed the interval algebra, which shares bound-stepping and sentinel
machinery internally; the valueset module owns FHIR path resolution, code
extraction, and the coding-matchers used by the membership UDFs.

| file | responsibility | key symbols |
|---|---|---|
| `extensions/cql/src/cql/age.hpp` | Declarations for age/duration helpers | `cql::AgeCalculator` |
| `extensions/cql/src/cql/age.cpp` | FHIR birthDate extraction; complete-unit age and boundary-crossing difference math | `AgeCalculator::extract_birthdate_text`, `age_in_years`, `diff_years`, `diff_days` |
| `extensions/cql/src/cql/aggregate.hpp` | Declarations for statistical helpers | `statistical_median`, `statistical_mode`, `statistical_stddev`, `statistical_variance` |
| `extensions/cql/src/cql/aggregate.cpp` | median/mode/sample variance/stddev over `std::vector<double>` backing the statistical UDFs | `cql::statistical_median`, `cql::statistical_mode`, `cql::statistical_variance`, `cql::statistical_stddev` |
| `extensions/cql/src/cql/boundary.hpp` | Declarations for boundary/precision/successor helpers | `high_boundary`, `low_boundary`, `cql_precision`, `cql_timezone_offset`, `predecessor_of`, `successor_of`, `evaluation_request_offset_minutes` |
| `extensions/cql/src/cql/boundary.cpp` | HighBoundary/LowBoundary, CQL Precision/Timezoneoffset, predecessor/successor, lexical validators and quantity stepping | `high_boundary` (boundary.cpp:741), `low_boundary` (boundary.cpp:806), `default_boundary_precision` (boundary.cpp:147), `predecessor_of` (boundary.cpp:977), `successor_of` (boundary.cpp:1033) |
| `extensions/cql/src/cql/clinical.hpp` | Declarations for clinical resource selection | `find_latest`, `find_earliest`, `claim_principal_diagnosis`, `claim_principal_procedure` |
| `extensions/cql/src/cql/clinical.cpp` | Latest/Earliest resource by date field; principal diagnosis/procedure from FHIR Claim JSON | `find_latest`, `find_earliest`, `claim_principal_diagnosis`, `claim_principal_procedure` |
| `extensions/cql/src/cql/datetime.hpp` | Core temporal value type declaration | `cql::DateTimeValue`, `DateTimeValue::Precision`, `compare_at_precision`, `normalize_for_temporal_compare` |
| `extensions/cql/src/cql/datetime.cpp` | ISO 8601/CQL date-datetime-time parsing, canonical text, Julian day and epoch-millis conversion, precision-aware compare | `DateTimeValue::parse`, `DateTimeValue::to_string`, `DateTimeValue::to_epoch_millis`, `compare_at_precision`, `normalize_for_temporal_compare` |
| `extensions/cql/src/cql/interval.hpp` | Interval point and interval value types with the CQL interval operator surface | `BoundValue`, `BoundType`, `Interval`, `compare_bounds_nullable`, `is_json_interval`, `parse_point_value`, `parse_interval_array`, `precision_from_string` |
| `extensions/cql/src/cql/interval.cpp` | Interval algebra: bound compare (with uncertainty), effective/sentinel bounds, successor/predecessor, containment/overlap/meets/equality, width/size, intersect/union/except | `Interval::parse` (interval.cpp:~1100s), `Interval::contains_point`, `Interval::equals_nullable`, `Interval::meets_before_nullable`, `Interval::width_string`, `Interval::size_string`, `Interval::intersect`, `Interval::union_of` (interval.cpp:2000), `Interval::except_of`, `successor_bound`, `predecessor_bound`, `compare_bounds_nullable` |
| `extensions/cql/src/cql/logical.hpp` | Declarations for three-valued logical helpers | `logical_all_true`, `logical_any_true`, `logical_all_false`, `logical_any_false`, `logical_implies`, `logical_coalesce` |
| `extensions/cql/src/cql/logical.cpp` | AllTrue/AnyTrue/AllFalse/AnyFalse over JSON arrays, 3VL Implies, Coalesce | `logical_implies` (logical.cpp:131), `logical_coalesce` (logical.cpp:154) |
| `extensions/cql/src/cql/math.hpp` | Declarations for CQL §16 numeric operators on text-decoded decimals | `math_abs` … `math_truncate`, `cql_divide_text`, `CqlDivideResult` |
| `extensions/cql/src/cql/math.cpp` | Abs/Ceiling/Floor/Exp/Ln/Log/Power/Round/Sqrt/Truncate; exact scale-8 decimal division over digit strings | `math_round`, `math_power`, `cql_divide_text`, `parse_cql_decimal_text` |
| `extensions/cql/src/cql/optional.hpp` | Header-only C++11 `std::optional` replacement | `cql::Optional<T>`, `cql::NullOpt<T>()`, `cql::MakeOptional(...)` |
| `extensions/cql/src/cql/quantity.hpp` | Declarations for the FHIR Quantity module | `cql::ParsedQuantity`, `parse_quantity_json`, `format_quantity_json`, `quantity_compare`, `quantity_add`, `quantity_convert`, `quantity_round`, `to_quantity`, `to_concept` |
| `extensions/cql/src/cql/quantity.cpp` | Quantity JSON parse/format, UCUM/calendar unit validation and conversion, compare/add/subtract/multiply/divide/round at CQL Decimal scale 8 | `parse_quantity_json` (quantity.cpp:530), `quantity_compare`, `quantity_add`, `at_cql_decimal_scale`, `quantity_multiply`, `quantity_round`, `to_quantity`, `to_concept` |
| `extensions/cql/src/cql/ratio.hpp` | Declarations for the Ratio helpers | `ratio_numerator_value`, `ratio_value`, `ratio_to_string`, `ratio_compare` |
| `extensions/cql/src/cql/ratio.cpp` | FHIR Ratio extraction, value, CQL text form, 3VL equality/equivalence (port of the Python `ratioCompare` authority) | `ratio_compare` (ratio.cpp:251), `ratio_to_string` (ratio.cpp:162), `ratio_value` (ratio.cpp:123) |
| `extensions/cql/src/cql/valueset.hpp` | Declarations for code extraction, valueset membership, and coding matchers | `CodeValue`, `CodeExtractionResult`, `ValuesetPath`, `ValuesetCache`, `extract_codes`, `in_valueset`, `normalize_system`, `coding_matches`, `coding_matches_exact` |
| `extensions/cql/src/cql/valueset.cpp` | FHIR path resolution over resource JSON, code extraction (incl. not-done valueset), profile URL resolution, system normalization, coding matchers | `prepare_valueset_path`, `extract_codes`, `extract_codes_with_not_done_valueset`, `resolve_profile_url`, `in_valueset`, `normalize_system` (valueset.cpp:673), `coding_matches_exact` |

### extensions/cql/src (root)

The monolithic extension entry file defines every UDF callback and registers
them. The notes describe it in slices; its internal shape is: compat shims
and CQL constants at the top, then UDF bodies grouped by CQL operator family
(regex, interval relationships and precise variants, expand/collapse,
temporal comparison, duration/difference, age, uncertain-range arithmetic,
clinical/statistical wrappers, valueset membership and cache, structural
traversal, coding matchers, date quantity arithmetic, ratio/quantity, list
helpers, boundaries, predecessor/successor, interval set ops, math, CQL
2.0 conversions, `ConvertsTo*`, logical), and finally `LoadInternal`
(defined near the end) which registers roughly 200 scalar UDF overloads
under CamelCase and snake_case SQL names via `RegisterSpecialScalar`
(`extensions/cql/src/cql_extension.cpp:7872`, registration block around
lines 9933–10553).

| file | responsibility | key symbols |
|---|---|---|
| `extensions/cql/src/cql_extension.cpp` | All DuckDB scalar UDF callbacks and the registration entry point (~10.6k lines) | `LoadInternal`, `RegisterSpecialScalar`, `InValuesetFunc`, `CompareTemporal`, `CqlDurationBetweenString`, `ExpandIntervalUnits`, `CollapseIntervalsFunc`, `g_valueset_cache` |
| `extensions/cql/src/include/cql_extension.hpp` | Extension entry class declaration | `CqlExtension`, `CqlExtension::Load` (cql_extension.cpp:10580), `Name`, `Version` |

### extensions/cql/src/include/shared

A shared vendored table used by both the CQL and FHIRPath quantity
arithmetic; the file header names duckdb-fhirpath-cpp as the canonical
source, and the audit report flags drift as design debt
(`extensions/cql/src/include/shared/ucum_units.hpp:1`).

| file | responsibility | key symbols |
|---|---|---|
| `extensions/cql/src/include/shared/ucum_units.hpp` | UCUM → base-unit conversion table and helper | `fhir::UnitConversion`, `fhir::GetUcumUnitTable`, `fhir::ConvertToBaseUnit` |

## How it fits together

1. DuckDB loads the extension and calls `CqlExtension::Load`, which calls
   `LoadInternal` in `extensions/cql/src/cql_extension.cpp`; that registers
   every scalar UDF with `RegisterSpecialScalar`, which forces
   SPECIAL_HANDLING null processing so each UDF handles NULLs itself
   (`extensions/cql/src/cql_extension.cpp:7876`).
2. The CQL translator (Python side) emits SQL that calls these UDFs;
   registration binds CamelCase names plus snake_case aliases to the same
   callbacks (e.g. `quantityAdd`/`quantity_add`, cql_extension.cpp:10345-10347).
3. Each UDF reads VARCHAR arguments, shims DuckDB version differences via
   `fhir4ds_compat::data`/`validity`, and calls into the
   `extensions/cql/src/cql/` helpers.
4. Temporal values are parsed into `cql::DateTimeValue`; interval arguments
   are parsed by `Interval::parse` (CQL or FHIR Period shape); quantities
   and ratios by `parse_quantity_json` and the ratio component readers.
5. Precision-sensitive comparisons route through `compare_at_precision`,
   `compare_bounds_nullable`, and the uncertainty machinery, returning
   three-valued results that the UDF layer maps NullOpt → SQL NULL.
6. The valueset UDFs (`InValuesetFunc`, `EquivalentInValuesetFunc`) resolve
   codes via the valueset module and test membership against the
   process-global `g_valueset_cache` under `g_valueset_cache_mutex`; the
   browser bridge `web/shared/valuesetBridge.ts` seeds that cache through
   the `cql_valueset_cache_add` UDF (`extensions/cql/src/cql_extension.cpp:10281-10287`).
7. Where a Python fallback UDF exists under
   `fhir4ds/cql/duckdb/udf/` or `fhir4ds/cql/duckdb/macros/`, the C++
   behavior must mirror it; several registrations exist only so the
   browser/WASM surface keeps functions the desktop gets from Python
   macros (e.g. `ToDate`, `extensions/cql/src/cql_extension.cpp:10499`).

## Dependencies

In (what this package consumes):

- DuckDB v1.5.2 extension API (`duckdb.hpp`, `ExtensionLoader`, vector
  machinery); version-adaptive registration via `CQL_FN_IDENTIFIER`
  (`extensions/cql/src/cql_extension.cpp:9-13`).
- Vendored yyjson (`duckdb_yyjson` namespace) for JSON parse/serialize.
- C++11 only: `cql::Optional<T>` from `extensions/cql/src/cql/optional.hpp`
  replaces `std::optional` package-wide; a pthread rwlock shim provides
  `std::shared_mutex` when the TU compiles as C++11
  (`extensions/cql/src/cql_extension.cpp:47-89`).
- Python-side counterparts that mirror behavior: `fhir4ds/cql/duckdb/udf/*`,
  `fhir4ds/cql/duckdb/macros/*`, `fhir4ds/cql/translator/*`, and the
  browser bridge `web/shared/valuesetBridge.ts`.
- System clock/timezone for `evaluation_request_offset_minutes` and
  `dateTimeNow`; env var `FHIR4DS_PROFILE_CPP_VALUESET` enables valueset
  profiling (`extensions/cql/src/cql_extension.cpp:4996`).

Out (what consumes this package):

- The extension loader itself (external DuckDB runtime).
- SQL emitted by `fhir4ds/cql/translator/` and browser SQL; the valueset
  bridge in `web/shared/valuesetBridge.ts` calls the cache UDFs directly
  (`extensions/cql/src/cql_extension.cpp:10263-10287`).
- `extensions/fhirpath/src/fhirpath/evaluator.cpp` shares the UCUM table in
  `extensions/cql/src/include/shared/ucum_units.hpp`.

## Resources

- No files, network, or database I/O in the cql/ helpers; all operate on
  in-memory strings. UDFs read vectors and write result vectors.
- Shared mutable state: the process-wide valueset cache `g_valueset_cache`
  (guarded by `g_valueset_cache_mutex`, shared lock per chunk for reads,
  unique for load/clear — `extensions/cql/src/cql_extension.cpp:4971-4979`)
  and the optional profiling map `g_valueset_profile` plus an unbounded
  simple-path cache in the valueset module
  (`extensions/cql/src/cql/valueset.cpp:159-180`).

## Invariants and traps

- `age_in_*` compute complete units while `diff_*` count calendar boundary
  crossings — semantically opposite; mixing them changes CQL semantics
  (`extensions/cql/src/cql/age.cpp:156-160`).
- Leap-year/month-length logic is duplicated in
  `extensions/cql/src/cql_extension.cpp:119`,
  `extensions/cql/src/cql_extension.cpp:6159`,
  `extensions/cql/src/cql_extension.cpp:8749`,
  `extensions/cql/src/cql/interval.cpp:677`, and
  `extensions/cql/src/cql/age.cpp` — fixes must be mirrored in all copies.
- `DateTimeValue` comparison operators compare at Millisecond precision and
  ignore authored precision; precision-aware callers must use
  `compare_at_precision` (`extensions/cql/src/cql/datetime.cpp:355-377`).
- `to_epoch_millis` returns wall-clock millis and ignores
  `tz_offset_minutes`; callers must subtract the offset separately
  (`extensions/cql/src/cql/datetime.cpp:348-353`).
- `compare` on `BoundValue` returns −2 for incomparable/uncertain; boolean
  algebra must test `cmp != -2` before ordering
  (`extensions/cql/src/cql/interval.cpp:135`).
- Open null bounds are unknown (SQL NULL); closed null bounds resolve to
  point-type extrema via sentinel helpers that infer the point type from
  the peer interval (`extensions/cql/src/cql/interval.cpp:1517-1521`).
- `PrecisionIntervalUncertainFor` dispatches on the literal macro-expanded
  function name; renaming a `*PreciseFunc` silently loses its uncertainty
  guard (`extensions/cql/src/cql_extension.cpp:1764-1783`).
- Null-argument order differs by design across interval relationship UDFs
  (e.g. `IntervalContainsFunc` maps null first arg to false, second to NULL;
  `cql_extension.cpp:1222-1233`); several failure mappings are
  inconsistent-by-design across the family
  (`extensions/cql/src/cql_extension.cpp:1544`, `extensions/cql/src/cql_extension.cpp:1461`).
- NULL precision means the spec default for boundary overloads, and DOUBLE
  boundary arguments must use shortest round-trip text, never %.17g
  (`extensions/cql/src/cql_extension.cpp:7885-7893`).
- `python_double_decimal_scale` mimics Python `str()`/`Decimal`: an integral
  double has scale 1, so predecessor of `1.0` steps by 0.1
  (`extensions/cql/src/cql_extension.cpp:8178-8182`).
- Quantity duration factors are integral milliseconds so 1 h == 60 min is
  exact in binary64; fractional factors reintroduce a 1-ULP bug
  (`extensions/cql/src/cql/quantity.cpp:355-366`).
- Temperature conversions special-case `[degF]`/`degF` and `K` against a
  Celsius pivot in both `to_base` and `from_base`
  (`extensions/cql/src/cql/quantity.cpp:203-227`).
- List-vector writes must push values before writing `list_entries`
  (`ListVector::PushBack` can reallocate) and call
  `ListVector::SetListSize` afterwards
  (`extensions/cql/src/cql_extension.cpp:7589-7590`,
  `extensions/cql/src/cql_extension.cpp:7631`).
- `extractCodes` collects offsets/counts before writing list entries for the
  same reason (`extensions/cql/src/cql_extension.cpp:4814-4844`).
- `ExpandTemporalInterval` truncates only the low bound to the `per` grid;
  expanding temporal with a per coarser than the boundary precision yields
  an empty list, not NULL (`extensions/cql/src/cql_extension.cpp:2520-2530`).
- `MAX_EXPAND_POINTS` (10000) caps are silent; the list `expand` returns
  NULL on overflow while the point path truncates
  (`extensions/cql/src/cql_extension.cpp:2802-2804`).
- `quantityToInterval`, `dateAddQuantity`, `dateSubtractQuantity`, and
  `cqlDateTimeAdd` share a quantity-arithmetic core whose Time output must
  byte-match the Python authority's `0001-01-01T` prefix convention
  (`extensions/cql/src/cql_extension.cpp:10219-10224`).
- AllTrue/AllFalse map a NULL list to true; AnyTrue/AnyFalse map it to
  false — unifying these breaks CQL empty-list semantics
  (`extensions/cql/src/cql_extension.cpp:9620-9686`).
- `ElementAt` is 0-based with negative wraparound; out-of-range yields NULL
  (`extensions/cql/src/cql_extension.cpp:7525-7532`).
- `extract_first_code` always emits `system + "|" + code`, so a missing
  system yields a leading pipe (`extensions/cql/src/cql/valueset.cpp:628`).
- `coding_matches_exact` treats a NULL display/version argument as requiring
  the field to be absent from the coding
  (`extensions/cql/src/cql/valueset.cpp:946-955`).
- Encounter matching in the claim UDFs is a suffix string compare, so short
  ids can suffix-match unrelated references
  (`extensions/cql/src/cql/clinical.cpp:94-95`).
- `statistical_variance` is sample variance (n−1); null rules differ per
  statistical function (`extensions/cql/src/cql/aggregate.cpp:56-58`).
- Unparseable JSON is frequently conflated with missing data — e.g.
  malformed lists make `logical_all_true` return true
  (`extensions/cql/src/cql/logical.cpp:30-37`), and ratio extraction returns
  NULL for malformed JSON with no error signal
  (`extensions/cql/src/cql/ratio.cpp:100-103`).

## Open questions

- Whether the `age_in_*`/`diff_*` methods without direct non-test callers
  are invoked through macros in `extensions/cql/src/cql_extension.cpp:4081`
  was not established
  (`notes: age.cpp.md`, `age.hpp.md`).
- Whether `extract_birthdate` has any non-test caller (possibly reserved for
  no-Python/browser surfaces) is unresolved
  (`notes: age.cpp.md`, `age.hpp.md`).
- Whether the C++ `ElementAt` ANY-list out-of-range → NULL behavior matches
  the Python fallback was not verified
  (`notes: cql_extension.cpp#L7501-8000.md`).
- Registration sites for `DateTimeSameOrBeforeFunc`/`DateTimeSameOrAfterFunc`
  were never found; they may be dead code
  (`notes: cql_extension.cpp#L3001-3500.md`).
- Whether `interval_open_null_uncertain` and the Quantity-unknown helpers
  treat Quantity intervals and temporal intervals identically was not
  verifiable (`notes: cql_extension.cpp#L1501-2000.md`).
- Whether snake_case aliases are added automatically by
  `RegisterSpecialScalar` for all CamelCase functions is unconfirmed
  (`notes: cql_extension.cpp#L10001-10500.md`).
- Whether `LogicalAllTrueFunc` (JSON) and `LogicalAllTrueBoolListFunc` are
  both registered publicly, or one is translator-internal, is not
  established (`notes: cql_extension.cpp#L9001-9500.md`).
- Whether `has_not_done_valueset`-true should return true (rather than NULL)
  for the equivalent-in path has no spec citation in the notes
  (`notes: cql_extension.cpp#L5001-5500.md`).
- Whether any Python counterpart depends on the lowercase `\uXXXX` escape
  parity enforced by `LowercaseUnicodeEscapes` is unconfirmed
  (`notes: cql_extension.cpp#L5501-6000.md`).
- Whether the parallel calendar helpers in
  `extensions/cql/src/cql/interval.cpp` and `extensions/cql/src/cql/age.cpp`
  are kept in sync by tests is not visible from the notes
  (`notes: cql_extension.cpp#L6001-6500.md`).
- The exact registered SQL names for several callback groups (precise
  interval UDFs, expand/date-time, conversions) are spread through the
  registration block; slices outside the 9501–10500 range could not confirm
  them all (`notes: cql_extension.cpp#L9001-9500.md` and others).
- Whether `canonicalize_url` and `has_not_done_valueset` in
  `extensions/cql/src/cql/valueset.cpp` have any non-test caller is
  unresolved (`notes: valueset.cpp#L501-964.md`).
- `fhir::ConvertToBaseUnit` has no non-test caller found in the worktree;
  whether some build path uses it is unconfirmed
  (`notes: ucum_units.hpp.md`).
- The drift status of `extensions/cql/src/include/shared/ucum_units.hpp`
  versus its canonical duckdb-fhirpath-cpp source is unknown
  (`notes: quantity.cpp#L1-500.md`, `ucum_units.hpp.md`).
- Whether the `ParsedQuantity::precision` field means digits after the
  decimal point vs authored precision is not fully established
  (`notes: quantity.hpp.md`, `quantity.cpp#L501-1000.md`).
- Whether the evaluation-request offset default is correct for
  WASM/browser contexts could not be established
  (`notes: cql_extension.cpp#L3001-3500.md`).

