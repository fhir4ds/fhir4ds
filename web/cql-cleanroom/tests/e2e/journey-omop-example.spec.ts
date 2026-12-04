/**
 * The OMOP example (2026-12-04, owner: "can we add all of the omop views/queries (and athena data) into
 * cql cleanroom making one of the omop tables the default?").
 *
 * One bundled example holds the WHOLE OMOP mapping — every ViewDefinition of the wheel source and every
 * SQLQuery the manifest names — as the Views and Queries of the workspace's one canvas, over the FHIR
 * resources the viewing room's OMOP samples ship. It opens on `drug_exposure` (its `activeNode`), and the
 * concept map it joins comes from the terminology demo server (R23), never from a snapshot in the package.
 *
 * THE SERVER'S ORIGIN ALLOW-LIST is fhir4ds.com, localhost:3000 and the dev ports 5177 / 5190 / 5191 — not
 * whatever port a session happens to run on. On any other port the engine's read is answered 403 by the
 * server, so `omop_conceptmap` fails with a notice naming the node and the URL (that is the last test
 * here). To measure the ROWS, run with `R23_RELAY_PARQUET=1`: `tests/e2e/terminologyServer.ts` then
 * answers the engine's requests from the harness's own client (no Origin), which exercises httpfs, the
 * range reads and the app but NOT the server's origin policy. The relay is the viewing room's own module —
 * one implementation, one pinned URL.
 */

import { expect, test, type Page } from "@playwright/test";
import { readFileSync } from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { relayTerminologyMap } from "./terminologyServer";

const STEP_TIMEOUT = 180_000;
const EXAMPLE = "omop-workspace";
const DEFAULT_NODE = "drug_exposure";

/** The rows the viewing room's samples pin for the tables the shipped fixtures cover. */
const ROWS: Record<string, number> = { drug_exposure: 524, person: 8, visit_occurrence: 464, condition_occurrence: 0 };

const REPO_ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "../../../..");
const PIN = JSON.parse(
  readFileSync(path.join(REPO_ROOT, "web/viewing-room/scripts/omop_concept_map_pin.json"), "utf8"),
) as { file_url: string; release: string };

const row = (page: Page, kind: "view" | "query", label: string) => page.getByTestId(`sqlquery-tab-${kind}-${label}`);
const status = (page: Page) => page.getByTestId("compose-status");
const line = (page: Page) => page.getByTestId("compose-status-line");
const tableRows = (page: Page) => page.getByTestId("output-table").locator("tbody tr");

/**
 * Load the example and wait for the canvas to open on its default node.
 *
 * Every table of this example joins the concept map, so a run needs the map: on a port the server does
 * not allow, run these with `R23_RELAY_PARQUET=1` (see this spec's header) — the relay is installed
 * before the first request, and is a no-op on an allowed origin.
 */
async function openExample(page: Page, url = `/?example=${EXAMPLE}`): Promise<void> {
  test.setTimeout(600_000);
  await page.goto(url);
  await page.waitForSelector(".version-badge", { timeout: 240_000 });
  await expect(page.getByTestId("status-note")).toContainText(`loaded example ${EXAMPLE}`, { timeout: 180_000 });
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

test("the OMOP example opens on drug_exposure: every table is a View or a Query, and it answers rows", async ({ page }) => {
  await relayTerminologyMap(page);
  await openExample(page);

  // The canvas is the workspace's one set of Views and Queries: 14 Views and 10 Queries, all listed flat.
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
  await expect(line(page)).toHaveText(new RegExp(`^Query ${DEFAULT_NODE} · 524 rows · ran [\\d.]+ s$`), { timeout: STEP_TIMEOUT });
  await expect(page.getByTestId("output-table")).toBeVisible();
  expect(await tableRows(page).count()).toBeGreaterThan(0);

  // A clean load says nothing and shows ONE settled result: no notice block, no engine diagnostic.
  await expect(page.getByTestId("compose-notice")).toHaveCount(0);
  await expect(page.getByTestId("console-error")).toHaveCount(0);
});

test("every table's Query runs: person and visit_occurrence answer rows, a table with no fixture answers none", async ({ page }) => {
  await relayTerminologyMap(page);
  await openExample(page);
  expect(await settled(page, DEFAULT_NODE)).toBe("ok");
  for (const label of ["person", "visit_occurrence", "condition_occurrence"]) {
    expect(await runNode(page, "query", label)).toBe("ok");
    await expect(line(page)).toHaveText(new RegExp(`^Query ${label} · ${ROWS[label]} rows · ran`), { timeout: STEP_TIMEOUT });
    // The rows are on screen; a table the shipped fixtures do not cover answers NO rows — an answer, not
    // an error and not a notice.
    expect(await tableRows(page).count()).toBe(ROWS[label]);
    await expect(page.getByTestId("compose-notice")).toHaveCount(0);
  }
});

test("the example is in the picker under its own name, and loading it from there is the same example", async ({ page }) => {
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
  // The relay answers the engine's requests to the pinned file (see this spec's header): it does not
  // exercise the server's origin policy, only the read, the engine and the app.
  test.skip(process.env.R23_RELAY_PARQUET !== "1", "the terminology demo server allows only fhir4ds.com, localhost:3000 and ports 5177/5190/5191; set R23_RELAY_PARQUET=1 to measure the rows on another port");
  await relayTerminologyMap(page);
  await openExample(page);
  expect(await settled(page, DEFAULT_NODE)).toBe("ok");

  // The engine asks the PINNED file, and only it — the release the generator pinned; the descriptor is
  // never called by the browser.
  const requested: string[] = [];
  page.on("request", (request) => {
    if (/\.parquet(\?|$)/.test(request.url())) requested.push(request.url());
  });

  // …and it answers: the map is 3.3 million rows, capped by the run (never a silent cut — the notice says so).
  expect(await runNode(page, "query", "omop_conceptmap")).toBe("ok");
  expect(requested).toContain(PIN.file_url);
  await expect(line(page)).toHaveText(/^Query omop_conceptmap · \d[\d,]* rows · ran/, { timeout: STEP_TIMEOUT });
  expect(await tableRows(page).count()).toBeGreaterThan(0);
  await expect(page.getByTestId("compose-notice")).toContainText(/first 5000 rows/);
});

test("without the server the concept map fails BY NAME — there is no fallback to a partial map", async ({ page }) => {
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
