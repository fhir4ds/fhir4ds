import { defineConfig } from "@playwright/test";

// Another checkout often holds the default port on a developer machine, and
// Playwright would then reuse THAT build. `PLAYWRIGHT_PORT=<free port>` moves the run.
const PORT = process.env.PLAYWRIGHT_PORT ?? "5176";

export default defineConfig({
  testDir: "./tests/e2e",
  timeout: 180_000,
  retries: 0, // zero-flaky policy
  // Pyodide boot is heavy, but each worker is isolated (own browser +
  // context); raise PW_WORKERS on big hosts. CAUTION: the specs that
  // spawn their own devserver use fixed ports — keep those serial.
  workers: Number(process.env.PW_WORKERS ?? 1),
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
    // AGENTS.md doctrine: serve the BUILT dist via vite preview — vite
    // dev misses drvfs file-watch events on WSL and serves stale
    // transforms; preview reads dist at boot. Build before testing.
    command: `npm run build && npm run preview -- --port ${PORT} --strictPort`,
    port: Number(PORT),
    reuseExistingServer: !process.env.CI,
    timeout: 240_000,
  },
});
