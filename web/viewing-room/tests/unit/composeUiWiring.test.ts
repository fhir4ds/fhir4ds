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

  /**
   * REV-W-002: the pane's per-node drafts are keyed by the NODE and emptied by the document identity,
   * so a load cannot inherit the previous document's pending draft (the "loaded sample ran the previous
   * sample's tab" class).
   */
  it("the shared editor keys its drafts by node identity and resets them on a new document", () => {
    const editor = read(path.join("..", "compose-ui", "src", "ComposeEditor.tsx"));
    expect(editor).toContain("reconcileNodeEditorDrafts");
    expect(editor).toContain("nodeEditorKeys(nodes)");
    // No per-node map may go back to an index-keyed record.
    expect(editor).not.toMatch(/useState<Record<number,/);
  });

  it("this app gives the pane a document identity that changes on EVERY load", () => {
    const app = read("src/App.tsx");
    // The slug alone cannot: re-loading the same sample keeps it. The load sequence carries the load.
    expect(app).toMatch(/const \[loadSeq, setLoadSeq\] = useState\(0\)/);
    expect(app).toMatch(/setLoadSeq\(\(n\) => n \+ 1\)/);
    expect(app).toMatch(/documentId=\{`\$\{sample\?\.slug \?\? "adhoc"\}#\$\{loadSeq\}`\}/);
  });

  it("the pane forwards the identity to the editor it mounts", () => {
    const pane = read(path.join("..", "compose-ui", "src", "ComposePane.tsx"));
    expect(pane).toMatch(/documentId=\{documentId\}/);
  });

  it("the identity is a REQUIRED prop, so a host cannot omit the cache key", () => {
    // ARCH-031: drafts are keyed by this identity; an optional prop with an
    // 'adhoc' fallback let a third host compile while silently re-opening the
    // REV-W-002 class (one constant identity, drafts surviving a load).
    const pane = read(path.join("..", "compose-ui", "src", "ComposePane.tsx"));
    const editor = read(path.join("..", "compose-ui", "src", "ComposeEditor.tsx"));
    for (const source of [pane, editor]) {
      expect(source).toMatch(/documentId: string;/);
      expect(source).not.toMatch(/documentId\?: string;/);
    }
    expect(editor).not.toMatch(/documentId \?\? "adhoc"/);
  });
});
