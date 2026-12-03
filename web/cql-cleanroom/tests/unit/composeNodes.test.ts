/**
 * The Views drawer's composition edits (lib/composeNodes.ts) and its rows
 * (navSections.composeNodeItems) — R24: nodes are chosen, added, renamed and
 * removed in the LEFT pane; the rules are the shared model's.
 */

import { describe, expect, it } from "vitest";
import { composeRemoveProblem, composeRenameProblem, renameComposeNode, type ComposeDocument } from "../../../shared/compose/composeDocument";
import { composeActiveLabel, composeNodeItems } from "../../src/lib/navSections";
import { activeNodeIndex, addNode, nodeRenameProblem, removeNode, renameNode, withActiveNode } from "../../src/lib/composeNodes";
import type { WorkspaceViewDefEntry } from "../../src/state/workspace";

const doc: ComposeDocument = {
  compose: 3,
  name: "Demo",
  nodes: [
    { kind: "view", label: "reports", resource: "https://example.org/ViewDefinition/reports", source: "measureReports", viewDefinition: { resource: "MeasureReport" } },
    { kind: "view", label: "patients", resource: "https://example.org/ViewDefinition/patients", source: "dataset", viewDefinition: { resource: "Patient" } },
    { kind: "query", label: "joined", resource: "https://example.org/SQLQuery/joined", sql: "SELECT * FROM reports r LEFT JOIN patients p ON true", dependsOn: ["reports", "patients"] },
  ],
};
/** A stored composition entry (its `resource` is the document; stored as plain JSON, as the workspace stores it). */
const entry = (over: Partial<WorkspaceViewDefEntry> = {}): WorkspaceViewDefEntry => ({ id: "vd_1", name: "Demo", kind: "sqlquery", resource: structuredClone(doc) as unknown as Record<string, unknown>, ...over });
const nodesOf = (e: { resource: Record<string, unknown> }): ComposeDocument["nodes"] => (e.resource as unknown as ComposeDocument).nodes;

describe("shared model: rename carries dependsOn; removal names the dependent", () => {
  it("composeRenameProblem: sql-name rule and uniqueness, by node", () => {
    expect(composeRenameProblem(doc, 1, "people")).toBeNull();
    expect(composeRenameProblem(doc, 1, "")).toContain("required");
    expect(composeRenameProblem(doc, 1, "9bad name")).toContain("starts with a letter");
    expect(composeRenameProblem(doc, 1, "reports")).toContain('already called "reports"');
  });
  it("renameComposeNode carries the canonical and every dependsOn naming it", () => {
    const d = structuredClone(doc);
    renameComposeNode(d, d.nodes[1], "people");
    expect(d.nodes[1]).toMatchObject({ label: "people", resource: "https://example.org/ViewDefinition/people" });
    expect(d.nodes[2]).toMatchObject({ dependsOn: ["reports", "people"] });
  });
  it("composeRemoveProblem names the Queries built on the node; null when none", () => {
    expect(composeRemoveProblem(doc, 1)).toBe('Cannot remove View "patients": Query "joined" depends on it. Untick the dependency first (its Depends-on picker), then remove it.');
    expect(composeRemoveProblem(doc, 2)).toBeNull();
    expect(composeRemoveProblem(doc, 9)).toContain("does not exist");
  });
});

describe("the drawer's rows: composeNodeItems / composeActiveLabel", () => {
  it("lists every node under its composition with its kind and source; the active one is marked", () => {
    const items = composeNodeItems(entry({ activeNode: "patients" }), "patients");
    expect(items.map((it) => [it.id, it.label, it.entry, it.meta?.nodeKind, it.meta?.nodeSource ?? null, it.meta?.nodeIndex, it.meta?.viewDefId])).toEqual([
      ["view:vd_1@reports", "reports", false, "view", "measureReports", 0, "vd_1"],
      ["view:vd_1@patients", "patients", true, "view", "dataset", 1, "vd_1"],
      ["view:vd_1@joined", "joined", false, "query", null, 2, "vd_1"],
    ]);
  });
  it("without a stored active node the LAST node (the entry) is active; a stale label too; no nodes → null", () => {
    expect(composeActiveLabel(doc, undefined)).toBe("joined");
    expect(composeActiveLabel(doc, "gone")).toBe("joined");
    expect(composeActiveLabel({ nodes: [] }, undefined)).toBeNull();
    expect(composeNodeItems(entry(), undefined).map((it) => it.entry)).toEqual([false, false, true]);
  });
  it("a plain ViewDefinition entry has no node rows", () => {
    expect(composeNodeItems({ id: "vd_2", name: "V", resource: { resource: "Patient", select: [] } }, undefined)).toEqual([]);
  });
});

describe("the drawer's edits (stored on the entry)", () => {
  it("addNode: a View states its table (dataset) from the start; the new node is the active one; labels stay fresh", () => {
    const a = addNode(entry(), "view");
    expect(a.problem).toBeNull();
    expect(a.entry.activeNode).toBe("view1");
    expect(nodesOf(a.entry)[3]).toMatchObject({ kind: "view", label: "view1", source: "dataset" });
    expect(nodesOf(a.entry)[3].resource).toBe("https://example.org/ViewDefinition/view1");
    const q = addNode(a.entry, "query");
    expect(q.label).toBe("query1");
    expect(q.entry.activeNode).toBe("query1");
    expect(nodesOf(q.entry)[4]).toMatchObject({ kind: "query", sql: "SELECT 1 AS one", dependsOn: [] });
    // The input entry is never mutated.
    expect(nodesOf(entry())).toHaveLength(3);
  });
  it("withActiveNode / activeNodeIndex", () => {
    const e = withActiveNode(entry(), "reports");
    expect(activeNodeIndex(e.resource as unknown as ComposeDocument, e.activeNode)).toBe(0);
    expect(activeNodeIndex(doc, undefined)).toBe(2);
    expect(activeNodeIndex({ compose: 3, name: "", nodes: [] }, undefined)).toBe(-1);
  });
  it("renameNode: allowed → carried dependsOn and the active node follows; refused → the entry untouched with the sentence", () => {
    const r = renameNode(entry({ activeNode: "patients" }), 1, "people");
    expect(r.problem).toBeNull();
    expect(r.entry.activeNode).toBe("people");
    expect(nodesOf(r.entry)[2]).toMatchObject({ dependsOn: ["reports", "people"] });
    const refused = renameNode(entry({ activeNode: "patients" }), 1, "reports");
    expect(refused.problem).toContain('already called "reports"');
    expect(nodesOf(refused.entry)).toEqual(doc.nodes);
    expect(nodeRenameProblem(entry(), 1, "people")).toBeNull();
  });
  it("removeNode: refused while a Query depends on it (the sentence names the Query); allowed → gone, the active node cleared when it was the removed one", () => {
    const refused = removeNode(entry({ activeNode: "patients" }), 1);
    expect(refused.problem).toContain('Query "joined"');
    expect(nodesOf(refused.entry)).toHaveLength(3);
    const ok = removeNode(entry({ activeNode: "joined" }), 2);
    expect(ok.problem).toBeNull();
    expect(nodesOf(ok.entry)).toHaveLength(2);
    expect(ok.entry.activeNode).toBeUndefined();
    const kept = removeNode(entry({ activeNode: "patients" }), 2);
    expect(kept.entry.activeNode).toBe("patients");
  });
});
