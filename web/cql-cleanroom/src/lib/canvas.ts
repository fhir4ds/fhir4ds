/**
 * The workspace CANVAS (R29, 0.0.28): the Cleanroom keeps ONE set of Views and
 * Queries per workspace, not one set per saved document.
 *
 * Before R29 the Views drawer listed every saved composition ("Composition ·
 * 2 Views · 1 Query") and, under the OPEN one, its Views and Queries. The
 * owner asked for the opposite: "i don't think adding a query needs to create a
 * nested structure in the left navbar. can't it all be flat and then we can
 * reference any view or query in a query?" So the left pane is two flat lists —
 * Views and Queries — and any Query may depend on any View or Query of the
 * workspace.
 *
 * Stored shape: the canvas is a `WorkspaceViewDefEntry` with `kind: "sqlquery"`
 * whose `resource` is the model-v3 compose document (web/shared/compose/
 * composeDocument.ts) and whose `activeNode` is the open View or Query. It is
 * the ONLY entry in `WorkspaceViewDefEntry[]`; the array stays because the
 * workspace zip, the share links and every reader already speak it.
 *
 * `foldViewDefs` is the v8 → v9 migration: every stored ViewDefinition becomes
 * a View node and every stored composition's Views and Queries are merged into
 * the one canvas when that merge cannot change what anything means (see the
 * docstring there). Nothing is dropped silently: whatever could not be kept is
 * named in the notice the drawer shows.
 */

import {
  composeRemoveProblem,
  composeRenameProblem,
  isQueryNode,
  isViewNode,
  migrateComposeDocument,
  newComposeQuery,
  newComposeView,
  renameComposeNode,
  validateComposeDocument,
  type ComposeDocument,
  type ComposeNode,
  type ComposeQueryNode,
  type ComposeRemoteSource,
  type ComposeViewNode,
} from "../../../shared/compose/composeDocument";
import { buildStarterComposition } from "./composeStarter";
import { isSqlQueryEntry, type WorkspaceViewDefEntry } from "../state/workspace";

/** What the canvas is called when it has no stored name (exports name themselves from it). */
export const CANVAS_NAME = "Views and Queries";

/** The id the canvas takes when nothing was stored (a fresh workspace). */
export const CANVAS_ID = "vd_canvas";

/** The canvas of a workspace: the entry whose resource is a compose document. */
export function canvasOf(entries: ReadonlyArray<WorkspaceViewDefEntry>): WorkspaceViewDefEntry | null {
  return entries.find(isSqlQueryEntry) ?? null;
}

/** The canvas's document, or null when the entry is not a document (a draft that no longer parses). */
export function canvasDocument(entry: WorkspaceViewDefEntry | null): ComposeDocument | null {
  return entry && isSqlQueryEntry(entry) ? migrateComposeDocument(entry.resource) : null;
}

/**
 * RV-T4C-05 / RV-R31-12: the resource type the View named `label` reads — the
 * value the shared 0-row hint names (`resource="Patient"`). A Query reads
 * whatever its dependencies read (several types), so it names none.
 *
 * ONE decision, two call sites: the composer pane (the View on screen) and the
 * Cleanroom's console (where the View's rows are rendered). They must not
 * disagree about the same state.
 */
export function viewResourceOfNode(doc: ComposeDocument | null, label: string | null): string | null {
  const node = doc && label ? doc.nodes.find((n) => n.label === label) : undefined;
  const resource = node && isViewNode(node) ? node.viewDefinition.resource : undefined;
  return typeof resource === "string" && resource !== "" ? resource : null;
}

/** An empty canvas: the workspace has one from the start, so "+ View…" always has somewhere to add. */
export function blankCanvas(id: string = CANVAS_ID): WorkspaceViewDefEntry {
  return {
    id,
    name: CANVAS_NAME,
    resource: { compose: 3, name: CANVAS_NAME, nodes: [] as ComposeNode[] },
    kind: "sqlquery",
  };
}

/** The canvas, created when the workspace has none yet. */
export function ensureCanvas(entries: ReadonlyArray<WorkspaceViewDefEntry>): WorkspaceViewDefEntry {
  return canvasOf(entries) ?? blankCanvas(entries[0]?.id ?? CANVAS_ID);
}

/** Replace the canvas's document (the canvas stays the only entry). */
export function withCanvas(entries: ReadonlyArray<WorkspaceViewDefEntry>, canvas: WorkspaceViewDefEntry): WorkspaceViewDefEntry[] {
  const kept = entries.filter((e) => !isSqlQueryEntry(e));
  return [...kept, canvas];
}

/**
 * A VIEW or QUERY as a table name: `MeasureReportPopulations` stays itself,
 * "View 1" becomes `View_1`, and a taken label gains `_2`, `_3`… (labels are
 * unique per workspace — they are the table names SQL reads).
 */
export function sqlLabelFrom(raw: string, taken: ReadonlySet<string>): string {
  const cleaned = String(raw ?? "")
    .replace(/[^A-Za-z0-9_]+/g, "_")
    .replace(/^_+/, "")
    .slice(0, 40);
  const base = /^[A-Za-z]/.test(cleaned) ? cleaned : `view${cleaned ? `_${cleaned}` : ""}`;
  let label = base;
  let n = 2;
  while (taken.has(label)) {
    const suffix = `_${n}`;
    label = `${base.slice(0, 40 - suffix.length)}${suffix}`;
    n += 1;
  }
  return label;
}

/** `<canonical>` for a View node's label — the canonical the Library links to. */
export function canonicalForLabel(label: string): string {
  return `https://example.org/ViewDefinition/${label}`;
}

/** A ViewDefinition as a View node (`source: measureReports` — a saved ViewDefinition ran over the CQL output). */
export function viewNodeOf(name: string, viewDefinition: Record<string, unknown>, taken: ReadonlySet<string>): ComposeViewNode {
  const label = sqlLabelFrom(name, taken);
  return { kind: "view", label, resource: canonicalForLabel(label), source: "measureReports", viewDefinition };
}

/**
 * Order-stable identity of a JSON value (sorted keys): two ViewDefinitions are
 * the SAME view when their definitions serialize identically, whatever order
 * the keys arrived in.
 */
export function stableKey(value: unknown): string {
  const walk = (v: unknown): unknown => {
    if (Array.isArray(v)) return v.map(walk);
    if (v && typeof v === "object") {
      return Object.fromEntries(
        Object.keys(v as Record<string, unknown>)
          .sort()
          .map((k) => [k, walk((v as Record<string, unknown>)[k])]),
      );
    }
    return v;
  };
  try {
    return JSON.stringify(walk(value));
  } catch {
    return String(value);
  }
}

export interface CanvasFold {
  /** The workspace's entries after the fold: exactly one, the canvas (or none when nothing was stored and nothing is worth creating). */
  entries: WorkspaceViewDefEntry[];
  /** What the user must be told, in the drawer (null: nothing was lost or merged — the common case). */
  notice: string | null;
  /**
   * RV-R31-02: every stored document the fold could NOT keep, verbatim — the
   * `json` is the entry's `resource` exactly as stored, so the user can copy it
   * back. Nothing is deleted: the workspace record carries these, and no
   * autosave removes them. Empty for the common case (one document, or a clean
   * merge).
   */
  retired: RetiredDocument[];
}

/**
 * RV-R31-02: a document the v8 → v9 fold set aside. It is the workspace's copy
 * of a document that could not join the one canvas — disclosed in the notice,
 * and RETRIEVABLE (the drawer's notice lists them, with the JSON).
 */
export interface RetiredDocument {
  /** Its id in the stored workspace ("vd_<n>"). */
  id: string;
  /** What the drawer called it. */
  label: string;
  /** Why it could not be kept, in the user's words (the notice says the same). */
  reason: string;
  /** The document exactly as stored — verbatim JSON text, so it can be copied back unchanged. */
  json: string;
  /** "sqlquery" for a saved set of Views and Queries; absent for a saved ViewDefinition. */
  kind?: "sqlquery";
  /** When the fold set it aside (epoch ms). */
  retiredAt: number;
}

/**
 * How many set-aside documents a workspace keeps. A fold examines a handful of
 * documents; the cap only bounds a pathological record and is never reached in
 * practice (the OLDEST is kept when it is — a fold is a one-time event, so
 * newer entries are the ones a user would look for).
 */
export const RETIRED_DOCUMENTS_CAP = 12;

/** Cap a set-aside list, keeping the oldest (the fold happens once; order is stable). */
export function capRetiredDocuments(docs: ReadonlyArray<RetiredDocument>): RetiredDocument[] {
  return docs.slice(0, RETIRED_DOCUMENTS_CAP);
}

const quoted = (names: string[]) => names.map((n) => `"${n}"`).join(", ");

/**
 * v8 → v9: every stored ViewDefinition and composition becomes Views and
 * Queries of the ONE canvas.
 *
 * The merge of several compositions is done only when it cannot change what a
 * Query means: labels are how a Query names the table it reads, so two
 * documents may be combined when their labels are disjoint AND the combined
 * document still validates (a shared canonical would make the merge itself
 * invalid). Anything else keeps the FIRST document — the one the drawer listed
 * first — and names the rest in the notice, with the labels that collided.
 *
 * A saved ViewDefinition whose definition is already a View of the canvas is
 * REUSED, not duplicated (R28: the starter's `reports` View may be the stored
 * MeasureReportPopulations view), and a ViewDefinition that is not an object is
 * named in the notice rather than dropped in silence.
 */
export function foldViewDefs(entries: ReadonlyArray<WorkspaceViewDefEntry>): CanvasFold {
  // Nothing stored → nothing to fold: the app makes its canvas when it needs one
  // (a fresh workspace's first View or Query), so no empty document is invented here.
  if (entries.length === 0) return { entries: [], notice: null, retired: [] };
  const retiredAt = Date.now();
  /** RV-R31-02: set a stored entry aside, verbatim, with the reason the user is told. */
  const retire = (entry: WorkspaceViewDefEntry, reason: string): RetiredDocument => ({
    id: entry.id,
    label: entry.name || entry.id,
    reason,
    json: JSON.stringify(entry.resource, null, 2),
    ...(entry.kind === "sqlquery" ? { kind: "sqlquery" as const } : {}),
    retiredAt,
  });
  const retired: RetiredDocument[] = [];
  const parsed: Array<{ entry: WorkspaceViewDefEntry; doc: ComposeDocument }> = [];
  // A composition whose document no longer parses cannot contribute Views or Queries; it is named below.
  const unparsable: string[] = [];
  for (const entry of entries.filter(isSqlQueryEntry)) {
    const doc = migrateComposeDocument(entry.resource);
    if (doc) parsed.push({ entry, doc });
    else {
      unparsable.push(entry.name || entry.id);
      retired.push(retire(entry, "it did not parse as Views and Queries"));
    }
  }
  const first = parsed[0] ?? null;
  const nodes: ComposeNode[] = first ? (JSON.parse(JSON.stringify(first.doc.nodes)) as ComposeNode[]) : [];
  const labels = new Set(nodes.map((n) => n.label));
  const keptNames: string[] = first ? [first.entry.name || first.entry.id] : [];
  const droppedNames: string[] = [];
  const collisions: string[] = [];
  /**
   * RV-R31-07: the remote files the stored document declares (R23). A merged
   * document collects EVERY merged document's `sources` (de-duplicated by url),
   * not just the first's: the merge was validated with all of them, so the
   * stored document must be the document that was validated.
   */
  const sources: ComposeRemoteSource[] = first?.doc.sources ? [...first.doc.sources] : [];

  for (const other of parsed.slice(1)) {
    const added = JSON.parse(JSON.stringify(other.doc.nodes)) as ComposeNode[];
    const shared = added.map((n) => n.label).filter((l) => labels.has(l));
    const merged: ComposeDocument = { ...other.doc, compose: 3, nodes: [...nodes, ...added] };
    if (shared.length > 0 || validateComposeDocument(merged) !== null) {
      droppedNames.push(other.entry.name || other.entry.id);
      collisions.push(...shared);
      retired.push(
        retire(
          other.entry,
          shared.length > 0
            ? `it shares the label${shared.length === 1 ? "" : "s"} ${quoted([...new Set(shared)])} with the first document, and a label is the table name a Query reads`
            : "combining it with the first document would have made an invalid document",
        ),
      );
      continue;
    }
    nodes.push(...added);
    for (const n of added) labels.add(n.label);
    keptNames.push(other.entry.name || other.entry.id);
    // RV-R31-07: a merged document keeps EVERY document's remote-file declarations, not just the
    // first's — the merge was validated with both, so the stored document must be the one validated.
    for (const src of other.doc.sources ?? []) {
      const url = typeof src?.url === "string" ? src.url : "";
      if (!url) continue;
      if (!sources.some((s) => (typeof s?.url === "string" ? s.url : "") === url)) sources.push(src);
    }
  }

  // Saved ViewDefinitions become View nodes (a plain ViewDefinition ran over the CQL's MeasureReports).
  const reused: string[] = [];
  const notAView: string[] = [];
  const definitions = entries.filter((e) => !isSqlQueryEntry(e));
  for (const definition of definitions) {
    const vd = definition.resource;
    if (!vd || typeof vd !== "object" || Array.isArray(vd)) {
      notAView.push(definition.name || definition.id);
      retired.push(retire(definition, "it is not a View"));
      continue;
    }
    const twin = nodes.find((n): n is ComposeViewNode => isViewNode(n) && stableKey(n.viewDefinition) === stableKey(vd));
    if (twin) {
      reused.push(`${definition.name || definition.id} → "${twin.label}"`);
      continue;
    }
    const node = viewNodeOf(definition.name || definition.id, vd as Record<string, unknown>, labels);
    nodes.push(node);
    labels.add(node.label);
  }

  const source = first?.doc ?? null;
  const name = source?.name || keptNames[0] || CANVAS_NAME;
  const doc: ComposeDocument = {
    compose: 3,
    name,
    ...(source?.description ? { description: source.description } : {}),
    ...(sources.length > 0 ? { sources } : {}),
    nodes,
  };
  const stored = first?.entry.activeNode;
  const canvas: WorkspaceViewDefEntry = {
    id: first?.entry.id ?? CANVAS_ID,
    name,
    resource: { ...doc },
    kind: "sqlquery",
    ...(stored && nodes.some((n) => n.label === stored) ? { activeNode: stored } : {}),
  };

  const parts: string[] = [];
  if (keptNames.length > 1) {
    parts.push(
      `This workspace was holding ${keptNames.length} saved sets of Views and Queries. They are now one: ${quoted(keptNames)} were combined, so any Query can read any of their Views and Queries.`,
    );
  }
  if (droppedNames.length > 0) {
    const why = collisions.length > 0 ? ` they share the label${collisions.length === 1 ? "" : "s"} ${quoted([...new Set(collisions)])}, and a label is the table name a Query reads` : " combining them would have made an invalid document";
    parts.push(
      `Only the first was kept: ${quoted(droppedNames)} ${droppedNames.length === 1 ? "was" : "were"} not loaded because${why}.`,
    );
  }
  if (unparsable.length > 0) {
    parts.push(`${quoted(unparsable)} did not parse as Views and Queries and ${unparsable.length === 1 ? "was" : "were"} left out.`);
  }
  if (reused.length > 0) {
    parts.push(`Already a View here, so not duplicated: ${reused.join("; ")}.`);
  }
  if (notAView.length > 0) {
    parts.push(`${quoted(notAView)} ${notAView.length === 1 ? "is" : "are"} not a View, so ${notAView.length === 1 ? "it was" : "they were"} left out.`);
  }
  // RV-R31-02: the disclosure says the documents are KEPT, and where — a notice that
  // only named them would still have let a dismissive click destroy the content.
  if (retired.length > 0) {
    parts.push(
      `Nothing here is deleted: ${retired.length === 1 ? "it is" : "they are"} kept aside in this workspace — "Show the kept-aside View or Query" in the Views list opens ${retired.length === 1 ? "it" : "them"}, to copy back whenever you want.`,
    );
  }

  return { entries: [canvas], notice: parts.length > 0 ? parts.join(" ") : null, retired: capRetiredDocuments(retired) };
}

// ---------------------------------------------------------------------------
// Editing the canvas's Views and Queries (R29: rename/remove/add from the flat
// list; the rules are the shared model's).
// ---------------------------------------------------------------------------

export type CanvasChange = { canvas: WorkspaceViewDefEntry; problem: string | null };

/** Why the View or Query at `index` cannot be renamed to `label`, or null. */
export function nodeRenameProblem(canvas: WorkspaceViewDefEntry, index: number, label: string): string | null {
  const doc = canvasDocument(canvas);
  return doc ? composeRenameProblem(doc, index, label) : "These Views and Queries did not parse — fix the document first.";
}

/** Rename a View or Query; every Query that depends on it follows, and so does the open one. */
export function renameCanvasNode(canvas: WorkspaceViewDefEntry, index: number, label: string): CanvasChange {
  const problem = nodeRenameProblem(canvas, index, label);
  if (problem) return { canvas, problem };
  const doc = canvasDocument(canvas) as ComposeDocument;
  const before = doc.nodes[index].label;
  renameComposeNode(doc, doc.nodes[index], label);
  return {
    canvas: { ...canvas, resource: { ...doc }, activeNode: canvas.activeNode === before ? label : canvas.activeNode },
    problem: null,
  };
}

/** Why the View or Query at `index` cannot be removed (the Queries built on it), or null. */
export function nodeRemoveProblem(canvas: WorkspaceViewDefEntry, index: number): string | null {
  const doc = canvasDocument(canvas);
  return doc ? composeRemoveProblem(doc, index) : "These Views and Queries did not parse — fix the document first.";
}

/** Remove a View or Query. Refused (naming the dependent) while another depends on it. */
export function removeCanvasNode(canvas: WorkspaceViewDefEntry, index: number): CanvasChange {
  const problem = nodeRemoveProblem(canvas, index);
  if (problem) return { canvas, problem };
  const doc = canvasDocument(canvas) as ComposeDocument;
  const removed = doc.nodes[index].label;
  doc.nodes.splice(index, 1);
  return {
    canvas: { ...canvas, resource: { ...doc }, activeNode: canvas.activeNode === removed ? undefined : canvas.activeNode },
    problem: null,
  };
}

/** Add a View or a Query over nothing yet, and open it. */
export function addCanvasNode(canvas: WorkspaceViewDefEntry, kind: "view" | "query"): CanvasChange & { label?: string } {
  const doc = canvasDocument(canvas) ?? { compose: 3 as const, name: canvas.name, nodes: [] as ComposeNode[] };
  const node: ComposeNode = kind === "view" ? newComposeView(doc.nodes) : newComposeQuery(doc.nodes);
  // In the Cleanroom a View says what it reads; the main area's "Reads" selector can change it.
  if (isViewNode(node)) node.source = "dataset";
  doc.nodes.push(node);
  return { canvas: { ...canvas, resource: { ...doc }, activeNode: node.label }, problem: null, label: node.label };
}

/** A table name inside generated SQL, word-bounded (the starter's own SQL names its Views). */
function renameTableRefs(sql: string, rename: ReadonlyMap<string, string>): string {
  let out = sql;
  for (const [from, to] of rename) {
    if (from === to) continue;
    out = out.replace(new RegExp(`\\b${from.replace(/[.*+?^${}()|[\]\\]/g, "\\$&")}\\b`, "g"), to);
  }
  return out;
}

/**
 * The FIRST Query of an empty canvas seeds the starter: the CQL output joined
 * to the dataset's patients (web/cql-cleanroom/src/lib/composeStarter.ts).
 *
 * R28: a starter View whose ViewDefinition the canvas ALREADY holds is REUSED
 * (its label takes the starter's place in the Query's SQL) rather than
 * duplicated — the workspace's MeasureReportPopulations View is the `reports`
 * View. The starter's SQL is generated text, so following the reuse by
 * renaming its table references is safe; an author's own SQL is never touched
 * by this module.
 */
export function seedStarterCanvas(
  canvas: WorkspaceViewDefEntry,
  reportsView: Record<string, unknown>,
  measureName: string | null,
): { canvas: WorkspaceViewDefEntry; label: string | null } {
  const doc = canvasDocument(canvas) ?? { compose: 3 as const, name: canvas.name, nodes: [] as ComposeNode[] };
  const nodes: ComposeNode[] = JSON.parse(JSON.stringify(doc.nodes)) as ComposeNode[];
  const taken = new Set(nodes.map((n) => n.label));
  const starter = buildStarterComposition(reportsView, measureName);
  const rename = new Map<string, string>();
  for (const node of starter.nodes) {
    if (!isViewNode(node)) continue;
    const twin = nodes.find((n): n is ComposeViewNode => isViewNode(n) && stableKey(n.viewDefinition) === stableKey(node.viewDefinition));
    if (twin) {
      rename.set(node.label, twin.label);
      continue;
    }
    const label = taken.has(node.label) ? sqlLabelFrom(node.label, taken) : node.label;
    taken.add(label);
    rename.set(node.label, label);
    nodes.push({ ...node, label, resource: canonicalForLabel(label) });
  }
  const query = starter.nodes.find((n) => isQueryNode(n));
  if (!query) return { canvas, label: null };
  const seeded: ComposeQueryNode = {
    ...query,
    label: taken.has(query.label) ? sqlLabelFrom(query.label, taken) : query.label,
    resource: canonicalForLabel(taken.has(query.label) ? sqlLabelFrom(query.label, taken) : query.label),
    sql: renameTableRefs(query.sql, rename),
    dependsOn: query.dependsOn.map((l) => rename.get(l) ?? l),
  };
  nodes.push(seeded);
  return {
    canvas: { ...canvas, resource: { ...doc, nodes }, activeNode: seeded.label },
    label: seeded.label,
  };
}

/** The node a Query or View names, by label. */
export function nodeByLabel(doc: ComposeDocument, label: string): ComposeNode | undefined {
  return doc.nodes.find((n) => n.label === label);
}

/** "View" | "Query" — what a node is, in the UI's words. */
export function kindWord(node: ComposeNode): "View" | "Query" {
  return isQueryNode(node) ? "Query" : "View";
}
