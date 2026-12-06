import { getAssetBase } from "./asset-base";

// Build-time content hashes (vite.config.ts define) — cache-bust the
// same-filename wheel/extension assets after in-place rebuilds.
declare const __FHIR4DS_FHIRPATH_EXT_HASH__: string;
declare const __FHIR4DS_CQL_EXT_HASH__: string;

// Vite resolves these ?url imports to same-origin local paths. DuckDB's
// Emscripten loader can then resolve extension side modules correctly.
import duckdbWorkerUrl from "@duckdb/duckdb-wasm/dist/duckdb-browser-base.worker.js?url";
import duckdbWasmUrl from "@duckdb/duckdb-wasm/dist/duckdb-base.wasm?url";
import { registerCQLMacros } from "./cql-macros";

export interface DuckDBConnectionBundle {
  db: any;
  conn: any;
}

/** Clear stale DuckDB IndexedDB entries that can cause FILE_ERROR_NO_SPACE. */
export async function clearStaleDuckDBStorage(): Promise<void> {
  try {
    if (typeof indexedDB !== "undefined" && typeof indexedDB.databases === "function") {
      const dbs = await indexedDB.databases();
      for (const entry of dbs) {
        if (entry.name) {
          await new Promise<void>((res) => {
            const req = indexedDB.deleteDatabase(entry.name!);
            req.onsuccess = req.onerror = () => res();
          });
        }
      }
    }
  } catch {
    // Not all browsers support indexedDB.databases(); silently ignore.
  }
}

export async function createDuckDBConnection(
  wasmAppUrl?: string,
): Promise<DuckDBConnectionBundle> {
  assertCrossOriginIsolation();

  try {
    const duckdb = await import("@duckdb/duckdb-wasm");
    const worker = new Worker(duckdbWorkerUrl, { type: "classic" });
    const db = new duckdb.AsyncDuckDB(new duckdb.VoidLogger(), worker);
    await db.instantiate(duckdbWasmUrl, null);
    // eslint-disable-next-line @typescript-eslint/no-explicit-any
    await (db.open as any)({
      path: ":memory:",
      query: { castBigIntToDouble: true },
      allowUnsignedExtensions: true,
      autoInstallExtensions: false,
      autoLoadExtensions: false,
    });

    const conn = await db.connect();
    // DuckDB 2.0 changed two defaults that translated CQL depends on: the `->` lambda
    // syntax is rejected (list operators still lower with `->` lambdas until the
    // translator emits `lambda x:` only), and division by zero raises instead of
    // returning NULL (CQL defines x / 0 and x mod 0 as null). Restore the 1.5.x
    // behaviour the translator's SQL was written against.
    await conn.query("SET lambda_syntax='ENABLE_SINGLE_ARROW'; SET error_on_division_by_zero=false;");
    await loadFHIR4DSExtensions(db, conn, wasmAppUrl);
    return { db, conn };
  } catch (err) {
    throw new Error(`DuckDB-WASM startup failed: ${errorMessage(err)}`);
  }
}

async function loadFHIR4DSExtensions(db: any, conn: any, wasmAppUrl?: string) {
  const extBase = `${getAssetBase(wasmAppUrl)}/extensions/`;
  try {
    await db.registerFileURL(
      "fhirpath.duckdb_extension.wasm",
      extBase + `fhirpath.duckdb_extension.wasm?v=${__FHIR4DS_FHIRPATH_EXT_HASH__}`,
      4 /* DuckDBDataProtocol.HTTP */,
      false,
    );
    await db.registerFileURL(
      "cql.duckdb_extension.wasm",
      extBase + `cql.duckdb_extension.wasm?v=${__FHIR4DS_CQL_EXT_HASH__}`,
      4 /* DuckDBDataProtocol.HTTP */,
      false,
    );

    await conn.query("LOAD 'fhirpath.duckdb_extension.wasm'");
    await conn.query("LOAD 'cql.duckdb_extension.wasm'");
    await registerCQLMacros(conn);
  } catch (err) {
    throw new Error(
      `FHIR4DS DuckDB extension load failed from ${extBase}. Check that fhirpath.duckdb_extension.wasm and cql.duckdb_extension.wasm are deployed and served with cross-origin isolation. ${errorMessage(err)}`,
    );
  }
}

function assertCrossOriginIsolation() {
  // Works on the main thread AND inside workers: use the global `self`.
  const g = typeof window !== "undefined" ? window : (self as any);
  if (typeof g === "undefined" || g.crossOriginIsolated === undefined) return;
  if (g.crossOriginIsolated) return;
  throw new Error(
    "SharedArrayBuffer is unavailable because the page is not cross-origin isolated. Confirm COOP/COEP headers or the website COI service worker are active.",
  );
}

function errorMessage(err: unknown): string {
  return err instanceof Error ? err.message : String(err);
}
