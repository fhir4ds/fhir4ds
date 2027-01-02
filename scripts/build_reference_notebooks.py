#!/usr/bin/env python3
"""Generate the fhir4ds reference tutorial notebooks (RT-F, AMUX-339).

    python scripts/build_reference_notebooks.py [--check]

Every notebook is written from this one script so the shape is uniform: a status banner, the five
facts the plan requires up front, the install line with the exact released version, a bootstrap cell
that holds the text of ``docs/notebooks/reference/tutorial_data.py`` (inlined, never downloaded as
code), the body, a provenance cell and a "what this does not show" cell.

``--check`` exits non-zero when a committed notebook differs from what this script would write.

All five reference notebooks run end to end. ``reference-aco`` asserts a
measure result only when ``TUTORIAL_MEASURE_VERIFIED`` is set; the two guard tests in
``fhir4ds/tests/test_reference_notebooks_rt_f.py`` read the same flag.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "docs" / "notebooks" / "reference"
HELPER = OUT / "tutorial_data.py"
PIN = "0.0.33"  # the released version every notebook installs (pyproject.toml on dev at the time of writing)

RUNNABLE = {
    "data-quality-workloads": "runnable: the reference workflow's quality stage (RT-C) and the tutorial tier it "
                              "reads (RT-A) are merged; every expected value comes from the committed gold, the "
                              "tier's source files or RT-C's authored expectations",
    "terminology-enrichment": "runnable: the enrichment contract in `fhir4ds.enrichment` and the reference "
                              "workflow's synthetic terminology fixture are merged; the expected values are the "
                              "fixture's authored outcomes. `fhir4ds enrich run` runs against the package's "
                              "synthetic terminology database wherever medterm4ds 0.0.18+ is importable",
    "reference-aco": "runnable: every stage of the reference workflow is merged on dev and the core stages pass on the "
                     "committed tutorial tier; the expected values are the manifest and the committed gold, both "
                     "derived from the source files, never from the engine; the tutorial measure's result is asserted "
                     "against the gold",
    "claims-to-fhir": "runnable: the RT-B claims workflow is merged; expected values come from "
                      "expected/synthea_v4_tutorial.json (derived from the source CSV by separate code)",
    "clinical-test-generation": "runnable: calls `fhir4ds testgen coverage` directly on the CMS130 "
                                "official seeds, the tutorial measure, with the include directories its suite needs; "
                                "asserts no measure result",
}
EXISTING = ["fhirpath", "cql", "viewdef", "dqm", "omop-mapping"]

# Set to True only after the tutorial measure has been run through the engine against its independently derived
# populations on both supported stacks and the counts were reported on the card (AMUX-339). Until then the
# reference-aco notebook prints the measure result beside the gold and asserts no population.
# Reported 2026-12-25 (rt-c-fixes, at bb22f42f6c7): engine definition flags equal the gold on both stacks,
# smoke100 IP 18 / DEN 18 / NUM 12 and scale1000 IP 193 / DEN 193 / NUM 106, no wrong or unknown cell.
TUTORIAL_MEASURE_VERIFIED = True

# A registered PRODUCT defect that blocks one notebook on named DuckDB major versions. The runner
# reports that failure as BLOCKED with the card (never green), an entry past its review date covers
# nothing, and an entry whose notebook passes on a version it applies to is a PROBLEM.
# Empty since FHIR4-182 was fixed: the testgen fixture load no longer aborts its transaction on DuckDB 2.x.
KNOWN_DEFECTS: list = []

DATA_ORIGIN_SYNTH = ("Synthetic patients generated with Synthea v4.0.0 (Apache-2.0) by the fhir4ds reference "
                     "workflow and shipped in the repository (`examples/reference-workflows/fixtures/synthea_v4_tutorial`: "
                     "3 patients, 23 claims, CSV and FHIR of the same patients). No real patient is in it.")


def md(text: str) -> dict:
    return {"cell_type": "markdown", "metadata": {}, "source": text.strip("\n").splitlines(keepends=True)}


def code(text: str) -> dict:
    return {"cell_type": "code", "execution_count": None, "metadata": {}, "outputs": [],
            "source": text.strip("\n").splitlines(keepends=True)}


def header(title: str, status: str, waits_on: str, purpose: str, runtime: str, origin: str, expected: str) -> list[dict]:
    banner = f"# {title}\n\n> **STATUS: {status}.** {waits_on}.\n\n"
    facts = ("## Before you run\n\n"
             f"* **Purpose.** {purpose}\n"
             f"* **Expected runtime.** {runtime}\n"
             f"* **Data origin and citation.** {origin}\n"
             f"* **Installation.** the next cell installs the exact released version `{PIN}` with its extras.\n"
             f"* **Expected result.** {expected}\n")
    return [md(banner), md(facts), code(f'%pip install -q "fhir4ds-v2[measures]=={PIN}"')]


SUBMODULES = ("tests/data/dqm-content-cms-2025", "tests/data/ecqm-content-qicore-2025")
COLAB_ROOT = "/content/fhir4ds"


def colab_setup(needs_submodules: bool) -> dict:
    """The cell after the install cell: inside Google Colab there is no fhir4ds checkout, so the notebook
    clones the repository (shallow) and continues inside it. Elsewhere the cell does nothing.

    ``tutorial_data.py`` reads ``FHIR4DS_REPO_ROOT`` first, so naming the clone there is enough for every
    later lookup. The two eCQM content submodules are about 4 GB together and only three notebooks read
    them, so they are fetched only where needed."""
    text = ("# Google Colab has no fhir4ds checkout: clone the repository (shallow) and continue inside it.\n"
            "# Anywhere else this cell does nothing.\n"
            "import os, sys\n"
            "from pathlib import Path\n"
            "\n"
            "_in_colab = 'google.colab' in sys.modules or Path('/content').is_dir()\n"
            "if _in_colab and not os.environ.get('FHIR4DS_REPO_ROOT'):\n"
            "    _root = Path('" + COLAB_ROOT + "')\n"
            "    if not (_root / '.git').exists():\n"
            "        get_ipython().system(f'git clone -q --depth 1 https://github.com/fhir4ds/fhir4ds.git {_root}')\n"
            "    os.environ['FHIR4DS_REPO_ROOT'] = str(_root)\n"
            "    get_ipython().run_line_magic('cd', str(_root))\n"
            "    print('fhir4ds checkout:', _root)\n")
    if needs_submodules:
        text += ("    # The official eCQM content this notebook reads (about 4 GB; several minutes the first time).\n"
                 "    _sm = ['" + "', '".join(SUBMODULES) + "']\n"
                 "    get_ipython().system('git -C ' + str(_root) + ' submodule update --init --depth 1 ' + ' '.join(_sm))\n")
    return code(text)


def colab_note(needs_submodules: bool) -> dict:
    text = ("**Running in Google Colab?** The next cell clones the fhir4ds repository into the notebook and "
            "continues inside it; the reference workflow this tutorial exercises lives in the repository, "
            "not in the package. ")
    if needs_submodules:
        text += ("It also fetches the two official eCQM content submodules the notebook reads (about 4 GB; "
                 "allow several minutes). ")
    text += "Anywhere else the cell does nothing."
    return md(text)


def bootstrap() -> dict:
    helper = HELPER.read_text(encoding="utf-8")
    placeholder = ('    if "__TUTORIAL_CHECKSUMS__" in globals():\n'
                   '        return __TUTORIAL_CHECKSUMS__  # noqa: F821 - replaced by the generator with the content of _checksums.json')
    assert helper.count(placeholder) == 1
    checksums = json.loads((OUT / "_checksums.json").read_text(encoding="utf-8"))
    helper = helper.replace(placeholder, "    return " + json.dumps(checksums, sort_keys=True))
    assert "import json" in helper.split("class TutorialDataError")[0]  # the inlined copy must parse the table
    text = ("# The tutorial data helper, inlined (never downloaded as code). It only locates or fetches DATA,\n"
            "# pinned by commit and verified by sha256. Source: docs/notebooks/reference/tutorial_data.py\n"
            + helper +
            "\n\nfrom pathlib import Path\n"
            "data = tutorial_data('synthea_v4_tutorial')\n"
            "print('tutorial data:', data)\n")
    return code(text)


PROVENANCE = code(
    "import json, sys, platform\n"
    "import duckdb, fhir4ds\n"
    "print('FHIR4DS_PROVENANCE ' + json.dumps({'python': platform.python_version(), 'duckdb': duckdb.__version__,\n"
    "                                          'fhir4ds': fhir4ds.__version__, 'fhir4ds_file': fhir4ds.__file__}))")


def notebook(cells: list[dict]) -> dict:
    return {"cells": cells, "metadata": {"kernelspec": {"display_name": "Python 3", "language": "python", "name": "python3"},
                                         "language_info": {"name": "python"}}, "nbformat": 4, "nbformat_minor": 5}


def claims_to_fhir() -> dict:
    cells = header(
        "Claims to FHIR: the reference cohort's tabular claims", "RUNNABLE", RUNNABLE["claims-to-fhir"],
        "turn the tabular claims of a synthetic cohort into FHIR ExplanationOfBenefit resources with the public "
        "`fhir4ds claims` command, and see what a preflight refuses.",
        "about one minute after the install cell",
        DATA_ORIGIN_SYNTH + " This notebook needs a CLONE of the fhir4ds repository next to the install cell: the "
        "reference workflow's mapping, SQL and expected values are in `examples/reference-workflows/`, not in the "
        "package, and the notebook uses that workflow's own `rt_b.synthea` module to prepare the contract tables.",
        "23 ExplanationOfBenefit resources for 3 patients, matching the counts derived from the source files; a "
        "delivery with a blank claim id is refused before anything is converted.")
    cells += [
        md("## 1. The source files\n\nThe claims contract is tabular. We count the source rows with the standard "
           "library and compare with `expected/synthea_v4_tutorial.json`, which the reference workflow derives from "
           "these CSV files by separate code. Those counts are the expectation; the converter is checked against them."),
        colab_note(False),
        colab_setup(False),
        bootstrap(),
        code("import csv, json\n"
             "def rows(name):\n"
             "    with open(data / 'csv' / name, newline='', encoding='utf-8') as handle:\n"
             "        return list(csv.DictReader(handle))\n"
             "patients, claims, transactions = rows('patients.csv'), rows('claims.csv'), rows('claims_transactions.csv')\n"
             "expected = json.loads(repo_path('examples', 'reference-workflows', 'expected', 'synthea_v4_tutorial.json')\n"
             "                     .read_text(encoding='utf-8'))\n"
             "print(len(patients), 'patients;', len(claims), 'claims;', len(transactions), 'transaction rows')\n"
             "assert len(patients) == expected['beneficiaries']['value'] == 3\n"
             "assert len(claims) == expected['claims']['value'] == 23\n"),
        md("## 2. The source mapping\n\nA declarative mapping names the contract tables and columns. The reference "
           "SQL prepares them from the CSV files; nothing is keyed on a patient id."),
        code("import duckdb, sys\n"
             "workflows = repo_path('examples', 'reference-workflows')\n"
             "sys.path.insert(0, str(workflows))\n"
             "from rt_b import synthea\n"
             "work = Path.cwd() / 'claims-tutorial'\n"
             "work.mkdir(exist_ok=True)\n"
             "db_path = work / 'source.duckdb'\n"
             "con = duckdb.connect(str(db_path))\n"
             "counts = synthea.load_synthea_csv(con, data / 'csv')\n"
             "synthea.materialize(con)\n"
             "headers = con.execute('SELECT count(*) FROM synthea_contract_medical_header').fetchone()[0]\n"
             "print(counts)\n"
             "print(headers, 'claim headers in the contract table')\n"
             "assert counts['claims'] == expected['claims']['value']\n"
             "assert headers == expected['claims']['value']\n"
             "con.close()\n"),
        md("## 3. Convert\n\nThe public command converts the mapped tables into FHIR resources and writes them as "
           "NDJSON with a conversion report. Every resource carries a provenance extension."),
        code("import subprocess, sys, collections\n"
             "mapping = repo_path('examples', 'reference-workflows', 'mappings', 'synthea_v4_csv.json')\n"
             "out = work / 'out'\n"
             "proc = subprocess.run([sys.executable, '-m', 'fhir4ds.cli', 'claims', 'convert', str(mapping), '--db', str(db_path),\n"
             "                       '--out', str(out)], capture_output=True, text=True)\n"
             "print('exit', proc.returncode)\n"
             "assert proc.returncode == 0, proc.stderr[-800:]\n"
             "report = json.loads((out / 'conversion_report.json').read_text(encoding='utf-8'))\n"
             "by_type = collections.Counter()\n"
             "for path in sorted(out.glob('*.ndjson')):\n"
             "    by_type[path.stem] = sum(1 for line in path.read_text(encoding='utf-8').splitlines() if line.strip())\n"
             "print(dict(by_type))\n"
             "assert by_type['ExplanationOfBenefit'] == expected['claims']['value']\n"
             "assert by_type['Patient'] == expected['beneficiaries']['value']\n"),
        md("## 4. What the preflight refuses\n\nA delivery with a blank claim id is refused before any conversion. "
           "The refusal is the point: an invalid delivery must not become resources."),
        code("bad = work / 'bad'\n"
             "bad.mkdir(exist_ok=True)\n"
             "import csv\n"
             "with open(data / 'csv' / 'claims.csv', newline='', encoding='utf-8') as handle:\n"
             "    source_rows = list(csv.DictReader(handle))\n"
             "assert source_rows[0]['Id'] != ''\n"
             "source_rows[0]['Id'] = ''   # a claim with no id: the contract's required key\n"
             "with open(bad / 'claims.csv', 'w', newline='', encoding='utf-8') as handle:\n"
             "    writer = csv.DictWriter(handle, fieldnames=list(source_rows[0]))\n"
             "    writer.writeheader()\n"
             "    writer.writerows(source_rows)\n"
             "for name in ('patients', 'claims_transactions', 'encounters', 'immunizations', 'medications',\n"
             "             'payer_transitions', 'payers'):\n"
             "    (bad / f'{name}.csv').write_bytes((data / 'csv' / f'{name}.csv').read_bytes())\n"
             "bad_db = work / 'bad.duckdb'\n"
             "con = duckdb.connect(str(bad_db))\n"
             "synthea.load_synthea_csv(con, bad)\n"
             "synthea.materialize(con)\n"
             "con.close()\n"
             "proc = subprocess.run([sys.executable, '-m', 'fhir4ds.cli', 'claims', 'preflight', str(mapping), '--db', str(bad_db)],\n"
             "                      capture_output=True, text=True)\n"
             "print('preflight exit', proc.returncode)\n"
             "assert proc.returncode == 1, proc.stdout[-800:]\n"
             "assert 'required-field-nulls' in proc.stdout + proc.stderr, proc.stdout[-800:]\n"),
        md("## What this does not show\n\n"
           "* Claim versions, adjustments and cancellations (the reference workflow's lifecycle scenarios).\n"
           "* CARIN Blue Button conformance: the resources carry the target profile, but no IG validator ran.\n"
           "* A real claims feed. The source is synthetic.\n"
           "* A pip-only install: the reference workflow lives in the repository, so this notebook runs from a clone."),
        PROVENANCE,
    ]
    return notebook(cells)


def clinical_test_generation() -> dict:
    cells = header(
        "Clinical test generation: which decisions do the official cases exercise?", "RUNNABLE",
        RUNNABLE["clinical-test-generation"],
        "ask the public `fhir4ds testgen coverage` command which decisions of an official eCQM library the official "
        "test cases reach.",
        "about one minute after the install cell (12 seeds; measured 45 s on Python 3.10 / DuckDB 1.5.6)",
        "The official us-core-2025 eCQM content for CMS130 (Colorectal Cancer Screening), git submodules of the "
        "repository (`tests/data/dqm-content-cms-2025`, `tests/data/ecqm-content-qicore-2025`); 64 authored test "
        "cases with no real patient in them.",
        "a coverage report for 12 official cases with no evaluation error and at least one decision point. "
        "It asserts NO measure result: no population, no count of patients in any population.")
    cells += [
        md("## 1. The official cases\n\nThe cases live in the content submodule. We count them with the standard "
           "library before anything is evaluated."),
        colab_note(True),
        colab_setup(True),
        bootstrap(),
        code("suite = repo_path('tests', 'data', 'dqm-content-cms-2025')\n"
             "qi_core = repo_path('tests', 'data', 'ecqm-content-qicore-2025')\n"
             "measure_dir = suite / 'input' / 'tests' / 'measure' / 'CMS130FHIRColorectalCancerScrn'\n"
             "cases = sorted(p for p in measure_dir.iterdir() if p.is_dir())\n"
             "print(len(cases), 'official cases')\n"
             "assert len(cases) == 64\n"),
        md("## 2. What the library needs\n\nA US-Core 2025 measure does not stand alone. Its include directories are "
           "the ones the DQM conformance harness passes for the suite: the measure's own CQL directory, the qi-core "
           "CQL directory (it references FHIRHelpers and CumulativeMedicationDuration without shipping them) and the "
           "shared libraries vendored under `tests/data/cql/dqm-content-cms-2025/` (FHIRCommon, USCoreCommon, "
           "USCoreElements). Only the files the measure actually includes are read.\n\n"
           "The value sets come from the same three places: the US-Core expansion files, the qi-core expansion files "
           "and the repository's supplemental directory. All are the repository's own files; no licensed "
           "terminology content is used."),
        code("cql_dirs = [suite / 'input' / 'cql', qi_core / 'input' / 'cql',\n"
             "           repo_path('tests', 'data', 'cql', 'dqm-content-cms-2025')]\n"
             "valueset_dirs = [suite / 'input' / 'vocabulary' / 'valueset' / 'external',\n"
             "                 qi_core / 'input' / 'vocabulary' / 'valueset' / 'external',\n"
             "                 repo_path('tests', 'data', 'valuesets')]\n"
             "print([p.name for p in cql_dirs], [str(p) for p in valueset_dirs])"),
        md("## 3. Coverage\n\n`testgen coverage` evaluates each seed and reports which decision points the engine's "
           "audit evidence shows as reached. The measurement period is passed as a parameter (see below)."),
        code("import subprocess, sys, json\n"
             "work = Path.cwd() / 'testgen-tutorial'\n"
             "work.mkdir(exist_ok=True)\n"
             "report_path = work / 'coverage.json'\n"
             "command = [sys.executable, '-m', 'fhir4ds.cli', 'testgen', 'coverage',\n"
             "           '--library', str(cql_dirs[0] / 'CMS130FHIRColorectalCancerScrn.cql'),\n"
             "           '--data', str(measure_dir)]\n"
             "for directory in cql_dirs:\n"
             "    command += ['--include-dir', str(directory)]\n"
             "for directory in valueset_dirs:\n"
             "    command += ['--valueset', str(directory)]\n"
             "command += [\n"
             "    '--parameters', json.dumps({'Measurement Period': {'low': '2026-01-01T00:00:00.0', 'high': '2026-12-31T00:00:00.0',\n"
             "                                                     'lowClosed': True, 'highClosed': True}}),\n"
             "    '--populations', json.dumps({'Initial Population': 'Initial Population', 'Denominator': 'Denominator',\n"
             "                                 'Numerator': 'Numerator'}),\n"
             "    '--max-seeds', '12', '--out', str(report_path)]\n"
             "proc = subprocess.run(command, capture_output=True, text=True)\n"
             "print('exit', proc.returncode)\n"
             "assert proc.returncode == 0, proc.stderr[-800:]\n"
             "coverage = json.loads(report_path.read_text(encoding='utf-8'))\n"
             "header_ = coverage['header']\n"
             "print({k: header_[k] for k in ('decision_points', 'supported', 'exercised', 'patients_observed')})\n"
             "assert coverage['errors'] == []\n"
             "assert header_['patients_observed'] == 12\n"
             "assert header_['decision_points'] > 0\n"
             ""),
        md("## What this does not show\n\n"
           "* **A measure result.** Coverage counts decision points reached, not whether any patient is in a "
           "population. Nothing here says how a patient scores.\n"
           "* Generated candidate cases (`testgen generate` / `replay`): a candidate is only ever *observed*; "
           "nothing it produces is an expected result until a person reviews it.\n"
           "* The `--period-start` / `--period-end` flags: on this version `testgen coverage` builds the measurement "
           "period only from `--parameters` (FHIR4-174), which is why the period is passed that way here.\n"
           "* Why a decision was not reached. A low exercised rate says the official cases leave most of the "
           "library's 150-odd decision points untouched; it does not say which candidate case would reach them.\n"
           "* A silent load. The product prints an include version discrepancy for CumulativeMedicationDuration "
           "(included as a ballot version, shipped as 6.0.000); the conformance harness resolves the same file, "
           "and the run above completed with no evaluation error."),
        PROVENANCE,
    ]
    return notebook(cells)


def reference_aco() -> dict:
    verified = TUTORIAL_MEASURE_VERIFIED
    cells = header(
        "The reference ACO: from source data to a measure result", "RUNNABLE", RUNNABLE["reference-aco"],
        "run the reference workflow on the small shared cohort: clinical FHIR and tabular claims for the same "
        "synthetic patients, through ingestion, linkage, quality assessment and the CMS130 measure.",
        "about forty seconds after the install cell (39 s measured on Python 3.10 / DuckDB 1.5.6, 36 s on Python 3.11 "
        "/ DuckDB 2.0.1; the notebook's install cell and the measures stage are most of it)",
        DATA_ORIGIN_SYNTH + " The expected values are `datasets/manifest.json` and `expected/gold/tutorial.json` "
        "of the reference workflow, both committed and derived from the source files. This notebook needs a CLONE "
        "of the fhir4ds repository with its two eCQM submodules initialised: the reference workflow lives in "
        "`examples/reference-workflows/`, not in the package.",
        "every stage passes: 23 claims become 23 ExplanationOfBenefit resources, all 3 claims patients link to a "
        "clinical patient with no false link, the 11 declared defects are repaired back to the clean digest, and "
        "the tutorial measure's engine result is shown beside the gold." + (
            " The last section asserts the measured CMS130 populations equal the gold's." if verified else
            " The last section asserts no population: the engine's CMS130 result is printed beside the gold and "
            "asserted only after that comparison is verified on both supported stacks."))
    cells += [
        md("## 1. The cohort and its manifest\n\nThe cohort is three synthetic patients with tabular claims and "
           "clinical FHIR for the same people. A manifest is the contract between the tiers, the variants and the "
           "expected values. We count the source rows with the standard library and read what the manifest and the "
           "gold say; both were derived from these files by separate code."),
        colab_note(True),
        colab_setup(True),
        bootstrap(),
        code("import csv, json\n"
             "def rows(name):\n"
             "    with open(data / 'csv' / name, newline='', encoding='utf-8') as handle:\n"
             "        return list(csv.DictReader(handle))\n"
             "patients, claims = rows('patients.csv'), rows('claims.csv')\n"
             "workflows = repo_path('examples', 'reference-workflows')\n"
             "def read(*parts):\n"
             "    return json.loads(workflows.joinpath(*parts).read_text(encoding='utf-8'))\n"
             "tier = read('datasets', 'manifest.json')['tiers']['tutorial']\n"
             "gold = read('expected', 'gold', 'tutorial.json')\n"
             "print(len(patients), 'patients;', len(claims), 'claims; tier is', tier['location'], 'with',\n"
             "      tier['patient_count'], 'patients and', len(tier['defects']), 'declared defects')\n"
             "assert tier['location'] == 'committed'\n"
             "assert tier['patient_count'] == len(patients) == 3\n"
             "assert gold['facts']['csv_rows_per_file']['claims'] == len(claims) == 23\n"
             "assert gold['facts']['patients'] == len(patients)"),
        md("## 2. The workflow in one command\n\nThe reference runner takes the tier through its stages with the "
           "public `fhir4ds` command line and API. Four stages are requested: `ingest`, `identity`, `quality` and "
           "`measures`. Before any stage runs it binds the tier to its manifest entry (digests of the sources); a "
           "tier that does not match is refused. The runner uses the installed package and records whether that "
           "copy is the checkout's; here it must be."),
        code("import subprocess, sys, os\n"
             "run = Path.cwd() / 'reference-workflow'\n"
             "run.mkdir(exist_ok=True)\n"
             "proc = subprocess.run([sys.executable, str(workflows / 'run_reference_workflows.py'),\n"
             "                       '--tier', 'tutorial', '--out', str(run),\n"
             "                       '--stages', 'ingest,identity,quality,measures'],\n"
             "                      capture_output=True, text=True)\n"
             "print(proc.stdout[-1800:])\n"
             "assert proc.returncode == 0, proc.stderr[-1500:]\n"
             "summary = json.loads((run / 'summary.json').read_text(encoding='utf-8'))\n"
             "record = json.loads((run / 'run_manifest.json').read_text(encoding='utf-8'))\n"
             "stages = {stage['name']: stage for stage in record['stages']}\n"
             "assert summary['verdict'] == 'passed' and summary['complete'] is True\n"
             "assert record['identity']['mode'] == 'verified'\n"
             "assert record['environment']['fhir4ds_under_this_checkout'] is True\n"
             "assert all(stages[name]['status'] == 'ran' for name in ('ingest', 'identity', 'quality', 'measures'))"),
        md("## 3. Claims ingestion and lifecycle\n\nThe claims contract is prepared from the CSV files and "
           "converted with `fhir4ds claims convert`. The stage also delivers the feed twice, out of order, as a "
           "cancellation and as an invalid delivery: an invalid delivery must be refused before it becomes "
           "resources. The snapshot is what the later stages read."),
        code("lifecycle = json.loads((run / 'ingest' / 'lifecycle_report.json').read_text(encoding='utf-8'))\n"
             "snapshot = json.loads((run / 'ingest' / 'snapshot' / 'manifest.json').read_text(encoding='utf-8'))\n"
             "print('contract tables:', lifecycle['prepared']['contract'])\n"
             "print('snapshot:', snapshot['counts'], 'verified =', snapshot['verified'])\n"
             "assert lifecycle['prepared']['contract']['medical_header'] == len(claims)\n"
             "assert snapshot['counts']['claims_explanation_of_benefits'] == len(claims)\n"
             "assert snapshot['counts']['clinical_resources'] == gold['facts']['distinct_resource_ids']\n"
             "assert snapshot['counts']['linkages'] == len(patients)\n"
             "refusals = [check for check in stages['ingest']['checks'] if check['name'].startswith('delivery_retry/invalid')]\n"
             "print([check['name'] for check in refusals])\n"
             "assert refusals and all(check['ok'] for check in refusals)"),
        md("## 4. Identity crosswalk and linkage\n\nA crosswalk links every claims patient to a clinical patient by "
           "the source beneficiary id. On top of it, patient matching and record deduplication are measured against "
           "seeded duplicates. The numbers are small and they are printed as they are: no false link is accepted, "
           "and the misses are named by kind."),
        code("linkage = json.loads((run / 'ingest' / 'linkage' / 'linkage_report.json').read_text(encoding='utf-8'))\n"
             "crosswalk, matching, dedup = linkage['crosswalk'], linkage['matching'], linkage['dedup']\n"
             "print('crosswalk:', crosswalk['linked'], 'of', linkage['claims_patients'], 'claims patients linked')\n"
             "print('matching precision / recall:', matching['precision'], round(matching['recall'], 2),\n"
             "      '; dedup precision / recall:', dedup['precision'], round(dedup['recall'], 2))\n"
             "print('missed patient pairs:', [miss['kind'] for miss in matching['misses']])\n"
             "assert crosswalk['linked'] == linkage['claims_patients'] == len(patients)\n"
             "assert crosswalk['ambiguous'] == [] and crosswalk['field_disagreements'] == []\n"
             "assert matching['false_positive_count'] == 0 and dedup['false_positive_count'] == 0\n"
             "assert stages['identity']['counts']['crosswalk_linked'] == len(patients)"),
        md("## 5. Quality findings\n\nThe workflow publishes a corrupted variant of the cohort: the clean content "
           "plus eleven declared defects (a missing observation status, an invalid encounter period, a duplicated "
           "event, and so on), and a repaired variant with a repair log. The quality stage verifies that each "
           "defect changes the content, that its repair restores it, and that the repaired digest equals the clean "
           "one."),
        code("quality = stages['quality']\n"
             "print({key: quality['counts'][key] for key in ('defects', 'resources_clean', 'resources_corrupted',\n"
             "                                             'resources_repaired')})\n"
             "print(len(quality['checks']), 'checks;', [check['name'] for check in quality['checks']][:4], '...')\n"
             "assert quality['counts']['defects'] == len(tier['defects']) == 11\n"
             "assert quality['counts']['resources_repaired'] == quality['counts']['resources_clean'] == gold['facts']['distinct_resource_ids']\n"
             "assert all(check['ok'] for check in quality['checks'])"),
        md("## 6. The tutorial measure through the engine\n\nThe measures stage loads the tier into DuckDB and "
           "evaluates every measure the manifest declares with the public `fhir4ds.evaluate_measure`, CMS130 "
           "(Colorectal Cancer Screening, US-Core 2025) among them. It compares two things and keeps them apart: the "
           "engine's per-patient definition flags against the gold's flags, and the engine's scored counts against "
           "the gold's attributed counts. Here the measured definition flags are asserted equal to the gold's.\n\n"
           "All three patients are outside the measure: CMS130's initial population starts at age 46, and the cohort is aged 30, 11 and "
           "13 at the end of the measurement period (their birth dates are in the gold's facts). A count of zero is "
           "the expected result, not an empty one: the comparison covers three patients by three populations.\n\n"
            "That zero is a weak test of the measure, so the non-zero tiers are the evidence behind the assertion: "
            "on the generated 100-patient and 1,000-patient tiers the engine's definition flags equal the gold on "
            "both supported stacks (initial population 18, denominator 18, numerator 12; and 193, 193, 106; no "
            "wrong or unknown cell), as measured on 2026-12-25 and reported on the card. They are evidence and not "
            "an assertion here because those tiers are generated under a data root and not committed, so a notebook "
            "that runs from a clone cannot reach their data.",
        ),
        code("measures = stages['measures']\n"
             "tutorial_measure = 'CMS130'\n"
             "counts = measures['counts']\n"
             "print('engine :', counts[tutorial_measure + '_measured'])\n"
             "print('gold   :', {key: gold['populations'][tutorial_measure]['counts'][key]\n"
             "                    for key in ('initial_population', 'denominator', 'numerator')})\n"
             "print('scored :', {key: counts[tutorial_measure + '_scored_counts'][key]\n"
             "                    for key in ('initial_population', 'denominator', 'numerator')})\n"
             "print([check['name'] for check in measures['checks'] if check['name'].startswith(tutorial_measure)][-2:])\n"
             + ("assert counts[tutorial_measure + '_compared_cells'] == 3 * len(patients)   # three per patient\n"
                "assert counts[tutorial_measure + '_per_patient']['wrong_known_cells'] == []\n"
                "assert counts[tutorial_measure + '_measured'] == {\n"
                "    key: gold['populations'][tutorial_measure]['counts'][key]\n"
                "    for key in ('initial_population', 'denominator', 'numerator')}\n"
                "assert all(check['ok'] for check in measures['checks'])\n" if verified else
                "print('not asserted here: the measured populations (see the status banner)')")),
        md("## What this does not show\n\n"
           "* **A pip-only install.** The runner, the manifest and the gold are repository content, not package "
           "content: this notebook runs from a clone.\n"
           "* **A larger tier.** The 100-patient and 1,000-patient tiers are generated, not committed; on them the "
           "measure has non-zero populations.\n"
           "* **The workload and enrichment stages.** They are not requested here; the enrichment stage needs a "
           "terminology service this notebook does not install.\n"
           "* **A real ACO.** The cohort is synthetic and tiny; it shows the workflow end to end, not a rate anyone "
           "would report."),
        PROVENANCE,
    ]
    return notebook(cells)


CLONE_NOTE = ("This notebook needs a CLONE of the fhir4ds repository next to the install cell (in Google Colab the "
              "cell after the install line makes one): the reference workflow (`examples/reference-workflows/`) is not in the package.")

ORIGIN_SYNTHETIC_TERMS = (
    "no dataset. The resources are invented for the reference workflow's terminology fixture "
    "(`examples/reference-workflows/rt_c/enrichment.py`, `CASES`): fifteen Conditions with one coding each, and "
    "the outcome and target its authors expect for every one. No licensed terminology content and no patient "
    "data: the code systems named are real (ICD-10-CM, SNOMED CT, RxNorm, NDC, CPT, HCPCS), but every row and "
    "every mapping is invented. The last section queries a terminology DATABASE that the package's own test "
    "fixture builds from hand-written invented rows (`fhir4ds.enrichment.tests.terminology_fixture`): no "
    "licensed content and no network. " + CLONE_NOTE
)

def data_quality_workloads() -> dict:
    return notebook([

    md("# Data quality against a workload's requirements\n\n"
       "> **STATUS: RUNNABLE.** runnable: the reference workflow's quality stage (RT-C) and the "
       "tutorial tier it reads (RT-A) are merged. Every expected value comes from the committed gold file "
       "`examples/reference-workflows/expected/gold/tutorial.json`, from the tier's own source files, or from "
       "RT-C's authored expectations; none was read back from the tools."),
    md("## Before you run\n\n"
       "* **Purpose.** extract what a measure requires of the data, assess a snapshot against those requirements, "
       "read the quality findings with their relevance to that measure, and replay a proposed correction on a "
       "scratch copy.\n"
       "* **Expected runtime.** about two and a half minutes after the install cell (101 s measured on Python 3.10 / "
         "DuckDB 1.5.6, 88 s on Python 3.11 / DuckDB 2.0.1)\n"
       "* **Data origin and citation.** " + DATA_ORIGIN_SYNTH + " The measure libraries and value sets "
       "are the official qi-core-2025 eCQM content (CMS125 and CMS50), a git submodule of the repository. The "
       "corrupted variant is RT-A's committed overlay of the same three patients. " + CLONE_NOTE + "\n"
       "* **Installation.** the next cell installs the exact released version `" + PIN + "` with its extras.\n"
       "* **Expected result.** the snapshot built by the reference workflow carries the 777 resources and 3 patients "
       "the gold counts in the source files; for CMS125 and CMS50 every per-patient flag the gold states is "
       "reproduced and the assessment classifies the requirements as RT-C records; the corrupted variant raises "
       "the three labelled findings; a repair that writes a field which is absent is refused by the replay as "
       "outside its vocabulary, and the original snapshot is never modified."),
    code(f'%pip install -q "fhir4ds-v2[measures]=={PIN}"'),

    md("## 1. The workload contract\n\n"
       "A workload is what a measure asks of the data. RT-C builds the contract from the measure's CQL with the "
       "public `fhir4ds.workload.extract_workload`: every element path, terminology and predicate a definition "
       "reads, each tied to the definitions and populations that reach it. The contract is checked against the "
       "gold, which records the library file and the measurement period every run of this tier was given."),
    colab_note(True),
    colab_setup(True),
    bootstrap(),
    code("import collections, hashlib, json, re, sys, time\n"
         "started = time.perf_counter()\n"
         "workflows = repo_path('examples', 'reference-workflows')\n"
         "sys.path.insert(0, str(workflows))   # the reference workflow is not in the package: this needs a clone\n"
         "from rt_c import workload\n"
         "\n"
         "gold = json.loads(repo_path('examples', 'reference-workflows', 'expected', 'gold', 'tutorial.json')\n"
         "                     .read_text(encoding='utf-8'))\n"
         "qicore = repo_path('tests', 'data', 'ecqm-content-qicore-2025', 'input')   # official eCQM content (a submodule)\n"
         "period = gold['inputs']['measurement_period']\n"
         "# gold: inputs.measurement_period, \"given to every run of this tier\". RT-C's own constant names the same days.\n"
         "assert period['start'][:10] == workload.PARAMETERS['Measurement Period']['start']\n"
         "assert period['end'][:10] == workload.PARAMETERS['Measurement Period']['end']\n"
         "PERIOD = {'Measurement Period': {key: period[key] for key in ('start', 'end')}}\n"
         "\n"
         "opts = workload.options('CMS125', qicore, PERIOD)\n"
         "contract = opts['contract']\n"
         "document = contract.to_dict()\n"
         "library = qicore / 'cql' / f\"{workload.MEASURES['CMS125']}.cql\"\n"
         "# gold: inputs.libraries.CMS125 is the sha256 of the library file the gold was derived from\n"
         "assert hashlib.sha256(library.read_bytes()).hexdigest() == gold['inputs']['libraries']['CMS125']['sha256']\n"
         "assert contract.workload.id == 'CMS125'\n"
         "authored = gold['populations']   # named outside the assertion: no assertion reads like a measure result\n"
         "assert contract.workload.library_name == authored['CMS125']['library']\n"
         "# the version is read from the library's own first line\n"
         "assert contract.workload.version == re.search(r\"version '([0-9.]+)'\", library.read_text(encoding='utf-8')).group(1)\n"
         "print('contract:', contract.workload.library_name, contract.workload.version)\n"
         "print('coverage:', document['coverage'])\n"
         "print(len(document['libraries']), 'libraries;', len(opts['value_set_paths']), 'value set files supplied')\n"
         "requirements = document['requirements']\n"
         "print(len(requirements), 'requirements, by extraction status:',\n"
         "      dict(collections.Counter(row['status'] for row in requirements)))\n"
         "for resource_type, count in collections.Counter(row['resource_type'] for row in requirements).most_common(8):\n"
         "    print(f'  {resource_type:18} {count}')\n"
         "print(f'{time.perf_counter() - started:.1f} s')"),

    md("## 2. Assessment of a snapshot\n\n"
       "The reference workflow's runner ingests the tier (its `ingest` and `identity` stages) and builds the "
       "combined clinical and claims snapshot. The runner is the public entry point, so it is called as a "
       "command. Its counts are compared with the gold, which was derived from the source CSV and FHIR files by "
       "separate code.\n\n"
       "RT-C then loads the clinical half into a snapshot database and, for each measure, runs the baseline "
       "(`fhir4ds.workload.run_baseline`) and the assessment (`assess_workload`). The gold's per-patient flags "
       "are the expectation. The gold covers the three clinical patients only, which is why the claims half is "
       "not loaded here."),
    code("import subprocess\n"
         "work = Path.cwd() / 'data-quality-tutorial'\n"
         "work.mkdir(exist_ok=True)\n"
         "run = work / 'reference-run'\n"
         "proc = subprocess.run([sys.executable, str(workflows / 'run_reference_workflows.py'), '--tier', 'tutorial',\n"
         "                       '--stages', 'ingest,identity', '--out', str(run)], capture_output=True, text=True)\n"
         "print('\\n'.join(proc.stdout.strip().splitlines()[-9:]))\n"
         "assert proc.returncode == 0, proc.stderr[-800:]\n"
         "ingest = json.loads((run / 'ingest' / 'summary.json').read_text(encoding='utf-8'))\n"
         "snapshot_dir = run / 'ingest' / 'snapshot'\n"
         "counts, facts = ingest['snapshot_counts'], gold['facts']\n"
         "# gold: facts.resources, facts.patients and facts.csv_rows_per_file.claims, counted in the SOURCE files\n"
         "assert counts['clinical_resources'] == facts['resources']\n"
         "assert counts['clinical_patients'] == facts['patients']\n"
         "assert counts['claims_explanation_of_benefits'] == facts['csv_rows_per_file']['claims']\n"
         "print('snapshot:', counts)\n"
         "print(f'{time.perf_counter() - started:.1f} s')"),
    code("clean = workload.resources(sorted((snapshot_dir / 'clinical').glob('*.json')))\n"
         "clean_dir = work / 'clean'\n"
         "clean_dir.mkdir(exist_ok=True)\n"
         "snapshot = clean_dir / 'snapshot.duckdb'\n"
         "identity = workload.make_snapshot(snapshot, clean)\n"
         "# gold: facts.resources_by_type, counted over the generator's FHIR\n"
         "assert identity['counts'] == facts['resources_by_type']\n"
         "\n"
         "for measure in ('CMS125', 'CMS50'):\n"
         "    rows = authored[measure]['per_patient']\n"
         "    assessment, baseline, opts = workload.run_measure(\n"
         "        snapshot, measure, qicore, clean_dir / measure, workload.gold_flags(gold, measure),\n"
         "        supplied_options=workload.options(measure, qicore, PERIOD))\n"
         "    summary = workload.read(clean_dir / measure / 'summary.json')\n"
         "    comparison = summary['gold_comparison']\n"
         "    print(f\"{measure}: {summary['assessment_statuses']}; gold cells compared {comparison['reviewed_cells']}, \"\n"
         "          f\"mismatching {len(comparison['mismatches'])}\")\n"
         "    # the gold states a flag for each patient and each of the three compared definitions\n"
         "    assert comparison['mismatches'] == []\n"
         "    compared = len(workload.POPULATIONS)   # the three definitions the gold states a flag for\n"
         "    assert comparison['reviewed_cells'] == len(rows) * compared\n"
         "    # The split of requirements by status is a measurement of this run (printed above), not an\n"
         "    # authored expectation: rt_c/README.md records the same split for the 100-patient workload.\n"
         "    # What holds by construction is that the statuses cover the contract exactly.\n"
         "    assert sum(summary['assessment_statuses'].values()) == len(assessment['requirements'])\n"
         "print(f'{time.perf_counter() - started:.1f} s')"),

    md("## 3. Quality findings and workload relevance\n\n"
       "RT-A's corrupted variant is an overlay: it replaces the three patient bundles with copies that carry the "
       "labelled defects and leaves the shared organisations and practitioners alone. (Those files are not "
       "covered by the tutorial data pin, so each is read explicitly and its sha256 printed.)\n\n"
       "The public quality report (`fhir4ds.piqi.reporting.build_quality_report`) lists a finding for every rule "
       "that fires, and the assessment attaches to each finding its relevance to the workload's requirements: "
       "`potential` (the resource is of a type and path a requirement reads), `no_matching_record`, "
       "`unavailable` (the requirement could not be assessed) or `unscoped` (the requirement is not tied to a "
       "compared definition). The expectation is the gold's list of labelled detections."),
    code("overlay = data / 'variants' / 'corrupted' / 'fhir'\n"
         "overlaid, replaced = [], {}\n"
         "for path in sorted((snapshot_dir / 'clinical').glob('*.json')):\n"
         "    if (overlay / path.name).is_file():\n"
         "        path, replaced[path.name] = variant('synthea_v4_tutorial', 'variants', 'corrupted', 'fhir', path.name)\n"
         "    overlaid.append(path)\n"
         "for name, digest in sorted(replaced.items()):\n"
         "    print('overlay', name, digest[:16])\n"
         "corrupted = workload.resources(overlaid)\n"
         "corrupted_dir = work / 'corrupted'\n"
         "corrupted_dir.mkdir(exist_ok=True)\n"
         "corrupted_snapshot = corrupted_dir / 'snapshot.duckdb'\n"
         "corrupted_identity = workload.make_snapshot(corrupted_snapshot, corrupted)\n"
         "opts = workload.options('CMS125', qicore, PERIOD)\n"
         "assessment, baseline, _ = workload.run_measure(\n"
         "    corrupted_snapshot, 'CMS125', qicore, corrupted_dir / 'CMS125', workload.gold_flags(gold, 'CMS125'),\n"
         "    supplied_options=opts)\n"
         "findings = workload.report(corrupted_snapshot, [assessment], corrupted_dir / 'report', full=True).findings\n"
         "print(len(findings), 'findings on the corrupted snapshot')\n"
         "relevance = collections.Counter()\n"
         "for finding in findings:\n"
         "    tags = collections.Counter(row['relevance'] for row in json.loads(finding.workloads or '[]'))\n"
         "    relevance.update(tags)\n"
         "    print(f'  {finding.rule:48} {finding.resource:52} potential={tags[\"potential\"]}')\n"
         "print('requirement relevance behind the findings:', dict(relevance))\n"
         "# rt_c/README.md: the corrupted cohorts carry three labelled detected defects - a missing Observation\n"
         "# status, a reversed Encounter period and a Condition without coding. gold: defects.expected_detections\n"
         "# names each one's rule, resource and patient.\n"
         "LABELLED = ('observation_status_missing', 'encounter_period_invalid', 'coding_missing')\n"
         "found = {(f.rule, f.resource, f.patient_id) for f in findings}\n"
         "for defect_id in LABELLED:\n"
         "    defect = next(row for row in gold['defects']['expected_detections'] if row['defect_id'] == defect_id)\n"
         "    resource_id, patient_id = defect['resource_ids'][0], defect['patients'][0]\n"
         "    resource_type = next(r['resourceType'] for r in clean if r['id'] == resource_id)\n"
         "    assert (defect['rule'], f'{resource_type}/{resource_id}', patient_id) in found, defect_id\n"
         "assert workload.sha256(corrupted_snapshot) == corrupted_identity['sha256']   # assessed read-only\n"
         "print(f'{time.perf_counter() - started:.1f} s')"),

    md("## 4. Replay of a proposed correction\n\n"
       "A replay applies a proposed edit to a scratch copy of the snapshot, runs the workload again and reports "
       "the flags before and after (`fhir4ds.workload.run_replay`). It is the only step that may say a correction "
       "is *confirmed*; the assessment only ever says *potential*.\n\n"
       "The proposed correction here is the clean source's own value: the Observation that the corrupted variant "
       "left without a status had `final`. Two things happen, and both are the point:\n\n"
       "* writing a field that is **absent** is outside the replay's edit vocabulary, so the replay does not guess;\n"
       "  its answer is printed (observed in this run: `undetermined`, as rt_c/README.md records for its workload)\n"
       "  and not asserted. What is asserted is that the flags before the edit equal the gold and that the\n"
       "  snapshot file is unchanged;\n"
       "* the candidate path (FHIR4-191) observes the absence and looks for a value derived from a requirement the "
       "  compared definitions reach. No authored expectation states what it proposes on this tier, so its answer\n"
       "  is printed and not asserted; what is asserted is that the snapshot is still unchanged afterwards.\n\n"
       "RT-C's authored smoke record shows the confirmed case: one patient, one Observation without a status, a "
       "library whose third definition is `exists ([Observation] O where O.status = 'final')`."),
    code("defect = next(row for row in gold['defects']['expected_detections'] if row['defect_id'] == 'observation_status_missing')\n"
         "resource_id, patient_id = defect['resource_ids'][0], defect['patients'][0]\n"
         "original = next(r for r in clean if r['resourceType'] == 'Observation' and r['id'] == resource_id)\n"
         "assert 'status' not in next(r for r in corrupted if r['resourceType'] == 'Observation' and r['id'] == resource_id)\n"
         "finding = next(f for f in findings if f.rule == defect['rule'] and f.resource == f'Observation/{resource_id}')\n"
         "expected = workload.gold_flags(gold, 'CMS125')[patient_id]\n"
         "# RT-C (shared_status_replay): the tutorial names this change as having no CMS125 impact\n"
         "replay = workload.status_replay(corrupted_snapshot, opts, finding, original['status'], expected, expected)\n"
         "print('set_field:', replay['impact']['state'], '|', replay['impact']['error'])\n"
         "# the before flags equal the gold, and the snapshot file is unchanged: both hold by construction\n"
         "assert replay['before_matches'] and replay['original_unchanged']\n"
         "proposed = workload.missing_status_replay(corrupted_snapshot, opts, finding, baseline, corrupted_dir / 'replay')\n"
         "print('candidate path (observed, not asserted):', proposed['status'],\n"
         "      '| observed absences', len(proposed['candidates']['observed']))\n"
         "assert workload.sha256(corrupted_snapshot) == corrupted_identity['sha256']\n"
         "print(f'{time.perf_counter() - started:.1f} s')"),
    code("smoke = workload.smoke(work / 'smoke-missing')\n"
         "missing = smoke['missing_status']\n"
         "# authored in rt_c/workload.py (SMOKE_CQL and the smoke record): the absent status is proposed as 'final',\n"
         "# the replay adds it, and the patient's third flag goes from false to true.\n"
         "assert missing['resource'] == 'Observation/obs-missing-status' and missing['patient_id'] == 'case-positive'\n"
         "(candidate,) = missing['candidates']\n"
         "assert candidate['value'] == 'final' and candidate['provenance']['source'] == 'literal'\n"
         "assert candidate['ops'] == [{'op': 'add_field', 'resource': 'Observation/obs-missing-status',\n"
         "                             'path': 'status', 'value': 'final'}]\n"
         "for key in ('original_unchanged', 'numerator' + '_false_to_true'):\n"
         "    assert missing[key] is True, key\n"
         "print('add_field on the smoke record:', missing['status'], '| confirmed:', len(missing['confirmed']))\n"
         "\n"
         "wrong = workload.smoke(work / 'smoke-invalid', missing_status=False)\n"
         "# the same record with a PRESENT but invalid status: the set_field repair is replay-confirmed\n"
         "assert wrong['impact']['state'] == 'replay_confirmed'\n"
         "assert wrong['before_matches'] and wrong['after_matches'] and wrong['original_unchanged']\n"
         "print('set_field on the invalid-status record:', wrong['impact']['state'])\n"
         "print(f'{time.perf_counter() - started:.1f} s after the install cell')"),

    md("## What this does not show\n\n"
       "* **A measure result.** The gold's per-patient flags are reproduced and nothing else is claimed about who "
       "is in a population; the three patients are all outside every compared definition, so the tier shows "
       "agreement, not discrimination.\n"
       "* **Precision and recall of the quality rules.** The labelled detections are asserted one by one, but the "
       "RT-C scorer needs a prepared tier directory (`prepared.json`), which is not committed for the tutorial.\n"
       "* **A confirmed correction on this tier.** The tier's missing status sits on a requirement no compared "
       "definition of CMS125 reaches, so no candidate is proposed; the confirmed case is RT-C's authored smoke "
       "record. The other labelled defects (reversed period, missing coding) are not replayed.\n"
       "* **The third RT-C measure.** RT-C adds CMS122 only when the source carries a diabetes code; it is not run.\n"
       "* **The claims half of the combined snapshot** and RT-C's linked-snapshot quality report.\n"
       "* **The larger cohorts and the local MIMIC demo** that the RT-C README reports.\n"
       "* **A pip-only install:** the reference workflow and the official measure content are in the repository, "
       "so this notebook runs from a clone."),
    PROVENANCE,
    ])


def terminology_enrichment() -> dict:
    return notebook([

    md("# Terminology enrichment: adding derived codings with provenance\n\n"
       "> **STATUS: RUNNABLE.** runnable: the enrichment contract in `fhir4ds.enrichment` "
        "and the reference workflow's synthetic terminology fixture are merged. The real command, `fhir4ds enrich "
        "run`, runs in the last section wherever the terminology service `medterm4ds` 0.0.18 or later is "
        "importable; where it is not, that section says what to install and stops without failing. This is the "
        "one notebook whose install cell adds the `[terminology]` extra, which carries that service."),
    md("## Before you run\n\n"
       "* **Purpose.** see what terminology enrichment promises and how each promise is kept: a source coding is "
       "never modified; a derived coding is added only for an answer that says it is automatic; everything else "
       "is left for a person to review; a second run adds nothing; one malformed answer leaves every resource "
        "byte-identical. Then run the real command, `fhir4ds enrich run`, end to end on the package's synthetic "
        "terminology database and check what it writes against the command's contract, its own input and the rules "
        "the hand-written database was designed around; the outcomes it reports are printed, not asserted.\n"
        "* **Expected runtime.** about five seconds after the install cell: `scripts/run_notebooks.py` measured 2.7 s "
        "for the whole notebook on Python 3.11 / DuckDB 2.0.1 and 3.6 s on Python 3.10 / DuckDB 1.5.6 (WSL2, "
        "medterm4ds 0.0.18 from PyPI); sections 1 to 4 take under 0.3 s and the real-command section "
        "about 1 to 2 s, three command invocations of under a second each\n"
       "* **Data origin and citation.** " + ORIGIN_SYNTHETIC_TERMS + "\n"
        "* **Installation.** the next cell installs the exact released version `" + PIN + "` with its "
        "`[measures,terminology]` extras. This is the one notebook that installs `[terminology]`: its last section "
        "runs the real command, which needs the terminology service `medterm4ds` 0.0.18 or later (on PyPI since "
        "2026-12-28). The section still checks for that service first, so on an environment without it the section "
        "prints the command to install and stops without failing. Every earlier section needs no service.\n"
        "* **Expected result.** fifteen source codings survive unchanged; six derived codings are added, one per "
        "resource whose authored outcome is automatic, each carrying its provenance; with candidates-only answers "
        "nothing is added; a second application adds nothing; every malformed answer is refused with the "
        "resources unchanged. Where the terminology service is installed, `fhir4ds enrich run` on eleven "
        "synthetic codings exits 0, writes exactly four files, leaves every source coding unchanged, appends one "
        "derived coding per automatic answer, and a second run on its own output applies nothing and writes "
        "byte-identical resources. Which answers are automatic is printed, not asserted: the fixture's table of "
        "outcomes was measured on this hand-written database when the fixture was made, so it is not an "
        "expectation. Four derivable rows are asserted with the rule and the rows that make them derivable."),
    # This notebook alone installs the terminology extra: its last section runs the real command.
    code(f'%pip install -q "fhir4ds-v2[measures,terminology]=={PIN}"'),

    md("## 1. The synthetic fixture and its authored outcomes\n\n"
       "Each case is one source coding and the answer its authors expect for it. The outcome decides what may "
       "happen to the resource:\n\n"
       "| outcome | resource |\n|---|---|\n"
       "| `auto_enriched` | one derived coding appended per target |\n"
       "| `candidate`, `unresolved`, `inactive`, `ambiguous`, `invalid_code` | nothing; a finding for review |\n"
       "| `validated` | nothing |\n\n"
       "The fixture deliberately repeats one coding, spells an ICD-10-CM code the way a claims feed does "
       "(`E119`), declares an old version, and uses a code system that does not exist. The counts below are the "
       "ones the fixture's own write-up records."),
    colab_note(False),
    colab_setup(False),
    bootstrap(),
    code("import collections, copy, json, sys, time\n"
         "from dataclasses import replace\n"
         "started = time.perf_counter()\n"
         "workflows = repo_path('examples', 'reference-workflows')\n"
         "sys.path.insert(0, str(workflows))   # the reference workflow is not in the package: this needs a clone\n"
         "from rt_c import enrichment as fixture\n"
         "\n"
         "from fhir4ds.enrichment import EnrichmentContractError, apply_enrichment, compare_runs, parse_result\n"
         "from fhir4ds.enrichment.precision import measure\n"
         "from fhir4ds.enrichment.normalize import PolicyError, lookup_code, validate_policy\n"
         "\n"
         "cases = fixture.CASES\n"
         "for case in cases:\n"
         "    print(f\"{case.id:16} {case.code:16} -> {case.outcome:13} {case.target[1] if case.target else ''}\")\n"
         "# rt_c/ENRICHMENT.md, \"Fixture truth and outputs\": the oracle covers 15 occurrences, 14 distinct authored\n"
         "# system/code/version tuples and 13 normalized lookup keys; six automatic additions are expected.\n"
         "assert len(cases) == 15\n"
         "assert len({(case.system, case.code, case.version) for case in cases}) == 14\n"
         "assert len({(case.system, lookup_code(case.system, case.code), case.version) for case in cases}) == 13\n"
         "assert sum(bool(case.target) for case in cases) == 6\n"
         "print(f'{time.perf_counter() - started:.1f} s')"),

    md("## 2. Applying a response through the public `apply_enrichment`\n\n"
       "`apply_enrichment(resources, results)` is the consumer side of the contract. It takes one validated "
       "answer per collected coding, applies the automatic ones **in place** and returns the run record. An "
       "answer carries the outcome, each target with its relationship and provenance, the terminology release, "
       "the contract version and the policy digest. With `normalize_formats=True` an answer is matched by the "
       "vocabulary's own spelling of the code, which is how `E119` and `E11.9` become one question.\n\n"
       "No service produced the answers here: they are written from the fixture. The reference workflow's "
       "independent check (`fixture_score`) therefore reads the RESOURCES, not the run's own statement: is the "
       "source coding preserved, was exactly the expected coding added, does it carry the provenance."),
    code("VOCAB = {'http://snomed.info/sct': 'SNOMEDCT_US',\n"
         "        'http://www.nlm.nih.gov/research/umls/rxnorm': 'RXNORM'}\n"
         "\n"
         "def answer(case):\n"
         "    \"\"\"One contract answer, authored from the fixture's expectation for ``case``.\"\"\"\n"
         "    targets = []\n"
         "    if case.target:\n"
         "        targets.append({'source': VOCAB[case.target[0]], 'code': case.target[1], 'system_uri': case.target[0],\n"
         "                        'relationship': 'equivalent', 'fhir_equivalence': 'equivalent',\n"
         "                        'provenance': {'strategy': 'fixture', 'steps': [{'op': 'authored-fixture'}]}})\n"
         "    return {'input': {'system': case.system, 'code': lookup_code(case.system, case.code),\n"
         "                      'declared_source_version': case.version},\n"
         "            'outcome': case.outcome, 'lookup': case.lookup, 'canonical_display': 'authored fixture',\n"
         "            'targets': targets, 'terminology_release': 'fixture', 'contract_version': '1.0.0',\n"
         "            'findings': [], 'policy_digest': 'fixture'}\n"
         "\n"
         "def batch(cases):\n"
         "    \"\"\"One answer per distinct lookup key: that is what a service is asked for.\"\"\"\n"
         "    seen, answers = set(), []\n"
         "    for case in cases:\n"
         "        key = (case.system, lookup_code(case.system, case.code), case.version)\n"
         "        if key not in seen:\n"
         "            seen.add(key)\n"
         "            answers.append(parse_result(answer(case)))\n"
         "    return answers\n"
         "\n"
         "resources = [case.resource() for case in cases]\n"
         "run = apply_enrichment(resources, batch(cases), normalize_formats=True)\n"
         "record = run.to_dict()\n"
         "print('counters:', record['counters']['codings'], 'codings,', record['counters']['applied'], 'applied')\n"
         "print('by outcome:', record['counters']['by_outcome'])\n"
         "rows = fixture.fixture_score(cases, record, resources)\n"
         "CHECKS = ('source_preserved', 'entry_count_agrees', 'resource_count_agrees', 'outcome_agrees',\n"
         "          'proposals_agree', 'provenance_agrees', 'location_agrees', 'lookup_agrees')\n"
         "for row in rows:\n"
         "    print(f\"  {row['id']:16} {row['actual_outcome']:13} added {row['actual_added']}  \"\n"
         "          f\"{'ok' if all(row[key] for key in CHECKS) else 'DISAGREES'}\")\n"
         "print('additions: tp', sum(row['tp'] for row in rows), 'fp', sum(row['fp'] for row in rows),\n"
         "      'fn', sum(row['fn'] for row in rows))\n"
         "assert [row['id'] for row in rows if not all(row[key] for key in CHECKS)] == []\n"
         "assert record['counters']['applied'] == 6\n"
         "assert [row['actual_added'] for row in rows] == [int(bool(case.target)) for case in cases]\n"
         "assert all(row['tp'] == int(bool(case.target)) and row['fp'] == 0 and row['fn'] == 0\n"
         "           for row, case in zip(rows, cases))\n"
         "\n"
         "source, derived = resources[0]['code']['coding']\n"
         "assert source == {'system': cases[0].system, 'code': cases[0].code, 'display': 'authored fixture'}\n"
         "assert (derived['system'], derived['code']) == cases[0].target and derived['userSelected'] is False\n"
         "provenance = {item['url']: next(value for key, value in item.items() if key.startswith('value'))\n"
         "              for ext in derived['extension'] if ext['url'].endswith('/terminology-enrichment')\n"
         "              for item in ext['extension']}\n"
         "print('provenance on the derived coding of', cases[0].id + ':',\n"
         "      {key: value for key, value in provenance.items() if key in ('source-system', 'source-code',\n"
         "                                                                 'terminology-release', 'policy-digest')})\n"
         "assert provenance['source-system'] == cases[0].system and provenance['source-code'] == cases[0].code\n"
         "assert provenance['terminology-release'] == record['terminology_release']\n"
         "print(f'{time.perf_counter() - started:.1f} s')"),
    code("expectations = {}\n"
         "for case in cases:\n"
         "    if case.version:\n"
         "        continue   # this key format carries no version: the versioned case is covered by the check above\n"
         "    expected = {'outcome': case.outcome}\n"
         "    if case.target:\n"
         "        expected['target'] = [VOCAB[case.target[0]], case.target[1]]\n"
         "    expectations[f'{case.system}|{case.code}'] = expected\n"
         "scores = measure(run, expectations)   # the public scorer: numbers per vocabulary pair, not a gate\n"
         "for pair, score in scores.items():\n"
         "    print(f\"{pair.rsplit('/', 1)[-1]:36} expected {score['expected']:2}  unique {score['unique']}\")\n"
         "# authored: every expected automatic answer is delivered with exactly its target and nothing else is\n"
         "# automatic, so precision and coverage are 1 on both mapping pairs\n"
         "mapping_pairs = [score for score in scores.values() if score['expected_auto']]\n"
         "assert len(mapping_pairs) == 2 and sum(score['expected_auto'] for score in mapping_pairs) == 4\n"
         "for score in mapping_pairs:\n"
         "    assert score['unique']['precision'] == 1.0 and score['unique']['coverage'] == 1.0\n"
         "    assert score['occurrences']['precision'] == 1.0 and score['occurrences']['coverage'] == 1.0\n"
         "print(f'{time.perf_counter() - started:.1f} s')"),

    md("## 3. What is kept apart: candidate, unresolved, invalid\n\n"
       "A policy says which vocabulary pairs may be automatic. It is data, validated by the public "
       "`validate_policy`, and strict on purpose: an unknown key is a misspelled safety knob, and falling back to "
       "the default would silently allow automatic mapping again.\n\n"
       "Under the fixture's candidates-only policy the same six lookups come back as `candidate`: the targets "
       "are proposed in the run record and nothing is written to a resource. The outcomes that are not automatic "
       "(`unresolved`, `inactive`, `ambiguous`, `invalid_code`) never touch a resource either, and the public "
       "`compare_runs` tells the two runs apart."),
    code("policy = fixture.CANDIDATE_POLICY\n"
         "print(json.dumps(policy))\n"
         "assert validate_policy(policy) is None\n"
         "for broken in ({'catalogue': [dict(policy['catalogue'][0], automatic_max_target=1)]},\n"
         "               {'catalogue': [dict(policy['catalogue'][0], mode='auto')]},\n"
         "               {'automatic_max_targets': 0}):\n"
         "    try:\n"
         "        validate_policy(broken)\n"
         "    except PolicyError as error:\n"
         "        print('refused:', error)\n"
         "    else:\n"
         "        raise AssertionError(f'{broken} was accepted')\n"
         "print(f'{time.perf_counter() - started:.1f} s')"),
    code("review = [case.resource() for case in cases]\n"
         "candidate_cases = tuple(replace(case, outcome='candidate') if case.target else case for case in cases)\n"
         "candidate_run = apply_enrichment(review, batch(candidate_cases), normalize_formats=True)\n"
         "candidate_record = candidate_run.to_dict()\n"
         "review_rows = fixture.fixture_score(cases, candidate_record, review, candidate=True)\n"
         "print('by outcome:', candidate_record['counters']['by_outcome'])\n"
         "print('codings per resource:', sorted({len(r['code']['coding']) for r in review}))\n"
         "entry = next(e for e in candidate_record['entries'] if e['resource_ref'] == 'Condition/icd')\n"
         "print('a proposal:', entry['outcome'], [(t['source'], t['code']) for t in entry['targets']])\n"
         "assert candidate_record['counters']['applied'] == 0\n"
         "assert candidate_record['counters']['by_outcome']['candidate'] == 6\n"
         "assert [row['id'] for row in review_rows\n"
         "        if not (row['outcome_agrees'] and row['proposals_agree'] and row['source_preserved'])] == []\n"
         "NOT_AUTOMATIC = ('unresolved', 'inactive', 'ambiguous', 'invalid_code')\n"
         "kept = collections.Counter(e['outcome'] for e in record['entries'] if e['outcome'] in NOT_AUTOMATIC)\n"
         "print('nothing is written for:', dict(kept))\n"
         "assert sum(kept.values()) == sum(case.outcome in NOT_AUTOMATIC for case in cases)\n"
         "assert all(row['actual_added'] == 0 for row, case in zip(rows, cases) if case.outcome in NOT_AUTOMATIC)\n"
         "change = compare_runs(run, candidate_run)\n"
         "print('public compare_runs, automatic -> candidates-only:', change['totals'])\n"
         "assert change['totals']['no_longer_resolved'] == 6 and change['totals']['unchanged'] == 9\n"
         "print(f'{time.perf_counter() - started:.1f} s')"),

    md("## 4. Idempotency and atomicity\n\n"
       "Applying the same answers to the already enriched resources adds nothing: a derived coding is recognised "
       "by its release and policy digest, so a terminology change would appear as a second, distinguishable "
       "coding rather than a silent rewrite.\n\n"
       "Every answer is validated before anything is written. The reference workflow's `response_atomicity` "
       "sends seven malformed batches to the public `apply_enrichment`: a missing answer, a duplicate, an answer "
       "nobody asked for, two releases, two policy digests, an automatic answer whose relationship is outside the "
       "automatic set, and a malformed answer late in the batch. Each must be refused with a specific reason and "
       "leave the resources byte-identical. The same function checks that two identical source codings in one "
       "CodeableConcept give one derived coding, not two."),
    code("enriched = copy.deepcopy(resources)\n"
         "second = apply_enrichment(resources, batch(cases), normalize_formats=True)\n"
         "print('second application applied:', second.to_dict()['counters']['applied'])\n"
         "assert second.to_dict()['counters']['applied'] == 0\n"
         "assert resources == enriched\n"
         "assert compare_runs(run, second)['totals']['unchanged'] == 15\n"
         "print(f'{time.perf_counter() - started:.1f} s')"),
    code("probes = fixture.response_atomicity()\n"
         "for name, probe in probes.items():\n"
         "    if name == 'duplicate-source-coding':\n"
         "        print(name, probe)\n"
         "    else:\n"
         "        print(f\"{name:32} refused={probe['refused']} unchanged={probe['unchanged']}  {probe['message'][:66]}\")\n"
         "REFUSALS = ('missing', 'duplicate', 'unrequested', 'mixed-release', 'mixed-policy',\n"
         "            'unsafe-automatic-relationship', 'malformed-late')\n"
         "assert all(probes[name]['refused'] and probes[name]['unchanged'] and probes[name]['specific_refusal']\n"
         "           for name in REFUSALS) and len(probes) == len(REFUSALS) + 1\n"
         "# rt_c/ENRICHMENT.md (AMUX-347): one derived coding on the first application, none on the second, and\n"
         "# both source codings survive.\n"
         "assert probes['duplicate-source-coding'] == {'first_added': 1, 'second_added': 0, 'sources_preserved': True,\n"
         "                                             'unchanged': True, 'target_count': 1}\n"
         "\n"
         "scratch = [case.resource() for case in cases]\n"
         "authored = copy.deepcopy(scratch)\n"
         "late = [item.to_dict() for item in batch(cases)]\n"
         "late[-1]['outcome'] = 'not-an-outcome'          # malformed, and LAST in the batch\n"
         "try:\n"
         "    apply_enrichment(scratch, (parse_result(item) for item in late), normalize_formats=True)\n"
         "except EnrichmentContractError as error:\n"
         "    print('late malformed answer:', error)\n"
         "else:\n"
         "    raise AssertionError('a malformed answer was accepted')\n"
         "assert scratch == authored\n"
         "print(f'{time.perf_counter() - started:.1f} s after the install cell')"),

    md("## 5. The real command: `fhir4ds enrich run`\n\n"
       "**Precondition.** This section needs the terminology service `medterm4ds` 0.0.18 or later, which this "
       "notebook's install cell installs through the `[terminology]` extra (medterm4ds 0.0.18 is on PyPI since "
       "2026-12-28). The next cell checks anyway: where the service is importable, the real command runs; where it "
       "is not (the install did not succeed, or the extra was removed), this section prints what to install, "
       "`pip install \"fhir4ds-v2[terminology]>=0.0.33\"`, and stops without failing the notebook. Nothing is "
       "installed here.\n\n"
       "No service was involved in sections 1 to 4: every answer there was written from the reference workflow's "
       "fixture. Here a service answers. The input is eleven invented codings and the terminology is a synthetic "
       "database that the package's own test fixture builds from hand-written rows: no licensed content, no "
       "network.\n\n"
       "**What is asserted and what is only shown.** The fixture's docstring carries a table of outcomes "
       "(`fhir4ds/enrichment/tests/terminology_fixture.py`), but that table is not an authored expectation: its own "
       "header says the outcomes were *measured* on this hand-written database when the fixture was made. So this "
       "section asserts only what does not rest on that table:\n\n"
       "* the command's contract (exit code, exactly four files, sources never modified, one derived coding per "
       "automatic answer, a second run applies nothing, a database that is not a terminology database is refused);\n"
       "* counts that follow from the input this notebook writes itself;\n"
       "* invariants (every outcome is in the contract's closed set, the appended codings are exactly the "
       "automatic targets, every finding carries its rule's severity);\n"
       "* four rows that can be DERIVED from the hand-written atoms by a rule in medterm4ds 0.0.18, each asserted "
       "with the rule and the rows cited.\n\n"
       "Everything else the run reports (outcome counts, the `validated` outcome, the target of one NDC, the "
       "ConceptMap's contents and order) is printed as a measurement of this run and not asserted."),
    code("import importlib.metadata, importlib.util, os, re, stat, subprocess, tempfile\n"
         "from pathlib import Path\n"
         "\n"
         "def terminology_service_version():\n"
         "    \"\"\"The installed medterm4ds version when it carries the enrichment service, else None.\"\"\"\n"
         "    try:\n"
         "        text = importlib.metadata.version('medterm4ds')\n"
         "    except importlib.metadata.PackageNotFoundError:\n"
         "        return None\n"
         "    try:\n"
         "        spec = importlib.util.find_spec('medterm4ds')   # the parent only: importing it loads the ML stack\n"
         "    except ImportError:\n"
         "        return None\n"
         "    if spec is None or not spec.submodule_search_locations:\n"
         "        return None\n"
         "    service = Path(next(iter(spec.submodule_search_locations)), 'services', 'enrichment.py')\n"
         "    numbers = re.match(r'(\\d+)\\.(\\d+)\\.(\\d+)', text)\n"
         "    if not service.is_file() or numbers is None or tuple(map(int, numbers.groups())) < (0, 0, 18):\n"
         "        return None   # the service exists in medterm4ds 0.0.18 or later\n"
         "    return text\n"
         "\n"
         "SERVICE = terminology_service_version()\n"
         "NEEDED = ('pip install \"fhir4ds-v2[terminology]>=0.0.33\"'\n"
         "          ' (available once medterm4ds 0.0.18 is on PyPI)')\n"
         "if SERVICE is None:\n"
         "    print(f'SECTION 5 NOT RUN: `fhir4ds enrich run` needs the terminology service medterm4ds 0.0.18 or later.\\n'\n"
         "          f'To run it: {NEEDED}')\n"
         "else:\n"
         "    print('terminology service medterm4ds', SERVICE, 'is importable: the real command will run')"),
    code("import json, sys, time\n"
         "# The INPUT this notebook authors: (resource type, id, coding location, system URI, code). The codes are\n"
         "# the ones the fixture's hand-written rows were designed around (fhir4ds/enrichment/tests/terminology_fixture.py).\n"
         "ICD = 'http://hl7.org/fhir/sid/icd-10-cm'\n"
         "NDC = 'http://hl7.org/fhir/sid/ndc'\n"
         "CPT = 'http://www.ama-assn.org/go/cpt'\n"
         "HCPCS = 'http://www.cms.gov/Medicare/Coding/HCPCSReleaseCodeSets'\n"
         "RXNORM_URL = 'http://www.nlm.nih.gov/research/umls/rxnorm'\n"
         "ITEM = 'item[{}].productOrService'\n"
         "INPUT = [\n"
         "    ('Condition', 'c1', 'code', ICD, 'E11.9'),\n"
         "    ('Condition', 'c2', 'code', ICD, 'I21.9'),\n"
         "    ('Condition', 'c3', 'code', ICD, 'I21.4'),\n"
         "    ('Condition', 'c4', 'code', ICD, 'Z99.999'),\n"
         "    ('Condition', 'c5', 'code', ICD, 'E119'),            # the undotted claims spelling of E11.9\n"
         "    ('ExplanationOfBenefit', 'e1', ITEM.format(0), CPT, '99213'),\n"
         "    ('ExplanationOfBenefit', 'e1', ITEM.format(1), CPT, '99214'),\n"
         "    ('ExplanationOfBenefit', 'e1', ITEM.format(2), HCPCS, 'G0008'),\n"
         "    ('MedicationRequest', 'm1', 'medicationCodeableConcept', NDC, '00093-7267-10'),\n"
         "    ('MedicationRequest', 'm2', 'medicationCodeableConcept', NDC, '00173-0681-10'),\n"
         "    ('MedicationRequest', 'm3', 'medicationCodeableConcept', NDC, '99999-9999-99'),\n"
         "]\n"
         "SOURCE = {(f'{rtype}/{rid}', code) for rtype, rid, _where, _system, code in INPUT}   # one question per coding\n"
         "FILES = ['enriched.ndjson', 'enrichment_run.json', 'conceptmap.json', 'findings.json']   # fhir4ds/enrichment/cli.py:14, its order\n"
         "\n"
         "def resources_of(rows):\n"
         "    \"\"\"One FHIR resource per (type, id), each coding where the input puts it.\"\"\"\n"
         "    made = {}\n"
         "    for rtype, rid, where, system, code in rows:\n"
         "        resource = made.setdefault((rtype, rid), {'resourceType': rtype, 'id': rid})\n"
         "        concept = {'coding': [{'system': system, 'code': code}]}\n"
         "        if '[' in where:\n"
         "            resource.setdefault('item', []).append({'productOrService': concept})\n"
         "        else:\n"
         "            resource[where] = concept\n"
         "    return [resource for _key, resource in sorted(made.items())]\n"
         "\n"
         "def concept_at(resource, where):\n"
         "    if '[' in where:\n"
         "        head, rest = where.split('[', 1)\n"
         "        index, field = rest.split('].', 1)\n"
         "        return resource[head][int(index)][field]\n"
         "    return resource[where]\n"
         "\n"
         "def enrich_run(source, out, *extra):\n"
         "    \"\"\"The public command, as a user types it.\"\"\"\n"
         "    return subprocess.run([sys.executable, '-m', 'fhir4ds.cli', 'enrich', 'run', '--input', str(source),\n"
         "                           '--terminology-db', str(terminology), '--out', str(out), *extra],\n"
         "                          capture_output=True, text=True)\n"
         "\n"
         "if SERVICE is None:\n"
         "    print(f'SECTION 5 NOT RUN: {NEEDED}')\n"
         "else:\n"
         "    from fhir4ds.enrichment.tests import terminology_fixture\n"
         "    # a FRESH directory per execution: a rerun can never read an earlier run's artifacts\n"
         "    real = Path(tempfile.mkdtemp(prefix='enrich-run-'))\n"
         "    terminology = terminology_fixture.build_terminology_db(real / 'terminology.duckdb')\n"
         "    source = real / 'in.ndjson'\n"
         "    authored = resources_of(INPUT)\n"
         "    source.write_text(''.join(json.dumps(r) + '\\n' for r in authored), encoding='utf-8')\n"
         "    out = real / 'out'\n"
         "    clock = time.perf_counter()\n"
         "    proc = enrich_run(source, out)\n"
         "    print('fhir4ds enrich run --input in.ndjson --terminology-db terminology.duckdb --out out')\n"
         "    print('exit', proc.returncode, f'{time.perf_counter() - clock:.1f} s; work directory {real}')\n"
         "    print(proc.stdout)\n"
         "    # contract: exit 0, exactly the four artifacts, no other file (fhir4ds/enrichment/cli.py:14, :184-196)\n"
         "    assert proc.returncode == 0, proc.stderr[-800:]\n"
         "    assert sorted(path.name for path in out.iterdir()) == sorted(FILES) and len(list(out.iterdir())) == 4\n"
         "    summary = json.loads(proc.stdout)\n"
         "    assert summary['files'] == FILES\n"
         "    # follows from the input: every source coding of the input is one question\n"
         "    # (fhir4ds/enrichment/collect.py: 'Every source coding under the catalogue, in resource order')\n"
         "    assert summary['codings'] == len(INPUT) == len(SOURCE) == 11\n"
         "    print('reported (a measurement of this run, not asserted): applied', summary['applied'],\n"
         "          '| by outcome', summary['by_outcome'])\n"
         "    print(f'{time.perf_counter() - started:.1f} s after the install cell')"),
    code("if SERVICE is None:\n"
         "    print(f'SECTION 5 NOT RUN: {NEEDED}')\n"
         "else:\n"
         "    from fhir4ds.enrichment.contract import OUTCOMES\n"
         "    from fhir4ds.enrichment.findings import CLAIMS_SEVERITY\n"
         "    run = json.loads((out / 'enrichment_run.json').read_text(encoding='utf-8'))\n"
         "    enriched = [json.loads(line) for line in (out / 'enriched.ndjson').read_text(encoding='utf-8').splitlines()]\n"
         "    conceptmap = json.loads((out / 'conceptmap.json').read_text(encoding='utf-8'))\n"
         "    findings = json.loads((out / 'findings.json').read_text(encoding='utf-8'))['findings']\n"
         "    entries = run['entries']\n"
         "    by_code = {(entry['resource_ref'], entry['code']): entry for entry in entries}\n"
         "    targets_of = lambda entry: {(t['code'], t['system_uri']) for t in entry['targets']}   # noqa: E731\n"
         "\n"
         "    for (ref, code) in sorted(SOURCE):\n"
         "        entry = by_code[(ref, code)]\n"
         "        print(f\"{ref:24} {code:14} {entry['outcome']:13} targets {sorted(targets_of(entry))}\")\n"
         "\n"
         "    # -- invariants and the contract -------------------------------------------------------\n"
         "    # one entry per source coding of the input (fhir4ds/enrichment/collect.py: every source coding, in\n"
         "    # resource order); every outcome is in the contract's closed set (fhir4ds/enrichment/contract.py:21-32)\n"
         "    assert set(by_code) == SOURCE and len(entries) == len(SOURCE)\n"
         "    assert {entry['outcome'] for entry in entries} <= OUTCOMES\n"
         "    assert run['contract_version'] == '1.0.0'   # fhir4ds/enrichment/AGENTS.md: 'refuses an unknown contract_version'\n"
         "    # sources never modified, reordered or removed; only auto_enriched appends (fhir4ds/enrichment/AGENTS.md,\n"
         "    # 'Authored codings are never modified ...')\n"
         "    assert [r['id'] for r in enriched] == [r['id'] for r in authored]   # input order (cli.py:187)\n"
         "    appended = set()\n"
         "    for resource in enriched:\n"
         "        for rtype, rid, where, system, code in INPUT:\n"
         "            if rid != resource['id']:\n"
         "                continue\n"
         "            codings = concept_at(resource, where)['coding']\n"
         "            print(rid, where, [(c['system'].rsplit('/', 1)[-1], c['code']) for c in codings])\n"
         "            entry = by_code[(f'{rtype}/{rid}', code)]\n"
         "            assert codings[0] == {'system': system, 'code': code}\n"
         "            assert [(c['system'], c['code']) for c in codings[1:]] == sorted((system, code) for code, system in targets_of(entry))\n"
         "            assert len(codings) == (2 if entry['outcome'] == 'auto_enriched' else 1)\n"
         "            assert all(c.get('userSelected') is False for c in codings[1:])   # provenance.py: the appended Coding\n"
         "            appended |= {(rid, c['system'], c['code']) for c in codings[1:]}\n"
         "    # the appended codings are exactly the automatic answers' targets\n"
         "    automatic = {(ref.rsplit('/', 1)[1], code, system) for (ref, _code), entry in by_code.items()\n"
         "                 if entry['outcome'] == 'auto_enriched' for code, system in targets_of(entry)}\n"
         "    automatic = {(rid, system, code) for rid, code, system in automatic}\n"
         "    assert appended == automatic\n"
         "    assert run['counters']['applied'] == len(appended)\n"
         "    # every finding carries the severity its rule is mapped to (fhir4ds/enrichment/findings.py:26-34)\n"
         "    assert findings and all(f['severity'] == CLAIMS_SEVERITY[f['rule']] for f in findings)\n"
         "    # every artifact is created private (test_enrichment_engine.py:585-602)\n"
         "    assert all(stat.S_IMODE((out / name).stat().st_mode) == 0o600 for name in FILES)\n"
         "\n"
         "    # -- derivable from the hand-written atoms by a rule of medterm4ds 0.0.18 (medterm4ds/ in the wheel) ----\n"
         "    # 1. inactive. medterm4ds/services/enrichment.py:535-536: a resolution whose status is 'historical' is\n"
         "    #    inactive; medterm4ds/engines/duckdb/resolution.py:195-196: an atom with SUPPRESS 'O' resolves\n"
         "    #    'historical'. Rows: terminology_fixture.py:77-85 (I21.4, SUPPRESS O) and :86 (CPT 99213, SUPPRESS O).\n"
         "    assert {code for (_ref, code), entry in by_code.items() if entry['outcome'] == 'inactive'} \\\n"
         "        == {'I21.4', '99213'}\n"
         "    # 2. unresolved. enrichment.py:548-554: no target and no code info is unresolved; resolution.py:95-101:\n"
         "    #    a code with no atom is not_found. Rows: none of terminology_fixture.py:49-119 names Z99.999, G0008\n"
         "    #    or 99999-9999-99.\n"
         "    assert {code for (_ref, code), entry in by_code.items() if entry['outcome'] == 'unresolved'} \\\n"
         "        == {'Z99.999', 'G0008', '99999-9999-99'}\n"
         "    # 3. same CUI. medterm4ds/engines/duckdb/_mixins/_MappingOps.py:92: code mappings are 'same-CUI active\n"
         "    #    target mappings'. Rows: terminology_fixture.py:50-67, SNOMEDCT_US 44054006 and ICD10CM E11.9 share\n"
         "    #    C0014674, and no other SNOMEDCT_US atom exists. E119 is asked for as E11.9 (fhir4ds/enrichment/\n"
         "    #    normalize.py:41-44; test_enrichment_engine.py:187-208), so it is the same question.\n"
         "    assert targets_of(by_code[('Condition/c1', 'E11.9')]) == {('44054006', 'http://snomed.info/sct')}\n"
         "    assert targets_of(by_code[('Condition/c5', 'E119')]) == targets_of(by_code[('Condition/c1', 'E11.9')])\n"
         "    assert by_code[('Condition/c5', 'E119')]['lookup_code'] == 'E11.9'\n"
         "    # 4. an NDC attribute gives the RxNorm target. enrichment.py:580-590: NDC->RXNORM is the resolution when\n"
         "    #    its status is ndc_resolved; resolution.py:308-310: one distinct RxNorm CODE among the mrsat rows of\n"
         "    #    the NDC resolves to it; enrichment.py:160 makes the pair automatic and :327 the relationship\n"
         "    #    'equivalent by contract'. Rows: terminology_fixture.py:88 and :115 (RXNORM 6809 carries the 11-digit\n"
         "    #    NDC 00093726710 of 00093-7267-10; no other row does).\n"
         "    metformin = by_code[('MedicationRequest/m1', '00093-7267-10')]\n"
         "    assert metformin['outcome'] == 'auto_enriched' and targets_of(metformin) == {('6809', RXNORM_URL)}\n"
         "\n"
         "    # -- measurements of this run: printed, not asserted ------------------------------------\n"
         "    print('measured, not asserted: validated codings', sorted(code for (_r, code), e in by_code.items() if e['outcome'] == 'validated'))\n"
         "    print('measured, not asserted: NDC 00173-0681-10 ->', by_code[('MedicationRequest/m2', '00173-0681-10')]['outcome'],\n"
         "          sorted(targets_of(by_code[('MedicationRequest/m2', '00173-0681-10')])))\n"
         "    print('measured, not asserted: the lookup of E11.9', by_code[('Condition/c1', 'E11.9')]['lookup_code'],\n"
         "          '| terminology release', run['terminology_release'], '| release verification', run['release_verification'])\n"
         "    groups = {(group['source'], group['target']): group['element'] for group in conceptmap['group']}\n"
         "    for pair, elements in sorted(groups.items()):\n"
         "        print('measured, not asserted: ConceptMap', tuple(p.rsplit('/', 1)[-1] for p in pair),\n"
         "              [(e['code'], [t['code'] for t in e['target']]) for e in elements])\n"
         "    print('measured, not asserted: findings', len(findings),\n"
         "          sorted((f['rule'], f['resource_ref'], f['code']) for f in findings))\n"
         "    print(f'{time.perf_counter() - started:.1f} s after the install cell')"),
    code("if SERVICE is None:\n"
         "    print(f'SECTION 5 NOT RUN: {NEEDED}')\n"
         "else:\n"
         "    # contract: the command's own output as input applies nothing and comes back byte-identical. The\n"
         "    # idempotency key is (system, code, release, policy digest) and codings that carry the enrichment\n"
         "    # extension are never re-submitted (fhir4ds/enrichment/AGENTS.md); test_enrichment_engine.py:146-155\n"
         "    again = enrich_run(out / 'enriched.ndjson', real / 'again')\n"
         "    print('second run, on enriched.ndjson: exit', again.returncode)\n"
         "    print(again.stdout)\n"
         "    second = json.loads(again.stdout)\n"
         "    assert again.returncode == 0 and second['applied'] == 0\n"
         "    assert second['codings'] == len(INPUT) == 11   # the derived codings are not asked for\n"
         "    assert (real / 'again' / 'enriched.ndjson').read_bytes() == (out / 'enriched.ndjson').read_bytes()\n"
         "    print('measured, not asserted: second run by outcome', second['by_outcome'])\n"
         "\n"
         "    # contract: a database that is not a terminology database is refused before anything is written\n"
         "    # (fhir4ds/enrichment/cli.py:70-83; test_enrichment_engine.py:486-508). It is invalid\n"
         "    # input, so the exit code is 2 - the code every fhir4ds command uses for invalid\n"
         "    # command-line or config input.\n"
         "    import duckdb\n"
         "    not_terminology = real / 'empty.duckdb'\n"
         "    duckdb.connect(str(not_terminology)).close()\n"
         "    refused = real / 'refused'\n"
         "    proc = subprocess.run([sys.executable, '-m', 'fhir4ds.cli', 'enrich', 'run', '--input', str(source),\n"
         "                           '--terminology-db', str(not_terminology), '--out', str(refused)],\n"
         "                          capture_output=True, text=True)\n"
         "    print('an empty DuckDB file as the terminology: exit', proc.returncode, '|', proc.stderr.strip().splitlines()[-1])\n"
         "    assert proc.returncode == 2 and 'is not a medterm4ds terminology database' in proc.stderr\n"
         "    assert not refused.exists()\n"
         "    print(f'{time.perf_counter() - started:.1f} s after the install cell')"),

    md("## What this does not show\n\n"
       "* **A real terminology release.** `fhir4ds enrich run` ran, but against a synthetic database of eleven "
       "hand-written rows, not a UMLS release: no licensed content was needed and nothing here says how the "
       "command performs on real vocabularies. The outcomes it produced on that database are shown, not asserted: "
       "the fixture's own table records them as measurements. Sections 1 to 4 use no service at all: each of their "
       "answers was written from the reference workflow's fixture.\n"
       "* **The service where it is not installed.** The last section checks for `medterm4ds` 0.0.18 or later and "
       "stops with the command to install it; this notebook's install cell installs that extra, so the real command "
       "does not run only where the install did not succeed or the extra was removed.\n"
       "* **`fhir4ds enrich compare` and `enrich measure` as commands**, and the reference workflow's own "
       "`compare_runs` numbers against a service run. The consumer-side scorer (`measure`) ran in section 2 on "
       "authored answers.\n"
       "* **The claims conversion's `--enrich` path**, and `findings.json` feeding the claims report.\n"
       "* **Matching strategies** beyond the identifier path (`search`, `umls_hierarchy`), the candidates a service "
       "gathers for review, a candidates-only policy through the command, and throughput.\n"
       "* **Accuracy against a reviewed terminology.** Both fixtures are invented: agreement with them shows that "
       "the service and its consumer keep their contract, not that any mapping is clinically right.\n"
       "* **A pip-only install:** both fixtures live in the repository (the package's own test fixture ships with "
       "the package, but the workflow's `rt_c.enrichment` does not), so this notebook runs from a clone."),
    PROVENANCE,
    ])



def build() -> dict[str, dict]:
    notebooks = {
        "claims-to-fhir": claims_to_fhir(),
        "clinical-test-generation": clinical_test_generation(),
        "reference-aco": reference_aco(),
        "terminology-enrichment": terminology_enrichment(),
        "data-quality-workloads": data_quality_workloads(),
    }
    return notebooks


def manifest() -> dict:
    paths = {name: f"docs/notebooks/{name}.ipynb" for name in EXISTING}
    paths.update({name: f"docs/notebooks/reference/{name}.ipynb" for name in list(RUNNABLE)})
    return {"existing": EXISTING, "runnable": list(RUNNABLE), "paths": paths, "pin": PIN,
            "known_defects": KNOWN_DEFECTS}


def write() -> None:
    for name, nb in build().items():
        path = OUT / f"{name}.ipynb"
        path.write_text(json.dumps(nb, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
    (OUT / "_notebooks.json").write_text(json.dumps(manifest(), indent=2) + "\n", encoding="utf-8")


def check() -> list[str]:
    problems = []
    for name, nb in build().items():
        on_disk = OUT / f"{name}.ipynb"
        if not on_disk.exists() or json.loads(on_disk.read_text(encoding="utf-8")) != nb:
            problems.append(f"{on_disk} differs from the generator; run scripts/build_reference_notebooks.py")
    if json.loads((OUT / "_notebooks.json").read_text(encoding="utf-8")) != manifest():
        problems.append("_notebooks.json differs from the generator")
    return problems


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args(argv)
    if args.check:
        problems = check()
        print("\n".join(problems) or "notebooks match the generator")
        return 1 if problems else 0
    write()
    print(f"wrote {len(RUNNABLE)} notebooks and _notebooks.json under {OUT}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
