# web.cql-clinic — architecture
> **DRAFT: awaiting Joel's review.** Not yet a source of truth.
Part of: [fhir4ds](../../../AGENTS.md).

## Purpose

`web/cql-clinic` is a browser-based CQL teaching sandbox: twelve interactive
lessons where a learner writes CQL in a Monaco editor, the CQL is translated to
population SQL by the pure-Python fhir4ds translator running under Pyodide in a
Web Worker, and the SQL is executed on an in-browser DuckDB-WASM connection
loaded with FHIR fixtures and the fhirpath/cql WASM extensions. Results are
graded against per-lesson expected values and per-lesson progress persists in
localStorage. The app ships both as a standalone Vite SPA and as a
`<cql-clinic>` shadow-DOM web component embeddable elsewhere (the stable
`cql-clinic.js` bundle).

## Module map

### `web/cql-clinic/` (package root)

| file | responsibility | key symbols |
|---|---|---|
| `web/cql-clinic/vite.config.ts` | Vite build config: wheel discovery, `__FHIR4DS_WHEEL_NAME__` define, COOP/COEP dev headers, extension/wheel middleware and post-build copy, stable web-component filenames | `discoverWheelName`, `WHEEL_NAME`, `ISOLATION_HEADERS`, `duckdbExtensionMiddleware`, `copyExtensionsToAssets`, `devWcAlias` |
| `web/cql-clinic/playwright.config.ts` | Playwright e2e config: port 5177 (movable via `PLAYWRIGHT_PORT`), fresh build+preview per run, single worker, no retries | `PORT`, default config export |

These two files control how the app is built, served and tested. `vite.config.ts`
resolves the fhir4ds wheel found in `web/cql-clinic/public`, injects its name at
compile time for the Pyodide worker, serves the DuckDB extension WASMs and the
wheel with cross-origin-isolation headers, and gives the web-component bundle
stable unhashed names so an external script tag never breaks.
`playwright.config.ts` always rebuilds and previews fresh (`reuseExistingServer`
is false) so e2e tests judge the current tree.

### `web/cql-clinic/src` (entry and shell)

| file | responsibility | key symbols |
|---|---|---|
| `web/cql-clinic/src/main.tsx` | SPA entry: installs the Monaco ResizeObserver-loop error filter before any Monaco import, then mounts `App` in StrictMode into `#root` | `suppressResizeLoop` |
| `web/cql-clinic/src/web-component.tsx` | Registers `<cql-clinic>`: shadow-DOM wrapper mounting `App` with scoped CSS, Monaco style porting, asset-base handling, `height` attribute | `CqlClinicElement`, `APP_BASE`, `scopeStyles`, `suppressResizeLoop` |
| `web/cql-clinic/src/App.tsx` | Root component: holds `activeLessonId` and the persisted progress map; switches between lesson list and lesson page | `App` |

`main.tsx` deliberately registers the window-error filter before importing
Monaco or `App`, because early ResizeObserver-loop errors must already be
suppressed. `web-component.tsx` is the embedding path: it derives the asset base
from its bundle URL, scopes app CSS selectors to `:host`, and ports Monaco's
runtime-injected styles into the shadow root. `App.tsx` is the single owner of
the two pieces of app state (open lesson, progress) and autosaves progress on
every change; switching lessons remounts `LessonPage` wholesale via its `key`.

### `web/cql-clinic/src/components`

| file | responsibility | key symbols |
|---|---|---|
| `web/cql-clinic/src/components/LessonList.tsx` | Home screen: header, completion counter, lesson card grid | `LessonList`, `DIFFICULTY_CLASS` |
| `web/cql-clinic/src/components/LessonPage.tsx` | Lesson screen: mounts the Pyodide and DuckDB engines, hosts editor/results, auto-runs on idle debounce, grades, persists progress | `LessonPage`, `AUTO_RUN_DEBOUNCE_MS` |
| `web/cql-clinic/src/components/CQLEditor.tsx` | Monaco CQL editor with read-only inline diff against the solution and two-click "load solution" | `CQLEditor`, `beforeMount`, `editorOptions` |
| `web/cql-clinic/src/components/InstructionsPanel.tsx` | Instructions sidebar: objectives, auto-triggered hints, reset button | `InstructionsPanel`, `activeHints` |
| `web/cql-clinic/src/components/ResultsPanel.tsx` | Results UI and grading logic: checks/sql/patient tabs, per-define checks, drill-down to retrieved resource types | `ResultsPanel`, `gradeResults`, `GradeReport`, `retrieveTypesForDefine`, `normalize` |
| `web/cql-clinic/src/components/PatientDataViewer.tsx` | Patient fixture inspector: dropdown, filter, collapsible JSON tree grouped by resourceType, external selection support | `PatientDataViewer`, `JsonTree` |

The components form the lesson pipeline: `LessonList` picks a lesson;
`LessonPage` orchestrates it, wiring `usePyodide` (translate) and `useDuckDB`
(execute) together under a run-token guard so stale async runs never overwrite
fresh state; `CQLEditor` and `InstructionsPanel` are the input side (the editor
keeps both plain and diff layers permanently mounted and re-layouts the visible
one via `requestAnimationFrame`); `ResultsPanel` grades actual output against
`lesson.expected` (columns matched by name) and hosts `PatientDataViewer`, which
reads the `resources` table through an injected `executeQuery` callback.

### `web/cql-clinic/src/hooks`

| file | responsibility | key symbols |
|---|---|---|
| `web/cql-clinic/src/hooks/useDuckDB.ts` | DuckDB-WASM connection hook: creates `resources` table + `resolve()` macro, exposes `loadFixtures` to install a lesson's FHIR bundle and re-seed the ValueSet cache | `useDuckDB`, `loadFixtures`, `executeQuery`, `QueryResult`, `FHIRResource` |
| `web/cql-clinic/src/hooks/usePyodide.ts` | Pyodide worker hook: spawns the worker, init on mount, promise-based `translate(cql, audit)` | `usePyodide`, `TranslateResult`, `PyodideWorkerMessage`, `PyodideWorkerResponse` |

`LessonPage` mounts both hooks. `useDuckDB` leaves `resources` empty at startup
(unlike the wasm-demo variant) so each lesson installs its own fixtures;
`usePyodide` multiplexes init (magic id 0) and translate (ids from 1) over one
worker channel, with requests that never time out.

### `web/cql-clinic/src/workers`

| file | responsibility | key symbols |
|---|---|---|
| `web/cql-clinic/src/workers/pyodide.worker.ts` | Pyodide worker: loads Pyodide from CDN, installs the fhir4ds wheel, translates CQL to population SQL, post-processes the SQL | `initPyodide`, `translateCQL`, `postprocessSQL`, `removeListExtractFhirpathWrappers`, `WorkerMessage`, `PYODIDE_CDN` |

The worker is the browser's translation engine. It loads Pyodide 0.27.7 and
micropip/duckdb/orjson/pyarrow, installs the wheel with `deps=False` (so native
deps are never resolved by micropip), smoke-tests the import, then runs
`parse_cql` + `CQLToSQLTranslator` per translate message and strips legacy
`list_extract(fhirpath_text(...), N)` wrappers so the SQL works with both the
C++ fhirpath UDF and the macro fallback.

### `web/cql-clinic/src/lib`

| file | responsibility | key symbols |
|---|---|---|
| `web/cql-clinic/src/lib/duckdb-wasm.ts` | DuckDB-WASM bootstrap: in-memory AsyncDuckDB over a classic worker, CQL session settings, fhirpath/cql extension loading, stale IndexedDB cleanup | `createDuckDBConnection`, `clearStaleDuckDBStorage`, `DuckDBConnectionBundle`, `loadFHIR4DSExtensions` |
| `web/cql-clinic/src/lib/cql-macros.ts` | ~100 `CREATE MACRO` statements mirroring the desktop macro packages, plus the FHIR `resolve()` macro and registration entry point | `CQL_MACRO_SQL`, `RESOLVE_MACRO_SQL`, `registerCQLMacros` |
| `web/cql-clinic/src/lib/asset-base.ts` | Resolves the runtime asset base URL for SPA and web-component modes | `getAssetBase` |
| `web/cql-clinic/src/lib/monaco-setup.ts` | Rewires Monaco to a locally bundled copy (no CDN) and sets `MonacoEnvironment.getWorker` | default re-export, `MonacoEnvironment` |
| `web/cql-clinic/src/lib/monaco-cql-language.ts` | CQL 1.5.4 language support: Monarch tokenizer, light/dark themes, completion and hover providers | `registerCQLLanguage`, `CQL_MONARCH_LANGUAGE`, `CQL_THEME`, `CQL_DARK_THEME`, `createCQLCompletionProvider`, `createCQLHoverProvider` |
| `web/cql-clinic/src/lib/monaco-shadow-fix.ts` | Shadow-DOM workarounds: hide Monaco's input textarea, port Monaco styles into the shadow root | `fixMonacoInputArea`, `startMonacoStylePorting`, `INPUT_AREA_SELECTOR` |
| `web/cql-clinic/src/lib/progress.ts` | localStorage-backed per-lesson progress (`cql-clinic-progress` key) | `LessonProgress`, `ProgressMap`, `loadProgress`, `saveProgress`, `getLessonProgress`, `updateLessonProgress`, `resetLessonProgress` |

The lib layer supplies the platform the app runs on. `duckdb-wasm.ts` demands a
cross-origin-isolated page and serves extensions from the asset base produced by
`asset-base.ts`; `cql-macros.ts` is the SQL surface the translator's output
relies on (macro order matters; `resolve` must be registered after the
`resources` table exists). The Monaco trio makes the editor work inside a
shadow root: setup pins the bundle locally, the language module registers the
`cql` language, and the shadow-fix module hides the input area and ports styles.

### `web/cql-clinic/src/lessons`

| file | responsibility | key symbols |
|---|---|---|
| `web/cql-clinic/src/lessons/types.ts` | Lesson model types | `Lesson`, `LessonHint`, `LessonExpected` |
| `web/cql-clinic/src/lessons/index.ts` | Central registry: ordered `LESSONS` array of the twelve lesson modules, lookup by id, type re-exports | `LESSONS`, `getLesson` |

Each subdirectory under `web/cql-clinic/src/lessons/` is one lesson bundle
(`data-types`, `comparisons`, `fhir-queries`, `strings-conversions`,
`null-safety`, `quantities`, `temporal-logic`, `terminology`, `query-syntax`,
`measure-building`, `cervical-screening`, `references`) holding `lesson.json`,
`fixtures.json`, `template.cql`, `solution.cql`, and the generated
`generated.sql` / `expected.json`. `index.ts` fixes the curriculum order shown to
learners; `types.ts` defines the `Lesson` shape, where `LessonExpected.rows` are
keyed by patient id and must align positionally with `columns`.

### `web/cql-clinic/scripts`

| file | responsibility | key symbols |
|---|---|---|
| `web/cql-clinic/scripts/verify_lessons.py` | Non-browser verification gate: translates each lesson's `solution.cql`, executes it over fixtures on the same code path as the browser, regenerates `expected.json` | `verify_lesson`, `translate`, `setup_connection`, `normalize`, `remove_list_extract`, `extract_patient_ref`, `main` |

This script is the browser worker's offline twin: it ports
`removeListExtractFhirpathWrappers` verbatim from
`web/cql-clinic/src/workers/pyodide.worker.ts`, and the two must be changed in
step or fixtures drift from browser output.

## How it fits together

1. The app boots via `web/cql-clinic/src/main.tsx` (SPA) or
   `web/cql-clinic/src/web-component.tsx` (`<cql-clinic>`); both install the
   ResizeObserver error filter and mount `web/cql-clinic/src/App.tsx`, with the
   side-effect import of `web/cql-clinic/src/lib/monaco-setup.ts` pinning Monaco
   to the local bundle before any editor mounts.
2. `App` renders `web/cql-clinic/src/components/LessonList.tsx`, which reads the
   ordered `LESSONS` array from `web/cql-clinic/src/lessons/index.ts` and the
   persisted progress map from `web/cql-clinic/src/lib/progress.ts`.
3. Opening a lesson mounts `web/cql-clinic/src/components/LessonPage.tsx`, which
   starts both engines: `web/cql-clinic/src/hooks/useDuckDB.ts` (which clears
   stale storage via `web/cql-clinic/src/lib/duckdb-wasm.ts`, creates the
   `resources` table, registers macros from `web/cql-clinic/src/lib/cql-macros.ts`,
   and loads lesson fixtures with `loadFixtures`) and
   `web/cql-clinic/src/hooks/usePyodide.ts` (which spawns
   `web/cql-clinic/src/workers/pyodide.worker.ts`; the worker installs the
   fhir4ds wheel whose name `web/cql-clinic/vite.config.ts` injected at build
   time).
4. The learner edits CQL in `web/cql-clinic/src/components/CQLEditor.tsx`
   (Monaco registered by `web/cql-clinic/src/lib/monaco-cql-language.ts`,
   shadow-fixed by `web/cql-clinic/src/lib/monaco-shadow-fix.ts`). After a
   1200 ms idle debounce `LessonPage` runs it: CQL goes to the worker
   (`translateCQL` + `removeListExtractFhirpathWrappers`), the returned SQL is
   executed by `useDuckDB.executeQuery`, with a missing-ValueSet diff driving
   the warning banner.
5. `web/cql-clinic/src/components/ResultsPanel.tsx` grades the actual rows
   against the lesson's `expected` (columns matched by name), renders the
   checks/sql/patient tabs, and supports drill-down into the resource types a
   failed define reads via `web/cql-clinic/src/components/PatientDataViewer.tsx`.
6. Progress (lastCql, completed) is debounced back through `App` into
   `web/cql-clinic/src/lib/progress.ts`.
7. Offline, `web/cql-clinic/scripts/verify_lessons.py` regenerates each lesson's
   `expected.json` on the same translation path, and
   `web/cql-clinic/playwright.config.ts` drives e2e tests against a fresh build.

## Dependencies

**In (repo-internal):**
- `web/shared/valuesetBridge.ts` — ValueSet cache seeding and warning messages
  (`useDuckDB`, `LessonPage`).
- `web/shared/duckdbSession.ts` — `applyCqlSessionSettings` (`duckdb-wasm.ts`).
- The fhir4ds Python package itself: the wheel bundled in
  `web/cql-clinic/public/` (worker) and the translator imported by
  `web/cql-clinic/scripts/verify_lessons.py`.

**In (external):** react, react-dom, @monaco-editor/react, monaco-editor,
@duckdb/duckdb-wasm, vite, @vitejs/plugin-react, @playwright/test, duckdb
(Python), Pyodide 0.27.7 from CDN.

**Out (repo-internal):**
- `web/cql-cleanroom` and `web/wasm-demo` import `registerCQLLanguage`
  (`web/cql-cleanroom/src/components/EditorPane.tsx`) and keep parallel copies
  of `monaco-setup`, `monaco-shadow-fix`, `cql-macros`, `duckdb-wasm`,
  `usePyodide`, `pyodide.worker.ts` and `vite.config.ts` helpers.
- The built cql-clinic.js web-component bundle and the unhashed app.css asset
  it emits are consumed by name externally (Docusaurus script tag).

## Resources

- `web/cql-clinic/public/` — the fhir4ds wheel (`fhir4ds_v2-*.whl`, exactly one
  expected) and `web/cql-clinic/public/extensions/fhirpath.duckdb_extension.wasm`,
  `web/cql-clinic/public/extensions/cql.duckdb_extension.wasm`.
- Per-lesson data under `web/cql-clinic/src/lessons/<id>/` — `lesson.json`,
  `fixtures.json`, `template.cql`, `solution.cql`, generated `generated.sql`
  and `expected.json`.
- Browser storage — localStorage key `cql-clinic-progress`; IndexedDB is cleared
  wholesale at startup; all DuckDB state is in-memory.

## Invariants and traps

- The wheel name is a build-time define (`web/cql-clinic/vite.config.ts:12` via
  `discoverWheelName`); discovery picks the lexically last wheel, so two wheels
  silently select the higher version and zero wheels falls back to a hardcoded
  0.0.30 name that fails only at runtime fetch (`web/cql-clinic/vite.config.ts:16-18`).
- `copyExtensionsToAssets` hardcodes exactly two extension filenames and skips
  missing files silently — a stale extension yields a runtime 404, not a build
  error (`web/cql-clinic/vite.config.ts:91-103`).
- Stable output names — the unhashed cql-clinic.js web-component bundle and the
  app.css asset — are load-bearing for
  external consumers; content hashes would break them
  (`web/cql-clinic/vite.config.ts:141-152`).
- `server.fs.allow` includes the parent dir so dev can import `web/shared/*`;
  do not "tighten" it (`web/cql-clinic/vite.config.ts:162-164`).
- `optimizeDeps.exclude` for @duckdb/duckdb-wasm and `worker.format: "es"` are
  required for WASM workers (`web/cql-clinic/vite.config.ts:169-174`).
- The ResizeObserver error filter must be registered BEFORE the Monaco/React
  imports in `web/cql-clinic/src/main.tsx:13-17`; it suppresses any error whose
  message merely contains "ResizeObserver loop".
- `web/cql-clinic/src/lib/monaco-setup.ts` is side-effectful and must run before
  any @monaco-editor/react Editor mounts (`web/cql-clinic/src/main.tsx:15`,
  `web/cql-clinic/src/web-component.tsx:19`); it imports Monaco's ESM editor
  API from the monaco-editor package directly (plus a `?worker` import) and is
  wired via Vite aliases so no CDN fetch happens.
- `registerCQLLanguage` is not idempotent-guarded
  (`web/cql-clinic/src/lib/monaco-cql-language.ts:408`); each mounting path must
  call it once.
- Monarch rule order matters: the generic identifier rule precedes the
  library/using/include rule, so new rules are easy to break
  (`web/cql-clinic/src/lib/monaco-cql-language.ts:153-167`).
- `CQLEditor` keeps both editor layers permanently mounted; conditional
  rendering would race Monaco model disposal
  (`web/cql-clinic/src/components/CQLEditor.tsx:73-76`).
- `LessonPage`'s run-token guard: every async step in `handleRun` re-checks the
  token; never add async steps without it
  (`web/cql-clinic/src/components/LessonPage.tsx:74-114`).
- The missing-ValueSet diff drives the warning banner — silence is the bug per
  FHIR4-49; never drop it when refactoring `handleRun`
  (`web/cql-clinic/src/components/LessonPage.tsx:89-93`).
- The `resolve()` macro must be created AFTER the `resources` table exists
  (`web/cql-clinic/src/hooks/useDuckDB.ts:70-72`;
  `web/cql-clinic/scripts/verify_lessons.py:93-98`).
- `patient_ref` stores the bare id without the Patient/ prefix so the CQL SQL
  join matches (`web/cql-clinic/src/hooks/useDuckDB.ts:200-203`).
- DECIMAL columns arrive as unscaled BigInt Arrow values rescaled with
  field-metadata scale (typeId 7 hardcoded)
  (`web/cql-clinic/src/hooks/useDuckDB.ts:157-161`).
- Pyodide native deps must NOT be resolved by micropip: the wheel installs with
  `deps=False` after Pyodide-hosted packages are loadPackage'd
  (`web/cql-clinic/src/workers/pyodide.worker.ts:69-85`).
- `removeListExtractFhirpathWrappers` strips ONLY the legacy
  `list_extract(fhirpath_text(...), N)` form; any change must be mirrored
  verbatim in `web/cql-clinic/scripts/verify_lessons.py` or fixtures drift
  (`web/cql-clinic/src/workers/pyodide.worker.ts:142`;
  `web/cql-clinic/src/workers/pyodide.worker.ts:181-185`).
- Macro order in `CQL_MACRO_SQL` matters: clinical macros must precede their
  dependents (`web/cql-clinic/src/lib/cql-macros.ts:194`).
- `intervalEquals`/`quantityCompare` come from the C++ extension, not this
  file's macros; without the extension they fail at use time
  (`web/cql-clinic/src/lib/cql-macros.ts:205`).
- The page must be cross-origin isolated or DuckDB startup throws
  (`web/cql-clinic/src/lib/duckdb-wasm.ts:91-97`).
- `clearStaleDuckDBStorage` deletes EVERY IndexedDB database in the origin, not
  only DuckDB ones (`web/cql-clinic/src/lib/duckdb-wasm.ts:20-26`).
- `castBigIntToDouble` is on, so BIGINT results come back as JS doubles
  (`web/cql-clinic/src/lib/duckdb-wasm.ts:47`).
- Grading matches columns by NAME and relies on expected.columns mirroring the
  population SQL's alphabetical define order
  (`web/cql-clinic/src/components/ResultsPanel.tsx:49-65`); `LessonExpected`
  rows are keyed by patient id and must align positionally with columns
  (`web/cql-clinic/src/lessons/types.ts:8-9`).
- The `LESSONS` array order is the learner-facing curriculum order; a new lesson
  needs BOTH the import and the array entry
  (`web/cql-clinic/src/lessons/index.ts:15-28`).
- Auto-run (1200 ms) and lastCql persistence (600 ms) are debounced; e2e tests
  may rely on the timings
  (`web/cql-clinic/src/components/LessonPage.tsx:42-43`;
  `web/cql-clinic/src/components/LessonPage.tsx:122-127`).
- In shadow-DOM mode the fetched Monaco stylesheet (the unhashed app.css asset)
  is injected raw and unscoped on purpose — do not scope it
  (`web/cql-clinic/src/web-component.tsx:83-86`).
- `startMonacoStylePorting` returns a stop function that MUST be called on
  disconnect or the style observer leaks
  (`web/cql-clinic/src/web-component.tsx:82`;
  `web/cql-clinic/src/web-component.tsx:122-123`).
- `web/cql-clinic/playwright.config.ts:32` sets `reuseExistingServer: false` —
  running tests while a dev/preview server is up fails to bind rather than
  silently testing the old build; the port moves only via `PLAYWRIGHT_PORT`.

## Open questions

- Whether the "delete every IndexedDB database" breadth in
  `web/cql-clinic/src/lib/duckdb-wasm.ts` is intentional vs deleting only
  DuckDB-prefixed ones could not be established
  (notes: `duckdb-wasm.ts.md`).
- The `wasmAppUrl` parameter's expected form is only implied via `getAssetBase`;
  who calls `getAssetBase` in this repo, and what URL
  `createDuckDBConnection` falls back to when `LessonPage` passes `undefined`,
  were not established (notes: `asset-base.ts.md`, `useDuckDB.ts.md`).
- Sibling copies of several files (`usePyodide` in wasm-demo/website,
  `pyodide.worker.ts` in wasm-demo, `monaco-shadow-fix.ts` in wasm-demo/
  viewing-room/cql-cleanroom, `PatientDataViewer.tsx` in wasm-demo,
  `monaco-cql-language.ts` in cql-cleanroom, `discoverWheelName` in sibling
  vite configs) appear to be forks; whether they are kept in sync deliberately
  (shared-module refactor candidates) is not established
  (notes: `usePyodide.ts.md`, `pyodide.worker.ts.md`, `monaco-shadow-fix.ts.md`,
  `PatientDataViewer.tsx.md`, `monaco-cql-language.ts.md`, `vite.config.ts.md`).
- Whether the clinic's `CQL_MACRO_SQL` is kept in lockstep with cql-cleanroom's
  macro-sync contract by any test or script is not verifiable from the notes
  (notes: `cql-macros.ts.md`).
- Whether the cql-cleanroom copy of `monaco-cql-language.ts` has diverged was
  not read (notes: `monaco-cql-language.ts.md`).
- Who serves the CORP/COOP headers in production (comment points at GitHub
  Pages, which does not normally send COEP) is not establishable from the
  config file (notes: `vite.config.ts.md`).
- Whether any tooling enforces the "exactly one wheel in public/" invariant is
  unknown (notes: `vite.config.ts.md`).
- `APP_BASE` is exported from `web/cql-clinic/src/web-component.tsx` with no
  non-test caller found; which consumer reads it is unclear
  (notes: `web-component.tsx.md`).
- Several symbols have no non-test caller found: `getLessonProgress` /
  `updateLessonProgress` / `resetLessonProgress` (`progress.ts.md`),
  `activeHints` (`InstructionsPanel.tsx.md`), `retrieveTypesForDefine`
  (`ResultsPanel.tsx.md`) — possibly dead code, test-only, or reserved API.
- Whether e2e tests rely on the exact 1200 ms / 600 ms debounce timings was not
  surveyed (notes: `LessonPage.tsx.md`).
- Whether anything enforces the difficulty union or row/column alignment at
  runtime lives in grading code not covered by the notes
  (notes: `types.ts.md`).
- Whether the audit-mode flag changes output shape, and what the worker does
  with it beyond forwarding, is not visible from the notes
  (notes: `pyodide.worker.ts.md`, `usePyodide.ts.md`).
- How lesson dirs with malformed `lesson.json` are surfaced, and whether
  template-only lessons should be verified, are partially unresolved —
  template-only lessons are silently skipped
  (notes: `verify_lessons.py.md`).
- Whether `PatientDataViewer`'s `executeQuery` prop guarantees
  `{ rows: any[][] }` shape without parameterization is defined by the parent
  and not visible in the notes (notes: `PatientDataViewer.tsx.md`).
