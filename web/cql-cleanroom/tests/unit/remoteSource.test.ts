/**
 * The remote-source path: fetch → verify → cache → (the worker then registers the bytes as a table).
 * Owner, 2026-12-05: "download remote data in JS and load it into a table, instead of letting DuckDB
 * read the URL", with "verify before use", "cache by release + checksum", and "never fall through to
 * stale bytes".
 *
 * What is pinned here, and why each one is a bug if it regresses:
 *
 *  - a MISS downloads exactly once and stores the verified bytes under url + release + md5;
 *  - a HIT costs no network at all (`fetch` is never called) and is RE-verified;
 *  - a damaged cache entry is detected, dropped and re-downloaded — the cache is an optimisation, and
 *    an optimisation that serves the wrong bytes is worse than no cache;
 *  - a wrong SIZE or MD5 on the downloaded bytes is a loud typed failure naming the file and both
 *    values: no table is built, and nothing falls back to the URL;
 *  - a cache that cannot be opened, read or written is a visible note on a successful run, never a
 *    silent extra download;
 *  - the progress line's arithmetic is honest: decimal units, and NO total when the response did not
 *    state one (an invented total is a made-up percentage).
 *
 * `fetch` and `caches` are injected, so every path above is exercisable in node.
 */

import { describe, expect, it } from "vitest";
import {
  downloadingLine,
  loadRemoteSource,
  pinProblem,
  RemoteSourceError,
  remoteSourceCacheKey,
  remoteSourceFile,
  REMOTE_SOURCE_CACHE,
  type CacheLike,
  type CacheStorageLike,
  type DownloadProgress,
  type RemoteSourcePin,
} from "../../../shared/compose/remoteSource";
import { md5Hex } from "../../../shared/compose/md5";

const URL = "https://example.test/athena/concept-map/2026.11.16.1.parquet";

/** A deterministic buffer to act as "the pinned file". */
function file(length = 1500, seed = 0): Uint8Array {
  const bytes = new Uint8Array(length);
  for (let i = 0; i < length; i += 1) bytes[i] = (i * 37 + 11 + seed) & 0xff;
  return bytes;
}

const BYTES = file();
const PIN: RemoteSourcePin = { url: URL, release: "2026.11.16.1", md5: md5Hex(BYTES), size_bytes: BYTES.length };

/** A `fetch` that answers with `bytes`, counting calls — the network counter the contract is about. */
function fakeFetch(
  bytes: Uint8Array,
  options: { status?: number; chunk?: number; contentLength?: number | null; fail?: string } = {},
): { impl: typeof fetch; calls: string[] } {
  const calls: string[] = [];
  const impl = (async (input: RequestInfo | URL) => {
    calls.push(String(input));
    if (options.fail) throw new Error(options.fail);
    const status = options.status ?? 200;
    const chunk = options.chunk ?? 256;
    const stream = new ReadableStream<Uint8Array>({
      start(controller) {
        for (let at = 0; at < bytes.length; at += chunk) controller.enqueue(bytes.slice(at, at + chunk));
        controller.close();
      },
    });
    const headers: Record<string, string> = {};
    const length = options.contentLength === null ? null : (options.contentLength ?? bytes.length);
    if (length !== null) headers["content-length"] = String(length);
    return new Response(stream, { status, headers });
  }) as unknown as typeof fetch;
  return { impl, calls };
}

/** A Cache API over a Map, with each operation countable and each operation switchable to a failure. */
function fakeCaches(initial: Record<string, Uint8Array> = {}): {
  storage: CacheStorageLike;
  entries: Map<string, Uint8Array>;
  opens: string[];
  deleted: string[];
  fail: { open?: string; match?: string; put?: string; read?: string };
} {
  const entries = new Map<string, Uint8Array>(Object.entries(initial));
  const opens: string[] = [];
  const deleted: string[] = [];
  const fail: { open?: string; match?: string; put?: string; read?: string } = {};
  const cache: CacheLike = {
    async match(key) {
      if (fail.match) throw new Error(fail.match);
      const bytes = entries.get(key);
      if (!bytes) return undefined;
      if (fail.read) {
        // A stored entry whose body cannot be read (a half-written entry).
        return { arrayBuffer: async () => Promise.reject(new Error(fail.read)) } as unknown as Response;
      }
      return new Response(bytes as unknown as BodyInit);
    },
    async put(key, response) {
      if (fail.put) throw new Error(fail.put);
      entries.set(key, new Uint8Array(await response.arrayBuffer()));
    },
    async delete(key) {
      deleted.push(key);
      return entries.delete(key);
    },
  };
  return {
    storage: {
      async open(name) {
        opens.push(name);
        if (fail.open) throw new Error(fail.open);
        return cache;
      },
    },
    entries,
    opens,
    deleted,
    fail,
  };
}

describe("the cache key", () => {
  it("is the url plus the release AND the checksum, so two releases (or a re-pin) never share an entry", () => {
    const key = remoteSourceCacheKey(PIN);
    expect(key.startsWith(URL)).toBe(true);
    expect(key).toContain("fhir4ds_release=2026.11.16.1");
    expect(key).toContain(`fhir4ds_md5=${PIN.md5}`);
    expect(remoteSourceCacheKey({ ...PIN, md5: "0".repeat(32) })).not.toBe(key);
    expect(remoteSourceCacheKey({ ...PIN, release: "2026.12.01.1" })).not.toBe(key);
  });

  it("names the file by its own name", () => {
    expect(remoteSourceFile(PIN)).toBe("2026.11.16.1.parquet");
  });
});

describe("a cache MISS", () => {
  it("downloads ONCE, verifies against the pin, and stores the bytes under the key", async () => {
    const net = fakeFetch(BYTES);
    const store = fakeCaches();
    const loaded = await loadRemoteSource(PIN, { fetchImpl: net.impl, caches: store.storage });
    expect(net.calls).toEqual([URL]); // exactly one request, to the pinned URL
    expect(loaded.origin).toBe("network");
    expect(loaded.notes).toEqual([]);
    expect(md5Hex(loaded.bytes)).toBe(PIN.md5);
    expect(store.opens).toEqual([REMOTE_SOURCE_CACHE]);
    expect(store.entries.has(remoteSourceCacheKey(PIN))).toBe(true);
    expect(md5Hex(store.entries.get(remoteSourceCacheKey(PIN))!)).toBe(PIN.md5);
  });

  it("reports progress as bytes arrive, ending at the whole file", async () => {
    const net = fakeFetch(BYTES, { chunk: 500 });
    const store = fakeCaches();
    const seen: DownloadProgress[] = [];
    await loadRemoteSource(PIN, { fetchImpl: net.impl, caches: store.storage, onProgress: (p) => seen.push(p) });
    expect(seen.length).toBeGreaterThanOrEqual(2);
    expect(seen[0].received).toBeLessThan(BYTES.length);
    expect(seen.at(-1)).toEqual({ received: BYTES.length, total: BYTES.length });
    // Monotonic: a byte count never goes backwards.
    for (let i = 1; i < seen.length; i += 1) expect(seen[i].received).toBeGreaterThanOrEqual(seen[i - 1].received);
  });
});

describe("a cache HIT", () => {
  it("costs no network at all, and the bytes are re-verified before use", async () => {
    const store = fakeCaches({ [remoteSourceCacheKey(PIN)]: BYTES });
    const net = fakeFetch(file(10, 99)); // would be a DIFFERENT file if it were ever called
    const loaded = await loadRemoteSource(PIN, { fetchImpl: net.impl, caches: store.storage });
    expect(net.calls).toEqual([]); // zero requests on a warm cache
    expect(loaded.origin).toBe("cache");
    expect(loaded.notes).toEqual([]);
    expect(loaded.bytes.length).toBe(BYTES.length);
  });

  it("notices a damaged entry, drops it and downloads the real file", async () => {
    // The cache holds bytes that are the wrong size and the wrong digest: exactly what a half-written
    // or corrupted entry looks like. Using them would be a wrong answer, not a speed-up.
    const store = fakeCaches({ [remoteSourceCacheKey(PIN)]: file(BYTES.length, 7) });
    const net = fakeFetch(BYTES);
    const loaded = await loadRemoteSource(PIN, { fetchImpl: net.impl, caches: store.storage });
    expect(net.calls).toEqual([URL]);
    expect(loaded.origin).toBe("network");
    expect(loaded.notes.join(" ")).toMatch(/damaged copy .*dropped and downloaded again/);
    expect(md5Hex(loaded.bytes)).toBe(PIN.md5);
    // The damaged entry is gone and the verified bytes took its place.
    expect(md5Hex(store.entries.get(remoteSourceCacheKey(PIN))!)).toBe(PIN.md5);
  });

  it("re-downloads when the cached entry's body cannot be read", async () => {
    const store = fakeCaches({ [remoteSourceCacheKey(PIN)]: BYTES });
    store.fail.read = "the stored body is truncated";
    const net = fakeFetch(BYTES);
    const loaded = await loadRemoteSource(PIN, { fetchImpl: net.impl, caches: store.storage });
    expect(net.calls).toEqual([URL]);
    expect(loaded.origin).toBe("network");
    expect(loaded.notes.join(" ")).toMatch(/could not be read .*downloaded again/);
  });
});

describe("verify before use", () => {
  it("fails LOUDLY when the downloaded size is not the pin's, naming the file and both values", async () => {
    const shorter = file(BYTES.length - 1);
    const net = fakeFetch(shorter);
    const store = fakeCaches();
    const failure = await loadRemoteSource(PIN, { fetchImpl: net.impl, caches: store.storage }).then(
      () => null,
      (err: unknown) => err as RemoteSourceError,
    );
    expect(failure).toBeInstanceOf(RemoteSourceError);
    expect(failure!.code).toBe("size");
    expect(failure!.message).toContain("2026.11.16.1.parquet");
    expect(failure!.message).toContain(`${shorter.length} bytes`);
    expect(failure!.message).toContain(`${PIN.size_bytes} bytes`);
    // Nothing was stored, and nothing fell back to the URL as a DuckDB read.
    expect(store.entries.size).toBe(0);
    expect(net.calls).toEqual([URL]);
  });

  it("fails LOUDLY when the downloaded md5 is not the pin's, naming both digests", async () => {
    // Same LENGTH, different content: only the digest can catch this.
    const impostor = file(BYTES.length, 3);
    const net = fakeFetch(impostor);
    const store = fakeCaches();
    const failure = await loadRemoteSource(PIN, { fetchImpl: net.impl, caches: store.storage }).then(
      () => null,
      (err: unknown) => err as RemoteSourceError,
    );
    expect(failure).toBeInstanceOf(RemoteSourceError);
    expect(failure!.code).toBe("md5");
    expect(failure!.message).toContain("2026.11.16.1.parquet");
    expect(failure!.message).toContain(md5Hex(impostor));
    expect(failure!.message).toContain(PIN.md5);
    expect(store.entries.size).toBe(0);
  });

  it("is the only check: a matching size and md5 is a pass, and pinProblem says nothing", () => {
    expect(pinProblem(PIN, BYTES)).toBeNull();
    expect(pinProblem(PIN, file(BYTES.length, 1))?.code).toBe("md5");
    expect(pinProblem(PIN, file(10))?.code).toBe("size");
  });
});

describe("a cache that does not work is visible, never silent", () => {
  it("downloads anyway when the context has no Cache API, and says so", async () => {
    const net = fakeFetch(BYTES);
    const loaded = await loadRemoteSource(PIN, { fetchImpl: net.impl, caches: null });
    expect(loaded.origin).toBe("network");
    expect(loaded.notes.join(" ")).toMatch(/browser cache is unavailable/);
  });

  it("downloads anyway when the cache cannot be opened (a throttled or blocked store)", async () => {
    const store = fakeCaches();
    store.fail.open = "QuotaExceededError: cache storage is full";
    const net = fakeFetch(BYTES);
    const loaded = await loadRemoteSource(PIN, { fetchImpl: net.impl, caches: store.storage });
    expect(loaded.origin).toBe("network");
    expect(loaded.notes.join(" ")).toMatch(/could not be opened .*QuotaExceededError/);
  });

  it("downloads anyway when the cache cannot be written, and the run still has its bytes", async () => {
    const store = fakeCaches();
    store.fail.put = "QuotaExceededError: no space left";
    const net = fakeFetch(BYTES);
    const loaded = await loadRemoteSource(PIN, { fetchImpl: net.impl, caches: store.storage });
    expect(loaded.origin).toBe("network");
    expect(md5Hex(loaded.bytes)).toBe(PIN.md5);
    expect(loaded.notes.join(" ")).toMatch(/could not store .*next load downloads it again/);
  });
});

describe("a download that never arrives", () => {
  it("names the file and the URL when the request itself fails", async () => {
    const net = fakeFetch(BYTES, { fail: "network down" });
    const failure = await loadRemoteSource(PIN, { fetchImpl: net.impl, caches: fakeCaches().storage }).then(
      () => null,
      (err: unknown) => err as RemoteSourceError,
    );
    expect(failure!.code).toBe("network");
    expect(failure!.message).toContain("2026.11.16.1.parquet");
    expect(failure!.message).toContain(URL);
    expect(failure!.message).toContain("network down");
  });

  it("names the HTTP status (the terminology server's 403 for a disallowed origin)", async () => {
    const net = fakeFetch(BYTES, { status: 403 });
    const failure = await loadRemoteSource(PIN, { fetchImpl: net.impl, caches: fakeCaches().storage }).then(
      () => null,
      (err: unknown) => err as RemoteSourceError,
    );
    expect(failure!.code).toBe("network");
    expect(failure!.message).toContain("HTTP 403");
    expect(failure!.message).toContain(URL);
  });
});

describe("the progress line", () => {
  it("says how much of how much, in decimal units", () => {
    expect(downloadingLine("omop_concept_map", { received: 12_300_000, total: 26_997_271 })).toBe("Downloading omop_concept_map · 12.3 of 27.0 MB");
    expect(downloadingLine("omop_concept_map", { received: 0, total: 26_997_271 })).toBe("Downloading omop_concept_map · 0.0 of 27.0 MB");
    expect(downloadingLine("small", { received: 512, total: 2048 })).toBe("Downloading small · 0.5 of 2.0 kB");
  });

  it("does NOT invent a total when the response did not state one", () => {
    expect(downloadingLine("omop_concept_map", { received: 12_300_000, total: null })).toBe("Downloading omop_concept_map · 12.3 MB");
    expect(downloadingLine("omop_concept_map", { received: 12_300_000, total: null })).not.toMatch(/of |%/);
  });
});
