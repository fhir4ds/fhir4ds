# `examples/reference-workflows/rt_d` — RT-D clinical authoring, verification and performance

Reference workflow of card AMUX-337 (epic AMUX-333, developer tooling reference workflows). It
calls public CLI commands and public Python APIs only and changes nothing under `fhir4ds/`. The
working rules and the list of what it does not claim are in `examples/reference-workflows/rt_d/README.md`.

## Modules

| Module | Responsibility | Depends on |
|---|---|---|
| `common.py` | subprocess runner with real exit codes (`<sys.executable> -m fhir4ds...`), JSON files, digests | - |
| `expected.py` | expected population flags from official `MeasureReport-*.json`, with its own name table | - |
| `cohort.py` | a DuckDB snapshot of a cohort through the public loader; cohort identity (file digests) | `common`, `fhir4ds.create_connection`, `fhir4ds.FHIRDataLoader` |
| `dqm_stage.py` | official cases through the conformance CLI; expected vs actual; digests against the release gate record | `common`, `expected` |
| `assessment.py` | `workload extract` / `assess` / `baseline` per measure on a snapshot; the representative-measure rule | `dqm_stage.measure_dir`, `benchmark.own_valueset_bundle` |
| `testgen_stage.py` | `testgen coverage` / `generate` / `replay`; the never-label invariant; gold registry and its sign-off gate | `assessment`, `cohort` |
| `profile_stage.py` | `fhir4ds profile run` / `compare` / `report`; one refused comparison; before/after against the plain run | `common` |
| `benchmark.py` | staged timings on a cohort in fresh processes; median and range; environment record | `cohort`, `assessment.library_path` |
| `run.py` | the stages in order, one manifest, exit 0 / 3 (BLOCKED) / 1 (PROBLEM) | all stages, as subprocesses |

Pure functions (no I/O): `expected.flags_from_measure_report`, `expected.patient_id_of_case`,
`dqm_stage.compare_populations`, `testgen_stage.check_candidates`, `check_tests_document`,
`gold_states`, `registered_defect`, `assessment.summarise_assessment`, `summarise_flags`,
`qualifies`, `benchmark.summarise`, `table`, `audit_agrees`, `scope_problems`, `population_flags` (reads one CSV),
`profile_stage.check_runs`, `check_comparison`, `engines_differ`, `check_refusal`, `refused_fields`, `stage_ms`,
`stage_problems`, `run.classify`, `testgen_stage.check_replay`, `replay_accounting`, `coverage_problems`,
`testgen_stage.applies`, `expired`, `signed_by_another_reviewer`, `gold_disagreements`,
`assessment._failure`.

## Invariants

1. **Expected values are independent of the engine.** They come from the MeasureReport files
   (`expected.py`), never from a results file; the conformance CSV's `match` column is not read.
2. **Nothing observed is asserted as expected.** A testgen candidate that carries an expectation
   or a status other than `needs_review` / `blocked` fails the stage; `tests.json` must be empty.
3. **A gold case asserts nothing before an independent sign-off.** `gold_cases.json` is the
   registry; a signed case that disagrees is a PROBLEM naming its card.
4. **Nothing is silently skipped.** A missing tool or a registered defect is BLOCKED (exit 3); a
   registered defect that no longer reproduces is a PROBLEM.
5. **Unavailable is not zero.** Requirement status and reasons are counted as the workload tool
   reports them; the report says what a zero population means and which card affects it.
6. **An unreadable or non-zero command is a failure.** Every stage checks the process exit code
   and refuses to continue on a report it cannot read.
7. **Rows with different input hashes are different experiments.** The benchmark never compares
   across them; the profile comparison is refused by the profiler when inputs differ.
8. **A gate passes only on the check's own evidence.** Equal counts are not equal patient sets;
   every expected population, false included, is verified and an unavailable cell is never false
   (`compare_populations`). A duplicate patient, a second result file or a missing column is a
   problem, not a merge. An exit code is not a comparison: the engines comparison is read from the
   `compare.json` of that invocation, the mismatched one from the product's `REFUSED,
   input_identity.*` line. A replay passes on an explicit verdict and an exact candidate
   inventory, not on `mismatches == 0`. See the README section "What the gates verify".

## Inputs that are not a public contract

The conformance CLI (`fhir4ds.dqm.tests.conformance.cli`) and its `results/`, `stats/`,
`content_digests.json` and `all_measures_summary.json` files belong to the conformance harness.
This workflow reads them because they are the normal DQM entry point for official fixtures; the
integration tests pin the fields it reads. The release gate record `conformance/reports/dqm_report.json`
is read the same way, on the assumption that the CLI's `--cell-digests` and the gate record compute
the same digest (both are produced by `content_digest.py`); a gate record without the measure is a
PROBLEM, not a pass. The official fixture layout (`input/cql`,
`input/tests/measure`, `input/resources/measure`, `input/vocabulary/valueset/external`,
`bundles/measure/<library>/<library>-files/valuesets-<library>-bundle.json`) is pinned the same way.

## Known product defects found while building it

FHIR4-173, FHIR4-174, FHIR4-179, FHIR4-180, FHIR4-181, FHIR4-182 (see the README). None is worked
around in the product. One accommodation is made in the harness and recorded on every run: a gold
case's clinical resources are assigned to the case's Patient (`assign_to_case_patient`), as the
conformance harness does, because the official seed's subject references name another id. `known_defects.json` holds no entry (FHIR4-182, which blocked the testgen step
on DuckDB 2.x, was fixed on 2026-12-26); an entry names the testgen step it covers and covers only a failed process of
that step, carries a `review_by` date, and fails the stage once the defect no longer reproduces.

## Tests

`examples/reference-workflows/rt_d/tests/test_rt_d_stages.py`: unit tests with planted faults and
`integration` tests that run the real CLIs on the official fixtures;
`tests/test_external_review_pr133.py` holds the planted faults of the PR #133 external review. CI job
`reference-workflows-rtd` runs both on Python 3.10 / DuckDB 1.5.6 and Python 3.11 / DuckDB 2.0.1.
