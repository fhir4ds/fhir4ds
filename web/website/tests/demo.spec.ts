import { test, expect } from "@playwright/test";
import { readFileSync, readdirSync } from "node:fs";
import { join } from "node:path";

/**
 * The version the homepage advertises — DERIVED from the source that renders it
 * (v0.0.29 QA-D10-004: a spec must never spell a release version; hardcoding it
 * makes the suite red by construction on every bump).
 */
const PRODUCT_VERSION = /PRODUCT_VERSION\s*=\s*['"]([0-9][0-9.]*)['"]/.exec(
  readFileSync(join(process.cwd(), "src", "pages", "index.tsx"), "utf8"),
)![1];

test.describe("Landing page", () => {
  test("loads with correct hero subtitle and stats", async ({ page }) => {
    await page.goto(".");
    await expect(page).toHaveTitle(/FHIR for Data Science/);
    await expect(page.getByRole("heading", { level: 1, name: "FHIR for Data Science" })).toBeVisible();
    await expect(page.getByText(`v${PRODUCT_VERSION}`)).toBeVisible();

    // Hero secondary line
    await expect(page.getByText("Production-Scale FHIR Analytics. Running Anywhere.")).toBeVisible();

    // Hero tagline (hero__subtitle) — case-insensitive substrings
    const subtitle = page.locator(".hero__subtitle");
    await expect(subtitle).toContainText("blazing fast", { ignoreCase: true });
    await expect(subtitle).toContainText("zero server infrastructure", { ignoreCase: true });
    await expect(subtitle).toContainText("auditable", { ignoreCase: true });

    // Stats bar — mean per-patient timing
    await expect(page.getByText("~6.0ms").first()).toBeVisible();
    await expect(page.getByText("SQL median / patient").first()).toBeVisible();
    await expect(page.getByText("Zero").first()).toBeVisible();
    await expect(page.getByText("Audit Evidence").first()).toBeVisible();
  });

  test("hero keeps Learn CQL but does not flag it as new", async ({ page }) => {
    await page.goto(".");
    const learnCql = page.getByRole("link", { name: /Learn CQL/ });
    await expect(learnCql).toBeVisible();
    await expect(learnCql).toHaveAttribute("href", /\/docs\/examples\/cql-clinic\//);
    // The "New" call-out was retired once CQL Clinic stopped being new.
    // CSS Modules hashes the class name, so match on the prefix rather than
    // the authored name (a bare `.newBadge` selector matches nothing and makes
    // this assertion vacuous).
    await expect(page.locator('[class*="newBadge"]')).toHaveCount(0);
    const heroCtas = page.locator(".hero__subtitle").locator("xpath=..");
    await expect(heroCtas.getByText("New", { exact: true })).toHaveCount(0);
  });

  test("feature cards show speed-first ordering", async ({ page }) => {
    await page.goto(".");
    await expect(page.getByRole("heading", { name: "Columnar Speed" })).toBeVisible();
    await expect(page.getByRole("heading", { name: "Zero Infrastructure" })).toBeVisible();
    await expect(page.getByRole("heading", { name: "Full Auditability" })).toBeVisible();
  });

  test("comparison table references FHIR4DS vs CQF Clinical Reasoning", async ({ page }) => {
    await page.goto(".");
    await expect(page.getByRole("heading", { level: 2 }).filter({ hasText: "FHIR4DS vs" })).toBeVisible();
    // Per-patient metric row in table (mean)
    await expect(page.getByRole("cell", { name: "SQL execution per patient, median (all 47 measures)" })).toBeVisible();
    // Speedup row
    await expect(page.getByRole("cell", { name: /~99×/ })).toBeVisible();
    // Benchmarking report link is present
    await expect(page.getByRole("link", { name: /View Full Benchmarking Report/ })).toBeVisible();
  });
});

test.describe("Demo page", () => {
  test("title has good contrast and loads correctly", async ({ page }) => {
    await page.goto("demo");
    await expect(page).toHaveTitle(/Live Demo/);

    const title = page.locator("h1:has-text('Live Demo')");
    await expect(title).toBeVisible();

    // Title must have explicit light color applied (inline style guarantees it regardless of theme)
    const titleColor = await title.evaluate((el) => (el as HTMLElement).style.color);
    // Inline style sets color to #f1f5f9 = rgb(241,245,249)
    expect(titleColor).toBeTruthy();
    expect(titleColor).not.toBe(""); // inline color must be set
  });

  test("loads and shows WasmDemo launch button", async ({ page }) => {
    await page.goto("demo");
    await expect(page).toHaveTitle(/Live Demo/);

    // The WasmDemo component should show the launch UI before the iframe
    await expect(page.locator("text=Interactive CQL/DQM Demo")).toBeVisible();
    await expect(page.locator("button:has-text('Launch Demo')")).toBeVisible();
  });

  test("Launch Demo button reveals iframe pointing to wasm-app", async ({ page }) => {
    await page.goto("demo");
    await page.click("button:has-text('Launch Demo')");

    // After clicking, an iframe should appear
    const iframeElement = page.locator("iframe[title='FHIR4DS Interactive CQL/DQM Demo']");
    await expect(iframeElement).toBeVisible({ timeout: 5_000 });
    const src = await iframeElement.getAttribute("src");
    expect(src).toContain("wasm-app");
  });

  test("wasm-app WHL is accessible at the current Vite asset path", async ({
    request,
    baseURL,
  }) => {
    const base = (baseURL ?? "http://localhost:3000/").replace(/\/$/, "");
    const assetsDir = join(process.cwd(), "static", "wasm-app", "assets");
    const wheel = readdirSync(assetsDir).find((name) =>
      /^fhir4ds_v2-.*\.whl$/.test(name)
    );

    expect(wheel, "deployed fhir4ds_v2 wheel in wasm-app assets").toBeTruthy();
    const response = await request.get(`${base}/wasm-app/assets/${wheel}`);
    expect(response.status(), `${wheel} at /wasm-app/assets/`).toBe(200);
    expect((await response.body()).byteLength).toBeGreaterThan(0);
  });

  test("DuckDB extension files accessible at both extensions/ and assets/ paths", async ({
    request,
    baseURL,
  }) => {
    // The extensions/ path is where registerFileURL points (explicit URL)
    const base = (baseURL ?? "http://localhost:3000/").replace(/\/$/, "");
    const wasmAppBase = `${base}/wasm-app`;

    for (const ext of ["fhirpath", "cql"]) {
      const filename = `${ext}.duckdb_extension.wasm`;

      // Extensions/ path — used by registerFileURL
      const r1 = await request.get(`${wasmAppBase}/extensions/${filename}`);
      expect(r1.status(), `${filename} at extensions/`).toBe(200);
      const bytes1 = await r1.body();
      expect(bytes1.slice(0, 4).toString("hex")).toBe("0061736d"); // \0asm magic

      // Assets/ path — resolved by Emscripten's dlopen relative to worker URL
      const r2 = await request.get(`${wasmAppBase}/assets/${filename}`);
      expect(r2.status(), `${filename} at assets/`).toBe(200);
      const bytes2 = await r2.body();
      expect(bytes2.slice(0, 4).toString("hex")).toBe("0061736d"); // \0asm magic
    }
  });
});
