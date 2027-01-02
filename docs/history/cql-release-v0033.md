# cql — release v0.0.33 record

## 2026-12-31 — evolution FIX, Remediation Engineer C (terminology; Domain 12)

All in `fhir4ds/cql/terminology/`, no native half. Tests: `fhir4ds/cql/tests/unit/terminology/test_qa_v0033_d12_parity.py` (recorded medterm4ds 0.0.18 payloads, no database, no server).

| id | root cause | fix |
|---|---|---|
| QA-D12-001 (HIGH) | `InProcessTerminologyEndpoint._expand_locked` never read the `$expand` payload's `total` / `valueset-toocostly` marker; only the intensional sibling did, so a depth-limited answer read as the whole ValueSet | `expansion_truncation(payload)` → `_note_truncated` on `expand` (same flag, counter and INCOMPLETE warning as HTTP) |
| QA-D12-004 | `endpoint.expansion_truncation` read only a top-level `valueString`; medterm4ds writes `valueBoolean` + a nested `extension[url=reason].valueString`; no text gave "too costly: too costly" | nested reason text is read; no text gives "too costly" |
| QA-D12-005 | `_expand_locked` did not reset `last_expansion_truncated` | reset on entry (as HTTP and the intensional sibling) |
| QA-D12-003 | HTTP `search_batch` (2+ queries) caught every exception from a future | `TerminologyCapabilityError` re-raised (ADR 0007) |
| QA-D12-007 | httpx's `UnicodeEncodeError` for a lone surrogate escaped raw and counted toward the breaker | raised as `TerminologyCapabilityError … from exc`, no count (the in-process behaviour) |
| QA-D12-006 | each adapter had its own item rule and claimed parity with the other | one rule, `endpoint.coderef_from_item`, plus `system_mappings.normalize_system_url`, used by both transports |
| QA-D12-002 (test) | the ML guard asserted the module's absence from the session, but the plugin collects `MLItem` proxies into it | `isolation_verdict`: proxies only, child verdicts for what this process ran, `torch` absent; negative inner-project test proves it fires under `--ml-in-process` |

Spec: FHIR R4 `valueset-operation-expand.html` ("Limited Expansion"), `extension-valueset-toocostly.html`, `extensibility.html` (nested extensions); FHIR R4 `ValueSet.expansion.contains.code` / `CodeSystem.code` 1..1 `code`; ADR 0007; `errors.py` ("do NOT catch this one into a WARNING + empty result").

## 2026-12-31 — FIX phase, Engineer J (quantity): a unit is a dimension plus an exact factor

Evolution findings QA-D22-001/002/003/006/010/011, QA-D03-003, REV1A-002/003, QA-D07-004/005/007/008 on the
default desktop path. Native halves pending the orchestrator's rebuild of the cql bundle.

| id | root cause | fix |
|---|---|---|
| QA-D22-001/003, QA-D03-003 (HIGH/MEDIUM) | `units_compatible()` compared base-unit STRINGS of a flat table, so any unit it did not list by name (`ng`, `t`, `cL`, `ks`, `g/L`, `ug/mL`, `kcal`, `cm3`, `yr`, `degC`) was "incompatible": null for add, mod, div, compare, convert; `1 'g' / 1 'ng'` fell to the compound `g/ng` | `_resolve_ucum_unit` (Python) / `resolve_ucum_unit` (C++): dimension + exact `num/den*10^exp10` factor, commensurable = same dimension, every cross-unit operator scales through the table first |
| QA-D22-002/006 (HIGH/MEDIUM) | `~` rounded in the most granular unit (native: base units; Python: LHS unit; durations: days), where `10 mm` and `2 cm` both round to 0.01 m and `60 's'` and `2 'min'` both to 0.0007 d | least granular unit (§Equivalent), rounding on the shortest round-trip text half away from zero on both engines |
| QA-D22-010/011 (LOW) | native `a` = 365.2425 d; Python kept pint's `mmHg` = 133.322387415 Pa because the redefinition raised every time | UCUM values in the atom table (`a` = 365.25 d, `mo` = a/12, `mm[Hg]` = 133.322 Pa); the dead `define()` removed |
| REV1A-002, QA-D07-005 | `scale_units_times_factor` range-checked only the `quotient > 0` / `< 0` branches; a factor below 1e9 leaves `quotient == 0` | `extra` is checked when `quotient == 0`; `max 'a' mod 1 's'` is null natively like Python |
| REV1A-003, QA-D07-004 | Python `quantityTruncatedDivide` returned a 21-digit quotient where the C++ twin nulls | same threshold `abs(quotient) > MAX_UNITS // 10**8` -> null |
| QA-D07-007 (MEDIUM) | the system-less branch of `in_valueset` scanned the whole value set per call | per-URL index `code -> (systems, empty-system entry)`, memoized with the normalized set |
| QA-D07-001 (HIGH) | the translator lowers a static literal list to the per-row `CQLListContainsEq` macro (`_operators.py::_list_contains_call`) | NEEDS_CONTEXT (translator owner): lower plain primitive literal lists to `IN (...)`; measured 0.63 s -> 0.012 s at N=10, 2,000 rows |
| QA-D07-008 (LOW) | `udf/math.py::mathPower` logs one WARNING per unrepresentable row | NEEDS_CONTEXT (`udf/math.py` owner) |

Spec: CQL 1.5 §Add / §Equal / §Greater ("the dimensions of each quantity must be the same, but not necessarily
the unit"), §Equivalent ("convert to the least granular unit"), §Divide, §Modulo / §TruncatedDivide,
§ConvertQuantity ("according to the conversion specified by UCUM"); UCUM tables (`a` = 365.25 d, `mo` = a/12,
`[mm_Hg]` = 133.322 Pa). Test: `fhir4ds/cql/duckdb/tests/integration/test_quantity_ucum_units_parity.py`.

## 2026-12-31 — FIX phase, engineer K (translator)

QA-D03-002/REV1B-001 (Long negative exponent → Decimal), QA-D03-001/D04-002/D03-005 (kind-aware
interval-membership routing to `intervalContains`), QA-D03-008 (+D04-005: parameter DateTime bound
as CQL text), QA-D09-001 translator half (named age define lowers like the inline form; Decimal
operands in `cqlUncertain*` asked to J2), QA-D04-004 (`System.Quantity` instance value typed),
QA-D07-002/003 (expand point-type guard, 10,000-point refusal, typed `per`), QA-D03-007 (`as`
precedence), REV1B-005/008. Three-surface pins: `test_v0033_translator2_parity.py`; DQM pin
`test_qa_v0033_d09_age_arithmetic.py`. Runtime nulls for a coarser point wait on J2's native
`intervalContains` rebuild (strict guards in `PENDING_INTERVAL_KIND`). Handoff:
`../../fhir4ds-private/docs/prompts/.ai_loop/engineer_handoff_translator2.md`.

## 2026-12-31 — FIX phase, round 2, engineer R2 (cql_round2)

QA-D07-001 (static literal list -> constant `IN` list), QA-D09-001 engine half (Decimal operands in the
uncertainty helpers, both engines), QA-D07-002 engine side (run-time expand overflow refused), QA-D07-008
(`mathPower` logs once per distinct message and process), REV1B-004/007 (hygiene), K's observation
(an included library's function without a loader is now a typed `TranslationError`; the documented
include paths were already fine). Bench (2,000 observation rows, `O.status in {N literals}`, native
desktop, real translator): N=10 0.232 s / 263 MB -> 0.010 s / 201 MB; N=100 1.758 s / 559 MB -> 0.008 s /
201 MB; N=300 4.783 s / 1153 MB -> 0.014 s / 209 MB; N=1000 1547.8 s / 7333 MB -> 0.011 s / 204 MB.
Tests: `test_v0033_static_list_membership_parity.py`, `test_v0033_expand_limit_parity.py` (new),
`test_v0033_translator2_parity.py` (its four duplicated blocks removed, Decimal cells added),
`test_qa_v0033_d09_age_arithmetic.py` (python_only surface). Native halves pending the cql bundle
rebuild: the Decimal uncertainty helpers and the expand refusal (strict claims in the tests).
Handoff: `../../fhir4ds-private/docs/prompts/.ai_loop/engineer_handoff_cql_round2.md`.

## 2027-01-01 — FIX phase, engineer W (wasm_narrowing): the uncertain product never narrows to int64

The emscripten/clang WASM build of the cql extension refused `cql_extension.cpp` (`std::vector<int64_t>
products = {a->low * b->low, …}` in `CqlUncertainMultiplyFunc`): the §22.21 endpoints became `__int128`
counts of 1e-8 units in round 2, and a braced initializer may not narrow them. GCC had accepted the same
line for the native bundles, so the product was silently truncated there. Fix: the four endpoint products
go through `cql::uncertain_multiply` and stay `__int128` end to end; a product past the Decimal range is
NULL, as Python `_uncertain_arithmetic`. Pin: the seven `interval-multiply-*` cells of
`test_v0033_translator2_parity.py` (three surfaces; the native ones are strict claims until the rebuild).
Handoff: `../../fhir4ds-private/docs/prompts/.ai_loop/engineer_handoff_wasm_narrowing.md`.

## Post-rebuild round (Engineer P, 2027-01-01)

- POST-REBUILD-001: the first v0.0.33 bundle segfaulted on every Quantity comparison in the
  week/day/hour/minute/second family (`1 millisecond = 1 'ms'` killed `run_cql.py`).
  `compare_cql_duration_quantities` walked a `nullptr`-terminated `const char *variable[]` with a
  range-`for`; `code1 == nullptr` is `std::string::compare(nullptr)`. Sentinel removed; 90 corpus
  unit strings × `=`, `+`, `convert` run in child processes on both slots: 0 crashes;
  `CqlComparisonOperatorsTest.xml` 345/345, `CqlArithmeticFunctionsTest.xml` 338/338; gate 2591/2591.
- Every native "pending rebuild" claim of the round is a plain passing assertion on both slots
  (QA-D09-001, QA-D07-002, QA-D22-*, QA-D03-003, REV1A-001/REV1B-003, QA-D04-001, QA-D07-005).
- `test_list_part2_parity.py` DateTime second-vs-millisecond controls re-pinned to the §Equal
  combined precision (contains / properly included in / list equality / `~contains` true);
  `test_interval_part1_parity.py` routes a non-static temporal point through `intervalContains`
  (QA-D03-001, §9.11 / §5.6).

## 2027-01-01 — FIX phase, round 3 (second code review), engineer Q1 ("cql_r3")

Spec decision for `expand` without `per` (CQL 1.5 §9.10): "If the per argument is null, a per value will be
constructed based on the coarsest precision of the boundaries of the intervals in the input set."
The engines' Time default was the HOUR at every precision (`Interval[@T00:00:00.000, @T00:00:02.000]`
answered one element); `DefaultTimeExpandUnit` (C++) and `_expand_time` (Python) now derive one unit of
the coarsest written precision of the two bounds. A mixed Decimal/Integer interval has the Decimal point
type (Integer promotes), so the Decimal rule applies on both engines instead of `[]`.

- REV2B-001: `expand({Interval[Coalesce(1, 2), 2000000]})` took the UNcapped `generate_series` (2,000,000
  intervals); a non-static Integer/Long bound now takes the engines' bounded `expand1` (typed refusal).
- REV2B-004: an `Interval<DateTime>` parameter bound written as CQL DateTime text flows verbatim; the
  TIMESTAMP cast threw `ConversionException` for `@2024-01-01T`. `test_v0033_translator2_parity.py`'s
  `assert "replace(" in sql` shape pin (P's file) no longer holds for that SQL and must be dropped.
- REV2B-005: the dead `as` arm of `parse_type_expression` is removed; `1 + 2 as Integer` parses as
  `1 + (2 as Integer)` (CQL 1.5 grammar `castExpressionTerm`), a breaking change listed in the release
  notes. `X is T as U` is not grammatical and now fails to parse.
- REV2A-001: native year/month `~` converts to DAYS before the decimal equivalence (Python's table);
  `1 'mo' ~ 30.4375 'd'` is true on both engines.
- REV2A-003: `resolve_ucum_unit` returns by value (the cache clear at 8192 entries dangled a reference).
- REV2A-004: the two `ucum_units.hpp` copies carry the same UCUM `a`/`mo` values; both rule lines corrected.
- REV2A-002: `degC`/`Cel` sums in the left unit on Python. REV2A-005/006/007: error hygiene at the range
  edges (31-digit equivalence, `-0` transport text, year-0001 offsets: elapsed time without a UTC
  spelling, expand NULL outside years 1..9999, four-digit years). REV2A-010: no sentinel arrays left.
- Known, unchanged: the native legacy affine path answers `5 'Cel' + 273.15 'K'` = `5.0 'Cel'` (raw
  magnitudes, sentinel factors) where Python answers null; a follow-up, not this round.

Pins: `fhir4ds/cql/duckdb/tests/integration/test_v0033_r3_review_parity.py` (three surfaces; native
halves are strict claims until the cql bundle rebuild). Handoff:
`../../fhir4ds-private/docs/prompts/.ai_loop/engineer_handoff_cql_r3.md`.

- 2027-01-01 final markers (Engineer Z, bundles from `e217f4e2c9f`): the 40 strict `_pending_native` cells of
  `test_v0033_r3_review_parity.py` are plain assertions (38 pass natively on both slots); the four REV2B-004 cells of
  `test_v0033_translator2_parity.py` are re-pinned (`start of "MP" + 5 hours` = `2024-01-01T05:00:00.000`, §6.2 Add keeps
  the operand precision). ONE residual, left red: native `expand1([Interval[@0001-01-01T00:30:00+05:00,
  @0001-01-01T01:00:00Z]])` answers `[]` where Python and native `expand_points` answer NULL — `ExpandIntervalListJson`
  (`cql_extension.cpp:3045-3048`) swallows the REV2A-007 NullOpt. Pending a C++ fix and rebuild.

## 2027-01-01 — FIX phase, engineer Y ("expand_list_null"): a NULL expansion is never a skipped element

- REV2A-007 residual (list form): `ExpandIntervalListJson` (`extensions/cql/src/cql_extension.cpp`) hit `continue` on
  every NullOpt from `ExpandIntervalUnits`, so `expand1([Interval[@0001-01-01T00:30:00+05:00, @0001-01-01T01:00:00Z]])`
  answered `[]` (and a multi-element list dropped that element) where Python and the native point form answer NULL.
  Reproduced on both slots (1.5.6 and 2.0.1 bundles from `e217f4e2c9f`).
- Fix: a null-bound ELEMENT is skipped before any expansion (CQL 1.5 §9 Expand "If the list of intervals contains
  nulls, they will be excluded", the order of Python `_expand_impl`); every other NullOpt (the §1.7 range check, a
  non-positive or non-finite step, a bound not of the point type) is a NULL scalar, the contract of
  `ExpandIntervalPointsJson`. The empty `std::vector` branches (per of another point type, low past high, open null
  bound on the point path) are the legitimately EMPTY expansions and still contribute nothing.
- Audit of the neighbouring scalars: `ExpandPoints1Func` / `ExpandPointsFunc` / `ExpandListInternal` turn a NullOpt
  into NULL (clean); `CollapseIntervalsFunc` / `CollapseIntervalsPerFunc` consume each NullOpt as a decision (no
  successor → the high bound decides; empty input → `[]`), nothing is swallowed (clean). No other caller of
  `ExpandIntervalUnits`.
- Pins: `test_expand_of_a_year_one_interval_in_year_zero_is_null[list]`,
  `test_expand_of_a_year_zero_element_is_null` (both orders) and `test_a_null_bound_element_of_a_list_is_excluded_whatever_the_bracket`
  in `test_v0033_r3_review_parity.py`; the list cells are `_pending_native` until the rebuild.

## SQL inflation of the CMS0334 profile query (Remediation Engineer V, 2027-01-01)

`fhir4ds/profile/tests/test_bottleneck.py` failed on `release/v0.0.33`: the profiler's statement for
CMS0334 was 631,461 bytes (`origin/dev`: 127,810). Cause: the static-list `IN` lowering (QA-D07-001)
emits `typeof(x)`, which `ordered_lookups.py::_LOOKUP_FUNCTIONS` did not list, so `_safe_expression`
refused every lookup whose predicate carried `X.status in {'final', 'amended', 'corrected'}`;
`rank_repeated_lookups` then promoted none of the five lookups of "Singleton Delivery Encounters At 37
Plus Weeks Gravida 1 Parity 0, No Previous Births" and they were inlined per use (128 copies of one
~1 kB subquery; the CTE went from 3,395 to 523,860 bytes). Not the kind-aware interval routing: the
`intervalContains` count rose only because of that inlining. Fix: `typeof` joins the allowlist (a
deterministic type test). After: 130,129 bytes (+1.8% on dev, the genuine v0.0.33 lowering changes).
Pins: `test_ranked_ordered_lookups.py::test_a_lookup_filtered_by_the_static_list_in_shape_is_still_ranked`
and a `< 141_000` bytes pin with a `_ordered_lookup_` presence check in `test_bottleneck.py`.
- 2027-01-01 final markers closed (Engineer Z, bundles from `4bfccc81aeb`): `ExpandIntervalListJson` propagates the NULL of a
  year-zero evaluation-zone expansion, so the last six `_pending_native` cells of `test_v0033_r3_review_parity.py` are plain
  assertions (file: 170 passed on each slot). Focused CQL set on 1.5.6: 2855 passed, 0 failed, 28 xfailed (all pre-existing);
  FHIRPath five files: 595 passed, 0 xfailed. Nothing in the v0.0.33 parity files is pending a rebuild.
  Same set on 2.0.1: CQL 2855 passed, 0 failed, 28 xfailed; FHIRPath 595 passed, 0 xfailed. Both slots identical.

## 2027-01-01 final sweep regressions (Remediation Engineer R "sweep_regressions")

- CMS871 did not bind ("JSON structure must be a constant"): the list-of-intervals `expand` overloads
  handed list consumers a run-time `CASE` structure. `_coerce_json_list_source` now parses `expand` /
  `expand1` with the constant `["VARCHAR"]` (intervals, like collapse), a mixed static/run-time Integer
  bound takes the bounded `expand1`, and a run-time Integer interval is written through an inverted-bounds
  `CASE` (`Interval[1, 0]` is null, expands to `[]`). `test_v0033_expand_list_structure_parity.py`
  (18 cells, three surfaces). DQM with the real runner: QI-Core 47/47, US-Core 74/74; CMS871 and CMS1017
  100 % on both, `digest_normalised` per column identical to the dev report.
- Native `type()` answered an empty name for an object the model does not name (fhirpath evaluator;
  ViewDefinition `type().name` guard) and native `collapse` stopped merging meeting Integer intervals
  (Tier A `[cql]`, `IntegerIntervalCollapse2/3`): both fixed in C++, pending the rebuild.
- Stale pins re-pinned with their citation: `Sum` over an age that reads NOW (date-dependent),
  the dedup per-volume key at scale 8, the mixed-awareness `hoursBetween` / `differenceInHours`
  (QA-D22-004), and the ratio `~` divergence, which is an agreement now.
- `quantityConvert`: a pint Quantity target of magnitude 1 is UCUM's reciprocal `1/<unit>` spelling
  (`1/L`), not "a number" — per-volume display units (`1 / microliter`) converted to NULL.
