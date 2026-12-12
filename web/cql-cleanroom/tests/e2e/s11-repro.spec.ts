import { mkdtemp, mkdir, writeFile, rm } from "node:fs/promises";
import { spawn, type ChildProcess } from "node:child_process";
import { join } from "node:path";
import { tmpdir } from "node:os";
import { test, expect } from "@playwright/test";
import { REPO_DIR } from "../../../shared/e2eRepo";

// S11: NARROW viewport (Joel's ~900-1100px window) — vertical heights
// sized to content, and the text<->cells mode switch round-trips.

const BASE = "http://127.0.0.1:19118";
let dir: string | null = null;
let server: ChildProcess | null = null;

test.beforeAll(async () => {
  dir = await mkdtemp(join(tmpdir(), "ccr-s11-"));
  await mkdir(join(dir, "cql"), { recursive: true });
  await mkdir(join(dir, "data"), { recursive: true });
  await writeFile(
    join(dir, "cql", "CellLib.cql"),
    "library CellLib version '1.0.0'\nusing FHIR version '4.0.1'\ncontext Patient\n\n// # %% [name: IsAdult]\ndefine IsAdult: AgeInYearsAt(Today()) >= 18\n\n// # %% [name: Long]\ndefine Long:\n  1 = 1\n  and 2 = 2\n  and 3 = 3\n  and 4 = 4\n  and 5 = 5\n  and 6 = 6\n  and 7 = 7\n  and 8 = 8\n  and 9 = 9\n  and 10 = 10\n  and 11 = 11\n  and 12 = 12\n\n// # %% [name: Combined]\ndefine Combined: IsAdult and true\n",
    "utf8",
  );
  // Two patients so retrieving/boolean cells return populated rows.
  await writeFile(
    join(dir, "data", "patients.ndjson"),
    '{"resourceType":"Patient","id":"p1","gender":"male","birthDate":"1980-05-01"}\n' +
      '{"resourceType":"Patient","id":"p2","gender":"female","birthDate":"2015-03-10"}\n',
    "utf8",
  );
  server = spawn(
    "/usr/bin/python3",
    ["-m", "fhir4ds.cli", "dev", dir, "--port", "19118", "--no-open"],
    {
      cwd: REPO_DIR,
      env: { ...process.env, PYTHONPATH: REPO_DIR, PATH: process.env.PATH ?? "" },
      stdio: "ignore",
    },
  );
  for (let i = 0; i < 60; i++) {
    try {
      const r = await fetch(`${BASE}/health`);
      if (r.ok) return;
    } catch {
      /* not up yet */
    }
    await new Promise((r) => setTimeout(r, 1000));
  }
  throw new Error("dev server did not become healthy");
});

test.afterAll(async () => {
  if (server?.pid) {
    try {
      process.kill(server.pid);
      await new Promise((r) => setTimeout(r, 300));
    } catch {
      /* already gone */
    }
  }
  if (dir) await rm(dir, { recursive: true, force: true });
});

test.use({ viewport: { width: 1000, height: 800 } });

test("S11 narrow: cell editors size to CONTENT (long cell taller)", async ({ page }) => {
  await page.goto(`${BASE}/cleanroom/`, { waitUntil: "domcontentloaded", timeout: 60000 });
  await page.waitForTimeout(12000);
  await page.locator('[data-testid="nav-toggle-libraries"]').click();
  const libPanel = page.locator('[data-testid="nav-panel"], .nav-panel').first();
  const diskRow = libPanel.locator(".nav-item", { hasText: "CellLib" }).first();
  await diskRow.click({ timeout: 15000 });
  await expect(page.getByRole("tab", { name: /CellLib/i })).toBeVisible({ timeout: 15000 });
  await page.waitForTimeout(3000);
  const toggle = page.locator('[data-testid="cell-view-toggle"]');
  if ((await toggle.getAttribute("aria-checked")) !== "true") await toggle.click();
  await page.waitForTimeout(1200);
  // Content-height: the 13-line 'Long' cell must be substantially taller
  // than the 1-line 'IsAdult' cell, and taller than the old fixed 140px.
  // Cells are addressed BY NAME, not by position: the cell view also shows a
  // leading cell for the library's own text, so `cell-monaco` is not 1:1 with
  // the defines (WP-60).
  const heightOf = (name: string) =>
    page
      .locator(`[data-testid="cell-card"][data-cell="${name}"] [data-testid="cell-monaco"]`)
      .evaluate((el) => el.getBoundingClientRect().height);
  // Fixture: IsAdult (1 line), Long (13 lines), Combined (1 line).
  // S15 auto-fit: 1-line cells ~35px (ONE-line min), 13-line ~263px.
  const shorts = await Promise.all(["IsAdult", "Combined"].map(heightOf));
  const longH = await heightOf("Long");
  for (const h of shorts) expect(longH).toBeGreaterThan(h + 60);
  expect(longH).toBeGreaterThan(200);
  for (const h of shorts) expect(h).toBeLessThan(80);
});

test("S11 narrow: text <-> cells round-trip at 1000px", async ({ page }) => {
  await page.goto(`${BASE}/cleanroom/`, { waitUntil: "domcontentloaded", timeout: 60000 });
  await page.waitForTimeout(12000);
  const toggle = page.locator('[data-testid="cell-view-toggle"]');
  await expect(toggle).toBeVisible({ timeout: 15000 });
  // Ensure cells ON
  if ((await toggle.getAttribute("aria-checked")) !== "true") await toggle.click();
  await page.waitForTimeout(800);
  await expect(page.locator('[data-testid="cell-card"], [data-testid="cell-empty-hint"]').first()).toBeVisible();
  // The toggle must be VISIBLE and clickable in cell view at 1000px.
  await expect(toggle).toBeVisible();
  const box = await toggle.boundingBox();
  expect(box).not.toBeNull();
  // In-viewport reachability (not clipped off-screen).
  const vp = page.viewportSize();
  expect(box!.y).toBeGreaterThanOrEqual(0);
  expect(box!.y + box!.height).toBeLessThanOrEqual(vp!.height);
  // Toggle OFF -> plain text editor returns.
  await toggle.click();
  await page.waitForTimeout(800);
  await expect(page.locator('[data-testid="cql-editor"]')).toBeVisible();
  await expect(toggle).toHaveAttribute("aria-checked", "false");
});

test("S11 narrow-900: unstrandable when all defines deleted; round-trip re-ON", async ({ page }) => {
  await page.setViewportSize({ width: 900, height: 800 });
  await page.goto(`${BASE}/cleanroom/`, { waitUntil: "domcontentloaded", timeout: 60000 });
  await page.waitForTimeout(12000);
  const toggle = page.locator('[data-testid="cell-view-toggle"]');
  await expect(toggle).toBeVisible({ timeout: 15000 });
  if ((await toggle.getAttribute("aria-checked")) !== "true") await toggle.click();
  await page.waitForTimeout(800);
  // Scroll the cell list to the BOTTOM — the real strand scenario.
  await page.locator(".cell-list").evaluate((el) => el.scrollTo(0, el.scrollHeight));
  await page.waitForTimeout(300);
  const box = await toggle.boundingBox();
  const vp = page.viewportSize();
  expect(box).not.toBeNull();
  expect(box!.y).toBeGreaterThanOrEqual(0);
  expect(box!.y + box!.height).toBeLessThanOrEqual(vp!.height);
  // Round-trip: OFF then back ON.
  await toggle.click();
  await page.waitForTimeout(600);
  await expect(page.locator('[data-testid="cql-editor"]')).toBeVisible();
  await toggle.click();
  await page.waitForTimeout(600);
  await expect(page.locator('[data-testid="cell-card"], [data-testid="cell-empty-hint"]').first()).toBeVisible();
  // UNSTRANDABLE: in cell view the toggle stays ENABLED even with nothing
  // splittable (Muse 1 fix pin).
  await expect(toggle).toBeEnabled();
});

test("S12: cells -> text shows NON-EMPTY editor; toggle labels name the destination", async ({ page }) => {
  await page.goto(`${BASE}/cleanroom/`, { waitUntil: "domcontentloaded", timeout: 60000 });
  await page.waitForTimeout(12000);
  await page.locator('[data-testid="nav-toggle-libraries"]').click();
  const libPanel = page.locator('[data-testid="nav-panel"], .nav-panel').first();
  const diskRow = libPanel.locator(".nav-item", { hasText: "CellLib" }).first();
  await diskRow.click({ timeout: 15000 });
  await expect(page.getByRole("tab", { name: /CellLib/i })).toBeVisible({ timeout: 15000 });
  await page.waitForTimeout(3000);
  const toggle = page.locator('[data-testid="cell-view-toggle"]');
  if ((await toggle.getAttribute("aria-checked")) !== "true") await toggle.click();
  await page.waitForTimeout(800);
  // In cell view the label names the DESTINATION (Text).
  await expect(toggle).toHaveText(/Text ⇄/);
  // Switch back -> editor renders with content (S12 blank-editor fix).
  await toggle.click();
  await page.waitForTimeout(1200);
  const host = page.locator('[data-testid="cql-editor"]');
  await expect(host).toBeVisible();
  const box = await host.boundingBox();
  expect(box?.height ?? 0).toBeGreaterThan(100);
  // S13: Monaco must ACTUALLY attach (the root cause was a mount-once
  // effect bound to the first host div; the new div stayed empty).
  const attached = await host.evaluate(
    (el) => el.querySelectorAll(".monaco-editor").length,
  );
  expect(attached).toBeGreaterThan(0);
  const text = await host.textContent();
  expect((text ?? "").trim().length).toBeGreaterThan(0);
  await expect(toggle).toHaveText(/Cells ⇄/);
});

test("S12: cell run output renders a TABLE with headers", async ({ page }) => {
  await page.goto(`${BASE}/cleanroom/`, { waitUntil: "domcontentloaded", timeout: 60000 });
  await page.waitForTimeout(12000);
  await page.locator('[data-testid="nav-toggle-libraries"]').click();
  const libPanel = page.locator('[data-testid="nav-panel"], .nav-panel').first();
  const diskRow = libPanel.locator(".nav-item", { hasText: "CellLib" }).first();
  await diskRow.click({ timeout: 15000 });
  await expect(page.getByRole("tab", { name: /CellLib/i })).toBeVisible({ timeout: 15000 });
  await page.waitForTimeout(3000);
  const toggle = page.locator('[data-testid="cell-view-toggle"]');
  if ((await toggle.getAttribute("aria-checked")) !== "true") await toggle.click();
  await page.waitForTimeout(1000);
  await page.locator('[data-testid="cell-run"]').first().click();
  const table = page.locator('[data-testid="cell-table"]').first();
  await expect(table).toBeVisible({ timeout: 30000 });
  const headers = await table.locator("thead th").allTextContents();
  expect(headers.length).toBeGreaterThan(0);
  expect(headers).toContain("patient_id");
  expect(await table.locator("tbody tr").count()).toBeGreaterThan(0);
  // Scrollable container + NO raw pipe-delimited <pre> alongside the table.
  const cls = await table.evaluate((el) => el.className);
  expect(cls).toContain("cell-table-wrap");
  const out = table.locator("..");
  await expect(out.locator("pre")).toHaveCount(0);
});

test("S13: dep cells EACH show a populated table after running a dependents", async ({ page }) => {
  await page.goto(`${BASE}/cleanroom/`, { waitUntil: "domcontentloaded", timeout: 60000 });
  await page.waitForTimeout(12000);
  await page.locator('[data-testid="nav-toggle-libraries"]').click();
  const libPanel = page.locator('[data-testid="nav-panel"], .nav-panel').first();
  await libPanel.locator(".nav-item", { hasText: "CellLib" }).first().click({ timeout: 15000 });
  await expect(page.getByRole("tab", { name: /CellLib/i })).toBeVisible({ timeout: 15000 });
  await page.waitForTimeout(3000);
  const toggle = page.locator('[data-testid="cell-view-toggle"]');
  if ((await toggle.getAttribute("aria-checked")) !== "true") await toggle.click();
  await page.waitForTimeout(1000);
  // Run the LAST cell (Combined -> closure includes IsAdult).
  const n = await page.locator('[data-testid="cell-run"]').count();
  await page.locator('[data-testid="cell-run"]').nth(n - 1).click();
  await page.waitForTimeout(2000);
  // BOTH cells show a POPULATED table (S13 item 2 pin — no collapse).
  for (const cellName of ["Combined", "IsAdult"]) {
    const card = page.locator(`[data-testid="cell-card"][data-cell="${cellName}"]`);
    const table = card.locator('[data-testid="cell-table"]');
    await expect(table).toBeVisible({ timeout: 30000 });
    expect(await table.locator("tbody tr").count()).toBeGreaterThan(0);
    // S13 item 1: results render expanded — no expand button anywhere.
    await expect(card.locator(".cell-expand")).toHaveCount(0);
  }
});

/** Type the 12-define ManyLib library over the text editor's content, from TEXT view. */
async function typeManyLib(page: import("@playwright/test").Page) {
  // Auto-adoption may have opened cells on the open library: switch to TEXT first.
  const toggle = page.locator('[data-testid="cell-view-toggle"]');
  if ((await toggle.getAttribute("aria-checked")) === "true") await toggle.click();
  await page.waitForTimeout(800);
  await page.locator('[data-testid="cql-editor"]').click();
  await page.keyboard.press("Control+a");
  const defs = Array.from({ length: 12 }, (_, i) => `// # %% [name: D${i + 1}]\ndefine D${i + 1}: ${i + 1} = ${i + 1}`).join("\n\n");
  await page.keyboard.type(`library ManyLib version '1.0.0'\nusing FHIR version '4.0.1'\ncontext Patient\n\n${defs}\n`, { delay: 5 });
  await page.waitForTimeout(2500);
}

test("S14: many-define library — cards keep floor height, list scrolls, resize works", async ({ page }) => {
  await page.goto(`${BASE}/cleanroom/`, { waitUntil: "domcontentloaded", timeout: 60000 });
  await page.waitForTimeout(12000);
  // Type a >=10-define library over whatever the text editor shows.
  await typeManyLib(page);
  // Open cells.
  const toggle = page.locator('[data-testid="cell-view-toggle"]');
  if ((await toggle.getAttribute("aria-checked")) !== "true") await toggle.click();
  await page.waitForTimeout(1500);
  // S15 auto-fit: 12 one-line defines render ~35px each (one-line min).
  // Only the twelve defines (by name): the leading library-text cell is not one of them.
  const defineCards = page.locator('[data-testid="cell-card"][data-cell^="D"]');
  await expect(defineCards).toHaveCount(12);
  const heights = await defineCards
    .locator("[data-testid=cell-monaco]")
    .evaluateAll((els) => els.map((el) => el.getBoundingClientRect().height));
  expect(heights).toHaveLength(12);
  for (const h of heights) {
    expect(h).toBeGreaterThanOrEqual(30);
    expect(h).toBeLessThan(90);
  }
  // The LIST scrolls (total content exceeds the viewport).
  const scroll = await page.locator(".cell-list").evaluate(
    (el) => ({ s: el.scrollHeight, c: el.clientHeight }),
  );
  expect(scroll.s).toBeGreaterThan(scroll.c);
  // (3) Drag-resize: keyboard-resize the first handle, assert its editor grew.
  // A DEFINE's card is resized (the first one), measured against its own starting
  // height: `heights` above holds the defines only. "First" means the first CARD's:
  // the first editor on the page is the library header's, above the cards.
  const firstCard = page.locator('[data-testid="cell-card"]').first();
  const firstEditor = firstCard.locator('[data-testid="cell-monaco"]');
  const editorHeight = () => firstEditor.evaluate((el) => el.getBoundingClientRect().height);
  const baseline = await editorHeight();
  const handle = firstCard.locator('[data-testid="cell-resize"]');
  await handle.focus();
  await page.keyboard.press("ArrowDown");
  await page.keyboard.press("ArrowDown");
  await page.waitForTimeout(400);
  const grown = await editorHeight();
  expect(grown).toBeGreaterThanOrEqual(baseline + 30);
  // Reset: Enter cycles override off -> back to natural height.
  await handle.focus();
  await page.keyboard.press("Enter");
  await page.waitForTimeout(400);
  const reset = await editorHeight();
  expect(Math.abs(reset - baseline)).toBeLessThan(8);
  // Persistence: a resized height is stored PER LIBRARY (by the library's name in the text)
  // and is restored when that library is open again. A reload reopens the SERVER's workspace,
  // not the text typed into the editor (connected mode keeps content on disk, S21), so ManyLib
  // is typed again and its first define must come back at the stored height.
  await handle.focus();
  await page.keyboard.press("ArrowDown");
  await page.waitForTimeout(300);
  const persisted = await editorHeight();
  await page.reload({ waitUntil: "domcontentloaded" });
  await page.waitForTimeout(15000);
  await typeManyLib(page);
  const toggle2 = page.locator('[data-testid="cell-view-toggle"]');
  if ((await toggle2.getAttribute("aria-checked")) !== "true") await toggle2.click();
  await page.waitForTimeout(1500);
  // We are comparing ManyLib's D1 with itself.
  await expect(defineCards).toHaveCount(12);
  await expect(firstCard).toHaveAttribute("data-cell", "D1");
  const restored = await editorHeight();
  expect(Math.abs(restored - persisted)).toBeLessThan(8);
});

test("S15: one-line auto-fit, 5-row results window, single-row toolbar, Run All/Clear All", async ({ page }) => {
  await page.goto(`${BASE}/cleanroom/`, { waitUntil: "domcontentloaded", timeout: 60000 });
  await page.waitForTimeout(12000);
  // Open the fixture library (3 cells: IsAdult, Long, Combined).
  await page.locator('[data-testid="nav-toggle-libraries"]').click();
  const libPanel = page.locator('[data-testid="nav-panel"], .nav-panel').first();
  await libPanel.locator(".nav-item", { hasText: "CellLib" }).first().click({ timeout: 15000 });
  await expect(page.getByRole("tab", { name: /CellLib/i })).toBeVisible({ timeout: 15000 });
  await page.waitForTimeout(3000);
  // Toolbar: single row (nowrap) with ▶ Run All.
  const toolbar = page.locator('.cell-toolbar');
  if ((await toolbar.count()) === 0) {
    const t0 = page.locator('[data-testid="cell-view-toggle"]');
    if ((await t0.getAttribute("aria-checked")) !== "true") await t0.click();
    await page.waitForTimeout(800);
  }
  await expect(page.locator('[data-testid="cell-runall"]')).toBeVisible();
  // S16: Run All lives in the single editor HEADER row now (the separate
  // cell-toolbar row was merged away); the header wraps gracefully.
  const headerCount = await page.locator('.cell-toolbar').count();
  expect(headerCount).toBe(0);
  // Run All: every cell produces a table (closure semantics per cell).
  await page.locator('[data-testid="cell-runall"]').click();
  const outs = page.locator('[data-testid="cell-table"]');
  // Sequential Run All: wait until EVERY cell's table has rendered.
  await expect(outs).toHaveCount(3, { timeout: 60000 });
  // 5-row window: wrap scrolls only past 5 rows (2-patient fixture => 2
  // rows => no vertical scroll needed).
  const wrapScroll = await outs.first().evaluate((el) => ({
    s: el.scrollHeight, c: el.clientHeight,
  }));
  expect(wrapScroll.s).toBeLessThanOrEqual(wrapScroll.c + 2);
  // Clear All empties every output.
  await page.locator('[data-testid="cell-clearall"]').click();
  await expect(page.locator('[data-testid="cell-table"]')).toHaveCount(0);
});
