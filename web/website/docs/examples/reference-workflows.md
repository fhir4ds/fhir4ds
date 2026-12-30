---
id: reference-workflows
title: Claims-to-Measure Walkthrough
description: Five tutorials that follow one synthetic cohort from tabular claims to a scored quality measure, with every expected value taken from data that was derived independently of the engine. Run them in Google Colab or locally.
---

# Claims-to-Measure Walkthrough

Five notebooks follow one small synthetic cohort from tabular claims to a scored
quality measure. Each runs end to end and checks its result: every expected
value a result is compared with was derived from the source files, authored
with a fixture, or derived from a fixture by a documented rule, never read back
from the engine.

The reference workflow they exercise is repository content, not part of the
package, so the notebooks need a checkout of the repository next to the
installed package. In Google Colab the second cell makes one for you.

## Run in Google Colab

| # | Tutorial | What it shows | Runtime | Open in Colab |
|---|---|---|---|---|
| 1 | Claims to FHIR | 23 claims rows become 23 ExplanationOfBenefit resources; what a preflight refuses | about a minute | [![Open In Colab](https://img.shields.io/badge/Open%20In%20Colab-F9AB00?logo=googlecolab&logoColor=white)](https://colab.research.google.com/github/fhir4ds/fhir4ds/blob/main/docs/notebooks/reference/claims-to-fhir.ipynb) |
| 2 | Terminology enrichment | what enrichment promises and how each promise is kept, then the real `fhir4ds enrich run` on a synthetic terminology database | seconds | [![Open In Colab](https://img.shields.io/badge/Open%20In%20Colab-F9AB00?logo=googlecolab&logoColor=white)](https://colab.research.google.com/github/fhir4ds/fhir4ds/blob/main/docs/notebooks/reference/terminology-enrichment.ipynb) |
| 3 | Data quality against a workload | what two measures require of the data, an assessment against that, findings, and a replayed correction | about two and a half minutes | [![Open In Colab](https://img.shields.io/badge/Open%20In%20Colab-F9AB00?logo=googlecolab&logoColor=white)](https://colab.research.google.com/github/fhir4ds/fhir4ds/blob/main/docs/notebooks/reference/data-quality-workloads.ipynb) |
| 4 | Clinical test generation | which decisions of an official measure library its official test cases reach | about a minute | [![Open In Colab](https://img.shields.io/badge/Open%20In%20Colab-F9AB00?logo=googlecolab&logoColor=white)](https://colab.research.google.com/github/fhir4ds/fhir4ds/blob/main/docs/notebooks/reference/clinical-test-generation.ipynb) |
| 5 | The reference ACO | the whole workflow on the cohort: ingest, linkage, quality, the measure | about forty seconds | [![Open In Colab](https://img.shields.io/badge/Open%20In%20Colab-F9AB00?logo=googlecolab&logoColor=white)](https://colab.research.google.com/github/fhir4ds/fhir4ds/blob/main/docs/notebooks/reference/reference-aco.ipynb) |

Each notebook installs `fhir4ds-v2` at the released version in its first cell.
The next cell runs only in Colab: it clones the repository into the notebook
(under a minute) and continues inside it. Tutorials 3, 4 and 5 also fetch the
two official eCQM content submodules they read, about 4 GB together, so allow
several minutes for that cell the first time. Tutorial 2's last section
installs the terminology extra (medterm4ds 0.0.18); where that stack cannot be
installed the notebook says what is missing and stops that section without
failing.

Colab runs Python 3.11 or newer, where `pip install fhir4ds-v2` resolves to
DuckDB 2.0.1, a supported version. Each runtime above is what the notebook took
on one machine after the install cell, measured on both supported stacks.

## Run locally

* **Python 3.10 with DuckDB 1.5.x**, or **Python 3.11 or newer with DuckDB
  2.0.1** (the default there), or the `duckdb1` extra to stay on DuckDB 1.5.x.
  FHIR4DS supports exactly DuckDB 1.5.6 and 2.0.1; any other release fails at
  `fhir4ds.register()` with an explicit error. See
  [Installation](/docs/getting-started/installation/).
* **A clone with the submodules the tutorials read.** The measure libraries,
  value sets and official test cases are git submodules.
* **Jupyter.** Start it from inside the clone: the notebooks locate the
  checkout from their working directory.

```bash
git clone https://github.com/fhir4ds/fhir4ds.git
cd fhir4ds
git submodule update --init tests/data/ecqm-content-qicore-2025 tests/data/dqm-content-cms-2025
python -m venv .venv
source .venv/bin/activate
pip install "fhir4ds-v2[measures]==0.0.32" jupyterlab
jupyter lab docs/notebooks/reference/
```

To install everything up front, including the terminology extra that the
enrichment tutorial's install cell adds:

```bash
pip install "fhir4ds-v2[measures,terminology]==0.0.32" jupyterlab
```

On Python 3.11 or newer, to stay on the DuckDB 1.5.x line:

```bash
pip install "fhir4ds-v2[measures,duckdb1]==0.0.32" jupyterlab
```

Every expected value in these notebooks comes from the repository: a manifest,
a committed file of expected results derived from the source files by separate
code, expectations authored with the workflow's fixtures, or rows derived from
a fixture by a documented rule. The clinical test generation tutorial compares
no result with an expected file: it checks that its run over the official cases
completes without an error, and asserts no measure result.

### 1. Claims to FHIR

`fhir4ds claims` turns the cohort's tabular claims into FHIR ExplanationOfBenefit
resources. The expected counts come from the source CSV, counted by separate
code. A delivery with a blank claim identifier is refused before anything is
converted.

### 2. Terminology enrichment

The public `apply_enrichment` keeps a promise for each answer a terminology
service gives: a source coding is never modified, a derived coding is added only
for an answer that says it is automatic, everything else is left for a person to
review. A second run adds nothing, and one malformed answer leaves every resource
unchanged. The first four sections use an invented fixture and need no service.

The last section runs the real command, `fhir4ds enrich run`, against a
synthetic terminology database that the package's own test fixture builds from
hand-written rows. Its install cell is the one that adds the terminology extra
(`fhir4ds-v2[measures,terminology]`), which brings medterm4ds 0.0.18; where
that service is missing, the notebook says what to install and stops there
without failing.

### 3. Data quality against a workload

The public workload API extracts what two official measures (CMS125 and CMS50)
require of the data, assesses the cohort's snapshot against those requirements,
and attaches each quality finding to the requirements it affects. A proposed
correction is replayed on a scratch copy; the original snapshot is never
modified. The expected per-patient flags come from the committed results file.

### 4. Clinical test generation

`fhir4ds testgen coverage` runs the 64 official test cases of CMS130 (Colorectal
Cancer Screening) through the product and reports which of the library's
decision points they reach. This notebook asserts no measure result: it is about
the test cases, not about who is in a population. It runs on both supported
DuckDB lines.

### 5. The reference ACO

The capstone runs the reference workflow's four core stages on the cohort through
its command line: 23 claims become 23 ExplanationOfBenefit resources, all three
claims patients link to a clinical patient with no false link, the eleven
declared defects are repaired back to the clean digest, and the CMS130 measure is
evaluated. The last section asserts that the engine's measure flags equal the
committed results.

All three patients are outside CMS130, so every population on this cohort is
zero. The notebook states, as evidence and not as a check it performs, the
measured result on the larger generated tiers where the measure has non-zero
populations.

## What these tutorials do not show

* **A pip-only install.** All five need the clone (Colab makes one for you).
* **A real cohort.** Three synthetic patients generated with Synthea. The
  tutorials show the workflow end to end, not a rate anyone would report.
* **A real terminology release.** Notebook 2's last section runs `fhir4ds enrich
  run` against a synthetic database of eleven hand-written rows, not a UMLS
  release: no licensed content and no network.
* **The workload and enrichment stages of the full runner.** The capstone
  requests the four core stages only.

The five core notebooks (FHIRPath, CQL, ViewDefinition, DQM, OMOP) run in the
browser instead: see [Notebooks](/docs/examples/notebooks/).
