/**
 * JOURNEY tests for composing several views in one SQLQuery — the CQL
 * Cleanroom's acceptance matrix (feature plan §8.1, CR-1 … CR-15), written
 * from the plan's promises in a user's words.
 *
 * Run on a TEMPORARY preview port (5176 belongs to another session):
 *   npx playwright test -c playwright.compose.config.ts tests/e2e/journey-compose.spec.ts
 * The default cms125 example is evaluated first: a composition that reads
 * MeasureReports needs the CQL's output, and "evaluate first" is the natural
 * order (plan §5.3). The cache is observed by COUNTERS on the
 * `compose-cache-report` line, never by a clock.
 *
 * Amendment 2 (owner feedback 2026-12-02): ONE Run button, and the tab I
 * am on is what runs. The steps and the counters live in the Diagnostics tab
 * ("How this ran", always rendered, hidden by the tab): every read of them
 * is preceded by `reveal(page)`.
 */

import { expect, test, type Page } from "@playwright/test";
import { execFileSync } from "node:child_process";
import { readFileSync, readdirSync, mkdtempSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { bootDemoReady, bootTextReady } from "./bootText";
import { importBundleResources } from "./dataset";

const STEP_TIMEOUT = 120_000;
const pane = (page: Page) => page.getByTestId("sqlquery-pane");
const report = (page: Page) => page.getByTestId("compose-cache-report");
/** A step's status row lives in the Diagnostics tab (always rendered; the tab only hides it). */
const status = (page: Page, step: "generate" | "create" | "execute") =>
  page.getByTestId(`compose-step-${step}`).getAttribute("data-status");
const runLine = (page: Page) => page.getByTestId("compose-output-target");
/** Open the Diagnostics tab, where the steps and the counters live. */
const reveal = (page: Page) => page.getByTestId("sqlquery-out-tab-diagnostics").click();
const tab = (page: Page, label: string) => page.getByTestId(`sqlquery-tab-view-${label}`);
const tableRows = (page: Page) => page.getByTestId("sqlquery-table").locator("tbody tr");

/**
 * A workspace whose measure HAS been evaluated, so the session holds
 * MeasureReports: the demo workspace, auto-evaluated on load (the same
 * recipe the View-pane journeys use in measure.spec.ts). CR-1…CR-15 take
 * the demo workspace because its dataset is small and its population columns
 * are known. The cms125 example is journey 16 (the plan §9 demo): it loads
 * in the CELL view, where nothing evaluates, so that journey switches to the
 * text view first.
 */
async function evaluatedWorkspace(page: Page): Promise<void> {
  test.setTimeout(600_000);
  await bootDemoReady(page);
  await expect(page.locator("[data-testid=results-table]")).toBeVisible({ timeout: 300_000 });
  await expect
    .poll(async () => page.evaluate(() => (window as any).__cleanroomReports?.().count as number | null), { timeout: 120_000 })
    .not.toBe(null);
}

const reportsCount = (page: Page) => page.evaluate(() => (window as any).__cleanroomReports?.().count as number | null);
/** Entries in the console's run switcher: one per run, plus its fixed "latest" entry. */
const runCount = (page: Page) => page.locator("[data-testid=console-run-select] option").count();

/** After boot: the TEXT editor, not the cells view (the same switch bootTextReady makes). */
async function ensureTextView(page: Page): Promise<void> {
  const toggle = page.locator('[data-testid="cell-view-toggle"]');
  for (let i = 0; i < 30; i++) {
    const checked = await toggle.getAttribute("aria-checked").catch(() => null);
    if (checked === "true") {
      await toggle.click();
      await page.waitForTimeout(800);
      break;
    }
    if ((await page.locator("[data-testid=cql-editor]").count()) > 0) break;
    await page.waitForTimeout(500);
  }
  await page.waitForSelector("[data-testid=cql-editor]", { timeout: 30_000 });
}

async function openViewsDrawer(page: Page): Promise<void> {
  const add = page.getByTestId("nav-add-sqlquery");
  if (!(await add.isVisible().catch(() => false))) {
    await page.click("[data-testid=nav-toggle-views]");
  }
  await expect(add).toBeVisible({ timeout: 15_000 });
}

/** "+SQL in Views": a composition built from this workspace. */
async function addComposition(page: Page): Promise<void> {
  await openViewsDrawer(page);
  await page.getByTestId("nav-add-sqlquery").click();
  await expect(pane(page)).toBeVisible({ timeout: 15_000 });
}

/** The run line carries the run's sequence number: the signal a run completed, whatever tab is open. */
const runSeq = (page: Page) => runLine(page).getAttribute("data-run-seq");

/** Wait for the next completed run (a new sequence number) after a trigger. */
async function nextRun(page: Page, trigger: () => Promise<void>): Promise<"ok" | "failed"> {
  const before = await runSeq(page);
  await trigger();
  await expect.poll(async () => runSeq(page), { timeout: STEP_TIMEOUT }).not.toBe(before);
  await expect.poll(async () => runLine(page).getAttribute("data-status"), { timeout: STEP_TIMEOUT }).toMatch(/^(ok|failed)$/);
  return (await runLine(page).getAttribute("data-status")) as "ok" | "failed";
}

/** "The tab I am on is what runs": open a tab, press Run, wait for the answer. */
async function runOn(page: Page, tab: "sql" | string): Promise<"ok" | "failed"> {
  await page.getByTestId(tab === "sql" ? "sqlquery-tab-sql" : `sqlquery-tab-view-${tab}`).click();
  await expect(page.getByTestId("compose-run")).toHaveText(`Run · ${tab === "sql" ? "SQLQuery" : tab}`);
  return nextRun(page, () => page.getByTestId("compose-run").click());
}
const runStep = (page: Page, _step: "generate" | "create" | "execute") => runOn(page, "sql");

async function setSql(page: Page, sql: string): Promise<void> {
  await page.getByTestId("sqlquery-tab-sql").click();
  await page.getByTestId("sqlquery-sql-editor").fill(sql);
}

async function setViewJson(page: Page, label: string, json: unknown): Promise<void> {
  await tab(page, label).click();
  await page.getByTestId("sqlquery-view-editor").fill(JSON.stringify(json, null, 2));
}

async function renameView(page: Page, label: string, to: string): Promise<void> {
  await tab(page, label).click();
  await page.getByTestId("sqlquery-view-label").fill(to);
}

test.describe("SQLQuery composition — CQL Cleanroom", () => {
  test("1: +SQL builds the starter from the loaded workspace; 2: each view tab names its source", async ({ page }) => {
    await evaluatedWorkspace(page);
    await addComposition(page);

    await expect(tab(page, "reports")).toContainText("reports");
    await expect(tab(page, "reports")).toContainText("MeasureReports");
    expect(await tab(page, "reports").getAttribute("data-source")).toBe("measureReports");
    await expect(tab(page, "patients")).toContainText("patients");
    await expect(tab(page, "patients")).toContainText("Dataset resources");
    expect(await tab(page, "patients").getAttribute("data-source")).toBe("dataset");
    await expect(page.getByTestId("sqlquery-doctrine")).toContainText("MeasureReports only");
    await expect(page.getByTestId("sqlquery-sql-editor")).toHaveValue(/FROM reports r[\s\S]*LEFT JOIN patients p/);
    expect(await runOn(page, "sql")).toBe("ok");
    await page.getByTestId("sqlquery-out-tab-sql").click();
    const sql = (await page.getByTestId("sqlquery-sql").innerText()).replace(/\s+/g, " ");
    expect(sql.indexOf('CREATE OR REPLACE VIEW "reports" AS')).toBeGreaterThan(-1);
    expect(sql.indexOf('CREATE OR REPLACE VIEW "patients" AS')).toBeGreaterThan(-1);
    expect(sql).toContain("'MeasureReport'");
    expect(sql).toContain("'Patient'");
  });

  test("3: after I run, the Diagnostics tab shows each step's own result; the table has one row per reported patient (CR-3)", async ({ page }) => {
    await evaluatedWorkspace(page);
    await addComposition(page);

    expect(await runOn(page, "sql")).toBe("ok");
    expect(await status(page, "generate")).toBe("ok");
    expect(await status(page, "create")).toBe("ok");
    expect(await status(page, "execute")).toBe("ok");
    await reveal(page);
    await expect(page.getByTestId("compose-step-generate")).toContainText("① Generate — ok · 0 reused · 2 regenerated + query · planner calls: 1");
    await expect(page.getByTestId("compose-step-create")).toHaveText("② Create — ok · DuckDB-WASM holds 2 views · 2 created · dropped: 0");
    await expect(page.getByTestId("sqlquery-create-summary")).toContainText("2 views");
    await expect(page.getByTestId("compose-step-execute")).toHaveText(`③ Execute — ok · ${(await reportsCount(page))!} rows · SQLQuery`);
    await expect(runLine(page)).toHaveText(`Ran SQLQuery · ${(await reportsCount(page))!} rows`);

    await expect(tableRows(page).first()).toBeVisible({ timeout: STEP_TIMEOUT });
    const ids = await page.getByTestId("sqlquery-table").locator("tbody tr td:first-child").allInnerTexts();
    expect(ids.length).toBeGreaterThan(0);
    expect(new Set(ids).size).toBe(ids.length);
    const header = await page.getByTestId("sqlquery-table").locator("thead").innerText();
    // The measure-derived view is wide-format: one count column per population.
    for (const column of ["patient_id", "initial_population", "numerator", "birth_date", "gender"]) expect(header).toContain(column);
  });

  test("4: no reports is a failure, not an empty table", async ({ page }) => {
    test.setTimeout(300_000);
    // "Before I have evaluated": no evaluation is ever allowed to complete in
    // this page (the worker's evaluate messages are dropped), so the session
    // never holds MeasureReports — whatever the example auto-loads.
    await page.addInitScript(() => {
      const original = Worker.prototype.postMessage;
      Worker.prototype.postMessage = function (msg: unknown, ...rest: unknown[]) {
        const type = (msg as { type?: string } | null)?.type;
        if (type === "evaluate_library" || type === "run_tests" || type === "explain_patient" || type === "evaluate_snippet") return;
        return original.call(this, msg, ...(rest as []));
      };
    });
    await bootTextReady(page);
    await page.waitForSelector(".version-badge", { timeout: 180000 });
    await page.waitForTimeout(4000); // any auto-evaluation would have landed by now — none can
    expect(await reportsCount(page)).toBe(null);
    await addComposition(page);

    expect(await runStep(page, "generate")).toBe("failed");
    expect(await status(page, "execute")).toBe("not_run");
    await expect(page.getByTestId("sqlquery-reports-missing")).toContainText("evaluate the measure first");
    await expect(page.getByTestId("sqlquery-table")).toHaveCount(0);
    await expect(runLine(page)).toHaveText("SQLQuery could not run");
    await reveal(page);
    await expect(report(page)).toContainText("planner calls: 0");
  });

  test("5: stale reports are called out with the run they came from", async ({ page }) => {
    await evaluatedWorkspace(page);
    await addComposition(page);
    expect(await runStep(page, "execute")).toBe("ok");
    await expect(page.getByTestId("sqlquery-reports-stale")).toHaveCount(0);

    // The dataset changes (a resource is imported) and the measure is NOT
    // re-evaluated: the reports are now older than the data.
    await importBundleResources(page, [{ resourceType: "Patient", id: "stale-probe-patient", gender: "female", birthDate: "1970-01-01" }]);
    await page.getByTestId("sqlquery-pane").scrollIntoViewIfNeeded();
    await page.getByTestId("sqlquery-tab-sql").click();
    expect(await runStep(page, "execute")).toBe("ok");
    await expect(page.getByTestId("sqlquery-reports-stale")).toBeVisible();
    await expect(page.getByTestId("sqlquery-reports-stale")).toContainText("Re-evaluate");
    await expect(tableRows(page).first()).toBeVisible();
  });

  test("6: the dataset's own table name is refused, loudly", async ({ page }) => {
    await evaluatedWorkspace(page);
    await addComposition(page);
    expect(await runStep(page, "execute")).toBe("ok");
    const rowsBefore = await tableRows(page).count();

    await renameView(page, "patients", "resources");
    await setSql(page, "SELECT r.* FROM reports r LEFT JOIN resources p ON p.patient_ref = r.patient_id");
    expect(await runStep(page, "create")).toBe("failed");
    expect(await status(page, "generate")).toBe("ok");
    expect(await status(page, "execute")).toBe("not_run");
    await expect(page.getByTestId("sqlquery-diagnostics")).toContainText("label='resources'", { timeout: 30_000 });
    // The dataset is still there: its tree in the Tests drawer is intact.
    await page.click("[data-testid=nav-toggle-tests]");
    await expect(page.locator("[data-testid=dataset-tree]")).toBeVisible({ timeout: 30_000 });
    await page.getByRole("tab", { name: "CQL results with patient demographics" }).click();

    // Put it back: the composition runs again over the dataset's patients.
    await renameView(page, "resources", "patients");
    await setSql(page, "SELECT r.*, p.birth_date, p.gender FROM reports r LEFT JOIN patients p ON p.patient_ref = r.patient_id ORDER BY r.patient_id");
    expect(await runStep(page, "execute")).toBe("ok");
    await expect(tableRows(page)).toHaveCount(rowsBefore, { timeout: STEP_TIMEOUT });
  });

  test("7: persisted and reopened after a reload", async ({ page }) => {
    await evaluatedWorkspace(page);
    await addComposition(page);
    expect(await runStep(page, "execute")).toBe("ok");
    await expect(tableRows(page).first()).toBeVisible({ timeout: STEP_TIMEOUT });
    // Let the IndexedDB autosave land before the reload.
    await page.waitForTimeout(8000);

    await page.reload();
    await page.waitForSelector(".version-badge", { timeout: 180_000 });
    await openViewsDrawer(page);
    const item = page.locator("[data-testid^=nav-item-view-]").filter({ hasText: "CQL results with patient demographics" }).first();
    await expect(item).toBeVisible({ timeout: 60_000 });
    await item.click();
    await expect(pane(page)).toBeVisible();
    await expect(tab(page, "reports")).toBeVisible();
    await expect(tab(page, "patients")).toBeVisible();
  });

  test("8: connected mode", async ({ page }) => {
    await page.route("**/api/mode", (route) =>
      route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify({ server: true, version: "test-server", workspace: "ws" }) }),
    );
    await page.goto("/");
    await page.waitForSelector(".version-badge", { timeout: 60_000 }).catch(() => undefined);
    await openViewsDrawer(page);
    await page.getByTestId("nav-add-sqlquery").click();
    await expect(pane(page)).toBeVisible({ timeout: 15_000 });
    await expect(page.getByTestId("sqlquery-unsupported")).toContainText("runs in the browser");
    await expect(page.getByTestId("compose-run")).toBeDisabled();
  });

  test("10: invalid SQL fails at the execute step only", async ({ page }) => {
    await evaluatedWorkspace(page);
    await addComposition(page);
    await setSql(page, "SELECT no_such_column FROM reports");
    expect(await runStep(page, "execute")).toBe("failed");
    expect(await status(page, "generate")).toBe("ok");
    expect(await status(page, "create")).toBe("ok");
    await expect(page.getByTestId("sqlquery-diagnostics")).toContainText("no_such_column");
    expect(await status(page, "generate")).toBe("ok");
    expect(await status(page, "create")).toBe("ok");
    await expect(runLine(page)).toHaveText("SQLQuery could not run");
  });

  test("11: duplicate labels are refused, naming the name", async ({ page }) => {
    await evaluatedWorkspace(page);
    await addComposition(page);
    await renameView(page, "patients", "reports");
    expect(await runStep(page, "generate")).toBe("failed");
    expect(await status(page, "execute")).toBe("not_run");
    expect(await status(page, "create")).toBe("not_run");
    await expect(page.getByTestId("sqlquery-generate-error")).toContainText("SQLQueryValidationError");
    await expect(page.getByTestId("sqlquery-pane")).toContainText("'reports'");
    await expect(page.getByTestId("sqlquery-table")).toHaveCount(0);
  });

  test("12: the step panels report first run vs re-run; an unchanged re-run issues zero planner calls and zero CREATE statements", async ({ page }) => {
    await evaluatedWorkspace(page);
    await addComposition(page);
    expect(await runStep(page, "execute")).toBe("ok");
    await expect(report(page)).toContainText("First run");
    await expect(report(page)).toContainText("2 regenerated + query");
    await expect(report(page)).toContainText("planner calls: 1");
    await expect(report(page)).toContainText("CREATE statements: 2");
    const before = await page.getByTestId("sqlquery-table").innerText();

    expect(await runStep(page, "execute")).toBe("ok");
    await expect(report(page)).toContainText("Re-run");
    await expect(report(page)).toContainText("2 reused");
    await expect(report(page)).toContainText("planner calls: 0");
    await expect(report(page)).toContainText("CREATE statements: 0");
    expect(await page.getByTestId("sqlquery-table").innerText()).toBe(before);
  });

  test("14: renamed and removed views leave no stale table behind", async ({ page }) => {
    await evaluatedWorkspace(page);
    await addComposition(page);
    expect(await runStep(page, "execute")).toBe("ok");

    await renameView(page, "patients", "people");
    await setSql(page, "SELECT r.*, p.birth_date FROM reports r LEFT JOIN people p ON p.patient_ref = r.patient_id ORDER BY r.patient_id");
    expect(await runStep(page, "execute")).toBe("ok");
    await reveal(page);
    await expect(report(page)).toContainText("dropped: 1");
    await expect(page.getByTestId("sqlquery-create-list")).not.toContainText("patients");

    // The old name is refused by the engine afterwards.
    await setSql(page, "SELECT * FROM patients");
    expect(await runStep(page, "execute")).toBe("failed");
    expect(await status(page, "create")).toBe("ok");
    await expect(page.getByTestId("sqlquery-diagnostics")).toContainText("patients");
    await expect(page.getByTestId("sqlquery-diagnostics")).toContainText(/does not exist/i);

    // Remove the renamed view: its table is dropped too.
    await tab(page, "people").click();
    await page.getByTestId("sqlquery-remove-view").click();
    await setSql(page, "SELECT * FROM reports");
    expect(await runStep(page, "execute")).toBe("ok");
    await expect(report(page)).toContainText("dropped: 1");
    await setSql(page, "SELECT * FROM people");
    expect(await runStep(page, "execute")).toBe("failed");
    await expect(page.getByTestId("sqlquery-diagnostics")).toContainText(/does not exist/i);
  });

  test("15: a shared label is re-created by whichever composition runs", async ({ page }) => {
    await evaluatedWorkspace(page);
    await addComposition(page);
    const patients = JSON.parse(await (async () => {
      await tab(page, "patients").click();
      return page.getByTestId("sqlquery-view-editor").inputValue();
    })()) as Record<string, unknown>;

    // Composition Q: the same table name, a different definition (one column fewer).
    await addComposition(page);
    const narrower = JSON.parse(JSON.stringify(patients)) as { select: Array<{ column: Array<Record<string, unknown>> }> };
    narrower.select[0].column = narrower.select[0].column.filter((c) => c.name !== "birth_date");
    await setViewJson(page, "patients", narrower);
    await setSql(page, "SELECT r.*, p.gender FROM reports r LEFT JOIN patients p ON p.patient_ref = r.patient_id ORDER BY r.patient_id");
    expect(await runStep(page, "execute")).toBe("ok");
    let header = await page.getByTestId("sqlquery-table").locator("thead").innerText();
    expect(header).not.toContain("birth_date");

    // Back to composition P, unchanged: it gets ITS patients back.
    await page.getByTestId("sqlquery-pane").scrollIntoViewIfNeeded();
    await page.locator("[data-testid^=nav-item-view-]").filter({ hasText: "CQL results with patient demographics" }).first().click();
    await expect(pane(page)).toBeVisible();
    expect(await runStep(page, "execute")).toBe("ok");
    await reveal(page);
    await expect(report(page)).toContainText("CREATE statements: 1");
    header = await page.getByTestId("sqlquery-table").locator("thead").innerText();
    expect(header).toContain("birth_date");
  });

  test("13: re-evaluated MeasureReports change the rows with zero CREATE statements", async ({ page }) => {
    await evaluatedWorkspace(page);
    await addComposition(page);
    expect(await runStep(page, "execute")).toBe("ok");
    await expect(tableRows(page).first()).toBeVisible({ timeout: STEP_TIMEOUT });
    const before = await page.getByTestId("sqlquery-table").innerText();

    // A new patient joins the dataset and the measure is RE-EVALUATED (the
    // CQL text changes by a comment, the auto-recalc runs it): the reports
    // change; nothing in the composition did.
    await importBundleResources(page, [{ resourceType: "Patient", id: "p9", gender: "female", birthDate: "1980-01-01" }]);
    await page.getByRole("tab", { name: "CleanroomDemo" }).click();
    const editor = page.locator("[data-testid=cql-editor]");
    await editor.click();
    await page.keyboard.press("Control+End");
    await page.keyboard.press("Enter");
    await page.keyboard.type("// evaluate again");
    await page.getByRole("tab", { name: "CQL results with patient demographics" }).click();
    await pane(page).scrollIntoViewIfNeeded();
    await expect
      .poll(async () => page.getByTestId("sqlquery-table").innerText().catch(() => ""), { timeout: 400_000 })
      .not.toBe(before);
    await reveal(page);
    await expect(report(page)).toContainText("planner calls: 0");
    await expect(report(page)).toContainText("CREATE statements: 0");
    await expect(page.getByTestId("sqlquery-reports-stale")).toHaveCount(0);
  });

  test("9: a wheel without the planner tells +SQL so", async ({ page }) => {
    // Build, at test time, a wheel whose sqlquery package no longer exports the planner.
    const publicDir = fileURLToPath(new URL("../../public", import.meta.url));
    const wheelName = readdirSync(publicDir).find((f) => /^fhir4ds_v2-.*\.whl$/.test(f));
    if (!wheelName) throw new Error("no wheel in public/");
    const outDir = mkdtempSync(path.join(tmpdir(), "cr-noplanner-"));
    const script = path.join(outDir, "strip.py");
    const outWheel = path.join(outDir, wheelName);
    writeFileSync(
      script,
      [
        "import sys, zipfile",
        "src, dst = sys.argv[1], sys.argv[2]",
        "with zipfile.ZipFile(src) as zin, zipfile.ZipFile(dst, 'w', zipfile.ZIP_DEFLATED) as zout:",
        "    for item in zin.infolist():",
        "        data = zin.read(item.filename)",
        "        if item.filename == 'fhir4ds/sqlquery/__init__.py':",
        "            text = data.decode('utf-8')",
        "            text = __import__('re').sub(r'\\n\\s*plan_sqlquery_parts,', '', text); text = __import__('re').sub(r'\\n\\s*\"plan_sqlquery_parts\",', '', text)",
        "            data = text.encode('utf-8')",
        "        zout.writestr(item, data)",
      ].join("\n"),
    );
    execFileSync("python3", [script, path.join(publicDir, wheelName), outWheel]);
    await page.route(/fhir4ds_v2-.*\.whl/, (route) =>
      route.fulfill({ status: 200, contentType: "application/x-wheel+zip", body: readFileSync(outWheel), headers: { "Cross-Origin-Resource-Policy": "cross-origin" } }),
    );

    await page.goto("/");
    await page.waitForSelector(".version-badge", { timeout: 180_000 });
    await openViewsDrawer(page);
    await expect(page.getByTestId("nav-add-sqlquery")).toBeDisabled();
    await expect(page.getByTestId("nav-add-sqlquery")).toHaveAttribute("title", /plan_sqlquery_parts/);
  });
  test("16: the cms125 showcase (plan §9): once evaluated, +SQL joins its MeasureReports with the patients, and an unchanged re-run redoes nothing", async ({ page }) => {
    test.setTimeout(600_000);
    // A fresh standalone boot auto-loads the cms125 example in the CELL view, where
    // the heartbeat is suppressed; the text view is where the whole library evaluates.
    await bootTextReady(page);
    await expect(page.locator("[data-testid=results-table]")).toBeVisible({ timeout: 300_000 });
    await expect
      .poll(async () => page.evaluate(() => (window as any).__cleanroomReports?.().count as number | null), { timeout: 120_000 })
      .toBe(66);
    await addComposition(page);

    // With auto-recalc on, the composition runs by itself when it opens:
    // that is the FIRST run (① GENERATE ② CREATE ③ EXECUTE) — every counted
    // patient with their demographics.
    await expect.poll(async () => status(page, "execute"), { timeout: STEP_TIMEOUT }).toBe("ok");
    expect(await status(page, "generate")).toBe("ok");
    expect(await status(page, "create")).toBe("ok");
    await expect(tableRows(page)).toHaveCount(66, { timeout: STEP_TIMEOUT });
    const header = (await page.getByTestId("sqlquery-table").locator("thead").innerText()).replace(/\s+/g, " ");
    for (const column of ["patient_id", "initial_population", "denominator", "numerator", "birth_date", "gender"]) expect(header).toContain(column);
    const ids = await page.getByTestId("sqlquery-table").locator("tbody tr td:first-child").allInnerTexts();
    expect(new Set(ids).size).toBe(66);
    await expect(report(page)).toContainText("First run");
    await expect(report(page)).toContainText("planner calls: 1");
    await expect(report(page)).toContainText("CREATE statements: 2");
    await expect(page.getByTestId("sqlquery-reports-stale")).toHaveCount(0);

    // ④ RE-RUN — change nothing: the same answer, nothing regenerated, nothing created.
    expect(await runStep(page, "execute")).toBe("ok");
    await expect(report(page)).toContainText("Re-run");
    await expect(report(page)).toContainText("2 reused");
    await expect(report(page)).toContainText("planner calls: 0");
    await expect(report(page)).toContainText("CREATE statements: 0");
    await expect(tableRows(page)).toHaveCount(66);
  });

  test("17: with auto-recalc off, the Run button publishes the measure's MeasureReports — +SQL runs instead of saying none exist", async ({ page }) => {
    test.setTimeout(600_000);
    await page.goto("/");
    // Auto-recalc OFF before the engine boots (the nav sits under the boot
    // overlay): nothing may evaluate before the Run button is pressed.
    await page.getByTestId("settings-menu").dispatchEvent("click");
    await page.getByTestId("settings-recalc-seconds").selectOption("0", { force: true });
    await page.keyboard.press("Escape");
    await page.waitForSelector(".version-badge", { timeout: 180_000 });
    await ensureTextView(page);
    await page
      .waitForFunction(() => (document.querySelector(".status-note")?.textContent ?? "").includes("loaded example"), undefined, { timeout: 30_000 })
      .catch(() => undefined);
    await page.waitForTimeout(4000);
    // Nothing has evaluated: the run switcher holds only its "latest" entry,
    // and the session holds no MeasureReports.
    const runsBefore = await runCount(page);
    expect(runsBefore).toBe(1);
    expect(await reportsCount(page)).toBe(null);

    // "I press Run": the whole library evaluates — and ITS reports become the session's.
    await page.click("[data-testid=editor-run]");
    await page.waitForFunction((n) => document.querySelectorAll("[data-testid=console-run-select] option").length >= n, runsBefore + 1, { timeout: 60_000 });
    await expect
      .poll(() => page.evaluate(() => (window as any).__cleanroomReports?.().count as number | null), { timeout: 120_000 })
      .toBe(66);

    // "+SQL": a composition over those reports runs; it does not refuse.
    await addComposition(page);
    await expect(page.getByTestId("compose-how-it-ran")).toHaveText(/Not run yet\./);
    expect(await runStep(page, "execute")).toBe("ok");
    expect(await status(page, "generate")).toBe("ok");
    expect(await status(page, "create")).toBe("ok");
    await expect(page.getByTestId("sqlquery-reports-missing")).toHaveCount(0);
    await expect(tableRows(page)).toHaveCount(66, { timeout: STEP_TIMEOUT });
  });

  test("18: with auto-recalc on, the MeasureReports are the Run button's — edit CQL, Run, +SQL shows no stale banner", async ({ page }) => {
    test.setTimeout(600_000);
    // A fresh standalone boot auto-loads the cms125 example; the text view is
    // where the whole library evaluates.
    await bootTextReady(page);
    await expect(page.locator("[data-testid=results-table]")).toBeVisible({ timeout: 300_000 });
    await expect
      .poll(async () => page.evaluate(() => (window as any).__cleanroomReports?.().count as number | null), { timeout: 120_000 })
      .toBe(66);
    const firstEvaluatedAt = await page.evaluate(() => (window as any).__cleanroomReports?.().provenance?.evaluated_at as string | null | undefined);

    // The heartbeat is HELD BACK from here: the first whole-library
    // evaluation after this point is the Run button's; any later one (the
    // auto-recalc heartbeat) never reaches the worker. What the session holds
    // after Run is therefore Run's alone — the heartbeat cannot heal it.
    // (Hover evaluations carry `emit_sql: false` and are not whole-library runs.)
    await page.evaluate(() => {
      const original = Worker.prototype.postMessage;
      const gate = { evaluateLibrary: 0 };
      (window as any).__heartbeatGate = gate;
      Worker.prototype.postMessage = function (msg: unknown, ...rest: unknown[]) {
        const m = msg as { type?: string; emit_sql?: boolean } | null;
        if (m?.type === "evaluate_library" && m.emit_sql !== false) {
          gate.evaluateLibrary += 1;
          if (gate.evaluateLibrary > 1) return;
        }
        return original.call(this, msg, ...(rest as []));
      };
    });

    // "I edit the CQL and press Run".
    const marker = "// published by the Run button";
    const editor = page.locator("[data-testid=cql-editor]");
    await editor.click();
    await page.keyboard.press("Control+End");
    await page.keyboard.press("Enter");
    await page.keyboard.type(marker);
    const runsBefore = await runCount(page);
    await page.click("[data-testid=editor-run]");
    await page.waitForFunction((n) => document.querySelectorAll("[data-testid=console-run-select] option").length >= n, runsBefore + 1, { timeout: 60_000 });

    // The session's reports are the Run's: produced from the edited CQL, after
    // the first evaluation.
    await expect
      .poll(async () => page.evaluate(() => (window as any).__cleanroomReports?.().provenance?.libText as string | null | undefined), { timeout: 120_000 })
      .toContain(marker);
    const afterRun = await page.evaluate(() => (window as any).__cleanroomReports?.() as { count: number; provenance: { evaluated_at: string } });
    expect(afterRun.count).toBe(66);
    expect(afterRun.provenance.evaluated_at).not.toBe(firstEvaluatedAt);

    // "I open the composition": it runs on Run's reports; nothing says "Re-evaluate".
    await addComposition(page);
    await expect.poll(async () => status(page, "execute"), { timeout: STEP_TIMEOUT }).toBe("ok");
    await expect(page.getByTestId("sqlquery-reports-stale")).toHaveCount(0);
    await expect(page.getByTestId("sqlquery-reports-missing")).toHaveCount(0);
    await expect(tableRows(page)).toHaveCount(66, { timeout: STEP_TIMEOUT });
    // The heartbeat DID ask to re-evaluate after the edit (recalc is on); it
    // was held back, so nothing but Run could have produced these reports.
    expect(await page.evaluate(() => (window as any).__heartbeatGate.evaluateLibrary as number)).toBeGreaterThanOrEqual(2);
  });

  test("19: a composition request that carries no measure_reports object is answered with a typed diagnostic — never a crash, never an empty table", async ({ page }) => {
    test.setTimeout(600_000);
    // The pane always sends the object; this journey speaks to the engine
    // worker directly, the way any other caller of the protocol would.
    await page.addInitScript(() => {
      const OriginalWorker = Worker;
      (window as any).__cleanroomWorkers = [];
      window.Worker = class extends OriginalWorker {
        constructor(...args: ConstructorParameters<typeof Worker>) {
          super(...args);
          (window as any).__cleanroomWorkers.push(this);
        }
      };
    });
    await bootTextReady(page);

    const answer = await page.evaluate(async () => {
      const id = 9_000_019;
      const doc = {
        compose: 1,
        name: "Patients only",
        sql: "SELECT count(*) AS n FROM patients",
        views: [
          {
            label: "patients",
            resource: "https://example.org/ViewDefinition/patients",
            source: "dataset",
            viewDefinition: { resource: "Patient", select: [{ column: [{ name: "id", path: "id", type: "string" }] }] },
          },
        ],
      };
      const workers = (window as any).__cleanroomWorkers as Worker[];
      return await new Promise<unknown>((resolve) => {
        const onMessage = (e: MessageEvent) => {
          if (e.data?.id !== id) return;
          workers.forEach((w) => w.removeEventListener("message", onMessage));
          resolve(e.data);
        };
        workers.forEach((w) => w.addEventListener("message", onMessage));
        workers.forEach((w) => w.postMessage({ id, type: "compose_sqlquery", compose: doc, stop_after: "execute", target: { kind: "sqlquery" }, composition_id: "probe-without-measure-reports", measure_reports: null }));
        setTimeout(() => {
          workers.forEach((w) => w.removeEventListener("message", onMessage));
          resolve({ timeout: true });
        }, 120_000);
      });
    });

    // The worker ANSWERS (its own failure envelope), it does not throw.
    // (A thrown TypeError surfaces as `{ ok: false, error }` — the crash this journey forbids.)
    expect(answer).toEqual({ id: 9_000_019, type: "compose_sqlquery", ok: true, envelope: expect.any(String) });
    const env = JSON.parse((answer as { envelope: string }).envelope);
    expect(env.ok).toBe(false);
    expect(env.steps.generate.status).toBe("failed");
    expect(env.steps.create.status).toBe("not_run");
    expect(env.steps.execute.status).toBe("not_run");
    expect(env.cache.planner_calls).toBe(0);
    expect(env.reports).toBeUndefined();
    expect(env.diagnostics).toHaveLength(1);
    expect(env.diagnostics[0]).toMatchObject({ code: "compose_request_invalid", severity: "error" });
    expect(env.diagnostics[0].message).toContain("measure_reports");
    expect(env.diagnostics[0].message).toContain("never evaluated");
  });

  // ---- Amendment 2: the tab I am on is what runs --------------------------
  test("20: the tab I am on is what runs — the patients view's own rows, not the joined report (CR-20)", async ({ page }) => {
    await evaluatedWorkspace(page);
    await addComposition(page);
    const reported = (await reportsCount(page))!;

    await page.getByTestId("sqlquery-tab-view-patients").click();
    await expect(page.getByTestId("compose-run")).toHaveText("Run · patients");
    expect(await nextRun(page, () => page.getByTestId("compose-run").click())).toBe("ok");

    // Its columns, its row count — the dataset's patients, not the report's rows.
    const header = (await page.getByTestId("sqlquery-table").locator("thead").innerText()).split(/\s+/).filter(Boolean);
    expect(header).toEqual(["patient_id", "patient_ref", "family", "birth_date", "gender"]);
    expect(header).not.toContain("initial_population");
    const count = await tableRows(page).count();
    expect(count).toBeGreaterThan(0);
    await expect(runLine(page)).toHaveText(`Ran patients · ${count} rows`);
    await expect(runLine(page)).toHaveAttribute("data-target", "patients");
    await reveal(page);
    await expect(page.getByTestId("compose-step-execute")).toHaveText(`③ Execute — ok · ${count} rows · ViewDefinition patients`);
    await expect(report(page)).toHaveText("First run · 0 reused · 1 regenerated · planner calls: 1 · CREATE statements: 1 · dropped: 0");

    // Back on the SQLQuery tab: the joined report, one row per MeasureReport.
    expect(await runOn(page, "sql")).toBe("ok");
    await expect(tableRows(page)).toHaveCount(reported, { timeout: STEP_TIMEOUT });
    await expect(runLine(page)).toHaveText(`Ran SQLQuery · ${reported} rows`);
  });

  test("21: the reports view, run from its tab, gives one row per MeasureReport; the stale banner still applies (CR-21)", async ({ page }) => {
    await evaluatedWorkspace(page);
    await addComposition(page);
    expect(await runOn(page, "sql")).toBe("ok");
    await expect(page.getByTestId("sqlquery-reports-stale")).toHaveCount(0);

    expect(await runOn(page, "reports")).toBe("ok");
    await expect(tableRows(page)).toHaveCount((await reportsCount(page))!, { timeout: STEP_TIMEOUT });
    await expect(runLine(page)).toHaveAttribute("data-target", "reports");
    await expect(page.getByTestId("sqlquery-reports-stale")).toHaveCount(0);

    // The dataset changes and the measure is NOT re-evaluated: the banner applies to the view's run too.
    await importBundleResources(page, [{ resourceType: "Patient", id: "stale-probe-patient", gender: "female", birthDate: "1970-01-01" }]);
    await pane(page).scrollIntoViewIfNeeded();
    expect(await runOn(page, "reports")).toBe("ok");
    await expect(page.getByTestId("sqlquery-reports-stale")).toBeVisible();
  });

  test("22: the steps are hidden until I open Diagnostics; a clean run counts zero diagnostics (CR-22)", async ({ page }) => {
    await evaluatedWorkspace(page);
    await addComposition(page);
    expect(await runOn(page, "sql")).toBe("ok");

    // On the surface: the parts, Run, and the rows.
    await expect(page.getByTestId("compose-how-it-ran")).toBeHidden();
    await expect(report(page)).toBeHidden();
    await expect(page.getByTestId("sqlquery-create-list")).toBeHidden();
    await expect(page.locator("button.sqlquery-step")).toHaveCount(0);
    await expect(runLine(page)).toBeVisible();
    await expect(page.getByTestId("sqlquery-diagnostics")).toHaveCount(0);
    await expect(page.getByTestId("sqlquery-out-tab-diagnostics")).toHaveText("Diagnostics");

    // In Diagnostics: the three steps in order; nothing of it is a diagnostic.
    await reveal(page);
    await expect(page.getByTestId("compose-how-it-ran")).toBeVisible();
    const y = async (id: string) => (await page.getByTestId(id).boundingBox())!.y;
    expect(await y("compose-step-generate")).toBeLessThan(await y("compose-step-create"));
    expect(await y("compose-step-create")).toBeLessThan(await y("compose-step-execute"));
    await expect(report(page)).toContainText("First run · 0 reused · 2 regenerated + query · planner calls: 1 · CREATE statements: 2 · dropped: 0");
    await expect(page.getByTestId("sqlquery-diagnostics")).toHaveCount(0);
    await expect(page.getByTestId("sqlquery-out-tab-diagnostics")).toHaveText("Diagnostics");
  });

  test("23: a view that cannot run tells me which view and why; the last good table stays (CR-23)", async ({ page }) => {
    await evaluatedWorkspace(page);
    await addComposition(page);
    expect(await runOn(page, "sql")).toBe("ok");
    const goodRows = await tableRows(page).count();

    // Break the view the tab is on: a column type FHIR does not have.
    await tab(page, "patients").click();
    const patients = JSON.parse(await page.getByTestId("sqlquery-view-editor").inputValue()) as { select: Array<{ column: Array<Record<string, unknown>> }> };
    patients.select[0].column.push({ name: "nope", path: "id", type: "not-a-fhir-type" });
    expect(await nextRun(page, () => page.getByTestId("sqlquery-view-editor").fill(JSON.stringify(patients, null, 2)))).toBe("failed");
    await expect(page.getByTestId("compose-run")).toHaveText("Run · patients");

    await expect(runLine(page)).toHaveAttribute("data-status", "failed");
    await expect(runLine(page)).toHaveAttribute("data-target", "patients");
    await expect(runLine(page)).toHaveText("patients could not run");
    await expect(page.getByTestId("sqlquery-generate-error")).toContainText("label='patients'");
    await expect(page.getByTestId("sqlquery-diagnostics")).toContainText(/not-a-fhir-type/);
    expect(await status(page, "generate")).toBe("failed");
    expect(await status(page, "execute")).toBe("not_run");
    // The Diagnostics tab opened on the failure; the table is where it was, with its last good rows.
    await page.getByTestId("sqlquery-out-tab-table").click();
    await expect(tableRows(page)).toHaveCount(goodRows);
  });

  test("24: a document refused before anything runs names the view tab I am on, not the SQLQuery (CR-24)", async ({ page }) => {
    await evaluatedWorkspace(page);
    await addComposition(page);
    expect(await runOn(page, "sql")).toBe("ok");

    // Clear the name of the view the tab is on: the document is refused before the planner.
    await tab(page, "patients").click();
    expect(await nextRun(page, () => renameView(page, "patients", ""))).toBe("failed");
    await expect(runLine(page)).toHaveAttribute("data-status", "failed");
    await expect(runLine(page)).toHaveText("views[1] could not run");
    await expect(runLine(page)).not.toContainText("SQLQuery");
    await expect(page.getByTestId("sqlquery-generate-error")).toContainText("ComposeDocumentInvalid");
    await expect(page.getByTestId("sqlquery-diagnostics")).toContainText("views[1].label must be a non-empty string");
  });

  test("25: when a run fails and the table keeps the rows of the run before it, the table says whose rows they are (REV-104)", async ({ page }) => {
    await evaluatedWorkspace(page);
    await addComposition(page);
    expect(await runOn(page, "sql")).toBe("ok");
    const reported = (await reportsCount(page)) as number;
    await expect(tableRows(page)).toHaveCount(reported, { timeout: STEP_TIMEOUT });
    await expect(page.getByTestId("compose-stale-rows")).toHaveCount(0);

    // Break a VIEW; its run fails, and the table still shows the SQLQuery's rows.
    await tab(page, "patients").click();
    const patients = JSON.parse(await page.getByTestId("sqlquery-view-editor").inputValue()) as { select: Array<{ column: Array<Record<string, unknown>> }> };
    patients.select[0].column.push({ name: "nope", path: "id", type: "not-a-fhir-type" });
    expect(await nextRun(page, () => page.getByTestId("sqlquery-view-editor").fill(JSON.stringify(patients, null, 2)))).toBe("failed");
    await expect(runLine(page)).toHaveText("patients could not run");
    await page.getByTestId("sqlquery-out-tab-table").click();
    await expect(tableRows(page)).toHaveCount(reported);
    // The rows are labelled by the node that produced them — not left looking like the failed node's.
    const caption = page.getByTestId("compose-stale-rows");
    await expect(caption).toBeVisible();
    await expect(caption).toHaveText(`Rows from the previous successful run: Ran SQLQuery · ${reported} rows`);
    await expect(caption).toHaveAttribute("data-from", "SQLQuery");

    // A good run clears it.
    patients.select[0].column.pop();
    expect(await nextRun(page, () => page.getByTestId("sqlquery-view-editor").fill(JSON.stringify(patients, null, 2)))).toBe("ok");
    await expect(page.getByTestId("compose-stale-rows")).toHaveCount(0);
  });

  test("26: when the request itself throws, How this ran describes the run that could not happen — never the previous run's Execute — ok (REV-103)", async ({ page }) => {
    // A request the worker cannot answer arrives as { ok: false, error } (a thrown handler). Make the
    // worker answer that way for ONE run — the one whose SQL body carries a marker — and normally for the rest.
    await page.addInitScript(() => {
      const original: (msg: unknown, options?: StructuredSerializeOptions) => void = Worker.prototype.postMessage;
      // lib.dom types postMessage as four overloads; a replacement is installed as a plain property.
      Object.defineProperty(Worker.prototype, "postMessage", {
        configurable: true,
        value: function (this: Worker, msg: unknown, options?: StructuredSerializeOptions) {
        const m = msg as { id?: number; type?: string; compose?: { sql?: string } };
          if (m?.type === "compose_sqlquery" && m.compose?.sql === "SELECT 'throw' AS marker") {
            setTimeout(() => this.dispatchEvent(new MessageEvent("message", { data: { id: m.id, type: m.type, ok: false, error: "engine worker stopped on purpose" } })), 0);
            return;
          }
          original.call(this, msg, options);
        },
      });
    });
    await evaluatedWorkspace(page);
    await addComposition(page);
    expect(await runOn(page, "sql")).toBe("ok");
    const reported = (await reportsCount(page)) as number;
    await expect(tableRows(page)).toHaveCount(reported, { timeout: STEP_TIMEOUT });
    await reveal(page);
    await expect(page.getByTestId("compose-step-execute")).toHaveText(new RegExp(`^③ Execute — ok · ${reported} rows · SQLQuery$`));

    // The run whose request throws: the line says the node could not run, and why.
    expect(await nextRun(page, () => page.getByTestId("sqlquery-sql-editor").fill("SELECT 'throw' AS marker"))).toBe("failed");
    await expect(runLine(page)).toHaveText("SQLQuery could not run");
    await expect(page.getByTestId("sqlquery-error")).toContainText("engine worker stopped on purpose");
    // How this ran is THIS run's: no step of the previous run is left standing as ok, and the node is named.
    expect(await status(page, "generate")).toBe("failed");
    expect(await status(page, "create")).toBe("not_run");
    expect(await status(page, "execute")).toBe("failed");
    await expect(page.getByTestId("compose-step-execute")).toHaveText("③ Execute — failed · SQLQuery");
    await expect(page.getByTestId("compose-how-it-ran")).not.toContainText("Execute — ok");
    await expect(report(page)).toContainText("planner calls: 0");
    // The last good rows stay, labelled as the previous run's.
    await page.getByTestId("sqlquery-out-tab-table").click();
    await expect(tableRows(page)).toHaveCount(reported);
    await expect(page.getByTestId("compose-stale-rows")).toHaveText(`Rows from the previous successful run: Ran SQLQuery · ${reported} rows`);
  });
});
