/**
 * The example's View over MeasureReports — the owner's 2026-12-04 bug: its `patient_id` column came
 * out EMPTY on every row, in the starter canvas the featured example loads with.
 *
 * Root cause: the shipped workspace ViewDefinition was written for the AUTHORED expected reports
 * (`test-case-cqfm` fixtures, whose patient rides `contained[Parameters].parameter[subject]`), while
 * every reports table the Cleanroom stages is the per-patient EVALUATED output of
 * `measure_report_from_rows` — there the patient is the report's own `subject.reference`. The path
 * found nothing, on every row, silently, and the join in the starter Query had no key to match.
 *
 * `scripts/gen_example_workspaces.py` now emits the shape the app stages (and says so), so this pins
 * the rows: the example's own View, every row naming its patient.
 */

import { expect, test, type Page } from "@playwright/test";
import { bootTextReady } from "./bootText";
import { allResultRows } from "../../../shared/e2eRepo";

const STEP_TIMEOUT = 120_000;
const reportsCount = (page: Page) => page.evaluate(() => (window as any).__cleanroomReports?.().count as number | null);
/** The Views drawer, open, with its one add control on screen. */
async function openViewsDrawer(page: Page): Promise<void> {
  const add = page.getByTestId("sqlquery-add");
  if (!(await add.isVisible().catch(() => false))) {
    await page.click("[data-testid=nav-toggle-views]");
  }
  await expect(add).toBeVisible({ timeout: 15_000 });
}
/** The pane publishes its editors after every render: wait for the hook, then read it. */
async function activeEditorText(page: Page): Promise<string> {
  await page.waitForFunction(() => Boolean((window as any).__crComposeActiveEditor), null, { timeout: STEP_TIMEOUT });
  return page.evaluate(() => String((window as any).__crComposeActiveEditor.getValue()));
}

test.describe("The featured example's MeasureReport View", () => {
  test("the example's View over MeasureReports shows the patient of every row — its patient_id column is never empty (owner, 2026-12-04)", async ({ page }) => {
    test.setTimeout(600_000);
    // The featured example itself (not the scratch demo): its canvas is the SHIPPED workspace View.
    // A fresh standalone boot auto-loads it in the CELL view, where the heartbeat is suppressed; the
    // TEXT view is where the whole library evaluates (the recipe journey 16 uses).
    await bootTextReady(page);
    await expect(page.locator("[data-testid=results-table]")).toBeVisible({ timeout: 300_000 });
    await expect
      .poll(async () => reportsCount(page), { timeout: 240_000 })
      .toBe(66);
    await openViewsDrawer(page);
    const reports = page.getByTestId("sqlquery-tab-view-MeasureReportPopulations");
    await expect(reports).toBeVisible({ timeout: 60_000 });
    await reports.click();
    await expect(page.getByTestId("compose-status")).toHaveAttribute("data-status", "ok", { timeout: STEP_TIMEOUT });

    // Its JSON is the shape the app stages: the subject of the report, not the contained Parameters.
    const definition = JSON.parse(await activeEditorText(page)) as { select: Array<{ column: Array<{ name: string; path: string }> }> };
    const patientColumn = definition.select[0].column.find((c) => c.name === "patient_id");
    expect(patientColumn?.path).toBe("%resource.subject.reference");

    // Every row names its patient, and the counts are the measure's — no empty first column.
    const rows = page.getByTestId("console-panel-results").locator("[data-testid=output-table] tbody tr");
    await expect(rows.first()).toBeVisible({ timeout: STEP_TIMEOUT });
    const reported = (await reportsCount(page)) as number;
    // The table pages (RESULT_PAGE_SIZE rows at a time), so the whole result is read page by page.
    const paged = await allResultRows(page, "output-table");
    expect(paged.total).toBe(reported);
    expect(paged.rows).toHaveLength(reported);
    const ids = paged.rows.map((text) => text.split("\t")[0]);
    expect(ids.filter((v) => /^Patient\//.test(v.trim()))).toHaveLength(reported);
  });

});
