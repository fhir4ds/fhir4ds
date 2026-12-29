---
id: testgen-api
title: testgen
sidebar_label: testgen
description: "API reference for fhir4ds.testgen: decision coverage of a CQL measure by seed fixtures, deterministic candidate edits, and replay."
---

# `fhir4ds.testgen`

`fhir4ds.testgen` reports which decisions of a CQL measure the authored test
cases exercise, proposes small deterministic fixture edits for the
unexercised ones, and replays the recorded edits. Nothing here labels an
expected outcome: the engine's result on a generated fixture is recorded as
**observed**, every candidate is `needs_review`, and nothing is written to
`tests.json` without a person.

## 1. At a Glance

```python
from fhir4ds.testgen import (
    extract_decision_points,          # one CQL source -> DecisionPointSet
    extract_from_measure_workspace,   # main library + its includes
    observe_patient,                  # explain_patient result -> CoverageObservation
    compute,                          # observations -> CoverageReport
    generate_candidates,              # gaps + fixtures -> GenerateResult
    apply_mutation, apply_edits,      # the named edits and their replay
    GenerateOptions,
)
```

## 2. Functions

| Function | Returns | Purpose |
|----------|---------|---------|
| `extract_decision_points(library_source, *, library_name='Main', populations=None)` | `DecisionPointSet` | Every `exists`, comparison and boolean connective arm becomes a `DecisionPoint` with a stable id. |
| `extract_from_measure_workspace(main_source, include_sources=None, *, main_name='Main', populations=None)` | `DecisionPointSet` | The same over the main library plus its includes (ids namespaced). |
| `observe_patient(patient_id, points, definitions)` | `CoverageObservation` | Match one `explain_patient` result (`.definitions`) to the decision points. |
| `compute(points, observations)` | `CoverageReport` | Aggregate the per-patient observations into one coverage report. |
| `generate_candidates(points, fixtures, main, includes, *, populations, valuesets=None, options=None)` | `GenerateResult` | Bounded candidates for every coverage gap: each is a copy of a seed fixture with one named mutation applied. |
| `apply_mutation(name, fixture, ctx)` | `MutationResult \| None` | Apply one named mutation in place; `None` when it does not apply, a `blocked_reason` when a precondition fails. An unknown name raises `ValueError` naming the catalogue. |
| `apply_edits(fixture, edits)` | `None` | Replay recorded edits onto a fixture. |

`GenerateOptions(seed=20261219, max_per_gap=3, max_total=200,
max_seed_patients_per_gap=5, period_start=None, period_end=None,
parameters=None, code_pool=(), exclusion_template=None, max_attempts=2000)`
bounds the search: "no candidate found" means none within the bound.

`MUTATION_NAMES` is the catalogue: `observation_status_to_preliminary`,
`observation_status_to_final`, `shift_across_period_start`,
`shift_across_period_end`, `remove_optional_value`,
`delete_qualifying_event`, `add_qualifying_event`, `change_coding`,
`add_exclusion_condition`. Codes are never invented: `change_coding` needs a
supplied `code_pool`, `add_exclusion_condition` a supplied template.

## 3. Data classes

`DecisionPointSet` (`schema=1`, `points`, `definition_types`,
`main_library`); `DecisionPoint`; `Edit(resource_id, pointer, before, after)`;
`Candidate` (`id`, `seed_patient_id`, `patient_id`, `mutation`,
`intended_decision_ids`, `edits`, `observed`, `seed_observed`,
`intended_exercised`, `status='needs_review'`); `CoverageReport` (`points`,
`observations`, `per_point`); `GenerateResult` (`candidates`, `fixtures`,
`coverage_before`, `coverage_after`, `stats`, `errors`).

## 4. Limits

Coverage depends on evidence attribution: some exercised decisions can only be
classified `exercised` with unknown operands, some stay `evaluated_only`. Only
`context Patient` libraries. Added resources are checked for required base
fields and local references, not against an IG profile.

## 5. Command line

`fhir4ds testgen coverage | generate | replay`; see the
[test-generation guide](/docs/user-guide/workflows/testgen/).
