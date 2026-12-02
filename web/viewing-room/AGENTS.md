# web/viewing-room — notes

Browser SQL-on-FHIR viewer: Pyodide (fhir4ds wheel) generates SQL text; DuckDB-WASM
executes it verbatim (exact-SQL doctrine). Playwright serves the BUILT dist on :5177
(`npm run build && npm run preview`); vitest runs `tests/unit`.

## SQLQuery composition (2026-12-01, FEATURE_SQLQUERY_COMPOSITION_BROWSER)

- A `compose: 1` sample (`public/samples/compose-cms125`) is several views (ViewDefinitions
  and SQLViews) plus one SQL body. `ComposeEditor.tsx` edits it; above the tabs the THREE
  STEPS are each observable: ① Generate (Pyodide, text only), ② Create (DuckDB-WASM applies
  the statements; the views it holds with columns), ③ Execute. `compose-cache-report` is
  one line of counters (First run / Re-run, reused, regenerated, planner calls, CREATE
  statements, dropped) and carries `data-run-seq` so a reader can tell runs apart.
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
- Journeys: `tests/e2e/journey-compose.spec.ts` (VR-1…VR-17). They run on the COMMITTED
  wheel in `public/` (0.0.28 carries the planner); no local-wheel swap is needed.
- The compose sample is a gallery entry like any other: `journey-gallery.spec.ts`
  (`SAMPLE_ROWS`, option count) and `journey-suites.spec.ts` (option count, optgroup list)
  pin the whole gallery, so adding or removing a sample means updating those counts in the
  same change — otherwise three unrelated journeys go red on a clean checkout (seen at the
  0.0.28 release).
