/**
 * JOURNEY tests for composing several views in one SQLQuery — the viewing
 * room's acceptance matrix (feature plan §8.1, VR-1 … VR-17), written from
 * the plan's promises in a user's words.
 *
 * Amendment 2 (owner feedback 2026-12-02): ONE Run button, and the tab I
 * am on is what runs — the SQLQuery's rows or a view's. The three steps and
 * the cache counters are DETAIL: they live in the Diagnostics tab ("How this
 * ran", always in the DOM, hidden by the tab). The cache is observable by
 * COUNTERS on the `compose-cache-report` line — "First run" vs "Re-run",
 * planner calls, CREATE statements — never by a clock.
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

/** Wait until a run triggered by an edit has completed: the report line changes or the table settles. */
/** Wait for the auto-run an edit triggers to complete (it targets the tab that is active). */
async function waitForRun(page: Page): Promise<void> {
  await expect(page.getByTestId("recalc-status")).toHaveCount(0, { timeout: ROW_TIMEOUT });
  await expect
    .poll(async () => runLine(page).getAttribute("data-status"), { timeout: ROW_TIMEOUT })
    .toMatch(/^(ok|failed)$/);
  await expect(page.getByTestId("compose-run")).toBeEnabled({ timeout: ROW_TIMEOUT });
}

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

/** "The tab I am on is what runs": open a tab, press Run, wait for the answer. */
async function runOn(page: Page, tab: "sql" | string): Promise<"ok" | "failed"> {
  await page.getByTestId(tab === "sql" ? "compose-tab-sql" : `compose-tab-view-${tab}`).click();
  await expect(page.getByTestId("compose-run")).toHaveText(`Run · ${tab === "sql" ? "SQLQuery" : tab}`);
  return nextRun(page, () => page.getByTestId("compose-run").click());
}

async function firstRun(page: Page): Promise<void> {
  await openComposition(page);
  await expect(rows(page)).toHaveCount(66, { timeout: ROW_TIMEOUT });
  await expect(report(page)).toContainText("First run", { timeout: ROW_TIMEOUT });
  await expect(report(page)).toContainText("CREATE statements: 5");
  // The default run is the SQLQuery's, because the SQLQuery tab is the one that opens.
  await expect(runLine(page)).toHaveText("Ran SQLQuery · 66 rows");
  await expect(page.getByTestId("compose-run")).toHaveText("Run · SQLQuery");
}

test.describe("SQLQuery composition — viewing room", () => {
  test("1: opens with a tab per part and one row per patient", async ({ page }) => {
    await openComposition(page);

    const tabs = page.getByTestId("compose-tabs");
    await expect(tabs.getByTestId("compose-tab-sql")).toHaveText("SQLQuery");
    for (const label of VIEW_LABELS) {
      await expect(tabs.getByTestId(`compose-tab-view-${label}`)).toHaveText(label);
    }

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

  test("10: I press Run for the SQLQuery and the query runs over exactly those views; all three steps read ok in Diagnostics (VR-4)", async ({ page }) => {
    await firstRun(page);

    expect(await runOn(page, "sql")).toBe("ok");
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

    await setSql(page, "SELECT * FROM no_such_view");
    await waitForRun(page);
    expect(await stepStatus(page, "execute")).toBe("failed");
    expect(await stepStatus(page, "generate")).toBe("ok");
    expect(await stepStatus(page, "create")).toBe("ok");
    await tabSelected(page, /Diagnostics/);
    await expect(page.getByTestId("diagnostics-list")).toContainText("no_such_view");
  });

  test("4: removing a view drops its table too — nothing stale answers", async ({ page }) => {
    await firstRun(page);

    // The query reads `observations`; take that view away.
    await page.getByTestId("compose-tab-view-observations").click();
    await page.getByTestId("compose-remove-view").click();
    await expect(page.getByTestId("compose-tab-view-observations")).toHaveCount(0);

    await waitForRun(page);
    await tabSelected(page, /Diagnostics/);
    await expect(page.getByTestId("diagnostics-list")).toContainText("observations");
    await expect(report(page)).toContainText("dropped: 1");
    await expect(page.getByTestId("compose-create-list")).not.toContainText("observations");
  });

  test("5: a half-edited ViewDefinition stays editable; the table keeps the last valid run", async ({ page }) => {
    await firstRun(page);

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
    await expect(page.getByRole("tab", { name: "Output table" })).toHaveJSProperty("ariaSelected", "true", { timeout: ROW_TIMEOUT });
    await expect(rows(page)).toHaveCount(66, { timeout: ROW_TIMEOUT });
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
    await expect(page.getByTestId("compose-run")).toBeDisabled();
  });

  // ---- Amendment 2: the tab I am on is what runs --------------------------
  const PATIENTS_COLUMNS = ["patient_id", "patient_ref", "family", "given", "birth_date", "gender"];

  test("20: the tab I am on is what runs — a view tab runs and the table shows THAT view's rows (VR-20)", async ({ page }) => {
    await firstRun(page);

    await page.getByTestId("compose-tab-view-patients").click();
    await expect(page.getByTestId("compose-run")).toHaveText("Run · patients");
    expect(await nextRun(page, () => page.getByTestId("compose-run").click())).toBe("ok");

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
    await expect(page.getByTestId("compose-step-execute")).toHaveText(`③ Execute — ok · ${count} rows · view patients`);
    // The query was never asked for.
    await expect(report(page)).toHaveText("Re-run · 1 reused · 0 regenerated · planner calls: 0 · CREATE statements: 0 · dropped: 0");
    await expect(page.getByTestId("compose-step-create")).toHaveText(/② Create — ok · DuckDB-WASM holds 1 views · 1 verified present · dropped: 0/);
  });

  test("21: back on the SQLQuery tab, Run gives the joined rows back, and the line names the SQLQuery (VR-21)", async ({ page }) => {
    await firstRun(page);
    await page.getByTestId("compose-tab-view-patients").click();
    expect(await nextRun(page, () => page.getByTestId("compose-run").click())).toBe("ok");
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
    await expect(page.getByTestId("compose-run")).toBeVisible();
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
    await expect(page.getByTestId("compose-run")).toHaveText("Run · adults");
    await expect(report(page)).toHaveText("First run · 0 reused · 1 regenerated · planner calls: 1 · CREATE statements: 2 · dropped: 0");
    expect((await page.getByTestId("output-table").locator("thead").innerText()).split(/\s+/)).toContain("multiple_birth");
    await expect(rows(page)).toHaveCount(before);
    await expect(runLine(page)).toHaveText(`Ran adults · ${before} rows`);
  });

  test("24: when the view I am on is broken I am told which view and why; the last good table stays and nothing empty appears (VR-24)", async ({ page }) => {
    await firstRun(page);
    await page.getByTestId("compose-tab-view-patients").click();
    expect(await nextRun(page, () => page.getByTestId("compose-run").click())).toBe("ok");

    // Break the view the tab is on: a column type FHIR does not have.
    const broken = await currentDocument(page);
    broken.views[0].viewDefinition.select[0].column.push({ name: "nope", path: "id", type: "not-a-fhir-type" });
    expect(await nextRun(page, () => setDocument(page, broken))).toBe("failed");

    await expect(runLine(page)).toHaveAttribute("data-status", "failed");
    await expect(runLine(page)).toHaveAttribute("data-target", "patients");
    await expect(runLine(page)).toHaveText("patients could not run");
    await tabSelected(page, /Diagnostics/);
    await expect(page.getByTestId("diagnostics-list")).toContainText("patients");
    await expect(page.getByTestId("diagnostics-list")).toContainText(/not-a-fhir-type/);
    expect(await stepStatus(page, "generate")).toBe("failed");
    expect(await stepStatus(page, "execute")).toBe("not_run");
    // The Diagnostics tab opened on the failure; the table is where it was, with its last good rows.
    await page.getByRole("tab", { name: "Output table" }).click();
    const count = await rows(page).count();
    expect(count).toBeGreaterThan(0);
    await expect(rows(page).first()).toBeVisible();
  });

  test("25: a document refused before anything runs names the node I am on, not the SQLQuery (VR-25)", async ({ page }) => {
    await firstRun(page);
    await page.getByTestId("compose-tab-view-patients").click();
    expect(await nextRun(page, () => page.getByTestId("compose-run").click())).toBe("ok");

    // Clear the name of the view the tab is on: the document is refused before the planner.
    expect(await nextRun(page, () => page.getByTestId("compose-view-label").fill(""))).toBe("failed");
    await expect(runLine(page)).toHaveAttribute("data-status", "failed");
    await expect(runLine(page)).toHaveText("views[0] could not run");
    await expect(runLine(page)).not.toContainText("SQLQuery");
    await expect(page.getByTestId("compose-generate-error")).toContainText("ComposeDocumentInvalid");
    await expect(page.getByTestId("diagnostics-list")).toContainText("views[0].label must be a non-empty string");
  });
});
