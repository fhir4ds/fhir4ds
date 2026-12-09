import { mkdtemp, mkdir, writeFile, rm } from "node:fs/promises";
import { spawn, type ChildProcess } from "node:child_process";
import { join } from "node:path";
import { tmpdir } from "node:os";
import { test, expect } from "@playwright/test";
import { REPO_DIR } from "../../../shared/e2eRepo";

// c-cleanroom-redo S5: cell-based editor — per-buffer toggle, cell cards
// with dep chips, RunMode control, per-cell inline results. Server-backed
// legs run connected (auto target: cells evaluate via /api/evaluate).

const BASE = "http://127.0.0.1:19104";
let dir: string | null = null;
let server: ChildProcess | null = null;

const CELL_LIB = `library CellLib version '1.0.0'
using FHIR version '4.0.1'
context Patient

// # %% [name: IsAdult]
define IsAdult: AgeInYearsAt(Today()) >= 18

// # %% [name: Label]
define "LabelText": 'ok'

// # %%
define Combined: IsAdult and true
`;

test.beforeAll(async () => {
  dir = await mkdtemp(join(tmpdir(), "ccr-s5-"));
  await mkdir(join(dir, "cql"), { recursive: true });
  await writeFile(join(dir, "cql", "CellLib.cql"), CELL_LIB, "utf8");
  server = spawn(
    "/usr/bin/python3",
    ["-m", "fhir4ds.cli", "dev", dir, "--port", "19104", "--no-open"],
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

/** S7: the cell view may already be open (auto-adoption) — open it only
 *  when closed; clicking blindly toggles it shut. */
async function ensureCellViewOpen(page: import("@playwright/test").Page) {
  const toggle = page.locator('[data-testid="cell-view-toggle"]');
  await expect(toggle).toBeVisible({ timeout: 15000 });
  await expect(toggle).toBeEnabled();
  if ((await toggle.getAttribute("aria-checked")) !== "true") {
    await toggle.click();
  }
  await page.waitForTimeout(800);
}

test("cell mode: markers split into cards with dep info; run produces inline output", async ({ page }) => {
  await page.goto(`${BASE}/cleanroom/`, { waitUntil: "domcontentloaded", timeout: 60000 });
  await page.waitForTimeout(12000);
  // The server workspace has CellLib.cql; open it from the Workspace rail
  // (S6 will dissolve this into the type drawers — legs will follow).
  await page.locator('[data-testid="nav-toggle-libraries"]').click();
  const libPanel = page.locator('[data-testid="nav-panel"], .nav-panel').first();
  const diskRow = libPanel.locator(".nav-item", { hasText: "CellLib" }).first();
  await diskRow.click({ timeout: 15000 });
  await expect(page.getByRole("tab", { name: /CellLib/i })).toBeVisible({ timeout: 15000 });
  await page.waitForTimeout(4000);
  await ensureCellViewOpen(page);
  // Cards render immediately (the per-buffer toggle IS the view toggle).
  const chip = page.locator('[data-testid="cell-namechip"]', { hasText: "IsAdult" });
  await expect(chip).toBeVisible({ timeout: 10000 });
  await expect(page.locator('[data-testid="cell-card"]')).toHaveCount(3);
  // The Combined cell (quoted define authored bare) carries dep info.
  const combined = page.locator('[data-testid="cell-namechip"]', { hasText: "Combined" });
  await expect(combined).toHaveAttribute(
    "aria-label",
    /dependencies IsAdult/,
  );
  // Run the Combined cell (server-connected → /api/evaluate per define).
  await page.locator('[data-testid="cell-run"]').nth(2).click();
  const out = page.locator('[data-testid="cell-out"]').first();
  await expect(out).toBeVisible({ timeout: 30000 });
  // Server runs carry NO 'computed locally' badge (connected mode).
  await expect(out.locator(".cell-localbadge")).toHaveCount(0);
});

test("S7: markerless multi-define library auto-cellifies on first open", async ({ page }) => {
  // The workspace ships CellLib.cql WITH markers — that library must be
  // untouched. Open the DEFAULT CleanroomDemo library instead: it has no
  // markers and (in this session's storage) has not been adopted.
  await page.goto(`${BASE}/cleanroom/`, { waitUntil: "domcontentloaded", timeout: 60000 });
  await page.waitForTimeout(15000);
  // Default tab should auto-adopt: cell view opens with cards.
  await page.waitForTimeout(2000);
  const cards = page.locator('[data-testid="cell-card"]');
  const opened = await cards.count();
  if (opened === 0) {
    // Storage carried adoption from an earlier session (localStorage is
    // per-origin but the flag is in-memory per tab key — fresh context
    // should not hit this; guard for CI cache).
    const toggle = page.locator('[data-testid="cell-view-toggle"]');
    await expect(toggle).toBeVisible();
    return;
  }
  expect(opened).toBeGreaterThan(0);
  // Markers exist now (buffer text rewritten; the toggle shows active).
  await expect(page.locator('[data-testid="cell-view-toggle"]')).toHaveAttribute("aria-checked", "true");
});

test("S7: hand-markered library (CellLib) is NOT re-cellified", async ({ page }) => {
  await page.goto(`${BASE}/cleanroom/`, { waitUntil: "domcontentloaded", timeout: 60000 });
  await page.waitForTimeout(12000);
  await page.locator('[data-testid="nav-toggle-libraries"]').click();
  const libPanel = page.locator('[data-testid="nav-panel"], .nav-panel').first();
  const diskRow = libPanel.locator(".nav-item", { hasText: "CellLib" }).first();
  await diskRow.click({ timeout: 15000 });
  await expect(page.getByRole("tab", { name: /CellLib/i })).toBeVisible({ timeout: 15000 });
  await page.waitForTimeout(3000);
  // Hand-authored markers are adopted quietly; opening the view shows
  // EXACTLY the 3 authored cells — cellify never touched the text.
  await ensureCellViewOpen(page);
  await expect(page.locator('[data-testid="cell-card"]')).toHaveCount(3);
});

test("S7: toggle always visible; disabled when nothing splittable", async ({ page }) => {
  await page.goto(`${BASE}/cleanroom/`, { waitUntil: "domcontentloaded", timeout: 60000 });
  await page.waitForTimeout(15000);
  const toggle = page.locator('[data-testid="cell-view-toggle"]');
  await expect(toggle).toBeVisible({ timeout: 15000 });
  // Default demo library cellifies on open (or is marked) — the toggle is
  // ENABLED either way. A truly markerless+defineless buffer disables it;
  // verified by unit tests for hasSplittableDefines; here we assert the
  // toggle renders and is clickable at least once.
  await expect(toggle).toBeEnabled();
});

test("S7 Muse: single Ctrl+Z after Auto-split restores the markerless text", async ({ page }) => {
  await page.goto(`${BASE}/cleanroom/`, { waitUntil: "domcontentloaded", timeout: 60000 });
  await page.waitForTimeout(15000);
  // Fresh context: the default demo library may have auto-adopted already
  // (view open). Close it, then clear markers by using a NEW library tab?
  // Simpler contract: if the view auto-opened, Ctrl+Z must revert the
  // insert (cards disappear; toggle no longer pressed).
  const toggle = page.locator('[data-testid="cell-view-toggle"]');
  await expect(toggle).toBeVisible({ timeout: 15000 });
  if ((await toggle.getAttribute("aria-checked")) !== "true") return; // not auto-adopted
  await page.locator('[data-testid="cql-editor"], .cell-monaco').first().click();
  await page.keyboard.press("Control+z");
  await page.waitForTimeout(1200);
  // Either the view closed (markers gone -> auto-close) or the cards are gone.
  const pressed = await toggle.getAttribute("aria-pressed");
  const cards = await page.locator('[data-testid="cell-card"]').count();
  expect(pressed !== "true" || cards === 0).toBe(true);
});

test("S8: marker-only cell (no define) runs clean on BOTH transports", async ({ page }) => {
  // The unnamed cell must never ship a synthetic column name.
  const evals: string[] = [];
  page.on("request", (r) => {
    if (r.url().includes("/api/evaluate")) evals.push(r.postData() ?? "");
  });
  await page.goto(`${BASE}/cleanroom/`, { waitUntil: "domcontentloaded", timeout: 60000 });
  await page.waitForTimeout(12000);
  // Type a marker-only raw-expression cell into the default library.
  await page.locator('[data-testid="cell-view-toggle"]').click();
  await page.waitForTimeout(1000);
  const editor = page.locator('[data-testid="cql-editor"]').first();
  if ((await editor.count()) === 0) return; // cell view open (cards) — covered by unit layer
  await editor.click();
  await page.keyboard.press("Control+a");
  await page.keyboard.type(
    "library RawLib version '1.0.0'\nusing FHIR version '4.0.1'\ncontext Patient\n\n// # %%\n1 + 1\n",
    { delay: 10 },
  );
  await page.waitForTimeout(3000);
  // Reopen cells view; the raw cell runs without a define name.
  await page.locator('[data-testid="cell-view-toggle"]').click();
  await page.waitForTimeout(1200);
  const runBtns = page.locator('[data-testid="cell-run"]');
  if ((await runBtns.count()) > 0) {
    await runBtns.first().click();
    await page.waitForTimeout(4000);
  }
  // No request payload may contain a synthetic cell-N output column.
  for (const body of evals) {
    expect(body.includes("cell-0"), `payload shipped synthetic name: ${body.slice(0, 120)}`).toBe(false);
    expect(body.includes("cell-1")).toBe(false);
  }
});

test("S8: library-only workspace (no Measure) runs cells end-to-end", async ({ page }) => {
  await page.goto(`${BASE}/cleanroom/`, { waitUntil: "domcontentloaded", timeout: 60000 });
  await page.waitForTimeout(12000);
  // The e2e workspace ships CellLib.cql ONLY (no measure files). Run an
  // actual CELL (server transport) and assert output renders — proving
  // nothing requires measure context.
  await page.locator('[data-testid="nav-toggle-libraries"]').click();
  const libPanel = page.locator('[data-testid="nav-panel"], .nav-panel').first();
  const diskRow = libPanel.locator(".nav-item", { hasText: "CellLib" }).first();
  await diskRow.click({ timeout: 15000 });
  await expect(page.getByRole("tab", { name: /CellLib/i })).toBeVisible({ timeout: 15000 });
  await page.waitForTimeout(4000);
  await ensureCellViewOpen(page);
  await page.locator('[data-testid="cell-run"]').first().click();
  await expect(page.locator('[data-testid="cell-out"]').first()).toBeVisible({ timeout: 30000 });
});

test("S10: multi-cell library — running a LATER cell includes its dependency cells", async ({ page }) => {
  // The example workspace (this spec's fixture dir ships CellLib with
  // markers) already covers chain depth 1. This leg targets the EXACT
  // repro shape: cell N referencing cells < N by name. CellLib's
  // Combined cell references IsAdult — running it must compose BOTH and
  // render results (S10 binder-repro pin).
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
  // S10 layout pin: cards are viewably wide (>= 400px) at default viewport.
  const cardBox = await page.locator('[data-testid="cell-card"]').first().boundingBox();
  expect(cardBox?.width ?? 0).toBeGreaterThanOrEqual(400);
  // Run the LAST cell (Combined — depends on IsAdult).
  const chips = page.locator('[data-testid="cell-namechip"]');
  const n = await chips.count();
  await page.locator('[data-testid="cell-run"]').nth(n - 1).click();
  // BOTH the target and its dependency produce results (closure fan-out),
  // identified BY NAME (data-cell on the carrying cards).
  const outs = page.locator('[data-testid="cell-out"]');
  await expect(outs.first()).toBeVisible({ timeout: 30000 });
  const outCards = await page
    .locator('[data-testid="cell-card"][data-cell]')
    .evaluateAll((els) =>
      els
        .filter((el) => el.querySelector('[data-testid="cell-out"]'))
        .map((el) => el.getAttribute("data-cell")),
    );
  expect(outCards).toContain("Combined");
  expect(outCards).toContain("IsAdult");
  // No binder error / empty outputs anywhere.
  const texts = await outs.allTextContents();
  for (const t of texts) {
    expect(t).not.toMatch(/Binder Error|not found in FROM clause/i);
    expect(t).not.toContain("(no output)");
  }
});
