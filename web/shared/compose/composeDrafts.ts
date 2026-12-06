/**
 * Per-node editor state (JSON drafts, their errors, a pending label, the Query JSON view) keyed by the
 * NODE, never by its position (REV-W-002).
 *
 * WHY NODE KEYS: the maps used to be indexed by position. A position follows whatever lands there - a
 * removed node, a node inserted before it, or a whole different document loaded into the pane - so a
 * pending invalid Query-JSON draft at index i rendered inside the NEXT document's node i (a View showed
 * that Library text as its ViewDefinition) and one keystroke that made it valid committed the OLD
 * document's `sql` / `dependsOn` into the new document and auto-ran it. That is the campaign's recurring
 * "loaded sample ran the previous sample's tab" class.
 *
 * The key carries the node's KIND as well as its label: a View and a Query that share a label are two
 * different things, and a draft typed into one is never the other's.
 *
 * THE DOCUMENT IDENTITY clears everything: an app that loads another workspace/example passes a new
 * `documentId`, and a load must not inherit a draft even when the new document happens to use the same
 * node labels (the gauged case: re-loading the SAME sample, whose labels are identical by definition).
 */

import type { ComposeNode } from "./composeDocument";

/** One node's held edits, all optional: absent means "show the document". */
export interface NodeEditorDraft {
  /** The JSON text as the user typed it (valid or not). */
  text?: string;
  /** Why `text` is not a Library yet, shown as the pane's alert. */
  error?: string;
  /** A label that is not a sql-name (or is taken), uncommitted, until it is fixed. */
  label?: string;
  /** A Query whose tab shows the JSON editor rather than the SQL one. */
  json?: boolean;
  /** Bumped to re-mount the uncontrolled JSON editor (the picker or a badge wrote `dependsOn`). */
  mount?: number;
}

export interface NodeEditorDrafts {
  /** The document these drafts belong to. A different id means they are not shown at all. */
  documentId: string;
  /** The keys the held entries belong to, in the order they were held (rename carrying uses it). */
  order: string[];
  byKey: Record<string, NodeEditorDraft>;
}

/** The identity of a node for editor state: its kind and its label, never its index. */
export function nodeEditorKey(node: { label: string } & { kind?: unknown; viewDefinition?: unknown }): string {
  const kind = node.kind ?? ("viewDefinition" in node ? "view" : "query");
  return `${String(kind)}:${String(node.label)}`;
}

export function nodeEditorKeys(nodes: ReadonlyArray<ComposeNode>): string[] {
  return nodes.map((node) => nodeEditorKey(node as unknown as { label: string; kind?: unknown; viewDefinition?: unknown }));
}

export function emptyNodeEditorDrafts(documentId: string, order: ReadonlyArray<string> = []): NodeEditorDrafts {
  return { documentId, order: [...order], byKey: {} };
}

/** `kind:` prefix of a key (`"view:person"` -> `"view"`). */
const kindOfKey = (key: string): string => key.slice(0, key.indexOf(":"));

/**
 * The drafts to RENDER for the current document.
 *
 * - another document (`documentId` changed) -> nothing is kept;
 * - a label RENAME (the node at a position kept its kind, and both the old and the new key are new to
 *   the other list) -> its draft follows it, so renaming a node with an unsaved JSON draft does not
 *   throw the draft away;
 * - anything whose key is gone (node removed, or a node replaced by a different kind) is dropped.
 */
export function reconcileNodeEditorDrafts(
  state: NodeEditorDrafts,
  documentId: string,
  keys: ReadonlyArray<string>,
): NodeEditorDrafts {
  if (state.documentId !== documentId) return emptyNodeEditorDrafts(documentId, [...keys]);
  const present = new Set<string>(keys);
  const before = new Set<string>(state.order);
  const carried = new Map<string, string>();
  for (let i = 0; i < Math.min(state.order.length, keys.length); i += 1) {
    const oldKey = state.order[i];
    const newKey = keys[i];
    if (oldKey === newKey) continue;
    // A rename keeps the kind and produces a key neither list knew before.
    if (kindOfKey(oldKey) === kindOfKey(newKey) && !before.has(newKey) && !present.has(oldKey)) {
      carried.set(oldKey, newKey);
    }
  }
  const byKey: Record<string, NodeEditorDraft> = {};
  let changed = carried.size > 0;
  for (const [key, value] of Object.entries(state.byKey)) {
    const target = carried.get(key) ?? key;
    if (present.has(target)) {
      byKey[target] = value;
      if (target !== key) changed = true;
    } else {
      changed = true;
    }
  }
  const sameOrder = state.order.length === keys.length && state.order.every((key, i) => key === keys[i]);
  if (!changed && sameOrder) return state;
  return { documentId, order: [...keys], byKey };
}

/** Write one field of one node's draft. */
export function patchNodeEditorDraft(state: NodeEditorDrafts, key: string, patch: Partial<NodeEditorDraft>): NodeEditorDrafts {
  const current = state.byKey[key] ?? {};
  const next: NodeEditorDraft = { ...current, ...patch };
  const byKey = { ...state.byKey };
  if (next.text === undefined && next.error === undefined && next.label === undefined && next.json === undefined && next.mount === undefined) {
    delete byKey[key];
    return { ...state, byKey };
  }
  byKey[key] = next;
  return { ...state, byKey };
}

/** Forget ONE node's held edits (an explicit discard, a committed draft, a JSON-view switch). */
export function dropNodeEditorDraft(state: NodeEditorDrafts, key: string): NodeEditorDrafts {
  if (!(key in state.byKey)) return state;
  const byKey = { ...state.byKey };
  delete byKey[key];
  return { ...state, byKey };
}
