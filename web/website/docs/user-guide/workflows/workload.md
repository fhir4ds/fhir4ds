---
id: workload
title: Workload Contract
sidebar_label: Workload contract
description: "Derive what a CQL workload requires from its data with fhir4ds workload, answer it on a snapshot, and replay proposed corrections."
---

# Workload Contract

A measure can only be trusted if the data it reads is there. `fhir4ds
workload` turns a CQL library into a versioned **workload contract** — the
list of things the workload needs: resource types, profiles, value sets,
codes, element paths and the comparisons made on them — and then answers that
contract on a snapshot table. The contract is pure data: no SQL and no
patients.

The rule for an absent required field is fixed (ADR 0017): it is **observed**
per record, its proposed value is a **candidate**, and only a replay that moves
the population flags **confirms** it. The three are never summed.

## 1. Extract the contract

```bash
fhir4ds workload extract measures/CMS124.cql --id cms124 --version 0.0.1 \
        --population "Initial Population=Initial Population" \
        --include-dir cql/ --output contract.json --listing requirements.md
```

`extract` reads only the CQL text and its includes. `--listing` also renders
the contract for a measure author (Markdown or HTML; generated, never
hand-edited). An include that cannot be found raises `LibraryNotFound`.

## 2. Assess it on a snapshot

```bash
fhir4ds workload assess --contract contract.json --db snapshot.duckdb \
        --valuesets valuesets/ --output assessment.json
```

The snapshot is opened read-only and must hold a table (`resources` by
default) with `id, resourceType, resource, patient_id` (or `patient_ref`).
Each requirement gets one assessment row; a requirement the data cannot answer
says why (`unavailable_inputs`). JSON is published atomically. The
assessment is taken by the quality report as `--workload assessment.json`,
which adds a `workloads` projection to each finding and a `workload_coverage`
table.

## 3. Baseline, candidates, replay

```bash
fhir4ds workload baseline measures/CMS124.cql --db snapshot.duckdb --workload-id cms124 \
        --population "Initial Population=Initial Population" --include-dir cql/ \
        --valuesets valuesets/ --output baseline.json
fhir4ds workload candidates --contract contract.json --db snapshot.duckdb \
        --valuesets valuesets/ --baseline baseline.json --output candidates.json
fhir4ds workload replay measures/CMS124.cql --db snapshot.duckdb --workload-id cms124 \
        --population "Initial Population=Initial Population" --include-dir cql/ \
        --valuesets valuesets/ --findings findings.json --candidates candidates.json \
        --output impacts.json
```

- `baseline` records each patient's population flags on the original snapshot.
  It exits `2` when the CQL names a value set neither in the snapshot nor in
  `--valuesets`: the baseline would not be ground truth. `--allow-unloaded-valuesets`
  accepts that.
- `candidates` observes where a requirement's element is absent and proposes
  one value per record, derived only from the requirement's expected value and
  validated against the field's FHIR type. It never contains a confirmation.
- `replay` runs the baseline, then applies each edit or candidate on an
  in-memory copy and writes `impacts.json` (`{finding_id: {state, before,
  after}}`). A candidate is `confirmed` only when the flags moved as predicted.

## Identity

Every artifact carries what it was computed from: the workload id and
version, the contract hash, the snapshot's sha256 and the loaded value-set
URLs. `assess --baseline` refuses a baseline of another workload, contract,
snapshot or terminology (exit `2`, the field named), and `replay` refuses a
findings file that names another version or an unknown requirement.

## Exit codes

| Code | Meaning |
|------|---------|
| `0` | Success. |
| `1` | The assessment ran with unavailable inputs (the file is still written), or the replay left a finding `undetermined`. |
| `2` | Invalid command-line input, or a file that cannot be read. |

## Python API and tutorial

The same steps are `extract_workload`, `assess_workload`, `build_candidates`,
`run_baseline` and `run_replay` in [`fhir4ds.workload`](/docs/api-reference/workload/).
A walked example with an assertion per section is the
[data quality against a workload](https://github.com/fhir4ds/fhir4ds/blob/main/docs/notebooks/reference/data-quality-workloads.ipynb)
tutorial.
