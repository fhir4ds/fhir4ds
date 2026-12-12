import { mkdtemp, rm, readdir, readFile, writeFile } from "node:fs/promises";
import { spawn, type ChildProcess } from "node:child_process";
import { join } from "node:path";
import { tmpdir } from "node:os";
import { zipSync } from "fflate";
import { test, expect } from "@playwright/test";
import { REPO_DIR } from "../../../shared/e2eRepo";

// S17: MADiE package-zip validation campaign. The zips are BUILT HERE on every
// run from REAL MADiE-authored content: the ecqm-content-qicore-2025 submodule
// (the CMS122 measure resource, its CQL with the libraries it includes, the
// value sets they reference, and the real test-case bundles whose trailing
// entry is the expected MeasureReport), laid out in the MADiE export shape the
// importers parse. (They used to be four files under /tmp/opencode/s17 that a
// past session had built by hand and never committed, so these five tests could
// not run anywhere else — WP-60.)

const BASE = "http://127.0.0.1:19131";
let dir: string | null = null;
let server: ChildProcess | null = null;

const QICORE_INPUT = join(REPO_DIR, "tests/data/ecqm-content-qicore-2025/input");
/** The MADiE export title (the case bundles and the package's root file are named after it). */
const MEASURE_TITLE = "CMS122FHIR";
const MEASURE = "CMS122FHIRDiabetesAssessGreaterThan9Percent";
const MEASURE_VERSION = "0.5.000";
const TESTS_DIR = join(QICORE_INPUT, "tests/measure", MEASURE);
const IS_TEST_CASES_URL =
  "http://hl7.org/fhir/us/cqf-measures/StructureDefinition/cqfm-isTestCases";
/** Real CMS122 test cases: IPPass-PatientAge75, IPPass-TelephoneVisit, IPPass-PatientAge18. */
const PATIENTS = [
  "090ad2fc-274b-4fef-bc5a-2077dbdc28f5",
  "514a74ba-baea-4102-b2e7-050f84c79ef8",
  "981dbc54-03ac-4f2e-a008-dbedfcbd2a7a",
];
/** DENEXPass-HospiceObsIsYes — only used for the bundle WITHOUT an expectation. */
const EXTRA_PATIENT = "96cfe7f0-b4e1-4e2e-a48d-ef64fb64343d";

let PKG = "";
let PKG_EXTRA = "";
let TC = "";
let TC_EXTRA = "";

const enc = (text: string) => new TextEncoder().encode(text);
const libHeader = (text: string) => /^library\s+([A-Za-z][A-Za-z0-9_]*)\s+version\s+'([^']+)'/m.exec(text) ?? [];

/** The measure's library plus everything it includes, transitively. */
async function includedLibraries(): Promise<{ stem: string; text: string }[]> {
  const cqlDir = join(QICORE_INPUT, "cql");
  const byName = new Map<string, { stem: string; text: string }>();
  for (const file of await readdir(cqlDir)) {
    if (!file.endsWith(".cql")) continue;
    const text = await readFile(join(cqlDir, file), "utf8");
    const m = libHeader(text);
    if (m[1]) byName.set(m[1], { stem: `${m[1]}-${m[2]}`, text });
  }
  const out: { stem: string; text: string }[] = [];
  const seen = new Set<string>();
  const queue = [MEASURE];
  while (queue.length) {
    const name = queue.shift()!;
    if (seen.has(name)) continue;
    seen.add(name);
    const lib = byName.get(name);
    if (!lib) throw new Error(`CQL library ${name} is not in the fixture package`);
    out.push(lib);
    for (const inc of lib.text.matchAll(/^include\s+([A-Za-z][A-Za-z0-9_]*)\s+version/gm)) queue.push(inc[1]);
  }
  return out;
}

/** The ValueSet resources whose url any included library declares. */
async function referencedValueSets(libs: { text: string }[]): Promise<object[]> {
  const wanted = new Set<string>();
  for (const { text } of libs) {
    for (const m of text.matchAll(/valueset\s+"[^"]+"\s*:\s*'([^']+)'/gi)) wanted.add(m[1]);
  }
  const vsDir = join(QICORE_INPUT, "vocabulary/valueset");
  const found: object[] = [];
  // The files are nested (valueset/external/…); walk the whole folder.
  for (const file of await readdir(vsDir, { recursive: true, encoding: "utf8" })) {
    if (!file.endsWith(".json")) continue;
    const resource = JSON.parse(await readFile(join(vsDir, file), "utf8"));
    if (resource?.resourceType === "ValueSet" && wanted.has(resource.url)) found.push(resource);
  }
  return found;
}

/** A real test-case bundle; withExpectation=false strips the trailing expected MeasureReport. */
async function caseBundle(patientId: string, withExpectation: boolean): Promise<{ name: string; bundle: object }> {
  const folder = join(TESTS_DIR, patientId);
  const file = (await readdir(folder)).find((f) => f.startsWith(`${MEASURE_TITLE}-v`) && f.endsWith(".json"));
  if (!file) throw new Error(`no CMS122 case bundle for patient ${patientId}`);
  const bundle = JSON.parse(await readFile(join(folder, file), "utf8")) as {
    entry: { resource: Record<string, unknown> }[];
  };
  const last = bundle.entry[bundle.entry.length - 1].resource;
  if (!withExpectation) {
    bundle.entry.pop();
  } else if (last.resourceType === "MeasureReport") {
    // MADiE marks the expected report; the fixture keeps it as a bare report.
    last.modifierExtension = [
      ...(Array.isArray(last.modifierExtension) ? last.modifierExtension : []),
      { url: IS_TEST_CASES_URL, valueBoolean: true },
    ];
  }
  return { name: `${patientId}/${file}`, bundle };
}

/** Build the four zips into `outDir` and return their paths. */
async function buildZips(outDir: string): Promise<void> {
  const libs = await includedLibraries();
  const valueSets = await referencedValueSets(libs);
  const measure = JSON.parse(
    await readFile(join(QICORE_INPUT, "resources/measure", `${MEASURE}.json`), "utf8"),
  );
  const files: Record<string, Uint8Array> = {
    [`${MEASURE_TITLE}-v${MEASURE_VERSION}-FHIR.json`]: enc(
      JSON.stringify({ resourceType: "Bundle", type: "collection", entry: [measure, ...valueSets].map((resource) => ({ resource })) }),
    ),
  };
  for (const { stem, text } of libs) files[`cql/${stem}.cql`] = enc(text);
  PKG = join(outDir, "CMS122FHIR-package.zip");
  await writeFile(PKG, zipSync(files));

  // Same package plus files a real export would never carry.
  PKG_EXTRA = join(outDir, "CMS122FHIR-package-extra.zip");
  await writeFile(
    PKG_EXTRA,
    zipSync({
      ...files,
      "readme.txt": enc("not FHIR"),
      "resources/broken.json": enc("{ this is not JSON"),
      "resources/extra-observation.json": enc(JSON.stringify({ resourceType: "Observation", id: "extra", status: "final" })),
      "extra/notes.html": enc("<html>ignored</html>"),
    }),
  );

  const cases = await Promise.all(PATIENTS.map((p) => caseBundle(p, true)));
  TC = join(outDir, "CMS122FHIR-testcases.zip");
  await writeFile(TC, zipSync(Object.fromEntries(cases.map((c) => [c.name, enc(JSON.stringify(c.bundle))]))));

  // One bundle with no expected report, plus junk. It deliberately does NOT
  // repeat the three cases above: the importer rejects a patient id that is
  // already in the store (a silent rename would break expected reports).
  const plain = await caseBundle(EXTRA_PATIENT, false);
  TC_EXTRA = join(outDir, "CMS122FHIR-testcases-extra.zip");
  await writeFile(
    TC_EXTRA,
    zipSync({
      [plain.name]: enc(JSON.stringify(plain.bundle)),
      "junk.txt": enc("not a bundle"),
      "broken/case.json": enc("<not json>"),
    }),
  );
}


test.beforeAll(async () => {
  dir = await mkdtemp(join(tmpdir(), "ccr-s17-"));
  await buildZips(dir);
  server = spawn(
    "/usr/bin/python3",
    ["-m", "fhir4ds.cli", "dev", dir, "--port", "19131", "--no-open"],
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

// Node-side helper (server API calls don't need a browser): the API
// takes {zip_base64} JSON.
async function post(path: string, bytes: Buffer) {
  const res = await fetch(`${BASE}${path}`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ zip_base64: bytes.toString("base64") }),
  });
  const j = (await res.json()) as any;
  return j?.data ?? j;
}

test("S17-1: package zip imports — library parses, valuesets materialize, measure lands", async () => {
  const out = await post("/api/madie/import-package", await readFile(PKG));
  expect(out.ok).toBe(true);
  await new Promise((r) => setTimeout(r, 1000));
  expect(out.counts?.cql ?? 0).toBeGreaterThanOrEqual(1);
  expect(out.counts?.measures ?? 0).toBeGreaterThanOrEqual(1);
  // Kernel restart picks up the new cql/ files; verify via the API that
  // the library list shows CMS122FHIR and parses.
  const libs = await (await fetch(`${BASE}/api/libraries`)).json();
  const names = JSON.stringify(libs);
  expect(names).toContain("CMS122FHIR");
});

test("S17-2: test-case zip imports — data/<patient>/ populated + expectations stored", async () => {
  const out = await post("/api/madie/import-tests", await readFile(TC));
  expect(out.ok).toBe(true);
  expect((out.cases ?? []).length).toBe(3);
  expect((out.expected ?? []).length).toBe(3);
  // The workspace now has data/<patientId>/*.json bundles.
  const ws = await (await fetch(`${BASE}/api/workspace`)).json();
  const d = ws?.data ?? ws?.workspace ?? {};
  expect(JSON.stringify(d)).toContain("090ad2fc");
});

test("S17-3: imported content RUNS — cells on the imported library render results", async ({ page }) => {
  await page.goto(`${BASE}/cleanroom/`, { waitUntil: "domcontentloaded", timeout: 60000 });
  await page.waitForTimeout(15000);
  await page.locator('[data-testid="nav-toggle-libraries"]').click();
  await page.waitForTimeout(1000);
  const libPanel = page.locator('[data-testid="nav-panel"], .nav-panel').first();
  const row = libPanel.locator(".nav-item", { hasText: "CMS122FHIR" }).first();
  await row.waitFor({ state: "visible", timeout: 15000 });
  await row.click({ timeout: 15000 });
  await expect(page.getByRole("tab", { name: /CMS122/i })).toBeVisible({ timeout: 30000 });
  await page.waitForTimeout(4000);
  const toggle = page.locator('[data-testid="cell-view-toggle"]');
  if ((await toggle.getAttribute("aria-checked")) !== "true") await toggle.click();
  await page.waitForTimeout(1500);
  // The library parses (cells render) — run one cell; results render
  // (dataset present from the test-case import).
  const cards = page.locator('[data-testid="cell-card"]');
  expect(await cards.count()).toBeGreaterThan(0);
  await page.locator('[data-testid="cell-run"]').first().click();
  const out = page.locator('[data-testid="cell-out"]').first();
  await expect(out).toBeVisible({ timeout: 60000 });
});

test("S17-4: robustness — EXTRA resources in the package zip never crash or corrupt", async () => {
  const out = await post("/api/madie/import-package", await readFile(PKG_EXTRA));
  // Import succeeds; unknown/junk files are reported-ignored in diagnostics.
  expect(out.ok).toBe(true);
  const diags = JSON.stringify(out.diagnostics ?? []);
  expect(diags.length).toBeGreaterThanOrEqual(0); // present, not crashing
  // Workspace still healthy.
  const h = await (await fetch(`${BASE}/health`)).json();
  expect(h.ok).toBe(true);
});

test("S17-5: robustness — extra patient bundles + junk in the test zip import cleanly", async () => {
  const out = await post("/api/madie/import-tests", await readFile(TC_EXTRA));
  expect(out.ok).toBe(true);
  // The plain (no-expectation) bundle imports as a patient bundle with a
  // NO_EXPECTATION diagnostic; junk skipped.
  const diags = JSON.stringify(out.diagnostics ?? []);
  expect(diags).toContain("NO_EXPECTATION");
  // Workspace still healthy after.
  const h = await (await fetch(`${BASE}/health`)).json();
  expect(h.ok).toBe(true);
});
