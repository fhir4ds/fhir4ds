# fhir4ds.workload — working notes

Rules for editing `fhir4ds/workload` (what FHIR data a CQL workload requires).
Module map: [docs/architecture/fhir4ds__workload.md](../../docs/architecture/fhir4ds__workload.md).
Decision: [ADR 0012](../../docs/adr/0012-the-workload-contract-is-separate-from-the-finding-model.md).
Missing fields: [ADR 0017](../../docs/adr/0017-a-missing-field-is-observed-its-value-is-a-candidate-and-only-a-replay-confirms.md).

## Rules to keep

- `extract.py` imports no DuckDB, opens no connection, does no I/O of its own: it
  takes the source and a `library_loader(alias, version) -> text` and imports only
  the parser, `ProfileRegistry`, `FHIRSchemaRegistry` and the translator's
  `TERMINOLOGY_PROPERTY_DEFAULTS` (read-only configuration; injectable as `code_paths`).
- `fhir4ds/cql` is read-only here (INV-6).
- Conservation (INV-2): every `Retrieve`, `BinaryExpression`, `MethodInvocation`
  and `FunctionRef` in a reachable definition maps to a requirement, a gap or
  `NO_DATA_DEPENDENCY`; `_check_conservation` raises otherwise. A node that only
  combines its operands (`and`, arithmetic, `precision of`, `union` / `intersect` /
  `except`, `convert`, built-in calls) goes through `_collect` + `_composite`, so a
  definition reference under it is followed. Both the walker and the recount build
  structural paths through `iter_children`.
- Every child field of every node the walker visits is visited or sits in a field a
  handler reads itself; `test_the_walker_reads_every_child_field_of_every_node_it_visits`
  pins that with an explicit allowlist. A parser field a handler skips fails it.
- `requirement_id` hashes WHAT is required, never the structural path or the
  dependency; output is sorted by id, so two extractions are byte-identical.
- A predicate value travels typed: `PredicateValue(type, text, items)` with
  `Scalar(kind, value)` validated at construction. The assessment never re-parses
  `text`; `text` is the listing's rendering only.
- Nothing workload-specific in the logic (INV-9). The FHIR knowledge the logic
  names is a pinned set (INV-10): `birthDate` (CQL 1.5 §8.2), the
  `_PREDICATE_KIND_BY_ELEMENT` elements, the `meta.profile` / `coding` / `system`
  / `code` / `reference` JSON shape and the snapshot columns in `assess.py`.
  `test_inv10_...` pins it exactly; another element name fails it first. ADR
  0017 adds NO element: it adds a pinned table of FHIR TYPE codes and their JSON
  shapes (`field_values.FIELD_VALUE_SHAPES`), the `Coding` / `CodeableConcept`
  JSON keys and the `valueset_codes` columns
  (`test_evidence_categories.py::test_inv10_extension_...`). A field's type is
  READ from `FHIRSchemaRegistry` by `(resource_type, element_path)`;
  `registry.load_resource` must run before a choice element can be seen.
- A predicate is evaluated only for the (operator, value type) pairs in
  `contract.EVALUABLE_PREDICATE_OPERATORS`: a literal scalar, a non-empty list of
  literal scalars with `in` / `~in`, ONE named value set with `in` / `~in`, ONE
  named code with `in` / `~in` / `=` / `!=` / `~` / `!~`. Everything else (a
  definition or parameter reference, a call, a quantity, a null, a list of codes,
  a code system, `=` on a value set, every temporal kind, a predicate under
  `not`) is a `partial` requirement, so its definition is never
  `fully_supported`, and the assessment answers `predicate_not_evaluable`.
  A chain read THROUGH a method call (`E.subject.refId() = 'x'`) is the
  predicate kind `call` (with `temporal` in `_UNEVALUABLE_PREDICATE_KINDS`):
  it compares the function's result, never the raw element
  (`test_qa_v0033_d16_workload.py`).
  `contract.predicate_is_evaluable` is the one statement: the extractor cites it
  in `_predicate_for` and `_retrieve_filter`, the assessment consults it first;
  extend the table and `PREDICATE_VALUE_FORMS` keeps both in step (PR119-R04).
  A Boolean takes `=` / `!=` only: CQL 1.5 §9.6 defines no Boolean
  equivalence, and `~` on a `boolean` did not bind in SQL (CR-001). Every
  cell of the table is EXECUTED by
  `test_pr119_r04_operator_table.py::test_every_cell_of_the_operator_table_executes_on_a_row_that_has_the_element`:
  a declared cell whose SQL does not bind fails there, not in an assessment.
- `not (comparison)` is recorded with its operator under `not` (`not in`):
  never a positive count for a negated predicate.
- No silent defaults: an unresolvable thing is a `CoverageGap` with a fixed
  `GapReason`, or the run raises (`ConservationError`, `ParseError`, `ValueError`).
- A value set / code / code system NAME resolves in ONE library: the one the
  expression is written in (the walk's current library, also inside an inlined
  function body) or the one an `Alias."name"` names (`_terminology_name`). Never
  search other libraries by name (PR119-R02): two same-named declarations are two
  terminologies. `TerminologyInfo.library` and `PredicateValue.library` carry the
  declaring library into the contract and into the requirement id, and the
  assessment binds a predicate to its terminology by `(library, name)`.
- An include whose loaded text declares another version than the `include` is
  walked all the same (the engine evaluates it and warns) and
  `libraries[].declared_version` says what was asked for. A loader that returns a
  library with another identifier is a `ValueError`.
- Contract schema is 3 (`contract.SCHEMA_VERSION`): a schema-1 or schema-2 file is
  refused with its version named (`contract_from_dict`, the one read path).

## Traps

- Write lambdas as `lambda x: ...`, never `x -> ...`: DuckDB 2.0 rejects the arrow
  (`Binder Error: Deprecated lambda arrow`) and the py3.11 CI leg runs duckdb 2.0.1.
  Test: `test_assess_scale.py::test_generated_sql_uses_lambda_syntax_only`.

- `FHIRSchemaRegistry` holds resource-level elements only (no datatypes): a path
  that continues inside `Period`, `Coding`, `Reference` ... is a `partial`
  requirement, never a gap; a first segment the registry lacks is `unknown_element`.
- A trailing `.value` on a lower-case (primitive) type is dropped; on a complex
  type (`valueQuantity.value`) it is kept (the FHIR naming rule, not a table).
- A retrieve's filter is three requirements: the terminology, the element it
  filters (`type in "VS"`, or the default code path) and a predicate on it; a
  profiled retrieve puts its profile on every requirement it reaches.
- `X is T` types a choice path exactly as `X as T`; neither adds a predicate.
  The operator text is what the CQL says: `during day of X` arrives as `during`
  plus `precision of` on the right.
- An alias bound to an element path (`X.type T`, `let d: singleton from R.a`,
  `Coalesce(a.x, a.y) Z`, `convert X to days`, `X as Interval<T>`) keeps that
  path: a chain or a comparison on it is an element / predicate on the full path.
- A `with` clause names the reference element the join reads (reference-kind
  paths win); only `resolve` / `references` / `getReference` make a `reference`.
- A method call's receiver is the callee's first positional argument, fluent or
  not; `Alias."fn"(x)` is a library-qualified call, not a receiver (FHIR4-56).
- A parameter whose argument cannot be followed is bound from its declared type
  (`List<T>`, `Choice<...>` unwrapped); no declared type is `argument_unbound`.
  `with` / `without` and the reference methods are never inlined as user functions.
- Tuples, cases and casts of non-paths are gaps: read `gap.expression_kind`
  before calling that breakage.
- Conservation tracks walked function bodies by identity (overloads are
  distinct objects). Importing the registries pulls `fhir4ds.cql.translator` into
  `sys.modules` transitively; the extractor itself never touches it.
- The expected-requirements files (`tests/fixtures/expected_cms*.json`) are
  agent-written and adjudicated, not human-reviewed. Every disagreement they have
  with the contract is named in the comparison test's allowlist by a selector no
  wider than its CQL evidence; widen one only with a verdict.
- `listing.py` is generated from the contract only, never hand-edited; every
  value from the CQL is escaped for the format (tests strip the Markdown escapes).

## Assessment (`assess.py`)

- Statuses `assessed | unavailable | not_applicable`; the reasons are `InputReason`.
- A number is never defaulted to zero (INV-8): an unavailable row has
  `matching_records` / `distinct_patients` / `matching_patients` = null; a measured
  zero (empty table, loaded-but-empty value set) is `assessed` with 0.
- A predicate row is "records satisfying this requirement ALONE"; it is never
  workload membership. Do not call it eligibility.
- One grouped query per resource type (`build_grouped_query`): each distinct JSON
  extraction is ONE column of a materialized row set and each condition is
  evaluated once per record; the three counts (records, distinct patients, the
  patients) read those columns. Do not inline an extraction into a condition:
  a correlated value-set `EXISTS` then re-extracts the document per (row x code).
  `test_assess_scale.py` bounds the cost.
- The grouped statements run under `_bounded_address_space`: `threads` capped at
  `ASSESS_MAX_THREADS` (4) and `allocator_flush_threshold` at
  `ASSESS_ALLOCATOR_FLUSH_THRESHOLD` (8MB), a caller's lower value kept and both
  restored after. DuckDB gives every thread its own allocator, so address space
  scales with `threads` (+109 GB at 32 threads for CMS125 over 13 rows, +22 GB
  capped); never widen this without a measurement under `scripts/capped.sh 64`
  (`test_qa_v0033_d16_workload.py`).
- INV-5: table and column names pass `quote_identifier`, every literal
  `quote_sql_literal`, every element-path segment must match `[A-Za-z][A-Za-z0-9]*`
  or the assessment raises `ValueError`. Contract text comes from CQL and is data.
- Assessment SQL qualifies DuckDB builtins the CQL macro package shadows on a
  `fhir4ds.register()`-ed connection (`system.trim`, `system.lower`): the public
  assessment must answer identically on a registered connection and plain DuckDB
  (AMUX-353; `test_assess_workload.py::..._amux_353` runs both in one test). Audited
  (PR #148 review): every other SQL name the package emits is unshadowed; the
  FHIRPath `Coalesce` macro/UDF shadows builtin `COALESCE` but answers identically
  at every arity the assessment uses (macro body IS the builtin) — benign, do not
  "fix" it, re-audit if a new emit site uses another arity.
- Value sets come from the table `FHIRDataLoader.load_valuesets` writes;
  `loaded_valuesets=` names empty-expansion value sets so their zero is measured.
  The table is addressed by identity (`replay.load_terminology`:
  snapshot table by its fully qualified name, then explicit files on top,
  additive; `assess._valueset_urls` quotes the name it is given). Never find a
  table by bare name in `duckdb_tables()`: that sees every catalog.
  No subquery inside a lambda (DuckDB): value-set membership is an `EXISTS` over
  `list_contains(...)` of the row's codings.
- One path traversal (`_elements_expr`): every level is taken as it is in the
  record, an array's items or a single value, so `component: [{code: {coding:
  [...]}}]`, `component: {...}` and `name: [{given: ['a']}]` all read (PR119-R03).
  Never pick between a `[*]` path and a plain path per level: no pair of them
  covers the mixed shapes. JSON values are compared through
  `json_extract_string(element, '$')`, never a bare `::VARCHAR`.
  EXCEPT a number: `json_extract_string` renders a JSON number through
  DOUBLE (`0.10000000000000001` -> `0.1`, a 28-digit decimal -> `1.2e27`), so
  a numeric predicate reads `(element)::VARCHAR` and compares in an exact
  type (CR-002): `integer` in HUGEINT, `decimal` in `DECIMAL(38, s)` with the
  implementation's scale 8, widened to the literal's fractional digits. Never
  compare a number as DOUBLE. BOUNDARY: DuckDB's JSON store itself reads a
  JSON number as DOUBLE, and a JSON-typed column gives back only that
  DOUBLE's shortest text (`0.10000000000000001` -> `0.1`, a 28-digit decimal
  -> `1.2345678901234569e27`); digits beyond that are gone before any cast.
  Integers are exact (int64 store); a decimal is exact up to that text, and
  an over-precision value rounds to the scale, as the engine does.
  `test_a_decimal_beyond_the_double_of_the_json_store_is_a_documented_limit`
  pins it.
- Codings (`_codings_expr`): `CodeableConcept.coding` (array or single object) of
  every element, or the element itself when it is a `Coding` (`Encounter.class`).
- A reference path may be repeated or single, a `Reference` object or the string
  itself. `matching_records` = the reference is present; `resolved_records` = at
  least one of its references names a stored resource, read as the engine's
  `resolve()` reads it (`Type/id`, absolute, `/_history/` stripped, a bare id or
  `urn:uuid:` by id of any type). A string outside the R4 reference grammar
  names nothing. The resolution is a `ReferenceResolution`: one unnest per
  record and an equality semi-join, never a per-reference subquery.
- Evaluated predicates are exactly `EVALUABLE_PREDICATE_OPERATORS`; anything
  else (temporal kinds, `call`, `other`, `quantity`, values without typed items)
  is `predicate_not_evaluable`. Numbers compare in an exact type (CR-002), ISO
  dateTime/time as text.
- A named code keeps its operator (PR119-R04). `~` / `~in` are CQL Code
  equivalence: code and system by string-equivalence key (case-folded,
  whitespace collapsed), display and version ignored. `=` / `!=` / `in` are
  equality as the engine's `coding_matches_exact` reads it: code, system,
  display and version, an element the declaration leaves out must be absent.
  A system is read through the engine's `SystemResolver` spellings (OID, SNOMED
  module URL). Over the element's codings a positive operator holds when at
  least one coding satisfies it; a null code, a system on one side alone, or no
  coding at all is UNCERTAIN (not counted): CQL 1.5 §9.1. `!~` is true when no
  coding is equivalent and never null (§9.7); `!=` is null when `=` is (§9.2).
  The engine's dynamic `coding_matches` answers FALSE where CQL says null and
  compares case-sensitively; the assessment follows CQL, pinned by hand.
  The equivalence key is applied to BOTH sides of the system comparison — the
  record's system AND every declared spelling (URL, OID, the SNOMED module
  pattern), through `_equivalence_key_sql` / `_equivalence_key`. Trap: folding
  the record's system while quoting the declared one verbatim can never match
  a system URL with an upper-case letter, and every
  `terminology.hl7.org/CodeSystem/...` URL has them (FHIR4-198). The
  operator-table test
  (`test_every_cell_of_the_operator_table_executes_on_a_row_that_has_the_element`)
  runs every declared cell on a row whose system and literal are the SAME
  mixed-case spelling (`SYSTEM = "http://S"`), so a declared cell whose SQL
  cannot match fails there (the `code` `~` / `~in` / `!~` cells did before the
  fix), and its sibling `*_fhir4_198` tests pin both fold directions. The two
  keys are one definition for ASCII only: Python `casefold` and SQL `lower`
  differ on non-ASCII text (`'Straße'`, `İ`, `ﬁ`) and on `\f`, so `~` is not
  symmetric on such input; unreachable for a system, which is a URI or an OID.
- A scalar String `~` / `!~` / `~in` is CQL String equivalence: the same
  equivalence key the named-code path uses. Scalar strings compare by
  `_equivalence_key_sql` and nothing else (CR-003: the base read
  `upper(trim(element))` against the raw literal — no case-fold, no
  whitespace collapse — so `'a  b' ~ 'a b'` matched nothing). The Python key
  and the SQL key fold tab/LF/CR/space only (the FHIRPath whitespace
  doctrine); an NBSP is a character, and `str.split()` must not be used
  (CR-011). Null policy of every scalar predicate: no element at the path,
  or a JSON-null one, is a null operand (§9.1), so `=` / `~` / `!=` count
  nothing (§9.2: `!=` is null when `=` is) and `!~` counts the record (§9.7:
  never null). A number's text is never a JSON-null `'null'`: `json_type`
  decides.
- Value sets: `in` is equality (code equal, system equal or absent in the
  expansion row), `~in` the same by equivalence key. `=` / `!=` / `~` / `!~` on
  a value set are not evaluated.
- A predicate or element of a profiled retrieve counts every row of the base
  type; the profile is its own requirement. `matching_patients` is what the
  report's relevance projection reads. A setting value in a size unit the assessment does not list is `SettingUnitError` naming the setting (`assess.setting_to_bytes`), never a `KeyError`.

## Replay (`replay.py`)

- Evaluation is the conformance-harness shape (`CQLToSQLTranslator` +
  `prepare_population_metadata` + `translate_library_to_population_sql(patient_ids=...)`),
  never the public `fhir4ds.evaluate_measure` (wrong flags; `docs/history/`). The
  loader returns a parsed `Library`; `fhir4ds/cql` is read-only here too.
- `_Session` attaches the file `READ_ONLY` (sha256 checked before and after) and
  replays on an in-memory copy; a patient with no baseline row is `undetermined`.
  `load_terminology` is the one snapshot-terminology + file-overlay rule; the
  CLI `assess` uses it too (a same-named table in another catalog is never taken).
- A referenced value set neither in the snapshot nor given in `value_set_paths`
  answers unknown in the membership UDFs: the baseline raises `ReplayError`
  naming every such URL unless `allow_unloaded_valuesets=True`. "Referenced"
  includes a value set reached through a definition alias (`define A: "W"`,
  `in A`, an alias of that alias, `Lib."A"`): the guard follows the definition's
  expression, so a one-hop alias is found TWICE (its own statement and the use
  site) and only the second hop proves the rule — an alias-chain loop or a chain
  past 32 is a `ReplayError`, never a skipped name.
- Edit vocabulary (`EDIT_OPS`): `set_field` (the field must exist), `add_coding`,
  `delete_field`, `add_resource` (must not exist, same patient), `remove_resource`,
  `add_field` (the field must be ABSENT, appended last: the order is pinned);
  an edit on another patient's resource, or any other op, is `EditError`.
- After an edit the resource must keep its identity (type, id) and stay with its
  patient, re-derived with the loader's attribution (PR119-R06): a change of
  either is `undetermined` with the reason.
- Every artifact carries a `WorkloadIdentity`; a join of two artifacts verifies
  the shared fields and refuses a mismatch by name (PR119-R08).
- States (`REPLAY_STATES`): `replay_confirmed` (a flag moved), `no_change`,
  `undetermined` (an edit outside the vocabulary or a failed evaluation — the
  error text is recorded), `potential` (no edit proposed and the finding is
  potentially relevant for this workload). `before` is always the baseline flag
  row when the patient has one; `after` is `None` outside the two replay states.
- The session has ONE resource relation, `resources` with patient column
  `patient_ref` (what the translated SQL and the `resolve()` macro read): the
  selected snapshot table (`source_table`, any quoted identifier, either patient
  column) is exposed as a VIEW under that name and replaced by the scratch copy
  of the SAME rows. Never expose the snapshot table under its own name: the
  population SQL then reads `FHIRDataLoader`'s empty `resources` (PR119-R05). A
  baseline that returns no row while the snapshot has patients is a `ReplayError`.
- Each replay runs in `BEGIN ... ROLLBACK` on the one scratch copy: no replay sees
  another's edit and the scratch returns to the original. Only a failing BASELINE
  raises (`ReplayError`); a failing replay is a state.
- SQL in `replay.py` names fixed, quoted identifiers and binds every value.

## Missing fields (ADR 0017, FHIR4-191)

- A missing required field is OBSERVED, a value derived from the requirement's
  expected value is a CANDIDATE (`basis: added_value`, labelled proposed, never
  found), and only a replay that moves the flags writes CONFIRMED; three
  separate objects, counts never summed, no candidate for a `partial`
  requirement. `add_field` adds one absent field, validates the value against
  the field's FHIR type and never creates a parent.
- INV-11 (three categories, never blended): a candidates file has no
  `confirmed` key; an impact says `confirmed` only after a replay and only as
  predicted; no count is a sum across categories.
- INV-12 (`add_field` adds ONE absent field): present -> refused, parent absent
  -> refused, type unknown or unsupported -> refused, value valid for the
  field's type -> else refused.
- INV-13 (a candidate's value has one source): the requirement's typed
  `PredicateValue` or a LOADED expansion; `text` is never parsed; an unloaded
  or empty expansion proposes nothing.
- OBSERVED is per (record, requirement): `record_evidence` is the record-level
  twin of the grouped query (same row set plus `id`; the grouped text is
  golden-pinned), keeping only records where an eligible path is not
  populated. A patient is failing a requirement only when the ASSESSMENT does
  not list them in `matching_patients`: unflagged records count too.
- `candidates.py` runs on an UNREGISTERED connection (the `assess` shape): the
  record query reads `trim`, which is the CQL `Trim` macro on a registered one
  (AMUX-353). RT-C builds candidates on its assessment connection, never on
  `report()`'s.
- A candidate is never suppressed because of a sibling; it states
  `sufficiency`. A sibling is another supported requirement of the type that
  shares a `(library, definition)` path. A spelling of a CHOICE element the
  record lacks is not another absent field (`effectiveDateTime` when
  `effectivePeriod` is present); a spelling the record holds is judged on its
  own value; a requirement on the candidate's OWN path is read, not presumed
  satisfied: it is satisfied only if the proposed value satisfies it (else the
  candidate is `blocked_by_present_values`; a named-terminology operand on the
  same path is `unevaluated`). Sufficiency is a label, the replay is the arbiter:
  on CMS125 the numerator's status candidate is `unknown` (its category sibling
  is satisfied; the temporal predicates on `effective[x]` are `partial`, so
  unevaluated) and replays `confirmed`.
- A value-set witness is the first member in SORTED `(system, code)` order.
- `predicted` is empty without a baseline: flags that move are then
  `flags_changed_not_as_predicted`, never `confirmed`.
- `ReplayResult.measure_impacts()` returns ONLY the four legacy keys;
  `ReplayResult.to_dict()` writes schema 2. The report's `measure_impact`
  column reads the legacy mapping whatever the file's version.

## Traps

- `replay.py` calls the loader's PRIVATE members
  `FHIRDataLoader._extract_patient_ref` and `_validate_resource_identity`
  (PR119-R06: the replay re-derives identity and patient exactly as the loader
  attributes them). They are private members of `fhir4ds.cql` and can move
  without notice: a public accessor (`FHIRDataLoader.patient_ref(resource)` /
  `resource_identity(resource)`) is wanted — card PR119-CR-008. Until it
  exists, an upstream rename surfaces here as `AttributeError` in
  `test_replay.py`; do not re-implement the attribution in this package.

## Tests

`PYTHONPATH=$PWD TZ=UTC python3 -m pytest fhir4ds/workload fhir4ds/piqi fhir4ds/cli -q -p no:cacheprovider`

RT-C: `PYTHONPATH="$PWD:$PWD/examples/reference-workflows" python3 -m pytest examples/reference-workflows/tests/test_rt_c_workload.py -q`.

## v0.0.31 rules

- `contract_from_dict` raises `ValueError` for a document that is not a JSON object;
  `cli/workload.py::_read_contract` names the file for every problem (not JSON, not an
  object, missing field, hash mismatch). `run()` no longer catches a bare `KeyError`.
- `table_exists` takes a relation name whose parts are identifiers or double-quoted
  identifiers (`_require_relation_name`); it never executes anything else.
- `extract_workload` refuses a `workload_id` that `WorkloadIdentity` would refuse. A
  `library_loader` signals a missing include with `FileNotFoundError` or
  `extract.LibraryNotFound`; any other exception is reported.
- `configure_parser` sets the command family's description, so `fhir4ds workload --help`
  and `python -m fhir4ds.workload --help` print the same contract.
