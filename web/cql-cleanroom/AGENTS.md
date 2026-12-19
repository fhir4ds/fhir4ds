# web.cql-cleanroom — working notes

Working rules for editing the CQL Cleanroom workbench (`web/cql-cleanroom/`). Architecture overview: [docs/architecture/web__cql-cleanroom.md](../../docs/architecture/web__cql-cleanroom.md).

## Where things are

- `web/cql-cleanroom/src/App.tsx` — the whole workbench orchestration (5768 lines). Almost all state, effects and handlers live here; components are presentational and receive everything as props. Expect to edit App.tsx for any cross-pane behavior.
- `web/cql-cleanroom/src/components/` — UI panes (NavRail, EditorPane, ResultsConsole, ComposerPane, MeasurePane, ResourceBuilderPane, …). `web/cql-cleanroom/src/components/nav/` holds drawer chrome; `web/cql-cleanroom/src/components/tabs/hosts.tsx` is the per-kind tab switch (the `library` kind deliberately returns null so Monaco stays mounted beside it).
- `web/cql-cleanroom/src/lib/` — pure modules: workspace model (cells, canvas, navSections, viewDerivation, verifyCompare, runHistory), engine transport (protocol, composeRun, measureReports, serverConnection, terminologyRuntime), interop (bundleIo, madiePackage/Export, share, attribution), editor support (cqlSymbols, cqlBuilder, monaco-*).
- `web/cql-cleanroom/src/state/workspace.ts` — `WorkspaceState` shape, IndexedDB save/load, v1→v9 migrations, zip export/import.
- `web/cql-cleanroom/src/workers/cleanroom.worker.ts` — the one engine worker (Pyodide + DuckDB-WASM).
- `web/cql-cleanroom/vite.config.ts` — wheel discovery, hash defines, COOP/COEP middleware, stable output names.
- `web/cql-cleanroom/scripts/build_omop_example.py` and `web/cql-cleanroom/scripts/build_analytics_demo.py` — example-package generators.

## Rules to keep

- Preserve nullable CQL definition results and apply the membership interpretation to population case tests and evidence envelopes. See [operation invariants](../../docs/reference/invariants-fhir4ds__operations.md#FHIR4-143).
- **INV-3**: population-role semantics come ONLY from the Measure resource — never add a hardcoded output-column alias map (`web/cql-cleanroom/src/App.tsx:198-204`).
- **INV-4**: run history never enters workspace zips or share links (`web/cql-cleanroom/src/state/workspace.ts:485`).
- **EXACT-SQL**: translated SQL runs verbatim on DuckDB-WASM; never regex-patch SQL in the worker (`web/cql-cleanroom/src/workers/cleanroom.worker.ts:11-15`).
- Every `WorkerRequest` type maps 1:1 to one `fhir4ds.operations` capability; `POPULATION_ORDER` and `DEFAULT_MEASURE_REPORT_VIEW` in `web/cql-cleanroom/src/lib/protocol.ts` are capability twins of Python constants — edit both sides together.
- `web/cql-cleanroom/src/lib/cql-macros.ts` is GENERATED — never hand-edit; hand-written macro SQL goes only in `web/cql-cleanroom/src/lib/cql-macros.overlay.ts` with a known_gaps.json ledger entry.
- `web/cql-cleanroom/src/lib/valuesetBridge.ts` must stay a pure re-export of `web/shared/valuesetBridge.ts`.
- Connected mode always evaluates server-side, even heartbeat runs; standalone uses the worker. `detectServer` failing must degrade to standalone without further /api/* calls.
- Use `workerRequest`'s response, not try/catch — its promise never rejects (`web/cql-cleanroom/src/components/BootOverlay.tsx:120-124`).
- Library/measure identity is the stable `lib_<n>` / `msr_<n>` id, never the array index.
- Menu outside-close must use `composedPath()`, not `contains` (shadow-DOM retargeting).
- Example zips must stay byte-deterministic (fixed zip metadata) — `--check` compares bytes.

## Traps

- `stripCellMarkers` must not trim (warm-cache byte-identity); the cell graph reads the RAW buffer, the stripped one composes an empty library (`web/cql-cleanroom/src/lib/cells.ts:72-73`, `web/cql-cleanroom/src/App.tsx:2029-2034`).
- The canvas entry id `vd_canvas` is constant — key the composer pane on `canvasLoadId`, not the entry id, or a previous document's drafts survive a load (REV-W-002).
- A View without `source` refuses the whole compose plan; absent MeasureReports fail the run (stale is only a warning).
- `workerRequest` boot gating: parsing is skipped while `enginePending`, or a pre-handshake parse boots Pyodide (~10 s) in a session that will use the server (`web/cql-cleanroom/src/components/EditorPane.tsx:458`).
- `isPristineWorkspace` must tolerate the auto-seeded `vd_default` view and empty `msr_0` expected reports, and is JSON-key-order sensitive (`web/cql-cleanroom/src/App.tsx:277-322`).
- Connected purity swap derives the swapped-in library id by name (`lib_<lowercase>`), never `newLibraryId([])` (`web/cql-cleanroom/src/App.tsx:1683-1701`).
- The console is the only results surface and must be hidden while cells view is open — every console placement repeats that guard.
- `migrate` silently skips missing migration steps — a missing `MIGRATIONS` entry advances the version without transforming state.
- Two different `detectParams` implementations exist (`web/cql-cleanroom/src/lib/params.ts` vs a local one in `web/cql-cleanroom/src/components/EditorPane.tsx:910`) — do not conflate them.
- Build fails on zero or multiple wheels in the public directory; the stable output chunk names (cql-cleanroom.js, assets/app.css, assets/monaco.css) are load-bearing for the docs embed.
- DuckDB-WASM needs COOP/COEP headers at runtime; Playwright defaults to port 5190 (5179 for QA) and `reuseExistingServer` stays opt-in/off.

## Testing and procedures

- Unit tests are Vitest, not pytest: `npx vitest run` inside `web/cql-cleanroom/` (config `web/cql-cleanroom/vitest.config.ts`, `tests/unit/**/*.test.ts`).
- End to end: `npx playwright test` inside `web/cql-cleanroom/` (`web/cql-cleanroom/playwright.config.ts` builds and previews itself on port 5190; the QA config `playwright.qa.config.ts` uses 5179). Run Playwright and Pyodide suites uncapped, one at a time, in the foreground, and confirm every UI issue with a failing Playwright test first.
- Check which checkout holds port 5176 before trusting a cleanroom e2e result (see `fhir4ds/operations/AGENTS.md`).

## Where to look

The full text of every rule, procedure and record of this package now lives under `docs/`; nothing below is loaded into an agent's context unless it is opened.

| Need | Page |
|---|---|
| Architecture overview | [docs/architecture/web__cql-cleanroom.md](../../docs/architecture/web__cql-cleanroom.md) |
| Package invariants and doctrine | [invariants-web.md](../../docs/reference/invariants-web.md) |
| Rules a maintainer must keep (9 sections) | [docs/reference/rules-web__cql-cleanroom.md](../../docs/reference/rules-web__cql-cleanroom.md) |
| Procedures and commands (1 section) | [docs/reference/procedures-web__cql-cleanroom.md](../../docs/reference/procedures-web__cql-cleanroom.md) |

Every `rule` and `procedure` section of the old file, condensed to one line; the link opens the verbatim text at its id.

| id | what it says | full text |
|---|---|---|
| (WC001) | H1 plus 4-line intro: browser-native CQL workbench, third adapter over fhir4ds.operations; Pyodide hosts the wheel, DuckDB-WASM runs SQL behind a TS executor emitting schema:1 envelopes identical to CLI and MCP. | [text](../../docs/reference/rules-web__cql-cleanroom.md#WC001) |
| (WC002) | Commands: npm install, npm run build (bundles wheel + wasm extensions), npx vitest run (tests/unit), npx playwright test (e2e needs vite preview on 5176). | [text](../../docs/reference/procedures-web__cql-cleanroom.md#WC002) |
| (WC003) | Asset invariants: exactly ONE fhir4ds_v2-*.whl in public/ (refresh via hatch build, rebuild), wasm extensions track current builds, e2e and pytest matrix legs need vite preview on 5176 not the dev server (stale-bundle hazard). | [text](../../docs/reference/rules-web__cql-cleanroom.md#WC003) |
| (WC004) | Testing doctrine: Playwright boots full engine per page, zero retries; capability matrix drives tests/e2e/matrix-leg.spec.ts via CLEANROOM_MATRIX_FIXTURE and skips when preview is down; src/lib/cql-macros.ts is GENERATED by … | [text](../../docs/reference/rules-web__cql-cleanroom.md#WC004) |
| (WC005) | Architecture seams: single cleanroom.worker.ts owning Pyodide + DuckDB-WASM, valuesetBridge.ts stays a re-export of web/shared (FHIR4-49), executor.ts runs translated SQL VERBATIM, pure helpers with round-trip tests, share links … | [text](../../docs/reference/rules-web__cql-cleanroom.md#WC005) |
| (WC006) | Layout (workbench-reorg, schemaVersion 3): three columns, Results with three tabs and one shared Evaluate, tab panels stay MOUNTED but hidden (e2e uses state hidden), run history in IndexedDB cap 20 never in zips or share links; … | [text](../../docs/reference/rules-web__cql-cleanroom.md#WC006) |
| (WC007) | Dated 2026-12-01 to 12-04 composition canvas doctrine, 195 lines: shared web/compose-ui pane as host, one canvas per workspace (schemaVersion 9, v8->v9 migration), listbox, console as only output, no Run button, cache key rule, … | [text](../../docs/reference/rules-web__cql-cleanroom.md#WC007) |
| (WC008) | Dated 2026-12-04 to 12-07 OMOP example doctrine, 207 lines: build_omop_example.py only generator, NO DATA BUNDLED (HF remoteData read once), concept map is a translated ConceptMap resource, session_tables rules, 5000-row engine … | [text](../../docs/reference/rules-web__cql-cleanroom.md#WC008) |
| (WC009) | Dated 0.0.28 Analytics on FHIR Demo workspace: analytics-on-fhir-demo.zip built by build_analytics_demo.py importing build_omop_example, CMS125 side byte-identical, 24-node canvas, no remoteData, measured row counts, … | [text](../../docs/reference/rules-web__cql-cleanroom.md#WC009) |
| (WC010) | Dated 2026-12-05 results page doctrine: one page size in web/shared/compose/paging.ts (RESULT_PAGE_SIZE = 10), PagingBar and shared ResultsFooter with run stats, row count stated once, expectResultRows helper, no built-table … | [text](../../docs/reference/rules-web__cql-cleanroom.md#WC010) |
