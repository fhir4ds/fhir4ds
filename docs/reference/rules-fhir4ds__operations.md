# Rules — Operations layer and MCP

Rules a maintainer must keep, moved VERBATIM from `fhir4ds/operations/AGENTS.md`. Each entry keeps its id
(`OP###`) so older notes that cite a section still resolve.
Not auto-loaded into any agent's context; the package `AGENTS.md` links here.

| id | title | package |
|---|---|---|
| OP002 | Purpose | fhir4ds/operations/AGENTS.md |
| OP003 | Structure | fhir4ds/operations/AGENTS.md |
| OP004 | Rules | fhir4ds/operations/AGENTS.md |
| OP007 | WASM parity gates (Tier A + Tier B, AMUX-175 / 2026-11-24) | fhir4ds/operations/AGENTS.md |

<a id="OP002"></a>

## Purpose

The operations layer defines every user-facing engine capability **once**
(`fhir4ds/operations/`), returning typed, versioned envelopes
(`schema: 1`). Adapters are thin: the `verify` CLI
(`fhir4ds/cli/verify.py`), the MCP stdio server (`fhir4ds/mcp/server.py`,
optional `[mcp]` extra), and future surfaces (browser studio worker).

FDD: `fhir4ds-private/docs/architecture/plans/FEATURE_OPERATIONS_LAYER.md` (v3.2).


<a id="OP003"></a>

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


<a id="OP004"></a>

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
  cancellation around DuckDB); no CLI command carries a `--timeout-seconds`
  option (`fhir4ds verify` lost its unenforced one).


<a id="OP007"></a>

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
  ledger entry (its three registered cases are GREEN on 2.0.1 and are then reported as
  `STALE_REGISTRATION`). Moving the gates' CI jobs to 3.11 means regenerating the one and
  re-examining the other entry wholesale. (`DateTimeToString2`, the fourth case that sentence
  used to name, was removed 2026-12-26: it no longer reproduced even on the 1.5.6 pair.)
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
  `shipped_bundles.stale_sources` checks committed compiled-source and build configuration
  fingerprints (WP-63). Changes to `extensions/common` build inputs
  stale both bundles. See [WASM source provenance invariants](invariants-extensions.md#FHIR4-143-WASM).
  The reference file is byte-identical to the generator output and every overlay statement
  is a registered gap (T8).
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

