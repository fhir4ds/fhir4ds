# web.wasm-demo — architecture
> **DRAFT: awaiting Joel's review.** Not yet a source of truth.
Part of: [fhir4ds](../../../AGENTS.md).

## Purpose

`web/wasm-demo` is a browser demo app (React + Vite) that runs the fhir4ds engine fully client-side: DuckDB-WASM with the C++ `fhirpath`/`cql` WASM extensions executes generated SQL, and a Pyodide worker translates CQL to SQL using the `fhir4ds-v2` pure-Python wheel. It ships five scenarios (workbench, cql-sandbox, sdc-forms, cms-measures, smart-flow) selected via `?scenario=`; it can run standalone, and is also embedded in the website as the `<fhir4ds-demo>` web component. The scenarios cover a CQL playground, CMS quality-measure evaluation with audit drill-down, an SDC forms playground, and a SMART on FHIR launch flow that loads live patient data into DuckDB.

## Module map

### `web/wasm-demo/` (root config and tests)

| file | responsibility | key symbols |
|---|---|---|
| `web/wasm-demo/vite.config.ts` | COOP/COEP headers, serves extension WASMs and the Python wheel in dev/preview, bakes wheel name at compile time, web-component dev alias, copies assets into dist | `ISOLATION_HEADERS`, `WHEEL_NAME`, `__FHIR4DS_WHEEL_NAME__`, `copyExtensionsToAssets` |
| `web/wasm-demo/playwright.config.ts` | Builds the app then serves it with `vite preview` for the serial, Chromium-only e2e suite | (default-export config) |
| `web/wasm-demo/scripts/prepare_cms_data.py` | Generates static measure SQL/NDJSON/expected-results and `manifest.json` under `web/wasm-demo/public/data/` from benchmarking SQL; inlines all UDF calls and valueset lookups | `MEASURES`, `main`, `postprocess_sql`, `_inline_all_function_calls`, `_expand_in_valueset_to_ctes` |

These cooperate as the build/deploy layer: Vite serves what the runtime fetches (extensions, wheel, data files), Playwright builds-and-previews for e2e, and the Python script is the offline producer of everything in `web/wasm-demo/public/data/` that `useCMSDuckDB` fetches at runtime.

### `web/wasm-demo/src` (entry points)

| file | responsibility | key symbols |
|---|---|---|
| `web/wasm-demo/src/main.tsx` | Mounts the app; renders the lightweight `SmartCallbackPage` instead of `App` on SMART OAuth popup-callback loads | `App`, `SmartCallbackPage`, `isSmartPopupCallback` |
| `web/wasm-demo/src/web-component.tsx` | Registers the `<fhir4ds-demo>` custom element in a Shadow DOM; self-detects popup-callback context and runs the SMART exchange in that window | `FhirDsDemo`, `WASM_APP_BASE`, `scopeStyles` |
| `web/wasm-demo/src/App.tsx` | Root component: owns scenario/tab state, CQL/SQL/results state, engine readiness, SMART auth state; renders all tab shells | `App` |
| `web/wasm-demo/src/test-extensions.ts` | Standalone Vite test page that boots DuckDB-WASM and smoke-tests the fhirpath/cql extension loading | `main` (module-local) |

`main.tsx` serves the standalone index page and deliberately keeps the callback branch free of DuckDB/Pyodide init; `web-component.tsx` serves the embedded case and contains its own copy of the popup-callback IIFE, so both entry points can complete a SMART popup round trip.

### `web/wasm-demo/src/components`

| file | responsibility | key symbols |
|---|---|---|
| `web/wasm-demo/src/components/Header.tsx` | Top bar: sample selector, Run button, engine StatusDots inside a BrandedHeader | `Header` |
| `web/wasm-demo/src/components/BrandedHeader.tsx` | Branding plus connected-patient badge and Disconnect button | `BrandedHeader` |
| `web/wasm-demo/src/components/StatusBar.tsx` | Footer status message and translate/execute timing metrics | `StatusBar`, `Metrics` |
| `web/wasm-demo/src/components/StatusDot.tsx` | Tiny ready/loading indicator dot | `StatusDot` |
| `web/wasm-demo/src/components/WorkspaceLayout.tsx` | Reusable 3-pane layout with toggle toolbar and optional footer; callers own pane visibility | `WorkspaceLayout`, `PaneConfig` |
| `web/wasm-demo/src/components/CQLEditor.tsx` | Monaco wrapper for the CQL text pane (SQL highlighting, shadow-DOM fix on mount) | `CQLEditor` |
| `web/wasm-demo/src/components/SQLOutput.tsx` | Numbered-line SQL viewer | `SQLOutput` |
| `web/wasm-demo/src/components/ResultsTable.tsx` | Results pane with cell badges and audit evidence modal; exports the shared `QueryResult` type | `ResultsTable`, `QueryResult` |
| `web/wasm-demo/src/components/EvidenceModal.tsx` | Modal explaining one audit cell: narrative, logic trace, evidence table | `EvidenceModal` |
| `web/wasm-demo/src/components/ErrorBoundary.tsx` | App-wide render-crash boundary with a reload button | `ErrorBoundary` |
| `web/wasm-demo/src/components/PatientDataViewer.tsx` | Patient dropdown and expandable FHIR resource tree read from the DuckDB `resources` table | `PatientDataViewer`, `JsonTree` |
| `web/wasm-demo/src/components/CMSMeasures.tsx` | CMS measure picker, run/accuracy UI, per-patient results with audit drill-down | `CMSMeasures`, `DEFAULT_MEASURES` |
| `web/wasm-demo/src/components/SMARTLaunch.tsx` | SMART launch state machine: provider select, popup OAuth, data load; four callback delivery paths | `SMARTLaunch` |
| `web/wasm-demo/src/components/SmartCallbackPage.tsx` | Popup-window page: token exchange, broadcast result, auto-close | `SmartCallbackPage` |
| `web/wasm-demo/src/components/SDCPlayground.tsx` | SDC forms playground: Questionnaire editor + live form preview wired to expression evaluation | `SDCPlayground` |
| `web/wasm-demo/src/components/ResourceBuilder.tsx` | Schema-driven FHIR resource builder (form + authoritative JSON editor, local validation, save to dataset) | `ResourceBuilder`, `StructuredGroup`, `PrimitiveInput` |

Most components are presentational and receive state from `App.tsx` via props; `CMSMeasures`, `SMARTLaunch`, and `SDCPlayground` own their own flows (measure runs, OAuth, questionnaire evaluation) and hand results back through callbacks such as `onAuthChange` and `executeQuery`.

### `web/wasm-demo/src/components/sdc`

| file | responsibility | key symbols |
|---|---|---|
| `web/wasm-demo/src/components/sdc/QuestionnaireEditor.tsx` | Monaco wrapper for Questionnaire JSON with a validation error banner | `QuestionnaireEditor` |
| `web/wasm-demo/src/components/sdc/FormRenderer.tsx` | Recursive renderer mapping Questionnaire items to HTML controls (groups, inputs, choices) | `FormRenderer` |

Both are thin, fully controlled components consumed only by `SDCPlayground`.

### `web/wasm-demo/src/hooks`

| file | responsibility | key symbols |
|---|---|---|
| `web/wasm-demo/src/hooks/useDuckDB.ts` | Demo's DuckDB bootstrap: connection, sample data load, valueset cache seeding, `executeQuery`, exposes connection for SMART reuse and Playwright | `useDuckDB`, `getConnection` |
| `web/wasm-demo/src/hooks/useCMSDuckDB.ts` | Separate DuckDB lifecycle for CMS measures: loads measure NDJSON/SQL from `web/wasm-demo/public/data`, runs measure or audit SQL, computes accuracy | `useCMSDuckDB`, `executeMeasure` |
| `web/wasm-demo/src/hooks/usePyodide.ts` | Pyodide worker lifecycle and promise-based CQL→SQL `translate` | `usePyodide`, `translate` |
| `web/wasm-demo/src/hooks/useSMARTData.ts` | Ingests SMART patient data into the `resources` table; announces `RESOURCES_CHANGED_EVENT` | `useSMARTData`, `RESOURCES_CHANGED_EVENT` |

`useDuckDB` and `useCMSDuckDB` each own one connection lifecycle (they are separate worlds: playground sample data vs prebuilt CMS assets). `useSMARTData` deliberately reuses the playground connection handed to it by `SMARTLaunch` via `getConnection`.

### `web/wasm-demo/src/lib`

| file | responsibility | key symbols |
|---|---|---|
| `web/wasm-demo/src/lib/duckdb-wasm.ts` | DuckDB-WASM bootstrap: cross-origin isolation assert, worker/WASM setup, extension loading, CQL session settings | `createDuckDBConnection`, `clearStaleDuckDBStorage` |
| `web/wasm-demo/src/lib/cql-macros.ts` | ~120 DuckDB macro definitions mapping CQL functions to SQL (SQL-macro fallback path) | `registerCQLMacros` |
| `web/wasm-demo/src/lib/asset-base.ts` | Resolves the asset base URL for standalone vs embedded hosting | `getAssetBase` |
| `web/wasm-demo/src/lib/narrative.ts` | TS port of the Python narrative generator: audit evidence → human-readable strings | `generateNarrative`, `isAuditCell`, `AuditCell` |
| `web/wasm-demo/src/lib/scenarios.ts` | `?scenario=` routing: per-scenario visible tabs, defaults, labels | `SCENARIO_CONFIGS`, `getScenarioFromURL`, `getEffectiveConfig` |
| `web/wasm-demo/src/lib/monaco-shadow-fix.ts` | Hides Monaco's hidden input textarea under Shadow DOM via MutationObserver | `fixMonacoInputArea` |
| `web/wasm-demo/src/lib/sample-cql.ts` | Static catalog of demo CQL samples | `CQL_SAMPLES` |
| `web/wasm-demo/src/lib/sample-data.ts` | Synthetic 10-patient FHIR dataset inserted at init | `SAMPLE_RESOURCES` |
| `web/wasm-demo/src/lib/sample-valuesets.ts` | Three demo ValueSets seeded into the C++ valueset cache (FHIR4-49) | `SAMPLE_VALUESETS` |
| `web/wasm-demo/src/lib/sdc-types.ts` | Minimal FHIR Questionnaire/Response typings + SDC extension getters | `Questionnaire`, `getCalculatedExpression`, `flattenItems` |
| `web/wasm-demo/src/lib/sdc-engine.ts` | SDC expression evaluation over DuckDB `fhirpath_text`; response build/answer update | `evaluateCalculatedExpressionsAsync`, `evaluateInitialExpressionsAsync`, `setAnswer`, `buildEmptyResponse` |
| `web/wasm-demo/src/lib/sdc-samples.ts` | Four sample Questionnaires (PHQ-9, demographics, labs, intake) | `SDC_SAMPLES` |
| `web/wasm-demo/src/lib/smart-auth.ts` | SMART OAuth2 + PKCE: discovery, authorize URL, callback exchange, popup signalling, localStorage session | `handleCallback`, `buildAuthorizeUrl`, `publishSmartCallbackResult`, `getAccessToken`, `clearAuth` |
| `web/wasm-demo/src/lib/smart-config.ts` | Sandbox providers (Epic/Cerner), client IDs, scopes, US Core resource types | `SANDBOX_PROVIDERS`, `DEFAULT_CLIENT_IDS`, `SMART_SCOPES`, `RESOURCE_TYPES` |
| `web/wasm-demo/src/lib/smart-data.ts` | Fetches US Core resources for a patient with pagination and 401/403 classification | `fetchPatientData`, `AuthError`, `ScopeError` |

Pure/data modules (`sample-*`, `sdc-samples`, `scenarios`, `narrative`, `cql-macros`) have no imports; the SMART trio (`smart-config` → `smart-auth` → `smart-data`) is layered config → auth → fetch.

### `web/wasm-demo/src/workers` and `web/wasm-demo/src/assets`

| file | responsibility | key symbols |
|---|---|---|
| `web/wasm-demo/src/workers/pyodide.worker.ts` | Web worker: loads Pyodide from CDN, installs the fhir4ds wheel, translates CQL→SQL, strips legacy `list_extract(fhirpath_text(...))` wrappers | `initPyodide`, `translateCQL`, `postprocessSQL`, `__FHIR4DS_WHEEL_NAME__` |
| `web/wasm-demo/src/assets/schema-trees.json` | ~213 KB embedded FHIR schema tree asset consumed by the resource builder | (data) |

## How it fits together

1. **Entry.** `main.tsx` checks `isSmartPopupCallback()`; a SMART popup callback renders only `SmartCallbackPage` (no WASM init), otherwise the full `App` inside an `ErrorBoundary`. The same bundle also registers `<fhir4ds-demo>` via `web-component.tsx` for website embedding, which reads `scenario`/`height`/`redirect-uri` attributes.
2. **Routing.** `App` reads the scenario through `scenarios.ts` (`getScenarioFromURL`, `getEffectiveConfig`) and renders the corresponding tab shells inside `WorkspaceLayout` panes; a `Header`/`StatusBar` frame reports engine readiness.
3. **Engines.** Two hooks boot the engines: `useDuckDB` (via `duckdb-wasm.ts`, which requires COOP/COEP isolation, loads the fhirpath/cql extensions and CQL macros, seeds sample data and the valueset cache) and `usePyodide` (spawns `pyodide.worker.ts`, which installs the fhir4ds wheel from the asset base). The CQL text in `CQLEditor` is translated by the worker on each run; the SQL is shown in `SQLOutput` and executed through `executeQuery`, whose `QueryResult` renders in `ResultsTable` and whose timing shows in `StatusBar`. If the C++ extensions are absent, `cql-macros.ts` provides the SQL-macro fallback.
4. **CMS measures.** The `cms-measures` scenario uses `CMSMeasures` + `useCMSDuckDB` instead of the playground DB: it fetches `manifest.json` and per-measure `{id}.sql`/`{id}_resources.ndjson`/`{id}_expected.json` from `web/wasm-demo/public/data/` (produced offline by `web/wasm-demo/scripts/prepare_cms_data.py`), runs the prebuilt SQL, and renders per-patient populations; audit cells open `EvidenceModal`, whose text comes from `narrative.ts`.
5. **SMART flow.** `SMARTLaunch` builds an authorize URL (`smart-auth.ts` + `smart-config.ts`), opens a popup; the popup (either `SmartCallbackPage` or the `web-component.tsx`/`main.tsx` callback branch) exchanges the code and publishes the token back over postMessage/BroadcastChannel/localStorage. After auth, `smart-data.ts` fetches US Core resources and `useSMARTData` replaces the `resources` table rows (bare-id `patient_ref`), announcing `RESOURCES_CHANGED_EVENT` so `PatientDataViewer` refreshes; CQL then runs against live data on the same connection.
6. **SDC forms.** `SDCPlayground` loads a Questionnaire from `sdc-samples.ts`, edits it in `QuestionnaireEditor`, renders it with `FormRenderer`, and evaluates `calculatedExpression`/`initialExpression` via `sdc-engine.ts` against the DuckDB `resources` table (including `[ResourceType] path` pre-population queries).
7. **Resource builder.** The `builder` tab runs `ResourceBuilder`, which renders a schema-guided form from `web/wasm-demo/src/assets/schema-trees.json`, keeps the JSON textarea as the authoritative writer, locally validates `resourceType`/`id`, and saves into an in-memory uploaded dataset.

## Dependencies

**In (consumed by this package):**
- `web/shared/duckdbSession.ts` (`applyCqlSessionSettings`) and `web/shared/valuesetBridge.ts` (`seedValuesetCache`, FHIR4-49) — shared across web apps.
- npm: react, react-dom, @monaco-editor/react, @duckdb/duckdb-wasm, @playwright/test, vite, dotenv.
- Runtime/CDN: Pyodide v0.27.7 and Python packages; the locally built `fhir4ds_v2-*.whl`; Emscripten-built `fhirpath.duckdb_extension.wasm` and `cql.duckdb_extension.wasm` (build inputs, not outputs of `npm run build`).

**Out (consumers of this package):**
- `web/website/src/components/WasmDemoWC.tsx` embeds the built `fhir4ds-demo.js` web component; the dist output must be copied to `web/website/static/wasm-app/` after builds.
- `tests/data/ecqm-content-qicore-2025` holds the closest in-repo copy of the eCQM content that `prepare_cms_data.py` reads from the benchmarking tree.
- Many files have near-duplicate forks in sibling apps (`web/cql-clinic`, `web/cql-cleanroom`, `web/viewing-room`, `web/website` BulkPublishDemo, `web/dev-server`) — fixes do not propagate automatically.

## Resources

- `web/wasm-demo/public/` — exactly one `fhir4ds_v2-*.whl`, plus `web/wasm-demo/public/extensions/` (the two DuckDB WASM side-modules) and generated `web/wasm-demo/public/data/` artifacts; served as static assets and fetched at runtime via `getAssetBase`.
- Browser storage: five `fhir4ds_smart_*` localStorage keys (SMART state/token/session/markers), DuckDB IndexedDB (wiped by `clearStaleDuckDBStorage` before init).
- Build-time: `VITE_EPIC_CLIENT_ID` / `VITE_CERNER_CLIENT_ID` env vars (loaded from the repo root per `envDir`), Vite-injected `BASE_URL` and `__FHIR4DS_WHEEL_NAME__`.
- `web/wasm-demo/tests/e2e` — Playwright suite, driven via the connection exposed as `window.duckdbConn`.

## Invariants and traps

- Cross-origin isolation (COOP/COEP) is required by DuckDB-WASM and throws otherwise (`web/wasm-demo/src/lib/duckdb-wasm.ts:91-97`); the same isolation severs `window.opener` in SMART popups, which is why the callback page + BroadcastChannel/localStorage fallback paths exist (`web/wasm-demo/src/lib/smart-auth.ts:309-311`, `web/wasm-demo/AGENTS.md` SMART section).
- The web component build must keep the un-hashed `fhir4ds-demo.js` filename and `base: ''` or the website embed breaks (`web/wasm-demo/vite.config.ts:137`, `:154-157`).
- Exactly one wheel may exist in `web/wasm-demo/public/`; the picker takes the last `readdirSync` entry and silently falls back to a hardcoded name otherwise (`web/wasm-demo/vite.config.ts:20`).
- Unseeded ValueSets make valueset retrieves silently return EMPTY populations — the warning UI (`[data-testid="valueset-cache-warning"]`) is a correctness feature, not cosmetics (FHIR4-49; `web/wasm-demo/src/App.tsx:143-147`, `:390-398`).
- `patient_ref` must store the bare patient id (no Patient/ prefix) or CQL-generated SQL joins fail; three duplicated `extractPatientRef` copies exist and can drift (`web/wasm-demo/src/hooks/useSMARTData.ts:41-53`, `useDuckDB.ts:171`).
- SMART load is destructive-replace: a successful load first runs `DELETE FROM resources;` (`web/wasm-demo/src/hooks/useSMARTData.ts:112`); consumers must listen for `RESOURCES_CHANGED_EVENT` or show stale rows.
- `SMART_SCOPES` includes the launch/patient scope but the Epic provider entry omits it, so launching with the default scopes does not send exactly the Epic-configured scopes (`web/wasm-demo/src/lib/smart-config.ts:31`, `:58`).
- `prepare_cms_data.py`: population-cascade gating regexes match one exact textual shape of translator output — translator formatting changes silently leak out-of-population patients into Numerator (`web/wasm-demo/scripts/prepare_cms_data.py:589-602`); the `--audit` lazy import targets the stale package name `duckdb_cql_py.macros.audit` (`:1201`); `MATERIALIZED` CTE hints are deliberately omitted for WASM performance (`:580-583`).
- CMS measure evaluation year is hardcoded 2026 (`web/wasm-demo/src/components/CMSMeasures.tsx:52`, `web/wasm-demo/src/hooks/useCMSDuckDB.ts:132-136`).
- DuckDB only holds one CMS measure's data at a time: loading a different measure deletes all rows in `resources` (`web/wasm-demo/src/hooks/useCMSDuckDB.ts:94`).
- `cql-macros.ts` statement order matters (`CQLClinical*` dependencies first) and only some macros use `CREATE OR REPLACE`, so re-registering does not refresh the `IF NOT EXISTS` group (`web/wasm-demo/src/lib/cql-macros.ts:195-206`).
- `narrative.ts` is a hand-maintained TS port of `fhir4ds/dqm/narrative.py`; the two must be kept in sync manually (`web/wasm-demo/src/lib/narrative.ts`, notes).
- Several components exist as independent per-app forks (e.g. `ResourceBuilder` in `web/dev-server/src/ResourceBuilderPane.tsx`, `EvidenceModal` in `web/dev-server`, `usePyodide` in cql-clinic/website, `cql-macros` in three apps, `monaco-shadow-fix` per app, `asset-base` per app) — fixes here do not propagate.
- Many hooks keep single-flight lifecycles with known sharp edges: `usePyodide` has no timeout on pending translations (`web/wasm-demo/src/hooks/usePyodide.ts:78-82`); `useDuckDB` hardcodes `cppExtLoaded = true` (`web/wasm-demo/src/hooks/useDuckDB.ts:40`); `useCMSDuckDB.executeMeasure` swallows expected-results fetch errors so accuracy is silently `undefined` (`web/wasm-demo/src/hooks/useCMSDuckDB.ts:215-217`).
- Row-click handling assumes column 0 of a result row is a patient id (`web/wasm-demo/src/App.tsx:184-189`, `web/wasm-demo/src/components/CMSMeasures.tsx:139-143`).

## Open questions

- `App.tsx` lines 501-610 (hidden `SMARTLaunch` mount props, SDC/builder tab wiring) were not documented; whether `SDCPlayground`/`ResourceBuilder` imports are used only there is unconfirmed (`web/wasm-demo/src/App.tsx#L1-500` notes).
- Whether the `web/dev-server` copies of `ResourceBuilderPane`, `EvidenceModal`, and `ErrorBoundary` are intended forks or should be shared with wasm-demo (raised by `ResourceBuilder.tsx#L1-500`, `EvidenceModal.tsx`, `ErrorBoundary.tsx` notes).
- Whether `prepare_cms_data.py`'s `--audit` import of `duckdb_cql_py.macros.audit` resolves in any environment, or is stale relative to `fhir4ds/cql/duckdb/macros/audit.py` (`prepare_cms_data.py#L1001-1272` notes).
- Whether the wasm-demo `cql-macros.ts` is generated or hand-maintained; the cql-cleanroom copy is generated from a Python macro-bundle script (`cql-macros.ts` notes).
- Whether the Python `NarrativeGenerator` output must match `narrative.ts` strings exactly (UI text vs test assertions) (`narrative.ts` notes).
- Why discovery in `smart-auth.ts` prefers the well-known document only when both endpoints are present, while the metadata path throws on a missing `security` element (`smart-auth.ts` notes).
- Whether `manifest.json` populations are guaranteed to match the population keys of `MeasureRunResult.results` (`CMSMeasures.tsx` notes), and whether the manifest can list measures lacking data.
- Which HTML file serves `web/wasm-demo/src/test-extensions.ts`, and whether it is reachable in production builds (`test-extensions.ts` notes).
- Whether the `AuthState.phase === "loading"` state in `SMARTLaunch` is dead or set in the undocumented JSX tail (`SMARTLaunch.tsx#L1-500` notes).
- What exactly `fixMonacoInputArea` patches (its own module documents it; the app AGENTS.md does not name it) and why SQL highlighting was chosen over a CQL grammar (`CQLEditor.tsx` notes).
- No BLOCKED unit files were present in this package's notes directory.
