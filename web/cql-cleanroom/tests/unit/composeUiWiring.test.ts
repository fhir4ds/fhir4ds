/**
 * @fhir4ds/compose-ui is wired into this app by THREE agreeing pieces. The
 * package is never installed, so nothing but these wires makes
 * `import ... from "@fhir4ds/compose-ui"` work — and a missing wire fails in a
 * different place each time (Vite: "Failed to resolve import"; tsc: cannot
 * find module; a missing CSS `@import`: the shared pane renders UNSTYLED,
 * silently). Pin all three, per app (the same test lives in both apps).
 */
import { readFileSync } from "node:fs";
import path from "node:path";
import { describe, expect, it } from "vitest";
import { fileURLToPath } from "node:url";

const APP = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..", "..");
const read = (rel: string) => readFileSync(path.join(APP, rel), "utf8");

describe("@fhir4ds/compose-ui wiring", () => {
  it("Vite resolves the bare specifier at the package source and dedupes the peers", () => {
    const vite = read("vite.config.ts");
    expect(vite).toMatch(/alias:\s*\{\s*"@fhir4ds\/compose-ui":\s*COMPOSE_UI_SRC\s*\}/);
    expect(vite).toMatch(/"compose-ui", "src"/);
    expect(vite).toMatch(/dedupe:\s*\["react", "react-dom", "monaco-editor", "@monaco-editor\/react"\]/);
  });

  it("TypeScript's paths point at the same source", () => {
    const tsconfig = JSON.parse(read("tsconfig.json").replace(/\/\/.*$/gm, ""));
    expect(tsconfig.compilerOptions.paths["@fhir4ds/compose-ui"]).toEqual(["../compose-ui/src/index.ts"]);
    // The package lives outside this app: its peers must type-check against THIS app's copies.
    expect(tsconfig.compilerOptions.paths.react).toEqual(["./node_modules/@types/react"]);
  });

  it("the app stylesheet imports the package stylesheet (shadow-root and standalone builds both carry it)", () => {
    expect(read("src/styles.css").startsWith('@import "../../compose-ui/src/compose-ui.css";')).toBe(true);
  });

  it("the package declares the peers and no dependencies", () => {
    const pkg = JSON.parse(read(path.join("..", "compose-ui", "package.json")));
    expect(Object.keys(pkg.peerDependencies ?? {}).sort()).toEqual(["@monaco-editor/react", "monaco-editor", "react", "react-dom"]);
    expect(pkg.dependencies).toBeUndefined();
  });
});
