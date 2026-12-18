# conformance.scripts — architecture
Part of: [fhir4ds](../../../AGENTS.md).

## Purpose

`conformance/scripts/` holds the executable conformance gates for fhir4ds: one standalone runner per spec area (ViewDefinition/SQL-on-FHIR v2, FHIRPath legacy and R4, CQL corpus, DQM content and bind-only, OMOP mapping, IPS views, external cql-tests-runner) plus a shared logging helper and a master runner (`run_all.py`) that executes every child suite, prints a unified table, and appends to a master log. These scripts are part of the release gate (FHIR4-45 / FHIR4-64): each writes a JSON report under `conformance/reports/`, and `run_all.py` enforces that every child actually ran and rewrote its report in this run.

## Module map

### conformance/scripts

| file | responsibility | key symbols |
|---|---|---|
| `conformance/scripts/conformance_log.py` | Shared utility: parses a suite's JSON report and appends a formatted run entry (timestamp, pass count, status, failure details) to a persistent conformance log file (76 lines). | `LOG_FILE`, `log_file`, `_collect_stats`, `log_run` |
| `conformance/scripts/run_all.py` | Master release-gate runner: executes every child suite as a subprocess, verifies each report was rewritten this run, prints a unified compliance table, writes the master log entry, sets the exit code. | `SCRIPTS`, `SuiteOutcome`, `report_fingerprint`, `run_script`, `get_summary`, `main` |
| `conformance/scripts/run_viewdef.py` | Runs the official SQL-on-FHIR v2 spec suite against the ViewDefinition implementation in in-memory DuckDB; writes an upstream-compatible JSON report. | `SPEC_TESTS_DIR`, `OUTPUT_FILE`, `_TEST_REPORT_SCHEMA`, `_adapt_sql_for_resources_table`, `_add_resource_type_filter`, `run_test`, `main` |
| `conformance/scripts/run_fhirpath.py` | Legacy harness: runs the octofhir FHIRPath conformance cases against the C++ DuckDB extension (`fhirpath` SQL functions); prints stats to stdout, writes nothing. | `TEST_CASES_DIR`, `normalize_value`, `run_test`, `main` |
| `conformance/scripts/run_fhirpath_r4.py` | FHIRPath R4 compliance runner: parses XML test suites and FHIR fixtures, evaluates via `fhir4ds.fhirpath.evaluate` with the R4 model, compares with tolerant normalization, writes a JSON report. | `FHIRPathTestCase`, `TestResult`, `ComplianceReport`, `evaluate_fhirpath`, `compare_results`, `run_test_case`, `generate_report`, `main` |
| `conformance/scripts/run_cql.py` | CQL conformance gate: runs the vendored CQL corpus against fhir4ds in in-memory DuckDB, scores results with an oracle comparator, writes a report, and enforces corpus-integrity and upstream-pending-ledger hard-fail gates (1272 lines). | `compare_results`, `CorpusTest`, `classify_failure`, `UPSTREAM_PENDING_FIXTURES`, `UPSTREAM_PENDING_EXPIRY`, `assess_test`, `iter_corpus_tests`, `run_test`, `main` |
| `conformance/scripts/run_cql_tests_runner.py` | Runs the external cqframework/cql-tests-runner suite against a local `$cql` HTTP facade: starts the facade server in-process, invokes the runner via npm/tsx or Docker, writes a summary report. | `main`, `_run_runner`, `_run_runner_from_path`, `_run_runner_docker`, `_result_counts` |
| `conformance/scripts/run_dqm.py` | DQM (Data Quality Measures) conformance CLI: discovers measures for a content suite (qi-core-2025 / us-core-2025 / qi-core-2026), loads data and valuesets into a benchmark DB, runs each measure, writes report + log entry. | `DEFAULT_REPORTS`, `SUITE_LABELS`, `main`, `_run_main`, `_time_phase` |
| `conformance/scripts/run_dqm_bind.py` | Bind-only gate (FHIR-64): thin wrapper that forces `--bind-check` on the DQM CLI so every measure's `all_columns=True` SQL must EXPLAIN-bind on a strict connection; exit status is the only output. | `main`, `REPO_ROOT` |
| `conformance/scripts/run_omop.py` | OMOP mapping conformance suite: loads the demo FHIR bundle, materializes OMOP views, runs sectioned checks (schema, required, grain, mapping, vd-conformance), writes a report. | `REQUIRED_NON_NULL`, `build_connection`, `run_checks`, `main` |
| `conformance/scripts/run_ips.py` | IPS (International Patient Summary) harness: loads official HL7 IPS 2.0.1 example bundles plus a synthesized document, installs IPS views, runs check groups (structure, sections, references, semantics, composition, queries, doctrine). | `SECTION_CODES`, `REQUIRED`, `VIEW_FILES`, `build_connection`, `run_checks`, `main` |

Every suite script follows the same shape: bootstrap `sys.path` (repo root and/or the scripts directory), run its spec area against a DuckDB connection, write a JSON report to `conformance/reports/`, call `conformance_log.log_run`, and return an exit code. They cooperate in two layers — `run_all.py` invokes the child scripts as subprocesses and aggregates their reports, while `conformance_log.py` is the shared logging primitive all of them import as a flat module (`import conformance_log`), which is why the scripts directory must be on `sys.path`.

## How it fits together

1. A release gate run starts at `run_all.py:main` (`conformance/scripts/run_all.py:305`), whose `SCRIPTS` table lists every child suite with its script path, report path, extra args, and optional opt-out env var (FHIR4DS_BIND_CHECK skips both bind-only rows together, `conformance/scripts/run_all.py:52-62`).
2. For each row, `run_script` launches the child with `sys.executable`, retries a return-code-1 failure once (drvfs cwd flake), then verifies the report exists, was rewritten (mtime_ns/size fingerprint), and has >0 tests (`conformance/scripts/run_all.py:89-154`).
3. Each child does its own work:
   - `run_viewdef.py` parses the spec tests under `fhir4ds/viewdef/tests/spec_tests`, generates SQL via `fhir4ds.viewdef`, adapts table/resourceType filters, compares rows order-insensitively, and writes `conformance/reports/viewdef_report.json` (validated against an inline JSON Schema).
   - `run_fhirpath_r4.py` parses XML test suites under `fhir4ds/fhirpath/tests/compliance/r4`, evaluates with `fhir4ds.fhirpath.evaluate` plus the R4 model loaded from `fhir4ds/fhirpath/models/r4`, and writes `conformance/reports/fhirpath_report.json`.
   - `run_fhirpath.py` is the older C++-extension harness over the archived octofhir test cases; it writes nothing and is not part of the master runner's report set.
   - `run_cql.py` verifies corpus + manifest, runs every gated `CorpusTest` in in-memory DuckDB, scores via `assess_test`/`compare_results`, and enforces its exit-code gates (2 = corpus integrity, 3 = stale upstream-pending ledger) before writing `conformance/reports/cql_report.json` and logging with `log_run` (`conformance/scripts/run_cql.py:1249`).
   - `run_dqm.py` discovers measures via `fhir4ds.dqm.tests.conformance`, runs them on a benchmark database, writes `conformance/reports/dqm_report.json` (or the us-core / 2026 variant); `run_dqm_bind.py` delegates to the same CLI with `--bind-check` and writes no report.
   - `run_omop.py` and `run_ips.py` build a `resources` table from demo corpora, materialize OMOP/IPS views, run their sectioned checks, and write `conformance/reports/omop_report.json` plus the IPS report at conformance/reports/ips_report.json (created at runtime).
4. Each child that writes a report also calls `conformance_log.log_run` (from `run_viewdef.py:263`, `run_cql.py:1051` and `run_cql.py:1249`, `run_fhirpath_r4.py:843`, `run_dqm.py:344`), which resolves the log path at call time via `log_file()` (honouring `FHIR4DS_CONFORMANCE_LOG`) and appends a formatted entry.
5. Back in `run_all.py`, `get_summary` and `conformance_log._collect_stats` re-read the report JSONs (with `pending_upstream` cells excluded from both passed and total) to print the unified table and write the master log entry (`conformance/scripts/run_all.py:177-266`).
6. Exit policy: `run_all.py` exits 1 only when a suite could not run (crash, stale/missing/empty report); a 100%-rate miss prints INCOMPLETE but still exits 0, because known upstream-pinned cells would keep the gate permanently red (`conformance/scripts/run_all.py:19-24` and `conformance/scripts/run_all.py:297-302`).

## Dependencies

**Into the package (repo-internal):**
- `fhir4ds.viewdef` (`SQLGenerator`, `parse_view_definition`, errors, `omop_runner`, `ips_runner`, `ips_summary`, `runner.load_manifest`) — used by `run_viewdef.py`, `run_omop.py`, `run_ips.py`.
- `fhir4ds.fhirpath` (`evaluate`, `duckdb.register_fhirpath`, R4 model JSONs under `fhir4ds/fhirpath/models/r4`) — used by `run_fhirpath_r4.py`, `run_viewdef.py`.
- `fhir4ds.cql` (`translate_cql`, `register_udfs`, `FHIRDataLoader`, `fhir4ds/cql/fhir_server` for the `$cql` facade) — used by `run_cql.py`, `run_cql_tests_runner.py`, `run_ips.py`, `run_viewdef.py`.
- `fhir4ds.dqm.tests.conformance` (cli, config, content_digest, database, error_reporting, loader, runner) — used by `run_dqm.py` and `run_dqm_bind.py`.
- `fhir4ds` package root (`create_connection`, `__version__`) — `run_omop.py`, `run_ips.py`, `run_cql_tests_runner.py`.

**External:** `duckdb` (in-memory connections, several with `allow_unsigned_extensions: true`), `jsonschema`/`numpy`/`pandas` (`run_viewdef.py`), and for `run_cql_tests_runner.py` the external runner via `npm`/`tsx` or `docker`. Everything else is stdlib.

**Out of the package (who consumes it):**
- `run_all.py` invokes the child scripts as subprocesses (the SCRIPTS table).
- `conformance_log.log_run` is called by `run_viewdef.py`, `run_cql.py`, `run_fhirpath_r4.py`, `run_dqm.py`; `run_all.py` imports `log_file` and `_collect_stats` directly.
- The CQL gate machinery (`iter_corpus_tests`, `assess_test`) is documented as shared with the WASM parity gate on the test side (`conformance/scripts/run_cql.py:62` comment; exact call sites live in test files and were not established from the notes).
- Reports under `conformance/reports/` are the shared output contract read back by `run_all.py`.

## Resources

- **Reads:** CQL corpus XML + `fhir4ds/cql/tests/official/corpus_manifest.json`; ViewDefinition spec tests in `fhir4ds/viewdef/tests/spec_tests`; FHIRPath R4 suites + fixtures in `fhir4ds/fhirpath/tests/compliance/r4`; R4 model JSONs in `fhir4ds/fhirpath/models/r4`; OMOP demo data under `fhir4ds/viewdef/resources/omop/` (including `fhir4ds/viewdef/resources/omop/demo/resources.ndjson`); IPS demo corpora, `expected-rows.json`, manifests and `*-view.json` files under the IPS resources dir; DQM measure configs/test suites/valuesets via the conformance modules; the compiled DuckDB fhirpath extension (`--fhirpath-ext` for `run_fhirpath.py`).
- **Writes:** JSON reports in `conformance/reports/` — `viewdef_report.json`, `fhirpath_report.json`, `cql_report.json`, `dqm_report.json`, `us_core_dqm_report.json`, `omop_report.json`, `ips_report.json`, `cql_tests_runner_report.json`; the run log at `conformance/reports/conformance.log` (env-overridable via `FHIR4DS_CONFORMANCE_LOG`). `run_fhirpath.py` and `run_dqm_bind.py` write nothing (stdout / exit status only).
- **Env overrides:** `FHIR4DS_CONFORMANCE_LOG`, `FHIR4DS_CQL_TESTS_DIR`, `FHIR4DS_CQL_REPORT`, `FHIR4DS_CQL_MANIFEST`, `FHIR4DS_BIND_CHECK`.

## Invariants and traps

- **CWD-relative paths.** `conformance_log.LOG_FILE` is CWD-relative (`conformance/scripts/conformance_log.py:8`); `run_viewdef.py` and `run_fhirpath.py` resolve data paths against cwd and insert `os.getcwd()` into `sys.path`, so they only work from the repo root (`conformance/scripts/run_viewdef.py:22` and `conformance/scripts/run_viewdef.py:32-33`; `conformance/scripts/run_fhirpath.py:16-18` and `conformance/scripts/run_fhirpath.py:186`; `conformance/scripts/run_dqm.py:18-19`). `run_dqm_bind.py`, `run_omop.py` and `run_ips.py` instead derive the repo root from `parents[2]` of the script file — moving any script breaks its imports (`conformance/scripts/run_omop.py:18-19`; `conformance/scripts/run_ips.py:26`; `conformance/scripts/run_dqm_bind.py:30-32`).
- **Log-path override must be read at call time, not import time** — deliberate (FHIR4-45: in-process gate-integrity tests must not write the tracked log) (`conformance/scripts/conformance_log.py:11-20`).
- **Asymmetric exit codes by design.** `run_all.py` exits 1 only for "could not run"; cell failures still exit 0 (`conformance/scripts/run_all.py:19-24` and `conformance/scripts/run_all.py:297-302`). `run_cql.py` reserves 1 for "ran but cells failed" and uses 2 (integrity) and 3 (stale ledger) (`conformance/scripts/run_cql.py:53-59`); `run_dqm_bind.py` uses 2 for "could not run honestly" vs 1 for a bind failure. The master log entry records FAIL on any cell failure while the process exits 0 — log and exit code disagree by design (`conformance/scripts/run_all.py:266`).
- **Stale-report detection.** Fingerprinting uses only (mtime_ns, size); a byte-identical rewrite preserving mtime could evade detection (`conformance/scripts/run_all.py:89-95` and `conformance/scripts/run_all.py:148-154`). The retry-once in `run_script` re-runs any child exiting 1, not just genuine flakes (`conformance/scripts/run_all.py:128-133`).
- **`expectError` tests auto-pass** in `run_fhirpath.py` (any outcome passes, `conformance/scripts/run_fhirpath.py:93-100`) and in `run_viewdef.py` any exception counts as pass (`conformance/scripts/run_viewdef.py:196`) — a broken environment can masquerade as a passing error test.
- **Tolerant comparators can overstate conformance.** `run_fhirpath_r4.py` unwraps single-element lists, uses a 0.0001 tolerance, and substring-matches dates (`conformance/scripts/run_fhirpath_r4.py:501-530`); `KNOWN_SPEC_OVERRIDES` tests are counted as passed when they fail (`conformance/scripts/run_fhirpath_r4.py:653-663`). `run_cql.py`'s `compare_results` prefix-matches date/time strings, so `"2020"` matches `"2020-01-01"` (`conformance/scripts/run_cql.py:547-572`). `run_viewdef.py` rounds floats to 6 decimals and only iterates keys of the EXPECTED row, so extra actual columns are ignored (`conformance/scripts/run_viewdef.py:76` and `conformance/scripts/run_viewdef.py:188`).
- **CQL ledger discipline.** `UPSTREAM_PENDING_FIXTURES` is a ledger, not a silencer, with hard expiry `UPSTREAM_PENDING_EXPIRY` (2027-03-10); a pending cell that starts passing, or an entry whose cell no longer fails, is a gate failure (`conformance/scripts/run_cql.py:617-639`, `1115-1120`, `1192-1209`).
- **CQL corpus integrity gates.** An absent/empty/incomplete corpus fails loudly with exit 2 instead of leaving stale committed numbers (`conformance/scripts/run_cql.py:1042-1057`, `1159-1174`); unparseable files count as failing sentinels so the denominator never silently shrinks (`conformance/scripts/run_cql.py:936-940`, `1088-1104`).
- **Regex SQL rewrites are load-bearing and fragile.** In `run_viewdef.py`, `_adapt_sql_for_resources_table` blindly rewrites ANY table aliased `t`, and `_add_resource_type_filter` must run after it (`conformance/scripts/run_viewdef.py:87`, `conformance/scripts/run_viewdef.py:102-107` and `conformance/scripts/run_viewdef.py:129-131`).
- **DQM audit and skips are silent.** `--audit` failures do not fail the suite (`conformance/scripts/run_dqm.py:107-117` and `conformance/scripts/run_dqm.py:217-220`); `SKIP_ON_FAILURE` measures are dropped before the count is printed, so report totals exclude them (`conformance/scripts/run_dqm.py:159`). New underscore-prefixed report keys are excluded from timing sums (`conformance/scripts/run_dqm.py:70` and `conformance/scripts/run_dqm.py:299`).
- **Fixture pins.** `run_omop.py` hard-codes exactly 5 `drug_exposure__<arm>` arms (`conformance/scripts/run_omop.py:123`), pins person_id to `hash('pat-001') & 9223372036854775807` (`conformance/scripts/run_omop.py:169-174`), and requires the source table be named `resources` (`conformance/scripts/run_omop.py:160-167`); fixture drift shows as conformance failure, not a code bug. `run_ips.py` timestamps are hardcoded (`conformance/scripts/run_ips.py:296` and `conformance/scripts/run_ips.py:305`), `VIEW_FILES` is computed at import time (`conformance/scripts/run_ips.py:40`), and its floors are floors, not equality checks (`conformance/scripts/run_ips.py:311-312`).
- **Global side effects.** `run_all.py` and `run_cql.py` suppress all `UserWarning`s process-wide at import time (`conformance/scripts/run_all.py:36`; `conformance/scripts/run_cql.py:23-24`); `run_dqm.py` raises and restores the recursion limit around `main` (`conformance/scripts/run_dqm.py:87-96`); `run_dqm_bind.py` mutates `sys.argv` in place (`conformance/scripts/run_dqm_bind.py:43`).
- **Same-named, unrelated `compare_results` / `normalize_value` functions** exist across `conformance/scripts/run_cql.py`, `conformance/scripts/run_fhirpath_r4.py`, `run_fhirpath.py`, `run_viewdef.py` and `benchmarks/runner/comparison.py` — do not confuse them.
- **Zero-division hazards** in standalone summaries: `run_fhirpath.py:245` and `run_viewdef.py:261` divide by total with no guard.
- **`evaluate_fhirpath` use_rust=True imports `fhirpath_rs`, which does not exist** — that branch always fails (`conformance/scripts/run_fhirpath_r4.py:454`).
- **`run_cql_tests_runner.py` races and status quirks:** fixed 0.2 s sleep with no readiness check (`conformance/scripts/run_cql_tests_runner.py:50`), `_free_port` can lose the port (`conformance/scripts/run_cql_tests_runner.py:216-219`), and "not-run" also exits 0 (`conformance/scripts/run_cql_tests_runner.py:80`).

## Open questions

- The expected report JSON schema consumed by `conformance_log` is inferred from usage only; no schema file was read (`notes: conformance_log.py.md`).
- The octofhir test-case tree referenced by `run_fhirpath.py` (`TEST_CASES_DIR`) was not present at the checked path during analysis, and whether the name `run_fhirpath.py` or the docstring's `run_fhirpath_conformance.py` is canonical in CI is unknown (`notes: run_fhirpath.py.md`).
- Consumers of `run_test`, `assess_test` and `iter_corpus_tests` outside `run_cql.py` (the WASM parity gate, gate-integrity tests) were not established from the notes; likewise where `UPSTREAM_PENDING_EXPIRY` is enforced is assumed from docstrings only (`notes: run_cql.py#L501-1000.md`).
- `write_integrity_failure_report` opens its report without an explicit encoding, unlike `load_manifest`'s utf-8 (`notes: run_cql.py#L1-500.md`).
- Whether any CI workflow invokes `run_cql_tests_runner.py` (notes found only docs/AGENTS.md references) and the exact schema of the runner's `*_results.json` (`notes: run_cql_tests_runner.py.md`).
- Which valueset/test-suite directories the DQM `BenchmarkDatabase` and `load_test_suite` read depends on measure configs not visible in the notes (`notes: run_dqm.py.md`).
- The `device_exposure` fixture/schema contract referenced by `run_omop.py`'s `ri_check` but absent from `REQUIRED_NON_NULL` is defined elsewhere (`notes: run_omop.py.md`).
- The full contract of `create_ips_views` (default `source_table`, created schemas) lives in `fhir4ds/viewdef/ips_runner.py` and was not inspected (`notes: run_ips.py.md`).

