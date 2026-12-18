# web.cql-cleanroom — architecture
Part of: [fhir4ds](../../../AGENTS.md).

## Purpose

`web/cql-cleanroom/` is the CQL Cleanroom workbench: a browser app (Vite + React) where CQL libraries, a FHIR Measure, test data and expected MeasureReports are authored and evaluated. It runs in two modes: **standalone** (a single Web Worker owning Pyodide + the fhir4ds wheel and DuckDB-WASM) and **connected** (a `fhir4ds dev` server detected at boot via the /api/mode endpoint; execution, parsing and terminology go over same-origin /api/* endpoints). The app is also embeddable as the `<cql-cleanroom>` shadow-DOM web component.

Two doctrines shape everything: the **INV-3 doctrine** (population-role semantics come only from the Measure resource — `web/cql-cleanroom/src/App.tsx:198-204`), and the **R30 console doctrine** (the console is the single results surface; the composer pane is the only View/Query surface — `web/cql-cleanroom/src/App.tsx:5572-5574`).

## Module map

### `web/cql-cleanroom/src/` (root)

| file | responsibility | key symbols |
|---|---|---|
| `web/cql-cleanroom/src/main.tsx` | Vite/React entry; mounts App in StrictMode | (none; side effect only) |
| `web/cql-cleanroom/src/App.tsx` | The whole workbench UI and orchestration (5768 lines): workbench state, workspace restore/autosave, example loading, cell + whole-library evaluation, MeasureReport publishing, nav/console composition, imports/exports | `App`, `workerRequest` bridge `window.__cleanroom` (App.tsx:172), `outputColumnsFromMeasure`, `isPristineWorkspace`, `runCells`, `publishReports`, `runEvaluation`, `loadExample`, `explainCellRow` |
| `web/cql-cleanroom/src/web-component.tsx` | Registers `<cql-cleanroom>`: open shadow root, style scoping/porting, portal host, `default-example` attr | `CqlCleanroomElement`, `APP_BASE`, `scopeStyles` |

The three files cooperate strictly one-directionally: `main.tsx`/`web-component.tsx` only mount `App`; all behavior is inside `App.tsx`, which imports ~60 lib/component modules and pushes state down as props.

### `web/cql-cleanroom/src/components/`

| file | responsibility | key symbols |
|---|---|---|
| `web/cql-cleanroom/src/components/BootOverlay.tsx` | Boot overlay AND the app-wide singleton Pyodide worker client: id-correlated `workerRequest` RPC, `useBootProgress`, e2e bridges window.__cleanroomRequest / window.__cleanroomReady | `workerRequest`, `useBootProgress`, `BootState` |
| `web/cql-cleanroom/src/components/EditorPane.tsx` | Monaco CQL editor: per-tab models, parse→diagnostics pipeline, auto-cellify bookkeeping, cells view toggle, outline; hosts `CellEditor`/`BuilderPane`; exports `DiagnosticsRow` | `EditorPane`, `DiagnosticsRow`, `CellMonacoHost`, `spliceCellIntoBuffer` |
| `web/cql-cleanroom/src/components/CellEditor.tsx` | Cell-based notebook surface: header card + one card per `// # %%` cell, closure-always runs, per-cell results + evidence hooks | `CellEditor`, `CellRunMode`, `CellResult` |
| `web/cql-cleanroom/src/components/BuilderPane.tsx` | Visual expression builder editing ONE define, round-trip parse-guarded via the worker | `BuilderPane` |
| `web/cql-cleanroom/src/components/AstPane.tsx` | Statement-level AST tree per define (server /api/parse or worker `parse_cql`) | `AstTree` |
| `web/cql-cleanroom/src/components/ResultsConsole.tsx` | The single output surface (R30): results/SQL/AST/CQL/MR/Funnel/Compare sub-tabs, run ring, cell evidence, manual runs | `ResultsConsole`, `ConsoleTab`, `ConsoleContext`, `ConsolePlacement`, `CompareOutput`, `nodeRunSql` |
| `web/cql-cleanroom/src/components/MeasureReportOutput.tsx` | MR pivot + funnel tabs; `useRunDiff` shapes evaluation rows into a diff artifact | `useRunDiff`, `MrPivot`, `MrFunnel` |
| `web/cql-cleanroom/src/components/MeasurePane.tsx` | FHIR-native population mapping editor ("INV-3 authority"): edits `Measure.group.population`, scaffolds/validates via worker or the /api/measure/scaffold endpoint | `MeasurePane` |
| `web/cql-cleanroom/src/components/ComposerPane.tsx` | App-owned host of the shared `ComposePane` from the @fhir4ds/compose-ui package: document⇄workspace entry, debounced serial run loop, View source selector | `ComposerPane`, `DEFAULT_RECALC_MS`, `REPORTS_WAIT_MS` |
| `web/cql-cleanroom/src/components/NavRail.tsx` | L1 icon strip / L2 slide-out drawer / L3 detail overlay nav; section add/import menus, resize, rename plumbing | `NavRail`, `composeNodeRows`, `SECTION_ORDER` |
| `web/cql-cleanroom/src/components/DatasetPane.tsx` | L2 patient list (server roster vs standalone groups) with drill-in | `DatasetPane`, `ServerPatientEntry` |
| `web/cql-cleanroom/src/components/WorkspacePicker.tsx` | Client workspace list/switch over the /api/workspaces and /api/workspace/switch endpoints | `listWorkspaces`, `switchWorkspace`, `WorkspaceMenuItems` |
| `web/cql-cleanroom/src/components/WorkspaceFolderModal.tsx` | Connected-mode folder picker for Open/Save workspace via the /api/fs/browse endpoint | `WorkspaceFolderModal` |
| `web/cql-cleanroom/src/components/TestsPane.tsx` | Authored expected-results grid (patient × population booleans); stateless, callbacks only | `TestsPane` |
| `web/cql-cleanroom/src/components/DefinesMatrix.tsx` | Live patient × define matrix (`evaluate_library` without `output_columns`), visible-tab only | `DefinesMatrix` |
| `web/cql-cleanroom/src/components/EvidencePopover.tsx` | Per-cell (patient, population) evidence popover | `EvidencePopover` |
| `web/cql-cleanroom/src/components/PopulationSankey.tsx` | Population attrition SVG rows; `buildPopulationFlow` derives flow data | `PopulationSankey`, `buildPopulationFlow` |
| `web/cql-cleanroom/src/components/PaginatedTable.tsx` | Client-side pager shared by result tables (page size from the @fhir4ds/compose-ui package) | `PaginatedTable`, `RowRange` |
| `web/cql-cleanroom/src/components/DropdownMenu.tsx` | Header dropdown + one-level flyout (shadow-DOM-safe outside-close via `composedPath`) | `DropdownMenu`, `DropdownSubmenu` |
| `web/cql-cleanroom/src/components/NativeClickButton.tsx` | Menu button binding a native DOM click listener — React 18 shadow-DOM delegated clicks don't fire in nested flyouts | `NativeClickButton` |
| `web/cql-cleanroom/src/components/nav/ResourceContextMenu.tsx` | Controlled right-click menu for nav rows | `ResourceContextMenu`, `ContextMenuItem`, `ContextMenuState` |
| `web/cql-cleanroom/src/components/ResourceBuilderPane.tsx` | Recursive FHIR resource builder (form ⇄ raw JSON, schema from worker, `validate_resource` as the only validity authority) | `ResourceBuilderPane` |
| `web/cql-cleanroom/src/components/StatusBar.tsx` | Footer status bar: mode, notes, data-hint, engine chip, saved stamp | `StatusBar`, `StatusBarProps` |
| `web/cql-cleanroom/src/components/Splitter.tsx` | Accessible drag handle between two grid tracks (ratio semantics owned by parent) | `Splitter` |
| `web/cql-cleanroom/src/components/Spinner.tsx` | App-wide loading indicator (label is aria only) | `Spinner` |
| `web/cql-cleanroom/src/components/BootOverlay.tsx` | (see above) | |

Components are presentational; all state and I/O live in `App.tsx` and the lib modules, pushed down as props and callbacks.

### `web/cql-cleanroom/src/components/nav/`

| file | responsibility | key symbols |
|---|---|---|
| `web/cql-cleanroom/src/components/nav/DrawerSection.tsx` | One collapsible drawer section shell + row (rename input, badges, e2e test ids) | `DrawerSection`, `DrawerRow` |
| `web/cql-cleanroom/src/components/nav/ComposeNodeRow.tsx` | View/Query rows + ARIA listbox with roving tabindex | `ComposeNodeRow`, `ComposeNodeList` |
| `web/cql-cleanroom/src/components/nav/ComposeAddMenu.tsx` | "+" menu (View/Query only) and caret menu (Import View .json / Add Query from Library), portal-safe | `ComposeAddMenu`, `ComposeAddKind` |
| `web/cql-cleanroom/src/components/nav/PatientDetailPanel.tsx` | L3 patient detail: type groups, 25-row caps, edit/delete rows | `PatientDetailPanel`, `patientHint` |
| `web/cql-cleanroom/src/components/nav/ResourceContextMenu.tsx` | (table above) | |

These render the drawer chrome; `navSections.ts` adapters (below) supply the rows.

### `web/cql-cleanroom/src/components/tabs/`

| file | responsibility | key symbols |
|---|---|---|
| `web/cql-cleanroom/src/components/tabs/hosts.tsx` | `TabHost`: per-kind switch for non-library tabs; `library` returns null so the Monaco `EditorPane` stays mounted beside it | `TabHost`, `EMPTY_ENVELOPE` |
| `web/cql-cleanroom/src/components/tabs/EditorTabs.tsx` | Presentational tab strip with per-kind glyphs and close buttons | `EditorTabs`, `KIND_GLYPH` |
| `web/cql-cleanroom/src/components/tabs/ValuesetEditor.tsx` | Single valueset editor (code table writing back via `compose.include`, raw-JSON hatch, UMLS search strip) | `ValuesetEditor` |
| `web/cql-cleanroom/src/components/tabs/ParameterEditor.tsx` | Global CQL parameter bindings: scalar inputs, interval date pickers, Parameters-resource export | `ParameterEditor` |
| `web/cql-cleanroom/src/components/tabs/PatientEditor.tsx` | One patient's bundle from the /api/patient/<id> endpoint; JSON textarea with Validate/Save via the /api/patient/save endpoint | `PatientEditor`, `fetchPatient`, `savePatient` |

### `web/cql-cleanroom/src/workers/`

| file | responsibility | key symbols |
|---|---|---|
| `web/cql-cleanroom/src/workers/cleanroom.worker.ts` | THE engine worker (1309 lines): message pump + serialized compose queue, `evaluate_snippet` synthesis, stateless Pyodide ops, translate→DuckDB execute path, dataset staging, session/concept-map bookkeeping, compose runs, boot | `route`, `serve`, `envelope`, `executeCapability`, `loadIntoDuckDB`, `composeAndRun`, `stageAndRunFlat`, `boot`, `holdSessionView`, `ensureConceptTranslations`, `composeEngine` |

The worker owns both runtimes: Pyodide (fhir4ds wheel, stateless CQL ops) and duckdb-wasm (executing translated SQL, staging `resources`). EXACT-SQL doctrine: translated SQL runs VERBATIM, never rewritten (`web/cql-cleanroom/src/workers/cleanroom.worker.ts:11-15`).

### `web/cql-cleanroom/src/state/`

| file | responsibility | key symbols |
|---|---|---|
| `web/cql-cleanroom/src/state/workspace.ts` | Persistence: `WorkspaceState` shape, IndexedDB save/load/clear (DB `cql-cleanroom`, record "current"), v1→v9 migration chain, zip export/import | `WorkspaceState`, `saveWorkspace`, `loadWorkspace`, `migrate`, `MIGRATIONS`, `exportWorkspaceZip`, `importWorkspaceZip`, `RUN_HISTORY_CAP`, `newLibraryId`, `withLibraryIds` |

### `web/cql-cleanroom/src/lib/` (selected groups)

**Engine/transport:** `executor.ts` (duckdb-wasm lifecycle, schema:1 envelopes identical to the Python ops — `runSqlOnDuckDB`, `initDuckDB` promise-memoized), `duckdb-wasm.ts` (COI assert, extensions fhirpath/cql, session settings), `cql-macros.ts` (GENERATED macro bundle; never hand-edit), `cql-macros.overlay.ts` (the only allowed hand-written macro SQL), `protocol.ts` (typed worker contract mirroring `fhir4ds.operations` 1:1, `WorkerRequest`, `readMeasureReportsRequest`), `composeRun.ts` (`runComposerNode`, source plan, NODE_ROW_CAP, reports missing/stale policy), `conceptMapLoad.ts` (transport-only concept-map resolution), `valuesetBridge.ts` (pure re-export of `web/shared/valuesetBridge.ts` — must never grow logic), `terminologyRuntime.ts` (settings persistence, valueset-declaration parsing, pre-run expansion resolution), `serverConnection.ts` (`detectServer` /api/mode handshake, terminology endpoints), `asset-base.ts`, `defaultExample.ts`, `remoteDataset.ts` (NDJSON fetch for example `remoteData`).

**Workspace model:** `cells.ts` / `cell-deps.ts` / `cellify.ts` (v2 notebook layer: split, closure, auto-marker insertion), `canvas.ts` (the ONE workspace canvas `vd_canvas`, v8→v9 `foldViewDefs`), `viewDerivation.ts` (Measure → ViewDefinition, INV-3), `libraryGraph.ts` (include closure + valueset decls), `renameLibrary.ts`, `editorTabs.ts` (`TabId` model), `navSections.ts` (workspace → `NavItem` adapters + disk merges), `params.ts`, `measureReports.ts` (materialize MeasureReports; transport per mode), `expectedReports.ts` (cases ⇄ MeasureReports ⇄ expected map), `verifyCompare.ts` (`deriveCompare`, `populationRows`), `runDiff.ts`, `runHistory.ts` (hashes, capped append), `consoleDisplay.ts` (R30 display rule), `emptyResult.ts` (zero-row reason sentences), `readsChoice.ts` (View Reads precedence rule), `workspaceBrowser.ts` (browse/switch/save + recents), `useWorkspaceFiles.ts` (connected-mode file trees via the /api/fs/list endpoint), `formatValue.ts`.

**Interop:** `bundleIo.ts` (collection Bundle import/export), `measureBundle.ts` (DQM bundle → MeasureTestCase), `madiePackage.ts` / `madieExport.ts` (MADiE zip import/export), `share.ts` (workspace-in-a-URL `#s=` fragments, 100 KB cap), `attribution.ts` (patient attribution mirroring the Python loader exactly), `datasetGroup.ts` (patient-grouped tree view), `resourceForm.ts` (recursive FormState model for the builder).

**Editor support:** `cqlSymbols.ts` (keystroke-fast regex symbol tables — deliberately NOT the engine parser), `cqlBuilder.ts` (define round-trip for BuilderPane), `monaco-setup.ts` (bundled Monaco + shadow-DOM CSS), `monaco-cql-language.ts` (Monarch tokenizer, themes, completion/hover providers fed by `setCqlCompletionContext`/`setCqlHoverContext`), `monaco-shadow-fix.ts` (style porting + input-area fix).

### Config, tests, scripts

| file | responsibility | key symbols |
|---|---|---|
| `web/cql-cleanroom/vite.config.ts` | Build: wheel discovery (fails on 0 or >1 wheel), content-hash defines, COOP/COEP middleware, compose-ui source alias, stable output names | `WHEEL_NAME`, `ISOLATION_HEADERS`, `assetMiddleware`, `copyAssetsToDist` |
| `web/cql-cleanroom/vitest.config.ts` | Unit tests only: `tests/unit/**/*.test.ts`, node environment | — |
| `web/cql-cleanroom/playwright.config.ts` | E2E: port 5190 (terminology demo allow-list), 0 retries, builds then previews, workers gated by `PW_WORKERS` | `PORT` |
| `web/cql-cleanroom/playwright.qa.config.ts` | QA campaign config: port 5179, `reuseExistingServer: false` | — |
| `web/cql-cleanroom/scripts/build_omop_example.py` | Generates `web/cql-cleanroom/public/examples/omop-workspace.zip` from the wheel's OMOP mapping source; byte-deterministic zips for `--check` | `build_document`, `conceptmap_query_sql`, `load_pin` |
| `web/cql-cleanroom/scripts/build_analytics_demo.py` | Generates `web/cql-cleanroom/public/examples/analytics-on-fhir-demo.zip` (CMS125 package + OMOP composition) | `build_files`, `reports_view_node` |

## How it fits together

1. **Entry**: `web/cql-cleanroom/src/main.tsx` (SPA) or `web/cql-cleanroom/src/web-component.tsx` (embed) mount `App` (`web/cql-cleanroom/src/App.tsx`). Importing App installs the e2e bridge `window.__cleanroom` at App.tsx:172.
2. **Boot**: `App` runs `detectServer` (`web/cql-cleanroom/src/lib/serverConnection.ts`) against the /api/mode endpoint with a 4 s timeout; failure degrades to standalone, never throws. Meanwhile `useBootProgress` (`web/cql-cleanroom/src/components/BootOverlay.tsx`) lazily starts the ONE worker; in server mode the hook fakes "ready" and never boots Pyodide.
3. **Restore**: the mount effect reads the `#s=` share fragment first (`web/cql-cleanroom/src/lib/share.ts`), else IndexedDB via `loadWorkspace` (with `migrate`); in connected mode content is skipped so a stale snapshot cannot resurrect (App.tsx:1476-1492). A pristine workspace auto-loads the default example (host attr > `?example=` > `cms125-workspace`) via `loadExampleOnce`, fetching examples/<name>.zip and parsing it with `importMadiePackage` (`web/cql-cleanroom/src/lib/madiePackage.ts`); declared `remoteData` NDJSON is fetched by `web/cql-cleanroom/src/lib/remoteDataset.ts`.
4. **Authoring**: libraries live in Monaco (`EditorPane`) with parse→diagnostics via /api/parse (connected) or the worker; the buffer can be cellified (`web/cql-cleanroom/src/lib/cellify.ts`) into `// # %%` cells and run per-cell with dependency closures (`web/cql-cleanroom/src/lib/cells.ts`, `cell-deps.ts`). Measures are edited in `MeasurePane` (INV-3), valuesets in `ValuesetEditor`, parameters in `ParameterEditor`, test data in `ResourceBuilderPane` + `DatasetPane`.
5. **Evaluation**: `runEvaluation` / `runCells` (App.tsx:2001-2500) — connected mode ALWAYS evaluates server-side via a POST to /api/evaluate; standalone sends `evaluate_library` to the worker, where `executeCapability` translates CQL via Pyodide (`translate_cql`) and executes the SQL verbatim on DuckDB-WASM (`web/cql-cleanroom/src/lib/executor.ts`). Successful entrypoint runs publish session MeasureReports through `materializeMeasureReports` (`web/cql-cleanroom/src/lib/measureReports.ts`) — the single publisher is `publishReports` (App.tsx:2232-2259). The auto-recalc heartbeat re-runs it after `recalcSeconds`.
6. **Compose runs (Views/Queries)**: `ComposerPane` debounces edits and calls `runComposerNode` (`web/cql-cleanroom/src/lib/composeRun.ts`) → worker `compose_sqlquery` (the ONLY serialized request type) → `composeAndRun` stages dataset + MeasureReports + resolved ConceptMap, then runs the plan through the shared compose step runner. While a node run is pending, the console shows the NODE, never the CQL evaluation (`web/cql-cleanroom/src/lib/consoleDisplay.ts`).
7. **Persistence**: debounced autosave writes `WorkspaceState` to IndexedDB (`saveWorkspace`); in connected mode only chrome is saved — content lives on the server (App.tsx:1714-1785). Export paths: workspace zip, MADiE zip (`madieExport.ts`), FHIR Bundle (`bundleIo.ts`), share link.
8. **State display**: the NavRail drawers get rows from `navSections.ts` adapters; the console renders runs per R30; `StatusBar` reports mode/notes/engine.

## Dependencies

**In (repo-internal):** `web/shared/compose/` modules (composeDocument, composeSteps, composeStatus, composeReport, composeCache, serialQueue, conceptMap, portalHost, md5, rowCap, paging), `web/shared/valuesetBridge.ts`, `web/shared/duckdbSession.ts`, and the @fhir4ds/compose-ui workspace package (aliased to `web/compose-ui/src` source in `vite.config.ts` — never installed). The worker runs the `fhir4ds` Python wheel (`fhir4ds.operations`, `fhir4ds.viewdef`); `protocol.ts` mirrors `fhir4ds/operations/envelopes.py` 1:1 and `POPULATION_ORDER`/`DEFAULT_MEASURE_REPORT_VIEW` are deliberate "capability twins" of Python constants in `fhir4ds/operations/capabilities/measure.py:39` and `fhir4ds/operations/capabilities/measure.py:655`.

**External:** react, react-dom, monaco-editor + @monaco-editor/react, @duckdb/duckdb-wasm, fflate, lucide-react, Pyodide 0.27.7 loaded from CDN at boot, Playwright, Vitest, Vite.

**Out:** consumed by the Docusaurus/docs embed (stable output names `cql-cleanroom.js`, assets/app.css and assets/monaco.css are load-bearing — renaming breaks consumers without build errors, `web/cql-cleanroom/vite.config.ts:190-205`); example generators are shared with `web/viewing-room/scripts/` (the OMOP pin file is viewing-room-owned).

## Resources

- IndexedDB: DB `cql-cleanroom` store `workspace` (record "current"); DB `fhir4ds-term-cache` (stores `expansions`, `settings`); localStorage keys `cleanroom:nav-widths`, `fhir4ds.cleanroom.cellHeights`, `fhir4ds.cleanroom.cellCoachSeen`, `fhir4ds.cleanroom.cellsRemoved`, recents key in `workspaceBrowser.ts`.
- DuckDB tables: `resources` (dataset staging), `__cleanroom_compose_reports` (staged MeasureReports), `__cleanroom_flatten_src` (flat ViewDefinition runs), held session view tables, `g_valueset_cache` (WASM valueset cache).
- Browser Cache API `fhir4ds-concept-translations-v2` (concept-map translations).
- Public assets: the fhir4ds wheel (exactly one in `web/cql-cleanroom/public/`, build fails otherwise), `web/cql-cleanroom/public/extensions/` (duckdb wasm extensions), `web/cql-cleanroom/public/examples/` (workspace zips).
- Server endpoints (connected): /api/mode, /api/evaluate, /api/parse, /api/explain, /api/libraries/<name>, /api/workspace, /api/workspaces, /api/workspace/switch, /api/fs/browse, /api/fs/list, /api/patients, /api/patient/<id>, /api/patient/save, /api/patient/resources, /api/resource/save, /api/kernel/restart, /api/events (WebSocket), /api/terminology/*, /api/measure/scaffold, /api/measure/report-from-rows, /api/tests/expected, /api/madie/import-tests, and the /health check. Network at boot: Pyodide CDN; example remote NDJSON from declared URLs.

## Invariants and traps

- The executor distinguishes nullable CQL Boolean values from population membership,
  including null audit results and case-test column resolution. Mirror the
  [operations contract](../reference/invariants-fhir4ds__operations.md#FHIR4-143).

- **INV-3**: population-role semantics come ONLY from the Measure; never reintroduce a hardcoded output-column alias map — `web/cql-cleanroom/src/App.tsx:198-204`.
- **INV-4**: run history is local-only and never enters zips or share links — `web/cql-cleanroom/src/state/workspace.ts:38-39`, workspace.ts:485.
- **INV-C3-2/6**: `validate_resource` is the only validity authority; the committed payload equals the preview (both from the same `draft` memo) — `web/cql-cleanroom/src/components/ResourceBuilderPane.tsx:208-210` and `web/cql-cleanroom/src/components/ResourceBuilderPane.tsx:194-206`.
- EXACT-SQL: translated SQL runs verbatim on DuckDB-WASM; dialect gaps are filed upstream, never patched in the worker — `web/cql-cleanroom/src/workers/cleanroom.worker.ts:11-15`, `web/cql-cleanroom/src/lib/executor.ts:2`.
- Every worker request type maps 1:1 to one `fhir4ds.operations` capability; the worker never invents protocol-only capabilities — `web/cql-cleanroom/src/lib/protocol.ts:4-6`. Envelopes cross the worker as JSON strings, so runtime checks (e.g. `readMeasureReportsRequest` at the worker boundary) are the only enforcement — `web/cql-cleanroom/src/lib/protocol.ts:490-497`.
- `workerRequest`'s promise NEVER rejects; failures arrive as message payloads, so callers must inspect the response, not try/catch — `web/cql-cleanroom/src/components/BootOverlay.tsx:120-124`.
- Only ONE worker per page; `initDuckDB` is promise-memoized because a second parallel duckdb-wasm instantiate crashes the runtime — `web/cql-cleanroom/src/lib/executor.ts:28-31`.
- `compose_sqlquery` is the ONLY serialized request type; interleaving a `CREATE OR REPLACE` of the reports table would double rows — `web/cql-cleanroom/src/workers/cleanroom.worker.ts:112-119`.
- `cql-macros.ts` is GENERATED; hand edits are reverted/blocked by CI byte-compare. `cql-macros.overlay.ts` is the only acceptable hand-written macro SQL and needs a `known_gaps.json` ledger entry — `web/cql-cleanroom/src/lib/cql-macros.ts:1-8`, `web/cql-cleanroom/src/lib/cql-macros.overlay.ts:7-11`.
- Connected mode ALWAYS evaluates server-side (manual runs and heartbeat) — a browser heartbeat there used the wrong default 3-patient dataset — `web/cql-cleanroom/src/App.tsx:2266-2272`.
- Library ids (`lib_<n>`), measure ids (`msr_<n>`) are stable; never key navigation on array index — `web/cql-cleanroom/src/state/workspace.ts:84` and `web/cql-cleanroom/src/state/workspace.ts:93`. The connected purity swap derives the id by NAME (`lib_<lowercase>`), never `newLibraryId([])` — `web/cql-cleanroom/src/App.tsx:1683-1701`.
- `stripCellMarkers` must NOT trim: byte-identity with disk text is what makes the server's warm translation cache hit — `web/cql-cleanroom/src/lib/cells.ts:72-73`.
- The cell graph must read the RAW editor buffer; the stripped payload composes an empty library — `web/cql-cleanroom/src/App.tsx:2029-2034`.
- `isPristineWorkspace` must tolerate exactly the auto-seeded artifacts or the host default example is permanently blocked; its dataset check is key-order-sensitive — `web/cql-cleanroom/src/App.tsx:277-307` and `web/cql-cleanroom/src/App.tsx:319-322`.
- The canvas entry id `vd_canvas` is constant across workspaces: a load must move `documentId` (`canvasLoadId`) or the composer keeps the previous document's drafts (REV-W-002) — `web/cql-cleanroom/src/App.tsx:461-473`, `web/cql-cleanroom/src/components/ComposerPane.tsx:62-67`.
- A View without `source` refuses the whole compose plan before anything runs — never defaulted — `web/cql-cleanroom/src/lib/composeRun.ts:60-62`, worker boundary `web/cql-cleanroom/src/workers/cleanroom.worker.ts:1036-1037`.
- Absent MeasureReports FAIL the compose run (`MeasureReportsMissing`); stale is only a warning — `web/cql-cleanroom/src/workers/cleanroom.worker.ts:1045-1054`.
- `measureReportReadTarget` is the ONE MeasureReport precedence rule (CQL output over dataset MeasureReports); do not add a second — `web/cql-cleanroom/src/lib/readsChoice.ts:67`, `web/cql-cleanroom/src/components/ComposerPane.tsx:249`.
- Outside-close handlers in menus must use `e.composedPath().includes(ref)`, not `contains` — document-level events retarget inside the shadow root — `web/cql-cleanroom/src/components/DropdownMenu.tsx:22-29`.
- The console must be hidden while the active library tab is in cells view; every console placement must repeat that guard — `web/cql-cleanroom/src/App.tsx:5610-5627`.
- `boot` failure must NOT set `booted` (REV-C1-001); a retry `boot` message re-attempts — `web/cql-cleanroom/src/workers/cleanroom.worker.ts:1294-1301`.
- DuckDB needs COOP/COEP cross-origin isolation at runtime; serving the built app without those headers breaks it — `web/cql-cleanroom/vite.config.ts:210-220`, `web/cql-cleanroom/src/lib/duckdb-wasm.ts:91`.
- `valuesetBridge.ts` must stay a pure re-export; the WASM `in_valueset` reads `g_valueset_cache`, not the SQL table — `web/cql-cleanroom/src/lib/valuesetBridge.ts:1-13`.
- `attribution.ts` must replicate the Python loader's `_extract_patient_ref` exactly; the shared fixture is the guard — `web/cql-cleanroom/src/lib/attribution.ts:4-14`.
- E2E ports: 5190 (default) and 5179 (QA) are chosen for the terminology demo allow-list / stale-server avoidance; `reuseExistingServer` stays opt-in/off — `web/cql-cleanroom/playwright.config.ts:5-7` and `web/cql-cleanroom/playwright.config.ts:34-37`, `web/cql-cleanroom/playwright.qa.config.ts:29`.
- Example zips are byte-deterministic (fixed zip metadata) because `--check` compares bytes; adding a timestamped entry breaks drift detection — `web/cql-cleanroom/scripts/build_omop_example.py:836-844`.

## Open questions

- Several App-internal helpers may lack unit-test coverage; tests were excluded from the note greps by policy, so coverage of e.g. `cellifiedDefaultPristine` is unestablished (`App.tsx#L1-500.md`).
- Whether the TS `POPULATION_ORDER` and the Python tuple are pinned by any parity test is unknown (`protocol.ts#L1-500.md`).
- Which module executes `RESOLVE_MACRO_SQL` in this app — no caller found; possibly the translator never emits `resolve()` here (`cql-macros.ts.md`).
- `focusedPid` is declared in `NavRail` props but never used; dead prop or indirect consumption — not establishable (`NavRail.tsx.md`).
- Whether the swallowed /api/resource/save failures are surfaced elsewhere (a later status note) is unknown (`App.tsx#L5501-5768.md`).
- Who mounts `DefinesMatrix` in production — no non-test caller found by grep (`DefinesMatrix.tsx.md`).
- `expandRunMode` (`cell-deps.ts`) and `NON_REFS` have no non-test caller found; UI-vs-tests invocation unclear (`cell-deps.ts.md`).
- Whether `importZip` logging (instead of `setStatusNote`) is deliberate or an oversight — App.tsx:2857-2859 (`App.tsx#L2501-3000.md`).
- Whether `measureBundleToTestCase` is wired into the app or only the fixture path (`measureBundle.ts.md`).
- No invocation of `playwright.qa.config.ts` was found; unclear what selects it (`playwright.qa.config.ts.md`).
- The stale AGENTS.md guidance to preview on :5176 contradicts `playwright.config.ts` (default 5190, self-hosted) (`playwright.config.ts.md`).
- Per-app duplicated files (`asset-base.ts`, `duckdb-wasm.ts`, `monaco-setup.ts`, `monaco-shadow-fix.ts`, `executor.ts`) drift independently; whether unification is desired is a design question the code does not answer (`asset-base.ts.md`, `duckdb-wasm.ts.md`).
- `umlsApiKey` is persisted in terminology settings but its consumption point was not established from the notes (`terminologyRuntime.ts.md`).

