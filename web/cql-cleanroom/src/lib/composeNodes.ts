/**
 * A composition as the Views drawer edits it (R24, 0.0.28): the Cleanroom's
 * node navigation lives in the LEFT pane, so adding, renaming, removing and
 * choosing a node are functions of the STORED ENTRY (`kind: "sqlquery"`,
 * `resource` = the ComposeDocument, `activeNode` = the open node), not of a
 * pane's own state. Pure: each returns the next entry, or the sentence that
 * refuses the change — nothing is dropped silently.
 *
 * The rules themselves are the shared model's (`web/shared/compose/
 * composeDocument.ts`): the sql-name label rule, the rename that carries
 * `dependsOn`, the removal that names what depends on the node.
 */

import { composeRemoveProblem, composeRenameProblem, isViewNode, migrateComposeDocument, newComposeQuery, newComposeView, renameComposeNode, type ComposeDocument, type ComposeNode } from "../../../shared/compose/composeDocument";
import { isSqlQueryEntry, type WorkspaceViewDefEntry } from "../state/workspace";
import { composeActiveLabel } from "./navSections";

/** The entry's document, or null when it is not one (the caller says so). */
export function composeEntryDoc(entry: WorkspaceViewDefEntry): ComposeDocument | null {
  return isSqlQueryEntry(entry) ? migrateComposeDocument(entry.resource) : null;
}

export type EntryChange = { entry: WorkspaceViewDefEntry; problem: string | null };

/** The index of the composition's active node in its document; -1 when it has no nodes. */
export function activeNodeIndex(doc: ComposeDocument, activeNode: string | undefined): number {
  const label = composeActiveLabel(doc, activeNode);
  return label === null ? -1 : doc.nodes.findIndex((n) => n.label === label);
}

/** Make `label` the composition's active node (the drawer shows it open; the main area runs it). */
export function withActiveNode(entry: WorkspaceViewDefEntry, label: string): WorkspaceViewDefEntry {
  return { ...entry, activeNode: label };
}

/** What is wrong with renaming node `index` to `label`, or null. */
export function nodeRenameProblem(entry: WorkspaceViewDefEntry, index: number, label: string): string | null {
  const doc = composeEntryDoc(entry);
  return doc ? composeRenameProblem(doc, index, label) : "This composition is not a valid composition document.";
}

/** Rename a node; the nodes that depend on it follow, and so does the active node. Refused (with the sentence) when the name is not allowed. */
export function renameNode(entry: WorkspaceViewDefEntry, index: number, label: string): EntryChange {
  const problem = nodeRenameProblem(entry, index, label);
  if (problem) return { entry, problem };
  const doc = composeEntryDoc(entry) as ComposeDocument;
  const before = doc.nodes[index].label;
  renameComposeNode(doc, doc.nodes[index], label);
  return { entry: { ...entry, resource: { ...doc }, activeNode: entry.activeNode === before ? label : entry.activeNode }, problem: null };
}

/** Why node `index` cannot be removed (the Queries built on it), or null. */
export function nodeRemoveProblem(entry: WorkspaceViewDefEntry, index: number): string | null {
  const doc = composeEntryDoc(entry);
  return doc ? composeRemoveProblem(doc, index) : "This composition is not a valid composition document.";
}

/** Remove a node. Refused (naming the dependent) while another node depends on it. */
export function removeNode(entry: WorkspaceViewDefEntry, index: number): EntryChange {
  const problem = nodeRemoveProblem(entry, index);
  if (problem) return { entry, problem };
  const doc = composeEntryDoc(entry) as ComposeDocument;
  const removed = doc.nodes[index].label;
  doc.nodes.splice(index, 1);
  return { entry: { ...entry, resource: { ...doc }, activeNode: entry.activeNode === removed ? undefined : entry.activeNode }, problem: null };
}

/**
 * Add a node to the composition and make it the active node. In the Cleanroom
 * a View states its table from the start (`dataset`; the main area's "Reads"
 * selector can change it). The new node's label is returned too: "Add Query
 * from Library…" opens it on its JSON view, where a pasted Library becomes the
 * Query (the caller asks the main area for that, by label).
 */
export function addNode(entry: WorkspaceViewDefEntry, kind: "view" | "query"): EntryChange & { label?: string } {
  const doc = composeEntryDoc(entry);
  if (!doc) return { entry, problem: "This composition is not a valid composition document." };
  const node: ComposeNode = kind === "view" ? newComposeView(doc.nodes) : newComposeQuery(doc.nodes);
  if (isViewNode(node)) node.source = "dataset";
  doc.nodes.push(node);
  return { entry: { ...entry, resource: { ...doc }, activeNode: node.label }, problem: null, label: node.label };
}
