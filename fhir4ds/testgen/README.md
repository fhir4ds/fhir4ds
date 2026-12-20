# fhir4ds.testgen — coverage-guided clinical test cases

`fhir4ds testgen` shows which decisions a CQL measure's test data actually
exercises, and proposes small, deterministic, reviewable fixture changes for the
decisions it does not. It targets measure authors, clinical logic developers and
QA teams working with MADiE-style or ecqm-content-qicore test cases.

Nothing here decides what the right answer *is*. The engine's result on a
generated fixture is recorded as **observed**; every candidate is marked
`needs_review`. Promoting an observed result to an expected one is a human act.

## How it works

1. **Decision points.** The CQL is parsed and every `exists`, comparison and
   boolean connective arm becomes a decision point with a stable id.
2. **Coverage from evidence.** Each seed patient is explained with the engine's
   full audit trail. Evidence leaves are matched to decision points on two
   honest bases: `evidence-leaf` (a scalar comparison's operands are visible)
   and `qualifying-row` (a retrieve matched a `where` clause, so some row passed
   every predicate — but the operands are not visible). A definition that was
   merely evaluated is reported as `evaluated_only`, not as exercised.
3. **Bounded generation.** For each unexercised decision, the applicable named
   mutations are applied to a *copy* of a seed fixture, the copy is evaluated,
   and the result is recorded with the exact edit that produced it.
4. **Replay.** `fhir4ds testgen replay` re-applies the recorded edits to the
   seeds and checks that the same results come out.

## Quick start

```bash
# Which decisions do the authored test cases exercise?
fhir4ds testgen coverage \
  --library input/cql/CMS125FHIRBreastCancerScreening.cql \
  --include-dir cql-closure/ \
  --data input/tests/measure/CMS125FHIRBreastCancerScreening \
  --valueset input/vocabulary/valueset \
  --parameters '{"Measurement Period": {"low":"2025-01-01T00:00:00.0","high":"2025-12-31T00:00:00.0","lowClosed":true,"highClosed":true}}' \
  --populations '{"Initial Population":"Initial Population","Denominator":"Denominator","Numerator":"Numerator"}' \
  --max-seeds 25 --out coverage.json

# Propose candidates for every gap (deterministic; re-running gives identical output)
fhir4ds testgen generate ... --period-start 2025-01-01 --period-end 2025-12-31 --out candidates/

# Re-apply the recorded edits and confirm the results
fhir4ds testgen replay ... --candidates candidates/candidates.json --out candidates/
```

`generate` writes `candidates.json` (seed, mutation, intended decision, exact
edits, observed and seed populations, `population_changes`), `coverage_before.json`,
`coverage_after.json`, `fixtures/<patient>.ndjson` and `tests.json`.

## The mutation catalogue

| Name | Change | Applicability |
|---|---|---|
| `observation_status_to_preliminary` / `observation_status_to_final` | flips `Observation.status` | a comparison on `status` |
| `shift_across_period_start` / `shift_across_period_end` | moves a date one day outside the measurement period | a temporal comparison with a known period |
| `remove_optional_value` | deletes an optional element (and its `_` extension sibling) | the element is present |
| `delete_qualifying_event` | removes a resource | only when nothing references it; otherwise **blocked** with the evidence |
| `add_qualifying_event` | clones an existing resource with a new id, landed inside the period | the seed has one to clone |
| `change_coding` | swaps a coding for a same-system alternative from a supplied pool | a pool is supplied; codes are never invented |
| `add_exclusion_condition` | adds a caller-supplied Condition template | a template is supplied |

## Measured on the tracked QI-Core 2025 corpus

Eight authored patients per measure, `--max-total 30`, 2025 measurement period:

| | Decision points | Exercised by the seeds | Gaps | Candidates | Useful (population changed) | New decisions exercised |
|---|---|---|---|---|---|---|
| CMS125 | 129 | 19 (14.7%) | 91 | 3 | 1 | 1 |
| CMS50 | 119 | 35 (29.4%) | 49 | 9 | 0 | 0 |

The useful CMS125 candidate adds one qualifying `Encounter` to a patient who had
none; the Initial Population and Denominator both turn from `False` to `True`.
All recorded candidates replay exactly.

Cost: about 1.5 s per new patient (the engine retranslates the audited SQL per
patient) plus one connection setup per run.

## Honest limits (v0)

- **No expectation is ever labelled.** `tests.json` is empty until a reviewer
  approves something; there is no "approve" verb yet.
- **Validity is by construction, not by schema validation.** The engine's
  `validate_resource` is a shallow structural check; full FHIR-schema or IG
  validation of generated fixtures is not available here.
- **Coverage is bounded.** Temporal comparisons and where-clause predicates
  often emit no leaf of their own, so some exercised decisions can only be
  classified as `exercised` with unknown operands, and some stay
  `evaluated_only`. The report header shows the evidence match rate.
- **Only `context Patient` libraries.** Only measures whose data model the
  engine already loads. Search is bounded (`--max-seeds`, `--max-per-gap`,
  `--max-total`), so "no candidate found" means none within the bound.
- No Cleanroom UI, no workload-contract integration (AMUX-308), no minimal
  reproducer, no constraint solving.
