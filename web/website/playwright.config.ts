import { defineConfig, devices } from "@playwright/test";

const baseURL = process.env.PLAYWRIGHT_BASE_URL || "http://127.0.0.1:3000/";
const serverURL = new URL(baseURL);
const serverHost = serverURL.hostname || "127.0.0.1";
const serverPort = serverURL.port || (serverURL.protocol === "https:" ? "443" : "80");

export default defineConfig({
  testDir: "./tests",
  fullyParallel: false,
  forbidOnly: !!process.env.CI,
  retries: 0,
  workers: 1,
  reporter: "list",
  timeout: 30_000,
  expect: {
    timeout: 10_000,
  },
  use: {
    // Keep this in sync with webServer so tests never reuse an unrelated app.
    baseURL,
    trace: "on-first-retry",
    launchOptions: {
      args: ["--no-sandbox", "--disable-setuid-sandbox"],
      executablePath: process.env.PLAYWRIGHT_CHROMIUM_PATH,
    },
  },
  projects: [
    {
      name: "chromium",
      use: { ...devices["Desktop Chrome"] },
    },
  ],
  webServer: {
    // The DEV server, not `docusaurus serve`: the specs that embed DuckDB demos
    // need cross-origin isolation, and only `docusaurus start` sends COOP/COEP
    // (`coi-dev-headers-plugin.js`); in production the coi-serviceworker does.
    // `docusaurus serve` sends none, so this suite only ever passed by reusing
    // somebody's running dev server on port 3000 (WP-60). The first page load
    // compiles on demand, hence the timeout.
    command: `npm run start -- --host ${serverHost} --port ${serverPort} --no-open`,
    url: baseURL,
        // Reuse only when asked (PLAYWRIGHT_REUSE_SERVER=1); see the note in the app configs.
    reuseExistingServer: process.env.PLAYWRIGHT_REUSE_SERVER === "1",
    timeout: 300_000,
  },
});
