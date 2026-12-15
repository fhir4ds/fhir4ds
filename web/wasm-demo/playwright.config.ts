import { defineConfig, devices } from "@playwright/test";
import path from "path";
import dotenv from "dotenv";

// Another checkout often holds the default port on a developer machine, and
// Playwright would then reuse THAT build. `PLAYWRIGHT_PORT=<free port>` moves the run.
const PORT = process.env.PLAYWRIGHT_PORT ?? "5173";

// Load .env from project root
dotenv.config({ path: path.resolve(import.meta.dirname, "../../.env") });

export default defineConfig({
  testDir: "./tests/e2e",
  fullyParallel: false,
  forbidOnly: !!process.env.CI,
  retries: process.env.CI ? 1 : 0,
  workers: 1,
  reporter: "list",
  timeout: 180_000,
  expect: {
    timeout: 30_000,
  },
  use: {
    baseURL: "http://localhost:" + PORT,
    trace: "on-first-retry",
    screenshot: "only-on-failure",
    launchOptions: {
      args: ["--no-sandbox", "--disable-setuid-sandbox"],
    },
  },
  projects: [
    {
      name: "chromium",
      use: { ...devices["Desktop Chrome"] },
    },
  ],
  webServer: {
    // Build first: `vite preview` only serves an existing dist/, so without this
    // the suite depended on a dist left over from an earlier build.
    command: "npm run build && npx vite preview --port " + PORT,
    url: "http://localhost:" + PORT,
    // Reuse an already-running server ONLY when asked (PLAYWRIGHT_REUSE_SERVER=1). It used to
// be the default outside CI, so a run from a worktree silently tested whatever another
// checkout had on the port (WP-60).
    reuseExistingServer: process.env.PLAYWRIGHT_REUSE_SERVER === "1",
    timeout: 300_000,
  },
});
