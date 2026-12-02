# web/viewing-room — notes

Browser SQL-on-FHIR viewer: Pyodide (fhir4ds wheel) generates SQL text; DuckDB-WASM
executes it verbatim (exact-SQL doctrine). Playwright serves the BUILT dist on :5177
(`npm run build && npm run preview`); vitest runs `tests/unit`.

## SQLQuery composition (2026-12-01, FEATURE_SQLQUERY_COMPOSITION_BROWSER)

- A `compose: 1` sample (`public/samples/compose-cms125`) is several views (ViewDefinitions
  and SQLViews) plus one SQL body. `ComposeEditor.tsx` edits it. NO Run button
  (Amendment 3, owner 2026-12-02: "automatically calc based upon the selected tab"): the
  ACTIVE TAB is the node that runs, by itself — a tab change and an edit both go through the
  app's 800 ms debounce (`App.tsx`; rapid tab clicks collapse to the last one). Runs are
  never cancelled: the worker serves them in order, `running` stays true from the first
  SCHEDULED run to the last completed one (the "recalculating…" badge), and
  `compose-output-target` ("Ran <node> · N rows" / "<node> could not run", `data-run-seq`,
  `data-running`) always names the node that ACTUALLY ran — the journeys' only run signal.
  Cmd/Ctrl+Enter is the explicit re-run; only THAT (or a sample load) moves the output tab
  (rows on success, Diagnostics on failure) — an automatic run never pulls the user off the
  tab they are reading; its failure is the line, `compose-generate-error` and the
  Diagnostics count. The three steps (① Generate ② Create ③ Execute) and the counters
  (`compose-cache-report`, `compose-create-list`) are DETAIL in the Diagnostics tab ("How
  this ran", always rendered, tab-hidden; never a diagnostic — the tab count reads the
  diagnostics list only). A failed run keeps the last good rows, and the table then carries
  `compose-stale-rows` ("Rows from the previous successful run: Ran <node> · N rows",
  REV-104). A view run is scoped to its block: `plan_sqlquery_parts([i])` only when stale,
  no DROP, the view's own `sql` executes (`composeSteps.ts`, plan §6.7).
- Tabs say their KIND in text and in the accessible name — `SQLQuery`, `VD <label>`,
  `SQLView <label>` (`aria-label`; colour is a redundant cue) — and "How this ran" names the
  kind (`ViewDefinition patients` / `SQLView adults`; the kind comes from the document AS
  RUN, recorded beside the run — the envelope is not extended). ONE `compose-add` button
  opens a `role="menu"` (`compose-add-view` "ViewDefinition…", `compose-add-sqlview"
  "SQLView…"; Enter/Space, ↑/↓, Enter, Esc; focus returns to the button); choosing adds the
  view, opens its tab and it runs. An SQLView tab has a "Built on" checklist
  (`compose-depends-on-<label>`, `data-kind`) — the SAME `dependsOn` its JSON shows; a new
  SQLView starts built on NOTHING (`newComposeSqlView`, SQL `SELECT 1 AS one`). The SQL tab's
  hint says views are tables named by their label (`FROM "adults"`).
- **A failed re-create leaves nothing stale (VR-35).** DuckDB keeps the PREVIOUS definition
  of a view whose `CREATE OR REPLACE` failed, and a view run is scoped to ONE block, so a
  sibling's SQL could read that label without the planner re-checking it. `composeSteps.ts`
  therefore DROPS the label (this composition's record only) after a failed CREATE and adds
  a `compose_stale_view_removed` warning (S-22/S-23 in `composeSteps.test.ts`).
- All planner semantics are Python's (`fhir4ds.sqlquery`); the shared TS lives in
  `web/shared/compose/` (document model + builders, cache keys/store, step reducer, Pyodide
  snippets). This app's worker only binds ONE table (`__vd_src`), the Pyodide handle and the
  engine. Unit tests for the shared modules: `tests/unit/compose*.test.ts`.
- A wheel without the planner disables the composer with the reason (boot probe,
  `capabilities.compose`); the composition is shown read-only and never shows an empty table.
  The guard in `App.tsx` `doRun` refuses unless `compose.ok` is AFFIRMATIVELY true: the
  initial sample auto-run fires milliseconds after mount while boot takes tens of seconds,
  so an "unknown = allowed" guard let a planner-less wheel mount a failed-run envelope and
  an empty output-table (journey 14 was red until 2026-12-01). The "run once when ready"
  effect re-fires the run after boot.
- Journeys: `tests/e2e/journey-compose.spec.ts` (VR-1…VR-36; no journey presses a
  Run button — `nextRun(page, trigger)` waits on `data-run-seq`). Until the v0.0.28 release
  commit they are red on a clean checkout by construction (the committed wheel is 0.0.27);
  run them on a working-tree wheel that is never committed (see the feature handoff).
