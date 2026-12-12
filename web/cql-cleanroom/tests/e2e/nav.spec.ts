import { expect, test } from "@playwright/test";
import { bootDemoReady } from "./bootText";

/**
 * REORG phase 6d: maps-style nav — L1 icon rail (nav-toggle-{id}) +
 * L2 single slide-out panel (one section at a time), filters,
 * context-menu actions, legacy alias preservation.
 */

async function bootReady(page: import("@playwright/test").Page) {
  // S25: / boots the cms125 showcase (10 libs + 32 valuesets) — the
  // "fresh workspace" contract needs the scratch demo.
  await bootDemoReady(page);
  await page.waitForFunction(() => Boolean((window as any).__cleanroom));
}

test.describe("nav rail + panel", () => {
  test("six rail icons; Libraries opens by default (primary library)", async ({
    page,
  }) => {
    await bootReady(page);
    // S29: Measure + Parameters merged into Config; order is
    // Libraries · Value Sets · Config · Test Cases · Expected · Views.
    for (const id of [
      "libraries",
      "valuesets",
      "config",
      "tests",
      "expected",
      "views",
    ]) {
      await expect(page.locator(`[data-testid=nav-toggle-${id}]`)).toBeVisible();
    }
    // S29: the PRIMARY LIBRARY is the default-open section.
    await expect(page.locator("[data-testid=nav-sec-libraries]")).toBeVisible();
    await expect(page.locator("[data-testid=nav-toggle-libraries]")).toHaveClass(/active/);
    // The dataset tree mounts only when Test Cases opens.
    await expect(page.locator("[data-testid=dataset-tree]")).toHaveCount(0);
    // Sections merged away no longer exist as toggles.
    await expect(page.locator("[data-testid=nav-toggle-measures]")).toHaveCount(0);
    await expect(page.locator("[data-testid=nav-toggle-parameters]")).toHaveCount(0);
  });

  test("panel switches sections; collapse; filters", async ({ page }) => {
    await bootReady(page);
    // Collapse the rail (close the panel) — Libraries was open by default.
    await page.click("[data-testid=rail-collapse]");
    await expect(page.locator("[data-testid=nav-sec-libraries]")).toHaveCount(0);
    // The Test Cases icon pops the panel open on the dataset tree.
    await page.click("[data-testid=nav-toggle-tests]");
    await expect(page.locator("[data-testid=dataset-tree]")).toBeVisible();

    // Config (Measure + Parameters): opens; the filter accepts typing.
    await page.click("[data-testid=nav-toggle-config]");
    await expect(
      page.locator("[data-testid=nav-filter-config]"),
    ).toBeVisible();
    await page.fill("[data-testid=nav-filter-config]", "zzz-no-match");

    // Valuesets: the fresh workspace shows the empty state; ONE panel at
    // a time — opening it closed Parameters.
    await page.click("[data-testid=nav-toggle-valuesets]");
    // A standalone boot now auto-loads the featured example (32 value sets), so
    // this is no longer the empty state it was when the test was written: the
    // section is open when its filter is there (the next lines type into it).
    await expect(page.locator("[data-testid=nav-filter-valuesets]")).toBeVisible();
    // The panel is ONE element refilled per section (the per-section `nav-sec-*`
    // wrapper went away with the navigation redesign), so "Parameters closed"
    // is its filter having left.
    await expect(page.locator("[data-testid=nav-filter-config]")).toHaveCount(0);
    await page.fill("[data-testid=nav-filter-valuesets]", "zzz-none");
    await expect(page.locator("[data-testid=nav-filter-valuesets]")).toHaveValue(
      "zzz-none",
    );
    await page.fill("[data-testid=nav-filter-valuesets]", "");

    // Libraries filter narrows by name.
    await page.click("[data-testid=nav-toggle-libraries]");
    await page.fill("[data-testid=nav-filter-libraries]", "clean");
    await expect(page.locator("[data-testid=library-tab-0]")).toBeVisible();
    await page.fill("[data-testid=nav-filter-libraries]", "zzz-none");
    await expect(page.locator("[data-testid=library-tab-0]")).toBeHidden();
    await page.fill("[data-testid=nav-filter-libraries]", "");

    // The panel header caret closes the panel.
    await page.click("[data-testid=nav-close-libraries]");
    await expect(page.locator("[data-testid=nav-sec-libraries]")).toHaveCount(0);
  });

  test("measure rename via context menu updates the label", async ({
    page,
  }) => {
    await bootReady(page);
    await page.click("[data-testid=nav-toggle-config]");
    const row = page.locator("[data-testid^=nav-item-measure-]").first();
    await row.click({ button: "right" });
    await expect(page.locator("[data-testid=nav-context-menu]")).toBeVisible();
    await page.click("[data-testid=nav-context-menu] >> text=Rename");
    const input = page
      .locator("[data-testid^=nav-item-measure-]")
      .first()
      .locator("input");
    await input.fill("RenamedMeasure");
    await input.press("Enter");
    await expect(row).toContainText("RenamedMeasure");
    // The rename must survive a reload (persisted store). Wait out the
    // 800ms debounced autosave first (same doctrine as workspace.spec).
    await page.waitForTimeout(1500);
    await page.reload();
    await page.waitForSelector(".version-badge", { timeout: 150_000 });
    await page.click("[data-testid=nav-toggle-config]");
    await expect(page.locator("[data-testid^=nav-item-measure-]").first()).toContainText(
      "RenamedMeasure",
    );
  });

  test("fresh boot lists the default view + the measure's expected item", async ({
    page,
  }) => {
    await bootReady(page);
    // REORG 6d / R29: every measure seeds one derived View, so the drawer's Views
    // list is clickable out of the box — its rows are the workspace's Views and Queries.
    await page.click("[data-testid=nav-toggle-views]");
    const viewItem = page.locator('[data-testid^="sqlquery-tab-view-"]').first();
    await expect(viewItem).toBeVisible();
    await expect(viewItem).toContainText("reports");

    // Expected Results: one item per measure — listed even with zero
    // authored expectations (empty-but-present), showing the patient
    // count.
    await page.click("[data-testid=nav-toggle-expected]");
    const expectedItem = page
      .locator("[data-testid^=nav-item-expected-]")
      .first();
    await expect(expectedItem).toBeVisible();
    await expect(expectedItem).toContainText(/patients/);

    // Clicking it opens the expectations editor (the expected grid).
    await expectedItem.click();
    await expect(page.locator("[data-testid=expected-grid]")).toBeVisible();
  });

  test("L2 panel and L3 detail slide-outs resize by drag and persist", async ({
    page,
  }) => {
    await bootReady(page);
    await page.click("[data-testid=nav-toggle-valuesets]");
    const panel = page.locator(".nav-panel-wrap > .nav-panel");
    const w0 = (await panel.boundingBox())?.width ?? 0;
    if (Math.round(w0) !== 198) throw new Error(`initial panel width: ${w0}`);

    // Drag the L2 handle +120px (clamps at 480).
    const handle = page.locator("[data-testid=nav-resize-panel]");
    const hb = (await handle.boundingBox())!;
    await page.mouse.move(hb.x + hb.width / 2, hb.y + 200);
    await page.mouse.down();
    await page.mouse.move(hb.x + hb.width / 2 + 120, hb.y + 200, { steps: 5 });
    await page.mouse.up();
    const w1 = (await panel.boundingBox())?.width ?? 0;
    if (Math.abs(w1 - (w0 + 120)) > 2) throw new Error(`post-drag width: ${w1}`);

    // Width persists across reload (localStorage).
    await page.reload();
    await page.waitForSelector(".version-badge", { timeout: 150_000 });
    await page.click("[data-testid=nav-toggle-valuesets]");
    const w2 = (await page.locator(".nav-panel-wrap > .nav-panel").boundingBox())
      ?.width ?? 0;
    if (Math.abs(w2 - w1) > 2) throw new Error(`persisted width: ${w2}`);

    // L3 detail: open a patient drill-in and drag its handle wider.
    await page.click("[data-testid=nav-toggle-tests]");
    await page.locator("[data-testid^=dataset-group-]").first().click();
    await page.waitForSelector("[data-testid=nav-detail]", { timeout: 15_000 });
    const detail = page.locator("[data-testid=nav-detail]");
    const d0 = (await detail.boundingBox())?.width ?? 0;
    const dh = (await page.locator("[data-testid=nav-resize-detail]").boundingBox())!;
    await page.mouse.move(dh.x + dh.width / 2, dh.y + 200);
    await page.mouse.down();
    await page.mouse.move(dh.x + dh.width / 2 + 80, dh.y + 200, { steps: 5 });
    await page.mouse.up();
    const d1 = (await detail.boundingBox())?.width ?? 0;
    if (Math.abs(d1 - (d0 + 80)) > 2) throw new Error(`post-drag detail: ${d1}`);
  });
});
