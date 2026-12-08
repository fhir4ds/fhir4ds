import { test, expect, type Locator, type Page, type Route } from "@playwright/test";
import { MAX_TOTAL_ENTRIES } from "../src/components/BulkPublishDemo/lib/ingest";

/**
 * Regression coverage for the Bulk Publish demo ingest
 * (`src/components/BulkPublishDemo/lib/ingest.ts`). Everything here is
 * end-to-end against DuckDB-WASM: rows are read back out of `resources`, and
 * the failure cases assert what the page tells the user, because "silently
 * ingested nothing" is the defect class this file exists to prevent.
 *
 *  1. A publisher's DATA file was identified by URL sniffing
 *     (`url.includes("$bulk-publish")`) instead of by content, so any feed
 *     whose NDJSON lives under a `$bulk-publish*` path was fetched a second
 *     time and JSON-parsed as a manifest — the page then died on
 *     "Unexpected token" and never left "loading…". A FHIR `Task` (which has an
 *     `output` element) was mis-read as a manifest the same way.
 *  2. The ingest issued one awaited `INSERT` per NDJSON line, a rejected row
 *     poisoned its whole batch, and a failed final batch was only logged.
 *
 * Each test serves a synthetic publisher from Playwright routes (same origin,
 * so no CORS proxy) and `route.abort()`s the real proxy, so no test depends on
 * the network.
 */

const PAGE = "/docs/examples/bulk-publish";
const AGGREGATOR = "/fixture/$bulk-publish";
const PUBLISHER = "/fixture/publishers/fixtureco/$bulk-publish";
const DATA_DIR = "/fixture/publishers/fixtureco/$bulk-publish-output";

type Fixture = { ct: string; body: string };
type Feed = Record<string, Fixture>;

function ndjson(lines: (object | string)[]): string {
  return `${lines
    .map((line) => (typeof line === "string" ? line : JSON.stringify(line)))
    .join("\n")}\n`;
}

function repeat(count: number, make: (i: number) => object): object[] {
  return Array.from({ length: count }, (_, i) => make(i));
}

/** A SMART Scheduling Links manifest body, as published feeds look. */
function manifest(output: unknown[]): string {
  return JSON.stringify({
    transactionTime: "2026-12-01T00:00:00Z",
    request: AGGREGATOR,
    output,
  });
}

const slot = (i: number) => ({
  resourceType: "Slot",
  id: `slot-${i}`,
  status: "free",
  schedule: { reference: "Schedule/sched-0" },
});
const location = (i: number) => ({
  resourceType: "Location",
  id: `loc-${i}`,
  name: `Clinic ${i}`,
  address: { city: "Minneapolis", state: "MN", postalCode: "55408" },
});

const SLOT_PART = `${DATA_DIR}/Slot.part0.ndjson`;
const LOCATION_PART = `${DATA_DIR}/Location.part0.ndjson`;

type RouteLog = {
  /** Requests served per pathname, so a double fetch is observable. */
  hits: Map<string, number>;
  total: number;
};

/**
 * Serve the fixture feed AND make every real network request fail fast, so
 * the demo's default publisher cannot pollute the row counts (or the test's
 * runtime).
 */
async function installRoutes(page: Page, feed: Feed): Promise<RouteLog> {
  const log: RouteLog = { hits: new Map(), total: 0 };
  await page.route(/fhir-api-proxy\.fhir4ds\.workers\.dev/, (route: Route) =>
    route.abort(),
  );
  await page.route(/\/fixture\//, (route: Route) => {
    const path = new URL(route.request().url()).pathname;
    log.hits.set(path, (log.hits.get(path) ?? 0) + 1);
    log.total += 1;
    const fixture = feed[decodeURIComponent(path)] ?? feed[path];
    if (!fixture) return route.fulfill({ status: 404, body: "not found" });
    return route.fulfill({
      status: 200,
      contentType: fixture.ct,
      headers: { "access-control-allow-origin": "*" },
      body: fixture.body,
    });
  });
  return log;
}

/** Wait for DuckDB-WASM + Pyodide to settle and the Connect button to go live. */
async function waitForDemo(page: Page): Promise<Locator> {
  const connect = page.locator("button.connect-button").first();
  await expect(connect).toBeVisible({ timeout: 180_000 });
  // The button is enabled by URL alone, so it does not prove DuckDB exists —
  // the ingest needs `window.duckdbConn` (the hook's own connection object).
  await expect
    .poll(() => page.evaluate(() => Boolean((window as any).duckdbConn)), {
      timeout: 180_000,
      message: "DuckDB-WASM should expose window.duckdbConn",
    })
    .toBe(true);
  // The demo auto-connects its default publisher on mount; that request is
  // aborted above, so wait for the button to come back.
  await expect(connect).toBeEnabled({ timeout: 180_000 });
  return connect;
}

async function startIngest(page: Page, url: string): Promise<Locator> {
  const connect = await waitForDemo(page);
  await page.locator("input.connect-input").fill(url);
  await connect.click();
  return connect;
}

/** Rows in `resources`, grouped by resource type. */
async function typeCounts(page: Page): Promise<[string, number][]> {
  return page.evaluate(async () => {
    const conn = (window as any).duckdbConn;
    if (!conn) return [];
    const res = await conn.query(
      "SELECT resourceType, COUNT(*) AS n FROM resources GROUP BY 1 ORDER BY 1",
    );
    return res
      .toArray()
      .map((r: any) => [String(r.resourceType), Number(r.n)] as [string, number]);
  });
}

async function rowCount(page: Page): Promise<number> {
  return page.evaluate(async () => {
    const conn = (window as any).duckdbConn;
    if (!conn) return 0;
    const res = await conn.query("SELECT COUNT(*) AS n FROM resources");
    return Number(res.getChild("n")?.get(0) ?? 0);
  });
}

/** Click Connect and wait until the expected rows are in `resources`. */
async function ingestExpecting(
  page: Page,
  url: string,
  expected: [string, number][],
): Promise<void> {
  const connect = await startIngest(page, url);
  await expect
    .poll(() => typeCounts(page), {
      timeout: 180_000,
      message: `expected ${JSON.stringify(expected)} in resources`,
    })
    .toEqual(expected);
  await expect(connect).toBeEnabled({ timeout: 60_000 });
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
    await installRoutes(page, {
      [AGGREGATOR]: {
        ct: "application/json",
        body: manifest([{ type: "BulkPublishManifest", url: PUBLISHER }]),
      },
      [PUBLISHER]: {
        ct: "application/json",
        body: manifest([
          { type: "Slot", url: SLOT_PART },
          { type: "Location", url: LOCATION_PART },
        ]),
      },
      [SLOT_PART]: { ct: "application/fhir+ndjson", body: ndjson(repeat(5, slot)) },
      [LOCATION_PART]: {
        ct: "application/fhir+ndjson",
        body: ndjson(repeat(2, location)),
      },
    });
    await page.goto(PAGE);

    await ingestExpecting(page, AGGREGATOR, [
      ["Location", 2],
      ["Slot", 5],
    ]);

    // The old URL sniff JSON-parsed the NDJSON and surfaced a parse error.
    expect(errors.filter((e) => /Unexpected token|is not valid JSON/i.test(e))).toEqual([]);
  });

  test("inserts a multi-batch feed in 5 statements, not one per row", async ({ page }) => {
    test.setTimeout(300_000);
    const bigRows = 1234;
    await installRoutes(page, {
      [AGGREGATOR]: {
        ct: "application/json",
        body: manifest([
          { type: "Slot", url: SLOT_PART },
          { type: "Slot", url: `${DATA_DIR}/Slot.part1.ndjson` },
          { type: "Location", url: LOCATION_PART },
        ]),
      },
      [SLOT_PART]: { ct: "application/fhir+ndjson", body: ndjson(repeat(600, slot)) },
      [`${DATA_DIR}/Slot.part1.ndjson`]: {
        ct: "application/fhir+ndjson",
        body: ndjson(repeat(bigRows - 600 - 34, slot)),
      },
      [LOCATION_PART]: {
        ct: "application/fhir+ndjson",
        body: ndjson(repeat(34, location)),
      },
    });
    await page.goto(PAGE);

    // Instrument the connection the ingest actually uses, so the batching
    // claim is measured rather than read out of a log line. `window.duckdbConn`
    // is the same object the hook holds in `connRef`, and DuckDB-WASM binds
    // parameters through a prepared statement, so the statements show up here.
    const connect = await waitForDemo(page);
    await page.evaluate(() => {
      const conn = (window as any).duckdbConn;
      const probe = { preparedShapes: [] as string[], inserts: 0, rowsInserted: 0 };
      (window as any).__ingestProbe = probe;
      const prepare = conn.prepare.bind(conn);
      conn.prepare = async (sql: string) => {
        const statement = await prepare(sql);
        if (!/^\s*INSERT INTO resources/i.test(sql)) return statement;
        probe.preparedShapes.push(sql);
        const run = statement.query.bind(statement);
        statement.query = async (...params: unknown[]) => {
          probe.inserts += 1;
          probe.rowsInserted += params.length / 5;
          return run(...params);
        };
        return statement;
      };
    });

    await page.locator("input.connect-input").fill(AGGREGATOR);
    await connect.click();
    await expect
      .poll(() => typeCounts(page), {
        timeout: 180_000,
        message: "every fixture row should land",
      })
      .toEqual([
        ["Location", 34],
        ["Slot", bigRows - 34],
      ]);

    const probe = await page.evaluate(() => (window as any).__ingestProbe as {
      preparedShapes: string[];
      inserts: number;
      rowsInserted: number;
    });
    // 1,234 rows at 250/statement is 5 statements over two prepared shapes
    // (250-row and 234-row). One awaited INSERT per row would be 1,234.
    expect(probe.inserts).toBe(5);
    expect(new Set(probe.preparedShapes).size).toBe(2);
    expect(probe.rowsInserted).toBe(bigRows);
  });

  test("reads a Task body as data, and skips unusable manifest entries instead of aborting", async ({
    page,
  }) => {
    test.setTimeout(300_000);
    const warnings: string[] = [];
    page.on("console", (m) => {
      if (/Skipping manifest entry/.test(m.text())) warnings.push(m.text());
    });
    // A BOM-prefixed manifest (REV-64-008): `Response.text()` already strips a
    // BOM, so this pins the guard rather than reproducing a browser failure.
    const body = `\uFEFF${manifest([
      { type: "Task", url: `${DATA_DIR}/Task.part0.ndjson` },
      { type: "Slot", url: SLOT_PART },
      { type: "Slot", url: "javascript:alert(1)" },
      { type: "Slot", url: "http://[" },
    ])}`;
    const log = await installRoutes(page, {
      [AGGREGATOR]: { ct: "application/json", body },
      // A ONE-resource part: `JSON.parse` accepts the whole body, which is how
      // this Task used to be classified as a manifest and contribute 0 rows.
      [`${DATA_DIR}/Task.part0.ndjson`]: {
        ct: "application/fhir+ndjson",
        body: ndjson([
          {
            resourceType: "Task",
            id: "task-1",
            status: "completed",
            output: [{ type: { text: "slots generated" }, valueString: "y" }],
          },
        ]),
      },
      [SLOT_PART]: { ct: "application/fhir+ndjson", body: ndjson(repeat(5, slot)) },
    });
    await page.goto(PAGE);

    await ingestExpecting(page, AGGREGATOR, [
      ["Slot", 5],
      ["Task", 1],
    ]);

    // Both bad entries were skipped with a warning, and neither aborted the
    // feed (the old code died on the `http://[` fetch before reaching a
    // sibling file).
    expect(warnings).toHaveLength(2);
    expect(log.hits.get(`${DATA_DIR}/Task.part0.ndjson`)).toBe(1);
  });

  test("a manifest whose entries are all unusable is a named error, not a zero-row success", async ({
    page,
  }) => {
    test.setTimeout(300_000);
    await installRoutes(page, {
      [AGGREGATOR]: {
        ct: "application/json",
        // Manifest evidence (request/transactionTime) with entries that carry
        // no url: a feed that points nowhere.
        body: manifest([{ type: "Slot" }, { type: "Location" }]),
      },
    });
    await page.goto(PAGE);

    await startIngest(page, AGGREGATOR);
    const error = page.locator(".widget__error");
    await expect(error).toBeVisible({ timeout: 60_000 });
    await expect(error).toContainText(/none of them could be followed/i);
    // The manifest was read as a manifest; nothing was ingested as data.
    expect(await rowCount(page)).toBe(0);
  });

  test("a URL listed twice is fetched once and ingested once", async ({ page }) => {
    test.setTimeout(300_000);
    const log = await installRoutes(page, {
      [AGGREGATOR]: {
        ct: "application/json",
        body: manifest([
          { type: "Slot", url: SLOT_PART },
          { type: "Slot", url: SLOT_PART },
        ]),
      },
      [SLOT_PART]: { ct: "application/fhir+ndjson", body: ndjson(repeat(5, slot)) },
    });
    await page.goto(PAGE);

    await ingestExpecting(page, AGGREGATOR, [["Slot", 5]]);

    // Two fetches and 10 rows would mean the second sighting re-ingested it.
    expect(log.hits.get(SLOT_PART)).toBe(1);
  });

  test("a feed larger than the entry budget fails loudly before fetching it", async ({
    page,
  }) => {
    test.setTimeout(300_000);
    const log = await installRoutes(page, {
      [AGGREGATOR]: {
        ct: "application/json",
        body: manifest(
          repeat(MAX_TOTAL_ENTRIES + 1, (i) => ({
            type: "Slot",
            url: `${DATA_DIR}/part-${i}.ndjson`,
          })),
        ),
      },
    });
    await page.goto(PAGE);

    await startIngest(page, AGGREGATOR);
    const error = page.locator(".widget__error");
    await expect(error).toBeVisible({ timeout: 60_000 });
    await expect(error).toContainText(/output entries/i);
    // The budget is charged against the whole entry list up front, so not one
    // of the 2,001 child URLs was fetched.
    expect(log.total).toBe(1);
  });

  test("a row DuckDB rejects is skipped and counted, not lost with its batch", async ({
    page,
  }) => {
    test.setTimeout(300_000);
    // `JSON.parse` accepts a lone surrogate escape; DuckDB's JSON cast does not
    // ("no low surrogate in string"), so this line can only fail at INSERT.
    const poison = '{"resourceType":"Slot","id":"poisoned","note":"\\ud800"}';
    await installRoutes(page, {
      [AGGREGATOR]: {
        ct: "application/json",
        body: manifest([{ type: "Slot", url: SLOT_PART }]),
      },
      [SLOT_PART]: {
        ct: "application/fhir+ndjson",
        body: ndjson([slot(0), slot(1), poison, slot(2), slot(3)]),
      },
    });
    await page.goto(PAGE);

    // Four of five rows land; the fifth is skipped rather than taking its
    // batch's other rows with it.
    await ingestExpecting(page, AGGREGATOR, [["Slot", 4]]);
    await expect(page.locator(".roster__skipped")).toContainText(
      "1 row could not be inserted",
    );
  });

  test("a failed final batch is an error naming what landed, never a completion", async ({
    page,
  }) => {
    test.setTimeout(300_000);
    const logs: string[] = [];
    page.on("console", (m) => logs.push(m.text()));
    await installRoutes(page, {
      [AGGREGATOR]: {
        ct: "application/json",
        body: manifest([{ type: "Slot", url: SLOT_PART }]),
      },
      [SLOT_PART]: { ct: "application/fhir+ndjson", body: ndjson(repeat(5, slot)) },
    });
    await page.goto(PAGE);

    // Break the insert statements themselves: every row fails, so this is the
    // "connection is failing, not the data" case a completion must not hide.
    const connect = await waitForDemo(page);
    await page.evaluate(() => {
      const conn = (window as any).duckdbConn;
      const prepare = conn.prepare.bind(conn);
      conn.prepare = async (sql: string) => {
        if (/^\s*INSERT INTO resources/i.test(sql)) {
          throw new Error("injected: the insert statement could not be prepared");
        }
        return prepare(sql);
      };
    });

    await page.locator("input.connect-input").fill(AGGREGATOR);
    await connect.click();

    const error = page.locator(".widget__error");
    await expect(error).toBeVisible({ timeout: 60_000 });
    await expect(error).toContainText(/Ingest incomplete/i);
    await expect(error).toContainText(/0 row\(s\) landed/i);

    expect(logs.filter((l) => l.includes("[DuckDB] Ingest complete"))).toEqual([]);
    expect(await rowCount(page)).toBe(0);
  });
});
