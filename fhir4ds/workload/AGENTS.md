# fhir4ds.workload — working notes

Rules for editing `fhir4ds/workload` (what FHIR data a CQL workload requires).

## Where things are

- `contract.py` — pure data, schema version 1: `WorkloadContract`, `Requirement`,
  `CoverageGap`, `CoverageSummary` and the id functions (`requirement_id`, `gap_id`).
- `extract.py` — `extract_workload(source, library_loader, *, workload_id, ...)`:
  CQL sources -> contract; one walker (`_Extractor`) dispatched by AST class name.
- `tests/test_extract_workload_contract.py` — unit tests plus the two real measures.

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
