/**
 * DuckDB session defaults for CQL — the plain-JavaScript twin of
 * `./duckdbSession.ts`, for the Node test scripts under `web/wasm-demo`
 * (`.mjs` / `.cjs`), which are not bundled and cannot import TypeScript.
 *
 * The reason for the settings, and their connection-wide scope, is documented
 * in `duckdbSession.ts`. DO NOT edit the values here alone: a test
 * (`fhir4ds/operations/tests/test_wasm_snapshots.py`) fails when the two
 * files disagree.
 *
 * WHY A DIFFERENT BASENAME: the bundled apps import `shared/duckdbSession`
 * without an extension. With a `duckdbSession.mjs` beside `duckdbSession.ts`,
 * TypeScript resolved the `.ts` file (so the typecheck passed) while Vite
 * resolved the `.mjs` one, and the apps failed at build time.
 */

/** The DuckDB core, as shipped in `@duckdb/duckdb-wasm/dist`. */
export const DUCKDB_WASM_CORE_FILENAME = "duckdb-base.wasm";

/** The DuckDB web worker, as shipped in `@duckdb/duckdb-wasm/dist`. */
export const DUCKDB_WASM_WORKER_FILENAME = "duckdb-browser-base.worker.js";

/** The Node worker (`duckdb-node.worker.cjs`'s successor), for the Node test scripts' worker wrapper. */
export const DUCKDB_NODE_WORKER_FILENAME = "duckdb-node-base.worker.cjs";

/** ONE statement, so a connection is never left with one setting applied and the other missing. */
export const CQL_SESSION_SETTINGS_SQL =
  "SET lambda_syntax='ENABLE_SINGLE_ARROW'; SET error_on_division_by_zero=false;";
