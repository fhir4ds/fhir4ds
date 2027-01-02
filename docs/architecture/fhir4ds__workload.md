# fhir4ds.workload — architecture

Part of: [fhir4ds](../../AGENTS.md). Working notes: [fhir4ds/workload/AGENTS.md](../../fhir4ds/workload/AGENTS.md).
Decision record: [ADR 0012](../adr/0012-the-workload-contract-is-separate-from-the-finding-model.md).

## Purpose

`fhir4ds/workload` answers "does this data hold what this CQL workload reads?"
(AMUX-308). It derives a versioned, machine-readable **workload contract** from
authored CQL and its included libraries, answers that contract on a snapshot
table with a handful of grouped DuckDB queries, renders the contract for a
measure author, and replays a proposed data change against the workload on a
scratch copy. The contract is pure data — no SQL, no patients — and the quality
report (`fhir4ds/piqi`) reads it as mappings; nothing merges into the finding
model.

## Module map

| file | responsibility | key symbols |
|---|---|---|
| `contract.py` | Schema version 3 of the contract: requirements, gaps, coverage summary; content-addressed ids; typed predicate values; JSON round trip (a schema-1 or schema-2 file is refused with its version named) | `WorkloadContract`, `Requirement`, `PredicateValue`, `Scalar`, `CoverageGap`, `RequirementKind`, `GapReason`, `Dependency`, `requirement_id`, `contract_from_dict` |
| `extract.py` | Pure extractor: CQL sources -> contract. One AST walker dispatched by node class, with function inlining, conservation and determinism checks | `extract_workload`, `ConservationError`, `LibraryLoader` |
| `assess.py` | Assessment on a snapshot table: one grouped query per resource type, per-requirement status and counts, optional population flags; the record-level twin of that query for the per-record evidence (ADR 0017) | `assess_workload`, `WorkloadAssessment`, `RequirementAssessment`, `AssessmentStatus`, `InputReason`, `UnavailableInput`, `build_grouped_query`, `build_record_query`, `record_evidence`, `RecordEvidence`, `patient_record_counts`, `requirement_is_absence_eligible` |
| `compare.py` | Comparison of a contract with the agent-written expected requirements (adjudicated in the loop's `m2_adjudication.md`; human review pending) | `compare_requirements`, `Comparison`, `Match`, `Disagreement` |
| `listing.py` | The contract rendered for a measure author (Markdown or HTML) | `render_listing`, `LISTING_FORMATS` |
| `replay.py` | Baseline population flags on the original snapshot; replay of proposed edits (authored, or candidates) on an in-memory copy; the edit vocabulary (`add_field` since ADR 0017); the `IMPACTS.json` artifact (schema 2; `measure_impacts()` stays the legacy mapping) | `run_baseline`, `run_replay`, `PopulationRun`, `ReplayFinding`, `ReplayResult`, `ReplayError`, `EditError`, `EDIT_OPS`, `REPLAY_STATES`, `IMPACTS_SCHEMA_VERSION`, `read_edits`, `load_valueset_resources` |
| `evidence.py` | The typed model of the three evidence categories (ADR 0017): an OBSERVED `AbsentField`, a CANDIDATE `MissingFieldCandidate` with its `ValueProvenance`, `SiblingSet` and `Sufficiency`, the fixed `CandidateRefusal` vocabulary | `EvidenceCategory`, `CandidateBasis`, `CandidateStatus`, `CandidateRefusal`, `Sufficiency`, `AbsentField`, `MissingFieldCandidate`, `ValueProvenance`, `SiblingSet`, `candidate_id` |
| `field_values.py` | The value of a field validated against the field's FHIR type, read from `FHIRSchemaRegistry`: a pinned table of type codes and JSON shapes; everything else refused with a typed error | `validate_field_value`, `field_type_code`, `FIELD_VALUE_SHAPES`, `FIELD_VALUE_TYPES`, `FieldValueError`, `UnknownFieldType`, `UnsupportedFieldType`, `InvalidFieldValue` |
| `candidates.py` | OBSERVED absences (per record and requirement) and CANDIDATE values derived only from the requirement's typed value or a loaded expansion; sufficiency over the sibling requirements; the `CANDIDATES.json` artifact (schema 1) under a `WorkloadIdentity` | `build_candidates`, `observe_absent_fields`, `propose_missing_fields`, `candidates_from_dict`, `candidates_to_dict`, `CandidateSet`, `CANDIDATES_SCHEMA_VERSION`, `WITNESS_OPERATORS` |
| `__main__.py` | `python -m fhir4ds.workload` = `fhir4ds workload` (`fhir4ds/cli/workload.py`) | — |
| `tests/` | Extractor (table-driven CQL snippets, the two QI-Core measures), assessment on synthetic rows and a 200k-row scale bound, comparison against the agent-written expected files, listing, replay | `test_extract_workload_contract.py`, `test_assess_workload.py`, `test_assess_scale.py`, `test_compare_expected_requirements.py`, `test_listing.py`, `test_replay.py` |

## How it fits together

1. **Extract (pure).** `extract_workload(source, library_loader, *, workload_id,
   ...)` parses the main library and every include the loader returns, maps
   `{population label -> definition name}` when a Measure resource supplies it,
   and walks every reachable definition. A `Retrieve` becomes a resource
   requirement (a profile requirement when the type resolves in
   `ProfileRegistry`, else a gap), property chains rooted at a retrieve alias
   become element requirements, comparisons on them become predicates, and
   `resolve` / `references` / `with` become reference requirements. Anything
   else is a `CoverageGap` with a fixed `GapReason`. Every requirement carries
   every dependency path that reaches it. The extractor checks conservation
   itself (every `Retrieve`, `BinaryExpression`, `MethodInvocation` and
   `FunctionRef` is a requirement, a gap or an explicit no-dependency marker)
   and raises `ConservationError` otherwise.
2. **Assess (DuckDB).** `assess_workload(contract, connection, source_table=,
   loaded_valuesets=, population_flags=)` answers every requirement on the
   snapshot table (`id, resourceType, resource, patient_id|patient_ref`): one
   grouped query per resource type. Each distinct JSON extraction is one column
   of a materialized row set and each condition is evaluated once per record;
   the three counts (records, distinct patients, the patients) read those
   columns. A requirement is `assessed`, `unavailable` (with the `InputReason`)
   or `not_applicable`; a number is never defaulted to zero. `population_flags`
   carries a baseline run unchanged.
3. **Compare.** `compare_requirements(contract, expected_file)` reports correct /
   missing / misleading items against an agent-written expected-requirements
   file (adjudicated in the loop's `m2_adjudication.md`; human review pending).
   As of 2026-12-20: CMS125 166 correct / 20 missing / 10 misleading, CMS50 47 /
   9 / 11, every disagreement named in the comparison test's allowlist.
4. **Project.** `fhir4ds/piqi/reporting.py` reads the assessment mappings
   duck-typed: each finding gains a `workloads` projection
   (`{workload, version, requirement_id, kind, relevance, membership}`; relevance
   is `potential`, `no_matching_record`, `unscoped` or `unavailable`) and the
   report gains `workload_coverage.csv` / `.json` and an HTML section.
   `piqi` never imports `workload`.
5. **List.** `render_listing(contract, format=)` writes the contract for a
   measure author: one section per population (per definition for a plain
   library), each requirement on one line followed by its dependency paths and
   the gap written where the author wrote it.
6. **Baseline and replay.** `run_baseline` evaluates the workload's populations
   on the original snapshot with the conformance-harness shape
   (`CQLToSQLTranslator` + `prepare_population_metadata` +
   `translate_library_to_population_sql(patient_ids=...)`) and records
   per-patient Boolean flags. `run_replay` then applies each proposed edit —
   one finding at a time, inside `BEGIN ... ROLLBACK` on an in-memory copy of
   the rows — and compares the flags: `replay_confirmed`, `no_change`, or
   `undetermined` with the error recorded; a finding with no edit proposed stays
   `potential` when it is potentially relevant. The result is the report's
   `measure_impacts` mapping. A value set the CQL references that nobody loaded
   makes the baseline raise `ReplayError` (its membership would be unknown).

## Dependencies

**Into the package (from the rest of fhir4ds):**

- `extract.py` imports the CQL parser, `ProfileRegistry`, `FHIRSchemaRegistry`
  and the translator's `TERMINOLOGY_PROPERTY_DEFAULTS` (read-only
  configuration). It imports no DuckDB and opens no connection (INV-1).
- `assess.py` and `replay.py` import `quote_identifier` / `quote_sql_literal`
  from `fhir4ds.sources.base`.
- `replay.py` uses `CQLToSQLTranslator`, `parse_cql`, `fhir4ds.register` and
  `FHIRDataLoader` (value sets, and the patient-attribution doctrine for an
  added resource) read-only.
- `fhir4ds/cql` is not modified by this package (INV-6).

**Out of the package:** `duckdb` (lazily, in `assess.py` and `replay.py`),
stdlib only elsewhere. No third-party dependency (AC-8).

**Consumers:** `fhir4ds/cli/workload.py` (`fhir4ds workload
extract|assess|baseline|replay`), `fhir4ds/cli/main.py` (lazy),
`fhir4ds/piqi/tests` (builds assessments through the package).

## Resources

- Reads: CQL sources and includes supplied by the caller; a snapshot table
  (`id, resourceType, resource, patient_id|patient_ref`); the
  `valueset_codes` table `FHIRDataLoader.load_valuesets` writes, or ValueSet
  resources given as JSON / NDJSON files or directories.
- Writes: the contract JSON (`extract`), the listing (Markdown/HTML), the
  assessment JSON, the baseline JSON and the impacts JSON — each only to the
  path the caller names.
- Replay attaches the snapshot database `READ_ONLY` and checks the file's
  sha256 before and after; it never writes the file.
- Tests read the QI-Core 2025 corpus (`tests/data/ecqm-content-qicore-2025`)
  when the submodule is present; without it the two real-measure tests skip.

## Invariants and traps

- **Artifact identity (PR119-R08).** `fhir4ds/workload/identity.py` defines one
  `WorkloadIdentity` that a baseline (`PopulationRun.identity`), an assessment
  (`identity` in its JSON, assessment schema 2) and the report's workload
  projection all carry: workload id and version, the contract's `contract_hash`,
  the snapshot identity and the sorted URLs of the loaded value sets. A
  file-backed snapshot is its file's sha256; an in-memory connection is named by
  the caller (`snapshot_identity`, required). `assess` refuses population flags
  from another contract or snapshot, the report refuses an assessment without the
  envelope, and the listing shows the declaring library of every term.

- INV-1 pure extractor; INV-2 conservation (raises); INV-3 no SQL and no
  patients in the contract; INV-5 every identifier and literal in assessment
  SQL passes `quote_identifier` / `quote_sql_literal` and every element-path
  segment must be an element name; INV-6 `fhir4ds/cql` untouched; INV-7 the
  relevance is a projection on findings; INV-8 no silent zero (an unassessed
  requirement is `unavailable` on the finding, and replay refuses an unloaded
  value set); INV-9 nothing workload-specific in logic; INV-10 no new
  FHIR-knowledge table — the FHIR names the logic uses are a pinned set.
- Expected requirements are agent-written, not human-reviewed (plan decision
  3): AC2 as written ("zero misleading") is not met — CMS125 20 missing / 10
  misleading, CMS50 9 / 11 — all adjudicated in the comparison test.
- The requirement id hashes WHAT is required, never the structural path or the
  dependency: the same requirement reached through two definitions is one
  requirement with two dependency paths.
- A terminology name (value set, code, code system) resolves in the library the
  expression is written in, or the one an `Alias."name"` names; no other library
  is searched by name (CQL 1.5 §2.5). The declaring library is part of the
  terminology (`terminology.library`), of the predicate that names it
  (`predicate.value.library`) and so of both requirement ids. Schema 3; a schema-2
  file (names resolved across libraries, main first) is refused.
- An include whose loaded text declares another version than the `include`
  statement is walked (the engine evaluates it and warns) and listed with
  `declared_version`.
- Two extractions of the same inputs are byte-identical (`sort_keys=True`),
  and so are two assessments of the same inputs.
- A predicate row is "records satisfying this requirement ALONE". It is not
  workload eligibility, which only evaluating the measure decides.
- A predicate is evaluated only for the (operator, value type) pairs in
  `contract.EVALUABLE_PREDICATE_OPERATORS`; any other pair is `partial` in the
  contract and `predicate_not_evaluable` in the assessment, both from that one
  table. A named code keeps its operator: `~` is CQL Code equivalence (code and
  system case- and whitespace-insensitive), `=` is exact as the engine's
  `coding_matches_exact` reads it, `!~` is never null and `!=` is null when `=`
  is; a null code, a system on one side alone or no coding at all is uncertain
  and not counted. `not (comparison)` is recorded as `not <operator>` and not
  evaluated.
- One path traversal answers every record shape: each path level is read as an
  array's items or as a single value, so a path that FHIR declares repeated is
  read the same when a record carries one object. Codings come from a
  `CodeableConcept` and from a direct `Coding`. A reference path may be
  repeated: a record is `resolved` when at least one of its references names a
  stored resource, read as the engine's `resolve()` reads a reference.
- `FHIRSchemaRegistry` holds resource-level elements only: a path that
  continues inside a datatype is `partial`, never a gap; a first segment the
  registry lacks is `unknown_element`.
- Replay never uses the public `fhir4ds.evaluate_measure`: it gives wrong flags
  on the CMS50 case set (the M0 record in
  [docs/history/2026-12-20-amux-308-workload-contract.md](../history/2026-12-20-amux-308-workload-contract.md);
  a pre-existing defect, not fixed here). The library loader must return a
  parsed `Library`.
- The generated population SQL counts a patient per `Patient` resource and
  reads the snapshot as `resources(id, resourceType, resource, patient_ref)`;
  `replay._Session` attaches the file read-only and exposes that shape through
  a view, then replaces the view by an in-memory copy for the replays.
- The membership UDFs read the replay connection's `valueset_codes`, not the
  snapshot's: `_Session` reloads the snapshot's table through
  `FHIRDataLoader.load_valuesets` (which fills the native cache) and then any
  files given. A value set nobody loaded answers unknown, so the baseline
  refuses to run rather than record False.
- Edit vocabulary (`EDIT_OPS`): `set_field` (replace; the field must exist),
  `add_coding`, `delete_field`, `add_resource` (must not exist; its patient
  comes from the loader's attribution doctrine and must be the finding's
  patient), `remove_resource`. Anything else is `EditError` -> `undetermined`.
- States (`REPLAY_STATES`): `potential`, `replay_confirmed`, `no_change`,
  `undetermined`. Only a failing BASELINE raises (`ReplayError`); a failing
  replay is a state with the error text.
- `membership` (in a population or not) is a separate field of the `workloads`
  projection and exists only with a baseline run; `relevance` never changes.
- The listing is generated from the contract only and escapes every value that
  comes from the CQL for its format; tests compare against the text with the
  Markdown escapes removed.
- The assessment's cost is bounded by the rows of each resource type (each
  extraction runs once per record), not by the number of requirements. Measured
  2026-12-20 on the MIMIC demo: CMS125 22.8 s for 813,540 Observations (it was
  4,034 s when a value-set condition re-extracted the document per code); the
  scale test bounds the shape.
- `setting_to_bytes(text, setting)` (`fhir4ds/workload/assess.py`) parses one memory-setting value; an unlisted unit or a value with no number raises `SettingUnitError` (a `ValueError`) naming the setting and the value, never a `KeyError` that aborts the assessment.
- In `fhir4ds/workload/extract.py`, a property chain read through a call is the predicate kind `call`, and `contract._UNEVALUABLE_PREDICATE_KINDS` (`temporal`, `call`) is the one statement both sides consult: such a requirement is `partial` and `matching_records` is `None`.

## Open questions

- (closed by ADR 0017) A "fill a missing field" edit belongs in the vocabulary:
  `add_field` adds one absent field, and `fhir4ds workload candidates` derives
  the value from the requirement.
- Whether the assessment should split a resource type's conditions across
  several queries when the row count is large (measured in the M5 note, no
  target set — AC7).
- Whether replay should also take an AutoCoder output as the edit source (plan
  5.6 names it; v0 takes the JSON edit file only).
- Who maintains the agent-written expected-requirements files, and when the
  human review happens (decision 3: a later card).
