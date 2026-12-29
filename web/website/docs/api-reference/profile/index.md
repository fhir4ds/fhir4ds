---
id: profile-api
title: profile
sidebar_label: profile
description: "API reference for fhir4ds.profile: a passive, versioned record of one CQL evaluation on one connection, with the CTE to definition map and a results-first comparison."
---

# `fhir4ds.profile`

`fhir4ds.profile` records **one** evaluation of a CQL library on one connection
as a versioned JSON profile: stage timings, operator families and top nodes,
which CQL definition each CTE belongs to, which engine ran each function, the
statement's inputs, memory, and the result digest. It executes the statement
as the translator wrote it and changes nothing in it (ADR 0014). It is a
diagnostic for fixtures and snapshots, not an optimizer.

Every number in the artifact is a `Metric(value, status, source, reason=None,
unit=None)` whose `status` is `measured` or `unavailable`; nothing is reported
as zero when it could not be measured. The package also carries a `LIMITATIONS`
tuple that the report prints verbatim.

## 1. At a Glance

```python
from fhir4ds.profile.capture import capture_profile   # the entry point
from fhir4ds.profile import Metric, Profile, analyze, detect_shape, family_of

profile = capture_profile(
    con,
    identity=workload_identity,     # fhir4ds.workload.identity.WorkloadIdentity.to_dict()
    cql_text=library_source,
    library_loader=None,            # resolves the includes
    populations={"IPP": "Initial Population"},
    repeats=5,                      # timed executions after the warm-up
)
```

`capture_profile` is **not** re-exported from the package root: import it from
`fhir4ds.profile.capture`. A failure during the capture is recorded in
`profile.error`, not raised. Before the engine registers, the identity's
`populations` and `parameters` are checked against the arguments; `snapshot`,
`terminology` and `contract_hash` are what the caller attests, and
`run.identity_verification` says so.

## 2. Functions

| Function | Returns | Purpose |
|----------|---------|---------|
| `capture_profile(connection, *, identity, cql_text, library_loader=None, populations, parameters=None, patient_ids=None, repeats=5, engine='as-is', plan=True, input_sources=None)` | `Profile` | Capture one evaluation: parse, metadata, SQL generation, `PREPARE`, one warm-up plus `repeats` executions, `EXPLAIN ANALYZE`. `repeats=0` plans and stops; `plan=False` skips the `EXPLAIN`. |
| `analyze(doc, *, top_limit=15)` | `OperatorSection` | The operator section of a DuckDB `EXPLAIN ANALYZE` JSON document (1.5 or 2.0 shape). |
| `detect_shape(doc)` | `str` | `'duckdb-1.5'` or `'duckdb-2.0'`; anything else raises `UnsupportedProfileError`. |
| `family_of(operator_type)` | `str` | The family of an `operator_type`: one of `scan`, `join`, `delim join`, `filter`, `aggregation`, `window`, `projection`, `udf`, `cte`, `other`. |
| `classify(sql, *, catalog, native_names, preferred, ...)` | `list[FunctionBackend]` | One row per function of `catalog` the statement names, each classified `python_only`, `python_preferred` or `native_or_builtin`, with what executes on the profiled connection. |
| `compare_profiles(before, after, ...)` (`fhir4ds.profile.compare`) | dict | Refusal or not-comparable first, then result equivalence, then cost differences. |

Captures must run one at a time on a connection; the caller serialises them.

## 3. Data classes and errors

`Profile` (schema major version 2; `from_dict` refuses another major version)
holds `stages`, `inputs`, `memory`, `operators`, `function_backends`,
`definitions` (one `DefinitionRow` per CQL definition with an attribution
status), `ctes` (one `CteRow` per CTE), `mapping_status`,
`unattributed_cpu_share`, `sql`, `results`, `limitations` and `error`.

| Error | Raised when |
|-------|-------------|
| `ProfileSchemaError` | A profile document is not a profile of the schema this package reads. |
| `UnsupportedProfileError` | The profile JSON is neither the DuckDB 1.5 nor the 2.0 shape. |

## 4. Command line

`fhir4ds profile run | compare | report`; see the
[profiler guide](/docs/user-guide/workflows/profile/).
