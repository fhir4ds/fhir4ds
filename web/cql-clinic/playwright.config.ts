import { defineConfig } from "@playwright/test";

// Another checkout often holds the default port on a developer machine, and
// Playwright would then reuse THAT build. `PLAYWRIGHT_PORT=<free port>` moves the run.
const PORT = process.env.PLAYWRIGHT_PORT ?? "5177";

/**
 * CQL Clinic e2e config (FHIR4-49).
 *
 * Port 5177 + `reuseExistingServer: false` + build-then-preview, following the
 * cleanroom's QA doctrine: a stale preview squatting on a shared port silently
 * serves an old build, so tests would judge code that is not in the browser.
 */
export default defineConfig({
  testDir: "./tests/e2e",
  timeout: 180_000,
  retries: 0,
  workers: 1,
  use: {
    headless: true,
    baseURL: "http://localhost:" + PORT,
    launchOptions: {
      args: ["--no-sandbox", "--disable-setuid-sandbox"],
    },
  },
  expect: {
    timeout: 30_000,
  },
  webServer: {
    command: `npm run build && npm run preview -- --port ${PORT} --strictPort`,
    port: Number(PORT),
    reuseExistingServer: false,
    timeout: 240_000,
  },
});
