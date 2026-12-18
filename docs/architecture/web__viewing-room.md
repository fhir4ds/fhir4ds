# web.viewing-room — architecture
> **DRAFT: awaiting Joel's review.** Not yet a source of truth.
Part of: [fhir4ds](../../../AGENTS.md).

## Purpose

The Viewing Room is the browser SQL-on-FHIR viewer: a Vite React app (both a standalone SPA and an embeddable web component) that boots a Pyodide runtime carrying the fhir4ds wheel plus a DuckDB-WASM engine in a Web Worker, lets the user edit ViewDefinition/SQLQuery composition documents over sample FHIR datasets, and runs them to a results table. Generated SQL is executed verbatim (the exact-SQL doctrine); the app reports the run as three steps — GENERATE (Pyodide), CREATE and EXECUTE (DuckDB-WASM).

## Module map

### `web/viewing-room/src`

| file | responsibility | key symbols |
|---|---|---|
| `web/viewing-room/src/App.tsx` | Root React component: boots the engine, loads samples, holds the composition document text and run state, lays out the two-pane screen | `App`, `RunState`, `EMPTY_RUN`, `kindsOf`, `shapeOf`, `sameTarget` |
| `web/viewing-room/src/main.tsx` | SPA entry point: mounts the React root and installs the global ResizeObserver-loop error suppressor | `suppressResizeLoop` |
| `web/viewing-room/src/web-component.tsx` | Web component entry: registers `sqlonfhir-viewing-room`, mounts React in a Shadow DOM, maps `height`/`suite` attributes | `ViewingRoomElement`, `APP_BASE`, `scopeStyles` |
| `web/viewing-room/src/styles.css` | App stylesheet (inlined into the shadow root) | — |

App.tsx owns run scheduling and guard rails; main.tsx and web-component.tsx are two alternative entry points that both render `App` (the web component additionally ports Monaco styles into the shadow root and wires the sample base and suite override). Notes cover App.tsx lines 1–500 of 629; the JSX render tail and helpers such as activeResourceOf/pendingNodeOf live beyond that range.

### `web/viewing-room/src/components`

| file | responsibility | key symbols |
|---|---|---|
| `web/viewing-room/src/components/ResourceDataViewer.tsx` | Browse-tab tree over the parsed FHIR resources: filter box, per-type RESOURCES index, lazily-mounted JSON trees | `ResourceDataViewer`, `ResourceGroup`, `JsonTree`, `INITIAL_RENDER_CAP`, `CHILD_PAGE` |

Self-contained (React only). It renders the array the caller passes and never stages anything; App.tsx renders it with an optional `highlightTypes` for the current ViewDefinition's target type.

### `web/viewing-room/src/lib`

| file | responsibility | key symbols |
|---|---|---|
| `web/viewing-room/src/lib/protocol.ts` | Message types between app and worker, plus re-exports of the shared compose target helpers and the staged table name | `WorkerRequest`, `WorkerResponse`, `CapabilityResponse`, `VIEWING_ROOM_SOURCE_TABLE` |
| `web/viewing-room/src/lib/engineClient.ts` | Main-thread typed worker client: worker creation, boot-status observation, the single `composeSqlquery` run path | `BootStatus`, `onBootStatus`, `composeSqlquery`, `ensureWorker` |
| `web/viewing-room/src/lib/executor.ts` | TS-side DuckDB-WASM executor inside the worker: lazily creates the connection, runs raw SQL, materializes JSON-safe rows, builds `__vd_src` staging statements | `initDuckDB`, `runRaw`, `queryTable`, `jsonSafe`, `srcStagingStatements`, `RESULT_ROW_CAP` |
| `web/viewing-room/src/lib/duckdb-wasm.ts` | Boots the in-memory DuckDB-WASM instance: worker + WASM instantiation, CQL session settings, `httpfs` and `fhirpath` extension loads, cross-origin isolation guard | `createDuckDBConnection`, `DuckDBConnectionBundle` |
| `web/viewing-room/src/lib/asset-base.ts` | Resolves the asset base URL for standalone SPA vs embedded web-component deployments | `getAssetBase` |
| `web/viewing-room/src/lib/samples.ts` | Sample registry: gallery samples, suite grouping, URL resolution and pasted-resource parsing | `SAMPLES`, `Sample`, `activeSamples`, `sampleUrl`, `sampleResourcesUrl`, `parseResourcesInput` |
| `web/viewing-room/src/lib/compose.ts` | Seven-line re-export shim of the shared compose model | re-export of `web/shared/compose/composeDocument.ts` |
| `web/viewing-room/src/lib/monaco-setup.ts` | Side-effect module wiring the local Monaco into @monaco-editor/react; disables JSON validation for NDJSON | `loader.config`, `MonacoEnvironment` |
| `web/viewing-room/src/lib/monaco-shadow-fix.ts` | Clones Monaco head styles into the app's shadow root so the embedded editor is styled | `startMonacoStylePorting` |

The main thread (engineClient) talks to the worker only through protocol.ts payloads; inside the worker, executor.ts lazily opens the DuckDB connection that duckdb-wasm.ts creates and runs SQL verbatim. samples.ts and asset-base.ts are leaf modules with no imports; compose.ts deliberately contains nothing local — the shared module is the single source of truth.

### `web/viewing-room/src/workers`

| file | responsibility | key symbols |
|---|---|---|
| `web/viewing-room/src/workers/viewing-room.worker.ts` | The web worker: owns Pyodide (fhir4ds wheel, viewdef/SQLQuery planner) and DuckDB-WASM, serves one request type `compose_sqlquery` as three reported steps over a serial queue | `boot`, `route`, `composeAndRun`, `composeEngine`, `composeCache`, `ensureConceptMap`, `wheelTag` |

The worker serialises all requests (overlapping runs would interleave staging and double rows), validates targets at its boundary, and re-stages the `__vd_src` table on every Create/Execute. It imports executor/duckdb-wasm (DuckDB side), lib/compose and protocol (document and message shapes), and the shared compose helpers (planner, cache, concept maps, step runner).

### `web/viewing-room/scripts`

| file | responsibility | key symbols |
|---|---|---|
| `web/viewing-room/scripts/build_compose_cms125_sample.py` | Regenerates `web/viewing-room/public/samples/compose-cms125/resources.ndjson` from the Cleanroom's CMS125 workspace zip | `main`, `SOURCE`, `TARGET` |
| `web/viewing-room/scripts/build_omop_compose_samples.py` | Generates the three OMOP composition samples (`public/samples/<slug>/compose.json`) from the OMOP wheel source; `--check` / `--update-pin` modes | `build_sample`, `build_all`, `main`, `conceptmap_nodes` |

Standalone generators, run manually. build_omop_compose_samples.py imports the Cleanroom generator `web/cql-cleanroom/scripts/build_omop_example.py` (as module `omop`) as the one implementation for pin handling, tables and concept-map SQL, and re-implements a few runner helpers for parity — several of which are dead code.

### `web/viewing-room` (package root)

| file | responsibility | key symbols |
|---|---|---|
| `web/viewing-room/vite.config.ts` | Vite config: wheel discovery, content-hash defines, COOP/COEP isolation, asset middleware, dist copies, compose-ui source alias | `discoverWheelName`, `WHEEL_HASH`, `FHIRPATH_EXT_HASH`, `ISOLATION_HEADERS`, `copyAssetsToDist` |
| `web/viewing-room/vitest.config.ts` | Vitest config: unit-test discovery restricted to tests/unit, default node environment | default export |
| `web/viewing-room/playwright.config.ts` | Playwright config: serves the BUILT dist via vite preview, serialized zero-retry headless Chromium | `PORT`, default export |

vite.config.ts runs at every vite/vitest invocation and throws unless exactly one `web/viewing-room/public/fhir4ds_v2-*.whl` is present. The public assets it serves/hashes (`web/viewing-room/public/samples/`, `web/viewing-room/public/extensions/fhirpath.duckdb_extension.wasm`, the wheel) are data, not modules.

## How it fits together

1. One of the two entry points mounts the app: `web/viewing-room/src/main.tsx` (SPA) or `web/viewing-room/src/web-component.tsx` (custom element `sqlonfhir-viewing-room`, consumed by `web/website/src/components/ViewingRoomWC.tsx`). Both install the ResizeObserver error suppressor; the web component additionally sets the sample base and suite override via `web/viewing-room/src/lib/samples.ts` and ports Monaco styles into the shadow root.
2. `web/viewing-room/src/App.tsx` resolves the active samples (`?suite=`, `?sample=` deep links), fetches the sample's ViewDefinition/compose document and NDJSON resources over HTTP, and holds the editor text as the source of truth.
3. First run triggers boot through `web/viewing-room/src/lib/engineClient.ts`: it lazily spawns `web/viewing-room/src/workers/viewing-room.worker.ts`, which loads Pyodide from a CDN, installs the fhir4ds wheel via micropip, probes the compose capability, and initialises DuckDB-WASM through `web/viewing-room/src/lib/executor.ts` → `web/viewing-room/src/lib/duckdb-wasm.ts` (httpfs + the fhirpath extension, cross-origin isolation asserted).
4. Each run sends one `compose_sqlquery` request (`web/viewing-room/src/lib/protocol.ts`). The worker validates the target, re-stages the resources into the `__vd_src` temp table (`srcStagingStatements`), maps View dependencies to that table, and runs the shared step runner: GENERATE via Pyodide, then CREATE and EXECUTE via DuckDB-WASM with the SQL executed verbatim.
5. The steps envelope returns to the main thread as a JSON string; App.tsx parses it and reports diagnostics. A failed or refused run keeps the last good rows; only an explicit run lands on the output table.
6. Alongside the run, `web/viewing-room/src/components/ResourceDataViewer.tsx` renders the parsed resources as a lazily-mounted browse tree. Auto-recalc (armed after boot plus one completed run) debounces edits and tab changes by 800 ms.

## Dependencies

In (repo): `web/shared/compose/*` (composeDocument, composeSteps, composePython, composeCache, conceptMap, serialQueue, composeReport, composeStatus, rowCap, portalHost, duckdbSession), `web/compose-ui` (aliased to `web/compose-ui/src` source in `web/viewing-room/vite.config.ts`), and the Cleanroom generator `web/cql-cleanroom/scripts/build_omop_example.py` (imported by the OMOP sample script). External: react, @monaco-editor/react, monaco-editor, @duckdb/duckdb-wasm, vitest, @playwright/test, and at runtime Pyodide 0.27.7 from a CDN plus micropip packages.

Out: `web/website/src/components/ViewingRoomWC.tsx` consumes the built web component (`sqlonfhir-viewing-room.js`, stable filename); sample data flows to other apps only via the generator scripts' inputs (the CMS125 script reads `web/cql-cleanroom/public/examples/cms125-workspace.zip`).

## Resources

- `web/viewing-room/public/samples/<slug>/` — committed sample fixtures (viewdefinition.json / compose.json, resources.ndjson); OMOP samples fetch remote HF data unless `?data=local`.
- `web/viewing-room/public/fhir4ds_v2-*.whl` — exactly one wheel must be present; hashed at build time and copied to dist.
- `web/viewing-room/public/extensions/fhirpath.duckdb_extension.wasm` — served under `extensions/` with `?v=<hash>`, needs cross-origin isolation.
- `web/viewing-room/scripts/omop_concept_map_pin.json` — shared pin with the Cleanroom generator.
- `web/website/static/viewing-room-app/assets` — committed built snapshot (app.css / monaco.css) fetched by the web component.
- Build output dist/; the compose cache lives only in worker memory and dies with the worker.

## Invariants and traps

- The worker serialises requests; overlapping runs would interleave staging and a CREATE OR REPLACE between another run's INSERTs doubles its rows (`web/viewing-room/src/workers/viewing-room.worker.ts:69-75`). Nothing is cancelled, in the worker or in App.tsx (`web/viewing-room/src/App.tsx:295-298`).
- Only one DuckDB-WASM instantiate per worker or the runtime crashes; init is memoized — never bypass `initDuckDB` (`web/viewing-room/src/lib/executor.ts:15-18`). `castBigIntToDouble: false` is required: 63-bit OMOP surrogate keys would round past 2^53, so `jsonSafe` keeps large values as digit strings (`web/viewing-room/src/lib/executor.ts:6-9`).
- The row cap fetches maxRows+1 to distinguish "exactly the cap"; engine-side LIMIT must use `cappedStatement(sql, maxRows + 1)` (`web/viewing-room/src/lib/executor.ts:115-116`). INSERT staging batches at 150 VALUES — larger batches spike WASM parse memory and can crash the tab (`web/viewing-room/src/lib/executor.ts:136-150`).
- Every view's source binds to the one staged table `__vd_src` (`web/viewing-room/src/lib/protocol.ts:49`), re-staged on every Create/Execute, never cached (`web/viewing-room/src/workers/viewing-room.worker.ts:227-229`).
- The compose guard requires `bootRef.current.compose?.ok` affirmatively true; capability is unknown before boot answers (`web/viewing-room/src/App.tsx:340-345`). Early worker capability calls must wait for boot, not race it — a sync runPython during an in-flight runPythonAsync crashes natively (`web/viewing-room/src/workers/viewing-room.worker.ts:54-56`).
- A failed run does not reject in the client: it resolves to a `thrownRun` result; a dead worker leaves pending calls hanging (`web/viewing-room/src/lib/engineClient.ts:73-75`, `:111-115`).
- App.tsx's `doRun` is created once with an empty dependency array and must read all changing state through refs (`web/viewing-room/src/App.tsx:85-99`); only explicit runs land on the output table (`web/viewing-room/src/App.tsx:205-207`).
- ResourceDataViewer must keep its lazy-mount and pagination gates: eager rendering of large bundles froze the tab at ~1.9M DOM nodes (`web/viewing-room/src/components/ResourceDataViewer.tsx:216-221`, `:270-278`). It renders caller data only — no writes or DuckDB round-trips there.
- JSON validation in Monaco must stay off globally or NDJSON is flagged invalid past the first line (`web/viewing-room/src/lib/monaco-setup.ts:6-9`); only `web/compose-ui` must never configure the loader itself (`web/viewing-room/tests/unit/composeUiBoundary.test.ts:38-42`).
- The web component's global error listener swallows ANY window error containing "ResizeObserver loop" on the whole host page (`web/viewing-room/src/web-component.tsx:57-65`); fetched built CSS failures are silently swallowed (`web/viewing-room/src/web-component.tsx:104-106`).
- vite.config.ts throws at load unless exactly one wheel sits in `web/viewing-room/public/` — a stale or missing wheel breaks every vite/vitest command (`web/viewing-room/vite.config.ts:17-26`); `assetHash` answers "none" on read errors, silently degrading cache-busting (`web/viewing-room/vite.config.ts:38-39`). The web-component chunk filename and CSS asset names are stable and load-bearing for consumers (`web/viewing-room/vite.config.ts:175-186`).
- The wheel/extension defines are regenerated per build; immutable one-year caching is keyed only by `?v=<hash>` (`web/viewing-room/vite.config.ts:96-106`).
- Samples are served as text/plain deliberately (they may be NDJSON) — do not "fix" the content type (`web/viewing-room/vite.config.ts:83`).
- Playwright must test the BUILT dist via vite preview, never vite dev (stale transforms on WSL); `reuseExistingServer` is opt-in via `PLAYWRIGHT_REUSE_SERVER=1` (`web/viewing-room/playwright.config.ts:24-27`, `:32`).
- The fhirpath extension load here is this app's only one — no CQL macros; the apps' duckdb-wasm copies are deliberately divergent, do not unify them (`web/viewing-room/src/lib/duckdb-wasm.ts:19-21`). A failed httpfs load is a boot failure, not a warning (`web/viewing-room/src/lib/duckdb-wasm.ts:57-69`).
- `target_name` must be the node's label, not the kind word — the fallback would put the forbidden vocabulary word "SQLQuery" on screen (`web/viewing-room/src/workers/viewing-room.worker.ts:246-249`).
- The OMOP script's second `_view_json` definition shadows the first; editing the first has no effect (`web/viewing-room/scripts/build_omop_compose_samples.py:143`, `:173`). The script deliberately exits if the manifest gains unions/projections/joins (`web/viewing-room/scripts/build_omop_compose_samples.py:118-140`), and its concept-map SQL is pinned equal to the Cleanroom generator's by `fhir4ds/sqlquery/tests/test_omop_cleanroom_example.py`.
- The CMS125 script deliberately drops Bundle and MeasureReport resources (MeasureReports are expected outputs, not inputs) (`web/viewing-room/scripts/build_compose_cms125_sample.py:41`).
- Vitest discovers only `tests/unit/**`; tests placed elsewhere are silently not run (`web/viewing-room/vitest.config.ts:5`).
- Many lib files (monaco-setup, monaco-shadow-fix, asset-base, duckdb-wasm, vite.config) are per-app clones of sibling apps' files and have already diverged; edits here do not propagate.

## Open questions

- App.tsx lines 501–629 (the JSX render tail) and the helpers activeResourceOf/pendingNodeOf were not covered by the notes; whether `serializeComposeDocument` is used only there is unresolved (raised in notes file App.tsx#L1-500.md).
- `getBootStatus` (`web/viewing-room/src/lib/engineClient.ts`) has no non-test caller found; possibly exported for external embedding (raised in notes file engineClient.ts.md).
- Whether `queryTable` is ever called without maxRows (uncapped path) was not established (raised in notes file executor.ts.md).
- Whether the web component build path uses web-component.tsx instead of main.tsx, and whether APP_NAME/APP_BASE have non-test consumers, are unresolved (raised in notes file main.tsx.md, notes file web-component.tsx.md).
- Whether a host page embedding two viewing-room instances simultaneously is supported (the portal host is a module global) is unresolved (raised in notes file web-component.tsx.md).
- Whether the monaco-shadow-fix disposer is ever invoked on disconnect, and whether sibling-app copies of the cloned lib files are byte-identical or drifting, were not verified (raised in notes file monaco-shadow-fix.ts.md, notes file monaco-setup.ts.md).
- The "design §4.5" cited in the ResourceDataViewer header was not located (raised in notes file ResourceDataViewer.tsx.md).
- Several OMOP script helpers (`_stem_table_name`, `_union_child_name`, `_unreachable`, `fetch_descriptor`, `_sql_literal`, `_view_columns`, the first `_view_json`) have no caller in the notes; whether external tooling imports them is unresolved (raised in notes file build_omop_compose_samples.py.md).
- Whether a release checklist requires re-running the CMS125 sample generator after Cleanroom workspace changes is not shown (raised in notes file build_compose_cms125_sample.py.md).
- Whether wrapper scripts set `PLAYWRIGHT_PORT`/`PLAYWRIGHT_REUSE_SERVER`/`PLAYWRIGHT_CHROMIUM_PATH`, or vitest with extra CLI flags, was not confirmed (raised in notes file playwright.config.ts.md, notes file vitest.config.ts.md).
- Whether the sibling apps' vite configs are intentional near-duplicates or headed for a shared skeleton is not decidable from these notes (raised in notes file vite.config.ts.md).
