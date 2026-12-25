#!/usr/bin/env python3
"""Generate the fhir4ds reference tutorial notebooks (RT-F, AMUX-339).

    python scripts/build_reference_notebooks.py [--check]

Every notebook is written from this one script so the shape is uniform: a status banner, the five
facts the plan requires up front, the install line with the exact released version, a bootstrap cell
that holds the text of ``docs/notebooks/reference/tutorial_data.py`` (inlined, never downloaded as
code), the body, a provenance cell and a "what this does not show" cell.

``--check`` exits non-zero when a committed notebook differs from what this script would write.

Phase 1: ``reference-aco``, ``terminology-enrichment`` and ``data-quality-workloads`` are SCAFFOLDS
(they wait on work that is not merged); ``claims-to-fhir`` and ``clinical-test-generation`` are
runnable drafts. No notebook asserts a measure result.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "docs" / "notebooks" / "reference"
HELPER = OUT / "tutorial_data.py"
PIN = "0.0.31"  # the released version every notebook installs (pyproject.toml on dev at the time of writing)

SCAFFOLDS = {
    "reference-aco": "waits on RT-A (PR #136) merged and re-verified, PR #140 and PR #141 merged, CMS130 being run "
                     "through the engine against its independently derived populations (it has not been yet), and "
                     "the release; nothing is asserted before that",
    "terminology-enrichment": "waits on a compatible released medterm4ds (the terminology extra pins <0.0.18 while "
                              "the service is on 0.0.18) and authorized terminology; runs only where that is installed",
    "data-quality-workloads": "waits on RT-A: rt_c takes RT-A's clinical bundles, its prepared gold.json and RT-B's "
                              "combined snapshot as input, none of which is on dev",
}
RUNNABLE = {
    "claims-to-fhir": "runnable draft: the RT-B claims workflow is merged; expected values come from "
                      "expected/synthea_v4_tutorial.json (derived from the source CSV by separate code)",
    "clinical-test-generation": "runnable draft: calls `fhir4ds testgen coverage` directly on the CMS125 official "
                                "seeds; asserts no measure result. The tutorial measure is CMS130 (US-Core 2025), but "
                                "testgen cannot yet run on it (FHIR4-197: it reads every .cql in an include directory "
                                "and does not resolve includes named by their qualified name)",
}
EXISTING = ["fhirpath", "cql", "viewdef", "dqm", "omop-mapping"]

# A registered PRODUCT defect that blocks one notebook on named DuckDB major versions. The runner
# reports that failure as BLOCKED with the card (never green), an entry past its review date covers
# nothing, and an entry whose notebook passes on a version it applies to is a PROBLEM.
KNOWN_DEFECTS = [
    {"notebook": "clinical-test-generation", "card": "FHIR4-182", "duckdb_major": [2], "review_by": "2027-01-31",
     "signature": "TransactionContext Error: Current transaction is aborted",
     "prefix": "fixture load failed:",
     "what": "fhir4ds testgen coverage: fixture load fails on DuckDB 2.x (passes on 1.5.x)"},
]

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
        "Claims to FHIR: the reference cohort's tabular claims", "DRAFT (runnable draft)", RUNNABLE["claims-to-fhir"],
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
        "Clinical test generation: which decisions do the official cases exercise?", "DRAFT (runnable draft)",
        RUNNABLE["clinical-test-generation"],
        "ask the public `fhir4ds testgen coverage` command which decisions of an official eCQM library the official "
        "test cases reach.",
        "one to three minutes after the install cell (12 seeds)",
        "The official qi-core-2025 eCQM content for CMS125 (Breast Cancer Screening), a git submodule of the "
        "repository; 66 authored test cases with no real patient in them.",
        "a coverage report for 12 official cases with no evaluation error and at least one decision point. "
        "It asserts NO measure result: no population, no count of patients in any population.")
    cells += [
        md("## 1. The official cases\n\nThe cases live in the content submodule. We count them with the standard "
           "library before anything is evaluated."),
        bootstrap(),
        code("measure_dir = repo_path('tests', 'data', 'ecqm-content-qicore-2025', 'input', 'tests', 'measure',\n"
             "                    'CMS125FHIRBreastCancerScreening')\n"
             "cases = sorted(p for p in measure_dir.iterdir() if p.is_dir())\n"
             "print(len(cases), 'official cases')\n"
             "assert len(cases) == 66\n"),
        md("## 2. Coverage\n\n`testgen coverage` evaluates each seed and reports which decision points the engine's "
           "audit evidence shows as reached. The measurement period is passed as a parameter (see below)."),
        code("import subprocess, sys, json\n"
             "cql = repo_path('tests', 'data', 'ecqm-content-qicore-2025', 'input', 'cql')\n"
             "valuesets = repo_path('tests', 'data', 'ecqm-content-qicore-2025', 'input', 'vocabulary', 'valueset')\n"
             "work = Path.cwd() / 'testgen-tutorial'\n"
             "work.mkdir(exist_ok=True)\n"
             "report_path = work / 'coverage.json'\n"
             "proc = subprocess.run([\n"
             "    sys.executable, '-m', 'fhir4ds.cli', 'testgen', 'coverage',\n"
             "    '--library', str(cql / 'CMS125FHIRBreastCancerScreening.cql'), '--include-dir', str(cql),\n"
             "    '--data', str(measure_dir), '--valueset', str(valuesets),\n"
             "    '--parameters', json.dumps({'Measurement Period': {'low': '2026-01-01T00:00:00.0', 'high': '2026-12-31T00:00:00.0',\n"
             "                                                     'lowClosed': True, 'highClosed': True}}),\n"
             "    '--populations', json.dumps({'Initial Population': 'Initial Population', 'Denominator': 'Denominator',\n"
             "                                 'Numerator': 'Numerator'}),\n"
             "    '--max-seeds', '12', '--out', str(report_path)], capture_output=True, text=True)\n"
             "print('exit', proc.returncode)\n"
             "assert proc.returncode == 0, proc.stderr[-800:]\n"
             "coverage = json.loads(report_path.read_text(encoding='utf-8'))\n"
             "header_ = coverage['header']\n"
             "print({k: header_[k] for k in ('decision_points', 'supported', 'exercised', 'patients_observed')})\n"
             "assert coverage['errors'] == []\n"
             "assert header_['patients_observed'] == 12\n"
             "assert header_['decision_points'] > 0\n"),
        md("## What this does not show\n\n"
           "* **A measure result.** Coverage counts decision points reached, not whether any patient is in a "
           "population. Nothing here says how a patient scores.\n"
           "* Generated candidate cases (`testgen generate` / `replay`): a candidate is only ever *observed*; "
           "nothing it produces is an expected result until a person reviews it.\n"
           "* The `--period-start` / `--period-end` flags: on this version `testgen coverage` builds the measurement "
           "period only from `--parameters` (FHIR4-174), which is why the period is passed that way here.\n"
           "* **The tutorial measure, CMS130.** Its US-Core 2025 library cannot be run through `testgen` yet: testgen "
           "reads every `.cql` file in an include directory (one is an official negative test fixture) and does not "
           "resolve includes that are named by their qualified name (FHIR4-197). That is why this notebook uses the "
           "CMS125 cases; it changes to CMS130 when that is fixed."),
        PROVENANCE,
    ]
    return notebook(cells)


def scaffold(name: str, title: str, purpose: str, runtime: str, origin: str, expected: str, sections: list[str]) -> dict:
    cells = header(title, "SCAFFOLD", SCAFFOLDS[name], purpose, runtime, origin, expected)
    cells += [bootstrap(),
              md("## Planned sections\n\n" + "\n".join(f"{i}. {text}" for i, text in enumerate(sections, start=1)) +
                 "\n\nNo section below this line runs yet. This notebook is finished only after the work it waits on "
                 "is merged and verified."),
              md("## What this does not show\n\nNothing is demonstrated yet: this is a scaffold."),
              PROVENANCE]
    return notebook(cells)


def build() -> dict[str, dict]:
    notebooks = {
        "claims-to-fhir": claims_to_fhir(),
        "clinical-test-generation": clinical_test_generation(),
        "reference-aco": scaffold(
            "reference-aco", "The reference ACO: from source data to a measure result",
            "run the reference workflow on the small shared cohort: clinical FHIR and tabular claims for the same "
            "synthetic patients, through ingestion, linkage, quality assessment and the CMS130 measure.",
            "to be measured", "the small shared reference cohort (RT-A), when it is on dev",
            "the CMS130 populations, compared with populations derived independently of the engine (to be measured)",
            ["The cohort and its manifest (RT-A)", "Claims ingestion and lifecycle (RT-B)",
             "Identity crosswalk and linkage (RT-B)", "Quality findings and terminology (RT-C)",
             "CMS130 through the engine against its gold (RT-D)"]),
        "terminology-enrichment": scaffold(
            "terminology-enrichment", "Terminology enrichment: adding derived codings with provenance",
            "enrich coded resources through the public `fhir4ds enrich` command, keep the source codings, and read "
            "what was derived and why.",
            "to be measured", "the synthetic terminology fixture of the reference workflow (no licensed content)",
            "mapping outcomes that agree with the fixture's authored ones",
            ["The synthetic fixture and its authored outcomes", "`enrich run`", "`enrich compare`", "`enrich measure`"]),
        "data-quality-workloads": scaffold(
            "data-quality-workloads", "Data quality against a workload's requirements",
            "extract what a measure requires, assess a snapshot against it, and read the quality findings with "
            "their effect on that workload.",
            "to be measured", "the small shared reference cohort (RT-A), when it is on dev",
            "requirement coverage and findings that agree with the authored gold",
            ["The workload contract", "Assessment of a snapshot", "Quality findings and workload relevance",
             "Replay of a proposed correction"]),
    }
    return notebooks


def manifest() -> dict:
    paths = {name: f"docs/notebooks/{name}.ipynb" for name in EXISTING}
    paths.update({name: f"docs/notebooks/reference/{name}.ipynb" for name in list(RUNNABLE) + list(SCAFFOLDS)})
    return {"existing": EXISTING, "runnable": list(RUNNABLE), "scaffolds": SCAFFOLDS, "paths": paths, "pin": PIN,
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
    print(f"wrote {len(RUNNABLE) + len(SCAFFOLDS)} notebooks and _notebooks.json under {OUT}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
