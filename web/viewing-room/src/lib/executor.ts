/**
 * TS-side executor: DuckDB-WASM connection, resource staging (__vd_src) and
 * query helpers for the compose steps (exact-SQL doctrine — no client-side
 * rewriting).
 *
 * BIGINT stays BIGINT on this connection (unlike the CQL apps): OMOP
 * surrogate keys are 63-bit hashes, and casting them to doubles rounds
 * them past 2^53. jsonSafe() returns safe integers as numbers and larger
 * ones as exact digit strings.
 */

import { cappedStatement } from "../../../shared/compose/rowCap";

let bundle: { conn: any } | null = null;
// Promise memoization: concurrent callers must share ONE duckdb-wasm
// instantiate — a second parallel instantiate in the same worker context
// crashes the runtime.
let initPromise: Promise<void> | null = null;
// Incremented each time a connection is CREATED. A view's existence belongs
// to one engine instance, so the composition cache namespaces everything it
// holds by this number: a new engine is a new namespace, emptied by
// construction rather than by discipline (feature plan §6.6 d).
let generation = 0;

/** The current engine's generation (0 before the first connection exists). */
export function engineGeneration(): number {
  return generation;
}

export async function initDuckDB(wasmAppUrl?: string): Promise<void> {
  if (bundle) return;
  if (!initPromise) {
    initPromise = (async () => {
      const { createDuckDBConnection } = await import("./duckdb-wasm");
      const { conn } = await createDuckDBConnection(wasmAppUrl);
      bundle = { conn };
      generation += 1;
    })().catch((err) => {
      initPromise = null; // allow retry on genuine failure
      throw err;
    });
  }
  await initPromise;
}

export async function runRaw(sql: string): Promise<unknown> {
  await initDuckDB();
  return bundle!.conn.query(sql);
}

/** Normalize an Arrow value to a JSON-safe row value. */
export function jsonSafe(value: unknown, scale?: number): unknown {
  if (value === null || value === undefined) return null;
  const t = typeof value;
  if (t === "bigint") {
    if (scale !== undefined && scale > 0) {
      return Number(value) / Math.pow(10, scale);
    }
    // OMOP surrogate keys are 63-bit hashes: beyond 2^53 a JS number would
    // silently round them, so keep the exact digits as text. Everyday
    // integers (counts, years) still render numerically.
    const n = Number(value);
    return Number.isSafeInteger(n) ? n : value.toString();
  }
  if (t === "number" || t === "boolean" || t === "string") return value;
  if (Array.isArray(value)) return value.map((v) => jsonSafe(v));
  if (t === "object") {
    if (typeof (value as { toArray?: () => unknown[] }).toArray === "function") {
      return jsonSafe((value as { toArray: () => unknown[] }).toArray());
    }
    // DuckDB-WASM returns Decimal as {toString, ...} bignum-like objects
    const s = String(value);
    if (/^-?\d+(?:\.\d+)?$/.test(s)) {
      const n = Number(s);
      if (scale !== undefined && scale > 0) return n / Math.pow(10, scale);
      return n;
    }
    const obj: Record<string, unknown> = {};
    for (const [k, v] of Object.entries(value as Record<string, unknown>)) {
      if (typeof v === "function") continue;
      obj[k] = jsonSafe(v);
    }
    return obj;
  }
  return String(value);
}

interface ArrowField {
  name: string;
  type: { typeId: number; scale?: number };
  scale?: number;
}

interface ArrowTable {
  numRows: number;
  schema: { fields: ArrowField[] };
  toArray?(): Array<Record<string, unknown>>;
}

/**
 * The most rows one run materializes (R23). A node that reads a remote file can answer
 * millions of rows (`omop_conceptmap`: 3.3 million); pulling them all into the tab is not a
 * table, it is a hang. Every shipped sample answers fewer than 1,500 rows (the full Hugging
 * Face medications cohort: 1,461), so the cap is well above them and nothing real is cut.
 * It is applied BY THE ENGINE as a `LIMIT` around the statement (column names and types
 * survive a subquery), and reported — `truncated` — never silent.
 */
export const RESULT_ROW_CAP = 5000;

/** Run a query and materialize its rows as JSON-safe objects (BIGINT kept exact past 2^53). */
export async function queryTable(
  sql: string,
  maxRows?: number,
): Promise<{ columns: string[]; rows: Array<Record<string, unknown>>; truncated?: boolean }> {
  // One row past the cap tells "exactly the cap" from "more than the cap" without a second query.
  const result = (await runRaw(maxRows === undefined ? sql : cappedStatement(sql, maxRows + 1))) as ArrowTable;
  const columns = result.schema.fields.map((f) => f.name);
  const scales: Record<string, number | undefined> = {};
  for (const f of result.schema.fields) {
    scales[f.name] = f.type?.typeId === 7 ? (f.scale ?? f.type?.scale) : undefined;
  }
  const rowsRaw = await (result as Required<ArrowTable>).toArray();
  const rows = rowsRaw.map((row) => {
    const out: Record<string, unknown> = {};
    for (const c of columns) {
      out[c] = jsonSafe(row[c] === undefined ? null : row[c], scales[c]);
    }
    return out;
  });
  if (maxRows === undefined || rows.length <= maxRows) return { columns, rows };
  return { columns, rows: rows.slice(0, maxRows), truncated: true };
}

/** The statements that (re)stage resources into the `__vd_src` temp table. */
export function srcStagingStatements(resources: Array<Record<string, unknown>>): string[] {
  // Batch the INSERTs: a single VALUES statement over thousands of
  // resources (the full RxNorm ConceptMap is ~8k chunked resources) spikes
  // DuckDB-WASM parse memory and can crash the tab.
  const staged: string[] = ["CREATE OR REPLACE TEMP TABLE __vd_src (resource JSON)"];
  if (resources.length === 0) {
    staged.push("INSERT INTO __vd_src SELECT NULL WHERE false");
  } else {
    const BATCH = 150;
    for (let i = 0; i < resources.length; i += BATCH) {
      const values = resources
        .slice(i, i + BATCH)
        .map((r) => `('${JSON.stringify(r).replace(/'/g, "''")}')`)
        .join(", ");
      staged.push(`INSERT INTO __vd_src VALUES ${values}`);
    }
  }
  return staged;
}
