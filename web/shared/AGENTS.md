# web.shared — working notes

Architecture overview: [web.shared — architecture](../../docs/architecture/web__shared.md).

## Where things live

- Package root `web/shared/`: cross-app infrastructure — `duckdbSession.ts` (DuckDB connection settings every app applies), `e2eRepo.ts` (Playwright e2e helpers), `valuesetBridge.ts` (ValueSet cache bridge).
- `web/shared/compose/`: the SQLQuery composition engine. Big pieces: `composeDocument.ts` (model v3, validation, rename/remove, export), `composeSteps.ts` (GENERATE/CREATE/EXECUTE reducer), `composeCache.ts` (planner-output cache), `composePython.ts` (Pyodide planner seam), `composeSqlRefs.ts` (SQL dependency scan), `conceptMap.ts` (concept translation), `queryLibrary.ts` (JSON-tab Library codec). Small pieces: `composeReport.ts`, `composeStatus.ts`, `composeDrafts.ts`, `paging.ts`, `pickerWindow.ts`, `rowCap.ts`, `serialQueue.ts`, `focusedElement.ts`, `portalHost.ts`, `md5.ts`, `sqlName.ts`.

## Rules to keep

- Every label/parameter comparison goes through `sqlNameKey` (`web/shared/compose/sqlName.ts`), never raw string equality. Its fold matches DuckDB only while `SQL_NAME` stays ASCII-only.
- Cache correctness over speed: on any surprise, `computeKeys` must decline (`ok:false`) so the planner runs in full; never add a fallback that guesses (`web/shared/compose/composeCache.ts` lines 13-17).
- Concept-map failures must throw and cache nothing — never let a server failure become concept id 0 (`web/shared/compose/conceptMap.ts` lines 37-44).
- `validateComposeDocument` is shape-only by design; dependency cycles/self/missing references belong to the Python planner (`web/shared/compose/composeDocument.ts` lines 36-41).
- Views are created in the planner's `create_order`, not document order; a run executes exactly one statement (`web/shared/compose/composeSteps.ts` lines 189-214, 579-583).
- Keep zero-import modules zero-import: `composeCache.ts`, `composeStatus.ts`, `sqlName.ts`, `paging.ts`, `rowCap.ts`, `pickerWindow.ts`, `serialQueue.ts`, `focusedElement.ts`, `portalHost.ts`, `valuesetBridge.ts` have no imports on purpose.
- Keep `DuckDBQueryConnection` structural in `duckdbSession.ts` — `web/shared` has no `node_modules` above it, so a type import from @duckdb/duckdb-wasm would not resolve (`web/shared/duckdbSession.ts` lines 56-61).
- Keep `locateRepo` in `e2eRepo.ts` free of `import.meta` (file loads as CommonJS there); repo location comes from the working directory or the `REPO_DIR` env override (`web/shared/e2eRepo.ts` lines 17-22).
- Shared UI vocabulary (View/Query, footer grammar, page size, picker cap) exists once here so the apps cannot diverge: `RESULT_PAGE_SIZE`, `PICKER_CAP`, `composeStatus.ts` are single sources — change only here.

## Traps

- `uniqueLabel` checks its suffix candidate case-sensitively while membership uses the folded key — a taken `PAT_2` does not block minting `pat_2` (`web/shared/compose/composeDocument.ts` lines 338-341).
- `renameComposeNode` and `applyQueryLibrary` mutate in place and rename follows onto dependents' `dependsOn`; callers work on copies (`web/shared/compose/composeDocument.ts` lines 287-296, `web/shared/compose/queryLibrary.ts` lines 156-161).
- `composeSqlRefs.ts`: quoted content is an identifier reference, single-quoted a literal; the fold must run to fixpoint and the referenced lists stay sorted — "simplifying" either reintroduces stale held tables or mass invalidation (`web/shared/compose/composeSqlRefs.ts` lines 49, 83-91, 105).
- `decodeQueryLibrary` requires `status` and uses only the first application/sql content entry; strict decode, never repair (`web/shared/compose/queryLibrary.ts` lines 94, 101-105).
- `applyCqlSessionSettings` affects the whole connection (division by zero returns NULL for user SQL too); the settings must stay one string and the wasm filename constants must match the deployed static worker snapshot (`web/shared/duckdbSession.ts` lines 18-23, 33-37, 49-52).
- `seedValuesetCache` is destructive (clears the cache first) and `compose.exclude` is not applied; unseeded ValueSets silently empty every population, so surface `missingValuesetUrls` (`web/shared/valuesetBridge.ts` lines 20-24, 175-183).
- `portalHost` is a page-wide singleton; call `setPortalHost(null)` on web-component disconnect (`web/shared/compose/portalHost.ts` lines 10).
- `cappedStatement` interpolates `limit` unsanitized and strips only one trailing `;`; callers pass cap+1 for the truncation sentinel (`web/shared/compose/rowCap.ts` lines 13-14).
- Draft reconciliation is positional: an insert/remove before a renamed node defeats the rename carry and drops that draft (`web/shared/compose/composeDrafts.ts` lines 79-87).
- `md5.ts` is plain MD5 for pinned-source byte identity, not a cryptographic hash (`web/shared/compose/md5.ts` lines 2-9).
- Library id/url are truncated to 64 chars with no dedupe check (`web/shared/compose/composeDocument.ts` lines 398, 511-512).
- Cache keys treat explicit `undefined` and an absent key as identical (`sortDeep` drops undefined, `web/shared/compose/composeCache.ts` lines 108).

## Tests

No `tests/` directory lives inside `web/shared`; unit tests live in the consuming apps (e.g. `web/cql-cleanroom/tests/unit/md5.test.ts`, `web/viewing-room/tests/unit/rowCap.test.ts`, and the composeSteps unit suites named in the notes). Run them from those packages' own runners; the `python3 -m pytest <pkg>/tests -q` convention does not apply to this TypeScript package. The Python-side contract that `queryLibraryJson` output parses is pinned by `fhir4ds/sqlquery/tests/test_compose_fixture_library.py`.

