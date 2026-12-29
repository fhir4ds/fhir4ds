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

## R8-DUCKDB201 (2026-12-29) — the DuckDB 2.0.1 / Python 3.11 CI sweep, 14 failing tests

Environment: `uv` CPython 3.11.10 + `duckdb==2.0.1` in `/tmp/jm-v0031/r8/venv311`, `PYTHONPATH` to
the working tree; every failure reproduced locally before the fix and re-run on 1.5.6/3.10 after.

| test | root cause | fix |
|---|---|---|
| `piqi/tests/test_acceptance.py::test_d24_dual_engine_parity`, `test_reporting.py::test_feed_expectations…` | Hand-written PIQI SQL used the `->` lambda (`authoring.py` ×8, `reporting.py` ×2; packaged SAM SQL is base64 in `resources/sams/*.json`). DuckDB 2.0 rejects the arrow on a connection that never passed through `fhir4ds.register` (no 2.x session tuning). | `lambda c:` form everywhere, 82 SAM JSON files regenerated; guard `test_d24b_packaged_sql_uses_portable_lambda_syntax` (decodes the base64). |
| `dedup/…::test_quantity_convert_digit_only_unit_returns_none_not_crash` | Not DuckDB: pint 0.25 (pulled by the 3.11 venv) parses `"0"` as a dimensionless Quantity instead of raising, so unit `"0"` converted to `"1"`. | `quantity._is_bare_number_unit` rejects a digit-only code at source and target (`"1"` stays unity); regression `test_quantity_udf.py::test_quantity_convert_digit_only_source_unit_is_not_a_unit`. |
| `cql/tests/unit/loader/test_qa_v0031_d06_loader_atomicity.py` ×2 | DuckDB 2.0 refuses `con.unregister` inside the aborted transaction a failed INSERT leaves; the `finally` cleanup raised `TransactionException` and masked the `ConstraintException` (and a ROLLBACK drops the registration anyway). Not the `current_transaction_id()` probe, which behaves the same on both lines. | `_replace_rows` feeds Arrow through the replacement scan (`FROM bulk_rows`), no `register`/`unregister` at all. |
| `test_fhir4_167…::test_5_setters_validate…`, `test_list_part1_parity…singletonfrom…` | DuckDB 2.0 `ThrowNonFallibleFunctionError`: an execution error from a scalar not marked `SetFallible()` becomes an INTERNAL error and invalidates the database. | C++: `SetFallible()` in `RegisterSpecialScalar` (265 functions), the two evaluation-request setters, and all 11 fhirpath registrations; source guard `test_6b_every_native_scalar_is_marked_fallible_for_duckdb_2`. **Needs the release engineer's rebuild of both slots; stays red on 2.0.1 until then.** |
| `fhirpath/…/test_string_transform_parity.py` ×2 | Not DuckDB: Python 3.11 `re` made a mid-expression global flag an error and added possessive quantifiers; the fallback pins assumed 3.10. | Version-explicit pins through `_py_re_311()` (three entries), native pins untouched. |
| `operations/tests/test_qa_v0029_d11_contract.py::test_every_documented_parameter_exists[run_sql]` | The API reference page lost the `-> return` part of the `run_sql` and `FHIRDataLoader` fences (commit 9740b22133e); with `re.S` the parser ran into the next section. Fails on 1.5.6 too. | Page lines restored; parser is line-bound and names any fence without `->`. |
| `operations/tests/test_wasm_parity_step0.py` ×2 | `macro_bundle.desktop_macros` rendered the bundle from `duckdb_functions().macro_definition`, which DuckDB 2.0 prints differently from 1.5.x (72 of 209 macros, 17 in the drift ledger's scope). | The bundle is rendered from the recorded CREATE MACRO statements (`_declared_body`, TEMP-aware `_NAME_RE`, comments stripped); regenerated with `--write`, output byte-identical on 1.5.6 and 2.0.1. |
| `operations/tests/test_wasm_parity_tier_a.py::test_corpus_parity[fhirpath]` | Pre-existing desktop defect, independent of the DuckDB line (also red on 1.5.6 at HEAD): both desktop FHIRPath engines drop the `T` prefix of a Time boundary (`@T10:30.lowBoundary(9)` → `10:30:00.000`). | Registered as `desktop-defect-fhirpath-time-boundary-t-prefix` (DESKTOP_DEFECT, expires 2027-01-28); the fix is a renderer change plus a wasm bundle rebuild. |

Validation (capped on 1.5.6/3.10, plain on 2.0.1/3.11): the 10 failing files — 201 passed on 1.5.6;
198 passed + the two fallible-binary tests on 2.0.1 (expected until the rebuild). Neighbouring
files (31 referencing files + `piqi/tests`, `cql/tests/unit/loader`, `dedup/tests`): 1037 passed
on 1.5.6, 1720 passed on 2.0.1 (pytest 9 parametrises more).

## R9-CI (2026-12-29) — the red jobs on the final commit

Environment: Python 3.10.12 + DuckDB 1.5.6 (system) and Python 3.11 + DuckDB 2.0.1
(`/tmp/jm-final/v311`), both with `PYTHONPATH` to the working tree.

| job | root cause | fix |
|---|---|---|
| `Python 3.10 lint and tests`; `Reference workflows (py3.10, py3.11)` | ruff `I001` in `fhir4ds/dqm/evaluator.py` and `examples/reference-workflows/rt_c/enrichment.py`. | import order (ruff's own fix); both CI lint commands are clean. |
| `Python 3.11 compatibility` | Two tests in `test_qa_v0031_d12_parity.py` build the real in-process endpoint / open the real terminology engine, which import `medterm4ds`; that job does not install it. | `pytest.importorskip("medterm4ds")` in those two tests; assertions unchanged, 22 pass where it is installed. |
| `Sweep shard 6 of 10` | `test_default_endpoint_is_the_in_process_adapter` patched `fhir4ds.cql.terminology.in_process_adapter.InProcessTerminologyEndpoint` by dotted string. `mock` resolves that as an attribute of the *package*, which a submodule never is until something has imported it; the test passed only when an earlier test in the same worker had imported the submodule (xdist gave that worker this one test). | `mock.patch.object` on the imported module. No product change. |
| `Sweep shard 0`; `DuckDB 2.0.1 sweep shard 0`; `Reference notebooks (3.11)` | `test_no_reference_notebook_or_website_text_carries_a_live_tutorial_link` split `notebooks.md` on a heading (`## Reference workflow tutorials`) that commit 0e71fe16789 renamed. | The guard encodes its reason instead of a heading: a Colab link to a reference tutorial is allowed only for a notebook that carries the Colab checkout cell (`colab_setup`), on both Examples pages; an unknown notebook, or one without the cell, fails. New test `test_a_colab_link_is_live_only_for_a_tutorial_that_makes_its_own_checkout`. |
| `CQL Cleanroom (… WASM parity Tier B + C)` | The regenerated macro bundle carries authored text (`list_value()`). The CI simulation runs on DuckDB 1.5.6, which prints that as `main.list_value()`; duckdb-wasm 2.0.1 prints `list_value()`. 17 macros differed by that alone (the bundle used to carry catalog-rendered text, so both sides agreed). | `surfaces.normalize_definition` folds the default-schema qualifier on a call (quoted or not, never inside a string literal). `map_contains_entry` leaves `tier_b.ENGINE_MACRO_DIFFS["1.5.6","2.0.1"]`: it no longer differs (it differed by `main.struct_pack()` only). Macro bundle, browser catalog and web sources untouched. |

Decision on the Colab links: kept. The guard's documented reason (RT-F review, bc04616ac2d) was
that the tutorials "do not run in the browser: they need the installed package and a clone"; the
notebooks now make the clone themselves in Colab, so the reason no longer holds, and commit
0e71fe16789 added the links deliberately. Both pages now point only at notebooks with the
checkout cell.

Validation: both CI lint commands clean (ruff 0.15.2 locally; CI installs 0.17.8). On 1.5.6:
`test_piqi_autocoding_single_pass` + `test_qa_v0031_d12_parity` 47 passed; `test_reference_notebooks_rt_f`
52 passed; macro bundle, step 0, surface parity, macro sync 105 passed; Tier B 15 passed, 1 skipped.
On 2.0.1: 47 passed, 2 skipped; 52; 105; 15 passed, 1 skipped. `build_extension_bundles.py --verify`
OK; `build_wasm_extensions.py --verify --require-source` OK (2 bundles). The cleanroom Playwright
suite was not run: no macro bundle or web source changed. Not touched: `fhir4ds/realism` has 58
pre-existing ruff findings outside the CI lint scope (`benchmark.py` F822 among them).
