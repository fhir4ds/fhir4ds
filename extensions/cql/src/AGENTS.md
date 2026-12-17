# extensions/cql/src — working notes

## Where things live

- `extensions/cql/src/cql_extension.cpp` — the monolithic extension file
  (~10.6k lines): every UDF callback plus the `LoadInternal` registration
  block near the end (registration via `RegisterSpecialScalar`,
  `extensions/cql/src/cql_extension.cpp:7872`).
- `extensions/cql/src/cql/` — support library, one header/impl pair per
  module: `extensions/cql/src/cql/datetime.hpp`/`datetime.cpp` (the core
  `cql::DateTimeValue` type), `interval` (interval algebra),
  `quantity`, `ratio`, `valueset`, `boundary`, `age`, `aggregate`,
  `clinical`, `logical`, `math`, `optional`.
- `extensions/cql/src/include/cql_extension.hpp` — extension entry class.
- `extensions/cql/src/include/shared/ucum_units.hpp` — shared UCUM table
  (canonical copy lives in duckdb-fhirpath-cpp; drift is known debt).

## Rules to keep

- C++11 only (DuckDB constraint): use `cql::Optional<T>` /
  `cql::NullOpt<T>()` from `extensions/cql/src/cql/optional.hpp`, never
  `std::optional` or C++17 features.
- Python UDFs/macros under `fhir4ds/cql/duckdb/udf/` and
  `fhir4ds/cql/duckdb/macros/` are the semantic authority; C++ must mirror
  them. Changes on either side must be mirrored, including byte-level
  parity details (lowercase `\uXXXX` escapes, `0001-01-01T` Time prefixes,
  ` NormalizeTimestampBoundText` ↔ `_normalize_timestamp_bound`).
- Values are transported as VARCHAR/text (Quantity JSON, Ratio JSON,
  interval JSON, uncertain-range JSON); helpers return
  `cql::Optional<T>` and failures become SQL NULL, not exceptions — except
  where CQL specifies a throw (`intervalWidth` for DateTime/Time,
  `ValidateCqlDateTimeRange` year range).
- Register every UDF through `RegisterSpecialScalar` (SPECIAL_HANDLING
  null processing): each UDF must handle NULL inputs itself.
- Keep CamelCase and snake_case SQL aliases registered together.
- Browser/WASM invariant: any registration removed here must keep an
  equivalent SQL macro or no-Python test (e.g. `ToDate` exists because wasm
  has no Python UDF surface, `extensions/cql/src/cql_extension.cpp:10497-10499`).
- Interval UDFs must stay registered for native and WASM builds so
  browser-required functions are validated by the native test path
  (`extensions/cql/src/cql_extension.cpp:9992`).
- List-vector results: push values with `ListVector::PushBack` BEFORE
  writing `list_entries`, then call `ListVector::SetListSize`
  (`extensions/cql/src/cql_extension.cpp:7589-7590`,
  `extensions/cql/src/cql_extension.cpp:7631`).
- Uncertainty model: unparseable vs NULL vs uncertain have deliberately
  different mappings per UDF (false vs NULL); do not "unify" them.

## Traps

- `age_in_*` (complete units) vs `diff_*` (boundary crossings) are
  semantically opposite (`extensions/cql/src/cql/age.cpp:156-160`).
- Leap-year/month-length code is duplicated in at least
  `extensions/cql/src/cql_extension.cpp:119`,
  `extensions/cql/src/cql_extension.cpp:6159`,
  `extensions/cql/src/cql_extension.cpp:8749`,
  `extensions/cql/src/cql/interval.cpp:677`, and
  `extensions/cql/src/cql/age.cpp` — mirror any fix everywhere.
- `DateTimeValue` operators ignore authored precision (compare at
  Millisecond); use `compare_at_precision`
  (`extensions/cql/src/cql/datetime.cpp:355-377`).
- `to_epoch_millis` is wall-clock; subtract `tz_offset_minutes` yourself
  (`extensions/cql/src/cql/datetime.cpp:348-353`).
- `BoundValue::compare` −2 means incomparable/uncertain — check it before
  every ordering branch (`extensions/cql/src/cql/interval.cpp:135`).
- Open null bounds are NULL; closed null bounds resolve to point-type
  extrema via peer-inferred sentinels
  (`extensions/cql/src/cql/interval.cpp:1517-1521`).
- `PrecisionIntervalUncertainFor` dispatches on the macro-expanded function
  name string; renaming a `*PreciseFunc` silently disables its uncertainty
  guard (`extensions/cql/src/cql_extension.cpp:1764-1783`).
- Boundary DOUBLE args need shortest round-trip text
  (`extensions/cql/src/cql_extension.cpp:7885-7893`); NULL precision means
  spec default (8), not NULL result.
- Quantity duration factors must stay integral milliseconds
  (`extensions/cql/src/cql/quantity.cpp:355-366`); temperature units need
  affine special-casing in both `to_base` and `from_base`.
- AllTrue/AllFalse: NULL list → true; AnyTrue/AnyFalse: NULL list → false.
  Do not unify (`extensions/cql/src/cql_extension.cpp:9620-9686`).
- `expand` truncates only the LOW bound to the per grid; coarser-per
  temporal expansions return an empty list, not NULL
  (`extensions/cql/src/cql_extension.cpp:2520-2530`).
- `ElementAt` is 0-based with negative wraparound; out-of-range → NULL
  (`extensions/cql/src/cql_extension.cpp:7525-7532`).
- Encounter matching in `extensions/cql/src/cql/clinical.cpp` is a suffix
  compare — short ids can match unrelated references.
- Malformed JSON is often conflated with missing data (NULL or empty-list
  defaults) rather than erroring; preserve that behavior unless changing
  the Python side too.

## Tests

Run this package's tests with:

    python3 -m pytest extensions/cql/tests -q

(Do not assume the suite covers the Python-parity fixtures on the
`fhir4ds/cql/` side; cross-check there when changing shared semantics.)

## More

Architecture overview: [docs/architecture/extensions__cql__src.md](../../docs/architecture/extensions__cql__src.md).

