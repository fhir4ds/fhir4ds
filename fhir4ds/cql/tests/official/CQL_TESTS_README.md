# Official CQL Test Suite

This directory contains the official CQL (Clinical Quality Language) test suite cloned from [cqframework/cql-tests](https://github.com/cqframework/cql-tests).

## Provenance / Pin

- **Repository**: https://github.com/cqframework/cql-tests
- **Pinned commit**: `cbba01af744401205dade3fc06f7be93c4bc4b51`
- **Commit date**: 2026-12-30
- **Subject**: `Merge pull request #206 from cqframework/overflow-edge-cases`
- **Previous pin**: `3b2e4825d4b1734bdfc19d5e99349471ebfed3ee` (2026-12-30, `#224 … fraction truncation`);
  before it `915af70dd23a498433c16e5bb04ca6c06d421855` (2026-12-29,
  `#210 … expand-time-past-midnight`); before it `79139fcc69e16dc4e8a4546e608889f4fee61961` (2026-12-09,
  `#166 … fractional-second-literal-tests`)

### What the FHIR4-135 refresh brought (2026-12-10)

The pin moved **12 merged PRs** forward — #159, #166, #187, #189, #191, #195,
#196, #197, #198, #201, #204, #205 — from 2,043 to **2,230** gate cells. It was
not a rubber stamp: eight cells failed in ways #183/#184 do not explain, and each
was a real defect (an operator missing entirely, a binary64 sum where the spec
says Decimal, a fixture answer our own WP-53 static check had started rejecting,
and a boundary rule adopted from a fixture that upstream then corrected). They
are fixed; the ledger below records what is left and why.

The refresh also exposed a **gate** defect rather than an engine one: a
`versionTo` cap was only honoured when its replacement was spelled
`version="2.0"`, while the corpus also pairs a cap with a `version="1.5.3"`
sibling (PR #184's shape). That pairing left the capped cell running and failing
forever, so a correction upstream shipped would have read as a permanent red
cell here. `run_cql.py` now compares versions (`_version_tuple`) instead of
string-matching `2.0`, and pins both spellings.

How this directory is vendored: **as plain files committed to this repository**
(vendored snapshot). There is no submodule and no `.gitmodules` entry for it.

### What the 915af70 refresh brought (2026-12-29)

The pin moved **61 commits** forward (merged #88, #142, #151, #164, #173, #174, #183,
#184, #185, #188, #193, #194, #203, #209, #210, #211 and the spec-example batches),
from 2,230 to **2,479** gate cells in 18 files (two new: `CQLTimeZoneOffsetTest.xml`,
`CqlOverloadMatching.xml`). The gate read **2,459/2,479** on the first run: 20 cells in
seven groups, each fixed at the root in both engines:

| cells | what was wrong | rule left behind |
|---|---|---|
| 7 | the gate could not read a `<library>`-shaped fixture (whole library + `<output name>`) and failed every such cell before asking the engine | `test_expression` reads `<expression>` OR `<library>`; `<capability>` codes are recorded on the cell, never a skip (the reference runner types them and reads nothing) |
| 1 | `A(1)` with `A(Long)` and `A(Decimal)` overloads silently resolved to the last declaration | a provable tie on implicit-conversion count is a `TranslationError` at every value-lowering call site |
| 4 | `start of` / `end of` on a null boundary returned `null` | CQL 2.0: the §Start/§End uncertainty interval, extremum derived from the point type |
| 5 | `expand` over a Time interval produced steps that leave the day; a 25-hour step produced a point | a step that crosses midnight contributes nothing; a contribution is `[start, start + per - one per-unit]` |
| 2 | `days between` across differing offsets normalised to instants | day and week read the written wall clock; offsets normalise only for hours and finer |
| 1 | `included in` applied the seconds-as-`.000` rule to Time only | the combined rule is repeated in §Included In, §Overlaps and §Meets After and applies to DateTime too |
| 1 | `meets after` with an open-null operand returned `null` | Start/End are evaluated as ranges: `false` when no pair can meet |

It also exposed two defects the corpus does NOT assert, found by the first native run of
the existing parity suite: plain `meets` kept a guard its `meets before`/`meets after`
siblings had lost (NULL where they said FALSE), and the Python engine returned `None` for
every mixed-rank DateTime comparison on the offset-aware path where C++ said `True`.

**#183 and #184 merged** (`d22efdc`, `1ccd594`), so the four cells the upstream-pending
ledger was holding now pass and the ledger is **empty**. The gate failed on them by design
(`EXIT_LEDGER_STALE`: "a listed cell that now PASSES") until the entries were deleted.

### What the same-day follow-ups brought (2026-12-30: `3a1baae`, `a29e1da`, `3b2e482`)

Upstream merged three more times within a day. Each pin move was gated before anything
was changed, and every failing cell was fixed at the root in every engine:

| pin | cells | first run | gaps → rule left behind |
|---|---|---|---|
| `3a1baae` | 2,483 | 2483/2483 | none (`ToDateTime('2014-01-01T')` → null already held) |
| `a29e1da` | 2,502 | 2489/2502 | 13 cells: out-of-range Date/DateTime arithmetic is null, not an error; `ToTime` refuses a timezone offset; `properly includes` at a precision excludes only the unit interval (one token in the lowering, so the browser is corrected too) |
| `3b2e482` | **2,527** | 2511/2527 | 16 cells: a fractional-seconds part longer than three digits is TRUNCATED to milliseconds, never rounded and never rejected, in every parser |

The browser surface (duckdb-wasm has only the native scalars) then exposed three
deficits desktop hides, because desktop routes the same calls to Python: `ConvertsToDate`
of a DateTime string was false, `predecessor of 1.00000000` stepped by 1 (no DECIMAL-typed
overload), and the first truncation fix dropped the timezone offset after a fraction.
All three are fixed natively and their known-gaps entries are gone.

### What `cbba01a` brought (2026-12-30, PRs #167 / #206 / #225)

A fourth merge the same day: 2,527 → **2,591** cells, first run **2,580 / 2,591**, 11 cells in
four groups, fixed at the root in both engines:

| cells | gap | rule left behind |
|---|---|---|
| 3 | mixed-unit Quantity `mod` (`1.0 'm' mod 30.0 'cm'`); a unitless `mod 3` was null | operands in the DIVISOR's unit on exact 1e-8 counts read from the authored digits; a number is a Quantity in the default unit; `div` and `mod` share one resolution |
| 2 | `predecessor`/`successor` of a Quantity at the Decimal range returned a value | null beyond the type's range (as Decimal/Integer/Long already did) |
| 3 | `2L^62L` through binary64; `expand` took Long bounds as DOUBLE; `Size` never overflowed | exact integer power and integer-typed bounds; `Size` and `Width` null past the point type's range; `Power(Double, Double)` keeps the Double's range |
| 3 | a DateTime point coarser than the interval it is tested against | membership compares with the point type's semantics (a coarser point on a finer boundary is null); the translator no longer lowers mixed-precision temporal literal-interval membership to a text `BETWEEN`; natively, `@2024-01-01T` is a day-precision DateTime, not a Date, and only the seconds/ms pair is combined for Time |

### Why vendored and not a submodule (FHIR4-45, 2026-11-24)

Until this card the `cql-tests` entry was a bare **gitlink** with no
`.gitmodules` entry. A gitlink with no module declaration cannot be
materialised: `git worktree add` and a fresh CI checkout both leave an EMPTY
directory, and `git submodule update --init` cannot help because git has no URL
to fetch. `run_cql.py` then printed "CQL tests directory not found", exited
**0**, and left the previously committed `conformance/reports/cql_report.json`
untouched — so `run_all.py`/CI read the previous run's numbers and reported
them as a pass. The gate could be green while testing nothing.

Precedent considered:

| corpus | wiring | why |
|---|---|---|
| `fhir4ds/viewdef/tests/spec_tests/` | **vendored** (22 JSON fixtures) | official third-party corpus for the ViewDefinition gate — the closest analogue of this directory |
| `tests/data/ecqm-content-qicore-2025/` | **vendored** (~43k files) | measure content for the DQM gate |
| `tests/data/dqm-content-qicore-2026/`, `tests/data/dqm-content-cms-2025/` | **submodules**, declared in `.gitmodules` | the only submodule-wired corpora; both have a module entry so `git submodule update` can materialise them |

Submodule was rejected because it would not have fixed the observed failure:

- `git worktree add` (this project's campaign workflow) does not materialise
  submodules either, so the empty-directory failure would persist.
- No CI workflow runs `git submodule update` for this path
  (`.github/workflows/conformance.yml` initialises only
  `tests/data/ecqm-content-qicore-2025`), so CI would still have been empty.

Vendoring makes the corpus present in every checkout by construction, which is
the property a gate needs. It is affordable: the snapshot is ~636 KB across
18 XML files. The upstream commit pin is recorded in
[`corpus_manifest.json`](corpus_manifest.json) and in this note.

Snapshot contents: `tests/cql/*.xml` (the corpus, verbatim),
`tests/testSchema.xsd`, `LICENSE`, `CHANGE_MANAGEMENT.md`, `README.md`.
Upstream's `.git` and `.github/` are deliberately not vendored.

### Gate integrity contract (FHIR4-45)

`conformance/scripts/run_cql.py` treats corpus problems as gate failures, and
`conformance/scripts/run_all.py` treats a suite that could not run as a master
failure. `corpus_manifest.json` is the single source of truth for the expected
size; update it in the same commit as any corpus refresh.

| condition | exit code | report | master runner |
|---|---|---|---|
| corpus directory **absent** (empty checkout / stale worktree) | **2** | stale report deleted, explicit `__corpus_integrity__` failure written | suite reported NOT RUN, gate exits **1** |
| corpus present but **empty** (no `*.xml`) | **2** | same | same |
| corpus **partial** (fewer XML files than the manifest pin) | **2** | same | same |
| corpus present, but **fewer test cases** collected than the pin | **2** | real per-file numbers kept **plus** a failing `corpus_test_count_shortfall` sentinel | gate exits **1** |
| a corpus XML file **cannot be parsed** | 0 if counts still match, else 2 | that file recorded as a failed test (never silently dropped) | per-case failure |
| corpus **larger** than the pin | 0 | runs every file present | loud `WARNING`: the pin note is stale |
| **normal** run | 0 | fresh report | normal summary |

Two further rules in `run_all.py`, because reading whatever report is on disk is
how a stale pass leaks into CI (AGENTS.md records the same pattern reporting a
stale `dqm_report.json` as 47/47):

1. A child's non-zero exit is never swallowed — the suite is reported as
   NOT RUN and contributes no numbers to the totals.
2. A child that exits **0 without rewriting its report** is a failure. Each
   report's `(mtime_ns, size)` is captured before the child runs and verified
   after; an unchanged fingerprint means the suite tested nothing. A report
   containing **0 tests** is a failure too.

A run where every suite executed and some individual *cells* fail still exits 0
with an `INCOMPLETE` banner: a cell-level failure is reported, never hidden, but it does
not change the exit code (the upstream-pending ledger below is empty since
2026-12-29, so a rate-based exit would add nothing).

### Refreshing the pin

Both halves of the pin must move together — the vendored files and
`corpus_manifest.json` (commit, date, subject, counts):

```bash
git clone https://github.com/cqframework/cql-tests /tmp/cql-tests
cd /tmp/cql-tests && git checkout --detach <upstream-main-sha>
rsync -a --delete \
  --exclude '.git' --exclude '.github' \
  /tmp/cql-tests/ ~/src/fhir4ds/fhir4ds/cql/tests/official/cql-tests/
cd ~/src/fhir4ds
# update corpus_manifest.json (pin, pin_date, pin_subject, xml_file_count, test_count)
# and the counts table below, then:
./scripts/capped.sh 20 8 python3 conformance/scripts/run_cql.py
```

Do **not** hand-edit the vendored XML to silence a failure — the pin is
upstream's content, and the failures are the honest inventory.

### The upstream-pending ledger (empty since 2026-12-29)

`run_cql.py::UPSTREAM_PENDING_FIXTURES` names cells whose FIXTURE upstream is still
correcting — where the engine already answers the corrected value. It held four cells
for cql-tests #183/#184 from 2026-12-10 until both PRs merged and the pin moved past
them. A cell on the ledger still records `"passed": false` plus `"pending_upstream":
"<PR>"` in `conformance/reports/cql_report.json`, and `run_all.py` excludes marked cells
from BOTH sides of its total. It is a LEDGER, not a silencer, and it is checked in four
directions — any one fails the gate:

| condition | why it fails |
|---|---|
| a listed cell starts **passing** | the fix landed (or the entry was wrong): delete the entry |
| a listed cell is **missing** from its corpus file | the fixture was renamed or dropped; a stale entry must not linger |
| the ledger is **expired** (`UPSTREAM_PENDING_EXPIRY`) | "upstream still owes this" is a claim that needs re-verification; an empty ledger does not trip it |
| an entry names a cell that is **not pre-2.0** | that would be our own 2.0 disagreement wearing an upstream excuse |

The audit rule is exercised against a synthetic non-empty ledger in
`fhir4ds/cql/tests/integration/test_cql_corpus_gate_integrity.py`. Never solve this
class with `pytest.skip`, an XML edit, or a "known failures" list keyed by test name.

**What earlier refreshes CLOSED, for the record** (do not re-open any of these):

| cells | why it failed | how it was fixed |
|---|---|---|
| `CqlComparisonOperatorsTest::EquivUntypedNullNull`, `::NotEquivalentNullNull` | merged **#189** replaced `invalid="semantic"` with the spec answers; WP-53's static rejection then rejected a CORRECT call | the untyped-null half of `_validate_equivalence_signature` removed; the tuple half (still `invalid="true"`) stays |
| `CqlArithmeticFunctionsTest::AddQuantityDecimalExact` | `0.1 'mg' + 0.2 'mg'` summed binary64 -> `0.30000000000000004` | exact Decimal in the Python authority, scale-8 quantization in C++ |
| `CqlTypeOperatorsTest::StringToChars`, `::EmptyStringToChars`, `::NullToChars` | `ToChars` did not exist (Catalog Error); added by merged **#201** from the reference engine's own copy of the suite | implemented as a VARCHAR[] macro (order- and duplicate-preserving) |
| `CqlIntervalOperatorsTest::TimeProperContainsStart`, `::TimeProperInStart` | merged **#159** renamed `...False` -> `...Start` and pinned `true`; the engine had adopted the old `false` from the fixture | interval-point `properly includes` = contains && not a unit interval (AMUX-168 superseded on its closed-bound half) |

The two earlier owners are closed: **FHIR4-134** (the three `invalid=` fixtures —
WP-53) and **FHIR4-135** (this refresh). Do not move a failing cell's expectation
by editing the XML; the pin is upstream's content.

## Overview

Counted at the pinned commit (the CQL gate runs every `<test>` element; the
`versionTo`-superseded cells are counted too, as skips/superseded passes):

- **Total Test Cases**: 2,591
- **Test Files**: 18 XML files
- **Groups**: 220
- **Total Lines**: 14,283

## Test Categories

| Category | File | Test Cases | Groups | Lines |
|----------|------|------------|--------|-------|
| **Interval Operators** | CqlIntervalOperatorsTest.xml | 530 | 35 | 2843 |
| **Date/Time Operators** | CqlDateTimeOperatorsTest.xml | 363 | 17 | 2054 |
| **Arithmetic Functions** | CqlArithmeticFunctionsTest.xml | 352 | 23 | 1691 |
| **Comparison Operators** | CqlComparisonOperatorsTest.xml | 345 | 10 | 1519 |
| **List Operators** | CqlListOperatorsTest.xml | 331 | 32 | 1847 |
| **String Operators** | CqlStringOperatorsTest.xml | 145 | 17 | 833 |
| **Type Operators** | CqlTypeOperatorsTest.xml | 123 | 21 | 750 |
| **Aggregate Functions** | CqlAggregateFunctionsTest.xml | 103 | 15 | 579 |
| **Value Literals & Selectors** | ValueLiteralsAndSelectors.xml | 85 | 14 | 526 |
| **Types** | CqlTypesTest.xml | 53 | 11 | 400 |
| **Logical Operators** | CqlLogicalOperatorsTest.xml | 39 | 5 | 216 |
| **Nullological Operators** | CqlNullologicalOperatorsTest.xml | 38 | 4 | 220 |
| **Time Zone Offset** | CQLTimeZoneOffsetTest.xml | 23 | 2 | 255 |
| **Query Tests** | CqlQueryTests.xml | 20 | 8 | 137 |
| **Conditional Operators** | CqlConditionalOperatorsTest.xml | 14 | 3 | 145 |
| **Aggregate Test** | CqlAggregateTest.xml | 12 | 1 | 127 |
| **Errors & Messaging** | CqlErrorsAndMessagingOperatorsTest.xml | 8 | 1 | 52 |
| **Overload Matching** | CqlOverloadMatching.xml | 7 | 1 | 89 |
| | **Total (18 files)** | **2,591** | **220** | **14,283** |

## Test Structure

### XML Format

Tests are expressed in an XML format defined by the [Test Schema](cql-tests/tests/testSchema.xsd):

```xml
<tests name="TestSuiteName" reference="https://cql.hl7.org/..." version="1.0">
    <capability code="capability-code"/>
    <group name="GroupName" version="1.0">
        <test name="TestName" version="1.0">
            <expression>1 + 1</expression>
            <output>2</output>
        </test>
    </group>
</tests>
```

### Test Elements

- **`<tests>`**: Root container for a test suite
  - `name`: Computer-friendly test suite name
  - `version`: CQL version where features were introduced
  - `reference`: Link to specification section

- **`<group>`**: Logical grouping of related tests
  - `name`: Unique group name within suite

- **`<test>`**: Individual test case
  - `name`: Test case identifier
  - `skipStaticCheck`: Skip type checking if true
  - `ordered`: Check result order for lists
  - `mode`: Evaluation mode (strict, lenient, element, cda, tx)

- **`<expression>`**: CQL expression to evaluate
  - `invalid`: Expected error type (false, syntax, semantic, execution, true)

- **`<output>`**: Expected result
  - `type`: Output type (boolean, code, date, dateTime, decimal, integer, Quantity, string, time)

- **`<capability>`**: Declares required implementation capability
  - `code`: Capability code from CQL Language Capability Codes
  - `value`: Optional qualifier

### Output Types

| Type | Description |
|------|-------------|
| `boolean` | True/false value |
| `code` | CQL code literal |
| `date` | Date value |
| `dateTime` | Date with time |
| `decimal` | Decimal number |
| `integer` | Integer number |
| `Quantity` | Quantity with unit |
| `string` | String value |
| `time` | Time value |

### Invalid Types (Error Expectations)

| Type | Description |
|------|-------------|
| `false` | Expression should evaluate successfully |
| `syntax` | Expected syntax error |
| `semantic` | Expected semantic error |
| `execution` | Expected execution error |
| `true` | Expected runtime error |

## Test Groups by Category

### 1. Arithmetic Functions (352 tests)
Operators: `Abs`, `Add`, `Ceiling`, `Divide`, `Floor`, `Exp`, `HighBoundary`, `Log`, `LowBoundary`, `Ln`, `MinValue`, `MaxValue`, `Modulo`, `Multiply`, `Negate`, `Precision`, `Predecessor`, `Power`, `Round`, `Subtract`, `Successor`, `Truncate`, `TruncatedDivide`

### 2. Comparison Operators (345 tests)
Operators: `Between`, `Equal`, `Greater`, `GreaterOrEqual`, `Less`, `LessOrEqual`, `Equivalent`, `NotEqual`

### 3. Date/Time Operators (363 tests)
Operators: `Add`, `After`, `Before`, `DateTime`, `DateTimeComponentFrom`, `Difference`, `Duration`, `Now`, `SameAs`, `SameOrAfter`, `SameOrBefore`, `Subtract`, `Time`, `TimeOfDay`, `Today`

### 4. Interval Operators (530 tests)
Operators: `After`, `Before`, `Collapse`, `Expand`, `Contains`, `End`, `Ends`, `Equal`, `Except`, `In`, `Includes`, `IncludedIn`, `Intersect`, `Equivalent`, `Meets`, `MeetsBefore`, `MeetsAfter`, `NotEqual`, `OnOrAfter`, `OnOrBefore`, `Overlaps`, `OverlapsBefore`, `OverlapsAfter`, `PointFrom`, `ProperContains`, `ProperIn`, `ProperlyIncludes`, `ProperlyIncludedIn`, `Start`, `Starts`

### 5. List Operators (331 tests)
Operators: `Sort`, `Contains`, `Descendents`, `Distinct`, `Equal`, `Except`, `Exists`, `Flatten`, `First`, `In`, `Includes`, `IncludedIn`, `Indexer`, `IndexOf`, `Intersect`, `Last`, `Length`, `Equivalent`, `NotEqual`, `ProperContains`, `ProperIn`, `ProperlyIncludes`, `ProperlyIncludedIn`, `SingletonFrom`, `Skip`, `Tail`, `Take`, `Union`

### 6. String Operators (145 tests)
Operators: `Combine`, `Concatenate`, `EndsWith`, `Indexer`, `LastPositionOf`, `Length`, `Lower`, `Matches`, `PositionOf`, `ReplaceMatches`, `Split`, `StartsWith`, `Substring`, `Upper`, `ToString`

### 7. Logical Operators (39 tests)
Operators: `And`, `Implies`, `Not`, `Or`, `Xor`

### 8. Nullological Operators (38 tests)
Operators: `Coalesce`, `IsNull`, `IsFalse`, `IsTrue`

### 9. Type Operators (123 tests)
Operators: `As`, `Convert`, `Is`, `ToBoolean`, `ToConcept`, `ToDateTime`, `ToDecimal`, `ToInteger`, `ToQuantity`, `ToString`, `ToTime`

### 10. Aggregate Functions (103 tests)
Operators: `AllTrue`, `AnyTrue`, `Avg`, `Product`, `Count`, `Max`, `Median`, `Min`, `Mode`, `PopulationStdDev`, `PopulationVariance`, `StdDev`, `Sum`, `Variance`

### 11. Conditional Operators (14 tests)
Operators: `If-Then-Else`, `Case` (standard, selected)

### 12. Value Literals & Selectors (85 tests)
Types: `Null`, `Boolean`, `Integer`, `Decimal`, `String`, `DateTime`, `Time`, `List`, `Interval`, `Tuple`, `Quantity`, `Code`, `Concept`, `Instance`

### 13. Time Zone Offset Tests (23 tests)
`CQLTimeZoneOffsetTest.xml` (new at `915af70`): `DateTimeComponentFrom` / `TimezoneOffset`
of a DateTime constructed with and without an offset, around the evaluation request offset.

### 14. Overload Matching (7 tests)
`CqlOverloadMatching.xml` (new at `915af70`): the Developer's Guide conversion-precedence
table — exact match over conversion, implicit Integer→Decimal / →Long, and an ambiguous
call that must fail to translate. Every test carries a `<library>` and is scored on
`<output name="output">`.

## Compliance Requirements

### Minimum Compliance (Core CQL)

To achieve minimum CQL compliance, an implementation must pass tests in:

1. **Value Literals & Selectors** - All basic type literals
2. **Arithmetic Functions** - Basic math operations
3. **Comparison Operators** - Equality and ordering
4. **Logical Operators** - Boolean logic
5. **Nullological Operators** - Null handling

### Standard Compliance

Additional categories required:

6. **String Operators** - String manipulation
7. **Conditional Operators** - If-then-else, case
8. **List Operators** - Collection operations
9. **Aggregate Functions** - Aggregations

### Full Compliance

All categories including:

10. **Date/Time Operators** - Temporal operations
11. **Interval Operators** - Interval math
12. **Type Operators** - Type conversions
13. **Query Tests** - CQL query expressions

## Capabilities System

Tests declare required capabilities using the `<capability>` element:

```xml
<capability code="arithmetic-operators"/>
<capability code="decimal-precision-and-scale" value="28,8"/>
<capability code="ucum-unit-conversion-support"/>
<capability code="system.long"/>
```

### Common Capability Codes

| Code | Description |
|------|-------------|
| `literals` | Value literal support |
| `arithmetic-operators` | Math operations |
| `decimal-precision-and-scale` | Decimal precision (value: precision,scale) |
| `ucum-unit-conversion-support` | UCUM unit handling |
| `system.long` | Long integer type |
| `precision-operators-for-decimal-and-date-time-types` | Precision functions |

## Running Tests

Use the [CQL Tests Runner](https://github.com/cqframework/cql-tests-runner) to execute these tests against your implementation.

### Integration Approach

For cqlpy integration:

1. Parse XML test files using the schema
2. Extract expression and expected output
3. Evaluate expression through CQL engine
4. Compare result with expected output
5. Handle capability declarations to skip unsupported tests

## Version History

Tests are versioned according to the CQL specification version where features were introduced:

- `version="1.0"` - CQL 1.0 (baseline)
- `version="1.3"` - CQL 1.3 additions
- `version="1.4"` - CQL 1.4 additions
- `version="1.5"` - CQL 1.5 additions

Some tests also have `versionTo` indicating when a feature was deprecated.

## References

- [CQL Specification](https://cql.hl7.org/)
- [CQL Reference](https://cql.hl7.org/09-b-cqlreference.html)
- [CQL Developers Guide](https://cql.hl7.org/03-developersguide.html)
- [Test Schema](cql-tests/tests/testSchema.xsd)
- [Change Management](cql-tests/CHANGE_MANAGEMENT.md)
