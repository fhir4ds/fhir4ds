import { mkdtemp, mkdir, writeFile, rm } from "node:fs/promises";
import { spawn, type ChildProcess } from "node:child_process";
import { join } from "node:path";
import { tmpdir } from "node:os";
import { test, expect } from "@playwright/test";
import { REPO_DIR, EXAMPLES_DIR } from "../../../shared/e2eRepo";

// S22a (AM1): workspace switcher — the demo is a REAL directory
// workspace (examples/demo-workspace/), the header picker lists
// server-known workspaces, and connected boot shows ONLY the selected
// workspace's files (no ghost CleanroomDemo browser state).

const BASE = "http://127.0.0.1:19175";
const DEMO_BASE = "http://127.0.0.1:19176";
let dir: string | null = null;
let server: ChildProcess | null = null;
let demoServer: ChildProcess | null = null;

async function waitHealthy(base: string) {
  for (let i = 0; i < 90; i++) {
    try {
      const r = await fetch(`${base}/health`);
      if (r.ok) return;
    } catch {
      /* not up yet */
    }
    await new Promise((r) => setTimeout(r, 1000));
  }
  throw new Error(`dev server at ${base} did not become healthy`);
}

test.beforeAll(async () => {
  // Workspace A: a scratch workspace with one library on disk.
  dir = await mkdtemp(join(tmpdir(), "ccr-s22a-"));
  await mkdir(join(dir, "cql"), { recursive: true });
  await writeFile(
    join(dir, "cql", "ProjLib.cql"),
    "library ProjLib version '1.0.0'\nusing FHIR version '4.0.1'\ncontext Patient\n\ndefine Ok: 1 = 1\n",
    "utf8",
  );
  server = spawn(
    "/usr/bin/python3",
    ["-m", "fhir4ds.cli", "dev", dir, "--port", "19175", "--no-open"],
    {
      cwd: REPO_DIR,
      env: { ...process.env, PYTHONPATH: REPO_DIR, PATH: process.env.PATH ?? "" },
      stdio: "ignore",
    },
  );
  await waitHealthy(BASE);

  // Workspace B: the REAL demo workspace directory from the repo.
  demoServer = spawn(
    "/usr/bin/python3",
    [
      "-m",
      "fhir4ds.cli",
      "dev",
      `${EXAMPLES_DIR}/demo-workspace`,
      "--port",
      "19176",
      "--no-open",
    ],
    {
      cwd: REPO_DIR,
      env: { ...process.env, PYTHONPATH: REPO_DIR, PATH: process.env.PATH ?? "" },
      stdio: "ignore",
    },
  );
  await waitHealthy(DEMO_BASE);
});

test.afterAll(async () => {
  for (const s of [server, demoServer]) {
    if (s?.pid) {
      try {
        process.kill(s.pid);
        await new Promise((r) => setTimeout(r, 300));
      } catch {
        /* already gone */
      }
    }
  }
  if (dir) await rm(dir, { recursive: true, force: true });
});

test("S22a-1: demo workspace is a real directory — serves its own libraries", async ({ request }) => {
  const r = await request.get(`${DEMO_BASE}/api/workspace`);
  const body = (await r.json()) as {
    workspace?: { libraries?: { name: string }[] };
    data?: { libraries?: { name: string }[] };
  };
  const libs = (body.workspace ?? body.data)?.libraries ?? [];
  expect(libs.length).toBeGreaterThan(0);
  // The demo library is a DISK file in the demo workspace (not the
  // in-browser CleanroomDemo default).
  expect(libs.map((l) => l.name)).toContain("CleanroomDemo");
});

test("S22a-2: /api/mode names the workspace and the picker lists it", async ({ page, request }) => {
  await page.goto(BASE);
  await expect(page.locator(".version-badge")).toBeVisible({ timeout: 60_000 });

  // The mode handshake names the ACTIVE workspace directory.
  const mode = (await (
    await request.get(`${BASE}/api/mode`)
  ).json()) as {
    data?: { workspace?: string };
    workspace?: string;
  };
  const wsName = (mode.data ?? mode)?.workspace ?? "";
  expect(wsName).toBeTruthy();

  // The server still lists the known workspaces, with the active one marked.
  const known = (await (await request.get(`${BASE}/api/workspaces`)).json()) as {
    data?: { workspaces?: Array<{ name: string; path?: string; active?: boolean }> };
    workspaces?: Array<{ name: string; path?: string; active?: boolean }>;
  };
  const workspaces = (known.data ?? known)?.workspaces ?? [];
  const active = workspaces.find((w) => w.active);
  expect(active?.name).toBe(wsName);

  // The header flyout is RETIRED (S26): the picker is File > Open Workspace…, a
  // server-side folder browser (S32) that starts from a few locations — one of them
  // the directory that holds the active workspace. Enter it: the workspace is listed.
  const location = (active?.path ?? "").split("/").filter(Boolean).slice(-2, -1)[0] ?? "";
  expect(location).toBeTruthy();
  await page.locator('[data-testid="file-menu"]').click();
  await page.locator('[data-testid="file-open-workspace"]').click();
  const modal = page.locator('[data-testid="workspace-folder-modal"]');
  await expect(modal).toBeVisible();
  // A single click selects an entry; a double-click navigates into it.
  await modal.locator(`[data-testid="workspace-folder-entry-${location}"]`).dblclick();
  await expect(modal.locator(`[data-testid="workspace-folder-entry-${wsName}"]`)).toBeVisible({
    timeout: 20000,
  });
  // The demo workspace is NOT among this location's entries (it lives elsewhere).
  await expect(modal.locator('[data-testid="workspace-folder-entry-demo-workspace"]')).toHaveCount(0);
});

test("S22a-3: connected boot shows ONLY the selected workspace's files — no ghost demo", async ({ page }) => {
  await page.goto(`${BASE}/cleanroom/`, { waitUntil: "domcontentloaded", timeout: 60000 });
  // Engine boot + restore + connected-boot purity (first disk library
  // replaces the CleanroomDemo scratch default) settle within 15s.
  await page.waitForTimeout(15000);

  // The Libraries drawer lists the workspace's OWN disk library (via nav). (It used
  // to require the editor to OPEN on it: since S25 a boot also auto-loads the cms125
  // showcase and opens that, on purpose.)
  await page.locator('[data-testid="nav-toggle-libraries"]').click();
  const panel = page.locator('[data-testid="nav-panel"], .nav-panel').first();
  await expect(panel).toBeVisible();
  await expect(panel).toContainText("ProjLib");
  // The ghost this test is about: the in-browser CleanroomDemo scratch library.
  await expect(panel).not.toContainText("CleanroomDemo");

  // The demo dataset patients (p1 Ann / p2 Bob / p3 of the old in-browser
  // demo store) must NOT appear in the tests/dataset roster.
  await page.locator('[data-testid="nav-toggle-tests"]').click();
  await expect(panel).not.toContainText("Ann");
  await expect(panel).not.toContainText("Bob");
});
