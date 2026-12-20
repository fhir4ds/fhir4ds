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
- Nothing workload-specific or FHIR-knowledge-specific in `*.py` outside tests
  (INV-9, INV-10): types, profiles and paths come from the two registries only.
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

## Tests

`PYTHONPATH=$PWD TZ=UTC python3 -m pytest fhir4ds/workload -q -p no:cacheprovider`
