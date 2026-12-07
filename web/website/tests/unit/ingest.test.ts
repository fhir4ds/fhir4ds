import { describe, expect, it, vi } from "vitest";
import {
  buildInsertSql,
  classifyIngestBody,
  createResourceInsertBatcher,
  DEFAULT_INSERT_BATCH_SIZE,
  IngestBodyError,
  ingestBulkPublishUrl,
  MAX_MANIFEST_DEPTH,
  publisherFromUrl,
  RESOURCES_INSERT_COLUMNS,
  resolveUrl,
  type ResourceRow,
} from "../../src/components/BulkPublishDemo/lib/ingest";

const ORIGIN = "https://demo.test";

function ndjson(rows: object[]): string {
  return rows.map((r) => JSON.stringify(r)).join("\n") + "\n";
}

const slotRow = (i: number) => ({ resourceType: "Slot", id: `slot-${i}`, status: "free" });

/** A DuckDB connection stand-in: records executes instead of running them. */
function fakeConnection() {
  /** One entry per executed statement, in order. */
  const statements: Array<{ sql: string; params: unknown[]; batch: number }> = [];
  const prepares: string[] = [];
  let closed = 0;
  return {
    statements,
    prepares,
    get closed() {
      return closed;
    },
    async prepare(sql: string) {
      prepares.push(sql);
      return {
        async query(...params: unknown[]) {
          statements.push({ sql, params, batch: params.length / 5 });
        },
        async close() {
          closed += 1;
        },
      };
    },
  };
}

/** A `fetchText` stand-in over an in-memory URL → body map. */
function fakeFetch(bodies: Record<string, string>) {
  const calls: string[] = [];
  const fetchText = vi.fn(async (url: string) => {
    calls.push(url);
    const body = bodies[url];
    if (body === undefined) throw new Error(`404 ${url}`);
    return body;
  });
  return { fetchText, calls };
}

// ---------------------------------------------------------------------------
// Defect 1: content-based classification
// ---------------------------------------------------------------------------

describe("classifyIngestBody", () => {
  it("reads an NDJSON feed as data", () => {
    const body = classifyIngestBody(ndjson([slotRow(0), slotRow(1)]));
    expect(body.kind).toBe("data");
    if (body.kind !== "data") throw new Error("unreachable");
    expect(body.lines).toHaveLength(2);
    expect(JSON.parse(body.lines[0]).id).toBe("slot-0");
  });

  it("reads a manifest as a manifest", () => {
    const body = classifyIngestBody(
      JSON.stringify({ transactionTime: "2026-12-01T00:00:00Z", output: [{ type: "Slot", url: "/s.ndjson" }] }),
    );
    expect(body.kind).toBe("manifest");
    if (body.kind !== "manifest") throw new Error("unreachable");
    expect(body.manifest.output).toHaveLength(1);
  });

  it("treats a JSON object without an output array as data, not as a manifest", () => {
    expect(classifyIngestBody(JSON.stringify({ resourceType: "OperationOutcome" })).kind).toBe("data");
    expect(classifyIngestBody(JSON.stringify({ output: "not-an-array" })).kind).toBe("data");
    expect(classifyIngestBody(JSON.stringify([{ output: [] }])).kind).toBe("data");
  });

  it("treats malformed JSON as data instead of throwing", () => {
    // The first line parses, the rest is junk: the row reader skips junk lines.
    const body = classifyIngestBody(`${JSON.stringify(slotRow(0))}\n{not json`);
    expect(body.kind).toBe("data");
    if (body.kind !== "data") throw new Error("unreachable");
    expect(body.lines).toHaveLength(2);
  });

  it("rejects an HTML document with an actionable error", () => {
    expect(() => classifyIngestBody("<!DOCTYPE html><html></html>", "/$bulk-publish")).toThrow(
      IngestBodyError,
    );
    expect(() => classifyIngestBody("<html></html>")).toThrow(/HTML document/);
    expect(() => classifyIngestBody("<html></html>", "/$bulk-publish")).toThrow(/\$bulk-publish/);
  });

  it("skips blank lines", () => {
    const body = classifyIngestBody(`\n${JSON.stringify(slotRow(0))}\n\n`);
    expect(body.kind).toBe("data");
    if (body.kind !== "data") throw new Error("unreachable");
    expect(body.lines).toHaveLength(1);
  });
});

describe("resolveUrl / publisherFromUrl", () => {
  it("resolves relative output URLs against the page origin", () => {
    expect(resolveUrl("/publishers/allina/output/Slot.ndjson", "/$bulk-publish", ORIGIN)).toBe(
      `${ORIGIN}/publishers/allina/output/Slot.ndjson`,
    );
    expect(resolveUrl("https://x.test/a", "/$bulk-publish", ORIGIN)).toBe("https://x.test/a");
  });

  it("prefers the /publishers/<id>/ convention and falls back to the hostname", () => {
    expect(publisherFromUrl(`${ORIGIN}/publishers/allina/$bulk-publish`)).toBe("allina");
    expect(publisherFromUrl("https://raw.githubusercontent.com/culby/x/master/$bulk-publish")).toBe("culby");
    expect(publisherFromUrl("https://www.cvs.com/api/$bulk-publish")).toBe("cvs");
    expect(publisherFromUrl("/$bulk-publish")).toBeNull();
  });
});

describe("ingestBulkPublishUrl", () => {
  const publisherManifest = `${ORIGIN}/publishers/fixtureco/$bulk-publish`;
  // A publisher whose DATA lives under a `$bulk-publish`-named directory: the
  // URL sniff used to parse this NDJSON as a manifest.
  const dataUrl = `${ORIGIN}/publishers/fixtureco/$bulk-publish-output/Slot.part0.ndjson`;

  it("ingests a data file whose URL contains $bulk-publish as data", async () => {
    const conn = fakeConnection();
    const batcher = createResourceInsertBatcher(conn, 100);
    const { fetchText, calls } = fakeFetch({
      [publisherManifest]: JSON.stringify({ output: [{ type: "Slot", url: dataUrl }] }),
      [dataUrl]: ndjson([slotRow(0), slotRow(1), slotRow(2)]),
    });

    const stats = await ingestBulkPublishUrl(publisherManifest, { fetchText, batcher, origin: ORIGIN });
    await batcher.flush();

    expect(stats).toEqual({ rows: 3, manifests: 1 });
    expect(calls).toEqual([publisherManifest, dataUrl]);
    // One fetch per URL: the body used for classification is the body ingested.
    expect(new Set(calls).size).toBe(calls.length);
    expect(conn.statements).toHaveLength(1);
    expect(conn.statements[0].params).toEqual([
      "slot-0", "Slot", JSON.stringify(slotRow(0)), null, "fixtureco",
      "slot-1", "Slot", JSON.stringify(slotRow(1)), null, "fixtureco",
      "slot-2", "Slot", JSON.stringify(slotRow(2)), null, "fixtureco",
    ]);
  });

  it("recurses into entries typed BulkPublishManifest", async () => {
    const conn = fakeConnection();
    const batcher = createResourceInsertBatcher(conn);
    const aggregate = `${ORIGIN}/aggregate/$bulk-publish`;
    const { fetchText } = fakeFetch({
      [aggregate]: JSON.stringify({ output: [{ type: "BulkPublishManifest", url: publisherManifest }] }),
      [publisherManifest]: JSON.stringify({ output: [{ type: "Slot", url: dataUrl }] }),
      [dataUrl]: ndjson([slotRow(0)]),
    });

    const stats = await ingestBulkPublishUrl(aggregate, { fetchText, batcher, origin: ORIGIN });
    await batcher.flush();

    expect(stats).toEqual({ rows: 1, manifests: 2 });
    expect(batcher.rowCount).toBe(1);
  });

  it("classifies by content, so a data body at a manifest-typed URL is ingested", async () => {
    const conn = fakeConnection();
    const batcher = createResourceInsertBatcher(conn);
    const { fetchText } = fakeFetch({
      [publisherManifest]: JSON.stringify({ output: [{ type: "BulkPublishManifest", url: dataUrl }] }),
      [dataUrl]: ndjson([slotRow(0), slotRow(1)]),
    });

    const stats = await ingestBulkPublishUrl(publisherManifest, { fetchText, batcher, origin: ORIGIN });
    await batcher.flush();

    expect(stats.rows).toBe(2);
  });

  it("stops a self-referential manifest at the depth guard", async () => {
    const conn = fakeConnection();
    const batcher = createResourceInsertBatcher(conn);
    const loop = `${ORIGIN}/loop/$bulk-publish`;
    const { fetchText } = fakeFetch({
      [loop]: JSON.stringify({ output: [{ type: "BulkPublishManifest", url: loop }] }),
    });

    await expect(ingestBulkPublishUrl(loop, { fetchText, batcher, origin: ORIGIN })).rejects.toThrow(
      /nested more than 8 levels deep/,
    );
    expect(MAX_MANIFEST_DEPTH).toBe(8);
  });

  it("skips entries outside any publisher instead of crashing", async () => {
    const conn = fakeConnection();
    const batcher = createResourceInsertBatcher(conn);
    const relativeManifest = "/$bulk-publish";
    const { fetchText } = fakeFetch({
      [relativeManifest]: JSON.stringify({ output: [{ type: "Slot", url: `${ORIGIN}/loose/Slot.ndjson` }] }),
      [`${ORIGIN}/loose/Slot.ndjson`]: ndjson([slotRow(0)]),
    });
    const warn = vi.spyOn(console, "warn").mockImplementation(() => {});
    const publisherForUrl = () => null;

    const stats = await ingestBulkPublishUrl(relativeManifest, {
      fetchText,
      batcher,
      origin: ORIGIN,
      publisherForUrl,
    });
    await batcher.flush();

    expect(stats.rows).toBe(0);
    expect(batcher.rowCount).toBe(0);
    expect(warn).toHaveBeenCalled();
    warn.mockRestore();
  });

  it("reports typed counts and publisher progress", async () => {
    const conn = fakeConnection();
    const batcher = createResourceInsertBatcher(conn);
    const { fetchText } = fakeFetch({
      [publisherManifest]: JSON.stringify({
        output: [
          { type: "Slot", url: dataUrl },
          { type: "Location", url: `${ORIGIN}/publishers/fixtureco/$bulk-publish-output/Location.ndjson` },
        ],
      }),
      [dataUrl]: ndjson([slotRow(0), slotRow(1)]),
      [`${ORIGIN}/publishers/fixtureco/$bulk-publish-output/Location.ndjson`]: ndjson([
        { resourceType: "Location", id: "loc-0", address: { city: "Minneapolis" } },
      ]),
    });
    const progress: unknown[] = [];

    await ingestBulkPublishUrl(publisherManifest, {
      fetchText,
      batcher,
      origin: ORIGIN,
      onProgress: (p) => progress.push(p),
    });
    await batcher.flush();

    expect(progress).toEqual([
      { phase: "start", publisher: "fixtureco" },
      { phase: "resource", publisher: "fixtureco", resourceType: "Slot", count: 2 },
      { phase: "resource", publisher: "fixtureco", resourceType: "Location", count: 1 },
      { phase: "publisher_done", publisher: "fixtureco" },
    ]);
  });

  it("attributes patient_ref from subject/patient and Patient ids", async () => {
    const conn = fakeConnection();
    const batcher = createResourceInsertBatcher(conn);
    const { fetchText } = fakeFetch({
      [publisherManifest]: JSON.stringify({ output: [{ type: "Observation", url: dataUrl }] }),
      [dataUrl]: ndjson([
        { resourceType: "Observation", id: "o1", subject: { reference: "Patient/p1" } },
        { resourceType: "Observation", id: "o2", subject: { reference: "urn:uuid:p2" } },
        { resourceType: "Patient", id: "p3" },
      ]),
    });

    await ingestBulkPublishUrl(publisherManifest, { fetchText, batcher, origin: ORIGIN });
    await batcher.flush();

    const params = conn.statements[0].params;
    // `urn:uuid:p2` keeps its urn form: patient_ref only strips a Patient/
    // prefix or an absolute reference path, matching the table's existing
    // semantics.
    expect([params[3], params[8], params[13]]).toEqual(["p1", "urn:uuid:p2", "p3"]);
  });
});

// ---------------------------------------------------------------------------
// Defect 2: batched inserts
// ---------------------------------------------------------------------------

function rows(n: number): ResourceRow[] {
  return Array.from({ length: n }, (_, i) => ({
    id: `slot-${i}`,
    resourceType: "Slot",
    resource: JSON.stringify(slotRow(i)),
    patientRef: null,
    publisher: "fixtureco",
  }));
}

describe("createResourceInsertBatcher", () => {
  it("issues one statement per batch and inserts every row", async () => {
    const conn = fakeConnection();
    const batcher = createResourceInsertBatcher(conn, 250);

    for (const row of rows(1000)) await batcher.add(row);
    await batcher.flush();

    expect(batcher.batchSize).toBe(250);
    expect(batcher.rowCount).toBe(1000);
    expect(batcher.statementCount).toBe(4);
    expect(conn.statements).toHaveLength(4);
    // Full batches share one prepared INSERT rather than re-preparing.
    expect(conn.prepares).toHaveLength(1);

    // Every statement carries exactly its batch's rows, in order, five params each.
    for (const [i, statement] of conn.statements.entries()) {
      expect(statement.params).toHaveLength(250 * 5);
      expect(statement.params[0]).toBe(`slot-${i * 250}`);
      expect(statement.params[5]).toBe(`slot-${i * 250 + 1}`);
    }
    const allIds = conn.statements.flatMap((s) => s.params.filter((_, j) => j % 5 === 0));
    expect(allIds).toEqual(rows(1000).map((r) => r.id));
  });

  it("flushes a partial final batch on flush()", async () => {
    const conn = fakeConnection();
    const batcher = createResourceInsertBatcher(conn, 300);

    for (const row of rows(700)) await batcher.add(row);
    expect(batcher.statementCount).toBe(2); // 600 rows already flushed
    await batcher.flush();
    expect(batcher.statementCount).toBe(3);

    expect(conn.statements.map((s) => s.params.length / 5)).toEqual([300, 300, 100]);
    // Two shapes were prepared: the full batch and the remainder.
    expect(conn.prepares).toHaveLength(2);
  });

  it("closes every prepared statement on close()", async () => {
    const conn = fakeConnection();
    const batcher = createResourceInsertBatcher(conn, 2);
    for (const row of rows(3)) await batcher.add(row);
    await batcher.flush();
    await batcher.close();

    expect(conn.prepares).toHaveLength(2);
    expect(conn.closed).toBe(2);
  });

  it("is a no-op when nothing is queued", async () => {
    const conn = fakeConnection();
    const batcher = createResourceInsertBatcher(conn, 10);
    await batcher.flush();
    expect(conn.statements).toHaveLength(0);
    expect(batcher.statementCount).toBe(0);
  });

  it("keeps the column order and values of the single-row insert", () => {
    expect(buildInsertSql(1)).toBe(
      `INSERT INTO resources (${RESOURCES_INSERT_COLUMNS}) VALUES (?, ?, ?, ?, ?)`,
    );
    expect(RESOURCES_INSERT_COLUMNS).toBe("id, resourceType, resource, patient_ref, publisher");
    expect(buildInsertSql(3)).toBe(
      `INSERT INTO resources (${RESOURCES_INSERT_COLUMNS}) VALUES (?, ?, ?, ?, ?), (?, ?, ?, ?, ?), (?, ?, ?, ?, ?)`,
    );
    expect(() => buildInsertSql(0)).toThrow();
  });

  it("rejects an invalid batch size", () => {
    const conn = fakeConnection();
    expect(() => createResourceInsertBatcher(conn, 0)).toThrow(/positive integer/);
    expect(() => createResourceInsertBatcher(conn, 2.5)).toThrow(/positive integer/);
  });

  it("defaults to a few hundred rows per statement", () => {
    expect(DEFAULT_INSERT_BATCH_SIZE).toBeGreaterThanOrEqual(100);
    expect(DEFAULT_INSERT_BATCH_SIZE).toBeLessThanOrEqual(1000);
  });

  it("scales statements with rows, not with round trips per row", async () => {
    const conn = fakeConnection();
    const batcher = createResourceInsertBatcher(conn, 250);
    const total = 150_000;

    // Queue without awaiting each add's microtask chain the way the ingest
    // does; the statement count is what matters.
    for (let i = 0; i < total; i++) {
      await batcher.add({
        id: `s${i}`,
        resourceType: "Slot",
        resource: "{}",
        patientRef: null,
        publisher: "p",
      });
    }
    await batcher.flush();

    expect(batcher.rowCount).toBe(total);
    expect(batcher.statementCount).toBe(total / 250); // 600, not 150,000
    expect(conn.statements).toHaveLength(600);
  });
});
