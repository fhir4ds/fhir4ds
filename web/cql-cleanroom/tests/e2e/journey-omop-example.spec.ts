/**
 * The OMOP example (2026-12-04, owner: "can we add all of the omop views/queries (and athena data) into
 * cql cleanroom making one of the omop tables the default?").
 *
 * One example holds the WHOLE OMOP mapping — every ViewDefinition of the wheel source and every SQLQuery
 * the manifest names — as the Views and Queries of the workspace's one canvas. It opens on `drug_exposure`
 * (its `activeNode`).
 *
 * WHERE THE DATA COMES FROM — this is the point of these tests:
 *
 *  - the FHIR resources are NOT in the app bundle (owner, 2026-12-04: "we want it to work like the viewing
 *    room and get the data from the hf repo … we can't bundle the data in the wasm because it will be on our
 *    site"). The example declares the SAME three NDJSON files the viewing room's OMOP samples read, from the
 *    public `fhir4ds/omop-demo` Hugging Face dataset, and the app fetches them at load time (~10 MB);
 *  - the concept map is the terminology demo server's (R23), never bundled.
 *
 * The demo server's allow-list is fhir4ds.com, localhost:3000 and the dev ports 5177 / 5190 / 5191 — not
 * whatever port a session runs on. On any other port the engine's read of the map is answered 403, so
 * `omop_conceptmap` fails with a notice naming the node and the URL (the last test here). To measure ROWS,
 * run with `R23_RELAY_PARQUET=1`: `tests/e2e/terminologyServer.ts` then answers the engine's requests to the
 * pinned file from the harness's own client (no Origin), which exercises httpfs, the range reads and the app
 * but NOT the server's origin policy.
 *
 * The Hugging Face fetch is REAL here (no relay, no mock). If this environment cannot reach it, the data
 * tests SKIP with that exact reason — the fetch/parse logic is covered either way by
 * `tests/unit/remoteDataset.test.ts` (small mocked bodies: order, de-duplication, conflicts, a URL that
 * fails naming the URL, an unparsable line naming the file and line).
 */

import { expect, test, type Page } from "@playwright/test";
import { readFileSync } from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { relayTerminologyMap } from "./terminologyServer";
import { REMOTE_SOURCE_CACHE, remoteSourceCacheKey } from "../../../shared/compose/remoteSource";
import { serveSlowParquet, type SlowParquet } from "./slowParquetServer";

const STEP_TIMEOUT = 240_000;
const EXAMPLE = "omop-workspace";
const DEFAULT_NODE = "drug_exposure";

/** The rows the dataset the example declares answers (measured 2026-12-04 against HF `main`, 2772 resources). */
const ROWS: Record<string, number> = { drug_exposure: 1461, person: 25, visit_occurrence: 1284, condition_occurrence: 0 };

const HERE = path.dirname(fileURLToPath(import.meta.url));
const REPO_ROOT = path.resolve(HERE, "../../../..");
const PIN = JSON.parse(
  readFileSync(path.join(REPO_ROOT, "web/viewing-room/scripts/omop_concept_map_pin.json"), "utf8"),
) as { file_url: string; release: string; md5: string; size_bytes: number };

/** The cache the app's remote sources live in, and the key it uses — imported, never re-spelled here. */
const SOURCE_CACHE_NAME = REMOTE_SOURCE_CACHE;
const SOURCE_CACHE_KEY = remoteSourceCacheKey({ url: PIN.file_url, release: PIN.release, md5: PIN.md5, size_bytes: PIN.size_bytes });

/** The three data files the example declares (the viewing room's own names). */
const DATA_FILES = ["patient-resources.ndjson", "encounter-resources.ndjson", "medication-resources.ndjson"];
const DATA_URLS = DATA_FILES.map(
  (name) => `https://huggingface.co/datasets/fhir4ds/omop-demo/resolve/main/${name}`,
);

const row = (page: Page, kind: "view" | "query", label: string) => page.getByTestId(`sqlquery-tab-${kind}-${label}`);
const status = (page: Page) => page.getByTestId("compose-status");
const line = (page: Page) => page.getByTestId("compose-status-line");
const tableRows = (page: Page) => page.getByTestId("output-table").locator("tbody tr");
/**
 * A node's result PAGES (owner batch 5, 2026-12-05): the table shows one page — `RESULT_PAGE_SIZE` = 10,
 * the same size the CQL/measure tables page at — and the pager names the WHOLE result. Both are
 * asserted, so a truncated result cannot read as a small one.
 */
const PAGE_ROWS = 10;
async function expectResultRows(page: Page, total: number): Promise<void> {
  const shown = Math.min(total, PAGE_ROWS);
  await expect(tableRows(page)).toHaveCount(shown, { timeout: STEP_TIMEOUT });
  if (total === 0) {
    // An empty result has no table and no pager: its reason sentence is the answer (pinned elsewhere).
    await expect(page.getByTestId("output-table-pager")).toHaveCount(0);
    return;
  }
  await expect(page.getByTestId("output-table-range")).toHaveText(`1–${shown} of ${total.toLocaleString("en-US")}`, {
    timeout: STEP_TIMEOUT,
  });
}

/** Can this environment reach the Hugging Face dataset the example declares? */
async function hfReachable(page: Page): Promise<boolean> {
  try {
    const response = await page.request.get(DATA_URLS[0], { headers: { Range: "bytes=0-0" }, timeout: 30_000 });
    return response.ok() || response.status() === 206;
  } catch {
    return false;
  }
}

/** Load the example and wait for the canvas to open on its default node. */
async function openExample(page: Page, url = `/?example=${EXAMPLE}`): Promise<void> {
  test.setTimeout(900_000);
  await page.goto(url);
  await page.waitForSelector(".version-badge", { timeout: 240_000 });
  await expect(page.getByTestId("status-note")).toContainText(`loaded example ${EXAMPLE}`, { timeout: 300_000 });
}

/** Wait for a run of `label` to settle, and return its status. */
async function settled(page: Page, label: string): Promise<string> {
  await expect(status(page)).toHaveAttribute("data-target", label, { timeout: STEP_TIMEOUT });
  await expect(status(page)).toHaveAttribute("data-status", /^(ok|failed)$/, { timeout: STEP_TIMEOUT });
  await expect(status(page)).toHaveAttribute("data-running", "false", { timeout: STEP_TIMEOUT });
  return (await status(page).getAttribute("data-status")) ?? "";
}

/** Open one node in the drawer and wait for ITS run (a node already open re-runs only on a change). */
async function runNode(page: Page, kind: "view" | "query", label: string): Promise<string> {
  const before = Number(await status(page).getAttribute("data-run-seq"));
  await expect(row(page, kind, label)).toBeVisible({ timeout: STEP_TIMEOUT });
  if ((await row(page, kind, label).getAttribute("aria-selected")) !== "true") {
    await row(page, kind, label).click();
  } else {
    // Already open: run it again unchanged by stepping to another node and back (there is no Run button).
    const other = page.locator('[role="option"][data-testid^="sqlquery-tab-"]:not([aria-selected="true"])').first();
    await other.click();
    await expect.poll(async () => Number(await status(page).getAttribute("data-run-seq")), { timeout: STEP_TIMEOUT }).toBeGreaterThan(before);
    await row(page, kind, label).click();
  }
  await expect.poll(async () => Number(await status(page).getAttribute("data-run-seq")), { timeout: STEP_TIMEOUT }).toBeGreaterThan(before);
  return settled(page, label);
}

test("the OMOP example fetches its data, opens on drug_exposure, and every table is a View or a Query", async ({ page }) => {
  test.skip(!(await hfReachable(page)), `HF unreachable: ${DATA_URLS[0]} did not answer`);
  await page.route("**/huggingface.co/datasets/**", (route) => route.continue());
  await relayTerminologyMap(page);
  await openExample(page);

  // The data came over the network: the three declared files, and NO resource rode in the package.
  const note = (await page.getByTestId("status-note").textContent()) ?? "";
  expect(note).toContain("from 3 data files");

  // The canvas is the workspace's one set of Views and Queries: 14 Views and 10 Queries, listed flat.
  const nodes = page.locator('[role="option"][data-testid^="sqlquery-tab-"]');
  await expect(nodes).toHaveCount(24);
  for (const label of [
    "dataset_conceptmap",
    "person_source",
    "visit_occurrence_source",
    "condition_occurrence_source",
    "procedure_occurrence_source",
    "drug_exposure__medication_request",
    "drug_exposure__medication_statement",
    "drug_exposure__medication_administration",
    "drug_exposure__medication_dispense",
    "drug_exposure__immunization",
    "device_exposure_source",
    "measurement_source",
    "observation_source",
    "death_source",
  ]) {
    await expect(row(page, "view", label)).toBeVisible();
  }
  for (const label of [
    "person",
    "visit_occurrence",
    "condition_occurrence",
    "procedure_occurrence",
    "drug_exposure",
    "device_exposure",
    "measurement",
    "observation",
    "death",
    "omop_conceptmap",
  ]) {
    await expect(row(page, "query", label)).toBeVisible();
  }

  // The default node is the example's own `activeNode` — drug_exposure — and it is what ran.
  await expect(row(page, "query", DEFAULT_NODE)).toHaveAttribute("aria-selected", "true");
  expect(await settled(page, DEFAULT_NODE)).toBe("ok");
  await expect(line(page)).toHaveText(new RegExp(`^Query ${DEFAULT_NODE} · ${ROWS[DEFAULT_NODE]} rows · ran`), {
    timeout: STEP_TIMEOUT,
  });
  await expect(page.getByTestId("output-table")).toBeVisible();
  // The 1,461-row result pages, and its pager shares ONE footer row with the run's statistics
  // (owner batch 6, 2026-12-05) — the size is stated by the statistics, which name this run.
  const footer = page.getByTestId("output-table-footer");
  await expect(footer.getByTestId("output-table-range")).toHaveText(`1–${PAGE_ROWS} of ${ROWS[DEFAULT_NODE].toLocaleString("en-US")}`);
  await expect(footer.getByTestId("compose-status-line")).toHaveText(
    new RegExp(`^Query ${DEFAULT_NODE} · ${ROWS[DEFAULT_NODE]} rows · ran \\d+(\\.\\d)? s$`),
  );
  await page.getByTestId("output-table-last").click();
  await expect(footer.getByTestId("output-table-range")).toHaveText(
    `${ROWS[DEFAULT_NODE].toLocaleString("en-US")}–${ROWS[DEFAULT_NODE].toLocaleString("en-US")} of ${ROWS[DEFAULT_NODE].toLocaleString("en-US")}`,
  );
  // Paging does not re-run anything: the same run's statistics are still there, in the same footer.
  await expect(footer.getByTestId("compose-status-line")).toHaveText(
    new RegExp(`^Query ${DEFAULT_NODE} · ${ROWS[DEFAULT_NODE]} rows · ran \\d+(\\.\\d)? s$`),
  );
  await page.getByTestId("output-table-first").click();

  // A clean load says nothing and shows ONE settled result: no notice block, no engine diagnostic.
  await expect(page.getByTestId("compose-notice")).toHaveCount(0);
  await expect(page.getByTestId("console-error")).toHaveCount(0);
});

test("the example's data files are read ONCE per load, and a node run reads nothing again", async ({ page }) => {
  test.skip(!(await hfReachable(page)), `HF unreachable: ${DATA_URLS[0]} did not answer`);
  // Owner, 2026-12-04: "im getting 0 rows … it is also very slow to execute each one". Measured before this
  // rule: the three files were fetched TWICE on every boot (React StrictMode mounts the app twice, so
  // `loadExample` ran twice and read 10 MB twice), and the owner counted FOUR across a session (a boot that
  // reloads once, e.g. the COOP/COEP service worker installing, doubles that again).
  await relayTerminologyMap(page);
  const reads: string[] = [];
  page.on("response", (response) => {
    const url = response.url();
    for (const declared of DATA_URLS) if (url === declared) reads.push(declared);
  });
  await openExample(page);
  expect(await settled(page, DEFAULT_NODE)).toBe("ok");
  // ONE read of each declared file — not six.
  expect(reads.filter((u) => u === DATA_URLS[0])).toHaveLength(1);
  expect(reads.filter((u) => u === DATA_URLS[1])).toHaveLength(1);
  expect(reads.filter((u) => u === DATA_URLS[2])).toHaveLength(1);
  expect(reads).toHaveLength(DATA_URLS.length);

  // A node run reads no data file again: the workspace holds the dataset, and nothing re-fetches it.
  expect(await runNode(page, "query", "person")).toBe("ok");
  await expectResultRows(page, ROWS.person);
  expect(reads).toHaveLength(DATA_URLS.length);

  // Loading the SAME example again reuses the session's parsed dataset: the workspace is swapped, the node
  // runs again, and NOT ONE file is read a second time (`datasetIdentity` keys the session's copy).
  // A load CLEARS the console's envelope (owner batch 2: another measure's rows must not show through), so
  // the run sequence RESTARTS at 0 and the re-run lands at 1. The wait is therefore "the sequence moved",
  // never "it exceeded the old number".
  const before = Number(await status(page).getAttribute("data-run-seq"));
  await page.getByTestId("file-menu").click();
  await page.hover('[data-testid="file-recent"]');
  await page.getByTestId(`example-workspace-${EXAMPLE}`).click();
  await expect.poll(async () => Number(await status(page).getAttribute("data-run-seq")), { timeout: STEP_TIMEOUT }).not.toBe(before);
  expect(await settled(page, DEFAULT_NODE)).toBe("ok");
  expect(reads).toHaveLength(DATA_URLS.length);
});

test("every table's Query runs on the fetched data: person and visit_occurrence answer rows, a table with no resource answers none", async ({ page }) => {
  test.skip(!(await hfReachable(page)), `HF unreachable: ${DATA_URLS[0]} did not answer`);
  await relayTerminologyMap(page);
  await openExample(page);
  expect(await settled(page, DEFAULT_NODE)).toBe("ok");
  for (const label of ["person", "visit_occurrence", "condition_occurrence"]) {
    expect(await runNode(page, "query", label)).toBe("ok");
    await expect(line(page)).toHaveText(new RegExp(`^Query ${label} · ${ROWS[label]} rows · ran`), {
      timeout: STEP_TIMEOUT,
    });
    await expectResultRows(page, ROWS[label]);
    await expect(page.getByTestId("compose-notice")).toHaveCount(0);
  }
});

test("a table this dataset has no resources for says WHICH resource is missing", async ({ page }) => {
  test.skip(!(await hfReachable(page)), `HF unreachable: ${DATA_URLS[0]} did not answer`);
  // Owner, 2026-12-04: "im getting 0 rows from any of the omop views/queries" — with nothing on screen saying
  // why. The dataset the example declares carries Patient, Encounter and medication resources only, so
  // condition_occurrence answers 0 rows; the results area must SAY that, from the dataset's own counts.
  await relayTerminologyMap(page);
  await openExample(page);
  expect(await settled(page, DEFAULT_NODE)).toBe("ok");

  expect(await runNode(page, "query", "condition_occurrence")).toBe("ok");
  await expect(line(page)).toHaveText(/^Query condition_occurrence · 0 rows · ran/, { timeout: STEP_TIMEOUT });
  await expect(page.getByTestId("empty-result-reason")).toHaveText("No Condition records in this dataset.");
  // It is an ANSWER, not a complaint: no diagnostics block, no error.
  await expect(page.getByTestId("compose-notice")).toHaveCount(0);

  // A populated node shows rows and therefore NO such sentence.
  expect(await runNode(page, "query", "person")).toBe("ok");
  await expectResultRows(page, ROWS.person);
  await expect(page.getByTestId("empty-result-reason")).toHaveCount(0);
});

test("the rail runs THE node you clicked — a Query's row and its View's row are different nodes", async ({ page }) => {
  test.skip(!(await hfReachable(page)), `HF unreachable: ${DATA_URLS[0]} did not answer`);
  // A probe that clicked the TEXT "person" matched the row `person_source` first (a locator artefact), which
  // raised the fair question whether the app binds each row to its own node or to a prefix match. It binds by
  // label (the rows are `role=option`s with per-node test ids); this test pins the visible consequence: the
  // status line names the node that ran, with ITS kind and ITS rows.
  await relayTerminologyMap(page);
  await openExample(page);
  expect(await settled(page, DEFAULT_NODE)).toBe("ok");

  for (const [kind, label, rows] of [
    ["query", "person", ROWS.person],
    ["view", "person_source", ROWS.person],
    ["view", "drug_exposure__medication_request", 1143],
    ["query", "drug_exposure", ROWS.drug_exposure],
  ] as const) {
    expect(await runNode(page, kind, label)).toBe("ok");
    await expect(row(page, kind, label)).toHaveAttribute("aria-selected", "true");
    await expect(status(page)).toHaveAttribute("data-target", label);
    await expect(status(page)).toHaveAttribute("data-kind", kind);
    await expect(line(page)).toHaveText(
      new RegExp(`^${kind === "query" ? "Query" : "View"} ${label} · ${rows} rows · ran`),
      { timeout: STEP_TIMEOUT },
    );
  }
});

test("the example is in the picker under its own name, and loading it from there is the same example", async ({ page }) => {
  test.skip(!(await hfReachable(page)), `HF unreachable: ${DATA_URLS[0]} did not answer`);
  // Boot the DEFAULT example, then pick the OMOP one from File ▸ Recent Workspaces — the registry path.
  await page.goto("/");
  await page.waitForSelector(".version-badge", { timeout: 240_000 });
  await page.click('[data-testid="file-menu"]');
  await page.hover('[data-testid="file-recent"]');
  const item = page.getByTestId(`example-workspace-${EXAMPLE}`);
  await expect(item).toHaveText("OMOP (all tables)");
  await relayTerminologyMap(page);
  await item.click();
  await expect(page.getByTestId("status-note")).toContainText(`loaded example ${EXAMPLE}`, { timeout: STEP_TIMEOUT });
  await expect(row(page, "query", DEFAULT_NODE)).toHaveAttribute("aria-selected", "true", { timeout: STEP_TIMEOUT });
  expect(await settled(page, DEFAULT_NODE)).toBe("ok");
});

/** The pinned file's own requests: what the app asked the server for (never DuckDB's range reads now). */
const parquetRequests = (page: Page, into: string[]): void => {
  page.on("request", (request) => {
    if (/\.parquet(\?|$)/.test(request.url())) into.push(request.url());
  });
};

/** Read the run's remote-source line (it lives under the console's SQL tab, "How this ran"), then put the
 *  console back on Results so the next step sees the table. */
async function sourceLines(page: Page): Promise<string[]> {
  await page.getByTestId("console-tab-sql").click();
  const lines = page.getByTestId("compose-remote-source");
  await expect(lines.first()).toBeVisible({ timeout: STEP_TIMEOUT });
  const texts = await lines.allTextContents();
  await page.getByTestId("console-tab-results").click();
  return texts;
}

/**
 * Owner, 2026-12-05: "download remote data in JS and load it into a table, instead of letting DuckDB read
 * the URL". The map is now fetched by the APP — streamed, with progress, verified against the pin's size
 * and md5, cached by url + release + md5 — and only then registered with the engine as a file and copied
 * into a table. This pins the visible half of that contract: ONE request for the pinned file, a run report
 * that says the bytes came `from network` (verified), SQL that names the session's table and never the URL,
 * and a second run of the map that costs no request at all.
 */
test("a declared remote file is downloaded and verified by the app, and the run says it came from network", async ({ page }) => {
  test.skip(!(await hfReachable(page)), `HF unreachable: ${DATA_URLS[0]} did not answer`);
  test.skip(
    process.env.R23_RELAY_PARQUET !== "1",
    "the terminology demo server allows only fhir4ds.com, localhost:3000 and ports 5177/5190/5191; set R23_RELAY_PARQUET=1 to measure the rows on another port",
  );
  // The listener is attached BEFORE the boot: the map's transfer belongs to the load's own run (the first
  // run that reads the file is the one that downloads it).
  const requested: string[] = [];
  parquetRequests(page, requested);
  await relayTerminologyMap(page);
  const started = Date.now();
  await openExample(page);
  expect(await settled(page, DEFAULT_NODE)).toBe("ok");
  const loadMs = Date.now() - started;
  await expectResultRows(page, ROWS[DEFAULT_NODE]);

  // ONE request, to the PINNED file: the app's own `fetch` (no DuckDB HTTP range read, no descriptor call).
  expect(requested).toEqual([PIN.file_url]);
  expect(new Set(requested)).toEqual(new Set([PIN.file_url]));

  // The run report says where the bytes came from — and that they were verified against the pin.
  const [source] = await sourceLines(page);
  expect(source).toContain("omop_conceptmap");
  expect(source).toContain(PIN.release);
  expect(source).toContain("from network (verified against the pin)");

  // …and the SQL the engine RAN reads the session's TABLE, never the URL. Owner batch 9 (2026-12-05): the
  // "① Generated" block is executed SQL too now — the whole document shows what ran, and the authored
  // `read_parquet('<url>')` lives behind the SQL tab's `Authored` toggle.
  await page.getByTestId("console-tab-sql").click();
  const sql = (await page.getByTestId("sql-view").first().textContent()) ?? "";
  expect(sql).toContain("-- ③ Executed");
  const executed = sql.split("-- ③ Executed")[1] ?? "";
  expect(executed).toContain("__cr_remote_");
  expect(executed).not.toContain(PIN.file_url);
  expect(sql).not.toContain(PIN.file_url);
  await page.getByTestId("console-tab-results").click();

  // A second run of the map reads the session's table: not one more request.
  const readsAfterLoad = requested.length;
  expect(await runNode(page, "query", "omop_conceptmap")).toBe("ok");
  expect(requested.length).toBe(readsAfterLoad);
  await expect(line(page)).toHaveText(/^Query omop_conceptmap · \d[\d,]* rows · ran/, { timeout: STEP_TIMEOUT });
  // The capped result PAGES like every other one (owner batch 5, 2026-12-05): the table shows one page
  // and the pager names all 5,000 — the cap and the page are two different facts.
  await expect(tableRows(page)).toHaveCount(PAGE_ROWS);
  await expect(page.getByTestId("output-table-range")).toHaveText("1–10 of 5,000");
  await expect(page.getByTestId("output-table-page")).toHaveText("page 1 of 500");
  await page.getByTestId("output-table-last").click();
  await expect(page.getByTestId("output-table-range")).toHaveText("4,991–5,000 of 5,000");
  await expect(page.getByTestId("compose-notice")).toContainText(/first 5000 rows/);
  test.info().annotations.push({
    type: "timing",
    description: `first load ${loadMs} ms to the default node's answer, ${requested.length} parquet request(s) for the whole session`,
  });
});

/**
 * Owner, 2026-12-05: the pending run must be able to say what it is DOING — `Downloading omop_concept_map ·
 * 12.3 of 27.0 MB` (named by the node that reads it) — without turning the loading state back into prose
 * (batch 4's rule). This serves the
 * pinned bytes slowly so the transfer can actually be watched: the line appears beside the spinner, it
 * counts up in MB, the run's own sentence stays the spinner's accessible name, and the status line stays
 * empty throughout.
 */
test("a remote transfer says what it is doing, and how much, beside the spinner", async ({ browser, request }) => {
  const fetched = await request.get(PIN.file_url, { timeout: 300_000 }).catch(() => null);
  test.skip(!fetched || !fetched.ok(), `the pinned map could not be fetched for the slow server (${fetched?.status() ?? "no answer"})`);
  const bytes = new Uint8Array(await fetched!.body());
  const slow = await serveSlowParquet(bytes);
  test.skip(typeof slow === "string", typeof slow === "string" ? slow : "");
  const server = slow as SlowParquet;
  // The pinned URL's request is answered by the throttled copy (both sides HTTPS, so the app's own fetch
  // is unchanged: same URL, same origin, same CORS rules).
  const context = await browser.newContext({ ignoreHTTPSErrors: true });
  const page = await context.newPage();
  try {
    await page.route(PIN.file_url, (route) => route.continue({ url: server.url }));
    const seen: string[] = [];
    const whileVisible: Array<{ progress: string; spinner: string | null; line: string; hints: number }> = [];
    let done = false;
    const watcher = (async () => {
      while (!done) {
        const progress = await page.getByTestId("compose-download-progress").textContent().catch(() => null);
        if (progress) {
          if (!seen.includes(progress)) seen.push(progress);
          if (whileVisible.length < 200) {
            whileVisible.push({
              progress,
              spinner: await page.getByTestId("compose-spinner").getAttribute("aria-label").catch(() => null),
              line: (await page.getByTestId("compose-status-line").textContent().catch(() => null)) ?? "#missing",
              hints: await page.locator(".compose-empty-hint").count().catch(() => -1),
            });
          }
        }
        await new Promise((resolve) => setTimeout(resolve, 120));
      }
    })();
    await page.goto(`/?example=${EXAMPLE}`);
    await page.waitForSelector(".version-badge", { timeout: 240_000 });
    expect(await settled(page, DEFAULT_NODE)).toBe("ok");
    done = true;
    await watcher;

    // The transfer was watched: several distinct lines, each naming the file and its size.
    expect(seen.length, `progress lines seen: ${JSON.stringify(seen)}`).toBeGreaterThan(1);
    for (const line of seen) expect(line).toMatch(/^Downloading omop_conceptmap · \d+\.\d of 27\.0 MB$/);
    // …and the amount GREW (a live count, not one frozen figure).
    const amount = (line: string) => Number(/· (\d+\.\d) of/.exec(line)![1]);
    expect(amount(seen[seen.length - 1])).toBeGreaterThan(amount(seen[0]));
    // Beside the spinner, never instead of it: the run's name is unchanged, the line is empty, no hint.
    for (const sample of whileVisible) {
      expect(sample.spinner).toBe(`Running Query ${DEFAULT_NODE}…`);
      expect(sample.line).toBe("");
      expect(sample.hints).toBe(0);
    }

    // It was the throwaway server that answered, once, and the run then says where the bytes came from.
    expect(server.requests).toBe(1);
    await expectResultRows(page, ROWS[DEFAULT_NODE]);
    expect((await sourceLines(page)).join(" ")).toContain("from network (verified against the pin)");
  } finally {
    await context.close();
    await server.close();
  }
});

/**
 * The cache is an OPTIMISATION with a fixed key (`url + release + md5`), so a warm reload must not touch
 * the network for the file at all — and must still answer the same rows. Measured, not assumed: the
 * request counter is the evidence (zero), and the run report says `from cache`.
 */
test("a warm cache makes a reload cost ZERO parquet requests and answer the same rows", async ({ page }) => {
  test.skip(!(await hfReachable(page)), `HF unreachable: ${DATA_URLS[0]} did not answer`);
  test.skip(process.env.R23_RELAY_PARQUET !== "1", "set R23_RELAY_PARQUET=1 to measure the rows on another port");
  const requested: string[] = [];
  parquetRequests(page, requested);
  await relayTerminologyMap(page);
  const firstStart = Date.now();
  await openExample(page);
  expect(await settled(page, DEFAULT_NODE)).toBe("ok");
  await expectResultRows(page, ROWS[DEFAULT_NODE]);
  const firstMs = Date.now() - firstStart;
  expect(requested.length).toBe(1); // the first load downloaded it (through the app's own fetch)
  expect((await sourceLines(page)).join(" ")).toContain("from network");

  // A real reload: a NEW session (the app holds nothing across pages) with the SAME browser cache.
  const warmStart = Date.now();
  await page.reload();
  await page.waitForSelector(".version-badge", { timeout: 240_000 });
  await expect(page.getByTestId("status-note")).toContainText(`loaded example ${EXAMPLE}`, { timeout: STEP_TIMEOUT });
  expect(await settled(page, DEFAULT_NODE)).toBe("ok");
  const warmMs = Date.now() - warmStart;
  await expectResultRows(page, ROWS[DEFAULT_NODE]); // the same rows, not merely a successful run

  // ZERO parquet requests: the session table was rebuilt from the cached bytes.
  expect(requested.length).toBe(1);
  const [source] = await sourceLines(page);
  expect(source).toContain("from cache (verified against the pin)");
  // Reported, never asserted: the clock belongs to the machine, the request count to the contract.
  test.info().annotations.push({
    type: "timing",
    description: `first load ${firstMs} ms (download + build), warm reload ${warmMs} ms (cached bytes + build), ${requested.length} parquet request(s) in total`,
  });
});

/**
 * The cache is only ever an optimiser, so a DAMAGED entry must be detected and replaced — never used. The
 * damage written here is the SAME LENGTH as the pinned file (27 MB of zeros), so only the md5 can tell it
 * apart: exactly the check the pin exists for.
 */
test("a damaged cache entry is detected, dropped, and the file downloaded again", async ({ page }) => {
  test.skip(!(await hfReachable(page)), `HF unreachable: ${DATA_URLS[0]} did not answer`);
  test.skip(process.env.R23_RELAY_PARQUET !== "1", "set R23_RELAY_PARQUET=1 to measure the rows on another port");
  const requested: string[] = [];
  parquetRequests(page, requested);
  await relayTerminologyMap(page);
  await openExample(page);
  expect(await settled(page, DEFAULT_NODE)).toBe("ok");
  await expectResultRows(page, ROWS[DEFAULT_NODE]);
  const readsAfterFirstLoad = requested.length;
  expect(readsAfterFirstLoad).toBe(1);

  // Write garbage under the key the APP uses (both the key and the cache's name are imported, so this
  // cannot drift from the app): right length, wrong bytes.
  const written = await page.evaluate(
    async ({ cacheName, key, size }) => {
      const cache = await caches.open(cacheName);
      await cache.put(key, new Response(new Uint8Array(size), { headers: { "content-type": "application/octet-stream" } }));
      const stored = await cache.match(key);
      return stored ? (await stored.arrayBuffer()).byteLength : 0;
    },
    { cacheName: SOURCE_CACHE_NAME, key: SOURCE_CACHE_KEY, size: PIN.size_bytes },
  );
  expect(written).toBe(PIN.size_bytes);

  await page.reload();
  await page.waitForSelector(".version-badge", { timeout: 240_000 });
  await expect(page.getByTestId("status-note")).toContainText(`loaded example ${EXAMPLE}`, { timeout: STEP_TIMEOUT });
  expect(await settled(page, DEFAULT_NODE)).toBe("ok");
  await expectResultRows(page, ROWS[DEFAULT_NODE]);

  // It did NOT use the damaged bytes: it went back to the network, and it says why.
  expect(requested.length).toBeGreaterThan(readsAfterFirstLoad);
  const [source] = await sourceLines(page);
  expect(source).toContain("damaged copy");
  expect(source).toContain("from network");
});

test("without the server the concept map fails BY NAME — there is no fallback to a partial map", async ({ page }) => {
  test.skip(!(await hfReachable(page)), `HF unreachable: ${DATA_URLS[0]} did not answer`);
  // The server's own answer for a disallowed origin: a 403 for the file.
  await page.route(PIN.file_url, (route) => route.fulfill({ status: 403, body: "forbidden" }));
  await openExample(page);
  expect(await settled(page, DEFAULT_NODE)).toBe("failed");
  const notice = page.getByTestId("compose-notice");
  await expect(notice).toBeVisible({ timeout: STEP_TIMEOUT });
  const text = (await notice.textContent()) ?? "";
  expect(text).toContain("omop_conceptmap"); // the node that could not run, by name
  expect(text).toContain(PIN.release); // and the pinned file it tried to read
  // A failed run never shows an empty table as if it were an answer.
  await expect(line(page)).not.toHaveText(/· 0 rows · ran/);
});

test("a data file that cannot be read fails the load BY NAME, and nothing is swapped in", async ({ page }) => {
  // One of the three declared files answers 500: the load must name it and leave the workspace alone — no
  // partial dataset, and no silent fall back to anything.
  await page.route(DATA_URLS[1], (route) => route.fulfill({ status: 500, body: "boom" }));
  await page.goto(`/?example=${EXAMPLE}`);
  await page.waitForSelector(".version-badge", { timeout: 240_000 });
  const note = page.getByTestId("status-note");
  await expect(note).toContainText("example load failed", { timeout: STEP_TIMEOUT });
  await expect(note).toContainText(DATA_URLS[1]);
  await expect(note).toContainText("HTTP 500");
  // The canvas never got the example's nodes: nothing was swapped in from a half-read dataset.
  await expect(page.locator('[role="option"][data-testid="sqlquery-tab-query-drug_exposure"]')).toHaveCount(0);
});

/**
 * Owner, 2026-12-04: "a pending run must show a spinner, not prose". The slow OMOP nodes used to sit in
 * "Run the view to see results. / Not run yet." for 15–35 s. The results area now shows the app's own
 * spinner — for the SLOW run (the load's own `drug_exposure`, which builds the session's tables) and for
 * a FAST one (a node switch whose engine time is a fraction of a second). The state comes from the run's
 * own state, never from a timer.
 *
 * Owner batch 4 (2026-12-04): the pending state is the spinner and NOTHING else — no sentence, no dashed
 * box — so the run's name is the spinner's accessible name (`runningLine`) rather than visible text, and
 * the status element carries `data-pending-node`. `journey-compose-pending.spec.ts` pins the same two
 * rules on the fast CMS125 workspace.
 */
test("a run in flight shows a spinner and the node it is running — for a slow node and a fast one", async ({ page }) => {
  test.skip(!(await hfReachable(page)), `HF unreachable: ${DATA_URLS[0]} did not answer`);
  await relayTerminologyMap(page);
  /** Every running line and every line of the not-run prose the results area showed, from now on. */
  const watch = async () => {
    await page.evaluate(() => {
      const w = window as unknown as { __omopProbe: { running: string[]; prose: string[] } };
      w.__omopProbe = { running: [], prose: [] };
      const read = () => {
        const running = document.querySelector('[data-testid="compose-spinner"]')?.getAttribute("aria-label");
        if (running) w.__omopProbe.running.push(running);
        const area = document.querySelector('[data-testid="console-node-results"]')?.textContent ?? "";
        if (area.includes("Not run yet.") || area.includes("Run the view to see results.")) w.__omopProbe.prose.push(area.slice(0, 120));
      };
      read();
      new MutationObserver(read).observe(document.body, { childList: true, subtree: true, characterData: true });
    });
  };
  const seen = async () => page.evaluate(() => (window as unknown as { __omopProbe: { running: string[]; prose: string[] } }).__omopProbe);

  // THE SLOW ONE: the node the example opens on, whose first run builds every session table it reads.
  await page.goto(`/?example=${EXAMPLE}`);
  await page.waitForSelector(".version-badge", { timeout: 240_000 });
  await watch();
  await expect(page.getByTestId("status-note")).toContainText(`loaded example ${EXAMPLE}`, { timeout: 300_000 });
  await expect(page.getByTestId("compose-spinner")).toHaveAttribute("aria-label", `Running Query ${DEFAULT_NODE}…`, { timeout: STEP_TIMEOUT });
  expect(await settled(page, DEFAULT_NODE)).toBe("ok");
  await expectResultRows(page, ROWS[DEFAULT_NODE]);
  const slow = await seen();
  expect(slow.running).toContain(`Running Query ${DEFAULT_NODE}…`);
  // No intermediate prose while it ran: neither hedge was ever on screen.
  expect(slow.prose).toEqual([]);
  // …and once it settled, the running state is gone and the rows are the answer.
  await expect(page.getByTestId("results-running")).toHaveCount(0);
  await expect(page.getByTestId("compose-spinner")).toHaveCount(0);

  // THE FAST ONE: a node switch. The engine answers in a fraction of a second, and the spinner still
  // appears (the state is the run's, not a delay) and is then replaced by that node's rows.
  await watch();
  const before = Number(await status(page).getAttribute("data-run-seq"));
  await row(page, "query", "person").click();
  await expect.poll(async () => Number(await status(page).getAttribute("data-run-seq")), { timeout: STEP_TIMEOUT }).toBeGreaterThan(before);
  expect(await settled(page, "person")).toBe("ok");
  await expectResultRows(page, ROWS.person);
  const fast = await seen();
  expect(fast.running, "the fast node never showed the spinner").toContain("Running Query person…");
  expect(fast.prose).toEqual([]);
  await expect(page.getByTestId("results-running")).toHaveCount(0);
});

/**
 * Owner, 2026-12-04: "precompute the remote map ONCE, not per query" — every Query used to rebuild the
 * deduplicated map (`SELECT DISTINCT` over 3.3 M rows) and its supplement anti-join. The session now holds
 * the map as a plain TABLE (`omop_conceptmap`), built by the first run that needs it, and later runs read
 * it: the run says so under ③ Execute ("How this ran"), and the row counts never move.
 */
test("the concept map is built once per session, and every later node reads the table", async ({ page }) => {
  test.skip(!(await hfReachable(page)), `HF unreachable: ${DATA_URLS[0]} did not answer`);
  await relayTerminologyMap(page);
  await openExample(page);
  // The FIRST run of a session is the one that BUILDS the deduplicated map, so it is the slow one — and
  // the run says so, with the build's own cost (`precomputed once in 26.4 s`), instead of leaving a
  // 26-second "ran" figure unexplained on the node.
  expect(await settled(page, DEFAULT_NODE)).toBe("ok");
  await expectResultRows(page, ROWS[DEFAULT_NODE]);
  const held = page.getByTestId("compose-session-table-omop_conceptmap");
  await expect(held).toHaveAttribute("data-status", "held");
  await expect(held).toContainText("as a session table");
  await expect(held).toContainText(/precomputed once in \d+\.\d s/);

  // A second node reads the SAME map table: no rebuild, and it says so.
  expect(await runNode(page, "query", "visit_occurrence")).toBe("ok");
  await expectResultRows(page, ROWS.visit_occurrence);
  await expect(held).toHaveAttribute("data-status", "reused");
  await expect(held).toContainText("reused for this session");
});

/**
 * Owner, 2026-12-05: "the populated nodes must be back at the pre-regression numbers" — and the risk this
 * guards is that the map's `SELECT DISTINCT` / supplement union / anti-join creeps back into every reader,
 * which looks identical from outside (same rows, same report) and only shows up as ~25 s per query.
 *
 * WHY 5 s IS SAFE ON CI: the measured steady-state cost of every map-reading node on this host is 0.2–0.3 s
 * (nine nodes, cold and warm), i.e. the ceiling leaves ~17× headroom on the slowest one; a CI box several
 * times slower still passes, while a re-deduplicated map (≈20–30 s here) cannot. A build is deliberately
 * NOT asserted against this number: it is a session-sized operation (26.4 s measured) that no threshold
 * can separate from a loaded machine — it is pinned by the `compose-session-table` line and by
 * `tests/unit/composeMapOnce.test.ts` instead.
 */
test("a map-reading node's steady-state run is fast — the map is not re-deduplicated per query", async ({ page }) => {
  test.skip(!(await hfReachable(page)), `HF unreachable: ${DATA_URLS[0]} did not answer`);
  test.skip(process.env.R23_RELAY_PARQUET !== "1", "set R23_RELAY_PARQUET=1 to measure the rows on another port");
  await relayTerminologyMap(page);
  await openExample(page);
  expect(await settled(page, DEFAULT_NODE)).toBe("ok"); // the session's one build happens here
  const ranSeconds = async (): Promise<number> => {
    const text = (await line(page).textContent()) ?? "";
    const match = /ran ([\d.]+) s/.exec(text);
    expect(match, `the status line says no time: ${text}`).not.toBeNull();
    return Number(match![1]);
  };
  const built = await ranSeconds();
  await expect(page.getByTestId("compose-session-table-omop_conceptmap")).toHaveAttribute("data-status", "held");

  // The SAME node again: the table is held, so this is the steady state every later run sees.
  expect(await runNode(page, "query", DEFAULT_NODE)).toBe("ok");
  await expectResultRows(page, ROWS[DEFAULT_NODE]);
  await expect(page.getByTestId("compose-session-table-omop_conceptmap")).toHaveAttribute("data-status", "reused");
  const steady = await ranSeconds();
  expect(steady, `Query ${DEFAULT_NODE} took ${steady} s with the map held (the build took ${built} s)`).toBeLessThan(5);

  // …and the other populated nodes are in the same class.
  for (const label of ["person", "visit_occurrence"] as const) {
    expect(await runNode(page, "query", label)).toBe("ok");
    await expectResultRows(page, ROWS[label]);
    const seconds = await ranSeconds();
    expect(seconds, `Query ${label} took ${seconds} s with the map held`).toBeLessThan(5);
  }
  test.info().annotations.push({
    type: "timing",
    description: `map build on the first run ${built} s; steady-state runs: ${DEFAULT_NODE} ${steady} s, person/visit_occurrence < 5 s`,
  });
});

/**
 * Owner batch 9 (2026-12-05): "show the EXECUTED SQL by default. The SQL tab shows the authored statement,
 * which still contains read_parquet('<url>') even though the run substituted a session table — that is why
 * the owner 'still sees the omop_conceptmap query read from a remote parquet file'. Show what actually ran
 * … and keep the authored form reachable with a small toggle".
 */
test("the SQL tab shows the EXECUTED statement — the session table, never the URL — with the authored form behind a toggle (owner batch 9)", async ({ page }) => {
  test.skip(!(await hfReachable(page)), `HF unreachable: ${DATA_URLS[0]} did not answer`);
  test.skip(process.env.R23_RELAY_PARQUET !== "1", "set R23_RELAY_PARQUET=1 to read the rows on another port");
  await relayTerminologyMap(page);
  await openExample(page);
  expect(await settled(page, DEFAULT_NODE)).toBe("ok");

  await page.getByTestId("console-tab-sql").click();
  // Default = what RAN. Nothing on the surface names the remote file: the CREATE VIEWs and the statement
  // all read the session's table.
  const executed = (await page.getByTestId("sql-view").textContent()) ?? "";
  expect(executed).toContain("-- ① Generated");
  expect(executed).toContain("-- ③ Executed");
  expect(executed).toContain("__cr_remote_");
  expect(executed).not.toContain(PIN.file_url);
  expect(executed).not.toContain("read_parquet('https://");
  await expect(page.getByTestId("sql-view-frame")).toHaveAttribute("data-form", "executed");
  // The per-view CREATE rows under ① ("the held-view CREATE that ran") are executed too.
  const howItRan = (await page.getByTestId("compose-how-it-ran").textContent()) ?? "";
  expect(howItRan).not.toContain(PIN.file_url);

  // The authored form is one click away — and it is the document's own text, `read_parquet('<url>')` and all.
  const forms = page.getByTestId("sql-view-forms");
  await expect(forms).toBeVisible();
  await page.getByTestId("sql-view-form-authored").click();
  await expect(page.getByTestId("sql-view-form-authored")).toHaveAttribute("aria-pressed", "true");
  const authored = (await page.getByTestId("sql-view").textContent()) ?? "";
  expect(authored).toContain(`read_parquet('${PIN.file_url}')`);
  expect(authored).not.toContain("__cr_remote_");
  await expect(page.getByTestId("sql-view-frame")).toHaveAttribute("data-form", "authored");

  // …and back: the default is what ran, and a NEW run starts there too.
  await page.getByTestId("sql-view-form-executed").click();
  await expect(page.getByTestId("sql-view")).not.toContainText(PIN.file_url);
  await page.getByTestId("console-tab-results").click();
  expect(await runNode(page, "query", "visit_occurrence")).toBe("ok");
  await page.getByTestId("console-tab-sql").click();
  await expect(page.getByTestId("sql-view-frame")).toHaveAttribute("data-form", "executed");
  expect((await page.getByTestId("sql-view").textContent()) ?? "").not.toContain(PIN.file_url);

  // A run that substituted NOTHING has one form and no toggle: `person`'s own statement has no remote read,
  // but it depends on the map, so pick `death` — no concept-map join at all.
  await page.getByTestId("console-tab-results").click();
  expect(await runNode(page, "query", "death")).toBe("ok");
  await page.getByTestId("console-tab-sql").click();
  await expect(page.getByTestId("sql-view-forms")).toHaveCount(0);
});

/**
 * Owner batch 9 (2026-12-05): "load declared remote sources when an example/workspace opens, not on the
 * first node that reads them … so the first node run is not the one paying for it. Keep: once per session,
 * the built-table cache, verification, the loud failure naming the file, and NO duplicate load when the
 * first run then executes. … Measure the example's open time before/after and the first node run's time
 * before/after."
 *
 * The promise pinned here: the file is loaded while the workspace OPENS (its own line, with its own cost),
 * exactly ONE transfer happens for the whole session, and a node run afterwards costs ZERO parquet requests
 * and says the session's copy was reused.
 */
test("the example loads its declared source when it OPENS, and a node run afterwards transfers nothing (owner batch 9)", async ({ page }) => {
  test.skip(!(await hfReachable(page)), `HF unreachable: ${DATA_URLS[0]} did not answer`);
  await relayTerminologyMap(page);
  const requested: string[] = [];
  parquetRequests(page, requested);
  const started = Date.now();
  await openExample(page);
  // The load is the OPEN's own work: its line is on screen before any node has been asked for a second time.
  const prefetch = page.getByTestId("compose-source-prefetch");
  await expect(prefetch).toBeVisible({ timeout: STEP_TIMEOUT });
  const loaded = page.getByTestId("compose-source-prefetch-line");
  await expect(loaded).toHaveCount(1, { timeout: STEP_TIMEOUT });
  const loadLine = (await loaded.textContent()) ?? "";
  const loadMs = Date.now() - started;
  expect(loadLine).toContain("omop_conceptmap");
  expect(loadLine).toContain(PIN.release);
  expect(loadLine).toMatch(/from (network|cache) \(verified against the pin\)/);
  // The load states what it cost when THIS session built the table (`precomputed once in n s`).
  if (/from (network|cache)/.test(loadLine) && !/reused for this session/.test(loadLine)) {
    expect(loadLine).toMatch(/precomputed once in \d+\.\d s/);
  }
  // Exactly ONE transfer for the whole session — the run that reads the file first never downloads it again.
  expect(requested).toEqual([PIN.file_url]);

  // The first node run after the open: no transfer at all, and the run says the session's copy was reused.
  expect(await settled(page, DEFAULT_NODE)).toBe("ok");
  await expectResultRows(page, ROWS[DEFAULT_NODE]);
  expect(requested.length).toBe(1);
  const runStarted = Date.now();
  expect(await runNode(page, "query", "person")).toBe("ok");
  const runMs = Date.now() - runStarted;
  expect(requested.length).toBe(1);
  const [source] = await sourceLines(page);
  expect(source).toContain("reused for this session");

  test.info().annotations.push({
    type: "timing",
    description: `open → declared source loaded ${(loadMs / 1000).toFixed(1)} s (${requested.length} parquet request); first node ${DEFAULT_NODE} and person after the load: ${runMs} ms, 0 parquet requests`,
  });
});
