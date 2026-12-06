/**
 * The BUILT-TABLE cache: the bytes of a session table that the engine had to COMPUTE, kept so a later
 * session does not compute it again (owner batch 8, item C).
 *
 * Why it exists, measured (owner batch 7's instrumentation, `?example=omop-workspace`): the one-time build
 * of the session's held tables is almost the whole warm load — `dataset_conceptmap` (108,690 rows of
 * FHIRPath flattening over the dataset's ConceptMaps) 14.5–16.3 s, `omop_conceptmap` (3.3 M rows,
 * `SELECT DISTINCT` + supplement anti-join) 1.6–1.8 s, the five `drug_exposure__*` source Views
 * 0.5–0.6 s. The remote-source cache (batch 7) removed the 27 MB transfer; nothing removed the compute.
 *
 * The bytes are the engine's own answer, exported with `COPY (…) TO 'x.parquet' (FORMAT PARQUET)` and read
 * back with `copyFileToBuffer` — both are in the duckdb-wasm this app ships (1.33.1-dev64.0;
 * `AsyncDuckDB.copyFileToBuffer` is in `dist/types/src/parallel/async_bindings.d.ts`, and the probe that
 * proved the writer exists is recorded in the batch-8 handoff).
 *
 * WHAT MAKES A HIT SAFE — this cache's only unacceptable failure is a hit that answers something else:
 *
 *  - the key folds EVERY input of the answer: the plan's `signature` (the view's SQL plus each planned
 *    dependency's, in plan order), the md5 of the dataset staged into the run, every declared remote
 *    source's url + release + md5, the engine build that computed it, the label, and `BUILT_TABLE_VERSION`
 *    — a constant bumped whenever the MEANING of the stored bytes changes (a different export format, a
 *    different verification rule), which is the one input nobody can forget;
 *  - the entry carries the row count and the md5 of its own bytes, and BOTH are re-checked on the way in
 *    (a cache is a place bytes can rot; a damaged entry is dropped, never used);
 *  - the caller re-counts the table it rebuilt from the bytes and compares — a mismatch drops the entry
 *    and the table, and the table is computed again;
 *  - a cache we cannot open, read or write is a NOTE on the run, never silence: "the table cache did not
 *    work" is something a person can see, and the next session simply computes again.
 *
 * Pure over injected `caches`/bytes so the hit, miss, damaged, refused and unverifiable paths are unit
 * tested without a browser (`web/cql-cleanroom/tests/unit/tableCache.test.ts`).
 */

import { md5Hex, md5Text } from "./md5";

/** The Cache the built tables live in. A version bump abandons every entry (a new store, not a delete). */
export const BUILT_TABLE_CACHE = "fhir4ds-built-tables-v1";

/**
 * BUILD_VERSION — the version of the CACHE, not of the app. Bump it when the stored bytes stop meaning
 * what they meant: a new export format, a new column order rule, a new verification rule. Every key
 * contains it, so a bump makes every old entry unreachable and every table rebuild once.
 */
export const BUILT_TABLE_VERSION = 1;

/** The Cache API surface this module uses — the same shape `remoteSource.ts` injects. */
export interface TableCacheLike {
  match(request: string): Promise<Response | undefined>;
  put(request: string, response: Response): Promise<void>;
  delete(request: string): Promise<boolean>;
}

export interface TableCacheStorageLike {
  open(name: string): Promise<TableCacheLike>;
}

/** One declared remote source, as the document pins it — part of the answer's identity. */
export interface BuiltTableSourcePin {
  url: string;
  release: string;
  md5: string;
}

/** Everything the stored bytes depend on. Every field is load-bearing; see the module comment. */
export interface BuiltTableIdentity {
  /** The label of the plan view the table holds ("dataset_conceptmap"). */
  label: string;
  /** The plan's own signature: the view's SQL plus every planned dependency's, in plan order. */
  signature: string;
  /**
   * Content md5 of the dataset staged into this run, or "" when the run staged none. A view whose SQL
   * reads the dataset may NOT be cached without one (see `mayCacheBuiltTable`).
   */
  dataset: string;
  /** Every declared remote file's pin (a source View's answer changes with its release or bytes). */
  sources: BuiltTableSourcePin[];
  /** The engine build that computed the answer (the wheel tag the run already reports). */
  engine: string;
}

/** What went into one key, so a person reading the handoff can see the identity without decoding it. */
export function builtTableIdentityText(identity: BuiltTableIdentity): string {
  const sources = identity.sources
    .map((s) => `${s.url}|${s.release}|${s.md5}`)
    .join("\n");
  return [
    `v=${BUILT_TABLE_VERSION}`,
    `engine=${identity.engine}`,
    `dataset=${identity.dataset}`,
    `label=${identity.label}`,
    `signature=${identity.signature}`,
    `sources=${sources}`,
  ].join("\n");
}

/**
 * The Cache API key of one built table. The identity is hashed (the text is long: a signature carries
 * every dependency's SQL), and the label rides in the path so an inspector can read the store like a list.
 */
export function builtTableCacheKey(identity: BuiltTableIdentity): string {
  const digest = md5Text(builtTableIdentityText(identity));
  return `https://fhir4ds-built-tables.invalid/${encodeURIComponent(identity.label)}?v=${BUILT_TABLE_VERSION}&id=${digest}`;
}

/**
 * The VFS name a built table's Parquet is written to and read back from. Deterministic per identity, and a
 * bare file name (the worker removes it immediately after use, so the engine's file system does not grow).
 */
export function builtTableFileName(identity: BuiltTableIdentity): string {
  return `built_${md5Text(builtTableIdentityText(identity)).slice(0, 16)}.parquet`;
}

/**
 * May this plan view be cached at all? Two refusals, both about correctness rather than speed:
 *
 *  - a view whose SQL reads the DATASET with no dataset identity (`needsDataset` + empty `dataset`) could
 *    be answered from another dataset's bytes — it is rebuilt every session instead;
 *  - a view the app's own tables own, or one that reads the session's MeasureReports, is not the caller's
 *    to cache (the caller decides that too; this is the second half of the same rule).
 */
export function mayCacheBuiltTable(
  identity: BuiltTableIdentity,
  options: { needsDataset: boolean; readsSessionState?: boolean },
): { ok: true } | { ok: false; why: string } {
  if (options.readsSessionState) return { ok: false, why: "reads the session's MeasureReports, which change without a session change" };
  if (options.needsDataset && identity.dataset === "") {
    return { ok: false, why: "reads the dataset, and this run staged none, so its bytes have no dataset identity" };
  }
  return { ok: true };
}

/** One verified entry: the bytes as stored, the row count they answered, and their own md5. */
export interface BuiltTableEntry {
  bytes: Uint8Array;
  rows: number;
  md5: string;
}

/**
 * What `bytes` claim, or why they cannot be trusted. Both values are re-checked on the way in: the stored
 * md5 against the bytes we just read, and the stored row count against the table we rebuild.
 */
export function verifyBuiltTableBytes(
  bytes: Uint8Array,
  claimed: { md5: string; rows: number },
): { ok: true; md5: string } | { ok: false; why: string } {
  if (bytes.length === 0) return { ok: false, why: "the cached bytes are empty" };
  const md5 = md5Hex(bytes);
  if (claimed.md5 !== md5) {
    return { ok: false, why: `the cached bytes hash to ${md5}, not the ${claimed.md5} the entry was stored with` };
  }
  if (!Number.isFinite(claimed.rows) || claimed.rows < 0) {
    return { ok: false, why: `the entry's row count (${String(claimed.rows)}) is not a count` };
  }
  return { ok: true, md5 };
}

/** `the entry's rows (108,690) are not the rows the rebuilt table has (108,688)`. */
export function rowCountMismatch(expected: number, actual: number): string {
  return `the entry's rows (${expected.toLocaleString("en-US")}) are not the rows the rebuilt table has (${actual.toLocaleString("en-US")})`;
}

export type BuiltTableLookup =
  | { hit: true; entry: BuiltTableEntry; notes: string[] }
  | { hit: false; notes: string[] };

function cacheStorageOf(injected: TableCacheStorageLike | null | undefined): TableCacheStorageLike | null {
  if (injected) return injected;
  const globalCaches = (globalThis as { caches?: TableCacheStorageLike }).caches;
  return globalCaches ?? null;
}

async function openStore(injected: TableCacheStorageLike | null | undefined): Promise<TableCacheLike | null> {
  const storage = cacheStorageOf(injected);
  if (!storage) return null;
  try {
    return await storage.open(BUILT_TABLE_CACHE);
  } catch {
    return null;
  }
}

/**
 * Look one built table up. A miss is a miss; anything we cannot READ confidently is also a miss, with the
 * reason in `notes` — the answer is always either verified bytes or a rebuild.
 */
export async function loadBuiltTable(
  identity: BuiltTableIdentity,
  options: { caches?: TableCacheStorageLike | null } = {},
): Promise<BuiltTableLookup> {
  const notes: string[] = [];
  const store = await openStore(options.caches);
  if (!store) return { hit: false, notes: ["the built-table cache is unavailable, so this table is computed again"] };
  const key = builtTableCacheKey(identity);
  let response: Response | undefined;
  try {
    response = await store.match(key);
  } catch (err) {
    return { hit: false, notes: [`the built-table cache could not be read (${message(err)}), so this table is computed again`] };
  }
  if (!response) return { hit: false, notes };
  let bytes: Uint8Array;
  try {
    bytes = new Uint8Array(await response.arrayBuffer());
  } catch (err) {
    return { hit: false, notes: [`a cached build of ${identity.label} could not be read (${message(err)}); computing it again`] };
  }
  const rows = Number(response.headers.get("x-fhir4ds-rows") ?? "");
  const verified = verifyBuiltTableBytes(bytes, { md5: response.headers.get("x-fhir4ds-md5") ?? "", rows });
  if (!verified.ok) {
    // A damaged entry is removed, not left to be re-read: it can only ever be a miss.
    await store.delete(key).catch(() => undefined);
    return { hit: false, notes: [`a cached build of ${identity.label} was dropped: ${verified.why}`] };
  }
  return { hit: true, entry: { bytes, rows, md5: verified.md5 }, notes };
}

/**
 * Store one built table. Best effort, and never silent: a store we cannot write is a note on the run (the
 * next session computes again), never a quiet slowdown.
 */
export async function storeBuiltTable(
  identity: BuiltTableIdentity,
  entry: BuiltTableEntry,
  options: { caches?: TableCacheStorageLike | null } = {},
): Promise<string[]> {
  const store = await openStore(options.caches);
  if (!store) return ["the built-table cache is unavailable, so this table is computed again next session"];
  const key = builtTableCacheKey(identity);
  const response = new Response(entry.bytes, {
    headers: {
      "content-type": "application/vnd.apache.parquet",
      "x-fhir4ds-rows": String(entry.rows),
      "x-fhir4ds-md5": entry.md5,
      "x-fhir4ds-label": identity.label,
      "x-fhir4ds-version": String(BUILT_TABLE_VERSION),
    },
  });
  try {
    await store.put(key, response);
    return [];
  } catch (err) {
    return [`${identity.label} was built but could not be cached (${message(err)}), so the next session computes it again`];
  }
}

/**
 * Drop one stored build (a damaged entry, or one whose rebuilt table did not have the stored row count).
 * Returns what to tell the run: the entry is gone, so the next session computes again.
 */
export async function evictBuiltTable(
  identity: BuiltTableIdentity,
  options: { caches?: TableCacheStorageLike | null; why: string },
): Promise<string[]> {
  const store = await openStore(options.caches);
  if (!store) return [];
  try {
    await store.delete(builtTableCacheKey(identity));
  } catch {
    // Best effort: the entry is unusable either way, and loadBuiltTable re-verifies on every read.
  }
  return [`a cached build of ${identity.label} was dropped: ${options.why}`];
}

/**
 * The run's own line about a table that came from the cache rather than from a build: the complement of
 * `sessionTableLine`'s `precomputed once in N s`. Same sentence, same place — a reader can tell a warm
 * session from a cold one without a console.
 */
export function builtTableHitLine(label: string, rows: number, ms: number): string {
  const formatted = rows.toLocaleString("en-US");
  const took = Number.isFinite(ms) ? ` in ${(ms / 1000).toFixed(1)} s` : "";
  return `Held ${label} (${formatted} rows) as a session table — from cache (built table)${took}; later runs of this session read the table`;
}

function message(err: unknown): string {
  return err instanceof Error ? err.message : String(err);
}
