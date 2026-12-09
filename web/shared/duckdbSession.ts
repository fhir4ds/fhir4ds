/**
 * DuckDB session defaults for CQL — SHARED across the web apps.
 *
 * DuckDB 2.0 changed two defaults that translated CQL relies on:
 *
 *   - the `->` lambda arrow is rejected as deprecated (`lambda_syntax`);
 *   - division by zero raises (`error_on_division_by_zero`), while CQL defines
 *     `x / 0` and `x mod 0` as null (official fixture `Modulo0By0`).
 *
 * duckdb-wasm 1.33.1-dev128.0 runs a DuckDB 2.0.1 core, so EVERY browser
 * connection must restore the old behaviour right after `connect()`. Without
 * it `0 mod 0` raises, and so does any `->` lambda: the translator itself is
 * pinned to emit `lambda x:` only (`fhir4ds/tests/test_duckdb2_dual_support.py`),
 * but the pre-translated SQL shipped with the demo
 * (`web/wasm-demo/public/data/cms*.sql`) and hand-written queries use `->`.
 * The desktop engine sets both too, so browser and desktop accept the same SQL.
 *
 * SCOPE — read this before adding a user-SQL feature: `SET` is connection-wide.
 * After this runs, a division by zero returns NULL for EVERY query on the
 * connection, including SQL the user typed (SQLQuery libraries in the viewing
 * room, the cleanroom's SQL tab, the Bulk Publish demo). That is the same
 * behaviour DuckDB 1.5.x had, and the desktop engine gets the same settings
 * from `fhir4ds.register()` (`fhir4ds/core.py`), so browser and desktop agree.
 *
 * Consumers (every app that opens a duckdb-wasm connection; do not fork this):
 *   - web/wasm-demo           (`src/lib/duckdb-wasm.ts`, `src/test-extensions.ts`)
 *   - web/cql-cleanroom        (`src/lib/duckdb-wasm.ts`)
 *   - web/cql-clinic           (`src/lib/duckdb-wasm.ts`)
 *   - web/viewing-room         (`src/lib/duckdb-wasm.ts`)
 *   - web/website BulkPublishDemo (`components/BulkPublishDemo/lib/duckdb-wasm.ts`)
 * The Node test scripts under `web/wasm-demo` apply the same statement.
 *
 * The bundle FILE NAMES below are the names in `@duckdb/duckdb-wasm`'s `dist`
 * since the 2.0.1 build (they were `duckdb-eh.wasm` and
 * `duckdb-browser-eh.worker.js`). The static snapshots that are deployed by
 * hand rather than by a bundler — `web/website/static/bulk-publisher-app/workers`
 * — must ship exactly these files; a test reads these constants to check that.
 */

/** The DuckDB core, as shipped in `@duckdb/duckdb-wasm/dist`. */
export const DUCKDB_WASM_CORE_FILENAME = "duckdb-base.wasm";

/** The DuckDB web worker, as shipped in `@duckdb/duckdb-wasm/dist`. */
export const DUCKDB_WASM_WORKER_FILENAME = "duckdb-browser-base.worker.js";

/** The DuckDB Node worker, as shipped in `@duckdb/duckdb-wasm/dist`. */
export const DUCKDB_NODE_WORKER_FILENAME = "duckdb-node-base.worker.cjs";

/**
 * ONE statement, so a connection is never left with one setting applied and
 * the other missing.
 */
export const CQL_SESSION_SETTINGS_SQL =
  "SET lambda_syntax='ENABLE_SINGLE_ARROW'; SET error_on_division_by_zero=false;";

/**
 * What this module needs from a duckdb-wasm connection. Declared here as a
 * STRUCTURAL type on purpose: `web/shared` has no `node_modules` above it, so a
 * type import from `@duckdb/duckdb-wasm` would not resolve from this directory.
 * An `AsyncDuckDBConnection` satisfies it (its `query` returns an Arrow table).
 */
export interface DuckDBQueryConnection {
  query(text: string): Promise<{
    getChildAt(index: number): { get(index: number): unknown } | null;
  }>;
}

/** Best effort: the engine version, for the error message. Null if it cannot be read. */
async function _engineVersion(conn: DuckDBQueryConnection): Promise<string | null> {
  try {
    const table = await conn.query("SELECT version()");
    const value = table.getChildAt(0)?.get(0);
    return value === null || value === undefined ? null : String(value);
  } catch {
    return null;
  }
}

/**
 * Apply the session defaults CQL relies on. Call it right after `connect()` and
 * before the first query that could depend on it.
 *
 * A failure is NOT swallowed: a renamed setting on a future core would otherwise
 * surface later as an opaque binder error or a raised division by zero. The
 * error names the statement and the engine version, which is what decides it.
 */
export async function applyCqlSessionSettings(conn: DuckDBQueryConnection): Promise<void> {
  try {
    await conn.query(CQL_SESSION_SETTINGS_SQL);
  } catch (err) {
    const engine = await _engineVersion(conn);
    throw Object.assign(
      new Error(
        `Could not apply the DuckDB session defaults that CQL relies on ` +
          `(${CQL_SESSION_SETTINGS_SQL}). Engine version: ${engine ?? "unknown"}. ` +
          `DuckDB 2.0 changed both defaults; a renamed setting means this core is not ` +
          `the one this app was built for.`,
      ),
      { cause: err },
    );
  }
}
