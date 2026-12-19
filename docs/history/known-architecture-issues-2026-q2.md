# Known Architecture Issues (2026-Q2 Refresh Audit)

Moved verbatim from the repository root `AGENTS.md`. This is a historical audit, not a
list of open problems: of its 63 items, most are resolved or are doctrine now kept in
`docs/reference/invariants-*.md`. The index below is the triage result.

| id | title | status | destination |
|---|---|---|---|
| K012 | C++ Extension: fhirpath_date and fhirpath_json Null Handling | resolved | drop |
| K013 | C++ Extension: fhirpath_json Serialization and fhirpath_bool String Validation | resolved | drop |
| K014 | C++ Extension: Use-After-Free in FhirpathNumberFunction Fast Path | resolved | drop |
| K018 | CQL Interval Operator Boundaries | open | card |
| K028 | FHIRPath §9-§12 — FP-20 EXPLORER launch (2026-08-19, spec-compliance campaign) | resolved | drop |
| K030 | FHIRPath §6.4 Collections — FP-16 EXPLORER launch (2026-08-18, spec-compliance campaign) | resolved | drop |
| K031 | FHIRPath §6.4 Collections — FP-16 HISTORIAN launch (2026-08-18, spec-compliance campaign) | resolved | drop |
| K032 | FHIRPath §6.5 Boolean Logic — FP-17 SKEPTIC launch (2026-08-18, spec-compliance campaign) | resolved | drop |
| K033 | FHIRPath §6.5 Boolean Logic — FP-17 HISTORIAN launch (2026-08-18, spec-compliance campaign) | resolved | drop |
| K037 | FHIRPath §6.3 is/as chains + R4 instant fields — FP-15 EXPLORER launch (2026-08-18, spec-compliance campaign) | open | card |
| K038 | Architecture Drift Log — FP-15 HISTORIAN (2026-08-18) | open | card |
| K041 | FHIRPath FP-04 EXPLORER §5.2 audit (2026-08-17, spec-compliance campaign) | resolved | drop |
| K043 | FHIRPath FP-03 EXPLORER existence audit (2026-08-17, spec-compliance campaign) | resolved | drop |
| K044 | FHIRPath FP-03 HISTORIAN existence audit (2026-08-17, spec-compliance campaign) | resolved | drop |
| K046 | FHIRPath FP-02 HISTORIAN operator audit (2026-08-16, spec-compliance campaign) | open | card |
| K048 | FHIRPath §6.4 Collections: /, in, contains | resolved | drop |
| K054 | FP-06 spec-compliance SKEPTIC rerun doctrine pins (2026-08-17) | resolved | drop |
| K056 | FP-06 EXPLORER rerun fix (2026-08-17) | open | card |
| K058 | FP-07 HISTORIAN confirmation (2026-08-17): §5.5.4–§5.5.6 clean; chunk closed | resolved | drop |
| K059 | FP-07 EXPLORER fix (2026-08-17): fallback temporal arithmetic must | resolved | drop |

<a id="K012"></a>

### C++ Extension: fhirpath_date and fhirpath_json Null Handling

**Discovered in QA Iteration 6 (SKEPTIC).** Two bugs cause behavioral divergence between the C++ extension and the Python fallback:

4. **`fhirpath_date` passes non-date strings through** (MEDIUM) — `FhirpathDateFunction` in `fhirpath_extension.cpp` called `toString()` on the first result and returned it as-is without validating date format. `fhirpath_date({"v":"hello"}, 'v')` returned `"hello"` instead of NULL. **Fix**: Added date format validation checking YYYY (4 digits), YYYY-MM (7 chars), YYYY-MM-DD (10+ chars) patterns.

5. **`fhirpath_json` returns "[]" for empty results** (MEDIUM) — `FhirpathJsonFunction` always built a JSON array string, even for empty collections. `fhirpath_json({"v":null}, 'v')` returned `"[]"` instead of SQL NULL. **Fix**: Added `fp_results.empty()` check returning NULL before array building.

**Pattern**: Same root cause as bugs 1-3 — the C++ path doesn't validate output constraints that the Python fallback naturally enforces through `isinstance()` checks and list length validation.

<a id="K013"></a>

### C++ Extension: fhirpath_json Serialization and fhirpath_bool String Validation

**Discovered in QA Iteration 7 (HISTORIAN).** Two bugs cause behavioral divergence between the C++ extension and the Python fallback:

6. **`fhirpath_json` double-encodes non-string values as strings** (HIGH) — `FhirpathJsonFunction` called `toString()` on every result and wrapped it in quotes. Objects produced `["{\"given\":[\"John\"]}"]` instead of `[{"given":["John"]}]`. Booleans produced `["true"]` instead of `[true]`. **Fix**: Type-aware serialization — Integer/Decimal/Boolean output as native JSON types, JsonVal uses `yyjson_val_write()`, Quantity serializes as `{"value":X,"unit":"Y"}`, String values starting with `{`/`[` output as raw JSON.

7. **`fhirpath_bool` accepts non-"true"/"false" strings** (MEDIUM) — The C++ evaluator's `toBoolean()` converted any non-empty string to true (e.g., `"yes"` → `true`). The Python fallback rejects non-"true"/"false" strings. **Fix**: Added string validation in `FhirpathBoolFunction` that checks String and JsonVal types for exactly "true" or "false" (case-insensitive) before calling `toBoolean()`.

<a id="K014"></a>

### C++ Extension: Use-After-Free in FhirpathNumberFunction Fast Path

**Discovered in QA Iteration 10 (ARCHAEOLOGIST).** A genuine memory safety bug (not a behavioral divergence):

8. **`fhirpath_number` fast path has Use-After-Free** (CRITICAL) — `FhirpathNumberFunction` in `fhirpath_extension.cpp:517-556` called `yyjson_doc_free(doc)` and then dereferenced `current` (a `yyjson_val*` pointing into the freed document) to check types and extract values. Undefined behavior that could silently corrupt data under memory pressure. **Fix**: Extract `yyjson_is_int()`, `yyjson_is_real()`, `yyjson_get_sint()`, `yyjson_get_real()` into local stack variables (`is_int`, `is_real`, `extracted`) **before** calling `yyjson_doc_free`. This matches the pattern used by `FastPathLookup` which materializes values into owned strings before freeing.

**Pattern**: This is the first memory safety bug found in the QA loop. Unlike all previous bugs (behavioral divergences found by comparing C++ vs Python output), this class of bug requires manual code archaeology of pointer lifecycles. The code "worked" because the allocator typically hadn't reused the freed memory yet, but could produce garbage under memory pressure or with alternative allocators.

<a id="K018"></a>

### CQL Interval Operator Boundaries

**FHIR4-47 (2026-11-25): native interval-bound comparison must answer like the
Python authority.** `IntervalOverlapsFunc` decided overlaps with a per-bound
uncertainty-RANGE model (expand each bound to `[value, high-boundary-of-its-
precision]`, ask whether the ranges provably touch). That model reports NULL
for any two SAME-precision bounds landing on the same day/month/year —
`Interval[@2026-01-01, @2026-01-01] overlaps Interval[@2026-01-01,
@2026-12-31]` is TRUE — and a determined TRUE where the fixtures pin
uncertainty. Two fixes: (1) `intervalFromBounds` (cql_extension.cpp) now
normalizes DuckDB's space-separated TIMESTAMP rendering
(`'2026-01-01 00:00:00'` → `'2026-01-01T00:00:00.000'`), mirroring
`udf/interval.py::_normalize_timestamp_bound`, so a TIMESTAMP-derived bound
keeps millisecond precision instead of reading as SECOND precision against a
millisecond peer; (2) the overlap/before/after decision routes through ONE
precision- and offset-aware bound ordering (`cql::compare_bounds_nullable`,
formerly file-static `compare_interval_order_nullable`) that adds the
AMUX-165/#datetime-2 assumed evaluation-request offset for mixed-precision
pairs carrying an explicit `±hh:mm`, the Date→midnight promotion, and treats a
trailing `Z` as offset-less exactly as `_normalize_datetime_str` does. Pinned
uncertainty is preserved: DATE/DATETIME second-vs-millisecond stays NULL
(DateTimeIncludedInNull), the §Time combined-ms rule (AMUX-171) is untouched,
and both comparisons are evaluated before combining so a known-false side never
short-circuits an undecided one (the Python authority's order). Residual known
gap (NARROWED by AMUX-287: finite same-kind temporal bounds now follow the reference path on both engines; this remains true for Date-vs-DateTime operands): the native tri-state still compares AUTHORED bounds with a closure rule
while Python compares open bounds through their effective successors, so
open-bound intervals combined with mixed precision can still diverge.

**Hardened in CQL-16 EXPLORER campaign launch (2026-08-22).** Two
native-only dual-engine bugs: (1) `BoundValue::compare` in
extensions/cql/src/cql/interval.cpp returned incomparable (-2) for
Integer-vs-Decimal interval bounds, so the no-Python native path returned
SQL NULL for meets/on-or-before/on-or-after/intersect and WRONG
deterministic FALSE for overlaps/included-in/overlaps-before-after/
equivalence (e.g. `Interval[1,3] overlaps Interval[2.5,5]` false; native
md5 87e4f6e8). CQL 1.5 §2 implicit conversions make numeric point types
cross-comparable — numeric compare (long double) precedes the type gate.
(2) Native `Interval::intersect` used raw bounds and propagated open flags;
§9.9 via §9.14/§9.15 Start/End requires effective bounds and an
always-closed result (reference IntersectEvaluator:
`new Interval(max, true, min, true)`): `Interval[1,5) intersect
Interval[4,8]` is `[4,4]`, not `[4,5)`. The Python authority normalized at
parse time; the native mirror now normalizes via successor/predecessor
before min/max. NOT A BUG registry: reference overlaps before/after is
start-based strict (`before(start1,start2) and overlaps`), so
`Interval[1,9] overlaps after Interval[1,5]` is false; hour-precision
DateTime successors step by hour. Coverage:
test_interval_part2_parity.py::test_cql_interval_part2_native_effective_bounds_and_cross_numeric_parity.

**Hardened in CQL-16 SKEPTIC campaign launch (2026-08-22).** Interval
Part 2 null-bound sentinels: a CLOSED null interval bound resolves to the
min/max of the point type (CQL 1.5 §9.14 Start / §9.15 End; reference
Interval.start/.end getters), so `meets` / `on or after` / `on or before`
return determined false/true rather than null (e.g. `Interval[1, null] meets
Interval[6, 10]` is false; `Interval[null, 5] on or after Interval[1, 3]` is
false). OPEN null bounds remain unknown (null). Successor/predecessor of the
maximum temporal sentinel overflows to null (Appendix C), which makes the
meets direction false; Python `_successor_for_bound`/`_predecessor_for_bound`
must keep catching OverflowError (a raw +1ms on 9999-12-31T23:59:59.999
raises) and native `meets_before_nullable` must return false (not NullOpt) on
successor overflow. Intersect result bounds follow the reference
IntersectEvaluator (max of effective starts, min of effective ends, always
closed) — `Interval[1,5] intersect Interval[null,3]` is `[1,3]`, NOT the min
sentinel. The `in` keyword accepts interval-valued left operands
(interval-interval Included In overload, reference InEvaluator routes through
includedIn); `_translate_in_op` must dispatch those to
intervalIncludedIn[Precise] before the point-in-interval BETWEEN lowering.
NOT A BUG (registry): integer-authored Quantity meets (`Interval[1 'g',3 'g']
meets Interval[4 'g',6 'g']`) is false — the live reference engine steps
Quantity successors by the Decimal 1e-8 rule (SuccessorEvaluator.kt converts
to Decimal), official fixtures pin only decimal-authored quantity meets, and
runtime Quantity JSON always serializes value as float by the documented
native-parity doctrine, so authored integer-ness is unrecoverable at runtime.
This supersedes the 2026-07-02 out-of-scope followup expectation of true.

**Hardened in CQL-15 SKEPTIC (2026-Q2).** Public `intervalStart` and
`intervalEnd` helpers expose CQL effective interval boundaries, not raw JSON
low/high fields. Open low bounds return the successor of the low value; open
high bounds return the predecessor of the high value. Date and day-precision
DateTime marker values step by one day, while timestamp-precision DateTime
values step by one millisecond; preserve marker formatting such as
`2024-01-30T`. Translator fallback extraction from `intervalStart(...)` and
`intervalEnd(...)` must treat those helper outputs as closed semantic bounds.
Do not reapply half-open flags after helper extraction or CMS/DQM expressions
such as `ends during day of Interval[..., ...)` can be double-excluded.
Keep forced Python fallback, native-loaded registration, and
no-Python/browser-style C++ direct helper parity tests together for these
public surfaces.

**Hardened in CQL-15 HISTORIAN (2026-Q2).** Interval equality and equivalence
must compare CQL semantic `Start`/`End` boundaries, not raw interval JSON shape
or authored open/closed flags. For example, `Interval(1, 6]` is equal and
equivalent to `Interval[2, 6]` because both have the same effective boundaries.
Translated `=`, `!=`, `~`, and `!~` over interval-valued operands must route
through interval-aware helpers rather than generic SQL JSON/text comparison.
Precision-aware interval public helpers such as `intervalBeforePrecise`,
`intervalIncludesPrecise`, and `intervalContainsPrecise` return SQL NULL when
partial Date/DateTime precision makes the relationship unknown. `Starts`/`Ends`
same-boundary helpers also return NULL when the required boundary is missing.
Keep forced Python fallback, native-loaded registration, and no-Python/browser
C++ direct helper coverage aligned for these paths.

**Hardened in CQL-16 SKEPTIC (2026-Q2).** Interval set/relationship helpers
must continue to use effective boundaries after open-endpoint normalization.
`Interval[1, 5) intersect Interval[5, 7]` is empty/NULL, not the point
interval `[5, 5]`. `overlaps before` and `overlaps after` are built on the
underlying `overlaps` relation; if temporal precision uncertainty or
incompatible Quantity dimensions make `overlaps` SQL NULL, the directional
overlap helper must propagate NULL rather than returning false. Keep direct
helper, translated CQL, forced Python fallback, native-loaded, and no-Python
C++ parity tests together.

**Hardened in CQL-16 EXPLORER (2026-Q2).** Translated precision-qualified
`overlaps`, `overlaps before`, and `overlaps after` over dynamic FHIR choice
values must preserve precision uncertainty without replacing the optimized
temporal decomposition that DQM relies on. Runtime values such as
`Observation.effective` can be concrete Periods or scalar Date/DateTime strings;
when decomposed bounds have fewer digits than the requested precision, the
translated predicate returns SQL NULL before doing lexicographic ISO-date
comparison. Partial temporal points such as `effectiveDateTime: "2014"`
compared at day precision return SQL NULL, not false, while concrete Period
values still evaluate normally across forced Python fallback, native-loaded
registration, no-Python C++, and DQM. Guard finite paired endpoints using the
raw `SQLInterval` / `intervalFromBounds` low/high expressions when available so
active unbounded intervals with a null high endpoint do not become unknown only
because their start has partial precision.

**Hardened in CQL-16 SKEPTIC iter 1 fresh run (2026-07-02).** Interval algebra
functions (`intervalIntersect`, `intervalExcept`) must route bound comparisons
through `_compare_interval_values` (Python) — NOT through `_normalize_for_compare`
followed by direct Python `<` / `>`. `_normalize_for_compare` deliberately
returns the original dicts when pint raises `DimensionalityError` for
incompatible Quantity dimensions (e.g. `Interval[1 'g', 3 'g'] intersect
Interval[1 'cm', 2 'cm']`); direct `<` / `>` then crashes with `TypeError`.
Sibling `intervalOverlaps` and `intervalUnion` were already immune via
`_precision_aware_compare`'s dict guard (line 1121-1122); the bug was isolated
to `intervalIntersect` and `intervalExcept`. C++ mirror: `Interval::except_of`
must explicitly check `BoundValue::compare` for -2 (incomparable) BEFORE
calling `Interval::overlaps`, because `overlaps` returns `false` on uncertainty
and `except_of` otherwise falls into the "no overlap → return a" branch,
returning interval1 unchanged instead of NULL. The C++ `Interval::intersect`
was already correct (returns NullOpt on compare -2 at line 1276). When fixing
any interval algebra comparison-safety bug, audit ALL sibling functions in the
family. Coverage: `test_cql_interval_part2_set_ops_incompatible_quantity_dimensions_null_cql16_skeptic`
(4 cases × 3 backends: Python fallback, native C++ with shadowing, no-Python
C++). Keep forced Python fallback, native-loaded registration, no-Python C++,
and full conformance parity-tested together.

**Out-of-scope followup from CQL-16 SKEPTIC (2026-07-02).** `intervalMeets` on
Quantity intervals currently returns False instead of the spec-required True
for `Interval[1 'g', 3 'g'] meets Interval[4 'g', 6 'g']` (end1=3, succ(3)=4,
start2=4 → meets). Root cause: `_successor_for_bound` returns None for Quantity
bounds. Per CQL §Predecessor/Successor: "For Quantity values, the successor is
equivalent to adding 1 if the quantity is an integer, and the minimum precision
value for the Decimal type if the quantity is a decimal." This is a pre-existing
gap not in CQL-16 chunk scope; flagged for future Quantity-successor work.

**CQL-17 EXPLORER (3rd launch) doctrine (2026-08-22):** interval-derived
scalars feeding arithmetic follow the interval's point type. `(start of
Interval[1, 5]) + 1` must lower to numeric DECIMAL arithmetic (CQL §19.19
Start returns the point type; §9 Add), never to the Date+Integer year-unit
path (`_is_cql_date_expression` matches ANY `start of`/`end of` unary) and
never to raw SQL `'+'(VARCHAR, x)` (binder error). Gate lives in
`_operators.py` +,-,*,/ dispatch via
`TemporalComparisonMixin._interval_scalar_point_kind` (covers `start of` /
`end of` / `point from` / `width of` unary ops and `Size`), which reuses the
HISTORIAN `_numeric_interval_point_kind` classifier; Quantity-kind scalars
route to quantity_add/subtract/multiply/divide with
`_quantity_operand_for_arithmetic`. Temporal interval scalars keep the
temporal paths. NOT A BUG registry: (1) width/size of Integer intervals
compute EXACT values even beyond the int32 point range (width of
Interval[-2147483648, 2147483647] = 4294967295) — pinned by the Long
MIN..MAX exact-value doctrine; do not "fix" to overflow-null without
superseding that doctrine. (2) interval `same day as` with an uncertain
start (null) and a known-different end (false) resolves to false via
three-valued AND, not null. (3) `same or before` (interval) compares END of
left vs START of right. (4) Size(Interval[1 'g', 3 'g']) = 2.00000001 —
Quantity point-size is the Decimal 1e-8 step. (5) Time interval bounds
serialize with the 'T' prefix in interval JSON. (6) point-from non-unit →
null is the documented DuckDB-UDF boundary (spec prose says run-time error;
flagged for human, unchanged).

**CQL-16 HISTORIAN doctrine (2026-08-22):** closed-null-bound sentinels must
follow the point type inferred from the peer bound, matching the reference
engine (Interval.kt start/end getters, Constants): Long peers (magnitude
beyond int32 — authored `L`-ness is erased at translation, so int32-range
Long peers keep Integer sentinels; documented boundary, unpinned by
fixtures) sentinel at int64 min/max; Quantity peers sentinel to
Quantity(MIN_DECIMAL/MAX_DECIMAL, unit) — implemented in
`_cql_minimum/maximum_for_peer_bound` (udf/interval.py) plus BOTH native
sentinel tables (`interval.cpp` sentinel_start/end_bound AND
`cql_extension.cpp` Minimum/MaximumForIntervalPointType used by
intervalStart/intervalEnd — keep them in lockstep). `_successor`/
`_predecessor` carry int64 Appendix C overflow guards, and Python
`intervalMeetsBefore` returns False (not None) on successor overflow,
matching native `meets_before_nullable`'s reference isMax guard. NOT A BUG:
`Interval[null, null] overlaps ...` → null (point type uninferrable →
Interval<Any> → reference minValue(Any) is null); `meets before day` /
`meets after <prec>` grammar spellings are not in the CQL 1.5 grammar
(ParseError is correct — precision qualifies `meets` only as `meets <prec>`);
Decimal successor step is 1e-8 so `Interval[null,1.5] meets Interval[1.6,5]`
is false.

**Fixed in Release 0.0.7 Domain 3 (2026-05-24).** Optimized translated
temporal `overlaps` SQL must preserve unbounded low-bound semantics. When
decomposing interval overlap to direct comparisons, coalesce null low bounds
to the minimum temporal sentinel (`0001-01-01`) just as null high bounds are
coalesced to the maximum sentinel (`9999-12-31`). Without this, expressions
such as `Interval[null, @2024-06-01] overlaps
Interval[@2024-01-01, @2024-12-31]` evaluate to SQL NULL instead of true.
Keep this covered by translated execution tests and public `intervalOverlaps`
native-loaded versus forced Python fallback parity checks.

<a id="K028"></a>

### FHIRPath §9-§12 — FP-20 EXPLORER launch (2026-08-19, spec-compliance campaign)

**Third personality on §9–§12: ZERO findings; chunk CLOSED CLEAN after three
consecutive clean launches (SKEPTIC, HISTORIAN, EXPLORER).** 131 fresh
dual-path (native extension vs forced Python fallback) probe cases in
`~/src/fhir4ds/.temp/qa/fp20_explorer2_2026_08_19/` — 0 parity diffs,
0 spec violations.

- VERIFIED CLEAN: %context/%rootResource original-node invariant under
  `select`/nested-`select`/`where`/`repeat`/`first()`/deep navigation, incl.
  two-level `contained` nesting — %resource/%rootResource stay the ROW
  resource (spec-correct: they track the resource containing the ORIGINAL
  node, not the navigated focus; the FHIR "contained resource is the focus"
  case only arises host-side, never via in-expression navigation).
- VERIFIED CLEAN: %ucum/%sct/%loinc available; backtick `%\`name\`` and
  single-quote `%'name'` env-var forms identical; undefined env vars
  classify identically on both engines.
- VERIFIED CLEAN: uri-family `type()`/`is`/`as` chains on canonical/uri/oid/
  uuid system values, instant, code, contentType, unqualified type
  specifiers (`is uri`, `as code`) — HISTORIAN's Meta.profile→canonical /
  Meta.source→uri fix intact, 0 parity diffs.
- VERIFIED CLEAN: §11 type-error surfaces through parents (`(1='a')` empty
  under and/or/not/implies/=/iif; `1+'a'` error → empty through `|` and
  `combine()`; `5 'cm' = 5 'kg'` empty); §12 grammar oddities (6-deep parens,
  CR/LF/TAB and whitespace around `.`/`(`/`)` in expressions passed through
  DuckDB SQL strings, `\uXXXX` escapes).
- NOT A BUG (as-exact asymmetry reconfirmed): `status is string` → true but
  `status.as(string)` → empty is the FP-15 HISTORIAN fixture-pinned doctrine
  (official R4 fixtures pin `as`/`ofType` EXACT for primitives although
  2018Sep §6.3 prose is subtype-inclusive; fixtures outrank prose).
- NOT A BUG (tuple literals): `{a: 1}` is a syntax error that CONFORMS — the
  official grammar (2018Sep AND N1) has `literal : '{' '}'` only; there is
  NO tuple literal production. Do not "add" tuple support without a fixture
  or grammar change upstream.
- NOT A BUG (%terminologies/%environment): FHIR-spec-added env vars are a
  host extension point; without a configured terminology service they are
  undefined → empty with consistent error classification on both engines.
  `environment()` is not a FHIRPath function.

<a id="K030"></a>

### FHIRPath §6.4 Collections — FP-16 EXPLORER launch (2026-08-18, spec-compliance campaign)

**Zero findings; chunk CLOSED CLEAN after 3 personality launches.** EXPLORER
boundary-combination pass (`.temp/qa/fp16_explorer2_probe.py`, 51 fresh
dual-path cases; conformance 2832/2832 held). All clean on BOTH engines:
multi-operand union chains preserve first-occurrence dedup order
(`(3|1|3|2|1|4)`→`[3,1,2,4]`, confirmed at engine AND helper level); union
seeds into `repeat()` follow FP-04 projection-only dedup; error-typed operands
(`1/0` is `{}`, `(1/0) in X`→empty — membership never spuriously errors);
heterogeneous collections; `in`/`contains` results feeding `and`/`or`/`iif()`;
null-element dedup/membership; temporal partial-precision membership at
year/month/day/hour/minute/Time pairs; quantity unit-family membership and
calendar-vs-UCUM both directions; deep struct dedup with `$this` membership.
Behavior pins (NOT A BUG): inside `where()`/`select()` a bare identifier
navigates from `$this` (`obs.where($this in obs)`→0 — `obs` resolves to
`$this.obs` = empty, not the outer collection); `'final'.contains('in')` is
the substring FUNCTION (true — f-i-**in**-al); multi-item `in` left operand
raises at core/helpers but is converted to NULL by the DuckDB wrapper
(row resilience, established intent). Methodology: normalize boolean output
case before comparing probe expectations (`'true'` vs `True` produced 30+
phantom EXPECT-FAILs in the probe harness itself).

<a id="K031"></a>

### FHIRPath §6.4 Collections — FP-16 HISTORIAN launch (2026-08-18, spec-compliance campaign)

**Zero findings; chunk closed CLEAN.** HISTORIAN confirmation pass
(`.temp/qa/fp16_historian_probe.py`, 30 fresh dual-path cases + 8-case
helper-API audit; conformance 2832/2832). Re-verified SKEPTIC's helper fix
intact and message-identical. New ground verified clean on BOTH evaluation
paths: §5.4.1 `union()` FUNCTION form is a true synonym of `|` (dedup across
operands, empty input/arg, Integer=Decimal, deep objects); precision-mismatch
equality flows correctly through dedup (`(@2012-01 | @2012)`→2) and
membership (`@2012-01 in (@2012|@2013)`→false because empty≠True); singleton
operands (`1 in 1`→true, `1 contains 1`→true); calendar-vs-definite-duration
dedup (`1 year | 1 'a'`→2 per §6.1.1, `1 second | 1 's'`→1); membership
inside `where`/`select` with `$this`; grammar edges (`1|2` no-space,
`1 in(1|2)`); §5.1.8/9 subsetOf/supersetOf `=`-membership consumers
(supersetOf over a duplicated `other` is correctly true — membership, not
multiset equality).

<a id="K032"></a>

### FHIRPath §6.5 Boolean Logic — FP-17 SKEPTIC launch (2026-08-18, spec-compliance campaign)

**Zero findings; chunk CLOSED CLEAN at iteration 1.** 140-case dual-path probe
(native extension vs forced Python fallback; `.temp/qa/fp17_skeptic/probe.py`
+ round-2 battery) verified: full 3VL truth tables for `and`/`or`/`xor`/
`implies` (true/false/{} x true/false/{}) via literals AND resource fields;
short-circuit cells (false and {}→false, true and {}→{}, true or {}→true,
false implies X→true incl. false implies {}=true, {} implies true→true,
{} implies false/{}→{}); fixture anchoring (testBooleanLogicXOr1-9,
testBooleanImplies1-9 match exactly); §6.8 precedence and>or=xor(left-assoc)>
implies; multi-item operands raise in core/helpers and become wrapper NULL on
BOTH engines (row resilience intent); exported `operators.boolean_*` helpers
raise on multi-item and match core tables (no new "exported helper API
forgotten" instance); `fhirpath_is_valid` classifies `1 and true` /
`'x' implies 5` as VALID (runtime typing, not syntax) and bare `not(...)` as
INVALID. Conformance 2832/2832 held.

<a id="K033"></a>

### FHIRPath §6.5 Boolean Logic — FP-17 HISTORIAN launch (2026-08-18, spec-compliance campaign)

**Zero findings; second consecutive clean launch — chunk CLOSED CLEAN.**
56+10 case dual-path probe (`.temp/qa/fp17_historian_2026_08_18/probe.py`),
new angles beyond SKEPTIC: chained-implies associativity, boolean logic
inside where/select/iif/exists/all, rich comparisons (dates, !=, in, 1/0)
feeding boolean ops, not() arity misuse, $this iteration, explicit JSON null
vs absent fields, deep nesting. 0 parity diffs, 0 spec violations.

NOT-A-BUG registry additions (Historian grammar trap):
- **Chained `implies` is LEFT-associative and correct.** The official FHIRPath
  ANTLR grammar puts and/or/xor/implies in one left-recursive expression rule
  (alternative order gives precedence tiers, all left-assoc; mirrored in
  `fhir4ds/fhirpath/parser/FHIRPath.g4`). `false implies false implies false`
  = false (= `(false implies false) implies false`). CQL's separate
  `implicationExpression` right-recursion does NOT apply to FHIRPath — do not
  import CQL associativity assumptions here.
- Unqualified identifiers inside where()/select() resolve against `$this`
  (the item), not the resource root: `names.where(primary and t)` → [] because
  `t` → item.t = {} → `primary and {}` = {}.
- `not()` at root: focus = the resource itself (truthy non-boolean singleton
  per §4.5) → false. Bare `not(...)` with any nesting errors → wrapper NULL
  (function-form-only pin reconfirmed).
- `t.not(false)` (wrong arity) → is_valid=false; `not()` (0 args, implicit
  focus) → is_valid=true; consistent on both engines.
- `any()` is not a FHIRPath function (CQL-ism) — correctly unknown → empty.
- Observation (out of chunk): string-rhs `in` (`'hello' in s`) → true on both
  engines; spec does not define string membership; engines agree.

Conformance 2832/2832 held. Permanent parity guard:
`fhir4ds/fhirpath/duckdb/tests/integration/test_boolean_logic_parity.py`
(53 assertions green).

NOT A BUG pins: `not` is function-form only (`X.not()`); bare `not(true)`
is invalid grammar → empty, `fhirpath_is_valid`=false. Non-boolean singletons
are truthy through all boolean operators per the §4.5 FP-02 doctrine.
`xor` chains are left-associative: `true xor false xor true` → false.
Unequal non-empty comparisons are `false`, not empty: `(s='nope') and true`
→ false. The SQL macros in `fhirpath/duckdb/macros/logical.py` are legacy
CQL-adjacent surface, not the FHIRPath operator path; their `Implies` table
already matches §6.5.

<a id="K037"></a>

### FHIRPath §6.3 is/as chains + R4 instant fields — FP-15 EXPLORER launch (2026-08-18, spec-compliance campaign)

121-case dual-path probe + 2 drills (`.temp/qa/fp15_explorer2_2026_08_18/`).
Three fixes, one deferral; fhirpath tree 1918 passed, conformance 2832/2832 held.

- **Native infix is/as CHAIN defect (QA-001, HIGH, FIXED):** official
  FHIRPath.g4 rule `expression ('is' | 'as') typeSpecifier #typeExpression`
  is LEFT-RECURSIVE, so chains like `Patient as Resource is FHIR.Patient`,
  `Patient is Resource is Boolean`, and `A as T as U` are valid official
  syntax with LEFT associativity. Native `parser.cpp parseTypeExpression`
  consumed at most one typeSpecifier (single-shot `if`), yielding EMPTY for
  any chain while the Python fallback evaluated correctly. Fixed with a
  while-loop; extension rebuilt + redeployed (bundle AND user site-packages).
  DOCTRINE: when mirroring the ANTLR grammar in the hand-rolled
  recursive-descent parser, LEFT-RECURSIVE rules become LOOPS, not `if`s —
  audit other recursive grammar rules for the same flattening.
- **R4 instant-typed fields (QA-002/QA-003, MEDIUM, FIXED):** AuditEvent/
  Provenance.recorded and Meta.lastUpdated are FHIR `instant` (sibling of
  dateTime, not a supertype). `recorded` was typed string on both engines;
  `lastUpdated` was dateTime natively (a native/fallback parity diff).
  Fixed in evaluator.cpp fhirFieldType + models/r4/fhir_path_to_type.json +
  duckdb/fhir_model.py (all three curated copies, ARCH-002 doctrine). The
  fallback used SUFFIX keys (".recorded", ".lastUpdated") deliberately: they
  keep name-only semantics IDENTICAL to native fhirFieldType, so no parity
  break. Prefer suffix keys over per-resource keys when native lacks path
  awareness.
- **Per-path type gap (QA-004, LOW, DEFERRED):** ValueSet.url canonical,
  Condition.note.text markdown, Claim.total Money, Encounter.length Duration,
  Narrative.div xhtml all type-check as their base primitive on BOTH engines
  (parity holds). Native fhirFieldType is name-only and cannot express them;
  fixing only the fallback (which has per-path keys) violates dual-engine
  lockstep. Needs path-aware native field typing or the ARCH-002 single
  generated metadata source.
- NOT A BUG pins: `div` is a reserved keyword (integer division) — `text.div`
  is a syntax error; use `text.\`div\``. `(gender | id) is FHIR.string` EMPTY
  is correct (multi-item focus; §6.3 singleton rule). `contained is T` on
  multi-item contained is EMPTY for the same reason; use
  `contained.select($this is T)` or `ofType`. defineVariable expressions were
  rejected by the udf pattern precheck on BOTH engines (pre-existing, not §6.3).
- Regression tests: `test_type_parity.py` `*_fp15_explorer` (2 tests, 16 cases).

<a id="K038"></a>

### Architecture Drift Log — FP-15 HISTORIAN (2026-08-18)

- **ARCH-002 (open):** field-name→primitive-type knowledge exists in THREE
  curated copies that can drift independently: native `fhirFieldType`
  (extensions/fhirpath/src/fhirpath/evaluator.cpp),
  `fhir4ds/fhirpath/duckdb/fhir_model.py:_get_common_path_to_type_mappings`,
  and `fhir4ds/fhirpath/models/r4/fhir_path_to_type.json` (engine side).
  FP-15 HISTORIAN QA-002 was an instance (2 of 3 had `implicitRules: uri`;
  the engine JSON did not, so the fallback value-shape-inferred string).
  Consolidate to a single generated source when next touching model
  metadata; any new field-type entry must land in all three meanwhile.
- **ARCH-001 (bounded):** udf.py choice-assertion rescues are regex
  heuristics layered over the engine. FP-15 HISTORIAN applied
  guard-on-empty (op=`as` miss paths return None / defer to engine), so
  they can no longer clobber non-empty engine results; full deletion still
  awaits engine-side choice coverage for all CHOICE_TYPES fields.

<a id="K041"></a>

### FHIRPath FP-04 EXPLORER §5.2 audit (2026-08-17, spec-compliance campaign)

Third personality on §5.2 closed the FP-04 chunk: 62 dual-path
evaluations (probe at `~/src/fhir4ds/.temp/qa/fp04_explorer3_probe.py`),
ZERO parity diffs, ZERO spec violations, conformance 2832/2832 held, no
code changes. Final chunk tally: SKEPTIC 1 fix + 1 LOW INTENDED,
HISTORIAN clean, EXPLORER clean.

- NOT A BUG: defineVariable references use the `%name` environment
  variable form (see `test_filter_projection_parity.py`
  `a.where(defineVariable('leak', $this).exists()).select(%leak)`).
  Spec-ballot `$name` identifiers are rejected by the pattern validator on
  both the native and fallback surfaces (consistent INTENDED). `%name`
  evaluates once at its definition context —
  `name.defineVariable('f', family).where(%f = 'Chalmers')` → empty is
  correct because `%f` is the 2-element family collection vs a singleton
  (§6.1 equality).
- NOT A BUG: `%` is not a FHIRPath arithmetic operator (`mod` is).
  Expressions using `%` parse leniently to empty on both engines at the
  UDF boundary (parity holds; the core Python parser rejects them).
- Verified-clean (do not "fix"): repeat() termination on
  self-referential fixpoints — `repeat($this)`, constant projections
  (`id.repeat('x')` → [p1,x]), ping-pong navigation
  (`repeat(given | family | $this.given)`) — all dedup-terminate via the
  `=` operator; cyclic objects cannot cross the JSON SQL UDF boundary, so
  semantic-equality dedup is the sole termination guarantee and it holds.
  ofType unknown type names (`BogusType`, `Collections`) → empty on both
  engines (the Python fallback logs "Unknown type", native is silent —
  parity is defined at the UDF output boundary, not the log).
- Probe-harness doctrine (from this launch's false positives): dual-path
  parity must compare a native-extension connection against a forced
  Python-fallback connection (`duckdb.__version__ =
  "0.0.0-forced-python-fallback"` + `register_fhirpath(con)`), both
  queried through `SELECT fhirpath(?, ?)`. Comparing native UDF output
  (JSON-serialized) against raw `fhir4ds.fhirpath.evaluate()` output
  produces phantom failures (['3'] vs [3], syntax strictness deltas).

<a id="K043"></a>

### FHIRPath FP-03 EXPLORER existence audit (2026-08-17, spec-compliance campaign)

Third personality on §5.1 Existence (150 fresh dual-path probe cases in
`~/src/fhir4ds/.temp/qa/fp03_explorer_2026_08_17/`): ZERO parity diffs,
ZERO new spec violations; no code changes; conformance 2832/2832 held.

- Adversarial chaining battery: §5.1 outputs feeding `not()`, `and`/`or`
  (infix), `convertsToInteger()`, `trace()`, `first()`, `iif()`,
  self-chains (`distinct().distinct()`, `count().count()`,
  `isDistinct().isDistinct()`, `empty().empty()`) — all correct in both
  engines.
- distinct()/isDistinct() on nested lists, identical `contained` resources,
  key-order-different JSON objects, mixed-type collections
  (`1|1.0|'1'|true` → 3 distinct) — deep equality is parity-correct.
- subsetOf/supersetOf with self, partial coverage, boolean/Integer `other`
  arguments (`supersetOf(nums.count())`), quantity literals, and
  derived-unit members (`180 'cm' | 1.8 'm'` → 1 distinct) — all clean.
- count() keeps navigation duplicates (qtys.count()=2 vs distinct=1),
  `|` dedups at construction, combine() correct, JSON-null array elements
  skipped; `{}.count()`=0, `{}.empty()`=true, `{}.isDistinct()`=true.
- Null propagation: `n.empty()` true for null value, `n.empty().empty()`
  false, nulls inside all/exists criteria behave as not-true — uniform.
- NOT A BUG (grammar): dotted `X.and(Y)` / `X.or(Y)` / `X.xor(Y)` are
  INVALID FHIRPath — `and`/`or`/`xor` are reserved infix keyword operators,
  not invocable function names. Both engines return empty + is_valid=False;
  the infix `X and Y` form evaluates correctly. `.not()` IS a function.
- Criteria-singleton convention (shared, coherent with the spec's
  `exists(c) ≡ where(c).exists()` shorthand): non-Boolean multi-item
  criteria (`nums.exists(nums)`) evaluate as not-true → false, never error.

<a id="K044"></a>

### FHIRPath FP-03 HISTORIAN existence audit (2026-08-17, spec-compliance campaign)

Second personality on §5.1 Existence (141 fresh dual-path probe cases in
`~/src/fhir4ds/.temp/qa/fp03_historian_2026_08_17/`): ZERO parity diffs,
ZERO new spec violations; no code changes; conformance 2832/2832 held.

- Both SKEPTIC fixes re-verified spec-correct and regression-free (8
  neighbor variants of the criteria type-error doctrine and the time-string
  ordering convention).
- Cross-chunk seam verified clean: every equality rule landed by FP-01
  (calendar keywords: `1 month subsetOf (30 days|7 days)` true, `1 year |
  365 days` → 1 distinct, `1 month | 1 'mo'` stays 2 per the fixture-pinned
  empty equality) and FP-02 (derived units `1 'kJ' | 1000 'J'` → 1;
  exponent merge `1 'm2/m' | 1 'm'` → 1; `12 'cm2' / 3 'cm' subsetOf
  4 'cm'` true) flows through subsetOf/supersetOf/distinct/isDistinct
  identically in both engines. §5.1 has no membership code path that
  bypasses the shared `=` helper.
- Equality-EMPTY members behave uniformly as "not a member / still
  distinct" (offset temperatures, incompatible quantity dimensions,
  partial temporal precision) — do not "fix" these to errors.
- `(1 | 1 '1')` dedups via distinct() (Integer = Quantity('1') is true);
  `(1 'cm' | 1)` correctly does NOT (different values).
- Documented shared conventions re-confirmed (do not "fix"): prefix
  `not (...)` inside criteria → empty (unary `not` is not FHIRPath
  grammar; use `.not()`); bare root paths inside criteria resolve against
  `$this`, not the resource root, so `nums.exists($this = nums.count())`
  is false.

<a id="K046"></a>

### FHIRPath FP-02 HISTORIAN operator audit (2026-08-16, spec-compliance campaign)

Fresh HISTORIAN audit of §4.2–§4.5 (158 dual-path probe cases grounded in the
N1 normative HTML fetched from hl7.org/fhirpath/N1 — separating N1-pinned
examples from continuous/STU-only text — plus official R4 fixture checks).
All 4 FP-02 SKEPTIC fixes re-verified intact and regression-free. Four new
MEDIUM findings, ALL RESOLVED in iteration 1 (both engines; extension rebuilt
and redeployed):

- **QA-001 (parity): native `+`/`-` missed the Integer/Decimal→Quantity('1')
  implicit conversion.** `2 + 2 '1'` → native empty vs fallback `4 '1'` (while
  `2 * 2 '1'` worked natively). Fix: evaluator.cpp wraps the numeric operand
  via the existing `numericValueAsUnitQuantity()` before the Quantity±Quantity
  block; math.py's four wrap sites unified to the canonical quoted unit
  `"'1'"` (the unquoted form rendered `4 1`).
- **QA-002 (N1 §6.6.1/§6.6.2/§6.6.3): quantity arithmetic composed in
  BASE-unit space.** `12 'cm' * 3 'cm'` → `0.0036 'm2'` vs N1 `36 'cm2'`;
  `12 'cm2' / 3 'cm'` → `0.04 'm'` (spec: `4.0 'cm'`); `3 'm' + 3 'cm'` →
  `3.03 'm'` (spec: `303 'cm'`). Fix: compose in OPERAND unit space — merge
  raw operand term-exponents, operate on operand values; mixed prefixes keep
  the ratio in the unit (`0.1 'cm/mm'` with `= 1` still true via base
  reduction; fixture testQuantity9 unaffected). Addition renders in the
  most-granular operand unit (smaller base factor; ties prefer the canonical
  operand so `1 'm2/m' + 1 'm'` stays `2 'm'`). Bonus: calendar additions now
  match the continuous build verbatim (`1 'wk' + 2 days // 9 days`).
  GOTCHA: `fhir4ds/fhirpath/engine/invocations/math.py` defines the FHIRPath
  `abs` function — the builtin `abs` is shadowed module-wide; use an inline
  magnitude helper there.
- **QA-003 (N1 §6.2): calendar week/day/time keyword vs UCUM ORDERING was
  empty while equality worked** (`1 day = 24 'h'` true but `1 day > 23 'h'`
  empty; `1 month > 29 'd'` true but `1 week > 6 'd'` empty) — the 4th
  instance of the equality/ordering conversion-surface family. Fix: both
  guards (`FP_Quantity.compare()` / `isMixedCalendarUcumDurationAboveSeconds`)
  exempt any pair inside the week/day/time set (exact seconds); year/month
  keyword-vs-'a'/'mo' pairs stay empty (fixture-pinned). `1 week > 1 'wk'` →
  false (equal), consistent with fixture testQuantity6 `7 days = 1 'wk'` true.
- **QA-004 (N1 §6.1.1): derived UCUM units were absent from the conversion
  tables** (`1 'kJ' = 1000 'J'`, `1 'J' = 1 'kg.m2/s2'`, `1 'N.m' = 1 'J'`
  all empty). Fix: curated J/kJ, N/kN, W/kW/mW, A/mA, V/kV/mV entries in
  nodes.py plus a FHIRPath-LOCAL `FhirpathDerivedUnitTable()` in evaluator.cpp
  (shared ucum_units.hpp untouched, CQL extension not rebuilt), and the
  multi-term reduction now expands term bases recursively. Base-form
  spellings MUST match the sorted renderer ('g.m2/s2', 'g.m2/A.s3' — V has A
  in the DENOMINATOR). Known remaining gap: Pa stays its own base dimension
  (shared-table constraint), so `1 'Pa' * 1 'm2' = 1 'N'` remains empty until
  both extensions are rebuilt together.

§4.5 singleton-evaluation branch question RESOLVED as INTENDED (spec iif
examples `iif(1/0/'hi', ...)` → then-branch; conversion table makes
Integer/String→Boolean EXPLICIT so branch 2 "single node → true" always
applies). Verified clean: is/as walk (System.* specifiers, temporal literals,
`as` type-assertion no-conversion), `nums = 1` → false (§6.1.1 count
mismatch), `23 = 23 '1'` → true, continuous-build-only divergences documented
(`12 day * 45 'm'` → `540 'day.m'` N1-defensible; `1 year + 12 'mo'` →
`24 'mo'` vs continuous empty; `60 / 1 's'` renders '1/s' vs continuous '/s').

**ENVIRONMENT TRAP:** running probes as `python3 .temp/qa/<dir>/probe.py`
resolves `import fhir4ds` from the STALE site-packages copy (script dir is
sys.path[0], not the cwd) while the native extension there is current —
producing phantom "fallback lost the fix" parity failures. Always run
dual-path probes with `PYTHONPATH=~/src/fhir4ds`.

<a id="K048"></a>

### FHIRPath §6.4 Collections: |, in, contains

**Verified CLEAN in FP-16 SKEPTIC iter 1 (2026-06-29).** A 148-case
hypothesis-driven probe across 5 rounds (53 + 29 is_valid + 37 + 29 cases)
targeting all 8 orchestrator-briefed §6.4 bug classes produced 0 new
non-terminal CRITICAL/HIGH/MEDIUM issues. The §6.4 surface is well-
hardened across native C++ and Python fallback paths. Coverage:
empty handling (10 cases), multi-item needle (4 cases), mixed-type
membership (9 cases), Quantity cross-unit membership (7 cases incl.
FP-13 HISTORIAN offset-temperature carry-over re-verified:
`0 'Cel' in (32 '[degF]' | 100 '[degF]')` → false in both backends
because equality returns empty per the offset-temperature guard, and
"empty equality" means "not a member" per §6.4.2 definition),
Date/DateTime/Time precision-aware membership (4 cases), ResourceNode
unwrap (5 cases), union dedup semantic equality (10 cases — `(1 | 1.0).count() = 1`,
`(1 'g' | 1000 'mg').count() = 1`, `({} | 1).count() = 1`), union
order unspecified but dedup correct (4 cases), plus 37 pathological
stress cases (Unicode/emoji, 1000-item collections, polymorphic
choice-types, nested unions, iif needles, resource-typed collections)
and 29 final edge cases (Decimal precision 1.0 vs 1.00000, singleton
Date/Time equality with Z/no-tz variants, composed where() filters,
negation interaction, subtree identity). The `fhirpath_is_valid`
precheck `_has_invalid_membership_literal_unions` (udf.py:929-950)
correctly detects statically-known multi-item needles
(`(1 | 2) in ...` → `is_valid=false`) in 29/29 cases. All 8
pre-test SKEPTIC hypotheses (H1-H8) empirically REJECTED.
Implementation cross-check: Python `fhir4ds/fhirpath/engine/invocations/
collections.py:336-367` (`contains_impl`/`contains`/`inn`) and
`combining.py:9-10` (`union_op`); native `extensions/fhirpath/src/
fhirpath/evaluator.cpp:7305-7332` (`in`/`contains` in `evalBinaryOp`)
and `6521-6540` (`fn_union`). Both backends correctly implement
spec-mandated empty-collection semantics, multi-item needle rejection,
and equality-based dedup/membership. No source changes, no new
regression tests (surface already spec-compliant), no native C++
rebuild. Full conformance 2822/2822 unchanged. Probes:
`~/src/fhir4ds/.temp/qa/fp16_skeptic_2026_06_29/probe{,2,3,4,5}.py`.

<a id="K054"></a>

### FP-06 spec-compliance SKEPTIC rerun doctrine pins (2026-08-17)

Fresh §5.5.1–§5.5.3 dual-path audit (209 cases, probe
`~/src/fhir4ds/.temp/qa/fp06_skeptic_2026_08_17/`): zero parity diffs, zero
spec violations, conformance 2832/2832, no code changes. Two NOT A BUG pins:

- `convertsToInteger('2147483648')` → **false** in BOTH engines (QA-001, LOW
  INTENDED): a string outside the 32-bit Integer range is not convertible —
  Integer-range semantics govern over the prose-literal `(\+|-)?\d+`-only
  reading, consistent with `toInteger` returning empty for the same input. No
  official fixture pins overflow strings. Do not "fix" to regex-only true.
- `iif('non boolean criteria', ...)` → execution error in the strict core
  (fixture testIif6 `invalid="execution"`), and non-Boolean singleton criteria
  follow the §4.5 singleton doctrine at the DuckDB wrapper boundary (QA-002,
  LOW INTENDED; re-confirms the FP-02 HISTORIAN strict-mode branching doctrine).
  Verified: `iif` is lazy in both engines (`iif(false,1/0,'safe')` → 'safe',
  `iif(true,'safe',1/0)` → 'safe').

<a id="K056"></a>

### FP-06 EXPLORER rerun fix (2026-08-17)

Third personality on §5.5.1–§5.5.3 (100 dual-path adversarial chaining
cases, probe `~/src/fhir4ds/.temp/qa/fp06_explorer3_2026_08_17/`):

- **Fallback `iif_macro` hid criterion-defined defineVariable variables
  (QA-001, MEDIUM, FIXED)**: the FP-06 HISTORIAN fix snapshot/restored
  `ctx['vars']` around the criterion, so
  `iif(defineVariable('dc',1).select(true), %dc, 0)` → empty in the
  fallback vs `1` natively. Native `fn_iif` (evaluator.cpp:7169) evaluates
  the criterion in the expression's MAIN scope: criterion-defined variables
  persist for the remainder of the whole expression (true/false/empty
  criteria alike) while branch-defined variables stay branch-scoped — per
  §5.2.9 "available for the remainder of the expression". `iif_macro`
  now follows the same contract; Python-only, no extension rebuild.
  Regression: cases appended to
  `test_conversion_parity.py::test_integer_conversion_trailing_newline_and_iif_scope_parity_fp06_historian`.
- **JSON-`null` root resource parity (QA-002, LOW, DEFERRED)**: Python core
  `util.arraify(None)` → empty collection vs native singleton-null root —
  observable only when a root-chained function's implicit focus is the
  resource (`fhirpath('null', "defineVariable('x',1).select(%x)")` →
  native `['1']`, fallback `[]`). Spec silent, no fixture pins it; mapping
  null→`{}` in the wrapper fixes 8/9 probes but `type().name` still
  diverges (`''` vs `'Object'`). Needs a root-context null-semantics
  decision; do not paper over with a partial wrapper mapping.
- Verified clean: conversions inside `$this`/`$index` iteration,
  iif-in-repeat fixpoints, Quantity conversions, `toBoolean` of
  `'tRuE'`/`'1'`/`'yes'` (N1 possible-representations table;
  `1.convertsToBoolean()`→true fixture-pinned), Unicode digit rejection,
  multi-item criterion errors, conversion-fed arithmetic chains.

<a id="K058"></a>

### FP-07 HISTORIAN confirmation (2026-08-17): §5.5.4–§5.5.6 clean; chunk closed

Second personality on Date/DateTime/Decimal conversion (107 fresh dual-path
cases, probe `~/src/fhir4ds/.temp/qa/fp07_historian_2026_08_17/probe.py`):
zero parity diffs, zero spec violations, conformance 2832/2832 held, no code
changes. The SKEPTIC `longDecimalStringRegex` `\Z` fix re-verified
regression-free (`'5L\n'` → empty both engines; `'-5L'`/`'+5L'` ok;
`'5.5L'`/`'5l'`/`'5LL'` rejected identically). Newly verified-clean seams (do
not "fix"): resource-field-driven conversion on model-typed JSON fields
(`birthDate.toDate()/.toDateTime()`; instant `issued.toDateTime()` keeps
`.123+10:00`; partial `effectiveDateTime: "2015"` → `2015T`); JSON
real/integer/boolean primitives through toDecimal with exact text
(`valueDecimal: 0.1`); calendar-range rejection (non-leap `2015-02-29` vs
leap `2016`/`2000` vs `1900`; `0000`; 5-digit years; Apr 31; hour 24;
minute/second 60; leap-second `:60` spellings; offset `+14:01` vs `+14:00`;
offset-seconds form rejected); whitespace/CR/tab/Unicode-digit rejection
identical in both engines (`'-0'` → `-0.0` parity); conversions chained
through `where()`/`select()`/`iif()`, `toDate().toDateTime()` roundtrip →
`2015-02-04T`, and toDecimal-fed arithmetic; is_valid classification
consistent for wrong-type fmt args and arity forms.

<a id="K059"></a>

### FP-07 EXPLORER fix (2026-08-17): fallback temporal arithmetic must

