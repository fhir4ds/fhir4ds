# web/cql-cleanroom — AGENTS.md

Browser-native CQL workbench over `fhir4ds.operations` (the third adapter
after CLI and MCP). Pyodide hosts the fhir4ds wheel for stateless
capabilities; DuckDB-WASM executes translated SQL behind a TS executor
that emits schema:1 envelopes identical to the Python adapters.

## Commands

```bash
npm install
npm run build      # bundles wheel + wasm extensions into dist/assets
npx vitest run     # unit tests (tests/unit only — vitest.config.ts scoped)
npx playwright test        # e2e (needs vite preview on :5176, see below)
```

## Asset invariants

- Exactly ONE `fhir4ds_v2-*.whl` in `public/` (build fails on duplicates).
  Refresh it after Python capability changes:
  `python3 -m hatch build -t wheel && cp dist/fhir4ds_v2-*.whl public/`
  then rebuild (the post-build hook copies it into `dist/assets/`).
- `public/extensions/{fhirpath,cql}.duckdb_extension.wasm` must track the
  current extension builds (WASM targets).
- The e2e suite and the pytest capability-matrix legs require `vite preview`
  on port 5176 (NOT the dev server — stale-bundle hazard on WSL/drvfs):
  `npx vite preview --port 5176 --strictPort &` before tests.

## Testing doctrine

- Playwright tests boot the full engine per fresh page (wait on
  `.version-badge`); zero retries, zero flaky. Each full-suite run ~2.6m.
- The three-way capability matrix (`fhir4ds/operations/tests/test_capability_matrix.py`)
  drives `tests/e2e/matrix-leg.spec.ts` via the `CLEANROOM_MATRIX_FIXTURE`
  env (one fixture mechanism; per-leg sections) and SKIPS cleanly when the
  preview server is down.
- Generated macro bundle: `src/lib/cql-macros.ts` is GENERATED from the desktop
  catalog by `fhir4ds/operations/tests/wasm_parity/macro_bundle.py` — never edit
  it here. After a Python macro changes, run
  `python -m fhir4ds.operations.tests.wasm_parity.macro_bundle --write` from the
  repo root and commit the result; Step 0 (T8) fails CI when the file is not
  byte-identical to the generator output. The only hand-written statement is the
  approved 2-argument `Coalesce` in `src/lib/cql-macros.overlay.ts`;
  `test_macro_sync.py` only checks that the exported name set matches the file.

## Architecture seams

- `src/workers/cleanroom.worker.ts` — single worker owning Pyodide +
  DuckDB-WASM; protocol 1:1 with operations signatures; envelopes cross
  as JSON strings (S12).
- `src/lib/valuesetBridge.ts` is a RE-EXPORT of `web/shared/valuesetBridge.ts`
  (FHIR4-49): one ValueSet→`g_valueset_cache` bridge shared by the cleanroom,
  wasm-demo and cql-clinic. Keep it a re-export; the flatten semantics, the
  seed/clear SQL and the `collectValuesetUrls`/`missingValuesetUrls` guard all
  live in the shared module, and `tests/unit/valuesetCacheGuard.test.ts` pins
  the guard's extraction contract.
- `src/lib/executor.ts` — exact-SQL executor (translated SQL runs
  VERBATIM; no client-side SQL rewriting, ever); Arrow rows materialize
  with DECIMAL rescale (typeId 7 + field scale); positional audit structs
  decode to named evidence dicts.
- `src/lib/resourceForm.ts` / `graphToCql.ts` — pure helpers with vitest
  round-trip invariants (no silent data loss; deterministic emission).
- Share links (`src/lib/share.ts`) carry libraries/cases/params ONLY —
  never datasets; fragments capped at 100 KB.

## Layout (workbench-reorg, schemaVersion 3)

- Editor column: library tabs + Monaco + two drawers — Visual editor
  (graph→CQL, apply-only) and FHIRPath scratchpad (both default
  collapsed).
- Run column: Results with THREE tabs — CQL output (table + Evidence
  drawer: explain + run-history compare), MeasureReport output (Measure
  mapping + Tests expected grid + rendered reports + the single Sankey),
  ViewDefinition output (VD over MeasureReports only). One shared
  Evaluate; tabs never re-execute. Show SQL is contextual (translation
  SQL on CQL/MR, flatten SQL on View); Show AST is global with a
  define-name filter.
- Side column: Dataset tree (patient-grouped, per-type subgroups,
  25-row cap + show-more + filter) and the recursive Resource Builder.
- Tab panels stay MOUNTED but hidden (`.tab-panel[hidden]` CSS guard);
  e2e must use `state: "hidden"`, not `detached`, for inactive panes.
- Run history: every evaluate appends a row-shaped run to IndexedDB
  (cap 20; `src/lib/runHistory.ts`); compare = current vs selected
  prior run via compare_evidence; drift warning compares SHA-256
  library/dataset hashes (never blocks). Runs NEVER enter zips or
  share links. The Evidence drawer is a `<details open>` — e2e toggles
  must check the DOM `open` property (attribute renders as `""`).

FDDs: `fhir4ds-private/docs/architecture/plans/FEATURE_CQL_CLEANROOM*.md`
(cycles 1-3), `FEATURE_CLEANROOM_MEASURE_REPORTS.md`,
`FEATURE_CLEANROOM_TEST_DATA_AUTHORING.md`,
`FEATURE_CLEANROOM_WORKBENCH_REORG.md`.

## Composition canvas (2026-12-01 → Amendment 4 "one canvas", FEATURE_SQLQUERY_COMPOSITION_BROWSER)

- **0.0.28 (R21/R24/R29): the surface is the SHARED pane — `web/compose-ui`, the viewing room's own.**
  `SqlQueryPane.tsx` is DELETED; `src/components/ComposerPane.tsx` is a HOST (no second implementation)
  that mounts `ComposePane` from `@fhir4ds/compose-ui` with **no `tabs` slot** (the Views and Queries are
  rows of the Views drawer) **and `showOutput={false}`** (R30: this app's console is the only place
  results appear). Everything about the SELECTED View or Query is shared: the bar (table name, this app's
  per-View source selector as `nodeBarExtra`, SQL | JSON over Monaco, the dependency picker + the chips,
  Export) and the editor. The host keeps what is the app's: the document text ⇄ the stored canvas, the
  debounce + serial queue, Ctrl/Cmd+Enter, the transport (`lib/composeRun.ts::runComposerNode`), the run
  envelope (`run` in / `onRunResult` up — the App holds it so the console can render it), "Add Query from
  Library…" (`openJsonFor` → `pane.openJson()`) and the 5000-row cap on a node run (a warning row in the
  notice, never a silent cut). **The pane's test hooks** (both apps): `__crComposeEditors`
  (`node:<i>` / `node:<i>:json`), `__crComposeActiveEditor`, `__crComposeSetDocument`,
  `__crComposeDocument`; journeys type through those (there is no textarea).
- **One canvas per workspace (R29).** `lib/canvas.ts` owns it: the workspace keeps ONE document of Views
  and Queries (`state/workspace.ts` `viewDefs`, one entry with `kind: "sqlquery"`, schemaVersion **9**).
  The drawer lists them as TWO FLAT LISTS (Views, then Queries) — no row per saved document —
  `navSections.canvasItems`; ids stay `view:<canvasId>@<label>` and the row test ids stay
  `sqlquery-tab-{view,query}-<label>`. Selecting a row stores `activeNode` on the canvas and opens it in
  the main area; rename (right-click/double-click, the shared `composeRenameProblem`/`renameComposeNode`)
  and remove (refused, naming the dependents) work from the row; `activeNode` is persisted and restored.
  `lib/composeNodes.ts` is deleted (canvas.ts supersedes it). **The v8→v9 migration**
  (`foldViewDefs`) turns every saved ViewDefinition into a View (source `measureReports`) and combines
  saved documents only when their labels are disjoint AND the result still validates — labels are table
  names. Otherwise the first is kept and the rest are named in `viewsNotice` (`compose-views-notice`,
  shown once with a *Dismiss* button). A ViewDefinition the canvas already holds is reused, never
  duplicated.
- **The Views and Queries are a LISTBOX (T4c + RV-T4C-07).** `role="listbox"` named "Views and Queries"
  (`ComposeNodeList`, NavRail), each row an `role="option"` with `aria-selected` on the open one, ONE tab
  stop (roving `tabIndex`: only the open row is tabbable), ArrowUp/ArrowDown/Home/End move focus,
  Enter/Space opens, Escape returns to the list. Journey 42 pins it.
- **Two controls on one line: "+" adds, "▾" imports (owner batch 2, 2026-12-04).** `sqlquery-add` opens
  *View…* / *Query…* only; `sqlquery-import` (the `.nav-import-caret`, same 24×24 look as every other rail
  section's caret) opens *Import View .json…* / *Add Query from Library…*. Both menus are the package's
  `ComposeAddItems` (given `kinds={["view","query"]}` for "+") behind `useAnchoredMenu`'s portal — the
  anchoring hook and the item list live in `web/compose-ui`, so this app keeps no copy (the old
  `sqlquery-add` + `nav-add-sqlquery` pair is gone; so is the batch-1 fold of the import INTO the "+").
  The items' test ids did not change when they moved (`sqlquery-add-view-import`,
  `sqlquery-add-query-library`). "+"'s disabled reason is both its `title` and an `aria-describedby`
  description; the caret stays enabled (importing is a file operation) and only its Library item
  inherits the reason.
  **"+" adds EXACTLY the one node it names (owner batch 3, 2026-12-04).** It used to seed the starter
  composition — a `reports` View, a `patients` View and the Query over them
  (`lib/composeStarter.ts` via `seedStarterCanvas`) — on the FIRST `+ → Query…`, so one click grew the
  canvas by three nodes (owner: "why does adding a query automatically add reports and patients
  views?"). `composeStarter.ts` and `seedStarterCanvas` are DELETED, not disabled: nothing seeds on a
  manual add, and nothing needs to on a LOAD either — every load already ships its first View (an
  example package carries `MeasureReportPopulations`; a reset/fresh workspace starts from the
  measure-derived `reports` View built in the reset handler). `+ → View…` keeps R28's promise (one View,
  its ViewDefinition seeded from the measure, reading the CQL output); `+ → Query…` adds one Query with
  `SELECT 1 AS one`, no dependencies, and the dependency picker in its bar. Journeys 55 and 27 pin it.
  **The main-area tab names the node it shows.** The editor tab is the workspace's one canvas, but what
  it displays is the node the drawer opened on it, so `composeTabLabel`/`composeTabTitle`
  (`lib/navSections.ts`) label it with the ACTIVE node's own label and put the kind in its tooltip and
  accessible name (`View patients`, `Query adults`). It follows a rename and a node switch because both
  write `entry.activeNode`. Journey 56 pins it.
- **The console is the only output surface (R30).** Its tabs are **Results | SQL | CQL | AST** for a
  CQL evaluation AND for a View/Query run, showing whichever ran LAST (the App's `composeRun` +
  `lastRunKind`): Results = the shared notice + `ResultsTable` (whose footer carries the pager AND the
  composer's `compose-status` line, one row);
  SQL = the SQL that produced those rows plus a line naming the run, AND the run's three steps under it
  (`HowItRan`, the same component the viewing room renders under its SQL tab — the separate
  "How this ran" tab is GONE, owner review 2026-12-04; a CQL run has no steps, so nothing is added).
  A node run switches the console to Results when the kind changes or the run failed.
  **One load, one settled result (owner batch 3, 2026-12-04 — "why does it flash the measure results
  still?").** "Whichever ran last" alone showed two states on every load that had a View open: the CQL
  evaluation's 10-row measure table landed first (measured at 25.8 s), then the View's 62 rows replaced
  it (27.9 s). The composer reports `onRunPending` — a run for the open node is QUEUED (its debounce is
  ticking), WAITING for `reportsPending` to clear, or IN FLIGHT — and for that window
  `consoleRunKind(lastRunKind, nodeRunPending)` (`lib/consoleDisplay.ts`) makes the console show the
  NODE, never the evaluation. The evaluation's rows still exist (`evalResult`) for the Views to read;
  only their DISPLAY waits, and there is no display delay. `pendingRunEnvelope` keeps `data-running`
  honest through the wait (queued/waiting/in-flight) so the line never claims the node is idle. With no
  View or Query open nothing is pending and the evaluation renders once. Journey 57 attaches a
  MutationObserver to the console's Results area through a load and asserts the measure table never
  renders and exactly ONE settled result appears (with the timeline in the assertion message).
- **The classic View pane is GONE (R28).** `ViewPane.tsx`, `ViewOutput.tsx` and `VdForm.tsx` are
  deleted with their CSS (and `lib/vdForm.ts`): every ViewDefinition is a View of the workspace now, and
  the shared pane's editor for a View IS its ViewDefinition JSON. The old pane's R20 waiting line is the
  shared notice's `measure_reports_missing` sentence (`MISSING_REPORTS_SENTENCE` in `lib/composeRun.ts`,
  also emitted by the worker) — what the View reads, that the session has none, and that evaluating the
  measure makes it run by itself.
- **The resource types live in the View's `Reads` control (R31, re-cut by the owner 2026-12-04).**
  There is NO Resources drawer: the drawer is two lists, Views and Queries. `lib/readsChoice.ts` owns
  the rule behind the pane's `Reads` dropdown — `source` says WHICH TABLE (`dataset` | `measureReports`),
  the ViewDefinition's `resource` says WHICH TYPE, and the one control offers every type the loaded data
  holds with its count (from `datasetTypeCounts`, so it equals `SELECT resourceType, count(*) FROM
  resources GROUP BY 1`) plus ONE MeasureReport choice. Choosing one writes those two fields and NOTHING
  else: a View's columns are its own, and a path that does not exist on the new type comes back empty in
  the table (visible) rather than being silently rewritten here. A resource type is never a dependency:
  a Query's `dependsOn` lists Views and Queries only.
  **MeasureReport is one concept, not two (owner batch 2, 2026-12-04).** The dropdown used to offer the
  dataset type `MeasureReport` AND `MeasureReports (CQL output)`. `measureReportReadTarget` is the one
  precedence: the CQL evaluation's reports when the session has any; the dataset's own MeasureReport
  resources only when the CQL output is absent AND the dataset holds some; otherwise it stays on the CQL
  output, where `measure_reports_missing` is the honest answer and the View runs by itself once they
  exist. `readValueOf` maps both stored spellings to the one value, and the option's label says which
  source it will use (`MeasureReport · 66 reports (from the CQL evaluation)`).
- **One gotcha that cost a debugging session:** the pane's editors are keyed by node LABEL internally and
  re-published under the current INDICES; an index-only map kept handing out a REMOVED node's disposed
  editor, so a write went nowhere (silently). If you touch `ComposeEditor`, keep both halves.

- **UI vocabulary (owner ruling, Amendment 4 + R27):** the user-visible strings say **View** and
  **Query** only; the words "composition" and "node" appear nowhere a person reads. The words SQLQuery /
  SQLView / ViewDefinition stay in exported files, canonical/profile URLs, identifiers and these notes.
- **Doctrine, restated:** every View STATES its source (`dataset` = the loaded `resources` table,
  `measureReports` = the CQL's output); the row and the bar say which. The worker REFUSES a View without
  `source` before anything runs — it is never defaulted.
- **NO Run button — the active row is what runs (Amendment 4):** an edit, a row change, a new reports
  table or a `stale` flip runs the ACTIVE View or Query through the app's recalculation delay — **800 ms
  when CQL recalculation is OFF** ("recalc off" is about the cost of CQL evaluation; a compose run is
  cheap, and without it there would be no way to run at all). The MeasureReports rules (absent →
  `measure_reports_missing`, stale → warning) are evaluated BEFORE every run. A change during a run is
  queued, never dropped. The status line `compose-status` (`data-run-seq` / `data-status` /
  `data-target`, grammar from `web/shared/compose/composeStatus.ts`) always names the View or Query that
  ACTUALLY ran; a failed run keeps the last good rows and says so. **No Diagnostics tab and no
  composition header (Amendment 6, R17):** every error and warning of the last run is the notice block
  ABOVE the table (`compose-notice`; one `compose-notice-row` per diagnostic, `severity · code —
  message`; `role=alert` with an error, `role=status` with warnings only; a clean run shows no block and
  "No diagnostics" appears nowhere); the status line never says "see Diagnostics". The three steps
  (① Generate ② Create ③ Execute) and the counters are DETAIL under the SQL tab ("How this ran"
  `compose-how-it-ran`, always rendered, tab-hidden; never a diagnostic). The request carries `target`
  (`readComposeTarget`, typed `ComposeRequestInvalid` at the worker boundary); the MeasureReports check
  stays document-wide (B-4). The step logic is the shared reducer
  `web/shared/compose/composeSteps.ts` (`stop_after` stays in the protocol); the worker only
  binds tables, the Pyodide handle and the engine.
- **A failed run never shows a stale success (REV-103/104):** when the table keeps the previous run's
  rows after a failure, the status line names them (there is no `compose-stale-rows` block any more;
  the journeys assert its absence); when the REQUEST itself throws (`{ ok: false, error }`, or no
  envelope) the run is reported (`data-run-seq` moves) and "How this ran" describes THAT run
  (`thrownRun` in `composeReport.ts`) — never the previous run's "Execute — ok".
- **The canvas's own bar carries the Table-name field** (`compose-view-label`, with its problem as a
  `role=alert` `compose-label-problem`) and Export (`compose-export`); removals are the dependency
  chips' own controls and the drawer row's ×. A rename typed in the bar or in the drawer writes the
  same document field through the same rule.
- **The canvas's dependency picker** lists at most 5 nodes and a final "+N more" row through
  `web/shared/compose/pickerWindow.ts` (one copy, both apps); R15's wrapping applies to the viewing
  room's tab strip (this app's rows are a list, which wraps too).
- **Web component (RV-A4-04):** `<cql-cleanroom>` mounts the app in a shadow root and sets its own
  container as the portal host (`web/shared/compose/portalHost.ts`, shared with the viewing room), so
  the "+" and "Depends on" menus render INSIDE the shadow tree where the app's CSS reaches them. Both
  apps' `useAnchoredMenu` ask `focusedElementOf` (`web/shared/compose/focusedElement.ts`, React-free)
  who is focused — inside a shadow root `document.activeElement` is the host. Journey CR-31 mounts the
  component (it writes its harness page into the previewed `dist/`) and drives + with the keyboard.
- **Export (RV-A4-06):** a View's Bundle entry carries `resourceType` = the canonical
  `https://sql-on-fhir.org/ig/StructureDefinition/ViewDefinition` — the form `fhir4ds.viewdef.
  parse_view_definition` accepts (it REFUSES the literal `ViewDefinition`). Export only.
- **Refused before anything runs (CR-32):** a shape the rules refuse can still be authored in a
  Query's JSON view (`sql: ""`, a `dependsOn` of `""`): `ComposeDocumentInvalid`, the footer names the
  node, Create/Execute `not_run`, planner calls 0, the table keeps the last good rows.
- **Serialised compose requests (RV-A4-05):** the worker serves `compose_sqlquery` requests one at a
  time through `web/shared/compose/serialQueue.ts` (`stage()` replaces the reports table; an
  interleaved run could double rows). Other request types keep their turn.
- **Cache rule (`web/shared/compose/composeCache.ts`, plan §6.6):** generated SQL per
  top-level view block and per query, keyed by the exact canonical JSON of every input
  (Library + dependency map + table mapping), namespaced by wheel hash+version and
  `engineGeneration()`. A view is reused only if the engine map holds (label, block key)
  with the view's exact statement AND the engine answers its column probe. Rows are never
  cached; the query always runs; nothing is persisted. On any surprise the run is
  uncacheable and Python plans it in full. **A stale hit is a silent-wrong-answer defect** —
  if you add an input the planner reads, add it to the key (`computeKeys`) and a row to
  `web/viewing-room/tests/unit/composeCache.test.ts`.
- **MeasureReports:** absent (measure never evaluated) → the run FAILS
  (`sqlquery-reports-missing`); never an empty table. Stale (CQL text or dataset changed
  since the evaluation, see `reportsProvenance` in `App.tsx`) → the run succeeds with the
  `sqlquery-reports-stale` banner. The reports table (`__cleanroom_compose_reports`) is
  re-staged on every run that needs it.
- **No false error while the reports are still being produced (owner batch 2, 2026-12-04).** The App
  passes `reportsPending` (the CQL heartbeat is armed, an evaluation is in flight, or an example package
  is still loading) and the composer does NOT schedule a run whose target reads the MeasureReports until
  it clears — otherwise that run could only answer `measure_reports_missing`, and it queued behind the
  very evaluation that produces them (measured: error at 14.7 s, reports 15.7 s, rows 17.8 s on every
  example load). `loadExample` also clears the session's reports, `composeRun`, the console result and
  the run ring: a replaced workspace's rows are another measure's answers and must not be shown, then
  re-run (the "some rows, then the final rows" half). Journey 54 watches every DOM mutation of a load and
  asserts no notice, no error text and exactly one settled run.
- `+SQL` is disabled with the reason when the installed wheel lacks the planner (boot probe
  → `capabilities.compose`). `web/cql-cleanroom/vite.config.ts` no longer falls back to a
  hardcoded wheel name: no wheel in `public/` fails the build.
- Journeys: `tests/e2e/journey-compose.spec.ts`. When 5176 is held by another
  session, copy `playwright.config.ts` to a temporary `playwright.compose.config.ts`
  with baseURL/port 5181 and `reuseExistingServer: false`, run
  `npx playwright test -c playwright.compose.config.ts tests/e2e/journey-compose.spec.ts`,
  then delete the temporary config. Shared unit tests live in
  `web/viewing-room/tests/unit/compose*.test.ts` (one copy for both apps).
- **The cms125 showcase (journey 16, the plan §9 demo):** a fresh standalone boot loads it in
  the CELL view, where the auto-evaluate heartbeat is suppressed (`App.tsx`, the
  `cellsViewActive && activeTabIsLibrary` guard) — NO MeasureReports exist until the text
  view (or a host tab) runs the heartbeat. With recalc on, the composer
  (`ComposerPane`, the shared pane's host) auto-runs the composition when it opens, so the
  first "Run → …" a presenter clicks is already a Re-run;
  to show "First run" on stage, turn recalc off or edit a view first. Verified 2026-12-01:
  66 MeasureReports → 66 rows (`patient_id, initial_population, denominator,
  denominator_exclusion, numerator, birth_date, gender`).

## The OMOP example: every table, data fetched from HF (2026-12-04)

- **What it is.** `public/examples/omop-workspace.zip` (~6 KB) — the workspace's whole canvas in one
  package: the 14 ViewDefinitions of the wheel source `fhir4ds/viewdef/resources/omop` (labelled with the
  TABLE each Query reads, so `drug_exposure__medication_request`, and `dataset_conceptmap` for the
  ConceptMap View) and the manifest's 9 SQLQueries (labelled with their table names) plus R23's
  `omop_conceptmap` QUERY. It opens on `drug_exposure`. Generated ONLY by
  `scripts/build_omop_example.py` (never hand-edit the zip): `--check` compares bytes against the pin,
  `--check --offline` skips the server question, `--update-pin` re-pins. The pin is the VIEWING ROOM's
  `scripts/omop_concept_map_pin.json` — one pin for both apps.
- **NO DATA IS BUNDLED** (owner, 2026-12-04: "We want it to work like the viewing room and get the data
  from the hf repo … we can't bundle the data in the wasm because it will be on our site"). The package
  carries the document and a note — no `tests/` resources at all. It declares `remoteData`: the SAME base
  (`https://huggingface.co/datasets/fhir4ds/omop-demo/resolve/main`) and the SAME three file names the
  viewing room's samples read (`patient-`, `encounter-`, `medication-resources.ndjson`, ~10 MB,
  2772 resources after the union). `lib/remoteDataset.ts` fetches and parses them at LOAD time and reports
  progress in the status note; **all-or-nothing**: every file is fetched and parsed before anything is
  swapped, a failure names the URL (`HTTP <status>` / the parse error with its line) and the previous
  workspace stays untouched, and there is NO fallback to bundled data because there is none. The union is
  de-duplicated by `(resourceType, id)` and two files that DISAGREE about one resource are an error, not a
  silent pick. The pytest pins the declared URLs against `web/viewing-room/src/lib/samples.ts`, so the two
  apps cannot drift; the journey skips ONLY with "HF unreachable" in its reason, and the fetch/parse logic
  is unit-tested with mocked bodies either way.
- **The data is read ONCE per dataset identity, and the example loads once per request** (owner,
  2026-12-04: "im getting 0 rows from any of the omop views/queries. it is also very slow to execute each
  one"). Two halves, both load-bearing:
  - `lib/remoteDataset.ts` keys a read on `datasetIdentity(urls)` and keeps the parsed union for the page
    session: a call that arrives while a read is IN FLIGHT joins it, a later call for the same files is
    answered from memory, and only a FAILED read is forgotten (a retry must read again). Before this, every
    boot fetched the three files twice — React StrictMode mounts the app twice, so `loadExample` ran twice
    and read 10 MB twice (measured: 6 responses for 3 files on the dev server, 3 on a production build).
  - `App.tsx` wraps `loadExample` in a per-example in-flight map (`exampleLoadsRef`), so a second request for
    an example already loading JOINS the first instead of swapping the same workspace twice. Journey
    `journey-omop-example.spec.ts` counts responses with `page.on("response")`: exactly 3 for a cold load,
    still 3 after a node run, still 3 after re-loading the same example (a reload is a new page session and
    re-reads; that is stated, not hidden).
- **A remote file the document declares is DOWNLOADED BY THE APP, verified, cached, and materialised ONCE
  per session** (owner, 2026-12-04: "the 27 MB concept-map Parquet was re-read on every run"; owner,
  2026-12-05: "download remote data in JS and load it into a table, instead of letting DuckDB read the
  URL"). There is ONE way a declared file arrives, and DuckDB never sees its URL:

  1. **Fetch** — `web/shared/compose/remoteSource.ts::loadRemoteSource` fetches the pinned URL itself and
     reads `response.body` through a reader, so the pending run can say what it is doing. Progress rides
     the run's OWN request id (`compose_progress` messages; `workerRequest(msg, onProgress)` in
     `components/BootOverlay.tsx`), is throttled to ~100 ms, and is cleared the moment the transfer ends.
     The pending state renders it BESIDE the spinner (`compose-download-progress`), never in the status
     line: `Downloading omop_conceptmap · 12.3 of 27.0 MB`. No total is invented — a response without a
     `content-length` says only what has arrived (`… · 12.3 MB`).
  2. **Verify** — byte length AND md5 against the document's pin (`md5.ts`, RFC 1321, own implementation
     because Web Crypto has no MD5; vectors in `tests/unit/md5.test.ts`). A mismatch is a typed
     `RemoteSourceError` naming the file and both values: the run stops, no table is built, and there is
     no fallback to the URL.
  3. **Cache** — the Cache API, key `url?fhir4ds_release=<release>&fhir4ds_md5=<md5>`
     (`REMOTE_SOURCE_CACHE = "fhir4ds-remote-sources-v1"`). A hit costs ZERO requests and is RE-verified; a
     damaged entry is dropped and re-downloaded; a cache that cannot be opened/read/written is a visible
     note on the run report (`· the browser cache is unavailable …`). Never stale bytes, never silence.
  4. **Table** — `db.registerFileBuffer(<table>.parquet, bytes)` + `CREATE TABLE … AS SELECT * FROM
     read_parquet('<registered name>')`, then the registered file is released (the table owns the data).
     The authored SQL keeps `read_parquet('<url>')`; `substituteRemoteReads` swaps in the table for the SQL
     the ENGINE runs, and `unsubstitutedRemoteReads` STOPS the run (`compose_remote_read_unsupported`) if a
     declared URL survives in another reader form.
  - `compose_sqlquery` carries `remote_session` (the App's `datasetSessionEpoch`, bumped whenever the
    dataset changes — a new example load is a new dataset). The worker keeps one table per
    `(url, release, md5)` (`__cr_remote_<file>_<hash>`) and DROPS them all when the session changes, so one
    workspace's copy never answers another's question. A dropped or un-droppable table is logged by name.
  - The run REPORT says where the bytes came from: `HowItRan` renders one `compose-remote-source` line under
    ③ Execute — "… — from network (verified against the pin), and later runs of this session reuse it" /
    "… — from cache (verified against the pin), …" / "… — reused for this session", plus any cache note.
  - **The FIRST run of a session is the one that builds the session tables, and the app now says so**: each
    `compose-session-table-<label>` line carries that table's own build cost — "Held omop_conceptmap
    (3,345,301 rows) as a session table — precomputed once in 1.8 s; later runs of this session read the
    table" — because the node's `ran X s` is the RUN's time and would otherwise leave a 27-second first run
    unexplained. Attributed by measurement (2026-12-05, instrumented worker, `?example=omop-workspace`):
    `dataset_conceptmap` **16.3 s** (108,690 rows of FHIRPath flattening over the dataset's ConceptMaps),
    `omop_conceptmap` **1.8 s** (the `SELECT DISTINCT` + supplement union + anti-join over 3.3 M rows),
    the five `drug_exposure__*` source views 0.6 s, the transfer + verify 2.9 s, and the raw
    `CREATE TABLE … AS SELECT * FROM read_parquet('<registered>')` **6 ms**. So the map's dedup is NOT the
    first-load cost, and no reader re-deduplicates anything: readers read the held table (0.2–0.3 s).
  - Measured steady state (chromium, 2026-12-05, one context: cold → warm → cache-cleared): first load
    29.0 s wall to `drug_exposure`'s answer with **1** parquet request; warm reload 28.7 s with **0**
    requests; cache-cleared reload 29.2 s with 1 — 1461 rows every time. Every node AFTER the build:
    person 0.2 s / visit_occurrence 0.3 s / condition 0.2 / procedure 0.2 / drug_exposure 0.2 /
    measurement 0.2 / observation 0.2 / death 0.2, `omop_conceptmap` (capped 5,000) 1.5 s — measured
    identically on the pre-change snapshot, so nothing regressed. Analytics demo: 66 / 74 / 24 / 10 / 8 / 0
    / 15 rows, its first map-reading node 5.7 s before and 5.6 s after, every later node 0.0–0.2 s.
    Batch 5's measurement stands: map reads across 8 node runs 14 → 2.
  - Guards against the per-query re-dedup creeping back: `web/viewing-room/tests/unit/composeMapOnce.test.ts`
    (the statement a READER executes carries no `DISTINCT`, `read_parquet` or `UNION` and names the held
    table; the map's build runs exactly once across two runs and reads the verified copy, never the URL) and
    journey *"a map-reading node's steady-state run is fast"* (steady-state `ran` under 5 s on three nodes).
  - The viewing room does NOT pass `remote` (its R23 measurement chose the lazy read, and it loads `httpfs`
    for it); its SQL runs verbatim and it claims no source step. Do not "fix" it by copying this without
    redoing that measurement. The Cleanroom no longer depends on DuckDB's HTTP filesystem for a declared
    source at all — that is the point of the change.
- **A zero-row answer says WHY** (`lib/emptyResult.ts`, owner: "im getting 0 rows from any of the omop
  views/queries" — and nothing on screen said why). The sentence is derived from the loaded dataset's
  resource-type counts (the ones the Reads control shows) and the resource types the node reads (a View's
  own `resource`; a Query's, through its dependencies): "This dataset has no Condition resource (0 loaded),
  so Query condition_occurrence answers no rows."; when every type it reads IS loaded it says what it read
  and that nothing matched; nothing is shown for a row-bearing or a FAILED run (a failure has its notice).
  It renders in the shared `ResultsTable`'s `empty-hint` (`empty-result-reason`), and the generic hedge is
  what the viewing room still shows.
- **The concept map is the terminology demo server's** (R23), never a snapshot: the map file is never
  committed, packaged or put under `public/`. Its Query is `SELECT DISTINCT *` over (server map UNION ALL
  dataset supplement): a dataset holding more than one ConceptMap (this example's three files each carry
  one, and two of them map the same codes) otherwise fanned out every dependent join — measured, 25
  patients became 50 `person` rows. The same DISTINCT lives in the viewing room's generator (its samples'
  rows are unchanged; the two bodies stay equal, which the pytest asserts).
- **A canvas-only example is a package with NO library** (`resources/extras/compose.json` =
  `{document, activeNode, remoteData}`; `lib/madiePackage.ts::readExampleComposition`). `loadExample`
  applies it, opens the named node, and — because nothing could ever evaluate — skips the measure, the
  parameters and the entry library tab. `active`/`mainLib`/`runLib` are `undefined` in that state by TYPE
  (`WorkspaceLibrary | undefined`), so every consumer either handles it or the type checker says so; `main`
  stays an empty `LibraryText` so the CQL surface degrades rather than crashing. Do not restore an
  `libraries[0]` assumption. An empty buffer is "nothing to parse", not an engine error (`EditorPane`).
- **A pending run is the app's spinner and NO sentence (owner batch 4, 2026-12-04).** Two complaints, one
  state: *"when i switch between queries or views, it will show the compose-status-line from the prior query
  or view until it finishes running"* and *"the composer's loading state has some text and a box with the
  dashed border … the other sections just have the spinner with no text or a box"*. So:
  - the shared `ResultsTable` renders the app's own spinner (`.compose-spinner` IS `.spinner` — the class the
    rest of the cleanroom loads with) and nothing else: no `Running Query …` sentence, no
    `.compose-empty-hint` dashed box. The run's name moved to the spinner's **accessible name**
    (`runningLine` → `aria-label` + `title`) and to the status element's `data-pending-node`, so "which node
    is running" did not vanish with the text;
  - `statusLine(ran, rowsFrom, pending)` returns **""** whenever `pending` is non-null, which is exactly
    "a run whose result is not the one on screen". Before, it kept the run-on-screen's settled line (and the
    "rows from the last successful run of …" sentence) — the stale line the owner saw. The cleanroom's SQL
    tab still names the run (`Running Query x… The SQL below is from the last successful run of View y.`),
    because an unlabelled statement from the node the user just left is the same staleness.
  - the previous node's ROWS are cleared with its line: the choice both apps make is **clear and show the
    pending state**, never caption the old answer as this one. A RE-run of the node on screen is not a
    switch: `pendingOf` answers null, the settled line and rows stay, `data-running` says a run is going.
  - the results region's height is already stable because the panel is a flex child of a fixed-height
    console/pane (measured: the cleanroom's `results-console` frame is 198 px in both states, the content
    inside it 44 px while pending and 1,655 px for the 66-row table, scrolled). Do NOT add a min-height to
    the pending state: reserving space there is itself a jump.
  - `compose-status` gains `data-pending` / `data-pending-node` (both apps) so a journey can say which run is
    coming while the line is empty. Journeys: `journey-compose-pending.spec.ts` (the switch, and the spinner
    with no sentence/no dashed box/frame height) plus `journey-omop-example.spec.ts` (the slow and fast
    nodes, now reading the spinner's `aria-label`).
- **A package that ships a canvas opens ON it, even when it also has libraries (owner batch 4).** The
  "Analytics on FHIR Demo" carries the CMS125 measure AND a 24-node canvas, so `loadExample` opens the canvas
  on `activeNode` for any package with `extras.compose` (before: only for canvas-ONLY packages, which meant a
  library-carrying example's default node was never shown). The library tabs stay, the measure still
  evaluates, and a View over the MeasureReports answers. Nothing else changes: `cms125-workspace` and
  `cms69-workspace` ship no canvas, so their boot is untouched.
- **The concept map is held ONCE per session, as a table** (owner, 2026-12-04: "precompute the remote map
  ONCE, not per query"). `StepInput.session_tables` (web/shared/compose/composeSteps.ts) lets an app hold a
  plan view as a plain DuckDB TABLE: the worker's `holdSessionView` runs the view's SQL once,
  `DROP VIEW IF EXISTS` + `CREATE OR REPLACE TABLE "<label>"`, and every later run that depends on it reads
  the table — so the map's `SELECT DISTINCT` over 3.3 M rows and its supplement anti-join happen once, not
  once per query. Gating and safety, all load-bearing:
  - the worker's `reusable` rule is "the view's SQL does not read `__cleanroom_compose_reports`" — reports
    change without a session change, so a view over them must never be held;
  - the SIGNATURE the reducer computes per view is its SQL plus the signatures of every planned label its
    SQL names (plan order is dependency order), so editing a ViewDefinition anywhere in the chain rebuilds
    instead of answering stale rows (a stale hit is a wrong answer, never a speed-up);
  - `remote_session` (the dataset epoch) drops every held table and the remote copies together;
  - the run reports them (`envelope.session_tables` → one `compose-session-table-<label>` line under ③
    Execute: "Held omop_conceptmap (3,345,294 rows) as a session table — built once, …" / "… reused for this
    session"). A failure to hold stops the run with `compose_session_table_failed`, naming the view.
  - **The viewing room passes no `session_tables`**: its resources text changes with no session identity, so
    holding a view over it would serve stale rows. Its SQL runs as before.
- **`loadIntoDuckDB` stages the dataset only when it CHANGED** (same card): the staging is a multi-second
  INSERT of every resource, it ran on every dataset-reading run, and the table it fills is identical for an
  unchanged dataset. `stagedDataset` (the exact `JSON.stringify(ds)`) short-circuits it; a new dataset — or
  the page's first load — stages in full.
- **Each OMOP Query reads only the code systems its table can use** (owner, 2026-12-04: "read only the code
  systems that table can use … never a code filter"). The example's generator
  (`scripts/build_omop_example.py`) appends `AND <alias>.source_system IN (…)` to every concept-map join,
  derived — never guessed — from the join's own literal (`person`) or from the source View's expression
  for that column (`%<name>_uri` constants) plus the systems its fallback can emit, measured on the shipped
  dataset and recorded in `OBSERVED_SYSTEMS` with the date. `concept_map_system_sets` refuses (exit) a join
  it cannot derive rather than reading the whole map silently, and
  `fhir4ds/sqlquery/tests/test_omop_cleanroom_example.py` pins the derived sets per table and imports the
  generator's own functions (one implementation, so the test and the shipped SQL cannot drift).
- **A run whose Views read the DATASET must send the dataset.** `resources` exists only after
  `loadIntoDuckDB`, which used to run on every `evaluate_library` and nowhere else — so a workspace that is
  never evaluated had no `resources` table and every View answered 0 rows. `composeRun.ts` now attaches
  `dataset` to the `compose_sqlquery` request when the run's source plan names `dataset` (never for a
  MeasureReports run), and the worker stages it in the same `stage()` step the reports use.
- **The 5,000-row cap is the ENGINE's** (`NODE_ROW_CAP` in `lib/composeRun.ts`, applied in
  `cleanroom.worker.ts::composeEngine.query` as `SELECT * FROM (<sql>) LIMIT cap+1`): the concept-map node
  answers 3.3 million rows, and materializing that as one JSON string died with `Invalid string length`
  before the app could cap anything. The app still truncates and warns (`Showing the first 5000 rows`),
  which is why the engine fetches ONE row past the cap.
- **Tests.** `tests/unit/omopExample.test.ts` (the committed zip as the app reads it: 24 nodes, unique
  labels, no `omop.`, the declared HF URLs == the viewing room's, the pin's `sources`, no bundled
  resources), `tests/unit/remoteDataset.test.ts` (mocked bodies: order, de-duplication, conflicts, a URL
  that fails naming itself, a bad line naming file+line, and NO progress after a failure),
  `tests/e2e/journey-omop-example.spec.ts` (the real fetch: loads, lists 24 nodes, `drug_exposure` default
  + 1461 rows, `person` 25 / `visit_occurrence` 1284 / `condition_occurrence` 0, the picker label, the
  pinned-file read, the by-name failure, and a 500 data file failing the load by name with nothing swapped
  in), and `fhir4ds/sqlquery/tests/test_omop_cleanroom_example.py` (node mapping, the SQL is the wheel's
  own, the declared URLs vs samples.ts, and desktop-DuckDB rows over its OWN small local fixtures — it is
  about planning, not the app's data source).

## The "Analytics on FHIR Demo" workspace: the measure AND the OMOP tables, one dataset (0.0.28)

`public/examples/analytics-on-fhir-demo.zip` (503,719 B; `?example=analytics-on-fhir-demo`; *File ▸ Recent
Workspaces ▸ Analytics on FHIR Demo*) — the owner's batch 4 ask: "a bundled example that contains the CMS125
workspace … PLUS all the OMOP Views and Queries from the OMOP example … using the CMS125 test data as its
dataset (no HF download)". Generated by `scripts/build_analytics_demo.py`, a SIBLING that **imports**
`build_omop_example` (one implementation of the mapping — a second copy of the SQL could drift; a pytest
asserts the OMOP nodes are identical to `omop-workspace`'s).

| part | what |
|---|---|
| the CQL side | the `cms125-workspace.zip` package **byte for byte**: 10 libraries, the Measure, 32 value sets, 66 test cases + 66 expected MeasureReports, 206 resources |
| the canvas | `resources/extras/compose.json`: `MeasureReportPopulations` (first, `source: measureReports`) + the 13 OMOP Views + the 10 OMOP Queries = **24 nodes** (no `dataset_conceptmap`: CMS125 carries no ConceptMap — see the batch-5 note below) |
| dropped | `resources/extras/view-MeasureReportPopulations.json` — its View is a node of the canvas now; carrying both makes the app open one and warn about the other |
| `remoteData` | **none**: the CMS125 test data IS the dataset. Only `omop_conceptmap` reaches the network (the pinned terminology-server map), as in `omop-workspace` |
| `activeNode` | `MeasureReportPopulations` — 66 rows from the CQL evaluation, and it needs no terminology server, so the first screen answers |

Row counts measured in chromium (2026-12-04, through the terminology relay) for every OMOP table on this
data — the zeros are answers, and each says why in the results area:

| node | rows | why when 0 |
|---|---|---|
| `person` | **66** | — |
| `visit_occurrence` | **74** | — |
| `condition_occurrence` | **24** | — |
| `procedure_occurrence` | **10** | — |
| `drug_exposure` | **8** | — |
| `observation` | **15** | — |
| `device_exposure` | **0** | this dataset has no `DeviceUsage` resource (it has `DeviceRequest`) |
| `measurement` | **0** | no `ConceptMap` resource → the View's dependency chain is empty (and no Quantity-valued Observation matches) |
| `death` | **0** | reads `Patient` (66) and no row matched |
| `omop_conceptmap` | **5,000** (capped) | the map itself; "Showing the first 5000 rows" |

`device_exposure` and `death` are the two OMOP Queries with **no** concept-map join, which is why the
zero-row journey uses `device_exposure`: the promise is pinned with no network and no server allow-list.

Tests: `tests/unit/analyticsExample.test.ts` (the app's own package loader: 10 libraries, 206 resources,
24 nodes, `activeNode`, `source` per View, no `remoteData`, no `dataset_conceptmap` node,
`validateComposeDocument` clean, registered in `PINNED_EXAMPLES`), `tests/e2e/journey-analytics-demo.spec.ts`
(loads + note + picker label + the rail's counts + every OMOP node row + the default node's 66 rows +
`device_exposure`'s reason + `person`/map with the relay + **the concept ids**), and
`fhir4ds/sqlquery/tests/test_analytics_demo_example.py` (`--check --offline` byte-clean, CMS125
byte-identity, the canvas, the measure View == CMS125's own ViewDefinition, the pinned map, the resource
counts, the anchors, and the concept ids resolved offline from a local stand-in for the server file).

**The demo has NO `dataset_conceptmap` and its map has no dataset supplement (owner batch 5, 2026-12-05).**
The CMS125 package carries no ConceptMap resource, so that View could only ever answer 0 rows — and it
read as if the concept ids depended on it (owner: "i only see one visible omop conceptmap view named
data_conceptmap and it has no filters"). `build_document(..., dataset_supplement=False)` drops both the
View node and the `omop_conceptmap` Query's supplement arm; the OMOP example keeps both (its HF data does
carry ConceptMaps).

**The demo's concept ids POPULATE from the map (same card).** The three joins on FHIR vocabularies —
person.gender_concept_id (`administrative-gender`), visit_occurrence.visit_concept_id (`v3-ActCode`),
condition_occurrence.condition_type_concept_id (`condition-category`) — could not resolve anywhere: an
OMOP *standard concept* is a vocabulary fact, and the pinned AthenA file has NO row for those systems
(measured 2026-12-05: 'female', 'male', 'AMB', 'encounter-diagnosis', 'problem-list-item' → 0 rows; its 11
source systems are NDC, SNOMED, RxNorm, LOINC, ICD-10-*, HCPCS, ATC, CVX). The OMOP example's DATA supplies
them as the `fhir4ds-omop-supplements` ConceptMap; the demo's has none, so
`build_omop_example.FHIR_VOCABULARY_ANCHORS` (7 rows: 8507/8532, 9201/9202/9203, 38000245/43542353) rides
the map Query as an ANTI-joined `fhir_vocabulary` arm — a server release that ever ships one of those codes
wins. The rows are NOT invented: they are exactly what `conceptmap-view.json` yields for that ConceptMap,
and `test_the_anchors_are_the_conceptmap_views_own_rows` re-derives them from
`fhir4ds/sqlquery/tests/fixtures/omop-supplements-conceptmap.json` on every run.

**The fresh-visit default is STILL `cms125-workspace`** (deliberate). Changing it is one line
(`App.tsx`'s `?? "cms125-workspace"`), but a canvas-carrying example now opens its canvas instead of the
library tab, and 20+ e2e specs boot `/` and pin the cms125 boot contract (`bootTextReady` waits for
`[data-testid=cql-editor]`, the cell-view specs, the persistence specs). The demo is one click away in
File ▸ Recent Workspaces and one URL away with `?example=analytics-on-fhir-demo`; promoting it to the front
door is a demo decision, not a defect.

## A node's results page like every other table (owner batch 5, 2026-12-05)

Owner: "can you make the view/query results pagable like the other section results?"

- **ONE page size, in `web/shared/compose/paging.ts`** (`RESULT_PAGE_SIZE = 10`, re-exported by
  `@fhir4ds/compose-ui`). `ResultsTable` (shared, both apps) pages a node's result at that size, and the
  Cleanroom's own `PaginatedTable` (CQL + measure tables) imports the same constant — a second pager with a
  different step in the same console is the inconsistency this prevents. `example-autorecalc.spec.ts`
  pins 10 rows on page 1 of the measure table.
- **The pager** (`web/compose-ui/src/PagingBar.tsx`, rendered by `ResultsTable`): `« first` / `‹ prev` /
  `1–10 of 1,461` / `next ›` / `last »` / `page 1 of 147`, test ids `${testId}-pager|first|prev|range|next|last|page`
  (`output-table-range` in a node's results). It is ALWAYS rendered for a row-bearing table and every
  control is DISABLED with one page (`page 1 of 1`), so a small result says so instead of having no pager.
  Keyboard: the buttons are buttons, and the group answers Home/End/ArrowLeft/ArrowRight/PageUp/PageDown.
- **The row count is the RESULT's, never the page's**, and it is stated ONCE — by the run's statistics in
  the results footer (`Query person · 66 rows · ran 2.3 s`, next to the pager's `1–10 of 66`; owner batch
  6, 2026-12-05). There is no separate `.compose-row-count` line above the table any more: the footer row
  carries both facts, the way every other results section of this app does. A new run starts at page 1
  (`ranAt` effect). The 5,000-row cap and its notice are untouched: the cap is what the engine fetched,
  the page is what the table shows.
- **THE FOOTER (owner batch 6, 2026-12-05).** Owner: *"can we put the number of rows and run stats (e.g.
  `Query person · 66 rows · ran 2.3 s`) in the table footer along with the pager like the results for the
  other sections?"* The other sections are this app's CQL/measure tables (`PaginatedTable`): table →
  `.table-pager` row (controls and range) with `.table-stats { margin-left: auto }` right-aligned on the
  same line. A node's results now do the same, through ONE shared component
  (`web/compose-ui/src/ResultsFooter.tsx`, both apps): `.compose-results-footer` = the pager (`PagingBar`)
  + `compose-status` as the statistics slot, right-aligned, 11 px mono, one `border-top` on the row. The
  status element keeps its testid/role/`data-*` attributes (the journeys' run signal) in EVERY state; it
  is no longer a separate line below the table. A pending run has the footer but no pager and an empty
  line (nothing landed: nothing to page, no size to state); a zero-row answer has the reason above and
  the line below, no pager; a FAILED run keeps its "… could not run. The table shows N rows from the last
  successful run of …" sentence in that slot, beside/under the pager that still pages those rows. The
  `testId` element is now the whole settled block (table's scroll region + footer), so a scoped lookup
  (`output-table` → `output-table-range`) still finds the pager.
- **Journeys** (`journey-compose.spec.ts` 58/59/60/61, added as their own describe): a 1,461-row Query pages
  page 1 → next → last (`1,461–1,461 of 1,461`, the last page holds the single remaining row), the pager is
  keyboard operable, and an 8-row result is one page with every control disabled. The rows come from
  `SELECT … FROM range(1, 1462)`, so these need no dataset, no map and no network. `journey-omop-example`
  pins that the 5,000-row CAPPED map pages too (`1–10 of 5,000` … `4,991–5,000 of 5,000`).
- Every `tableRows(page)` row-count assertion in the compose journeys is now `expectResultRows(page, total)`
  — it checks BOTH the page's row count and the pager's total, so a truncated result can never read as a
  small one.

- **The BUILT-TABLE cache: a computed session table is kept as bytes, and a warm session rebuilds it**
  (owner batch 8, item C). The one-time build of the held tables IS the warm load (batch 7 measured
  `dataset_conceptmap` at 14.5–16.3 s of ~29 s); the remote-source cache removed the transfer, nothing removed
  the compute. `web/shared/compose/tableCache.ts` + the worker's `holdSessionView` now keep the engine's own
  answer: `COPY (SELECT * FROM "<label>") TO '<name>' (FORMAT PARQUET)` writes into the wasm VFS and
  `AsyncDuckDB.copyFileToBuffer(name)` reads the bytes out — both in the shipped `@duckdb/duckdb-wasm`
  1.33.1-dev64.0, both proven against the exact `duckdb-eh.wasm` the app loads. Measured
  (`?example=omop-workspace`, one context): cold 35.6 s → file-cache-warm 33.2 s → **table-cache-warm
  13.6 s**, with the run's line changing from `precomputed once in 20.1 s` to `from cache (built table) in
  0.0 s`. Rules, all load-bearing:
  - the key folds EVERY input of the answer — the plan `signature` (the view's SQL plus each dependency's, in
    plan order), the md5 of the staged dataset, every declared remote source's `url|release|md5`, the engine
    build (`wheelTag()`), the label, and `BUILT_TABLE_VERSION` (`BUILD_VERSION`: bump it when the stored bytes
    stop meaning what they meant — it is in every key, so a bump abandons every entry);
  - a hit is verified TWICE: the entry's stored md5 against the bytes (a damaged entry is deleted, not used)
    and the rebuilt table's `count(*)` against the stored row count (a mismatch drops entry AND table, then
    the table is computed again) — a cache can make a session faster, never answer something else;
  - a view whose SQL reads `resources` may not be cached when the run staged no dataset (`datasetIdentity()`
    is `""`): that is the stale-answer case a cache is most likely to get wrong;
  - only a build of ≥ `MIN_CACHEABLE_BUILD_MS` (5000 ms) is exported, because `COPY … TO parquet` costs
    O(rows): `dataset_conceptmap` (108,690 rows, ~19 s) qualifies; `omop_conceptmap` (3.3 M rows, 1.8–2.0 s)
    deliberately does NOT — exporting it would cost more than the dedup already saved;
  - a cache that cannot be opened, read or written is a NOTE appended to the run's own session-table line,
    never silence and never a failed run;
  - the bytes are the ENGINE's answer, so they ride the same identity as the engine: a different wheel means a
    different key, and `remote_session`'s dataset epoch changes the dataset md5.
  Unit tests: `tests/unit/tableCache.test.ts` (16) — every key input, a damaged entry, a bad count, an
  unavailable/refusing cache, eviction, the line's wording.
