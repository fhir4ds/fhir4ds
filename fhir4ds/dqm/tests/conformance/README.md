# CQL Measure Conformance Runner

A unified infrastructure for executing eCQM measures against `fhir4ds` and comparing results with expected values from official FHIR test bundles.

## Quick Start

```bash
# Run all configured 2025 measures
python3 -m fhir4ds.dqm.tests.conformance --all

# Run a single measure
python3 -m fhir4ds.dqm.tests.conformance --measure CMS165 --verbose

# Run with custom output directory
python3 -m fhir4ds.dqm.tests.conformance --measure CMS165 --output ./my-results
```

## Command-Line Options

| Option | Short | Description |
|--------|-------|-------------|
| `--measure` | `-m` | Measure ID to run (e.g., CMS165) |
| `--all` | `-a` | Run all configured measures in the suite |
| `--suite` | | Content suite: '2025' (default) or '2026' |
| `--output` | `-o` | Output directory |
| `--sql-format` | | SQL formatting style: mozilla (default) or default |
| `--verbose` | `-v` | Print verbose output including generated SQL path |
| `--audit` | | Run with three-tier audit: full → population-only → non-audit |
| `--skip-errors` | | Continue past an error so the rest of the suite is measured. Never makes an error acceptable: a run in which a measure errored (or fell below 100% without a `KNOWN_FAILURES` entry) prints `BASELINE NOT OK` / `BASELINE REGRESSION` and exits 1 |
| `--allow-errors` | | Exploratory only, NOT a gate verdict: with an errored measure the verdict is `BASELINE OK WITH ERRORS (allowed by --allow-errors)` and the exit code is 0. A regression still exits 1. Implies `--skip-errors` |
| `--cell-digests` | | Also write the text rows a cell comparison uses (`results/<ID>.cells.json`) |

The verdict line, the SUMMARY block and `all_measures_summary.json` use one vocabulary:
`passed` (100 % or a `KNOWN_FAILURES` result), `failed` (ran, below 100 %, not declared),
`errored` (raised). In the JSON they are `passed`, `failed` / `failed_ids`, `errored` /
`errored_ids` (`regressions` / `regression_ids` are the older spelling of `failed`). Before
FHIR4-169 the JSON key `failed` counted ERRORS; that meaning is kept for one release after
0.0.31 as `legacy_failed_errors`, then removed in the next minor release. `errors_allowed: true` means `--allow-errors` was given
and the file is not a gate result. Without `--allow-errors` the run stops at the first error but still writes its artifacts: `verdict: "NOT OK"` or `"REGRESSION"`, `stopped_at` and `not_run_ids` replace whatever the previous run left.
A run of part of the suite (`--measure`, `--limit`) prints `(subset: N of M measures in <suite>)` in its verdict and records `subset` in the JSON; a `--measure` id that matches nothing exits 2. A measure that errored is recorded in `content_digests.json` under `errored`; `repeat_compare` refuses such a pair (exit 2) unless `--allow-errors` is given.

## Example: Running CMS165

```bash
python3 -m fhir4ds.dqm.tests.conformance --measure CMS165 --verbose
```

### Expected Output

```
Initializing database...
Loading test data for 1 measures...
  Loaded 425 patients, 425 resources in 0.97s
Loading valuesets...
  Loaded 711 valuesets, 45000 codes in 2.50s

Running 1 measures...

============================================================
Measure: CMS165 - Controlling High Blood Pressure
============================================================
Test cases: 68
  SQL written to: tests/output/sql/CMS165.sql

Results:
  Patients: 68
  Total time: 1523.5ms
  - Parse: 125.3ms
  - Translate: 1102.1ms
  - Execute: 296.1ms
  Patients/sec: 45

Accuracy: 95.6% (65/68)

Mismatches (3):
  - patient-abc123: {'Numerator': {'actual': True, 'expected': False}}
  - patient-def456: {'Denominator': {'actual': True, 'expected': False}}

Outputs:
  sql: tests/output/sql/CMS165.sql
  csv: tests/output/results/CMS165.csv
  stats: tests/output/stats/CMS165.json
```

## Content digests and repeat-compare (FHIR4-110)

Every run records WHAT it answered, not only whether it passed, so a second run of the same tree
can be compared cell by cell:

- `cli.py` prints `Content digest (N cells): normalised <sha> | exact <sha>` per measure and writes
  `content_digests.json` into the output directory (per measure: patients, cells and a digest per
  column). `stats/<ID>.json` carries the same content under `"content"`.
- `conformance/scripts/run_dqm.py` records the content under each measure in `dqm_report.json` and
  the suite digest under `_summary.content_digest`.
- Two digests per measure. **normalised** sorts patients, columns and list elements: compare this
  one across runs. **exact** keeps output order: it changes when only the row order changes.
- `--cell-digests` also writes the text rows a cell comparison reads (`results/<ID>.cells.json`).

To run measures twice on one tree and compare them (fresh process per run, no retries):

```bash
python3 -m fhir4ds.dqm.tests.conformance.repeat_compare \
    --suite us-core-2025 --measures CMS139 CMS68 --runs 2 --attempts 5 --cell-digests
```

Exit status 0: every pair agrees. 1: a pair moved (the columns and cells are printed; a
list-only difference that is the same multiset is reported as `order`). 2: a run failed or died.
Two runs that already exist can be compared with `--compare <dir-or-file> <dir-or-file>`.

## Architecture

The runner is integrated into the `fhir4ds.dqm` test suite:

```
fhir4ds/dqm/tests/conformance/
├── __init__.py         # Package exports
├── __main__.py         # Entry point for python -m
├── cli.py              # Command-line interface
├── config.py           # Measure configurations and path resolution
├── database.py         # DuckDB setup and data loading
├── runner.py           # CQL execution and timing
├── result_writer.py    # Output file generation
└── loader.py           # FHIR bundle parsing
```

### Data Flow

1.  **Initialization**: Creates DuckDB connection and registers UDFs (C++ or Python fallback).
2.  **Loading**: Parses FHIR bundles from `tests/data/` and loads resources/valuesets.
3.  **Execution**: Parses CQL, translates to population-level SQL, and executes in DuckDB.
4.  **Verification**: Compares results against expected values from `MeasureReport` resources in the bundles.
5.  **Output**: Generates SQL, CSV, and Stats JSON in the `tests/output/` directory.

## Test Data Location

Test data is loaded from the `tests/data/` directory:

```
tests/data/ecqm-content-qicore-2025/
├── input/
│   ├── cql/                          # CQL libraries
│   ├── tests/measure/                # Test cases (Patient bundles)
│   └── vocabulary/valueset/external/  # ValueSet definitions
```

## Troubleshooting

### ModuleNotFoundError

Always run from the project root:
```bash
python3 -m fhir4ds.dqm.tests.conformance --all
```

### FileNotFoundError: CQL file not found

Ensure submodules are initialized:
```bash
git submodule update --init --recursive
```
