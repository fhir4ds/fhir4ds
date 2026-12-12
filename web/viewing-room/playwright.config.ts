import { defineConfig } from "@playwright/test";

// Another checkout often holds the default port on a developer machine, and
// Playwright would then reuse THAT build. `PLAYWRIGHT_PORT=<free port>` moves the run.
const PORT = process.env.PLAYWRIGHT_PORT ?? "5191";

export default defineConfig({
  testDir: "./tests/e2e",
  timeout: 180_000,
  retries: 0, // zero-flaky policy
  workers: 1, // pyodide boot is heavy; serialize
  use: {
    headless: true,
    baseURL: "http://localhost:" + PORT,
    launchOptions: {
      executablePath: process.env.PLAYWRIGHT_CHROMIUM_PATH || "/usr/bin/google-chrome",
      args: ["--no-sandbox", "--disable-setuid-sandbox"],
    },
  },
  expect: {
    timeout: 30_000,
  },
  webServer: {
    // AGENTS.md doctrine: serve the BUILT dist via vite preview — vite
    // dev misses drvfs file-watch events on WSL and serves stale
    // transforms; preview reads dist at boot. Build before testing.
    command: `npm run build && npm run preview -- --port ${PORT} --strictPort`,
    port: Number(PORT),
    // Reuse an already-running server ONLY when asked (PLAYWRIGHT_REUSE_SERVER=1). It used to
// be the default outside CI, so a run from a worktree silently tested whatever another
// checkout had on the port (WP-60).
    reuseExistingServer: process.env.PLAYWRIGHT_REUSE_SERVER === "1",
    timeout: 240_000,
  },
});
