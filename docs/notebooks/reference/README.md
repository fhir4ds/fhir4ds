# Reference workflow tutorials (RT-F, AMUX-339) — status and how to run them

Tutorials that follow one synthetic cohort through the reference workflow. **Phase 1** delivered
the structure, the data helper, the runner and the CI job; **phase 2** fills the notebooks as their
workstreams merge. All five run end to end with assertions. Nothing here is
public before the release that contains the demonstrated APIs.

| Notebook | Shows | Status | Waits on |
|---|---|---|---|
| `claims-to-fhir` | `fhir4ds claims` on the tutorial CSV fixture; what a preflight refuses | runnable | needs a CLONE: it uses the reference workflow's own `rt_b.synthea` module and reads the mapping, SQL and expected values from `examples/reference-workflows/`, none of which is in the package |
| `clinical-test-generation` | `fhir4ds testgen coverage` on the CMS130 official cases (the tutorial measure), with the three include and three value-set directories its suite needs; asserts no measure result | runnable | FHIR4-182 on DuckDB 2.x; the submodules `tests/data/dqm-content-cms-2025` and `tests/data/ecqm-content-qicore-2025` |
| `reference-aco` | the reference runner on the tutorial tier: ingest, identity, quality, measures; the CMS130 result against the gold | runnable | the CMS130 comparison on both stacks is reported (2026-12-25); needs a CLONE and the two eCQM submodules; the release |
| `terminology-enrichment` | `apply_enrichment` on the synthetic terminology fixture: what is added, what is kept for review, atomicity; then the real `fhir4ds enrich run` on the package's synthetic terminology database, checked against the command's contract (the outcomes it reports are printed, not asserted: the fixture's table was measured on that hand-written database) | runnable | needs a CLONE; the real command needs medterm4ds 0.0.18+, which is not released, so the notebook checks for it and runs that section only where it is importable (otherwise it prints the install line and stops the section without failing) |
| `data-quality-workloads` | the workload contract, assessment against the gold, findings with their relevance, replay, on the tutorial tier | runnable | needs a CLONE and the two eCQM submodules |

`_notebooks.json` is the runner's declaration (existing, runnable, known defects).

## Every notebook has

a status banner; purpose, expected runtime, data origin and citation, the install line with the
exact released version, and the expected result up front; a bootstrap cell that holds the text of
`tutorial_data.py` (inlined by `scripts/build_reference_notebooks.py`, never downloaded as code);
one meaningful assertion per section, against a value stated independently of the engine; a
provenance cell; and a "what this does not show" section.

## The data helper

`tutorial_data(name)` returns a dataset's directory and `fixture(name, *parts)` one file. Lookup:
`FHIR4DS_TUTORIAL_DATA_DIR` (a directory that CONTAINS the datasets), else the checkout the helper
belongs to, else a download pinned to one commit and verified by sha256 (`_checksums.json`).

The pin covers the dataset's own files: each must be present and match its sha256, and `fixture()`
serves only those. The reference workflow adds files beside a dataset (its `variants/` trees); they
are not pinned, and their presence is not an error. A notebook reads one explicitly with
`variant(name, *parts)`, which returns the path and the sha256 of what was read; `unpinned_files(name)`
lists them.

## Run them

```bash
# from the repository root
pip install nbclient jupyter_client ipykernel
python scripts/run_notebooks.py --list
python scripts/run_notebooks.py --timeout 600 --out /tmp/notebook-results
python scripts/run_notebooks.py --only claims-to-fhir
```

The runner executes each notebook in a fresh kernel whose working directory is a fresh temporary
directory, with `TZ=UTC`, the repository root first on `PYTHONPATH` and `FHIR4DS_REPO_ROOT` set, so
the notebook imports the checkout under test. The install cell is gated: the kernel must have
`pip` (create the environment with one), and the `fhir4ds` version in the provenance must equal the
pin the notebooks install. A notebook also fails when its install cell changed the DuckDB version,
or when its provenance is not inside the checkout. Exit codes: **0** every declared notebook passed ·
**3** at least one is BLOCKED by a registered product defect and none failed · **1** a failure, or a
registry entry that outlived its fix.

**Exit 3 is a green CI job that does not mean "every notebook passed".** The job's step passes, and
it leaves a warning annotation and the counts in the step summary (`expected 7, executed 7, passed
6, blocked 1`). Read the counts.

Regenerate the five reference notebooks after changing the generator or the helper:

```bash
python scripts/build_reference_notebooks.py          # --check fails when a committed notebook differs
python -m pytest fhir4ds/tests/test_reference_notebooks_rt_f.py -q
```

## Measured runtime (2026-12-24, `scripts/capped.sh 100 6`, this machine)

| Notebook | 3.10 / 1.5.6 local | 3.11 / 2.0.1 local | 3.10 / 1.5.6 CI runner | 3.11 / 2.0.1 CI runner | Notes |
|---|---|---|---|---|---|
| fhirpath | 4.7 s | 3.6 s | 6.2 s | 3.3 s | existing notebook |
| cql | 4.6 s | 3.4 s | 6.4 s | 3.2 s | existing notebook |
| viewdef | 4.7 s | 3.3 s | 6.2 s | 3.0 s | existing notebook |
| dqm | 4.7 s | 3.4 s | 6.5 s | 3.3 s | existing notebook |
| omop-mapping | 50.5 s | 37.6 s | 67.3 s | 24.1 s | existing; downloads its cohort from Hugging Face UNPINNED, so it is executed, not reproducible data |
| claims-to-fhir | 4.6 s | 2.8 s | 3.9 s | 2.3 s | runnable |
| clinical-test-generation | 48.1 s (CMS130) | 48.2 s (CMS130; 2026-12-26, after FHIR4-182 was fixed) | 160.7 s (CMS125, before the change to CMS130) | not yet measured | 12 seeds |
| terminology-enrichment | 3.6 s | 2.7 s | not yet measured | not yet measured | measured 2026-12-27 on WSL2 with medterm4ds 0.0.18 from a local wheel, so the real-command section ran; an earlier run without medterm4ds (Python 3.11 / DuckDB 2.0.1, a venv that has only the install cell's packages, before that section wrote to a fresh temporary directory) passed in 8.1 s with that section printing NOT RUN |
| data-quality-workloads | 101.3 s | 88.1 s | runnable |
| reference-aco | 37.6 s | 32.5 s | not yet measured | not yet measured | four stages of the reference runner on the tutorial tier; measured 2026-12-25 in the phase-2 full run after the measure assertion was switched on |
| runner exit (phase 2) | 0 (10 of 10) | 0 (10 of 10; 2026-12-26, after FHIR4-182 was fixed) | not yet measured | not yet measured | local, 2026-12-25; the CI columns are the phase-1 run |

Local: this machine under `scripts/capped.sh 100 6` (phase-1 rows 2026-12-24, phase-2 rows 2026-12-25). CI runner: GitHub `ubuntu-latest`
(4 vCPU), job `reference-notebooks` at commit b9033c94a62, 2026-12-25. Every notebook is under the
5-minute target after dependencies; the slowest is `clinical-test-generation` on the CI runner: 161 s on
one run and past 300 s on another (a slow runner is about twice a typical one), so the bound in CI is
600 s.

## Registered defects

None. `clinical-test-generation` was BLOCKED on DuckDB 2.x by FHIR4-182 (`fixture load failed:
TransactionContext Error: Current transaction is aborted`) until 2026-12-26: the native ValueSet cache
refresh dropped the extension's own functions as if they were macros, which DuckDB 2.x answers by
aborting the transaction. `known_defects` in `_notebooks.json` is empty; the registration mechanism
(BLOCKED with the card, a `review_by` date, a PROBLEM once the notebook passes) stays in place.

## Not public

Nothing here is linked from the website until the release that contains the demonstrated APIs.
The website has one neutral sentence about tutorials being written.
