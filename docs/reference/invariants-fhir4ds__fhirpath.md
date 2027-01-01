# Invariants and doctrine — fhir4ds/fhirpath

Rules and verified doctrine for this area, moved verbatim from the repository root
`AGENTS.md` (2026-Q2 architecture audit and later notes). Each entry keeps its
original id so it can be cited (`S012`, `K018`). Not auto-loaded into any agent's context.

| id | title | status |
|---|---|---|---|
| K001 | Error Hierarchy | resolved |
| K015 | FHIRPath Collection Equality and DuckDB Wrapper Resilience | resolved |
| K020 | FHIRPath String Literal Unicode Escapes | resolved |
| K022 | FHIRPath Empty Literal Operators and Singleton Boolean Evaluation | resolved |
| K023 | FHIRPath Existence Functions Must Reuse Equality Semantics | resolved |
| K024 | FHIRPath `repeat()` Must De-Duplicate Projection Results Only | resolved |
| K026 | FHIRPath §9-§12 Environment/Types/Type-Safety/Syntax — FP-20 SKEPTIC launch (2026-08-18, spec-compliance campaign) | resolved |
| K027 | FHIRPath §9-§12 — FP-20 HISTORIAN launch (2026-08-18, spec-compliance campaign) | resolved |
| K029 | FHIRPath §6.4 Collections — FP-16 SKEPTIC launch (2026-08-18, spec-compliance campaign) | resolved |
| K035 | FHIRPath §6.3 is/as — fresh FP-15 SKEPTIC launch (2026-08-18, spec-compliance campaign) | resolved |
| K036 | FHIRPath §6.3 `as` exact-vs-subtype — FP-15 HISTORIAN launch (2026-08-18, spec-compliance campaign) | resolved |
| K039 | FHIRPath §4.1.8 Quoted Calendar Duration Keyword Literals | resolved |
| K040 | FHIRPath FP-04 SKEPTIC §5.2 filtering/projection audit (2026-08-17, spec-compliance campaign) | resolved |
| K042 | FHIRPath FP-04 HISTORIAN §5.2 audit (2026-08-17, spec-compliance campaign) | resolved |
| K045 | FHIRPath FP-02 SKEPTIC operator audit (2026-08-16, spec-compliance campaign) | resolved |
| K047 | FHIRPath FP-02 EXPLORER operator audit (2026-08-16, spec-compliance campaign) | resolved |
| K049 | FHIRPath Subsetting Integer Arguments and `intersect()` Equality | resolved |
| K050 | FHIRPath Expression-Parameter Scope Restoration | resolved |
| K053 | FHIRPath Conversion Singleton and Type Tables | resolved |
| K055 | FP-06 HISTORIAN rerun fixes (2026-08-17) | resolved |
| K057 | FP-07 spec-compliance SKEPTIC audit (2026-08-17): §5.5.4/§5.5.5/§5.5.6 | resolved |
| K060 | preserve authored `Z` | resolved |
| K061 | FHIRPath Direct String Helper Semantics | resolved |

<a id="K001"></a>

### Error Hierarchy
FHIRPath error classes are canonically defined in `fhir4ds/fhirpath/engine/errors.py`.
The DuckDB adapter layer re-exports them from `fhir4ds/fhirpath/duckdb/errors.py`.
**Do not** define new error classes in the DuckDB layer that duplicate core classes.

<a id="K015"></a>

### FHIRPath Collection Equality and DuckDB Wrapper Resilience

**Discovered in the fresh 0.0.5 release loop rerun (2026-05-15).** Multi-item equality must use ordered collection semantics, not singleton-only empty propagation. The official R4 conformance case `(1 | 1) = (1 | 2 | {})` expects `false`; same-length collections compare element-by-element. The C++ evaluator in `extensions/fhirpath/src/fhirpath/evaluator.cpp` was fixed to return boolean results for multi-item `=`/`!=` instead of empty.

The Python core evaluator must remain spec-strict for execution errors such as multi-item `as(...)`, but DuckDB-facing wrapper UDFs should preserve row-level resilience by converting `FHIRPathError` to empty/NULL outside strict mode. This keeps direct conformance behavior and SQL UDF behavior intentionally distinct.

<a id="K020"></a>

### FHIRPath String Literal Unicode Escapes

**Discovered in FP-01 SKEPTIC literal audit (2026-05-16).** FHIRPath string literals support `\uXXXX` escapes where `XXXX` is hexadecimal. Keep the Python core string unescape path hex-aware and parity-tested against the C++ DuckDB extension. Numeric-only decoding silently corrupts literals such as `'\u00E9'` and `'\u03A9'` into `u00E9`/`u03A9` on the Python fallback while C++ returns the correct Unicode characters.

**Refined in FP-01 HISTORIAN literal audit (2026-05-16).** String unescaping must run as one left-to-right pass. Do not implement it as ordered global replacements: `\\` must yield one literal backslash without the produced backslash being reinterpreted as an escape for the next character. Regression examples: `\\p` returns `\p`, and `\u005Cp` returns `\p`.

<a id="K022"></a>

### FHIRPath Empty Literal Operators and Singleton Boolean Evaluation

**Discovered in FP-02 SKEPTIC operator audit (2026-05-16).** DuckDB fallback syntax validation must preserve placeholder text when stripping string/date literals before malformed-expression checks; deleting a leading literal turns valid expressions such as `'x' & {}` and `'x' + {}` into apparent leading-operator expressions. FHIRPath singleton Boolean evaluation (§4.5) also applies to Boolean operators: a single non-Boolean node evaluates as true, empty propagates as empty, and multi-item inputs signal an error caught by DuckDB wrappers. Keep Python logical operators and native C++ `not()` parity-tested against this rule.

**Refined in FP-02 HISTORIAN operator audit (2026-05-16).** Keep strict core `iif()` criterion validation distinct from non-strict DuckDB wrapper resilience. Official R4 conformance `testIif6` expects strict semantic error for `iif('non boolean criteria', ...)`, but non-strict DuckDB fallback should match the native C++ wrapper for single-node FHIR fields such as `iif(gender, 1, 2)`. Use explicit strict-mode branching rather than globally weakening Boolean criterion validation.

**Refined in FP-02 EXPLORER operator audit (2026-05-16).** The Python DuckDB fallback must prefer the in-repo `fhir4ds.fhirpath` engine over external `fhirpathpy`; `fhirpathpy` can mishandle operand order and singleton truthiness for expressions such as `true and gender`, `zero and true`, and non-strict `iif(gender, ...)`. After C++ source fixes to singleton Boolean behavior, rebuild and copy the bundled `fhirpath.duckdb_extension`; otherwise public native UDFs can remain stale even when source tests look correct.

<a id="K023"></a>

### FHIRPath Existence Functions Must Reuse Equality Semantics

**Refined in FP-03 HISTORIAN existence audit (2026-05-16).** `subsetOf()`, `supersetOf()`, `distinct()`, and `isDistinct()` are defined in terms of FHIRPath `=` equality. Keep Python core and native C++ implementations routed through semantic equality rather than string/repr/key-order comparisons. Regression cases: `1.combine(1.0).distinct().count() = 1`, structurally equal JSON objects with different member order are not distinct, and compatible quantities such as `1 'cm'` and `10 'mm'` compare equal for membership/distinctness. After C++ equality helper changes, rebuild and copy the bundled `fhirpath.duckdb_extension`.

<a id="K024"></a>

### FHIRPath `repeat()` Must De-Duplicate Projection Results Only

**Refined in FP-04 HISTORIAN filtering/projection audit (2026-05-16).** `repeat(projection)` adds projection results while they are new according to FHIRPath `=` equality; it must not pre-seed the seen set with the input collection, and it must not add input seeds through type-specific shortcuts. Regression cases: `'a'.repeat($this)` returns `['a']`, `1.repeat(iif($this < 3, $this + 1, {}))` returns `[2, 3]`, and duplicate child objects produced by one projection evaluation are emitted once. After C++ `repeat()` changes, rebuild and copy the bundled `fhirpath.duckdb_extension`.

**Refined in FP-04 EXPLORER filtering/projection audit (2026-05-16).** The exported Python helper API in `fhir4ds/fhirpath/duckdb/functions/filter.py` must follow the same §5.2 semantics as the core engine and DuckDB UDFs. Keep `where()` strict to singleton Boolean criteria, propagate direct-helper `select()`/`repeat()` evaluator errors as `FHIRPathError`, keep helper `repeat()` projection-only with FHIRPath equality de-duplication, and resolve helper `of_type()` resource supertypes through model `type2Parent` metadata rather than exact Python-type checks.

<a id="K026"></a>

### FHIRPath §9-§12 Environment/Types/Type-Safety/Syntax — FP-20 SKEPTIC launch (2026-08-18, spec-compliance campaign)

**Zero CRITICAL/HIGH/MEDIUM new findings; CLEAN at iteration 1.** Probes:
`.temp/qa/fp20_skeptic2_probe.py` (core engine, 37 cases) and
`.temp/qa/fp20_skeptic3_probe.py` (dual-path, 32 cases, 0 parity diffs),
spec-grounded against FHIRPath 2018Sep §9-§12.

- DOCTRINE (%context, §9): `%context` is the ORIGINAL node passed to the
  engine and does NOT change with focus — `name.select(%context.id)` returns
  the original id on the core engine and both DuckDB paths. Docstrings in
  `fhir4ds/fhirpath/duckdb/context.py`/`evaluator.py` previously claimed
  otherwise (fixed). `with_focus()` only updates the focus used by
  focus-dependent helper evaluation, not spec-level %context.
- NOT A BUG (undefined env var, §9): the spec leaves undefined-environment-
  variable behavior open. Core `evaluate()` raises ValueError; DuckDB UDFs
  (native and fallback, parity verified) return empty and
  `fhirpath_is_valid` stays TRUE — env-var existence is a runtime concern,
  not syntax. Pinned by
  `test_environment_context_semantics_fp20.py::test_undefined_environment_variable_is_runtime_not_syntax_fp20`.
- INTENDED GAP (§10 metamodel): `type()` exposes only
  `{namespace, name}` (System/FHIR). `SimpleTypeInfo.baseType`,
  `ListTypeInfo.elementType`, `ClassInfo.element`, and `TupleTypeInfo` are
  unimplemented — navigation (`.baseType`, `.elementType`, `.element`)
  returns empty on BOTH engines. Official R4 fixtures (testType group) pin
  only `.namespace`/`.name`, so do not force-implement the STU metamodel
  without a fixture requirement. Shape locked by
  `test_environment_context_semantics_fp20.py::test_type_reflection_shape_fp20`.
- Host layer supplies `%resource`/`%rootResource` (and `%sct`/`%loinc`/
  `%ucum`/terminology vars) in the DuckDB UDF context; the core engine
  predefines `%context`/`%ucum`/`%sct`/`%loinc` and treats the rest as the
  §9 host extension point. Both `%\`name\`` backtick and `%'name'`
  single-quote forms are equivalent on both paths.
- §12 grammar: `FHIRPath.g4` matches the official N1 grammar on the FP-20
  productions (`externalConstant : '%' (identifier | STRING)`,
  typeSpecifier/qualifiedIdentifier, term/expression precedence); known
  deliberate deviations remain the FP-10 non-greedy STRING fix and the CQL
  LONGNUMBER superset.
- DRIFT (FP-20 QA-005, MEDIUM DEFERRED): 4 pre-existing dual-path failures
  in `test_environment_type_parity.py` (structural `qs.ofType(Quantity)` —
  the test docstring references an `structuralFHIRComplexType` helper that
  does not exist in evaluator.cpp at HEAD) and `test_type_parity.py`
  (`5 'mg' is FHIR.Quantity` → native true vs FP-15-pinned false;
  `recorded is FHIR.dateTime` → native true vs pinned false; temporal field
  specifiers). Same family as the FP-18 QA-007/FP-19 QA-003 three-way
  source/binary/test drift; queued for the FP-20 milestone-review
  reconciliation. Architectural note: native `fn_isType` uses
  field-name→type heuristics (name→HumanName, address→Address, ...) while
  the Python fallback uses value-shape structural inference
  (`TypeInfo.create_by_value_in_namespace`) — two divergent heuristic
  strategies for the same §6.3/§10 seam that the reconciliation chunk must
  unify.

<a id="K027"></a>

### FHIRPath §9-§12 — FP-20 HISTORIAN launch (2026-08-18, spec-compliance campaign)

**Second personality on §9–§12 (120+ fresh dual-path probe cases in
`~/src/fhir4ds/.temp/qa/fp20_historian{2,3,4}_probe.py`): 1 MEDIUM fix,
0 parity diffs after fix.** Spec grounding: fetched 2018Sep spec text for
trace()/type()/logical-operator/division semantics and the official
2018Sep `FHIRPath.g4` (compared against repo grammar).

- FIXED (QA-001, MEDIUM — parity + §10/§12 typing): `Meta.profile` is
  `canonical` and `Meta.source` is `uri` per R4, but native
  `fhirFieldType` (evaluator.cpp) hardcoded profile→uri and omitted
  source, while the Python fallback suffix table
  (`fhir4ds/fhirpath/models/r4/fhir_path_to_type.json`) lacked both —
  `meta.profile.type().name` was native `uri` vs fallback `string`. Fix:
  added `.profile`/`.source` suffix entries (canonical→uri subtype chain
  already in type2Parent) and aligned fhirFieldType
  (profile→canonical, source→uri); extension rebuilt + redeployed. Locked
  by `test_uri_type_reflection_parity_fp20.py`.
- NOT A BUG (§12 grammar): non-empty literal collection construction
  `{1, 2}` is a syntax error that CONFORMS — the official 2018Sep grammar
  `literal : '{' '}'` has no non-empty literal-list production (the 2025
  N1 grammar adds list literals; out of R4 scope). Also `List<T>` type
  specifiers are absent from the official `typeSpecifier` rule, so
  `name is List<FHIR.HumanName>` must be a syntax error.
- NOT A BUG (spec-verified semantics): `trace()` returns its INPUT
  collection unchanged (so `trace('t',1)+1` errors, correct);
  `type()` on a multi-item collection returns per-element TypeInfo
  (spec example `('John'|'Mary').type()`); `true and 1` → true via
  Singleton Evaluation of Collections; div/0 behavior unspecified in
  2018Sep (empty result acceptable).
- OPERATIONAL HAZARD (FP-20 HISTORIAN, 2026-08-19): sibling campaign
  sessions share this working tree, the bundled extension path, and the git
  index — a race overwrote this launch's evaluator.cpp edits mid-run and
  deadlocked .git/index.lock (stray stuck `git` processes). Before final
  validation, re-verify source markers (grep for the fix comment), rebuild,
  and confirm behavior through a FRESH process's reloaded extension.
- KNOWN APPROXIMATION: `.system` suffix maps to `uri` on both engines
  although ContactPoint.system is `code` (Identifier.system is uri) —
  shared, fixture-unpinned, no parity divergence. Do not "fix" one side
  without the other.

<a id="K029"></a>

### FHIRPath §6.4 Collections — FP-16 SKEPTIC launch (2026-08-18, spec-compliance campaign)

**Fixed in FP-16 SKEPTIC iter 1 (2026-08-18).** Exported helper
`fhir4ds/fhirpath/duckdb/operators.py::membership()/contains()` swallowed
multi-item singleton-operand violations by returning `{}`, while the core
engine (`engine/invocations/collections.py`) and native `evaluator.cpp` raise
`FHIRPathError`. Per §6.4.2/§6.4.3 a multi-item singleton operand must throw.
Helpers now raise the exact engine messages ("in requires the left operand…"
/ "contains requires the right operand…"), which already exist in the native
source and error-classification contract, so no udf/native edits were needed.
12th instance of the "exported helper API forgotten" family; the family's
signature is a silent `return FHIRPathCollection([])` on a non-singleton
guard. Regression: `test_membership_helper_singleton_violations_raise_fhirpath_error`
in `fhir4ds/fhirpath/duckdb/tests/integration/test_collection_operator_parity.py`.

Verified clean (no code change needed): union dedups at construction via `=`
(`1|1.0`→1, `1 'cm'|10 'mm'`→1, deep `(name|name)`→1, combine-then-union
dedups); `in` left-empty→empty, right-empty→false, multi-left→error;
`contains` right-empty→empty, left-empty→false, multi-right→error;
quantity/temporal/deep equality through membership; contains-operator vs
contains(substring)-function disambiguation; `1 + 2 | 3` §6.8 precedence.
Probe: `.temp/qa/fp16_skeptic_probe.py` (37 dual-path cases, 0 parity diffs).

<a id="K035"></a>

### FHIRPath §6.3 is/as — fresh FP-15 SKEPTIC launch (2026-08-18, spec-compliance campaign)

121-case dual-path probe (fixture testType5–23/testTypeA*-anchored,
`.temp/qa/fp15_skeptic2_2026_08_18/probe.py`). Five fixes, all RESOLVED;
fhirpath tree 1914 passed, conformance 2832/2832 held.

- **Fallback hierarchy merge order (QA-001, HIGH):** `TypeInfo.
  FHIR_TYPE_HIERARCHY` (engine/nodes.py) merged legacy
  `fhir_type_hierarchy.json` OVER canonical `type2Parent.json`, whose
  uuid→string/uri→string flattenings erased the uri ancestor —
  `valueUuid is FHIR.uri` was false on the fallback while fixture testTypeA4
  pins true. Canonical now wins; documented conventions kept as explicit
  overrides (uri→string, Money→Quantity, Dosage/Timing→Element). DOCTRINE:
  canonical type2Parent.json is the source of truth; legacy tables may only
  ADD conventions, never erase canonical parent edges.
- **Native qualified FHIR.Quantity literal match (QA-002, HIGH):** evaluator.cpp
  `fn_isType` literal-Quantity branch ignored `explicit_namespace`, so
  `5 'mg' is FHIR.Quantity` was true natively. Now `!explicit_namespace` —
  unqualified `is Quantity` keeps the shared true convention (both engines),
  FHIR-qualified does not (testType12/14 namespace doctrine). Extension
  rebuilt + redeployed. ENVIRONMENT TRAP (repeated): a background `make
  fhirpath_loadable_extension` raced the source edit and shipped a stale
  binary — after rebuilding, VERIFY the fix through the reloaded extension
  before concluding; `touch evaluator.cpp` + rebuild if needed. Also: grep on
  evaluator.cpp is binary (embedded NUL) — use `grep -a`/`tr -d '\000'`.
- **Choice-rescue hijack of non-choice fields (QA-003, HIGH):** the udf.py
  choice-assertion rescue OVERRIDES correct non-empty engine results whenever
  its regex+lookup matches; the bogus single-option CHOICE_TYPES entries
  (Resource.contained=containedResource, Observation.subject=subjectReference,
  …) made `contained is/as(T)` return empty/false on the fallback.
  `_get_choice_type_lookup` now skips len<=1 entries (mirrors fhir_model.py).
  RESIDUAL DRIFT (ARCH-001): rescues can still mask engine results for real
  choice fields; guard-on-empty or delete when the engine covers choices.
- **Exported typecheck helpers (QA-004, MEDIUM, 11th "exported helper API
  forgotten" instance):** `functions/typecheck.py is_type/as_type` string
  specifiers never resolved unqualified System names (`5 as Integer` → []).
  They now mirror the engine parser's namespace resolution; the distinct
  System-name list is hand-duplicated from native `isDistinctSystemTypeName`
  (keep in lockstep).
- **is/as type-specifier invocation is invalid syntax (QA-005, LOW):**
  `X is FHIR.Quantity.not()` is rejected by the native grammar (typeSpecifier
  is not an expression) but the lenient fallback accepted it. New
  `_INVALID_TYPE_SPECIFIER_INVOCATION` precheck in udf.py (string-masked, both
  `_get_compiled_evaluator` and `fhirpath_is_valid_udf`) aligns the surfaces.
- NOT A BUG pins: `id is FHIR.string` true (id derives from string per R4);
  unqualified `valueQuantity is Quantity` true (shared convention);
  `active as Boolean` empty (FHIR.boolean ≠ System.Boolean); `(1 as Decimal)
  = 1.0` empty (`as` asserts, never converts); `5 is Bogus`/`5 as Bogus`
  empty on both (unknown-type doctrine); telecom.system typed FHIR.uri
  (name-only metadata limit, REV-002 family — QA-006 INTENDED).
- Regression tests: `test_type_parity.py` `*_fp15_skeptic2` (5 tests).

<a id="K036"></a>

### FHIRPath §6.3 `as` exact-vs-subtype — FP-15 HISTORIAN launch (2026-08-18, spec-compliance campaign)

78-case dual-path probe + drills (`.temp/qa/fp15_historian_2026_08_18/`).
CRITICAL DOCTRINE CONFIRMED: official R4 fixtures pin an `is`/`as`
ASYMMETRY on FHIR primitives — `is` is subtype-based
(testFHIRPathIsFunction: `Patient.gender is string` TRUE, code <: string),
but `as`/`ofType` are EXACT-match for primitives
(testFHIRPathAsFunction11: `Patient.gender.as(string)` EMPTY — missing
<output> IS an expected-EMPTY assertion; AsFunction12 `.as(code)` -> male;
AsFunction13 `.as(id)` EMPTY; `ValueSet.version.as(code)` EMPTY).
Fixtures outrank §6.3 prose ("or a subclass thereof"), which reads as
subtype for both. FP-20's `as Element` empty gate is therefore REQUIRED,
not temporary. Lesson: when validating a §6.3 hypothesis, grep fixtures
for FUNCTION-form spellings too (`as(string)`, `is(uri)`) — a grep for
`as [A-Z]` misses the whole testFHIRPathIs/AsFunction group.

- **QA-001 HIGH -> INTENDED (fixture-pinned, change reverted):** an initial
  dual-engine "fix" made `as` subtype-based; the FHIRPath conformance suite
  caught it (934/935, testFHIRPathAsFunction11). Fully reverted in
  `engine/invocations/types.py as_fn` and native `fn_asType` (extension
  rebuilt + redeployed; md5 e44604b5 was superseded, final binary rebuilt
  from reverted sources). A fix that looks spec-perfect can still be
  fixture-wrong — run the conformance suite BEFORE handoff, not after.
- **ARCH-001 guard-on-empty implemented (fallback, kept):** udf.py choice
  rescues (`_resolve_choice_type_assertion`,
  `_resolve_trailing_choice_type_assertion`) previously OVERRIDES the engine
  result unconditionally on a regex+lookup match, and their op=`as` miss
  paths returned [], clobbering correct non-empty engine results (observed:
  `parameter[0].value as FHIR.string` while the subtype experiment was
  live). All op=`as` miss paths now return None (defer to engine). With the
  fixture doctrine restored this is a no-op behaviorally, but it removes the
  clobbering class permanently. DOCTRINE: rescues may only supply a value
  they actually resolved; on a miss, defer (None), never [].
- **Fallback `implicitRules` typed string (QA-002, MEDIUM, FIXED):** native
  curated `fhirFieldType` maps implicitRules->uri, but
  `fhir4ds/fhirpath/models/r4/fhir_path_to_type.json` (engine-side,
  mirrors `fhir_model.py:_get_common_path_to_type_mappings` which HAS it)
  lacked the entry, so the fallback value-shape-inferred FHIR.string:
  `implicitRules is FHIR.uri` native true / fallback false. Added
  `".implicitRules": "uri"` (data-driven metadata).
- **abatementBoolean LOW INTENDED:** R4 Condition.abatement[x] has NO
  boolean arm; on non-conformant `{abatementBoolean}` input native's
  generic `abatement*` key scan says true, fallback (CHOICE_TYPES
  metadata) says empty. Native leniency documented; no fix.
- ENVIRONMENT NOTE: literal `is`/`as` probes MUST pass a real resource to
  `fhirpath(resource, expr)` — a NULL resource returns EMPTY for literal
  expressions on BOTH engines (udf contract); probing with NULL focus
  fakes failures.
- Regression tests: `test_type_parity.py` `*_fp15_historian` (2 tests:
  is/as asymmetry pins + implicitRules uri typing).

<a id="K039"></a>

### FHIRPath §4.1.8 Quoted Calendar Duration Keyword Literals

**Found in FP-01 SKEPTIC fresh rerun (2026-08-16); FIXED in iteration 1.** Per
FHIRPath N1 §4.1.8, a Quantity literal's unit may be a single-quoted UCUM unit
OR a single-quoted calendar duration keyword, singular or plural
(`4 'year'`, `2 'days'`); the spec's Time-valued Quantities table defines
`'year'` etc. as the *unit representation* of the calendar keywords, so
`1 'month'` and `1 month` are the same quantity. The native C++ path handles
this correctly because the lexer stores STRING units unquoted ("month"), so
quoted keywords fall into the calendar tables naturally. The Python engine
stored quoted units WITH quotes (`FP_Quantity.unit == "'month'"`), causing:
`1 'month' = 1 month` → False (should be True), `1 'month' = 1 'mo'` /
`1 'year' = 1 'a'` → True (should be empty — calendar vs UCUM year/month are
not comparable), quoted PLURAL keywords rejected in date arithmetic
(`@2015-02-04 + 2 'days'` error while native returns `2015-02-06`), and
display divergence (`4 'year'` vs `4 year`). Fix: canonicalize the 16 quoted
keyword spellings to bare form at `FP_Quantity` construction
(`fhir4ds/fhirpath/engine/nodes.py`); never canonicalize genuine UCUM units
(`'a'`, `'mo'`, `'wk'`, ... are NOT keyword spellings). Regression coverage in
`fhir4ds/fhirpath/duckdb/tests/integration/test_literal_parity.py`.

**Calendar conversion factors (§5.5.7) for unanchored comparisons — FIXED
same iteration.** `1 month = 30 days` and `1 year = 365 days` (N1 §5.5.7
factors, "only used when time-valued quantities appear in unanchored
calculations", applied per §6.1.1/§6.2 "the calendar durations as defined in
the toQuantity function") are now TRUE in both engines, and ordering follows
the factors (`1 month > 29 days` true; `1 month > 30 days` false; `1 year >
365 days` false). CRITICAL design constraint: the spec table is month-based
for year↔month pairs (`1 year = 12 months`) and day-based for year/month vs
day-and-below (12 × 30 days = 360 days ≠ 365 days), so NO single
seconds-per-unit mapping satisfies every row. Therefore year↔month pairs
(including `'a'`/`'mo'`) must compare in MONTHS, while cross-group pairs
convert the calendar keyword operand with explicit 2592000 s / 31536000 s.
UCUM `'mo'`/`'a'` keep their mean-duration seconds: `1 'mo' = 29 days` stays
false, `1 'mo' > 29 days` stays empty (§6.2), `1 month = 1 'mo'` stays empty
(§6.1.1). A calendar year/month KEYWORD versus a UCUM week/day/time code IS
comparable (`30 'd'` is exactly 30 days → `1 month > 29 'd'` true).
Implementation: Python `FP_Quantity._unanchored_duration_seconds` +
`_year_month_ucum_units` used by `equality.py::_quantity_base`, `FP_Quantity
.__eq__`/`deep_equal`/`compare`; native `yearMonthMonthsFactor` +
`unanchoredDurationSeconds` in `quantityEqualState`,
`quantityEquivalentState`, `quantityValuesEqual`, and the §6.2 ordering site,
plus a `isMixedCalendarUcumDurationAboveSeconds` exception. The shared
`extensions/fhirpath/src/include/shared/ucum_units.hpp` table is BYTE-IDENTICAL
(FHIRPath-specific semantics live at the comparison sites, so the CQL extension
required no rebuild and CQL conformance held 1706/1706); toQuantity
(`(1 year).toQuantity('month')` → `12 month`) and quantity arithmetic/division
(`1 month / 1 day` → `30.436875 '1'`) deliberately keep the UCUM-table
semantics in both engines.

**Unary minus on decimal zero must normalize to 0.0 (QA-005).** The official
R4 test `HighBoundaryDecimal16` (`-0.0034.highBoundary(1)` → `0.0`; the unary
minus applies to the zero-valued boundary result because `.` binds tighter
than unary `-`) requires `-0.0` to render as `0.0`. Python's Decimal unary
minus already normalizes negative zero; the native `evalUnaryOp` Decimal AND
Quantity branches were fixed to normalize the value and source_text. Lesson:
when a parity divergence involves display/precision, check the official
fixtures for the authoritative direction BEFORE choosing which engine to
change — engine parity never overrides an official expectation.

**Conformance harness SQL adapters must not append clauses to generated SQL
tails (QA-008).** The ViewDefinition conformance adapter
`conformance/scripts/run_viewdef.py::_add_resource_type_filter` appended
`AND <filter>` to any UNION branch containing a line-starting WHERE; for
`repeat` inside `forEachOrNull` the only WHERE lives inside the LATERAL
subquery, so the AND dangled after `) as ..._table` and DuckDB rejected the
SQL — even though the raw generated SQL returns exactly the expected rows
(verified by executing it directly). The adapter now pushes the resourceType
predicate into every `FROM resources t` reference. Lesson: when a conformance
run reports generated-SQL syntax errors, execute the raw generator SQL first
to decide whether the bug is the generator or the harness.

**FP-01 HISTORIAN iter 1 (2026-08-16): mixed calendar-vs-UCUM year/month
equality is EMPTY — the official fixtures outrank the spec prose, in BOTH
directions.** N1 and published v3.0.0 §6.1.1 prose say these pairs are
"considered unequal" (`1 year = 1 'a'` // false) and §4.1.8 says "1 year is
not equal to 1 'a'", but the official R4 fixtures
`testStringQuantity{Month,Year}LiteralToQuantity`
(`'1 'a''.toQuantity() = 1 year`) carry NO `<output>` element — which the
conformance harness reads as **expected empty** (a missing `<output>` is a
fixture contract, never "unspecified"). A prose-literal fix (false/!= true)
was implemented in both engines, broke those 2 official tests (933/935), and
was fully reverted per the Recovery Gate. Guard test
`test_mixed_calendar_ucum_year_month_equality_is_empty_fp01_historian`
in `test_literal_parity.py` pins the empty semantics with the escaped-quote
toQuantity fixture forms plus literal equivalents, ordering-empty (§6.2), and
equivalence-true (§6.1.2) guards. Lesson: when grepping fixtures for a
behavior, treat absent `<output>` as an explicit expected-empty assertion.

**Time arithmetic results are canonical T-less Time values (FP-01 HISTORIAN
QA-002).** Per the §5.5.1 toString() representation table (Time →
`hh:mm:ss.fff(+|-)hh:mm`), the `@T` prefix is literal syntax only, never
value form: `(@T14:34:28 + 30 'minutes').toString()` → `15:04:28` in both
engines, the native result storage matches `normalizeTimeLiteralString`
(no manual "T" prepend), and the Python `_plus_time` returns an `FP_Time`
node (not a raw string), so arithmetic results keep Time-type semantics
(`result = @T15:04:28` true; `result = '15:04:28'` empty per §5.5
String→Time Explicit-only). The §6.7 partial-time truncation rule
(`@T14 + 30 'minutes'` → `14`) is unchanged.

**Time literals compared with plain Strings are empty in both engines
(FP-01 HISTORIAN QA-003).** `@T14:34:28 = '14:34:28'` → empty (§5.5:
String→Time conversion is Explicit-only; §6.1.1 requires same type or
implicit conversion). The Python fallback's `datetime_equality` no longer
coerces plain non-ResourceNode strings against `FP_Time` peers.
Date/DateTime-vs-plain-string coercion (`@2015-02-04 = '2015-02-04'` →
true in both engines) is a deliberate shared JSON-convenience convention
that deviates from the strict §5.5 reading; it is intentionally unchanged
(no fixture pins it; narrowing it risks JSON temporal-field comparisons)
and documented here as intended behavior.

**FIXED: native binary64 Decimal arithmetic vs Python Decimal fallback
(FP-01 EXPLORER QA-001/QA-002, 2026-08-16).** Native plain-number `+`/`-`/
`*` (`evaluator.cpp` evalBinaryOp numeric path) computed in double and
re-rendered at a fixed decimal scale, so decimals with >16 significant
digits were corrupted by identity operations (`0.6666666666666666 * 1` →
`0.66666666666666663`), and division rendered the binary64 quotient
(16-17 digits, scientific notation leaked into `fhirpath_json`, 10^19
integer-digit loss), producing OPPOSITE equality/ordering booleans across
engines (`2.0 / 3 = 0.6666666666666666`). The Python fallback's own
`math.div` (invocations/math.py) returned a Python `float` for
Integer/Integer division, violating §6.6.2 "The result of a division is
always Decimal, even if the inputs are both Integer" (`1 / 3 = 0.3333333333333333`
evaluated false while displaying exactly that text).

Fix (both engines, this launch): (1) native `evalBinaryOp` routes `+ - * /`
over operands carrying exact decimal digits (Integer, JSON int, plain
source_text) through new exact Decimal string arithmetic
(`tryDecimalArithmeticText` + `FpDecimalDigits` in evaluator.cpp) that
mirrors the Python `decimal` module default context — 28 significant
digits, ROUND_HALF_EVEN, ideal-exponent scale preservation, division via
long division with a 29-digit guard stream + tie-break continuation,
integral quotients quantized to one decimal place, zero products keeping
ideal-exponent scale, and IBM zero-sign rules (left sign for both-zero
adds, positive zero for nonzero cancellation, XOR sign for div/mul).
`decimal_val` is re-anchored via `strtod(source_text)` per the FP-11
pattern so `fhirpath_number` matches `float(Decimal)`. JSON reals and
text-less Decimals still defer to the binary64 path. (2) Python `math.div`
converts Integer operands to Decimal before dividing and guards the
integral `quantize` against `InvalidOperation` (a pre-existing UDF crash
for ≥28-digit quotients such as `9999999999999999999999999999.99999999 / 1`).
No official R4 fixture pins raw division display/equality (only
`(1.2/1.8).round(2)`, tests-fhir-r4.xml:907-908), so §6.6.2 + engine
parity govern the direction; the Python core engine (935/935) defines the
canonical semantics. The FP-18 HISTORIAN float-truediv assumption in the
evaluator comment and the FP-18 division-display test expectations were
corrected. Regression coverage:
`test_arithmetic_parity.py::test_decimal_arithmetic_exact_text_parity_fp01_explorer`,
`test_division_decimal_equality_semantics_parity_fp01_explorer`,
`test_division_no_scientific_notation_in_json_fp01_explorer`, updated
`test_division_uses_shortest_roundtrip_text_fp18_historian`. After native
changes the bundled `fhirpath.duckdb_extension` was rebuilt + redeployed.
Differential validation: 8463-case native-vs-Python-Decimal corpus 0 FAIL.

Exotic-literal surfaces verified clean by the same probe set (221 cases):
leap-second `:60` spellings invalid per the §4.1.6/§4.1.7 value range,
±14:00 offset bounds, >3-digit fractional seconds, midnight-wrapping time
arithmetic, partial-date comparisons, lone-surrogate escapes invalid,
quantity abbreviated-UCUM/fractional/negative spellings.

<a id="K040"></a>

### FHIRPath FP-04 SKEPTIC §5.2 filtering/projection audit (2026-08-17, spec-compliance campaign)

First personality on §5.2 where/select/repeat/ofType (105 dual-path probe
cases in `~/src/fhir4ds/.temp/qa/fp04_skeptic_2026_08_17/`). where/select/
repeat semantics (strict singleton-boolean criteria, select flattening,
repeat `=`-dedup fixpoint incl. quantity-aware `1 'cm'`/`10 'mm'` → 1) are
parity-correct and spec-correct.

- KNOWN FRAGILE AREA (QA-001, MEDIUM — RESOLVED 2026-08-17): `is`/`as`/
  `ofType` on JSON objects reached through unmodelled fields diverged
  between engines. FIXED: native `structuralFHIRComplexType()` in
  evaluator.cpp now mirrors Python `TypeInfo.create_by_value_in_namespace`
  (nodes.py); the blanket BackboneElement default was replaced by
  structural detection plus a curated known-backbone-field set
  {communication, component, compose, contact, expansion, item, link}
  (from models/r4/fhir_path_to_type.json); `type()` on unknown objects
  now reports FHIR.object. Guard: dual-path parity requires the two
  inference orders to stay in lockstep — update both when the fallback's
  structural heuristics change. Regression:
  `test_structural_complex_type_tests_match_cpp_fp04_skeptic`
  (fhir4ds/fhirpath/duckdb/tests/integration/test_environment_type_parity.py).
- NOT A BUG: `ofType(System.String)`/`is System.String` on FHIR string
  data returning empty/false is spec-correct — the FHIR FHIRPath page
  pins `Patient.name.given.is(System.String).not()` and states
  "FHIR.string is a different type to System.String". Both engines agree.
- NOT A BUG: `id.ofType(FHIR.string)` → empty in both engines; FHIR
  primitives are independent types (markdown is not a subclass of
  string), so exact primitive ofType only matches the declared field type.
- Spec verbatim pin: repeat() dedup uses `=` ("as long as the projection
  yields new items (as determined by the = operator)"); order undefined.

<a id="K042"></a>

### FHIRPath FP-04 HISTORIAN §5.2 audit (2026-08-17, spec-compliance campaign)

Second personality on §5.2 where/select/repeat/ofType (79 fresh dual-path
probe cases in `~/src/fhir4ds/.temp/qa/fp04_historian_2026_08_17/`):
ZERO parity diffs, ZERO new spec violations; no code changes; conformance
2832/2832 held. The SKEPTIC structural-type fix was re-verified
spec-correct and regression-free on 12 edge cases.

- Verified-clean seams worth keeping pinned (do not "fix"): defineVariable
  inside where() criteria does NOT leak into subsequent select() in either
  engine (both error identically on later access); $index is restored after
  where() and correctly scoped in nested select-in-select; `as Quantity`
  inside where() criteria is NOT a boolean predicate (error → empty in
  both, consistent with the strict singleton-Boolean criteria doctrine).
- ofType supertype/profile matrix (both engines agree): DomainResource and
  Resource match resources; Element does NOT match resources (0 — matches
  the R4 model hierarchy where resources are not Elements for ofType
  purposes); subtype/supertype chaining works both directions; Age and
  Duration reject temperature AND energy quantities (FP-15 unit-category
  doctrine extends to ofType); SimpleQuantity → 0 (Quantity is the ofType
  selector per the FHIR FHIRPath page); System.* specifiers never match
  FHIR-typed data (pinned `is(System.String).not()` doctrine extends to
  `ofType(System.Integer)` → 0).
- repeat() confirmed: value-growth fixpoints terminate via `=`-dedup;
  FP-02 derived-unit equality flows through repeat dedup and
  select().distinct() (1 'kJ' vs 1000 'J' collapse); repeat does NOT
  re-navigate projected scalars (`tree.repeat(item.v)` yields the first
  projection's values then stops — the projection is applied to items,
  and integers have no `.item`).
- select() flattens without dedup (`repeat(item).select(v)` keeps all 4);
  where() returns ORIGINAL items (verified via `.code`/`.unit`/
  `.type().name` pins).



Fresh v1.1-campaign audit of §5.1 Existence (141 dual-path probe cases + 25-case
blast-radius battery + 2 focused batteries in
`~/src/fhir4ds/.temp/qa/fp03_skeptic_2026_08_16/`). Verified clean: the full
allTrue/anyTrue/allFalse/anyFalse truth tables incl. non-Boolean error paths
and all four empty-input corners; all/exists criteria singleton doctrine,
vacuous all() on empty input, $index exposure and scope restoration;
subsetOf/supersetOf §5.1.8/§5.1.9 empty-collection corners, root-context
`other` evaluation, `=`-membership incl. 1=1.0 and 'cm'/'mm' quantities;
distinct/isDistinct via `=` (key-order-different JSON objects dedup;
precision-mismatched Dates stay distinct; `(1.0|1).isDistinct()`=true is
CORRECT because `|` union dedups at construction — use `combine` to build
duplicate-bearing collections when testing the §5.1.12 shorthand); count()
(empty→0, Integer, JSON-null array elements skipped); is_valid arity
classification (10 malformed-arity cases invalid on both surfaces).

Two issues filed, BOTH FIXED in iteration 1 (extension rebuilt + redeployed;
conformance 2832/2832 held):
- **QA-001 (HIGH, FIXED): native comparison type-mismatch swallow.**
  `evaluator.cpp` `evalBinaryOp` comparison branch returned `{}` for
  incompatible operand types (the "One numeric, one not" site and the
  incompatible-types catch-all) instead of the §6.2 evaluation error.
  Invisible at UDF top level (wrapper error→NULL) but decisive inside
  `all()`/`exists()`/`where()`/`select()`/`iif()` criteria:
  `mixed.all($this > 0)` → native false (WRONG) vs fallback empty
  (spec-correct). Fixed with `throwIncompatibleComparison()` producing the
  canonical Python-core message form `Type of "X" (T) did not match type of
  "Y" (T). InequalityExpression`, accepted by BOTH is_valid classifiers
  (`udf.py::_is_valid_empty_result_error` and native
  `FhirpathIsValidFunction`). Spec-mandated empty comparison results
  (partial temporal precision, calendar-vs-UCUM, offset temperatures,
  incompatible quantity dimensions) are NOT type errors and stay empty.
  LESSON: an empty-vs-error divergence inside operators is invisible in
  top-level UDF probes (wrapper converts both to NULL) — probe it through
  iteration functions (`all()`, `exists()`, `where()`, `select()`, `iif`)
  where the distinction changes the result.
- **QA-002 (MEDIUM, FIXED): time-string ORDERING coercion in the fallback.**
  The Python `_compare` typecheck coerced time-shaped plain strings against
  `FP_Time` peers (`'10:00' < @T10:30` → true) while native returns empty —
  contradicting the pinned Time-vs-String equality convention
  (String→Time Explicit-only, FP-01 QA-003). `FP_Time` was removed from the
  str→temporal coercion branches in `equality.py`. Date/DateTime-shaped
  string ordering coercion is shared by BOTH engines and is intentional —
  do not "fix" it.
- Regression coverage:
  `test_criteria_comparison_type_error_parity_fp03_skeptic` and
  `test_time_string_ordering_not_coerced_parity_fp03_skeptic` in
  `fhir4ds/fhirpath/duckdb/tests/integration/test_existence_parity.py`.
- Native rebuild targets: `make fhirpath_extension` builds only the static
  lib; `make fhirpath_loadable_extension` (in
  `extensions/fhirpath/build/release`) produces the loadable
  `fhirpath.duckdb_extension` that must be copied to
  `fhir4ds/fhirpath/duckdb/extensions/` and site-packages.

ENVIRONMENT REMINDER (repeat): run dual-path probes with
`PYTHONPATH=~/src/fhir4ds` or imports resolve from stale site-packages.

<a id="K045"></a>

### FHIRPath FP-02 SKEPTIC operator audit (2026-08-16, spec-compliance campaign)

Fresh v1.1-campaign audit of §4.2/§4.3/§4.4/§4.5 (163 dual-path probe cases,
spec N1 + official R4 fixture truth tables). Four findings, ALL RESOLVED in
iteration 1 (fixes verified on BOTH the native extension — rebuilt and
redeployed — and Python fallback):

- **QA-003 (HIGH, FIXED): Quantity `*`/`/` result units never merged
  exponents.** `12 'cm2' / 3 'cm'` produced `0.04 'm2/m'` (spec §6.6.2
  example: `4.0 'cm'`) so `= 4 'cm'` was EMPTY; `3 'cm' * 12 'cm2'` produced
  `0.000036 'm.m2'` (spec §6.6.1: `36 'cm3'`); user-authored unreduced
  spellings (`1 'm2/m' = 1 'm'`) were unconvertible; dimensionless squares
  rendered unit `'12'`. Fix: UCUM term-expression exponent algebra in both
  engines — Python `FP_Quantity._parse_unit_exponents` /
  `_render_unit_exponents` / `_unit_reduces_to_base` + `conv_unit_to_base`
  multi-term path + `conv_unit_to` base bridge + merged composition in
  `__mul__`/`__truediv__`/`__rtruediv__`; native
  `fhirpathParseUnitExponents`/`fhirpathRenderUnitExponents`/
  `fhirpathComposeQuantityUnits` + `convertQuantityToBase` fallback.
  RENDERING RULE: sorted base symbols so Python and C++ emit byte-identical
  spellings; existing single-unit forms ('m2', '1/mg', '1/s', 'g/s', 'g.m')
  are unchanged. `1 'm2/cm2' = 10000` (dimensionless reduction) now works.
- **QA-001 (MEDIUM, FIXED): fallback `fhirpath_is_valid_udf` violated §6.8
  precedence.** `_has_invalid_math_literal_operands` (udf.py) treated the
  full textual side of a top-level math operator as its operand, so valid
  `arith | union` mixes (`1 + 2 | 3` → {3}, `1 | 2 + 3`, `'a' | 'b' & 'c'`)
  returned is_valid=False while the extension returned True. Fix:
  `_split_top_level_pipe_segments` splits top-level `|` first and recurses
  per segment; parenthesized multi-item operands (`(1 | 2) + 3`) still
  invalid.
- **QA-004 (MEDIUM, FIXED; found during fix verification): quantity ORDERING
  used a narrower conversion surface than EQUALITY.** `1 'mm[Hg]' < 200
  'Pa'` was true natively but empty in the Python fallback because
  `FP_Quantity.compare()` only consulted `conv_unit_to`'s special groups,
  while equality used `conv_unit_to_base` (so `=` and `~` already worked).
  Fix: `compare()` falls back to base-table comparison; offset temperatures
  (Cel vs K), unknown units, and calendar-vs-UCUM pairs remain empty.
- **QA-002 (LOW, FIXED): unary `+`/`-` on non-numeric literals was
  classified syntactically invalid in both backends while equivalent binary
  type errors (`'a' - 'b'`) were valid.** `_is_valid_empty_result_error`
  (udf.py) and native `FhirpathIsValidFunction` now accept the unary
  non-numeric execution-type errors per the is_valid doctrine
  (GLOBAL_RULES). Singleton violations ("requires a single item") stay
  invalid. The stale FP-06 pin `-1.convertsToInteger()` → is_valid=False
  was updated to True: official fixtures mark BOTH unary testPrecedence1 and
  binary testMinus4 `invalid="execution"`, the strict core still errors, and
  the DuckDB validity helper is documented to accept execution type errors.

Verified clean (negative results worth keeping): full and/or/xor/implies
three-valued truth tables incl. all empty corners; div/mod truncation for
negative integers AND decimals; comparison type errors → empty; spec §6
preamble `{} = {}`/`{} != 'dummy'`/`true > {}` → empty; §4.3 constants→
collections; §4.4 empty propagation incl. union-with-empty; §4.5 multi-item
error paths; §6.8 precedence corners incl. `-3.abs()` vs `(-3).abs()` and
`true or false implies false`; ordered `=` vs unordered `~` multi-item
semantics. INTENDED: `1 & 2` → '12' (reference coerces singletons via
toString — pinned by fixture testConcatenate4 expected text '1,2,3b');
integer overflow promotes to Decimal (`2147483647 + 1` → `2147483648.0`);
`substring(1, {})` ignores empty length per §5.5.2/§5.6.2 override of
§4.4.1.

<a id="K047"></a>

### FHIRPath FP-02 EXPLORER operator audit (2026-08-16, spec-compliance campaign)

Third personality on §4.2–§4.5 (236 dual-path probe cases + drill matrices).
Verified clean: full §6.8 precedence corners incl. unary polarity tighter than
`* / div mod + -` but looser than `.` (so `-2 + 3`=1, `2 * -3`=-6,
`-3.abs()`=-3) and implies LEFT-associativity (`{} implies false implies {}`
-> empty); all 9 implies corners with missing-field/JSON-null empties (incl.
`{} implies true`=true, `false implies {}`=true); and/or/xor fixture truth
tables incl. `{} and false`=false; `{}`-only collection literal grammar
(multi-element `{1,2}` is NOT FHIRPath syntax — `|` is the constructor; both
engines correctly reject it); union dedup vs `combine` duplicate preservation;
`&` empty-to-empty-string coercion; `{}.iif(true,'a','b')`='a' (fixture
testIif7 — iif on empty focus evaluates); `t is Boolean`=false while
`t is FHIR.boolean`/`t.is(boolean)`=true (fixtures testType11-14 pin the
FHIR-vs-System namespace split — do not "fix" this); `1 / 0`, `1 div 0`,
`1 mod 0` -> empty (fixtures Div5/Mod5). Three issues filed (see
`spec_comp/FP-02/` handoffs): QA-001 fallback registry implements non-N1
`sum`/`min`/`max`/`avg` (native -> unknown/empty; `{}.sum()`->0 even violates
the empty-input convention); QA-002 native `fn_isType` lexical shape-sniffing
for date/dateTime on model-unknown string fields vs fallback model-driven
typing, plus R4 temporal-field metadata gaps on both surfaces
(`MedicationRequest.authoredOn` is dateTime — fallback said false; native
table types `Observation.issued` dateTime but R4 says instant); QA-003
boolean-vs-boolean ordering (`true > false`) classified is_valid=False while
mixed-type ordering errors are True.

**FP-02 EXPLORER fixes (same launch, all three RESOLVED; extension rebuilt +
redeployed):** QA-001 removed `sum`/`min`/`max`/`avg` from the Python engine
invocation registry (NOT N1/R4 functions — the fallback was evaluating
expressences its own is_valid rejects; `{}.sum()` had returned 0). The public
direct helpers in `duckdb/functions/math.py` are a separate module and remain.
QA-002: `fn_isType` lexical date/dateTime shape-sniffing branches were REMOVED
(`is` operates on the operand's type — model-unknown date-shaped string fields
are FHIR.string on both surfaces, consistent with `type().name`); `instant` and
`dateTime` are SIBLING R4 primitives (canonical `models/r4/type2Parent.json`:
instant→Element; the stale instant→dateTime edge was fixed in BOTH the native
`fhirTypeIsA` and `duckdb/fhir_types_generated.py`); native `fhirFieldType`
now maps `issued`→instant (R4) and `authoredOn`→dateTime; native
`infer_fhir_type` suffix list gained "Instant"; `models/r4/fhir_path_to_type.json`
gained `.issued`→instant, `.authoredOn`→dateTime, `.date`→dateTime. Keep the
native `fhirFieldType` table and the Python `fhir_path_to_type.json` aligned
when adding fields; full R4 temporal coverage (e.g. DocumentReference.date is
instant while Composition.date is dateTime — name-only metadata cannot express
this) needs resource-qualified metadata (see generated `path2Type.json`,
7,705 entries). QA-003: the "Comparison operators are not defined for Boolean
operands" execution-type error is now accepted by `fhirpath_is_valid` on both
surfaces (same class as `1 > true`). KNOWN DEFERRED (QA-004, LOW): unknown-
function chaining diverges pre-existingly — native continues the chain with
empty (`{}.foo().empty()` → true) while the fallback errors the whole
expression (→ empty); the native convention is documented load-bearing for
ViewDef; only affects is_valid=False expressions.

<a id="K049"></a>

### FHIRPath Subsetting Integer Arguments and `intersect()` Equality

**Fixed in FP-05 SKEPTIC subsetting/combining audit (2026-05-16).** The indexer, `skip(num)`, and `take(num)` require Integer arguments; do not coerce strings, booleans, decimals, or JSON numeric reals through `int()`/`toNumber()`. Public DuckDB wrappers convert those type errors to empty/NULL instead of selecting data. `intersect(other)` must use FHIRPath `=` equality, matching `union()`/`distinct()`, so compatible quantities such as `1 'cm'` and `10 'mm'` intersect as one value. After C++ subsetting changes, rebuild and copy the bundled `fhirpath.duckdb_extension`.

**FP-05 spec-compliance SKEPTIC fresh rerun (2026-08-17): §5.3/§5.4 evaluation
clean; is_valid classification fixed.** A fresh N1-grounded dual-path audit
(120 probe cases) confirmed all §5.3/§5.4 semantics correct in both engines
(indexer out-of-range/negative/empty → empty; `single()` 0→empty, 2+→error per
N1; `skip(num<=0)` returns the input; `take(num<=0)` empty; intersect dedups
via `=` while exclude/combine keep duplicates — probe duplicate-preservation
only with `combine`-built collections since `|` dedups at construction). One
MEDIUM fix: `fhirpath_is_valid` reported False for statically-known
wrong-typed §5.3 arguments (`skip('x')`, `take(true)`, `[1.5]`, `'abc'['x']`)
on BOTH surfaces, inconsistent with the accepted execution-type-error doctrine
(`'a' - 'b'` → True). Both message-coupled classifiers were updated in
lockstep (`udf.py::_is_valid_empty_result_error` + native
`FhirpathIsValidFunction`); singleton/multi-item variants stay invalid.
Guard test:
`test_subsetting_argument_type_error_validity_classification_fp05_skeptic`
in `test_operator_parity.py`. PROBE TRAP (3rd instance): a "native" probe
connection without `config={'allow_unsigned_extensions': True}` silently
registers Python UDFs — always assert `register_fhirpath(con) is True`.

**FP-05 spec-compliance HISTORIAN confirmation (2026-08-17): clean.** 82 fresh
dual-path evaluations + 24 is_valid checks, zero parity diffs, zero new
violations; the is_valid fix above was re-verified including over-acceptance
risk (temporal wrong-type args `skip(@2020-01-01)` also True; singleton/multi
and grammar-invalid forms still False on both surfaces). Doctrine pins: strings
are singletons, not char collections (`'abc'[1]`/`'abc'.skip(1)` → empty);
Integer-valued Decimals stay Decimals (`skip(1.0)` → execution type error →
empty); FP-02 derived-unit equality flows through every §5.4 combiner;
`{}.single()` is empty-not-error so it acts as the empty-operand corner inside
union/exclude/intersect/combine arguments. PROBE TRAP (4th instance): probe
helper TypeErrors (e.g. `json.loads` on an already-list fetchone result)
masquerade as engine exceptions — re-verify flagged cases with a direct
`SELECT fhirpath(?, ?)` before logging an issue.

**FP-05 spec-compliance EXPLORER confirmation (2026-08-17): clean; chunk
closed.** Third personality on §5.3/§5.4 (144 fresh dual-path adversarial
chaining cases in `~/src/fhir4ds/.temp/qa/fp05_explorer_2026_08_17/`):
zero parity diffs, zero spec violations; conformance 2832/2832 held; no
code changes. Doctrine pin (do not "fix"): `tail()` is ZERO-ARG (§5.3.4,
"equivalent to skip(1)") — `tail(n)` is wrong ARITY and correctly yields
is_valid=False + empty on BOTH surfaces; this is distinct from wrong-TYPE
arguments (`skip('x')`, `a[1.0]`), which are valid execution-type errors
per the FP-05 SKEPTIC doctrine. Verified-clean seams: chained subsetting
(skip/take/tail composition, computed/negative indexers, 1e9 numerics,
200-element collections), combiners ∘ repeat() fixpoints, combine-vs-
select flattening depth, mixed-resource exclude/intersect via ofType,
odd-precision temporal/quantity equality through every combiner (partial
Dates distinct; cm/mm, kJ/J, 1 vs 1.0 collapse per `=`), self-referential
and root-context `other` operands. Lesson: when an entire function family
appears broken in a probe, verify the probe's arity assumptions against
the spec grammar before filing.

<a id="K050"></a>

### FHIRPath Expression-Parameter Scope Restoration

**Fixed in milestone review-5 remediation (2026-05-16).** Every expression-parameter function must restore transient scope after evaluating criteria/projection expressions. Python `all(criteria)` must save and restore `$index`, matching `where()`/`select()`/`repeat()`. Native C++ `where(criteria)` must save and restore `defined_variables_` in addition to `chain_defined_vars_` and `index_context_`; `defineVariable()` inside criteria must not leak into subsequent chained expressions. Regression coverage lives in `test_existence_parity.py` and `test_filter_projection_parity.py`.

<a id="K053"></a>

### FHIRPath Conversion Singleton and Type Tables

**Fixed in FP-06 SKEPTIC conversion audit (2026-05-16), tightened in review-10 remediation (2026-05-17).** Integer conversion is not decimal truncation: `toInteger()` and `convertsToInteger()` accept Integer, Boolean, and strings matching `(+|-)?\d+`, but Decimal inputs such as `1.0` must return empty/false. Do not validate integer strings with APIs that skip whitespace, such as `std::stoll`, unless an exact regex-style guard runs first. Conversion-section functions, including `iif()`, must enforce singleton input before evaluating arguments; DuckDB public wrappers should convert these semantic errors to empty/NULL outside strict mode. Direct helper APIs in `fhir4ds/fhirpath/duckdb/functions/conversion.py` must use the same Boolean, Date, Time, DateTime, and Quantity conversion tables as the public/core path; do not strip whitespace, truncate malformed DateTime strings, accept timezone-bearing Time strings, or ignore incompatible target units. Regression coverage lives in `test_conversion_parity.py`, `test_operator_parity.py`, and `test_conversion.py`; after native changes, rebuild and copy the bundled `fhirpath.duckdb_extension`.

<a id="K055"></a>

### FP-06 HISTORIAN rerun fixes (2026-08-17)

Second personality on §5.5.1–§5.5.3 (123 fresh dual-path cases, probe
`~/src/fhir4ds/.temp/qa/fp06_historian_2026_08_17/`): three fallback-only
parity fixes, all Python-side (native already correct; extension NOT rebuilt).

- **Python `re` `$` end-anchor matches before a single trailing newline**
  (QA-001/QA-004, MEDIUM ×2, FIXED): `intRegex` and `numRegex` in
  `fhir4ds/fhirpath/engine/invocations/misc.py` used `^[...]+$`, so
  `'1\n'.toInteger()` → `1` and `'1\n'.toDecimal()` → `1.0` in the fallback
  while native correctly returns empty (exact `(\+|-)?\d+` grammar, §5.5.3/
  §5.5.4). Both now anchor with `\Z`. Same lesson family as the FP-07
  Unicode-`\d` trap: when auditing a lexical regex, check BOTH digit-class
  semantics AND end-anchor semantics. `longDecimalStringRegex` still ends in
  `$`; its public surface (`toLong`) is not registered in this build — the
  FP-07/Long chunk owner should pre-harden it to `\Z`.
- **Fallback `iif_macro` leaked defineVariable out of branches** (QA-002,
  MEDIUM, FIXED): `iif(true, defineVariable('dv', 9).select(1), 2).select(%dv)`
  → `9` in the fallback vs empty natively. `iif_macro` now saves/restores
  `ctx['vars']` around the criterion and both branches and evaluates each
  branch with a cleared `_chain_defined_vars_`, mirroring native `fn_iif`
  (`evaluator.cpp:7169`). Variables remain visible inside their defining
  branch; variables defined before the iif remain visible in criterion and
  branches.
- Doctrine pin (QA-003, LOW INTENDED): out-of-32-bit-range Integer literals
  (e.g. `99999999999999999999`) evaluate to empty + `is_valid=false`
  identically in both engines — invalid-expression doctrine, do not "fix".
- Verified-clean fresh seams: Unicode digits (Arabic-Indic/fullwidth/Roman)
  rejected by both engines' toInteger/convertsToInteger/toBoolean; exact
  Decimal division seam (`(2/2).convertsToInteger()` → false: Decimal, not
  Integer — FP-01 fix interplay); temporal/object/Quantity inputs →
  empty/false uniformly; iif criteria riding FP-01/FP-02 equality fixes
  (`1 month = 30 days`, `1 'kJ' = 1000 'J'`, `1 'm2/m' = 1 'm'`) agree in
  both engines; laziness with taken-branch error propagation and dead-branch
  suppression (arithmetic and singleton errors).
- Regression:
  `test_conversion_parity.py::test_integer_conversion_trailing_newline_and_iif_scope_parity_fp06_historian`
  (17 cases, native vs forced fallback).

<a id="K057"></a>

### FP-07 spec-compliance SKEPTIC audit (2026-08-17): §5.5.4/§5.5.5/§5.5.6

Fresh dual-path audit of Date/DateTime/Decimal conversion (129 cases, probe
`~/src/fhir4ds/.temp/qa/fp07_skeptic_2026_08_17/probe.py`, live N1 spec +
official R4 fixtures). One fix (QA-003, MEDIUM): the third `$`-anchor
sibling `longDecimalStringRegex` (misc.py) matched `'5L\n'`, and the
fallback `to_decimal` then raised an unhandled `decimal.ConversionSyntax`
UDF crash on `Decimal('5L')` while native returned empty — exactly the
trap FP-06 HISTORIAN flagged for the FP-07/Long owner. Now `\Z`-anchored;
regression cases appended to
`test_conversion_parity.py::test_integer_conversion_trailing_newline_and_iif_scope_parity_fp06_historian`;
conformance 2832/2832 held. Everything else ZERO parity diffs / zero
violations. Verified clean (do not "fix"): Date→DateTime precision
preservation (`@2015.toDateTime()` → `2015T`, `@2015-02T`, `@2015-02-04T`;
time components empty — comparison vs `@2015-02-04T00` stays empty);
DateTime→Date truncation incl. partial precisions and timezone drop;
toDateTime string grammar strictness (lowercase `t`, space separator,
single-digit month, `+99:00`, colonless `+1099` rejected; `Z`, `±hh:mm`,
>3-digit fractional seconds accepted — identically in both engines);
toDecimal exact Decimal text preserved in BOTH engines at 30+ significant
digits (native keeps full `source_text` past binary64; the FP-06 `\Z`
numRegex fix re-verified: `'1\n'` rejected); `'+5'`→`5.0`, `'00'`→`0.0`,
`-0.0`, `1e3`/`'5.'`/`'.5'`/`NaN`/Unicode digits rejected; Quantity→Decimal
empty/false (§5.5 conversion table defines no Quantity→Decimal);
Boolean→`1.0`/`0.0`; multi-item error → empty; empty input → empty. Three
shared-convention pins (LOW INTENDED, both engines agree, no fixture pins):
- `'2015-02-04T14:34'.toDate()` → `2015-02-04` (strict prose reading would
  return empty for dateTime-shaped strings; same function explicitly
  converts DateTime items, so the lenient reading is defensible).
- `'5L'.toDecimal()` → `5.0` (Long-literal suffix interop convention,
  `longDecimalStringRegex`/`isFHIRPathLongDecimalString`; `'5.5L'` rejected
  in both).
- 1-arg `toDate(s)`/`toDateTime(s)`/`convertsToDate(s)` treat the argument
  as a FORMAT string, not the input value (`convertsToDate('2015')` →
  false: the resource input is evaluated against format '2015');
  `convertsToDecimal` has no 1-arg arity (error → empty, is_valid=False).

<a id="K060"></a>

### preserve authored `Z`

Third personality on §5.5.4–§5.5.6 (123 fresh dual-path cases, probe
`~/src/fhir4ds/.temp/qa/fp07_explorer3_2026_08_17/probe{,2}.py`): converted
temporals as ± operands (both orders), convertsTo* feeding iif/where/select,
roundtrip precision/offset losslessness, toDecimal at the 28-sig-digit
ROUND_HALF_EVEN boundary × FP-01 exact arithmetic (all clean —
`'0.1'.toDecimal() + 0.2 = 0.3` true; `'2.0'.toDecimal() / 3` exact
28-digit text both engines), extension-value/contained/nested-path
conversions, multi-item collections, converted-value equality/ordering, and
is_valid parity. One fix (QA-001, MEDIUM): `FP_DateTime.
_extractDateByPrecision` (engine/nodes.py) explicitly normalized authored
`Z` → `+00:00` when rendering temporal ARITHMETIC results
(`@2020-06-30T23:59:59Z + 1 second` → fallback `...+00:00` vs native
`...Z`); the timezone suffix is now appended verbatim. Authored `+hh:mm`
spelling, plain conversion, and equality were already correct in both
engines; no fixture pins Z-suffixed arithmetic output, so parity governs.
Regression:
`test_conversion_parity.py::test_temporal_arithmetic_preserves_authored_z_suffix_parity_fp07_explorer`.
NOT A BUG pins (do not "fix"): `2 days + date` operand order → empty both
engines; `'2015-02' + 4 days` → month-precision truncation (§6.7 doctrine);
Decimal↔Quantity ordering empty while equality true; precision-mismatched
converted-DateTime equality empty. Conformance 2832/2832 held.

<a id="K061"></a>

### FHIRPath Direct String Helper Semantics

**Fixed in FP-09 HISTORIAN string-search audit (2026-05-16).** Public DuckDB UDFs and the core Python fallback agree for §5.6.1-§5.6.5, and direct helper functions in `fhir4ds/fhirpath/duckdb/functions/string.py` must also preserve FHIRPath singleton String semantics. Do not coerce non-string helper input with `str(value)`, and keep `substring(start == length)` empty per the normative example `'abcdefg'.substring(7, 1) // { }`.

**FP-09 spec-compliance SKEPTIC audit (2026-08-17): §5.6.1-§5.6.5 clean;
index_of helper added.** Fresh dual-path audit (164 UDF checks incl. 18
is_valid forms + direct-helper probe, live N1 §5.6 text): zero parity
diffs, zero spec violations across indexOf/substring/startsWith/endsWith/
contains — case sensitivity, first-occurrence/-1/''→0 indexOf semantics,
substring bounds (start≥len → {}, length overrun → remaining, empty
length {} ignored), emptiness rules, non-String/multi-item error paths,
UTF-8 code-point positions (Latin-1/Greek/CJK/emoji) in BOTH engines, and
the contains-function vs contains-operator grammar distinction
(`.contains(` on a multi-item input is the §5.6.5 function → error →
empty, not the §6.4.3 list operator). One fix: `index_of` was missing
from the direct-helper module while all four siblings existed (3rd
instance of the "engine path audited, exported helper API forgotten"
family) — added with §5.6.1 semantics + `STRING_FUNCTIONS` registration
(`TestIndexOfFp09Skeptic` in `tests/unit/test_string.py`). Shared
convention pins (do not "fix"): `''.substring(0)` → `{}` (start==length
boundary treated as outside; spec ambiguous, no fixture) and negative
start → `{}` (consistent with the CQL-12 Substring invalid-boundary
doctrine). CORRECTION (HISTORIAN rerun, same date): the negative pin
splits by argument — negative START → `{}` in both engines, but negative
or zero LENGTH → the empty STRING `''` in both engines (native
`fn_substring` len<=0 → `{""}`; core `strings.substring` length<=0 →
`""`). Do not conflate them.

**FP-09 spec-compliance HISTORIAN audit (2026-08-17): §5.6.1-§5.6.5
engines clean; direct-helper engine-contract gaps fixed.** Fresh
dual-path probe (`.temp/qa/fp09_historian2_2026_08_17/probe.py`, ~60
checks): zero native-vs-fallback parity diffs across new angles —
sourced-call argument focus (native outer-input evaluation vs fallback
agree for `s.indexOf(field)`, `$this` args, sibling-field args), astral-
plane code points (U+1D400 substring/indexOf/endsWith, 4-byte pairs),
combining sequences, length overrun clamping (byte/code-point boundary),
substring length sign matrix, and 7 is_valid classifications. The FP-09
SKEPTIC `index_of` fix was re-verified (helper + registry + engine
parity). One fix (QA-001, MEDIUM, 4th instance of the "exported helper
API forgotten" family): `fhir4ds/fhirpath/duckdb/functions/string.py`
direct helpers diverged from engine semantics —
`starts_with`/`ends_with`/`contains` crashed with raw `TypeError` on
empty (None) argument collections where engines return `{}` and on
non-String args (engines raise a typed error), `substring(None)`
crashed, and `substring(1, -2)` returned `{}` while BOTH engines return
`''`. Fixed via `_validate_string_arg` (None → empty result, non-str →
`FHIRPathFunctionError`) plus the length<=0 → `''` parity fix.
Regression: `TestStringHelperEngineContractFp09Historian` in
`fhir4ds/fhirpath/duckdb/tests/unit/test_string.py`. Probe-trap note:
`fhirpath()` serializes Integers as strings — write native-path
indexOf expectations as `['1']`, not `[1]`.

**FP-09 spec-compliance EXPLORER confirmation (2026-08-17): §5.6.1-§5.6.5
clean; chunk closed.** Third personality on string search (82 fresh
dual-path adversarial chaining checks + 10 is_valid checks in
`~/src/fhir4ds/.temp/qa/fp09_explorer3_2026_08_17/probe.py`): zero parity
diffs, zero spec violations, conformance 2832/2832 held, no code changes.
Verified-clean seams (do not "fix"): indexOf feeding substring (incl.
indexOf→-1 → `{}`), substring→endsWith composition, startsWith|endsWith
union filters in `where($this...)`, search functions inside select/repeat/
all/exists with `$this`/`$index` (repeat fixpoints terminate via `=`
dedup), wrong-typed FHIR fields (object-valued `Coding.code`, integer
`display`, boolean fields, absent paths) → singleton-String error → empty
identically in both engines, empty/multi-item/non-String expression
arguments → empty both, NFD combining code-point positions (indexOf past
a combining pair → 2), NFC-vs-NFD contains correctly false (no Unicode
normalization — byte/code-point identity), ZWJ and astral-plane
boundaries, 10k-char strings, empty needles (`''.indexOf('')` → 0,
`contains('')` → true). PROBE TRAP: `'a'.repeat($this & 'b')` is an
infinite-growth fixpoint (dedup never converges) — never put unbounded
growth projections in a probe; both engines grow forever, spec-consistently.
Also: `\U0001D400` is NOT a FHIRPath escape (only `\uXXXX` is) — both
engines treat it as literal ASCII text. Chunk tally: SKEPTIC 1 fix +
1 LOW INTENDED, HISTORIAN 1 fix + convention-pin correction, EXPLORER clean.



<a id="FHIR4-143-CI"></a>

## Concurrent fallback recursion budgets

`sys.setrecursionlimit` and `threading.stack_size` affect the process. A logical fallback
operation owns the recursion-budget lock throughout evaluation and restoration. A stack-sized
worker inherits that ownership while its caller waits, so a nested evaluation can delegate
again without waiting for its parent. The worker starts its evaluation after the default
thread stack size has been restored. Each call saves and restores its recursion limit, and
an independent DuckDB worker must acquire the lock even when its requested budget fits the
currently observed process limit. Deep JSON parsing uses the same budget path.

The caller's safe stack capacity decides whether to allocate a worker. The concurrent-budget
and nested-worker tests in `test_operator_parity.py` exercise restoration, independent calls,
and nested `fhirpath_repeat_udf` evaluation.


<a id="V0031-R1-BOUNDARY-EQUIVALENCE"></a>

## Explicit-precision boundaries, exact Quantity equivalence, root-less calls (v0.0.31)

`lowBoundary(p)`/`highBoundary(p)` return the input's type in both engines (`FP_Date`,
`FP_DateTime`, `FP_Time`; native `Date`/`DateTime`/`Time`): a Date input widens to a DateTime
beyond day precision (`@2014.lowBoundary(9)` = `2014-01-01T00`), a Time renders without `T`
(`@T10:30.highBoundary(9)` = `10:30:59.999`), and a precision that is not an Integer, a
Boolean input, or several input items is empty. A precision-0 Decimal boundary renders
without `.0` (`1.587.lowBoundary(0)` = `1`, official cell).

Quantity equivalence (`~`) never compares binary64: same-unit pairs round to the least
precise operand, cross-unit pairs scale in exact Decimal and require `|l - r| <` half the
least precise unit, so the exact-boundary pairs (`1 'cm' ~ 15 'mm'`) are false in both
engines. Multi-item `~` searches a perfect matching (Kuhn's augmenting paths, iterative);
equivalence is not transitive, so a greedy first match is order dependent.

In the native parser a standalone `ofType(...)`/`extension(...)` is a dedicated node whose
input is the implicit context resource, like the dotted form.

<a id="V0033-R1-EQUIVALENCE-TYPING"></a>

## FHIR equivalence rules, exact mass, model-driven typing (v0.0.33)

FHIR R4 §2.9.1.6 changes `~` only: for equivalence a datatype ignores its `id` (a resource keeps
it), a Coding is its `system` and `code` (version, display, userSelected ignored), and two
CodeableConcepts are equivalent on a non-empty intersection of equivalent codings; `=` still
compares every child (`e1 = e2` differing by `id` is false). The two datatypes are recognised by
their element names, because the model types an unmodelled field as `object`.

Mass units are one exact UCUM table (`[lb_av]` = 0.45359237 kg, `[oz_av]` = 0.028349523 kg);
a conversion is never rounded to a whole unit. A quantity with an invalid unit makes `=` and
`!=` empty whichever side it is on (§6.1.1).

`as`/`ofType` are exact when the SPECIFIER is a FHIR primitive (`Patient.gender.ofType(string)`
is empty, official fixture); a datatype specifier keeps §6.3.1 (`id.ofType(Element)` is `id`,
R4 primitives derive from Element). This corrects the K036 sentence above that made the `as
Element` gate permanent: the gate preserves parity with a primitive VALUE, not the fixture rule.
The Python engine reads the generated `models/r4/path2Type.json` for datatypes whether or not a
model is passed; an element NAME decides a type only when every R4 occurrence in that table is a
datatype and the object's keys fit it, because the table omits backbone elements.
