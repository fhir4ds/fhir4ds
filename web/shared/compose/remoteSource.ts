/**
 * Remote sources: WE download the bytes, verify them against the document's pin, cache them by
 * release + checksum, and only then hand them to DuckDB as a table.
 *
 * Owner, 2026-12-05: "download remote data in JS and load it into a table, instead of letting DuckDB
 * read the URL". Before this, the Cleanroom worker created the session's table with
 * `CREATE TABLE … AS SELECT * FROM read_parquet('<url>')`, i.e. DuckDB-WASM's own HTTP filesystem did
 * the transfer: the app could not see the bytes (no progress), could not check them (the pin's md5 and
 * size were decorative), and the read was invisible until it either worked or produced an engine error.
 *
 * The path is now, in order, and each step is load-bearing:
 *
 *  1. CACHE LOOKUP — key `url?fhir4ds_release=<release>&fhir4ds_md5=<md5>` in the Cache API. A hit is
 *     VERIFIED again before use (a cache is a place bytes can rot), and a hit costs no network at all.
 *  2. DOWNLOAD — one `fetch`, read through `response.body` so the app can report honest progress. No
 *     `Range`, no retry, no fallback to the URL.
 *  3. VERIFY — byte length and md5 against the pin. A mismatch is a TYPED FAILURE naming the file and
 *     both values; the bytes are never used, so a table can never be built from a partial or changed
 *     file.
 *  4. CACHE STORE — best effort, and NEVER silent: a cache we cannot open or write is a visible note
 *     on the run (it means the next load downloads again), never a quiet slowdown.
 *
 * Everything here is pure over injected `fetch`/`caches` so the hit, miss, corruption and
 * refusal paths are unit-testable without a browser (tests/unit/remoteSource.test.ts).
 */

import { md5Hex } from "./md5";
import { fileSize } from "./composeReport";

/** The pin a document declares for one remote file (`ComposeDocument.sources[i]`). */
export interface RemoteSourcePin {
  url: string;
  /** The server's release the file was pinned at — part of the cache key, never part of the download. */
  release: string;
  /** The file's md5 (the server's ETag): what the bytes must hash to. */
  md5: string;
  size_bytes: number;
}

/** The Cache API surface this module uses — injected so tests need no browser. */
export interface CacheLike {
  match(request: string): Promise<Response | undefined>;
  put(request: string, response: Response): Promise<void>;
  delete(request: string): Promise<boolean>;
}

/** `caches` (a worker or a window has it; a test injects a fake). */
export interface CacheStorageLike {
  open(name: string): Promise<CacheLike>;
}

/** One progress report while bytes arrive: how many so far, and how many in total when known. */
export interface DownloadProgress {
  received: number;
  total: number | null;
}

export type RemoteSourceOrigin = "cache" | "network";

/** What a verified read gives the caller. */
export interface LoadedRemoteSource {
  bytes: Uint8Array;
  /** Where the bytes came from: the browser cache (re-verified) or the network. */
  origin: RemoteSourceOrigin;
  /** Anything about the read a person should see (a cache that could not be used, a damaged entry). */
  notes: string[];
}

/** The cache the app's remote sources live in. A version bump abandons the old entries. */
export const REMOTE_SOURCE_CACHE = "fhir4ds-remote-sources-v1";

/** A remote source failure, typed: `network` (nothing arrived), `size`/`md5` (it is not the pinned file). */
export class RemoteSourceError extends Error {
  readonly code: "network" | "size" | "md5";

  constructor(code: "network" | "size" | "md5", message: string) {
    super(message);
    this.name = "RemoteSourceError";
    this.code = code;
  }
}

/** The file's own name ("2026.11.16.1.parquet"), for a sentence that names the file and not the URL. */
export function remoteSourceFile(pin: { url: string }): string {
  const last = pin.url.split("?")[0].split("/").pop();
  return last && last !== "" ? last : pin.url;
}

/**
 * The Cache API key: the URL plus the release AND the checksum, so two releases — or two md5s of one
 * release, which is what a re-pin is — can never share an entry. Query parameters are part of a cache
 * key; the key is never fetched (it names a stored Response).
 */
export function remoteSourceCacheKey(pin: RemoteSourcePin): string {
  const url = new URL(pin.url);
  url.searchParams.set("fhir4ds_release", pin.release);
  url.searchParams.set("fhir4ds_md5", pin.md5);
  return url.toString();
}

/**
 * `Downloading omop_concept_map · 12.3 of 27.0 MB` — the pending run's own line while bytes arrive.
 * When the response carried no length, the total is UNKNOWN and the line says only what has arrived
 * (`Downloading omop_concept_map · 12.3 MB`): an invented total would be a made-up percentage.
 */
export function downloadingLine(name: string, progress: DownloadProgress): string {
  const reference = progress.total ?? progress.received;
  const scale = reference >= 1_000_000 ? 1_000_000 : reference >= 1000 ? 1000 : 1;
  const suffix = scale === 1_000_000 ? "MB" : scale === 1000 ? "kB" : "B";
  const shown = (bytes: number) => (scale === 1 ? String(bytes) : (bytes / scale).toFixed(1));
  return progress.total === null
    ? `Downloading ${name} · ${shown(progress.received)} ${suffix}`
    : `Downloading ${name} · ${shown(progress.received)} of ${shown(progress.total)} ${suffix}`;
}

/**
 * What is wrong with `bytes` for this pin, or null when they are the file the document declared.
 * Both values are named in the message: a reader can see what the pin says and what arrived, and the
 * run stops rather than answering from a file that is not the one declared.
 */
export function pinProblem(pin: RemoteSourcePin, bytes: Uint8Array): { code: "size" | "md5"; message: string } | null {
  const file = remoteSourceFile(pin);
  if (bytes.length !== pin.size_bytes) {
    return {
      code: "size",
      message: `${file} is ${bytes.length} bytes (${fileSize(bytes.length)}), but the document pins ${pin.size_bytes} bytes (${fileSize(pin.size_bytes)})`,
    };
  }
  const digest = md5Hex(bytes);
  if (digest !== pin.md5) {
    return { code: "md5", message: `${file} has md5 ${digest}, but the document pins md5 ${pin.md5}` };
  }
  return null;
}

/** The response's own length, or null when it does not say (a chunked body, a missing header). */
function contentLength(response: Response): number | null {
  const raw = response.headers?.get?.("content-length");
  if (typeof raw !== "string" || raw.trim() === "") return null;
  const value = Number(raw);
  return Number.isFinite(value) && value > 0 ? value : null;
}

function joinChunks(chunks: Uint8Array[], total: number): Uint8Array {
  if (chunks.length === 1) return chunks[0];
  const out = new Uint8Array(total);
  let at = 0;
  for (const chunk of chunks) {
    out.set(chunk, at);
    at += chunk.length;
  }
  return out;
}

/** Streaming read of one HTTP response into bytes, reporting progress as it goes (throttled). */
async function readBody(
  response: Response,
  onProgress: ((progress: DownloadProgress) => void) | undefined,
): Promise<Uint8Array> {
  const total = contentLength(response);
  const body = response.body as ReadableStream<Uint8Array> | null | undefined;
  if (!body || typeof body.getReader !== "function") {
    // No stream (an older engine, or a test double): one read, then one honest report.
    const bytes = new Uint8Array(await response.arrayBuffer());
    onProgress?.({ received: bytes.length, total: total ?? bytes.length });
    return bytes;
  }
  const reader = body.getReader();
  const chunks: Uint8Array[] = [];
  let received = 0;
  // ~100 ms between reports: a 27 MB file arrives in a few dozen chunks, and every report is a
  // postMessage plus a render. The FIRST and LAST reports always go out.
  let lastReport = 0;
  const report = (force: boolean) => {
    const now = Date.now();
    if (!force && now - lastReport < 100) return;
    lastReport = now;
    onProgress?.({ received, total });
  };
  report(true);
  for (;;) {
    const { value, done } = await reader.read();
    if (done) break;
    if (value && value.length > 0) {
      chunks.push(value);
      received += value.length;
      report(false);
    }
  }
  onProgress?.({ received, total: total ?? received });
  return joinChunks(chunks, received);
}

/** One `fetch` of the pinned URL, read to completion, with progress. Throws `RemoteSourceError`. */
export async function downloadRemoteSource(
  pin: RemoteSourcePin,
  options: {
    fetchImpl?: typeof fetch;
    onProgress?: (progress: DownloadProgress) => void;
  } = {},
): Promise<Uint8Array> {
  const doFetch = options.fetchImpl ?? fetch;
  const file = remoteSourceFile(pin);
  let response: Response;
  try {
    response = await doFetch(pin.url, { credentials: "omit" });
  } catch (err) {
    throw new RemoteSourceError("network", `${file} could not be downloaded from ${pin.url} (${err instanceof Error ? err.message : String(err)})`);
  }
  if (!response.ok) {
    throw new RemoteSourceError("network", `${file} could not be downloaded: ${pin.url} answered HTTP ${response.status}${response.statusText ? ` ${response.statusText}` : ""}`);
  }
  return readBody(response, options.onProgress);
}

/** Does this Cache API exist at all? (`caches` is absent outside a secure context.) */
function cacheStorageOf(injected: CacheStorageLike | null | undefined): CacheStorageLike | null {
  if (injected) return injected;
  const globalCaches = (globalThis as { caches?: CacheStorageLike }).caches;
  return globalCaches ?? null;
}

export interface LoadRemoteSourceOptions {
  fetchImpl?: typeof fetch;
  /** Injected in tests; defaults to the platform's `caches` (absent → the download happens every load). */
  caches?: CacheStorageLike | null;
  onProgress?: (progress: DownloadProgress) => void;
}

/**
 * The whole path for one declared file: a verified cache hit, else a verified download (then cached).
 *
 * A cache we cannot use, an entry we cannot read, a damaged entry and a failed write are all NOTES on
 * a successful load — visible, never silent, and never a reason to hand stale bytes to the engine. A
 * fetched file that does not match its pin is the one fatal case: it throws, and no table is built.
 */
export async function loadRemoteSource(pin: RemoteSourcePin, options: LoadRemoteSourceOptions = {}): Promise<LoadedRemoteSource> {
  const notes: string[] = [];
  const key = remoteSourceCacheKey(pin);
  const file = remoteSourceFile(pin);
  const storage = cacheStorageOf(options.caches);

  let cache: CacheLike | null = null;
  if (!storage) {
    notes.push("the browser cache is unavailable in this context, so this file is downloaded on every load");
  } else {
    try {
      cache = await storage.open(REMOTE_SOURCE_CACHE);
    } catch (err) {
      notes.push(`the browser cache could not be opened (${err instanceof Error ? err.message : String(err)}), so this file is downloaded on every load`);
    }
  }

  if (cache) {
    let cached: Response | undefined;
    try {
      cached = await cache.match(key);
    } catch (err) {
      notes.push(`the browser cache could not be read (${err instanceof Error ? err.message : String(err)}), so this file was downloaded`);
    }
    if (cached) {
      let bytes: Uint8Array | null = null;
      try {
        bytes = new Uint8Array(await cached.arrayBuffer());
      } catch (err) {
        notes.push(`the browser cache held a copy of ${file} that could not be read (${err instanceof Error ? err.message : String(err)}), so it was downloaded again`);
      }
      if (bytes) {
        const problem = pinProblem(pin, bytes);
        if (!problem) return { bytes, origin: "cache", notes };
        // A damaged entry is the cache's problem, not the run's: drop it and fetch the real file.
        notes.push(`the browser cache held a damaged copy of ${file} (${problem.message}), so it was dropped and downloaded again`);
        try {
          await cache.delete(key);
        } catch (err) {
          notes.push(`the damaged cache entry for ${file} could not be dropped (${err instanceof Error ? err.message : String(err)})`);
        }
      }
    }
  }

  const bytes = await downloadRemoteSource(pin, { fetchImpl: options.fetchImpl, onProgress: options.onProgress });
  const problem = pinProblem(pin, bytes);
  if (problem) {
    throw new RemoteSourceError(problem.code, `${file} was downloaded, and it is not the file this workspace declares: ${problem.message}. The run stops rather than reading a file that is not the pinned one.`);
  }
  if (cache) {
    try {
      await cache.put(key, new Response(bytes as unknown as BodyInit, { headers: { "content-type": "application/octet-stream", "x-fhir4ds-md5": pin.md5 } }));
    } catch (err) {
      notes.push(`the browser cache could not store ${file} (${err instanceof Error ? err.message : String(err)}), so the next load downloads it again`);
    }
  }
  return { bytes, origin: "network", notes };
}
