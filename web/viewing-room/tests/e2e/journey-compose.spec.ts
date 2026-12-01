/**
 * JOURNEY tests for composing several ViewDefinitions in one SQLQuery.
 *
 * Written from the feature's promises, in a user's words:
 *
 *   1. "I open the composition sample and get one row per patient, with a
 *      tab for the SQL and a tab for each ViewDefinition."
 *   2. "The SQL tab shows the WHOLE composition: what each ViewDefinition
 *      became, then the query that joins them."
 *   3. "I change the SQL and the table follows; I name a table that is not
 *      there and I am told which one."
 *   4. "When I remove a view, its table is gone too — nothing stale answers."
 *   5. "A ViewDefinition I am halfway through editing stays editable and is
 *      flagged; the table keeps showing the last version that was valid."
 *   6. "I can download the whole thing as a FHIR Bundle."
 *   7. "I can find it in the gallery under its own group."
 */

import { expect, test, type Page } from "@playwright/test";

const COMPOSE = "/?data=local&sample=compose-cms125";
const ROW_TIMEOUT = 60_000;

async function openComposition(page: Page): Promise<void> {
  await page.goto(COMPOSE);
  const overlay = page.getByTestId("boot-overlay");
  if (await overlay.isVisible().catch(() => false)) {
    await expect(overlay).toBeHidden({ timeout: 120_000 });
  }
  await expect(page.getByTestId("version-badge")).toBeVisible({ timeout: 120_000 });
  await expect(page.getByTestId("compose-editor")).toBeVisible({ timeout: 30_000 });
}

function rows(page: Page) {
  return page.getByTestId("output-table").locator("tbody tr");
}

/** Set the SQL body through the editor hook (Monaco has no <textarea>). */
async function setSql(page: Page, sql: string): Promise<void> {
  await page.evaluate((next) => {
    (window as any).__vrComposeEditors.sql.setValue(next);
  }, sql);
}

test.describe("SQLQuery composition", () => {
  test("1: opens with a tab per part and one row per patient", async ({ page }) => {
    await openComposition(page);

    const tabs = page.getByTestId("compose-tabs");
    await expect(tabs.getByTestId("compose-tab-sql")).toHaveText("SQLQuery");
    for (const label of ["patients", "encounters", "conditions", "procedures", "observations"]) {
      await expect(tabs.getByTestId(`compose-tab-view-${label}`)).toHaveText(label);
    }

    await expect(rows(page)).toHaveCount(66, { timeout: ROW_TIMEOUT });
    const header = await page.getByTestId("output-table").locator("thead").innerText();
    for (const column of ["patient", "birth_date", "visits", "conditions", "last_mammogram", "mastectomy"]) {
      expect(header).toContain(column);
    }
    // Evidence is really joined across views: some patients have a mammogram,
    // some a mastectomy, and a visit count above one comes from encounters.
    const body = await page.getByTestId("output-table").innerText();
    expect(body).toMatch(/true/);
    await expect(page.getByTestId("diagnostics-list")).toHaveCount(0);
  });

  test("2: the SQL tab shows each view's CREATE VIEW and then the query", async ({ page }) => {
    await openComposition(page);
    await expect(rows(page)).toHaveCount(66, { timeout: ROW_TIMEOUT });

    await page.getByRole("tab", { name: "SQL" }).click();
    const sql = (await page.getByTestId("sql-view").innerText()).replace(/\s+/g, " ");
    const patients = sql.indexOf('CREATE OR REPLACE VIEW "patients" AS');
    const observations = sql.indexOf('CREATE OR REPLACE VIEW "observations" AS');
    const query = sql.indexOf("right(p.patient_id, 6)");
    expect(patients).toBeGreaterThan(-1);
    expect(observations).toBeGreaterThan(patients);
    expect(query).toBeGreaterThan(observations);
    // The views are the ViewDefinitions' doing: each reads the staged FHIR.
    expect(sql).toContain("'Patient'");
    expect(sql).toContain("'Observation'");
    expect(sql).toContain("FROM patients p");
  });

  test("3: the SQL drives the table, and an unknown table is named", async ({ page }) => {
    await openComposition(page);
    await expect(rows(page)).toHaveCount(66, { timeout: ROW_TIMEOUT });

    const original = (await page.evaluate(() => (window as any).__vrComposeEditors.sql.getValue())) as string;
    await setSql(page, original.replace("FROM patients p", "FROM patients p\nWHERE p.birth_date < '1960-01-01'"));
    await expect(rows(page)).not.toHaveCount(66, { timeout: ROW_TIMEOUT });
    const filtered = await rows(page).count();
    expect(filtered).toBeGreaterThan(0);
    expect(filtered).toBeLessThan(66);

    await setSql(page, "SELECT * FROM no_such_view");
    await expect(page.getByRole("tab", { name: /Diagnostics/ })).toBeSelected();
    await expect(page.getByTestId("diagnostics-list")).toContainText("no_such_view", { timeout: ROW_TIMEOUT });
  });

  test("4: removing a view removes its table — nothing stale answers", async ({ page }) => {
    await openComposition(page);
    await expect(rows(page)).toHaveCount(66, { timeout: ROW_TIMEOUT });

    // The query reads `observations`; take that view away.
    await page.getByTestId("compose-tab-view-observations").click();
    await page.getByTestId("compose-remove-view").click();
    await expect(page.getByTestId("compose-tab-view-observations")).toHaveCount(0);

    // Without the view the query cannot run — it must SAY so, not repeat the
    // previous 66 rows from a leftover table.
    await expect(page.getByRole("tab", { name: /Diagnostics/ })).toBeSelected({ timeout: ROW_TIMEOUT });
    await expect(page.getByTestId("diagnostics-list")).toContainText("observations");
  });

  test("5: a half-edited ViewDefinition stays editable; the table keeps the last valid run", async ({ page }) => {
    await openComposition(page);
    await expect(rows(page)).toHaveCount(66, { timeout: ROW_TIMEOUT });

    await page.getByTestId("compose-tab-view-patients").click();
    await page.evaluate(() => (window as any).__vrComposeEditors["view:0"].setValue('{"resource": "Patient", '));
    await expect(page.getByTestId("compose-json-error")).toBeVisible();
    await expect(page.getByTestId("compose-json-error")).toContainText("Not valid JSON yet");
    // Still editable, and the last good result is still on screen.
    await expect(rows(page)).toHaveCount(66);
    await expect(page.getByTestId("compose-tab-view-patients")).toBeVisible();

    // Fix it (back to the ViewDefinition as shipped) and the flag clears;
    // the composition runs again and is unchanged.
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
    await expect(page.getByRole("tab", { name: "Output table" })).toBeSelected({ timeout: ROW_TIMEOUT });
    await expect(rows(page)).toHaveCount(66, { timeout: ROW_TIMEOUT });
  });

  test("6: downloads as a FHIR Bundle holding the Library and every ViewDefinition", async ({ page }) => {
    await openComposition(page);
    await expect(rows(page)).toHaveCount(66, { timeout: ROW_TIMEOUT });

    const download = page.waitForEvent("download");
    await page.getByTestId("compose-download").click();
    const file = await download;
    expect(file.suggestedFilename()).toBe("breast-cancer-screening-evidence.bundle.json");

    const bundle = JSON.parse(await (await file.path()).then((p) => import("node:fs").then((fs) => fs.readFileSync(p as string, "utf8"))));
    expect(bundle.resourceType).toBe("Bundle");
    expect(bundle.type).toBe("collection");
    expect(bundle.entry).toHaveLength(6);
    const library = bundle.entry[0];
    expect(library.resourceType).toBe("Library");
    expect(library.meta.profile).toEqual(["https://sql-on-fhir.org/ig/StructureDefinition/SQLQuery"]);
    expect(library.relatedArtifact.map((r: { label: string }) => r.label)).toEqual([
      "patients",
      "encounters",
      "conditions",
      "procedures",
      "observations",
    ]);
    const sql = Buffer.from(library.content[0].data, "base64").toString("utf8");
    expect(sql).toContain("FROM patients p");
    expect(bundle.entry.slice(1).map((e: { resource: string }) => e.resource)).toEqual([
      "Patient",
      "Encounter",
      "Condition",
      "Procedure",
      "Observation",
    ]);
  });

  test("7: is listed in the gallery under its own group", async ({ page }) => {
    await page.goto("/?data=local");
    const picker = page.locator("select").first();
    const group = picker.locator("optgroup[label='SQLQuery composition']");
    await expect(group).toHaveCount(1);
    await expect(group.locator("option")).toHaveCount(1);
    await expect(group.locator("option")).toHaveText(/Screening evidence, five views/);

    await page.goto("/?data=local&suite=compose");
    await expect(page.getByTestId("version-badge")).toBeVisible({ timeout: 120_000 });
    await expect(page.getByTestId("compose-editor")).toBeVisible({ timeout: 30_000 });
    await expect(rows(page)).toHaveCount(66, { timeout: ROW_TIMEOUT });
  });
});
