# Invariants and doctrine — fhir4ds/cql

Rules and verified doctrine for this area, moved verbatim from the repository root
`AGENTS.md` (2026-Q2 architecture audit and later notes). Each entry keeps its
original id so it can be cited (`S012`, `K018`). Subsequent corrections reflect current code.
Read the relevant entries when working in this area.

| id | title | status |
|---|---|---|---|
| S029 | CQL-12 EXPLORER launch (2026-08-21) — string operators doctrine |  |
| S036 | CQL-18 re-launch doctrine (2026-08-22): dynamic FHIR list operands |  |
| S038 | CQL-19 SKEPTIC launch doctrine (2026-08-22): list-ops part 2 + union gating |  |
| S101 | A MODEL-QUALIFIED retrieve resolves in its own model, or fails (FHIR4-116, 2026-12-07) |  |
| S106 | Lateral dedup needs a SCOPE CHAIN, not just the current SELECT (2026-11-11) |  |
| K002 | Thread Safety | resolved |
| K003 | CQL Translator Invariants | resolved |
| K004 | CQL Primitive Type and Conversion Boundaries | resolved |
| K005 | CQL Clinical Type Boundaries | resolved |
| K006 | CQL Temporal and Complex Conversion Boundaries | resolved |
| K016 | CQL Boundary Helper String Classification | resolved |
| K017 | CQL Arithmetic Public Surface Parity | resolved |
| K019 | CQL String Operator Boundaries | resolved |
| K063 | CQL Structural Type Operators | resolved |
| FHIR4-143 | Nullable scalar Boolean definitions and population membership | implemented |

<a id="S029"></a>

## CQL-12 EXPLORER launch (2026-08-21) — string operators doctrine
- CQL-12 EXPLORER doctrine: bracket indexing over CHAINED property navigation
  is LIST indexing (CQL 1.5 implicit property traversal), never character
  indexing — `Patient.name.given[0]` → 'Joel', `.code.coding[0].code` →
  '8480-6'. `_is_string_index_source` (fhir4ds/cql/translator/expressions/
  _lists.py) must not admit `fhirpath_text`/`fhirpath_scalar` chains as String
  sources; they lower to the list-returning `fhirpath` UDF + LIST_EXTRACT.
  Literal Strings, String-typed function results, and First()-demoted scalar
  defines keep the string Indexer ('t' of 'Montavon').
- CQL-12 EXPLORER doctrine: SplitOnMatches never includes capture groups in
  its result on ANY engine (Java Pattern.split semantics; no group-inclusion
  clause in Appendix B). The Python fallback filters `parts[::groups+1]` —
  do not reintroduce raw `re.split` results.
- CQL-12 EXPLORER verified-clean seams (dual-engine): empty-needle
  PositionOf=0 / LastPositionOf=length, overlapping substring positions,
  Substring zero-length/''-corners (start>=length→null doctrine), single-char
  Indexer, nested-quantified regex + optional-group substitution + empty-match
  replace, Combine null-element skipping, Concatenate non-String operands →
  typed TranslationError (Table 9-E: no implicit conversion to String).
  ReplaceMatches '$1' with no capture group → typed CQLRegexPatternRejected
  (Java-consistent) — intended.
- Pre-existing LOW drift (both list-index lowerings): negative DuckDB
  list_extract indexes wrap to the list end instead of CQL index<0 → null.

<a id="S036"></a>

## CQL-18 re-launch doctrine (2026-08-22): dynamic FHIR list operands
CQL list operators over RETRIEVED multi-valued FHIR fields (name.given,
telecom.system) must receive the full list projection, not the scalar
`fhirpath_text` lowering (first-node truncation). Centralized in
`_promote_fhirpath_text_list()` (fhir4ds/cql/translator/expressions/_utils.py)
and applied across the list-macro helpers, Equivalent dispatch, the Contains
fallthrough (equality semantics, never substring, over dynamic FHIR paths),
the Exists fhirpath_bool branch, the Distinct fallback, IndexOf dispatch, and
the `flatten` pre-translate. Testing doctrine: chunk operators must be probed
end-to-end through patient-context population SQL with real FHIR resources —
the static-literal surface alone passed three prior personalities while every
dynamic path was broken (exists silently false with data present).
Follow-up (architecture): the scalar-vs-multi-valued property distinction is
not statically modeled in the translator; a multiplicity-aware property
typing layer is the long-term fix.

<a id="S038"></a>

## CQL-19 SKEPTIC launch doctrine (2026-08-22): list-ops part 2 + union gating
FIXED this launch (translator-only; see CQL-19 entry in .ai_loop
GLOBAL_KNOWLEDGE): Length/Tail/Skip/Take/SingletonFrom/Union/ProperlyIncludes
now promote dynamic multi-valued operands (args[0] promotion in
_translate_function_ref; stored-list alias operands skip AST inlining and
rows-coercion; singleton-from recurses into the cardinality CASE with the
typed >1 error; union normalizes operands via _union_operand_as_list + a
list-list Distinct(list_concat) branch; properly includes/in promote before
the list gate with widened _properly_is_list recognition).
CRITICAL GATING INVARIANT: RetrievePlaceholder is rows-shaped but NOT a rows
SQL type — any isinstance-based rows gating in union/set-op dispatch MUST
include RetrievePlaceholder, else DQM retrieve unions collapse to the
jsonConcat fallback with unresolved CTE identifiers (CMS117/122/124/125/130
regression, caught by the recovery gate). Define-level stored-list marking
for unions must be restricted to Property/List operands — resource-define
unions must keep row semantics. NOT A BUG registry: list union with a null
operand returns the OTHER list (cqframework issue #887; cql.hl7.org 2019May
prose "either null -> null" is stale); `null properly included in {'s','u','n'}`
is FALSE per official fixtures (ProperInNullRightFalse) contradicting the
spec prose example — fixtures win; Skip/Take/Tail null LIST -> null, null
count: Skip -> whole list, Take -> empty.

<a id="S101"></a>

## A MODEL-QUALIFIED retrieve resolves in its own model, or fails (FHIR4-116, 2026-12-07)

CQL 1.5.3 (May 2019 STU4) Developer's Guide 3.2 "Multiple Data Models": "If the class name has a
qualifier, then the qualifier specifies the model to be searched, and only that model is used to
attempt a resolution. If the qualifier specifies the name of a model that cannot be found in the
current library, an error is thrown that the referenced model cannot be found. [...] If no exact
match is found, an error is thrown that the qualified class name cannot be resolved."

- The test for "a model the library declares" is the LIBRARY's own `using` declarations
  (`SQLTranslationContext.declared_models`, by local name), NOT the profile registry: a model the
  registry knows but the library never declared (`[USQualityCore.MedicationRequest]` under
  `using FHIR` alone) is an error too. Read it through `context.models_in_scope()`, NEVER
  `context.declared_models` directly: while a function from an INCLUDED library is being
  translated, it answers with THAT library's declarations (CQL 1.5.3 Developer's Guide 3: "Data
  model references are not included from referenced libraries"). A measure that declares only
  `using FHIR` may call an included function whose body uses a model that library declares. The
  inliner marks the library only while it EXPANDS a body; the three sites that TRANSLATE the
  expanded body afterwards wrap it in `context.inlined_library(inliner.library_of(name))`
  (`_functions.py`, `_lists.py` method form, `_query.py` method-invocation list source). The
  first version of this fix checked every retrieve against the INCLUDING library and rejected
  that call — found by code review, not by any gate.
- `_translate_retrieve`: a qualified type resolves through `ProfileRegistry._model_profiles`,
  keyed by (model NAMESPACE, name). The flat `_named_profiles` map cannot answer it — 13 profile
  names are defined by both QI-Core and the US Quality Core models and the flat map keeps one.
  A class the model does not have is a typed `TranslationError` unless it is the base FHIR type
  (`[USQualityCore.Encounter]` is the base Encounter). `FHIR.`/`System.` qualifiers and the
  UNQUALIFIED path are unchanged.
- Entries of the primary QI-Core profile file carry no `namespace` key; `from_json` files them
  under `QICore` (also the versioned file `from_model_config` loads).
- WHAT THIS DOES NOT CHANGE, deliberately: which URLs the meta.profile filter OR-chains and
  whether it is on (`needs_profile_filter`, `profile_filter_urls`, `cte_builder`), which are
  looked up by URL. A URL alone does not say which model named it: several entries share one URL
  (the US Core vital-sign profiles appear in both files with DIFFERENT filter flags), so a
  "prefer the entry whose own URL matches" rule switched `[USCore.BMIProfile]`'s filter OFF
  (a silent widening in qi-core) while switching eleven US Quality Core filters ON — us-core DQM
  fell to 65/74 and ten answers moved. Consequence today: `[USQualityCore.X]` still also matches
  the QI-Core sibling profile, and `[USQualityCore.SimpleObservation]` carries no filter (the
  curated flag is kept per NAME). Scoping that to the model's own entry needs the model carried
  to the filter site and a per-measure look at every answer that moves — OPEN, carded
  separately. Probe rule for this area: measure a rule across every registry URL BEFORE writing
  it (`needs_profile_filter` / `profile_filter_urls` old vs new), then let the DQM answer digests
  judge it.
- NOT A BUG (WP-57, 2026-12-13; this replaces an earlier "LATENT BUG" note here):
  `derived_alias_refs._rewrite_scope` cannot raise `UnboundLocalError` for `rebound` — it is a
  formal parameter of that function (`co_cellvars == ('alias', 'rebound', 'reverse_cols')`, no
  `del rebound`). The CMS156 failure seen under the first, wider attempt was that attempt's
  model check, not this function.
- Referee: `fhir4ds/cql/duckdb/tests/integration/test_fhir4_116_model_qualified_retrieve.py`
  (21), including a corpus guard that every model-qualified retrieve in both gated suites
  resolves under the spec rule (830 sites, 46 (model, type) pairs; the qualifiers are FHIR,
  USCore and USQualityCore, all declared; no measure writes a `QICore.`-qualified retrieve).
  LESSON: that guard was VACUOUS in its first version — it scanned a path that did not exist
  (`Path(__file__).parents[4]` is `fhir4ds/`, the repo root is `parents[5]`), so it passed on an
  empty scan while this file and the PR claimed the corpus was covered; a code reviewer caught
  it. A corpus guard must fail when it finds nothing: assert the directory exists, assert the
  scan is non-empty, and bound what it skips (the three fixture files the parser rejects today
  are named in `_UNPARSEABLE_FIXTURES`). Blast radius: 33 of 121 measures changed SQL (us-core
  only — the CTEs of qualified retrieves are now named for their own model's profile), 0 answers
  changed, 47/47 and 74/74.
- FOUND WHILE WRITING THE INCLUDE TEST, PRE-EXISTING ON dev 624c1969e06, NOT this change: a
  query-bodied function defined in an INCLUDED library and called inside an aggregate lowers
  WITHOUT patient correlation. `define function F(): [Observation] O return O.id` in a helper,
  `Count(Helper.F())` in the measure -> `(SELECT COUNT(*) FROM "Observation" AS O)`: every
  patient gets the corpus-wide count, and the `return O.id` projection is dropped. The same
  function defined in the measure itself, or written inline, is correlated
  (`WHERE O.patient_id = _pt.patient_id`). No gated measure shows it (both suites 100%); carded
  separately. When a new test's expected value looks wrong, check the same expression on `dev`
  before pinning it — pinning `[3, 3]` here would have frozen the leak.
- RESOLVED by WP-56 (2026-12-12): an UNRESOLVABLE CANONICAL in the retrieve terminology position
  (`[Observation: "http://example.org/StructureDefinition/nope"]`, known FHIR profile canonicals
  such as `[Observation: "http://hl7.org/fhir/us/core/StructureDefinition/us-core-blood-pressure"]`,
  empty references `""`/`''`, single-quoted literal URLs, `contains`/`~contains`, `Code '...' from
  "http://..."`, multi-filter retrieves, and promoted functions) now raises a typed
  `TranslationError` naming the unresolvable reference (and suggesting the profiled retrieve type
  from `ProfileRegistry` for known profile canonicals or the declared name when the URL matches a
  declared valueset). Declared `valueset`/`code`/`codesystem` references (including a declared
  valueset whose quoted identifier is a URL) and non-URL legacy short names are unchanged.
  Single source of truth: `expressions/_query.py::resolve_retrieve_terminology` (shared by
  `_translate_retrieve` and `translator.py::_retrieve_promotion_source`) +
  `resolve_additional_retrieve_filter` + `ProfileRegistry.lookup_profile_url`. Referee:
  `fhir4ds/cql/duckdb/tests/integration/test_wp56_unresolvable_retrieve_canonical.py`.

<a id="S106"></a>

## Lateral dedup needs a SCOPE CHAIN, not just the current SELECT (2026-11-11)

The lateral-dedup pass hoists repeated correlated extractions out of a SELECT's
projection/WHERE into a `CROSS JOIN LATERAL`. Two things must agree about which
aliases that lateral may reference, and both must use a CHAIN (this select's
FROM/JOIN aliases **plus every enclosing select's**):

- `_dedup_select` / `_dedup_nested_scopes` (hoisting) — `outer_visible` is
  threaded top-down because dedup recurses children-FIRST; by the time a nested
  select was processed, the parent's `_current_dedup_aliases` had already been
  restored, so a local-only view rejected every candidate that referenced an
  ancestor.
- `_unwrap_scope_unsafe_laterals` (the post-pass that strips unsafe laterals) —
  with a local-only view it would strip exactly the laterals the hoisting pass
  had just legitimately created.

Position rules, because SQL correlation is not uniform: projection/WHERE
subqueries and LATERAL join tables inherit the chain; **FROM-subqueries and
non-lateral JOIN tables get only the ancestors** (they cannot correlate to the
select that owns them).

DuckDB measurement that justifies the chain: a lateral resolves references 2
levels up, 3 levels up, and inside a UNION operand (all bind successfully). The
guard added in 65f4a70c2b3 asserted the opposite ("laterals cannot correlate
past their own SELECT") and cost CMS2 1.34 MB -> 12.95 MB by disabling dedup for
~75 copies of one extraction. After the chain: 12.95 MB -> 1.54 MB.

<a id="K002"></a>

### Thread Safety
Thread-safety mitigations applied in 2026-Q2 remediation:
- `constants.py` — `Constants()` is per-invocation (already safe; no action needed)
- `TypeInfo.model` — deprecated; never set in production code (documented, planned removal)
- `variable.py` — `_VARIABLE_STORES_LOCK` added for double-checked locking
- `profile_registry.py` — `_default_registry_lock` added for singleton init
- `fhir_loader.py` — `_CACHE_LOCK` added for `WeakKeyDictionary` access
- `fhir_model.py` — `_fhir_model_lock` added for singleton init (2026-Q2 refresh)
- `strings.py` — `_MAX_REGEX_LENGTH` guard added against ReDoS
- `strings.py` — `_REDOS_PATTERNS` detector added for nested quantifiers (2026-Q2 refresh)
- `cql/duckdb/udf/string.py` — same ReDoS guards applied to deprecated CQL UDFs

<a id="K003"></a>

### CQL Translator Invariants
The 8 architecture invariants documented in `fhir4ds-private/docs/architecture/translator/AGENTS.md`
remain in effect. Post-remediation status (2026-Q2):
- `SQLRaw` mid-pipeline: **20+ sites eliminated** (CQL-001/002/012-016/018-020/025)
- `to_sql()` mid-pipeline: **8 sites fixed** (replaced with proper AST nodes)
- Silent fallbacks: **Fixed** (context.py warns, cte_builder uses registry)
- Strategy 2 templates: **1 active system** (`fluent_functions.py` `body_sql`) — blocked, requires Task C4
- Hardcoded resource types: **Fully externalized** — fallback set in `queries.py` removed, now uses only `schema.resources.keys()`
- Magic strings: `"Measurement Period"`, `"Patient"`, `"Initial Population"` extracted to module constants (`CQL_MEASUREMENT_PERIOD`, `CQL_PATIENT_CONTEXT`, `_DEFAULT_FINAL_DEFINITION`)
- CQL logical precedence: `and` binds tighter than `or`/`xor`, and `or`/`xor`
  share one left-to-right disjunction level; `implies` is lower precedence than
  disjunction. Parser helpers for precision forms such as `day of <expr>` must
  not let the operand absorb a following logical chain, or measure SQL can wrap
  a Boolean expression in temporal helpers such as `intervalStart(...)`. Keep
  direct macro/UDF truth tables and translated query `let`/`where`/`return`
  population SQL parity-tested on native-loaded and forced Python fallback
  DuckDB registrations.
- CQL logical operators are Boolean-only at the translator boundary. Statically
  known non-Boolean literals, lists, and typed definition aliases must raise a
  translation error for `and`, `or`, `xor`, `implies`, and unary `not` instead
  of relying on DuckDB numeric/string truthiness. Parser-internal `between ...
  and ...` bounds are the exception: lower `between` before validating logical
  operands so the separator `and` is not treated as a predicate.
  Public direct logical macros must also guard their operands instead of
  inheriting DuckDB truthiness, and no-Python/browser-style `logicalImplies`
  must return SQL NULL for malformed Boolean text such as `'yes'`. Static
  logical validation must classify clinical and complex operands (`Code`,
  `Concept`, `Quantity`, `Interval`, `Tuple`) and typed parameters before SQL
  generation so structured non-Boolean values cannot reach raw SQL `AND`/`OR`.
  CQL-04 HISTORIAN fresh rerun added two more guardrails: `as Any` /
  `as System.Any` must not erase a statically known non-Boolean source before
  logical validation, and Patient-context `singleton from (query)` count/value
  subqueries must remain correlated to `_pt.patient_id` so query
  `let`/`where`/`return` logic cannot mix patients.
  CQL-04 EXPLORER found the same erasure risk through `convert ... to Any` and
  non-Boolean function results hidden by `as Any`. Logical operand inference
  must classify CQL conversion/function return types such as `ToString`,
  `ToInteger`, `ToQuantity`, `ToConcept`, temporal constructors, and
  `ConvertsTo*` before SQL generation; only Boolean-returning functions may
  flow into `and`, `or`, `xor`, `implies`, or unary `not`.
- CQL comparison operators must dispatch through semantic operator paths before
  lowering to SQL. `between` is equivalent to `>=` and `<=`, so Quantity,
  temporal, and dynamic FHIR operands must still reach the unit-aware and
  precision-aware comparison helpers. Generic `~`/`!~` must not fall back to
  raw SQL equality for strings, lists, or tuples; use CQL equivalence semantics
  including case/whitespace normalization and element-wise equivalence.
  CQL-18 HISTORIAN relaunch doctrine (2026-08-22): CTE defines have TWO
  physical list shapes that share the inferred CQL type List<T>: (a)
  stored-list defines (static list literals, and dynamic multi-valued
  property defines like `define G: Patient.name.given`, promoted via
  _promote_fhirpath_text_list at define time) whose value column holds the
  WHOLE element list in one row, and (b) query-produced defines
  (`define Q: (from {1,2,3} X return X)`) which are List<Integer> but do
  NOT store a list value. `DefinitionMeta.stores_list_value` is the single
  discriminator — never gate list consumers on `List<` cql_type alone.
  Stored-list consumers: Count/Sum/Min/Max/Avg aggregate over the stored
  list (_translate_aggregate_pre), IndexOf skips the rows-to-list wrap,
  First/Last LIST_EXTRACT the stored list (pre-translate). Dynamic-list
  defines are PATIENT_SCALAR + List<Any>. Both-dynamic
  `includes`/`included in` operands are promoted to list projections before
  the _is_list_operands gate (interval-guarded). First/Last over a static
  String raise a typed TranslationError (§10.8/§10.9 have no String
  overload; LIST_EXTRACT over VARCHAR silently slices characters — was
  First('final')→'f'). Multi-valued navigation over a retrieve define
  (O.component, O.component.code.coding.code) collapses to one dotted path
  via _resource_rows_navigation and aggregates
  flatten(LIST(from_json(fhirpath(...)))) per patient when any path segment
  is 0..* per FHIRSchemaRegistry.is_multi_valued_element (prefix-walked
  cardinality; schema element table only stores ~3 levels). NOT A BUG:
  `O.component.code.code` navigates a nonexistent `code` child of
  CodeableConcept — empty/false is spec-correct FHIRPath behavior; the valid
  path is component.code.coding.code. `_is_list_operands` recognizes
  _is_list_returning_sql operands (from_json list projections, LIST()
  subqueries) so list SQL never falls into interval dispatch.
  CQL-18 EXPLORER relaunch doctrine (2026-08-22): (1) deep multi-valued
  navigation defines (`define CC: Obs.component.code.coding.code`) are
  PATIENT_SCALAR stored-list CTEs via the `stores_patient_list` marker set in
  _resource_rows_navigation — the PATIENT_MULTI_VALUE wrap drops the outer
  patient correlation and produces an invalid GROUP BY; (2) `stores_list_value`
  is ALSO inferred from the translated SQL shape
  (_definition_result_is_list_returning) for alias-of-list-op defines
  (`define A2: distinct A_Lit`) — AST/List<-typing alone missed depth-2
  aliases (First(A2) returned the whole list); (3) includes/included-in
  singleton overload must route to the contains macro (null elements equal);
  list-list typed-null operands return SQLNull at the expression level — the
  Boolean population membership maps null to false in the final projection.
  Scalar Boolean CTE values remain nullable for CQL consumers, as specified in
  [FHIR4-143](#FHIR4-143);
  (4) inline chained list operators require `_is_single_list_expr` to
  recognize list-producing SQL (set-op macros, flatten, list_value,
  list_slice) and `_promote_list_setop_scalar_operands` to promote scalar
  operands beside list operands to singleton lists (App B list promotion);
  (5) heterogeneous String/numeric/Boolean list literals raise a typed
  TranslationError at translate time (_validate_list_selector_common_type);
  int+Decimal mixing stays legal (common Decimal supertype).
  CQL-10 re-launch doctrine (2026-08-21): High/LowBoundary Decimal semantics
  follow the HL7 reference implementation (append 99999999/00000000 then
  setScale(precision, DOWN)) — HighBoundary(1.587,2)=1.58 even though v2 spec
  prose says 1.59; fixtures/reference outrank prose. Ceiling/Floor return
  Integer with null beyond Integer extent; Exp/Ln/Log return scale-8 Decimal;
  mixed Integer+Long arithmetic promotes to BIGINT (Long literals inside INT32
  range otherwise lose typing and raise INT32 OutOfRangeError).
  CQL-10 HISTORIAN FIX doctrine (2026-08-21): Decimal boundary results are
  exact-Decimal end-to-end — the translator transports High/LowBoundary via
  VARCHAR→DECIMAL(38,8) (never DOUBLE), and the Python UDFs
  (`udf/math.py` highBoundary/lowBoundary) return exact boundary TEXT for
  DECIMAL-typed inputs (matching the native extension's string contract);
  any `float()` round-trip corrupts >15-significant-digit values and breaks
  the official LowBoundaryDecimal scale-8 rendering (1.58700000). Statically
  String/Boolean operands for the arithmetic family (Abs/Ceiling/Floor/Exp/
  Ln/Log/High/LowBoundary and binary `/ ^ * -`) raise a uniform typed
  TranslationError via `_validate_static_arithmetic_operands` /
  `_operators.py` static guard; null/Any/dynamic operands pass through to
  runtime null semantics. Validation harness trap: probe scripts under
  `.temp/` run with sys.path[0]=script dir, so `fhir4ds` resolves from
  site-packages — always validate with `PYTHONPATH=~/src/fhir4ds`.
  CQL-09 SKEPTIC doctrine (2026-08-21): composite EQUALITY must preserve
  uncertainty — `{1, null} = {1, 2}` is null (null-null list elements are
  equal, one-sided null elements are uncertain), and interval equality via
  Start/End treats a one-sided CLOSED null bound (`Interval[1, null]`) as
  unknown (null) while a one-sided OPEN null bound (`Interval[1, null)`) is
  unbounded (false). The null-element CASE lives inside
  `CQLListEqualEq`/`CQLListEqualTemporalEq` only; `CQLListElementEqual`
  keeps one-sided null → FALSE because `in`/`contains`/`except`/`distinct`
  pin the not-contained doctrine. Dual-engine: `Interval::equals_nullable`
  (interval.cpp) and `_interval_bound_equals_nullable` (udf/interval.py)
  must stay in lockstep; rebuild + deploy the cql.duckdb_extension after
  native edits. NOT A BUG (spec erratum): CQL 1.5 examples
  `ListNotEqualIsNull` and `DateTimeWithMillisecondsEqualIsNull` contradict
  the normative algorithm text (and `ListEqualIsTrue`); the implementation
  follows the algorithm (`{null,1,2,3} != {null,1,2,3}` is false under
  not(=true); day-precision mismatch is false even when ms precision is
  absent). Also verified conformant and NOT to be "fixed": exact-Decimal
  `0.1 + 0.2 = 0.3` is true; `3.5 'cm2' != 3.5 'cm'` is null while
  `!~` is true; `1 !~ '1'` is true (~ of type mismatch is false).
  CQL-09 HISTORIAN doctrine (2026-08-21): composite list ELEMENTS must also
  preserve uncertainty — `{{1, null}, {2}} = {{1, 2}, {2}}` is null (nested
  list elements recurse into list equality) and `{Tuple {a: 1, b: null}} =
  {Tuple {a: 1, b: 2}}` is null (tuple elements compare field-wise with `=`).
  Implemented in `macros/list.py` via `CQLNestedListEq{Elem,Temporal}` +
  `CQLJsonEq{Elem,Temporal}` (JSON[]-normalized, subquery-free so they are
  lambda-legal) and `CQLTupleValueEqual` (json_each field-wise 3VL) wired into
  the `CQLListEqual{Eq,TemporalEq}` element CASE and `CQLListElementEqual`.
  DuckDB constraints that shaped the design: macros cannot recurse (syntactic
  expansion), correlated UNNEST and subqueries-in-lambdas are unsupported, and
  `range()` is half-open with BIGINT args. Documented boundary: nested
  clinical/quantity/interval JSON objects at depth >= 2 and lists nested
  deeper than 2 levels compare uncertainty-preserving (equal-shape TRUE else
  NULL), never definitely-wrong. Numeric JSON leaves compare via
  DECIMAL(38,8) so `1.0` vs `1` is TRUE across json_type DOUBLE/UBIGINT.
  NOT A BUG: `Code { code: null, system: 's' } =` same → true — §9.4 Equal
  does not define Code equality (only ~ does); consistent with the pinned
  CQL-02 absent==explicit-null doctrine. Conformant (do not "fix"):
  `@2012-01-01T12:00 < @2012-01-01T12:00:00` → null (one side lacks seconds
  precision); `-1 'm' < 1 'cm'` → true (unit-aware −100 cm < 1 cm).
  CQL-09 EXPLORER doctrine (2026-08-21): bare numeric literals vs STATIC
  Quantity literals promote to unit-'1' quantities (CQL 1.5 Table 9-E) and
  compare unit-aware in `_operators.py` — `1 = 1 'm'`/`1 < 2 'm'` → null
  (§9.5), `1 ~ 1 'm'` → false, `1 !~ 1 'm'` → true (§9.7 never null; was a
  BinderException), `1 = 1 '1'` → true. DYNAMIC FHIR quantities vs bare
  numerics intentionally keep the numeric path: FHIRHelpers unit
  `Coalesce(code, unit, '1')` admits non-UCUM display strings (CMS72
  fixtures carry `unit: "0"` with no code) and official eCQM fixtures pin
  numeric comparison (`INR.value as Quantity > 3.5`); a global promotion
  regressed CMS72/CMS190 by one patient each. Stale doctrine corrected:
  `5 'mg' = 5` is now null (was pinned True). Equivalent (~) on temporals
  at differing precision → false (not null); seconds+milliseconds are one
  combined decimal precision; offsets compare as instants. Code/Concept
  ordered comparisons → null (§9.10 type list); `true > false` → true
  (unspecified, FHIRPath-consistent). Deferred: UCUM-validity-gated numeric
  fallback inside `quantity_compare` (dual-engine) to extend the promotion
  to dynamic quantities.
  CQL-11 SKEPTIC doctrine (2026-08-21): TruncatedDivide (`div`) must lower
  through the exact `cqlDivide` core + `TRUNC` + typed `TRY_CAST`
  (INTEGER/BIGINT for Integer/Long operand pairs, DECIMAL(38,8) core for
  Decimal/dynamic) — never DuckDB's DOUBLE `/` promotion, which made
  `0.3 div 0.1` → 2 (spec 3) and lost Long-range exactness/overflow-to-null.
  `mathPower` (python udf/math.py AND native cql/math.cpp math_power) must
  emit sub-1e-4 magnitudes in fixed `%.8f` notation: DuckDB's
  VARCHAR→DECIMAL(38,8) cast rounds scientific text like '9.09e-10' UP to
  1E-8, so Power(2,-30) must return 0.00000000, not 0.00000001 (native
  rebuild + md5-verified deploy required after the C++ edit).
  `Precision` numeric literals (Integer/Long, not just Decimal raw_str) must
  reach `CQLPrecision` as VARCHAR text — a raw INTEGER literal raises a
  native BinderException while the Python path duck-types it to 0.
  CQL-14 EXPLORER doctrine (2026-08-21): timing-phrase qualifiers follow the
  CQL 1.5 grammar `'same' dateTimePrecision? (relativeQualifier|'as')` — the
  parser must never consume a token assuming `as` (it silently rewrote
  `starts same day or after` to same-as equality, and `starts same or after`
  ParseError'd), and `_translate_tail_operators`'s `" or " in operator`
  prefix heuristic must not route the same-family into quantity-offset
  semantics. `starts/ends on or before|after <prec> of X` must compare BOTH
  bounds at the specified precision via cqlSameOrBeforeP/cqlSameOrAfterP —
  never hardcoded DATE casts (false negatives at year/month). NOT A BUG:
  `qualifier same <prec> as Interval[...]` is SameAs(bound, interval-as-
  singleton) per reference cql-to-elm (start AND end must match; right bound
  only reduced by explicit trailing `start of`/`end of`); `Today() <= Now()`
  → null is implicit-conversion precision uncertainty; DateTime − DateTime
  has no Subtract signature (use duration between).
- Dynamic FHIR choice values compared to numeric literals must use
  `fhirpath_number`, not `fhirpath_text` plus `TRY_CAST`; a `valueString` of
  `"5"` is not numeric evidence. Dynamic `Observation.value` Quantity
  comparisons against static CQL quantities should first route JSON Quantity
  values through `parse_quantity`/`quantity_compare`, with primitive numeric
  fallback only for non-Quantity choices. Retrieve/precomputed-column
  optimization must preserve these guards: do not replace `fhirpath_number`
  with a non-numeric precomputed column, and cast optimizer-created scalar
  subqueries before numeric literal comparisons.
- Dynamic FHIR choice values used in arithmetic must follow the same numeric
  discipline: `value`/`value.*` paths use `fhirpath_number`, not
  `fhirpath_text` plus `TRY_CAST`, and untyped Quantity choices must not be
  silently reduced to scalar numbers. CQL `+` must not fall into string
  concatenation when either operand is numerically typed. Quantity plus/minus a
  scalar is not date arithmetic; return NULL for definitely non-temporal peers
  while preserving date/time plus time-valued Quantity for temporal and
  aggregate/query-derived expressions.

<a id="K004"></a>

### CQL Primitive Type and Conversion Boundaries
`System.Any` is the maximal CQL supertype; `x is Any` must lower to a non-null
test and must not fall through to FHIR resource-type JSON extraction for
primitive values. Integer and Long literals must enforce their CQL ranges,
including signed minima represented as unary negation. Decimal literal SQL must
preserve authored precision when the parser kept `raw_str`.

CQL-01 SKEPTIC found two primitive lexical fragility points. The CQL string
escape table includes `\/` and ``\` ``; those must decode to `/` and backtick
instead of preserving the backslash. Long literals use the uppercase `L` suffix
from the official `LONGNUMBER` grammar; lowercase `l` after digits is invalid
numeric-suffix junk and must not tokenize as `Long`.

CQL-01 HISTORIAN found that scalar primitive parameters must preserve both
compile-time defaults and declared CQL type metadata. Do not lower
`parameter P Integer default 5` or supplied scalar bindings to an untyped
`getvariable()` VARCHAR path before primitive `is`/`as` or arithmetic; defaults
should compile as typed SQL expressions and required runtime scalar parameters
should be cast according to their declared primitive type.

CQL-01 HISTORIAN (2nd pass, 2026-08-19) found numeric-semantics traps on the
primitive arithmetic/aggregate surface. (1) Scalar `/` must lower to the
exact `cqlDivide` UDF (macros/math.py): DuckDB's native `/` ALWAYS promotes
DECIMAL operands to DOUBLE (9.9 / 3.0 -> 3.3000000000000003), and exact
base-10 division is inexpressible in DuckDB SQL. (2) List `Sum` must use
DuckDB's native exact list sum (HUGEINT / DECIMAL(38,8)) with TRY_CAST to
INTEGER/BIGINT for integral element types — never the DOUBLE
list_transform path (Sum({maximum Long, 1}) must overflow to null, not
silently lose precision). `Avg` = cqlDivide(exact_sum, non-null count).
(3) HAZARD: any expression newly returning DECIMAL(38,8) breaks DuckDB
COALESCE/CASE sites that mix it with VARCHAR dynamic FHIR values (binder
error, regressed 7 DQM measures) — extend `_translate_coalesce`'s
`_is_numeric_expr` when adding DECIMAL-returning surfaces. (4)
`maximum/minimum T` FunctionRefs carry their result type via a bare
Identifier arg; `_function_return_type` resolves both Identifier and
NamedTypeSpecifier forms.

CQL-01 EXPLORER found a fragile `Any` materialization boundary. Scalar
primitive definitions asserted `as Any` or `as System.Any` must remain
patient-scalar `value` projections in `definition_meta`; final population SQL
must not reclassify them as resource-shaped CTEs and select `.resource`.

CQL-01 EXPLORER fresh rerun (2026-08-19, spec-compliance campaign) fixed the
definition-alias numeric arithmetic boundary in
`fhir4ds/cql/translator/expressions/_operators.py`. When an arithmetic operand
is a definition-alias scalar subquery `(SELECT sub.value FROM "CTE" ...)` and
the other operand is numeric, the old code forced `TRY_CAST(... AS DOUBLE)`,
which (1) broke exact Decimal semantics through alias chains (`define N: M +
0.2` → 0.30000000000000004) and (2) promoted Integer/Long alias values to
DOUBLE so the CQL overflow-to-null rule could not fire (`define I:
2147483647; I + 1` → 2147483648.0). The cast is now driven by
`definition_meta[cte].cql_type`: Decimal → `DECIMAL(28,8)` (spec-exact
20+8 digits); Integer/Long compute in `DECIMAL(38,0)` and the result is
narrowed with `TRY_CAST` back to INTEGER/BIGINT so overflow yields NULL
(DuckDB rejects `TRY()` around scalar subqueries, so the literal path's
TRY-wrap cannot be reused here). Unknown-typed subqueries keep the DOUBLE
fallback. Covered by `TestDefineAliasArithmeticExactness` in
`fhir4ds/cql/tests/unit/test_cql01_primitive_types.py`.

CQL-08 EXPLORER doctrine (2026-08-21): query-valued `is (not) null` is
EXISTENTIAL (row presence over the lowered subquery), NOT the strict-spec
List-never-null constant — official eCQM content (CMS2/CMS771/CMS130 use
`( "Most Recent X" Q where ... ) is not null` as a non-emptiness test) and
the DQM fixtures encode that expectation; constant-folding per Appendix B
prose regressed DQM 47→41 and was reverted. Literal-list path stays
strict-spec: IsNull({})=false, IsNull({null})=false, IsNull(null as
List<T>)=true. Pinned in test_nullological_parity.py. Also found (deferred,
QA-003): a query alias colliding with a library define name mis-resolves
(define D + `from {} D return D` emits `FROM "D"` — Catalog Error). Coalesce temporal-family note: Date and
DateTime share one partial-precision ISO string space (ToDateTime(Date) is
identity), so a Date value selected from a mixed Date/DateTime Coalesce is
runtime-identical to its DateTime promotion — representation only, NOT A BUG.
Division-by-zero nulls feed Coalesce correctly on both engines
(Coalesce(P.multipleBirthInteger / 0, 42) -> 42 through real retrieves).

CQL-08 nullological doctrine (SKEPTIC, 2026-08-20; Coalesce arity SUPERSEDED
by FHIR4-44, 2026-11-24): Coalesce static operands mixing String-family with
Integer/Long/Decimal raise a uniform TranslationError in either order (spec:
arguments implicitly castable to a common type; DuckDB's COALESCE binder was
order-dependent). `<2` scalar args rejects (single-arg is the Appendix B
`List<T>` overload).

**COALESCE SCALAR ARITY IS CAPPED AT FIVE (FHIR4-44, 2026-11-24) — this
supersedes the CQL-08 SKEPTIC conclusion "variadic with NO upper bound".**
The CQL-08 session read §Coalesce prose ("first non-null result in a list of
arguments") and concluded the former 2..5 scalar-arity cap was a spec
violation; it was not. Appendix B §Coalesce declares a CLOSED signature list,
verbatim and identically in CQL 1.5
(https://cql.hl7.org/2019May/09-b-cqlreference.html §4.1) and the current 2.0
R2 STU 1 (https://cql.hl7.org/09-b-cqlreference.html#coalesce):

    Coalesce<T>(argument1 T, argument2 T) T
    Coalesce<T>(argument1 T, argument2 T, argument3 T) T
    Coalesce<T>(argument1 T, argument2 T, argument3 T, argument4 T) T
    Coalesce<T>(argument1 T, argument2 T, argument3 T, argument4 T, argument5 T) T
    Coalesce<T>(arguments List<T>) T

— four scalar overloads (2..5) and ONE unbounded list overload. The spec's own
example supplies the consequence: `define CoalesceError: Coalesce(null, 15,
null, null, null, null) // more than 5 inputs must be represented as list`,
and the official fixture
`CqlNullologicalOperatorsTest.xml::CoalesceMoreThanFiveArgs` marks that call
`invalid="semantic"`. So a sixth SCALAR argument matches no signature and is a
SEMANTIC error, not a runtime null and not a valid call.

Implemented in both surfaces at the AUTHORED-CQL-argument boundary (so one
list argument that expands into six SQL `COALESCE` arguments is still the list
overload):
`_functions.py::_validate_coalesce_scalar_arity` (module constant
`_COALESCE_MAX_SCALAR_ARITY = 5`, called from `_translate_function_ref`'s
coalesce branch and again at the `_translate_coalesce` choke point) and
`udf/logical.py::Coalesce` (`_COALESCE_MAX_SCALAR_ARITY` for the public UDF —
the C++ extension registers only the legacy `logicalCoalesce`, so the Python
UDF is the authority on both connections). Message text: "Coalesce has no
scalar overload with more than 5 inputs (got N): ... represent more than 5
inputs as a list". Invariants preserved: `Coalesce(List<T>)` unbounded (6, 9,
N elements), `<2` scalar args rejects, and one-list→six-SQL-args stays legal.
Official gate 2035/2043 → **2036/2043** with exactly
`CoalesceMoreThanFiveArgs` flipping; DQM qi-core 47/47 and us-core 73/73
unchanged (no 6+ scalar `Coalesce` exists in either corpus — re-verified with a
paren-balanced scan, not a line grep). Pinned by
`test_nullological_parity.py::test_cql_coalesce_scalar_arity_capped_at_five_fhir4_44`
plus the amended arity/value tests in that file. Do not re-assert "variadic
with no upper bound" without re-reading the signature list AND the example.

CQL-08 NOT A BUG registry: IsTrue/IsFalse on non-Boolean operands return false
(never null, no SQL truthiness — pinned by
test_cql_infix_is_true_false_rejects_sql_truthiness);
the `IsNotNull` function macro is a harmless superset of the spec's
`is not null` operator form. Expression-level Coalesce(all-null) defines stay
NULL — only population membership SQL applies the CQL-04 null→FALSE encoding.

CQL-08 addenda (HISTORIAN, 2026-08-20): (1) The Coalesce static type-family
guard now propagates through nesting — `_infer_static_cql_type_for_logical_operand`
infers a `coalesce` FunctionRef's return type from its first non-Any argument
(spec: common type of the arguments), so `Coalesce(1, Coalesce(null,'a'))`
raises the same typed TranslationError as the flat form instead of leaking a
raw DuckDB binder error at execution. (2) DOCTRINE CORRECTION superseding the
CQL-07 master "Decimal converts by truncation" claim: CQL 1.5 Appendix B
Table 9-E defines NO Decimal→Integer/Long conversion and `ToInteger` has no
Decimal overload (Boolean/String/Long only; verified live against cql.hl7.org,
verbatim Table 9-E Decimal row). `ToInteger(Decimal)`/`ToLong(Decimal)` → null
and `ConvertsToInteger/Long(Decimal)`/`CanConvert(Decimal, Integer/Long)` →
false, on both native and python surfaces; explicit truncation is the separate
`Truncate` operator. Guarded by
`test_cql_to_integer_long_reject_decimal_cql08_historian`. (3) QuantityToString
calendar-keyword pin: `convert 38 'weeks' to String` renders `38 weeks`
(calendar-duration keyword bare, per the CQL-06 macro doctrine); UCUM units
stay quoted (`37 'cm'`).

NOT A BUG (CQL-01 EXPLORER, 2026-08-19): out-of-extent Decimal literals
(beyond the `(10^28-1)/10^8` maximum-Decimal prose, up to 28 integer digits)
are intentionally accepted at translation. The official
ValueLiteralsAndSelectors.xml fixtures pin 28-int-digit literals as VALID;
official fixtures outrank the prose (a stricter extent check regressed 3
official CQL tests to 1703/1706 and was reverted). The parser's existing
boundary (parser.py:1596: ≤28 integer digits, 29+ raises) is the
fixture-compatible policy. Also spec-correct: `ConvertsToBoolean('yes')` is
true — CQL 1.5 Table 9-F lists true/t/yes/y/1 and false/f/no/n/0,
case-insensitive.

CQL string-to-Integer/Long conversion accepts only the integer string grammar
`^[+-]?[0-9]+$`. Decimal-looking strings such as `"1.0"` and `"1.5"` return
null/false for `ToInteger`/`ConvertsToInteger` and `ToLong`/`ConvertsToLong`
rather than rounding or throwing. `ToInteger`, `ToDecimal`, `ToBoolean`, and
`convert ... to <primitive>` must route through the spec-aware DuckDB
macro/UDF surface rather than generic DuckDB `TRY_CAST`; invalid conversions
return NULL/false and must not raise. Keep the native-loaded DuckDB connection
and forced Python fallback connection parity-tested for these public functions.

CQL primitive `as` is a type assertion, not a conversion. Matching primitive
types return the original value, `as Any` returns any non-null input, and
mismatched primitive assertions such as `5 as String`, `'5' as Integer`, or
`true as Integer` must translate/execute as SQL NULL. Dynamic FHIR or measure
value expressions may be physically `VARCHAR`; primitive `as` over those values
must use shape guards plus `TRY_CAST` so matching runtime values become typed
SQL results for downstream arithmetic while mismatches remain NULL. For direct
FHIR choice values, SQL text shape is not type evidence: use FHIRPath
`type().name` to distinguish `valueInteger` from `valueString`. For
materialized primitive definitions, preserve/infer `definition_meta.cql_type`
and use that metadata for `is`/`as` instead of reclassifying all projected
values as strings.

CQL-05 HISTORIAN confirmed the `cast X as T` prefix is distinct from nullable
`X as T`. The parser should preserve `BinaryExpression.strict=True` for
`cast`, and translated strict casts must evaluate the same type predicate used
by `is T`: matching values pass through, while mismatches raise a
`CQL strict cast failed` DuckDB runtime error instead of returning SQL NULL.
Keep this separate from `as`, which remains a null-returning type assertion.
CQL-05 EXPLORER added that function inlining/substitution must preserve the
same `BinaryExpression.strict` flag; otherwise `define function F(x Any): cast
x as String` silently degrades to nullable `as` after inlining.

The CQL lexer must reject no-whitespace junk after numeric literals, including
`1LL`, `1.0L`, and `1day`. Whitespace-separated tokens are parsed by the query
grammar and should be evaluated there, not treated as numeric suffixes.

<a id="K005"></a>

### CQL Clinical Type Boundaries
CQL Code selectors and named code references must preserve CQL Code shape as
JSON values with `code`, `system`, and optional `display`; do not lower new
paths to the legacy `system|code` string form. `ToConcept()`, clinical `is`,
and clinical `as` depend on that shape in both native-loaded DuckDB and forced
Python fallback execution.

Clinical operator implementation is a fragile area for CQL-21: keep all
Age/AgeAt/CalculateAge/CalculateAgeAt precision variants registered and
translator-routed consistently, including weeks/hours/minutes/seconds. Static
Code/Concept membership in CodeSystem/ValueSet and ExpandValueSet must not be
treated as generic SQL `IN` or resource-path `in_valueset` calls over clinical
JSON; preserve CQL clinical equality/equivalence semantics at those boundaries.
CQL-21 SKEPTIC remediation added regression coverage in
`fhir4ds/cql/duckdb/tests/integration/test_clinical_operator_parity.py`; extend
that parity file whenever adding clinical operator surfaces.

CQL-21 HISTORIAN launch (2026-08-23) closed the remaining §22.21 VARCHAR
consumers: uncertainty-capable operands (age family, cqlDurationBetween)
must never reach CQLListContainsEq, list_min/list_max, LEAST/GREATEST, or
SQL unary minus unprepared. `age in {literal list}` lowers to an OR chain
of `cqlUncertainCompare(x, e, '=')`; unary negation lowers to
`cqlUncertainMultiply(x, '-1')` (the old cqlDurationBetween-only BIGINT
cast silently NULLed uncertain ranges and was removed); scalar and list
Min/Max lower through `cqlUncertainMin/Max` and
`cqlUncertainListMin/ListMax` (interval-aware: Min = [min of lows, min of
highs], Max = [max of lows, max of highs]; nulls ignored; crisp
collapses). All are dual-engine (Python `udf/datetime.py` + native
`cql_extension.cpp`). Known limitation (LOW, deferred): uncertain elements
inside DYNAMIC (non-literal) lists still lower to CQLListContainsEq.
Deployment hazard observed twice now: site-packages
`cql.duckdb_extension` can silently revert to a stale binary between
sessions — verify md5 parity (build == repo bundle == site-packages) at
launch start, not only after a rebuild.

CQL-21 EXPLORER fixed the same fragility for dynamic FHIR clinical values:
resource-backed expressions such as `O.code in LOINC` must not fall through to
generic SQL `IN` against the structured CodeSystem literal. They now lower to a
resource/path CodeSystem membership predicate. Keep native/Python fallback
parity coverage for both direct dynamic paths and `as Concept` dynamic paths.

`ExpandValueSet(ValueSet)` is list-returning. Translated CQL chains such as
`Count(ExpandValueSet(VS))` must count expanded Code elements in both
native-loaded and forced Python fallback registrations. Raw direct DuckDB
`Count(...)` currently remains DuckDB's row aggregate; do not shadow it with a
macro unless `COUNT(DISTINCT ...)`, `FILTER`, window, and row-aggregate syntax
remain intact.

ValueSet and CodeSystem references must preserve structured clinical value
shape in value/type contexts (`id`, `name`, and optional `version`) and
definition metadata must keep their clinical CQL type. Terminology membership
boundaries are the exception: before calling `in_valueset`, unwrap structured
ValueSet JSON back to the canonical URL, including function-inlined parameters
and fluent builders such as `hasPrincipalDiagnosisOf` and
`hasPrincipalProcedureOf`.

`Code` and `Concept` are distinct clinical types and are not `Vocabulary`.
`Vocabulary` is satisfied by `ValueSet` and `CodeSystem` only. Clinical `as` is
a type assertion, not a conversion: exact matches pass through, `Vocabulary`
accepts `ValueSet`/`CodeSystem`, and mismatches such as `Code as Concept` or
`ValueSet as CodeSystem` must return SQL NULL.

CQL-02 SKEPTIC found three clinical-type regression traps: declared clinical
parameter types must feed the same static `is`/`as` path as definition metadata;
`ToConcept(Code)` propagates `Code.display` to `Concept.display` and rejects
non-Code JSON shapes such as Quantity; and `ToConcept(List<Code>)` must route to
a list-aware helper/overload rather than `ToConcept(VARCHAR[])` binder errors.
Static null Code/String/Concept membership in ValueSet or CodeSystem returns
false, not SQL NULL or generic `IN` SQL.
CQL-02 HISTORIAN rerun found the ValueSet `codesystems { ... }` declaration
clause was missing. The CQL parser must accept one or more CodeSystem
identifiers after a ValueSet id/version, reject empty or trailing-comma override
lists, and preserve those overrides as structured `codesystems` entries in the
runtime `System.ValueSet` JSON using the referenced CodeSystem id/name/version.
CQL-02 EXPLORER found clinical assertion chains can erase concrete value shape
if only the asserted supertype is tracked. `ValueSet as Vocabulary` and
`CodeSystem as Vocabulary` must still satisfy downstream `is ValueSet` /
`is CodeSystem` and `as ValueSet` / `as CodeSystem`, because the runtime value
remains the original concrete subtype. Clinical aliases through `as Any` should
inline static Code/Concept/ValueSet/CodeSystem definitions for direct
translation instead of generating standalone patient-correlated CTE lookups.
Static Concept instance equivalence must read `Concept { codes: { ... } }`
lists and compare by Code system+code intersection, not route Concept JSON
through FHIR resource-path predicates.
CQL-02 EXPLORER fresh rerun (2026-06-30) found that clinical equivalence
(`~`/`!~`) and clinical equality (`=`/`!=`) over **top-level define aliases
wrapping inline clinical literals** (e.g., `define C: Code 'x' from CS`
followed by `define Test: C ~ Concept { codes: { ... } }`) was not folded at
translation time. The `_static_clinical_value_object` and `_resolve_code_ref`
helpers in `fhir4ds/cql/translator/expressions/_operators.py` only consulted
`context.get_code` (which sees named `code`/`concept` DECLARATIONS), not
`context.expression_definitions` (which stores top-level define bodies). With
no static value resolved, the translator emitted a generic SQL CASE whose
final ELSE arm was raw JSON string equality, comparing a Code JSON shape
(`{"code":...,"system":...}`) against a Concept JSON shape
(`{"codes":[...]}`) which always evaluates to False. Both helpers now fall
back to `self._definition_source_ast(name, node)` and recurse on the
definition's CQL AST when `get_code` returns None. The fix is general — it
covers any top-level define whose body is a CodeSelector or Concept
InstanceExpression, including through `QualifiedIdentifier` (library-qualified
define references). Regression coverage in
`test_clinical_type_parity.py::test_cql_clinical_equivalence_folds_define_alias_operands_cql02_explorer`.
Keep this parity-tested on native-loaded and forced Python fallback
registrations.

CQL-02 SKEPTIC fresh rerun (2026-08-19, spec-compliance campaign) found four
clinical-type spec divergences, all shared by Python fallback and native C++
(translator-layer): (1) Code/Concept `~` compares code+system case-SENSITIVELY
(`_code_key` in `_operators.py::_translate_equivalence_op`) although spec defines
Code equivalence via String equivalence (case-insensitive, whitespace-normalized);
(2) `Concept { codes: { "NamedCode", ... } }` double-serializes named-code members
as JSON strings inside the codes list (generic instance path in
`_lists.py::_translate_instance_expression`), so `Count((...).codes)` sees 1 element
for 2 codes; (3) the `.codes` accessor on Concept values lowers to
`fhirpath_text(<concept>, 'codes')` returning ONE code instead of List<Code>
(`Count(concept.codes)` → 0); (4) a top-level define of a static clinical literal
referenced by alias emits a patient-correlated subquery against a patient-id-less
CTE (`(SELECT sub.value FROM "CodeDef" ... WHERE sub.patient_id = _pt.patient_id)`
while the CTE is `AS (SELECT '<literal>')`) — Binder error end-to-end; the same
shape mismatch pre-exists for String/Integer literal defines. Static
Code-in-CodeSystem membership remains structural (system match, no expansion) —
intended gap without terminology data. Probe:
`.temp/qa/cql02_skeptic_fresh_probe.py`.

All four were RESOLVED in the same launch (CLEAN exit, conformance
2832/2832): (1) `_cql_string_equivalence_key` (casefold + whitespace
normalize) now feeds `_code_key` in `_translate_equivalence_op`; (2)
`_fold_static_concept_instance` in `_translate_instance_expression` builds
structured Concept JSON for statically resolvable members; (3)
`_fold_static_clinical_property` (in `_translate_property`) folds
`.code/.system/.version/.display/.codes` on static clinical values —
`.codes` emits a SQLArray List<Code> so `Count(concept.codes)` works, and
`_static_clinical_value_object` folds ToConcept(Code)/ToConcept(List<Code>);
(4) static clinical literal defines inline at a single choke point at the
top of `_translate_identifier` (helper `_is_static_clinical_definition`,
recursive through clinical define chains). Regression coverage: four new
dual-backend `test_cql02_skeptic_*` tests in
`fhir4ds/cql/duckdb/tests/integration/test_clinical_type_parity.py`
(including full-pipeline `translate_library_to_sql` execution). Followup
(out of chunk): generic String/Integer literal defines referenced by alias
still Binder-error (`define S: 'hello'; define T: S`) — same
patient-id-less CTE shape mismatch, CQL primitives scope. Two stale test
expectations contradicting CQL-01 doctrine were also repaired
(test_aggregate_parity avg/tolerance; test_primitive_parity ToDecimal
rounding).

CQL-02 HISTORIAN fresh rerun (2026-08-19, spec-compliance campaign) found
three more clinical-vocabulary boundary divergences and re-verified all
CQL-02 SKEPTIC fixes intact: (1) `X in VSDef` / `X in CSDef` where the
operand is a define alias of a ValueSet/CodeSystem declaration emitted the
structured clinical JSON as a raw SQL IN-list operand (`... IN
'{"id":...}'` ParserException on BOTH backends) — `_resolve_valueset_identifier`
now follows Identifier/QualifiedIdentifier define-alias chains through
`_definition_source_ast` (depth-capped) and a new
`_resolve_codesystem_identifier` applies the same discipline to the
codesystem membership branch; (2) `Concept { }` (empty concept selector, no
`codes` element) fell through `_code_entries_from_ast` to the generic
membership path emitting invalid `json_object() IN '<JSON>'` SQL — an empty
Concept now folds to an empty code-entry list so `Concept { } in VS/CS`
folds to FALSE, while a present-but-unparsed `codes` element still defers
to runtime; (3) the Python-fallback placeholder `in_valueset` UDF
(fhir4ds/cql/duckdb/extension.py) RAISED `InvalidInputException` through
DuckDB when no valueset data was loaded while native C++ returns SQL NULL —
it now returns NULL with a warn-once guidance log. `ExpandValueSet` was
verified already JSON-unwrap-capable at the macro boundary. Also verified
clean: versioned `code X: 'c' from CS version 'v'` selectors, CodeSystem
tuple equality (same-id-different-name → false), Concept codes-order
sensitivity for `=` vs order/case-insensitive intersection for `~`, and
List<Code>/List<Concept> case-insensitive equivalence transport. Four new
`test_cql02_historian_*` dual-backend tests added to
`fhir4ds/cql/duckdb/tests/integration/test_clinical_type_parity.py`.
Three stale CQL-01-era test expectations repaired
(test_arithmetic_operator_parity cqlDivide,
test_arithmetic_part2_parity CAST(min/max AS INTEGER),
test_nullological_parity Decimal division).

CQL-02 EXPLORER fresh rerun (2026-08-19, spec-compliance campaign) found two
more translator-layer clinical-type divergences, shared by both backends, and
re-verified the SKEPTIC/HISTORIAN fixes intact: (1) an ABSENT Code element and
an explicit `null` element folded differently (`Code { code: 'x' } ~ Code
{ code: 'x', system: null }` returned False; spec: both are "no value" —
null ~ null is true and null is not equivalent to '').
`_normalize_static_clinical_code` now elides null-valued elements so absent ==
explicit null, and value-vs-null falls into the existing key-set-mismatch
SQLNull branch (tuple equality is a conjunction of equality comparisons);
a shared null-aware `_code_equivalence_key` now feeds `_code_key` in
`_translate_equivalence_op`. (2) `(Concept {...}).codes ~ <List<Code>>` (also
via `ToConcept(...).codes` and define aliases) fell through to
`CQLListEquivalentEq`, which compares Code JSON byte-wise (case-sensitive),
because `_translate_list_equivalence` requires ListExpression on both sides;
a new `_static_code_list` resolves statically-known List<Code> operands and
`_translate_equivalence_op` folds them to element-wise Code equivalence with
a length check. Do NOT extend `_static_code_list` to bare Concept operands:
Concept `~` is code-INTERSECTION (order-insensitive) while List<Code> `~` is
ordered element-wise equivalence — both semantics are load-bearing and
parity-tested. Boundary matrix verified clean: unicode/casefold (ß~SS),
tab/space/leading/trailing whitespace in code and system for `~` (and
case-sensitive for `=`), list ops over List<Code> (equality-keyed, case kept),
Coalesce/case/First over clinical values, ToConcept roundtrips, and
`.codes` aggregates. Gate 2832/2832. Tests: two new
`test_cql02_explorer_*` dual-backend tests in
fhir4ds/cql/duckdb/tests/integration/test_clinical_type_parity.py (now 24).

<a id="K006"></a>

### CQL Temporal and Complex Conversion Boundaries
CQL Date, DateTime, Time, Quantity, and Ratio conversion functions must stay
spec-aware at the public DuckDB SQL surface. Do not rely on generic DuckDB
casts for temporal conversion because they can accept malformed offsets or erase
CQL precision/offset text. `ConvertsToDate*`/`ConvertsToTime` must validate
both lexical shape and calendar/time ranges. `ToQuantity` must return NULL, not
raise, for malformed numeric strings. `ToRatio` must support the CQL string
form `<quantity>:<quantity>` while accepting internal JSON-shaped ratios only
when numerator and denominator are valid Quantity objects with numeric values.
Keep native-loaded and forced Python fallback DuckDB parity tests together when
changing these helpers.

CQL-03 SKEPTIC fresh rerun tightened this boundary further: timezone offsets
past `+/-14:00`, including `+14:01`, must return false/NULL through
`ConvertsToDateTime`, `ToDateTime`, `ConvertsToTime`, `ToTime`, and translated
`convert` paths. JSON-shaped Quantity/Ratio internals require JSON-numeric
Decimal `value` fields, not numeric-looking strings, and Ratio value/unit
helpers must return NULL when numerator or denominator is not a valid Quantity.
Keep Python fallback, native-loaded C++ registration, direct native SQL tests,
and `test_temporal_complex_parity.py` aligned.

CQL Date/DateTime/Time constructors are public temporal boundaries, not string
formatting shortcuts. Runtime constructor output must be validated by the same
temporal parser path used by public helper UDFs so invalid dynamic values such
as `Date(year from @2024-01-01, 13)`, `DateTime(..., hour: 24)`, or timezone
offsets beyond `+/-14:00` return SQL NULL instead of leaking malformed lexical
values. `Time(hour, minute, second, millisecond)` preserves CQL time string
precision including the `T` marker and milliseconds. Time-only quantity
arithmetic is clock-domain arithmetic: preserve input precision and keep native
C++ and Python fallback behavior aligned across midnight.

CQL-03 HISTORIAN fresh rerun found that static DateTime constructor
`timezoneOffset` lowering must treat the offset as a Decimal-hours component,
not generic string formatting. Literal offsets near the boundary such as
`13.999` must round/carry to a valid ISO `+14:00` suffix instead of emitting
`+13:60`, and non-Decimal static offsets such as `true` or `'1'` must be
rejected rather than silently coerced or ignored. Keep this covered in
`test_temporal_complex_parity.py` and the CQL-03 fresh probe.

CQL-03 EXPLORER (2nd rerun, 2026-08-20, spec-compliance campaign) closed six
more temporal/complex gaps, all dual-backend: (1) the property-style temporal
component accessors (`X.month`, `X.year`, `X.hour`, `X.date`, `X.time`) are
the same operator as `month from X` (CQL 1.5 §09-b) and now route through
`dateComponent` via `_translate_temporal_component_property`
(_temporal_components.py, hooked early in `_translate_property`); gating uses
the standalone `_static_source_cql_type` helper because `_infer_cql_type`
lives on the library translator, not the ExpressionTranslator mixin stack;
(2) temporal-literal defines referenced by alias now inline at reference
sites (`_is_static_temporal_definition` in _query.py + choke point in
`_translate_identifier`) — the same patient-id-less-CTE Binder family CQL-02
fixed for clinical literals; (3) CQL 1.5.3 §1.6/§1.11: seconds and
milliseconds are ONE combined decimal precision for comparison ("When
milliseconds are null, they are combined as .0") — implemented in BOTH
`_compare_at_min_precision` (Python) and C++ `CompareTemporal`; the
interval-boundary helper `_precision_aware_compare` MUST pass
`combined_seconds_ms=False` because official fixture DateTimeIncludedInNull
pins interval-boundary second-vs-ms mismatch as uncertain (fixtures outrank
prose); extension rebuilt/deployed md5 10eaecdb10d3e8fca597078fc94c999e;
AMUX-171 REFINEMENT (2026-11-24): that `False` applies to DATE/DATETIME
bounds ONLY. §Time says the combined-.0 rule "is true of all comparison
operations for time values ... or when comparison is performed as part of
other operations such as interval meets and overlaps", so
`_precision_aware_compare` now passes `combined_seconds_ms` = both operands
are TIME-only (`_is_time_only_text`). Consequence: cql-tests PR #184's
`Interval[@T12:00:00.001, @T21:59:59.999] properly includes @T12:00:00` is
FALSE (was null; the point reads 12:00:00.000, before the closed start) and
Time interval `=`/`~` across second-vs-millisecond bounds are TRUE (were
null/false). DateTimeIncludedInNull and the `millisecond of @T12:00:00 →
null` precision fixtures are unchanged referees. The sibling LIST-ELEMENT gap
was FIXED by FHIR4-34 (2026-11-24): `cqlDateTimeEqualListElement` /
`cqlDateTimeEquivalentListElement` (`udf/datetime.py`) and
`CqlDateTimeEqualListElementFunc` / the new
`CqlDateTimeEquivalentListElementFunc` (`cql_extension.cpp`) now pass
`combined_seconds_ms` = both operands TIME-only, exactly like
`_precision_aware_compare` above, so `{@T15:59:59.999} properly includes
@T15:59:59` is FALSE (fixtures ProperContainsTimeNull / ProperInTimeNull,
version 1.0) and `{@T15:59:59} contains @T15:59:59.000` is TRUE, while
DateTime/DATE list elements keep the second-vs-ms uncertainty. Both names are
in `_PYTHON_PREFERRED_CPP_CONFLICTS` so the desktop conformance gate carries
the rule without waiting for a rebuild, and `run_cql.py` went 2026 -> 2028
(the two fixtures). The bundled C++ engine still needs a rebuild
(REBUILD REQUIRED, then delete
`test_list_part2_parity.py::_NO_PYTHON_LIST_TIME_MS_STALE` /
`_NO_PYTHON_FUNCTION_ABSENT`; before this fix the no-Python surface also
lacked `cqlDateTimeEquivalentListElement` entirely, so temporal `~contains`
/ `~in` was a Catalog error there). REMAINING GAP (own card):
`<point> in <Interval>` over literal Time bounds
lowers to raw SQL BETWEEN (`_translate_in_op`), which compares
lexicographically, so `@T12:00:00 in Interval[@T12:00:00.000,
@T21:59:59.999]` is FALSE where it should be TRUE; routing that block
through `intervalContains` is a translator change with DQM blast radius.
The interval-surface C++ rebuild has since LANDED
(`extensions/cql/src/cql/interval.cpp`,
`Interval::properly_contains_point_nullable`; commit 87bece82a55 dropped
`test_interval_part2_parity.py::_NO_PYTHON_TIME_MS_STALE` once the bundled
bundles were rebuilt), so the no-Python/WASM surface now agrees with the
Time rule for interval bounds — the list-element rebuild above is the
remaining one;
(4) Ratio `.numerator`/`.denominator` carry Quantity typing into arithmetic
dispatch (`_is_cql_quantity_expr` via `_static_source_cql_type`, ToRatio-aware)
so `.numerator + 5 'mg'` routes to quantity_add, not dateAddQuantity;
(5) `.timezoneOffset` parses as a property name (parser accepts TIMEZONE_FROM
as identifier; cql.g4 lists 'timezoneoffset' as keywordIdentifier) and lowers
to `cqlTimezoneOffset`; (6) `ToTime` returns T-prefixed Time strings (Python
supplement only; no C++ counterpart) — the T marker is load-bearing for
dateComponent extraction. NOT A BUG registry: E-notation numeric literals
(`1E3`, `9.9E25`), ToQuantity/ConvertsToQuantity/ToDecimal E-notation strings
are correctly rejected — official fhirpath.g4 `NUMBER: [0-9]+('.' [0-9]+)?`
has no exponent. Coverage: 4 new dual-backend tests in
test_temporal_complex_parity.py (now 24); stale uncertainty pins in
test_list_part2_parity.py updated with spec citations. Gate 2832/2832.

CQL-03 EXPLORER fresh rerun found that expression-valued Date/DateTime/Time
constructor components need the same type boundary as literals. Statically
known Boolean/String component expressions such as `Date(2024, 1 = 1, 1)`,
`Time(1 = 1, 0, 0)`, and `DateTime(..., 1 = 1)` must raise translation
errors; runtime expressions with non-Integer components or non-numeric
timezone offsets must return SQL NULL rather than relying on DuckDB Boolean or
String casts. Keep native-loaded and forced Python fallback execution parity
in `test_temporal_complex_parity.py`.

CQL `ToQuantity` has multiple public shapes: strings such as `5 'mg'`,
numeric Integer/Long/Decimal values that become unit `1`, and internal
JSON-shaped Ratio values that divide numerator by denominator. Native-loaded
connections must shadow the legacy C++ `ToQuantity(VARCHAR)` with the Python
conformance helper until the C++ surface implements the same overloads.
`ConvertsToQuantity` over JSON-shaped values must require a finite Decimal
`value`, not just the presence of a `value` key.

CQL-06 SKEPTIC fresh rerun fixed conversion macro registration visibility:
private helpers behind `ToDate`, `ToDateTime`, and `ToTime` may ignore duplicate
registration/catalog conflicts, but unexpected registration failures must raise
instead of leaving public macros pointed at missing helpers. Keep
`test_conversion_check_parity.py`, `.temp/qa/cql06_skeptic_probe.py`, and full
conformance aligned when changing conversion macro registration.

CQL-06 HISTORIAN fresh rerun tightened Quantity/Ratio conversion checks:
`ToQuantity` and `ConvertsToQuantity` must reject public Quantity strings whose
decimal value exceeds the implementation `DECIMAL(38, 8)` range/scale, and
`ConvertsToQuantity` must return true for valid Ratio JSON because
`ToQuantity(Ratio)` is supported. Keep the strict Decimal guard at public
conversion boundaries such as `ToQuantity`, `ConvertQuantity`,
`ConvertsToQuantity`, and `ConvertsToRatio`; do not move it into generic
`parse_quantity`, because translated measure arithmetic can produce
intermediate Quantity JSON with more than 8 fractional digits before comparison.
CMS832 is the DQM regression sentinel for that boundary.

CQL-06 SKEPTIC (2026-08-20, spec-compliance campaign) fixed the ToQuantity
string grammar for bare calendar duration keywords: CQL 1.5 Appendix B
§ToQuantity admits a unit designator that is "a valid, case-sensitive UCUM unit
of measure or calendar duration keyword, singular or plural", and Table 9-G's
round-trip rule (`ToString(4 days)` results in `4 days`) requires
`ToQuantity('4 days')` to parse. `toQuantity` in `udf/quantity.py` previously
accepted only the quoted form (`5 'mg'`), so `ConvertsToQuantity('5 years')`
and `ConvertsToRatio('5 years:2 days')` incorrectly returned false/null. The
bare token alternative is gated on `_CQL_CALENDAR_DURATION_UNITS`
(case-sensitive; 'Years' is rejected), and bare non-calendar UCUM tokens
('5 mg') stay rejected because UCUM units must appear as a quoted string
literal. Regression test:
`test_conversion_check_parity.py::test_cql_to_quantity_accepts_bare_calendar_duration_keywords_cql06_skeptic`.

CQL-06 EXPLORER fresh rerun tightened String conversion checks:
`ConvertsToString` and generic translated `ToString` must route through the
spec-aware macro boundary and reject structural List/Tuple/JSON values rather
than inheriting DuckDB `CAST(... AS VARCHAR)` behavior. Quantity and Ratio
remain special cases that use `QuantityToString` and `RatioToString`.
CQL-07 SKEPTIC fresh rerun extended this guard to statically known Interval and
clinical Concept values. These are often transported as `VARCHAR` JSON after
translation, but that transport shape is not String type evidence:
`ToString(Interval[...])`, `convert Interval[...] to String`,
`ToString(ToConcept(...))`, and `ConvertsToString(ToConcept(...))` must lower
to NULL/false rather than serializing implementation JSON.
CQL-07 HISTORIAN found the same scalar-alias boundary for conversion-check
predicates. Static definition aliases used as arguments to `ConvertsTo*`,
`CanConvertQuantity`, or `ConvertQuantity` must inline the original scalar AST
when it has no retrieve/query dependency; otherwise Quantity/Ratio aliases can
fall through to missing resource CTE lookups such as
`SELECT sub.resource FROM "QuantityFromString"`. Keep
`test_conversion_check_parity.py` and fresh CQL-07 probes covering static
Quantity/Ratio aliases for `ConvertsToString`, `ConvertsToQuantity`, and
`ConvertsToRatio`.
CQL-07 EXPLORER found the conversion-function version of the Quantity alias
boundary. Definitions produced by `ToQuantity(...)`, including through an
inlined user-defined function, must preserve `Quantity` CQL type metadata and
project scalar `value` columns so later `ToString(Q)` or `convert Q to String`
routes through `QuantityToString` instead of serializing internal Quantity
JSON. Keep `test_conversion_function_parity.py` population-SQL coverage and
`.temp/qa/cql07_explorer_probe.py` aligned when changing conversion return-type
inference or static definition inlining.

CQL current-clock and precision Date/Time helpers are public compatibility
surface. `TimeOfDay()` translation and `dateTimeTimeOfDay()` must return CQL
time strings with a leading `T`, so component extraction and
`same <precision> as` comparisons parse consistently. Direct `dateTimeSameAs`,
`dateTimeSameOrBefore`, and `dateTimeSameOrAfter` must use the same
timezone-normalizing, uncertainty-aware semantics as `cqlSameAsP`,
`cqlSameOrBeforeP`, and `cqlSameOrAfterP`; invalid precision strings such as
`week`/`bogus` return SQL NULL consistently in forced Python fallback,
native-loaded, and no-Python C++ surfaces. `Time(...)` constructor components
are Integer-valued, invalid ranges return NULL at execution, and native
date/time quantity subtraction must preserve parity for fractional day/week
date-only arithmetic. In particular, one-argument `Time(hour)` is a constructor
(`T12`), distinct from `time from <DateTime>` extraction, and fractional week
quantities truncate to an integer week count before Date subtraction in both
Python fallback and no-Python C++ surfaces.
DateTime values with timezone offsets are normalized only for hour-or-finer
precision comparisons; year/month/day precision compares local DateTime
components. Time-only values with offsets are not DateTime values and must not
be routed through DateTime timezone normalization, because midnight-adjacent
times can otherwise underflow and Python fallback can raise instead of
returning a row-resilient Boolean/NULL.
Translated numeric component extraction must route through `dateComponent`
rather than ad hoc string slicing. Timezone-suffixed values without millisecond
precision, such as `@2024-01-01T10:00:00+05:00`, return SQL NULL for
`millisecond from ...`; they must not slice the timezone offset and cast it.

Only apply the static clinical `as` shortcut when the source expression has a
known clinical type. Dynamic FHIR values such as `Observation.value as Concept`
must fall through to runtime matching; lowering unknown dynamic clinical values
to NULL can erase valid CodeableConcept comparisons in DQM SQL.

Clinical `~` must preserve full Code/Concept equivalence semantics. Code
equivalence compares code+system and ignores display/version; Concept
equivalence is a non-empty intersection of contained Codes. Do not flatten
Concept references to a single dict or route dynamic `CodeableConcept ~ Concept`
to a bare `coding.exists()` check without target code predicates. Static
clinical type inference must also flow through query `let`/`return` and
`singleton from` aliases so clinical `is`/`as` does not fall through to FHIR
`resourceType` probing for JSON-shaped CQL values.

CQL list equivalence must preserve those clinical semantics after list
transport. `List<Code>` and `List<Concept>` values produced by aliases,
`singleton from`, or direct helper calls must not compare raw JSON display or
version fields for `~`; route them through Code/Concept equivalence while
leaving list equality/display-sensitive set operations on CQL equality. Also
keep a Quantity list distinct from a scalar Quantity: `{ 1 'g' } = { 1000
'mg' }` uses CQL list equality with unit-aware element comparison, while
`singleton from { 1 'g' }` is the scalar Quantity case.
`IndexOf` uses the same element equality boundary: incompatible Quantity units
or clinical Code values whose equality is unknown return SQL NULL when no true
match exists, not `-1`. Query-produced list sources for translated `IndexOf`
must be folded into list values before calling `CQLIndexOf`.

CQL-19 SKEPTIC fresh rerun (2026-07-02) found one translation gap: the
symbolic form of the union operator (`|`) per CQL §20.29 ("the union operator
can also be invoked with the symbolic operator (|)") must route through the
same `_translate_union_op` dispatcher as the keyword `union` form. The CQL
parser emits `BinaryExpression(operator="|", ...)` for the symbolic form and
`BinaryExpression(operator="union", ...)` for the keyword form; the
translator's binary-expression dispatch must accept BOTH operator strings at
every dispatch site that handles union (currently three: the main
`_translate_union_op` dispatch in `_operators.py`, `_temporal_list_ast_kind`
type inference in `_operators.py`, and `_translate_first_last_with_window`'s
union-source detection in `_lists.py`). Audit pattern for similar symbolic-
form coverage gaps: `grep -rn "TokenType\." fhir4ds/cql/parser/parser.py`
finds every symbolic-token binary-expression emission, then
`grep -rn 'operator == "' fhir4ds/cql/translator/` confirms every emitted
operator string has a translator match. Future CQL symbolic operators added
to the parser MUST have a matching translator dispatch entry, or they will
fall through to SQL pass-through and produce BinderExceptions at execution.

CQL interval operators must preserve Quantity shape at interval boundaries.
Do not reduce Quantity bounds or points to bare numeric values before
comparison; `Interval[1 'g', 2 'g'] contains 1500 'mg'` depends on the same
unit-aware comparison surface as ordinary Quantity ordering. Incompatible
Quantity dimensions such as `Interval[1 'g', 2 'g'] contains 1 'cm'` must
return SQL NULL in Python fallback, native-loaded, and no-Python C++ DuckDB
surfaces, not Python comparison errors or `false`. Interval-valued set-operation
outputs such as `intervalExcept`, `intervalIntersect`, and `intervalUnion`
remain interval expressions for downstream `contains`, `includes`, equality,
and precision operators; translator dispatch must not fall through to generic
DuckDB list/string functions for nested interval composition.
Public `expand` and `expand_points` default the `per` step only when `per` is
omitted or SQL NULL. A supplied malformed Quantity JSON `per`, including
missing/non-numeric `value` or string/Boolean values, must return SQL NULL in
Python fallback, native-loaded, and no-Python C++ surfaces.
Typed null interval bounds are internal unbounded-bound markers, not public
Start/End values. For closed null bounds, `start of` and `end of` must return
the CQL minimum/maximum for the inferred point type, for example Integer
`-2147483648`/`2147483647`, Date `0001-01-01`/`9999-12-31`, and Time
`T00:00:00.000`/`T23:59:59.999`; open null bounds still return SQL NULL. Keep
translated CQL, direct public helper calls, forced Python fallback,
native-loaded registration, and no-Python/browser C++ aligned.

<a id="K016"></a>

### CQL Boundary Helper String Classification

**Discovered in CQL-10 HISTORIAN (2026-Q2).** `HighBoundary` and `LowBoundary` public helper surfaces have broader string input needs than static CQL literal syntax:
- Numeric text such as `'1.587'` must be treated as decimal boundary input in Python fallback and native C++ surfaces.
- Four-digit year-only text such as `'2014'` must remain year-precision date input for official CQL boundary semantics.
- Time-only strings may carry `Z` or `+/-HH:MM` suffixes in public helper and conversion surfaces; preserve the suffix after filling missing components.

Do not broaden static CQL time literal parsing to accept `@T...Z` or `@T...+/-HH:MM`. The official CQL XML treats offset-bearing time literals as invalid grammar in that path, even though `ToTime('T14:30:00.0Z')` and direct DuckDB helper strings can handle them.

<a id="K017"></a>

### CQL Arithmetic Public Surface Parity

**Discovered in CQL-10 EXPLORER (2026-Q2).** Public CQL DuckDB helper UDFs are part of the compatibility surface, including C++-only/browser direct calls. Keep `HighBoundary`/`LowBoundary` aligned across native C++ and Python fallback for exponent numeric text, invalid temporal strings, and DateTime timezone suffixes. Native date quantity helpers must reject invalid Date/DateTime strings and invalid or empty Quantity JSON, and preserve fractional day/week arithmetic for hour-or-finer DateTime inputs.

Quantity/scalar arithmetic must return SQL NULL when the scalar or Quantity value is NULL, or when dividing by zero. Do not emit Quantity JSON with a null `value`. One-argument `Log` should lower through `mathLn`, and Date/DateTime +/- Integer should lower through date quantity helper calls rather than binder-sensitive SQL interval literals.

Translated numeric `HighBoundary`/`LowBoundary` must cast the public helper result through `VARCHAR` before the final numeric `TRY_CAST`. The Python default-precision helper macro can transport a DuckDB `UNION(VARCHAR, DOUBLE)`, and direct `TRY_CAST(HighBoundary(decimal) AS DOUBLE)` returns NULL even though the direct helper fetch displays a numeric boundary value.

**Hardened in milestone review-30 (2026-Q2).** Boundary helper and temporal helper validation applies to direct public UDF calls, not only translated CQL. Reject malformed Date/DateTime bodies, non-finite numeric text, impossible offsets, colonless offsets, and unbounded exponent expansion. `Now()` must normalize DuckDB `CURRENT_TIMESTAMP` offsets from `-HH` to `-HH:00` before strict timezone parsing. Native `quantityToInterval` and date quantity helpers return NULL for invalid/empty/huge Quantity input, and date quantity arithmetic preserves date-only precision. Native `ToQuantity` numeric and Boolean overloads are required for C++-only/browser parity. Quantity/scalar `*` and `/` over FHIR `value[x]` must use `fhirpath_number`/`TRY_CAST`, not plain `CAST`; `Power()` and `^` route through `mathPower` with an outer numeric `TRY_CAST`.

**Hardened in CQL-11 SKEPTIC/HISTORIAN (2026-Q2).** Arithmetic Part 2 public helpers must be parity-tested across native-loaded DuckDB registration, forced Python fallback registration, and C++-only/browser-style surfaces where functions/macros are registered. Current CQL Reference `Round` examples require negative half ties to round away from zero (`Round(-0.5) = -1`), and null precision is defined as precision `0`; keep SQL macros, Python fallback `mathRound`, native C++ `mathRound`, and the local arithmetic conformance XML aligned to that normative text. `Power` and direct `mathPower` return NULL for NaN, infinity, or unrepresentable results. Quantity `mod` and truncated `div` with compatible units convert the right operand into the left operand unit before arithmetic and preserve the left operand unit. Direct `predecessorOf`/`successorOf` helpers return NULL at public SQL boundaries for row resilience, while translated static temporal underflow/overflow remains an invalid CQL expression for official conformance. Maximum/minimum `DateTime` and `Time` literals retain the CQL `T` marker and millisecond precision. Fresh CQL-11 SKEPTIC rerun also fixed Quantity predecessor/successor shape: integer-authored Quantity values step by 1, decimal-authored Quantity values step by `1e-8`, and numeric-string Quantity JSON returns SQL NULL across Python fallback, native-loaded, and no-Python C++ surfaces.

**Hardened in CQL-11 HISTORIAN (2026-Q2).** Arithmetic Part 2 dynamic FHIR `value[x]` operands must use typed numeric projection (`fhirpath_number`) for numeric-only operations such as `div`, `Power`/`^`, `Round`, and `Truncate`; `fhirpath_text` plus SQL coercion can both binder-fail and incorrectly accept `valueString`. Apply CQL representational boundary rules in translation for static min/max cases: `-(minimum Integer)` and `-(minimum Long)` are NULL, `-(minimum Decimal)` is the positive maximum Decimal, and Decimal predecessor/successor at min/max is NULL. Static DateTime literal boundary underflow/overflow is invalid just like constructor boundary cases. Public helper parity also covers invalid time strings, unrepresentable `mathPower`, and DateTime precision with `+/-HH:MM` timezone suffixes, whose digits do not count as precision.

**Hardened in CQL-11 EXPLORER (2026-Q2).** CQL Arithmetic Part 2 direct SQL macros are public compatibility surface: `Div(x, y)` must truncate toward zero for Decimal operands and return NULL on zero divisor. `minimum DateTime` and `maximum DateTime` use the official XML UTC boundary suffix `Z`. Predecessor/successor over Date, DateTime, and Time values is precision-aware and preserves lexical precision (`YYYY`, `YYYY-MM`, `YYYYT`, `YYYY-MMT`, `YYYY-MM-DDTHH`, `T12`, `T12:30`, etc.). DateTime marker forms are DateTime values, not numeric text. Mixed scalar/Quantity `mod` and `div` must convert scalar operands to unit `1` Quantity JSON before UDF dispatch; never emit `parse_quantity(<number>)`.

**CQL-11 EXPLORER follow-up (2026-Q2).** `maximum Quantity` and
`minimum Quantity` return exact DECIMAL-backed Quantity JSON with unit/code
`1`; unsupported maximum/minimum types raise translation errors rather than SQL
NULL. Query-source literal lists and single-Quantity `singleton from` lists must
preserve raw Quantity JSON spelling so integer-authored Quantity
predecessor/successor semantics survive aliases and singleton extraction.
Public C++-only `predecessorOf/successorOf(VARCHAR)` treats numeric text as
Decimal; typed Integer/Long still use the BIGINT overloads.

**Hardened in CQL-11 EXPLORER 2nd rerun (2026-08-21).** The Integer-range
successor/predecessor boundary rule is NOT limited to literal operands:
`successor of Coalesce({2147483647})` and any statically Integer-typed
non-literal operand must translate to a `CASE WHEN operand >= maximum Integer
THEN NULL ELSE successorOf(...) END` guard (predecessor mirrored at the
minimum), because the shared BIGINT helper clamps only at Long bounds and
DuckDB/Python UDFs cannot register an Integer-specific overload
(`create_function` rejects duplicate names). Static inference flows through
`_infer_static_numeric_type`, which now understands `Coalesce(...)` of
numeric literals/lists; mixed-type or unknown operands keep the plain helper.
Unary negation of `days/months/... between` and `difference in ... between`
results is valid CQL (Integer-valued) and lowers to
`- TRY_CAST(cqlDurationBetween/cqlDifferenceBetween(...) AS BIGINT)` — the
VARCHAR-returning helpers must never meet a bare prefix minus. Python
`quantityNegate` must flip the value and re-serialize preserving the unit
verbatim (native JSON key order value/unit/code/system); pint round-trips
normalize calendar-duration keywords ('day' → 'd') and diverge from native.
`parse_expression` raises `ParseError` on trailing tokens; bare Time literals
without the `@` prefix are malformed, not silently truncated.

**Hardened in CQL-13 SKEPTIC (2026-Q2).** Date/time `duration between` with
uncertain operands must cap the high end at the requested precision, unlike
`difference between` which counts crossed boundaries. The current CQL Reference
example `months between @2012-01-02 and @2012` is `Interval[0, 10]`; the
corresponding month `difference` remains `Interval[0, 11]`. Keep Python
fallback, native-loaded registration, and no-Python/browser-style C++ helper
tests together for `cqlDurationBetween` / `cqlDifferenceBetween`.

**Hardened in CQL-13 EXPLORER (2026-Q3).** Calendar `duration between` at
year/month targets requires DAY precision on BOTH operands for a certain
result — a month-precision operand (partial FHIR birthDate `1975-03`) must
yield the uncertainty interval, mirroring the official
`years between DateTime(2005) and DateTime(2010) // Interval[4,5]`; the
prior `s_idx > unit_idx` rule wrongly made month-precision "certain" for
year targets (crisp 45 where the true range was [44,45]). Date-only
operands use the MIDNIGHT convention in duration uncertainty boundaries:
the start high boundary must not carry a phantom 23:59:59.999 that flips
exact anniversary boundaries (Jun 1 2012 + 19mo = Jan 1 2014 was returned
as 18). Python `_duration_in_calendar_years/_months` strip tzinfo
(`_wall_clock`) so mixed naive/aware operands no longer null out — C++
compares wall components; keep both engines lockstep. Constructors
(translator `_temporal_components.py`): trailing static-null components are
the sanctioned partial form EVEN below a specified timezoneOffset
(`DateTime(2024,1,1,10,30,null,null,-7.0)` → `2024-01-01T10:30-07:00`), a
static-null timezoneOffset counts as unspecified, `Date(2024, null)` →
`2024`, but a static null ABOVE a specified component is the §22.5
DateInvalid form and raises at translation time; `DateTime(null)`
(all-null) still evaluates to null per the official fixture. Follow-up for
the age chunk: CalculateAge* UDFs still return crisp values for partial
birthDates (documented day-1 convention) rather than intervals.

**Hardened in CQL-14 EXPLORER (2026-Q2).** Date/DateTime/Time public quantity arithmetic helpers are row-resilient at malformed Quantity boundaries. Python fallback `dateAddQuantity` and `dateSubtractQuantity` must match no-Python/browser-style C++ behavior by returning SQL NULL for malformed JSON, missing `value`, null `value`, string or Boolean `value`, non-finite values, unsupported units, and huge values. Do not treat missing `value` as zero or coerce numeric strings. Valid arithmetic overflow remains an official invalid-expression error path for translated CQL conformance.

**Verified in CQL-14 SKEPTIC (2026-Q2).** Current-clock and precision Date/Time operators need cross-runtime coverage even when no remediation is required. Keep translated `Now() = Now()`, `Today() = Today()`, `TimeOfDay() = TimeOfDay()`, time-only `same` comparisons, invalid `week` precision NULLs, timezone-normalized same-second checks, null-gap Time constructor behavior, and partial DateTime month subtraction aligned across forced Python, native-loaded, and no-Python/browser-style C++ surfaces.

<a id="K019"></a>

### CQL String Operator Boundaries

**Hardened in CQL-12 SKEPTIC (2026-Q2).** CQL string operators need explicit null/boundary handling across translated SQL, Python fallback registration, native-loaded DuckDB registration, and no-Python/browser-style macro surfaces. `Combine` and `CombineSep` return NULL when the non-null filtered list is empty. `Substring` returns NULL for null/negative/at-or-past-end starts and null/negative lengths; do not inherit DuckDB's empty-string slicing for invalid CQL boundaries. `StartsWith` and `EndsWith` are exact prefix/suffix checks, so translated CQL must call the public macros rather than `LIKE`; `%` and `_` are data, not wildcards. String bracket indexing routes through the public `Indexer` macro instead of list extraction so at-end/out-of-range string indexers return NULL. Deprecated Python string UDFs should return NULL for null search operands or invalid substring inputs instead of raising.

**Hardened in CQL-12 HISTORIAN (2026-Q2).** CQL regex-backed string operators use single-line mode: unescaped `.` matches newline, and `^`/`$` provide whole-string anchoring when needed. DuckDB `Matches` and `SplitOnMatches` macros must pass regex option `s`, and `ReplaceMatches` must use `gs` for global single-line replacement while preserving CQL `$1` capture references and escaped literal dollars. Deprecated `stringMatches` should use `re.DOTALL` and return NULL for null patterns; deprecated string UDFs should keep row-level NULL resilience for null operands.

**Hardened in CQL-12 HISTORIAN re-launch (2026-08-21).** `Combine` whose source
lowers to a scalar `fhirpath_*` extraction (chained property-list navigation such
as `First([Patient]).name.given` — scalar navigation returns only the FIRST value
of a multi-valued element) must fail at translate time with a typed
`TranslationError`, never emit SQL that later crashes with an opaque DuckDB
`BinderException` (the `CombineSep` macro's `list_filter` lambda binds against the
scalar before the macro's type-guard `error()` can fire). Guard lives in the
Combine lowering step of `expressions/_functions.py`; supported sources (literal
lists, typed-null lists, folded query subqueries, `list_apply` row shapes) are
unaffected. Root dependency remains the deferred modelinfo chained-typing debt
(ARCH-001).
NARROWED by WP-26 (2026-11-28): the guard applies to a navigation that holds at
most ONE element (`Patient.gender`), decided by the FHIR4-89 typing — not to
`First([Patient]).name.given`, which IS the patient's list of given names; the
truncation that made it a scalar was the defect, and `Combine` joins it now. The
value is pinned by `test_string_operator_parity.py::
test_cql_string_combine_over_the_first_patients_names_joins_them_all` and the
typed error by `::test_cql_string_combine_single_valued_navigation_fails_typed`
(the former `test_cql_string_combine_scalar_fhirpath_source_fails_typed`). Also verified conformant this launch: Unicode (codepoint-counted
`Length`/`Indexer`/`Substring`/`PositionOf`/`LastPositionOf`, ICU-less
`Upper('naïve')='NAÏVE'`), regex anchors/alternation/quantifiers/empty-match
replace/split, and `Split` with a null separator (spec-silent; returns the
single-element whole-string list on both engines — INTENDED).

**Hardened in CQL-12 EXPLORER (2026-Q2).** Query-produced `List<String>` values
passed to `Combine` must be folded into a DuckDB list before invoking
`Combine`/`CombineSep`; do not pass row subqueries directly to list macros. CQL
strings embedded into generated FHIRPath predicates, especially
`ext(element, url)`, must be escaped with FHIRPath backslash rules, not SQL quote
doubling. An escaped quote inside a URL must remain literal and must not be able
to inject `or true` or other predicate text into `extension.where(...)`.

<a id="K063"></a>

### CQL Structural Type Operators

**Fixed in CQL-05 SKEPTIC/HISTORIAN/EXPLORER structural audit (2026-05-17).** CQL `is`, `as`, and `convert` must validate unknown structural targets and treat `List<T>`, `Interval<T>`, `Choice<T...>`, and `Tuple { ... }` as first-class type specifiers. Static aliases should preserve exact List, Interval, Ratio, Date, DateTime, Time, and Tuple identity. `as Quantity` over FHIR values must preserve `parse_quantity`/Quantity shape for downstream unit-aware comparisons. Numeric fallback for optimized quantity CTEs must not ignore incompatible units when the dynamic side is a JSON Quantity object. `Message(..., 'Error', ...) as Interval<T>` preserves `CQLMessage`, dynamic `as Concept`/`as Code` keeps runtime CodeableConcept/Coding matching, and SQL CASE sources produced by choice `as` casts remain valid FHIRPath property-navigation sources. `Children()`/`Descendants()` use internal typed transport for primitive child items, including temporal and Long values, so downstream `is`/`as` and `List<T>` checks do not coerce strings or erase identity. `convert <Quantity> to String` shares the `QuantityToString` path used by `ToString(<Quantity>)`; `convert List<Code> to Concept` and `convert Concept to List<Code>` are registered DuckDB UDF surfaces. Forced Python fallback tests must directly register Python FHIRPath UDFs, assert `fhirpath_predicate` is absent, and keep choice-field `value.is/as(Type)` parity with native execution. `as Concept` over FHIR resource properties should preserve resource/path information for value-set and coding matching.

Fresh CQL-05 SKEPTIC rerun (2026-05-30) added four guardrails: `convert ... to Any` must preserve the source runtime type for later `is`/`as` assertions; `ToQuantity(...)` SQL must be recognized as Quantity-shaped for nested `convert Quantity to String`; composite typed nulls such as `(null as List<Integer>) is List<Integer>` return false rather than SQL NULL; and `QuantityToString` must normalize JSON integer values to the CQL Quantity string pattern with at least one decimal digit, e.g. `5.0 'mg'`.

Fresh CQL-05 EXPLORER rerun (2026-05-30) added two recursive/inlining guardrails: `Children()`/`Descendants()` translation must recursively wrap nested tuple/list Date, DateTime, Time, and Long values with `__fhir4ds_cql_type` transport markers before handing them to `cqlChildren`/`cqlDescendants`, and all function-inliner `BinaryExpression` cloning paths must preserve `strict=True` so `cast` remains exception-raising inside inlined functions.



<a id="FHIR4-143"></a>

## Nullable scalar Boolean definitions and population membership

- `DefinitionMeta.is_scalar_boolean` identifies a patient-scalar Boolean definition. Its CTE
  projects `(patient_id, value BOOLEAN)` with SQL NULL allowed, including predicates, aliases,
  selectors and all-null expressions. `projects_value` identifies selector/navigation lowering.
  `is_predicate_boolean` selects predicate wrapping and audit evidence handling.
- Local, forward and included-library scalar references consume the value, preserving CQL
  three-valued logic through null tests, comparisons, `Coalesce` and Boolean operators.
  A lookup over a guaranteed unique patient row can omit `LIMIT 1`. List and resource existence
  retain their separate semantics. Keep set-operation patient correlation and scalar null tests
  intact when rewriting subqueries.
- Population output converts a null Boolean to false with `COALESCE(value, FALSE)` under
  HL7 CQM IG 2.0.0 requirement 3.10(2.a). Full audit pre-compute CTEs preserve the nullable
  value and evidence. Included-definition aliases retain source evidence, and local audit
  aliases retain their own breadcrumbs. The final audit membership result also maps null to false.
  `membership_columns` identifies output aliases at the population translator boundary; `None`
  retains the measure-oriented default for all Boolean columns. Explicit non-membership outputs
  preserve null, even when they reference the same definition as a membership alias.
- Boolean builtin result inference follows the expression translator's dispatch order and declared
  overload selection. An inlined function named like a Boolean builtin retains its own return type.
- Postfix SQL null tests retain authored logical expression grouping. A null test of an element-row
  or resource-row definition uses an existential nullable marker to avoid a multi-row scalar
  subquery.
- `$cql` serialization respects `List<Boolean>` metadata when decoding Boolean/null JSON text.
  Keep Python, native and no-Python behavior aligned.

The implementation decision is [ADR 0010](../adr/0010-nullable-scalar-boolean-definition-ctes.md).
The main regression pins are `test_fhir4_104_single_element_boolean_null.py`,
`test_definition_ref_parity.py`, and `test_fhir_server_serializer.py` under `fhir4ds/cql/`.
The earlier row-presence encoding described in the historical root log is superseded.

## Population SQL prepares its own definition metadata

- `translate_library_to_population_sql` classifies every reference to a definition from
  `context.definition_meta` (row shape, value column). Its lowering goes in library order, so a
  forward reference needs the metadata of every definition before any lowering; without it
  `_classify_definition_ref` falls back to a default shape (scalar `value` with `LIMIT 1`).
- The method runs `prepare_population_metadata` itself for a library the translator has not
  prepared (`_prepared_library`), so the SQL does not depend on a preparation step by the caller.
  The DQM conformance runner's explicit call is redundant and harmless.
- `translate_library` (definition-only SQL) has the same dependency and no such guard: call
  `prepare_population_metadata` first when a definition references one defined later.
- The identity guard is per library object, not per definition name: a translator reused for
  another library that defines the same names must prepare again.
- Test: `fhir4ds/cql/tests/integration/test_amux322_population_sql_without_prepared_metadata.py`.

## A compound Boolean's value CTE carries the plain Boolean (QA-D07-001, 2026-12-28)

- In audit mode a definition's expression lives in its `__pre_<name>` value CTE. For a
  compound Boolean (`is_already_audit`) that CTE is `TRY_CAST(<plain boolean> AS BOOLEAN)`
  built by `_fully_demote_audit_to_bool`: every operand lookup appears ONCE.
- Never put the nested `audit_and`/`audit_or` macros in a value CTE. DuckDB macros substitute
  textually and mention each operand 3-4 times, so a chain of depth `k` copied every leaf
  ~`3^k` times into the plan (k=5: 3.6 s over 2000 patients; k=8: binder depth limit). The
  audit CTE keeps the flattened struct (evidence); only the value is demoted.
- NULL is preserved: `audit_leaf(x).result` is `x`, and SQL `AND`/`OR`/`NOT` keep NULL.
- Let-CTEs are emitted before the owner's `__pre_*` CTE (a let-CTE after it is a forward
  reference: `First(<stored list define>).value`, QA-D09-001).
- Test: `fhir4ds/cql/duckdb/tests/integration/test_qa_d07_001_audit_boolean_chain_plan.py`,
  `fhir4ds/dqm/tests/unit/test_qa_d009_001_full_audit_first_property.py`.

## A typed list field of a tuple keeps its element type (QA-D03-003, 2026-12-28)

- A list field read through a tuple (`(Tuple { a: { 1, 2, 3 } }).a`, `T.a` of a stored tuple
  define) is parsed back with its element type (`from_json(..., '["INTEGER"]')`), decided by
  `_tuple_field_numeric_cast(..., list_element=True)` from the field's static CQL type. The
  blanket `["VARCHAR"]` cast made `... contains 2` compare `'2'` with `2` (CQL 1.5 §10.1).
- Known remaining shape: the field read through a QUERY alias over a tuple
  (`from (Tuple {...}) X return X.a contains 2`) takes the listified tuple-projection path
  (`_listify_tuple_projection`) and is still VARCHAR-typed.
- Test: `test_comparison_operator_parity.py::test_tuple_list_field_membership_keeps_the_element_type`.

## A static primitive literal list is a constant `IN` list (QA-D07-001, 2026-12-31)

- `x in { 'a', 'b' }`, `{…} contains x`, `includes` / `included in` with the same operands lower, in
  the translator (`_operators.py::_static_primitive_list_in`), to
  `CASE WHEN x IS NULL THEN <the list has a null literal> WHEN typeof(x) is not the literals' class THEN FALSE
  ELSE <x cast to that class> IN (<the non-null literals>) END` (the bare `FALSE` for `{}`, `x IS NULL`
  for `{null}`). `CQLListContainsEq` cannot know its argument is a constant: it UNNESTs per row and runs
  `CQLListElementEqual` on every element (2,000 rows x 1,000 literals: 1,548 s and 7.3 GB; the `IN` list:
  0.011 s and 204 MB).
- The truth table is CQL 1.5 §9.11 In / §9.2 Contains verbatim: "using equality semantics, with the
  exception that null elements are considered equal. If the first argument is null, the result is true if
  the list contains any null elements, and false otherwise." A null element is never equal to a NON-null
  value, so it is dropped from the `IN` list: SQL `IN` is three-valued (`'b' IN ('a', NULL)` is NULL) and
  CQL answers FALSE there. The `IS NULL` clause is always written because SQL `NULL IN (...)` is NULL.
- Only a `ListExpression` whose every element is a `Literal` (String, Integer, Decimal, Boolean, null)
  takes the path. Quantity, Code, Interval and temporal elements (`DateTimeLiteral` / `TimeLiteral` /
  `Date(..)`, the precision-aware `CQLListContainsTemporalEq`), `~in`, a named or dynamic list and the
  age/duration family (`cqlUncertainCompare`) keep their own lowerings.
- Test: `fhir4ds/cql/duckdb/tests/integration/test_v0033_static_list_membership_parity.py` (shape, the
  spec truth table, agreement with the macro on raw SQL types, the 18 corpus cells it touches).

## The §22.21 uncertainty transport carries Decimals at scale 8 (QA-D09-001, 2026-12-31)

- `cqlUncertainAdd/Subtract/Multiply/Compare/Min/Max/ListMin/ListMax/ListSum` read integer text,
  decimal text and `{"start":n,"end":n}` JSON, and hold every endpoint as a count of 1e-8 units
  (`cql::uncertain_number_parse`, Python `_uncertain_operand` in `udf/datetime.py`). Integer beside
  Decimal is the CQL 1.5 §6 promotion; an operand is rounded half away from zero on entry (the type's
  scale, §1.3), a product on exit; a result past the Decimal range (28 digits) is null on both engines.
  The engines write an integral result as integer text and otherwise the shortest scale-<=8 decimal text.
- The transport never writes an exponent, `NaN` or `Infinity`; such text is not an uncertainty value.
  Python raises `ExpandLimitError`-style typed refusals only for expand; an unparseable operand is null.
- Test: `test_v0033_translator2_parity.py` (`decimal-*` ids, three surfaces; the native cells are a
  strict claim until the cql bundle is rebuilt), DQM `test_qa_v0033_d09_age_arithmetic.py`.

## A run-time expand past 10,000 points is refused, never truncated (QA-D07-002, 2026-12-31)

- `expand` materializes at most `EXPAND_MAX_POINTS` / `MAX_EXPAND_POINTS` (10,000) points. The translator
  refuses a STATIC width past it as a `TranslationError`; a RUN-TIME width reaches the engines, and both
  raise: Python `ExpandLimitError` (a `RuntimeError`, so the callers that list-catch `ValueError` for
  malformed input do not swallow it as "no points"; DuckDB shows it as `InvalidInputException`), C++
  `InvalidInputException` from `ThrowExpandLimit`. The message names the request (`expand Interval[a, b]
  per v 'u'`), the cap and the remedy, per the row-bound rule of ADR 0009.
- The cap counts a list of intervals in total as well as one interval.
- Test: `test_v0033_expand_limit_parity.py`.

## An included library's function without a loader is a typed error (2026-12-31, round 2)

- A library-qualified call (`FHIRHelpers.ToQuantity(..)`) resolves in the INCLUDED library (CQL 1.5
  Author's Guide, Includes); it can never be a connection-provided function. When the include is
  unresolved (`context.is_include_unresolved`, no library loader was given), `_translate_function_ref`
  raises a `TranslationError` naming the three documented ways to supply the source
  (`evaluate_measure(include_paths=[dir])`, `set_library_loader`, a package loader). It used to pass
  through as raw SQL and fail at execution with `Binder Error: Referenced column "FHIRHelpers"`.
- Test: `test_v0033_static_list_membership_parity.py::test_an_included_library_function_without_a_loader_is_a_typed_error`.
