# benchmarks — architecture
Part of: [fhir4ds](../../../AGENTS.md).

## Purpose

The benchmarks package is a collection of standalone measurement scripts, not a
library. It measures the fhir4ds engine (CQL-over-DuckDB) across several axes:
eCQM execution scaling over Synthea cohorts, the OMOP v5.5 ViewDefinition /
SQLQuery scaling ladder, cross-engine comparison against the Java
clinical-reasoning engine, the AutoCoder and NER annotation pipelines, and DQM
conformance performance. Most scripts are invoked manually from the shell and
write JSON results into gitignored scratch trees; curated reference artifacts
are committed under `benchmarks/baselines/`.

## Module map

### `benchmarks/` (package root)

| file | responsibility | key symbols |
|---|---|---|
| `benchmarks/extract_expanded_valuesets.py` | Extracts expanded ValueSets from the eCQM-content submodule bundles into the shared `tests/data/valuesets` directory | `extract_valuesets_from_bundle`, `main` |
| `benchmarks/run_comparison.py` | Standalone cross-engine benchmark: runs all measures on cql-py and the Java clinical-reasoning JAR, computes statistics, writes the `benchmarks/COMPARISON.md` report | `run_cql_py_all`, `run_cr_all`, `merge_cr_run_files`, `compute_stats`, `write_report`, `_engine_provenance`, `stat_summary`, `measures_at_100pct` |

A small `benchmarks/__init__.py` guards the package: per its own notes, it must
exist or a third-party benchmarks package shadows the directory and importing
the legacy runner shim (benchmarks.runner) fails with ModuleNotFoundError. Root files cooperate loosely:
`run_measures.py` (scaling) imports `_engine_provenance` from `run_comparison.py`
via a sys.path insert, and both read artifacts from the shared `benchmarks/output/`
scratch directory.

### `benchmarks/runner/`

| file | responsibility | key symbols |
|---|---|---|
| `benchmarks/runner/__init__.py` | Legacy PEP 562 compatibility shim lazily re-exporting 9 DQM conformance symbols (`_discover_measures`, `BenchmarkDatabase`, `ComparisonResult`, `MeasureConfig`, `MeasureResult`, `get_suite_paths`, `load_test_suite`, `main`, `run_measure`) that now live in the conformance package | `_EXPORTS`, `__getattr__`, `__version__` |
| `benchmarks/runner/__main__.py` | Package entry point (not covered by its own unit notes; see Open questions) | — |
| `benchmarks/runner/comparison.py` | Compares per-patient CQL define results against a reference implementation; builds and serializes a `ComparisonReport` | `compare_results`, `write_comparison_report`, `ComparisonReport`, `DefineAccuracy`, `PatientDiscrepancy`, `DefineDiscrepancy` |
| `benchmarks/runner/dqm_perf_report.py` | DQM conformance performance report: diffs a current report against a baseline, writes JSON + Markdown; `--fail-on-regression` turns it into a CI gate | `compare_reports`, `markdown_report`, `summarize_suite`, `measure_passed`, `timing`, `load_report`, `is_measure_record`, `DEFAULT_METRICS` |
| `benchmarks/runner/update_dqm_baseline.py` | Promotes a validated, fully-passing DQM report to the checked-in baseline and writes the comparison outputs | `validate_report`, `write_comparison`, `run_dqm_conformance`, `failed_measures`, `measure_records`, `load_report`, `main` |
| `benchmarks/runner/audit_perf_compare.py` | Compares two benchmark output directories (baseline vs audit), computes overhead ratios and accuracy deltas, exits non-zero on regressions (a gate) | `compute_comparison`, `generate_report`, `load_summary`, `load_stats`, `main` |

These runner modules are the "engine-versus-engine / report-vs-baseline"
analysis layer: `update_dqm_baseline.py` imports `compare_reports`,
`markdown_report` and `summarize_suite` from its sibling `dqm_perf_report.py`;
`comparison.py` duck-types its inputs and has no repo-internal imports. Tests
live in `benchmarks/runner/tests`.

### `benchmarks/scaling/`

| file | responsibility | key symbols |
|---|---|---|
| `benchmarks/scaling/omop_common.py` | Shared OMOP-ladder utilities: corpus paths, RSS/system-memory watchdogs, terminology chunking, subprocess leg runner | `run_leg`, `_start_watchdog`, `_meminfo_snapshot`, `prepare_terminology`, `terminology_files`, `corpus_files`, `available_corpus_patients`, `rss_mb`, `peak_rss_mb`, `DB_DIR`, `CONVERTED`, `RESULTS_DIR`, `FINAL_TABLES`, `OMOP_RESOURCE_TYPES` |
| `benchmarks/scaling/convert_corpus.py` | Converts the Synthea corpus into per-1000-patient zstd Parquet chunks + terminology Parquet + chunks.json | `convert_chunk`, `main`, `CHUNK` |
| `benchmarks/scaling/stage_omop_rung.py` | Stages one rung DB: a `resources` VIEW over Parquet chunk prefixes, plus staging diagnostics JSON | `main` |
| `benchmarks/scaling/omop_leg.py` | One measured ladder leg in a fresh self-guarded process: omop and drug_sqlquery workloads, exec-only CTAS timings | `workload_omop`, `workload_drug_sqlquery`, `_ctas_exec`, `capture_explain`, `_explain_targets`, `_try_setrlimit_as`, `main` |
| `benchmarks/scaling/run_omop_ladder.py` | One-command ladder driver: stages rungs, runs legs as subprocesses, computes superlinearity ratios, writes a ladder summary | `main`, `run_leg` (imported), `load_json`, `_parse_size_mb`, `LEG_FIXED_OVERHEAD_MB` |
| `benchmarks/scaling/run_s3_stream_check.py` | AMUX-39 verification harness: stages a rung twice (local vs s3://) and compares leg memory guards | `main` |
| `benchmarks/scaling/s3_push.py` | Pushes the converted Parquet corpus to an S3-compatible endpoint (idempotent by size) | `main` |
| `benchmarks/scaling/run_measures.py` | Measure-scaling CLI: loads nested Synthea cohorts into in-memory DuckDB, runs CMS68/CMS125/CMS2, records per-phase timings, peak RSS and EXPLAIN profiles | `collect_bundle_files`, `capture_profile`, `start_rss_watchdog`, `rss_mb`, `peak_rss_mb`, `_render_profile_tree`, `main` |
| `benchmarks/scaling/analyze_profiles.py` | Analyzes run_measures artifacts: structural SQL complexity scoring and DuckDB EXPLAIN profile operator attribution | `structural_score`, `operator_attribution`, `find_profile`, `WEIGHTS`, `BUCKET_BY_OP`, `EXPR_HINTS`, `INTERVAL_PATTERNS` |
| `benchmarks/scaling/make_report.py` | Assembles `benchmarks/scaling/SCALING.md` from measure-scaling results; exec-only headline metric | `main`, `cr_ms_per_patient`, `structural`, `med`, `load`, `BASELINE_TAG`, `ENGINES`, `RUNGS` |
| `benchmarks/scaling/make_omop_report.py` | Assembles the OMOP ladder Markdown report from the gitignored results/omop scratch tree; default output under `benchmarks/baselines/` | `load`, `render_profile_tree`, `hot_operators`, `main`, `FINAL_TABLES` |
| `benchmarks/scaling/omop_demo_ladder.py` | Re-measures the OMOP composition ladder over the shipped 11-resource demo bundle, including exploded-vs-reduced row analysis | `load_demo`, `_rebase`, `build_corpus`, `load_connection`, `ctas`, `vd_generation_ms`, `decoded_sql`, `strip_reduction`, `reduction_cost`, `run_rung`, `reduction_labor`, `capture_explain`, `run_explain`, `main`, `REDUCTION_PAIRS` |

The scaling scripts form a pipeline: convert_corpus.py prepares Parquet chunks
(uploaded off-box by s3_push.py); stage_omop_rung.py + omop_leg.py are spawned
as subprocesses by run_omop_ladder.py (and run_s3_stream_check.py), both going
through omop_common's `run_leg` and watchdogs. run_measures.py /
analyze_profiles.py / make_report.py are the separate measure-scaling ladder;
omop_demo_ladder.py and make_omop_report.py cover the demo-bundle and reported
OMOP ladders. Committed reference reports live in `benchmarks/scaling/SCALING.md`
and `benchmarks/scaling/OMOP_LADDER.md`; all results trees under
benchmarks/scaling/results/ are gitignored scratch.

### `benchmarks/parser_audit/`

| file | responsibility | key symbols |
|---|---|---|
| `benchmarks/parser_audit/__main__.py` | CLI entry: scan → categorize → summarize → report; exits 1 on any parse failure (CI-friendly) | `main` |
| `benchmarks/parser_audit/scanner.py` | Parses every top-level `.cql` file in a corpus into structured `ParseResult`s | `scan_corpus`, `ParseResult`, `is_library` |
| `benchmarks/parser_audit/categorizer.py` | Normalizes failed ParseResults into construct categories (`token:occurs`, `unsupported:timing_operator`, ...) | `categorize`, `ConstructCategory`, `_extract_construct_key`, `_CONSTRUCT_PATTERNS`, `_make_label`, `_sanitize` |
| `benchmarks/parser_audit/reporter.py` | Formats the audit as JSON + Markdown reports and a stdout summary | `build_summary`, `write_json`, `write_markdown`, `print_summary` |

A strict in-memory pipeline: `__main__.py` wires scanner → categorizer →
reporter; the summary dict produced by `build_summary` is the shared contract
between reporter functions.

### `benchmarks/autocoding/`

| file | responsibility | key symbols |
|---|---|---|
| `benchmarks/autocoding/stage_corpus.py` | Stages the Synthea autocoding workload: extracts CodeableConcept texts into `workload.ndjson` | `main`, `PATHS`, `TARGET_ROWS`, `OUT` |
| `benchmarks/autocoding/bench_autocoding.py` | Benchmarks the AutoCoder at scale via a benchmark-only semantic-search endpoint; writes a results JSON | `BenchSemanticEndpoint`, `run_rung`, `make_resource`, `rss_peak_mb`, `main`, `PATHS` |
| `benchmarks/autocoding/bench_annotations.py` | Benchmarks the NER $extract annotation pipeline (medterm4ds) over synthesized clinical notes at three length buckets | `build_notes`, `main`, `SYNTH_SEED`, `WORKLOAD` |

`stage_corpus.py` produces the shared `workload.ndjson` input that both bench
scripts read; neither runs the stager itself.

## How it fits together

1. **Data staging** — `benchmarks/scaling/convert_corpus.py` converts the Synthea
   bundle corpus (under /mnt/d/scaling-data/omop-scaling, a machine-specific
   path outside the repo) into zstd Parquet chunks; `benchmarks/scaling/s3_push.py`
   uploads them to object storage. `benchmarks/scaling/omop_common.py`'
   `prepare_terminology` stages chunked terminology NDJSON.
2. **Ladder execution** — `benchmarks/scaling/run_omop_ladder.py` drives rungs
   (1k/10k/100k patients): per rung it spawns `benchmarks/scaling/stage_omop_rung.py`
   (a Parquet-backed VIEW) and then `benchmarks/scaling/omop_leg.py` per workload,
   both as subprocesses guarded by `run_leg`'s host-memory gate and RSS watchdogs.
   A leg killed by the watchdog exits 3 — a clean cap-abort, counted as success.
3. **Reporting** — `benchmarks/scaling/make_omop_report.py` reads the rungs' JSON
   results and renders the committed OMOP capacity report;
   `benchmarks/scaling/omop_demo_ladder.py` re-measures the same composition over
   the shipped demo bundle, including the exploded-vs-reduced row analysis.
4. **Measure scaling** — in parallel, `benchmarks/scaling/run_measures.py` measures
   CMS68/CMS125/CMS2 over nested Synthea cohorts; `benchmarks/scaling/analyze_profiles.py`
   scores the generated SQL and attributes EXPLAIN profile time; `benchmarks/scaling/make_report.py`
   writes `benchmarks/scaling/SCALING.md`.
5. **Cross-engine comparison** — `benchmarks/run_comparison.py` runs the same
   measures on cql-py and the Java clinical-reasoning JAR and writes
   `benchmarks/COMPARISON.md`; `benchmarks/runner/comparison.py` provides the
   per-patient define-level accuracy comparison used by the cross-engine workflow.
6. **Performance gating** — the DQM conformance gate produces a report;
   `benchmarks/runner/dqm_perf_report.py` diffs it against
   `benchmarks/baselines/dqm_2025.json`; `benchmarks/runner/update_dqm_baseline.py`
   promotes a fully-passing report to the baseline; `benchmarks/runner/audit_perf_compare.py`
   gates audit runs against baselines by overhead ratio and accuracy.
7. **Parser audit** — `benchmarks/parser_audit/` scans a `.cql` corpus, categorizes
   parser gaps, and exits non-zero on failures so it can gate parser work.
8. **Autocoding** — `benchmarks/autocoding/stage_corpus.py` prepares
   `workload.ndjson`; `bench_autocoding.py` and `bench_annotations.py` benchmark
   the AutoCoder and annotation pipelines over scaling rungs.
9. **Test data** — `benchmarks/extract_expanded_valuesets.py` fills the shared
   `tests/data/valuesets` directory from the eCQM-content submodule bundles.

## Dependencies

**In (who imports benchmarks):** no non-test consumer was found for most
symbols; the notes repeatedly report "no non-test caller found". The
benchmarks.runner shim exists so lightweight helpers can import conformance
symbols as benchmarks.runner.X without pulling the full stack, but even its
consumers were not identified (see Open questions). Scripts import *out* of the
fhir4ds package (lazily): the DQM conformance CLI/database/runner/loader/config
modules, the CQL parser and translator, the viewdef runner and omop_runner, the
sqlquery parser, the connection factory, the AutoCoder, and optionally the cql
duckdb UDF variable reset helper. `bench_autocoding.py` and `bench_annotations.py`
additionally depend on medterm4ds services (semantic search, extraction), and
`s3_push.py` on boto3.

**Out:** stdlib-only across the package except duckdb, pyarrow, boto3, pandas
(via `conn.execute(...).df()`) and medterm4ds, all imported lazily. Cross-package
repo imports go to `fhir4ds/dqm/tests/conformance/*`, `fhir4ds/cql/*`,
`fhir4ds/viewdef/*`, and `conformance/scripts/run_dqm.py` (subprocess). Several
scripts mutate `sys.path` at import time (omop_common, run_comparison,
analyze_profiles, make_report, s3_push, stage_corpus, dqm_perf_report fallback,
bench_autocoding's hardcoded dev-tree insert) — moving files breaks these
sibling imports.

## Resources

- **Committed artifacts:** `benchmarks/AGENTS.md`, `benchmarks/COMPARISON.md`,
  `benchmarks/scaling/SCALING.md`, `benchmarks/scaling/OMOP_LADDER.md`,
  `benchmarks/baselines/` (including the DQM baseline `benchmarks/baselines/dqm_2025.json`
  and the OMOP report default `benchmarks/baselines/omop_v55_scaling_2026.md`).
  Committed artifacts under the scaling results tree are the dual-version retest
  reference — do not delete or overwrite them casually.
- **Gitignored scratch (regenerable, absent unless run):** `benchmarks/output/`
  (engine run caches, `summary_stats.json`, parser-audit and DQM comparison
  outputs), the scaling results trees under benchmarks/scaling/results/
  (measure SQL dumps, EXPLAIN profiles, ladder/staging/leg JSONs, logs), and
  `benchmarks/autocoding/results_*.json`.
- **Machine-specific paths (not in the repo):** the Synthea corpora under
  /mnt/d/scaling-data/ and its subdirectories, the rung DuckDB dir `DB_DIR` (local ext4, roughly
  `/home/jmontavon/omop-scaling-db`), DuckDB spill dir from `SCALING_TMPDIR`,
  the medterm4ds terminology cache under the user's cache directory, and the
  hardcoded dev-tree insert in `bench_autocoding.py`.
- **External services/data:** S3-compatible endpoint for streaming scans; the
  Hugging Face dataset fhir4ds/omop-demo; the clinical-reasoning shadow JAR run
  with `java -Xmx4g`.

## Invariants and traps

- Exit codes are a contract, not crashes: child exit 3 = clean RSS-cap abort
  (a successful campaign outcome; the ladder stops there), exit 5 =
  host-memory-floor abort, parent `returncode: 4` = memory gate never opened.
  Do not treat these as failures — `benchmarks/scaling/omop_leg.py:19-21`,
  `benchmarks/scaling/omop_common.py:197`, `benchmarks/scaling/run_omop_ladder.py:152-154`
- Watchdogs use `os._exit`, so aborted runs leave only incremental JSONs;
  result files carry a `partial` flag and resume with `--tables` merges prior
  rows — `benchmarks/scaling/omop_leg.py:157-181`, `benchmarks/scaling/run_measures.py:66`
- If RLIMIT_AS breaks connection open, omop_leg silently retries with unlimited
  AS and flags `rlimit_as_active: false`; memory-cap comparisons must check that
  flag — `benchmarks/scaling/omop_leg.py:308-316`
- Native-extension gates: run_measures and run_comparison hard-exit unless the
  benchmark database reports native (C++) extensions, otherwise timings would
  measure the Python fallback — `benchmarks/scaling/run_measures.py:177-181`,
  `benchmarks/run_comparison.py:153-161`
- Exec-only ruling: parse/compile timings are diagnostics and must never be
  folded into speedup or per-patient figures — `benchmarks/scaling/make_omop_report.py:73`
- The two engines' "accuracy" figures are not comparable: cql-py accuracy is
  clinical correctness; clinical-reasoning accuracy is the non-exception
  execution rate — `benchmarks/run_comparison.py:272-277`, `benchmarks/run_comparison.py:579-584`
- CR runs survive failures silently (nonzero exit, timeout, unparseable output
  just print and continue) and merged results can cover fewer than n_runs —
  `benchmarks/run_comparison.py:350-364`, `benchmarks/run_comparison.py:305-314`
- `--skip-cr` does not mean "no CR data": cached or pre-computed cr_run_N files
  are still loaded, so a report can mix stale CR data with fresh cql-py data —
  `benchmarks/run_comparison.py:682-693`
- `run_leg`'s final `write_text` clobbers the streamed leg log with near-empty
  content (stdout already consumed); trust the streamed file up to that point —
  `benchmarks/scaling/omop_common.py:277-281`
- Stale staging JSONs silently feed later legs: a staging DB is reused whenever
  its result JSON exists, and convert_corpus resumability is existence-based —
  `benchmarks/scaling/run_omop_ladder.py:87`, `benchmarks/scaling/convert_corpus.py:72-76`
- Idempotence checks are weak: s3_push compares size only (a same-size changed
  file is skipped), prepare_terminology keys only on file existence —
  `benchmarks/scaling/s3_push.py:62`, `benchmarks/scaling/omop_common.py:111-113`
- Baseline promotion (`update_dqm_baseline.py`) is a raw byte-for-byte copyfile
  with no backup and a hardcoded expected measure count of 47 — mistakes
  silently destroy the checked-in reference — `benchmarks/runner/update_dqm_baseline.py:96`,
  `benchmarks/runner/update_dqm_baseline.py:123`
- Timing-regression flags require BOTH ratio and absolute thresholds; a baseline
  of 0 ms never flags; regressions don't fail CI without `--fail-on-regression` —
  `benchmarks/runner/dqm_perf_report.py:115-120`, `benchmarks/runner/dqm_perf_report.py:315-317`
- Audit-gate "new failures" includes measures missing from the audit output, and
  missing stats files silently yield 0 ms deltas — `benchmarks/runner/audit_perf_compare.py:111-112`,
  `benchmarks/runner/audit_perf_compare.py:77-101`
- Medians are approximations: exec_ms_median is an upper-middle element for even
  lists, stat_summary percentiles are index-quantiles, and audit p95 can go out
  of range — `benchmarks/scaling/run_measures.py:396`, `benchmarks/run_comparison.py:407-408`,
  `benchmarks/runner/audit_perf_compare.py:119`
- Report narrative (dates, speedups, optimisation rankings) is hand-authored in
  the report scripts and drifts if only data changes — `benchmarks/scaling/make_report.py:187-313`,
  `benchmarks/scaling/make_omop_report.py:265-318`
- Regenerating `make_omop_report.py` rewrites `profiles/*_explain.txt` under the
  results scratch tree — `benchmarks/scaling/make_omop_report.py:244`
- Silent data loss on unreadable/corrupt input in the stagers (bundles skipped
  with no warning, invalid JSON skipped, non-Bundle files skipped) —
  `benchmarks/scaling/convert_corpus.py:42-46`, `benchmarks/autocoding/stage_corpus.py:32-35`,
  `benchmarks/scaling/run_measures.py:237-238`
- Error/failure records are fabricated, not skipped, in some paths (zeroed
  timings with `status: "error"`; failed measure-runs vanish from detail tables)
  — `benchmarks/run_comparison.py:226-240`, `benchmarks/run_comparison.py:511-513`
- Filename-prefix conventions decide semantics: library-vs-measure in the parser
  audit, measure-id SKIP list (short CMS form after normalization), rung numbers
  parsed from result filenames — `benchmarks/parser_audit/scanner.py:33-35`,
  `benchmarks/run_comparison.py:254-257`, `benchmarks/scaling/make_omop_report.py:59`
- Stale docstrings: module paths say benchmarking where the package is
  benchmarks — `benchmarks/parser_audit/__main__.py:2`, `benchmarks/runner/audit_perf_compare.py:4`
- The parser-audit scanner raises the interpreter recursion limit to 8000 at
  import time — a global side effect — `benchmarks/parser_audit/scanner.py:13`

## Open questions

- Who invokes `benchmarks/scaling/run_measures.py` (docs mention a setsid/nohup
  wrapper discipline; grep found no caller — invocation appears manual), and the
  exact shape of measure configs returned by the DQM discovery helper with suite
  "2025" — raised by notes for benchmarks/scaling/run_measures.py.md.
- Where the ladder harness invoking `benchmarks/scaling/omop_leg.py` lives (the
  docstring references it), and whether an in-memory vs file-backed DuckDB is
  assumed for the `temp_directory` requirement — raised by notes for
  benchmarks/scaling/omop_leg.py.md.
- The fallback-multiplier / top-rung-refusal fallback described in the
  `benchmarks/scaling/run_omop_ladder.py` docstring is not implemented in its
  documented lines, and the exact `run_leg` rss-cap/gate semantics live in
  omop_common (partially established) — raised by notes for
  benchmarks/scaling/run_omop_ladder.py.md.
- What `--staging-suffix` does inside `benchmarks/scaling/stage_omop_rung.py`
  and why `--elements-per-chunk` is accepted but unused — raised by notes for
  benchmarks/scaling/run_s3_stream_check.py.md and
  benchmarks/scaling/stage_omop_rung.py.md.
- Whether `benchmarks/baselines/omop_v55_scaling_2026.md` should be regenerated
  for 0.0.29 (the AGENTS.md ladder section marks the 1k→100k ladder as not
  re-run), and who reads the staging result JSON downstream — raised by notes
  for benchmarks/scaling/make_omop_report.py.md.
- Whether profile files ever carried a `merged_tables` key, and who regenerates
  results/sql/ and results/profiles/ inputs — raised by notes for
  benchmarks/scaling/analyze_profiles.py.md and benchmarks/scaling/make_report.py.md.
- The package-level connection factory's in-memory vs file-backed defaults, and
  whether anything downstream parses `chunks.json` fields beyond existence —
  raised by notes for benchmarks/scaling/omop_demo_ladder.py.md and
  benchmarks/scaling/convert_corpus.py.md.
- Whether the duplicated final `write_text` in `run_leg` is intended or a
  regression (see trap above) — raised by notes for
  benchmarks/scaling/omop_common.py.md.
- `write_report`'s destination binding in `benchmarks/run_comparison.py`
  (header implies `benchmarks/COMPARISON.md` but the parameter binding is in the
  undocumented middle of the file) and the docstring's COMPARISON_TESTING.md
  naming discrepancy — raised by notes for run_comparison.py#L1-500.md and
  run_comparison.py#L501-707.md.
- Which CI workflow, if any, invokes `benchmarks/runner/dqm_perf_report.py` with
  `--fail-on-regression`, or `benchmarks/runner/update_dqm_baseline.py` /
  `benchmarks/runner/audit_perf_compare.py` at all (no non-test callers found) —
  raised by notes for dqm_perf_report.py.md, update_dqm_baseline.py.md,
  audit_perf_compare.py.md.
- Who produces the `all_measures_summary.json` and `stats/*.json` inputs that
  `benchmarks/runner/audit_perf_compare.py` reads, and which module (if any)
  still imports `benchmarks/runner/comparison.py` or relies on the
  benchmarks.runner shim — raised by notes for audit_perf_compare.py.md,
  comparison.py.md, __init__.py.md.
- Nothing documented covers `benchmarks/runner/__main__.py` (its note file was
  not among the units) and whether `tests/data/valuesets` content is committed
  or generated on demand — raised by the module map above and notes for
  benchmarks/extract_expanded_valuesets.py.md.
- Whether `parse_cql` can raise `UnsupportedFeatureError` directly or wraps it,
  and whether anything outside the parser-audit entry point relies on its fixed
  report filenames — raised by notes for scanner.py.md and reporter.py.md.
- Whether anything invokes `benchmarks/autocoding/stage_corpus.py` besides a
  manual run, and the exact NDJSON schema beyond a "text" key — raised by notes
  for stage_corpus.py.md, bench_annotations.py.md, bench_autocoding.py.md.
- Whether any tooling consumes the exact URL-derived filenames written to
  `tests/data/valuesets` — raised by notes for
  benchmarks/extract_expanded_valuesets.py.md.

