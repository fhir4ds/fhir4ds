/**
 * JOURNEY tests for S5 (Joel checkpoint feedback, from his own words):
 *  - Browse: "switch to Browse, see resources grouped by type; select a
 *    resource -> its JSON; VD.resource mismatch -> highlightTypes shows"
 *  - Auto-recalc: "just recalc after a change instead of hitting a button"
 *    (rapid multi-edits -> final state only)
 *  - Reference alignment: "default sample renders the reference's patient
 *    set (pin a name/id from the reference data)"
 */

import { test, expect } from "@playwright/test";
import { expectResultRows, expectResultToContain } from "./resultRows";

test("journey: default sample is the reference playground's patient set", async ({ page }) => {
  await page.goto("/?data=local");
  await expect(page.getByTestId("version-badge")).toBeVisible({ timeout: 120_000 });

  // The reference bundles 25 Synthea patients; the default VD (reference's
  // own) yields one row per name (35). Pin the Bechtelar572 maiden name.
  const table = page.getByTestId("output-table");
  await expectResultRows(table, 35, 60_000);
  // Both names are in the RESULT (35 rows over four pages): read every page, not one.
  await expectResultToContain(table, "Bechtelar572", 60_000);
  await expectResultToContain(table, "Cole117", 60_000);
  // Reference VD columns: id / birthDate / last_name / first_name.
  const headers = await table.locator("thead th").allTextContents();
  expect(headers).toEqual(["id", "birthDate", "last_name", "first_name"]);
});

test("journey: editing the VD recalcs automatically — no button press", async ({ page }) => {
  await page.goto("/?data=local");
  await expect(page.getByTestId("version-badge")).toBeVisible({ timeout: 120_000 });
  const table = page.getByTestId("output-table");
  await expectResultRows(table, 35, 60_000);

  // Change the VD to a single-column view; WITHOUT clicking Run, the output
  // updates after the debounce.
  await page.evaluate(() => {
    (window as any).__vrVdEditor.setValue(
      JSON.stringify(
        { resource: "Patient", select: [{ column: [{ name: "id", path: "id" }] }] },
        null,
        2,
      ),
    );
  });
  await expect(table.locator("thead th")).toHaveText(["id"], { timeout: 15_000 });
  await expectResultRows(table, 25, 15_000);

  // Rapid multi-edits collapse to the final state only: type a sequence of
  // changes quickly, then assert ONLY the last one's result.
  for (const col of ["gender", "birthDate", "id"]) {
    await page.evaluate((c) => {
      (window as any).__vrVdEditor.setValue(
        JSON.stringify({ resource: "Patient", select: [{ column: [{ name: c, path: c }] }] }, null, 2),
      );
    }, col);
  }
  await expect(table.locator("thead th")).toHaveText(["id"], { timeout: 15_000 });
  await expectResultRows(table, 25, 15_000);
});

test("journey: Browse tab groups resources by type and highlights the VD target", async ({ page }) => {
  await page.goto("/?data=local");
  await expect(page.getByTestId("version-badge")).toBeVisible({ timeout: 120_000 });
  await expectResultRows(page.getByTestId("output-table"), 35, 60_000);

  // Switch to Browse: resources grouped by type.
  await page.getByRole("tab", { name: "Browse" }).click();
  const viewer = page.getByTestId("resource-viewer");
  await expect(viewer).toBeVisible();
  const group = page.getByTestId("resource-group-Patient");
  await expect(group).toBeVisible();
  await expect(group.locator(".resource-viewer-count")).toHaveText("25");

  // R31: the Resources index says what is loaded, by type and count, ABOVE the tree.
  const index = page.getByTestId("resource-index");
  await expect(index).toBeVisible();
  const patientRow = page.getByTestId("resource-index-Patient");
  await expect(patientRow).toHaveText("Patient25");
  await expect(patientRow).toHaveAttribute("aria-label", "Patient, 25 resources");
  // The index lists every type the tree groups, with the same counts.
  expect(await index.locator(".resource-index-row").count()).toBe(await page.locator(".resource-viewer-group").count());
  // Resource-type groups start collapsed, and PICKING a type in the index is what opens its
  // group (R31) — the tree's own summary would close it again, so the item below is opened directly.
  await expect(group).not.toHaveAttribute("open", "");
  await patientRow.click();
  await expect(page.getByTestId("resource-group-Patient")).toHaveAttribute("open", "");
  // The summary sentence the owner had removed stays removed (R8/R31: counts live here, not over the results).
  await expect(page.locator(".resource-viewer-summary")).toHaveCount(0);

  // VD targets Patient -> the Patient group carries the highlight.
  await expect(group).toHaveClass(/resource-highlight/);

  // The group is open (the index opened it); open the item itself
  // (JSON trees mount lazily so large datasets stay cheap to render).
  const item = group.locator(".resource-viewer-item").first();
  await item.locator("summary").click();
  await expect(item).toContainText("resourceType");
  await expect(item.locator(".json-tree-key").filter({ hasText: "birthDate" })).toBeVisible();

  // Highlight follows the VD: switch the VD to Observation with wrong-type
  // resources loaded -> after recalc the Patient group loses the highlight.
  await page.getByRole("tab", { name: "Editor" }).click();
  await page.evaluate(() => {
    (window as any).__vrVdEditor.setValue(
      JSON.stringify({ resource: "Observation", select: [{ column: [{ name: "id", path: "id" }] }] }, null, 2),
    );
  });
  await page.getByRole("tab", { name: "Browse" }).click();
  await expect(page.getByTestId("resource-group-Patient")).not.toHaveClass(/resource-highlight/, {
    timeout: 15_000,
  });
});
