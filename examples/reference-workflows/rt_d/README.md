# RT-D — clinical authoring, verification and performance (AMUX-337)

Reference workflow that calls **public CLI commands and public Python APIs only** and turns their
output into the evidence the AMUX-333 campaign asks for. It changes nothing under `fhir4ds/`.

Run everything from this directory (`examples/reference-workflows`). Heavy commands run under
`scripts/capped.sh <mem_gb> <cpus>`, one at a time, from the repository root.

| Stage | What it does | Command |
|---|---|---|
| `dqm` | CMS125 and CMS50 through the conformance CLI; expected flags derived from the MeasureReport files (not from the engine); digests compared with the release gate record | `python -m rt_d.dqm_stage --repo-root ../.. --out OUT/dqm` |
| `assessment` | which measures a cohort exercises: `workload extract` / `assess` / `baseline` per measure, with every unavailable reason kept | `python -m rt_d.assessment --repo-root ../.. --snapshot SNAP --out OUT/assessment [--all]` |
| `testgen` | `testgen coverage` / `generate` / `replay` on the official seeds; asserts no candidate is ever labelled; gold registry | `python -m rt_d.testgen_stage --repo-root ../.. --out OUT/testgen` |
| `profile` | `fhir4ds profile run` / `compare` / `report`, one refused comparison, translate-only planning | `python -m rt_d.profile_stage --repo-root TREE_WITH_PR_124 --out OUT/profile` |
| benchmark | staged timings on a linked cohort, cold/warm, median and range, environment | `python -m rt_d.benchmark --repo-root ../.. --dataset-root COHORT --repeats 5 --out OUT/bench --cap "100 6"` |

Smoke (what CI runs): `python -m rt_d.run --repo-root ../.. --out OUT`
(add `--stages dqm,testgen,assessment,profile --snapshot SNAP --profile-tree TREE` for every stage).

Exit codes of every stage and of `rt_d.run`: **0** all good · **3** BLOCKED (a tool that is not on
this tree, or a registered defect in `known_defects.json`) · **1** PROBLEM.

## What it does not claim

- **Zero populations are about the input - and, for now, about the path.** On the 42-patient
  linked Synthea cohort both measures have a zero denominator. The assessment says why in counts
  (resource types with no matching records, requirements that are `unavailable` and their
  reasons). None of it is care performance. In addition, the population flags come from
  `workload baseline`, which on this tree answers false for an official case the conformance
  runner passes, although the value sets are supplied (FHIR4-181): **treat every population
  count from the assessment stage as a lower bound until that card is resolved.** The
  requirement counts do not depend on it.
- **Expected values are never the engine's.** `rt_d/expected.py` reads the official
  `MeasureReport-*.json` files with its own name table. The conformance CSV's `match` column is
  ignored: on this tree it is true for every row (FHIR4-173).
- **Testgen output is observed, not expected.** Every candidate must be `needs_review` or
  `blocked` with `proposed_expected` null, and `tests.json` must be empty; a violation fails the
  stage. `gold_cases.json` holds hand-authored cases; a case asserts nothing until an independent
  reviewer signs it (`signoff`), and a signed case that disagrees is reported with its bug-fix
  card, never fixed by editing the expectation. `--observe-gold` runs every case and reports
  observed against authored without asserting anything. **The four cases in the registry are
  unsigned and, because of FHIR4-181, their observed values are all false; they wait for the
  card and for the reviewer.**
- **Audit-mode agreement on signed gold cases is not measured here**: the public evaluation path
  this stage uses for one case (`workload baseline`) has no audit flag. It is measured on the cohort
  by the benchmark (`fhir4ds dqm run --audit-mode full` versus none), not on gold cases.
- **Profiler evidence** requires PR #124. Without it the stage is BLOCKED (exit 3). The evidence
  delivered with this card was produced against `.worktrees/amux-312` and is in the card's loop
  directory; the profile summary records the tree commit.
- **No cross-check against `benchmarks/scaling`**: that harness needs `/mnt/d/scaling-data`, which
  this machine does not have, and it has no entry for CMS136/CMS156.
- **The conformance CLI and its `results/`, `stats/`, `content_digests.json` files are the
  conformance harness's own, not a public contract.** A tripwire test pins the fields this code
  reads.

## Known product defects found while building this (cards, not workarounds)

FHIR4-173 (conformance CSV `match` is vacuous), FHIR4-174 (`testgen coverage` ignores the period
flags), FHIR4-179 (`testgen generate` crashes intermittently on CMS125 seeds), FHIR4-180
(`fhir4ds dqm run` calls a value set present twice with the same version ambiguous), FHIR4-181
(`workload baseline` / `assess` answer false for an official passing case with the value sets
supplied).

## Files

`common.py` subprocess/file helpers · `expected.py` independent expected flags · `cohort.py` the
snapshot through the public loader · `dqm_stage.py` · `assessment.py` · `testgen_stage.py` ·
`profile_stage.py` · `benchmark.py` · `run.py` · `known_defects.json` · `gold_cases.json` ·
`tests/test_rt_d_stages.py` (unit tests with planted faults; `integration` tests run the real CLIs).
