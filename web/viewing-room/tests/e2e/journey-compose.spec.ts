/**
 * JOURNEY tests for composing several views in one SQLQuery — the viewing
 * room's acceptance matrix (feature plan §8.1, VR-1 … VR-17), written from
 * the plan's promises in a user's words.
 *
 * Amendment 2 (owner feedback 2026-12-02): the tab I am on is what runs —
 * the SQLQuery's rows or a view's. The three steps and the cache counters
 * are DETAIL: they live in the Diagnostics tab ("How this ran", always in
 * the DOM, hidden by the tab). The cache is observable by COUNTERS on the
 * `compose-cache-report` line — "First run" vs "Re-run", planner calls,
 * CREATE statements — never by a clock.
 *
 * Amendment 3 (owner feedback 2026-12-02): NO Run button — the active tab
 * runs by itself (a tab change, or an edit after the app's debounce);
 * Cmd/Ctrl+Enter is the explicit re-run. Every run is awaited by its
 * SEQUENCE NUMBER on the run line (`data-run-seq`), never by a button.
 */

import { expect, test, type Page } from "@playwright/test";
import { execFileSync } from "node:child_process";
import { readFileSync, mkdtempSync, writeFileSync, readdirSync } from "node:fs";
import { tmpdir } from "node:os";
import path from "node:path";
import { fileURLToPath } from "node:url";

const COMPOSE = "/?data=local&sample=compose-cms125";
const ROW_TIMEOUT = 90_000;
const VIEW_LABELS = ["patients", "encounters", "conditions", "procedures", "observations"];

async function openComposition(page: Page): Promise<void> {
  await page.goto(COMPOSE);
  const overlay = page.getByTestId("boot-overlay");
  if (await overlay.isVisible().catch(() => false)) {
    await expect(overlay).toBeHidden({ timeout: 180_000 });
  }
  await expect(page.getByTestId("version-badge")).toBeVisible({ timeout: 180_000 });
  await expect(page.getByTestId("compose-editor")).toBeVisible({ timeout: 30_000 });
}

function rows(page: Page) {
  return page.getByTestId("output-table").locator("tbody tr");
}

const report = (page: Page) => page.getByTestId("compose-cache-report");
/** A step's status row lives in the Diagnostics tab (always rendered; the tab only hides it). */
const stepStatus = (page: Page, step: "generate" | "create" | "execute") =>
  page.getByTestId(`compose-step-${step}`).getAttribute("data-status");
const runLine = (page: Page) => page.getByTestId("compose-output-target");
/** Open the Diagnostics tab (the steps and the counters live there). */
const reveal = (page: Page) => page.getByRole("tab", { name: /Diagnostics/ }).click();
/** A tab is selected when it says so (role=tab has no "selected" state Playwright knows). */
const tabSelected = (page: Page, name: string | RegExp) =>
  expect(page.getByRole("tab", { name })).toHaveJSProperty("ariaSelected", "true");

/** Set the SQL body through the editor hook (Monaco has no <textarea>). */
async function setSql(page: Page, sql: string): Promise<void> {
  await page.evaluate((next) => {
    (window as any).__vrComposeEditors.sql.setValue(next);
  }, sql);
}

/** Replace the whole composition document (what the editor's onChange would do). */
async function setDocument(page: Page, doc: unknown): Promise<void> {
  await page.evaluate((next) => {
    (window as any).__vrComposeSetDocument(next);
  }, JSON.stringify(doc, null, 2));
}

async function currentDocument(page: Page): Promise<any> {
  return page.evaluate(() => JSON.parse((window as any).__vrComposeDocument()));
}

/**
 * Wait for the auto-run an EDIT triggers to complete: the "recalculating…"
 * badge shows from the edit until the run lands (the texts differ from the
 * ones the last run was computed from), and the line is not running.
 */
async function waitForRun(page: Page): Promise<void> {
  await expect(page.getByTestId("recalc-status")).toBeVisible({ timeout: 10_000 });
  await expect(page.getByTestId("recalc-status")).toHaveCount(0, { timeout: ROW_TIMEOUT });
  await expect
    .poll(async () => runLine(page).getAttribute("data-status"), { timeout: ROW_TIMEOUT })
    .toMatch(/^(ok|failed)$/);
  await expect(runLine(page)).toHaveAttribute("data-running", "false", { timeout: ROW_TIMEOUT });
}

/** The one explicit run: Cmd/Ctrl+Enter re-runs the tab I am on, even when nothing changed. */
const pressRun = (page: Page) => page.keyboard.press("Control+Enter");
const rerun = (page: Page) => nextRun(page, () => pressRun(page));

/** The run line carries the run's sequence number: the signal a run completed, whatever tab is open. */
const runSeq = (page: Page) => runLine(page).getAttribute("data-run-seq");

/** Wait for the next completed run (a new sequence number) after a trigger. */
async function nextRun(page: Page, trigger: () => Promise<void>): Promise<"ok" | "failed"> {
  const before = await runSeq(page);
  await trigger();
  await expect.poll(async () => runSeq(page), { timeout: ROW_TIMEOUT }).not.toBe(before);
  await expect.poll(async () => runLine(page).getAttribute("data-status"), { timeout: ROW_TIMEOUT }).toMatch(/^(ok|failed)$/);
  return (await runLine(page).getAttribute("data-status")) as "ok" | "failed";
}

/**
 * "The tab I am on is what runs": opening a tab runs it (no press). A tab
 * that is already open does not re-run on a click, so that is the explicit
 * re-run instead.
 */
async function runOn(page: Page, tab: "sql" | string): Promise<"ok" | "failed"> {
  const t = page.getByTestId(tab === "sql" ? "compose-tab-sql" : `compose-tab-view-${tab}`);
  if ((await t.getAttribute("aria-selected")) === "true") return rerun(page);
  return nextRun(page, () => t.click());
}

/** The output tab that is open now, by id (the app must not move me off it when a run it started fails). */
const outputTabOpen = (page: Page) =>
  page.locator('[role="tablist"][aria-label="Output views"] [role="tab"][aria-selected="true"]').getAttribute("id");

async function firstRun(page: Page): Promise<void> {
  await openComposition(page);
  await expect(rows(page)).toHaveCount(66, { timeout: ROW_TIMEOUT });
  await expect(report(page)).toContainText("First run", { timeout: ROW_TIMEOUT });
  await expect(report(page)).toContainText("CREATE statements: 5");
  // The default run is the SQLQuery's, because the SQLQuery tab is the one that opens.
  await expect(runLine(page)).toHaveText("Ran SQLQuery · 66 rows");
  await tabSelected(page, "SQLQuery");
  // There is no Run button: the tab I am on runs by itself.
  await expect(page.getByTestId("compose-run")).toHaveCount(0);
}

test.describe("SQLQuery composition — viewing room", () => {
  test("1: opens with a tab per part and one row per patient", async ({ page }) => {
    await openComposition(page);

    const tabs = page.getByTestId("compose-tabs");
    await expect(tabs.getByTestId("compose-tab-sql")).toHaveText("SQLQuery");
    for (const label of VIEW_LABELS) {
      await expect(tabs.getByTestId(`compose-tab-view-${label}`)).toHaveText(`VD ${label}`);
    }
    // One "+" offers the kinds of view; there is no separate button per kind.
    await expect(page.getByTestId("compose-add")).toHaveText("+");
    await expect(page.getByTestId("compose-add-view")).toHaveCount(0);
    await expect(page.getByTestId("compose-add-sqlview")).toHaveCount(0);

    await expect(rows(page)).toHaveCount(66, { timeout: ROW_TIMEOUT });
    const header = await page.getByTestId("output-table").locator("thead").innerText();
    for (const column of ["patient", "birth_date", "visits", "conditions", "last_mammogram", "mastectomy"]) {
      expect(header).toContain(column);
    }
    const body = await page.getByTestId("output-table").innerText();
    expect(body).toMatch(/true/);
    await expect(page.getByTestId("diagnostics-list")).toHaveCount(0);
  });

  test("8: after I run, Diagnostics shows step ① Generate with each CREATE VIEW and the query (VR-2)", async ({ page }) => {
    await firstRun(page);

    // Nothing mechanical on the surface; it is all behind the Diagnostics tab.
    await expect(page.getByTestId("compose-how-it-ran")).toBeHidden();
    await reveal(page);
    await expect(page.getByTestId("compose-how-it-ran")).toBeVisible();
    await expect(page.getByTestId("compose-step-generate")).toHaveAttribute("data-status", "ok");
    await expect(page.getByTestId("compose-step-generate")).toContainText("5 regenerated + query · planner calls: 1");
    for (const label of VIEW_LABELS) {
      await expect(page.getByTestId(`compose-create-sql-${label}`)).toContainText(`CREATE OR REPLACE VIEW "${label}" AS`);
    }

    await page.getByRole("tab", { name: "SQL", exact: true }).click();
    const sql = (await page.getByTestId("sql-view").innerText()).replace(/\s+/g, " ");
    let last = -1;
    for (const label of VIEW_LABELS) {
      const at = sql.indexOf(`CREATE OR REPLACE VIEW "${label}" AS`);
      expect(at, label).toBeGreaterThan(last);
      last = at;
    }
    expect(sql.indexOf("right(p.patient_id, 6)")).toBeGreaterThan(last);
    expect(sql).toContain("'Patient'");
    expect(sql).toContain("FROM patients p");
  });

  test("9: step ② Create in Diagnostics tells me which views the engine holds and their columns (VR-3)", async ({ page }) => {
    await firstRun(page);

    await reveal(page);
    expect(await stepStatus(page, "create")).toBe("ok");
    await expect(page.getByTestId("compose-step-create")).toHaveText(/② Create — ok · DuckDB-WASM holds 5 views · 5 created · dropped: 0/);
    await expect(page.getByTestId("compose-create-summary")).toContainText("5 views");
    const list = page.getByTestId("compose-create-list");
    await list.locator("summary").click();
    for (const label of VIEW_LABELS) {
      await expect(list).toContainText(label);
    }
    await expect(list).toContainText("patient_id");
    await expect(list).toContainText("birth_date");
    await expect(list).toContainText("performed");
  });

  test("10: I re-run the SQLQuery and the query runs over exactly those views; all three steps read ok in Diagnostics (VR-4)", async ({ page }) => {
    await firstRun(page);

    expect(await rerun(page)).toBe("ok");
    await expect(rows(page)).toHaveCount(66);
    await reveal(page);
    for (const step of ["generate", "create", "execute"] as const) expect(await stepStatus(page, step)).toBe("ok");
    await expect(page.getByTestId("compose-step-execute")).toHaveText("③ Execute — ok · 66 rows · SQLQuery");
    await expect(report(page)).toHaveText("Re-run · 5 reused · 0 regenerated · planner calls: 0 · CREATE statements: 0 · dropped: 0");
    await expect(page.getByTestId("diagnostics-list")).toHaveCount(0);
  });

  test("3: the SQL drives the table, and an unknown table fails at the execute step, named", async ({ page }) => {
    await firstRun(page);

    const original = (await page.evaluate(() => (window as any).__vrComposeEditors.sql.getValue())) as string;
    await setSql(page, original.replace("FROM patients p", "FROM patients p\nWHERE p.birth_date < '1960-01-01'"));
    await expect(rows(page)).not.toHaveCount(66, { timeout: ROW_TIMEOUT });
    const filtered = await rows(page).count();
    expect(filtered).toBeGreaterThan(0);
    expect(filtered).toBeLessThan(66);

    const tabBefore = await outputTabOpen(page);
    expect(tabBefore).toBe("vr-tab-table");
    await setSql(page, "SELECT * FROM no_such_view");
    await waitForRun(page);
    expect(await stepStatus(page, "execute")).toBe("failed");
    expect(await stepStatus(page, "generate")).toBe("ok");
    expect(await stepStatus(page, "create")).toBe("ok");
    // The run the edit started announces its failure and leaves me where I was: Diagnostics carries it.
    await expect(runLine(page)).toHaveText("SQLQuery could not run");
    expect(await outputTabOpen(page)).toBe(tabBefore);
    await expect(page.getByRole("tab", { name: "Diagnostics (1)", exact: true })).toHaveCount(1);
    await expect(page.getByTestId("diagnostics-list")).toContainText("no_such_view");
  });

  test("4: removing a view drops its table too — nothing stale answers", async ({ page }) => {
    await firstRun(page);

    // The query reads `observations`; take that view away.
    await page.getByTestId("compose-tab-view-observations").click();
    await page.getByTestId("compose-remove-view").click();
    await expect(page.getByTestId("compose-tab-view-observations")).toHaveCount(0);

    await waitForRun(page);
    await expect(runLine(page)).toHaveText("SQLQuery could not run");
    await expect(page.getByRole("tab", { name: "Diagnostics (1)", exact: true })).toHaveCount(1);
    await expect(page.getByTestId("diagnostics-list")).toContainText("observations");
    await expect(report(page)).toContainText("dropped: 1");
    await expect(page.getByTestId("compose-create-list")).not.toContainText("observations");
  });

  test("5: a half-edited ViewDefinition stays editable; the table keeps the last valid run and the tab I am on does not move", async ({ page }) => {
    await firstRun(page);
    expect(await outputTabOpen(page)).toBe("vr-tab-table");

    await page.getByTestId("compose-tab-view-patients").click();
    await page.evaluate(() => (window as any).__vrComposeEditors["view:0"].setValue('{"resource": "Patient", '));
    await expect(page.getByTestId("compose-json-error")).toBeVisible();
    await expect(page.getByTestId("compose-json-error")).toContainText("Not valid JSON yet");
    await expect(rows(page)).toHaveCount(66);
    await expect(page.getByTestId("compose-tab-view-patients")).toBeVisible();

    await page.evaluate(() =>
      (window as any).__vrComposeEditors["view:0"].setValue(
        JSON.stringify({
          name: "patients",
          resource: "Patient",
          select: [
            {
              column: [
                { name: "patient_id", path: "id", type: "string" },
                { name: "patient_ref", path: "'Patient/' + id", type: "string" },
                { name: "family", path: "name.first().family", type: "string" },
                { name: "given", path: "name.first().given.first()", type: "string" },
                { name: "birth_date", path: "birthDate", type: "date" },
                { name: "gender", path: "gender", type: "string" },
              ],
            },
          ],
        }),
      ),
    );
    await expect(page.getByTestId("compose-json-error")).toHaveCount(0);
    // The view's own run lands (the tab I am on is `patients`) and I am not moved: the Output table is where I was.
    await expect(runLine(page)).toHaveAttribute("data-status", "ok", { timeout: ROW_TIMEOUT });
    await expect(runLine(page)).toHaveText(/^Ran patients · \d+ rows$/);
    expect(await outputTabOpen(page)).toBe("vr-tab-table");
    await expect(rows(page)).not.toHaveCount(0, { timeout: ROW_TIMEOUT });
    await expect(page.getByTestId("output-table").locator("thead")).toContainText("patient_id");
  });

  test("11: an SQLView is expanded before what uses it", async ({ page }) => {
    await firstRun(page);
    const doc = await currentDocument(page);
    const patients = doc.views.find((v: any) => v.label === "patients");
    await setDocument(page, {
      ...doc,
      sql: "SELECT family, birth_date FROM adults ORDER BY family",
      views: [
        { kind: "sqlView", label: "adults", resource: "https://example.org/SQLView/adults", sql: "SELECT * FROM patients WHERE birth_date < '2008-01-01'", dependsOn: ["patients"] },
        patients,
      ],
    });
    await waitForRun(page);
    await expect(rows(page)).toHaveCount(66, { timeout: ROW_TIMEOUT });

    expect(await runOn(page, "sql")).toBe("ok");
    await page.getByRole("tab", { name: "SQL", exact: true }).click();
    const sql = (await page.getByTestId("sql-view").innerText()).replace(/\s+/g, " ");
    expect(sql.indexOf('CREATE OR REPLACE VIEW "patients" AS')).toBeGreaterThan(-1);
    expect(sql.indexOf('CREATE OR REPLACE VIEW "patients" AS')).toBeLessThan(sql.indexOf('CREATE OR REPLACE VIEW "adults" AS'));
    expect(sql.indexOf('CREATE OR REPLACE VIEW "adults" AS')).toBeLessThan(sql.indexOf("FROM adults"));
    await expect(page.getByTestId("compose-tab-view-adults")).toContainText("adults");
  });

  test("12: a ring of SQLViews is reported as a cycle, naming a label; no step ran", async ({ page }) => {
    await firstRun(page);
    await setDocument(page, {
      compose: 1,
      name: "Ring",
      sql: "SELECT * FROM a",
      views: [
        { kind: "sqlView", label: "a", resource: "https://example.org/SQLView/a", sql: "SELECT * FROM b", dependsOn: ["b"] },
        { kind: "sqlView", label: "b", resource: "https://example.org/SQLView/b", sql: "SELECT * FROM a", dependsOn: ["a"] },
      ],
    });
    await waitForRun(page);

    expect(await stepStatus(page, "generate")).toBe("failed");
    expect(await stepStatus(page, "create")).toBe("not_run");
    expect(await stepStatus(page, "execute")).toBe("not_run");
    await expect(runLine(page)).toHaveAttribute("data-status", "failed");
    await expect(runLine(page)).toHaveText("SQLQuery could not run");
    await expect(page.getByTestId("compose-generate-error")).toContainText("SQLQueryCycleError");
    await expect(page.getByTestId("diagnostics-list")).toContainText("Cycle detected");
    await expect(page.getByTestId("diagnostics-list")).toContainText(/label '(a|b)'/);
    // Nothing empty appears: the last good table stays.
    await expect(rows(page)).toHaveCount(66);
  });

  test("13: a missing dependency names its label and canonical", async ({ page }) => {
    await firstRun(page);
    await setDocument(page, {
      compose: 1,
      name: "Dangling",
      sql: "SELECT * FROM adults",
      views: [
        { kind: "sqlView", label: "adults", resource: "https://example.org/SQLView/adults", sql: "SELECT * from nowhere", dependsOn: ["nowhere"] },
      ],
    });
    await waitForRun(page);

    expect(await stepStatus(page, "generate")).toBe("failed");
    await expect(runLine(page)).toHaveText("SQLQuery could not run");
    await expect(page.getByTestId("compose-generate-error")).toContainText("SQLQueryMaterializationError");
    await expect(page.getByTestId("diagnostics-list")).toContainText("label='nowhere'");
    await expect(page.getByTestId("diagnostics-list")).toContainText("nowhere");
    await expect(rows(page)).toHaveCount(66);
  });

  test("6: downloads as a FHIR Bundle holding the Library and every ViewDefinition", async ({ page }) => {
    await firstRun(page);

    const download = page.waitForEvent("download");
    await page.getByTestId("compose-download").click();
    const file = await download;
    expect(file.suggestedFilename()).toBe("breast-cancer-screening-evidence.bundle.json");

    const bundle = JSON.parse(readFileSync((await file.path()) as string, "utf8"));
    expect(bundle.resourceType).toBe("Bundle");
    expect(bundle.type).toBe("collection");
    expect(bundle.entry).toHaveLength(6);
    const library = bundle.entry[0];
    expect(library.resourceType).toBe("Library");
    expect(library.meta.profile).toEqual(["http://hl7.org/fhir/uv/sql-on-fhir/StructureDefinition/SQLQuery"]);
    expect(library.type.coding[0]).toEqual({ system: "http://hl7.org/fhir/uv/sql-on-fhir/CodeSystem/LibraryTypesCodes", code: "sql-query" });
    expect(library.relatedArtifact.map((r: { label: string }) => r.label)).toEqual(VIEW_LABELS);
    const sql = Buffer.from(library.content[0].data, "base64").toString("utf8");
    expect(sql).toContain("FROM patients p");
    expect(bundle.entry.slice(1).map((e: { resource: string }) => e.resource)).toEqual(["Patient", "Encounter", "Condition", "Procedure", "Observation"]);
    // Every ViewDefinition says what it is called: the url its relatedArtifact names.
    for (const entry of bundle.entry.slice(1)) {
      expect(library.relatedArtifact.some((r: { resource: string }) => r.resource === entry.url)).toBe(true);
    }
  });

  test("7: is listed in the gallery under its own group", async ({ page }) => {
    await page.goto("/?data=local");
    const picker = page.locator("select").first();
    const group = picker.locator("optgroup[label='SQLQuery composition']");
    await expect(group).toHaveCount(1);
    await expect(group.locator("option")).toHaveCount(1);
    await expect(group.locator("option")).toHaveText(/Screening evidence, five views/);

    await page.goto("/?data=local&suite=compose");
    await expect(page.getByTestId("version-badge")).toBeVisible({ timeout: 180_000 });
    await expect(page.getByTestId("compose-editor")).toBeVisible({ timeout: 30_000 });
    await expect(rows(page)).toHaveCount(66, { timeout: ROW_TIMEOUT });
  });

  test("15: first run creates every view; an unchanged re-run reuses them all and issues zero planner calls and zero CREATE statements", async ({ page }) => {
    await firstRun(page);
    await expect(report(page)).toContainText("planner calls: 1");
    await expect(report(page)).toContainText("5 regenerated");
    const before = await page.getByTestId("output-table").innerText();

    expect(await runOn(page, "sql")).toBe("ok");
    await expect(report(page)).toContainText("Re-run");
    await expect(report(page)).toContainText("5 reused");
    await expect(report(page)).toContainText("planner calls: 0");
    await expect(report(page)).toContainText("CREATE statements: 0");
    expect(await stepStatus(page, "execute")).toBe("ok");
    expect(await page.getByTestId("output-table").innerText()).toBe(before);
  });

  test("16: editing the query regenerates no view; editing one view regenerates only it", async ({ page }) => {
    await firstRun(page);
    const original = (await page.evaluate(() => (window as any).__vrComposeEditors.sql.getValue())) as string;

    await setSql(page, original.replace("FROM patients p", "FROM patients p\nWHERE p.gender = 'female'"));
    await waitForRun(page);
    await expect(report(page)).toContainText("Re-run");
    await expect(report(page)).toContainText("5 reused");
    await expect(report(page)).toContainText("0 regenerated");
    await expect(report(page)).toContainText("0 regenerated + query");
    await expect(report(page)).toContainText("planner calls: 1");
    await expect(report(page)).toContainText("CREATE statements: 0");
    await expect(rows(page)).not.toHaveCount(66);

    // Back to the original, then edit ONE view: only that view is regenerated.
    await setSql(page, original);
    await waitForRun(page);
    await page.getByTestId("compose-tab-view-conditions").click();
    const conditions = (await page.evaluate(() => (window as any).__vrComposeEditors["view:2"].getValue())) as string;
    const parsed = JSON.parse(conditions) as { select: Array<{ column: Array<Record<string, unknown>> }> };
    parsed.select[0].column.push({ name: "abatement", path: "abatementDateTime", type: "dateTime" });
    await page.evaluate((next) => (window as any).__vrComposeEditors["view:2"].setValue(next), JSON.stringify(parsed, null, 2));
    await waitForRun(page);
    // The tab I am on is `conditions`, so THAT is what re-ran: only it was regenerated.
    await expect(report(page)).toHaveText("First run · 0 reused · 1 regenerated · planner calls: 1 · CREATE statements: 1 · dropped: 0");
    await expect(runLine(page)).toHaveAttribute("data-target", "conditions");
    // Back on the SQLQuery: its siblings were reused, only `conditions` was regenerated.
    expect(await runOn(page, "sql")).toBe("ok");
    // (The conditions block it needed was already regenerated by that view's run.)
    await expect(report(page)).toContainText("5 reused");
    await expect(report(page)).toContainText("0 regenerated");
    await expect(report(page)).toContainText("planner calls: 0");
    await expect(report(page)).toContainText("CREATE statements: 0");
    await expect(rows(page)).toHaveCount(66);
  });

  test("17: editing a nested dependency regenerates the view that depends on it and re-creates both", async ({ page }) => {
    await firstRun(page);
    const doc = await currentDocument(page);
    const patients = doc.views.find((v: any) => v.label === "patients");
    await setDocument(page, {
      compose: 1,
      name: "Nested",
      sql: "SELECT * FROM people ORDER BY family",
      views: [
        { ...patients, viewDefinition: { ...patients.viewDefinition, select: [{ column: [...patients.viewDefinition.select[0].column, { name: "active", path: "active", type: "boolean" }] }] } },
        { kind: "sqlView", label: "people", resource: "https://example.org/SQLView/people", sql: "SELECT * FROM patients", dependsOn: ["patients"] },
      ],
    });
    await waitForRun(page);
    await expect(rows(page)).toHaveCount(66, { timeout: ROW_TIMEOUT });

    // Edit the view BELOW: add one more column; the one above follows.
    const edited = await currentDocument(page);
    edited.views[0].viewDefinition.select[0].column.push({ name: "multiple_birth", path: "multipleBirthBoolean", type: "boolean" });
    await nextRun(page, () => setDocument(page, edited));
    await expect(report(page)).toContainText("2 regenerated");
    await expect(report(page)).toContainText("0 reused");
    await expect(report(page)).toContainText("planner calls: 1");
    // Both blocks regenerate: `patients` in its own block AND inside `people`'s
    // block (Python repeats it there; the statement is identical), plus `people`.
    await expect(report(page)).toContainText("CREATE statements: 3");
    const header = await page.getByTestId("output-table").locator("thead").innerText();
    expect(header).toContain("multiple_birth");
    await expect(rows(page)).toHaveCount(66);
  });

  test("18: after a page reload the report says First run and every CREATE is issued", async ({ page }) => {
    await firstRun(page);
    await page.reload();
    await expect(page.getByTestId("version-badge")).toBeVisible({ timeout: 180_000 });
    await expect(rows(page)).toHaveCount(66, { timeout: ROW_TIMEOUT });
    await expect(report(page)).toContainText("First run");
    await expect(report(page)).toContainText("CREATE statements: 5");
    await expect(report(page)).toContainText("planner calls: 1");
  });

  test("19: a reloaded dataset gives the new rows with zero CREATE statements", async ({ page }) => {
    await firstRun(page);
    const bodyBefore = await page.getByTestId("output-table").innerText();
    expect(bodyBefore).toMatch(/true/);

    // Take every non-Patient resource out of the dataset (the resources pane's Editor tab holds the Monaco hook).
    await page.getByRole("tab", { name: "Editor" }).click();
    // The editor mounts with its tab; wait for its hook before writing through it.
    await page.waitForFunction(() => Boolean((window as any).__vrResourcesEditor), null, { timeout: 30_000 });
    await page.evaluate(() => {
      const editor = (window as any).__vrResourcesEditor;
      const kept = editor
        .getValue()
        .split("\n")
        .filter((line: string) => line.trim() === "" || /"resourceType"\s*:\s*"Patient"/.test(line))
        .join("\n");
      editor.setValue(kept);
    });
    await waitForRun(page);
    await expect(report(page)).toContainText("CREATE statements: 0");
    await expect(report(page)).toContainText("planner calls: 0");
    await expect(rows(page)).toHaveCount(66);
    await expect(page.getByTestId("output-table")).not.toContainText("true");
  });

  test("14: a wheel without the planner disables composition with the reason; it never shows an empty table", async ({ page }) => {
    // Build, at test time, a wheel whose sqlquery package no longer exports the planner.
    const publicDir = fileURLToPath(new URL("../../public", import.meta.url));
    const wheelName = readdirSync(publicDir).find((f) => /^fhir4ds_v2-.*\.whl$/.test(f));
    if (!wheelName) throw new Error("no wheel in public/");
    const outDir = mkdtempSync(path.join(tmpdir(), "vr-noplanner-"));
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
        "            text = data.decode('utf-8').replace('    plan_sqlquery_parts,\\n', '').replace('    \"plan_sqlquery_parts\",\\n', '')",
        "            data = text.encode('utf-8')",
        "        zout.writestr(item, data)",
      ].join("\n"),
    );
    execFileSync("python3", [script, path.join(publicDir, wheelName), outWheel]);
    const bytes = readFileSync(outWheel);

    await page.route(/fhir4ds_v2-.*\.whl/, (route) =>
      route.fulfill({ status: 200, contentType: "application/x-wheel+zip", body: bytes, headers: { "Cross-Origin-Resource-Policy": "cross-origin" } }),
    );
    await page.goto(COMPOSE);
    const overlay = page.getByTestId("boot-overlay");
    if (await overlay.isVisible().catch(() => false)) {
      await expect(overlay).toBeHidden({ timeout: 180_000 });
    }
    await expect(page.getByTestId("version-badge")).toBeVisible({ timeout: 180_000 });

    await expect(page.getByTestId("compose-unavailable")).toBeVisible({ timeout: 30_000 });
    await expect(page.getByTestId("compose-unavailable")).toContainText("plan_sqlquery_parts");
    await expect(page.getByTestId("output-table")).toHaveCount(0);
    await expect(page.getByTestId("compose-how-it-ran")).toHaveText(/Not run yet\./);
    await expect(runLine(page)).toHaveText("Not run yet.");
    await expect(page.getByTestId("compose-add")).toBeDisabled();
  });

  // ---- Amendment 2: the tab I am on is what runs --------------------------
  const PATIENTS_COLUMNS = ["patient_id", "patient_ref", "family", "given", "birth_date", "gender"];

  test("20: the tab I am on is what runs — a view tab runs and the table shows THAT view's rows (VR-20)", async ({ page }) => {
    await firstRun(page);

    await page.getByTestId("compose-tab-view-patients").click();
    await tabSelected(page, "VD patients");
    expect(await nextRun(page, async () => undefined)).toBe("ok");

    // Its columns, its row count — not the query's.
    const header = (await page.getByTestId("output-table").locator("thead").innerText()).split(/\s+/);
    for (const column of PATIENTS_COLUMNS) expect(header).toContain(column);
    expect(header).not.toContain("visits");
    expect(header).not.toContain("patient");
    const count = await rows(page).count();
    expect(count).toBeGreaterThan(0);
    await expect(runLine(page)).toHaveText(`Ran patients · ${count} rows`);
    await expect(runLine(page)).toHaveAttribute("data-target", "patients");
    await expect(runLine(page)).toHaveAttribute("data-status", "ok");
    await reveal(page);
    await expect(page.getByTestId("compose-step-execute")).toHaveText(`③ Execute — ok · ${count} rows · ViewDefinition patients`);
    // The query was never asked for.
    await expect(report(page)).toHaveText("Re-run · 1 reused · 0 regenerated · planner calls: 0 · CREATE statements: 0 · dropped: 0");
    await expect(page.getByTestId("compose-step-create")).toHaveText(/② Create — ok · DuckDB-WASM holds 1 views · 1 verified present · dropped: 0/);
  });

  test("21: back on the SQLQuery tab, Run gives the joined rows back, and the line names the SQLQuery (VR-21)", async ({ page }) => {
    await firstRun(page);
    await page.getByTestId("compose-tab-view-patients").click();
    expect(await nextRun(page, async () => undefined)).toBe("ok");
    await expect(runLine(page)).toHaveAttribute("data-target", "patients");

    expect(await runOn(page, "sql")).toBe("ok");
    await expect(rows(page)).toHaveCount(66);
    const header = await page.getByTestId("output-table").locator("thead").innerText();
    for (const column of ["patient", "visits", "conditions"]) expect(header).toContain(column);
    // The run line always names the node that ACTUALLY ran.
    await expect(runLine(page)).toHaveText("Ran SQLQuery · 66 rows");
    await reveal(page);
    await expect(page.getByTestId("compose-step-execute")).toHaveText("③ Execute — ok · 66 rows · SQLQuery");
  });

  test("22: nothing mechanical on the surface; Diagnostics holds How this ran, and a clean run counts zero diagnostics (VR-22)", async ({ page }) => {
    await firstRun(page);

    // The surface: the parts, Run, and the rows — no steps, no counters.
    await expect(page.getByTestId("compose-step-generate")).toBeHidden();
    await expect(page.getByTestId("compose-step-create")).toBeHidden();
    await expect(page.getByTestId("compose-cache-report")).toBeHidden();
    await expect(page.getByTestId("compose-create-list")).toBeHidden();
    await expect(page.locator("button.compose-step")).toHaveCount(0);
    // The parts, the rows — and no Run button at all (Amendment 3).
    await expect(page.getByTestId("compose-run")).toHaveCount(0);
    await expect(runLine(page)).toBeVisible();
    await expect(page.getByTestId("diagnostics-list")).toHaveCount(0);
    await expect(page.getByRole("tab", { name: "Diagnostics", exact: true })).toHaveCount(1);

    // In Diagnostics: the three steps in order, and what was regenerated and reused — not counted as a diagnostic.
    await reveal(page);
    const how = page.getByTestId("compose-how-it-ran");
    await expect(how).toBeVisible();
    await expect(how).toHaveAttribute("class", "compose-how-it-ran");
    const y = async (id: string) => (await page.getByTestId(id).boundingBox())!.y;
    expect(await y("compose-step-generate")).toBeLessThan(await y("compose-step-create"));
    expect(await y("compose-step-create")).toBeLessThan(await y("compose-step-execute"));
    await expect(page.getByTestId("compose-step-generate")).toContainText("0 reused · 5 regenerated + query · planner calls: 1");
    await expect(report(page)).toContainText("First run · 0 reused · 5 regenerated + query · planner calls: 1 · CREATE statements: 5 · dropped: 0");
    await expect(page.getByTestId("diagnostics-list")).toHaveCount(0);
    await expect(page.getByRole("tab", { name: "Diagnostics", exact: true })).toHaveCount(1);
    await expect(page.locator(".diagnostic-card")).toHaveCount(0);
  });

  test("23: a view built on another one, run from its tab, is refreshed when the one below it changes (VR-23)", async ({ page }) => {
    await firstRun(page);
    const doc = await currentDocument(page);
    const patients = doc.views.find((v: any) => v.label === "patients");
    await setDocument(page, {
      ...doc,
      sql: "SELECT * FROM adults ORDER BY family",
      views: [
        patients,
        { kind: "sqlView", label: "adults", resource: "https://example.org/SQLView/adults", sql: "SELECT * FROM patients WHERE birth_date < '2008-01-01'", dependsOn: ["patients"] },
      ],
    });
    await waitForRun(page);
    expect(await runOn(page, "adults")).toBe("ok");
    await expect(runLine(page)).toHaveAttribute("data-target", "adults");
    const before = await rows(page).count();
    expect(before).toBeGreaterThan(0);
    await reveal(page);
    // Its dependencies are created first, then itself.
    await expect(report(page)).toHaveText("Re-run · 1 reused · 0 regenerated · planner calls: 0 · CREATE statements: 0 · dropped: 0");

    // Edit the view BELOW (the tab I am on is still `adults`, so that is what runs).
    const edited = await currentDocument(page);
    edited.views[0].viewDefinition.select[0].column.push({ name: "multiple_birth", path: "multipleBirthBoolean", type: "boolean" });
    await page.getByTestId("compose-tab-view-adults").click();
    expect(await nextRun(page, () => setDocument(page, edited))).toBe("ok");
    await tabSelected(page, "SQLView adults");
    await expect(report(page)).toHaveText("First run · 0 reused · 1 regenerated · planner calls: 1 · CREATE statements: 2 · dropped: 0");
    await expect(page.getByTestId("output-table").locator("thead")).toContainText("multiple_birth");
    await expect(rows(page)).toHaveCount(before);
    await expect(runLine(page)).toHaveText(`Ran adults · ${before} rows`);
  });

  test("24: when the view I am on is broken I am told which view and why; the last good table stays and nothing empty appears (VR-24)", async ({ page }) => {
    await firstRun(page);
    await page.getByTestId("compose-tab-view-patients").click();
    expect(await nextRun(page, async () => undefined)).toBe("ok");

    // Break the view the tab is on: a column type FHIR does not have.
    const broken = await currentDocument(page);
    broken.views[0].viewDefinition.select[0].column.push({ name: "nope", path: "id", type: "not-a-fhir-type" });
    expect(await nextRun(page, () => setDocument(page, broken))).toBe("failed");

    await expect(runLine(page)).toHaveAttribute("data-status", "failed");
    await expect(runLine(page)).toHaveAttribute("data-target", "patients");
    await expect(runLine(page)).toHaveText("patients could not run");
    await expect(page.getByTestId("diagnostics-list")).toContainText("patients");
    await expect(page.getByTestId("diagnostics-list")).toContainText(/not-a-fhir-type/);
    expect(await stepStatus(page, "generate")).toBe("failed");
    expect(await stepStatus(page, "execute")).toBe("not_run");
    // The Diagnostics tab carries the failure (its count); the table is where I was, with its last good rows.
    await expect(page.getByRole("tab", { name: "Diagnostics (1)", exact: true })).toHaveCount(1);
    expect(await outputTabOpen(page)).toBe("vr-tab-table");
    const count = await rows(page).count();
    expect(count).toBeGreaterThan(0);
    await expect(rows(page).first()).toBeVisible();
  });

  test("25: a document refused before anything runs names the node I am on, not the SQLQuery (VR-25)", async ({ page }) => {
    await firstRun(page);
    await page.getByTestId("compose-tab-view-patients").click();
    expect(await nextRun(page, async () => undefined)).toBe("ok");

    // Clear the name of the view the tab is on: the document is refused before the planner.
    expect(await nextRun(page, () => page.getByTestId("compose-view-label").fill(""))).toBe("failed");
    await expect(runLine(page)).toHaveAttribute("data-status", "failed");
    await expect(runLine(page)).toHaveText("views[0] could not run");
    await expect(runLine(page)).not.toContainText("SQLQuery");
    await expect(page.getByTestId("compose-generate-error")).toContainText("ComposeDocumentInvalid");
    await expect(page.getByTestId("diagnostics-list")).toContainText("views[0].label must be a non-empty string");
  });

  // ---- Amendment 3: the active tab runs by itself; kinds; one "+"; Built on ----
  const composeTab = (page: Page, kind: "SQLQuery" | "VD" | "SQLView", label?: string) =>
    page.getByRole("tab", { name: kind === "SQLQuery" ? "SQLQuery" : `${kind} ${label}`, exact: true });
  const addMenu = (page: Page) => page.getByTestId("compose-add-menu");
  /** Open the "+" menu from the keyboard and choose an item. */
  async function addFromMenu(page: Page, item: "view" | "sqlview"): Promise<void> {
    await nextRun(page, async () => {
      await page.getByTestId("compose-add").focus();
      await page.keyboard.press("Enter");
      await expect(addMenu(page)).toBeVisible();
      if (item === "sqlview") await page.keyboard.press("ArrowDown");
      await page.keyboard.press("Enter");
    });
  }
  /** Set an SQLView tab's own definition (what its JSON editor holds). */
  const setSqlView = (page: Page, index: number, sql: string, dependsOn: string[]) =>
    page.evaluate(
      ([i, next]) => (window as any).__vrComposeEditors[`view:${i}`].setValue(JSON.stringify({ kind: "sqlView", sql: next.sql, dependsOn: next.dependsOn }, null, 2)),
      [index, { sql, dependsOn }] as const,
    );
  const diagnosticsTab = (page: Page) => page.getByRole("tab", { name: /^Diagnostics/ });
  /** The run detail, for a failure's message: a failed assertion names what the app said. */
  async function howItRanText(page: Page): Promise<string> {
    return `${await runLine(page).innerText()} | ${(await page.getByTestId("compose-how-it-ran").innerText()).replace(/\s+/g, " ")} | ${JSON.stringify((await currentDocument(page)).views.slice(5))}`;
  }

  test("26: clicking a tab runs that node's rows — there is no Run button (VR-26)", async ({ page }) => {
    await firstRun(page);
    await expect(page.getByTestId("compose-run")).toHaveCount(0);
    const before = await runSeq(page);

    await page.getByTestId("compose-tab-view-encounters").click();
    await expect.poll(async () => runSeq(page), { timeout: ROW_TIMEOUT }).not.toBe(before);
    await expect(runLine(page)).toHaveAttribute("data-status", "ok");
    await expect(runLine(page)).toHaveText(/^Ran encounters · \d+ rows$/);
    const header = (await page.getByTestId("output-table").locator("thead").innerText()).split(/\s+/);
    for (const column of ["encounter_id", "patient_ref", "started"]) expect(header).toContain(column);
    expect(header).not.toContain("family");
    expect(header).not.toContain("visits");
    expect(await rows(page).count()).toBeGreaterThan(0);
  });

  test("27: an edit re-runs the active node after the debounce, with the badge (VR-27)", async ({ page }) => {
    await firstRun(page);
    const original = (await page.evaluate(() => (window as any).__vrComposeEditors.sql.getValue())) as string;
    const before = await runSeq(page);

    await setSql(page, original.replace("FROM patients p", "FROM patients p\nWHERE p.gender = 'female'"));
    // I can see that it is recalculating, from the edit until the answer lands.
    await expect(page.getByTestId("recalc-status")).toBeVisible();
    await expect(page.getByTestId("recalc-status")).toHaveText("recalculating…");
    await expect.poll(async () => runSeq(page), { timeout: ROW_TIMEOUT }).not.toBe(before);
    await expect(page.getByTestId("recalc-status")).toHaveCount(0);
    await expect(runLine(page)).toHaveText(/^Ran SQLQuery · \d+ rows$/);
    const filtered = await rows(page).count();
    expect(filtered).toBeGreaterThan(0);
    expect(filtered).toBeLessThan(66);
    // The badge also shows while a TAB's run is on its way.
    const before2 = await runSeq(page);
    await page.getByTestId("compose-tab-view-patients").click();
    await expect(page.getByTestId("recalc-status")).toBeVisible();
    await expect.poll(async () => runSeq(page), { timeout: ROW_TIMEOUT }).not.toBe(before2);
    await expect(page.getByTestId("recalc-status")).toHaveCount(0);
  });

  test("28: a failing auto-run names its cause, keeps the output tab, and recovers on the next edit (VR-28)", async ({ page }) => {
    await firstRun(page);
    await page.getByTestId("compose-tab-view-procedures").click();
    await expect(runLine(page)).toHaveText(/^Ran procedures · \d+ rows$/);
    const good = await rows(page).count();
    expect(good).toBeGreaterThan(0);
    expect(await outputTabOpen(page)).toBe("vr-tab-table");

    const broken = await currentDocument(page);
    broken.views[3].viewDefinition.select[0].column.push({ name: "nope", path: "id", type: "not-a-fhir-type" });
    expect(await nextRun(page, () => setDocument(page, broken))).toBe("failed");
    // It names its cause, and does not pull me out of what I was doing.
    await expect(runLine(page)).toHaveText("procedures could not run");
    await expect(page.getByTestId("compose-generate-error")).toContainText("not-a-fhir-type");
    await expect(diagnosticsTab(page)).toHaveText("Diagnostics (1)");
    expect(await outputTabOpen(page)).toBe("vr-tab-table");
    // The last good table stays — and says that it is the previous run's.
    await expect(rows(page)).toHaveCount(good);
    const caption = page.getByTestId("compose-stale-rows");
    await expect(caption).toBeVisible();
    await expect(caption).toHaveText(`Rows from the previous successful run: Ran procedures · ${good} rows`);
    await expect(caption).toHaveAttribute("data-from", "procedures");

    // Fixing it re-runs by itself; the caption goes.
    const fixed = await currentDocument(page);
    fixed.views[3].viewDefinition.select[0].column.pop();
    expect(await nextRun(page, () => setDocument(page, fixed))).toBe("ok");
    await expect(runLine(page)).toHaveText(`Ran procedures · ${good} rows`);
    await expect(page.getByTestId("compose-stale-rows")).toHaveCount(0);
    await expect(diagnosticsTab(page)).toHaveText("Diagnostics");
  });

  test("29: Cmd/Ctrl+Enter re-runs, even when nothing changed; a failure then opens Diagnostics (VR-29)", async ({ page }) => {
    await firstRun(page);
    const before = await runSeq(page);
    expect(await rerun(page)).toBe("ok");
    await expect(report(page)).toContainText("planner calls: 0");

    // A failing tab: the auto-run leaves me on the table; the explicit re-run opens Diagnostics.
    await page.getByTestId("compose-tab-view-patients").click();
    const broken = await currentDocument(page);
    broken.views[0].viewDefinition.select[0].column.push({ name: "nope", path: "id", type: "not-a-fhir-type" });
    expect(await nextRun(page, () => setDocument(page, broken))).toBe("failed");
    expect(await outputTabOpen(page)).toBe("vr-tab-table");
    expect(await rerun(page)).toBe("failed");
    await expect(runLine(page)).toHaveText("patients could not run");
    await tabSelected(page, /Diagnostics/);
    await expect(page.getByTestId("diagnostics-list")).toContainText(/not-a-fhir-type/);
  });

  test("30: switching tabs mid-run never mislabels a result: the line always names the node that actually ran, and ends on the tab I am on (VR-30)", async ({ page }) => {
    await firstRun(page);
    // A slow query, so the run is still in flight when I move.
    await setSql(page, "SELECT count(*) AS n FROM encounters a, encounters b, encounters c");
    await waitForRun(page);
    expect(await runSeq(page)).toBe("2");

    // In flight: the SQLQuery's run (explicit). Now I move to `patients`, then on to `encounters`.
    await pressRun(page);
    await expect(runLine(page)).toHaveAttribute("data-running", "true");
    const before = 2;
    await page.getByTestId("compose-tab-view-patients").click();
    await page.getByTestId("compose-tab-view-encounters").click();
    const seen: Array<{ seq: string; target: string; status: string }> = [];
    const deadline = Date.now() + ROW_TIMEOUT;
    // Watch the line until every requested run has landed (the SQLQuery's, then the tab's): nothing is cancelled.
    while (Date.now() < deadline) {
      const state = await runLine(page).evaluate((el) => ({ seq: el.dataset.runSeq ?? "", target: el.dataset.target ?? "", status: el.dataset.status ?? "" }));
      seen.push(state);
      if (state.seq === String(before + 2) && state.status !== "not_run" && (await runLine(page).getAttribute("data-running")) === "false") break;
      await page.waitForTimeout(20);
    }
    const landed = [...new Map(seen.filter((x) => Number(x.seq) > before).map((x) => [x.seq, x])).values()];
    // The SQLQuery's result is the SQLQuery's; the tab's result is the tab's — no other name ever appears.
    expect(landed.map((x) => [x.seq, x.target])).toEqual([
      [String(before + 1), "SQLQuery"],
      [String(before + 2), "encounters"],
    ]);
    await expect(runLine(page)).toHaveText(/^Ran encounters · \d+ rows$/);
    await tabSelected(page, "VD encounters");
    const header = (await page.getByTestId("output-table").locator("thead").innerText()).split(/\s+/);
    expect(header).toContain("encounter_id");
    // Nothing was cancelled: the SQLQuery's run did land, and its table showed the heavy query's one row before the tab's rows replaced it.
    expect(landed[0].status).toBe("ok");
  });

  test("31: tabs carry a kind badge, in text and in the accessible name; How this ran says which kind ran (VR-31)", async ({ page }) => {
    await firstRun(page);
    const doc = await currentDocument(page);
    const patients = doc.views.find((v: any) => v.label === "patients");
    await setDocument(page, {
      ...doc,
      sql: "SELECT * FROM adults ORDER BY family",
      views: [
        patients,
        { kind: "sqlView", label: "adults", resource: "https://example.org/SQLView/adults", sql: "SELECT * FROM patients WHERE birth_date < '2008-01-01'", dependsOn: ["patients"] },
      ],
    });
    await waitForRun(page);

    // By text, and by accessible name — a screen reader hears the same words.
    await expect(composeTab(page, "SQLQuery")).toHaveText("SQLQuery");
    await expect(composeTab(page, "VD", "patients")).toHaveText("VD patients");
    await expect(composeTab(page, "SQLView", "adults")).toHaveText("SQLView adults");
    await expect(page.getByTestId("compose-tab-view-patients")).not.toContainText("⚙");
    // Colour is a redundant cue: the three kinds look different, but each also says its name.
    const colors = await page.evaluate(() =>
      ["compose-tab-sql", "compose-tab-view-patients", "compose-tab-view-adults"].map((id) => {
        const el = document.querySelector(`[data-testid="${id}"] .compose-tab-kind`) as HTMLElement;
        return getComputedStyle(el).backgroundColor;
      }),
    );
    expect(new Set(colors).size).toBe(3);

    // How this ran says which kind ran.
    expect(await runOn(page, "adults")).toBe("ok");
    await reveal(page);
    await expect(page.getByTestId("compose-step-execute")).toHaveText(/^③ Execute — ok · \d+ rows · SQLView adults$/);
    expect(await runOn(page, "sql")).toBe("ok");
    await expect(page.getByTestId("compose-step-execute")).toHaveText("③ Execute — ok · 66 rows · SQLQuery");
    await page.getByTestId("compose-tab-view-patients").click();
    await expect(runLine(page)).toHaveAttribute("data-target", "patients");
    await expect(runLine(page)).toHaveAttribute("data-status", "ok");
    await expect(page.getByTestId("compose-step-execute")).toHaveText(/^③ Execute — ok · \d+ rows · ViewDefinition patients$/);
  });

  test("32: one + menu offers ViewDefinition and SQLView; I can use it with the keyboard (VR-32)", async ({ page }) => {
    await firstRun(page);
    const add = page.getByTestId("compose-add");
    await expect(add).toHaveAttribute("aria-haspopup", "menu");
    await expect(add).toHaveAttribute("aria-expanded", "false");
    await expect(addMenu(page)).toHaveCount(0);
    // The two former buttons are gone; their ids now name the menu items.
    await expect(page.getByRole("button", { name: "+ View" })).toHaveCount(0);
    await expect(page.getByRole("button", { name: "+ SQL view" })).toHaveCount(0);

    // Enter opens; focus lands on the first item; Esc closes and returns focus to the button.
    await add.focus();
    await page.keyboard.press("Enter");
    await expect(addMenu(page)).toBeVisible();
    await expect(add).toHaveAttribute("aria-expanded", "true");
    await expect(page.getByRole("menuitem", { name: "ViewDefinition…" })).toBeFocused();
    await expect(page.getByRole("menuitem", { name: /SQLView…/ })).toContainText("a named SQL view other views and the query can build on");
    await page.keyboard.press("Escape");
    await expect(addMenu(page)).toHaveCount(0);
    await expect(add).toHaveAttribute("aria-expanded", "false");
    await expect(add).toBeFocused();

    // Space opens; ↓ moves; Enter chooses — the view is added, its tab opens, and it runs.
    await page.keyboard.press("Space");
    await expect(page.getByRole("menuitem", { name: "ViewDefinition…" })).toBeFocused();
    await page.keyboard.press("ArrowDown");
    await expect(page.getByRole("menuitem", { name: /SQLView…/ })).toBeFocused();
    await page.keyboard.press("ArrowUp");
    await expect(page.getByRole("menuitem", { name: "ViewDefinition…" })).toBeFocused();
    await page.keyboard.press("ArrowDown");
    const before = await runSeq(page);
    await page.keyboard.press("Enter");
    await expect(addMenu(page)).toHaveCount(0);
    await expect(composeTab(page, "SQLView", "view1")).toHaveAttribute("aria-selected", "true");
    await expect.poll(async () => runSeq(page), { timeout: ROW_TIMEOUT }).not.toBe(before);
    await expect(runLine(page)).toHaveText("Ran view1 · 1 rows");
    await expect(rows(page)).toHaveCount(1);
  });

  test("33: what the menu adds is what it says: a ViewDefinition tab or an SQLView tab; it opens and runs (VR-33)", async ({ page }) => {
    await firstRun(page);
    await expect(composeTab(page, "VD", "view1")).toHaveCount(0);

    await nextRun(page, async () => {
      await page.getByTestId("compose-add").click();
      await page.getByRole("menuitem", { name: "ViewDefinition…" }).click();
    });
    await expect(composeTab(page, "VD", "view1")).toHaveAttribute("aria-selected", "true");
    await expect(runLine(page)).toHaveText(/^Ran view1 · \d+ rows$/);
    await expect(page.getByTestId("output-table").locator("thead")).toContainText("id");
    expect(await rows(page).count()).toBeGreaterThan(1);

    await nextRun(page, async () => {
      await page.getByTestId("compose-add").click();
      await page.getByRole("menuitem", { name: /SQLView…/ }).click();
    });
    await expect(composeTab(page, "SQLView", "view2")).toHaveAttribute("aria-selected", "true");
    await expect(runLine(page)).toHaveText("Ran view2 · 1 rows");
    await expect(page.getByTestId("output-table").locator("thead")).toContainText("one");
    // A new SQLView starts built on nothing: I choose.
    await expect(page.getByTestId("compose-depends-on")).toContainText("Built on");
    for (const box of await page.getByTestId("compose-depends-on").locator("input[type=checkbox]").all()) expect(await box.isChecked()).toBe(false);
  });

  test("33b: with the mouse, the + button opens its menu and closes it again; a click elsewhere closes it too (VR-32)", async ({ page }) => {
    await firstRun(page);
    const add = page.getByTestId("compose-add");
    const menu = page.getByTestId("compose-add-menu");
    expect(await add.getAttribute("aria-expanded")).toBe("false");
    await add.click();
    await expect(menu).toBeVisible();
    expect(await add.getAttribute("aria-expanded")).toBe("true");
    // The same button closes it.
    await add.click();
    await expect(menu).toHaveCount(0);
    expect(await add.getAttribute("aria-expanded")).toBe("false");
    // And so does a click outside.
    await add.click();
    await expect(menu).toBeVisible();
    await page.getByTestId("compose-tab-sql").click();
    await expect(menu).toHaveCount(0);
    // Nothing was added, and nothing ran.
    await expect(composeTab(page, "VD", "view1")).toHaveCount(0);
    await expect(runLine(page)).toHaveText("Ran SQLQuery · 66 rows");
  });

  test("34: an SQLView on an SQLView, used by name (VR-34)", async ({ page }) => {
    await firstRun(page);
    // adults: built on the patients ViewDefinition.
    await addFromMenu(page, "sqlview");
    await expect(composeTab(page, "SQLView", "view1")).toHaveAttribute("aria-selected", "true");
    await nextRun(page, () => page.getByTestId("compose-view-label").fill("adults"));
    const adultsIndex = (await currentDocument(page)).views.findIndex((v: any) => v.label === "adults");
    expect(await nextRun(page, () => page.getByTestId("compose-depends-on-patients").check())).toBe("ok");
    expect(await nextRun(page, () => setSqlView(page, adultsIndex, "SELECT * FROM patients WHERE birth_date < '2008-01-01'", ["patients"]))).toBe("ok");
    const adults = await rows(page).count();
    expect(adults).toBeGreaterThan(0);
    await expect(runLine(page)).toHaveText(`Ran adults · ${adults} rows`);
    expect((await currentDocument(page)).views[adultsIndex].dependsOn).toEqual(["patients"]);
    // The JSON tab shows the same array: one field, one document.
    expect(await page.evaluate((i) => JSON.parse((window as any).__vrComposeEditors[`view:${i}`].getValue()).dependsOn, adultsIndex)).toEqual(["patients"]);

    // seniors: built on adults — an SQLView on an SQLView.
    await addFromMenu(page, "sqlview");
    await expect(composeTab(page, "SQLView", "view2")).toHaveAttribute("aria-selected", "true");
    await nextRun(page, () => page.getByTestId("compose-view-label").fill("seniors"));
    const seniorsIndex = (await currentDocument(page)).views.findIndex((v: any) => v.label === "seniors");
    // The checklist names each view's kind.
    await expect(page.getByTestId("compose-depends-on-adults")).toHaveAttribute("data-kind", "sqlView");
    await expect(page.getByTestId("compose-depends-on-patients")).toHaveAttribute("data-kind", "viewDefinition");
    expect(await nextRun(page, () => page.getByTestId("compose-depends-on-adults").check())).toBe("ok");
    expect(await nextRun(page, () => setSqlView(page, seniorsIndex, "SELECT * FROM adults WHERE birth_date < '1975-01-01'", ["adults"]))).toBe("ok");
    const seniors = await rows(page).count();
    expect(seniors).toBeGreaterThan(0);
    expect(seniors).toBeLessThan(adults);
    expect((await currentDocument(page)).views[seniorsIndex].dependsOn).toEqual(["adults"]);

    // The SQLQuery uses the top one by its label, as a table.
    expect(await nextRun(page, () => page.getByTestId("compose-tab-sql").click())).toBe("ok");
    await expect(page.getByTestId("compose-hint")).toContainText('FROM "adults"');
    const before = await runSeq(page);
    await setSql(page, "SELECT count(*) AS n FROM seniors");
    await expect.poll(async () => runSeq(page), { timeout: ROW_TIMEOUT }).not.toBe(before);
    await expect(runLine(page)).toHaveAttribute("data-status", "ok");
    await expect(rows(page)).toHaveCount(1);
    expect(await page.getByTestId("output-table").locator("tbody").innerText()).toContain(String(seniors));
    // Created bottom-up: patients, then adults, then seniors.
    await page.getByRole("tab", { name: "SQL", exact: true }).click();
    const sql = (await page.getByTestId("sql-view").innerText()).replace(/\s+/g, " ");
    const p = sql.indexOf('CREATE OR REPLACE VIEW "patients" AS');
    const a = sql.indexOf('CREATE OR REPLACE VIEW "adults" AS');
    const s = sql.indexOf('CREATE OR REPLACE VIEW "seniors" AS');
    expect(p).toBeGreaterThan(-1);
    expect(a).toBeGreaterThan(p);
    expect(s).toBeGreaterThan(a);
    expect(sql.indexOf("FROM seniors")).toBeGreaterThan(s);
  });

  test("35: unticking a base the SQL still names fails loudly, naming the label — nothing stale answers (VR-35)", async ({ page }) => {
    await firstRun(page);
    await addFromMenu(page, "sqlview");
    await nextRun(page, () => page.getByTestId("compose-view-label").fill("base"));
    const baseIndex = (await currentDocument(page)).views.findIndex((v: any) => v.label === "base");
    expect(await nextRun(page, () => setSqlView(page, baseIndex, "SELECT * FROM no_such_table", []))).toBe("failed");
    // DuckDB binds a view's SQL when it creates it: `base` cannot be created, so the engine never holds it.
    expect(await stepStatus(page, "create")).toBe("failed");
    await expect(page.getByTestId("diagnostics-list")).toContainText("no_such_table");

    await addFromMenu(page, "sqlview");
    await nextRun(page, () => page.getByTestId("compose-view-label").fill("top"));
    const topIndex = (await currentDocument(page)).views.findIndex((v: any) => v.label === "top");
    expect(await nextRun(page, () => page.getByTestId("compose-depends-on-base").check())).toBe("failed");
    expect(await nextRun(page, () => setSqlView(page, topIndex, "SELECT * FROM base", ["base"]))).toBe("failed");
    await expect(runLine(page)).toHaveText("top could not run");

    // Untick the base the SQL still names: still a failure that names `base` — never the old table.
    expect(await nextRun(page, () => page.getByTestId("compose-depends-on-base").uncheck()), await howItRanText(page)).toBe("failed");
    await expect(runLine(page)).toHaveText("top could not run");
    expect(await stepStatus(page, "create")).toBe("failed");
    await expect(page.getByTestId("diagnostics-list")).toContainText("base");
    // Whatever rows remain are labelled as an earlier run's, never presented as this run's.
    await expect(page.getByTestId("compose-stale-rows")).toHaveText("Rows from the previous successful run: Ran top · 1 rows");
    expect((await currentDocument(page)).views[topIndex].dependsOn).toEqual([]);
  });

  test("36: with a view's bar open, the editor does not cover the output tab strip (REV-106)", async ({ page }) => {
    await firstRun(page);
    await page.getByTestId("compose-tab-view-patients").click();
    await expect(page.getByTestId("compose-view-bar")).toBeVisible();
    for (const name of ["Output table", "SQL", "Diagnostics"]) {
      const tab = page.locator('[aria-label="Output views"]').getByRole("tab", { name, exact: true });
      await expect(tab).toBeVisible();
      const hit = await tab.evaluate((el) => {
        const r = (el as HTMLElement).getBoundingClientRect();
        const at = document.elementFromPoint(r.left + r.width / 2, r.top + r.height / 2);
        return at === null ? "nothing" : at === el || el.contains(at) ? "the tab" : `another element (${at.className})`;
      });
      expect(hit, String(name)).toBe("the tab");
    }
    await page.getByRole("tab", { name: /Output table/ }).click();
    await tabSelected(page, /Output table/);

    // The CAUSE, not just the symptom: an editor that renders taller than its squeezed host
    // (what Monaco does) is CONTAINED by the composer — it may not reach the strip below.
    const escaped = await page.evaluate(() => {
      const editor = document.querySelector('[data-testid="compose-editor"]') as HTMLElement;
      const host = editor.querySelector(".compose-editor-host") as HTMLElement;
      const tall = document.createElement("div");
      tall.className = "probe-tall-editor";
      tall.style.cssText = "position:absolute;inset:0;height:400px;background:transparent;";
      host.appendChild(tall);
      const tab = document.querySelector("#vr-tab-sql") as HTMLElement;
      const r = tab.getBoundingClientRect();
      const at = document.elementFromPoint(r.left + r.width / 2, r.top + r.height / 2) as HTMLElement | null;
      const escapedTo = at === null ? "nothing" : tab.contains(at) ? "the tab" : `another element (${at.tagName}.${at.className})`;
      tall.remove();
      return { escapedTo };
    });
    expect(escaped.escapedTo).toBe("the tab");
  });
});
