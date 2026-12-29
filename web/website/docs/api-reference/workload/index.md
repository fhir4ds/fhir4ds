---
id: workload-api
title: workload
sidebar_label: workload
description: "API reference for fhir4ds.workload: derive a workload contract from CQL, assess it on a snapshot, record a baseline and replay proposed edits."
---

# `fhir4ds.workload`

`fhir4ds.workload` answers one question for a CQL workload (a measure or a
library): **what does the data have to contain, and does it?** It derives a
versioned *workload contract* from the authored CQL and its includes, answers
that contract on a snapshot table, and records or replays the effect of
proposed data edits on population flags. Every artifact carries the identity
of what it was computed from (workload id and version, contract hash,
snapshot hash, loaded value sets); an artifact computed for another workload,
contract or snapshot is refused with `IdentityError`.

The package is pure data plus DuckDB queries: a contract contains no SQL and
no patients. A missing required field is **observed** per record, its
proposed value is a **candidate**, and only a replay that moves the
population flags **confirms** it; the three are never summed.

## 1. At a Glance

```python
from fhir4ds.workload import (
    extract_workload,      # CQL text -> WorkloadContract
    assess_workload,       # WorkloadContract + connection -> WorkloadAssessment
    render_listing,        # WorkloadContract -> Markdown or HTML for an author
    contract_from_dict,    # CONTRACT.json -> WorkloadContract (hash checked)
    compare_requirements,  # contract vs reviewed expected requirements
    build_candidates,      # OBSERVED absent fields + CANDIDATE values
    run_baseline,          # per-patient population flags on the snapshot
    run_replay,            # apply edits on a scratch copy, compare flags
)
```

## 2. Functions

| Function | Returns | Purpose |
|----------|---------|---------|
| `extract_workload(source, library_loader=None, *, workload_id, workload_version='', canonical=None, kind='library', populations=None, library_path=None, profile_registry=None, schema_registry=None, max_call_depth=8, code_paths=None)` | `WorkloadContract` | Derive the contract of a CQL library from its sources (includes resolved through `library_loader`). Every reachable retrieve, filter and terminology use becomes a `Requirement` or a `CoverageGap`. |
| `render_listing(contract, *, format='markdown')` | `str` | Render the contract for a measure author; `format` is `'markdown'` or `'html'`, anything else raises `ValueError`. |
| `contract_from_dict(data)` | `WorkloadContract` | Rebuild a contract from its JSON mapping; a wrong `schema_version` raises `ValueError`, any other tampering fails the `contract_hash` check naming both hashes. A non-object raises `ValueError`. |
| `assess_workload(contract, connection, *, source_table='resources', valueset_table='valueset_codes', loaded_valuesets=(), population_flags=None, snapshot_identity=None)` | `WorkloadAssessment` | Answer every requirement on `source_table` (columns `id, resourceType, resource, patient_id\|patient_ref`) with one grouped query per resource type. A requirement the data cannot answer carries `UnavailableInput(reason, detail)`. |
| `compare_requirements(contract, expected)` | `Comparison` | Match reviewed `expected["requirements"]` against the contract: `correct`, `missing` (expected, absent), `misleading` (present, not expected), `unreached`, `outside_format`. |
| `build_candidates(contract, connection, *, source_table='resources', valueset_table='valueset_codes', loaded_valuesets=(), baseline=None, snapshot_identity=None, schema_registry=None)` | `CandidateSet` | Observe absent required fields and propose one value per record, derived only from the requirement's expected value and validated against the field's FHIR type. Never a confirmation. |
| `candidates_from_dict(data, *, artifact='candidates file')` / `candidates_to_dict(candidates)` | `CandidateSet` / `dict` | Read and write `CANDIDATES.json` (schema 1). |
| `run_baseline(snapshot, *, contract, cql_text, library_loader, populations, parameters=None, source_table='resources', value_set_paths=(), allow_unloaded_valuesets=False, schema_registry=None)` | `PopulationRun` | Evaluate the workload on the original snapshot (opened read-only) and record per-patient population flags. Raises when the CQL names a value set neither in the snapshot nor in `value_set_paths`, unless `allow_unloaded_valuesets=True`. |
| `run_replay(snapshot, *, contract, cql_text, library_loader, populations, findings, edits, parameters=None, source_table='resources', value_set_paths=(), allow_unloaded_valuesets=False, candidates=(), candidates_identity=None, schema_registry=None)` | `ReplayResult` | Baseline first, then one replay per edited finding or candidate on an in-memory copy; `impacts[finding_id]` is `{state, before, after[, error]}`. |
| `validate_field_value(resource_type, path, value, registry)` | `str` | Check a value against the FHIR type of `resource_type.path`; returns the type code. |
| `file_snapshot_identity(path)` / `named_snapshot_identity(name)` / `normalize_snapshot_identity(value)` | `dict` | The snapshot part of an identity: the sha256 of a file's bytes, a caller-declared name, or either normalised. |
| `verify_identity(expected, given, *, artifact, fields=(...))` | `None` | Raise `IdentityError` naming `artifact` and the field when `given` differs from `expected`. |

## 3. Data classes

`WorkloadContract` (`schema_version`, `workload: WorkloadInfo`, `libraries`,
`requirements`, `gaps`, `coverage: CoverageSummary`); `Requirement` (resource
type, profile, terminology, `element_path`, `predicate`, `dependency`,
`source: SourceRef`, `status: RequirementStatus`); `CoverageGap` with a
`GapReason`; `WorkloadAssessment` with one `RequirementAssessment` per
requirement and an optional `population_flags: PopulationRun`;
`CandidateSet` (`identity`, `observed: tuple[AbsentField, ...]`,
`candidates: tuple[MissingFieldCandidate, ...]`); `ReplayResult`
(`baseline`, `impacts`, `details`). Enums carry fixed vocabularies:
`RequirementKind`, `RequirementStatus`, `AssessmentStatus`, `InputReason`,
`GapReason`, `CandidateBasis`, `CandidateStatus`, `CandidateRefusal`,
`Sufficiency`, `EvidenceCategory`.

## 4. Errors

| Error | Raised when |
|-------|-------------|
| `LibraryNotFound` | An included library cannot be found (`LookupError`). |
| `ConservationError` | The conservation check fails: a requirement was lost or duplicated between the CQL and the contract. |
| `IdentityError` | An artifact was computed for another workload, contract, snapshot or terminology set. |
| `EditError` | An edit is outside the vocabulary (`EDIT_OPS`), or names something the snapshot lacks. |
| `ReplayError` | The baseline run itself failed; nothing can be replayed without it. |

## 5. Command line

The same steps run as `fhir4ds workload extract | assess | candidates |
baseline | replay`; see the [workload guide](/docs/user-guide/workflows/workload/).
`python -m fhir4ds.workload` is the same command.
