# v0.0.31 evolution, FIX phase: infrastructure, packaging and docs (R4-INFRA-DOCS)

Date: 2026-12-28. Branch `release/v0.0.31` (candidate `4fda1c6b9c8`). Dated record; the rules
it produced live in `docs/adr/0018-…md`, the architecture pages and `.github/CI.md`.

## What was fixed

| id | sev | fix | regression test |
|---|---|---|---|
| QA-D10-001 | HIGH | `hatch_build.py` ships only the committed bundles listed in `fhir4ds/extension_bundles.json`; no build-tree or `DUCKDB_*_EXT` discovery, nothing written into the tree (ADR 0018). Wheel and sdist bundles md5-match the repo with a stale build-tree binary and every override planted. | `fhir4ds/tests/test_hatch_build_bundles.py` (4), `test_qa_v0029_d10.py` updated |
| QA-D10-004 / REV-C-003 | LOW/MED | `native_slots.suffix_for` matches an exact release only (`duckdb_version.parse_release`): `2.0.1-dev1234`, `2.0.1rc1`, `2.0.1+local` get no slot and `register()` raises the FHIR4-151 error instead of a failed LOAD and a warning. | `test_native_slots_fhir4_151.py` (+6 slot cases, +5 error cases, +3 register cases), `test_duckdb_version.py` (+11) |
| QA-D10-002 | MED | `fhir4ds.cql.register_udfs(conn, use_cpp_extensions=False)` now registers the Python UDFs only: `cql.duckdb.register(con, use_cpp=False)` and `register_fhirpath(con, use_cpp=False)` attempt no `LOAD`. Verified on 1.5.6 and 2.0.1. | `fhir4ds/cql/duckdb/tests/test_registration_engine_choice.py` |
| QA-D10-003 | LOW | `register_fhirpath` applies the DuckDB 2.x session tuning before its early returns, so the FHIRPath-only path is tuned like `fhir4ds.register` (verified on 2.0.1: `[False, False, ENABLE_SINGLE_ARROW]` on every path). | same file (2 tests) |
| REV-C-001 / REV-C-004 | HIGH/MED | `dbt-pilot` pytest and `dbt run` steps run under `shell: bash` (pipefail); the misleading "`! grep` never fails" comment is corrected. The gate test found the `dbt run \| tee` step too. | `fhir4ds/tests/test_ci_workflow_gates.py` |
| REV-C-002 | HIGH | `.github/workflows/ci-duckdb2.yml`: the `testpaths` sweep (10 shards + exactly-once summary, `scripts/shard_testpaths.py`, no path list; S122/S123) on Python 3.11 / DuckDB 2.0.1, with a stack assertion. The stale 1.5.6 pin on the 3.11 job is removed. | same file (4 tests) |
| REV-D-001 | MED | `rt_c` builds its own terminology fixture (`rt_c/terminology_fixture.py`); the public-API guard now covers `rt_a`..`rt_e` and the runner and fails on any `fhir4ds.*.tests.*` module (the conformance gate run as a command in RT-D is the listed exception). | `examples/reference-workflows/tests/test_workflow.py` |
| REV-D-003 | MED | An absent claim amount is `None` on both sides of the version comparison; known-vs-unknown is a disagreement, unknown-vs-unknown equal. | `tests/test_reconcile.py` (+2) |
| REV-D-004 | MED | CMS124 HPV criterion: an unknown age stays `None`, never `False` through `or 0`. | `tests/test_rt_a_uscore_measures.py` (+1) |
| REV-D-005 | LOW | `Part of: fhir4ds` links in all 34 `docs/architecture/*.md` pages point to `../../AGENTS.md`; link check over the directory: 0 broken. | — |
| REV-D-006 | LOW | `docs/architecture/fhir4ds__enrichment.md`, `docs/architecture/fhir4ds__dbt.md` written in the page shape. | — |
| REV-D-007 | LOW | Root `AGENTS.md` release-gate line now `… + OMOP 39 + IPS Patient Summary 48 = 3616/3616`. | — |
| REV-D-008 | LOW | 0.0.31 release notes: all seven suite counts with the 3,616 total; PRs #141, #157, #159, #160, #161, #163 described. | — |

## Not fixed here (outside this area or deferred)

- REV-C-005 (`fhir4ds/operations/library_sources.py` include path), REV-C-006 (duplicate
  `return request` in `fhir4ds/core.py::set_evaluation_request`; `viewdef/runner.py`
  scanner), REV-C-007 (`pyproject.toml` 3.10 bound), REV-C-008 (staging cache in a shared
  `/tmp`): files belong to other areas or are out of the permitted edit surface.
- REV-D-002 (names imported from submodules not in `__all__`): needs `__init__.py` edits in
  other packages or an allow-list decision.
- REV-D-009 (notebook `PINNED_COMMIT` → the release tag): after tagging.
- REV-D-010: informational.
- `docs/procedures/S121-…md` lines 38-41 still describe the old `hatch_build.py`
  `EXTENSIONS` table and build-tree behaviour; `deploy/hf-space/README.md:98` still
  documents the removed `DUCKDB_*_EXT` overrides. Both are outside this area.
- Root `AGENTS.md` "Where to look" table does not yet list the two new architecture pages
  (the edit permit was the suite-count line only).

## Validation (this tree, 2026-12-28)

- `python3 scripts/build_extension_bundles.py --verify`: 4/4 ok.
- `pip wheel .` and `python -m build --sdist` in a clone with a stale build-tree binary
  planted: all four bundles md5-identical to the repo, `git status` clean apart from the
  planted file; nothing written into the repository `dist/`.
- `fhir4ds/tests -k "version or bundle or native_slot or hatch or packaging or abi_stamp or
  workflow_gates or duckdb2"`: 163 passed, 2 skipped; `test_packaging.py::
  test_no_untracked_python_modules_in_package` fails only because the new test files are
  not yet staged (no `git add` in this phase) and lists a sibling area's file too.
- `fhir4ds/cql/duckdb/tests -k register`: 18 passed, 6 skipped (pre-existing skips).
- Reference workflows (`--ignore rt_e`, 349 tests): 323 passed, 1 xfailed, 25 failed in
  the first run; 24 of those passed on re-run (the shared tree was mid-edit elsewhere);
  `test_rt_a_data.py::test_the_inventory_builds_again_identically…` stays red because the
  local `tests/data/ecqm-content-qicore-2025` checkout holds 43,008 files against the
  43,006 recorded in the inventory: a data-checkout difference, not a code change.
- `scripts/capped.sh 64 4 python3 -m pytest --collect-only -q`: 20,349 tests, no errors.

## R5-CLEANUP (2026-12-28)

| id | sev | fix | regression test |
|---|---|---|---|
| R1 follow-up | — | `conformance/scripts/run_fhirpath_r4.py::compare_single_output` compares the text of the ten temporal `LowBoundary*`/`HighBoundary*` fixtures, which carry no `type` attribute and `@`-prefixed text; the official runner is 1038/1038 again. | official runner, output under `/tmp` |
| QA-D08-008 | LOW | `translator.py`: the best-effort `referenced_definitions` collector logs a WARNING naming the definition and the exception. | `fhir4ds/cql/tests/unit/test_v0031_r5_cleanup_translator.py` |
| REV-A-006 | LOW | `fhir4ds/fhirpath/duckdb/udf.py`: a failed restore of the thread stack size is logged, no longer `pass`. | `fhir4ds/fhirpath/duckdb/tests/integration/test_v0031_r5_cleanup_fhirpath.py` |
| REV-A-010 | LOW | `_item_sequences` lost its unused `encounter_id` parameter (no behaviour change). | existing `test_clinical_udfs.py` |
| REV-C-006 (a) | LOW | duplicate `return request` removed from `fhir4ds/core.py`; part (b) is `viewdef/runner.py`, outside this area. | — |
| QA-D11-001 follow-up | — | stale `fhir4ds.enrichment.measure` imports after the `precision.py` rename: the reference notebook, its generator, and RT-C (`rt_c/enrichment.py`, which no longer imported). | `test_rt_c_enrichment.py` (8) |
| docs | — | S121 and `deploy/hf-space/README.md` describe the ADR 0018 build rule; root `AGENTS.md` links the `dbt` and `enrichment` architecture pages. | — |

Deferred (LOW): REV-A-004, 005, 007, 008, 009; REV-C-007, 010. `conformance/reports/*` restored to `HEAD`.
