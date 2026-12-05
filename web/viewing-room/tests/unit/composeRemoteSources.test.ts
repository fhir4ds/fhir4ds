/**
 * A declared remote file, read ONCE per session into a table (owner, 2026-12-04: "im getting 0 rows from any
 * of the omop views/queries. it is also very slow to execute each one").
 *
 * Why this exists: `read_parquet('<url>')` inside a view is a LAZY read, so every run of every dependent
 * node re-downloaded the OMOP concept map — 27 MB, four runs, measured. The app materialises the declared
 * file once per session and the run's SQL NAMES the table it read; these tests are the reducer contract:
 *
 *  - only DECLARED URLs are replaced, and only in the `read_parquet('<url>')` form;
 *  - a form we cannot point at the session's copy STOPS the run (never a silent re-read per run);
 *  - the file is materialised once, and every later run says it REUSED it;
 *  - a failed materialisation is a typed failure naming the file and the node — never an empty table;
 *  - without the hook (the viewing room, whose R23 measurement chose the lazy read) nothing changes.
 */

import { describe, expect, it } from "vitest";
import type { ComposeDocument } from "../../../shared/compose/composeDocument";
import {
  substituteRemoteReads,
  unsubstitutedRemoteReads,
  type RemoteSourceInput,
} from "../../../shared/compose/composeSteps";
import { remoteSourceLine } from "../../../shared/compose/composeReport";
import { Harness, FIXTURE_DOCUMENT, clone, type RunOptions } from "./composeTestKit";

const URL = "https://example.test/concept-map/2026.11.16.1.parquet";
const OTHER = "https://example.test/another.parquet";
const TABLE = "__cr_remote_2026_11_16_1_parquet_ab12";

/** The fixture's entry Query, reading the map as well as its views. */
function documentReading(url = URL): ComposeDocument {
  const doc = clone(FIXTURE_DOCUMENT);
  const entry = doc.nodes.at(-1)!;
  if (entry.kind !== "query") throw new Error("the fixture's last node must be a Query");
  entry.sql = `SELECT s.patient_id, m.concept_id FROM summary s LEFT JOIN read_parquet('${url}') m ON m.concept_code = s.patient_id`;
  doc.sources = [
    { url, release: "2026.11.16.1", md5: "be0e4f71defd4840575c0a7f58c3e516", row_count: 3345294, size_bytes: 26997271, used_by: [entry.label] },
  ];
  return doc;
}

/** The app's hook, counting calls and remembering what it holds (one table per URL). */
function app(): { remote: RemoteSourceInput; calls: string[] } {
  const calls: string[] = [];
  return {
    calls,
    remote: {
      declared: [],
      materialise: async () => {
        calls.push(TABLE);
        return { table: TABLE, status: calls.length === 1 ? ("materialised" as const) : ("reused" as const), rows: 33 };
      },
    },
  };
}

/** The document's declaration, plus the hook — what the worker hands the reducer. */
function hooked(doc: ComposeDocument, hook: RemoteSourceInput, opts: RunOptions = {}): RunOptions {
  return { ...opts, remote: { declared: doc.sources ?? [], materialise: hook.materialise } };
}

describe("substituteRemoteReads", () => {
  it("replaces the DECLARED url's read_parquet call with the table that holds it, quoted", () => {
    const sql = `SELECT * FROM read_parquet('${URL}') AS m`;
    expect(substituteRemoteReads(sql, new Map([[URL, TABLE]]))).toBe(`SELECT * FROM "${TABLE}" AS m`);
    // Whitespace inside the call is the same call.
    expect(substituteRemoteReads(`SELECT * FROM read_parquet( '${URL}' )`, new Map([[URL, TABLE]]))).toBe(
      `SELECT * FROM "${TABLE}"`,
    );
  });

  it("leaves every other URL — declared or not — exactly as written", () => {
    const sql = `SELECT * FROM read_parquet('${OTHER}')`;
    expect(substituteRemoteReads(sql, new Map([[URL, TABLE]]))).toBe(sql);
    expect(substituteRemoteReads(sql, new Map())).toBe(sql);
  });

  it("names what it could NOT replace, so the run can refuse instead of re-reading the file", () => {
    // Another reader form: the app cannot point this at the session's copy.
    const sql = `SELECT * FROM parquet_scan('${URL}')`;
    expect(unsubstitutedRemoteReads(substituteRemoteReads(sql, new Map([[URL, TABLE]])), [URL])).toEqual([URL]);
  });
});

describe("a run over a document that declares a remote source", () => {
  it("materialises the file once, runs SQL that names the table, and reports what it did", async () => {
    const doc = documentReading();
    const h = new Harness();
    const hook = app();
    h.engine.materialised.add(TABLE);

    const first = await h.run(doc, "execute", hooked(doc, hook.remote));
    expect(first.ok).toBe(true);
    expect(first.steps.execute.status).toBe("ok");
    expect(hook.calls).toEqual([TABLE]);
    // The SQL the engine ran names the TABLE — the SQL tab shows what ran, not the authored URL.
    expect(h.engine.log.at(-1)).toContain(`"${TABLE}"`);
    expect(h.engine.log.at(-1)).not.toContain(URL);
    expect(first.sql).toContain(`"${TABLE}"`);
    expect(first.sql).not.toContain(URL);
    expect(first.sources).toEqual([
      {
        url: URL,
        table: TABLE,
        status: "materialised",
        origin: undefined,
        note: undefined,
        release: "2026.11.16.1",
        size_bytes: 26997271,
        rows: 33,
        labels: [FIXTURE_DOCUMENT.nodes.at(-1)!.label],
      },
    ]);
    // Nothing was diagnosed: this is a step of the run, not a problem with it.
    expect(first.diagnostics.filter((d) => d.severity === "error")).toEqual([]);

    // A SECOND run of the same session reuses the copy — the app says "reused", and nothing is read again
    // (the worker's `materialiseRemoteSource` only copies the file when it is not already held).
    const second = await h.run(doc, "execute", hooked(doc, hook.remote));
    expect(second.ok).toBe(true);
    expect(hook.calls).toEqual([TABLE, TABLE]);
    expect(second.sources?.[0].status).toBe("reused");
    expect(second.sql).toContain(`"${TABLE}"`);
  });

  it("says the session's copy was reused in the words the owner asked for", () => {
    expect(
      remoteSourceLine({ labels: ["omop_conceptmap"], release: "2026.11.16.1", size_bytes: 26997271, status: "reused" }),
    ).toBe("Loaded remote source omop_conceptmap (2026.11.16.1, 27.0 MB) — reused for this session");
    expect(
      remoteSourceLine({ labels: ["omop_conceptmap"], release: "2026.11.16.1", size_bytes: 26997271, status: "materialised", origin: "network" }),
    ).toContain("from network");
  });

  /**
   * Owner, 2026-12-05: the app downloads a declared file itself (fetch → verify → cache → table), so the
   * report must say whether these bytes came from the browser cache or from the network — and a cache
   * that merely did not work must be visible on the line, never silent.
   */
  it("says whether the bytes came from the browser cache or the network, and repeats what the cache could not do", () => {
    const base = { labels: ["omop_conceptmap"], release: "2026.11.16.1", size_bytes: 26997271, status: "materialised" as const };
    expect(remoteSourceLine({ ...base, origin: "cache" })).toBe(
      "Loaded remote source omop_conceptmap (2026.11.16.1, 27.0 MB) — from cache (verified against the pin), and later runs of this session reuse it",
    );
    expect(remoteSourceLine({ ...base, origin: "network" })).toBe(
      "Loaded remote source omop_conceptmap (2026.11.16.1, 27.0 MB) — from network (verified against the pin), and later runs of this session reuse it",
    );
    expect(
      remoteSourceLine({ ...base, origin: "network", note: "the browser cache is unavailable in this context, so this file is downloaded on every load" }),
    ).toContain("· the browser cache is unavailable in this context");
  });

  it("does NOT materialise a declared file this run does not read", async () => {
    const doc = documentReading();
    const hook = app();
    const h = new Harness();
    // The document declares the map, but this run is for a View that reads only the resource table.
    const patients = doc.nodes.find((n) => n.label === "patients")!;
    const env = await h.run(doc, "execute", hooked(doc, hook.remote, { node: patients, target: { kind: "view", index: 0 } }));
    expect(env.ok).toBe(true);
    expect(hook.calls).toEqual([]);
    expect(env.sources).toBeUndefined();
  });

  it("stops the run, naming the file and the node, when the file cannot be read", async () => {
    const doc = documentReading();
    const h = new Harness();
    const env = await h.run(doc, "execute", hooked(doc, { declared: [], materialise: async () => Promise.reject(new Error("HTTP 403 Forbidden")) }));
    expect(env.ok).toBe(false);
    expect(env.steps.execute.status).toBe("not_run");
    // Nothing was executed against a partial map.
    expect(h.engine.log.some((sql) => sql.includes("read_parquet") || sql.includes(TABLE))).toBe(false);
    const error = env.diagnostics.find((d) => d.code === "compose_remote_read_failed");
    expect(error?.message).toContain(URL);
    expect(error?.message).toContain("HTTP 403 Forbidden");
    // The node that READS the file, and the run that stopped — never a bare "something failed".
    expect(error?.message).toContain(`"${doc.nodes.at(-1)!.label}" reads the remote file`);
    expect(error?.message).toContain(`so "${doc.nodes.at(-1)!.label}" stops`);
  });

  it("refuses a reader form it cannot point at the session's copy", async () => {
    const doc = documentReading();
    const entry = doc.nodes.at(-1)!;
    if (entry.kind !== "query") throw new Error("fixture");
    entry.sql = `SELECT * FROM parquet_scan('${URL}')`;
    const env = await new Harness().run(doc, "execute", hooked(doc, app().remote));
    expect(env.ok).toBe(false);
    expect(env.diagnostics.some((d) => d.code === "compose_remote_read_unsupported" && d.message.includes(URL))).toBe(true);
  });

  it("changes nothing when the app has no hook: the SQL runs verbatim (the viewing room's measured choice)", async () => {
    const doc = documentReading();
    const h = new Harness();
    const env = await h.run(doc, "execute");
    expect(env.ok).toBe(false); // the fake engine has no such table — it really did run the URL
    expect(h.engine.log.at(-1)).toContain(`read_parquet('${URL}')`);
    expect(env.sources).toBeUndefined();
  });
});
