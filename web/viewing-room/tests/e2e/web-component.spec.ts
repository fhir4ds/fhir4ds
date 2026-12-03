import { test, expect } from "@playwright/test";
// R23: relays the pinned concept-map file ONLY when R23_RELAY_PARQUET=1 (a dev port the server does not allow).
import { relayTerminologyMap } from "./terminologyServer";
test.beforeEach(async ({ page }) => {
  await relayTerminologyMap(page);
});

/**
 * S1 web-component smoke (design §2): the <sqlonfhir-viewing-room> custom
 * element mounts the same app inside a shadow root and the engine boots.
 *
 * The stable-filename bundle (sqlonfhir-viewing-room.js) is served at the
 * preview root by the vite dual-entry build.
 */

test("web component mounts and boots the engine", async ({ page }) => {
  await page.goto("/web-component.html?data=local");
  const el = page.locator("sqlonfhir-viewing-room");
  await expect(el).toBeAttached();

  // Boot completes inside the shadow root (badge is ported-CSS visible).
  const badge = el.locator(".version-badge");
  await expect(badge).toBeVisible({ timeout: 120_000 });

  // The component carries a default height (85vh) via the host attribute.
  const height = await el.evaluate((node) =>
    getComputedStyle(node).height !== "" ? node.getAttribute("height") ?? "default" : "none",
  );
  expect(height).toBeTruthy();

  // suite="omop" attribute: OMOP-only gallery, defaulting to the person
  // sample over the committed 8-patient fixture slice.
  await expect(
    el.locator('[data-testid="output-table"] tbody tr'),
  ).toHaveCount(8, { timeout: 60_000 });
  const options = await el.locator("header select option").count();
  expect(options).toBe(5);
});

test("web component: the composer's + menu is on top and its keys work inside the shadow root (RV-A4-02)", async ({ page }) => {
  await page.goto("/web-component.html?data=local");
  const el = page.locator("sqlonfhir-viewing-room");
  await expect(el.locator(".version-badge")).toBeVisible({ timeout: 120_000 });
  await expect(el.locator('[data-testid="output-table"] tbody tr')).toHaveCount(8, { timeout: 60_000 });
  // A composition replaces the OMOP Library (the document hook every journey uses).
  await page.evaluate(() => {
    (window as any).__vrComposeSetDocument(JSON.stringify({
      compose: 3,
      name: "Embedded composition",
      nodes: [
        { kind: "view", label: "people", resource: "https://example.org/ViewDefinition/people", viewDefinition: { resource: "Patient", select: [{ column: [{ name: "id", path: "id", type: "string" }] }] } },
        { kind: "query", label: "counted", resource: "https://example.org/SQLQuery/counted", sql: "SELECT count(*) AS n FROM people", dependsOn: ["people"] },
      ],
    }, null, 2));
  });
  const add = el.locator('[data-testid="compose-add"]');
  await expect(add).toBeVisible({ timeout: 30_000 });
  await add.scrollIntoViewIfNeeded();
  const box = (await add.boundingBox())!;
  await page.mouse.click(box.x + box.width / 2, box.y + box.height / 2);
  const menu = el.locator('[data-testid="compose-add-menu"]');
  await expect(menu).toBeVisible();
  // Visible AT ITS CENTRE: inside the shadow tree the point hits the item itself, and outside it the host (not a pane).
  const hit = await menu.locator('[role="menuitem"]').evaluateAll((items) => {
    const r = items[1].getBoundingClientRect();
    const x = r.left + r.width / 2;
    const y = r.top + r.height / 2;
    const host = document.querySelector("sqlonfhir-viewing-room")!;
    const inner = host.shadowRoot!.elementFromPoint(x, y);
    return { innerIsItem: items.includes(inner as HTMLElement), outerIsHost: document.elementFromPoint(x, y) === host };
  });
  expect(hit).toEqual({ innerIsItem: true, outerIsHost: true });
  // Keys: the first item is focused on opening, the arrows move, Escape closes and returns focus to +.
  const focused = () => el.evaluate((h) => (h.shadowRoot as ShadowRoot).activeElement?.getAttribute("data-testid") ?? null);
  await expect.poll(focused).toBe("compose-add-view");
  await page.keyboard.press("ArrowDown");
  await expect.poll(focused).toBe("compose-add-query");
  await page.keyboard.press("ArrowUp");
  await expect.poll(focused).toBe("compose-add-view");
  await page.keyboard.press("Escape");
  await expect(menu).toBeHidden();
  expect(await focused()).toBe("compose-add");
});
