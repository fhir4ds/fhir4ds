# fhir4ds.workload — working notes

Rules for editing `fhir4ds/workload` (what FHIR data a CQL workload requires).

## Where things are

- `contract.py` — pure data, schema version 1: `WorkloadContract`, `Requirement`,
  `CoverageGap`, `CoverageSummary` and the id functions (`requirement_id`, `gap_id`).
- `extract.py` — `extract_workload(source, library_loader, *, workload_id, ...)`:
  CQL sources -> contract; one walker (`_Extractor`) dispatched by AST class name.
- `tests/test_extract_workload_contract.py` — unit tests plus the two real measures.
- `assess.py` — `assess_workload(contract, connection, source_table=...)`: one grouped
  DuckDB query per resource type; `contract.py::contract_from_dict` reads a contract file.
  `population_flags=` carries a baseline run (`PopulationRun.to_dict()`) into the assessment.
- `listing.py` — `render_listing(contract, format="markdown"|"html")`: the contract for a
  measure author (`fhir4ds workload extract --listing FILE`).
- `replay.py` — `run_baseline` / `run_replay`: population flags on the original snapshot and
  a replay of proposed edits on a scratch copy (`fhir4ds workload baseline|replay`).
- `__main__.py` — `python -m fhir4ds.workload` is `fhir4ds workload` (`fhir4ds/cli/workload.py`).
- `tests/test_assess_workload.py` — synthetic rows per requirement kind.

## Rules to keep

- `extract.py` imports no DuckDB, opens no connection, does no I/O of its own: it
  takes the source and a `library_loader(alias, version) -> text` and imports only
  the parser, `ProfileRegistry`, `FHIRSchemaRegistry` and the translator's
  `TERMINOLOGY_PROPERTY_DEFAULTS` (read-only configuration, the element an
  implicit retrieve filter `[T: "VS"]` reads; injectable as `code_paths`).
- `fhir4ds/cql` is read-only here (INV-6).
- Conservation (INV-2): every `Retrieve`, `BinaryExpression`, `MethodInvocation`
  and `FunctionRef` in a reachable definition maps to a requirement, a gap or the
  explicit `NO_DATA_DEPENDENCY` marker; `_check_conservation` raises otherwise.
  Both the walker and the recount build structural paths through `iter_children`.
- A combining node (`and`, `or`, arithmetic, `precision of`, built-in calls) maps to
  its operands' ids; when its operands are only definition references it is resolved
  after every definition is walked (`_resolve_pending`).
- Content address: `requirement_id` hashes WHAT is required (kind, type, profile,
  terminology, path, predicate), never the structural path or the dependency; the
  same requirement reached twice is one requirement with two dependency paths.
- Output is sorted by id and includes load in alias order: two extractions of
  the same inputs are byte-identical (`to_json`, `sort_keys=True`).
- Nothing workload-specific in the logic (INV-9: no measure id, no profile name).
  The FHIR knowledge the logic names is a sanctioned, pinned set (INV-10):
  `birthDate` (CQL 1.5 §8.2, the age operators), the `_PREDICATE_KIND_BY_ELEMENT`
  elements (plan §5.3), the `meta.profile` / `coding` / `system` / `code` /
  `reference` JSON shape and the snapshot columns in `assess.py` (plan §4).
  `test_inv10_...` pins that set exactly: another FHIR element name in the logic
  fails it and must be adjudicated first. Types, profiles and paths otherwise
  come from `ProfileRegistry`, `FHIRSchemaRegistry` and PIQI view metadata.
- No silent defaults: an unresolvable thing is a `CoverageGap` with a fixed
  `GapReason`, or the run raises (`ConservationError`, `ParseError`, `ValueError`).

## Traps

- `FHIRSchemaRegistry` holds resource-level elements only (no datatypes): a path
  that continues inside `Period`, `Coding`, `Reference` ... is a `partial`
  requirement, never a gap; a first segment the registry lacks is `unknown_element`
  (QI-Core model extensions such as `Patient.race` land here).
- A trailing `.value` on a lower-case (primitive) type is dropped; on a complex
  type (`valueQuantity.value`) it is kept (the FHIR naming rule, not a table).
- A retrieve's filter is three requirements: the terminology, the element it
  filters (`type in "VS"`, or the default code path) and a predicate on it; a
  profiled retrieve puts its profile on every requirement it reaches (resource,
  terminology, element, predicate).
- `X is T` types a choice path exactly as `X as T`; neither adds a predicate.
- The operator text is what the CQL says: `during day of X` and `ends during day
  of X` arrive as `during` plus `precision of` / a `during` unary on the right.
- An alias bound to an element path (`X.type T`, `let d: singleton from R.a`,
  `Coalesce(a.x, a.y) Z`, `convert X to days`, `X as Interval<T>`) keeps that
  path: a chain or a comparison on it is an element / predicate on the full path.
- A `with` clause names the reference element the join reads: the paths the
  condition roots at the primary alias, following the alias into an inlined
  callee's parameter and into a query alias; reference-kind paths win.
- Only `resolve` / `references` / `getReference` turn their receiver into a
  `reference` requirement.
- In Patient context the age operators (`AgeInYearsAt` ...) read the context
  resource's birth date; it is the one FHIR element name in the logic
  (`_PATIENT_BIRTH_DATE`, CQL 1.5 §8.2).
- `populations` maps a label to one definition name or several (supplemental
  data entries share one label).
- A method call's receiver is the callee's first positional argument, fluent or
  not; `Alias."fn"(x)` is a library-qualified call, not a receiver (FHIR4-56).
- A parameter whose argument cannot be followed is bound from its declared type
  (`List<T>`, `Choice<...>` unwrapped); a non-resource declared type is a value
  (navigation inside it emits nothing); no declared type is `argument_unbound`.
- `resolve()`, `references()`, `getReference()` and `with` / `without` produce
  `reference` requirements and are never inlined as user functions.
- `union` / `|` / `intersect` / `except` carry no data dependency: the node maps
  to its operands' ids and adds no gap (its query alias binds to the union of
  the operands' resources). Tuples, cases and casts of non-paths are gaps: read
  `gap.expression_kind` before calling that breakage.
- Overloads are distinct objects: conservation tracks walked function bodies by
  identity, not by name.
- Importing the registries pulls `fhir4ds.cql.translator` (and DuckDB) into
  `sys.modules` transitively; the extractor itself never touches it.

## Assessment (`assess.py`)

- Statuses: `assessed | unavailable | not_applicable`. Reasons (`InputReason`, fixed):
  `valueset_not_loaded`, `valueset_without_url`, `predicate_not_evaluable`,
  `codesystem_not_assessed`, `profile_without_url`, `no_resource_type`,
  `no_element_path`, `context_not_assessed`.
- A number is never defaulted to zero (INV-8): an unavailable row has
  `matching_records`/`distinct_patients`/`matching_patients` = null; a measured
  zero (empty table, loaded-but-empty value set) is `assessed` with 0.
- A predicate row is "records satisfying this requirement ALONE"; it is never
  workload membership. Do not call it eligibility.
- One grouped query per resource type (`build_grouped_query`), every condition a
  `count(*) FILTER` / distinct-patient / `matching_patients` triple. The rows are
  aliased `fhir4ds_workload_rows`: a fragment's subqueries (reference resolution,
  value sets) carry their own FROM, and an unqualified column resolves to the
  innermost scope (a reference test silently answered FALSE before the alias).
- INV-5: table and column names pass `quote_identifier`, every literal
  `quote_sql_literal`, every element-path segment must match `[A-Za-z][A-Za-z0-9]*`
  or the assessment raises `ValueError`. Contract text comes from CQL and is data.
- Value sets are read from the table `FHIRDataLoader.load_valuesets` writes
  (`valueset_codes`, default name); `loaded_valuesets=` names value sets loaded
  with an empty expansion so their zero is measured, not unavailable. DuckDB
  forbids a subquery inside a lambda: value-set membership is an `EXISTS` over
  `list_contains(...)` of the row's codings, never `list_filter(... EXISTS ...)`.
- Element paths are read with `[*]` at every level (`$.name[*].given[*]`): a plain
  path returns NULL through a multi-valued level. `[*]` on a non-array answers
  `[]`, so fall back to the plain path then. JSON values are compared through
  `json_extract_string(element, '$')`, never a `::VARCHAR` (that keeps the quotes).
- Evaluated predicates: `= != ~ !~ in ~in` on string/boolean values, `< <= > >= =
  !=` on integer/decimal (numeric cast) and dateTime/time (ISO text), `in`/`~in`
  on a value set or code named in the contract. Temporal kinds, `call`, `other`,
  `quantity` and list values are `predicate_not_evaluable`.
- A predicate or element of a profiled retrieve counts every row of the base
  type; the profile is its own requirement.
- `matching_patients` (sorted) is what the report's relevance projection reads;
  it travels in the JSON beside the counts.

## Comparing with expected requirements

- `compare.py` (pure, no pytest): `compare_requirements(contract, expected_file)`
  matches by kind, resource type, profile, terminology (a predicate's terminology
  and value are informational), element path (`value[x]` and a raw choice name
  match every concrete spelling; one path may extend the other) and, for
  predicates, (kind, path, operator) with `day of` folded into the operator.
  A dependency is justified by ANY expected item naming the same thing: the
  contract merges one requirement's dependencies over every path that reaches it.
- Contract `context` requirements are outside the expected format
  (`outside_format`); requirements no population reaches are `unreached`, not
  misleading (the expected files list only what the populations use).
- A pseudo-path (`prevalenceInterval()`) is never matched.

## Listing (`listing.py`)

- Generated from the contract only, never hand-edited (plan §5.5): it cannot drift
  from what the assessment uses. One section per population label (sorted); a plain
  library gets one section per definition; what no population reaches closes the
  listing under `Not reached from any population`. A requirement reached through
  two populations is listed under both, once per section.
- Every value that comes from the CQL is escaped for the format (Markdown: the
  CommonMark punctuation set, so `unknown_element` renders as `unknown\_element` in
  the raw text; HTML: `html.escape`). Tests compare against the text with
  backslashes removed.

## Replay (`replay.py`)

- Evaluation is the conformance-harness shape (`CQLToSQLTranslator` +
  `prepare_population_metadata` + `translate_library_to_population_sql(patient_ids=...)`),
  never the public `fhir4ds.evaluate_measure` (it gives wrong flags on 6 of 33 CMS50
  patients — the AMUX-308 M0 note). `fhir4ds/cql` is read-only here too. The loader
  must return a parsed `Library`.
- The generated SQL counts a patient per `Patient` resource and reads the snapshot
  as `resources(id, resourceType, resource, patient_ref)`: `_Session` attaches the
  file `READ_ONLY` and exposes that shape through a view (`patient_id` or
  `patient_ref`), then replaces the view by an in-memory copy for the replays. The
  file's sha256 is checked before and after; a patient with no row in the baseline
  is `undetermined`, never defaulted.
- Value sets: the membership UDFs read the replay connection's `valueset_codes`,
  not the snapshot's; `_Session` reloads the snapshot's table through
  `FHIRDataLoader.load_valuesets` (which also fills the native cache), then any
  `value_set_paths`. A value set nobody loaded answers unknown, so a population
  silently reads False — pass the value sets.
- Edit vocabulary (`EDIT_OPS`): `set_field` (replace; the field must exist),
  `add_coding` (append to a CodeableConcept's `coding` array), `delete_field`,
  `add_resource` (must not exist; its patient comes from the loader's attribution
  doctrine and must be the finding's patient), `remove_resource`. An edited or
  added resource of another patient is refused. Anything else is `EditError`.
- States (`REPLAY_STATES`): `replay_confirmed` (a flag moved), `no_change`,
  `undetermined` (an edit outside the vocabulary or a failed evaluation — the
  error text is recorded), `potential` (no edit proposed and the finding is
  potentially relevant for this workload). `before` is always the baseline flag
  row when the patient has one; `after` is `None` outside the two replay states.
- Each replay runs in `BEGIN ... ROLLBACK` on the one scratch copy: no replay sees
  another's edit and the scratch returns to the original. Only a failing BASELINE
  raises (`ReplayError`); a failing replay is a state.
- SQL in `replay.py` names fixed, quoted identifiers and binds every value.

## Tests

`PYTHONPATH=$PWD TZ=UTC python3 -m pytest fhir4ds/workload -q -p no:cacheprovider`
