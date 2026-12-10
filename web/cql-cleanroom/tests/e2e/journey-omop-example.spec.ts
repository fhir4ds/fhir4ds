/**
 * The OMOP example over the terminology server's TRANSLATED concept map (owner, 2026-12-05).
 *
 * The 27 MB Athena Parquet file is gone, and so is any materialised table (owner, 2026-12-07). The map is
 * the terminology server's answer for the codes THIS data carries: the app collects them at load, translates
 * them in batches of 500 (`ConceptMap/$translate`), and inserts the answer as ONE `ConceptMap` resource
 * (`id: athena-crosswalk`) into the same `resources` table every other resource lives in. The `concept_map`
 * View flattens it and the `athena_concept_map` Query reads the View. So these journeys assert:
 *
 *  - a cold load issues TRANSLATION requests (one per 500 codes) and NO Parquet request at all;
 *  - the count is reported ONCE (`Translated N of M codes; K could not be mapped`), during the load;
 *  - an unchanged dataset issues ZERO requests on a reload (the result is cached by dataset + release +
 *    code set);
 *  - the map holds only the codes the server MAPPED: a code it has no correspondence for is COUNTED and
 *    ABSENT from the resource, so it answers concept id 0 at the join, never as a fabricated map row;
 *  - a node's SQL tab shows EXACTLY ONE statement: what ran. No header, no `Executed | Authored` toggle,
 *    no URL anywhere.
 *
 * The terminology demo server answers only origins on its allow-list (fhir4ds.com and the loopback ports
 * 3000 / 5177 / 5190 / 5191). These journeys therefore run on **port 3000** (a temporary Playwright config
 * with baseURL 3000), so the REAL origin policy is exercised — there is no relay, and a 403 would be a
 * failure here rather than something a harness papered over.
 */
import { expect, test, type Page } from "@playwright/test";
import { relayTranslations } from "./translateRelay";

const STEP_TIMEOUT = 240_000;
const EXAMPLE = "omop-workspace";
const DEFAULT_NODE = "drug_exposure";

/**
 * The rows the dataset the example declares answers (measured 2026-12-06 against HF `main`, 2,770
 * resources after the ConceptMaps are dropped: the same 2,823 lines it always had, minus 3 ConceptMaps,
 * de-duplicated by (resourceType, id)).
 */
const ROWS: Record<string, number> = { drug_exposure: 1461, person: 25, visit_occurrence: 1284, condition_occurrence: 0 };
/**
 * The map node's own answer: the 71 codes the server mapped + the 7 FHIR-vocabulary anchors. Measured in
 * chromium 2026-12-07 (it was 81 while the map also carried a row per UNMAPPED code, with concept id 0 —
 * the resource holds mappings only, so those 8 rows are gone and the anchors are no longer duplicates).
 */
const MAP_ROWS = 78;
/** The three data files the example declares (the viewing room's own names). */
const DATA_FILES = ["patient-resources.ndjson", "encounter-resources.ndjson", "medication-resources.ndjson"];
const DATA_URLS = DATA_FILES.map((name) => `https://huggingface.co/datasets/fhir4ds/omop-demo/resolve/main/${name}`);
const TRANSLATE_URL = "**/fhir";

const row = (page: Page, kind: "view" | "query", label: string) => page.getByTestId(`sqlquery-tab-${kind}-${label}`);

/**
 * The terminology demo server answers only the origins on its allow-list, so a run off those ports needs the
 * relay — for EVERY test, not only the ones that boot through `?example=` (the File ▸ Recent Workspaces
 * picker loads the same workspace and would otherwise run with the server's 403). `CONCEPT_MAP_RELAY` unset
 * installs nothing: on an allow-listed port (3000 / 5177 / 5190 / 5191) these journeys exercise the server's
 * real origin policy.
 */
test.beforeEach(async ({ page }) => {
  await relayTranslations(page);
});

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
  // The translation relay is installed for every test in this file (`test.beforeEach` above).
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

/** Every `$translate` request the page makes, from now on — the operation, counted at the browser. */
function countTranslations(page: Page): { requests: () => number } {
  let count = 0;
  page.on("request", (request) => {
    if (request.method() !== "POST" || !request.url().includes("/fhir")) return;
    const body = request.postData() ?? "";
    if (body.includes("ConceptMap/$translate")) count += 1;
  });
  return { requests: () => count };
}

/** Every Parquet request the page makes — there must never be one again. */
function countParquet(page: Page): { requests: () => number } {
  let count = 0;
  page.on("request", (request) => {
    if (request.url().includes(".parquet")) count += 1;
  });
  return { requests: () => count };
}

test("a cold load translates this data's codes in ONE batch request, reads NO parquet, and says the count once", async ({ page }) => {
  test.skip(!(await hfReachable(page)), `HF unreachable: ${DATA_URLS[0]} did not answer`);
  await page.route("**/huggingface.co/datasets/**", (route) => route.continue());
  const translations = countTranslations(page);
  const parquet = countParquet(page);

  await openExample(page);

  // The ONE line, in the app's status bar (a notice during the load, never above a node's results). It is
  // the signal that the resolution LANDED: the load's own note is set before the resolution starts, so a
  // count read at that moment would be a race (measured: 0 requests one instant, 1 the next).
  const report = page.getByTestId("concept-translation-report");
  await expect(report).toBeVisible({ timeout: STEP_TIMEOUT });
  await expect(report).toHaveText(/^Translated 71 of 79 codes; 8 could not be mapped$/, { timeout: STEP_TIMEOUT });

  // 79 distinct codes the data carries, one batch of 500. The map is never downloaded.
  expect(translations.requests(), "the load did not translate the dataset's codes").toBe(1);
  expect(parquet.requests(), "something still reads a Parquet map").toBe(0);
  // …and it is NOT repeated over the results.
  await expect(page.getByTestId("compose-notice")).toHaveCount(0);
  expect(await settled(page, DEFAULT_NODE)).toBe("ok");
  await expectResultRows(page, ROWS[DEFAULT_NODE]);
});

test("a reload of the same dataset issues ZERO translation requests and answers the same rows", async ({ page }) => {
  test.skip(!(await hfReachable(page)), `HF unreachable: ${DATA_URLS[0]} did not answer`);
  await page.route("**/huggingface.co/datasets/**", (route) => route.continue());
  // One context, two loads: the Cache API holds the resolved code set across the reload.
  await openExample(page);
  expect(await settled(page, DEFAULT_NODE)).toBe("ok");
  await expectResultRows(page, ROWS[DEFAULT_NODE]);

  const translations = countTranslations(page);
  const parquet = countParquet(page);
  await openExample(page);
  expect(await settled(page, DEFAULT_NODE)).toBe("ok");
  await expectResultRows(page, ROWS[DEFAULT_NODE]);
  // The promise: the code set is CACHED, so the reload asks the server NOTHING and downloads nothing.
  expect(translations.requests(), "a warm load asked the server again").toBe(0);
  expect(parquet.requests()).toBe(0);
  // The page did resolve the map again (a reloaded page has a new engine), from the cache — same answer,
  // and the count is stated once for THAT resolution, in the status bar.
  await expect(page.getByTestId("concept-translation-report")).toHaveText(/^Translated 71 of 79 codes; 8 could not be mapped$/);
});

test("the map node answers from the concept_map View: vocabulary names, concept ids, and the anchors", async ({ page }) => {
  test.skip(!(await hfReachable(page)), `HF unreachable: ${DATA_URLS[0]} did not answer`);
  await page.route("**/huggingface.co/datasets/**", (route) => route.continue());
  await openExample(page);
  expect(await runNode(page, "query", "athena_concept_map")).toBe("ok");
  await expectResultRows(page, MAP_ROWS);
  // A row is a SYSTEM, a code and the concept id the server answered: the map names no vocabulary
  // (REV-006 — the library's reducing Queries own the priority), so the first column is a code system.
  const cells = await page.getByTestId("output-table").locator("tbody tr").first().innerText();
  expect(cells).toMatch(/^(http|urn:oid)/);
  expect(cells).not.toMatch(/RxNorm|CVX|SNOMED/);
  // The SQL names the VIEW and nothing else: no URL, no read_parquet, no dependency on a dataset map.
  await page.getByTestId("console-tab-sql").click();
  const sql = await page.getByTestId("sql-view").innerText();
  expect(sql).toContain('"concept_map"');
  expect(sql).not.toContain("read_parquet");
  // The systems it names ARE URIs (that is what a code system looks like); what must never appear is a
  // FILE — the server's Parquet URL went with the download.
  expect(sql).not.toContain(".parquet");
  expect(sql).not.toContain("fhir4ds-terminology-demo-server");
});

test("a code the server has no correspondence for is counted, and the map holds no row for it", async ({ page }) => {
  test.skip(!(await hfReachable(page)), `HF unreachable: ${DATA_URLS[0]} did not answer`);
  await page.route("**/huggingface.co/datasets/**", (route) => route.continue());
  await openExample(page);
  // The report counted them: 8 of this data's 79 codes. The server refuses every v3-ActCode,
  // administrative-gender and dose-rate-type code; the anchors answer the 5 that have an OMOP standard
  // concept, so 3 stay unmapped (v3-ActCode HH + VR, dose-rate-type 'ordered').
  await expect(page.getByTestId("concept-translation-report")).toHaveText(/8 could not be mapped/, { timeout: STEP_TIMEOUT });
  expect(await runNode(page, "query", "athena_concept_map")).toBe("ok");
  await expectResultRows(page, MAP_ROWS);
  // The map holds MAPPINGS: a code the server refused is absent from the ConceptMap resource, so it never
  // appears as a row carrying concept id 0. What it answers is 0 AT THE JOIN (a LEFT JOIN with no match) —
  // the OMOP "no matching concept", never a fabricated target in the map. Walked over every page: the rows
  // are not sorted, so page 1 alone is not evidence.
  const zeros = await conceptIdZeros(page);
  expect(zeros, "a map row carries a fabricated concept id 0").toBe(0);
});

/** How many `concept_id` cells of the current result read exactly `0`, across EVERY page. */
async function conceptIdZeros(page: Page): Promise<number> {
  const columnOf = async () =>
    page.evaluate(() => {
      const table = document.querySelector('[data-testid="output-table"]');
      if (!table) return -1;
      const headers = Array.from(table.querySelectorAll("thead th")).map((th) => th.textContent ?? "");
      return headers.indexOf("concept_id");
    });
  const at = await columnOf();
  if (at < 0) return 0;
  const countZeros = async () =>
    page.evaluate((index) => {
      const table = document.querySelector('[data-testid="output-table"]')!;
      return Array.from(table.querySelectorAll("tbody tr")).filter(
        (tr) => (tr.querySelectorAll("td")[index]?.textContent ?? "").trim() === "0",
      ).length;
    }, at);
  let total = await countZeros();
  for (let guard = 0; guard < 40; guard += 1) {
    const next = page.getByTestId("output-table-next");
    if ((await next.count()) === 0 || (await next.isDisabled())) break;
    await next.click();
    total += await countZeros();
  }
  return total;
}

test("without the terminology server the concept map fails BY NAME — there is no fallback to 0", async ({ page }) => {
  test.skip(!(await hfReachable(page)), `HF unreachable: ${DATA_URLS[0]} did not answer`);
  await page.route("**/huggingface.co/datasets/**", (route) => route.continue());
  // The server is unreachable from the first request on: the resolution cannot answer, and the app says
  // which operation and which endpoint — never a table of zeros that reads like a mapped dataset.
  await page.route(TRANSLATE_URL, (route) => route.abort("connectionrefused"));
  await page.goto(`/?example=${EXAMPLE}`);
  await page.waitForSelector(".version-badge", { timeout: 240_000 });
  const failure = page.getByTestId("concept-translation-error");
  await expect(failure).toBeVisible({ timeout: STEP_TIMEOUT });
  await expect(failure).toContainText("ConceptMap/$translate");
  await expect(failure).toContainText("fhir4ds-terminology-demo-server.hf.space");
  // A node that reads the map stops rather than answering without one — naming the ConceptMap the run
  // needed, not a table.
  expect(await settled(page, DEFAULT_NODE)).toBe("failed");
  await expect(page.getByTestId("compose-notice")).toContainText("ConceptMap");
});

test("a map-reading node's steady-state run is fast: it reads a resolved View, it does not rebuild a map", async ({ page }) => {
  test.skip(!(await hfReachable(page)), `HF unreachable: ${DATA_URLS[0]} did not answer`);
  await page.route("**/huggingface.co/datasets/**", (route) => route.continue());
  await openExample(page);
  test.setTimeout(900_000);
  expect(await settled(page, DEFAULT_NODE)).toBe("ok");
  for (const label of ["person", "visit_occurrence", "drug_exposure"]) {
    expect(await runNode(page, "query", label)).toBe("ok");
    // The engine's own figure, from the run's statistics: `ran 0.2 s`. Measured 0.1–0.4 s on this host;
    // 5 s leaves ~12x headroom for a slower runner while a rebuilt map would be 20–30 s.
    const shown = (await line(page).innerText()).match(/ran ([\d.]+) s/);
    expect(shown, `${label}: no engine time on the line`).not.toBeNull();
    expect(Number(shown![1]), `${label} took ${shown![1]} s`).toBeLessThan(5);
  }
});

test("the OMOP example fetches its data, opens on drug_exposure, and every table is a View or a Query", async ({ page }) => {
  test.skip(!(await hfReachable(page)), `HF unreachable: ${DATA_URLS[0]} did not answer`);
  await page.route("**/huggingface.co/datasets/**", (route) => route.continue());
  await openExample(page);

  // The data came over the network: the three declared files, and NO resource rode in the package.
  const note = (await page.getByTestId("status-note").textContent()) ?? "";
  expect(note).toContain("from 3 data files");

  // The canvas is the workspace's one set of Views and Queries: 15 Views and 10 Queries, listed flat — the
  // mapping's 13 (with no vocabulary in them) plus `medication` and `concept_map`, the View over the resolved
  // ConceptMap resource.
  const nodes = page.locator('[role="option"][data-testid^="sqlquery-tab-"]');
  await expect(nodes).toHaveCount(25);
  for (const label of [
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
    "medication",
    "concept_map",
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
    "athena_concept_map",
  ]) {
    await expect(row(page, "query", label)).toBeVisible();
  }
  // Neither the retired View nor a dataset ConceptMap node exists any more.
  await expect(row(page, "view", "dataset_conceptmap")).toHaveCount(0);
  await expect(row(page, "query", "omop_conceptmap")).toHaveCount(0);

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
    new RegExp(`^Query ${DEFAULT_NODE} · ${ROWS[DEFAULT_NODE]} rows · ran`),
  );
});

test("the SQL tab shows EXACTLY ONE statement — what ran — with no header, no toggle and no URL", async ({ page }) => {
  test.skip(!(await hfReachable(page)), `HF unreachable: ${DATA_URLS[0]} did not answer`);
  await page.route("**/huggingface.co/datasets/**", (route) => route.continue());
  await openExample(page);
  expect(await runNode(page, "query", DEFAULT_NODE)).toBe("ok");
  await page.getByTestId("console-tab-sql").click();
  const view = page.getByTestId("sql-view");
  await expect(view).toBeVisible({ timeout: STEP_TIMEOUT });
  const sql = await view.innerText();

  // ONE statement: no `① Generated` block above it, no `③ Executed` marker, no authored/executed pair.
  expect(sql).not.toContain("-- ① Generated");
  expect(sql).not.toContain("-- ③ Executed");
  expect(sql).not.toContain("read_parquet");
  expect(sql).not.toMatch(/https?:\/\/\S+\.parquet/);
  // The statement is the node's own: it joins the resolved map table by name, and the map's OWN
  // (system, code) columns decide membership — there is no per-table `source_system IN (...)` filter.
  // That filter belonged to the divergence layer the example no longer has: the generator copied the
  // mapping and appended a hardcoded system list to every concept-map join, so a coding whose system the
  // list did not name could not resolve. Crosswalk membership decides here instead.
  expect(sql).toContain('"athena_concept_map"');
  expect(sql).not.toContain("source_system IN (");
  // Membership is the join itself: the event's coding (or the one the `medication` View resolved the
  // reference to) is looked up in the map on the map's own source_system + concept_code.
  expect(sql).toContain("m.source_system = COALESCE(u.source_system, md.source_system)");
  // And vocabulary priority is the REDUCTION — the ORDER BY of the one-row-per-event window — never a
  // filter on the events: a coding that resolves wins whatever its vocabulary, priority only breaks ties.
  expect(sql).toMatch(/QUALIFY ROW_NUMBER\(\) OVER \([\s\S]*ORDER BY[\s\S]*vocabulary_priority/);

  // No toggle, and no provenance header over the statement.
  await expect(page.getByTestId("sql-view-forms")).toHaveCount(0);
  await expect(page.getByTestId("console-sql-what")).toHaveCount(0);
  // "How this ran" is still the plan's detail, under the statement.
  await expect(page.getByTestId("compose-how-it-ran")).toBeVisible();
});

test("the example's data files are read ONCE per load, and a node run reads nothing again", async ({ page }) => {
  test.skip(!(await hfReachable(page)), `HF unreachable: ${DATA_URLS[0]} did not answer`);
  // Owner, 2026-12-04: "im getting 0 rows … it is also very slow to execute each one". Measured before this
  // rule: the three files were fetched TWICE on every boot (React StrictMode mounts the app twice, so
  // `loadExample` ran twice and read 10 MB twice), and the owner counted FOUR across a session (a boot that
  // reloads once, e.g. the COOP/COEP service worker installing, doubles that again).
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

test("a table this dataset has no resources for says WHICH resource is missing", async ({ page }) => {
  test.skip(!(await hfReachable(page)), `HF unreachable: ${DATA_URLS[0]} did not answer`);
  // Owner, 2026-12-04: "im getting 0 rows from any of the omop views/queries" — with nothing on screen saying
  // why. The dataset the example declares carries Patient, Encounter and medication resources only, so
  // condition_occurrence answers 0 rows; the results area must SAY that, from the dataset's own counts.
  await openExample(page);
  expect(await settled(page, DEFAULT_NODE)).toBe("ok");

  expect(await runNode(page, "query", "condition_occurrence")).toBe("ok");
  await expect(line(page)).toHaveText(/^Query condition_occurrence · 0 rows · ran/, { timeout: STEP_TIMEOUT });
  // The sentence names the ONE type this node reads that the dataset has none of. It used to add
  // `ConceptMap`, because the map is staged BESIDE the loaded dataset; a workspace that declares a
  // concept-map `source` derives that resource, so a node that joins the map reads data that IS there
  // (`lib/emptyResult.ts` `derived`).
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
  await item.click();
  await expect(page.getByTestId("status-note")).toContainText(`loaded example ${EXAMPLE}`, { timeout: STEP_TIMEOUT });
  await expect(row(page, "query", DEFAULT_NODE)).toHaveAttribute("aria-selected", "true", { timeout: STEP_TIMEOUT });
  expect(await settled(page, DEFAULT_NODE)).toBe("ok");
});

test("a run in flight shows a spinner and the node it is running — for a slow node and a fast one", async ({ page }) => {
  test.skip(!(await hfReachable(page)), `HF unreachable: ${DATA_URLS[0]} did not answer`);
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
