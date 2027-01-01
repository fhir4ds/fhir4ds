---
id: cli
title: Command Line Interface
sidebar_label: CLI
description: "The fhir4ds command-line interface for production workflows: run measures, translate libraries and script repeatable jobs from a shell or CI."
---

# Command Line Interface

FHIR4DS installs a `fhir4ds` command for production-oriented workflows that are
better run from scripts, scheduled jobs, or CI than from notebooks.

```bash
fhir4ds --help
```

`python -m fhir4ds.cli` is the same command. There are sixteen command groups,
each documented in the section named below:

| Command | Purpose | Section |
|---------|---------|---------|
| `dqm` | Batch-evaluate measures; HAPI and Mongo materialization workers | [DQM](#dqm-commands) |
| `cql` | Translate or evaluate one CQL library (the browser demo's surface) | [CQL](#cql-commands) |
| `cql-server` | Serve the local FHIR `$cql` conformance facade | [CQL facade](#cql-facade-command) |
| `fhirpath` | Evaluate a FHIRPath expression on one resource | [FHIRPath](#fhirpath-command) |
| `validate-resource` | Validate FHIR resource JSON files | [Validate resource](#validate-resource-command) |
| `verify` | Evaluate a library against a dataset, with optional test cases | [Verify](#verify-command) |
| `serve` | The FHIR R4 / SQL-on-FHIR HTTP API (`[serve]` extra) | [Serve](#serve-command) |
| `dev` | The single-user CQL Cleanroom development server | [Dev](#dev-command) |
| `bcda` | Pull Medicare claims exports (CMS BCDA v3) into DuckDB | [BCDA](#bcda-command) |
| `claims` | Map tabular claims to FHIR R4 | [Claims](#claims-commands) |
| `workload` | Extract what a CQL workload requires; assess, baseline, replay | [Workload](#workload-commands) |
| `enrich` | Terminology enrichment through medterm4ds | [Enrich](#enrich-commands) |
| `profile` | Capture, compare and report a workload profile | [Profile](#profile-commands) |
| `package` | Resolve, lock, verify, build and publish CQL artifacts | [Package](#package-commands) |
| `dbt` | Generate a dbt project from a composition manifest | [dbt](#dbt-command) |
| `testgen` | Decision coverage, candidate fixtures and replay | [Testgen](#testgen-commands) |

`python -m fhir4ds.workload` is the same command as `fhir4ds workload`.

## Exit Codes

Every command uses one table:

| Code | Meaning |
|------|---------|
| `0` | The command succeeded. For `verify`, `cql` and `testgen replay`: all test cases passed, or the plain evaluation completed. |
| `1` | The run completed with a failure: validation or test cases failed, a measure failed during a batch, a conversion produced findings, state is stale, or a write failed. |
| `2` | Invalid input: an unknown command or flag, a missing or unreadable input file, a malformed JSON/YAML argument, a CQL text that does not parse or translate, a bad dataset argument, a contract or expected file that cannot be read, a terminology database that is not one. No traceback is printed. |

The one rule behind the table (`fhir4ds/cli/exit_codes.py`): the user's text
or files being wrong is `2`; anything else that fails after the input was
accepted is `1`. For `cql translate`, `cql evaluate`, `verify` and
`fhirpath`, the diagnostic decides: a parse, translation, input, dataset or
not-found error is `2` and the JSON envelope on stdout is kept. A test run
whose cases fail is `1`: the run completed.

Running `fhir4ds` with no command, or with an unknown command, exits `2` and
prints the help. Since 0.0.31 `fhir4ds claims` and `fhir4ds enrich` follow the
table too: invalid input used to exit `1`.

## DQM Commands

The `dqm` command group includes batch-evaluation commands plus HAPI and Mongo
materialization commands:

| Command | Purpose |
|---------|---------|
| `fhir4ds dqm validate` | Validate a DQM config before running it. |
| `fhir4ds dqm inspect` | Print a JSON summary of measures, libraries, valuesets, source, outputs, and audit settings. |
| `fhir4ds dqm run` | Evaluate configured measures and write output artifacts. |
| `fhir4ds dqm hapi install` | Install HAPI PostgreSQL queue/result tables and triggers. |
| `fhir4ds dqm hapi sync-config` | Sync materialized measure config into PostgreSQL. |
| `fhir4ds dqm hapi process-queue` | Process one batch of queued HAPI patient changes. |
| `fhir4ds dqm hapi listen` | Listen for HAPI change notifications and process continuously. |
| `fhir4ds dqm hapi explain-scope` | Show PostgreSQL `EXPLAIN` for decoded-view patient pushdown. |
| `fhir4ds dqm mongo install` | Create Mongo materialization indexes. |
| `fhir4ds dqm mongo sync-config` | Sync materialized measure config into Mongo. |
| `fhir4ds dqm mongo process-queue` | Process one batch of queued Mongo patient changes. |
| `fhir4ds dqm mongo listen` | Watch Mongo change streams and process continuously. |

Use the config-file workflow for repeatable production jobs:

```bash
fhir4ds dqm validate --config dqm-run.json
fhir4ds dqm inspect --config dqm-run.json
fhir4ds dqm run --config dqm-run.json
```

For a one-off single-measure run, use flags:

```bash
fhir4ds dqm run \
  --measure ./measures/Measure-CMS124.json \
  --cql ./cql/CMS124FHIR.cql \
  --library-dir ./cql \
  --source "./data/*.ndjson" \
  --source-type filesystem \
  --source-format ndjson \
  --valuesets ./valuesets \
  --period 2025-01-01:2025-12-31 \
  --audit-mode population \
  --measure-reports both \
  --definitions all \
  --definition-format json \
  --output ./dqm-output
```

## Inputs

The flag-based workflow supports these source types:

| Source Type | Use Case |
|-------------|----------|
| `filesystem` | FileSystemSource-compatible local or cloud paths. Supports formats such as `ndjson`, `json`, and `parquet`. |
| `directory` | Load a local directory of FHIR JSON resources with `FHIRDataLoader`. |
| `ndjson` | Load a single NDJSON file or directory of NDJSON files. |
| `json` | Load a single JSON file or directory of JSON files. |

Config files support the same DQM batch source types. For source adapters that
need application-managed setup, such as `ExistingTableSource` or
`PostgresSource`, use the Python API.

## Outputs

`fhir4ds dqm run` writes a root `run.json` and one directory per measure.
Depending on the output config, each measure directory can include:

| Output | Description |
|--------|-------------|
| `results.<format>` | Patient-level population results in JSON, CSV, or Parquet. |
| `summary.json` | Aggregate population counts, rate, and stratifier summaries. |
| `MeasureReport-summary.json` | FHIR summary MeasureReport. |
| `individual-reports/<patient>.json` | FHIR individual MeasureReport resources. |
| `definitions.<format>` | Machine-friendly CQL define outputs. |
| `definitions.schema.json` | Mapping from output columns to authored CQL define names. |

For full output details, see [Digital Quality Measures](/docs/user-guide/quality/dqm/) and
[Source-to-DQM Production Recipes](/docs/examples/dqm-recipes/).

## CQL Facade Command

The `cql-server` command serves the local FHIR R4 `$cql` facade used by the
`cqframework/cql-tests-runner` conformance harness. It is intended for local
test execution against expression-only requests.

```bash
fhir4ds cql-server --host 127.0.0.1 --port 8080 --base-path /fhir
```

The server accepts requests at `/$cql` and at the configured base path, such as
`/fhir/$cql`. Use `--python-udfs` to force Python UDF registration instead of
preferring bundled native extensions, and `--debug` to include diagnostics in
responses.

See the CQL Tests Runner Facade documentation (currently in draft) for
the supported request shape, result serialization matrix, and runner harness
command.

## HAPI Materialization

HAPI PostgreSQL materialization commands require the optional `psycopg`
dependency:

```bash
python3 -m pip install "psycopg[binary]>=3.1"
```

Then install schema objects and run the worker:

```bash
fhir4ds dqm hapi install \
  --connection postgresql://hapi:hapi@localhost:15432/hapi

fhir4ds dqm hapi sync-config --config hapi-dqm.yaml
fhir4ds dqm hapi process-queue --config hapi-dqm.yaml --limit 100
fhir4ds dqm hapi explain-scope --config hapi-dqm.yaml --patient-id patient-1
fhir4ds dqm hapi listen --config hapi-dqm.yaml
```

See [HAPI FHIR Server Integration](/docs/integrations/hapi-fhir/) for table
layout, trigger behavior, and result persistence details.

## Mongo Materialization

Mongo materialization commands require the optional `pymongo` dependency:

```bash
python3 -m pip install "fhir4ds-v2[mongo]"
```

Then create indexes and run the worker:

```bash
fhir4ds dqm mongo install --config mongo-dqm.yaml
fhir4ds dqm mongo sync-config --config mongo-dqm.yaml
fhir4ds dqm mongo enqueue-patients --config mongo-dqm.yaml --all
fhir4ds dqm mongo listen --config mongo-dqm.yaml
```

Mongo change streams require a replica set or sharded cluster. See
[Mongo FHIR Server Integration](/docs/integrations/mongo-fhir-server/) for queue,
change-stream, and generated MeasureReport storage details.

## Audit Modes

| Mode | Use For |
|------|---------|
| `none` | Fast scoring and summary reports. |
| `population` | Routine review, resource-level evidence, and individual MeasureReports. |
| `full` | Deep CQL/debugging workflows that need expression-level traceability. |

Narratives require audit mode:

```bash
fhir4ds dqm run --config dqm-run.json --audit-mode population --narratives
```

When using a config file, prefer setting audit behavior in the config so
scheduled runs are fully reproducible.

## CI Usage

The CLI is suitable for automated checks:

```bash
fhir4ds dqm validate --config dqm-run.json
fhir4ds dqm run --config dqm-run.json
```

For performance-sensitive jobs, capture the root `run.json` and per-measure
`summary.json` files as CI artifacts. For spec conformance and timing reports in
this repository, use the conformance scripts under `conformance/scripts/`.


## Verify Command

`fhir4ds verify` is the one-shot verification surface for CQL authoring: it
evaluates a library against a dataset, optionally checks declarative test
cases, and prints a JSON envelope to stdout that agents (or CI) can act on.
Its exit codes are the table above.

```bash
fhir4ds verify --library MEASURE.cql
               [--include-dir DIR ...]        # resolve includes from directories
               [--data DATA.ndjson | --data FILE.json | --data DIR ...]
               [--valueset FILE.json ...]
               [--tests cases.json]           # declarative test cases
               [--parameters '{"Measurement Period": ...}']
               [--output-columns '{"IPP": "Initial Population", ...}']
               [--emit-sql]                   # include generated SQL in output
               [--format json|text]           # default: json
```

### Exit codes

| Code | Meaning |
|------|---------|
| `0` | Success — all test cases passed (or plain evaluation completed) |
| `1` | Run completed but test cases failed; or the engine failed during the run |
| `2` | Invalid input: a missing file, a malformed JSON argument, CQL that does not parse or translate, a bad `--data` argument |

`--data` names a dataset (`fhir4ds/cli/inputs.py`). Explicitly named files
may be NDJSON, FHIR JSON Bundles or single resources, but one of the three
kinds per command: a mix is refused with exit `2`. A directory contributes
its `.ndjson` files; it is read as FHIR JSON only when it holds no
`.ndjson`. A `.json` file is classified from its first bytes and a Bundle
is never parsed into rows. `--measurement-period-start`/`--end` belong to the
DQM conformance runner, not to `verify`; `verify` has no `--timeout-seconds`.

### Test cases

The cases file is a versioned JSON document (`schema: 1`). Each case asserts
one patient's membership in a population column or the value of any define:

```json
{
  "schema": 1,
  "cases": [
    {"patient": "pt-1", "population": "IPP", "expect": true},
    {"patient": "pt-2", "define": "Has Diabetes", "expect": false}
  ]
}
```

Unknown patients or defines become case failures with a reason — never a
crash. See the [Operations Layer](/docs/user-guide/interfaces/operations/) page for the shared envelope
and diagnostics contract behind this command.


## CQL Commands

`fhir4ds cql` is the translate/evaluate surface aligned with the browser
demo's CQL editor. `verify` remains the battery command (tests, evidence
artifacts, baselines); these commands are the single-purpose equivalents.

### `fhir4ds cql translate`

CQL → SQL without execution (the SQLOutput capability).

```bash
fhir4ds cql translate MEASURE.cql [--include-dir DIR ...]
               [--audit]              # population SQL shape (one row per patient)
               [--parameters '{"...": ...}']
               [--output-columns '{"IPP": "Initial Population"}']
               [--sql-out out.sql]    # write SQL to a file, envelope to stdout
```

Exit codes match `verify` (`0` ok / `1` diagnostics / `2` bad CLI input).

### `fhir4ds cql evaluate`

Evaluate a library against a dataset and print the population envelope.

```bash
fhir4ds cql evaluate MEASURE.cql
               [--include-dir DIR ...]
               [--data DATA.ndjson | FILE.json | DIR ...]   [--valueset FILE.json ...]
               [--parameters '{"...": ...}']
               [--output-columns '{"IPP": "Initial Population"}']
               [--emit-sql]
```

## FHIRPath Command

`fhir4ds fhirpath` evaluates a FHIRPath expression against one resource —
the patient-viewer capability:

```bash
fhir4ds fhirpath 'name.given.first()' --resource patient.json
cat patient.json | fhir4ds fhirpath 'Patient.gender'
```

Prints the `fhirpath_eval` envelope (`schema: 1`, `ok`, `results`).

## Validate Resource Command

`fhir4ds validate-resource` validates FHIR resource JSON files against the
loader invariants (resourceType present, id pattern, JSON shape) — the
workbench validator capability:

```bash
fhir4ds validate-resource patient.json observation.json
```

For multiple inputs, an array of envelopes (each annotated with `source`)
is printed. Invalid resources exit `1` with `input_error` diagnostics;
unreadable/malformed input exits `2`.

## Serve Command

`fhir4ds serve` runs the FHIR R4 / SQL-on-FHIR HTTP API (the `[serve]` extra):
read and write resources, run ViewDefinitions and SQLQuery Libraries, the
`$summary` and `$cql` operations, and `$bulk-publish`. It executes
author-supplied SQL, so it binds `127.0.0.1` by default.

```bash
fhir4ds serve --host 127.0.0.1 --port 8766 [--database FILE] \
              [--resources BUNDLE_OR_DIR] [--source NAME=TABLE ...] \
              [--data-root DIR] [--publish-dir DIR] \
              [--publish-backend local|hf --publish-repository owner/name] \
              [--admin-key KEY] [--write-key KEY] [--cors-origins LIST] [--key-store FILE] \
              [--no-cql-facade] [--no-udfs] [--log-level LEVEL] [--log-config FILE]
```

Keys can also come from `FHIR4DS_ADMIN_KEY` / `FHIR4DS_WRITE_KEY`; CORS origins
from `FHIR4DS_CORS_ORIGINS`. `--max-rows` caps `_limit` (default 100000).
`HEAD` is served on `/health` and on `/{type}/{id}`; resource responses carry
`Last-Modified`. Since 0.0.31 a conditional update whose body `id` differs
from the URL, a body containing `NaN`/`Infinity`, and an `_offset` above
2^63−1 answer `400`; deleting an already-deleted resource answers `204`.

## Dev Command

`fhir4ds dev` starts the single-user CQL Cleanroom development server on
`127.0.0.1:8765` over a workspace directory:

```bash
fhir4ds dev [dir] [--port PORT] [--cql-dir DIR ...] [--valueset-dir DIR ...] \
                  [--measure-dir DIR ...] [--data-dir DIR ...] [--no-open]
```

Configuration merges, in order, the workspace's convention directories, the
`[dev]` table of its manifest, and the flags. The UI is a source-checkout
artifact and is not in the wheel, so this needs a clone of the repository.
An invalid configuration exits `2`. Details: [devserver](/docs/api-reference/devserver/).

## BCDA Command

`fhir4ds bcda sync` pulls a Medicare claims export from the CMS BCDA v3 API
into DuckDB; `jobs` lists jobs and `cancel` cancels one. Mounting never touches
the network until `sync` runs; kept files are written with owner-only
permissions.

```bash
fhir4ds bcda sync --environment sandbox|production --type EOB,Patient,Coverage \
                  [--since INSTANT] [--resume JOB_ID] [--on-partial-error raise|warn] \
                  [--out DIR] [--table TABLE] [--db FILE] [--json REPORT]
```

`production` fetches real claims and is untested by this project. See
[CMS BCDA](/docs/integrations/cms-bcda/).

## Claims Commands

`fhir4ds claims` maps a tabular claims feed (CSV, Parquet, DuckDB or Postgres
tables) to FHIR R4 through a JSON or YAML mapping. `convert` always writes
NDJSON first and loads afterwards with `--load --db`; each delivery keeps its
claim versions and a `claims_active_state` table.

```bash
fhir4ds claims preflight [mapping] [--mapping FILE] [--db FILE]        # diagnostics only
fhir4ds claims convert   [mapping] --out DIR [--load --db FILE] \
                         [--enrich --terminology-db FILE [--enrich-policy FILE] \
                          [--no-normalize-formats]] [--no-preflight]
fhir4ds claims status    --db FILE                                    # active claim state
```

Invalid mapping or flags exit `2`; findings or stale state exit `1`. Output
files are `0600` in a `0700` directory. The mapping language and lifecycle
rules: [Claims-to-FHIR Ingestion](/docs/user-guide/sources/claims-ingestion/).

## Workload Commands

`fhir4ds workload` derives what a CQL workload requires from its data and
answers it on a snapshot. Every artifact is bound to the workload id and
version, the contract hash, the snapshot's sha256 and the loaded value sets;
an artifact of another workload, contract or snapshot is refused (exit `2`,
the field named).

```bash
fhir4ds workload extract LIBRARY.cql --id ID [--version V] [--canonical URL] \
        [--kind measure|library] [--population LABEL=DEF ...] [--include-dir DIR ...] \
        --output CONTRACT.json [--listing requirements.md [--listing-format markdown|html]]
fhir4ds workload assess  --contract CONTRACT.json --db SNAPSHOT.duckdb --output ASSESSMENT.json \
        [--source-table NAME] [--valuesets FILE_OR_DIR ...] [--baseline BASELINE.json]
fhir4ds workload baseline LIBRARY.cql --db FILE --workload-id ID --population LABEL=DEF ... \
        --output BASELINE.json [--include-dir DIR ...] [--parameter "NAME=START..END" ...] \
        [--valuesets FILE_OR_DIR ...] [--allow-unloaded-valuesets]
fhir4ds workload candidates --contract CONTRACT.json --db FILE --output CANDIDATES.json \
        [--source-table NAME] [--valuesets FILE_OR_DIR ...] [--baseline BASELINE.json]
fhir4ds workload replay LIBRARY.cql --db FILE --workload-id ID --population LABEL=DEF ... \
        --findings FINDINGS.json --edits EDITS.json [--candidates CANDIDATES.json] \
        --output IMPACTS.json [--include-dir DIR ...] [--valuesets ...] [--baseline-out BASELINE.json]
```

Exit codes: `0` success; `1` the assessment ran with unavailable inputs (the
file is still written) or the replay left a finding `undetermined`; `2` invalid
input. `baseline` and `replay` exit `2` when the CQL names a value set neither
in the snapshot nor in `--valuesets`, unless `--allow-unloaded-valuesets` is
given. A candidates file built without `--baseline` cannot confirm a candidate.
Guide: [Workload contract](/docs/user-guide/workflows/workload/).

## Enrich Commands

`fhir4ds enrich` validates codings through medterm4ds (`[terminology]` extra,
a medterm4ds terminology database). Source codings are never modified; a
normalized coding is appended only for an `auto_enriched` answer.

```bash
fhir4ds enrich run     --input RESOURCES.ndjson --terminology-db TERM.duckdb --out DIR \
                       [--paths FILE] [--policy FILE] [--no-normalize-formats]
fhir4ds enrich compare [--out REPORT.json] before/enrichment_run.json after/enrichment_run.json
fhir4ds enrich measure [--out REPORT.json] run/enrichment_run.json expectations.json
```

`enrich run` writes `enriched.ndjson`, `enrichment_run.json`, `conceptmap.json`
and `findings.json`. Guide: [Terminology enrichment](/docs/user-guide/workflows/enrichment/).

## Profile Commands

`fhir4ds profile` records one evaluation of a CQL library on a dataset as a
versioned JSON profile and changes nothing in the statement.

```bash
fhir4ds profile run     (--suite SUITE --measure ID | --snapshot FILE --workload-id ID) \
                        [LIBRARY.cql] [--population LABEL=DEF ...] [--include-dir DIR ...] \
                        [--parameter NAME=START..END ...] [--valuesets FILE_OR_DIR ...] \
                        [--engine native|fallback] [--repeats N] [--translate-only] --output PROFILE.json
fhir4ds profile compare --out OUT before.json after.json
fhir4ds profile report  [--output-dir DIR] PROFILE.json
```

`--repeats` defaults to 5; `0` plans and stops; `--translate-only` implies 0.
Two engines are two invocations. Guide: [Workload profiler](/docs/user-guide/workflows/profile/).

## Package Commands

`fhir4ds package` resolves a CQL package's dependency closure and `include`
graph, pins it content-addressed, and reports terminology readiness.

```bash
fhir4ds package resolve   PACKAGE --out DIR [--offline] [--lock LOCK] [--store DIR] [--feed URL] [--compile-check]
fhir4ds package lock      PACKAGE --out LOCK [--offline] [--store DIR] [--feed URL] [--compile-check]
fhir4ds package verify    --store DIR LOCK
fhir4ds package readiness [--store DIR] [--json OUT] [--csv OUT] LOCK
fhir4ds package build     SRCDIR --out-dir DIR [--id ID] [--version V] [--canonical URL] [--no-compile-check]
fhir4ds package feed      --base-url URL --out OUT DIST_DIR
```

The store defaults to `~/.cache/fhir4ds/packages`. `--no-compile-check` skips
the publish gate and is not for a release artifact.

## dbt Command

```bash
fhir4ds dbt init --manifest composition/manifest.json --out DIR \
                 [--source-table [schema.]table] [--project-name NAME] [--force]
```

Renders a composition manifest as a dbt-duckdb project (`[dbt]` extra, a
pilot). The SQL is exactly what fhir4ds generates. A missing or malformed
manifest exits `2`.

## Testgen Commands

```bash
fhir4ds testgen coverage --library M.cql [--include-dir DIR ...] --data FIXTURES \
                         [--valueset FILE_OR_DIR ...] [--parameters JSON] [--populations JSON] \
                         [--period-start DATE --period-end DATE] [--max-seeds N] [--out FILE]
fhir4ds testgen generate [the coverage flags] --out DIR [--seed N] [--max-per-gap N] \
                         [--max-total N] [--exclusion-template CONDITION.json]
fhir4ds testgen replay   [the coverage flags] --candidates DIR/candidates.json --out DIR
```

`--populations` maps a label to its define (`{"ipp": "Initial Population"}`).
`generate` writes `candidates.json`, `coverage_before.json`,
`coverage_after.json`, `fixtures/<patient>.ndjson` and an empty `tests.json`:
nothing is written there without a reviewer. A missing `--data` path exits
`2`. Guide: [Test generation](/docs/user-guide/workflows/testgen/).

## Human-Only WASM Capabilities

The browser demo also ships capabilities that are intentionally NOT aligned
to CLI/MCP: the FHIR resource builder and SDC form renderer are
human-oriented editing surfaces; the SMART on FHIR launch is an OAuth
browser flow. Automation consumers should load data via
`cql evaluate --data` / `load_dataset_tool` and authenticate with their own
SMART credentials. See the
[operations](/docs/user-guide/interfaces/operations/) alignment matrix for details.
