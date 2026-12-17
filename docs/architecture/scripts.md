# scripts — architecture
Part of: [fhir4ds](../../../AGENTS.md).

`scripts/` holds standalone CLI tools, not importable library code. Nothing in the package imports from it; the scripts are the *producers and consumers* of the repo's fixtures, artifacts and bundles. They fall into five clusters: golden-corpus generators, build-time code/bundle generators, the name-embedding model lifecycle, HAPI/DQM materialization tooling, and supporting harnesses (WASM server, capped runner, Mongo smoke).

## Purpose

- Regenerate deterministic golden corpora for the dedup and matching engines, with built-in self-checks that fail hard rather than ship a bad corpus (`scripts/gen_dedup_golden.py`, `scripts/gen_matching_golden.py`).
- Generate source code and binary bundles that must not drift from their authorities: the FHIR types module (`scripts/build_fhir_types.py`), the native C++ choice-arm table (`scripts/build_fhirpath_choice_arms.py`), DuckDB extension bundles (`scripts/build_extension_bundles.py`, `scripts/build_wasm_extensions.py`).
- Train, calibrate and benchmark the name-embedding match model (`scripts/train_name_embedding.py`, `scripts/calibrate_name_embedding.py`, `scripts/bench_name_embedding.py`).
- Load, smoke-test and export HAPI materialization results against 2025 eCQM data (`scripts/hapi/`), and smoke-test the Mongo source (`scripts/mongo/smoke_mongo_source.py`).
- Maintain fixtures and example workspaces (`scripts/fix_upstream_data.py`, `scripts/gen_example_workspaces.py`) and serve/protect the runtime environment (`scripts/serve_cleanroom_wasm.py`, `scripts/nocore/sitecustomize.py`).

## Module map

### `scripts/` (top level)

| file | responsibility | key symbols |
| --- | --- | --- |
| `scripts/bench_name_embedding.py` | Adopt/no-adopt benchmark for the name-embedding E-rules: runs the ONC gate twice, transliteration injection sets, prints an ADOPT / SHIP-DISABLED / NO-ADOPT verdict | `run_onc`, `run_translit`, `decide`, `main` |
| `scripts/build_extension_bundles.py` | Builds or verifies the bundled native DuckDB extension binaries (cql, fhirpath) per ABI slot from `fhir4ds/extension_bundles.json` | `Slot`, `load_slots`, `embedded_stamp`, `verify`, `build_one`, `main` |
| `scripts/build_fhir_types.py` | Generator producing `fhir_types_generated.py` from hardcoded FHIR R4 type metadata (primitives, datatypes, resources, choice arms, type aliases) | `FHIR_PRIMITIVES`, `FHIR_DATATYPES`, `FHIR_RESOURCES`, `CHOICE_TYPES`, `TYPE_ALIASES`, `TYPE_HIERARCHY`, `build_type_hierarchy`, `generate_python_code` |
| `scripts/build_fhirpath_choice_arms.py` | Renders the FHIRPath choice-arm table into the native C++ evaluator between BEGIN/END markers; `--check` detects drift | `build_blob`, `render`, `main` |
| `scripts/build_wasm_extensions.py` | Verifies/rebuilds WASM extension bundles via emscripten, driven by `fhir4ds/wasm_extension_bundles.json` | `verify`, `build`, `emsdk_root`, `main` |
| `scripts/calibrate_name_embedding.py` | Measures distance histograms and rewrites band edges/u-values into `fhir4ds/matching/rules.py` and the npz artifact (with `--apply`) | `search_bands`, `approvable_bands`, `_patch_rules_py`, `_patch_artifact`, `main` |
| `scripts/fix_upstream_data.py` | One-shot mutator of test fixtures under `tests/data/ecqm-content-qicore-2025` (missing ValueSet, CMS1218 CQL copies, MeasureReport counts, CMS157 periods) | `fix_missing_valueset`, `fix_missing_cql_dependencies`, `fix_measure_report_counts`, `fix_cms157_measurement_periods` |
| `scripts/gen_dedup_golden.py` | Seeded generator of the temporal-dedup golden corpus (AMUX-142) with strict self-check before writing | `CorpusBuilder`, `build`, `selfcheck`, `main` |
| `scripts/gen_example_workspaces.py` | Generates cleanroom example workspaces under `examples/` from licensed eCQM fixtures; `--zip` emits MADiE-layout zips | `build_cms125`, `build_cms69`, `build_zips`, `_flatten_2025_case`, `_namespace_case_resources` |
| `scripts/gen_matching_golden.py` | Seeded generator of the patient-matching golden corpus (AMUX-134) with self-check | `CorpusBuilder`, `selfcheck`, `main` |
| `scripts/train_name_embedding.py` | DEV-ONLY trainer for the name-embedding model: deterministic pairs, char-CNN triplet model, byte-reproducible NPZ export | `generate_training_data`, `build_model_torch`, `train_model`, `_savez_deterministic`, `ensure_name_dataset` |
| `scripts/serve_cleanroom_wasm.py` | Static file server for the CQL Cleanroom WASM build; injects `/?example=` and COOP/COEP headers | `make_handler`, `main` |

Most scripts are single files with a `main()` CLI entry; multi-file logic lives in the subdirectories below.

### `scripts/hapi/`

| file | responsibility | key symbols |
| --- | --- | --- |
| `scripts/hapi/export_materialization_results.py` | Exports active HAPI materialized results from the PostgreSQL `fhir4ds_measure_result` table to JSON/CSV, with optional baseline comparison (exit 1 on deltas) | `export_records`, `read_records`, `compare_records`, `write_json`, `write_csv` |
| `scripts/hapi/load_2025_measure.py` | Loads a limited number of test patients for a 2025 eCQM into a HAPI server via HTTP PUT; prints a suggested materialization config | `put_resource`, `patient_first`, `main` |
| `scripts/hapi/smoke_2025_materialization.py` | End-to-end smoke: docker compose up, load test data over HAPI REST, run materialization queue, verify persisted results | `main`, `put_resource`, `dependency_ordered_resources`, `_wait_for_hapi`, `_fetch_persisted_results`, `_build_materialization_config` |

The three scripts cooperate as one workflow: `load_2025_measure.py` puts data into a running server, `smoke_2025_materialization.py` automates the whole cycle including compose, and `export_materialization_results.py` reads results back out (or gates on a baseline). They share conventions (silent `put_resource`, `test_dir.parents[3]` path walks) but import nothing from each other.

### `scripts/mongo/`

| file | responsibility | key symbols |
| --- | --- | --- |
| `scripts/mongo/smoke_mongo_source.py` | Smoke test mounting a Mongo-backed FHIR fixture through `MongoFhirServerSource` and asserting visible rows, for all three collection layouts | `main`, `_build_schema`, `_parse_collection_maps` |

### `scripts/nocore/`

| file | responsibility | key symbols |
| --- | --- | --- |
| `scripts/nocore/sitecustomize.py` | Auto-imported `sitecustomize` that disables core dumps (prctl `PR_SET_DUMPABLE 0`) and enables `faulthandler` for processes under `scripts/capped.sh`; not part of the library (WP-28) | `_configure`, `_PR_SET_DUMPABLE` |

## How it fits together

1. **Model lifecycle (matching).** `scripts/train_name_embedding.py` builds deterministic training pairs from imported engine tables plus a pinned external name pool, trains the char-CNN, and writes the byte-reproducible artifact `fhir4ds/matching/artifacts/name_embed_v1.npz`. `scripts/calibrate_name_embedding.py` measures ONC-corpus distance histograms and, with `--apply`, patches band edges into `fhir4ds/matching/rules.py` and band metadata into the npz. `scripts/bench_name_embedding.py` is the referee: it applies the FDD §4 bar and prints the adopt verdict.
2. **Golden corpora (matching and dedup).** `scripts/gen_matching_golden.py` and `scripts/gen_dedup_golden.py` generate seeded, labeled corpora; each runs a `selfcheck` through the corresponding engine's evaluation entry point and refuses to write output unless precision/recall/survivorship are perfect (`scripts/gen_dedup_golden.py:737-777`).
3. **Fixture and workspace maintenance.** `scripts/fix_upstream_data.py` patches upstream defects in `tests/data/ecqm-content-qicore-2025`; `scripts/gen_example_workspaces.py` turns those licensed fixtures into the cleanroom example workspaces under `examples/` and, with `--zip`, the MADiE zips in `web/cql-cleanroom/public/examples`.
4. **Generated code and bundles.** `scripts/build_fhir_types.py` emits the generated FHIR types module consumed at runtime by the fhirpath package; `scripts/build_fhirpath_choice_arms.py` keeps the native C++ evaluator's choice-arm table in sync with `fhir4ds/fhirpath/models/r4/choiceTypePaths.json`; `scripts/build_extension_bundles.py` and `scripts/build_wasm_extensions.py` build/verify the native and WASM DuckDB extension bundles against their JSON manifests.
5. **HAPI/DQM loop.** `scripts/hapi/smoke_2025_materialization.py` starts `docker/hapi-postgres/docker-compose.yml`, PUTs test-case resources (dependency-ordered, stubbing cross-case references), runs the materialization queue, and verifies rows in `fhir4ds_measure_result` / `fhir4ds_measure_report`; `scripts/hapi/load_2025_measure.py` is the lighter manual variant; `scripts/hapi/export_materialization_results.py` exports/compares the persisted results.
6. **Support harnesses.** `scripts/serve_cleanroom_wasm.py` serves the WASM cleanroom with COOP/COEP headers; `scripts/nocore/sitecustomize.py` (on `PYTHONPATH` via `scripts/capped.sh`) prevents multi-GB core dumps; `scripts/mongo/smoke_mongo_source.py` validates the Mongo source layouts.

## Dependencies

**Into `scripts/` (what the scripts import):**

- Matching engine internals: `fhir4ds/matching/fuzzy.py`, `fhir4ds/matching/evaluation/__init__.py`, `fhir4ds/matching/store.py`, `fhir4ds/matching/corpus.py`, `fhir4ds/matching/engine.py`, `fhir4ds/matching/rules.py`, `fhir4ds/matching/normalizers.py`, `fhir4ds/matching/scripts/fetch_onc_test_data.py`, and the realism corruption module (deliberate imports of `_`-private names such as `_FAMILY_POOL`, `_NICKNAME_GROUPS` — fragile against internal refactors, `scripts/bench_name_embedding.py:57` and `scripts/bench_name_embedding.py:134`).
- Dedup: `DEFAULT_TZ` from `fhir4ds/dedup/temporal.py` and the dedup evaluation entry point (imported function-local inside `selfcheck`, `scripts/gen_dedup_golden.py:61` and `scripts/gen_dedup_golden.py:737`).
- DQM/HAPI: `fhir4ds/dqm/hapi_materialization.py`, `fhir4ds/dqm/config.py`, `fhir4ds/dqm/types.py`, the `fhir4ds/sources/` package (`HapiPostgresSchema`), plus the private `_discover_measures` from `fhir4ds/dqm/tests/conformance/cli.py` (`scripts/hapi/load_2025_measure.py:16`, `scripts/hapi/smoke_2025_materialization.py:32`).
- WASM parity helpers: `fhir4ds/operations/tests/wasm_parity/shipped_bundles.py` (`scripts/build_wasm_extensions.py:44`).
- Runtime data: `fhir4ds/extension_bundles.json`, `fhir4ds/wasm_extension_bundles.json`, `fhir4ds/fhirpath/models/r4/choiceTypePaths.json`, `extensions/fhirpath/src/fhirpath/evaluator.cpp`, ONC fixtures under `fhir4ds/matching/tests/fixtures/onc/`, and the external philipperemy name-dataset v3 pickles downloaded at train time.
- Third-party (dev-time only, never runtime deps of the shipped package): torch (lazy), numpy, duckdb, psycopg (lazy).

**Out of `scripts/` (what consumes its outputs):**

- `fhir4ds/fhirpath/duckdb/fhir_types_generated.py` is generated by `scripts/build_fhir_types.py` and imported at runtime by `fhir4ds/fhirpath/duckdb/fhir_model.py`, `fhir4ds/fhirpath/duckdb/udf.py`, `fhir4ds/fhirpath/duckdb/functions/typecheck.py`, and `fhir4ds/cql/translator/expressions/_property.py`.
- Golden corpora: `fhir4ds/matching/tests/fixtures/golden_corpus.json` and the dedup fixture (default output of the two generators).
- Example workspaces and zips under `examples/` and `web/cql-cleanroom/public/examples` (consumed by the cleanroom web app; `build_zips` output is referenced by `build_analytics_demo.py` docs; a test imports `gen_example_workspaces` via importlib).
- `fhir4ds/matching/rules.py` and the npz artifact are mutated in place by `scripts/calibrate_name_embedding.py --apply`.
- `scripts/nocore/` is put on `PYTHONPATH` by `scripts/capped.sh` (`capped.sh:50`); the interpreter itself imports `sitecustomize`, nothing in the repo does.

## Resources

- **Written:** golden corpus JSONs; `fhir_types_generated.py`; `extensions/fhirpath/src/fhirpath/evaluator.cpp` (between markers); bundle binaries under `fhir4ds/<ext>/duckdb/extensions/` and the WASM install list; `fhir4ds/extension_bundles.json` and `fhir4ds/wasm_extension_bundles.json` (rewritten after a WASM build); `fhir4ds/matching/rules.py` and `fhir4ds/matching/artifacts/name_embed_v1.npz` (`--apply`); `examples/` trees and cleanroom zips; fixture files under `tests/data/ecqm-content-qicore-2025`; the name-pool cache under ~/.cache/fhir4ds/name-dataset-v3.
- **Read:** the corresponding manifests, fixtures, ONC pairs, MAT exports under `tests/data/ecqm-content-qicore-2025` and `tests/data/valuesets`; PostgreSQL tables `fhir4ds_measure_result` / `fhir4ds_measure_report`; docker compose file `docker/hapi-postgres/docker-compose.yml`.
- **External processes/network:** `git`, `make`, `docker compose`, emscripten (`emcmake`/`emcc`), HTTPS downloads from raw.githubusercontent.com at a pinned commit, live HAPI HTTP and MongoDB connections.

## Invariants and traps

- **Generated-vs-source drift:** there are two runtime copies of the choice-type and alias tables — the hardcoded sources in `scripts/build_fhir_types.py` and the generated `fhir4ds/fhirpath/duckdb/fhir_types_generated.py`; consumers import only the generated module, so editing the script has no runtime effect until it is re-run (`scripts/build_fhir_types.py:325`, `fhir4ds/fhirpath/duckdb/fhir_model.py:20`).
- **Determinism is load-bearing:** the golden generators and the trainer pin seeds, sorted output, and (for the NPZ) fixed zip timestamps; changing seed, hyperparameters, group order, or DST rules changes artifact bytes or corpus cases (`scripts/train_name_embedding.py:29-32` and `scripts/train_name_embedding.py:490-493`, `scripts/gen_dedup_golden.py:781-782`).
- **Self-checks must stay strict and run before writes:** any false merge/miss/survivorship mismatch aborts via `SystemExit` before the corpus file is written; `--no-selfcheck` exists in both generators and produces unverified output (`scripts/gen_dedup_golden.py:740-777`).
- **Silent skips abound:** `put_resource` silently drops resources lacking `resourceType`/`id` (`scripts/hapi/smoke_2025_materialization.py:305-309`); `_copy_valuesets` skips unmatched value-set URLs that only fail later at translation (`scripts/gen_example_workspaces.py:88-89`); `fix_upstream_data.py` has no dry-run and silently no-ops on stale counts or wrong working directory (relative `BASE_DIR`, `scripts/fix_upstream_data.py:5`).
- **Path-layout assumptions:** HAPI scripts walk `config.test_dir.parents[3]` for measure packs — depth changes silently point at the wrong location (`scripts/hapi/load_2025_measure.py:86-91`, `scripts/hapi/smoke_2025_materialization.py:703-721`); `scripts/build_fhirpath_choice_arms.py:27-29` hardcodes the nested model/evaluator layout.
- **Extension stamps must match exactly:** DuckDB compares the embedded version stamp to the client version; a hash-stamped binary loads nowhere, and `embedded_stamp` returns `None` for it by design (`scripts/build_extension_bundles.py:99-108`). For WASM, emsdk choice is not newest-wins — a newer SDK produced a wasm missing `fhirpath_*` (1001 fake parity gaps) (`scripts/build_wasm_extensions.py:81-91`).
- **Builds mutate working state and rely on `finally` restoration:** extension builds `git checkout` sources and the duckdb submodule; WASM builds park the CMake cache and restore the submodule commit. The dirty-tree refusal must happen before the `try` (`scripts/build_extension_bundles.py:177-186`, `scripts/build_wasm_extensions.py:162-196`).
- **In-place patching is regex-shaped:** `calibrate_name_embedding.py --apply` rewrites `BAND_EDGES`/`BAND_U_VALUES` via regex with no match check — a changed declaration shape silently does nothing (`scripts/calibrate_name_embedding.py:258-266`). The WASM choice-arms script silently rewrites the C++ file unless `--check` is passed (`scripts/build_fhirpath_choice_arms.py:71-74`).
- **Naive datetimes mean fold=0** in the dedup corpus, the engine's Stage-2 convention for ambiguous local times; every tz-variant cluster depends on it (`scripts/gen_dedup_golden.py:95`).
- **Generator discipline:** when a scenario is indistinguishable to the engine, the generator is adjusted, not the engine (`scripts/gen_dedup_golden.py:35-38`, `scripts/gen_matching_golden.py:14-20` docstring).
- **`sitecustomize` is machine-dangerous:** never install `scripts/nocore/sitecustomize.py` globally — it changes core-dump behavior for every Python process; `-S` interpreters silently skip it, and only glibc is supported (`scripts/nocore/sitecustomize.py:5-6`, `scripts/nocore/sitecustomize.py:27-28`, `scripts/nocore/sitecustomize.py:50-53`).
- **Redirect quirk:** `serve_cleanroom_wasm.py` only injects the example when the query string is empty; any query skips it (`scripts/serve_cleanroom_wasm.py:26`).
- **Import-time `sys.path` mutation:** many scripts insert the repo root (and sometimes `scripts/`) at import time (`scripts/gen_dedup_golden.py:59`, `scripts/calibrate_name_embedding.py:46-47`); importing them as modules has side effects.
- **Private cross-module imports:** `_discover_measures` (DQM CLI), `_FAMILY_POOL`/`_NICKNAME_GROUPS` (matching internals) are imported deliberately and are fragile against refactors (`scripts/hapi/smoke_2025_materialization.py:32`, `scripts/bench_name_embedding.py:57` and `scripts/bench_name_embedding.py:134`).

## Open questions

- The tails of `scripts/gen_example_workspaces.py` (lines 501-591), `scripts/gen_matching_golden.py` (500-522), and `scripts/train_name_embedding.py` (501-609) were not covered by the reviewed notes; exact CLI wiring and output writing there are unverified (notes files `build`-adjacent units for those files).
- Whether `scripts/build_fhir_types.py` writes `fhir_types_generated.py` directly and whether any build step re-runs it automatically is not established; the notes also flag a mismatch between the generator's output path (a stale src/duckdb_fhirpath layout) and the package location actually imported (`fhir4ds/fhirpath/duckdb/fhir_types_generated.py`) — stale path or intentional layout, unresolved (the build_fhir_types.py L501-940 notes file).
- Whether the corpus code lists (LabCodes/VitalCodes/etc.) are cross-checked against the engine's canonical code sets, or only conventionally aligned, is not shown in the reviewed lines (the gen_dedup_golden.py L1-500 notes file).
- Whether tests exercise the generators' `selfcheck()`/`main()` directly could not be confirmed from the notes (the gen_dedup_golden.py L501-792 notes file).
- Whether CI or docs invoke `scripts/mongo/smoke_mongo_source.py` (no non-test Python caller found) (the smoke_mongo_source.py notes file).
- Whether `scripts/fix_upstream_data.py` is meant to be re-runnable idempotently or is a one-time migration whose hardcoded counts will drift as fixtures evolve (the fix_upstream_data.py notes file).
- Who calls `_valueset_bundle_path` in `scripts/hapi/smoke_2025_materialization.py` — no caller appears in the reviewed lines; it may be invoked earlier in the file or be unused (the smoke_2025_materialization.py L501-831 notes file).
- `scripts/bench_name_embedding.py` documents a `--quick` flag in its usage string that `main` does not define (only `--skip-onc` exists) (the bench_name_embedding.py notes file).

