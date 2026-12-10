# web/viewing-room — notes

Browser SQL-on-FHIR viewer: Pyodide (fhir4ds wheel) generates SQL text; DuckDB-WASM
executes it verbatim (exact-SQL doctrine). Playwright serves the BUILT dist on :5177
(`npm run build && npm run preview`); vitest runs `tests/unit`.

## Composition canvas (2026-12-01 → Amendment 4 "one canvas", FEATURE_SQLQUERY_COMPOSITION_BROWSER)

- A composition is a flat list of nodes (`compose: 3`, `web/shared/compose/composeDocument.ts`); every node
  is a **View** or a **Query** and nothing else. **UI vocabulary (owner ruling, Amendment 4):** no user-visible
  string of this app says SQLQuery / SQLView / ViewDefinition — not the composer, the gallery names and
  descriptions (`lib/samples.ts`: "OMOP Person (Query)", "Screening evidence: five Views and a Query"), the
  0-rows hint or a refusal reason. Those words remain only where they are DATA or the
  spec's own names: exported files (`composeNodeBundle`), canonical/profile URLs, identifiers, the planner's
  error TYPE in the results notice (`SQLQueryCycleError`), and developer docs/comments. Checked by grep on
  2026-12-02; `journey-compose` pins the composer chrome. There is no primary: the ACTIVE TAB is the node that runs, by
  itself — a tab change and an edit both go through the app's 800 ms debounce (`App.tsx`); Cmd/Ctrl+Enter
  is the explicit re-run (it lands on the output table, where an error's notice block is). Runs are never cancelled: the worker serves
  them in order, `running` stays true from the first SCHEDULED run to the last completed one (the
  "recalculating…" badge).
- **Every document opens on the canvas** (Amendment 5, R12): `loadSample`/`doRun` lift a single
  ViewDefinition (or a persisted `compose: 1` document) through `migrateComposeDocument`; a lifted
  sample's one node is labelled `view` (or the ViewDefinition's `name` when it is a sql-name). There is
  NO other editor mode: the worker's manifest path (`flatten_view`, the Library branch,
  `setupUrl`) is deleted, and text that is not a composition (a pasted Library included) is refused
  `vd_not_a_document` before anything runs. The last node is the one a document opens on.
- **The three OMOP Query samples are compositions too**: `public/samples/<slug>/compose.json`, written
  by `scripts/build_omop_compose_samples.py` (`--check` exits 1 on drift) from the wheel SOURCE
  `fhir4ds/viewdef/resources/omop` — N View nodes (the OMOP ViewDefinitions, incl. the View over the
  loaded ConceptMap) + the sample's own SQL as ONE Query, `omop.<name>` rewritten to the label. The
  script RAISES if the manifest gains a union, a projection or a join (no node design exists). Never
  hand-edit those files. `fhir4ds/sqlquery/tests/test_omop_compose_samples.py` pins columns + row
  multisets against the old manifest path on desktop DuckDB (8 / 464 / 524 rows). No package change.
- **The run status is ONE line in the results footer** (`compose-status`, `role=status`, inside
  `#vr-panel-table`, grammar in `web/shared/compose/composeStatus.ts`): `View patients · 66 rows · ran
  0.8 s` ("1 row"), `<Kind> <label> could not run`, and after a failure with rows on
  screen `<Kind> <label> could not run. The table shows N rows from the last successful run of View patients.` It
  shares ONE footer row with the pager (owner batch 6, 2026-12-05: `web/compose-ui/src/ResultsFooter.tsx`
  — `« first ‹ prev 1–10 of 66 next › last » page 1 of 7` on the left, the statistics right-aligned on the
  same line, as the CQL Cleanroom's own tables state a result's size), and the row count is stated only
  there (no `.compose-row-count` line above the table). It
  carries `data-run-seq` / `data-status` / `data-target` / `data-kind` / `data-running` — the journeys'
  only run signal. **While a run is pending whose result is not on screen the line is EMPTY** (owner
  batch 4, 2026-12-04: a switch between nodes showed the previous node's line until the new one finished,
  and the composer's loading state carried text and a dashed box the rest of the app does not have). The
  results area is the app's own spinner, no sentence, no box; the run's name is that spinner's
  accessible name (`runningLine`), and `data-pending` / `data-pending-node` say which run is coming. A
  RE-run of the node on screen keeps its settled line and rows (`pendingOf` answers null for it). Nothing mechanical is on the editor surface (`compose-output-target`,
  `compose-stale-rows`, `compose-hint`, the run bar are gone); a failed run adds "Press Ctrl+Enter to
  run again". **No Diagnostics tab and no composition header (Amendment 5, R9/R11):** every error and
  warning of the last run is the notice block ABOVE the table (`compose-notice`, `role=alert` with an
  error, `role=status` with warnings only; one row per diagnostic: severity · code — message; the
  heading names the node). A clean run shows no block, and the words "No diagnostics" appear nowhere.
  The three steps and the counters are three COLLAPSED steps in the SQL tab (`HowItRan.tsx`, "How this
  ran"; a failed Generate names the planner's error type there). Tabs are bordered tabs joined to the
  panel (R10); SQL | JSON mounts exactly ONE editor per Query tab (R13). The Cleanroom has the
  same canvas since Amendment 6 (R17).
- The worker builds the ACTIVE node's artifacts (`composeNodeLibrary` / `composeNodeDependencies`,
  `tables` for every View in the map) and hands the reducer `{kind:"view", index:0}` of a View's
  run-only Library or the SQLQuery target of a Query's. `composeSteps.ts` is unchanged except
  `document_labels`: a Query-target run plans ONE node's reachable set, so a label is retired only when
  NO node of the document plans it (a sibling node's view is not retired). A View run never DROPs retired
  labels; a run that stops at a failed CREATE drops the failing label AND every later planned label this
  composition holds with a definition that differs from the current plan — BEFORE the planner is asked
  to wrap the failure (RV-A3-01/08); each drop is a `compose_stale_view_removed` warning; only this
  composition's records are ever dropped (unit S-22/S-23/S-24, journey 45).
- Tabs: `compose-tab-<label>`, badge text `View`/`Query`, `aria-label="<Kind> <label>"`. ONE `compose-add`
  ("Add a View or a Query") opens `compose-add-menu` through a PORTAL to the app's portal host
  (`lib/portalHost.ts`: `document.body`, or the web component's shadow root container) with
  `position: fixed; z-index: 110` — nothing clips it; it follows its anchor on scroll/resize and closes
  when the anchor leaves the viewport, on Escape/Tab/outside press/a second click on + (journeys 33b,
  36). A Query's bar: label input (sql-name; an invalid or taken label stays in the input with
  `compose-label-problem` and is NOT committed), `compose-depends` multi-select listbox (portal; search
  above 6 other nodes; a `dependsOn` label that names no node any more is listed as `Gone`, ticked, so
  it can be unticked), the selected dependencies as badges (R22, below), SQL | JSON
  (`compose-mode-sql/json`; a Query's JSON view is its Library, R19 below). `compose-export` "Export <label>" downloads `composeNodeBundle(active, doc)` as
  `composeBundleFileName`. Monaco models are per label and disposed with the editor (a sample load
  remounts it), so no node ever shows a stale model.
- **Amendment 6 (owner feedback 2026-12-03), journeys 53–58):** (R14) the code | output boundary is
  `compose-splitter` (`role=separator`, horizontal; drag, or ArrowUp/ArrowDown = 3 % per press;
  `App.tsx` `codePct`, passed to the composer as `editorFlex`; not persisted). Its limits are
  MEASURED at each drag/press, not fixed (`codeLimitValues`): the floor keeps the composer's
  chrome (tab rows + node bar; taller when the tabs wrap) plus ~90 px of editor, within 15–50 %;
  the ceiling leaves the output 180 px (tab strip, status line, three rows), within 50–85 %.
  `aria-valuemin`/`aria-valuemax`/`aria-valuenow` carry them — tests read them, never 15/85.
  Before that, a drag to the top with ten tabs cut the node bar off and a drag to the bottom left
  zero table rows (journey 58; review 2026-12-03).
  (R15) `compose-tabs` WRAPS (`flex-wrap`, `overflow: visible`) — every tab carries the joining line
  under itself and the active tab covers its own, on any row; the `+` menu is still placed from its
  anchor's box. The `compose-depends` picker lists at most 5 nodes (the owner's cap,
  2026-12-03 — it supersedes R18's 8; ONE constant, `PICKER_CAP`) and then `compose-depends-more`
  ("+N more", `role=option`; Enter/click expands; reset when the picker closes or the search
  changes) via `web/shared/compose/pickerWindow.ts` (one copy, both apps). (R16) the Query's JSON
  editor sits in `.compose-json-pane`, which MUST be a full-size box (`position: absolute; inset: 0`)
  — Monaco lays itself out absolutely, and a wrapper with no height gave a 5 px editor ("when i
  toggle from sql to json, i don't see anything"; journey 52 only counted editors). An INVALID
  JSON draft survives SQL | JSON with `compose-json-error`; a valid one is the document's already
  and is dropped with the view.
- **Owner feedback 2026-12-03 (later), journeys 55 (reworded), 59–63), simplified by R25 and
  neutralised by the owner's 2026-12-04 review:** a
  Query's selected dependencies are CHIPS on its bar (`compose-dep-badges`, `role=group`,
  accessible name "Depends on: View patients, Query adults"; one `compose-dep-badge` per label of
  the node's `dependsOn` — the ONE source of truth, the same array the picker and the JSON write).
  A chip shows the node's **label only** and its chrome is NEUTRAL: every chip has the same 1px
  border and background — no kind word, no kind-coloured fill, no kind-coloured edge (not even for a
  `missing` label; the label itself says it is gone). The kind is the chip's `aria-label` and `title`
  (`View patients`). Each chip has
  `compose-dep-badge-remove` (`aria-label="Remove dependency <Kind> <label>"`); after a removal
  focus goes to the next chip's control, else the previous one, else the picker trigger
  (`badgeFocusTarget`, shared). Chips wrap (`flex-wrap`); the trigger reads just "Depends on". (R19) a Query's JSON view IS its Library:
  `nodeTabJson(node, doc)` → `queryLibraryJson` (`web/shared/compose/queryLibrary.ts`, pure) —
  the `sql-query` entry Library `composeQueryLibrary(node, doc, "entry")` writes: SQL base64 in
  `content[0].data`, one `depends-on` per dependency. An edit goes through `decodeQueryLibrary`:
  strict base64 → UTF-8, every depends-on label must name a node of THIS composition (never the
  node itself), `resource` must be that node's canonical or absent, the profile must be the
  SQLQuery one, `status` required; the Library `name` is a NEW label only when it is a sql-name
  other than the one the builder writes for the node (a rename carries dependents' `dependsOn`).
  `id`, `url`, `title`, `description` and the `status` VALUE are not kept — the hint under the
  editor says so (`compose-json-hint`). A refused edit is a DRAFT with `compose-json-error`
  ("Not a Library this composer can read: …" / "Not valid JSON yet: …"); it leaves only through a
  valid edit or `compose-json-discard`. The picker and the badges write `dependsOn` under the
  JSON view without dropping an invalid draft (the JSON editor re-mounts on a write). "+" offers
  `compose-add-query-from-library` (a new Query opened on its JSON view — a Library pasted there
  becomes the Query; `queryNodeFromLibrary` is the shared builder for an import path). The three
  menu items are the package's `ComposeAddItems` (one list, both apps — R26's short labels: *View…*,
  *Query…*, *Add Query from Library…*). Cross-language
  proof: `web/shared/compose/__fixtures__/compose-fixture-library.json` (vitest
  `tests/unit/composeQueryLibrary.test.ts` writes/reads it; pytest
  `fhir4ds/sqlquery/tests/test_compose_fixture_library.py` hands the same texts to `parse_library`
  and `plan_sqlquery`). The Cleanroom's composer is the same shared pane (R21/R24).
- All planner semantics are Python's (`fhir4ds.sqlquery`); the shared TS lives in `web/shared/compose/`.
  This app's worker only binds ONE table (`__vd_src`), the Pyodide handle and the engine. Unit tests for
  the shared modules: `tests/unit/compose*.test.ts`.
- A wheel without the planner disables the composer with the reason (boot probe, `capabilities.compose`);
  the composition is shown read-only and never shows an empty table. The guard in `App.tsx` `doRun`
  refuses unless `compose.ok` is AFFIRMATIVELY true (the initial sample auto-run fires before boot; the
  "run once when ready" effect re-fires it).
- Journeys: `tests/e2e/journey-compose.spec.ts` (VR-1…VR-63 + 33b + 47b; no journey presses a Run
  button — `nextRun(page, trigger)` waits on `data-run-seq`). They run on the COMMITTED wheel in
  `public/` (0.0.29 carries the planner); no local-wheel swap is needed. Before a release commit the
  committed wheel may lack the planner, and they are then red on a clean checkout by construction.
- The compose sample is a gallery entry like any other: `journey-gallery.spec.ts`
  (`SAMPLE_ROWS`, option count) and `journey-suites.spec.ts` (option count, optgroup list
  `General | US Core | OMOP | Views and Queries`) pin the whole gallery, so adding or removing a sample
  means updating those counts in the same change — otherwise three unrelated journeys go red on a
  clean checkout (seen at the 0.0.28 release).
- Running tools from a git worktree whose `node_modules` is a symlink: vite/vitest default loaders write
  `.vite-temp` THROUGH the symlink. Use a temporary config with a private `cacheDir`, vitest with
  `--configLoader native`, vite with `--configLoader runner` (the native loader cannot import
  `vite.config.ts`: it imports the `Plugin` type without `type`); delete the temp configs before committing.
- **R30/R31 (0.0.28): the pane keeps its output here, and the left pane says what is loaded.** A
  View or Query run whose rows are the pane's own output (`ComposePane` defaults `showOutput` true;
  the CQL Cleanroom passes `false` and renders the SAME notice, table and status line in its
  console). The Browse tab gains a **Resources** index above the tree (`resource-index`, one
  `resource-index-<Type>` chip per type with its count, `aria-label="Condition, 24 resources"`);
  picking one opens that group and scrolls to it. It lists the same types the tree groups, so the
  index and the tree cannot disagree, and it replaces the summary sentence removed in Amendment 5
  (never revive that). `journey-s5` pins it.
- **A node's result PAGES (owner batch 5, 2026-12-05).** `ResultsTable` shows one page of the rows the run
  returned — `RESULT_PAGE_SIZE` = 10, the same constant the CQL Cleanroom's tables use — with the shared
  `PagingBar` under it (`output-table-pager`: first/prev/`1–10 of 1,461`/next/last, `page 1 of 147`,
  Home/End/arrows while it has focus; every control disabled when there is one page). This app's journeys
  read a result's SIZE through `tests/e2e/resultRows.ts::expectResultRows(table, total)` (page rows AND the
  pager's total) and, where a claim is about every row, `allResultCells(table)` walks the pages.
- **The pane's editors are keyed by node LABEL, published by node INDEX** (`ComposeEditor.tsx`:
  `byLabel` + `editors.current`). An index-only map handed out a REMOVED node's disposed editor after a
  node was deleted, so a write through `__vrComposeEditors` went nowhere (silently) — found by the
  Cleanroom's journeys once it adopted the pane (T4c). Mounts write both keys (`expose`), every render
  re-derives the index keys and drops the ones whose node is gone. `window.__vrComposeEditors` stays the
  same LIVE object, so a mount is visible before the next render (the journeys' `editorReady`).
- The pane's horizontal boundary carries `compose-splitter splitter-horizontal` and NOT the bare
  `splitter` class: an app's own `.splitter` rule is its DIVIDER (the Cleanroom's is vertical with a
  480 px min-height, which sized this boundary into a column). This app's `.splitter` declarations are
  identical to the package's, so nothing changes here.
- The committed snapshot (`web/website/static/viewing-room-app`) is rebuilt ONLY with
  `scripts/deploy_viewing_room_app.sh`, and the chunk that spawns the worker is NOT a fixed
  filename (`main-*.js` in 0.0.27, `App-*.js` since the composer): Vite hashes every chunk, so
  the script's verification greps ALL of `assets/*.js` for the worker reference. A verifier that
  asks only `main`/`index` exits with an empty reference and would pass a snapshot whose worker
  is missing (the 0.0.27 class). After any rebuild run
  `python3 web/website/scripts/check_snapshot_wheels.py` and boot the COMMITTED snapshot with
  `/tmp`-style probes — never a `dist/` build.
- **The OMOP Query samples' concept map is TRANSLATED for the sample's own data** (owner, 2026-12-05;
  the map is a RESOURCE since 2026-12-07). The 27 MB Athena Parquet file, its pin, its relay and the
  `dataset_conceptmap` View are gone: `scripts/build_omop_compose_samples.py` writes ONE Query,
  `athena_concept_map`, whose SQL is
  `web/cql-cleanroom/scripts/build_omop_example.py::conceptmap_query_sql` (imported by path, not copied —
  `fhir4ds/sqlquery/tests/test_omop_cleanroom_example.py` pins the two bodies equal). It reads the
  **`ConceptMap` resource** the worker stages beside the data — `ConceptMap/athena-crosswalk`, one `group`
  per source system, `element[].target[].code` the concept id — through a `concept_map` View over
  `__vd_src`. The `compose_sqlquery` run collects the sample's codes
  (`conceptMap.ts::collectConceptCodes`), posts one `ConceptMap/$translate` batch per 500, and appends the
  resource to the staged rows before any SQL reads it (`ensureConceptMap`, wired through
  `StepInput.translations`; `stage()` stages `[...resources, map]`). The sample carries the server's
  release, operation and vocabulary map as a top-level `source` declaration
  (`validateComposeDocument` checks it; the browser never calls the descriptor), and the map data is never
  committed, shipped or put under `public/`. `--check` (exit 1 on drift OR a new server release;
  `--offline` compares with the pin alone; exit 3 when the server cannot be reached).
  - **The map is DATA**: one row of `resources` (Cleanroom) / one staged resource (`__vd_src`, here) with a
    NULL patient, so a View selects it like any other resource. There is no session table for it, no second
    copy, and no reuse bookkeeping to fold into a held table's signature — the resolved resource travels
    with the staged data, so a held table over the dataset is invalidated by the session epoch like any
    other dataset change.
  - A resolution that fails fails the RUN, named: `compose_concept_translation_failed` names the node and
    the operation, and there is NO fallback to an empty map. The node's name is the RUN's own label, which
    the worker must pass as `target_name` (the Cleanroom always has); the shared step runner's fallback is
    `composeTargetLabel`, i.e. the kind word — a refused run then said `"SQLQuery" cannot run`, which the
    owner's vocabulary ruling forbids on screen. Journey 66 pins `"person_omop" cannot run` and asserts the
    word `SQLQuery` is absent.
  - The count is reported once per resolution, in *How this ran* (`compose-concept-translations`), and only
    on the run that resolved it.
  - The demo server's allow-list covers `localhost:3000` and the dev ports 5177/5190/5191 only (its
    preflight reflects any origin, so a 200 to OPTIONS proves nothing — POST and read the status). There is
    no relay any more: a port that is not allow-listed gets the server's own `Origin … is not allowed`
    refusal, which the app shows.
  - The samples' rows are unchanged (8 / 464 / 524); the concept ids now come from the translation, with the
    seven FHIR-vocabulary anchors covering gender, encounter class and condition category.
  - **What `$translate` answers mean (v0.0.28 QA-13-001).** A `match` the map marks `unmatched` or
    `disjoint` is NOT a concept id: R4 says `result` "can only be true if at least one returned match has
    an equivalence which is not unmatched or disjoint". `mappingOf` skips those matches (so a real
    match later in the same answer still wins) and honours a present `result: false`. The deny-list is
    deliberate — an allow-list would drop `specializes`/`inexact`/`relatedto`, which ARE mappings. The
    pinned server expresses "no correspondence" as `result: false` + no match, or as a 400 per entry;
    `fhir4ds/sqlquery/tests/omop_translate.py` mirrors the same reading for the desktop gate. An unmapped
    code is COUNTED and ABSENT from the resource (never a fabricated target of `0`).
  - **A FAILED per-entry answer is a failure, never "no correspondence" (v0.0.28 QA-17-001).** Only an
    ANSWER becomes a row: a 2xx that states something (`result`, a `match`), or a 4xx the server labels
    `processing` (measured 2026-12-06: the pinned server's shape for a source SYSTEM no vocabulary covers,
    e.g. administrative-gender; a refusal of the REQUEST is labelled `invalid`). A 5xx, a 429, any other
    4xx, an unlabelled refusal, a missing entry and a 2xx with neither `result` nor `match` all THROW
    `ConceptTranslationError` naming the code, status and the server's detail, and NOTHING is cached — the
    defect was that one transient response became a cached all-zero map. No retry on purpose: nothing is
    cached on that path, so the next run asks again. `readEntry` is the one place that decides.
  - **`match.source` is checked when present (v0.0.28 QA-17-002).** A match a server attributes to
    ANOTHER concept map (an uri/string source; `|version` and a trailing slash ignored) is skipped, and the
    field stays optional. The pinned server puts the match's SOURCE CODING under the same part name as a
    `valueCoding`, which names the code asked about — never read as a map.
  - **The request's parameter names are the operation's** (QA-13-003): `url`, `system`, `code`,
    `targetsystem` (lowercase), `conceptMapVersion` (only when `source.concept_map_version` is declared).
    The server accepts any casing of `targetsystem`, but a strict one ignores an unknown name and answers
    in another target system, which the client's own system filter would then read as concept id 0.
  - **The map's VERSION cannot be pinned against the pinned server** (QA-13-002): measured 2026-12-06,
    `conceptMapVersion` answers 400 per entry ("the implicit ConceptMap 'urn:medterm4ds:crosswalk' is
    unversioned"), and so do `url|<version>` and the `conceptMap` parameter. Sending one would zero the
    whole table, so `source.concept_map_version` is the opt-in: when a declaration sets it the version
    rides the wire, and a batch in which EVERY entry was refused fails the run loudly instead of being
    read as "nothing mapped". The server's `release` stays a cache-key + build-time `--check` binding
    until the server can serve a versioned map.

