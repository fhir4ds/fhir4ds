# `examples/reference-workflows/rt_e` — RT-E analytical delivery and dbt

Reference workflow of card AMUX-338 (epic AMUX-333, developer tooling reference workflows). It
calls public CLI commands and public Python APIs only and changes nothing under `fhir4ds/`. The
working rules, the clean-install step and the list of what it does not claim are in
`examples/reference-workflows/rt_e/README.md`.

## Modules

| Module | Responsibility | Depends on |
|---|---|---|
| `common.py` | repository root resolved once and validated; refusal of a second copy of `fhir4ds`; subprocess runner with real exit codes; digests; `Blocked` carries the command that removes it | - |
| `parity.py` | PURE: normalized cells, multiplicity- and null-preserving row digests, relation comparison, model-file unwrapping and identity, project-tree digests | - |
| `stage_input.py` | cohort (Bundles / NDJSON) to one NDJSON for both routes; relation fingerprints over a connection | `common`, `parity` |
| `routes.py` | direct route (`create_omop_views`) and dbt route (`dbt init` subprocess, `dbt run/test` subprocess, run results read as counts) | `common`, `parity`, `stage_input`, `fhir4ds.create_connection`, `fhir4ds.FHIRDataLoader`, `fhir4ds.viewdef.omop_runner.create_omop_views`, `fhir4ds.dbt.build_dbt_project` |
| `scenarios.py` | table materialization, `+model` selection, changed input, repeat run, staging failure, replaced good file, model failure; each judged by a pure `*_ok` predicate | `routes`, `parity`, `fhir4ds.create_connection`, `fhir4ds.FHIRDataLoader` (the direct refusal check) |
| `data_tests.py` | the data tests the generated project lacks, planned from real columns and written as an additive file | `routes` |
| `dependencies.py` | DAG listing from `DbtProject.dependencies`; cross-check against dbt's manifest | - (pure) |
| `examples_queries.py` | timed example queries; the SQL-on-FHIR EOB extract through `fhir4ds.generate_view_sql` | `fhir4ds.create_connection`, `fhir4ds.generate_view_sql` |
| `run.py` | ordered steps, run manifest, exit 0 / 3 (BLOCKED) / 1 (PROBLEM); vocabulary gaps; git-ignore check | all of the above |

## Invariants

1. **One input, two routes.** Both routes read the same staged NDJSON; its sha256 is in the manifest.
2. **Parity is not correctness.** The only independent expectation is the built-in demo's authored `expected-rows.json`.
3. **A dbt exit code is never read as green.** `run_results.json` must show passed == expected models (or tests) and failed == 0 in every scenario that runs `dbt run`; a `dbt test` that completed with failures names the failing tests (results file, else the log); one that did not complete claims no result.
4. **A relation the other route does not have is listed, never counted equal.** The six dbt-only named steps appear in `parity.csv` as such.
5. **Failure cases are asserted or reported, per materialization.** The staging failure asserts the previous source; the model failure reports the resulting state and claims no rollback.
6. **No incremental materialization** is run or presented as reliable; `set_materialized` accepts only `view` and `table`.
7. **The generated models are never edited** by this workflow. Writes into the main project: the additive data-test file and the staged input. Writes into throw-away copies only: the documented `+materialized` switch (table and selection copies) and one model file (model-failure copies).
9. **A step that is skipped or blocked is never green.** `--skip-*` flags put the run at exit 3 and are listed in `skipped_steps`; a BLOCKED step carries the command that removes it; a failed step whose result a later step needs ends the run with a complete manifest, not a traceback.
8. **Exit codes:** 0 ok · 3 BLOCKED (message carries the command) · 1 PROBLEM.

## Traps

- `create_omop_views` returns a reserved `__join_targets__` entry that is not a relation.
- A built warehouse's views call the `fhirpath` UDF: open it with `fhir4ds.create_connection`, not `duckdb.connect`.
- On a registered connection `round` is the one-argument CQL macro; cast instead of `round(x, 2)`.
- The generated model file wraps the SQL in header lines and `{% raw %}`; unwrap before comparing.
- `fhir4ds dbt init` creates no `data/` directory; the caller creates it and stages input there.
- The Measure/demo directory holds `expected-rows.json` next to `resources.ndjson`: stage the file, not the directory.
- `create_connection` does not accept `read_only`.
- dbt data-test YAML: each test is a one-key block (`unique: {name, column_name}`), and the model name is the file stem.
- Comparing two generated projects for reproducibility must ignore `data/` and dbt's output directories.
