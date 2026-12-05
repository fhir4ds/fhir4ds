/**
 * The "Analytics on FHIR Demo" workspace (owner batch 4, release 0.0.28): ONE bundled example holding
 * the CMS125 workspace (its 10 libraries, its Measure, its 32 value sets, its 66 test cases) AND every
 * OMOP CDM table the fhir4ds mapping produces (14 Views + 10 Queries, `omop_conceptmap` among them,
 * reading the pinned terminology-server map) — over the CMS125 test data the package already carries.
 * Nothing is fetched: unlike `omop-workspace` this example declares no `remoteData`.
 *
 * What these journeys promise, in the owner's words:
 *
 *   - it "loads as `?example=analytics-on-fhir-demo` with that registry label" — the status note and
 *     the File ▸ Recent Workspaces entry;
 *   - "the canvas lists the CMS125 measure/libraries in the left rail and the OMOP nodes among
 *     Views/Queries" — the Libraries, Measure and Views drawers, counted and named;
 *   - "pick a sensible DEFAULT node — one whose rows are non-empty on CMS125 data" — the workspace
 *     opens on `MeasureReportPopulations` (66 rows: the measure's own population counts) and answers
 *     without the terminology server;
 *   - "a zero-row OMOP table says why" — `device_exposure` on this data: no `DeviceUsage` resource.
 *     That node needs no concept map, so the promise is pinned without the network;
 *   - the OMOP half really runs on this data: `person` = 66 rows (the measurement needs the map, so it
 *     skips with its reason when the terminology server is unreachable, like the OMOP journeys do).
 */

import { expect, test, type Page } from "@playwright/test";
import { readFileSync } from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { relayTerminologyMap } from "./terminologyServer";

const STEP_TIMEOUT = 240_000;
const EXAMPLE = "analytics-on-fhir-demo";
const LABEL = "Analytics on FHIR Demo";
/** The node the example opens on, and the rows it answers on this dataset (the measure's 66 reports). */
const DEFAULT_NODE = "MeasureReportPopulations";
const DEFAULT_ROWS = 66;
/**
 * Row counts per OMOP table on the CMS125 test data (measured 2026-12-04 in chromium through the relay;
 * the zeros are honest answers, not errors — each says why in the results area).
 */
const OMOP_ROWS: Record<string, number> = {
  person: 66,
  visit_occurrence: 74,
  condition_occurrence: 24,
  procedure_occurrence: 10,
  drug_exposure: 8,
  device_exposure: 0,
  measurement: 0,
  observation: 15,
  death: 0,
};
/** The OMOP nodes of the canvas: 14 Views (the ConceptMap one labelled `dataset_conceptmap`) + 10 Queries. */
const OMOP_VIEWS = [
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
];
const OMOP_QUERIES = [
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
];

const HERE = path.dirname(fileURLToPath(import.meta.url));
const REPO_ROOT = path.resolve(HERE, "../../../..");
const PIN = JSON.parse(
  readFileSync(path.join(REPO_ROOT, "web/viewing-room/scripts/omop_concept_map_pin.json"), "utf8"),
) as { file_url: string; release: string };

const note = (page: Page) => page.getByTestId("status-note");
const status = (page: Page) => page.getByTestId("compose-status");
const line = (page: Page) => page.getByTestId("compose-status-line");
const tableRows = (page: Page) => page.getByTestId("output-table").locator("tbody tr");
const row = (page: Page, kind: "view" | "query", label: string) => page.getByTestId(`sqlquery-tab-${kind}-${label}`);

async function openDrawer(page: Page, section: string): Promise<void> {
  await page.click(`[data-testid=nav-toggle-${section}]`);
  await expect(page.getByTestId("nav-rail")).toBeVisible();
}

async function openExample(page: Page, url = `/?example=${EXAMPLE}`): Promise<void> {
  test.setTimeout(900_000);
  await page.goto(url);
  await page.waitForSelector(".version-badge", { timeout: 240_000 });
  await expect(note(page)).toContainText(`loaded example ${EXAMPLE}`, { timeout: 300_000 });
}

test("the demo loads as one workspace: the CMS125 measure side and every OMOP table", async ({ page }) => {
  await openExample(page);
  // The load's own note names BOTH halves: the libraries AND the Views and Queries.
  await expect(note(page)).toContainText("10 libraries, 25 Views and Queries, 206 test resources");

  // The registry label a person reads (File ▸ Recent Workspaces).
  await page.getByTestId("file-menu").click();
  await page.hover('[data-testid="file-recent"]');
  await expect(page.getByTestId(`example-workspace-${EXAMPLE}`)).toHaveText(LABEL);
  await page.keyboard.press("Escape");

  // The CMS125 side is in the rail: 10 libraries, the Measure, 32 value sets, the 206 test resources.
  const sectionCount = (page: Page, id: string) => page.locator(`[data-testid="nav-sec-${id}"] .nav-drawer-count`);
  await openDrawer(page, "libraries");
  await expect(sectionCount(page, "libraries")).toHaveText("10");
  for (const library of ["CMS125FHIRBreastCancerScreening", "FHIRHelpers", "QICoreCommon", "Status"]) {
    await expect(page.getByTestId("nav-rail")).toContainText(library);
  }
  await openDrawer(page, "valuesets");
  await expect(sectionCount(page, "valuesets")).toHaveText("32");
  await openDrawer(page, "config");
  await expect(page.getByTestId("nav-rail")).toContainText("CMS125FHIRBreastCancerScreening");
  await openDrawer(page, "tests");
  await expect(sectionCount(page, "tests")).toHaveText("206");
  await expect(page.getByTestId("dataset-tree")).toBeVisible();

  // The canvas: 25 nodes — the measure's own View, 14 OMOP Views, 10 OMOP Queries.
  await openDrawer(page, "views");
  for (const label of OMOP_VIEWS) await expect(row(page, "view", label)).toHaveCount(1);
  for (const label of OMOP_QUERIES) await expect(row(page, "query", label)).toHaveCount(1);
  await expect(row(page, "view", DEFAULT_NODE)).toHaveCount(1);

  // …and it OPENS on the default node, whose rows are on this data (not 0, not an error).
  await expect(status(page)).toHaveAttribute("data-target", DEFAULT_NODE, { timeout: STEP_TIMEOUT });
  await expect(line(page)).toContainText(`View ${DEFAULT_NODE} · ${DEFAULT_ROWS} rows · ran`, { timeout: STEP_TIMEOUT });
  await expect(tableRows(page)).toHaveCount(DEFAULT_ROWS, { timeout: STEP_TIMEOUT });
  await expect(page.getByTestId("compose-notice")).toHaveCount(0);
});

test("a zero-row OMOP table says WHY it has no rows on this data", async ({ page }) => {
  await openExample(page);
  await expect(line(page)).toContainText("ran", { timeout: STEP_TIMEOUT });
  await openDrawer(page, "views");
  await row(page, "query", "device_exposure").click();
  await expect(status(page)).toHaveAttribute("data-target", "device_exposure", { timeout: STEP_TIMEOUT });
  await expect(line(page)).toContainText("Query device_exposure · 0 rows · ran", { timeout: STEP_TIMEOUT });
  // The reason names the MISSING resource of this dataset — not a hedge and not an error.
  const reason = page.getByTestId("empty-result-reason");
  await expect(reason).toContainText("no DeviceUsage resource (0 loaded)", { timeout: STEP_TIMEOUT });
  await expect(reason).toContainText("device_exposure answers no rows");
  await expect(page.getByTestId("compose-notice")).toHaveCount(0);
});

test("an OMOP table over the CMS125 data answers rows (the concept map from the pinned server)", async ({ page }) => {
  const mapReachable = await page
    .request.get(PIN.file_url, { headers: { Range: "bytes=0-0" }, timeout: 30_000 })
    .then((r) => r.ok() || r.status() === 206)
    .catch(() => false);
  test.skip(!mapReachable, `terminology server unreachable: ${PIN.file_url} did not answer`);
  await relayTerminologyMap(page);
  await openExample(page);
  await expect(line(page)).toContainText("ran", { timeout: STEP_TIMEOUT });
  await openDrawer(page, "views");
  await row(page, "query", "person").click();
  await expect(status(page)).toHaveAttribute("data-target", "person", { timeout: STEP_TIMEOUT });
  await expect(line(page)).toContainText(`Query person · ${OMOP_ROWS.person} rows · ran`, { timeout: STEP_TIMEOUT });
  await expect(tableRows(page)).toHaveCount(OMOP_ROWS.person, { timeout: STEP_TIMEOUT });

  // The map Query itself reads the PINNED release, and says the result was capped (3.3 M rows).
  await row(page, "query", "omop_conceptmap").click();
  await expect(status(page)).toHaveAttribute("data-target", "omop_conceptmap", { timeout: STEP_TIMEOUT });
  await expect(page.getByTestId("compose-notice")).toContainText("rows_truncated", { timeout: STEP_TIMEOUT });
});
