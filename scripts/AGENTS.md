# scripts — working notes

Working rules for anyone editing `scripts/`. Architecture overview: [docs/architecture/scripts.md](../docs/architecture/scripts.md).

## Where things live

- Top level `scripts/*.py` — one CLI tool per file, each with a `main()` and `if __name__ == "__main__"`; no cross-imports between them.
- `scripts/hapi/` — HAPI/DQM materialization tooling (`load_2025_measure.py`, `smoke_2025_materialization.py`, `export_materialization_results.py`).
- `scripts/mongo/` — Mongo source smoke test; `scripts/nocore/` — `sitecustomize.py` core-dump suppression used by `scripts/capped.sh`.
- Outputs land outside the package: generated module `fhir4ds/fhirpath/duckdb/fhir_types_generated.py`, golden fixtures under the matching/dedup test trees, workspaces under `examples/`, bundles per the JSON manifests (`fhir4ds/extension_bundles.json`, `fhir4ds/wasm_extension_bundles.json`).

## Rules to keep

- Determinism first: never change a seed, hyperparameter, sort order, or export timestamp format without expecting artifact/corpus bytes to change (`scripts/train_name_embedding.py:29-32`, `scripts/gen_dedup_golden.py:781-782`). NPZ export must go through `_savez_deterministic` (`scripts/train_name_embedding.py:490-493`).
- Keep generator self-checks strict and ordered: selfcheck runs BEFORE the output write and aborts on any false merge/miss; never loosen this, and treat `--no-selfcheck` output as unverified (`scripts/gen_dedup_golden.py:737-777`).
- Generator discipline: adjust the generator, never the engine, when a scenario is indistinguishable (`scripts/gen_dedup_golden.py:35-38`).
- Treat the manifests as the single source of truth for extension slots and WASM bundles; verify (`--verify`, the default) after any build (`scripts/build_extension_bundles.py:21-23`, `scripts/build_wasm_extensions.py:4-8`).
- Regenerate after editing generator inputs: runtime consumers import the generated module, not this script — editing `scripts/build_fhir_types.py` constants has no effect until re-run (`fhir4ds/fhirpath/duckdb/fhir_model.py:20`). Run `scripts/build_fhirpath_choice_arms.py --check` to detect native-table drift.
- Ask before widening RNG choice lists in corpus generators: minute offsets are bounded to stay inside/outside merge windows; widening them pushes cases across boundaries (`scripts/gen_dedup_golden.py:269` and `scripts/gen_dedup_golden.py:285`).

## Traps

- Silent no-ops: `put_resource` drops resources missing `resourceType`/`id`; `_copy_valuesets` skips unmatched value-set URLs; `fix_upstream_data.py` uses a RELATIVE `BASE_DIR` (run from repo root or it silently does nothing) and has no dry-run (`scripts/hapi/smoke_2025_materialization.py:305-309`, `scripts/gen_example_workspaces.py:88-89`, `scripts/fix_upstream_data.py:5`).
- Path depth assumptions: HAPI scripts walk `config.test_dir.parents[3]`; `build_fhirpath_choice_arms.py` hardcodes repo-relative model/source paths — layout changes break them silently (`scripts/hapi/smoke_2025_materialization.py:703-721`, `scripts/build_fhirpath_choice_arms.py:27-29`).
- Builds mutate git state: extension/WASM builds checkout sources and the duckdb submodule and restore them in `finally`; keep the dirty-tree refusal before the `try`, and install before cache restore (`scripts/build_extension_bundles.py:177-186`, `scripts/build_wasm_extensions.py:162-196`).
- WASM builds: do not "upgrade" emsdk — a newer SDK silently produced a wasm missing `fhirpath_*` (`scripts/build_wasm_extensions.py:81-91`).
- Regex patching: `calibrate_name_embedding.py --apply` rewrites `BAND_EDGES`/`BAND_U_VALUES` by regex with no match check — changed declaration shape silently does nothing (`scripts/calibrate_name_embedding.py:258-266`).
- Deliberate private imports from the matching and DQM packages (`_FAMILY_POOL`, `_NICKNAME_GROUPS`, `_discover_measures`) are fragile against internal refactors (`scripts/bench_name_embedding.py:57`, `scripts/hapi/smoke_2025_materialization.py:32`).
- Never install `scripts/nocore/sitecustomize.py` globally; `-S` interpreters skip it, and only glibc is supported (`scripts/nocore/sitecustomize.py:5-6`, `scripts/nocore/sitecustomize.py:27-28`, `scripts/nocore/sitecustomize.py:50-53`).
- Importing most scripts mutates `sys.path` at import time (`scripts/gen_dedup_golden.py:59`).

## Tests

Run the package test suites (do not treat scripts as a package with its own suite):

```
python3 -m pytest fhir4ds/matching/tests -q
python3 -m pytest fhir4ds/dedup/tests -q
python3 -m pytest fhir4ds/operations/tests/wasm_parity -q
```

Generators verify themselves via `selfcheck`; extension bundles verify via `scripts/build_extension_bundles.py --verify` and `scripts/build_wasm_extensions.py --verify`; native drift via `scripts/build_fhirpath_choice_arms.py --check`.

