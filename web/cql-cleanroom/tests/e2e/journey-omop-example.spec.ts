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

const STEP_TIMEOUT = 240_000;
const EXAMPLE = "omop-workspace";
const DEFAULT_NODE = "drug_exposure";

/** The rows the dataset the example declares answers (measured 2026-12-04 against HF `main`, 2772 resources). */
const ROWS: Record<string, number> = { drug_exposure: 1461, person: 25, visit_occurrence: 1284, condition_occurrence: 0 };

const HERE = path.dirname(fileURLToPath(import.meta.url));
const REPO_ROOT = path.resolve(HERE, "../../../..");
const PIN = JSON.parse(
  readFileSync(path.join(REPO_ROOT, "web/viewing-room/scripts/omop_concept_map_pin.json"), "utf8"),
) as { file_url: string; release: string };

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
  await expect(page.getByTestId("empty-result-reason")).toHaveText(
    /^This dataset has no Condition resource \(0 loaded\), so Query condition_occurrence answers no rows\.$/,
  );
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

test("the concept map is read from the pinned server file", async ({ page }) => {
  test.skip(!(await hfReachable(page)), `HF unreachable: ${DATA_URLS[0]} did not answer`);
  test.skip(
    process.env.R23_RELAY_PARQUET !== "1",
    "the terminology demo server allows only fhir4ds.com, localhost:3000 and ports 5177/5190/5191; set R23_RELAY_PARQUET=1 to measure the rows on another port",
  );
  // The listener is attached BEFORE the boot: the map is read once per SESSION now (owner, 2026-12-04 —
  // the deduplicated table is built by the first run that needs it), so the read belongs to the load's own
  // run, not to the node the test clicks afterwards.
  const requested: string[] = [];
  page.on("request", (request) => {
    if (/\.parquet(\?|$)/.test(request.url())) requested.push(request.url());
  });
  await relayTerminologyMap(page);
  await openExample(page);
  expect(await settled(page, DEFAULT_NODE)).toBe("ok");

  // The engine asks the PINNED file, and only it — the release the generator pinned; the descriptor is
  // never called by the browser.
  expect(requested.length).toBeGreaterThan(0);
  expect(new Set(requested)).toEqual(new Set([PIN.file_url]));
  const descriptor = PIN.file_url.slice(0, PIN.file_url.lastIndexOf("/"));
  expect(requested.every((url) => url.startsWith(descriptor))).toBe(true);

  // …and it answers: the map is 3.3 million rows, capped by the run (never a silent cut — the notice says so).
  // A SECOND run of that node reads the session's TABLE: not one more request.
  const readsAfterLoad = requested.length;
  expect(await runNode(page, "query", "omop_conceptmap")).toBe("ok");
  expect(requested.length).toBe(readsAfterLoad);
  await expect(line(page)).toHaveText(/^Query omop_conceptmap · \d[\d,]* rows · ran/, { timeout: STEP_TIMEOUT });
  // The capped result PAGES like every other one (owner batch 5, 2026-12-05): the table shows one page
  // and the pager names all 5,000 — the cap and the page are two different facts.
  await expect(tableRows(page)).toHaveCount(PAGE_ROWS, { timeout: STEP_TIMEOUT });
  await expect(page.getByTestId("output-table-range")).toHaveText("1–10 of 5,000");
  await expect(page.getByTestId("output-table-page")).toHaveText("page 1 of 500");
  await page.getByTestId("output-table-last").click();
  await expect(page.getByTestId("output-table-range")).toHaveText("4,991–5,000 of 5,000");
  await expect(page.getByTestId("compose-notice")).toContainText(/first 5000 rows/);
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
  expect(await settled(page, DEFAULT_NODE)).toBe("ok");
  await expectResultRows(page, ROWS[DEFAULT_NODE]);
  const held = page.getByTestId("compose-session-table-omop_conceptmap");
  await expect(held).toHaveAttribute("data-status", "held");
  await expect(held).toContainText("as a session table");
  await expect(held).toContainText("built once");

  // A second node reads the SAME map table: no rebuild, and it says so.
  expect(await runNode(page, "query", "visit_occurrence")).toBe("ok");
  await expectResultRows(page, ROWS.visit_occurrence);
  await expect(held).toHaveAttribute("data-status", "reused");
  await expect(held).toContainText("reused for this session");
});
