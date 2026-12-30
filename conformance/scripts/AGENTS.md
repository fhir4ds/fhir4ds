# conformance/scripts — working notes

Working rules for editing the conformance gate scripts. Architecture overview: [docs/architecture/conformance__scripts.md](../../docs/architecture/conformance__scripts.md).

## Where things live

- One standalone runner per spec area in `conformance/scripts/`: `run_viewdef.py`, `run_fhirpath.py` (legacy C++-extension harness), `run_fhirpath_r4.py`, `run_cql.py`, `run_cql_tests_runner.py`, `run_dqm.py`, `run_dqm_bind.py`, `run_omop.py`, `run_ips.py`.
- `run_all.py` is the master release-gate runner; its `SCRIPTS` table is the authoritative list of gated suites — every entry there is part of the gate.
- `conformance_log.py` is the shared log/report-stats helper, imported flat (`import conformance_log`) by the siblings, so the scripts directory must be on `sys.path`.
- All reports are JSON under `conformance/reports/` (`viewdef_report.json`, `fhirpath_report.json`, `cql_report.json`, `dqm_report.json`, `us_core_dqm_report.json`, `omop_report.json`, `ips_report.json`, `cql_tests_runner_report.json`); the run log defaults to `conformance/reports/conformance.log`.

## Rules to keep

- **Run from the repo root** unless the script self-bootstraps: `run_viewdef.py`, `run_fhirpath.py` and `run_dqm.py` resolve paths and `sys.path` against cwd (`conformance/scripts/run_viewdef.py:22` and `conformance/scripts/run_viewdef.py:32-33`; `conformance/scripts/run_fhirpath.py:16-18`; `conformance/scripts/run_dqm.py:18-19`). `run_dqm_bind.py`, `run_omop.py` and `run_ips.py` derive the repo root from `parents[2]` of the file — if you move a script, fix that.
- **Exit codes are deliberate; do not "fix" them.** `run_all.py` exits 1 only when a suite could not run; cell failures still exit 0 (`conformance/scripts/run_all.py:19-24` and `conformance/scripts/run_all.py:297-302`). `run_cql.py` uses 2 for corpus integrity and 3 for a stale upstream-pending ledger, reserving 1 for "ran but cells failed" (`conformance/scripts/run_cql.py:53-59`). `run_dqm_bind.py` exit 2 means "could not run honestly", distinct from 1.
- **`conformance_log.log_file()` must keep reading `FHIR4DS_CONFORMANCE_LOG` at call time, not import time** — this is what lets in-process gate-integrity tests avoid writing the tracked log (FHIR4-45) (`conformance/scripts/conformance_log.py:11-20`).
- **CQL ledger discipline:** `UPSTREAM_PENDING_FIXTURES` is a ledger with hard expiry (`UPSTREAM_PENDING_EXPIRY`, 2027-03-10). A pending cell that starts passing, or an entry whose cell no longer fails, is a gate failure — update or delete the entry when you fix a fixture (`conformance/scripts/run_cql.py:641-650`, `conformance/scripts/run_cql.py:1284-1302` and `conformance/scripts/run_cql.py:1304-1310`). It is EMPTY today (the #183/#184 entries merged upstream and their cells pass); an empty ledger makes no claim and trips nothing, and the ledger audit rule is exercised on a synthetic non-empty ledger (`test_a_ledger_names_only_cells_its_corpus_still_asserts`). Its WASM counterpart is `fhir4ds/operations/tests/wasm_parity/known_gaps.json`: delete the matching `DESKTOP_DEFECT` entries in the same change, or Tier A fails with `STALE_REGISTRATION`.
- **A corpus cell has two shapes, read both:** `tests/testSchema.xsd` `Test` is exactly one of `<expression>` or `<library>` (a whole library, scored on the define its `<output name="...">` names; `invalid="semantic"` means "translation error expected" on either element). Every reader goes through `iter_corpus_tests` / `test_expression` / `translate_test_sql` (`conformance/scripts/run_cql.py:690-746`), including the WASM parity reader (`fhir4ds/operations/tests/wasm_parity/evaluators/cql.py::_translate`) — never re-read the XML for the expression alone. `<capability>` is declared metadata (inherited tests → group → test), recorded on the cell and the report, never a skip: the reference runner only types it (cql-tests-runner `src/models/test-types.ts`, no reader elsewhere in `src/`).
- **Never let the CQL corpus denominator shrink silently:** unparseable corpus files become failing sentinel entries; a missing/short corpus vs the manifest is exit 2 (`conformance/scripts/run_cql.py:119-172`, `conformance/scripts/run_cql.py:1140-1147`, `conformance/scripts/run_cql.py:1178-1194` and `conformance/scripts/run_cql.py:1259-1275`).
- **`run_all.py` verifies each child rewrote its report** (mtime_ns/size fingerprint) and retries a code-1 child once — keep child scripts writing a fresh report even when they fail (`conformance/scripts/run_all.py:89-154`).
- **Update the `SCRIPTS` table** in `run_all.py` when adding/removing a suite; include its report path and opt-out env var.
- **Keep report names stable** — `run_all.py` and `conformance_log._collect_stats` parse them, and `pending_upstream` cells are excluded from both passed and total there (`conformance/scripts/run_all.py:177-184`).
- **New DQM report keys:** underscore-prefixed keys (like `_summary`) are excluded from timing sums by design (`conformance/scripts/run_dqm.py:70` and `conformance/scripts/run_dqm.py:299`).

## Traps

- CWD-relative paths and `os.getcwd()` in `sys.path` (`conformance/scripts/run_viewdef.py:22`; `conformance/scripts/run_fhirpath.py:16-18`); `conformance_log.LOG_FILE` is CWD-relative (`conformance/scripts/conformance_log.py:8`).
- `run_viewdef.py`'s regex SQL rewrites are load-bearing and fragile: `FROM <any> t` is blindly rewritten, and `_add_resource_type_filter` must run after `_adapt_sql_for_resources_table` (`conformance/scripts/run_viewdef.py:87`, `conformance/scripts/run_viewdef.py:102-107` and `conformance/scripts/run_viewdef.py:129-131`).
- `expectError` tests auto-pass in `run_fhirpath.py` and `run_viewdef.py` — a broken environment can look green (`conformance/scripts/run_fhirpath.py:93-100`; `conformance/scripts/run_viewdef.py:196`).
- Comparators are tolerant by design: `run_fhirpath_r4.py` unwraps single-element lists, tolerates 0.0001, substring-matches dates, and counts `KNOWN_SPEC_OVERRIDES` failures as passes (`conformance/scripts/run_fhirpath_r4.py:501-530` and `conformance/scripts/run_fhirpath_r4.py:653-663`); `run_cql.py` prefix-matches date strings (`conformance/scripts/run_cql.py:547-572`). Don't tighten or loosen these without checking the corpus.
- OMOP pins: exactly 5 `drug_exposure__<arm>` arms, `person_id == hash('pat-001') & 9223372036854775807`, source table named `resources` (`conformance/scripts/run_omop.py:123` and `conformance/scripts/run_omop.py:160-174`).
- IPS quirks: hardcoded timestamps, `VIEW_FILES` computed at import time, floors are floors not equality (`conformance/scripts/run_ips.py:40`, `conformance/scripts/run_ips.py:296`, `conformance/scripts/run_ips.py:305` and `conformance/scripts/run_ips.py:311-312`).
- Global side effects on import: UserWarnings suppressed in `run_all.py` and `run_cql.py` (`conformance/scripts/run_all.py:36`; `conformance/scripts/run_cql.py:23-24`); `run_dqm_bind.py` mutates `sys.argv` (`conformance/scripts/run_dqm_bind.py:43`); `run_dqm.py` raises/restores the recursion limit (`conformance/scripts/run_dqm.py:87-96`).
- Same-named but unrelated `compare_results` / `normalize_value` functions exist in several runners and `benchmarks/runner/comparison.py` — grep before refactoring.
- `evaluate_fhirpath(use_rust=True)` imports `fhirpath_rs`, which does not exist (`conformance/scripts/run_fhirpath_r4.py:454`).
- `run_cql_tests_runner.py` has a 0.2 s sleep instead of a readiness check, `_free_port` can lose the port, and "not-run" exits 0 (`conformance/scripts/run_cql_tests_runner.py:50`, `conformance/scripts/run_cql_tests_runner.py:80` and `conformance/scripts/run_cql_tests_runner.py:216-219`).
- Zero-division in standalone summaries when no tests are found (`conformance/scripts/run_fhirpath.py:245`; `conformance/scripts/run_viewdef.py:261`).
- DQM: `--audit` failures do not fail the suite; `SKIP_ON_FAILURE` measures are dropped before counts are printed (`conformance/scripts/run_dqm.py:107-117`, `conformance/scripts/run_dqm.py:159` and `conformance/scripts/run_dqm.py:217-220`).

## Tests

These scripts have no tests directory of their own. Their gate machinery is exercised by tests elsewhere in the repo, e.g. `fhir4ds/cql/tests/integration/test_cql_corpus_gate_integrity.py` and `fhir4ds/cql/tests/unit/test_run_cql_comparison.py` (run with `python3 -m pytest <that path> -q`; not verified here beyond file existence). The scripts themselves are run directly, e.g. `python3 conformance/scripts/run_cql.py` from the repo root, or all at once via `python3 conformance/scripts/run_all.py`.

