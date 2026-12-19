# web.shared — architecture
Part of: [fhir4ds](../../../AGENTS.md).

## Purpose

`web/shared` is the TypeScript layer the browser apps (viewing room, CQL Cleanroom, compose-ui, cql-clinic, wasm-demo, website) import so they implement the same behavior once. Two sub-areas:

- The package root holds cross-app infrastructure that is not about composition: the DuckDB session defaults every duckdb-wasm connection must apply (`web/shared/duckdbSession.ts`), the web e2e helpers (`web/shared/e2eRepo.ts`), and the ValueSet cache bridge (`web/shared/valuesetBridge.ts`).
- `web/shared/compose/` is the shared SQLQuery composition engine: the document model, the plan/create/execute pipeline, the concept-map translation pipeline, and small pure UI vocabulary/utility modules. Several of these are deliberately zero-import so they cannot drift between apps (`web/shared/compose/composeCache.ts`, `web/shared/compose/composeStatus.ts`).

## Module map

### `web/shared/`

| file | responsibility | key symbols |
|---|---|---|
| `web/shared/duckdbSession.ts` | DuckDB session defaults every browser app applies to a duckdb-wasm connection (restores `->` lambda arrow and division-by-zero NULL behaviour changed in DuckDB 2.0); exports the settings SQL, wasm bundle filenames, and the apply function | `applyCqlSessionSettings`, `CQL_SESSION_SETTINGS_SQL`, `DUCKDB_WASM_CORE_FILENAME`, `DUCKDB_WASM_WORKER_FILENAME`, `DUCKDB_NODE_WORKER_FILENAME` |
| `web/shared/e2eRepo.ts` | Shared Playwright e2e helpers: locate the repo tree under test, build backend dev argv and spawn options, read all pages of a paged results table | `REPO_DIR`, `EXAMPLES_DIR`, `backendDevArgs`, `backendSpawnOptions`, `allResultRows` |
| `web/shared/valuesetBridge.ts` | Browser-side bridge flattening FHIR ValueSets into (url, system, code) rows seeded into the WASM engine's valueset cache via `cql_valueset_cache_*` UDFs; detects queries referencing unseeded ValueSets | `valuesetToRows`, `seedValuesetCache`, `missingValuesetUrls`, `valuesetWarningMessage`, `valuesetResourcesOf` |

These three files do not import each other. They share a philosophy rather than code: each is the single copy of a rule the apps previously diverged on (session settings, repo location, valueset seeding/warning), and each is deliberately dependency-free or structurally typed so it loads in any app and in `web/shared`'s node-less CommonJS context.

### `web/shared/compose/`

| file | responsibility | key symbols |
|---|---|---|
| `web/shared/compose/composeDocument.ts` | The SQLQuery composition model v3 (`compose: 3`, flat View/Query nodes), shape validators, rename/remove guards, and the export path to FHIR Libraries/Bundles, plus v1/v2 → v3 migration | `ComposeDocument`, `validateComposeDocument`, `renameComposeNode`, `composeNodeBundle`, `composeNodeLibrary`, `migrateComposeDocument`, `composeQueryLibrary`, `isQueryNode`, `isViewNode` |
| `web/shared/compose/sqlName.ts` | The sql-name pattern and the single case-fold rule for engine-identifier comparisons | `SQL_NAME`, `sqlNameKey` |
| `web/shared/compose/queryLibrary.ts` | Strict encoder/decoder between a Query node and its `sql-query` FHIR Library (JSON tab); strict all-or-nothing decode, never silent repair | `queryLibraryJson`, `decodeQueryLibrary`, `applyQueryLibrary`, `queryNodeFromLibrary`, `decodeBase64Utf8` |
| `web/shared/compose/composeCache.ts` | Cached planner output for view blocks and the query, keyed by canonical JSON of inputs, per `wheelTag‖engine_generation` namespace; designed so the only failure mode is a needless miss | `ComposeCache`, `computeKeys`, `canonical`, `PlannedViewJson`, `LintItem` |
| `web/shared/compose/composePython.ts` | The Python planner snippets run in Pyodide (string constants shared by both workers) and the `ComposePlanner` factories over a Pyodide handle | `ComposePlanner`, `createPlanner`, `probeComposeCapability`, `PY_PLAN_FULL`, `PY_PLAN_PARTS`, `PlannerFailure` |
| `web/shared/compose/composeSteps.ts` | The pure three-step run reducer (GENERATE / CREATE / EXECUTE) over injected planner, engine, cache and hooks; the shared run engine for both apps | `runComposeSteps`, `ComposeStepsEnvelope`, `composeFailure`, `composeReportLine`, `readNodeTarget`, `composeTargetOfNode` |
| `web/shared/compose/composeSqlRefs.ts` | Lexical detection of which other views a plan's SQL names, and fixpoint session-table signatures built from that graph | `sqlReferencedLabels`, `sessionSignatures` |
| `web/shared/compose/composeReport.ts` | The shared "How this ran" report: turns a run envelope into the information lines and statuses both apps render under their SQL tab; informational only | `howItRan`, `thrownRun`, `HOW_IT_RAN_TITLE`, `translationLine` (from `web/shared/compose/conceptMap.ts`) |
| `web/shared/compose/composeStatus.ts` | Display vocabulary for a composition-node run: footer status line, row/plural/elapsed formatting, pending-run naming, stale-result sentences | `statusLine`, `RunStatus`, `nodeName`, `rows`, `NOT_RUN_YET`, `pendingOf` |
| `web/shared/compose/conceptMap.ts` | Concept-code collection and `ConceptMap/$translate` batch resolution with a Cache-API-backed resolver; deterministic ConceptMap resource builders; source-declaration validation | `collectConceptCodes`, `resolveConceptTranslations`, `conceptMapResource`, `translationLine`, `conceptSourceProblem`, `ConceptTranslationError`, `CONCEPT_MAP_RESOURCE_ID` |
| `web/shared/compose/md5.ts` | Self-contained MD5 (RFC 1321) over byte arrays; exists because Web Crypto has no MD5 and pinned remote sources are verified by MD5 | `md5Hex`, `md5Text` |
| `web/shared/compose/composeDrafts.ts` | Per-node unsaved editor state (draft text, error, pending label) keyed by kind+label, reconciled across document/node-list changes | `reconcileNodeEditorDrafts`, `patchNodeEditorDraft`, `nodeEditorKey`, `emptyNodeEditorDrafts` |
| `web/shared/compose/paging.ts` | Shared paging primitives and the single canonical page size for results tables | `RESULT_PAGE_SIZE`, `pageOf`, `rowsOfPage`, `pageRangeText`, `PageView` |
| `web/shared/compose/pickerWindow.ts` | Dependency picker windowing: cap of staged options plus the "+N more" row text | `windowPicker`, `moreLabel`, `PICKER_CAP` |
| `web/shared/compose/rowCap.ts` | The single shared 5,000-row cap wrapper (`SELECT * FROM (...) AS _capped LIMIT n`) | `cappedStatement` |
| `web/shared/compose/serialQueue.ts` | Promise-chain queue running async tasks strictly one at a time in arrival order, so overlapping compose runs cannot interleave staging SQL | `serialQueue`, `SerialQueue` |
| `web/shared/compose/focusedElement.ts` | Root-relative focused-element lookup for shadow-DOM menus | `focusedElementOf` |
| `web/shared/compose/portalHost.ts` | Configurable portal target so portals stay inside a shadow root; defaults to `document.body` | `setPortalHost`, `getPortalHost` |

Within `web/shared/compose/`, the modules form layers. `composeDocument.ts` is the model and export boundary, rooted on the one naming rule from `sqlName.ts`. `composeCache.ts` and `composeSqlRefs.ts` are zero-import or near-zero helpers feeding `composeSteps.ts`, which orchestrates the planner from `composePython.ts` and the engine over injected interfaces. `conceptMap.ts` and `md5.ts` form the data-loading pipeline concept translation needs. The remaining files (`composeReport.ts`, `composeStatus.ts`, `composeDrafts.ts`, `paging.ts`, `pickerWindow.ts`, `rowCap.ts`, `serialQueue.ts`, `focusedElement.ts`, `portalHost.ts`, `queryLibrary.ts`) are pure vocabulary or small utilities consumed by the compose-ui and app UIs, kept shared so both apps render and behave identically.

## How it fits together

1. A document is loaded and migrated: `migrateComposeDocument` (in `web/shared/compose/composeDocument.ts`) lifts a persisted compose:1 document, a bare ViewDefinition, or a compose:3 document to model v3, without validating it (`web/shared/compose/composeDocument.ts` lines 592-609 per notes).
2. `validateComposeDocument` checks shape only; dependency problems (self/missing/cyclic) are deliberately left to the Python planner (`web/shared/compose/composeDocument.ts` lines 36-41, 470-475).
3. Editing: the JSON tab round-trips through `queryLibraryJson` / `decodeQueryLibrary` / `applyQueryLibrary` (`web/shared/compose/queryLibrary.ts`); unsaved drafts are held and reconciled per kind+label key by `composeDrafts.ts`; renames go through `renameComposeNode`, gated by `composeRenameProblem`, which rewrites dependents' `dependsOn`.
4. On a run, the worker calls `runComposeSteps` (`web/shared/compose/composeSteps.ts` lines 374) with the document, an injected planner (`createPlanner` over Pyodide from `composePython.ts`), engine, cache (`ComposeCache`), and hooks (concept translation, session tables).
5. GENERATE: `computeKeys` (`web/shared/compose/composeCache.ts`) recomputes block/query keys from the current artifacts; a cache miss calls the planner in Python; `composeSqlRefs.ts` builds session-table signatures to fixpoint so stale held tables are never reused.
6. CREATE: views are applied in the planner's `create_order`, cached views are reused only on identity plus a passing column probe, retired labels are dropped (query runs only), and the row bound is enforced (`web/shared/compose/composeSteps.ts` lines 501-856 per notes).
7. EXECUTE: exactly one statement runs (the query body or the target view's SQL); if the app set a row cap it is applied via `cappedStatement` (`web/shared/compose/rowCap.ts`), and serial runs are serialized per worker by `serialQueue.ts`.
8. The result envelope is summarized by `composeReportLine` + `howItRan` (`web/shared/compose/composeReport.ts`) into the "How this ran" report, and the footer grammar comes from `composeStatus.ts`.
9. Concept translation, when the document declares a source, runs through `collectConceptCodes` → `resolveConceptTranslations` (`web/shared/compose/conceptMap.ts`), which batch-POSTs to the terminology server with a Cache-API-first resolver; failures throw and are never cached as concept id 0.
10. Export: `composeNodeBundle` / `composeNodeLibrary` (`web/shared/compose/composeDocument.ts` lines 501-705) build the Bundle the desktop recipe consumes; a View node exports as a bare stamped ViewDefinition, never its run-only Library.
11. Underneath, every DuckDB connection in every app applies `applyCqlSessionSettings` (`web/shared/duckdbSession.ts`), and CQL runs that touch ValueSets seed the cache via `seedValuesetCache` (`web/shared/valuesetBridge.ts`) — silence there means empty populations, so apps surface `missingValuesetUrls`.

## Dependencies

**Into the package** (who consumes `web/shared`):
- Both compose workers: `web/viewing-room/src/workers/viewing-room.worker.ts` and `web/cql-cleanroom/src/workers/cleanroom.worker.ts` instantiate `ComposeCache`, `createPlanner`, `serialQueue`, and call `runComposeSteps`, `resolveConceptTranslations`, `conceptMapResource` (notes for `web/shared/compose/composeCache.ts`, `composePython.ts`, `serialQueue.ts`, `conceptMap.ts`).
- compose-ui: `web/compose-ui/src/ComposeEditor.tsx` (drafts, queryLibrary, pickerWindow, portalHost), `ComposeTabStrip.tsx`, `ResultsTable.tsx`, `ResultsFooter.tsx`, `PagingBar.tsx`, `HowItRan.tsx`.
- Viewing room and cleanroom app libs: `web/viewing-room/src/lib/executor.ts` and `web/cql-cleanroom/src/lib/composeRun.ts` (rowCap, composeFailure/thrownRun), `web/viewing-room/src/lib/duckdb-wasm.ts` and siblings in `web/cql-clinic`, `web/cql-cleanroom`, `web/wasm-demo`, `web/website` (duckdbSession).
- Web components: `web/viewing-room/src/web-component.tsx` and `web/cql-cleanroom/src/web-component.tsx` set/reset the portal host.
- Valueset consumers: `web/cql-clinic/src/hooks/useDuckDB.ts`, `web/cql-cleanroom/src/workers/cleanroom.worker.ts`, `web/cql-cleanroom/src/components/tabs/ValuesetEditor.tsx`, `web/wasm-demo/src/hooks/useDuckDB.ts`.

**Out of the package**:
- At runtime the only non-stdlib dependencies are the injected ones: a duckdb-wasm connection (`web/shared/duckdbSession.ts`, structural type on purpose), the Pyodide seam and the Python wheel modules `fhir4ds.sqlquery` and `fhir4ds.operations.errors` (via embedded snippets in `web/shared/compose/composePython.ts`), the browser Cache API and `fetch` (`web/shared/compose/conceptMap.ts`), and DOM globals.
- Contract pinned in comments: the Python parser must accept `queryLibraryJson` output (`fhir4ds/sqlquery/tests/test_compose_fixture_library.py`, noted in `web/shared/compose/queryLibrary.ts` lines 22-23), and `fhir4ds.viewdef.utils.fold_sql_identifier` must stay in sync with `sqlNameKey` (`web/shared/compose/sqlName.ts`).

## Resources

- No files are read or written by any noted module; all I/O is via injected engine/planner/callbacks.
- Network: `resolveConceptTranslations` POSTs FHIR batch Bundles to the terminology endpoint (`web/shared/compose/conceptMap.ts` lines 611, 637-640).
- Browser Cache API: entries under the cache name `fhir4ds-concept-translations-v2` (`CONCEPT_TRANSLATIONS_CACHE`, `web/shared/compose/conceptMap.ts`).
- DuckDB temp table `__cleanroom_vs_stage` is created and dropped during `seedValuesetCache` (`web/shared/valuesetBridge.ts` lines 184-187).

## Invariants and traps

- `sqlNameKey` is the ONE comparison rule for labels and parameter names; comparing raw names reintroduces the documented bug where `Pats` and `pats` passed every guard and the engine answered one view from the other (`web/shared/compose/sqlName.ts` lines 6-11). Its `toLowerCase()` fold matches DuckDB only while `SQL_NAME` stays ASCII-only (`web/shared/compose/sqlName.ts` lines 13-15, 23-24).
- Rename/remove guards: `renameComposeNode` mutates the node and document in place and does not re-validate — `composeRenameProblem` is the gate (`web/shared/compose/composeDocument.ts` lines 285-296). `uniqueLabel`'s suffix loop checks `taken.has(candidate)` case-sensitively while membership uses the folded key, so a taken `PAT_2` does not block minting `pat_2` (`web/shared/compose/composeDocument.ts` lines 338-341).
- Validation is shape-only by design; self/missing/cyclic `dependsOn` are surfaced by the Python planner, not here (`web/shared/compose/composeDocument.ts` lines 36-41, 470-475).
- Cache safety: a false cache hit is the cardinal sin — on any surprise `computeKeys` must decline (`ok:false`) so Python plans the full run; never add a guessing fallback (`web/shared/compose/composeCache.ts` lines 13-17). `sortDeep` drops `undefined`, so an explicit-undefined key and an absent key produce the same key (`web/shared/compose/composeCache.ts` lines 108).
- Run-order traps: views are applied in the planner's `create_order`, not document order (`web/shared/compose/composeSteps.ts` lines 189-214); the run executes exactly one statement — CREATE statements are never prefixed (`web/shared/compose/composeSteps.ts` lines 579-583); retired labels are dropped only on a Query run (`web/shared/compose/composeSteps.ts` lines 606-628); reuse requires identity AND a passing column probe (`web/shared/compose/composeSteps.ts` lines 760-770).
- `sessionSignatures` folds to fixpoint on purpose; a single pass left stale held tables when a dependency was planned later (QA-05B-001, `web/shared/compose/composeSqlRefs.ts` lines 83-87).
- Concept-map core invariant: a failure must throw and cache nothing — a refused entry read as "unmapped" produced the cached all-zero map of QA-17-001 (`web/shared/compose/conceptMap.ts` lines 37-44, 596-600, 708-715); only a coding in the declared target system counts as the concept id (`web/shared/compose/conceptMap.ts` lines 478, 491-497).
- DuckDB session settings are connection-wide: after `applyCqlSessionSettings`, division by zero returns NULL for user-typed SQL too; the settings must stay one string, and the wasm filename constants must match the deployed static worker snapshot exactly (`web/shared/duckdbSession.ts` lines 18-23, 33-37, 49-52).
- ValueSet silence is the bug: unseeded URLs make `in_valueset` return NULL and every population read empty; seeding is destructive (clears first) and `compose.exclude` is not applied, only warned (`web/shared/valuesetBridge.ts` lines 20-24, 55-56, 175-183).
- `portalHost` is module-level singleton state: one web component's `setPortalHost` affects all portals on the page, and it must be reset with `setPortalHost(null)` on disconnect (`web/shared/compose/portalHost.ts` lines 10, 16-19).
- Small-module gotchas: `cappedStatement` interpolates `limit` unsanitized and strips only one trailing `;` (`web/shared/compose/rowCap.ts` lines 13-14); `pageOf`'s floor/guards must not be simplified (`web/shared/compose/paging.ts` lines 30-33); the draft-rename carry heuristic is positional and loses drafts when indices shift (`web/shared/compose/composeDrafts.ts` lines 79-87); `md5Hex` is plain MD5 for byte-identity against pinned ETags, never a cryptographic hash (`web/shared/compose/md5.ts` lines 2-9).
- Serialization: a `SerialQueue` serializes only within its own worker; nothing synchronizes across workers (`web/shared/compose/serialQueue.ts`).

## Open questions

- `web/shared/duckdbSessionPlain.mjs` and `web/shared/compose/__fixtures__/` exist in the repo but had no notes file in this unit; they were not documented here.
- Whether the 64-char slice on Library id/url (`web/shared/compose/composeDocument.ts` lines 511-512) can collide in practice, and whether the desktop side truncates the same way, is not determinable from the notes.
- Several exports repeatedly showed no non-test caller in the notes' greps: `ComposeDocumentV2`, `SQLQUERY_TYPE_CODE`/`SQLVIEW_TYPE_CODE`/`RESOURCE_PREFIX`/`isLiftableToCompose`, `resourceForLabel`, `namespaceFor`, `isViewDefinitionDict`, `queryNodeFromLibrary`/`isLibraryResource`, `kindOfTarget`/`composeNodeName`/`statusOf`/`sessionTableLine`, `NO_NODES`/`COULD_NOT_RUN`/`staleRowsSentence`, `quoteIdentifier`/`readComposeTarget`/`composeTargetLabel`/`SQLQUERY_TARGET`, `md5Hex`. The notes suspect callers outside the grepped file sets; unresolved.
- `e2eRepo.ts` notes: no non-test caller of any export was found in the worktree — the intended Playwright specs were not seen directly (`web/shared/e2eRepo.ts` notes).
- `pickerWindow.ts` notes: the header claims "both apps' composers" but only the compose-ui caller was found in the searched worktree.
- `portalHost.ts` notes: whether any production scenario mounts two host components on one page (making the singleton conflict real) is unknown.
- `focusedElement.ts` notes: whether nested-shadow-root cases are handled by callers like `web/compose-ui/src/useAnchoredMenu.ts` could not be established.
- `composePython.ts` notes: whether `max_view_rows` is enforced on the TypeScript side or in Python is not shown; the cited ARCHITECT_REVIEW A-12 and QA-06-003 references were not read.
- `conceptMap.ts` notes: the tail of `conceptSourceProblem` past `web/shared/compose/conceptMap.ts` lines 1000 is undocumented; whether `cql_valueset_cache_size()` has any app caller is unknown (valuesetBridge notes).
- `paging.ts` notes: whether the 5,000-row engine cap lives in the composer backend is not verifiable from the file.
- `sqlName.ts` notes: whether any TypeScript code outside `web/shared/compose` folds SQL names independently (drifting from the single rule) is unknown.

