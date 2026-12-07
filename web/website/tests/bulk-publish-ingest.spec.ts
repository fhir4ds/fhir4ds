import { test, expect, type Page, type Route } from "@playwright/test";

/**
 * Regression coverage for the two ingest defects fixed on
 * `fix/demo-bulk-publish-ingest`:
 *
 *  1. A publisher's DATA file was identified by URL sniffing
 *     (`url.includes("$bulk-publish")`) instead of by content, so any feed
 *     whose NDJSON lives under a `$bulk-publish*` path was fetched a second
 *     time and JSON-parsed as a manifest — the page then died on
 *     "Unexpected token" and never left "loading…".
 *  2. The ingest issued one awaited `INSERT` per NDJSON line.
 *
 * This test serves a synthetic publisher from Playwright routes (same origin,
 * so no CORS proxy) whose data files live under `$bulk-publish-output/`, then
 * asserts the rows actually land in DuckDB. The second test pins the batcher
 * shape end-to-end by counting the rows for a feed big enough to span several
 * batches.
 */

const AGGREGATOR = "/fixture/$bulk-publish";
const PUBLISHER = "/fixture/publishers/fixtureco/$bulk-publish";
const DATA_DIR = "/fixture/publishers/fixtureco/$bulk-publish-output";

function ndjson(count: number, resourceType: string, make: (i: number) => object): string {
  const lines: string[] = [];
  for (let i = 0; i < count; i++) lines.push(JSON.stringify(make(i)));
  return `${lines.join("\n")}\n`;
}

const slotLine = (i: number) => ({
  resourceType: "Slot",
  id: `slot-${i}`,
  status: "free",
  schedule: { reference: "Schedule/sched-0" },
});
const locationLine = (i: number) => ({
  resourceType: "Location",
  id: `loc-${i}`,
  name: `Clinic ${i}`,
  address: { city: "Minneapolis", state: "MN", postalCode: "55408" },
});

/** Small feed: 7 rows, enough to prove detection + recursion. */
const SMALL = {
  [AGGREGATOR]: {
    ct: "application/json",
    body: JSON.stringify({
      transactionTime: "2026-12-01T00:00:00Z",
      request: AGGREGATOR,
      output: [{ type: "BulkPublishManifest", url: PUBLISHER }],
    }),
  },
  [PUBLISHER]: {
    ct: "application/json",
    body: JSON.stringify({
      transactionTime: "2026-12-01T00:00:00Z",
      request: PUBLISHER,
      output: [
        { type: "Slot", url: `${DATA_DIR}/Slot.part0.ndjson` },
        { type: "Location", url: `${DATA_DIR}/Location.part0.ndjson` },
      ],
    }),
  },
  [`${DATA_DIR}/Slot.part0.ndjson`]: {
    ct: "application/fhir+ndjson",
    body: ndjson(5, "Slot", slotLine),
  },
  [`${DATA_DIR}/Location.part0.ndjson`]: {
    ct: "application/fhir+ndjson",
    body: ndjson(2, "Location", locationLine),
  },
} as const;

/** Bigger feed: 1,234 rows across 3 files, i.e. several batched statements. */
const BIG_ROWS = 1234;
const BIG = {
  [AGGREGATOR]: SMALL[AGGREGATOR],
  [PUBLISHER]: {
    ct: "application/json",
    body: JSON.stringify({
      transactionTime: "2026-12-01T00:00:00Z",
      request: PUBLISHER,
      output: [
        { type: "Slot", url: `${DATA_DIR}/Slot.part0.ndjson` },
        { type: "Slot", url: `${DATA_DIR}/Slot.part1.ndjson` },
        { type: "Location", url: `${DATA_DIR}/Location.part0.ndjson` },
      ],
    }),
  },
  [`${DATA_DIR}/Slot.part0.ndjson`]: {
    ct: "application/fhir+ndjson",
    body: ndjson(600, "Slot", slotLine),
  },
  [`${DATA_DIR}/Slot.part1.ndjson`]: {
    ct: "application/fhir+ndjson",
    body: ndjson(BIG_ROWS - 600 - 34, "Slot", slotLine),
  },
  [`${DATA_DIR}/Location.part0.ndjson`]: {
    ct: "application/fhir+ndjson",
    body: ndjson(34, "Location", locationLine),
  },
} as const;

type Fixture = { ct: string; body: string };
type Feed = Record<string, Fixture>;

/**
 * Serve the fixture feed AND make every real network request fail fast, so
 * the demo's default publisher cannot pollute the row counts (or the test's
 * runtime).
 */
async function installRoutes(page: Page, feed: Feed) {
  await page.route(/fhir-api-proxy\.fhir4ds\.workers\.dev/, (route: Route) =>
    route.abort(),
  );
  await page.route(/\/fixture\//, (route: Route) => {
    const path = new URL(route.request().url()).pathname;
    const fixture = feed[decodeURIComponent(path)] ?? feed[path];
    if (!fixture) return route.fulfill({ status: 404, body: "not found" });
    return route.fulfill({
      status: 200,
      contentType: fixture.ct,
      headers: { "access-control-allow-origin": "*" },
      body: fixture.body,
    });
  });
}

/** Wait for DuckDB-WASM + Pyodide to settle and the Connect button to go live. */
async function waitForDemo(page: Page) {
  const connect = page.locator("button.connect-button").first();
  await expect(connect).toBeVisible({ timeout: 180_000 });
  // The demo auto-connects its default publisher on mount; that request is
  // aborted above, so wait for the button to come back.
  await expect(connect).toBeEnabled({ timeout: 180_000 });
  return connect;
}

async function ingest(page: Page, url: string) {
  const connect = await waitForDemo(page);
  await page.locator("input.connect-input").fill(url);
  const started = Date.now();
  await connect.click();
  await expect
    .poll(
      () =>
        page.evaluate(async () => {
          const conn = (window as any).duckdbConn;
          if (!conn) return 0;
          const res = await conn.query("SELECT COUNT(*) AS n FROM resources");
          return Number(res.getChild("n")?.get(0) ?? 0);
        }),
      { timeout: 180_000, message: "fixture rows should land in DuckDB" },
    )
    .toBeGreaterThan(0);
  const elapsedMs = Date.now() - started;

  const rows = await page.evaluate(async () => {
    const conn = (window as any).duckdbConn;
    const res = await conn.query(
      "SELECT resourceType, COUNT(*) AS n FROM resources GROUP BY 1 ORDER BY 1",
    );
    return res.toArray().map((r: any) => [String(r.resourceType), Number(r.n)]);
  });
  return { rows: rows as [string, number][], elapsedMs };
}

test.describe("Bulk Publish ingest", () => {
  test("sniffs manifests by content, so a $bulk-publish data path is still data", async ({
    page,
  }) => {
    test.setTimeout(300_000);
    const errors: string[] = [];
    page.on("console", (m) => {
      if (m.type() === "error") errors.push(m.text());
    });
    await installRoutes(page, SMALL);
    await page.goto("/docs/examples/bulk-publish");

    const { rows } = await ingest(page, AGGREGATOR);

    expect(rows).toEqual([
      ["Location", 2],
      ["Slot", 5],
    ]);
    // The old URL sniff JSON-parsed the NDJSON and surfaced a parse error.
    expect(errors.filter((e) => /Unexpected token|is not valid JSON/i.test(e))).toEqual([]);
  });

  test("ingests a multi-batch feed completely", async ({ page }) => {
    test.setTimeout(300_000);
    const logs: string[] = [];
    page.on("console", (m) => logs.push(m.text()));
    await installRoutes(page, BIG);
    await page.goto("/docs/examples/bulk-publish");

    const { rows, elapsedMs } = await ingest(page, AGGREGATOR);

    expect(rows).toEqual([
      ["Location", 34],
      ["Slot", BIG_ROWS - 34],
    ]);
    // The batcher reports its shape: 1234 rows at 250/statement is 5 statements
    // (not 1234), which is the whole point of the change.
    expect(logs.find((l) => l.includes("[DuckDB] Ingest complete"))).toContain(
      `${BIG_ROWS} rows in 5 INSERT statement(s)`,
    );
    // A per-row awaited INSERT would still finish at this size, but slowly.
    // Anything close to per-row round trips shows up as seconds here.
    expect(elapsedMs).toBeLessThan(60_000);
  });
});
