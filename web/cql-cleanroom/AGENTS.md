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

- **0.0.28 (R21/R24): the node surface is the SHARED pane — `web/compose-ui`, the viewing room's own.**
  `SqlQueryPane.tsx` is DELETED; `src/components/ComposerPane.tsx` is a HOST (no second implementation)
  that mounts `ComposePane` from `@fhir4ds/compose-ui` with **no `tabs` slot** (R24: the nodes are rows of
  the Views drawer; the main area repeats no tab strip). Everything about the SELECTED node is shared:
  the bar (table name, the Cleanroom's per-View source selector as `nodeBarExtra`, SQL | JSON over
  Monaco, the dependency picker + R22 badges, Export), the code | output split with MEASURED limits, the
  notice block above the table (`compose-notice`, one row per diagnostic: severity · code — message),
  the SQL tab with "How this ran", the footer `compose-status`. The host keeps what is the app's: the
  document text ⇄ the stored entry, the debounce + serial queue, Ctrl/Cmd+Enter, the transport
  (`lib/composeRun.ts::runComposerNode`) and "Add Query from Library…" (`openJsonFor` →
  `pane.openJson()`). **The pane's test hooks** (both apps use the same ones): it publishes `__crComposeEditors`
  (`node:<i>` / `node:<i>:json`), `__crComposeActiveEditor`, `__crComposeSetDocument`,
  `__crComposeDocument`; journeys type through those (there is no textarea).
- **The Views drawer's node rows are a LISTBOX (T4c a11y).** One composition's rows are wrapped in
  `role="listbox"` named "Nodes of this composition" (`ComposeNodeList`, NavRail), each row an
  `role="option"` with `aria-selected` on the open one; ArrowUp/ArrowDown walk the options, Enter/Space
  opens, Escape leaves the list. They were `role="tab"` rows with no tablist ancestor (invalid ARIA —
  the strip they belonged to is gone). Journey 42 pins it.
- **The classic View pane shares the results chrome:** `ViewOutput.tsx` renders the package's
  `ComposeNotice` + `ResultsTable` (`testId="view-table"`, `cellClassName` keeps the run-to-run diff
  cells). Its waiting/loading/empty states (R20) stay the app's.
- **One gotcha that cost a debugging session:** the pane's editors are keyed by node LABEL internally and
  re-published under the current INDICES; an index-only map kept handing out a REMOVED node's disposed
  editor, so a write went nowhere (silently). If you touch `ComposeEditor`, keep both halves.


- **UI vocabulary (owner ruling, Amendment 4):** the user-visible strings say **View** and **Query** only —
  the nav sublabel (`lib/navSections.ts` `compositionSublabel`: "Composition · 2 Views · 1 Query"), status
  notes, default names, the View pane's form messages, the nav buttons' titles. The
  words SQLQuery / SQLView / ViewDefinition stay in exported files, canonical/profile URLs, identifiers and
  these notes. `journey-compose` CR-1 pins the composer chrome. (Below, "SQLQuery" names the spec artifact
  and the code identifiers, not a label.)
- **Doctrine, restated:** the Views drawer's *Views* (ViewDefinitions) run over MeasureReports ONLY
  (`ViewPane.tsx`) — unchanged. A *composition* (`ComposerPane.tsx`, entry `kind: "sqlquery"`) is a SEPARATE
  kind in the same drawer. Every view STATES its source
  (`dataset` = the loaded `resources` table, `measureReports` = the CQL's output); the tab
  and bar say which; the doctrine line above the tabs states the rule. Nothing in the composition path is
  shared with the View pane. The worker REFUSES a ViewDefinition view without `source`
  before anything runs — it is never defaulted.
- **NO Run button — the active tab is what runs (Amendment 4, one canvas, 2026-12-02):** the canvas is
  the viewing room's (`ComposeEditor` ported): a flat `compose: 3` document read through
  `migrateComposeDocument` (a persisted `compose: 1` document and the v3 starter `reports`,
  `patients`, Query `reports_with_demographics`), tabs `sqlquery-tab-view-<label>` /
  `sqlquery-tab-query-<label>` (R24: these are rows of the Views drawer now, see below), one "+" menu
  (`sqlquery-add-view` / `sqlquery-add-query`, in that drawer's toolbar), a
  `sqlquery-depends` multi-select, per-node `sqlquery-export`. A tab change, an edit, a new reports
  table or a `stale` flip runs the ACTIVE node through the app's recalculation delay — **800 ms when
  CQL recalculation is OFF** ("recalc off" is about the cost of CQL evaluation; a compose run is
  cheap, and without it there would be no way to run at all). The MeasureReports rules (absent →
  `measure_reports_missing`, stale → banner) are evaluated BEFORE every run, recalc setting
  notwithstanding. A change during a run is queued, never dropped. The footer `compose-status`
  (`data-run-seq` / `data-status` / `data-target`, grammar from `web/shared/compose/composeStatus.ts`)
  always names the node that ACTUALLY ran; a failed run keeps the last good rows and says to edit the
  node or switch tabs and back to run again. **No Diagnostics tab and no composition header
  (Amendment 6, R17 — the viewing room's canvas):** every error and warning of the last run is the
  notice block ABOVE the table (`compose-notice`; one `compose-notice-row` per diagnostic,
  `severity · code — message`; `role=alert` with an error, `role=status`
  with warnings only; one row per diagnostic: severity · code — message; a clean run shows no block
  and "No diagnostics" appears nowhere); the footer never says "see Diagnostics" (`statusLine` has
  no pointer any more). The three steps (① Generate ② Create ③ Execute) and the counters are DETAIL
  under the SQL tab ("How this ran" `compose-how-it-ran`, always rendered, tab-hidden; never a
  diagnostic). The request carries
  `target` (`readComposeTarget`, typed `ComposeRequestInvalid` at the worker boundary); the
  MeasureReports check stays document-wide (B-4). The step logic is the shared reducer
  `web/shared/compose/composeSteps.ts` (`stop_after` stays in the protocol); the worker only
  binds tables, the Pyodide handle and the engine.
- **A failed run never shows a stale success (REV-103/104):** when the table keeps the
  previous run's rows after a failure it carries `compose-stale-rows` ("Rows from the
  previous successful run: Ran <node> · N rows"); when the REQUEST itself throws (`{ ok:
  false, error }`, or no envelope) the pane reports the worker's own error, counts the run
  (`data-run-seq` moves) and "How this ran" describes THAT run (`thrownRun` in
  `composeReport.ts`: Generate failed, Create not_run, Execute failed, planner calls 0) —
  never the previous run's "Execute — ok". Its journeys are CR-1…CR-30 (+ the web-component
  journey) in `tests/e2e/journey-compose.spec.ts`, plus the Amendment 6 journeys 33–37 (no
  Diagnostics tab, resizable split, wrapping tabs, capped picker, one editor SQL | JSON).
- **R24 (0.0.28): the composer's NODE TABS are rows of the Views drawer** (owner 2026-12-03: "the tabs
  in the viewing room should be in the left pane in the cleanroom"). The composition OPEN in the main area
  lists its Views and Queries as drawer rows (`compose-node-row`, `lib/navSections.ts::composeNodeItems`;
  View/Query badge, the View's source, an × remove; ids stay `sqlquery-tab-{view,query}-<label>`), and
  picking one stores `entry.activeNode` (`state/workspace.ts`, schemaVersion 8 — the v7→v8 migration is a
  no-op: a record without `activeNode` opens its LAST node) and opens the composition on that node. The
  MAIN area shows the active node only: no tab strip and no "+" of its own (it is the shared pane; its bar
  still carries the Table-name field, Remove and Export, and a rename typed there or in the drawer writes
  the same document field through the same rule). The drawer's `sqlquery-add`
  menu (`Add View… / Add Query… / Add Query from Library…`) adds to the OPEN composition. Rename happens
  where the name is shown (the drawer row; right-click → Rename or double-click) with the shared rules
  (`composeRenameProblem`/`renameComposeNode`: sql-name, unique per composition, carries `dependsOn`);
  removal is refused naming the dependent (`composeRemoveProblem`). Only the OPEN composition's nodes are
  listed — two compositions may carry the same labels, and a drawer row must name exactly one node.
  **A rename does NOT rewrite the author's SQL text** (the old table name stays until its author edits the
  SQL; the run then fails naming it — the same rule as the viewing room). One transport, ready for the
  shared pane: `src/lib/composeRun.ts` (`runComposerNode`, the pane's `runNode`). Journeys 38–41.
- **The canvas lays out like the viewing room's (Amendment 6, 2026-12-03; R21/R24, 0.0.28):** (R14) the
  code | results boundary is the SHARED pane's (`compose-splitter`, `role=separator`,
  `aria-orientation=horizontal`; drag, or ArrowUp/ArrowDown on it — the limits are MEASURED at each
  drag/press: the composer keeps its chrome plus about five code lines, the output its tab strip, a
  status line and three rows), and the code editor is Monaco. The app's own `Splitter`
  (`sqlquery-splitter`) is the editor | console divider only. Nothing is persisted. At a 720 px window
  the editor area is tight, so code and results sit near their floors until the console is dragged away
  or the window is taller. (R15) there is no node strip any more: the composition's nodes are the Views
  drawer's rows (no horizontal scrolling there either); the "Depends on" picker lists at most 5 nodes
  (`PICKER_CAP`) and a final `compose-depends-more` row ("+N more", `role=option`; Enter/click expands;
  reset when the picker closes or the search changes) through `web/shared/compose/pickerWindow.ts` (one
  copy, both apps). (R16) an INVALID JSON draft survives SQL | JSON with `compose-json-error`; a valid
  one is the document's already and is dropped with the view. Tabs are bordered and joined to the node
  bar and to the results box (R10). The CQL
  console's own diagnostics (`console-diags`, the list inside the console's Results panel; the console's
  sub-tabs are Results | CQL | SQL | AST | Measure Report | Funnel) are a different surface and are
  unchanged. Journeys 33–37.
- **The CLASSIC ViewPane (Views drawer, `ViewPane.tsx` + `ViewOutput.tsx`) is not the composer** — it
  runs one ViewDefinition over the session's MeasureReports and auto-runs when the reports or the text
  change (`canAutoRun`, `ViewPane.tsx`). Until the CQL evaluation has produced reports the Results
  area says so: `view-output-waiting`, `role=status`, "Waiting for the measure evaluation…" (R20,
  owner 2026-12-03: a bare spinner read as a hang). With reports present, no result and a flatten in
  flight (or about to start) it is still the spinner. Journey in `tests/e2e/vd-form-editor.spec.ts`.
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
