/**
 * The shared pane's BOUNDARY, pinned: `web/compose-ui` is what both apps
 * render, so it may depend on its peers and on the pure logic in
 * `web/shared/compose` — and on nothing else. An import of an app module
 * (an engine client, a worker protocol) or a Monaco loader setup inside the
 * package would load a second engine or bind one app's transport into the
 * other; both fail silently at first (it works in the app that was copied
 * from). The same test lives in both apps.
 */
import { readdirSync, readFileSync, statSync } from "node:fs";
import path from "node:path";
import { describe, expect, it } from "vitest";
import { fileURLToPath } from "node:url";
import { dependencyBadgeKind, isQueryNode, newComposeQuery, newComposeView, nodeLabelProblem, type ComposeNode } from "../../../shared/compose/composeDocument";

const PKG = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..", "..", "..", "compose-ui", "src");

function sources(dir: string): string[] {
  return readdirSync(dir).flatMap((name) => {
    const full = path.join(dir, name);
    return statSync(full).isDirectory() ? sources(full) : [full];
  });
}

describe("@fhir4ds/compose-ui boundary", () => {
  it("imports only its peers, the shared pure logic and itself", () => {
    const allowed = [/^react$/, /^react-dom$/, /^@monaco-editor\/react$/, /^(\.\.\/)+shared\/compose\//, /^\.\//];
    const offenders: string[] = [];
    for (const file of sources(PKG)) {
      for (const match of readFileSync(file, "utf8").matchAll(/^import[^;]*?from "([^"]+)";|^import "([^"]+)";/gm)) {
        const specifier = match[1] ?? match[2];
        if (!allowed.some((re) => re.test(specifier))) offenders.push(`${path.relative(PKG, file)}: ${specifier}`);
      }
    }
    expect(offenders).toEqual([]);
  });

  it("never configures Monaco's loader and writes no global (each app's monaco-setup owns both)", () => {
    const offenders = sources(PKG).filter((file) => {
      // Comments may SAY "never call loader.config"; only code is scanned.
      const text = readFileSync(file, "utf8").replace(/\/\*[\s\S]*?\*\//g, "").replace(/^\s*\/\/.*$/gm, "");
      return /loader\.config|monaco-setup|\(window as any\)|import\.meta\.env|__FHIR4DS_/.test(text);
    });
    expect(offenders).toEqual([]);
  });

  it("the public surface exports the pane, the tab strip and the structural types' sources", () => {
    const index = readFileSync(path.join(PKG, "index.ts"), "utf8");
    for (const name of ["ComposePane", "ComposeTabStrip", "ComposeNotice", "HowItRan", "RunEnvelope", "OutputTab", "ComposePaneHandle"]) {
      expect(index).toMatch(new RegExp(`\\b${name}\\b`));
    }
  });
});

describe("the node label and badge rules the pane and a drawer share", () => {
  const view = newComposeView([]);
  const query = newComposeQuery([view]);
  const nodes: ComposeNode[] = [view, query];
  it("a label that is a sql-name and no other node's is fine", () => {
    expect(nodeLabelProblem(String(query.label), nodes, 1)).toBeNull();
  });
  it("a label that is not a sql-name names the rule", () => {
    expect(nodeLabelProblem("9 adults", nodes, 1)).toMatch(/starts with a letter/);
    expect(nodeLabelProblem("", nodes, 1)).toMatch(/required/);
  });
  it("two nodes under one label is a problem for the second only", () => {
    expect(nodeLabelProblem(String(view.label), nodes, 1)).toMatch(/already called/);
    expect(nodeLabelProblem(String(view.label), nodes, 0)).toBeNull();
  });
  it("a dependency badge says the node's kind, or Gone for a label naming no node", () => {
    expect(isQueryNode(query)).toBe(true);
    expect(dependencyBadgeKind(String(view.label), nodes, { view: "View", query: "Query" })).toBe("View");
    expect(dependencyBadgeKind(String(query.label), nodes, { view: "View", query: "Query" })).toBe("Query");
    expect(dependencyBadgeKind("nowhere", nodes, { view: "View", query: "Query" })).toBe("Gone");
  });
});
