import { defineConfig } from "vitest/config";

export default defineConfig({
  test: {
    // Website unit tests are DOM-free by design: the ingest helpers are pure
    // and the batcher takes an injected connection.
    include: ["tests/unit/**/*.test.ts"],
    environment: "node",
  },
});
