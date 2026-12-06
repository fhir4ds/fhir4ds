/**
 * Per-node editor drafts are keyed by the NODE, not by its index (REV-W-002).
 *
 * The maps used to be indexed by position, so a pending invalid Query-JSON draft at index i rendered
 * inside the NEXT document's node i (a View showed that Library as its ViewDefinition) and one keystroke
 * that made it valid committed the OLD document's `sql` / `dependsOn` into the new one. These are the
 * failure cases the rule exists for; each would pass on the index-keyed implementation.
 */
import { describe, expect, it } from "vitest";
import {
  dropNodeEditorDraft,
  emptyNodeEditorDrafts,
  nodeEditorKey,
  nodeEditorKeys,
  patchNodeEditorDraft,
  reconcileNodeEditorDrafts,
} from "../../../shared/compose/composeDrafts";

const view = (label: string) =>
  ({ kind: "view", label, resource: `https://example.org/ViewDefinition/${label}`, source: "resources", viewDefinition: { resource: "Patient" } }) as never;
const query = (label: string) => ({ kind: "query", label, resource: `https://example.org/Library/${label}`, sql: `SELECT 1 AS x`, dependsOn: [] }) as never;

describe("concept of a node draft", () => {
  it("keys a node by its kind and label, so an index shift is not an identity", () => {
    expect(nodeEditorKey({ label: "person" })).toBe("query:person");
    expect(nodeEditorKey({ label: "person", kind: "view" })).toBe("view:person");
    expect(nodeEditorKeys([view("person"), query("person")])).toEqual(["view:person", "query:person"]);
    // The SAME node after a View was inserted before it keeps its key; its index changed.
    expect(nodeEditorKeys([query("person")])).toEqual(["query:person"]);
  });

  it("keeps a draft on the node it was typed on when another node is inserted before it", () => {
    const before = reconcileNodeEditorDrafts(
      patchNodeEditorDraft(emptyNodeEditorDrafts("doc-1"), "query:person", { text: "{ not json", error: "Not valid JSON yet" }),
      "doc-1",
      ["query:person"],
    );
    const after = reconcileNodeEditorDrafts(before, "doc-1", ["view:address", "query:person"]);
    // The draft follows the NODE (now index 1), and the View that took index 0 gets nothing.
    expect(after.byKey["query:person"]?.text).toBe("{ not json");
    expect(after.byKey["view:address"]).toBeUndefined();
  });

  it("drops a draft when the node it belonged to is gone", () => {
    const state = patchNodeEditorDraft(emptyNodeEditorDrafts("doc-1"), "query:person", { text: "{}" });
    expect(reconcileNodeEditorDrafts(state, "doc-1", ["view:address"]).byKey).toEqual({});
  });

  it("never hands a draft to a node of the OTHER kind that took its label", () => {
    const state = patchNodeEditorDraft(emptyNodeEditorDrafts("doc-1"), "query:person", { text: '{"resourceType":"Library"}' });
    expect(reconcileNodeEditorDrafts(state, "doc-1", ["view:person"]).byKey).toEqual({});
  });

  it("clears everything when the document identity changes, even with the same labels", () => {
    // The gauged case: re-loading the SAME sample, whose node labels are identical by definition.
    const state = patchNodeEditorDraft(emptyNodeEditorDrafts("cms125#1"), "query:person", { text: "{ pending", error: "Not valid JSON yet" });
    const reloaded = reconcileNodeEditorDrafts(state, "cms125#2", ["query:person"]);
    expect(reloaded.byKey).toEqual({});
    expect(reloaded.documentId).toBe("cms125#2");
  });

  it("carries a draft across a RENAME of the same node", () => {
    const state = reconcileNodeEditorDrafts(
      patchNodeEditorDraft(emptyNodeEditorDrafts("doc-1"), "view:person", { text: '{"resource":"Patient"}' }),
      "doc-1",
      ["view:person", "view:address"],
    );
    const renamed = reconcileNodeEditorDrafts(state, "doc-1", ["view:person_v2", "view:address"]);
    expect(renamed.byKey["view:person_v2"]?.text).toBe('{"resource":"Patient"}');
    expect(renamed.byKey["view:view:person"]).toBeUndefined();
  });

  it("holds the other per-node fields the same way (label, JSON view, mount counter)", () => {
    let state = emptyNodeEditorDrafts("doc-1");
    state = patchNodeEditorDraft(state, "query:a", { label: "a b" });
    state = patchNodeEditorDraft(state, "query:a", { json: true, mount: 2 });
    const kept = reconcileNodeEditorDrafts(state, "doc-1", ["query:a", "query:b"]);
    expect(kept.byKey["query:a"]).toEqual({ label: "a b", json: true, mount: 2 });
    // Dropping one node's drafts leaves the other's alone.
    expect(reconcileNodeEditorDrafts(state, "doc-1", ["query:a", "query:b"]).byKey["query:b"]).toBeUndefined();
    expect(dropNodeEditorDraft(kept, "query:a").byKey["query:a"]).toBeUndefined();
  });

  it("is stable when nothing changed (the same object, so renders do not churn)", () => {
    const state = reconcileNodeEditorDrafts(emptyNodeEditorDrafts("doc-1"), "doc-1", ["query:a"]);
    expect(reconcileNodeEditorDrafts(state, "doc-1", ["query:a"])).toBe(state);
  });
});
