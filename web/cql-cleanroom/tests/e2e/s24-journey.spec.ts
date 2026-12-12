import { mkdtemp, mkdir, writeFile, rm } from "node:fs/promises";
import { spawn, type ChildProcess } from "node:child_process";
import { join } from "node:path";
import { tmpdir } from "node:os";
import { test, expect } from "@playwright/test";
import { REPO_DIR } from "../../../shared/e2eRepo";

// S24 journey tests (from Joel's checkpoint words + the published docs):
// (1) "editing cells STILL shows e2e results in the bottom console" —
//     type a REAL edit in a cell, wait past the debounce, console
//     receives NO new run.
// (2) stray text above the results table — the cell output region
//     carries ONLY the table (no leftover labels).
// (3) data section = patient list BY ID with resource-count chips;
//     click -> slideout of that patient's resources grouped BY TYPE.
//     The 'Live dataset:' banner is REMOVED entirely.

const BASE = "http://127.0.0.1:19220";
let dir: string | null = null;
let server: ChildProcess | null = null;

test.beforeAll(async () => {
  dir = await mkdtemp(join(tmpdir(), "ccr-s24-"));
  await mkdir(join(dir, "cql"), { recursive: true });
  await mkdir(join(dir, "data"), { recursive: true });
  await writeFile(
    join(dir, "cql", "JourneyLib.cql"),
    [
      "library JourneyLib version '1.0.0'",
      "using FHIR version '4.0.1'",
      "include FHIRHelpers version '4.0.1' called FHIRHelpers",
      "context Patient",
      "",
      "// # %% [name: Female]",
      'define "Female":',
      "  Patient.gender = 'female'",
      "",
      "// # %% [name: HasEnc]",
      'define "HasEnc":',
      "  exists([Encounter] E where E.status = 'finished')",
      "",
    ].join("\n"),
    "utf8",
  );
  await writeFile(
    join(dir, "data", "patients.ndjson"),
    [
      '{"resourceType":"Patient","id":"j1","gender":"female","name":[{"given":["Jo"]}]}',
      '{"resourceType":"Encounter","id":"je1","status":"finished","subject":{"reference":"Patient/j1"}}',
      '{"resourceType":"Observation","id":"jo1","status":"final","subject":{"reference":"Patient/j1"}}',
      '{"resourceType":"Patient","id":"j2","gender":"male"}',
    ].join("\n") + "\n",
    "utf8",
  );
  for (let attempt = 0; attempt < 3; attempt++) {
    server = spawn(
      "/usr/bin/python3",
      ["-m", "fhir4ds.cli", "dev", dir, "--port", "19220", "--no-open"],
      {
        cwd: REPO_DIR,
        env: { ...process.env, PYTHONPATH: REPO_DIR, PATH: process.env.PATH ?? "" },
        stdio: "ignore",
      },
    );
    let ok = false;
    for (let i = 0; i < 30; i++) {
      try {
        const r = await fetch(`${BASE}/health`);
        if (r.ok) { ok = true; break; }
      } catch { /* not up yet */ }
      await new Promise((r) => setTimeout(r, 1000));
    }
    if (ok) return;
    if (server.pid) { try { process.kill(server.pid); } catch { /* gone */ } }
  }
  throw new Error("dev server did not become healthy");
});

test.afterAll(async () => {
  if (server?.pid) {
    try {
      process.kill(server.pid);
      await new Promise((r) => setTimeout(r, 300));
    } catch { /* already gone */ }
  }
  if (dir) await rm(dir, { recursive: true, force: true });
});

async function openCells(page: import("@playwright/test").Page) {
  await page.goto(`${BASE}/cleanroom/`, { waitUntil: "domcontentloaded", timeout: 60000 });
  await page.waitForTimeout(18000);
  await page.locator('[data-testid="nav-toggle-libraries"]').click();
  const libPanel = page.locator('[data-testid="nav-panel"], .nav-panel').first();
  await libPanel.locator(".nav-item", { hasText: "JourneyLib" }).first().click({ timeout: 15000 });
  await expect(page.getByRole("tab", { name: /JourneyLib/i })).toBeVisible({ timeout: 30000 });
  await page.waitForTimeout(3000);
  const toggle = page.locator('[data-testid="cell-view-toggle"]');
  if ((await toggle.getAttribute("aria-checked")) !== "true") {
    await toggle.click();
    await page.waitForTimeout(1500);
  }
}

test("S24-1: typing a real cell edit does NOT leak a run into the console", async ({ page }) => {
  await openCells(page);
  const historyCount = () =>
    Promise.race([
      page.evaluate(() => {
        return new Promise<number>((resolve) => {
          const req = indexedDB.open("cql-cleanroom");
          req.onsuccess = () => {
            const db = req.result;
            try {
              const tx = db.transaction(["workspace"], "readonly");
              const get = tx.objectStore("workspace").get("current");
              get.onsuccess = () => {
                const rec = get.result as { runHistory?: unknown[] } | null;
                resolve(rec?.runHistory?.length ?? 0);
              };
              get.onerror = () => resolve(-1);
            } catch { resolve(-1); }
          };
          req.onerror = () => resolve(-1);
        });
      }),
      new Promise<number>((r) => setTimeout(() => r(-1), 5000)),
    ]);
  const before = await historyCount();

  // TYPE a real edit into the first cell's Monaco (Joel's exact flow).
  const monaco = page.locator('[data-testid="cell-card"]').first().locator(".view-lines").first();
  await monaco.click({ timeout: 15000 });
  await page.keyboard.press("Control+End");
  await page.keyboard.type("\n// s24 real edit", { delay: 5 });
  // Wait WELL past the 2s debounce — a leaked heartbeat would land here.
  await page.waitForTimeout(9000);

  const after = await historyCount();
  expect(after).toBe(before);
});

test("S24-2: nothing above the cell results table but the table", async ({ page }) => {
  await openCells(page);
  const card = page.locator('[data-testid="cell-card"]', { hasText: "Female" }).first();
  await card.locator('[data-testid="cell-run"]').click();
  const table = card.locator('[data-testid="cell-table"]');
  await expect(table).toBeVisible({ timeout: 60000 });

  // The output region contains ONLY the table text (plus the optional
  // locally-computed badge) — no stray labels, captions, or funnel text.
  const outText = ((await card.locator('[data-testid="cell-out"]').textContent()) ?? "").trim();
  const tableText = ((await table.textContent()) ?? "").trim();
  const above = outText.replace(tableText, "")
    .replace("computed locally", "").trim();
  expect(above).toBe("");
});

test("S24-3: data section = patient list with chips; click -> right-side type-grouped detail; resource -> builder", async ({ page }) => {
  await page.goto(`${BASE}/cleanroom/`, { waitUntil: "domcontentloaded", timeout: 60000 });
  await page.waitForTimeout(18000);

  // The banner is GONE entirely (rider a).
  await page.locator('[data-testid="nav-toggle-tests"]').click();
  const panel = page.locator('[data-testid="nav-panel"], .nav-panel').first();
  const rosterRow = panel.locator('[data-testid="ds-roster-row"]').first();
  if (!(await rosterRow.isVisible().catch(() => false))) {
    await page.locator('[data-testid="nav-toggle-tests"]').click();
    await page.waitForTimeout(800);
  }
  await expect(rosterRow).toBeVisible({ timeout: 15000 });
  await expect(page.locator('[data-testid="dataset-source-banner"]')).toHaveCount(0);

  // Patients listed BY ID with a resource-count chip (j1 owns 3
  // resources incl its Patient row; j2 owns 1).
  const j1 = panel.locator('[data-testid="ds-roster-row"]', { hasText: "j1" }).first();
  await expect(j1).toBeVisible();
  await expect(j1.locator('[data-testid="ds-roster-count"]')).toHaveText("3");

  // Click j1 -> the L3 DETAIL panel slides out to the RIGHT (the same
  // detailSlot mechanism standalone uses), fed from LOCAL FILES: type
  // groups with counts, one row per resource.
  await j1.click();
  const detail = page.locator('[data-testid="nav-detail"]');
  await expect(detail).toBeVisible({ timeout: 15000 });
  const j1Group = detail.locator('[data-testid="dataset-group-j1"]');
  await expect(j1Group).toBeVisible({ timeout: 15000 });
  await expect(j1Group).toContainText("Patient");
  await expect(j1Group).toContainText("Encounter");
  await expect(j1Group).toContainText("Observation");

  // Type groups may be collapsed or open — open Encounter if needed.
  const encToggle = j1Group.locator(
    '[data-testid="dataset-type-toggle-j1-Encounter"]',
  );
  const encRow = j1Group
    .locator('[data-testid^="dataset-row-"]', { hasText: "Encounter" })
    .first();
  if (!(await encRow.isVisible().catch(() => false))) {
    await encToggle.click();
  }
  await expect(encRow).toBeVisible({ timeout: 5000 });
  // Clicking a resource row opens the RESOURCE BUILDER prefilled with
  // the full resource (the website flow).
  await encRow.click();
  const builder = page.locator('[data-testid="builder-pane"]');
  await expect(builder).toBeVisible({ timeout: 30000 });
  // Prefilled from the SERVER resource: the id field holds je1. In connected mode
  // the in-browser engine starts lazily, on the first action that needs it (S31), and
  // this schema request is usually that first action: measured 10.2 s, so a 10 s bound
  // passed or failed by a few hundred ms. One engine start fits in 60 s.
  await expect(
    builder.locator('[data-testid="builder-field-id"]'),
  ).toHaveValue("je1", { timeout: 60000 });
  // OPENING a resource must NOT touch the disk — no data-hint banner
  // appears even past the builder's debounce (explicit-commit doctrine).
  await page.waitForTimeout(4000);
  await expect(page.locator('[data-testid="footer-data-hint"]')).toHaveCount(0);

  // Back closes the detail; the roster stays.
  await detail.locator('[data-testid="dataset-back"]').click();
  await expect(detail.locator('[data-testid="dataset-group-j1"]')).toHaveCount(0);
  await expect(panel.locator('[data-testid="ds-roster-row"]')).toHaveCount(2);
});

test("S25-1: cells view has NO console; text view has the console", async ({ page }) => {
  await openCells(page);
  // CELLS surface: the docked console (and its splitter) are GONE —
  // cell output renders inline per card only (Joel's raised issue).
  await expect(page.locator('[data-testid="results-console"]')).toHaveCount(0);
  await expect(page.locator('[data-testid="editor-splitter"]')).toHaveCount(0);

  // TEXT surface: toggle back — the console returns docked at the bottom.
  await page.locator('[data-testid="cell-view-toggle"]').click();
  await page.waitForTimeout(1000);
  await expect(
    page.locator('[data-testid="results-console"]'),
  ).toBeVisible({ timeout: 10000 });
  await expect(page.locator('[data-testid="editor-splitter"]')).toHaveCount(1);
});
