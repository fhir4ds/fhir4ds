# fhir4ds.operations + fhir4ds.mcp — AGENTS.md

## Purpose

The operations layer defines every user-facing engine capability **once**
(`fhir4ds/operations/`), returning typed, versioned envelopes
(`schema: 1`). Adapters are thin: the `verify` CLI
(`fhir4ds/cli/verify.py`), the MCP stdio server (`fhir4ds/mcp/server.py`,
optional `[mcp]` extra), and future surfaces (browser studio worker).

FDD: `fhir4ds-private/docs/architecture/plans/FEATURE_OPERATIONS_LAYER.md` (v3.2).

## Structure

- `operations/envelopes.py` — Diagnostics/DiagnosticCode/ErrorLocation,
  LibraryText/DatasetSpec/TestsInput + strict `*_from_dict` parsers,
  `_EnvelopeFields` mixin (`schema`, `ok`, `passed`, `diagnostics`).
- `operations/errors.py` — total engine-error → code mapping
  (`diagnostic_from_exception`); `OperationError` for internal call-shape
  errors.
- `operations/library_sources.py` — §3.3.1 resolution chain: inline →
  bundled (`importlib.resources` over `fhir4ds/cql/resources/cql/*.cql`)
  → adapter extras → typed NOT_FOUND. Explicit beats implicit (inline
  overrides bundled same-name).
- `operations/capabilities/` — parse (`include_ast=True` exposes a
  dataclass-walked statement-tree dict), translate (stateless;
  `audit_mode` = none|population|full + `patient_ids` pushdown +
  `output_columns` aliasing — output_columns/patient_ids require the
  population shapes and are rejected on the CTE shape);
  dataset_ops, evaluate, run_tests, explain (conn-taking);
  validate.py (`validate_resource` — loader-guard reuse, validate⇒loads
  invariant) and schema.py (`resource_schema` — R4 StructureDefinition
  snapshot reader) added by the CQL Cleanroom cycle (stateless);
  compare.py (`compare_evidence` — baseline/current population diff;
  `evidence_payload_from_dict` STRICTLY accepts a single
  EvidenceResult envelope, a `{"patients": {...}}` collection, or a bare
  `{pid: {"populations": ...}}` map — anything else is an input_error
  naming the found shape; `null` populations are preserved (flipped
  domain); rows sort deterministically patient-then-column).
- `mcp/server.py` — FastMCP stdio; `build_server()` is the test seam.
  stdout is redirected to stderr at boot (JSON-RPC owns stdout).
  Single active dataset; stale handles → typed `not_found`. Session
  include cache under caller-supplied libraries (explicit wins).
  `compare_evidence_tool` is stateless (no dataset handle).
- Browser adapter: `web/cql-cleanroom` (third adapter after CLI/MCP) —
  Pyodide runs the stateless capabilities; duckdb-wasm executes the
  translated SQL behind a TS executor emitting the same schema:1
  envelopes (exact-SQL doctrine: SQL runs VERBATIM; no client-side
  rewriting). Parity is enforced by the three-way matrix legs
  (run_tests AND compare_evidence) and the vitest envelope-parity
  gate. E2E needs the built app served on :5176
  (`npx vite preview --port 5176 --strictPort`); legs skip cleanly
  when tooling/preview is absent.
- Macro sync: `web/cql-cleanroom/src/lib/cql-macros.ts` is GENERATED from the desktop
  catalog by `operations/tests/wasm_parity/macro_bundle.py`; hand-written bodies live
  only in `cql-macros.overlay.ts` next to it. Step 0 (T8) fails when the file is not
  byte-identical to the generator output; `test_macro_sync.py` only checks that the
  exported name set matches the file.
- CLI: `verify --evidence PATH` writes the multi-patient populations
  artifact; `verify --baseline PATH` compares it against the current
  evaluation (exit 2 on missing/invalid baseline file).

## Rules

- **Adapter-only**: no engine module modifications. Operations import
  existing public APIs (`parse_cql`, `evaluate_measure`,
  `FHIRDataLoader`, translator); adapters import operations only.
- **No session/argv/process state in operations core** — operations are
  `(inputs, conn) -> envelope`.
- **Codes are the contract**: every failure path yields
  `Diagnostics(code=...)`; `detail` carries type names; structured
  engine fields (`expected`/`found`, `symbol`, `feature_name`) ride in
  `data` — never regex message strings.
- **`ok` vs `passed`**: `ok` = execution succeeded; `passed` = test
  assertions held (run_tests only). CLI exit 1 covers both.
- **TIMEOUT code is reserved** — never emitted in v1 (no fake
  cancellation around DuckDB); `--timeout-seconds` is validation +
  wall-clock reporting only.

## Known fragile areas

- `evaluate.py:_evaluate` materializes inline libraries to a temp dir
  because `evaluate_measure` is path-based; `dataset=None` means "use
  the connection's loaded state" (MCP post-load flow).
- `explain_patient` unwraps audit-dict population values
  (`{'result': bool, 'evidence': [...]}`) — audit_mode="full" shape.
- `run_tests` resolves case targets through output_columns THEN raw
  column names THEN define-name columns; unknown patient/define is a
  case failure with `reason`, never a crash.
- The capability-matrix test
  (`operations/tests/test_capability_matrix.py`) is the parity
  definition: CLI subprocess vs in-process MCP client vs the browser
  cleanroom leg (vite preview on :5176, env-injected fixture) on the
  shared fixture. Adapter changes must keep it green; the cleanroom leg
  extends it without changing the fixture. The cleanroom leg skips on
  environment availability (no npx/node_modules/preview).
- **Macro-sync contract**: a translator macro is browser-supported only if the
  generator emits it or the real browser answers the same name natively
  (`wasm_parity/browser_catalog.json`). Change a macro body, then run
  `python -m fhir4ds.operations.tests.wasm_parity.macro_bundle --write` and commit the
  regenerated file; a macro that cannot be emitted must be registered in the ledger
  (`MISSING_IN_BROWSER`). `BROWSER_MACRO_GAP_ALLOWLIST` no longer exists.
- **translate_cql modes**: `audit_mode='none'` (CTE shape) |
  `'population'` (plain-boolean population SQL) | `'full'` (audit
  structs + patient_ids pushdown); `output_columns` aliases final
  columns (population/full only — impossible combos raise OperationError
  → `evaluation_error` envelope). Unknown define names in
  output_columns surface the engine's error listing available
  definitions.
- `TranslateResult.column_types`/`definitions` carry cql_type_ref
  metadata; `evaluate_library` recovers it via `_definition_meta_map`
  (stateless re-translation) — do not reintroduce the degenerate
  `_column_types(None, ...)` path.

- `compare_evidence` classifications are presence-typed: `moved` =
  both-present value change; `added`/`removed` = one-side absence;
  `flipped` = bool↔null transition. `from`/`to` carry VALUES only
  (bool|null) — presence lives in the classification enum. Nulls are
  preserved end-to-end (never normalized to false).
- `evidence_payload_from_dict` is STRICT: accepts a single
  EvidenceResult envelope (with `patient_id` + `populations`), a
  `{"patients": {...}}` collection, or a bare `{pid: {"populations":`
  `...}}` map; anything else raises ValueError naming the found shape.
- CLI `verify --evidence PATH` writes the per-patient populations
  artifact; `--baseline PATH` prints the compare_evidence delta
  (missing/invalid baseline file → exit 2).
- The macro-sync contract is enforced by Step 0 (T3–T5, T8) in
  `test_wasm_parity_step0.py`: a desktop macro without a browser counterpart, a
  same-name macro with a different body, or a hand edit of the generated
  `cql-macros.ts` fails CI with a ready-to-paste ledger entry.

## Validation

```bash
python3 -m pytest fhir4ds/operations/tests fhir4ds/cli/tests fhir4ds/mcp/tests -q
```

MCP tests skip cleanly when the optional `mcp` package is absent
(`pytest.importorskip`).

## WASM parity gates (Tier A + Tier B, AMUX-175 / 2026-11-24)

The browser apps run translated SQL on duckdb-wasm with **C++ wasm extension bundles plus
`cql-macros.ts`**, not on desktop DuckDB. These gates keep that surface honest.
Code: `fhir4ds/operations/tests/wasm_parity/`. Plan:
`FEATURE_WASM_PARITY_TEST_INFRA.md`. Reports: `tests/output/wasm-parity/*.{json,md}` (gitignored).

- **The browser engine is DuckDB 2.0.1** (2026-12-04, duckdb-wasm `1.33.1-dev129.0`). On
  Python >= 3.11 with Python duckdb 2.0.1 the desktop side is the SAME release (the
  `.duckdb201_extension` slot, added 2026-12-05) and every gate is strict: whole CQL corpus
  1,965 GREEN / 0 parity gaps on the real engine, Tier C all green. The gates' CI jobs run
  Python 3.10, where only the 1.5.x line has wheels, so THERE the desktop is 1.5.6 and
  Tier B's catalog comparison pins the known differences per engine pair
  (`tier_b.ENGINE_MACRO_DIFFS`: 35 bodies + 9 builtins for 1.5.6 -> 2.0.1; 1 body + 2 builtins
  for 2.0.0 -> 2.0.1). Two files can match ONE desktop engine and are made on 1.5.6 (what CI
  runs): `cql-macros.ts` (generated from the desktop catalog; a 3.11 / 2.0.x run reports
  `TS_BODY_DRIFT` on 16 macros until regenerated there) and the `cql-engine-diff-duckdb-2-0-1`
  ledger entry (three of its four cases are GREEN on 2.0.1 and are then reported as
  `STALE_REGISTRATION`). Moving the gates' CI jobs to 3.11 means regenerating the one and
  shrinking the other to `DateTimeToString2`.
- **Playwright reuses whatever listens on its port outside CI** (`reuseExistingServer`). On
  this machine another checkout often holds `web/cql-cleanroom`'s 5176, and a run from a
  worktree then tests THAT build while reporting this tree's spec names. Check
  `ss -ltnp | grep 5176` and the server's cwd before trusting a cleanroom e2e result.
  `web/cql-clinic` (5177) and `web/viewing-room` (5177 too) have the same trap. Run a suite
  on a free port through a temporary config that overrides only `baseURL` and `webServer`.
- **The website suite needs a DEV server** (2026-12-09). Its config starts `docusaurus serve`,
  which sends no COOP/COEP headers, so outside CI every test that needs cross-origin isolation
  can only pass by reusing a `docusaurus start` on port 3000 (that is where the headers come
  from, `docusaurus.config.ts`). On a port of your own, start `docusaurus start --port <p>` and
  pass `PLAYWRIGHT_BASE_URL=http://127.0.0.1:<p>/`. Against `docusaurus serve` 12 tests fail
  before reaching anything; against a dev server 30 pass and the 4 that fail are dev-server
  artifacts (the webpack overlay iframe intercepts clicks, the SMART callback origin lacks the
  headers, auto-coding hits 30 s in dev mode).
- **`LOAD` of a side module does not work under Node** (duckdb-wasm's Node worker): a 10 s
  timeout on the 1.5.5 core, "could not be fetched" on 2.0.1. Pre-existing, not an upgrade
  regression. `web/wasm-demo/test-extension-load.mjs` now exits 1 when that happens (it used to
  print "failed" and exit 0); the browser (Tier B) is the referee for LOAD.
- **T9 / T10: every deployed snapshot is ONE DuckDB release** (2026-12-09, PR #57 review).
  Rebuilding the side modules had overwritten the copies inside four COMMITTED snapshots whose
  engine and JavaScript were still 1.5.5, and the Bulk Publish demo asked for engine files that
  were never shipped; T7 stayed green because each side module matched its SOURCE copy.
  `wasm_parity/snapshots.py` reads a release from a binary as the highest KNOWN
  `vX.Y.Z` it contains (the bundle-slot ABIs plus the wasm manifest's `duckdb_abi`; the cores
  embed third-party versions and a table of older storage versions, so no other reading is
  sound) and fails on a stale engine, a side module newer than its snapshot's engine, old
  JavaScript beside a 2.x engine, a 2.x app without the session settings, or a hand-deployed
  `workers/` directory missing the engine files the source names. None of it is registrable.
  T10 fails on a second copy of the session statement, on twins that disagree, or on a
  connection file that does not call `applyCqlSessionSettings` after `connect()`. The engine
  file names and the statement live in `web/shared/duckdbSession.ts`, with a plain-JS twin
  `duckdbSessionPlain.mjs` for the Node scripts (a DIFFERENT basename on purpose: with the same
  one, tsc resolved the `.ts` and Vite bundled the `.mjs`).
  `contract.evaluate_files` now RAISES on a kind it has not been told about; it used to drop
  them, and T9's first run was green with 19 findings on the floor.
- **Rebuild the snapshot whenever an app's source changes**: the clinic and the viewing room
  have no deploy script (mirror the app's `dist/` to `web/website/static/<app>`), the cleanroom
  has `scripts/deploy_cleanroom_app.sh`. A rebuilt `dist/` is byte-identical to the deployed
  one, so `diff -rq` is the check. `web/viewing-room` fetches `assets/monaco.css`, which its
  build does not emit (pre-existing; the fetch is caught).
- **The reference bundle is generated**: `web/cql-cleanroom/src/lib/cql-macros.ts` (149
  statements: 148 emitted from the desktop catalog + `Coalesce` from the hand-written
  overlay `cql-macros.overlay.ts`). The source of truth is the desktop catalog text after
  full registration; the portability oracle is the REAL browser catalog
  (`wasm_parity/browser_catalog.json`, captured by Tier B B7). 76 desktop macros whose
  body calls a Python UDF are left out because the browser answers the name natively;
  one (`setvariable`) cannot be emitted and is registered. Every other
  `web/*/src/lib/cql-macros.ts` must be byte-identical to it (T6). It is loaded through
  node, never re-parsed by regex.
- **Two browser surfaces.** The *simulator* (Tier A) = desktop DuckDB + the x86 bundles + the
  reference statements: it proves the contract and runs the official corpora cheaply. The
  *real engine* (Tier B) = headless duckdb-wasm + the **shipped** wasm bundles: only it sees
  the binder, the planner, the Arrow transport and bundle staleness. Tier A cannot replace
  Tier B: the two fail different cases.
- **Step 0 (T1–T8)** `test_wasm_parity_step0.py`: reference parses; simulator is
  faithful; no wasm-only macros; same-name macros have equal bodies; every desktop macro
  is in the reference or natively provided; app bundles identical; shipped `.wasm` copies
  are one known set (`fhir4ds/wasm_extension_bundles.json`,
  `scripts/build_wasm_extensions.py --verify`) AND were built from the C++ at `HEAD` —
  `shipped_bundles.stale_sources` compares the manifest's source-tree hashes
  (`source.<name>_source`, `source.common_source`) with `git ls-tree HEAD`, then checks
  unequal trees for build-input differences while excluding `AGENTS.md` guidance.
  The builder also records filtered input-tree digests, which support shallow
  checkouts without changing the original build provenance. A changed build
  input in `extensions/common` stales both bundles; `STALE_WASM_SOURCE` cannot be registered (it is
  not a ledger kind), the only remedy is the rebuild, and git that cannot answer never
  accuses; the reference file is byte-identical to
  the generator output and every overlay statement is a registered gap (T8).
- **Tier A** `test_wasm_parity_tier_a.py`, one ratchet test per suite, each reusing the official
  runner's own comparator: CQL (2,043 at corpus `0a8f7d3`, vendored in git),
  ViewDefinition (144), OMOP (38), and FHIRPath R4 (1,001 of 1,191 tests evaluable; the
  other 190 are gated with a reason — see the fragile area on XML inputs).
  Identical SQL runs on desktop and on the simulator; outcomes `GREEN`, `PARITY_GAP`,
  `BROWSER_ONLY_PASS`, `BOTH_FAIL`, `ENGINE_DIFF`, `TRANSLATE_DIFF` (must be zero, cannot be
  registered), `TRANSLATE_ERROR` (reported only).
- **Tier B** `test_wasm_parity_tier_b.py` (~30 s): B1 real catalog (macro bodies equal the
  simulation; the exact staleness list), B2 version pins, B3 curated families equal
  desktop, B4 Arrow transport envelope, B5 opt-in whole CQL corpus on real duckdb-wasm
  (`FHIR4DS_WASM_FULL_CORPUS=1`, ~35 s), B6 the whole evaluable FHIRPath R4 corpus
  desktop vs real, B7 the committed browser catalog describes this real engine.

### The ledger is the policy (`known_gaps.json`)

Register or fix — never ignore. Every non-green case is attributed to the browser names its
SQL emits (a set difference on the SQL text, never error-text parsing). An unregistered gap
fails the gate and prints a ready-to-paste entry. Registrations expire (90 days; 30 for
principle kinds `TS_BODY_DRIFT` / `WASM_ONLY_MACRO` and for in-flight desktop defects). A
registration whose gap no longer reproduces fails the gate (remove it). `WASM_ONLY_MACRO`
additionally needs `approved_by`: the browser must not have a macro desktop does not have.
A **case-level entry names the surface** it was observed on (`simulator` | `real`, or none for
both); a desktop defect reproduces whenever the desktop verdict fails, whichever surface it is
compared with.

### Running

```bash
# Step 0 + Tier A + selftest (capped like every DuckDB-touching suite)
PYTHONPATH=$PWD bash scripts/capped.sh 16 8 python3 -m pytest \
  fhir4ds/operations/tests/test_wasm_surface_parity.py \
  fhir4ds/operations/tests/test_wasm_parity_step0.py \
  fhir4ds/operations/tests/test_wasm_parity_tier_a.py \
  fhir4ds/operations/tests/test_wasm_parity_selftest.py -q -p no:cacheprovider
# Tier B: WITHOUT the cap (chromium cannot start under `ulimit -v`), light
PYTHONPATH=$PWD python3 -m pytest fhir4ds/operations/tests/test_wasm_parity_tier_b.py -q
python3 -m fhir4ds.operations.tests.wasm_parity.report [--suite cql] [--tier-b]
# The reference macro bundle is generated; after changing any macro body:
PYTHONPATH=$PWD python3 -m fhir4ds.operations.tests.wasm_parity.macro_bundle --check   # CI default
PYTHONPATH=$PWD python3 -m fhir4ds.operations.tests.wasm_parity.macro_bundle --write   # regenerate
FHIR4DS_WASM_NODE_MODULES=<checkout root> PYTHONPATH=$PWD python3 -m \
  fhir4ds.operations.tests.wasm_parity.macro_bundle --capture-browser               # after a bundle rebuild
# fhir4ds/operations/tests/test_wasm_parity_macro_bundle.py holds the generator's unit tests
```

`FHIR4DS_REQUIRE_WASM_PARITY=1` and `FHIR4DS_REQUIRE_WASM_REAL=1` turn "environment input
missing" skips into failures (CI). A lane worktree has no `node_modules`: point
`FHIR4DS_WASM_NODE_MODULES` at a checkout root that ran `npm install` in `web/cql-cleanroom`.

### Known fragile areas

- **The reference bundle is a build artifact (WP-1, 2026-11-25).** Never edit
  `web/cql-cleanroom/src/lib/cql-macros.ts`; run `macro_bundle --write`. Step 0 T8 compares
  the file with the generator output, so a hand edit or a macro change without regeneration
  fails the python CI job. The only hand-written statement is the approved 2-argument
  `Coalesce` in `cql-macros.overlay.ts`; an overlay statement for a macro that is neither
  blocked nor approved is a T8 violation.
- **duckdb-wasm registers its statically linked extensions lazily.** The real engine lists
  987 function names at boot and 1,188 after `LOAD json, parquet, core_functions, icu,
  autocomplete, httpfs`. The browser catalog is captured AFTER loading them (B7 proves the
  capture describes the current engine), and ICU is available there. Recapture with
  `--capture-browser` after every wasm bundle rebuild; T8 refuses a catalog whose recorded
  bundle hashes differ from the manifest.
- **`macro_bundle.py` facts that are easy to get wrong.** Parameter DEFAULT values are not in
  DuckDB's catalog (`Slice(lst, start := 0, the_end := NULL)`), so the generator replays
  `register_all_macros` through a recording proxy. `AS alias(column)` is a table alias with
  columns, not a call: the list-equality macros' `_cql_contains_u(item)` looked like five
  Python helpers in a regex spike and are pure SQL. DuckDB prints a boolean constant in a
  macro body as `true` when it bound the body at creation and as `CAST('t' AS BOOLEAN)` when
  it stored the text as written; `surfaces.normalize_definition` folds both before any
  comparison. Macro names that are SQL keywords (`And`, `First`, `Mode`, `Skip`, `Trim`, …)
  are quoted. `CREATE MACRO IF NOT EXISTS` is silently ignored for a name DuckDB already
  defines (`Abs`, `Concat`), so those are emitted with `CREATE OR REPLACE MACRO`.

- **The whole of `fhir4ds/operations/tests` runs in the PR CI job (WP-4, 2026-11-25).** The
  python job installs the optional `serve` extra because `test_api_surface_contract.py` freezes
  that public package. Without an extra its tests SKIP with the reason (`optional extra 'serve'
  is not installed here`) instead of failing on the environment; the skip is keyed on the
  extra's own imports (`fastapi` / `uvicorn`, and `pandas` for `fhir4ds.dqm`), so an
  installed-but-broken package still fails. Before this, a run without the extras failed on
  `test_all_names_importable[fhir4ds.serve]` and on `test_wasm_parity_tier_b.py::test_b3_report`,
  which assumed the family tests had run first; that test now runs any missing family itself
  and skips with them when the engine is unavailable. The ViewDefinition gate needs
  `jsonschema` (the official runner's report validation); CI installs it, and the gate reports
  it as a missing input.
- **Two flags, two jobs.** `FHIR4DS_REQUIRE_WASM_PARITY=1` (python job) makes a missing
  Step 0 / Tier A input fail. `FHIR4DS_REQUIRE_WASM_REAL=1` (cleanroom job) does the same for
  the real engine, and it is the ONLY flag that governs the Tier B / Tier C fixtures: the
  python job has no `node_modules` and no chromium, so those tests skip there. The first WP-4
  CI run had the fixtures fail on either flag and 19 Tier B/C tests errored in the python job.
- **CI installs the `mcp` extra, so the MCP tests RUN.** The first two WP-4 CI runs failed
  them with `ModuleNotFoundError: No module named 'mcp.server.fastmcp'; 'mcp.server' is not a
  package` (extra installed) or an `ImportError` for the missing extra (not installed). Root
  cause, from the CI log: `fhir4ds/dqm/tests/unit/test_iter7_qa_regression.py` put
  `Path(__file__).parents[3]` first on `sys.path`. That is the `fhir4ds` PACKAGE directory, not
  the repo root, so for every test that ran later in the same process `import mcp` resolved to
  `fhir4ds/mcp`, whose `server` is a module and not a package. It now uses `parents[4]`. The
  same pass fixed `test_evol_v0026_d9_explorer.py`, which put `~/src/fhir4ds` (a developer's
  main checkout) first on `sys.path`, so in any worktree every later import came from another
  tree. RULE: a test never puts the package directory or a home-directory checkout on
  `sys.path`; from `fhir4ds/<pkg>/tests/<dir>/` the repo root is `parents[4]`. Know the symptom
  class: `pytest.importorskip("mcp")` PASSES on the shadow and the failure appears inside the
  code under test.
- **Chromium and the memory cap.** `scripts/capped.sh` sets `RLIMIT_AS`; chromium's V8 sandbox
  reservation then fails with SIGTRAP. The engine detects a capped address space and reports an
  environment input (run Tier B uncapped). The hard limit cannot be lifted for a child.
- **Each real-engine job is a fresh browser and a fresh in-memory database.** Nothing registered
  in one job survives into the next: `RealWasmEngine.use_reference()` re-registers the
  reference macros in every boot. Statements that must share state (CREATE, INSERT, SELECT) go
  in ONE `run([...])` call.
- **Wasm side modules resolve relative to the main `duckdb-base.wasm` directory** (it was
  `duckdb-eh.wasm` before the 2.0.1 build), not the
  registered URL: the bundles must be staged beside it (`real_engine._stage`).
- **Move values as VARCHAR + `typeof()`.** Under the apps' `castBigIntToDouble` flag the Arrow
  path rounds BIGINT/UBIGINT silently beyond 2^53 and delivers HUGEINT/DECIMAL as the UNSCALED
  128-bit limbs (scale dropped) and DATE/TIMESTAMP as milliseconds (B4 pins this). The official
  comparator receives values rebuilt from text (`run_cql.rebuild_test_value`); its list/struct
  text parser is the only place that rendering is interpreted.
- **Attribution must see quoted calls.** Translated SQL emits `"Distinct"(...)`, and
  `"Coalesce"(NULL, 1)` hides a browser macro behind a builtin spelling the shared helper
  ignores. `surfaces.emitted_names` collects quoted calls itself.
- **`CREATE MACRO IF NOT EXISTS` is silent in the browser.** A reference statement whose name
  collides with an engine builtin (`Abs`) does not create a macro and does not fail; T1's
  "every statement executes" cannot see it. Names that must be the bundle's own need
  `CREATE OR REPLACE MACRO`.
- The official runners rewrite tracked `conformance/reports/*` when executed: restore them
  (`git checkout -- conformance/reports`) after a byte-identity check.
- **The FHIRPath R4 suite evaluates 1,001 of 1,191 tests on the native UDF; 190 are gated with a
  reason** (153 official runner exclusions, 36 that expect an error — the UDF surface is
  non-strict by doctrine — and 1 shadow-node case). The inputs are TYPED FHIR JSON. 999 R4
  tests name an XML example, and FHIR XML carries every value as a string attribute
  (`<active value="true"/>`), so a conversion by tag name hands the UDF `"true"` where FHIR
  says a Boolean is, and `Patient.active.is(boolean)` is false. The first run filed 119 of
  those as desktop defects; they were the harness. `wasm_parity/typed_examples.py` generates
  `examples-typed/<name>.json` from the official R4 StructureDefinitions
  (`~/.fhir/packages/hl7.fhir.r4.core#4.0.1`); decimals keep their authored digits (`9.5e2`
  stays `9.5e2`) because the evaluator hands the file TEXT to the UDF — a Python round trip
  would turn `9.5e2` into `950.0`. Input resolution is the official runner's
  (`run_fhirpath_r4.load_resource_file`): a JSON twin with real content wins over an XML stub
  (`questionnaire-example.xml` and `valueset-example-expansion.xml` are stubs). After the
  corpus is re-synced, regenerate with
  `python -m fhir4ds.operations.tests.wasm_parity.typed_examples`; the manifest records each
  XML source's sha256 and `test_wasm_parity_typed_examples.py` fails on a stale or missing
  conversion. The 12 tests where the native UDF disagrees with the Python core on typed
  inputs are registered: high/lowBoundary with exponent decimals and offset DateTimes (9),
  and `unescape('json')` (3).
- Suite evaluators share one connection per surface: each owns its `resources` table shape
  (`CREATE OR REPLACE`). `conformance/scripts/*.py` import their siblings as top-level modules.

### Tier C — real measure population SQL on real duckdb-wasm (2026-11-24, now a gate)

`wasm_parity/tier_c.py` + `test_wasm_parity_tier_c.py`. Per measure: translate and run it on
desktop through the DQM conformance harness (in a CAPPED child process — one process per
measure bounds the loader's memory), export every table the SQL reads plus the ValueSet codes,
and in ONE real-engine job create them, insert the rows, fill the native ValueSet cache the way
the loader and the cleanroom app do, and run the IDENTICAL SQL. Compare per patient and column
as text: a boolean column that differs, a different patient set or a different value is a gap;
another list order or another instant spelling (`2025-10-01 08:00:00+00:00` vs
`2025-10-01T08:00:00.000Z`) is not. A failing measure must be registered in `known_gaps.json`
as a case-kind entry with `suite` (`qi-core-2025`, `us-core-2025`) and `surface: "real"`; a
fixed measure makes its registration STALE and the gate refuses until it is deleted.

- **Per PR** (cleanroom job in `ci.yml`): the curated set `tier_c.CURATED` — small fast measures,
  CMS159 (the FHIR4-15 repro) and the three measures that carry a known real-only defect, so a
  fix flips them and the ledger flags the registration.
- **Scheduled** (`conformance.yml`, `wasm-parity` job, timeout 150 min): two steps, one per
  suite, each `FHIR4DS_WASM_TIER_C_SUITE=<suite>` over every measure — `qi-core-2025` (47
  measures: ~8 min to translate + ~12 min on the real engine here) and `us-core-2025` (74
  measures: ~26 min + ~35 min; CMS136 alone emits ~22 MB of SQL). Each suite is its own step
  so one failing does not hide the other.
- **State after WP-6** (re-validated on the frozen dev `a1fc8dcd6f6` + WP-6 + the cql wasm bundle
  rebuilt from it, fixtures pinned at `90743945`, 2026-11-26; zero gaps on either suite):
  US-Core 2025 — all 74 measures translate and run, 33 identical and 41 order/instant-only;
  QI-Core 2025 — all 47, 25 identical and 22 order/instant-only. Before
  WP-6 each suite had one registered real gap (US-Core CMS136, QI-Core CMS986); see "order is
  part of the answer" below. Before that US-Core had 3 desktop TRANSLATE_ERRORs (CMS986,
  NHSNAcuteCare, NHSNGlycemicControl), fixed by the fhir4ds lane (FHIR4-56, FHIR4-60), and two
  real diffs fixed in the native engine (WP-5, below). A translation error cannot be
  registered, so the suite could only be scheduled once the last of those was fixed.
- **The desktop translation runs under its own cap** (`tier_c.TRANSLATE_MEMORY_GB`, default 40,
  env `FHIR4DS_WASM_TIER_C_TRANSLATE_GB`): `ulimit -v` bounds ADDRESS SPACE, which DuckDB
  reserves far beyond what it uses (CMS156 needs ~25 GB of address space for under 1 GB of
  RSS); at 16 GB the child died with exit 127 and no traceback, which reads like an engine
  failure. Do not lower it.
- Tier C is the referee for defects the name-level gates cannot see: a C++ BEHAVIOUR fix adds no
  function name, so Tier B's staleness check stays green while the browser still runs the old
  logic until the wasm bundles are rebuilt.

What the first suite-wide run found (QI-Core 2025, dev `a9845673e87` + rebuilt bundles; 45
measures ran, 24 byte-identical, 19 equal apart from list order / instant spelling):

- **CMS75 is WRONG in every browser (FHIR4-47).** Patient `f076026e-…` is in the Numerator on
  desktop and not on real duckdb-wasm (2 vs 1). A zero-width prevalence interval with a `Z`
  suffix sits exactly on the Measurement Period start; the Python `intervalOverlaps` says TRUE,
  the native one (x86 AND wasm) says NULL for a Z-suffixed bound against an offset-less peer.
  Browsers have no Python, so they are wrong.
- **CMS56 and CMS832 CRASH in every browser (FHIR4-48).** `More than one row returned by a
  subquery used as an expression`: the generated SQL has scalar subqueries that return several
  rows. The desktop DQM harness only survives because
  `fhir4ds/dqm/tests/conformance/database.py` sets
  `scalar_subquery_error_on_multiple_rows=false`; no web app does. Decision (fhir4ds lane):
  fix the lowering, never set the flag. **FIXED on dev 2026-11-25** (the lowering now emits
  single-row scalar subqueries): the next Tier C run on the merge found desktop and the real
  engine in agreement for both measures, flagged the two registrations STALE, and they were
  deleted. That flip is the gate doing its job: a registration is a claim about today, not a
  record of history.
- **ValueSet membership is EMPTY in three of the four apps (FHIR4-49).** Cold,
  `in_valueset(resource, path, url)` returns NULL for every row and every valueset-filtered
  retrieve is empty, with no error: the native function reads an in-process cache that only
  `cql_valueset_cache_add` fills. The desktop loader fills it; at the time only
  `web/cql-cleanroom` did (`src/lib/valuesetBridge.ts`). With the cache
  filled CMS159 gives 66 of 67 patients byte-identical to desktop (the 67th differs only in the
  order of an evidence list). **FIXED on dev 2026-11-25**: all four apps seed the cache through
  the shared `web/shared/valuesetBridge.ts` and banner an unseeded url (root `AGENTS.md`,
  "Browser ValueSet cache"). The gate still warms the cache itself, so it measures the engine,
  not the app wiring.
- **DuckDB prunes an unused scalar projection.** `SELECT count(*) FROM (SELECT
  cql_valueset_cache_add(...) FROM valueset_codes)` NEVER runs the function, because nothing
  reads its result. Any app code that loads ValueSets through an unread projection silently
  loads nothing.
- The CMS159 bind failure that motivated FHIR4-15/16 does not reproduce: the full population
  SQL binds and runs on real duckdb-wasm.
- Cost: INSERT literals carry ~98k codes in a few seconds; fine for a suite run. A bulk path
  (register a file buffer and `read_json`) only matters if the payloads grow.
**Fixed in the native engine (WP-5, `b734e58ae7d`, 2026-11-25):** the two US-Core real diffs
the first US-Core run found. CMS645 (patient `eeea0041`, Initial Population true -> false):
the native `CollapseIntervals*` treated a FHIR Period with no `start` as a closed (unbounded)
low bound and narrowed an unbounded end when merging; the Python authority makes a missing
start an OPEN null bound (unknown). CMS996 (patient `f6c7dbc1`, Denominator Exclusions
`[]` -> one encounter): native `cqlBefore` and its siblings substituted a Period operand's
low bound where the Python UDFs answer NULL. Desktop was unaffected by construction (Python is
the authority for those names), so only the no-Python parity legs and Tier C could see it —
which is why Tier C exists. Pinned by
`fhir4ds/cql/duckdb/tests/integration/test_wasm_period_point_parity.py`.

**WP-6 (2026-11-26): the last two real gaps were translator defects, wrong on desktop too.**
CMS136 (US-Core): `return all {period, periodStart} sort by periodStart` names an element of the
returned tuple. The translator resolved sort keys only against projected column aliases and
`let` variables, so the sort was dropped without a word and the list an aggregate iterates came
out in query-plan order: source order on desktop, reversed on duckdb-wasm for two same-day
requests. CMS986 (QI-Core): `"X" contains QualifyingEncounter` kept the define's LIMIT-1
demotion inside the membership test, so only the row the plan returned first could match;
desktop was dropping every other matching encounter as well. Fixes and rules: `fhir4ds/cql/AGENTS.md`,
"Order is part of the answer". Desktop cell diff, WP-6 against the frozen dev translator
(`a1fc8dcd6f6`) on the same fixtures: QI-Core 47,505 cells, 19 changed (all CMS986 evidence
lists, 3 columns for 10 patients, the earlier value contained in the new one); US-Core 85,317
cells, 0 changed; 15 and 66 cells order/instant-only (US-Core list columns whose order now
follows the id tie-break). No boolean and no non-list cell changed. DQM gates 47/47 and 73/73.
The FHIR4-72 hoist is pinned together with the WP-6 membership shapes in
`test_wasm_parity_list_operands.py`: list-binary operators consume only materialized `_cse_*`
operands, and the answers are the same on desktop and real duckdb-wasm across repetitions.
Reading a Tier C gap: check whether the `sort by`
reached the SQL that consumes the list before suspecting the engine. Still open (WP-11): a
define whose value is an aggregate fold over a listified tuple query is plan-sensitive on
DuckDB 1.5.6 (NULL inside the full population SQL); no measure in either suite shows it — Tier
C is clean on both — so it is not a gap today, only a trap for new CQL.


### Rebuilding the wasm bundles — what the first real run taught (2026-11-24)

`python3 scripts/build_wasm_extensions.py --build --extension cql|fhirpath -j 4` under a cap
(one at a time; ~1–2 min each here). Its first real run failed four times before it built;
every failure is now fixed in the script, and each is a trap for anyone rebuilding by hand:

- **No `cmake --fresh`.** The emsdk environment puts the system CMake 3.22 on the path and
  `--fresh` needs 3.24. The script parks the existing build directory instead (and restores it
  in `finally`, like `scripts/build_extension_bundles.py`).
- **Declare the platform.** Without `DUCKDB_CUSTOM_PLATFORM=wasm_eh` and
  `DUCKDB_EXPLICIT_PLATFORM=wasm_eh` the build compiles a probe and tries to RUN it to detect
  the platform, and that fails here.
- **Quote every configure argument.** `CMAKE_CXX_FLAGS` holds two flags with a space between
  them; unquoted through a shell it splits, `-fwasm-exceptions` reaches the compiler and
  `-DWEBDB_FAST_EXCEPTIONS=1` is silently dropped as an unused CMake variable. That flag governs
  exception interoperability with the browser engine, so the bundle would load and misbehave.
- **The emsdk environment is needed for the link step too**: the link rule calls `emcc` by name.
- **DuckDB sources without the network.** `dev` carries no gitlink for
  `extensions/*/extension-ci-tools`, and a plain `git submodule update --init` clones DuckDB
  over the network. An object-sharing clone of another checkout's copy works offline:
  `git clone --shared --no-checkout <other>/extensions/cql/duckdb extensions/cql/duckdb`,
  then check out the recorded commit; the `v1.5.5` tag comes with it. Remove the clone afterwards
  (800 MB per extension).
- **A rebuild makes every other tracked copy stale.** The built website snapshots
  (`web/website/static/{cql-cleanroom,cql-clinic-app,wasm-app,viewing-room-app}/{assets,extensions}`)
  and `fhir4ds/devserver/static-cleanroom/{assets,extensions}` hold copies of the bundles. They
  are in the manifest's `install` lists, so the script keeps them identical (the same bytes an
  app rebuild would produce for that one file). BulkPublishDemo's copies ARE installed since
  2026-11-25: dev unified its duckdb-wasm pin with the other apps, so the two directories under
  `web/website/static/bulk-publisher-app` are in the manifest's install lists and the
  `bundle-drift-bulk-publisher` registration was retired.
- `--verify` exits 0 on a clean tree. An exit 1 is a real copy drift or a stale bundle; read the
  lines it prints rather than assuming a known one.

### Baseline recorded (dev `87bece82a55`, corpus `f724ee4`, 2026-11-24)

**Since WP-1 Part A (dev `2d539924367`, 2026-11-25) the reference bundle is generated**: 149
statements, body drift 0 (was 53), desktop macros without a browser counterpart 1 (was 33:
`setvariable`). Tier A CQL on simulator AND real duckdb-wasm: GREEN 1,964, PARITY_GAP 2 (the
registered boundary null-precision pair), BOTH_FAIL 7, ENGINE_DIFF 42 (Python authority vs
native representation), TRANSLATE_ERROR 23 — before: GREEN 1,816 / PARITY_GAP 128. **Since the rebuild after
FHIR4-57/58 (dev `62f53a961ca`, 2026-11-26)** the real engine's CQL parity gaps are 0 (GREEN
1,966, BOTH_FAIL 7, ENGINE_DIFF 42, TRANSLATE_ERROR 23) and the FHIRPath R4 corpus is 1,001 of
1,001 green on the simulator AND real duckdb-wasm. The lines
below are the hand-written-bundle baseline and stay as history.

- Contract: 116 reference statements; 1 wasm-only macro (`Coalesce`); 53 same-name macros with
  a different body; 33 desktop macros with no browser counterpart; 73 names where the browser
  runs a native namesake of a desktop macro; 2 app bundles differ from the reference.
- Tier A CQL: 1,818 GREEN, 126 PARITY_GAP, 60 ENGINE_DIFF, 6 BOTH_FAIL, 22 translate errors.
- Tier A ViewDefinition 144/144 and OMOP 38/38 GREEN.
- Real engine, whole CQL corpus, BEFORE the wasm rebuild: 1,809 GREEN, 137 PARITY_GAP,
  58 ENGINE_DIFF — 17 cases were real-only and all were the stale shipped wasm bundle.
- Staleness list BEFORE the rebuild (x86 bundles provided, shipped wasm lacked):
  `comparable`, `cql_equivalent_in_valueset`, `fhirpath_equivalent_in_valueset`,
  `roundquantity`, `roundquantityto`, `cqlDateTimeEquivalentListElement`.
- AFTER the 2026-11-24 rebuild (both bundles, from dev `80a826eca2d`): the staleness list
  is empty and real duckdb-wasm gives exactly the simulator's numbers on the whole CQL
  corpus (1,816 GREEN, 126 PARITY_GAP, 60 ENGINE_DIFF, 8 BOTH_FAIL). No real-only gap is left.
- Re-triaged after the merge that vendored the corpus (`0a8f7d3`, 2,043 tests) and the rebuild
  from `9e67030c688`: simulator and real duckdb-wasm both give 1,816 GREEN, 128 PARITY_GAP,
  64 ENGINE_DIFF, 7 BOTH_FAIL, 23 TRANSLATE_ERROR, 5 gated. `CoalesceMoreThanFiveArgs` left the
  desktop-defect list there (FHIR4-44 made it a translation error) — the gate reported it as a
  stale registration, which is that rule working.
- Four reference macros are **broken everywhere**, simulator included: `AllTrue`, `AnyTrue`,
  `AllFalse`, `AnyFalse` call `system.bool_and(list)` / `bool_or(list)`, overloads no DuckDB
  1.5.x has (Binder Error).
