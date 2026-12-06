/**
 * The BUILT-TABLE cache (owner batch 8, item C): the bytes of a session table the engine had to COMPUTE,
 * kept so a later session does not compute it again.
 *
 * What is pinned here, and why each one is a bug if it regresses — this cache's only unacceptable failure
 * is a HIT THAT ANSWERS SOMETHING ELSE, so most of this file is about refusing a hit:
 *
 *  - the key folds every input of the answer (signature, dataset, every declared source pin, the engine
 *    build, the label, and BUILD_VERSION): changing any ONE of them is a different key, i.e. a miss;
 *  - a hit is VERIFIED: the stored md5 against the bytes, and a damaged entry is dropped, not used;
 *  - the row count is part of the entry, so the caller's re-count can compare (a mismatch drops both);
 *  - a cache that cannot be opened, read or written is a NOTE on a successful run, never silence and
 *    never a failure of the run;
 *  - a view that reads the dataset may not be cached with no dataset identity (the stale-answer case a
 *    cache is most likely to get wrong);
 *  - the version constant is in every key, so a bump abandons every entry.
 *
 * `caches` is injected, so every path is exercisable in node.
 */

import { describe, expect, it } from "vitest";
import {
  BUILT_TABLE_CACHE,
  BUILT_TABLE_VERSION,
  builtTableCacheKey,
  builtTableFileName,
  builtTableHitLine,
  builtTableIdentityText,
  evictBuiltTable,
  loadBuiltTable,
  mayCacheBuiltTable,
  rowCountMismatch,
  storeBuiltTable,
  verifyBuiltTableBytes,
  type BuiltTableIdentity,
  type TableCacheLike,
  type TableCacheStorageLike,
} from "../../../shared/compose/tableCache";
import { md5Hex } from "../../../shared/compose/md5";

const IDENTITY: BuiltTableIdentity = {
  label: "dataset_conceptmap",
  signature: "SELECT * FROM x\u0000SELECT 1",
  dataset: "1".repeat(32),
  sources: [{ url: "https://example.test/map.parquet", release: "2026.11.16.1", md5: "a".repeat(32) }],
  engine: "abc123‖0.0.28",
};

function bytes(length = 900, seed = 0): Uint8Array {
  const out = new Uint8Array(length);
  for (let i = 0; i < length; i += 1) out[i] = (i * 31 + seed) & 0xff;
  return out;
}

/** A Cache API over stored Responses — headers included, because the row count and md5 live there. */
function fakeCaches(): {
  storage: TableCacheStorageLike;
  responses: Map<string, Response>;
  opens: string[];
  deleted: string[];
  fail: { open?: string; match?: string; put?: string };
} {
  const responses = new Map<string, Response>();
  const opens: string[] = [];
  const deleted: string[] = [];
  const fail: { open?: string; match?: string; put?: string } = {};
  const cache: TableCacheLike = {
    async match(key) {
      if (fail.match) throw new Error(fail.match);
      const stored = responses.get(key);
      // A Response body can be read once, so hand out a fresh copy of the stored bytes and headers.
      if (!stored) return undefined;
      return stored.clone();
    },
    async put(key, response) {
      if (fail.put) throw new Error(fail.put);
      responses.set(key, response.clone());
    },
    async delete(key) {
      deleted.push(key);
      return responses.delete(key);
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
    responses,
    opens,
    deleted,
    fail,
  };
}

describe("the key: every input of the answer, and nothing else", () => {
  it("changes when ANY input changes — signature, dataset, a source pin, the engine build, the label", () => {
    const key = builtTableCacheKey(IDENTITY);
    expect(builtTableCacheKey({ ...IDENTITY, label: "omop_conceptmap" })).not.toBe(key);
    expect(builtTableCacheKey({ ...IDENTITY, signature: `${IDENTITY.signature} ` })).not.toBe(key);
    expect(builtTableCacheKey({ ...IDENTITY, dataset: "2".repeat(32) })).not.toBe(key);
    expect(builtTableCacheKey({ ...IDENTITY, engine: "def456‖0.0.28" })).not.toBe(key);
    expect(
      builtTableCacheKey({ ...IDENTITY, sources: [{ ...IDENTITY.sources[0], release: "2026.12.01.1" }] }),
    ).not.toBe(key);
    expect(
      builtTableCacheKey({ ...IDENTITY, sources: [{ ...IDENTITY.sources[0], md5: "b".repeat(32) }] }),
    ).not.toBe(key);
  });

  it("carries the label (an inspector can read the store) and the BUILD_VERSION (a bump abandons every entry)", () => {
    const key = builtTableCacheKey(IDENTITY);
    expect(key).toContain(encodeURIComponent("dataset_conceptmap"));
    expect(key).toContain(`v=${BUILT_TABLE_VERSION}`);
    // The version is IN the identity text, not merely in the query string, so it cannot be dropped by
    // one call site: a key computed from the text changes with it.
    expect(builtTableIdentityText(IDENTITY)).toContain(`v=${BUILT_TABLE_VERSION}`);
  });

  it("is stable across calls (a key that drifted would never hit) and names one file per identity", () => {
    expect(builtTableCacheKey(IDENTITY)).toBe(builtTableCacheKey({ ...IDENTITY, sources: [...IDENTITY.sources] }));
    expect(builtTableFileName(IDENTITY)).toMatch(/^built_[0-9a-f]{16}\.parquet$/);
    expect(builtTableFileName(IDENTITY)).not.toBe(builtTableFileName({ ...IDENTITY, dataset: "3".repeat(32) }));
  });

  it("uses its own store, not the remote sources' one", () => {
    const fake = fakeCaches();
    return loadBuiltTable(IDENTITY, { caches: fake.storage }).then(() => {
      expect(fake.opens).toEqual([BUILT_TABLE_CACHE]);
    });
  });
});

describe("what may be cached", () => {
  it("refuses a view that reads the dataset when the run staged none (the stale-answer case)", () => {
    const gate = mayCacheBuiltTable({ ...IDENTITY, dataset: "" }, { needsDataset: true });
    expect(gate.ok).toBe(false);
    expect(gate.ok === false && gate.why).toContain("dataset");
  });

  it("allows the same view once the dataset has an identity", () => {
    expect(mayCacheBuiltTable(IDENTITY, { needsDataset: true }).ok).toBe(true);
  });

  it("refuses a view that reads the session's MeasureReports", () => {
    const gate = mayCacheBuiltTable(IDENTITY, { needsDataset: false, readsSessionState: true });
    expect(gate.ok).toBe(false);
  });
});

describe("a hit is verified before it is used", () => {
  it("returns the bytes, the stored row count and their own md5", async () => {
    const fake = fakeCaches();
    const raw = bytes();
    const stored = await storeBuiltTable(IDENTITY, { bytes: raw, rows: 108_690, md5: md5Hex(raw) }, { caches: fake.storage });
    expect(stored).toEqual([]);
    const lookup = await loadBuiltTable(IDENTITY, { caches: fake.storage });
    expect(lookup.hit).toBe(true);
    if (!lookup.hit) return;
    expect(lookup.entry.rows).toBe(108_690);
    expect(lookup.entry.md5).toBe(md5Hex(raw));
    expect(Array.from(lookup.entry.bytes)).toEqual(Array.from(raw));
    expect(lookup.notes).toEqual([]);
  });

  it("drops an entry whose bytes hash to something else, and reports it", async () => {
    const fake = fakeCaches();
    const raw = bytes();
    await storeBuiltTable(IDENTITY, { bytes: raw, rows: 10, md5: md5Hex(raw) }, { caches: fake.storage });
    // Corrupt the stored body, keep the headers: exactly what a damaged cache entry looks like.
    const key = builtTableCacheKey(IDENTITY);
    const original = fake.responses.get(key)!;
    const headers = new Headers(original.headers);
    fake.responses.set(key, new Response(bytes(300, 7) as unknown as BodyInit, { headers }));
    const lookup = await loadBuiltTable(IDENTITY, { caches: fake.storage });
    expect(lookup.hit).toBe(false);
    expect(lookup.notes.join(" ")).toContain("dropped");
    expect(fake.deleted).toEqual([key]);
    expect(fake.responses.has(key)).toBe(false);
  });

  it("refuses an entry whose row count is not a count", async () => {
    const fake = fakeCaches();
    const raw = bytes();
    const key = builtTableCacheKey(IDENTITY);
    fake.responses.set(
      key,
      new Response(raw as unknown as BodyInit, {
        headers: { "x-fhir4ds-md5": md5Hex(raw), "x-fhir4ds-rows": "not a number" },
      }),
    );
    const lookup = await loadBuiltTable(IDENTITY, { caches: fake.storage });
    expect(lookup.hit).toBe(false);
  });

  it("verifies bytes independently of the cache: md5 mismatch, empty bytes and a bad count are all refused", () => {
    const raw = bytes();
    expect(verifyBuiltTableBytes(raw, { md5: md5Hex(raw), rows: 1 }).ok).toBe(true);
    expect(verifyBuiltTableBytes(raw, { md5: "0".repeat(32), rows: 1 }).ok).toBe(false);
    expect(verifyBuiltTableBytes(new Uint8Array(0), { md5: md5Hex(new Uint8Array(0)), rows: 0 }).ok).toBe(false);
    expect(verifyBuiltTableBytes(raw, { md5: md5Hex(raw), rows: Number.NaN }).ok).toBe(false);
  });

  it("a row-count mismatch names both counts (the caller drops the entry and rebuilds)", () => {
    expect(rowCountMismatch(108_690, 108_688)).toBe(
      "the entry's rows (108,690) are not the rows the rebuilt table has (108,688)",
    );
  });
});

describe("a cache that merely does not work is a NOTE, never a failure", () => {
  it("no Cache API at all: a miss with a reason, and a store that says so", async () => {
    const lookup = await loadBuiltTable(IDENTITY, { caches: null });
    expect(lookup.hit).toBe(false);
    expect(lookup.notes.join(" ")).toContain("unavailable");
    const stored = await storeBuiltTable(IDENTITY, { bytes: bytes(), rows: 1, md5: md5Hex(bytes()) }, { caches: null });
    expect(stored.join(" ")).toContain("unavailable");
  });

  it("an open that throws, a match that throws, an unreadable body and a refused write", async () => {
    const opening = fakeCaches();
    opening.fail.open = "no storage for you";
    expect((await loadBuiltTable(IDENTITY, { caches: opening.storage })).hit).toBe(false);

    const matching = fakeCaches();
    matching.fail.match = "match exploded";
    const missMatch = await loadBuiltTable(IDENTITY, { caches: matching.storage });
    expect(missMatch.hit).toBe(false);
    expect(missMatch.notes.join(" ")).toContain("could not be read");

    const unreadable = fakeCaches();
    unreadable.responses.set(builtTableCacheKey(IDENTITY), {
      arrayBuffer: async () => Promise.reject(new Error("half written")),
      headers: new Headers(),
    } as unknown as Response);
    const missRead = await loadBuiltTable(IDENTITY, { caches: unreadable.storage });
    expect(missRead.hit).toBe(false);
    expect(missRead.notes.join(" ")).toContain("could not be read");

    const refusing = fakeCaches();
    refusing.fail.put = "quota";
    const notes = await storeBuiltTable(IDENTITY, { bytes: bytes(), rows: 1, md5: md5Hex(bytes()) }, { caches: refusing.storage });
    expect(notes.join(" ")).toContain("could not be cached");
  });

  it("evicts by key and says why", async () => {
    const fake = fakeCaches();
    const raw = bytes();
    await storeBuiltTable(IDENTITY, { bytes: raw, rows: 4, md5: md5Hex(raw) }, { caches: fake.storage });
    const notes = await evictBuiltTable(IDENTITY, { caches: fake.storage, why: "rows changed" });
    expect(notes.join(" ")).toContain("rows changed");
    expect(fake.responses.size).toBe(0);
  });
});

describe("the run's line", () => {
  it("says the table came from the cache, and how long rebuilding it from bytes took", () => {
    expect(builtTableHitLine("dataset_conceptmap", 108_690, 210)).toBe(
      "Held dataset_conceptmap (108,690 rows) as a session table — from cache (built table) in 0.2 s; later runs of this session read the table",
    );
  });
});
