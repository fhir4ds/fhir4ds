# Reference workflow tutorials (RT-F, AMUX-339) — status and how to run them

Tutorials that follow one synthetic cohort through the reference workflow. **Phase 1** delivered
the structure, the data helper, the runner and the CI job; no notebook is finished yet, and
nothing here is public before the release that contains the demonstrated APIs.

| Notebook | Shows | Status | Waits on |
|---|---|---|---|
| `claims-to-fhir` | `fhir4ds claims` on the tutorial CSV fixture; what a preflight refuses | runnable draft | review only |
| `clinical-test-generation` | `fhir4ds testgen coverage` on the CMS125 official cases; asserts no measure result | runnable draft | the CMS130 case directory confirmed; FHIR4-182 on DuckDB 2.x |
| `reference-aco` | the whole workflow and CMS130 on the shared cohort | scaffold | RT-A (PR #136) merged and re-verified; PR #140 and #141 merged; CMS130 through the engine against its gold; the release |
| `terminology-enrichment` | `fhir4ds enrich` on the synthetic terminology fixture | scaffold | a compatible released medterm4ds and authorized terminology |
| `data-quality-workloads` | workload contract, assessment, findings | scaffold | RT-A: `rt_c` reads RT-A's bundles, its `gold.json` and RT-B's combined snapshot |

`_notebooks.json` is the runner's declaration (existing, runnable, scaffolds, known defects).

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

## Run them

```bash
# from the repository root
pip install nbclient jupyter_client ipykernel
python scripts/run_notebooks.py --list
python scripts/run_notebooks.py --timeout 300 --out /tmp/notebook-results
python scripts/run_notebooks.py --only claims-to-fhir
```

The runner executes each notebook in a fresh kernel whose working directory is a fresh temporary
directory, with `TZ=UTC`, the repository root first on `PYTHONPATH` and `FHIR4DS_REPO_ROOT` set, so
the notebook imports the checkout under test. It fails a notebook whose install cell changed the
DuckDB version, and one whose provenance is not inside the checkout. Exit codes: **0** every
declared notebook passed · **3** at least one is BLOCKED by a registered product defect · **1** a
failure, or a registry entry that outlived its fix.

Regenerate the five reference notebooks after changing the generator or the helper:

```bash
python scripts/build_reference_notebooks.py          # --check fails when a committed notebook differs
python -m pytest fhir4ds/tests/test_reference_notebooks_rt_f.py -q
```

## Measured runtime (2026-12-24, `scripts/capped.sh 100 6`, this machine)

| Notebook | Python 3.10 / DuckDB 1.5.6 | Python 3.11 / DuckDB 2.0.1 | Notes |
|---|---|---|---|
| fhirpath | 4.0 s | 3.3 s | existing notebook |
| cql | 4.3 s | 3.5 s | existing notebook |
| viewdef | 4.2 s | 3.3 s | existing notebook |
| dqm | 4.5 s | 3.6 s | existing notebook |
| omop-mapping | 53.3 s | 41.9 s | existing; downloads its cohort from Hugging Face UNPINNED, so it is executed, not reproducible data |
| claims-to-fhir | 3.2 s | 4.4 s | runnable draft |
| clinical-test-generation | 47.2 s | BLOCKED (FHIR4-182) | 12 seeds; blocked on DuckDB 2.x by the registered defect |

Every notebook is under the 5-minute target after dependencies. The CI runner figures go in this
table when the job has run (`notebook-results-<python>` artifacts hold `notebook_results.json`).
Each notebook installs `fhir4ds-v2[measures]==0.0.31`.

## Registered defect

`clinical-test-generation` fails on DuckDB 2.x with `fixture load failed: TransactionContext Error:
Current transaction is aborted` (FHIR4-182, the same defect RT-D registered). The runner reports it
BLOCKED with the card, the CI job says so in its step summary, and the entry carries a review date
(`review_by`) after which it covers nothing; once the notebook passes on that version the entry is a
PROBLEM until it is removed.
