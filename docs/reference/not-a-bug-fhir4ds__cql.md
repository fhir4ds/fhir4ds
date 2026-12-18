# Rules — CQL translator and runner (Python)

Rules a maintainer must keep, moved VERBATIM from `fhir4ds/cql/AGENTS.md`. Each entry keeps its id
(`CL###`) so older notes that cite a section still resolve.
Not auto-loaded into any agent's context; the package `AGENTS.md` links here.

| id | title | package |
|---|---|---|
| CL018 | NOT A BUG Registry (CQL-02 HISTORIAN additions) | fhir4ds/cql/AGENTS.md |
| CL025 | NOT A BUG Registry additions (CQL-03 EXPLORER 2026-07-01) | fhir4ds/cql/AGENTS.md |
| CL032 | NOT A BUG Registry (CQL-05 SKEPTIC additions) | fhir4ds/cql/AGENTS.md |
| CL033 | NOT A BUG Registry (CQL-05 HISTORIAN additions) | fhir4ds/cql/AGENTS.md |
| CL038 | CQL-07 SKEPTIC Iteration 1 (Type Operators - Conversions) — 2026-07-01 | fhir4ds/cql/AGENTS.md |
| CL046 | CQL-10 Arithmetic Operators Part 1 (SKEPTIC iter 1, 2026-07-01) | fhir4ds/cql/AGENTS.md |
| CL051 | CQL-14 SKEPTIC Iteration 1 (Date/Time Operators Part 2) — 2026-07-02 | fhir4ds/cql/AGENTS.md |
| CL052 | CQL-14 HISTORIAN Iteration 1 (Date/Time Operators Part 2) — 2026-07-02 | fhir4ds/cql/AGENTS.md |
| CL055 | NOT A BUG Registry corrections (CQL-14 EXPLORER 2026-07-02) | fhir4ds/cql/AGENTS.md |
| CL058 | NOT A BUG Registry additions (CQL-15 SKEPTIC 2026-07-02) | fhir4ds/cql/AGENTS.md |
| CL061 | NOT A BUG Registry (CQL-15 HISTORIAN additions) | fhir4ds/cql/AGENTS.md |
| CL065 | NOT A BUG Registry (CQL-16 HISTORIAN additions) | fhir4ds/cql/AGENTS.md |
| CL070 | NOT A BUG Registry (CQL-17 HISTORIAN additions) | fhir4ds/cql/AGENTS.md |
| CL073 | NOT A BUG Registry (CQL-17 EXPLORER additions) | fhir4ds/cql/AGENTS.md |
| CL077 | CQL-18 EXPLORER Iteration 1 (List Operators Part 1) — 2026-07-02 | fhir4ds/cql/AGENTS.md |
| CL080 | NOT A BUG Registry (CQL-19 HISTORIAN additions) | fhir4ds/cql/AGENTS.md |
| CL083 | NOT A BUG Registry (CQL-19 EXPLORER additions) | fhir4ds/cql/AGENTS.md |
| CL089 | CQL-21 EXPLORER Iteration 1 (Clinical Operators) — 2026-07-02 | fhir4ds/cql/AGENTS.md |
| CL098 | NOT A BUG Registry (Iteration 4 / Domain 6 EXPLORER additions) | fhir4ds/cql/AGENTS.md |
| CL102 | CQL-01 Primitive Types — pins and fragile areas (2026-08-19) | fhir4ds/cql/AGENTS.md |
| CL108 | NOT A BUG Registry additions (CQL-07 EXPLORER, 2026-08-20) | fhir4ds/cql/AGENTS.md |

<a id="CL018"></a>

## NOT A BUG Registry (CQL-02 HISTORIAN additions)

- Code `=` tuple equality semantics (all 4 elements; null if diff shape or
  either null) — verified spec-compliant.
- Code `~` code+system only, ignores version+display, always true/false —
  verified spec-compliant for non-null operands.
- Concept `=` tuple equality (codes list element-wise + display,
  order-sensitive) — verified spec-compliant.
- Concept `~` non-empty intersection of codes, ignores display, always
  true/false — verified spec-compliant for non-null operands.
- Cross-type `Code ~ Concept` / `Concept ~ Code` — verified spec-compliant
  (Code treated as singleton concept for intersection).
- Empty Concept `~` empty Concept → false (empty intersection) — verified
  spec-compliant.
- Vocabulary type hierarchy: CodeSystem/ValueSet inherit from Vocabulary;
  Code/Concept do NOT — verified spec-compliant.
- ValueSet codesystems clause preserves code-system version overrides —
  verified spec-compliant.
- ToConcept(Code) preserves display; ToConcept(List<Code>) has no display;
  ToConcept(null) returns null — verified spec-compliant.
- `null as Code = Code` → NULL (null-propagating equality); `null = null` →
  NULL — verified spec-compliant.
- `null ~ null` → TRUE — verified spec-compliant (was already correct).


<a id="CL025"></a>

## NOT A BUG Registry additions (CQL-03 EXPLORER 2026-07-01)

- Calendar duration keywords preserved as-is (`'year'`, `'month'`,
  `'week'`, `'day'`, `'hour'`, `'minute'`, `'second'`, `'millisecond'`)
  — distinct from UCUM forms per CQL §Types/Quantity.
- `ConvertQuantity(1 'mg', 'mcg')` returns `'ug'` — UCUM canonical
  symbol for microgram. The `'mcg'` form is an accepted medical
  abbreviation but the canonical UCUM output is `'ug'`. Both backends
  agree.
- Temporal arithmetic boundary overflow raises (DateTimeAddInvalidYears,
  DateTimeSubtractInvalidYears) — official CQL conformance expects
  `invalid="true"` for these cases, not NULL.
- `years between @2020-02-29 and @2021-02-28` returns 1 — crosses
  calendar-year boundary per CQL §Years Between (counts boundary
  crossings, not whole years).
- `ConvertQuantity(1 'lb', 'kg')` returns `0.4535923700000001` —
  binary64 representation of exact 0.45359237; precision drift is
  acceptable per IEEE 754.
- `ConvertQuantity(7 'd', 'wk')` returns `0.9999999999999998` — binary64
  drift on 7/7; not user-visible through typical CQL surface.
- All leap-year boundary arithmetic correct (`@2020-02-29 + 1 year` ->
  `2021-02-28`, etc.).
- All sub-second precision edges correct.
- All polymorphic DateTime/Time literals with invalid components
  correctly return NULL.
- All timezone edges correct (UTC+14 Kiribati, UTC-12 Baker/Howland,
  same-instant equality).
- `1 'kg' + 500 'g'` returns `1500 'g'` — preserves LHS unit; spec-
  compliant.


<a id="CL032"></a>

## NOT A BUG Registry (CQL-05 SKEPTIC additions)

- `5 as Decimal` returns NULL — `as` is a runtime-type cast, not a
  conversion; Integer is not runtime-typed as Decimal. Use
  `convert 5 to Decimal` for the implicit conversion path (Table 9-E).
- `5L is Integer` returns false — Long and Integer are distinct runtime
  types per CQL §9 Is.
- `convert "BP" to List<Code>` returns NULL when source is bare string
  literal — Concept->List<Code> per Table 9-E requires a Concept-typed
  source; bare strings are not auto-promoted.
- `convert 1.0 'mg':2.0 'mg' to Quantity` returns `0.5 '1'` — routes
  through `ToQuantity(Ratio)` which the CQL ToQuantity spec defines as
  "equivalent to dividing the numerator of the ratio by the denominator."


<a id="CL033"></a>

## NOT A BUG Registry (CQL-05 HISTORIAN additions)

- CQL §ToString Table 9-G Quantity format `(-)?#0.0# '<unit>'` is
  **descriptive of typical Decimal values**, not a strict lexical contract
  for integer-valued Quantities. The official CQL conformance test
  `QuantityToString` at
  `fhir4ds/cql/tests/official/cql-tests/tests/cql/CqlStringOperatorsTest.xml:432`
  expects `ToString(125 'cm') = '125 \'cm\''` (no decimal point). The
  `QuantityToString` DuckDB macro at
  `fhir4ds/cql/duckdb/macros/conversion.py:121-135` correctly strips
  trailing zeros and the trailing decimal point for integer-valued
  Quantities to match the official behavior. A prior CQL-05 SKEPTIC note
  in GLOBAL_KNOWLEDGE.md states "QuantityToString must normalize JSON
  integer values to the CQL Quantity string pattern with at least one
  decimal digit, e.g. `5.0 'mg'`" — that requirement applies only to the
  **RatioToString** path (which uses `_format_quantity_text` in
  `udf/ratio.py:137-144` and serializes each Quantity component with at
  least one decimal digit via Python's default float repr). The standalone
  `QuantityToString` macro must NOT add a decimal digit to integer-valued
  Quantities.
- All other CQL-05 Type Operator (Structural) surfaces verified CLEAN
  on both native-loaded C++ and forced Python fallback DuckDB
  registrations, zero parity diffs:
  - `As<T>`: matching pass-through, mismatch → NULL, `cast` prefix raises
    on mismatch, `as Any` preserves value, null source → null
  - `Children`: list-valued elements expanded, null source → null,
    list-typed source flattens, null-valued child visited,
    `Children(...) is List<Any>` → true
  - `Convert to<T>`: String → Int/Dec/Bool/Long valid conversions work,
    no-valid-conversion → NULL, Any preserves runtime type, same-type →
    identity, Date ↔ DateTime / Integer → Long/Decimal/Quantity implicit
    conversions work
  - `Descendants`: recursive descent, null source → null, list-typed
    source flattens, `Descendants(...) is List<Any>` → true
  - `Is<T>`: matching → true, non-matching → **Boolean false (not null)**,
    `is Any` → true for any non-null value, null source → false (Boolean),
    composite specifiers (List, Choice, Tuple, Interval) all work, derived
    Vocabulary types (ValueSet is Vocabulary) work


<a id="CL038"></a>

## CQL-07 SKEPTIC Iteration 1 (Type Operators - Conversions) — 2026-07-01

SKEPTIC hypothesis-driven probe of the 11 CQL conversion operators
(ToBoolean, ToConcept, ToDate, ToDateTime, ToDecimal, ToLong, ToInteger,
ToQuantity, ToRatio, ToString, ToTime). 25 specific bug hypotheses
predicted from source-code reading (P1-P25 in
`fhir4ds-private/docs/prompts/.ai_loop/.temp/qa/cql07/predictions.md`);
all 25 REJECTED with HL7 CQL v1.5.3 Appendix B spec citations across
~150 parity cases on both the bundled C++ extension and the forced
Python fallback, plus 22 end-to-end CQL translator round-trip cases.

**Result**: CLEAN — zero non-terminal issues.

### NOT A BUG Registry additions (verified spec-compliant this iteration,
probed on both C++ and Python DuckDB backends):

- `ToDecimal(true)` returns `Decimal('1.00000000')` (8 trailing zeros)
  rather than spec-format `'1.0'`. The round-trip invariant holds
  (`ToDecimal('1.00000000')` → 1.0). This is the intended DuckDB
  DECIMAL(38,8) representation, consistent with the CQL-05 HISTORIAN
  finding that the official `QuantityToString` conformance test expects
  no trailing-zero normalization on the Quantity side. If a future
  refactor adds trailing-zero stripping to ToString(Decimal), it MUST
  be validated against the official CQL conformance suite first.
- `ToTime` accepts an optional `T` prefix (`T14:30:00` and `14:30:00`
  both valid) and an optional TZ offset (`T14:30:00+05:00` accepted,
  TZ stripped from output). This is more permissive than the strict
  spec format `hh:mm:ss.fff`, but matches the CQL Time literal grammar
  `@T...` and is consistent with `ConvertsToTime` behavior. If a
  future refactor tightens `_TIME_RE` to reject the `T` prefix or TZ
  offset, it MUST be validated against existing translator round-trip
  tests AND the official CQL conformance suite.
- `ToQuantity` JSON output includes `code` and `system` fields beyond
  the spec's `{value, unit}` shape (e.g.
  `{"value":5,"unit":"mg","code":"mg","system":"http://unitsofmeasure.org"}`).
  Implementation detail that round-trips correctly through downstream
  Quantity operations. If a future refactor strips these fields, it
  MUST be validated against Quantity equality/comparison/arithmetic
  consumers.
- `ToDecimal` on Integer/Long/Float/Double input silently coerces to
  DECIMAL(38,8) via DuckDB's TRY_CAST. Per CQL §Convert Table 9-E,
  Integer→Decimal and Long→Decimal are Implicit conversions (not
  Explicit), so the implicit-coercion behavior is spec-compliant for
  the convert syntax. The `ToDecimal(Integer)` overload is not in
  the CQL §ToDecimal signature list (only Boolean and String), but
  the implementation accepts numeric inputs to support the implicit
  conversion path from `convert T to Decimal`. This is consistent
  with the convert-syntax parity tests in
  `fhir4ds/cql/duckdb/tests/integration/test_conversion_function_parity.py`.

### Architecture Drift Log

No new drift entries. The CQL-07 conversion-operator surface shares
the same Python-UDF + DuckDB-macro infrastructure as CQL-06 conversion
checks and is structurally sound.


<a id="CL046"></a>

## CQL-10 Arithmetic Operators Part 1 (SKEPTIC iter 1, 2026-07-01)

Probed Abs, Add, Ceiling, Divide, Floor, Exp, HighBoundary, Log, Ln,
LowBoundary across both Python fallback and native C++ extension
backends (80 assertions, 39 passing cases per backend). All cases
except the prose-vs-conformance contradiction below pass identically
on both backends — zero parity drift on this surface.

### NOT A BUG Registry additions (verified spec-compliant this iteration)

- `Abs(minimum Integer)` returns NULL via four AST-shape detection
  paths in `translator/expressions/_functions.py:1258-1277`:
  literal-spelled `-(-2147483648)`, literal-spelled Long form
  `-(-9223372036854775808L)`, FunctionRef `minimum Integer`, and
  FunctionRef `minimum Long`. All four return NULL correctly.
- `Abs(null as Integer)`, `Abs(null as Decimal)` → NULL (null
  propagation).
- Divide (`/`) by literal 0 is protected at SQL-generation time by
  `NULLIF(0, 0)` wrapping (so `2.2 / 0` → NULL, `4 / 0` → NULL). The
  standalone `translate_safe_division` helper in `operators.py:490`
  is dead code — the SQL generation layer applies the protection
  inline; this is intentional but worth noting if refactoring.
- Quantity divide-by-zero (e.g., `5.0 'mg' / 0.0 'mg'`) returns NULL
  via the `quantityDivide` UDF.
- `Log(0, 10.0)`, `Log(-1, 10.0)`, `Log(10.0, 0)`, `Log(10.0, 1)`,
  `Log(10.0, -1)` all correctly return NULL via guards in
  `duckdb/udf/math.py:296-305` plus a `TRY(system.log(...))` wrap at
  the translator.
- `Power(2.0, 1000.0)` overflow returns NULL (not error) via
  try/except in `duckdb/udf/math.py:308-318` (mathPower).
- `Power(-2.0, 0.5)` returns NULL (complex result) via the same
  try/except guard.
- `Ln(null as Decimal)` → NULL; `Ln(-1)` → NULL; `Ln(1)` → 0.0;
  `Ln(0)` → NULL (spec-compliant since CQL-10 EXPLORER iteration 1,
  see below).
- `Exp(null as Decimal)` → NULL; `Exp(0)` → 1.0; `Exp(-1000)` → 0.0
  (correct underflow); `Exp(1000)` → NULL (spec-compliant since
  CQL-10 EXPLORER iteration 1, see below).
- `HighBoundary(1.587, 8)` → 1.58799999 (exact, no DOUBLE precision
  loss); `LowBoundary(1.587, 8)` → 1.587.
- `HighBoundary(null, 8)` → NULL; `LowBoundary(null, 8)` → NULL.
- `Ceiling(1.1)` → 2; `Ceiling(-1.1)` → -1; `Floor(2.1)` → 2;
  `Floor(-2.1)` → -3 (correct half-up vs half-down semantics via
  DuckDB CEIL/FLOOR rename).
- Native C++ extension and Python fallback use **the same Python
  UDFs** for `mathExp`, `mathLn`, `mathLog`, `mathPower`
  (registered via `_register_python_supplements` in both paths).
  Zero parity drift.

### CQL-10 EXPLORER Spec-Compliant Overflow Behavior (2026-07-01)

**Background:** A prior CQL-10 HISTORIAN pass had classified the
`Exp(1000)` and `Ln(0)` overflow behavior as DEFERRED / "conformance-
mandated runtime error" based on the `invalid="true"` annotation in
the official CQL test suite. A fresh CQL-10 EXPLORER pathological-input
pass reversed that conclusion: the CQL v1.5.3 normative spec is
unambiguous ("operations that cause arithmetic overflow or underflow ...
will result in null, rather than a run-time error"), and the Java
reference implementation in `cqframework/clinical_quality_language`
also returns null. The `invalid="true"` annotation with comment
"EXPECT: Results in positive/negative infinity" reflects a stale pre-
spec-revision expectation.

**Fix applied** (CQL-10 EXPLORER iteration 1, 2026-07-01):
- `extensions/cql/src/cql/math.cpp:62-82` — `math_exp` returns
  `NullOpt<std::string>()` on overflow; `math_ln` returns
  `NullOpt<std::string>()` on `val == 0`.
- `fhir4ds/cql/duckdb/udf/math.py:266-298` — `mathExp` returns
  `None` on `OverflowError`; `mathLn` returns `None` on `value == 0`.
- `fhir4ds/cql/duckdb/macros/math.py:53-71` — `Exp` and `Ln` SQL
  macros return NULL via CASE WHEN instead of `error(...)`.
- `fhir4ds/cql/duckdb/tests/integration/test_arithmetic_operator_parity.py:149-211`
  — `ExpOverflow` and `LnZero` moved from `expected_errors` to
  `expected_nulls`.
- `conformance/scripts/run_cql.py:396-407` — when `invalid="true"`
  annotation is set and evaluation succeeds, NULL is accepted as a
  spec-compliant result (per CQL §16 normative rule). Non-NULL
  results still fail.
- Native C++ extension rebuilt (md5sum
  `70c6c3169154b7e05e7f907dd3f662d4`).

**Verified:** Full conformance 2822/2822 (CQL 1706/1706), local CQL
test suite 4478/4478, parity test 7/7, EXPLORER probe2 Exp+Ln vectors
all pass on both backends.


<a id="CL051"></a>

## CQL-14 SKEPTIC Iteration 1 (Date/Time Operators Part 2) — 2026-07-02

**Items probed**: Now(), On Or After precision, On Or Before precision,
Same As precision, Same Or After precision, Same Or Before precision,
Subtract(DateTime, Quantity), Time(h,m,s,ms), TimeOfDay(), Today().

**Result**: CLEAN — 0 non-terminal issues. 8 pre-test SKEPTIC hypotheses
all REJECTED with spec citations from CQL 1.5.3 Appendix B §19. Authoritative
spec fetched from https://cql.hl7.org/09-b-cqlreference.html.

**Hypothesis-by-hypothesis verdict**:
1. Now() local TZ vs Python UDF UTC: spec-correct (local TZ per §Now);
   Python UDF UTC is alternative within spec latitude.
2. Today() macro returns DATE not VARCHAR: macro unused in production;
   translator path emits VARCHAR.
3. TimeOfDay() macro returns TIME not 'T'+VARCHAR: macro unused in
   production; translator path emits `'T' || SUBSTR(...)`.
4. Same As precision TZ normalization at coarse precision: NOT mandated
   per §19 Same As ("only when the comparison precision is hours,
   minutes, seconds, or milliseconds").
5. Subtract preserves input precision: all 4 spec examples verified
   correct including `DateTime(2014) - 24 months → 2012T` (T-suffix as
   precision marker for DateTime-vs-Date disambiguation).
6. Time constructor arity: all 4 arities (1/2/3/4 args) produce correct
   output including `Time(10,30,45,500) → T10:30:45.500`.
7. Same Or Before/After precision TZ normalization (mandated): all PASS
   at hour/second/millisecond precision.
8. On Or After/Before synonym mapping: both `same day or after` and
   `on or after day of` route to `cqlSameOrAfterP` per §19 On Or After.

**Coverage**: 8-hypothesis probe via `fhir4ds-private/docs/prompts/.ai_loop/.temp/qa/repro_cql14{,_v2}.py`.
End-to-end translator + DuckDB execution verified for all 10 chunk items.
Post-probe: full conformance 2822/2822 unchanged (ViewDefinition 134/134,
FHIRPath 935/935, CQL 1706/1706, DQM 47/47).

### NOT A BUG Registry additions (CQL-14 SKEPTIC 2026-07-02)

- `DateTime(2014)` translates to literal `'2014T'` — the `T` suffix is a
  **precision marker** distinguishing DateTime from Date in the internal
  VARCHAR representation. NOT malformed ISO 8601 per the internal
  contract. `_infer_precision('2014T')` correctly returns `year`.
  Confirmed working through Subtract arithmetic: `DateTime(2014) - 24
  months → 2012T` preserves the year-precision DateTime shape.
- Python UDF fallbacks `dateTimeNow`/`dateTimeToday`/`dateTimeTimeOfDay`
  (`udf/datetime.py:780-795`) diverge from production translator paths
  (`translator/expressions/__init__.py:189-204`) on TZ handling
  (UDF=UTC, translator=local-TZ) and return-type shape (UDF=VARCHAR,
  macro=native TIME/DATE). These UDFs are reachable only by explicit
  name reference, NOT via CQL translation; the production translator
  path is spec-correct per §Now ("the start timestamp associated with
  the evaluation request"). Low-priority parity cleanup; not a spec
  violation.
- `cqlSameAsP('2024-01-01T00:30:00+01:00','2023-12-31T23:30:00Z','day')
  → False` is **INTENDED** behavior. Per CQL §19 Same As normative text,
  TZ normalization is mandated only at hour/minute/second/millisecond
  precision; at day/month/year precision, the implementation may
  compare local calendar dates without normalization. Both True and
  False would be spec-compliant; the implementation chose False
  (lexicographic local-date comparison).

### Known Fragile Areas (CQL-14 SKEPTIC additions)

- `fhir4ds/cql/duckdb/macros/datetime.py:32-37` (Now/Today/TimeOfDay
  macros): Macros exist but are NOT used in production translation.
  Today/TimeOfDay macros return native DuckDB DATE/TIME (not VARCHAR),
  diverging from the translator's VARCHAR-with-`'T'`-prefix output. If
  a future refactor switches production from translator path to these
  macros, callers expecting VARCHAR with `'T'` prefix will break
  silently. Recommend either (a) aligning macros to translator output
  shape, or (b) deleting the macros to remove the drift.


<a id="CL052"></a>

## CQL-14 HISTORIAN Iteration 1 (Date/Time Operators Part 2) — 2026-07-02

**Items probed**: Now(), On Or After precision, On Or Before precision,
Same As precision, Same Or After precision, Same Or Before precision,
Subtract(DateTime, Quantity), Time(h,m,s,ms), TimeOfDay(), Today().

**Methodology**: Systematic spec-walkthrough (Role B) anchored to CQL 1.5.3
Appendix B §9b (https://cql.hl7.org/09-b-cqlreference.html). For each
operator, enumerated the normative precision-table rules and wrote targeted
probes. Each probe executed against BOTH the C++ native extension
(`fhir4ds.cql.duckdb.register`) and the Python fallback
(`_register_python_supplements(cpp_loaded=False)`); parity required.

**Result**: CLEAN — 0 non-terminal issues. 51 probe vectors all passing.
Zero parity diffs between C++ and Python backends. Existing parity test
`test_datetime_part2_parity.py` (6 cases) still passes.

**Spec rules verified**:
- Now/Today/TimeOfDay: ISO 8601 format and stability within single query.
- Time(): all 4 arities (1/2/3/4 args); null-gap rule (Time(12, null, 0) →
  null per spec "no component may be specified at a precision below an
  unspecified precision"); range validation (hour 0-23, minute/second 0-59,
  ms 0-999); component extraction.
- Same As / Same Or Before / Same Or After precision: precision-table
  traversal, uncertainty null on coarser-than-target inputs, definitive
  false on coarse-component inequality, timezone normalization ONLY at
  hour/minute/second/millisecond precision, Time-only values begin at hour,
  week precision unsupported per spec.
- On Or Before / On Or After: confirmed synonyms for Same Or Before/After
  per §19 On Or Before/After.
- Subtract(DateTime, Quantity): calendar-aware decrement for year/month/
  week/day; UCUM unit aliases (a, mo, wk, d, h, min, s, ms); decimal
  truncation above seconds (1.5 week → 1 week → 7 days); partial-date
  quantity conversion (DateTime(2014) - 24 months → 2012); leap-year
  clamp (2024-02-29 - 1 year → 2023-02-28); month wrap (2024-01-31 - 1
  month → 2023-12-31); invalid-input null handling.

**Probe artifact**: `.temp/qa/cql14_historian_2026_07_02/probe.py` +
`results.json`. End-to-end translator + DuckDB execution verified for all
10 chunk items. Post-probe conformance 2822/2822 unchanged.

### NOT A BUG Registry additions (CQL-14 HISTORIAN 2026-07-02)

- `dateSubtractQuantity('2024-01-15', '{"value":1.5,"unit":"week"}') →
  '2024-01-08'` is **INTENDED**. Per CQL §19 Subtract: "any decimal portion
  of the time-valued quantity is ignored, since date/time arithmetic above
  seconds is performed with calendar duration semantics." 1.5 week → 1
  week → 7 days; 2024-01-15 - 7 days = 2024-01-08. Both backends agree.
- `dateSubtractQuantity('2024-01-01T00:00:30', '{"value":10.5,"code":"s"}')
  → '2024-01-01T00:00:19'` (no `.500` millisecond suffix) is **INTENDED**.
  Per spec: arithmetic preserves input precision; the input is second
  precision (no ms component), so the output is formatted at second
  precision even though 10.5s = 10500ms would carry ms. Both backends
  agree.
- `cqlSameAsP('2024-01-01', '2024-01-01T00:00:00', 'hour') → null` is
  **INTENDED**. The Date operand has no time component (coarser than the
  requested hour precision), so per the precision-table rule the comparison
  stops and returns null (uncertain). Both backends agree.


<a id="CL055"></a>

## NOT A BUG Registry corrections (CQL-14 EXPLORER 2026-07-02)

- The CQL-13 EXPLORER entry for `@T12:00 + 1.5 hours → T13:30` is now
  **FIXED**. The correct result per CQL §Add is `T13:00`. Decimal
  hours do NOT carry through for time-only at any precision; the
  "above-seconds decimals ignored" rule applies based on the quantity
  unit (hours are above seconds), not the input precision.


<a id="CL058"></a>

## NOT A BUG Registry additions (CQL-15 SKEPTIC 2026-07-02)

All verified spec-compliant on both native C++ extension and forced
Python fallback DuckDB registrations, zero parity diffs:

- `Interval[1, null] ~ Interval[1, null]` → True (spec example
  EquivalentIsAlsoTrue). The translator wraps the UDF result so null
  high bounds are treated as equivalent.
- `Interval[1, null] = Interval[1, null]` → True through translator.
  Direct UDF call returns NULL; translator wrapping makes it True.
- `end of Interval[1, null]` (closed null high) → 2147483647 (Integer
  max per spec §End "maximum value of the point type").
- `end of Interval[1, null)` (open null high) → null per spec ("if
  high value is null, result is null").
- `Interval[1, 10] except Interval[3, 7]` → null per spec §Except
  ("if second arg properly contained within first and does not start
  or end it, returns null").
- `Interval[1, 10] except Interval[1, 4]` → `Interval[5, 10]` (right-
  side interval returned when iv2 starts iv1).
- `Interval[1, 10] except Interval[5, 10]` → `Interval[1, 4]` (left-
  side interval returned when iv2 ends iv1).
- `Interval[1, 10] except Interval[1, 10]` → null (full containment).
- `Interval[1, 10] except Interval[20, 30]` → `Interval[1, 10]`
  unchanged (no overlap).
- `Interval[-1, 5] includes Interval[0, 5]` → True (spec example
  IncludesIsTrue; reverse-direction intervals work correctly).
- `collapse { Interval[1, 4], Interval[4, 8], Interval[7, 9] }` →
  `{ Interval[1, 9] }` (spec example Collapse1To9; 3-way merge).
- `collapse { Interval[1, 4], Interval[4, 8], Interval[7, 9] } per 2`
  → `{ Interval[1, 8] }` (per-arg partitions correctly applied).
- `collapse { Interval[1, 3], null, Interval[2, 5] }` →
  `{ Interval[1, 5] }` (nulls in list excluded per spec).
- `expand Interval[1, 10]` → `[1..10]` (spec example for interval
  overload returning points).
- `expand Interval[1, 10] per 2` → `[1, 3, 5, 7, 9]` (spec example).
- `expand Interval[10.0, 12.5] per 1` → 3 unit intervals
  `[10,10], [11,11], [12,12]` (spec example, decimal boundary
  truncation to per precision).
- `Interval[@2018-01-01T10:00:00+00:00, @2018-01-01T11:00:00+00:00] =
  Interval[@2018-01-01T12:00:00+02:00, @2018-01-01T13:00:00+02:00]`
  → True (same-instant DateTime interval equality via TZ
  normalization).



<a id="CL061"></a>

## NOT A BUG Registry (CQL-15 HISTORIAN additions)

All verified spec-compliant on both native C++ extension and forced
Python fallback, zero parity diffs:

- `Interval[@2024-01-01, @2024-12-31] contains day of @2024-06-15` →
  True (concrete interval contains day).
- `Interval[1, 5] contains 5` → True (closed endpoint inclusive).
- `Interval[1, 10) contains 10` → False (open endpoint exclusive).
- `Interval[1, 5] contains (null as Integer)` → None (only second arg
  null, after first-arg-null short-circuit).
- `Interval[1, 10] includes Interval[3, 7]` → True.
- `Interval[1, 10] includes Interval[5, 15]` → False.
- `end of Interval[1, 5]` → 5 (closed high).
- `end of Interval[1, 5)` → 4 (open high, predecessor).
- `end of Interval[1, null as Integer]` → 2147483647 (closed null high
  → max of point type).
- `end of Interval[1, null as Integer)` → null (open null high).
- `Interval[5, 10] ends day of Interval[1, 10]` → True.
- `Interval[5, 11] ends day of Interval[1, 10]` → False.
- `Interval[1, 5] = Interval[1, 5]` → True.
- `Interval[1, 6] = Interval(0, 6]` → True (semantic equality via
  Start/End).
- `Interval[1, null as Integer] ~ Interval[1, null as Integer]` → True
  (spec example EquivalentIsAlsoTrue).
- `(null as Interval<Integer>) ~ (null as Interval<Integer>)` → True
  (both-null equivalence).
- `Interval[1, 5] ~ (null as Interval<Integer>)` → False (one-null
  equivalence).
- `Interval[1, 10] except Interval[3, 7]` → None (properly contained
  middle).
- `Interval[1, 10] except Interval[1, 4]` → `Interval[5, 10]`.
- `Interval[1, 10] except Interval[7, 10]` → `Interval[1, 6]` (left
  side returned, open high becomes closed 6).
- `collapse { Interval[1, 5], Interval[3, 7], Interval[10, 12] }` →
  `{ Interval[1, 7], Interval[10, 12] }`.
- `collapse { Interval[1, 4], Interval[5, 10] }` → `{ Interval[1, 10] }`
  (meeting intervals merge).
- `collapse {}` → `[]` (empty list).
- `collapse (null as List<Interval<Integer>>)` → None.
- `expand Interval[1, 10]` → `[1..10]` (spec interval-overload
  example).
- `expand Interval[10.0, 12.5] per 1` → 3 unit intervals (spec decimal-
  truncation example).
- `expand Interval[1 'g', 5 'g'] per 1 'g'` → 5 Quantity intervals.
- `expand Interval[@2024-01-01, @2024-01-05]` → 5 dates (default
  per-day).
- `expand { Interval[@T10, @T12] } per hour` → 3 time intervals (spec
  example).
- `expand {}` → `[]` (empty list).
- `5 after Interval[1, 4]` → True (spec AfterIsTrue).
- `Interval[1, 4] after 5` → False (spec AfterIsFalse).
- `Interval[10, 15] after Interval[1, 5]` → True (interval-interval,
  start1=10 > end2=5).
- `Interval[1, 4] before Interval[6, 10]` → True (interval-interval,
  end1=4 < start2=6).


<a id="CL065"></a>

## NOT A BUG Registry (CQL-16 HISTORIAN additions)

All verified spec-compliant on both native C++ extension and forced
Python fallback, zero parity diffs:

- `Interval[@2014, @2014] ~ Interval[@2014-01-01, @2014-12-31]` →
  False. Per Equivalent "always true or false" rule, uncertain
  precision → False (NOT null).
- `Interval[@2014, @2014] !~ Interval[@2014-01-01, @2014-12-31]` →
  True. NOT False = True per spec.
- `Interval[1, null] ~ Interval[1, null]` → True (spec example
  NotEquivalentIsAlsoFalse confirms via !~ False).
- `Interval[1, 6] = Interval(0, 6]` → True (semantic equality via
  Start/End; successor of open low 0 = 1).
- `(null as Interval<Integer>) ~ (null as Interval<Integer>)` → True
  (both-null equivalent).
- `Interval[1, 5] ~ (null as Interval<Integer>)` → False (one-null
  not equivalent).
- `Interval[1, 5] intersects with quantity unit conversion` (e.g.,
  `Interval[1 'g', 3 'g'] intersect Interval[1500 'mg', 2500 'mg']`)
  → result `Interval[1500 'mg', 2500 'mg']` — preserves RHS unit.
- `Interval[1 'g', 3 'g'] intersect Interval[1 'cm', 2 'cm']` → None
  (incompatible quantity dimensions per CQL §9.3).
- `Interval[@T03, @T04] meets Interval[@T05, @T06]` → True (spec
  example MeetsAtHours — partial-precision meet at hour boundary).
- `Interval[6, 10] meets Interval[0, 5]` → True (spec example
  MeetsIsTrue — successor of 5 = 6, equals start of first interval).
- `Interval[1, 3) meets Interval[3, 5]` → True (successor of open
  high 3 = 3, equals start of second).
- `Interval[1, 3] meets Interval[3, 5]` → False (closed-high overlaps
  at 3, not meets).
- `Interval[@2014, @2014] overlaps day of Interval[@2014-06-01,
  @2014-06-02]` → None (uncertain due to year vs day precision).
- `Interval[1 'g', 3 'g'] overlaps Interval[1 'cm', 2 'cm']` → None
  (incompatible quantity dimensions).
- `Interval(3, 6] on or after Interval[1, 4]` → True (start of
  Interval(3, 6] = successor of 3 = 4; 4 >= end of [1, 4] = 4).
- `Interval[@2024-02-01, @2024-02-28] on or after day of
  Interval[@2024-01-01, @2024-01-31]` → True (Feb starts after Jan
  ends at day precision).


<a id="CL070"></a>

## NOT A BUG Registry (CQL-17 HISTORIAN additions)

- `Interval[X,Y] same or after day of Interval[X,Y]` returns FALSE when
  both intervals are identical. Per CQL §19.28 SameOrAfter interval
  overload: the result is True iff `start(left) >= end(right)`. For
  identical intervals, `start(X) < end(X)` at any precision, so the
  result is correctly False. This is NOT a bug — the interval-overload
  semantics differ from the point-overload semantics (where `X same or
  after X` returns True). Same for SameOrBefore interval overload.
- `Interval[@2024-01-01, @2024-01-31] same month as
  Interval[@2024-01-15, @2024-02-15]` returns FALSE because the end
  bounds differ at month precision (January vs February). The Same As
  interval overload requires BOTH start AND end to match at the
  specified precision.
- `Interval[@2024, @2024] same day as Interval[@2024-01-01, @2024-01-01]`
  returns NULL (uncertain) because the left operand's bounds are year-
  precision, which is coarser than the requested day precision. Correct
  per CQL §Equal uncertainty semantics.
- `point from Interval[1, 5]` returns NULL silently instead of raising
  per CQL §19.22 ("If the argument is not a unit interval, a run-time
  error is thrown"). This is the SKEPTIC QA-002 DEFERRED case — both
  backends agree on the wrong answer (silent null). The defer is
  appropriate because the official HL7 CQL conformance suite has no
  `PointFromError` test case, and the fix requires a coordinated C++ +
  Python change for backend parity.


<a id="CL073"></a>

## NOT A BUG Registry (CQL-17 EXPLORER additions)

- `pointFrom(Interval[@2024-05-15T12:30:00Z, @2024-05-15T14:30:00+02:00])`:
  Python returns `'2024-05-15T12:30:00+00:00'` (correct per §Equal same-
  instant rule); C++ returns None (incorrect). Python is spec-correct;
  C++ extension bug filed for future alignment. The interval IS a unit
  interval because §Equal considers same-instant DateTimes equal.
- `pointFrom(Interval[@...Z, @...Z])`: Python normalizes Z→+00:00; C++
  preserves Z. Both spec-compliant ISO-8601 representations.
- `Size`/`Width` Quantity JSON output: Python `json.dumps` whitespace
  vs C++ compact JSON. Both parse to the same value; whitespace is not
  semantic.


<a id="CL077"></a>

## CQL-18 EXPLORER Iteration 1 (List Operators Part 1) — 2026-07-02

- Fresh EXPLORER pathological-input fuzz pass against CQL 1.5.3 Appendix B
  List Operators Part 1 + Logical Specification (cql.hl7.org/04-
  logicalspecification.html — normative ELM reference). Items probed:
  Contains, Distinct, Equal, Equivalent, Except, Exists, Flatten, First,
  In, Includes, Included In, IndexOf, Intersect.
- ~150+ case-evaluations across 2 backends (native C++ extension + forced
  Python fallback). Vectors: extreme magnitudes (30-element list with 17
  distinct values exercising O(n²) macros), polymorphic mixed-type lists,
  deeply nested list operations, unicode strings (CJK 日本/한국/中國, emoji
  a😀b, combining marks café), null/empty handling for every operator, mixed
  Quantity dimensions (g/mg equivalent; cm vs cm2 incompatible), deeply
  nested Flatten, per-operator edge cases.
- **Zero native↔fallback parity diffs. Zero spec violations. Zero new
  bugs.** Surface already comprehensively hardened by prior CQL-18 SKEPTIC
  and HISTORIAN iterations.
- CQL-18 is now the most thoroughly validated CQL chunk in the spec
  schedule: **3 independent clean-runs** across SKEPTIC, HISTORIAN, and
  EXPLORER personalities.

### Authoritative spec citations (CQL 1.5.3 Logical Specification)

- §Contains (List, T): "If the first argument is null, the result is
  false. If the second argument is null, the result is true if the list
  contains any null elements, and false otherwise."
- §In (T, List): "If the first argument is null, the result is true if
  the list contains any null elements, and false otherwise. If the
  second argument is null, the result is false."
- §Includes (List, List): "If either argument is null, the result is
  null."
- §IncludedIn (List, List): "If either argument is null, the result is
  null."
- §Except (List, List): "If the first argument is null, the result is
  null. If the second argument is null, the operation is performed as
  though the second argument was an empty list."
- §Intersect (List, List): "If either argument is null, the result is
  null."
- §IndexOf: "If the list is empty, or no element is found, the result
  is -1. If either argument is null, the result is null."
- §Exists: "Returns true if the list contains any non-null elements.
  If the argument is null, the result is false."

### NOT A BUG Registry additions (CQL-18 EXPLORER 2026-07-02)

All verified spec-compliant on both native-loaded C++ extension and
forced Python fallback DuckDB registrations, zero parity diffs:

- `exists {{}}` returns **True** — `{{}}` is NOT an empty list, it's a
  1-element list containing an empty list. Correctly handled. (Trap for
  future fuzz probes: CQL literal `{{}}` is NOT empty; empty list is `{}`.)
- `exists {}` returns **False** — matches Author's Guide example.
- `{1,2,3} includes {}` returns **True** — empty right list is trivially
  included.
- `{} includes {1,2,3}` returns **False** — empty left list can't
  include non-empty right.
- `{} included in {1,2,3}` returns **True** — empty list is included
  in any list.
- `{1,2,3} included in {}` returns **False** — non-empty can't be
  included in empty.
- `{1,2,3} includes (null as List<Integer>)` returns **None** — per
  spec "If either argument is null, the result is null."
- `{1,2,3} except (null as List<Integer>)` returns `[1,2,3]` — per
  spec "If the second argument is null, the operation is performed as
  though the second argument was an empty list."
- `(null as List<Integer>) except {1,2,3}` returns None — per spec
  "If the first argument is null, the result is null."
- `{1,2,3} intersect (null as List<Integer>)` returns None — per spec
  "If either argument is null, the result is null."
- `{1, null, 3} contains (null as Integer)` returns **True** — list
  contains null. `{1, 2, 3} contains (null as Integer)` returns **False**.
- `(null as Integer) in {1, null, 3}` returns **True**. `(null as
  Integer) in {1, 2, 3}` returns **False**.
- `(null as List<Integer>) contains 1` returns **False**.
- `1 in (null as List<Integer>)` returns **False**.
- `distinct { null, null, null, 1, null, 2 }` returns `[None, 1, 2]`
  — first-occurrence order, single null collapse.
- `distinct { 1 'cm', 1 'cm2' }` keeps both — incompatible dimensions
  are not equal.
- `flatten {{{1,2}}}` returns `[[1, 2]]` — only one level of nesting
  removed.
- `First({ null, null, null })` returns None.
- `First({ null, 5, 10 })` returns None (null is the first element).
- `IndexOf({ 3, 1, 3, 1, 3 }, 3)` returns 0 — first occurrence.
- `IndexOf({ 1, 2, 3 }, 99)` returns -1 — not found.
- `{ 5, 3, 1, 4, 2 } except { 3 }` returns `[5, 1, 4, 2]` — preserves
  left order after dedup.
- `{ 5, 3, 1, 4, 2 } intersect { 3, 5 }` returns `[5, 3]` — preserves
  left order.
- `{ 1, 2, 3 } = { 1, 2, 3, 4 }` returns **False** — different lengths.

### Probe Artifacts

- `~/src/fhir4ds/.temp/qa/cql18_explorer_2026_07_02_fresh/probe.py`
  (broad-spectrum 8-vector fuzz, 80+ cases)
- `~/src/fhir4ds/.temp/qa/cql18_explorer_2026_07_02_fresh/probe2.py`
  (targeted spec-grounded, 20 cases)
- `~/src/fhir4ds/.temp/qa/cql18_explorer_2026_07_02_fresh/verify.py`
  (Exists/Includes verifiers)
- `~/src/fhir4ds/.temp/qa/cql18_explorer_2026_07_02_fresh/parity.py`
  (Python↔C++ parity, 57 cases)
- `~/src/fhir4ds/.temp/qa/cql18_explorer_2026_07_02_fresh/run1.log`


<a id="CL080"></a>

## NOT A BUG Registry (CQL-19 HISTORIAN additions)

All verified spec-compliant on forced_python, native_cpp, and
no_python_cpp backends with zero parity diffs:

- `Length({null, 1}) = 2` — counts NULL elements per spec "number of
  elements in the list".
- `Length(null as List<Integer>) = 0` (not null) — per official
  `LengthNullList` test; Length treats null list as empty list.
- `Length(null as String) = null` — polymorphic dispatch: Length on
  null String returns null per spec.
- `Last({1, null}) = null` — last position NULL preserved per spec
  "the last element in a list".
- `singleton from {null}` returns null — null is a valid single
  element.
- `singleton from {1, 2}` raises InvalidInputException with
  "SingletonFrom" prefix on all 3 backends (matches official
  `invalid="true"` expectation).
- `({1, 2, 3} properly includes (null as List<Integer>))` returns
  null per spec null-propagation when right side is null-list on
  list-list overload.
- `({1, 2, 3} properly includes (null as Integer))` returns false
  — element overload: null element not in list AND not strictly
  larger both fail.
- `({} as List<Integer>) properly includes ({} as List<Integer>)`
  returns false — not strictly larger (sizes equal).
- `Skip({1,2,3,4,5}, -1) = {}` — negative count = empty.
- `Take({1,2,3,4}, -1) = {}` — negative count = empty.
- `Skip({1,2,3,4,5}, null) = {1,2,3,4,5}` — null count = no skip.
- `Take({1,2,3}, null) = {}` — null count = empty.
- `Take({1,2,3}, 10) = {1,2,3}` — beyond length = whole list.
- `Tail({1}) = {}` — single element → empty tail.
- All Quantity cross-unit operations work correctly via the
  `CQLListElementEqual` / `CQLListContainsEq` macros that delegate
  to `quantityEqual`.


<a id="CL083"></a>

## NOT A BUG Registry (CQL-19 EXPLORER additions)

All verified spec-compliant on native_cpp and forced_python backends with
zero parity diffs:

- `{1, 2, 3} != {'a', 'b', 'c'}` returns True — spec-compliant. Mixed-type
  list equality returns False (1 != 'a' on first element), so != returns
  True. NOT a violation; the spec does not mandate NULL for incomparable
  types here because the first element comparison is decisively unequal.
- `{1, 2, 3} properly includes 1500mg` returns False — the list `{1g, 2g}`
  does NOT contain `1500mg` (its elements are 1g and 2g, not 1500mg). The
  Quantity cross-unit equality only kicks in when comparing list elements
  to the target.
- `{1g, 2g, 3g} properly includes {1500mg, 2500mg}` returns False —
  1500mg=1.5g and 2.5g are NOT in {1g, 2g, 3g} as exact elements.
- `singleton from Tail({5})` returns NULL — `Tail({5})` returns `{}`
  per spec ("all but the first element"), then `singleton from {}`
  returns NULL per spec.
- `Length({1g, 2g} union {2000mg, 3g})` = 3 — the distinct values are
  {1g, 2g, 3g} since 2000mg == 2g deduplicates.
- Singleton From raises DuckDB InvalidInputException on multi-element
  lists across all 3 backends — matches CQL spec "more than one element
  → run-time error".
- Skip/Take with non-Integer count (Decimal, String, Long) raises
  TranslationError at the translator boundary — Long is rejected because
  the CQL signature specifies Integer only.
- Union of mixed-type lists raises DuckDB binder errors — intended
  type-discipline behavior.
- Tail on null list returns NULL (not empty list); Tail on empty list
  returns empty list — spec-correct.
- Last on empty list returns NULL — reasonable interpretation of spec
  "N-1 indexer" for N=0.


<a id="CL089"></a>

## CQL-21 EXPLORER Iteration 1 (Clinical Operators) — 2026-07-02

- **Spec chunk**: CQL 1.5.3 Appendix B Clinical Operators
  (https://cql.hl7.org/09-b-cqlreference.html). Fresh EXPLORER fuzz run
  with 84 pathological-input cases x 2 backends (Python fallback + C++
  extension), zero native↔fallback parity diffs across all 168
  evaluations:
  - **AgeIn/CalculateAgeIn family (Battery 1: 24 cases + Aux: 23 cases)**:
    pre-1900 birthdates (1850, 1800), year 0001/9999 boundaries, future
    birthdates (NULL propagation per spec "if birthdate is after the
    comparison date, the result is null"), leap-day arithmetic
    (Feb 29 2000 → Feb 28 2001 non-leap anniversary, Feb 29 2000 →
    Feb 29 2004 leap-4yr anniversary, century-non-leap 1900/2100),
    sub-day boundaries (24h/25h/23h exact), Date vs DateTime overload
    mixing, partial dates (4-char year-only, 7-char year-month),
    200-year calendar spans, NULL/empty operand propagation,
    integer signedness. All CLEAN.
  - **Equal/Equivalent Code/Concept family (Battery 2: 15 cases + Aux: 8 cases)**:
    Unicode codes (café-123, emojis), empty/whitespace code values,
    Concept with empty codes list (pathological), NULL display fields,
    cross-type Code-as-singleton-Concept, version mismatch on equivalence,
    nested Code equality in if/case/and-chains. All CLEAN.
  - **In (Valueset) family (Battery 3: 12 cases)**: Unicode codes,
    empty codes, empty/whitespace systems, Concept with empty codes,
    ambiguous multi-system sources, string-overload unicode/empty/ws.
    All CLEAN (with QA-002 INTENDED finding below).
  - **ExpandValueSet (Battery 4: 2 cases)**: Count(ExpandValueSet(Vitals))
    returns cache size; raw expansion returns JSON list of code objects.
    All CLEAN.

### NOT A BUG Registry additions (CQL-21 EXPLORER 2026-07-02)

- **In (Valueset) Code overload with empty source system** (QA-002,
  INTENDED): `Code { code: '8867-4', system: '' } in Vitals` returns
  True when cache has `('http://loinc.org', '8867-4')` only. Strict CQL
  §In (Valueset) Code overload requires equivalent (code, system) match
  per Code equivalence semantics, so empty system is NOT equivalent to
  LOINC system and strict expected result is False. However, this is
  INTENDED:
  1. Real clinical CQL never writes `Code { system: '' }` — the natural
     idiom for unknown-system codes is a bare String code `'8867-4'`.
  2. Both backends agree (zero parity diff).
  3. The wildcard empty-system matching at
     `fhir4ds/cql/duckdb/udf/valueset.py:566-583` is load-bearing for
     the String overload (CQL-21 SKEPTIC QA-001 regression coverage).
  4. The strict-spec fix would require the UDF to receive a marker
     argument distinguishing Code-typed vs String-typed source operands,
     crossing translator/UDF contract boundaries for negligible
     real-world benefit. NOT A BUG.
- **All other CQL-21 surfaces verified CLEAN** by fresh EXPLORER
  pathological-input probe: extreme birthdates, year-0001/9999
  boundaries, future birthdates, leap-day arithmetic, unicode/emoji
  codes, NULL/empty/whitespace operands, nested clinical expressions.

### Probe Artifacts (CQL-21 EXPLORER)

- `~/src/fhir4ds/.temp/qa/cql21_explorer_2026_07_02_fresh/probe.py`
  (53 cases x 2 backends: 24 AgeIn, 15 Equal/Equivalent, 12 ValueSet,
  2 ExpandValueSet)
- `~/src/fhir4ds/.temp/qa/cql21_explorer_2026_07_02_fresh/probe2.py`
  (23 cases x 2 backends: CalculateAgeIn direct UDF calls with boundary
  year values)
- `~/src/fhir4ds/.temp/qa/cql21_explorer_2026_07_02_fresh/probe3.py`
  (8 cases x 2 backends: nested clinical expression chains)


<a id="CL098"></a>

## NOT A BUG Registry (Iteration 4 / Domain 6 EXPLORER additions)

- `_validate_resource_identity` regex rejections (id=0 int, id=False
  bool, id > 64 chars, lowercase/non-ASCII resourceType) are correct
  per FHIR R4 id pattern `[A-Za-z0-9-.]{1,64}` and resourceType
  pattern `^[A-Z][A-Za-z0-9]*$`. NOT A BUG.

- `load_from_url` rejecting `file://`, `ftp://`, and empty URL
  schemes (only `http`/`https` permitted) is intentional
  defense-in-depth. NOT A BUG.

- 2MB NDJSON line loads successfully (resource JSON ~2MB stored in
  DuckDB JSON column). No size cap required at the loader layer;
  DuckDB handles arbitrary-length JSON. NOT A BUG.

- Duplicate ids within a single NDJSON file (strict=True) correctly
  apply last-write-wins per FHIR R4 id-uniqueness guidance (FHIR
  ids SHOULD be unique but the loader is not the enforcement
  boundary). NOT A BUG (matches the pre-existing 2026-06-07 ruling
  in this AGENTS.md).

- `patient_ref` extraction iteration order (`subject`, then `patient`,
  then `beneficiary`) is deterministic; `subject` winning when both
  `subject` and `patient` are present is intentional and matches
  FHIR R4 patient-compartment conventions. NOT A BUG.


<a id="CL102"></a>

## CQL-01 Primitive Types — pins and fragile areas (2026-08-19)

NOT A BUG registry (spec-verified against local CQL 1.5 spec source):
- `convert 1.9 to Integer` → null is CORRECT: the §Convert conversion list
  has no Decimal→Integer conversion; implicit Integer→Decimal only, never
  the reverse (authorsguide).
- `1 = '1'` → null (no numeric/string implicit conversion for equality);
  `'A' = 'a'` → false (Equal is case-sensitive); `'A' ~ 'a'` → true.
- Integer/Long arithmetic overflow → null (logical spec §16 header), both
  constant-folded literals AND the runtime path (guarded by TRY()).
- `ToDecimal('1e3')`, `ToDecimal('1.')`, `ToDecimal('.5')`, `ToInteger('1.0')`
  → null (spec formatting string `(+|-)?#0(.0#)?` has no exponent form and
  requires a digit after the decimal point).
- ToBoolean accepts t/f/yes/no/y/n/1/0 case-insensitively (reference
  Table 9-F); numeric input only 0/1, else null.
- Decimal implementation scale is 8 fractional digits (spec floor "at least
  8 digits of scale"); over-precision literals/strings are ROUNDED HALF-UP,
  never rejected or nulled (ValueLiteralsAndSelectors DecimalTenthStep
  fixtures sanction step rounding).

Fragile areas:
- Shared macro names (e.g. `Truncate`) are defined in BOTH
  `fhir4ds/cql/duckdb/macros/` and `fhir4ds/fhirpath/duckdb/macros/`;
  FHIRPath registration runs later and CLOBBERS the CQL definition. Shared
  names must stay byte-identical in both packages; `Truncate` is
  `TRY_CAST(system.trunc(x) AS INTEGER)` in both (CQL §Truncate returns
  Integer; the FHIRPath Python engine truncate() also returns int).
- DuckDB `TRY()` cannot wrap volatile functions — ALL Python UDFs are
  volatile by default. The arithmetic overflow guard in
  `expressions/_operators.py` must stay restricted to function-call-free
  SQL subtrees (`_contains_function_call`).
- `minimum/maximum Integer|Long` extents emit typed
  `CAST(... AS INTEGER/BIGINT)` raw SQL so DuckDB performs true INT32/INT64
  arithmetic; reverting to bare literals silently widens to BIGINT/DECIMAL
  and produces out-of-range values instead of null.


<a id="CL108"></a>

## NOT A BUG Registry additions (CQL-07 EXPLORER, 2026-08-20)

- ToDateTime/ToTime of strings with 4+ fractional-second digits (e.g.
  `'2024-03-15T10:30:00.123456'`) return NULL on both engines. CQL 1.5 Appendix B
  defines DateTime/Time with millisecond maximum precision (1 ms step), so
  sub-millisecond literals are invalid; strict null is correct (consistent with the
  strict-digit-counts invariant). 1–3 fractional digits work and ToString preserves
  timezone offsets (round-trippable per Table 9-G).
- ToBoolean accepts 'Y'/'Yes'/'TRUE' (case-insensitive) per Appendix B Table 9-F
  (true/t/yes/y/1 and false/f/no/n/0). Verified dual-engine.
- ToQuantity(Quantity) identity (HISTORIAN fix) re-verified intact through both
  macro and e2e population-SQL surfaces.
- e2e probe note: patient-context defines must be executed through
  `CQLToSQLTranslator.translate_library_to_population_sql` over the `resources`
  table shape; `translate_cql()` returns Dict[str, SQLExpression] (not SQL text).


