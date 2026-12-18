# Rules — CQL C++ extension

Rules a maintainer must keep, moved VERBATIM from `extensions/cql/AGENTS.md`. Each entry keeps its id
(`EC###`) so older notes that cite a section still resolve.
Not auto-loaded into any agent's context; the package `AGENTS.md` links here.

| id | title | package |
|---|---|---|
| EC007 | DuckDB Version Compatibility | extensions/cql/AGENTS.md |
| EC008 | Architecture | extensions/cql/AGENTS.md |
| EC009 | Registered UDFs (~80+) | extensions/cql/AGENTS.md |
| EC010 | Key Implementation Details | extensions/cql/AGENTS.md |

<a id="EC007"></a>

## DuckDB Version Compatibility

Pinned to **DuckDB v1.5.2**. Key constraints:

- **C++11 only** — DuckDB compiles with C++11. This extension uses `cql::Optional<T>` (in `src/cql/optional.hpp`) instead of `std::optional`. No `std::variant`, `std::string_view`, structured bindings, or other C++17+ features.
- **yyjson namespace** — yyjson types are in `namespace duckdb_yyjson`. All .cpp files that use yyjson must have `using namespace duckdb_yyjson;`. Do NOT forward-declare `yyjson_doc`/`yyjson_val` in global scope.
- **No `ExtensionUtil`** — Removed in v1.5.0. Use `ExtensionLoader` and `loader.RegisterFunction()`.
- **`ListVector::GetData()` returns a pointer** — Use `auto list_entries = ...` not `auto &list_entries = ...`.


<a id="EC008"></a>

## Architecture

```
src/
  cql_extension.cpp          — Extension entry, UDF registrations (~80+ functions)
  cql/
    optional.hpp             — C++11 Optional<T> (replaces std::optional)
    datetime.hpp/cpp         — DateTimeValue: parse, compare, Julian day, arithmetic
    age.hpp/cpp              — AgeCalculator: years/months/days/hours/minutes/seconds
    interval.hpp/cpp         — Interval: parse, contains, overlaps, before/after, meets, width
    clinical.hpp/cpp         — Latest/Earliest resource selection, claim_principal_*
    valueset.hpp/cpp         — extractCodes, extractFirstCode/System/Value, resolveProfileUrl
    aggregate.hpp/cpp        — statisticalMedian, Mode, StdDev, Variance
    ratio.hpp/cpp            — ratioValue, ratioNumerator/Denominator Value/Unit, RatioToString
    quantity.hpp/cpp         — quantityValue/Unit, parseQuantity, compare/add/subtract/convert
  include/
    cql_extension.hpp        — Extension class declaration
```

### Module Responsibilities

- **datetime**: Core date/time value type. Parses ISO 8601 strings, computes Julian days, supports date arithmetic with quantities. All other modules depend on this.
- **age**: Extracts `birthDate` from FHIR Patient JSON, computes age at a reference date in various units.
- **interval**: CQL interval algebra. Parses both CQL format (`low`/`high`/`lowClosed`/`highClosed`) and FHIR Period format (`start`/`end`). Supports point-in-interval, interval-interval operations, and `collapse_intervals`.
- **clinical**: `Latest`/`Earliest` select resources by a date field. `claim_principal_diagnosis`/`claim_principal_procedure` extract from FHIR Claim resources.
- **valueset**: Code extraction from FHIR CodeableConcept fields. `in_valueset` membership test (stub — returns false, intended for external cache population). `resolveProfileUrl` derives base resource types from StructureDefinition URLs with a small alias layer for opaque profile slugs.
- **aggregate**: Statistical functions operating on `DOUBLE[]` lists.
- **ratio**: Extract and compute from FHIR Ratio structures (numerator/denominator value, unit, ratio) and format internal Ratio JSON as CQL round-trippable `<quantity>:<quantity>` text.
- **quantity**: FHIR Quantity arithmetic with unit conversion (weight, length, time, volume units). `quantityCompare`, `quantityAdd`, `quantitySubtract`, `quantityConvert`.


<a id="EC009"></a>

## Registered UDFs (~80+)

### Age Functions
`AgeInYears`, `AgeInYearsAt`, `AgeInMonths`, `AgeInMonthsAt`, `AgeInDays`, `AgeInDaysAt`, `AgeInHours`, `AgeInHoursAt`, `AgeInMinutes`, `AgeInMinutesAt`, `AgeInSeconds`, `AgeInSecondsAt`

### DateTime Functions
`differenceInYears`, `differenceInMonths`, `differenceInDays`, `differenceInHours`, `differenceInMinutes`, `differenceInSeconds`, `weeksBetween`, `dateTimeNow`, `dateTimeToday`, `dateTimeSameAs`, `dateTimeSameOrBefore`, `dateTimeSameOrAfter`, `dateTimeAfter`, `dateTimeBefore`, `dateTimeOnOrBefore`, `dateTimeOnOrAfter`, `dateComponent`, `dateTimeTimeOfDay`, `dateAddQuantity`, `dateSubtractQuantity`

### Interval Functions
`intervalContains`, `intervalStart`, `intervalEnd`, `intervalWidth`, `intervalOverlaps`, `intervalBefore`, `intervalAfter`, `intervalIncludes`, `intervalIncludedIn`, `intervalFromBounds`, `intervalEquals`, `intervalEquivalent`, `intervalMeets`, `intervalMeetsBefore`, `intervalMeetsAfter`, `intervalProperlyIncludes`, `intervalOverlapsBefore`, `intervalOverlapsAfter`, `intervalStartsSame`, `intervalEndsSame`, `collapse_intervals`

### Clinical Functions
`Latest`, `Earliest`, `claim_principal_diagnosis`, `claim_principal_procedure`

### Aggregate Functions
`statisticalMedian`, `statisticalMode`, `statisticalVariance`, `statisticalStdDev`

### Valueset Functions
`extractCodes`, `extractFirstCode`, `extractFirstCodeSystem`, `extractFirstCodeValue`, `resolveProfileUrl`, `in_valueset`

### Ratio Functions
`ratioNumeratorValue`, `ratioDenominatorValue`, `ratioValue`, `ratioNumeratorUnit`, `ratioDenominatorUnit`, `RatioToString`

### Quantity Functions
`quantityValue`, `quantityUnit`, `parseQuantity`, `quantityCompare`, `quantityAdd`, `quantitySubtract`, `quantityConvert`

### List Functions
`SingletonFrom`, `ElementAt`, `jsonConcat`

### Browser/WASM Registration Invariant

DuckDB-WASM cannot call Python fallback UDFs. Any CQL function emitted into
browser SQL must be registered by the compiled C++ extension or supplied as a
pure SQL macro. Avoid leaving browser-required registrations behind
`__EMSCRIPTEN__` without an equivalent native C++-only validation path; native
Python fallback can otherwise hide browser-only regressions.

All CamelCase functions also have snake_case aliases (e.g., `age_in_years`, `interval_contains`, `quantity_value`).


<a id="EC010"></a>

## Key Implementation Details

### cql::Optional<T>
C++11 replacement for `std::optional<T>`. Provides `has_value()`, `operator bool()`, `operator*()`, `operator->()`, `value()`. Factory functions: `NullOpt<T>()`, `MakeOptional(value)`. Used throughout all CQL modules.

### CQL-14 Time Constructor Null Precision
CQL-14 HISTORIAN fixed translated `Time(...)` constructors so trailing null
components are unspecified precision, not invalid input. Per the current CQL
Reference, `Time(12, null)` preserves hour precision as `T12`,
`Time(12, 30, null)` preserves minute precision as `T12:30`, and
`Time(12, 30, 0, null)` preserves second precision as `T12:30:00`. Gaps where
a finer component is specified below a null component, such as
`Time(12, null, 0)`, still return SQL NULL. Keep translated CQL execution
aligned across forced Python fallback and native-loaded DuckDB registrations.

### CQL-15 Interval Collapse/Expand Per Boundaries
CQL-15 EXPLORER fixed interval Part 1 fragility around empty and
`per`-qualified interval lists. `collapse` over an empty interval list returns
`[]`, while a null list returns SQL NULL, and forced Python, native-loaded, and
no-Python C++ surfaces must agree. `collapse ... per` and `expand ... per`
must preserve the authored Quantity and enforce point-type compatibility:
numeric intervals only accept default-unit Quantity (`'1'` or no unit), while
temporal intervals require temporal units and Quantity intervals require
compatible Quantity units. Compatible translated `collapse ... per` routes
through `expand(list, per)` before `collapse_intervals(...)` so the authored
partition size participates in collapse; incompatible static `per` lowers to
SQL NULL. Do not silently drop `per` in translation or ignore incompatible
units such as `per 1 'cm'` on numeric intervals. Keep
`.temp/qa/cql15_explorer_probe.py`, `test_interval_part1_parity.py`,
native C++ rebuild/copy, and full conformance aligned when changing this path.
Malformed non-null public `expand`/`expand_points` `per` arguments are not the
same as omitted or SQL NULL `per`: invalid Quantity JSON, missing/non-numeric
`value`, or Boolean/string values must return SQL NULL across forced Python,
native-loaded, and no-Python/browser-style C++ surfaces.

### DateTimeValue
Stores year/month/day/hour/minute/second as `int32_t` fields with an `Optional` wrapper per field for partial dates. Supports ISO 8601 parsing, Julian day conversion, and comparison operators. Date arithmetic uses quantity JSON (`{"value":N,"unit":"d/mo/a"}`).

### Unit Conversion (Quantity)
Supports conversion between compatible units: weight (kg/g/mg/mcg/ng/lb/oz), length (m/cm/mm/km/in/ft), time (s/min/h/d/wk/mo/a), volume (L/mL/dL). Uses conversion-to-base-unit approach.

### Interval Parsing
Accepts both CQL format (`{"low":"...","high":"...","lowClosed":true,"highClosed":true}`) and FHIR Period format (`{"start":"...","end":"..."}`). Plain date strings are auto-wrapped as point intervals.

`intervalStart` and `intervalEnd` are semantic CQL public helpers. They must
return effective boundaries rather than raw JSON fields: open low bounds use
successor and open high bounds use predecessor. Day-precision DateTime marker
values such as `2024-01-31T` step by one day and keep the trailing `T`; fully
timestamped DateTime values step by one millisecond. Keep native C++,
native-loaded Python registration, forced Python fallback, and
no-Python/browser-style direct helper tests aligned for this surface.

Interval equality and equivalence use semantic `Start`/`End` boundaries, not raw
JSON fields or open/closed flag identity. Keep `Interval(1, 6] = Interval[2, 6]`
true across translated SQL, Python fallback registration, native-loaded
registration, and no-Python/browser-style C++ direct helpers. Precision-aware
interval helpers must return SQL NULL when partial Date/DateTime precision makes
the relationship unknown, and `intervalStartsSame`/`intervalEndsSame` return
NULL when the required boundary is absent.


