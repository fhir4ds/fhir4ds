# web/viewing-room — notes

Browser SQL-on-FHIR viewer: Pyodide (fhir4ds wheel) generates SQL text; DuckDB-WASM
executes it verbatim (exact-SQL doctrine). Playwright serves the BUILT dist on :5177
(`npm run build && npm run preview`); vitest runs `tests/unit`.

## SQLQuery composition (2026-12-01, FEATURE_SQLQUERY_COMPOSITION_BROWSER)

- A `compose: 1` sample (`public/samples/compose-cms125`) is several views (ViewDefinitions
  and SQLViews) plus one SQL body. `ComposeEditor.tsx` edits it. ONE Run button
  (`compose-run`), and the ACTIVE TAB is the node that runs (owner, 2026-12-02: "it just
  follows whichever tab is active"; nothing is stored): the SQLQuery's rows or a view's.
  `compose-output-target` ("Ran <node> · N rows" / "<node> could not run") always names the
  node that ACTUALLY ran and carries `data-run-seq` — the run signal journeys wait on. The
  three steps (① Generate ② Create ③ Execute) and the counters (`compose-cache-report`,
  `compose-create-list`) are DETAIL in the Diagnostics tab ("How this ran", always rendered,
  tab-hidden; never a diagnostic — the tab count reads the diagnostics list only). A failed
  run keeps the last good rows. A view run is scoped to its block: `plan_sqlquery_parts([i])`
  only when stale, no DROP, the view's own `sql` executes (`composeSteps.ts`, plan §6.7).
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
- Journeys: `tests/e2e/journey-compose.spec.ts` (VR-1…VR-17). Until the v0.0.28 release
  commit they are red on a clean checkout by construction (the committed wheel is 0.0.27);
  run them on a working-tree wheel that is never committed (see the feature handoff).
