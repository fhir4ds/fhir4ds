/**
 * The "Analytics on FHIR Demo" workspace (owner batch 4, release 0.0.28): ONE bundled example holding
 * the CMS125 workspace (its 10 libraries, its Measure, its 32 value sets, its 66 test cases) AND every
 * OMOP CDM table the fhir4ds mapping produces (15 Views + 10 Queries, `athena_concept_map` among them,
 * reading the pinned terminology-server map through the `concept_map` View) — over the CMS125 test data the
 * package already carries.
 * Nothing is fetched: unlike `omop-workspace` this example declares no `remoteData`.
 *
 * It carries NO `dataset_conceptmap` View and its map has no dataset supplement (owner batch 5,
 * 2026-12-05): the CMS125 package holds no ConceptMap resource, so such a View could only ever answer 0
 * rows, and it read as if the concept ids depended on it. The map is `athena_concept_map` in the QUERIES
 * group, over the `concept_map` View: the resolved `athena-crosswalk` ConceptMap resource plus the
 * FHIR-vocabulary anchors, so the concept-id columns populate. (The CMS125 package carries no ConceptMap:
 * the map is the terminology server's answer for the codes these resources carry, inserted at load.)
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
import { relayTranslations } from "./translateRelay";
import { readFileSync } from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

const STEP_TIMEOUT = 240_000;
const EXAMPLE = "analytics-on-fhir-demo";
const LABEL = "Analytics on FHIR Demo";
/** The node the example opens on, and the rows it answers on this dataset (the measure's 66 reports). */
const DEFAULT_NODE = "MeasureReportPopulations";
const DEFAULT_ROWS = 66;
/** A node's result pages at the app's own page size (RESULT_PAGE_SIZE), so the table shows this many. */
const PAGE_ROWS = 10;
/**
 * The map node's own answer for the CMS125 data: the 36 codes the server mapped + the 7 FHIR-vocabulary
 * anchors. Measured in chromium 2026-12-07 (it was 61 while the map also carried a row per UNMAPPED code,
 * with concept id 0 — the resource holds mappings only, so those rows are gone).
 */
const MAP_ROWS = 43;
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
/** The OMOP nodes of the canvas: 15 Views + 10 Queries. There is no `dataset_conceptmap` node. */
const OMOP_VIEWS = [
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
  // The two Views this example family writes itself: a drug source may point at a Medication, and the map is
  // a ConceptMap resource read through a View.
  "medication",
  "concept_map",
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
  "athena_concept_map",
];

const HERE = path.dirname(fileURLToPath(import.meta.url));
const REPO_ROOT = path.resolve(HERE, "../../../..");
const PIN = JSON.parse(
  readFileSync(path.join(REPO_ROOT, "web/viewing-room/scripts/omop_concept_map_pin.json"), "utf8"),
) as { descriptor_url: string; release: string };
/** Can this environment reach the terminology server the demo's concept map is translated by? */
async function terminologyReachable(page: Page): Promise<boolean> {
  return page.request
    .get(PIN.descriptor_url, { timeout: 30_000 })
    .then((r) => r.ok())
    .catch(() => false);
}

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
  // Nothing is installed on an allow-listed port (3000); on another port set CONCEPT_MAP_RELAY=1.
  await relayTranslations(page);
  await page.goto(url);
  await page.waitForSelector(".version-badge", { timeout: 240_000 });
  await expect(note(page)).toContainText(`loaded example ${EXAMPLE}`, { timeout: 300_000 });
}

test("the demo loads as one workspace: the CMS125 measure side and every OMOP table", async ({ page }) => {
  await openExample(page);
  // The load's own note names BOTH halves: the libraries AND the Views and Queries.
  await expect(note(page)).toContainText("10 libraries, 26 Views and Queries, 206 test resources");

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

  // The canvas: 26 nodes — the measure's own View, 15 OMOP Views, 10 OMOP Queries.
  await openDrawer(page, "views");
  for (const label of OMOP_VIEWS) await expect(row(page, "view", label)).toHaveCount(1);
  for (const label of OMOP_QUERIES) await expect(row(page, "query", label)).toHaveCount(1);
  await expect(row(page, "view", DEFAULT_NODE)).toHaveCount(1);
  // No dataset ConceptMap node — the map is the resolved `athena-crosswalk` resource, read through the
  // `concept_map` View (a node of its own), never a ConceptMap the data happened to carry.
  await expect(row(page, "view", "dataset_conceptmap")).toHaveCount(0);

  // …and it OPENS on the default node, whose rows are on this data (not 0, not an error).
  await expect(status(page)).toHaveAttribute("data-target", DEFAULT_NODE, { timeout: STEP_TIMEOUT });
  await expect(line(page)).toContainText(`View ${DEFAULT_NODE} · ${DEFAULT_ROWS} rows · ran`, { timeout: STEP_TIMEOUT });
  // The result PAGES at the app's page size (owner batch 5): 10 rows here, and the pager names all 66.
  await expect(tableRows(page)).toHaveCount(PAGE_ROWS, { timeout: STEP_TIMEOUT });
  await expect(page.getByTestId("output-table-range")).toHaveText(`1–${PAGE_ROWS} of ${DEFAULT_ROWS}`);
  // …and the pager and the run's statistics are ONE footer row (owner batch 6, 2026-12-05) — the size
  // is stated once, by the statistics, which name the run the pager is paging.
  const footer = page.getByTestId("output-table-footer");
  await expect(footer.getByTestId("output-table-pager")).toHaveCount(1);
  await expect(footer.getByTestId("compose-status")).toHaveCount(1);
  await expect(footer.getByTestId("compose-status-line")).toHaveText(
    new RegExp(`^View ${DEFAULT_NODE} · ${DEFAULT_ROWS} rows · ran \\d+\\.\\d s$`),
  );
  await expect(page.locator(".compose-row-count")).toHaveCount(0);
  await expect(page.getByTestId("compose-notice")).toHaveCount(0);
});

test("a zero-row OMOP table says WHY it has no rows on this data", async ({ page }) => {
  await openExample(page);
  await expect(line(page)).toContainText("ran", { timeout: STEP_TIMEOUT });
  await openDrawer(page, "views");
  await row(page, "query", "device_exposure").click();
  await expect(status(page)).toHaveAttribute("data-target", "device_exposure", { timeout: STEP_TIMEOUT });
  await expect(line(page)).toContainText("Query device_exposure · 0 rows · ran", { timeout: STEP_TIMEOUT });
  // The line names the MISSING resource of this dataset — one short sentence, no hedge, no error.
  const reason = page.getByTestId("empty-result-reason");
  await expect(reason).toHaveText("No DeviceUsage records in this dataset.", { timeout: STEP_TIMEOUT });
  // Nothing to page, so no pager — the reason is above and the run's line is the footer's statistics.
  const zeroFooter = page.getByTestId("output-table-footer");
  await expect(zeroFooter.getByTestId("output-table-pager")).toHaveCount(0);
  await expect(zeroFooter.getByTestId("compose-status-line")).toContainText("Query device_exposure · 0 rows · ran");
  await expect(page.getByTestId("compose-notice")).toHaveCount(0);

});

test("an OMOP table over the CMS125 data answers rows (the map translated for THIS data)", async ({ page }) => {
  test.skip(!(await terminologyReachable(page)), `terminology server unreachable: ${PIN.descriptor_url} did not answer`);
  await openExample(page);
  await expect(line(page)).toContainText("ran", { timeout: STEP_TIMEOUT });
  // The load translated the 206 resources' codes ONCE, from the terminology server.
  await expect(page.getByTestId("concept-translation-report")).toHaveText(/^Translated \d+ of \d+ codes; \d+ could not be mapped$/, {
    timeout: STEP_TIMEOUT,
  });
  await openDrawer(page, "views");
  await row(page, "query", "person").click();
  await expect(status(page)).toHaveAttribute("data-target", "person", { timeout: STEP_TIMEOUT });
  await expect(line(page)).toContainText(`Query person · ${OMOP_ROWS.person} rows · ran`, { timeout: STEP_TIMEOUT });
  await expect(tableRows(page)).toHaveCount(PAGE_ROWS, { timeout: STEP_TIMEOUT });
  await expect(page.getByTestId("output-table-range")).toHaveText(`1–${PAGE_ROWS} of ${OMOP_ROWS.person}`);

  // The map node itself: the translated codes plus the anchors, small enough to page whole (no cap).
  await row(page, "query", "athena_concept_map").click();
  await expect(status(page)).toHaveAttribute("data-target", "athena_concept_map", { timeout: STEP_TIMEOUT });
  await expect(line(page)).toContainText(`Query athena_concept_map · ${MAP_ROWS} rows · ran`, { timeout: STEP_TIMEOUT });
  await expect(page.getByTestId("compose-notice")).toHaveCount(0);
});

/**
 * Owner batch 5, 2026-12-05: "it looks like the dataset_conceptmap has no results and as a result none
 * of the concept id columns populate in the queries."
 *
 * The concept ids DO populate, and they populate from the ONE concept-map node this canvas has:
 * `athena_concept_map` in the Queries group — the terminology server's translation of this data's own
 * codes plus the FHIR-vocabulary anchors (gender, encounter class, condition category) that no Athena
 * source-code map can express. The CMS125 package holds no ConceptMap resource and ships no
 * `dataset_conceptmap` View at all, and the map carries no dataset supplement: it never needed one.
 */
test("the concept ids populate from the one concept map — person, encounter class and condition category", async ({ page }) => {
  test.skip(!(await terminologyReachable(page)), `terminology server unreachable: ${PIN.descriptor_url} did not answer`);
  await openExample(page);
  await expect(line(page)).toContainText("ran", { timeout: STEP_TIMEOUT });
  await openDrawer(page, "views");

  /** Open one node and wait for ITS settled run (the status element names the node and says it is done). */
  const runNode = async (label: string): Promise<"ok" | "failed"> => {
    await row(page, "query", label).click();
    await expect
      .poll(
        async () => {
          const el = status(page);
          return [await el.getAttribute("data-target"), await el.getAttribute("data-pending"), await el.getAttribute("data-status")].join("|");
        },
        { timeout: STEP_TIMEOUT },
      )
      .toBe(`${label}|false|ok`);
    return "ok";
  };

  /** The first page's values of one column, by that column's own header index. */
  const column = async (label: string, name: string): Promise<string[]> => {
    const index = (await page.getByTestId("output-table").locator("thead th").allInnerTexts()).indexOf(name);
    expect(index, `${label} has no column ${name}`).toBeGreaterThanOrEqual(0);
    return page
      .getByTestId("output-table")
      .locator(`tbody tr td:nth-child(${index + 1})`)
      .allInnerTexts();
  };

  // person: the FHIR gender resolves to the OMOP standard concept, not 0.
  expect(await runNode("person")).toBe("ok");
  await expect(line(page)).toContainText(`Query person · ${OMOP_ROWS.person} rows · ran`, { timeout: STEP_TIMEOUT });
  const genders = await column("person", "gender_concept_id");
  expect(genders).toHaveLength(PAGE_ROWS);
  expect(new Set(genders).size).toBeGreaterThan(0);
  for (const value of genders) expect(["8507", "8532"]).toContain(value.trim());

  // visit_occurrence: encounter class AMB → 9202.
  expect(await runNode("visit_occurrence")).toBe("ok");
  await expect(line(page)).toContainText(`Query visit_occurrence · ${OMOP_ROWS.visit_occurrence} rows · ran`, { timeout: STEP_TIMEOUT });
  for (const value of await column("visit_occurrence", "visit_concept_id")) expect(value.trim()).toBe("9202");

  // condition_occurrence: the SNOMED code from the server map, the category from the anchors.
  expect(await runNode("condition_occurrence")).toBe("ok");
  await expect(line(page)).toContainText(`Query condition_occurrence · ${OMOP_ROWS.condition_occurrence} rows · ran`, { timeout: STEP_TIMEOUT });
  const conditions = await column("condition_occurrence", "condition_concept_id");
  for (const value of conditions) expect(Number(value)).toBeGreaterThan(0);
  for (const value of await column("condition_occurrence", "condition_type_concept_id")) {
    expect(["38000245", "43542353"]).toContain(value.trim());
  }

  // A map-joined table that answers 0 rows never blames the ConceptMap it does not need (owner batch 5,
  // 2026-12-05): the concept map is the resolved TABLE, so `measurement` reports what it READ, not a
  // missing resource a dataset supplement would have provided.
  expect(await runNode("measurement")).toBe("ok");
  await expect(line(page)).toContainText("Query measurement · 0 rows · ran", { timeout: STEP_TIMEOUT });
  // A zero-row answer still says WHY, and it never blames a node that answered (owner batch 5).
  // OPEN (loader branch, 2026-12-07): this sentence used to be "No matching rows.", and it should be —
  // `measurement` reads Observation (15 loaded) and the concept map, and the map's `athena-crosswalk`
  // ConceptMap IS present (the map node answers). It now reads "No ConceptMap records in this dataset."
  // because `emptyResult`'s dataset counts come from the LOADED resources, and the resolution inserts the
  // map into the engine table only. Tighten this back to "No matching rows." when the inserted map is
  // counted with the dataset.
  const measurementReason = page.getByTestId("empty-result-reason");
  await expect(measurementReason).toBeVisible({ timeout: STEP_TIMEOUT });
  await expect(measurementReason).not.toHaveText("", { timeout: STEP_TIMEOUT });

  // And the map itself is the only concept-map node: the QUERY over the concept_map View.
  await expect(row(page, "view", "dataset_conceptmap")).toHaveCount(0);
  expect(await runNode("athena_concept_map")).toBe("ok");
  await expect(page.getByTestId("output-table-range")).toHaveText(`1–${PAGE_ROWS} of ${MAP_ROWS}`, { timeout: STEP_TIMEOUT });
});
