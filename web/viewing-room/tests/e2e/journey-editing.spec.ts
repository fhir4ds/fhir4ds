/**
 * JOURNEY tests #2-4 (design §6, from the design's own words):
 *  - "editing the VD and re-running reflects the edit"
 *  - "invalid VD shows typed diagnostics, never a blank screen"
 *  - "wrong-resourceType input yields the 0-rows hint"
 */

import { test, expect } from "@playwright/test";
import { expectResultRows } from "./resultRows";

/** Set the VD editor content via the app's editor test hook (Monaco
 *  auto-closing brackets make keyboard-typed JSON non-deterministic).
 *  Waits for the hook (editor mounts after the app loads). */
async function setVdEditor(page: import("@playwright/test").Page, text: string) {
  await page.waitForFunction(() => !!(window as any).__vrVdEditor);
  await page.evaluate((t) => {
    (window as any).__vrVdEditor.setValue(t);
  }, text);
}

test("journey: editing the VD and re-running reflects the edit", async ({ page }) => {
  await page.goto("/?data=local");
  await expect(page.getByTestId("version-badge")).toBeVisible({ timeout: 120_000 });
  await expectResultRows(page.getByTestId("output-table"), 35, 60_000);

  await setVdEditor(page, JSON.stringify({
    resource: "Patient",
    select: [{ column: [{ name: "id", path: "getResourceKey()" }] }],
  }));
  await expectResultRows(page.getByTestId("output-table"), 25, 15_000);
  // The edited view has exactly one data column: id (no gender).
  await expect(page.getByTestId("output-table").locator("thead th")).toHaveCount(1);
  await expect(page.getByTestId("output-table")).toContainText("269a6a02");
});

test("journey: invalid VD shows typed diagnostics, never a blank screen", async ({ page }) => {
  await page.goto("/?data=local");
  await expect(page.getByTestId("version-badge")).toBeVisible({ timeout: 120_000 });
  // Let the default sample's first run settle before editing (its
  // load-completion callback runs with the SAMPLE text and would otherwise
  // race the edit).
  await expectResultRows(page.getByTestId("output-table"), 35, 60_000);

  // Break the VD structurally (missing select): auto-recalc surfaces typed
  // diagnostics within the debounce window.
  await setVdEditor(page, JSON.stringify({ resource: "Patient" }));
  // The canvas keeps me on my tab, the footer says the View could not run, and the cause is in the
  // results — a notice above the table (no Diagnostics tab: Amendment 5, R11).
  await expect(page.getByTestId("compose-status-line")).toHaveText(/^View view could not run/, { timeout: 15_000 });
  const notice = page.getByTestId("compose-notice");
  await expect(notice).toBeVisible();
  await expect(notice).toHaveAttribute("role", "alert");
  await expect(notice).toContainText("View view");
  await expect(notice).toContainText(/select/i);
  await expect(page.getByRole("tab", { name: /Diagnostics/ })).toHaveCount(0);
  expect(await page.locator("#vr-tab-table").getAttribute("aria-selected")).toBe("true");
  await expectResultRows(page.getByTestId("output-table"), 35);

  // Non-JSON text: the node's editor says so inline and commits nothing (still not a blank screen).
  await setVdEditor(page, "not json at all {");
  await expect(page.getByTestId("compose-json-error")).toBeVisible({ timeout: 15_000 });
  await expect(page.getByTestId("compose-json-error")).toContainText("Not valid JSON");
  await expectResultRows(page.getByTestId("output-table"), 35);
});

test("journey: wrong-resourceType input yields the 0-rows hint", async ({ page }) => {
  await page.goto("/?data=local");
  await expect(page.getByTestId("version-badge")).toBeVisible({ timeout: 120_000 });
  await expectResultRows(page.getByTestId("output-table"), 35, 60_000);

  // Replace the resources with Observations (VD targets Patient).
  // Browse is the default tab — switch to Editor to edit the resources.
  await page.getByRole("tab", { name: "Editor" }).click();
  // Monaco mounts asynchronously: the editor hook exists before there is anything to set.
  await page.waitForFunction(() => !!(window as any).__vrResourcesEditor);
  await page.evaluate(() => {
    (window as any).__vrResourcesEditor.setValue(
      JSON.stringify({ resourceType: "Observation", id: "o1", status: "final", code: { text: "BP" } }) + "\n",
    );
  });
  const hint = page.getByTestId("empty-hint");
  await expect(hint).toBeVisible({ timeout: 15_000 });
  // Owner batch 8, item A: a settled zero-row answer is ONE simple line — "No matching rows." The old
  // hedging sentence ("0 rows — no resource matches the View's resource=…") is gone, so this test's
  // promise is now stated in the owner's words: the hint exists, it is exactly that line, and it is a
  // plain line (no dashed box: the border is asserted in the cleanroom's journey-results-design test).
  await expect(hint).toHaveText("No matching rows.");
  // R8 (Amendment 5): the hint names no loaded types — "(loaded: Observation)" is gone.
  await expect(hint).not.toContainText("loaded");
});
