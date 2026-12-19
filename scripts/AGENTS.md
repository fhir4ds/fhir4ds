# scripts — working notes

Standalone run-as-script tooling; nothing here is library code. See
[docs/architecture/scripts.md](../docs/architecture/scripts.md) for the full picture.

## Where things live

- Golden-corpus generators (repo root): `scripts/gen_matching_golden.py` (AMUX-134 matching),
  `scripts/gen_dedup_golden.py` (AMUX-142 dedup), `scripts/gen_example_workspaces.py`
  (cleanroom example workspaces), plus the one-shot fixture fixer `scripts/fix_upstream_data.py`.
- Name-embedding pipeline (FHIR4-20): `scripts/train_name_embedding.py` →
  `scripts/calibrate_name_embedding.py` → `scripts/bench_name_embedding.py`.
- Build/verify gates: `scripts/build_extension_bundles.py` (native), `scripts/build_wasm_extensions.py`
  (WASM), `scripts/build_fhir_types.py` and `scripts/build_fhirpath_choice_arms.py` (generated tables),
  `scripts/serve_cleanroom_wasm.py` (local WASM dev server).
- `scripts/hapi/` — HAPI materialization smoke and export tools;
  `scripts/mongo/` — Mongo source smoke; `scripts/nocore/` — core-dump suppression used by
  `scripts/capped.sh`.

## Rules to keep

- Generators are deterministic and self-verifying: fixed seeds, and labeled duplicates must be
  catchable / negatives must not be; when a scenario is indistinguishable, adjust the generator,
  never the engine (`scripts/gen_matching_golden.py:14-20`, `scripts/gen_dedup_golden.py:35-38`).
  Self-check runs before any output file is written; `--no-selfcheck` is for special cases only.
- Never hand-edit generated artifacts: the FHIR type tables and the native choice-arm blob come from
  `build_fhir_types.py` and `build_fhirpath_choice_arms.py` (use its `--check` in CI-style workflows).
- Extension bundles must be verified against their manifests
  (`build_extension_bundles.py --verify`, `build_wasm_extensions.py --verify`) before release.
- Preserve WASM build commit provenance and record compiled-source fingerprints on each build.
  See [WASM source provenance invariants](../docs/reference/invariants-extensions.md#FHIR4-143-WASM).
- Determinism in the embedding pipeline is contractual (artifact bytes): fixed seed, one torch
  thread, deterministic algorithms, `_savez_deterministic` for exports
  (`scripts/train_name_embedding.py:29-32`).
- Keep the dirty-tree refusal in `build_extension_bundles.py` BEFORE its `try` block — moving it
  inside let `finally` destroy uncommitted work once (`scripts/build_extension_bundles.py:180-189`).
- Never install `scripts/nocore/sitecustomize.py` on a global path; it changes core-dump behavior
  machine-wide (`scripts/nocore/sitecustomize.py:5-6`).
- Run repo-rooted scripts from the repo root: several use relative paths or `sys.path` bootstrap
  (`scripts/fix_upstream_data.py:5`).

## Traps

- `calibrate_name_embedding.py --apply` rewrites `fhir4ds/matching/rules.py` and the NPZ artifact in
  place via shape-sensitive regexes; a changed literal shape silently fails to patch
  (`scripts/calibrate_name_embedding.py:258-266`).
- WASM builds: emsdk choice is not newest-wins — a newer SDK silently dropped exported symbols
  (`scripts/build_wasm_extensions.py:81-91`); `--build` rewrites the manifest and mutates the
  duckdb submodule.
- `bench_name_embedding.py --skip-onc` breaks the verdict path (`KeyError` in `decide`),
  and its documented `--quick` flag does not exist (`scripts/bench_name_embedding.py:24`, `scripts/bench_name_embedding.py:281`).
- `fix_upstream_data.py` has no CLI or dry-run and applies every fix unconditionally; count fixes
  fire only on an exact old-count match and the CMS157 fix blanket-replaces 2026→2025
  (`scripts/fix_upstream_data.py:64`, `scripts/fix_upstream_data.py:117-121`, `scripts/fix_upstream_data.py:134-140`).
- `put_resource` in `scripts/hapi/` silently skips resources missing `resourceType`/`id`; artifact
  paths assume a fixed `tests/` directory depth and break silently otherwise
  (`scripts/hapi/smoke_2025_materialization.py:305-309`, `scripts/hapi/smoke_2025_materialization.py:347`).
- Dedup corpus semantics encode engine conventions: naive datetime = fold=0, survivorship ranks in
  expected survivors, hard negatives sit on exact merge-window edges — widening offset choice lists
  can push cases across windows (`scripts/gen_dedup_golden.py:95`, `scripts/gen_dedup_golden.py:269`,
  `scripts/gen_dedup_golden.py:285`, `scripts/gen_dedup_golden.py:537-538`).
- Example workspaces: CQL valueset declarations are the authoritative superset; `_copy_valuesets`
  skips unmatched refs silently; non-Patient ids get sha1-tag prefixes; nested Bundle entries win on
  duplicate ids (`scripts/gen_example_workspaces.py:46-54`, `scripts/gen_example_workspaces.py:88-89`,
  `scripts/gen_example_workspaces.py:97-136`, `scripts/gen_example_workspaces.py:166-186`).

## Tests

This package has no tests directory of its own under `scripts/` (verified against the repo). Coverage lives in the
packages the scripts feed, e.g. `fhir4ds/sqlquery/tests/test_example_workspace_zips.py` (imports
`scripts/gen_example_workspaces.py`) and `fhir4ds/operations/tests/wasm_parity/`. Run those suites
with `python3 -m pytest fhir4ds/sqlquery/tests -q` and
`python3 -m pytest fhir4ds/operations/tests -q`; the scripts themselves are exercised by running
them directly with their `--verify`/`--dry-run` modes where available.

