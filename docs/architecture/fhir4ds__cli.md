# fhir4ds.cli — architecture
Part of: [fhir4ds](../../AGENTS.md).

## Purpose

`fhir4ds/cli/` is the command-line surface of fhir4ds: the installed `fhir4ds` console script (declared at `pyproject.toml`:181 as `main`) plus a `python -m fhir4ds.cli` path. The package follows a thin-dispatcher convention: `main.py` registers subcommands and dispatches to each feature module's `run(args)`; all real work (SQL, CQL evaluation, serving, materialization) lives in sibling packages, with each CLI module doing only argument parsing, input loading, JSON rendering, and exit-code mapping. Exit codes are a load-bearing contract: 0 success, 1 completed run with failed records/validation, 2 invalid CLI input (per `fhir4ds/cli/AGENTS.md`), with documented exceptions (bcda and package use different mappings).

## Module map

All modules live in one directory, `fhir4ds/cli/`.

### `fhir4ds/cli/`

| file | responsibility | key symbols |
| --- | --- | --- |
| `fhir4ds/cli/__init__.py` | Package marker only (a docstring); no code. | (none) |
| `fhir4ds/cli/__main__.py` | Enables `python -m fhir4ds.cli`; delegates to `main` and wraps it in `SystemExit`. | `main` (re-exported) |
| `fhir4ds/cli/main.py` | Top-level `fhir4ds` parser: registers 10 subcommands and dispatches to each module's `run(args)`. | `main` |
| `fhir4ds/cli/bcda.py` | `fhir4ds bcda` command group: sync Medicare claims from the CMS BCDA v2/v3 API into DuckDB, cancel an export, list jobs. Thin shell over `fhir4ds/sources/bcda/`. | `configure_parser`, `run`, `_sync`, `_write_json_atomic_private`, `_file_label`, `_list_jobs` |
| `fhir4ds/cli/cql.py` | `fhir4ds cql` command group: `translate` (CQL to SQL, no execution) and `evaluate` (run a CQL library against a dataset). Delegates to the operations package. | `configure_parser`, `run`, `_translate`, `_evaluate`, `_inputs`, `_refuse_aliasing`; every path, JSON argument and dataset is read through `fhir4ds/cli/inputs.py` |
| `fhir4ds/cli/cql_server.py` | CLI entry for the local FHIR `$cql` facade server; validates flags and delegates to the fhir4ds.cql.fhir_server package. | `configure_parser`, `run` |
| `fhir4ds/cli/dqm.py` | `fhir4ds dqm` command group (run, validate, inspect, hapi, mongo): argparse tree, lazy backend loader, and the hapi/mongo dispatch and config helpers. | `configure_parser`, `run`, `_load_dqm_backends`, `_add_hapi_args`, `_add_mongo_args`, `_run_hapi`, `_run_mongo`, `_add_config_and_run_args`, `_load_config_from_args`, `_configure_logging` |
| `fhir4ds/cli/dev.py` | `fhir4ds dev` subcommand: loads dev-server workspace config and starts the dev server, optionally opening a browser. | `configure_parser`, `run` |
| `fhir4ds/cli/fhirpath_cli.py` | `fhir4ds fhirpath` subcommand: evaluates one FHIRPath expression against one JSON FHIR resource. | `configure_parser`, `run` |
| `fhir4ds/cli/package.py` | `fhir4ds package` command group (resolve, lock, verify, readiness, build, feed): CQL package closures, content-addressed locks, terminology readiness, FHIR package builds, RSS feed. Exit codes form a publish gate. | `configure_parser`, `run`, `_resolve`, `_print_problems` |
| `fhir4ds/cli/serve.py` | CLI wiring for `fhir4ds serve`: parses args into a `ServeConfig` and starts the FastAPI/uvicorn server over DuckDB; implements the `--resources` preload path. | `configure_parser`, `run`, `build_config`, `load_resources` |
| `fhir4ds/cli/validate_resource.py` | `fhir4ds validate-resource <file...>`: validates JSON FHIR resource files against the operations-layer checker and prints a JSON report. | `configure_parser`, `run` |
| `fhir4ds/cli/workload.py` | `fhir4ds workload` command group (extract, assess, baseline, replay): the workload contract of a CQL library, its answer on a snapshot, its listing for measure authors, and the replay of proposed edits; heavy imports inside the command functions (see [fhir4ds.workload](fhir4ds__workload.md)). | `configure_parser`, `run`, `main` |
| `fhir4ds/cli/verify.py` | `fhir4ds verify` subcommand: runs CQL test cases / evaluation via the operations package and renders the result envelope as JSON or text, with evidence/baseline support. | `configure_parser`, `run`, `_inputs`, `_cases`, `_evidence_artifact`, `_load_evidence_file`, `_print_text`; inputs come from `fhir4ds/cli/inputs.py` |

The files cooperate as a plugin ring around `main.py`: every subcommand module exposes the same two-function contract — `configure_parser(parser)` registers its flags and `run(args)` returns the process exit code. `main.py` imports seven modules eagerly (`cql`, `cql_server`, `dqm`, `fhirpath_cli`, `validate_resource`, `verify`, `serve`) and the rest inside `_dispatch` (`_dispatch` at `fhir4ds/cli/main.py`, a dict from the command name to its `run`); `--version` is registered on the top-level parser; in turn most modules defer their heavy repo imports into function bodies, so `fhir4ds --help` and unused subcommands stay import-cheap.

## How it fits together

1. The process starts either from the `fhir4ds` console script (`pyproject.toml`:181, straight to `main`) or from `python -m fhir4ds.cli`, where `fhir4ds/cli/__main__.py`:6 passes `main`'s return value to `SystemExit`.
2. `main` in `fhir4ds/cli/main.py` builds the argparse tree, calling each module's `configure_parser` (wired at `fhir4ds/cli/main.py`:16–70), then parses argv.
3. With no command given it prints help and returns 2 (`fhir4ds/cli/main.py`:95-96); otherwise a manual if-chain over `args.command` (`fhir4ds/cli/main.py`:73-93) calls the chosen module's `run(args)`.
4. `run` in each module validates input, lazily imports its backing package (operations for `cql`/`verify`/`validate_resource`/`fhirpath_cli`, `fhir4ds/sources/bcda/ for bcda, the dqm backends for `dqm`, fhir4ds.serve for `serve`, the devserver for `dev`, the cql artifact layer for `package`), does its work, prints output (JSON envelopes on stdout, errors on stderr), and returns an exit code.
5. `main` returns that code to the caller; under `__main__.py` it becomes the process status via `SystemExit` (`fhir4ds/cli/__main__.py`:6).
6. Special cases: `serve.py`'s `run` and `configure_parser` are also reused by `fhir4ds/serve/__main__.py`:21,30; `dqm.py`'s `run` first calls `_load_dqm_backends` (`fhir4ds/cli/dqm.py`:176) so the pandas-backed names exist before dispatch; `package.py` maps `ArtifactError` to exit 2 and graph problems to exit 3.

## Dependencies

### In (repo packages consumed by the CLI)

- `fhir4ds` package root: `create_connection` (used by `fhir4ds/cli/bcda.py`:174-178, cql, verify via `fhir4ds/connection.py`).
- `fhir4ds/sources/bcda/`: source, client, errors, `types.DEFAULT_RESOURCE_TYPES` (bcda).
- `fhir4ds/operations/`: `translate_cql`, `evaluate_library`, `run_tests`, `diagnostic_from_exception`, `dataset_spec_from_dict`, `LibraryText`, `validate_resource`, `fhirpath_eval`, `DatasetSpec`, `TestsInput`, `compare_evidence`, `explain_patient` (cql, verify, validate_resource, fhirpath_cli).
- `fhir4ds/cql/`: the `fhir4ds/cql/artifacts/` layer (`PackageRef`, `Store`, `resolve_closure`, `write_lock`, `read_lock`, `verify_closure`, `build_readiness_report`, `build_package`, `build_feed`, `ArtifactError`) for `package.py`; the fhir4ds.cql.fhir_server package (`CQLServerConfig`, `serve`) for `cql_server.py`.
- `fhir4ds/dqm/`: `config` and `types` eagerly, `batch`, `hapi_materialization`, `mongo_materialization` lazily (dqm.py).
- `fhir4ds/serve/`: `ServeConfig`, `create_app`, `FHIRDataLoader` (from `fhir4ds/cql/loader`), `BASE_TABLE` (serve.py).
- `fhir4ds/devserver/`: `load_config`, `run_dev_server` (dev.py).
- `pyproject.toml`:181 declares the console-script entry point.

### Out (who depends on the CLI)

- The installed `fhir4ds` command and `python -m fhir4ds.cli` (end users, CI publish gates via `package` exit codes).
- `fhir4ds/serve/__main__.py`:21,30 reuses `serve.run` and `serve.configure_parser`.
- Tests: `fhir4ds/devserver/tests/test_config.py`:92 calls `dev.configure_parser`; other tests exercise the `run` functions directly.

## Resources

- Credentials and env: BCDA reads `BCDA_CLIENT_ID`/`BCDA_CLIENT_SECRET` via `BCDACredentials.from_env` (bcda.py:9-12, intentionally no `--client-secret` flag); serve reads API-key env defaults at parser-build time (serve.py:111-127).
- Files read: `.cql` libraries and `--include-dir` trees (cql, verify), `--tests` and `--baseline` JSON (verify), resource files/`--resources` Bundles/NDJSON (validate_resource, serve, fhirpath), DQM config files (dqm), lock files and the content-addressed store (package, default ~/.cache/fhir4ds/packages).
- Files written: bcda JSON report (atomic, 0600) and NDJSON downloads; `--sql-out` (cql); `--evidence` artifacts (verify); lock files, readiness JSON/CSV, package tarballs and feed XML (package); the versioned serve log during preload.
- Databases/network: DuckDB via `create_connection` (bcda, cql, verify, serve), PostgreSQL/Mongo via the dqm backends, the CMS BCDA HTTP API, and the uvicorn HTTP surface for `serve`/`cql-server`.

## Invariants and traps

- Adding a subcommand touches three places in `main.py`: `add_parser`, `configure_parser`, and the dispatch chain; a missed dispatch silently falls through to help + exit 2 (`fhir4ds/cli/main.py`:73-93, 95-96).
- The first seven subcommand modules are imported eagerly at `fhir4ds/cli/main.py`:7-8 and must stay import-light; `bcda`, `dev`, `package` are deferred to `fhir4ds/cli/main.py`:51-53. Moving lazy imports to module top (bcda.py:76, cql, package.py:90-107, dqm, serve, validate_resource, verify, fhirpath_cli) reintroduces startup cost on every invocation.
- Every subcommand module must expose `configure_parser(parser)` and `run(args)` returning the exit code; nothing in `main.py` enforces the interface (`fhir4ds/cli/main.py`:16,74).
- Exit codes are decided in one place, `fhir4ds/cli/exit_codes.py`: an invalid input (`InvalidInputError`: a missing or unreadable file, a malformed JSON argument, CQL that does not parse or translate, a bad `--data` argument) is 2 with one typed line and no traceback; a reportable I/O or engine error is 1; a bug keeps its traceback. `cql translate`, `cql evaluate`, `verify` and `fhirpath` map their JSON envelope through `exit_code_for_envelope` (a parse, translation, input, dataset or not-found diagnostic is 2; the envelope on stdout is unchanged). A refused output write (`RefusedWriteError`, `inputs.output_problem`) is never 2. `--data` on a directory contributes its `.ndjson` files and reads `.json` only when it holds none (`inputs.dataset_spec`); a `.json` file is classified from its first 64 KiB (`_document_head`), a Bundle is never parsed into rows. Baseline exceptions: bcda uses 1 = blocking export errors and 2 = config/auth/transport plus a blanket `except Exception` that masks bugs as exit 2 (`fhir4ds/cli/bcda.py`:14-16, 102-120, 118-120); `package.py` adds exit 3 for graph problems (`fhir4ds/cli/package.py`:149, 204-209, 243); `dev.run` returns 2 for a workspace that is not a directory and for every config-load exception (`fhir4ds/cli/dev.py`); a busy port is reported as a typed line, not a traceback.
- DuckDB connections must come from the package root's `create_connection`, never bare `duckdb.connect()`, which silently falls back to Python UDFs (`fhir4ds/cli/bcda.py`:174-178).
- serve preload: dedup is skip-if-present including tombstoned ids, or a re-import resurrects deletes (`fhir4ds/cli/serve.py`:240-243); the publish flush must happen outside `context.lock` or it deadlocks (`fhir4ds/cli/serve.py`:263-264); `--host` defaults to loopback because the surface executes author-supplied SQL (`fhir4ds/cli/serve.py`:25-28).
- cql: `--audit` changes the SQL shape, not just output (`fhir4ds/cli/cql.py`:31-35, 117); library names are file stems so same-stem includes collide silently (`fhir4ds/cli/cql.py`:80, 88); a non-`.ndjson` `--data` entry is silently treated as a Bundle (`fhir4ds/cli/cql.py`:187-194).
- verify: `--timeout-seconds` was removed (it was validated but never forwarded to any operations call); `--evidence`/`--baseline` each trigger a second full evaluation (`fhir4ds/cli/verify.py`:163, 173); per-patient evidence gaps are swallowed silently (`fhir4ds/cli/verify.py`:227-229, 244-245).
- validate_resource: exit 0 requires `ok` AND `passed is not False`, so a `passed` of None counts as failure (`fhir4ds/cli/validate_resource.py`:37); output is an object for one file and an array for many (`fhir4ds/cli/validate_resource.py`:39).
- dqm: backend globals exist only after `_load_dqm_backends()` runs at the top of `run` (`fhir4ds/cli/dqm.py`:176, 25-32, 140); renaming a backend requires updating the name tuples/alias map AND the TYPE_CHECKING block (`fhir4ds/cli/dqm.py`:33-73, 75-101); an explicitly empty `--status` silently falls back to `["failed"]` (`fhir4ds/cli/dqm.py`:544, 641); `--cql` count must exactly match `--measure` count (`fhir4ds/cli/dqm.py`:738-740); period parsing splits on the first colon only (`fhir4ds/cli/dqm.py`:754); a typo in `--log-level` silently logs at INFO (`fhir4ds/cli/dqm.py`:662).
- package: `readiness` always prints the full JSON report even with `--json` (`fhir4ds/cli/package.py`:171-175); `resolve --lock` without `--offline` can still touch the network (`fhir4ds/cli/package.py`:126-133, 213-222); `_print_problems` assumes problem rows have a `message` key (`fhir4ds/cli/package.py`:255); `build --no-compile-check` skips the publish gate (`fhir4ds/cli/package.py`:77-81).
- cql_server: `--python-udfs` is inverted into `use_cpp_extensions=not args.python_udfs` — it forces Python UDFs, it is not an unconditional enable (`fhir4ds/cli/cql_server.py`:39); only `OSError`/`KeyboardInterrupt` are caught (`fhir4ds/cli/cql_server.py`:43-47).
- fhirpath_cli: omitting `--resource` consumes stdin, so piping nothing hangs (`fhir4ds/cli/fhirpath_cli.py`:19, 31); the resource must be a JSON object (`fhir4ds/cli/fhirpath_cli.py`:33-34).
- dev: repeatable `--cql-dir` etc. ADD to convention+config dirs rather than replace them (`fhir4ds/cli/dev.py`:22; implemented in devserver config), and flag `dest`s must keep matching what `load_config` expects (`fhir4ds/cli/dev.py`:21-42, 59-62).

## Open questions

- Whether the eager-vs-deferred import split in `main.py` (`fhir4ds/cli/main.py`:7-8 vs 51-53) is an intentional startup-cost choice or accidental history (main.py.md).
- Whether any caller invokes `main(argv)` programmatically with an explicit argv list (main.py.md).
- Whether `serve` ever returns normally or only via exception; and the exact `cql-server` dispatch name in `main.py` was inferred, not read in full (cql_server.py.md).
- Whether `_translate` in cql can traceback if `translate_cql` raises outside its guarded section, and whether `--output-columns` is population-mode-only in evaluate (cql.py.md).
- Whether the shared mutable `default=[]` lists in `_add_config_and_run_args` (`fhir4ds/cli/dqm.py`:670, 679) can leak appended values between the run/validate/inspect parsers, and the exact fields of `mongo_process_queue_once`'s result (dqm.py lines 501-783 notes).
- Whether BCDA's `source.register(con)` leaves a durable view with a file `--db`, and whether `_list_jobs` re-reading credentials is intentional (bcda.py.md).
- Whether exit code 3 from `fhir4ds package` is honoured by CI/conformance scripts, and the exact contract of `closure.graph.has_problems` and the problem-row dicts (package.py.md).
- The exact schema of the `tests`/`failures` keys used by `_print_text` (verify.py.md).
- Whether `ValidateResourceResult.passed` can legitimately be None, and the exact subcommand name wiring for `validate-resource` in `main.py` (validate_resource.py.md).
- Whether `--resource` in fhirpath may point to a Bundle or only a single resource, and the exact shape of `fhirpath_eval`'s return (fhirpath_cli.py.md).
- How `dev.run` is wired into the `main.py` dispatch (set_defaults vs explicit call; only `configure_parser` at `fhir4ds/cli/main.py`:58 was verified) and whether `run_dev_server` returns normally on shutdown (dev.py.md).
- Whether `build_config` is exercised directly by tests outside the excluded tests dir, and the `context`/`flusher` contracts used by `serve.load_resources` (serve.py.md).
- The notes cover every documented module; no unit in this package's notes directory was left undocumented, but `fhir4ds/cli/AGENTS.md` itself lists only `main.py` and `dqm.py` as submodules while the directory contains many more (li.py.md notes) — the AGENTS.md submodule list is stale.

