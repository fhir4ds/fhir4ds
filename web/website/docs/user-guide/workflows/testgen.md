---
id: testgen
title: Clinical Test Generation
sidebar_label: Test generation
description: "Report which decisions of a CQL measure the authored test cases exercise, propose deterministic fixture edits for the gaps, and replay them."
---

# Clinical Test Generation

`fhir4ds testgen` reports which decisions of a CQL measure the authored test
cases exercise, proposes small deterministic fixture edits for the unexercised
ones, and replays the recorded edits. Nothing here labels an expected outcome:
the engine's result on a generated fixture is recorded as **observed**, every
candidate is `needs_review`, and nothing is written to `tests.json` without a
person.

## 1. Coverage

```bash
fhir4ds testgen coverage --library cql/CMS125FHIRBreastCancerScreening.cql \
        --include-dir cql-closure/ --data tests/CMS125FHIRBreastCancerScreening \
        --valuesets vocabulary/valueset \
        --parameters '{"Measurement Period": {"low":"2025-01-01T00:00:00.0","high":"2025-12-31T00:00:00.0","lowClosed":true,"highClosed":true}}' \
        --populations '{"ipp": "Initial Population"}' --max-seeds 25 --out coverage.json
```

Every `exists`, comparison and boolean connective arm becomes a decision point
with a stable id. Each seed patient is explained with the engine's full audit
trail and the evidence is matched within the authored library and definition.
Ambiguous nested outcomes stay unknown; a definition that was merely evaluated
is reported as `evaluated_only`.

## 2. Generate

```bash
fhir4ds testgen generate --library ... --include-dir ... --data ... --valueset ... \
        --period-start 2025-01-01 --period-end 2025-12-31 --out candidates/ \
        [--seed N] [--max-per-gap 3] [--max-total 200] [--exclusion-template Condition.json]
```

For each unexercised decision the applicable named mutations are applied to a
**copy** of a seed fixture, the copy is evaluated, and the result is recorded
with the exact edit that produced it. The run is deterministic: the same seed
and inputs give identical output. `candidates/` holds `candidates.json`,
`coverage_before.json`, `coverage_after.json`, `fixtures/<patient>.ndjson` and
an empty `tests.json`.

The mutations: `observation_status_to_preliminary` / `_to_final`,
`shift_across_period_start` / `_end`, `remove_optional_value`,
`delete_qualifying_event` (only when nothing references the resource),
`add_qualifying_event`, `change_coding` (from a supplied pool; codes are never
invented), `add_exclusion_condition` (from a supplied template).

## 3. Replay

```bash
fhir4ds testgen replay --library ... --include-dir ... --data ... --valueset ... \
        --candidates candidates/candidates.json --out candidates/
```

Re-applies the recorded edits to the seeds, verifies the original fixture and
the edit preconditions, and checks the observed population values and the
intended decision coverage. Missing seeds or failed evaluations exit non-zero.

## Limits

Coverage is bounded by evidence attribution: temporal comparisons and
where-clause predicates often emit no leaf of their own. Only `context Patient`
libraries are supported. The search is bounded (`--max-seeds`, `--max-per-gap`,
`--max-total`), so "no candidate found" means none within the bound. Added
resources are checked for required base fields and local references, not
against an IG profile.

## Python API and tutorial

[`fhir4ds.testgen`](/docs/api-reference/testgen/). The
[clinical test generation](https://github.com/fhir4ds/fhir4ds/blob/main/docs/notebooks/reference/clinical-test-generation.ipynb)
tutorial runs the three steps on an official measure library.
